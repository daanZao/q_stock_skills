"""T5 #467 `store/manifests.py` 正式加载器：Schema、跨字段、双哈希、style 外壳与禁键。"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from qstock_factor import resources
from qstock_factor.domain import contracts, selection_rules
from qstock_factor.errors import FactorCliError
from qstock_factor.store import manifests
from tests.support.factor_fixtures import make_valid_manifest


def _write_manifest(path: Path, m: dict) -> Path:
    path.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _err_kind(fn, *args, **kwargs) -> str:
    with pytest.raises(FactorCliError) as exc:
        fn(*args, **kwargs)
    return exc.value.error_kind


def test_schema_closed_34_5_4_required_keys() -> None:
    schema = resources.load_schema("manifest")
    assert len(schema["required"]) == 34
    assert len(set(schema["required"])) == 34
    assert set(schema["required"]) == set(schema["properties"])
    assert schema["additionalProperties"] is False
    sel = schema["properties"]["selection"]
    assert len(sel["required"]) == 5
    assert sel["additionalProperties"] is False
    appr = schema["properties"]["approval"]
    assert len(appr["required"]) == 4
    assert appr["additionalProperties"] is False


def test_report190_external_input_exclusion_rule_passes_store_loader(tmp_path: Path) -> None:
    ext_rule = selection_rules.SELECTION_RULES["external_input_exclusion_v1"]
    assert ext_rule["selection_rule_version"] == "external_input_exclusion_v1"
    m = make_valid_manifest(tmp_path)
    m["factor_set_id"] = "report190_no_a30_dev"
    m["factor_ids"] = [f"Alpha{i}" for i in range(1, 192) if i != 30]
    m["excluded_factors"] = ["Alpha30"]
    m["exclusion_reason"] = "ff_staging_not_ready"
    m["selection"]["selection_source"] = "local_screened"
    m["selection"]["selection_rule_version"] = "external_input_exclusion_v1"
    contracts.refresh_hashes(m)
    path = _write_manifest(tmp_path / "m190.json", m)
    loaded = manifests.load_manifest(path, ref_base_dir=tmp_path, check_files=True)
    assert loaded["factor_ids"] == m["factor_ids"]
    assert loaded["excluded_factors"] == ["Alpha30"]
    # approval.status 变 approved_default 时拒绝（不能作为 191 默认集）
    m_bad = copy.deepcopy(m)
    m_bad["approval"]["status"] = "approved_default"
    m_bad["approval"]["approved_by"] = "owner"
    m_bad["approval"]["approved_at"] = "2026-12-28T00:00:00Z"
    assert _err_kind(manifests.load_manifest, m_bad, ref_base_dir=tmp_path, check_files=True) in (
        "approved_default_gate_failed",
        "manifest_schema_invalid",
    )


def test_unknown_selection_rule_version_rejected(tmp_path: Path) -> None:
    m = make_valid_manifest(tmp_path)
    m["selection"]["selection_rule_version"] = "caller_custom_thresholds_v1"
    contracts.refresh_hashes(m)
    assert _err_kind(manifests.load_manifest, m, ref_base_dir=tmp_path) == "manifest_schema_invalid"


def test_report191_exact_set_and_complement_invariants(tmp_path: Path) -> None:
    m = make_valid_manifest(tmp_path)
    m["factor_set_id"] = "report191"
    m["factor_ids"] = [f"Alpha{i}" for i in range(1, 192)]
    m["excluded_factors"] = []
    m["exclusion_reason"] = None
    m["selection"]["selection_source"] = "report191"
    m["selection"]["screening_window"] = None
    m["selection"]["selection_rule_version"] = None
    contracts.refresh_hashes(m)
    assert manifests.load_manifest(m)["factor_set_id"] == "report191"

    bad = copy.deepcopy(m)
    bad["factor_ids"] = bad["factor_ids"][:-1]
    contracts.refresh_hashes(bad)
    assert _err_kind(manifests.load_manifest, bad) == "manifest_schema_invalid"


def test_approval_change_keeps_manifest_hash_recipe_change_changes_hash(tmp_path: Path) -> None:
    m = make_valid_manifest(tmp_path)
    orig_mhash = m["manifest_hash"]
    orig_rhash = m["research_config_hash"]
    m2 = copy.deepcopy(m)
    m2["approval"].update({"status": "draft", "approved_by": None, "approved_at": None, "approval_note": "draft note"})
    assert manifests.load_manifest(m2)["manifest_hash"] == orig_mhash

    m3 = copy.deepcopy(m)
    m3["warmup_max_missing_slots"] = 21
    # 未重算哈希直接拒
    assert _err_kind(manifests.load_manifest, m3) == "manifest_hash_mismatch"
    contracts.refresh_hashes(m3)
    assert m3["research_config_hash"] != orig_rhash
    assert m3["manifest_hash"] != orig_mhash
    assert manifests.load_manifest(m3)["warmup_max_missing_slots"] == 21

    m4 = copy.deepcopy(m)
    m4["min_cross_section_n"] = 300  # 不动 warmup 也改研究配置哈希与 manifest_hash
    contracts.refresh_hashes(m4)
    assert m4["research_config_hash"] != orig_rhash
    assert manifests.load_manifest(m4)["research_config_hash"] == m4["research_config_hash"]


@pytest.mark.parametrize("bad_key", ["sign", "prototype", "exposure_attribution", "direction", "not_in_run_factors"])
def test_forbidden_keys_anywhere_rejected(tmp_path: Path, bad_key: str) -> None:
    m = make_valid_manifest(tmp_path)
    # 放入 Schema additionalProperties=true 的自由字段深处，确保确实测到递归禁键而非顶层闭合属性拦截
    m["operator_config"]["nested_opts"] = {bad_key: 1}
    contracts.refresh_hashes(m)
    errs = manifests.validate_factor_set_manifest(m)
    assert any("禁用" in e or "禁止" in e or bad_key in e for e in errs), errs
    assert _err_kind(manifests.load_manifest, m) == "manifest_schema_invalid"


def test_approved_default_style_index_and_segment_sha_enforced_with_check_files(tmp_path: Path) -> None:
    # 1) spec 占位外壳：check_files=False 不强制文件类型，check_files=True 必须拒绝
    m = make_valid_manifest(tmp_path)
    spec_style = tmp_path / "spec_style.json"
    spec_style.write_text(json.dumps({"schema": "x_style_snapshot_spec_reference/v1", "note": "placeholder"}), encoding="utf-8")
    m["style_snapshot_ref"] = {"uri": spec_style.name, "sha256": contracts.file_sha256(spec_style)}
    m["approval"]["status"] = "approved_default"
    contracts.refresh_hashes(m)
    assert manifests.validate_factor_set_manifest(m, ref_base_dir=tmp_path, check_files=False) == []
    errs = manifests.validate_factor_set_manifest(m, ref_base_dir=tmp_path, check_files=True)
    assert errs
    assert manifests.load_manifest(m, ref_base_dir=tmp_path, check_files=False)["approval"]["status"] == "approved_default"
    assert _err_kind(
        manifests.load_manifest, m, ref_base_dir=tmp_path, check_files=True
    ) == "approved_default_gate_failed"

    # 2) 真 x_style_payload_index 但分段 SHA 不符：check_files=True 拒绝
    m2 = make_valid_manifest(tmp_path)
    idx = json.loads((tmp_path / m2["style_snapshot_ref"]["uri"]).read_text(encoding="utf-8"))
    idx["segments"][0]["sha256"] = "sha256:" + "0" * 64
    (tmp_path / m2["style_snapshot_ref"]["uri"]).write_text(json.dumps(idx), encoding="utf-8")
    m2["style_snapshot_ref"]["sha256"] = contracts.file_sha256(tmp_path / m2["style_snapshot_ref"]["uri"])
    m2["approval"]["status"] = "approved_default"
    contracts.refresh_hashes(m2)
    assert _err_kind(manifests.load_manifest, m2, ref_base_dir=tmp_path, check_files=True) == "approved_default_gate_failed"


def test_warmup_default_20_and_missing_key_rejected(tmp_path: Path) -> None:
    m = make_valid_manifest(tmp_path)
    assert m["warmup_max_missing_slots"] == 20
    m2 = copy.deepcopy(m)
    del m2["warmup_max_missing_slots"]
    assert _err_kind(manifests.load_manifest, m2) == "manifest_schema_invalid"


def test_holdout_broken_gate_rejects_approved_default(tmp_path: Path) -> None:
    m = make_valid_manifest(tmp_path)
    m["approval"]["status"] = "approved_default"
    contracts.refresh_hashes(m)
    errs = manifests.validate_factor_set_manifest(m, ref_base_dir=tmp_path, holdout_state="broken")
    assert any("Holdout" in e or "holdout" in e for e in errs)
