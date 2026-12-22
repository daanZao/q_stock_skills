# 人工生产重置操作手册（#214）

适用场景：操作者已决定废弃当前 raw/qfq 覆盖，并由 #218 导入 #223 已冻结、验收的默认 2012 以来 qfq 产物，再追赶冻结后的有界缺口。raw 不补冻结截止日之前的历史；只在导入后追赶冻结截止日至恢复目标日的数据并持续积累。常规 backfill/refresh 不执行本流程，仍使用完整单票响应后的事务替换。

> **2026-12-09 #223 工件更新**：固定 `direct-export` / `direct-restore` 已交付；生产仍须等待根清单 `delivery_complete=true`，并由 #218 操作者独立确认。现有 `qfq-restore` 继续只承担写前版本恢复，不是生产提升工具。

## 1. 角色与硬边界

- #214 只交付 SQL 和手册；实现 agent 不执行生产清表或生产 refresh。
- 生产执行归 #218，必须由操作者独立确认。清表前停止相关服务及 morning/close/qfq-catchup 等写入方。
- 从清表开始，到 #218 导入/追赶和 #219 切读验收完成前保持停服；`stock_daily_qfq` 无数据即不提供服务，不启用第二套价格服务，不增加程序空表检测。
- 固定 SQL：`scripts/qfq_production_reset.sql`。它只清 `stock_daily_raw`、`stock_daily_qfq`、`stock_minute60_qfq`、`stock_weekly_qfq`、`qfq_backfill_commit`（#367 起扩为五表），不使用 `CASCADE`；**保留 `stock_minute60_raw`**（不复权上游原始事实、不依赖日线 qfq/锚，避免 5,228 个动作重抓）；保留 `stock_qfq_event`、`collection_log` 等现役审计。active schema 只创建现役表。多频率归属与清后重建边界见 [多频率 K 线 CLI 手册](minute-weekly-qfq-cli.md) §7 与数据库字典 §3.3。
- 清空 qfq 造成的零 pending 不是健康证据。清表后禁止旧 manifest/resume；生产导入必须使用 #223 新冻结的交付工件和独立审计，不得续跑旧回填。

## 2. 预检

由操作者设置目标库和本次工件目录，以下示例不执行任何写操作：

```bash
export PG_DSN='postgresql://localhost/目标库'
export EXPECTED_DB='目标库名'
export RUN_DIR='files/qfq-production-reset-YYYYMMDDTHHMMSSZ'
mkdir -p "$RUN_DIR"
psql "$PG_DSN" --set=ON_ERROR_STOP=1 -c \
  "SELECT current_database(), count(*) FROM stock_daily_raw GROUP BY 1"
psql "$PG_DSN" --set=ON_ERROR_STOP=1 -c \
  "SELECT current_database(), count(*), min(trade_date), max(trade_date) FROM stock_daily_qfq GROUP BY 1"
psql "$PG_DSN" --set=ON_ERROR_STOP=1 -c \
  "SELECT count(*) FILTER (WHERE adjustment_status IS NOT NULL) AS pending, count(*) AS rows FROM stock_daily_qfq"
psql "$PG_DSN" --set=ON_ERROR_STOP=1 -c \
  "SELECT count(*) AS commit_rows FROM qfq_backfill_commit"
```

核对目标库、当前最大日期、pending、提交台账、并发停止状态和工件目录。任何不符即停止。

## 3. 备份

### raw

使用 PostgreSQL 自定义格式保存完整表数据：

```bash
pg_dump "$PG_DSN" --format=custom --data-only \
  --table=public.stock_daily_raw --file="$RUN_DIR/stock_daily_raw.dump"
```

### qfq

```bash
.venv/bin/python - <<'PY'
from pathlib import Path
from qstock_core.runtime.db import connect
from qstock_cli.qfq_backup import backup_qfq
import os

conn, err = connect()
if err:
    raise SystemExit(err)
try:
    result = backup_qfq(
        conn,
        Path(os.environ["RUN_DIR"]) / "qfq_backup_reset.json.gz",
        run_id="production-reset",
    )
    print(result)
finally:
    conn.close()
PY
```

保存输出中的行数、每票哈希和备份路径。恢复使用固定 `qstock-scheduler qfq-restore`。

### 提交台账

```bash
psql "$PG_DSN" --set=ON_ERROR_STOP=1 -c \
  "\\COPY (SELECT run_id, stock_code, frequency, target_hash, pre_hash, rows, first_date, last_date, anchor_date, window_start, window_end, committed_at FROM qfq_backfill_commit ORDER BY run_id, stock_code, frequency) TO '$RUN_DIR/qfq_backfill_commit.csv' WITH CSV HEADER"
```

## 4. 清表

再次确认已停服、备份可读，然后由操作者执行：

```bash
export PGOPTIONS="-c qstock.expected_database=$EXPECTED_DB -c qstock.reset_confirmation=RESET_RAW_QFQ"
psql "$PG_DSN" --set=ON_ERROR_STOP=1 -f scripts/qfq_production_reset.sql
unset PGOPTIONS
```

SQL 会拒绝数据库名不符或确认令牌缺失的执行，并在事务内复核五表为零（`stock_daily_raw`、`stock_daily_qfq`、`stock_minute60_qfq`、`stock_weekly_qfq`、`qfq_backfill_commit`）；**`stock_minute60_raw` 按设计保留**（不复权上游原始事实，避免重抓），清后须显式重建 `stock_minute60_qfq`/`stock_weekly_qfq`，且旧 manifest/resume 禁止。清后记录五表行数、`stock_minute60_raw` 保留行数、schema 保留情况以及 `stock_qfq_event`、`collection_log` 和其他表未受影响的证据。

## 5. 导入、追赶与恢复服务

1. 保持停服，由 #218 使用 #223 的 `direct-restore` 固定工件导入已验收响应归档与可用 qfq。导入前执行 dry-run，核对来源 manifest/db_identity、Universe、冻结截止日、内容哈希、目标库、新鲜度和冲突；混合响应必须保留 `adjustflag` 与整窗隔离，不能把归档覆盖宣称为纯 qfq 完整。不得用现有 `qfq-restore` 或写前 backup 替代结果冻结产物。操作契约见 `docs/direct-delivery-cli.md`。
2. 不补冻结截止日之前的 raw。导入后逐日追赶 `(冻结截止日, 恢复目标日]` 的权威 raw 和事件集：无事件行以 `raw_identity` 追加并继承当前统一锚；有事件股票保留现有逻辑，按 #227 以 `qfq_anchor_date + MAX(created_at)` 筛选候选并核验原锚定日与当前最后一日，通过统一推进全股锚，失败则单票完整刷新；新增上市股票走显式单票初始化；含 `3` 的混合响应窗口不得重锚或借追赶解除隔离；不得从 qfq 反推 raw。固定入口、生产开关、备份与 `--resume` 契约见 `docs/qfq-catchup-cli.md`。#227/#217 的干净库重跑已通过；生产追赶仍由 #218 独立预检、人工确认和执行，不随本次验收自动授权。
3. 追赶后核验 qfq/raw 实际覆盖、混合响应隔离清单和全部未决 pending。隔离不属于 pending，不进入自动补偿；派生输入发生变化时，用 #224 已验证代码重算受影响结果，不导入陈旧派生快照。
4. #219 完成查询、消费者、混合响应隔离、pending 和真实场景验收后才恢复服务；含 `3` 窗口必须继续整窗不可用。清表期间不得启用第二套价格服务。

## 6. 回滚

若新导入/追赶尚未开始或已明确需要回到重置前版本，保持停服，使用同一 SQL 再次清除未验收的新版本，然后恢复三份备份。先设置本次专属确认令牌并断言目标库；示例固定为历史 #218 的 `qstock_prod`，库名不符或确认缺失时不得执行任何恢复命令：

```bash
export EXPECTED_DB=qstock_prod
read -r -p '输入 RESTORE_QSTOCK_PROD 确认恢复 qstock_prod: ' QSTOCK_RESTORE_CONFIRM
actual_db="$(psql "$PG_DSN" -Atqc 'SELECT current_database()')"
[ "$actual_db" = "$EXPECTED_DB" ] || { echo "目标库不符: $actual_db"; exit 1; }
[ "$QSTOCK_RESTORE_CONFIRM" = "RESTORE_QSTOCK_PROD" ] || { echo "缺少恢复确认"; exit 1; }
PGOPTIONS="-c qstock.expected_database=$EXPECTED_DB -c qstock.reset_confirmation=RESET_RAW_QFQ" \
  psql "$PG_DSN" --set=ON_ERROR_STOP=1 -f scripts/qfq_production_reset.sql
pg_restore --dbname="$PG_DSN" --data-only "$RUN_DIR/stock_daily_raw.dump"
qstock-scheduler qfq-restore --backup "$RUN_DIR/qfq_backup_reset.json.gz"
psql "$PG_DSN" --set=ON_ERROR_STOP=1 -c \
  "\\COPY qfq_backfill_commit (run_id, stock_code, frequency, target_hash, pre_hash, rows, first_date, last_date, anchor_date, window_start, window_end, committed_at) FROM '$RUN_DIR/qfq_backfill_commit.csv' WITH CSV HEADER"
```

恢复后逐票比较 raw/qfq/提交台账的行数、首末日期、业务哈希和 pending 快照；不一致则继续停止，不开始新的导入或追赶。`collection_log` 保留追加审计，不因回滚删除。**多频率补充（#367 起）**：上述 §3/§6 的导出/恢复命令只覆盖日线 raw/qfq/台账；`stock_minute60_qfq` 与 `stock_weekly_qfq` 被重置清空，而 `stock_minute60_raw` 保留——若库内已有分钟/周线数据，回滚或恢复服务前须用 `restore-backup` 全库备份恢复这两表，或按 [多频率 K 线 CLI 手册](minute-weekly-qfq-cli.md) §7/§9 显式重建（新运行，禁止旧 manifest/resume）。

## 7. 隔离测试证据边界

`tests/cli/test_qfq_production_reset.py` 只在 `qstock_test*` 验证确认门禁、三表清理、审计保留，以及 raw/commit 的真实 `pg_dump/pg_restore` 和 qfq 逻辑备份恢复后的行数、日期、哈希与 pending 一致性。测试优先使用 PATH 中的工具，本机另发现 Postgres.app 18 的 `/Applications/Postgres.app/Contents/Versions/18/bin/`；工具均不可用时该恢复测试显式 skip，不伪装通过。

2026-11-28 已在 `qstock_test` 用上述 Postgres.app 工具完成小样本恢复演练，并据此修正 `pg_restore --dbname` 参数；仅含表数据的 custom dump 在恢复端不重复传 `--table`，由 dump 端限定表范围。该证据不连接、不写入生产库；生产执行前仍须由操作者验证目标环境的工具可用性和恢复路径。
