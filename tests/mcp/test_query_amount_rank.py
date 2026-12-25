"""query_amount_rank 接缝测试（issue #294 票 A）：真实 PG 测试库，纯读不补抓。

契约：按单个交易日（yyyymmdd 或 yyyy-mm-dd）读 `stock_daily_qfq` 全市场截面，
`amount` 降序取前 limit（缺省 75、上限 500），`amount` 为 NULL 的停牌/缺额行整行剔除，
同额按 `stock_code` 升序决胜；返回 rank/stock_code/amount（万元，ADR 0006）；
坏日期与非法 limit 走统一 error 契约（参数错误不连库）；空结果 count:0 非错误。
PG 不可达自动 skip（见 tests/conftest.py 的 pg_test 夹具）。
"""

import psycopg2
import pytest

from tests.support.pg import ensure_schema
from qstock_core.read_model.amount_rank import (
    DEFAULT_AMOUNT_RANK_LIMIT,
    MAX_AMOUNT_RANK_LIMIT,
    query_amount_rank,
)
from qstock_core.read_model.repository import select_amount_rank
from qstock_mcp import server

_DAY = "20261218"
_OTHER_DAY = "20261217"


def _insert(conn, code: str, trade_date: str, amount) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_daily_qfq (stock_code, trade_date, close, volume,"
            " amount, source, value_origin)"
            " VALUES (%s, %s, 10.0, 1000, %s, 'fake', 'upstream_qfq')",
            (code, trade_date, amount),
        )


def _seed(conn) -> None:
    """_DAY 四行：600000=300 亿、000001=100 亿、300750=200 亿、600519=amount NULL。

    _OTHER_DAY 一行 601318=900 亿（不同交易日，不得混入 _DAY 截面）。
    """
    for code, amount in (
        ("600000", 300.0),
        ("000001", 100.0),
        ("300750", 200.0),
        ("600519", None),
    ):
        _insert(conn, code, _DAY, amount)
    _insert(conn, "601318", _OTHER_DAY, 900.0)


def _connect(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    _seed(conn)
    conn.commit()
    return conn


# ------------------------------------------------------- select_amount_rank（真实 PG 测试库）

def test_select_orders_amount_desc_and_excludes_null_amount(pg_test):
    conn = _connect(pg_test)
    rows = select_amount_rank(conn, _DAY, 10)
    assert [r["stock_code"] for r in rows] == ["600000", "300750", "000001"]
    assert [r["amount"] for r in rows] == [300.0, 200.0, 100.0]  # NULL 行整行剔除
    assert set(rows[0]) == {"stock_code", "amount"}
    conn.close()


def test_select_isolates_trade_date(pg_test):
    conn = _connect(pg_test)
    rows = select_amount_rank(conn, _OTHER_DAY, 10)
    assert [r["stock_code"] for r in rows] == ["601318"]
    conn.close()


def test_select_limit_cuts_after_ordering(pg_test):
    conn = _connect(pg_test)
    rows = select_amount_rank(conn, _DAY, 2)
    assert [r["stock_code"] for r in rows] == ["600000", "300750"]
    conn.close()


def test_select_tie_breaks_by_stock_code_ascending(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    _insert(conn, "600111", _DAY, 500.0)
    _insert(conn, "000222", _DAY, 500.0)
    conn.commit()
    rows = select_amount_rank(conn, _DAY, 10)
    assert [r["stock_code"] for r in rows] == ["000222", "600111"]
    conn.close()


def test_select_empty_date_returns_empty_list(pg_test):
    conn = _connect(pg_test)
    assert select_amount_rank(conn, "20260101", 75) == []
    conn.close()


# ------------------------------------------------------- query_amount_rank 工具层

def test_query_roundtrip_ok(pg_test):
    conn = _connect(pg_test)
    conn.close()
    result = query_amount_rank(_DAY)
    assert result["status"] == "ok"
    assert result["tool"] == "query_amount_rank"
    assert result["params"] == {"trade_date": _DAY, "limit": DEFAULT_AMOUNT_RANK_LIMIT}
    assert result["trade_date"] == _DAY
    assert result["amount_unit"] == "万元"
    assert result["count"] == 3
    assert result["rows"] == [
        {"rank": 1, "stock_code": "600000", "amount": 300.0},
        {"rank": 2, "stock_code": "300750", "amount": 200.0},
        {"rank": 3, "stock_code": "000001", "amount": 100.0},
    ]


def test_query_limit_caps_rows_and_keeps_rank_contiguous(pg_test):
    conn = _connect(pg_test)
    conn.close()
    result = query_amount_rank(_DAY, limit=2)
    assert result["status"] == "ok"
    assert result["count"] == 2
    assert [r["rank"] for r in result["rows"]] == [1, 2]
    assert [r["stock_code"] for r in result["rows"]] == ["600000", "300750"]


def test_query_accepts_dash_date_format(pg_test):
    conn = _connect(pg_test)
    conn.close()
    result = query_amount_rank("2026-12-18", limit=1)
    assert result["status"] == "ok"
    assert result["trade_date"] == _DAY
    assert result["count"] == 1


def test_query_empty_date_is_zero_count_not_error(pg_test):
    conn = _connect(pg_test)
    conn.close()
    result = query_amount_rank("20260101")
    assert result["status"] == "ok"
    assert result["count"] == 0
    assert result["rows"] == []


def test_query_default_limit_is_75(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    for index in range(80):  # 80 只同额以上排在前面，验证缺省只回前 75
        _insert(conn, f"60{index:04d}", _DAY, 1000.0 + index)
    conn.commit()
    conn.close()
    result = query_amount_rank(_DAY)
    assert result["status"] == "ok"
    assert result["count"] == DEFAULT_AMOUNT_RANK_LIMIT == 75
    assert result["rows"][0]["amount"] == 1079.0
    assert result["rows"][-1]["rank"] == 75


def test_query_rejects_bad_date():
    assert query_amount_rank("not-a-date")["status"] == "error"
    assert query_amount_rank("2026-13-45")["status"] == "error"


def test_query_rejects_invalid_limit():
    assert query_amount_rank(_DAY, limit=0)["status"] == "error"
    assert query_amount_rank(_DAY, limit=-3)["status"] == "error"
    assert query_amount_rank(_DAY, limit=True)["status"] == "error"
    assert query_amount_rank(_DAY, limit="75")["status"] == "error"


def test_query_rejects_limit_above_cap():
    result = query_amount_rank(_DAY, limit=MAX_AMOUNT_RANK_LIMIT + 1)
    assert result["status"] == "error"
    assert "上限" in result["error"]


def test_param_errors_echo_tool_and_params():
    result = query_amount_rank("20261399")
    assert result["status"] == "error"
    assert result["tool"] == "query_amount_rank"
    assert result["params"] == {"trade_date": "20261399", "limit": 75}


# ------------------------------------------------------- MCP 工具包装

def test_mcp_tool_wrapper_roundtrip(pg_test):
    conn = _connect(pg_test)
    conn.close()
    assert server.query_amount_rank(_DAY) == query_amount_rank(_DAY)
    assert server.query_amount_rank(_DAY, limit=2)["count"] == 2
def _insert_full(
    conn, code: str, trade_date: str, *, amount, change_percent=None,
    close=10.0, high=11.0, low=9.0, adjustflag=2, adjustment_status=None,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_daily_qfq (stock_code, trade_date, open, high,"
            " low, close, volume, amount, adjustflag, change_percent, source,"
            " value_origin, adjustment_status)"
            " VALUES (%s, %s, 10.0, %s, %s, %s, 1000, %s, %s, %s, 'fake',"
            " 'upstream_qfq', %s)",
            (code, trade_date, high, low, close, amount, adjustflag,
             change_percent, adjustment_status),
        )


def _seed_market(pg_test) -> None:
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_list (stock_code, stock_name, source)"
            " VALUES ('600000','浦发银行','fake'),"
            " ('000001','平安银行','fake'),"
            " ('300750','宁德时代','fake')"
        )
    _insert_full(conn, "600000", _DAY, amount=300.0, change_percent=2.0,
                 close=10.8, high=11.0, low=9.8)
    _insert_full(conn, "000001", _DAY, amount=100.0, change_percent=-1.0,
                 close=9.9, high=10.1, low=9.8, adjustment_status="reanchor_pending")
    _insert_full(conn, "300750", _DAY, amount=200.0, change_percent=0.0,
                 close=10.0, high=10.2, low=9.9, adjustflag=3)
    _insert_full(conn, "600519", _DAY, amount=None, change_percent=None,
                 close=10.0, high=10.0, low=10.0)
    _insert_full(conn, "830799", _DAY, amount=5.0, change_percent=-9.0)
    _insert_full(conn, "920001", _DAY, amount=6.0, change_percent=8.0)
    conn.commit()
    conn.close()


def test_market_summary_aggregates_qfq_excluding_bse(pg_test):
    _seed_market(pg_test)
    result = query_amount_rank(_DAY, limit=2)
    assert result["status"] == "ok"
    summary = result["market_summary"]
    # 全市场当日 qfq 排除北交所（4/8/9 开头）后才参与聚合
    assert summary["excludes_bse"] is True
    assert summary["total_rows"] == 4
    assert summary["up"] == 1
    assert summary["down"] == 1
    assert summary["flat"] == 1
    assert summary["no_change"] == 1
    assert summary["equal_weight_return_pct"] == pytest.approx(0.3333, abs=1e-4)
    assert summary["amount_total"] == pytest.approx(600.0)
    assert summary["amount_unit"] == "万元"
    # pending / 混合隔离不绕过披露（按同日同 Universe 口径）
    assert summary["pending_codes"] == ["000001"]
    assert summary["quarantined_codes"] == ["300750"]


def test_details_enrich_top_rows_with_name_and_ohlc(pg_test):
    _seed_market(pg_test)
    result = query_amount_rank(_DAY, limit=2)
    # rows 保持既有对外契约（rank/stock_code/amount）
    assert result["rows"] == [
        {"rank": 1, "stock_code": "600000", "amount": 300.0},
        {"rank": 2, "stock_code": "300750", "amount": 200.0},
    ]
    details = result["details"]
    assert [row["stock_code"] for row in details] == ["600000", "300750"]
    first = details[0]
    assert first["rank"] == 1
    assert first["stock_name"] == "浦发银行"
    assert first["amount"] == pytest.approx(300.0)
    assert first["latest_price"] == pytest.approx(10.8)
    assert first["change_percent"] == pytest.approx(2.0)
    assert first["high"] == pytest.approx(11.0)
    assert first["low"] == pytest.approx(9.8)
