# 直接接口数据冻结导出与恢复手册（#223）

> **#235 历史兼容边界（2026-12-15）**：顶层 `qfq-acceptance` 已决定退役。qfq `direct-export` 只保留既有 #217/#223 冻结链的读取与重导出兼容，不再支持为新数据生成 qfq 冻结交付；既有工件的 `direct-restore` 以及非 qfq 数据族导出保持。`qfq-mixed-import` 仅作为历史 manifest 类型被接受，不提供导入命令。通用备份恢复后的追赶由 #250 承接。顶层命令退出与历史兼容实现由 #235 交付。
>
> **#250/#221 恢复后边界（2026-12-16）**：#250 已实现恢复成功后的轻量基线与有界追赶，历史 #217/#223 证据经显式迁移转成新基线。#221 负责实际备份、恢复、三级恢复保真检查和生产全链路验收，不由本手册的 `direct-restore` 或 #250 测试替代。

这里的“不支持新数据”指现役支持边界：没有新的验收/冻结交付路径；现有校验仍要求调用方提供真实历史工件，本票不新增工件生成时间或防伪判定。

适用场景：把已完成采集并经 #217 硬验收的直接接口数据冻结为唯一输入版本，供 #224 派生验证和 #218 生产导入。导出的是结果行与完整证据链，不是 `qfq-backfill` 的写前备份。上述是 #223 历史交付语义；#235 后 qfq 仅按顶部历史兼容边界使用。

## 1. 边界与完成语义

- 固定入口为 `qstock-scheduler direct-export` 和 `direct-restore`，核心层为 `direct_delivery.py`。导出与恢复均不请求上游。
- 数据族为 `qfq`、`sw`、`zt_pool`、`reference`。各数据族可从不同只读来源库导出到同一报告目录，并分别记录 `source.db_identity`。
- 根 `manifest.json` 在四个数据族均完整且具备生产候选资格前保持 `status=partial`、`delivery_complete=false`。仅含单票/小窗口 Universe 的来源 manifest、少于 10 个交易日的 `zt_pool`、`--allow-partial` 产物都不是完整生产交付。申万官网缺日单独以 `calendar_complete=false` 和 `coverage.missing_days` 披露，不等于来源采集失败。
- 含 `adjustflag=3` 的 qfq 窗口原样导出并保持整窗隔离；`archive_complete` 不表示纯 qfq 完整。任何 pending、未解释缺口、混合提交证据缺失或验收后的较新源数据都会阻止 qfq 导出。
- raw 不补冻结截止日前历史，后续只由 #218 追赶 `(冻结截止日, 恢复目标日]` 并持续追加。
- 冻结导出、派生验证、消费者迁移、生产导入和生产切读分别验收。本票不执行生产写入。

## 2. 冻结导出

### 2.1 qfq 历史冻结链

以下只适用于既有 #217/#223 冻结链的审计与重导出，不为新数据集提供现役冻结交付路径。每个提交台账对应的初始化、历史混合导入或刷新运行都传入一次 `--lineage-report`。`--acceptance-report` 是历史 #217 工件目录，必须含最终 `final-summary.json` 和 `postflight.json`，且明确 `verified=true`、`allow_223=true`、pending 为 0；#235 退役顶层验收命令后，这些文件不可由现役命令重新生成。

```bash
PG_DSN=postgresql://localhost/qstock_test_qfq \
.venv/bin/qstock-scheduler direct-export \
  --family qfq \
  --report-dir files/direct-delivery_20120101_20261204 \
  --acceptance-report files/qfq-acceptance-227-20120101_20261201 \
  --lineage-report '/path/to/original-qfq-backfill' \
  --lineage-report files/qfq-backfill-retry9-20120101_20261201 \
  --lineage-report files/qfq-mixed-import-20120101_20261201 \
  --lineage-report '/path/to/each-refresh-run'
```

导出前以可重复读只读事务固定结果。工具核对 Universe、`stock_list` 快照、窗口、逐票提交台账、响应哈希、validation/commit 哈希和源库最大日期。输出包括：

- `stock_manifest.csv`：逐票行数、首末日期、adjustflag 分布、当前结果业务哈希、锚和隔离状态；
- `data/stocks/<code>.jsonl.gz`：冻结后的完整结果行，而非初始化时旧版本；保留 `created_at/updated_at`，恢复后不改变 #227 的候选事件时间判据；
- `data/stock_list.jsonl.gz`：本次 Universe 的股票清单快照；
- `data/qfq_backfill_commit.jsonl.gz`、`evidence_index.jsonl` 和 `evidence/`：原始响应、校验与提交证据的关联清单；
- `mixed_quarantine.json`、`pending_snapshot.json`、`acceptance/` 和 `lineage/`。

### 2.2 申万、涨停池和参考事实

```bash
# 历史行必须全部为 trend(source=swsresearch)，截止日必须为 current(source=NULL) 且有官网台账
PG_DSN=... .venv/bin/qstock-scheduler direct-export \
  --family sw --start 20120101 --end 20261204 \
  --report-dir files/direct-delivery_20120101_20261204

# 每个交易日都必须有 zt_pool 三池（zt/dt/zb）成功/空结果台账；至少 10 个交易日才具备强势股候选输入资格
PG_DSN=... .venv/bin/qstock-scheduler direct-export \
  --family zt_pool --start 20261123 --end 20261204 \
  --report-dir files/direct-delivery_20120101_20261204

# 申万 sw 成分、行业名称和固定交易日历
PG_DSN=... .venv/bin/qstock-scheduler direct-export \
  --family reference --start 20120101 --end 20261204 \
  --report-dir files/direct-delivery_20120101_20261204
```

申万历史不混入 current、自算结果或当前成分回看；`archive_complete` 只证明已验证 Universe 的 trend/current 实际发布结果及来源链完整，`calendar_complete` 才表示请求窗口逐交易日无缺口。官网缺日不阻止直接数据交付，但必须保留 `coverage.missing_days`，不得自算或插值；替代源与算法研究归 #228。`zt_pool` 只声明台账可证明的连续窗口，不宣称 2012 以来完整。参考事实单独记录来源、行数和哈希，不能复用 qfq manifest 代替。

`--allow-partial` 只允许保留申万或涨停池的中间审计产物，输出仍为 limited/partial。恢复默认拒绝；只有在 `qstock_test*` 做中间合并时可对 `direct-restore` 再显式传 `--allow-partial`，qfq 和生产目标始终禁止。部分产物不能进入最终完整交付或生产提升。

不足 10 日但逐日台账完整的 `zt_pool` 也属于 `archive_complete=true`、`production_candidate=false` 的 limited 归档，可在测试库恢复演练；它同样不能使根清单成为完整生产交付。

## 3. 工件结构

```text
manifest.json
families/<family>/manifest.json
families/<family>/data/*.jsonl.gz
families/qfq/stock_manifest.csv
families/qfq/evidence_index.jsonl
families/qfq/evidence/<run_id>/<code>/{response.json.gz,validation.json,commit.json}
families/qfq/{mixed_quarantine.json,pending_snapshot.json}
families/sw/data/{market_boards,collection_log}.jsonl.gz
families/zt_pool/data/{zt_pool,collection_log}.jsonl.gz
families/reference/trading_calendar.json
restore_reports/<family>-<time>-<id>.json
```

JSONL 工件首行声明 schema、表和列，后续每行是一份记录。每个文件同时保存压缩文件 SHA256 与规范化内容 SHA256；qfq 另保留 `sha256-canonical-v1` 逐票业务哈希。恢复不复用旧 `qfq-restore` 的弱信任链。

## 4. 跨测试库恢复演练

目标库必须先建立项目 schema。dry-run 与正式恢复使用同一套工件、Universe、窗口、目标冲突和新鲜度检查；dry-run 数据库写入为 0。

```bash
export PG_DSN=postgresql://localhost/qstock_test_direct_restore

.venv/bin/qstock-scheduler direct-restore \
  --family qfq --report-dir files/direct-delivery_20120101_20261204 --dry-run

.venv/bin/qstock-scheduler direct-restore \
  --family qfq --report-dir files/direct-delivery_20120101_20261204
```

`sw`、`zt_pool`、`reference` 用相同形式逐族恢复。默认要求目标冻结窗口为空；目标已有更新日期返回 `stale_artifact`，业务键或台账冲突返回 `target_conflict`。qfq 的非空 `stock_list` 必须与冻结 Universe 完全一致且不会因恢复被改写；空表才插入快照。

正式恢复在一个可序列化事务中写入并独立回读，重算行数、内容哈希和 qfq 逐票业务哈希。任何差异整体回滚。结果写 `restore_reports/`，记录来源与目标 `db_identity`、窗口、Universe 哈希和核验结果，不记录 DSN。

## 5. 生产提升预检（#218 操作者执行）

本手册不授权生产执行。#218 开始前由操作者独立确认并记录：

| 项目 | 必须核对的内容 |
| --- | --- |
| 停写与锁 | 停止 daily/morning/close、qfq 追加/刷新及其他写入方；确认目标库与实例锁状态 |
| 来源产物 | 根 manifest 为完整交付；来源 db_identity、run_id、实现版本、Universe、窗口和全部文件哈希匹配 |
| 数据边界 | 默认 20120101、实际冻结截止日、可用 qfq 与混合隔离数量、pending 快照、raw 不补历史 |
| 目标与冲突 | 当前库名、目标表最大日期、业务键冲突、stock_list 差异、新鲜度和 schema |
| 写入与上限 | 计划写入表、预计行数、耗时上限、串行约束；导出/恢复本身上游请求为 0 |
| 备份与回滚 | 按 `qfq-production-reset.md` 完成 raw、qfq、提交台账备份并验证恢复路径 |

生产恢复还要求根清单 `delivery_complete=true` 和显式 `QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true`。该开关只由 #218 操作者在人工确认后设置，实现 agent 不执行。

生产导入后逐票复核行数、首末日期和业务哈希，保留混合隔离。回滚使用重置前的 raw/qfq/commit 备份，不用重新抓取代替回滚；恢复完成不等于消费者迁移或 #219 切读完成。

## 6. 验证

```bash
.venv/bin/pytest -q tests/cli/test_direct_delivery.py
.venv/bin/mypy src/qstock_cli/direct_delivery.py src/qstock_cli/scheduler.py
```

测试使用真实 `qstock_test*` 跨数据库，覆盖 dry-run 零写入、正式恢复、独立哈希重算、目标冲突、新鲜度、写后核验失败回滚、pending/硬验收/混合证据阻断，以及申万 trend/current、THS 逐日台账和参考事实恢复。
