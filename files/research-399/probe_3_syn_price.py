"""Probe 3: 合成纯 α 累计净值价格列（syn_price）喂给 FactorAnalyzer 的 IC 与分层回测可行性、边界与失真。

运行方式同 probe_1（带 __main__ 保护）。输出到 PROBE_OUT（默认 ./probe_results）。
"""
import sys
sys.dont_write_bytecode = True

import json
import math
import os
import platform
import warnings

import numpy as np
import pandas as pd
import plotly.io as pio

pio.show = lambda *a, **k: None

import alphapurify
from alphapurify import FactorAnalyzer

AP_SRC = os.environ.get("AP_SRC", "/Users/noasasme/Documents/workspace/github/AlphaPurify")
assert alphapurify.__file__.startswith(os.path.join(AP_SRC, "alphapurify")), alphapurify.__file__


def build_data():
    rng = np.random.default_rng(20261224)
    N, T = 40, 120
    dates = pd.date_range("2025-06-02", periods=T, freq="B")
    syms = [f"S{i:02d}" for i in range(N)]
    n_ind = 4
    ind_id = np.arange(N) % n_ind
    s1 = np.array([0.5 + 0.05 * i + rng.normal(0, 0.05) for i in range(N)])
    S1 = np.tile(s1, (T, 1)) + rng.normal(0, 0.08, (T, N))
    S2 = np.tile(np.array([-0.4 + 0.03 * i for i in range(N)]), (T, 1)) + rng.normal(0, 0.08, (T, N))
    D_ind = np.eye(n_ind)[ind_id][:, 1:]
    X = np.stack([np.column_stack([np.ones(N), S1[t], S2[t], D_ind]) for t in range(T)])  # T,N,6

    F = rng.normal(0, 1.0, (T, N))
    alpha_raw = np.zeros((T, N))
    alpha_raw[0] = rng.normal(0, 0.01, N)
    for t in range(1, T):
        alpha_raw[t] = 0.008 * F[t - 1] + rng.normal(0, 0.008, N)
    alpha_eps = np.empty_like(alpha_raw)
    for t in range(T):
        alpha_eps[t] = alpha_raw[t] - X[t] @ np.linalg.lstsq(X[t], alpha_raw[t], rcond=None)[0]

    ind_fr = rng.normal(0, 0.012, (T, n_ind))[:, ind_id]
    f1_t = rng.normal(0, 0.010, T)
    f2_t = rng.normal(0, 0.010, T)
    R_total = S1 * f1_t[:, None] + S2 * f2_t[:, None] + ind_fr + alpha_eps
    close_px = 100.0 * np.cumprod(1.0 + R_total, axis=0)
    return dates, syms, F, X, alpha_eps, R_total, close_px, ind_id


def run_fa(px, F, dates, syms, horizons=(1, 2, 3), reb=(2,), bins=5, fac_shift=0, rank_ic=False, fee=False):
    df = pd.concat([pd.DataFrame({"trade_date": np.repeat(dt, len(syms)), "symbol": syms, "p": px[t], "f": F[t]})
                    for t, dt in enumerate(dates)], ignore_index=True)
    rc = dict(rebalance_periods=reb, return_horizons=horizons, bins=bins, fac_shift=fac_shift, base_rate=(0.02,),
              fee_rate=((0.0003,) if fee else (0.0,)), slippage_rate=(0.0,),
              tax_rate=((0.001,) if fee else (0.0,)), tax_rate_direction=("sell",), overnight="on")
    fa = FactorAnalyzer(df, "trade_date", "symbol", "p", "f", research_cfg=rc, analysis_cfg={"rank_ic": rank_ic, "max_workers": 1})
    with warnings.catch_warnings(record=True) as wl:
        warnings.simplefilter("always")
        fa.run()
    warns = [str(w.message) for w in wl if issubclass(w.category, RuntimeWarning)]
    return fa, warns


def numpy_report_factor_returns(F, X_full, D_ind, alpha_eps):
    """报告 3.4.1 Step1-3（p.17）：因子对行业+风格正交取残差 eps_k，再对 [行业,风格,eps_k] 回归未来 d 日收益得 f_k。"""
    N = F.shape[1]
    out = {}
    for d in range(1, 6):
        fk = []
        for t in range(len(F) - d):
            f_t = F[t]
            # 用含截距的 X 做因子正交：
            Xall = X_full[t]
            bf = np.linalg.lstsq(Xall, f_t, rcond=None)[0]
            eps_k = f_t - Xall @ bf
            R_fwd = np.prod(1.0 + alpha_eps[t + 1:t + d + 1], axis=0) - 1.0
            Z = np.column_stack([Xall, eps_k])
            fk.append(float(np.linalg.lstsq(Z, R_fwd, rcond=None)[0][-1]))
        fk = np.array(fk)
        m, s = float(np.mean(fk)), float(np.std(fk, ddof=1))
        out[str(d)] = {"N": len(fk), "mean_f": m, "ann_ret_252_div_d": m * 252.0 / d,
                       "IR_sqrt_252_div_d": (m / s) * math.sqrt(252.0 / d),
                       "T_stat_plain": m / (s / math.sqrt(len(fk)))}
    return out


def main():
    dates, syms, F, X_full, alpha_eps, R_total, close_px, ind_id = build_data()
    D_ind = np.eye(4)[ind_id][:, 1:]
    N, T = len(syms), len(dates)
    out = {"env": {"python": platform.python_version(), "numpy": np.__version__, "pandas": pd.__version__, "polars": __import__("polars").__version__}}

    # 正交残差纯度校验（与总收益做同一截面 OLS 得到的残差一致）
    alpha_from_tot = np.empty_like(alpha_eps)
    for t in range(T):
        y = R_total[t]
        alpha_from_tot[t] = y - X_full[t] @ np.linalg.lstsq(X_full[t], y, rcond=None)[0]
    out["alpha_eps_min_max"] = [float(alpha_eps.min()), float(alpha_eps.max())]
    out["ols_residual_of_total_matches_alpha_eps_maxdiff"] = float(np.max(np.abs(alpha_from_tot - alpha_eps)))
    assert out["ols_residual_of_total_matches_alpha_eps_maxdiff"] < 1e-12

    syn_p2 = 100.0 * np.cumprod(1.0 + alpha_eps, axis=0)  # P2: 含当日 α 累乘（题目公式）
    syn_p1 = np.empty_like(syn_p2)                        # P1: t 收盘净值只累乘到 t-1 日 α
    syn_p1[0] = 100.0
    syn_p1[1:] = 100.0 * np.cumprod(1.0 + alpha_eps[:-1], axis=0)

    # ---- 1. IC 口径对照（d=1,2,3；rank_ic False=Pearson, True=Spearman） ----
    out["ic_conventions"] = {}
    for tag, px, fac_s in [("P2_fs0", syn_p2, 0), ("P2_fs1", syn_p2, 1), ("P1_fs0", syn_p1, 0), ("P1_fs1", syn_p1, 1)]:
        fa = run_fa(px, F, dates, syms, horizons=(1, 2, 3), fac_shift=fac_s, rank_ic=False)[0]
        fa_r = run_fa(px, F, dates, syms, horizons=(1,), fac_shift=fac_s, rank_ic=True)[0]
        ic1_rank = fa_r.ics_dict[1].set_index("trade_date")["rank_ic"]
        per_d = {}
        samples_d1 = []
        for d in (1, 2, 3):
            ic_ser = fa.ics_dict[d].set_index("trade_date")["ic"]
            d_comp, d_sum_next, d_sum_same, n_val = 0.0, 0.0, 0.0, 0
            samples = []
            for t in range(T):
                lbl = pd.Timestamp(dates[t])
                if lbl not in ic_ser.index:
                    continue
                av = ic_ser.loc[lbl]
                if pd.isna(av):
                    continue
                sig_t = t - fac_s if fac_s else t
                if sig_t < 0:
                    continue
                if t + d >= T:
                    continue
                r_vec = px[t + d] / px[t] - 1.0
                f_vec = F[sig_t]
                hv = float(np.corrcoef(f_vec, r_vec)[0, 1])
                d_comp = max(d_comp, abs(hv - float(av)))
                # 次日窗口简单和（P2: t+1..t+d；P1: t..t+d-1）
                k0 = t + 1 if tag.startswith("P2") else t
                s_next = alpha_eps[k0:k0 + d].sum(axis=0)
                s_same = alpha_eps[t:t + d].sum(axis=0)
                d_sum_next = max(d_sum_next, abs(float(np.corrcoef(f_vec, s_next)[0, 1]) - float(av)))
                d_sum_same = max(d_sum_same, abs(float(np.corrcoef(f_vec, s_same)[0, 1]) - float(av)))
                n_val += 1
                if d == 1 and t in (5, 6):
                    # RankIC 对照
                    from scipy.stats import spearmanr
                    rv_rank = spearmanr(f_vec, r_vec).statistic
                    samples_d1.append({
                        "ics_label_date": lbl.strftime("%Y-%m-%d"),
                        "factor_close_date": dates[sig_t].strftime("%Y-%m-%d"),
                        "alpha_day_range_in_price_ret": [dates[k0].strftime("%Y-%m-%d"), dates[k0 + d - 1].strftime("%Y-%m-%d")],
                        "ap_pearson_ic": float(av), "hand_pearson_ic": hv,
                        "ap_rank_ic": (None if pd.isna(ic1_rank.loc[lbl]) else float(ic1_rank.loc[lbl])),
                        "hand_rank_ic": float(rv_rank),
                    })
            per_d[str(d)] = {"max_diff_vs_price_ratio_compound": d_comp,
                             "max_diff_vs_simple_sum_alpha_window": d_sum_next,
                             "max_diff_vs_simple_sum_t_to_td_minus1": d_sum_same, "n_valid": n_val}
            assert d_comp < 1e-11
            if d == 1:
                assert samples_d1 and all((s["ap_rank_ic"] is None or abs(s["ap_rank_ic"] - s["hand_rank_ic"]) < 1e-12) for s in samples_d1)
        out["ic_conventions"][tag] = {"per_horizon": per_d, "d1_samples": samples_d1}

    # P2 + fac_shift=0 d=1 IC 直接等于 corr(F_t, alpha_eps[t+1])
    fa_p2 = run_fa(syn_p2, F, dates, syms, horizons=(1,), fac_shift=0)[0]
    ic_p2 = fa_p2.ics_dict[1].set_index("trade_date")["ic"]
    d_direct = max(abs(float(np.corrcoef(F[t], alpha_eps[t + 1])[0, 1]) - float(ic_p2.loc[pd.Timestamp(dates[t])])) for t in range(T - 1))
    out["P2_fs0_d1_direct_corr_Ft_alpha_tplus1_maxdiff"] = d_direct
    assert d_direct < 1e-11

    # ---- 2. 边界：非正净值（α == -1 归零永久丢股；α < -1 负价格产生负权重）与缩放 ----
    alpha_zero = alpha_eps.copy()
    alpha_zero[50, 5] = -1.0
    syn_zero = 100.0 * np.cumprod(1.0 + alpha_zero, axis=0)
    fa_z = run_fa(syn_zero, F, dates, syms, horizons=(1,), fac_shift=0)[0]
    ic_z = fa_z.ics_dict[1].set_index("trade_date")["ic"]
    diffs_excl5 = []
    for t in range(49, T - 1):
        mask = np.ones(N, dtype=bool)
        mask[5] = False
        hv = float(np.corrcoef(F[t][mask], alpha_zero[t + 1][mask])[0, 1])
        av = ic_z.loc[pd.Timestamp(dates[t])]
        diffs_excl5.append(abs(float(av) - hv) if not pd.isna(av) else 999.0)
    out["alpha_eq_minus1_zero_price_boundary"] = {
        "all_syn_price_zero_from_t50_onwards": bool(np.all(syn_zero[50:, 5] == 0.0)),
        "max_diff_AP_IC_vs_handIC_excluding_stock5_for_all_t_ge_49": float(max(diffs_excl5)),
        "stock5_true_alphaIC_diff_on_t49_if_not_excluded": float(abs(float(ic_z.loc[pd.Timestamp(dates[49])]) - float(np.corrcoef(F[49], alpha_zero[50])[0, 1]))),
    }
    assert max(diffs_excl5) < 1e-11

    alpha_neg = alpha_eps.copy()
    alpha_neg[50, 3] = -1.25
    syn_neg = 100.0 * np.cumprod(1.0 + alpha_neg, axis=0)
    fa_n = run_fa(syn_neg, F, dates, syms, horizons=(1,), reb=(2,), fac_shift=0)[0]
    # 直接在 calc_stats_for_period 内捕获归一化后的逐股权重 w（line: df_g = ( 前），只读不修改源码
    import linecache, pyarrow as pa
    ap_dir = os.path.dirname(alphapurify.__file__)
    ln_group = next(ln for ln in range(995, 1010) if "df_g = (" in linecache.getline(os.path.join(ap_dir, "FactorAnalyzer.py"), ln))
    wtmp = os.path.join(os.environ.get("PROBE_OUT", "probe_results"), "tmp_neg.arrow")
    os.makedirs(os.path.dirname(wtmp), exist_ok=True)
    tbl = fa_n.base_df.to_arrow()
    with pa.OSFile(wtmp, "wb") as sink:
        wtr = pa.RecordBatchFileWriter(sink, tbl.schema)
        wtr.write_table(tbl)
        wtr.close()
    cap = {}

    def tr(frame, event, arg):
        if event == "line" and frame.f_code.co_name == "calc_stats_for_period" and frame.f_lineno == ln_group:
            cap["df"] = frame.f_locals["df"].to_pandas()
        return tr

    sys.settrace(tr)
    try:
        fa_n.calc_stats_for_period((2, wtmp))
    finally:
        sys.settrace(None)
        if os.path.exists(wtmp):
            os.remove(wtmp)
    w_ser = cap["df"]["w"]
    found_neg_w = float(w_ser.min())
    neg_w_count = int((w_ser < 0).sum())
    out["alpha_below_minus1_negative_price"] = {
        "min_syn_price": float(syn_neg.min()),
        "n_nonpositive_price_cells": int((syn_neg <= 0).sum()),
        "min_weight_in_long_only_sleeves": found_neg_w,
        "negative_weight_rows_in_period2_simulation": neg_w_count,
        "note": "α=-1.25 使 (1+α)=-0.25 单期乘子为负 -> 个股 syn_price 变负 -> cum_ret_lag 为负 -> raw_w 与权重 w 出现负值",
    }
    # 严格验证 w<0 直接由 `w = raw_w / norm` 在 trace 内可观测
    assert out["alpha_below_minus1_negative_price"]["min_weight_in_long_only_sleeves"] < 0

    # 缩放 α 保持 1+α>0：d=1 Pearson IC 不变，d=3 因复利非线性改变
    syn_sc = 100.0 * np.cumprod(1.0 + 0.1 * alpha_eps, axis=0)
    fa_sc = run_fa(syn_sc, F, dates, syms, horizons=(1, 3), fac_shift=0)[0]
    out["scaled_alpha_c0.1"] = {"min_syn_price": float(syn_sc.min())}
    fa_orig_d3 = run_fa(syn_p2, F, dates, syms, horizons=(3,), fac_shift=0)[0]
    for d, fa_ref in [(1, fa_p2), (3, fa_orig_d3)]:
        a_ser = fa_sc.ics_dict[d].set_index("trade_date")["ic"]
        b_ser = fa_ref.ics_dict[d].set_index("trade_date")["ic"]
        ds = [abs(float(a_ser.loc[pd.Timestamp(dates[t])]) - float(b_ser.loc[pd.Timestamp(dates[t])])) for t in range(T - d)]
        out["scaled_alpha_c0.1"][f"d{d}_max_IC_diff_vs_unscaled"] = max(ds)
    assert out["scaled_alpha_c0.1"]["d1_max_IC_diff_vs_unscaled"] < 1e-11

    # ---- 3. 分层回测：syn_price 口径 vs 真实总收益口径，以及单独隔离“权重漂移输入”影响 ----
    fa_qs = run_fa(syn_p2, F, dates, syms, horizons=(1,), reb=(2,), fee=True)[0]
    fa_qr = run_fa(close_px, F, dates, syms, horizons=(1,), reb=(2,), fee=True)[0]
    rs = fa_qs.returns_dict[2]
    rr = fa_qr.returns_dict[2]
    rs_v = rs[rs["trade_date"].notna()].set_index("trade_date")
    rr_v = rr[rr["trade_date"].notna()].set_index("trade_date")
    common = rs_v.index.intersection(rr_v.index)
    top_diff = (rs_v.loc[common, "ret_5"] - rr_v.loc[common, "ret_5"]) * 1e4
    out["quantile_syn_vs_real_total"] = {
        "common_nonNaT_label_dates": len(common),
        "top_leg_gross_ret_diff_bp_mean_abs": float(np.mean(np.abs(top_diff))),
        "top_leg_gross_ret_diff_bp_max_abs": float(np.max(np.abs(top_diff))),
        "syn_top_leg_gross_pnl": float(rs["cum_ret_5"].iloc[-1] - 1.0),
        "real_top_leg_gross_pnl": float(rr["cum_ret_5"].iloc[-1] - 1.0),
        "syn_mean_turnover_ls": float(fa_qs.ls_turnovers_dict[2]),
        "real_mean_turnover_ls": float(fa_qr.ls_turnovers_dict[2]),
    }

    # 精确隔离权重漂移：同一持仓成员、同一 bar 赚取的纯 α（alpha_eps[t+1]），仅 drift 收益输入不同
    bar_alpha = {t: alpha_eps[t + 1] for t in range(T - 1)}
    bar_total = {t: close_px[t + 1] / close_px[t] - 1.0 for t in range(T - 1)}
    all_t = list(range(T - 1))
    reb_t = all_t[::2]
    q_mem = {}
    for t in all_t:
        order = sorted(range(N), key=lambda i: F[t, i])
        q_mem[t] = {syms[idx]: (i * 5) // N + 1 for i, idx in enumerate(order)}

    def sim_w(drift_map):
        res = {}
        for q in range(1, 6):
            cur = None
            for t in all_t:
                if t in reb_t:
                    mem = [s for s in syms if q_mem[t][s] == q]
                    cur = {s: 1.0 / len(mem) for s in mem}
                for s in mem:
                    res[(t, q, s)] = cur[s]
                rb = drift_map[t]
                sidx = [syms.index(s) for s in mem]
                g = sum(cur[s] * (1.0 + rb[si]) for s, si in zip(mem, sidx))
                cur = {s: cur[s] * (1.0 + rb[si]) / g for s, si in zip(mem, sidx)}
        return res

    wa, wt = sim_w(bar_alpha), sim_w(bar_total)
    rs0 = run_fa(syn_p2, F, dates, syms, horizons=(1,), reb=(2,), fee=False)[0].returns_dict[2]
    max_ap_hand, drift_bp = 0.0, []
    for t in all_t:
        lbl = dates[t + 1]
        m = rs0[rs0["trade_date"] == lbl]
        if len(m) != 1:
            continue
        ha = sum(wa[(t, 1, s)] * bar_alpha[t][syms.index(s)] for s in syms if (t, 1, s) in wa)
        ht = sum(wt[(t, 1, s)] * bar_alpha[t][syms.index(s)] for s in syms if (t, 1, s) in wt)
        max_ap_hand = max(max_ap_hand, abs(ha - float(m.iloc[0]["ret_1"])))
        drift_bp.append((ha - ht) * 1e4)
    out["weight_drift_only_isolation_q1"] = {
        "hand_alpha_drift_vs_AP_syn_price_gross_ret_maxdiff": max_ap_hand,
        "n_bars": len(drift_bp),
        "drift_only_pure_alpha_ret_diff_bp_mean_abs": float(np.mean(np.abs(drift_bp))),
        "drift_only_pure_alpha_ret_diff_bp_max_abs": float(np.max(np.abs(drift_bp))),
    }
    assert max_ap_hand < 1e-12

    # ---- 4. 直接 numpy 报告口径 vs 工程复杂度/耗时 ----
    import time
    t0 = time.perf_counter()
    fk_rep = numpy_report_factor_returns(F, X_full, D_ind, alpha_eps)
    t_np = time.perf_counter() - t0
    out["numpy_report_factor_return_d1_to_5"] = fk_rep
    out["numpy_5_horizons_lstsq_seconds"] = t_np

    # ---- 5. 干净 100% 胜率面板触发 PL = mean_ret / mean_loss TypeError ----
    win_px = np.zeros((30, N))
    for t in range(30):
        win_px[t] = 100.0 + t * (1.0 + np.arange(N) * 0.05)
    F_clean = np.tile(np.arange(N, dtype=float), (30, 1))
    try:
        run_fa(win_px, F_clean, dates[:30], syms, horizons=(1,), reb=(2,), fac_shift=0)[0]
        out["clean_all_win_panel"] = "run ok"
    except Exception as e:
        out["clean_all_win_panel"] = f"{type(e).__name__}: {e}"

    out_dir = os.environ.get("PROBE_OUT", "probe_results")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "probe_3_syn_price.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
    print(json.dumps({k: out[k] for k in ("P2_fs0_d1_direct_corr_Ft_alpha_tplus1_maxdiff", "alpha_eq_minus1_zero_price_boundary", "alpha_below_minus1_negative_price", "scaled_alpha_c0.1", "quantile_syn_vs_real_total", "weight_drift_only_isolation_q1", "clean_all_win_panel", "numpy_5_horizons_lstsq_seconds")}, indent=2, ensure_ascii=False))
    print("\n[probe_3] ALL ASSERTIONS PASSED ->", path)


if __name__ == "__main__":
    main()
