"""共享核心的 DSN 环境变量作用域（#239 / #243）。

`qstock_core.runtime.db` 的默认变量是 `PG_DSN`，`use_dsn_env("MCP_PG_DSN")` 只在
作用域内切换且不回退。这些用例测的是核心缺省语义，因此归 `tests/core`：MCP 套件
整套运行在 `MCP_PG_DSN` 作用域内，无法观察"缺省"本身。
"""

import psycopg2
import pytest

from qstock_core.runtime import db

ORIGINAL_PG_DSN_ERROR = (
    "环境变量 PG_DSN 未设置：请配置 PostgreSQL 连接串，"
    "例如 postgresql://localhost/qstock"
)


def test_dsn_scope_switches_to_mcp_pg_dsn_and_restores_pg_dsn(monkeypatch):
    monkeypatch.setenv("PG_DSN", "postgresql://cli@localhost/qstock")
    monkeypatch.setenv("MCP_PG_DSN", "postgresql://mcp@localhost/qstock")

    assert db.get_dsn() == "postgresql://cli@localhost/qstock"
    with db.use_dsn_env("MCP_PG_DSN"):
        assert db.get_dsn() == "postgresql://mcp@localhost/qstock"
    assert db.get_dsn() == "postgresql://cli@localhost/qstock"


def test_dsn_scope_does_not_fallback_to_pg_dsn_when_mcp_var_missing(monkeypatch):
    monkeypatch.setenv("PG_DSN", "postgresql://cli@localhost/qstock")
    monkeypatch.delenv("MCP_PG_DSN", raising=False)

    with db.use_dsn_env("MCP_PG_DSN"):
        with pytest.raises(db.MissingDsnError) as excinfo:
            db.get_dsn()
        assert "MCP_PG_DSN" in str(excinfo.value)

    assert db.get_dsn() == "postgresql://cli@localhost/qstock"


def test_core_get_dsn_defaults_to_pg_dsn_and_keeps_original_error(monkeypatch):
    monkeypatch.setenv("MCP_PG_DSN", "postgresql://mcp@localhost/qstock")
    monkeypatch.delenv("PG_DSN", raising=False)

    with pytest.raises(db.MissingDsnError) as excinfo:
        db.get_dsn()
    assert str(excinfo.value) == ORIGINAL_PG_DSN_ERROR

    monkeypatch.setenv("PG_DSN", "postgresql://cli@localhost/qstock")
    assert db.get_dsn() == "postgresql://cli@localhost/qstock"


def test_core_connect_defaults_to_pg_dsn_and_keeps_original_error(monkeypatch):
    monkeypatch.setenv("MCP_PG_DSN", "postgresql://mcp@localhost/qstock")
    monkeypatch.delenv("PG_DSN", raising=False)
    monkeypatch.setattr(
        psycopg2,
        "connect",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("MCP_PG_DSN must not be used by core default")
        ),
    )

    conn, err = db.connect()

    assert conn is None
    assert err == ORIGINAL_PG_DSN_ERROR
