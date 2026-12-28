"""T5 #467 `domain/selection_rules.py` 手算金标与冻结规则契约测试（自包含合成数据）。"""
from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

import numpy as np
import pytest

from qstock_factor import constants
from qstock_factor.domain import contracts, selection_rules

EXPECTED_12_TOP_KEYS = {
    "schema_version",
    "rule_parameters",
    "source_identity",
    "screening_window",
    "evaluated_window",
    "excluded_holdout",
    "holdout_boundary_guard",
    "counts",
    "selected_factor_ids_by_ir_priority",
    "selected_factor_ids_canonical",
    "selection_out_of_sample_validation",
    "per_factor_detail",
}


def _series_with_mean_and_sd(mean: float, sd: float, n: int = 200) -> np.ndarray:
    t = np.arange(n, dtype=float)
    base = np.sin(t * 0.37) + 0.5 * np.cos(t * 0.91)
    base = (base - base.mean()) / base.std(ddof=1)
    return mean + sd * base


def _base_inputs(n: int = 191, t_len: int = 200) -> dict[int, np.ndarray]:
    # 所有因子默认低 |IR|（不通过 1.2 初筛），各测试按需覆盖指定列。
    rng = np.random.default_rng(20261228)
    f2 = rng.normal(0.0, 0.02, size=(t_len, n))
    # 去掉均值偏差，保证 |IR| 稳定低于 1.2
    f2 = f2 - f2.mean(axis=0, keepdims=True)
    out: dict[int, np.ndarray] = {}
    for d in range(1, 6):
        arr = f2 / math.sqrt(d)
        out[d] = arr.copy()
    return out


def _config(**extra: Any) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "source_identity": {
            "panel_full_npz_sha256": "sha256:" + "1" * 64,
            "input_data_version": "sha256:" + "2" * 64,
            "formula_version": "gtja191_v1",
            "formula_set_hash": constants.GTJA191_FORMULA_SET_HASH,
            "op_semantics_version": "ops_v1",
            "universe_rule_version": "hs_a_non_st_bj_excl_pit_sw_v1",
        },
        "holdout_boundary_guard": {
            "max_exposure_date": "2017-04-28",
            "max_realized_end_trade_date_used": "2017-05-04",
        },
    }
    cfg.update(extra)
    return cfg


def _details_by_id(gate: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["factor_id"]: row for row in gate["per_factor_detail"]}


def _ident_matrix(n: int) -> list[list[float]]:
    return [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]


def _overlap_matrix(n: int, value: int = 200) -> list[list[int]]:
    return [[value for _ in range(n)] for _ in range(n)]


def test_selection_rules_table_frozen_and_22_keys() -> None:
    assert set(selection_rules.SELECTION_RULES) == {
        "local_screen_abs_ir_v1",
        "external_input_exclusion_v1",
    }
    local = selection_rules.SELECTION_RULES["local_screen_abs_ir_v1"]
    assert isinstance(local, Mapping)
    assert len(local) == 22
    assert dict(local) == contracts.default_local_screen_rule_parameters()
    with pytest.raises(TypeError):
        local["xi"] = 0.6  # type: ignore[index]
    ext = selection_rules.SELECTION_RULES["external_input_exclusion_v1"]
    assert ext["selection_rule_version"] == "external_input_exclusion_v1"
    assert list(ext["excluded_factor_ids"]) == ["Alpha30"]
    assert ext["applies_ir_threshold"] is False
    assert ext["applies_corr_dedup"] is False


@pytest.mark.parametrize("override", [{"ir_threshold_abs": 1.0}, {"xi": 0.3}, {"min_pair_overlap_days": 30}])
def test_threshold_overrides_rejected(override: dict[str, Any]) -> None:
    f_by_d = _base_inputs()
    with pytest.raises(ValueError):
        selection_rules.run_local_screen(f_by_d, None, None, _config(**override))


def test_mirror_keeps_only_higher_abs_ir_and_computes_pearson_internally() -> None:
    f_by_d = _base_inputs()
    a = _series_with_mean_and_sd(0.02, 0.01, 200)
    # 仿射负镜像 b = mean_b - s * (a - mean_a) 与 a 精确 corr=-1，且 |IR_b| = 0.5 * |IR_a|。
    b = (-0.5 * float(a.mean())) - (float(a.std(ddof=1)) / float(a.std(ddof=1))) * (a - float(a.mean()))
    f_by_d[2][:, 0] = a
    f_by_d[2][:, 1] = b
    ir_a = math.sqrt(252.0) * float(a.mean()) / float(a.std(ddof=1))
    ir_b = math.sqrt(252.0) * float(b.mean()) / float(b.std(ddof=1))
    assert abs(ir_a) >= 1.2 and abs(ir_b) >= 1.2 and abs(ir_a) > abs(ir_b)
    f_by_d[2][:, 0] = a
    f_by_d[2][:, 1] = b
    gate = selection_rules.run_local_screen(f_by_d, None, None, _config())
    assert gate["selected_factor_ids_canonical"] == ["Alpha1"]
    det = _details_by_id(gate)
    assert det["Alpha1"]["selected"] is True
    assert det["Alpha2"]["exclusion_stage"] == "abs_corr_greedy_dedup"
    assert det["Alpha2"]["blocking_factor_ids"] == ["Alpha1"]


def test_tie_abs_ir_smaller_factor_number_wins() -> None:
    f_by_d = _base_inputs()
    # Alpha5 与 Alpha2 的 |IR| 完全相等，但 Alpha2 编号更小
    s = _series_with_mean_and_sd(0.02, 0.01, 200)
    f_by_d[2][:, 4] = s
    f_by_d[2][:, 1] = s.copy()
    gate = selection_rules.run_local_screen(f_by_d, None, None, _config())
    assert gate["selected_factor_ids_canonical"] == ["Alpha2"]
    det = _details_by_id(gate)
    assert det["Alpha5"]["blocking_factor_ids"] == ["Alpha2"]


@pytest.mark.parametrize(
    ("corr", "expect_both"),
    [(0.5, False), (-0.5, False), (0.4999, True), (-0.4999, True)],
)
def test_corr_threshold_strict_boundary(corr: float, expect_both: bool) -> None:
    f_by_d = _base_inputs(n=5)
    # 让 Alpha1、Alpha2 各自 |IR|>=1.2（外部显式 corr 用于精确手算边界）
    f_by_d[2][:, 0] = _series_with_mean_and_sd(0.03, 0.01, 200)
    f_by_d[2][:, 1] = _series_with_mean_and_sd(0.025, 0.01, 200)
    corr_mat = _ident_matrix(5)
    corr_mat[0][1] = corr_mat[1][0] = corr
    gate = selection_rules.run_local_screen(f_by_d, corr_mat, _overlap_matrix(5), _config())
    expected = ["Alpha1", "Alpha2"] if expect_both else ["Alpha1"]
    assert gate["selected_factor_ids_canonical"] == expected
    if not expect_both:
        det = _details_by_id(gate)
        assert det["Alpha2"]["blocking_factor_ids"] == ["Alpha1"]


def test_overlap_119_does_not_dedup_and_120_does() -> None:
    f_by_d = _base_inputs(n=3)
    f_by_d[2][:, 0] = _series_with_mean_and_sd(0.03, 0.01, 200)
    f_by_d[2][:, 1] = _series_with_mean_and_sd(0.025, 0.01, 200)
    corr_mat = _ident_matrix(3)
    corr_mat[0][1] = corr_mat[1][0] = 0.99
    overlap = _overlap_matrix(3)
    overlap[0][1] = overlap[1][0] = 119
    gate119 = selection_rules.run_local_screen(f_by_d, corr_mat, overlap, _config())
    assert gate119["selected_factor_ids_canonical"] == ["Alpha1", "Alpha2"]
    assert gate119["counts"]["pairs_below_min_overlap_120"] == 1

    overlap[0][1] = overlap[1][0] = 120
    gate120 = selection_rules.run_local_screen(f_by_d, corr_mat, overlap, _config())
    assert gate120["selected_factor_ids_canonical"] == ["Alpha1"]
    assert gate120["counts"]["pairs_below_min_overlap_120"] == 0


def test_ir_reject_has_empty_blockers_degenerate_ir_and_report_only_hac() -> None:
    f_by_d = _base_inputs(n=191)
    # Alpha1: |IR| >= 1.2；Alpha2: |IR| < 1.2 但与 Alpha1 高相关（相关不能把它救活）；
    # Alpha3: 零方差退化（IR=None）；Alpha4: 负向高 |IR| 入选。
    s1 = _series_with_mean_and_sd(0.03, 0.01, 200)
    f_by_d[2][:, 0] = s1
    f_by_d[2][:, 1] = _series_with_mean_and_sd(0.0003, 0.01, 200)
    f_by_d[2][:, 2] = 1.0  # std=0 -> IR null
    f_by_d[2][:, 3] = _series_with_mean_and_sd(-0.03, 0.01, 200)

    # 让 Alpha2 显式 corr=0.99 以证明它因 IR 剔除而非相关剔除
    corr_mat = _ident_matrix(191)
    corr_mat[0][1] = corr_mat[1][0] = 0.99
    gate = selection_rules.run_local_screen(f_by_d, corr_mat, _overlap_matrix(191), _config())
    assert set(gate) == EXPECTED_12_TOP_KEYS
    assert contracts.validate_gate_snapshot(gate) == []
    assert len(gate["per_factor_detail"]) == 191
    det = _details_by_id(gate)
    assert det["Alpha1"]["selected"] is True
    assert det["Alpha2"]["exclusion_stage"] == "ir_abs_threshold"
    assert det["Alpha2"]["blocking_factor_ids"] == []
    assert det["Alpha3"]["dev"]["ir_report"] is None
    assert det["Alpha3"]["dev"]["p_hac_nw"] is None
    assert det["Alpha3"]["exclusion_stage"] == "ir_abs_threshold"
    assert det["Alpha3"]["blocking_factor_ids"] == []
    assert det["Alpha4"]["selected"] is True
    assert det["Alpha4"]["dev"]["ir_report"] < 0  # 负 IR 双侧入选，不存 sign 乘子
    # BH 仅报告：字段存在且 m_test 与非空 p 计数一致
    p_nonnull = sum(1 for r in gate["per_factor_detail"] if r["dev"]["p_hac_nw"] is not None)
    assert det["Alpha1"]["dev"]["m_test_within_d"] == p_nonnull
    assert gate["counts"]["total_factors"] == 191
    assert (
        gate["counts"]["pre_filter_ir_pass"] + gate["counts"]["excluded_by_ir_threshold"]
        == gate["counts"]["total_factors"]
    )


def test_na_series_and_bh_family_consistency() -> None:
    f_by_d = _base_inputs(n=10, t_len=200)
    for k in range(10):
        arr = _series_with_mean_and_sd(0.01 if k % 2 == 0 else -0.01, 0.01, 200)
        arr[: k * 3] = np.nan  # 各列有效重叠数不同
        f_by_d[2][:, k] = arr
    # 故意给外部 corr 传 None，强制内部 Pearson 计算
    gate = selection_rules.run_local_screen(f_by_d, None, None, _config())
    for row in gate["per_factor_detail"]:
        dev = row["dev"]
        for key in (
            "ir_report", "ir_std_scale", "mean_f", "t_hac_nw", "p_hac_nw",
            "t_hac_lag_dminus1", "p_hac_lag_dminus1",
            "bh_qvalue_within_d", "bh_qvalue_global",
        ):
            val = dev[key]
            assert val is None or (isinstance(val, float) and math.isfinite(val))
        if dev["bh_qvalue_within_d"] is not None:
            assert dev["bh_qvalue_within_d"] <= 1.0 and dev["bh_qvalue_global"] <= 1.0
