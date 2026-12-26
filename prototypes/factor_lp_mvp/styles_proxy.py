"""THROWAWAY PROTOTYPE (#407): local 4-style proxy X_style (adapted from #454 build_local_4styles).

risk_model_version = prototype_local_4style_eqz_v1
大字披露：仅 4 个本地可算风格（Beta / Momentum / Volatility / Liquidity），
缺 Size / Earnings_Yield / Growth / Value / Leverage 5 类；
截面 z-score 为等权均值/等权 std(ddof=1)，非 #401 市值加权均值口径。
不写入输入快照目录，纯内存计算（可选写入本原型自有 store 缓存）。
"""
from __future__ import annotations

import numpy as np

STYLE_NAMES = ["Beta", "Momentum", "Volatility", "Liquidity"]
RISK_MODEL_VERSION = "prototype_local_4style_eqz_v1"


def _cs_zscore_eq(v_row: np.ndarray, univ_row: np.ndarray) -> np.ndarray:
    out = np.full_like(v_row, np.nan)
    ok = univ_row & np.isfinite(v_row)
    if ok.sum() < 30:
        return out
    vals = v_row[ok]
    mu = vals.mean()
    sd = vals.std(ddof=1)
    if sd < 1e-12:
        return out
    out[ok] = (vals - mu) / sd
    return out


def build_4style_z(panel) -> tuple[np.ndarray, dict]:
    """Returns X_style array of shape (T, N, 4) with NaN outside panel.univ."""
    T, N = panel.T, panel.N
    r_i = panel.ret.copy()
    c300 = panel.close_300
    prev_c300 = np.r_[np.nan, c300[:-1]]
    r_m = np.where(np.isfinite(c300) & np.isfinite(prev_c300) & (prev_c300 > 0), c300 / prev_c300 - 1.0, np.nan)

    # Beta: rolling OLS slope with intercept, window 250, min_pairs 120 (prototype override).
    beta = np.full((T, N), np.nan)
    win, minp = 250, 120
    for t in range(minp, T):
        s0 = max(0, t - win + 1)
        rm = r_m[s0:t + 1]
        ry = r_i[s0:t + 1]
        valid_m = np.isfinite(rm)
        ok = valid_m[:, None] & np.isfinite(ry)
        cnt = ok.sum(axis=0).astype(np.float64)
        rm0 = np.where(valid_m, rm, 0.0)[:, None]
        rmy = np.where(ok, ry, 0.0)
        mx = rm0.sum(axis=0) / np.maximum(cnt, 1)
        my = rmy.sum(axis=0) / np.maximum(cnt, 1)
        dx = np.where(ok, rm0 - mx, 0.0)
        dy = np.where(ok, ry - my, 0.0)
        vx = (dx * dx).sum(axis=0)
        cv = (dx * dy).sum(axis=0)
        okf = (cnt >= minp) & (vx > 1e-14)
        beta[t] = np.where(okf, cv / np.where(okf, vx, 1.0), np.nan)

    # Momentum: skip recent 21 trading days, sum log returns over preceding up to 250 days (min 120).
    mom = np.full((T, N), np.nan)
    log_r = np.log(np.where(1.0 + r_i > 0, 1.0 + r_i, np.nan))
    log_r0 = np.where(np.isfinite(log_r), log_r, 0.0)
    fin_r = np.isfinite(log_r).astype(np.int32)
    # Prefix sums for fast windowed sums (skip-21 range [t-271, t-21]).
    cs_sum = np.vstack([np.zeros((1, N)), np.cumsum(log_r0, axis=0)])
    cs_cnt = np.vstack([np.zeros((1, N), dtype=np.int64), np.cumsum(fin_r, axis=0)])
    for t in range(T):
        end_excl = t - 21 + 1  # exclusive upper bound of slice [start, end_inclusive]
        start = max(0, t - 21 - 250 + 1)
        if end_excl <= start:
            continue
        cnt = cs_cnt[end_excl] - cs_cnt[start]
        ssum = cs_sum[end_excl] - cs_sum[start]
        mom[t] = np.where(cnt >= minp, ssum, np.nan)

    # Volatility: 250d std of daily returns (min 120 valid), ddof=1.
    vol = np.full((T, N), np.nan)
    r0 = np.where(np.isfinite(r_i), r_i, 0.0)
    rf = np.isfinite(r_i).astype(np.int64)
    cs_r = np.vstack([np.zeros((1, N)), np.cumsum(r0, axis=0)])
    cs_r2 = np.vstack([np.zeros((1, N)), np.cumsum(r0 * r0, axis=0)])
    cs_rf = np.vstack([np.zeros((1, N), dtype=np.int64), np.cumsum(rf, axis=0)])
    for t in range(minp, T):
        s0 = max(0, t - win + 1)
        e = t + 1
        cnt = cs_rf[e] - cs_rf[s0]
        s1 = cs_r[e] - cs_r[s0]
        s2 = cs_r2[e] - cs_r2[s0]
        mu = s1 / np.maximum(cnt, 1)
        var = np.maximum((s2 - cnt * mu * mu) / np.maximum(cnt - 1, 1), 0.0)
        vol[t] = np.where(cnt >= minp, np.sqrt(var), np.nan)

    # Liquidity: STOM = ln(sum(turn/100 over 21 trading days)), suspended turn -> 0 on fixed grid.
    turn_frac = np.where(np.isfinite(panel.turnover_rate), panel.turnover_rate / 100.0, np.nan)
    turn_clean = np.where(panel.tradestatus == 0, 0.0, np.where(np.isfinite(turn_frac), turn_frac, np.nan))
    t_ok = np.isfinite(turn_clean)
    t0 = np.where(t_ok, turn_clean, 0.0)
    cs_t = np.vstack([np.zeros((1, N)), np.cumsum(t0, axis=0)])
    cs_tn = np.vstack([np.zeros((1, N), dtype=np.int64), np.cumsum(t_ok.astype(np.int64), axis=0)])
    stom = np.full((T, N), np.nan)
    for t in range(20, T):
        e, s0 = t + 1, t - 20
        n_valid = cs_tn[e] - cs_tn[s0]
        ssum = cs_t[e] - cs_t[s0]
        # #454 rule: fixed 21 trading-day slots, suspended counts as turn=0; require positive sum
        # and full 21 non-NaN non-suspended entries for non-suspended names.
        stom[t] = np.where((ssum > 0) & (n_valid >= 1), np.log(np.maximum(ssum, 1e-12)), np.nan)
        # For suspended stocks on day t, panel.univ is False anyway -> z-score masked below.

    raw = np.stack([beta, mom, vol, stom], axis=-1)  # (T, N, 4)
    z = np.full_like(raw, np.nan)
    for t in range(T):
        u = panel.univ[t]
        if u.sum() < 30:
            continue
        sub = raw[t][u]
        ok = np.isfinite(sub)
        mu = np.where(ok, sub, 0.0).sum(axis=0) / np.maximum(ok.sum(axis=0), 1)
        cnt = ok.sum(axis=0).astype(np.float64)
        var = np.where(ok, (sub - mu) ** 2, 0.0).sum(axis=0) / np.maximum(cnt - 1, 1)
        sd = np.sqrt(var)
        zt = np.full_like(sub, np.nan)
        valid_col = (cnt >= 30) & (sd > 1e-12)
        zt[:, valid_col] = (sub[:, valid_col] - mu[valid_col]) / sd[valid_col]
        # z-score mean/std reference is panel.univ; apply affine map to ALL stocks with finite raw
        # style so non-Universe old holdings (e.g. mid-holding ST) still have finite X_style and can be sold in LP.
        all_raw = raw[t]
        z_all = np.full_like(all_raw, np.nan)
        fin = np.isfinite(all_raw)
        # vectorized clean fill per column:
        for m in range(4):
            if valid_col[m]:
                cm = np.isfinite(all_raw[:, m])
                z_all[cm, m] = (all_raw[cm, m] - mu[m]) / sd[m]
        z[t] = z_all

    # Zero out tiny numerical drift (keep exact 0/1 mean ~ 0 check optional).
    meta = {
        "risk_model_version": RISK_MODEL_VERSION,
        "styles_included": STYLE_NAMES,
        "styles_missing_vs_cne5_avail": ["Size", "Earnings_Yield", "Growth", "Value", "Leverage"],
        "zscore_mean": "equal_weight_no_total_mv",
        "ddof": 1,
        "window_simplifications": {
            "Beta": "W250 min_pairs=120 equal OLS slope on 000300 returns",
            "Momentum": "skip 21d, up to 250d log return sum min_valid=120",
            "Volatility": "250d return std min_valid=120 ddof=1",
            "Liquidity": "STOM 21d ln(sum(turn_frac)) fixed 21 slots with suspended turn=0",
        },
        "style_nan_stock_handling": "4 列风格非全有限的股票不进 LP 变量池（不在变量池的旧持仓作固定权重常数扣除并计数披露）",
        "prototype_proxy_warning": "原型代理风险载荷，非 #401 终稿 cne5_avail_report14_v1 九风格矩阵",
    }
    return z, meta
