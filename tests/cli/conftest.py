"""CLI 套件夹具（#243）：`pg_test` 只注入 `PG_DSN`。

CLI 与共享核心默认读 `PG_DSN`（#239）。这里显式删掉 `MCP_PG_DSN`：写侧测试不该
依赖 MCP 受限配置，也不该在 MCP 作用域下连接。
"""

import pytest


@pytest.fixture
def pg_test(pg_test_dsn, monkeypatch):
    monkeypatch.delenv("MCP_PG_DSN", raising=False)
    monkeypatch.setenv("PG_DSN", pg_test_dsn)
    return pg_test_dsn
