"""#217 原始响应保真与混合隔离验收。"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import subprocess
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Sequence

from .adapters.baostock_adapter import map_qfq_rows
from .db import connect, ensure_schema
from .ledger import record_collection
from .qfq_backfill import (
    FIELDS,
    _is_test_database,
    _write_csv,
    _write_json,
    business_hash,
    codes_sha256,
    database_name,
    insert_qfq_commit,
    run_qfq_backfill,
)
from .qfq_backup import backup_qfq, restore_qfq
from .qfq_refresh import run_qfq_refresh
from .testdb import reset_schema
from .repository import replace_daily_qfq_rows, select_daily_raw_fixed, select_qfq_business_rows, select_qfq_mixed_window, select_qfq_pending_rows
from .tools_daily import append_daily_qfq, initialize_daily_qfq, query_daily_qfq

DEFAULT_SAMPLES = (
    "000001", "600519", "000603", "001239", "001872", "302132", "688808",
)
_FIELDS = (
    "trade_date", "open", "high", "low", "close", "preclose", "volume",
    "amount", "turnover_rate", "tradestatus", "change_percent", "isST", "adjustflag",
)
_NUMERIC_FIELDS = set(_FIELDS) - {"trade_date", "tradestatus", "adjustflag", "volume"}


def _response(report: Path, code: str) -> dict:
    directory = report / "stocks" / code
    compressed = directory / "response.json.gz"
    if compressed.exists():
        return json.loads(gzip.decompress(compressed.read_bytes()).decode("utf-8"))
    return json.loads((directory / "response.json").read_text())


def _same(field: str, expected, actual) -> bool:
    if expected is None or actual is None:
        return expected is None and actual is None
    if field in _NUMERIC_FIELDS:
        return Decimal(str(expected)) == Decimal(str(actual))
    return expected == actual


def _compare(code: str, payload: dict, actual: list[dict]) -> dict:
    expected = map_qfq_rows(payload["fields"], payload["raw_rows"])
    differences: list[dict] = []
    if len(expected) != len(actual):
        differences.append({
            "field": "rows", "expected": len(expected), "actual": len(actual),
        })
    for index, (left, right) in enumerate(zip(expected, actual)):
        for field in _FIELDS:
            actual_field = "is_st" if field == "isST" else field
            if not _same(field, left.get(field), right.get(actual_field)):
                if len(differences) < 20:
                    differences.append({
                        "index": index, "field": actual_field,
                        "expected": left.get(field), "actual": right.get(actual_field),
                    })
        for field in ("source", "value_origin", "adjustment_status"):
            expected_value = "baostock" if field == "source" else (
                "upstream_qfq" if field == "value_origin" else None
            )
            if right.get(field) != expected_value and len(differences) < 20:
                differences.append({
                    "index": index, "field": field,
                    "expected": expected_value, "actual": right.get(field),
                })
    mixed = any(int(row["adjustflag"]) == 3 for row in expected)
    expected_anchor = None if mixed else expected[-1]["trade_date"]
    for row in actual:
        if row.get("qfq_anchor_date") != expected_anchor and len(differences) < 20:
            differences.append({
                "field": "qfq_anchor_date",
                "expected": expected_anchor, "actual": row.get("qfq_anchor_date"),
            })
    return {
        "stock_code": code,
        "status": "passed" if not differences else "failed",
        "rows": len(actual),
        "mixed": mixed,
        "differences": differences,
    }


def run_response_fidelity_acceptance(
    *,
    source_report: str,
    retry_report: str,
    mixed_report: str,
    report_dir: str,
    samples: Sequence[str] = DEFAULT_SAMPLES,
    check_new_listing: bool = True,
) -> dict:
    original = Path(source_report)
    retry = Path(retry_report)
    mixed = Path(mixed_report)
    output = Path(report_dir)
    conn, err = connect()
    if err:
        return {"status": "error", "error": err, "error_kind": "db_unavailable"}
    try:
        if not _is_test_database(database_name(conn)):
            return {"status": "error", "error": "验收仅允许 qstock_test*", "error_kind": "test_db_required"}
        results = []
        for code in samples:
            report = retry if code in set(json.loads((retry / "manifest.json").read_text()).get("codes") or []) else original
            payload = _response(report, code)
            actual = select_qfq_business_rows(
                conn, code, payload["start"], payload["end"]
            )
            results.append(_compare(code, payload, actual))
        output.mkdir(parents=True, exist_ok=True)
        _write_json(output / "response-fidelity.json", {
            "status": "ok" if all(row["status"] == "passed" for row in results) else "error",
            "samples": results,
        })

        quarantine = []
        mixed_manifest = json.loads((mixed / "manifest.json").read_text())
        for code in mixed_manifest["codes"]:
            window = select_qfq_mixed_window(
                conn, code, mixed_manifest["start"], mixed_manifest["end"]
            )
            queried = query_daily_qfq(
                code, start=mixed_manifest["start"], end=mixed_manifest["end"]
            )
            if window is None:
                quarantine.append({
                    "stock_code": code,
                    "status": "passed" if queried["status"] == "ok" else "failed",
                    "mixed": False,
                })
            else:
                quarantine.append({
                    "stock_code": code,
                    "status": "passed" if queried.get("error_kind") == "mixed_adjustflag" and queried.get("count") == 0 else "failed",
                    "mixed": True,
                    "window": window,
                    "query_status": queried["status"],
                    "error_kind": queried.get("error_kind"),
                })
        _write_json(output / "mixed-quarantine.json", {
            "status": "ok" if all(row["status"] == "passed" for row in quarantine) else "error",
            "count": len(quarantine),
            "mixed_count": sum(row["mixed"] for row in quarantine),
            "stocks": quarantine,
        })

        new_listing = {"status": "passed", "stock_code": "688845", "rows": 0}
        if check_new_listing:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM stock_daily_qfq WHERE stock_code='688845'")
                rows = cur.fetchone()[0]
                cur.execute("SELECT stock_name FROM stock_list WHERE stock_code='688845'")
                name_row = cur.fetchone()
            new_listing = {
                "status": "passed" if rows == 0 and name_row else "failed",
                "stock_code": "688845", "stock_name": name_row[0] if name_row else None,
                "rows": rows,
            }
        _write_json(output / "new-listing.json", new_listing)

        ok = (
            all(row["status"] == "passed" for row in results)
            and all(row["status"] == "passed" for row in quarantine)
            and new_listing["status"] == "passed"
        )
        return {
            "status": "ok" if ok else "error",
            "stage": "response_fidelity",
            "checked_stocks": len(results),
            "checked_rows": sum(row["rows"] for row in results),
            "mixed_quarantined": sum(row["mixed"] for row in quarantine),
            "report_dir": str(output),
        }
    except Exception as exc:  # noqa: BLE001 - 验收错误结构化
        return {"status": "error", "stage": "response_fidelity", "error": str(exc), "error_kind": "acceptance_failed"}
    finally:
        conn.close()


from .adapters import FetchError, default_qfq_event_adapters
from .adjustment_backfill import _fetch_with_retries, _ingest_raw_day
from .baostock_breaker import ConnectionFailureBreaker
from .qfq_reconcile import (
    ABSOLUTE_TOLERANCE,
    FIXED_SAMPLE_DAY,
    PRICE_FIELDS,
    RELATIVE_TOLERANCE,
)

DEFAULT_EVENT_SAMPLES = ("001381", "600519", "688300", "601398", "688008")
_NONPRICE_FIELDS = ("volume", "amount", "turnover_rate", "tradestatus", "change_percent", "is_st")


def _dec(value):
    return None if value is None else Decimal(str(value))


def _price_errors(local: dict, upstream: dict) -> tuple[int, Decimal, Decimal, list[dict]]:
    count = 0
    max_abs = Decimal(0)
    max_rel = Decimal(0)
    details: list[dict] = []
    for field in PRICE_FIELDS:
        left = _dec(local.get(field))
        right = _dec(upstream.get(field))
        if left is None or right is None:
            if left is not right:
                count += 1
                if len(details) < 20:
                    details.append({"field": field, "local": left, "upstream": right})
            continue
        error = abs(left - right)
        relative = error / abs(right) if right else (Decimal(0) if error == 0 else None)
        if error > ABSOLUTE_TOLERANCE or relative is None or relative > RELATIVE_TOLERANCE:
            count += 1
            if len(details) < 20:
                details.append({
                    "field": field, "local": format(left, "f"),
                    "upstream": format(right, "f"), "abs_error": format(error, "f"),
                    "relative_error": format(relative, "f") if relative is not None else None,
                })
        max_abs = max(max_abs, error)
        if relative is not None:
            max_rel = max(max_rel, relative)
    return count, max_abs, max_rel, details


def _event_report(
    conn, adapter, code: str, start: str, end: str, output: Path
) -> dict:
    raw_rows = adapter.fetch_daily(code, start, end, adj="none")
    factors = sorted(
        adapter.fetch_qfq_factor_history(code, "19900101", end),
        key=lambda row: str(row["ex_date"]),
    )
    upstream_rows = select_qfq_business_rows(conn, code, start, end)
    report = {
        "stock_code": code,
        "status": "unverified",
        "start": start,
        "end": end,
        "raw_rows": len(raw_rows),
        "factor_rows": len(factors),
        "tolerance": {"absolute": "1E-9", "relative": "1E-9"},
    }
    if not raw_rows or not factors or len(raw_rows) != len(upstream_rows):
        report["error"] = "raw、因子或候选 qfq 行数不完整"
        _write_json(output, report)
        return report
    raw_by_date = {str(row["trade_date"]): row for row in raw_rows}
    upstream_by_date = {str(row["trade_date"]): row for row in upstream_rows}
    first_day = str(raw_rows[0]["trade_date"])
    if raw_by_date.keys() != upstream_by_date.keys():
        report["error"] = "raw/qfq 日期集合不一致"
        _write_json(output, report)
        return report

    simulated = {
        day: {field: _dec(row.get(field)) for field in PRICE_FIELDS}
        for day, row in raw_by_date.items()
    }
    previous = _dec(factors[0]["foreAdjustFactor"])
    events: list[dict] = []
    seen = {str(factors[0]["ex_date"])}
    duplicate_dates = []
    for factor_row in factors[1:]:
        event_day = str(factor_row["ex_date"])
        if event_day in seen:
            duplicate_dates.append(event_day)
        seen.add(event_day)
        current = _dec(factor_row["foreAdjustFactor"])
        if not current:
            report["error"] = f"{event_day} foreAdjustFactor 为 0"
            _write_json(output, report)
            return report
        event_factor = previous / current
        changed = 0
        if event_factor != 1:
            for day in sorted(simulated):
                if day >= event_day:
                    break
                for field in PRICE_FIELDS:
                    value = simulated[day][field]
                    if value is not None:
                        simulated[day][field] = (value * event_factor).quantize(
                            Decimal("0.0000000001")
                        )
                changed += 1
        events.append({
            "ex_date": event_day,
            "fore_previous": format(previous, "f"),
            "fore_current": format(current, "f"),
            "factor": format(event_factor, "f"),
            "changed_rows": changed,
        })
        previous = current

    direct_mismatches = 0
    local_mismatches = 0
    nonprice_mismatches = 0
    nonprice_not_applicable = 0
    nonprice_differences: list[dict] = []
    max_abs = Decimal(0)
    max_rel = Decimal(0)
    differences: list[dict] = []
    for day in sorted(raw_by_date):
        eligible = [row for row in factors if str(row["ex_date"]) <= day]
        fore = _dec(eligible[-1]["foreAdjustFactor"]) if eligible else Decimal(1)
        direct = {
            field: _dec(raw_by_date[day].get(field)) * fore
            if raw_by_date[day].get(field) is not None else None
            for field in PRICE_FIELDS
        }
        for field in PRICE_FIELDS:
            if direct[field] != _dec(upstream_by_date[day].get(field)):
                direct_mismatches += 1
                if len(differences) < 20:
                    differences.append({
                        "kind": "direct", "date": day, "field": field,
                        "local": format(direct[field], "f") if direct[field] is not None else None,
                        "upstream": upstream_by_date[day].get(field),
                    })
        count, absolute, relative, details = _price_errors(
            simulated[day], upstream_by_date[day]
        )
        local_mismatches += count
        max_abs = max(max_abs, absolute)
        max_rel = max(max_rel, relative)
        differences.extend({"kind": "local", "date": day, **detail} for detail in details[: max(0, 20 - len(differences))])
        for field in _NONPRICE_FIELDS:
            if field == "is_st" and "isST" not in raw_by_date[day]:
                nonprice_not_applicable += 1
                continue
            left = raw_by_date[day].get("isST" if field == "is_st" else field)
            right = upstream_by_date[day].get(field)
            if field in ("amount", "turnover_rate", "change_percent"):
                precision = Decimal("1E-8") if field == "amount" else Decimal("1E-6")
                same = (
                    left is None and right is None
                    if left is None or right is None
                    else Decimal(str(left)).quantize(precision) == Decimal(str(right)).quantize(precision)
                )
            else:
                same = left == right
            if not same:
                nonprice_mismatches += 1
                if len(nonprice_differences) < 20:
                    nonprice_differences.append({
                        "date": day, "field": field, "raw": left, "qfq": right,
                    })

    sample_specs: list[tuple[str, str]] = [("earliest_stored", first_day)]
    sample_specs.extend(("event_previous", event["ex_date"]) for event in events)
    sample_specs.append(("fixed_history", FIXED_SAMPLE_DAY))
    samples: list[dict] = []
    seen_sample_dates = set()
    for kind, sample_day in sample_specs:
        if sample_day in seen_sample_dates:
            continue
        seen_sample_dates.add(sample_day)
        eligible_days = [day for day in raw_by_date if day < sample_day] if kind == "event_previous" else []
        actual_day = eligible_days[-1] if eligible_days else sample_day
        if actual_day not in raw_by_date:
            samples.append({
                "sample_kind": kind, "sample_date": sample_day,
                "status": "not_applicable",
            })
            continue
        count, absolute, relative, details = _price_errors(
            simulated[actual_day], upstream_by_date[actual_day]
        )
        eligible = [row for row in factors if str(row["ex_date"]) <= actual_day]
        fore = _dec(eligible[-1]["foreAdjustFactor"]) if eligible else Decimal(1)
        direct = {
            field: _dec(raw_by_date[actual_day].get(field)) * fore
            if raw_by_date[actual_day].get(field) is not None else None
            for field in PRICE_FIELDS
        }
        samples.append({
            "sample_kind": kind,
            "sample_date": actual_day,
            "status": "passed" if count == 0 else "mismatch",
            "local": {field: format(_dec(simulated[actual_day][field]), "f") if simulated[actual_day][field] is not None else None for field in PRICE_FIELDS},
            "upstream": {field: format(_dec(upstream_by_date[actual_day][field]), "f") if upstream_by_date[actual_day][field] is not None else None for field in PRICE_FIELDS},
            "direct": {field: format(direct[field], "f") if direct[field] is not None else None for field in PRICE_FIELDS},
            "direct_status": "passed" if all(direct[field] == _dec(upstream_by_date[actual_day][field]) for field in PRICE_FIELDS) else "mismatch",
            "abs_error": format(absolute, "f"),
            "relative_error": format(relative, "f"),
            "details": details,
        })

    passed = (
        not duplicate_dates
        and direct_mismatches == 0
        and local_mismatches == 0
        and nonprice_mismatches == 0
        and all(sample["status"] in ("passed", "not_applicable") for sample in samples)
    )
    report.update({
        "status": "passed" if passed else "mismatch",
        "applied_events": len(events),
        "events": events,
        "duplicate_event_dates": duplicate_dates,
        "direct_mismatches": direct_mismatches,
        "local_mismatches": local_mismatches,
        "nonprice_mismatches": nonprice_mismatches,
        "nonprice_not_applicable": nonprice_not_applicable,
        "nonprice_differences": nonprice_differences,
        "max_abs_error": format(max_abs, "f"),
        "max_relative_error": format(max_rel, "f"),
        "differences": differences[:20],
        "samples": samples,
    })
    _write_json(output, report)
    return report


def run_event_reconciliation_acceptance(
    *,
    report_dir: str,
    adapters: Sequence | None = None,
    samples: Sequence[str] = DEFAULT_EVENT_SAMPLES,
    start: str = "20120101",
    end: str = "20261201",
) -> dict:
    output = Path(report_dir)
    conn, err = connect()
    if err:
        return {"status": "error", "error": err, "error_kind": "db_unavailable"}
    adapter: Any = (adapters if adapters is not None else default_qfq_event_adapters())[0]
    try:
        reports = [
            _event_report(conn, adapter, code, start, end, output / "events" / f"{code}.json")
            for code in samples
        ]
        ok = all(report["status"] == "passed" for report in reports)
        return {
            "status": "ok" if ok else "error",
            "stage": "event_reconciliation",
            "checked_stocks": len(reports),
            "applied_events": sum(report.get("applied_events", 0) for report in reports),
            "requests": 2 * len(reports),
            "report_dir": str(output),
        }
    except Exception as exc:  # noqa: BLE001 - 单票错误转验收失败
        return {"status": "error", "stage": "event_reconciliation", "error": str(exc), "error_kind": "acceptance_failed"}
    finally:
        conn.close()


class _RefreshAdapter:
    name = "baostock"

    def __init__(self, rows, pages=1):
        self.rows = rows
        self.pages = pages

    def fetch_qfq_daily(self, stock_code, start, end):
        return self.fetch_qfq_daily_result(stock_code, start, end)["rows"]

    def fetch_qfq_daily_result(self, stock_code, start, end):
        return {
            "fields": list(FIELDS), "raw_rows": list(self.rows),
            "rows": map_qfq_rows(list(FIELDS), list(self.rows)), "pages": self.pages,
        }


def _refresh_row(day: str, close="10.1234567891") -> list[str]:
    return [
        day, f"sh.600519", close, close, close, close, "9.8765432109",
        "1000", "123456.7890", "2", "1.25", "1", "0.50", "0",
    ]


@contextmanager
def _work_dsn(dsn: str):
    previous = os.environ.get("PG_DSN")
    os.environ["PG_DSN"] = dsn
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("PG_DSN", None)
        else:
            os.environ["PG_DSN"] = previous


def _pg_tool(name: str) -> str:
    path = shutil.which(name)
    if path:
        return path
    candidate = Path("/Applications/Postgres.app/Contents/Versions/18/bin") / name
    if candidate.exists():
        return str(candidate)
    raise RuntimeError(f"找不到 {name}")


def _json_sha256(payload) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def run_refresh_reset_acceptance(
    *,
    work_dsn: str,
    report_dir: str,
    real_refresh_report: str | None = "files/qfq-refresh-smoke-20261128",
) -> dict:
    output = Path(report_dir)
    output.mkdir(parents=True, exist_ok=True)
    evidence: dict[str, Any] = {"status": "ok"}
    try:
        with _work_dsn(work_dsn):
            conn, err = connect()
            if err:
                raise RuntimeError(err)
            if not _is_test_database(database_name(conn)):
                conn.close()
                raise RuntimeError("refresh/reset 只允许独立 qstock_test*")
            conn.close()
            reset_schema(work_dsn)
            for name in ("refresh-seed", "refresh-multi-page", "refresh-invalid"):
                shutil.rmtree(output / name, ignore_errors=True)
            seed = _RefreshAdapter([_refresh_row("2024-01-02"), _refresh_row("2024-01-03")])
            seed_dir = output / "refresh-seed"
            seeded = run_qfq_backfill(
                codes=["600519"], start="20120101", end="20240131",
                report_dir=str(seed_dir), adapters=[seed], throttle=0,
            )
            if seeded["status"] != "ok":
                raise RuntimeError(f"refresh 种子失败: {seeded}")
            conn, _ = connect()
            with conn.cursor() as cur:
                cur.execute("UPDATE stock_daily_qfq SET adjustment_status='reanchor_pending' WHERE stock_code='600519' AND trade_date='20240102'")
            conn.commit()
            conn.close()

            rows = [
                _refresh_row((date(2012, 1, 1) + timedelta(days=index)).strftime("%Y-%m-%d"))
                for index in range((date(2024, 1, 31) - date(2012, 1, 1)).days + 1)
            ]
            refresh_dir = output / "refresh-multi-page"
            refreshed = run_qfq_refresh(
                code="600519", end="20240131", reason="#217 多页恢复验收",
                report_dir=str(refresh_dir),
                adapters=[_RefreshAdapter(rows, pages=3)], throttle=0,
            )
            if refreshed["status"] != "ok" or refreshed["summary"]["pending_cleared"] != 1:
                raise RuntimeError(f"多页 refresh 或 pending 清除失败: {refreshed}")
            validation = json.loads((output / "refresh-multi-page" / "stocks" / "600519" / "validation.json").read_text())
            if validation["pages"] != 3 or validation["count"] != len(rows) or validation["last_date"] != "20240131":
                raise RuntimeError("完整 2012 多页证据不符")

            conn, _ = connect()
            with conn.cursor() as cur:
                cur.execute("UPDATE stock_daily_qfq SET adjustment_status='factor_unverified' WHERE stock_code='600519' AND trade_date='20120101'")
            conn.commit()
            conn.close()
            invalid_dir = output / "refresh-invalid"
            invalid_adapter = _RefreshAdapter([
                _refresh_row("2024-01-03"), _refresh_row("2024-01-03"),
            ])
            invalid = run_qfq_refresh(
                code="600519", end="20240131", reason="#217 无效响应回滚",
                report_dir=str(invalid_dir), adapters=[invalid_adapter], throttle=0,
            )
            conn, _ = connect()
            with conn.cursor() as cur:
                cur.execute("SELECT close, adjustment_status FROM stock_daily_qfq WHERE stock_code='600519' AND trade_date='20120101'")
                rollback_row = cur.fetchone()
                cur.execute("SELECT count(*), min(trade_date), max(trade_date) FROM stock_daily_qfq WHERE stock_code='600519'")
                rollback_range = cur.fetchone()
            rollback_preserved = (
                invalid["status"] == "error"
                and rollback_row is not None
                and rollback_row[1] == "factor_unverified"
            )
            if not rollback_preserved:
                raise RuntimeError(f"无效 refresh 未保留原版本: status={invalid['status']} row={rollback_row} range={rollback_range}")

            with conn.cursor() as cur:
                cur.execute("DELETE FROM stock_daily_raw")
                cur.execute("INSERT INTO stock_daily_raw (stock_code, trade_date, open, high, low, close, preclose, volume, amount, turnover_rate, tradestatus, change_percent, source) VALUES ('600519', '20240102', 10, 11, 9, 10, 9.5, 1000, 12.34, 1.25, 1, 0.5, 'baostock')")
                cur.execute("DELETE FROM stock_qfq_event")
                cur.execute("INSERT INTO stock_qfq_event (stock_code, ex_date, fore_latest, event_factor, source) VALUES ('600519', '20240102', 1, 1, 'baostock')")
            record_collection(conn, trade_date="20240102", section="stock_daily_qfq", status="ok", source="baostock", rows=2001, detail="#217 reset", started_at=None)
            conn.commit()
            backup_qfq(conn, output / "reset-qfq-backup.json.gz")
            dump_path = output / "reset-raw-and-commit.dump"
            subprocess.run([
                _pg_tool("pg_dump"), work_dsn, "--format=custom", "--data-only",
                "--table=public.stock_daily_raw", "--table=public.qfq_backfill_commit",
                f"--file={dump_path}",
            ], check=True, capture_output=True, text=True)
            with conn.cursor() as cur:
                cur.execute("SELECT count(*), count(*) FILTER (WHERE adjustment_status IS NOT NULL) FROM stock_daily_qfq")
                qfq_before = cur.fetchone()
                cur.execute("SELECT count(*) FROM stock_daily_raw")
                raw_before = cur.fetchone()[0]
                cur.execute("SELECT count(*) FROM qfq_backfill_commit")
                commit_before = cur.fetchone()[0]
                qfq_hash_before = business_hash(select_qfq_business_rows(conn, "600519", "00000000", "99999999"))
                raw_snapshot = select_daily_raw_fixed(conn, "600519", "00000000", "99999999")
                cur.execute("SELECT run_id, stock_code, target_hash, pre_hash, window_start, window_end, rows, first_date, last_date, anchor_date, committed_at FROM qfq_backfill_commit ORDER BY run_id, stock_code")
                commit_snapshot = cur.fetchall()
                snapshot_hash = _json_sha256({
                    "qfq": qfq_hash_before,
                    "raw": raw_snapshot,
                    "commit": commit_snapshot,
                })
                cur.execute("SELECT set_config('qstock.expected_database', current_database(), false)")
                cur.execute("SELECT set_config('qstock.reset_confirmation', 'RESET_RAW_QFQ', false)")
                cur.execute(Path("scripts/qfq_production_reset.sql").read_text())
                cur.execute("SELECT (SELECT count(*) FROM stock_daily_raw), (SELECT count(*) FROM stock_daily_qfq), (SELECT count(*) FROM qfq_backfill_commit), (SELECT count(*) FROM stock_qfq_event)")
                cleared = cur.fetchone()
            if cleared != (0, 0, 0, 1):
                raise RuntimeError(f"生产重置清表范围不符: {cleared}")
            subprocess.run([
                _pg_tool("pg_restore"), f"--dbname={work_dsn}", "--data-only", str(dump_path),
            ], check=True, capture_output=True, text=True)
            restored = restore_qfq(conn, output / "reset-qfq-backup.json.gz")
            with conn.cursor() as cur:
                cur.execute("SELECT count(*), count(*) FILTER (WHERE adjustment_status IS NOT NULL) FROM stock_daily_qfq")
                qfq_after = cur.fetchone()
                cur.execute("SELECT count(*) FROM stock_daily_raw")
                raw_after = cur.fetchone()[0]
                cur.execute("SELECT count(*) FROM qfq_backfill_commit")
                commit_after = cur.fetchone()[0]
                cur.execute("SELECT adjustment_status FROM stock_daily_qfq WHERE stock_code='600519' AND trade_date='20120101'")
                pending_after = cur.fetchone()[0]
                qfq_hash_after = business_hash(select_qfq_business_rows(conn, "600519", "00000000", "99999999"))
                raw_after_snapshot = select_daily_raw_fixed(conn, "600519", "00000000", "99999999")
                cur.execute("SELECT run_id, stock_code, target_hash, pre_hash, window_start, window_end, rows, first_date, last_date, anchor_date, committed_at FROM qfq_backfill_commit ORDER BY run_id, stock_code")
                commit_after_snapshot = cur.fetchall()
                restored_hash = _json_sha256({
                    "qfq": qfq_hash_after,
                    "raw": raw_after_snapshot,
                    "commit": commit_after_snapshot,
                })
            if restored_hash != snapshot_hash:
                raise RuntimeError("生产重置恢复日期或哈希不符")
            if not restored["verification"]["ok"] or qfq_after != qfq_before or raw_after != raw_before or commit_after != commit_before:
                raise RuntimeError("生产重置恢复计数或哈希不符")
            conn.close()
            evidence["refresh"] = {
                "pages": 3,
                "rows": validation["count"],
                "pending_cleared": refreshed["summary"]["pending_cleared"],
                "rollback_preserved": rollback_preserved,
            }
            evidence["reset"] = {
                "restored": True,
                "qfq_before_after": [qfq_before, qfq_after],
                "raw_before_after": [raw_before, raw_after],
                "commit_before_after": [commit_before, commit_after],
                "snapshot_sha256": snapshot_hash,
                "restored_sha256": restored_hash,
                "raw_first_last_dates": [
                    raw_snapshot[0]["trade_date"] if raw_snapshot else None,
                    raw_snapshot[-1]["trade_date"] if raw_snapshot else None,
                ],
                "pending_restored": pending_after,
            }
            evidence["real_short_window"] = None
            if real_refresh_report is not None:
                real = Path(real_refresh_report)
                summary = json.loads((real / "summary.json").read_text())
                manifest = json.loads((real / "manifest.json").read_text())
                commit = json.loads((real / "stocks" / "600519" / "commit.json").read_text())
                days = (datetime.strptime(manifest["end"], "%Y%m%d") - datetime.strptime(manifest["start"], "%Y%m%d")).days
                evidence["real_short_window"] = {
                    "status": summary["status"],
                    "stock_code": "600519",
                    "days": days,
                    "rows": commit["rows"],
                    "pending_cleared": commit["pending_cleared"],
                    "note": "仅单票短窗，不证明真实完整 2012 或非零 pending 清除",
                }
                if summary["status"] != "ok" or days != 171 or commit["rows"] != 117:
                    raise RuntimeError("既有真实 refresh 短窗证据不符")
        _write_json(output / "refresh-reset.json", evidence)
        return {"status": "ok", "stage": "refresh_reset", "report_dir": str(output)}
    except Exception as exc:  # noqa: BLE001 - 验收失败结构化
        evidence.update({"status": "error", "error": str(exc)})
        _write_json(output / "refresh-reset.json", evidence)
        return {"status": "error", "stage": "refresh_reset", "error": str(exc), "report_dir": str(output)}


class _PreloadedEventAdapter:
    def __init__(self, events, delegate):
        self.name = delegate.name
        self._events = list(events)
        self._delegate = delegate

    def fetch_qfq_daily_events(self, trade_date):
        return list(self._events)

    def fetch_qfq_factor_history(self, stock_code, start, end):
        return self._delegate.fetch_qfq_factor_history(stock_code, start, end)

    def fetch_qfq_daily_result(self, stock_code, start, end):
        return self._delegate.fetch_qfq_daily_result(stock_code, start, end)


def run_incremental_acceptance(
    *,
    start: str,
    end: str,
    report_dir: str,
    backup_path: str,
    prerequisites_ok: bool,
    adapters: Sequence | None = None,
    codes: Sequence[str] | None = None,
    max_runtime_seconds: int | None = 7200,
    allow_production: bool = False,
    resume: bool = False,
    source_manifest: str | None = None,
) -> dict:
    if not prerequisites_ok:
        return {
            "status": "error", "stage": "incremental",
            "error": "A/B 未通过，禁止真实增量", "error_kind": "prerequisites_failed",
            "requests": 0,
        }
    if not Path(backup_path).exists():
        return {"status": "error", "stage": "incremental", "error": "增量回滚备份不存在", "error_kind": "backup_required", "requests": 0}
    try:
        subprocess.run(
            [_pg_tool("pg_restore"), "--list", backup_path],
            check=True, capture_output=True, text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        return {
            "status": "error", "stage": "incremental",
            "error": f"增量备份无法列出内容: {exc}", "error_kind": "backup_invalid",
            "requests": 0,
        }
    output = Path(report_dir)
    output.mkdir(parents=True, exist_ok=True)
    manifest_path = output / "incremental-manifest.json"
    previous_summary = None
    if resume:
        if not manifest_path.exists():
            return {
                "status": "error", "stage": "incremental",
                "error": "resume 需要同报告目录的 incremental-manifest.json",
                "error_kind": "resume_manifest_required", "requests": 0,
            }
        manifest = json.loads(manifest_path.read_text())
        expected_codes = list(codes) if codes else None
        if (
            manifest.get("start") != start or manifest.get("end") != end
            or manifest.get("backup_path") != backup_path
            or manifest.get("codes") != expected_codes
        ):
            return {
                "status": "error", "stage": "incremental",
                "error": "resume 的窗口、备份或 Universe 与原 manifest 不符",
                "error_kind": "resume_manifest_mismatch", "requests": 0,
            }
        summary_path = output / "incremental-summary.json"
        if summary_path.exists():
            previous_summary = json.loads(summary_path.read_text())
    adapter: Any = (adapters if adapters is not None else default_qfq_event_adapters())[0]
    conn, err = connect()
    if err:
        return {"status": "error", "stage": "incremental", "error": err, "requests": 0}
    summary: dict[str, Any] = {
        "status": "ok", "start": start, "end": end,
        "appended": 0, "new_initialized": 0, "expected_quarantined": 0,
        "applied_events": 0, "requests": 0, "requests_estimated": True,
        "resumed": resume, "skipped_days": 0, "days": [], "failures": [],
    }
    successful_days = {
        day["trade_date"]: day
        for day in (previous_summary or {}).get("days", [])
        if day.get("status") == "ok" and not day.get("failures")
    }
    try:
        production = not _is_test_database(database_name(conn))
        if production:
            production_enabled = (
                allow_production
                and os.environ.get("QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION") == "true"
            )
            if not production_enabled:
                return {
                    "status": "error", "stage": "incremental",
                    "error": "生产追赶需要 qfq-catchup 与 QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true",
                    "error_kind": "production_write_disabled", "requests": 0,
                }
        with conn.cursor() as cur:
            cur.execute("SELECT max(trade_date) FROM stock_daily_qfq")
            qfq_max = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM stock_daily_raw")
            raw_before = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM stock_qfq_event")
            events_before = cur.fetchone()[0]
        if production and not resume:
            if not source_manifest:
                return {
                    "status": "error", "stage": "incremental",
                    "error": "生产首轮追赶必须绑定 #223 source manifest",
                    "error_kind": "source_manifest_required", "requests": 0,
                }
            source_root = Path(source_manifest)
            source_entry = json.loads(source_root.read_text())["families"]["qfq"]
            family_path = source_root.parent / source_entry["manifest"]
            source_qfq = json.loads(family_path.read_text())
            family_hash_matches = (
                hashlib.sha256(family_path.read_bytes()).hexdigest()
                == source_entry.get("manifest_sha256")
            )
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM stock_daily_qfq")
                qfq_rows = cur.fetchone()[0]
                cur.execute("SELECT DISTINCT stock_code FROM stock_daily_qfq ORDER BY stock_code")
                actual_codes = [row[0] for row in cur.fetchall()]
            expected_counts = source_qfq.get("counts") or {}
            expected_universe = source_qfq.get("universe") or {}
            if (
                not family_hash_matches
                or source_entry.get("window", {}).get("end") != source_qfq["window"]["end"]
                or source_qfq["window"]["end"] != qfq_max
                or expected_counts.get("rows") != qfq_rows
                or expected_counts.get("stocks") != len(actual_codes)
                or expected_universe.get("codes") != actual_codes
                or expected_universe.get("codes_sha256") != codes_sha256(actual_codes)
            ):
                return {
                    "status": "error", "stage": "incremental",
                    "error": "库内冻结截止日、行数或 Universe 与 #223 manifest 不符",
                    "error_kind": "source_frozen_mismatch", "requests": 0,
                }
        if not resume and (raw_before != 0 or events_before != 0):
            return {
                "status": "error", "stage": "incremental",
                "error": "raw/event 非空，无法证明增量前基线",
                "error_kind": "incremental_state_conflict", "requests": 0,
            }
        if (
            qfq_max is not None
            and (not resume and str(qfq_max) >= start or resume and str(qfq_max) > end)
        ):
            return {"status": "error", "stage": "incremental", "error": f"候选库已覆盖 {start} 之后数据", "error_kind": "already_caught_up", "requests": 0}
        if resume and successful_days:
            with conn.cursor() as cur:
                for day in sorted(successful_days):
                    cur.execute("SELECT count(*) FROM stock_daily_raw WHERE trade_date=%s", (day,))
                    raw_day_rows = cur.fetchone()[0]
                    cur.execute("SELECT count(*) FROM stock_daily_qfq WHERE trade_date=%s", (day,))
                    qfq_day_rows = cur.fetchone()[0]
                    if not raw_day_rows or not qfq_day_rows:
                        return {
                            "status": "error", "stage": "incremental",
                            "error": f"resume 成功日 {day} 的库内 raw/qfq 已缺失，禁止按旧汇总跳过",
                            "error_kind": "resume_state_conflict", "requests": 0,
                        }
        if not resume:
            _write_json(manifest_path, {
                "start": start, "end": end, "backup_path": backup_path,
                "qfq_max_date": qfq_max, "raw_before": raw_before,
                "events_before": events_before, "codes": list(codes) if codes else None,
            })
        days = []
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT trade_date FROM (VALUES (%s), (%s)) AS d(trade_date)", (start, end))
            if start == end:
                days = [row[0] for row in cur.fetchall()]
        if not days:
            from .dates import trading_days_between
            days = trading_days_between(start, end)
        breaker = ConnectionFailureBreaker()
        started = time.monotonic()
        def runtime_exceeded() -> bool:
            return max_runtime_seconds is not None and time.monotonic() - started >= max_runtime_seconds
        for day in days:
            if day in successful_days:
                summary["days"].append({**successful_days[day], "resumed_skip": True})
                summary["skipped_days"] += 1
                continue
            if runtime_exceeded():
                summary["stopped"] = "runtime"
                break
            if breaker.tripped:
                summary["stopped"] = "upstream_unreachable"
                break
            day_result: dict[str, Any] = {"trade_date": day, "status": "ok", "appended": 0, "new_initialized": 0, "failures": []}
            ingested = _ingest_raw_day(conn, adapter, day, start, end, 1, breaker)
            summary["requests"] += int(ingested["attempts"])
            if ingested["status"] not in ("ok", "empty"):
                day_result["status"] = "error"
                day_result["failures"].append(ingested)
                summary["days"].append(day_result)
                summary["failures"].append(ingested)
                continue
            events, attempts, event_error = _fetch_with_retries(
                lambda: adapter.fetch_qfq_daily_events(day), 1, breaker
            )
            summary["requests"] += attempts
            if event_error is not None:
                failure = {
                    "trade_date": day, "error_kind": "upstream_unreachable",
                    "error": str(event_error),
                }
                day_result["status"] = "error"
                day_result["failures"].append(failure)
                summary["failures"].append(failure)
                summary["days"].append(day_result)
                continue
            with conn.cursor() as cur:
                cur.execute("SELECT DISTINCT stock_code FROM stock_daily_qfq")
                existing = {row[0] for row in cur.fetchall()}
                cur.execute("SELECT DISTINCT stock_code FROM stock_daily_raw WHERE trade_date=%s", (day,))
                raw_codes = {row[0] for row in cur.fetchall()}
            if codes is not None:
                requested = set(codes)
                existing &= requested
                raw_codes &= requested
            missing = sorted(existing - raw_codes)
            unresolved = set(missing)
            expected_absent = set()
            for code in missing:
                probe, attempts, probe_error = _fetch_with_retries(
                    lambda: adapter.fetch_daily(code, day, day, adj="none"),
                    1, breaker,
                )
                summary["requests"] += attempts
                if probe_error is not None:
                    failure = {
                        "trade_date": day, "stock_code": code,
                        "error_kind": "upstream_unreachable", "error": str(probe_error),
                    }
                    day_result["failures"].append(failure)
                    summary["failures"].append(failure)
                    unresolved.add(code)
                elif not probe:
                    expected_absent.add(code)
                if breaker.tripped:
                    break
            unresolved -= expected_absent
            day_result["expected_absent"] = sorted(expected_absent)
            if not raw_codes or unresolved:
                failure = {
                    "trade_date": day,
                    "error_kind": "no_data_for_date" if not raw_codes else "universe_incomplete",
                    "missing_codes": sorted(unresolved),
                    "expected_absent": sorted(expected_absent),
                }
                day_result["status"] = "error"
                day_result["failures"].append(failure)
                summary["failures"].append(failure)
                summary["days"].append(day_result)
                continue
            for code in sorted(existing - expected_absent):
                if runtime_exceeded():
                    summary["stopped"] = "runtime"
                    failure = {"trade_date": day, "error_kind": "runtime", "error": "逐票追加超过耗时上限"}
                    day_result["status"] = "partial_error"
                    day_result["failures"].append(failure)
                    summary["failures"].append(failure)
                    break
                result = append_daily_qfq(
                    code, day, adapters=[_PreloadedEventAdapter(events, adapter)],
                    allow_backfill=resume,
                )
                if result["status"] == "ok":
                    summary["requests"] += 2 * int(bool(result.get("event_processed")))
                    summary["requests"] += 2 * int(result.get("recovery", {}).get("status") == "refreshed")
                    summary["applied_events"] += int(bool(result.get("event_applied")))
                if result["status"] == "ok" and result.get("reconciliation", {}).get("status") not in (None, "passed"):
                    failure = {"stock_code": code, "trade_date": day, "result": result}
                    day_result["failures"].append(failure)
                    summary["failures"].append(failure)
                elif result["status"] == "ok":
                    day_result["appended"] += 1
                    summary["appended"] += 1
                elif result.get("error_kind") == "mixed_adjustflag":
                    day_result["expected_quarantined"] = day_result.get("expected_quarantined", 0) + 1
                    summary["expected_quarantined"] += 1
                else:
                    failure = {"stock_code": code, "trade_date": day, "result": result}
                    day_result["failures"].append(failure)
                    summary["failures"].append(failure)
            for code in sorted(raw_codes - existing):
                if runtime_exceeded():
                    summary["stopped"] = "runtime"
                    failure = {"trade_date": day, "error_kind": "runtime", "error": "新增股票初始化超过耗时上限"}
                    day_result["status"] = "partial_error"
                    day_result["failures"].append(failure)
                    summary["failures"].append(failure)
                    break
                result = initialize_daily_qfq(
                    code, start="20120101", end=day, adapters=[adapter]
                )
                summary["requests"] += 1
                if result["status"] == "ok" and result.get("rows_upserted", 0) > 0 and result.get("data_range"):
                    day_result["new_initialized"] += 1
                    summary["new_initialized"] += 1
                else:
                    failure = {"stock_code": code, "trade_date": day, "result": result}
                    day_result["failures"].append(failure)
                    summary["failures"].append(failure)
            if day_result["failures"]:
                day_result["status"] = "partial_error"
            summary["days"].append(day_result)
        current_day_events = summary["applied_events"]
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM stock_qfq_event")
            event_rows = cur.fetchone()[0]
        summary["applied_events"] = event_rows - events_before
        summary["current_day_events"] = current_day_events
        if breaker.tripped:
            summary["stopped"] = "upstream_unreachable"
        if summary["failures"] or summary.get("stopped"):
            summary["status"] = "partial_error"
        _write_json(output / "incremental-summary.json", summary)
        return {
            "status": summary["status"], "stage": "incremental",
            "appended": summary["appended"],
            "new_initialized": summary["new_initialized"],
            "expected_quarantined": summary["expected_quarantined"],
            "applied_events": summary["applied_events"],
            "requests": summary["requests"],
            "report_dir": str(output),
        }
    except Exception as exc:  # noqa: BLE001 - 增量失败结构化
        summary.update({"status": "error", "error": str(exc)})
        _write_json(output / "incremental-summary.json", summary)
        return {"status": "error", "stage": "incremental", "error": str(exc), "requests": summary["requests"]}
    finally:
        conn.close()


def run_qfq_acceptance(
    *,
    source_report: str,
    retry_report: str,
    mixed_report: str,
    report_dir: str,
    backup_path: str,
    incremental_start: str,
    incremental_end: str,
    work_dsn: str | None = None,
    adapters: Sequence | None = None,
) -> dict:
    output = Path(report_dir)
    output.mkdir(parents=True, exist_ok=True)
    stages: dict[str, dict] = {}
    stages["response_fidelity"] = run_response_fidelity_acceptance(
        source_report=source_report,
        retry_report=retry_report,
        mixed_report=mixed_report,
        report_dir=report_dir,
    )
    prerequisites_ok = stages["response_fidelity"]["status"] == "ok"
    stages["event_reconciliation"] = run_event_reconciliation_acceptance(
        report_dir=report_dir,
        adapters=adapters,
    ) if prerequisites_ok else {
        "status": "error", "error": "响应保真未通过，未执行事件验收", "requests": 0,
    }
    prerequisites_ok = prerequisites_ok and stages["event_reconciliation"]["status"] == "ok"
    if work_dsn is None:
        stages["refresh_reset"] = {
            "status": "error", "error": "未提供独立 refresh/reset 工作库",
        }
        prerequisites_ok = False
    else:
        stages["refresh_reset"] = run_refresh_reset_acceptance(
            work_dsn=work_dsn, report_dir=report_dir,
        )
        prerequisites_ok = prerequisites_ok and stages["refresh_reset"]["status"] == "ok"
    if work_dsn is not None:
        stages["failure_matrix"] = run_failure_matrix_acceptance(
            work_dsn=work_dsn, report_dir=report_dir,
        )
        prerequisites_ok = prerequisites_ok and stages["failure_matrix"]["status"] == "ok"
    stages["incremental"] = run_incremental_acceptance(
        start=incremental_start,
        end=incremental_end,
        report_dir=report_dir,
        backup_path=backup_path,
        prerequisites_ok=prerequisites_ok,
        adapters=adapters,
    )
    verified = all(stage["status"] == "ok" for stage in stages.values())
    summary = {
        "job": "qfq-acceptance",
        "status": "ok" if verified else "error",
        "verified": verified,
        "allow_223": verified,
        "code_complete": True,
        "data_processing_complete": stages["incremental"]["status"] == "ok",
        "hard_acceptance_verified": verified,
        "stages": stages,
        "limitations": {
            "archive_is_not_pure_qfq": True,
            "mixed_quarantine_stocks": 58,
            "mixed_adjustflag_3_rows": 6759,
            "mixed_adjustflag_2_rows": 55113,
            "production_imported": False,
            "other_source_correction": False,
            "cutover": False,
        },
    }
    _write_json(output / "summary.json", summary)
    _write_csv(
        output / "failures.csv", ("stage", "error"),
        [] if verified else [{"stage": "acceptance", "error": "verified=false"}],
    )
    return summary


class _FailureMatrixAdapter:
    name = "baostock"

    def __init__(self, *, daily_events=None, daily_errors=None, factor_errors=None,
                 factors=None, qfq_payload=None):
        self.daily_events = daily_events or {}
        self.daily_errors = daily_errors or {}
        self.factor_errors = factor_errors or {}
        self.factors = factors or []
        self.qfq_payload = qfq_payload

    def fetch_astock_daily(self, trade_date):
        raise FetchError("连续连接失败", kind="connection")

    def fetch_qfq_daily(self, stock_code, start, end):
        return [{
            "stock_code": stock_code, "trade_date": day,
            "open": 10, "high": 11, "low": 9, "close": 10, "preclose": 9.5,
            "volume": 100, "amount": 1000, "adjustflag": 2,
            "turnover_rate": 1, "tradestatus": 1, "change_percent": 0.5, "isST": 0,
        } for day in ("20240102", "20240103")]

    def fetch_qfq_daily_events(self, trade_date):
        if trade_date in self.daily_errors:
            raise self.daily_errors[trade_date]
        return self.daily_events.get(trade_date, [])

    def fetch_qfq_factor_history(self, stock_code, start, end):
        if end in self.factor_errors:
            raise self.factor_errors[end]
        return [row for row in self.factors if str(row["ex_date"]) <= end]

    def fetch_qfq_daily_result(self, stock_code, start, end):
        if self.qfq_payload is None:
            raise ValueError("缺少对账响应")
        raw_rows = [
            row for row in self.qfq_payload["raw_rows"]
            if start <= row[0].replace("-", "") <= end
        ]
        return {
            **self.qfq_payload,
            "raw_rows": raw_rows,
            "rows": map_qfq_rows(list(FIELDS), raw_rows),
        }


def _matrix_raw(dsn: str, day: str) -> None:
    conn, err = connect()
    if err:
        raise RuntimeError(err)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high, low,"
            " close, preclose, volume, amount, turnover_rate, tradestatus,"
            " change_percent, source) VALUES ('600519', %s, 20, 21, 19, 20, 10,"
            " 100, 2000, 1, 1, 100, 'baostock')",
            (day,),
        )
    conn.commit()
    conn.close()


def _matrix_payload(rows: list[tuple[str, str, str, str, str, str]]) -> dict:
    raw_rows = [[
        day, "sh.600519", open_, high, low, close, preclose,
        "1000", "200000", "2", "1", "1", "0.5", "0",
    ] for day, open_, high, low, close, preclose in rows]
    return {
        "fields": list(FIELDS), "raw_rows": raw_rows,
        "rows": map_qfq_rows(list(FIELDS), raw_rows), "pages": 1,
    }


def run_failure_matrix_acceptance(*, work_dsn: str, report_dir: str) -> dict:
    output = Path(report_dir)
    output.mkdir(parents=True, exist_ok=True)
    evidence: dict[str, Any] = {"status": "ok", "scenarios": {}}
    step = "initialize"
    try:
        with _work_dsn(work_dsn):
            conn, err = connect()
            if err:
                raise RuntimeError(err)
            if not _is_test_database(database_name(conn)):
                conn.close()
                raise RuntimeError("故障矩阵只允许独立 qstock_test*")
            conn.close()
            reset_schema(work_dsn)
            conn, _ = connect()
            ensure_schema(conn)
            conn.close()
            initialized = initialize_daily_qfq(
                "600519", start="20240101", end="20240103",
                adapters=[_FailureMatrixAdapter()],
            )
            assert initialized["status"] == "ok", initialized
            step = "daily_failure"
            _matrix_raw(work_dsn, "20240104")
            failed = append_daily_qfq(
                "600519", "20240104",
                adapters=[_FailureMatrixAdapter(
                    daily_errors={"20240104": FetchError("全日事件失败", kind="connection")}
                )],
            )
            conn, _ = connect()
            pending = select_qfq_pending_rows(conn, "600519")
            assert failed["status"] == "error" and failed["error_kind"] == "upstream_unreachable"
            assert failed["rows_upserted"] == 1 and pending == [{"event_date": "20240104", "reason": "factor_unverified"}]
            conn.close()
            evidence["scenarios"]["daily_failure"] = {
                "status": "passed", "rows_upserted": 1, "pending": pending,
            }

            step = "empty_recheck"
            cleared = append_daily_qfq(
                "600519", "20240104", adapters=[_FailureMatrixAdapter()]
            )
            conn, _ = connect()
            pending = select_qfq_pending_rows(conn, "600519")
            assert cleared["status"] == "ok" and not pending
            conn.close()
            evidence["scenarios"]["empty_recheck_clears"] = {
                "status": "passed", "pending": pending,
            }

            step = "factor_failure"
            factor_failed = append_daily_qfq(
                "600519", "20240104",
                adapters=[_FailureMatrixAdapter(
                    daily_events={"20240104": [{"stock_code": "600519", "ex_date": "20240104"}]},
                    factor_errors={"20240104": FetchError("单票因子失败", kind="connection")},
                )],
            )
            conn, _ = connect()
            pending = select_qfq_pending_rows(conn, "600519")
            assert factor_failed["status"] == "error" and pending == [{"event_date": "20240104", "reason": "reanchor_pending"}]
            conn.close()
            evidence["scenarios"]["factor_failure"] = {
                "status": "passed", "pending": pending,
            }

            step = "multi_pending"
            _matrix_raw(work_dsn, "20240105")
            multi = append_daily_qfq(
                "600519", "20240105",
                adapters=[_FailureMatrixAdapter(
                    daily_events={"20240105": [{"stock_code": "600519", "ex_date": "20240105"}]},
                    factor_errors={"20240105": FetchError("第二日因子失败", kind="connection")},
                )],
            )
            conn, _ = connect()
            pending = select_qfq_pending_rows(conn, "600519")
            assert multi["status"] == "error" and len(pending) == 2
            conn.close()
            evidence["scenarios"]["multi_pending"] = {
                "status": "passed", "pending": pending,
            }

            factors = [
                {"stock_code": "600519", "ex_date": "20240101", "foreAdjustFactor": "0.25"},
                {"stock_code": "600519", "ex_date": "20240104", "foreAdjustFactor": "0.5"},
                {"stock_code": "600519", "ex_date": "20240105", "foreAdjustFactor": "0.75"},
                {"stock_code": "600519", "ex_date": "20240106", "foreAdjustFactor": "1"},
            ]
            step = "ordered_recovery"
            _matrix_raw(work_dsn, "20240106")
            payload = _matrix_payload([
                ("2024-01-02", "2.5", "2.75", "2.25", "2.5", "2.375"),
                ("2024-01-03", "2.5", "2.75", "2.25", "2.5", "2.375"),
                ("2024-01-04", "10", "10.5", "9.5", "10", "5"),
                ("2024-01-05", "15", "15.75", "14.25", "15", "7.5"),
                ("2024-01-06", "20", "21", "19", "20", "10"),
            ])
            recovered = append_daily_qfq(
                "600519", "20240106",
                adapters=[_FailureMatrixAdapter(
                    daily_events={
                        day: [{"stock_code": "600519", "ex_date": day}]
                        for day in ("20240104", "20240105", "20240106")
                    },
                    factors=factors, qfq_payload=payload,
                )],
            )
            conn, _ = connect()
            pending = select_qfq_pending_rows(conn, "600519")
            with conn.cursor() as cur:
                cur.execute("SELECT ex_date FROM stock_qfq_event WHERE stock_code='600519' ORDER BY ex_date")
                applied = [row[0] for row in cur.fetchall()]
            evidence["scenarios"]["ordered_recovery"] = {
                "status": "passed", "pending": pending,
                "applied_events": applied, "result": recovered,
            }
            assert recovered["status"] == "ok" and recovered["reconciliation"]["status"] == "passed", recovered
            assert not pending and applied == ["20240104", "20240105", "20240106"], (pending, applied)
            conn.close()
            mixed_rows = [{
                "stock_code": "000001", "trade_date": day,
                "open": 10, "high": 11, "low": 9, "close": 10, "preclose": 9.5,
                "volume": 100, "amount": 1000, "adjustflag": flag,
                "turnover_rate": 1, "tradestatus": 1, "change_percent": 0.5, "isST": 0,
            } for day, flag in (("20240102", 3), ("20240103", 2))]
            conn, _ = connect()
            with conn.cursor() as cur:
                replace_daily_qfq_rows(cur, "000001", "20240101", "20240131", mixed_rows, "baostock", anchor=None)
                insert_qfq_commit(
                    cur, run_id="mixed-acceptance", stock_code="000001",
                    target_hash=business_hash(mixed_rows), pre_hash=None,
                    rows=2, first_date="20240102", last_date="20240103",
                    anchor_date=None, window_start="20240101", window_end="20240131",
                )
                cur.execute(
                    "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high, low,"
                    " close, preclose, volume, amount, turnover_rate, tradestatus,"
                    " change_percent, source) VALUES ('000001', '20240104', 20, 21, 19,"
                    " 20, 10, 100, 2000, 1, 1, 100, 'baostock')"
                )
            conn.commit()
            mixed = append_daily_qfq(
                "000001", "20240104",
                adapters=[_FailureMatrixAdapter(
                    daily_events={"20240104": [{"stock_code": "000001", "ex_date": "20240104"}]},
                    factors=[{"stock_code": "000001", "ex_date": "20240101", "foreAdjustFactor": "0.5"}],
                )],
            )
            conn, _ = connect()
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM stock_qfq_event WHERE stock_code='000001'")
                mixed_events = cur.fetchone()[0]
            assert mixed["status"] == "error" and mixed["error_kind"] == "mixed_adjustflag" and mixed_events == 0
            conn.close()
            evidence["scenarios"]["mixed_quarantine"] = {
                "status": "passed", "error_kind": mixed["error_kind"],
                "event_rows": mixed_events,
            }
            conn, _ = connect()
            with conn.cursor() as cur:
                cur.execute("DELETE FROM stock_daily_raw")
                cur.execute("DELETE FROM stock_qfq_event")
            conn.commit()
            backup_path = output / "connection-backup.dump"
            subprocess.run([
                _pg_tool("pg_dump"), work_dsn, "--format=custom",
                "--table=public.stock_daily_qfq", f"--file={backup_path}",
            ], check=True, capture_output=True, text=True)
            stopped = run_incremental_acceptance(
                start="20240107", end="20240111",
                report_dir=str(output / "connection-breaker"),
                backup_path=str(backup_path), prerequisites_ok=True,
                adapters=[_FailureMatrixAdapter()], codes=["600519"],
            )
            if not (output / "connection-breaker" / "incremental-summary.json").exists():
                raise RuntimeError(f"connection breaker returned: {stopped}")
            stopped_summary = json.loads((output / "connection-breaker" / "incremental-summary.json").read_text())
            assert stopped_summary["stopped"] == "upstream_unreachable" and stopped_summary["requests"] == 3, stopped
            evidence["scenarios"]["connection_breaker"] = {
                "status": "passed", "stopped": stopped_summary["stopped"],
                "requests": stopped_summary["requests"],
            }
        _write_json(output / "failure-matrix.json", evidence)
        return {"status": "ok", "stage": "failure_matrix", "report_dir": str(output)}
    except Exception as exc:  # noqa: BLE001 - 故障矩阵证据失败
        evidence.update({"status": "error", "error": f"{step}: {exc}"})
        _write_json(output / "failure-matrix.json", evidence)
        return {"status": "error", "stage": "failure_matrix", "error": f"{step}: {exc}"}
