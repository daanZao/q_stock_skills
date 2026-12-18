# 【已退役】qfq 核心硬验收 CLI（历史 #217）

> **已退役（2026-12-15，#235）**：本顶层命令属于一次性迁移硬验收，已退出且不对外提供现役服务。本文和 `files/qfq-acceptance*` 只用于解释 #217/#223 历史证据；`qfq-catchup` 所需增量核心保留在 `qfq_catchup_gate.py`。下文保留历次执行时的状态原文，最终结论以 2026-12-08 干净库验收通过记录为准。

历史上，`qstock-scheduler qfq-acceptance` 用于对冻结的 qfq 响应、真实事件计算、混合隔离、refresh/reset 和有界每日增补执行统一验收。它不写生产库，也不把 `status=ok` 的初始化或导入直接视为硬验收通过。

## 固定顺序与门禁

1. **A：响应保真**：对 `000001、600519、000603、001239、001872、302132、688808` 的全部行逐字段与原始暂存比较，另验 `688845` 零行和 58 只混合窗口查询隔离。零上游请求。
2. **B：真实事件计算**：对 `001381、600519、688300、601398、688008` 获取截至 `20261201` 的 raw 和 fore，按 ADR 0021 逐事件升序、每事件至多一次、只修改 `date<T` 的 OHLC/preclose。与候选库 qfq 做绝对/相对 `1E-9` 对账，覆盖最早存储日、事件前一日和 `20150105`。历史模拟不写业务表。
3. **refresh/reset**：在独立 `qstock_test*` 工作库执行完整 2012–2024 窗口、4,414 行、3 页 refresh、非零 pending 清除、失败回滚和生产重置恢复。真实 refresh 证据仅引用 600519 的 171 天、117 行短窗。#227 候选 mismatch 的内部恢复例外允许完整窗口，但仅限 `qstock_test*`、显式内部开关、独立备份和串行执行，不改变 #214 普通 refresh 的 183 天限制。
4. **C：真实增补**：只有 A/B/refresh/failure-matrix 全绿且 #227 统一锚核验与单票刷新路径已实施才执行。无事件使用 raw_identity，候选事件按 `qfq_anchor_date + MAX(created_at)` 筛选并在处理后核验原锚定日与当前最后一日，通过统一推进全股锚，失败单票完整刷新；新上市股票显式初始化，混合窗口继续隔离。`prerequisites_ok=False` 时上游请求为 0。

任一 `mismatch`、`unverified`、字段差异、重复事件或隔离泄漏均令 `verified=false`，`allow_223=false`，不得进入 #223。

## 本次执行命令

```bash
export PG_DSN='postgresql://localhost/qstock_test_qfq'
export QSTOCK_ACCEPTANCE_WORK_DSN='postgresql://localhost/qstock_test_acceptance_217_20261205'
export SOURCE_REPORT=".venv/bin/files/qfq-backfill-full-20120101_‘20261201‘"

.venv/bin/qstock-scheduler qfq-acceptance \
  --source-report "$SOURCE_REPORT" \
  --retry-report files/qfq-backfill-retry9-20120101_20261201 \
  --mixed-report files/qfq-mixed-import-20120101_20261201 \
  --report-dir files/qfq-acceptance-20120101_20261201 \
  --backup files/qstock_test_qfq_backup_20261205_130837/qfq_and_commit.dump \
  --incremental-start 20261202 \
  --incremental-end 20261204
```

- 工作库必须预先由操作者创建，且只用于 refresh/reset；候选库只在 C 阶段写入。
- `files/qstock_test_qfq_backup_20261205_130837/qfq_and_commit.dump` 是增量前回滚点。
- 本次只包含 2026-12-02、03、04；2026-12-05 只有在收盘且上游就绪后才能追加。
- B 最多 10 次逻辑查询（五票 raw+fore），C 的 raw/全日事件按日各一次，新上市初始化和事件股票因子/对账请求按实际事件另计；串行执行并遵守 baostock 租约与预算。增量 summary 的 `requests` 由事件结果推导，`requests_estimated=true` 表示估算值，不替代 BaostockApi 的协议动作实测计数。

## 写入与回滚

- A/B 只读候选库；refresh/reset 只写独立工作库；C 写 `stock_daily_raw`、`stock_daily_qfq`、`stock_qfq_event`、`qfq_backfill_commit` 与 `collection_log`。
- C 的预检必须确认 `stock_daily_raw` 和 `stock_qfq_event` 为空、qfq 最大日期为 `20261201`，且 #227 已交付并可覆盖晚抓取基线，否则停止，避免重复应用事件。
- C 阶段应在 7,200 秒上限内完成；超时、连续三个逻辑查询连接失败、预算停止或任一单票错误均不得写成 `verified=true`。
- 需要放弃增量时，停止写入方，将备份恢复到空的隔离库；不要直接对候选库或生产库覆盖恢复：

```bash
/Applications/Postgres.app/Contents/Versions/18/bin/createdb <恢复库>
/Applications/Postgres.app/Contents/Versions/18/bin/pg_restore \
  --dbname=<恢复库> --exit-on-error \
  files/qstock_test_qfq_backup_20261205_130837/qfq_and_commit.dump
```

## 工件

```text
files/qfq-acceptance-20120101_20261201/
├── response-fidelity.json
├── mixed-quarantine.json
├── new-listing.json
├── events/<stock_code>.json
├── refresh-reset.json
├── failure-matrix.json
├── refresh-seed/
├── refresh-multi-page/
├── refresh-invalid/
├── reset-qfq-backup.json.gz
├── reset-raw-and-commit.dump
├── incremental-manifest.json
├── incremental-summary.json
├── summary.json
└── failures.csv
```

`summary.json` 分别记录 `code_complete`、`data_processing_complete`、`hard_acceptance_verified` 和 `allow_223`。只有全部阶段通过才可写 `verified=true` 与 `allow_223=true`。58 只混合响应始终只算归档覆盖，不算可用 qfq 覆盖；生产导入、其他源更正和切读均不在本入口授权范围内。

## 最终结果（2026-12-08，#227/#217 硬验收通过）

- 从增量前备份恢复 `qstock_test_qfq_227_20261208`，A/B、refresh/reset、failure-matrix 和三日增量全部完成；12 月 2 日 6 个、3 日 6 个、4 日 6 个事件共 18/18 对账通过。
- `600710` 曾因 `completeness_unverified` 保留 pending，单票复核获得 3,623 行/2 页后经 #227 单票刷新恢复，最终对账通过。
- 独立 postflight 零上游请求：raw_identity 零差异、58 只混合窗口全部保持隔离、新上市 `688845` 初始化 3 行、`688121` 继续存在 1,269 行、全库 pending 为 0。
- 最终证据：`files/qfq-acceptance-227-20120101_20261201/final-summary.json`（`verified=true`、`allow_223=true`）与 `postflight.json`。原始失败摘要和恢复工件均保留。

## 本次结果与纠偏（2026-12-08）

- A、B、refresh/reset、failure-matrix 全部通过；真实 C 完成三日追加 15,656 行、新上市初始化 1 只、写入 18 条事件，`688121` 经单票空响应探针记为 `expected_absent`。
- 2026-12-08 三日全市场事件复核分别返回 7/6/6 条，17 只 mismatch 股票及对照股 `601123` 与既有 18 条事件逐票逐日一致，另有截止日后新上市股票 `688845`；证据为 `files/qfq-event-probe-20261202_20261204/events.json`。
- 17 个 mismatch 中，9 个大误差按“初始 qfq 抓取晚于事件日、基线已包含事件，本地又重复重锚”归 #227 修复；另外 8 个微小精度差也通过 #227 的双日核验与单票刷新路径复核，现行 `1E-9` 双容差不变。
- 当前 `verified=false`、`allow_223=false`。#227 的统一锚核验、必要单票刷新和全部 18 只事件重跑未通过前不得进入 #223，也不得直接在已写入的候选库上重复追赶。

## #227 统一锚核验与恢复（#227/#217，干净库验收通过）

1. 对当前 `qfq_anchor_date` 所属的全部行取 `MAX(created_at)`；先取较大日期范围的全市场事件超集，再按 `anchor < event_date <= MAX(created_at)` 筛选每股候选事件，`created_at` 转东八区日期。
2. 保留现有每日事件逻辑，候选事件按日期升序处理。每轮保存原锚日期，处理后以当前事件点的 qfq/raw 核验原锚定日与当前最后一日，重合时去重。
3. 两日都正确则不再次改价，把该股票全部行的 `qfq_anchor_date` 统一推进到事件日；任一日不正确则单票完整 `qfq-refresh` 至事件日，成功后统一全股锚，失败保留旧版本并写 `reanchor_pending`。无事件新增行继承当前统一锚。
4. 修复后从增量前备份恢复干净隔离库，再重跑 A/B/C 和 postflight；不得用手改 summary 冒充整轮硬验收。

完整证据：`files/qfq-acceptance-20120101_20261201/summary.json`、`incremental-summary.json`、`response-fidelity.json`、`mixed-quarantine.json`、`events/`、`refresh-reset.json`、`failure-matrix.json` 与 `files/qfq-reconcile_20261202..04/`。代码实现、数据处理和硬验收分别记录；当前只有前两项的一部分完成，#217 保持未通过。
