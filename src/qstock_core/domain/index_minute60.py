"""指数 60 分钟线纯契约与校验（Spec #431 T11/T12；ADR 0039）。

不依赖数据库/入口包：CLI 适配器、写前校验、coverage 与 MCP 只读元数据共用
同一份标准时刻、单位/对拍容差和 source 取值，避免口径漂移。
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Mapping, Sequence, cast

INDEX_MINUTE60_WINDOW_START = "20260101"
INDEX_MINUTE60_BAR_SUFFIXES = ("103000000", "113000000", "140000000", "150000000")
INDEX_MINUTE60_STANDARD_TIMES = ("10:30", "11:30", "14:00", "15:00")
INDEX_MINUTE60_EXPECTED_BARS = 4
INDEX_MINUTE60_SOURCES = ("sina", "tencent")
# 2026-12-27 全窗口实测（qstock_prod 20260101–20261225 共 238 交易日）：开收最大
# |Δ| 0.694 点（相对 0.017%，000001 20260625）、高低最大 |Δ| 0.02 点（000300
# 20261103）、Sina 20260625 多指数 volume 偏约 3.5%–4.2%（最大 000852 -4.166%，
# amount 正常）。用户 2026-12-27 决定：开收 99.9%一致（相对 0.1%）、高低 99%
# 一致（相对 1%）；volume 初定 2%，后接受 20260625 差额放宽至 5%（另加绝对
# 1 手尾差）；均为工程阈值、待验证。
INDEX_MINUTE60_OPEN_CLOSE_REL_TOLERANCE = 0.001
INDEX_MINUTE60_HIGH_LOW_REL_TOLERANCE = 0.01
INDEX_MINUTE60_VOLUME_REL_TOLERANCE = 0.05
INDEX_MINUTE60_VOLUME_ABS_TOLERANCE = 100.0
INDEX_MINUTE60_AMOUNT_REL_TOLERANCE = 0.001
INDEX_MINUTE60_AMOUNT_ABS_TOLERANCE = 1.0
INDEX_MINUTE60_FIELDS = (
    "index_code",
    "trade_date",
    "bar_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "source",
)


def normalize_sina_bar_time(day: object) -> str | None:
    """新浪 `YYYY-MM-DD HH:MM:SS` → 规范 17 位 `YYYYMMDDHHMMSSsss`。"""
    if not isinstance(day, str):
        return None
    try:
        dt = datetime.strptime(day.strip(), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return dt.strftime("%Y%m%d%H%M%S") + "000"


def normalize_tencent_bar_time(raw: object) -> str | None:
    """腾讯 `YYYYMMDDHHMM` → 规范 17 位 `YYYYMMDDHHMMSSsss`（补 00 秒 000 毫秒）。"""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if len(text) != 12 or not text.isdigit():
        return None
    return text + "00000"


def bar_time_display(bar_time: str) -> str:
    """17 位 bar_time → `HH:MM`（仅标准时刻有业务意义）。"""
    if not isinstance(bar_time, str) or len(bar_time) != 17 or not bar_time.isdigit():
        return str(bar_time)
    return f"{bar_time[8:10]}:{bar_time[10:12]}"


def validate_index_minute60_day(
    trade_date: str,
    bars: Sequence[Mapping],
    daily: Mapping | None,
    *,
    source: str,
) -> dict:
    """校验单指数单交易日的 4 根标准 60m bar 与 `index_daily` 对拍。

    返回结构化结果（纯函数，不写库）：
    - `complete_bars`：恰 4 根且时刻为 4 个标准收盘时刻；
    - `issues`：硬问题列表（bar 缺失/非标准/价格或量无效/无日线参考/量或额超差）；
    - `amount_missing`：`source='tencent'` 的全部 bar amount 为空时允许并披露；
    - `ok`：可用于写库/就绪（Tencent 允许 amount 缺失，其余硬问题一律 False）。
    """
    expected_suffixes = set(INDEX_MINUTE60_BAR_SUFFIXES)
    ordered = sorted(bars, key=lambda bar: str(bar.get("bar_time") or ""))
    issues: list[str] = []
    suffixes: list[str] = []
    invalid_bar_times: list[str] = []
    seen_suffixes: set[str] = set()
    duplicate_suffixes: set[str] = set()
    for bar in ordered:
        bar_time = str(bar.get("bar_time") or "")
        if len(bar_time) != 17 or not bar_time.isdigit() or bar_time[:8] != trade_date:
            invalid_bar_times.append(bar_time)
            continue
        suffix = bar_time[8:]
        suffixes.append(suffix)
        if suffix in seen_suffixes:
            duplicate_suffixes.add(suffix)
        seen_suffixes.add(suffix)
    missing_suffixes = [
        suffix for suffix in INDEX_MINUTE60_BAR_SUFFIXES if suffix not in seen_suffixes
    ]
    unexpected_suffixes = [s for s in sorted(seen_suffixes) if s not in expected_suffixes]
    bar_count = len(ordered)
    complete_bars = (
        bar_count == INDEX_MINUTE60_EXPECTED_BARS
        and len(invalid_bar_times) == 0
        and len(duplicate_suffixes) == 0
        and len(missing_suffixes) == 0
        and len(unexpected_suffixes) == 0
    )
    if not complete_bars:
        issues.append("incomplete_bars")

    prices: dict[str, float | None] = {}
    for field in ("open", "high", "low", "close"):
        value = None
        if ordered:
            raw = (
                ordered[0].get("open")
                if field == "open"
                else ordered[-1].get("close")
                if field == "close"
                else max((cast(Any, b.get("high")) for b in ordered), default=None)
                if field == "high"
                else min((cast(Any, b.get("low")) for b in ordered), default=None)
            )
            try:
                number = float(raw) if raw is not None else None
                if number is not None and math.isfinite(number) and number >= 0:
                    value = number
            except (TypeError, ValueError):
                value = None
        prices[field] = value
    valid_prices = all(v is not None for v in prices.values())
    if not valid_prices:
        issues.append("invalid_prices")

    volumes: list[int] = []
    volume_ok = True
    for bar in ordered:
        raw = bar.get("volume")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            volume_ok = False
            break
        if not math.isfinite(float(raw)) or int(raw) != raw or raw < 0:
            volume_ok = False
            break
        volumes.append(int(raw))
    volume = sum(volumes) if volumes else None
    if not volume_ok or volume is None:
        issues.append("invalid_volume")

    amount_values: list[float | None] = []
    for bar in ordered:
        raw = bar.get("amount")
        if raw is None:
            amount_values.append(None)
            continue
        try:
            number = float(raw)
        except (TypeError, ValueError):
            number = None
        if number is None or not math.isfinite(number) or number < 0:
            amount_values.append(None)
        else:
            amount_values.append(number)
    all_amount_missing = bool(ordered) and all(v is None for v in amount_values)
    any_amount_missing = any(v is None for v in amount_values)
    amount = None if any_amount_missing else sum(v for v in amount_values if v is not None)
    amount_missing = all_amount_missing
    if any_amount_missing and not all_amount_missing:
        issues.append("amount_incomplete")
    if all_amount_missing and source != "tencent":
        issues.append("amount_missing")

    daily_reference = bool(daily)
    volume_matches_daily: bool | None = None
    amount_matches_daily: bool | None = None
    open_close_matches_daily: bool | None = None
    high_low_matches_daily: bool | None = None
    ohlc_matches_daily: bool | None = None
    if not daily_reference:
        issues.append("reference_missing")
    else:
        daily_ref = cast(Any, daily)
        try:
            daily_volume = int(daily_ref.get("volume"))
        except (TypeError, ValueError):
            daily_volume = None
        if daily_volume is None or not volume_ok or volume is None:
            volume_matches_daily = False
        else:
            tolerance = (
                abs(daily_volume) * INDEX_MINUTE60_VOLUME_REL_TOLERANCE
                + INDEX_MINUTE60_VOLUME_ABS_TOLERANCE
            )
            volume_matches_daily = abs(volume - daily_volume) <= tolerance
        if not volume_matches_daily:
            issues.append("volume_mismatch")

        if source == "tencent" and amount_missing:
            amount_matches_daily = None
        else:
            try:
                daily_amount = (
                    float(daily_ref.get("amount"))
                    if daily_ref.get("amount") is not None
                    else None
                )
            except (TypeError, ValueError):
                daily_amount = None
            if daily_amount is None or amount is None:
                amount_matches_daily = False
            else:
                tolerance = (
                    abs(daily_amount) * INDEX_MINUTE60_AMOUNT_REL_TOLERANCE
                    + INDEX_MINUTE60_AMOUNT_ABS_TOLERANCE
                )
                amount_matches_daily = abs(amount - daily_amount) <= tolerance
            if not amount_matches_daily:
                issues.append("amount_mismatch")

        if valid_prices:
            try:
                daily_prices = {
                    key: float(daily_ref[key]) if daily_ref.get(key) is not None else None
                    for key in ("open", "high", "low", "close")
                }
            except (KeyError, TypeError, ValueError):
                daily_prices = {}
            def _rel_match(key: str, rel: float) -> bool:
                ref = daily_prices.get(key)
                val = prices.get(key)
                if ref is None or val is None:
                    return False
                return abs(float(val) - float(ref)) <= abs(float(ref)) * rel + 1e-9

            open_close_matches_daily = bool(daily_prices) and all(
                _rel_match(key, INDEX_MINUTE60_OPEN_CLOSE_REL_TOLERANCE)
                for key in ("open", "close")
            )
            if not open_close_matches_daily:
                issues.append("open_close_mismatch")
            high_low_matches_daily = bool(daily_prices) and all(
                _rel_match(key, INDEX_MINUTE60_HIGH_LOW_REL_TOLERANCE)
                for key in ("high", "low")
            )
            if not high_low_matches_daily:
                issues.append("high_low_mismatch")
            ohlc_matches_daily = bool(
                open_close_matches_daily and high_low_matches_daily
            )

    return {
        "trade_date": trade_date,
        "bar_count": bar_count,
        "expected_bars": INDEX_MINUTE60_EXPECTED_BARS,
        "bar_times": [bar_time_display(str(b.get("bar_time") or "")) for b in ordered],
        "missing_bar_times": [bar_time_display(trade_date + s) for s in missing_suffixes],
        "unexpected_bar_times": [bar_time_display(trade_date + s) for s in unexpected_suffixes],
        "invalid_bar_times": invalid_bar_times,
        "duplicate_bar_times": [bar_time_display(trade_date + s) for s in sorted(duplicate_suffixes)],
        "complete_bars": complete_bars,
        "prices": prices,
        "volume": volume,
        "amount": amount,
        "amount_missing": amount_missing,
        "daily_reference": daily_reference,
        "open_close_matches_daily": open_close_matches_daily,
        "high_low_matches_daily": high_low_matches_daily,
        "ohlc_matches_daily": ohlc_matches_daily,
        "volume_matches_daily": volume_matches_daily,
        "amount_matches_daily": amount_matches_daily,
        "issues": issues,
        "ok": not issues and complete_bars,
    }
