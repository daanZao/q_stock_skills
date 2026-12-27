"""妙想两表 close 非核心 section 集成测试（issue #442 / T8）。

覆盖：mx_consensus / mx_flow 挂在 close 当日批（排在 stock_daily 之后）、
非核心（不改 CORE_SECTIONS / DEFAULT_SECTIONS / COVERAGE 七段）、失败只记该
section 不触发核心 fail-fast；历史日期按实时防线拒收零请求零落库；
台账落表名 section（consensus_forecast / stock_fund_flow）。
"""

from __future__ import annotations

import json

import psycopg2
import pytest

from qstock_cli import scheduler, tools_board, tools_mx_consensus, tools_mx_flow
from qstock_cli.ddl import ensure_schema
from qstock_core.runtime.mx_quota import MxQuota
from tests.support.fakes import FakeBoardAdapter, FakeStockDailyAdapter
from tests.support.mx_fakes import RoutingMxClient, connection_error
from tests.support.mx_fixtures import consensus_body, flow_body

TODAY = "20261224"
PREV = "20261223"


def _init(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()
    return pg_test


@pytest.fixture
def pg_ready(pg_test):
    return _init(pg_test)


@pytest.fixture(autouse=True)
def _fixed_clock(monkeypatch):
    monkeypatch.setattr(tools_board, "today_str", lambda: TODAY)
    monkeypatch.setattr(tools_board, "last_closed_trading_day", lambda: TODAY)
    monkeypatch.setattr(tools_board, "is_trading_day", lambda _day: True)


def _seed_qfq_rows(pg_test, day: str, rows) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO stock_daily_qfq"
                " (stock_code, trade_date, amount, change_percent, source, value_origin)"
                " VALUES (%s, %s, %s, %s, 'baostock', 'raw_identity')"
                " ON CONFLICT (stock_code, trade_date) DO UPDATE SET"
                "  amount=EXCLUDED.amount, change_percent=EXCLUDED.change_percent",
                [(code, day, amount, pct) for code, amount, pct in rows],
            )
        conn.commit()
    finally:
        conn.close()


def _seed_list(pg_test, codes) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO stock_list (stock_code, stock_name) VALUES (%s, %s)"
                " ON CONFLICT (stock_code) DO NOTHING",
                [(c, f"票{c}") for c in codes],
            )
        conn.commit()
    finally:
        conn.close()


def _ledger(pg_test, section):
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date, section, status, source, rows, error_kind, detail"
                " FROM collection_log WHERE section=%s ORDER BY id",
                (section,),
            )
            cols = [d.name for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def _wire_mx(monkeypatch, client, quota, sleeps):
    for module in (tools_mx_consensus, tools_mx_flow):
        monkeypatch.setattr(module, "_make_client", lambda: client)
        monkeypatch.setattr(module, "_make_quota", lambda _day: quota)
        monkeypatch.setattr(module, "_sleep", lambda sec: sleeps.append(sec))
        monkeypatch.setattr(module, "today_str", lambda: TODAY)


def _raw_row(trade_date=TODAY, stock_code="600519") -> dict:
    return {
        "stock_code": stock_code, "trade_date": trade_date,
        "open": 1700.0, "high": 1720.0, "low": 1690.0, "close": 1710.0,
        "volume": 3000000, "amount": 513000.0,
        "amplitude": None, "change_percent": 0.59, "change_amount": None,
        "turnover_rate": 0.24, "tradestatus": 1, "adj": "none",
    }


def test_section_registry_contract() -> None:
    assert "mx_consensus" in tools_board.ALL_SECTIONS
    assert "mx_flow" in tools_board.ALL_SECTIONS
    assert "mx_consensus" in tools_board.REALTIME_SECTIONS
    assert "mx_flow" in tools_board.REALTIME_SECTIONS
    assert "mx_consensus" not in tools_board.CORE_SECTIONS
    assert "mx_flow" not in tools_board.CORE_SECTIONS
    assert tools_board.CORE_SECTIONS == (
        "indices", "boards", "zt_pool", "strong_stocks",
    )
    assert "mx_consensus" not in tools_board.DEFAULT_SECTIONS
    assert "mx_flow" not in tools_board.DEFAULT_SECTIONS
    assert scheduler.CLOSE_SECTIONS[-2:] == ("mx_consensus", "mx_flow")
    assert scheduler.CLOSE_SECTIONS.index("stock_daily") < scheduler.CLOSE_SECTIONS.index(
        "mx_consensus"
    )
    assert tools_board.SECTION_LEDGER_NAMES["mx_consensus"] == "consensus_forecast"
    assert tools_board.SECTION_LEDGER_NAMES["mx_flow"] == "stock_fund_flow"


def test_close_runs_mx_sections_and_writes_both_tables(
    pg_ready, monkeypatch, tmp_path
) -> None:
    _seed_list(pg_ready, ["300308", "300502"])
    _seed_qfq_rows(pg_ready, TODAY, [
        ("300308", 1000.0, 5.0), ("300502", 900.0, -3.0),
    ])
    quota = MxQuota(tmp_path / "quota.json", today=TODAY)
    sleeps: list[float] = []

    def responder(query, batch):
        if "机构一致预测" in query:
            return consensus_body(batch)
        return flow_body(batch)

    client = RoutingMxClient(responder)
    _wire_mx(monkeypatch, client, quota, sleeps)

    result = tools_board.fetch_board_snapshot(
        trade_date=TODAY,
        sections=["mx_consensus", "mx_flow"],
        close_eod=True,
    )
    assert result["status"] == "ok", result
    assert result["failed_sections"] == []
    assert list(result["sections"]) == ["mx_consensus", "mx_flow"]
    cons = result["sections"]["mx_consensus"]
    flow = result["sections"]["mx_flow"]
    assert cons["status"] == "ok" and cons["rows"] == 4  # 2 只 × FY1+FY2
    assert flow["status"] == "ok" and flow["rows"] == 2

    assert len(_ledger(pg_ready, "consensus_forecast")) == 1
    assert _ledger(pg_ready, "consensus_forecast")[-1]["status"] == "ok"
    assert _ledger(pg_ready, "consensus_forecast")[-1]["rows"] == 4
    assert len(_ledger(pg_ready, "stock_fund_flow")) == 1
    assert _ledger(pg_ready, "stock_fund_flow")[-1]["status"] == "ok"
    assert _ledger(pg_ready, "stock_fund_flow")[-1]["rows"] == 2

    conn = psycopg2.connect(pg_ready)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM consensus_forecast")
            assert cur.fetchone()[0] == 4
            cur.execute("SELECT count(*) FROM stock_fund_flow")
            assert cur.fetchone()[0] == 2
    finally:
        conn.close()


def test_close_runs_mx_after_stock_daily(pg_ready, monkeypatch, tmp_path) -> None:
    _seed_list(pg_ready, ["300308"])
    _seed_qfq_rows(pg_ready, TODAY, [("300308", 1000.0, 1.0)])
    quota = MxQuota(tmp_path / "quota.json", today=TODAY)
    client = RoutingMxClient(lambda q, batch: consensus_body(batch))
    _wire_mx(monkeypatch, client, quota, [])

    result = tools_board.fetch_board_snapshot(
        trade_date=TODAY,
        sections=["mx_consensus", "stock_daily"],
        close_eod=True,
        stock_daily_adapter=FakeStockDailyAdapter(rows=[_raw_row()]),
    )
    assert result["status"] == "ok", result
    assert list(result["sections"]) == ["stock_daily", "mx_consensus"]
    assert result["sections"]["stock_daily"]["status"] == "ok"
    assert result["sections"]["mx_consensus"]["status"] == "ok"


def test_close_historical_date_rejects_mx_sections_zero_requests(
    pg_ready, monkeypatch, tmp_path
) -> None:
    _seed_qfq_rows(pg_ready, PREV, [("300308", 1000.0, 1.0)])
    quota = MxQuota(tmp_path / "quota.json", today=TODAY)
    client = RoutingMxClient(lambda q, batch: consensus_body(batch))
    sleeps: list[float] = []
    _wire_mx(monkeypatch, client, quota, sleeps)

    result = tools_board.fetch_board_snapshot(
        trade_date=PREV,
        sections=["mx_consensus", "mx_flow"],
        close_eod=True,
    )
    assert client.calls == []
    assert sleeps == []
    assert result["failed_sections"] == ["mx_consensus", "mx_flow"]
    for name, ledger_section in (
        ("mx_consensus", "consensus_forecast"),
        ("mx_flow", "stock_fund_flow"),
    ):
        sec = result["sections"][name]
        assert sec["status"] == "error"
        assert sec["error_kind"] == "unsupported"
        assert sec["detail"] == "realtime_section_no_backfill"
        logs = _ledger(pg_ready, ledger_section)
        assert logs and logs[-1]["trade_date"] == PREV
        assert logs[-1]["status"] == "error"
        assert logs[-1]["error_kind"] == "unsupported"


def test_mx_failure_does_not_fail_fast_core_section(
    pg_ready, monkeypatch, tmp_path
) -> None:
    _seed_list(pg_ready, ["300308"])
    _seed_qfq_rows(pg_ready, TODAY, [("300308", 1000.0, 1.0)])
    quota = MxQuota(tmp_path / "quota.json", today=TODAY)
    client = RoutingMxClient(lambda q, batch: (_ for _ in ()).throw(connection_error()))
    _wire_mx(monkeypatch, client, quota, [])

    result = tools_board.fetch_board_snapshot(
        trade_date=TODAY,
        sections=["boards", "mx_consensus"],
        close_eod=True,
        adapters=[FakeBoardAdapter("fake")],
    )
    assert result["status"] == "ok"  # 非核心失败不触发整批核心 error/fail-fast
    assert result["failed_sections"] == ["mx_consensus"]
    assert result["sections"]["boards"]["status"] == "ok"
    sec = result["sections"]["mx_consensus"]
    assert sec["status"] == "error"
    assert sec["error_kind"] == "upstream_unreachable"
    logs = _ledger(pg_ready, "consensus_forecast")
    assert logs[-1]["status"] == "error"


def test_cli_close_sections_mx_only_outputs_job_and_ledgers(
    pg_ready, monkeypatch, capsys, tmp_path
) -> None:
    _seed_list(pg_ready, ["300308"])
    _seed_qfq_rows(pg_ready, TODAY, [("300308", 1000.0, 1.0)])
    quota = MxQuota(tmp_path / "quota.json", today=TODAY)
    client = RoutingMxClient(lambda q, batch: consensus_body(batch))
    _wire_mx(monkeypatch, client, quota, [])

    rc = scheduler.main(["close", "--sections", "mx_consensus"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0, out
    assert out["job"] == "close"
    assert out["status"] == "ok"
    assert out["sections"]["mx_consensus"]["status"] == "ok"
    assert out["sections"]["mx_consensus"]["rows"] == 2
    assert out["failed_sections"] == []
    assert _ledger(pg_ready, "consensus_forecast")[-1]["status"] == "ok"
