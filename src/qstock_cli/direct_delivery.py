"""直接接口数据的结果冻结、导出与恢复（issue #223，ADR 0021）。"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import os
import shutil
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Sequence

import psycopg2  # type: ignore[import-untyped]
from psycopg2.extras import execute_values  # type: ignore[import-untyped]

from qstock_core.runtime.db import get_dsn
from qstock_core.domain.fields import BOARD_FIELDS, ZT_POOL_FIELDS
from qstock_core.utils.dates import normalize_date, trading_days_between
from qstock_core.runtime.runtime_policy import is_production_enabled
from .qfq_backfill import (
    HASH_FIELDS,
    business_hash,
    codes_sha256,
    database_name,
    db_identity,
    response_sha256,
)

_TOOL = "direct-export"
_FAMILIES = frozenset({"qfq", "sw", "zt_pool", "reference"})
# #367（spec #354 / ADR 0021 §10）：冻结直接交付族仍只含既有四族（qfq/sw/
# zt_pool/reference）；多频率（60 分钟线 / 周线）**不纳入**（not_included），
# 不为新频率扩展 direct-export/direct-restore 冻结交付链。理由与替代路径见
# 数据字典「多频率工件归属」矩阵：新频率本期以固定 CLI 回填/构建 + 全库
# pg_dump（restore-backup）备份恢复为交付形态。
NOT_INCLUDED_FREQUENCIES: dict[str, str] = {
    "60": (
        "60 分钟线不纳入冻结直接交付族：stock_minute60_raw 为内部不复权事实、"
        "stock_minute60_qfq 为本地自算读模型，无历史冻结交付链（ADR 0021 §10）；"
        "本任务不扩冻结族，生产初始化走 qfq-backfill --frequency 60 + "
        "restore-backup 全库备份"
    ),
    "w": (
        "周线不纳入冻结直接交付族：stock_weekly_qfq 为日线本地派生/混合隔离票"
        "上游整票替换读模型，无独立冻结交付链（ADR 0021 §10）；本期不扩冻结族，"
        "按 qfq-refresh --frequency w --all-market 构建 + restore-backup 备份"
    ),
}


def frequency_delivery_scope() -> dict:
    """冻结交付的频率归属声明（#367）：既有四族不变；60/w 显式 not_included。"""
    return {"families": sorted(_FAMILIES), "not_included": dict(NOT_INCLUDED_FREQUENCIES)}
_UTC = timezone.utc
_QFQ_COLUMNS = ("stock_code",) + HASH_FIELDS + ("created_at", "updated_at")
_QFQ_COMMIT_COLUMNS = (
    "run_id", "stock_code", "target_hash", "pre_hash", "window_start",
    "window_end", "rows", "first_date", "last_date", "anchor_date", "committed_at",
)
_STOCK_LIST_COLUMNS = ("stock_code", "stock_name", "source")
_MARKET_BOARD_COLUMNS = ("trade_date",) + BOARD_FIELDS + ("source",)
_ZT_POOL_COLUMNS = ("trade_date",) + ZT_POOL_FIELDS
_LEDGER_COLUMNS = (
    "trade_date", "section", "status", "source", "rows", "error_kind", "detail",
    "started_at", "finished_at",
)
_SW_CLASS_COLUMNS = ("source_system", "stock_code", "board_code", "effective_date")
_SW_META_COLUMNS = ("industry_code", "name", "level")
_GENERIC_TABLES = {
    "sw": {
        "market_boards": _MARKET_BOARD_COLUMNS,
        "collection_log": _LEDGER_COLUMNS,
    },
    "zt_pool": {
        "zt_pool": _ZT_POOL_COLUMNS,
        "collection_log": _LEDGER_COLUMNS,
    },
    "reference": {
        "sw_industry_class": _SW_CLASS_COLUMNS,
        "sw_industry_meta": _SW_META_COLUMNS,
    },
}


class DeliveryError(ValueError):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def _now(value: datetime | None) -> datetime:
    return (value or datetime.now(_UTC)).astimezone(_UTC)


def _run_id(now: datetime) -> str:
    return f"direct-{now.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    raise TypeError(f"不支持的 JSON 值: {type(value).__name__}")


def _json_bytes(payload: Any) -> bytes:
    return (json.dumps(
        payload, ensure_ascii=False, sort_keys=True, default=_json_default,
    ) + "\n").encode("utf-8")


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _write_json(path: Path, payload: Any) -> None:
    _atomic_write(path, _json_bytes(payload))


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DeliveryError("invalid_evidence", f"无法读取工件 {path}: {exc}") from exc


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_jsonl_gz(path: Path, table: str, columns: Sequence[str], rows: Iterable[Sequence]) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    content = hashlib.sha256()
    count = 0
    with tmp.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as zipped:
            header = _json_bytes({
                "schema_version": 1, "table": table, "columns": list(columns),
            })
            content.update(header)
            zipped.write(header)
            for row in rows:
                line = _json_bytes(list(row))
                content.update(line)
                zipped.write(line)
                count += 1
        raw.flush()
        os.fsync(raw.fileno())
    os.replace(tmp, path)
    return {
        "path": str(path),
        "rows": count,
        "content_sha256": content.hexdigest(),
        "file_sha256": _file_sha256(path),
    }


def _copy_evidence(source: Path, target: Path) -> dict:
    if not source.is_file():
        raise DeliveryError("missing_evidence", f"缺少证据文件 {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    shutil.copyfile(source, tmp)
    os.replace(tmp, target)
    return {
        "path": str(target),
        "file_sha256": _file_sha256(target),
        "bytes": target.stat().st_size,
    }


def _load_lineage(paths: Sequence[str]) -> tuple[dict[str, dict], dict]:
    runs: dict[str, dict] = {}
    universe_manifest = None
    for value in paths:
        report = Path(value)
        manifest = _read_json(report / "manifest.json")
        run_id = manifest.get("run_id")
        # 仅兼容 #226 qfq-mixed-import 历史来源证据，不提供导入服务。
        if not run_id or manifest.get("command") not in ("qfq-backfill", "qfq-refresh", "qfq-mixed-import"):
            raise DeliveryError("invalid_evidence", f"不是 qfq 来源运行 manifest: {report}")
        if run_id in runs:
            raise DeliveryError("duplicate_lineage", f"重复来源 run_id: {run_id}")
        if manifest.get("limited"):
            raise DeliveryError("limited_archive", f"来源运行为 limited: {run_id}")
        codes = list(manifest.get("codes") or [])
        if manifest.get("codes_sha256") and manifest["codes_sha256"] != codes_sha256(codes):
            raise DeliveryError("invalid_evidence", f"Universe 哈希不符: {run_id}")
        runs[run_id] = {"report": report, "manifest": manifest}
        if manifest.get("command") == "qfq-backfill" and manifest.get("universe_mode") == "all":
            if universe_manifest is not None:
                raise DeliveryError("ambiguous_universe", "存在多个全市场 Universe manifest")
            universe_manifest = manifest
    if universe_manifest is None:
        candidates = [
            item["manifest"] for item in runs.values()
            if item["manifest"].get("command") == "qfq-backfill"
        ]
        if len(candidates) == 1:
            universe_manifest = candidates[0]
    if universe_manifest is None:
        raise DeliveryError("missing_universe", "缺少唯一 qfq Universe manifest")
    assert universe_manifest is not None
    return runs, universe_manifest


def _verify_acceptance(report: str | None) -> dict:
    if not report:
        raise DeliveryError("acceptance_required", "qfq 历史冻结链导出必须提供 --acceptance-report")
    path = Path(report)
    final = _read_json(path / "final-summary.json")
    postflight = _read_json(path / "postflight.json")
    if not (
        final.get("status") == "ok"
        and final.get("verified") is True
        and final.get("allow_223") is True
        and final.get("code_complete") is True
        and final.get("data_processing_complete") is True
        and final.get("hard_acceptance_verified") is True
    ):
        raise DeliveryError("acceptance_blocked", "历史 #217 未明确 verified=true、allow_223=true")
    if postflight.get("status") != "ok" or int(postflight.get("pending_rows") or 0) != 0:
        raise DeliveryError("acceptance_blocked", "历史 #217 postflight 未通过或仍有 pending")
    return {"report": path, "final": final, "postflight": postflight}


def _export_qfq(
    conn,
    family_dir: Path,
    lineage_reports: Sequence[str],
    acceptance_report: str | None,
    now: datetime,
) -> dict:
    runs, universe = _load_lineage(lineage_reports)
    acceptance = _verify_acceptance(acceptance_report)
    codes = sorted(universe.get("codes") or [])
    if not codes:
        raise DeliveryError("missing_universe", "qfq Universe 为空")
    start = str(universe.get("start") or "")
    end = str(acceptance["postflight"].get("qfq_max_date") or universe.get("end") or "")
    if len(start) != 8 or len(end) != 8 or start > end:
        raise DeliveryError("invalid_window", f"qfq 窗口无效: {start}~{end}")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT stock_code FROM stock_daily_qfq"
            " WHERE trade_date BETWEEN %s AND %s ORDER BY stock_code",
            (start, end),
        )
        actual_codes = [row[0] for row in cur.fetchall()]
        cur.execute(
            "SELECT count(*) FROM stock_daily_qfq"
            " WHERE adjustment_status IS NOT NULL AND trade_date BETWEEN %s AND %s",
            (start, end),
        )
        pending_rows = cur.fetchone()[0]
        cur.execute(
            "SELECT max(trade_date) FROM stock_daily_qfq WHERE stock_code=ANY(%s)",
            (codes,),
        )
        source_max_date = cur.fetchone()[0]
        cur.execute(
            f"SELECT {', '.join(_QFQ_COMMIT_COLUMNS)} FROM qfq_backfill_commit"
            " WHERE stock_code = ANY(%s) ORDER BY stock_code, committed_at, run_id",
            (codes,),
        )
        commit_rows = [dict(zip(_QFQ_COMMIT_COLUMNS, row)) for row in cur.fetchall()]
        cur.execute(
            f"SELECT {', '.join(_STOCK_LIST_COLUMNS)} FROM stock_list ORDER BY stock_code"
        )
        stock_list_rows = cur.fetchall()
    if actual_codes != codes:
        missing = sorted(set(codes) - set(actual_codes))
        extra = sorted(set(actual_codes) - set(codes))
        raise DeliveryError(
            "universe_mismatch",
            f"qfq Universe 不一致，missing={missing[:10]} extra={extra[:10]}",
        )
    if (source_max_date or "") > end:
        raise DeliveryError(
            "stale_acceptance",
            f"源库已有 {source_max_date}，晚于硬验收截止日 {end}",
        )
    expected_stock_list = sorted(set(codes) | set(universe.get("excluded") or []))
    actual_stock_list = sorted(row[0] for row in stock_list_rows)
    if actual_stock_list != expected_stock_list:
        raise DeliveryError("universe_mismatch", "stock_list 快照与冻结 Universe/排除清单不一致")
    if pending_rows:
        raise DeliveryError("pending_blocked", f"冻结窗口仍有 {pending_rows} 行 pending")
    committed_codes = {row["stock_code"] for row in commit_rows}
    if committed_codes != set(codes):
        missing = sorted(set(codes) - committed_codes)
        raise DeliveryError("missing_commit_evidence", f"缺少提交证据: {missing[:20]}")
    missing_runs = sorted({row["run_id"] for row in commit_rows} - set(runs))
    if missing_runs:
        raise DeliveryError("missing_lineage", f"缺少来源运行: {missing_runs}")

    evidence_index = []
    mixed_evidence_codes = set()
    for commit in commit_rows:
        run_id = commit["run_id"]
        code = commit["stock_code"]
        report = runs[run_id]["report"]
        stock_dir = report / "stocks" / code
        response_path = stock_dir / "response.json.gz"
        if not response_path.is_file():
            response_path = stock_dir / "response.json"
        validation = _read_json(stock_dir / "validation.json")
        committed = _read_json(stock_dir / "commit.json")
        if not validation.get("ok") or committed.get("state") != "committed":
            raise DeliveryError("invalid_evidence", f"来源校验/提交未通过: {run_id}/{code}")
        if validation.get("mixed_adjustflag"):
            mixed_evidence_codes.add(code)
        if committed.get("target_hash") != commit["target_hash"] or validation.get("target_hash") != commit["target_hash"]:
            raise DeliveryError("evidence_hash_mismatch", f"提交哈希链不一致: {run_id}/{code}")
        try:
            raw = response_path.read_bytes()
            payload = json.loads(
                gzip.decompress(raw).decode("utf-8")
                if response_path.suffix == ".gz" else raw.decode("utf-8")
            )
        except (OSError, json.JSONDecodeError) as exc:
            raise DeliveryError("invalid_evidence", f"响应无法读取: {run_id}/{code}: {exc}") from exc
        actual_response_hash = response_sha256(
            payload.get("fields") or [], payload.get("raw_rows") or [],
            int(payload.get("pages") or 0),
        )
        if actual_response_hash != validation.get("response_sha256"):
            raise DeliveryError("response_hash_mismatch", f"原始响应哈希不符: {run_id}/{code}")
        entry = {
            "run_id": run_id,
            "stock_code": code,
            "response_sha256": actual_response_hash,
            "commit_target_hash": commit["target_hash"],
            "mixed_adjustflag": bool(validation.get("mixed_adjustflag")),
            "window_start": commit["window_start"],
            "window_end": commit["window_end"],
            "files": {},
        }
        for name, source in (
            ("response", response_path),
            ("validation", stock_dir / "validation.json"),
            ("commit", stock_dir / "commit.json"),
        ):
            target = family_dir / "evidence" / run_id / code / source.name
            entry["files"][name] = _copy_evidence(source, target)
        evidence_index.append(entry)

    stock_records = []
    quarantine = []
    pending_snapshot = []
    flag_totals = {2: 0, 3: 0}
    for code in codes:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {', '.join(_QFQ_COLUMNS)} FROM stock_daily_qfq"
                " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s"
                " ORDER BY trade_date",
                (code, start, end),
            )
            rows = [dict(zip(_QFQ_COLUMNS, row)) for row in cur.fetchall()]
        if not rows:
            raise DeliveryError("universe_mismatch", f"{code} 在冻结窗口无数据")
        flags = {flag: sum(1 for row in rows if row["adjustflag"] == flag) for flag in (2, 3)}
        unknown_flags = sorted({row["adjustflag"] for row in rows} - {2, 3})
        if unknown_flags:
            raise DeliveryError("invalid_adjustflag", f"{code} 含非法 adjustflag: {unknown_flags}")
        mixed = flags[3] > 0
        if mixed and code not in mixed_evidence_codes:
            raise DeliveryError("missing_mixed_evidence", f"{code} 缺少混合响应校验/提交证据")
        if mixed:
            if any(row["qfq_anchor_date"] is not None or row["adjustment_status"] is not None for row in rows):
                raise DeliveryError("quarantine_violation", f"{code} 混合窗口锚或 pending 非空")
            quarantine.append({
                "stock_code": code, "rows": len(rows),
                "adjustflag_2_rows": flags[2], "adjustflag_3_rows": flags[3],
                "first_date": rows[0]["trade_date"], "last_date": rows[-1]["trade_date"],
            })
        pending = [
            {"stock_code": code, "trade_date": row["trade_date"], "reason": row["adjustment_status"]}
            for row in rows if row["adjustment_status"] is not None
        ]
        pending_snapshot.extend(pending)
        digest = business_hash(rows)
        relative = Path("data/stocks") / f"{code}.jsonl.gz"
        artifact = _write_jsonl_gz(
            family_dir / relative,
            "stock_daily_qfq",
            _QFQ_COLUMNS,
            ([row[column] for column in _QFQ_COLUMNS] for row in rows),
        )
        flag_totals[2] += flags[2]
        flag_totals[3] += flags[3]
        stock_records.append({
            "stock_code": code,
            "rows": len(rows),
            "first_date": rows[0]["trade_date"],
            "last_date": rows[-1]["trade_date"],
            "adjustflag_distribution": f"2:{flags[2]};3:{flags[3]}",
            "business_sha256": digest,
            "qfq_anchor_date": rows[-1]["qfq_anchor_date"],
            "mixed_quarantine": mixed,
            "data_file": str(relative),
            "data_file_sha256": artifact["file_sha256"],
            "content_sha256": artifact["content_sha256"],
        })
        for key in ("path",):
            artifact.pop(key, None)
        stock_records[-1]["data_artifact"] = artifact

    csv_path = family_dir / "stock_manifest.csv"
    fieldnames = [
        "stock_code", "rows", "first_date", "last_date", "adjustflag_distribution",
        "business_sha256", "qfq_anchor_date", "mixed_quarantine", "data_file",
        "data_file_sha256", "content_sha256",
    ]
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows([{key: row[key] for key in fieldnames} for row in stock_records])
    _write_json(family_dir / "mixed_quarantine.json", {
        "stocks": len(quarantine), "rows": quarantine,
    })
    _write_json(family_dir / "pending_snapshot.json", {
        "rows": len(pending_snapshot), "items": pending_snapshot,
    })
    commit_artifact = _write_jsonl_gz(
        family_dir / "data/qfq_backfill_commit.jsonl.gz", "qfq_backfill_commit",
        _QFQ_COMMIT_COLUMNS,
        ([row[column] for column in _QFQ_COMMIT_COLUMNS] for row in commit_rows),
    )
    stock_list_artifact = _write_jsonl_gz(
        family_dir / "data/stock_list.jsonl.gz", "stock_list", _STOCK_LIST_COLUMNS,
        stock_list_rows,
    )
    with (family_dir / "evidence_index.jsonl").open("w", encoding="utf-8") as fh:
        for entry in evidence_index:
            fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
    for run in runs.values():
        _copy_evidence(
            run["report"] / "manifest.json",
            family_dir / "lineage" / run["manifest"]["run_id"] / "manifest.json",
        )
    for name in ("final-summary.json", "postflight.json"):
        _copy_evidence(acceptance["report"] / name, family_dir / "acceptance" / name)

    production_candidate = universe.get("universe_mode") == "all" and not universe.get("limited")
    return {
        "schema_version": 1,
        "family": "qfq",
        "created_at": now.isoformat(timespec="seconds"),
        "source": {
            "db_identity": db_identity(conn),
            "interface": "baostock query_history_k_data_plus(adjustflag=2)",
        },
        "window": {"start": start, "end": end},
        "universe": {
            "codes": codes,
            "codes_sha256": codes_sha256(codes),
            "count": len(codes),
            "excluded": list(universe.get("excluded") or []),
            "stock_list_rows": len(stock_list_rows),
            "mode": universe.get("universe_mode"),
        },
        "fields": list(_QFQ_COLUMNS),
        "hash_algorithm": "sha256-canonical-v1",
        "implementation_version": 1,
        "counts": {
            "stocks": len(codes),
            "rows": flag_totals[2] + flag_totals[3],
            "usable_qfq_stocks": len(codes) - len(quarantine),
            "mixed_quarantine_stocks": len(quarantine),
            "adjustflag_2_rows": flag_totals[2],
            "adjustflag_3_rows": flag_totals[3],
            "pending_rows": len(pending_snapshot),
        },
        "archive_complete": True,
        "production_candidate": production_candidate,
        "limited": not production_candidate,
        "failures": [],
        "raw_boundary": "不补冻结截止日前历史；后续仅按 #218 有界追赶和持续追加",
        "stock_manifest": "stock_manifest.csv",
        "stock_manifest_sha256": _file_sha256(csv_path),
        "supporting_files": {
            "mixed_quarantine": {
                "path": "mixed_quarantine.json",
                "file_sha256": _file_sha256(family_dir / "mixed_quarantine.json"),
            },
            "pending_snapshot": {
                "path": "pending_snapshot.json",
                "file_sha256": _file_sha256(family_dir / "pending_snapshot.json"),
            },
        },
        "evidence_index": "evidence_index.jsonl",
        "evidence_index_sha256": _file_sha256(family_dir / "evidence_index.jsonl"),
        "artifacts": {
            "qfq_backfill_commit": {
                "relative_path": "data/qfq_backfill_commit.jsonl.gz",
                "columns": list(_QFQ_COMMIT_COLUMNS),
                **{key: value for key, value in commit_artifact.items() if key != "path"},
            },
            "stock_list": {
                "relative_path": "data/stock_list.jsonl.gz",
                "columns": list(_STOCK_LIST_COLUMNS),
                **{key: value for key, value in stock_list_artifact.items() if key != "path"},
            },
        },
        "lineage_run_ids": sorted({row["run_id"] for row in commit_rows}),
    }


def _other_window(start: str | None, end: str | None) -> tuple[str, str]:
    if not start or not end:
        raise DeliveryError("invalid_args", "申万、zt_pool、reference 导出必须显式提供 --start/--end")
    start_n, end_n = normalize_date(start), normalize_date(end)
    if start_n > end_n:
        raise DeliveryError("invalid_window", "冻结起点晚于截止日")
    return start_n, end_n


def _export_table(
    conn,
    family_dir: Path,
    table: str,
    columns: Sequence[str],
    where: str = "",
    params: Sequence = (),
    order_by: str = "",
) -> dict:
    query = f"SELECT {', '.join(columns)} FROM {table}"
    if where:
        query += f" WHERE {where}"
    if order_by:
        query += f" ORDER BY {order_by}"
    with conn.cursor() as cur:
        cur.execute(query, tuple(params))
        rows = cur.fetchall()
    relative = f"data/{table}.jsonl.gz"
    artifact = _write_jsonl_gz(family_dir / relative, table, columns, rows)
    return {
        "relative_path": relative,
        "columns": list(columns),
        "order_by": order_by,
        **{key: value for key, value in artifact.items() if key != "path"},
    }


def _ledger_export(conn, family_dir: Path, section: str, start: str, end: str) -> dict:
    return _export_table(
        conn, family_dir, "collection_log", _LEDGER_COLUMNS,
        "section=%s AND trade_date BETWEEN %s AND %s", (section, start, end),
        "trade_date, started_at, finished_at, section, status, source",
    )


def _export_sw(conn, family_dir: Path, start: str, end: str, now: datetime, allow_partial: bool) -> dict:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, source, count(*) FROM market_boards"
            " WHERE board_type IN ('industry_l1','industry_l2')"
            " AND trade_date BETWEEN %s AND %s GROUP BY trade_date, source ORDER BY trade_date",
            (start, end),
        )
        distribution = cur.fetchall()
        cur.execute(
            "SELECT status, source, detail FROM collection_log"
            " WHERE section='boards' AND trade_date=%s AND status IN ('ok','empty')"
            " ORDER BY finished_at",
            (end,),
        )
        current_ledgers = cur.fetchall()
    current_rows = sum(count for day, source, count in distribution if day == end and source is None)
    trend_rows = sum(count for day, source, count in distribution if day < end and source == "swsresearch")
    invalid = [
        {"trade_date": day, "source": source, "rows": count}
        for day, source, count in distribution
        if (day < end and source != "swsresearch") or (day == end and source is not None)
    ]
    covered_days = {day for day, source, count in distribution if count > 0}
    expected_days = trading_days_between(start, end)
    missing_days = [day for day in expected_days if day not in covered_days]
    current_proven = any(source == "swsresearch" for status, source, detail in current_ledgers)
    problems = []
    if invalid:
        problems.append(f"存在非 trend/current 来源行: {invalid[:3]}")
    if not trend_rows:
        problems.append("缺少申万 trend 历史行")
    if not current_rows or not current_proven:
        problems.append("截止日缺少申万 current 行或官网采集台账")
    if problems and not allow_partial:
        raise DeliveryError("coverage_incomplete", "; ".join(problems))
    artifacts = {
        "market_boards": _export_table(
            conn, family_dir, "market_boards", _MARKET_BOARD_COLUMNS,
            "board_type IN ('industry_l1','industry_l2') AND trade_date BETWEEN %s AND %s",
            (start, end), "trade_date, board_type, board_name",
        ),
        "collection_log": _ledger_export(conn, family_dir, "boards", start, end),
    }
    return {
        "schema_version": 1, "family": "sw", "created_at": now.isoformat(timespec="seconds"),
        "source": {"db_identity": db_identity(conn), "interface": "申万官网 current/trend"},
        "sources": {"history": "swsresearch trend", "current": "swsresearch current"},
        "window": {"start": start, "end": end},
        "first_date": min(covered_days) if covered_days else None,
        "last_date": max(covered_days) if covered_days else None,
        "counts": {"rows": trend_rows + current_rows, "trend_rows": trend_rows, "current_rows": current_rows},
        "coverage": {
            "expected_days": expected_days, "covered_days": sorted(covered_days),
            "missing_days": missing_days, "current_date": end if current_rows and current_proven else None,
            "source_distribution": [
                {"trade_date": day, "source": source, "rows": count}
                for day, source, count in distribution
            ],
        },
        "archive_complete": not problems,
        "production_candidate": not problems,
        "calendar_complete": not missing_days,
        "coverage_note": "官网缺日仅披露，不自算、不插值；日历缺口不等于采集失败",
        "limited": bool(problems), "failures": problems,
        "artifacts": artifacts,
    }


def _export_zt_pool(conn, family_dir: Path, start: str, end: str, now: datetime, allow_partial: bool) -> dict:
    expected_days = trading_days_between(start, end)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, status, source, rows, detail FROM collection_log"
            " WHERE section='zt_pool' AND trade_date BETWEEN %s AND %s"
            " ORDER BY trade_date, finished_at",
            (start, end),
        )
        ledgers = cur.fetchall()
        cur.execute(
            "SELECT trade_date, count(*) FROM zt_pool WHERE trade_date BETWEEN %s AND %s"
            " GROUP BY trade_date ORDER BY trade_date",
            (start, end),
        )
        row_counts = dict(cur.fetchall())
    valid_by_day: dict[str, list] = {day: [] for day in expected_days}
    for day, status, source, rows, detail in ledgers:
        detail_text = (detail or "").strip()
        valid_detail = not detail_text or ("ths:" in detail_text and "skip" not in detail_text)
        if day in valid_by_day and status in ("ok", "empty") and source == "ths" and valid_detail:
            valid_by_day[day].append({
                "status": status, "source": source, "rows": rows, "detail": detail,
            })
    missing_days = [day for day in expected_days if not valid_by_day[day]]
    problems = [f"缺少 THS 完整采集台账: {missing_days[:10]}"] if missing_days else []
    if problems and not allow_partial:
        raise DeliveryError("coverage_incomplete", problems[0])
    artifacts = {
        "zt_pool": _export_table(
            conn, family_dir, "zt_pool", _ZT_POOL_COLUMNS,
            "trade_date BETWEEN %s AND %s", (start, end),
            "trade_date, pool_type, stock_code",
        ),
        "collection_log": _ledger_export(conn, family_dir, "zt_pool", start, end),
    }
    complete = not problems
    candidate = complete and len(expected_days) >= 10
    return {
        "schema_version": 1, "family": "zt_pool", "created_at": now.isoformat(timespec="seconds"),
        "source": {"db_identity": db_identity(conn), "interface": "THS 涨停揭秘 zt/dt/zb 三池"},
        "window": {"start": start, "end": end},
        "first_date": min(row_counts) if row_counts else None,
        "last_date": max(row_counts) if row_counts else None,
        "ledger_first_date": min((day for day in expected_days if valid_by_day[day]), default=None),
        "ledger_last_date": max((day for day in expected_days if valid_by_day[day]), default=None),
        "counts": {"rows": sum(row_counts.values()), "ledger_rows": len(ledgers)},
        "coverage": {
            "trading_days": len(expected_days), "covered_days": len(expected_days) - len(missing_days),
            "expected_days": expected_days, "missing_days": missing_days,
            "daily": [
                {
                    "trade_date": day, "rows": row_counts.get(day, 0),
                    "ledger": valid_by_day[day],
                    "complete": bool(valid_by_day[day]),
                }
                for day in expected_days
            ],
        },
        "strong_candidate_window": {"start": start, "end": end, "zt_pool_input_days": len(expected_days)} if candidate else None,
        "archive_complete": complete, "production_candidate": candidate,
        "limited": not candidate, "failures": problems,
        "note": "只声明实际可证明的连续窗口，不宣称 2012 以来完整",
        "artifacts": artifacts,
    }


def _export_reference(conn, family_dir: Path, start: str, end: str, now: datetime) -> dict:
    days = trading_days_between(start, end)
    artifacts = {
        "sw_industry_class": _export_table(
            conn, family_dir, "sw_industry_class", _SW_CLASS_COLUMNS,
            "source_system='sw'", (), "source_system, stock_code, board_code, effective_date",
        ),
        "sw_industry_meta": _export_table(
            conn, family_dir, "sw_industry_meta", _SW_META_COLUMNS,
            "", (), "industry_code",
        ),
    }
    if not artifacts["sw_industry_class"]["rows"] or not artifacts["sw_industry_meta"]["rows"]:
        raise DeliveryError("coverage_incomplete", "申万成分或行业名称参考快照为空")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT min(effective_date), max(effective_date), max(updated_at)"
            " FROM sw_industry_class WHERE source_system='sw'"
        )
        first_effective, last_effective, class_watermark = cur.fetchone()
    calendar = {
        "source": "qstock_core.utils.dates", "algorithm_version": "exchange-closures-v1",
        "start": start, "end": end, "days": days, "sha256": codes_sha256(days),
    }
    _write_json(family_dir / "trading_calendar.json", calendar)
    return {
        "schema_version": 1, "family": "reference", "created_at": now.isoformat(timespec="seconds"),
        "source": {"db_identity": db_identity(conn), "interface": "申万分类 xls/内置行业名称种子/交易日历"},
        "window": {"start": start, "end": end},
        "counts": {
            "sw_industry_class": artifacts["sw_industry_class"]["rows"],
            "sw_industry_meta": artifacts["sw_industry_meta"]["rows"],
            "trading_days": len(days),
        },
        "date_ranges": {
            "sw_industry_class": {
                "first_effective_date": _plain(first_effective),
                "last_effective_date": _plain(last_effective),
                "updated_at_watermark": _plain(class_watermark),
            },
            "sw_industry_meta": {"first_date": None, "last_date": None},
        },
        "versions": {
            "sw_industry_class_content_sha256": artifacts["sw_industry_class"]["content_sha256"],
            "sw_industry_meta_content_sha256": artifacts["sw_industry_meta"]["content_sha256"],
            "trading_calendar": "exchange-closures-v1",
        },
        "calendar": {"path": "trading_calendar.json", "file_sha256": _file_sha256(family_dir / "trading_calendar.json"), **calendar},
        "archive_complete": True, "production_candidate": True, "limited": False,
        "failures": [], "artifacts": artifacts,
    }


def _export_other(
    conn,
    family: str,
    family_dir: Path,
    start: str | None,
    end: str | None,
    now: datetime,
    allow_partial: bool,
) -> dict:
    start_n, end_n = _other_window(start, end)
    if family == "sw":
        return _export_sw(conn, family_dir, start_n, end_n, now, allow_partial)
    if family == "zt_pool":
        return _export_zt_pool(conn, family_dir, start_n, end_n, now, allow_partial)
    if family == "reference":
        return _export_reference(conn, family_dir, start_n, end_n, now)
    raise DeliveryError("invalid_args", f"未知数据族: {family}")


def _write_root(report_dir: Path, family: str, manifest: dict, now: datetime) -> dict:
    root_path = report_dir / "manifest.json"
    if root_path.exists():
        root = _read_json(root_path)
        if root.get("schema_version") != 1 or root.get("issue") != 223:
            raise DeliveryError("invalid_manifest", "交付根 manifest 不兼容")
    else:
        root = {
            "schema_version": 1,
            "issue": 223,
            "command": _TOOL,
            "run_id": _run_id(now),
            "created_at": now.isoformat(timespec="seconds"),
            "implementation_version": 1,
            "families": {},
        }
    families = dict(root.get("families") or {})
    families[family] = {
        "manifest": f"families/{family}/manifest.json",
        "manifest_sha256": _file_sha256(report_dir / f"families/{family}/manifest.json"),
        "archive_complete": manifest.get("archive_complete") is True,
        "production_candidate": manifest.get("production_candidate") is True,
        "calendar_complete": manifest.get("calendar_complete"),
        "window": manifest.get("window"),
        "counts": manifest.get("counts"),
        "source": manifest.get("source"),
    }
    root["families"] = families
    root["updated_at"] = now.isoformat(timespec="seconds")
    root["delivery_complete"] = (
        set(families) == _FAMILIES
        and all(item["archive_complete"] and item["production_candidate"] for item in families.values())
    )
    root["status"] = "ok" if root["delivery_complete"] else "partial"
    root["stage"] = "frozen" if root["delivery_complete"] else "exporting"
    root["production_imported"] = False
    root["consumer_migrated"] = False
    root["cutover"] = False
    _write_json(root_path, root)
    return root


def run_direct_export(
    *,
    family: str,
    report_dir: str,
    lineage_reports: Sequence[str] = (),
    acceptance_report: str | None = None,
    start: str | None = None,
    end: str | None = None,
    allow_partial: bool = False,
    source_dsn: str | None = None,
    now: datetime | None = None,
) -> dict:
    """冻结一个直接数据族；不同数据族可来自不同只读来源库。"""
    current = _now(now)
    if family not in _FAMILIES:
        return {"status": "error", "job": _TOOL, "error_kind": "invalid_args", "error": f"未知数据族: {family}"}
    if allow_partial and family not in ("sw", "zt_pool"):
        return {"status": "error", "job": _TOOL, "error_kind": "invalid_args", "error": "--allow-partial 仅适用于 sw/zt_pool"}
    output = Path(report_dir)
    family_dir = output / "families" / family
    if family_dir.exists():
        return {"status": "error", "job": _TOOL, "error_kind": "report_exists", "error": f"数据族已导出: {family_dir}"}
    conn = None
    try:
        conn = psycopg2.connect(source_dsn or get_dsn())
        conn.set_session(isolation_level="REPEATABLE READ", readonly=True, autocommit=False)
        if family == "qfq":
            manifest = _export_qfq(conn, family_dir, lineage_reports, acceptance_report, current)
        else:
            manifest = _export_other(
                conn, family, family_dir, start, end, current, allow_partial,
            )
        _write_json(family_dir / "manifest.json", manifest)
        root = _write_root(output, family, manifest, current)
        return {
            "status": "ok",
            "job": _TOOL,
            "stage": "exported",
            "family": family,
            "run_id": root["run_id"],
            "report_dir": str(output),
            "delivery_complete": root["delivery_complete"],
            "manifest": manifest,
        }
    except DeliveryError as exc:
        if family_dir.exists():
            shutil.rmtree(family_dir)
        return {"status": "error", "job": _TOOL, "family": family, "error_kind": exc.kind, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        if family_dir.exists():
            shutil.rmtree(family_dir)
        return {"status": "error", "job": _TOOL, "family": family, "error_kind": "export_failed", "error": f"{type(exc).__name__}: {exc}"}
    finally:
        if conn is not None:
            conn.close()


# --------------------------------------------------------------------- 恢复

def _read_jsonl_gz(path: Path, table: str, columns: Sequence[str]) -> dict:
    if not path.is_file():
        raise DeliveryError("missing_artifact", f"缺少数据工件 {path}")
    content = hashlib.sha256()
    rows = []
    try:
        with path.open("rb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="rb") as zipped:
                first = zipped.readline()
                content.update(first)
                header = json.loads(first)
                if (
                    header.get("schema_version") != 1
                    or header.get("table") != table
                    or header.get("columns") != list(columns)
                ):
                    raise DeliveryError("artifact_schema_mismatch", f"数据工件表或列不符: {path}")
                for line in zipped:
                    content.update(line)
                    row = json.loads(line)
                    if not isinstance(row, list) or len(row) != len(columns):
                        raise DeliveryError("artifact_schema_mismatch", f"数据行长度不符: {path}")
                    rows.append(row)
    except (OSError, json.JSONDecodeError) as exc:
        raise DeliveryError("invalid_artifact", f"数据工件无法读取 {path}: {exc}") from exc
    return {
        "rows": rows,
        "content_sha256": content.hexdigest(),
        "file_sha256": _file_sha256(path),
    }


def _load_family_for_restore(report_dir: Path, family: str, allow_partial: bool = False) -> tuple[dict, dict, Path]:
    root = _read_json(report_dir / "manifest.json")
    if root.get("schema_version") != 1 or root.get("issue") != 223:
        raise DeliveryError("invalid_manifest", "交付根 manifest 不兼容")
    entry = (root.get("families") or {}).get(family)
    if not entry:
        raise DeliveryError("missing_family", f"交付清单没有数据族 {family}")
    family_dir = report_dir / f"families/{family}"
    manifest_path = family_dir / "manifest.json"
    if _file_sha256(manifest_path) != entry.get("manifest_sha256"):
        raise DeliveryError("manifest_hash_mismatch", f"{family} manifest 文件哈希不符")
    manifest = _read_json(manifest_path)
    if manifest.get("family") != family:
        raise DeliveryError("invalid_manifest", f"{family} manifest 数据族不符")
    partial_allowed = allow_partial and family in ("sw", "zt_pool")
    if not manifest.get("archive_complete") and not partial_allowed:
        raise DeliveryError("partial_archive", f"{family} 不是完整冻结归档")
    if manifest.get("failures") and not partial_allowed:
        raise DeliveryError("partial_archive", f"{family} 仍有未解释失败")
    return root, manifest, family_dir


def _verify_qfq_evidence(family_dir: Path, manifest: dict) -> None:
    index_path = family_dir / "evidence_index.jsonl"
    if _file_sha256(index_path) != manifest.get("evidence_index_sha256"):
        raise DeliveryError("evidence_hash_mismatch", "evidence_index 文件哈希不符")
    seen = set()
    with index_path.open(encoding="utf-8") as fh:
        for line in fh:
            entry = json.loads(line)
            key = (entry["run_id"], entry["stock_code"])
            if key in seen:
                raise DeliveryError("evidence_hash_mismatch", f"重复证据索引: {key}")
            seen.add(key)
            files = entry.get("files") or {}
            response_info = files.get("response") or {}
            response_path = family_dir / "evidence" / key[0] / key[1] / "response.json.gz"
            if not response_path.exists():
                response_path = response_path.with_suffix("").with_suffix(".json")
            if _file_sha256(response_path) != response_info.get("file_sha256"):
                raise DeliveryError("evidence_hash_mismatch", f"响应文件哈希不符: {key}")
            raw = response_path.read_bytes()
            payload = json.loads(
                gzip.decompress(raw).decode("utf-8")
                if response_path.suffix == ".gz" else raw.decode("utf-8")
            )
            if response_sha256(
                payload.get("fields") or [], payload.get("raw_rows") or [],
                int(payload.get("pages") or 0),
            ) != entry.get("response_sha256"):
                raise DeliveryError("response_hash_mismatch", f"响应内容哈希不符: {key}")
            validation = _read_json(family_dir / "evidence" / key[0] / key[1] / "validation.json")
            commit = _read_json(family_dir / "evidence" / key[0] / key[1] / "commit.json")
            for name, payload_item in (("validation", validation), ("commit", commit)):
                info = files.get(name) or {}
                path = family_dir / "evidence" / key[0] / key[1] / f"{name}.json"
                if _file_sha256(path) != info.get("file_sha256"):
                    raise DeliveryError("evidence_hash_mismatch", f"{name} 文件哈希不符: {key}")
            if (
                validation.get("response_sha256") != entry.get("response_sha256")
                or validation.get("target_hash") != entry.get("commit_target_hash")
                or commit.get("target_hash") != entry.get("commit_target_hash")
                or commit.get("state") != "committed"
            ):
                raise DeliveryError("evidence_hash_mismatch", f"响应到提交信任链不符: {key}")
    expected = {(row["run_id"], row["stock_code"]) for row in _restore_commits(family_dir, manifest)}
    if seen != expected:
        raise DeliveryError("evidence_hash_mismatch", "证据索引与提交台账集合不一致")


def _restore_commits(family_dir: Path, manifest: dict) -> list[dict]:
    artifact = (manifest.get("artifacts") or {}).get("qfq_backfill_commit") or {}
    path = family_dir / artifact.get("relative_path", "data/qfq_backfill_commit.jsonl.gz")
    data = _read_jsonl_gz(path, "qfq_backfill_commit", _QFQ_COMMIT_COLUMNS)
    if (
        data["file_sha256"] != artifact.get("file_sha256")
        or data["content_sha256"] != artifact.get("content_sha256")
        or len(data["rows"]) != artifact.get("rows")
    ):
        raise DeliveryError("artifact_hash_mismatch", "提交台账工件哈希或行数不符")
    return [dict(zip(_QFQ_COMMIT_COLUMNS, row)) for row in data["rows"]]


def _read_qfq_stock(family_dir: Path, record: dict, start: str, end: str) -> tuple[list[dict], str, dict[int, int]]:
    code = record["stock_code"]
    relative = record["data_file"]
    if relative != f"data/stocks/{code}.jsonl.gz":
        raise DeliveryError("artifact_schema_mismatch", f"{code} 数据工件路径不符")
    data = _read_jsonl_gz(family_dir / relative, "stock_daily_qfq", _QFQ_COLUMNS)
    if (
        data["file_sha256"] != record["data_file_sha256"]
        or data["content_sha256"] != record["content_sha256"]
        or len(data["rows"]) != int(record["rows"])
    ):
        raise DeliveryError("artifact_hash_mismatch", f"{code} 数据文件哈希或行数不符")
    rows = [dict(zip(_QFQ_COLUMNS, row)) for row in data["rows"]]
    if any(row["stock_code"] != code or not start <= row["trade_date"] <= end for row in rows):
        raise DeliveryError("universe_mismatch", f"{code} 数据含越界代码或日期")
    dates = [row["trade_date"] for row in rows]
    if dates != sorted(dates) or len(set(dates)) != len(dates):
        raise DeliveryError("invalid_artifact", f"{code} 日期未排序或业务键重复")
    digest = business_hash(rows)
    if digest != record["business_sha256"]:
        raise DeliveryError("artifact_hash_mismatch", f"{code} 业务哈希不符")
    flags = {flag: sum(1 for row in rows if row["adjustflag"] == flag) for flag in (2, 3)}
    if record["adjustflag_distribution"] != f"2:{flags[2]};3:{flags[3]}":
        raise DeliveryError("artifact_hash_mismatch", f"{code} adjustflag 分布不符")
    mixed = flags[3] > 0
    if mixed != (record["mixed_quarantine"] == "True"):
        raise DeliveryError("quarantine_violation", f"{code} 混合隔离标记不符")
    if mixed and any(row["qfq_anchor_date"] is not None or row["adjustment_status"] is not None for row in rows):
        raise DeliveryError("quarantine_violation", f"{code} 混合窗口锚或 pending 非空")
    if dates[0] != record["first_date"] or dates[-1] != record["last_date"]:
        raise DeliveryError("artifact_hash_mismatch", f"{code} 首末日期不符")
    return rows, digest, flags


def _load_qfq_restore(family_dir: Path, manifest: dict) -> dict:
    csv_path = family_dir / "stock_manifest.csv"
    if _file_sha256(csv_path) != manifest.get("stock_manifest_sha256"):
        raise DeliveryError("manifest_hash_mismatch", "逐票清单文件哈希不符")
    with csv_path.open(encoding="utf-8", newline="") as fh:
        records = list(csv.DictReader(fh))
    codes = [row["stock_code"] for row in records]
    universe = manifest.get("universe") or {}
    if codes != universe.get("codes") or codes_sha256(codes) != universe.get("codes_sha256"):
        raise DeliveryError("universe_mismatch", "恢复清单 Universe 与 manifest 不一致")
    start = manifest["window"]["start"]
    end = manifest["window"]["end"]
    stocks: list[dict[str, Any]] = []
    expected_quarantine = []
    for record in records:
        code = record["stock_code"]
        rows, digest, flags = _read_qfq_stock(family_dir, record, start, end)
        if flags[3] > 0:
            expected_quarantine.append({
                "stock_code": code, "rows": len(rows),
                "adjustflag_2_rows": flags[2], "adjustflag_3_rows": flags[3],
                "first_date": rows[0]["trade_date"], "last_date": rows[-1]["trade_date"],
            })
        stocks.append({
            "code": code, "row_count": len(rows), "hash": digest, "record": record,
        })
    supporting = manifest.get("supporting_files") or {}
    for name in ("mixed_quarantine", "pending_snapshot"):
        info = supporting.get(name) or {}
        path = family_dir / f"{name}.json"
        if info.get("path") != f"{name}.json" or _file_sha256(path) != info.get("file_sha256"):
            raise DeliveryError("artifact_hash_mismatch", f"{name} 文件哈希不符")
    quarantine_payload = _read_json(family_dir / "mixed_quarantine.json")
    if (
        quarantine_payload.get("stocks") != len(expected_quarantine)
        or quarantine_payload.get("rows") != expected_quarantine
    ):
        raise DeliveryError("quarantine_violation", "混合隔离清单与逐票结果行不一致")
    pending_payload = _read_json(family_dir / "pending_snapshot.json")
    if pending_payload.get("rows") != 0 or pending_payload.get("items") != []:
        raise DeliveryError("pending_blocked", "冻结产物 pending 快照非空")
    _verify_qfq_evidence(family_dir, manifest)
    commits = _restore_commits(family_dir, manifest)
    stock_artifact = (manifest.get("artifacts") or {}).get("stock_list") or {}
    stock_data = _read_jsonl_gz(
        family_dir / stock_artifact.get("relative_path", "data/stock_list.jsonl.gz"),
        "stock_list", _STOCK_LIST_COLUMNS,
    )
    if (
        stock_data["file_sha256"] != stock_artifact.get("file_sha256")
        or stock_data["content_sha256"] != stock_artifact.get("content_sha256")
    ):
        raise DeliveryError("artifact_hash_mismatch", "Universe 股票清单工件哈希不符")
    return {
        "stocks": stocks,
        "commits": commits,
        "stock_list": stock_data["rows"],
        "stock_hashes": {item["code"]: item["hash"] for item in stocks},
    }


def _target_guard(conn, root: dict) -> None:
    name = database_name(conn)
    if name.startswith("qstock_test"):
        return
    if not is_production_enabled():
        raise DeliveryError("production_guard", f"目标库 {name} 不是 qstock_test*，且未设置生产写开关")
    if not root.get("delivery_complete"):
        raise DeliveryError("partial_archive", "生产恢复要求四个数据族全部完成冻结")


def _qfq_target_preflight(conn, manifest: dict, payload: dict) -> dict:
    codes = [item["code"] for item in payload["stocks"]]
    start = manifest["window"]["start"]
    end = manifest["window"]["end"]
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.stock_daily_qfq'), to_regclass('public.qfq_backfill_commit'), to_regclass('public.stock_list')")
        if any(value is None for value in cur.fetchone()):
            raise DeliveryError("target_schema_missing", "目标库缺少 qfq、提交台账或 stock_list 表")
        cur.execute("SELECT max(trade_date) FROM stock_daily_qfq WHERE stock_code=ANY(%s)", (codes,))
        if (cur.fetchone()[0] or "") > end:
            raise DeliveryError("stale_artifact", "目标库已有晚于冻结截止日的数据")
        cur.execute(
            "SELECT count(*) FROM stock_daily_qfq WHERE stock_code=ANY(%s)"
            " AND trade_date BETWEEN %s AND %s",
            (codes, start, end),
        )
        overlap = cur.fetchone()[0]
        if overlap:
            raise DeliveryError("target_conflict", f"目标 qfq 窗口已有 {overlap} 行冲突")
        run_ids = [row["run_id"] for row in payload["commits"]]
        cur.execute(
            "SELECT count(*) FROM qfq_backfill_commit WHERE run_id=ANY(%s) AND stock_code=ANY(%s)",
            (run_ids, codes),
        )
        if cur.fetchone()[0]:
            raise DeliveryError("target_conflict", "目标库已有相同提交台账")
        cur.execute("SELECT count(*) FROM stock_list")
        stock_list_empty = cur.fetchone()[0] == 0
        if not stock_list_empty:
            cur.execute(
                "SELECT stock_code, stock_name FROM stock_list WHERE stock_code=ANY(%s)",
                (codes,),
            )
            existing = dict(cur.fetchall())
            expected = {row[0]: row[1] for row in payload["stock_list"]}
            mismatches = [code for code in codes if existing.get(code) != expected.get(code)]
            if mismatches:
                raise DeliveryError("reference_conflict", f"目标股票清单与冻结 Universe 冲突: {mismatches[:10]}")
    return {"insert_stock_list": stock_list_empty}


def _restore_qfq(conn, family_dir: Path, manifest: dict, payload: dict, preflight: dict, dry_run: bool) -> dict:
    hashes = payload["stock_hashes"]
    rows_total = sum(item["row_count"] for item in payload["stocks"])
    verification = {"stocks": len(hashes), "rows": rows_total, "stock_hashes": hashes}
    if dry_run:
        return verification
    try:
        start = manifest["window"]["start"]
        end = manifest["window"]["end"]
        for item in payload["stocks"]:
            rows, _, _ = _read_qfq_stock(family_dir, item["record"], start, end)
            with conn.cursor() as cur:
                execute_values(
                    cur,
                    f"INSERT INTO stock_daily_qfq ({', '.join(_QFQ_COLUMNS)}) VALUES %s",
                    [[row[column] for column in _QFQ_COLUMNS] for row in rows],
                )
                cur.execute(
                    f"SELECT {', '.join(_QFQ_COLUMNS)} FROM stock_daily_qfq"
                    " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s ORDER BY trade_date",
                    (item["code"], start, end),
                )
                actual = [dict(zip(_QFQ_COLUMNS, row)) for row in cur.fetchall()]
            actual_hash = business_hash(actual)
            timestamps_match = len(actual) == len(rows) and all(
                _plain(after[column]) == before[column]
                for before, after in zip(rows, actual)
                for column in ("created_at", "updated_at")
            )
            if len(actual) != len(rows) or actual_hash != item["hash"] or not timestamps_match:
                failure = {
                    "stock_code": item["code"], "expected_rows": len(rows),
                    "actual_rows": len(actual), "expected_hash": item["hash"],
                    "actual_hash": actual_hash, "timestamps_match": timestamps_match,
                }
                raise DeliveryError("restore_verification_failed", json.dumps(failure, ensure_ascii=False))
        with conn.cursor() as cur:
            if payload["commits"]:
                execute_values(
                    cur,
                    f"INSERT INTO qfq_backfill_commit ({', '.join(_QFQ_COMMIT_COLUMNS)}) VALUES %s",
                    [[row[column] for column in _QFQ_COMMIT_COLUMNS] for row in payload["commits"]],
                )
            if preflight["insert_stock_list"] and payload["stock_list"]:
                execute_values(
                    cur,
                    f"INSERT INTO stock_list ({', '.join(_STOCK_LIST_COLUMNS)}) VALUES %s",
                    payload["stock_list"],
                )
    except DeliveryError:
        raise
    except Exception as exc:
        raise DeliveryError("restore_failed", f"{type(exc).__name__}: {exc}") from exc
    return verification


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def _generic_scope(family: str, table: str, manifest: dict) -> tuple[str, tuple, str]:
    start = manifest["window"]["start"]
    end = manifest["window"]["end"]
    if table == "market_boards":
        return (
            "board_type IN ('industry_l1','industry_l2') AND trade_date BETWEEN %s AND %s",
            (start, end), "trade_date, board_type, board_name",
        )
    if table == "zt_pool":
        return "trade_date BETWEEN %s AND %s", (start, end), "trade_date, pool_type, stock_code"
    if table == "collection_log":
        section = "boards" if family == "sw" else "zt_pool"
        return (
            "section=%s AND trade_date BETWEEN %s AND %s", (section, start, end),
            "trade_date, started_at, finished_at, section, status, source",
        )
    if table == "sw_industry_class":
        return "source_system='sw'", (), "source_system, stock_code, board_code, effective_date"
    if table == "sw_industry_meta":
        return "", (), "industry_code"
    raise DeliveryError("artifact_schema_mismatch", f"未知恢复表: {table}")


def _load_generic_restore(family: str, family_dir: Path, manifest: dict) -> dict:
    tables = {}
    schemas = _GENERIC_TABLES[family]
    artifacts = manifest.get("artifacts") or {}
    if set(artifacts) != set(schemas):
        raise DeliveryError("artifact_schema_mismatch", f"{family} 数据表集合不在恢复白名单内")
    for table, columns in schemas.items():
        artifact = artifacts[table]
        expected_path = f"data/{table}.jsonl.gz"
        if artifact.get("relative_path") != expected_path:
            raise DeliveryError("artifact_schema_mismatch", f"{table} 工件路径不在恢复白名单内")
        data = _read_jsonl_gz(family_dir / expected_path, table, columns)
        if (
            data["file_sha256"] != artifact.get("file_sha256")
            or data["content_sha256"] != artifact.get("content_sha256")
            or len(data["rows"]) != artifact.get("rows")
        ):
            raise DeliveryError("artifact_hash_mismatch", f"{table} 工件哈希或行数不符")
        trusted_artifact = {**artifact, "columns": list(columns)}
        tables[table] = {"artifact": trusted_artifact, "rows": data["rows"]}
    if family == "reference":
        calendar_path = family_dir / "trading_calendar.json"
        if _file_sha256(calendar_path) != (manifest.get("calendar") or {}).get("file_sha256"):
            raise DeliveryError("artifact_hash_mismatch", "交易日历文件哈希不符")
        calendar = _read_json(calendar_path)
        days = trading_days_between(manifest["window"]["start"], manifest["window"]["end"])
        if calendar.get("days") != days or calendar.get("sha256") != codes_sha256(days):
            raise DeliveryError("artifact_hash_mismatch", "交易日历内容或版本不符")
    return {"tables": tables}


def _generic_target_preflight(conn, family: str, manifest: dict, payload: dict) -> None:
    start = manifest["window"]["start"]
    end = manifest["window"]["end"]
    with conn.cursor() as cur:
        for table in payload["tables"]:
            cur.execute("SELECT to_regclass(%s)", (f"public.{table}",))
            if cur.fetchone()[0] is None:
                raise DeliveryError("target_schema_missing", f"目标库缺少表 {table}")
            if table in ("market_boards", "zt_pool"):
                cur.execute(f"SELECT max(trade_date) FROM {table}")
                if (cur.fetchone()[0] or "") > end:
                    raise DeliveryError("stale_artifact", f"目标 {table} 已有更新日期")
                cur.execute(f"SELECT count(*) FROM {table} WHERE trade_date BETWEEN %s AND %s", (start, end))
                if cur.fetchone()[0]:
                    raise DeliveryError("target_conflict", f"目标 {table} 冻结窗口非空")
            elif table == "collection_log":
                section = "boards" if family == "sw" else "zt_pool"
                cur.execute(
                    "SELECT max(trade_date), count(*) FROM collection_log"
                    " WHERE section=%s AND trade_date BETWEEN %s AND %s",
                    (section, start, end),
                )
                _, count = cur.fetchone()
                if count:
                    raise DeliveryError("target_conflict", f"目标 {section} 台账窗口非空")
                cur.execute(
                    "SELECT max(trade_date) FROM collection_log WHERE section=%s", (section,),
                )
                if (cur.fetchone()[0] or "") > end:
                    raise DeliveryError("stale_artifact", f"目标 {section} 台账已有更新日期")
            elif table == "sw_industry_class":
                cur.execute("SELECT count(*) FROM sw_industry_class WHERE source_system='sw'")
                if cur.fetchone()[0]:
                    raise DeliveryError("target_conflict", "目标申万成分表非空")
            elif table == "sw_industry_meta":
                cur.execute("SELECT count(*) FROM sw_industry_meta")
                if cur.fetchone()[0]:
                    raise DeliveryError("target_conflict", "目标申万行业名称表非空")


def _restore_generic(conn, family: str, manifest: dict, payload: dict, dry_run: bool) -> dict:
    verification = {
        "tables": {table: len(item["rows"]) for table, item in payload["tables"].items()},
    }
    if dry_run:
        return verification
    for table, item in payload["tables"].items():
        columns = item["artifact"]["columns"]
        if item["rows"]:
            with conn.cursor() as cur:
                execute_values(
                    cur, f"INSERT INTO {table} ({', '.join(columns)}) VALUES %s",
                    item["rows"],
                )
    for table, item in payload["tables"].items():
        columns = item["artifact"]["columns"]
        where, params, order_by = _generic_scope(family, table, manifest)
        query = f"SELECT {', '.join(columns)} FROM {table}"
        if where:
            query += f" WHERE {where}"
        query += f" ORDER BY {order_by}"
        with conn.cursor() as cur:
            cur.execute(query, params)
            actual = [[_plain(value) for value in row] for row in cur.fetchall()]
        expected = [[_plain(value) for value in row] for row in item["rows"]]
        if actual != expected:
            raise DeliveryError(
                "restore_verification_failed",
                f"{table} 恢复后独立重算不符: expected={len(expected)} actual={len(actual)}",
            )
    return verification


def run_direct_restore(
    *,
    family: str,
    report_dir: str,
    dry_run: bool = False,
    allow_partial: bool = False,
    target_dsn: str | None = None,
    now: datetime | None = None,
) -> dict:
    """独立核验冻结工件，并在冲突/新鲜度门禁后恢复一个数据族。"""
    current = _now(now)
    conn = None
    target_id = None
    try:
        if family not in _FAMILIES:
            raise DeliveryError("invalid_args", f"未知数据族: {family}")
        if allow_partial and family not in ("sw", "zt_pool"):
            raise DeliveryError("invalid_args", "--allow-partial 仅适用于 sw/zt_pool")
        root, manifest, family_dir = _load_family_for_restore(Path(report_dir), family, allow_partial)
        if family == "qfq":
            payload = _load_qfq_restore(family_dir, manifest)
        else:
            payload = _load_generic_restore(family, family_dir, manifest)
        conn = psycopg2.connect(target_dsn or get_dsn())
        conn.set_session(isolation_level="SERIALIZABLE", readonly=dry_run, autocommit=False)
        target_id = db_identity(conn)
        if allow_partial and not database_name(conn).startswith("qstock_test"):
            raise DeliveryError("production_guard", "partial 中间恢复只允许 qstock_test*")
        _target_guard(conn, root)
        if family == "qfq":
            preflight = _qfq_target_preflight(conn, manifest, payload)
            verification = _restore_qfq(conn, family_dir, manifest, payload, preflight, dry_run)
        else:
            _generic_target_preflight(conn, family, manifest, payload)
            verification = _restore_generic(conn, family, manifest, payload, dry_run)
        if dry_run:
            conn.rollback()
        else:
            conn.commit()
        result = {
            "status": "ok", "job": "direct-restore", "stage": "restored",
            "family": family, "dry_run": dry_run,
            "limited": manifest.get("limited") is True,
            "source_db_identity": (manifest.get("source") or {}).get("db_identity"),
            "target_db_identity": target_id, "window": manifest.get("window"),
            "universe_sha256": (manifest.get("universe") or {}).get("codes_sha256"),
            "verification": verification,
        }
    except DeliveryError as exc:
        if conn is not None:
            conn.rollback()
        result = {
            "status": "error", "job": "direct-restore", "family": family,
            "dry_run": dry_run, "target_db_identity": target_id,
            "error_kind": exc.kind, "error": str(exc),
        }
    except Exception as exc:  # noqa: BLE001
        if conn is not None:
            conn.rollback()
        result = {
            "status": "error", "job": "direct-restore", "family": family,
            "dry_run": dry_run, "target_db_identity": target_id,
            "error_kind": "restore_failed", "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        if conn is not None:
            conn.close()
    restore_report = Path(report_dir) / "restore_reports" / (
        f"{family}-{current.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}.json"
    )
    _write_json(restore_report, result)
    result["restore_report"] = str(restore_report)
    return result
