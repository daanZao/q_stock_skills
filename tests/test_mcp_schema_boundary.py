"""公共 MCP 入口的 schema 边界（issue #237）。

从空 public schema 调用 MCP 工具时，import_board_classification 与
import_sw_industry_meta 不得隐式建表；schema 由 CLI `qstock-scheduler init`
准备。两工具返回自描述 error，且 public schema 仍无表。
"""

import asyncio
import json
from pathlib import Path

import psycopg2

from qstock_mcp import server

from conftest import reset_test_schema

SAMPLE = (
    Path(__file__).resolve().parent / "fixtures" / "StockClassifyUse_stock.xls"
)


def _call_mcp_tool(name: str, arguments: dict) -> dict:
    result = asyncio.run(server.mcp.call_tool(name, arguments))
    assert result.content, "MCP 工具调用必须返回自描述内容"
    return json.loads(result.content[0].text)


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


def test_import_board_classification_does_not_create_schema(pg_test):
    reset_test_schema(pg_test)
    assert _public_tables(pg_test) == []

    result = _call_mcp_tool(
        "import_board_classification",
        {"source_system": "sw", "file_path": str(SAMPLE)},
    )

    assert result["status"] == "error"
    assert result["tool"] == "import_board_classification"
    assert result["params"] == {
        "source_system": "sw",
        "file_path": str(SAMPLE),
    }
    assert result["error"]
    assert "PG_DSN" not in result["error"]
    assert _public_tables(pg_test) == []


def test_import_sw_industry_meta_does_not_create_schema(pg_test):
    reset_test_schema(pg_test)
    assert _public_tables(pg_test) == []

    result = _call_mcp_tool("import_sw_industry_meta", {})

    assert result["status"] == "error"
    assert result["tool"] == "import_sw_industry_meta"
    assert result["params"] == {}
    assert result["error"]
    assert "PG_DSN" not in result["error"]
    assert _public_tables(pg_test) == []
