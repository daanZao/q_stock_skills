"""query_stock_fund_flow 接缝测试（issue #443 / Spec #431 T9，ADR 0037）。

契约：只读 `stock_fund_flow`，只经 `MCP_PG_DSN`，不触发 MX/上游、不写库、
不执行 DDL、不提供写入口。
- `trade_date` 可选 `yyyymmdd`/`yyyy-mm-dd`；缺省取库内最新交易日截面（单日，
  不混日期）；缺日/空结果 `count:0` 非错误；可按 `stock_code` 过滤。
- 行序固定 `trade_date ASC, stock_code ASC`，`limit` 按该序截断（缺省 200、
  上限 1000）。
- 行字段：`trade_date`/`stock_code`/`main_net_inflow_wan`/
  `super_large_net_inflow_wan`（万元，ADR 0006）/`as_of_ts`（UTC ISO）/
  `reason`（固定顺序词表）/`fetched_at`（UTC ISO）。
"""

from datetime import datetime, timezone
from decimal import Decimal
import json

import psycopg2

from qstock_core.read_model.mx_slots import (
    DEFAULT_MX_SLOT_LIMIT,
    MAX_MX_SLOT_LIMIT,
    REASON_VOCABULARY,
    query_stock_fund_flow,
)
from qstock_mcp import server
from tests.support.pg import ensure_schema, reset_test_schema

ROW_FIELDS = {
    "trade_date",
    "stock_code",
    "main_net_inflow_wan",
    "super_large_net_inflow_wan",
    "as_of_ts",
    "reason",
    "fetched_at",
}
FETCHED_AT = datetime(2026, 12, 24, 12, 5, tzinfo=timezone.utc)
AS_OF_TS = datetime(2026, 12, 24, 7, 30, tzinfo=timezone.utc)  # 15:30 Asia/Shanghai


def _connect(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    return conn


def _insert(
    conn,
    trade_date: str,
    stock_code: str,
    *,
    main: Decimal | None = Decimal("1234.5678"),
    super_large: Decimal | None = Decimal("-500.2500"),
    as_of_ts: datetime = AS_OF_TS,
    reason: str = "new_in,vol_surge",
    fetched_at: datetime = FETCHED_AT,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_fund_flow (trade_date, stock_code,"
            " main_net_inflow_wan, super_large_net_inflow_wan, as_of_ts,"
            " reason, fetched_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                trade_date,
                stock_code,
                main,
                super_large,
                as_of_ts,
                reason,
                fetched_at,
            ),
        )


# ------------------------------------------------------- 缺省最新交易日 / 字段 / 排序


def test_default_returns_latest_date_rows_only_with_fields(pg_test):
    conn = _connect(pg_test)
    # 旧日一行不得混入缺省最新日截面
    _insert(conn, "20261223", "600519", main=Decimal("1.0"))
    _insert(
        conn,
        "20261224",
        "600519",
        main=Decimal("1234.5678"),
        super_large=Decimal("-500.2500"),
        reason="new_in,vol_surge",
    )
    _insert(
        conn,
        "20261224",
        "000001",
        main=None,
        super_large=Decimal("88.8000"),
        reason="loss_top5",
    )
    conn.commit()
    conn.close()

    out = query_stock_fund_flow()

    assert out["status"] == "ok"
    assert out["tool"] == "query_stock_fund_flow"
    assert out["params"] == {
        "trade_date": None,
        "stock_code": None,
        "limit": DEFAULT_MX_SLOT_LIMIT,
    }
    assert out["trade_date"] == "20261224"
    assert out["count"] == 2
    assert [r["stock_code"] for r in out["rows"]] == ["000001", "600519"]
    assert out["amount_unit"] == "万元"
    assert out["reason_vocabulary"] == [
        "new_in",
        "new_in_streak",
        "vol_surge",
        "gain_top5",
        "loss_top5",
    ]
    for row in out["rows"]:
        assert set(row) == ROW_FIELDS
        assert row["trade_date"] == "20261224"
        assert isinstance(row["as_of_ts"], str)
        assert row["as_of_ts"].startswith("2026-12-24T07:30:00")
        assert isinstance(row["fetched_at"], str)
        assert row["fetched_at"].startswith("2026-12-24T12:05:00")
    row_600519 = next(r for r in out["rows"] if r["stock_code"] == "600519")
    assert row_600519["main_net_inflow_wan"] == 1234.5678
    assert row_600519["super_large_net_inflow_wan"] == -500.25
    assert row_600519["reason"] == "new_in,vol_surge"
    row_000001 = next(r for r in out["rows"] if r["stock_code"] == "000001")
    assert row_000001["main_net_inflow_wan"] is None  # 不补零
    assert row_000001["super_large_net_inflow_wan"] == 88.8
    json.dumps(out, ensure_ascii=False)  # 响应可 JSON 序列化（Decimal/时间已转换）


def test_empty_table_and_missing_date_are_count_zero_not_error(pg_test):
    conn = _connect(pg_test)
    conn.close()

    empty = query_stock_fund_flow()
    assert empty["status"] == "ok"
    assert empty["trade_date"] is None
    assert empty["count"] == 0
    assert empty["rows"] == []

    missing = query_stock_fund_flow(trade_date="20261224")
    assert missing["status"] == "ok"
    assert missing["trade_date"] == "20261224"
    assert missing["count"] == 0
    assert missing["rows"] == []


# ------------------------------------------------------- 过滤 / 排序 / limit


def test_trade_date_and_stock_code_filters(pg_test):
    conn = _connect(pg_test)
    _insert(conn, "20261223", "600519", main=Decimal("1.0"))
    _insert(conn, "20261224", "600519", main=Decimal("2.0"))
    _insert(conn, "20261224", "000001", main=Decimal("3.0"))
    conn.commit()
    conn.close()

    ranged = query_stock_fund_flow(trade_date="2026-12-23")
    assert ranged["status"] == "ok"
    assert ranged["trade_date"] == "20261223"
    assert [(r["stock_code"], r["main_net_inflow_wan"]) for r in ranged["rows"]] == [
        ("600519", 1.0)
    ]

    by_code = query_stock_fund_flow(trade_date="20261224", stock_code="sz000001")
    assert by_code["stock_code"] == "000001"
    assert [(r["stock_code"], r["main_net_inflow_wan"]) for r in by_code["rows"]] == [
        ("000001", 3.0)
    ]

    # 缺省 trade_date 取库内最新交易日（不按 stock_code 回退旧日）
    code_only = query_stock_fund_flow(stock_code="600519")
    assert code_only["trade_date"] == "20261224"
    assert [r["main_net_inflow_wan"] for r in code_only["rows"]] == [2.0]


def test_limit_truncates_after_stock_code_order(pg_test):
    conn = _connect(pg_test)
    for code in ("600519", "000001", "300750"):
        _insert(conn, "20261224", code)
    conn.commit()
    conn.close()

    out = query_stock_fund_flow(limit=2)

    assert out["status"] == "ok"
    assert out["count"] == 2
    assert [r["stock_code"] for r in out["rows"]] == ["000001", "300750"]


# ------------------------------------------------------- 参数校验 / 边界 / MCP 包装


def test_param_errors_return_before_connect(monkeypatch):
    def _forbid_connect(*args, **kwargs):
        raise AssertionError("参数错误必须在连库前返回")

    monkeypatch.setattr(psycopg2, "connect", _forbid_connect)
    cases = [
        {"stock_code": "not-a-code"},
        {"stock_code": "900901"},
        {"stock_code": ""},
        {"trade_date": "2026-13-45"},
        {"trade_date": "bad"},
        {"limit": 0},
        {"limit": -1},
        {"limit": True},
        {"limit": "200"},
        {"limit": MAX_MX_SLOT_LIMIT + 1},
    ]
    for kwargs in cases:
        out = query_stock_fund_flow(**kwargs)
        assert out["status"] == "error", kwargs
        assert out["tool"] == "query_stock_fund_flow"
        assert set(out) == {"status", "tool", "params", "error"}


def test_read_is_offline_and_does_not_execute_ddl(pg_test, monkeypatch):
    conn = _connect(pg_test)
    _insert(conn, "20261224", "600519")
    conn.commit()
    conn.close()

    def _forbid(*args, **kwargs):
        raise AssertionError("query_stock_fund_flow 不得触发 MX/上游请求")

    monkeypatch.setattr("urllib.request.urlopen", _forbid)
    monkeypatch.setattr("http.client.HTTPConnection.connect", _forbid)
    out = server.query_stock_fund_flow(trade_date="20261224")
    assert out["status"] == "ok"
    assert out["count"] == 1

    reset_test_schema(pg_test)
    out_empty = query_stock_fund_flow()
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
    _insert(conn, "20261224", "600519")
    conn.commit()
    conn.close()
    assert server.query_stock_fund_flow() == query_stock_fund_flow()

    monkeypatch.delenv("MCP_PG_DSN", raising=False)
    monkeypatch.setenv("PG_DSN", "postgresql://127.0.0.1:1/pg_dsn_should_not_be_used")
    out = server.query_stock_fund_flow()
    assert set(out) == {"status", "tool", "params", "error"}
    assert out["status"] == "error"
    assert out["tool"] == "query_stock_fund_flow"
    assert out["params"] == {
        "trade_date": None,
        "stock_code": None,
        "limit": DEFAULT_MX_SLOT_LIMIT,
    }
    assert "MCP_PG_DSN" in out["error"]
