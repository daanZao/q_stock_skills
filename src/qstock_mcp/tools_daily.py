"""fetch/query 能力面：raw+B 持续采集、派生查询与 legacy 兼容。

#167 的写入口由 `adjustment_pipeline` 承载：baostock 优先取 raw，逐日确认累计 B，
再重建 hfq/state；因子未知与替代源权威字段缺失均不得判 complete。legacy 查询
仍走腾讯 → 新浪 → baostock 与旧表。new 查询在新窗口内盘后自愈，盘中当日禁写。
全失败返回结构化错误与 attempted_sources，不伪造数据。

三源对拍在 `daily_parity.py`，固定 CLI 为 `qstock-scheduler daily --check`。
"""

import logging
import os
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple, Sequence, cast

from .adapters import (
    DailyAdapter,
    FetchError,
    QfqDailyAdapter,
    QfqEventAdapter,
    default_adjustment_adapters,
    default_qfq_adapters,
    default_qfq_event_adapters,
    fetch_failure_kind,
)
from .adapters._bse_codes import normalize_stock_code
from .adjustment import adjustment_window_start
from .adjustment_pipeline import ensure_adjustment_coverage
from .baostock_errors import BaostockError
from .dates import is_trading_time, resolve_range, today_str
from .db import connect
from .fetch_chain import AllSourcesFailed, aggregate_error_kind, fetch_with_fallback
from .gaps import head_tail_gaps
from .ledger import record_collection, summarize_attempted
from .output import error as _error
from .price_reader import NewPriceReader, PriceQueryError, get_price_reader
from .qfq_backfill import (
    lock_qfq_stock,
    lock_qfq_stock_session,
    unlock_qfq_stock_session,
)
from .qfq_reconcile import reconcile_qfq_event
from .qfq_refresh import run_qfq_refresh
from .repository import (
    reanchor_daily_qfq,
    replace_daily_qfq,
    select_daily,
    select_daily_qfq,
    select_daily_raw_fixed,
    select_dates,
    select_latest_qfq_trade_date,
    select_qfq_mixed_window,
    select_qfq_pending_rows,
    select_qfq_anchor_baseline,
    set_qfq_adjustment_status,
    upsert_daily,
    upsert_qfq_raw_identity,
)
from .tools_baostock import baostock_error

log = logging.getLogger(__name__)


def ensure_coverage(
    conn,
    adapters: Sequence[DailyAdapter],
    stock_code: str,
    adj: str,
    start: str,
    end: str,
    defer_dates: frozenset[str] = frozenset(),
    force: bool = False,
) -> dict:
    """补齐 [start, end] 的头尾缺口，返回 {"ok", "segments", "deferred_rows"}。

    仅承载 legacy 查询自愈；#167 新写入走 adjustment_pipeline。
    defer_dates：禁写日期集（盘中禁写防线，issue #78）——命中行不落库，
    收集进 deferred_rows 由调用方决定如何呈现。force=True 时整窗重抓。
    """
    existing = select_dates(conn, stock_code, adj, start, end)
    gaps = [(start, end)] if force else head_tail_gaps(existing, start, end)
    segments: list[dict] = []
    deferred_rows: list[dict] = []
    for seg_start, seg_end in gaps:
        try:
            result = fetch_with_fallback(adapters, stock_code, seg_start, seg_end, adj)
        except AllSourcesFailed as e:
            log.warning("分段补抓失败 %s~%s: %s", seg_start, seg_end, e)
            return {
                "ok": False,
                "failed_segment": {"start": seg_start, "end": seg_end},
                "attempted_sources": e.attempted,
                "segments": segments,
                "deferred_rows": deferred_rows,
            }
        keep = [r for r in result["rows"] if r["trade_date"] not in defer_dates]
        deferred = [r for r in result["rows"] if r["trade_date"] in defer_dates]
        n = upsert_daily(conn, stock_code, adj, keep, result["source"])
        segment = {
            "start": seg_start,
            "end": seg_end,
            "source": result["source"],
            "rows": n,
        }
        if result.get("adjust_fallback"):
            # 复权回落可见化（issue #112）：上游缺复权键按 day 数据落库
            segment["adjust_fallback"] = True
        if deferred:
            segment["deferred"] = len(deferred)
            deferred_rows.extend({**r, "source": result["source"]} for r in deferred)
        segments.append(segment)
    return {"ok": True, "segments": segments, "deferred_rows": deferred_rows}


def _ledger_daily(
    conn, start: str, end: str, segments: list[dict], started: datetime,
    section: str = "stock_daily",
) -> None:
    """日线采集落账（issue #77）：一次区间补抓一行，trade_date 记区间尾日。"""
    rows = sum(s["rows"] for s in segments)
    deferred = sum(s.get("deferred", 0) for s in segments)
    sources = ",".join(sorted({s["source"] for s in segments}))
    seg_detail = "; ".join(
        f"{s['start']}~{s['end']}:{s['source']}:{s['rows']}" for s in segments
    )
    if deferred:
        seg_detail += f"; deferred(盘中禁写)={deferred}"
    if any(s.get("adjust_fallback") for s in segments):
        seg_detail += "; 复权回落=day（上游缺复权键）"
    record_collection(
        conn,
        trade_date=end,
        section=section,
        status="ok" if rows > 0 else "empty",
        source=sources,
        rows=rows,
        error_kind=None if rows > 0 else "no_data_for_date",
        detail=f"range {start}~{end}; {seg_detail}",
        started_at=started,
    )


def _data_range(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    return {"start": rows[0]["trade_date"], "end": rows[-1]["trade_date"]}


def _mark_suspension(row: dict) -> dict:
    """停牌标注（issue #80）：tradestatus 权威优先（0 停牌/1 正常），缺失时
    启发式兜底（OHLC 全等且 volume/change_percent 为 null 即停牌占位行）。

    停牌占位行（行存在但无成交）与数据缺失行（无行）由此在数据层可区分。
    """
    ts = row.get("tradestatus")
    if ts is not None:
        row["suspended"] = ts == 0
        row["suspended_basis"] = "tradestatus"
        return row
    ohlc = (row.get("open"), row.get("high"), row.get("low"), row.get("close"))
    if (
        None not in ohlc
        and ohlc[0] == ohlc[1] == ohlc[2] == ohlc[3]
        and row.get("volume") is None
        and row.get("change_percent") is None
    ):
        row["suspended"] = True
        row["suspended_basis"] = "heuristic"
    else:
        row["suspended"] = False
        row["suspended_basis"] = None
    return row


class _Ctx(NamedTuple):
    params: dict
    start: str
    end: str
    segments: list[dict]
    rows: list[dict]
    deferred_rows: list[dict]
    snapshot: dict | None
    factor_errors: list[dict]
    coverage: str | None


_INTRADAY_NOTE = (
    "盘中时段：当日未收盘数据不落库（盘中禁写防线，issue #78），收盘后可正常补采"
)

_ADJUST_FALLBACK_NOTE = (
    "上游缺复权键，已按不复权（day）数据落库——响应无法区分"
    "“无复权事件”与“上游不提供调整序列”（ADR 0010）"
)


def _run(
    stock_code: str, days, start, end, adj, adapters, tool: str, now=None,
    force: bool = False, adjustment: bool = True, breaker=None,
):
    params = {
        "stock_code": stock_code,
        "adj": adj,
        "days": days,
        "start": start,
        "end": end,
    }
    if force:
        params["force"] = True
    try:
        start_d, end_d = resolve_range(days, start, end)
    except ValueError as e:
        return None, _error(tool, params, str(e))
    if adjustment and start_d < adjustment_window_start():
        return None, _error(
            tool,
            params,
            "raw+B 写入口仅支持 QSTOCK_ADJ_WINDOW_START 起的窗口，不从 legacy qfq 反推",
            error_kind="invalid_range",
        )
    if adapters is None:
        if adjustment:
            adapters = default_adjustment_adapters()
        else:
            from .adapters import default_daily_adapters

            adapters = default_daily_adapters()
    conn, err = connect()
    if err:
        return None, _error(tool, params, err)
    try:
        started = datetime.now(timezone.utc)
        defer = frozenset({today_str(now)}) if is_trading_time(now) else frozenset()
        if adjustment:
            cover = ensure_adjustment_coverage(
                conn, adapters, stock_code, start_d, end_d,
                defer_dates=defer, force=force, breaker=breaker,
            )
        else:
            cover = ensure_coverage(
                conn, adapters, stock_code, adj, start_d, end_d,
                defer_dates=defer, force=force,
            )
        if cover.get("stopped"):
            return None, _error(
                tool,
                params,
                "连续 3 个逻辑查询连接失败，停止本轮",
                error_kind=cover["stopped"],
                stopped=cover["stopped"],
                factor_errors=cover.get("factor_errors", []),
            )
        if cover["ok"] and cover["segments"]:
            # 采集台账（issue #77）：真实发生抓取/写库才落账；无缺口零动作不落账
            _ledger_daily(
                conn, start_d, end_d, cover["segments"], started,
                section="stock_daily_raw" if adjustment else "stock_daily",
            )
        if not cover["ok"]:
            record_collection(
                conn,
                trade_date=end_d,
                section="stock_daily_raw" if adjustment else "stock_daily",
                status="error",
                error_kind=aggregate_error_kind(cover["attempted_sources"]),
                detail=f"range {start_d}~{end_d}; "
                + (summarize_attempted(cover["attempted_sources"]) or ""),
                started_at=started,
            )
            return None, _error(
                tool,
                params,
                "分段补抓失败（各数据源错误见 attempted_sources）",
                failed_segment=cover["failed_segment"],
                attempted_sources=cover["attempted_sources"],
                healed=cover["segments"],
            )
        coverage = None
        if tool == "fetch_daily":
            read_result = NewPriceReader().query_daily(
                conn, stock_code, "none", start_d, end_d
            )
            rows = read_result["rows"]
            coverage = read_result["adjust"]["coverage"]
        else:
            rows = select_daily(conn, stock_code, adj, start_d, end_d)
    except BaostockError as exc:
        return None, baostock_error(tool, params, exc)
    finally:
        conn.close()
    return _Ctx(
        params, start_d, end_d, cover["segments"], rows, cover["deferred_rows"],
        cover.get("snapshot"), cover.get("factor_errors", []), coverage,
    ), None


def fetch_daily(
    stock_code: str,
    days: int | None = None,
    start: str | None = None,
    end: str | None = None,
    adj: str = "qfq",
    adapters: Sequence[DailyAdapter] | None = None,
    now=None,
    force: bool = False,
    breaker=None,
) -> dict:
    """抓取 raw 与累计 B 并重建派生；adj 仅为兼容保留，不选择写入口径。"""
    ctx, err = _run(
        stock_code, days, start, end, adj, adapters, "fetch_daily", now,
        force=force, breaker=breaker,
    )
    if err:
        return err
    partial = bool(ctx.factor_errors) or (
        ctx.snapshot is not None and ctx.snapshot["coverage"] == "partial"
    )
    out = {
        "status": "partial_error" if partial else "ok",
        "tool": "fetch_daily",
        "params": ctx.params,
        "range": {"start": ctx.start, "end": ctx.end},
        "data_range": _data_range(ctx.rows),
        "segments": ctx.segments,
        "rows_upserted": sum(s["rows"] for s in ctx.segments),
        "adjust": {
            "coverage": ctx.coverage or ("partial" if partial else "unknown")
        },
    }
    if ctx.deferred_rows:
        out["note"] = _INTRADAY_NOTE
        out["deferred_rows"] = len(ctx.deferred_rows)
    if any(s.get("adjust_fallback") for s in ctx.segments):
        out["note"] = (
            f"{out['note']}；{_ADJUST_FALLBACK_NOTE}"
            if out.get("note")
            else _ADJUST_FALLBACK_NOTE
        )
    if ctx.factor_errors:
        out["factor_errors"] = ctx.factor_errors
    return out


def _query_derived(reader, stock_code, days, start, end, adj, adapters, now) -> dict:
    params = {"stock_code": stock_code, "adj": adj, "days": days, "start": start, "end": end}
    try:
        start_d, end_d = resolve_range(days, start, end)
    except ValueError as e:
        return _error("query_daily", params, str(e))
    conn, err = connect()
    if err:
        return _error("query_daily", params, err)
    healed: list[dict] = []
    deferred_rows: list[dict] = []
    try:
        window_start = adjustment_window_start()
        should_heal = end_d >= window_start and start_d >= window_start
        if should_heal:
            if adapters is None:
                adapters = default_adjustment_adapters()
            started = datetime.now(timezone.utc)
            defer = frozenset({today_str(now)}) if is_trading_time(now) else frozenset()
            try:
                cover = ensure_adjustment_coverage(
                    conn, adapters, stock_code, start_d, end_d, defer_dates=defer
                )
            except BaostockError as exc:
                return baostock_error("query_daily", params, exc)
            healed = cover["segments"]
            deferred_rows = cover["deferred_rows"]
            if healed:
                _ledger_daily(
                    conn, start_d, end_d, healed, started, section="stock_daily_raw"
                )
            if not cover["ok"]:
                record_collection(
                    conn,
                    trade_date=end_d,
                    section="stock_daily_raw",
                    status="error",
                    error_kind=aggregate_error_kind(cover["attempted_sources"]),
                    detail=summarize_attempted(cover["attempted_sources"]),
                    started_at=started,
                )
                return _error(
                    "query_daily",
                    params,
                    "分段补抓失败（各数据源错误见 attempted_sources）",
                    failed_segment=cover["failed_segment"],
                    attempted_sources=cover["attempted_sources"],
                    healed=healed,
                )
        try:
            result = reader.query_daily(conn, stock_code, adj, start_d, end_d)
        except PriceQueryError as e:
            return _error("query_daily", params, str(e), error_kind=e.error_kind)
    finally:
        conn.close()
    rows = result["rows"]
    rows = rows[-days:] if days is not None else rows
    rows = [_mark_suspension(dict(row)) for row in rows]
    out = {
        "status": "ok",
        "tool": "query_daily",
        "params": params,
        "range": {"start": start_d, "end": end_d},
        "data_range": _data_range(rows),
        "count": len(rows),
        "healed": healed,
        "adjust": result["adjust"],
        "rows": rows,
    }
    if result["adjust"]["coverage"] != "complete":
        out["note"] = result.get("note", "复权数据覆盖不完整")
    if deferred_rows:
        out["note"] = (
            f"{out['note']}；{_INTRADAY_NOTE}" if out.get("note") else _INTRADAY_NOTE
        )
        out["deferred_rows"] = len(deferred_rows)
    return out


def query_daily(
    stock_code: str,
    days: int | None = None,
    start: str | None = None,
    end: str | None = None,
    adj: str = "qfq",
    adapters: Sequence[DailyAdapter] | None = None,
    now=None,
) -> dict:
    """查询个股日线：新窗口内盘后自愈写 raw+B；盘中当日行禁写。"""
    reader = get_price_reader()
    if hasattr(reader, "query_daily"):
        return _query_derived(reader, stock_code, days, start, end, adj, adapters, now)
    ctx, err = _run(
        stock_code, days, start, end, adj, adapters, "query_daily", now,
        adjustment=False,
    )
    if err:
        return err
    rows = ctx.rows
    if ctx.deferred_rows:
        seen = {r["trade_date"] for r in rows}
        rows = sorted(
            rows + [r for r in ctx.deferred_rows if r["trade_date"] not in seen],
            key=lambda r: r["trade_date"],
        )
    rows = rows[-days:] if days is not None else rows
    rows = [_mark_suspension(dict(r)) for r in rows]
    for row in rows:
        row["price_basis"] = "legacy_qfq" if adj == "qfq" else ("raw" if adj == "none" else adj)
    out = {
        "status": "ok",
        "tool": "query_daily",
        "params": ctx.params,
        "range": {"start": ctx.start, "end": ctx.end},
        "data_range": _data_range(rows),
        "count": len(rows),
        "healed": ctx.segments,
        "adjust": {
            "anchor": rows[-1]["trade_date"] if rows else None,
            "events": [],
            "coverage": "partial",
        },
        "rows": rows,
        "note": "legacy 价格口径未接入新复权覆盖核验",
    }
    if ctx.deferred_rows:
        out["note"] += "；" + _INTRADAY_NOTE + "；响应中当日行为盘中未收盘数据"
    return out


def initialize_daily_qfq(
    stock_code: str,
    start: str,
    end: str,
    adapters: Sequence[QfqDailyAdapter] | None = None,
) -> dict:
    params = {"stock_code": stock_code, "start": start, "end": end}
    try:
        start_d, end_d = resolve_range(None, start, end)
    except ValueError as exc:
        return _error("initialize_daily_qfq", params, str(exc))
    adapter = (adapters if adapters is not None else default_qfq_adapters())[0]
    if adapter.name != "baostock":
        return _error(
            "initialize_daily_qfq", params, "qfq 初始化仅支持 baostock",
            error_kind="unsupported",
        )
    conn, err = connect()
    if err:
        return _error("initialize_daily_qfq", params, err)
    started = datetime.now(timezone.utc)

    def ledger(status: str, rows: int, error_kind: str | None, detail: str) -> None:
        record_collection(
            conn,
            trade_date=end_d,
            section="stock_daily_qfq",
            status=status,
            source=adapter.name,
            rows=rows,
            error_kind=error_kind,
            detail=f"initialize {start_d}~{end_d}; {detail}",
            started_at=started,
        )

    try:
        try:
            staged = list(adapter.fetch_qfq_daily(stock_code, start_d, end_d))
        except BaostockError as exc:
            ledger("error", 0, exc.kind, str(exc))
            return baostock_error("initialize_daily_qfq", params, exc)
        except FetchError as exc:
            kind = (
                "upstream_unreachable"
                if fetch_failure_kind(exc) == "connection"
                else "fetch_failed"
            )
            ledger("error", 0, kind, str(exc))
            return _error("initialize_daily_qfq", params, str(exc), error_kind=kind)
        except Exception as exc:
            ledger("error", 0, "invalid_response", str(exc))
            return _error(
                "initialize_daily_qfq", params, str(exc), error_kind="invalid_response"
            )
        if not staged:
            ledger("empty", 0, "no_data_for_date", "上游正常响应但无 qfq 行")
            return {
                "status": "ok",
                "tool": "initialize_daily_qfq",
                "params": params,
                "range": {"start": start_d, "end": end_d},
                "data_range": None,
                "rows_upserted": 0,
                "empty_kind": "no_data_for_date",
                "note": "上游正常响应但该窗口无 qfq 数据；未建立或覆盖初始化版本",
            }
        seen = set()
        normalized = []
        for row in staged:
            day = str(row.get("trade_date") or "")
            if (
                row.get("stock_code") != stock_code
                or not start_d <= day <= end_d
                or row.get("adjustflag") != 2
                or day in seen
            ):
                ledger("error", 0, "invalid_response", f"股票/日期/adjustflag/重复键校验失败: {day}")
                return _error(
                    "initialize_daily_qfq", params, "上游 qfq 响应未通过完整性校验",
                    error_kind="invalid_response",
                )
            seen.add(day)
            normalized.append(row)
        normalized.sort(key=lambda row: row["trade_date"])
        try:
            count = replace_daily_qfq(
                conn, stock_code, start_d, end_d, normalized, adapter.name
            )
        except Exception as exc:
            kind = (
                "invalid_response"
                if isinstance(exc, (ValueError, ArithmeticError))
                else "write_failed"
            )
            ledger("error", 0, kind, f"{type(exc).__name__}: {exc}")
            return _error(
                "initialize_daily_qfq", params, f"qfq 初始化写库失败: {exc}",
                error_kind=kind,
            )
        ledger("ok", count, None, "完整单票响应已提交")
    finally:
        conn.close()
    return {
        "status": "ok",
        "tool": "initialize_daily_qfq",
        "params": params,
        "range": {"start": start_d, "end": end_d},
        "data_range": {
            "start": normalized[0]["trade_date"],
            "end": normalized[-1]["trade_date"],
        },
        "rows_upserted": count,
    }


def _qfq_event_factor(
    history: list[dict], stock_code: str, trade_date: str
) -> tuple[Decimal, Decimal]:
    by_date = {}
    for row in history:
        if row.get("stock_code") != stock_code:
            continue
        day = str(row.get("ex_date") or "")
        if not day or day > trade_date:
            raise ValueError(f"单票因子日期超出请求窗口: {day}")
        fore = Decimal(str(row.get("foreAdjustFactor")))
        if fore <= 0:
            raise ValueError(f"foreAdjustFactor 必须为正数: {fore}")
        by_date[day] = fore
    if trade_date not in by_date:
        raise ValueError(f"单票因子历史缺少事件日 {trade_date}")
    fore_cur = by_date[trade_date]
    previous_dates = [day for day in by_date if day < trade_date]
    fore_prev = by_date[max(previous_dates)] if previous_dates else Decimal(1)
    return fore_cur, fore_prev / fore_cur


def _update_qfq_pending(
    conn, stock_code: str, updates: Sequence[tuple[str, str | None]]
) -> None:
    with conn:
        with conn.cursor() as cur:
            lock_qfq_stock(cur, stock_code)
            for event_day, status in updates:
                set_qfq_adjustment_status(cur, stock_code, event_day, status)


def _apply_qfq_event(
    conn, stock_code: str, event_day: str, event_values: tuple[Decimal, Decimal],
    source: str, apply_price: bool = True,
) -> tuple[bool, int]:
    with conn:
        with conn.cursor() as cur:
            lock_qfq_stock(cur, stock_code)
            return reanchor_daily_qfq(
                cur, stock_code, event_day, *event_values, source, apply_price
            )


def _fail_qfq_append(
    conn, *, params: dict, day: str, source: str, count: int, started: datetime,
    exc: Exception, updates: Sequence[tuple[str, str | None]], detail: str,
) -> dict:
    try:
        _update_qfq_pending(conn, params["stock_code"], updates)
    except Exception as write_exc:
        return _error(
            "append_daily_qfq", params, f"qfq pending 状态写入失败: {write_exc}",
            error_kind="write_failed",
        )
    if isinstance(exc, BaostockError):
        out = baostock_error("append_daily_qfq", params, exc)
        kind = out.get("error_kind")
    elif isinstance(exc, FetchError):
        kind = (
            "upstream_unreachable"
            if fetch_failure_kind(exc) == "connection"
            else "fetch_failed"
        )
        out = _error("append_daily_qfq", params, str(exc), error_kind=kind)
    elif isinstance(exc, (ValueError, ArithmeticError)):
        kind = "invalid_response"
        out = _error(
            "append_daily_qfq", params, f"单票 fore 因子无效: {exc}", error_kind=kind
        )
    else:
        kind = "write_failed"
        out = _error(
            "append_daily_qfq", params, f"qfq 重锚写库失败: {exc}", error_kind=kind
        )
    out["rows_upserted"] = count
    record_collection(
        conn,
        trade_date=day,
        section="stock_daily_qfq",
        status="error",
        source=source,
        rows=count,
        error_kind=kind,
        detail=f"{detail}: {exc}",
        started_at=started,
    )
    return out


def _append_daily_qfq_once(
    stock_code: str,
    trade_date: str,
    adapters: Sequence[QfqEventAdapter] | None = None,
) -> dict:
    params = {"stock_code": stock_code, "trade_date": trade_date}
    try:
        day = resolve_range(None, trade_date, trade_date)[0]
    except ValueError as exc:
        return _error("append_daily_qfq", params, str(exc))
    adapter = (adapters if adapters is not None else default_qfq_event_adapters())[0]
    if adapter.name != "baostock":
        return _error(
            "append_daily_qfq", params, "qfq 每日追加仅支持 baostock",
            error_kind="unsupported",
        )
    conn, err = connect()
    if err:
        return _error("append_daily_qfq", params, err)
    started = datetime.now(timezone.utc)
    try:
        lock_qfq_stock_session(conn, stock_code)
    except Exception as exc:
        conn.close()
        return _error(
            "append_daily_qfq", params, f"qfq 每股会话锁获取失败: {exc}",
            error_kind="write_failed",
        )
    try:
        baseline_anchor, baseline_created_day = select_qfq_anchor_baseline(
            conn, stock_code
        )
        try:
            with conn:
                with conn.cursor() as cur:
                    lock_qfq_stock(cur, stock_code)
                    pending_rows = select_qfq_pending_rows(conn, stock_code)
                    count = upsert_qfq_raw_identity(cur, stock_code, day)
        except Exception as exc:
            return _error(
                "append_daily_qfq", params, f"qfq 每日追加失败: {exc}",
                error_kind=(
                    "invalid_response"
                    if isinstance(exc, (ValueError, ArithmeticError))
                    else "write_failed"
                ),
            )

        pending_by_date = {row["event_date"]: row["reason"] for row in pending_rows}
        current_pending = pending_by_date.get(day)
        current_event = current_pending == "reanchor_pending"
        if current_pending != "reanchor_pending":
            try:
                events = list(adapter.fetch_qfq_daily_events(day))
            except (BaostockError, FetchError) as exc:
                return _fail_qfq_append(
                    conn, params=params, day=day, source=adapter.name, count=count,
                    started=started, exc=exc,
                    updates=[(day, "factor_unverified")],
                    detail="全日除权事件集获取失败，保留 factor_unverified",
                )
            current_event = any(
                row.get("stock_code") == stock_code and row.get("ex_date") == day
                for row in events
            )

        work = [
            (pending_day, reason)
            for pending_day, reason in sorted(pending_by_date.items())
            if pending_day <= day
        ]
        if day not in pending_by_date:
            work.append((day, None))
        current_status_after_failure = "reanchor_pending" if current_event else None
        prepared: dict[str, dict[str, Any]] = {}
        recovery = None
        unverified = None
        for event_day, reason in work:
            failed_status = reason or current_status_after_failure or "factor_unverified"
            try:
                has_event = current_event if event_day == day else True
                if reason == "factor_unverified" and event_day != day:
                    pending_events = list(adapter.fetch_qfq_daily_events(event_day))
                    has_event = any(
                        row.get("stock_code") == stock_code
                        and row.get("ex_date") == event_day
                        for row in pending_events
                    )
                if not has_event:
                    prepared[event_day] = {"has_event": False}
                    continue
                mixed = select_qfq_mixed_window(
                    conn, stock_code, "00000000", event_day
                )
                if mixed is not None:
                    message = (
                        "含 adjustflag=3 且缺少提交窗口元数据，禁止事件重锚"
                        if mixed.get("window_unverified") else
                        f"窗口 {mixed['start']}~{mixed['end']} 含 adjustflag=3，禁止事件重锚"
                    )
                    return _error(
                        "append_daily_qfq", params, message,
                        error_kind="mixed_adjustflag", rows_upserted=count,
                        event_applied=False, reanchored_rows=0,
                        mixed_window=mixed,
                    )
                failed_status = "reanchor_pending"
                history = list(
                    adapter.fetch_qfq_factor_history(stock_code, "19900101", event_day)
                )
                values = _qfq_event_factor(history, stock_code, event_day)
                apply_price = not (
                    baseline_anchor is not None and event_day <= baseline_anchor
                )
                event_reconciliation = None
                if (
                    baseline_anchor is not None
                    and baseline_created_day is not None
                    and baseline_anchor < event_day <= baseline_created_day
                ):
                    event_reconciliation = reconcile_qfq_event(
                        stock_code, event_day, adapters=[adapter],
                        factor_history=history,
                        required_sample_dates=(baseline_anchor, day),
                    )
                    apply_price = False
                    if event_reconciliation["status"] == "unverified" and unverified is None:
                        unverified = event_reconciliation
                    if event_reconciliation["status"] == "mismatch" and recovery is None:
                        recovery = {
                            "event_day": event_day,
                            "verification_day": day,
                            "baseline_anchor": baseline_anchor,
                            "reason": event_reconciliation["status"],
                            "factor_history": history,
                            "reconciliation": event_reconciliation,
                        }
                prepared[event_day] = {
                    "has_event": True,
                    "history": history,
                    "values": values,
                    "apply_price": apply_price,
                    "reconciliation": event_reconciliation,
                }
            except Exception as exc:
                updates = [(event_day, failed_status)]
                if event_day != day:
                    updates.append((day, current_status_after_failure))
                return _fail_qfq_append(
                    conn, params=params, day=day, source=adapter.name, count=count,
                    started=started, exc=exc, updates=updates,
                    detail=f"候选事件预检于 {event_day} 失败，后续事件停止",
                )

        if recovery is not None:
            recovery["events"] = [
                {
                    "event_day": event_day,
                    "values": step["values"],
                }
                for event_day, step in prepared.items()
                if step["has_event"]
            ]
            return {
                "status": "ok",
                "tool": "append_daily_qfq",
                "params": params,
                "rows_upserted": count,
                "event_applied": False,
                "reanchored_rows": 0,
                "reconciliation": recovery["reconciliation"],
                "recovery_required": recovery,
            }

        if recovery is None and unverified is not None:
            event_day = unverified["event_date"]
            _update_qfq_pending(conn, stock_code, [(event_day, "reanchor_pending")])
            return {
                "status": "error",
                "tool": "append_daily_qfq",
                "params": params,
                "rows_upserted": count,
                "event_applied": False,
                "reanchored_rows": 0,
                "error_kind": "reconciliation_unverified",
                "error": "候选事件对账未完成，保留 reanchor_pending",
                "reconciliation": unverified,
            }

        event_applied = False
        event_processed = False
        reanchored_rows = 0
        event_values = None
        reconciliation = None
        current_finished = False
        for event_day, reason in work:
            failed_status = reason or current_status_after_failure or "factor_unverified"
            try:
                step = prepared[event_day]
                if not step["has_event"]:
                    _update_qfq_pending(conn, stock_code, [(event_day, None)])
                    if event_day == day:
                        current_finished = True
                    continue
                failed_status = "reanchor_pending"
                history = step["history"]
                values = step["values"]
                apply_price = step["apply_price"]
                if event_day == day and step["reconciliation"] is not None:
                    reconciliation = step["reconciliation"]
                applied, changed = _apply_qfq_event(
                    conn, stock_code, event_day, values, adapter.name, apply_price
                )
                if applied and apply_price:
                    try:
                        reconciliation = reconcile_qfq_event(
                            stock_code, event_day, adapters=[adapter],
                            factor_history=history,
                        )
                    except Exception as exc:  # 对账故障不得回滚已提交事件或当日新行
                        reconciliation = {
                            "status": "unverified",
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                baseline_anchor = event_day
                if event_day == day:
                    event_applied = applied and apply_price
                    event_processed = applied
                    reanchored_rows = changed
                    event_values = values
                    current_finished = True
            except Exception as exc:
                updates = [(event_day, failed_status)]
                if event_day != day and not current_finished:
                    updates.append((day, current_status_after_failure))
                return _fail_qfq_append(
                    conn, params=params, day=day, source=adapter.name, count=count,
                    started=started, exc=exc, updates=updates,
                    detail=f"pending 补偿于 {event_day} 失败，后续事件停止",
                )
        record_collection(
            conn,
            trade_date=day,
            section="stock_daily_qfq",
            status="ok" if count else "empty",
            source=adapter.name,
            rows=count,
            error_kind=None if count else "no_data_for_date",
            detail=f"append raw_identity {day}",
            started_at=started,
        )
    finally:
        try:
            conn.rollback()
            unlock_qfq_stock_session(conn, stock_code)
        except Exception as exc:
            log.warning("qfq 每股会话锁显式释放失败，连接关闭将兜底: %s", exc)
        finally:
            conn.close()
    return {
        "status": "ok",
        "tool": "append_daily_qfq",
        "params": params,
        "rows_upserted": count,
        "event_applied": event_applied,
        "event_processed": event_processed,
        "reanchored_rows": reanchored_rows,
        **(
            {"event_factor": format(event_values[1].normalize(), "f")}
            if event_values is not None else {}
        ),
        **({} if count else {"empty_kind": "no_data_for_date"}),
        **({"reconciliation": reconciliation} if reconciliation is not None else {}),
    }


def _write_recovery_pending(stock_code: str, event_days: Sequence[str]) -> str | None:
    conn, err = connect()
    if err:
        return err
    try:
        _update_qfq_pending(
            conn, stock_code, [(event_day, "reanchor_pending") for event_day in event_days]
        )
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    finally:
        conn.close()
    return None


def append_daily_qfq(
    stock_code: str,
    trade_date: str,
    adapters: Sequence[QfqEventAdapter] | None = None,
) -> dict:
    """追加 raw_identity 与事件；候选复验失败时先单票刷新再恢复事件处理。"""
    result = _append_daily_qfq_once(stock_code, trade_date, adapters)
    required = result.get("recovery_required")
    if required is None:
        return result
    adapter = (adapters if adapters is not None else default_qfq_event_adapters())[0]
    day = result["params"]["trade_date"]
    refresh_end = day
    conn, err = connect()
    if not err:
        latest = select_latest_qfq_trade_date(conn, stock_code)
        conn.close()
        if latest is not None and latest > refresh_end:
            refresh_end = str(latest)
    report_dir = (
        Path(os.environ.get("QSTOCK_QFQ_RECONCILE_ROOT", "files"))
        / f"qfq-anchor-recovery_{day}" / stock_code
        / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    )
    refreshed = run_qfq_refresh(
        code=stock_code,
        end=refresh_end,
        reason="#227 候选事件双日核验失败，单票恢复",
        report_dir=str(report_dir),
        backup_dir=str(report_dir / "backup"),
        allow_full_history_test=True,
        adapters=cast(Sequence[QfqDailyAdapter], [adapter]),
    )
    if refreshed["status"] != "ok":
        pending_error = _write_recovery_pending(
            stock_code, [event["event_day"] for event in required["events"]]
        )
        if pending_error:
            return {
                **result,
                "status": "error",
                "error_kind": "write_failed",
                "error": f"恢复失败且 pending 写入失败: {pending_error}",
            }
        return {
            **result,
            "status": "error",
            "error_kind": refreshed.get("error_kind", "write_failed"),
            "error": refreshed.get("error", "单票 qfq 刷新失败"),
            "recovery": {"status": "failed", "report_dir": str(report_dir)},
        }
    conn, err = connect()
    if err:
        return {
            **result,
            "status": "error",
            "error_kind": "write_failed",
            "error": f"刷新后恢复事件登记失败: {err}",
            "recovery": {"status": "failed", "report_dir": str(report_dir)},
        }
    try:
        for event in required["events"]:
            _apply_qfq_event(
                conn, stock_code, event["event_day"], event["values"],
                adapter.name, False,
            )
    except Exception as exc:
        conn.close()
        return {
            **result,
            "status": "error",
            "error_kind": "write_failed",
            "error": f"刷新后恢复事件登记失败: {type(exc).__name__}: {exc}",
            "recovery": {"status": "failed", "report_dir": str(report_dir)},
        }
    conn.close()
    if refresh_end == day:
        resumed = _append_daily_qfq_once(stock_code, trade_date, adapters)
    else:
        resumed = {**result, "status": "ok", "event_processed": True}
    if resumed.get("recovery_required") is not None:
        return {
            **resumed,
            "status": "error",
            "error_kind": "reanchor_pending",
            "error": "单票刷新后仍无法通过候选事件核验",
            "recovery": {"status": "failed", "report_dir": str(report_dir)},
        }
    if resumed.get("reconciliation", {}).get("status") != "passed":
        verification = reconcile_qfq_event(
            stock_code,
            required["event_day"],
            adapters=[adapter],
            factor_history=None,
            required_sample_dates=(
                (required["baseline_anchor"], required["verification_day"])
                if required.get("baseline_anchor") else (required["verification_day"],)
            ),
        )
        if verification["status"] != "passed":
            pending_error = _write_recovery_pending(
            stock_code, [event["event_day"] for event in required["events"]]
        )
            if pending_error:
                return {
                    **resumed,
                    "status": "error",
                    "error_kind": "write_failed",
                    "error": f"对账失败且 pending 写入失败: {pending_error}",
                }
            return {
                **resumed,
                "status": "error",
                "error_kind": "reconciliation_mismatch",
                "error": "单票刷新后仍未通过对账",
                "reconciliation": verification,
                "recovery": {"status": "failed", "report_dir": str(report_dir)},
            }
        resumed["reconciliation"] = verification
    resumed["recovery"] = {
        "status": "refreshed" if resumed["status"] == "ok" else "resume_failed",
        "report_dir": str(report_dir),
        "pending_cleared": refreshed.get("summary", {}).get("pending_cleared"),
    }
    return resumed


def _qfq_universe_exclusion(stock_code: str) -> tuple[str, str] | None:
    try:
        code = normalize_stock_code(stock_code)
    except FetchError:
        return "unsupported_stock_code", "无法识别的代码不在默认 qfq Universe；这不是普通空数据或全市场失败"
    if code.startswith("920"):
        return "bse_excluded", "北交所不进入默认 qfq Universe；这不是普通空数据或全市场失败"
    if code.startswith(("200", "900")):
        return "unsupported_stock_code", "沪深 B 股不进入默认 qfq Universe；这不是普通空数据或全市场失败"
    if code[:1] not in ("0", "3", "6"):
        return "unsupported_stock_code", "该代码不在默认 qfq Universe（仅沪深 A 股）；这不是普通空数据或全市场失败"
    return None


def _query_fixed_daily(
    stock_code: str,
    days: int | None,
    start: str | None,
    end: str | None,
    basis: str,
) -> dict:
    tool = f"query_daily_{basis}"
    params = {"stock_code": stock_code, "days": days, "start": start, "end": end}
    try:
        start_d, end_d = resolve_range(days, start, end)
    except ValueError as exc:
        return _error(tool, params, str(exc))
    universe_exclusion = _qfq_universe_exclusion(stock_code) if basis == "qfq" else None
    try:
        query_code = normalize_stock_code(stock_code) if basis == "qfq" else stock_code
    except FetchError:
        query_code = stock_code
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    try:
        if basis == "qfq":
            if universe_exclusion is not None and select_latest_qfq_trade_date(
                conn, query_code
            ) is None:
                reason, note = universe_exclusion
                return {
                    "status": "ok",
                    "tool": tool,
                    "params": params,
                    "price_basis": basis,
                    "range": {"start": start_d, "end": end_d},
                    "data_range": None,
                    "count": 0,
                    "healed": [],
                    "rows": [],
                    "adjustment_pending": False,
                    "pending_event_dates": [],
                    "empty_kind": "outside_qfq_universe",
                    "universe": {"included": False, "reason": reason},
                    "note": note,
                }
            mixed = select_qfq_mixed_window(conn, query_code, start_d, end_d)
            if mixed is not None:
                message = (
                    "请求范围含 adjustflag=3 且缺少提交窗口元数据，"
                    "无法证明可用 qfq 窗口，整窗不可用"
                    if mixed.get("window_unverified") else
                    f"窗口 {mixed['start']}~{mixed['end']} 含 adjustflag=3，整窗不可作为 qfq 使用"
                )
                return _error(
                    tool, params, message,
                    error_kind="mixed_adjustflag", count=0, rows=[],
                    mixed_window=mixed,
                )
            rows = select_daily_qfq(conn, query_code, start_d, end_d)
            pending_rows = select_qfq_pending_rows(conn, query_code)
            pending_dates = [row["event_date"] for row in pending_rows]
        else:
            rows = select_daily_raw_fixed(conn, stock_code, start_d, end_d)
            pending_rows = []
            pending_dates = []
    except Exception as exc:
        return _error(tool, params, f"日线查询失败: {exc}", error_kind="query_failed")
    finally:
        conn.close()
    rows = rows[-days:] if days is not None else rows
    rows = [_mark_suspension(dict(row)) for row in rows]
    out: dict = {
        "status": "ok",
        "tool": tool,
        "params": params,
        "price_basis": basis,
        "range": {"start": start_d, "end": end_d},
        "data_range": _data_range(rows),
        "count": len(rows),
        "healed": [],
        "rows": rows,
    }
    if basis == "qfq":
        out["adjustment_pending"] = bool(pending_dates)
        out["pending_event_dates"] = pending_dates
        if pending_dates:
            reasons = {row["reason"] for row in pending_rows}
            notes = []
            if "factor_unverified" in reasons:
                notes.append("部分日期除权事件集尚未核验")
            if "reanchor_pending" in reasons:
                notes.append("事件日前历史尚未完成重锚")
            out["note"] = "；".join([*notes, "当日及之后新行仍然有效"])
    return out


def query_daily_qfq(
    stock_code: str,
    days: int | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict:
    return _query_fixed_daily(stock_code, days, start, end, "qfq")


def query_daily_raw(
    stock_code: str,
    days: int | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict:
    return _query_fixed_daily(stock_code, days, start, end, "raw")
