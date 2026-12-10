"""stock_daily tradestatus 列与 baostock 权威停牌状态（issue #80）。

- stock_daily 加 tradestatus 列（DDL 迁移幂等、现库不丢数据）；
- baostock 路径写入权威停牌状态（0 停牌/1 正常），其他路径为 null。
"""

import psycopg2
from psycopg2.extras import execute_values

from qstock_mcp.adapters.baostock_adapter import map_baostock_rows
from qstock_mcp.db import ensure_schema
from qstock_mcp.tools_daily import query_daily_qfq

from conftest import reset_test_schema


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


# ---------------------------------------------------------------- DDL 迁移


def test_schema_has_tradestatus_column(pg_test):
    _init(pg_test)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT data_type FROM information_schema.columns"
            " WHERE table_name = 'stock_daily' AND column_name = 'tradestatus'"
        )
        assert cur.fetchone()[0] == "integer"
    conn.close()


def test_existing_db_migration_keeps_data(pg_test):
    """现库迁移：旧形态表（无 tradestatus 列）加列不丢数据，幂等重跑。"""
    reset_test_schema(pg_test)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE stock_daily (
                id bigserial PRIMARY KEY,
                stock_code text NOT NULL,
                trade_date text NOT NULL,
                open real, high real, low real, close real,
                volume bigint, amount double precision,
                amplitude real, change_percent real, change_amount real,
                turnover_rate real,
                adj text NOT NULL DEFAULT 'qfq',
                source text,
                created_at timestamp DEFAULT CURRENT_TIMESTAMP,
                updated_at timestamp DEFAULT CURRENT_TIMESTAMP,
                CONSTRAINT stock_daily_code_date_adj_key
                    UNIQUE (stock_code, trade_date, adj)
            )
            """
        )
        cur.execute(
            "INSERT INTO stock_daily (stock_code, trade_date, close, adj, source)"
            " VALUES ('600519', '20261013', 1700.0, 'qfq', 'akshare')"
        )
    conn.commit()
    ensure_schema(conn)
    ensure_schema(conn)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT close, tradestatus FROM stock_daily"
            " WHERE stock_code = '600519' AND trade_date = '20261013'"
        )
        close, tradestatus = cur.fetchone()
    conn.close()
    assert close == 1700.0
    assert tradestatus is None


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
