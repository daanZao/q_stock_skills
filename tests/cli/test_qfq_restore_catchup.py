import json
import shutil
import subprocess

import psycopg2
import pytest

from qstock_cli import scheduler
from qstock_core.domain.errors import FetchError
from qstock_cli.qfq_backfill import business_hash
from qstock_cli.qfq_restore_baseline import generate_restore_baseline
from qstock_cli.repository import insert_qfq_commit, replace_daily_qfq
from qstock_core.read_model.repository import select_qfq_business_rows


class _RestoreCatchupAdapter:
    name = "baostock"

    def __init__(self):
        self.init_calls = []
        self.raw_calls = []

    def fetch_astock_daily(self, trade_date):
        self.raw_calls.append(trade_date)
        return [{
            "stock_code": code,
            "trade_date": trade_date,
            "open": 20,
            "high": 21,
            "low": 19,
            "close": 20,
            "preclose": 10,
            "volume": 1000,
            "amount": 2000,
            "turnover_rate": 1,
            "tradestatus": 1,
            "change_percent": 100,
            "source": "baostock",
        } for code in ("600519", "000603")]

    def fetch_qfq_daily_events(self, trade_date):
        return []

    def fetch_qfq_factor_history(self, stock_code, start, end):
        return []

    def fetch_daily(self, stock_code, start, end, adj="none"):
        return []

    def fetch_qfq_daily(self, stock_code, start, end):
        self.init_calls.append((stock_code, start, end))
        return [{
            "stock_code": stock_code,
            "trade_date": end,
            "open": 20,
            "high": 21,
            "low": 19,
            "close": 20,
            "preclose": 10,
            "volume": 1000,
            "amount": 2000,
            "adjustflag": 2,
            "turnover_rate": 1,
            "tradestatus": 1,
            "change_percent": 100,
            "isST": 0,
        }]


def _make_backup(dsn, path):
    tool = shutil.which("pg_dump") or "/Applications/Postgres.app/Contents/Versions/18/bin/pg_dump"
    subprocess.run(
        [tool, dsn, "--format=custom", f"--file={path}"],
        check=True,
        capture_output=True,
    )

def _seed_stock(conn, code, day):
    replace_daily_qfq(conn, code, "20240101", day, [{
        "stock_code": code,
        "trade_date": day,
        "open": 10,
        "high": 11,
        "low": 9,
        "close": 10,
        "preclose": 9.5,
        "volume": 100,
        "amount": 1000,
        "adjustflag": 2,
        "turnover_rate": 1,
        "tradestatus": 1,
        "change_percent": 0.5,
        "isST": 0,
    }], "baostock")


def _record_verified_lag(conn, code="000001"):
    rows = select_qfq_business_rows(conn, code, "20240101", "20240103")
    with conn.cursor() as cur:
        insert_qfq_commit(
            cur,
            run_id=f"refresh-{code}",
            stock_code=code,
            target_hash=business_hash(rows),
            pre_hash=None,
            rows=len(rows),
            first_date=rows[0]["trade_date"],
            last_date=rows[-1]["trade_date"],
            anchor_date=rows[-1]["trade_date"],
            window_start="20240101",
            window_end="20240103",
        )


def _run_catchup_cli(monkeypatch, capsys, adapter, *args):
    monkeypatch.setattr(
        "qstock_cli.qfq_catchup_gate.default_qfq_event_adapters",
        lambda: [adapter],
    )
    rc = scheduler.main(list(args))
    return rc, json.loads(capsys.readouterr().out)


def test_catchup_cli_derives_window_and_limits_new_stock_to_window(
    pg_test, tmp_path, monkeypatch, capsys
):
    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519",
        "trade_date": "20240103",
        "open": 10,
        "high": 11,
        "low": 9,
        "close": 10,
        "preclose": 9.5,
        "volume": 100,
        "amount": 1000,
        "adjustflag": 2,
        "turnover_rate": 1,
        "tradestatus": 1,
        "change_percent": 0.5,
        "isST": 0,
    }], "baostock")
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high, low, close,"
            " preclose, volume, amount, turnover_rate, tradestatus, change_percent, source)"
            " VALUES ('600519', '20240103', 10, 11, 9, 10, 9.5, 100, 1000, 1, 1, 0.5,"
            " 'baostock')"
        )
        cur.execute(
            "INSERT INTO stock_qfq_event"
            " (stock_code, ex_date, fore_latest, event_factor, source)"
            " VALUES ('600519', '20240102', 0.5, 2, 'baostock')"
        )
    conn.commit()
    conn.close()
    baseline = tmp_path / "restore-baseline.json"
    assert scheduler.main(["qfq-restore-baseline", "--output", str(baseline)]) == 0
    capsys.readouterr()
    adapter = _RestoreCatchupAdapter()
    monkeypatch.setattr(
        "qstock_cli.qfq_catchup_gate.default_qfq_event_adapters",
        lambda: [adapter],
    )
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    report_dir = tmp_path / "catchup"

    rc = scheduler.main([
        "qfq-catchup",
        "--end", "20240104",
        "--report-dir", str(report_dir),
        "--backup", str(backup),
        "--restore-baseline", str(baseline),
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 0, payload
    assert payload["status"] == "ok"
    assert payload["appended"] == 1
    assert payload["new_initialized"] == 1
    assert adapter.init_calls == [("000603", "20240104", "20240104")]
    manifest = json.loads((report_dir / "incremental-manifest.json").read_text())
    assert manifest["start"] == "20240104"
    assert manifest["end"] == "20240104"
    assert manifest["restore_baseline"] == str(baseline)
    assert manifest["new_stock_codes"] == ["000603"]


def test_catchup_accepts_verified_lag_and_preserves_expected_absent_probe(
    pg_test, tmp_path, monkeypatch, capsys
):
    conn = psycopg2.connect(pg_test)
    _seed_stock(conn, "600519", "20240103")
    _seed_stock(conn, "000001", "20240102")
    _record_verified_lag(conn)
    conn.commit()
    conn.close()
    baseline = tmp_path / "restore-baseline.json"
    assert generate_restore_baseline(output=str(baseline))["status"] == "ok"
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    adapter = _RestoreCatchupAdapter()

    rc, payload = _run_catchup_cli(
        monkeypatch,
        capsys,
        adapter,
        "qfq-catchup",
        "--end", "20240104",
        "--report-dir", str(tmp_path / "catchup"),
        "--backup", str(backup),
        "--restore-baseline", str(baseline),
    )

    assert rc == 0, payload
    manifest = json.loads((tmp_path / "catchup" / "incremental-manifest.json").read_text())
    assert manifest["start"] == "20240104"
    summary = json.loads((tmp_path / "catchup" / "incremental-summary.json").read_text())
    assert summary["days"][0]["expected_absent"] == ["000001"]
    assert payload["watermark_lags"][0]["stock_code"] == "000001"
    assert summary["watermark_lags"][0]["stock_code"] == "000001"
    tampered = json.loads(baseline.read_text())
    tampered["watermark_lags"][0]["run_id"] = "forged-resume"
    baseline.write_text(json.dumps(tampered))
    rc, resume_payload = _run_catchup_cli(
        monkeypatch,
        capsys,
        adapter,
        "qfq-catchup",
        "--end", "20240104",
        "--report-dir", str(tmp_path / "catchup"),
        "--backup", str(backup),
        "--restore-baseline", str(baseline),
        "--resume",
    )
    assert rc == 1
    assert resume_payload["error_kind"] == "resume_manifest_mismatch"
    assert resume_payload["requests"] == 0
    assert adapter.raw_calls == ["20240104"]
    assert adapter.raw_calls == ["20240104"]


@pytest.mark.parametrize("tamper", ["run_id", "schema_version"])
def test_catchup_rejects_tampered_verified_lag_before_upstream(
    pg_test, tmp_path, monkeypatch, capsys, tamper
):
    conn = psycopg2.connect(pg_test)
    _seed_stock(conn, "600519", "20240103")
    _seed_stock(conn, "000001", "20240102")
    _record_verified_lag(conn)
    conn.commit()
    conn.close()
    baseline = tmp_path / "restore-baseline.json"
    assert generate_restore_baseline(output=str(baseline))["status"] == "ok"
    stored = json.loads(baseline.read_text())
    if tamper == "run_id":
        stored["watermark_lags"][0]["run_id"] = "forged"
    else:
        stored["schema_version"] = 1
    baseline.write_text(json.dumps(stored))
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    adapter = _RestoreCatchupAdapter()

    rc, payload = _run_catchup_cli(
        monkeypatch,
        capsys,
        adapter,
        "qfq-catchup",
        "--end", "20240104",
        "--report-dir", str(tmp_path / "catchup"),
        "--backup", str(backup),
        "--restore-baseline", str(baseline),
    )

    assert rc == 1
    expected_error = (
        "restore_baseline_mismatch" if tamper == "run_id"
        else "restore_baseline_version_unsupported"
    )
    assert payload["error_kind"] == expected_error
    assert payload["requests"] == 0
    assert adapter.raw_calls == []
    assert adapter.init_calls == []


def test_catchup_rejects_tampered_baseline_before_upstream(
    pg_test, tmp_path, monkeypatch, capsys
):
    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519",
        "trade_date": "20240103",
        "open": 10,
        "high": 11,
        "low": 9,
        "close": 10,
        "preclose": 9.5,
        "volume": 100,
        "amount": 1000,
        "adjustflag": 2,
        "turnover_rate": 1,
        "tradestatus": 1,
        "change_percent": 0.5,
        "isST": 0,
    }], "baostock")
    conn.close()
    baseline = tmp_path / "restore-baseline.json"
    assert generate_restore_baseline(output=str(baseline))["status"] == "ok"
    payload = json.loads(baseline.read_text())
    payload["tables"]["qfq"]["rows"] = 2
    baseline.write_text(json.dumps(payload))
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    adapter = _RestoreCatchupAdapter()

    rc, payload = _run_catchup_cli(
        monkeypatch,
        capsys,
        adapter,
        "qfq-catchup",
        "--end", "20240104",
        "--report-dir", str(tmp_path / "catchup"),
        "--backup", str(backup),
        "--restore-baseline", str(baseline),
    )

    assert rc == 1
    assert payload["status"] == "error"
    assert payload["error_kind"] == "restore_baseline_mismatch"
    assert payload["requests"] == 0
    assert adapter.init_calls == []


def test_catchup_does_not_report_complete_with_unresolved_pending(
    pg_test, tmp_path, monkeypatch, capsys
):
    class PendingAdapter(_RestoreCatchupAdapter):
        def fetch_qfq_daily_events(self, trade_date):
            if trade_date == "20240103":
                raise FetchError("event history unavailable", kind="connection")
            return []

    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519",
        "trade_date": "20240103",
        "open": 10,
        "high": 11,
        "low": 9,
        "close": 10,
        "preclose": 9.5,
        "volume": 100,
        "amount": 1000,
        "adjustflag": 2,
        "turnover_rate": 1,
        "tradestatus": 1,
        "change_percent": 0.5,
        "isST": 0,
        "adjustment_status": "factor_unverified",
    }], "baostock")
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE stock_daily_qfq SET adjustment_status='factor_unverified'"
            " WHERE stock_code='600519' AND trade_date='20240103'"
        )
    conn.commit()
    conn.close()
    baseline = tmp_path / "restore-baseline.json"
    assert generate_restore_baseline(output=str(baseline))["status"] == "ok"
    assert json.loads(baseline.read_text())["pending"] == [{
        "stock_code": "600519",
        "event_date": "20240103",
        "reason": "factor_unverified",
    }]
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)

    rc, payload = _run_catchup_cli(
        monkeypatch,
        capsys,
        PendingAdapter(),
        "qfq-catchup",
        "--end", "20240104",
        "--report-dir", str(tmp_path / "catchup"),
        "--backup", str(backup),
        "--restore-baseline", str(baseline),
    )

    assert rc == 1
    assert payload["status"] == "partial_error", payload
    summary = json.loads((tmp_path / "catchup" / "incremental-summary.json").read_text())
    assert any(
        failure.get("error_kind") == "pending_unresolved"
        for failure in summary["failures"]
    )


def test_catchup_rejects_changed_restore_report_before_upstream(
    pg_test, tmp_path, monkeypatch, capsys
):
    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519",
        "trade_date": "20240103",
        "open": 10,
        "high": 11,
        "low": 9,
        "close": 10,
        "preclose": 9.5,
        "volume": 100,
        "amount": 1000,
        "adjustflag": 2,
        "turnover_rate": 1,
        "tradestatus": 1,
        "change_percent": 0.5,
        "isST": 0,
    }], "baostock")
    conn.close()
    report = tmp_path / "restore-report.json"
    report.write_text(json.dumps({"status": "ok", "sample_checks": {"passed": 10}}))
    baseline = tmp_path / "restore-baseline.json"
    assert generate_restore_baseline(
        output=str(baseline), restore_report=str(report))["status"] == "ok"
    report.write_text(json.dumps({"status": "ok", "sample_checks": {"passed": 9}}))
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    adapter = _RestoreCatchupAdapter()

    rc, payload = _run_catchup_cli(
        monkeypatch,
        capsys,
        adapter,
        "qfq-catchup",
        "--end", "20240104",
        "--report-dir", str(tmp_path / "catchup"),
        "--backup", str(backup),
        "--restore-baseline", str(baseline),
    )

    assert rc == 1
    assert payload["status"] == "error"
    assert payload["error_kind"] == "restore_source_mismatch"
    assert payload["requests"] == 0
    assert adapter.init_calls == []


def test_catchup_cli_rejects_legacy_parameters_with_migration_hint(tmp_path, capsys):
    rc = scheduler.main([
        "qfq-catchup",
        "--start", "20240104",
        "--end", "20240105",
        "--report-dir", str(tmp_path / "catchup"),
        "--backup", "backup.dump",
        "--acceptance-report", "acceptance",
        "--source-manifest", "source.json",
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["error_kind"] == "legacy_baseline_migration_required"
    assert "qfq-restore-baseline" in payload["error"]


def test_catchup_production_rejects_baseline_without_source(
    pg_test, tmp_path, monkeypatch, capsys
):
    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519",
        "trade_date": "20240103",
        "open": 10,
        "high": 11,
        "low": 9,
        "close": 10,
        "preclose": 9.5,
        "volume": 100,
        "amount": 1000,
        "adjustflag": 2,
        "turnover_rate": 1,
        "tradestatus": 1,
        "change_percent": 0.5,
        "isST": 0,
    }], "baostock")
    conn.close()
    baseline = tmp_path / "restore-baseline.json"
    assert generate_restore_baseline(output=str(baseline))["status"] == "ok"
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    monkeypatch.setattr(
        "qstock_cli.qfq_catchup_gate.database_name", lambda conn: "qstock_prod"
    )
    monkeypatch.setenv("QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION", "true")

    rc, payload = _run_catchup_cli(
        monkeypatch,
        capsys,
        _RestoreCatchupAdapter(),
        "qfq-catchup",
        "--end", "20240104",
        "--report-dir", str(tmp_path / "catchup"),
        "--backup", str(backup),
        "--restore-baseline", str(baseline),
    )

    assert rc == 1
    assert payload["status"] == "error"
    assert payload["error_kind"] == "restore_source_required"
    assert payload["requests"] == 0


def test_catchup_rejects_window_without_trading_days(
    pg_test, tmp_path, monkeypatch, capsys
):
    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240105", [{
        "stock_code": "600519",
        "trade_date": "20240105",
        "open": 10,
        "high": 11,
        "low": 9,
        "close": 10,
        "preclose": 9.5,
        "volume": 100,
        "amount": 1000,
        "adjustflag": 2,
        "turnover_rate": 1,
        "tradestatus": 1,
        "change_percent": 0.5,
        "isST": 0,
    }], "baostock")
    conn.close()
    baseline = tmp_path / "restore-baseline.json"
    assert generate_restore_baseline(output=str(baseline))["status"] == "ok"
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)

    rc, payload = _run_catchup_cli(
        monkeypatch,
        capsys,
        _RestoreCatchupAdapter(),
        "qfq-catchup",
        "--end", "20240107",
        "--report-dir", str(tmp_path / "catchup"),
        "--backup", str(backup),
        "--restore-baseline", str(baseline),
    )

    assert rc == 1
    assert payload["status"] == "error"
    assert payload["error_kind"] == "invalid_window"
    assert payload["requests"] == 0


def test_catchup_preserves_mixed_quarantine_from_restore_baseline(
    pg_test, tmp_path, monkeypatch, capsys
):
    class MixedAdapter(_RestoreCatchupAdapter):
        def fetch_qfq_daily_events(self, trade_date):
            return [{"stock_code": "600519", "ex_date": trade_date}]

    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519",
        "trade_date": "20240103",
        "open": 10,
        "high": 11,
        "low": 9,
        "close": 10,
        "preclose": 9.5,
        "volume": 100,
        "amount": 1000,
        "adjustflag": 3,
        "turnover_rate": 1,
        "tradestatus": 1,
        "change_percent": 0.5,
        "isST": 0,
    }], "baostock")
    with conn.cursor() as cur:
        insert_qfq_commit(
            cur,
            run_id="restore-test",
            stock_code="600519",
            target_hash="target",
            pre_hash=None,
            rows=1,
            first_date="20240103",
            last_date="20240103",
            anchor_date=None,
            window_start="20240101",
            window_end="20240103",
        )
    conn.commit()
    conn.close()
    baseline = tmp_path / "restore-baseline.json"
    assert generate_restore_baseline(output=str(baseline))["status"] == "ok"
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)

    rc, payload = _run_catchup_cli(
        monkeypatch,
        capsys,
        MixedAdapter(),
        "qfq-catchup",
        "--end", "20240104",
        "--report-dir", str(tmp_path / "catchup"),
        "--backup", str(backup),
        "--restore-baseline", str(baseline),
    )

    assert rc == 0, payload
    assert payload["status"] == "ok", payload
    assert payload["expected_quarantined"] == 1
    assert payload["applied_events"] == 0


def test_catchup_cli_resume_rechecks_source_and_skips_successful_days(
    pg_test, tmp_path, monkeypatch, capsys
):
    class FailSecondDayAdapter(_RestoreCatchupAdapter):
        fail = True

        def fetch_astock_daily(self, trade_date):
            if trade_date == "20240105" and self.fail:
                self.raw_calls.append(trade_date)
                raise FetchError("temporary failure", kind="other")
            return super().fetch_astock_daily(trade_date)

    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519",
        "trade_date": "20240103",
        "open": 10,
        "high": 11,
        "low": 9,
        "close": 10,
        "preclose": 9.5,
        "volume": 100,
        "amount": 1000,
        "adjustflag": 2,
        "turnover_rate": 1,
        "tradestatus": 1,
        "change_percent": 0.5,
        "isST": 0,
    }], "baostock")
    conn.close()
    report = tmp_path / "restore-report.json"
    original_report = json.dumps({"status": "ok", "sample_checks": {"passed": 10}})
    report.write_text(original_report)
    baseline = tmp_path / "restore-baseline.json"
    assert generate_restore_baseline(
        output=str(baseline), restore_report=str(report))["status"] == "ok"
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    adapter = FailSecondDayAdapter()
    args = (
        "qfq-catchup",
        "--end", "20240105",
        "--report-dir", str(tmp_path / "catchup"),
        "--backup", str(backup),
        "--restore-baseline", str(baseline),
    )

    rc, first = _run_catchup_cli(monkeypatch, capsys, adapter, *args)
    assert rc == 1
    assert first["status"] == "partial_error"

    adapter.raw_calls = []
    report.write_text(json.dumps({"status": "ok", "sample_checks": {"passed": 9}}))
    rc, rejected = _run_catchup_cli(
        monkeypatch, capsys, adapter, *args, "--resume")
    assert rc == 1
    assert rejected["error_kind"] == "restore_source_mismatch"
    assert rejected["requests"] == 0
    assert adapter.raw_calls == []

    report.write_text(original_report)
    adapter.fail = False
    rc, resumed = _run_catchup_cli(
        monkeypatch, capsys, adapter, *args, "--resume")
    assert rc == 0, resumed
    assert adapter.raw_calls == ["20240105"]
    summary = json.loads((tmp_path / "catchup" / "incremental-summary.json").read_text())
    assert summary["skipped_days"] == 1
    assert summary["failures"] == []


def test_catchup_cli_does_not_reapply_processed_event(pg_test, tmp_path, monkeypatch, capsys):
    class ProcessedEventAdapter(_RestoreCatchupAdapter):
        def fetch_qfq_daily_events(self, trade_date):
            return [{"stock_code": "600519", "ex_date": "20240102"}]

        def fetch_qfq_factor_history(self, stock_code, start, end):
            return [
                {"stock_code": stock_code, "ex_date": "20240102", "foreAdjustFactor": "0.5"},
                {"stock_code": stock_code, "ex_date": "20240104", "foreAdjustFactor": "1"},
            ]

    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519",
        "trade_date": "20240103",
        "open": 10,
        "high": 11,
        "low": 9,
        "close": 10,
        "preclose": 9.5,
        "volume": 100,
        "amount": 1000,
        "adjustflag": 2,
        "turnover_rate": 1,
        "tradestatus": 1,
        "change_percent": 0.5,
        "isST": 0,
    }], "baostock")
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_qfq_event"
            " (stock_code, ex_date, fore_latest, event_factor, source)"
            " VALUES ('600519', '20240102', 0.5, 2, 'baostock')"
        )
    conn.commit()
    conn.close()
    baseline = tmp_path / "restore-baseline.json"
    assert generate_restore_baseline(output=str(baseline))["status"] == "ok"
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)

    rc, payload = _run_catchup_cli(
        monkeypatch,
        capsys,
        ProcessedEventAdapter(),
        "qfq-catchup",
        "--end", "20240104",
        "--report-dir", str(tmp_path / "catchup"),
        "--backup", str(backup),
        "--restore-baseline", str(baseline),
    )

    assert rc == 0, payload
    assert payload["applied_events"] == 0
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM stock_qfq_event WHERE stock_code='600519'")
        assert cur.fetchone()[0] == 1
        cur.execute(
            "SELECT close FROM stock_daily_qfq"
            " WHERE stock_code='600519' AND trade_date='20240103'"
        )
        assert cur.fetchone()[0] == 10
    conn.close()
