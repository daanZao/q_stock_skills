import json
import os
import re

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT, make_dsn

from qstock_cli.ddl import ensure_schema

from qstock_core.read_model.catalog import list_tables
from tests.support.pg import MAINT_DSN
from tests.support.fixtures import REPO_ROOT


SCHEMA_SCRIPT = REPO_ROOT / "scripts" / "qstock_schema.sql"


def test_schema_script_is_pure_active_schema_sql() -> None:
    text = SCHEMA_SCRIPT.read_text(encoding="utf-8")

    assert "Baseline: 0.1.0rc1" in text
    for forbidden in (
        "\\restrict",
        "\\unrestrict",
        "OWNER TO",
        "transaction_timeout",
        "Dumped from",
        "Dumped by",
        "stock_daily_hfq",
        "stock_adjust_factor",
        "stock_adjustment_switch_state",
        "stock_factor_state",
    ):
        assert forbidden not in text
    assert not re.search(r"^\s*(?:COPY|INSERT|UPDATE|DELETE|GRANT|REVOKE)\s", text, re.MULTILINE)


def _table_schema(conn, table: str) -> dict:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT a.attname, format_type(a.atttypid, a.atttypmod),
                   a.attnotnull, pg_get_expr(d.adbin, d.adrelid), a.attidentity
            FROM pg_attribute a
            LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped
            ORDER BY a.attnum
            """,
            (f"public.{table}",),
        )
        columns = [
            {
                "name": name,
                "type": data_type,
                "not_null": not_null,
                "default": default,
                "identity": identity,
            }
            for name, data_type, not_null, default, identity in cur.fetchall()
        ]
        cur.execute(
            "SELECT conname, pg_get_constraintdef(oid, true) FROM pg_constraint "
            "WHERE conrelid = %s::regclass ORDER BY conname",
            (f"public.{table}",),
        )
        constraints = [
            {"name": name, "definition": definition}
            for name, definition in cur.fetchall()
        ]
        cur.execute(
            "SELECT indexname, indexdef FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename = %s ORDER BY indexname",
            (table,),
        )
        indexes = [
            {"name": name, "definition": definition}
            for name, definition in cur.fetchall()
        ]
    return {"columns": columns, "constraints": constraints, "indexes": indexes}


def _sequence_owners(conn) -> list[tuple[str, str, str]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT seq.relname, tbl.relname, attr.attname
            FROM pg_class seq
            JOIN pg_namespace ns ON ns.oid = seq.relnamespace
            JOIN pg_depend dep ON dep.objid = seq.oid AND dep.deptype = 'a'
            JOIN pg_class tbl ON tbl.oid = dep.refobjid
            JOIN pg_attribute attr ON attr.attrelid = tbl.oid AND attr.attnum = dep.refobjsubid
            WHERE ns.nspname = 'public' AND seq.relkind = 'S'
            ORDER BY seq.relname, tbl.relname, attr.attname
            """
        )
        return cur.fetchall()


def test_schema_script_matches_ensure_schema_in_empty_databases(pg_test) -> None:
    anchor = json.loads((SCHEMA_SCRIPT.parents[1] / "docs/contracts/qstock-rc1-database-anchor.json").read_text())
    active_tables = set(anchor["tables"])
    maintenance = psycopg2.connect(MAINT_DSN)
    maintenance.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    params = dict(maintenance.info.dsn_parameters)
    names = [f"qstock_test_schema_{suffix}_{os.getpid()}" for suffix in ("ddl", "sql")]
    dsns = []
    try:
        with maintenance.cursor() as cur:
            for name in names:
                cur.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
                    (name,),
                )
                cur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
                cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
                dsns.append(make_dsn(**{**params, "dbname": name}))

        ddl = psycopg2.connect(dsns[0])
        try:
            snapshot = psycopg2.connect(dsns[1])
        except BaseException:
            ddl.close()
            raise
        try:
            ensure_schema(ddl)
            with snapshot.cursor() as cur:
                cur.execute(SCHEMA_SCRIPT.read_text(encoding="utf-8"))
            assert set(list_tables(ddl)) == active_tables
            assert set(list_tables(snapshot)) == active_tables
            for table in active_tables:
                expected = anchor["tables"][table]["schema"]
                assert _table_schema(ddl, table) == expected, table
                assert _table_schema(snapshot, table) == expected, table
            assert _sequence_owners(snapshot) == _sequence_owners(ddl)
        finally:
            ddl.close()
            snapshot.close()
    finally:
        try:
            with maintenance.cursor() as cur:
                for name in names:
                    cur.execute(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
                        (name,),
                    )
                    cur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
        finally:
            maintenance.close()
