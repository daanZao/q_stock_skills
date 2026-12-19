"""qfq 逻辑备份/恢复（#211）。"""

import gzip
import json

import psycopg2
import pytest

from qstock_cli.qfq_backup import backup_qfq, restore_qfq
from qstock_cli.qfq_backfill import run_qfq_backfill

from tests.cli.qfq_workbench import (
    END, NOW, START, FakeQfqAdapter, qfq_payload, run_backfill,
)


def _conn(dsn):
    conn = psycopg2.connect(dsn)
    conn.autocommit = False
    return conn


def test_backup_and_restore_round_trip(pg_test, tmp_path):
    adapter = FakeQfqAdapter({
        "600519": qfq_payload("600519", ["2024-01-02", "2024-01-03"]),
        "000001": qfq_payload("000001", ["2024-01-02"]),
    })
    assert run_backfill(tmp_path / "run", adapter)["status"] == "ok"

    conn = _conn(pg_test)
    try:
        backup = backup_qfq(
            conn, tmp_path / "backup", stock_codes=["600519", "000001"],
            run_id="qfq-test",
        )
        assert backup["status"] == "ok"
        assert backup["stocks"] == 2
        assert backup["rows"] == 3
        assert backup["hashes"]["600519"]

        with conn.cursor() as cur:
            cur.execute("DELETE FROM stock_daily_qfq WHERE stock_code='600519'")
            cur.execute(
                "UPDATE stock_daily_qfq SET close=close+1 WHERE stock_code='000001'"
            )
        conn.commit()

        restored = restore_qfq(conn, tmp_path / "backup")
        assert restored["status"] == "ok"
        assert restored["verification"]["ok"] is True
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM stock_daily_qfq")
            assert cur.fetchone()[0] == 3
            cur.execute(
                "SELECT count(*) FROM stock_daily_qfq WHERE stock_code='600519'"
            )
            assert cur.fetchone()[0] == 2
    finally:
        conn.close()


def test_backup_dry_run_does_not_write(pg_test, tmp_path):
    adapter = FakeQfqAdapter({"600519": qfq_payload("600519", ["2024-01-02"])})
    assert run_backfill(tmp_path / "run", adapter, codes=("600519",))["status"] == "ok"
    conn = _conn(pg_test)
    try:
        backup_qfq(conn, tmp_path / "backup", stock_codes=["600519"])
        with conn.cursor() as cur:
            cur.execute("DELETE FROM stock_daily_qfq WHERE stock_code='600519'")
        conn.commit()
        result = restore_qfq(conn, tmp_path / "backup", dry_run=True)
        assert result["dry_run"] is True
        assert result["verification"]["ok"] is False
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM stock_daily_qfq")
            assert cur.fetchone()[0] == 0
    finally:
        conn.close()


def test_restore_verification_failure_rolls_back_existing_rows(pg_test, tmp_path):
    adapter = FakeQfqAdapter({"600519": qfq_payload("600519", ["2024-01-02"])})
    assert run_backfill(tmp_path / "run", adapter, codes=("600519",))["status"] == "ok"
    conn = _conn(pg_test)
    try:
        backup_qfq(conn, tmp_path / "backup", stock_codes=["600519"])
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE stock_daily_qfq SET close=99 WHERE stock_code='600519'"
            )
        conn.commit()

        backup_path = (tmp_path / "backup").with_suffix(".json.gz")
        payload = json.loads(gzip.decompress(backup_path.read_bytes()))
        payload["hashes"]["600519"] = "0" * 64
        backup_path.write_bytes(gzip.compress(json.dumps(payload).encode(), mtime=0))

        with pytest.raises(ValueError, match="恢复核验失败"):
            restore_qfq(conn, backup_path)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT close FROM stock_daily_qfq WHERE stock_code='600519'"
            )
            assert cur.fetchone()[0] == 99
    finally:
        conn.close()


def test_run_writes_backup_when_requested(pg_test, tmp_path):
    adapter = FakeQfqAdapter({"600519": qfq_payload("600519", ["2024-01-02"])})
    run_dir = tmp_path / "run"
    backup_dir = tmp_path / "backup"
    out = run_qfq_backfill(
        codes=["600519"], start=START, end=END, report_dir=str(run_dir),
        backup_dir=str(backup_dir), adapters=[adapter], throttle=0, now=NOW,
    )
    assert out["status"] == "ok", out
    assert (backup_dir / "backup.json").exists()
    meta = json.loads((backup_dir / "backup.json").read_text())
    assert meta["status"] == "ok"
    assert meta["run_id"] == out["run_id"]
    assert list(backup_dir.glob("qfq_backup_*.json.gz"))


def test_cli_restore_dry_run_then_restore(pg_test, tmp_path, capsys):
    from qstock_cli import scheduler

    adapter = FakeQfqAdapter({"600519": qfq_payload("600519", ["2024-01-02"])})
    run_dir = tmp_path / "run"
    backup_dir = tmp_path / "backup"
    out = run_qfq_backfill(
        codes=["600519"], start=START, end=END, report_dir=str(run_dir),
        adapters=[adapter], throttle=0, now=NOW,
    )
    assert out["status"] == "ok"
    conn = psycopg2.connect(pg_test)
    try:
        backup_qfq(conn, backup_dir, stock_codes=["600519"])
        with conn.cursor() as cur:
            cur.execute("DELETE FROM stock_daily_qfq WHERE stock_code='600519'")
        conn.commit()
    finally:
        conn.close()

    rc = scheduler.main([
        "qfq-restore", "--backup", str(backup_dir), "--dry-run",
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["dry_run"] is True
    assert payload["verification"]["ok"] is False

    rc = scheduler.main(["qfq-restore", "--backup", str(backup_dir)])
    assert rc == 0
    capsys.readouterr()
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM stock_daily_qfq")
            assert cur.fetchone()[0] == 1
    finally:
        conn.close()
