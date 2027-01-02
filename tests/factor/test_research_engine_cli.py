"""T7 (#469) `qstock-factor research` 引擎与 CLI 黑盒集成测试（纯离线零 PG）。"""

from __future__ import annotations

import ast
import json
import math
import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from qstock_factor.domain import contracts
from qstock_factor.store.input_snapshot import load_input_snapshot
from qstock_factor.store.manifests import validate_factor_set_manifest
from qstock_factor.store.runs import sha256_file
from qstock_factor.store.snapshots import (
    _manifest_self_hash,
    load_factor_snapshot,
    materialize_snapshot,
)
from tests.support.factor_store_fixtures import (
    build_input_snapshot_fixture,
    write_factor_set_manifest_for,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_SNIPPET = "import sys; from qstock_factor.cli import main; raise SystemExit(main(sys.argv[1:]))"
NO_AP_REQUIRED_SERIES = {
    "factor_returns_daily.parquet",
    "alpha_ic_daily.parquet",
    "topn_ic_daily.parquet",
    "factor_autocorr_daily.parquet",
    "factor_return_corr_matrix.parquet",
}


def _run_cli(args: list[str]) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    env = dict(os.environ)
    env.pop("QSTOCK_FACTOR_STORE_DIR", None)
    src = str(REPO_ROOT / "src")
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.run(
        [sys.executable, "-c", CLI_SNIPPET, *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    assert "\n" not in proc.stdout.strip(), f"stdout 非单行唯一 JSON: {proc.stdout!r}"
    out = json.loads(proc.stdout)
    assert isinstance(out, dict)
    return proc, out


def _biz_days_between(d0: str, d1: str) -> list[str]:
    a = date.fromisoformat(d0)
    b = date.fromisoformat(d1)
    out: list[str] = []
    cur = a
    while cur <= b:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def _prepare_fixture(
    base: Path, *, partial_input: bool = False, long_selection_vary_ic: bool = False
) -> dict[str, Any]:
    store_root = base / "store"
    store_root.mkdir(parents=True, exist_ok=True)
    in_root = base / "input_snap"
    fx = build_input_snapshot_fixture(in_root, n_stocks=40, n_days=60, m_break=False, partial_test_mode=partial_input)
    codes = fx["codes"]
    extra_dates = (
        _biz_days_between("2016-01-04", "2016-02-26")
        + (_biz_days_between("2021-05-03", "2021-12-03") if long_selection_vary_ic else [])
        + _biz_days_between("2021-12-20", "2022-01-14")
    )
    df_old = pl.read_parquet(in_root / "panel" / "daily.parquet")
    rows: list[dict[str, Any]] = []
    rng = np.random.default_rng(77)
    all_dates_for_price = sorted(set(fx["dates"] + extra_dates))
    # 追加行价格：让开收盘带有可预测的横截面结构，Alpha1 注入强 IR 信号后稳定通过筛选门
    base_prices: dict[tuple[str, str], float] = {}
    for ti, d in enumerate(all_dates_for_price):
        for ci, c in enumerate(codes):
            base_prices[(d, c)] = 15.0 + 0.05 * ti + 0.12 * ci

    for d in extra_dates:
        for ci, c in enumerate(codes):
            b = base_prices[(d, c)]
            trend = 1.0 + 0.0008 * math.sin(ci * 0.7) + 0.0004 * math.cos(ci * 1.3)
            ro = b * trend
            rc = b * (1.0 + 0.001 * math.cos(ci * 0.4))
            rows.append({
                "trade_date": d, "stock_code": c,
                "raw_open": ro, "raw_high": max(ro, rc) * 1.005, "raw_low": min(ro, rc) * 0.995,
                "raw_close": rc, "volume": 1_000_000.0, "amount_wan": 150.0,
                "preclose_raw": b, "m_common": 1.0, "tradestatus": 1, "is_st": False,
            })
    extra_df = pl.DataFrame(rows)
    all_df = pl.concat([df_old, extra_df], how="diagonal_relaxed").sort(["trade_date", "stock_code"])
    # trade_date 统一为 YYYY-MM-DD 字符串（与 fixture 原有字符串格式一致）
    all_df = all_df.with_columns(pl.col("trade_date").cast(pl.String)).sort(["trade_date", "stock_code"])
    panel_p = in_root / "panel" / "daily.parquet"
    all_df.write_parquet(panel_p, compression="zstd")

    m = json.loads((in_root / "manifest.json").read_text(encoding="utf-8"))
    m["files"][0].update({
        "rows": all_df.height,
        "sha256": sha256_file(panel_p),
        "columns": all_df.columns,
        "date_start": str(all_df["trade_date"].min()),
        "date_end": str(all_df["trade_date"].max()),
    })
    m["row_counts"] = {"daily_panel": all_df.height}
    m["date_start"] = str(all_df["trade_date"].min())
    m["date_end"] = str(all_df["trade_date"].max())
    m["partial_test_mode"] = bool(partial_input)
    from qstock_factor.domain.contracts import compute_input_data_version
    m["input_data_version"] = compute_input_data_version(m)
    (in_root / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")

    fids = ["Alpha1", "Alpha2", "Alpha3"]
    mp, _ = write_factor_set_manifest_for(base / "manifest", fids, tag="t7e2e", approval_status="approved_default")
    mm = json.loads(mp.read_text(encoding="utf-8"))
    mm.update({
        "min_cross_section_n": 30,
        "min_joint_residual_df": 5,
        "factor_return_lookback_T": 20,
        "warmup_max_missing_slots": 5,
        "universe_includes_delisted": False,
        "delisted_staging_ref": None,
    })
    contracts.refresh_hashes(mm)
    mp.write_text(json.dumps(mm, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    assert validate_factor_set_manifest(mm, ref_base_dir=mp.parent, check_files=True) == []

    if partial_input:
        return {
            "store_root": store_root, "input_dir": in_root, "manifest_path": mp,
            "factor_ids": fids, "snap_dir": None, "factor_snapshot_id": None, "manifest": m,
        }

    mat = materialize_snapshot(
        input_snapshot=in_root, store_root=store_root, factor_set_manifest=mp,
        start_date="2016-01-04", end_date="2016-02-26",
    )
    snap_dir = Path(mat["snapshot_dir"])
    fs_m = load_factor_snapshot(store_root, snap_dir)

    # 读取物化分片列模板，重建含跨 Holdout 物理行的新分片内容并重算哈希（不改 schema/布局）
    old_df = pl.read_parquet(snap_dir / str(fs_m["files"][0]["path"]))
    non_f_cols = [c for c in old_df.columns if not c.startswith("Alpha")]
    loaded = load_input_snapshot(in_root, allow_partial=False)
    arr = loaded.arrays
    t_dates = [str(d)[:10] for d in loaded.trade_dates]
    codes_arr = list(loaded.stock_codes)
    o_qfq = np.asarray(arr.raw_open, dtype=float) * np.asarray(arr.m_common, dtype=float)
    T = len(t_dates)
    N = len(codes_arr)
    f1 = np.full((T, N), np.nan)
    f2 = rng.normal(size=(T, N))
    f3 = rng.normal(size=(T, N))
    for t in range(T - 2):
        r = o_qfq[t + 2] / o_qfq[t + 1] - 1.0
        scale = (1.0 if (t % 2 == 0) else -0.35) if long_selection_vary_ic else 1.0
        f1[t] = (scale * r) + 0.00005 * rng.normal(size=N)
        f2[t] = f1[t] * 0.05 + rng.normal(size=N) * 0.02

    flat_rows: list[dict[str, Any]] = []
    for ti, d in enumerate(t_dates):
        for ci, c in enumerate(codes_arr):
            rec: dict[str, Any] = {col: None for col in non_f_cols if col not in ("trade_date", "stock_code")}
            rec["trade_date"] = date.fromisoformat(d)
            rec["stock_code"] = c
            rec["Alpha1"] = float(f1[ti, ci])
            rec["Alpha2"] = float(f2[ti, ci])
            rec["Alpha3"] = float(f3[ti, ci])
            for col in non_f_cols:
                if col not in ("trade_date", "stock_code"):
                    rec[col] = float("nan") if "Alpha" in col else 0.0
            flat_rows.append(rec)
    full = pl.DataFrame(flat_rows).select(old_df.columns)
    # 保证非因子数值列 dtype 与旧分片一致
    for col, dtype in old_df.schema.items():
        if col not in ("trade_date", "stock_code"):
            full = full.with_columns(pl.col(col).cast(dtype))

    template = dict(fs_m["files"][0])
    # 删除原分片文件，写单一新分片（同一 shard 名）+ 简化 files 列表（scan_snapshot_columns 兼容）
    for e in fs_m["files"]:
        p = snap_dir / str(e["path"])
        if p.is_file():
            p.unlink()
    new_rel = f"{template.get('shard') or Path(template['path']).parent.name}/t7_all.parquet"
    new_p = snap_dir / new_rel
    new_p.parent.mkdir(parents=True, exist_ok=True)
    full.write_parquet(new_p, compression="zstd")
    entry = dict(template)
    entry.update({
        "path": new_rel,
        "rows": full.height,
        "sha256": sha256_file(new_p),
        "columns": full.columns,
    })
    fs_m["files"] = [entry]
    fs_m["row_count"] = full.height
    fs_m["date_end"] = str(full["trade_date"].max())
    fs_m["manifest_content_sha256"] = _manifest_self_hash(fs_m)
    (snap_dir / "manifest.json").write_text(
        json.dumps(fs_m, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
    )
    load_factor_snapshot(store_root, snap_dir)  # 自检封板 manifest 合法

    return {
        "store_root": store_root,
        "input_dir": in_root,
        "manifest_path": mp,
        "factor_ids": fids,
        "snap_dir": snap_dir,
        "factor_snapshot_id": mat["snapshot_id"],
        "manifest": m,
    }


def _research_args(fx: dict[str, Any], *extra: str) -> list[str]:
    return [
        "research",
        "--input-snapshot", str(fx["input_dir"]),
        "--factor-snapshot", str(fx["snap_dir"]),
        "--factor-set-manifest", str(fx["manifest_path"]),
        "--store-dir", str(fx["store_root"]),
        *extra,
    ]


def test_research_cli_end_to_end_holdout_truncation_and_artifacts(tmp_path: Path) -> None:
    fx = _prepare_fixture(tmp_path)
    proc, out = _run_cli(_research_args(fx, "--no-ap"))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out["status"] == "ok" and out["command"] == "research"
    assert out["max_loaded_trade_date"] < "2022-01-04"
    assert fx["manifest"]["date_end"] > "2022-01-04"  # 物理快照确实跨 Holdout

    rdir = Path(out["report_dir"])
    assert rdir.is_dir() and rdir.name == out["run_id"]
    m_text = (rdir / "metrics.json").read_text(encoding="utf-8")
    assert "NaN" not in m_text and "Infinity" not in m_text and "exposure_attribution" not in m_text
    metrics = json.loads(m_text)
    assert contracts.validate_metrics(metrics) == []
    assert metrics["provenance_and_audit"]["recompute_check"]["passed"] is True
    assert metrics["holdout"]["holdout_metrics_included"] is False
    assert metrics["by_sample_split"]["holdout"]["metrics_included"] is False
    assert metrics["time_and_sample_contract"]["as_of_trade_date"] < "2022-01-04"
    max_dates = [f.get("max_loaded_trade_date") for f in metrics["provenance_and_audit"]["input_files"]]
    assert max_dates and all(d is not None and d < "2022-01-04" for d in max_dates)

    series_names = {p.name for p in (rdir / "series").glob("*.parquet")}
    assert series_names == NO_AP_REQUIRED_SERIES
    fr = pl.read_parquet(rdir / "series" / "factor_returns_daily.parquet")
    assert fr["trade_date"].cast(pl.String).max() < "2022-01-04"
    md = (rdir / "report.md").read_text(encoding="utf-8")
    assert "行业正交残差未在 Step1 二次风格正交" in md
    assert "剔除已退市股使纯多头反转类结论偏乐观" in md
    assert "Universe 与幸存者偏差披露" in md

    receipt = json.loads((fx["store_root"] / "runs" / out["run_id"] / "receipt.json").read_text(encoding="utf-8"))
    assert receipt["max_loaded_trade_date"] < "2022-01-04"
    idx = (fx["store_root"] / "registry" / "output_index.jsonl").read_text(encoding="utf-8")
    assert out["run_id"] in idx
    assert (fx["store_root"] / "runs" / out["run_id"] / "run_manifest.json").is_file()

    # 第二次不带 --no-ap 但在禁用 quantile 且 AP venv 缺省路径不存在时也不能阻塞主报告（降级退出码 0）
    proc2, out2 = _run_cli(_research_args(fx, "--ap-venv", str(tmp_path / "no_such_venv")))
    assert proc2.returncode == 0, proc2.stdout + proc2.stderr
    rdir2 = Path(out2["report_dir"])
    assert (rdir2 / "series" / "ap_aux_ic_daily.parquet").is_file()
    m2 = json.loads((rdir2 / "metrics.json").read_text(encoding="utf-8"))
    assert m2["provenance_and_audit"]["recompute_check"]["passed"] is True
    assert contracts.validate_metrics(m2) == []


def test_research_cli_exit_codes_and_guards(tmp_path: Path) -> None:
    fx = _prepare_fixture(tmp_path / "main")
    # exit 2：互斥 / 缺前置 / 未知规则 / 残差尺度与 manifest 不符
    p1, o1 = _run_cli(_research_args(fx, "--no-ap", "--quantile-factors", "Alpha1", "--all-factors"))
    assert p1.returncode == 2 and o1["error_kind"] == "invalid_arguments"
    p2, o2 = _run_cli(_research_args(fx, "--no-ap", "--emit-candidate-manifest", str(tmp_path / "c.json")))
    assert p2.returncode == 2 and o2["error_kind"] == "invalid_arguments"
    p3, o3 = _run_cli(_research_args(fx, "--no-ap", "--run-selection-rule", "not_a_rule"))
    assert p3.returncode == 2 and o3["error_kind"] == "invalid_arguments"
    p4, _ = _run_cli(_research_args(fx, "--no-ap", "--residual-scale-mode", "report_literal_raw_resid"))
    assert p4.returncode == 2

    # exit 1：input_data_version 不一致（另建一份 price_shift 不同的输入快照）
    other_in = tmp_path / "other_input"
    build_input_snapshot_fixture(other_in, n_stocks=40, n_days=60, price_shift=2.0, m_break=False)
    p5, o5 = _run_cli([
        "research",
        "--input-snapshot", str(other_in),
        "--factor-snapshot", str(fx["snap_dir"]),
        "--factor-set-manifest", str(fx["manifest_path"]),
        "--store-dir", str(fx["store_root"]),
        "--no-ap",
    ])
    assert p5.returncode == 1 and o5["error_kind"] == "input_data_version_mismatch"

    # exit 1：请求快照中不存在的因子列（Alpha191 合法因子号但未物化）
    mm = json.loads(Path(fx["manifest_path"]).read_text(encoding="utf-8"))
    mm["factor_ids"] = ["Alpha1", "Alpha191"]
    contracts.refresh_hashes(mm)
    mp2 = tmp_path / "m_alpha191.json"
    mp2.write_text(json.dumps(mm, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    p6, o6 = _run_cli([
        "research", "--input-snapshot", str(fx["input_dir"]),
        "--factor-snapshot", str(fx["snap_dir"]), "--factor-set-manifest", str(mp2),
        "--store-dir", str(fx["store_root"]), "--no-ap",
    ])
    assert p6.returncode == 1 and o6["error_kind"] == "factor_not_in_snapshot"

    # exit 1：partial_test_mode=true 输入快照正式模式禁载
    fx_p = _prepare_fixture(tmp_path / "partial", partial_input=True)
    p7, o7 = _run_cli([
        "research", "--input-snapshot", str(fx_p["input_dir"]),
        "--factor-snapshot", str(fx["snap_dir"]), "--factor-set-manifest", str(fx["manifest_path"]),
        "--store-dir", str(fx["store_root"]), "--no-ap",
    ])
    assert p7.returncode == 1 and o7["error_kind"] == "partial_snapshot_forbidden"


def test_run_selection_rule_emit_candidate_draft_and_default_pointer_untouched(tmp_path: Path) -> None:
    fx = _prepare_fixture(tmp_path)
    reg_dir = fx["store_root"] / "registry"
    reg_dir.mkdir(parents=True, exist_ok=True)
    pointer = reg_dir / "approved_default.json"
    pointer.write_bytes(b'{"sentinel": "approved_default_untouched"}\n')
    before = pointer.read_bytes()

    cand_path = tmp_path / "candidates" / "draft_candidate.json"
    proc, out = _run_cli(_research_args(
        fx, "--no-ap",
        "--run-selection-rule", "local_screen_abs_ir_v1",
        "--emit-candidate-manifest", str(cand_path),
    ))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert pointer.read_bytes() == before  # 绝不改 approved_default 指针
    assert cand_path.is_file()
    cand = json.loads(cand_path.read_text(encoding="utf-8"))
    assert cand["approval"]["status"] == "draft"
    assert cand["approval"]["approved_by"] is None
    assert cand["selection"]["selection_rule_version"] == "local_screen_abs_ir_v1"
    assert cand["selection"]["selection_source"] != "report191"
    assert len(cand["factor_ids"]) >= 1 and "Alpha1" in cand["factor_ids"]
    assert cand["gate_metrics_snapshot_ref"] and cand["gate_metrics_snapshot_ref"]["sha256"].startswith("sha256:")
    assert "Alpha1" in out["candidate_manifest"]["factor_ids"]
    from qstock_factor.store.manifests import validate_factor_set_manifest
    cand_loaded = json.loads(cand_path.read_text(encoding="utf-8"))
    assert validate_factor_set_manifest(cand_loaded, ref_base_dir=cand_path.parent, check_files=True) == []
    assert out["candidate_manifest"]["path"] == str(cand_path.resolve())
    assert list(reg_dir.glob("*.json")) != [pointer] or len(list(reg_dir.glob("*.json"))) >= 1


def test_static_gates_no_inv_solve_no_alphapurify_import_and_shared_window_seam() -> None:
    pkg = REPO_ROOT / "src" / "qstock_factor"
    forbidden_calls = {"inv", "solve", "pinv"}
    window_defs: list[Path] = []
    for p in pkg.rglob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in forbidden_calls:
                    raise AssertionError(f"{p}: 禁止矩阵直接求逆/解调用 {node.func.id}")
                if isinstance(node.func, ast.Attribute) and node.func.attr in forbidden_calls:
                    raise AssertionError(f"{p}: 禁止矩阵直接求逆/解调用 .{node.func.attr}")
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                assert not any("alphapurify" in str(n) for n in names), f"{p}: 禁止 import alphapurify"
            if isinstance(node, ast.FunctionDef) and node.name == "select_factor_return_window":
                window_defs.append(p)
    assert window_defs == [pkg / "research" / "windows.py"]


def test_research_holdout_unseal_once_granted_writes_ledger(tmp_path: Path) -> None:
    from qstock_factor.domain.contracts import validate_metrics
    from qstock_factor.store import holdout as ho
    from qstock_factor.store.manifests import load_manifest

    fx = _prepare_fixture(tmp_path)
    mp = Path(fx["manifest_path"])
    manifest_obj = load_manifest(mp, check_files=True)
    grant = ho.grant_unseal(
        fx["store_root"], approved_by="unit-test", factor_set_manifest=manifest_obj,
        start="2022-01-04", end="2022-01-14",
    )
    unseal_id = grant.get("unseal_id") or (grant.get("grant") or {}).get("unseal_id")
    assert unseal_id
    proc, out = _run_cli(_research_args(fx, "--no-ap", "--unseal-id", str(unseal_id)))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out["holdout_metrics_included"] is True
    assert out["max_loaded_trade_date"] >= "2022-01-04"
    m = json.loads(Path(out["metrics_path"]).read_text(encoding="utf-8"))
    assert validate_metrics(m) == []
    assert m["holdout"]["holdout_state"] == "unsealed_once"
    assert m["holdout"]["holdout_metrics_included"] is True
    assert m["holdout"]["unseal_id"] == unseal_id
    # 第二次解封同一 unseal_id 应被 T5 账本拒绝（exit 1）
    proc2, _ = _run_cli(_research_args(fx, "--no-ap", "--unseal-id", str(unseal_id)))
    assert proc2.returncode == 1
    # 同一 store 后续普通研究应正常通过（账本无 broken_external_holdout_product），Holdout 硬截断且附全局说明
    proc3, out3 = _run_cli(_research_args(fx, "--no-ap"))
    assert proc3.returncode == 0, proc3.stdout + proc3.stderr
    assert out3["max_loaded_trade_date"] < "2022-01-04"
    m3 = json.loads(Path(out3["metrics_path"]).read_text(encoding="utf-8"))
    assert m3["holdout"]["holdout_state"] == "unsealed_once"
    assert m3["holdout"]["holdout_metrics_included"] is False
    assert m3["holdout"]["global_holdout_state_note"]
def test_research_topn_nm_consistency_long_selection_nonconstant_ic(tmp_path: Path) -> None:
    """#476 回归：selection 窗口 >80 个 ready 日时 t0 按 holding_bars 抽相位评估子集 Top-N，
    但 N=m insample 代表全集合，必须与 Alpha Model IC 在同一 t0 集合上自洽（不因 IC 逐日波动而假阳性崩溃）。
    """
    fx = _prepare_fixture(tmp_path, long_selection_vary_ic=True)
    proc, out = _run_cli(_research_args(fx, "--no-ap"))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    rdir = Path(out["report_dir"])
    metrics = json.loads((rdir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["provenance_and_audit"]["recompute_check"]["passed"] is True
    sel = metrics["by_sample_split"]["selection"]
    am_d2 = next(h for h in sel["alpha_model"]["horizons"] if h["horizon_d"] == 2)
    m_cnt = len(fx["factor_ids"])
    for sk in ("factor_ir_report", "abs_factor_ir_report"):
        row = next(
            t for t in sel["topn"]
            if t["curve_kind"] == "report_insample_topn" and t["sort_key"] == sk and t["factor_count"] == m_cnt
        )
        assert abs(row["model_ic_mean"] - am_d2["model_ic_mean"]) < 1e-12
        assert row["t_obs"] == am_d2["t_obs"]
        assert row["t_obs"] > 80


def test_research_narrow_window_empty_selection_split_recompute_check_ok(tmp_path: Path) -> None:
    """#476 回归：--start/--end 仅覆盖 dev_repro 时，selection 无数据 → 该 split 的 topn 摘要为空列表，
    与 single_factor 一致，不得因 reported topn 键不在空 parquet 键集合中而误判 recompute_check_failed。
    """
    fx = _prepare_fixture(tmp_path)
    proc, out = _run_cli(_research_args(fx, "--start", "2016-01-04", "--end", "2017-04-28", "--no-ap"))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    rdir = Path(out["report_dir"])
    metrics = json.loads((rdir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["provenance_and_audit"]["recompute_check"]["passed"] is True
    assert metrics["by_sample_split"]["selection"]["topn"] == []
