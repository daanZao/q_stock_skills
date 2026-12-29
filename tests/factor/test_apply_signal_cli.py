"""T8 (#470) `apply --mode signal` 端到端、参数/门禁与 E(ε) 研究一致性测试（纯离线、零 PG、固定日期）。"""

from __future__ import annotations

import itertools
import json
import math
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pyarrow.parquet as pq
import pytest

from qstock_factor import cli, constants
from qstock_factor.apply import engine as eng
from qstock_factor.domain import contracts
from qstock_factor.risk.benchmark import (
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


def _iso(d: date) -> str:
    return d.isoformat()


def _biz_dates(start: str, end: str) -> list[str]:
    d0 = date.fromisoformat(start)
    d1 = date.fromisoformat(end)
    out: list[str] = []
    cur = d0
    while cur <= d1:
        if cur.weekday() < 5:
            out.append(_iso(cur))
        cur += timedelta(days=1)
    return out


def _run_cli(argv: list[str], capsys) -> tuple[int, dict[str, Any]]:
    rc = cli.main(argv)
    cap = capsys.readouterr()
    lines = [ln for ln in cap.out.splitlines() if ln.strip()]
    assert len(lines) == 1, f"stdout 应恰好一行 JSON: {cap.out!r} stderr={cap.err[-400:]!r}"
    return rc, json.loads(lines[0])


def _build_env(
    base: Path,
    *,
    n_stocks: int = 270,
    include_holdout_physical: bool = True,
    partial_input: bool = False,
    lookback_t: int = 250,
    pre_start: str = "2020-11-02",
) -> dict[str, Any]:
    store_root = base / "store"
    in_dir = base / "input_snap"
    pre_dates = _biz_dates(pre_start, "2021-12-28")  # last_closed = 2021-12-28
    holdout_dates = _biz_dates("2022-01-04", "2022-01-14")
    all_dates = pre_dates + (holdout_dates if include_holdout_physical else [])

    fx = build_input_snapshot_fixture(in_dir, n_stocks=n_stocks, n_days=30, m_break=False, partial_test_mode=False)
    codes = sorted(fx["codes"])[:n_stocks]
    target_idx_in_pre = len(pre_dates) - 1

    rng = np.random.default_rng(20261229)
    rows: list[dict[str, Any]] = []
    prev_close = np.full(n_stocks, 20.0)
    for ti, d in enumerate(all_dates):
        m_row = 1.0
        for j, code in enumerate(codes):
            ret_j = float(rng.normal(0.0, 0.012))
            raw_c = float(prev_close[j]) * (1.0 + ret_j)
            raw_o = float(prev_close[j]) * (1.0 + 0.4 * ret_j)
            tradestatus = 1.0
            vol = 1_000_000.0
            is_st = False
            preclose = float(prev_close[j])
            if d <= "2021-12-28" and ti == target_idx_in_pre:
                # 目标日制造精确涨停开盘（j=1）与停牌（j=2）、ST（j=5）与缺前收（j=7）
                if j == 1:
                    preclose, raw_o, raw_c = 10.0, 11.0, 11.0
                if j == 2:
                    tradestatus, vol = 0.0, 0.0
                if j == 5:
                    is_st = True
                if j == 7:
                    preclose = None
            if j == 7 and preclose is None:
                rows.append({
                    "trade_date": d, "stock_code": code,
                    "raw_open": None if d <= "2021-12-28" else raw_o, "raw_high": raw_c * 1.01, "raw_low": raw_c * 0.99,
                    "raw_close": raw_c, "volume": vol, "amount_wan": vol * raw_c / 10000.0,
                    "preclose_raw": None, "m_common": m_row, "tradestatus": tradestatus, "is_st": is_st,
                })
                prev_close[j] = raw_c
                continue
            rows.append({
                "trade_date": d, "stock_code": code,
                "raw_open": raw_o, "raw_high": max(raw_o, raw_c) * 1.005, "raw_low": min(raw_o, raw_c) * 0.995,
                "raw_close": raw_c, "volume": vol, "amount_wan": vol * raw_c / 10000.0,
                "preclose_raw": preclose, "m_common": m_row, "tradestatus": tradestatus, "is_st": is_st,
            })
            prev_close[j] = raw_c

    panel_rel = "panel/daily.parquet"
    pdf = pl.DataFrame(rows).sort(["trade_date", "stock_code"])
    pdf_path = in_dir / panel_rel
    pq.write_table(pdf.to_arrow(), pdf_path, compression="zstd")

    # sw_industry_class 与 namechange 分片
    ind_rel = "sw_industry_class/industry.parquet"
    ind_df = pl.DataFrame([
        {
            "stock_code": code,
            "board_code": SW_SAMPLE_CODES[j % len(SW_SAMPLE_CODES)],
            "effective_date": "2010-01-01",
            "in_date": "2010-01-01",
            "source_system": "sw",
        }
        for j, code in enumerate(codes)
    ])
    (in_dir / ind_rel).parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(ind_df.to_arrow(), in_dir / ind_rel, compression="zstd")

    nc_rel = "namechange/namechange.parquet"
    nc_df = pl.DataFrame([
        {
            "ts_code": f"{codes[3]}.SH", "name": "退市测试", "start_date": "2021-12-20",
            "end_date": "2022-01-20", "ann_date": "2021-12-15", "change_reason": "退市整理期",
        },
        {
            "ts_code": f"{codes[4]}.SH", "name": "历史退市", "start_date": "2021-10-01",
            "end_date": "2021-10-10", "ann_date": "2021-09-20", "change_reason": "退市整理期",
        },
    ], schema_overrides={"end_date": pl.String})
    (in_dir / nc_rel).parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(nc_df.to_arrow(), in_dir / nc_rel, compression="zstd")

    cal_rel = "trade_calendar/calendar.parquet"
    cal_dates = _biz_dates(pre_start, "2022-01-12")
    cal_df = pl.DataFrame({"trade_date": cal_dates, "is_open": [True] * len(cal_dates)})
    (in_dir / cal_rel).parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(cal_df.to_arrow(), in_dir / cal_rel, compression="zstd")

    m = dict(fx["manifest"])
    m["partial_test_mode"] = False
    m["date_start"] = all_dates[0]
    m["date_end"] = all_dates[-1]
    m["universe_codes_sha256"] = constants.canonical_sha256(sorted(codes))
    m["files"] = [
        {"path": panel_rel, "rows": pdf.height, "sha256": runs_mod.sha256_file(pdf_path),
         "columns": pdf.columns, "kind": "daily_panel", "date_start": all_dates[0], "date_end": all_dates[-1]},
        {"path": ind_rel, "rows": ind_df.height, "sha256": runs_mod.sha256_file(in_dir / ind_rel),
         "columns": ind_df.columns, "kind": "sw_industry_class"},
        {"path": nc_rel, "rows": nc_df.height, "sha256": runs_mod.sha256_file(in_dir / nc_rel),
         "columns": nc_df.columns, "kind": "namechange"},
        {"path": cal_rel, "rows": cal_df.height, "sha256": runs_mod.sha256_file(in_dir / cal_rel),
         "columns": cal_df.columns, "kind": "trade_calendar"},
    ]
    m["row_counts"] = {"daily_panel": pdf.height, "sw_industry_class": ind_df.height, "namechange": nc_df.height, "trade_calendar": cal_df.height}
    m["input_data_version"] = ins.compute_input_data_version(m)
    (in_dir / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")

    mp, fman = write_factor_set_manifest_for(base / "fman", FACTOR_IDS, tag="t8", approval_status="approved_default")
    fman["min_cross_section_n"] = 250
    fman["min_joint_residual_df"] = 100
    fman["factor_return_lookback_T"] = lookback_t
    fman["warmup_max_missing_slots"] = 20
    fman["universe_includes_delisted"] = False
    fman["delisted_staging_ref"] = None

    # 真实 X_style 快照（cne5_avail_report14_v1）写入 store
    xs_rng = np.random.default_rng(7)
    comp = XStyleComputation(
        trade_dates=tuple(pre_dates),
        stock_codes=tuple(codes),
        risk_model_version=constants.RISK_MODEL_AVAIL,
        style_columns=list(constants.STYLE_9),
        x_style=xs_rng.normal(0.0, 1.0, size=(len(pre_dates), n_stocks, 9)),
        size_missing_mask=np.zeros((len(pre_dates), n_stocks), dtype=bool),
        style_missing_mask=np.zeros((len(pre_dates), n_stocks, 9), dtype=bool),
        style_missing_sources=[[[] for _ in range(n_stocks)] for _ in range(len(pre_dates))],
        anchors=[
            {
                "P_ref": 1.0, "FY_ref": 1.0, "P_ref_coverage": 1.0, "FY_ref_coverage": 1.0,
                "statutory_P_ref": 1.0, "statutory_FY_ref": 1.0,
            }
            for _ in pre_dates
        ],
        audit={
            "fixture": "t8",
            "size_total_mv_coverage_daily": [1.0] * len(pre_dates),
            "size_missing_codes_by_warning_day": {},
            "style_coverage_daily": [{st: 1.0 for st in constants.STYLE_9} for _ in pre_dates],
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
    errs = mans.validate_factor_set_manifest(fman, ref_base_dir=mp.parent, check_files=True)
    assert errs == [], errs

    # 真实中证500 b 快照
    bw_arr = np.ones((len(pre_dates), n_stocks), dtype=float) / n_stocks
    bwr = BenchmarkWeightsResult(
        trade_dates=tuple(pre_dates),
        stock_codes=tuple(codes),
        weights=bw_arr,
        available=np.ones(len(pre_dates), dtype=bool),
        benchmark_weight_mode=["report_exact"] * len(pre_dates),
        audit_rows=[
            {
                "trade_date": d, "benchmark_weight_mode": "report_exact", "available": True,
                "anchor_date": d, "stale_anchor_days": 0, "benchmark_weight_coverage": 1.0, "sum_b": 1.0,
            }
            for d in pre_dates
        ],
        mode_shares={"report_exact": 1.0},
        tracking_diagnostics={}, anchor_params={}, index_code_used="000905.SH",
        fallback_index_code_used=False, anchor_audit={}, disclosures={},
    )
    bm_mat = write_benchmark_weights_artifact(bwr, store_dir=store_root)

    # 物化因子快照再替换为覆盖全部 pre_dates 的单一分片（便于后段日期截面相关测试）
    mat_res = materialize_snapshot(
        input_snapshot=str(in_dir), store_root=str(store_root),
        factor_set_manifest=str(mp), start_date=pre_dates[0], end_date=pre_dates[5],
    )
    fs_dir = Path(mat_res["snapshot_dir"])
    fs_m_path = fs_dir / "manifest.json"
    fs_m = json.loads(fs_m_path.read_text(encoding="utf-8"))
    orig_cols = list(fs_m["files"][0]["columns"])

    alpha_signal = pl.read_parquet(in_dir / panel_rel).filter(pl.col("trade_date") <= pre_dates[-1]).sort(["trade_date", "stock_code"])
    closes_by_d = {
        d: arr for d, arr in zip(pre_dates, [alpha_signal.filter(pl.col("trade_date") == d)["raw_close"].to_numpy() for d in pre_dates])
    }
    close_mat = np.array([closes_by_d[d] for d in pre_dates], dtype=float)
    open_mat = np.array([
        alpha_signal.filter(pl.col("trade_date") == d)["raw_open"].to_numpy() for d in pre_dates
    ], dtype=float)
    # 用未来 2 期开盘收益作为 Alpha1 的代理使截面斜率/IR 非退化
    f1 = np.zeros_like(close_mat)
    for t in range(len(pre_dates)):
        t_lag = max(0, t - 3)
        f1[t] = (open_mat[t] / np.maximum(open_mat[t_lag], 1e-9) - 1.0) * 50.0 + np.arange(n_stocks)[None, :] * 0.001
    f2 = f1 * 0.05 + xs_rng.normal(0.0, 0.05, size=f1.shape)
    f3 = xs_rng.normal(0.0, 1.0, size=f1.shape)
    f4 = np.roll(f3, 3, axis=1) * 0.2

    shard_rel = f"{fs_m['files'][0]['shard']}/t8_all.parquet"
    out_fdf = pl.DataFrame({
        "trade_date": [date.fromisoformat(d) for d in pre_dates for _ in codes],
        "stock_code": codes * len(pre_dates),
        "Alpha1": f1.ravel(), "Alpha2": f2.ravel(), "Alpha3": f3.ravel(), "Alpha4": f4.ravel(),
    }).sort(["trade_date", "stock_code"])
    # 对齐原分片非因子列类型（scan_snapshot_columns 只读 factor 列+date/code）
    shard_path = fs_dir / shard_rel
    shard_path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(out_fdf.to_arrow(), shard_path, compression="zstd")
    entry = dict(fs_m["files"][0])
    entry.update({
        "path": shard_rel, "rows": out_fdf.height, "sha256": runs_mod.sha256_file(shard_path),
        "columns": list(out_fdf.columns), "date_start": pre_dates[0], "date_end": pre_dates[-1],
    })
    fs_m["files"] = [entry]
    fs_m["row_count"] = out_fdf.height
    fs_m["date_start"] = pre_dates[0]
    fs_m["date_end"] = pre_dates[-1]
    fs_m["manifest_content_sha256"] = _manifest_self_hash(fs_m)
    fs_m_path.write_text(json.dumps(fs_m, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    _ = orig_cols
    if partial_input:
        m["partial_test_mode"] = True
        m["input_data_version"] = ins.compute_input_data_version(m)
        (in_dir / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")

    return {
        "store_root": store_root,
        "input_snapshot": in_dir,
        "input_manifest": m,
        "factor_snapshot": fs_dir,
        "factor_manifest_path": mp,
        "factor_manifest": fman,
        "benchmark_manifest_path": bm_mat.manifest_path,
        "dates": pre_dates,
        "codes": codes,
        "last_closed": pre_dates[-1],
        "target_index": target_idx_in_pre,
    }


def _apply_args(env: dict[str, Any], *extra: str) -> list[str]:
    return [
        "apply", "--mode", "signal",
        "--store-dir", str(env["store_root"]),
        "--input-snapshot", str(env["input_snapshot"]),
        "--factor-snapshot", str(env["factor_snapshot"]),
        "--factor-set-manifest", str(env["factor_manifest_path"]),
        *extra,
    ]


# ---------------------------------------------------------------------------
# 1. weight_stage 四场景映射与 --as-of-open / --open-input-snapshot 成对规则
# ---------------------------------------------------------------------------

def test_weight_stage_four_scenarios_and_pair_rules() -> None:
    s, unresolved = eng.resolve_weight_stage(command_mode="signal", as_of_open=False)
    assert s == "planned_at_signal_close" and unresolved is True
    s2, u2 = eng.resolve_weight_stage(command_mode="signal", as_of_open=True, open_input_snapshot="/tmp/open_snap")
    assert s2 == "executable_at_open" and u2 is False
    s3, u3 = eng.resolve_weight_stage(command_mode="backtest", simulation_mode="tradable_sim")
    assert s3 == "executable_at_open" and u3 is False
    s4, u4 = eng.resolve_weight_stage(command_mode="backtest", simulation_mode="report_sim")
    assert s4 == "executable_at_open" and u4 is False

    with pytest.raises(Exception) as exc_info:
        eng.resolve_weight_stage(command_mode="signal", as_of_open=True)
    assert getattr(exc_info.value, "exit_code", None) == 2
    with pytest.raises(Exception) as exc_info2:
        eng.resolve_weight_stage(command_mode="backtest", as_of_open=True, open_input_snapshot="/tmp/x")
    assert getattr(exc_info2.value, "exit_code", None) == 2


def test_in_delist_period_uses_pit_namechange_never_backdated() -> None:
    nc = [
        {"ts_code": "600001.SH", "name": "退XX", "start_date": "2021-12-10", "end_date": "2021-12-24", "ann_date": "2021-12-08"},
        {"ts_code": "600002.SH", "name": "退YY", "start_date": "2021-12-10", "end_date": "2021-12-24", "ann_date": "2021-12-25"},
        {"ts_code": "600003.SH", "name": "正常股", "start_date": "2021-12-10", "end_date": None, "ann_date": "2021-12-01"},
    ]
    codes = ["600001", "600002", "600003"]
    in_d = eng.in_delist_period_mask(nc, codes, "2021-12-20")
    # 600001 在窗口内 True；600002 窗口内但 ann_date 未生效 False；600003 名称无退 False
    assert in_d.tolist() == [True, False, False]
    # 公告晚于窗口结束，2021-12-24 当日仍然 True（窗口闭区间），12-25 结束日次日 False
    assert eng.in_delist_period_mask(nc, codes, "2021-12-24").tolist() == [True, False, False]
    assert eng.in_delist_period_mask(nc, codes, "2021-12-25").tolist() == [False, False, False]
    assert eng.in_delist_period_mask([], codes, "2021-12-20").tolist() == [False, False, False]


# ---------------------------------------------------------------------------
# 2. 正常 signal 端到端：4/5 Parquet 契约、rank 排序、locks、summary/manifest/receipt 一致性
# ---------------------------------------------------------------------------

def test_signal_cli_default_close_stage_artifacts_and_consistency(tmp_path: Path, capsys) -> None:
    env = _build_env(tmp_path)
    rc, out = _run_cli(_apply_args(env), capsys)
    assert rc == 0, out
    assert out["status"] == "ok" and out["command"] == "apply" and out["mode"] == "signal"
    assert out["weight_stage"] == "planned_at_signal_close"
    assert out["main_acceptance_passed"] is False
    assert isinstance(out["acceptance_block_reasons"], list) and out["acceptance_block_reasons"]
    assert "recompute_check" in out and out["recompute_check"]["passed"] is True

    app_dir = Path(out["application_dir"])
    expected_files = {
        "alpha_scores.parquet", "ranked_candidates.parquet", "target_weights.parquet",
        "rebalance_plan.parquet", "summary.json",
    }
    # rebalance_plan 不命名 rebalance_orders
    assert (app_dir / "rebalance_plan.parquet").is_file()
    assert not (app_dir / "rebalance_orders.parquet").exists()
    assert expected_files.issubset({p.name for p in app_dir.iterdir()})

    summary = json.loads((app_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["schema_version"] == "factor_application_summary/v1"
    assert summary["command_mode"] == "signal" and summary["weight_stage"] == "planned_at_signal_close"
    assert summary["signal_consistency_check"]["passed"] is True
    assert summary["main_acceptance_passed"] is False and summary["acceptance_block_reasons"]
    assert summary["signal_date"] == env["last_closed"] < constants.HOLDOUT_START
    assert summary["historical_signal_as_of"] is False
    assert summary["style_snapshot_sha256_used"]
    assert summary["strategy_params_hash"] == contracts.strategy_params_hash(summary["strategy_params"])
    assert summary["strategy_params"]["fallback_policy"]["mode"] == "b_lex"

    run_id = out["run_id"]
    rman = json.loads((env["store_root"] / "runs" / run_id / "run_manifest.json").read_text(encoding="utf-8"))
    assert rman["weight_stage"] == summary["weight_stage"] == "planned_at_signal_close"
    receipt = json.loads((env["store_root"] / "runs" / run_id / "receipt.json").read_text(encoding="utf-8"))
    assert receipt["run_id"] == run_id
    oidx = (env["store_root"] / "registry" / "output_index.jsonl").read_text(encoding="utf-8")
    assert run_id in oidx and '"contains_holdout_metrics": false' in oidx.replace("False", "false")

    # alpha_scores 契约
    asc = pl.read_parquet(app_dir / "alpha_scores.parquet")
    assert set(asc.columns) == {
        "signal_date", "execution_date", "stock_code", "alpha_score",
        "is_in_joint_cross_section", "factor_set_manifest_hash",
    }
    assert asc["signal_date"].max() < date(2022, 1, 4)
    for r in asc.iter_rows(named=True):
        assert (r["alpha_score"] is not None) == bool(r["is_in_joint_cross_section"])

    # ranked_candidates：alpha_score 降序、stock_code 升序 tie-break、rank 连续
    rk = pl.read_parquet(app_dir / "ranked_candidates.parquet")
    assert set(rk.columns) == {
        "signal_date", "rank", "stock_code", "alpha_score", "is_st", "in_delist_period", "unknown_industry_flag",
    }
    r_rows = rk.sort("rank").to_dicts()
    assert [r["rank"] for r in r_rows] == list(range(1, len(r_rows) + 1))
    for a, b in itertools.pairwise(r_rows):
        assert (a["alpha_score"] > b["alpha_score"]) or (
            math.isclose(a["alpha_score"], b["alpha_score"], abs_tol=1e-15) and a["stock_code"] <= b["stock_code"]
        )
    # ST 股票不进入 U_t 候选
    st_code = env["codes"][5]
    assert st_code not in rk["stock_code"].to_list()

    # target_weights 15 列与预算/非负/权重一致性
    tw = pl.read_parquet(app_dir / "target_weights.parquet")
    for col in (
        "signal_date", "effective_trade_date", "stock_code", "w_target_full", "w_lp_var", "w_prev_drift",
        "b_leg_weight", "s_leg_weight", "is_held_prev", "is_new_candidate", "solver_status", "skip_reason",
        "base_infeasible_flag", "weight_stage", "open_locks_unresolved",
    ):
        assert col in tw.columns, col
    tw_d = {r["stock_code"]: r for r in tw.iter_rows(named=True)}
    assert all(r["weight_stage"] == "planned_at_signal_close" and r["open_locks_unresolved"] is True for r in tw_d.values())
    ws = np.array([r["w_target_full"] for r in tw_d.values()], dtype=float)
    assert np.all(np.isfinite(ws)) and np.all(ws >= -1e-12)
    if summary["solver_status"] in ("optimal", "optimal_relaxed"):
        assert abs(float(ws.sum()) - 1.0) < 1e-7
    # 停牌股（j=2）不买不卖；非买入池股（非 U_t ST）b_leg=0；退市整理期股（j=3）禁止买入
    r_susp = tw_d[env["codes"][2]]
    assert abs(r_susp["b_leg_weight"]) < 1e-12 and abs(r_susp["s_leg_weight"]) < 1e-12
    assert abs(tw_d[env["codes"][5]]["b_leg_weight"]) < 1e-12
    assert abs(tw_d[env["codes"][3]]["b_leg_weight"]) < 1e-12

    # rebalance_plan 与 target_weights 差额一致
    rp = pl.read_parquet(app_dir / "rebalance_plan.parquet")
    for col in ("signal_date", "trade_date", "stock_code", "side", "planned_weight_change"):
        assert col in rp.columns
    assert "rebalance_orders" not in rp.columns
    for r in rp.iter_rows(named=True):
        assert r["side"] in ("buy", "sell")
        diff = tw_d[r["stock_code"]]["w_target_full"] - tw_d[r["stock_code"]]["w_prev_drift"]
        assert abs(abs(r["planned_weight_change"]) - abs(diff)) < 1e-9
        assert (diff > 0 and r["side"] == "buy") or (diff < 0 and r["side"] == "sell")

    # 文件 sha256 与 summary.files 登记一致
    for rel, meta in summary["files"].items():
        assert (app_dir / rel).is_file()
        assert runs_mod.sha256_file(app_dir / rel) == meta["sha256"]


def test_signal_cli_as_of_open_stage_and_historical_date(tmp_path: Path, capsys) -> None:
    env = _build_env(tmp_path)
    rc, out = _run_cli(
        _apply_args(env, "--as-of-open", "--open-input-snapshot", str(env["input_snapshot"])), capsys,
    )
    assert rc == 0, out
    assert out["weight_stage"] == "executable_at_open"
    summary = json.loads((Path(out["application_dir"]) / "summary.json").read_text(encoding="utf-8"))
    rman = json.loads((env["store_root"] / "runs" / out["run_id"] / "run_manifest.json").read_text(encoding="utf-8"))
    assert summary["weight_stage"] == rman["weight_stage"] == "executable_at_open"
    tw = pl.read_parquet(Path(out["application_dir"]) / "target_weights.parquet")
    assert all(v is False for v in tw["open_locks_unresolved"].to_list())

    # 历史显式 --as-of-date
    hist_date = _biz_dates("2021-12-01", "2021-12-01")[0]
    assert hist_date in env["dates"]
    rc2, out2 = _run_cli(_apply_args(env, "--as-of-date", hist_date), capsys)
    assert rc2 == 0, out2
    s2 = json.loads((Path(out2["application_dir"]) / "summary.json").read_text(encoding="utf-8"))
    assert s2["historical_signal_as_of"] is True and s2["signal_date"] == hist_date
    tw2 = pl.read_parquet(Path(out2["application_dir"]) / "target_weights.parquet")
    assert set(tw2["signal_date"].to_list()) == {date.fromisoformat(hist_date)}


# ---------------------------------------------------------------------------
# 3. 同一点位同一路径 E(ε) 与 research alpha_hat 逐股 <1e-12
# ---------------------------------------------------------------------------

def test_apply_epsilon_matches_research_alpha_hat(tmp_path: Path, capsys) -> None:
    from qstock_factor.domain import universe as uni_mod
    from qstock_factor.research import cross_section as cs_mod
    from qstock_factor.research import engine as reng
    from qstock_factor.research import windows as win_mod

    env = _build_env(tmp_path)
    rc, out = _run_cli(_apply_args(env, "--benchmark-weights", str(env["benchmark_manifest_path"])), capsys)
    assert rc == 0, out

    loaded = ins.load_input_snapshot(str(env["input_snapshot"]))
    all_d = [d.isoformat() if isinstance(d, date) else str(d)[:10] for d in loaded.trade_dates]
    keep = [i for i, d in enumerate(all_d) if d < constants.HOLDOUT_START]
    dates = [all_d[i] for i in keep]
    codes = list(env["codes"])
    arr = loaded.arrays

    def _sl(name: str):
        v = getattr(arr, name, None)
        return None if v is None else np.asarray(v)[keep]

    u_res = uni_mod.compute_universe_mask(codes, is_st=_sl("is_st"), tradestatus=_sl("tradestatus"), volume=_sl("volume"))
    u_arr = _sl("universe_mask")
    u_mask = np.asarray(u_arr, dtype=bool) if u_arr is not None and u_arr.shape == (len(dates), len(codes)) else np.asarray(u_res.mask, dtype=bool)
    Z = np.asarray(uni_mod.compute_x_industry(
        dates, codes, reng._load_industry_records(Path(env["input_snapshot"]), loaded.manifest),
    ).x_industry, dtype=np.float64)
    X = reng._build_factor_tensor(env["store_root"], str(env["factor_snapshot"]), FACTOR_IDS, dates, codes, cutoff=constants.HOLDOUT_START)
    o_qfq = np.asarray(_sl("raw_open"), dtype=float) * np.asarray(_sl("m_common"), dtype=float)
    R2, _ = win_mod.compute_open_returns(o_qfq, d=2, lag=1, trade_dates=dates, holdout_start=constants.HOLDOUT_START)
    f_joint = np.full((len(dates), len(FACTOR_IDS)), np.nan)
    for s in range(len(dates)):
        rj = cs_mod.joint_slopes(R2[s], X[s], Z[s], mask=u_mask[s], mode="spec_recommended_zresid", min_cross_section_n=250, min_joint_residual_df=100)
        if rj["skip_reason"] is None:
            f_joint[s] = rj["f"]
    t0 = env["last_closed"]
    sel = win_mod.select_factor_return_window(
        f_joint, dates, t0=t0, h=2, execution_lag_open_bars=1, lookback_T=250, max_missing_slots=20,
    )
    assert sel.warmup_status == "ready"
    i0 = dates.index(t0)
    sig_m = u_mask[i0] & np.all(np.isfinite(X[i0]), axis=1)
    u_resid = cs_mod.project_residuals(X[i0], Z[i0], sig_m, mode="spec_recommended_zresid", min_cross_section_n=250)["residuals"]
    ref_alpha = cs_mod.alpha_exposure_from_residuals(u_resid, sel.mu_hat_f)

    asc = pl.read_parquet(Path(out["application_dir"]) / "alpha_scores.parquet")
    amap = {r["stock_code"]: r["alpha_score"] for r in asc.iter_rows(named=True)}
    diffs = []
    for j, c in enumerate(codes):
        a_apply = amap[c]
        a_ref = float(ref_alpha[j]) if np.isfinite(ref_alpha[j]) else None
        if a_apply is None or a_ref is None:
            assert a_apply is None and a_ref is None
        else:
            diffs.append(abs(a_apply - a_ref))
    assert diffs and max(diffs) < 1e-12, max(diffs or [0])


# ---------------------------------------------------------------------------
# 4. 门禁与 fail-closed 负例：锁键、输入版本、partial、X_style、Holdout、未收盘、L4
# ---------------------------------------------------------------------------

def test_signal_cli_param_and_input_guards(tmp_path: Path, capsys) -> None:
    env = _build_env(tmp_path)

    # 5 研究锁键不一致 → exit 2 research_config_mismatch
    bad_pfile = tmp_path / "bad_params.json"
    bad_pfile.write_text(json.dumps({"min_cross_section_n": 200}), encoding="utf-8")
    rc, out = _run_cli(_apply_args(env, "--strategy-params-file", str(bad_pfile)), capsys)
    assert rc == 2 and out["error_kind"] == "research_config_mismatch", out

    # 非默认因子集合/非法 flag 组合 exit 2
    for extra in (
        ["--as-of-open"],
        ["--open-input-snapshot", str(env["input_snapshot"])],
        ["--mode", "backtest", "--as-of-open"],
        ["--start", "2021-11-01", "--end", "2021-11-10"],
    ):
        # --mode backtest 覆盖前面的 --mode signal
        rc_x, out_x = _run_cli(_apply_args(env, *extra), capsys)
        assert rc_x == 2 and out_x["status"] == "error", (extra, rc_x, out_x)

    # 因子列不存在 → factor_not_in_snapshot exit 1
    fman2 = json.loads(json.dumps(env["factor_manifest"]))
    fman2["factor_ids"] = ["Alpha1", "Alpha191"]
    contracts.refresh_hashes(fman2)
    p2 = tmp_path / "fman_missing.json"
    p2.write_text(json.dumps(fman2), encoding="utf-8")
    rc, out = _run_cli([
        "apply", "--mode", "signal", "--store-dir", str(env["store_root"]),
        "--input-snapshot", str(env["input_snapshot"]), "--factor-snapshot", str(env["factor_snapshot"]),
        "--factor-set-manifest", str(p2),
    ], capsys)
    assert rc == 1 and out["error_kind"] == "factor_not_in_snapshot", out

    # 未物化 X_style（占位 spec ref）→ style_snapshot_not_materialized（非 manifest_schema_invalid）
    fman3 = json.loads(json.dumps(env["factor_manifest"]))
    fman3["style_snapshot_ref"] = {
        "schema": "x_style_snapshot_spec_reference/v1", "uri": str(tmp_path / "nonexistent_x_style_index.json"),
        "sha256": "sha256:" + "0" * 64, "risk_model_version": constants.RISK_MODEL_AVAIL,
    }
    contracts.refresh_hashes(fman3)
    p3 = tmp_path / "fman_xstyle_placeholder.json"
    p3.write_text(json.dumps(fman3), encoding="utf-8")
    rc, out = _run_cli([
        "apply", "--mode", "signal", "--store-dir", str(env["store_root"]),
        "--input-snapshot", str(env["input_snapshot"]), "--factor-snapshot", str(env["factor_snapshot"]),
        "--factor-set-manifest", str(p3),
    ], capsys)
    assert rc == 1 and out["error_kind"] == "style_snapshot_not_materialized", out

    # Holdout 未授权 → holdout_sealed（物理行跨过 2022-01-04，但 --as-of-date 指向 Holdout）
    rc, out = _run_cli(_apply_args(env, "--as-of-date", "2022-01-04"), capsys)
    assert rc == 1 and out["error_kind"] == "holdout_sealed", out

    # 未收盘/非已收盘交易日（在日历上、但晚于快照最近已收盘交易日且 < Holdout）→ signal_target_not_closed
    rc, out = _run_cli(_apply_args(env, "--as-of-date", "2021-12-29"), capsys)
    assert rc == 1 and out["error_kind"] == "signal_target_not_closed", out

    # partial_test_mode 输入快照 → partial_snapshot_forbidden
    env_p = _build_env(tmp_path / "partial", partial_input=True)
    rc, out = _run_cli(_apply_args(env_p), capsys)
    assert rc == 1 and out["error_kind"] == "partial_snapshot_forbidden", out


def test_signal_l4_benchmark_and_signal_unavailable_priority(tmp_path: Path, capsys) -> None:
    env = _build_env(tmp_path)
    # 构造 b 在目标日 available=False 的 L4 快照
    dates = env["dates"]
    codes = env["codes"]
    avail = np.ones(len(dates), dtype=bool)
    avail[-1] = False
    bwr = BenchmarkWeightsResult(
        trade_dates=tuple(dates), stock_codes=tuple(codes),
        weights=np.ones((len(dates), len(codes))) / len(codes), available=avail,
        benchmark_weight_mode=["report_exact"] * len(dates),
        audit_rows=[
            {
                "trade_date": d, "benchmark_weight_mode": "report_exact", "available": bool(avail[i]),
                "anchor_date": d, "stale_anchor_days": 0, "benchmark_weight_coverage": 1.0, "sum_b": 1.0,
            }
            for i, d in enumerate(dates)
        ],
        mode_shares={"report_exact": 1.0}, tracking_diagnostics={}, anchor_params={}, index_code_used="000905.SH",
        fallback_index_code_used=False, anchor_audit={}, disclosures={},
    )
    bmat = write_benchmark_weights_artifact(bwr, store_dir=tmp_path / "b_l4_store")
    before_dirs = set((env["store_root"] / "applications").glob("*")) if (env["store_root"] / "applications").exists() else set()
    rc, out = _run_cli(_apply_args(env, "--benchmark-weights", str(bmat.manifest_path)), capsys)
    assert rc == 1 and out["error_kind"] == "benchmark_constraints_unavailable", out
    after_dirs = set((env["store_root"] / "applications").glob("*"))
    assert after_dirs == before_dirs, "L4 信号拒绝时不得发布含 target_weights 的半成品目录"

    # 信号自身不可用（warmup 不足：lookback_T=250 在仅 ~56 日历史快照上必然 warmup_incomplete）+ b L4 同时不可用
    # → signal_unavailable_hold_prev / skip_reason="signal_unavailable"（信号优先级高于 L4 基准）
    env_w = _build_env(tmp_path / "warmup", pre_start="2021-11-01")
    # 令 manifest lookback_T 与 params 默认一致（250）：修改 strategy_params 文件同步 min 等其余键
    rc2, out2 = _run_cli(_apply_args(env_w, "--benchmark-weights", str(bmat.manifest_path)), capsys)
    assert rc2 == 0, out2
    assert out2["solver_status"] == "signal_unavailable_hold_prev"
    assert out2["skip_reason"] == "signal_unavailable"
    s2 = json.loads((Path(out2["application_dir"]) / "summary.json").read_text(encoding="utf-8"))
    assert s2["signal_diagnostics"]["warmup_status"] != "ready"
    tw2 = pl.read_parquet(Path(out2["application_dir"]) / "target_weights.parquet")
    assert tw2.height > 0 and all(r == "signal_unavailable_hold_prev" for r in tw2["solver_status"].to_list())

    # --require-main-acceptance 且 main_acceptance_passed=False → exit 1 main_acceptance_not_met
    rc3, out3 = _run_cli(_apply_args(env, "--require-main-acceptance"), capsys)
    assert rc3 == 1 and out3["error_kind"] == "main_acceptance_not_met", out3



def test_signal_missing_cash_default_and_model_or_sha_mismatch_never_write_targets(tmp_path: Path, capsys) -> None:
    env = _build_env(tmp_path)
    before = set((env["store_root"] / "applications").glob("*")) if (env["store_root"] / "applications").exists() else set()

    # 1) --risk-model 与已物化 X_style 版本不一致 → risk_model_mismatch exit 1（不换模型、不产 target_weights）
    rc1, out1 = _run_cli(_apply_args(env, "--risk-model", "cne5_incompatible_v99", "--benchmark-weights", str(env["benchmark_manifest_path"])), capsys)
    assert rc1 == 1 and out1["error_kind"] == "risk_model_mismatch", out1

    # 2) 篡改 style_snapshot_ref.sha256 → snapshot_integrity_mismatch exit 1（绝不降级跳过）
    fman_bad = json.loads(json.dumps(env["factor_manifest"]))
    ref_bad = dict(fman_bad["style_snapshot_ref"])
    ref_bad["sha256"] = "sha256:" + "1" * 64
    fman_bad["style_snapshot_ref"] = ref_bad
    contracts.refresh_hashes(fman_bad)
    p_bad = tmp_path / "fman_bad_xs_sha.json"
    p_bad.write_text(json.dumps(fman_bad), encoding="utf-8")
    rc2, out2 = _run_cli([
        "apply", "--mode", "signal", "--store-dir", str(env["store_root"]),
        "--input-snapshot", str(env["input_snapshot"]), "--factor-snapshot", str(env["factor_snapshot"]),
        "--factor-set-manifest", str(p_bad), "--benchmark-weights", str(env["benchmark_manifest_path"]),
    ], capsys)
    assert rc2 == 1 and out2["error_kind"] == "snapshot_integrity_mismatch", out2

    after = set((env["store_root"] / "applications").glob("*")) if (env["store_root"] / "applications").exists() else set()
    assert after == before and not any(d.is_dir() and (d / "target_weights.parquet").exists() for d in after)

    # 3) 无 --portfolio-state 时默认全现金种子（initial_cash_portfolio_assumed=true 且 w_prev_drift 全 0）
    rc3, out3 = _run_cli(_apply_args(env, "--benchmark-weights", str(env["benchmark_manifest_path"])), capsys)
    assert rc3 == 0, out3
    assert out3["initial_cash_portfolio_assumed"] is True
    s3 = json.loads((Path(out3["application_dir"]) / "summary.json").read_text(encoding="utf-8"))
    assert s3["initial_cash_portfolio_assumed"] is True
    tw3 = pl.read_parquet(Path(out3["application_dir"]) / "target_weights.parquet")
    assert max(abs(float(x)) for x in tw3["w_prev_drift"].to_list()) == 0.0
    assert max(abs(a - (b + c)) for a, b, c in zip(tw3["w_target_full"].to_list(), tw3["w_lp_var"].to_list(), tw3["w_fixed"].to_list())) < 1e-12
