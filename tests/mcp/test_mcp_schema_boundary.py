"""公共 MCP 工具面与 schema 边界（issue #237、#238，ADR 0022）。

MCP 只保留 21 个查询/透传/资讯与结论工具（#294 票 A 新增 `query_amount_rank`；#434 新增 `query_financials`/`query_weekly_qfq`；#440 新增 `query_overseas_daily`；#443 新增 `query_consensus_forecast`/`query_stock_fund_flow`；#446 新增 `query_index_minute60`/`query_minute60_qfq`）；四个市场写入口
（import_board_classification、import_sw_industry_meta、
fetch_market_snapshot、fetch_board_snapshot）不在公共工具面，且列出或
调用 MCP 工具不会隐式创建或修改 public schema。schema 初始化与迁移由 CLI 负责。
"""

import asyncio

import psycopg2
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from qstock_mcp import server

from tests.support.pg import reset_test_schema

ADR0022_TOOLS = {
    "query_daily_qfq",
    "query_amount_rank",
    "query_financials",
    "query_weekly_qfq",
    "query_overseas_daily",
    "query_consensus_forecast",
    "query_stock_fund_flow",
    "query_index_daily",
    "query_index_minute60",
    "query_minute60_qfq",
    "query_sw_board_daily",
    "query_snapshot",
    "query_board_data",
    "query_collection_log",
    "mx_search",
    "query_news",
    "save_conclusion",
    "query_conclusions",
    "get_fundamentals",
    "mx_query",
    "baostock_lock",
}
REMOVED_WRITE_TOOLS = {
    "import_board_classification",
    "import_sw_industry_meta",
    "fetch_market_snapshot",
    "fetch_board_snapshot",
}


def _tool_names() -> set[str]:
    tools = asyncio.run(server.mcp.list_tools())
    return {tool.name for tool in tools}


def _public_tables(dsn: str) -> list[str]:
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT tablename FROM pg_tables"
                " WHERE schemaname = 'public' ORDER BY 1"
            )
            return [row[0] for row in cur.fetchall()]
    finally:
        conn.close()


def test_mcp_public_tool_surface_is_exactly_adr0022_nineteen():
    names = _tool_names()

    assert names == ADR0022_TOOLS


def test_removed_mcp_write_tools_are_absent_and_rejected_without_schema_change(
    pg_test,
):
    reset_test_schema(pg_test)
    assert _public_tables(pg_test) == []

    names = _tool_names()
    assert names == ADR0022_TOOLS

    for tool_name in sorted(REMOVED_WRITE_TOOLS):
        assert tool_name not in names
        with pytest.raises(ToolError, match=f"Unknown tool: {tool_name}"):
            asyncio.run(server.mcp.call_tool(tool_name, {}))

    assert _public_tables(pg_test) == []
