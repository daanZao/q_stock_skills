"""历史混合 qfq 窗口的现役隔离行为回归（#235）。"""

import psycopg2

from qstock_mcp.adapters.baostock_adapter import map_qfq_rows
from qstock_mcp.qfq_backfill import FIELDS, business_hash
from qstock_mcp.qfq_backup import backup_qfq, restore_qfq
from qstock_mcp.repository import insert_qfq_commit, replace_daily_qfq_rows
from qstock_core.read_model.repository import select_qfq_business_rows
from qstock_mcp.tools_daily import append_daily_qfq, initialize_daily_qfq
from qstock_core.read_model.daily import query_daily_qfq

_CODE = "600519"
_START = "20240101"
_END = "20240131"
_MIXED_RUN_ID = "qfq-20261205T035137Z-8f15916a"
_DAYS = ["2024-01-02", "2024-01-03"]


def _mixed_rows(adjustflags=(3, 2)):
    raw_rows = [
        [
            day, "sh.600519", "10.1234567891", "11.1234567891",
            "9.1234567891", "10.1234567891", "9.8765432109", "1000",
            "123456.7890", str(adjustflag), "1.25", "1", "0.50", "0",
        ]
        for day, adjustflag in zip(_DAYS, adjustflags)
    ]
    return [
        {
            **row,
            "source": "baostock",
            "value_origin": "upstream_qfq",
            "qfq_anchor_date": None,
            "adjustment_status": None,
        }
        for row in map_qfq_rows(list(FIELDS), raw_rows)
    ]


def _seed_mixed_window(dsn):
    rows = _mixed_rows()
    target_hash = business_hash(rows)
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            replace_daily_qfq_rows(
                cur, _CODE, _START, _END, rows, "baostock", anchor=None,
            )
            insert_qfq_commit(
                cur, run_id=_MIXED_RUN_ID, stock_code=_CODE,
                target_hash=target_hash, pre_hash=None, rows=len(rows),
                first_date="20240102", last_date="20240103", anchor_date=None,
                window_start=_START, window_end=_END,
            )
        conn.commit()
    finally:
        conn.close()
    return rows


def _insert_raw_day(dsn, trade_date):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high, low,"
                " close, preclose, volume, amount, turnover_rate, tradestatus,"
                " change_percent, source) VALUES ('600519', %s, 20, 21, 19,"
                " 20, 10, 100, 2000, 1, 1, 100, 'baostock')",
                (trade_date,),
            )
        conn.commit()
    finally:
        conn.close()


class _EventAdapter:
    name = "baostock"

    def __init__(self):
        self.factor_calls = []

    def fetch_qfq_daily_events(self, trade_date):
        return [{"stock_code": _CODE, "ex_date": trade_date}]

    def fetch_qfq_factor_history(self, stock_code, start, end):
        self.factor_calls.append((stock_code, start, end))
        raise AssertionError("混合窗口不得进入因子重锚")


class _NoEventAdapter:
    name = "baostock"

    def fetch_qfq_daily_events(self, trade_date):
        return []

    def fetch_qfq_factor_history(self, stock_code, start, end):
        raise AssertionError("无事件不得请求因子")


class _PureQfqAdapter:
    name = "baostock"

    def fetch_qfq_daily(self, stock_code, start, end):
        raw_rows = [
            [
                day, "sh.600519", "10.1234567891", "11.1234567891",
                "9.1234567891", "10.1234567891", "9.8765432109", "1000",
                "123456.7890", "2", "1.25", "1", "0.50", "0",
            ]
            for day in _DAYS
        ]
        return map_qfq_rows(list(FIELDS), raw_rows)


def test_mixed_window_event_append_persists_raw_identity_but_blocks_reanchor(
    pg_test,
):
    _seed_mixed_window(pg_test)
    conn = psycopg2.connect(pg_test)
    try:
        before = select_qfq_business_rows(conn, _CODE, _START, "20240103")
    finally:
        conn.close()
    _insert_raw_day(pg_test, "20240104")
    adapter = _EventAdapter()

    result = append_daily_qfq(_CODE, "20240104", adapters=[adapter])

    assert result["status"] == "error"
    assert result["error_kind"] == "mixed_adjustflag", result
    assert result["rows_upserted"] == 1
    assert result["event_applied"] is False
    assert result["reanchored_rows"] == 0
    assert "reanchor_pending" not in str(result)
    assert adapter.factor_calls == []
    conn = psycopg2.connect(pg_test)
    try:
        after = select_qfq_business_rows(conn, _CODE, _START, "20240103")
        with conn.cursor() as cur:
            cur.execute(
                "SELECT adjustflag, value_origin, qfq_anchor_date, adjustment_status"
                " FROM stock_daily_qfq WHERE stock_code=%s AND trade_date='20240104'",
                (_CODE,),
            )
            appended = cur.fetchone()
            cur.execute(
                "SELECT count(*) FROM stock_daily_qfq"
                " WHERE stock_code=%s AND adjustment_status IS NOT NULL",
                (_CODE,),
            )
            pending_count = cur.fetchone()[0]
            cur.execute(
                "SELECT count(*) FROM stock_qfq_event"
                " WHERE stock_code=%s AND ex_date='20240104'",
                (_CODE,),
            )
            event_count = cur.fetchone()[0]
    finally:
        conn.close()

    assert after == before
    assert appended == (2, "raw_identity", None, None)
    assert pending_count == 0
    assert event_count == 0


def test_pure_qfq_initialize_replaces_mixed_window_and_clears_quarantine(pg_test):
    _seed_mixed_window(pg_test)
    assert query_daily_qfq(_CODE, start=_START, end=_END)["error_kind"] == "mixed_adjustflag"

    restored = initialize_daily_qfq(
        _CODE, start=_START, end=_END, adapters=[_PureQfqAdapter()],
    )

    assert restored["status"] == "ok", restored
    assert restored["rows_upserted"] == 2
    queried = query_daily_qfq(_CODE, start=_START, end=_END)
    assert queried["status"] == "ok", queried
    assert queried["count"] == 2
    assert {row["adjustflag"] for row in queried["rows"]} == {2}
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM stock_daily_qfq"
                " WHERE stock_code=%s AND adjustflag=3",
                (_CODE,),
            )
            assert cur.fetchone()[0] == 0
    finally:
        conn.close()


def test_no_event_append_is_allowed_and_mixed_query_stays_quarantined(pg_test):
    _seed_mixed_window(pg_test)
    _insert_raw_day(pg_test, "20240104")

    result = append_daily_qfq(_CODE, "20240104", adapters=[_NoEventAdapter()])

    assert result["status"] == "ok", result
    assert result["rows_upserted"] == 1
    assert result["event_applied"] is False
    assert result["event_processed"] is False
    assert result["reanchored_rows"] == 0
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT adjustflag, value_origin, adjustment_status"
                " FROM stock_daily_qfq WHERE stock_code=%s AND trade_date='20240104'",
                (_CODE,),
            )
            assert cur.fetchone() == (2, "raw_identity", None)
    finally:
        conn.close()
    queried = query_daily_qfq(_CODE, start=_START, end=_END)
    assert queried["status"] == "error"
    assert queried["error_kind"] == "mixed_adjustflag"
    assert queried["count"] == 0
    assert queried["rows"] == []


def test_mixed_backup_and_restore_preserve_adjustflag_and_quarantine(pg_test, tmp_path):
    _seed_mixed_window(pg_test)
    conn = psycopg2.connect(pg_test)
    try:
        backup = backup_qfq(conn, tmp_path / "mixed-backup", stock_codes=[_CODE])
        assert backup["status"] == "ok"
        assert backup["rows"] == 2
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM stock_daily_qfq WHERE stock_code=%s", (_CODE,),
            )
        conn.commit()
        restored = restore_qfq(conn, tmp_path / "mixed-backup")
        rows = select_qfq_business_rows(conn, _CODE, _START, _END)
    finally:
        conn.close()

    assert restored["status"] == "ok"
    assert restored["verification"]["ok"] is True
    assert [row["adjustflag"] for row in rows] == [3, 2]
    assert {row["qfq_anchor_date"] for row in rows} == {None}
    assert {row["adjustment_status"] for row in rows} == {None}
    queried = query_daily_qfq(_CODE, start=_START, end=_END)
    assert queried["status"] == "error"
    assert queried["error_kind"] == "mixed_adjustflag"
