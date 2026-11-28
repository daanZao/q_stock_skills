# 人工生产重置操作手册（#214）

适用场景：操作者已决定废弃当前 raw/qfq 覆盖，并由 #218 重建默认 2012 以来的 qfq。重置后不补历史 raw；恢复采集后只积累新 raw。常规 backfill/refresh 不执行本流程，仍使用完整单票响应后的事务替换。

## 1. 角色与硬边界

- #214 只交付 SQL 和手册；实现 agent 不执行生产清表或生产 refresh。
- 生产执行归 #218，必须由操作者独立确认。清表前停止相关服务及 daily/morning/close 等写入方。
- 从清表开始，到 #218 回填和 #219 切读验收完成前保持停服；`stock_daily_qfq` 无数据即不提供服务，不回退 legacy/hfq，不增加程序空表检测。
- 固定 SQL：`scripts/qfq_production_reset.sql`。它只清 `stock_daily_raw`、`stock_daily_qfq`、`qfq_backfill_commit`，不使用 `CASCADE`；保留 `stock_qfq_event`、`collection_log` 和 legacy/hfq/state。
- 清空 qfq 造成的零 pending 不是健康证据。清表后禁止旧 manifest/resume，重建必须使用新 run/report。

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
psql "$PG_DSN" --set=ON_ERROR_STOP=1 -c \
  "SELECT id, mode, updated_at FROM stock_adjustment_switch_state"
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
from qstock_mcp.db import connect
from qstock_mcp.qfq_backup import backup_qfq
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
  "\\COPY (SELECT run_id, stock_code, target_hash, pre_hash, rows, first_date, last_date, anchor_date, window_start, window_end, committed_at FROM qfq_backfill_commit ORDER BY run_id, stock_code) TO '$RUN_DIR/qfq_backfill_commit.csv' WITH CSV HEADER"
```

## 4. 清表

再次确认已停服、备份可读，然后由操作者执行：

```bash
export PGOPTIONS="-c qstock.expected_database=$EXPECTED_DB -c qstock.reset_confirmation=RESET_RAW_QFQ"
psql "$PG_DSN" --set=ON_ERROR_STOP=1 -f scripts/qfq_production_reset.sql
unset PGOPTIONS
```

SQL 会拒绝数据库名不符或确认令牌缺失的执行，并在事务内复核三表为零。清后记录三表行数、schema 保留情况以及 `stock_qfq_event`、`collection_log` 和其他表未受影响的证据。

## 5. 重建与恢复服务

1. 保持停服，由 #218 使用新工件执行生产 qfq 回填：

   ```bash
   QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true \
     qstock-scheduler qfq-backfill --all --start 20120101 --end YYYYMMDD \
     --max-runtime-seconds 7200 --backup-dir "$RUN_DIR/backfill-backup" \
     --report-dir "$RUN_DIR/backfill"
   ```

2. 不补历史 raw。只有在获批的恢复采集时点之后才重新启用 daily/morning，raw 从此向前积累；不得从 qfq 反推历史。
3. #219 完成查询、消费者、pending 和真实场景验收后才恢复服务。清表期间不得回退 legacy/hfq。

## 6. 回滚

若新回填尚未开始或已明确需要回到重置前版本，保持停服，使用同一 SQL 再次清除未验收的新版本，然后恢复三份备份：

```bash
pg_restore --dbname="$PG_DSN" --data-only "$RUN_DIR/stock_daily_raw.dump"
qstock-scheduler qfq-restore --backup "$RUN_DIR/qfq_backup_reset.json.gz"
psql "$PG_DSN" --set=ON_ERROR_STOP=1 -c \
  "\\COPY qfq_backfill_commit (run_id, stock_code, target_hash, pre_hash, rows, first_date, last_date, anchor_date, window_start, window_end, committed_at) FROM '$RUN_DIR/qfq_backfill_commit.csv' WITH CSV HEADER"
```

恢复后逐票比较 raw/qfq/提交台账的行数、首末日期、业务哈希和 pending 快照；不一致则继续停止，不开始新的回填。`collection_log` 保留追加审计，不因回滚删除。

## 7. 隔离测试证据边界

`tests/test_qfq_production_reset.py` 只在 `qstock_test*` 验证确认门禁、三表清理、审计保留，以及 raw/commit 的真实 `pg_dump/pg_restore` 和 qfq 逻辑备份恢复后的行数、日期、哈希与 pending 一致性。测试优先使用 PATH 中的工具，本机另发现 Postgres.app 18 的 `/Applications/Postgres.app/Contents/Versions/18/bin/`；工具均不可用时该恢复测试显式 skip，不伪装通过。

2026-11-28 已在 `qstock_test` 用上述 Postgres.app 工具完成小样本恢复演练，并据此修正 `pg_restore --dbname` 参数；仅含表数据的 custom dump 在恢复端不重复传 `--table`，由 dump 端限定表范围。该证据不连接、不写入生产库；生产执行前仍须由操作者验证目标环境的工具可用性和恢复路径。
