"""妙想一致预期 CLI / 工具链集成测试（issue #442，fake MxClient + 隔离 PG）。

覆盖：窄池前 75 / 当日 qfq 不可得回退披露 pool_date / 无任何 qfq 行零请求 error；
TTL 14 自然日与最久未取优先、25 只/日预算（5 批×5）与 deferred_codes；
固定模板与 query_version；同一 as_of 重采刷新 fetched_at、不同 as_of 积累；
失败不续期；批间串行 ≥8 秒；连续 3 连接级失败熔断；配额触顶/配置错误立即停轮；
`--codes` 子集补采；不开放 `--date`；台账四态词表与 partial_error。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest

from qstock_cli import scheduler, tools_mx_consensus
from qstock_cli.ddl import ensure_schema
from qstock_core.runtime.mx_client import MXError
from qstock_core.runtime.mx_quota import MxQuota
from tests.support.mx_fakes import RoutingMxClient, connection_error, upstream_code_error
from tests.support.mx_fixtures import consensus_body

TODAY = "20261224"
PREV = "20261223"
TZ8 = timezone(timedelta(hours=8))


def _seed_qfq(pg_test, day: str, codes, *, amount_base: float = 1000.0) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO stock_daily_qfq"
                " (stock_code, trade_date, amount, change_percent, source, value_origin)"
                " VALUES (%s, %s, %s, %s, 'baostock', 'raw_identity')"
                " ON CONFLICT (stock_code, trade_date) DO UPDATE SET amount=EXCLUDED.amount",
                [
                    (code, day, amount_base - index, 0.0)
                    for index, code in enumerate(codes)
                ],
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


def _seed_consensus(pg_test, code: str, as_of: str, fetched_at: datetime,
                    year: int = 2026, net: float = 100.0, yoy: float | None = 10.0,
                    query_version: str = "mx-consensus-v1") -> None:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO consensus_forecast"
                " (stock_code, as_of_date, target_fiscal_year, net_profit_forecast_wan,"
                "  yoy_pct, fetched_at, query_version)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (stock_code, as_of_date, target_fiscal_year) DO UPDATE SET"
                "  net_profit_forecast_wan=EXCLUDED.net_profit_forecast_wan,"
                "  yoy_pct=EXCLUDED.yoy_pct, fetched_at=EXCLUDED.fetched_at,"
                "  query_version=EXCLUDED.query_version",
                (code, as_of, year, net, yoy, fetched_at, query_version),
            )
        conn.commit()
    finally:
        conn.close()


def _query_rows(pg_test, sql: str, params=()):
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            cols = [d.name for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        conn.close()


def _ledger(pg_test, section="consensus_forecast"):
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
    monkeypatch.setattr(tools_mx_consensus, "_sleep", lambda sec: sleeps.append(sec))
    return tools_mx_consensus.fetch_consensus_forecast(
        codes=codes, today=TODAY, client=client, quota=quota,
    )


def test_pool_unavailable_with_no_qfq_rows_zero_requests_and_error(
    pg_test, quota, monkeypatch
) -> None:
    client = RoutingMxClient(lambda q, codes: consensus_body(codes))
    result = _run_tool(monkeypatch, client, quota)
    assert result["status"] == "error"
    assert result["error_kind"] == "pool_unavailable"
    assert result["requests"] == 0
    assert client.calls == []
    assert quota.used("mx-data") == 0
    logs = _ledger(pg_test)
    assert len(logs) == 1
    assert logs[0]["status"] == "error"
    assert logs[0]["error_kind"] == "pool_unavailable"
    assert logs[0]["trade_date"] == TODAY


def test_pool_falls_back_to_latest_qfq_day_and_discloses_pool_date(
    pg_test, quota, monkeypatch
) -> None:
    _seed_qfq(pg_test, PREV, ["300308", "300502"])
    _seed_stock_list(pg_test, ["300308", "300502"])
    client = RoutingMxClient(lambda q, codes: consensus_body(codes, as_of="2026-12-23"))
    result = _run_tool(monkeypatch, client, quota)
    assert result["status"] == "ok"
    assert result["pool_date"] == PREV
    assert result["pool_fallback"] is True
    assert result["requests"] == 1
    assert client.batch_codes == [["300308", "300502"]]
    logs = _ledger(pg_test)
    assert logs[-1]["status"] == "ok"
    assert f"pool_date={PREV}" in logs[-1]["detail"]
    assert "pool_fallback=true" in logs[-1]["detail"]


def test_budget_25_in_5_batches_of_5_serial_8s_and_deferred_codes(
    pg_test, quota, monkeypatch
) -> None:
    codes = [f"{600000 + i}" for i in range(75)]
    _seed_qfq(pg_test, TODAY, codes)
    _seed_stock_list(pg_test, codes)
    client = RoutingMxClient(lambda q, codes: consensus_body(codes))
    sleeps: list[float] = []
    result = _run_tool(monkeypatch, client, quota, sleeps)

    assert result["status"] == "ok"
    assert result["pool_date"] == TODAY
    assert result["pool_fallback"] is False
    assert result["requests"] == 5
    assert len(client.calls) == 5
    assert all(len(batch) == 5 for batch in client.batch_codes)
    assert all(not any(c in batch for c in sum(client.batch_codes[:i], []))
               for i, batch in enumerate(client.batch_codes))
    assert sleeps == [8.0, 8.0, 8.0, 8.0]
    assert quota.used("mx-data") == 5

    # 每只票 FY1+FY2 两行 => 25*2=50 行；无行最前、并列 stock_code 升序 => 前 25 码
    assert result["rows"] == 50
    selected_codes = sorted(c for batch in client.batch_codes for c in batch)
    assert selected_codes == codes[:25]
    assert len(result["deferred_codes"]) == 50
    assert result["deferred_codes"] == codes[25:]
    db_rows = _query_rows(pg_test, "SELECT * FROM consensus_forecast")
    assert len(db_rows) == 50
    assert {r["stock_code"] for r in db_rows} == set(codes[:25])
    assert {r["query_version"] for r in db_rows} == {"mx-consensus-v1"}
    assert {r["as_of_date"] for r in db_rows} == {"20261224"}
    assert {r["target_fiscal_year"] for r in db_rows} == {2026, 2027}
    logs = _ledger(pg_test)
    assert logs[-1]["status"] == "ok"
    assert "deferred_codes=50" in logs[-1]["detail"]
    assert f"rows=50" in logs[-1]["detail"]


def test_budget_allows_seven_codes_one_batch_and_one_deferred(
    pg_test, quota, monkeypatch
) -> None:
    codes = [f"{600000 + i}" for i in range(26)]
    _seed_qfq(pg_test, TODAY, codes)
    _seed_stock_list(pg_test, codes)
    client = RoutingMxClient(lambda q, codes: consensus_body(codes))
    result = _run_tool(monkeypatch, client, quota)
    assert result["requests"] == 5
    assert [len(b) for b in client.batch_codes] == [5, 5, 5, 5, 5]
    assert result["deferred_codes"] == [codes[25]]
    assert result["rows"] == 50


def test_ttl_14_natural_days_refresh_order_and_same_asof_upsert(
    pg_test, quota, monkeypatch
) -> None:
    codes = ["600000", "600001", "600002", "600003"]
    _seed_qfq(pg_test, TODAY, codes)
    _seed_stock_list(pg_test, codes)
    now = datetime(2026, 12, 24, 12, 0, tzinfo=TZ8)
    # 600001 10 天前（新鲜）；600002 恰好 14 天前（过期）；600003 20 天前（更久）；
    # 600000 无行（最前者）
    _seed_consensus(pg_test, "600001", "20261214", now - timedelta(days=10))
    _seed_consensus(pg_test, "600002", "20261210", now - timedelta(days=14))
    _seed_consensus(pg_test, "600003", "20261204", now - timedelta(days=20))
    before_count = len(_query_rows(pg_test, "SELECT * FROM consensus_forecast"))
    client = RoutingMxClient(lambda q, codes: consensus_body(codes, as_of="2026-12-24"))
    sleeps: list[float] = []
    result = _run_tool(monkeypatch, client, quota, sleeps)
    assert result["status"] == "ok"
    assert result["requests"] == 1
    assert client.batch_codes == [["600000", "600003", "600002"]]  # 无行最先→更久→14 天
    assert "600001" not in result["codes_fetched"]
    assert "600001" not in result["deferred_codes"]

    # 600002 旧 as_of 行保留（不同 as_of 逐日向前积累），新 as_of 新增 FY1/FY2 两行
    old = _query_rows(
        pg_test,
        "SELECT as_of_date, fetched_at FROM consensus_forecast WHERE stock_code='600002'"
        " ORDER BY as_of_date, target_fiscal_year",
    )
    old_cutoff = datetime(2026, 12, 24, 12, 0, tzinfo=TZ8) - timedelta(days=14)
    assert sum(1 for r in old if r["as_of_date"] == "20261210") == 1
    assert any(r["fetched_at"] == old_cutoff for r in old)
    assert sum(1 for r in old if r["as_of_date"] == "20261224") == 2
    result_codes = _query_rows(
        pg_test, "SELECT DISTINCT as_of_date FROM consensus_forecast"
        " WHERE stock_code='600003' ORDER BY as_of_date"
    )
    assert [r["as_of_date"] for r in result_codes] == ["20261204", "20261224"]
    assert len(_query_rows(pg_test, "SELECT * FROM consensus_forecast")) > before_count


def test_same_asof_resample_refreshes_fetched_at_without_duplicate(
    pg_test, quota, monkeypatch
) -> None:
    _seed_qfq(pg_test, TODAY, ["300308"])
    _seed_stock_list(pg_test, ["300308"])
    old = datetime(2026, 1, 1, tzinfo=timezone.utc)
    _seed_consensus(pg_test, "300308", "20261224", old, year=2026)
    _seed_consensus(pg_test, "300308", "20261224", old, year=2027)
    client = RoutingMxClient(lambda q, codes: consensus_body(codes, as_of="2026-12-24"))
    result = _run_tool(monkeypatch, client, quota)
    assert result["status"] == "ok"
    assert result["requests"] == 1
    rows = _query_rows(
        pg_test,
        "SELECT target_fiscal_year, fetched_at FROM consensus_forecast"
        " WHERE stock_code='300308' ORDER BY target_fiscal_year",
    )
    assert len(rows) == 2
    assert all(r["fetched_at"] > old for r in rows)


def test_failed_validation_does_not_refresh_fetched_at_and_writes_zero_rows(
    pg_test, quota, monkeypatch
) -> None:
    _seed_qfq(pg_test, TODAY, ["300308"])
    _seed_stock_list(pg_test, ["300308"])
    old = datetime(2026, 1, 1, tzinfo=timezone.utc)
    _seed_consensus(pg_test, "300308", "20261124", old, year=2026)
    client = RoutingMxClient(
        lambda q, codes: consensus_body(codes, yoy={"300308": "999.0"})
    )
    result = _run_tool(monkeypatch, client, quota)
    assert result["status"] == "error"
    assert result["rows"] == 0
    assert result["requests"] == 1
    rows = _query_rows(
        pg_test, "SELECT fetched_at FROM consensus_forecast WHERE stock_code='300308'"
    )
    assert len(rows) == 1
    assert rows[0]["fetched_at"] == old  # 失败不续期
    logs = _ledger(pg_test)
    assert logs[-1]["status"] == "error"
    assert logs[-1]["rows"] == 0
    assert quota.used("mx-data") == 1


def test_codes_subset_forces_refresh_and_ignores_outside_pool(
    pg_test, quota, monkeypatch
) -> None:
    codes = ["600000", "600001", "600002"]
    _seed_qfq(pg_test, TODAY, codes)
    _seed_stock_list(pg_test, codes)
    now = datetime(2026, 12, 24, 12, 0, tzinfo=TZ8)
    _seed_consensus(pg_test, "600001", "20261224", now - timedelta(days=1))
    _seed_consensus(pg_test, "600002", "20261224", now - timedelta(days=1))
    client = RoutingMxClient(lambda q, codes: consensus_body(codes, as_of="2026-12-24"))
    result = _run_tool(
        monkeypatch, client, quota, codes=["600001", "999999"],
    )
    assert result["status"] == "ok"
    assert client.batch_codes == [["600001"]]
    assert result["ignored_codes"] == ["999999"]
    assert result["requests"] == 1
    # 600002 未过期且未在 --codes 内 → 不请求
    assert quota.used("mx-data") == 1


def test_no_due_codes_zero_requests_empty_ledger(pg_test, quota, monkeypatch) -> None:
    codes = ["600000", "600001"]
    _seed_qfq(pg_test, TODAY, codes)
    now = datetime(2026, 12, 24, 12, 0, tzinfo=TZ8)
    _seed_consensus(pg_test, "600000", "20261224", now - timedelta(days=1))
    _seed_consensus(pg_test, "600001", "20261224", now - timedelta(days=2))
    client = RoutingMxClient(lambda q, codes: consensus_body(codes))
    result = _run_tool(monkeypatch, client, quota)
    assert result["status"] == "ok"
    assert result["rows"] == 0
    assert result["requests"] == 0
    assert client.calls == []
    logs = _ledger(pg_test)
    assert logs[-1]["status"] == "empty"
    assert logs[-1]["error_kind"] == "no_data_for_date"
    assert "no_due" in logs[-1]["detail"]


def test_entity_mismatch_is_partial_error_rows_kept_ledger_ok(
    pg_test, quota, monkeypatch
) -> None:
    codes = ["300308", "300502"]
    _seed_qfq(pg_test, TODAY, codes)
    _seed_stock_list(pg_test, codes)
    client = RoutingMxClient(lambda q, codes: consensus_body(codes[:1]))
    result = _run_tool(monkeypatch, client, quota)
    assert result["status"] == "ok"
    assert result["rows"] == 2  # 300308 两行
    assert "missing_codes=300502" in result["partial_error"]
    logs = _ledger(pg_test)
    assert logs[-1]["status"] == "ok"
    assert logs[-1]["rows"] == 2
    assert "missing_codes=300502" in logs[-1]["detail"]


def test_three_consecutive_connection_failures_circuit_break(
    pg_test, quota, monkeypatch
) -> None:
    codes = [f"{600000 + i}" for i in range(30)]  # 6 批
    _seed_qfq(pg_test, TODAY, codes)
    _seed_stock_list(pg_test, codes)

    def responder(q, batch):
        raise connection_error()

    client = RoutingMxClient(responder)
    sleeps: list[float] = []
    result = _run_tool(monkeypatch, client, quota, sleeps)
    assert result["status"] == "error"
    assert result["error_kind"] == "upstream_unreachable"
    assert result["rows"] == 0
    assert len(client.calls) == 3  # 连续 3 个连接级失败即停轮
    assert sleeps == [8.0, 8.0]
    assert quota.used("mx-data") == 3
    assert "partial_error" in result or "unfinished_codes" in result
    logs = _ledger(pg_test)
    assert logs[-1]["status"] == "error"
    assert logs[-1]["error_kind"] == "upstream_unreachable"


def test_response_resets_connection_failure_counter(
    pg_test, quota, monkeypatch
) -> None:
    codes = [f"{600000 + i}" for i in range(25)]  # 预算 25 只 = 5 批
    _seed_qfq(pg_test, TODAY, codes)
    _seed_stock_list(pg_test, codes)
    calls = {"n": 0}

    def responder(q, batch):
        calls["n"] += 1
        if calls["n"] in (1, 2, 4, 5):
            raise connection_error()
        return consensus_body(batch)

    client = RoutingMxClient(responder)
    sleeps: list[float] = []
    result = _run_tool(monkeypatch, client, quota, sleeps)
    # 第 3 批收到响应重置连续计数 → 不熔断，5/5 批全部尝试
    assert len(client.calls) == 5
    assert result["status"] == "ok"
    assert result["rows"] == 10  # 第 3 批 5 只 × 2 行


def test_quota_exhausted_stops_immediately_zero_retry(
    pg_test, monkeypatch, tmp_path
) -> None:
    codes = [f"{600000 + i}" for i in range(10)]  # 2 批
    _seed_qfq(pg_test, TODAY, codes)
    _seed_stock_list(pg_test, codes)
    quota = MxQuota(tmp_path / "quota.json", limits={"mx-data": 1}, today=TODAY)
    client = RoutingMxClient(lambda q, codes: consensus_body(codes))
    sleeps: list[float] = []
    result = _run_tool(monkeypatch, client, quota, sleeps)
    assert len(client.calls) == 1  # 第二次请求前配额已触顶，不再发
    assert result["status"] == "ok"
    assert result["rows"] == 10  # 第一批 5 只 × 2 行
    assert "quota_exhausted" in (result.get("partial_error") or "")
    assert quota.used("mx-data") == 1
    logs = _ledger(pg_test)
    assert logs[-1]["status"] == "ok"
    assert "quota_exhausted" in logs[-1]["detail"]


def test_upstream_code_113_stops_without_retry(pg_test, quota, monkeypatch) -> None:
    codes = [f"{600000 + i}" for i in range(10)]
    _seed_qfq(pg_test, TODAY, codes)
    _seed_stock_list(pg_test, codes)
    client = RoutingMxClient(lambda q, batch: upstream_code_error(113, "daily limit"))
    sleeps: list[float] = []
    result = _run_tool(monkeypatch, client, quota, sleeps)
    assert result["status"] == "error"
    assert len(client.calls) == 1
    assert result["rows"] == 0
    assert sleeps == []
    assert quota.used("mx-data") == 1
    logs = _ledger(pg_test)
    assert logs[-1]["status"] == "error"


def test_config_error_zero_requests_and_error(
    pg_test, quota, monkeypatch
) -> None:
    _seed_qfq(pg_test, TODAY, ["300308"])
    _seed_stock_list(pg_test, ["300308"])
    client = RoutingMxClient(lambda q, codes: consensus_body(codes))
    monkeypatch.setattr(
        tools_mx_consensus, "_make_client",
        lambda: (_ for _ in ()).throw(MXError("MX_APIKEY 未配置")),
    )
    monkeypatch.setattr(tools_mx_consensus, "_sleep", lambda _s: None)
    result = tools_mx_consensus.fetch_consensus_forecast(today=TODAY, quota=quota)
    assert result["status"] == "error"
    assert result["error_kind"] == "config_error"
    assert result["requests"] == 0
    assert client.calls == []
    logs = _ledger(pg_test)
    assert logs[-1]["status"] == "error"
    assert logs[-1]["error_kind"] == "config_error"


# ---------------------------------------------------------------- CLI 层


def _wire_cli(monkeypatch, client, quota, sleeps):
    monkeypatch.setattr(tools_mx_consensus, "_make_client", lambda: client)
    monkeypatch.setattr(tools_mx_consensus, "_make_quota", lambda _day: quota)
    monkeypatch.setattr(tools_mx_consensus, "_sleep", lambda sec: sleeps.append(sec))
    monkeypatch.setattr(tools_mx_consensus, "today_str", lambda: TODAY)


def test_cli_mx_consensus_output_shape_and_no_date_flag(
    pg_test, monkeypatch, capsys, quota
) -> None:
    _seed_qfq(pg_test, TODAY, ["300308", "300502"])
    _seed_stock_list(pg_test, ["300308", "300502"])
    client = RoutingMxClient(lambda q, codes: consensus_body(codes))
    sleeps: list[float] = []
    _wire_cli(monkeypatch, client, quota, sleeps)

    rc = scheduler.main(["mx-consensus"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["status"] == "ok"
    assert out["job"] == "mx-consensus"
    assert out["pool_date"] == TODAY
    assert out["requests"] == 1
    assert out["rows"] == 4
    assert out["deferred_codes"] == []
    assert out["tool"] == "fetch_consensus_forecast"

    with pytest.raises(SystemExit) as exc:
        scheduler.main(["mx-consensus", "--date", "20260101"])
    assert exc.value.code == 2


def test_cli_mx_consensus_codes_subset(pg_test, monkeypatch, capsys, quota) -> None:
    codes = ["300308", "300502", "002463"]
    _seed_qfq(pg_test, TODAY, codes)
    _seed_stock_list(pg_test, codes)
    client = RoutingMxClient(lambda q, batch: consensus_body(batch))
    sleeps: list[float] = []
    _wire_cli(monkeypatch, client, quota, sleeps)
    rc = scheduler.main(["mx-consensus", "--codes", "300308,300502"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert client.batch_codes == [["300308", "300502"]]
    assert out["rows"] == 4
