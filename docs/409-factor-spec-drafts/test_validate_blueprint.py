"""Offline tests for the #409 blueprint JSON Schemas and cross-field invariants.

Pure contract tests: no PG, no network, no product-code imports.
"""
from __future__ import annotations

import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import validate_blueprint as vb

FIXTURE_CANDIDATE = HERE / "fixtures" / "manifest_candidate_456_preview_pre_amendment.json"
INDUSTRY_39 = vb.INDUSTRY_39
STYLE_9 = vb.STYLE_9


def make_valid_manifest(tmp: Path) -> dict:
    """Build a small valid candidate manifest bound to real temp reference files."""
    payload_file = tmp / "style_payload.parquet"
    payload_file.write_bytes(b"PAR1 dummy deterministic bytes PAR1")
    seg_sha = "sha256:" + hashlib.sha256(payload_file.read_bytes()).hexdigest()
    style_index = {
        "schema": "x_style_payload_index/v1",
        "risk_model_version": "cne5_avail_report14_v1",
        "style_columns": STYLE_9,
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

    m = {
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
        "formula_version": "gtja191_v1",
        "formula_set_hash": vb.GTJA191_FORMULA_SET_HASH,
        "op_semantics_version": "ops_v1",
        "operator_config": vb.frozen_operator_config_for_test(),
        "recursion": vb.frozen_recursion_config_for_test(),
        "filter_history_start": "2010-12-22",
        "external_input_binding": {
            "bench_index_code": "000905",
            "beta_market_index_code": "000300",
            "ff_spec_version": "ff3_classic_bm_v1",
            "ff_params_hash": "sha256:" + "a" * 64,
            "ff_parquet_sha256": "sha256:" + "b" * 64,
        },
        "industry_columns": list(INDUSTRY_39),
        "risk_model_version": "cne5_avail_report14_v1",
        "style_columns": list(STYLE_9),
        "style_snapshot_ref": {
            "uri": style_index_file.name,
            "sha256": vb.file_sha256(style_index_file),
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
        "universe_rule_version": "hs_a_non_st_bj_excl_pit_sw_v1",
        "universe_includes_delisted": True,
        "delisted_staging_ref": {
            "uri": "delisted_manifest.json",
            "sha256": vb.file_sha256(delisted_file),
            "as_of_date": "2021-12-31",
        },
        "external_input_status": "ready",
        "gate_metrics_snapshot_ref": {
            "uri": gate_file.name,
            "sha256": vb.file_sha256(gate_file),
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
    vb.refresh_hashes(m)
    return m


def make_valid_gate_snapshot() -> dict:
    """Deterministic 191-factor gate snapshot consistent with local_screen_abs_ir_v1."""
    rp = vb.default_local_screen_rule_parameters()
    details = []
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
    # Make top 32 priority order strictly descending by abs(ir): Alpha1..32 all ir=2 -> numeric tie-break.
    by_priority = [x["factor_id"] for x in sorted(details, key=lambda d: (-abs(d["dev"]["ir_report"]), d["factor_num"])) if x["selected"]]
    canonical = sorted(by_priority, key=lambda s: int(s[5:]))
    return {
        "schema_version": "local_screen_abs_ir_gate_snapshot/v1",
        "rule_parameters": rp,
        "source_identity": {
            "panel_full_npz_sha256": "sha256:" + "d" * 64,
            "input_data_version": "sha256:" + "e" * 64,
            "formula_version": "gtja191_v1",
            "formula_set_hash": vb.GTJA191_FORMULA_SET_HASH,
            "op_semantics_version": "ops_v1",
            "universe_rule_version": "hs_a_non_st_bj_excl_pit_sw_v1",
        },
        "screening_window": {"start": "2012-01-04", "end": "2017-04-28"},
        "evaluated_window": {"start": "2012-01-04", "end": "2017-04-28"},
        "excluded_holdout": True,
        "holdout_boundary_guard": {
            "holdout_start": "2022-01-04",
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


def make_valid_metrics() -> dict:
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
            "formula_version": "gtja191_v1",
            "formula_set_hash": vb.GTJA191_FORMULA_SET_HASH,
            "op_semantics_version": "ops_v1",
            "risk_model_version": "cne5_avail_report14_v1",
            "universe_rule_version": "hs_a_non_st_bj_excl_pit_sw_v1",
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
                "dev_repro": {"start": "2012-01-04", "end": "2017-04-28"},
                "selection": {"start": "2017-05-02", "end": "2021-12-31"},
                "holdout": {"start": "2022-01-04", "end": "2026-12-25"},
            },
            "as_of_trade_date": "2026-12-25",
            "full_joint_factor_return_start": None,
            "first_predictable_trade_date": None,
            "window_calendar_span": None,
            "valid_factor_return_days": None,
        },
        "holdout": {
            "holdout_state": "sealed",
            "window_start": "2022-01-04",
            "window_end": "2026-12-25",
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
            "universe_rule_version": "hs_a_non_st_bj_excl_pit_sw_v1",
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
                "window_start": "2022-01-04",
                "window_end": "2026-12-25",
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


def make_valid_split_block() -> dict:
    return {
        "single_factor": [],
        "alpha_model": {},
        "report_literal_comparison": {},
        "inference_robust": {},
        "topn": [],
        "corr_distribution": {},
        "auxiliary": {},
    }


class BlueprintSchemaTests(unittest.TestCase):
    def test_schemas_are_valid_draft_2020_12(self) -> None:
        vb.check_all_schemas()  # must not raise

    def test_unamended_456_preview_fails_only_missing_warmup_key(self) -> None:
        preview = json.loads(FIXTURE_CANDIDATE.read_text(encoding="utf-8"))
        errors = vb.validate_manifest(preview)
        self.assertTrue(errors, "pre-amendment preview must fail final v1 schema")
        # Legacy manifest_hash itself is valid under the pre-amendment hash rule.
        self.assertTrue(any("warmup_max_missing_slots" in e for e in errors), errors)
        non_warmup = [
            e for e in errors
            if "warmup_max_missing_slots" not in e
            and "manifest_hash" not in e
            and "research_config_hash" not in e
        ]
        self.assertEqual(non_warmup, [], non_warmup)

    def test_preview_migration_passes_final_manifest_schema(self) -> None:
        preview = json.loads(FIXTURE_CANDIDATE.read_text(encoding="utf-8"))
        migrated = vb.migrate_manifest_add_warmup(preview, 20)
        self.assertEqual(vb.validate_manifest(migrated), [])
        self.assertEqual(migrated["approval"], preview["approval"])
        # Changing approval metadata must not change manifest_hash.
        changed = copy.deepcopy(migrated)
        changed["approval"]["approved_at"] = "2026-12-28T00:00:00Z"
        changed["approval"]["status"] = "draft"
        changed["approval"]["approved_by"] = None
        self.assertEqual(vb.validate_manifest(changed), [])

    def test_manifest_negative_mutations_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            base = make_valid_manifest(tmp)
            self.assertEqual(vb.validate_manifest(base, ref_base_dir=tmp, check_files=True), [])

            def expect_err(mutator, needle):
                m = copy.deepcopy(base)
                mutator(m)
                errs = vb.validate_manifest(m, ref_base_dir=tmp, check_files=True)
                self.assertTrue(any(needle in e for e in errs), f"{needle}: {errs}")

            expect_err(lambda m: m.update({"sign": 1}), "additionalProperties")
            expect_err(lambda m: m.update({"prototype": True}), "additionalProperties")
            expect_err(lambda m: m["selection"].update({"not_in_run_factors": ["Alpha2"]}), "additionalProperties")
            expect_err(lambda m: m.update({"external_input_status": "partial_prototype_missing_vwap_and_ff3"}), "external_input_status")
            expect_err(lambda m: m.update({"factor_ids": ["Alpha5", "Alpha1", "Alpha11"]}), "数字编号升序")
            expect_err(lambda m: m["factor_ids"].append("Alpha1"), "uniqueItems")
            expect_err(lambda m: m.update({"factor_ids": [f"Alpha{i}" for i in range(1, 191)], "factor_set_id": "report191"}), "report191")
            expect_err(lambda m: m.update({"excluded_factors": ["Alpha5"], "exclusion_reason": "x"}), "交集")
            expect_err(lambda m: m.update({"excluded_factors": ["Alpha2"], "exclusion_reason": None}), "exclusion_reason")
            expect_err(lambda m: m.update({"delisted_staging_ref": None}), "delisted_staging_ref")
            expect_err(lambda m: m.update({"filter_history_start": "2012-01-04"}), "filter_history_start")
            expect_err(lambda m: m.update({"manifest_hash": "sha256:" + "0" * 64}), "manifest_hash")
            expect_err(lambda m: m.update({"warmup_max_missing_slots": 25}), "research_config_hash")
            expect_err(lambda m: m["selection"]["screening_window"].update({"end": "2022-01-04"}), "screening_window")
            expect_err(lambda m: m["gate_metrics_snapshot_ref"].update({"excluded_holdout": False}), "excluded_holdout")
            expect_err(lambda m: m["gate_metrics_snapshot_ref"]["evaluated_window"].update({"end": "2022-06-01"}), "evaluated_window")
            expect_err(lambda m: m["approval"].update({"approved_by": None}), "approved_by")
            expect_err(lambda m: m["operator_config"]["RANK"].update({"x": 1}), "operator_config")
            # Recursive forbidden direction keys even nested inside operator_config copy (blocked by const hash too).
            expect_err(lambda m: m["approval"].update({"direction": "up"}), "additionalProperties")

    def test_approved_default_requires_materialized_x_style_index_and_ready_gates(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            base = make_valid_manifest(tmp)
            m = copy.deepcopy(base)
            m["approval"]["status"] = "approved_default"
            self.assertEqual(vb.validate_manifest(m, ref_base_dir=tmp, check_files=True), [])

            # Replace with spec-only placeholder reference like #456 preview.
            spec_ref = {
                "schema": "x_style_snapshot_spec_reference/v1",
                "risk_model_version": "cne5_avail_report14_v1",
                "materialization_status": "spec_and_input_binding_reference_only_not_materialized_x_style_panel",
            }
            f = tmp / "spec_ref.json"
            f.write_text(json.dumps(spec_ref), encoding="utf-8")
            m["style_snapshot_ref"] = {"uri": f.name, "sha256": vb.file_sha256(f)}
            vb.refresh_hashes(m)
            self.assertEqual(vb.validate_manifest(m, ref_base_dir=tmp, check_files=False), [])
            errs = vb.validate_manifest(m, ref_base_dir=tmp, check_files=True)
            self.assertTrue(any("style_snapshot_ref" in e for e in errs), errs)

            m["external_input_status"] = "blocked_on_external_input"
            vb.refresh_hashes(m)
            errs = vb.validate_manifest(m, ref_base_dir=tmp, check_files=True)
            self.assertTrue(any("approved_default" in e and "external_input_status" in e for e in errs), errs)

    def test_report190_dev_subset_example_is_valid_but_never_report191(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            m = make_valid_manifest(Path(td))
            ids190 = [f"Alpha{i}" for i in range(1, 192) if i != 30]
            m["factor_set_id"] = "report190_no_a30_dev"
            m["factor_ids"] = ids190
            m["excluded_factors"] = ["Alpha30"]
            m["exclusion_reason"] = "ff_staging_not_ready"
            m["selection"]["selection_source"] = "local_screened"
            m["selection"]["selection_rule_version"] = "external_input_exclusion_v1"
            m["external_input_status"] = "ready"
            vb.refresh_hashes(m)
            self.assertEqual(vb.validate_manifest(m), [])
            # But even ready external status cannot make a temporary-exclusion subset approved_default.
            m["approval"]["status"] = "approved_default"
            errs = vb.validate_manifest(m)
            self.assertTrue(any("approved_default" in e for e in errs), errs)

    def test_strategy_params_contract(self) -> None:
        p = vb.default_strategy_params()
        self.assertEqual(vb.validate_strategy_params(p), [])
        self.assertEqual(vb.strategy_params_hash(p), vb.strategy_params_hash(copy.deepcopy(p)))

        bad = copy.deepcopy(p)
        bad["delta_ind"] = -0.01
        self.assertTrue(vb.validate_strategy_params(bad))
        bad2 = copy.deepcopy(p)
        bad2["unexpected"] = 1
        self.assertTrue(vb.validate_strategy_params(bad2))
        bad3 = copy.deepcopy(p)
        bad3["simulation_mode_primary"] = "tradable_sim"
        bad3["cost_binding_mode"] = "bound_tc"
        self.assertTrue(vb.validate_strategy_params(bad3))
        bad4 = copy.deepcopy(p)
        bad4["lambda_opt"] = float("nan")
        with self.assertRaises(ValueError):
            vb.strategy_params_hash(bad4)

    def test_gate_snapshot_contract(self) -> None:
        g = make_valid_gate_snapshot()
        self.assertEqual(vb.validate_gate_snapshot(g), [])
        # Preview gate snapshot misses bh_qvalue_global -> formal schema must reject it.
        missing = copy.deepcopy(g)
        del missing["per_factor_detail"][0]["dev"]["bh_qvalue_global"]
        self.assertTrue(vb.validate_gate_snapshot(missing))
        wrong_counts = copy.deepcopy(g)
        wrong_counts["counts"]["selected"] = 31
        self.assertTrue(vb.validate_gate_snapshot(wrong_counts))
        bad_order = copy.deepcopy(g)
        bad_order["selected_factor_ids_by_ir_priority"] = list(reversed(g["selected_factor_ids_by_ir_priority"]))
        # Reverse tie order for equal IR is wrong tie-break (numeric ascending required).
        self.assertTrue(vb.validate_gate_snapshot(bad_order))
        holdout_leak = copy.deepcopy(g)
        holdout_leak["holdout_boundary_guard"]["max_realized_end_trade_date_used"] = "2022-01-04"
        self.assertTrue(vb.validate_gate_snapshot(holdout_leak))

    def test_frozen_formula_payload_and_canonical_formulas_match_402(self) -> None:
        payload = json.loads(vb.FROZEN_CONFIG_PATH.with_name("gtja191_v1_formula_set_payload.json").read_text(encoding="utf-8"))
        self.assertEqual(vb.canonical_sha256(payload), vb.GTJA191_FORMULA_SET_HASH)
        formulas = json.loads(vb.FROZEN_CONFIG_PATH.with_name("gtja191_v1_canonical_formulas.json").read_text(encoding="utf-8"))
        self.assertEqual(formulas["count"], 191)
        defs = {d["factor_id"]: d["definition_hash"] for d in payload["factor_definitions"]}
        self.assertEqual(len(defs), 191)
        for f in formulas["factors"]:
            self.assertEqual(defs[f["factor_id"]], f["definition_hash"])
            self.assertEqual("sha256:" + hashlib.sha256(f["canonical_string"].encode("utf-8")).hexdigest(), f["definition_hash"])
        # Price scale policy identifier is frozen inside builtin_series metadata.
        self.assertIn("input_base_400_v1", json.dumps(payload["builtin_series"], ensure_ascii=False))

    def test_metrics_v2_contract(self) -> None:
        m = make_valid_metrics()
        self.assertEqual(vb.validate_metrics(m), [])
        v1 = copy.deepcopy(m)
        v1["schema_version"] = "factor_research_report/v1"
        self.assertTrue(vb.validate_metrics(v1))
        nan_m = copy.deepcopy(m)
        nan_m["by_sample_split"]["dev_repro"]["alpha_model"]["model_ic_mean"] = float("nan")
        self.assertTrue(vb.validate_metrics(nan_m))
        footer = copy.deepcopy(m)
        footer["survivorship_footer_present"] = False
        self.assertTrue(vb.validate_metrics(footer))
        recompute_bad = copy.deepcopy(m)
        recompute_bad["provenance_and_audit"]["recompute_check"]["passed"] = False
        self.assertTrue(vb.validate_metrics(recompute_bad))


if __name__ == "__main__":
    unittest.main()
