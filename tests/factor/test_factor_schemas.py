"""迁移自蓝本 `validate_blueprint.py` 的 10 项契约测试 + 190/sealed 补充负例。

纯契约测试：无 PG、无网络、无墙钟、无 `sys.path` 注入、不互导测试模块；
Schema 与冻结 JSON 全部经 `qstock_factor.resources` 包数据加载器读取。
"""
from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from qstock_factor import constants, resources
from qstock_factor.domain import contracts
from tests.support.factor_fixtures import (
    make_valid_gate_snapshot,
    make_valid_manifest,
    make_valid_metrics,
)

FIXTURE_CANDIDATE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "manifest_candidate_456_preview_pre_amendment.json"
)


class FactorSchemaContractTests(unittest.TestCase):
    def test_schemas_are_valid_draft_2020_12(self) -> None:
        contracts.check_all_schemas()
        for schema_file in (
            "factor-set-manifest-v1.schema.json",
            "factor-research-report-v2.schema.json",
            "strategy-params-v1.schema.json",
            "local-screen-abs-ir-gate-snapshot-v1.schema.json",
        ):
            Draft202012Validator.check_schema(resources.load_data_json(schema_file))

    def test_unamended_456_preview_fails_only_missing_warmup_key(self) -> None:
        preview = json.loads(FIXTURE_CANDIDATE.read_text(encoding="utf-8"))
        errors = contracts.validate_manifest(preview)
        self.assertTrue(errors, "pre-amendment preview must fail final v1 schema")
        self.assertTrue(any("warmup_max_missing_slots" in e for e in errors), errors)
        non_warmup = [
            e
            for e in errors
            if "warmup_max_missing_slots" not in e
            and "manifest_hash" not in e
            and "research_config_hash" not in e
        ]
        self.assertEqual(non_warmup, [], non_warmup)

    def test_preview_migration_passes_final_manifest_schema(self) -> None:
        preview = json.loads(FIXTURE_CANDIDATE.read_text(encoding="utf-8"))
        migrated = contracts.migrate_manifest_add_warmup(preview, 20)
        self.assertEqual(contracts.validate_manifest(migrated), [])
        self.assertEqual(migrated["approval"], preview["approval"])
        # 迁移基准哈希（不含补齐 gate 三列后的正式哈希），来自 Spec C5 实测。
        self.assertEqual(
            migrated["manifest_hash"],
            "sha256:cf4c3fb245013381c5b363d734c254b63a81a2ab2a2be0b4c4d30a418a46fa7b",
        )
        changed = copy.deepcopy(migrated)
        changed["approval"]["approved_at"] = "2026-12-28T00:00:00Z"
        changed["approval"]["status"] = "draft"
        changed["approval"]["approved_by"] = None
        self.assertEqual(contracts.validate_manifest(changed), [])
        self.assertEqual(changed["manifest_hash"], migrated["manifest_hash"])

    def test_manifest_negative_mutations_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            base = make_valid_manifest(tmp)
            self.assertEqual(contracts.validate_manifest(base, ref_base_dir=tmp, check_files=True), [])

            def expect_err(mutator: Callable[[dict[str, Any]], None], needle: str) -> None:
                m = copy.deepcopy(base)
                mutator(m)
                errs = contracts.validate_manifest(m, ref_base_dir=tmp, check_files=True)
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
            expect_err(lambda m: m["approval"].update({"direction": "up"}), "additionalProperties")

    def test_approved_default_requires_materialized_x_style_index_and_ready_gates(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            base = make_valid_manifest(tmp)
            m = copy.deepcopy(base)
            m["approval"]["status"] = "approved_default"
            self.assertEqual(contracts.validate_manifest(m, ref_base_dir=tmp, check_files=True), [])

            spec_ref = {
                "schema": "x_style_snapshot_spec_reference/v1",
                "risk_model_version": constants.RISK_MODEL_AVAIL,
                "materialization_status": "spec_and_input_binding_reference_only_not_materialized_x_style_panel",
            }
            f = tmp / "spec_ref.json"
            f.write_text(json.dumps(spec_ref), encoding="utf-8")
            m["style_snapshot_ref"] = {"uri": f.name, "sha256": contracts.file_sha256(f)}
            contracts.refresh_hashes(m)
            self.assertEqual(contracts.validate_manifest(m, ref_base_dir=tmp, check_files=False), [])
            errs = contracts.validate_manifest(m, ref_base_dir=tmp, check_files=True)
            self.assertTrue(any("style_snapshot_ref" in e for e in errs), errs)

            m["external_input_status"] = "blocked_on_external_input"
            contracts.refresh_hashes(m)
            errs = contracts.validate_manifest(m, ref_base_dir=tmp, check_files=True)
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
            contracts.refresh_hashes(m)
            self.assertEqual(contracts.validate_manifest(m), [])
            m["approval"]["status"] = "approved_default"
            errs = contracts.validate_manifest(m)
            self.assertTrue(any("approved_default" in e for e in errs), errs)

    def test_strategy_params_contract(self) -> None:
        p = contracts.default_strategy_params()
        self.assertEqual(len(p), 35, "strategy_params_v1 必须恰 35 键")
        self.assertEqual(contracts.validate_strategy_params(p), [])
        self.assertEqual(contracts.strategy_params_hash(p), contracts.strategy_params_hash(copy.deepcopy(p)))
        self.assertEqual(contracts.strategy_params_hash(p), "sha256:" + hashlib.sha256(constants.canonical_bytes(p)).hexdigest())

        bad = copy.deepcopy(p)
        bad["delta_ind"] = -0.01
        self.assertTrue(contracts.validate_strategy_params(bad))
        bad2 = copy.deepcopy(p)
        bad2["unexpected"] = 1
        self.assertTrue(contracts.validate_strategy_params(bad2))
        bad3 = copy.deepcopy(p)
        bad3["simulation_mode_primary"] = "tradable_sim"
        bad3["cost_binding_mode"] = "bound_tc"
        self.assertTrue(contracts.validate_strategy_params(bad3))
        bad4 = copy.deepcopy(p)
        bad4["lambda_opt"] = float("nan")
        with self.assertRaises(ValueError):
            contracts.strategy_params_hash(bad4)
        bad5 = copy.deepcopy(p)
        bad5["lambda_opt"] = 0.004  # 未同步 lambda_leg_split
        self.assertTrue(contracts.validate_strategy_params(bad5))

    def test_gate_snapshot_contract(self) -> None:
        g = make_valid_gate_snapshot()
        self.assertEqual(len(g["per_factor_detail"]), 191)
        self.assertEqual(contracts.validate_gate_snapshot(g), [])
        missing = copy.deepcopy(g)
        del missing["per_factor_detail"][0]["dev"]["bh_qvalue_global"]
        self.assertTrue(contracts.validate_gate_snapshot(missing))
        wrong_counts = copy.deepcopy(g)
        wrong_counts["counts"]["selected"] = 31
        self.assertTrue(contracts.validate_gate_snapshot(wrong_counts))
        bad_order = copy.deepcopy(g)
        bad_order["selected_factor_ids_by_ir_priority"] = list(reversed(g["selected_factor_ids_by_ir_priority"]))
        self.assertTrue(contracts.validate_gate_snapshot(bad_order))
        holdout_leak = copy.deepcopy(g)
        holdout_leak["holdout_boundary_guard"]["max_realized_end_trade_date_used"] = "2022-01-04"
        self.assertTrue(contracts.validate_gate_snapshot(holdout_leak))
        short_190 = copy.deepcopy(g)
        short_190["per_factor_detail"] = short_190["per_factor_detail"][:190]
        self.assertTrue(contracts.validate_gate_snapshot(short_190))

    def test_frozen_formula_payload_and_canonical_formulas_match_402(self) -> None:
        payload = resources.load_formula_set_payload()
        self.assertEqual(constants.canonical_sha256(payload), constants.GTJA191_FORMULA_SET_HASH)
        formulas = resources.load_canonical_formulas()
        self.assertEqual(formulas["count"], 191)
        defs = {d["factor_id"]: d["definition_hash"] for d in payload["factor_definitions"]}
        self.assertEqual(len(defs), 191)
        for f in formulas["factors"]:
            self.assertEqual(defs[f["factor_id"]], f["definition_hash"])
            self.assertEqual("sha256:" + hashlib.sha256(f["canonical_string"].encode("utf-8")).hexdigest(), f["definition_hash"])
        self.assertIn("input_base_400_v1", json.dumps(payload["builtin_series"], ensure_ascii=False))
        cfg = resources.load_frozen_config()
        self.assertEqual(constants.canonical_sha256(cfg["operator_config"]), "sha256:" + constants.FROZEN_OPERATOR_CONFIG_CANONICAL_SHA256)
        self.assertEqual(constants.canonical_sha256(cfg["recursion_config"]), "sha256:" + constants.FROZEN_RECURSION_CONFIG_CANONICAL_SHA256)

    def test_metrics_v2_contract(self) -> None:
        m = make_valid_metrics()
        self.assertEqual(contracts.validate_metrics(m), [])
        text = json.dumps(m, allow_nan=False)
        self.assertNotIn("NaN", text)
        self.assertNotIn("exposure_attribution", text)
        v1 = copy.deepcopy(m)
        v1["schema_version"] = "factor_research_report/v1"
        self.assertTrue(contracts.validate_metrics(v1))
        nan_m = copy.deepcopy(m)
        nan_m["by_sample_split"]["dev_repro"]["alpha_model"]["model_ic_mean"] = float("nan")
        self.assertTrue(contracts.validate_metrics(nan_m))
        footer = copy.deepcopy(m)
        footer["survivorship_footer_present"] = False
        self.assertTrue(contracts.validate_metrics(footer))
        recompute_bad = copy.deepcopy(m)
        recompute_bad["provenance_and_audit"]["recompute_check"]["passed"] = False
        self.assertTrue(contracts.validate_metrics(recompute_bad))


def test_report191_missing_one_factor_rejected_even_after_hash_refresh() -> None:
    with tempfile.TemporaryDirectory() as td:
        m = make_valid_manifest(Path(td))
        m["factor_set_id"] = "report191"
        m["factor_ids"] = [f"Alpha{i}" for i in range(1, 191)]  # 190 只，缺 Alpha191
        m["excluded_factors"] = []
        m["exclusion_reason"] = None
        m["selection"]["selection_source"] = "report191"
        m["selection"]["screening_window"] = None
        contracts.refresh_hashes(m)
        assert m["manifest_hash"] != ""
        errors = contracts.validate_manifest(m)
        assert any("report191" in e for e in errors), errors


def test_sealed_holdout_leak_and_non_sealed_placeholder_rejected() -> None:
    base = make_valid_metrics()

    leak_block = copy.deepcopy(base)
    leak_block["by_sample_split"]["holdout"]["metrics_included"] = True
    assert contracts.validate_metrics(leak_block)

    unseal_flag_only = copy.deepcopy(base)
    unseal_flag_only["holdout"]["holdout_metrics_included"] = True
    unseal_flag_only["by_sample_split"]["holdout"]["metrics_included"] = True
    errors = contracts.validate_metrics(unseal_flag_only)
    assert any("unsealed_once" in e or "holdout" in e for e in errors), errors

    mismatched_placeholder = copy.deepcopy(base)
    mismatched_placeholder["holdout"]["holdout_state"] = "unsealed_once"
    mismatched_placeholder["holdout"]["holdout_access_mode"] = "unseal_once_granted"
    mismatched_placeholder["holdout"]["unseal_id"] = "U-TEST-1"
    mismatched_placeholder["holdout"]["global_holdout_state_note"] = "非原封清单不引用 Holdout 指标"
    errors = contracts.validate_metrics(mismatched_placeholder)
    assert any("holdout_state" in e for e in errors), errors

    no_note_placeholder = copy.deepcopy(mismatched_placeholder)
    no_note_placeholder["by_sample_split"]["holdout"]["holdout_state"] = "unsealed_once"
    no_note_placeholder["holdout"]["global_holdout_state_note"] = None
    assert contracts.validate_metrics(no_note_placeholder)

    # Spec §4.7 优先级 3 正例：unsealed_once 下非原封清单全 null 占位 + global_holdout_state_note 合法。
    valid_non_original = copy.deepcopy(no_note_placeholder)
    valid_non_original["holdout"]["global_holdout_state_note"] = "当前清单非唯一验收产物，Holdout 指标按封存口径省略"
    assert contracts.validate_metrics(valid_non_original) == []

    broken_ok = copy.deepcopy(base)
    broken_ok["holdout"]["holdout_state"] = "broken"
    broken_ok["by_sample_split"]["holdout"]["holdout_state"] = "broken"
    broken_ok["holdout"]["global_holdout_state_note"] = "账本状态 broken：常规报告禁出 Holdout 指标"
    assert contracts.validate_metrics(broken_ok) == []

    attribution = copy.deepcopy(base)
    attribution["by_sample_split"]["dev_repro"]["auxiliary"]["exposure_attribution"] = {}
    assert contracts.validate_metrics(attribution)
