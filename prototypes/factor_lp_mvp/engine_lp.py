"""THROWAWAY PROTOTYPE (#407): backtest engine on panel daily open/close prices.

Execution timing:
- Signal at t close (t satisfies (idx(t) - anchor_idx) % 2 == 0, anchor = 2012-01-04).
- Execute at t+1 open (next trading day open). Non-rebalance days positions drift.
- report_sim: at t+1 open, drop open-suspended/limit-up/limit-down stocks from LP variable pool
  and re-solve. Dropped OLD holdings are idealized-sold at p_open_mark (open, or preclose/last
  close fallback when suspended) -> disclosed optimistic approximation.
- tradable_sim: variable pool = buy candidates & held stocks with finite 4-style loadings;
  untradability encoded purely via b_leg/s_leg upper bounds (never post-solve weight edits).
- Ledger: exact shares q (in qfq price units) + cash; fees charged on executed legs at open;
  6 fixed-point iterations on post-fee equity V_post make cash_after ~ 0 to machine precision.
"""
from __future__ import annotations

import numpy as np

from .lp_model import (
    LPProblem,
    diagnose_infeasible,
    manual_edit_from_unconstrained,
    measure_band_violation,
    solve_lp,
)

HOLDING_BARS = 2
ANCHOR_DATE = "20120104"
BENCH_TRADE_DAYS_PER_YEAR = 252.0
REBAL_PER_YEAR = BENCH_TRADE_DAYS_PER_YEAR / HOLDING_BARS  # 126


def _hs_a_mask(codes: list[str]) -> np.ndarray:
    return np.array([(c[0] in ("0", "6")) for c in codes], dtype=bool)


def mcap_circ_from_daily(panel) -> np.ndarray:
    """Exact float market cap proxy: amount(wan yuan)*1e4 / (turnover_rate_pct/100)."""
    amt = panel.base["AMOUNT"]
    turn_pct = panel.turnover_rate
    out = np.full_like(amt, np.nan)
    ok = np.isfinite(amt) & (amt > 0) & np.isfinite(turn_pct) & (turn_pct > 0) & (panel.tradestatus == 1)
    out[ok] = amt[ok] * 1.0e4 / (turn_pct[ok] / 100.0)
    return out


def compute_proxy_b(panel, styles_z: np.ndarray, mcap_circ: np.ndarray, t: int) -> dict:
    """P1 proxy benchmark b at signal day t close (causal: uses day t close-visible fields)."""
    style_ok = np.all(np.isfinite(styles_z[t]), axis=-1)
    base_ok = (
        panel.present[t]
        & _hs_a_mask(panel.codes)
        & (panel.tradestatus[t] == 1)
        & np.isfinite(mcap_circ[t])
        & (mcap_circ[t] > 0)
        & style_ok
    )
    pool = np.flatnonzero(base_ok)
    if len(pool) < 800:
        raise RuntimeError(f"proxy b pool too small on {panel.dates[t]}: {len(pool)} < 800")
    mvals = mcap_circ[t][pool]
    # Sort by mcap desc, tie-break by global stock index asc (deterministic).
    order = np.lexsort((pool, -mvals))
    sorted_cols = pool[order]
    sel = sorted_cols[300:800]  # 301st..800th largest float mcap
    b = np.zeros(panel.N, dtype=np.float64)
    w_sel = mcap_circ[t][sel]
    b[sel] = w_sel / w_sel.sum()

    b_ind_all39 = np.bincount(panel.ind_idx[t], weights=b, minlength=39)
    b_ind = b_ind_all39[:38].copy()  # 38 economic industries only
    # Style loadings on benchmark constituents (all style-finite by construction)
    st_expo = np.zeros(styles_z.shape[-1], dtype=np.float64)
    for m in range(styles_z.shape[-1]):
        st_expo[m] = float(np.sum(styles_z[t, sel, m] * b[sel]))
    return {
        "b": b,
        "b_ind": b_ind,
        "b_ind_unknown": float(b_ind_all39[38]),
        "d_S": st_expo,
        "n_constituents": int(len(sel)),
    }


def compute_b_tracking_diagnostic(panel, styles_z: np.ndarray, mcap_circ: np.ndarray, start_idx: int, end_idx: int) -> dict:
    """Rebalance proxy b on signal-phase days and drift daily to compute tracking diff vs 000905."""
    anchor_idx = panel.dates.index(ANCHOR_DATE)
    b_nav = 1.0
    bench_nav = 1.0
    b_navs, bench_navs, b_dates = [], [], []
    for d in range(start_idx, end_idx + 1):
        # Update b at start of day d using signal day d-1's close proxy b on phase rebalance days
        if d > start_idx and ((d - 1 - anchor_idx) % HOLDING_BARS == 0):
            b_curr = compute_proxy_b(panel, styles_z, mcap_circ, d - 1)["b"]
        # If first day, initialize b from signal day start_idx-1
        if d == start_idx:
            b_curr = compute_proxy_b(panel, styles_z, mcap_circ, d - 1)["b"]
        r = np.where(np.isfinite(panel.ret[d]), panel.ret[d], 0.0)
        day_r = float(np.dot(b_curr, r))
        b_nav *= (1.0 + day_r)
        bc_prev = panel.bench_close_905[d - 1]
        bc_now = panel.bench_close_905[d]
        br = float(bc_now / bc_prev - 1.0) if (bc_prev and bc_prev > 0 and np.isfinite(bc_now)) else 0.0
        bench_nav *= (1.0 + br)
        b_navs.append(b_nav)
        bench_navs.append(bench_nav)
        b_dates.append(panel.dates[d])
        # Drift weights for next day: w_{i,t+1} ∝ b_{i,t} * (1 + r_{i,t+1}) -> store b_curr drifted to close:
        b_curr = b_curr * (1.0 + r)
        ssum = b_curr.sum()
        if ssum > 0:
            b_curr = b_curr / ssum
    b_nav_arr = np.array(b_navs)
    bench_nav_arr = np.array(bench_navs)
    rb_proxy = np.diff(np.r_[1.0, b_nav_arr]) / np.r_[1.0, b_nav_arr][:-1]
    rb_bench = np.diff(np.r_[1.0, bench_nav_arr]) / np.r_[1.0, bench_nav_arr][:-1]
    diff = rb_proxy - rb_bench
    return {
        "benchmark_weight_mode": "prototype_midcap_500_proxy",
        "n_trading_days": len(b_dates),
        "proxy_b_nav_end": float(b_nav_arr[-1]),
        "bench_000905_nav_end": float(bench_nav_arr[-1]),
        "mean_daily_track_diff": float(diff.mean()),
        "ann_track_diff_252": float(diff.mean() * 252.0),
        "ann_track_diff_std_te": float(diff.std(ddof=1) * np.sqrt(252.0)),
        "max_abs_daily_track_diff": float(np.abs(diff).max()),
        "nav_pair_dates": b_dates,
        "proxy_b_nav_series": [round(float(x), 8) for x in b_nav_arr],
        "bench_nav_series": [round(float(x), 8) for x in bench_nav_arr],
    }


def get_open_marks_and_tradability(panel, d: int, last_close_mark: np.ndarray) -> dict:
    open_p = panel.base["OPEN"][d]
    pre_p = panel.preclose[d]
    close_p = panel.close[d]
    ts = panel.tradestatus[d]
    st = panel.is_st[d]

    suspended = (~panel.present[d]) | (ts != 1) | ~np.isfinite(open_p) | (open_p <= 0)
    ref_pre = np.where(np.isfinite(pre_p) & (pre_p > 0), pre_p, last_close_mark)
    chg = np.where((ref_pre > 0) & (~suspended) & np.isfinite(open_p), open_p / np.where(ref_pre > 0, ref_pre, 1.0) - 1.0, 0.0)
    thr_up = np.where(st == 1, 0.048, 0.098)
    thr_dn = np.where(st == 1, -0.048, -0.098)
    limit_up = (~suspended) & (chg >= thr_up)
    limit_dn = (~suspended) & (chg <= thr_dn)

    p_open_mark = np.where(~suspended, open_p, np.where(np.isfinite(pre_p) & (pre_p > 0), pre_p, last_close_mark))
    p_open_mark = np.where(np.isfinite(p_open_mark) & (p_open_mark > 0), p_open_mark, last_close_mark)
    p_close_mark = np.where((ts == 1) & np.isfinite(close_p) & (close_p > 0), close_p, last_close_mark)

    return {
        "suspended": suspended,
        "limit_up": limit_up,
        "limit_dn": limit_dn,
        "untradable_any": suspended | limit_up | limit_dn,
        "p_open_mark": p_open_mark,
        "p_close_mark": p_close_mark,
        "chg_open": chg,
    }


def _max_drawdown(series: np.ndarray) -> float:
    peaks = np.maximum.accumulate(series)
    dd = series / peaks - 1.0
    return float(abs(dd.min())) if len(dd) else 0.0


def run_scenario(panel, styles_z: np.ndarray, alpha_pred: np.ndarray, mcap_circ: np.ndarray,
                 scenario: dict, sample_start_idx: int, sample_end_idx: int,
                 shared_b_cache: dict | None = None) -> dict:
    """Run one scenario backtest over [sample_start_idx, sample_end_idx] (panel date indices)."""
    N = panel.N
    anchor_idx = panel.dates.index(ANCHOR_DATE)
    sim = scenario["sim"]
    delta_ind = scenario["delta_ind"]
    delta_style = scenario["delta_style"]
    lam_opt = scenario["lam_opt"]
    c_buy = scenario["c_buy"]
    c_sell = scenario["c_sell"]
    arm = scenario.get("arm", "bounds")

    # Precompute proxy b on signal days needed (cache by signal day index).
    b_cache = shared_b_cache if shared_b_cache is not None else {}

    # Rebalance schedule: signal t with phase parity, execution d = t+1 inside sample window.
    rebal_map: dict[int, int] = {}
    for t in range(sample_start_idx, sample_end_idx):
        if (t - anchor_idx) % HOLDING_BARS == 0 and sample_start_idx <= t + 1 <= sample_end_idx:
            rebal_map[t + 1] = t

    style_ok_mat = np.all(np.isfinite(styles_z), axis=-1)  # (T, N)

    q = np.zeros(N, dtype=np.float64)  # shares in qfq price units
    cash = 1.0  # initial NAV = 1.0 (all cash before first trade)
    init_pre = panel.preclose[sample_start_idx]
    last_close_mark = np.where(np.isfinite(init_pre) & (init_pre > 0), init_pre, 1.0)
    prev_nav_close = 1.0
    prev_bench_close = panel.bench_close_905[sample_start_idx - 1]
    bench_start_base = prev_bench_close

    daily_rows = []
    reb_records = []
    infeasible_events = []
    relax_events = []

    lp_main_ms_all = []
    lp_diag_ms_total = 0.0
    n_main_lp_solves = 0
    n_infeasible_base = 0       # primary LP at base delta infeasible (or manual base LP infeasible)
    n_unresolved_hold = 0       # ultimately held previous positions without rebalancing
    n_signal_unavailable_hold_prev = 0
    n_relax_applied_rebalances = 0
    cause_counts: dict[str, int] = {}

    fixed_outside_counts = []
    idealized_sell_counts = []
    alpha_zero_fill_counts = []
    band_viol_excess_ind = []
    band_viol_excess_style = []
    lock_viol_excess = []
    max_cash_residual = 0.0

    # Track manual-edit arm's raw unconstrained LP too (for reporting how often raw LP would want to buy untradables)
    manual_raw_wanted_untradable_count = 0

    for d in range(sample_start_idx, sample_end_idx + 1):
        marks = get_open_marks_and_tradability(panel, d, last_close_mark)
        fee_drag_day = 0.0
        if d in rebal_map:
            t_sig = rebal_map[d]
            if t_sig not in b_cache:
                b_cache[t_sig] = compute_proxy_b(panel, styles_z, mcap_circ, t_sig)
            bm = b_cache[t_sig]

            v_open = q * marks["p_open_mark"]
            V_pre = float(cash + v_open.sum())
            if V_pre <= 0:
                raise RuntimeError(f"non-positive pre-trade equity on {panel.dates[d]}")
            w_prev_full = v_open / V_pre

            style_ok_t = style_ok_mat[t_sig]
            held = q > 1e-15
            alpha_row = alpha_pred[t_sig]
            cand_mask = panel.univ[t_sig] & np.isfinite(alpha_row) & style_ok_t

            base_pool = cand_mask | (held & style_ok_t)
            untr_open = marks["untradable_any"]
            if sim == "report_sim":
                pool_mask = base_pool & (~untr_open)
            else:
                pool_mask = base_pool

            idealized_sell_mask = (held & untr_open) if sim == "report_sim" else np.zeros(N, dtype=bool)
            fixed_held_mask = held & (~pool_mask) & (~idealized_sell_mask)

            var_cols = np.flatnonzero(pool_mask).astype(np.int64)
            nv = len(var_cols)
            # No artificial minimum pool guard: extreme limit-up/limit-down days (e.g. 2015-07 crash)
            # can shrink pools to a handful of names -> let LP solve or fail infeasible and record metrics.

            # Variable bounds capability flags on var_cols
            if sim == "tradable_sim":
                can_buy_var = cand_mask[var_cols] & (~marks["suspended"][var_cols]) & (~marks["limit_up"][var_cols])
                can_sell_var = (~marks["suspended"][var_cols]) & (~marks["limit_dn"][var_cols])
            else:
                # report_sim pool already excludes untradable_at_open stocks; non-candidate held in pool still can_buy only if cand_mask
                can_buy_var = cand_mask[var_cols] & (~marks["suspended"][var_cols]) & (~marks["limit_up"][var_cols])
                can_sell_var = (~marks["suspended"][var_cols]) & (~marks["limit_dn"][var_cols])

            alpha_var = alpha_row[var_cols].copy()
            alpha_nan_mask = ~np.isfinite(alpha_var)
            n_alpha_zero_fill = int(alpha_nan_mask.sum())
            alpha_var[alpha_nan_mask] = 0.0
            alpha_zero_fill_counts.append(n_alpha_zero_fill)

            fixed_w = float(w_prev_full[fixed_held_mask].sum())
            w_fixed_sum = float(np.clip(fixed_w, 0.0, 1.0))
            fixed_outside_counts.append(int(fixed_held_mask.sum()))
            idealized_sell_counts.append(int(idealized_sell_mask.sum()))

            fixed_ind_w = np.zeros(38, dtype=np.float64)
            if fixed_held_mask.any():
                fcols = np.flatnonzero(fixed_held_mask)
                fi = panel.ind_idx[t_sig][fcols]
                for g in range(38):
                    m = fi == g
                    if m.any():
                        fixed_ind_w[g] = float(w_prev_full[fcols][m].sum())

            # Fixed-outside style contribution: unknown when X_style NaN -> set 0 and disclose count
            fixed_style_w = np.zeros(styles_z.shape[-1], dtype=np.float64)
            if fixed_held_mask.any():
                fcols = np.flatnonzero(fixed_held_mask)
                st_f = styles_z[t_sig][fcols]
                for m in range(styles_z.shape[-1]):
                    fin = np.isfinite(st_f[:, m])
                    if fin.any():
                        fixed_style_w[m] = float(np.sum(st_f[fin, m] * w_prev_full[fcols][fin]))

            # Build X_ind on var_cols at signal day t_sig (causal, known at t close)
            ind_codes_var = panel.ind_idx[t_sig][var_cols]
            X_ind_var = np.zeros((nv, 38), dtype=np.float64)
            X_ind_var[np.arange(nv), np.minimum(ind_codes_var, 37)] = 1.0  # UNKNOWN(38) -> row all 0 below
            X_ind_var[ind_codes_var == 38, :] = 0.0

            prob = LPProblem(
                var_cols=var_cols,
                alpha=alpha_var,
                w_prev=w_prev_full[var_cols].copy(),
                w_fixed_sum=w_fixed_sum,
                can_buy=can_buy_var,
                can_sell=can_sell_var,
                X_ind=X_ind_var,
                b_ind=bm["b_ind"],
                fixed_ind_w=fixed_ind_w,
                X_style=styles_z[t_sig][var_cols].copy(),
                d_S=bm["d_S"],
                fixed_style_w=fixed_style_w,
            )

            w_vec = None
            status_label = "optimal"
            fallback_hold = False
            n_lp_calls_this_reb = 0
            main_solve_ms_sum = 0.0
            relaxations_this_reb: list[dict] = []
            infeas_diag = None

            signal_available = bool(np.isfinite(alpha_row).any())
            if not signal_available:
                fallback_hold = True
                status_label = "signal_unavailable_hold_prev"
                n_signal_unavailable_hold_prev += 1
                w_vec = None
            elif nv == 0:
                fallback_hold = True
                status_label = "empty_lp_pool_hold_prev"
            elif arm == "relax":
                stages = [(delta_ind, delta_style, 0), (delta_ind, 0.5, 1), (0.15, 0.5, 2)]
                for d_i, d_s, stage_idx in stages:
                    r = solve_lp(prob, lam_opt, d_i, d_s)
                    n_main_lp_solves += 1
                    n_lp_calls_this_reb += 1
                    main_solve_ms_sum += r["solve_ms"]
                    if stage_idx == 0 and r["status_str"] != "optimal":
                        n_infeasible_base += 1
                    if r["status_str"] == "optimal":
                        w_vec = r["w_target"]
                        if stage_idx > 0:
                            n_relax_applied_rebalances += 1
                            relaxations_this_reb.append({
                                "stage": stage_idx,
                                "applied_delta_ind": d_i,
                                "applied_delta_style": d_s,
                            })
                        status_label = "optimal" if stage_idx == 0 else f"optimal_after_relax_stage_{stage_idx}"
                        break
                if w_vec is None:
                    fallback_hold = True
                    status_label = "infeasible_after_relax_hold_prev"
                    infeas_diag = diagnose_infeasible(prob, lam_opt, delta_ind, delta_style)
                    cause_counts[infeas_diag["infeasible_cause_label"]] = cause_counts.get(infeas_diag["infeasible_cause_label"], 0) + 1
                    infeasible_events.append({
                        "trade_date": panel.dates[d],
                        "signal_date": panel.dates[t_sig],
                        "scenario_id": scenario["scenario_id"],
                        **infeas_diag,
                        "after_relaxation_failed": True,
                    })
                    lp_diag_ms_total += 0.0
                if relaxations_this_reb:
                    for re in relaxations_this_reb:
                        relax_events.append({"trade_date": panel.dates[d], "scenario_id": scenario["scenario_id"], **re})
            elif arm == "manual_edit":
                # Solve unconstrained-tradability LP first (relax all b/s bounds), then manual overwrite.
                r = solve_lp(prob, lam_opt, delta_ind, delta_style, relax_locks=True)
                n_main_lp_solves += 1
                n_lp_calls_this_reb += 1
                main_solve_ms_sum += r["solve_ms"]
                if r["status_str"] == "optimal":
                    w_raw = r["w_target"]
                    dw_raw = w_raw - prob.w_prev
                    raw_wants_untradable = int(((~prob.can_buy) & (dw_raw > 1e-6)).sum() + ((~prob.can_sell) & (dw_raw < -1e-6)).sum())
                    manual_raw_wanted_untradable_count += raw_wants_untradable
                    w_vec = manual_edit_from_unconstrained(w_raw, prob)
                else:
                    n_infeasible_base += 1
                    fallback_hold = True
                    status_label = "unconstrained_lp_infeasible_hold_prev"
            else:
                r = solve_lp(prob, lam_opt, delta_ind, delta_style)
                n_main_lp_solves += 1
                n_lp_calls_this_reb += 1
                main_solve_ms_sum += r["solve_ms"]
                lp_main_ms_all.append(r["solve_ms"])
                if r["status_str"] == "optimal":
                    w_vec = r["w_target"]
                else:
                    n_infeasible_base += 1
                    if r["status_str"] == "infeasible":
                        infeas_diag = diagnose_infeasible(prob, lam_opt, delta_ind, delta_style)
                        cause = infeas_diag["infeasible_cause_label"]
                    else:
                        infeas_diag = {"infeasible_cause_label": f"lp_status_{r['status_str']}"}
                        cause = f"lp_status_{r['status_str']}"
                    cause_counts[cause] = cause_counts.get(cause, 0) + 1
                    infeasible_events.append({
                        "trade_date": panel.dates[d],
                        "signal_date": panel.dates[t_sig],
                        "scenario_id": scenario["scenario_id"],
                        **infeas_diag,
                        "w_fixed_sum": w_fixed_sum,
                        "delta_ind": delta_ind,
                        "delta_style": delta_style,
                        "after_relaxation_failed": False,
                    })
                    fallback_hold = True
                    status_label = "infeasible_hold_prev"

            # Fallback: hold previous positions unchanged (zero trades, zero fee)
            to_oneway = 0.0
            to_twoleg = 0.0
            fee_frac = 0.0
            B_val = S_val = F = 0.0
            V_post = V_pre
            fee_drag_day = 0.0

            if w_vec is None or fallback_hold:
                n_unresolved_hold += 1
                # Positions unchanged q, cash unchanged
                w_target_full = w_prev_full.copy()
                viol = measure_band_violation(prob, prob.w_prev, delta_ind, delta_style)
                # Note: holding prev is NOT a proposed trade, so only record band state separately (not LP target viol)
            else:
                # Execute desired weights w_vec on var_cols into share/cash ledger with exact fee accounting
                v_fixed_val = float((q * marks["p_open_mark"])[fixed_held_mask].sum())
                v_cur_vars = v_open[var_cols]
                wv = np.asarray(w_vec, dtype=np.float64)
                wv_sum = float(wv.sum())
                budget_rhs = max(0.0, 1.0 - float(prob.w_fixed_sum))
                assert abs(wv_sum - budget_rhs) < 1e-5, f"LP w sum {wv_sum} != budget RHS {budget_rhs}"
                var_share = wv / wv_sum if wv_sum > 1e-12 else wv
                V_post_est = V_pre
                for _ in range(6):
                    v_des_vars = (V_post_est - v_fixed_val) * var_share
                    dv = v_des_vars - v_cur_vars
                    b_vars = np.maximum(dv, 0.0)
                    s_vars = np.maximum(-dv, 0.0)
                    b_ideal = np.zeros(N, dtype=np.float64)
                    s_ideal = np.where(idealized_sell_mask, v_open, 0.0)
                    B_val = float(b_vars.sum())
                    S_val = float(s_vars.sum() + s_ideal.sum())
                    F = c_buy * B_val + c_sell * S_val
                    V_post_est = V_pre - F
                # Apply final converged legs
                v_des_vars = (V_post_est - v_fixed_val) * var_share
                dv = v_des_vars - v_cur_vars
                b_vars = np.maximum(dv, 0.0)
                s_vars = np.maximum(-dv, 0.0)
                B_val = float(b_vars.sum())
                S_val = float(s_vars.sum() + s_ideal.sum())
                F = c_buy * B_val + c_sell * S_val

                v_new_vars = v_cur_vars + b_vars - s_vars
                q[var_cols] = np.where(marks["p_open_mark"][var_cols] > 0, v_new_vars / np.maximum(marks["p_open_mark"][var_cols], 1e-12), 0.0)
                q[idealized_sell_mask] = 0.0
                cash_new = cash + S_val - B_val - F
                max_cash_residual = max(max_cash_residual, abs(cash_new))
                cash = max(0.0, cash_new) if abs(cash_new) < 1e-9 else cash_new

                fee_frac = F / V_pre
                fee_drag_day = F / V_pre
                to_oneway = 0.5 * (B_val + S_val) / V_pre
                to_twoleg = (B_val + S_val) / V_pre

                viol = measure_band_violation(prob, wv, delta_ind, delta_style)
                band_viol_excess_ind.append(viol["max_industry_band_excess"])
                band_viol_excess_style.append(viol["max_style_band_excess"])
                lock_viol_excess.append(max(viol["max_buy_lock_excess"], viol["max_sell_lock_excess"]))

                w_target_full = np.zeros(N, dtype=np.float64)
                w_target_full[var_cols] = v_new_vars / max(V_post_est, 1e-12)

            reb_records.append({
                "trade_date": panel.dates[d],
                "signal_date": panel.dates[t_sig],
                "scenario_id": scenario["scenario_id"],
                "status_label": status_label,
                "signal_available": bool(signal_available),
                "is_optimal_normal": status_label == "optimal",
                "fallback_hold_prev": bool(fallback_hold or w_vec is None),
                "turnover_oneway": float(to_oneway),
                "turnover_twoleg_sum": float(to_twoleg),
                "fee_frac_of_vpre": float(fee_frac),
                "n_lp_var_pool": int(nv),
                "n_limit_up_open": int(marks["limit_up"].sum()),
                "n_limit_dn_open": int(marks["limit_dn"].sum()),
                "n_suspended_open": int(marks["suspended"].sum()),
                "n_nonzero_holdings_post": int((w_target_full > 1e-4).sum()),
                "n_raw_positive_positions_post": int((w_target_full > 1e-12).sum()),
                "n_alpha_zero_filled_in_lp": n_alpha_zero_fill,
                "n_fixed_outside_lp_holdings": int(fixed_held_mask.sum()),
                "n_idealized_sold_holdings": int(idealized_sell_mask.sum()),
                "w_fixed_sum_outside_lp": w_fixed_sum,
                "n_lp_calls": n_lp_calls_this_reb,
                "main_lp_solve_ms_total": main_solve_ms_sum,
                "n_relax_stages_applied": len(relaxations_this_reb),
            })

        # Close-of-day valuation (on both rebalance and non-rebalance days)
        p_close = marks["p_close_mark"]
        equity_close = float(cash + np.dot(q, p_close))
        last_close_mark = p_close
        nav_close = equity_close  # initial capital = 1.0
        r_p = nav_close / prev_nav_close - 1.0
        bc_now = panel.bench_close_905[d]
        bc_base = prev_bench_close if np.isfinite(prev_bench_close) and prev_bench_close > 0 else bench_start_base
        r_b = float(bc_now / bc_base - 1.0) if (np.isfinite(bc_now) and bc_base and bc_base > 0) else 0.0
        bench_nav = bc_now / bench_start_base

        pos_val_close = q * p_close
        eod_w = pos_val_close / equity_close if equity_close > 0 else np.zeros(N)
        daily_rows.append({
            "trade_date": panel.dates[d],
            "nav": nav_close,
            "bench_nav_000905": bench_nav,
            "excess_nav_geom": nav_close / bench_nav if bench_nav > 0 else np.nan,
            "r_p": r_p,
            "r_b": r_b,
            "r_active": r_p - r_b,
            "fee_return_drag": fee_drag_day,
            "eod_holdings_count_gt1e-4": int((eod_w > 1e-4).sum()),
        })
        prev_nav_close = nav_close
        prev_bench_close = bc_now

    # Aggregate metrics
    nav_arr = np.array([r["nav"] for r in daily_rows], dtype=np.float64)
    bench_arr = np.array([r["bench_nav_000905"] for r in daily_rows], dtype=np.float64)
    ex_nav = nav_arr / bench_arr
    r_p_arr = np.array([r["r_p"] for r in daily_rows], dtype=np.float64)
    r_b_arr = np.array([r["r_b"] for r in daily_rows], dtype=np.float64)
    r_act = r_p_arr - r_b_arr
    n_days = len(daily_rows)
    years_frac = n_days / 252.0

    ann_ret_strat = float(nav_arr[-1] ** (1.0 / years_frac) - 1.0)
    ann_ret_bench = float(bench_arr[-1] ** (1.0 / years_frac) - 1.0)
    ann_ex_arith = float(r_act.mean() * 252.0)
    ann_ex_geom = float((nav_arr[-1] / bench_arr[-1]) ** (1.0 / years_frac) - 1.0)
    sd_act = float(r_act.std(ddof=1))
    ir_ann = float(np.sqrt(252.0) * r_act.mean() / sd_act) if sd_act > 1e-12 else None
    te_ann = float(np.sqrt(252.0) * sd_act)

    n_reb = len(reb_records)
    normal_recs = [r for r in reb_records if r["is_optimal_normal"]]
    to_on_all = np.array([r["turnover_oneway"] for r in reb_records], dtype=np.float64)
    to_tw_all = np.array([r["turnover_twoleg_sum"] for r in reb_records], dtype=np.float64)
    hold_all = np.array([r["n_nonzero_holdings_post"] for r in reb_records], dtype=np.float64)
    hold_normal = np.array([r["n_nonzero_holdings_post"] for r in normal_recs], dtype=np.float64) if normal_recs else np.array([np.nan])

    def _stats(arr: np.ndarray) -> dict:
        a = np.asarray(arr, dtype=np.float64)
        a = a[np.isfinite(a)]
        if not len(a):
            return {"mean": None, "p10": None, "p50": None, "p90": None, "min": None, "max": None}
        return {
            "mean": float(a.mean()), "p10": float(np.quantile(a, 0.1)), "p50": float(np.quantile(a, 0.5)),
            "p90": float(np.quantile(a, 0.9)), "min": float(a.min()), "max": float(a.max()),
        }

    hold_buckets = {
        "lt_20": int((hold_all < 20).sum()),
        "20_to_50": int(((hold_all >= 20) & (hold_all < 50)).sum()),
        "50_to_100": int(((hold_all >= 50) & (hold_all < 100)).sum()),
        "100_to_200": int(((hold_all >= 100) & (hold_all < 200)).sum()),
        "200_to_500": int(((hold_all >= 200) & (hold_all < 500)).sum()),
        "gte_500": int((hold_all >= 500).sum()),
    }

    summary = {
        **{k: v for k, v in scenario.items()},
        "n_trading_days": n_days,
        "window_start_date": panel.dates[sample_start_idx],
        "window_end_date": panel.dates[sample_end_idx],
        "n_rebalances": n_reb,
        "min_lp_var_pool_size": min((r["n_lp_var_pool"] for r in reb_records), default=0),
        "n_rebalances_lp_pool_lt50": int(sum(1 for r in reb_records if r["n_lp_var_pool"] < 50)),
        "max_limit_up_open_count_on_reb": max((r["n_limit_up_open"] for r in reb_records), default=0),
        "max_limit_dn_open_count_on_reb": max((r["n_limit_dn_open"] for r in reb_records), default=0),
        "mean_limit_up_open_count_on_reb": float(np.mean([r["n_limit_up_open"] for r in reb_records])) if reb_records else None,
        "first_rebalance_exec_date": reb_records[0]["trade_date"] if reb_records else None,
        "nav_end": float(nav_arr[-1]),
        "bench_000905_nav_end": float(bench_arr[-1]),
        "excess_nav_geom_end": float(ex_nav[-1]),
        "ann_return_strategy": ann_ret_strat,
        "ann_return_bench_000905": ann_ret_bench,
        "ann_excess_arith_252": ann_ex_arith,
        "ann_excess_geom": ann_ex_geom,
        "ir_ann_daily_active": ir_ann,
        "te_ann_active": te_ann,
        "max_drawdown_abs": _max_drawdown(nav_arr),
        "max_drawdown_excess": _max_drawdown(ex_nav),
        "mean_turnover_oneway_per_reb": float(to_on_all.mean()) if n_reb else None,
        "mean_turnover_twoleg_sum_per_reb": float(to_tw_all.mean()) if n_reb else None,
        "ann_turnover_oneway_x126": float(to_on_all.mean() * REBAL_PER_YEAR) if n_reb else None,
        "ann_turnover_twoleg_x126": float(to_tw_all.mean() * REBAL_PER_YEAR) if n_reb else None,
        "ann_turnover_oneway_actual_freq": float(to_on_all.sum() / years_frac) if n_reb else None,
        "ann_turnover_twoleg_actual_freq": float(to_tw_all.sum() / years_frac) if n_reb else None,
        "mean_fee_frac_per_reb": float(np.mean([r["fee_frac_of_vpre"] for r in reb_records])) if n_reb else None,
        "ann_cost_drag_252_approx": float(np.sum([r["fee_return_drag"] for r in daily_rows]) / years_frac),
        "ann_gross_excess_arith_approx": float(np.mean(r_act + np.array([r["fee_return_drag"] for r in daily_rows])) * 252.0),
        "holdings_count_all_rebalances": _stats(hold_all),
        "holdings_count_normal_only": _stats(hold_normal),
        "holdings_count_buckets": hold_buckets,
        "eod_holdings_count_mean": float(np.mean([r["eod_holdings_count_gt1e-4"] for r in daily_rows])),
        "n_main_lp_solves": n_main_lp_solves,
        "mean_lp_solve_ms": float(np.mean([r["main_lp_solve_ms_total"] / max(r["n_lp_calls"], 1) for r in reb_records])),
        "max_single_rebalance_lp_ms": float(max((r["main_lp_solve_ms_total"] for r in reb_records), default=0.0)),
        "n_infeasible_base": n_infeasible_base,
        "infeasible_base_rate": float(n_infeasible_base / n_reb) if n_reb else None,
        "n_fallback_hold_prev": n_unresolved_hold,
        "fallback_hold_prev_rate": float(n_unresolved_hold / n_reb) if n_reb else None,
        "n_signal_unavailable_hold_prev": n_signal_unavailable_hold_prev,
        "signal_available_rebalance_count": n_reb - n_signal_unavailable_hold_prev,
        "n_rebalances_with_relaxation": n_relax_applied_rebalances,
        "infeasible_cause_counts": cause_counts,
        "band_violation_bounds_or_manual_targets": {
            "mean_max_industry_band_excess": float(np.mean(band_viol_excess_ind)) if band_viol_excess_ind else None,
            "max_max_industry_band_excess": float(np.max(band_viol_excess_ind)) if band_viol_excess_ind else None,
            "mean_max_style_band_excess": float(np.mean(band_viol_excess_style)) if band_viol_excess_style else None,
            "max_max_style_band_excess": float(np.max(band_viol_excess_style)) if band_viol_excess_style else None,
            "n_rebalances_with_material_band_viol_gt1e-6": int(sum(1 for i in range(len(band_viol_excess_ind)) if band_viol_excess_ind[i] > 1e-6 or band_viol_excess_style[i] > 1e-6)),
            "n_targets_with_material_lock_viol_gt1e-6": int(sum(1 for x in lock_viol_excess if x > 1e-6)),
        },
        "mean_alpha_zero_filled_count_in_lp": float(np.mean(alpha_zero_fill_counts)) if alpha_zero_fill_counts else None,
        "mean_fixed_outside_lp_count": float(np.mean(fixed_outside_counts)) if fixed_outside_counts else None,
        "mean_idealized_sold_count": float(np.mean(idealized_sell_counts)) if idealized_sell_counts else None,
        "max_cash_after_trade_residual": max_cash_residual,
        "manual_raw_lp_unwanted_untradable_trade_instances": manual_raw_wanted_untradable_count if arm == "manual_edit" else None,
    }

    return {
        "summary": summary,
        "daily_rows": daily_rows,
        "rebalance_records": reb_records,
        "infeasible_events": infeasible_events,
        "relax_events": relax_events,
    }

