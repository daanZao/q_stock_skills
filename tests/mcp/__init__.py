"""MCP 套件（#243）：`qstock_mcp` 工具面、DSN 与 schema 边界。

- 覆盖 `server` 薄包装、`tools_conclusions`/`tools_ledger`/`tools_mx`、MCP `repository`；
- 可触真实 PG 测试库（`pg_test` 只注入 `MCP_PG_DSN`，整套在 MCP 作用域内）；
- **不得 import `qstock_cli`**（含 `scheduler`）；查询输入经 SQL 或中立 seed 构造，
  不调用 CLI 采集。
"""
