import asyncio
import inspect
import json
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
    assert row["close"] == "10.1234567891"
    assert row["preclose"] == "9.8765432109"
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
    json.dumps(result)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT status, rows FROM collection_log"
            " WHERE section='stock_daily_qfq' ORDER BY id DESC LIMIT 1"
        )
        assert cur.fetchone() == ("ok", 2)
    conn.close()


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
    invalid_decimal_rows = _rows("not-a-number")
    invalid_decimal = initialize_daily_qfq(
        "600519",
        start="20050101",
        end="20240131",
        adapters=[FakeQfqAdapter(invalid_decimal_rows)],
    )

    assert failed["status"] == invalid["status"] == invalid_decimal["status"] == "error"
    assert invalid_decimal["error_kind"] == "invalid_response"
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


def test_query_daily_qfq_discloses_bse_exclusion(pg_test):
    result = query_daily_qfq("920001", start="20240101", end="20240131")

    assert result == {
        "status": "ok",
        "tool": "query_daily_qfq",
        "params": {
            "stock_code": "920001", "days": None,
            "start": "20240101", "end": "20240131",
        },
        "price_basis": "qfq",
        "range": {"start": "20240101", "end": "20240131"},
        "data_range": None,
        "count": 0,
        "healed": [],
        "rows": [],
        "adjustment_pending": False,
        "pending_event_dates": [],
        "empty_kind": "outside_qfq_universe",
        "universe": {"included": False, "reason": "bse_excluded"},
        "note": "北交所不进入默认 qfq Universe；这不是普通空数据或全市场失败",
    }


@pytest.mark.parametrize("stock_code", ["200901", "900901"])
def test_query_daily_qfq_discloses_b_shares_without_calling_them_bse(
    pg_test, stock_code
):
    result = query_daily_qfq(stock_code, start="20240101", end="20240131")

    assert result["status"] == "ok"
    assert result["count"] == 0
    assert result["empty_kind"] == "outside_qfq_universe"
    assert result["universe"] == {"included": False, "reason": "unsupported_stock_code"}
    assert "B 股" in result["note"]
    assert "北交所" not in result["note"]


def test_query_daily_qfq_recognizes_official_old_bse_code(pg_test):
    result = query_daily_qfq("430047", start="20240101", end="20240131")

    assert result["status"] == "ok"
    assert result["empty_kind"] == "outside_qfq_universe"
    assert result["universe"] == {"included": False, "reason": "bse_excluded"}


def test_query_daily_qfq_does_not_call_old_third_board_codes_bse(pg_test):
    result = query_daily_qfq("400001", start="20240101", end="20240131")

    assert result["status"] == "ok"
    assert result["empty_kind"] == "outside_qfq_universe"
    assert result["universe"] == {"included": False, "reason": "unsupported_stock_code"}
    assert "北交所" not in result["note"]
    assert "B 股" not in result["note"]


def test_query_daily_qfq_allows_opt_in_bse_rows_and_normalizes_prefixed_code(pg_test):
    _init(pg_test)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_daily_qfq (stock_code, trade_date, open, high, low, close,"
            " preclose, volume, amount, adjustflag, turnover_rate, tradestatus,"
            " change_percent, source, value_origin, qfq_anchor_date)"
            " VALUES ('920001', '20240103', 10, 11, 9, 10.5, 10, 1000, 20.5,"
            " 2, 1.2, 1, 5, 'baostock', 'upstream_qfq', '20240103')"
        )
    conn.commit()
    conn.close()

    result = query_daily_qfq("bj920001", start="20240101", end="20240131")

    assert result["status"] == "ok"
    assert result["count"] == 1
    assert result["rows"][0]["trade_date"] == "20240103"
    assert "empty_kind" not in result


def test_query_daily_raw_reads_existing_raw_without_adj(pg_test):
    _init(pg_test)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high, low, close,"
            " preclose, volume, amount, amplitude, change_percent, change_amount,"
            " turnover_rate, tradestatus, source)"
            " VALUES ('600519', '20240103', 10, 11, 9, 10.5, 10, 1000, 20.5,"
            " 2.5, 5, 0.5, 1.2, 1, 'baostock')"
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
    assert row["amplitude"] == 2.5
    assert row["change_amount"] == 0.5
    assert "adjustment_pending" not in result


def test_initialize_qfq_empty_connection_and_write_failures_are_structured(
    pg_test, monkeypatch
):
    _init(pg_test)
    empty = initialize_daily_qfq(
        "600519", start="20050101", end="20240131", adapters=[FakeQfqAdapter([])]
    )
    assert empty["status"] == "ok"
    assert empty["empty_kind"] == "no_data_for_date"
    assert empty["rows_upserted"] == 0

    connection = initialize_daily_qfq(
        "600519",
        start="20050101",
        end="20240131",
        adapters=[FakeQfqAdapter(error=FetchError("reset", kind="connection"))],
    )
    assert connection["status"] == "error"
    assert connection["error_kind"] == "upstream_unreachable"

    def fail_write(*args):
        raise RuntimeError("db unavailable")

    monkeypatch.setattr("qstock_mcp.tools_daily.replace_daily_qfq", fail_write)
    failed = initialize_daily_qfq(
        "600519", start="20050101", end="20240131", adapters=[FakeQfqAdapter(_rows())]
    )
    assert failed["status"] == "error"
    assert failed["error_kind"] == "write_failed"

    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM stock_daily_qfq")
        assert cur.fetchone()[0] == 0
        cur.execute(
            "SELECT status, error_kind FROM collection_log"
            " WHERE section='stock_daily_qfq' ORDER BY id"
        )
        assert cur.fetchall() == [
            ("empty", "no_data_for_date"),
            ("error", "upstream_unreachable"),
            ("error", "write_failed"),
        ]
    conn.close()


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
