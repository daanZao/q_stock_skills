"""复权新模型切换、回滚与 roll-forward 演练（issue #166）。"""

import psycopg2

from qstock_mcp.adjustment import rebuild_stock
from qstock_mcp.adjustment_switch import run_adjustment_switch
from qstock_mcp.db import ensure_schema, list_tables
from qstock_mcp.repository import upsert_daily


def _conn(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    return conn


def _raw(trade_date, close):
    return {
        "trade_date": trade_date,
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "preclose": close,
        "volume": 1000,
        "amount": 100.0,
        "amplitude": None,
        "change_percent": 0.0,
        "change_amount": None,
        "turnover_rate": 1.0,
        "tradestatus": 1,
        "source": "baostock",
    }


def _legacy_daily(conn, stock_code, start, end):
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.stock_daily_legacy')")
        table = "stock_daily_legacy" if cur.fetchone()[0] is not None else "stock_daily"
        cur.execute(
            f"SELECT trade_date, close FROM {table}"
            " WHERE stock_code=%s AND adj='qfq' AND trade_date BETWEEN %s AND %s"
            " ORDER BY trade_date",
            (stock_code, start, end),
        )
        return [{"trade_date": day, "close": close} for day, close in cur.fetchall()]


def test_cutover_schema_idempotency_legacy_boundary_and_immediate_rollback(
    pg_test, monkeypatch, tmp_path
):
    conn = _conn(pg_test)
    upsert_daily(conn, "600519", "qfq", [_raw("20221230", 9.0)], "legacy-source")
    rebuild_stock(conn, "600519", [_raw("20240102", 10.0)], [], baseline_factor=1.0)
    conn.close()

    cutover = run_adjustment_switch("cutover", report_dir=str(tmp_path / "cutover"))

    assert cutover["status"] == "ok"
    assert cutover["mode"] == "new"
    assert cutover["required_env"] == {"QSTOCK_PRICE_SOURCE": "new"}
    conn = _conn(pg_test)
    assert "stock_daily_legacy" in list_tables(conn)
    assert "stock_daily" not in list_tables(conn)
    ensure_schema(conn)
    assert "stock_daily" not in list_tables(conn)
    conn.close()

    monkeypatch.setenv("QSTOCK_PRICE_SOURCE", "new")
    conn = _conn(pg_test)
    legacy = _legacy_daily(conn, "600519", "20221230", "20221230")
    conn.close()
    assert legacy[0]["close"] == 9.0

    rollback = run_adjustment_switch("rollback", report_dir=str(tmp_path / "rollback"))

    assert rollback["status"] == "ok"
    assert rollback["mode"] == "legacy"
    assert rollback["repair_required"] is False
    assert rollback["repair"] == {"none": 0, "hfq": 0, "qfq": 0}
    conn = _conn(pg_test)
    assert "stock_daily" in list_tables(conn)
    assert "stock_daily_legacy" not in list_tables(conn)
    assert "stock_daily_raw" in list_tables(conn)
    conn.close()


def test_rollback_repairs_reanchored_legacy_and_roll_forward_keeps_facts(
    pg_test, monkeypatch, tmp_path
):
    conn = _conn(pg_test)
    upsert_daily(conn, "600519", "qfq", [_raw("20240102", 10.0)], "legacy-source")
    rebuild_stock(conn, "600519", [_raw("20240102", 10.0)], [], baseline_factor=1.0)
    conn.close()
    assert run_adjustment_switch(
        "cutover", report_dir=str(tmp_path / "cutover")
    )["status"] == "ok"

    conn = _conn(pg_test)
    rebuild_stock(
        conn,
        "600519",
        [_raw("20240102", 10.0), _raw("20240103", 11.0)],
        [{"ex_date": "20240103", "factor_cum": 2.0}],
        baseline_factor=1.0,
    )
    conn.close()

    rollback = run_adjustment_switch("rollback", report_dir=str(tmp_path / "rollback"))

    assert rollback["status"] == "ok"
    assert rollback["repair_required"] is True
    assert rollback["repair"] == {"none": 2, "hfq": 2, "qfq": 2}
    assert rollback["upstream_requests"] == 0
    monkeypatch.setenv("QSTOCK_PRICE_SOURCE", "legacy")
    conn = _conn(pg_test)
    repaired = _legacy_daily(conn, "600519", "20240102", "20240103")
    conn.close()
    assert [row["close"] for row in repaired] == [5.0, 11.0]

    forward = run_adjustment_switch(
        "roll-forward", report_dir=str(tmp_path / "roll-forward")
    )
    assert forward["status"] == "ok"
    assert forward["mode"] == "new"
    assert forward["upstream_requests"] == 0

    conn = _conn(pg_test)
    rebuild_stock(
        conn,
        "600519",
        [_raw("20240102", 10.0), _raw("20240103", 11.0), _raw("20240104", 12.0)],
        [{"ex_date": "20240103", "factor_cum": 2.0}],
        baseline_factor=1.0,
    )
    conn.close()
    second_rollback = run_adjustment_switch(
        "rollback", report_dir=str(tmp_path / "second-rollback")
    )
    assert second_rollback["status"] == "ok"
    assert second_rollback["repair"]["qfq"] == 3
    monkeypatch.setenv("QSTOCK_PRICE_SOURCE", "legacy")
    conn = _conn(pg_test)
    continued = _legacy_daily(conn, "600519", "20240102", "20240104")
    conn.close()
    assert [row["close"] for row in continued] == [5.0, 11.0, 12.0]


def test_adj_switch_cli_status(pg_test, capsys):
    import json

    from qstock_mcp import scheduler

    rc = scheduler.main(["adj-switch", "status"])

    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "ok"
    assert out["job"] == "adj-switch"
    assert out["mode"] == "legacy"


def test_report_failure_does_not_misreport_committed_cutover(pg_test, monkeypatch, tmp_path):
    from qstock_mcp import adjustment_switch

    monkeypatch.setattr(
        adjustment_switch,
        "_write_report",
        lambda *_args: (_ for _ in ()).throw(OSError("disk full")),
    )
    result = run_adjustment_switch("cutover", report_dir=str(tmp_path / "unwritable"))

    assert result["status"] == "partial_error"
    assert result["committed"] is True
    assert result["mode"] == "new"
    assert "disk full" in result["error"]

    monkeypatch.setattr(
        adjustment_switch,
        "_write_report",
        lambda report_dir, action, payload: None,
    )
    restored = run_adjustment_switch("rollback", report_dir=str(tmp_path / "rollback"))
    assert restored["status"] == "ok"


def test_non_test_database_requires_explicit_production_gate(monkeypatch):
    from types import SimpleNamespace

    from qstock_mcp import adjustment_switch

    conn = SimpleNamespace(
        info=SimpleNamespace(dbname="qstock"),
        close=lambda: None,
    )
    monkeypatch.setattr(adjustment_switch, "connect", lambda: (conn, None))

    result = adjustment_switch.run_adjustment_switch("cutover")

    assert result["status"] == "error"
    assert result["error_kind"] == "production_not_enabled"
    assert "QSTOCK_ADJ_SWITCH_ENABLE_PRODUCTION" in result["error"]


def test_rollback_removes_stale_qfq_when_anchor_becomes_unavailable(
    pg_test, monkeypatch, tmp_path
):
    conn = _conn(pg_test)
    upsert_daily(conn, "600519", "qfq", [_raw("20240102", 10.0)], "legacy-source")
    rebuild_stock(conn, "600519", [_raw("20240102", 10.0)], [], baseline_factor=1.0)
    conn.close()
    assert run_adjustment_switch(
        "cutover", report_dir=str(tmp_path / "cutover")
    )["status"] == "ok"

    conn = _conn(pg_test)
    rebuild_stock(
        conn,
        "600519",
        [
            _raw("20240102", 10.0),
            {**_raw("20240103", 11.0), "change_percent": None},
        ],
        [{"ex_date": "20240103", "factor_cum": 2.0}],
    )
    conn.close()

    rollback = run_adjustment_switch("rollback", report_dir=str(tmp_path / "rollback"))

    assert rollback["status"] == "ok"
    assert rollback["repair"] == {"none": 2, "hfq": 0, "qfq": 0}
    assert rollback["verification"] == {
        "missing_none": 0,
        "missing_hfq": 0,
        "missing_qfq": 0,
        "stale_qfq": 0,
    }
    monkeypatch.setenv("QSTOCK_PRICE_SOURCE", "legacy")
    conn = _conn(pg_test)
    rows = _legacy_daily(conn, "600519", "20240102", "20240103")
    conn.close()
    assert rows == []
