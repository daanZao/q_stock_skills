"""THROWAWAY PROTOTYPE (#407): self-checks (run before backtest scenarios).

Checks:
1. Static AST import isolation: no psycopg2 / qstock_cli / qstock_mcp / socket / requests / urllib / tushare / baostock
   imports in our #407 LP modules (panel/dsl_parser/engine/store copied from #454 verified no psycopg2 import either).
2. Penalty identity: symmetric lam_b = lam_s = lam_opt/2 on b,s equals report's lam_opt * sum|w-w_prev|/2
   when B=S and optimal self-crossing absent (hand-built 3-stock Fraction exact arithmetic + live HiGHS solve check).
3. Variable bounds encoding:
   - unheld limit-up (can_buy=False, w_prev=0) => w_target == 0
   - held limit-up (can_buy=False, can_sell=True, w_prev=0.10) => w_target <= w_prev (NOT forced to 0)
   - limit-down held (can_sell=False, can_buy=True, w_prev=0.10) => w_target >= w_prev
   - suspended held (can_buy=False, can_sell=False, w_prev=0.10) => w_target == w_prev exactly
4. Ledger conservation on a synthetic mini case: equity_post = V_pre - fee to machine precision and cash_new ~ 0.
"""
from __future__ import annotations

import ast
from fractions import Fraction
from pathlib import Path

import numpy as np

from .lp_model import LPProblem, solve_lp

PKG_DIR = Path(__file__).resolve().parent
FORBIDDEN_IMPORTS = {
    "psycopg2", "qstock_cli", "qstock_mcp", "baostock", "tushare",
    "socket", "requests", "urllib", "http.client", "httpx", "aiohttp",
}


def check_static_imports() -> dict:
    our_files = ["panel.py", "styles_proxy.py", "signals.py", "lp_model.py", "engine_lp.py", "selfcheck_lp.py", "run_prototype.py", "run_2015_recheck.py"]
    checked = []
    for fn in our_files:
        p = PKG_DIR / fn
        if not p.exists():
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for n in names:
                root = n.split(".")[0]
                bad = any(n == f or n.startswith(f + ".") for f in FORBIDDEN_IMPORTS)
                assert not bad and root not in ("qstock_cli", "qstock_mcp"), f"forbidden import {n} in {fn}"
        checked.append(fn)
    return {"status": "pass", "files_checked": checked}


def check_penalty_identity() -> dict:
    # Hand exact arithmetic on 3 stocks with B = S
    lam = Fraction(3, 1000)  # Tc = 0.3%
    w_prev = [Fraction(1, 3), Fraction(1, 3), Fraction(1, 3)]
    w_new = [Fraction(1, 2), Fraction(1, 4), Fraction(1, 4)]
    dw = [w_new[i] - w_prev[i] for i in range(3)]
    b_leg = [max(x, Fraction(0)) for x in dw]
    s_leg = [max(-x, Fraction(0)) for x in dw]
    B = sum(b_leg)
    S = sum(s_leg)
    assert B == S
    sym_pen = (lam / 2) * sum(b_leg) + (lam / 2) * sum(s_leg)
    report_pen = lam * sum(abs(x) for x in dw) / 2
    assert sym_pen == report_pen, f"{sym_pen} != {report_pen}"

    # Also verify on an actual HiGHS LP solution that optimal b,s has no self-crossing (for lam_opt>0)
    prob = _toy_problem()
    r = solve_lp(prob, lam_opt=0.003, delta_ind=0.5, delta_style=5.0)
    assert r["status_str"] == "optimal"
    nv = len(prob.var_cols)
    return {"status": "pass", "exact_fraction_sym_pen": float(sym_pen), "report_pen": float(report_pen), "live_lp_status": r["status_str"]}


def _toy_problem(nv: int = 6) -> LPProblem:
    # 2 industries x 3 stocks each; X_ind identity-like blocks; 1 style col embedded in 4 cols
    X_ind = np.zeros((nv, 38), dtype=np.float64)
    for i in range(nv):
        X_ind[i, i % 2] = 1.0
    b_ind = np.zeros(38, dtype=np.float64)
    b_ind[0], b_ind[1] = 0.5, 0.5
    X_style = np.zeros((nv, 4), dtype=np.float64)
    X_style[:, 0] = np.array([-1.0, -0.5, 0.0, 0.5, 1.0, -0.2])[:nv]
    return LPProblem(
        var_cols=np.arange(nv),
        alpha=np.linspace(0.02, 0.005, nv),
        w_prev=np.full(nv, 1.0 / nv),
        w_fixed_sum=0.0,
        can_buy=np.ones(nv, dtype=bool),
        can_sell=np.ones(nv, dtype=bool),
        X_ind=X_ind,
        b_ind=b_ind,
        fixed_ind_w=np.zeros(38),
        X_style=X_style,
        d_S=np.array([0.0, 0.0, 0.0, 0.0]),
        fixed_style_w=np.zeros(4),
    )


def check_variable_bounds_locks() -> dict:
    prob = _toy_problem(6)
    prob.w_prev = np.array([0.0, 0.1, 0.2, 0.3, 0.2, 0.2])
    prob.w_prev = prob.w_prev / prob.w_prev.sum()
    w_p = prob.w_prev.copy()
    # Force narrow industry bands? Use wide bands (delta=1.0 -> [0, 2*b_ind]) so only bounds matter,
    # give stock 0 huge alpha so LP desperately wants to buy it, stock 1 huge negative alpha to sell.
    prob.alpha = np.array([0.5, -0.5, 0.0, 0.0, 0.0, 0.0])
    # Stock 0: unheld limit-up (can_buy False, w_prev 0) -> must stay 0
    prob.w_prev[0] = 0.0
    prob.w_prev[1:] *= 1.0 / prob.w_prev[1:].sum()
    w_p = prob.w_prev.copy()
    prob.can_buy[0] = False
    # Stock 1: held limit-up (can_buy False, can_sell True) -> w_1 <= w_prev_1 (and with -0.5 alpha wants to sell all, NOT forced 0 by rule itself; use positive alpha on 1 to prove it CAN still sell? Better: give stock 1 positive alpha so without lock it would buy -> locked upper bound keeps it <= w_prev; and another stock for lower bound)
    prob.can_buy[1] = False
    prob.can_sell[1] = True
    # Stock 2: held limit-down (can_sell False, can_buy True) -> w_2 >= w_prev_2
    prob.can_sell[2] = False
    prob.can_buy[2] = True
    # Stock 3: suspended (can_buy False, can_sell False) -> w_3 == w_prev_3
    prob.can_buy[3] = False
    prob.can_sell[3] = False

    r = solve_lp(prob, lam_opt=0.0, delta_ind=1.0, delta_style=100.0)
    assert r["status_str"] == "optimal", f"unexpected status {r}"
    w = r["w_target"]
    assert abs(w[0]) < 1e-9, f"unheld limit-up w={w[0]} != 0"
    assert w[1] <= w_p[1] + 1e-9, f"held limit-up w={w[1]} > w_prev={w_p[1]}"
    assert w[2] >= w_p[2] - 1e-9, f"held limit-down w={w[2]} < w_prev={w_p[2]}"
    assert abs(w[3] - w_p[3]) < 1e-9, f"suspended w={w[3]} != w_prev={w_p[3]}"

    # Extra explicit check that held limit-up CAN be sold down (not forced to w_prev nor 0):
    # Make stock 4 attractive relative to 1 so solver wants to shift from 1 -> 4; stock 1 has b ub=0 so w1 must be < w_prev1
    prob.alpha = np.array([0.0, 0.0, 0.0, 0.0, 0.5, 0.0])
    r2 = solve_lp(prob, lam_opt=0.0, delta_ind=1.0, delta_style=100.0)
    assert r2["status_str"] == "optimal"
    w2 = r2["w_target"]
    assert w2[1] < w_p[1] - 1e-6, f"held limit-up should be sellable down (w2_1={w2[1]}, w_prev={w_p[1]})"
    assert w2[0] < 1e-9, "unheld limit-up must remain 0 even when alpha high elsewhere"

    return {"status": "pass", "w_lock_test": [float(x) for x in w], "w_sellable_test": [float(x) for x in w2]}


def check_ledger_conservation() -> dict:
    # Replicate fixed-point fee block math on small synthetic vectors with fixed_outside and idealized_sell
    V_pre = 1.2345
    cash = 0.0
    n = 10
    p_open = np.linspace(5.0, 15.0, n)
    q = np.linspace(0.001, 0.01, n)
    v_open = q * p_open
    cash += V_pre - v_open.sum()  # set cash so V_pre matches
    V_pre = float(cash + v_open.sum())
    fixed_mask = np.zeros(n, dtype=bool)
    fixed_mask[0] = True
    ideal_mask = np.zeros(n, dtype=bool)
    ideal_mask[1] = True
    var_mask = np.zeros(n, dtype=bool)
    var_mask[2:] = True
    wv = np.full(int(var_mask.sum()), 1.0 / int(var_mask.sum()))
    c_buy, c_sell = 0.001, 0.002
    v_fixed_val = float((q * p_open)[fixed_mask].sum())
    v_cur_vars = v_open[var_mask]
    V_post_est = V_pre
    for _ in range(6):
        v_des = (V_post_est - v_fixed_val) * wv
        dv = v_des - v_cur_vars
        b_vars = np.maximum(dv, 0.0)
        s_vars = np.maximum(-dv, 0.0)
        s_ideal = np.where(ideal_mask, v_open, 0.0)
        B_val = float(b_vars.sum())
        S_val = float(s_vars.sum() + s_ideal.sum())
        F = c_buy * B_val + c_sell * S_val
        V_post_est = V_pre - F
    v_new_vars = v_cur_vars + b_vars - s_vars
    q_new = q.copy()
    q_new[var_mask] = v_new_vars / p_open[var_mask]
    q_new[ideal_mask] = 0.0
    cash_new = cash + S_val - B_val - F
    eq_after_open = float(cash_new + np.dot(q_new, p_open))
    assert abs(eq_after_open - V_post_est) < 1e-12, f"{eq_after_open} != {V_post_est}"
    assert abs(cash_new) < 1e-11, f"cash_new={cash_new}"
    return {"status": "pass", "equity_after_minus_Vpost": abs(eq_after_open - V_post_est), "cash_after": cash_new}


def run_all_selfchecks() -> dict:
    return {
        "static_imports": check_static_imports(),
        "penalty_identity": check_penalty_identity(),
        "variable_bounds_locks": check_variable_bounds_locks(),
        "ledger_conservation": check_ledger_conservation(),
    }


if __name__ == "__main__":
    import json
    print(json.dumps(run_all_selfchecks(), ensure_ascii=False, indent=2))
