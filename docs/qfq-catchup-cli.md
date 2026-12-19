# 恢复基线后的 qfq 有界追赶手册（#250）

适用场景：数据库备份已经由 #221 或既有运维流程恢复成功，需要从恢复截止日之后追赶权威 raw、逐日事件和 qfq。`qfq-restore-baseline` 只读生成并复验轻量恢复基线，`qfq-catchup` 从基线推导起点并追赶至显式截止日。

实际备份、恢复、现役表定义检查、固定种子 10–20 行内容与哈希抽检、MCP 典型查询及生产全链路验收归 #221，固定入口为 `restore-backup` / `restore-verify`，见 [数据库备份恢复与恢复保真检查手册](restore-acceptance-cli.md)。本手册中的基线检查不替代这些恢复保真证据。

## 1. 前置与安全边界

- 操作者已独立确认目标库、恢复报告、追赶终点和停服安排；生产写入必须显式设置 `QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true`。
- 生产基线必须绑定 `status=ok` 的恢复报告，或通过历史 #217/#223 证据显式迁移。隔离 `qstock_test*` 可用测试场景直接生成基线。
- 基线生成和首轮复验只读数据库、零上游请求；恢复报告或历史证据在生成后发生变化时拒绝追赶。
- 写前备份必须存在且能通过 `pg_restore --list`。运行前停止 daily/morning/close、qfq 追加/刷新及其他写入方。
- CLI 首次实际抓取自动 acquire baostock 租约，整个命令复用并 finally release；上游保持串行、预算、连续连接失败熔断和默认随机 50–888ms 节流。

## 2. 生成恢复基线

### 2.1 已恢复数据库

```bash
export PG_DSN=postgresql://localhost/qstock_prod

.venv/bin/qstock-scheduler qfq-restore-baseline \
  --output files/qfq-restore-250/restore-baseline.json \
  --restore-report files/qfq-restore-221/restore-report.json
```

测试库可省略 `--restore-report`：

```bash
PG_DSN=postgresql://localhost/qstock_test \
  .venv/bin/qstock-scheduler qfq-restore-baseline \
  --output files/qfq-restore-250-test/restore-baseline.json
```

工件记录格式版本、恢复库身份、来源报告路径与哈希、基线日、qfq/raw/event 行数与最大日期、Universe、逐票 qfq 最新交易日、已验证提交水位、pending 和混合隔离清单。它不计算逐票或全表内容哈希。

当前基线格式为 schema 2。#250 生成的 schema 1 不含 `watermark_lags`，首轮追赶和 resume 均返回 `restore_baseline_version_unsupported`；必须对当前库重新运行只读 `qfq-restore-baseline`，不得手工补字段。

设 `T=max(stock_daily_qfq.trade_date)`：

- 非空 raw 最大交易日必须等于 `T`；各股票 qfq 最新交易日默认必须等于 `T`。
- #253 允许证据充分的 `verified_commit_lag`：最新提交台账窗口覆盖 `T`，last/anchor 等于实际水位，行数、首末日和当前窗口业务行哈希一致，且该票无 pending、无混合隔离。符合例外的股票进入 `watermark_lags`，参与首轮复验和基线 SHA256。
- 已验证提交水位只表示完整上游响应止于该日，不表示停牌/退市原因已查明，也不表示历史完整；coverage 缺口仍需披露。无台账、窗口不足、哈希或行元数据不符时仍返回 `qfq_stock_watermark_mismatch`。
- event 最大日期可以早于 `T`，但不得存在晚于 `T` 的事件。
- 空 raw/event 作为显式空状态记录。
- qfq 为空、raw/qfq 不对齐、未证明的逐票水位落后或事件越过 `T` 时，输出失败基线和原因，退出 1，不形成可追赶输入。

### 2.2 显式迁移历史冻结证据

```bash
.venv/bin/qstock-scheduler qfq-restore-baseline \
  --output files/qfq-restore-250/restore-baseline.json \
  --acceptance-report files/qfq-acceptance-227-20120101_20261201 \
  --source-manifest files/direct-delivery-229_20120101_20261204/manifest.json
```

迁移核验 #217 的 `verified/allow_223`、postflight 和 pending，核验 #223 根/族 manifest 哈希、冻结截止日、行数及 Universe，并以当前库内实际状态生成同一格式基线。`--restore-report` 与历史迁移参数互斥。

## 3. 执行有界追赶

```bash
export PG_DSN=postgresql://localhost/qstock_prod
export QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true

.venv/bin/qstock-scheduler qfq-catchup \
  --end 20261211 \
  --report-dir files/qfq-catchup-250_20261205_20261211 \
  --backup files/qfq-catchup-250_20261205_20261211/backup/qstock_prod_before.dump \
  --restore-baseline files/qfq-restore-250/restore-baseline.json \
  --max-runtime-seconds 7200
```

起点取基线日 `T` 的下一自然日，再按现有交易日逻辑展开；`--end` 必填。非法、空或反向窗口退出 1。首轮重新查询数据库并比对基线、已验证提交水位、来源证据和恢复库身份，不匹配时零上游、零写入停止。

逐日处理：

1. 获取并整日替换权威 raw，再获取全日事件集；缺行股票按现有规则确认是否上游确无数据。
2. 已有股票以 `raw_identity` 追加；有事件且未隔离的股票按 fore 重锚事件日前价格，事件业务键防重。
3. pending 按现有顺序补偿；截止 `end` 仍有到期未解决 pending 时，本轮为 `partial_error`。
4. 含 `adjustflag=3` 的窗口继续整窗隔离，不重锚、不借追赶解除隔离。
5. 窗口内出现基线 qfq 中不存在的股票，一律按新增股票处理，只请求当前追赶窗口，不从 `20120101` 回抓恢复点前历史。

主要写入 `stock_daily_raw`、`stock_daily_qfq`、`stock_qfq_event` 和 `collection_log`；单票恢复时另写 `qfq_backfill_commit`。只有最终 `status=ok` 才表示完整成功；`partial_error`、超时或熔断均退出 1。

旧的 `--start`、`--acceptance-report` 和 `--source-manifest` 已从 `qfq-catchup` 停用，传入时返回 `legacy_baseline_migration_required` 并提示先执行显式迁移。

## 4. 同目录 resume

```bash
.venv/bin/qstock-scheduler qfq-catchup \
  --end 20261211 \
  --report-dir files/qfq-catchup-250_20261205_20261211 \
  --backup files/qfq-catchup-250_20261205_20261211/backup/qstock_prod_before.dump \
  --restore-baseline files/qfq-restore-250/restore-baseline.json \
  --max-runtime-seconds 7200 \
  --resume
```

`incremental-manifest.json` 固化基线路径与 SHA256、恢复库身份、基线日、推导起点、显式终点、初始 Universe、测试子集和新增股票。resume 必须全部一致；它不再要求当前库等于恢复基线，而是根据已成功日期和当前库内状态继续。

成功交易日必须仍有 raw/qfq 行，否则返回 `resume_state_conflict`。基线、窗口、备份、Universe 或数据库身份不符返回 `resume_manifest_mismatch`，均零上游、零写入停止。失败日重试，成功日跳过；恢复中间增量状态只能凭相匹配的原运行工件进入 resume。

## 5. 输出、回滚与验证

- `restore-baseline.json`：恢复点事实、来源证据、pending/混合隔离和检查结论。
- `watermark_lags` 内嵌于基线：逐票记录 `verified_commit_lag`、实际水位、提交 run_id、窗口和 target_hash；只允许继续有界追赶，不抹除 coverage 缺口。
- `incremental-manifest.json`：首轮基线与运行身份、窗口、Universe 和新增股票。
- `incremental-summary.json`：逐日追加、新增股票、隔离、事件、未解决 pending、失败、请求估算和 resume 跳过情况。
- CLI 最终 JSON：本轮状态、追加数、新增初始化数、事件数、请求估算和报告目录。

需要回到追赶前版本时保持停服，使用写前备份和独立人工恢复流程；不得用重新抓取代替回滚。实际生产恢复与三级恢复保真检查按 #221 工件执行。

```bash
.venv/bin/pytest -q \
  tests/cli/test_qfq_restore_baseline.py \
  tests/cli/test_qfq_restore_catchup.py \
  tests/cli/test_qfq_catchup.py \
  tests/cli/test_qfq_incremental.py \
  tests/cli/test_qfq_mixed_quarantine.py \
  tests/cli/test_qfq_daily_append.py \
  tests/cli/test_morning_batch.py

.venv/bin/mypy \
  src/qstock_cli/qfq_restore_baseline.py \
  src/qstock_cli/qfq_catchup_gate.py \
  src/qstock_cli/qfq_incremental.py \
  src/qstock_cli/scheduler.py
```
