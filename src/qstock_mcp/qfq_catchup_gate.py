"""#218 生产冻结后有界追赶外层门禁。"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any, Sequence

from .adapters import default_qfq_event_adapters
from .db import connect
from .pg_tools import validate_backup
from .qfq_backfill import (
    _is_test_database,
    _write_json,
    codes_sha256,
    database_name,
)
from .qfq_incremental import run_daily_qfq_increment
from .runtime_policy import DEFAULT_INCREMENTAL_MAX_RUNTIME_SECONDS, is_production_enabled


def run_incremental_acceptance(
    *,
    start: str,
    end: str,
    report_dir: str,
    backup_path: str,
    prerequisites_ok: bool,
    adapters: Sequence | None = None,
    codes: Sequence[str] | None = None,
    max_runtime_seconds: int | None = DEFAULT_INCREMENTAL_MAX_RUNTIME_SECONDS,
    allow_production: bool = False,
    resume: bool = False,
    source_manifest: str | None = None,
) -> dict:
    if not prerequisites_ok:
        return {
            "status": "error", "stage": "incremental",
            "error": "前置验收未通过，禁止真实增量", "error_kind": "prerequisites_failed",
            "requests": 0,
        }
    if not Path(backup_path).exists():
        return {"status": "error", "stage": "incremental", "error": "增量回滚备份不存在", "error_kind": "backup_required", "requests": 0}
    try:
        validate_backup(backup_path)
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
            if not allow_production:
                return {
                    "status": "error", "stage": "incremental",
                    "error": "生产追赶必须经 qstock-scheduler qfq-catchup 显式授权",
                    "error_kind": "production_entry_required", "requests": 0,
                }
            if not is_production_enabled():
                return {
                    "status": "error", "stage": "incremental",
                    "error": "生产追赶需要 QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true",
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
        summary = run_daily_qfq_increment(
            conn,
            adapter,
            start=start,
            end=end,
            codes=codes,
            max_runtime_seconds=max_runtime_seconds,
            allow_backfill=resume,
            successful_days=successful_days,
            resumed=resume,
        )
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
