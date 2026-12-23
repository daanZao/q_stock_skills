"""内部 raw 与前复权读模型的日常增量核心（issue #233，ADR 0021）。

调用方负责运行门禁、报告和本轮 raw 连接；逐票公共入口沿用自身连接与锁。
本模块只负责串行采集权威 raw、处理前向事件、追加既有股票 qfq，并显式初始化新增股票。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from psycopg2.extras import execute_values  # type: ignore[import-untyped]

from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.runtime.baostock_breaker import ConnectionFailureBreaker
from .ledger import record_collection
from .qfq_backfill import DEFAULT_START
from qstock_core.runtime.runtime_policy import DEFAULT_INCREMENTAL_MAX_RUNTIME_SECONDS
from .tools_daily import append_daily_qfq, initialize_daily_qfq

_RAW_SECTION = "stock_daily_raw"
# 2026-12-14 #233 沿用旧回填已覆盖的 3 次尝试与 0.5/1.0 秒异常退避；全程串行。
# 正常协议节奏由 BaostockApi 的 50–888ms 策略承载，长期 TPS/并发上限待验证。
_RETRIES = 3
_BACKOFF_S = (0.5, 1.0)


def _failure_kind(error: FetchError | None) -> str:
    kind = fetch_failure_kind(error) if error is not None else "fetch_failed"
    if kind == "connection":
        return "upstream_unreachable"
    if kind == "unsupported":
        return "unsupported"
    return "fetch_failed"


def _fetch_with_retries(
    operation: Callable[[], list[dict]],
    retries: int,
    breaker: ConnectionFailureBreaker,
) -> tuple[list[dict] | None, int, FetchError | None]:
    last_error = None
    for attempt in range(1, retries + 1):
        try:
            rows = list(operation())
            breaker.response()
            return rows, attempt, None
        except FetchError as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(_BACKOFF_S[min(attempt - 1, len(_BACKOFF_S) - 1)])
                continue
            if exc.kind == "connection":
                breaker.fail()
            else:
                breaker.response()
            return None, attempt, exc
    return None, retries, last_error


def _ingest_raw_day(
    conn,
    adapter,
    trade_date: str,
    start: str,
    end: str,
    retries: int,
    breaker: ConnectionFailureBreaker,
) -> dict:
    started = datetime.now(timezone.utc)
    rows, attempts, error = _fetch_with_retries(
        lambda: adapter.fetch_astock_daily(trade_date), retries, breaker
    )
    if rows is None:
        kind = _failure_kind(error)
        record_collection(
            conn,
            trade_date=trade_date,
            section=_RAW_SECTION,
            status="error",
            error_kind=kind,
            detail=f"qfq-increment raw-day {start}~{end} attempts={attempts}: {error}",
            started_at=started,
        )
        return {
            "trade_date": trade_date,
            "status": "error",
            "rows": 0,
            "attempts": attempts,
            "error_kind": kind,
            "detail": str(error),
        }

    by_code = {row.get("stock_code"): row for row in rows}
    invalid = [
        row
        for row in rows
        if not row.get("stock_code")
        or str(row.get("trade_date")) != trade_date
        or row.get("adj") not in (None, "none")
    ]
    if len(by_code) != len(rows) or invalid:
        record_collection(
            conn,
            trade_date=trade_date,
            section=_RAW_SECTION,
            status="error",
            error_kind="fetch_failed",
            detail=(
                f"qfq-increment raw-day {start}~{end} attempts={attempts}; "
                f"rows={len(rows)}; unique_codes={len(by_code)}; invalid={len(invalid)}"
            ),
            started_at=started,
        )
        return {
            "trade_date": trade_date,
            "status": "error",
            "rows": 0,
            "attempts": attempts,
            "error_kind": "fetch_failed",
            "detail": "全市场 raw 日响应存在重复代码、错日期或非 raw 口径",
        }

    values = [
        [
            row["stock_code"],
            trade_date,
            row.get("open"),
            row.get("high"),
            row.get("low"),
            row.get("close"),
            row.get("preclose"),
            row.get("volume"),
            row.get("amount"),
            row.get("amplitude"),
            row.get("change_percent"),
            row.get("change_amount"),
            row.get("turnover_rate"),
            row.get("tradestatus"),
            row.get("source", adapter.name),
        ]
        for row in sorted(by_code.values(), key=lambda item: item["stock_code"])
    ]
    with conn.cursor() as cur:
        cur.execute("DELETE FROM stock_daily_raw WHERE trade_date=%s", (trade_date,))
        if values:
            execute_values(
                cur,
                """
                INSERT INTO stock_daily_raw (stock_code, trade_date,
                    open, high, low, close, preclose, volume, amount, amplitude,
                    change_percent, change_amount, turnover_rate, tradestatus, source)
                VALUES %s
                """,
                values,
            )
        conn.commit()
    status = "ok" if values else "empty"
    record_collection(
        conn,
        trade_date=trade_date,
        section=_RAW_SECTION,
        status=status,
        source=adapter.name,
        rows=len(values),
        error_kind=None if values else "no_data_for_date",
        detail=f"qfq-increment raw-day {start}~{end} attempts={attempts}",
        started_at=started,
    )
    return {
        "trade_date": trade_date,
        "status": status,
        "rows": len(values),
        "attempts": attempts,
        "error_kind": None if values else "no_data_for_date",
        "detail": None,
    }


class _PreloadedEventAdapter:
    def __init__(self, events, delegate, event_error=None, trade_date=None):
        self.name = delegate.name
        self._events = list(events or [])
        self._event_error = event_error
        self._trade_date = trade_date
        self._delegate = delegate

    def fetch_qfq_daily_events(self, trade_date):
        if self._trade_date is not None and trade_date != self._trade_date:
            return self._delegate.fetch_qfq_daily_events(trade_date)
        if self._event_error is not None:
            raise self._event_error
        return list(self._events)

    def fetch_qfq_factor_history(self, stock_code, start, end):
        return self._delegate.fetch_qfq_factor_history(stock_code, start, end)

    def fetch_qfq_daily_result(self, stock_code, start, end):
        return self._delegate.fetch_qfq_daily_result(stock_code, start, end)


def run_daily_qfq_increment(
    conn,
    adapter,
    *,
    start: str,
    end: str,
    codes: Sequence[str] | None = None,
    max_runtime_seconds: int | None = DEFAULT_INCREMENTAL_MAX_RUNTIME_SECONDS,
    allow_backfill: bool = False,
    successful_days: Mapping[str, dict] | None = None,
    resumed: bool = False,
    new_stock_start: str | None = None,
) -> dict:
    """处理一个日期窗口；不执行备份、生产授权或报告 manifest 门禁。"""
    summary: dict[str, Any] = {
        "status": "ok",
        "start": start,
        "end": end,
        "appended": 0,
        "new_initialized": 0,
        "expected_quarantined": 0,
        "applied_events": 0,
        "requests": 0,
        "requests_estimated": True,
        "resumed": resumed,
        "skipped_days": 0,
        "days": [],
        "failures": [],
        "new_stock_codes": [],
        "history_changed_stock_codes": [],
    }
    history_changed: set[str] = set()
    completed_days = successful_days or {}
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM stock_qfq_event")
        events_before = cur.fetchone()[0]
        cur.execute(
            "SELECT DISTINCT trade_date FROM (VALUES (%s), (%s)) AS d(trade_date)",
            (start, end),
        )
        days = [row[0] for row in cur.fetchall()] if start == end else []
    if not days:
        from qstock_core.utils.dates import trading_days_between

        days = trading_days_between(start, end)

    breaker = ConnectionFailureBreaker()
    started = time.monotonic()

    def runtime_exceeded() -> bool:
        return (
            max_runtime_seconds is not None
            and time.monotonic() - started >= max_runtime_seconds
        )

    for day in days:
        if day in completed_days:
            summary["days"].append({**completed_days[day], "resumed_skip": True})
            summary["skipped_days"] += 1
            continue
        if runtime_exceeded():
            summary["stopped"] = "runtime"
            break
        if breaker.tripped:
            summary["stopped"] = "upstream_unreachable"
            break
        day_result: dict[str, Any] = {
            "trade_date": day,
            "status": "ok",
            "appended": 0,
            "new_initialized": 0,
            "failures": [],
        }
        ingested = _ingest_raw_day(conn, adapter, day, start, end, _RETRIES, breaker)
        summary["requests"] += int(ingested["attempts"])
        day_result["raw_rows"] = ingested["rows"]
        day_result["raw_status"] = ingested["status"]
        if ingested["status"] not in ("ok", "empty"):
            day_result["status"] = "error"
            day_result["failures"].append(ingested)
            summary["days"].append(day_result)
            summary["failures"].append(ingested)
            continue
        events, attempts, event_error = _fetch_with_retries(
            lambda: adapter.fetch_qfq_daily_events(day), _RETRIES, breaker
        )
        summary["requests"] += attempts
        if event_error is not None:
            failure = {
                "trade_date": day,
                "error_kind": _failure_kind(event_error),
                "error": str(event_error),
            }
            day_result["failures"].append(failure)
            summary["failures"].append(failure)
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT stock_code FROM stock_daily_qfq")
            existing = {row[0] for row in cur.fetchall()}
            cur.execute(
                "SELECT DISTINCT stock_code FROM stock_daily_raw WHERE trade_date=%s",
                (day,),
            )
            raw_codes = {row[0] for row in cur.fetchall()}
        if codes is not None:
            requested = set(codes)
            existing &= requested
            raw_codes &= requested
        missing = sorted(existing - raw_codes)
        unresolved = set(missing)
        expected_absent = set()
        for code in (missing if raw_codes else []):
            probe, attempts, probe_error = _fetch_with_retries(
                lambda: adapter.fetch_daily(code, day, day, adj="none"),
                _RETRIES,
                breaker,
            )
            summary["requests"] += attempts
            if probe_error is not None:
                failure = {
                    "trade_date": day,
                    "stock_code": code,
                    "error_kind": "upstream_unreachable",
                    "error": str(probe_error),
                }
                day_result["failures"].append(failure)
                summary["failures"].append(failure)
                unresolved.add(code)
            elif not probe:
                expected_absent.add(code)
            if breaker.tripped:
                break
        unresolved -= expected_absent
        day_result["expected_absent"] = sorted(expected_absent)
        if not raw_codes or unresolved:
            failure = {
                "trade_date": day,
                "error_kind": "no_data_for_date" if not raw_codes else "universe_incomplete",
                "missing_codes": sorted(unresolved),
                "expected_absent": sorted(expected_absent),
            }
            day_result["status"] = "error"
            day_result["failures"].append(failure)
            summary["failures"].append(failure)
            summary["days"].append(day_result)
            continue
        for code in sorted(existing - expected_absent):
            if runtime_exceeded():
                summary["stopped"] = "runtime"
                failure = {
                    "trade_date": day,
                    "error_kind": "runtime",
                    "error": "逐票追加超过耗时上限",
                }
                day_result["status"] = "partial_error"
                day_result["failures"].append(failure)
                summary["failures"].append(failure)
                break
            result = append_daily_qfq(
                code,
                day,
                adapters=[_PreloadedEventAdapter(events, adapter, event_error, day)],
                allow_backfill=allow_backfill,
            )
            if (
                result.get("reanchored_rows", 0) > 0
                or result.get("recovery", {}).get("status") == "refreshed"
                or result.get("error_kind") == "reanchor_pending"
            ):
                history_changed.add(code)
            appended = int(result.get("rows_upserted", 0) > 0)
            day_result["appended"] += appended
            summary["appended"] += appended
            if result["status"] == "ok":
                summary["requests"] += 2 * int(bool(result.get("event_processed")))
                summary["requests"] += 2 * int(
                    result.get("recovery", {}).get("status") == "refreshed"
                )
                summary["applied_events"] += int(bool(result.get("event_applied")))
                if result.get("reconciliation", {}).get("status") not in (None, "passed"):
                    failure = {"stock_code": code, "trade_date": day, "result": result}
                    day_result["failures"].append(failure)
                    summary["failures"].append(failure)
            elif result.get("error_kind") == "mixed_adjustflag":
                day_result["expected_quarantined"] = (
                    day_result.get("expected_quarantined", 0) + 1
                )
                summary["expected_quarantined"] += 1
            elif (
                event_error is None
                or result.get("error_kind") != _failure_kind(event_error)
            ):
                failure = {"stock_code": code, "trade_date": day, "result": result}
                day_result["failures"].append(failure)
                summary["failures"].append(failure)
        for code in sorted(raw_codes - existing):
            if code not in summary["new_stock_codes"]:
                summary["new_stock_codes"].append(code)
                summary["new_stock_codes"].sort()
            day_new_stocks = day_result.setdefault("new_stock_codes", [])
            if code not in day_new_stocks:
                day_new_stocks.append(code)
            if runtime_exceeded():
                summary["stopped"] = "runtime"
                failure = {
                    "trade_date": day,
                    "error_kind": "runtime",
                    "error": "新增股票初始化超过耗时上限",
                }
                day_result["status"] = "partial_error"
                day_result["failures"].append(failure)
                summary["failures"].append(failure)
                break
            result = initialize_daily_qfq(
                code, start=new_stock_start or DEFAULT_START, end=day, adapters=[adapter]
            )
            summary["requests"] += 1
            if (
                result["status"] == "ok"
                and result.get("rows_upserted", 0) > 0
                and result.get("data_range")
            ):
                day_result["new_initialized"] += 1
                summary["new_initialized"] += 1
                history_changed.add(code)
            else:
                failure = {"stock_code": code, "trade_date": day, "result": result}
                day_result["failures"].append(failure)
                summary["failures"].append(failure)
        if day_result["failures"]:
            day_result["status"] = "partial_error"
        summary["days"].append(day_result)

    current_day_events = summary["applied_events"]
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM stock_qfq_event")
        event_rows = cur.fetchone()[0]
    summary["applied_events"] = event_rows - events_before
    summary["current_day_events"] = current_day_events
    summary["history_changed_stock_codes"] = sorted(history_changed)
    if breaker.tripped:
        summary["stopped"] = "upstream_unreachable"
    if summary["failures"] or summary.get("stopped"):
        summary["status"] = "partial_error"
    return summary
