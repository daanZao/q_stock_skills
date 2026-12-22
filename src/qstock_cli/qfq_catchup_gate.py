"""#218/#250 恢复基线后的有界追赶门禁。"""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Sequence

from .adapters import default_qfq_event_adapters
from qstock_core.utils.dates import normalize_date, trading_days_between
from qstock_core.runtime.db import connect
from qstock_core.runtime.pg_tools import validate_backup
from .qfq_backfill import _is_test_database, _write_json, database_name, db_identity
from .qfq_incremental import run_daily_qfq_increment
from .qfq_restore_baseline import load_restore_baseline, verify_restore_baseline
from qstock_core.read_model.repository import select_all_qfq_pending
from qstock_core.runtime.runtime_policy import DEFAULT_INCREMENTAL_MAX_RUNTIME_SECONDS, is_production_enabled


def _start_after(baseline_date: str) -> str:
    return (
        datetime.strptime(baseline_date, "%Y%m%d") + timedelta(days=1)
    ).strftime("%Y%m%d")


def run_incremental_acceptance(
    *,
    end: str,
    report_dir: str,
    backup_path: str,
    restore_baseline: str,
    prerequisites_ok: bool,
    adapters: Sequence | None = None,
    codes: Sequence[str] | None = None,
    max_runtime_seconds: int | None = DEFAULT_INCREMENTAL_MAX_RUNTIME_SECONDS,
    allow_production: bool = False,
    resume: bool = False,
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
    try:
        baseline_bytes = Path(restore_baseline).read_bytes()
        end = normalize_date(end)
    except (OSError, ValueError) as exc:
        return {
            "status": "error", "stage": "incremental",
            "error": f"追赶参数或备份不可读: {exc}", "error_kind": "invalid_args",
            "requests": 0,
        }
    baseline_sha256 = hashlib.sha256(baseline_bytes).hexdigest()
    output = Path(report_dir)
    output.mkdir(parents=True, exist_ok=True)
    manifest_path = output / "incremental-manifest.json"
    previous_summary = None
    manifest: dict[str, Any] = {}
    if resume:
        if not manifest_path.exists():
            return {
                "status": "error", "stage": "incremental",
                "error": "resume 需要同报告目录的 incremental-manifest.json",
                "error_kind": "resume_manifest_required", "requests": 0,
            }
        try:
            manifest = json.loads(manifest_path.read_text())
            expected_codes = list(codes) if codes else None
            if (
                manifest.get("end") != end
                or manifest.get("backup_path") != backup_path
                or manifest.get("codes") != expected_codes
                or manifest.get("restore_baseline") != restore_baseline
                or manifest.get("restore_baseline_sha256") != baseline_sha256
            ):
                return {
                    "status": "error", "stage": "incremental",
                    "error": "resume 的基线、窗口、备份或 Universe 与原 manifest 不符",
                    "error_kind": "resume_manifest_mismatch", "requests": 0,
                }
            summary_path = output / "incremental-summary.json"
            if summary_path.exists():
                previous_summary = json.loads(summary_path.read_text())
        except (OSError, ValueError) as exc:
            return {
                "status": "error", "stage": "incremental",
                "error": f"resume 工件不可读: {exc}",
                "error_kind": "resume_manifest_mismatch", "requests": 0,
            }
    adapter: Any = (adapters if adapters is not None else default_qfq_event_adapters())[0]
    conn, err = connect()
    if err:
        return {"status": "error", "stage": "incremental", "error": err, "requests": 0}
    summary: dict[str, Any] = {
        "status": "ok", "end": end,
        "appended": 0, "new_initialized": 0, "expected_quarantined": 0,
        "applied_events": 0, "requests": 0, "requests_estimated": True,
        "resumed": resume, "skipped_days": 0, "days": [], "failures": [],
        "watermark_lags": [],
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
        current_db_identity = db_identity(conn)
        if resume:
            loaded = load_restore_baseline(
                restore_baseline, require_source=production)
            if loaded["status"] != "ok":
                return {"stage": "incremental", "requests": 0, **loaded}
            baseline = loaded["baseline"]
            baseline_date = baseline["baseline_date"]
            start = _start_after(baseline_date)
            if (
                manifest.get("db_identity") != current_db_identity
                or baseline.get("db_identity") != current_db_identity
                or manifest.get("baseline_date") != baseline_date
                or manifest.get("start") != start
            ):
                return {
                    "status": "error", "stage": "incremental",
                    "error": "resume 的恢复库身份、基线日或推导窗口与原 manifest 不符",
                    "error_kind": "resume_manifest_mismatch", "requests": 0,
                }
        else:
            verified = verify_restore_baseline(
                conn, restore_baseline, require_source=production)
            if verified["status"] != "ok":
                return {"stage": "incremental", "requests": 0, **verified}
            baseline = verified["baseline"]
            baseline_date = baseline["baseline_date"]
            start = _start_after(baseline_date)
        if start > end or not trading_days_between(start, end):
            return {
                "status": "error", "stage": "incremental",
                "error": f"恢复基线推导窗口为空或反向: {start}~{end}",
                "error_kind": "invalid_window", "requests": 0,
            }
        with conn.cursor() as cur:
            cur.execute("SELECT max(trade_date) FROM stock_daily_qfq")
            qfq_max = cur.fetchone()[0]
        if resume and qfq_max is not None and str(qfq_max) > end:
            return {
                "status": "error", "stage": "incremental",
                "error": f"候选库已覆盖 {end} 之后数据",
                "error_kind": "already_caught_up", "requests": 0,
            }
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
            manifest = {
                "start": start,
                "end": end,
                "backup_path": backup_path,
                "restore_baseline": restore_baseline,
                "restore_baseline_sha256": baseline_sha256,
                "db_identity": current_db_identity,
                "baseline_date": baseline_date,
                "initial_universe": verified["baseline"]["universe"]["codes"],
                "new_stock_codes": [],
                "codes": list(codes) if codes else None,
            }
            _write_json(manifest_path, manifest)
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
            new_stock_start=start,
        )
        summary["watermark_lags"] = baseline.get("watermark_lags", [])
        unresolved_pending = [
            item for item in select_all_qfq_pending(conn)
            if item["event_date"] <= end
        ]
        summary["pending_unresolved"] = len(unresolved_pending)
        if unresolved_pending:
            summary["status"] = "partial_error"
            summary["failures"].append({
                "error_kind": "pending_unresolved",
                "rows": unresolved_pending,
            })
        manifest["new_stock_codes"] = sorted(set(
            manifest.get("new_stock_codes", [])) | set(summary.get("new_stock_codes", [])))
        _write_json(manifest_path, manifest)
        _write_json(output / "incremental-summary.json", summary)
        return {
            "status": summary["status"], "stage": "incremental",
            "appended": summary["appended"],
            "new_initialized": summary["new_initialized"],
            "expected_quarantined": summary["expected_quarantined"],
            "watermark_lags": summary["watermark_lags"],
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


def run_frequency_catchup(
    *,
    frequency: str,
    end: str,
    report_dir: str,
    backup_path: str,
    restore_baseline: str | None,
    max_runtime_seconds: int | None,
    resume: bool = False,
) -> dict:
    """非日线频率的追赶分派 seam（#364 接线；T4/T5 填实各自 hook）。

    日线 `d` 继续由 scheduler 直接调用 `run_incremental_acceptance`；本入口只
    承接 `60`/`w`，当前返回结构化 `unsupported`，不触碰日线 raw/qfq 表。
    """
    if frequency == "60":
        return run_minute60_catchup(
            end=end, report_dir=report_dir, backup_path=backup_path,
            restore_baseline=restore_baseline,
            max_runtime_seconds=max_runtime_seconds, resume=resume,
        )
    if frequency == "w":
        return run_weekly_catchup(
            end=end, report_dir=report_dir, backup_path=backup_path,
            restore_baseline=restore_baseline,
            max_runtime_seconds=max_runtime_seconds, resume=resume,
        )
    raise ValueError(f"不支持的 frequency: {frequency!r}")


def _catchup_not_implemented(frequency: str) -> dict:
    return {
        "status": "error",
        "stage": "unsupported",
        "job": "qfq-catchup",
        "frequency": frequency,
        "error": (
            f"qfq-catchup --frequency {frequency} 尚未实现（#365/#366 接入）；"
            "尚无任何写入"
        ),
        "error_kind": "unsupported",
    }


def run_minute60_catchup(**_kwargs: Any) -> dict:
    """T4：60 分钟线有界追赶（#365，spec #354 §2.3，ADR 0030 §2）。"""
    from .minute60_qfq import run_minute60_catchup as _run

    return _run(**_kwargs)


def run_weekly_catchup(**kwargs: Any) -> dict:
    """T5 周线有界追赶（#366）：干净票本地重算，实现见 weekly_qfq。"""
    from .weekly_qfq import run_weekly_catchup as _run_weekly_catchup

    return _run_weekly_catchup(**kwargs)
