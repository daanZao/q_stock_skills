import argparse
import json
import os
from pathlib import Path
import subprocess
import uuid

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT, make_dsn

from qstock_mcp.ddl import ensure_schema

from qstock_core.read_model.catalog import list_tables
from qstock_core.runtime.pg_tools import pg_tool


HEADER = """-- qstock active schema for empty PostgreSQL databases.
-- Baseline: 0.1.0rc1
-- Generated from qstock_mcp.sql migrations; regenerate with scripts/qstock_schema.py.
-- Run once against an empty database. Data, roles, grants, and upgrades are excluded.
"""


def normalize_schema_dump(dump: str) -> str:
    kept = []
    for line in dump.splitlines():
        if not line.strip() or line.startswith("--") or line.startswith("\\"):
            continue
        if line.startswith("SET ") or line.startswith("SELECT pg_catalog.set_config("):
            continue
        if line.startswith("COMMENT ON SCHEMA public") or line == "CREATE SCHEMA public;":
            continue
        kept.append(line)
    body = "\n".join(kept)
    return f"{HEADER}\nBEGIN;\nSET LOCAL search_path = public;\n\n{body}\n\nCOMMIT;\n"


def generate_schema(maint_dsn: str, output: Path) -> int:
    name = f"qstock_test_schema_{os.getpid()}_{uuid.uuid4().hex[:8]}"
    maintenance = psycopg2.connect(maint_dsn)
    maintenance.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    params = dict(maintenance.info.dsn_parameters)
    params["dbname"] = name
    target_dsn = make_dsn(**params)
    public_dsn = make_dsn(**{key: value for key, value in params.items() if key != "password"})
    pg_env = os.environ.copy()
    if params.get("password"):
        pg_env["PGPASSWORD"] = params["password"]
    try:
        with maintenance.cursor() as cur:
            cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        target = psycopg2.connect(target_dsn)
        try:
            ensure_schema(target)
            tables = len(list_tables(target))
        finally:
            target.close()
        dump = subprocess.run(
            [
                pg_tool("pg_dump"),
                "--schema-only",
                "--no-owner",
                "--no-privileges",
                "--no-tablespaces",
                "--schema=public",
                "--dbname",
                public_dsn,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
            env=pg_env,
        ).stdout
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(normalize_schema_dump(dump), encoding="utf-8")
    finally:
        try:
            with maintenance.cursor() as cur:
                cur.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
                    (name,),
                )
                cur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
        finally:
            maintenance.close()
    print(json.dumps({"status": "ok", "output": str(output), "tables": tables, "upstream_requests": 0}))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate the empty-database qstock schema SQL snapshot")
    parser.add_argument(
        "--maint-dsn",
        default=os.environ.get("QSTOCK_TEST_MAINT_DSN", "postgresql://localhost/postgres"),
    )
    parser.add_argument("--output", type=Path, default=Path("scripts/qstock_schema.sql"))
    args = parser.parse_args()
    return generate_schema(args.maint_dsn, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
