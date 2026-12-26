"""THROWAWAY PROTOTYPE (#407): cost-penalty LP with industry/style bands & variable bounds.

LP math contract (user-confirmed #407 Round 1 Q4 & Round 2):
- Decision vector x = [w (Nv), b_leg (Nv), s_leg (Nv)] with w, b_leg, s_leg >= 0.
- Trade identity: w_i - b_leg,i + s_leg,i = w_prev_drift,i (Nv rows in A_eq).
- Budget: sum_{var} w_i = 1 - w_fixed_sum (1 row in A_eq; full-investment, cash handled in P&L).
- Objective (min): -w'E(eps) + (lam_opt/2) * sum(b_leg + s_leg).
  Under B=S (full investment, no cash change in variable pool), symmetric lam_opt/2 on b,s
  equals report's Tc * sum|w - w_prev| / 2 = lam_opt * B. E(eps) is 2-day horizon return:
  NEVER divide by d or multiply by 252.
- Untradable rules are PURE bounds on b_leg/s_leg (and w in [0,1]):
  can_buy[i] == False  -> b_leg[i] upper bound = 0  (=> w_i <= w_prev_i; if w_prev_i=0 then w_i=0)
  can_sell[i] == False -> s_leg[i] upper bound = 0  (=> w_i >= w_prev_i; if also b ub=0 then w_i == w_prev_i)
  NO post-solve manual weight modification in bounds mode.
- Industry bands on 38 economic industries only (UNKNOWN excluded):
  (1 - delta_ind)*b_ind,g - fixed_ind,g <= X_ind,g' w <= (1 + delta_ind)*b_ind,g - fixed_ind,g
- Style bands centered at d_S = X_style' b (NOT zero):
  d_S,m - delta_style - fixed_style,m <= X_style,m' w <= d_S,m + delta_style - fixed_style,m
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np
from scipy.optimize import linprog
from scipy.sparse import csc_matrix

BOUND_VIOL_TOL = 1e-6  # material violation threshold (solver feasibility tol is ~1e-7/1e-9)


@dataclass
class LPProblem:
    var_cols: np.ndarray          # (Nv,) global stock indices in LP variable pool
    alpha: np.ndarray             # (Nv,) E(eps)
    w_prev: np.ndarray            # (Nv,) w_prev_drift weights (relative to pre-trade equity V_pre)
    w_fixed_sum: float            # sum of w_prev_drift weights outside variable pool
    can_buy: np.ndarray           # (Nv,) bool
    can_sell: np.ndarray          # (Nv,) bool
    X_ind: np.ndarray             # (Nv, 38) industry 0/1 rows on 38 economic industries
    b_ind: np.ndarray             # (38,) benchmark industry weights (may include b_ind,UNKNOWN outside sum)
    fixed_ind_w: np.ndarray       # (38,) fixed-outside holdings industry weights
    X_style: np.ndarray           # (Nv, 4) style loadings
    d_S: np.ndarray               # (4,) benchmark style exposure
    fixed_style_w: np.ndarray     # (4,) fixed-outside holdings style contribution (0 when unknown/NaN)


def build_lp_arrays(prob: LPProblem, lam_opt: float, delta_ind: float, delta_style: float,
                    include_industry: bool = True, include_style: bool = True,
                    relax_locks: bool = False):
    nv = len(prob.var_cols)
    c = np.concatenate([(-np.asarray(prob.alpha, dtype=np.float64)),
                        np.full(nv, lam_opt / 2.0),
                        np.full(nv, lam_opt / 2.0)])

    # Variable bounds: w in [0,1]; b_leg in [0, ub_buy]; s_leg in [0, ub_sell]
    if relax_locks:
        ub_b = np.ones(nv, dtype=np.float64)
        ub_s = np.ones(nv, dtype=np.float64)
    else:
        ub_b = np.where(prob.can_buy, 1.0, 0.0)
        ub_s = np.where(prob.can_sell, 1.0, 0.0)
    bounds = np.vstack([
        np.column_stack([np.zeros(nv), np.ones(nv)]),
        np.column_stack([np.zeros(nv), ub_b]),
        np.column_stack([np.zeros(nv), ub_s]),
    ])

    # Equality constraints via pure COO triplets: row 0 budget (sum w = 1 - w_fixed_sum), rows 1..nv trade identity
    rows_id = np.arange(1, nv + 1, dtype=np.int64)
    cols_id = np.arange(nv, dtype=np.int64)
    eq_rows = np.concatenate([np.zeros(nv, dtype=np.int64), rows_id, rows_id, rows_id])
    eq_cols = np.concatenate([cols_id, cols_id, nv + cols_id, 2 * nv + cols_id])
    eq_vals = np.concatenate([np.ones(nv), np.ones(nv), -np.ones(nv), np.ones(nv)])
    A_eq = csc_matrix((eq_vals, (eq_rows, eq_cols)), shape=(nv + 1, 3 * nv))
    budget_rhs = max(0.0, 1.0 - float(prob.w_fixed_sum))
    b_eq = np.concatenate([[budget_rhs], np.asarray(prob.w_prev, dtype=np.float64)])

    # Inequality constraints A_ub x <= b_ub (nonzero only on w block columns 0..nv-1)
    ub_r_list, ub_c_list, ub_v_list, ub_b_list = [], [], [], []
    row_offset = 0

    def _add_rows(mat_rows_by_vars, rhs_vals):
        nonlocal row_offset
        assert mat_rows_by_vars.shape[0] == len(rhs_vals)
        r, c = np.nonzero(mat_rows_by_vars)
        ub_r_list.append(r + row_offset)
        ub_c_list.append(c.astype(np.int64))
        ub_v_list.append(mat_rows_by_vars[r, c])
        ub_b_list.append(rhs_vals)
        row_offset += mat_rows_by_vars.shape[0]

    row_ind_sum = prob.X_ind.sum(axis=1)
    assert np.all(np.isclose(row_ind_sum, 0.0) | np.isclose(row_ind_sum, 1.0)), "X_ind rows must be 0/1 indicator rows"
    if include_industry and nv > 0:
        XT = prob.X_ind.T  # (38, nv): one row per economic industry
        _add_rows(XT, (1.0 + delta_ind) * prob.b_ind - prob.fixed_ind_w)
        _add_rows(-XT, -(1.0 - delta_ind) * prob.b_ind + prob.fixed_ind_w)
    if include_style and nv > 0:
        ST = prob.X_style.T  # (4, nv): one row per style
        _add_rows(ST, prob.d_S + delta_style - prob.fixed_style_w)
        _add_rows(-ST, -(prob.d_S - delta_style - prob.fixed_style_w))

    if row_offset > 0:
        A_ub = csc_matrix((np.concatenate(ub_v_list), (np.concatenate(ub_r_list), np.concatenate(ub_c_list))), shape=(row_offset, 3 * nv))
        b_ub = np.concatenate(ub_b_list)
    else:
        A_ub, b_ub = None, None

    return c, A_ub, b_ub, A_eq, b_eq, bounds


def solve_lp(prob: LPProblem, lam_opt: float, delta_ind: float, delta_style: float,
             include_industry: bool = True, include_style: bool = True,
             relax_locks: bool = False) -> dict:
    t0 = time.perf_counter()
    c, A_ub, b_ub, A_eq, b_eq, bounds = build_lp_arrays(
        prob, lam_opt, delta_ind, delta_style,
        include_industry=include_industry, include_style=include_style,
        relax_locks=relax_locks,
    )
    res = linprog(c, A_ub=A_ub, b_ub=b_ub, A_eq=A_eq, b_eq=b_eq, bounds=bounds, method="highs")
    dt_ms = (time.perf_counter() - t0) * 1000.0
    nv = len(prob.var_cols)
    out = {
        "solve_ms": dt_ms,
        "status_code": int(res.status),
        "status_str": ("optimal" if res.status == 0 else ("infeasible" if res.status == 2 else f"other_status_{res.status}")),
        "w_target": None,
        "fun": float(res.fun) if res.fun is not None else None,
        "nit": int(getattr(res, "nit", -1) or -1),
    }
    if res.status == 0 and res.x is not None:
        w = np.asarray(res.x[:nv], dtype=np.float64)
        w[np.abs(w) < 1e-12] = 0.0
        out["w_target"] = w
    return out


def measure_band_violation(prob: LPProblem, w_vec: np.ndarray, delta_ind: float, delta_style: float) -> dict:
    """Compute raw exceedance of w_vec (length Nv, weights summing with fixed to ~1) above band limits."""
    ind_w = prob.X_ind.T @ w_vec  # 38 industries
    fixed_total_ind = prob.fixed_ind_w + ind_w
    ind_lo = (1.0 - delta_ind) * prob.b_ind
    ind_hi = (1.0 + delta_ind) * prob.b_ind
    ind_excess_upper = np.maximum(0.0, fixed_total_ind - ind_hi)
    ind_excess_lower = np.maximum(0.0, ind_lo - fixed_total_ind)
    ind_viol = np.maximum(ind_excess_upper, ind_excess_lower)
    # Exclude industries where BOTH bounds are 0 and fixed weight is 0 (b_ind=0 imposes w=0 — count it, it's a real band)
    st_w = prob.X_style.T @ w_vec
    fixed_total_st = prob.fixed_style_w + st_w
    st_lo = prob.d_S - delta_style
    st_hi = prob.d_S + delta_style
    st_viol = np.maximum(np.maximum(0.0, fixed_total_st - st_hi), np.maximum(0.0, st_lo - fixed_total_st))

    # Also compute active violations of w vs variable bounds (untradable locks) from delta w
    dw = w_vec - prob.w_prev
    buy_lock_viol = np.where(~prob.can_buy, np.maximum(0.0, dw), 0.0)   # w - w_prev > 0 when cannot buy
    sell_lock_viol = np.where(~prob.can_sell, np.maximum(0.0, -dw), 0.0) # w - w_prev < 0 when cannot sell

    return {
        "max_industry_band_excess": float(ind_viol.max()) if len(ind_viol) else 0.0,
        "n_industry_band_violated_rows": int((ind_viol > BOUND_VIOL_TOL).sum()),
        "max_style_band_excess": float(st_viol.max()) if len(st_viol) else 0.0,
        "n_style_band_violated_rows": int((st_viol > BOUND_VIOL_TOL).sum()),
        "max_buy_lock_excess": float(buy_lock_viol.max()) if len(buy_lock_viol) else 0.0,
        "max_sell_lock_excess": float(sell_lock_viol.max()) if len(sell_lock_viol) else 0.0,
        "any_material_band_violation": bool((ind_viol > BOUND_VIOL_TOL).any() or (st_viol > BOUND_VIOL_TOL).any()),
        "any_material_lock_violation": bool((buy_lock_viol > BOUND_VIOL_TOL).any() or (sell_lock_viol > BOUND_VIOL_TOL).any()),
        "worst_industry_row": int(np.argmax(ind_viol)) if len(ind_viol) and ind_viol.max() > 0 else None,
        "worst_style_col": int(np.argmax(st_viol)) if len(st_viol) and st_viol.max() > 0 else None,
    }


def manual_edit_from_unconstrained(w_raw: np.ndarray, prob: LPProblem) -> np.ndarray:
    """Manual overwrite of locked weights to w_prev_drift and proportional rescale of free weights."""
    locked = (~prob.can_buy) | (~prob.can_sell)
    w_man = w_raw.copy()
    w_man[locked] = prob.w_prev[locked]
    budget_rhs = max(0.0, 1.0 - float(prob.w_fixed_sum))
    free = ~locked
    cur_sum = float(w_man.sum())
    if free.any():
        free_sum = float(w_man[free].sum())
        target_free_sum = max(0.0, budget_rhs - float(w_man[locked].sum()))
        if free_sum > 1e-12:
            w_man[free] *= target_free_sum / free_sum
        else:
            # Degenerate fallback: distribute equally over free names (disclosed edge case)
            w_man[free] = target_free_sum / int(free.sum())
    elif abs(cur_sum - budget_rhs) > 1e-6:
        # All locked: return locked values (infeasible budget if sum mismatch, caller records)
        return w_man
    return np.maximum(0.0, w_man)


def diagnose_infeasible(prob: LPProblem, lam_opt: float, delta_ind: float, delta_style: float) -> dict:
    """Run 3 diagnostic sub-solves at an infeasible rebalance date."""
    t_ind = solve_lp(prob, lam_opt, delta_ind, delta_style, include_industry=True, include_style=False)
    t_st = solve_lp(prob, lam_opt, delta_ind, delta_style, include_industry=False, include_style=True)
    t_lock = solve_lp(prob, lam_opt, delta_ind, delta_style, include_industry=True, include_style=True, relax_locks=True)
    feas_wo_style = t_ind["status_str"] == "optimal"
    feas_wo_ind = t_st["status_str"] == "optimal"
    feas_wo_lock = t_lock["status_str"] == "optimal"
    n_work = int(feas_wo_style) + int(feas_wo_ind) + int(feas_wo_lock)
    if n_work == 1:
        if feas_wo_style:
            label = "style_band_only"
        elif feas_wo_ind:
            label = "industry_band_only"
        else:
            label = "tradability_locks_only"
    elif n_work == 0:
        label = "combined_conflict"
    else:
        label = "multi_single_relax_each_works"
    return {
        "feasible_without_style_band": feas_wo_style,
        "feasible_without_industry_band": feas_wo_ind,
        "feasible_without_tradability_locks": feas_wo_lock,
        "infeasible_cause_label": label,
    }
