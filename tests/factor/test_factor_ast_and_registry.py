"""T2 Cycle 1：AST 解析/canonical 序列化、导入归一与 `gtja191_v1` 注册表契约测试。"""
from __future__ import annotations

import ast as py_ast
import copy
import hashlib
from pathlib import Path

import pytest

from qstock_factor import constants, resources
from qstock_factor.domain.ast_parser import (
    ParseError,
    canonical_expr,
    contains_function_call,
    expand_macros,
    has_identifier,
    iter_nodes,
    lookback_slots,
    parse_formula,
)
from qstock_factor.domain.formula_registry import (
    FormulaRegistry,
    RegistryValidationError,
    assert_version_hash_binding,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_191_canonical_roundtrip_and_definition_hash_exact() -> None:
    doc = resources.load_canonical_formulas()
    assert doc["count"] == 191 and len(doc["factors"]) == 191
    for row in doc["factors"]:
        text = row["canonical_string"]
        tree = parse_formula(text)
        assert canonical_expr(tree) == text, row["factor_id"]
        assert parse_formula(canonical_expr(tree)) == tree, f"二次往返 AST 不一致 {row['factor_id']}"
        expected_hash = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
        assert row["definition_hash"] == expected_hash
    payload_defs = {d["factor_id"]: d["definition_hash"] for d in resources.load_formula_set_payload()["factor_definitions"]}
    assert {r["factor_id"]: r["definition_hash"] for r in doc["factors"]} == payload_defs


def test_alias_normalization_and_fullwidth_tokens() -> None:
    tree = parse_formula("ＳＭＥＡＮ(VOL，５) + MA(HGIH,３) + DELAT(CLOSE,２) = １")
    assert canonical_expr(tree) == "SMA(VOLUME, 5, 1) + MEAN(HIGH, 3) + DELTA(CLOSE, 2) == 1"
    tree2 = parse_formula("SMEAN(VOL，5) + MA(HGIH,3) + DELAT(CLOSE,2) = 1")
    assert canonical_expr(tree2) == "SMA(VOLUME, 5, 1) + MEAN(HIGH, 3) + DELTA(CLOSE, 2) == 1"
    assert canonical_expr(parse_formula("A && B = 1 OR C .* D != 0")) == "A & B == 1 || C * D != 0"
    assert canonical_expr(parse_formula("BANCHMARKINDEXCLOSE - BANCHMARKINDEXOPEN + MKE")) == "BENCH_CLOSE - BENCH_OPEN + MKT"


def test_precedence_associativity_and_power_parentheses() -> None:
    expected = {
        "A ^ B ^ C": "A ^ B ^ C",
        "(A ^ B) ^ C": "(A ^ B) ^ C",
        "-1 ^ 2": "-1 ^ 2",
        "(-1) ^ 2": "(-1) ^ 2",
        "-2 ^ -3": "-2 ^ (-3)",
        "A * -B": "A * -B",
        "-(A + B)": "-(A + B)",
        "C > 0 ? B : C > 0 ? D : E": "C > 0 ? B : C > 0 ? D : E",
        "(A > 0) > 0": "A > 0 > 0",
        "A - (B - C)": "A - (B - C)",
        "A / B / C": "A / B / C",
        "A + B * C ^ 2": "A + B * C ^ 2",
        "(A + B) * C": "(A + B) * C",
        "A || B & C == D < E": "A || B & C == D < E",
    }
    for src, want in expected.items():
        got = canonical_expr(parse_formula(src))
        assert got == want, f"{src} -> {got} != {want}"
        assert canonical_expr(parse_formula(got)) == want


def test_import_overload_normalization_explicit() -> None:
    from qstock_factor.domain.ast_parser import normalize_import_expr

    assert canonical_expr(normalize_import_expr("MAX(CLOSE, 5)")) == "TSMAX(CLOSE, 5)"
    assert canonical_expr(normalize_import_expr("MIN(CLOSE, 3)")) == "TSMIN(CLOSE, 3)"
    # MAX(x,0)/MAX(0,x) 是逐元素二元极值，不转滚动窗口
    assert canonical_expr(normalize_import_expr("MAX(CLOSE, 0)")) == "MAX(CLOSE, 0)"
    assert canonical_expr(normalize_import_expr("MAX(0, CLOSE)")) == "MAX(0, CLOSE)"
    assert canonical_expr(normalize_import_expr("SUMAC(CLOSE, 10)")) == "SUM(CLOSE, 10)"
    assert canonical_expr(normalize_import_expr("SUMAC(CLOSE)", default_window=48)) == "SUM(CLOSE, 48)"
    with pytest.raises(ParseError):
        normalize_import_expr("SUMAC(CLOSE)")
    assert canonical_expr(normalize_import_expr("REGBETA(CLOSE, SEQUENCE(6))")) == "REGBETA(CLOSE, SEQUENCE(6), 6)"


def test_macro_expansion_and_ast_scans() -> None:
    tree = parse_formula("TR + DELAY(CLOSE, 2)")
    macros = resources.load_formula_set_payload()["macro_definitions"]
    expanded = expand_macros(tree, macros)
    assert has_identifier(tree, "TR") and not has_identifier(expanded, "TR")
    assert "HIGH" in canonical_expr(expanded)
    # 精确函数节点扫描：DELAY 不得误配为 DELTA
    only_delay = parse_formula("DELAY(DELAY(CLOSE, 1), 2)")
    assert not contains_function_call(only_delay, "DELTA")
    has_d = parse_formula("DELTA(CLOSE, DELAY(CLOSE, 1))")
    assert contains_function_call(has_d, "DELTA")
    assert list(iter_nodes(parse_formula("A + B"))) != []


def test_registry_191_hashes_delta_and_special_factor_sets() -> None:
    reg = FormulaRegistry()
    assert len(reg) == 191
    assert reg.factor_ids == tuple(f"Alpha{i}" for i in range(1, 192))
    nums = set(reg.delta_factor_nums)
    assert nums == set(constants.DELTA_FACTOR_NUMS)
    assert len(nums) == 27
    # 确认 191 里用字符串简单匹配 "DELTA" 会得到别的集合（验证非子串误扫在测试意义上成立）
    assert reg.self_factor_nums == frozenset({143})
    assert reg.filter_factor_nums == frozenset({149})
    bench_nums = {
        f.num for f in reg if has_identifier(f.ast, "BENCH_CLOSE") or has_identifier(f.ast, "BENCH_OPEN")
    }
    assert bench_nums <= {75, 149, 181, 182}
    ff_nums = {
        f.num for f in reg if has_identifier(f.ast, "MKT") or has_identifier(f.ast, "SMB") or has_identifier(f.ast, "HML")
    }
    assert ff_nums == {30}
    # 关键结构回看窗数值（§3.5）
    assert lookback_slots(reg.by_num(149).ast) == 252
    assert lookback_slots(reg.by_num(25).ast) == 249
    assert lookback_slots(reg.by_num(33).ast) == 239
    assert lookback_slots(reg.by_num(39).ast) == 239
    assert lookback_slots(reg.by_num(26).ast) == 234
    assert lookback_slots(reg.by_num(92).ast) == 209
    assert max(lookback_slots(f.ast) for f in reg) == 252


def test_registry_rejects_tampered_hashes_and_version_conflicts() -> None:
    canon = resources.load_canonical_formulas()
    payload = resources.load_formula_set_payload()

    bad_canon = copy.deepcopy(canon)
    bad_canon["factors"][0]["canonical_string"] = bad_canon["factors"][0]["canonical_string"] + " + 1"
    with pytest.raises(RegistryValidationError):
        FormulaRegistry(canonical_doc=bad_canon, payload=payload)

    bad_def_hash = copy.deepcopy(canon)
    bad_def_hash["factors"][3]["definition_hash"] = "sha256:" + "0" * 64
    with pytest.raises(RegistryValidationError):
        FormulaRegistry(canonical_doc=bad_def_hash, payload=payload)

    bad_payload = copy.deepcopy(payload)
    bad_payload["builtin_series"]["VWAP"]["note"] = "tampered"
    with pytest.raises(RegistryValidationError):
        FormulaRegistry(canonical_doc=canon, payload=bad_payload)

    known = {constants.FORMULA_VERSION: constants.GTJA191_FORMULA_SET_HASH}
    assert_version_hash_binding(known, constants.FORMULA_VERSION, constants.GTJA191_FORMULA_SET_HASH)
    with pytest.raises(RegistryValidationError):
        assert_version_hash_binding(known, constants.FORMULA_VERSION, "sha256:" + "0" * 64)


def test_no_eval_exec_or_pg_network_in_domain_sources() -> None:
    domain_dir = REPO_ROOT / "src" / "qstock_factor" / "domain"
    files = sorted(domain_dir.glob("*.py"))
    assert files
    forbidden_calls = {"eval", "exec"}
    forbidden_imports = {"psycopg2", "urllib.request", "requests", "httpx", "socket", "qstock_cli", "qstock_mcp"}
    for path in files:
        tree = py_ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in py_ast.walk(tree):
            if isinstance(node, py_ast.Call) and isinstance(node.func, py_ast.Name):
                assert node.func.id not in forbidden_calls, f"{path.name} 禁用 {node.func.id}"
            if isinstance(node, py_ast.Import):
                for alias in node.names:
                    assert alias.name not in forbidden_imports, f"{path.name} 禁用 import {alias.name}"
            if isinstance(node, py_ast.ImportFrom) and node.module and node.level == 0:
                assert node.module not in forbidden_imports
                assert node.module.split(".")[0] not in {"psycopg2", "qstock_cli", "qstock_mcp"}
