"""T7 (#469) 辅助块：自研 RankIC / 平均秩自相关 / 39 行业 IC 与 preprocess_sensitivity 包装。

纪律：全部结论仅作辅助披露，绝不进入主判据；不含 exposure 归因键。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
import polars as pl

from qstock_factor.constants import INDUSTRY_39
from qstock_factor.research.ap_bridge import summarize_rank_ic_series
from qstock_factor.research.stats import average_rank

PREPROCESS_WHITELIST = ("mean_std", "iqr", "mad", "zscore", "robust_zscore", "rank")

MAD_DISCLOSURE = (
    "mad 口径为 mean±3*MAD 截断（中位数 ±3*原始 MAD），未乘 1.4826 一致性常数；"
    "robust_zscore 才使用 median 与 MAD*1.4826（与 AlphaPurify robust_zscore_standardize 一致）。"
)

DISABLED_PREPROCESS_METHODS = [
    "lasso",
    "ridge",
    "elasticnet",
    "lars",
    "lassolars",
    "bayesian_ridge",
    "ard",
    "pcr",
    "pls",
    "huber",
    "ransac",
    "theil_sen",
]


def clean_cs_values(x: np.ndarray, method: str) -> np.ndarray:
    arr = np.asarray(x, dtype=float).copy()
    fin_mask = np.isfinite(arr)
    fin = arr[fin_mask]
    out = np.full_like(arr, np.nan, dtype=float)
    if fin.size == 0:
        return out
    if method == "mean_std":
        mu = float(np.mean(fin))
        sd = float(np.std(fin, ddof=1)) if fin.size >= 2 else 0.0
        out[fin_mask] = np.clip(fin, mu - 3.0 * sd, mu + 3.0 * sd)
        return out
    if method == "iqr":
        q1, q3 = np.percentile(fin, [25.0, 75.0])
        iqr = float(q3 - q1)
        out[fin_mask] = np.clip(fin, float(q1) - 1.5 * iqr, float(q3) + 1.5 * iqr)
        return out
    if method == "mad":
        med = float(np.median(fin))
        raw_mad = float(np.median(np.abs(fin - med)))
        out[fin_mask] = np.clip(fin, med - 3.0 * raw_mad, med + 3.0 * raw_mad)
        return out
    if method == "zscore":
        mu = float(np.mean(fin))
        sd = float(np.std(fin, ddof=1)) if fin.size >= 2 else 0.0
        if sd <= 1e-15:
            return out
        out[fin_mask] = (fin - mu) / sd
        return out
    if method == "robust_zscore":
        med = float(np.median(fin))
        raw_mad = float(np.median(np.abs(fin - med)))
        scale = raw_mad * 1.4826
        if scale <= 1e-15:
            return out
        out[fin_mask] = (fin - med) / scale
        return out
    if method == "rank":
        out[fin_mask] = average_rank(fin) / float(fin.size)
        return out
    raise ValueError(f"unsupported preprocess method: {method!r}")


def _pearson(a: np.ndarray, b: np.ndarray) -> float:
    a_c = a - np.mean(a)
    b_c = b - np.mean(b)
    denom = math.sqrt(float(np.dot(a_c, a_c)) * float(np.dot(b_c, b_c)))
    if denom <= 1e-15:
        return float("nan")
    return float(np.dot(a_c, b_c) / denom)


def self_rank_ic_daily(
    raw_2d: np.ndarray,
    R_2d: np.ndarray,
    universe_mask_2d: np.ndarray,
    *,
    min_cross_section_n: int = 250,
) -> np.ndarray:
    raw = np.asarray(raw_2d, dtype=float)
    ret = np.asarray(R_2d, dtype=float)
    u = np.asarray(universe_mask_2d, dtype=bool)
    out = np.full(raw.shape[0], np.nan, dtype=float)
    for t in range(raw.shape[0]):
        m = u[t] & np.isfinite(raw[t]) & np.isfinite(ret[t])
        if int(np.count_nonzero(m)) < min_cross_section_n:
            continue
        rx = average_rank(raw[t][m])
        ry = average_rank(ret[t][m])
        out[t] = _pearson(rx, ry)
    return out


def self_rank_ic_summary(values: Sequence[Any]) -> dict[str, Any]:
    s = summarize_rank_ic_series(values, prefix="rank_ic", annualization=math.sqrt(252.0))
    keys = (
        "rank_ic_mean",
        "rank_ic_std",
        "rank_ic_tstat",
        "rank_ic_win_rate",
        "rank_icir_unannualized",
        "rank_icir_ann",
    )
    return {k: s.get(k) for k in keys}


def rank_autocorr_daily(
    raw_2d: np.ndarray,
    u_2d: np.ndarray,
    *,
    lag_bars: int,
    min_cross_section_n: int = 250,
) -> dict[str, Any]:
    raw = np.asarray(raw_2d, dtype=float)
    u = np.asarray(u_2d, dtype=bool)
    lag = int(lag_bars)
    t_len = raw.shape[0]
    vals: list[float | None] = [None] * t_len
    for t in range(lag, t_len):
        m = u[t] & u[t - lag] & np.isfinite(raw[t]) & np.isfinite(raw[t - lag])
        if int(np.count_nonzero(m)) < min_cross_section_n:
            continue
        c = _pearson(average_rank(raw[t][m]), average_rank(raw[t - lag][m]))
        vals[t] = c if math.isfinite(c) else None
    finite_vals = [v for v in vals if v is not None]
    return {
        "lag_bars": lag,
        "values": vals,
        "mean": (float(np.mean(finite_vals)) if finite_vals else None),
        "t_obs": len(finite_vals),
        "min_cross_section_n": min_cross_section_n,
    }


def industry_ic_table_39(
    raw_2d: np.ndarray,
    R_2d: np.ndarray,
    Z_39: np.ndarray,
    industry_codes: Sequence[str],
    u_2d: np.ndarray,
    *,
    min_group_n: int = 10,
) -> list[dict[str, Any]]:
    raw = np.asarray(raw_2d, dtype=float)
    ret = np.asarray(R_2d, dtype=float)
    z = np.asarray(Z_39, dtype=float)
    u = np.asarray(u_2d, dtype=bool)
    rows: list[dict[str, Any]] = []
    for col_idx, code in enumerate(industry_codes):
        ind_mask = (z[:, :, col_idx] > 0.5) if z.ndim == 3 else (z > 0.5)  # 支持 (T,N,39) 或 (N,)
        daily_ic: list[float] = []
        shares: list[float] = []
        for t in range(raw.shape[0]):
            base = u[t] & ind_mask[t] if ind_mask.ndim == 2 else u[t] & ind_mask
            u_cnt = int(np.count_nonzero(u[t]))
            grp = base & np.isfinite(raw[t]) & np.isfinite(ret[t])
            n_grp = int(np.count_nonzero(grp))
            if u_cnt > 0:
                shares.append(n_grp / float(u_cnt))
            if n_grp < min_group_n:
                continue
            c = _pearson(average_rank(raw[t][grp]), average_rank(ret[t][grp]))
            if math.isfinite(c):
                daily_ic.append(c)
        rows.append({
            "industry_code": code,
            "industry_rank_ic_mean": (float(np.mean(daily_ic)) if daily_ic else None),
            "t_obs": len(daily_ic),
            "mean_stock_share": (float(np.mean(shares)) if shares else 0.0),
        })
    return rows


def apply_multiols_left_join(
    orig: pl.DataFrame,
    res: pl.DataFrame,
    *,
    expected_rows: int,
) -> pl.DataFrame:
    if "factor_neut" not in res.columns and "factor_neut_in" in res.columns:
        res = res.rename({"factor_neut_in": "factor_neut"})
    if "_row_id" not in res.columns or "factor_neut" not in res.columns:
        raise ValueError("multiOLS result must contain _row_id and factor_neut")
    if res["_row_id"].is_duplicated().any():
        raise ValueError("multiOLS result contains duplicate _row_id")

    joined = orig.join(
        res.select("_row_id", pl.col("factor_neut").cast(pl.Float64)),
        on="_row_id",
        how="left",
        maintain_order="left",
    )
    if joined.height != expected_rows or orig.height != expected_rows:
        raise ValueError(f"left-join row count mismatch: got {joined.height}, expected {expected_rows}")
    if joined["_row_id"].to_list() != orig["_row_id"].to_list():
        raise ValueError("left-join changed _row_id order")
    if joined["trade_date"].to_list() != orig["trade_date"].to_list():
        raise ValueError("left-join changed trade_date alignment")
    if joined["stock_code"].to_list() != orig["stock_code"].to_list():
        raise ValueError("left-join changed stock_code alignment")

    f0 = orig["factor"].to_numpy().astype(float)
    f1 = joined["factor"].to_numpy().astype(float)
    if not ((np.isnan(f0) & np.isnan(f1)) | np.isclose(f0, f1, equal_nan=True)).all():
        raise ValueError("left-join changed original factor values")
    return joined


def build_preprocess_sensitivity_block(
    *,
    raw_factor_by_day: Sequence[np.ndarray],
    returns_by_day: Sequence[np.ndarray],
    universe_mask_by_day: Sequence[np.ndarray],
    min_cross_section_n: int = 250,
    x_style_available: bool = False,
    multiOLS_value: dict[str, Any] | None = None,
    multiols_skipped_reason: str | None = None,
) -> dict[str, Any]:
    variants: dict[str, Any] = {}
    for m in PREPROCESS_WHITELIST:
        daily = []
        for raw_t, ret_t, u_t in zip(raw_factor_by_day, returns_by_day, universe_mask_by_day):
            cleaned = clean_cs_values(np.asarray(raw_t, dtype=float), m)
            arr_u = np.asarray(u_t, dtype=bool) & np.isfinite(cleaned) & np.isfinite(np.asarray(ret_t, dtype=float))
            if int(np.count_nonzero(arr_u)) < min_cross_section_n:
                daily.append(float("nan"))
                continue
            c = _pearson(average_rank(cleaned[arr_u]), average_rank(np.asarray(ret_t, dtype=float)[arr_u]))
            daily.append(c if math.isfinite(c) else float("nan"))
        params: dict[str, Any] = {}
        if m == "mean_std":
            params = {"clip_k": 3.0, "std_ddof": 1}
        elif m == "iqr":
            params = {"clip_k": 1.5, "quantile_method": "linear"}
        elif m == "mad":
            params = {"clip_k": 3.0, "mad_consistency_constant": None}
        elif m == "robust_zscore":
            params = {"mad_consistency_constant": 1.4826}
        variants[m] = {
            "method": m,
            "summary": self_rank_ic_summary(daily),
            "params": params,
        }

    multiols_skipped = None
    if multiOLS_value is None:
        multiols_skipped = multiols_skipped_reason or (
            None if x_style_available else "x_style_not_materialized"
        )

    return {
        "auxiliary": True,
        "whitelist": list(PREPROCESS_WHITELIST),
        "variants": variants,
        "multiOLS": multiOLS_value,
        "skipped_reason": multiols_skipped,
        "x_style_available": bool(x_style_available),
        "formula_notes": f"{MAD_DISCLOSURE} 6 个白名单预处理方法输出列均标注 auxiliary=True，不改主结论。",
        "disabled_methods": list(DISABLED_PREPROCESS_METHODS),
    }


__all__ = [
    "DISABLED_PREPROCESS_METHODS",
    "INDUSTRY_39",
    "MAD_DISCLOSURE",
    "PREPROCESS_WHITELIST",
    "apply_multiols_left_join",
    "build_preprocess_sensitivity_block",
    "clean_cs_values",
    "industry_ic_table_39",
    "rank_autocorr_daily",
    "self_rank_ic_daily",
    "self_rank_ic_summary",
]
