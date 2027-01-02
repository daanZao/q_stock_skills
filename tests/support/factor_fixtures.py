"""因子域测试共享常量与行/载荷构造器（供 `tests/factor` 使用，本身不被收集）。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from qstock_factor import constants
from qstock_factor.domain import contracts

NEW_FACTOR_CONTEXT_TERMS: tuple[str, ...] = (
    "因子域",
    "因子定义库",
    "因子值库",
    "因子值快照",
    "因子工件库",
    "因子输入快照",
    "派生输入快照",
    "公式勘误",
    "规范表达式",
    "字面原版",
    "公式定义版本",
    "递推起算锚点",
    "外源输入绑定",
    "CNE5 双层契约",
    "全截面统一裁剪",
    "时点可见财报版本",
    "截面报告期对齐",
    "同源风险矩阵分工",
    "未知行业哑列",
    "基准暴露中心",
    "经典 FF3 构建规格",
    "因子研究",
    "因子应用",
    "因子集清单",
    "因子物化运行清单",
    "报告对齐指标",
    "独立稳健推断块",
    "Alpha Model IC",
    "共同截面",
    "残差尺度模式",
    "报告原窗对拍段",
    "Holdout 封存状态",
    "开盘成交滞后根数",
    "持有根数",
    "完整交易日网格面板",
    "AlphaPurify 批处理研究桥",
    "AP 辅助研究层",
    "AP 子项目",
    "因子相关性去重窗口",
    "本地筛选候选因子集",
    "因子收益冗余去重",
    "优化罚系数 λ_opt",
    "实际执行费率 c_exec",
    "调仓前漂移权重",
    "单边换手",
    "双腿权重变动和",
    "不可成交边界约束",
    "组合优化主验收口径",
    "最小松弛回退",
    "信号不可用保持原仓",
    "摘牌残余核销",
    "主动换手与被迫持有",
    "信号预案权重",
    "开盘可成交权重",
)


def make_valid_manifest(tmp: Path) -> dict[str, Any]:
    """Build a small valid candidate manifest bound to real temp reference files."""
    payload_file = tmp / "style_payload.parquet"
    payload_file.write_bytes(b"PAR1 dummy deterministic bytes PAR1")
    seg_sha = "sha256:" + hashlib.sha256(payload_file.read_bytes()).hexdigest()
    style_index = {
        "schema": "x_style_payload_index/v1",
        "risk_model_version": constants.RISK_MODEL_AVAIL,
        "style_columns": constants.STYLE_9,
        "segments": [
            {
                "path": payload_file.name,
                "sha256": seg_sha,
                "start_date": "2012-01-04",
                "end_date": "2021-12-31",
                "rows": 1,
            }
        ],
    }
    style_index_file = tmp / "x_style_index.json"
    style_index_file.write_text(json.dumps(style_index, ensure_ascii=False), encoding="utf-8")

    gate_file = tmp / "gate_snapshot.json"
    gate_file.write_text('{"schema_version": "local_screen_abs_ir_gate_snapshot/v1"}', encoding="utf-8")
    delisted_file = tmp / "delisted_manifest.json"
    delisted_file.write_text('{"kind": "delisted_staging_fixture"}', encoding="utf-8")

    m: dict[str, Any] = {
        "schema_version": "factor_set_manifest/v1",
        "factor_set_id": "demo_candidate",
        "factor_set_version": "1.0.0",
        "factor_ids": ["Alpha1", "Alpha5", "Alpha11"],
        "excluded_factors": [],
        "exclusion_reason": None,
        "selection": {
            "selection_source": "local_screened",
            "screening_window": {"start": "2012-01-04", "end": "2017-04-28"},
            "random_seed": None,
            "selection_rule_version": "local_screen_abs_ir_v1",
            "evaluated_metrics_note": "offline unit-test fixture",
        },
        "formula_version": constants.FORMULA_VERSION,
        "formula_set_hash": constants.GTJA191_FORMULA_SET_HASH,
        "op_semantics_version": constants.OP_SEMANTICS_VERSION,
        "operator_config": contracts.frozen_operator_config(),
        "recursion": contracts.frozen_recursion_config(),
        "filter_history_start": "2010-12-22",
        "external_input_binding": {
            "bench_index_code": "000905",
            "beta_market_index_code": "000300",
            "ff_spec_version": "ff3_classic_bm_v1",
            "ff_params_hash": "sha256:" + "a" * 64,
            "ff_parquet_sha256": "sha256:" + "b" * 64,
        },
        "industry_columns": list(constants.INDUSTRY_39),
        "risk_model_version": constants.RISK_MODEL_AVAIL,
        "style_columns": list(constants.STYLE_9),
        "style_snapshot_ref": {
            "uri": style_index_file.name,
            "sha256": contracts.file_sha256(style_index_file),
        },
        "residual_scale_mode": "spec_recommended_zresid",
        "min_cross_section_n": 250,
        "min_joint_residual_df": 100,
        "factor_return_lookback_T": 250,
        "warmup_max_missing_slots": 20,
        "execution_lag_open_bars": 1,
        "holding_bars": 2,
        "rebalance_phase_anchor_date": "2012-01-04",
        "research_config_hash": "",
        "universe_rule_version": constants.UNIVERSE_RULE_VERSION,
        "universe_includes_delisted": True,
        "delisted_staging_ref": {
            "uri": "delisted_manifest.json",
            "sha256": contracts.file_sha256(delisted_file),
            "as_of_date": "2021-12-31",
        },
        "external_input_status": "ready",
        "gate_metrics_snapshot_ref": {
            "uri": gate_file.name,
            "sha256": contracts.file_sha256(gate_file),
            "evaluated_window": {"start": "2012-01-04", "end": "2017-04-28"},
            "excluded_holdout": True,
        },
        "approval": {
            "status": "candidate",
            "approved_by": "tester",
            "approved_at": "2026-12-27T00:00:00Z",
            "approval_note": "unit test",
        },
        "manifest_hash": "",
    }
    contracts.refresh_hashes(m)
    return m


def make_valid_gate_snapshot() -> dict[str, Any]:
    """Deterministic 191-factor gate snapshot consistent with local_screen_abs_ir_v1."""
    rp = contracts.default_local_screen_rule_parameters()
    details: list[dict[str, Any]] = []
    for n in range(1, 192):
        ir = 2.0 if n <= 60 else (1.0 if n <= 100 else -1.5)
        selected = n <= 32
        stage = None if selected else ("ir_abs_threshold" if abs(ir) < 1.2 else "abs_corr_greedy_dedup")
        blockers = [] if selected or stage == "ir_abs_threshold" else ["Alpha1"]
        max_corr = 0.2 if selected else (0.9 if stage == "abs_corr_greedy_dedup" else 0.1)
        details.append(
            {
                "factor_id": f"Alpha{n}",
                "factor_num": n,
                "dev": {
                    "n_eff": 1291,
                    "ir_report": ir,
                    "ir_std_scale": ir / (2 ** 0.5),
                    "mean_f": 0.001,
                    "l_nw": 7,
                    "t_hac_nw": 5.0 if ir > 0 else -5.0,
                    "p_hac_nw": 1e-6,
                    "t_hac_lag_dminus1": 5.0 if ir > 0 else -5.0,
                    "p_hac_lag_dminus1": 1e-6,
                    "bh_qvalue_within_d": 1e-5,
                    "m_test_within_d": 191,
                    "bh_qvalue_global": 1e-4,
                    "m_test_global": 955,
                },
                "nonoverlap_dev": {
                    "nonoverlap_t_median": 3.0,
                    "nonoverlap_t_min": 2.5,
                    "nonoverlap_t_max": 3.5,
                    "n_phases_valid": 2,
                },
                "selected": selected,
                "exclusion_stage": stage,
                "blocking_factor_ids": blockers,
                "max_abs_corr_with_final_selected": max_corr,
            }
        )
    by_priority = [
        x["factor_id"]
        for x in sorted(details, key=lambda d: (-abs(d["dev"]["ir_report"]), d["factor_num"]))
        if x["selected"]
    ]
    canonical = sorted(by_priority, key=lambda s: int(s[5:]))
    return {
        "schema_version": "local_screen_abs_ir_gate_snapshot/v1",
        "rule_parameters": rp,
        "source_identity": {
            "panel_full_npz_sha256": "sha256:" + "d" * 64,
            "input_data_version": "sha256:" + "e" * 64,
            "formula_version": constants.FORMULA_VERSION,
            "formula_set_hash": constants.GTJA191_FORMULA_SET_HASH,
            "op_semantics_version": constants.OP_SEMANTICS_VERSION,
            "universe_rule_version": constants.UNIVERSE_RULE_VERSION,
        },
        "screening_window": {"start": "2012-01-04", "end": "2017-04-28"},
        "evaluated_window": {"start": "2012-01-04", "end": "2017-04-28"},
        "excluded_holdout": True,
        "holdout_boundary_guard": {
            "holdout_start": constants.HOLDOUT_START,
            "max_exposure_date": "2017-04-28",
            "max_realized_end_trade_date_used": "2017-05-04",
        },
        "counts": {
            "total_factors": 191,
            "pre_filter_ir_pass": 151,
            "excluded_by_ir_threshold": 40,
            "excluded_by_corr_dedup": 119,
            "selected": 32,
            "pairs_below_min_overlap_120": 0,
        },
        "selected_factor_ids_by_ir_priority": by_priority,
        "selected_factor_ids_canonical": canonical,
        "selection_out_of_sample_validation": {
            "window": {"start": "2017-05-02", "end": "2021-12-31"},
            "n_selected_factors": 32,
        },
        "per_factor_detail": details,
    }


def make_valid_split_block() -> dict[str, Any]:
    return {
        "single_factor": [],
        "alpha_model": {},
        "report_literal_comparison": {},
        "inference_robust": {},
        "topn": [],
        "corr_distribution": {},
        "auxiliary": {},
    }


def make_valid_metrics() -> dict[str, Any]:
    return {
        "schema_version": "factor_research_report/v2",
        "report_id": "r-test",
        "created_at": "2026-12-27T00:00:00Z",
        "report_kind": "factor_set_research",
        "identity": {
            "factor_set_id": "report191",
            "factor_set_version": "1.0.0",
            "factor_set_manifest_hash": "sha256:" + "a" * 64,
            "approval_status_snapshot": "candidate",
            "formula_version": constants.FORMULA_VERSION,
            "formula_set_hash": constants.GTJA191_FORMULA_SET_HASH,
            "op_semantics_version": constants.OP_SEMANTICS_VERSION,
            "risk_model_version": constants.RISK_MODEL_AVAIL,
            "universe_rule_version": constants.UNIVERSE_RULE_VERSION,
            "input_data_version": "sha256:" + "b" * 64,
            "research_config_hash": "sha256:" + "c" * 64,
            "residual_scale_mode": "spec_recommended_zresid",
            "winsorize_mean_3sd": True,
        },
        "time_and_sample_contract": {
            "return_price_basis_primary": "next_open_to_next_open",
            "return_price_basis_secondary": "close_to_close",
            "execution_lag_open_bars": 1,
            "holding_bars_primary": 2,
            "d_main": 2,
            "single_factor_horizons": [1, 2, 3, 4, 5],
            "min_cross_section_n": 250,
            "min_joint_residual_df": 100,
            "factor_return_lookback_T": 250,
            "warmup_max_missing_slots": 20,
            "step1_neutralization_matrix": "X_industry_39",
            "rebalance_phase_anchor_date": "2012-01-04",
            "factor_ids_evaluated": ["Alpha1"],
            "n_factors_evaluated": 1,
            "sample_windows": {
                "dev_repro": dict(constants.DEV_REPRO_WINDOW),
                "selection": dict(constants.SELECTION_WINDOW),
                "holdout": {"start": constants.HOLDOUT_START, "end": constants.HOLDOUT_END},
            },
            "as_of_trade_date": "2026-12-25",
            "full_joint_factor_return_start": None,
            "first_predictable_trade_date": None,
            "window_calendar_span": None,
            "valid_factor_return_days": None,
        },
        "holdout": {
            "holdout_state": "sealed",
            "window_start": constants.HOLDOUT_START,
            "window_end": constants.HOLDOUT_END,
            "holdout_access_mode": "sealed_blocked",
            "unseal_id": None,
            "unseal_run_id": None,
            "unsealed_manifest_hash": None,
            "unsealed_research_config_hash": None,
            "holdout_ledger_sha256": "sha256:" + "d" * 64,
            "holdout_metrics_included": False,
            "holdout_sealed_notice": "本报告未读取 Holdout 区间指标，样本外验收尚未执行",
            "global_holdout_state_note": None,
        },
        "universe_disclosure": {
            "universe_rule_version": constants.UNIVERSE_RULE_VERSION,
            "universe_includes_delisted": True,
            "delisted_staging_ref": None,
            "delisted_missing_ratio_by_year": {"2012": 0.0},
            "missing_stock_days_estimate": 0,
            "missing_stock_days_basis": "exact_daily_listing_compare",
            "n_stocks_by_year": {"2012": 2400},
            "bj_excluded_count": 100,
            "suspended_excluded_stock_days": 50,
            "is_st_locf_share": 0.0,
            "input_snapshot_as_of_date": "2026-12-25",
            "non_pit_disclosure": ["industry vintage not strictly bitemporal"],
        },
        "survivorship_footer_present": True,
        "ap_consistency_status": "not_run",
        "by_sample_split": {
            "dev_repro": make_valid_split_block(),
            "selection": make_valid_split_block(),
            "holdout": {
                "window_start": constants.HOLDOUT_START,
                "window_end": constants.HOLDOUT_END,
                "holdout_state": "sealed",
                "metrics_included": False,
            },
        },
        "by_year": {},
        "single_factor_table_reference": {
            "report_table7_ann": [0.0685, 0.0808, 0.0609, 0.0542, 0.0478],
            "report_table8_ir": [2.57, 2.11, 1.73, 1.26, 1.05],
            "report_table9_ic": 0.057,
            "report_table9_tstat": 18.23,
            "report_table9_win_rate": 0.887,
            "report_fig20_mean_corr": -0.0057,
            "report_fig20_abs_corr_lt_0_1": 0.94,
        },
        "provenance_and_audit": {
            "input_files": [],
            "run_manifest_ref": None,
            "alphapurify_lock": None,
            "ap_source_override": None,
            "cost_assumptions_ap_quantile": None,
            "series_files": [],
            "recompute_check": {
                "performed": True,
                "method": "independent_parquet_aggregate",
                "max_abs_diff_factor_ir_report": 0.0,
                "max_abs_diff_model_ic_mean": 0.0,
                "max_abs_diff_model_ic_tstat": 0.0,
                "max_abs_diff_win_rate": 0.0,
                "tolerance": 1e-10,
                "passed": True,
            },
        },
    }


__all__ = [
    "NEW_FACTOR_CONTEXT_TERMS",
    "make_valid_gate_snapshot",
    "make_valid_manifest",
    "make_valid_metrics",
    "make_valid_split_block",
]
