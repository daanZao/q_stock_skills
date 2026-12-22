"""qfq 表的逻辑备份/恢复（issue #211；#367 扩到 60 分钟线/周线）。

环境没有 `pg_dump`，因此备份是可重复的业务行快照：gzip JSON（列名 + 行值 +
每票业务哈希 + 计数），恢复时按股票整体替换并核验行数与哈希。

- 日线 `stock_daily_qfq`：既有 `backup_qfq` / `restore_qfq` schema_version 1
  口径一字不变（默认 `d`）。
- 60 分钟线（#367）：`backup_frequency(..., frequency="60")` 写出
  schema_version 2 工件，同时覆盖 `stock_minute60_raw` 与 `stock_minute60_qfq`
  两张表（按股票整体替换 + 行数/哈希核验）；`qfq-backfill --frequency 60
  --backup-dir` 走此路径，不再用日线备份冒充 60 分钟备份。
- 周线（#367）：`frequency="w"` 覆盖 `stock_weekly_qfq`（单票
  `qfq-refresh --frequency w --code` 写前备份走此路径）。全市场周线批量
  `--all-market` 不在本模块做逐表快照备份（避免 260 万行 JSON 物化），
  写前备份用 `restore-backup`（pg_dump 全库，已覆盖 35 张现役表）并在入口
  显式拒绝 `--backup-dir`（`backup_unsupported`）。
- `restore_qfq` 按 `schema_version` 自动分派（1=日线，2=多频率），恢复后
  核验行数与逐票哈希，失败回滚。

生产写入前由 `qfq-backfill --backup-dir` / `qfq-refresh --frequency w --code
--backup-dir` 调用；测试演练只在小样本上验证。
"""

from __future__ import annotations

import gzip
import hashlib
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
# 非日线频率表清单（#367）。列集与 DDL 业务列同构（排除 created_at/updated_at，
# 恢复时由库默认补当前时间，与日线逻辑备份口径一致）。
_FREQUENCY_TABLES: dict[str, tuple[dict, ...]] = {
    "60": (
        {
            "table": "stock_minute60_raw",
            "columns": (
                "stock_code", "trade_date", "bar_time", "open", "high", "low",
                "close", "preclose", "volume", "amount", "turnover_rate",
                "change_percent", "tradestatus", "is_st", "source",
            ),
            "order": ("stock_code", "trade_date", "bar_time"),
        },
        {
            "table": "stock_minute60_qfq",
            "columns": (
                "stock_code", "trade_date", "bar_time", "open", "high", "low",
                "close", "preclose", "volume", "amount", "adjustflag",
                "turnover_rate", "change_percent", "tradestatus", "is_st",
                "source", "value_origin", "qfq_anchor_date",
                "adjustment_status",
            ),
            "order": ("stock_code", "trade_date", "bar_time"),
        },
    ),
    "w": (
        {
            "table": "stock_weekly_qfq",
            "columns": _COLUMNS,
            "order": ("stock_code", "trade_date"),
        },
    ),
}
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


def _canon_value(value):
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, float):
        return repr(value)
    return str(value)


def _rows_hash(
    rows: list[dict], columns: tuple[str, ...], order: tuple[str, ...]
) -> str:
    ordered = sorted(rows, key=lambda row: tuple(str(row[key]) for key in order))
    payload = [[_canon_value(row[column]) for column in columns] for row in ordered]
    encoded = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _table_stock_rows(
    conn, table: str, columns: tuple[str, ...], order: tuple[str, ...],
    stock_code: str,
) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {', '.join(columns)} FROM {table}"
            f" WHERE stock_code=%s ORDER BY {', '.join(order)}",
            (stock_code,),
        )
        return [dict(zip(columns, row, strict=True)) for row in cur.fetchall()]


def backup_frequency(
    conn,
    path: str | Path,
    *,
    frequency: str,
    stock_codes: list[str] | None = None,
    run_id: str | None = None,
) -> dict:
    """按频率备份 qfq 族业务行（d=既有日线 schema 1；60/w=schema 2 多表）。"""
    if frequency == "d":
        return backup_qfq(conn, path, stock_codes=stock_codes, run_id=run_id)
    specs = _FREQUENCY_TABLES.get(frequency)
    if specs is None:
        raise ValueError(f"不支持的备份 frequency: {frequency!r}（允许 d/w/60）")
    target = Path(path)
    if target.suffix != ".gz":
        target = target.with_suffix(".json.gz")
    requested = (
        sorted({str(code) for code in stock_codes})
        if stock_codes is not None else None
    )
    tables_payload: dict[str, dict] = {}
    total_rows = 0
    seen_codes: set[str] = set()
    for spec in specs:
        table = spec["table"]
        columns = spec["columns"]
        order = spec["order"]
        codes = requested
        if codes is None:
            with conn.cursor() as cur:
                cur.execute(f"SELECT DISTINCT stock_code FROM {table} ORDER BY stock_code")
                codes = [row[0] for row in cur.fetchall()]
        rows_out: list[list] = []
        counts: dict[str, int] = {}
        hashes: dict[str, str] = {}
        for code in codes:
            rows = _table_stock_rows(conn, table, columns, order, code)
            counts[code] = len(rows)
            if rows:
                hashes[code] = _rows_hash(rows, columns, order)
                rows_out.extend([[row[column] for column in columns] for row in rows])
            seen_codes.add(code)
        tables_payload[table] = {
            "columns": list(columns),
            "order_by": list(order),
            "rows": rows_out,
            "counts": counts,
            "hashes": hashes,
            "row_count": len(rows_out),
        }
        total_rows += len(rows_out)
    payload = {
        "schema_version": 2,
        "frequency": frequency,
        "created_at": datetime.now(_UTC).isoformat(timespec="seconds"),
        "run_id": run_id,
        "tables": tables_payload,
        "total_rows": total_rows,
        "stocks": len(seen_codes),
    }
    raw = (json.dumps(payload, ensure_ascii=False, default=_json_default) + "\n").encode("utf-8")
    _atomic_write(target, gzip.compress(raw, mtime=0))
    return {
        "status": "ok",
        "path": str(target),
        "frequency": frequency,
        "stocks": len(seen_codes),
        "rows": total_rows,
        "tables": {table: item["row_count"] for table, item in tables_payload.items()},
        "hashes": {
            table: item["hashes"] for table, item in tables_payload.items()
        },
    }


def _read_frequency_backup(path: str | Path) -> dict:
    target = Path(path)
    if target.suffix != ".gz":
        target = target.with_suffix(".json.gz")
    payload = json.loads(gzip.decompress(target.read_bytes()).decode("utf-8"))
    if payload.get("schema_version") != 2:
        raise ValueError("备份 schema_version 不兼容")
    frequency = payload.get("frequency")
    specs = _FREQUENCY_TABLES.get(str(frequency))
    if specs is None:
        raise ValueError(f"备份 frequency 不兼容: {frequency!r}")
    tables = payload.get("tables")
    expected_tables = {spec["table"] for spec in specs}
    if not isinstance(tables, dict) or set(tables) != expected_tables:
        raise ValueError(f"备份表集合与 frequency={frequency} 不一致")
    for spec in specs:
        item = tables[spec["table"]]
        if list(item.get("columns") or []) != list(spec["columns"]):
            raise ValueError(f"备份列与当前 {spec['table']} 不一致")
        if list(item.get("order_by") or []) != list(spec["order"]):
            raise ValueError(f"备份排序键与当前 {spec['table']} 不一致")
    return payload


def _verify_frequency_payload(conn, payload: dict) -> dict:
    frequency = payload["frequency"]
    specs = _FREQUENCY_TABLES[frequency]
    failures: list[dict] = []
    per_table: dict[str, dict] = {}
    for spec in specs:
        table = spec["table"]
        item = payload["tables"][table]
        table_failures: list[dict] = []
        for code, expected in (item.get("counts") or {}).items():
            actual = _table_stock_rows(
                conn, table, spec["columns"], spec["order"], code
            )
            actual_hash = (
                _rows_hash(actual, spec["columns"], spec["order"])
                if actual else None
            )
            expected_hash = (item.get("hashes") or {}).get(code)
            if len(actual) != expected or actual_hash != expected_hash:
                table_failures.append({
                    "table": table,
                    "stock_code": code,
                    "expected_rows": expected,
                    "actual_rows": len(actual),
                    "expected_hash": expected_hash,
                    "actual_hash": actual_hash,
                })
        failures.extend(table_failures)
        per_table[table] = {"ok": not table_failures, "failures": table_failures}
    return {"ok": not failures, "tables": per_table, "failures": failures}


def _restore_frequency_payload(
    conn, path: str | Path, payload: dict, *, dry_run: bool = False
) -> dict:
    frequency = payload["frequency"]
    specs = _FREQUENCY_TABLES[frequency]
    tables = payload["tables"]
    codes_by_table = {
        spec["table"]: sorted((tables[spec["table"]].get("counts") or {}).keys())
        for spec in specs
    }
    if dry_run:
        verification = _verify_frequency_payload(conn, payload)
        return {
            "status": "ok",
            "dry_run": True,
            "frequency": frequency,
            "stocks": payload.get("stocks", 0),
            "rows": payload.get("total_rows", 0),
            "verification": verification,
        }
    try:
        with conn:
            with conn.cursor() as cur:
                for spec in specs:
                    table = spec["table"]
                    codes = codes_by_table[table]
                    if codes:
                        cur.execute(
                            f"DELETE FROM {table} WHERE stock_code = ANY(%s)",
                            (codes,),
                        )
                    rows = tables[table].get("rows") or []
                    if rows:
                        execute_values(
                            cur,
                            f"INSERT INTO {table} ({', '.join(spec['columns'])})"
                            " VALUES %s",
                            rows,
                        )
            verification = _verify_frequency_payload(conn, payload)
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
        "frequency": frequency,
        "path": str(Path(path)),
        "stocks": payload.get("stocks", 0),
        "rows": payload.get("total_rows", 0),
        "tables": {table: len(tables[table].get("rows") or []) for table in tables},
        "verification": verification,
    }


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
    """按备份整体恢复受影响股票；恢复后核验行数与业务哈希。

    schema_version 1 = 日线 `stock_daily_qfq`（既有口径不变）；
    schema_version 2 = 60 分钟线 / 周线多表备份（按 `frequency` 分派）。
    """
    raw_target = Path(path)
    if raw_target.suffix != ".gz":
        raw_target = raw_target.with_suffix(".json.gz")
    raw_payload = json.loads(gzip.decompress(raw_target.read_bytes()).decode("utf-8"))
    if raw_payload.get("schema_version") == 2:
        payload = _read_frequency_backup(path)
        return _restore_frequency_payload(conn, path, payload, dry_run=dry_run)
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
