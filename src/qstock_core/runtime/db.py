"""数据库连接工厂与 DSN 解析。

连接工厂显式接收 DSN 环境变量名：`connect("MCP_PG_DSN")` / `get_dsn("MCP_PG_DSN")`。
不传时取当前作用域的变量名（`use_dsn_env` 设定），缺省 `PG_DSN`（决策见
docs/adr/0002）；MCP 入口在 `MCP_PG_DSN` 作用域内解析受限配置，不回退 `PG_DSN`
（issue #239）。连接串本身不写死。`connect()` 把连接失败收敛为自描述错误字符串
（工具层约定：不抛异常）。

schema DDL 与 `ensure_schema` 不在共享核心：它只归 CLI（issue #241）。
"""

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import psycopg2

log = logging.getLogger(__name__)

_DSN_ENV_VAR: ContextVar[str] = ContextVar("qstock_dsn_env_var", default="PG_DSN")


class MissingDsnError(RuntimeError):
    """指定的 DSN 环境变量未设置。"""


@contextmanager
def use_dsn_env(name: str) -> Iterator[None]:
    """在当前上下文临时切换缺省的 DSN 环境变量名，退出时恢复。"""
    token = _DSN_ENV_VAR.set(name)
    try:
        yield
    finally:
        _DSN_ENV_VAR.reset(token)


def get_dsn(env_var: str | None = None) -> str:
    name = env_var or _DSN_ENV_VAR.get()
    dsn = os.environ.get(name)
    if not dsn:
        raise MissingDsnError(
            f"环境变量 {name} 未设置：请配置 PostgreSQL 连接串，"
            "例如 postgresql://localhost/qstock"
        )
    return dsn


def connect(env_var: str | None = None) -> tuple[Any, str | None]:
    """按需建立连接：成功返回 (conn, None)，失败返回 (None, 错误描述)。"""
    try:
        dsn = get_dsn(env_var)
    except MissingDsnError as e:
        return None, str(e)
    try:
        return psycopg2.connect(dsn), None
    except Exception as e:  # noqa: BLE001 - 工具层把异常收敛为自描述错误
        log.exception("数据库连接失败")
        return None, f"数据库连接失败: {e}"
