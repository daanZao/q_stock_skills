"""#239 MCP 真实 stdio 双 DSN 配置边界集成测试。"""

from contextlib import contextmanager
import os
from pathlib import Path
import socket
import sys
from unittest.mock import patch

import psycopg2

from qstock_cli.restore_acceptance import _McpStdioClient

MCP_SERVER = Path(sys.executable).with_name("qstock-mcp")
EXPECTED_TOOLS = {
    "baostock_lock",
    "query_daily_qfq",
    "query_amount_rank",
    "query_financials",
    "query_weekly_qfq",
    "query_index_minute60",
    "query_minute60_qfq",
    "query_overseas_daily",
    "query_consensus_forecast",
    "query_stock_fund_flow",
    "query_sw_board_daily",
    "query_index_daily",
    "query_snapshot",
    "query_board_data",
    "query_collection_log",
    "get_fundamentals",
    "mx_query",
    "mx_search",
    "query_news",
    "save_conclusion",
    "query_conclusions",
}


@contextmanager
def _spawn_mcp(tmp_path, **overrides):
    assert MCP_SERVER.is_file(), f"缺少真实 MCP 入口: {MCP_SERVER}"
    env = dict(os.environ)
    for key in ("PG_DSN", "MCP_PG_DSN", "MX_APIKEY"):
        env.pop(key, None)
    env["MX_QUOTA_FILE"] = str(tmp_path / "mx-quota.json")
    env["QSTOCK_BAOSTOCK_LOCK_DIR"] = str(tmp_path / "baostock-lock")
    env.update(overrides)
    with patch.dict(os.environ, env, clear=True):
        client = _McpStdioClient([str(MCP_SERVER)])
    try:
        yield client
    finally:
        client.close()
        assert client._process.poll() is not None


def _tool_names(client) -> list[str]:
    result = client._request("tools/list", {})
    return [tool["name"] for tool in result["tools"]]


def _unreachable_dsn() -> str:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"postgresql://127.0.0.1:{port}/qstock_unreachable?connect_timeout=2"


def test_stdio_without_dsn_initializes_and_lists_21_tools(tmp_path):
    with _spawn_mcp(tmp_path) as client:
        client.handshake()
        names = _tool_names(client)
    assert len(names) == 21
    assert set(names) == EXPECTED_TOOLS


def test_stdio_db_tools_require_mcp_pg_dsn_and_do_not_write(
    pg_test, tmp_path
):
    with _spawn_mcp(tmp_path, PG_DSN=pg_test) as client:
        client.handshake()
        assert len(_tool_names(client)) == 21

        news = client.call_tool("query_news", {"limit": 5})
        assert news["status"] == "error"
        assert news["tool"] == "query_news"
        assert "MCP_PG_DSN" in news["error"]

        overseas = client.call_tool("query_overseas_daily", {})
        assert overseas["status"] == "error"
        assert overseas["tool"] == "query_overseas_daily"
        assert "MCP_PG_DSN" in overseas["error"]

        consensus = client.call_tool("query_consensus_forecast", {})
        assert consensus["status"] == "error"
        assert consensus["tool"] == "query_consensus_forecast"
        assert "MCP_PG_DSN" in consensus["error"]

        fund_flow = client.call_tool("query_stock_fund_flow", {})
        assert fund_flow["status"] == "error"
        assert fund_flow["tool"] == "query_stock_fund_flow"
        assert "MCP_PG_DSN" in fund_flow["error"]

        saved = client.call_tool("save_conclusion", {
            "subject_type": "market",
            "subject_code": "_market",
            "trade_date": "2026-12-16",
            "conclusion_type": "daily_review.close",
            "payload": {"ok": True},
        })
        assert saved["status"] == "error"
        assert saved["tool"] == "save_conclusion"
        assert "MCP_PG_DSN" in saved["error"]

    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM public.conclusions")
            assert cur.fetchone()[0] == 0
    finally:
        conn.close()


def test_stdio_unreachable_mcp_pg_dsn_starts_and_returns_connection_error(
    tmp_path,
):
    dsn = _unreachable_dsn()
    with _spawn_mcp(tmp_path, MCP_PG_DSN=dsn) as client:
        client.handshake()
        assert len(_tool_names(client)) == 21

        out = client.call_tool("query_news", {"limit": 1})
        assert out["status"] == "error"
        assert out["tool"] == "query_news"
        assert "数据库连接失败" in out["error"]

        assert client._process.poll() is None
        assert len(_tool_names(client)) == 21
