"""60 分钟线只读查询：`query_index_minute60` 与 `query_minute60_qfq`。

Spec #431 T12 / ADR 0039 / ADR 0036。只读库内，不触发上游、不需要 baostock
租约、不执行 DDL；数据库连接经 `qstock_core.runtime.db.connect`（MCP 作用域
只经 `MCP_PG_DSN`）。`query_minute60_qfq(aggregate="market")` 服务端聚合，
响应不返回全市场分钟原始行。
"""

from __future__ import annotations

import statistics
from typing import Any, Mapping, Sequence, cast

from qstock_core.domain.errors import FetchError
from qstock_core.domain.index_minute60 import (
    INDEX_MINUTE60_BAR_SUFFIXES,
    INDEX_MINUTE60_EXPECTED_BARS,
    INDEX_MINUTE60_WINDOW_START,
    bar_time_display,
    validate_index_minute60_day,
)
from qstock_core.domain.indices import INDEX_NAMES, MAJOR_INDICES
from qstock_core.domain.output import error as _error
from qstock_core.read_model.repository import (
    select_index_daily,
    select_index_minute60,
    select_index_minute60_days,
    select_stock_minute60_qfq_rows,
)
from qstock_core.runtime.db import connect
from qstock_core.runtime.fundamentals import to_thscode
from qstock_core.utils.dates import (
    normalize_date,
    prev_trading_day,
    trading_days_between,
)

DEFAULT_INDEX_MINUTE60_LIMIT = 200
DEFAULT_STOCK_MINUTE60_LIMIT = 200
MAX_MINUTE60_LIMIT = 1000
AMOUNT_UNIT = "万元"
VOLUME_UNIT = "股"
MARKET_MIN_COVERAGE = 0.95  # 工程阈值、待验证（ADR 0036 §5）
VOLUME_REL_TOLERANCE = 0.001
VOLUME_ABS_TOLERANCE = 100.0
MINUTE60_WINDOW_START = INDEX_MINUTE60_WINDOW_START
BAR_TIMES = [bar_time_display("00000000" + suffix) for suffix in INDEX_MINUTE60_BAR_SUFFIXES]
_METRIC_NOTE = (
    "60m 指标为描述性/探索性（口径未验证），仅作时段结构描述；"
    "不得用于预测次日涨跌、不作买点或排序依据；收盘 CLV 取自日线，"
    "不由 60m 反推；下影线=承接已被证伪"
)
_GAP_TAGS = (
    "minute60_not_backfilled",
    "minute60_day_missing",
    "minute60_incomplete",
    "minute60_layer_not_ready",
)


def _normalize_limit(tool: str, params: dict, limit: int) -> tuple[int | None, dict | None]:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        return None, _error(tool, params, f"limit 必须为正整数: {limit!r}")
    if limit > MAX_MINUTE60_LIMIT:
        return None, _error(
            tool, params, f"limit 超过上限 {MAX_MINUTE60_LIMIT}: {limit}"
        )
    return limit, None


def _normalize_date_arg(tool: str, params: dict, name: str, value: str | None):
    if value is None:
        return None, None
    try:
        return normalize_date(value), None
    except ValueError as exc:
        return None, _error(tool, params, f"{name}: {exc}")


def _round(value, digits: int = 8):
    if value is None:
        return None
    return round(float(value), digits)


def _mean_median(values: Sequence[float]) -> dict:
    if not values:
        return {"mean": None, "median": None, "sample_count": 0}
    return {
        "mean": _round(statistics.mean(values)),
        "median": _round(statistics.median(values)),
        "sample_count": len(values),
    }


def _bar_suffix(bar_time: str) -> str | None:
    if not isinstance(bar_time, str) or len(bar_time) != 17 or not bar_time.isdigit():
        return None
    return bar_time[8:]


def _check_stock_bar_day(
    day: str,
    bars: Sequence[Mapping],
    daily: Mapping | None,
) -> dict:
    """个股 60m 单日判据：4 根标准后缀 + volume 对拍日线 qfq（0.1%+1 手）。"""
    ordered = sorted(bars, key=lambda b: str(b.get("bar_time") or ""))
    suffixes: list[str] = []
    invalid: list[str] = []
    dup: set[str] = set()
    seen: set[str] = set()
    for bar in ordered:
        bar_time = str(bar.get("bar_time") or "")
        suffix = _bar_suffix(bar_time)
        if suffix is None or bar_time[:8] != day:
            invalid.append(bar_time)
            continue
        suffixes.append(suffix)
        if suffix in seen:
            dup.add(suffix)
        seen.add(suffix)
    missing_suffixes = [s for s in INDEX_MINUTE60_BAR_SUFFIXES if s not in seen]
    unexpected = [s for s in sorted(seen) if s not in set(INDEX_MINUTE60_BAR_SUFFIXES)]
    complete_bars = (
        len(ordered) == INDEX_MINUTE60_EXPECTED_BARS
        and not invalid
        and not dup
        and not missing_suffixes
        and not unexpected
    )
    issues: list[str] = []
    if not complete_bars:
        issues.append("incomplete_bars")
    volumes: list[int] = []
    volume_ok = True
    for bar in ordered:
        raw = bar.get("volume")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            volume_ok = False
            break
        if int(raw) != raw or raw < 0:
            volume_ok = False
            break
        volumes.append(int(raw))
    volume = sum(volumes) if volumes else None
    if not volume_ok or volume is None:
        issues.append("invalid_volume")
    volume_matches_daily = None
    if daily is None:
        issues.append("daily_reference_missing")
    elif daily.get("volume") is None or volume is None:
        volume_matches_daily = False
        issues.append("volume_mismatch")
    else:
        daily_volume = int(daily["volume"])
        tolerance = abs(daily_volume) * VOLUME_REL_TOLERANCE + VOLUME_ABS_TOLERANCE
        volume_matches_daily = abs(volume - daily_volume) <= tolerance
        if not volume_matches_daily:
            issues.append("volume_mismatch")
    for field in ("open", "high", "low", "close"):
        values: list[float | None] = []
        for bar in ordered:
            try:
                values.append(float(cast(Any, bar.get(field))))
            except (TypeError, ValueError):
                values.append(None)
        if not values or any(v is None for v in values):
            issues.append("invalid_prices")
            break
    pending = any(bar.get("adjustment_status") for bar in ordered)
    if pending:
        issues.append("adjustment_pending")
    return {
        "trade_date": day,
        "bar_count": len(ordered),
        "expected_bars": INDEX_MINUTE60_EXPECTED_BARS,
        "bar_times": [bar_time_display(str(b.get("bar_time") or "")) for b in ordered],
        "missing_bar_times": [
            bar_time_display(day + s) for s in missing_suffixes
        ],
        "complete_bars": complete_bars,
        "volume": volume,
        "volume_matches_daily": volume_matches_daily,
        "pending": pending,
        "issues": issues,
        "ok": not issues,
    }


def _market_bars_checks(bars: Sequence[Mapping], daily: Mapping) -> dict:
    return _check_stock_bar_day(str(daily["trade_date"]), bars, daily)


def _index_day_source(bars: Sequence[Mapping], day_bars: Sequence[Mapping]) -> str:
    sources = {str(bar.get("source")) for bar in day_bars if bar.get("source")}
    return "tencent" if sources == {"tencent"} else "sina"


def query_index_minute60(
    index_code: str,
    trade_date: str | None = None,
    start: str | None = None,
    end: str | None = None,
    limit: int = DEFAULT_INDEX_MINUTE60_LIMIT,
) -> dict:
    """指数 60m 只读查询（行 + 目标日/区间就绪覆盖元数据）。"""
    tool = "query_index_minute60"
    params = {
        "index_code": index_code, "trade_date": trade_date,
        "start": start, "end": end, "limit": limit,
    }
    if index_code not in INDEX_NAMES:
        options = ", ".join(f"{c}({n})" for c, n in MAJOR_INDICES)
        return _error(tool, params, f"未知指数代码: {index_code}（可选: {options}）")
    limit_n, err = _normalize_limit(tool, params, limit)
    if err:
        return err
    trade_n, err = _normalize_date_arg(tool, params, "trade_date", trade_date)
    if err:
        return err
    start_n, err = _normalize_date_arg(tool, params, "start", start)
    if err:
        return err
    end_n, err = _normalize_date_arg(tool, params, "end", end)
    if err:
        return err
    if start_n and end_n and start_n > end_n:
        return _error(tool, params, f"start({start_n}) 晚于 end({end_n})")
    row_start = start_n or (trade_n if trade_n and start is None else None)
    row_end = end_n or (trade_n if trade_n and end is None else None)
    conn, db_err = connect()
    if db_err:
        return _error(tool, params, db_err)
    try:
        rows = select_index_minute60(
            conn, index_code, row_start, row_end, limit_n
        )
        if trade_n:
            target_days = [trade_n]
            meta_start = meta_end = trade_n
            applicable = trade_n >= MINUTE60_WINDOW_START
        elif start_n is not None or end_n is not None:
            hi = end_n or start_n
            lo = start_n or end_n
            applicable = hi >= MINUTE60_WINDOW_START
            effective = max(lo, MINUTE60_WINDOW_START)
            target_days = (
                trading_days_between(effective, hi) if applicable else []
            )
            meta_start, meta_end = effective, hi
        else:
            if rows:
                target_days = [str(rows[-1]["trade_date"])]
                meta_start = meta_end = target_days[0]
                applicable = target_days[0] >= MINUTE60_WINDOW_START
            else:
                target_days = []
                meta_start = meta_end = None
                applicable = False
        meta_rows = (
            select_index_minute60_days(conn, index_code, meta_start, meta_end)
            if target_days else {}
        )
        daily_map = (
            {
                row["trade_date"]: row
                for row in select_index_daily(conn, index_code, meta_start, meta_end)
            }
            if target_days else {}
        )
    except Exception as exc:  # noqa: BLE001 - 工具层自描述错误
        return _error(tool, params, f"指数 60m 查询失败: {exc}", error_kind="query_failed")
    finally:
        conn.close()

    days: dict[str, dict] = {}
    missing_days: list[str] = []
    incomplete_days: dict[str, list[str]] = {}
    amount_missing_days: list[str] = []
    for day in target_days:
        day_bars = meta_rows.get(day, [])
        source = _index_day_source(rows, day_bars)
        report = validate_index_minute60_day(
            day, day_bars, daily_map.get(day), source=source
        )
        if not day_bars:
            missing_days.append(day)
        elif not report["ok"]:
            incomplete_days[day] = list(report["issues"])
        if report.get("amount_missing"):
            amount_missing_days.append(day)
        days[day] = {
            "trade_date": day,
            "bar_count": len(day_bars),
            "expected_bars": INDEX_MINUTE60_EXPECTED_BARS,
            "bar_times": report["bar_times"],
            "missing_bar_times": report["missing_bar_times"],
            "complete_bars": report["complete_bars"],
            "issues": list(report["issues"]),
            "amount_missing": bool(report["amount_missing"]),
            "volume_matches_daily": report["volume_matches_daily"],
            "amount_matches_daily": report["amount_matches_daily"],
            "open_close_matches_daily": report["open_close_matches_daily"],
            "high_low_matches_daily": report["high_low_matches_daily"],
            "ohlc_matches_daily": report["ohlc_matches_daily"],
            "source": sorted(
                {str(b.get("source")) for b in day_bars if b.get("source")}
            ) or None,
            "ready": bool(day_bars) and report["ok"],
        }
    ready = bool(applicable and target_days and not missing_days and not incomplete_days)
    readiness = {
        "scope": "index",
        "ready": ready,
        "applicable": applicable,
        "in_window": applicable,
        "window_start": MINUTE60_WINDOW_START,
        "target_trade_date": trade_n,
        "target_days": target_days,
        "expected_bars_per_day": INDEX_MINUTE60_EXPECTED_BARS,
        "standard_bar_times": BAR_TIMES,
        "days": days,
        "missing_days": missing_days,
        "incomplete_days": incomplete_days,
        "amount_missing_days": amount_missing_days,
        "note": (
            "指数 60m 每交易日恒 4 根标准时刻（10:30/11:30/14:00/15:00），无停牌豁免；"
            "Tencent 回退行 amount=NULL 单列 amount_missing_days；"
            "窗口 20260101 前 applicable=false"
        ),
    }
    return {
        "status": "ok",
        "tool": tool,
        "params": params,
        "index_code": index_code,
        "index_name": INDEX_NAMES[index_code],
        "price_basis": "unadjusted_index",
        "amount_unit": AMOUNT_UNIT,
        "volume_unit": VOLUME_UNIT,
        "bar_time_format": "YYYYMMDDHHMMSSsss",
        "range": {"start": row_start, "end": row_end},
        "count": len(rows),
        "rows": rows,
        "readiness": readiness,
        "metadata": readiness,
    }


def _stock_metadata_days(
    trade_n: str | None,
    start_n: str | None,
    end_n: str | None,
    latest_row_day: str | None,
) -> tuple[list[str], str | None, str | None]:
    if trade_n:
        return [trade_n], trade_n, trade_n
    if start_n is not None or end_n is not None:
        hi = end_n or start_n
        lo = start_n or end_n
        return trading_days_between(cast(str, lo), cast(str, hi)), lo, hi
    if latest_row_day:
        return [latest_row_day], latest_row_day, latest_row_day
    return [], None, None


def _query_stock_rows_metadata(
    conn, query_code: str, target_days: Sequence[str]
) -> tuple[dict[str, list[dict]], dict[str, dict], list[str]]:
    if not target_days:
        return {}, {}, []
    lo, hi = target_days[0], target_days[-1]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, bar_time, open, high, low, close, volume,"
            " adjustment_status FROM stock_minute60_qfq"
            " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s"
            " ORDER BY trade_date, bar_time",
            (query_code, lo, hi),
        )
        day_bars: dict[str, list[dict]] = {}
        for day, bar_time, open_, high, low, close, volume, status in cur.fetchall():
            day_bars.setdefault(str(day), []).append({
                "bar_time": str(bar_time), "open": open_, "high": high,
                "low": low, "close": close, "volume": volume,
                "adjustment_status": status, "trade_date": str(day),
            })
        cur.execute(
            "SELECT trade_date, volume, tradestatus, adjustment_status"
            " FROM stock_daily_qfq WHERE stock_code=%s"
            " AND trade_date BETWEEN %s AND %s",
            (query_code, lo, hi),
        )
        daily = {
            str(day): {
                "trade_date": str(day), "volume": volume,
                "tradestatus": tradestatus,
                "adjustment_status": adjustment_status,
            }
            for day, volume, tradestatus, adjustment_status in cur.fetchall()
        }
        cur.execute(
            "SELECT DISTINCT adjustment_status FROM stock_minute60_qfq"
            " WHERE stock_code=%s AND adjustment_status IS NOT NULL"
            " AND trade_date BETWEEN %s AND %s",
            (query_code, lo, hi),
        )
        pending_reasons = sorted(str(r[0]) for r in cur.fetchall())
    return day_bars, daily, pending_reasons


def query_minute60_qfq(
    stock_code: str | None = None,
    aggregate: str | None = None,
    trade_date: str | None = None,
    start: str | None = None,
    end: str | None = None,
    limit: int = DEFAULT_STOCK_MINUTE60_LIMIT,
) -> dict:
    """个股 60m 只读查询：逐股行或 `aggregate="market"` 全市场服务端聚合。"""
    tool = "query_minute60_qfq"
    params = {
        "stock_code": stock_code, "aggregate": aggregate,
        "trade_date": trade_date, "start": start, "end": end, "limit": limit,
    }
    if aggregate is not None and aggregate != "market":
        return _error(tool, params, f"未知 aggregate: {aggregate!r}（可选: market）")
    if stock_code is None and aggregate is None:
        return _error(tool, params, "须指定 stock_code（逐股行）或 aggregate='market'（全市场聚合）")
    if stock_code is not None and aggregate is not None:
        return _error(tool, params, "stock_code 与 aggregate='market' 互斥")
    limit_n, err = _normalize_limit(tool, params, limit)
    if err:
        return err
    trade_n, err = _normalize_date_arg(tool, params, "trade_date", trade_date)
    if err:
        return err
    start_n, err = _normalize_date_arg(tool, params, "start", start)
    if err:
        return err
    end_n, err = _normalize_date_arg(tool, params, "end", end)
    if err:
        return err
    if start_n and end_n and start_n > end_n:
        return _error(tool, params, f"start({start_n}) 晚于 end({end_n})")
    if aggregate == "market":
        return _query_market_aggregate(tool, params, trade_n, cast(int, limit_n))
    try:
        query_code = to_thscode(cast(str, stock_code)).split(".", 1)[0]
    except (FetchError, ValueError, AttributeError) as exc:
        return _error(tool, params, str(exc))
    row_start = start_n or (trade_n if trade_n and start is None else None)
    row_end = end_n or (trade_n if trade_n and end is None else None)
    conn, db_err = connect()
    if db_err:
        return _error(tool, params, db_err)
    try:
        rows = select_stock_minute60_qfq_rows(
            conn, query_code, row_start, row_end, limit_n
        )
        latest_row_day = None
        if rows:
            latest_row_day = str(rows[-1]["trade_date"])
        elif not (trade_n or start_n or end_n):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT max(trade_date) FROM stock_minute60_qfq WHERE stock_code=%s",
                    (query_code,),
                )
                value = cur.fetchone()[0]
                latest_row_day = str(value) if value is not None else None
        target_days, meta_lo, meta_hi = _stock_metadata_days(
            trade_n, start_n, end_n, latest_row_day
        )
        day_bars, daily_map, pending_reasons = _query_stock_rows_metadata(
            conn, query_code, target_days
        )
    except Exception as exc:  # noqa: BLE001 - 工具层自描述错误
        return _error(tool, params, f"个股 60m 查询失败: {exc}", error_kind="query_failed")
    finally:
        conn.close()

    days: dict[str, dict] = {}
    missing_days: list[str] = []
    incomplete_days: dict[str, list[str]] = {}
    suspended_exempt_days: list[str] = []
    for day in target_days:
        bars = day_bars.get(day, [])
        daily = daily_map.get(day)
        suspended = bool(daily and daily.get("tradestatus") == 0)
        if not bars and suspended:
            suspended_exempt_days.append(day)
            days[day] = {
                "trade_date": day, "bar_count": 0,
                "expected_bars": INDEX_MINUTE60_EXPECTED_BARS,
                "bar_times": [], "missing_bar_times": BAR_TIMES,
                "complete_bars": False, "issues": [],
                "suspended_exempt": True, "ready": True,
            }
            continue
        if not bars:
            missing_days.append(day)
            days[day] = {
                "trade_date": day, "bar_count": 0,
                "expected_bars": INDEX_MINUTE60_EXPECTED_BARS,
                "bar_times": [], "missing_bar_times": BAR_TIMES,
                "complete_bars": False, "issues": ["day_missing"],
                "suspended_exempt": False, "ready": False,
            }
            continue
        check = _check_stock_bar_day(day, bars, daily)
        if not check["ok"]:
            incomplete_days[day] = list(check["issues"])
        days[day] = {
            "trade_date": day,
            "bar_count": check["bar_count"],
            "expected_bars": INDEX_MINUTE60_EXPECTED_BARS,
            "bar_times": check["bar_times"],
            "missing_bar_times": check["missing_bar_times"],
            "complete_bars": check["complete_bars"],
            "issues": check["issues"],
            "suspended_exempt": False,
            "ready": check["ok"] and not pending_reasons,
        }
    ready = (
        bool(target_days)
        and not missing_days
        and not incomplete_days
        and not pending_reasons
    )
    readiness = {
        "scope": "stock",
        "ready": ready,
        "stock_code": query_code,
        "target_trade_date": trade_n,
        "target_days": target_days,
        "expected_bars_per_day": INDEX_MINUTE60_EXPECTED_BARS,
        "standard_bar_times": BAR_TIMES,
        "days": days,
        "missing_days": missing_days,
        "incomplete_days": incomplete_days,
        "suspended_no_row_days": suspended_exempt_days,
        "suspended_exempt_days": suspended_exempt_days,
        "adjustment_pending": bool(pending_reasons),
        "pending_reasons": pending_reasons,
        "note": (
            "个股 60m 判据=有 bar 交易日 4 根标准时刻 + Σ4 volume 对日线 qfq "
            "（0.1%+1 手）；经日线 tradestatus=0 确认的停牌日 0 行不计缺口并单列；"
            "存在 adjustment_status pending 不判就绪"
        ),
    }
    return {
        "status": "ok",
        "tool": tool,
        "params": params,
        "mode": "rows",
        "stock_code": query_code,
        "price_basis": "qfq",
        "amount_unit": AMOUNT_UNIT,
        "volume_unit": VOLUME_UNIT,
        "range": {"start": row_start, "end": row_end},
        "count": len(rows),
        "rows": rows,
        "readiness": readiness,
        "metadata": readiness,
    }


def _is_bse(code: str) -> bool:
    return code[:1] in ("4", "8", "9")


def _tail_ratio(bars: Sequence[Mapping]) -> float | None:
    ordered = sorted(bars, key=lambda b: str(b.get("bar_time") or ""))
    suffixes = [_bar_suffix(str(b.get("bar_time") or "")) for b in ordered]
    if (
        len(ordered) != INDEX_MINUTE60_EXPECTED_BARS
        or any(s not in INDEX_MINUTE60_BAR_SUFFIXES for s in suffixes)
        or len(set(suffixes)) != INDEX_MINUTE60_EXPECTED_BARS
    ):
        return None
    try:
        volumes = [float(cast(Any, b.get("volume"))) for b in ordered]
    except (TypeError, ValueError):
        return None
    total = sum(volumes)
    if total <= 0:
        return None
    return volumes[-1] / total


def _bar_metrics(bars: Sequence[Mapping], daily: Mapping | None) -> dict | None:
    ordered = sorted(bars, key=lambda b: str(b.get("bar_time") or ""))
    suffixes = [_bar_suffix(str(b.get("bar_time") or "")) for b in ordered]
    if (
        len(ordered) != INDEX_MINUTE60_EXPECTED_BARS
        or any(s not in INDEX_MINUTE60_BAR_SUFFIXES for s in suffixes)
        or len(set(suffixes)) != INDEX_MINUTE60_EXPECTED_BARS
    ):
        return None
    try:
        opens = [float(cast(Any, b.get("open"))) for b in ordered]
        closes = [float(cast(Any, b.get("close"))) for b in ordered]
        volumes = [float(cast(Any, b.get("volume"))) for b in ordered]
    except (TypeError, ValueError):
        return None
    if any(v is None for v in opens + closes) or opens[0] <= 0:
        return None
    total_volume = sum(volumes)
    tail_ratio = volumes[-1] / total_volume if total_volume > 0 else None
    clv = None
    if daily is not None:
        high: float | None
        low: float | None
        close: float | None
        try:
            high = float(daily["high"])
            low = float(daily["low"])
            close = float(daily["close"])
        except (KeyError, TypeError, ValueError):
            high = low = close = None
        if high is not None and low is not None and close is not None and high > low:
            clv = (close - low) / (high - low)
    return {
        "first_hour_return": closes[0] / opens[0] - 1.0,
        "return_1030_1130": closes[1] / closes[0] - 1.0 if closes[0] else None,
        "return_1130_1400": closes[2] / closes[1] - 1.0 if closes[1] else None,
        "return_1400_1500": closes[3] / closes[2] - 1.0 if closes[2] else None,
        "tail_volume_ratio": tail_ratio,
        "close_clv": clv,
    }


def _query_market_aggregate(
    tool: str, params: dict, trade_n: str | None, limit_n: int
) -> dict:
    conn, db_err = connect()
    if db_err:
        return _error(tool, params, db_err)
    try:
        with conn.cursor() as cur:
            if trade_n is None:
                cur.execute("SELECT max(trade_date) FROM stock_minute60_qfq")
                value = cur.fetchone()[0]
                target = str(value) if value is not None else None
            else:
                target = trade_n
            if target is None:
                readiness = {
                    "scope": "market", "trade_date": None, "ready": False,
                    "applicable": False, "in_window": False,
                    "window_start": MINUTE60_WINDOW_START,
                    "universe_symbols": 0, "eligible_symbols": 0,
                    "covered_symbols": 0, "missing_symbols": 0,
                    "suspended_exempt": 0, "coverage_ratio": None,
                    "threshold": MARKET_MIN_COVERAGE,
                    "threshold_note": "工程阈值、待验证",
                    "pending_symbols": 0, "pending_reasons": [],
                    "missing_symbol_codes": [],
                    "data_gaps": ["minute60_not_backfilled", "minute60_layer_not_ready"],
                }
                return {
                    "status": "ok", "tool": tool, "params": params,
                    "mode": "aggregate", "aggregate": "market",
                    "trade_date": None, "count": 0, "rows_returned": False,
                    "readiness": readiness, "metadata": readiness,
                    "metrics": {}, "data_gaps": readiness["data_gaps"],
                }
            applicable = target >= MINUTE60_WINDOW_START
            cur.execute(
                "SELECT stock_code, volume, high, low, close, tradestatus,"
                " adjustment_status FROM stock_daily_qfq"
                " WHERE trade_date=%s AND left(stock_code,1) NOT IN ('4','8','9')",
                (target,),
            )
            universe = {
                str(row[0]): {
                    "stock_code": str(row[0]), "volume": row[1],
                    "high": row[2], "low": row[3], "close": row[4],
                    "tradestatus": row[5],
                    "adjustment_status": row[6],
                    "trade_date": target,
                }
                for row in cur.fetchall()
            }
            prior_dates: list[str] = []
            day = target
            for _ in range(20):
                day = prev_trading_day(day)
                prior_dates.append(day)
            prior_dates.reverse()
            all_dates = prior_dates + [target]
            cur.execute(
                "SELECT stock_code, trade_date, bar_time, open, high, low, close,"
                " volume, adjustment_status FROM stock_minute60_qfq"
                " WHERE trade_date = ANY(%s)"
                " AND left(stock_code,1) NOT IN ('4','8','9')"
                " ORDER BY stock_code, trade_date, bar_time",
                (all_dates,),
            )
            bars_by_stock_day: dict[str, dict[str, list[dict]]] = {}
            for row in cur.fetchall():
                code = str(row[0])
                day_key = str(row[1])
                bars_by_stock_day.setdefault(code, {}).setdefault(day_key, []).append({
                    "stock_code": code, "trade_date": day_key,
                    "bar_time": str(row[2]), "open": row[3], "high": row[4],
                    "low": row[5], "close": row[6], "volume": row[7],
                    "adjustment_status": row[8],
                })
    except Exception as exc:  # noqa: BLE001 - 工具层自描述错误
        return _error(tool, params, f"全市场 60m 聚合查询失败: {exc}", error_kind="query_failed")
    finally:
        conn.close()

    covered: list[str] = []
    suspended_exempt: list[str] = []
    missing: list[str] = []
    incomplete: list[str] = []
    pending_symbols: list[str] = []
    pending_reasons: set[str] = set()
    metric_rows: list[dict] = []
    first_hour: list[float] = []
    r1: list[float] = []
    r2: list[float] = []
    r3: list[float] = []
    tail_ratios: list[float] = []
    tail_vs_20d: list[float] = []
    clvs: list[float] = []
    clv_nulls = 0
    for code, daily in universe.items():
        stock_days = bars_by_stock_day.get(code, {})
        target_bars = stock_days.get(target, [])
        suspended = daily.get("tradestatus") == 0
        pending = bool(daily.get("adjustment_status")) or any(
            bar.get("adjustment_status")
            for day_bars in stock_days.values()
            for bar in day_bars
        )
        if pending:
            pending_symbols.append(code)
            pending_reasons.update(
                str(bar.get("adjustment_status"))
                for day_bars in stock_days.values()
                for bar in day_bars
                if bar.get("adjustment_status")
            )
            if daily.get("adjustment_status"):
                pending_reasons.add(str(daily["adjustment_status"]))
        if not target_bars:
            if suspended:
                suspended_exempt.append(code)
                continue
            missing.append(code)
            continue
        check = _check_stock_bar_day(target, target_bars, daily)
        if not check["complete_bars"] or check["volume_matches_daily"] is not True:
            incomplete.append(code)
            continue
        if pending:
            continue
        metrics = _bar_metrics(target_bars, daily)
        if metrics is None:
            incomplete.append(code)
            continue
        covered.append(code)
        if metrics["first_hour_return"] is not None:
            first_hour.append(metrics["first_hour_return"])
        for key, bucket in (
            ("return_1030_1130", r1),
            ("return_1130_1400", r2),
            ("return_1400_1500", r3),
        ):
            if metrics[key] is not None:
                bucket.append(metrics[key])
        if metrics["tail_volume_ratio"] is not None:
            tail_ratios.append(metrics["tail_volume_ratio"])
        if metrics["close_clv"] is None:
            clv_nulls += 1
        else:
            clvs.append(metrics["close_clv"])
        prior_ratios: list[float] = []
        for prior in prior_dates:
            ratio = _tail_ratio(stock_days.get(prior, []))
            if ratio is None:
                prior_ratios = []
                break
            prior_ratios.append(ratio)
        if len(prior_ratios) == 20 and metrics["tail_volume_ratio"] is not None:
            prior_mean = statistics.mean(prior_ratios)
            ratio_vs = (
                metrics["tail_volume_ratio"] / prior_mean
                if prior_mean > 0 else None
            )
            if ratio_vs is not None:
                tail_vs_20d.append(ratio_vs)
            metrics["tail_volume_ratio_20d_mean"] = prior_mean
            metrics["tail_volume_ratio_vs_20d"] = ratio_vs
        else:
            metrics["tail_volume_ratio_20d_mean"] = None
            metrics["tail_volume_ratio_vs_20d"] = None
        metric_rows.append(metrics)

    eligible = max(len(universe) - len(suspended_exempt), 0)
    coverage_ratio = len(covered) / eligible if eligible > 0 else 0.0
    ready = bool(
        applicable
        and eligible > 0
        and coverage_ratio >= MARKET_MIN_COVERAGE
        and not pending_symbols
    )
    data_gaps: list[str] = []
    if not applicable or not covered:
        data_gaps.append("minute60_not_backfilled")
    if missing:
        data_gaps.append("minute60_day_missing")
    if incomplete or pending_symbols:
        data_gaps.append("minute60_incomplete")
    if not ready:
        data_gaps.append("minute60_layer_not_ready")
    data_gaps = list(dict.fromkeys(data_gaps))

    def _return_metric(values: list[float]) -> dict:
        out = _mean_median(values)
        out["positive_ratio"] = (
            _round(sum(1 for v in values if v > 0) / len(values), 6)
            if values else None
        )
        return out

    tail_metric = _mean_median(tail_ratios)
    if tail_vs_20d:
        tail_metric["mean_ratio_vs_20d"] = _round(statistics.mean(tail_vs_20d))
        tail_metric["above_20d_ratio"] = _round(
            sum(1 for v in tail_vs_20d if v > 1.0) / len(tail_vs_20d), 6
        )
        tail_metric["vs_20d_sample_count"] = len(tail_vs_20d)
    else:
        tail_metric["mean_ratio_vs_20d"] = None
        tail_metric["above_20d_ratio"] = None
        tail_metric["vs_20d_sample_count"] = 0
    clv_metric = _mean_median(clvs)
    clv_metric["low_clv_ratio"] = (
        _round(sum(1 for v in clvs if v <= 0.1) / len(clvs), 6) if clvs else None
    )
    clv_metric["null_count"] = clv_nulls

    readiness = {
        "scope": "market",
        "trade_date": target,
        "ready": ready,
        "applicable": applicable,
        "in_window": applicable,
        "window_start": MINUTE60_WINDOW_START,
        "threshold": MARKET_MIN_COVERAGE,
        "threshold_note": "工程阈值、待验证（ADR 0036 §5）",
        "universe_symbols": len(universe),
        "eligible_symbols": eligible,
        "covered_symbols": len(covered),
        "missing_symbols": len(missing),
        "incomplete_symbols": len(incomplete),
        "suspended_exempt": len(suspended_exempt),
        "pending_symbols": len(pending_symbols),
        "pending_reasons": sorted(pending_reasons),
        "coverage_ratio": _round(coverage_ratio, 6),
        "missing_symbol_codes": sorted(missing)[:200],
        "missing_symbol_codes_truncated": len(missing) > 200,
        "data_gaps": data_gaps,
    }
    return {
        "status": "ok",
        "tool": tool,
        "params": params,
        "mode": "aggregate",
        "aggregate": "market",
        "trade_date": target,
        "price_basis": "qfq",
        "amount_unit": AMOUNT_UNIT,
        "volume_unit": VOLUME_UNIT,
        "rows_returned": False,
        "count": len(metric_rows),
        "readiness": readiness,
        "metadata": readiness,
        "data_gaps": data_gaps,
        "metrics": {
            "first_hour_return": _return_metric(first_hour),
            "return_1030_1130": _return_metric(r1),
            "return_1130_1400": _return_metric(r2),
            "return_1400_1500": _return_metric(r3),
            "tail_volume_ratio": tail_metric,
            "close_clv": clv_metric,
        },
        "metric_basis": {
            "note": _METRIC_NOTE,
            "first_hour_return": "10:30 bar close / 当日首根 bar open - 1",
            "return_1030_1130": "bar2.close / bar1.close - 1",
            "return_1130_1400": "bar3.close / bar2.close - 1",
            "return_1400_1500": "bar4.close / bar3.close - 1",
            "tail_volume_ratio": (
                "bar4.volume / Σ4 bar.volume；mean_ratio_vs_20d=各股自身"
                "近 20 个交易日尾盘量占比均值之比（20 日须全有 4 根有效 bar）"
            ),
            "close_clv": (
                "日线 (close-low)/(high-low)；high==low 输出 null 标一字，"
                "不由 60m 反推"
            ),
        },
    }
