"""MCP 套件夹具（#243）：`pg_test` 只注入 `MCP_PG_DSN`，全套件在 MCP DSN 作用域内。

MCP 的 13 个 DB 工具只在 `MCP_PG_DSN` 作用域内解析 DSN 且不回退 `PG_DSN`（#239），
所以 MCP 套件不注入 `PG_DSN`：需要「`PG_DSN` 可达但 MCP 仍拒用」的用例自己显式设置
`PG_DSN`。测试文件不 import `qstock_cli`（跨入口用例只放 `tests/integration`）。
"""

import pytest

from qstock_core.runtime.db import use_dsn_env


@pytest.fixture(autouse=True)
def _mcp_dsn_scope():
    """套件内所有 DB 连接只解析 `MCP_PG_DSN`（server 包装层也是同一作用域）。"""
    with use_dsn_env("MCP_PG_DSN"):
        yield


@pytest.fixture
def pg_test(pg_test_dsn, monkeypatch):
    monkeypatch.delenv("PG_DSN", raising=False)
    monkeypatch.setenv("MCP_PG_DSN", pg_test_dsn)
    return pg_test_dsn
