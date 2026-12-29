"""#470 T8 LP 组合构造手算金标（§8.4 ①–⑤）与六对四状态机映射。"""

from __future__ import annotations

from fractions import Fraction

import numpy as np
import pytest

from qstock_factor.apply.lp import SKIP_REASON_BY_STATUS, SOLVER_STATUSES, solve_lp_step
from qstock_factor.constants import INDUSTRY_39, STYLE_9
from qstock_factor.domain.contracts import default_strategy_params
from qstock_factor.errors import FactorCliError


def _ind_2ind(n: int, codes_to_ind: list[int]) -> np.ndarray:
    Z = np.zeros((n, 39), dtype=np.float64)
    for i, g in enumerate(codes_to_ind):
        Z[i, g] = 1.0
    return Z


def _x_style(n: int, rng: np.random.Generator | None = None) -> np.ndarray:
    r = rng or np.random.default_rng(7)
    return r.normal(size=(n, 9))


def _solve(**kw):
    params = kw.pop("params", default_strategy_params())
    n = len(kw["alpha"])
    kw.setdefault("x_industry", np.zeros((n, 39)))
    kw.setdefault("x_style", np.zeros((n, 9)))
    kw.setdefault("b_benchmark", np.full(n, 1.0 / n))
    kw.setdefault("w_prev_drift", np.zeros(n))
    kw.setdefault("u_buy_mask", np.ones(n, dtype=bool))
    return solve_lp_step(params=params, **kw)


def test_golden_1_leg_penalty_equals_half_lambda_opt_turnover() -> None:
    # 两只股票同一行业（行业带不约束），w_prev=(0,0) 初始现金，b=(0.6,0.4) 固定现金预算使两股都买
    p = default_strategy_params()
    lam = Fraction("0.003")
    res = _solve(
        alpha=[0.05, 0.02],
        x_industry=_ind_2ind(2, [0, 0]),
        b_benchmark=np.array([0.6, 0.4]),
        w_prev_drift=np.zeros(2),
        x_style=np.zeros((2, 9)),
        params=p,
    )
    assert res["solver_status"] == "optimal"
    assert res["skip_reason"] is None
    # 每个头寸变动 Δw_i 用精确 Fraction 表达（价格无关：这里 b_leg/s_leg 权重即数量尺度）
    b_f = [Fraction(str(round(float(x), 12))).limit_denominator(10**9) for x in res["b_leg_weight"]]
    s_f = [Fraction(str(round(float(x), 12))).limit_denominator(10**9) for x in res["s_leg_weight"]]
    w_f = [Fraction(str(round(float(x), 12))).limit_denominator(10**9) for x in res["w_target_full"]]
    wp_f = [Fraction(0), Fraction(0)]
    lhs = res["objective_leg_cost"]  # float λ_b Σ b + λ_s Σ s
    lhs_exact = Fraction("0.0015") * sum(b_f) + Fraction("0.0015") * sum(s_f)
    rhs_exact = lam * Fraction(1, 2) * sum(abs(w - wp) for w, wp in zip(w_f, wp_f))
    assert abs(float(lhs_exact - rhs_exact)) < 1e-11
    assert abs(lhs - float(lhs_exact)) < 1e-12
    assert res["constraint_relaxations"] is None


def test_golden_2_four_open_locks_and_noncandidate_old_holding_sellable() -> None:
    # 5 股全部在同一行业 0（b=(0.2,..,0.2) 满仓带自动满足）：0 停牌持仓0.25；1 涨停持仓0.5；2 跌停持仓0.05；
    # 3 非候选持仓0.2；4 非候选未持仓0。初始权重合计恰为 1.0 且 alpha 全 0 时持仓不动（涨停持仓不被强平 w=0）；
    # 当 alpha 变为只利好 2 时，1（涨停可卖）与 3（非候选旧仓可卖）均卖出，2（跌停可买）买入。
    p = default_strategy_params()
    n = 5
    Z = _ind_2ind(n, [0, 0, 0, 0, 0])
    xs = np.zeros((n, 9))
    common = {
        "x_industry": Z, "x_style": xs, "b_benchmark": np.full(n, 0.2),
        "w_prev_drift": np.array([0.25, 0.5, 0.05, 0.2, 0.0]),
        "u_buy_mask": np.array([True, True, True, False, False]),
        "suspended_mask": np.array([True, False, False, False, False]),
        "limit_up_open_mask": np.array([False, True, False, False, False]),
        "limit_down_open_mask": np.array([False, False, True, False, False]),
        "params": p,
    }
    r_hold = _solve(alpha=np.zeros(n), **common)
    assert r_hold["solver_status"] == "optimal"
    np.testing.assert_allclose(r_hold["w_target_full"], common["w_prev_drift"], atol=1e-12)

    r_sell = _solve(alpha=np.array([0.0, -1.0, 1.0, -0.8, 1.0]), **common)
    assert r_sell["solver_status"] == "optimal"
    w = r_sell["w_target_full"]
    assert w[0] == pytest.approx(0.25, abs=1e-12)
    assert 0.0 <= w[1] < 0.5 - 1e-6
    assert r_sell["b_leg_weight"][1] == pytest.approx(0.0, abs=1e-12)
    assert w[2] > 0.05 + 1e-3
    assert r_sell["s_leg_weight"][2] == pytest.approx(0.0, abs=1e-12)
    assert w[3] < 0.2 - 1e-6
    assert r_sell["b_leg_weight"][3] == pytest.approx(0.0, abs=1e-12)
    assert w[4] == pytest.approx(0.0, abs=1e-12)
    assert w.sum() == pytest.approx(1.0, abs=1e-9)


def test_golden_3_w_fixed_deduction_unknown_industry_and_overflow_no_clip() -> None:
    # 4 股：3 在池内（行业 0 / 行业 1 / 行业 0），第 4 股持仓 0.2 缺 X_style 行进池外 w_fixed 且属于 UNKNOWN 行业（col 38）
    p = default_strategy_params()
    p["delta_ind"] = 0.5
    n = 4
    Z = _ind_2ind(n, [0, 1, 0, 38])
    b = np.array([0.5, 0.5, 0.0, 0.0])  # 基准 0 UNKNOWN -> UNKNOWN 完全不在 38 带内
    xs = np.ones((n, 9)) * 0.1
    res = _solve(
        alpha=np.array([0.04, 0.01, 0.02, np.nan]),
        x_industry=Z,
        x_style=xs,
        b_benchmark=b,
        w_prev_drift=np.array([0.3, 0.3, 0.2, 0.2]),
        u_buy_mask=np.array([True, True, True, False]),
        x_style_missing_mask=np.array([False, False, False, True]),
        params=p,
    )
    assert res["solver_status"] == "optimal"
    assert res["w_fixed_sum"] == pytest.approx(0.2, abs=1e-12)
    assert res["budget_rhs"] == pytest.approx(0.8, abs=1e-12)
    assert res["w_target_full"][3] == pytest.approx(0.2, abs=1e-12)
    assert res["w_lp_var"][3] == pytest.approx(0.0, abs=1e-12)
    assert res["w_target_full"].sum() == pytest.approx(1.0, abs=1e-9)
    assert res["portfolio_unknown_weight"] == pytest.approx(0.2, abs=1e-12)
    assert res["benchmark_unknown_weight"] == pytest.approx(0.0, abs=1e-12)
    # 全组合 38 行业暴露仍在带内（即使池外固定持仓贡献行业权重）:
    # 若池外固定股贡献的是行业 0（改测）——用行业1固定持仓验证 RHS 扣减：
    Z2 = _ind_2ind(n, [0, 1, 0, 1])
    res2 = _solve(
        alpha=np.array([0.04, 0.01, 0.02, np.nan]),
        x_industry=Z2,
        x_style=xs,
        b_benchmark=b,
        w_prev_drift=np.array([0.3, 0.3, 0.2, 0.2]),
        u_buy_mask=np.array([True, True, True, False]),
        x_style_missing_mask=np.array([False, False, False, True]),
        params=p,
    )
    assert res2["solver_status"] == "optimal"
    ind_full = Z2.T @ res2["w_target_full"]
    assert ind_full[1] >= (1 - 0.5) * 0.5 - 1e-9 and ind_full[1] <= (1 + 0.5) * 0.5 + 1e-9

    # w_fixed_sum > 1 抛错不 clip
    with pytest.raises(ValueError):
        _solve(
            alpha=np.array([0.01, 0.02]),
            w_prev_drift=np.array([0.0, 1.5]),
            x_style_missing_mask=np.array([False, True]),
        )


def _forced_conflict_case() -> dict:
    # 池外固定持仓 X_style 缺失 0.5 -> budget_rhs=0.5；池内唯一变量股 D 处于退市整理期且持仓 0.5：
    # w_D<=0 强平与 sum(w_pool)=0.5 冲突 -> 首轮 B_lex 无解 -> forced_exit_deferred 成功且 b_D=0
    Z = _ind_2ind(2, [0, 0])
    return {
        "alpha": np.array([0.01, -0.05]),
        "x_industry": Z,
        "x_style": np.zeros((2, 9)),
        "b_benchmark": np.array([0.5, 0.5]),
        "w_prev_drift": np.array([0.5, 0.5]),
        "u_buy_mask": np.array([True, False]),
        "x_style_missing_mask": np.array([True, False]),
        "in_delist_period_mask": np.array([False, True]),
    }


def test_golden_4_b_lex_stage1_stage2_conflict_and_forced_exit_two_branches() -> None:
    # 4a 行业带与停牌锁冲突：行业 A 两只股票合计 b_ind=0.5（带 [0.475,0.525]），但 A 股票停牌持仓共 0.8 不可卖
    p = default_strategy_params()
    Z = _ind_2ind(3, [0, 0, 1])
    b = np.array([0.25, 0.25, 0.5])
    w_prev = np.array([0.5, 0.3, 0.2])  # 行业0合计 0.8 全部停牌不可卖
    res = _solve(
        alpha=np.array([0.01, 0.02, 0.05]),
        x_industry=Z,
        x_style=np.zeros((3, 9)),
        b_benchmark=b,
        w_prev_drift=w_prev,
        u_buy_mask=np.array([True, True, True]),
        suspended_mask=np.array([True, True, False]),
        params=p,
    )
    assert res["solver_status"] == "optimal_relaxed"
    assert res["skip_reason"] is None
    assert res["base_infeasible_flag"] is True and res["base_infeasible_count"] == 1
    cr = res["constraint_relaxations"]
    assert cr["base_infeasible_flag"] is True
    # 行业0 实际权重 0.8，偏差 0.3，带宽 0.05*0.5=0.025 -> 超限 0.275
    assert cr["active_ind_band_excess_max"] == pytest.approx(0.275, abs=1e-6)
    # 预算迫使行业1只能拿 0.2（下带 0.475 也超限 0.275） -> 两向超限总松弛 (0.275+0.275)/0.01 = 55
    assert cr["sum_norm_slack"] == pytest.approx(55.0, rel=1e-3)
    assert INDUSTRY_39[0] in cr["relaxed_industries"]
    assert cr["forced_exit_deferred"] is False
    assert res["w_target_full"][0] == pytest.approx(0.5, abs=1e-12)
    assert res["w_target_full"][1] == pytest.approx(0.3, abs=1e-12)
    assert res["w_target_full"].sum() == pytest.approx(1.0, abs=1e-9)

    # 4b 强平冲突首轮无解 -> 退仅禁买 forced_exit_deferred=True 成功
    out_b = _solve(**_forced_conflict_case())
    assert out_b["solver_status"] == "optimal_relaxed"
    assert out_b["constraint_relaxations"]["forced_exit_deferred"] is True
    assert out_b["b_leg_weight"][1] == pytest.approx(0.0, abs=1e-12)
    assert out_b["w_target_full"][1] == pytest.approx(0.5, abs=1e-9)

    # 4c 即使退强平仍无解（池内股停牌锁定权重 != 预算）-> hard_infeasible_hold_prev + lp_hard_infeasible
    kw_c = _forced_conflict_case()
    kw_c["suspended_mask"] = np.array([True, True])
    kw_c["w_prev_drift"] = np.array([0.5, 0.5])  # D 停牌锁定 0.5，池外固定也是 D? 让池外 0.5 固定是股0，D 固定 0.5 但预算 0.5 两者都是0.5则可行 -> 改池外固定 X_style 缺失不同权重
    kw_c["w_prev_drift"] = np.array([0.5, 0.6])  # 股0池外固定0.5 => 预算0.5；股1停牌锁定 w=0.6 != 0.5 -> 不可行
    out_c = _solve(**kw_c)
    assert out_c["solver_status"] == "hard_infeasible_hold_prev"
    assert out_c["skip_reason"] == "lp_hard_infeasible"
    np.testing.assert_allclose(out_c["w_target_full"], kw_c["w_prev_drift"], atol=1e-12)


def test_golden_5_ladder_hold_prev_and_six_by_four_mapping() -> None:
    Z = _ind_2ind(2, [0, 1])
    # 股0 停牌持仓 1.0 全压行业0（带 [0.475,0.525]，A 阶梯 0.15 -> [0.425,0.575] 仍不够，故都失败）；
    # 构造 ladder_delta_ind=0.6 参数使第二阶梯可行测两档:
    p = default_strategy_params()
    p["fallback_policy"] = {"mode": "fixed_ladder_relax", "ladder_delta_style": 0.5, "ladder_delta_ind": 0.6}
    r1 = _solve(
        alpha=np.array([0.01, 0.02]),
        x_industry=Z,
        x_style=np.zeros((2, 9)),
        b_benchmark=np.array([0.5, 0.5]),
        w_prev_drift=np.array([0.6, 0.4]),  # 行业0=0.6: δ=0.05 -> 上界0.525 不可行; δ=0.6 -> 上界0.8 可行
        u_buy_mask=np.array([True, True]),
        suspended_mask=np.array([True, False]),
        params=p,
    )
    assert r1["solver_status"] == "optimal_relaxed"
    assert r1["constraint_relaxations"]["ladder_stage_used"] == 2

    p2 = default_strategy_params()
    p2["fallback_policy"] = {"mode": "hold_prev", "ladder_delta_style": 0.5, "ladder_delta_ind": 0.15}
    r2 = _solve(
        alpha=np.array([0.01, 0.02]),
        x_industry=Z,
        x_style=np.zeros((2, 9)),
        b_benchmark=np.array([0.5, 0.5]),
        w_prev_drift=np.array([0.6, 0.4]),
        suspended_mask=np.array([True, False]),
        params=p2,
    )
    assert r2["solver_status"] == "hard_infeasible_hold_prev" and r2["skip_reason"] == "lp_hard_infeasible"
    assert r2["base_infeasible_flag"] is True

    # 六对四全映射逐一枚举相等
    assert len(SOLVER_STATUSES) == 6 and set(SOLVER_STATUSES) == set(SKIP_REASON_BY_STATUS)
    for st, expected in [
        ("optimal", None), ("optimal_relaxed", None),
        ("signal_unavailable_hold_prev", "signal_unavailable"),
        ("benchmark_unavailable_hold_prev", "benchmark_unavailable"),
        ("hard_infeasible_hold_prev", "lp_hard_infeasible"),
        ("solver_error_hold_prev", "solver_error"),
    ]:
        assert SKIP_REASON_BY_STATUS[st] == expected


def test_signal_vs_benchmark_unavailable_and_style_snapshot_keys() -> None:
    # 信号不可用优先于基准不可用
    r = _solve(alpha=[0.1, 0.2], w_prev_drift=np.array([0.5, 0.5]), signal_available=False, benchmark_available=False)
    assert r["solver_status"] == "signal_unavailable_hold_prev" and r["skip_reason"] == "signal_unavailable"
    assert r["base_infeasible_flag"] is False
    # signal 模式 L4 基准不可用直接 fail closed
    with pytest.raises(FactorCliError) as ei:
        _solve(alpha=[0.1, 0.2], benchmark_available=False, command_mode="signal")
    assert ei.value.error_kind == "benchmark_constraints_unavailable" and ei.value.exit_code == 1
    # backtest 模式记 benchmark_unavailable_hold_prev
    rb = _solve(alpha=[0.1, 0.2], w_prev_drift=np.array([0.4, 0.6]), benchmark_available=False, command_mode="backtest")
    assert rb["solver_status"] == "benchmark_unavailable_hold_prev" and rb["skip_reason"] == "benchmark_unavailable"


@pytest.mark.parametrize("policy,expected_w_min_eq,expected_imputed", [
    ("zero_neutral_alpha", None, 1),
    ("lock_sell", 0.3, 1),
    ("force_sell", 0.0, 1),
])
def test_held_missing_alpha_policies(policy: str, expected_w_min_eq: float | None, expected_imputed: int) -> None:
    p = default_strategy_params()
    p["held_missing_alpha_policy"] = policy
    res = _solve(
        alpha=np.array([np.nan, 0.2, 0.1]),
        x_industry=_ind_2ind(3, [0, 0, 0]),
        x_style=np.zeros((3, 9)),
        b_benchmark=np.array([1 / 3, 1 / 3, 1 / 3]),
        w_prev_drift=np.array([0.3, 0.4, 0.3]),
        u_buy_mask=np.array([False, True, True]),
        params=p,
    )
    assert res["n_held_zero_alpha_imputed"] == expected_imputed
    if policy == "zero_neutral_alpha":
        assert res["solver_status"] == "optimal"
    elif policy == "lock_sell":
        assert res["w_target_full"][0] >= 0.3 - 1e-12
        assert res["s_leg_weight"][0] == pytest.approx(0.0, abs=1e-12)
    else:
        assert res["w_target_full"][0] == pytest.approx(0.0, abs=1e-9)
        assert res["b_leg_weight"][0] == pytest.approx(0.0, abs=1e-12)


def test_solver_error_hold_prev_and_style_excess_diagnostic() -> None:
    # 用一个失效 linprog 方法或 monkeypatch 模拟 status==3/4 非 0 非 2 -> solver_error_hold_prev
    import scipy.optimize as opt
    orig = opt.linprog

    def fake_linprog(*args, **kwargs):
        class R:
            status = 4
            x = None
            message = "synthetic numerical failure"
        return R()

    import qstock_factor.apply.lp as lp_mod
    lp_mod.linprog = fake_linprog
    try:
        r = _solve(alpha=[0.1, 0.2], x_industry=_ind_2ind(2, [0, 1]), w_prev_drift=np.array([0.3, 0.7]))
    finally:
        lp_mod.linprog = orig
    assert r["solver_status"] == "solver_error_hold_prev" and r["skip_reason"] == "solver_error"
    np.testing.assert_allclose(r["w_target_full"], [0.3, 0.7], atol=1e-12)

    # 风格带超限诊断 relaxed_styles 命中 STYLE_9 名称（持仓固定风格暴露偏离基准且 B_lex 松弛）
    xs = np.zeros((3, 9))
    xs[0, 2] = 1.0  # Size 风格暴露在股0
    r2 = _solve(
        alpha=np.array([0.01, 0.01, 0.01]),
        x_industry=_ind_2ind(3, [0, 0, 1]),
        x_style=xs,
        b_benchmark=np.array([0.0, 0.5, 0.5]),
        w_prev_drift=np.array([0.3, 0.3, 0.4]),
        u_buy_mask=np.array([True, True, True]),
        suspended_mask=np.array([True, True, False]),
        params=default_strategy_params(),
    )
    assert r2["solver_status"] == "optimal_relaxed"
    cr = r2["constraint_relaxations"]
    assert "Size" in cr["relaxed_styles"]
    assert STYLE_9[2] == "Size"
    assert cr["active_style_band_excess_max"] > 0.0
