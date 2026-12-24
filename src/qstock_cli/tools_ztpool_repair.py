"""旧源 `zt_pool` 历史错误行修复固定入口（issue #435 / ADR 0035 §6）。

修复范围：`zt_pool` 表内、台账 `collection_log`（section='zt_pool'）显示
**非 fuyao / 混源** 的日期，限定在 `--start ~ --end` 闭区间内（现有 245 个
交易日 20251219–20261223 全在 fuyao 官方「今日 −1 年」滚动窗口内）。

写入方式：显式 repair 入口**绕开每日一次守卫**，逐交易日串行以 fuyao 官方
重取三池（zt/dt/zb），逐日事务内整日整池原子替换并补齐 `is_st` /
`continue_day_text` 等官方字段；写前逐日逻辑备份（可还原），台账 section
`zt_pool` 的 detail 以 `repair` 前缀标记。重取后仍与日线事实（`stock_daily_raw`
未复权 close / change_percent）不符的行**不自算改写**，只在输出 `mismatches`
中列出披露。

本模块不触碰 `conclusions`（历史结论不重写），不新增表、不改业务键语义；
不写 `strong_stocks` 等其他表（只写 `zt_pool` 与采集台账）。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import math
import os
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from psycopg2.extras import execute_values  # type: ignore[import-untyped]

from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.domain.fields import ZT_POOL_FIELDS
from qstock_core.runtime.fallback import aggregate_error_kind
from qstock_core.runtime.fuyao import FuyaoConfigError
from qstock_core.utils.dates import normalize_date
from .ledger import record_collection

log = logging.getLogger(__name__)

TOOL = "zt-pool-repair"
POOLS = ("zt", "dt", "zb")
BACKUP_SCHEMA_VERSION = 1
BACKUP_KIND = "zt_pool_day_backup"
BACKUP_PREFIX = "zt_pool_"
BACKUP_SUFFIX = ".json.gz"
BACKUP_FILE_RE = re.compile(r"^zt_pool_(\d{8})\.json\.gz$")
# 连续 N 个交易日连接级失败即熔断停轮（沿用 #290 未验证缺省口径）。
CONSECUTIVE_CONNECTION_FAILURE_LIMIT = 3
# 与日线事实对账的容差（仅用于披露，不据此改写）。
PRICE_TOLERANCE = 0.005
PERCENT_TOLERANCE = 0.05
_UTC = timezone.utc


# ---------------------------------------------------------------- 台账判定
def _detail_prefix(detail: str | None) -> str:
    text = str(detail or "").strip()
    if not text:
        return ""
    token = text.split(";", 1)[0].strip()
    token = token.split()[0] if token else ""
    return token.lower()


def is_repair_detail(detail: str | None) -> bool:
    """台账 detail 是否带 repair 标记（前缀 token == 'repair'）。"""
    return _detail_prefix(detail) == "repair"


def is_repair_restore_detail(detail: str | None) -> bool:
    """还原动作台账标记（不是修复完成标记，用于重新打开该日修复范围）。"""
    return _detail_prefix(detail) == "repair_restore"


def _is_skip_only_row(row: dict) -> bool:
    """每日一次守卫的跳过记录（不产生业务行，不构成来源证据）。"""
    if row.get("source") is not None:
        return False
    detail = str(row.get("detail") or "")
    return detail.strip().startswith("skip") or "每日一次纪律" in detail


def _is_repaired_marker(row: dict) -> bool:
    return (
        row.get("status") in ("ok", "empty")
        and row.get("source") == "fuyao"
        and is_repair_detail(row.get("detail"))
    )


def _source_label(source: str | None) -> str:
    return source if source not in (None, "") else "(null)"


def classify_day_ledger(rows: list[dict]) -> dict:
    """按当日 zt_pool 台账行判定该日修复状态与原因（append-only 感知）。

    有效来源行 = status ok/empty 且不是守卫跳过行/还原动作行；多个来源为混源。
    最新 repair 成功行将日期标为已修复（后续 repair_restore 会重新打开）。
    重试失败（status=error）不构成 repair 完成标记。
    """
    ordered = sorted(
        rows,
        key=lambda r: (
            r.get("id") is not None,
            r.get("id") or 0,
            str(r.get("finished_at") or ""),
        ),
    )
    repaired = False
    sources: set[str | None] = set()
    for row in ordered:
        detail = row.get("detail")
        if is_repair_restore_detail(detail):
            repaired = False
            continue
        if _is_repaired_marker(row):
            repaired = True
            continue
        if row.get("status") not in ("ok", "empty"):
            continue
        if _is_skip_only_row(row):
            continue
        if is_repair_detail(detail) and row.get("source") == "fuyao":
            continue
        sources.add(row.get("source"))
    labels = sorted(_source_label(s) for s in sources)
    if repaired:
        return {"state": "repaired", "reason": None, "sources": labels}
    if not labels:
        return {"state": "affected", "reason": "no_fuyao_ledger", "sources": []}
    if labels == ["fuyao"]:
        return {"state": "clean", "reason": None, "sources": labels}
    if len(labels) > 1:
        return {"state": "affected", "reason": "mixed_source", "sources": labels}
    return {"state": "affected", "reason": "non_fuyao_source", "sources": labels}


def _load_zt_ledger(conn, start: str, end: str) -> dict[str, list[dict]]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, trade_date, status, source, rows, error_kind, detail,"
            " started_at, finished_at FROM collection_log"
            " WHERE section = 'zt_pool' AND trade_date BETWEEN %s AND %s"
            " ORDER BY trade_date, id",
            (start, end),
        )
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(row["trade_date"], []).append(row)
    return grouped


def _table_day_stats(conn, start: str, end: str) -> dict[str, dict]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, count(*) FROM zt_pool"
            " WHERE trade_date BETWEEN %s AND %s"
            " GROUP BY trade_date ORDER BY trade_date",
            (start, end),
        )
        out: dict[str, dict] = {}
        for day, count in cur.fetchall():
            out[day] = {"rows": int(count), "pools": {p: 0 for p in POOLS}}
        cur.execute(
            "SELECT trade_date, pool_type, count(*) FROM zt_pool"
            " WHERE trade_date BETWEEN %s AND %s"
            " GROUP BY trade_date, pool_type ORDER BY trade_date, pool_type",
            (start, end),
        )
        for day, pool_type, count in cur.fetchall():
            if day in out and pool_type in POOLS:
                out[day]["pools"][pool_type] = int(count)
    return out


def select_repair_scope(conn, start: str, end: str) -> dict:
    """扫描 `[start,end]` 内 zt_pool 表的全部日期并分类。

    返回 `{start, end, table_days, clean_days, repaired_days, affected_days,
    affected_rows, days(affected list), skipped_repaired_days}`；
    `days` 每项含 trade_date/rows/pools/state/reason/ledger_sources。
    """
    start_d, end_d = normalize_date(start), normalize_date(end)
    if start_d > end_d:
        raise ValueError(f"start({start_d}) 晚于 end({end_d})")
    stats = _table_day_stats(conn, start_d, end_d)
    ledger = _load_zt_ledger(conn, start_d, end_d)
    affected: list[dict] = []
    clean = 0
    repaired = 0
    for day in sorted(stats):
        info = stats[day]
        classification = classify_day_ledger(ledger.get(day, []))
        entry = {
            "trade_date": day,
            "rows": info["rows"],
            "pools": info["pools"],
            "state": classification["state"],
            "reason": classification["reason"],
            "ledger_sources": classification["sources"],
            "ledger_rows": len(ledger.get(day, [])),
        }
        if classification["state"] == "affected":
            affected.append(entry)
        elif classification["state"] == "repaired":
            repaired += 1
        else:
            clean += 1
    return {
        "start": start_d,
        "end": end_d,
        "table_days": len(stats),
        "clean_days": clean,
        "repaired_days": repaired,
        "skipped_repaired_days": repaired,
        "affected_days": len(affected),
        "affected_rows": sum(d["rows"] for d in affected),
        "days": affected,
    }


# ---------------------------------------------------------------- 逻辑备份/还原
def backup_file_path(backup_dir: str | Path, trade_date: str) -> Path:
    return Path(backup_dir) / f"{BACKUP_PREFIX}{trade_date}{BACKUP_SUFFIX}"


def _canon_value(value):
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return str(value)
        return repr(value)
    return str(value)


def _json_default(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    raise TypeError(f"不支持的 JSON 值: {type(value).__name__}")


def zt_pool_rows_hash(rows: list[dict]) -> str:
    ordered = sorted(
        rows,
        key=lambda r: (
            str(r.get("pool_type") or ""),
            str(r.get("stock_code") or ""),
        ),
    )
    payload = [
        [_canon_value(row.get(column)) for column in ZT_POOL_FIELDS]
        for row in ordered
    ]
    encoded = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _day_rows(conn, trade_date: str) -> list[dict]:
    cols = ZT_POOL_FIELDS
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {', '.join(cols)} FROM zt_pool"
            " WHERE trade_date = %s ORDER BY pool_type, stock_code",
            (trade_date,),
        )
        return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]


def _day_row_count(conn, trade_date: str) -> int:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM zt_pool WHERE trade_date = %s", (trade_date,)
        )
        return int(cur.fetchone()[0])


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def load_zt_pool_day_backup(path: str | Path) -> dict:
    """读取并校验逐日逻辑备份（schema_version 1；列集/行数/哈希）。"""
    target = Path(path)
    if target.suffix != ".gz":
        target = target.with_suffix(BACKUP_SUFFIX)
    if not target.is_file():
        raise ValueError(f"备份文件不存在: {target}")
    payload = json.loads(gzip.decompress(target.read_bytes()).decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"备份不是 JSON 对象: {target}")
    if payload.get("schema_version") != BACKUP_SCHEMA_VERSION:
        raise ValueError(f"备份 schema_version 不兼容: {payload.get('schema_version')!r}")
    if payload.get("kind") != BACKUP_KIND:
        raise ValueError(f"备份 kind 不兼容: {payload.get('kind')!r}")
    trade_date = str(payload.get("trade_date") or "")
    if not re.fullmatch(r"\d{8}", trade_date):
        raise ValueError(f"备份 trade_date 非法: {trade_date!r}")
    if list(payload.get("columns") or []) != list(ZT_POOL_FIELDS):
        raise ValueError("备份列与当前 zt_pool 字段不一致")
    raw_rows = payload.get("rows")
    if not isinstance(raw_rows, list):
        raise ValueError("备份 rows 不是列表")
    rows: list[dict] = []
    for index, raw in enumerate(raw_rows):
        if not isinstance(raw, list) or len(raw) != len(ZT_POOL_FIELDS):
            raise ValueError(f"备份第 {index} 行列数不符")
        rows.append(dict(zip(ZT_POOL_FIELDS, raw, strict=True)))
    expected_hash = payload.get("hash")
    actual_hash = zt_pool_rows_hash(rows)
    if payload.get("row_count") != len(rows) or expected_hash != actual_hash:
        raise ValueError(
            f"备份完整性校验失败: row_count={payload.get('row_count')} vs {len(rows)},"
            f" hash={expected_hash} vs {actual_hash}"
        )
    return {
        "schema_version": payload["schema_version"],
        "trade_date": trade_date,
        "created_at": payload.get("created_at"),
        "run_id": payload.get("run_id"),
        "columns": list(ZT_POOL_FIELDS),
        "rows": rows,
        "row_count": len(rows),
        "hash": actual_hash,
        "path": str(target),
    }


def backup_zt_pool_day(
    conn, backup_dir: str | Path, trade_date: str, *, run_id: str | None = None
) -> dict:
    """写前逐日逻辑备份；同目录已有该日备份时校验并复用（保留最初原态）。"""
    target = backup_file_path(backup_dir, trade_date)
    if target.exists():
        payload = load_zt_pool_day_backup(target)
        if payload["trade_date"] != trade_date:
            raise ValueError(
                f"已有备份 trade_date={payload['trade_date']} 与请求 {trade_date} 不符"
            )
        return {
            "path": str(target),
            "rows": payload["row_count"],
            "hash": payload["hash"],
            "reused": True,
        }
    rows = _day_rows(conn, trade_date)
    digest = zt_pool_rows_hash(rows)
    payload = {
        "schema_version": BACKUP_SCHEMA_VERSION,
        "kind": BACKUP_KIND,
        "trade_date": trade_date,
        "created_at": datetime.now(_UTC).isoformat(timespec="seconds"),
        "run_id": run_id,
        "columns": list(ZT_POOL_FIELDS),
        "rows": [[row.get(column) for column in ZT_POOL_FIELDS] for row in rows],
        "row_count": len(rows),
        "hash": digest,
    }
    raw = (json.dumps(payload, ensure_ascii=False, default=_json_default) + "\n").encode(
        "utf-8"
    )
    _atomic_write(target, gzip.compress(raw, mtime=0))
    return {
        "path": str(target),
        "rows": len(rows),
        "hash": digest,
        "reused": False,
    }


def restore_zt_pool_day(conn, path: str | Path, *, write_ledger: bool = True) -> dict:
    """从逐日逻辑备份整日还原 zt_pool（原子；还原后核验行数/哈希）。"""
    payload = load_zt_pool_day_backup(path)
    trade_date = payload["trade_date"]
    rows = payload["rows"]
    started = datetime.now(_UTC)
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM zt_pool WHERE trade_date = %s", (trade_date,))
            if rows:
                cols = ("trade_date",) + ZT_POOL_FIELDS
                values = [
                    [trade_date] + [row.get(column) for column in ZT_POOL_FIELDS]
                    for row in rows
                ]
                execute_values(
                    cur,
                    f"INSERT INTO zt_pool ({', '.join(cols)}) VALUES %s",
                    values,
                    template="(" + ", ".join(["%s"] * len(cols)) + ")",
                )
        actual_rows = _day_rows(conn, trade_date)
        actual_hash = zt_pool_rows_hash(actual_rows)
        if len(actual_rows) != payload["row_count"] or actual_hash != payload["hash"]:
            raise ValueError(
                "还原核验失败: "
                f"rows {len(actual_rows)} vs {payload['row_count']},"
                f" hash {actual_hash} vs {payload['hash']}"
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    if write_ledger:
        record_collection(
            conn,
            trade_date=trade_date,
            section="zt_pool",
            status="ok",
            source=None,
            rows=len(actual_rows),
            detail=(
                f"repair_restore; rows={len(actual_rows)};"
                f" backup={Path(payload['path']).name}"
            ),
            started_at=started,
        )
    return {
        "status": "ok",
        "trade_date": trade_date,
        "rows": len(actual_rows),
        "hash": actual_hash,
        "path": str(Path(payload["path"])),
    }


def restore_zt_pool_range(
    conn,
    start: str,
    end: str,
    backup_dir: str | Path,
    *,
    dry_run: bool = False,
) -> dict:
    """还原 `[start,end]` 内已存在的逐日备份（零上游请求；逐日原子）。"""
    try:
        start_d, end_d = normalize_date(start), normalize_date(end)
    except (ValueError, AttributeError) as exc:
        return {"status": "error", "error": f"日期非法：{exc}"}
    if start_d > end_d:
        return {"status": "error", "error": f"start({start_d}) 晚于 end({end_d})"}
    base = {
        "mode": "restore",
        "dry_run": dry_run,
        "start": start_d,
        "end": end_d,
        "backup_dir": str(Path(backup_dir)),
    }
    source_dir = Path(backup_dir)
    if not source_dir.is_dir():
        return {"status": "error", **base,
                "error": f"备份目录不存在: {source_dir}", "error_kind": "backup_not_found"}
    selected: list[tuple[str, Path]] = []
    for path in sorted(source_dir.iterdir()):
        match = BACKUP_FILE_RE.match(path.name)
        if match and start_d <= match.group(1) <= end_d:
            selected.append((match.group(1), path))
    if not selected:
        return {
            "status": "error", **base,
            "error": f"备份目录 {source_dir} 在区间 {start_d}~{end_d} 内没有 zt_pool_<date>.json.gz",
            "error_kind": "backup_not_found",
        }
    entries: list[dict] = []
    failed = 0
    for day, path in selected:
        try:
            payload = load_zt_pool_day_backup(path)
            if payload["trade_date"] != day:
                raise ValueError(
                    f"备份文件名日期 {day} 与内容 trade_date={payload['trade_date']} 不符"
                )
            if dry_run:
                entries.append({
                    "trade_date": day,
                    "status": "ok",
                    "rows": payload["row_count"],
                    "hash": payload["hash"],
                    "path": str(path),
                    "dry_run": True,
                })
                continue
            result = restore_zt_pool_day(conn, path)
            entries.append({
                "trade_date": day,
                "status": "ok",
                "rows": result["rows"],
                "hash": result["hash"],
                "path": result["path"],
            })
        except Exception as exc:  # noqa: BLE001 - 逐日收敛报错，不静默
            failed += 1
            entries.append({
                "trade_date": day,
                "status": "error",
                "path": str(path),
                "error": f"{type(exc).__name__}: {exc}",
            })
    return {
        "status": "ok" if failed == 0 else "error",
        **base,
        "restored_days": sum(1 for e in entries if e["status"] == "ok"),
        "failed_days": failed,
        "days": entries,
    }


# ---------------------------------------------------------------- 日线事实对账
def _as_float(value) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _diff_field(field: str, pool_value, raw_value, tolerance: float) -> dict | None:
    a = _as_float(pool_value)
    b = _as_float(raw_value)
    if a is None and b is None:
        return None
    if a is None or b is None or abs(a - b) > tolerance:
        return {
            "field": field,
            "zt_pool": pool_value if a is not None else None,
            "daily_raw": raw_value if b is not None else None,
        }
    return None


def compare_with_daily_facts(conn, trade_date: str, rows: list[dict]) -> dict:
    """重取后的官方行 vs `stock_daily_raw` 同末日同票未复权事实（只披露不改写）。

    比较字段：`latest_price` ↔ `close`（容差 `PRICE_TOLERANCE`）、
    `change_percent` ↔ `change_percent`（容差 `PERCENT_TOLERANCE`）。
    日线缺失行只计数（`daily_raw_missing`），不伪造成不符。
    """
    codes = sorted({
        str(row.get("stock_code"))
        for row in rows
        if row.get("stock_code") not in (None, "")
    })
    if not codes:
        return {"mismatches": [], "daily_raw_missing": 0, "compared_rows": 0}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stock_code, close, change_percent FROM stock_daily_raw"
            " WHERE trade_date = %s AND stock_code = ANY(%s)",
            (trade_date, codes),
        )
        raw_map = {
            str(code): {"close": close, "change_percent": change_percent}
            for code, close, change_percent in cur.fetchall()
        }
    mismatches: list[dict] = []
    missing = 0
    for row in rows:
        code = str(row.get("stock_code"))
        raw_row = raw_map.get(code)
        if raw_row is None:
            missing += 1
            continue
        diffs: dict[str, dict] = {}
        price_diff = _diff_field(
            "latest_price", row.get("latest_price"), raw_row["close"], PRICE_TOLERANCE
        )
        if price_diff:
            diffs["latest_price"] = price_diff
        pct_diff = _diff_field(
            "change_percent", row.get("change_percent"),
            raw_row["change_percent"], PERCENT_TOLERANCE,
        )
        if pct_diff:
            diffs["change_percent"] = pct_diff
        if diffs:
            mismatches.append({
                "pool_type": row.get("pool_type"),
                "stock_code": code,
                "stock_name": row.get("stock_name"),
                "diffs": diffs,
            })
    return {
        "mismatches": mismatches,
        "daily_raw_missing": missing,
        "compared_rows": len(rows),
    }


# ---------------------------------------------------------------- 修复主流程
def _attempt_pool_fetch(adapter: Any, pool: str, trade_date: str) -> tuple[list | None, dict | None]:
    """单池抓取（串行；不叠同源重试）。返回 `(rows, failure)`。"""
    try:
        rows = getattr(adapter, f"fetch_{pool}_pool")(trade_date)
        if rows is None:
            raise FetchError(
                f"fuyao {pool} 池 {trade_date} 返回 None：未确认当日池内容，不覆盖既有行"
            )
        return rows, None
    except Exception as exc:  # noqa: BLE001 - 失败收敛为逐池诊断
        kind = fetch_failure_kind(exc)
        attempted = {
            "source": getattr(adapter, "name", "fuyao"),
            "attempts": 1,
            "error": str(exc),
            "failure_kind": kind,
        }
        fatal = isinstance(exc, FuyaoConfigError) or bool(
            getattr(exc, "no_retry", False)
        )
        return None, {
            "error": str(exc),
            "failure_kind": kind,
            "attempted": attempted,
            "fatal": fatal,
        }


def _replace_day_pools(conn, trade_date: str, fetched: dict[str, list[dict]]) -> dict[str, int]:
    """逐日单事务内整日整池原子替换三池（异常整日回滚）。"""
    written: dict[str, int] = {}
    from .repository import replace_zt_pool_day

    try:
        for pool in POOLS:
            written[pool] = replace_zt_pool_day(
                conn, trade_date, pool, fetched.get(pool), commit=False
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return written


def repair_zt_pool(
    conn,
    start: str,
    end: str,
    backup_dir: str | Path,
    *,
    dry_run: bool = False,
    adapter: Any = None,
    consecutive_failure_limit: int = CONSECUTIVE_CONNECTION_FAILURE_LIMIT,
) -> dict:
    """旧源 zt_pool 修复主流程（dry-run 只读报范围；正常写入逐日备份+替换）。"""
    try:
        scope = select_repair_scope(conn, start, end)
    except (ValueError, AttributeError) as exc:
        return {
            "status": "error",
            "mode": "dry-run" if dry_run else "repair",
            "dry_run": dry_run,
            "error": str(exc),
        }
    base = {
        "mode": "dry-run" if dry_run else "repair",
        "dry_run": dry_run,
        "start": scope["start"],
        "end": scope["end"],
        "backup_dir": str(Path(backup_dir)),
        "table_days": scope["table_days"],
        "clean_days": scope["clean_days"],
        "skipped_repaired_days": scope["skipped_repaired_days"],
        "affected_days": scope["affected_days"],
        "affected_rows": scope["affected_rows"],
    }
    if dry_run:
        days = [
            {
                "trade_date": d["trade_date"],
                "rows": d["rows"],
                "pools": d["pools"],
                "reason": d["reason"],
                "ledger_sources": d["ledger_sources"],
            }
            for d in scope["days"]
        ]
        return {
            "status": "ok", **base,
            "repaired_days": 0,
            "failed_days": 0,
            "days": days,
        }
    if consecutive_failure_limit < 1:
        return {
            "status": "error", **base,
            "error": f"连续失败熔断阈值必须 ≥1（收到 {consecutive_failure_limit}）",
            "repaired_days": 0, "failed_days": 0, "days": [],
        }

    affected = scope["days"]
    if affected and adapter is None:
        from .adapters.fuyao_adapter import FuyaoAdapter

        adapter = FuyaoAdapter()

    day_entries: list[dict] = []
    repaired_ok = 0
    failed = 0
    consecutive_failures = 0
    aborted: dict | None = None

    for index, info in enumerate(affected):
        day = info["trade_date"]
        before_rows = info["rows"]
        started = datetime.now(_UTC)
        log.info(
            "%s 修复 zt_pool %s（剩 %d 日）", TOOL, day, len(affected) - index - 1
        )
        fetched: dict[str, list[dict]] = {}
        failures: dict[str, dict] = {}
        attempted: list[dict] = []
        fatal_failure: dict | None = None
        for pool in POOLS:
            rows, failure = _attempt_pool_fetch(adapter, pool, day)
            if failure is None:
                fetched[pool] = rows or []
                continue
            failures[pool] = failure
            attempted.append(failure["attempted"])
            if failure["fatal"]:
                fatal_failure = failure
                break

        if failures:
            kind = aggregate_error_kind(attempted)
            error_text = "; ".join(f"{p}: {f['error']}" for p, f in failures.items())
            detail = (
                f"repair; failed_pools="
                + ",".join(f"{p}:{f['error']}" for p, f in failures.items())
            )
            record_collection(
                conn,
                trade_date=day,
                section="zt_pool",
                status="error",
                source="fuyao",
                rows=0,
                error_kind=kind,
                detail=detail,
                started_at=started,
            )
            failed += 1
            entry = {
                "trade_date": day,
                "status": "error",
                "reason": info["reason"],
                "before_rows": before_rows,
                "rows": before_rows,
                "written_rows": 0,
                "backup": None,
                "error": error_text,
                "error_kind": kind,
                "failed_pools": sorted(failures),
                "attempted_sources": attempted,
            }
            day_entries.append(entry)
            if fatal_failure is not None:
                aborted = {
                    "reason": "fatal_error",
                    "trade_date": day,
                    "error": fatal_failure["error"],
                    "remaining_days": len(affected) - index - 1,
                }
                break
            if any(fetched):
                # 有任一池收到响应 → 重置连续失败
                consecutive_failures = 0
            elif kind == "upstream_unreachable":
                consecutive_failures += 1
            else:
                consecutive_failures = 0
            if consecutive_failures >= consecutive_failure_limit:
                aborted = {
                    "reason": "consecutive_connection_failures",
                    "consecutive_failures": consecutive_failures,
                    "limit": consecutive_failure_limit,
                    "last_trade_date": day,
                    "remaining_days": len(affected) - index - 1,
                }
                break
            continue

        # 写前逐日逻辑备份
        try:
            backup_info = backup_zt_pool_day(conn, backup_dir, day, run_id=None)
        except Exception as exc:  # noqa: BLE001
            detail = f"repair; backup_error={type(exc).__name__}: {exc}"
            record_collection(
                conn,
                trade_date=day,
                section="zt_pool",
                status="error",
                source="fuyao",
                rows=0,
                error_kind="fetch_failed",
                detail=detail,
                started_at=started,
            )
            failed += 1
            day_entries.append({
                "trade_date": day,
                "status": "error",
                "reason": info["reason"],
                "before_rows": before_rows,
                "rows": before_rows,
                "written_rows": 0,
                "backup": None,
                "error": f"备份失败: {type(exc).__name__}: {exc}",
                "error_kind": "fetch_failed",
            })
            aborted = {
                "reason": "backup_error",
                "trade_date": day,
                "error": f"{type(exc).__name__}: {exc}",
                "remaining_days": len(affected) - index - 1,
            }
            break

        # 逐日事务整日整池原子替换
        try:
            per_pool_written = _replace_day_pools(conn, day, fetched)
        except Exception as exc:  # noqa: BLE001
            detail = f"repair; write_error={type(exc).__name__}: {exc}"
            record_collection(
                conn,
                trade_date=day,
                section="zt_pool",
                status="error",
                source="fuyao",
                rows=0,
                error_kind="fetch_failed",
                detail=detail,
                started_at=started,
            )
            failed += 1
            day_entries.append({
                "trade_date": day,
                "status": "error",
                "reason": info["reason"],
                "before_rows": before_rows,
                "rows": before_rows,
                "written_rows": 0,
                "backup": backup_info,
                "error": f"写入失败: {type(exc).__name__}: {exc}",
                "error_kind": "fetch_failed",
            })
            aborted = {
                "reason": "database_error",
                "trade_date": day,
                "error": f"{type(exc).__name__}: {exc}",
                "remaining_days": len(affected) - index - 1,
            }
            break

        day_rows = _day_row_count(conn, day)
        written_rows = sum(per_pool_written.values())
        official_rows = [
            dict(row, pool_type=pool)
            for pool in POOLS
            for row in (fetched.get(pool) or [])
        ]
        comparison = compare_with_daily_facts(conn, day, official_rows)
        mismatches = comparison["mismatches"]
        missing_daily = comparison["daily_raw_missing"]
        pools_summary = ",".join(
            f"{pool}:{len(fetched.get(pool) or [])}" for pool in POOLS
        )
        ledger_status = "ok" if day_rows > 0 else "empty"
        detail = (
            f"repair; pools={pools_summary}; rows={day_rows};"
            f" backup={Path(backup_info['path']).name};"
            f" mismatches={len(mismatches)}; daily_raw_missing={missing_daily}"
        )
        if backup_info.get("reused"):
            detail += "; backup_reused=true"
        if day_rows == 0:
            detail += "; empty=no_data_for_date"
        record_collection(
            conn,
            trade_date=day,
            section="zt_pool",
            status=ledger_status,
            source="fuyao",
            rows=day_rows,
            error_kind=None if day_rows > 0 else "no_data_for_date",
            detail=detail,
            started_at=started,
        )
        repaired_ok += 1
        consecutive_failures = 0
        day_entries.append({
            "trade_date": day,
            "status": "ok",
            "reason": info["reason"],
            "before_rows": before_rows,
            "rows": day_rows,
            "written_rows": written_rows,
            "pools": {
                pool: {
                    "before": info["pools"].get(pool, 0),
                    "fetched": len(fetched.get(pool) or []),
                    "written": per_pool_written.get(pool, 0),
                }
                for pool in POOLS
            },
            "backup": backup_info,
            "mismatches": mismatches,
            "daily_raw_missing": missing_daily,
            "compared_rows": comparison["compared_rows"],
        })
        if day_rows == 0:
            day_entries[-1]["empty_kind"] = "no_data_for_date"

    out: dict = {
        "status": "ok" if failed == 0 and aborted is None else "error",
        **base,
        "repaired_days": repaired_ok,
        "failed_days": failed,
        "days": day_entries,
    }
    if aborted is not None:
        out["aborted"] = aborted
    return out
