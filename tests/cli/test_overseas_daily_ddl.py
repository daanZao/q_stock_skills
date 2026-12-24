"""overseas_daily DDL / 幂等 / 约束 / 键 / 回滚测试（issue #436，Spec #431 T5）。"""

from datetime import datetime, timezone

import psycopg2

import pytest
from psycopg2 import errors

from qstock_cli.ddl import ensure_schema
from tests.support.fixtures import REPO_ROOT


DDL_PATH = REPO_ROOT / "src" / "qstock_cli" / "sql" / "034_overseas_daily.sql"


def _columns(cur) -> dict:
    cur.execute(
        """
        SELECT a.attname, format_type(a.atttypid, a.atttypmod),
               a.attnotnull, pg_get_expr(d.adbin, d.adrelid)
        FROM pg_attribute a
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE a.attrelid = 'public.overseas_daily'::regclass
          AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attnum
        """
    )
    return {
        name: {"type": data_type, "not_null": not_null, "default": default}
        for name, data_type, not_null, default in cur.fetchall()
    }


def _constraints(cur) -> dict:
    cur.execute(
        "SELECT conname, pg_get_constraintdef(oid, true) FROM pg_constraint "
        "WHERE conrelid = 'public.overseas_daily'::regclass"
    )
    return dict(cur.fetchall())


def _indexes(cur) -> dict:
    cur.execute(
        "SELECT indexname, indexdef FROM pg_indexes "
        "WHERE schemaname = 'public' AND tablename = 'overseas_daily'"
    )
    return dict(cur.fetchall())


def test_ddl_is_idempotent_and_has_expected_columns_keys_and_index(pg_test):
    conn = psycopg2.connect(pg_test)
    try:
        ensure_schema(conn)
        ensure_schema(conn)  # 幂等重跑
        with conn.cursor() as cur:
            cols = _columns(cur)
            constraints = _constraints(cur)
            indexes = _indexes(cur)
    finally:
        conn.close()

    assert list(cols) == [
        "instrument_code", "asset_type", "trade_date",
        "open", "high", "low", "close", "pre_close", "change_percent",
        "volume", "amount", "quote_time", "source", "fetch_method", "fetched_at",
    ]
    assert cols["instrument_code"] == {"type": "text", "not_null": True, "default": None}
    assert cols["asset_type"] == {"type": "text", "not_null": True, "default": None}
    assert cols["trade_date"] == {"type": "text", "not_null": True, "default": None}
    for name in ("open", "high", "low", "close", "pre_close"):
        assert cols[name]["type"] == "numeric(18,6)"
    assert cols["change_percent"]["type"] == "numeric(12,4)"
    assert cols["volume"]["type"] == "bigint"
    assert cols["amount"]["type"] == "numeric(24,4)"
    assert cols["quote_time"]["type"] == "timestamp with time zone"
    assert cols["source"] == {
        "type": "text", "not_null": True, "default": "'sina'::text"
    }
    assert cols["fetch_method"]["type"] == "text"
    assert cols["fetched_at"]["not_null"] is True
    assert "CURRENT_TIMESTAMP" in cols["fetched_at"]["default"]

    pk = [defn for defn in constraints.values() if "PRIMARY KEY" in defn]
    assert pk == ["PRIMARY KEY (instrument_code, trade_date)"]
    assert any("asset_type" in defn and "index" in defn and "etf" in defn and "stock" in defn
               for defn in constraints.values())
    assert any("fetch_method" in defn and "daily_k" in defn and "quote" in defn
               for defn in constraints.values())
    assert any("fetch_method" in defn and "pre_close IS NULL" in defn
               and "change_percent IS NULL" in defn and "quote_time IS NULL" in defn
               for defn in constraints.values())
    assert any(
        "btree (trade_date)" in defn for defn in indexes.values()
    ), indexes


def test_asset_type_and_fetch_method_checks(pg_test):
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            for sql in (
                "INSERT INTO overseas_daily (instrument_code, asset_type, trade_date,"
                " source, fetch_method) VALUES ('NVDA', 'bond', '20261223', 'sina', 'daily_k')",
            ):
                with pytest.raises(errors.CheckViolation):
                    cur.execute(sql)
                conn.rollback()
            with pytest.raises(errors.CheckViolation):
                cur.execute(
                    "INSERT INTO overseas_daily (instrument_code, asset_type, trade_date,"
                    " source, fetch_method) VALUES ('NVDA', 'stock', '20261223', 'sina', 'other')"
                )
            conn.rollback()
    finally:
        conn.close()


def test_daily_k_rows_must_have_null_official_quote_fields(pg_test):
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            for col, value in (
                ("pre_close", "138.42"),
                ("change_percent", "1.73"),
                ("quote_time", "'2026-12-23T21:00:00+00:00'"),
            ):
                with pytest.raises(errors.CheckViolation):
                    cur.execute(
                        "INSERT INTO overseas_daily (instrument_code, asset_type, trade_date,"
                        f" source, fetch_method, {col}) VALUES"
                        f" ('NVDA', 'stock', '20261223', 'sina', 'daily_k', {value})"
                    )
                conn.rollback()
            # daily_k 三列全 NULL 合法
            cur.execute(
                "INSERT INTO overseas_daily (instrument_code, asset_type, trade_date,"
                " source, fetch_method) VALUES ('NVDA', 'stock', '20261223', 'sina', 'daily_k')"
            )
            conn.rollback()
    finally:
        conn.close()


def test_quote_rows_allow_official_fields_and_primary_key_enforced(pg_test):
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO overseas_daily (instrument_code, asset_type, trade_date,"
                " open, high, low, close, pre_close, change_percent, volume, amount,"
                " quote_time, source, fetch_method) VALUES"
                " ('NVDA', 'stock', '20261223', 141, 143, 139.5, 140.81, 138.42, 1.73,"
                " 38545526, NULL, %s, 'sina', 'quote')",
                (datetime(2026, 12, 23, 21, 0, tzinfo=timezone.utc),),
            )
            with pytest.raises(errors.UniqueViolation):
                cur.execute(
                    "INSERT INTO overseas_daily (instrument_code, asset_type, trade_date,"
                    " source, fetch_method) VALUES"
                    " ('NVDA', 'stock', '20261223', 'sina', 'daily_k')"
                )
            conn.rollback()
    finally:
        conn.close()


def test_rollback_drop_is_documented_and_reversible(pg_test):
    text = DDL_PATH.read_text(encoding="utf-8")
    assert "DROP TABLE IF EXISTS overseas_daily;" in text
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS overseas_daily")
            cur.execute("SELECT to_regclass('public.overseas_daily')")
            assert cur.fetchone()[0] is None
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.overseas_daily')")
            assert cur.fetchone()[0] == "overseas_daily"
    finally:
        conn.close()
