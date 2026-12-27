"""Offline contract validator for the #409 Factor System Spec blueprint.

Validates JSON Schema Draft 2020-12 plus cross-field invariants and canonical hashes
defined by #402/#404/#405/#406/#408/#456 and their binding cross-ticket amendments.
Pure offline stdlib + jsonschema; never connects to PG or any network.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from itertools import pairwise
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

HERE = Path(__file__).resolve().parent
SCHEMA_DIR = HERE.parent / "specs" / "schemas"
FROZEN_CONFIG_PATH = HERE.parent / "specs" / "gtja191_v1_frozen_config.json"

INDUSTRY_39 = [
    "110000", "210000", "220000", "230000", "240000", "250000", "260000", "270000", "280000",
    "310000", "320000", "330000", "340000", "350000", "360000", "370000",
    "410000", "420000", "430000", "440000", "450000", "460000", "470000", "480000", "490000",
    "510000", "610000", "620000", "630000", "640000", "650000",
    "710000", "720000", "730000", "740000", "750000", "760000", "770000", "UNKNOWN",
]
STYLE_9 = [
    "Beta", "Momentum", "Size", "Earnings_Yield", "Volatility", "Growth", "Value", "Leverage", "Liquidity",
]
GTJA191_FORMULA_SET_HASH = "sha256:9c7ff72b8d09c61914092e32750ae2f732138dbcc35fbf0cd5519a8b9eae9682"
FROZEN_OPERATOR_CONFIG_CANONICAL_SHA256 = "5e09a2e259a079c1ca46f706137a284ab25785dca06ca5c2b5fc818ba60859f4"
FROZEN_RECURSION_CONFIG_CANONICAL_SHA256 = "31e34be6ad888ac83c7c4696d7193b7169a5292a782365960043755a18128b70"

RESEARCH_CONFIG_KEYS = [
    "residual_scale_mode", "winsorize_mean_3sd", "min_cross_section_n",
    "min_joint_residual_df", "factor_return_lookback_T", "warmup_max_missing_slots",
    "execution_lag_open_bars", "holding_bars", "rebalance_phase_anchor_date",
    "industry_columns", "risk_model_version", "style_columns",
]
FORBIDDEN_MANIFEST_KEYS = {"sign", "direction", "direction_multiplier", "direction_overrides"}
TEMPORARY_EXCLUSION_REASONS = {"ff_staging_not_ready", "blocked_on_external_input", "prototype_missing_input"}
SCHEMA_FILES = {
    "manifest": "factor-set-manifest-v1.schema.json",
    "strategy_params": "strategy-params-v1.schema.json",
    "gate_snapshot": "local-screen-abs-ir-gate-snapshot-v1.schema.json",
    "metrics": "factor-research-report-v2.schema.json",
}


def canonical_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def canonical_sha256_hex(obj: Any) -> str:
    return hashlib.sha256(canonical_bytes(obj)).hexdigest()


def canonical_sha256(obj: Any) -> str:
    return "sha256:" + canonical_sha256_hex(obj)


def file_sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()


def factor_num(factor_id: str) -> int:
    return int(str(factor_id)[5:])


def load_schema(kind: str) -> dict:
    return json.loads((SCHEMA_DIR / SCHEMA_FILES[kind]).read_text(encoding="utf-8"))


def check_all_schemas() -> None:
    for kind in SCHEMA_FILES:
        Draft202012Validator.check_schema(load_schema(kind))


def _schema_errors(kind: str, obj: Any) -> list[str]:
    v = Draft202012Validator(load_schema(kind))
    out = []
    for e in sorted(v.iter_errors(obj), key=lambda e: list(e.absolute_path)):
        loc = ".".join(str(p) for p in e.absolute_path) or "<root>"
        out.append(f"schema[{loc}] ({e.validator}): {e.message}")
    return out


def _non_finite_paths(obj: Any, path: str = "") -> list[str]:
    bad: list[str] = []
    if isinstance(obj, float) and not math.isfinite(obj):
        bad.append(path or "<root>")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            bad.extend(_non_finite_paths(v, f"{path}.{k}" if path else str(k)))
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            bad.extend(_non_finite_paths(v, f"{path}[{i}]"))
    return bad


def _has_key_recursive(obj: Any, key: str) -> bool:
    if isinstance(obj, dict):
        return key in obj or any(_has_key_recursive(v, key) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_key_recursive(v, key) for v in obj)
    return False


def _find_forbidden_keys(obj: Any, path: str = "") -> list[str]:
    hits: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            here = f"{path}.{k}" if path else str(k)
            if k in FORBIDDEN_MANIFEST_KEYS:
                hits.append(here)
            hits.extend(_find_forbidden_keys(v, here))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            hits.extend(_find_forbidden_keys(v, f"{path}[{i}]"))
    return hits


def _frozen_config() -> dict:
    doc = json.loads(FROZEN_CONFIG_PATH.read_text(encoding="utf-8"))
    assert canonical_sha256_hex(doc["operator_config"]) == FROZEN_OPERATOR_CONFIG_CANONICAL_SHA256
    assert canonical_sha256_hex(doc["recursion_config"]) == FROZEN_RECURSION_CONFIG_CANONICAL_SHA256
    assert doc["formula_set_hash"] == GTJA191_FORMULA_SET_HASH
    return doc


def frozen_operator_config_for_test() -> dict:
    return copy.deepcopy(_frozen_config()["operator_config"])


def frozen_recursion_config_for_test() -> dict:
    return copy.deepcopy(_frozen_config()["recursion_config"])


def compute_research_config_hash(m: dict) -> str:
    payload = {}
    for k in RESEARCH_CONFIG_KEYS:
        if k == "winsorize_mean_3sd":
            if "residual_scale_mode" not in m:
                raise KeyError("residual_scale_mode")
            payload[k] = m["residual_scale_mode"] == "spec_recommended_zresid"
        else:
            if k not in m:
                raise KeyError(k)
            payload[k] = m[k]
    return canonical_sha256(payload)


def compute_manifest_hash(m: dict) -> str:
    h = copy.deepcopy({k: v for k, v in m.items() if k not in ("approval", "manifest_hash")})
    h["factor_ids"] = sorted(h["factor_ids"], key=factor_num)
    return canonical_sha256(h)


def refresh_hashes(m: dict) -> None:
    m["factor_ids"] = sorted(m["factor_ids"], key=factor_num)
    m["research_config_hash"] = compute_research_config_hash(m)
    m["manifest_hash"] = compute_manifest_hash(m)


def migrate_manifest_add_warmup(m: dict, warmup_max_missing_slots: int = 20) -> dict:
    """Add #408's required warmup_max_missing_slots field and recompute both hashes."""
    out = copy.deepcopy(m)
    out["warmup_max_missing_slots"] = int(warmup_max_missing_slots)
    refresh_hashes(out)
    return out


def _resolve_ref(base: Path | None, uri: str) -> Path | None:
    p = Path(uri)
    if p.is_absolute():
        return p
    if base is None:
        return None
    return base / p


def validate_manifest(m: Any, *, ref_base_dir: Path | None = None, check_files: bool = False) -> list[str]:
    errs = _schema_errors("manifest", m)
    if not isinstance(m, dict):
        return errs
    errs.extend(f"non_finite_value[{p}]" for p in _non_finite_paths(m))
    for p in _find_forbidden_keys(m):
        errs.append(f"禁用方向字段（禁 sign/direction 等）: {p}")

    fids = m.get("factor_ids")
    excl = m.get("excluded_factors")
    sel = m.get("selection") if isinstance(m.get("selection"), dict) else {}
    approval = m.get("approval") if isinstance(m.get("approval"), dict) else {}

    if isinstance(fids, list) and all(isinstance(x, str) and x.startswith("Alpha") and x[5:].isdigit() for x in fids):
        if fids != sorted(fids, key=factor_num):
            errs.append("factor_ids 必须按因子数字编号升序规范化")
        if len(set(fids)) != len(fids):
            errs.append("factor_ids 存在重复元素")
        all_ids = {f"Alpha{i}" for i in range(1, 192)}
        if not set(fids) <= all_ids:
            errs.append("factor_ids 含 1..191 之外的因子")
    if isinstance(fids, list) and isinstance(excl, list):
        overlap = set(fids) & set(excl)
        if overlap:
            errs.append(f"factor_ids 与 excluded_factors 交集非空: {sorted(overlap)[:5]}")
        reason = m.get("exclusion_reason")
        if excl and (not isinstance(reason, str) or not reason.strip()):
            errs.append("excluded_factors 非空时 exclusion_reason 必须非空")
        if not excl and reason is not None:
            errs.append("excluded_factors 为空时 exclusion_reason 应为 null")

    # report191 identity invariant (exact set check beyond min/maxItems).
    if m.get("factor_set_id") == "report191" and isinstance(fids, list):
        if fids != [f"Alpha{i}" for i in range(1, 192)] or m.get("excluded_factors") != [] or m.get("exclusion_reason") is not None:
            errs.append("report191 必须恰为 191 因子全集且 excluded_factors=[] / exclusion_reason=null")
        if sel.get("selection_source") != "report191" or sel.get("screening_window") is not None:
            errs.append("report191 的 selection.selection_source 必须 report191 且 screening_window 为 null")

    if m.get("universe_includes_delisted") is True and m.get("delisted_staging_ref") is None:
        errs.append("universe_includes_delisted=true 时 delisted_staging_ref 必填非 null")
    if m.get("universe_includes_delisted") is False and m.get("delisted_staging_ref") is not None:
        errs.append("universe_includes_delisted=false 时 delisted_staging_ref 应为 null")

    op_cfg = m.get("operator_config")
    if isinstance(op_cfg, dict):
        f_cfg = op_cfg.get("FILTER") if isinstance(op_cfg.get("FILTER"), dict) else {}
        if m.get("filter_history_start") != f_cfg.get("history_start"):
            errs.append("filter_history_start 必须等于 operator_config.FILTER.history_start")
        if m.get("formula_version") == "gtja191_v1":
            frozen = _frozen_config()
            if op_cfg != frozen["operator_config"]:
                errs.append("operator_config 与 gtja191_v1 冻结配置不一致")
            if m.get("formula_set_hash") != GTJA191_FORMULA_SET_HASH:
                errs.append("formula_set_hash 与 gtja191_v1 冻结哈希不一致")
            if m.get("op_semantics_version") != "ops_v1":
                errs.append("op_semantics_version 必须为 ops_v1")
            if m.get("recursion") != frozen["recursion_config"]:
                errs.append("recursion 与 gtja191_v1 冻结 recursion_config 不一致")

    # Hash recomputation.
    try:
        if "warmup_max_missing_slots" not in m:
            errs.append("research_config_hash 无法按最终 v1 载荷重算：缺少 warmup_max_missing_slots")
        else:
            rc = compute_research_config_hash(m)
            if m.get("research_config_hash") != rc:
                errs.append(f"research_config_hash 不匹配（重算 {rc}）")
    except (KeyError, TypeError, ValueError) as exc:
        errs.append(f"research_config_hash 重算失败: {exc}")
    try:
        mh = compute_manifest_hash(m)
        if m.get("manifest_hash") != mh:
            errs.append(f"manifest_hash 不匹配（重算 {mh}）")
    except (KeyError, TypeError, ValueError) as exc:
        errs.append(f"manifest_hash 重算失败: {exc}")

    # Window and Holdout guards.
    sw = sel.get("screening_window")
    if isinstance(sw, dict):
        start, end = sw.get("start"), sw.get("end")
        if not (isinstance(start, str) and isinstance(end, str) and start <= end):
            errs.append("selection.screening_window start/end 非法")
        else:
            if start < "2012-01-04" or end > "2021-12-31":
                errs.append("selection.screening_window 越界：须在 [2012-01-04, 2021-12-31] 且严禁触及 Holdout (>=2022-01-04)")
        if sel.get("selection_source") == "report191":
            errs.append("非 report191 筛选集语义冲突：selection_source=report191 时 screening_window 应为 null")
    if sel.get("selection_source") == "local_screened" and not sel.get("selection_rule_version"):
        errs.append("selection_source=local_screened 时 selection_rule_version 必填非空")

    gref = m.get("gate_metrics_snapshot_ref")
    if isinstance(gref, dict):
        if gref.get("excluded_holdout") is not True:
            errs.append("gate_metrics_snapshot_ref.excluded_holdout 必须恒为 true")
        ew = gref.get("evaluated_window")
        if isinstance(ew, dict) and (not isinstance(ew.get("end"), str) or ew["end"] > "2021-12-31"):
            errs.append("gate_metrics_snapshot_ref.evaluated_window.end 不得晚于 2021-12-31")

    if approval.get("status") == "approved_default":
        if m.get("external_input_status") != "ready":
            errs.append("approved_default 要求 external_input_status == ready")
        if not isinstance(gref, dict):
            errs.append("approved_default 要求 gate_metrics_snapshot_ref 非空")
        if excl and m.get("exclusion_reason") in TEMPORARY_EXCLUSION_REASONS:
            errs.append("临时外源不可用原因导致的 excluded_factors 子集不得 approved_default")

    # Optional file reference verification.
    if check_files:
        for label, ref in (
            ("style_snapshot_ref", m.get("style_snapshot_ref")),
            ("gate_metrics_snapshot_ref", gref),
            ("delisted_staging_ref", m.get("delisted_staging_ref")),
        ):
            if not isinstance(ref, dict):
                continue
            rp = _resolve_ref(ref_base_dir, str(ref.get("uri", "")))
            if rp is None or not rp.is_file():
                errs.append(f"{label} 文件不存在或不可定位: {ref.get('uri')}")
                continue
            actual = file_sha256(rp)
            if actual != ref.get("sha256"):
                errs.append(f"{label} 文件 SHA256 不匹配: {actual} != {ref.get('sha256')}")
                continue
            if label == "style_snapshot_ref" and approval.get("status") == "approved_default":
                try:
                    doc = json.loads(rp.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    errs.append(f"style_snapshot_ref 索引 JSON 不可读: {exc}")
                    doc = {}
                if not isinstance(doc, dict) or doc.get("schema") != "x_style_payload_index/v1":
                    errs.append("approved_default 的 style_snapshot_ref 必须指向已物化载荷索引 (schema=x_style_payload_index/v1)，不能是规格占位引用")
                else:
                    for seg in doc.get("segments", []):
                        sp = _resolve_ref(rp.parent, str(seg.get("path", "")))
                        if sp is None or not sp.is_file() or file_sha256(sp) != seg.get("sha256"):
                            errs.append(f"style_snapshot_ref 分段载荷缺失或 SHA256 不符: {seg.get('path')}")

    return errs


def default_local_screen_rule_parameters() -> dict:
    preview_like = {
        "selection_rule_version": "local_screen_abs_ir_v1",
        "screening_window": {"start": "2012-01-04", "end": "2017-04-28"},
        "horizon_d": 2,
        "return_price_basis": "next_open_to_next_open",
        "residual_scale_mode": "spec_recommended_zresid",
        "winsorize_mean_3sd": True,
        "ir_field": "factor_ir_report",
        "ir_threshold_abs": 1.2,
        "ir_pre_filter_rule": "abs(factor_ir_report(d=2)) >= 1.2",
        "ir_sign_rule": "two_sided_abs_ir_no_sign_multiplier_in_manifest",
        "correlation_series": "single_factor_residual_slope_f_k",
        "correlation_method": "pearson",
        "correlation_window": "same_as_screening_window_dev_repro",
        "redundancy_rule": "abs_corr",
        "xi": 0.5,
        "dedup_keep_rule": "keep candidate iff max_abs_corr_with_all_already_selected < xi (strict <)",
        "priority_order": "abs(factor_ir_report(d=2)) descending, tie-break factor numeric id ascending",
        "min_cross_section_n": 250,
        "min_joint_residual_df": 100,
        "min_pair_overlap_days": 120,
        "insufficient_overlap_pair_rule": "pairs with n_overlap < min_pair_overlap_days or undefined corr never trigger redundancy exclusion (0 such pairs in dev_repro d=2)",
        "inference_reference_policy": {
            "hard_gates": "only ir_pre_filter_rule and dedup_keep_rule; no HAC bandwidth t or p threshold is ever a hard veto gate",
            "hac_primary": "t_hac_nw / p_hac_nw with pre-registered L = max(d-1, floor(4*(N_eff/100)^(2/9)))",
            "hac_secondary": "t_hac_lag_dminus1 / p_hac_lag_dminus1 (L = d-1) parallel sensitivity only",
            "nonoverlap_columns": "nonoverlap_t_median / nonoverlap_t_min / nonoverlap_t_max; cross-phase direction consistency reads min for positive-IR factors and max for negative-IR factors",
            "bh_fdr": "bh_qvalue_within_d primary reference and bh_qvalue_global secondary reference; reference markers only (not used by local_screen_abs_ir_v1 gate)",
        },
    }
    return preview_like


def validate_gate_snapshot(g: Any) -> list[str]:
    errs = _schema_errors("gate_snapshot", g)
    if not isinstance(g, dict):
        return errs
    errs.extend(f"non_finite_value[{p}]" for p in _non_finite_paths(g))
    details = g.get("per_factor_detail")
    if not isinstance(details, list) or len(details) != 191:
        return errs + ["per_factor_detail 必须恰含 191 行"]

    nums = [d.get("factor_num") for d in details if isinstance(d, dict)]
    if sorted(n for n in nums if isinstance(n, int)) != list(range(1, 192)):
        errs.append("per_factor_detail factor_num 必须恰覆盖 1..191")
    for d in details:
        if isinstance(d, dict) and isinstance(d.get("factor_num"), int) and d.get("factor_id") != f"Alpha{d['factor_num']}":
            errs.append(f"factor_id 与 factor_num 不一致: {d.get('factor_id')} vs {d.get('factor_num')}")

    selected_ids = {d["factor_id"] for d in details if isinstance(d, dict) and d.get("selected") is True}
    stage_counts = {"ir_abs_threshold": 0, "abs_corr_greedy_dedup": 0, None: 0}
    p_nonnull = 0
    m_test_seen = set()
    rule_params = default_local_screen_rule_parameters()
    ir_thr = rule_params["ir_threshold_abs"]
    xi = rule_params["xi"]
    for d in details:
        if not isinstance(d, dict):
            continue
        stage = d.get("exclusion_stage")
        stage_counts[stage] = stage_counts.get(stage, 0) + 1
        dev = d.get("dev") if isinstance(d.get("dev"), dict) else {}
        ir = dev.get("ir_report")
        pval = dev.get("p_hac_nw")
        if isinstance(pval, (int, float)):
            p_nonnull += 1
        m_test_seen.add(dev.get("m_test_within_d"))
        blockers = d.get("blocking_factor_ids") if isinstance(d.get("blocking_factor_ids"), list) else []

        if d.get("selected") is True:
            if stage is not None or blockers:
                errs.append(f"{d.get('factor_id')} 入选行 exclusion_stage/blocking_factor_ids 必须为空")
            if not isinstance(ir, (int, float)) or abs(ir) < ir_thr:
                errs.append(f"{d.get('factor_id')} 入选行 |ir_report| 必须 >= {ir_thr}")
            mc = d.get("max_abs_corr_with_final_selected")
            if mc is not None and mc >= xi:
                errs.append(f"{d.get('factor_id')} 入选行 max_abs_corr_with_final_selected 必须 < 0.5")
        elif stage == "ir_abs_threshold":
            if blockers:
                errs.append(f"{d.get('factor_id')} IR 初筛剔除行 blocking_factor_ids 应为空")
            if ir is not None and abs(ir) >= 1.2:
                errs.append(f"{d.get('factor_id')} 标为 IR 初筛剔除但 |ir_report| >= 1.2")
        elif stage == "abs_corr_greedy_dedup":
            if ir is None or abs(ir) < 1.2:
                errs.append(f"{d.get('factor_id')} 相关去重剔除但 |ir_report| < 1.2")
            if not blockers or not set(blockers) <= selected_ids:
                errs.append(f"{d.get('factor_id')} 相关去重剔除行 blocking_factor_ids 必须非空且全为最终入选因子")
        else:
            errs.append(f"{d.get('factor_id')} 未入选但 exclusion_stage 非法: {stage}")

    c = g.get("counts") if isinstance(g.get("counts"), dict) else {}
    if c.get("total_factors") != 191:
        errs.append("counts.total_factors 必须为 191")
    if c.get("excluded_by_ir_threshold") != stage_counts.get("ir_abs_threshold"):
        errs.append("counts.excluded_by_ir_threshold 与明细计数不一致")
    if c.get("excluded_by_corr_dedup") != stage_counts.get("abs_corr_greedy_dedup"):
        errs.append("counts.excluded_by_corr_dedup 与明细计数不一致")
    if c.get("selected") != len(selected_ids) or stage_counts.get(None) != len(selected_ids):
        errs.append("counts.selected 与明细入选数不一致")
    if isinstance(c.get("selected"), int) and isinstance(c.get("excluded_by_corr_dedup"), int) and c.get("pre_filter_ir_pass") != c["selected"] + c["excluded_by_corr_dedup"]:
        errs.append("counts.pre_filter_ir_pass 必须等于 selected + excluded_by_corr_dedup")
    if m_test_seen != {p_nonnull}:
        errs.append(f"m_test_within_d 须全表一致且等于非 null p_hac_nw 计数 ({p_nonnull})，实见 {m_test_seen}")

    by_factor = {d["factor_id"]: d for d in details if isinstance(d, dict) and "factor_id" in d}
    try:
        expected_prio = sorted(
            selected_ids,
            key=lambda fid: (-abs(by_factor[fid]["dev"]["ir_report"]), factor_num(fid)),
        )
        expected_canon = sorted(selected_ids, key=factor_num)
        if g.get("selected_factor_ids_by_ir_priority") != expected_prio:
            errs.append("selected_factor_ids_by_ir_priority 与 |IR| 降序 / 编号升序优先级不一致")
        if g.get("selected_factor_ids_canonical") != expected_canon:
            errs.append("selected_factor_ids_canonical 与数字编号升序排序不一致")
    except (KeyError, TypeError) as exc:
        errs.append(f"优先级列表校验失败: {exc}")

    sw, ew = g.get("screening_window"), g.get("evaluated_window")
    rp = g.get("rule_parameters") if isinstance(g.get("rule_parameters"), dict) else {}
    if sw != ew or (isinstance(rp.get("screening_window"), dict) and sw != rp["screening_window"]):
        errs.append("screening_window / evaluated_window / rule_parameters.screening_window 三者必须一致")
    if isinstance(sw, dict) and (sw.get("start") != "2012-01-04" or sw.get("end") != "2017-04-28"):
        errs.append("local_screen_abs_ir_v1 的筛选窗口固定为 2012-01-04..2017-04-28")

    guard = g.get("holdout_boundary_guard") if isinstance(g.get("holdout_boundary_guard"), dict) else {}
    if guard.get("holdout_start") != "2022-01-04":
        errs.append("holdout_boundary_guard.holdout_start 必须为 2022-01-04")
    if guard.get("max_realized_end_trade_date_used", "9999") >= "2022-01-04":
        errs.append("max_realized_end_trade_date_used 触及或越过 Holdout 起点 2022-01-04")
    if isinstance(sw, dict) and isinstance(guard.get("max_exposure_date"), str) and guard["max_exposure_date"] > sw.get("end", ""):
        errs.append("max_exposure_date 超出筛选窗口末日")

    osv = g.get("selection_out_of_sample_validation") if isinstance(g.get("selection_out_of_sample_validation"), dict) else {}
    osv_w = osv.get("window") if isinstance(osv.get("window"), dict) else {}
    if osv_w.get("end", "9999") > "2021-12-31" or osv_w.get("start", "0000") < "2017-05-02":
        errs.append("样本外验证展示窗口须落在 selection 窗 [2017-05-02, 2021-12-31] 内")
    if osv.get("n_selected_factors") != len(selected_ids):
        errs.append("selection_out_of_sample_validation.n_selected_factors 与实际入选数不一致")
    return errs


def default_strategy_params() -> dict:
    return {
        "strategy_params_version": "strategy_params_v1",
        "simulation_mode_primary": "tradable_sim",
        "execution_lag_open_bars": 1,
        "holding_bars": 2,
        "rebalance_phase_anchor_date": "2012-01-04",
        "factor_return_lookback_T": 250,
        "warmup_max_missing_slots": 20,
        "min_cross_section_n": 250,
        "min_joint_residual_df": 100,
        "return_price_basis": "next_open_to_next_open",
        "industry_columns": list(INDUSTRY_39),
        "delta_ind": 0.05,
        "delta_style": 0.1,
        "risk_model_version": "cne5_avail_report14_v1",
        "strict_comparison_params": {"delta_ind": 0.0, "delta_style": 0.0},
        "lambda_opt": 0.003,
        "lambda_leg_split": {"lambda_b": 0.0015, "lambda_s": 0.0015},
        "cost_binding_mode": "decoupled",
        "report_tc_grid": [0.003, 0.004, 0.005, 0.006, 0.007, 0.008, 0.009, 0.010],
        "solver_method": "highs",
        "solver_options": {"primal_feasibility_tolerance": 1e-9, "dual_feasibility_tolerance": 1e-9},
        "track_error_in_objective": False,
        "budget_mode": "full_investment_sum_w_eq_1",
        "limit_detection_mode": "exact_raw_limit_price",
        "limit_rule_table_version": "cn_limit_bands_v1",
        "exclude_prev_close_limit_up": False,
        "held_missing_alpha_policy": "zero_neutral_alpha",
        "delisted_residual_recovery_rate": 0.0,
        "commission_rate_buy": 0.0003,
        "commission_rate_sell": 0.0003,
        "min_commission_modeled": False,
        "stamp_tax_sell_schedule": [
            {"end_exclusive": "2023-08-28", "rate": 0.001},
            {"start_inclusive": "2023-08-28", "rate": 0.0005},
        ],
        "slippage_buy": 0.001,
        "slippage_sell": 0.001,
        "fallback_policy": {"mode": "b_lex", "ladder_delta_style": 0.5, "ladder_delta_ind": 0.15},
    }


def strategy_params_hash(p: dict) -> str:
    # allow_nan=False rejects non-finite floats rather than silently dropping keys.
    return canonical_sha256(p)


def validate_strategy_params(p: Any) -> list[str]:
    errs = _schema_errors("strategy_params", p)
    if not isinstance(p, dict):
        return errs
    errs.extend(f"non_finite_value[{q}]" for q in _non_finite_paths(p))
    mode = p.get("simulation_mode_primary")
    binding = p.get("cost_binding_mode")
    if mode == "tradable_sim" and binding != "decoupled":
        errs.append("tradable_sim 必须使用 cost_binding_mode=decoupled（λ_opt 与 c_exec 解耦）")
    if mode == "report_sim" and binding != "bound_tc":
        errs.append("report_sim 对拍必须使用 cost_binding_mode=bound_tc")
    lo = p.get("lambda_opt")
    leg = p.get("lambda_leg_split") if isinstance(p.get("lambda_leg_split"), dict) else {}
    lb, ls = leg.get("lambda_b"), leg.get("lambda_s")
    if isinstance(lo, (int, float)) and isinstance(lb, (int, float)) and isinstance(ls, (int, float)):
        if abs(lb - lo / 2.0) > 1e-15 or abs(ls - lo / 2.0) > 1e-15:
            errs.append("lambda_leg_split 须满足 lambda_b = lambda_s = lambda_opt / 2（保证 λ_opt/2·Σ(b+s) 不双算/少算）")
    sched = p.get("stamp_tax_sell_schedule")
    if isinstance(sched, list) and len(sched) >= 2:
        for a, b in pairwise(sched):
            if isinstance(a, dict) and isinstance(b, dict) and a.get("end_exclusive") != b.get("start_inclusive"):
                errs.append("stamp_tax_sell_schedule 相邻分段必须首尾相接（end_exclusive == 下一段 start_inclusive）")
    return errs


def validate_metrics(m: Any) -> list[str]:
    errs = _schema_errors("metrics", m)
    if not isinstance(m, dict):
        return errs
    nf = _non_finite_paths(m)
    if nf:
        errs.extend(f"non_finite_value[{p}]（JSON 禁 NaN/Infinity 字面量，须序列化为 null）" for p in nf)
    ident = m.get("identity") if isinstance(m.get("identity"), dict) else {}
    if "residual_scale_mode" in ident and "winsorize_mean_3sd" in ident and ident["winsorize_mean_3sd"] != (ident["residual_scale_mode"] == "spec_recommended_zresid"):
        errs.append("winsorize_mean_3sd 须等于 (residual_scale_mode == spec_recommended_zresid)")
    tsc = m.get("time_and_sample_contract") if isinstance(m.get("time_and_sample_contract"), dict) else {}
    if tsc.get("n_factors_evaluated") != len(tsc.get("factor_ids_evaluated", [])):
        errs.append("n_factors_evaluated 与 factor_ids_evaluated 长度不一致")
    sw = tsc.get("sample_windows") if isinstance(tsc.get("sample_windows"), dict) else {}
    if sw.get("dev_repro") != {"start": "2012-01-04", "end": "2017-04-28"}:
        errs.append("sample_windows.dev_repro 日期不符固定契约")
    if sw.get("selection") != {"start": "2017-05-02", "end": "2021-12-31"}:
        errs.append("sample_windows.selection 日期不符固定契约")
    if isinstance(sw.get("holdout"), dict) and sw["holdout"].get("start") != "2022-01-04":
        errs.append("sample_windows.holdout.start 必须为 2022-01-04")

    h = m.get("holdout") if isinstance(m.get("holdout"), dict) else {}
    bss = m.get("by_sample_split") if isinstance(m.get("by_sample_split"), dict) else {}
    hb = bss.get("holdout")
    if h.get("holdout_metrics_included") is not True:
        if not (isinstance(hb, dict) and hb.get("metrics_included") is False):
            errs.append("holdout_metrics_included=false 时 by_sample_split.holdout 必须为封存占位（metrics_included=false）")
    else:
        if h.get("holdout_state") != "unsealed_once" or h.get("unseal_id") is None:
            errs.append("holdout_metrics_included=true 仅允许 holdout_state=unsealed_once 且有合法 unseal_id")
    rc = (m.get("provenance_and_audit") or {}).get("recompute_check") if isinstance(m.get("provenance_and_audit"), dict) else {}
    if isinstance(rc, dict) and rc.get("passed") is not True:
        errs.append("recompute_check.passed 非 true：报告判无效，拒绝发布或作门禁证据")
    if _has_key_recursive(bss, "exposure_attribution"):
        errs.append("首版 v2 禁止 auxiliary.exposure_attribution（#453 归因准入白名单为空集）")
    return errs


def main(argv: list[str] | None = None) -> int:
    import argparse
    import importlib
    import io
    import unittest

    parser = argparse.ArgumentParser(description="Offline #409 Spec blueprint schema/invariant validator")
    parser.add_argument("--manifest", type=Path, help="Audit an existing Factor Set Manifest JSON")
    parser.add_argument("--gate-snapshot", type=Path, help="Audit an existing gate snapshot JSON")
    parser.add_argument("--run-unit-tests", action="store_true", help="Run contract unit tests and include result")
    parser.add_argument("--out", type=Path, help="Write audit report JSON to this path")
    args = parser.parse_args(argv)

    check_all_schemas()
    report: dict[str, Any] = {
        "schemas_check_schema_passed": True,
        "schema_files": {name: file_sha256(SCHEMA_DIR / fn) for name, fn in SCHEMA_FILES.items()},
        "frozen_config_sha256": file_sha256(FROZEN_CONFIG_PATH),
    }
    if args.manifest:
        obj = json.loads(args.manifest.read_text(encoding="utf-8"))
        report["audit_manifest_errors"] = validate_manifest(obj)
        migrated = migrate_manifest_add_warmup(obj, 20)
        report["audit_manifest_after_warmup_migration_errors"] = validate_manifest(migrated)
        report["audit_manifest_hashes"] = {
            "original_manifest_hash": obj.get("manifest_hash"),
            "original_research_config_hash": obj.get("research_config_hash"),
            "migrated_manifest_hash": migrated["manifest_hash"],
            "migrated_research_config_hash": migrated["research_config_hash"],
        }
        report["audit_manifest_original_manifest_hash_matches_legacy_payload"] = (
            obj.get("manifest_hash") == compute_manifest_hash(obj)
        )
    if args.gate_snapshot:
        obj = json.loads(args.gate_snapshot.read_text(encoding="utf-8"))
        schema_errs = _schema_errors("gate_snapshot", obj)
        missing_keys = sorted({
            e.message.split("'")[1] for e in Draft202012Validator(load_schema("gate_snapshot")).iter_errors(obj)
            if e.validator == "required"
        })
        non_schema_errs = [e for e in validate_gate_snapshot(obj) if not e.startswith("schema[")]
        report["audit_gate_snapshot_schema_error_count"] = len(schema_errs)
        report["audit_gate_snapshot_missing_required_keys"] = missing_keys
        report["audit_gate_snapshot_missing_schema_error_count"] = sum(
            1 for e in schema_errs if "is a required property" in e
        )
        report["audit_gate_snapshot_non_schema_errors"] = non_schema_errs
    if args.run_unit_tests:
        stream = io.StringIO()
        mod = importlib.import_module("test_validate_blueprint")
        suite = unittest.defaultTestLoader.loadTestsFromModule(mod)
        res = unittest.TextTestRunner(stream=stream, verbosity=1).run(suite)
        report["unit_tests"] = {
            "testsRun": res.testsRun,
            "successful": res.wasSuccessful(),
            "log_tail": stream.getvalue().splitlines()[-3:],
        }

    if args.out:
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("unit_tests", {}).get("successful", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
