"""妙想个股主力资金流 CLI / 工具链集成测试（issue #442，fake MxClient + 隔离 PG）。

覆盖：窄池前 75 触发三规则（new_in / new_in_streak / vol_surge / gain_top5 / loss_top5）
并集去重、stock_code 升序、每批 ≤5 不截断、reason 固定顺序、历史样本不足不触发；
当日 qfq 无行 → error(pool_unavailable) 不回退；触发空集 → empty(no_trigger)；
三重时间校验/单位/白名单硬拒收；.HK/.US 剔入 unexpected_entities 照落有效行；
配额触顶/熔断；`--codes` 子集；不开放 `--date`；台账四态词表。
"""

from __future__ import annotations

import json
from decimal import Decimal

import psycopg2
import pytest

from qstock_cli import mx_narrow_pool, scheduler, tools_mx_flow
from qstock_core.runtime.mx_quota import MxQuota
from qstock_core.utils.dates import prev_trading_day
from tests.support.mx_fakes import RoutingMxClient, connection_error
from tests.support.mx_fixtures import flow_body

TODAY = "20261224"  # 周四交易日
CODES = ["600000", "600001", "600002", "600003", "600004", "600005", "600006"]
CODE_H = "600007"
REASONS = {
    "600000": "new_in,gain_top5",
    "600001": "new_in_streak,gain_top5",
    "600002": "vol_surge,gain_top5,loss_top5",
    "600003": "gain_top5,loss_top5",
    "600004": "gain_top5,loss_top5",
    "600005": "loss_top5",
    "600006": "loss_top5",
}


def _seed_rows(pg_test, day: str, rows) -> None:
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


def _seed_stock_list(pg_test, codes) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO stock_list (stock_code, stock_name) VALUES (%s, %s)"
                " ON CONFLICT (stock_code) DO NOTHING",
                [(code, f"票{code}") for code in codes],
            )
        conn.commit()
    finally:
        conn.close()


def _seed_trigger_fixture(pg_test, *, lookback_days: int = 10, include_prev1: bool = True) -> None:
    """A=600000..G=600006；prev1 缺 A、prev2 缺 B；C 前 10 日均额 500 → 今日 850 放量。"""
    _seed_stock_list(pg_test, CODES + [CODE_H])
    today_pcts = {
        "600000": 5.0, "600001": 3.0, "600002": 1.0, "600003": 0.0,
        "600004": -1.0, "600005": -3.0, "600006": -5.0,
    }
    today_amounts = {
        "600000": 1000.0, "600001": 900.0, "600002": 850.0, "600003": 800.0,
        "600004": 700.0, "600005": 600.0, "600006": 500.0,
    }
    _seed_rows(
        pg_test, TODAY,
        [(c, today_amounts[c], today_pcts[c]) for c in CODES],
    )
    days: list[str] = []
    cur = TODAY
    for _ in range(lookback_days):
        cur = prev_trading_day(cur)
        days.append(cur)
    for idx, day in enumerate(days):
        if idx == 0 and not include_prev1:
            continue
        if idx == 0:  # prev1：缺 A
            day_codes = CODES[1:] + [CODE_H]
        elif idx == 1:  # prev2：缺 B
            day_codes = [c for c in CODES if c != "600001"] + [CODE_H]
        else:
            day_codes = CODES + [CODE_H]
        rows = []
        for code in day_codes:
            amount = 500.0 if code == "600002" else (999.0 if code == CODE_H else 1000.0)
            rows.append((code, amount, 0.0))
        _seed_rows(pg_test, day, rows)


def _query_rows(pg_test, sql: str, params=()):
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            cols = [d.name for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        conn.close()


def _ledger(pg_test, section="stock_fund_flow"):
    return _query_rows(
        pg_test,
        "SELECT trade_date, section, status, source, rows, error_kind, detail"
        " FROM collection_log WHERE section=%s ORDER BY id",
        (section,),
    )


@pytest.fixture
def quota(tmp_path):
    return MxQuota(tmp_path / "quota.json", today=TODAY)


def _run_tool(monkeypatch, client, quota, sleeps=None, *, codes=None):
    sleeps = sleeps if sleeps is not None else []
    monkeypatch.setattr(tools_mx_flow, "_sleep", lambda sec: sleeps.append(sec))
    return tools_mx_flow.fetch_stock_fund_flow(
        codes=codes, today=TODAY, client=client, quota=quota,
    )


def test_trigger_rules_union_reasons_and_no_truncation(pg_test, quota, monkeypatch) -> None:
    _seed_trigger_fixture(pg_test)
    client = RoutingMxClient(lambda q, batch: flow_body(batch))
    sleeps: list[float] = []
    result = _run_tool(monkeypatch, client, quota, sleeps)

    assert result["status"] == "ok"
    assert result["requests"] == 2
    assert [len(b) for b in client.batch_codes] == [5, 2]  # 7 只不截断，5+2
    assert sleeps == [8.0]
    assert result["rows"] == 7
    assert quota.used("mx-data") == 2

    rows = _query_rows(pg_test, "SELECT * FROM stock_fund_flow ORDER BY stock_code")
    assert len(rows) == 7
    by_code = {r["stock_code"]: r for r in rows}
    assert set(by_code) == set(CODES)
    assert {c: by_code[c]["reason"] for c in CODES} == REASONS
    assert all(r["trade_date"] == TODAY for r in rows)
    assert by_code["600000"]["main_net_inflow_wan"] == Decimal("5000.8768")
    assert by_code["600000"]["super_large_net_inflow_wan"] == Decimal("5041.6484")
    assert all(r["as_of_ts"].hour == 15 and r["as_of_ts"].minute == 30 for r in rows)
    logs = _ledger(pg_test)
    assert logs[-1]["status"] == "ok"
    assert logs[-1]["rows"] == 7
    assert f"pool_date={TODAY}" in logs[-1]["detail"]


def test_history_insufficient_does_not_trigger_vol_surge(pg_test) -> None:
    _seed_trigger_fixture(pg_test, lookback_days=9)
    conn = psycopg2.connect(pg_test)
    try:
        triggers = mx_narrow_pool.select_flow_triggers(conn, TODAY)
    finally:
        conn.close()
    assert triggers["pool_unavailable"] is False
    reasons = triggers["reasons"]
    assert "vol_surge" not in reasons["600002"]
    assert reasons["600002"] == "gain_top5,loss_top5"


def test_missing_prev1_does_not_trigger_new_in_rules(pg_test) -> None:
    _seed_trigger_fixture(pg_test, lookback_days=3, include_prev1=False)
    conn = psycopg2.connect(pg_test)
    try:
        triggers = mx_narrow_pool.select_flow_triggers(conn, TODAY)
    finally:
        conn.close()
    reasons = triggers["reasons"]
    assert "new_in" not in reasons.get("600000", "")
    assert "new_in_streak" not in reasons.get("600001", "")
    # vol_surge 也不会在 3 日历史下触发
    assert "vol_surge" not in reasons.get("600002", "")


def test_tie_break_gain_loss_by_stock_code_ascending(pg_test) -> None:
    codes = [f"{600000 + i}" for i in range(6)]
    _seed_stock_list(pg_test, codes)
    _seed_rows(
        pg_test, TODAY,
        [(code, 1000.0 - i, 0.0) for i, code in enumerate(codes)],
    )
    conn = psycopg2.connect(pg_test)
    try:
        triggers = mx_narrow_pool.select_flow_triggers(conn, TODAY)
    finally:
        conn.close()
    assert triggers["codes"] == codes[:5]
    for code in codes[:5]:
        assert triggers["reasons"][code] == "gain_top5,loss_top5"
    assert codes[5] not in triggers["reasons"]


def test_pool_top75_excludes_bottom_codes_even_with_extreme_pct(pg_test) -> None:
    codes = [f"{600000 + i}" for i in range(80)]
    _seed_stock_list(pg_test, codes)
    _seed_rows(pg_test, TODAY, [
        (code, 1000.0 - i, (99.0 if i >= 75 else 0.0))
        for i, code in enumerate(codes)
    ])
    conn = psycopg2.connect(pg_test)
    try:
        triggers = mx_narrow_pool.select_flow_triggers(conn, TODAY)
    finally:
        conn.close()
    assert triggers["pool_size"] == 75
    assert not (set(codes[75:]) & set(triggers["codes"]))


def test_pool_unavailable_no_qfq_today_zero_requests_error(
    pg_test, quota, monkeypatch
) -> None:
    _seed_rows(pg_test, prev_trading_day(TODAY), [("600000", 1000.0, 0.0)])
    client = RoutingMxClient(lambda q, batch: flow_body(batch))
    result = _run_tool(monkeypatch, client, quota)
    assert result["status"] == "error"
    assert result["error_kind"] == "pool_unavailable"
    assert result["requests"] == 0
    assert result["rows"] == 0
    assert client.calls == []
    logs = _ledger(pg_test)
    assert logs[-1]["status"] == "error"
    assert logs[-1]["error_kind"] == "pool_unavailable"
    assert logs[-1]["trade_date"] == TODAY


def test_empty_trigger_zero_requests_empty_ledger_no_trigger(
    pg_test, quota, monkeypatch
) -> None:
    codes = ["600000", "600001", "600002"]
    _seed_rows(pg_test, TODAY, [(c, 1000.0, None) for c in codes])
    client = RoutingMxClient(lambda q, batch: flow_body(batch))
    result = _run_tool(monkeypatch, client, quota)
    assert result["status"] == "ok"
    assert result["rows"] == 0
    assert result["requests"] == 0
    assert result["empty_kind"] == "no_trigger"
    assert client.calls == []
    logs = _ledger(pg_test)
    assert logs[-1]["status"] == "empty"
    assert logs[-1]["error_kind"] == "no_data_for_date"
    assert "no_trigger" in logs[-1]["detail"]


def test_time_gate_failure_rejects_batch_zero_rows_ledger_error(
    pg_test, quota, monkeypatch
) -> None:
    _seed_rows(pg_test, TODAY, [
        ("600000", 1000.0, 5.0), ("600001", 900.0, 3.0),
    ])
    _seed_stock_list(pg_test, ["600000", "600001"])
    client = RoutingMxClient(
        lambda q, batch: flow_body(batch, minute="14:59")
    )
    result = _run_tool(monkeypatch, client, quota)
    assert result["status"] == "error"
    assert result["rows"] == 0
    assert len(client.calls) == 1
    assert _query_rows(pg_test, "SELECT * FROM stock_fund_flow") == []
    logs = _ledger(pg_test)
    assert logs[-1]["status"] == "error"
    assert logs[-1]["rows"] == 0


def test_unexpected_hk_entity_dropped_and_valid_rows_kept_partial_error(
    pg_test, quota, monkeypatch
) -> None:
    _seed_trigger_fixture(pg_test, lookback_days=2, include_prev1=False)
    client = RoutingMxClient(
        lambda q, batch: flow_body(batch, extra_entities=["01398.HK"])
    )
    result = _run_tool(monkeypatch, client, quota)
    assert result["status"] == "ok"
    assert result["rows"] == 7
    assert "unexpected_entities=01398.HK" in result["partial_error"]
    rows = _query_rows(pg_test, "SELECT stock_code FROM stock_fund_flow")
    assert {r["stock_code"] for r in rows} == set(CODES)
    assert "01398" not in {r["stock_code"] for r in rows}
    logs = _ledger(pg_test)
    assert logs[-1]["status"] == "ok"
    assert "unexpected_entities=01398.HK" in logs[-1]["detail"]


def test_codes_subset_within_trigger_set_and_ignored_disclosure(
    pg_test, quota, monkeypatch
) -> None:
    _seed_trigger_fixture(pg_test)
    client = RoutingMxClient(lambda q, batch: flow_body(batch))
    result = _run_tool(
        monkeypatch, client, quota, codes=["600000", "600002", "999999"],
    )
    assert result["status"] == "ok"
    assert client.batch_codes == [["600000", "600002"]]
    assert result["ignored_codes"] == ["999999"]
    assert result["rows"] == 2
    rows = {r["stock_code"]: r for r in _query_rows(pg_test, "SELECT * FROM stock_fund_flow")}
    assert rows["600000"]["reason"] == REASONS["600000"]
    assert rows["600002"]["reason"] == REASONS["600002"]


def test_quota_exhausted_stops_before_second_batch(pg_test, monkeypatch, tmp_path) -> None:
    _seed_trigger_fixture(pg_test)
    quota = MxQuota(tmp_path / "q.json", limits={"mx-data": 1}, today=TODAY)
    client = RoutingMxClient(lambda q, batch: flow_body(batch))
    sleeps: list[float] = []
    result = _run_tool(monkeypatch, client, quota, sleeps)
    assert len(client.calls) == 1
    assert result["status"] == "ok"
    assert result["rows"] == 5
    assert "quota_exhausted" in result["partial_error"]
    assert quota.used("mx-data") == 1


def test_three_connection_failures_breaker(pg_test, quota, monkeypatch) -> None:
    # 25 只触发代码 = 5 批，前 3 批连续连接失败即停
    codes = [f"{600000 + i}" for i in range(25)]
    _seed_stock_list(pg_test, codes + ["600099"])
    _seed_rows(pg_test, TODAY, [(c, 1000.0 - i, 1.0 - i * 0.1) for i, c in enumerate(codes)])
    # 前一日仅一只其他代码 → 今日 25 只全部 new_in 触发，凑满 5 批
    _seed_rows(pg_test, prev_trading_day(TODAY), [("600099", 1000.0, 0.0)])
    client = RoutingMxClient(lambda q, batch: (_ for _ in ()).throw(connection_error()))
    sleeps: list[float] = []
    result = _run_tool(monkeypatch, client, quota, sleeps)
    assert result["status"] == "error"
    assert result["error_kind"] == "upstream_unreachable"
    assert len(client.calls) == 3
    assert result["rows"] == 0
    logs = _ledger(pg_test)
    assert logs[-1]["status"] == "error"
    assert logs[-1]["error_kind"] == "upstream_unreachable"


# ---------------------------------------------------------------- CLI 层


def _wire_cli(monkeypatch, client, quota, sleeps):
    monkeypatch.setattr(tools_mx_flow, "_make_client", lambda: client)
    monkeypatch.setattr(tools_mx_flow, "_make_quota", lambda _day: quota)
    monkeypatch.setattr(tools_mx_flow, "_sleep", lambda sec: sleeps.append(sec))
    monkeypatch.setattr(tools_mx_flow, "today_str", lambda: TODAY)


def test_cli_mx_flow_output_shape_and_no_date_flag(
    pg_test, monkeypatch, capsys, quota
) -> None:
    _seed_trigger_fixture(pg_test)
    client = RoutingMxClient(lambda q, batch: flow_body(batch))
    sleeps: list[float] = []
    _wire_cli(monkeypatch, client, quota, sleeps)
    rc = scheduler.main(["mx-flow"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["status"] == "ok"
    assert out["job"] == "mx-flow"
    assert out["pool_date"] == TODAY
    assert out["requests"] == 2
    assert out["rows"] == 7
    assert out["trigger_count"] == 7
    assert out["tool"] == "fetch_stock_fund_flow"

    with pytest.raises(SystemExit) as exc:
        scheduler.main(["mx-flow", "--date", "20260101"])
    assert exc.value.code == 2


def test_cli_mx_flow_codes_subset(pg_test, monkeypatch, capsys, quota) -> None:
    _seed_trigger_fixture(pg_test)
    client = RoutingMxClient(lambda q, batch: flow_body(batch))
    sleeps: list[float] = []
    _wire_cli(monkeypatch, client, quota, sleeps)
    rc = scheduler.main(["mx-flow", "--codes", "600000,600002"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert client.batch_codes == [["600000", "600002"]]
    assert out["rows"] == 2
