"""query_consensus_forecast 接缝测试（issue #443 / Spec #431 T9，ADR 0037）。

契约：只读 `consensus_forecast`，只经 `MCP_PG_DSN`，不触发 MX/上游、不写库、
不执行 DDL、不提供写入口。
- 缺省（`as_of_date=None`）每只股票返回库内**最新 `as_of_date`** 的行；同一
  `as_of` 的各 `target_fiscal_year` 行全部返回（可按 `target_fiscal_year` 过滤）。
- 传 `as_of_date` 时按该日过滤（两条日期格式 `yyyymmdd`/`yyyy-mm-dd` 归一化）；
  可按 `stock_code`、`target_fiscal_year` 过滤。
- 行序固定 `stock_code ASC, as_of_date ASC, target_fiscal_year ASC`，`limit`
  按该序截断（缺省 200、上限 1000）。
- 行字段：`stock_code`/`as_of_date`/`target_fiscal_year`/
  `net_profit_forecast_wan`（万元，ADR 0006）/`yoy_pct`（百分数值原值）/
  `fetched_at`（UTC ISO）/`query_version`；空结果 `count:0` 非错误。
"""

from datetime import datetime, timezone
from decimal import Decimal
import json

import psycopg2

from qstock_core.read_model.mx_slots import (
    DEFAULT_MX_SLOT_LIMIT,
    MAX_MX_SLOT_LIMIT,
    query_consensus_forecast,
)
from qstock_mcp import server
from tests.support.pg import ensure_schema, reset_test_schema

ROW_FIELDS = {
    "stock_code",
    "as_of_date",
    "target_fiscal_year",
    "net_profit_forecast_wan",
    "yoy_pct",
    "fetched_at",
    "query_version",
}
FETCHED_AT = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def _connect(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    return conn


def _insert(
    conn,
    stock_code: str,
    as_of_date: str,
    target_fiscal_year: int,
    *,
    net: Decimal | None = Decimal("12345.6789"),
    yoy: Decimal | None = Decimal("12.3456"),
    fetched_at: datetime = FETCHED_AT,
    query_version: str = "mx-consensus-v1",
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO consensus_forecast (stock_code, as_of_date,"
            " target_fiscal_year, net_profit_forecast_wan, yoy_pct,"
            " fetched_at, query_version)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                stock_code,
                as_of_date,
                target_fiscal_year,
                net,
                yoy,
                fetched_at,
                query_version,
            ),
        )


# ------------------------------------------------------- 缺省最新 as_of 语义


def test_default_returns_latest_as_of_per_stock_all_fiscal_years(pg_test):
    conn = _connect(pg_test)
    # 600519：旧 as_of 20261215 两行 + 最新 as_of 20261224 两行
    _insert(conn, "600519", "20261215", 2026, net=Decimal("100.0"))
    _insert(conn, "600519", "20261215", 2027, net=Decimal("120.0"))
    _insert(
        conn,
        "600519",
        "20261224",
        2026,
        net=Decimal("12345.6789"),
        yoy=Decimal("12.3456"),
    )
    _insert(conn, "600519", "20261224", 2027, net=Decimal("15000.5000"))
    # 000001：最新 as_of 20261223 一行（FY1 yoy 可空）
    _insert(conn, "000001", "20261223", 2026, net=Decimal("800.0"), yoy=None)
    conn.commit()
    conn.close()

    out = query_consensus_forecast()

    assert out["status"] == "ok"
    assert out["tool"] == "query_consensus_forecast"
    assert out["params"] == {
        "stock_code": None,
        "as_of_date": None,
        "target_fiscal_year": None,
        "limit": DEFAULT_MX_SLOT_LIMIT,
    }
    assert out["count"] == 3
    assert [
        (r["stock_code"], r["as_of_date"], r["target_fiscal_year"])
        for r in out["rows"]
    ] == [
        ("000001", "20261223", 2026),
        ("600519", "20261224", 2026),
        ("600519", "20261224", 2027),
    ]
    for row in out["rows"]:
        assert set(row) == ROW_FIELDS
        assert isinstance(row["fetched_at"], str)
        assert row["fetched_at"].startswith("2026-12-24T12:00:00")
        assert row["query_version"] == "mx-consensus-v1"
    row = next(
        r for r in out["rows"]
        if r["stock_code"] == "600519" and r["target_fiscal_year"] == 2026
    )
    assert row["net_profit_forecast_wan"] == 12345.6789  # 万元（库内原值）
    assert row["yoy_pct"] == 12.3456  # 百分数值原值，不除以 100
    row_null_yoy = next(r for r in out["rows"] if r["stock_code"] == "000001")
    assert row_null_yoy["yoy_pct"] is None
    assert out["amount_unit"] == "万元"
    assert "不除以 100" in out["yoy_unit"]
    assert out["as_of_date"] is None
    json.dumps(out, ensure_ascii=False)  # 响应可 JSON 序列化（Decimal/时间已转换）


def test_empty_table_returns_count_zero_not_error(pg_test):
    conn = _connect(pg_test)
    conn.close()

    out = query_consensus_forecast()

    assert out["status"] == "ok"
    assert out["count"] == 0
    assert out["rows"] == []


# ------------------------------------------------------- 过滤 / 排序 / limit


def test_filters_stock_code_as_of_date_and_target_fiscal_year(pg_test):
    conn = _connect(pg_test)
    _insert(conn, "600519", "20261215", 2026, net=Decimal("100.0"))
    _insert(conn, "600519", "20261224", 2026, net=Decimal("200.0"))
    _insert(conn, "600519", "20261224", 2027, net=Decimal("300.0"))
    _insert(conn, "000001", "20261224", 2026, net=Decimal("400.0"))
    conn.commit()
    conn.close()

    by_code = query_consensus_forecast(stock_code="sh600519")
    assert by_code["status"] == "ok"
    assert by_code["stock_code"] == "600519"
    assert [(r["as_of_date"], r["target_fiscal_year"]) for r in by_code["rows"]] == [
        ("20261224", 2026),
        ("20261224", 2027),
    ]

    exact_day = query_consensus_forecast(as_of_date="2026-12-15")
    assert exact_day["selection"] == "exact_as_of_date"
    assert exact_day["as_of_date"] == "20261215"
    assert [(r["stock_code"], r["as_of_date"], r["target_fiscal_year"]) for r in exact_day["rows"]] == [
        ("600519", "20261215", 2026)
    ]

    by_year = query_consensus_forecast(target_fiscal_year=2027)
    assert [(r["stock_code"], r["target_fiscal_year"]) for r in by_year["rows"]] == [
        ("600519", 2027)
    ]

    # 最新 as_of 无该财年行时不退回更旧 as_of 补行
    conn = psycopg2.connect(pg_test)
    _insert(conn, "300750", "20261215", 2026, net=Decimal("50.0"))
    _insert(conn, "300750", "20261224", 2027, net=Decimal("60.0"))
    conn.commit()
    conn.close()
    latest_fy1 = query_consensus_forecast(stock_code="300750", target_fiscal_year=2026)
    assert latest_fy1["status"] == "ok"
    assert latest_fy1["count"] == 0
    assert latest_fy1["rows"] == []


def test_limit_truncates_after_deterministic_order(pg_test):
    conn = _connect(pg_test)
    _insert(conn, "600519", "20261224", 2027, net=Decimal("2.0"))
    _insert(conn, "600519", "20261224", 2026, net=Decimal("1.0"))
    _insert(conn, "000001", "20261224", 2026, net=Decimal("3.0"))
    conn.commit()
    conn.close()

    out = query_consensus_forecast(limit=2)

    assert out["status"] == "ok"
    assert out["count"] == 2
    assert [
        (r["stock_code"], r["target_fiscal_year"]) for r in out["rows"]
    ] == [("000001", 2026), ("600519", 2026)]


def test_missing_explicit_as_of_date_is_count_zero_not_error(pg_test):
    conn = _connect(pg_test)
    _insert(conn, "600519", "20261224", 2026)
    conn.commit()
    conn.close()

    out = query_consensus_forecast(as_of_date="20261223")

    assert out["status"] == "ok"
    assert out["count"] == 0
    assert out["rows"] == []


# ------------------------------------------------------- 参数校验 / 边界 / MCP 包装


def test_param_errors_return_before_connect(monkeypatch):
    def _forbid_connect(*args, **kwargs):
        raise AssertionError("参数错误必须在连库前返回")

    monkeypatch.setattr(psycopg2, "connect", _forbid_connect)
    cases = [
        {"stock_code": "not-a-code"},
        {"stock_code": "900901"},  # 非 A 股（沪 B）
        {"stock_code": ""},
        {"as_of_date": "2026-13-45"},
        {"as_of_date": "bad"},
        {"target_fiscal_year": "2026"},
        {"target_fiscal_year": True},
        {"target_fiscal_year": 0},
        {"limit": 0},
        {"limit": -1},
        {"limit": True},
        {"limit": "200"},
        {"limit": MAX_MX_SLOT_LIMIT + 1},
    ]
    for kwargs in cases:
        out = query_consensus_forecast(**kwargs)
        assert out["status"] == "error", kwargs
        assert out["tool"] == "query_consensus_forecast"
        assert set(out) == {"status", "tool", "params", "error"}
        assert "error" in out


def test_read_is_offline_and_does_not_execute_ddl(pg_test, monkeypatch):
    conn = _connect(pg_test)
    _insert(conn, "600519", "20261224", 2026)
    conn.commit()
    conn.close()

    def _forbid(*args, **kwargs):
        raise AssertionError("query_consensus_forecast 不得触发 MX/上游请求")

    monkeypatch.setattr("urllib.request.urlopen", _forbid)
    monkeypatch.setattr("http.client.HTTPConnection.connect", _forbid)
    out = server.query_consensus_forecast(stock_code="600519")
    assert out["status"] == "ok"
    assert out["count"] == 1

    reset_test_schema(pg_test)
    out_empty = query_consensus_forecast()
    assert out_empty["status"] == "error"
    assert out_empty["error_kind"] == "query_failed"
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            assert cur.fetchall() == []
    finally:
        conn.close()


def test_server_wrapper_roundtrip_and_missing_dsn(monkeypatch, pg_test):
    conn = _connect(pg_test)
    _insert(conn, "600519", "20261224", 2026)
    conn.commit()
    conn.close()
    assert server.query_consensus_forecast(stock_code="600519") == (
        query_consensus_forecast(stock_code="600519")
    )

    monkeypatch.delenv("MCP_PG_DSN", raising=False)
    monkeypatch.setenv("PG_DSN", "postgresql://127.0.0.1:1/pg_dsn_should_not_be_used")
    out = server.query_consensus_forecast()
    assert set(out) == {"status", "tool", "params", "error"}
    assert out["status"] == "error"
    assert out["tool"] == "query_consensus_forecast"
    assert out["params"] == {
        "stock_code": None,
        "as_of_date": None,
        "target_fiscal_year": None,
        "limit": DEFAULT_MX_SLOT_LIMIT,
    }
    assert "MCP_PG_DSN" in out["error"]
