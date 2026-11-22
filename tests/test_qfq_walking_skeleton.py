import asyncio
import inspect
from decimal import Decimal

import psycopg2
import pytest

from qstock_mcp.adapters import FetchError
from qstock_mcp.db import ensure_schema
from qstock_mcp.tools_daily import (
    initialize_daily_qfq,
    query_daily_qfq,
    query_daily_raw,
)


class FakeQfqAdapter:
    name = "baostock"

    def __init__(self, rows=None, *, error=None):
        self.rows = rows
        self.error = error
        self.calls = []

    def fetch_qfq_daily(self, stock_code, start, end):
        self.calls.append((stock_code, start, end))
        if self.error is not None:
            raise self.error
        return self.rows


def _rows(close="10.1234567891"):
    return [
        {
            "stock_code": "600519",
            "trade_date": day,
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "preclose": "9.8765432109",
            "volume": 123456,
            "amount": Decimal("1234.5678"),
            "adjustflag": 2,
            "turnover_rate": 1.25,
            "tradestatus": 1,
            "change_percent": 0.5,
            "isST": 0,
        }
        for day in ("20240102", "20240103")
    ]


def _init(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()


def _qfq_db_rows(pg_test):
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, close, preclose, volume, amount, adjustflag,"
            " is_st, source, value_origin, qfq_anchor_date, adjustment_status"
            " FROM stock_daily_qfq ORDER BY trade_date"
        )
        rows = cur.fetchall()
    conn.close()
    return rows


def test_initialize_qfq_is_complete_idempotent_and_queryable(pg_test):
    _init(pg_test)
    adapter = FakeQfqAdapter(_rows())
    kwargs = dict(stock_code="600519", start="20050101", end="20240131", adapters=[adapter])

    first = initialize_daily_qfq(**kwargs)
    second = initialize_daily_qfq(**kwargs)

    assert first["status"] == second["status"] == "ok"
    assert first["tool"] == "initialize_daily_qfq"
    assert "adj" not in first["params"]
    assert first["rows_upserted"] == 2
    assert first["data_range"] == {"start": "20240102", "end": "20240103"}
    assert adapter.calls == [
        ("600519", "20050101", "20240131"),
        ("600519", "20050101", "20240131"),
    ]
    db_rows = _qfq_db_rows(pg_test)
    assert len(db_rows) == 2
    assert db_rows[0] == (
        "20240102",
        Decimal("10.1234567891"),
        Decimal("9.8765432109"),
        123456,
        pytest.approx(1234.5678),
        2,
        0,
        "baostock",
        "upstream_qfq",
        "20240103",
        None,
    )

    result = query_daily_qfq("600519", start="20050101", end="20240131")
    assert result["status"] == "ok"
    assert result["tool"] == "query_daily_qfq"
    assert "adj" not in result["params"]
    assert result["count"] == 2
    assert result["adjustment_pending"] is False
    row = result["rows"][0]
    assert row["close"] == pytest.approx(10.1234567891)
    assert row["preclose"] == pytest.approx(9.8765432109)
    assert row["amount"] == pytest.approx(1234.5678)
    assert row["volume"] == 123456
    assert row["adjustflag"] == 2
    assert row["isST"] == 0
    assert row["price_basis"] == "qfq"
    assert row["value_origin"] == "upstream_qfq"
    assert row["qfq_anchor_date"] == "20240103"
    assert row["adjustment_status"] is None
    assert row["amplitude"] is None
    assert row["change_amount"] is None
    assert row["suspended"] is False


def test_qfq_failed_or_invalid_response_preserves_existing_version(pg_test):
    _init(pg_test)
    assert initialize_daily_qfq(
        "600519", start="20050101", end="20240131", adapters=[FakeQfqAdapter(_rows())]
    )["status"] == "ok"
    before = _qfq_db_rows(pg_test)

    failed = initialize_daily_qfq(
        "600519",
        start="20050101",
        end="20240131",
        adapters=[FakeQfqAdapter(error=FetchError("page 2 failed"))],
    )
    invalid_rows = _rows("99.9999999999")
    invalid_rows[0]["adjustflag"] = 3
    invalid = initialize_daily_qfq(
        "600519", start="20050101", end="20240131", adapters=[FakeQfqAdapter(invalid_rows)]
    )

    assert failed["status"] == invalid["status"] == "error"
    assert _qfq_db_rows(pg_test) == before


def test_qfq_initialization_preserves_rows_outside_window(pg_test):
    _init(pg_test)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_daily_qfq (stock_code, trade_date, close, source,"
            " value_origin, qfq_anchor_date) VALUES"
            " ('600519', '20240201', 88.0, 'baostock', 'upstream_qfq', '20240201')"
        )
    conn.commit()
    conn.close()

    result = initialize_daily_qfq(
        "600519", start="20050101", end="20240131", adapters=[FakeQfqAdapter(_rows())]
    )

    assert result["status"] == "ok"
    assert [row[0] for row in _qfq_db_rows(pg_test)] == [
        "20240102",
        "20240103",
        "20240201",
    ]


def test_query_daily_raw_reads_existing_raw_without_adj(pg_test):
    _init(pg_test)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high, low, close,"
            " preclose, volume, amount, change_percent, turnover_rate, tradestatus, source)"
            " VALUES ('600519', '20240103', 10, 11, 9, 10.5, 10, 1000, 20.5,"
            " 5, 1.2, 1, 'baostock')"
        )
    conn.commit()
    conn.close()

    result = query_daily_raw("600519", start="20240101", end="20240131")

    assert result["status"] == "ok"
    assert result["tool"] == "query_daily_raw"
    assert "adj" not in result["params"]
    assert result["count"] == 1
    row = result["rows"][0]
    assert row["price_basis"] == "raw"
    assert row["adjustflag"] == 3
    assert row["preclose"] == 10
    assert row["amount"] == 20.5
    assert row["volume"] == 1000
    assert row["isST"] is None
    assert "adjustment_pending" not in result


def test_qfq_baostock_mapping_preserves_decimal_prices_and_converts_amount():
    from qstock_mcp.adapters.baostock_adapter import map_qfq_rows

    fields = [
        "date", "code", "open", "high", "low", "close", "preclose",
        "volume", "amount", "adjustflag", "turn", "tradestatus", "pctChg", "isST",
    ]
    rows = [[
        "2024-01-02", "sh.600519", "10.1234567891", "11", "9", "10.1234567891",
        "9.8765432109", "123456", "12345678.0000", "2", "1.25", "1", "0.5", "0",
    ]]

    row = map_qfq_rows(fields, rows)[0]

    assert row["stock_code"] == "600519"
    assert row["trade_date"] == "20240102"
    assert row["close"] == Decimal("10.1234567891")
    assert row["preclose"] == Decimal("9.8765432109")
    assert row["amount"] == Decimal("1234.5678")
    assert row["volume"] == 123456
    assert row["adjustflag"] == 2
    assert row["isST"] == 0


def test_fixed_query_contract_and_mcp_registration(pg_test):
    _init(pg_test)
    assert "adj" not in inspect.signature(query_daily_qfq).parameters
    assert "adj" not in inspect.signature(query_daily_raw).parameters

    from qstock_mcp import server

    tools = asyncio.run(server.mcp.list_tools())
    by_name = {tool.name: tool for tool in tools}
    for name in ("query_daily_qfq", "query_daily_raw"):
        assert name in by_name
        assert "adj" not in by_name[name].input_schema["properties"]
