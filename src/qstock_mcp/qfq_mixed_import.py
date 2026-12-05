"""既有 qfq 混合响应的零上游暂存导入（issue #226）。"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path

from .db import connect, ensure_schema
from .qfq_backup import backup_qfq
from .qfq_backfill import (
    FIELDS,
    _commit_stock,
    _completeness,
    _is_test_database,
    _read_json,
    _read_json_gz,
    _stock_dir,
    _write_csv,
    _write_json,
    _write_json_gz,
    business_hash,
    database_name,
    db_identity,
    new_run_id,
    response_sha256,
    try_lock_qfq_run,
    unlock_qfq_run,
)

TOOL = "qfq-mixed-import"
_UTC = timezone.utc


def _error(message: str, *, kind: str, **extra) -> dict:
    return {
        "status": "error",
        "stage": "error",
        "job": TOOL,
        "error": message,
        "error_kind": kind,
        **extra,
    }


def _source_plan(source: Path, identity: str) -> tuple[dict, list[str]]:
    manifest = _read_json(source / "manifest.json")
    if manifest.get("command") != "qfq-backfill":
        raise ValueError("来源运行不是 qfq-backfill")
    if manifest.get("db_identity") != identity:
        raise ValueError("来源 manifest 的 db_identity 与目标库不一致")
    with (source / "failures.csv").open(newline="", encoding="utf-8") as handle:
        codes = sorted({
            row["stock_code"]
            for row in csv.DictReader(handle)
            if row.get("error_kind") == "invalid_response"
        })
    if not codes:
        raise ValueError("来源 failures.csv 没有 invalid_response 暂存")
    unknown = set(codes) - set(manifest.get("codes") or [])
    if unknown:
        raise ValueError(f"失败清单超出来源 Universe: {sorted(unknown)}")
    return manifest, codes


def _validate_staged(source: Path, code: str, manifest: dict) -> dict:
    directory = _stock_dir(source, code)
    compressed = directory / "response.json.gz"
    payload = (
        _read_json_gz(compressed)
        if compressed.exists()
        else _read_json(directory / "response.json")
    )
    previous = _read_json(directory / "validation.json")
    fields = list(payload.get("fields") or [])
    raw_rows = list(payload.get("raw_rows") or [])
    mapped = list(payload.get("mapped_rows") or [])
    pages = int(payload.get("pages") or 0)
    digest = response_sha256(fields, raw_rows, pages)
    if digest != payload.get("response_sha256") or digest != previous.get("response_sha256"):
        raise ValueError(f"{code} 响应哈希与来源工件不一致")

    errors: list[str] = []
    if fields != list(FIELDS):
        errors.append("fields 不一致")
    if len(mapped) != len(raw_rows):
        errors.append("映射行数与原始行数不一致")
    start = manifest["start"]
    end = manifest["end"]
    seen: set[str] = set()
    raw_adjustflags: list[str] = []
    for index, raw in enumerate(raw_rows):
        if len(raw) != len(fields):
            errors.append(f"第 {index} 行列数不一致")
            continue
        item = dict(zip(fields, raw))
        if str(item.get("code") or "").split(".", 1)[-1] != code:
            errors.append(f"第 {index} 行 code 不一致")
        raw_adjustflags.append(str(item.get("adjustflag") or ""))
        if raw_adjustflags[-1] not in ("2", "3"):
            errors.append(f"第 {index} 行 adjustflag 非法")
        day = str(item.get("date") or "").replace("-", "")
        if not start <= day <= end:
            errors.append(f"第 {index} 行日期越界")
        if day in seen:
            errors.append(f"第 {index} 行日期重复")
        seen.add(day)
    for index, row in enumerate(mapped):
        if str(row.get("stock_code") or "") != code:
            errors.append(f"映射第 {index} 行 code 不一致")
        if not start <= str(row.get("trade_date") or "") <= end:
            errors.append(f"映射第 {index} 行日期越界")
        if str(row.get("adjustflag") or "") != raw_adjustflags[index]:
            errors.append(f"映射第 {index} 行 adjustflag 与原始行不一致")
    if errors:
        raise ValueError("; ".join(errors[:20]))
    completeness = _completeness(len(mapped), pages)
    if completeness != "complete":
        raise ValueError(f"响应完整性未证明: {completeness}")

    mapped.sort(key=lambda row: str(row["trade_date"]))
    mixed = any(int(row["adjustflag"]) == 3 for row in mapped)
    anchor = None if mixed else str(mapped[-1]["trade_date"])
    rows = [
        {
            **row,
            "source": "baostock",
            "value_origin": "upstream_qfq",
            "qfq_anchor_date": anchor,
            "adjustment_status": None,
        }
        for row in mapped
    ]
    return {
        "rows": rows,
        "target_hash": business_hash(rows),
        "anchor": anchor,
        "first_date": str(mapped[0]["trade_date"]),
        "last_date": str(mapped[-1]["trade_date"]),
        "mixed": mixed,
        "raw_rows": sum(int(row["adjustflag"]) == 3 for row in mapped),
        "qfq_rows": sum(int(row["adjustflag"]) == 2 for row in mapped),
        "pages": pages,
        "response_sha256": digest,
        "payload": payload,
    }


def run_qfq_mixed_import(
    *,
    source_report: str,
    report_dir: str,
    backup_dir: str | None = None,
    now: datetime | None = None,
) -> dict:
    source = Path(source_report)
    report = Path(report_dir)
    conn, err = connect()
    if err:
        return _error(err, kind="db_unavailable")
    locked = False
    try:
        identity = db_identity(conn)
        if not _is_test_database(database_name(conn)):
            return _error("暂存导入仅允许 qstock_test*", kind="test_db_required")
        try:
            source_manifest, codes = _source_plan(source, identity)
        except (OSError, ValueError, KeyError) as exc:
            return _error(str(exc), kind="source_invalid")
        if report.exists() and any(report.iterdir()):
            return _error("新导入报告目录必须不存在或为空", kind="report_exists")
        ensure_schema(conn)
        if not try_lock_qfq_run(conn):
            return _error("另一个 qfq 运行正在执行", kind="qfq_locked")
        locked = True
        run_id = new_run_id(now)
        report.mkdir(parents=True, exist_ok=True)
        manifest = {
            "schema_version": 1,
            "issue": "226",
            "command": TOOL,
            "run_id": run_id,
            "created_at": datetime.now(_UTC).isoformat(timespec="seconds"),
            "db_identity": identity,
            "source_run_id": source_manifest["run_id"],
            "source_report": str(source),
            "start": source_manifest["start"],
            "end": source_manifest["end"],
            "codes": codes,
            "requests": 0,
        }
        _write_json(report / "manifest.json", manifest)
        backup = None
        if backup_dir is not None:
            backup = backup_qfq(
                conn,
                Path(backup_dir) / "qfq_backup.json.gz",
                stock_codes=codes,
                run_id=run_id,
            )
        with conn.cursor() as cur:
            cur.execute("SELECT max(trade_date) FROM stock_daily_qfq")
            qfq_max_date = cur.fetchone()[0]
        _write_json(report / "preflight.json", {
            "run_id": run_id,
            "target_db": database_name(conn),
            "start": manifest["start"],
            "end": manifest["end"],
            "selected_count": len(codes),
            "qfq_max_date": qfq_max_date,
            "requests": 0,
            "write_tables": [
                "stock_daily_qfq", "qfq_backfill_commit", "collection_log",
            ],
            "backup": backup,
        })
        summary = {
            "status": "ok",
            "stage": "ingested",
            "run_id": run_id,
            "selected_count": len(codes),
            "committed": 0,
            "failed": 0,
            "mixed_responses": 0,
            "upstream_raw_rows": 0,
            "upstream_qfq_rows": 0,
            "requests": 0,
            "pages": 0,
        }
        failures = []
        committed_hashes = []
        for code in codes:
            try:
                staged = _validate_staged(source, code, source_manifest)
                directory = _stock_dir(report, code)
                _write_json_gz(directory / "response.json.gz", staged["payload"])
                _write_json(directory / "validation.json", {
                    "stock_code": code,
                    "ok": True,
                    "count": len(staged["rows"]),
                    "first_date": staged["first_date"],
                    "last_date": staged["last_date"],
                    "anchor": staged["anchor"],
                    "mixed_adjustflag": staged["mixed"],
                    "response_sha256": staged["response_sha256"],
                    "target_hash": staged["target_hash"],
                })
                _commit_stock(
                    conn,
                    report=report,
                    manifest=manifest,
                    stock_code=code,
                    start=manifest["start"],
                    end=manifest["end"],
                    staged=staged,
                    source="baostock",
                )
                summary["committed"] = int(summary["committed"]) + 1
                summary["mixed_responses"] = (
                    int(summary["mixed_responses"]) + int(staged["mixed"])
                )
                summary["upstream_raw_rows"] = (
                    int(summary["upstream_raw_rows"]) + int(staged["raw_rows"])
                )
                summary["upstream_qfq_rows"] = (
                    int(summary["upstream_qfq_rows"]) + int(staged["qfq_rows"])
                )
                summary["pages"] = int(summary["pages"]) + int(staged["pages"])
                committed_hashes.append({
                    "stock_code": code,
                    "rows": len(staged["rows"]),
                    "first_date": staged["first_date"],
                    "last_date": staged["last_date"],
                    "hash": staged["target_hash"],
                })
            except Exception as exc:  # noqa: BLE001 - 单票失败隔离
                failures.append({"stock_code": code, "error": str(exc)})
        summary["failed"] = len(failures)
        if failures:
            summary["status"] = "partial_error"
            summary["stage"] = "partial"
        summary["failures"] = failures
        summary["note"] = "混合响应已整窗隔离；入库不代表 qfq 可用"
        _write_csv(
            report / "failures.csv",
            ("stock_code", "error"),
            failures,
        )
        _write_csv(
            report / "stock_hashes.csv",
            ("stock_code", "rows", "first_date", "last_date", "hash"),
            committed_hashes,
        )
        _write_json(report / "summary.json", summary)
        return {
            "status": summary["status"],
            "stage": summary["stage"],
            "job": TOOL,
            "run_id": run_id,
            "report_dir": str(report),
            "summary": summary,
        }
    except Exception as exc:  # noqa: BLE001 - CLI 结构化错误
        return _error(str(exc), kind="import_failed")
    finally:
        if locked:
            unlock_qfq_run(conn)
        conn.close()
