"""T9 #471 回测 CLI、账本/审计集成、17 情景矩阵、Holdout 一次性解封与四命令契约集成测试。

全离线、零 PG、零上游网络、不查墙钟；模块级合成基准环境按用例复制隔离。
"""
from __future__ import annotations

import json
import shutil
from datetime import date, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pyarrow.parquet as pq
import pytest

from qstock_factor import cli, constants
from qstock_factor.apply import audit as audit_mod
from qstock_factor.apply import backtest as bt_mod
from qstock_factor.domain import contracts
from qstock_factor.risk.benchmark import (
    MODE_L1,
    MODE_L4,
    BenchmarkWeightsResult,
    write_benchmark_weights_artifact,
)
from qstock_factor.risk.x_style_store import (
    NO_RESCORE_NOTE,
    XStyleComputation,
    write_x_style_artifact,
)
from qstock_factor.store import holdout as ho_mod
from qstock_factor.store import input_snapshot as ins
from qstock_factor.store import manifests as mans
from qstock_factor.store import runs as runs_mod
from qstock_factor.store.snapshots import _manifest_self_hash, materialize_snapshot
from tests.support.factor_store_fixtures import (
    build_input_snapshot_fixture,
    write_factor_set_manifest_for,
)

SW_SAMPLE_CODES = [
    "110000", "220000", "240000", "270000", "280000", "330000",
    "340000", "350000", "360000", "370000", "410000", "420000",
]
FACTOR_IDS = ["Alpha1", "Alpha2", "Alpha3", "Alpha4"]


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


def _run_cli(argv: list[str], capsys) -> tuple[int, dict[str, Any]]:
    rc = cli.main(argv)
    cap = capsys.readouterr()
    lines = [ln for ln in cap.out.splitlines() if ln.strip()]
    assert len(lines) == 1, f"stdout 应恰好一行 JSON: {cap.out!r} stderr={cap.err[-500:]!r}"
    assert not cap.out.strip().startswith("Traceback")
    return rc, json.loads(lines[0])


@pytest.fixture(scope="module")
def base_env(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    base = tmp_path_factory.mktemp("t9_base_env")
    store_root = base / "store"
    in_dir = base / "input_snap"
    n_stocks = 270
    pre_dates = _biz_dates("2020-11-02", "2021-12-28")
    holdout_dates = _biz_dates("2022-01-04", "2022-01-14")
    all_dates = pre_dates + holdout_dates  # 物理含 2022-01-04 之后行，非解封运行必须硬截断

    fx = build_input_snapshot_fixture(in_dir, n_stocks=n_stocks, n_days=30, m_break=False, partial_test_mode=False)
    codes = sorted(fx["codes"])[:n_stocks]

    rng = np.random.default_rng(20261229)
    rows: list[dict[str, Any]] = []
    prev_close = np.full(n_stocks, 20.0)
    for ti, d in enumerate(all_dates):
        for j in range(n_stocks):
            ret_j = float(rng.normal(0.0, 0.012))
            raw_c = float(prev_close[j]) * (1.0 + ret_j)
            raw_o = float(prev_close[j]) * (1.0 + 0.4 * ret_j)
            rows.append({
                "trade_date": d, "stock_code": codes[j],
                "raw_open": raw_o, "raw_high": max(raw_o, raw_c) * 1.005, "raw_low": min(raw_o, raw_c) * 0.995,
                "raw_close": raw_c, "volume": 1_000_000.0, "amount_wan": 1_000_000.0 * raw_c / 10000.0,
                "preclose_raw": float(prev_close[j]), "m_common": 1.0, "tradestatus": 1.0, "is_st": False,
            })
            prev_close[j] = raw_c

    panel_rel = "panel/daily.parquet"
    pdf = pl.DataFrame(rows).sort(["trade_date", "stock_code"])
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

    # codes[0] 在窗口中段进入退市整理期并摘牌（用于强清与非零回收率测试；其它用例不触发其窗内摘牌）
    nc_rel = "namechange/namechange.parquet"
    nc_df = pl.DataFrame([
        {
            "ts_code": f"{codes[0]}.SH", "name": "退市测试", "start_date": "2021-12-22",
            "end_date": "2022-01-20", "ann_date": "2021-12-18", "change_reason": "退市整理期",
        },
    ], schema_overrides={"end_date": pl.String})
    (in_dir / nc_rel).parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(nc_df.to_arrow(), in_dir / nc_rel, compression="zstd")

    cal_rel = "trade_calendar/calendar.parquet"
    cal_dates = _biz_dates(pre_dates[0], all_dates[-1])
    cal_df = pl.DataFrame({"trade_date": cal_dates, "is_open": [True] * len(cal_dates)})
    (in_dir / cal_rel).parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(cal_df.to_arrow(), in_dir / cal_rel, compression="zstd")

    # 中证500 指数收盘（用于基准收益序列）
    idx_rel = "index_daily/index_daily.parquet"
    b_close = np.full(len(all_dates), 6000.0)
    for i in range(1, len(all_dates)):
        b_close[i] = b_close[i - 1] * (1.0 + 0.0002 * np.sin(i * 0.17))
    idx_df = pl.DataFrame({
        "index_code": ["000905"] * len(all_dates), "trade_date": all_dates, "close": b_close.tolist(),
    })
    (in_dir / idx_rel).parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(idx_df.to_arrow(), in_dir / idx_rel, compression="zstd")

    m = dict(fx["manifest"])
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
    (in_dir / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")

    mp, fman = write_factor_set_manifest_for(base / "fman", FACTOR_IDS, tag="t9", approval_status="approved_default")
    fman["min_cross_section_n"] = 250
    fman["min_joint_residual_df"] = 100
    fman["factor_return_lookback_T"] = 250
    fman["warmup_max_missing_slots"] = 20
    fman["universe_includes_delisted"] = False
    fman["delisted_staging_ref"] = None

    xs_rng = np.random.default_rng(7)
    comp = XStyleComputation(
        trade_dates=tuple(all_dates),
        stock_codes=tuple(codes),
        risk_model_version=constants.RISK_MODEL_AVAIL,
        style_columns=list(constants.STYLE_9),
        x_style=xs_rng.normal(0.0, 1.0, size=(len(all_dates), n_stocks, 9)),
        size_missing_mask=np.zeros((len(all_dates), n_stocks), dtype=bool),
        style_missing_mask=np.zeros((len(all_dates), n_stocks, 9), dtype=bool),
        style_missing_sources=[[[] for _ in range(n_stocks)] for _ in range(len(all_dates))],
        anchors=[
            {
                "P_ref": 1.0, "FY_ref": 1.0, "P_ref_coverage": 1.0, "FY_ref_coverage": 1.0,
                "statutory_P_ref": 1.0, "statutory_FY_ref": 1.0,
            }
            for _ in all_dates
        ],
        audit={
            "fixture": "t9",
            "size_total_mv_coverage_daily": [1.0] * len(all_dates),
            "size_missing_codes_by_warning_day": {},
            "style_coverage_daily": [{st: 1.0 for st in constants.STYLE_9} for _ in all_dates],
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
    fman["style_snapshot_ref"] = xs_mat.style_snapshot_ref
    contracts.refresh_hashes(fman)
    mp.write_text(json.dumps(fman, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    assert mans.validate_factor_set_manifest(fman, ref_base_dir=mp.parent, check_files=True) == []

    bw_arr = np.ones((len(all_dates), n_stocks), dtype=float) / n_stocks
    bwr = BenchmarkWeightsResult(
        trade_dates=tuple(all_dates), stock_codes=tuple(codes), weights=bw_arr,
        available=np.ones(len(all_dates), dtype=bool), benchmark_weight_mode=[MODE_L1] * len(all_dates),
        audit_rows=[
            {
                "trade_date": d, "benchmark_weight_mode": MODE_L1, "available": True,
                "anchor_date": d, "stale_anchor_days": 0, "benchmark_weight_coverage": 1.0, "sum_b": 1.0,
            }
            for d in all_dates
        ],
        mode_shares={MODE_L1: 1.0}, tracking_diagnostics={}, anchor_params={}, index_code_used="000905.SH",
        fallback_index_code_used=False, anchor_audit={}, disclosures={},
    )
    bm_mat = write_benchmark_weights_artifact(bwr, store_dir=store_root)

    mat_res = materialize_snapshot(
        input_snapshot=str(in_dir), store_root=str(store_root),
        factor_set_manifest=str(mp), start_date=pre_dates[0], end_date=pre_dates[5],
    )
    fs_dir = Path(mat_res["snapshot_dir"])
    fs_m_path = fs_dir / "manifest.json"
    fs_m = json.loads(fs_m_path.read_text(encoding="utf-8"))

    alpha_signal = pl.read_parquet(in_dir / panel_rel).sort(["trade_date", "stock_code"])
    open_mat = np.array([
        alpha_signal.filter(pl.col("trade_date") == d)["raw_open"].to_numpy() for d in all_dates
    ], dtype=float)
    f1 = np.zeros_like(open_mat)
    for t in range(len(all_dates)):
        t_lag = max(0, t - 3)
        f1[t] = (open_mat[t] / np.maximum(open_mat[t_lag], 1e-9) - 1.0) * 50.0 + np.arange(n_stocks)[None, :] * 0.001
    # codes[0] 强正 alpha 尖峰（使其常被持有以覆盖退市整理强清/核销路径，同时整体截面仍非退化）
    f1[:, 0] += 30.0
    f2 = f1 * 0.05 + xs_rng.normal(0.0, 0.05, size=f1.shape)
    f3 = xs_rng.normal(0.0, 1.0, size=f1.shape)
    f4 = np.roll(f3, 3, axis=1) * 0.2

    shard_rel = f"{fs_m['files'][0]['shard']}/t9_all.parquet"
    out_fdf = pl.DataFrame({
        "trade_date": [date.fromisoformat(d) for d in all_dates for _ in codes],
        "stock_code": codes * len(all_dates),
        "Alpha1": f1.ravel(), "Alpha2": f2.ravel(), "Alpha3": f3.ravel(), "Alpha4": f4.ravel(),
    }).sort(["trade_date", "stock_code"])
    shard_path = fs_dir / shard_rel
    shard_path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(out_fdf.to_arrow(), shard_path, compression="zstd")
    entry = dict(fs_m["files"][0])
    entry.update({
        "path": shard_rel, "rows": out_fdf.height, "sha256": runs_mod.sha256_file(shard_path),
        "columns": list(out_fdf.columns), "date_start": all_dates[0], "date_end": all_dates[-1],
    })
    fs_m["files"] = [entry]
    fs_m["row_count"] = out_fdf.height
    fs_m["date_start"] = all_dates[0]
    fs_m["date_end"] = all_dates[-1]
    fs_m["manifest_content_sha256"] = _manifest_self_hash(fs_m)
    fs_m_path.write_text(json.dumps(fs_m, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")

    return {
        "base": base, "store_root": store_root, "input_snapshot": in_dir,
        "factor_snapshot": fs_dir, "factor_manifest_path": mp, "factor_manifest": fman,
        "benchmark_manifest_path": bm_mat.manifest_path,
        "pre_dates": pre_dates, "all_dates": all_dates, "codes": codes,
    }


def _fresh(base_env: dict[str, Any], tmp_path: Path, *, mutate_stock_basic: dict[str, str] | None = None, suspend_code_from: tuple[str, str, str] | None = None) -> dict[str, Any]:
    store_dst = tmp_path / "store"
    shutil.copytree(base_env["store_root"], store_dst)
    in_dst = tmp_path / "input_snap"
    shutil.copytree(base_env["input_snapshot"], in_dst)
    if mutate_stock_basic is not None or suspend_code_from is not None:
        m_path = in_dst / "manifest.json"
        m = json.loads(m_path.read_text(encoding="utf-8"))
        rel = "stock_basic/stock_basic.parquet"
        rows = []
        for c in base_env["codes"]:
            dd = mutate_stock_basic.get(c)
            rows.append({"stock_code": c, "list_date": "2015-01-01", "delist_date": dd})
        sdf = pl.DataFrame(rows, schema_overrides={"delist_date": pl.String})
        (in_dst / rel).parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(sdf.to_arrow(), in_dst / rel, compression="zstd")
        m["files"] = [e for e in m["files"] if e.get("kind") != "stock_basic"] + [{
            "path": rel, "rows": sdf.height, "sha256": runs_mod.sha256_file(in_dst / rel),
            "columns": sdf.columns, "kind": "stock_basic",
        }]
        m["row_counts"]["stock_basic"] = sdf.height
        if suspend_code_from is not None:
            sc_code, s_d0, s_d1 = suspend_code_from
            pdf_path = in_dst / "panel/daily.parquet"
            pdf = pl.read_parquet(pdf_path).with_columns(
                pl.when((pl.col("stock_code") == sc_code) & (pl.col("trade_date") >= s_d0) & (pl.col("trade_date") <= s_d1))
                .then(pl.lit(0.0)).otherwise(pl.col("tradestatus")).alias("tradestatus"),
                pl.when((pl.col("stock_code") == sc_code) & (pl.col("trade_date") >= s_d0) & (pl.col("trade_date") <= s_d1))
                .then(pl.lit(0.0)).otherwise(pl.col("volume")).alias("volume"),
            )
            pq.write_table(pdf.to_arrow(), pdf_path, compression="zstd")
            for e in m["files"]:
                if e.get("kind") == "daily_panel":
                    e["sha256"] = runs_mod.sha256_file(pdf_path)
                    e["columns"] = pdf.columns
        m["input_data_version"] = ins.compute_input_data_version(m)
        m_path.write_text(json.dumps(m, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        # 在复制后的 store 内原地更新因子快照 manifest 的 input_data_version（保持 snapshot_id 目录名一致）
        fs_dst_m_path = next((store_dst / "factor_values" / "snapshots").glob("*/manifest.json"))
        fs_dst_dir = fs_dst_m_path.parent
        fs_m = json.loads(fs_dst_m_path.read_text(encoding="utf-8"))
        fs_m["input_data_version"] = m["input_data_version"]
        fs_m["manifest_content_sha256"] = _manifest_self_hash(fs_m)
        fs_dst_m_path.write_text(json.dumps(fs_m, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        fs_arg = str(fs_dst_dir)
    else:
        fs_arg = str(base_env["factor_snapshot"])

    return {
        "store_root": store_dst, "input_snapshot": in_dst, "factor_snapshot": fs_arg,
        "factor_manifest_path": base_env["factor_manifest_path"],
        "benchmark_manifest_path": base_env["benchmark_manifest_path"],
        "codes": base_env["codes"], "pre_dates": base_env["pre_dates"], "all_dates": base_env["all_dates"],
    }


def _bt_args(env: dict[str, Any], *extra: str) -> list[str]:
    return [
        "apply", "--mode", "backtest",
        "--store-dir", str(env["store_root"]),
        "--input-snapshot", str(env["input_snapshot"]),
        "--factor-snapshot", str(env["factor_snapshot"]),
        "--factor-set-manifest", str(env["factor_manifest_path"]),
        "--benchmark-weights", str(env["benchmark_manifest_path"]),
        *extra,
    ]


def test_single_backtest_publishes_executable_at_open_products_and_audit(
    base_env: dict[str, Any], tmp_path: Path, capsys,
) -> None:
    env = _fresh(base_env, tmp_path)
    apps_before = set((env["store_root"] / "applications").glob("*")) if (env["store_root"] / "applications").exists() else set()
    rc, out = _run_cli(_bt_args(
        env, "--start", "2021-11-01", "--end", "2021-12-24",
    ), capsys)
    assert rc == 0 and out["status"] == "ok" and out["mode"] == "backtest", out
    app_dir = Path(out["application_dir"])
    assert app_dir in set((env["store_root"] / "applications").glob("*")) - apps_before
    assert out["weight_stage"] == "executable_at_open"
    assert out["scenario_matrix_dir"] is None
    assert out["max_loaded_trade_date"] < "2022-01-04"  # 物理穿越 Holdout 但硬截断
    assert out["recompute_check_passed"] is True
    assert out["main_acceptance_passed"] is False and out["acceptance_block_reasons"]

    sdoc = json.loads((app_dir / "summary.json").read_text(encoding="utf-8"))
    assert sdoc["weight_stage"] == "executable_at_open" and sdoc["command_mode"] == "backtest"
    assert sdoc["recompute_check"]["passed"] is True
    assert sdoc["recompute_check"]["checks"]["metrics_recompute"]["passed"] is True
    assert sdoc["recompute_check"]["checks"]["decimal_ledger_sample"]["passed"] is True
    assert sdoc["recompute_check"]["checks"]["optimal_constraints"]["passed"] is True
    assert sdoc["recompute_check"]["checks"]["manifest_sha256"]["passed"] is True
    rm = json.loads((env["store_root"] / "runs" / sdoc["run_id"] / "run_manifest.json").read_text(encoding="utf-8"))
    assert rm["weight_stage"] == "executable_at_open"

    for name in (
        "daily_nav.parquet", "trades_daily.parquet", "rebalance_orders.parquet",
        "rebalance_events.parquet", "rebalance_target_weights.parquet",
        "positions_daily.parquet", "delisted_writeoff_events.parquet",
    ):
        assert (app_dir / name).is_file(), name
    # signal 专有文件名不得出现在 backtest 根目录
    assert not (app_dir / "rebalance_plan.parquet").exists()

    daily = pl.read_parquet(app_dir / "daily_nav.parquet")
    assert daily["trade_date"].max() <= "2021-12-24"
    reb = pl.read_parquet(app_dir / "rebalance_events.parquet")
    # 非调仓日无 LP 事件，调仓间隔 >= holding_bars
    assert reb.height > 5
    dates_r = reb["trade_date"].to_list()
    assert all(a < b for a, b in pairwise(dates_r))

    md = (app_dir / "report.md").read_text(encoding="utf-8")
    assert "印花税费率切点官方原文待核验" in md and "limit_rule_official_doc_verified=false" in md
    assert "非投资建议" in md and "退市残值" in md and "severe_warnings" in md

    # 独立磁盘复算仍可通过
    assert audit_mod.run_recompute_check(app_dir)["passed"] is True

    # 篡改已发布 daily_nav 后独立审计必失败
    tampered = app_dir / "daily_nav.parquet"
    ddf = pl.read_parquet(tampered).with_columns(
        pl.when(pl.arange(0, pl.len()) == 2).then(pl.col("nav_portfolio") + 0.05).otherwise(pl.col("nav_portfolio")).alias("nav_portfolio")
    )
    ddf.write_parquet(tampered)
    rc_t = audit_mod.run_recompute_check(app_dir)
    assert rc_t["passed"] is False and rc_t["checks"]["metrics_recompute"]["passed"] is False


def test_backtest_tamper_audit_failure_refuses_rename(
    base_env: dict[str, Any], tmp_path: Path, capsys, monkeypatch,
) -> None:
    env = _fresh(base_env, tmp_path)
    apps_root = env["store_root"] / "applications"
    before = set(apps_root.glob("*")) if apps_root.exists() else set()

    def fake_bad_audit(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {
            "performed": True, "passed": False, "tolerance": 1e-10, "max_abs_diff": 0.5,
            "checks": {"metrics_recompute": {"passed": False}},
        }

    monkeypatch.setattr(audit_mod, "run_recompute_check", fake_bad_audit)
    rc, out = _run_cli(_bt_args(env, "--start", "2021-12-01", "--end", "2021-12-24"), capsys)
    assert rc == 1 and out["error_kind"] == "recompute_check_failed", out
    after = set(apps_root.glob("*"))
    assert after == before, f"recompute_check 失败不得改名发布，也不得残留 .tmp: 新增 {after - before}"


def test_require_main_acceptance_exit1_after_rename_keeps_artifacts(
    base_env: dict[str, Any], tmp_path: Path, capsys,
) -> None:
    env = _fresh(base_env, tmp_path)
    apps_root = env["store_root"] / "applications"
    before = set(apps_root.glob("*")) if apps_root.exists() else set()
    rc, out = _run_cli(_bt_args(
        env, "--start", "2021-12-01", "--end", "2021-12-24", "--require-main-acceptance",
    ), capsys)
    assert rc == 1 and out["error_kind"] == "main_acceptance_not_met", out
    assert out["main_acceptance_passed"] is False
    assert out["recompute_check_passed"] is True
    assert out["acceptance_block_reasons"]
    app_dir = Path(out["artifact_dir"])
    assert app_dir.is_dir() and (app_dir / "summary.json").is_file() and (app_dir / "manifest.json").is_file()
    assert app_dir in (set(apps_root.glob("*")) - before), "必须先 rename 发布再报 main_acceptance_not_met"
    sdoc = json.loads((app_dir / "summary.json").read_text(encoding="utf-8"))
    assert sdoc["recompute_check"]["passed"] is True and sdoc["main_acceptance_passed"] is False
    assert audit_mod.run_recompute_check(app_dir)["passed"] is True


def test_report_sim_idealized_footer_and_main_acceptance_false(
    base_env: dict[str, Any], tmp_path: Path, capsys,
) -> None:
    env = _fresh(base_env, tmp_path)
    rc, out = _run_cli(_bt_args(
        env, "--start", "2021-11-01", "--end", "2021-12-20",
        "--simulation-mode", "report_sim", "--tc", "0.005",
    ), capsys)
    assert rc == 0 and out["main_acceptance_passed"] is False, out
    assert out["recompute_check_passed"] is True and out["comparison_arm"] is True
    app_dir = Path(out["application_dir"])
    sdoc = json.loads((app_dir / "summary.json").read_text(encoding="utf-8"))
    assert sdoc["simulation_mode"] == "report_sim" and sdoc["strategy_params"]["cost_binding_mode"] == "bound_tc"
    assert sdoc["main_acceptance_passed"] is False
    md = (app_dir / "report.md").read_text(encoding="utf-8")
    assert "report_sim" in md and "2015" in md and "最小 12 只" in md and "乐观" in md and "非投资建议" in md


def test_delist_nonzero_recovery_not_reinvested_and_zero_recovery(
    base_env: dict[str, Any], tmp_path: Path, capsys,
) -> None:
    codes = base_env["codes"]
    # codes[0] 摘牌日选在 2021-12-27（2021-12-22 已进入退市整理期强清，覆盖强清/摘牌核销）
    target_d = "2021-12-27"
    for rec_rate, tag in ((0.0, "r0"), (0.35, "r35")):
        env = _fresh(
            base_env, tmp_path / tag, mutate_stock_basic={codes[0]: target_d},
            suspend_code_from=(codes[0], "2021-12-20", "2021-12-26"),
        )
        pfile = tmp_path / tag / "params.json"
        pfile.parent.mkdir(parents=True, exist_ok=True)
        pfile.write_text(json.dumps({"delisted_residual_recovery_rate": rec_rate}), encoding="utf-8")
        rc, out = _run_cli(_bt_args(
            env, "--start", "2021-12-01", "--end", "2021-12-31", "--strategy-params-file", str(pfile),
        ), capsys)
        assert rc == 0 and out["recompute_check_passed"] is True, out
        app_dir = Path(out["application_dir"])
        sdoc = json.loads((app_dir / "summary.json").read_text(encoding="utf-8"))
        assert sdoc["delisted_writeoff_summary"]["n_delisted_writeoff_events"] >= 1
        if rec_rate != 0.0:
            md = (app_dir / "report.md").read_text(encoding="utf-8")
            assert "非默认退市残值回收率" in md
        wo = pl.read_parquet(app_dir / "delisted_writeoff_events.parquet")
        if rec_rate == 0.0:
            # codes[0] 若在摘牌前强清则核销事件为 0 或 cash_recovered=0；验证所有核销事件现金回收严格为 0
            for r in wo.to_dicts():
                assert r["cash_recovered"] == 0.0
                assert r["delisted_writeoff_loss"] == pytest.approx(r["v_last"], rel=1e-12)
        else:
            found_pos = False
            for r in wo.to_dicts():
                assert r["recovery_rate"] == pytest.approx(0.35)
                assert r["cash_recovered"] == pytest.approx(0.35 * r["v_last"], rel=1e-12)
                if r["cash_recovered"] > 0:
                    found_pos = True
            assert found_pos, "0.35 回收率测试应至少发生一笔非零现金回收"
            # 非调仓日不重新投资：trades_daily 在非调仓日不得出现买单
            reb_dates = set(pl.read_parquet(app_dir / "rebalance_events.parquet")["trade_date"].to_list())
            tr = pl.read_parquet(app_dir / "trades_daily.parquet")
            for trow in tr.to_dicts():
                if trow["trade_date"] not in reb_dates:
                    assert trow["side"] != "buy", f"非调仓日 {trow['trade_date']} 不应买入再投资"


def test_default17_scenario_matrix_and_mutual_exclusion(
    base_env: dict[str, Any], tmp_path: Path, capsys,
) -> None:
    env = _fresh(base_env, tmp_path)
    rc, out = _run_cli(_bt_args(
        env, "--start", "2021-12-01", "--end", "2021-12-20", "--scenario-matrix", "default17",
    ), capsys)
    assert rc == 0 and out["status"] == "ok", out
    assert out["scenario_matrix_dir"] and out["scenario_matrix_dir"] == out["application_dir"]
    group_dir = Path(out["scenario_matrix_dir"])
    assert (group_dir / "scenario_matrix_summary.json").is_file() and (group_dir / "report.md").is_file()
    ms = json.loads((group_dir / "scenario_matrix_summary.json").read_text(encoding="utf-8"))
    assert ms["schema_version"] == "scenario_matrix_summary/v1" and ms["scenario_count"] == 17
    assert len({s["strategy_params_hash"] for s in ms["scenarios"]}) == 17
    non_comp = [s["scenario_id"] for s in ms["scenarios"] if not s["comparison_arm"]]
    assert non_comp == ["tradable_main"]
    for s in ms["scenarios"]:
        assert s["recompute_check_passed"] is True
        sdir = group_dir / "scenarios" / s["scenario_id"]
        assert (sdir / "summary.json").is_file() and (sdir / "report.md").is_file()
        assert (sdir / "run_manifest.json").is_file()

    # 互斥用例：全部 exit 2 invalid_arguments
    for extra in (
        ["--scenario-matrix", "default17", "--delta-ind", "0.1"],
        ["--scenario-matrix", "default17", "--tc", "0.003"],
        ["--scenario-matrix", "default17", "--simulation-mode", "tradable_sim"],
        ["--scenario-matrix", "unknown_matrix"],
    ):
        rc2, out2 = _run_cli(_bt_args(
            env, "--start", "2021-12-01", "--end", "2021-12-10", *extra,
        ), capsys)
        assert rc2 == 2 and out2["error_kind"] == "invalid_arguments", (extra, out2)

    # signal 模式下 --scenario-matrix exit 2
    rc3, out3 = _run_cli([
        "apply", "--mode", "signal", "--scenario-matrix", "default17",
        "--store-dir", str(env["store_root"]),
        "--input-snapshot", str(env["input_snapshot"]),
        "--factor-snapshot", str(env["factor_snapshot"]),
        "--factor-set-manifest", str(env["factor_manifest_path"]),
    ], capsys)
    assert rc3 == 2 and out3["error_kind"] == "invalid_arguments", out3


def test_holdout_sealed_guard_and_unseal_once_end_to_end(
    base_env: dict[str, Any], tmp_path: Path, capsys,
) -> None:
    env = _fresh(base_env, tmp_path)
    apps_root = env["store_root"] / "applications"
    before = set(apps_root.glob("*")) if apps_root.exists() else set()

    # 未授权触碰 Holdout → exit 1 holdout_sealed 且不建目录
    rc0, out0 = _run_cli(_bt_args(
        env, "--start", "2021-12-20", "--end", "2022-01-10",
    ), capsys)
    assert rc0 == 1 and out0["error_kind"] == "holdout_sealed", out0
    after0 = set(apps_root.glob("*")) if apps_root.exists() else set()
    assert after0 == before

    # 授权解封一次（窗口覆盖 end）
    grant = ho_mod.grant_unseal(
        env["store_root"], approved_by="t9-test", factor_set_manifest=base_env["factor_manifest"],
        start="2022-01-01", end="2022-01-31", unseal_id="U-T9-TEST-1",
    )
    uid = grant["unseal_id"] if isinstance(grant, dict) and grant.get("unseal_id") else "U-T9-TEST-1"
    rc1, out1 = _run_cli(_bt_args(
        env, "--start", "2021-12-20", "--end", "2022-01-10", "--unseal-id", uid,
    ), capsys)
    assert rc1 == 0 and out1["holdout"]["holdout_metrics_included"] is True, out1
    assert out1["max_loaded_trade_date"] >= "2022-01-04"
    assert audit_mod.run_recompute_check(Path(out1["application_dir"]))["passed"] is True
    st1 = ho_mod.derive_store_holdout_state(env["store_root"])
    assert st1.get("holdout_state") == "unsealed_once", st1

    # 第二次用同 unseal_id 或新 run 重算 Holdout → exit 1 holdout_already_unsealed
    rc2, out2 = _run_cli(_bt_args(
        env, "--start", "2021-12-20", "--end", "2022-01-10", "--unseal-id", uid,
    ), capsys)
    assert rc2 == 1 and out2["error_kind"] == "holdout_already_unsealed", out2


def test_backtest_holdout_unseal_tamper_audit_records_failed_not_partial_for_retry(
    base_env: dict[str, Any], tmp_path: Path, capsys, monkeypatch,
) -> None:
    env = _fresh(base_env, tmp_path)
    ho_mod.grant_unseal(
        env["store_root"], approved_by="t9-test", factor_set_manifest=base_env["factor_manifest"],
        start="2022-01-01", end="2022-01-31", unseal_id="U-T9-RETRY-1",
    )

    def fake_bad_audit(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {
            "performed": True, "passed": False, "tolerance": 1e-10, "max_abs_diff": 1.0,
            "checks": {"metrics_recompute": {"passed": False}},
        }

    monkeypatch.setattr(audit_mod, "run_recompute_check", fake_bad_audit)
    rc1, out1 = _run_cli(_bt_args(
        env, "--start", "2021-12-20", "--end", "2022-01-10", "--unseal-id", "U-T9-RETRY-1",
    ), capsys)
    assert rc1 == 1 and out1["error_kind"] == "recompute_check_failed", out1
    # partial_metrics_written=false → 同 U 可重试（账本仍未破封）
    st = ho_mod.derive_store_holdout_state(env["store_root"])
    assert st.get("holdout_state") == "sealed", st

    monkeypatch.undo()
    # monkeypatch.undo 会撤销 fixture 自带撤销? 直接恢复原函数引用更稳：
    monkeypatch.setattr(audit_mod, "run_recompute_check", bt_mod.audit_mod.run_recompute_check)
    # 重新导入原函数以防 undo 已恢复：直接调用原始 audit 模块函数
    from qstock_factor.apply.audit import run_recompute_check as real_audit
    monkeypatch.setattr(audit_mod, "run_recompute_check", real_audit)
    rc2, out2 = _run_cli(_bt_args(
        env, "--start", "2021-12-20", "--end", "2022-01-10", "--unseal-id", "U-T9-RETRY-1",
    ), capsys)
    assert rc2 == 0 and out2["holdout"]["holdout_metrics_included"] is True, out2


def test_backtest_main_acceptance_seven_conditions_breakdown() -> None:
    good = {
        "recompute_check_passed": True, "simulation_mode": "tradable_sim",
        "universe_includes_delisted": True, "delisted_inputs_ok": True,
        "limit_detection_mode": "exact_raw_limit_price", "preclose_missing_count": 0,
        "benchmark_modes_ok": True, "benchmark_unavailable_count": 0,
        "approval_status": "approved_default", "external_input_status": "ready",
        "factor_set_id": "report191", "n_factor_ids": 191,
        "non_default_strategy_params": False, "comparison_arm": False,
        "touches_holdout": False, "unseal_valid": False, "holdout_state": "sealed",
    }
    base = bt_mod.evaluate_main_acceptance(**good)
    assert base == {"main_acceptance_passed": True, "acceptance_block_reasons": []}
    mutations = [
        ({"recompute_check_passed": False}, "recompute_check_failed"),
        ({"simulation_mode": "report_sim"}, "simulation_mode_not_tradable_sim"),
        ({"universe_includes_delisted": False}, "universe_missing_delisted_inputs"),
        ({"limit_detection_mode": "ratio_approx_degraded"}, "limit_detection_degraded"),
        ({"benchmark_unavailable_count": 1}, "benchmark_constraints_unavailable_period"),
        ({"approval_status": "draft"}, "factor_set_not_approved_default"),
        ({"external_input_status": "not_ready"}, "external_input_not_ready"),
        ({"non_default_strategy_params": True}, "non_default_strategy_params"),
        ({"comparison_arm": True}, "comparison_arm_true"),
        ({"holdout_state": "broken"}, "holdout_unseal_invalid_or_broken"),
        ({"touches_holdout": True, "unseal_valid": False}, "holdout_unseal_invalid_or_broken"),
    ]
    for patch, reason in mutations:
        r = bt_mod.evaluate_main_acceptance(**{**good, **patch})
        assert r["main_acceptance_passed"] is False and reason in r["acceptance_block_reasons"], (patch, r)
    # 官方文号未核验布尔不在七条硬条件内
    assert bt_mod.compute_severe_warnings(signal_available_ratio=0.95, signal_unavailable_streak_max=20) == []


def test_benchmark_l4_unavailable_backtest_holds_prev_without_l4_acceptance(
    base_env: dict[str, Any], tmp_path: Path, capsys,
) -> None:
    env = _fresh(base_env, tmp_path)
    pre_dates = env["all_dates"]
    codes = env["codes"]
    avail = np.ones(len(pre_dates), dtype=bool)
    modes: list[str] = []
    for i, d in enumerate(pre_dates):
        if "2021-12-15" <= d <= "2021-12-17":
            avail[i] = False
            modes.append(MODE_L4)
        else:
            modes.append(MODE_L1)
    bwr = BenchmarkWeightsResult(
        trade_dates=tuple(pre_dates), stock_codes=tuple(codes),
        weights=np.ones((len(pre_dates), len(codes))) / len(codes), available=avail,
        benchmark_weight_mode=modes,
        audit_rows=[
            {
                "trade_date": d, "benchmark_weight_mode": modes[i], "available": bool(avail[i]),
                "anchor_date": d, "stale_anchor_days": 0, "benchmark_weight_coverage": 1.0, "sum_b": 1.0,
            }
            for i, d in enumerate(pre_dates)
        ],
        mode_shares={MODE_L1: 0.9, MODE_L4: 0.1}, tracking_diagnostics={}, anchor_params={}, index_code_used="000905.SH",
        fallback_index_code_used=False, anchor_audit={}, disclosures={},
    )
    bmat = write_benchmark_weights_artifact(bwr, store_dir=tmp_path / "b_l4_store")
    rc, out = _run_cli(_bt_args(
        env, "--start", "2021-12-01", "--end", "2021-12-24", "--benchmark-weights", str(bmat.manifest_path),
    ), capsys)
    assert rc == 0 and out["main_acceptance_passed"] is False, out
    sdoc = json.loads((Path(out["application_dir"]) / "summary.json").read_text(encoding="utf-8"))
    assert sdoc["solver_status_counts"].get("benchmark_unavailable_hold_prev", 0) >= 1
    assert "benchmark_constraints_unavailable_period" in sdoc["acceptance_block_reasons"]



def test_backtest_zero_slippage_executes_at_open_ref(base_env: dict[str, Any], tmp_path: Path, capsys) -> None:
    env = _fresh(base_env, tmp_path)
    rc, out = _run_cli(_bt_args(
        env, "--start", "2021-12-01", "--end", "2021-12-20",
        "--slippage-buy", "0.0", "--slippage-sell", "0.0",
    ), capsys)
    assert rc == 0 and out["recompute_check_passed"] is True, out
    tr = pl.read_parquet(Path(out["application_dir"]) / "trades_daily.parquet")
    assert tr.height > 0
    for r in tr.to_dicts():
        assert abs(r["price_exec"] - r["price_open_ref"]) < 1e-12
        assert abs(r["slippage_cost"]) < 1e-12


def test_severe_warnings_redbox_on_first_screen() -> None:
    md = bt_mod._render_backtest_report_md(
        {
            "run_id": "r1", "weight_stage": "executable_at_open", "strategy_params_hash": "sha256:" + "0" * 64,
            "override_diff": {}, "forced_hold_ratio": 0.25, "signal_diagnostics": {"signal_available_ratio": 0.5},
            "turnover": {"active_turnover_oneway_mean": 0.3}, "solver_status_counts": {}, "skip_reason_counts": {},
            "main_acceptance_passed": False, "acceptance_block_reasons": ["comparison_arm_true"],
            "severe_warnings": ["signal_available_ratio_low"], "recompute_check": {"checks": {}},
            "performance": {}, "official_verification": {}, "files": {},
            "window_start": "2021-12-01", "window_end": "2021-12-20", "holdout": {"holdout_state": "sealed"},
            "simulation_mode": "tradable_sim", "strategy_params": {},
        },
        ctx=None,
        require_main_acceptance=False,
    )
    top = md[:2000]
    assert "【严重警示 severe_warnings】" in top and "signal_available_ratio_low" in top
    assert "forced_hold_ratio" in top


def test_contract_snapshot_four_commands_and_backtest_flags() -> None:
    doc = json.loads(Path("docs/contracts/qstock-factor-contract.json").read_text(encoding="utf-8"))
    assert doc["cli"]["command_count"] == 4
    assert sorted(c["name"] for c in doc["cli"]["commands"]) == ["apply", "inspect", "materialize", "research"]
    raw = json.dumps(doc, ensure_ascii=False)
    assert "--scenario-matrix" in raw and "--require-main-acceptance" in raw and "backtest" in raw



def test_backtest_report_header_official_notices(base_env, tmp_path, capsys) -> None:
    env = _fresh(base_env, tmp_path)
    args = _bt_args(env, "--start", "2021-11-01", "--end", "2021-12-20")
    rc, out = _run_cli(args, capsys)
    assert rc == 0, out
    md = (Path(out["application_dir"]) / "report.md").read_text(encoding="utf-8")
    head = md[:1500]
    assert "印花税费率切点官方原文待核验" in head
    assert "limit_rule_official_doc_verified=false" in head
