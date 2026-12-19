"""MCP 运行时双 DSN（#239）：MCP 只读 MCP_PG_DSN，CLI/核心默认 PG_DSN。"""

import asyncio

import psycopg2
import pytest

from qstock_core.runtime import db, mx_client
from qstock_mcp import server

ORIGINAL_PG_DSN_ERROR = (
    "环境变量 PG_DSN 未设置：请配置 PostgreSQL 连接串，"
    "例如 postgresql://localhost/qstock"
)

DB_TOOL_CASES = [
    (
        "query_daily_qfq",
        lambda: server.query_daily_qfq("600519", days=5),
        {"stock_code": "600519", "days": 5, "start": None, "end": None},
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


def test_dsn_scope_switches_to_mcp_pg_dsn_and_restores_pg_dsn(monkeypatch):
    monkeypatch.setenv("PG_DSN", "postgresql://cli@localhost/qstock")
    monkeypatch.setenv("MCP_PG_DSN", "postgresql://mcp@localhost/qstock")

    assert db.get_dsn() == "postgresql://cli@localhost/qstock"
    with db.use_dsn_env("MCP_PG_DSN"):
        assert db.get_dsn() == "postgresql://mcp@localhost/qstock"
    assert db.get_dsn() == "postgresql://cli@localhost/qstock"


def test_dsn_scope_does_not_fallback_to_pg_dsn_when_mcp_var_missing(monkeypatch):
    monkeypatch.setenv("PG_DSN", "postgresql://cli@localhost/qstock")
    monkeypatch.delenv("MCP_PG_DSN", raising=False)

    with db.use_dsn_env("MCP_PG_DSN"):
        with pytest.raises(db.MissingDsnError) as excinfo:
            db.get_dsn()
        assert "MCP_PG_DSN" in str(excinfo.value)

    assert db.get_dsn() == "postgresql://cli@localhost/qstock"


def test_core_get_dsn_defaults_to_pg_dsn_and_keeps_original_error(monkeypatch):
    monkeypatch.setenv("MCP_PG_DSN", "postgresql://mcp@localhost/qstock")
    monkeypatch.delenv("PG_DSN", raising=False)

    with pytest.raises(db.MissingDsnError) as excinfo:
        db.get_dsn()
    assert str(excinfo.value) == ORIGINAL_PG_DSN_ERROR

    monkeypatch.setenv("PG_DSN", "postgresql://cli@localhost/qstock")
    assert db.get_dsn() == "postgresql://cli@localhost/qstock"


def test_core_connect_defaults_to_pg_dsn_and_keeps_original_error(monkeypatch):
    monkeypatch.setenv("MCP_PG_DSN", "postgresql://mcp@localhost/qstock")
    monkeypatch.delenv("PG_DSN", raising=False)
    monkeypatch.setattr(
        psycopg2,
        "connect",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("MCP_PG_DSN must not be used by core default")
        ),
    )

    conn, err = db.connect()

    assert conn is None
    assert err == ORIGINAL_PG_DSN_ERROR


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
