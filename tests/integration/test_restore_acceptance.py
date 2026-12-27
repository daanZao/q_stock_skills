import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import psycopg2
import pytest
from psycopg2 import sql
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT, make_dsn

from qstock_cli import scheduler
from qstock_cli.ddl import ensure_schema
from qstock_core.read_model.catalog import list_tables
from qstock_core.runtime.pg_tools import pg_tool
from qstock_cli.repository import replace_daily_qfq
from tests.support.pg import TEST_DB


@pytest.fixture
def restore_target():
    name = "qstock_test_restore_acceptance"
    maintenance = os.environ.get("QSTOCK_TEST_MAINT_DSN", "postgresql://localhost/postgres")
    conn = psycopg2.connect(maintenance)
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
            (name,),
        )
        cur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
        cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    params = dict(conn.info.dsn_parameters)
    params["dbname"] = name
    dsn = make_dsn(**params)
    conn.close()
    yield dsn
    conn = psycopg2.connect(maintenance)
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
            (name,),
        )
        cur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
    conn.close()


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


def _seed_frequency_tables(conn, code="600519"):
    """#367：三张多频率表各 1 行，纳入 40 表备份/恢复保真往返验证。"""
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_minute60_raw (stock_code, trade_date, bar_time,"
            " source) VALUES (%s, '20260105', '20260105103000000', 'baostock')",
            (code,),
        )
        cur.execute(
            "INSERT INTO stock_minute60_qfq (stock_code, trade_date, bar_time,"
            " source, value_origin) VALUES (%s, '20260105',"
            " '20260105103000000', 'baostock', 'raw_identity')",
            (code,),
        )
        cur.execute(
            "INSERT INTO stock_weekly_qfq (stock_code, trade_date, source,"
            " value_origin) VALUES (%s, '20240105', 'local_derived',"
            " 'local_derived')",
            (code,),
        )
    conn.commit()


def _seed_mx_tables(conn, code="300308"):
    """#442：妙想两表各 1 行，纳入 40 表备份/恢复保真往返验证。"""
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO consensus_forecast (stock_code, as_of_date,"
            " target_fiscal_year, net_profit_forecast_wan, yoy_pct, query_version)"
            " VALUES (%s, '20261224', 2026, 3394284.9167, 103.3844,"
            " 'mx-consensus-v1')",
            (code,),
        )
        cur.execute(
            "INSERT INTO stock_fund_flow (trade_date, stock_code,"
            " main_net_inflow_wan, super_large_net_inflow_wan, as_of_ts, reason)"
            " VALUES ('20261224', %s, 50008.7680, 50416.4848,"
            " '2026-12-24 15:30:00+08', 'new_in')",
            (code,),
        )
    conn.commit()


def test_restore_backup_captures_schema_samples_and_valid_dump(pg_test, tmp_path, capsys):
    conn = psycopg2.connect(pg_test)
    _seed_qfq(conn)
    conn.close()
    report_dir = tmp_path / "restore-acceptance"

    rc = scheduler.main([
        "restore-backup", "--report-dir", str(report_dir), "--seed", "221",
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 0, payload
    assert payload == {
        "status": "ok",
        "job": "restore-backup",
        "report_dir": str(report_dir),
        "source_database": TEST_DB,
        "tables": 40,
        "upstream_requests": 0,
    }
    dump = report_dir / "backup.dump"
    subprocess.run(
        [pg_tool("pg_restore"), "--list", str(dump)],
        check=True, capture_output=True, text=True,
    )
    manifest = json.loads((report_dir / "backup-manifest.json").read_text())
    assert manifest["status"] == "ok"
    assert manifest["source_database"] == TEST_DB
    assert manifest["seed"] == 221
    assert manifest["sample_size"] == 20
    assert manifest["upstream_requests"] == 0
    assert manifest["backup"]["sha256"] == hashlib.sha256(dump.read_bytes()).hexdigest()
    assert len(manifest["tables"]) == 40
    conn = psycopg2.connect(pg_test)
    assert set(manifest["tables"]) == set(list_tables(conn))
    conn.close()
    qfq = manifest["tables"]["stock_daily_qfq"]
    assert qfq["key_columns"] == ["stock_code", "trade_date"]
    assert qfq["rows"] == 1
    for table in ("stock_minute60_raw", "stock_minute60_qfq", "stock_weekly_qfq",
                  "consensus_forecast", "stock_fund_flow", "index_minute60"):
        assert table in manifest["tables"]
    assert manifest["tables"]["stock_minute60_qfq"]["key_columns"] == [
        "stock_code", "trade_date", "bar_time",
    ]
    assert manifest["tables"]["stock_weekly_qfq"]["key_columns"] == [
        "stock_code", "trade_date",
    ]
    assert qfq["samples"][0]["key"] == {
        "stock_code": "600519", "trade_date": "20240103",
    }
    assert len(qfq["samples"][0]["row_hash"]) == 64
    assert qfq["schema"]["columns"][0]["name"] == "stock_code"
    assert any(
        "PRIMARY KEY" in constraint["definition"]
        for constraint in qfq["schema"]["constraints"]
    )
    assert manifest["tables"]["conclusions"]["rows"] == 0
    assert manifest["tables"]["conclusions"]["samples"] == []


def test_restore_backup_spreads_fixed_seed_samples(pg_test, tmp_path, capsys):
    conn = psycopg2.connect(pg_test)
    for code in ("000001", "600519"):
        rows = [{
            "stock_code": code,
            "trade_date": f"202401{day:02d}",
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
        } for day in range(1, 31)]
        replace_daily_qfq(conn, code, "20240101", "20240130", rows, "baostock")
    conn.close()

    rc = scheduler.main([
        "restore-backup", "--report-dir", str(tmp_path / "restore-acceptance"),
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 0, payload
    manifest = json.loads((tmp_path / "restore-acceptance" / "backup-manifest.json").read_text())
    samples = manifest["tables"]["stock_daily_qfq"]["samples"]
    assert len(samples) == 20
    assert {sample["key"]["stock_code"] for sample in samples} == {"000001", "600519"}


def test_restore_verify_rejects_non_empty_target(
    pg_test, restore_target, tmp_path, monkeypatch, capsys,
):
    conn = psycopg2.connect(pg_test)
    _seed_qfq(conn)
    conn.close()
    report_dir = tmp_path / "restore-acceptance"
    assert scheduler.main(["restore-backup", "--report-dir", str(report_dir)]) == 0
    capsys.readouterr()
    conn = psycopg2.connect(restore_target)
    ensure_schema(conn)
    conn.close()
    monkeypatch.setenv("PG_DSN", restore_target)

    rc = scheduler.main(["restore-verify", "--report-dir", str(report_dir)])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["status"] == "error"
    assert payload["error_kind"] == "restore_target_not_empty"
    report = json.loads((report_dir / "restore-report.json").read_text())
    assert report["status"] == "error"
    assert report["error_kind"] == "restore_target_not_empty"
    assert report["upstream_requests"] == 0


def test_restore_verify_restores_schema_and_sample_hashes(
    pg_test, restore_target, tmp_path, monkeypatch, capsys,
):
    conn = psycopg2.connect(pg_test)
    _seed_qfq(conn)
    _seed_frequency_tables(conn)
    _seed_mx_tables(conn)
    conn.close()
    report_dir = tmp_path / "restore-acceptance"
    assert scheduler.main(["restore-backup", "--report-dir", str(report_dir)]) == 0
    capsys.readouterr()
    monkeypatch.setenv("PG_DSN", restore_target)
    monkeypatch.setenv("MCP_PG_DSN", restore_target)

    mcp_server = str(Path(sys.executable).with_name("qstock-mcp"))
    rc = scheduler.main([
        "restore-verify", "--report-dir", str(report_dir), "--mcp-server", mcp_server,
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 0, payload
    assert payload["status"] == "ok"
    assert payload["job"] == "restore-verify"
    assert payload["target_database"] == "qstock_test_restore_acceptance"
    assert payload["mcp_tools"] == 8
    assert payload["upstream_requests"] == 0
    report = json.loads((report_dir / "restore-report.json").read_text())
    assert report["status"] == "ok"
    assert report["source_database"] == TEST_DB
    assert report["target_database"] == "qstock_test_restore_acceptance"
    assert report["backup_manifest_sha256"] == hashlib.sha256(
        (report_dir / "backup-manifest.json").read_bytes()
    ).hexdigest()
    assert report["schema_check"]["status"] == "ok"
    assert report["schema_check"]["tables"] == 40
    assert report["schema_check"]["mismatches"] == []
    assert report["sample_check"]["status"] == "ok"
    assert report["sample_check"]["tables"] == 40
    assert report["sample_check"]["sampled_rows"] == 6
    assert report["sample_check"]["mismatches"] == []
    for table in ("stock_minute60_raw", "stock_minute60_qfq", "stock_weekly_qfq",
                  "consensus_forecast", "stock_fund_flow"):
        table_result = report["sample_check"]["table_results"][table]
        assert table_result["status"] == "ok"
        assert table_result["rows"] == 1
        assert table_result["samples"] == 1
    assert report["mcp_check"] == {
        "status": "ok",
        "tools": 8,
        "failures": [],
        "results": "mcp-queries.json",
        "upstream_requests": 0,
    }
    mcp_results = json.loads((report_dir / "mcp-queries.json").read_text())
    assert [call["tool"] for call in mcp_results["calls"]] == [
        "query_daily_qfq",
        "query_index_daily",
        "query_sw_board_daily",
        "query_snapshot",
        "query_board_data",
        "query_collection_log",
        "query_news",
        "query_conclusions",
    ]
    assert all(call["response"]["status"] == "ok" for call in mcp_results["calls"])
    assert mcp_results["calls"][0]["response"]["count"] == 1
    assert mcp_results["upstream_requests"] == 0
    assert report["upstream_requests"] == 0

    rc = scheduler.main([
        "qfq-restore-baseline",
        "--output", str(report_dir / "restore-baseline.json"),
        "--restore-report", str(report_dir / "restore-report.json"),
    ])
    baseline_payload = json.loads(capsys.readouterr().out)
    assert rc == 0, baseline_payload
    baseline = json.loads((report_dir / "restore-baseline.json").read_text())
    assert baseline["source"]["type"] == "postgresql_restore"
    assert baseline["source"]["restore_report_sha256"] == hashlib.sha256(
        (report_dir / "restore-report.json").read_bytes()
    ).hexdigest()
