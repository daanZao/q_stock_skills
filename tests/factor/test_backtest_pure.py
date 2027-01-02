"""T9 #471：17 情景派生、绩效/换手/容量纯函数、main_acceptance 七条件与 severe_warnings 边界测试。"""
from __future__ import annotations

import math

import numpy as np
import pytest

from qstock_factor.apply import backtest as bt
from qstock_factor.domain import contracts


def test_default17_scenarios_exact_ids_hashes_labels_and_params() -> None:
    scen = bt.derive_default17_scenarios()
    assert len(scen) == 17
    ids = [s["scenario_id"] for s in scen]
    assert len(set(ids)) == 17
    expected_first9 = [
        "tradable_main",
        "tradable_lambda_0p002",
        "tradable_lambda_0p005",
        "tradable_slippage_0",
        "tradable_slippage_0p0005",
        "tradable_slippage_0p002",
        "tradable_strict_comparison",
        "tradable_ladder_A",
        "tradable_hold_prev_C",
    ]
    assert ids[:9] == expected_first9
    assert ids[9:] == [f"report_sim_tc_{v}" for v in ("0p003", "0p004", "0p005", "0p006", "0p007", "0p008", "0p009", "0p010")]
    hashes = [s["strategy_params_hash"] for s in scen]
    assert len(set(hashes)) == 17 and all(h.startswith("sha256:") for h in hashes)
    assert scen[0]["comparison_arm"] is False and scen[0]["comparison_arm_kind"] is None
    for s in scen[1:]:
        assert s["comparison_arm"] is True and s["comparison_arm_kind"]
    assert scen[1]["params"]["lambda_opt"] == pytest.approx(0.002)
    assert scen[1]["params"]["lambda_leg_split"]["lambda_b"] == pytest.approx(0.001)
    assert scen[3]["params"]["slippage_buy"] == 0.0 and scen[3]["params"]["slippage_sell"] == 0.0
    assert scen[4]["params"]["slippage_buy"] == pytest.approx(0.0005)
    assert scen[5]["params"]["slippage_buy"] == pytest.approx(0.002)
    assert scen[6]["params"]["delta_ind"] == 0.0 and scen[6]["params"]["delta_style"] == 0.0
    assert scen[7]["params"]["fallback_policy"]["mode"] == "fixed_ladder_relax"
    assert scen[7]["params"]["fallback_policy"]["ladder_delta_style"] == pytest.approx(0.5)
    assert scen[8]["params"]["fallback_policy"]["mode"] == "hold_prev"
    for idx, s in enumerate(scen[9:]):
        tc = 0.003 + 0.001 * idx
        assert s["simulation_mode"] == "report_sim"
        p = s["params"]
        assert p["cost_binding_mode"] == "bound_tc" and p["simulation_mode_primary"] == "report_sim"
        assert p["lambda_opt"] == pytest.approx(tc)
        assert p["slippage_buy"] == 0.0 and p["slippage_sell"] == 0.0
        assert contracts.validate_strategy_params(p) == []
    for s in scen[:9]:
        assert contracts.validate_strategy_params(s["params"]) == []


def test_performance_hand_computed_drawdown_geometric_and_ir_identity() -> None:
    # base NAV=1 at d0, then 3 days with known r_p and r_b
    rows = [
        {"trade_date": "2021-01-04", "nav_portfolio": 1.0, "nav_benchmark": 1.0, "position_count": 10, "turnover_oneway": 0.0},
        {"trade_date": "2021-01-05", "nav_portfolio": 1.1, "nav_benchmark": 1.0, "position_count": 12, "turnover_oneway": 0.2},
        {"trade_date": "2021-01-06", "nav_portfolio": 0.88, "nav_benchmark": 0.8, "position_count": 11, "turnover_oneway": 0.1},
        {"trade_date": "2021-01-07", "nav_portfolio": 0.99, "nav_benchmark": 0.88, "position_count": 14, "turnover_oneway": 0.05},
    ]
    perf = bt.compute_performance(rows)
    rp = np.array([1.1 / 1.0 - 1.0, 0.88 / 1.1 - 1.0, 0.99 / 0.88 - 1.0])
    rb = np.array([0.0, 0.8 - 1.0, 0.88 / 0.8 - 1.0])
    a = rp - rb
    mean_a = float(np.mean(a))
    std_a = float(np.std(a, ddof=1))
    assert perf["annual_excess_arithmetic"] == pytest.approx(mean_a * 252.0, abs=1e-12)
    assert perf["tracking_error_ann"] == pytest.approx(std_a * math.sqrt(252.0), abs=1e-12)
    assert perf["ir"] == pytest.approx(mean_a / std_a * math.sqrt(252.0), rel=1e-12)
    assert abs(perf["ir"] - perf["annual_excess_arithmetic"] / perf["tracking_error_ann"]) < 1e-12
    # R_t = (nav_p/1)/(nav_b/1): [1.0, 1.1, 1.1, 1.125]; never below running peak after start except none -> test dip
    r_end = (0.99 / 1.0) / (0.88 / 1.0)
    assert perf["annual_excess_geometric"] == pytest.approx(r_end ** (252.0 / 3) - 1.0, abs=1e-12)
    assert perf["max_drawdown_excess"] >= 0.0
    assert perf["n_return_days"] == 3

    # Construct explicit relative NAV drawdown: R = [1.0, 1.2, 0.9, 0.96] -> dd = 1 - 0.9/1.2 = 0.25, unrecovered
    rel_rows = [
        {"trade_date": "2021-01-04", "nav_portfolio": 1.0, "nav_benchmark": 1.0},
        {"trade_date": "2021-01-05", "nav_portfolio": 1.2, "nav_benchmark": 1.0},
        {"trade_date": "2021-01-06", "nav_portfolio": 0.9, "nav_benchmark": 1.0},
        {"trade_date": "2021-01-07", "nav_portfolio": 0.96, "nav_benchmark": 1.0},
    ]
    p2 = bt.compute_performance(rel_rows)
    assert p2["max_drawdown_excess"] == pytest.approx(0.25, abs=1e-12)
    assert p2["excess_dd_peak_date"] == "2021-01-05"
    assert p2["excess_dd_trough_date"] == "2021-01-06"
    assert p2["excess_dd_recovery_date"] is None

    # Recovered case: add day reaching R >= 1.2
    rel_rows2 = rel_rows + [{"trade_date": "2021-01-08", "nav_portfolio": 1.3, "nav_benchmark": 1.0}]
    p3 = bt.compute_performance(rel_rows2)
    assert p3["excess_dd_recovery_date"] == "2021-01-08"


def test_turnover_and_forced_hold_exact_denominators() -> None:
    recs = [
        {"solver_status": "optimal", "skip_reason": None, "turnover_oneway": 0.10},
        {"solver_status": "hard_infeasible_hold_prev", "skip_reason": "lp_hard_infeasible", "turnover_oneway": 0.0},
        {"solver_status": "optimal_relaxed", "skip_reason": None, "turnover_oneway": 0.30},
        {"solver_status": "signal_unavailable_hold_prev", "skip_reason": "signal_unavailable", "turnover_oneway": 0.0},
    ]
    t = bt.compute_turnover_and_forced_hold(recs, n_evaluation_days=10)
    assert t["n_rebalance_days_total"] == 4
    assert t["turnover_oneway_mean_over_rebalance_days"] == pytest.approx(0.10, abs=1e-12)
    assert t["turnover_oneway_ann"] == pytest.approx(12.6, abs=1e-12)
    assert t["turnover_oneway_ann_over_all_days"] == pytest.approx(0.4 / 10 * 252, abs=1e-12)
    assert t["active_turnover_oneway_mean"] == pytest.approx(0.2, abs=1e-12)
    assert t["turnover_twoleg_sum_ann"] == pytest.approx(2 * 12.6, abs=1e-12)
    assert t["forced_hold_days_total"] == 2 and t["forced_hold_ratio"] == pytest.approx(0.5)
    assert t["forced_hold_by_skip_reason"] == {"lp_hard_infeasible": 1, "signal_unavailable": 1}


def test_capacity_ignores_zero_weight_holdings_and_linear_quantile() -> None:
    # Stock B has weight 0 and tiny amount 1 wan -> must NOT enter capacity min/quantiles!
    day = bt.compute_daily_capacity({"A": 1000.0, "B": 1.0, "C": 2000.0}, {"A": 0.5, "B": 0.0, "C": 0.25})
    # cap_A = 0.10 * 1000 * 1e4 / 0.5 = 2_000_000; cap_C = 0.10 * 2000 * 1e4 / 0.25 = 8_000_000
    assert day["capacity_values_yuan"] == pytest.approx([2_000_000.0, 8_000_000.0])
    assert day["min"] == pytest.approx(2_000_000.0) and day["n_holdings"] == 2
    s = bt.summarize_capacity([day])
    assert s["capacity_min_yuan"] == pytest.approx(2_000_000.0)
    assert s["n_days"] == 1


def _ok_accept_kwargs() -> dict:
    return {
        "recompute_check_passed": True,
        "simulation_mode": "tradable_sim",
        "universe_includes_delisted": True,
        "delisted_inputs_ok": True,
        "limit_detection_mode": "exact_raw_limit_price",
        "preclose_missing_count": 0,
        "benchmark_modes_ok": True,
        "benchmark_unavailable_count": 0,
        "approval_status": "approved_default",
        "external_input_status": "ready",
        "factor_set_id": "report191",
        "n_factor_ids": 191,
        "non_default_strategy_params": False,
        "comparison_arm": False,
        "touches_holdout": False,
        "unseal_valid": False,
        "holdout_state": "sealed",
    }


@pytest.mark.parametrize(
    ("mut", "expected_reason_substr"),
    [
        ({"recompute_check_passed": False}, "recompute_check_failed"),
        ({"simulation_mode": "report_sim"}, "simulation_mode_not_tradable_sim"),
        ({"universe_includes_delisted": False}, "universe_missing_delisted_inputs"),
        ({"delisted_inputs_ok": False}, "universe_missing_delisted_inputs"),
        ({"limit_detection_mode": "ratio_approx_degraded"}, "limit_detection_degraded"),
        ({"preclose_missing_count": 3}, "universe_missing_delisted_inputs"),
        ({"benchmark_modes_ok": False}, "benchmark"),
        ({"benchmark_unavailable_count": 1}, "benchmark"),
        ({"approval_status": "draft"}, "factor_set_not_approved_default"),
        ({"external_input_status": "degraded"}, "external_input_not_ready"),
        ({"factor_set_id": "other_set"}, "factor_set_not_approved_default"),
        ({"non_default_strategy_params": True}, "non_default_strategy_params"),
        ({"comparison_arm": True}, "comparison_arm"),
        ({"touches_holdout": True, "unseal_valid": False}, "holdout"),
        ({"holdout_state": "broken"}, "holdout"),
    ],
)
def test_main_acceptance_each_of_seven_conditions_breaks_independently(mut: dict, expected_reason_substr: str) -> None:
    ok = bt.evaluate_main_acceptance(**_ok_accept_kwargs())
    assert ok["main_acceptance_passed"] is True and ok["acceptance_block_reasons"] == []

    kw = _ok_accept_kwargs()
    kw.update(mut)
    res = bt.evaluate_main_acceptance(**kw)
    assert res["main_acceptance_passed"] is False
    assert len(res["acceptance_block_reasons"]) >= 1
    assert any(expected_reason_substr in r for r in res["acceptance_block_reasons"]), res["acceptance_block_reasons"]

    # Holdout valid unseal passes condition 7
    kw2 = _ok_accept_kwargs()
    kw2.update({"touches_holdout": True, "unseal_valid": True, "holdout_state": "unsealed_once"})
    assert bt.evaluate_main_acceptance(**kw2)["main_acceptance_passed"] is True


@pytest.mark.parametrize(
    ("field", "lo_val", "hi_val", "code"),
    [
        ("signal_available_ratio", 0.95, 0.9499, "signal_available_ratio_low"),
        ("signal_unavailable_streak_max", 20, 21, "signal_unavailable_streak_gt_20"),
        ("optimal_relaxed_ratio", 0.10, 0.1001, "optimal_relaxed_ratio_gt_0_10"),
        ("max_ind_band_excess", 0.10, 0.1001, "industry_band_excess_gt_0_10"),
        ("max_style_band_excess", 0.20, 0.2001, "style_band_excess_gt_0_20"),
    ],
)
def test_severe_warnings_strict_threshold_boundaries(field: str, lo_val: float, hi_val: float, code: str) -> None:
    base = {
        "signal_available_ratio": 1.0,
        "signal_unavailable_streak_max": 0,
        "optimal_relaxed_ratio": 0.0,
        "max_ind_band_excess": 0.0,
        "max_style_band_excess": 0.0,
    }
    b_lo = dict(base, **{field: lo_val})
    assert code not in bt.compute_severe_warnings(**b_lo)
    b_hi = dict(base, **{field: hi_val})
    assert code in bt.compute_severe_warnings(**b_hi)
