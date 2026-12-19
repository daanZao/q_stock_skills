"""适配器套件（#243）：数据源协议解析与映射，fixture/monkeypatch 驱动。

- 只打 `qstock_cli.adapters.*` 与 `qstock_core`；
- **不触 PG**（不得 import `psycopg2`）、不 import `qstock_mcp`；
- 录制响应在 `tests/fixtures/`，路径经 `tests.support.fixtures`。
"""
