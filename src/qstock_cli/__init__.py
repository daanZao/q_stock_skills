"""qstock-cli：市场数据与 schema 的全部写入侧（issue #242，ADR 0022）。

顶层包边界（`tests/test_core_import_boundaries.py` 门禁）：

- 依赖方向只有 CLI→core 与 MCP→core；本包不得 import `qstock_mcp`，
  `qstock_mcp` 也不得 import 本包。
- 本包持有 DDL（`ddl.py` + `sql/*.sql`）、市场/派生/台账写入（`repository.py`、
  `ledger.py`）、采集编排（`scheduler.py`、`qfq_*`、`tools_*`）与上游市场
  适配器（`adapters/`）；共享只读查询在 `qstock_core.read_model`。
- 外部契约只有 console script `qstock-scheduler`（`qstock_cli.scheduler:main`）；
  Python 内部模块路径不作为兼容契约，不保留旧 `qstock_mcp.*` 转发 shim。
"""
