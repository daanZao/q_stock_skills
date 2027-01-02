"""纯多头 LP 组合构造核心（SciPy `linprog` HiGHS + 稀疏矩阵，六状态机与 B_lex / A 阶梯 / C 原仓对照）。

口径锁定（Spec §5.4–§5.7）：
- 变量拼接 `[w, b, s]`（`>=0`），`w - b + s = w_prev_drift_pool`，预算 `Σ w_pool + w_fixed_sum = 1`。
- 目标 `max w'E(ε) - λ_b Σ b - λ_s Σ s`（minimize 取负号）；decoupled 腿系数 `(λ_b, λ_s)`，bound_tc 腿系数 `(TC/3, 2TC/3)`。
- 行业带仅前 38 个经济行业列（第 38 索引 `UNKNOWN` 不进 38 行带，仅披露权重）；风格带 9 列（X_style 已标准化）。
- B_lex 只松弛行业/风格带（加非负松弛变量两阶段求解），绝不放松交易锁、`w>=0` 或预算；仅当首轮强平冲突无解时退 `w_i<=0` 强平上界为仅禁买（`forced_exit_deferred=True`）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
from scipy.optimize import linprog  # type: ignore[import-untyped]
from scipy.sparse import csc_matrix, eye, hstack, vstack  # type: ignore[import-untyped]

from qstock_factor.apply.params import lp_leg_penalties
from qstock_factor.constants import STYLE_9
from qstock_factor.errors import FactorCliError

SOLVER_STATUSES = (
    "optimal",
    "optimal_relaxed",
    "signal_unavailable_hold_prev",
    "benchmark_unavailable_hold_prev",
    "hard_infeasible_hold_prev",
    "solver_error_hold_prev",
)
SKIP_REASON_BY_STATUS: dict[str, str | None] = {
    "optimal": None,
    "optimal_relaxed": None,
    "signal_unavailable_hold_prev": "signal_unavailable",
    "benchmark_unavailable_hold_prev": "benchmark_unavailable",
    "hard_infeasible_hold_prev": "lp_hard_infeasible",
    "solver_error_hold_prev": "solver_error",
}

_TOL = 1e-9


def _bool_arr(v: Sequence[bool] | np.ndarray | None, n: int) -> np.ndarray:
    if v is None:
        return np.zeros(n, dtype=bool)
    arr = np.asarray(v, dtype=bool)
    if arr.shape != (n,):
        raise ValueError(f"布尔掩码形状 {arr.shape} 与 N={n} 不符")
    return arr


def _solver_options(params: Mapping[str, Any]) -> dict[str, Any]:
    opts = dict(params.get("solver_options") or {})
    out: dict[str, Any] = {}
    for k in ("primal_feasibility_tolerance", "dual_feasibility_tolerance"):
        if k in opts and opts[k] is not None:
            out[k] = float(opts[k])
    return out or {"primal_feasibility_tolerance": 1e-9, "dual_feasibility_tolerance": 1e-9}


def _relax_diagnostics(
    w_full: np.ndarray,
    *,
    b_ind38: np.ndarray,
    x_ind: np.ndarray,
    b_bench: np.ndarray,
    x_style: np.ndarray | None,
    delta_ind: float,
    delta_style: float,
    ind_codes: list[str],
) -> dict[str, Any]:
    x_ind_t_w = x_ind[:, :38].T @ w_full
    abs_dev_ind = np.abs(x_ind_t_w - b_ind38)
    ind_excess = np.maximum(0.0, abs_dev_ind - delta_ind * b_ind38)
    d_style = x_style.T @ b_bench if x_style is not None and x_style.size else np.zeros(0)
    w_style = x_style.T @ w_full if x_style is not None and x_style.size else np.zeros(0)
    abs_dev_sty = np.abs(w_style - d_style)
    sty_excess = np.maximum(0.0, abs_dev_sty - delta_style) if sty_excess_size(w_style) else np.zeros(0)
    return {
        "base_infeasible_flag": True,
        "sum_norm_slack": None,
        "active_ind_abs_dev_max": float(abs_dev_ind.max()) if abs_dev_ind.size else 0.0,
        "active_ind_band_excess_max": float(ind_excess.max()) if ind_excess.size else 0.0,
        "active_style_dev_max": float(abs_dev_sty.max()) if abs_dev_sty.size else 0.0,
        "active_style_band_excess_max": float(sty_excess.max()) if sty_excess.size else 0.0,
        "relaxed_industries": [ind_codes[g] for g in range(38) if ind_excess[g] > 1e-9],
        "relaxed_styles": [STYLE_9[m] for m in range(len(STYLE_9)) if m < sty_excess.size and sty_excess[m] > 1e-9],
        "forced_exit_deferred": False,
    }


def sty_excess_size(w_style: np.ndarray) -> int:
    return int(w_style.size)


def _base_result(w_target_full: np.ndarray, w_lp_var: np.ndarray, b_leg: np.ndarray, s_leg: np.ndarray, w_fixed: np.ndarray) -> dict[str, Any]:
    return {
        "w_target_full": np.asarray(w_target_full, dtype=np.float64).copy(),
        "w_lp_var": np.asarray(w_lp_var, dtype=np.float64).copy(),
        "b_leg_weight": np.asarray(b_leg, dtype=np.float64).copy(),
        "s_leg_weight": np.asarray(s_leg, dtype=np.float64).copy(),
        "w_fixed": np.asarray(w_fixed, dtype=np.float64).copy(),
    }


def solve_lp_step(
    *,
    alpha: Sequence[float] | np.ndarray,
    x_industry: np.ndarray,
    x_style: np.ndarray | None,
    b_benchmark: np.ndarray,
    w_prev_drift: np.ndarray,
    params: Mapping[str, Any],
    u_buy_mask: Sequence[bool] | np.ndarray,
    suspended_mask: Sequence[bool] | np.ndarray | None = None,
    limit_up_open_mask: Sequence[bool] | np.ndarray | None = None,
    limit_down_open_mask: Sequence[bool] | np.ndarray | None = None,
    preclose_missing_mask: Sequence[bool] | np.ndarray | None = None,
    in_delist_period_mask: Sequence[bool] | np.ndarray | None = None,
    x_style_missing_mask: Sequence[bool] | np.ndarray | None = None,
    prev_close_limit_up_mask: Sequence[bool] | np.ndarray | None = None,
    signal_available: bool = True,
    warmup_status: str = "ready",
    n_cs_t0: int | None = None,
    benchmark_available: bool = True,
    command_mode: str = "signal",
) -> dict[str, Any]:
    alpha = np.asarray(alpha, dtype=np.float64).reshape(-1)
    n = int(alpha.shape[0])
    x_ind = np.asarray(x_industry, dtype=np.float64)
    x_sty = np.asarray(x_style, dtype=np.float64) if x_style is not None else None
    b_bench = np.asarray(b_benchmark, dtype=np.float64).reshape(n)
    w_prev = np.asarray(w_prev_drift, dtype=np.float64).reshape(n)

    b_ind38 = x_ind[:, :38].T @ b_bench
    b_unknown_w = float((b_bench * x_ind[:, 38]).sum())

    is_held = w_prev > 1e-15
    u_buy = _bool_arr(u_buy_mask, n)
    susp = _bool_arr(suspended_mask, n)
    lu = _bool_arr(limit_up_open_mask, n)
    ld = _bool_arr(limit_down_open_mask, n)
    pre_miss = _bool_arr(preclose_missing_mask, n)
    delist_p = _bool_arr(in_delist_period_mask, n)
    xs_miss = _bool_arr(x_style_missing_mask, n)
    pclose_lu = _bool_arr(prev_close_limit_up_mask, n)

    min_cs_gate = max(250, int(params.get("min_cross_section_n", 250)))
    n_cs_bad = (n_cs_t0 is not None and int(n_cs_t0) < min_cs_gate)
    sig_ok = bool(signal_available) and warmup_status == "ready" and not n_cs_bad

    # 信号可用性优先于 L4 基准可用性（两者同时不可用时仍判 signal_unavailable）
    if not sig_ok or not benchmark_available:
        if not sig_ok:
            # 池外/池内全部保持原漂移权重，LP 变量腿均为 0
            return {
                "solver_status": "signal_unavailable_hold_prev",
                "skip_reason": SKIP_REASON_BY_STATUS["signal_unavailable_hold_prev"],
                "base_infeasible_flag": False,
                "base_infeasible_count": 0,
                "w_fixed_sum": float(w_prev.sum()),
                "budget_rhs": float(1.0 - w_prev.sum()),
                "portfolio_unknown_weight": float((w_prev * x_ind[:, 38]).sum()),
                "benchmark_unknown_weight": b_unknown_w,
                "constraint_relaxations": None,
                "n_held_zero_alpha_imputed": 0,
                "n_limit_price_missing_locked": 0,
                "forced_exit_deferred": False,
                "linprog_status_code": None,
                "fallback_mode": params["fallback_policy"]["mode"],
                "objective_alpha_term": None,
                "objective_leg_cost": 0.0,
                "pool_indices": [],
                **_base_result(w_prev, w_prev.copy(), np.zeros(n), np.zeros(n), np.where(is_held, w_prev, 0.0)),
            }
        if command_mode == "signal":
            raise FactorCliError("benchmark_constraints_unavailable", "信号构建要求当日中证500基准权重 b 可用（L4），快照缺失或未覆盖该日")
        return {
            "solver_status": "benchmark_unavailable_hold_prev",
            "skip_reason": SKIP_REASON_BY_STATUS["benchmark_unavailable_hold_prev"],
            "base_infeasible_flag": False,
            "base_infeasible_count": 0,
            "w_fixed_sum": float(w_prev.sum()),
            "budget_rhs": float(1.0 - w_prev.sum()),
            "portfolio_unknown_weight": float((w_prev * x_ind[:, 38]).sum()),
            "benchmark_unknown_weight": b_unknown_w,
            "constraint_relaxations": None,
            "n_held_zero_alpha_imputed": 0,
            "n_limit_price_missing_locked": 0,
            "forced_exit_deferred": False,
            "linprog_status_code": None,
            "fallback_mode": params["fallback_policy"]["mode"],
            "objective_alpha_term": None,
            "objective_leg_cost": 0.0,
            "pool_indices": [],
            **_base_result(w_prev, w_prev.copy(), np.zeros(n), np.zeros(n), np.where(is_held, w_prev, 0.0)),
        }

    # 变量池：可买候选（含 alpha 有限） ∪ 当前持仓；缺 X_style 的持仓进池外 w_fixed（不从目标消失）
    in_pool = (u_buy & np.isfinite(alpha)) | is_held
    fixed_mask = xs_miss & is_held
    in_pool = in_pool & ~fixed_mask
    pool_idx = np.flatnonzero(in_pool).astype(int)
    m = int(pool_idx.size)
    w_fixed_full = np.where(fixed_mask, w_prev, 0.0)
    w_fixed_sum = float(w_fixed_full.sum())
    if w_fixed_sum > 1.0 + 1e-9:
        raise ValueError(f"w_fixed_sum={w_fixed_sum:.12f} > 1 + 1e-9（池外固定持仓超满仓，禁止 np.clip 掩盖）")
    budget_rhs = 1.0 - w_fixed_sum
    if budget_rhs < -1e-12:
        raise ValueError(f"budget_rhs={budget_rhs} 非法（w_fixed_sum 超界）")

    # 边界：拼接 [w (M), b (M), s (M)]
    ub_w = np.full(m, np.inf, dtype=np.float64)
    ub_b = np.full(m, np.inf, dtype=np.float64)
    ub_s = np.full(m, np.inf, dtype=np.float64)
    forbid_buy_base = np.zeros(m, dtype=bool)
    n_preclose_miss_locked = 0
    n_zero_alpha_imputed = 0
    policy = params.get("held_missing_alpha_policy", "zero_neutral_alpha")
    alpha_pool_clean = np.zeros(m, dtype=np.float64)
    force_exit_slots: set[int] = set()
    prev_pool = w_prev[pool_idx]

    for j, i in enumerate(pool_idx):
        a_val = float(alpha[i])
        has_alpha = np.isfinite(a_val)
        alpha_pool_clean[j] = a_val if has_alpha else 0.0
        no_trade_both = bool(susp[i] or pre_miss[i])
        if pre_miss[i]:
            n_preclose_miss_locked += 1
        fb = no_trade_both or bool(lu[i] or not u_buy[i] or delist_p[i]) or (
            bool(params.get("exclude_prev_close_limit_up", False)) and bool(pclose_lu[i])
        )
        fs = no_trade_both or bool(ld[i])
        if delist_p[i] and is_held[i] and not fs:
            force_exit_slots.add(j)
        if is_held[i] and not has_alpha:
            n_zero_alpha_imputed += 1
            if policy == "lock_sell":
                fs = True
            elif policy == "force_sell":
                fb = True
                if not fs:
                    force_exit_slots.add(j)
        forbid_buy_base[j] = fb
        if fb:
            ub_b[j] = 0.0
        if fs:
            ub_s[j] = 0.0
    ub_w_with_force = ub_w.copy()
    for j in force_exit_slots:
        ub_w_with_force[j] = 0.0

    lam_b_eff, lam_s_eff = lp_leg_penalties(params)
    c_base = np.concatenate([-alpha_pool_clean, np.full(m, lam_b_eff), np.full(m, lam_s_eff)])

    # 拼接约束构建器
    zero_m = np.zeros(m)
    eq_trade = hstack([eye(m, format="csc"), -eye(m, format="csc"), eye(m, format="csc")], format="csc")
    eq_budget = csc_matrix(np.concatenate([np.ones(m), zero_m, zero_m]).reshape(1, 3 * m))
    A_eq_base = vstack([eq_budget, eq_trade], format="csc")
    b_eq_base = np.concatenate([[budget_rhs], prev_pool])

    # 行业（38 行上下）与风格（9 行上下）线性带（对全组合 w_total = w_var_pool + w_fixed_full 表达）
    ind_pool = x_ind[pool_idx, :38].T  # (38, M)
    ind_fixed = x_ind[:, :38].T @ w_fixed_full  # (38,)

    def _band_rows(d_ind: float, d_sty: float) -> tuple[csc_matrix, np.ndarray, csc_matrix, np.ndarray]:
        lo_ind = np.maximum(0.0, (1.0 - d_ind) * b_ind38) - ind_fixed
        hi_ind = (1.0 + d_ind) * b_ind38 - ind_fixed
        A_ind_hi = hstack([csc_matrix(ind_pool), csc_matrix((38, m)), csc_matrix((38, m))], format="csc")
        A_ind_lo = -A_ind_hi
        A_ub_ind = vstack([A_ind_hi, A_ind_lo], format="csc")
        b_ub_ind = np.concatenate([hi_ind, -lo_ind])

        if x_sty is not None and x_sty.size:
            sty_pool = x_sty[pool_idx, :].T  # (K, M)
            d_sty_bench = x_sty.T @ b_bench - x_sty.T @ w_fixed_full  # (K,)
            k = sty_pool.shape[0]
            A_sty_hi = hstack([csc_matrix(sty_pool), csc_matrix((k, m)), csc_matrix((k, m))], format="csc")
            A_ub_sty = vstack([A_sty_hi, -A_sty_hi], format="csc")
            b_ub_sty = np.concatenate([d_sty_bench + d_sty, -d_sty_bench + d_sty])
        else:
            A_ub_sty = csc_matrix((0, 3 * m))
            b_ub_sty = np.zeros(0)
        # 分块返回：hard part = bounds（已由 ub_b/ub_s/ub_w 编码）+ budget/eq；band rows 单独用于诊断与松弛
        return A_ub_ind, b_ub_ind, A_ub_sty, b_ub_sty

    bounds_base = list(zip(np.zeros(3 * m).tolist(), np.concatenate([ub_w_with_force, ub_b, ub_s]).tolist()))

    def _bounds_violation(y: np.ndarray, uw: np.ndarray, ub: np.ndarray, us: np.ndarray) -> float:
        w, b, s = y[:m], y[m:2 * m], y[2 * m:3 * m]
        viol = [max(0.0, float(-np.min(np.concatenate([w, b, s])))) if y.size else 0.0]
        for seg, ub_seg in ((w, uw), (b, ub), (s, us)):
            finite = np.isfinite(ub_seg)
            if np.any(finite):
                viol.append(max(0.0, float(np.max(seg[finite] - ub_seg[finite]))))
        return max(viol) if viol else 0.0

    def _eq_violation(y: np.ndarray) -> float:
        return max(0.0, float(np.max(np.abs(A_eq_base @ y[:3 * m] - b_eq_base)))) if m else (0.0 if abs(budget_rhs) < _TOL else 1.0)

    def _band_violation(y: np.ndarray, d_ind: float, d_sty: float) -> float:
        A_ind, b_ind_u, A_sty, b_sty_u = _band_rows(d_ind, d_sty)
        parts = []
        if A_ind.shape[0]:
            parts.append(float(np.max(np.maximum(0.0, np.asarray(A_ind @ y[:3 * m]).ravel() - b_ind_u))))
        if A_sty.shape[0]:
            parts.append(float(np.max(np.maximum(0.0, np.asarray(A_sty @ y[:3 * m]).ravel() - b_sty_u))))
        return max(parts) if parts else 0.0

    def _run_lp(c: np.ndarray, A_ub: Any, b_ub: np.ndarray | None, A_eq: Any, b_eq: np.ndarray, bounds: list[tuple[float, float]]) -> Any:
        kwargs: dict[str, Any] = {
            "A_eq": A_eq, "b_eq": b_eq, "bounds": bounds, "method": params.get("solver_method", "highs"),
            "options": _solver_options(params),
        }
        if A_ub is not None and A_ub.shape[0] > 0:
            kwargs["A_ub"] = A_ub
            kwargs["b_ub"] = b_ub
        return linprog(c, **kwargs)

    def _pack_solution(y: np.ndarray, status_label: str, base_infeasible: bool, cr: dict[str, Any] | None, linprog_status: int | None, n_imputed: int) -> dict[str, Any]:
        w_lp = np.zeros(n, dtype=np.float64)
        b_l = np.zeros(n, dtype=np.float64)
        s_l = np.zeros(n, dtype=np.float64)
        w_lp[pool_idx] = y[:m]
        b_l[pool_idx] = y[m:2 * m]
        s_l[pool_idx] = y[2 * m:3 * m]
        w_full = w_lp + w_fixed_full
        # 非池内非固定权重股票全为 0（含 w_prev 池外非持仓 0），w_fixed 已并入
        alpha_term = float(np.dot(np.where(np.isfinite(alpha), alpha, 0.0), w_full))
        leg_cost = float(lam_b_eff * b_l.sum() + lam_s_eff * s_l.sum())
        out = {
            "solver_status": status_label,
            "skip_reason": SKIP_REASON_BY_STATUS[status_label],
            "base_infeasible_flag": bool(base_infeasible),
            "base_infeasible_count": 1 if base_infeasible else 0,
            "w_fixed_sum": w_fixed_sum,
            "budget_rhs": budget_rhs,
            "portfolio_unknown_weight": float((w_full * x_ind[:, 38]).sum()),
            "benchmark_unknown_weight": b_unknown_w,
            "constraint_relaxations": cr,
            "n_held_zero_alpha_imputed": int(n_imputed),
            "n_limit_price_missing_locked": int(n_preclose_miss_locked),
            "forced_exit_deferred": bool(cr.get("forced_exit_deferred", False)) if cr else False,
            "linprog_status_code": linprog_status,
            "fallback_mode": params["fallback_policy"]["mode"],
            "objective_alpha_term": alpha_term,
            "objective_leg_cost": leg_cost,
            "pool_indices": pool_idx.tolist(),
        }
        out.update(_base_result(w_full, w_lp, b_l, s_l, w_fixed_full))
        return out

    def _pack_hold_prev(status_label: str, base_infeasible: bool, cr: dict[str, Any] | None, linprog_status: int | None) -> dict[str, Any]:
        out = _pack_solution(np.concatenate([prev_pool, np.zeros(m), np.zeros(m)]), status_label, base_infeasible, cr, linprog_status, n_zero_alpha_imputed)
        # 保持原漂移权重（含池外 w_prev 原值）：对于池外固定持仓 w_fixed 即 w_prev；若信号不可用时已在前面返回
        # 保持所有持仓（含池外 x_style_missing）原 w_prev：
        w_full_hold = np.where(w_prev > 0.0, w_prev, 0.0)
        out["w_target_full"] = w_full_hold
        w_lp_hold = np.zeros(n)
        w_lp_hold[pool_idx] = prev_pool
        out["w_lp_var"] = w_lp_hold
        out["b_leg_weight"] = np.zeros(n)
        out["s_leg_weight"] = np.zeros(n)
        out["portfolio_unknown_weight"] = float((w_full_hold * x_ind[:, 38]).sum())
        out["objective_alpha_term"] = float(np.dot(np.where(np.isfinite(alpha), alpha, 0.0), w_full_hold))
        out["objective_leg_cost"] = 0.0
        return out

    # 1) 基础 LP
    A_ind_b, b_ind_b, A_sty_b, b_sty_b = _band_rows(float(params["delta_ind"]), float(params["delta_style"]))
    A_ub_base = vstack([A_ind_b, A_sty_b], format="csc")
    b_ub_base = np.concatenate([b_ind_b, b_sty_b])
    r0 = _run_lp(c_base, A_ub_base, b_ub_base, A_eq_base, b_eq_base, bounds_base)
    if r0.status == 0:
        if _bounds_violation(r0.x, ub_w_with_force, ub_b, ub_s) < _TOL and _eq_violation(r0.x) < _TOL and _band_violation(r0.x, float(params["delta_ind"]), float(params["delta_style"])) < _TOL:
            return _pack_solution(r0.x, "optimal", False, None, int(r0.status), n_zero_alpha_imputed)
        return _pack_hold_prev("solver_error_hold_prev", False, None, int(r0.status))
    if r0.status != 2:
        return _pack_hold_prev("solver_error_hold_prev", False, None, int(r0.status))

    # base LP 确认不可行：按 fallback_policy 分派
    fb_mode = params["fallback_policy"]["mode"]

    def _relax_diag_for(w_full_vec: np.ndarray, d_ind: float, d_sty: float) -> dict[str, Any]:
        cr = _relax_diagnostics(
            w_full_vec, b_ind38=b_ind38, x_ind=x_ind, b_bench=b_bench, x_style=x_sty,
            delta_ind=d_ind, delta_style=d_sty, ind_codes=list(params.get("industry_columns") or []),
        )
        return cr

    if fb_mode == "hold_prev":
        cr = _relax_diag_for(np.where(w_prev > 0, w_prev, 0.0), float(params["delta_ind"]), float(params["delta_style"]))
        return _pack_hold_prev("hard_infeasible_hold_prev", True, cr, int(r0.status))

    if fb_mode == "fixed_ladder_relax":
        ladder_stage = 0
        for stage, (di, ds) in enumerate([
            (float(params["delta_ind"]), float(params["fallback_policy"]["ladder_delta_style"])),
            (float(params["fallback_policy"]["ladder_delta_ind"]), float(params["fallback_policy"]["ladder_delta_ind"])),
        ], start=1):
            ai, bi, asty, bsty = _band_rows(di, ds)
            au = vstack([ai, asty], format="csc")
            bu = np.concatenate([bi, bsty])
            rl = _run_lp(c_base, au, bu, A_eq_base, b_eq_base, bounds_base)
            if rl.status == 0 and _bounds_violation(rl.x, ub_w, ub_b, ub_s) < _TOL and _eq_violation(rl.x) < _TOL and _band_violation(rl.x, di, ds) < _TOL:
                w_full_tmp = np.zeros(n)
                w_full_tmp[pool_idx] = rl.x[:m]
                w_full_tmp += w_fixed_full
                cr = _relax_diag_for(w_full_tmp, di, ds)
                cr["ladder_stage_used"] = stage
                return _pack_solution(rl.x, "optimal_relaxed", True, cr, int(rl.status), n_zero_alpha_imputed)
            ladder_stage = stage
        cr = _relax_diag_for(np.where(w_prev > 0, w_prev, 0.0), float(params["delta_ind"]), float(params["delta_style"]))
        cr["ladder_stage_used"] = ladder_stage
        return _pack_hold_prev("hard_infeasible_hold_prev", True, cr, int(r0.status))

    # b_lex：两阶段松弛行业/风格带（每个方向的 band 行配 1 个非负 slack）
    def _try_b_lex(uw: np.ndarray) -> tuple[bool, np.ndarray | None, float, int | None, bool]:
        ai, bi, asty, bsty = _band_rows(float(params["delta_ind"]), float(params["delta_style"]))
        n_ind_rows = ai.shape[0]
        n_sty_rows = asty.shape[0]
        n_slack = n_ind_rows + n_sty_rows
        # 扩展列 [w, b, s, slacks]
        # band rows：左 A y_base - s_k <= rhs -> A_ub 拼接 slack 系数块 -I
        A_ind_s = hstack([ai, -eye(n_ind_rows, format="csc")], format="csc")
        # 补齐风格 slack 位置列
        if n_sty_rows:
            A_ind_s = hstack([A_ind_s, csc_matrix((n_ind_rows, n_sty_rows))], format="csc")
        else:
            A_ind_s = hstack([A_ind_s], format="csc")
        if n_sty_rows:
            A_sty_s = hstack([asty, csc_matrix((n_sty_rows, n_ind_rows)), -eye(n_sty_rows, format="csc")], format="csc")
        else:
            A_sty_s = csc_matrix((0, 3 * m + n_slack))
        A_ub_blex = vstack([A_ind_s, A_sty_s], format="csc") if n_slack else A_ind_s
        b_ub_blex = np.concatenate([bi, bsty])

        A_eq_blex = hstack([A_eq_base, csc_matrix((A_eq_base.shape[0], n_slack))], format="csc")
        # Stage 1: min 行业 slack / 0.01 + 风格 slack / 0.1
        c1 = np.zeros(3 * m + n_slack, dtype=np.float64)
        if n_ind_rows:
            c1[3 * m:3 * m + n_ind_rows] = 1.0 / 0.01
        if n_sty_rows:
            c1[3 * m + n_ind_rows:] = 1.0 / 0.1
        bounds_blex = bounds_base[:m] + list(zip(np.zeros(2 * m).tolist(), np.concatenate([ub_b, ub_s]).tolist()))
        # 用真实 uw（含强平上界或放宽后）构造完整 bounds
        bounds_blex = list(zip(np.zeros(3 * m).tolist(), np.concatenate([uw, ub_b, ub_s]).tolist())) + [(0.0, np.inf)] * n_slack

        r1 = _run_lp(c1, A_ub_blex, b_ub_blex, A_eq_blex, b_eq_base, bounds_blex)
        if r1.status != 0:
            return False, None, 0.0, int(r1.status), False
        y1 = r1.x
        if _bounds_violation(y1, uw, ub_b, ub_s) >= _TOL or _eq_violation(y1) >= _TOL:
            return False, None, 0.0, int(r1.status), True
        s_star = float(c1 @ y1)

        # Stage 2: 加 S <= S* * (1+1e-6) + 1e-7，最小化原目标 c_base（slack 目标系数 0）
        A_ub_st2 = vstack([A_ub_blex, csc_matrix(c1.reshape(1, -1))], format="csc")
        b_ub_st2 = np.concatenate([b_ub_blex, [s_star * (1.0 + 1e-6) + 1e-7]])
        c2 = np.concatenate([c_base, np.zeros(n_slack)])
        r2 = _run_lp(c2, A_ub_st2, b_ub_st2, A_eq_blex, b_eq_base, bounds_blex)
        if r2.status != 0:
            return False, None, s_star, int(r2.status), True
        y2 = r2.x
        if _bounds_violation(y2, uw, ub_b, ub_s) >= _TOL or _eq_violation(y2) >= _TOL:
            return False, None, s_star, int(r2.status), True
        return True, y2[:3 * m], s_star, int(r2.status), False

    # 先带强平上界
    ok, y_sol, s_star, code, _ = _try_b_lex(ub_w_with_force)
    forced_deferred = False
    if not ok and force_exit_slots:
        forced_deferred = True
        # 退仅禁买：去掉 w_i<=0 强平上界（保留 b_leg=0 禁买与停牌锁）
        uw_relaxed = ub_w.copy()
        ok, y_sol, s_star, code, _ = _try_b_lex(uw_relaxed)
    if ok and y_sol is not None:
        w_full_tmp = np.zeros(n)
        w_full_tmp[pool_idx] = y_sol[:m]
        w_full_tmp += w_fixed_full
        cr = _relax_diag_for(w_full_tmp, float(params["delta_ind"]), float(params["delta_style"]))
        cr["sum_norm_slack"] = float(s_star)  # 首轮 Stage1 最小归一总松弛（当 forced_deferred 时为本轮重解的 S*）
        cr["forced_exit_deferred"] = bool(forced_deferred)
        # 同时记录 Stage 2 实际松弛便于审计
        return _pack_solution(y_sol, "optimal_relaxed", True, cr, code, n_zero_alpha_imputed)

    cr = _relax_diag_for(np.where(w_prev > 0, w_prev, 0.0), float(params["delta_ind"]), float(params["delta_style"]))
    cr["forced_exit_deferred"] = bool(forced_deferred)
    return _pack_hold_prev("hard_infeasible_hold_prev", True, cr, code)
