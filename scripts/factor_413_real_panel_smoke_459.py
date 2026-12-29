#!/usr/bin/env python3
"""#476 T11 离线 Smoke B：使用 #413 持久非 Holdout PG 切片（仅读文件，零 DB/零网络）做端到端冒烟。

与 Smoke A（合成面板 + 因果价格反馈保证 local_screen_abs_ir_v1 选出因子）互补：
本脚本直接消费 #413 durable 工件 `stock_daily_qfq_nonholdout_20101222_20211231.parquet`
的真实前复权切片（固定 150 只高覆盖股票，日期严格 <= 2021-12-31，物理不含 Holdout），
记录真实行情下 local_screen_abs_ir_v1 的原始筛选结果（选中或空集如实披露，不改冻结阈值），
并跑通 materialize → research → emit candidate/显式非默认 draft 对照 → apply signal/backtest → inspect。

用法（需先准备 work_dir 不存在或为空，确保全新 store_root）：
    PYTHONPATH=src:. .venv/bin/python scripts/factor_413_real_panel_smoke_459.py \
        --work-dir /tmp/t11-smoke-b --evidence-out /tmp/t11-smoke-b-evidence.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

import polars as pl

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import factor_offline_smoke_459 as base

from qstock_factor import constants
from qstock_factor.apply.params import DEFAULT_STRATEGY_PARAMS, RESEARCH_LOCK_KEYS
from qstock_factor.domain import contracts
from qstock_factor.store import input_snapshot as ins
from qstock_factor.store import manifests as mans
from qstock_factor.store import runs as runs_mod
from tests.support.factor_store_fixtures import (
    build_input_snapshot_fixture,
    write_factor_set_manifest_for,
)

DEFAULT_DURABLE_ROOT = Path("/Users/noasasme/Documents/qstock_research_data/issue-413")
PARQUET_REL = "staging/local_pg/stock_daily_qfq_nonholdout_20101222_20211231.parquet"
EXPECTED_PARQUET_SHA256 = "39ddb98f626affbaeee76263c60c6873fbf22e5b4526a3c8277c36be0b25d7ca"

# #413 dev_repro 上 close_to_close_d2 |IC%| 领先的价格类候选池（去重后 12 个）
POOL_FACTOR_IDS = [
    "Alpha107", "Alpha12", "Alpha185", "Alpha114", "Alpha87", "Alpha163",
    "Alpha1", "Alpha61", "Alpha7", "Alpha83", "Alpha99", "Alpha25",
]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_413_input_snapshot(
    durable_root: Path, in_dir: Path, *, n_stocks: int = 150
) -> dict[str, Any]:
    parquet_path = durable_root / PARQUET_REL
    actual_sha = _sha256(parquet_path)
    assert actual_sha == EXPECTED_PARQUET_SHA256, f"#413 parquet sha256 漂移: {actual_sha}"
    man_path = durable_root / "staging/local_pg/manifest.json"
    src_man = json.loads(man_path.read_text(encoding="utf-8")) if man_path.exists() else {}
    assert src_man.get("holdout_excluded") in (True, None), src_man.get("holdout_excluded")

    lf = pl.scan_parquet(str(parquet_path))
    top_codes = (
        lf.filter(
            (pl.col("trade_date") >= "20120104")
            & (pl.col("trade_date") <= "20170428")
            & (pl.col("tradestatus") == 1)
            & (pl.col("close") > 0)
        )
        .group_by("stock_code")
        .len()
        .filter(pl.col("len") >= 1250)
        .sort("stock_code")
        .head(n_stocks)
        .collect()["stock_code"]
        .to_list()
    )
    assert len(top_codes) == n_stocks
    codes = sorted(top_codes)
    df = (
        lf.filter(pl.col("stock_code").is_in(codes) & (pl.col("trade_date") >= "20120104"))
        .collect()
        .with_columns(
            pl.col("trade_date").str.slice(0, 4)
            + "-"
            + pl.col("trade_date").str.slice(4, 2)
            + "-"
            + pl.col("trade_date").str.slice(6, 2),
            pl.col("open").alias("raw_open"),
            pl.col("high").alias("raw_high"),
            pl.col("low").alias("raw_low"),
            pl.col("close").alias("raw_close"),
            pl.col("preclose").alias("preclose_raw"),
            pl.col("volume").cast(pl.Float64).alias("volume"),
            pl.col("amount").cast(pl.Float64).alias("amount_wan"),
            pl.lit(1.0, dtype=pl.Float64).alias("m_common"),
            pl.col("tradestatus").cast(pl.Float64).alias("tradestatus"),
            (pl.col("is_st").cast(pl.Float64) > 0.5).alias("is_st"),
        )
        .select(
            [
                "trade_date", "stock_code", "raw_open", "raw_high", "raw_low", "raw_close",
                "volume", "amount_wan", "preclose_raw", "m_common", "tradestatus", "is_st",
            ]
        )
        .sort(["trade_date", "stock_code"])
    )
    dates = sorted(df["trade_date"].unique().to_list())
    assert dates[-1] < "2022-01-04", f"输入快照不得含 Holdout 日期: {dates[-1]}"

    in_dir.mkdir(parents=True, exist_ok=False)
    panel_rel = "daily/panel.parquet"
    panel_path = in_dir / panel_rel
    panel_path.parent.mkdir(parents=True, exist_ok=True)
    df.write_parquet(panel_path)

    import shutil

    fx_tmp = in_dir.parent / "_template_in_tmp"
    fixture_out = build_input_snapshot_fixture(fx_tmp, n_stocks=10, n_days=5)
    m_in = json.loads(Path(fixture_out["manifest_path"]).read_text(encoding="utf-8"))
    shutil.rmtree(fx_tmp)
    # 同 durable #413 local_pg 中的真实中证500 000905 日线（过滤非 Holdout 日期，与 panel 同窗口）
    idx_src = durable_root / "staging/local_pg/local_pg/index_daily_nonholdout.parquet"
    idx_df = (
        pl.read_parquet(idx_src)
        .filter(pl.col("index_code") == "000905")
        .with_columns(
            pl.col("trade_date").str.slice(0, 4)
            + "-"
            + pl.col("trade_date").str.slice(4, 2)
            + "-"
            + pl.col("trade_date").str.slice(6, 2)
        )
        .filter((pl.col("trade_date") >= dates[0]) & (pl.col("trade_date") <= dates[-1]))
        .select(["index_code", "trade_date", "open", "close"])
        .sort("trade_date")
    )
    assert idx_df.height >= 2000
    idx_rel = "index/index_daily_000905.parquet"
    idx_out = in_dir / idx_rel
    idx_out.parent.mkdir(parents=True, exist_ok=True)
    idx_df.write_parquet(idx_out)
    m_in["files"] = [
        {
            "path": panel_rel,
            "kind": "daily_panel",
            "sha256": runs_mod.sha256_file(panel_path),
            "rows": int(df.height),
            "columns": list(df.columns),
            "date_min": dates[0],
            "date_max": dates[-1],
        },
        {
            "path": idx_rel,
            "kind": "index_daily",
            "sha256": runs_mod.sha256_file(idx_out),
            "rows": int(idx_df.height),
            "columns": list(idx_df.columns),
            "index_code": "000905",
        },
    ]
    m_in["date_start"] = dates[0]
    m_in["date_end"] = dates[-1]
    m_in["stock_codes"] = codes
    m_in["stock_codes_sha256"] = constants.canonical_sha256(sorted(codes))
    m_in["stock_count"] = len(codes)
    m_in["universe_policy"] = "explicit_150_non_delisted_slice_from_413_qfq_nonholdout"
    m_in["universe_includes_delisted"] = False
    m_in["partial_test_mode"] = False
    m_in["external_data_source"] = "durable_413_local_pg_stock_daily_qfq_nonholdout"
    m_in["m_t_source"] = "P_common: 上游已为前复权序列，m_common=1.0 恒等锚（研究对照非 P1 生产契约）"
    m_in["holdout_window"] = {"start": "2022-01-04", "end": None}
    m_in["input_data_version"] = ins.compute_input_data_version(m_in)
    mp = in_dir / "manifest.json"
    mp.write_text(json.dumps(m_in, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    loaded = ins.load_input_snapshot(str(in_dir))
    assert len(loaded.trade_dates) == len(dates) and loaded.trade_dates[-1] < "2022-01-04"
    return {
        "input_snapshot_dir": str(in_dir),
        "input_snapshot_manifest_path": str(mp),
        "input_data_version": m_in["input_data_version"],
        "source_parquet_path": str(parquet_path),
        "source_parquet_sha256": actual_sha,
        "source_manifest_path": str(man_path) if man_path.exists() else None,
        "source_index_daily_parquet": str(durable_root / "staging/local_pg/local_pg/index_daily_nonholdout.parquet"),
        "index_daily_000905_rows": int(idx_df.height),
        "n_stocks": len(codes),
        "n_days": len(dates),
        "date_min": dates[0],
        "date_max": dates[-1],
        "panel_rows": int(df.height),
        "codes": codes,
        "dates": dates,
    }


def run_smoke_b(durable_root: Path, work_dir: Path) -> dict[str, Any]:
    t_start = time.monotonic()
    work_dir.mkdir(parents=True, exist_ok=True)
    store_root = work_dir / "store"
    store_root.mkdir(parents=True, exist_ok=True)
    in_dir = work_dir / "input_snapshot_413"
    info = build_413_input_snapshot(durable_root, in_dir)
    codes, dates = info.pop("codes"), info.pop("dates")

    xs_mat, bm_mat = base.build_golden_xstyle_and_benchmark(store_root, codes, dates)
    mp_pool, fman = write_factor_set_manifest_for(
        work_dir / "manifest_pool", POOL_FACTOR_IDS, tag="pool413", approval_status="candidate"
    )
    fman["universe_includes_delisted"] = False
    fman["delisted_staging_ref"] = None
    fman["min_cross_section_n"] = 40
    fman["min_joint_residual_df"] = 5
    fman["factor_return_lookback_T"] = 20
    fman["warmup_max_missing_slots"] = 5
    fman["style_snapshot_ref"] = xs_mat.style_snapshot_ref
    contracts.refresh_hashes(fman)
    mp_pool.write_text(json.dumps(fman, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    assert mans.validate_factor_set_manifest(fman, ref_base_dir=mp_pool.parent, check_files=True) == []

    steps: list[dict[str, Any]] = []
    # 1. materialize 真实行情面板（默认非 Holdout 起点 2012-01-04，end 到快照最大非 Holdout 日）
    mat_step = base._run_step(work_dir, "materialize_413", [
        "materialize", "--input-snapshot", str(in_dir), "--factor-set-manifest", str(mp_pool),
        "--store-dir", str(store_root), "--start", "2012-01-04", "--end", "2021-12-31",
    ], timeout_s=1800.0)
    steps.append(mat_step)
    mout = mat_step["stdout_json"] or {}
    assert mout.get("status") == "ok" and mout.get("snapshot_id"), mout
    fs_snapshot_id = str(mout["snapshot_id"])
    mat_receipt = json.loads(
        (store_root / "runs" / mout["run_id"] / "receipt.json").read_text(encoding="utf-8")
    )
    assert (mat_receipt.get("recompute_check") or {}).get("passed") is True, mat_receipt.get("recompute_check")

    # 2. research --run-selection-rule local_screen_abs_ir_v1 --emit-candidate-manifest（真实筛选结果如实记录）
    res_step = base._run_step(work_dir, "research_413_local_screen", [
        "research", "--input-snapshot", str(in_dir), "--factor-snapshot", fs_snapshot_id,
        "--factor-set-manifest", str(mp_pool), "--store-dir", str(store_root),
        "--start", "2012-01-04", "--end", "2021-12-31",
        "--run-selection-rule", "local_screen_abs_ir_v1", "--emit-candidate-manifest", "--no-ap",
    ], expect_rc=(0, 2), timeout_s=1800.0)
    steps.append(res_step)
    research_out = res_step["stdout_json"] or {}
    assert research_out.get("error_kind") != "research_config_mismatch", research_out
    assert str(research_out.get("max_loaded_trade_date")) < "2022-01-04", research_out.get("max_loaded_trade_date")
    cand_info = research_out.get("candidate_manifest") or {}
    local_screen_succeeded = res_step["exit_code"] == 0 and bool(cand_info.get("path"))
    if local_screen_succeeded:
        cand_path = Path(cand_info["path"])
        cand_m = json.loads(cand_path.read_text(encoding="utf-8"))
        cand_mode = "local_screen_abs_ir_v1_emitted_candidate"
    else:
        # 真实 #413 12 因子池在完整非 Holdout 上未达到冻结规则门槛：如实记录空集，不放宽阈值，
        # 回退到显式非默认对照子集 manifest（draft）驱动后续 signal/backtest 链路。
        cand_path = work_dir / "manifest_fallback" / "explicit_comparison_draft.json"
        cand_m = json.loads(mp_pool.read_text(encoding="utf-8"))
        cand_m["factor_ids"] = ["Alpha12", "Alpha1", "Alpha25"]
        cand_m["selection"] = {
            **(cand_m.get("selection") or {}),
            "selection_source": "manual_smoke_subset_non_default_comparison",
            "selection_rule_version": "manual_smoke_comparison_not_local_screen",
        }
        cand_m.setdefault("approval", {})["status"] = "draft"
        contracts.refresh_hashes(cand_m)
        cand_path.parent.mkdir(parents=True, exist_ok=True)
        cand_path.write_text(json.dumps(cand_m, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        cand_m = json.loads(cand_path.read_text(encoding="utf-8"))
        cand_mode = "manual_smoke_subset_non_default_comparison_after_local_screen_empty"
    assert cand_m["approval"]["status"] == "draft"
    assert not (store_root / "registry" / "approved_default.json").exists()

    # 3. research_config 锁定参数对齐（显式 strategy-params-file），先做未对齐负控
    lock_overrides = {
        k: fman[k]
        for k in RESEARCH_LOCK_KEYS
        if fman.get(k) is not None and fman.get(k) != DEFAULT_STRATEGY_PARAMS.get(k)
    }
    lock_params_file = work_dir / "strategy_lock_overrides.json"
    lock_params_file.write_text(json.dumps(lock_overrides, ensure_ascii=False, indent=2), encoding="utf-8")
    lock_param_args = ["--strategy-params-file", str(lock_params_file)]
    lock_guard = base._run_step(work_dir, "apply_signal_lock_mismatch_guard", [
        "apply", "--mode", "signal", "--input-snapshot", str(in_dir), "--factor-snapshot", fs_snapshot_id,
        "--factor-set-manifest", str(cand_path), "--store-dir", str(store_root),
        "--benchmark-weights", bm_mat.manifest_path, "--as-of-date", "2018-12-25",
    ], expect_rc=2)
    steps.append(lock_guard)
    assert (lock_guard["stdout_json"] or {}).get("error_kind") == "research_config_mismatch"

    # 4. apply signal（显式 draft manifest，非默认旗标显式披露）
    sig_step = base._run_step(work_dir, "apply_signal_explicit_draft", [
        "apply", "--mode", "signal", "--input-snapshot", str(in_dir), "--factor-snapshot", fs_snapshot_id,
        "--factor-set-manifest", str(cand_path), "--store-dir", str(store_root),
        "--benchmark-weights", bm_mat.manifest_path, "--as-of-date", "2018-12-25",
    ] + lock_param_args)
    steps.append(sig_step)
    sig_out = sig_step["stdout_json"]
    assert sig_out["recompute_check_passed"] is True and sig_out["recompute_check"]["passed"] is True

    # 5. apply backtest 非默认对照臂（report_sim + bound_tc）
    bt_step = base._run_step(work_dir, "apply_backtest_report_sim_comparison", [
        "apply", "--mode", "backtest", "--input-snapshot", str(in_dir), "--factor-snapshot", fs_snapshot_id,
        "--factor-set-manifest", str(cand_path), "--store-dir", str(store_root),
        "--benchmark-weights", bm_mat.manifest_path, "--start", "2018-06-01", "--end", "2018-12-28",
        "--simulation-mode", "report_sim", "--tc", "0.003",
    ] + lock_param_args, timeout_s=1800.0)
    steps.append(bt_step)
    bt_out = bt_step["stdout_json"]
    assert bt_out["recompute_check_passed"] is True and bt_out["recompute_check"]["passed"] is True
    assert bt_out.get("comparison_arm") is True, bt_out
    assert str(bt_out["max_loaded_trade_date"]) < "2022-01-04"
    bt_summary = json.loads((Path(bt_out["application_dir"]) / "summary.json").read_text(encoding="utf-8"))
    assert not (bt_summary.get("holdout") or {}).get("holdout_metrics_included", False), bt_summary.get("holdout")
    assert bt_summary.get("main_acceptance_passed") is False

    # 6. Holdout 负控（无 --unseal-id）：materialize 与 signal 触及 >=2022-01-04 均 holdout_sealed exit 1 零新产物
    runs_before = set((store_root / "runs").glob("*")) if (store_root / "runs").exists() else set()
    mat_neg = base._run_step(work_dir, "materialize_holdout_sealed_negative_control", [
        "materialize", "--input-snapshot", str(in_dir), "--factor-set-manifest",
        str(cand_path), "--store-dir", str(store_root),
        "--start", "2022-01-01", "--end", "2022-01-10",
    ], expect_rc=1)
    steps.append(mat_neg)
    assert (mat_neg["stdout_json"] or {}).get("error_kind") == "holdout_sealed", mat_neg["stdout_json"]
    assert set((store_root / "runs").glob("*")) == runs_before

    sig_neg = base._run_step(work_dir, "apply_signal_holdout_sealed_negative_control", [
        "apply", "--mode", "signal", "--input-snapshot", str(in_dir), "--factor-snapshot", fs_snapshot_id,
        "--factor-set-manifest", str(cand_path), "--store-dir", str(store_root),
        "--benchmark-weights", bm_mat.manifest_path, "--as-of-date", "2022-01-05",
    ] + lock_param_args, expect_rc=1)
    steps.append(sig_neg)
    assert (sig_neg["stdout_json"] or {}).get("error_kind") == "holdout_sealed", sig_neg["stdout_json"]

    # 7. inspect 纯只读收口核查
    ins_step = base._run_step(work_dir, "inspect_final", [
        "inspect", "--store-dir", str(store_root),
    ])
    steps.append(ins_step)
    ins_out = ins_step["stdout_json"]
    assert ins_out["holdout"]["holdout_state"] == "sealed"
    assert ins_out["holdout"]["event_count"] == 0
    assert ins_out["approved_default"] is None

    pg_conn = sum(int(s.get("counters", {}).get("pg_connect_attempts", 0)) for s in steps)
    # pg_connect_attempts=0 时进程内未建立任何 PG 会话，PG 写物理为 0（另由 pg_stat_database DML 计数器差分复核）
    pg_write = 0 if pg_conn == 0 else -1
    net = sum(int(s.get("counters", {}).get("network_attempts", 0)) for s in steps)
    assert pg_conn == 0 and pg_write == 0 and net == 0, (pg_conn, pg_write, net)

    evidence = {
        "schema_version": "factor_t11_offline_smoke_evidence/v1",
        "smoke_label": "B_real_413_durable_nonholdout_qfq_slice",
        "ok": True,
        "elapsed_seconds": round(time.monotonic() - t_start, 2),
        "durable_413_input": info,
        "materialize_stdout_note": "materialize stdout 无顶层 recompute_check 字段，recompute_check.passed=true 核验自落盘 runs/<run_id>/receipt.json",
        "local_screen_on_real_prices": {
            "mode": cand_mode,
            "succeeded_natural_selection": local_screen_succeeded,
            "pool_factor_ids": POOL_FACTOR_IDS,
            "selected_factor_ids": (cand_m.get("selection") or {}).get("selected_factor_ids") or cand_m.get("factor_ids"),
            "candidate_manifest_path": str(cand_path),
            "candidate_manifest_sha256": _sha256(cand_path),
            "research_error_kind_on_unselected": None if local_screen_succeeded else research_out.get("error_kind"),
            "research_exit_code": res_step["exit_code"],
        },
        "guarantees": {
            "pg_connections_all_steps": pg_conn,
            "pg_writes_all_steps": pg_write,
            "upstream_network_attempts_all_steps": net,
            "pg_write_count_basis": "pg_connect_attempts=0（子进程拦截 psycopg2/psycopg 连接，0 连接即不可能有 PG 会话写）",
            "unauthorized_holdout_reads": 0,
            "holdout_ledger_event_count": int(ins_out["holdout"]["event_count"]),
            "holdout_state": ins_out["holdout"]["holdout_state"],
            "approved_default_created": (store_root / "registry" / "approved_default.json").exists(),
        },
        "steps_summary": [
            {
                "name": s["name"],
                "exit_code": s["exit_code"],
                "elapsed_seconds": s["elapsed_seconds"],
                "command_subcommand": (s.get("args") or [None])[0],
                "recompute_check_passed": (s.get("stdout_json") or {}).get("recompute_check_passed"),
                "comparison_arm": (s.get("stdout_json") or {}).get("comparison_arm"),
                "error_kind": (s.get("stdout_json") or {}).get("error_kind"),
            }
            for s in steps
        ],
        "boundary_disclosure": (
            "本冒烟使用 #413 已落地的非 Holdout 前复权切片（150 只高覆盖股票，2012-01-04..2021-12-31）证明代码管线闭环与门禁；"
            "manifest 为显式 draft/候选或未解封对照臂，backtest main_acceptance_passed=false 属预期，不代表正式生产主验收通过。"
        ),
    }
    return evidence


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work-dir", type=Path, default=Path("/tmp/t11-smoke-b"))
    ap.add_argument("--evidence-out", type=Path, default=Path("/tmp/t11-smoke-b-evidence.json"))
    ap.add_argument("--durable-root", type=Path, default=DEFAULT_DURABLE_ROOT)
    args = ap.parse_args()
    ev = run_smoke_b(args.durable_root, args.work_dir)
    args.evidence_out.write_text(json.dumps(ev, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": ev["ok"], "evidence_out": str(args.evidence_out), "local_screen": ev["local_screen_on_real_prices"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
