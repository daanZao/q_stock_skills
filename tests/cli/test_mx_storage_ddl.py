"""妙想两表 DDL 接缝测试（issue #442 / ADR 0037）。

覆盖 `consensus_forecast` / `stock_fund_flow` 建表、幂等、主键/不可空约束、
数值精度列与索引；`ensure_schema` 空库/重复执行；回滚仅删除两表。
"""

import psycopg2
import pytest
from psycopg2 import errors

from qstock_cli.ddl import ensure_schema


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


def test_fresh_schema_creates_mx_tables_with_columns_keys_and_indexes(pg_test) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        ensure_schema(conn)
        assert {"consensus_forecast", "stock_fund_flow"} <= _table_names(conn)

        cols, constraints, indexes = _table_info(conn, "consensus_forecast")
        assert set(cols) == {
            "stock_code",
            "as_of_date",
            "target_fiscal_year",
            "net_profit_forecast_wan",
            "yoy_pct",
            "fetched_at",
            "query_version",
        }
        assert cols["stock_code"]["type"] == "text"
        assert cols["as_of_date"]["type"] == "text"
        assert cols["target_fiscal_year"]["type"] == "integer"
        assert cols["net_profit_forecast_wan"]["type"] == "numeric(20,4)"
        assert cols["yoy_pct"]["type"] == "numeric(12,4)"
        assert cols["fetched_at"]["type"] == "timestamp with time zone"
        assert cols["query_version"]["type"] == "text"
        for required in (
            "stock_code", "as_of_date", "target_fiscal_year",
            "fetched_at", "query_version",
        ):
            assert cols[required]["not_null"] is True
        assert cols["fetched_at"]["default"] == "CURRENT_TIMESTAMP"
        assert constraints["consensus_forecast_pkey"] == (
            "PRIMARY KEY (stock_code, as_of_date, target_fiscal_year)"
        )
        assert any(
            "(as_of_date, stock_code)" in definition
            for definition in indexes.values()
        )

        cols, constraints, indexes = _table_info(conn, "stock_fund_flow")
        assert set(cols) == {
            "trade_date",
            "stock_code",
            "main_net_inflow_wan",
            "super_large_net_inflow_wan",
            "as_of_ts",
            "reason",
            "fetched_at",
        }
        assert cols["trade_date"]["type"] == "text"
        assert cols["stock_code"]["type"] == "text"
        assert cols["main_net_inflow_wan"]["type"] == "numeric(20,4)"
        assert cols["super_large_net_inflow_wan"]["type"] == "numeric(20,4)"
        assert cols["as_of_ts"]["type"] == "timestamp with time zone"
        assert cols["reason"]["type"] == "text"
        assert cols["fetched_at"]["type"] == "timestamp with time zone"
        for required in ("trade_date", "stock_code", "as_of_ts", "reason", "fetched_at"):
            assert cols[required]["not_null"] is True
        assert cols["fetched_at"]["default"] == "CURRENT_TIMESTAMP"
        assert constraints["stock_fund_flow_pkey"] == (
            "PRIMARY KEY (trade_date, stock_code)"
        )
        assert any(
            "(trade_date, reason)" in definition
            for definition in indexes.values()
        )
    finally:
        conn.close()


def test_schema_migrations_are_idempotent_and_pk_rejects_duplicates(pg_test) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        ensure_schema(conn)
        ensure_schema(conn)  # 重复执行不报错、不重复建对象

        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO consensus_forecast"
                " (stock_code, as_of_date, target_fiscal_year,"
                "  net_profit_forecast_wan, yoy_pct, query_version)"
                " VALUES ('300308', '20261224', 2026, 3394284.9167,"
                "         103.3844, 'mx-consensus-v1')"
            )
            cur.execute(
                "INSERT INTO stock_fund_flow"
                " (trade_date, stock_code, main_net_inflow_wan,"
                "  super_large_net_inflow_wan, as_of_ts, reason)"
                " VALUES ('20261224', '300308', 50008.7680,"
                "         50416.4848, '2026-12-24 15:30:00+08', 'new_in')"
            )
        conn.commit()

        with conn.cursor() as cur:
            with pytest.raises(errors.UniqueViolation):
                cur.execute(
                    "INSERT INTO consensus_forecast"
                    " (stock_code, as_of_date, target_fiscal_year, query_version)"
                    " VALUES ('300308', '20261224', 2026, 'mx-consensus-v1')"
                )
        conn.rollback()
        with conn.cursor() as cur:
            with pytest.raises(errors.UniqueViolation):
                cur.execute(
                    "INSERT INTO stock_fund_flow"
                    " (trade_date, stock_code, as_of_ts, reason)"
                    " VALUES ('20261224', '300308',"
                    " '2026-12-24 15:30:00+08', 'new_in')"
                )
        conn.rollback()
    finally:
        conn.close()


def test_rollback_drops_only_mx_tables(pg_test) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS stock_fund_flow")
            cur.execute("DROP TABLE IF EXISTS consensus_forecast")
        conn.commit()
        names = _table_names(conn)
        assert "consensus_forecast" not in names
        assert "stock_fund_flow" not in names
        assert "collection_log" in names
    finally:
        conn.close()
