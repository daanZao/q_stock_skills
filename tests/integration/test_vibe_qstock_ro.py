"""#500 外部只读角色 vibe_qstock_ro：在独立 qstock_test_vibe_ro_* 库验证授权闭环。"""

import re
import types
import uuid
import warnings
from pathlib import Path

import psycopg2
from psycopg2 import errors, sql
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT, make_dsn, parse_dsn
import pytest

from qstock_cli.ddl import ensure_schema
from tests.support.fixtures import REPO_ROOT
from tests.support.pg import MAINT_DSN, TEST_DSN

APPLY_SQL = REPO_ROOT / "scripts" / "vibe_qstock_ro.sql"
ROLLBACK_SQL = REPO_ROOT / "scripts" / "vibe_qstock_ro_rollback.sql"
ROLE = "vibe_qstock_ro"
WHITELIST_TABLES = (
    "stock_daily_qfq",
    "stock_daily_raw",
    "stock_weekly_qfq",
    "stock_minute60_raw",
    "stock_minute60_qfq",
    "index_daily",
    "index_minute60",
    "market_boards",
    "sw_board_valuation",
    "stock_list",
    "sw_industry_class",
    "sw_industry_meta",
    "collection_log",
    "qfq_backfill_commit",
)
DENIED_TABLES = (
    "news_items",
    "conclusions",
    "income_statement",
    "balance_sheet",
    "cash_flow_statement",
    "stock_qfq_event",
    "zt_pool",
    "hot_pool",
    "lhb_basic",
    "abnormal_monitor",
    "stock_notice",
    "consensus_forecast",
    "stock_fund_flow",
    "auction_snapshot",
    "market_snapshot",
    "market_indices",
    "strong_stocks",
    "ipo_calendar",
    "overseas_daily",
    "auction_opportunity",
    "stock_notice_cursor",
    "stock_notice_pool",
)
OPTIONAL_TABLES = ("stock_minute60_raw", "stock_minute60_qfq", "index_minute60")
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


@pytest.fixture
def isolated_db():
    if not (_reachable(MAINT_DSN) and _reachable(TEST_DSN)):
        pytest.skip("PostgreSQL 不可达，跳过外部只读角色权限测试")

    maint = psycopg2.connect(MAINT_DSN, connect_timeout=2)
    maint.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        with maint.cursor() as cur:
            cur.execute(
                "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
            )
            row = cur.fetchone()
        if not row or not row[0]:
            pytest.skip("维护角色不是超级用户，无法创建/规范化 vibe_qstock_ro 并验证权限")

        if _role_snapshot(maint) is not None:
            pytest.skip(
                "固定 cluster 角色 vibe_qstock_ro 在测试前已存在；为不修改既有角色，跳过隔离验证"
            )
        dbname = f"qstock_test_vibe_ro_{uuid.uuid4().hex[:12]}"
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
                ensure_schema(conn)
            finally:
                conn.close()
            yield types.SimpleNamespace(
                admin_dsn=admin_dsn,
                role_dsn=role_dsn,
                dbname=dbname,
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
                            cur.execute(
                                "SELECT oid FROM pg_roles WHERE rolname = %s",
                                (ROLE,),
                            )
                            role_oid = cur.fetchone()[0]
                            cur.execute(
                                "SELECT r.rolname FROM pg_auth_members m"
                                " JOIN pg_roles r ON r.oid = m.roleid"
                                " WHERE m.member = %s",
                                (role_oid,),
                            )
                            for (role_name,) in cur.fetchall():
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


def _run_script(env, script: Path, *, expected: str | None = None) -> None:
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
                "隔离库本地认证要求口令，无法以 vibe_qstock_ro 建立真实角色连接: "
                f"{exc}"
            )
        raise
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    return conn


def _assert_whitelist_matrix(admin_dsn: str) -> None:
    conn = psycopg2.connect(admin_dsn, connect_timeout=3)
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        attrs = _role_snapshot(conn)
        assert attrs == {
            "rolcanlogin": True,
            "rolsuper": False,
            "rolcreatedb": False,
            "rolcreaterole": False,
            "rolreplication": False,
            "rolbypassrls": False,
            "rolinherit": False,
        }
        with conn.cursor() as cur:
            cur.execute(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
            )
            existing = {row[0] for row in cur.fetchall()}
            assert set(WHITELIST_TABLES) <= existing
            assert set(DENIED_TABLES) <= existing

            cur.execute("SELECT current_setting('server_version_num')::int")
            table_privs = [
                "SELECT",
                "INSERT",
                "UPDATE",
                "DELETE",
                "TRUNCATE",
                "REFERENCES",
                "TRIGGER",
            ]
            if cur.fetchone()[0] >= 170000:
                table_privs.append("MAINTAIN")

            for table in WHITELIST_TABLES + DENIED_TABLES:
                for privilege in table_privs:
                    cur.execute(
                        "SELECT has_table_privilege(%s, %s, %s)",
                        (ROLE, f"public.{table}", privilege),
                    )
                    allowed = bool(cur.fetchone()[0])
                    expected = table in WHITELIST_TABLES and privilege == "SELECT"
                    assert allowed is expected, (
                        f"public.{table} {privilege} 应={expected}，实际={allowed}"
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
                        f"public.{sequence} 不应有 {privilege}"
                    )

            cur.execute(
                "SELECT has_schema_privilege(%s, 'public', 'USAGE'),"
                " has_schema_privilege(%s, 'public', 'CREATE'),"
                " has_database_privilege(%s, current_database(), 'CONNECT'),"
                " has_database_privilege(%s, current_database(), 'CREATE')",
                (ROLE, ROLE, ROLE, ROLE),
            )
            assert cur.fetchone() == (True, False, True, False)

            cur.execute(
                "SELECT has_column_privilege(%s, 'public.stock_daily_qfq',"
                " 'close', 'SELECT'),"
                " has_column_privilege(%s, 'public.stock_daily_qfq',"
                " 'close', 'UPDATE')",
                (ROLE, ROLE),
            )
            assert cur.fetchone() == (True, False)

            cur.execute(
                "SELECT count(*) FROM pg_default_acl a"
                " CROSS JOIN LATERAL aclexplode(a.defaclacl) e"
                " WHERE e.grantee = (SELECT oid FROM pg_roles WHERE rolname = %s)",
                (ROLE,),
            )
            assert cur.fetchone()[0] == 0
    finally:
        conn.close()


def test_ensure_schema_does_not_create_role(isolated_db) -> None:
    maint = psycopg2.connect(MAINT_DSN, connect_timeout=2)
    try:
        assert _role_snapshot(maint) is None
    finally:
        maint.close()


def test_scripts_have_no_plaintext_password_and_live_outside_sql_dir() -> None:
    sql_dir = REPO_ROOT / "src" / "qstock_cli" / "sql"
    for script in (APPLY_SQL, ROLLBACK_SQL):
        assert script.parent == REPO_ROOT / "scripts"
        assert sql_dir not in script.parents
        assert re.search(r"PASSWORD\s+'", script.read_text(encoding="utf-8"), re.I) is None


def test_apply_twice_and_role_acl_matrix(isolated_db) -> None:
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _assert_whitelist_matrix(isolated_db.admin_dsn)

    role = _connect_role(isolated_db)
    try:
        with role.cursor() as cur:
            for table in WHITELIST_TABLES:
                cur.execute(f"SELECT count(*) FROM public.{table}")
                assert cur.fetchone()[0] >= 0

            with pytest.raises(errors.InsufficientPrivilege) as exc:
                cur.execute("SELECT count(*) FROM public.news_items")
            assert exc.value.pgcode == "42501"

            cur.execute("CREATE TEMP TABLE vibe_temp_probe (id int)")
            cur.execute("DROP TABLE vibe_temp_probe")

            cur.execute("SET default_transaction_read_only = off")
            for statement in (
                "INSERT INTO public.stock_daily_qfq (stock_code) VALUES ('600519')",
                "UPDATE public.stock_daily_qfq SET stock_code = stock_code",
                "DELETE FROM public.stock_daily_qfq",
                "TRUNCATE public.stock_daily_qfq",
                "CREATE TABLE public.vibe_probe (id int)",
                "DROP TABLE public.stock_daily_qfq",
            ):
                with pytest.raises(errors.InsufficientPrivilege) as exc:
                    cur.execute(statement)
                assert exc.value.pgcode == "42501", statement
    finally:
        role.close()


def test_apply_skips_missing_optional_tables(isolated_db) -> None:
    _admin_execute(
        isolated_db.admin_dsn,
        "DROP TABLE public.stock_minute60_raw, public.stock_minute60_qfq,"
        " public.index_minute60",
    )
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)

    role = _connect_role(isolated_db)
    try:
        with role.cursor() as cur:
            cur.execute("SELECT count(*) FROM public.stock_daily_qfq")
            assert cur.fetchone()[0] >= 0
            cur.execute("SELECT count(*) FROM public.sw_board_valuation")
            assert cur.fetchone()[0] >= 0
    finally:
        role.close()


def test_reapply_revokes_extra_grants_and_rollback(isolated_db) -> None:
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)

    conn = psycopg2.connect(isolated_db.admin_dsn, connect_timeout=3)
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "GRANT INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER"
                " ON TABLE public.stock_daily_qfq TO vibe_qstock_ro"
            )
            cur.execute(
                "GRANT ALL PRIVILEGES ON TABLE public.news_items TO vibe_qstock_ro"
            )
            cur.execute("GRANT CREATE ON SCHEMA public TO vibe_qstock_ro")
            cur.execute(
                "GRANT SELECT (subject_code) ON public.news_items TO vibe_qstock_ro"
            )
            cur.execute("ALTER ROLE vibe_qstock_ro CREATEDB INHERIT")
            cur.execute("CREATE TABLE public.unlisted_probe (id int)")
            cur.execute(
                "GRANT ALL PRIVILEGES ON TABLE public.unlisted_probe TO vibe_qstock_ro"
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
                "SELECT has_column_privilege(%s, 'public.news_items',"
                " 'subject_code', 'SELECT')",
                (ROLE,),
            )
            assert cur.fetchone()[0] is False
            cur.execute(
                "SELECT has_table_privilege(%s, 'public.unlisted_probe', 'SELECT')",
                (ROLE,),
            )
            assert cur.fetchone()[0] is False
    finally:
        conn.close()

    _run_script(isolated_db, ROLLBACK_SQL, expected=isolated_db.dbname)
    _run_script(isolated_db, ROLLBACK_SQL, expected=isolated_db.dbname)
    maint = psycopg2.connect(MAINT_DSN, connect_timeout=2)
    try:
        attrs = _role_snapshot(maint)
        assert attrs is not None
        assert attrs["rolcanlogin"] is False
    finally:
        maint.close()

    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _assert_whitelist_matrix(isolated_db.admin_dsn)


def _assert_role_absent() -> None:
    maint = psycopg2.connect(MAINT_DSN, connect_timeout=2)
    try:
        assert _role_snapshot(maint) is None
    finally:
        maint.close()


def test_apply_rejects_role_membership(isolated_db) -> None:
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    parent = f"vibe_ro_parent_{uuid.uuid4().hex[:8]}"
    _admin_execute(isolated_db.admin_dsn, f"CREATE ROLE {parent} NOLOGIN")
    try:
        _admin_execute(
            isolated_db.admin_dsn, f"GRANT {parent} TO {ROLE}"
        )
        with pytest.raises(psycopg2.Error, match="角色成员关系"):
            _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    finally:
        _admin_execute(isolated_db.admin_dsn, f"REVOKE {parent} FROM {ROLE}")
        _admin_execute(isolated_db.admin_dsn, f"DROP ROLE IF EXISTS {parent}")


def test_apply_rejects_public_exposure_and_default_acl(isolated_db) -> None:
    _admin_execute(
        isolated_db.admin_dsn, "GRANT SELECT ON public.news_items TO PUBLIC"
    )
    with pytest.raises(psycopg2.Error, match="超出白名单"):
        _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _assert_role_absent()

    _admin_execute(
        isolated_db.admin_dsn,
        "REVOKE SELECT ON public.news_items FROM PUBLIC",
    )
    _admin_execute(
        isolated_db.admin_dsn,
        "GRANT SELECT (subject_code) ON public.news_items TO PUBLIC",
    )
    with pytest.raises(psycopg2.Error, match="列权限"):
        _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _assert_role_absent()

    _admin_execute(
        isolated_db.admin_dsn,
        "REVOKE SELECT (subject_code) ON public.news_items FROM PUBLIC",
    )
    _admin_execute(
        isolated_db.admin_dsn,
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO PUBLIC",
    )
    with pytest.raises(psycopg2.Error, match="默认权限"):
        _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _assert_role_absent()


def test_apply_rejects_public_schema_db_and_sequence_exposure(isolated_db) -> None:
    admin = isolated_db.admin_dsn
    _admin_execute(admin, "GRANT CREATE ON SCHEMA public TO PUBLIC")
    with pytest.raises(psycopg2.Error, match="public schema 具有 CREATE"):
        _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _assert_role_absent()
    _admin_execute(admin, "REVOKE CREATE ON SCHEMA public FROM PUBLIC")

    _admin_execute(
        admin, f"GRANT CREATE ON DATABASE {isolated_db.dbname} TO PUBLIC"
    )
    with pytest.raises(psycopg2.Error, match="数据库 CREATE"):
        _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _assert_role_absent()
    _admin_execute(
        admin, f"REVOKE CREATE ON DATABASE {isolated_db.dbname} FROM PUBLIC"
    )

    _admin_execute(
        admin, "GRANT USAGE ON SEQUENCE public.news_items_id_seq TO PUBLIC"
    )
    with pytest.raises(psycopg2.Error, match="序列权限"):
        _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    _assert_role_absent()
    _admin_execute(
        admin, "REVOKE USAGE ON SEQUENCE public.news_items_id_seq FROM PUBLIC"
    )


def test_apply_rejects_default_acl_for_existing_role(isolated_db) -> None:
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    admin = isolated_db.admin_dsn
    _admin_execute(
        admin,
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public"
        " GRANT SELECT ON TABLES TO vibe_qstock_ro",
    )
    try:
        with pytest.raises(psycopg2.Error, match="默认权限"):
            _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
        maint = psycopg2.connect(MAINT_DSN, connect_timeout=2)
        try:
            assert _role_snapshot(maint) is not None
        finally:
            maint.close()
    finally:
        _admin_execute(
            admin,
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public"
            " REVOKE SELECT ON TABLES FROM vibe_qstock_ro",
        )


def test_apply_rejects_role_ownership(isolated_db) -> None:
    _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    admin = isolated_db.admin_dsn
    try:
        _admin_execute(
            admin, "CREATE SCHEMA vibe_owned_probe AUTHORIZATION vibe_qstock_ro"
        )
        with pytest.raises(psycopg2.Error, match="拥有对象"):
            _run_script(isolated_db, APPLY_SQL, expected=isolated_db.dbname)
    finally:
        _admin_execute(admin, "DROP SCHEMA IF EXISTS vibe_owned_probe CASCADE")


def test_apply_requires_expected_database_guard(isolated_db) -> None:
    for script in (APPLY_SQL, ROLLBACK_SQL):
        with pytest.raises(psycopg2.Error, match="qstock.expected_database"):
            _run_script(isolated_db, script)
        with pytest.raises(psycopg2.Error, match="qstock.expected_database"):
            _run_script(isolated_db, script, expected="not_the_target_db")
