"""qfq-backfill 核心（#211）：Universe、响应校验、提交/断点与工件。"""

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import psycopg2
import pytest

from qstock_core.domain.errors import FetchError
from qstock_cli.adapters.baostock_adapter import map_qfq_rows
from qstock_cli.qfq_backfill import (
    FIELDS,
    Universe,
    build_manifest,
    db_identity,
    run_qfq_backfill,
    select_universe,
    validate_qfq_payload,
)
from qstock_cli.repository import upsert_stock_list

_TZ8 = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 20, 20, 0, tzinfo=_TZ8)
END = "20261119"
START = "20050101"


class FakeQfqAdapter:
    name = "baostock"

    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []

    def fetch_qfq_daily_result(self, stock_code, start, end):
        self.calls.append((stock_code, start, end))
        result = self.responses.get(stock_code)
        if isinstance(result, Exception):
            raise result
        if result is None:
            raise FetchError(f"没有 fake 响应: {stock_code}")
        return result


class NoCallAdapter(FakeQfqAdapter):
    def fetch_qfq_daily_result(self, stock_code, start, end):
        self.calls.append((stock_code, start, end))
        raise AssertionError("该路径不应触达上游")


def _bs_code(code: str) -> str:
    return f"sh.{code}" if code.startswith("6") else f"sz.{code}"


def _raw_row(code: str, day: str, close: str = "10.1234567891") -> list[str]:
    return [
        day, _bs_code(code), close, close, close, close, "9.8765432109",
        "1000", "123456.7890", "2", "1.25", "1", "0.50", "0",
    ]


def _days(count: int, start: date = date(2020, 1, 1)) -> list[str]:
    return [
        (start + timedelta(days=index)).strftime("%Y-%m-%d")
        for index in range(count)
    ]


def _payload(
    code: str, days: list[str], *, pages: int | None = None, close: str = "10.1234567891"
) -> dict:
    raw_rows = [_raw_row(code, day, close) for day in days]
    if pages is None:
        pages = max(1, (len(raw_rows) + 1999) // 2000)
    return {
        "fields": list(FIELDS),
        "raw_rows": raw_rows,
        "rows": map_qfq_rows(list(FIELDS), raw_rows),
        "pages": pages,
    }


def _run(report_dir: Path, adapter, *, codes=("600519", "000001"), **kwargs):
    kwargs.setdefault("throttle", 0)
    kwargs.setdefault("start", START)
    kwargs.setdefault("end", END)
    return run_qfq_backfill(
        codes=None if codes is None else list(codes),
        report_dir=str(report_dir),
        adapters=[adapter],
        now=NOW,
        **kwargs,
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


# ------------------------------------------------------------------ 纯函数


def test_select_universe_excludes_bse_and_is_deterministic():
    universe = select_universe(
        ["600519", "830799", "000001", "920001", "430047", "600519"]
    )
    assert universe.codes == ("000001", "600519")
    assert universe.excluded == ("430047", "830799", "920001")


def test_validate_payload_complete_small_response():
    payload = _payload("600519", ["2024-01-02", "2024-01-03"])
    result = validate_qfq_payload(
        stock_code="600519", start="20050101", end="20261119", source="baostock",
        fields=payload["fields"], raw_rows=payload["raw_rows"],
        mapped_rows=payload["rows"], pages=payload["pages"],
    )
    assert result["ok"] is True
    assert result["count"] == 2
    assert result["first_date"] == "20240102"
    assert result["last_date"] == "20240103"
    assert result["completeness"] == "complete"
    assert result["target_hash"]


def test_validate_payload_exact_full_page_needs_terminal_empty_page():
    payload = _payload("600519", _days(2000), pages=2)
    complete = validate_qfq_payload(
        stock_code="600519", start="20050101", end="20261119", source="baostock",
        fields=payload["fields"], raw_rows=payload["raw_rows"],
        mapped_rows=payload["rows"], pages=2,
    )
    assert complete["ok"] is True
    assert complete["completeness"] == "complete"

    truncated = validate_qfq_payload(
        stock_code="600519", start="20050101", end="20261119", source="baostock",
        fields=payload["fields"], raw_rows=payload["raw_rows"],
        mapped_rows=payload["rows"], pages=1,
    )
    assert truncated["ok"] is False
    assert truncated["error_kind"] == "completeness_unverified"


def test_validate_payload_rejects_duplicate_and_wrong_code():
    payload = _payload("600519", ["2024-01-02", "2024-01-02"])
    duplicate = validate_qfq_payload(
        stock_code="600519", start="20050101", end="20261119", source="baostock",
        fields=payload["fields"], raw_rows=payload["raw_rows"],
        mapped_rows=payload["rows"], pages=1,
    )
    assert duplicate["ok"] is False

    payload = _payload("000001", ["2024-01-02"])
    wrong = validate_qfq_payload(
        stock_code="600519", start="20050101", end="20261119", source="baostock",
        fields=payload["fields"], raw_rows=payload["raw_rows"],
        mapped_rows=payload["rows"], pages=1,
    )
    assert wrong["ok"] is False


def test_validate_payload_empty_is_not_committable():
    payload = _payload("600519", [])
    result = validate_qfq_payload(
        stock_code="600519", start="20050101", end="20261119", source="baostock",
        fields=payload["fields"], raw_rows=[], mapped_rows=[], pages=1,
    )
    assert result["ok"] is False
    assert result["error_kind"] == "no_data_for_date"


def test_build_manifest_has_codes_hash_and_no_dsn():
    universe = Universe(codes=("000001", "600519"), excluded=("830799",))
    manifest = build_manifest(
        run_id="qfq-test", created_at=NOW, db_id="db-hash",
        start=START, end=END, universe=universe, universe_mode="codes",
        limit=None, throttle=1.5, max_runtime_seconds=600,
        production_enabled=False,
    )
    assert manifest["codes"] == ["000001", "600519"]
    assert manifest["excluded"] == ["830799"]
    assert manifest["codes_sha256"]
    assert "dsn" not in json.dumps(manifest).lower()
    assert manifest["universe_mode"] == "codes"


# ------------------------------------------------------------------ 主流程


def test_commits_two_stocks_and_writes_all_artifacts(pg_test, tmp_path):
    adapter = FakeQfqAdapter({
        "600519": _payload("600519", ["2024-01-02", "2024-01-03"]),
        "000001": _payload("000001", ["2024-01-02"]),
    })
    run_dir = tmp_path / "run"
    out = _run(run_dir, adapter)

    assert out["status"] == "ok", out
    assert out["stage"] == "ingested"
    rows = _fetch(
        pg_test,
        "SELECT stock_code, trade_date, close, amount, source, value_origin,"
        " qfq_anchor_date, adjustment_status FROM stock_daily_qfq"
        " ORDER BY stock_code, trade_date",
    )
    assert len(rows) == 3
    assert rows[0][0] == "000001"
    assert float(rows[0][2]) == pytest.approx(10.1234567891)
    assert rows[1][0] == "600519" and rows[1][6] == "20240103"
    assert rows[1][3] == pytest.approx(12.3456789)
    assert rows[1][4] == "baostock"
    assert rows[1][5] == "upstream_qfq"
    assert rows[1][7] is None

    assert _fetch(pg_test, "SELECT count(*) FROM qfq_backfill_commit")[0][0] == 2
    assert _fetch(
        pg_test,
        "SELECT count(*) FROM collection_log WHERE section='stock_daily_qfq'",
    )[0][0] == 2

    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert manifest["universe_mode"] == "codes"
    assert manifest["codes"] == ["000001", "600519"]
    preflight = json.loads((run_dir / "preflight.json").read_text())
    assert preflight["ok"] is True
    summary = json.loads((run_dir / "summary.json").read_text())
    assert summary["committed"] == 2
    assert summary["selected_count"] == 2
    assert summary["excluded_count"] == 0
    assert (run_dir / "failures.csv").read_text().strip().count("\n") == 0
    assert (run_dir / "requests.jsonl").read_text().strip().count("\n") == 1
    for code in ("600519", "000001"):
        stock = run_dir / "stocks" / code
        assert (stock / "response.json.gz").exists()
        assert (stock / "validation.json").exists()
        assert (stock / "commit.json").exists()
        assert (stock / "state.json").exists()
    assert json.loads(
        (run_dir / "stocks" / "600519" / "state.json").read_text()
    )["state"] == "committed"


def test_resume_committed_does_not_touch_upstream(pg_test, tmp_path):
    adapter = FakeQfqAdapter({
        "600519": _payload("600519", ["2024-01-02"]),
        "000001": _payload("000001", ["2024-01-02"]),
    })
    run_dir = tmp_path / "run"
    assert _run(run_dir, adapter)["status"] == "ok"

    no_call = NoCallAdapter()
    out = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[no_call], now=NOW
    )
    assert out["status"] == "ok", out
    assert no_call.calls == []
    assert out["summary"]["skipped_committed"] == 2
    assert out["summary"]["requests"] == 2
    assert out["summary"]["this_run_requests"] == 0


def test_resume_uses_manifest_runtime_limit(pg_test, tmp_path):
    adapter = FakeQfqAdapter({
        "600519": _payload("600519", ["2024-01-02"]),
        "000001": _payload("000001", ["2024-01-02"]),
    })
    run_dir = tmp_path / "run"
    first = _run(run_dir, adapter, max_runtime_seconds=0)
    assert first["summary"]["stopped"] == "runtime"
    assert adapter.calls == []

    resumed_adapter = FakeQfqAdapter(adapter.responses)
    second = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[resumed_adapter], now=NOW
    )
    assert second["summary"]["stopped"] == "runtime"
    assert resumed_adapter.calls == []


def test_runtime_stop_can_resume_remaining_stock(pg_test, tmp_path, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(
        "qstock_cli.qfq_backfill.time.monotonic", lambda: clock[0]
    )

    class ClockAdapter(FakeQfqAdapter):
        def fetch_qfq_daily_result(self, stock_code, start, end):
            result = super().fetch_qfq_daily_result(stock_code, start, end)
            clock[0] = 2.0
            return result

    adapter = ClockAdapter({
        "600519": _payload("600519", ["2024-01-02"]),
        "000001": _payload("000001", ["2024-01-02"]),
    })
    run_dir = tmp_path / "run"
    first = _run(run_dir, adapter, max_runtime_seconds=1)
    assert first["summary"]["committed"] == 1
    assert first["summary"]["stopped"] == "runtime"
    assert len(adapter.calls) == 1

    clock[0] = 0.0
    resumed_adapter = FakeQfqAdapter(adapter.responses)
    second = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[resumed_adapter], now=NOW
    )
    assert second["status"] == "ok", second
    assert second["summary"]["skipped_committed"] == 1
    assert len(resumed_adapter.calls) == 1
    assert _fetch(pg_test, "SELECT count(*) FROM stock_daily_qfq")[0][0] == 2


def test_resume_fetched_valid_commits_without_upstream(pg_test, tmp_path, monkeypatch):
    import qstock_cli.qfq_backfill as qb

    original = qb._commit_stock

    def boom(*args, **kwargs):
        raise RuntimeError("模拟提交前崩溃")

    monkeypatch.setattr(qb, "_commit_stock", boom)
    adapter = FakeQfqAdapter({
        "600519": _payload("600519", ["2024-01-02"]),
        "000001": _payload("000001", ["2024-01-02"]),
    })
    run_dir = tmp_path / "run"
    first = _run(run_dir, adapter)
    assert first["status"] == "error"
    assert _fetch(pg_test, "SELECT count(*) FROM stock_daily_qfq")[0][0] == 0

    monkeypatch.setattr(qb, "_commit_stock", original)
    no_call = NoCallAdapter()
    second = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[no_call], now=NOW
    )
    assert second["status"] == "ok", second
    assert no_call.calls == []
    assert _fetch(pg_test, "SELECT count(*) FROM stock_daily_qfq")[0][0] == 2


def test_resume_committing_with_ledger_marks_committed(pg_test, tmp_path):
    adapter = FakeQfqAdapter({
        "600519": _payload("600519", ["2024-01-02", "2024-01-03"]),
        "000001": _payload("000001", ["2024-01-02"]),
    })
    run_dir = tmp_path / "run"
    assert _run(run_dir, adapter)["status"] == "ok"

    stock = run_dir / "stocks" / "600519"
    commit = json.loads((stock / "commit.json").read_text())
    state = json.loads((stock / "state.json").read_text())
    state["state"] = "committing"
    state["target_hash"] = commit["target_hash"]
    state["pre_hash"] = commit["pre_hash"]
    (stock / "state.json").write_text(json.dumps(state))
    (stock / "commit.json").unlink()

    no_call = NoCallAdapter()
    out = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[no_call], now=NOW
    )
    assert out["status"] == "ok", out
    assert no_call.calls == []
    recovered = json.loads((stock / "commit.json").read_text())
    assert recovered["state"] == "committed"
    assert recovered["recovered"] is True


def test_resume_committing_conflict_stops_without_upstream(pg_test, tmp_path):
    adapter = FakeQfqAdapter({
        "600519": _payload("600519", ["2024-01-02", "2024-01-03"]),
        "000001": _payload("000001", ["2024-01-02"]),
    })
    run_dir = tmp_path / "run"
    assert _run(run_dir, adapter)["status"] == "ok"
    _exec(
        pg_test,
        "UPDATE stock_daily_qfq SET close = close + 1"
        " WHERE stock_code='600519' AND trade_date='20240103'",
    )

    stock = run_dir / "stocks" / "600519"
    commit = json.loads((stock / "commit.json").read_text())
    state = json.loads((stock / "state.json").read_text())
    state["state"] = "committing"
    state["target_hash"] = commit["target_hash"]
    state["pre_hash"] = commit["pre_hash"]
    (stock / "state.json").write_text(json.dumps(state))
    (stock / "commit.json").unlink()

    no_call = NoCallAdapter()
    out = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[no_call], now=NOW
    )
    assert out["status"] != "ok"
    assert no_call.calls == []
    failures = (run_dir / "failures.csv").read_text()
    assert "checkpoint_conflict" in failures


def test_fetch_failure_then_resume_refetches(pg_test, tmp_path):
    failing = FakeQfqAdapter({"600519": FetchError("网络失败")})
    run_dir = tmp_path / "run"
    first = _run(run_dir, failing, codes=("600519",))
    assert first["status"] == "error"
    assert _fetch(pg_test, "SELECT count(*) FROM stock_daily_qfq")[0][0] == 0
    assert "fetch_failed" in (run_dir / "failures.csv").read_text()

    good = FakeQfqAdapter({"600519": _payload("600519", ["2024-01-02"])})
    second = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[good], now=NOW
    )
    assert second["status"] == "ok", second
    assert len(good.calls) == 1
    assert _fetch(pg_test, "SELECT count(*) FROM stock_daily_qfq")[0][0] == 1


def test_incomplete_response_is_not_committed_or_refetched_on_resume(pg_test, tmp_path):
    payload = _payload("600519", _days(2000), pages=1)
    adapter = FakeQfqAdapter({"600519": payload})
    run_dir = tmp_path / "run"
    first = _run(run_dir, adapter, codes=("600519",))
    assert first["status"] == "error"
    assert _fetch(pg_test, "SELECT count(*) FROM stock_daily_qfq")[0][0] == 0
    assert "completeness_unverified" in (run_dir / "failures.csv").read_text()

    no_call = NoCallAdapter()
    second = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[no_call], now=NOW
    )
    assert second["status"] != "ok"
    assert no_call.calls == []
    assert _fetch(pg_test, "SELECT count(*) FROM stock_daily_qfq")[0][0] == 0


def test_all_market_excludes_bse_and_records_excluded(pg_test, tmp_path):
    conn = psycopg2.connect(pg_test)
    try:
        upsert_stock_list(conn, [
            {"stock_code": "600519", "stock_name": "贵州茅台"},
            {"stock_code": "000001", "stock_name": "平安银行"},
            {"stock_code": "830799", "stock_name": "艾融软件"},
        ], "test")
    finally:
        conn.close()
    adapter = FakeQfqAdapter({
        "600519": _payload("600519", ["2024-01-02"]),
        "000001": _payload("000001", ["2024-01-02"]),
    })
    run_dir = tmp_path / "run"
    out = run_qfq_backfill(
        all_market=True, start=START, end=END, report_dir=str(run_dir),
        adapters=[adapter], throttle=0, now=NOW,
    )
    assert out["status"] == "ok", out
    assert [call[0] for call in adapter.calls] == ["000001", "600519"]
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert manifest["universe_mode"] == "all"
    assert manifest["excluded"] == ["830799"]
    assert manifest["universe_count"] == 3
    summary = json.loads((run_dir / "summary.json").read_text())
    assert summary["excluded_count"] == 1


def test_codes_with_bse_is_rejected_before_upstream(pg_test, tmp_path):
    adapter = NoCallAdapter()
    out = _run(tmp_path / "run", adapter, codes=("830799",))
    assert out["status"] == "error"
    assert out["error_kind"] == "unsupported"
    assert adapter.calls == []


def test_resume_manifest_mismatch_stops_before_upstream(pg_test, tmp_path):
    adapter = FakeQfqAdapter({"600519": _payload("600519", ["2024-01-02"])})
    run_dir = tmp_path / "run"
    assert _run(run_dir, adapter, codes=("600519",))["status"] == "ok"
    manifest = json.loads((run_dir / "manifest.json").read_text())
    manifest["db_identity"] = "other-db"
    (run_dir / "manifest.json").write_text(json.dumps(manifest))

    no_call = NoCallAdapter()
    out = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[no_call], now=NOW
    )
    assert out["status"] == "error"
    assert out["error_kind"] == "manifest_mismatch"
    assert no_call.calls == []


def test_limit_on_test_db_marks_limited(pg_test, tmp_path):
    adapter = FakeQfqAdapter({
        "600519": _payload("600519", ["2024-01-02"]),
        "000001": _payload("000001", ["2024-01-02"]),
    })
    out = _run(tmp_path / "run", adapter, codes=("600519", "000001"), limit=1)
    assert out["status"] == "partial_error"
    assert out["stage"] == "limited"
    assert out["summary"]["limited"] is True
    assert len(adapter.calls) == 1


def test_cli_rejects_all_and_codes_together():
    from qstock_cli import scheduler

    rc = scheduler.main([
        "qfq-backfill", "--all", "--codes", "600519", "--end", "20261119",
    ])
    assert rc == 2


def test_cli_runs_with_injected_adapter(pg_test, tmp_path, monkeypatch, capsys):
    from qstock_cli import scheduler

    fake = FakeQfqAdapter({"600519": _payload("600519", ["2024-01-02"])})
    monkeypatch.setattr(
        "qstock_cli.qfq_backfill._default_adapter", lambda: fake
    )
    run_dir = tmp_path / "cli-run"
    rc = scheduler.main([
        "qfq-backfill", "--codes", "600519",
        "--start", "20050101", "--end", "20261119",
        "--report-dir", str(run_dir),
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["status"] == "ok"
    assert payload["summary"]["committed"] == 1


def test_cli_final_summary_includes_cleanup_logout(
    pg_test, tmp_path, monkeypatch, capsys
):
    from qstock_cli import scheduler
    from qstock_core.runtime.baostock_lease import (
        BaostockBudget,
        BaostockLease,
        current_lease_context,
    )

    monkeypatch.setenv("QSTOCK_BAOSTOCK_LOCK_DIR", str(tmp_path / "lease"))
    budget = BaostockBudget(tmp_path / "budget.json")

    class Api:
        def __init__(self):
            self.budget = budget

        def close(self):
            self.budget.record("logout")

    api = Api()
    monkeypatch.setattr(
        scheduler,
        "BaostockApi",
        SimpleNamespace(get=lambda **kwargs: api, reset_instance=api.close),
    )

    class Adapter(FakeQfqAdapter):
        def fetch_qfq_daily_result(self, stock_code, start, end):
            BaostockLease(identity=current_lease_context().identity).require(auto=True)
            self.budget.record("query", 2)
            return super().fetch_qfq_daily_result(stock_code, start, end)

        def __init__(self):
            super().__init__({"600519": _payload("600519", ["2024-01-02"])})
            self.budget = budget

    monkeypatch.setattr("qstock_cli.qfq_backfill._default_adapter", Adapter)
    run_dir = tmp_path / "cli-run"
    rc = scheduler.main([
        "qfq-backfill", "--codes", "600519",
        "--start", "20050101", "--end", "20261119",
        "--report-dir", str(run_dir),
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    summary = json.loads((run_dir / "summary.json").read_text())
    assert payload["summary"]["protocol_actions"] == 3
    assert payload["summary"]["budget_after"] == 3
    assert summary == payload["summary"]


def test_resolve_end_rejects_today_before_close():
    from qstock_cli.qfq_backfill import resolve_end

    with pytest.raises(ValueError, match="收盘后"):
        resolve_end("20261120", now=datetime(2026, 11, 20, 14, 59, tzinfo=_TZ8))


def test_resolve_end_accepts_today_at_close_and_past_date():
    from qstock_cli.qfq_backfill import resolve_end

    assert resolve_end("20261120", now=datetime(2026, 11, 20, 15, 0, tzinfo=_TZ8)) == "20261120"
    assert resolve_end("20261119", now=datetime(2026, 11, 20, 9, 30, tzinfo=_TZ8)) == "20261119"


def test_resolve_end_rejects_future_date():
    from qstock_cli.qfq_backfill import resolve_end

    with pytest.raises(ValueError, match="晚于今天"):
        resolve_end("20261121", now=datetime(2026, 11, 20, 20, 0, tzinfo=_TZ8))


def test_empty_response_is_not_committed(pg_test, tmp_path):
    adapter = FakeQfqAdapter({"600519": _payload("600519", [])})
    run_dir = tmp_path / "run"
    out = _run(run_dir, adapter, codes=("600519",))
    assert out["status"] == "error"
    assert _fetch(pg_test, "SELECT count(*) FROM stock_daily_qfq")[0][0] == 0
    assert "no_data_for_date" in (run_dir / "failures.csv").read_text()
    state = json.loads((run_dir / "stocks" / "600519" / "state.json").read_text())
    assert state["state"] == "invalid"


def test_cli_resume_rejects_run_arguments():
    from qstock_cli import scheduler

    rc = scheduler.main([
        "qfq-backfill", "--resume", "--report-dir", "/tmp/x",
        "--end", "20261119",
    ])
    assert rc == 2


def test_global_run_lock_blocks_second_run(pg_test, tmp_path):
    from qstock_cli.qfq_backfill import try_lock_qfq_run, unlock_qfq_run

    blocker = psycopg2.connect(pg_test)
    assert try_lock_qfq_run(blocker) is True
    try:
        adapter = NoCallAdapter()
        out = _run(tmp_path / "run", adapter, codes=("600519",))
        assert out["status"] == "error"
        assert out["error_kind"] == "qfq_locked"
        assert adapter.calls == []
    finally:
        unlock_qfq_run(blocker)
        blocker.close()


def test_commit_conflict_with_other_run_after_external_change(pg_test, tmp_path):
    payload = _payload("600519", ["2024-01-02"])
    assert _run(tmp_path / "run1", FakeQfqAdapter({"600519": payload}),
                codes=("600519",))["status"] == "ok"
    _exec(
        pg_test,
        "UPDATE stock_daily_qfq SET close = close + 1"
        " WHERE stock_code='600519' AND trade_date='20240102'",
    )
    second = _run(tmp_path / "run2", FakeQfqAdapter({"600519": payload}),
                  codes=("600519",))
    assert second["status"] == "error"
    assert "commit_conflict" in (tmp_path / "run2" / "failures.csv").read_text()


def test_transient_baostock_error_is_isolated_per_stock(pg_test, tmp_path):
    from qstock_core.runtime.baostock_errors import BaostockTimeout

    adapter = FakeQfqAdapter({
        "600519": BaostockTimeout("单票超时", timeout_s=60),
        "000001": _payload("000001", ["2024-01-02"]),
    })
    out = _run(tmp_path / "run", adapter, codes=("600519", "000001"))
    assert out["status"] == "partial_error", out
    assert _fetch(
        pg_test, "SELECT count(*) FROM stock_daily_qfq WHERE stock_code='000001'"
    )[0][0] == 1
    failures = (tmp_path / "run" / "failures.csv").read_text()
    assert "baostock_timeout" in failures
    requests = (tmp_path / "run" / "requests.jsonl").read_text()
    assert "baostock_timeout" in requests


def test_failed_fetch_records_actual_protocol_actions(pg_test, tmp_path):
    from qstock_core.runtime.baostock_errors import BaostockTimeout

    budget = {"total": 10}

    class BudgetedFailureAdapter(FakeQfqAdapter):
        def fetch_qfq_daily_result(self, stock_code, start, end):
            self.calls.append((stock_code, start, end))
            budget["total"] += 3
            raise BaostockTimeout("单票超时", timeout_s=60)

    run_dir = tmp_path / "run"
    out = _run(
        run_dir,
        BudgetedFailureAdapter(),
        codes=("600519",),
        budget_provider=lambda: budget,
    )
    assert out["status"] == "error"
    request = json.loads((run_dir / "requests.jsonl").read_text())
    assert request["budget_before"] == 10
    assert request["budget_after"] == 13
    assert request["protocol_actions"] == 3
    assert out["summary"]["protocol_actions"] == 3
    assert out["summary"]["budget_before"] == 10
    assert out["summary"]["budget_after"] == 13


def test_default_start_is_2012(pg_test, tmp_path):
    adapter = FakeQfqAdapter({"600519": _payload("600519", ["2024-01-02"])})
    run_dir = tmp_path / "run"
    out = run_qfq_backfill(
        codes=["600519"], end=END, report_dir=str(run_dir),
        adapters=[adapter], throttle=0, now=NOW,
    )
    assert out["status"] == "ok", out
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert manifest["start"] == "20120101"


def test_different_window_run_is_allowed_and_preserves_outside_rows(pg_test, tmp_path):
    first = _run(
        tmp_path / "run2005",
        FakeQfqAdapter({"600519": _payload("600519", ["2006-01-04", "2024-01-02"])}),
        codes=("600519",),
    )
    assert first["status"] == "ok", first

    second = run_qfq_backfill(
        codes=["600519"], start="20120101", end=END,
        report_dir=str(tmp_path / "run2012"),
        adapters=[FakeQfqAdapter({"600519": _payload("600519", ["2024-01-02"], close="11.0")})],
        throttle=0, now=NOW,
    )
    assert second["status"] == "ok", second

    rows = _fetch(
        pg_test,
        "SELECT trade_date, close FROM stock_daily_qfq"
        " WHERE stock_code='600519' ORDER BY trade_date",
    )
    assert [row[0] for row in rows] == ["20060104", "20240102"]
    assert float(rows[1][1]) == pytest.approx(11.0)
    windows = _fetch(
        pg_test,
        "SELECT window_start, window_end FROM qfq_backfill_commit"
        " WHERE stock_code='600519' ORDER BY committed_at",
    )
    assert ("20050101", "20261119") in windows
    assert ("20120101", "20261119") in windows


def test_same_window_conflict_is_not_hidden_by_newer_different_window(pg_test, tmp_path):
    first = _run(
        tmp_path / "run-a1",
        FakeQfqAdapter({
            "600519": _payload("600519", ["2006-01-04", "2024-01-02"])
        }),
        codes=("600519",),
    )
    assert first["status"] == "ok", first
    second = run_qfq_backfill(
        codes=["600519"], start="20120101", end=END,
        report_dir=str(tmp_path / "run-b"),
        adapters=[FakeQfqAdapter({
            "600519": _payload("600519", ["2024-01-02"], close="11.0")
        })],
        throttle=0, now=NOW,
    )
    assert second["status"] == "ok", second

    third = _run(
        tmp_path / "run-a2",
        FakeQfqAdapter({
            "600519": _payload(
                "600519", ["2006-01-04", "2024-01-02"], close="12.0"
            )
        }),
        codes=("600519",),
    )
    assert third["status"] == "error"
    assert "commit_conflict" in (tmp_path / "run-a2" / "failures.csv").read_text()
    rows = _fetch(
        pg_test,
        "SELECT trade_date, close FROM stock_daily_qfq"
        " WHERE stock_code='600519' ORDER BY trade_date",
    )
    assert float(rows[1][1]) == pytest.approx(11.0)

def test_manifest_freezes_fixed_throttle_as_interval_policy():
    manifest = build_manifest(
        run_id="qfq-policy", created_at=NOW, db_id="db-hash",
        start=START, end=END,
        universe=Universe(codes=("000001",), excluded=()),
        universe_mode="codes", limit=None, throttle=1.5,
        max_runtime_seconds=600, production_enabled=False,
    )

    assert manifest["schema_version"] == 2
    assert manifest["throttle_policy"]["min_ms"] == 1500
    assert manifest["throttle_policy"]["max_ms"] == 1500
    assert manifest["throttle_history"][0]["reason"] == "run_created"


def test_resume_explicitly_migrates_legacy_throttle(pg_test, tmp_path):
    report = tmp_path / "legacy"
    report.mkdir()
    legacy = build_manifest(
        run_id="qfq-legacy", created_at=NOW, db_id="db-hash",
        start="20120101", end=END,
        universe=Universe(codes=("000001", "600519"), excluded=()),
        universe_mode="codes", limit=None, throttle=1.5,
        max_runtime_seconds=600, production_enabled=False,
    )
    legacy["schema_version"] = 1
    del legacy["throttle_policy"]
    del legacy["throttle_history"]
    conn = psycopg2.connect(pg_test)
    legacy["db_identity"] = db_identity(conn)
    conn.close()
    (report / "manifest.json").write_text(json.dumps(legacy))
    adapter = FakeQfqAdapter({
        "000001": _payload("000001", ["2024-01-02"]),
        "600519": _payload("600519", ["2024-01-02"]),
    })

    out = _run(
        report, adapter, resume=True, migrate_throttle=True,
        throttle=None, start="20120101", end=None, codes=None,
    )

    assert out["status"] == "ok", out
    migrated = json.loads((report / "manifest.json").read_text())
    assert migrated["schema_version"] == 2
    assert migrated["throttle_policy"]["min_ms"] == 50
    assert migrated["throttle_policy"]["max_ms"] == 888
    assert [item["reason"] for item in migrated["throttle_history"]] == [
        "legacy_fixed", "user_approved_225",
    ]
    assert adapter.calls == [
        ("000001", "20120101", END), ("600519", "20120101", END),
    ]


def test_legacy_resume_does_not_silently_migrate(pg_test, tmp_path):
    report = tmp_path / "legacy"
    report.mkdir()
    legacy = build_manifest(
        run_id="qfq-legacy", created_at=NOW, db_id="db-hash",
        start="20120101", end=END,
        universe=Universe(codes=("000001",), excluded=()),
        universe_mode="codes", limit=None, throttle=1.5,
        max_runtime_seconds=600, production_enabled=False,
    )
    legacy["schema_version"] = 1
    del legacy["throttle_policy"]
    del legacy["throttle_history"]
    conn = psycopg2.connect(pg_test)
    legacy["db_identity"] = db_identity(conn)
    conn.close()
    (report / "manifest.json").write_text(json.dumps(legacy))
    adapter = FakeQfqAdapter({"000001": _payload("000001", ["2024-01-02"])})

    out = _run(
        report, adapter, resume=True, throttle=None, start="20120101", end=None, codes=None
    )

    assert out["status"] == "ok", out
    unchanged = json.loads((report / "manifest.json").read_text())
    assert unchanged["schema_version"] == 1
    assert "throttle_policy" not in unchanged


def test_three_connection_failures_stop_batch(pg_test, tmp_path):
    adapter = FakeQfqAdapter({
        "600000": _payload("600000", ["2024-01-02"]),
        "600001": FetchError("login failed", kind="connection"),
        "600002": FetchError("login failed", kind="connection"),
        "600003": FetchError("login failed", kind="connection"),
        "600004": _payload("600004", ["2024-01-02"]),
    })

    out = _run(
        tmp_path / "breaker", adapter,
        codes=("600000", "600001", "600002", "600003", "600004"),
    )

    assert out["status"] == "partial_error", out
    assert out["summary"]["committed"] == 1
    assert out["summary"]["stopped"] == "upstream_unreachable"
    assert out["summary"]["remaining"] == 1
    assert [call[0] for call in adapter.calls] == [
        "600000", "600001", "600002", "600003",
    ]


def test_upstream_response_resets_connection_failure_count(pg_test, tmp_path):
    invalid_payload = _payload("600002", ["2024-01-02"])
    invalid_payload["raw_rows"][0][9] = "3"
    adapter = FakeQfqAdapter({
        "600000": _payload("600000", ["2024-01-02"]),
        "600001": FetchError("login failed", kind="connection"),
        "600002": invalid_payload,
        "600003": FetchError("login failed", kind="connection"),
        "600004": FetchError("login failed", kind="connection"),
        "600005": FetchError("login failed", kind="connection"),
        "600006": _payload("600006", ["2024-01-02"]),
    })

    out = _run(
        tmp_path / "breaker-reset", adapter,
        codes=("600000", "600001", "600002", "600003", "600004", "600005", "600006"),
    )

    assert out["summary"]["stopped"] == "upstream_unreachable"
    assert [call[0] for call in adapter.calls] == [
        "600000", "600001", "600002", "600003", "600004", "600005",
    ]
    assert out["summary"]["committed"] == 1


def test_connection_breaker_is_partial_error_without_commits(pg_test, tmp_path):
    adapter = FakeQfqAdapter({
        "600000": FetchError("login failed", kind="connection"),
        "600001": FetchError("login failed", kind="connection"),
        "600002": FetchError("login failed", kind="connection"),
        "600003": _payload("600003", ["2024-01-02"]),
    })

    out = _run(
        tmp_path / "breaker-zero", adapter,
        codes=("600000", "600001", "600002", "600003"),
    )

    assert out["status"] == "partial_error", out
    assert out["summary"]["committed"] == 0
    assert out["summary"]["stopped"] == "upstream_unreachable"
    assert out["summary"]["remaining"] == 1


def test_nonconnection_error_resets_connection_failure_count(pg_test, tmp_path):
    adapter = FakeQfqAdapter({
        "600000": FetchError("login failed", kind="connection"),
        "600001": FetchError("upstream business error", kind="other"),
        "600002": FetchError("login failed", kind="connection"),
        "600003": FetchError("login failed", kind="connection"),
        "600004": _payload("600004", ["2024-01-02"]),
    })

    out = _run(
        tmp_path / "breaker-nonconnection", adapter,
        codes=("600000", "600001", "600002", "600003", "600004"),
    )

    assert out["summary"]["stopped"] is None
    assert [call[0] for call in adapter.calls] == [
        "600000", "600001", "600002", "600003", "600004",
    ]


def test_duplicate_throttle_migration_returns_structured_error(pg_test, tmp_path):
    report = tmp_path / "migrated"
    report.mkdir()
    manifest = build_manifest(
        run_id="qfq-migrated", created_at=NOW, db_id="db-hash",
        start="20120101", end=END,
        universe=Universe(codes=("000001",), excluded=()),
        universe_mode="codes", limit=None, throttle=1.5,
        max_runtime_seconds=600, production_enabled=False,
    )
    conn = psycopg2.connect(pg_test)
    manifest["db_identity"] = db_identity(conn)
    conn.close()
    (report / "manifest.json").write_text(json.dumps(manifest))

    out = _run(
        report, FakeQfqAdapter(), resume=True, migrate_throttle=True,
        throttle=None, start="20120101", end=None, codes=None,
    )

    assert out["status"] == "error"
    assert out["error_kind"] == "manifest_mismatch"


def test_negative_throttle_returns_invalid_args(pg_test, tmp_path):
    out = _run(tmp_path / "negative", FakeQfqAdapter(), throttle=-1)

    assert out["status"] == "error"
    assert out["error_kind"] == "invalid_args"


def test_empty_upstream_response_resets_connection_failure_count(pg_test, tmp_path):
    adapter = FakeQfqAdapter({
        "600000": FetchError("login failed", kind="connection"),
        "600001": _payload("600001", []),
        "600002": FetchError("login failed", kind="connection"),
        "600003": FetchError("login failed", kind="connection"),
        "600004": _payload("600004", ["2024-01-02"]),
    })

    out = _run(
        tmp_path / "breaker-empty", adapter,
        codes=("600000", "600001", "600002", "600003", "600004"),
    )

    assert out["summary"]["stopped"] is None
    assert [call[0] for call in adapter.calls] == [
        "600000", "600001", "600002", "600003", "600004",
    ]


def test_resume_after_breaker_retries_remaining_and_resets_count(pg_test, tmp_path):
    report = tmp_path / "breaker-resume"
    adapter = FakeQfqAdapter({
        "600000": _payload("600000", ["2024-01-02"]),
        "600001": FetchError("login failed", kind="connection"),
        "600002": FetchError("login failed", kind="connection"),
        "600003": FetchError("login failed", kind="connection"),
        "600004": _payload("600004", ["2024-01-02"]),
    })
    first = _run(
        report, adapter,
        codes=("600000", "600001", "600002", "600003", "600004"),
        start="20120101",
    )
    assert first["summary"]["stopped"] == "upstream_unreachable"

    adapter.responses["600001"] = _payload("600001", ["2024-01-02"])
    adapter.responses["600002"] = _payload("600002", ["2024-01-02"])
    adapter.responses["600003"] = _payload("600003", ["2024-01-02"])
    second = _run(
        report, adapter, resume=True, codes=None, throttle=None, end=None,
        start="20120101",
    )

    assert second["status"] == "ok", second
    assert second["summary"]["connection_failures"] == 0
    assert second["summary"]["committed"] == 5
