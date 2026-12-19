import hashlib
import json
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import psycopg2

from qstock_core.domain.errors import FetchError
from qstock_cli.adapters.baostock_adapter import map_qfq_rows
from qstock_cli.qfq_catchup_gate import run_incremental_acceptance as _run_incremental_acceptance
from qstock_cli.qfq_backfill import FIELDS, db_identity
from qstock_cli.qfq_restore_baseline import generate_restore_baseline
from qstock_cli.repository import replace_daily_qfq


def _run_with_derived_baseline(*, start, end, report_dir, resume=False, **kwargs):
    kwargs.pop("source_manifest", None)
    if resume:
        manifest = json.loads((Path(report_dir) / "incremental-manifest.json").read_text())
        baseline = manifest["restore_baseline"]
    else:
        baseline = str(Path(report_dir).parent / f"{Path(report_dir).name}-baseline.json")
        restore_report = None
        if kwargs.get("allow_production"):
            report = Path(report_dir).parent / "restore-report.json"
            report.write_text(json.dumps({"status": "ok", "sample_checks": {"passed": 10}}))
            restore_report = str(report)
        generated = generate_restore_baseline(
            output=baseline, restore_report=restore_report)
        assert generated["status"] == "ok", generated
        payload = json.loads(Path(baseline).read_text())
        expected_start = (
            datetime.strptime(payload["baseline_date"], "%Y%m%d") + timedelta(days=1)
        ).strftime("%Y%m%d")
        assert start == expected_start
    return _run_incremental_acceptance(
        end=end,
        report_dir=report_dir,
        restore_baseline=baseline,
        resume=resume,
        **kwargs,
    )


def _seed_catchup_qfq(dsn):
    conn = psycopg2.connect(dsn)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519", "trade_date": "20240103",
        "open": 10, "high": 11, "low": 9, "close": 10, "preclose": 9.5,
        "volume": 100, "amount": 1000, "adjustflag": 2,
        "turnover_rate": 1, "tradestatus": 1, "change_percent": 0.5, "isST": 0,
    }], "baostock")
    conn.close()


def _make_backup(dsn, path):
    tool = shutil.which("pg_dump") or "/Applications/Postgres.app/Contents/Versions/18/bin/pg_dump"
    subprocess.run(
        [tool, dsn, "--format=custom", f"--file={path}"],
        check=True, capture_output=True,
    )


class _IncrementalAdapter:
    name = "baostock"

    def __init__(self):
        self.raw_calls = []
        self.event_calls = []
        self.factor_calls = []
        self.init_calls = []

    def fetch_astock_daily(self, trade_date):
        self.raw_calls.append(trade_date)
        return [{
            "stock_code": code, "trade_date": trade_date,
            "open": 20, "high": 21, "low": 19, "close": 20, "preclose": 10,
            "volume": 1000, "amount": 2000, "turnover_rate": 1,
            "tradestatus": 1, "change_percent": 100, "source": "baostock",
        } for code in ("600519", "000603")]

    def fetch_qfq_daily_events(self, trade_date):
        self.event_calls.append(trade_date)
        return []

    def fetch_qfq_factor_history(self, stock_code, start, end):
        self.factor_calls.append((stock_code, start, end))
        return []

    def fetch_daily(self, stock_code, start, end, adj="none"):
        return []

    def fetch_qfq_daily(self, stock_code, start, end):
        self.init_calls.append((stock_code, start, end))
        return [{
            "stock_code": stock_code, "trade_date": end,
            "open": 20, "high": 21, "low": 19, "close": 20, "preclose": 10,
            "volume": 1000, "amount": 2000, "adjustflag": 2,
            "turnover_rate": 1, "tradestatus": 1, "change_percent": 100, "isST": 0,
        }]


def test_incremental_appends_existing_and_initializes_new_listing_once(pg_test, tmp_path):
    conn = psycopg2.connect(pg_test)
    rows = [{
        "stock_code": "600519", "trade_date": day,
        "open": 10, "high": 11, "low": 9, "close": 10, "preclose": 9.5,
        "volume": 100, "amount": 1000, "adjustflag": 2,
        "turnover_rate": 1, "tradestatus": 1, "change_percent": 0.5, "isST": 0,
    } for day in ("20240102", "20240103")]
    replace_daily_qfq(conn, "600519", "20240101", "20240103", rows, "baostock")
    conn.close()
    adapter = _IncrementalAdapter()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)

    result = _run_with_derived_baseline(
        start="20240104", end="20240104",
        report_dir=str(tmp_path / "acceptance"),
        backup_path=str(backup),
        prerequisites_ok=True,
        adapters=[adapter],
        codes=["600519", "000603"],
    )

    assert result["status"] == "ok", result
    assert result["appended"] == 1
    assert result["new_initialized"] == 1
    assert result["requests"] == 3
    assert adapter.raw_calls == ["20240104"]
    assert adapter.event_calls == ["20240104"]
    assert adapter.factor_calls == []
    assert adapter.init_calls == [("000603", "20240104", "20240104")]
    summary = json.loads((tmp_path / "acceptance" / "incremental-summary.json").read_text())
    assert summary["days"][0]["status"] == "ok"


class _EventIncrementalAdapter(_IncrementalAdapter):
    def fetch_qfq_daily_events(self, trade_date):
        self.event_calls.append(trade_date)
        return [{"stock_code": "600519", "ex_date": trade_date}]

    def fetch_qfq_factor_history(self, stock_code, start, end):
        self.factor_calls.append((stock_code, start, end))
        return [
            {"stock_code": stock_code, "ex_date": "20240101", "foreAdjustFactor": "0.25"},
            {"stock_code": stock_code, "ex_date": "20240104", "foreAdjustFactor": "1"},
        ]

    def fetch_qfq_daily_result(self, stock_code, start, end):
        raw_rows = []
        for day, open_, high, low, close, preclose in (
            ("2024-01-02", "2.5", "2.75", "2.25", "2.5", "2.375"),
            ("2024-01-03", "2.5", "2.75", "2.25", "2.5", "2.375"),
            ("2024-01-04", "20", "21", "19", "20", "10"),
        ):
            raw_rows.append([
                day, "sh.600519", open_, high, low, close, preclose,
                "1000", "200000", "2", "1", "1", "0.5", "0",
            ])
        return {
            "fields": list(FIELDS), "raw_rows": raw_rows,
            "rows": map_qfq_rows(list(FIELDS), raw_rows), "pages": 1,
        }


def test_incremental_event_is_applied_and_reconciled_exactly_once(pg_test, tmp_path):
    conn = psycopg2.connect(pg_test)
    rows = [{
        "stock_code": "600519", "trade_date": day,
        "open": 10, "high": 11, "low": 9, "close": 10, "preclose": 9.5,
        "volume": 100, "amount": 1000, "adjustflag": 2,
        "turnover_rate": 1, "tradestatus": 1, "change_percent": 0.5, "isST": 0,
    } for day in ("20240102", "20240103")]
    replace_daily_qfq(conn, "600519", "20240101", "20240103", rows, "baostock")
    conn.close()
    adapter = _EventIncrementalAdapter()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)

    result = _run_with_derived_baseline(
        start="20240104", end="20240104",
        report_dir=str(tmp_path / "acceptance"), backup_path=str(backup),
        prerequisites_ok=True, adapters=[adapter], codes=["600519"],
    )

    assert result["status"] == "ok", (result, adapter.factor_calls)
    assert result["applied_events"] == 1
    assert result["requests"] == 4
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT close FROM stock_daily_qfq WHERE stock_code='600519' AND trade_date='20240102'")
        assert cur.fetchone()[0] == 2.5
        cur.execute("SELECT count(*) FROM stock_qfq_event WHERE stock_code='600519' AND ex_date='20240104'")
        assert cur.fetchone()[0] == 1
    conn.close()

    from qstock_cli.tools_daily import append_daily_qfq
    repeated = append_daily_qfq("600519", "20240104", adapters=[adapter])
    assert repeated["event_applied"] is False


def test_incremental_requires_green_prerequisites_before_any_request(pg_test, tmp_path):
    _seed_catchup_qfq(pg_test)
    adapter = _IncrementalAdapter()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)

    result = _run_with_derived_baseline(
        start="20240104", end="20240104",
        report_dir=str(tmp_path / "acceptance"), backup_path=str(backup),
        prerequisites_ok=False, adapters=[adapter], codes=["600519"],
    )

    assert result["status"] == "error"
    assert result["error_kind"] == "prerequisites_failed"
    assert result["requests"] == 0
    assert adapter.raw_calls == []
    assert adapter.event_calls == []


def test_incremental_production_requires_explicit_write_enable(
    pg_test, tmp_path, monkeypatch
):
    _seed_catchup_qfq(pg_test)
    adapter = _IncrementalAdapter()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    monkeypatch.setattr(
        "qstock_cli.qfq_catchup_gate.database_name", lambda conn: "qstock_prod"
    )
    monkeypatch.delenv("QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION", raising=False)

    result = _run_with_derived_baseline(
        start="20240104", end="20240104",
        report_dir=str(tmp_path / "acceptance"), backup_path=str(backup),
        prerequisites_ok=True, adapters=[adapter], allow_production=True,
    )

    assert result["status"] == "error"
    assert result["error_kind"] == "production_write_disabled"
    assert result["requests"] == 0
    assert adapter.raw_calls == []
    assert adapter.event_calls == []


def test_incremental_production_requires_fixed_catchup_entry(pg_test, tmp_path, monkeypatch):
    _seed_catchup_qfq(pg_test)
    adapter = _IncrementalAdapter()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    monkeypatch.setattr(
        "qstock_cli.qfq_catchup_gate.database_name", lambda conn: "qstock_prod"
    )
    monkeypatch.setenv("QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION", "true")

    result = _run_with_derived_baseline(
        start="20240104", end="20240104",
        report_dir=str(tmp_path / "acceptance"), backup_path=str(backup),
        prerequisites_ok=True, adapters=[adapter],
    )

    assert result["status"] == "error"
    assert result["error_kind"] == "production_entry_required"
    assert result["error"] == "生产追赶必须经 qstock-scheduler qfq-catchup 显式授权"
    assert result["requests"] == 0


def test_incremental_production_runs_with_explicit_write_enable(
    pg_test, tmp_path, monkeypatch
):
    _seed_catchup_qfq(pg_test)
    adapter = _IncrementalAdapter()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    monkeypatch.setattr(
        "qstock_cli.qfq_catchup_gate.database_name", lambda conn: "qstock_prod"
    )
    monkeypatch.setenv("QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION", "true")

    result = _run_with_derived_baseline(
        start="20240104", end="20240104",
        report_dir=str(tmp_path / "acceptance"), backup_path=str(backup),
        prerequisites_ok=True, adapters=[adapter], codes=["600519"],
        allow_production=True,
    )

    assert result["status"] == "ok", result
    assert result["appended"] == 1


def test_catchup_cli_reuses_incremental_core_with_production_gate(
    tmp_path, monkeypatch, capsys
):
    from qstock_cli import scheduler

    calls = {}

    def caught_up(**kwargs):
        calls.update(kwargs)
        return {"status": "ok", "stage": "incremental", "appended": 1}

    monkeypatch.setattr(scheduler, "run_incremental_acceptance", caught_up)

    rc = scheduler.main([
        "qfq-catchup", "--end", "20261211",
        "--report-dir", str(tmp_path / "catchup"), "--backup", "backup",
        "--restore-baseline", "restore-baseline.json",
        "--max-runtime-seconds", "3600", "--resume",
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["job"] == "qfq-catchup"
    assert payload["appended"] == 1
    assert calls == {
        "end": "20261211",
        "report_dir": str(tmp_path / "catchup"),
        "backup_path": "backup",
        "restore_baseline": "restore-baseline.json",
        "prerequisites_ok": True,
        "max_runtime_seconds": 3600,
        "allow_production": True,
        "resume": True,
    }


def test_incremental_stops_after_three_connection_failures(pg_test, tmp_path):
    class FailingAdapter(_IncrementalAdapter):
        def fetch_astock_daily(self, trade_date):
            self.raw_calls.append(trade_date)
            raise FetchError("connection failed", kind="connection")

    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519", "trade_date": "20240103",
        "open": 10, "high": 11, "low": 9, "close": 10, "preclose": 9.5,
        "volume": 100, "amount": 1000, "adjustflag": 2,
        "turnover_rate": 1, "tradestatus": 1, "change_percent": 0.5, "isST": 0,
    }], "baostock")
    conn.close()
    adapter = FailingAdapter()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)

    result = _run_with_derived_baseline(
        start="20240104", end="20240108", report_dir=str(tmp_path / "acceptance"),
        backup_path=str(backup), prerequisites_ok=True, adapters=[adapter],
        codes=["600519"],
    )

    assert result["status"] == "partial_error"
    summary = json.loads((tmp_path / "acceptance" / "incremental-summary.json").read_text())
    assert summary["stopped"] == "upstream_unreachable"
    assert summary["requests"] == 9
    assert len(adapter.raw_calls) == 9


def test_incremental_rejects_empty_universe_response(pg_test, tmp_path):
    class EmptyAdapter(_IncrementalAdapter):
        def fetch_astock_daily(self, trade_date):
            return []

    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519", "trade_date": "20240103",
        "open": 10, "high": 11, "low": 9, "close": 10, "preclose": 9.5,
        "volume": 100, "amount": 1000, "adjustflag": 2,
        "turnover_rate": 1, "tradestatus": 1, "change_percent": 0.5, "isST": 0,
    }], "baostock")
    conn.close()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)

    result = _run_with_derived_baseline(
        start="20240104", end="20240104", report_dir=str(tmp_path / "acceptance"),
        backup_path=str(backup), prerequisites_ok=True,
        adapters=[EmptyAdapter()], codes=["600519"],
    )

    assert result["status"] == "partial_error"
    assert result["appended"] == 0
    summary = json.loads((tmp_path / "acceptance" / "incremental-summary.json").read_text())
    assert summary["failures"][0]["error_kind"] == "no_data_for_date"

def test_incremental_resume_skips_successful_days_and_retries_failed_day(
    pg_test, tmp_path
):
    class FailSecondDayAdapter(_IncrementalAdapter):
        fail = True

        def fetch_astock_daily(self, trade_date):
            if trade_date == "20240105" and self.fail:
                raise FetchError("temporary failure", kind="other")
            return super().fetch_astock_daily(trade_date)

    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519", "trade_date": "20240103",
        "open": 10, "high": 11, "low": 9, "close": 10, "preclose": 9.5,
        "volume": 100, "amount": 1000, "adjustflag": 2,
        "turnover_rate": 1, "tradestatus": 1, "change_percent": 0.5, "isST": 0,
    }], "baostock")
    conn.close()
    adapter = FailSecondDayAdapter()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    report_dir = str(tmp_path / "acceptance")

    first = _run_with_derived_baseline(
        start="20240104", end="20240105", report_dir=report_dir,
        backup_path=str(backup), prerequisites_ok=True,
        adapters=[adapter], codes=["600519"],
    )
    assert first["status"] == "partial_error"

    manifest = json.loads((Path(report_dir) / "incremental-manifest.json").read_text())
    baseline = Path(manifest["restore_baseline"])
    original_baseline = baseline.read_bytes()
    baseline.write_text(json.dumps({"status": "tampered"}))
    rejected = _run_with_derived_baseline(
        start="20240104", end="20240105", report_dir=report_dir,
        backup_path=str(backup), prerequisites_ok=True,
        adapters=[adapter], codes=["600519"], resume=True,
    )
    assert rejected["status"] == "error"
    assert rejected["error_kind"] == "resume_manifest_mismatch"
    assert rejected["requests"] == 0
    baseline.write_bytes(original_baseline)

    manifest["start"] = "20240101"
    (Path(report_dir) / "incremental-manifest.json").write_text(json.dumps(manifest))
    rejected = _run_with_derived_baseline(
        start="20240104", end="20240105", report_dir=report_dir,
        backup_path=str(backup), prerequisites_ok=True,
        adapters=[adapter], codes=["600519"], resume=True,
    )
    assert rejected["status"] == "error"
    assert rejected["error_kind"] == "resume_manifest_mismatch"
    assert rejected["requests"] == 0
    manifest["start"] = "20240104"
    (Path(report_dir) / "incremental-manifest.json").write_text(json.dumps(manifest))

    adapter.fail = False
    adapter.raw_calls = []
    resumed = _run_with_derived_baseline(
        start="20240104", end="20240105", report_dir=report_dir,
        backup_path=str(backup), prerequisites_ok=True,
        adapters=[adapter], codes=["600519"], resume=True,
    )

    assert resumed["status"] == "ok", resumed
    assert adapter.raw_calls == ["20240105"]
    summary = json.loads((tmp_path / "acceptance" / "incremental-summary.json").read_text())
    assert summary["skipped_days"] == 1
    assert summary["failures"] == []
    assert [day["trade_date"] for day in summary["days"]] == ["20240104", "20240105"]

    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("DELETE FROM stock_daily_raw WHERE trade_date='20240104'")
        cur.execute("DELETE FROM stock_daily_qfq WHERE trade_date='20240104'")
    conn.commit()
    conn.close()
    adapter.raw_calls = []
    rejected = _run_with_derived_baseline(
        start="20240104", end="20240105", report_dir=report_dir,
        backup_path=str(backup), prerequisites_ok=True,
        adapters=[adapter], codes=["600519"], resume=True,
    )
    assert rejected["status"] == "error"
    assert rejected["error_kind"] == "resume_state_conflict"
    assert rejected["requests"] == 0
    assert adapter.raw_calls == []


def test_incremental_resume_rejects_backfill_before_processed_event(pg_test, tmp_path):
    conn = psycopg2.connect(pg_test)
    rows = [{
        "stock_code": "600519", "trade_date": day,
        "open": 10, "high": 11, "low": 9, "close": 10, "preclose": 9.5,
        "volume": 100, "amount": 1000, "adjustflag": 2,
        "turnover_rate": 1, "tradestatus": 1, "change_percent": 0.5, "isST": 0,
    } for day in ("20240102", "20240103", "20240105")]
    replace_daily_qfq(conn, "600519", "20240101", "20240103", rows[:2], "baostock")
    baseline = tmp_path / "restore-baseline.json"
    assert generate_restore_baseline(output=str(baseline))["status"] == "ok"
    replace_daily_qfq(conn, "600519", "20240101", "20240105", rows, "baostock")
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high, low, close,"
            " preclose, volume, amount, turnover_rate, tradestatus, change_percent, source)"
            " VALUES ('600519', '20240105', 20, 21, 19, 20, 10, 1000, 2000, 1, 1, 100,"
            " 'baostock')"
        )
        cur.execute(
            "INSERT INTO stock_qfq_event"
            " (stock_code, ex_date, fore_latest, event_factor, source)"
            " VALUES ('600519', '20240105', 0.25, 2, 'baostock')"
        )
    conn.commit()
    restored_db_identity = db_identity(conn)
    conn.close()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    report_dir = tmp_path / "acceptance"
    report_dir.mkdir()
    (report_dir / "incremental-manifest.json").write_text(json.dumps({
        "start": "20240104",
        "end": "20240105",
        "backup_path": str(backup),
        "restore_baseline": str(baseline),
        "restore_baseline_sha256": hashlib.sha256(baseline.read_bytes()).hexdigest(),
        "db_identity": restored_db_identity,
        "baseline_date": "20240103",
        "initial_universe": ["600519"],
        "new_stock_codes": [],
        "codes": ["600519"],
    }))
    (report_dir / "incremental-summary.json").write_text(json.dumps({
        "days": [
            {"trade_date": "20240104", "status": "partial_error", "failures": [{}]},
            {"trade_date": "20240105", "status": "ok", "failures": []},
        ],
    }))
    adapter = _IncrementalAdapter()

    result = _run_with_derived_baseline(
        start="20240104", end="20240105", report_dir=str(report_dir),
        backup_path=str(backup), prerequisites_ok=True,
        adapters=[adapter], codes=["600519"], resume=True,
    )

    assert result["status"] == "partial_error", result
    summary = json.loads((report_dir / "incremental-summary.json").read_text())
    assert summary["skipped_days"] == 1
    assert summary["days"][1]["resumed_skip"] is True
    failure = summary["days"][0]["failures"][0]
    assert failure["result"]["error_kind"] == "backfill_after_processed_event"
    assert failure["result"]["rows_upserted"] == 0
    assert "qfq-refresh" in failure["result"]["error"]
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM stock_daily_qfq"
            " WHERE stock_code='600519' AND trade_date='20240104'"
        )
        assert cur.fetchone()[0] == 0
    conn.close()


def test_incremental_runtime_limit_marks_partial_day_as_failed(
    pg_test, tmp_path, monkeypatch
):
    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519", "trade_date": "20240103",
        "open": 10, "high": 11, "low": 9, "close": 10, "preclose": 9.5,
        "volume": 100, "amount": 1000, "adjustflag": 2,
        "turnover_rate": 1, "tradestatus": 1, "change_percent": 0.5, "isST": 0,
    }], "baostock")
    conn.close()
    adapter = _IncrementalAdapter()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    monkeypatch.setattr(
        "qstock_cli.qfq_incremental.time.monotonic", iter([0, 0, 100]).__next__
    )

    result = _run_with_derived_baseline(
        start="20240104", end="20240104", report_dir=str(tmp_path / "acceptance"),
        backup_path=str(backup), prerequisites_ok=True,
        adapters=[adapter], codes=["600519"], max_runtime_seconds=1,
    )

    assert result["status"] == "partial_error"
    summary = json.loads((tmp_path / "acceptance" / "incremental-summary.json").read_text())
    assert summary["stopped"] == "runtime"
    assert summary["days"][0]["status"] == "partial_error"
    assert summary["days"][0]["failures"][0]["error_kind"] == "runtime"


def test_incremental_runtime_limit_stops_before_first_request(pg_test, tmp_path):
    _seed_catchup_qfq(pg_test)
    adapter = _IncrementalAdapter()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)

    result = _run_with_derived_baseline(
        start="20240104", end="20240104", report_dir=str(tmp_path / "acceptance"),
        backup_path=str(backup), prerequisites_ok=True,
        adapters=[adapter], codes=["600519"], max_runtime_seconds=0,
    )

    assert result["status"] == "partial_error"
    summary = json.loads((tmp_path / "acceptance" / "incremental-summary.json").read_text())
    assert summary["stopped"] == "runtime"
    assert summary["requests"] == 0
    assert adapter.raw_calls == []


def test_incremental_accepts_upstream_confirmed_stock_absence(pg_test, tmp_path):
    class MissingAdapter(_IncrementalAdapter):
        def fetch_astock_daily(self, trade_date):
            return [row for row in super().fetch_astock_daily(trade_date) if row["stock_code"] == "600519"]

        def fetch_daily(self, stock_code, start, end, adj="none"):
            return []

    conn = psycopg2.connect(pg_test)
    rows = [{
        "stock_code": "600519", "trade_date": "20240103",
        "open": 10, "high": 11, "low": 9, "close": 10, "preclose": 9.5,
        "volume": 100, "amount": 1000, "adjustflag": 2,
        "turnover_rate": 1, "tradestatus": 1, "change_percent": 0.5, "isST": 0,
    }, {
        "stock_code": "000001", "trade_date": "20240103",
        "open": 10, "high": 11, "low": 9, "close": 10, "preclose": 9.5,
        "volume": 100, "amount": 1000, "adjustflag": 2,
        "turnover_rate": 1, "tradestatus": 1, "change_percent": 0.5, "isST": 0,
    }]
    replace_daily_qfq(conn, "600519", "20240101", "20240103", rows[:1], "baostock")
    replace_daily_qfq(conn, "000001", "20240101", "20240103", rows[1:], "baostock")
    conn.close()
    adapter = MissingAdapter()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)

    result = _run_with_derived_baseline(
        start="20240104", end="20240104", report_dir=str(tmp_path / "acceptance"),
        backup_path=str(backup), prerequisites_ok=True,
        adapters=[adapter], codes=["600519", "000001"],
    )

    assert result["status"] == "ok", result
    assert result["appended"] == 1
    assert result["requests"] == 3
    summary = json.loads((tmp_path / "acceptance" / "incremental-summary.json").read_text())
    assert summary["days"][0]["expected_absent"] == ["000001"]
