"""PG 只读快照导出（#462 D0）：交易日历、指数日线、申万行业分类/元数据（及经批准的外部源 retired raw 表）。

纪律：
- `default_transaction_read_only=on` + `REPEATABLE READ` 只读事务 + 显式 `statement_timeout`。
- 只读 SELECT，绝不写 PG 业务表、不改 schema；`trade_calendar` 由声明指数的 `index_daily` 去重交易日推导。
- 外部源 retired 表仅允许 `public.stock_daily_raw`（严禁使用脏表 `q.stock_daily`），且必须显式
  `approve_raw_source=True`（CLI `--approve-raw-source`）才连接外部 DSN。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg2

from .common import (
    STAGING_MANIFEST_SCHEMA,
    FactorStagingError,
    atomic_write_json,
    mask_secret,
    sha256_file,
    to_iso_date,
    to_ymd,
    write_parquet_rows,
)

DEFAULT_INDEX_CODES = ("000905", "000300")


def connect_readonly(dsn: str, *, statement_timeout_ms: int = 120000) -> psycopg2.extensions.connection:
    """建立强制只读、可重复读事务连接（PG 层拒绝 INSERT/DDL）。"""
    ms = int(statement_timeout_ms)
    if ms < 1000 or ms > 3_600_000:
        raise ValueError(f"statement_timeout_ms 超出合理范围 [1000, 3600000]: {ms}")
    conn = psycopg2.connect(dsn, options="-c default_transaction_read_only=on")
    try:
        conn.set_session(isolation_level="REPEATABLE READ", readonly=True, autocommit=False)
        with conn.cursor() as cur:
            # 注意：PostgreSQL 的 SET LOCAL 不支持 %s 参数绑定，ms 已强转 int 并限界
            cur.execute(f"SET LOCAL statement_timeout = {ms}")
            cur.execute("SHOW transaction_read_only")
            row = cur.fetchone()
            assert row is not None
            val = str(row[0]).lower()
            if val not in ("on", "true", "1"):
                raise FactorStagingError(f"PG 连接未处于 transaction_read_only=on（实际 {val}）")
        return conn
    except Exception:
        conn.close()
        raise


def _export_table(
    conn: Any,
    *,
    out: Path,
    kind: str,
    sql: str,
    params: Sequence[Any],
    transform: Any,
    columns: Sequence[str],
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(sql, tuple(params))
        raw_rows = cur.fetchall()
    rows = [transform(r) for r in raw_rows]
    rel = f"{kind}/{kind}.parquet"
    n, cols = write_parquet_rows(out / rel, rows, columns=list(columns))
    fp = out / rel
    return {"path": rel, "kind": kind, "rows": n, "sha256": sha256_file(fp), "columns": cols}


def export_pg_snapshot(
    *,
    dsn: str,
    out_dir: str | Path,
    index_codes: Sequence[str] = DEFAULT_INDEX_CODES,
    calendar_index_code: str = "000905",
    start_date: str | None = None,
    end_date: str | None = None,
    statement_timeout_ms: int = 120000,
    raw_source_dsn: str | None = None,
    approve_raw_source: bool = False,
) -> dict[str, Any]:
    if raw_source_dsn and not approve_raw_source:
        raise ValueError("指定 raw_source_dsn 导出外部源 retired stock_daily_raw 前必须显式 approve_raw_source=True（--approve-raw-source）")
    if not dsn:
        raise ValueError("缺少 PG 只读导出 DSN（--dsn 或 PG_DSN）")

    codes = [str(c).strip().split(".")[-1] for c in index_codes if str(c).strip()]
    if not codes:
        raise ValueError("index_codes 不能为空")
    cal_code = str(calendar_index_code).strip().split(".")[-1]
    sd_ymd = to_ymd(start_date) if start_date else None
    ed_ymd = to_ymd(end_date) if end_date else None

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    files: list[dict[str, Any]] = []

    conn = connect_readonly(dsn, statement_timeout_ms=statement_timeout_ms)
    try:
        where = " WHERE index_code = ANY(%s)"
        params: list[Any] = [codes]
        if sd_ymd:
            where += " AND trade_date >= %s"
            params.append(sd_ymd)
        if ed_ymd:
            where += " AND trade_date <= %s"
            params.append(ed_ymd)

        def _idx_row(r: tuple[Any, ...]) -> dict[str, Any]:
            return {
                "index_code": str(r[0]), "trade_date": to_iso_date(r[1]),
                "open": r[2], "high": r[3], "low": r[4], "close": r[5],
                "volume": r[6], "amount": r[7], "source": r[8],
            }

        files.append(_export_table(
            conn, out=out, kind="index_daily",
            sql="SELECT index_code, trade_date, open, high, low, close, volume, amount, source FROM public.index_daily" + where + " ORDER BY index_code, trade_date",
            params=params, transform=_idx_row,
            columns=["index_code", "trade_date", "open", "high", "low", "close", "volume", "amount", "source"],
        ))

        cal_where = " WHERE index_code = %s"
        cal_params: list[Any] = [cal_code]
        if sd_ymd:
            cal_where += " AND trade_date >= %s"
            cal_params.append(sd_ymd)
        if ed_ymd:
            cal_where += " AND trade_date <= %s"
            cal_params.append(ed_ymd)
        files.append(_export_table(
            conn, out=out, kind="trade_calendar",
            sql="SELECT DISTINCT trade_date FROM public.index_daily" + cal_where + " ORDER BY trade_date",
            params=cal_params, transform=lambda r: {"trade_date": to_iso_date(r[0]), "is_open": 1},
            columns=["trade_date", "is_open"],
        ))

        files.append(_export_table(
            conn, out=out, kind="sw_industry_class",
            sql="SELECT stock_code, board_code, effective_date, source_system FROM public.sw_industry_class WHERE source_system = 'sw' ORDER BY stock_code, effective_date, board_code",
            params=(),
            transform=lambda r: {"stock_code": str(r[0]), "board_code": str(r[1]).strip(), "effective_date": to_iso_date(r[2]), "in_date": to_iso_date(r[2]), "source_system": str(r[3])},
            columns=["stock_code", "board_code", "effective_date", "in_date", "source_system"],
        ))

        files.append(_export_table(
            conn, out=out, kind="sw_industry_meta",
            sql="SELECT industry_code, name, level FROM public.sw_industry_meta ORDER BY industry_code",
            params=(),
            transform=lambda r: {"industry_code": str(r[0]).strip(), "board_code": str(r[0]).strip(), "name": str(r[1]), "level": int(r[2]) if r[2] is not None else None},
            columns=["industry_code", "board_code", "name", "level"],
        ))
        conn.rollback()
    finally:
        conn.close()

    if raw_source_dsn:
        raw_conn = connect_readonly(raw_source_dsn, statement_timeout_ms=statement_timeout_ms)
        try:
            rwhere = ""
            rparams: list[Any] = []
            if sd_ymd or ed_ymd:
                conds = []
                if sd_ymd:
                    conds.append("trade_date >= %s")
                    rparams.append(sd_ymd)
                if ed_ymd:
                    conds.append("trade_date <= %s")
                    rparams.append(ed_ymd)
                rwhere = " WHERE " + " AND ".join(conds)
            # 固定读取 public.stock_daily_raw（绝不用 q.stock_daily / 脏 stock_daily）
            files.append(_export_table(
                raw_conn, out=out, kind="raw",
                sql="SELECT stock_code, trade_date, open, high, low, close, preclose, volume, amount, tradestatus FROM public.stock_daily_raw" + rwhere + " ORDER BY stock_code, trade_date",
                params=rparams,
                transform=lambda r: {
                    "stock_code": str(r[0]), "trade_date": to_iso_date(r[1]),
                    "open": r[2], "high": r[3], "low": r[4], "close": r[5],
                    "preclose": r[6], "volume": r[7], "amount": r[8], "tradestatus": r[9],
                },
                columns=["stock_code", "trade_date", "open", "high", "low", "close", "preclose", "volume", "amount", "tradestatus"],
            ))
            raw_conn.rollback()
        finally:
            raw_conn.close()
        # 重命名 rel 以标明 retired 来源（仍放在 raw/ 目录下由 freeze 指定目标 rel）
        raw_file = out / "raw" / "stock_daily_raw.parquet"
        (out / "raw" / "raw.parquet").rename(raw_file)
        for f in files:
            if f["kind"] == "raw":
                f["path"] = "raw/stock_daily_raw.parquet"
                f["sha256"] = sha256_file(raw_file)

    manifest = {
        "schema_version": STAGING_MANIFEST_SCHEMA,
        "producer": "export-pg-snapshot",
        "created_at": datetime.now().isoformat(),
        "ok": True,
        "read_only_verified": True,
        "transaction_isolation": "REPEATABLE READ",
        "statement_timeout_ms": int(statement_timeout_ms),
        "dsn_redacted": mask_secret(dsn, None),
        "index_codes": codes,
        "calendar_index_code": cal_code,
        "amount_unit": "wan",  # 库内金额统一万元
        "volume_unit": "shares",
        "files": sorted(files, key=lambda f: f["path"]),
    }
    atomic_write_json(out / "manifest.json", manifest)
    return {"ok": True, "out_dir": str(out), "files": len(files), "total_rows": sum(f["rows"] for f in files)}
