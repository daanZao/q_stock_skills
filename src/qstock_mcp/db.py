"""数据库连接与建表。

连接串环境变量名由 ContextVar 决定，缺省 `PG_DSN`（决策见 docs/adr/0002）；
MCP 入口在 `MCP_PG_DSN` 作用域内解析 DSN，不回退到 `PG_DSN`（issue #239）。
连接串本身不写死。connect() 把连接失败收敛为自描述错误字符串（工具层约定：不抛异常）。
"""

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from importlib import resources
from typing import Any

import psycopg2

log = logging.getLogger(__name__)

_DSN_ENV_VAR: ContextVar[str] = ContextVar("qstock_dsn_env_var", default="PG_DSN")


class MissingDsnError(RuntimeError):
    """当前作用域对应的 DSN 环境变量未设置。"""


@contextmanager
def use_dsn_env(name: str) -> Iterator[None]:
    """在当前上下文临时切换读取的 DSN 环境变量名，退出时恢复。"""
    token = _DSN_ENV_VAR.set(name)
    try:
        yield
    finally:
        _DSN_ENV_VAR.reset(token)


def get_dsn() -> str:
    name = _DSN_ENV_VAR.get()
    dsn = os.environ.get(name)
    if not dsn:
        raise MissingDsnError(
            f"环境变量 {name} 未设置：请配置 PostgreSQL 连接串，"
            "例如 postgresql://localhost/qstock"
        )
    return dsn


def connect() -> tuple[Any, str | None]:
    """按需建立连接：成功返回 (conn, None)，失败返回 (None, 错误描述)。"""
    try:
        dsn = get_dsn()
    except MissingDsnError as e:
        return None, str(e)
    try:
        return psycopg2.connect(dsn), None
    except Exception as e:  # noqa: BLE001 - 工具层把异常收敛为自描述错误
        log.exception("数据库连接失败")
        return None, f"数据库连接失败: {e}"


def ensure_schema(conn) -> list[str]:
    """幂等执行全部 DDL（sql/*.sql，按文件名排序），返回执行的文件名列表。"""
    sql_dir = resources.files("qstock_mcp").joinpath("sql")
    applied = []
    with conn.cursor() as cur:
        for entry in sorted(sql_dir.iterdir(), key=lambda e: e.name):
            if entry.name.endswith(".sql"):
                cur.execute(entry.read_text(encoding="utf-8"))
                applied.append(entry.name)
    conn.commit()
    return applied


def list_tables(conn) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
        )
        return [row[0] for row in cur.fetchall()]
