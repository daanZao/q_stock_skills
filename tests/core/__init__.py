"""共享核心套件（#243）：`qstock_core` 的 domain/utils/read_model/runtime 行为。

- `qstock_cli` 只允许 `qstock_cli.repository` / `qstock_cli.adapters` 作写侧种子；
- **不得 import `qstock_mcp`**；PG 测试经 `pg_test`（`PG_DSN`）。
"""
