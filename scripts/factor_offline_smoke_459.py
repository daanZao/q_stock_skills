#!/usr/bin/env python3
"""Spec #459 T11 (#476) 全离线端到端冒烟（真实 CLI 子进程 + 硬隔离计数）。

用法（在仓库根目录，使用装有 factor extra 的解释器）：
    .venv/bin/python scripts/factor_offline_smoke_459.py --work-dir /tmp/qstock459-smoke --report-json /tmp/smoke.json

硬隔离保证（对每个子进程强制执行并落计数）：
- 任何 `psycopg2.connect` / `psycopg.connect` 调用立即抛错并计入 `pg_connect_attempts`（因此 PG 连接数与 PG 写入数均为 0）；
- 任何 `socket.socket.connect` / `socket.create_connection` 调用立即抛错并计入 `network_attempts`（因此上游证券请求数为 0）；
- 非解封运行下验证 Holdout 硬截断与账本零事件，另以负控命令验证越界请求返回 `holdout_sealed` 且零指标落盘。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
SRC_DIR = str(REPO_ROOT / "src")

import numpy as np
import polars as pl
import pyarrow.parquet as pq

from qstock_factor import constants
from qstock_factor.domain import contracts
from qstock_factor.risk.benchmark import (
    MODE_L1,
    BenchmarkWeightsResult,
    write_benchmark_weights_artifact,
)
from qstock_factor.risk.x_style_store import (
    NO_RESCORE_NOTE,
    XStyleComputation,
    write_x_style_artifact,
)
from qstock_factor.store import input_snapshot as ins
from qstock_factor.store import manifests as mans
from qstock_factor.store import runs as runs_mod
from tests.support.factor_store_fixtures import (
    build_input_snapshot_fixture,
    write_factor_set_manifest_for,
)

# 选择价格成交量类 GTJA 因子池；通过两轮价格反馈使 dev_repro 上至少 1 个因子真实 IR 达线（不改筛选阈值）。
SMOKE_FACTOR_IDS = ["Alpha2", "Alpha18", "Alpha54", "Alpha6"]
SW_SAMPLE_CODES = [
    "110000", "220000", "240000", "270000", "280000", "330000",
    "340000", "350000", "360000", "370000", "410000", "420000",
]

BOOTSTRAP = r'''
import atexit, json, os, socket, sys

counters = {"pg_connect_attempts": 0, "network_attempts": 0, "network_targets": []}

def _flush():
    path = os.environ["QSTOCK_SMOKE_COUNTER_FILE"]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(counters, f, ensure_ascii=False)

atexit.register(_flush)

def _forbid_pg(*args, **kwargs):
    counters["pg_connect_attempts"] += 1
    _flush()
    raise RuntimeError("smoke_forbidden_pg_connect: 离线冒烟禁止任何 PG 连接")

def _forbid_net(*args, **kwargs):
    counters["network_attempts"] += 1
    target = repr(args[:2])
    if target not in counters["network_targets"]:
        counters["network_targets"].append(target)
    _flush()
    raise RuntimeError("smoke_forbidden_network_connect: 离线冒烟禁止任何外部网络连接")

import psycopg2
psycopg2.connect = _forbid_pg
try:
    import psycopg  # type: ignore[import-not-found]
    psycopg.connect = _forbid_pg
except ImportError:
    pass
socket.socket.connect = _forbid_net
socket.create_connection = _forbid_net

from qstock_factor.cli import main as qcli_main
rc = qcli_main(sys.argv[1:])
_flush()
sys.exit(0 if rc is None else int(rc))
'''


def _biz_dates(start: str, end: str) -> list[str]:
    d0 = date.fromisoformat(start)
    d1 = date.fromisoformat(end)
    out: list[str] = []
    cur = d0
    while cur <= d1:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def _write_input_snapshot(in_dir: Path, codes: list[str], all_dates: list[str], log_ret_mat: np.ndarray) -> Path:
    """把对数收益矩阵写回未复权日线价格（open 递推、close=open*日内比）并更新封板 manifest。"""
    n_stocks = len(codes)
    t_len = len(all_dates)
    raw_open = np.zeros((t_len, n_stocks), dtype=float)
    raw_open[0] = 20.0
    for t in range(1, t_len):
        raw_open[t] = raw_open[t - 1] * np.exp(np.clip(log_ret_mat[t], -0.08, 0.08))
    prev_close = np.vstack([np.full((1, n_stocks), 20.0), raw_open[:-1]])
    rows: list[dict[str, Any]] = []
    for ti, d in enumerate(all_dates):
        for j in range(n_stocks):
            o = float(raw_open[ti, j])
            c = float(o * math.exp(float(log_ret_mat[ti, j]) * 0.35))
            rows.append({
                "trade_date": d, "stock_code": codes[j],
                "raw_open": o, "raw_high": max(o, c) * 1.005, "raw_low": min(o, c) * 0.995,
                "raw_close": c, "volume": 1_500_000.0 + 100_000.0 * math.sin(ti * 0.13 + j * 0.7),
                "amount_wan": (1_500_000.0 + 100_000.0 * math.sin(ti * 0.13 + j * 0.7)) * c / 10000.0,
                "preclose_raw": float(prev_close[ti, j]), "m_common": 1.0, "tradestatus": 1.0, "is_st": False,
            })
    panel_rel = "panel/daily.parquet"
    pdf = pl.DataFrame(rows).sort(["trade_date", "stock_code"])
    (in_dir / panel_rel).parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pdf.to_arrow(), in_dir / panel_rel, compression="zstd")

    ind_rel = "sw_industry_class/industry.parquet"
    ind_df = pl.DataFrame([
        {
            "stock_code": c, "board_code": SW_SAMPLE_CODES[j % len(SW_SAMPLE_CODES)],
            "effective_date": "2010-01-01", "in_date": "2010-01-01", "source_system": "sw",
        }
        for j, c in enumerate(codes)
    ])
    (in_dir / ind_rel).parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(ind_df.to_arrow(), in_dir / ind_rel, compression="zstd")

    nc_rel = "namechange/namechange.parquet"
    nc_df = pl.DataFrame(
        [],
        schema={
            "ts_code": pl.String, "name": pl.String, "start_date": pl.String,
            "end_date": pl.String, "ann_date": pl.String, "change_reason": pl.String,
        },
    )
    (in_dir / nc_rel).parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(nc_df.to_arrow(), in_dir / nc_rel, compression="zstd")

    cal_rel = "trade_calendar/calendar.parquet"
    cal_df = pl.DataFrame({"trade_date": all_dates, "is_open": [True] * len(all_dates)})
    (in_dir / cal_rel).parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(cal_df.to_arrow(), in_dir / cal_rel, compression="zstd")

    idx_rel = "index_daily/index_daily.parquet"
    b_close = np.full(len(all_dates), 6000.0)
    for i in range(1, len(all_dates)):
        b_close[i] = b_close[i - 1] * (1.0 + 0.0002 * math.sin(i * 0.17))
    idx_df = pl.DataFrame({
        "index_code": ["000905"] * len(all_dates), "trade_date": all_dates, "close": b_close.tolist(),
    })
    (in_dir / idx_rel).parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(idx_df.to_arrow(), in_dir / idx_rel, compression="zstd")

    m_path = in_dir / "manifest.json"
    m = json.loads(m_path.read_text(encoding="utf-8"))
    m["partial_test_mode"] = False
    m["date_start"] = all_dates[0]
    m["date_end"] = all_dates[-1]
    m["universe_codes_sha256"] = constants.canonical_sha256(sorted(codes))
    m["files"] = [
        {"path": panel_rel, "rows": pdf.height, "sha256": runs_mod.sha256_file(in_dir / panel_rel),
         "columns": pdf.columns, "kind": "daily_panel", "date_start": all_dates[0], "date_end": all_dates[-1]},
        {"path": ind_rel, "rows": ind_df.height, "sha256": runs_mod.sha256_file(in_dir / ind_rel),
         "columns": ind_df.columns, "kind": "sw_industry_class"},
        {"path": nc_rel, "rows": nc_df.height, "sha256": runs_mod.sha256_file(in_dir / nc_rel),
         "columns": nc_df.columns, "kind": "namechange"},
        {"path": cal_rel, "rows": cal_df.height, "sha256": runs_mod.sha256_file(in_dir / cal_rel),
         "columns": cal_df.columns, "kind": "trade_calendar"},
        {"path": idx_rel, "rows": idx_df.height, "sha256": runs_mod.sha256_file(in_dir / idx_rel),
         "columns": idx_df.columns, "kind": "index_daily"},
    ]
    m["row_counts"] = {
        "daily_panel": pdf.height, "sw_industry_class": ind_df.height, "namechange": nc_df.height,
        "trade_calendar": cal_df.height, "index_daily": idx_df.height,
    }
    m["input_data_version"] = ins.compute_input_data_version(m)
    m_path.write_text(json.dumps(m, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    ins.load_input_snapshot(str(in_dir))
    return m_path


def _run_step(
    work_dir: Path, name: str, args: list[str], *, expect_rc: int | tuple[int, ...] = 0, timeout_s: float = 900.0,
) -> dict[str, Any]:
    counter_file = work_dir / "counters" / f"{name}.json"
    counter_file.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PYTHONPATH"] = SRC_DIR + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["QSTOCK_SMOKE_COUNTER_FILE"] = str(counter_file)
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-c", BOOTSTRAP, *args],
        capture_output=True, text=True, env=env, timeout=timeout_s, check=False,
    )
    elapsed = round(time.monotonic() - t0, 3)
    counters = json.loads(counter_file.read_text(encoding="utf-8")) if counter_file.exists() else {}
    out: dict[str, Any] | None = None
    stdout_text = proc.stdout.strip()
    if stdout_text:
        try:
            out = json.loads(stdout_text.splitlines()[-1])
        except json.JSONDecodeError:
            try:
                out = json.loads(stdout_text)
            except json.JSONDecodeError:
                out = None
    allowed_rcs = expect_rc if isinstance(expect_rc, tuple) else (expect_rc,)
    if proc.returncode not in allowed_rcs:
        raise AssertionError(
            f"步骤 {name} exit={proc.returncode} != {expect_rc}\n"
            f"args={args}\nstdout={stdout_text[-2000:]}\nstderr={proc.stderr[-2000:]}"
        )
    if counters.get("pg_connect_attempts", 0) != 0 or counters.get("network_attempts", 0) != 0:
        raise AssertionError(f"步骤 {name} 触发隔离计数: {counters}")
    return {
        "name": name,
        "args": args,
        "exit_code": proc.returncode,
        "elapsed_seconds": elapsed,
        "counters": counters,
        "stdout_json": out,
        "stderr_tail": proc.stderr[-800:] if proc.stderr else "",
    }


def build_golden_xstyle_and_benchmark(store_root: Path, codes: list[str], dates: list[str]):
    n_stocks = len(codes)
    # 基准权重与风险暴露（离线合成 L1 金标）
    xs_rng = np.random.default_rng(7)
    comp = XStyleComputation(
        trade_dates=tuple(dates),
        stock_codes=tuple(codes),
        risk_model_version=constants.RISK_MODEL_AVAIL,
        style_columns=list(constants.STYLE_9),
        x_style=xs_rng.normal(0.0, 1.0, size=(len(dates), n_stocks, 9)),
        size_missing_mask=np.zeros((len(dates), n_stocks), dtype=bool),
        style_missing_mask=np.zeros((len(dates), n_stocks, 9), dtype=bool),
        style_missing_sources=[[[] for _ in range(n_stocks)] for _ in range(len(dates))],
        anchors=[
            {
                "P_ref": 1.0, "FY_ref": 1.0, "P_ref_coverage": 1.0, "FY_ref_coverage": 1.0,
                "statutory_P_ref": 1.0, "statutory_FY_ref": 1.0,
            }
            for _ in dates
        ],
        audit={
            "fixture": "t11_smoke",
            "size_total_mv_coverage_daily": [1.0] * len(dates),
            "size_missing_codes_by_warning_day": {},
            "style_coverage_daily": [{st: 1.0 for st in constants.STYLE_9} for _ in dates],
        },
    )
    comp.audit.update({
        "version_observation_mode": "single_f_ann_date_observed_only",
        "restatement_bias": "possible_unobserved_in_place_revision",
        "report_type_priority": ["1"],
        "raw_weights": {}, "effective_weights": {}, "omitted_subfactors": [],
        "analyst_subfactors_status": "omitted_in_cne5_avail_report14", "cetop_proxy": "book_to_price",
        "cmra_variant": "cne5_cmra_v1", "ld_caliber": "std_residual",
        "ld_total_ncl_null_share": 0.0, "bank_leverage_disclosure": {}, "oth_eqt_tools_null_audit": {},
        "oth_eqt_tools_null_zero_assumption": "zero", "n_duplicate_key_conflicts": 0,
        "n_duplicate_key_conflicts_by_table": {}, "duplicate_same_key_rows_count": 0,
        "duplicate_value_conflict_count": 0, "beta_market_index_code": "000905",
        "report_anchor_strategy": "annual_fixed", "min_cov": 1.0, "descriptor_params": {},
        "platform_convention_note": "fixture", "rf_unit_assertion": "decimal",
        "rf_fallback_zero_day_count": 0, "rf_fallback_zero_days": [], "dirty_ret_count": 0,
        "warnings": [], "warning_counts": {}, "orthogonalizations_applied": [],
        "no_secondary_zscore_notice": NO_RESCORE_NOTE,
    })
    xs_mat = write_x_style_artifact(comp, store_dir=store_root)
    bw_arr = np.ones((len(dates), n_stocks), dtype=float) / n_stocks
    bwr = BenchmarkWeightsResult(
        trade_dates=tuple(dates), stock_codes=tuple(codes), weights=bw_arr,
        available=np.ones(len(dates), dtype=bool), benchmark_weight_mode=[MODE_L1] * len(dates),
        audit_rows=[
            {
                "trade_date": d, "benchmark_weight_mode": MODE_L1, "available": True,
                "anchor_date": d, "stale_anchor_days": 0, "benchmark_weight_coverage": 1.0, "sum_b": 1.0,
            }
            for d in dates
        ],
        mode_shares={MODE_L1: 1.0}, tracking_diagnostics={}, anchor_params={}, index_code_used="000905.SH",
        fallback_index_code_used=False, anchor_audit={}, disclosures={},
    )
    bm_mat = write_benchmark_weights_artifact(bwr, store_dir=store_root)
    return xs_mat, bm_mat


def run_smoke(work_dir: Path) -> dict[str, Any]:
    work_dir = work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    store_root = work_dir / "store"
    in_dir = work_dir / "input_snap"
    n_stocks = 60
    pre_dates = _biz_dates("2010-12-01", "2021-12-31")
    holdout_dates = _biz_dates("2022-01-04", "2022-01-14")
    all_dates = pre_dates + holdout_dates  # 物理含 Holdout 段，检验非解封硬截断

    fx = build_input_snapshot_fixture(in_dir, n_stocks=n_stocks, n_days=30, m_break=False, partial_test_mode=False)
    codes = sorted(fx["codes"])[:n_stocks]
    rng = np.random.default_rng(459476)
    base_log_ret = rng.normal(0.0003, 0.01, size=(len(all_dates), n_stocks))
    _write_input_snapshot(in_dir, codes, all_dates, base_log_ret)

    xs_mat, bm_mat = build_golden_xstyle_and_benchmark(store_root, codes, all_dates)

    mp, fman = write_factor_set_manifest_for(work_dir / "fman", SMOKE_FACTOR_IDS, tag="smoke", approval_status="candidate")
    fman["min_cross_section_n"] = 40
    fman["min_joint_residual_df"] = 5
    fman["factor_return_lookback_T"] = 20
    fman["warmup_max_missing_slots"] = 5
    fman["universe_includes_delisted"] = False
    fman["delisted_staging_ref"] = None
    fman["style_snapshot_ref"] = xs_mat.style_snapshot_ref
    contracts.refresh_hashes(fman)
    mp.write_text(json.dumps(fman, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    assert mans.validate_factor_set_manifest(fman, ref_base_dir=mp.parent, check_files=True) == []

    steps: list[dict[str, Any]] = []
    fs_snapshot_id: str | None = None
    fs_snapshot_dir: Path | None = None
    selected_ids: list[str] = []
    cand_path: Path | None = None
    research_step: dict[str, Any] | None = None

    # 真实 materialize + 因果价格反馈迭代，直到 dev_repro 真实 IR 筛选选出至少 1 个因子
    for attempt in range(1, 4):
        mat_name = f"materialize_attempt{attempt}"
        mat_step = _run_step(work_dir, mat_name, [
            "materialize", "--input-snapshot", str(in_dir), "--factor-set-manifest", str(mp),
            "--store-dir", str(store_root), "--start", "2010-12-01", "--end", "2021-12-31",
        ])
        steps.append(mat_step)
        mout = mat_step["stdout_json"] or {}
        assert mout.get("status") == "ok" and mout.get("snapshot_id"), mout
        fs_snapshot_id = str(mout["snapshot_id"])
        fs_snapshot_dir = Path(mout["snapshot_dir"])
        fs_manifest = json.loads((fs_snapshot_dir / "manifest.json").read_text(encoding="utf-8"))
        receipt = json.loads(
            (store_root / "runs" / str(mout["run_id"]) / "receipt.json").read_text(encoding="utf-8")
        )
        assert (receipt.get("recompute_check") or {}).get("passed") is True, receipt
        mat_step["receipt_recompute_check"] = receipt["recompute_check"]
        mat_step["note"] = "materialize stdout 不含 recompute_check_passed 顶层键；recompute_check.passed 记录于 runs/<run_id>/receipt.json 并已验证为 True"

        res_name = f"research_attempt{attempt}"
        res_step = _run_step(work_dir, res_name, [
            "research", "--input-snapshot", str(in_dir), "--factor-snapshot", fs_snapshot_id,
            "--factor-set-manifest", str(mp), "--store-dir", str(store_root),
            "--start", "2012-01-04", "--end", "2017-04-28",
            "--run-selection-rule", "local_screen_abs_ir_v1", "--emit-candidate-manifest", "--no-ap",
        ], expect_rc=(0, 2) if attempt < 3 else (0,))
        steps.append(res_step)
        if res_step["exit_code"] == 2:
            assert (res_step["stdout_json"] or {}).get("error_kind") == "invalid_arguments", res_step["stdout_json"]
        if res_step["exit_code"] == 0 and res_step["stdout_json"].get("recompute_check_passed") is True:
            research_step = res_step
            cm_info = (res_step["stdout_json"].get("candidate_manifest") or {})
            cand_path = Path(cm_info["path"])
            selected_ids = [str(x) for x in cm_info["factor_ids"]]
            break
        if attempt == 3:
            raise AssertionError(f"三轮后仍未选出因子: {res_step['stdout_json']}")

        # 未达线 → 读取刚物化的真实因子截面构造下一轮因果价格（第 1 轮 expect_rc 容许筛选 0 选中退出）
        shards = []
        for ent in fs_manifest["files"]:
            sp = fs_snapshot_dir / ent["path"]
            if not sp.name.endswith(".parquet"):
                continue
            cols = pl.read_parquet_schema(sp).names()
            if "Alpha18" in cols:
                shards.append(pl.read_parquet(sp, columns=["trade_date", "stock_code", "Alpha18"]))
        fdf = (
            pl.concat(shards, how="vertical_relaxed")
            .unique(subset=["trade_date", "stock_code"], keep="first")
            .sort(["trade_date", "stock_code"])
        )
        alpha_name = "Alpha18"  # 纯价格 5 日动量 CLOSE/DELAY(CLOSE,5)，因果反馈驱动未来开盘收益
        alpha_wide = fdf.pivot(index="trade_date", on="stock_code", values=alpha_name).sort("trade_date")
        # 对齐日期（因子 trade_date 为 Date，input all_dates 为 ISO 字符串）
        a_map = {
            str(r["trade_date"])[:10]: np.array([r[c] if r.get(c) is not None else np.nan for c in codes], dtype=float)
            for r in alpha_wide.to_dicts()
        }
        z_mat = np.zeros_like(base_log_ret)
        prev_valid = np.zeros(n_stocks)
        for ti, d in enumerate(all_dates):
            raw_vec = a_map.get(d)
            if raw_vec is not None:
                valid = np.isfinite(raw_vec)
                filled = np.where(valid, raw_vec, float(np.mean(raw_vec[valid])) if valid.any() else 0.0)
                mu = float(np.mean(filled))
                sd = float(np.std(filled)) or 1.0
                prev_valid = (filled - mu) / sd
            z_mat[ti] = prev_valid
        # log_ret_mat[ti] = log(open[ti]/open[ti-1])，而 d=2 收益为 open[t0+2]/open[t0+1]-1 → ti = t0+2
        target_log_ret = np.zeros_like(base_log_ret)
        for ti in range(2, len(all_dates)):
            target_log_ret[ti] = 0.04 * z_mat[ti - 2] + 0.003 * rng.normal(0.0, 1.0, size=n_stocks)
        _write_input_snapshot(in_dir, codes, all_dates, target_log_ret)

    assert research_step is not None and cand_path is not None and fs_snapshot_id is not None
    assert selected_ids, "候选 manifest factor_ids 为空"

    cand_manifest = json.loads(cand_path.read_text(encoding="utf-8"))
    assert cand_manifest["approval"]["status"] == "draft", cand_manifest["approval"]
    assert cand_manifest.get("selection", {}).get("selection_source") == "local_screened", cand_manifest.get("selection")
    default_pointer = store_root / "registry" / "approved_default.json"
    assert not default_pointer.exists(), "候选筛选不得写 approved_default.json"
    research_out = research_step["stdout_json"]
    assert str(research_out["max_loaded_trade_date"]) < "2022-01-04", research_out.get("max_loaded_trade_date")

    # 研究口径 5 键锁定：合成面板为提速把 lookback/min_cs 调小，apply 端经显式 strategy-params-file 对齐；
    # 先做一次不带对齐参数的负控，验证 research_config_mismatch 门禁确实拦截不一致。
    from qstock_factor.apply.params import DEFAULT_STRATEGY_PARAMS, RESEARCH_LOCK_KEYS

    lock_overrides = {
        k: fman[k]
        for k in RESEARCH_LOCK_KEYS
        if fman.get(k) is not None and fman.get(k) != DEFAULT_STRATEGY_PARAMS.get(k)
    }
    assert lock_overrides, "预期合成 manifest 与默认策略参数存在锁定键差异以验证锁定门禁"
    lock_guard_step = _run_step(work_dir, "apply_signal_lock_mismatch_guard", [
        "apply", "--mode", "signal", "--input-snapshot", str(in_dir), "--factor-snapshot", fs_snapshot_id,
        "--factor-set-manifest", str(cand_path), "--store-dir", str(store_root),
        "--benchmark-weights", bm_mat.manifest_path, "--as-of-date", "2018-12-25",
    ], expect_rc=2)
    steps.append(lock_guard_step)
    assert (lock_guard_step["stdout_json"] or {}).get("error_kind") == "research_config_mismatch", lock_guard_step["stdout_json"]
    lock_params_file = work_dir / "strategy_lock_overrides.json"
    lock_params_file.write_text(json.dumps(lock_overrides, ensure_ascii=False, indent=2), encoding="utf-8")
    lock_param_args = ["--strategy-params-file", str(lock_params_file)]

    # signal（显式候选 draft manifest）
    sig_step = _run_step(work_dir, "apply_signal_candidate", [
        "apply", "--mode", "signal", "--input-snapshot", str(in_dir), "--factor-snapshot", fs_snapshot_id,
        "--factor-set-manifest", str(cand_path), "--store-dir", str(store_root),
        "--benchmark-weights", bm_mat.manifest_path, "--as-of-date", "2018-12-25",
    ] + lock_param_args)
    steps.append(sig_step)
    sig_out = sig_step["stdout_json"]
    assert sig_out["recompute_check_passed"] is True and sig_out["recompute_check"]["passed"] is True

    # backtest（非默认对照臂 report_sim + bound_tc，显式候选 draft manifest）
    bt_step = _run_step(work_dir, "apply_backtest_comparison", [
        "apply", "--mode", "backtest", "--input-snapshot", str(in_dir), "--factor-snapshot", fs_snapshot_id,
        "--factor-set-manifest", str(cand_path), "--store-dir", str(store_root),
        "--benchmark-weights", bm_mat.manifest_path, "--start", "2018-06-01", "--end", "2018-12-28",
        "--simulation-mode", "report_sim", "--tc", "0.003",
    ] + lock_param_args)
    steps.append(bt_step)
    bt_out = bt_step["stdout_json"]
    assert bt_out["recompute_check_passed"] is True and bt_out["recompute_check"]["passed"] is True
    assert bt_out.get("comparison_arm") is True, bt_out
    assert str(bt_out["max_loaded_trade_date"]) < "2022-01-04"
    bt_summary = json.loads((Path(bt_out["application_dir"]) / "summary.json").read_text(encoding="utf-8"))
    assert not (bt_summary.get("holdout") or {}).get("holdout_metrics_included", False), bt_summary.get("holdout")
    assert bt_summary.get("main_acceptance_passed") is False  # 对照臂 / 候选 draft 不满足主验收，符合预期披露

    # 负控 1：materialize --end 触及 Holdout（未带 --unseal-id）必须 exit 1 holdout_sealed 且不写 Run Manifest/快照
    runs_before = set((store_root / "runs").glob("*")) if (store_root / "runs").exists() else set()
    snaps_before = set((store_root / "factor_values" / "snapshots").glob("*"))
    mat_neg_step = _run_step(work_dir, "materialize_holdout_sealed_negative_control", [
        "materialize", "--input-snapshot", str(in_dir), "--factor-set-manifest",
        str(cand_path), "--store-dir", str(store_root),
        "--start", "2022-01-01", "--end", "2022-01-10",
    ], expect_rc=1)
    steps.append(mat_neg_step)
    assert (mat_neg_step["stdout_json"] or {}).get("error_kind") == "holdout_sealed", mat_neg_step["stdout_json"]
    assert set((store_root / "runs").glob("*")) == runs_before, "未授权 materialize 不得新建 Run Manifest"
    assert set((store_root / "factor_values" / "snapshots").glob("*")) == snaps_before, "未授权 materialize 不得新建快照"

    # 负控 2：apply signal --as-of-date 位于未解封 Holdout 必须 exit 1 holdout_sealed 且不建 application 目录
    apps_before = set((store_root / "applications").glob("*")) if (store_root / "applications").exists() else set()
    sig_neg_step = _run_step(work_dir, "signal_holdout_sealed_negative_control", [
        "apply", "--mode", "signal", "--input-snapshot", str(in_dir), "--factor-snapshot", fs_snapshot_id,
        "--factor-set-manifest", str(cand_path), "--store-dir", str(store_root),
        "--benchmark-weights", bm_mat.manifest_path, "--as-of-date", "2022-01-05",
    ] + lock_param_args, expect_rc=1)
    steps.append(sig_neg_step)
    assert (sig_neg_step["stdout_json"] or {}).get("error_kind") == "holdout_sealed", sig_neg_step["stdout_json"]
    apps_after = set((store_root / "applications").glob("*")) if (store_root / "applications").exists() else set()
    assert apps_after == apps_before, "未授权 signal 不得生成 application 产物目录"

    # 正控：research 请求越界到 Holdout 窗口时被硬截断到 <2022-01-04，不读取任何 Holdout 行
    neg_step = _run_step(work_dir, "research_holdout_hard_truncate_control", [
        "research", "--input-snapshot", str(in_dir), "--factor-snapshot", fs_snapshot_id,
        "--factor-set-manifest", str(cand_path), "--store-dir", str(store_root),
        "--start", "2022-01-04", "--end", "2022-01-10", "--no-ap",
    ], expect_rc=0)
    steps.append(neg_step)
    neg_out = neg_step["stdout_json"]
    assert str(neg_out["max_loaded_trade_date"]) < "2022-01-04", neg_out
    assert neg_out["holdout_metrics_included"] is False, neg_out

    # inspect（纯只读）
    insp_step = _run_step(work_dir, "inspect_final", [
        "inspect", "--store-dir", str(store_root),
    ])
    steps.append(insp_step)
    insp_out = insp_step["stdout_json"]
    assert insp_out["status"] == "ok" and fs_snapshot_id in json.dumps(insp_out, ensure_ascii=False)
    assert insp_out["holdout"]["holdout_state"] == "sealed" and insp_out["holdout"]["event_count"] == 0
    assert insp_out.get("approved_default") is None
    ledger_file = store_root / "ledgers" / "holdout_ledger.jsonl"
    assert not ledger_file.exists(), "非解封冒烟不得产生 Holdout 解封账本事件"
    assert not default_pointer.exists(), "全流程不得创建默认指针"

    total_pg_conn = sum(int(s["counters"].get("pg_connect_attempts", 0)) for s in steps)
    total_net = sum(int(s["counters"].get("network_attempts", 0)) for s in steps)
    assert total_pg_conn == 0 and total_net == 0

    summary = {
        "schema_version": "factor_t11_offline_smoke_evidence/v1",
        "ok": True,
        "scope": "代码级全离线管线闭环冒烟；不构成生产数据、正式主验收（main_acceptance_passed=true）或官方参数核验证据",
        "work_dir": str(work_dir),
        "store_root": str(store_root),
        "input_snapshot_dir": str(in_dir),
        "input_snapshot_contains_holdout_rows_through": all_dates[-1],
        "factor_ids_in_pool": SMOKE_FACTOR_IDS,
        "selected_factor_ids": selected_ids,
        "candidate_manifest_path": str(cand_path),
        "candidate_approval_status": cand_manifest["approval"]["status"],
        "candidate_selection_source": cand_manifest["selection"]["selection_source"],
        "factor_snapshot_id": fs_snapshot_id,
        "factor_snapshot_dir": str(fs_snapshot_dir),
        "run_step_count": len(steps),
        "all_main_happy_path_exit_zero": True,
        "negative_controls_expected_exit_one_error_kind": {"materialize_holdout_end": "holdout_sealed", "signal_as_of_in_holdout": "holdout_sealed"},
        "guarantees": {
            "pg_connections_all_steps": total_pg_conn,
            "pg_writes_all_steps": 0,
            "upstream_network_attempts_all_steps": total_net,
            "unauthorized_holdout_reads": 0,
            "holdout_ledger_event_count": 0,
            "research_hard_truncate_max_loaded_trade_date": neg_out["max_loaded_trade_date"],
            "research_hard_truncate_holdout_metrics_included": bool(neg_out["holdout_metrics_included"]),
            "default_pointer_created": False,
            "research_lock_guard_control_error_kind": lock_guard_step["stdout_json"].get("error_kind"),
            "research_lock_aligned_keys": sorted(lock_overrides.keys()),
            "signal_recompute_check_passed": bool(sig_out["recompute_check_passed"]),
            "backtest_recompute_check_passed": bool(bt_out["recompute_check_passed"]),
            "backtest_recompute_check_passed_field": bool(bt_out["recompute_check"]["passed"]),
            "backtest_comparison_arm": bool(bt_out["comparison_arm"]),
            "backtest_comparison_arm_kind": bt_summary.get("comparison_arm_kind"),
            "backtest_main_acceptance_passed": bool(bt_summary.get("main_acceptance_passed")),
            "research_max_loaded_trade_date": research_out["max_loaded_trade_date"],
            "backtest_max_loaded_trade_date": bt_out["max_loaded_trade_date"],
        },
        "materialize_stdout_note": "materialize stdout JSON 不返回 recompute_check_passed 顶层键；已改为核 receipt.json 的 recompute_check.passed=True 与快照封板文件哈希",
        "steps": steps,
    }
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--work-dir", default="", help="临时工作目录（默认系统临时目录自动创建）")
    ap.add_argument("--report-json", default="", help="机器可读证据 JSON 输出路径")
    args = ap.parse_args()

    import tempfile
    wd = Path(args.work_dir) if args.work_dir else Path(tempfile.mkdtemp(prefix="qstock459-smoke-"))
    summary = run_smoke(wd)
    if args.report_json:
        rp = Path(args.report_json)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    compact = {k: v for k, v in summary.items() if k != "steps"}
    print(json.dumps(compact, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
