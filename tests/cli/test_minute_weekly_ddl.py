"""#362 60 分钟/周线三张表与提交台账 frequency 维度的 DDL 接缝测试。"""

import psycopg2
import pytest
from psycopg2 import errors

from qstock_cli.ddl import ensure_schema
from tests.support.fixtures import REPO_ROOT
from tests.support.pg import reset_test_schema


SQL_DIR = REPO_ROOT / "src" / "qstock_cli" / "sql"


def _table_info(conn, table: str):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
                   pg_get_expr(d.adbin, d.adrelid)
            FROM pg_attribute a
            LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped
            ORDER BY a.attnum
            """,
            (f"public.{table}",),
        )
        columns = {
            name: {"type": data_type, "not_null": not_null, "default": default}
            for name, data_type, not_null, default in cur.fetchall()
        }
        cur.execute(
            "SELECT conname, pg_get_constraintdef(oid, true) FROM pg_constraint"
            " WHERE conrelid = %s::regclass ORDER BY conname",
            (f"public.{table}",),
        )
        constraints = {name: definition for name, definition in cur.fetchall()}
        cur.execute(
            "SELECT indexname, indexdef FROM pg_indexes"
            " WHERE schemaname = 'public' AND tablename = %s ORDER BY indexname",
            (table,),
        )
        indexes = {name: definition for name, definition in cur.fetchall()}
    return columns, constraints, indexes


def _table_names(conn) -> set[str]:
    with conn.cursor() as cur:
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        return {row[0] for row in cur.fetchall()}


def test_fresh_schema_creates_minute_and_weekly_tables(pg_test) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        ensure_schema(conn)
        tables = _table_names(conn)
        assert {
            "stock_minute60_raw",
            "stock_minute60_qfq",
            "stock_weekly_qfq",
        } <= tables
        assert "stock_weekly_raw" not in tables

        raw_columns, raw_constraints, raw_indexes = _table_info(conn, "stock_minute60_raw")
        assert set(raw_columns) == {
            "stock_code", "trade_date", "bar_time",
            "open", "high", "low", "close", "preclose",
            "volume", "amount", "turnover_rate", "change_percent",
            "tradestatus", "is_st", "source", "updated_at",
        }
        for price in ("open", "high", "low", "close", "preclose"):
            assert raw_columns[price]["type"] == "double precision"
        assert raw_columns["volume"]["type"] == "bigint"
        assert raw_columns["amount"]["type"] == "double precision"
        assert raw_columns["source"]["not_null"] is True
        assert raw_columns["updated_at"]["not_null"] is True
        for degraded in ("preclose", "turnover_rate", "change_percent", "tradestatus", "is_st"):
            assert raw_columns[degraded]["not_null"] is False
        assert raw_constraints["stock_minute60_raw_pkey"] == (
            "PRIMARY KEY (stock_code, trade_date, bar_time)"
        )
        assert any("(trade_date)" in definition for definition in raw_indexes.values())

        minute_columns, minute_constraints, minute_indexes = _table_info(
            conn, "stock_minute60_qfq"
        )
        assert set(minute_columns) == {
            "stock_code", "trade_date", "bar_time",
            "open", "high", "low", "close", "preclose",
            "volume", "amount", "adjustflag", "turnover_rate",
            "change_percent", "tradestatus", "is_st", "source",
            "value_origin", "qfq_anchor_date", "adjustment_status",
            "created_at", "updated_at",
        }
        for price in ("open", "high", "low", "close", "preclose"):
            assert minute_columns[price]["type"] == "numeric(30,10)"
        assert minute_columns["volume"]["type"] == "bigint"
        for degraded in ("preclose", "turnover_rate", "change_percent", "tradestatus", "is_st"):
            assert minute_columns[degraded]["not_null"] is False
        assert minute_columns["adjustflag"]["not_null"] is True
        assert minute_columns["value_origin"]["not_null"] is True
        assert minute_columns["qfq_anchor_date"]["not_null"] is False
        assert minute_columns["adjustment_status"]["not_null"] is False
        assert minute_constraints["stock_minute60_qfq_pkey"] == (
            "PRIMARY KEY (stock_code, trade_date, bar_time)"
        )
        assert "'raw_identity'" in minute_constraints["stock_minute60_qfq_value_origin"]
        assert "'local_reanchor'" in minute_constraints["stock_minute60_qfq_value_origin"]
        assert "'upstream_qfq'" in minute_constraints["stock_minute60_qfq_value_origin"]
        assert "2" in minute_constraints["stock_minute60_qfq_adjustflag"]
        assert "3" in minute_constraints["stock_minute60_qfq_adjustflag"]
        status_def = minute_constraints["stock_minute60_qfq_adjustment_status"]
        assert "adjustment_status IS NULL" in status_def
        assert "'factor_unverified'" in status_def
        assert "'reanchor_pending'" in status_def
        assert any("(trade_date)" in definition for definition in minute_indexes.values())

        weekly_columns, weekly_constraints, weekly_indexes = _table_info(conn, "stock_weekly_qfq")
        assert set(weekly_columns) == {
            "stock_code", "trade_date",
            "open", "high", "low", "close", "preclose",
            "volume", "amount", "adjustflag", "turnover_rate",
            "change_percent", "tradestatus", "is_st", "source",
            "value_origin", "qfq_anchor_date", "adjustment_status",
            "created_at", "updated_at",
        }
        for price in ("open", "high", "low", "close", "preclose"):
            assert weekly_columns[price]["type"] == "numeric(30,10)"
        assert weekly_columns["volume"]["type"] == "bigint"
        assert weekly_columns["turnover_rate"]["type"] == "double precision"
        assert weekly_columns["change_percent"]["type"] == "double precision"
        for degraded in ("preclose", "tradestatus", "is_st"):
            assert weekly_columns[degraded]["not_null"] is False
        assert weekly_constraints["stock_weekly_qfq_pkey"] == (
            "PRIMARY KEY (stock_code, trade_date)"
        )
        assert "'local_derived'" in weekly_constraints["stock_weekly_qfq_value_origin"]
        assert "'upstream_weekly'" in weekly_constraints["stock_weekly_qfq_value_origin"]
        assert "2" in weekly_constraints["stock_weekly_qfq_adjustflag"]
        assert "3" in weekly_constraints["stock_weekly_qfq_adjustflag"]
        weekly_status = weekly_constraints["stock_weekly_qfq_adjustment_status"]
        assert "adjustment_status IS NULL" in weekly_status
        assert "'factor_unverified'" in weekly_status
        assert "'reanchor_pending'" in weekly_status
        assert any("(trade_date)" in definition for definition in weekly_indexes.values())

        commit_columns, commit_constraints, _ = _table_info(conn, "qfq_backfill_commit")
        assert commit_columns["frequency"]["type"] == "text"
        assert commit_columns["frequency"]["not_null"] is True
        assert commit_columns["frequency"]["default"] == "'d'::text"
        assert commit_constraints["qfq_backfill_commit_pkey"] == (
            "PRIMARY KEY (run_id, stock_code, frequency)"
        )
        frequency_check = commit_constraints["qfq_backfill_commit_frequency"]
        for value in ("'d'", "'w'", "'60'"):
            assert value in frequency_check
    finally:
        conn.close()


def test_new_table_constraints_and_keys_are_enforced(pg_test) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO stock_minute60_raw"
                " (stock_code, trade_date, bar_time, source)"
                " VALUES ('600519', '20260105', '20260105103000000', 'baostock')"
            )
            cur.execute(
                "INSERT INTO stock_minute60_raw"
                " (stock_code, trade_date, bar_time, source)"
                " VALUES ('600519', '20260105', '20260105113000000', 'baostock')"
            )
            with pytest.raises(errors.UniqueViolation):
                cur.execute(
                    "INSERT INTO stock_minute60_raw"
                    " (stock_code, trade_date, bar_time, source)"
                    " VALUES ('600519', '20260105', '20260105103000000', 'baostock')"
                )
            conn.rollback()

            cur.execute(
                "INSERT INTO stock_minute60_qfq"
                " (stock_code, trade_date, bar_time, source, value_origin)"
                " VALUES ('600519', '20260105', '20260105103000000', 'baostock',"
                " 'upstream_qfq')"
            )
            with pytest.raises(errors.CheckViolation):
                cur.execute(
                    "INSERT INTO stock_minute60_qfq"
                    " (stock_code, trade_date, bar_time, source, value_origin)"
                    " VALUES ('600519', '20260105', '20260105113000000', 'baostock',"
                    " 'not_a_origin')"
                )
            conn.rollback()
            cur.execute(
                "INSERT INTO stock_minute60_qfq"
                " (stock_code, trade_date, bar_time, source, value_origin,"
                "  adjustment_status)"
                " VALUES ('600519', '20260105', '20260105103000000', 'baostock',"
                "  'local_reanchor', 'reanchor_pending')"
            )
            with pytest.raises(errors.CheckViolation):
                cur.execute(
                    "INSERT INTO stock_minute60_qfq"
                    " (stock_code, trade_date, bar_time, source, value_origin,"
                    "  adjustment_status)"
                    " VALUES ('600519', '20260105', '20260105113000000', 'baostock',"
                    "  'raw_identity', 'unknown')"
                )
            conn.rollback()

            cur.execute(
                "INSERT INTO stock_weekly_qfq"
                " (stock_code, trade_date, source, value_origin)"
                " VALUES ('600519', '20260109', 'baostock', 'local_derived')"
            )
            with pytest.raises(errors.UniqueViolation):
                cur.execute(
                    "INSERT INTO stock_weekly_qfq"
                    " (stock_code, trade_date, source, value_origin)"
                    " VALUES ('600519', '20260109', 'baostock', 'upstream_weekly')"
                )
            conn.rollback()
            with pytest.raises(errors.CheckViolation):
                cur.execute(
                    "INSERT INTO stock_weekly_qfq"
                    " (stock_code, trade_date, source, value_origin)"
                    " VALUES ('600519', '20260109', 'baostock', 'local_reanchor')"
                )
            conn.rollback()

            cur.execute(
                "INSERT INTO qfq_backfill_commit"
                " (run_id, stock_code, target_hash, rows, first_date, last_date)"
                " VALUES ('run-1', '600519', 'hash-d', 1, '20260105', '20260105')"
            )
            cur.execute(
                "SELECT frequency FROM qfq_backfill_commit WHERE run_id='run-1'"
            )
            assert cur.fetchone()[0] == "d"
            cur.execute(
                "INSERT INTO qfq_backfill_commit"
                " (run_id, stock_code, frequency, target_hash, rows, first_date, last_date)"
                " VALUES ('run-1', '600519', 'w', 'hash-w', 1, '20260105', '20260109')"
            )
            cur.execute(
                "INSERT INTO qfq_backfill_commit"
                " (run_id, stock_code, frequency, target_hash, rows, first_date, last_date)"
                " VALUES ('run-1', '600519', '60', 'hash-60', 4, '20260105', '20260105')"
            )
            with pytest.raises(errors.UniqueViolation):
                cur.execute(
                    "INSERT INTO qfq_backfill_commit"
                    " (run_id, stock_code, frequency, target_hash, rows, first_date, last_date)"
                    " VALUES ('run-1', '600519', 'd', 'other', 1, '20260105', '20260105')"
                )
            conn.rollback()
            with pytest.raises(errors.CheckViolation):
                cur.execute(
                    "INSERT INTO qfq_backfill_commit"
                    " (run_id, stock_code, frequency, target_hash, rows, first_date, last_date)"
                    " VALUES ('run-1', '600519', 'm', 'hash-m', 1, '20260105', '20260105')"
                )
            conn.rollback()
    finally:
        conn.close()


def test_ensure_schema_is_idempotent_for_new_tables(pg_test) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO stock_minute60_raw"
                " (stock_code, trade_date, bar_time, source)"
                " VALUES ('600519', '20260105', '20260105103000000', 'baostock')"
            )
            cur.execute(
                "INSERT INTO qfq_backfill_commit"
                " (run_id, stock_code, target_hash, rows, first_date, last_date)"
                " VALUES ('run-repeat', '600519', 'hash', 1, '20260105', '20260105')"
            )
        conn.commit()
        applied = ensure_schema(conn)
        assert any(name.startswith("033_") for name in applied)
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM stock_minute60_raw")
            assert cur.fetchone()[0] == 1
            cur.execute("SELECT frequency FROM qfq_backfill_commit WHERE run_id='run-repeat'")
            assert cur.fetchone()[0] == "d"
        raw_columns, raw_constraints, _ = _table_info(conn, "stock_minute60_raw")
        assert raw_constraints["stock_minute60_raw_pkey"] == (
            "PRIMARY KEY (stock_code, trade_date, bar_time)"
        )
        assert raw_columns["bar_time"]["not_null"] is True
        _, commit_constraints, _ = _table_info(conn, "qfq_backfill_commit")
        assert commit_constraints["qfq_backfill_commit_pkey"] == (
            "PRIMARY KEY (run_id, stock_code, frequency)"
        )
    finally:
        conn.close()


def test_legacy_commit_table_with_rows_upgrades_preserving_frequency_default(
    pg_test,
) -> None:
    reset_test_schema(pg_test)
    conn = psycopg2.connect(pg_test)
    try:
        legacy_sql = (SQL_DIR / "022_qfq_backfill_commit.sql").read_text(encoding="utf-8")
        with conn.cursor() as cur:
            cur.execute(legacy_sql)
            cur.execute(
                "INSERT INTO qfq_backfill_commit"
                " (run_id, stock_code, target_hash, pre_hash, window_start, window_end,"
                "  rows, first_date, last_date, anchor_date)"
                " VALUES ('legacy-run', '600519', 'hash-a', 'pre-a', '20120101', '20240131',"
                "  2, '20240102', '20240103', '20240103')"
            )
            cur.execute(
                "INSERT INTO qfq_backfill_commit"
                " (run_id, stock_code, target_hash, rows, first_date, last_date)"
                " VALUES ('legacy-run', '000001', 'hash-b', 1, '20240102', '20240102')"
            )
        conn.commit()
        _, before_constraints, _ = _table_info(conn, "qfq_backfill_commit")
        assert before_constraints["qfq_backfill_commit_pkey"] == (
            "PRIMARY KEY (run_id, stock_code)"
        )

        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT run_id, stock_code, frequency, target_hash, pre_hash,"
                " window_start, window_end, rows, first_date, last_date, anchor_date"
                " FROM qfq_backfill_commit ORDER BY stock_code"
            )
            rows = cur.fetchall()
            assert rows == [
                (
                    "legacy-run", "000001", "d", "hash-b", None, None, None,
                    1, "20240102", "20240102", None,
                ),
                (
                    "legacy-run", "600519", "d", "hash-a", "pre-a",
                    "20120101", "20240131", 2, "20240102", "20240103", "20240103",
                ),
            ]
        _, constraints, _ = _table_info(conn, "qfq_backfill_commit")
        assert constraints["qfq_backfill_commit_pkey"] == (
            "PRIMARY KEY (run_id, stock_code, frequency)"
        )

        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO qfq_backfill_commit"
                " (run_id, stock_code, frequency, target_hash, rows, first_date, last_date)"
                " VALUES ('legacy-run', '600519', '60', 'hash-60', 4, '20260105', '20260105')"
            )
        conn.commit()
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT frequency FROM qfq_backfill_commit"
                " WHERE run_id='legacy-run' AND stock_code='600519' ORDER BY frequency"
            )
            assert [row[0] for row in cur.fetchall()] == ["60", "d"]
        _, constraints, _ = _table_info(conn, "qfq_backfill_commit")
        assert sum(1 for name in constraints if name.endswith("_pkey")) == 1
        assert constraints["qfq_backfill_commit_pkey"] == (
            "PRIMARY KEY (run_id, stock_code, frequency)"
        )
        with conn.cursor() as cur:
            with pytest.raises(errors.UniqueViolation):
                cur.execute(
                    "INSERT INTO qfq_backfill_commit"
                    " (run_id, stock_code, frequency, target_hash, rows,"
                    "  first_date, last_date)"
                    " VALUES ('legacy-run', '600519', 'd', 'hash-dup', 1,"
                    "  '20240102', '20240102')"
                )
        conn.rollback()
    finally:
        conn.close()
    reset_test_schema(pg_test)
    conn = psycopg2.connect(pg_test)
    try:
        ensure_schema(conn)
    finally:
        conn.close()
