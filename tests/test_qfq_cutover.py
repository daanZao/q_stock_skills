"""生产 qfq 切读只读验收（issue #219）。"""

import csv
import json

import psycopg2
from psycopg2.extras import execute_values

from qstock_mcp import scheduler
from qstock_mcp.dates import trading_day_window, trading_days_between
from qstock_mcp.derived_replay import export_derived_delivery, replay_strong_window
from qstock_mcp.ledger import record_collection
from qstock_mcp.qfq_backfill import HASH_FIELDS, business_hash
from qstock_mcp.qfq_cutover import run_qfq_cutover_acceptance

END = "20261211"
DAYS = trading_days_between(*trading_day_window(61, END))
FREEZE_END = DAYS[-2]
CODES = ("600519", "000001", "600000", "001239")


def _insert_qfq(conn):
    rows = []
    for code in CODES:
        for index, day in enumerate(DAYS):
            if code == "001239" and day == END:
                continue
            rows.append({
                "stock_code": code,
                "trade_date": day,
                "open": index + 1,
                "high": index + 2,
                "low": index + 0.5,
                "close": index + 1,
                "preclose": index + 0.75,
                "volume": 1000,
                "amount": 100.0,
                "adjustflag": 3 if code == "001239" and index == 0 else 2,
                "turnover_rate": 2.0,
                "tradestatus": 1,
                "change_percent": 1.0,
                "is_st": 0,
                "source": "baostock",
                "value_origin": "upstream_qfq" if day != END else "raw_identity",
                "qfq_anchor_date": None if code == "001239" else END,
                "adjustment_status": None,
            })
    columns = tuple(rows[0])
    execute_values(
        conn.cursor(),
        f"INSERT INTO stock_daily_qfq ({', '.join(columns)}) VALUES %s",
        [[row[column] for column in columns] for row in rows],
    )
    execute_values(
        conn.cursor(),
        "INSERT INTO stock_list (stock_code, stock_name, source) VALUES %s",
        [(code, code, "fake") for code in CODES[:3]],
    )
    for day in DAYS:
        record_collection(
            conn, trade_date=day, section="zt_pool", status="ok", source="ths", rows=0,
        )
    conn.cursor().execute(
        "INSERT INTO stock_daily_raw (stock_code, trade_date, close, source)"
        " VALUES ('600519', %s, 61, 'baostock')",
        (END,),
    )
    conn.commit()


def _counts(conn):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*), COUNT(DISTINCT stock_code), MIN(trade_date),"
            " MAX(trade_date), COUNT(*) FILTER (WHERE adjustflag=2),"
            " COUNT(*) FILTER (WHERE adjustflag=3),"
            " COUNT(*) FILTER (WHERE adjustment_status IS NOT NULL)"
            " FROM stock_daily_qfq"
        )
        row = cur.fetchone()
        cur.execute("SELECT MIN(trade_date), MAX(trade_date), COUNT(*) FROM stock_daily_raw")
        raw = cur.fetchone()
    return row, raw


def _artifacts(tmp_path, conn, database):
    root = tmp_path / "direct"
    family = root / "families" / "qfq"
    family.mkdir(parents=True)
    mixed_rows = []
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT stock_code, {', '.join(HASH_FIELDS)} FROM stock_daily_qfq"
            " WHERE stock_code='001239' AND trade_date <= %s ORDER BY trade_date",
            (FREEZE_END,),
        )
        mixed_rows = [dict(zip(("stock_code",) + HASH_FIELDS, row)) for row in cur.fetchall()]
    with (family / "stock_manifest.csv").open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["stock_code", "business_sha256"])
        writer.writeheader()
        writer.writerow({"stock_code": "001239", "business_sha256": business_hash(mixed_rows)})
    (family / "manifest.json").write_text(json.dumps({
        "family": "qfq", "production_candidate": True, "archive_complete": True,
        "window": {"start": "20120101", "end": FREEZE_END},
        "source": {"interface": "baostock query_history_k_data_plus(adjustflag=2)"},
    }))
    source = root / "manifest.json"
    source.write_text(json.dumps({
        "issue": 223, "status": "ok", "delivery_complete": True,
        "run_id": "direct-test", "families": {"qfq": {
            "manifest": "families/qfq/manifest.json", "manifest_sha256": "family-hash",
            "production_candidate": True, "archive_complete": True,
            "window": {"start": "20120101", "end": FREEZE_END},
            "source": {"interface": "baostock query_history_k_data_plus(adjustflag=2)"},
        }},
    }))
    qfq, raw = _counts(conn)
    production = tmp_path / "production.json"
    production.write_text(json.dumps({
        "status": "ok", "database": database, "production_imported": True, "cutover": False,
        "qfq": {
            "rows": qfq[0], "stocks": qfq[1], "first_date": qfq[2], "last_date": qfq[3],
            "adjustflag_2_rows": qfq[4], "adjustflag_3_rows": qfq[5], "pending_rows": qfq[6],
            "usable_qfq_stocks": 3, "mixed_quarantine_stocks": 1, "new_stocks": [],
        },
        "raw": {
            "rows": raw[2], "first_date": raw[0], "last_date": raw[1],
            "pre_frozen_history_backfilled": False,
        },
    }))
    replay = replay_strong_window(conn, END, END)
    assert replay["status"] == "ok", replay
    derived = export_derived_delivery(
        conn, END, END, str(tmp_path / "derived"), input_manifest=str(source),
        production_imported=True,
    )
    assert derived["status"] == "ok", derived
    return source, production, tmp_path / "derived" / "manifest.json"


def test_cutover_acceptance_snapshots_new_model_and_reverifies_derived(pg_test, tmp_path):
    conn = psycopg2.connect(pg_test)
    _insert_qfq(conn)
    source, production, derived = _artifacts(tmp_path, conn, "qstock_test")
    conn.close()

    result = run_qfq_cutover_acceptance(
        source_manifest=str(source), production_report=str(production),
        derived_manifest=str(derived), report_dir=str(tmp_path / "cutover"),
    )

    assert result["status"] == "ok", result
    assert result["verified"] is True
    assert result["read_only"] is True
    assert result["upstream_requests"] == 0
    assert result["production_cutover"] is False
    assert result["snapshot"]["qfq"]["usable_qfq_stocks"] == 3
    assert result["snapshot"]["qfq"]["mixed_quarantine_stocks"] == 1
    assert result["snapshot"]["raw"] == {
        "rows": 1, "first_date": END, "last_date": END,
        "pre_frozen_rows": 0, "rows_by_date": {END: 1},
    }
    assert result["snapshot"]["mixed_quarantine"][0]["stock_code"] == "001239"
    assert result["snapshot"]["mixed_quarantine"][0]["frozen_hash_preserved"] is True
    assert result["snapshot"]["source"] == {
        "interface": "baostock query_history_k_data_plus(adjustflag=2)",
        "run_id": "direct-test",
    }
    assert result["snapshot"]["reference"]["stock_list"]["rows"] == 3
    assert result["snapshot"]["reference"]["stock_list"] == json.loads(
        derived.read_text()
    )["effective_inputs"]["stock_list"]
    assert result["gates"]["derived_effective_reference"] is True
    coverage = {row["stock_code"]: row for row in result["snapshot"]["stock_coverage"]}
    assert coverage["600519"] == {
        "stock_code": "600519", "first_date": DAYS[0], "last_date": END,
        "rows": 61, "adjustflag_2_rows": 61, "adjustflag_3_rows": 0,
        "qfq_anchor_date": END, "coverage": "usable",
    }
    assert coverage["001239"]["coverage"] == "mixed_adjustflag"
    assert result["derived"]["verify"]["all_passed"] is True
    assert result["derived"]["sample"]["all_passed"] is True
    assert (tmp_path / "cutover" / "snapshot.json").is_file()
    assert (tmp_path / "cutover" / "summary.json").is_file()


def test_cutover_acceptance_rejects_missing_derived_input_snapshots(pg_test, tmp_path):
    conn = psycopg2.connect(pg_test)
    _insert_qfq(conn)
    source, production, derived = _artifacts(tmp_path, conn, "qstock_test")
    conn.close()
    manifest = json.loads(derived.read_text())
    qfq_snapshot = manifest["effective_inputs"].pop("qfq")
    derived.write_text(json.dumps(manifest))

    result = run_qfq_cutover_acceptance(
        source_manifest=str(source), production_report=str(production),
        derived_manifest=str(derived), report_dir=str(tmp_path / "cutover"),
    )

    assert result["status"] == "error"
    assert result["verified"] is False
    assert result["gates"]["derived_effective_inputs"] is False

    manifest["effective_inputs"]["qfq"] = {
        **qfq_snapshot, "content_sha256": "0" * 64,
    }
    derived.write_text(json.dumps(manifest))
    drifted = run_qfq_cutover_acceptance(
        source_manifest=str(source), production_report=str(production),
        derived_manifest=str(derived), report_dir=str(tmp_path / "drifted"),
    )
    assert drifted["status"] == "error"
    assert drifted["gates"]["derived_effective_inputs"] is False


def test_cutover_acceptance_rejects_raw_at_or_before_freeze_end(pg_test, tmp_path):
    conn = psycopg2.connect(pg_test)
    _insert_qfq(conn)
    source, production, derived = _artifacts(tmp_path, conn, "qstock_test")
    conn.cursor().execute(
        "INSERT INTO stock_daily_raw (stock_code, trade_date, close, source)"
        " VALUES ('600519', %s, 60, 'baostock')",
        (FREEZE_END,),
    )
    conn.commit()
    conn.close()

    result = run_qfq_cutover_acceptance(
        source_manifest=str(source), production_report=str(production),
        derived_manifest=str(derived), report_dir=str(tmp_path / "cutover"),
    )

    assert result["status"] == "error"
    assert result["verified"] is False
    assert result["gates"]["raw_starts_after_freeze"] is False
    assert result["snapshot"]["raw"]["pre_frozen_rows"] == 1


def test_cutover_acceptance_rejects_changed_frozen_mixed_window(pg_test, tmp_path):
    conn = psycopg2.connect(pg_test)
    _insert_qfq(conn)
    source, production, derived = _artifacts(tmp_path, conn, "qstock_test")
    conn.cursor().execute(
        "UPDATE stock_daily_qfq SET close=close+1 WHERE stock_code='001239'",
    )
    conn.commit()
    conn.close()

    result = run_qfq_cutover_acceptance(
        source_manifest=str(source), production_report=str(production),
        derived_manifest=str(derived), report_dir=str(tmp_path / "cutover"),
    )

    assert result["status"] == "error"
    assert result["gates"]["mixed_windows_preserved"] is False
    assert result["snapshot"]["mixed_quarantine"][0]["frozen_hash_preserved"] is False


def test_cutover_acceptance_rejects_stale_derived_rows(pg_test, tmp_path):
    conn = psycopg2.connect(pg_test)
    _insert_qfq(conn)
    source, production, derived = _artifacts(tmp_path, conn, "qstock_test")
    conn.cursor().execute(
        "UPDATE strong_stocks SET latest_price=latest_price+1 WHERE trade_date=%s",
        (END,),
    )
    conn.commit()
    conn.close()

    result = run_qfq_cutover_acceptance(
        source_manifest=str(source), production_report=str(production),
        derived_manifest=str(derived), report_dir=str(tmp_path / "cutover"),
    )

    assert result["status"] == "error"
    assert result["gates"]["derived_full_verify"] is False
    assert result["derived"]["verify"]["all_passed"] is False


def test_cutover_acceptance_discloses_pending_while_rejecting_stale_inputs(pg_test, tmp_path):
    conn = psycopg2.connect(pg_test)
    _insert_qfq(conn)
    source, production, derived = _artifacts(tmp_path, conn, "qstock_test")
    conn.cursor().execute(
        "INSERT INTO stock_daily_qfq (stock_code, trade_date, close, adjustflag,"
        " source, value_origin, qfq_anchor_date, adjustment_status) VALUES"
        " ('000002', %s, 1, 2, 'baostock', 'raw_identity', %s, 'reanchor_pending')",
        (END, END),
    )
    conn.commit()
    qfq, _ = _counts(conn)
    report = json.loads(production.read_text())
    report["qfq"].update({
        "rows": qfq[0], "stocks": qfq[1], "adjustflag_2_rows": qfq[4],
        "pending_rows": qfq[6], "usable_qfq_stocks": 4,
    })
    production.write_text(json.dumps(report))
    conn.close()

    result = run_qfq_cutover_acceptance(
        source_manifest=str(source), production_report=str(production),
        derived_manifest=str(derived), report_dir=str(tmp_path / "cutover"),
    )

    assert result["status"] == "error", result
    assert result["gates"]["derived_effective_inputs"] is False
    assert result["snapshot"]["qfq"]["pending_rows"] == 1
    assert result["snapshot"]["pending"] == [{
        "stock_code": "000002", "event_date": END, "reason": "reanchor_pending",
    }]


def test_cutover_acceptance_cli_maps_arguments_and_exit_code(monkeypatch, capsys, tmp_path):
    called = {}

    def fake_run(**kwargs):
        called.update(kwargs)
        return {
            "status": "ok", "verified": True, "production_cutover": False,
            "snapshot": {"stock_coverage": [{"stock_code": "600519"}]},
            "derived": {"verify": {"all_passed": True}, "sample": {"all_passed": True}},
        }

    monkeypatch.setattr(scheduler, "run_qfq_cutover_acceptance", fake_run)
    rc = scheduler.main([
        "qfq-cutover-acceptance", "--source-manifest", "source.json",
        "--production-report", "production.json", "--derived-manifest", "derived.json",
        "--report-dir", str(tmp_path),
    ])

    assert rc == 0
    assert called == {
        "source_manifest": "source.json", "production_report": "production.json",
        "derived_manifest": "derived.json", "report_dir": str(tmp_path),
    }
    assert json.loads(capsys.readouterr().out) == {
        "status": "ok", "job": "qfq-cutover-acceptance",
        "verified": True, "production_cutover": False,
        "snapshot_path": str(tmp_path / "snapshot.json"),
        "derived": {"verify_passed": True, "sample_passed": True},
    }
