"""生产 qfq 切读只读验收（issue #219）。

绑定 #223 冻结交付、#218 生产导入/追赶和派生交付工件，重算当前库快照与
派生机检/抽样。这里只判断切读就绪，不写业务表、不请求上游、不切换旧状态机。
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import os
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from .db import connect
from .derived_replay import (
    sample_strong_delivery, strong_input_snapshots, verify_strong_delivery,
)
from .qfq_backfill import HASH_FIELDS, business_hash, database_name
from .repository import select_stock_list_snapshot

log = logging.getLogger(__name__)

_UTC = timezone.utc
_QFQ_COUNT_KEYS = (
    "rows", "stocks", "first_date", "last_date", "adjustflag_2_rows",
    "adjustflag_3_rows", "pending_rows", "usable_qfq_stocks",
    "mixed_quarantine_stocks",
)


class CutoverEvidenceError(ValueError):
    pass


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    raise TypeError(type(value).__name__)


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=_json_default) + "\n"
    ).encode("utf-8")
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CutoverEvidenceError(f"无法读取工件 {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise CutoverEvidenceError(f"工件不是 JSON 对象: {path}")
    return value


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_evidence(source_path: Path, production_path: Path, derived_path: Path) -> dict:
    source = _read_json(source_path)
    production = _read_json(production_path)
    derived = _read_json(derived_path)
    try:
        qfq_source = source["families"]["qfq"]
        window = qfq_source["window"]
        prerequisites = (
            source.get("issue") == 223
            and source.get("status") == "ok"
            and source.get("delivery_complete") is True
            and qfq_source.get("archive_complete") is True
            and qfq_source.get("production_candidate") is True
            and window["start"] == "20120101"
            and production.get("status") == "ok"
            and production.get("production_imported") is True
            and production.get("cutover") is False
            and production.get("raw", {}).get("pre_frozen_history_backfilled") is False
            and derived.get("delivery_complete") is True
            and derived.get("production_imported") is True
            and derived.get("verify", {}).get("all_passed") is True
            and derived.get("sample", {}).get("all_passed") is True
            and derived.get("cutover") is False
        )
    except (KeyError, TypeError) as exc:
        raise CutoverEvidenceError(f"前序工件缺少必要字段: {exc}") from exc
    if not prerequisites:
        raise CutoverEvidenceError("#223/#218 或派生前序工件未满足切读验收条件")
    if derived.get("input", {}).get("run_id") != source.get("run_id"):
        raise CutoverEvidenceError("派生工件未绑定当前 #223 冻结交付 run_id")
    family_path = source_path.parent / qfq_source["manifest"]
    family = _read_json(family_path)
    if family.get("window") != window:
        raise CutoverEvidenceError("qfq 家族工件窗口与根 manifest 不一致")
    stock_manifest = family_path.parent / "stock_manifest.csv"
    try:
        with stock_manifest.open(encoding="utf-8", newline="") as fh:
            frozen_hashes = {
                row["stock_code"]: row["business_sha256"]
                for row in csv.DictReader(fh)
            }
    except (OSError, KeyError) as exc:
        raise CutoverEvidenceError(f"无法读取冻结股票哈希 {stock_manifest}: {exc}") from exc
    return {
        "source": source,
        "source_qfq": qfq_source,
        "production": production,
        "derived": derived,
        "frozen_hashes": frozen_hashes,
        "artifacts": {
            "source_manifest": {
                "path": str(source_path), "file_sha256": _file_sha256(source_path),
                "run_id": source.get("run_id"),
            },
            "production_report": {
                "path": str(production_path), "file_sha256": _file_sha256(production_path),
            },
            "derived_manifest": {
                "path": str(derived_path), "file_sha256": _file_sha256(derived_path),
            },
        },
    }


def _qfq_snapshot(
    conn, freeze_end: str, frozen_hashes: dict[str, str],
) -> tuple[dict, list[dict], list[dict]]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*), COUNT(DISTINCT stock_code), MIN(trade_date), MAX(trade_date),"
            " COUNT(*) FILTER (WHERE adjustflag=2), COUNT(*) FILTER (WHERE adjustflag=3),"
            " COUNT(*) FILTER (WHERE adjustment_status IS NOT NULL),"
            " COUNT(*) FILTER (WHERE adjustflag=2 AND qfq_anchor_date IS NULL"
            " AND stock_code NOT IN (SELECT stock_code FROM stock_daily_qfq WHERE adjustflag=3)),"
            " MIN(qfq_anchor_date), MAX(qfq_anchor_date) FROM stock_daily_qfq"
        )
        row = cur.fetchone()
        cur.execute(
            "SELECT COUNT(*) FROM (SELECT stock_code FROM stock_daily_qfq"
            " GROUP BY stock_code HAVING COUNT(*) FILTER (WHERE adjustflag=3) = 0) usable"
        )
        usable = cur.fetchone()[0]
        cur.execute(
            "SELECT COUNT(DISTINCT stock_code) FROM stock_daily_qfq WHERE adjustflag=3"
        )
        mixed_count = cur.fetchone()[0]
        cur.execute(
            "SELECT value_origin, COUNT(*) FROM stock_daily_qfq"
            " GROUP BY value_origin ORDER BY value_origin"
        )
        origins = dict(cur.fetchall())
        cur.execute(
            "SELECT source, COUNT(*) FROM stock_daily_qfq GROUP BY source ORDER BY source"
        )
        sources = dict(cur.fetchall())
        cur.execute(
            "SELECT stock_code, trade_date, adjustment_status FROM stock_daily_qfq"
            " WHERE adjustment_status IS NOT NULL ORDER BY stock_code, trade_date"
        )
        pending = [
            {"stock_code": code, "event_date": day, "reason": reason}
            for code, day, reason in cur.fetchall()
        ]
        cur.execute(
            "SELECT trade_date, COUNT(*) FROM stock_daily_qfq"
            " GROUP BY trade_date ORDER BY trade_date DESC LIMIT 1"
        )
        latest = cur.fetchone()
        cur.execute(
            "SELECT stock_code, MIN(trade_date), MAX(trade_date), COUNT(*),"
            " COUNT(*) FILTER (WHERE adjustflag=2), COUNT(*) FILTER (WHERE adjustflag=3),"
            " MAX(qfq_anchor_date), COUNT(*) FILTER (WHERE adjustment_status IS NOT NULL)"
            " FROM stock_daily_qfq GROUP BY stock_code ORDER BY stock_code"
        )
        stock_coverage = []
        for values in cur.fetchall():
            item = dict(zip(
                ("stock_code", "first_date", "last_date", "rows", "adjustflag_2_rows",
                 "adjustflag_3_rows", "qfq_anchor_date", "pending_rows"), values,
            ))
            pending_count = item.pop("pending_rows")
            item["coverage"] = (
                "mixed_adjustflag" if item["adjustflag_3_rows"]
                else "pending" if pending_count else "usable"
            )
            if pending_count:
                item["pending_rows"] = pending_count
            stock_coverage.append(item)
        cur.execute(
            "SELECT stock_code, MIN(trade_date), MAX(trade_date), COUNT(*),"
            " COUNT(*) FILTER (WHERE adjustflag=2), COUNT(*) FILTER (WHERE adjustflag=3),"
            " COUNT(*) FILTER (WHERE adjustment_status IS NOT NULL)"
            " FROM stock_daily_qfq GROUP BY stock_code"
            " HAVING COUNT(*) FILTER (WHERE adjustflag=3) > 0 ORDER BY stock_code"
        )
        mixed = [dict(zip(
            ("stock_code", "first_date", "last_date", "rows", "adjustflag_2_rows",
             "adjustflag_3_rows", "pending_rows"), item,
        )) for item in cur.fetchall()]

    for item in mixed:
        code = item["stock_code"]
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT stock_code, {', '.join(HASH_FIELDS)} FROM stock_daily_qfq"
                " WHERE stock_code=%s AND trade_date <= %s ORDER BY trade_date",
                (code, freeze_end),
            )
            rows = [dict(zip(("stock_code",) + HASH_FIELDS, values)) for values in cur.fetchall()]
        actual_hash = business_hash(rows)
        expected_hash = frozen_hashes.get(code)
        item.update({
            "frozen_business_sha256": expected_hash,
            "current_frozen_window_sha256": actual_hash,
            "frozen_hash_preserved": expected_hash is not None and actual_hash == expected_hash,
            "isolation_valid": all(
                row["qfq_anchor_date"] is None and row["adjustment_status"] is None
                for row in rows
            ),
        })

    summary = {
        "rows": row[0], "stocks": row[1], "first_date": row[2], "last_date": row[3],
        "adjustflag_2_rows": row[4], "adjustflag_3_rows": row[5], "pending_rows": row[6],
        "usable_qfq_stocks": usable, "mixed_quarantine_stocks": mixed_count,
        "pure_qfq_rows_missing_anchor": row[7],
        "anchor_first_date": row[8], "anchor_last_date": row[9],
        "value_origins": origins, "sources": sources,
        "latest_cross_section": (
            {"trade_date": latest[0], "rows": latest[1]} if latest else None
        ),
        "pending": pending,
    }
    return summary, mixed, stock_coverage


def _raw_snapshot(conn, freeze_end: str) -> dict:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, COUNT(*) FROM stock_daily_raw"
            " GROUP BY trade_date ORDER BY trade_date"
        )
        by_date = dict(cur.fetchall())
        cur.execute("SELECT COUNT(*) FROM stock_daily_raw WHERE trade_date <= %s", (freeze_end,))
        pre_frozen = cur.fetchone()[0]
    return {
        "rows": sum(by_date.values()),
        "first_date": min(by_date) if by_date else None,
        "last_date": max(by_date) if by_date else None,
        "pre_frozen_rows": pre_frozen,
        "rows_by_date": by_date,
    }


def _matches_report(snapshot: dict, raw: dict, production: dict) -> list[str]:
    mismatches = []
    for key in _QFQ_COUNT_KEYS:
        if production.get("qfq", {}).get(key) != snapshot.get(key):
            mismatches.append(f"qfq.{key}")
    for key in ("rows", "first_date", "last_date"):
        if production.get("raw", {}).get(key) != raw.get(key):
            mismatches.append(f"raw.{key}")
    return mismatches


def run_qfq_cutover_acceptance(
    *, source_manifest: str, production_report: str, derived_manifest: str,
    report_dir: str,
) -> dict:
    """执行 #219 数据库侧只读验收并落 snapshot/summary，不宣称服务已切读。"""
    started = datetime.now(_UTC)
    out = Path(report_dir)
    try:
        evidence = _load_evidence(
            Path(source_manifest), Path(production_report), Path(derived_manifest)
        )
        conn, error = connect()
        if error:
            raise CutoverEvidenceError(error)
        try:
            conn.set_session(readonly=True)
            database = database_name(conn)
            if database != evidence["production"].get("database"):
                raise CutoverEvidenceError(
                    f"目标库 {database} 与 #218 报告 {evidence['production'].get('database')} 不符"
                )
            freeze_end = evidence["source_qfq"]["window"]["end"]
            qfq, mixed, stock_coverage = _qfq_snapshot(
                conn, freeze_end, evidence["frozen_hashes"]
            )
            raw = _raw_snapshot(conn, freeze_end)
            stock_list = select_stock_list_snapshot(conn)
            window = evidence["derived"]["window"]
            verify = verify_strong_delivery(conn, window["start"], window["end"])
            sample = sample_strong_delivery(
                conn, window["start"], window["end"],
                seed=evidence["derived"]["sample"]["seed"],
            )
            effective_inputs = strong_input_snapshots(
                conn, window["start"], window["end"]
            )
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - CLI 统一收敛为结构化结果并保留日志栈
        log.exception("qfq 切读验收失败")
        result = {
            "status": "error", "tool": "qfq-cutover-acceptance", "issue": 219,
            "error": str(exc), "error_kind": "cutover_acceptance_failed",
            "verified": False, "production_cutover": False,
        }
        _write_json(out / "summary.json", result)
        return result

    mismatches = _matches_report(qfq, raw, evidence["production"])
    derived_output = evidence["derived"]["output"]
    expected_inputs = evidence["derived"].get("effective_inputs", {})
    gates = {
        "qfq_nonempty": qfq["rows"] > 0 and qfq["usable_qfq_stocks"] > 0,
        "production_report_matches": not mismatches,
        "raw_starts_after_freeze": raw["pre_frozen_rows"] == 0 and (
            raw["rows"] == 0 or raw["first_date"] > freeze_end
        ),
        "mixed_windows_preserved": (
            len(mixed) == evidence["production"]["qfq"]["mixed_quarantine_stocks"]
            and all(item["frozen_hash_preserved"] and item["isolation_valid"] for item in mixed)
        ),
        "no_pure_qfq_anchor_leak": qfq["pure_qfq_rows_missing_anchor"] == 0,
        "derived_full_verify": (
            verify["all_passed"] is True
            and verify["rows"] == derived_output["rows"]
            and verify["content_sha256"] == derived_output["content_sha256"]
        ),
        "derived_independent_sample": sample["all_passed"] is True,
        "derived_effective_reference": expected_inputs.get("stock_list") == stock_list,
        "derived_effective_inputs": all(
            expected_inputs.get(name) == actual
            for name, actual in effective_inputs.items()
        ),
        "derived_reaches_production_end": window["end"] == qfq["last_date"],
    }
    snapshot = {
        "created_at": datetime.now(_UTC).isoformat(timespec="seconds"),
        "database": database,
        "default_window": evidence["source_qfq"]["window"],
        "source": {
            "interface": evidence["source_qfq"]["source"]["interface"],
            "run_id": evidence["source"].get("run_id"),
        },
        "frozen_artifact": evidence["artifacts"]["source_manifest"],
        "reference": {"stock_list": stock_list},
        "derived_effective_inputs": effective_inputs,
        "catchup_window": {
            "start": raw["first_date"], "end": raw["last_date"], "freeze_end": freeze_end,
        },
        "qfq": qfq,
        "stock_coverage": stock_coverage,
        "raw": raw,
        "mixed_quarantine": mixed,
        "pending": qfq["pending"],
    }
    verified = all(gates.values())
    result = {
        "status": "ok" if verified else "error",
        "tool": "qfq-cutover-acceptance", "issue": 219,
        "database": database, "read_only": True, "upstream_requests": 0,
        "started_at": started.isoformat(timespec="seconds"),
        "finished_at": datetime.now(_UTC).isoformat(timespec="seconds"),
        "artifacts": evidence["artifacts"], "snapshot": snapshot,
        "derived": {"verify": verify, "sample": sample},
        "gates": gates, "production_report_mismatches": mismatches,
        "verified": verified, "production_cutover": False,
        "note": "数据库侧切读就绪验收；真实 stdio MCP、skills 与服务恢复另行记录",
    }
    _write_json(out / "snapshot.json", snapshot)
    _write_json(out / "derived-verify.json", verify)
    _write_json(out / "derived-sample.json", sample)
    _write_json(out / "summary.json", result)
    return result
