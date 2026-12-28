"""CNE5 双预设截面计算引擎（Spec 03 §5.1：严格四步流水线 + 两项明文正交 + 审计指标）。"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from qstock_factor import constants as C
from qstock_factor.risk.anchors import select_report_anchors
from qstock_factor.risk.data import RiskMarketData
from qstock_factor.risk.descriptors import (
    btop_from_wan,
    combine_style_subfactors,
    half_life_weights,
    leverage_subfactors,
    lncap_with_fallback,
    preset_config,
)


@dataclass
class XStyleComputation:
    trade_dates: tuple[str, ...]
    stock_codes: tuple[str, ...]
    risk_model_version: str
    style_columns: list[str]
    x_style: np.ndarray  # (T, N, K) 持久化最终载荷（消费端禁止二次 z-score）
    size_missing_mask: np.ndarray  # (T, N) bool
    style_missing_mask: np.ndarray  # (T, N, K) bool
    style_missing_sources: list[list[dict[str, list[str]]]]  # (T, N) 每格 {style: [缺失小类...]}
    anchors: list[dict[str, Any]]
    audit: dict[str, Any]

    def date_range_slice(self, start_date: str | None = None, end_date: str | None = None) -> np.ndarray:
        mask = np.ones(len(self.trade_dates), dtype=bool)
        if start_date is not None:
            mask &= np.array([d >= start_date for d in self.trade_dates])
        if end_date is not None:
            mask &= np.array([d <= end_date for d in self.trade_dates])
        return mask


def _num(v: Any) -> float:
    if v is None:
        return math.nan
    try:
        f = float(v)
    except (TypeError, ValueError):
        return math.nan
    return f if math.isfinite(f) else math.nan


def _winsor_u(x: np.ndarray, u_mask: np.ndarray) -> np.ndarray:
    arr = np.array(x, dtype=np.float64, copy=True)
    arr[~np.isfinite(arr)] = np.nan
    vals = arr[u_mask & np.isfinite(arr)]
    if vals.size == 0:
        return arr
    mu = float(np.mean(vals))
    sd = float(np.std(vals, ddof=0))
    fin = np.isfinite(arr)
    if sd > 0.0:
        arr[fin] = np.clip(arr[fin], mu - 3.0 * sd, mu + 3.0 * sd)
    return arr


def _z_u(
    x: np.ndarray, me: np.ndarray, u_mask: np.ndarray, *, zero_on_degenerate: bool = False
) -> tuple[np.ndarray, bool]:
    arr = np.asarray(x, dtype=np.float64)
    fin = np.isfinite(arr)
    sel = u_mask & fin
    vals = arr[sel]
    if vals.size < 2:
        if zero_on_degenerate:
            return np.where(fin, 0.0, np.nan), False
        return np.full(arr.shape, np.nan, dtype=np.float64), False
    mvals = me[sel]
    mw = np.where(np.isfinite(mvals) & (mvals > 0.0), mvals, 0.0)
    mu_w = float(np.sum(mw * vals) / np.sum(mw)) if float(np.sum(mw)) > 0.0 else float(np.mean(vals))
    sd = float(np.std(vals, ddof=1))
    if not math.isfinite(sd) or sd < 1e-12:
        if zero_on_degenerate:
            return np.where(fin, 0.0, np.nan), False
        return np.full(arr.shape, np.nan, dtype=np.float64), False
    out = np.full(arr.shape, np.nan, dtype=np.float64)
    out[fin] = (arr[fin] - mu_w) / sd
    return out, True


def _ols_slope_over_mean(v: np.ndarray) -> float:
    n = v.shape[0]
    if n < 2 or not np.all(np.isfinite(v)):
        return math.nan
    x = np.arange(n, dtype=np.float64)
    xm = float(np.mean(x))
    vm = float(np.mean(v))
    sxx = float(np.sum((x - xm) ** 2))
    if sxx <= 0.0 or abs(vm) < 1e-12:
        return math.nan
    sxy = float(np.sum((x - xm) * (v - vm)))
    return sxy / sxx / abs(vm)


def _vectorized_beta_hsigma(
    ri_win: np.ndarray, rm_win: np.ndarray, half_life: float
) -> tuple[np.ndarray, np.ndarray]:
    """`ri_win` (W,N)，`rm_win` (W,) → 向量化含截距 WLS `beta`、`hsigma`（列内任一 NaN 传播为该列 NaN）。"""
    w = half_life_weights(ri_win.shape[0], half_life)[:, None]
    col_ok = np.all(np.isfinite(ri_win), axis=0) & np.all(np.isfinite(rm_win))
    if not np.any(col_ok):
        n = ri_win.shape[1]
        return np.full(n, np.nan), np.full(n, np.nan)
    mu_i = np.sum(w * ri_win, axis=0)
    mu_m = float(np.sum(w[:, 0] * rm_win))
    var_m = float(np.sum(w[:, 0] * (rm_win - mu_m) ** 2))
    n = ri_win.shape[1]
    if var_m < 1e-24:
        return np.full(n, np.nan), np.full(n, np.nan)
    cov = np.sum(w * (ri_win - mu_i[None, :]) * (rm_win[:, None] - mu_m), axis=0)
    beta = cov / var_m
    alpha = mu_i - beta * mu_m
    resid = ri_win - (alpha[None, :] + beta[None, :] * rm_win[:, None])
    hsigma = np.sqrt(np.maximum(np.sum(w * resid * resid, axis=0), 0.0))
    beta = np.where(col_ok & np.isfinite(beta), beta, np.nan)
    hsigma = np.where(col_ok & np.isfinite(hsigma), hsigma, np.nan)
    return beta, hsigma


def compute_x_style(
    data: RiskMarketData,
    *,
    risk_model_version: str = C.RISK_MODEL_AVAIL,
    report_anchor_strategy: str = "dominant_coverage",
    min_cov: float = 0.90,
) -> XStyleComputation:
    cfg = preset_config(risk_model_version)
    p = cfg["descriptor_params"]
    styles: list[str] = list(cfg["style_columns"])
    is_full = risk_model_version == C.RISK_MODEL_FULL
    T, N = data.T, data.N
    codes = list(data.stock_codes)
    rf_arr: np.ndarray = data.rf_daily if data.rf_daily is not None else np.zeros(T, dtype=np.float64)
    rf_fb_arr: np.ndarray = (
        data.rf_fallback_zero_by_day
        if data.rf_fallback_zero_by_day is not None
        else np.zeros(T, dtype=bool)
    )
    dbp_arr: np.ndarray = data.daily_basic_present if data.daily_basic_present is not None else np.isfinite(data.total_mv_wan)
    r_mat = data.returns_matrix()

    anchors = select_report_anchors(
        data.income,
        data.trade_dates,
        data=data,
        min_cov=min_cov,
        report_anchor_strategy=report_anchor_strategy,
    )

    # 截面 turn_u 矩阵：NULL 补 0、停牌补 0（上市前由 listed_days 门控，不用于凑窗）
    if data.turn_pct is not None:
        turn_u = np.where(np.isfinite(data.turn_pct), data.turn_pct / 100.0, 0.0)
        turn_u = np.where(data.tradestatus == 0.0, 0.0, turn_u)
    else:
        turn_u = None

    # full 全 A 估计池 PIT 总市值加权超额市场收益序列
    rm_all_a_excess: np.ndarray | None = None
    rm_csi300: np.ndarray | None = data.index_ret.get(data.beta_market_index_code)
    if is_full:
        rf_col = rf_arr[:, None]
        r_ex = r_mat - rf_col
        mv = np.where(np.isfinite(data.total_mv_wan) & (data.total_mv_wan > 0.0), data.total_mv_wan, 0.0)
        rm_all_a_excess = np.zeros(T, dtype=np.float64)
        for u in range(T):
            valid = np.isfinite(r_ex[u]) & (mv[u] > 0.0)
            wsum = float(np.sum(mv[u][valid]))
            if wsum > 0.0:
                rm_all_a_excess[u] = float(np.sum(mv[u][valid] * r_ex[u][valid]) / wsum)

    K = len(styles)
    x_style_out = np.zeros((T, N, K), dtype=np.float64)
    size_missing_out = np.zeros((T, N), dtype=bool)
    style_missing_out = np.zeros((T, N, K), dtype=bool)
    missing_sources: list[list[dict[str, list[str]]]] = [
        [{} for _ in range(N)] for _ in range(T)
    ]
    style_subfactors_map: dict[str, tuple[str, ...]] = {
        st: tuple(cfg["effective_weights"].get(st, {}).keys()) for st in styles
    }
    # 逐日审计累计
    style_cov_daily: list[dict[str, float]] = []
    size_cov_daily: list[float] = []
    primary_mv_cov_daily: list[float] = []
    size_warning_days: list[str] = []
    size_missing_codes_by_day: dict[str, list[str]] = {}
    ld_null_num = 0
    ld_obs_den = 0
    ld_null_share_daily: list[float] = []
    oth_null = 0
    oth_nonnull = 0
    oth_nonnull_nonzero = 0
    mrq_total_obs = 0
    warning_counts: dict[str, int] = {}

    def add_warn(code: str) -> None:
        warning_counts[code] = warning_counts.get(code, 0) + 1

    close_db_mat = data.close_db if data.close_db is not None else data.close_raw
    total_share_wan_mat = (
        data.total_share_wan if data.total_share_wan is not None else np.full((T, N), np.nan)
    )

    # 窗口权重预计算（窗口长度固定，向量化复用）
    w_dastd = half_life_weights(p["dastd_window"], p["dastd_half_life"])[:, None]
    w_rstr = half_life_weights(p["rstr_T"], p["rstr_half_life"])[:, None]

    for s in range(T):
        t = data.trade_dates[s]
        u_mask = data.universe_mask(s)
        n_u = int(u_mask.sum())
        P = anchors[s]["P_ref"]
        FY = anchors[s]["FY_ref"]

        # ---- 1) MRQ 资产负债表同一可见行 ----
        me_t = data.total_mv_wan[s]
        ld_yuan = np.full(N, np.nan)
        total_liab = np.full(N, np.nan)
        total_assets = np.full(N, np.nan)
        be_common_yuan = np.full(N, np.nan)
        pe_wan = np.zeros(N, dtype=np.float64)
        mrq_has_row = np.zeros(N, dtype=bool)

        if P is not None:
            for i, code in enumerate(codes):
                row = data.balancesheet.row_at(code, P, t)
                if row is None:
                    continue
                mrq_has_row[i] = True
                ld_yuan[i] = _num(row.get("total_ncl"))
                total_liab[i] = _num(row.get("total_liab"))
                total_assets[i] = _num(row.get("total_assets"))
                eq = _num(row.get("total_hldr_eqy_exc_min_int"))
                oth = row.get("oth_eqt_tools")
                oth_f = _num(oth) if oth is not None else math.nan
                pe_wan[i] = 0.0 if not math.isfinite(oth_f) else oth_f / 10000.0
                if math.isfinite(eq):
                    be_common_yuan[i] = eq - (0.0 if not math.isfinite(oth_f) else oth_f)
                if u_mask[i]:
                    mrq_total_obs += 1
                    if not math.isfinite(ld_yuan[i]):
                        ld_null_num += 1
                    if math.isfinite(oth_f) and oth is not None:
                        oth_nonnull += 1
                        if abs(oth_f) > 0.0:
                            oth_nonnull_nonzero += 1
                    else:
                        oth_null += 1

        lev = leverage_subfactors(
            include_pe=bool(p["mlev_include_pe"]),
            me_wan=me_t,
            ld_yuan=ld_yuan,
            total_liab_yuan=total_liab,
            total_assets_yuan=total_assets,
            be_common_yuan=be_common_yuan,
            pe_wan=pe_wan,
        )

        # 当日 LD NULL 比例（在 U_t 内有可见 MRQ 行的股票中统计；无可见行则记 NaN 不参与日均）
        u_mrq_cnt = int(np.count_nonzero(u_mask & mrq_has_row))
        if u_mrq_cnt > 0:
            u_ld_null = int(np.count_nonzero(u_mask & mrq_has_row & ~np.isfinite(ld_yuan)))
            ld_null_share_daily.append(u_ld_null / float(u_mrq_cnt))
        else:
            ld_null_share_daily.append(math.nan)

        # ---- 2) 规模与价值 ----
        lncap, l_masks = lncap_with_fallback(
            me_t, dbp_arr[s], close_db_mat[s],
            total_share_wan_mat[s], data.close_raw[s], data.shares_s_vector(s),
        )
        me_eff = np.where(np.isfinite(me_t) & (me_t > 0.0), me_t, l_masks["mv_eff_wan"])
        size_cov = float(np.count_nonzero(u_mask & np.isfinite(lncap)) / n_u) if n_u > 0 else 0.0
        size_cov_daily.append(size_cov)
        primary_mv_cov = float(np.count_nonzero(u_mask & np.isfinite(me_t) & (me_t > 0.0)) / n_u) if n_u > 0 else 0.0
        primary_mv_cov_daily.append(primary_mv_cov)
        if size_cov < 0.98:
            size_warning_days.append(t)
            size_missing_codes_by_day[t] = [codes[i] for i in np.flatnonzero(u_mask & ~np.isfinite(lncap))]

        btop = btop_from_wan(be_common_yuan / 10000.0, me_t)

        # ---- 3) 盈利与成长 ----
        etop = np.full(N, np.nan)
        cetop = np.full(N, np.nan)
        sgro = np.full(N, np.nan)
        egro = np.full(N, np.nan)
        if P is not None:
            for i, code in enumerate(codes):
                np_ttm = data.income.ttm_at(code, P, t, "n_income_attr_p")
                ocf_ttm = data.cashflow.ttm_at(code, P, t, "n_cashflow_act")
                mv_i = me_t[i]
                if math.isfinite(mv_i) and mv_i > 0.0:
                    if math.isfinite(np_ttm):
                        etop[i] = (np_ttm / 10000.0) / mv_i
                    if math.isfinite(ocf_ttm):
                        cetop[i] = (ocf_ttm / 10000.0) / mv_i

        if FY is not None:
            y_fy = int(FY[:4])
            for i, code in enumerate(codes):
                if not is_full:
                    r_end = data.income.row_at(code, f"{y_fy}-12-31", t)
                    r_base = data.income.row_at(code, f"{y_fy - 5}-12-31", t)
                    if r_end is not None and r_base is not None:
                        rev_e, rev_b = _num(r_end.get("total_revenue")), _num(r_base.get("total_revenue"))
                        np_e, np_b = _num(r_end.get("n_income_attr_p")), _num(r_base.get("n_income_attr_p"))
                        if math.isfinite(rev_e) and math.isfinite(rev_b) and rev_e > 0 and rev_b > 0:
                            sgro[i] = (rev_e / rev_b) ** (1.0 / 5.0) - 1.0
                        if math.isfinite(np_e) and math.isfinite(np_b) and np_e > 0 and np_b > 0:
                            egro[i] = (np_e / np_b) ** (1.0 / 5.0) - 1.0
                else:
                    # full 每股 OLS：锚年报本身不可见则不往前跳
                    r0 = data.income.row_at(code, f"{y_fy}-12-31", t)
                    if r0 is None:
                        continue
                    sps_rev: list[float] = []
                    sps_np: list[float] = []
                    chain_ok_rev = True
                    chain_ok_np = True
                    for k_back in range(5):
                        yy = y_fy - k_back
                        rk = r0 if k_back == 0 else data.income.row_at(code, f"{yy}-12-31", t)
                        if rk is None:
                            break  # 连续可见年度链中断
                        bsk = data.balancesheet.row_at(code, f"{yy}-12-31", t)
                        sh = _num(bsk.get("total_share")) if bsk is not None else math.nan
                        adj = data.adj_factor_at_year_end(yy, i)
                        inc_rev = _num(rk.get("total_revenue"))
                        inc_np = _num(rk.get("n_income_attr_p"))
                        if math.isfinite(sh) and sh > 0 and math.isfinite(adj) and math.isfinite(inc_rev):
                            sps_rev.append((inc_rev / sh) * adj)
                        else:
                            chain_ok_rev = False
                        if math.isfinite(sh) and sh > 0 and math.isfinite(adj) and math.isfinite(inc_np):
                            sps_np.append((inc_np / sh) * adj)
                        else:
                            chain_ok_np = False
                    n_used = len(sps_rev)
                    if n_used >= 4 and chain_ok_rev:
                        sgro[i] = _ols_slope_over_mean(np.array(list(reversed(sps_rev)), dtype=np.float64))
                    n_used_np = len(sps_np)
                    if n_used_np >= 4 and chain_ok_np:
                        egro[i] = _ols_slope_over_mean(np.array(list(reversed(sps_np)), dtype=np.float64))

        # ---- 4) 流动性 ----
        stom = np.full(N, np.nan)
        stoq = np.full(N, np.nan)
        stoa = np.full(N, np.nan)
        listed_days = data.listed_days_vector(s)
        if turn_u is not None:
            seg = turn_u[max(0, s - 251): s + 1]
            # 上市未满窗由 listed_days 门控，左端补 0 不影响已满窗股票
            buf = np.zeros((252, N), dtype=np.float64)
            buf[252 - seg.shape[0]:] = seg
            s21 = buf[-21:].sum(axis=0)
            s63 = buf[-63:].sum(axis=0)
            s252 = buf.sum(axis=0)
            stom = np.where((listed_days >= 21) & (s21 > 0), np.log(np.where(s21 > 0, s21, 1.0)), np.nan)
            stoq = np.where((listed_days >= 63) & (s63 > 0), np.log(np.where(s63 > 0, s63, 1.0)) - math.log(3.0), np.nan)
            stoa = np.where((listed_days >= 252) & (s252 > 0), np.log(np.where(s252 > 0, s252, 1.0)) - math.log(12.0), np.nan)

        # ---- 5) 价量窗口：Beta/HSIGMA/DASTD/RSTR/CMRA ----
        beta = np.full(N, np.nan)
        hsigma = np.full(N, np.nan)
        wb, hb = p["beta_window"], p["beta_half_life"]
        if s - wb + 1 >= 0:
            ri_win = r_mat[s - wb + 1: s + 1, :]
            rm_win: np.ndarray | None
            if is_full:
                assert rm_all_a_excess is not None
                rm_win = rm_all_a_excess[s - wb + 1: s + 1]
                ri_reg = ri_win - rf_arr[s - wb + 1: s + 1, None]
            else:
                rm_win = rm_csi300[s - wb + 1: s + 1] if rm_csi300 is not None and len(rm_csi300) >= s + 1 else None
                ri_reg = ri_win
            if rm_win is not None and rm_win.shape[0] == wb:
                beta, hsigma = _vectorized_beta_hsigma(ri_reg, rm_win, hb)
                beta[listed_days < wb] = np.nan
                hsigma[listed_days < wb] = np.nan
        else:
            add_warn("insufficient_beta_window_history")

        dastd = np.full(N, np.nan)
        wd = p["dastd_window"]
        if s - wd + 1 >= 0:
            r_slice = r_mat[s - wd + 1: s + 1, :]
            if is_full:
                r_slice = r_slice - rf_arr[s - wd + 1: s + 1, None]
            col_fin = np.all(np.isfinite(r_slice), axis=0)
            mu_w = np.sum(w_dastd * r_slice, axis=0)
            var_w = np.sum(w_dastd * (r_slice - mu_w[None, :]) ** 2, axis=0)
            dastd = np.where(col_fin & (listed_days >= wd), np.sqrt(np.maximum(var_w, 0.0)), np.nan)

        rstr = np.full(N, np.nan)
        tr, lr = p["rstr_T"], p["rstr_L"]
        start_r = s - tr - lr + 1
        end_r = s - lr + 1
        if start_r >= 0:
            r_sl = r_mat[start_r:end_r, :]
            if is_full:
                rf_sl = rf_arr[start_r:end_r, None]
                valid_r = np.all(np.isfinite(r_sl) & (1.0 + r_sl > 0), axis=0)
                log_x = np.where(valid_r[None, :], np.log(np.where(1.0 + r_sl > 0, 1.0 + r_sl, 1.0)) - np.log(1.0 + rf_sl), np.nan)
            else:
                valid_r = np.all(np.isfinite(r_sl) & (1.0 + r_sl > 0), axis=0)
                log_x = np.where(valid_r[None, :], np.log(np.where(1.0 + r_sl > 0, 1.0 + r_sl, 1.0)), np.nan)
            rstr_val = np.sum(w_rstr * log_x, axis=0)
            rstr = np.where(valid_r & (listed_days >= tr + lr), rstr_val, np.nan)

        cmra = np.full(N, np.nan)
        if s - 251 >= 0:
            r_sl = r_mat[s - 251: s + 1, :]
            if is_full:
                rf_sl = rf_arr[s - 251: s + 1, None]
                valid_c = np.all(np.isfinite(r_sl) & (1.0 + r_sl > 0) & (1.0 + rf_sl > 0), axis=0)
                log_r = np.log(np.where(1.0 + r_sl > 0, 1.0 + r_sl, 1.0)) - np.log(1.0 + rf_sl)
            else:
                valid_c = np.all(np.isfinite(r_sl) & (1.0 + r_sl > 0), axis=0)
                log_r = np.log(np.where(1.0 + r_sl > 0, 1.0 + r_sl, 1.0))
            log_r = np.where(valid_c[None, :], log_r, np.nan)
            # B_1 最近（切片 231:252），Z(T)=Σ_{k=1..T} l_k
            l_blocks = np.stack([
                np.sum(log_r[252 - 21 * (k + 1): 252 - 21 * k, :], axis=0) for k in range(12)
            ], axis=0)
            z_cum = np.cumsum(l_blocks, axis=0)
            with np.errstate(invalid="ignore"):
                zmax = np.max(z_cum, axis=0)
                zmin = np.min(z_cum, axis=0)
            cmra = np.where(valid_c & (listed_days >= 252), zmax - zmin, np.nan)

        sub_raw: dict[str, np.ndarray] = {
            "BETA": beta, "RSTR": rstr, "LNCAP": lncap,
            "ETOP": etop, "CETOP": cetop, "BTOP": btop,
            "DASTD": dastd, "CMRA": cmra, "HSIGMA": hsigma,
            "SGRO": sgro, "EGRO": egro,
            "MLEV": lev["MLEV"], "DTOA": lev["DTOA"], "BLEV": lev["BLEV"],
            "STOM": stom, "STOQ": stoq, "STOA": stoa,
        }

        # ---- 步骤 1：小类 ±inf->NaN → 3σ 缩尾 → μ_w/σ_eq z-score ----
        z_sub: dict[str, np.ndarray] = {}
        needed_subs: set[str] = set()
        for st, wm in cfg["effective_weights"].items():
            if st != "NLSIZE":
                needed_subs.update(wm.keys())
        for sub in sorted(needed_subs):
            raw = np.array(sub_raw[sub], dtype=np.float64)
            raw[np.isinf(raw)] = np.nan
            w_raw = _winsor_u(raw, u_mask)
            z, ok = _z_u(w_raw, me_eff, u_mask)
            if not ok:
                add_warn(f"subfactor_degenerate_sigma:{sub}")
            z_sub[sub] = z

        # ---- 步骤 2：小类→大类（个股偶发缺失重归一，全缺填 0 + mask）----
        ew_9 = {st: wm for st, wm in cfg["effective_weights"].items() if st != "NLSIZE"}
        pre_style, miss_mask, style_cov = combine_style_subfactors(z_sub, ew_9)
        cov_row: dict[str, float] = {st: style_cov[st] for st in C.STYLE_9}

        # ---- 步骤 3：大类 3σ 缩尾 + z-score 得基础 X_style ----
        base_x: dict[str, np.ndarray] = {}
        for st in C.STYLE_9:
            w_st = _winsor_u(pre_style[st], u_mask)
            z_st, ok_st = _z_u(w_st, me_eff, u_mask, zero_on_degenerate=True)
            if not ok_st:
                add_warn(f"style_degenerate_sigma:{st}")
            base_x[st] = z_st

        # ---- 步骤 4：仅 Volatility⊥Beta 与 NLSIZE 四步 ----
        # Volatility ⊥ Beta（含截距 √ME WLS，限于 U_t 有效观测）
        y_vol = base_x["Volatility"]
        x_beta = base_x["Beta"]
        sel = u_mask & np.isfinite(y_vol) & np.isfinite(x_beta) & np.isfinite(me_eff) & (me_eff > 0.0)
        vol_final = y_vol.copy()
        if int(sel.sum()) >= 3 and float(np.std(x_beta[sel])) >= 1e-12:
            Xd = np.column_stack([np.ones(int(sel.sum())), x_beta[sel]])
            sw = np.sqrt(me_eff[sel])
            coef, *_ = np.linalg.lstsq(Xd * sw[:, None], y_vol[sel] * sw, rcond=None)
            res = np.full(N, np.nan)
            res[sel] = y_vol[sel] - Xd @ coef
            # 残差只做市值加权均值/等权 std(ddof=1) z-score，不再做 3σ 缩尾
            z_res, ok_res = _z_u(res, me_eff, u_mask, zero_on_degenerate=True)
            vol_final = np.where(np.isfinite(z_res), z_res, 0.0)
            miss_mask["Volatility"] = miss_mask["Volatility"] | (~np.isfinite(y_vol)) | (~np.isfinite(z_res) & u_mask)
            if not ok_res:
                add_warn("volatility_residual_degenerate_sigma")
        else:
            add_warn("volatility_beta_orth_skipped_zero_variance_beta")

        base_x["Volatility"] = vol_final
        if is_full:
            z_lncap = z_sub["LNCAP"]
            u_nl = np.where(np.isfinite(z_lncap), np.power(z_lncap, 3), np.nan)
            sel_n = u_mask & np.isfinite(u_nl) & np.isfinite(z_lncap) & np.isfinite(me_eff) & (me_eff > 0.0)
            if int(sel_n.sum()) >= 4:
                Xn = np.column_stack([np.ones(int(sel_n.sum())), z_lncap[sel_n]])
                swn = np.sqrt(me_eff[sel_n])
                cn, *_ = np.linalg.lstsq(Xn * swn[:, None], u_nl[sel_n] * swn, rcond=None)
                rn = np.full(N, np.nan)
                rn[sel_n] = u_nl[sel_n] - Xn @ cn
                wn = _winsor_u(rn, u_mask)
                zn, ok_n = _z_u(wn, me_eff, u_mask, zero_on_degenerate=True)
                if not ok_n:
                    add_warn("nlsize_degenerate_sigma")
                nl_final = zn
            else:
                add_warn("nlsize_insufficient_universe")
                nl_final = np.full(N, np.nan)
            nl_fin = np.isfinite(nl_final) & np.isfinite(z_lncap)
            nl_final = np.where(np.isfinite(nl_final), nl_final, 0.0)
            base_x["NLSIZE"] = nl_final
            miss_mask["NLSIZE"] = ~nl_fin
            cov_row["NLSIZE"] = float(np.count_nonzero(u_mask & np.isfinite(z_lncap)) / n_u) if n_u > 0 else 0.0

        # 持久化尺度兜底：任何风格列非有限值一律填 0 并打 style_missing_mask，保证交付 X_style 无 NaN
        for st in styles:
            fin_st = np.isfinite(base_x[st])
            if not np.all(fin_st):
                base_x[st] = np.where(fin_st, base_x[st], 0.0)
                miss_mask[st] = miss_mask[st] | (~fin_st)

        for k, st in enumerate(styles):
            x_style_out[s, :, k] = base_x[st]
            style_missing_out[s, :, k] = miss_mask[st]
            if st == "Size":
                size_missing_out[s, :] = miss_mask[st]
            sub_keys = style_subfactors_map.get(st, ())
            if st == "NLSIZE":
                for i_miss in np.flatnonzero(miss_mask[st]):
                    missing_sources[s][int(i_miss)][st] = ["NLSIZE"]
            elif sub_keys and len(sub_keys) == 1:
                raw_single = sub_raw.get(sub_keys[0], np.full(N, np.nan))
                for i_miss in np.flatnonzero(miss_mask[st]):
                    ii = int(i_miss)
                    if not np.isfinite(raw_single[ii]):
                        missing_sources[s][ii][st] = [sub_keys[0]]
            else:
                for i_miss in np.flatnonzero(miss_mask[st]):
                    ii = int(i_miss)
                    subs_missing = [sb for sb in sub_keys if not np.isfinite(z_sub.get(sb, np.full(N, np.nan))[ii])]
                    missing_sources[s][ii][st] = subs_missing or list(sub_keys)
        style_cov_daily.append(cov_row)

    style_cov_mean: dict[str, float] = {}
    for k, st in enumerate(styles):
        vals_k = [row[st] for row in style_cov_daily if st in row]
        style_cov_mean[st] = float(sum(vals_k) / len(vals_k)) if vals_k else 0.0

    n_dup_by_table = {
        "income": data.income.n_duplicate_key_conflicts,
        "balancesheet": data.balancesheet.n_duplicate_key_conflicts,
        "cashflow": data.cashflow.n_duplicate_key_conflicts,
    }
    size_cov_mean = float(sum(size_cov_daily) / len(size_cov_daily)) if size_cov_daily else 0.0
    finite_ld_shares = [x for x in ld_null_share_daily if math.isfinite(x)]
    ld_null_share_mean = float(sum(finite_ld_shares) / len(finite_ld_shares)) if finite_ld_shares else 0.0

    rf_fb_days = [
        data.trade_dates[i] for i in range(T) if bool(rf_fb_arr[i])
    ]

    audit: dict[str, Any] = {
        **{k: cfg[k] for k in (
            "risk_model_version", "style_columns", "raw_weights", "effective_weights",
            "omitted_subfactors", "analyst_subfactors_status", "analyst_subfactors_detail", "cmra_variant", "cetop_proxy",
            "ld_caliber", "oth_eqt_tools_null_zero_assumption", "descriptor_params", "platform_convention_note",
        )},
        "report_anchor_strategy": report_anchor_strategy,
        "min_cov": min_cov,
        "version_observation_mode": data.version_observation_mode,
        "restatement_bias": data.restatement_bias,
        "report_type_priority": list(data.report_type_priority),
        "n_duplicate_key_conflicts": sum(n_dup_by_table.values()),
        "n_duplicate_key_conflicts_by_table": n_dup_by_table,
        "duplicate_same_key_rows_count": (
            data.income.duplicate_same_key_rows_count
            + data.balancesheet.duplicate_same_key_rows_count
            + data.cashflow.duplicate_same_key_rows_count
        ),
        "duplicate_value_conflict_count": (
            data.income.duplicate_value_conflict_count
            + data.balancesheet.duplicate_value_conflict_count
            + data.cashflow.duplicate_value_conflict_count
        ),
        "beta_market_index_code": data.beta_market_index_code,
        "style_coverage": style_cov_mean,
        "style_coverage_daily": style_cov_daily,
        "size_total_mv_coverage": size_cov_mean,
        "size_total_mv_coverage_min": min(size_cov_daily) if size_cov_daily else 0.0,
        "size_total_mv_coverage_daily": size_cov_daily,
        "primary_total_mv_coverage_mean": float(sum(primary_mv_cov_daily) / len(primary_mv_cov_daily)) if primary_mv_cov_daily else 0.0,
        "primary_total_mv_coverage_daily": primary_mv_cov_daily,
        "size_total_mv_coverage_definition": "fraction of U_t with non-NaN LNCAP after three-tier fallback (Size non-missing)",
        "size_coverage_threshold": 0.98,
        "coverage_warning": len(size_warning_days) > 0,
        "coverage_warning_days": size_warning_days,
        "size_missing_codes_by_warning_day": size_missing_codes_by_day,
        "ld_total_ncl_null_share": ld_null_share_mean,
        "ld_total_ncl_null_share_denominator": "daily_mean_over_universe_stocks_with_visible_mrq_row",
        "ld_total_ncl_null_share_daily": ld_null_share_daily,
        "ld_total_ncl_null_share_overall_obs": (ld_null_num / ld_obs_den) if (ld_obs_den := mrq_total_obs) > 0 else None,
        "bank_leverage_disclosure": "银行股 Leverage 在 v1 主要由 DTOA 承载（total_ncl 上游 NULL 未填非流动负债）",
        "oth_eqt_tools_null_audit": {
            "mrq_observations": mrq_total_obs,
            "oth_eqt_tools_null_count": oth_null,
            "oth_eqt_tools_nonnull_count": oth_nonnull,
            "oth_eqt_tools_nonnull_share": (oth_nonnull / mrq_total_obs) if mrq_total_obs > 0 else None,
            "oth_eqt_tools_nonnull_nonzero_share": (oth_nonnull_nonzero / mrq_total_obs) if mrq_total_obs > 0 else None,
            "assumption": "sample_supported_full_audit_required",
        },
        "turn_source": data.turn_source if data.turn_pct is not None else "missing_turn_pct_all_liquidity_nan",
        "rf_unit_assertion": data.rf_unit_assertion if is_full else "not_applicable_avail_does_not_subtract_rf",
        "rf_fallback_zero_days": rf_fb_days,
        "rf_fallback_zero_day_count": len(rf_fb_days),
        "dirty_ret_count": data.dirty_ret_count,
        "warnings": sorted(warning_counts.keys()),
        "warning_counts": warning_counts,
        "orthogonalizations_applied": ["Volatility_on_Beta"] + (["NLSIZE_four_step"] if is_full else []),
        "no_secondary_zscore_notice": "消费端直接消费持久化尺度，严禁二次 z-score",
        "industry_classification_source": "sw",
    }

    return XStyleComputation(
        trade_dates=tuple(data.trade_dates),
        stock_codes=tuple(codes),
        risk_model_version=risk_model_version,
        style_columns=styles,
        x_style=x_style_out,
        size_missing_mask=size_missing_out,
        style_missing_mask=style_missing_out,
        style_missing_sources=missing_sources,
        anchors=anchors,
        audit=audit,
    )
