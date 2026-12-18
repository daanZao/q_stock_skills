import io
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path

import psycopg2
import pytest

from qstock_mcp.ledger import record_collection
from qstock_mcp.qfq_backfill import insert_qfq_commit
from qstock_mcp.qfq_backup import backup_qfq, restore_qfq
from qstock_mcp.tools_daily import initialize_daily_qfq

RESET_SQL = Path("scripts/qfq_production_reset.sql")
_POSTGRES_APP_BIN = Path("/Applications/Postgres.app/Contents/Versions/18/bin")
PG_DUMP = shutil.which("pg_dump") or (
    str(_POSTGRES_APP_BIN / "pg_dump")
    if (_POSTGRES_APP_BIN / "pg_dump").exists() else None
)
PG_RESTORE = shutil.which("pg_restore") or (
    str(_POSTGRES_APP_BIN / "pg_restore")
    if (_POSTGRES_APP_BIN / "pg_restore").exists() else None
)


class Adapter:
    name = "baostock"

    def fetch_qfq_daily(self, stock_code, start, end):
        return [{
            "stock_code": "600519", "trade_date": "20240102",
            "open": Decimal("10"), "high": Decimal("11"), "low": Decimal("9"),
            "close": Decimal("10"), "preclose": Decimal("9.5"),
            "volume": 1000, "amount": Decimal("12.34"), "adjustflag": 2,
            "turnover_rate": Decimal("1.25"), "tradestatus": 1,
            "change_percent": Decimal("0.5"), "isST": 0,
        }]


RAW_COLUMNS = (
    "stock_code", "trade_date", "open", "high", "low", "close", "preclose",
    "volume", "amount", "turnover_rate", "tradestatus", "change_percent", "source",
)
COMMIT_COLUMNS = (
    "run_id", "stock_code", "target_hash", "pre_hash", "rows", "first_date",
    "last_date", "anchor_date", "window_start", "window_end", "committed_at",
)


def _copy_out(cur, table, columns):
    stream = io.StringIO()
    cur.copy_expert(
        f"COPY (SELECT {', '.join(columns)} FROM {table}) TO STDOUT WITH CSV HEADER",
        stream,
    )
    return stream.getvalue()


@pytest.mark.skipif(
    PG_DUMP is None or PG_RESTORE is None,
    reason="pg_dump/pg_restore 不可用时不宣称生产 raw 备份恢复证据",
)
def test_reset_sql_clears_only_explicit_tables_with_confirmation(pg_test, tmp_path):
    assert initialize_daily_qfq(
        "600519", "20240101", "20240131", adapters=[Adapter()]
    )["status"] == "ok"
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high, low,"
            " close, preclose, volume, amount, turnover_rate, tradestatus,"
            " change_percent, source) VALUES ('600519', '20240102', 10, 11, 9,"
            " 10, 9.5, 1000, 12.34, 1.25, 1, 0.5, 'baostock')"
        )
        cur.execute(
            "UPDATE stock_daily_qfq SET adjustment_status='reanchor_pending'"
        )
        insert_qfq_commit(
            cur, run_id="reset-test", stock_code="600519", target_hash="hash",
            pre_hash=None, rows=1, first_date="20240102", last_date="20240102",
            anchor_date="20240102", window_start="20120101", window_end="20240131",
        )
        cur.execute(
            "INSERT INTO stock_qfq_event (stock_code, ex_date, fore_latest,"
            " event_factor, source) VALUES ('600519', '20240102', 1, 1, 'baostock')"
        )
    record_collection(
        conn, trade_date="20240102", section="stock_daily_qfq", status="ok",
        source="baostock", rows=1, detail="reset test", started_at=None,
    )
    conn.commit()
    backup_qfq(conn, tmp_path / "qfq.json.gz")
    dump_path = tmp_path / "raw-and-commit.dump"
    subprocess.run(
        [
            PG_DUMP, pg_test, "--format=custom", "--data-only",
            "--table=public.stock_daily_raw",
            "--table=public.qfq_backfill_commit", f"--file={dump_path}",
        ],
        check=True, capture_output=True, text=True,
    )
    cur = conn.cursor()
    raw_snapshot = _copy_out(cur, "stock_daily_raw", RAW_COLUMNS)
    commit_snapshot = _copy_out(cur, "qfq_backfill_commit", COMMIT_COLUMNS)
    cur.execute("SELECT set_config('qstock.expected_database', current_database(), false)")
    cur.execute("SELECT set_config('qstock.reset_confirmation', 'RESET_RAW_QFQ', false)")
    cur.execute(RESET_SQL.read_text())
    cur.execute(
        "SELECT (SELECT count(*) FROM stock_daily_raw),"
        " (SELECT count(*) FROM stock_daily_qfq),"
        " (SELECT count(*) FROM qfq_backfill_commit),"
        " (SELECT count(*) FROM stock_qfq_event),"
        " (SELECT count(*) FROM collection_log)"
    )
    assert cur.fetchone() == (0, 0, 0, 1, 2)

    subprocess.run(
        [
            PG_RESTORE, f"--dbname={pg_test}", "--data-only", str(dump_path),
        ],
        check=True, capture_output=True, text=True,
    )
    restored = restore_qfq(conn, tmp_path / "qfq.json.gz")
    assert restored["verification"]["ok"] is True
    assert _copy_out(cur, "stock_daily_raw", RAW_COLUMNS) == raw_snapshot
    assert _copy_out(cur, "qfq_backfill_commit", COMMIT_COLUMNS) == commit_snapshot
    cur.execute(
        "SELECT adjustment_status FROM stock_daily_qfq"
        " WHERE stock_code='600519' AND trade_date='20240102'"
    )
    assert cur.fetchone()[0] == "reanchor_pending"
    cur.close()
    conn.close()


def test_reset_sql_rejects_missing_confirmation(pg_test):
    conn = psycopg2.connect(pg_test)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO stock_daily_raw (stock_code, trade_date, source)"
        " VALUES ('600519', '20240102', 'baostock')"
    )
    conn.commit()
    cur.execute("SELECT set_config('qstock.expected_database', current_database(), false)")
    with pytest.raises(Exception, match="reset_confirmation"):
        cur.execute(RESET_SQL.read_text())
    conn.rollback()
    cur.execute("SELECT count(*) FROM stock_daily_raw")
    assert cur.fetchone()[0] == 1
    cur.close()
    conn.close()
