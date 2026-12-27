"""MCP 运行时双 DSN（#239）：MCP 18 个 DB 工具只读 MCP_PG_DSN、不回退 PG_DSN。
核心缺省 `PG_DSN` 的语义归 `tests/core/test_dsn_env.py`（MCP 套件整套在
`MCP_PG_DSN` 作用域内运行，观察不到"缺省"本身，#243）。
"""

import asyncio

import psycopg2
import pytest

from qstock_core.runtime import mx_client
from qstock_mcp import server

DB_TOOL_CASES = [
    (
        "query_daily_qfq",
        lambda: server.query_daily_qfq("600519", days=5),
        {"stock_code": "600519", "days": 5, "start": None, "end": None},
    ),
    (
        "query_amount_rank",
        lambda: server.query_amount_rank("20261218"),
        {"trade_date": "20261218", "limit": 75},
    ),
    (
        "query_financials",
        lambda: server.query_financials("600519"),
        {"stock_code": "600519", "statement": "all", "as_of_date": None, "limit": 8},
    ),
    (
        "query_weekly_qfq",
        lambda: server.query_weekly_qfq("600519"),
        {
            "stock_code": "600519",
            "start": None,
            "end": None,
            "limit": 260,
            "aggregate": None,
        },
    ),
    (
        "query_overseas_daily",
        lambda: server.query_overseas_daily(),
        {
            "codes": None,
            "start_date": None,
            "end_date": None,
            "limit": 200,
        },
    ),
    (
        "query_sw_board_daily",
        lambda: server.query_sw_board_daily(),
        {"trade_date": None, "level": 1, "industry_code": None},
    ),
    (
        "query_index_daily",
        lambda: server.query_index_daily("000001", limit=10),
        {
            "index_code": "000001",
            "start": None,
            "end": None,
            "limit": 10,
        },
    ),
    (
        "query_consensus_forecast",
        lambda: server.query_consensus_forecast(),
        {
            "stock_code": None,
            "as_of_date": None,
            "target_fiscal_year": None,
            "limit": 200,
        },
    ),
    (
        "query_stock_fund_flow",
        lambda: server.query_stock_fund_flow(),
        {"trade_date": None, "stock_code": None, "limit": 200},
    ),
    (
        "query_snapshot",
        lambda: server.query_snapshot(),
        {"trade_date": None, "stock_code": None},
    ),
    (
        "query_board_data",
        lambda: server.query_board_data("market_snapshot"),
        {"table": "market_snapshot", "trade_date": None, "code": None},
    ),
    (
        "query_collection_log",
        lambda: server.query_collection_log(limit=10),
        {"trade_date": None, "section": None, "status": None, "limit": 10},
    ),
    (
        "mx_search",
        lambda: server.mx_search("今日A股市场要闻"),
        {
            "query": "今日A股市场要闻",
            "subject_type": "market",
            "subject_code": "_market",
        },
    ),
    (
        "query_news",
        lambda: server.query_news(limit=5),
        {
            "subject_type": None,
            "subject_code": None,
            "start": None,
            "end": None,
            "limit": 5,
        },
    ),
    (
        "save_conclusion",
        lambda: server.save_conclusion(
            "market", "_market", "2026-12-16", "daily_review.close", {"ok": True}
        ),
        {
            "subject_type": "market",
            "subject_code": "_market",
            "trade_date": "2026-12-16",
            "conclusion_type": "daily_review.close",
        },
    ),
    (
        "query_conclusions",
        lambda: server.query_conclusions(),
        {
            "subject_type": None,
            "subject_code": None,
            "trade_date": None,
            "conclusion_type": None,
        },
    ),
    (
        "query_index_minute60",
        lambda: server.query_index_minute60("000001"),
        {
            "index_code": "000001",
            "trade_date": None,
            "start": None,
            "end": None,
            "limit": 200,
        },
    ),
    (
        "query_minute60_qfq",
        lambda: server.query_minute60_qfq("600519"),
        {
            "stock_code": "600519",
            "aggregate": None,
            "trade_date": None,
            "start": None,
            "end": None,
            "limit": 200,
        },
    ),
]


@pytest.mark.parametrize(
    ("tool", "invoke", "params"),
    DB_TOOL_CASES,
    ids=[case[0] for case in DB_TOOL_CASES],
)
def test_mcp_db_tool_without_mcp_pg_dsn_returns_own_unified_error(
    tool, invoke, params, tmp_path, monkeypatch
):
    monkeypatch.delenv("MCP_PG_DSN", raising=False)
    monkeypatch.setenv(
        "PG_DSN", "postgresql://127.0.0.1:1/pg_dsn_should_not_be_used"
    )
    monkeypatch.delenv("MX_APIKEY", raising=False)
    monkeypatch.setenv("MX_QUOTA_FILE", str(tmp_path / "quota.json"))

    out = invoke()

    assert set(out) == {"status", "tool", "params", "error"}
    assert out["status"] == "error"
    assert out["tool"] == tool
    assert out["params"] == params
    assert "MCP_PG_DSN" in out["error"]


def test_missing_mcp_pg_dsn_does_not_fallback_to_reachable_pg_dsn(
    pg_test, monkeypatch
):
    # PG_DSN 显式指向可达测试库：MCP 工具仍必须拒用并报 MCP_PG_DSN 缺失
    monkeypatch.setenv("PG_DSN", pg_test)
    monkeypatch.delenv("MCP_PG_DSN", raising=False)

    out = server.query_news()

    assert out["status"] == "error"
    assert out["tool"] == "query_news"
    assert "MCP_PG_DSN" in out["error"]


def test_mx_search_missing_mcp_pg_dsn_stops_before_mx_upstream(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("MCP_PG_DSN", raising=False)
    monkeypatch.setenv(
        "PG_DSN", "postgresql://127.0.0.1:1/pg_dsn_should_not_be_used"
    )
    monkeypatch.setenv("MX_APIKEY", "test-key")
    monkeypatch.setenv("MX_QUOTA_FILE", str(tmp_path / "quota.json"))
    upstream_calls = []

    def _record_search(self, query):
        upstream_calls.append(query)
        raise AssertionError("upstream must not be called")

    monkeypatch.setattr(mx_client.MxClient, "search", _record_search)

    out = server.mx_search("今日A股市场要闻")

    assert out["status"] == "error"
    assert out["tool"] == "mx_search"
    assert "MCP_PG_DSN" in out["error"]
    assert upstream_calls == []


def test_mcp_core_connects_with_mcp_pg_dsn_when_only_mcp_dsn_is_set(monkeypatch):
    mcp_dsn = "postgresql://mcp_reader@localhost/qstock_test"
    monkeypatch.delenv("PG_DSN", raising=False)
    monkeypatch.setenv("MCP_PG_DSN", mcp_dsn)
    seen_dsns = []

    def _fake_connect(dsn, *args, **kwargs):
        seen_dsns.append(dsn)
        raise RuntimeError("fake connect stop")

    monkeypatch.setattr(psycopg2, "connect", _fake_connect)

    out = server.query_news()

    assert out["status"] == "error"
    assert out["tool"] == "query_news"
    assert "fake connect stop" in out["error"]
    assert seen_dsns
    assert all(dsn == mcp_dsn for dsn in seen_dsns)


def test_mx_search_description_declares_mcp_pg_dsn():
    tools = asyncio.run(server.mcp.list_tools())
    tool = next(tool for tool in tools if tool.name == "mx_search")

    assert "MCP_PG_DSN" in (tool.description or "")


def test_sw_industry_class_query_uses_mcp_pg_dsn_scope(monkeypatch):
    """#256：query_board_data 的 sw_industry_class 分支同样只读 MCP_PG_DSN。"""
    monkeypatch.delenv("MCP_PG_DSN", raising=False)
    monkeypatch.setenv(
        "PG_DSN", "postgresql://127.0.0.1:1/pg_dsn_should_not_be_used"
    )

    out = server.query_board_data("sw_industry_class", trade_date="20261217",
                                  code="600519")

    assert set(out) == {"status", "tool", "params", "error"}
    assert out["status"] == "error"
    assert out["tool"] == "query_board_data"
    assert out["params"] == {
        "table": "sw_industry_class",
        "trade_date": "20261217",
        "code": "600519",
    }
    assert "MCP_PG_DSN" in out["error"]


def test_query_overseas_daily_description_declares_read_only_and_lag_disclosure():
    tools = asyncio.run(server.mcp.list_tools())
    tool = next(tool for tool in tools if tool.name == "query_overseas_daily")
    description = tool.description or ""

    assert "MCP_PG_DSN" in description
    assert "只读" in description or "纯读" in description
    assert "不触发上游" in description
    assert "is_latest_expected" in description
    assert "lag_note" in description
    assert "不硬编码猜测" in description
    assert "昨夜新收盘" in description


def test_mx_slot_queries_description_declares_read_only_and_dsn():
    tools = asyncio.run(server.mcp.list_tools())
    consensus = next(t for t in tools if t.name == "query_consensus_forecast")
    flow = next(t for t in tools if t.name == "query_stock_fund_flow")

    consensus_desc = consensus.description or ""
    assert "MCP_PG_DSN" in consensus_desc
    assert "只读" in consensus_desc
    assert "不触发 MX/上游" in consensus_desc
    assert "最新 `as_of_date`" in consensus_desc
    assert "count:0" in consensus_desc
    assert "不除以 100" in consensus_desc

    flow_desc = flow.description or ""
    assert "MCP_PG_DSN" in flow_desc
    assert "只读" in flow_desc
    assert "不触发 MX/上游" in flow_desc
    assert "最新交易日截面" in flow_desc
    assert "count:0" in flow_desc
    assert "new_in,new_in_streak,vol_surge,gain_top5,loss_top5" in flow_desc
