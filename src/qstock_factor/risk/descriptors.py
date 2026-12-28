"""CNE5 双预设描述子纯函数、生效权重与四步载荷流水线（Spec 03 §5.1.1–§5.1.3、§5.1.5）。"""
from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

import numpy as np

from qstock_factor import constants as C
from qstock_factor.errors import FactorCliError

OMITTED_ANALYST_SUBFACTORS: tuple[str, ...] = ("EPIBS", "EGIB", "EGIB_S")
ANALYST_SUBFACTORS_STATUS: str = "omitted_consistent_across_cross_section"
ANALYST_SUBFACTORS_DETAIL: dict[str, str] = {
    "EPIBS": "omitted_cross_section_wide_not_computed_in_v1",
    "EGIB": "omitted_cross_section_wide_not_computed_in_v1",
    "EGIB_S": "omitted_cross_section_wide_not_computed_in_v1",
}
CETOP_PROXY = "ocf_ttm_over_total_mv"
LD_CALIBER = "total_noncurrent_liabilities"
CMRA_VARIANT_AVAIL = "barra_zrange"
CMRA_VARIANT_FULL = "barra_zrange_excess"
SIZE_COVERAGE_THRESHOLD = 0.98
PLATFORM_CONVENTION_NOTE = (
    "平台惯例/代理参数（非 MSCI 手册已证实原文）：mean±3σ 缩尾、市值加权均值/等权 std(ddof=1) z-score、"
    "√ME WLS、CETOP=OCF_TTM/total_mv 代理、CMRA barra_zrange 代理、oth_eqt_tools NULL->0 样本支持全量待审计"
)


def preset_config(risk_model_version: str) -> dict[str, Any]:
    """返回预设的列、原始权重、生效权重与省略披露（风险模型版本不在枚举内抛 risk_model_mismatch）。"""
    if risk_model_version == C.RISK_MODEL_AVAIL:
        styles = list(C.STYLE_9)
        cmra_variant = CMRA_VARIANT_AVAIL
        params: dict[str, Any] = {
            "beta_window": 250, "beta_half_life": 60, "beta_market": "000300",
            "dastd_window": 250, "dastd_half_life": 40,
            "hsigma_window": 250, "hsigma_half_life": 60,
            "rstr_T": 500, "rstr_L": 21, "rstr_half_life": 120, "rstr_excess_rf": False,
            "cmra_window": 252, "cmra_block": 21, "cmra_excess_rf": False,
            "mlev_include_pe": False, "blev_include_pe": False,
        }
    elif risk_model_version == C.RISK_MODEL_FULL:
        styles = list(C.STYLE_9) + ["NLSIZE"]
        cmra_variant = CMRA_VARIANT_FULL
        params = {
            "beta_window": 252, "beta_half_life": 63, "beta_market": "all_a_pit_mv_excess",
            "dastd_window": 252, "dastd_half_life": 42,
            "hsigma_window": 252, "hsigma_half_life": 63,
            "rstr_T": 504, "rstr_L": 21, "rstr_half_life": 126, "rstr_excess_rf": True,
            "cmra_window": 252, "cmra_block": 21, "cmra_excess_rf": True,
            "mlev_include_pe": True, "blev_include_pe": True,
        }
    else:
        raise FactorCliError(
            "risk_model_mismatch",
            f"unsupported risk_model_version {risk_model_version!r}; expected {C.RISK_MODEL_AVAIL} or {C.RISK_MODEL_FULL}",
        )

    raw_weights: dict[str, dict[str, float]] = {
        "Beta": {"BETA": 1.0},
        "Momentum": {"RSTR": 1.0},
        "Size": {"LNCAP": 1.0},
        "Earnings_Yield": {"ETOP": 0.11, "CETOP": 0.21, "EPIBS": 0.68},
        "Volatility": {"DASTD": 0.74, "CMRA": 0.16, "HSIGMA": 0.10},
        "Growth": {"SGRO": 0.47, "EGRO": 0.24, "EGIB": 0.18, "EGIB_S": 0.11},
        "Value": {"BTOP": 1.0},
        "Leverage": {"MLEV": 0.38, "DTOA": 0.35, "BLEV": 0.27},
        "Liquidity": {"STOM": 0.35, "STOQ": 0.35, "STOA": 0.30},
    }
    effective_weights: dict[str, dict[str, float]] = {
        "Beta": {"BETA": 1.0},
        "Momentum": {"RSTR": 1.0},
        "Size": {"LNCAP": 1.0},
        "Earnings_Yield": {"ETOP": 11.0 / 32.0, "CETOP": 21.0 / 32.0},
        "Volatility": {"DASTD": 0.74, "CMRA": 0.16, "HSIGMA": 0.10},
        "Growth": {"SGRO": 47.0 / 71.0, "EGRO": 24.0 / 71.0},
        "Value": {"BTOP": 1.0},
        "Leverage": {"MLEV": 0.38, "DTOA": 0.35, "BLEV": 0.27},
        "Liquidity": {"STOM": 0.35, "STOQ": 0.35, "STOA": 0.30},
    }
    if risk_model_version == C.RISK_MODEL_FULL:
        raw_weights["NLSIZE"] = {"NLSIZE": 1.0}
        effective_weights["NLSIZE"] = {"NLSIZE": 1.0}

    return {
        "risk_model_version": risk_model_version,
        "style_columns": styles,
        "subfactor_to_style": {
            sub: style for style, subs in effective_weights.items() for sub in subs
        },
        "raw_weights": raw_weights,
        "effective_weights": effective_weights,
        "omitted_subfactors": list(OMITTED_ANALYST_SUBFACTORS),
        "analyst_subfactors_status": ANALYST_SUBFACTORS_STATUS,
        "analyst_subfactors_detail": dict(ANALYST_SUBFACTORS_DETAIL),
        "cmra_variant": cmra_variant,
        "cetop_proxy": CETOP_PROXY,
        "ld_caliber": LD_CALIBER,
        "oth_eqt_tools_null_zero_assumption": "sample_supported_full_audit_required",
        "descriptor_params": params,
        "platform_convention_note": PLATFORM_CONVENTION_NOTE,
    }


def half_life_weights(n: int, half_life: float) -> np.ndarray:
    """`j=1..n` 从旧到新：`raw_j = 0.5^((n-j)/h)`，归一使 `Σw=1`；最新观测（j=n）权重最大。"""
    if n <= 0 or half_life <= 0:
        raise ValueError("n and half_life must be positive")
    j = np.arange(1, n + 1, dtype=np.float64)
    raw = np.power(0.5, (float(n) - j) / float(half_life))
    return raw / raw.sum()


def winsorize_3sigma(x: np.ndarray) -> np.ndarray:
    """截面 `mean ± 3σ` 截断赋值（非有限值置 NaN，不删行；平台惯例）。"""
    arr = np.asarray(x, dtype=np.float64).copy()
    arr[~np.isfinite(arr)] = np.nan
    vals = arr[np.isfinite(arr)]
    if vals.size == 0:
        return arr
    mu = float(np.mean(vals))
    sd = float(np.std(vals, ddof=0))
    if sd > 0.0:
        lo, hi = mu - 3.0 * sd, mu + 3.0 * sd
        arr[np.isfinite(arr)] = np.clip(vals, lo, hi)
    return arr


def zscore_mw_mean_eq_std(x: np.ndarray, me: np.ndarray) -> tuple[np.ndarray, bool]:
    """`z = (x - μ_w) / σ_eq`：μ_w 用非缺失且市值有效股票的市值加权均值，σ_eq 为等权 std(ddof=1)。

    若有效样本 <2 或 `σ_eq < 1e-12`，返回全 NaN 与 `ok=False`（由调用方记告警）。
    """
    arr = np.asarray(x, dtype=np.float64)
    m = np.asarray(me, dtype=np.float64)
    out = np.full(arr.shape, np.nan, dtype=np.float64)
    finite = np.isfinite(arr)
    vals = arr[finite]
    if vals.size < 2:
        return out, False
    mw = np.where(np.isfinite(m) & (m > 0.0), m, 0.0)
    if float(mw[finite].sum()) > 0.0:
        mu_w = float(np.sum(mw[finite] * vals) / np.sum(mw[finite]))
    else:
        mu_w = float(np.mean(vals))
    sigma_eq = float(np.std(vals, ddof=1))
    if not math.isfinite(sigma_eq) or sigma_eq < 1e-12:
        return out, False
    out[finite] = (vals - mu_w) / sigma_eq
    return out, True


def zscore_or_zero(x: np.ndarray, me: np.ndarray) -> tuple[np.ndarray, bool]:
    z, ok = zscore_mw_mean_eq_std(x, me)
    if not ok:
        return np.zeros_like(np.asarray(x, dtype=np.float64)), False
    return z, True


def wls_beta_alpha_resid(y: np.ndarray, x: np.ndarray, w: np.ndarray) -> tuple[float, float, np.ndarray]:
    """含截距加权最小二乘：`y ~ α + β x`（w 已归一）。`Var_w(x)=0` 时返回 NaN。"""
    yv = np.asarray(y, dtype=np.float64)
    xv = np.asarray(x, dtype=np.float64)
    wv = np.asarray(w, dtype=np.float64)
    if yv.shape != xv.shape or yv.shape != wv.shape or not (
        np.all(np.isfinite(yv)) and np.all(np.isfinite(xv))
    ):
        n = yv.shape[0] if yv.ndim == 1 else 0
        return math.nan, math.nan, np.full(n, np.nan, dtype=np.float64)
    wsum = float(np.sum(wv))
    if wsum <= 0:
        return math.nan, math.nan, np.full(yv.shape[0], np.nan, dtype=np.float64)
    wn = wv / wsum
    mu_y = float(np.sum(wn * yv))
    mu_x = float(np.sum(wn * xv))
    var_x = float(np.sum(wn * (xv - mu_x) ** 2))
    if var_x < 1e-24:
        return math.nan, math.nan, np.full(yv.shape[0], np.nan, dtype=np.float64)
    cov = float(np.sum(wn * (yv - mu_y) * (xv - mu_x)))
    beta = cov / var_x
    alpha = mu_y - beta * mu_x
    resid = yv - (alpha + beta * xv)
    return beta, alpha, resid


def wls_residual_sqrt_me(y: np.ndarray, X: np.ndarray, me: np.ndarray) -> tuple[np.ndarray, bool]:
    """以 `√ME` 缩放行的截面 WLS 残差（等价市值加权 OLS 残差），`np.linalg.lstsq` 求解。"""
    yv = np.asarray(y, dtype=np.float64)
    Xv = np.asarray(X, dtype=np.float64)
    mv = np.asarray(me, dtype=np.float64)
    ok = np.isfinite(yv) & np.all(np.isfinite(Xv), axis=1) & np.isfinite(mv) & (mv > 0.0)
    out = np.full(yv.shape, np.nan, dtype=np.float64)
    if int(ok.sum()) < Xv.shape[1] + 1:
        return out, False
    sw = np.sqrt(mv[ok])
    A = Xv[ok] * sw[:, None]
    b = yv[ok] * sw
    coef, *_ = np.linalg.lstsq(A, b, rcond=None)
    out[ok] = yv[ok] - Xv[ok] @ coef
    return out, True


def dastd_from_window(r_win: np.ndarray, half_life: float) -> float:
    r = np.asarray(r_win, dtype=np.float64)
    if r.size == 0 or not np.all(np.isfinite(r)):
        return math.nan
    w = half_life_weights(r.size, half_life)
    mu = float(np.sum(w * r))
    var = float(np.sum(w * (r - mu) ** 2))
    return math.sqrt(max(var, 0.0))


def beta_and_hsigma_from_windows(ri: np.ndarray, rm: np.ndarray, half_life: float) -> tuple[float, float]:
    """同窗同权计算 BETA 与 HSIGMA（共享完全相同的 WLS 权重与残差）。"""
    ri_v = np.asarray(ri, dtype=np.float64)
    rm_v = np.asarray(rm, dtype=np.float64)
    if ri_v.shape != rm_v.shape or ri_v.size == 0:
        return math.nan, math.nan
    w = half_life_weights(ri_v.size, half_life)
    beta, _alpha, resid = wls_beta_alpha_resid(ri_v, rm_v, w)
    if not math.isfinite(beta) or not np.all(np.isfinite(resid)):
        return math.nan, math.nan
    hsigma = math.sqrt(max(float(np.sum(w * resid * resid)), 0.0))
    return beta, hsigma


def rstr_from_window(r_win: np.ndarray, half_life: float, rf_win: np.ndarray | None = None) -> float:
    """`r_win` 为 `p ∈ [s-T-L+1, s-L]` 共 T 个观测（旧→新），最近保留期（s-L）权重最大。

    `rf_win` 非空时计算 `ln(1+r_p) - ln(1+rf_p)`，否则 `ln(1+r_p)`。
    """
    r = np.asarray(r_win, dtype=np.float64)
    if r.size == 0 or not np.all(np.isfinite(r)):
        return math.nan
    if np.any(1.0 + r <= 0.0):
        return math.nan
    log_x = np.log(1.0 + r)
    if rf_win is not None:
        rf = np.asarray(rf_win, dtype=np.float64)
        if rf.shape != r.shape or not np.all(np.isfinite(rf)) or np.any(1.0 + rf <= 0.0):
            return math.nan
        log_x = log_x - np.log(1.0 + rf)
    w = half_life_weights(r.size, half_life)
    return float(np.sum(w * log_x))


def cmra_from_window(r_win: np.ndarray, rf_win: np.ndarray | None = None, block: int = 21) -> float:
    """`r_win` 长度 12*block（旧→新）；`B_1` 为最近 block 日，`Z(T)=Σ_{k=1..T} l_k`，`CMRA=max Z-min Z`。"""
    r = np.asarray(r_win, dtype=np.float64)
    if r.size != 12 * block or not np.all(np.isfinite(r)):
        return math.nan
    if np.any(1.0 + r <= 0.0):
        return math.nan
    log_r = np.log(1.0 + r)
    if rf_win is not None:
        rf = np.asarray(rf_win, dtype=np.float64)
        if rf.shape != r.shape or not np.all(np.isfinite(rf)) or np.any(1.0 + rf <= 0.0):
            return math.nan
        log_r = log_r - np.log(1.0 + rf)
    # B_1 最近 -> 反转分段使 l[0] 对应 B_1
    l = np.array([float(np.sum(log_r[r.size - block * (k + 1): r.size - block * k])) for k in range(12)])
    z = np.cumsum(l)
    return float(np.max(z) - np.min(z))


def stom_stoq_stoa_from_window(turn_252: np.ndarray, listed_days: int) -> tuple[float, float, float]:
    """输入最近 252 个市场交易日 `turn_u`（旧→新，已把停牌/NULL 转 0，上市前不得放入凑数）。"""
    t = np.asarray(turn_252, dtype=np.float64)
    if t.size < 252:
        raise ValueError("turn_252 must have length >= 252")

    def _ln_sum(win: int, div_ln: float) -> float:
        if listed_days < win:
            return math.nan
        seg = t[-win:]
        seg = np.where(np.isfinite(seg), seg, 0.0)
        s = float(np.sum(seg))
        if s <= 0.0:
            return math.nan
        return math.log(s) - div_ln

    return (
        _ln_sum(21, 0.0),
        _ln_sum(63, math.log(3.0)),
        _ln_sum(252, math.log(12.0)),
    )


def lncap_with_fallback(
    total_mv_wan: np.ndarray,
    daily_basic_present: np.ndarray,
    close_db: np.ndarray,
    total_share_wan: np.ndarray,
    close_raw: np.ndarray,
    total_shares_s: np.ndarray,
) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """LNCAP 三级兜底链（Spec 03 §5.1.5）：

    1. `total_mv > 0` → `ln(total_mv)`（万元）；
    2. `daily_basic` 行存在但 `total_mv` 空/<=0 → `close_db * total_share_wan`（万元）；
    3. `daily_basic` 整行缺失 → `close_raw * S(t) / 10000`（万元，`S(t)` 为按股本变更表展开的当日总股本股数）；
    4. 仍缺失 → NaN（Size 后续填 0 + mask，由流水线处理）。

    返回 `(lncap, source_masks)`，source_masks 记录各层命中布尔向量。
    """
    mv = np.asarray(total_mv_wan, dtype=np.float64)
    db_ok = np.asarray(daily_basic_present, dtype=bool)
    cdb = np.asarray(close_db, dtype=np.float64)
    tsw = np.asarray(total_share_wan, dtype=np.float64)
    craw = np.asarray(close_raw, dtype=np.float64)
    sh = np.asarray(total_shares_s, dtype=np.float64)

    mv_eff = np.full(mv.shape, np.nan, dtype=np.float64)
    m1 = np.isfinite(mv) & (mv > 0.0)
    mv_eff[m1] = mv[m1]

    m2 = ~m1 & db_ok & np.isfinite(cdb) & (cdb > 0.0) & np.isfinite(tsw) & (tsw > 0.0)
    mv_eff[m2] = cdb[m2] * tsw[m2]

    m3 = ~m1 & ~m2 & (~db_ok) & np.isfinite(craw) & (craw > 0.0) & np.isfinite(sh) & (sh > 0.0)
    mv_eff[m3] = craw[m3] * sh[m3] / 10000.0

    lncap = np.full(mv.shape, np.nan, dtype=np.float64)
    lncap[np.isfinite(mv_eff) & (mv_eff > 0.0)] = np.log(mv_eff[np.isfinite(mv_eff) & (mv_eff > 0.0)])
    return lncap, {"primary": m1, "fallback_db": m2, "fallback_shares": m3, "missing": ~np.isfinite(lncap), "mv_eff_wan": mv_eff}


def btop_from_wan(be_common_wan: np.ndarray, total_mv_wan: np.ndarray) -> np.ndarray:
    be = np.asarray(be_common_wan, dtype=np.float64)
    mv = np.asarray(total_mv_wan, dtype=np.float64)
    ok = np.isfinite(be) & np.isfinite(mv) & (mv > 0.0)
    out = np.full(be.shape, np.nan, dtype=np.float64)
    out[ok] = be[ok] / mv[ok]  # BE_common <= 0 保留负值
    return out


def leverage_subfactors(
    *,
    include_pe: bool,
    me_wan: np.ndarray,
    ld_yuan: np.ndarray,
    total_liab_yuan: np.ndarray,
    total_assets_yuan: np.ndarray,
    be_common_yuan: np.ndarray,
    pe_wan: np.ndarray,
) -> dict[str, np.ndarray]:
    """`MLEV`（LD=total_ncl，NULL 绝不换 total_liab）、`DTOA`（total_liab/total_assets）、`BLEV`（BE<=0 或 LD 缺失 NaN）。

    所有输入使用同一可见 MRQ 行字段；`pe_wan` 已按 `COALESCE(oth_eqt_tools, 0)` 处理为万元。
    """
    me = np.asarray(me_wan, dtype=np.float64)
    pe = np.asarray(pe_wan, dtype=np.float64)
    ld = np.asarray(ld_yuan, dtype=np.float64)
    tl = np.asarray(total_liab_yuan, dtype=np.float64)
    ta = np.asarray(total_assets_yuan, dtype=np.float64)
    be = np.asarray(be_common_yuan, dtype=np.float64)
    n = me.shape[0]
    mlev = np.full(n, np.nan)
    dtoa = np.full(n, np.nan)
    blev = np.full(n, np.nan)

    me_ok = np.isfinite(me) & (me > 0.0)
    m_ok = me_ok & np.isfinite(ld)
    ld_wan = ld / 10000.0
    pe_wan_clean = np.where(np.isfinite(pe), pe, 0.0)  # 入参 pe_wan 已按 COALESCE(...,0) 处理
    mlev[m_ok] = (me[m_ok] + (pe_wan_clean[m_ok] if include_pe else 0.0) + ld_wan[m_ok]) / me[m_ok]

    dtoa_ok = np.isfinite(tl) & np.isfinite(ta) & (ta > 0.0)
    dtoa[dtoa_ok] = tl[dtoa_ok] / ta[dtoa_ok]

    pe_yuan = np.where(np.isfinite(pe), pe * 10000.0, 0.0)
    b_ok = np.isfinite(be) & (be > 0.0) & np.isfinite(ld)
    blev[b_ok] = (be[b_ok] + (pe_yuan[b_ok] if include_pe else 0.0) + ld[b_ok]) / be[b_ok]
    return {"MLEV": mlev, "DTOA": dtoa, "BLEV": blev}


def combine_style_subfactors(
    z_by_sub: Mapping[str, np.ndarray],
    effective_weights: Mapping[str, Mapping[str, float]],
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray], dict[str, float]]:
    """小类→大类：个股偶发缺失对非缺失小类按名义权重重归一；全 NaN 填 0 并输出 mask 与有效覆盖率。"""
    pre: dict[str, np.ndarray] = {}
    masks: dict[str, np.ndarray] = {}
    cov: dict[str, float] = {}
    for style, weights in effective_weights.items():
        subs = list(weights.keys())
        sample = next((np.asarray(z_by_sub[s], dtype=np.float64) for s in subs if s in z_by_sub), None)
        n = sample.shape[0] if sample is not None else 0
        num = np.zeros(n, dtype=np.float64)
        den = np.zeros(n, dtype=np.float64)
        for s in subs:
            z = np.asarray(z_by_sub.get(s, np.full(n, np.nan)), dtype=np.float64)
            w = float(weights[s])
            ok = np.isfinite(z)
            num[ok] += w * z[ok]
            den[ok] += w
        has = den > 0.0
        pre[style] = np.where(has, num / np.where(has, den, 1.0), 0.0)
        masks[style] = ~has
        cov[style] = float(np.mean(has)) if n > 0 else 0.0
    return pre, masks, cov


def compute_nlsize(z_lncap: np.ndarray, me: np.ndarray) -> np.ndarray:
    """NLSIZE 四步：z（LNCAP 市值加权 z-score）→ u=z³ → √ME WLS 对 (1,z) 残差 → 3σ 缩尾 → 市值加权 z-score。"""
    z = np.asarray(z_lncap, dtype=np.float64)
    u = np.power(z, 3)
    X = np.column_stack([np.ones(z.shape[0], dtype=np.float64), z])
    res, ok = wls_residual_sqrt_me(u, X, me)
    if not ok:
        return np.full(z.shape, np.nan, dtype=np.float64)
    w_res = winsorize_3sigma(res)
    out, _ = zscore_or_zero(w_res, me)
    return out


def orthogonalize_volatility_on_beta(
    vol_style: np.ndarray, beta_style: np.ndarray, me: np.ndarray
) -> tuple[np.ndarray, bool, str | None]:
    """第 4 步唯一风格正交之一：`Volatility` 对 `Beta`（含截距 √ME WLS 残差再 z-score）。"""
    v = np.asarray(vol_style, dtype=np.float64)
    b = np.asarray(beta_style, dtype=np.float64)
    m = np.asarray(me, dtype=np.float64)
    valid = np.isfinite(v) & np.isfinite(b) & np.isfinite(m) & (m > 0.0)
    if int(valid.sum()) < 3 or float(np.std(b[valid])) < 1e-12:
        return v.copy(), False, "volatility_beta_orth_skipped_zero_variance_beta"
    X = np.column_stack([np.ones(int(valid.sum()), dtype=np.float64), b[valid]])
    sw = np.sqrt(m[valid])
    coef, *_ = np.linalg.lstsq(X * sw[:, None], v[valid] * sw, rcond=None)
    res = v[valid] - X @ coef
    # 残差仅按「市值加权均值/等权 std ddof=1」z-score（不做 3σ 缩尾，避免额外正交/二次处理）
    z_res, ok = zscore_mw_mean_eq_std(res, m[valid])
    out = v.copy()
    if ok:
        out[valid] = z_res
    else:
        out[valid] = np.where(np.isfinite(res), res - float(np.mean(res)), 0.0)
    return np.where(np.isfinite(out), out, 0.0), True, None
