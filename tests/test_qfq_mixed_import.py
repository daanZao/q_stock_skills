import csv
import gzip
import json

import psycopg2
import pytest

from qstock_mcp.adapters.baostock_adapter import map_qfq_rows
from qstock_mcp.adapters.base import json_safe
from qstock_mcp.qfq_backfill import FIELDS, db_identity, response_sha256
from qstock_mcp.qfq_mixed_import import run_qfq_mixed_import
from qstock_mcp.repository import select_qfq_business_rows, select_qfq_commit
from qstock_mcp.tools_daily import initialize_daily_qfq, query_daily_qfq


def _write_source_report(root, dsn, *, adjustflags=(3, 2)):
    code = "600519"
    days = ["2024-01-02", "2024-01-03", "2024-01-04"][:len(adjustflags)]
    raw_rows = []
    for day, adjustflag in zip(days, adjustflags):
        raw_rows.append([
            day, "sh.600519", "10.1234567891", "11.1234567891",
            "9.1234567891", "10.1234567891", "9.8765432109", "1000",
            "123456.7890", str(adjustflag), "1.25", "1", "0.50", "0",
        ])
    mapped_rows = map_qfq_rows(list(FIELDS), raw_rows)
    digest = response_sha256(FIELDS, raw_rows, 1)
    root.mkdir()
    conn = psycopg2.connect(dsn)
    try:
        identity = db_identity(conn)
    finally:
        conn.close()
    (root / "manifest.json").write_text(json.dumps({
        "schema_version": 2,
        "issue": "211",
        "command": "qfq-backfill",
        "run_id": "source-run",
        "db_identity": identity,
        "start": "20240101",
        "end": "20240131",
        "codes": [code],
        "fields": list(FIELDS),
        "adjustflag": 2,
    }))
    stock_dir = root / "stocks" / code
    stock_dir.mkdir(parents=True)
    with gzip.open(stock_dir / "response.json.gz", "wt") as handle:
        json.dump(json_safe({
            "stock_code": code,
            "start": "20240101",
            "end": "20240131",
            "fields": list(FIELDS),
            "raw_rows": raw_rows,
            "mapped_rows": mapped_rows,
            "pages": 1,
            "response_sha256": digest,
        }), handle)
    (stock_dir / "validation.json").write_text(json.dumps({
        "stock_code": code,
        "response_sha256": digest,
        "error_kind": "invalid_response",
    }))
    with (root / "failures.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "stock_code", "stage", "error_kind", "error", "resumable",
            "committed", "next_action", "connection_failures", "stopped",
        ])
        writer.writeheader()
        writer.writerow({
            "stock_code": code,
            "stage": "validation",
            "error_kind": "invalid_response",
            "error": "第 0 行 adjustflag='3' != 2",
            "resumable": "False",
            "committed": "False",
            "next_action": "暂存导入",
            "connection_failures": "0",
            "stopped": "",
        })


def _edit_source_response(source, mutate):
    path = source / "stocks" / "600519" / "response.json.gz"
    with gzip.open(path, "rt") as handle:
        payload = json.load(handle)
    mutate(payload)
    digest = response_sha256(
        payload["fields"], payload["raw_rows"], payload["pages"]
    )
    payload["response_sha256"] = digest
    with gzip.open(path, "wt") as handle:
        json.dump(json_safe(payload), handle)
    validation_path = source / "stocks" / "600519" / "validation.json"
    validation = json.loads(validation_path.read_text())
    validation["response_sha256"] = digest
    validation_path.write_text(json.dumps(validation))


def test_mixed_staged_response_is_imported_without_upstream(pg_test, tmp_path):
    source = tmp_path / "source"
    _write_source_report(source, pg_test)

    result = run_qfq_mixed_import(
        source_report=str(source),
        report_dir=str(tmp_path / "imported"),
    )

    assert result["summary"].get("failures") == [], result["summary"].get("failures")
    assert result["status"] == "ok", result
    assert result["stage"] == "ingested"
    assert result["job"] == "qfq-mixed-import"
    assert result["summary"]["selected_count"] == 1
    assert result["summary"]["committed"] == 1
    assert result["summary"]["mixed_responses"] == 1
    assert result["summary"]["upstream_raw_rows"] == 1
    assert result["summary"]["upstream_qfq_rows"] == 1
    assert result["summary"]["requests"] == 0
    assert result["summary"]["failed"] == 0

    conn = psycopg2.connect(pg_test)
    try:
        rows = select_qfq_business_rows(conn, "600519", "20240101", "20240131")
        commit = select_qfq_commit(conn, result["run_id"], "600519")
    finally:
        conn.close()
    assert [row["adjustflag"] for row in rows] == [3, 2]
    assert {row["value_origin"] for row in rows} == {"upstream_qfq"}
    assert {row["qfq_anchor_date"] for row in rows} == {None}
    assert {row["adjustment_status"] for row in rows} == {None}
    assert commit["rows"] == 2
    assert commit["window_start"] == "20240101"
    assert commit["window_end"] == "20240131"
    assert commit["anchor_date"] is None
    with (tmp_path / "imported" / "stock_hashes.csv").open(newline="") as handle:
        hashes = list(csv.DictReader(handle))
    assert len(hashes) == 1
    assert hashes[0]["stock_code"] == "600519"
    assert hashes[0]["rows"] == "2"
    assert hashes[0]["hash"] == commit["target_hash"]


def test_mixed_window_is_rejected_by_qfq_query_even_when_requesting_only_flag_2_day(
    pg_test, tmp_path
):
    source = tmp_path / "source"
    _write_source_report(source, pg_test)
    imported = run_qfq_mixed_import(
        source_report=str(source), report_dir=str(tmp_path / "imported")
    )
    assert imported["status"] == "ok"

    result = query_daily_qfq("600519", start="20240103", end="20240103")

    assert result["status"] == "error"
    assert result["error_kind"] == "mixed_adjustflag"
    assert result["count"] == 0
    assert result["rows"] == []


class _NoFactorEventAdapter:
    name = "baostock"

    def __init__(self):
        self.factor_calls = []

    def fetch_qfq_daily_events(self, trade_date):
        return [{"stock_code": "600519", "ex_date": trade_date}]

    def fetch_qfq_factor_history(self, stock_code, start, end):
        self.factor_calls.append((stock_code, start, end))
        raise AssertionError("混合窗口不得进入因子重锚")


def test_mixed_window_blocks_event_reanchor_without_creating_pending(pg_test, tmp_path):
    source = tmp_path / "source"
    _write_source_report(source, pg_test)
    imported = run_qfq_mixed_import(
        source_report=str(source), report_dir=str(tmp_path / "imported")
    )
    assert imported["status"] == "ok"
    conn = psycopg2.connect(pg_test)
    try:
        before = select_qfq_business_rows(conn, "600519", "20240101", "20240103")
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high, low,"
                " close, preclose, volume, amount, turnover_rate, tradestatus,"
                " change_percent, source) VALUES ('600519', '20240104', 20, 21, 19,"
                " 20, 10, 100, 2000, 1, 1, 100, 'baostock')"
            )
        conn.commit()
    finally:
        conn.close()
    adapter = _NoFactorEventAdapter()

    from qstock_mcp.tools_daily import append_daily_qfq

    result = append_daily_qfq("600519", "20240104", adapters=[adapter])

    assert result["status"] == "error"
    assert result["error_kind"] == "mixed_adjustflag", result
    assert result["rows_upserted"] == 1
    assert "reanchor_pending" not in str(result)
    assert adapter.factor_calls == []
    conn = psycopg2.connect(pg_test)
    try:
        after = select_qfq_business_rows(conn, "600519", "20240101", "20240103")
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM stock_qfq_event"
                " WHERE stock_code='600519' AND ex_date='20240104'"
            )
            event_count = cur.fetchone()[0]
    finally:
        conn.close()
    assert after == before
    assert event_count == 0


class _PureQfqAdapter:
    name = "baostock"

    def fetch_qfq_daily(self, stock_code, start, end):
        raw_rows = [[
            day, "sh.600519", "10.1234567891", "11.1234567891",
            "9.1234567891", "10.1234567891", "9.8765432109", "1000",
            "123456.7890", "2", "1.25", "1", "0.50", "0",
        ] for day in ("2024-01-02", "2024-01-03")]
        return map_qfq_rows(list(FIELDS), raw_rows)


def test_pure_qfq_window_replacement_removes_quarantine(pg_test, tmp_path):
    source = tmp_path / "source"
    _write_source_report(source, pg_test)
    imported = run_qfq_mixed_import(
        source_report=str(source), report_dir=str(tmp_path / "imported")
    )
    assert imported["status"] == "ok"
    assert query_daily_qfq("600519", start="20240101", end="20240131")[
        "error_kind"
    ] == "mixed_adjustflag"

    restored = initialize_daily_qfq(
        "600519", start="20240101", end="20240131", adapters=[_PureQfqAdapter()]
    )

    assert restored["status"] == "ok"
    queried = query_daily_qfq("600519", start="20240101", end="20240131")
    assert queried["status"] == "ok"
    assert queried["count"] == 2
    assert {row["adjustflag"] for row in queried["rows"]} == {2}


def test_import_writes_selected_stock_backup_and_zero_upstream_preflight(pg_test, tmp_path):
    source = tmp_path / "source"
    _write_source_report(source, pg_test)
    report = tmp_path / "imported"

    result = run_qfq_mixed_import(
        source_report=str(source),
        report_dir=str(report),
        backup_dir=str(tmp_path / "backup"),
    )

    assert result["status"] == "ok"
    preflight = json.loads((report / "preflight.json").read_text())
    assert preflight["target_db"] == "qstock_test"
    assert preflight["selected_count"] == 1
    assert preflight["requests"] == 0
    assert preflight["backup"]["stocks"] == 1
    assert preflight["backup"]["rows"] == 0
    assert (tmp_path / "backup" / "qfq_backup.json.gz").exists()


@pytest.mark.parametrize("adjustflags", [(3, 3), (2, 3), (3, 2, 3)])
def test_any_adjustflag_2_3_shape_is_archived_but_quarantined(
    pg_test, tmp_path, adjustflags
):
    source = tmp_path / "source"
    _write_source_report(source, pg_test, adjustflags=adjustflags)

    result = run_qfq_mixed_import(
        source_report=str(source), report_dir=str(tmp_path / "imported")
    )

    assert result["status"] == "ok", result
    assert result["summary"]["mixed_responses"] == 1
    conn = psycopg2.connect(pg_test)
    try:
        rows = select_qfq_business_rows(conn, "600519", "20240101", "20240131")
    finally:
        conn.close()
    assert [row["adjustflag"] for row in rows] == list(adjustflags)
    assert {row["qfq_anchor_date"] for row in rows} == {None}
    assert query_daily_qfq("600519", start="20240101", end="20240131")[
        "error_kind"
    ] == "mixed_adjustflag"


def test_invalid_adjustflag_is_rejected_without_writing_business_rows(pg_test, tmp_path):
    source = tmp_path / "source"
    _write_source_report(source, pg_test, adjustflags=(1, 2))

    result = run_qfq_mixed_import(
        source_report=str(source), report_dir=str(tmp_path / "imported")
    )

    assert result["status"] == "partial_error"
    assert result["summary"]["committed"] == 0
    assert result["summary"]["failed"] == 1
    conn = psycopg2.connect(pg_test)
    try:
        rows = select_qfq_business_rows(conn, "600519", "20240101", "20240131")
    finally:
        conn.close()
    assert rows == []


def test_repeated_import_is_business_idempotent(pg_test, tmp_path):
    source = tmp_path / "source"
    _write_source_report(source, pg_test)
    first = run_qfq_mixed_import(
        source_report=str(source), report_dir=str(tmp_path / "first")
    )
    conn = psycopg2.connect(pg_test)
    try:
        before = select_qfq_business_rows(conn, "600519", "20240101", "20240131")
    finally:
        conn.close()

    second = run_qfq_mixed_import(
        source_report=str(source), report_dir=str(tmp_path / "second")
    )

    assert first["status"] == second["status"] == "ok"
    conn = psycopg2.connect(pg_test)
    try:
        after = select_qfq_business_rows(conn, "600519", "20240101", "20240131")
    finally:
        conn.close()
    assert after == before


def test_cli_maps_source_report_and_backup_dir(pg_test, tmp_path, capsys):
    from qstock_mcp import scheduler

    source = tmp_path / "source"
    _write_source_report(source, pg_test)

    rc = scheduler.main([
        "qfq-mixed-import",
        "--source-report", str(source),
        "--report-dir", str(tmp_path / "cli-import"),
        "--backup-dir", str(tmp_path / "cli-backup"),
    ])

    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["status"] == "ok"
    assert payload["job"] == "qfq-mixed-import"
    assert payload["summary"]["committed"] == 1
    assert payload["summary"]["requests"] == 0


def test_plain_json_staged_response_is_supported_without_rewriting_source(pg_test, tmp_path):
    source = tmp_path / "source"
    _write_source_report(source, pg_test)
    response = source / "stocks" / "600519" / "response.json.gz"
    with gzip.open(response, "rt") as handle:
        payload = json.load(handle)
    response.unlink()
    (source / "stocks" / "600519" / "response.json").write_text(json.dumps(payload))

    result = run_qfq_mixed_import(
        source_report=str(source), report_dir=str(tmp_path / "imported")
    )

    assert result["status"] == "ok", result
    assert result["summary"]["committed"] == 1
    assert (source / "stocks" / "600519" / "response.json").exists()
    assert not response.exists()


def test_raw_and_mapped_adjustflag_mismatch_is_rejected(pg_test, tmp_path):
    source = tmp_path / "source"
    _write_source_report(source, pg_test)
    _edit_source_response(
        source, lambda payload: payload["mapped_rows"][0].update(adjustflag=2)
    )

    result = run_qfq_mixed_import(
        source_report=str(source), report_dir=str(tmp_path / "imported")
    )

    assert result["status"] == "partial_error"
    assert result["summary"]["committed"] == 0
    conn = psycopg2.connect(pg_test)
    try:
        rows = select_qfq_business_rows(conn, "600519", "20240101", "20240131")
    finally:
        conn.close()
    assert rows == []


def test_no_event_append_is_allowed_without_touching_quarantine(pg_test, tmp_path):
    source = tmp_path / "source"
    _write_source_report(source, pg_test)
    imported = run_qfq_mixed_import(
        source_report=str(source), report_dir=str(tmp_path / "imported")
    )
    assert imported["status"] == "ok"
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high, low,"
                " close, preclose, volume, amount, turnover_rate, tradestatus,"
                " change_percent, source) VALUES ('600519', '20240104', 20, 21, 19,"
                " 20, 10, 100, 2000, 1, 1, 100, 'baostock')"
            )
        conn.commit()
    finally:
        conn.close()

    class NoEventAdapter:
        name = "baostock"

        def fetch_qfq_daily_events(self, trade_date):
            return []

        def fetch_qfq_factor_history(self, stock_code, start, end):
            raise AssertionError("无事件不得请求因子")

    from qstock_mcp.tools_daily import append_daily_qfq

    result = append_daily_qfq("600519", "20240104", adapters=[NoEventAdapter()])

    assert result["status"] == "ok", result
    assert result["rows_upserted"] == 1
    assert result["event_applied"] is False
    assert query_daily_qfq("600519", start="20240101", end="20240131")[
        "error_kind"
    ] == "mixed_adjustflag"


@pytest.mark.parametrize("case", ["fields", "code", "date", "duplicate", "pages", "empty"])
def test_mechanical_staged_validation_rejects_without_writing(pg_test, tmp_path, case):
    source = tmp_path / "source"
    _write_source_report(source, pg_test, adjustflags=() if case == "empty" else (3, 2))
    mutations = {
        "fields": lambda payload: payload["fields"].__setitem__(0, "bad"),
        "code": lambda payload: payload["raw_rows"][0].__setitem__(1, "sh.000001"),
        "date": lambda payload: payload["raw_rows"][0].__setitem__(0, "2023-12-31"),
        "duplicate": lambda payload: payload["raw_rows"].__setitem__(1, payload["raw_rows"][0]),
        "pages": lambda payload: payload.update(pages=0),
    }
    if case != "empty":
        _edit_source_response(source, mutations[case])

    result = run_qfq_mixed_import(
        source_report=str(source), report_dir=str(tmp_path / "imported")
    )

    assert result["status"] == "partial_error", result
    assert result["summary"]["committed"] == 0
    conn = psycopg2.connect(pg_test)
    try:
        rows = select_qfq_business_rows(conn, "600519", "20240101", "20240131")
    finally:
        conn.close()
    assert rows == []


def test_mixed_backup_and_restore_preserves_adjustflag_and_quarantine(pg_test, tmp_path):
    from qstock_mcp.qfq_backup import backup_qfq, restore_qfq

    source = tmp_path / "source"
    _write_source_report(source, pg_test)
    imported = run_qfq_mixed_import(
        source_report=str(source), report_dir=str(tmp_path / "imported")
    )
    assert imported["status"] == "ok"
    conn = psycopg2.connect(pg_test)
    try:
        backup_qfq(conn, tmp_path / "mixed-backup", stock_codes=["600519"])
        with conn.cursor() as cur:
            cur.execute("DELETE FROM stock_daily_qfq WHERE stock_code='600519'")
        conn.commit()
        restored = restore_qfq(conn, tmp_path / "mixed-backup")
        rows = select_qfq_business_rows(conn, "600519", "20240101", "20240131")
    finally:
        conn.close()

    assert restored["status"] == "ok"
    assert restored["verification"]["ok"] is True
    assert [row["adjustflag"] for row in rows] == [3, 2]
    assert query_daily_qfq("600519", start="20240101", end="20240131")[
        "error_kind"
    ] == "mixed_adjustflag"
