"""套件共用夹具：runner 咨询锁、真实 PG 测试库清理与 schema、退避 sleep 置空。

#243 起测试按套件分目录，公共设施在 `tests/support/`，套件专属注入见各套件 conftest：

- `tests/cli/conftest.py`：`pg_test` 只注入 `PG_DSN`（不提供 `MCP_PG_DSN`）；
- `tests/mcp/conftest.py`：`pg_test` 只注入 `MCP_PG_DSN`，整个套件在 MCP DSN 作用域内；
- 其余套件（`core`/`adapters`/`integration`/`infra`）沿用本文件的 `pg_test`（`PG_DSN`）。

DB 测试约定：连真实 PostgreSQL 测试库；不可达时自动 skip（见 `tests.support.pg`）。
"""

import psycopg2
import pytest
from psycopg2 import sql
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT

from qstock_cli.testdb import TestRunnerConflict, test_runner_lock
from tests.support import pg


# pytest 会话持有 runner 咨询锁；同进程嵌套调用可重入。
@pytest.fixture(scope="session", autouse=True)
def _single_test_runner():
    """拒绝并发 runner：拿不到咨询锁直接退出（返回码 3），不产出误导性红结果。"""
    if not pg.reachable(pg.MAINT_DSN):
        yield  # PG 不可达：交由各用例 pg_test fixture 自行 skip
        return
    try:
        with test_runner_lock(pg.MAINT_DSN):
            yield
    except TestRunnerConflict:
        pytest.exit(
            "另一个测试 runner 正持有 qstock_test runner 锁"
            "（共享库不可并发，并发会互相清空数据制造假失败）；请先结束它再跑",
            returncode=3,
        )


@pytest.fixture(scope="session")
def _prepared_test_db(_single_test_runner):
    if not pg.reachable(pg.MAINT_DSN):
        pytest.skip("PostgreSQL 不可达，跳过 DB 测试")
    conn = psycopg2.connect(pg.MAINT_DSN)
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (pg.TEST_DB,))
        if not cur.fetchone():
            cur.execute(
                sql.SQL("CREATE DATABASE {}").format(sql.Identifier(pg.TEST_DB))
            )
    conn.close()

    pg.reset_test_schema(pg.TEST_DSN)
    conn = psycopg2.connect(pg.TEST_DSN)
    pg.ensure_schema(conn)
    conn.close()


@pytest.fixture(autouse=True)
def _no_backoff_sleep(monkeypatch):
    """重试退避 sleep 全局置空（issue #87）：测试不真的等待；退避专项测试
    在本夹具生效后自行覆盖为记录器。重试内核在共享核心
    `qstock_core.runtime.fallback`，补丁目标随之（#242）。"""
    monkeypatch.setattr("qstock_core.runtime.fallback.sleep", lambda _s: None)


@pytest.fixture
def pg_test_dsn(_prepared_test_db):
    """每个用例：清空已提交数据 + 保证标准 schema，返回测试库 DSN。"""
    pg.reset_test_db(pg.TEST_DSN)
    conn = psycopg2.connect(pg.TEST_DSN)
    pg.ensure_schema(conn)
    conn.close()
    return pg.TEST_DSN


@pytest.fixture
def pg_test(pg_test_dsn, monkeypatch):
    """注入 CLI/核心默认 DSN `PG_DSN`，并删掉 `MCP_PG_DSN`（MCP 套件另行覆盖）。

    非 MCP 套件不提供 `MCP_PG_DSN`：避免环境里残留的 MCP 受限配置渗入其他套件
    的连接（#243「DSN 注入单一」）。
    """
    monkeypatch.delenv("MCP_PG_DSN", raising=False)
    monkeypatch.setenv("PG_DSN", pg_test_dsn)
    return pg_test_dsn
