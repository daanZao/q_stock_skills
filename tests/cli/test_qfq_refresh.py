import json
from datetime import date, datetime, timedelta, timezone

import psycopg2

from qstock_core.domain.errors import FetchError
from qstock_cli.adapters.baostock_adapter import map_qfq_rows
from qstock_cli.qfq_backfill import FIELDS, run_qfq_backfill
from qstock_cli.qfq_refresh import run_qfq_refresh

_TZ8 = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 20, 20, 0, tzinfo=_TZ8)
END = "20261119"


class NoCallAdapter:
    name = "baostock"
    calls = []

    def fetch_qfq_daily_result(self, stock_code, start, end):
        raise AssertionError("resume committed 不应触达上游")


class FakeQfqAdapter:
    name = "baostock"

    def __init__(self, rows, pages=1):
        self.rows = rows
        self.pages = pages
        self.calls = []

    def fetch_qfq_daily_result(self, stock_code, start, end):
        self.calls.append((stock_code, start, end))
        return {
            "fields": list(FIELDS),
            "raw_rows": list(self.rows),
            "rows": map_qfq_rows(list(FIELDS), list(self.rows)),
            "pages": self.pages,
        }


def _row(day, close="10.1234567891", code="600519"):
    prefix = "sh" if code.startswith("6") else "sz"
    return [
        day, f"{prefix}.{code}", close, close, close, close, "9.8765432109",
        "1000", "123456.7890", "2", "1.25", "1", "0.50", "0",
    ]


def _fetch(dsn, sql, args=()):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall()
    finally:
        conn.close()


def test_refresh_restores_upstream_anchor_and_clears_all_pending(pg_test, tmp_path):
    seed = FakeQfqAdapter([_row("2024-01-02"), _row("2024-01-03")])
    assert run_qfq_backfill(
        codes=["600519"], start="20120101", end=END,
        report_dir=str(tmp_path / "seed"), adapters=[seed], throttle=0, now=NOW,
    )["status"] == "ok"
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE stock_daily_qfq SET adjustment_status='reanchor_pending'"
            " WHERE stock_code='600519' AND trade_date='20240102'"
        )
    conn.commit()
    conn.close()

    adapter = FakeQfqAdapter([_row("2024-01-02", "20.1234567891")])
    report = tmp_path / "refresh"
    out = run_qfq_refresh(
        code="600519", end=END, reason="事件对账异常，人工恢复",
        report_dir=str(report), adapters=[adapter], throttle=0, now=NOW,
    )

    assert out["status"] == "ok", out
    assert out["stage"] == "restored"
    assert out["job"] == "qfq-refresh"
    assert adapter.calls == [("600519", "20120101", END)]
    assert _fetch(
        pg_test,
        "SELECT value_origin, qfq_anchor_date, adjustment_status"
        " FROM stock_daily_qfq WHERE stock_code='600519'",
    ) == [("upstream_qfq", "20240102", None)]
    manifest = json.loads((report / "manifest.json").read_text())
    assert manifest["issue"] == "214"
    assert manifest["command"] == "qfq-refresh"
    assert manifest["reason"] == "事件对账异常，人工恢复"
    commit = json.loads(
        (report / "stocks" / "600519" / "commit.json").read_text()
    )
    assert commit["pending_cleared"] == 1
    assert out["summary"]["pending_cleared"] == 1
    assert out["summary"]["reason"] == "事件对账异常，人工恢复"

    resumed = run_qfq_refresh(
        code="600519", reason="ignored on resume", resume=True,
        report_dir=str(report), adapters=[NoCallAdapter()], now=NOW,
    )
    assert resumed["status"] == "ok", resumed
    assert resumed["stage"] == "restored"
    assert resumed["summary"]["pending_cleared"] == 1


def test_refresh_rejects_real_test_window_over_183_days_before_upstream(
    pg_test, tmp_path, monkeypatch
):
    adapter = FakeQfqAdapter([_row("2024-01-02")])
    monkeypatch.setattr("qstock_cli.qfq_backfill._default_adapter", lambda: adapter)
    out = run_qfq_refresh(
        code="600519", start="20240101", end=END, reason="test",
        report_dir=str(tmp_path / "too-long"), throttle=0, now=NOW,
    )

    assert out["status"] == "error"
    assert out["error_kind"] == "invalid_args"
    assert "183" in out["error"]
    assert adapter.calls == []


def test_refresh_allows_explicit_227_full_history_test_recovery(
    pg_test, tmp_path, monkeypatch
):
    adapter = FakeQfqAdapter([_row("2024-01-02")])
    monkeypatch.setattr("qstock_cli.qfq_backfill._default_adapter", lambda: adapter)

    out = run_qfq_refresh(
        code="600519", end=END, reason="#227 候选核验恢复",
        report_dir=str(tmp_path / "full-history-227"),
        allow_full_history_test=True, throttle=0, now=NOW,
    )

    assert out["status"] == "ok", out
    assert adapter.calls == [("600519", "20120101", END)]


def test_invalid_refresh_preserves_original_version_and_pending(pg_test, tmp_path):
    seed = FakeQfqAdapter([_row("2024-01-02")])
    assert run_qfq_backfill(
        codes=["600519"], start="20120101", end=END,
        report_dir=str(tmp_path / "seed-invalid"), adapters=[seed], throttle=0, now=NOW,
    )["status"] == "ok"
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE stock_daily_qfq SET adjustment_status='factor_unverified'"
            " WHERE stock_code='600519'"
        )
    conn.commit()
    conn.close()

    invalid = FakeQfqAdapter([_row("2024-01-03"), _row("2024-01-03")])
    out = run_qfq_refresh(
        code="600519", end=END, reason="test invalid",
        report_dir=str(tmp_path / "invalid"), adapters=[invalid], throttle=0, now=NOW,
    )

    assert out["status"] == "error"
    assert _fetch(
        pg_test,
        "SELECT close, adjustment_status FROM stock_daily_qfq"
        " WHERE stock_code='600519' AND trade_date='20240102'",
    )[0][1] == "factor_unverified"
    assert _fetch(
        pg_test,
        "SELECT count(*) FROM stock_daily_qfq WHERE stock_code='600519'",
    )[0][0] == 1


def test_refresh_cli_maps_single_code_reason_and_short_test_window(
    pg_test, tmp_path, monkeypatch, capsys
):
    from qstock_cli import scheduler

    adapter = FakeQfqAdapter([_row("2026-06-01")])
    monkeypatch.setattr("qstock_cli.qfq_backfill._default_adapter", lambda: adapter)
    report = tmp_path / "cli-refresh"
    rc = scheduler.main([
        "qfq-refresh", "--code", "600519", "--start", "20260601",
        "--end", END, "--reason", "cli test", "--report-dir", str(report),
    ])

    assert rc == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["job"] == "qfq-refresh"
    assert out["stage"] == "restored"
    assert adapter.calls == [("600519", "20260601", END)]


def test_refresh_allows_explicit_single_code_under_production_guards(
    pg_test, tmp_path, monkeypatch
):
    adapter = FakeQfqAdapter([_row("2024-01-02")])
    monkeypatch.setenv("QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION", "true")
    monkeypatch.setattr(
        "qstock_cli.qfq_backfill.database_name", lambda conn: "qstock_production"
    )

    out = run_qfq_refresh(
        code="600519", end=END, reason="approved single-stock recovery",
        report_dir=str(tmp_path / "production-refresh"),
        backup_dir=str(tmp_path / "production-backup"),
        max_runtime_seconds=600, adapters=[adapter], throttle=1.5, now=NOW,
    )

    assert out["status"] == "ok", out
    assert out["stage"] == "restored"
    manifest = json.loads(
        (tmp_path / "production-refresh" / "manifest.json").read_text()
    )
    assert manifest["universe_mode"] == "refresh"
    assert manifest["production_enabled"] is True


def test_refresh_accepts_complete_2012_multi_page_fake_response(pg_test, tmp_path):
    rows = [
        _row((date(2012, 1, 1) + timedelta(days=index)).strftime("%Y-%m-%d"))
        for index in range(2001)
    ]
    adapter = FakeQfqAdapter(rows, pages=2)
    report = tmp_path / "multi-page"

    out = run_qfq_refresh(
        code="600519", end=END, reason="full fake response",
        report_dir=str(report), adapters=[adapter], throttle=0, now=NOW,
    )

    assert out["status"] == "ok", out
    assert adapter.calls == [("600519", "20120101", END)]
    validation = json.loads(
        (report / "stocks" / "600519" / "validation.json").read_text()
    )
    assert validation["pages"] == 2
    assert validation["count"] == 2001
    assert validation["completeness"] == "complete"


def test_refresh_end_guard_uses_target_stock_not_other_stock_watermark(
    pg_test, tmp_path
):
    assert run_qfq_backfill(
        codes=["600519"], start="20120101", end=END,
        report_dir=str(tmp_path / "target"), throttle=0, now=NOW,
        adapters=[FakeQfqAdapter([_row("2024-01-02")])],
    )["status"] == "ok"
    assert run_qfq_backfill(
        codes=["000001"], start="20120101", end="20261120",
        report_dir=str(tmp_path / "other"), throttle=0, now=NOW,
        adapters=[FakeQfqAdapter([_row("2026-11-20", code="000001")])],
    )["status"] == "ok"

    out = run_qfq_refresh(
        code="600519", end=END, reason="target stock recovery",
        report_dir=str(tmp_path / "target-refresh"), throttle=0, now=NOW,
        adapters=[FakeQfqAdapter([_row("2024-01-02")])],
    )
    assert out["status"] == "ok", out


def test_real_resume_cannot_fetch_long_window_created_by_fake(pg_test, tmp_path, monkeypatch):
    class FailingAdapter:
        name = "baostock"

        def fetch_qfq_daily_result(self, stock_code, start, end):
            raise FetchError("stop after manifest")

    report = tmp_path / "long-resume"
    first = run_qfq_refresh(
        code="600519", start="20240101", end=END, reason="fake long window",
        report_dir=str(report), adapters=[FailingAdapter()], throttle=0, now=NOW,
    )
    assert first["status"] == "error"
    no_call = NoCallAdapter()
    monkeypatch.setattr("qstock_cli.qfq_backfill._default_adapter", lambda: no_call)

    resumed = run_qfq_refresh(
        code="600519", resume=True, report_dir=str(report), now=NOW,
    )
    assert resumed["status"] == "error"
    assert resumed["error_kind"] == "invalid_args"
    assert "183" in resumed["error"]


def test_refresh_production_without_switch_stays_production_disabled(
    pg_test, tmp_path, monkeypatch
):
    """#432：人工/CLI refresh 在生产仍必须显式生产开关；未设即零上游零写入退出。"""
    adapter = FakeQfqAdapter([_row("2024-01-02")])
    monkeypatch.delenv("QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION", raising=False)
    monkeypatch.setattr(
        "qstock_cli.qfq_backfill.database_name", lambda conn: "qstock_production"
    )

    out = run_qfq_refresh(
        code="600519", end=END, reason="no production switch",
        report_dir=str(tmp_path / "production-denied"),
        backup_dir=str(tmp_path / "production-backup"),
        max_runtime_seconds=600, adapters=[adapter], throttle=0, now=NOW,
    )

    assert out["status"] == "error"
    assert out["error_kind"] == "production_disabled"
    assert adapter.calls == []
    assert _fetch(pg_test, "SELECT count(*) FROM stock_daily_qfq") == [(0,)]


def test_production_authorization_only_for_daily_single_stock_refresh(tmp_path):
    """#432：生产授权只对日线单票 refresh 生效；非日线频率与回填入口一律拒绝。"""
    from qstock_cli.qfq_backfill import TOOL, _run_qfq_operation

    weekly = run_qfq_refresh(
        code="600519", end=END, reason="x", frequency="w",
        report_dir=str(tmp_path / "weekly-auth"),
        production_authorization="daily_increment_recovery",
    )
    assert weekly["status"] == "error"
    assert weekly["error_kind"] == "invalid_args"

    backfill = _run_qfq_operation(
        all_market=True, operation=TOOL, end=END,
        production_authorization="daily_increment_recovery",
    )
    assert backfill["status"] == "error"
    assert backfill["error_kind"] == "invalid_args"
