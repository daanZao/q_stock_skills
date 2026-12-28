"""T1 包骨架、包资源加载与同步文档的契约测试（纯离线、零 PG、零网络）。"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

from qstock_factor import constants, resources
from tests.support.factor_fixtures import NEW_FACTOR_CONTEXT_TERMS

REPO_ROOT = Path(__file__).resolve().parents[2]

EXPECTED_SCHEMA_FILENAMES = {
    "factor-set-manifest-v1.schema.json",
    "factor-research-report-v2.schema.json",
    "strategy-params-v1.schema.json",
    "local-screen-abs-ir-gate-snapshot-v1.schema.json",
}
EXPECTED_FROZEN_FILENAMES = {
    "gtja191_v1_canonical_formulas.json",
    "gtja191_v1_formula_set_payload.json",
    "gtja191_v1_frozen_config.json",
}


def test_factor_suite_runner_lock_is_not_acquired(_single_test_runner: str) -> None:
    assert _single_test_runner == "factor_suite_no_pg_runner_lock"


def test_factor_conftest_uses_fixed_date_constants(factor_fixed_dates: dict[str, str]) -> None:
    assert factor_fixed_dates == {
        "trade_date": "2012-01-04",
        "reference_date": "2026-12-27",
        "now_iso": "2026-12-27T00:00:00+08:00",
    }


def test_packaged_schemas_and_frozen_jsons_are_loadable_via_importlib_resources() -> None:
    schema_kinds = ("manifest", "strategy_params", "gate_snapshot", "metrics")
    for kind in schema_kinds:
        schema = resources.load_schema(kind)
        assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        Draft202012Validator.check_schema(schema)

    listed = sorted(
        entry.name
        for entry in resources.data_dir_files()
        if entry.is_file() and entry.name.endswith(".json")
    )
    assert set(listed) == EXPECTED_SCHEMA_FILENAMES | EXPECTED_FROZEN_FILENAMES

    frozen_cfg = resources.load_frozen_config()
    assert frozen_cfg["formula_set_hash"] == constants.GTJA191_FORMULA_SET_HASH
    payload = resources.load_formula_set_payload()
    assert constants.canonical_sha256(payload) == constants.GTJA191_FORMULA_SET_HASH
    formulas = resources.load_canonical_formulas()
    assert formulas["count"] == 191 and len(formulas["factors"]) == 191


def test_package_data_loading_does_not_depend_on_working_directory(tmp_path: Path) -> None:
    """从非仓库 cwd 启动干净子进程，经包资源接口读 JSON 而非工作区路径。"""
    src_dir = str(REPO_ROOT / "src")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [src_dir, env.get("PYTHONPATH", "")]))
    code = (
        "from qstock_factor import resources\n"
        "assert resources.load_frozen_config()['formula_set_hash'] == "
        f"'{constants.GTJA191_FORMULA_SET_HASH}'\n"
        "assert resources.load_canonical_formulas()['count'] == 191\n"
        "print('ok')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"


def test_pyproject_factor_extra_and_three_console_scripts() -> None:
    import tomllib

    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["scripts"] == {
        "qstock-mcp": "qstock_mcp.server:main",
        "qstock-scheduler": "qstock_cli.scheduler:main",
        "qstock-factor": "qstock_factor.cli:main",
    }
    extra = project["optional-dependencies"]["factor"]
    for dep in ("numpy", "scipy", "polars", "pyarrow", "jsonschema"):
        assert any(item.startswith(dep) for item in extra), f"factor extra 缺 {dep}"


def _context_blocks(text: str) -> dict[str, str]:
    import re

    matches = list(re.finditer(r"(?m)^\*\*([^*]+)\*\*:\n", text))
    blocks: dict[str, str] = {}
    for idx, m in enumerate(matches):
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        blocks[m.group(1)] = text[m.start():end]
    return blocks


def test_context_has_no_duplicate_terms_and_new_terms_have_avoid_lines() -> None:
    import re

    text = (REPO_ROOT / "CONTEXT.md").read_text(encoding="utf-8")
    headings = re.findall(r"(?m)^\*\*([^*]+)\*\*:", text)
    assert len(headings) == len(set(headings)), "CONTEXT.md 存在重复词条标题"
    assert len(NEW_FACTOR_CONTEXT_TERMS) == 54
    blocks = _context_blocks(text)
    for term in NEW_FACTOR_CONTEXT_TERMS:
        assert term in blocks, f"缺蓝本新增词条：{term}"
        assert "_Avoid_" in blocks[term], f"{term} 缺 _Avoid_"
    # 原位修订的「方法论 skill」仍存在且全文件词条数不少于原 129 + 新增 54。
    assert "方法论 skill" in blocks
    assert len(headings) >= 183


def test_adrs_0040_to_0047_reference_459_and_pass_adr_baseline_rules() -> None:
    import re

    for num in range(40, 48):
        paths = list((REPO_ROOT / "docs" / "adr").glob(f"{num:04d}-*.md"))
        assert len(paths) == 1, f"ADR {num} 数量异常: {paths}"
        text = paths[0].read_text(encoding="utf-8")
        lines = text.splitlines()
        assert lines[2] == "Status: Accepted" and lines[3] == "Baseline: 0.1.0rc1"
        assert "Spec: #459" in text
        for section in ("## Context", "## Decision", "## Consequences"):
            assert section in lines
        assert not re.search(
            r"^#{2,6} .*(?:修订|补记|时点说明|当前事实|交付流水|执行证据)",
            text,
            re.MULTILINE,
        )
        assert not re.search(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])", text)
        assert "## Evidence" not in lines


def test_kg_and_db_dictionary_state_factor_domain_skeleton_and_zero_pg() -> None:
    kg = (REPO_ROOT / "docs" / "knowledge-graph.md").read_text(encoding="utf-8")
    assert "src/qstock_factor" in kg
    assert "Spec #459" in kg or "#459" in kg
    # 诚实状态：实体清单章节明确骨架已落地、CLI 与算法未交付，不把 qstock-factor 写成已上线。
    assert "### 独立因子域（src/qstock_factor" in kg
    factor_section_start = kg.index("### 独立因子域（src/qstock_factor")
    factor_slice = kg[factor_section_start : factor_section_start + 6000]
    assert "骨架" in factor_slice
    assert "未交付" in factor_slice or "尚未交付" in factor_slice
    assert "六个套件" not in kg
    assert "七个套件" in kg or "7 个套件" in kg

    db_dict = (REPO_ROOT / "docs" / "database-dictionary.md").read_text(encoding="utf-8")
    assert "qstock_factor" in db_dict and "<store_root>" in db_dict
    assert "不写入 PG 业务表" in db_dict or "不写 PG 业务表" in db_dict


def test_input_snapshot_contract_doc_covers_shared_fields_and_hash_rules() -> None:
    doc = (REPO_ROOT / "docs" / "factor-input-snapshot-contract.md").read_text(encoding="utf-8")
    required_tokens = [
        "factor_input_snapshot_manifest/v1",
        "snapshot_version",
        "files",
        "row_counts",
        "date_start",
        "date_end",
        "universe_rule_version",
        "universe_codes_sha256",
        "price_scale_policy_version",
        "input_base_400_v1",
        "price_common_anchor_date",
        "m_t_source",
        "m_common_sha256",
        "version_observation_mode",
        "restatement_bias",
        "report_type_priority",
        "panel_source_mix",
        "partial_test_mode",
        "universe_includes_delisted",
        "delisted_staging_ref",
        "coverage_gaps",
        "input_data_version",
        "created_at",
        "allow_nan=False",
        "x_style_payload_index/v1",
        "factor_run_manifest/v1",
        "factor_value_snapshot_manifest/v1",
    ]
    missing = [token for token in required_tokens if token not in doc]
    assert not missing, f"输入快照契约文档缺关键字段/规则：{missing}"
