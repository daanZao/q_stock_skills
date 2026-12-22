"""#250 恢复基线的生成与复验。

频率范围（#367，spec #354 / ADR 0030）：恢复基线 `schema_version=2` 只覆盖
**日线**三表（`stock_daily_qfq` / `stock_daily_raw` / `stock_qfq_event`）与日线
提交台账。`60` 分钟线（依赖日线比值）与 `w` 周线（日线聚合 / 混合票上游直取）
**不纳入基线覆盖**，CLI 输出以 `frequency_scope="d"` 与
`frequency_not_supported` 显式披露（不改变基线 JSON schema 2，兼容既有基线
文件）；基线对齐不被当作分钟/周线覆盖证明。周线有界追赶
（`weekly_qfq.run_weekly_catchup`）仅取基线 `baseline_date` 作本地重算起点，
不校验、不证明 `stock_weekly_qfq` 行；其来源绑定沿基线 `source` 身份声明。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qstock_core.runtime.db import connect
from .qfq_backfill import (
    _is_test_database,
    _write_json,
    business_hash,
    codes_sha256,
    database_name,
    db_identity,
)
from qstock_core.read_model.repository import select_all_qfq_pending, select_qfq_business_rows, select_qfq_mixed_window

FREQUENCY_SCOPE = "d"
FREQUENCY_NOT_SUPPORTED: dict[str, str] = {
    "60": (
        "恢复基线仅覆盖日线三表；60 分钟线 qfq 依赖日线比值本地重建，"
        "不由基线水位/哈希证明覆盖"
    ),
    "w": (
        "恢复基线仅覆盖日线三表；周线为日线派生/混合票上游直取，"
        "周线有界追赶只用 baseline_date 作本地重算起点，不证明周线覆盖"
    ),
}


def frequency_scope() -> dict[str, Any]:
    """恢复基线频率归属声明（d 覆盖；60/w 显式 not_supported）。"""
    return {"scope": FREQUENCY_SCOPE, "not_supported": dict(FREQUENCY_NOT_SUPPORTED)}


def _table_state(conn, table: str, date_column: str) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(f"SELECT count(*), max({date_column}) FROM {table}")
        rows, max_date = cur.fetchone()
    return {"rows": rows, "max_date": max_date}


def _verified_commit_lag(
    conn,
    item: dict[str, Any],
    baseline_date: str,
    pending_codes: set[str],
    mixed_codes: set[str],
) -> dict[str, Any] | None:
    code = item["stock_code"]
    max_date = item["max_date"]
    if max_date >= baseline_date or code in pending_codes or code in mixed_codes:
        return None
    with conn.cursor() as cur:
        cur.execute(
            "SELECT run_id, target_hash, rows, first_date, last_date, anchor_date,"
            " window_start, window_end FROM qfq_backfill_commit"
            " WHERE stock_code=%s ORDER BY committed_at DESC, run_id DESC LIMIT 1",
            (code,),
        )
        row = cur.fetchone()
    if row is None:
        return None
    commit = dict(zip(
        (
            "run_id", "target_hash", "rows", "first_date", "last_date",
            "anchor_date", "window_start", "window_end",
        ),
        row,
    ))
    window_start = commit["window_start"]
    window_end = commit["window_end"]
    if (
        window_start is None
        or window_end is None
        or window_start > window_end
        or window_end < baseline_date
        or commit["last_date"] != max_date
        or commit["anchor_date"] != max_date
    ):
        return None
    rows = select_qfq_business_rows(conn, code, window_start, window_end)
    if (
        not rows
        or commit["rows"] != len(rows)
        or commit["first_date"] != rows[0]["trade_date"]
        or commit["last_date"] != rows[-1]["trade_date"]
        or commit["target_hash"] != business_hash(rows)
    ):
        return None
    return {
        "stock_code": code,
        "max_date": max_date,
        "evidence_class": "verified_commit_lag",
        "run_id": commit["run_id"],
        "window_start": window_start,
        "window_end": window_end,
        "target_hash": commit["target_hash"],
    }


def _snapshot(conn) -> dict[str, Any]:
    tables = {
        "qfq": _table_state(conn, "stock_daily_qfq", "trade_date"),
        "raw": _table_state(conn, "stock_daily_raw", "trade_date"),
        "event": _table_state(conn, "stock_qfq_event", "ex_date"),
    }
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stock_code, max(trade_date) FROM stock_daily_qfq"
            " GROUP BY stock_code ORDER BY stock_code"
        )
        watermarks = [
            {"stock_code": code, "max_date": max_date}
            for code, max_date in cur.fetchall()
        ]
    codes = [item["stock_code"] for item in watermarks]
    mixed = []
    for code in codes:
        window = select_qfq_mixed_window(conn, code, "00000000", tables["qfq"]["max_date"])
        if window is not None:
            mixed.append({"stock_code": code, **window})
    pending = select_all_qfq_pending(conn)
    pending_codes = {item["stock_code"] for item in pending}
    mixed_codes = {item["stock_code"] for item in mixed}
    watermark_lags = [
        lag
        for item in watermarks
        if tables["qfq"]["max_date"] is not None
        for lag in [_verified_commit_lag(
            conn, item, tables["qfq"]["max_date"], pending_codes, mixed_codes
        )]
        if lag is not None
    ]
    return {
        "schema_version": 2,
        "status": "ok",
        "db_identity": db_identity(conn),
        "baseline_date": tables["qfq"]["max_date"],
        "tables": tables,
        "universe": {
            "codes": codes,
            "count": len(codes),
            "codes_sha256": codes_sha256(codes),
        },
        "stock_watermarks": watermarks,
        "watermark_lags": watermark_lags,
        "pending": pending,
        "mixed_quarantine": mixed,
    }


def _alignment_failures(baseline: dict[str, Any]) -> list[dict[str, Any]]:
    baseline_date = baseline["baseline_date"]
    if baseline_date is None:
        return [{"error_kind": "qfq_empty"}]
    failures = []
    verified_lag_codes = {
        item["stock_code"] for item in baseline.get("watermark_lags", [])
    }
    raw = baseline["tables"]["raw"]
    if raw["rows"] and raw["max_date"] != baseline_date:
        failures.append({
            "error_kind": "raw_watermark_mismatch",
            "expected": baseline_date,
            "actual": raw["max_date"],
        })
    for item in baseline["stock_watermarks"]:
        if (
            item["max_date"] != baseline_date
            and item["stock_code"] not in verified_lag_codes
        ):
            failures.append({
                "error_kind": "qfq_stock_watermark_mismatch",
                "stock_code": item["stock_code"],
                "expected": baseline_date,
                "actual": item["max_date"],
            })
    event_max = baseline["tables"]["event"]["max_date"]
    if event_max is not None and event_max > baseline_date:
        failures.append({
            "error_kind": "event_after_baseline",
            "expected": baseline_date,
            "actual": event_max,
        })
    return failures


def _source_is_current(source: dict[str, Any]) -> bool:
    if not source:
        return True
    try:
        if source.get("type") == "postgresql_restore":
            return (
                hashlib.sha256(Path(source["restore_report"]).read_bytes()).hexdigest()
                == source.get("restore_report_sha256")
            )
        if source.get("type") == "legacy_frozen":
            acceptance = Path(source["acceptance_report"])
            return all((
                hashlib.sha256((acceptance / "final-summary.json").read_bytes()).hexdigest()
                == source.get("final_summary_sha256"),
                hashlib.sha256((acceptance / "postflight.json").read_bytes()).hexdigest()
                == source.get("postflight_sha256"),
                hashlib.sha256(Path(source["source_manifest"]).read_bytes()).hexdigest()
                == source.get("source_manifest_sha256"),
                hashlib.sha256(Path(source["qfq_family_manifest"]).read_bytes()).hexdigest()
                == source.get("qfq_family_manifest_sha256"),
            ))
    except (OSError, KeyError, TypeError):
        return False
    return False


def load_restore_baseline(
    path: str, *, require_source: bool = False
) -> dict[str, Any]:
    try:
        stored = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {
            "status": "error",
            "error": f"恢复基线不可读: {exc}",
            "error_kind": "restore_baseline_required",
        }
    if stored.get("schema_version") != 2:
        return {
            "status": "error",
            "error": "恢复基线格式版本不受支持，请用 qfq-restore-baseline 重新生成 schema 2",
            "error_kind": "restore_baseline_version_unsupported",
        }
    if require_source and not stored.get("source"):
        return {
            "status": "error",
            "error": "生产追赶必须绑定恢复报告或显式历史迁移证据",
            "error_kind": "restore_source_required",
        }
    if not _source_is_current(stored.get("source") or {}):
        return {
            "status": "error",
            "error": "恢复基线绑定的来源报告或历史证据已变化",
            "error_kind": "restore_source_mismatch",
        }
    if stored.get("status") != "ok":
        return {
            "status": "error",
            "error": "恢复基线状态不可用于追赶",
            "error_kind": "restore_baseline_mismatch",
        }
    return {"status": "ok", "baseline": stored}


def verify_restore_baseline(
    conn, path: str, *, require_source: bool = False
) -> dict[str, Any]:
    loaded = load_restore_baseline(path, require_source=require_source)
    if loaded["status"] != "ok":
        return loaded
    stored = loaded["baseline"]
    actual = _snapshot(conn)
    compared = (
        "schema_version",
        "status",
        "db_identity",
        "baseline_date",
        "tables",
        "universe",
        "stock_watermarks",
        "watermark_lags",
        "pending",
        "mixed_quarantine",
    )
    if stored.get("status") != "ok" or any(
        stored.get(field) != actual.get(field) for field in compared
    ):
        return {
            "status": "error",
            "error": "恢复基线与当前库内水位、Universe 或状态不符",
            "error_kind": "restore_baseline_mismatch",
        }
    return {"status": "ok", "baseline": stored}


def _restore_report_source(path: str | None) -> dict[str, Any]:
    if path is None:
        return {}
    report_path = Path(path)
    report_bytes = report_path.read_bytes()
    report = json.loads(report_bytes)
    if report.get("status") != "ok":
        raise ValueError("恢复报告 status 必须为 ok")
    return {
        "type": "postgresql_restore",
        "restore_report": path,
        "restore_report_sha256": hashlib.sha256(report_bytes).hexdigest(),
    }


def _legacy_source(
    acceptance_report: str,
    source_manifest: str,
    baseline: dict[str, Any],
) -> dict[str, Any]:
    acceptance = Path(acceptance_report)
    final_path = acceptance / "final-summary.json"
    postflight_path = acceptance / "postflight.json"
    source_path = Path(source_manifest)
    final = json.loads(final_path.read_text())
    postflight = json.loads(postflight_path.read_text())
    source = json.loads(source_path.read_text())
    source_qfq = source["families"]["qfq"]
    family_path = source_path.parent / source_qfq["manifest"]
    family_bytes = family_path.read_bytes()
    family = json.loads(family_bytes)
    expected_universe = baseline["universe"]
    valid = (
        final.get("verified") is True
        and final.get("allow_223") is True
        and postflight.get("status") == "ok"
        and postflight.get("pending_rows") == 0
        and source.get("status") == "ok"
        and source.get("delivery_complete") is True
        and source_qfq.get("archive_complete") is True
        and source_qfq.get("production_candidate") is True
        and source_qfq.get("manifest_sha256") == hashlib.sha256(family_bytes).hexdigest()
        and source_qfq.get("window", {}).get("start") == "20120101"
        and source_qfq.get("window", {}).get("end") == baseline["baseline_date"]
        and family.get("window", {}).get("end") == baseline["baseline_date"]
        and family.get("counts", {}).get("rows") == baseline["tables"]["qfq"]["rows"]
        and family.get("counts", {}).get("stocks") == expected_universe["count"]
        and family.get("universe", {}).get("codes") == expected_universe["codes"]
        and family.get("universe", {}).get("codes_sha256") == expected_universe["codes_sha256"]
    )
    if not valid:
        raise ValueError("历史 #217/#223 证据与恢复库不匹配")
    return {
        "type": "legacy_frozen",
        "acceptance_report": acceptance_report,
        "source_manifest": source_manifest,
        "final_summary_sha256": hashlib.sha256(final_path.read_bytes()).hexdigest(),
        "postflight_sha256": hashlib.sha256(postflight_path.read_bytes()).hexdigest(),
        "source_manifest_sha256": hashlib.sha256(source_path.read_bytes()).hexdigest(),
        "qfq_family_manifest": str(family_path),
        "qfq_family_manifest_sha256": source_qfq["manifest_sha256"],
    }


def generate_restore_baseline(
    *,
    output: str,
    restore_report: str | None = None,
    acceptance_report: str | None = None,
    source_manifest: str | None = None,
) -> dict[str, Any]:
    conn, err = connect()
    if err:
        return {"status": "error", "error": err, "error_kind": "database_unavailable"}
    try:
        baseline = _snapshot(conn)
        baseline["created_at"] = datetime.now(timezone.utc).isoformat()
        if (acceptance_report is None) != (source_manifest is None):
            raise ValueError("历史迁移必须同时提供 --acceptance-report 与 --source-manifest")
        if restore_report is not None and acceptance_report is not None:
            raise ValueError("恢复报告与历史冻结迁移不能同时提供")
        if acceptance_report is not None and source_manifest is not None:
            baseline["source"] = _legacy_source(
                acceptance_report, source_manifest, baseline)
        else:
            baseline["source"] = _restore_report_source(restore_report)
        production = not _is_test_database(database_name(conn))
        if production and not baseline["source"]:
            return {
                "status": "error",
                "error": "生产恢复基线必须绑定恢复报告或显式历史迁移证据",
                "error_kind": "restore_source_required",
            }
        failures = _alignment_failures(baseline)
        baseline["failures"] = failures
        if failures:
            baseline["status"] = "error"
        _write_json(Path(output), baseline)
        if failures:
            return {
                "status": "error",
                "error": "恢复库 qfq/raw/event 水位未对齐",
                "error_kind": "baseline_misaligned",
                "failures": failures,
                "output": output,
            }
        return {
            "status": "ok",
            "baseline_date": baseline["baseline_date"],
            "output": output,
            "frequency_scope": FREQUENCY_SCOPE,
            "frequency_not_supported": dict(FREQUENCY_NOT_SUPPORTED),
        }
    except Exception as exc:  # noqa: BLE001 - CLI 结构化错误
        return {"status": "error", "error": str(exc), "error_kind": "baseline_failed"}
    finally:
        conn.close()
