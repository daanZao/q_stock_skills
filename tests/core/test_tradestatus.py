"""tradestatus 停牌语义：baostock 权威停牌状态与 qfq 查询标注（issue #80）。

旧 stock_daily 的 tradestatus 迁移已随 #234 退出；停牌语义保留在
baostock 映射与对外 qfq 读模型（stock_daily_qfq.tradestatus）。
"""

import psycopg2
from psycopg2.extras import execute_values

from qstock_cli.adapters.baostock_adapter import map_baostock_rows
from tests.support.pg import ensure_schema
from qstock_core.read_model.daily import query_daily_qfq

from tests.support.pg import reset_test_schema


def _init(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()


def _row(date, close=10.0, volume=100.0, change_percent=0.5, tradestatus=None):
    return {
        "trade_date": date,
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "volume": volume,
        "amount": 1000.0,
        "change_percent": change_percent,
        "tradestatus": tradestatus,
    }


def _seed_qfq_rows(pg_test, rows):
    _init(pg_test)
    conn = psycopg2.connect(pg_test)
    cols = (
        "stock_code", "trade_date", "open", "high", "low", "close", "preclose",
        "volume", "amount", "change_percent", "tradestatus", "adjustflag",
        "source", "value_origin", "qfq_anchor_date",
    )
    values = []
    for row in rows:
        values.append([
            "600519", row["trade_date"], row["open"], row["high"], row["low"],
            row["close"], row["close"], row["volume"], row["amount"],
            row["change_percent"], row["tradestatus"], 2, "fake", "upstream_qfq",
            rows[-1]["trade_date"],
        ])
    with conn.cursor() as cur:
        execute_values(
            cur,
            f"INSERT INTO stock_daily_qfq ({', '.join(cols)}) VALUES %s",
            values,
        )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------- active schema


def test_new_schema_has_no_legacy_stock_daily_table(pg_test):
    """#234：active schema 停建旧 stock_daily，tradestatus 语义只走 qfq/baostock。"""
    reset_test_schema(pg_test)
    _init(pg_test)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.stock_daily')")
        assert cur.fetchone()[0] is None
    conn.close()


# ---------------------------------------------------------------- baostock 权威停牌状态


def test_baostock_mapping_tradestatus():
    fields = "date,open,high,low,close,volume,amount,pctChg,tradestatus".split(",")
    rows = [
        ["2026-10-13", "10.0", "10.5", "9.8", "10.2", "12345.0", "125000.5", "2.0", "1"],
        ["2026-10-14", "10.2", "10.2", "10.2", "10.2", "0", "0", "0", "0"],
    ]
    bars = map_baostock_rows(fields, rows)
    assert bars[0]["tradestatus"] == 1
    assert bars[1]["tradestatus"] == 0


def test_baostock_mapping_without_tradestatus_field():
    """旧字段集（无 tradestatus 列）映射为 None，不伪造。"""
    fields = "date,open,high,low,close,volume,amount,pctChg".split(",")
    rows = [["2026-10-13", "10.0", "10.5", "9.8", "10.2", "12345.0", "125000.5", "2.0"]]
    (bar,) = map_baostock_rows(fields, rows)
    assert bar["tradestatus"] is None


# ---------------------------------------------------------------- query_daily_qfq 停牌标注


def test_qfq_query_marks_suspended_by_tradestatus(pg_test):
    _seed_qfq_rows(pg_test, [
        _row("20240102", tradestatus=1),
        _row("20240103", volume=0.0, change_percent=0.0, tradestatus=0),
    ])

    out = query_daily_qfq("600519", start="20240102", end="20240103")

    normal, suspended = out["rows"]
    assert normal["suspended"] is False
    assert normal["suspended_basis"] == "tradestatus"
    assert suspended["suspended"] is True
    assert suspended["suspended_basis"] == "tradestatus"
    assert suspended["tradestatus"] == 0


def test_qfq_query_heuristic_fallback(pg_test):
    _seed_qfq_rows(pg_test, [
        _row("20240102"),
        _row("20240103", volume=None, change_percent=None),
    ])

    out = query_daily_qfq("600519", start="20240102", end="20240103")

    normal, placeholder = out["rows"]
    assert normal["suspended"] is False
    assert normal["suspended_basis"] is None
    assert placeholder["suspended"] is True
    assert placeholder["suspended_basis"] == "heuristic"
    assert placeholder["tradestatus"] is None
