import hashlib
import json

import psycopg2
import pytest

from qstock_cli import scheduler
from qstock_cli.qfq_backfill import business_hash, codes_sha256
from qstock_cli.qfq_restore_baseline import load_restore_baseline
from qstock_cli.repository import insert_qfq_commit, replace_daily_qfq
from qstock_core.read_model.repository import select_qfq_business_rows


def _seed_qfq(conn, code="600519", day="20240103"):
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


def _record_refresh_commit(conn, code, *, window_start, window_end, run_id):
    rows = select_qfq_business_rows(conn, code, window_start, window_end)
    with conn.cursor() as cur:
        insert_qfq_commit(
            cur,
            run_id=run_id,
            stock_code=code,
            target_hash=business_hash(rows),
            pre_hash=None,
            rows=len(rows),
            first_date=rows[0]["trade_date"],
            last_date=rows[-1]["trade_date"],
            anchor_date=rows[-1]["trade_date"],
            window_start=window_start,
            window_end=window_end,
        )

def test_restore_baseline_cli_reads_aligned_restored_database(pg_test, tmp_path, capsys):
    conn = psycopg2.connect(pg_test)
    _seed_qfq(conn)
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
    output = tmp_path / "restore-baseline.json"

    rc = scheduler.main([
        "qfq-restore-baseline", "--output", str(output),
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 0, payload
    assert payload["status"] == "ok"
    assert payload["job"] == "qfq-restore-baseline"
    baseline = json.loads(output.read_text())
    assert baseline["schema_version"] == 2
    assert baseline["status"] == "ok"
    assert baseline["baseline_date"] == "20240103"
    assert baseline["universe"] == {
        "codes": ["600519"],
        "count": 1,
        "codes_sha256": baseline["universe"]["codes_sha256"],
    }
    assert baseline["tables"] == {
        "qfq": {"rows": 1, "max_date": "20240103"},
        "raw": {"rows": 1, "max_date": "20240103"},
        "event": {"rows": 1, "max_date": "20240102"},
    }
    assert baseline["stock_watermarks"] == [
        {"stock_code": "600519", "max_date": "20240103"},
    ]
    assert baseline["watermark_lags"] == []
    assert baseline["pending"] == []
    assert baseline["mixed_quarantine"] == []


def test_restore_baseline_rejects_raw_newer_than_qfq(pg_test, tmp_path, capsys):
    conn = psycopg2.connect(pg_test)
    _seed_qfq(conn)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high, low, close,"
            " preclose, volume, amount, turnover_rate, tradestatus, change_percent, source)"
            " VALUES ('600519', '20240104', 10, 11, 9, 10, 9.5, 100, 1000, 1, 1, 0.5,"
            " 'baostock')"
        )
    conn.commit()
    conn.close()
    output = tmp_path / "restore-baseline.json"

    rc = scheduler.main([
        "qfq-restore-baseline", "--output", str(output),
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["status"] == "error"
    assert payload["error_kind"] == "baseline_misaligned"
    baseline = json.loads(output.read_text())
    assert baseline["status"] == "error"
    assert baseline["failures"] == [{
        "error_kind": "raw_watermark_mismatch",
        "expected": "20240103",
        "actual": "20240104",
    }]


def test_restore_baseline_binds_restore_report(pg_test, tmp_path, capsys):
    conn = psycopg2.connect(pg_test)
    _seed_qfq(conn)
    conn.close()
    report = tmp_path / "restore-report.json"
    report.write_text(json.dumps({"status": "ok", "sample_checks": {"passed": 10}}))
    output = tmp_path / "restore-baseline.json"

    rc = scheduler.main([
        "qfq-restore-baseline",
        "--output", str(output),
        "--restore-report", str(report),
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 0, payload
    baseline = json.loads(output.read_text())
    assert baseline["source"]["type"] == "postgresql_restore"
    assert baseline["source"]["restore_report"] == str(report)
    assert len(baseline["source"]["restore_report_sha256"]) == 64


def test_restore_baseline_explicitly_migrates_legacy_frozen_evidence(
    pg_test, tmp_path, capsys
):
    conn = psycopg2.connect(pg_test)
    _seed_qfq(conn)
    conn.close()
    acceptance = tmp_path / "acceptance"
    acceptance.mkdir()
    (acceptance / "final-summary.json").write_text(json.dumps({
        "verified": True,
        "allow_223": True,
    }))
    (acceptance / "postflight.json").write_text(json.dumps({
        "status": "ok",
        "pending_rows": 0,
    }))
    family = tmp_path / "families" / "qfq" / "manifest.json"
    family.parent.mkdir(parents=True)
    family.write_text(json.dumps({
        "counts": {"rows": 1, "stocks": 1},
        "universe": {
            "codes": ["600519"],
            "codes_sha256": codes_sha256(["600519"]),
        },
        "window": {"start": "20120101", "end": "20240103"},
    }))
    source = tmp_path / "source.json"
    source.write_text(json.dumps({
        "status": "ok",
        "delivery_complete": True,
        "families": {"qfq": {
            "manifest": "families/qfq/manifest.json",
            "manifest_sha256": hashlib.sha256(family.read_bytes()).hexdigest(),
            "archive_complete": True,
            "production_candidate": True,
            "window": {"start": "20120101", "end": "20240103"},
        }},
    }))
    output = tmp_path / "restore-baseline.json"

    rc = scheduler.main([
        "qfq-restore-baseline",
        "--output", str(output),
        "--acceptance-report", str(acceptance),
        "--source-manifest", str(source),
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 0, payload
    baseline = json.loads(output.read_text())
    assert baseline["baseline_date"] == "20240103"
    assert baseline["source"]["type"] == "legacy_frozen"
    assert baseline["source"]["acceptance_report"] == str(acceptance)
    assert baseline["source"]["source_manifest"] == str(source)
    assert len(baseline["source"]["source_manifest_sha256"]) == 64

    family.write_text(json.dumps({"counts": {"rows": 2}}))
    changed = load_restore_baseline(str(output))
    assert changed["status"] == "error"
    assert changed["error_kind"] == "restore_source_mismatch"


def test_restore_baseline_records_mixed_quarantine(pg_test, tmp_path, capsys):
    conn = psycopg2.connect(pg_test)
    _seed_qfq(conn)
    with conn.cursor() as cur:
        cur.execute("UPDATE stock_daily_qfq SET adjustflag=3 WHERE stock_code='600519'")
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
    output = tmp_path / "restore-baseline.json"

    rc = scheduler.main(["qfq-restore-baseline", "--output", str(output)])

    assert rc == 0, json.loads(capsys.readouterr().out)
    baseline = json.loads(output.read_text())
    assert baseline["mixed_quarantine"] == [{
        "stock_code": "600519",
        "start": "20240101",
        "end": "20240103",
    }]


def test_restore_baseline_production_requires_source_report(
    pg_test, tmp_path, monkeypatch, capsys
):
    conn = psycopg2.connect(pg_test)
    _seed_qfq(conn)
    conn.close()
    monkeypatch.setattr(
        "qstock_cli.qfq_restore_baseline.database_name", lambda conn: "qstock_prod"
    )

    rc = scheduler.main([
        "qfq-restore-baseline", "--output", str(tmp_path / "restore-baseline.json"),
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["error_kind"] == "restore_source_required"


def test_restore_baseline_rejects_per_stock_qfq_lag(pg_test, tmp_path, capsys):
    conn = psycopg2.connect(pg_test)
    _seed_qfq(conn, code="600519", day="20240103")
    _seed_qfq(conn, code="000001", day="20240102")
    conn.close()

    rc = scheduler.main([
        "qfq-restore-baseline", "--output", str(tmp_path / "restore-baseline.json"),
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["error_kind"] == "baseline_misaligned"
    assert payload["failures"] == [{
        "error_kind": "qfq_stock_watermark_mismatch",
        "stock_code": "000001",
        "expected": "20240103",
        "actual": "20240102",
    }]



def test_restore_baseline_accepts_verified_commit_lag(pg_test, tmp_path, capsys):
    conn = psycopg2.connect(pg_test)
    _seed_qfq(conn, code="600519", day="20240103")
    _seed_qfq(conn, code="000001", day="20240102")
    _record_refresh_commit(
        conn,
        "000001",
        window_start="20240101",
        window_end="20240103",
        run_id="refresh-000001",
    )
    expected_hash = business_hash(
        select_qfq_business_rows(conn, "000001", "20240101", "20240103")
    )
    conn.commit()
    conn.close()
    output = tmp_path / "restore-baseline.json"

    rc = scheduler.main(["qfq-restore-baseline", "--output", str(output)])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 0, payload
    baseline = json.loads(output.read_text())
    assert baseline["schema_version"] == 2
    assert baseline["watermark_lags"] == [{
        "stock_code": "000001",
        "max_date": "20240102",
        "evidence_class": "verified_commit_lag",
        "run_id": "refresh-000001",
        "window_start": "20240101",
        "window_end": "20240103",
        "target_hash": expected_hash,
    }]

@pytest.mark.parametrize("invalid_evidence", [
    "hash", "window", "pending", "mixed", "rows", "first", "last",
    "anchor", "latest", "null_window", "reverse_window",
])
def test_restore_baseline_rejects_unverified_commit_lag(
    pg_test, tmp_path, capsys, invalid_evidence
):
    conn = psycopg2.connect(pg_test)
    _seed_qfq(conn, code="600519", day="20240103")
    _seed_qfq(conn, code="000001", day="20240102")
    if invalid_evidence == "pending":
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE stock_daily_qfq SET adjustment_status='factor_unverified'"
                " WHERE stock_code='000001'"
            )
    elif invalid_evidence == "mixed":
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE stock_daily_qfq SET adjustflag=3 WHERE stock_code='000001'"
            )
    window_end = "20240102" if invalid_evidence == "window" else "20240103"
    _record_refresh_commit(
        conn,
        "000001",
        window_start="20240101",
        window_end=window_end,
        run_id="refresh-000001",
    )
    if invalid_evidence == "latest":
        _record_refresh_commit(
            conn,
            "000001",
            window_start="20240101",
            window_end="20240102",
            run_id="zz-latest-invalid",
        )
    mutations = {
        "hash": ("target_hash", "tampered"),
        "rows": ("rows", 2),
        "first": ("first_date", "20240101"),
        "last": ("last_date", "20240101"),
        "anchor": ("anchor_date", "20240101"),
        "null_window": ("window_start", None),
        "reverse_window": ("window_start", "20240104"),
    }
    if invalid_evidence in mutations:
        column, value = mutations[invalid_evidence]
        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE qfq_backfill_commit SET {column}=%s WHERE stock_code='000001'",
                (value,),
            )
    conn.commit()
    conn.close()

    rc = scheduler.main([
        "qfq-restore-baseline", "--output", str(tmp_path / "restore-baseline.json"),
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["error_kind"] == "baseline_misaligned"
    assert payload["failures"] == [{
        "error_kind": "qfq_stock_watermark_mismatch",
        "stock_code": "000001",
        "expected": "20240103",
        "actual": "20240102",
    }]


def test_restore_baseline_rejects_event_after_baseline(pg_test, tmp_path, capsys):
    conn = psycopg2.connect(pg_test)
    _seed_qfq(conn)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_qfq_event"
            " (stock_code, ex_date, fore_latest, event_factor, source)"
            " VALUES ('600519', '20240104', 0.5, 2, 'baostock')"
        )
    conn.commit()
    conn.close()

    rc = scheduler.main([
        "qfq-restore-baseline", "--output", str(tmp_path / "restore-baseline.json"),
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["error_kind"] == "baseline_misaligned"
    assert payload["failures"] == [{
        "error_kind": "event_after_baseline",
        "expected": "20240103",
        "actual": "20240104",
    }]
