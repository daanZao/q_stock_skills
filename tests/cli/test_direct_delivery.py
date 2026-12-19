"""直接接口数据冻结导出与跨库恢复（#223）。"""

import csv
import gzip
import hashlib
import json
import os
from pathlib import Path

import psycopg2
import pytest
from psycopg2 import sql
from psycopg2.extensions import make_dsn

from qstock_core.domain.fields import BOARD_FIELDS, ZT_POOL_FIELDS
from qstock_core.utils.json_safe import json_safe
from qstock_cli.adapters.baostock_adapter import map_qfq_rows
from qstock_cli.ddl import ensure_schema
from qstock_cli.direct_delivery import run_direct_export, run_direct_restore
from qstock_cli.ledger import record_collection
from qstock_cli.qfq_backfill import (
    FIELDS,
    business_hash,
    db_identity,
    response_sha256,
    run_qfq_backfill,
)
from qstock_cli.repository import insert_qfq_commit, replace_daily_qfq_rows, upsert_board_history, upsert_board_rows, upsert_stock_list
from qstock_core.read_model.repository import select_qfq_business_rows

from tests.support.pg import MAINT_DSN
from tests.cli.qfq_workbench import (
    END, NOW, FakeQfqAdapter, qfq_payload,
)


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _acceptance(report_dir: Path, *, verified: bool = True) -> Path:
    _write_json(report_dir / "final-summary.json", {
        "status": "ok" if verified else "error",
        "verified": verified,
        "allow_223": verified,
        "code_complete": True,
        "data_processing_complete": verified,
        "hard_acceptance_verified": verified,
    })
    _write_json(report_dir / "postflight.json", {
        "status": "ok" if verified else "error",
        "pending_rows": 0,
        "qfq_max_date": END,
        "upstream_requests": 0,
    })
    return report_dir


def _seed_qfq(pg_test: str, tmp_path: Path) -> tuple[Path, Path]:
    conn = psycopg2.connect(pg_test)
    upsert_stock_list(conn, [{"stock_code": "600519", "stock_name": "贵州茅台"}], "fake")
    conn.close()
    lineage = tmp_path / "lineage"
    adapter = FakeQfqAdapter({
        "600519": qfq_payload("600519", ["2026-11-18", "2026-11-19"]),
    })
    result = run_qfq_backfill(
        codes=["600519"], start="20120101", end=END,
        report_dir=str(lineage), adapters=[adapter], throttle=0, now=NOW,
    )
    assert result["status"] == "ok", result
    return lineage, _acceptance(tmp_path / "acceptance")


def _seed_mixed_qfq(pg_test: str, tmp_path: Path) -> tuple[Path, Path, Path, str]:
    conn = psycopg2.connect(pg_test)
    upsert_stock_list(
        conn,
        [
            {"stock_code": "000001", "stock_name": "平安银行"},
            {"stock_code": "600519", "stock_name": "贵州茅台"},
        ],
        "fake",
    )
    identity = db_identity(conn)
    conn.close()
    lineage = tmp_path / "lineage"
    adapter = FakeQfqAdapter({
        "600519": qfq_payload("600519", ["2026-11-18", "2026-11-19"]),
        "000001": qfq_payload("000001", ["2026-11-18", "2026-11-19"]),
    })
    result = run_qfq_backfill(
        codes=["000001", "600519"], start="20120101", end=END,
        report_dir=str(lineage), adapters=[adapter], throttle=0, now=NOW,
    )
    assert result["status"] == "ok", result
    backfill_manifest = json.loads((lineage / "manifest.json").read_text())

    mixed_run_id = "qfq-20261205T035137Z-8f15916a"
    mixed_report = tmp_path / "mixed-lineage"
    _write_json(mixed_report / "manifest.json", {
        "schema_version": 1,
        "issue": "226",
        "command": "qfq-mixed-import",
        "run_id": mixed_run_id,
        "created_at": "2026-12-05T03:51:37+00:00",
        "db_identity": identity,
        "source_run_id": backfill_manifest["run_id"],
        "source_report": str(lineage),
        "start": "20120101",
        "end": END,
        "codes": ["000001"],
        "requests": 0,
    })

    days = ["2026-11-18", "2026-11-19"]
    raw_rows = [
        [
            day, "sz.000001", "10.1234567891", "11.1234567891",
            "9.1234567891", "10.1234567891", "9.8765432109", "1000",
            "123456.7890", str(flag), "1.25", "1", "0.50", "0",
        ]
        for day, flag in zip(days, (3, 2))
    ]
    mapped = map_qfq_rows(list(FIELDS), raw_rows)
    digest = response_sha256(FIELDS, raw_rows, 1)
    rows = [
        {
            **row,
            "source": "baostock",
            "value_origin": "upstream_qfq",
            "qfq_anchor_date": None,
            "adjustment_status": None,
        }
        for row in sorted(mapped, key=lambda item: item["trade_date"])
    ]
    target_hash = business_hash(rows)
    stock_dir = mixed_report / "stocks" / "000001"
    stock_dir.mkdir(parents=True)
    with gzip.open(stock_dir / "response.json.gz", "wt") as fh:
        json.dump(json_safe({
            "stock_code": "000001",
            "start": "20120101",
            "end": END,
            "fields": list(FIELDS),
            "raw_rows": raw_rows,
            "mapped_rows": mapped,
            "pages": 1,
            "response_sha256": digest,
        }), fh)
    _write_json(stock_dir / "validation.json", {
        "stock_code": "000001",
        "ok": True,
        "count": len(rows),
        "first_date": "20261118",
        "last_date": END,
        "anchor": None,
        "mixed_adjustflag": True,
        "response_sha256": digest,
        "target_hash": target_hash,
    })
    _write_json(stock_dir / "commit.json", {
        "state": "committed",
        "run_id": mixed_run_id,
        "target_hash": target_hash,
        "rows": len(rows),
        "first_date": "20261118",
        "last_date": END,
        "anchor_date": None,
    })

    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM qfq_backfill_commit WHERE stock_code=%s",
                ("000001",),
            )
            replace_daily_qfq_rows(
                cur, "000001", "20120101", END, rows, "baostock", anchor=None,
            )
            insert_qfq_commit(
                cur, run_id=mixed_run_id, stock_code="000001",
                target_hash=target_hash, pre_hash=None, rows=len(rows),
                first_date="20261118", last_date=END, anchor_date=None,
                window_start="20120101", window_end=END,
            )
        conn.commit()
    finally:
        conn.close()
    return lineage, mixed_report, _acceptance(tmp_path / "acceptance"), mixed_run_id


def test_qfq_export_accepts_historical_mixed_import_lineage(pg_test, tmp_path):
    lineage, mixed_lineage, acceptance, mixed_run_id = _seed_mixed_qfq(pg_test, tmp_path)
    report_dir = tmp_path / "delivery"

    result = run_direct_export(
        family="qfq",
        report_dir=str(report_dir),
        lineage_reports=[str(lineage), str(mixed_lineage)],
        acceptance_report=str(acceptance),
        now=NOW,
    )

    assert result["status"] == "ok", result
    manifest = result["manifest"]
    assert mixed_run_id in manifest["lineage_run_ids"]
    assert manifest["counts"] == {
        "stocks": 2,
        "rows": 4,
        "usable_qfq_stocks": 1,
        "mixed_quarantine_stocks": 1,
        "adjustflag_2_rows": 3,
        "adjustflag_3_rows": 1,
        "pending_rows": 0,
    }
    history_manifest = json.loads(
        (report_dir / "families/qfq/lineage" / mixed_run_id / "manifest.json").read_text()
    )
    assert history_manifest["command"] == "qfq-mixed-import"
    quarantine = json.loads(
        (report_dir / "families/qfq/mixed_quarantine.json").read_text()
    )
    assert [row["stock_code"] for row in quarantine["rows"]] == ["000001"]
    evidence = [
        json.loads(line)
        for line in (report_dir / "families/qfq/evidence_index.jsonl").read_text().splitlines()
    ]
    mixed_evidence = [entry for entry in evidence if entry["run_id"] == mixed_run_id]
    assert [entry["stock_code"] for entry in mixed_evidence] == ["000001"]
    assert mixed_evidence[0]["mixed_adjustflag"] is True


def test_qfq_export_freezes_result_rows_universe_and_evidence(pg_test, tmp_path):
    lineage, acceptance = _seed_qfq(pg_test, tmp_path)
    report_dir = tmp_path / "delivery"

    result = run_direct_export(
        family="qfq",
        report_dir=str(report_dir),
        lineage_reports=[str(lineage)],
        acceptance_report=str(acceptance),
        now=NOW,
    )

    assert result["status"] == "ok", result
    assert result["stage"] == "exported"
    assert result["delivery_complete"] is False
    manifest = json.loads((report_dir / "families/qfq/manifest.json").read_text())
    assert manifest["window"] == {"start": "20120101", "end": END}
    assert manifest["archive_complete"] is True
    assert manifest["production_candidate"] is False
    assert manifest["universe"]["codes"] == ["600519"]
    assert manifest["counts"] == {
        "stocks": 1,
        "rows": 2,
        "usable_qfq_stocks": 1,
        "mixed_quarantine_stocks": 0,
        "adjustflag_2_rows": 2,
        "adjustflag_3_rows": 0,
        "pending_rows": 0,
    }
    with (report_dir / "families/qfq/stock_manifest.csv").open(newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["stock_code"] == "600519"
    assert rows[0]["rows"] == "2"
    assert rows[0]["first_date"] == "20261118"
    assert rows[0]["last_date"] == END
    assert rows[0]["adjustflag_distribution"] == "2:2;3:0"
    assert len(rows[0]["business_sha256"]) == 64
    evidence = list((report_dir / "families/qfq/evidence").glob("*/600519/response.json.gz"))
    assert len(evidence) == 1
    with gzip.open(report_dir / "families/qfq/data/stocks/600519.jsonl.gz", "rt") as fh:
        header = json.loads(fh.readline())
        exported_rows = [json.loads(line) for line in fh]
    assert header["table"] == "stock_daily_qfq"
    assert header["columns"][-2:] == ["created_at", "updated_at"]
    assert len(exported_rows) == 2


@pytest.fixture
def restore_dsn():
    name = f"qstock_test_direct_restore_{os.getpid()}"
    maint = psycopg2.connect(MAINT_DSN)
    maint.autocommit = True
    with maint.cursor() as cur:
        cur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
        cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    params = dict(maint.info.dsn_parameters)
    params["dbname"] = name
    maint.close()
    dsn = make_dsn(**params)
    conn = psycopg2.connect(dsn)
    ensure_schema(conn)
    conn.close()
    try:
        yield dsn
    finally:
        maint = psycopg2.connect(MAINT_DSN)
        maint.autocommit = True
        with maint.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=%s",
                (name,),
            )
            cur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
        maint.close()


def _export(pg_test, tmp_path):
    lineage, acceptance = _seed_qfq(pg_test, tmp_path)
    report_dir = tmp_path / "delivery"
    result = run_direct_export(
        family="qfq", report_dir=str(report_dir), lineage_reports=[str(lineage)],
        acceptance_report=str(acceptance), now=NOW,
    )
    assert result["status"] == "ok", result
    return report_dir


def test_qfq_restore_cross_database_dry_run_then_commit(pg_test, restore_dsn, tmp_path):
    report_dir = _export(pg_test, tmp_path)

    source = psycopg2.connect(pg_test)
    with source.cursor() as cur:
        cur.execute("SELECT trade_date, created_at, updated_at FROM stock_daily_qfq ORDER BY trade_date")
        expected_timestamps = {row[0]: row[1:] for row in cur.fetchall()}
    source.close()

    dry = run_direct_restore(
        family="qfq", report_dir=str(report_dir), target_dsn=restore_dsn,
        dry_run=True, now=NOW,
    )
    assert dry["status"] == "ok", dry
    assert dry["dry_run"] is True
    assert dry["verification"]["stocks"] == 1
    conn = psycopg2.connect(restore_dsn)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM stock_daily_qfq")
        assert cur.fetchone()[0] == 0
    conn.close()

    restored = run_direct_restore(
        family="qfq", report_dir=str(report_dir), target_dsn=restore_dsn, now=NOW,
    )
    assert restored["status"] == "ok", restored
    assert restored["stage"] == "restored"
    assert restored["verification"]["rows"] == 2
    conn = psycopg2.connect(restore_dsn)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM stock_daily_qfq")
        assert cur.fetchone()[0] == 2
        cur.execute("SELECT count(*) FROM qfq_backfill_commit")
        assert cur.fetchone()[0] == 1
        cur.execute("SELECT count(*) FROM stock_list")
        assert cur.fetchone()[0] == 1
        cur.execute("SELECT trade_date, created_at, updated_at FROM stock_daily_qfq ORDER BY trade_date")
        assert {row[0]: row[1:] for row in cur.fetchall()} == expected_timestamps
    actual = select_qfq_business_rows(conn, "600519", "20120101", END)
    assert business_hash(actual) == restored["verification"]["stock_hashes"]["600519"]
    conn.close()

    conflict = run_direct_restore(
        family="qfq", report_dir=str(report_dir), target_dsn=restore_dsn, now=NOW,
    )
    assert conflict["status"] == "error"
    assert conflict["error_kind"] == "target_conflict"


def test_qfq_restore_post_write_hash_failure_rolls_back(pg_test, restore_dsn, tmp_path):
    report_dir = _export(pg_test, tmp_path)
    conn = psycopg2.connect(restore_dsn)
    with conn.cursor() as cur:
        cur.execute("""
            CREATE FUNCTION corrupt_qfq_close() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                NEW.close = NEW.close + 1;
                RETURN NEW;
            END $$;
            CREATE TRIGGER corrupt_qfq_close BEFORE INSERT ON stock_daily_qfq
            FOR EACH ROW EXECUTE FUNCTION corrupt_qfq_close()
        """)
    conn.commit()
    conn.close()

    result = run_direct_restore(
        family="qfq", report_dir=str(report_dir), target_dsn=restore_dsn, now=NOW,
    )
    assert result["status"] == "error"
    assert result["error_kind"] == "restore_verification_failed"
    conn = psycopg2.connect(restore_dsn)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM stock_daily_qfq")
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT count(*) FROM qfq_backfill_commit")
        assert cur.fetchone()[0] == 0
    conn.close()


def test_qfq_restore_rejects_newer_target_as_stale(pg_test, restore_dsn, tmp_path):
    report_dir = _export(pg_test, tmp_path)
    conn = psycopg2.connect(restore_dsn)
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO stock_daily_qfq (
                stock_code, trade_date, close, source, value_origin
            ) VALUES ('600519', '20261120', 99, 'fake', 'raw_identity')
        """)
    conn.commit()
    conn.close()

    result = run_direct_restore(
        family="qfq", report_dir=str(report_dir), target_dsn=restore_dsn, now=NOW,
    )
    assert result["status"] == "error"
    assert result["error_kind"] == "stale_artifact"


def _seed_sw(pg_test):
    conn = psycopg2.connect(pg_test)
    common = {
        "board_type": "industry_l1", "board_code": "110000", "board_name": "农林牧渔",
        "latest_price": 100.0, "change_percent": 1.0, "amount": 1234.0,
    }
    upsert_board_history(conn, [{**common, "trade_date": "20261118"}], "swsresearch")
    upsert_board_rows(
        conn, "market_boards", "trade_date", ("board_type", "board_name"),
        BOARD_FIELDS, END, [{**common, "trade_date": END}],
    )
    for day in ("20261118", END):
        record_collection(
            conn, trade_date=day, section="boards", status="ok", source="swsresearch",
            rows=1, detail="sw-backfill" if day == "20261118" else "current",
        )
    conn.close()


def test_sw_export_separates_trend_history_from_current(pg_test, tmp_path):
    _seed_sw(pg_test)
    result = run_direct_export(
        family="sw", report_dir=str(tmp_path / "delivery"),
        start="20261118", end=END, now=NOW,
    )
    assert result["status"] == "ok", result
    manifest = result["manifest"]
    assert manifest["archive_complete"] is True
    assert manifest["production_candidate"] is True
    assert manifest["counts"] == {"rows": 2, "trend_rows": 1, "current_rows": 1}
    assert manifest["sources"] == {"history": "swsresearch trend", "current": "swsresearch current"}
    assert manifest["coverage"]["current_date"] == END
    assert manifest["first_date"] == "20261118"
    assert manifest["last_date"] == END


def _seed_zt(pg_test, days=("20261118", END)):
    conn = psycopg2.connect(pg_test)
    for day in days:
        rows = [{
            "trade_date": day, "pool_type": "zt", "stock_code": "600519",
            "stock_name": "贵州茅台", "latest_price": 10.0, "sealed_amount": 12.0,
        }]
        upsert_board_rows(
            conn, "zt_pool", "trade_date", ("pool_type", "stock_code"),
            ZT_POOL_FIELDS, day, rows,
        )
        record_collection(
            conn, trade_date=day, section="zt_pool", status="ok", source="ths",
            rows=1, detail=None,
        )
    conn.close()


def test_zt_pool_export_requires_daily_ths_ledger_evidence(pg_test, tmp_path):
    _seed_zt(pg_test)
    result = run_direct_export(
        family="zt_pool", report_dir=str(tmp_path / "delivery"),
        start="20261118", end=END, now=NOW,
    )
    assert result["status"] == "ok", result
    assert result["manifest"]["archive_complete"] is True
    assert result["manifest"]["production_candidate"] is False
    assert result["manifest"]["coverage"]["trading_days"] == 2
    assert result["manifest"]["coverage"]["covered_days"] == 2
    assert result["manifest"]["counts"]["rows"] == 2
    assert result["manifest"]["first_date"] == "20261118"
    assert result["manifest"]["last_date"] == END
    assert result["manifest"]["ledger_first_date"] == "20261118"
    assert result["manifest"]["ledger_last_date"] == END

    missing = run_direct_export(
        family="zt_pool", report_dir=str(tmp_path / "missing"),
        start="20261117", end=END, now=NOW,
    )
    assert missing["status"] == "error"
    assert missing["error_kind"] == "coverage_incomplete"


def _seed_reference(pg_test):
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("INSERT INTO sw_industry_meta (industry_code, name, level) VALUES ('110000', '农林牧渔', 1)")
        cur.execute("""
            INSERT INTO sw_industry_class (source_system, stock_code, board_code, effective_date)
            VALUES ('sw', '600519', '110000', '2020-01-01')
        """)
    conn.commit()
    conn.close()


def test_other_families_restore_into_empty_cross_database(pg_test, restore_dsn, tmp_path):
    _seed_sw(pg_test)
    _seed_zt(pg_test)
    _seed_reference(pg_test)
    report_dir = tmp_path / "delivery"
    for family in ("sw", "zt_pool", "reference"):
        result = run_direct_export(
            family=family, report_dir=str(report_dir),
            start="20261118", end=END, now=NOW,
        )
        assert result["status"] == "ok", result
        restored = run_direct_restore(
            family=family, report_dir=str(report_dir), target_dsn=restore_dsn,
            now=NOW,
        )
        assert restored["status"] == "ok", restored

    conn = psycopg2.connect(restore_dsn)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM market_boards")
        assert cur.fetchone()[0] == 2
        cur.execute("SELECT count(*) FROM zt_pool")
        assert cur.fetchone()[0] == 2
        cur.execute("SELECT count(*) FROM collection_log")
        assert cur.fetchone()[0] == 4
        cur.execute("SELECT count(*) FROM sw_industry_class")
        assert cur.fetchone()[0] == 1
        cur.execute("SELECT count(*) FROM sw_industry_meta")
        assert cur.fetchone()[0] == 1
    conn.close()


def test_cli_direct_export_and_restore(pg_test, restore_dsn, tmp_path, monkeypatch, capsys):
    from qstock_cli import scheduler

    lineage, acceptance = _seed_qfq(pg_test, tmp_path)
    report_dir = tmp_path / "delivery"
    rc = scheduler.main([
        "direct-export", "--family", "qfq", "--report-dir", str(report_dir),
        "--lineage-report", str(lineage), "--acceptance-report", str(acceptance),
    ])
    assert rc == 0
    exported = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert exported["status"] == "ok"
    assert exported["family"] == "qfq"

    monkeypatch.setenv("PG_DSN", restore_dsn)
    rc = scheduler.main([
        "direct-restore", "--family", "qfq", "--report-dir", str(report_dir),
        "--dry-run",
    ])
    assert rc == 0
    restored = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert restored["status"] == "ok"
    assert restored["dry_run"] is True
    assert restored["verification"]["rows"] == 2


def test_qfq_export_rejects_pending_rows(pg_test, tmp_path):
    lineage, acceptance = _seed_qfq(pg_test, tmp_path)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("""
            UPDATE stock_daily_qfq SET adjustment_status='reanchor_pending'
            WHERE stock_code='600519' AND trade_date=%s
        """, (END,))
    conn.commit()
    conn.close()
    result = run_direct_export(
        family="qfq", report_dir=str(tmp_path / "delivery"),
        lineage_reports=[str(lineage)], acceptance_report=str(acceptance), now=NOW,
    )
    assert result["status"] == "error"
    assert result["error_kind"] == "pending_blocked"


def test_qfq_export_rejects_unverified_acceptance(pg_test, tmp_path):
    lineage, _ = _seed_qfq(pg_test, tmp_path)
    acceptance = _acceptance(tmp_path / "blocked-acceptance", verified=False)
    result = run_direct_export(
        family="qfq", report_dir=str(tmp_path / "delivery"),
        lineage_reports=[str(lineage)], acceptance_report=str(acceptance), now=NOW,
    )
    assert result["status"] == "error"
    assert result["error_kind"] == "acceptance_blocked"


def test_qfq_export_requires_mixed_response_commit_evidence(pg_test, tmp_path):
    lineage, acceptance = _seed_qfq(pg_test, tmp_path)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("""
            UPDATE stock_daily_qfq SET adjustflag=3, qfq_anchor_date=NULL
            WHERE stock_code='600519'
        """)
    conn.commit()
    conn.close()
    result = run_direct_export(
        family="qfq", report_dir=str(tmp_path / "delivery"),
        lineage_reports=[str(lineage)], acceptance_report=str(acceptance), now=NOW,
    )
    assert result["status"] == "error"
    assert result["error_kind"] == "missing_mixed_evidence"


def test_qfq_export_rejects_source_newer_than_acceptance(pg_test, tmp_path):
    lineage, acceptance = _seed_qfq(pg_test, tmp_path)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO stock_daily_qfq (stock_code, trade_date, close, source, value_origin)
            VALUES ('600519', '20261120', 10, 'fake', 'raw_identity')
        """)
    conn.commit()
    conn.close()
    result = run_direct_export(
        family="qfq", report_dir=str(tmp_path / "delivery"),
        lineage_reports=[str(lineage)], acceptance_report=str(acceptance), now=NOW,
    )
    assert result["status"] == "error"
    assert result["error_kind"] == "stale_acceptance"


def test_generic_restore_rejects_unregistered_manifest_table(pg_test, restore_dsn, tmp_path):
    _seed_sw(pg_test)
    report_dir = tmp_path / "delivery"
    result = run_direct_export(
        family="sw", report_dir=str(report_dir), start="20261118", end=END, now=NOW,
    )
    assert result["status"] == "ok", result
    family_dir = report_dir / "families/sw"
    manifest_path = family_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    path = family_dir / "data/stock_list.jsonl.gz"
    lines = [
        json.dumps({"schema_version": 1, "table": "stock_list", "columns": ["stock_code", "stock_name", "source"]}, sort_keys=True) + "\n",
        json.dumps(["600519", "伪造清单", "fake"]) + "\n",
    ]
    path.write_bytes(gzip.compress("".join(lines).encode(), mtime=0))
    manifest["artifacts"]["stock_list"] = {
        "relative_path": "data/stock_list.jsonl.gz",
        "columns": ["stock_code", "stock_name", "source"],
        "rows": 1,
        "content_sha256": hashlib.sha256("".join(lines).encode()).hexdigest(),
        "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }
    manifest_path.write_text(json.dumps(manifest))
    root_path = report_dir / "manifest.json"
    root = json.loads(root_path.read_text())
    root["families"]["sw"]["manifest_sha256"] = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    root_path.write_text(json.dumps(root))

    restored = run_direct_restore(
        family="sw", report_dir=str(report_dir), target_dsn=restore_dsn,
        dry_run=True, now=NOW,
    )
    assert restored["status"] == "error"
    assert restored["error_kind"] == "artifact_schema_mismatch"


def test_cli_reference_export_is_json_safe(pg_test, tmp_path, capsys):
    from qstock_cli import scheduler

    _seed_reference(pg_test)
    rc = scheduler.main([
        "direct-export", "--family", "reference", "--report-dir", str(tmp_path / "delivery"),
        "--start", "20120101", "--end", END,
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["status"] == "ok"
    versions = payload["manifest"]["versions"]
    assert versions["trading_calendar"] == "exchange-closures-v1"
    date_range = payload["manifest"]["date_ranges"]["sw_industry_class"]
    assert date_range["first_effective_date"] == "2020-01-01"
    assert date_range["last_effective_date"] == "2020-01-01"


def test_sw_partial_intermediate_requires_explicit_test_restore(pg_test, restore_dsn, tmp_path):
    conn = psycopg2.connect(pg_test)
    upsert_board_history(conn, [{
        "trade_date": "20261118", "board_type": "industry_l1", "board_code": "110000",
        "board_name": "农林牧渔", "latest_price": 100.0,
    }], "swsresearch")
    record_collection(
        conn, trade_date="20261118", section="boards", status="ok",
        source="swsresearch", rows=1, detail="sw-backfill",
    )
    conn.close()
    report_dir = tmp_path / "delivery"
    exported = run_direct_export(
        family="sw", report_dir=str(report_dir), start="20261118", end=END,
        allow_partial=True, now=NOW,
    )
    assert exported["status"] == "ok", exported
    assert exported["manifest"]["archive_complete"] is False
    assert exported["delivery_complete"] is False

    blocked = run_direct_restore(
        family="sw", report_dir=str(report_dir), target_dsn=restore_dsn, now=NOW,
    )
    assert blocked["status"] == "error"
    assert blocked["error_kind"] == "partial_archive"

    restored = run_direct_restore(
        family="sw", report_dir=str(report_dir), target_dsn=restore_dsn,
        allow_partial=True, now=NOW,
    )
    assert restored["status"] == "ok", restored
    assert restored["limited"] is True


def test_sw_published_gaps_do_not_block_direct_source_delivery(pg_test, tmp_path):
    _seed_sw(pg_test)
    result = run_direct_export(
        family="sw", report_dir=str(tmp_path / "delivery"),
        start="20261117", end=END, now=NOW,
    )
    assert result["status"] == "ok", result
    manifest = result["manifest"]
    assert manifest["archive_complete"] is True
    assert manifest["production_candidate"] is True
    assert manifest["calendar_complete"] is False
    assert manifest["limited"] is False
    assert manifest["failures"] == []
    assert manifest["coverage"]["missing_days"] == ["20261117"]
    assert manifest["counts"] == {"rows": 2, "trend_rows": 1, "current_rows": 1}
