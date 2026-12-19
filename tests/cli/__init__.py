"""CLI 套件（#243）：`qstock_cli` 写侧与 CLI 侧接缝行为。

- 覆盖 `tools_*`、`scheduler`、qfq 初始化/增量/恢复、repository、DDL 与 CLI 薄包装；
- 可触真实 PG 测试库（`pg_test` 只注入 `PG_DSN`）；
- **不得 import `qstock_mcp`**（跨入口契约只放 `tests/integration`）。
"""
