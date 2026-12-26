"""THROWAWAY PROTOTYPE (#407): end-to-end runner.

Usage (from prototype worktree root):
  python -m prototypes.factor_lp_mvp.run_prototype \
    --input-snapshot /path/to/inputs/e0603fb22a094b99 \
    --store-dir /path/outside/repo/factor-407-store

Boundaries:
- Read-only frozen Parquet input snapshot (SHA256 verified). Zero upstream calls, zero PG connection/writes.
- Hard assertion input max date <= 20170428 and < 20220104 (Holdout untouched).
- Run Manifest frozen at start in <store_dir>/runs/<run_id>/run_manifest.json (never overwritten).
- App artifacts written to <store_dir>/applications/.tmp-<run_id>/ then atomically renamed to <run_id>/
  after receipt + SHA256 manifest complete.
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import polars as pl
import scipy

from .engine_lp import (
    compute_b_tracking_diagnostic,
    mcap_circ_from_daily,
    run_scenario,
)
from .panel import InputPanel
from .report_lp import build_reports
from .selfcheck_lp import run_all_selfchecks
from .signals import compute_alpha_signals
from .store import canonical_hash, sha256_file
from .styles_proxy import RISK_MODEL_VERSION, build_4style_z


def make_scenarios() -> list[dict]:
    scens = []
    lam_grid = [0.0, 0.003, 0.005, 0.01]
    for sim in ("report_sim", "tradable_sim"):
        for band_mode, di, ds in (("strict", 0.0, 0.0), ("body", 0.05, 0.1)):
            for lam in lam_grid:
                bp = int(round(lam * 10000))
                scens.append({
                    "scenario_id": f"dec_{sim}_{band_mode}_lam{bp}bp",
                    "sim": sim,
                    "band_mode": band_mode,
                    "delta_ind": di,
                    "delta_style": ds,
                    "lam_opt": lam,
                    "c_buy": 0.001,
                    "c_sell": 0.002,
                    "c_exec_roundtrip_ref": 0.003,
                    "cost_mode": "decoupled",
                    "arm": "bounds",
                    "slippage_assumption": 0.0,
                })
    for sim in ("report_sim", "tradable_sim"):
        for k in range(8):
            tc = round(0.003 + 0.001 * k, 4)
            bp = int(round(tc * 10000))
            scens.append({
                "scenario_id": f"bound_{sim}_body_tc{bp}bp",
                "sim": sim,
                "band_mode": "body",
                "delta_ind": 0.05,
                "delta_style": 0.1,
                "lam_opt": tc,
                "c_buy": tc / 3.0,
                "c_sell": 2.0 * tc / 3.0,
                "c_exec_roundtrip_ref": tc,
                "cost_mode": "bound_TC",
                "arm": "bounds",
                "slippage_assumption": 0.0,
            })
    # Q7 relax arm & Q8 manual-edit arm (both matched to decoupled body tradable_sim lam=0.005 bounds arm)
    scens.append({
        "scenario_id": "arm_relax_tradable_body_lam50bp_decoupled",
        "sim": "tradable_sim", "band_mode": "body", "delta_ind": 0.05, "delta_style": 0.1,
        "lam_opt": 0.005, "c_buy": 0.001, "c_sell": 0.002, "c_exec_roundtrip_ref": 0.003,
        "cost_mode": "decoupled", "arm": "relax", "slippage_assumption": 0.0,
        "relax_rule": "on infeasible: stage1 delta_style->0.5; stage2 delta_ind->0.15 (with delta_style=0.5 kept); record constraint_relaxations",
    })
    scens.append({
        "scenario_id": "arm_manual_tradable_body_lam50bp_decoupled",
        "sim": "tradable_sim", "band_mode": "body", "delta_ind": 0.05, "delta_style": 0.1,
        "lam_opt": 0.005, "c_buy": 0.001, "c_sell": 0.002, "c_exec_roundtrip_ref": 0.003,
        "cost_mode": "decoupled", "arm": "manual_edit", "slippage_assumption": 0.0,
        "manual_rule": "solve LP with relax_locks=True, overwrite locked weights (~can_buy | ~can_sell) to w_prev_drift, proportionally rescale free weights to budget",
    })
    assert len(scens) == 34, f"expected 34 scenarios, got {len(scens)}"
    return scens


def main() -> None:
    ap = argparse.ArgumentParser(description="THROWAWAY #407 LP portfolio optimization prototype")
    ap.add_argument("--input-snapshot", required=True, help="Frozen #454 input snapshot dir (read-only)")
    ap.add_argument("--store-dir", required=True, help="Store root OUTSIDE the git repository")
    args = ap.parse_args()

    t_start_wall = time.perf_counter()
    input_dir = Path(args.input_snapshot).resolve()
    store_dir = Path(args.store_dir).resolve()
    repo_root = Path(__file__).resolve().parents[2]
    assert not str(store_dir).startswith(str(repo_root) + "/") and store_dir != repo_root, (
        f"--store-dir must be outside the git worktree ({repo_root}), got {store_dir}"
    )
    store_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now(timezone.utc)
    run_id = now.strftime("%Y%m%dT%H%M%S") + f"{now.microsecond // 1000:03d}Z-lp407"
    run_dir = store_dir / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    tmp_app_dir = store_dir / "applications" / f".tmp-{run_id}"
    tmp_app_dir.mkdir(parents=True, exist_ok=False)

    selfcheck = run_all_selfchecks()

    panel = InputPanel(input_dir, verify_hashes=True)  # verifies SHA256 of all input files
    assert panel.dates[-1] <= "20170428" and panel.dates[-1] < "20220104", f"input max date violation: {panel.dates[-1]}"
    input_data_version = panel.manifest["input_data_version"]
    input_snapshot_id = panel.manifest["input_snapshot_id"]

    sample_start_idx = next(i for i, d in enumerate(panel.dates) if d >= "20140101")
    sample_end_idx = max(i for i, d in enumerate(panel.dates) if d <= "20141231")

    # Freeze Run Manifest BEFORE heavy compute; never modified afterwards.
    run_manifest = {
        "schema_version": "prototype_lp_run_manifest/v1",
        "issue": 407,
        "prototype": True,
        "throwaway": True,
        "run_id": run_id,
        "created_at_utc": now.isoformat(),
        "python_version": platform.python_version(),
        "scipy_version": scipy.__version__,
        "numpy_version": np.__version__,
        "input_snapshot_dir": str(input_dir),
        "input_snapshot_id": input_snapshot_id,
        "input_data_version": input_data_version,
        "input_max_trade_date": panel.dates[-1],
        "holdout_boundary_assertion": "max input date 20170428 < 20220104; zero Holdout read",
        "upstream_requests_made": 0,
        "pg_connections_opened": 0,
        "pg_rows_written": 0,
        "code_repo_root": str(repo_root),
        "sample_window": {
            "start_date": panel.dates[sample_start_idx],
            "end_date": panel.dates[sample_end_idx],
            "anchor_date": "2012-01-04",
            "phase_rule": "(idx(t) - idx(2012-01-04)) % 2 == 0",
            "execution_lag_open_bars": 1,
            "holding_bars": 2,
        },
        "risk_model_version": RISK_MODEL_VERSION,
        "benchmark_weight_mode": "prototype_midcap_500_proxy",
        "signal_scale_mode": "spec_recommended_zresid (lstsq residual / std_cs(u, ddof=1), applied in BOTH Step2 f estimation and Step3 signal u_z)",
        "scenarios_planned": make_scenarios(),
        "selfcheck_results": selfcheck,
    }
    run_manifest["run_manifest_payload_sha256"] = canonical_hash(run_manifest)
    (run_dir / "run_manifest.json").write_text(json.dumps(run_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    t_pre0 = time.perf_counter()
    styles_z, style_meta = build_4style_z(panel)
    mcap_circ = mcap_circ_from_daily(panel)
    alpha_res = compute_alpha_signals(panel, styles_z, sample_start_idx, sample_end_idx - 1)
    alpha_pred = alpha_res["alpha_pred"]
    b_tracking = compute_b_tracking_diagnostic(panel, styles_z, mcap_circ, sample_start_idx, sample_end_idx)
    t_pre1 = time.perf_counter()
    pre_elapsed = t_pre1 - t_pre0
    print(f"[preprocess] elapsed={pre_elapsed:.1f}s signal_diag={json.dumps(alpha_res['signal_diag'], ensure_ascii=False)}", flush=True)

    scenarios = run_manifest["scenarios_planned"]
    results_by_id: dict[str, dict] = {}
    summaries: list[dict] = []
    all_daily = []
    all_rebs = []
    all_infeas = []
    all_relax = []
    scenario_wall_times = {}

    shared_b_cache: dict[int, dict] = {}
    for idx_s, sc in enumerate(scenarios, 1):
        ts0 = time.perf_counter()
        out = run_scenario(panel, styles_z, alpha_pred, mcap_circ, sc, sample_start_idx, sample_end_idx,
                           shared_b_cache=shared_b_cache)
        dt = time.perf_counter() - ts0
        scenario_wall_times[sc["scenario_id"]] = dt
        results_by_id[sc["scenario_id"]] = out
        summaries.append(out["summary"])
        for r in out["daily_rows"]:
            all_daily.append({"scenario_id": sc["scenario_id"], **r})
        all_rebs.extend(out["rebalance_records"])
        all_infeas.extend(out["infeasible_events"])
        all_relax.extend(out["relax_events"])
        s = out["summary"]
        print(f"[{idx_s:02d}/{len(scenarios)}] {sc['scenario_id']} wall={dt:.2f}s "
              f"ann_ex_geom={s['ann_excess_geom']:.3f} ann_TO_oneway={s['ann_turnover_oneway_x126']:.1f} "
              f"ann_TO_twoleg={s['ann_turnover_twoleg_x126']:.1f} hold={s['holdings_count_all_rebalances']['mean']:.1f} "
              f"infeas={s['n_infeasible_base']} fallback={s['n_fallback_hold_prev']} mean_lp_ms={s['mean_lp_solve_ms']:.1f}", flush=True)

    # Locate manual & relax pairs (bounds scenario with tradable_sim body lam_opt=0.005 decoupled)
    b_pair_sid = next(s["scenario_id"] for s in scenarios if s["cost_mode"] == "decoupled" and s["sim"] == "tradable_sim"
                      and s["band_mode"] == "body" and abs(s["lam_opt"] - 0.005) < 1e-12 and s["arm"] == "bounds")

    # Write Parquet & JSON data artifacts
    pl.DataFrame(all_daily).write_parquet(tmp_app_dir / "daily_nav.parquet")
    pl.DataFrame(all_rebs).write_parquet(tmp_app_dir / "rebalance_records.parquet")
    (tmp_app_dir / "infeasible_events.json").write_text(json.dumps(all_infeas, ensure_ascii=False, indent=2), encoding="utf-8")
    (tmp_app_dir / "relax_events.json").write_text(json.dumps(all_relax, ensure_ascii=False, indent=2), encoding="utf-8")

    # Independent recompute check from saved Parquet daily_nav (recompute check per #406 / #405 spirit)
    df_back = pl.read_parquet(tmp_app_dir / "daily_nav.parquet")
    recompute_check = {"passed": True, "per_scenario_checked": 0, "max_excess_nav_recompute_diff": 0.0, "max_ann_ex_arith_diff": 0.0}
    for s in summaries:
        sub = df_back.filter(pl.col("scenario_id") == s["scenario_id"]).sort("trade_date")
        nav = np.array(sub["nav"].to_list(), dtype=np.float64)
        bnav = np.array(sub["bench_nav_000905"].to_list(), dtype=np.float64)
        rp = np.array(sub["r_p"].to_list(), dtype=np.float64)
        rb = np.array(sub["r_b"].to_list(), dtype=np.float64)
        ex_end_diff = abs(float((nav / bnav)[-1]) - s["excess_nav_geom_end"])
        n_yrs = len(sub) / 252.0
        ann_geom_diff = abs(float((nav[-1] / bnav[-1]) ** (1.0 / n_yrs) - 1.0) - s["ann_excess_geom"])
        arith_diff = abs(float(np.mean(rp - rb) * 252.0) - s["ann_excess_arith_252"])
        recompute_check["max_excess_nav_recompute_diff"] = max(recompute_check["max_excess_nav_recompute_diff"], ex_end_diff)
        recompute_check["max_ann_ex_arith_diff"] = max(recompute_check["max_ann_ex_arith_diff"], arith_diff)
        recompute_check["per_scenario_checked"] += 1
    recompute_check["passed"] = bool(recompute_check["max_ann_ex_arith_diff"] < 1e-12 and recompute_check["max_excess_nav_recompute_diff"] < 1e-10)
    assert recompute_check["passed"], f"recompute check failed: {recompute_check}"

    total_elapsed = time.perf_counter() - t_start_wall
    meta = {
        "run_id": run_id,
        "input_snapshot_id": input_snapshot_id,
        "input_data_version": input_data_version,
        "preprocess_elapsed_sec": pre_elapsed,
        "total_elapsed_sec": total_elapsed,
    }
    overall_mean_lp_ms = float(np.mean([s["mean_lp_solve_ms"] for s in summaries]))
    metrics = {
        "schema_version": "factor_lp_prototype_report/v1",
        "issue": 407,
        "prototype_warning": "原型代理口径，非正式 report191 / CNE5-avail 业绩，非投资建议",
        "meta": meta,
        "run_manifest_ref": str(run_dir / "run_manifest.json"),
        "run_manifest_sha256": sha256_file(run_dir / "run_manifest.json"),
        "selfcheck_results": selfcheck,
        "style_meta": style_meta,
        "subset_meta": alpha_res["subset_meta"],
        "signal_diag": alpha_res["signal_diag"],
        "b_tracking_diagnostic": {k: v for k, v in b_tracking.items() if not k.endswith("_series")},
        "recompute_check": recompute_check,
        "overall_mean_lp_solve_ms": overall_mean_lp_ms,
        "scenario_wall_times_sec": scenario_wall_times,
        "scenarios": summaries,
    }
    (tmp_app_dir / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    (tmp_app_dir / "style_and_subset_manifests.json").write_text(json.dumps({"style_meta": style_meta, "subset_meta": alpha_res["subset_meta"]}, ensure_ascii=False, indent=2), encoding="utf-8")

    md_text, html_text = build_reports({
        "summaries": summaries,
        "results_by_id": results_by_id,
        "meta": meta,
        "signal_diag": alpha_res["signal_diag"],
        "b_tracking": b_tracking,
        "factor_ids": alpha_res["factor_ids"],
        "manual_pair": {
            "manual_scenario_id": "arm_manual_tradable_body_lam50bp_decoupled",
            "bounds_scenario_id": b_pair_sid,
            "relax_scenario_id": "arm_relax_tradable_body_lam50bp_decoupled",
        },
        "overall_mean_lp_ms": overall_mean_lp_ms,
    })
    (tmp_app_dir / "report.md").write_text(md_text, encoding="utf-8")
    (tmp_app_dir / "report.html").write_text(html_text, encoding="utf-8")

    # Write SHA256 manifest over all files currently in tmp_app_dir
    files_meta = []
    for fp in sorted(tmp_app_dir.iterdir()):
        if fp.is_file():
            files_meta.append({"path": fp.name, "bytes": fp.stat().st_size, "sha256": sha256_file(fp)})
    app_manifest = {
        "schema_version": "prototype_lp_application_manifest/v1",
        "run_id": run_id,
        "run_manifest_ref": str(run_dir / "run_manifest.json"),
        "run_manifest_sha256": sha256_file(run_dir / "run_manifest.json"),
        "input_data_version": input_data_version,
        "recompute_check_passed": recompute_check["passed"],
        "files": files_meta,
    }
    (tmp_app_dir / "manifest.json").write_text(json.dumps(app_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    final_app_dir = store_dir / "applications" / run_id
    assert not final_app_dir.exists(), f"target app dir already exists: {final_app_dir}"
    tmp_app_dir.rename(final_app_dir)  # atomic on same filesystem

    receipt = {
        "status": "completed",
        "run_id": run_id,
        "finished_at_utc": datetime.now(timezone.utc).isoformat(),
        "application_dir": str(final_app_dir),
        "manifest_sha256": sha256_file(final_app_dir / "manifest.json"),
        "recompute_check_passed": recompute_check["passed"],
        "total_elapsed_sec": total_elapsed,
    }
    (run_dir / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps({
        "run_id": run_id,
        "application_dir": str(final_app_dir),
        "report_html": str(final_app_dir / "report.html"),
        "report_md": str(final_app_dir / "report.md"),
        "total_elapsed_sec": round(total_elapsed, 2),
        "preprocess_elapsed_sec": round(pre_elapsed, 2),
        "recompute_check": recompute_check,
    }, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
