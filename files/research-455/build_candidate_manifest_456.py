"""Build and strictly validate the #456 HITL-approved local screened candidate Factor Set Manifest preview.

Offline only. Reads saved #455 matrices and frozen #402/#405/#404 contracts; writes immutable-style
preview artifacts under results/artifact_snapshots/. Never writes to any production/store database,
never touches Holdout, never edits approved_default pointers.
"""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import math
import shutil
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from jsonschema import Draft202012Validator

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "research-413"))
from cross_section import INDUSTRY_COLUMNS

RDIR = HERE / "results"
SNAP_DIR = RDIR / "artifact_snapshots"
DATA_DIR = Path("/Users/noasasme/.pi-desktop/scratch/qstock-455-data")
DEV_START, DEV_END = "2012-01-04", "2017-04-28"
SEL_START, SEL_END = "2017-05-02", "2021-12-31"
HOLDOUT_START = "2022-01-04"
MIN_CS_N = 250
MIN_RESID_DF = 100
MIN_PAIR_OVERLAP = 120

# Exact #456 HITL parameters approved in Round 1 (Q1-Q6) and Round 2 (Q7 包 A, Q8)
RULE = {
    "selection_rule_version": "local_screen_abs_ir_v1",
    "screening_window": {"start": DEV_START, "end": DEV_END},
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
    "min_cross_section_n": MIN_CS_N,
    "min_joint_residual_df": MIN_RESID_DF,
    "min_pair_overlap_days": MIN_PAIR_OVERLAP,
    "insufficient_overlap_pair_rule": "pairs with n_overlap < min_pair_overlap_days or undefined corr never trigger redundancy exclusion (0 such pairs in dev_repro d=2)",
    "inference_reference_policy": {
        "hard_gates": "only ir_pre_filter_rule and dedup_keep_rule; no HAC bandwidth t or p threshold is ever a hard veto gate",
        "hac_primary": "t_hac_nw / p_hac_nw with pre-registered L = max(d-1, floor(4*(N_eff/100)^(2/9)))",
        "hac_secondary": "t_hac_lag_dminus1 / p_hac_lag_dminus1 (L = d-1) parallel sensitivity only",
        "nonoverlap_columns": "nonoverlap_t_median / nonoverlap_t_min / nonoverlap_t_max; cross-phase direction consistency reads min for positive-IR factors and max for negative-IR factors",
        "bh_fdr": "bh_qvalue_within_d primary reference and bh_qvalue_global secondary reference; reference markers only (not used by local_screen_abs_ir_v1 gate)",
    },
}


def sha256_bytes(b: bytes) -> str:
    return "sha256:" + hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    return sha256_bytes(p.read_bytes())


def canonical_json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def single_factor_hac(f_series: np.ndarray, d: int) -> dict:
    v = f_series[np.isfinite(f_series)]
    n = int(len(v))
    if n < 30:
        return {"n_eff": n}
    mean = float(np.mean(v))
    sd = float(np.std(v, ddof=1))
    if sd <= 1e-15:
        return {"n_eff": n, "degenerate": True}
    g = v / d
    mu_g = float(np.mean(g))
    sd_g = float(np.std(g, ddof=1))
    L_nw = max(d - 1, int(math.floor(4.0 * (n / 100.0) ** (2.0 / 9.0))))
    t_hac = t_lag = p_hac = p_lag = None
    for lag_kind, L in (("nw", L_nw), ("lag", d - 1)):
        gamma = []
        for j in range(L + 1):
            if j == 0:
                cj = np.sum((g - mu_g) ** 2) / n
            else:
                cj = np.sum((g[j:] - mu_g) * (g[:-j] - mu_g)) / n
            gamma.append(cj)
        omega = gamma[0] + 2.0 * sum((1.0 - j / (L + 1)) * gamma[j] for j in range(1, L + 1))
        se = math.sqrt(max(omega, 1e-30) / n)
        tval = mu_g / se
        pval = float(math.erfc(abs(tval) / math.sqrt(2.0)))
        if lag_kind == "nw":
            t_hac, p_hac = float(tval), pval
        else:
            t_lag, p_lag = float(tval), pval
    return {
        "n_eff": n,
        "ir_report": float(math.sqrt(252.0) * mu_g / sd_g),
        "ir_std_scale": float(math.sqrt(252.0 / d) * mean / sd),
        "mean_f": mean,
        "l_nw": L_nw,
        "t_hac_nw": t_hac,
        "p_hac_nw": p_hac,
        "t_hac_lag_dminus1": t_lag,
        "p_hac_lag_dminus1": p_lag,
    }


def nonoverlap_t(f_series: np.ndarray, grid_idx: np.ndarray, d: int) -> dict:
    ts = []
    for phase in range(d):
        sel = (grid_idx % d) == phase
        vals = f_series[sel]
        vals = vals[np.isfinite(vals)]
        if len(vals) >= 30:
            sd = float(np.std(vals, ddof=1))
            if sd > 1e-15:
                ts.append(float(np.mean(vals) / (sd / math.sqrt(len(vals)))))
    if not ts:
        return {"nonoverlap_t_median": None, "nonoverlap_t_min": None, "nonoverlap_t_max": None, "n_phases_valid": 0}
    return {
        "nonoverlap_t_median": float(np.median(ts)),
        "nonoverlap_t_min": float(min(ts)),
        "nonoverlap_t_max": float(max(ts)),
        "n_phases_valid": len(ts),
    }


def bh_qvalues(ps: list[float | None]) -> list[float | None]:
    valid = [(i, p) for i, p in enumerate(ps) if p is not None and np.isfinite(p)]
    m = len(valid)
    out: list[float | None] = [None] * len(ps)
    if m == 0:
        return out
    valid.sort(key=lambda t: t[1])
    qs = [min(1.0, p * m / (r + 1)) for r, (_, p) in enumerate(valid)]
    for r in range(m - 2, -1, -1):
        qs[r] = min(qs[r], qs[r + 1])
    for r, (idx, _) in enumerate(valid):
        out[idx] = float(qs[r])
    return out


def build_v1_schema(industry_cols: list[str]) -> dict:
    """Assemble JSON Schema Draft 2020-12 strictly from #405 A.1 constraints + allOf."""
    sha_p = {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"}
    date_p = {"type": "string", "pattern": "^\\d{4}-\\d{2}-\\d{2}$"}
    props = {
        "schema_version": {"const": "factor_set_manifest/v1"},
        "factor_set_id": {"type": "string", "minLength": 1},
        "factor_set_version": {"type": "string", "pattern": "^[0-9]+\\.[0-9]+\\.[0-9]+(-[0-9A-Za-z.-]+)?$"},
        "factor_ids": {"type": "array", "minItems": 1, "uniqueItems": True, "items": {"type": "string", "pattern": "^Alpha([1-9]|[1-9][0-9]|1[0-8][0-9]|19[01])$"}},
        "excluded_factors": {"type": "array", "uniqueItems": True, "items": {"type": "string", "pattern": "^Alpha([1-9]|[1-9][0-9]|1[0-8][0-9]|19[01])$"}},
        "exclusion_reason": {"type": ["string", "null"]},
        "selection": {
            "type": "object", "additionalProperties": False,
            "required": ["selection_source", "screening_window", "random_seed", "selection_rule_version"],
            "properties": {
                "selection_source": {"type": "string", "enum": ["report191", "local_ir_topn", "local_screened"]},
                "screening_window": {
                    "anyOf": [
                        {"type": "null"},
                        {"type": "object", "additionalProperties": False, "required": ["start", "end"], "properties": {"start": date_p, "end": date_p}},
                    ]
                },
                "random_seed": {"type": ["integer", "null"]},
                "selection_rule_version": {"type": ["string", "null"]},
                "evaluated_metrics_note": {"type": ["string", "null"]},
            },
        },
        "formula_version": {"type": "string", "minLength": 1},
        "formula_set_hash": sha_p,
        "op_semantics_version": {"type": "string", "minLength": 1},
        "operator_config": {"type": "object"},
        "recursion": {
            "type": "object", "required": ["init_value", "anchor_date", "schedule"],
            "properties": {"init_value": {"type": "number"}, "anchor_date": date_p, "schedule": {"type": "string"}},
        },
        "filter_history_start": date_p,
        "external_input_binding": {
            "type": "object", "required": ["bench_index_code", "beta_market_index_code", "ff_spec_version"],
            "properties": {
                "bench_index_code": {"type": "string"}, "beta_market_index_code": {"type": "string"},
                "ff_spec_version": {"type": "string"}, "ff_params_hash": sha_p, "ff_parquet_sha256": sha_p,
            },
            "additionalProperties": False,
        },
        "industry_columns": {"type": "array", "const": industry_cols, "minItems": 39, "maxItems": 39},
        "risk_model_version": {"type": "string", "minLength": 1},
        "style_columns": {"type": "array", "const": ["Beta", "Momentum", "Size", "Earnings_Yield", "Volatility", "Growth", "Value", "Leverage", "Liquidity"], "minItems": 9, "maxItems": 9},
        "style_snapshot_ref": {
            "type": "object", "additionalProperties": False, "required": ["uri", "sha256"],
            "properties": {"uri": {"type": "string", "minLength": 1}, "sha256": sha_p},
        },
        "residual_scale_mode": {"type": "string", "enum": ["spec_recommended_zresid", "report_literal_raw_resid"]},
        "min_cross_section_n": {"type": "integer", "minimum": 30},
        "min_joint_residual_df": {"type": "integer", "minimum": 1},
        "factor_return_lookback_T": {"type": "integer", "minimum": 1},
        "execution_lag_open_bars": {"type": "integer", "minimum": 1},
        "holding_bars": {"type": "integer", "minimum": 1},
        "rebalance_phase_anchor_date": date_p,
        "research_config_hash": sha_p,
        "universe_rule_version": {"type": "string", "minLength": 1},
        "universe_includes_delisted": {"type": "boolean"},
        "delisted_staging_ref": {
            "anyOf": [
                {"type": "null"},
                {"type": "object", "additionalProperties": False, "required": ["uri", "sha256", "as_of_date"],
                 "properties": {"uri": {"type": "string", "minLength": 1}, "sha256": sha_p, "as_of_date": date_p}},
            ]
        },
        "external_input_status": {"type": "string", "enum": ["ready", "blocked_on_external_input"]},
        "gate_metrics_snapshot_ref": {
            "anyOf": [
                {"type": "null"},
                {"type": "object", "additionalProperties": False, "required": ["uri", "sha256", "evaluated_window", "excluded_holdout"],
                 "properties": {
                     "uri": {"type": "string", "minLength": 1}, "sha256": sha_p,
                     "evaluated_window": {"type": "object", "additionalProperties": False, "required": ["start", "end"], "properties": {"start": date_p, "end": date_p}},
                     "excluded_holdout": {"const": True},
                 }},
            ]
        },
        "approval": {
            "type": "object", "additionalProperties": False, "required": ["status", "approved_by", "approved_at"],
            "properties": {
                "status": {"type": "string", "enum": ["draft", "candidate", "approved_default"]},
                "approved_by": {"type": ["string", "null"]},
                "approved_at": {"type": ["string", "null"]},
                "approval_note": {"type": ["string", "null"]},
            },
        },
        "manifest_hash": sha_p,
    }
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": list(props.keys()),
        "properties": props,
    }
    allof = json.loads(Path("/tmp/res405_schema_comment.md").read_text().split("```json\n")[1].split("```")[0])
    schema.update(allof)
    return schema


def extract_ff_params_payload() -> dict:
    """Extract #404 frozen FF parameter markdown table verbatim from issue comment."""
    import subprocess
    raw = json.loads(subprocess.check_output(["gh", "api", "repos/daanZao/q_stock_skills/issues/404/comments?per_page=100"]).decode())
    rows = None
    for c in raw:
        if "均计入 `ff_spec_version = \"ff3_classic_bm_v1\"` 参数载荷哈希" in c["body"]:
            lines = c["body"].splitlines()
            for i, l in enumerate(lines):
                if l.startswith("| 参数项 |"):
                    block = []
                    for x in lines[i:]:
                        if not x.startswith("|"):
                            break
                        block.append(x)
                    rows = block
                    break
        if rows:
            break
    assert rows and len(rows) >= 10, f"FF params table not found ({len(rows or [])})"
    items = []
    for l in rows:
        cells = [c.strip() for c in l.strip().strip("|").split("|")]
        if all(set(c) <= set("-: ") for c in cells):
            continue
        if cells[0] == "参数项":
            continue
        items.append({"parameter_item": cells[0], "frozen_value": cells[1] if len(cells) == 2 else cells[1:]})
    return {"ff_spec_version": "ff3_classic_bm_v1", "source": "issue #404 Resolution frozen parameter table (verbatim cell text)", "parameters": items}


def scan_no_sign_keys(obj, path=""):
    forbidden = {"sign", "direction", "direction_multiplier", "direction_overrides"}
    if isinstance(obj, dict):
        for k, v in obj.items():
            assert k not in forbidden, f"forbidden sign key {k} at {path}"
            scan_no_sign_keys(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            scan_no_sign_keys(v, f"{path}[{i}]")


def main() -> None:
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    decision = json.loads((HERE.parent / "research-413" / "alpha191_errata_decision.json").read_text(encoding="utf-8"))
    npz = np.load(RDIR / "factor_returns_primary_matrices.npz")
    fids = [str(x) for x in npz["factor_ids"]]
    fnums = [int(x[5:]) for x in fids]
    dates = [str(x) for x in npz["trade_date_iso"]]
    grid_idx_all = np.arange(len(dates))
    # Map iso date -> absolute factor-grid trading-day index (for nonoverlap phase alignment)
    npz_all = np.load(RDIR / "factor_returns_primary_matrices.npz")
    # dates in npz is union u_rows; compute absolute grid index from 20101222 grid via full dates offset
    # Build offset from known factor-grid start date and calendar position: use positions relative to grid index stored by date
    all_grid_dates = np.load(RDIR / "factor_returns_primary_matrices.npz")["trade_date_iso"]  # already ISO dates; absolute modulo phase uses grid index; recover grid index via dates_all list:
    del npz_all, all_grid_dates
    # Read exact factor-grid date list from panel npz to get exact absolute trading-day slot index
    panel = np.load(DATA_DIR / "panel_full.npz", allow_pickle=False)
    p_dates_all = [str(x) for x in panel["dates"]]
    i0 = p_dates_all.index("20101222")
    factor_grid_dates_ymd = p_dates_all[i0:]
    slot_of_iso = {f"{d[:4]}-{d[4:6]}-{d[6:]}": i for i, d in enumerate(factor_grid_dates_ymd)}
    u_abs_slot = np.array([slot_of_iso[d] for d in dates], dtype=np.int64)

    dev_m = np.array([(DEV_START <= d <= DEV_END) for d in dates])
    sel_m = np.array([(SEL_START <= d <= SEL_END) for d in dates])
    dev_dates = [d for d, m in zip(dates, dev_m) if m]
    sel_dates = [d for d, m in zip(dates, sel_m) if m]
    assert dev_dates[0] == DEV_START and dev_dates[-1] == DEV_END
    assert sel_dates[0] == SEL_START and sel_dates[-1] == SEL_END
    assert max(dates) < HOLDOUT_START

    # Recompute dev f_k stats independently for d=2 (primary basis)
    F_dev = npz["f_k"][1][dev_m]
    F_sel = npz["f_k"][1][sel_m]
    ir_dev_arr, ir_std_dev_arr = [], []
    per_factor = []
    for k, fid in enumerate(fids):
        fcol = F_dev[:, k]
        st = single_factor_hac(fcol, 2)
        nt = nonoverlap_t(fcol, u_abs_slot[dev_m], 2)
        ir_dev_arr.append(st["ir_report"])
        ir_std_dev_arr.append(st["ir_std_scale"])
        per_factor.append({"factor_id": fid, "factor_num": fnums[k], "dev": st, "nonoverlap_dev": nt})
    ps = [x["dev"]["p_hac_nw"] for x in per_factor]
    qs = bh_qvalues(ps)
    for x, q in zip(per_factor, qs):
        x["dev"]["bh_qvalue_within_d"] = q

    ir_dev_np = np.array(ir_dev_arr, dtype=float)
    abs_ir_dev = np.abs(ir_dev_np)
    pre_mask = abs_ir_dev >= 1.2

    # Pairwise Pearson |corr| on dev_repro f_k with pairwise overlap >= 120 (recomputed directly, no CSV read)
    K = len(fids)
    C_dev = np.full((K, K), np.nan)
    n_ov_dev = np.zeros((K, K), dtype=int)
    for i in range(K):
        for j in range(i, K):
            m = np.isfinite(F_dev[:, i]) & np.isfinite(F_dev[:, j])
            n_ov = int(m.sum())
            n_ov_dev[i, j] = n_ov_dev[j, i] = n_ov
            if n_ov >= MIN_PAIR_OVERLAP:
                xi, xj = F_dev[m, i] - F_dev[m, i].mean(), F_dev[m, j] - F_dev[m, j].mean()
                vx, vy = float(np.dot(xi, xi)), float(np.dot(xj, xj))
                c = float(np.dot(xi, xj) / math.sqrt(vx * vy)) if vx > 0 and vy > 0 else np.nan
                C_dev[i, j] = C_dev[j, i] = c
    n_low_overlap_dev = int(sum(1 for i in range(K) for j in range(i + 1, K) if n_ov_dev[i, j] < MIN_PAIR_OVERLAP))
    assert n_low_overlap_dev == 0

    # Deterministic greedy selection by (-|IR|, factor_num)
    order = sorted(range(K), key=lambda i: (-float(abs_ir_dev[i]), fnums[i]))
    selected_idx: list[int] = []
    for i in order:
        pf = per_factor[i]
        if not pre_mask[i]:
            pf["selected"] = False
            pf["exclusion_stage"] = "ir_abs_threshold"
            pf["blocking_factor_ids"] = []
            continue
        blockers = [fids[j] for j in selected_idx if np.isfinite(C_dev[i, j]) and abs(C_dev[i, j]) >= RULE["xi"]]
        if blockers:
            pf["selected"] = False
            pf["exclusion_stage"] = "abs_corr_greedy_dedup"
            pf["blocking_factor_ids"] = blockers
        else:
            pf["selected"] = True
            pf["exclusion_stage"] = None
            pf["blocking_factor_ids"] = []
            selected_idx.append(i)
    for pf in per_factor:
        sel_cols = selected_idx
        pf["max_abs_corr_with_final_selected"] = (
            float(max(abs(C_dev[per_factor.index(pf), j]) for j in sel_cols if j != per_factor.index(pf) and np.isfinite(C_dev[per_factor.index(pf), j])))
            if any(j != per_factor.index(pf) and np.isfinite(C_dev[per_factor.index(pf), j]) for j in sel_cols) else None
        )

    selected_nums = sorted([fnums[i] for i in selected_idx])
    selected_ids = [f"Alpha{n}" for n in selected_nums]
    excluded_nums = sorted([n for n in range(1, 192) if n not in set(selected_nums)])
    excluded_ids = [f"Alpha{n}" for n in excluded_nums]
    n_ir_excl = sum(1 for x in per_factor if x["exclusion_stage"] == "ir_abs_threshold")
    n_corr_excl = sum(1 for x in per_factor if x["exclusion_stage"] == "abs_corr_greedy_dedup")
    assert len(selected_ids) == 32 and n_ir_excl == 35 and n_corr_excl == 124, (len(selected_ids), n_ir_excl, n_corr_excl)

    # Cross-check against D1 policy set from independent exploration script
    ref_policies = json.loads(Path("/tmp/issue456_round2_policies.json").read_text(encoding="utf-8"))
    ref_d1 = next(r for r in ref_policies if r["policy"].startswith("D1 "))
    assert set(selected_ids) == set(ref_d1["selected_factor_ids"]), "selected set differs from exploratory D1"

    # Out-of-sample validation summary on selection (NOT used for selection of members or params)
    sel_by_id = {
        r["factor_id"]: r
        for _, r in pd.read_csv(RDIR / "ir_by_factor.csv").loc[
            lambda d: (d["scope"] == "selection") & (d["horizon_d"] == 2)
            & (d["return_price_basis"] == "next_open_to_next_open") & (d["residual_scale_mode"] == "spec_recommended_zresid")
        ].iterrows()
    }
    sel_ir_vals = [float(sel_by_id[f]["factor_ir_report"]) for f in selected_ids]
    sel_q_vals = [float(sel_by_id[f]["bh_qvalue_within_d"]) for f in selected_ids]
    C_sel = pd.read_csv(RDIR / "corr_pearson_d2_selection.csv", index_col=0).loc[fids, fids].to_numpy()
    sidx_in_fids = [fids.index(fid) for fid in selected_ids]
    sub_c = C_sel[np.ix_(sidx_in_fids, sidx_in_fids)]
    iu = np.triu_indices(len(sidx_in_fids), 1)
    max_pair_sel = float(np.nanmax(np.abs(sub_c[iu])))

    mu_dev = np.nanmean(F_dev[:, sidx_in_fids], axis=0)
    w = mu_dev / np.sum(np.abs(mu_dev))

    def combo_metrics(F):
        X = F[:, sidx_in_fids]
        ok = np.all(np.isfinite(X), axis=1)
        g = X[ok] @ w
        return {
            "ir_report": float(math.sqrt(252.0) * np.mean(g / 2.0) / np.std(g / 2.0, ddof=1)),
            "annualized_factor_return_mean": float(252.0 * np.mean(g / 2.0)),
            "n_valid_days": int(ok.sum()),
        }

    validation_block = {
        "window_role": "out_of_sample_validation_display_only_not_used_for_screening_or_tuning",
        "window": {"start": SEL_START, "end": SEL_END, "n_signal_days": len(sel_dates)},
        "n_selected_factors": len(selected_ids),
        "n_selected_with_negative_dev_ir": int(sum(1 for k in sidx_in_fids if ir_dev_np[k] < 0)),
        "validation_ir_report_median": float(np.median(sel_ir_vals)),
        "validation_abs_ir_report_median": float(np.median(np.abs(sel_ir_vals))),
        "validation_factors_bh_q_within_d_lt_0_05_count": int(sum(1 for q in sel_q_vals if q < 0.05)),
        "validation_max_pairwise_abs_corr_within_subset": max_pair_sel,
        "validation_max_pairwise_abs_corr_note": "pairs with |corr| >= 0.5 here come from correlation drift outside screening window; disclosed only, never triggers re-screening",
        "oriented_fk_combo_caveat": "Simple f_k-return linear summary weighted by dev mean(f_k)/sum(|dev mean(f_k)|) with no sign multiplier field; NOT LP portfolio NAV, before transaction costs/constraints, cross-sectional slope units only.",
        "oriented_fk_combo_dev": combo_metrics(F_dev),
        "oriented_fk_combo_selection_validation": combo_metrics(F_sel),
    }

    # Freeze supporting reference payloads (real files with real SHA256s)
    ff_payload = extract_ff_params_payload()
    ff_payload_p = SNAP_DIR / "ff3_ff_params_payload.json"
    ff_payload_p.write_text(json.dumps(ff_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ff_params_hash = sha256_bytes(canonical_json_bytes(ff_payload))

    ff3_man = json.loads((DATA_DIR / "ff3_formal/ff3_manifest.json").read_text(encoding="utf-8"))
    ff_parq_sha = ff3_man["series_parquet_sha256"]
    assert ff_parq_sha == "sha256:965648c54fb3a1d8ecbf335a15931bef87186f75683160e3bcdf1153bbc1763a"

    style_spec_ref_obj = {
        "schema": "x_style_snapshot_spec_reference/v1",
        "risk_model_version": "cne5_avail_report14_v1",
        "style_columns": ["Beta", "Momentum", "Size", "Earnings_Yield", "Volatility", "Growth", "Value", "Leverage", "Liquidity"],
        "style_scale_contract": "consume #401 output as-is (3sigma winsorize, cap-weighted mean / eq std ddof=1 z-score, ResVol perp Beta); no second z-score",
        "spec_issue": 404,
        "spec_comment_id": 8058735711,
        "materialization_status": "spec_and_input_binding_reference_only_not_materialized_x_style_panel",
        "materialization_note": "Full X_style Parquet panel is not materialized in the #455 local offline environment (#455/#456 single-factor screening used X_industry 39 columns only). Before any promotion to approved_default, materialize the full X_style payload and replace this reference with the actual persisted payload snapshot sha256.",
    }
    style_spec_ref_p = SNAP_DIR / "x_style_snapshot_spec_ref.json"
    style_spec_ref_p.write_text(json.dumps(style_spec_ref_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    delisted_src = DATA_DIR / "INPUT_SNAPSHOT_MANIFEST_FULL.json"
    delisted_dst = SNAP_DIR / "INPUT_SNAPSHOT_MANIFEST_FULL.json"
    shutil.copyfile(delisted_src, delisted_dst)
    iman = json.loads(delisted_dst.read_text(encoding="utf-8"))
    assert sha256_bytes(canonical_json_bytes(iman["binding_payload"])) == iman["input_data_version"]

    # Gate metrics + rule snapshot JSON
    gate_snapshot = {
        "schema_version": "local_screen_abs_ir_gate_snapshot/v1",
        "rule_parameters": RULE,
        "source_identity": {
            "base_branch": "research/455-alpha191-ir-distribution",
            "panel_full_npz_sha256": sha256_file(DATA_DIR / "panel_full.npz"),
            "input_data_version": iman["input_data_version"],
            "formula_version": decision["formula_version"],
            "formula_set_hash": decision["formula_set_hash"],
            "op_semantics_version": decision["op_semantics_version"],
            "universe_rule_version": "hs_a_non_st_bj_excl_pit_sw_v1",
            "panel_source_mix": {"baostock_raw_days": 2632, "tushare_daily_fill_days": 168, "tushare_fill_range": ["2021-04-27", "2021-12-31"], "overlap_parity_diffs": 0},
            "price_common_anchor_date": "2021-12-31",
            "cross_section_neutralization_matrix": "X_industry 39 columns per #413 user decision and #455 ticket (differs from #405 text Z=48 incl X_style; flagged for #409)",
            "delta_fixed_anchor_non_pit_caveat": "fixed common anchor qfq residual month-end rank inversion vs strict as-of-t is 1.5926% per #413",
        },
        "screening_window": RULE["screening_window"],
        "evaluated_window": RULE["screening_window"],
        "excluded_holdout": True,
        "holdout_boundary_guard": {"holdout_start": HOLDOUT_START, "max_exposure_date": max(dev_dates), "max_realized_end_trade_date_used": max(
            f"{factor_grid_dates_ymd[t + 3][:4]}-{factor_grid_dates_ymd[t + 3][4:6]}-{factor_grid_dates_ymd[t + 3][6:]}"
            for t, d in zip(u_abs_slot, dates) if DEV_START <= d <= DEV_END and t + 3 < len(factor_grid_dates_ymd)
            and f"{factor_grid_dates_ymd[t + 3][:4]}-{factor_grid_dates_ymd[t + 3][4:6]}-{factor_grid_dates_ymd[t + 3][6:]}" < HOLDOUT_START
        )},
        "counts": {
            "total_factors": 191,
            "pre_filter_ir_pass": int(pre_mask.sum()),
            "excluded_by_ir_threshold": n_ir_excl,
            "excluded_by_corr_dedup": n_corr_excl,
            "selected": len(selected_ids),
            "pairs_below_min_overlap_120": n_low_overlap_dev,
        },
        "selected_factor_ids_by_ir_priority": [fids[i] for i in order if pre_mask[i] and fids[i] in set(selected_ids)],
        "selected_factor_ids_canonical": selected_ids,
        "selection_out_of_sample_validation": validation_block,
        "per_factor_detail": per_factor,
    }
    gate_p = SNAP_DIR / "local_screen_abs_ir_v1_gate_snapshot.json"
    gate_p.write_text(json.dumps(gate_snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # research_config_hash exact #405 formula
    rc_payload = {
        "residual_scale_mode": "spec_recommended_zresid",
        "winsorize_mean_3sd": True,
        "min_cross_section_n": MIN_CS_N,
        "min_joint_residual_df": MIN_RESID_DF,
        "factor_return_lookback_T": 250,
        "execution_lag_open_bars": 1,
        "holding_bars": 2,
        "rebalance_phase_anchor_date": "2012-01-04",
        "industry_columns": list(INDUSTRY_COLUMNS),
        "risk_model_version": "cne5_avail_report14_v1",
        "style_columns": ["Beta", "Momentum", "Size", "Earnings_Yield", "Volatility", "Growth", "Value", "Leverage", "Liquidity"],
    }
    research_config_hash = sha256_bytes(canonical_json_bytes(rc_payload))

    note = (
        f"local_screen_abs_ir_v1 on dev_repro {DEV_START}..{DEV_END} d=2: |IR_report(2)|>=1.2 ({int(pre_mask.sum())}/191 pass) then greedy dedup "
        f"by dev_repro Pearson |corr(f_k)| < 0.5 with priority |IR_report(2)| desc / factor_num asc -> {len(selected_ids)}/191 selected "
        f"({n_ir_excl} excluded by IR threshold, {n_corr_excl} by |corr| dedup; 12 selected have negative dev IR). "
        f"Two-sided |IR| strength; no sign multiplier field. Selection window excluded from screening and used only for validation. "
        f"Per-factor reasons in gate_metrics_snapshot_ref. Fixed params stored in rule version constant table and gate snapshot (schema v1 has no structured param key)."
    )
    assert len(note) > 0

    manifest = {
        "schema_version": "factor_set_manifest/v1",
        "factor_set_id": "local_screened_absir1p2_xi0p5",
        "factor_set_version": "1.0.0",
        "factor_ids": selected_ids,
        "excluded_factors": excluded_ids,
        "exclusion_reason": (
            f"local_screen_abs_ir_v1: {n_ir_excl} excluded by abs(IR_report(2)) < 1.2 and {n_corr_excl} excluded by dev_repro |corr(f_k)| >= 0.5 greedy dedup; "
            "deterministic screening, not external-input failure; per-factor detail in gate_metrics_snapshot_ref"
        ),
        "selection": {
            "selection_source": "local_screened",
            "screening_window": {"start": DEV_START, "end": DEV_END},
            "random_seed": None,
            "selection_rule_version": "local_screen_abs_ir_v1",
            "evaluated_metrics_note": note,
        },
        "formula_version": decision["formula_version"],
        "formula_set_hash": decision["formula_set_hash"],
        "op_semantics_version": decision["op_semantics_version"],
        "operator_config": copy.deepcopy(decision["operator_config"]),
        "recursion": copy.deepcopy(decision["recursion_config"]),
        "filter_history_start": "2010-12-22",
        "external_input_binding": {
            "bench_index_code": "000905",
            "beta_market_index_code": "000300",
            "ff_spec_version": "ff3_classic_bm_v1",
            "ff_params_hash": ff_params_hash,
            "ff_parquet_sha256": ff_parq_sha,
        },
        "industry_columns": list(INDUSTRY_COLUMNS),
        "risk_model_version": "cne5_avail_report14_v1",
        "style_columns": ["Beta", "Momentum", "Size", "Earnings_Yield", "Volatility", "Growth", "Value", "Leverage", "Liquidity"],
        "style_snapshot_ref": {
            "uri": "artifact_snapshots/x_style_snapshot_spec_ref.json",
            "sha256": sha256_file(style_spec_ref_p),
        },
        "residual_scale_mode": "spec_recommended_zresid",
        "min_cross_section_n": MIN_CS_N,
        "min_joint_residual_df": MIN_RESID_DF,
        "factor_return_lookback_T": 250,
        "execution_lag_open_bars": 1,
        "holding_bars": 2,
        "rebalance_phase_anchor_date": "2012-01-04",
        "research_config_hash": research_config_hash,
        "universe_rule_version": "hs_a_non_st_bj_excl_pit_sw_v1",
        "universe_includes_delisted": True,
        "delisted_staging_ref": {
            "uri": "artifact_snapshots/INPUT_SNAPSHOT_MANIFEST_FULL.json",
            "sha256": sha256_file(delisted_dst),
            "as_of_date": "2021-12-31",
        },
        "external_input_status": "ready",
        "gate_metrics_snapshot_ref": {
            "uri": "artifact_snapshots/local_screen_abs_ir_v1_gate_snapshot.json",
            "sha256": sha256_file(gate_p),
            "evaluated_window": {"start": DEV_START, "end": DEV_END},
            "excluded_holdout": True,
        },
        "approval": {
            "status": "candidate",
            "approved_by": "daanZao (HITL #456)",
            "approved_at": dt.datetime.now(dt.UTC).isoformat(),
            "approval_note": (
                "HITL #456 Round 1 Q1-Q6 and Round 2 Q7 (package A) + Q8 approved verbatim. Candidate status only; "
                "approved_default remains report191 and approved_default.json is never modified. Preview stored on research branch only, "
                "not written to production Factor Store. style_snapshot_ref currently references spec+input-binding index because full X_style "
                "panel is not yet materialized locally; must materialize and point to persisted X_style payload before any default promotion."
            ),
        },
        "manifest_hash": "",
    }
    mhash_payload = {k: v for k, v in manifest.items() if k not in ("approval", "manifest_hash")}
    mhash_payload["factor_ids"] = sorted(mhash_payload["factor_ids"], key=lambda x: int(x[5:]))
    manifest["manifest_hash"] = sha256_bytes(canonical_json_bytes(mhash_payload))

    schema = build_v1_schema(list(INDUSTRY_COLUMNS))
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(manifest)

    # Cross-field invariants per #405 §4.1 补充不变量 1-5 and appendix loader checks
    assert manifest["factor_ids"] == sorted(manifest["factor_ids"], key=lambda x: int(x[5:]))
    assert not (set(manifest["factor_ids"]) & set(manifest["excluded_factors"]))
    assert len(manifest["factor_ids"]) + len(manifest["excluded_factors"]) == 191
    assert manifest["excluded_factors"] and isinstance(manifest["exclusion_reason"], str) and len(manifest["exclusion_reason"]) > 0
    assert manifest["universe_includes_delisted"] is True and manifest["delisted_staging_ref"] is not None
    assert manifest["recursion"]["anchor_date"] == manifest["filter_history_start"] == manifest["operator_config"]["FILTER"]["history_start"]
    assert manifest["recursion"]["init_value"] == 1.0 and manifest["recursion"]["schedule"] == "sequential_daily"
    assert manifest["research_config_hash"] == sha256_bytes(canonical_json_bytes(rc_payload))
    assert manifest["selection"]["screening_window"]["end"] <= "2021-12-31"
    assert manifest["gate_metrics_snapshot_ref"]["evaluated_window"]["end"] <= "2021-12-31"
    assert manifest["gate_metrics_snapshot_ref"]["excluded_holdout"] is True
    assert manifest["approval"]["status"] == "candidate" and manifest["factor_set_id"] != "report191"
    # Verify referenced file SHA256s using SNAP_DIR-relative resolution
    assert sha256_file(RDIR / manifest["style_snapshot_ref"]["uri"]) == manifest["style_snapshot_ref"]["sha256"]
    assert sha256_file(RDIR / manifest["delisted_staging_ref"]["uri"]) == manifest["delisted_staging_ref"]["sha256"]
    assert sha256_file(RDIR / manifest["gate_metrics_snapshot_ref"]["uri"]) == manifest["gate_metrics_snapshot_ref"]["sha256"]
    scan_no_sign_keys(manifest)

    mpath = SNAP_DIR / "local_screened_absir1p2_xi0p5_manifest_candidate.json"
    mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Mutation test: approval status change does not change manifest_hash; tampering factor_ids does
    m2 = copy.deepcopy(manifest)
    m2["approval"]["status"] = "draft"
    m2["approval"]["approved_by"] = None
    m2["approval"]["approved_at"] = None
    h2 = sha256_bytes(canonical_json_bytes({k: v for k, v in m2.items() if k not in ("approval", "manifest_hash")}))
    assert h2 == manifest["manifest_hash"]
    m3 = copy.deepcopy(manifest)
    m3["factor_ids"] = m3["factor_ids"][:-1]
    h3 = sha256_bytes(canonical_json_bytes({k: v for k, v in m3.items() if k not in ("approval", "manifest_hash")}))
    assert h3 != manifest["manifest_hash"]

    # Negative validation: extra sign field must be rejected by JSON Schema additionalProperties:false
    m_bad = copy.deepcopy(manifest)
    m_bad["sign"] = {"Alpha1": -1}
    errs = list(Draft202012Validator(schema).iter_errors(m_bad))
    assert len(errs) > 0

    vreport = {
        "passed": True,
        "jsonschema_draft_2020_12_valid": True,
        "schema_allof_embedded_valid": True,
        "cross_field_checks_passed": True,
        "approval_hash_invariance_test_passed": True,
        "member_tamper_hash_detection_passed": True,
        "negative_sign_field_rejected_by_schema": True,
        "selected_set_matches_exploratory_D1_exactly": True,
        "manifest_hash": manifest["manifest_hash"],
        "manifest_file_sha256": sha256_file(mpath),
        "gate_snapshot_file_sha256": sha256_file(gate_p),
        "counts": gate_snapshot["counts"],
        "selected_factor_ids_canonical": selected_ids,
        "validation_summary": validation_block,
    }
    (SNAP_DIR / "validation_report_456.json").write_text(json.dumps(vreport, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("OK manifest built & validated")
    print("selected 32:", selected_ids)
    print("manifest_hash:", manifest["manifest_hash"])
    print("validation:", json.dumps({k: validation_block[k] for k in ("n_selected_factors", "n_selected_with_negative_dev_ir", "validation_abs_ir_report_median", "validation_factors_bh_q_within_d_lt_0_05_count", "validation_max_pairwise_abs_corr_within_subset", "oriented_fk_combo_dev", "oriented_fk_combo_selection_validation")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
