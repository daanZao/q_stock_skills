# 生产冻结后 qfq 缺口追赶手册（#218）

> **#235/#250 边界（2026-12-15）**：顶层 `qfq-acceptance` 已由 #235 退役，本命令保持；其增量外层现位于 `qfq_catchup_gate.py`，对应测试为 `tests/test_qfq_catchup.py`。当前命令仍只支持既有 #217/#223 固定冻结基线，首轮要求历史验收、交付 manifest 及空 raw/event；任意已验证 PostgreSQL 备份（尤其已有 raw/event）恢复后的通用追赶尚未交付，由 #250 承接并阻塞 #221。

适用场景：已将 #223 验收的冻结 qfq 产物导入生产，需要追赶 `(冻结截止日, 恢复目标日]` 的权威 raw、逐日事件和 qfq。默认不重抓冻结窗口、不补冻结截止日前 raw，也不从 qfq 反推 raw。这不是任意数据库备份的通用追赶入口。

## 1. 前置与边界

- 操作者已独立确认目标库、窗口和停服安排；生产写入必须显式设置 `QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true`。
- #217 硬验收、#223 冻结交付及四族 `direct-restore` 已完成。CLI 核验 `verified/allow_223`、pending 和完整生产交付；首轮另将库内 qfq 截止日、行数和 Universe 绑定 #223 manifest，并要求 raw 和 `stock_qfq_event` 为空、qfq 最大日期早于追赶起点。
- 运行前停止 daily/morning/close、qfq 追加/刷新及其他写入方。CLI 首次实际抓取自动 acquire baostock 租约，整个命令复用并 finally release；锁冲突即失败，不换源。
- 记录目标库、Universe、冻结截止日、恢复目标日、预计缺口/事件/新增股票、请求上限、写入表、耗时上限和恢复方式。上游保持串行及默认随机 50–888ms 节流；raw、全日事件和缺行探测每个逻辑查询最多 3 次尝试，异常退避 0.5/1.0 秒，连续 3 个逻辑查询连接失败即停止。
- 备份必须存在且能通过 `pg_restore --list`。追赶失败可恢复备份，或使用同一报告目录 `--resume`。

## 2. 执行

```bash
export PG_DSN=postgresql://localhost/qstock_prod
export QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true

.venv/bin/qstock-scheduler qfq-catchup \
  --start 20261207 --end 20261211 \
  --report-dir files/qfq-production-218_20261207_20261211 \
  --backup files/qfq-production-218_20261207_20261211/backup/qstock_prod_before.dump \
  --acceptance-report files/qfq-acceptance-227-20120101_20261201 \
  --source-manifest files/direct-delivery-229_20120101_20261204/manifest.json \
  --max-runtime-seconds 7200
```

#233 起，本命令与 `morning` 复用 `qfq_incremental.run_daily_qfq_increment`；本手册中的备份、证据、生产授权、manifest 和 resume 门禁仍由 `run_incremental_acceptance` 外层执行。#232 独立跟踪的 resume 历史缺行边界不在 #233 中宣称修复。

逐日处理顺序：

1. 获取并整日替换权威 raw，再获取全日事件集；缺行股票逐票确认是否上游确无数据。
2. 已有股票以 `raw_identity` 追加；有事件且未隔离的股票只按 fore 重锚事件日前价格，并执行 #227 候选事件双日核验。
3. 含 `adjustflag=3` 的窗口继续整窗隔离，不重锚、不借追赶解除隔离。
4. raw 中新增上市股票走显式单票初始化。失败保留 pending，并按事件日期升序补偿。

主要写入 `stock_daily_raw`、`stock_daily_qfq`、`stock_qfq_event` 和 `collection_log`；单票恢复时另写 `qfq_backfill_commit`。只有最终 `status=ok` 才表示本轮所有目标日均成功；`partial_error`、超时或熔断均退出 1。

## 3. 失败续跑

```bash
.venv/bin/qstock-scheduler qfq-catchup \
  --start 20261207 --end 20261211 \
  --report-dir files/qfq-production-218_20261207_20261211 \
  --backup files/qfq-production-218_20261207_20261211/backup/qstock_prod_before.dump \
  --acceptance-report files/qfq-acceptance-227-20120101_20261201 \
  --source-manifest files/direct-delivery-229_20120101_20261204/manifest.json \
  --max-runtime-seconds 7200 --resume
```

`--resume` 要求同目录 `incremental-manifest.json` 中的窗口、备份路径和 Universe 完全一致。已有 `incremental-summary.json` 时，无失败的成功交易日跳过；失败日重试。进程在汇总写出前中断时允许重跑未完成状态，raw/qfq/事件按业务键幂等处理。

若失败日需要补写的历史缺行早于同股票已处理的后续事件，追加返回 `error_kind=backfill_after_processed_event`，缺行保持缺失，避免把未应用后续事件的 raw 价格混入 qfq。按 `docs/qfq-cli-design.md` 第 1.2 节对该股票执行人工刷新（截止日不得早于库内最新交易日），核验后再用同一报告目录 `--resume`；不要直接重放已登记事件：

```bash
PG_DSN=... QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true \
  .venv/bin/qstock-scheduler qfq-refresh \
  --code 600519 --end 20261211 \
  --reason "resume 历史缺行晚于已处理事件，人工恢复上游 qfq" \
  --report-dir files/qfq-refresh-600519-20261211 \
  --backup-dir files/qfq-refresh-600519-20261211/backup
```

## 4. 输出与恢复

- `incremental-manifest.json`：首轮基线、窗口、Universe 和备份路径。
- `incremental-summary.json`：逐日追加、新增初始化、隔离、事件、失败、请求估算和续跑跳过情况。
- CLI 最终 JSON：本轮状态、追加数、新增初始化数、事件数、请求估算和报告目录。
- baostock 实际协议消耗以命令结束后的租约/budget 状态为准。

需要回到追赶前版本时保持停服，用固定备份恢复，不能用重新抓取代替回滚。以下示例只恢复历史 #218 的 `qstock_prod`；其他目标必须同时修改 DSN、期望库名和专属确认令牌。任一断言不符即退出，不进入 `pg_restore`：

```bash
export EXPECTED_DB=qstock_prod
read -r -p '输入 RESTORE_QSTOCK_PROD 确认恢复 qstock_prod: ' QSTOCK_RESTORE_CONFIRM
actual_db="$(psql "$PG_DSN" -Atqc 'SELECT current_database()')"
[ "$actual_db" = "$EXPECTED_DB" ] || { echo "目标库不符: $actual_db"; exit 1; }
[ "$QSTOCK_RESTORE_CONFIRM" = "RESTORE_QSTOCK_PROD" ] || { echo "缺少恢复确认"; exit 1; }
pg_restore --dbname="$PG_DSN" --clean --if-exists \
  files/qfq-production-218_20261207_20261211/backup/qstock_prod_before.dump
```

恢复后逐票复核 raw/qfq/commit 行数、首末日期、业务哈希和 pending。完成追赶不等于生产切读；派生输入变化后使用 #224 已验证的公共核心重算受影响结果，#219 验收前继续停服。

## 5. 验证

```bash
.venv/bin/pytest -q tests/test_qfq_incremental.py tests/test_qfq_catchup.py tests/test_qfq_mixed_quarantine.py tests/test_morning_batch.py
.venv/bin/mypy src/qstock_mcp/repository.py src/qstock_mcp/tools_daily.py src/qstock_mcp/qfq_incremental.py src/qstock_mcp/qfq_catchup_gate.py src/qstock_mcp/tools_morning.py src/qstock_mcp/scheduler.py
```
