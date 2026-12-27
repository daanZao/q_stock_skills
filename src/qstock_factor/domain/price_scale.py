"""`input_base_400_v1` 价格尺度与 VWAP/RET 纯函数（Spec #459 C6、§3.4，ADR 0041）。

铁律：
- 固定公共锚 `P_qfq(u) = raw_price(u) * m_common(u)` 用于 164 个不含 `DELTA(` 算子的因子。
- 27 个含 `DELTA(` 因子在信号日 `t` 对整条窗口价格叶子统一除以当日常数 `m_common(t)`：
  `P_asof(u; t) = P_qfq(u) / m_common(t)`（不是每行各自除以 `m(u)`，否则 `DELAY` 串尺度）。
- `VWAP_raw` 万元/股：`amount_wan * 10000 / volume_shares`；元/股：`amount_yuan / volume_shares`（不乘 10000）。
- `VOLUME`、`AMOUNT`（万元）保持原始量纲；`RET = close_qfq / preclose_qfq - 1 = raw_close / raw_preclose - 1`。
"""
from __future__ import annotations

import numpy as np

PRICE_LEAF_NAMES = ("OPEN", "HIGH", "LOW", "CLOSE", "VWAP")


def _clean(arr: np.ndarray) -> np.ndarray:
    a = np.asarray(arr, dtype=np.float64)
    if np.isinf(a).any():
        return np.where(np.isinf(a), np.nan, a)
    return a


def _vwap_raw_impl(
    amount: np.ndarray,
    volume: np.ndarray,
    *,
    unit_multiplier: float,
    tradestatus: np.ndarray | None,
) -> np.ndarray:
    amt = np.asarray(amount, dtype=np.float64)
    vol = np.asarray(volume, dtype=np.float64)
    amt, vol = np.broadcast_arrays(amt, vol)
    ok = np.isfinite(amt) & np.isfinite(vol) & (vol > 0.0)
    if tradestatus is not None:
        ts = np.asarray(tradestatus, dtype=np.float64)
        ok = ok & np.isfinite(ts) & (ts != 0.0)
    safe_vol = np.where(vol > 0.0, vol, 1.0)
    out = np.where(ok, amt * unit_multiplier / safe_vol, np.nan)
    return _clean(out)


def vwap_raw_wan_yuan(
    amount_wan: np.ndarray,
    volume: np.ndarray,
    tradestatus: np.ndarray | None = None,
) -> np.ndarray:
    """库内万元 + 股口径：`VWAP_raw = amount_wan * 10000 / volume_shares`。"""
    return _vwap_raw_impl(amount_wan, volume, unit_multiplier=10000.0, tradestatus=tradestatus)


def vwap_raw_yuan(
    amount_yuan: np.ndarray,
    volume: np.ndarray,
    tradestatus: np.ndarray | None = None,
) -> np.ndarray:
    """baostock raw 响应元 + 股口径：`VWAP_raw = amount_yuan / volume_shares`（不可再乘 10000）。"""
    return _vwap_raw_impl(amount_yuan, volume, unit_multiplier=1.0, tradestatus=tradestatus)


def compute_vwap_raw(
    amount: np.ndarray,
    volume: np.ndarray,
    *,
    amount_unit: str = "wan_yuan",
    tradestatus: np.ndarray | None = None,
) -> np.ndarray:
    if amount_unit == "wan_yuan":
        return vwap_raw_wan_yuan(amount, volume, tradestatus=tradestatus)
    if amount_unit == "yuan":
        return vwap_raw_yuan(amount, volume, tradestatus=tradestatus)
    raise ValueError(f"未知 amount_unit={amount_unit!r}（仅支持 'wan_yuan' 或 'yuan'）")


def _valid_multiplier(m_common: np.ndarray) -> np.ndarray:
    m = np.asarray(m_common, dtype=np.float64)
    return np.isfinite(m) & (m > 0.0)


def scale_vwap_to_qfq(vwap_raw: np.ndarray, m_common: np.ndarray) -> np.ndarray:
    v = np.asarray(vwap_raw, dtype=np.float64)
    ok_m = _valid_multiplier(m_common)
    m = np.asarray(m_common, dtype=np.float64)
    return _clean(np.where(ok_m & np.isfinite(v), v * np.where(ok_m, m, 1.0), np.nan))


def build_common_price_base(
    *,
    raw_open: np.ndarray,
    raw_high: np.ndarray,
    raw_low: np.ndarray,
    raw_close: np.ndarray,
    vwap_raw: np.ndarray,
    m_common: np.ndarray,
    volume: np.ndarray,
    amount_wan: np.ndarray,
    tradestatus: np.ndarray | None = None,
) -> dict[str, np.ndarray]:
    """构造固定公共锚 qfq 价格叶子 + 原始量额基础面板（`AMOUNT` 单位万元）。"""
    ok_m = _valid_multiplier(m_common)
    m = np.asarray(m_common, dtype=np.float64)
    active = np.ones(m.shape, dtype=bool) if tradestatus is None else (np.asarray(tradestatus) != 0)
    price_ok = ok_m & active

    def _q(raw: np.ndarray) -> np.ndarray:
        r = np.asarray(raw, dtype=np.float64)
        return _clean(np.where(price_ok & np.isfinite(r), r * np.where(ok_m, m, 1.0), np.nan))

    vwap_raw_clean = _clean(np.asarray(vwap_raw, dtype=np.float64))
    vwap_qfq = _clean(
        np.where(price_ok & np.isfinite(vwap_raw_clean), vwap_raw_clean * np.where(ok_m, m, 1.0), np.nan)
    )
    return {
        "OPEN": _q(raw_open),
        "HIGH": _q(raw_high),
        "LOW": _q(raw_low),
        "CLOSE": _q(raw_close),
        "VWAP": vwap_qfq,
        "VOLUME": np.asarray(volume, dtype=np.float64).copy(),
        "AMOUNT": np.asarray(amount_wan, dtype=np.float64).copy(),
    }


def build_asof_base_inputs(
    common_base: dict[str, np.ndarray],
    m_common: np.ndarray,
    t: int,
) -> dict[str, np.ndarray]:
    """对截至信号日 `t` 的窗口基础面板，把 5 个价格叶子统一除以当日常数 `m_common(t)`。"""
    m_row = np.asarray(m_common, dtype=np.float64)[int(t)]
    ok_m = np.isfinite(m_row) & (m_row > 0.0)
    inv_mt = np.where(ok_m, 1.0 / np.where(ok_m, m_row, 1.0), np.nan).reshape(1, -1)
    out: dict[str, np.ndarray] = {k: np.asarray(v, dtype=np.float64) for k, v in common_base.items()}
    for key in PRICE_LEAF_NAMES:
        out[key] = _clean(common_base[key] * inv_mt)
    return out


def compute_ret(
    *,
    raw_close: np.ndarray,
    preclose_raw: np.ndarray,
    m_common: np.ndarray | None = None,
    tradestatus: np.ndarray | None = None,
) -> np.ndarray:
    """`RET = close_qfq / preclose_qfq - 1 = raw_close / raw_preclose - 1`（同日乘数抵消）。"""
    rc = np.asarray(raw_close, dtype=np.float64)
    pc = np.asarray(preclose_raw, dtype=np.float64)
    ok = np.isfinite(rc) & np.isfinite(pc) & (pc > 0.0)
    if tradestatus is not None:
        ts = np.asarray(tradestatus, dtype=np.float64)
        ok &= np.isfinite(ts) & (ts != 0.0)
    out = np.where(ok, rc / np.where(pc > 0.0, pc, 1.0) - 1.0, np.nan)
    _ = m_common  # 尺度乘数在分子分母同日抵消；保留参数位显式表明口径无关锚尺度
    return _clean(out)


def scale_price_leaves_for_expression(
    common_price_leaves: dict[str, np.ndarray],
    *,
    is_delta_factor: bool,
    m_common: np.ndarray | None = None,
    t: int | None = None,
) -> dict[str, np.ndarray]:
    """供表达式级求值返回当前信号日尺度下的 5 个价格叶子（非 DELTA 用公共锚，DELTA 用 as-of-t）。"""
    out = dict(common_price_leaves)
    if is_delta_factor:
        if m_common is None or t is None:
            raise ValueError("as-of-t 价格尺度需要 m_common 与信号日索引 t")
        scaled = build_asof_base_inputs(common_price_leaves, m_common, t)
        for k in PRICE_LEAF_NAMES:
            out[k] = scaled[k]
    return out
