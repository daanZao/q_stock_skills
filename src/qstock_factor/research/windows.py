"""T7 (#469) 收益标签与 `T+K_max` 共享窗口选择（Spec #459 §1.3 / §4.4 / §4.5）。

本模块的 `select_factor_return_window` 是全仓唯一共享窗口选择函数：T7 研究与后续 T8 `apply`
均直接引用本函数，禁止复制粘贴出第二份 `T+K_max` 实现。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np

DEFAULT_LOOKBACK_T = 250
DEFAULT_MAX_MISSING_SLOTS = 20


@dataclass(frozen=True)
class WindowSelection:
    """一次 `t0, h` 的 `T+K_max` 窗口诊断与 `μ̂_f`。"""

    t0: str
    h: int
    warmup_status: str  # "ready" | "warmup_incomplete"
    mu_hat_f: np.ndarray
    selected_exposure_indices: tuple[int, ...]
    selected_exposure_dates: tuple[str, ...]
    window_expected_days: int
    valid_factor_return_days: int
    window_calendar_span: int
    window_earliest_exposure_date: str | None
    n_skipped_missing_slots: int
    s_max_index: int

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["mu_hat_f"] = [float(v) if np.isfinite(v) else None for v in self.mu_hat_f]
        return d


def _apply_holdout_mask(
    R: np.ndarray, end_idx: np.ndarray, trade_dates: Sequence[str] | None, holdout_start: str | None
) -> None:
    if holdout_start is None or trade_dates is None:
        return
    t_list = list(trade_dates)
    for s in range(R.shape[0]):
        e = int(end_idx[s])
        if e >= 0 and t_list[e] >= holdout_start:
            R[s, :] = np.nan


def compute_open_returns(
    open_qfq: np.ndarray,
    *,
    d: int,
    lag: int = 1,
    trade_dates: Sequence[str] | None = None,
    holdout_start: str | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """`R_open(s,d) = O[s+lag+d] / O[s+lag] - 1`（同日横截面向量，价格非正或非有限 → NaN）。

    返回 `(R, realized_end_slot_index)`；越界槽位 `end_idx = -1`、`R = NaN`。
    若给 `holdout_start`，`realized_end_trade_date >= holdout_start` 的标签也置 NaN。
    """
    o = np.asarray(open_qfq, dtype=np.float64)
    if o.ndim == 1:
        o = o[:, None]
    n_t = o.shape[0]
    r = np.full(o.shape, np.nan, dtype=np.float64)
    end_idx = np.full(n_t, -1, dtype=np.int64)
    for s in range(n_t):
        s0 = s + lag
        s1 = s + lag + d
        if s1 < n_t and s0 < n_t:
            end_idx[s] = s1
            p0 = o[s0]
            p1 = o[s1]
            ok = np.isfinite(p0) & np.isfinite(p1) & (p0 > 0) & (p1 > 0)
            r[s, ok] = p1[ok] / p0[ok] - 1.0
    _apply_holdout_mask(r, end_idx, trade_dates, holdout_start)
    return r, end_idx


def compute_close_returns(
    close_qfq: np.ndarray,
    *,
    d: int,
    trade_dates: Sequence[str] | None = None,
    holdout_start: str | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """`R_cc(s,d) = C[s+d] / C[s] - 1`（close 对照标签，`lag=0`）。"""
    return compute_open_returns(close_qfq, d=d, lag=0, trade_dates=trade_dates, holdout_start=holdout_start)


def select_factor_return_window(
    f_joint: np.ndarray,
    trade_dates: Sequence[str],
    *,
    t0: str | int,
    h: int,
    execution_lag_open_bars: int = 1,
    lookback_T: int = DEFAULT_LOOKBACK_T,
    max_missing_slots: int = DEFAULT_MAX_MISSING_SLOTS,
    valid_slot_mask: np.ndarray | None = None,
) -> WindowSelection:
    """在 `t0` 为横截面调仓/信号日选取 `f^{(J)}` 的历史均值窗口（唯一共享实现）。

    - 因果右端 `s_max = idx(t0) - (execution_lag_open_bars + h)`，确保实现收益结束日 `<= t0`；
    - 从 `s_max` 向下按 `trade_dates` 的**交易日索引槽位**逐个扫描（非自然日差，节假日跳空不多扣槽），
      收集所有列 `f^{(J)}` 全部有限的槽位，收满 `lookback_T` 或扫满 `lookback_T + max_missing_slots`
      个候选槽（或到序列头）即止；
    - 缺失 ≤ `max_missing_slots` 且收满 `T` → `ready`；缺失 ≥ `max_missing_slots + 1` → `warmup_incomplete`
      （`mu_hat_f` 全 NaN）。
    """
    dates = [str(d) for d in trade_dates]
    i0 = dates.index(t0) if isinstance(t0, str) else int(t0)
    t0_str = dates[i0]
    f2 = np.asarray(f_joint, dtype=np.float64)
    if f2.ndim != 2:
        raise ValueError(f"f_joint 必须为 2D (T, m)，收到 {f2.shape}")
    m = f2.shape[1]
    s_max = i0 - int(execution_lag_open_bars) - int(h)
    cap_slots = int(lookback_T) + int(max_missing_slots)

    selected_rev: list[int] = []
    scanned = 0
    s = min(int(s_max), len(dates) - 1)
    while s >= 0 and scanned < cap_slots and len(selected_rev) < lookback_T:
        scanned += 1
        ok = bool(np.all(np.isfinite(f2[s])))
        if valid_slot_mask is not None and not bool(valid_slot_mask[s]):
            ok = False
        if ok:
            selected_rev.append(s)
        s -= 1

    n_valid = len(selected_rev)
    n_missing = scanned - n_valid
    selected_sorted = tuple(sorted(selected_rev))
    selected_dates = tuple(dates[i] for i in selected_sorted)
    ready = n_valid == int(lookback_T) and n_missing <= int(max_missing_slots)
    if ready:
        mu = np.mean(f2[list(selected_sorted), :], axis=0)
    else:
        mu = np.full(m, np.nan, dtype=np.float64)

    return WindowSelection(
        t0=t0_str,
        h=int(h),
        warmup_status="ready" if ready else "warmup_incomplete",
        mu_hat_f=mu,
        selected_exposure_indices=selected_sorted,
        selected_exposure_dates=selected_dates,
        window_expected_days=int(lookback_T),
        valid_factor_return_days=n_valid,
        window_calendar_span=scanned,
        window_earliest_exposure_date=(dates[selected_sorted[0]] if selected_sorted else None),
        n_skipped_missing_slots=n_missing,
        s_max_index=int(s_max),
    )
