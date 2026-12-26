"""#237/#239 MCP 受限角色与真实 stdio：在独立 qstock_test_mcp_role_* 库验证。"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sys
import types
import uuid
import warnings
from unittest.mock import patch

import psycopg2
from psycopg2 import errors, sql
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT, make_dsn, parse_dsn
import pytest

from qstock_cli import scheduler
from qstock_cli.ddl import ensure_schema
from qstock_cli.restore_acceptance import _McpStdioClient

from tests.support.pg import MAINT_DSN, TEST_DSN
from tests.support.fixtures import REPO_ROOT

ROOT = REPO_ROOT
APPLY_SQL = ROOT / "scripts/mcp_pg_role.sql"
ROLLBACK_SQL = ROOT / "scripts/mcp_pg_role_rollback.sql"
MANUAL = ROOT / "docs" / "mcp-pg-role.md"
ROLE = "qstock_mcp"

READ_ONLY_TABLES = (
    "abnormal_monitor",
    "auction_snapshot",
    "auction_opportunity",
    "stock_daily_qfq",
    "stock_weekly_qfq",
    "overseas_daily",
    "consensus_forecast",
    "stock_fund_flow",
    "qfq_backfill_commit",
    "index_daily",
    "index_minute60",
    "stock_minute60_qfq",
    "market_snapshot",
    "market_indices",
    "market_boards",
    "sw_board_valuation",
    "zt_pool",
    "hot_pool",
    "ipo_calendar",
    "income_statement",
    "balance_sheet",
    "cash_flow_statement",
    "strong_stocks",
    "lhb_basic",
    "lhb_stock_detail",
    "lhb_stock_statistic",
    "lhb_yyb_capital",
    "lhb_yyb_most",
    "sw_industry_class",
    "sw_industry_meta",
    "collection_log",
    "stock_notice",
    "stock_notice_cursor",
    "stock_notice_pool",
)
WRITE_TABLES = ("news_items", "conclusions")
DENIED_TABLES = ("stock_daily_raw", "stock_qfq_event", "stock_list")
ACTIVE_TABLES = READ_ONLY_TABLES + WRITE_TABLES + DENIED_TABLES
ALL_TABLE_PRIVILEGES = (
    "SELECT",
    "INSERT",
    "UPDATE",
    "DELETE",
    "TRUNCATE",
    "REFERENCES",
    "TRIGGER",
    "MAINTAIN",
)
WHITELIST_SEQUENCES = ("news_items_id_seq", "conclusions_id_seq")
ROLE_ATTR_COLUMNS = (
    "rolcanlogin",
    "rolsuper",
    "rolcreatedb",
    "rolcreaterole",
    "rolreplication",
    "rolbypassrls",
    "rolinherit",
)


def _reachable(dsn: str) -> bool:
    try:
        psycopg2.connect(dsn, connect_timeout=2).close()
        return True
    except Exception:
        return False


def _dsn_for(dsn: str, *, dbname: str, user: str | None = None) -> str:
    params = parse_dsn(dsn)
    params["dbname"] = dbname
    if user is not None:
        params["user"] = user
        params.pop("password", None)
    return make_dsn(**params)


def _terminate_connections(conn, dbname: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
            " WHERE datname = %s AND pid <> pg_backend_pid()",
            (dbname,),
        )


def _role_snapshot(conn) -> dict | None:
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {', '.join(ROLE_ATTR_COLUMNS)} FROM pg_roles WHERE rolname = %s",
            (ROLE,),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return dict(zip(ROLE_ATTR_COLUMNS, row))


def _role_attrs(conn) -> dict:
    attrs = _role_snapshot(conn)
    assert attrs is not None, f"角色 {ROLE} 不存在"
    return attrs


def _role_oid(cur) -> int:
    cur.execute("SELECT oid FROM pg_roles WHERE rolname = %s", (ROLE,))
    row = cur.fetchone()
    assert row is not None, f"角色 {ROLE} 不存在"
    return row[0]


@pytest.fixture
def isolated_db():
    if not (_reachable(MAINT_DSN) and _reachable(TEST_DSN)):
        pytest.skip("PostgreSQL 不可达，跳过 MCP 受限角色权限测试")

    maint = psycopg2.connect(MAINT_DSN, connect_timeout=2)
    maint.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        with maint.cursor() as cur:
            cur.execute(
                "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
            )
            row = cur.fetchone()
        if not row or not row[0]:
            pytest.skip(
                "维护连接角色不是超级用户，无法创建/规范化 qstock_mcp 角色并验证真实权限"
            )

        if _role_snapshot(maint) is not None:
            pytest.skip(
                "固定 cluster 角色 qstock_mcp 在测试前已存在；"
                "为不修改既有角色，跳过隔离权限验证"
            )
        dbname = f"qstock_test_mcp_role_{uuid.uuid4().hex[:12]}"
        assert dbname.startswith("qstock_test_mcp_role_")
        try:
            with maint.cursor() as cur:
                cur.execute(
                    sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname))
                )
        except errors.InsufficientPrivilege as exc:
            pytest.skip(f"当前 PG 角色权限不足，无法创建隔离测试库: {exc}")

        admin_dsn = _dsn_for(TEST_DSN, dbname=dbname)
        role_dsn = _dsn_for(TEST_DSN, dbname=dbname, user=ROLE)
        try:
            conn = psycopg2.connect(admin_dsn, connect_timeout=3)
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT current_user")
                    admin_user = cur.fetchone()[0]
                ensure_schema(conn)
            finally:
                conn.close()
            yield types.SimpleNamespace(
                admin_dsn=admin_dsn,
                role_dsn=role_dsn,
                dbname=dbname,
                admin_user=admin_user,
                maint_dsn=MAINT_DSN,
            )
        finally:
            try:
                _terminate_connections(maint, dbname)
                with maint.cursor() as cur:
                    cur.execute(
                        sql.SQL("DROP DATABASE IF EXISTS {}").format(
                            sql.Identifier(dbname)
                        )
                    )
            finally:
                try:
                    if _role_snapshot(maint) is not None:
                        with maint.cursor() as cur:
                            role_oid = _role_oid(cur)
                            cur.execute(
                                "SELECT r.rolname FROM pg_auth_members m"
                                " JOIN pg_roles r ON r.oid = m.roleid"
                                " WHERE m.member = %s",
                                (role_oid,),
                            )
                            memberships = [r[0] for r in cur.fetchall()]
                            for role_name in memberships:
                                cur.execute(
                                    sql.SQL("REVOKE {} FROM {}").format(
                                        sql.Identifier(role_name),
                                        sql.Identifier(ROLE),
                                    )
                                )
                            cur.execute(
                                sql.SQL("DROP ROLE IF EXISTS {}").format(
                                    sql.Identifier(ROLE)
                                )
                            )
                except Exception as exc:  # noqa: BLE001 - 清理失败不应掩盖测试结果
                    warnings.warn(f"清理隔离角色状态失败: {exc}")
    finally:
        maint.close()


def _run_script(env, script: Path, *, expected: str | None) -> None:
    conn = psycopg2.connect(env.admin_dsn, connect_timeout=3)
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        with conn.cursor() as cur:
            if expected is not None:
                cur.execute(
                    "SELECT set_config('qstock.expected_database', %s, false)",
                    (expected,),
                )
            cur.execute(script.read_text(encoding="utf-8"))
    finally:
        conn.close()


def _admin_execute(dsn: str, statement) -> None:
    conn = psycopg2.connect(dsn, connect_timeout=3)
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        with conn.cursor() as cur:
            cur.execute(statement)
    finally:
        conn.close()


def _admin_scalar(dsn: str, query: str):
    conn = psycopg2.connect(dsn, connect_timeout=3)
    try:
        with conn.cursor() as cur:
            cur.execute(query)
            return cur.fetchone()[0]
    finally:
        conn.close()


def _server_version_num(conn) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT current_setting('server_version_num')::int")
        return cur.fetchone()[0]


def _table_privileges(conn) -> tuple[str, ...]:
    if _server_version_num(conn) >= 170000:
        return ALL_TABLE_PRIVILEGES
    return tuple(p for p in ALL_TABLE_PRIVILEGES if p != "MAINTAIN")


def _public_acl_snapshot(admin_dsn: str) -> list[tuple[str, bool]]:
    query_template = """
        SELECT 'db:' || p.priv,
               has_database_privilege('public', current_database(), p.priv)
        FROM unnest(ARRAY['CONNECT', 'TEMP', 'CREATE']) AS p(priv)
        UNION ALL
        SELECT 'schema:' || n.nspname || ':' || p.priv,
               has_schema_privilege('public', n.oid, p.priv)
        FROM pg_namespace n
        CROSS JOIN unnest(ARRAY['USAGE', 'CREATE']) AS p(priv)
        WHERE n.nspname NOT LIKE 'pg\\_%' ESCAPE '\\'
          AND n.nspname <> 'information_schema'
        UNION ALL
        SELECT 'table:' || n.nspname || '.' || c.relname || ':' || p.priv,
               has_table_privilege('public', c.oid, p.priv)
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        CROSS JOIN unnest($table_privs$) AS p(priv)
        WHERE n.nspname NOT LIKE 'pg\\_%' ESCAPE '\\'
          AND n.nspname <> 'information_schema'
          AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
        UNION ALL
        SELECT 'sequence:' || n.nspname || '.' || c.relname || ':' || p.priv,
               has_sequence_privilege('public', c.oid, p.priv)
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        CROSS JOIN unnest(ARRAY['USAGE', 'SELECT', 'UPDATE']) AS p(priv)
        WHERE n.nspname NOT LIKE 'pg\\_%' ESCAPE '\\'
          AND n.nspname <> 'information_schema'
          AND c.relkind = 'S'
        UNION ALL
        SELECT 'column:' || n.nspname || '.' || c.relname || '.' || a.attname
               || ':' || p.priv,
               has_column_privilege('public', c.oid, a.attnum, p.priv)
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        CROSS JOIN unnest(ARRAY[
            'SELECT', 'INSERT', 'UPDATE', 'REFERENCES'
        ]) AS p(priv)
        WHERE n.nspname NOT LIKE 'pg\\_%' ESCAPE '\\'
          AND n.nspname <> 'information_schema'
          AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
          AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY 1
    """
    conn = psycopg2.connect(admin_dsn, connect_timeout=3)
    try:
        table_privs = _table_privileges(conn)
        table_privs_sql = "ARRAY[" + ", ".join(
            f"'{privilege}'" for privilege in table_privs
        ) + "]"
        query = query_template.replace("$table_privs$", table_privs_sql)
        with conn.cursor() as cur:
            cur.execute(query)
            return [(label, bool(value)) for label, value in cur.fetchall()]
    finally:
        conn.close()


def _assert_insufficient_privilege(conn, statement: str) -> None:
    with conn.cursor() as cur:
        with pytest.raises(errors.InsufficientPrivilege):
            cur.execute(statement)


def _connect_role(env):
    try:
        conn = psycopg2.connect(env.role_dsn, connect_timeout=3)
    except psycopg2.OperationalError as exc:
        message = str(exc).lower()
        auth_markers = (
            "password",
            "authentication",
            "no pg_hba.conf entry",
            "fe_sendauth",
            "口令",
            "认证",
        )
        if any(marker in message for marker in auth_markers):
            pytest.skip(
                "隔离库本地认证要求口令，无法以 qstock_mcp 建立真实角色连接: "
                f"{exc}"
            )
        raise
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    return conn


def _first_column(admin_dsn: str, table: str) -> str:
    conn = psycopg2.connect(admin_dsn, connect_timeout=3)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_schema = 'public' AND table_name = %s"
                " ORDER BY ordinal_position LIMIT 1",
                (table,),
            )
            row = cur.fetchone()
    finally:
        conn.close()
    assert row is not None, f"表 {table} 无列"
    return row[0]


def _assert_role_clean(conn) -> None:
    with conn.cursor() as cur:
        role_oid = _role_oid(cur)
        cur.execute("SELECT count(*) FROM pg_auth_members WHERE member = %s", (role_oid,))
        assert cur.fetchone()[0] == 0
        cur.execute(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n"
            " ON n.oid = c.relnamespace"
            " WHERE c.relowner = %s"
            " AND n.nspname NOT LIKE 'pg_temp%%'"
            " AND n.nspname NOT LIKE 'pg_toast_temp%%'",
            (role_oid,),
        )
        assert cur.fetchone()[0] == 0
        cur.execute(
            "SELECT count(*) FROM pg_namespace WHERE nspowner = %s"
            " AND nspname NOT LIKE 'pg_temp%%'",
            (role_oid,),
        )
        assert cur.fetchone()[0] == 0
        cur.execute(
            "SELECT count(*) FROM pg_database"
            " WHERE datdba = %s AND datname = current_database()",
            (role_oid,),
        )
        assert cur.fetchone()[0] == 0


def _assert_whitelist_matrix(admin_dsn: str) -> None:
    conn = psycopg2.connect(admin_dsn, connect_timeout=3)
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        attrs = _role_attrs(conn)
        assert attrs == {
            "rolcanlogin": True,
            "rolsuper": False,
            "rolcreatedb": False,
            "rolcreaterole": False,
            "rolreplication": False,
            "rolbypassrls": False,
            "rolinherit": False,
        }
        _assert_role_clean(conn)
        table_privileges = _table_privileges(conn)

        with conn.cursor() as cur:
            for table in ACTIVE_TABLES:
                qualified = f"public.{table}"
                for privilege in table_privileges:
                    cur.execute(
                        "SELECT has_table_privilege(%s, %s, %s)",
                        (ROLE, qualified, privilege),
                    )
                    allowed = bool(cur.fetchone()[0])
                    if table in READ_ONLY_TABLES:
                        expected = privilege == "SELECT"
                    elif table in WRITE_TABLES:
                        expected = privilege in ("SELECT", "INSERT", "UPDATE")
                    else:
                        expected = False
                    assert allowed is expected, (
                        f"{qualified} {privilege} 应={expected}，实际={allowed}"
                    )

            cur.execute(
                "SELECT relname FROM pg_class c JOIN pg_namespace n"
                " ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'public' AND c.relkind = 'S' ORDER BY 1"
            )
            sequences = [row[0] for row in cur.fetchall()]
            assert set(WHITELIST_SEQUENCES) <= set(sequences)
            for sequence in sequences:
                qualified = f"public.{sequence}"
                for privilege in ("USAGE", "SELECT", "UPDATE"):
                    cur.execute(
                        "SELECT has_sequence_privilege(%s, %s, %s)",
                        (ROLE, qualified, privilege),
                    )
                    allowed = bool(cur.fetchone()[0])
                    expected = (
                        privilege == "USAGE" and sequence in WHITELIST_SEQUENCES
                    )
                    assert allowed is expected, (
                        f"{qualified} {privilege} 应={expected}，实际={allowed}"
                    )

            cur.execute(
                "SELECT has_schema_privilege(%s, 'public', 'USAGE')",
                (ROLE,),
            )
            assert cur.fetchone()[0] is True
            cur.execute(
                "SELECT has_schema_privilege(%s, 'public', 'CREATE')",
                (ROLE,),
            )
            assert cur.fetchone()[0] is False
            cur.execute(
                "SELECT has_database_privilege(%s, current_database(), 'CREATE')",
                (ROLE,),
            )
            assert cur.fetchone()[0] is False
            cur.execute(
                "SELECT has_database_privilege(%s, current_database(), 'CONNECT')",
                (ROLE,),
            )
            assert cur.fetchone()[0] is True
            cur.execute(
                "SELECT has_database_privilege(%s, current_database(), 'TEMP')",
                (ROLE,),
            )
            assert cur.fetchone()[0] is True

            cur.execute(
                "SELECT has_column_privilege(%s, 'public.stock_daily_raw',"
                " 'stock_code', 'SELECT')",
                (ROLE,),
            )
            assert cur.fetchone()[0] is False
            cur.execute(
                "SELECT has_column_privilege(%s, 'public.stock_daily_qfq',"
                " 'close', 'SELECT')",
                (ROLE,),
            )
            assert cur.fetchone()[0] is True
            cur.execute(
                "SELECT has_column_privilege(%s, 'public.stock_daily_qfq',"
                " 'close', 'UPDATE')",
                (ROLE,),
            )
            assert cur.fetchone()[0] is False

            cur.execute(
                "SELECT count(*) FROM pg_default_acl a"
                " CROSS JOIN LATERAL aclexplode(a.defaclacl) e"
                " WHERE e.grantee = (SELECT oid FROM pg_roles WHERE rolname = %s)",
                (ROLE,),
            )
            assert cur.fetchone()[0] == 0

    finally:
        conn.close()


def _non_comment_sql(path: Path) -> str:
    lines = [
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("--")
    ]
    return "\n".join(lines).upper()


def test_apply_sets_restricted_role_and_whitelist_matrix(isolated_db):
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _assert_whitelist_matrix(isolated_db.admin_dsn)


def test_reapply_revokes_extra_grants_and_normalizes_role(isolated_db):
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)

    conn = psycopg2.connect(isolated_db.admin_dsn, connect_timeout=3)
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "GRANT INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER"
                " ON TABLE public.stock_daily_qfq TO qstock_mcp"
            )
            cur.execute(
                "GRANT ALL PRIVILEGES ON TABLE public.stock_daily_raw"
                " TO qstock_mcp"
            )
            cur.execute(
                "GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES,"
                " TRIGGER ON TABLE public.news_items TO qstock_mcp"
            )
            cur.execute(
                "GRANT ALL PRIVILEGES ON SEQUENCE public.news_items_id_seq,"
                " public.collection_log_id_seq TO qstock_mcp"
            )
            cur.execute("GRANT CREATE ON SCHEMA public TO qstock_mcp")
            cur.execute(
                sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                    sql.Identifier(isolated_db.dbname),
                    sql.Identifier(ROLE),
                )
            )
            cur.execute(
                "GRANT SELECT (stock_code) ON public.stock_daily_raw"
                " TO qstock_mcp"
            )
            cur.execute(
                "ALTER ROLE qstock_mcp CREATEDB INHERIT NOLOGIN"
            )
            cur.execute(
                "CREATE TABLE public.unlisted_probe (id int);"
                " INSERT INTO public.unlisted_probe VALUES (1)"
            )
    finally:
        conn.close()

    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _assert_whitelist_matrix(isolated_db.admin_dsn)

    conn = psycopg2.connect(isolated_db.admin_dsn, connect_timeout=3)
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT has_column_privilege(%s, 'public.stock_daily_raw',"
                " 'stock_code', 'SELECT')",
                (ROLE,),
            )
            assert cur.fetchone()[0] is False
            cur.execute(
                "SELECT has_table_privilege(%s, 'public.unlisted_probe',"
                " 'SELECT')",
                (ROLE,),
            )
            assert cur.fetchone()[0] is False
            cur.execute(
                "CREATE TABLE public.future_unlisted (id int)"
            )
            cur.execute(
                "SELECT has_table_privilege(%s, 'public.future_unlisted',"
                " 'SELECT')",
                (ROLE,),
            )
            assert cur.fetchone()[0] is False
    finally:
        conn.close()


def test_role_connection_enforces_allowed_and_denied_operations(isolated_db):
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    role_conn = _connect_role(isolated_db)
    try:
        with role_conn.cursor() as cur:
            for table in READ_ONLY_TABLES + WRITE_TABLES:
                cur.execute(f"SELECT 1 FROM public.{table} LIMIT 0")

            cur.execute(
                "INSERT INTO public.news_items"
                " (news_code, subject_type, subject_code, information_type,"
                " title, content, publish_time, raw)"
                " VALUES ('NW1', 'stock', '600519', 'NEWS', 'title-1', 'body',"
                " '2026-12-16T09:00:00+08:00', '{}'::jsonb)"
                " ON CONFLICT (news_code, subject_type, subject_code)"
                " DO UPDATE SET title = EXCLUDED.title RETURNING id"
            )
            news_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO public.news_items"
                " (news_code, subject_type, subject_code, information_type,"
                " title, content, publish_time, raw)"
                " VALUES ('NW1', 'stock', '600519', 'NEWS', 'title-2', 'body',"
                " '2026-12-16T09:00:00+08:00', '{}'::jsonb)"
                " ON CONFLICT (news_code, subject_type, subject_code)"
                " DO UPDATE SET title = EXCLUDED.title RETURNING id"
            )
            assert cur.fetchone()[0] == news_id
            cur.execute(
                "SELECT title FROM public.news_items WHERE id = %s", (news_id,)
            )
            assert cur.fetchone()[0] == "title-2"

            cur.execute(
                "INSERT INTO public.conclusions"
                " (subject_type, subject_code, trade_date, conclusion_type,"
                " payload)"
                " VALUES ('stock', '600519', '20261216', 'sepa.stage',"
                " '{\"stage\": 1}'::jsonb)"
                " ON CONFLICT (subject_type, subject_code, trade_date,"
                " conclusion_type) DO UPDATE SET payload = EXCLUDED.payload"
                " RETURNING id"
            )
            conclusion_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO public.conclusions"
                " (subject_type, subject_code, trade_date, conclusion_type,"
                " payload)"
                " VALUES ('stock', '600519', '20261216', 'sepa.stage',"
                " '{\"stage\": 2}'::jsonb)"
                " ON CONFLICT (subject_type, subject_code, trade_date,"
                " conclusion_type) DO UPDATE SET payload = EXCLUDED.payload"
                " RETURNING id"
            )
            assert cur.fetchone()[0] == conclusion_id
            cur.execute(
                "SELECT payload->>'stage' FROM public.conclusions WHERE id = %s",
                (conclusion_id,),
            )
            assert cur.fetchone()[0] == "2"

            _assert_insufficient_privilege(
                role_conn, "DELETE FROM public.news_items WHERE false"
            )
            _assert_insufficient_privilege(
                role_conn, "DELETE FROM public.conclusions WHERE false"
            )
            _assert_insufficient_privilege(
                role_conn, "TRUNCATE public.news_items"
            )
            _assert_insufficient_privilege(
                role_conn, "TRUNCATE public.conclusions"
            )
            for table in READ_ONLY_TABLES:
                column = _first_column(isolated_db.admin_dsn, table)
                _assert_insufficient_privilege(
                    role_conn, f"INSERT INTO public.{table} SELECT * FROM public.{table} WHERE false"
                )
                _assert_insufficient_privilege(
                    role_conn,
                    f"UPDATE public.{table} SET {sql.Identifier(column).string} ="
                    f" {sql.Identifier(column).string} WHERE false",
                )
                _assert_insufficient_privilege(
                    role_conn, f"DELETE FROM public.{table} WHERE false"
                )
                _assert_insufficient_privilege(
                    role_conn, f"TRUNCATE public.{table}"
                )

            for table in DENIED_TABLES:
                column = _first_column(isolated_db.admin_dsn, table)
                _assert_insufficient_privilege(
                    role_conn, f"SELECT 1 FROM public.{table} LIMIT 0"
                )
                _assert_insufficient_privilege(
                    role_conn, f"INSERT INTO public.{table} SELECT * FROM public.{table} WHERE false"
                )
                _assert_insufficient_privilege(
                    role_conn,
                    f"UPDATE public.{table} SET {sql.Identifier(column).string} ="
                    f" {sql.Identifier(column).string} WHERE false",
                )
                _assert_insufficient_privilege(
                    role_conn, f"DELETE FROM public.{table} WHERE false"
                )
                _assert_insufficient_privilege(
                    role_conn, f"TRUNCATE public.{table}"
                )

            cur.execute("SELECT nextval('public.news_items_id_seq')")
            cur.execute("SELECT nextval('public.conclusions_id_seq')")
            _assert_insufficient_privilege(
                role_conn, "SELECT nextval('public.collection_log_id_seq')"
            )
            _assert_insufficient_privilege(
                role_conn, "SELECT setval('public.news_items_id_seq', 1)"
            )
            _assert_insufficient_privilege(
                role_conn, "SELECT last_value FROM public.news_items_id_seq"
            )

            _assert_insufficient_privilege(
                role_conn, "CREATE TABLE public.mcp_forbidden (id int)"
            )
            _assert_insufficient_privilege(
                role_conn, "CREATE SCHEMA mcp_forbidden"
            )
            _assert_insufficient_privilege(
                role_conn,
                "ALTER TABLE public.stock_daily_qfq ADD COLUMN forbidden int",
            )
            _assert_insufficient_privilege(
                role_conn,
                "ALTER TABLE public.stock_daily_raw ADD COLUMN forbidden int",
            )

            cur.execute("CREATE TEMP TABLE mcp_session_temp (id int)")
            cur.execute("INSERT INTO mcp_session_temp VALUES (1)")
            cur.execute("SELECT count(*) FROM mcp_session_temp")
            assert cur.fetchone()[0] == 1
    finally:
        role_conn.close()

    admin_conn = psycopg2.connect(isolated_db.admin_dsn, connect_timeout=3)
    admin_conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        with admin_conn.cursor() as cur:
            cur.execute(
                "SELECT to_regclass('public.mcp_forbidden') IS NULL,"
                " to_regclass('public.mcp_session_temp') IS NULL"
            )
            assert cur.fetchone() == (True, True)
    finally:
        admin_conn.close()


def test_rollback_is_idempotent_and_reapply_restores(isolated_db):
    _run_script(isolated_db, ROLLBACK_SQL, expected=isolated_db.dbname)

    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    role_conn = _connect_role(isolated_db)
    try:
        with role_conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM public.stock_daily_qfq")
            cur.fetchone()
    finally:
        role_conn.close()

    _run_script(isolated_db, ROLLBACK_SQL, expected=isolated_db.dbname)
    _run_script(isolated_db, ROLLBACK_SQL, expected=isolated_db.dbname)

    admin_conn = psycopg2.connect(isolated_db.admin_dsn, connect_timeout=3)
    admin_conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        attrs = _role_attrs(admin_conn)
        assert attrs["rolcanlogin"] is False
        _assert_role_clean(admin_conn)
        table_privileges = _table_privileges(admin_conn)
        with admin_conn.cursor() as cur:
            for table in ACTIVE_TABLES:
                for privilege in table_privileges:
                    cur.execute(
                        "SELECT has_table_privilege(%s, %s, %s)",
                        (ROLE, f"public.{table}", privilege),
                    )
                    assert cur.fetchone()[0] is False, (
                        f"回滚后 {table} 仍有 {privilege}"
                    )
            cur.execute(
                "SELECT relname FROM pg_class c JOIN pg_namespace n"
                " ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'public' AND c.relkind = 'S'"
            )
            for (sequence,) in cur.fetchall():
                for privilege in ("USAGE", "SELECT", "UPDATE"):
                    cur.execute(
                        "SELECT has_sequence_privilege(%s, %s, %s)",
                        (ROLE, f"public.{sequence}", privilege),
                    )
                    assert cur.fetchone()[0] is False, (
                        f"回滚后 {sequence} 仍有 {privilege}"
                    )
            cur.execute(
                "SELECT has_schema_privilege(%s, 'public', 'CREATE')",
                (ROLE,),
            )
            assert cur.fetchone()[0] is False
            cur.execute(
                "SELECT has_database_privilege(%s, current_database(), 'CREATE')",
                (ROLE,),
            )
            assert cur.fetchone()[0] is False
            cur.execute(
                "SELECT count(*) FROM pg_roles WHERE rolname = %s", (ROLE,)
            )
            assert cur.fetchone()[0] == 1
    finally:
        admin_conn.close()

    with pytest.raises(
        psycopg2.OperationalError,
        match="not permitted to log in|不允许登录",
    ):
        psycopg2.connect(isolated_db.role_dsn, connect_timeout=3)

    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _assert_whitelist_matrix(isolated_db.admin_dsn)
    role_conn = _connect_role(isolated_db)
    try:
        with role_conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM public.collection_log")
            cur.fetchone()
    finally:
        role_conn.close()


def test_target_database_guard_and_preflight_failures(isolated_db):
    guard_match = "目标库与 qstock.expected_database 不符"
    with pytest.raises(errors.RaiseException, match=guard_match):
        _run_script(isolated_db, APPLY_SQL, expected="qstock_not_this_db")
    with pytest.raises(errors.RaiseException, match=guard_match):
        _run_script(isolated_db, APPLY_SQL, expected=None)
    with pytest.raises(errors.RaiseException, match=guard_match):
        _run_script(isolated_db, ROLLBACK_SQL, expected="qstock_not_this_db")

    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)

    admin_conn = psycopg2.connect(isolated_db.admin_dsn, connect_timeout=3)
    admin_conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        with admin_conn.cursor() as cur:
            cur.execute("ALTER TABLE public.stock_list OWNER TO qstock_mcp")
    finally:
        admin_conn.close()
    with pytest.raises(errors.RaiseException, match="拥有对象"):
        _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)

    admin_conn = psycopg2.connect(isolated_db.admin_dsn, connect_timeout=3)
    admin_conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        with admin_conn.cursor() as cur:
            cur.execute(
                sql.SQL("ALTER TABLE public.stock_list OWNER TO {}").format(
                    sql.Identifier(isolated_db.admin_user)
                )
            )
            cur.execute("GRANT pg_read_all_data TO qstock_mcp")
    finally:
        admin_conn.close()
    try:
        with pytest.raises(errors.RaiseException, match="角色成员关系"):
            _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    finally:
        admin_conn = psycopg2.connect(isolated_db.admin_dsn, connect_timeout=3)
        admin_conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
        try:
            with admin_conn.cursor() as cur:
                cur.execute("REVOKE pg_read_all_data FROM qstock_mcp")
        finally:
            admin_conn.close()

    admin_conn = psycopg2.connect(isolated_db.admin_dsn, connect_timeout=3)
    admin_conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        with admin_conn.cursor() as cur:
            cur.execute("DROP TABLE public.sw_industry_meta")
    finally:
        admin_conn.close()
    with pytest.raises(
        errors.RaiseException,
        match="缺少现役表.*sw_industry_meta",
    ):
        _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)



@pytest.mark.parametrize(
    ("setup_sql", "expected_match"),
    [
        pytest.param(
            "GRANT SELECT ON TABLE public.stock_daily_raw TO PUBLIC",
            "超出白名单的有效表权限",
            id="public-select-denylisted-table",
        ),
        pytest.param(
            "GRANT UPDATE ON TABLE public.stock_daily_qfq TO PUBLIC",
            "超出白名单的有效表权限",
            id="public-extra-priv-on-readonly-table",
        ),
        pytest.param(
            "GRANT DELETE ON TABLE public.news_items TO PUBLIC",
            "超出白名单的有效表权限",
            id="public-delete-on-write-table",
        ),
        pytest.param(
            "GRANT USAGE ON SEQUENCE public.collection_log_id_seq TO PUBLIC",
            "超出白名单的有效序列权限",
            id="public-usage-on-denylisted-sequence",
        ),
        pytest.param(
            "GRANT SELECT (stock_code) ON TABLE public.stock_daily_raw"
            " TO PUBLIC",
            "超出白名单的有效列权限",
            id="public-column-select-on-denylisted-table",
        ),
        pytest.param(
            "GRANT CREATE ON SCHEMA public TO PUBLIC",
            "schema 具有有效 CREATE",
            id="public-create-on-public-schema",
        ),
        pytest.param(
            "CREATE SCHEMA shadow_exposure;"
            " GRANT USAGE ON SCHEMA shadow_exposure TO PUBLIC",
            "非 public schema",
            id="public-usage-on-non-public-schema",
        ),
    ],
)
def test_public_acl_exposure_is_rejected_atomically(
    isolated_db, setup_sql, expected_match
):
    _admin_execute(isolated_db.admin_dsn, setup_sql)
    with pytest.raises(errors.RaiseException, match=expected_match):
        _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    assert (
        _admin_scalar(
            isolated_db.admin_dsn,
            "SELECT count(*) FROM pg_roles WHERE rolname = 'qstock_mcp'",
        )
        == 0
    )


def test_public_database_create_exposure_is_rejected_atomically(isolated_db):
    _admin_execute(
        isolated_db.admin_dsn,
        sql.SQL("GRANT CREATE ON DATABASE {} TO PUBLIC").format(
            sql.Identifier(isolated_db.dbname)
        ),
    )
    with pytest.raises(errors.RaiseException, match="数据库 CREATE"):
        _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    assert (
        _admin_scalar(
            isolated_db.admin_dsn,
            "SELECT count(*) FROM pg_roles WHERE rolname = 'qstock_mcp'",
        )
        == 0
    )
    assert (
        _admin_scalar(
            isolated_db.admin_dsn,
            "SELECT has_database_privilege('public', current_database(),"
            " 'CREATE')",
        )
        is True
    )


def test_apply_and_rollback_preserve_public_acl(isolated_db):
    _admin_execute(
        isolated_db.admin_dsn,
        "GRANT SELECT ON TABLE public.news_items TO PUBLIC;"
        " GRANT USAGE ON SEQUENCE public.news_items_id_seq TO PUBLIC",
    )
    before = _public_acl_snapshot(isolated_db.admin_dsn)
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    assert _public_acl_snapshot(isolated_db.admin_dsn) == before
    _run_script(isolated_db, ROLLBACK_SQL, expected=isolated_db.dbname)
    assert _public_acl_snapshot(isolated_db.admin_dsn) == before


@pytest.mark.parametrize(
    "setup_sql",
    [
        pytest.param(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public"
            " GRANT SELECT ON TABLES TO PUBLIC",
            id="default-table-priv-to-public",
        ),
        pytest.param(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public"
            " GRANT USAGE ON SEQUENCES TO PUBLIC",
            id="default-sequence-priv-to-public",
        ),
    ],
)
def test_default_acl_public_grant_is_rejected_atomically(
    isolated_db, setup_sql
):
    _admin_execute(isolated_db.admin_dsn, setup_sql)
    with pytest.raises(errors.RaiseException, match="默认权限"):
        _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    assert (
        _admin_scalar(
            isolated_db.admin_dsn,
            "SELECT count(*) FROM pg_roles WHERE rolname = 'qstock_mcp'",
        )
        == 0
    )
    assert (
        _admin_scalar(
            isolated_db.admin_dsn, "SELECT count(*) FROM pg_default_acl"
        )
        == 1
    )


def test_default_acl_role_grant_is_rejected_without_partial_changes(
    isolated_db,
):
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _admin_execute(
        isolated_db.admin_dsn,
        sql.SQL(
            "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public"
            " GRANT USAGE ON SEQUENCES TO {}"
        ).format(
            sql.Identifier(isolated_db.admin_user),
            sql.Identifier(ROLE),
        ),
    )
    _admin_execute(
        isolated_db.admin_dsn,
        "GRANT DELETE ON TABLE public.stock_daily_qfq TO qstock_mcp",
    )
    _admin_execute(
        isolated_db.admin_dsn, "ALTER ROLE qstock_mcp CREATEDB"
    )
    with pytest.raises(errors.RaiseException, match="默认权限"):
        _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    assert (
        _admin_scalar(
            isolated_db.admin_dsn,
            "SELECT rolcreatedb FROM pg_roles WHERE rolname = 'qstock_mcp'",
        )
        is True
    )
    assert (
        _admin_scalar(
            isolated_db.admin_dsn,
            "SELECT has_table_privilege('qstock_mcp',"
            " 'public.stock_daily_qfq', 'DELETE')",
        )
        is True
    )
    assert (
        _admin_scalar(
            isolated_db.admin_dsn, "SELECT count(*) FROM pg_default_acl"
        )
        == 1
    )


def test_non_public_schema_role_grants_including_columns_are_revoked(
    isolated_db,
):
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _admin_execute(
        isolated_db.admin_dsn,
        "CREATE SCHEMA shadow_role;"
        " CREATE TABLE shadow_role.items (id int, secret int);"
        " CREATE SEQUENCE shadow_role.items_id_seq",
    )
    _admin_execute(
        isolated_db.admin_dsn,
        "GRANT USAGE ON SCHEMA shadow_role TO qstock_mcp;"
        " GRANT SELECT (secret) ON TABLE shadow_role.items TO qstock_mcp;"
        " GRANT USAGE ON SEQUENCE shadow_role.items_id_seq TO qstock_mcp",
    )
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    assert (
        _admin_scalar(
            isolated_db.admin_dsn,
            "SELECT has_schema_privilege('qstock_mcp', 'shadow_role',"
            " 'USAGE')",
        )
        is False
    )
    assert (
        _admin_scalar(
            isolated_db.admin_dsn,
            "SELECT has_table_privilege('qstock_mcp',"
            " 'shadow_role.items', 'SELECT')",
        )
        is False
    )
    assert (
        _admin_scalar(
            isolated_db.admin_dsn,
            "SELECT EXISTS (SELECT 1 FROM pg_attribute a"
            " CROSS JOIN LATERAL aclexplode(a.attacl) e"
            " WHERE a.attrelid = 'shadow_role.items'::regclass"
            " AND a.attname = 'secret'"
            " AND e.grantee = (SELECT oid FROM pg_roles"
            " WHERE rolname = 'qstock_mcp'))",
        )
        is False
    )
    assert (
        _admin_scalar(
            isolated_db.admin_dsn,
            "SELECT has_column_privilege('qstock_mcp',"
            " 'shadow_role.items', 'secret', 'SELECT')",
        )
        is False
    )
    assert (
        _admin_scalar(
            isolated_db.admin_dsn,
            "SELECT has_sequence_privilege('qstock_mcp',"
            " 'shadow_role.items_id_seq', 'USAGE')",
        )
        is False
    )


def test_ownership_preflight_rejects_function_owned_by_role_atomically(
    isolated_db,
):
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _admin_execute(
        isolated_db.admin_dsn,
        "CREATE FUNCTION public.mcp_owned_probe() RETURNS integer"
        " LANGUAGE sql AS 'SELECT 1';"
        " ALTER FUNCTION public.mcp_owned_probe() OWNER TO qstock_mcp",
    )
    _admin_execute(
        isolated_db.admin_dsn, "ALTER ROLE qstock_mcp CREATEDB"
    )
    with pytest.raises(errors.RaiseException, match="拥有对象"):
        _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    assert (
        _admin_scalar(
            isolated_db.admin_dsn,
            "SELECT rolcreatedb FROM pg_roles WHERE rolname = 'qstock_mcp'",
        )
        is True
    )
    assert (
        _admin_scalar(
            isolated_db.admin_dsn,
            "SELECT pg_get_userbyid(proowner) FROM pg_proc"
            " WHERE proname = 'mcp_owned_probe'",
        )
        == ROLE
    )



def test_public_maintain_exposure_is_rejected_atomically(isolated_db):
    version = _admin_scalar(
        isolated_db.admin_dsn,
        "SELECT current_setting('server_version_num')::int",
    )
    if version < 170000:
        pytest.skip("PostgreSQL <17 不支持 MAINTAIN 权限")
    _admin_execute(
        isolated_db.admin_dsn,
        "GRANT MAINTAIN ON TABLE public.stock_daily_raw TO PUBLIC",
    )
    with pytest.raises(
        errors.RaiseException, match="超出白名单的有效表权限"
    ):
        _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    assert (
        _admin_scalar(
            isolated_db.admin_dsn,
            "SELECT count(*) FROM pg_roles WHERE rolname = 'qstock_mcp'",
        )
        == 0
    )
    assert (
        _admin_scalar(
            isolated_db.admin_dsn,
            "SELECT has_table_privilege('public',"
            " 'public.stock_daily_raw', 'MAINTAIN')",
        )
        is True
    )


MCP_SERVER = Path(sys.executable).with_name("qstock-mcp")
EXPECTED_MCP_TOOLS = {
    "baostock_lock",
    "query_daily_qfq",
    "query_amount_rank",
    "query_financials",
    "query_weekly_qfq",
    "query_overseas_daily",
    "query_consensus_forecast",
    "query_stock_fund_flow",
    "query_sw_board_daily",
    "query_index_daily",
    "query_index_minute60",
    "query_minute60_qfq",
    "query_snapshot",
    "query_board_data",
    "query_collection_log",
    "get_fundamentals",
    "mx_query",
    "mx_search",
    "query_news",
    "save_conclusion",
    "query_conclusions",
}


@contextmanager
def _spawn_mcp(env: dict[str, str]):
    assert MCP_SERVER.is_file(), f"缺少真实 MCP 入口: {MCP_SERVER}"
    proc_env = dict(os.environ)
    for key in ("PG_DSN", "MCP_PG_DSN", "MX_APIKEY"):
        proc_env.pop(key, None)
    proc_env.update(env)
    with patch.dict(os.environ, proc_env, clear=True):
        client = _McpStdioClient([str(MCP_SERVER)])
    try:
        yield client
    finally:
        client.close()
        assert client._process.poll() is not None


def test_mcp_stdio_restricted_role_cli_to_db_full_tool_surface(
    isolated_db, tmp_path, monkeypatch, capsys
):
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    monkeypatch.setenv("PG_DSN", isolated_db.admin_dsn)
    monkeypatch.delenv("MCP_PG_DSN", raising=False)

    rc = scheduler.main(["sw-meta"])
    emitted = [
        json.loads(line)
        for line in capsys.readouterr().out.splitlines()
        if line.strip()
    ]
    assert rc == 0, emitted
    assert any(
        payload.get("job") == "sw-meta" and payload.get("status") == "ok"
        for payload in emitted
    )

    lock_dir = tmp_path / "baostock-lock"
    env = {
        "MCP_PG_DSN": isolated_db.role_dsn,
        "MX_QUOTA_FILE": str(tmp_path / "mx-quota.json"),
        "QSTOCK_BAOSTOCK_LOCK_DIR": str(lock_dir),
    }
    called: list[str] = []
    with _spawn_mcp(env) as client:
        client.handshake()
        tools = client._request("tools/list", {})["tools"]
        tool_names = [tool["name"] for tool in tools]
        assert len(tool_names) == 21
        assert set(tool_names) == EXPECTED_MCP_TOOLS

        def call(tool: str, params: dict) -> dict:
            called.append(tool)
            return client.call_tool(tool, params)

        daily = call("query_daily_qfq", {"stock_code": "600519", "days": 1})
        assert daily["status"] == "ok" and daily["count"] == 0
        amount_rank = call("query_amount_rank", {"trade_date": "20261218"})
        assert amount_rank["status"] == "ok" and amount_rank["count"] == 0
        financials = call("query_financials", {"stock_code": "600519"})
        assert financials["status"] == "ok"
        assert financials["statements"]["income"]["annual"]["count"] == 0
        weekly = call("query_weekly_qfq", {"aggregate": "breadth"})
        assert weekly["status"] == "ok" and weekly["count"] == 0
        weekly_rows = call("query_weekly_qfq", {"stock_code": "600519"})
        assert weekly_rows["status"] == "ok" and weekly_rows["count"] == 0
        overseas = call("query_overseas_daily", {})
        assert overseas["status"] == "ok" and overseas["count"] == 0
        assert overseas["latest_trade_date"] is None
        assert overseas["is_latest_expected"] is None
        consensus = call("query_consensus_forecast", {})
        assert consensus["status"] == "ok" and consensus["count"] == 0
        assert consensus["as_of_date"] is None
        fund_flow = call("query_stock_fund_flow", {})
        assert fund_flow["status"] == "ok" and fund_flow["count"] == 0
        assert fund_flow["trade_date"] is None
        sw_board = call("query_sw_board_daily", {"level": 1})
        assert sw_board["status"] == "ok" and sw_board["count"] == 0
        index_daily = call("query_index_daily", {"index_code": "000001", "limit": 10})
        assert index_daily["status"] == "ok" and index_daily["count"] == 0
        index_minute60 = call(
            "query_index_minute60",
            {"index_code": "000001", "trade_date": "20261218"},
        )
        assert index_minute60["status"] == "ok" and index_minute60["count"] == 0
        minute60_rows = call(
            "query_minute60_qfq",
            {"stock_code": "600519", "trade_date": "20261218"},
        )
        assert minute60_rows["status"] == "ok" and minute60_rows["count"] == 0
        minute60_market = call(
            "query_minute60_qfq", {"aggregate": "market", "trade_date": "20261218"}
        )
        assert minute60_market["status"] == "ok"
        assert minute60_market["rows_returned"] is False
        snapshot = call("query_snapshot", {"limit": 1})
        assert snapshot["status"] == "ok" and snapshot["count"] == 0
        board = call("query_board_data", {"table": "market_indices"})
        assert board["status"] == "ok" and board["count"] == 0
        ledger = call(
            "query_collection_log",
            {"section": "sw_industry_meta", "status": "ok", "limit": 10},
        )
        assert ledger["status"] == "ok"
        assert ledger["count"] >= 1
        assert any(
            row["section"] == "sw_industry_meta"
            and row["status"] == "ok"
            and row["source"] == "seed_csv"
            for row in ledger["rows"]
        )
        news = call("query_news", {"limit": 5})
        assert news["status"] == "ok" and news["count"] == 0

        first = call("save_conclusion", {
            "subject_type": "market",
            "subject_code": "_market",
            "trade_date": "2026-12-16",
            "conclusion_type": "daily_review.close",
            "payload": {"marker": 1},
        })
        assert first["status"] == "ok" and first["outcome"] == "inserted"
        second = call("save_conclusion", {
            "subject_type": "market",
            "subject_code": "_market",
            "trade_date": "2026-12-16",
            "conclusion_type": "daily_review.close",
            "payload": {"marker": 2},
        })
        assert second["status"] == "ok" and second["outcome"] == "updated"
        conclusions = call("query_conclusions", {
            "subject_type": "market",
            "subject_code": "_market",
            "trade_date": "2026-12-16",
            "conclusion_type": "daily_review.close",
        })
        assert conclusions["status"] == "ok"
        assert conclusions["count"] == 1
        assert conclusions["rows"][0]["payload"] == {"marker": 2}

        mx_search = call("mx_search", {"query": "今日A股市场要闻"})
        assert mx_search["status"] == "error"
        assert mx_search["tool"] == "mx_search"
        assert "MX_APIKEY" in mx_search["error"]
        mx_query = call("mx_query", {"tool_query": "今日A股市场要闻"})
        assert mx_query["status"] == "error"
        assert mx_query["tool"] == "mx_query"
        assert "MX_APIKEY" in mx_query["error"]

        fundamentals = call("get_fundamentals", {"stock_code": "600519"})
        assert fundamentals["status"] == "error"
        assert fundamentals["error_kind"] == "baostock_locked"

        lock_status = call("baostock_lock", {"action": "status"})
        assert lock_status["status"] == "ok"
        assert lock_status["action"] == "status"
        assert lock_status["leased"] is False

    assert len(set(called)) == 21
    assert set(called) == set(tool_names)


def test_sql_artifacts_are_bounded_and_password_free():
    apply_sql = _non_comment_sql(APPLY_SQL)
    rollback_sql = _non_comment_sql(ROLLBACK_SQL)

    for statement in (apply_sql, rollback_sql):
        assert "PASSWORD" not in statement
        assert "ALTER DEFAULT PRIVILEGES" not in statement
        assert "FROM PUBLIC" not in statement
        assert not re.search(r"\bTO PUBLIC\b", statement)
    assert "DROP OWNED" not in rollback_sql
    assert "DROP ROLE" not in rollback_sql
    assert re.search(r"\bNOLOGIN\b", rollback_sql)


def test_manual_documents_contract():
    text = MANUAL.read_text(encoding="utf-8")
    required = (
        "适用场景",
        "预检",
        "psql",
        "密码",
        "MCP_PG_DSN",
        "PG_DSN",
        "#239",
        "允许",
        "拒绝",
        "隔离",
        "生产",
        "回滚",
        "重授权",
        "临时",
        "qstock_prod",
        "qstock_test_qfq",
        "默认权限",
        "PUBLIC",
        "独立连接",
        "cluster",
        "函数",
        "pg_shdepend",
        "MAINTAIN",
    )
    for phrase in required:
        assert phrase in text, f"手册缺少必要内容: {phrase}"
    assert "unset PGOPTIONS" not in text
