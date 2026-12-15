import csv
import gzip
import hashlib
import json
import shutil
import subprocess

import psycopg2

from qstock_mcp.adapters import FetchError
from qstock_mcp.adapters.baostock_adapter import map_qfq_rows
from qstock_mcp.adapters.base import json_safe
from qstock_mcp.qfq_acceptance import (
    run_event_reconciliation_acceptance,
    run_failure_matrix_acceptance,
    run_incremental_acceptance,
    run_qfq_acceptance,
    run_refresh_reset_acceptance,
    run_response_fidelity_acceptance,
)
from qstock_mcp.qfq_backfill import FIELDS, codes_sha256, db_identity, response_sha256
from qstock_mcp.qfq_mixed_import import run_qfq_mixed_import
from qstock_mcp.repository import replace_daily_qfq, select_qfq_business_rows


def _make_backup(dsn, path):
    tool = shutil.which("pg_dump") or "/Applications/Postgres.app/Contents/Versions/18/bin/pg_dump"
    subprocess.run(
        [tool, dsn, "--format=custom", f"--file={path}"],
        check=True, capture_output=True,
    )


def _source(root, dsn, *, code="000001", adjustflags=(2, 2)):
    raw_rows = []
    for day, flag in zip(("2024-01-02", "2024-01-03"), adjustflags):
        raw_rows.append([
            day, f"sz.{code}", "10.1234567891", "11.1234567891",
            "9.1234567891", "10.1234567891", "9.8765432109", "1000",
            "123456.7890", str(flag), "1.25", "1", "0.50", "0",
        ])
    mapped = map_qfq_rows(list(FIELDS), raw_rows)
    digest = response_sha256(FIELDS, raw_rows, 1)
    root.mkdir()
    conn = psycopg2.connect(dsn)
    try:
        identity = db_identity(conn)
    finally:
        conn.close()
    (root / "manifest.json").write_text(json.dumps({
        "schema_version": 2, "command": "qfq-backfill", "run_id": "source",
        "db_identity": identity, "start": "20240101", "end": "20240131",
        "codes": [code], "fields": list(FIELDS), "adjustflag": 2,
    }))
    stock = root / "stocks" / code
    stock.mkdir(parents=True)
    with gzip.open(stock / "response.json.gz", "wt") as handle:
        json.dump(json_safe({
            "stock_code": code, "start": "20240101", "end": "20240131",
            "fields": list(FIELDS), "raw_rows": raw_rows,
            "mapped_rows": mapped, "pages": 1, "response_sha256": digest,
        }), handle)
    (stock / "validation.json").write_text(json.dumps({
        "stock_code": code, "response_sha256": digest,
        "error_kind": "invalid_response",
    }))
    with (root / "failures.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["stock_code", "error_kind"])
        writer.writeheader()
        writer.writerow({"stock_code": code, "error_kind": "invalid_response"})


def test_response_fidelity_compares_every_row_and_field(pg_test, tmp_path):
    source = tmp_path / "source"
    _source(source, pg_test)
    imported = run_qfq_mixed_import(
        source_report=str(source), report_dir=str(tmp_path / "imported")
    )
    assert imported["status"] == "ok"

    result = run_response_fidelity_acceptance(
        source_report=str(source),
        retry_report=str(source),
        mixed_report=str(source),
        report_dir=str(tmp_path / "acceptance"),
        samples=["000001"],
        check_new_listing=False,
    )

    assert result["status"] == "ok", result
    assert result["checked_stocks"] == 1
    assert result["checked_rows"] == 2
    report = json.loads((tmp_path / "acceptance" / "response-fidelity.json").read_text())
    assert report["samples"][0]["stock_code"] == "000001"
    assert report["samples"][0]["status"] == "passed"
    assert report["samples"][0]["rows"] == 2


def test_response_fidelity_rejects_any_value_difference(pg_test, tmp_path):
    source = tmp_path / "source"
    _source(source, pg_test)
    assert run_qfq_mixed_import(
        source_report=str(source), report_dir=str(tmp_path / "imported")
    )["status"] == "ok"
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("UPDATE stock_daily_qfq SET close=9.999 WHERE stock_code='000001' AND trade_date='20240102'")
    conn.commit()
    conn.close()

    result = run_response_fidelity_acceptance(
        source_report=str(source), retry_report=str(source), mixed_report=str(source),
        report_dir=str(tmp_path / "acceptance"), samples=["000001"],
        check_new_listing=False,
    )

    assert result["status"] == "error"
    report = json.loads((tmp_path / "acceptance" / "response-fidelity.json").read_text())
    assert report["samples"][0]["differences"][0]["field"] == "close"


def test_mixed_quarantine_checks_query_and_archive_without_unverified_flag(pg_test, tmp_path):
    source = tmp_path / "source"
    _source(source, pg_test, adjustflags=(3, 2))
    assert run_qfq_mixed_import(
        source_report=str(source), report_dir=str(tmp_path / "imported")
    )["status"] == "ok"

    result = run_response_fidelity_acceptance(
        source_report=str(source), retry_report=str(source), mixed_report=str(source),
        report_dir=str(tmp_path / "acceptance"), samples=["000001"],
        check_new_listing=False,
    )

    assert result["status"] == "ok", result
    assert result["mixed_quarantined"] == 1
    quarantine = json.loads((tmp_path / "acceptance" / "mixed-quarantine.json").read_text())
    assert quarantine["mixed_count"] == 1
    assert quarantine["stocks"][0]["error_kind"] == "mixed_adjustflag"


class _EventAdapter:
    name = "baostock"

    def fetch_daily(self, stock_code, start, end, adj="none"):
        closes = {"20240101": "10", "20240102": "20", "20240103": "30"}
        return [{
            "stock_code": stock_code, "trade_date": day,
            "open": close, "high": close, "low": close, "close": close,
            "preclose": close, "volume": 100, "amount": 1000,
            "turnover_rate": 1.0, "tradestatus": 1, "change_percent": 0.5,
            "isST": 0,
        } for day, close in closes.items()]

    def fetch_qfq_factor_history(self, stock_code, start, end):
        return [
            {"ex_date": "20240101", "foreAdjustFactor": "0.25"},
            {"ex_date": "20240102", "foreAdjustFactor": "0.5"},
            {"ex_date": "20240103", "foreAdjustFactor": "1"},
        ]


def test_event_replay_processes_full_history_once_in_date_order(pg_test, tmp_path):
    conn = psycopg2.connect(pg_test)
    rows = []
    for day, close in (("20240101", "2.5"), ("20240102", "10"), ("20240103", "30")):
        rows.append({
            "stock_code": "600519", "trade_date": day,
            "open": close, "high": close, "low": close, "close": close,
            "preclose": close, "volume": 100, "amount": 1000, "adjustflag": 2,
            "turnover_rate": 1.0, "tradestatus": 1, "change_percent": 0.5, "isST": 0,
        })
    replace_daily_qfq(conn, "600519", "20240101", "20240103", rows, "baostock")
    before = select_qfq_business_rows(conn, "600519", "20240101", "20240103")
    conn.close()

    result = run_event_reconciliation_acceptance(
        report_dir=str(tmp_path / "acceptance"),
        adapters=[_EventAdapter()],
        samples=["600519"],
        start="20240101",
        end="20240103",
    )

    assert result["status"] == "ok", result
    report = json.loads((tmp_path / "acceptance" / "events" / "600519.json").read_text())
    assert report["applied_events"] == 2
    assert report["direct_mismatches"] == 0
    assert report["local_mismatches"] == 0
    assert report["nonprice_mismatches"] == 0
    assert [row["factor"] for row in report["events"]] == ["0.5", "0.5"]
    assert [row["changed_rows"] for row in report["events"]] == [1, 2]
    conn = psycopg2.connect(pg_test)
    try:
        unchanged = select_qfq_business_rows(conn, "600519", "20240101", "20240103")
    finally:
        conn.close()
    assert unchanged == before


def test_event_replay_rejects_duplicate_event_instead_of_applying_twice(pg_test, tmp_path):
    class DuplicateAdapter(_EventAdapter):
        def fetch_qfq_factor_history(self, stock_code, start, end):
            return [
                {"ex_date": "20240101", "foreAdjustFactor": "0.25"},
                {"ex_date": "20240102", "foreAdjustFactor": "0.5"},
                {"ex_date": "20240102", "foreAdjustFactor": "0.5"},
                {"ex_date": "20240103", "foreAdjustFactor": "1"},
            ]

    conn = psycopg2.connect(pg_test)
    rows = [{
        "stock_code": "600519", "trade_date": day,
        "open": close, "high": close, "low": close, "close": close,
        "preclose": close, "volume": 100, "amount": 1000, "adjustflag": 2,
        "turnover_rate": 1.0, "tradestatus": 1, "change_percent": 0.5, "isST": 0,
    } for day, close in (("20240101", "2.5"), ("20240102", "10"), ("20240103", "30"))]
    replace_daily_qfq(conn, "600519", "20240101", "20240103", rows, "baostock")
    before = select_qfq_business_rows(conn, "600519", "20240101", "20240103")
    conn.close()

    result = run_event_reconciliation_acceptance(
        report_dir=str(tmp_path / "acceptance"), adapters=[DuplicateAdapter()],
        samples=["600519"], start="20240101", end="20240103",
    )

    assert result["status"] == "error"
    report = json.loads((tmp_path / "acceptance" / "events" / "600519.json").read_text())
    assert report["duplicate_event_dates"] == ["20240102"]
    conn = psycopg2.connect(pg_test)
    try:
        after = select_qfq_business_rows(conn, "600519", "20240101", "20240103")
    finally:
        conn.close()
    assert after == before


def test_refresh_and_reset_generate_real_isolated_evidence(pg_test, tmp_path):
    result = run_refresh_reset_acceptance(
        work_dsn=pg_test,
        report_dir=str(tmp_path / "acceptance"),
        real_refresh_report=None,
    )

    assert result["status"] == "ok", result
    report = json.loads((tmp_path / "acceptance" / "refresh-reset.json").read_text())
    assert report["refresh"]["pages"] == 3
    assert report["refresh"]["rows"] == 4414
    assert report["refresh"]["pending_cleared"] == 1
    assert report["refresh"]["rollback_preserved"] is True
    assert report["reset"]["restored"] is True
    assert report["reset"]["pending_restored"] == "factor_unverified"
    assert (tmp_path / "acceptance" / "reset-raw-and-commit.dump").exists()
    assert (tmp_path / "acceptance" / "reset-qfq-backup.json.gz").exists()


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

    result = run_incremental_acceptance(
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
    assert adapter.init_calls == [("000603", "20120101", "20240104")]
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

    result = run_incremental_acceptance(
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

    from qstock_mcp.tools_daily import append_daily_qfq
    repeated = append_daily_qfq("600519", "20240104", adapters=[adapter])
    assert repeated["event_applied"] is False


def test_incremental_requires_green_prerequisites_before_any_request(pg_test, tmp_path):
    adapter = _IncrementalAdapter()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)

    result = run_incremental_acceptance(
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
    adapter = _IncrementalAdapter()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    monkeypatch.setattr(
        "qstock_mcp.qfq_acceptance.database_name", lambda conn: "qstock_prod"
    )
    monkeypatch.delenv("QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION", raising=False)

    result = run_incremental_acceptance(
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
    adapter = _IncrementalAdapter()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    monkeypatch.setattr(
        "qstock_mcp.qfq_acceptance.database_name", lambda conn: "qstock_prod"
    )
    monkeypatch.setenv("QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION", "true")

    result = run_incremental_acceptance(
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
        "qstock_mcp.qfq_acceptance.database_name", lambda conn: "qstock_prod"
    )
    monkeypatch.setenv("QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION", "true")
    source = tmp_path / "source.json"

    def write_source(frozen_end):
        family = tmp_path / "families" / "qfq" / "manifest.json"
        family.parent.mkdir(parents=True, exist_ok=True)
        family.write_text(json.dumps({
            "counts": {"rows": 1, "stocks": 1},
            "universe": {"codes": ["600519"], "codes_sha256": codes_sha256(["600519"])},
            "window": {"start": "20120101", "end": frozen_end},
        }))
        source.write_text(json.dumps({
            "families": {"qfq": {
                "manifest": "families/qfq/manifest.json",
                "manifest_sha256": hashlib.sha256(family.read_bytes()).hexdigest(),
                "window": {"start": "20120101", "end": frozen_end},
            }},
        }))

    write_source("20240102")
    mismatched = run_incremental_acceptance(
        start="20240104", end="20240104",
        report_dir=str(tmp_path / "mismatched"), backup_path=str(backup),
        prerequisites_ok=True, adapters=[adapter], codes=["600519"],
        allow_production=True, source_manifest=str(source),
    )
    assert mismatched["status"] == "error"
    assert mismatched["error_kind"] == "source_frozen_mismatch"
    assert mismatched["requests"] == 0

    write_source("20240103")
    result = run_incremental_acceptance(
        start="20240104", end="20240104",
        report_dir=str(tmp_path / "acceptance"), backup_path=str(backup),
        prerequisites_ok=True, adapters=[adapter], codes=["600519"],
        allow_production=True, source_manifest=str(source),
    )

    assert result["status"] == "ok", result
    assert result["appended"] == 1


def test_acceptance_summary_never_allows_223_when_prerequisites_fail(
    pg_test, tmp_path, monkeypatch
):
    monkeypatch.setattr(
        "qstock_mcp.qfq_acceptance.run_response_fidelity_acceptance",
        lambda **kwargs: {"status": "error"},
    )
    monkeypatch.setattr(
        "qstock_mcp.qfq_acceptance.run_refresh_reset_acceptance",
        lambda **kwargs: {"status": "ok"},
    )
    calls = {}

    def incremental(**kwargs):
        calls.update(kwargs)
        return {"status": "error", "requests": 0}

    monkeypatch.setattr("qstock_mcp.qfq_acceptance.run_incremental_acceptance", incremental)

    result = run_qfq_acceptance(
        source_report="source", retry_report="retry", mixed_report="mixed",
        report_dir=str(tmp_path / "acceptance"), backup_path="backup",
        incremental_start="20240104", incremental_end="20240104", work_dsn=pg_test,
    )

    assert result["verified"] is False
    assert result["allow_223"] is False
    assert calls["prerequisites_ok"] is False
    assert result["stages"]["incremental"]["requests"] == 0


def test_acceptance_cli_maps_all_inputs(pg_test, tmp_path, monkeypatch, capsys):
    from qstock_mcp import scheduler

    calls = {}

    def accepted(**kwargs):
        calls.update(kwargs)
        return {"status": "ok", "verified": True, "allow_223": True, "stages": {}}

    monkeypatch.setattr(scheduler, "run_qfq_acceptance", accepted)
    monkeypatch.setenv("QSTOCK_ACCEPTANCE_WORK_DSN", pg_test)

    rc = scheduler.main([
        "qfq-acceptance", "--source-report", "source", "--retry-report", "retry",
        "--mixed-report", "mixed", "--report-dir", str(tmp_path / "acceptance"),
        "--backup", "backup", "--incremental-start", "20240104",
        "--incremental-end", "20240105",
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["allow_223"] is True
    assert calls["source_report"] == "source"
    assert calls["retry_report"] == "retry"
    assert calls["mixed_report"] == "mixed"
    assert calls["backup_path"] == "backup"
    assert calls["incremental_start"] == "20240104"
    assert calls["incremental_end"] == "20240105"
    assert calls["work_dsn"] == pg_test


def test_catchup_cli_reuses_incremental_core_with_production_gate(
    tmp_path, monkeypatch, capsys
):
    from qstock_mcp import scheduler

    calls = {}

    def caught_up(**kwargs):
        calls.update(kwargs)
        return {"status": "ok", "stage": "incremental", "appended": 1}

    monkeypatch.setattr(scheduler, "run_incremental_acceptance", caught_up)
    acceptance = tmp_path / "acceptance"
    acceptance.mkdir()
    (acceptance / "final-summary.json").write_text(json.dumps({
        "verified": True, "allow_223": True,
    }))
    (acceptance / "postflight.json").write_text(json.dumps({
        "status": "ok", "pending_rows": 0,
    }))
    source = tmp_path / "source.json"
    source.write_text(json.dumps({
        "status": "ok", "delivery_complete": True,
        "families": {"qfq": {
            "archive_complete": True, "production_candidate": True,
            "window": {"start": "20120101", "end": "20261204"},
        }},
    }))

    rc = scheduler.main([
        "qfq-catchup", "--start", "20261207", "--end", "20261211",
        "--report-dir", str(tmp_path / "catchup"), "--backup", "backup",
        "--acceptance-report", str(acceptance), "--source-manifest", str(source),
        "--max-runtime-seconds", "3600", "--resume",
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["job"] == "qfq-catchup"
    assert payload["appended"] == 1
    assert calls == {
        "start": "20261207",
        "end": "20261211",
        "report_dir": str(tmp_path / "catchup"),
        "backup_path": "backup",
        "prerequisites_ok": True,
        "max_runtime_seconds": 3600,
        "allow_production": True,
        "resume": True,
        "source_manifest": str(source),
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

    result = run_incremental_acceptance(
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

    result = run_incremental_acceptance(
        start="20240104", end="20240104", report_dir=str(tmp_path / "acceptance"),
        backup_path=str(backup), prerequisites_ok=True,
        adapters=[EmptyAdapter()], codes=["600519"],
    )

    assert result["status"] == "partial_error"
    assert result["appended"] == 0
    summary = json.loads((tmp_path / "acceptance" / "incremental-summary.json").read_text())
    assert summary["failures"][0]["error_kind"] == "no_data_for_date"


def test_failure_matrix_covers_failures_pending_and_ordered_recovery(pg_test, tmp_path):
    result = run_failure_matrix_acceptance(
        work_dsn=pg_test, report_dir=str(tmp_path / "acceptance")
    )

    assert result["status"] == "ok", result
    report = json.loads((tmp_path / "acceptance" / "failure-matrix.json").read_text())
    assert set(report["scenarios"]) == {
        "daily_failure", "empty_recheck_clears", "factor_failure",
        "multi_pending", "ordered_recovery", "connection_breaker", "mixed_quarantine",
    }
    assert report["scenarios"]["daily_failure"]["pending"][0]["reason"] == "factor_unverified"
    assert report["scenarios"]["factor_failure"]["pending"][0]["reason"] == "reanchor_pending"
    assert len(report["scenarios"]["multi_pending"]["pending"]) == 2
    assert report["scenarios"]["ordered_recovery"]["applied_events"] == [
        "20240104", "20240105", "20240106",
    ]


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

    first = run_incremental_acceptance(
        start="20240104", end="20240105", report_dir=report_dir,
        backup_path=str(backup), prerequisites_ok=True,
        adapters=[adapter], codes=["600519"],
    )
    assert first["status"] == "partial_error"

    adapter.fail = False
    adapter.raw_calls = []
    resumed = run_incremental_acceptance(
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
    rejected = run_incremental_acceptance(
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
    replace_daily_qfq(conn, "600519", "20240101", "20240105", [{
        "stock_code": "600519", "trade_date": day,
        "open": 10, "high": 11, "low": 9, "close": 10, "preclose": 9.5,
        "volume": 100, "amount": 1000, "adjustflag": 2,
        "turnover_rate": 1, "tradestatus": 1, "change_percent": 0.5, "isST": 0,
    } for day in ("20240102", "20240103", "20240105")], "baostock")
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
    conn.close()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    report_dir = tmp_path / "acceptance"
    report_dir.mkdir()
    (report_dir / "incremental-manifest.json").write_text(json.dumps({
        "start": "20240104", "end": "20240105", "backup_path": str(backup),
        "codes": ["600519"],
    }))
    (report_dir / "incremental-summary.json").write_text(json.dumps({
        "days": [
            {"trade_date": "20240104", "status": "partial_error", "failures": [{}]},
            {"trade_date": "20240105", "status": "ok", "failures": []},
        ],
    }))
    adapter = _IncrementalAdapter()

    result = run_incremental_acceptance(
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
        "qstock_mcp.qfq_incremental.time.monotonic", iter([0, 0, 100]).__next__
    )

    result = run_incremental_acceptance(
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
    adapter = _IncrementalAdapter()
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)

    result = run_incremental_acceptance(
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

    result = run_incremental_acceptance(
        start="20240104", end="20240104", report_dir=str(tmp_path / "acceptance"),
        backup_path=str(backup), prerequisites_ok=True,
        adapters=[adapter], codes=["600519", "000001"],
    )

    assert result["status"] == "ok", result
    assert result["appended"] == 1
    assert result["requests"] == 3
    summary = json.loads((tmp_path / "acceptance" / "incremental-summary.json").read_text())
    assert summary["days"][0]["expected_absent"] == ["000001"]
