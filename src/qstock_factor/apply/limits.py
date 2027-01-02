"""精确涨跌停价与分段涨跌幅规则（Spec §5.4.1，`cn_limit_bands_v1`）。

注意：限价计算全部使用 ``Decimal`` 与 ``ROUND_HALF_UP`` 到 0.01 元，不经过二进制浮点误差后再舍入。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

LIMIT_RULE_TABLE_VERSION = "cn_limit_bands_v1"
LIMIT_DETECTION_MODES = ("exact_raw_limit_price", "ratio_approx_degraded")
RATIO_APPROX_OFFSET = Decimal("0.002")
_CENT = Decimal("0.01")


def _bare6(code: str) -> str:
    s = str(code).strip()
    if "." in s:
        parts = s.split(".")
        if len(parts[0]) == 2:
            return parts[1].zfill(6)
        return parts[0].zfill(6)
    return s.zfill(6)


def _bool_st(v: Any) -> bool:
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(int(v)) if not (isinstance(v, float) and math.isnan(v)) else False
    return str(v).strip() in ("1", "true", "True", "ST", "st")


def limit_band_ratio(stock_code: str, *, is_st: Any, trade_date: str) -> Decimal:
    """按板块前缀与 ``isST`` 及生效日期返回精确 Decimal 幅度（0.10 / 0.20 / 0.05）。"""

    code = _bare6(stock_code)
    d = str(trade_date)[:10]
    st = _bool_st(is_st)
    if code.startswith(("300", "301")):
        return Decimal("0.10") if d < "2020-08-24" else Decimal("0.20")
    if code.startswith("688"):
        return Decimal("0.20")
    if code.startswith(("60", "000", "001", "002", "003", "00")):
        if st:
            return Decimal("0.05") if d < "2026-07-06" else Decimal("0.10")
        return Decimal("0.10")
    raise ValueError(f"cn_limit_bands_v1 未覆盖的证券代码前缀: {stock_code!r} (bare={code!r})")


def _valid_price(v: Any) -> bool:
    if v is None:
        return False
    try:
        f = float(v)
    except (TypeError, ValueError):
        return False
    return math.isfinite(f) and f > 0


def exact_limit_prices(preclose_raw: Any, *, lim: Decimal | str) -> dict[str, Any]:
    """用 Decimal 精确计算涨停/跌停价并 ROUND_HALF_UP 到分；preclose 缺失/非正返回保守标志。"""

    lim_dec = lim if isinstance(lim, Decimal) else Decimal(str(lim))
    if not _valid_price(preclose_raw):
        return {"limit_up_raw": None, "limit_down_raw": None, "exact": False, "missing_preclose": True}
    try:
        pc = Decimal(str(preclose_raw))
        up = (pc * (Decimal(1) + lim_dec)).quantize(_CENT, rounding=ROUND_HALF_UP)
        dn = (pc * (Decimal(1) - lim_dec)).quantize(_CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError(f"preclose/limit 无法精确换算 Decimal: {preclose_raw!r}") from exc
    return {
        "limit_up_raw": float(up),
        "limit_down_raw": float(dn),
        "exact": True,
        "missing_preclose": False,
    }


def limit_detection_for_day(
    stock_codes: Sequence[str],
    preclose_raw: Sequence[float | None],
    open_raw: Sequence[float | None],
    is_st: Sequence[Any],
    *,
    trade_date: str,
    mode: str = "exact_raw_limit_price",
) -> dict[str, Any]:
    """单交易日限价与降级比例口径结果（供 LP 交易锁与统计消费）。"""

    if mode not in LIMIT_DETECTION_MODES:
        raise ValueError(f"未知 limit_detection_mode: {mode!r}")
    n = len(stock_codes)
    limit_up: list[float | None] = [None] * n
    limit_down: list[float | None] = [None] * n
    missing_locked: list[bool] = [False] * n
    ratio_open: list[float | None] = [None] * n
    ratio_thresh: list[float | None] = [None] * n
    n_missing = 0

    for i in range(n):
        lim = limit_band_ratio(stock_codes[i], is_st=is_st[i], trade_date=trade_date)
        pc = preclose_raw[i] if i < len(preclose_raw) else None
        op = open_raw[i] if i < len(open_raw) else None
        if pc is not None and op is not None and _valid_price(pc) and _valid_price(op):
            ratio_open[i] = float(op) / float(pc)
        ratio_thresh[i] = float(lim - RATIO_APPROX_OFFSET)
        if mode == "exact_raw_limit_price":
            ex = exact_limit_prices(pc, lim=lim)
            limit_up[i] = ex["limit_up_raw"]
            limit_down[i] = ex["limit_down_raw"]
            if ex["missing_preclose"]:
                missing_locked[i] = True
                n_missing += 1

    degraded = mode != "exact_raw_limit_price"
    return {
        "limit_detection_mode": mode,
        "limit_rule_table_version": LIMIT_RULE_TABLE_VERSION,
        "degraded": degraded,
        "main_acceptance_eligible": mode == "exact_raw_limit_price",
        "main_acceptance_clean_set": (not degraded and n_missing == 0),
        "limit_up": limit_up,
        "limit_down": limit_down,
        "missing_preclose_locked": missing_locked,
        "n_limit_price_missing_locked": n_missing,
        "open_over_preclose_ratio": ratio_open,
        "ratio_approx_threshold_offset": float(RATIO_APPROX_OFFSET),
        "ratio_approx_threshold": ratio_thresh,
    }
