"""次晨批核心层：内部 raw、日常 qfq 增量、指数与申万估值（issue #233）。

股票部分复用 qfq_incremental：baostock 全市场 raw 单源采集，为已初始化股票
追加 raw_identity、处理前向事件，并显式初始化新增股票。各部分独立成败、
独立落采集台账。自 #356（ADR 0029）起 close 的 `stock_daily` / `index_daily`
面复用本模块的 `_stock_qfq_parts` / `_index_daily_part`，并与 morning 共享
「当日台账已 ok 且 qfq 覆盖当日则跳过」守卫（今日面由收盘后批先采，morning
保留为失败兜底与 T+1 申万估值面）。

盘中禁写防线（issue #78）延伸：显式指定目标日为当日且正在交易时段时报错
零落库。调度入口见 scheduler.py morning 子命令；本层不注册 MCP 工具。
"""

import logging
import math
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Sequence

from .adapters import (
    AStockDailyAdapter,
    IndexDailyAdapter,
    SwBoardsAdapter,
    default_index_daily_adapters,
)
from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.runtime.baostock_errors import BaostockError
from qstock_core.utils.dates import add_days, is_trading_time, normalize_date, prev_trading_day, today_str
from qstock_core.runtime.db import connect
from qstock_core.runtime.fallback import (
    AllSourcesFailed,
    aggregate_error_kind,
)
from .fetch_chain import fetch_index_daily_with_fallback

from .ledger import record_collection
from qstock_core.domain.output import aggregate_batch_status
from qstock_core.domain.output import error as _error
from .qfq_incremental import run_daily_qfq_increment
from qstock_core.read_model.repository import select_index_daily
from qstock_cli.repository import upsert_index_daily, upsert_sw_board_valuation
from qstock_core.runtime.baostock_lock import baostock_error
from qstock_core.domain.indices import MAJOR_INDICES

log = logging.getLogger(__name__)

RANGE_MAX_CONSECUTIVE_FAILURES = 3


def stock_daily_day_guard(conn, day: str) -> dict:
    """共享当日守卫（ADR 0029 §5 / issue #356）：`stock_daily` 面跳过条件判定。

    条件 = 当日采集台账已有 `stock_daily_raw` ok 行、`stock_daily_qfq` ok 行与
    `stock_daily` 聚合 ok 行，且 `stock_daily_qfq` 当日行存在（>0；mixed 隔离等
    合法缺行不阻断覆盖）。`close` 与 `morning` 共用本判定：收盘后批已完成的当日不再重复抓
    baostock 全市场 raw 与 qfq 追加。raw 发布时点仍属待验证（ADR 0029），本守卫按
    该 ADR 口径判定；聚合行非 ok（含 partial_error）时不跳过、留给重试/次晨兜底。
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT EXISTS(SELECT 1 FROM collection_log"
            " WHERE trade_date=%s AND section='stock_daily_raw' AND status='ok')",
            (day,),
        )
        raw_ledger_ok = bool(cur.fetchone()[0])
        cur.execute(
            "SELECT EXISTS(SELECT 1 FROM collection_log"
            " WHERE trade_date=%s AND section='stock_daily_qfq' AND status='ok')",
            (day,),
        )
        qfq_ledger_ok = bool(cur.fetchone()[0])
        cur.execute(
            "SELECT status FROM collection_log"
            " WHERE trade_date=%s AND section='stock_daily'"
            " ORDER BY id DESC LIMIT 1",
            (day,),
        )
        aggregate_row = cur.fetchone()
        aggregate_ok = bool(aggregate_row and aggregate_row[0] == "ok")
        cur.execute(
            "SELECT count(*) FROM stock_daily_raw WHERE trade_date=%s", (day,)
        )
        raw_rows = int(cur.fetchone()[0])
        cur.execute(
            "SELECT count(*) FROM stock_daily_qfq WHERE trade_date=%s", (day,)
        )
        qfq_rows = int(cur.fetchone()[0])
    return {
        "skip": (
            raw_ledger_ok
            and qfq_ledger_ok
            and aggregate_ok
            and raw_rows > 0
            and qfq_rows > 0
        ),
        "raw_ledger_ok": raw_ledger_ok,
        "qfq_ledger_ok": qfq_ledger_ok,
        "aggregate_ok": aggregate_ok,
        "raw_rows": raw_rows,
        "qfq_rows": qfq_rows,
    }


def _skipped_stock_parts(guard: dict) -> tuple[dict, dict]:
    detail = (
        "skip: 当日台账已 ok 且 qfq 已覆盖当日（ADR 0029 共享当日守卫）；"
        f"raw_ledger_ok={guard['raw_ledger_ok']}, "
        f"qfq_ledger_ok={guard['qfq_ledger_ok']}, "
        f"aggregate_ok={guard['aggregate_ok']}, "
        f"raw_rows={guard['raw_rows']}, qfq_rows={guard['qfq_rows']}"
    )
    stock_part = {
        "status": "skipped", "rows": 0, "source": None,
        "detail": detail, "skip_detail": guard,
    }
    qfq_part = {
        "status": "skipped", "appended": 0, "new_initialized": 0,
        "expected_quarantined": 0, "applied_events": 0,
        "expected_absent": [], "requests": 0, "source": None,
        "detail": detail, "skip_detail": guard,
    }
    return stock_part, qfq_part


def _stock_qfq_parts(conn, adapter, target: str) -> tuple[dict, dict]:
    guard = stock_daily_day_guard(conn, target)
    if guard["skip"]:
        stock_part, qfq_part = _skipped_stock_parts(guard)
        record_collection(
            conn, trade_date=target, section="stock_daily", status="ok",
            source=None, rows=0, detail=stock_part["detail"],
            started_at=datetime.now(UTC),
        )
        return stock_part, qfq_part
    summary = run_daily_qfq_increment(conn, adapter, start=target, end=target)
    day = summary["days"][0] if summary["days"] else {}
    raw_status = day.get("raw_status", "error")
    raw_rows = day.get("raw_rows", 0)
    failures = summary["failures"]
    no_data_only = (
        raw_status == "empty"
        and failures
        and all(item.get("error_kind") == "no_data_for_date" for item in failures)
    )
    stock_part = {
        "status": raw_status,
        "rows": raw_rows,
        "source": adapter.name,
    }
    if raw_status == "empty":
        stock_part["empty_kind"] = "no_data_for_date"
    elif raw_status == "error":
        first = failures[0] if failures else {}
        stock_part.update({
            "error_kind": first.get("error_kind", "fetch_failed"),
            "error": first.get("detail") or first.get("error", "raw 采集失败"),
        })

    qfq_status = "empty" if no_data_only else summary["status"]
    qfq_part = {
        "status": qfq_status,
        "appended": summary["appended"],
        "new_initialized": summary["new_initialized"],
        "expected_quarantined": summary["expected_quarantined"],
        "applied_events": summary["applied_events"],
        "expected_absent": day.get("expected_absent", []),
        "requests": summary["requests"],
        "source": adapter.name,
    }
    if no_data_only:
        qfq_part["empty_kind"] = "no_data_for_date"
    elif failures:
        qfq_part.update({
            "error_kind": failures[0].get("error_kind", "fetch_failed"),
            "failures": failures,
        })
    try:
        from .weekly_qfq import sync_weekly_after_daily_increment

        qfq_part["weekly_local_derived"] = sync_weekly_after_daily_increment(
            conn, target,
            history_changed_codes=summary.get("history_changed_stock_codes", []),
        )
    except Exception as exc:  # noqa: BLE001 - 非核心周线段独立成败，回滚不影响后续 part
        conn.rollback()
        try:
            record_collection(
                conn, trade_date=target, section="stock_weekly_qfq",
                status="error", source=None, rows=0,
                error_kind="weekly_local_sync_failed",
                detail=f"weekly_local_increment exception: {exc}",
            )
        except Exception:  # noqa: BLE001 - 台账写失败不影响 morning
            conn.rollback()
        qfq_part["weekly_local_derived"] = {
            "status": "error", "requests": 0, "rows_written": 0,
            "error_kind": "weekly_local_sync_failed", "error": str(exc),
        }
    part_errors: list[str] = []
    if stock_part.get("status") == "error":
        part_errors.append(stock_part.get("error_kind") or "fetch_failed")
    if qfq_part.get("status") in ("error", "partial_error"):
        part_errors.append(qfq_part.get("error_kind") or "fetch_failed")
    failures = qfq_part.get("failures") or []
    detail = (
        f"stock_parts: stock_daily={stock_part.get('status')}, "
        f"stock_daily_qfq={qfq_part.get('status')}, "
        f"appended={qfq_part.get('appended', 0)}, "
        f"new_initialized={qfq_part.get('new_initialized', 0)}, "
        f"requests={qfq_part.get('requests', 0)}"
    )
    if failures:
        detail += f", failures={len(failures)}"
    record_collection(
        conn,
        trade_date=target,
        section="stock_daily",
        status="error" if part_errors else "ok",
        source=adapter.name,
        rows=int(stock_part.get("rows") or 0),
        error_kind=part_errors[0] if part_errors else None,
        detail=detail,
        started_at=datetime.now(UTC),
    )
    return stock_part, qfq_part


def _index_daily_part(conn, adapters: Sequence[IndexDailyAdapter], target: str) -> dict:
    """9 大指数尾行缺失即补：缺者按尾行次日~目标日补抓，全量缺者从全历史起点补。"""
    from .tools_init import FULL_HISTORY_START

    started = datetime.now(timezone.utc)
    filled: list[dict] = []
    for code, name in MAJOR_INDICES:
        latest = select_index_daily(conn, code, limit=1)
        if latest and latest[-1]["trade_date"] >= target:
            continue
        start = add_days(latest[-1]["trade_date"], 1) if latest else FULL_HISTORY_START
        try:
            result = fetch_index_daily_with_fallback(adapters, code, start, target)
        except AllSourcesFailed as exc:
            filled.append({
                "index_code": code,
                "index_name": name,
                "status": "error",
                "error": str(exc),
                "attempted_sources": exc.attempted,
                "error_kind": aggregate_error_kind(exc.attempted),
            })
            continue
        rows = upsert_index_daily(conn, code, result["rows"], result["source"])
        filled.append({
            "index_code": code,
            "index_name": name,
            "status": "ok",
            "rows": rows,
            "source": result["source"],
        })
    failed = [item for item in filled if item["status"] != "ok"]
    total_rows = sum(item.get("rows", 0) for item in filled)
    status = aggregate_batch_status(len(filled), len(failed))
    record_collection(
        conn,
        trade_date=target,
        section="index_daily",
        status="ok" if status != "error" else "error",
        rows=total_rows,
        detail=",".join(item["index_code"] for item in filled) or None,
        started_at=started,
    )
    return {"status": status, "filled": filled, "rows": total_rows}


def _valuation_error_kind(exc: FetchError) -> str:
    """申万估值抓取异常 → 台账 error_kind（单日/区间写路径共用）。"""
    kind = fetch_failure_kind(exc)
    if kind == "connection":
        return "upstream_unreachable"
    return kind if kind == "unsupported" else "fetch_failed"


def _sw_board_valuation_part(
    conn, sw_adapters: Sequence[SwBoardsAdapter], target: str
) -> dict:
    """申万板块每日分析报表（issue #118）：T+1 估值维度落 sw_board_valuation。"""
    started = datetime.now(timezone.utc)
    adapter = sw_adapters[0]
    try:
        rows = adapter.fetch_sw_board_analysis(target, target)
    except FetchError as exc:
        kind = _valuation_error_kind(exc)
        record_collection(
            conn,
            trade_date=target,
            section="sw_board_valuation",
            status="error",
            error_kind=kind,
            detail=f"morning_batch: {exc}",
            started_at=started,
        )
        return {"status": "error", "error": str(exc), "error_kind": kind}
    rows_written = upsert_sw_board_valuation(conn, rows)
    record_collection(
        conn,
        trade_date=target,
        section="sw_board_valuation",
        status="ok" if rows_written > 0 else "empty",
        source=adapter.name,
        rows=rows_written,
        error_kind=None if rows_written > 0 else "no_data_for_date",
        detail="morning_batch",
        started_at=started,
    )
    return {
        "status": "ok" if rows_written > 0 else "empty",
        "rows": rows_written,
        "source": adapter.name,
        **({"empty_kind": "no_data_for_date"} if rows_written == 0 else {}),
    }


def fetch_sw_board_valuation_day(
    trade_date: str | None = None,
    sw_adapters: Sequence[SwBoardsAdapter] | None = None,
) -> dict:
    """申万每日分析报表（估值维度）**单日**固定写入（issue #274）。

    为什么只能单日：报表跨日窗口会被适配器 `_MAX_PAGES=20 × _PAGE_SIZE=50 = 1000`
    行防呆上限截断二级（22 天窗口实测只回 1000 行二级），逐日查询每天稳定拿全
    31 一级 + 131 二级。缺省目标日 = 最近已收盘交易日；报表 T+1，未发布日上游
    返回空并按 empty（no_data_for_date）落台账，不伪造。
    只写 `sw_board_valuation` + `collection_log`，不触碰 raw/qfq（与 morning 区分）。
    """
    from qstock_core.utils.dates import last_closed_trading_day

    tool = "fetch_sw_board_valuation_day"
    params = {"trade_date": trade_date}
    if trade_date is None:
        target = last_closed_trading_day()
    else:
        try:
            target = normalize_date(trade_date)
        except ValueError as exc:
            return _error(tool, params, str(exc))
    if sw_adapters is None:
        from .adapters.sw_adapter import SwSResearchAdapter

        sw_adapters = [SwSResearchAdapter()]
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    try:
        part = _sw_board_valuation_part(conn, sw_adapters, target)
    finally:
        conn.close()
    return {
        "tool": tool,
        "params": params,
        "trade_date": target,
        **part,
    }


def _quarter_windows(start: str, end: str) -> list[tuple[str, str]]:
    """[start, end]（yyyymmdd）按自然季度切窗；首尾按边界裁剪。"""
    s = date(int(start[:4]), int(start[4:6]), int(start[6:]))
    e = date(int(end[:4]), int(end[4:6]), int(end[6:]))
    windows: list[tuple[str, str]] = []
    q_start = date(s.year, ((s.month - 1) // 3) * 3 + 1, 1)
    while q_start <= e:
        if q_start.month == 10:
            next_q = date(q_start.year + 1, 1, 1)
        else:
            next_q = date(q_start.year, q_start.month + 3, 1)
        w_start = max(s, q_start)
        w_end = min(e, next_q - timedelta(days=1))
        if w_start <= w_end:
            windows.append((w_start.strftime("%Y%m%d"), w_end.strftime("%Y%m%d")))
        q_start = next_q
    return windows


def fetch_sw_board_valuation_range(
    start: str,
    end: str,
    *,
    sw_adapters: Sequence[SwBoardsAdapter] | None = None,
    page_size: int | None = None,
    max_pages: int | None = None,
    request_interval_s: float | None = None,
    retry_backoff_s: tuple[float, ...] | None = None,
) -> dict:
    """申万每日分析报表有界区间回补（issue #501，spec #499）。

    按自然季度切窗、page_size=2000 分页拿全、默认 2s 节流 + 超时/5xx 指数退避；
    单窗口最终失败记入 failures 并继续后续窗口，返回 status=error 供 CLI exit 1；
    写库走既有 upsert（业务键幂等），每窗口落一条 collection_log（区间尾日为
    trade_date，detail 记窗口）。
    """
    from .adapters.sw_adapter import (
        MIN_RANGE_REQUEST_INTERVAL_S,
        RANGE_MAX_PAGES,
        RANGE_PAGE_SIZE,
        RANGE_REQUEST_INTERVAL_S,
        RANGE_RETRY_BACKOFF_S,
        SwSResearchAdapter,
    )

    tool = "fetch_sw_board_valuation_range"
    params = {"start": start, "end": end}
    page_size = RANGE_PAGE_SIZE if page_size is None else page_size
    max_pages = RANGE_MAX_PAGES if max_pages is None else max_pages
    request_interval_s = (
        RANGE_REQUEST_INTERVAL_S if request_interval_s is None else request_interval_s
    )
    retry_backoff_s = (
        RANGE_RETRY_BACKOFF_S if retry_backoff_s is None else tuple(retry_backoff_s)
    )
    if (
        not math.isfinite(request_interval_s)
        or request_interval_s < MIN_RANGE_REQUEST_INTERVAL_S
    ):
        return _error(
            tool,
            params,
            f"区间回补请求间隔须为 ≥{MIN_RANGE_REQUEST_INTERVAL_S}s 的有限数"
            f"（收到 {request_interval_s}）",
        )
    if page_size < 1 or max_pages < 1:
        return _error(
            tool, params,
            f"page_size/max_pages 必须 ≥1（收到 {page_size}/{max_pages}）",
        )
    try:
        start_n = normalize_date(start)
        end_n = normalize_date(end)
    except ValueError as exc:
        return _error(tool, params, str(exc))
    if start_n > end_n:
        return _error(tool, params, f"start={start_n} 晚于 end={end_n}")
    windows = _quarter_windows(start_n, end_n)
    if sw_adapters is None:
        sw_adapters = [SwSResearchAdapter(request_interval_s=request_interval_s)]
    adapter = sw_adapters[0]
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    failures: list[dict] = []
    total_rows = 0
    consecutive_failures = 0
    try:
        for idx, (w_start, w_end) in enumerate(windows):
            started = datetime.now(UTC)
            try:
                rows = adapter.fetch_sw_board_analysis(
                    w_start,
                    w_end,
                    page_size=page_size,
                    max_pages=max_pages,
                    retry_backoff_s=retry_backoff_s,
                    require_complete=True,
                )
            except FetchError as exc:
                kind = _valuation_error_kind(exc)
                record_collection(
                    conn,
                    trade_date=w_end,
                    section="sw_board_valuation",
                    status="error",
                    error_kind=kind,
                    detail=f"range_backfill: {w_start}-{w_end}: {exc}",
                    started_at=started,
                )
                failures.append(
                    {
                        "start": w_start,
                        "end": w_end,
                        "error": str(exc),
                        "error_kind": kind,
                    }
                )
                consecutive_failures += 1
                if consecutive_failures >= RANGE_MAX_CONSECUTIVE_FAILURES:
                    for s_start, s_end in windows[idx + 1 :]:
                        reason = (
                            f"skipped after {RANGE_MAX_CONSECUTIVE_FAILURES}"
                            " consecutive failed windows"
                        )
                        record_collection(
                            conn,
                            trade_date=s_end,
                            section="sw_board_valuation",
                            status="error",
                            error_kind="fetch_failed",
                            detail=f"range_backfill: {s_start}-{s_end}: {reason}",
                            started_at=datetime.now(UTC),
                        )
                        failures.append(
                            {
                                "start": s_start,
                                "end": s_end,
                                "error": reason,
                                "error_kind": "fetch_failed",
                                "skipped": True,
                            }
                        )
                    break
                continue
            consecutive_failures = 0
            written = upsert_sw_board_valuation(conn, rows)
            total_rows += written
            record_collection(
                conn,
                trade_date=w_end,
                section="sw_board_valuation",
                status="ok" if written > 0 else "empty",
                source=adapter.name,
                rows=written,
                error_kind=None if written > 0 else "no_data_for_date",
                detail=f"range_backfill: {w_start}-{w_end}",
                started_at=started,
            )
    finally:
        conn.close()
    return {
        "tool": tool,
        "params": params,
        "start": start_n,
        "end": end_n,
        "status": "ok" if not failures else "error",
        "windows_total": len(windows),
        "windows_ok": len(windows) - len(failures),
        "windows_failed": len(failures),
        "rows": total_rows,
        "failures": failures,
        "page_size": page_size,
        "max_pages": max_pages,
        "request_interval_s": request_interval_s,
    }


def fetch_morning_batch(
    trade_date: str | None = None,
    adapter: AStockDailyAdapter | None = None,
    adapters: Sequence[IndexDailyAdapter] | None = None,
    sw_adapters: Sequence[SwBoardsAdapter] | None = None,
    now=None,
) -> dict:
    """次晨批：默认目标日 = 前一交易日（now 为测试注入时钟）。"""
    tool = "fetch_morning_batch"
    params = {"trade_date": trade_date}
    if trade_date is None:
        target = prev_trading_day(today_str(now))
    else:
        try:
            target = normalize_date(trade_date)
        except ValueError as exc:
            return _error(tool, params, str(exc))
    if target == today_str(now) and is_trading_time(now):
        return _error(
            tool,
            params,
            f"交易时段内不采集当日（{target}）数据：次晨批语义为前一交易日，"
            "请在开盘前执行或显式指定历史交易日",
        )
    if adapter is None:
        from .adapters.baostock_adapter import BaostockAdapter

        adapter = BaostockAdapter()
    if adapters is None:
        adapters = default_index_daily_adapters()
    if sw_adapters is None:
        from .adapters.sw_adapter import SwSResearchAdapter

        sw_adapters = [SwSResearchAdapter()]
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    try:
        stock_part, qfq_part = _stock_qfq_parts(conn, adapter, target)
        parts = {
            "stock_daily": stock_part,
            "stock_daily_qfq": qfq_part,
            "index_daily": _index_daily_part(conn, adapters, target),
            "sw_board_valuation": _sw_board_valuation_part(conn, sw_adapters, target),
        }
    except BaostockError as exc:
        return baostock_error(tool, params, exc)
    finally:
        conn.close()
    failed = [
        name for name, part in parts.items()
        if part["status"] in ("error", "partial_error")
    ]
    status = aggregate_batch_status(len(parts), len(failed))
    out = {
        "status": status,
        "tool": tool,
        "params": params,
        "trade_date": target,
        "parts": parts,
        "stage": "verified" if not failed else "incremental",
        "messages": ["数据处理完成"] + ([] if failed else ["数据可以使用"]),
    }
    if failed:
        out["failed_parts"] = failed
    return out
