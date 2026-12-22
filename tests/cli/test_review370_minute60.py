"""#370（spec #354 评审修复）：60 分钟追赶的致命错误纪律、熔断、运行锁与 resume 本地自愈。

全部用例只用 fake 适配器（零真实 baostock 请求）与隔离任务测试库。
"""

import shutil
import subprocess

import psycopg2
import pytest

from qstock_cli.qfq_backfill import try_lock_qfq_run, unlock_qfq_run
from qstock_cli.qfq_catchup_gate import run_frequency_catchup
from qstock_cli.qfq_restore_baseline import generate_restore_baseline
from qstock_core.domain.errors import FetchError
from qstock_core.runtime.baostock_errors import (
    BaostockBlacklisted,
    BaostockBudgetExhausted,
    BaostockLocked,
    BaostockLoginLimit,
)

from tests.cli.qfq_workbench import (
    MINUTE60_START,
    NOW,
    FakeQfqAdapter,
    NoCallAdapter,
    minute60_payload,
)


def _fetch(dsn, sql, args=()):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall()
    finally:
        conn.close()


def _exec(dsn, sql, args=()):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


def _seed_daily(dsn, code, days, *, anchor, qfq_close="10", raw_close="10",
                status=None):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            for day in days:
                cur.execute(
                    "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high,"
                    " low, close, preclose, volume, amount, source)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'baostock')"
                    " ON CONFLICT (stock_code, trade_date) DO UPDATE SET"
                    " close=EXCLUDED.close",
                    (code, day, raw_close, raw_close, raw_close, raw_close,
                     raw_close, 1000, 200000),
                )
                cur.execute(
                    "INSERT INTO stock_daily_qfq (stock_code, trade_date, open, high,"
                    " low, close, preclose, volume, amount, adjustflag, source,"
                    " value_origin, qfq_anchor_date, adjustment_status)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'baostock',"
                    " 'upstream_qfq',%s,%s)"
                    " ON CONFLICT (stock_code, trade_date) DO UPDATE SET"
                    " close=EXCLUDED.close, adjustflag=EXCLUDED.adjustflag,"
                    " adjustment_status=EXCLUDED.adjustment_status",
                    (code, day, qfq_close, qfq_close, qfq_close, qfq_close,
                     qfq_close, 1000, 200000, 2, anchor, status),
                )
        conn.commit()
    finally:
        conn.close()


def _make_backup(dsn, path):
    tool = shutil.which("pg_dump") or (
        "/Applications/Postgres.app/Contents/Versions/18/bin/pg_dump"
    )
    subprocess.run(
        [tool, dsn, "--format=custom", f"--file={path}"],
        check=True, capture_output=True,
    )


def _prepare(pg_test, tmp_path, codes):
    for code in codes:
        _seed_daily(pg_test, code, ["20240102", "20240103"], anchor="20240103")
    baseline = tmp_path / "restore-baseline.json"
    generated = generate_restore_baseline(output=str(baseline))
    assert generated["status"] == "ok", generated
    for code in codes:
        _seed_daily(pg_test, code, ["20240104"], anchor="20240103",
                    qfq_close="12.5", raw_close="10")
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    return baseline, backup


def _run(pg_test, tmp_path, baseline, backup, adapter, monkeypatch, *,
         codes, resume=False, end="20240104"):
    monkeypatch.setattr(
        "qstock_cli.minute60_qfq._default_adapter", lambda: adapter
    )
    return run_frequency_catchup(
        frequency="60", end=end, report_dir=str(tmp_path / "catchup"),
        backup_path=str(backup), restore_baseline=str(baseline),
        max_runtime_seconds=60, resume=resume, codes=codes,
    )


# ------------------------------------------------- A1 致命错误：立即停止本轮


@pytest.mark.parametrize(
    "exc_factory,expected_kind,expected_stopped",
    [
        (lambda: BaostockLocked("无 baostock 实例租约"), "baostock_locked", "fatal"),
        (
            lambda: BaostockBudgetExhausted({"total": 50000, "stop_at": 50000}),
            "baostock_budget_exhausted",
            "budget",
        ),
        (lambda: BaostockBlacklisted("10001011 黑名单"), "baostock_blacklisted", "fatal"),
        (lambda: BaostockLoginLimit("10001005 登录上限"), "baostock_login_limit", "fatal"),
    ],
)
def test_minute60_catchup_fatal_error_stops_round(
    pg_test, tmp_path, monkeypatch, exc_factory, expected_kind, expected_stopped
):
    codes = ["600519", "000001", "000002"]
    baseline, backup = _prepare(pg_test, tmp_path, codes)
    adapter = FakeQfqAdapter(minute60_responses={
        "600519": minute60_payload("600519", ["2024-01-04"]),
        "000001": exc_factory(),
        "000002": minute60_payload("000002", ["2024-01-04"]),
    })

    result = _run(
        pg_test, tmp_path, baseline, backup, adapter, monkeypatch, codes=codes
    )

    assert result["status"] == "partial_error", result
    assert result["error_kind"] == expected_kind
    assert result["stopped"] == expected_stopped
    assert result["stopped_at"] == "000001"
    assert result["requests"] == 2
    # 致命错误后剩余的票不得再触达上游
    assert adapter.calls == [
        ("600519", "20240104", "20240104"),
        ("000001", "20240104", "20240104"),
    ]
    failure = [f for f in result["failures"] if f["stock_code"] == "000001"]
    assert failure and failure[0]["error_kind"] == expected_kind
    assert _fetch(
        pg_test, "SELECT count(*) FROM stock_minute60_raw WHERE stock_code='000002'"
    ) == [(0,)]
    assert result["remaining_codes"] == ["000002"]


def test_minute60_catchup_fatal_first_code_reports_error_status(
    pg_test, tmp_path, monkeypatch
):
    codes = ["600519", "000001"]
    baseline, backup = _prepare(pg_test, tmp_path, codes)
    adapter = FakeQfqAdapter(minute60_responses={
        "600519": BaostockLocked("无租约"),
        "000001": minute60_payload("000001", ["2024-01-04"]),
    })
    result = _run(
        pg_test, tmp_path, baseline, backup, adapter, monkeypatch, codes=codes
    )
    assert result["status"] == "error", result
    assert result["error_kind"] == "baostock_locked"
    assert result["committed"] == 0
    assert result["requests"] == 1
    assert adapter.calls == [("600519", "20240104", "20240104")]


# ------------------------------------------- A1 连续 3 次连接失败熔断与重置


def test_minute60_catchup_three_consecutive_connection_failures_stop(
    pg_test, tmp_path, monkeypatch
):
    codes = ["600519", "000001", "000002", "000003", "000004"]
    baseline, backup = _prepare(pg_test, tmp_path, codes)
    adapter = FakeQfqAdapter(minute60_responses={
        "600519": FetchError("连接断开", kind="connection"),
        "000001": FetchError("连接断开", kind="connection"),
        "000002": FetchError("连接断开", kind="connection"),
        "000003": minute60_payload("000003", ["2024-01-04"]),
        "000004": minute60_payload("000004", ["2024-01-04"]),
    })
    result = _run(
        pg_test, tmp_path, baseline, backup, adapter, monkeypatch, codes=codes
    )
    assert result["status"] == "partial_error", result
    assert result["stopped"] == "upstream_unreachable"
    assert result["error_kind"] == "upstream_unreachable"
    assert result["requests"] == 3
    assert adapter.calls == [
        ("600519", "20240104", "20240104"),
        ("000001", "20240104", "20240104"),
        ("000002", "20240104", "20240104"),
    ]
    assert all(
        failure["error_kind"] == "upstream_unreachable"
        for failure in result["failures"]
    )
    assert result["remaining_codes"] == ["000003", "000004"]


def test_minute60_catchup_success_resets_connection_failure_counter(
    pg_test, tmp_path, monkeypatch
):
    codes = ["600519", "000001", "000002", "000003", "000004", "000005"]
    baseline, backup = _prepare(pg_test, tmp_path, codes)
    adapter = FakeQfqAdapter(minute60_responses={
        "600519": FetchError("连接断开", kind="connection"),
        "000001": FetchError("连接断开", kind="connection"),
        "000002": minute60_payload("000002", ["2024-01-04"]),
        "000003": FetchError("连接断开", kind="connection"),
        "000004": FetchError("连接断开", kind="connection"),
        "000005": minute60_payload("000005", ["2024-01-04"]),
    })
    result = _run(
        pg_test, tmp_path, baseline, backup, adapter, monkeypatch, codes=codes
    )
    assert result["stopped"] is None, result
    assert result["committed"] == 2
    assert result["requests"] == 6
    assert len(adapter.calls) == 6
    assert len(result["failures"]) == 4


# ------------------------------------------------------- A1 全局运行串行锁


def test_minute60_catchup_run_lock_conflict_and_release(pg_test, tmp_path, monkeypatch):
    codes = ["600519"]
    baseline, backup = _prepare(pg_test, tmp_path, codes)
    holder = psycopg2.connect(pg_test)
    try:
        assert try_lock_qfq_run(holder) is True
        adapter = NoCallAdapter()
        blocked = _run(
            pg_test, tmp_path, baseline, backup, adapter, monkeypatch, codes=codes
        )
        assert blocked["status"] == "error", blocked
        assert blocked["error_kind"] == "qfq_locked"
        assert blocked["requests"] == 0
        assert adapter.calls == []
    finally:
        unlock_qfq_run(holder)
        holder.close()

    adapter2 = FakeQfqAdapter(minute60_responses={
        "600519": minute60_payload("600519", ["2024-01-04"]),
    })
    ok = _run(pg_test, tmp_path, baseline, backup, adapter2, monkeypatch, codes=codes)
    assert ok["status"] == "ok", ok
    # 运行结束 finally 释放全局锁
    probe = psycopg2.connect(pg_test)
    try:
        assert try_lock_qfq_run(probe) is True
        unlock_qfq_run(probe)
    finally:
        probe.close()


# --------------------------------------- F1 resume：本地自愈被阻断的 qfq 派生


def test_minute60_resume_heals_blocked_derivation_zero_upstream(
    pg_test, tmp_path, monkeypatch
):
    code = "600519"
    baseline, backup = _prepare(pg_test, tmp_path, [code])
    # 日内 20240104 日线 pending：raw 可提交，qfq 派生被门禁阻断
    _exec(
        pg_test,
        "UPDATE stock_daily_qfq SET adjustment_status='factor_unverified'"
        " WHERE stock_code=%s AND trade_date='20240104'",
        (code,),
    )
    adapter = FakeQfqAdapter(minute60_responses={
        code: minute60_payload(code, ["2024-01-04"]),
    })
    first = _run(
        pg_test, tmp_path, baseline, backup, adapter, monkeypatch, codes=[code]
    )
    assert first["status"] == "ok", first
    assert first["committed"] == 1
    assert _fetch(
        pg_test, "SELECT count(*) FROM stock_minute60_raw WHERE stock_code=%s", (code,)
    ) == [(4,)]
    assert _fetch(
        pg_test, "SELECT count(*) FROM stock_minute60_qfq WHERE stock_code=%s", (code,)
    ) == [(0,)]
    assert first["blocked"]

    # 日线 pending 清除后 resume：0 上游请求，本地补齐 qfq
    _exec(
        pg_test,
        "UPDATE stock_daily_qfq SET adjustment_status=NULL"
        " WHERE stock_code=%s AND trade_date='20240104'",
        (code,),
    )
    no_call = NoCallAdapter()
    resumed = _run(
        pg_test, tmp_path, baseline, backup, no_call, monkeypatch,
        codes=[code], resume=True,
    )
    assert resumed["status"] == "ok", resumed
    assert resumed["skipped_committed"] == 1
    assert resumed["requests"] == 0
    assert no_call.calls == []
    assert resumed["local_derived_rows"] == 4
    assert resumed["resumed_local_derivations"] == [
        {"stock_code": code, "status": "derived", "derived_rows": 4}
    ]
    rows = _fetch(
        pg_test,
        "SELECT count(*) FROM stock_minute60_qfq WHERE stock_code=%s", (code,)
    )
    assert rows == [(4,)]
