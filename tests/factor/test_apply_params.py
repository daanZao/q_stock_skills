"""#470 T8 strategy_params_v1 合并优先级、λ 腿同步、非有限拒绝、--tc 与清单 5 键一致性。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from qstock_factor.apply.params import (
    compute_override_diff,
    non_default_strategy_params,
    resolve_strategy_params,
    stamp_tax_rate,
    strategy_params_hash,
)
from qstock_factor.domain.contracts import (
    default_strategy_params,
    validate_strategy_params,
)
from qstock_factor.errors import FactorCliError


def test_default_resolves_and_matches_builtin_hash() -> None:
    p = resolve_strategy_params()
    assert p == default_strategy_params()
    assert strategy_params_hash(p) == strategy_params_hash(default_strategy_params())
    assert non_default_strategy_params(p) is False
    assert compute_override_diff(p) == {}


def test_priority_file_then_cli_and_lambda_auto_sync(tmp_path: Path) -> None:
    f = tmp_path / "sp.json"
    f.write_text(json.dumps({"delta_ind": 0.2, "lambda_opt": 0.006}), encoding="utf-8")
    p = resolve_strategy_params(
        params_file=f,
        cli_overrides={"delta_ind": 0.3},
    )
    assert p["delta_ind"] == 0.3
    assert p["lambda_opt"] == 0.006
    assert p["lambda_leg_split"] == {"lambda_b": 0.003, "lambda_s": 0.003}
    assert non_default_strategy_params(p) is True
    diff = compute_override_diff(p)
    assert diff["delta_ind"] == {"default": 0.05, "resolved": 0.3}
    assert "solver_options" not in diff or isinstance(diff, dict)


def test_explicit_incompatible_lambda_split_rejected_exit2(tmp_path: Path) -> None:
    f = tmp_path / "sp.json"
    f.write_text(json.dumps({
        "lambda_opt": 0.004,
        "lambda_leg_split": {"lambda_b": 0.003, "lambda_s": 0.001},
    }), encoding="utf-8")
    with pytest.raises(FactorCliError) as ei:
        resolve_strategy_params(params_file=f)
    assert ei.value.error_kind == "strategy_params_invalid"
    assert ei.value.exit_code == 2


@pytest.mark.parametrize("bad_val", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_rejected_never_silently_dropped(bad_val: float, tmp_path: Path) -> None:
    f = tmp_path / "sp.json"
    f.write_text('{"delta_ind": 0.2, "lambda_opt": NaN}', encoding="utf-8")
    with pytest.raises(FactorCliError) as ei:
        resolve_strategy_params(params_file=f)
    assert ei.value.error_kind == "strategy_params_invalid" and ei.value.exit_code == 2
    with pytest.raises(FactorCliError) as ei2:
        resolve_strategy_params(cli_overrides={"lambda_opt": bad_val})
    assert ei2.value.error_kind == "strategy_params_invalid"


def test_unknown_top_level_key_and_generic_param_whitelist(tmp_path: Path) -> None:
    f = tmp_path / "sp.json"
    f.write_text(json.dumps({"not_a_param": 1}), encoding="utf-8")
    with pytest.raises(FactorCliError) as ei:
        resolve_strategy_params(params_file=f)
    assert ei.value.error_kind == "strategy_params_invalid" and ei.value.exit_code == 2

    p = resolve_strategy_params(param_overrides=["delta_style=0.25", 'solver_options={"primal_feasibility_tolerance": 1e-9, "dual_feasibility_tolerance": 1e-9}'])
    assert p["delta_style"] == 0.25
    with pytest.raises(FactorCliError) as ei2:
        resolve_strategy_params(param_overrides=["unknown_key=5"])
    assert ei2.value.exit_code == 2


def test_tc_only_for_report_sim_bound_tc() -> None:
    with pytest.raises(FactorCliError) as ei:
        resolve_strategy_params(cli_overrides={"simulation_mode_primary": "tradable_sim"}, tc=0.003)
    assert ei.value.error_kind == "invalid_arguments" and ei.value.exit_code == 2
    with pytest.raises(FactorCliError) as ei0:
        resolve_strategy_params(tc=0.005)
    assert ei0.value.error_kind == "invalid_arguments" and ei0.value.exit_code == 2

    p = resolve_strategy_params(simulation_mode="report_sim", tc=0.005)
    assert p["simulation_mode_primary"] == "report_sim"
    assert p["cost_binding_mode"] == "bound_tc"
    assert p["lambda_opt"] == pytest.approx(0.005)
    assert p["slippage_buy"] == 0.0 and p["slippage_sell"] == 0.0
    assert validate_strategy_params(p) == []

    p2 = resolve_strategy_params(simulation_mode="report_sim")
    assert p2["cost_binding_mode"] == "bound_tc"
    assert validate_strategy_params(p2) == []


def test_tradable_sim_explicit_bound_tc_conflict_rejected() -> None:
    with pytest.raises(FactorCliError) as ei:
        resolve_strategy_params(cli_overrides={"cost_binding_mode": "bound_tc"})
    assert ei.value.error_kind == "strategy_params_invalid"


def test_manifest_research_five_keys_mismatch_raises_research_config_mismatch() -> None:
    manifest = {k: default_strategy_params()[k] for k in (
        "factor_return_lookback_T", "warmup_max_missing_slots", "min_cross_section_n",
        "min_joint_residual_df", "rebalance_phase_anchor_date",
    )}
    # 相同放行
    p = resolve_strategy_params(manifest=manifest)
    assert p["factor_return_lookback_T"] == manifest["factor_return_lookback_T"]
    # 覆盖 T 与 manifest 不同 -> research_config_mismatch exit 2
    with pytest.raises(FactorCliError) as ei:
        resolve_strategy_params(cli_overrides={"factor_return_lookback_T": 120}, manifest=manifest)
    assert ei.value.error_kind == "research_config_mismatch" and ei.value.exit_code == 2
    # 即使不覆盖、文件里不同也报错
    with pytest.raises(FactorCliError) as ei2:
        resolve_strategy_params(overrides={"min_cross_section_n": 99}, manifest=manifest)
    assert ei2.value.error_kind == "research_config_mismatch"


def test_stamp_tax_schedule_cutover_only_sell_2023_08_28() -> None:
    p = default_strategy_params()
    assert stamp_tax_rate(p, "2023-08-27") == pytest.approx(0.001)
    assert stamp_tax_rate(p, "2023-08-28") == pytest.approx(0.0005)
    assert stamp_tax_rate(p, "2012-01-04") == pytest.approx(0.001)
    assert not math.isnan(stamp_tax_rate(p, "2023-08-28"))
