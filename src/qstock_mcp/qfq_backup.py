"""qfq 表的逻辑备份/恢复（issue #211）。

环境没有 `pg_dump`，因此备份是可重复的业务行快照：gzip JSON（列名 + 行值 +
每票业务哈希 + 计数），恢复时按股票整体替换并核验行数与哈希。它只服务
`stock_daily_qfq`，不触碰 raw/legacy/hfq/state。

生产写入前由 `qfq-backfill --backup-dir` 调用；测试演练只在小样本上验证。
"""

from __future__ import annotations

import gzip
import json
import os
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from psycopg2.extras import execute_values  # type: ignore[import-untyped]

from .qfq_backfill import business_hash

_COLUMNS = (
    "stock_code", "trade_date", "open", "high", "low", "close", "preclose",
    "volume", "amount", "adjustflag", "turnover_rate", "tradestatus",
    "change_percent", "is_st", "source", "value_origin", "qfq_anchor_date",
    "adjustment_status",
)
_HASH_COLUMNS = (
    "trade_date", "open", "high", "low", "close", "preclose", "volume",
    "amount", "adjustflag", "turnover_rate", "tradestatus", "change_percent",
    "is_st", "source", "value_origin", "qfq_anchor_date", "adjustment_status",
)
_UTC = timezone.utc


def _json_default(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    raise TypeError(f"不支持的 JSON 值: {type(value).__name__}")


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _stock_rows(conn, stock_code: str) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {', '.join(_COLUMNS)} FROM stock_daily_qfq"
            " WHERE stock_code=%s ORDER BY trade_date",
            (stock_code,),
        )
        return [dict(zip(_COLUMNS, row)) for row in cur.fetchall()]


def backup_qfq(
    conn,
    path: str | Path,
    *,
    stock_codes: list[str] | None = None,
    run_id: str | None = None,
) -> dict:
    """备份指定股票（缺省全表）的 qfq 行到 gzip JSON。"""
    target = Path(path)
    if target.suffix != ".gz":
        target = target.with_suffix(".json.gz")
    if stock_codes is None:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT stock_code FROM stock_daily_qfq ORDER BY stock_code")
            stock_codes = [row[0] for row in cur.fetchall()]
    rows: list[list] = []
    counts: dict[str, int] = {}
    hashes: dict[str, str] = {}
    for code in sorted(set(stock_codes)):
        business = _stock_rows(conn, code)
        counts[code] = len(business)
        if business:
            hashes[code] = business_hash(
                [{key: row[key] for key in _HASH_COLUMNS} for row in business]
            )
        rows.extend([[row[column] for column in _COLUMNS] for row in business])
    payload = {
        "schema_version": 1,
        "created_at": datetime.now(_UTC).isoformat(timespec="seconds"),
        "run_id": run_id,
        "columns": list(_COLUMNS),
        "rows": rows,
        "counts": counts,
        "hashes": hashes,
        "total_rows": len(rows),
    }
    raw = (json.dumps(payload, ensure_ascii=False, default=_json_default) + "\n").encode("utf-8")
    _atomic_write(target, gzip.compress(raw, mtime=0))
    return {
        "status": "ok",
        "path": str(target),
        "stocks": len(counts),
        "rows": len(rows),
        "hashes": hashes,
    }


def _read_backup(path: str | Path) -> dict:
    target = Path(path)
    if target.suffix != ".gz":
        target = target.with_suffix(".json.gz")
    payload = json.loads(gzip.decompress(target.read_bytes()).decode("utf-8"))
    if payload.get("schema_version") != 1:
        raise ValueError("备份 schema_version 不兼容")
    if list(payload.get("columns") or []) != list(_COLUMNS):
        raise ValueError("备份列与当前 stock_daily_qfq 不一致")
    return payload


def _verify(conn, payload: dict) -> dict:
    failures = []
    for code, expected in (payload.get("counts") or {}).items():
        actual = _stock_rows(conn, code)
        actual_hash = (
            business_hash(
                [{key: row[key] for key in _HASH_COLUMNS} for row in actual]
            )
            if actual
            else None
        )
        expected_hash = (payload.get("hashes") or {}).get(code)
        if len(actual) != expected or actual_hash != expected_hash:
            failures.append({
                "stock_code": code,
                "expected_rows": expected,
                "actual_rows": len(actual),
                "expected_hash": expected_hash,
                "actual_hash": actual_hash,
            })
    return {"ok": not failures, "failures": failures}


def restore_qfq(
    conn,
    path: str | Path,
    *,
    dry_run: bool = False,
) -> dict:
    """按备份整体恢复受影响股票；恢复后核验行数与业务哈希。"""
    payload = _read_backup(path)
    codes = sorted((payload.get("counts") or {}).keys())
    if dry_run:
        return {
            "status": "ok",
            "dry_run": True,
            "stocks": len(codes),
            "rows": payload.get("total_rows", 0),
            "verification": _verify(conn, payload),
        }
    try:
        with conn:
            with conn.cursor() as cur:
                if codes:
                    cur.execute(
                        "DELETE FROM stock_daily_qfq WHERE stock_code = ANY(%s)",
                        (codes,),
                    )
                if payload["rows"]:
                    execute_values(
                        cur,
                        f"INSERT INTO stock_daily_qfq ({', '.join(_COLUMNS)}) VALUES %s",
                        payload["rows"],
                    )
            verification = _verify(conn, payload)
            if not verification["ok"]:
                raise ValueError(
                    "恢复核验失败: "
                    + json.dumps(verification["failures"][:3], ensure_ascii=False)
                )
    except Exception:
        conn.rollback()
        raise
    return {
        "status": "ok",
        "path": str(Path(path)),
        "stocks": len(codes),
        "rows": payload.get("total_rows", 0),
        "verification": verification,
    }
