"""测试用 PostgreSQL 生命周期（#243）：DSN、清库、schema 重建与 runner 咨询锁。

DB 测试约定：连真实 PostgreSQL 测试库；不可达时自动 skip。
测试库默认 `qstock_test`（通过维护库 `postgres` 按需创建），可用环境变量覆盖：

- `QSTOCK_TEST_PG_DSN`：测试库连接串
- `QSTOCK_TEST_MAINT_DSN`：维护库连接串（用于建测试库）

`ensure_schema` 从 CLI 的 DDL 落点转出（schema 只归 `qstock_cli`，issue #241）：MCP 与
共享核心套件同样需要建表，但不该在测试文件里直接 import CLI 入口模块（#243）。
"""

import os

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT

from qstock_cli.ddl import ensure_schema  # noqa: F401 - 套件建表的唯一转出口

MAINT_DSN = os.environ.get("QSTOCK_TEST_MAINT_DSN", "postgresql://localhost/postgres")
TEST_DSN = os.environ.get(
    "QSTOCK_TEST_PG_DSN", "postgresql://localhost/qstock_test"
)
# 待建/待清库名随 DSN 覆盖（并行开发各自的隔离测试库，如 qstock_test_115）；
# 缺省仍为 qstock_test
TEST_DB = TEST_DSN.rsplit("/", 1)[-1]


def reachable(dsn: str) -> bool:
    try:
        psycopg2.connect(dsn, connect_timeout=2).close()
        return True
    except Exception:  # noqa: BLE001 - 任何连接失败都按不可达处理
        return False


def terminate_other_connections(cur, dbname: str) -> None:
    cur.execute(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
        " WHERE datname = %s AND pid <> pg_backend_pid()",
        (dbname,),
    )


def reset_test_schema(dsn: str) -> None:
    """重建空 public schema，仅供会话初始化和显式 schema 迁移用例使用。"""
    from qstock_cli.testdb import reset_schema

    reset_schema(dsn)


def reset_test_db(dsn: str) -> None:
    """终止残留会话并清空已提交数据，保留表结构；可重复执行。"""
    conn = psycopg2.connect(dsn)
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        with conn.cursor() as cur:
            terminate_other_connections(cur, conn.info.dbname)
            cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            tables = [row[0] for row in cur.fetchall()]
            if tables:
                cur.execute(
                    sql.SQL("TRUNCATE TABLE {} RESTART IDENTITY CASCADE").format(
                        sql.SQL(", ").join(sql.Identifier(table) for table in tables)
                    )
                )
    finally:
        conn.close()
