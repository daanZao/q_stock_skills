"""T7 (#469) report.md / metrics.json / series Parquet / recompute_check 与原子发布测试。"""

from __future__ import annotations

import json
import math
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from qstock_factor import constants
from qstock_factor.domain import contracts
from qstock_factor.errors import FactorCliError
from qstock_factor.research.report import (
    LAYER_TABLE_TITLE,
    SURVIVOR_TEXT_WITHOUT_DELISTED,
    render_report_markdown,
    run_recompute_check,
    write_research_report,
)


def _biz_dates_in(start_s: str, count: int) -> list[date]:
    d = date.fromisoformat(start_s)
    out: list[date] = []
    while len(out) < count:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _sample_split_block() -> dict:
    return {
        "single_factor": [],
        "alpha_model": {"horizons": []},
        "report_literal_comparison": {"horizon_d": 2, "factor_ir_report": 0.7},
        "inference_robust": {"horizon_d": 2, "entries": []},
        "topn": [],
        "corr_distribution": {
            "pairwise_pairs_total": 1,
            "pairwise_pairs_valid": 1,
            "mean_pairwise_corr": 0.1,
            "bin_count": 40,
            "counts": [0] * 20 + [1] + [0] * 19,
        },
        "auxiliary": {
            "auxiliary": True,
            "ap_ic_only": {"skipped_reason": "disabled_in_unit_test"},
            "preprocess_sensitivity": {"auxiliary": True},
            "quantile_html": {"auxiliary": True, "value": None, "skipped_reason": "quantile_html_not_enabled"},
        },
    }


def _bundle(universe_includes_delisted: bool = False, with_ap_ic: bool = False):
    rng = np.random.default_rng(123)
    dev_dates = _biz_dates_in("2017-03-01", 30)
    sel_dates = _biz_dates_in("2018-03-01", 30)
    w_dates = {"dev_repro": dev_dates, "selection": sel_dates}

    fr_rows: list[dict] = []
    ic_rows: list[dict] = []
    tn_rows: list[dict] = []
    ac_rows: list[dict] = []
    cm_rows: list[dict] = []
    m_hash = "sha256:" + "a" * 64

    for dts in w_dates.values():
        for d in (1, 2):
            for fnum in (1, 5):
                for i, dt in enumerate(dts):
                    fr_rows.append({
                        "trade_date": dt,
                        "factor_id": f"Alpha{fnum}",
                        "horizon_d": d,
                        "return_price_basis": "next_open_to_next_open",
                        "residual_scale_mode": "spec_recommended_zresid",
                        "winsorize_mean_3sd": True,
                        "f_k": float(rng.normal(0.001, 0.01)),
                        "realized_end_trade_date": dts[min(i + 2, len(dts) - 1)],
                        "n_cross_section": 30,
                        "skip_reason": None,
                        "factor_set_manifest_hash": m_hash,
                    })
            for ii, dt in enumerate(dts[:15]):
                ic_rows.append({
                    "trade_date": dt,
                    "model_kind": "full_set_joint",
                    "factor_set_manifest_hash": m_hash,
                    "horizon_d": d,
                    "return_price_basis": "next_open_to_next_open",
                    "residual_scale_mode": "spec_recommended_zresid",
                    "ic_pearson": 0.02 + 0.001 * (ii % 5) - 0.002 * (ii % 3),
                    "ic_spearman_aux": 0.018,
                    "n_ic_cross_section": 30,
                    "realized_end_trade_date": dt + timedelta(days=4),
                    "window_earliest_exposure_date": dts[0],
                    "valid_factor_return_days": 250,
                    "window_calendar_span": 250,
                    "warmup_status": "ready",
                })
            for n_sel in (1, 2):
                for curve_kind in ("report_insample_topn", "rolling_topn"):
                    for sk in ("factor_ir_report", "abs_factor_ir_report"):
                        for jj, dt in enumerate(dts[:12]):
                            tn_rows.append({
                                "trade_date": dt,
                                "curve_kind": curve_kind,
                                "sort_key": sk,
                                "horizon_d": d,
                                "factor_count": n_sel,
                                "factor_set_manifest_hash": m_hash,
                                "return_price_basis": "next_open_to_next_open",
                                "residual_scale_mode": "spec_recommended_zresid",
                                "ic_pearson": (0.03 if n_sel == 1 else 0.025) + 0.0007 * (jj % 4) - 0.0004 * (jj % 3),
                                "n_ic_cross_section": 30,
                                "selected_factor_ids_json": "[\"Alpha1\"]",
                            })

    for i, dt in enumerate(dev_dates[:10]):
        for fid in ("Alpha1", "Alpha5"):
            ac_rows.append({
                "trade_date": dt, "factor_id": fid, "lag_bars": 1,
                "source": "self_research_average_rank", "rank_autocorr": 0.4 + 0.01 * i, "n_common_stocks": 30,
            })
    for d in (1, 2):
        for f1 in ("Alpha1", "Alpha5"):
            for f2 in ("Alpha1", "Alpha5"):
                cm_rows.append({
                    "factor_id": f1, "peer_factor_id": f2, "horizon_d": d,
                    "residual_scale_mode": "spec_recommended_zresid",
                    "corr": 1.0 if f1 == f2 else 0.12, "n_overlap": 25, "valid": True,
                })

    fr_df = pl.DataFrame(fr_rows)
    ic_df = pl.DataFrame(ic_rows)
    tn_df = pl.DataFrame(tn_rows)

    def block_for(w: str) -> dict:
        b = _sample_split_block()
        wr = w_dates[w]
        sf = []
        for d in (1, 2):
            for fnum in (1, 5):
                fid = f"Alpha{fnum}"
                arr = fr_df.filter(
                    (pl.col("horizon_d") == d) & (pl.col("factor_id") == fid)
                    & (pl.col("trade_date").is_in(wr))
                )["f_k"].to_numpy() / float(d)
                mu = float(np.mean(arr))
                sd = float(np.std(arr, ddof=1))
                sf.append({
                    "factor_id": fid, "horizon_d": d,
                    "factor_return_mean_daily": mu,
                    "factor_ir_report": math.sqrt(252.0) * mu / sd,
                    "factor_ir_std_scale": math.sqrt(252.0 / d) * mu / (float(np.std(arr * d, ddof=1)) if sd else 1.0),
                    "factor_return_ann_report": 252.0 * mu,
                    "n_eff": int(arr.size), "n_skipped": 0,
                })
        hz = []
        for d in (1, 2):
            vals = ic_df.filter((pl.col("horizon_d") == d) & (pl.col("trade_date").is_in(wr)))["ic_pearson"].to_numpy()
            mu = float(np.mean(vals))
            sd = float(np.std(vals, ddof=1))
            hz.append({
                "horizon_d": d, "window": w,
                "model_ic_mean": mu, "model_ic_std": sd,
                "model_ic_tstat_report": mu / (sd / math.sqrt(vals.size)) if sd > 1e-15 else None,
                "model_ic_win_rate": float(np.sum(vals > 0.0)) / vals.size,
                "t_obs": int(vals.size),
            })
        tps = []
        for d_h in (1, 2):
          for n_sel in (1, 2):
            for curve_kind in ("report_insample_topn", "rolling_topn"):
                for sk in ("factor_ir_report", "abs_factor_ir_report"):
                    vals = tn_df.filter(
                        (pl.col("curve_kind") == curve_kind) & (pl.col("sort_key") == sk)
                        & (pl.col("horizon_d") == d_h) & (pl.col("factor_count") == n_sel)
                        & (pl.col("trade_date").is_in(wr))
                    )["ic_pearson"].to_numpy()
                    mu = float(np.mean(vals))
                    sd = float(np.std(vals, ddof=1))
                    tps.append({
                        "window": w, "curve_kind": curve_kind, "sort_key": sk, "horizon_d": d_h,
                        "factor_count": n_sel, "in_sample_selection": curve_kind == "report_insample_topn",
                        "model_ic_mean": mu, "ic_tstat": mu / (sd / math.sqrt(vals.size)) if sd > 1e-15 else None,
                        "ic_win_rate": float(np.sum(vals > 0.0)) / vals.size, "t_obs": int(vals.size),
                    })
        b["single_factor"] = sf
        b["alpha_model"] = {"horizons": hz}
        b["topn"] = tps
        return b

    metrics = {
        "schema_version": "factor_research_report/v2",
        "report_id": "rep_test_1",
        "created_at": "2026-12-29T00:00:00Z",
        "report_kind": "factor_set_research",
        "identity": {
            "factor_set_id": "demo_set",
            "factor_set_version": "1.0.0",
            "factor_set_manifest_hash": m_hash,
            "approval_status_snapshot": "candidate",
            "formula_version": constants.FORMULA_VERSION,
            "formula_set_hash": constants.GTJA191_FORMULA_SET_HASH,
            "op_semantics_version": constants.OP_SEMANTICS_VERSION,
            "risk_model_version": constants.RISK_MODEL_AVAIL,
            "universe_rule_version": constants.UNIVERSE_RULE_VERSION,
            "input_data_version": "sha256:" + "b" * 64,
            "research_config_hash": "sha256:" + "c" * 64,
            "residual_scale_mode": "spec_recommended_zresid",
            "winsorize_mean_3sd": True,
        },
        "time_and_sample_contract": {
            "return_price_basis_primary": "next_open_to_next_open",
            "return_price_basis_secondary": "close_to_close",
            "execution_lag_open_bars": 1,
            "holding_bars_primary": 2,
            "d_main": 2,
            "single_factor_horizons": [1, 2, 3, 4, 5],
            "min_cross_section_n": 30,
            "min_joint_residual_df": 10,
            "factor_return_lookback_T": 250,
            "warmup_max_missing_slots": 20,
            "step1_neutralization_matrix": "X_industry_39",
            "rebalance_phase_anchor_date": "2012-01-04",
            "factor_ids_evaluated": ["Alpha1", "Alpha5"],
            "n_factors_evaluated": 2,
            "sample_windows": {
                "dev_repro": dict(constants.DEV_REPRO_WINDOW),
                "selection": dict(constants.SELECTION_WINDOW),
                "holdout": {"start": "2022-01-04", "end": constants.HOLDOUT_END},
            },
            "as_of_trade_date": "2021-12-31",
            "full_joint_factor_return_start": "2012-03-01",
            "first_predictable_trade_date": "2013-03-01",
            "window_calendar_span": 270,
            "valid_factor_return_days": 250,
        },
        "holdout": {
            "holdout_state": "sealed",
            "window_start": "2022-01-04",
            "window_end": constants.HOLDOUT_END,
            "holdout_access_mode": "sealed_blocked",
            "unseal_id": None,
            "unseal_run_id": None,
            "unsealed_manifest_hash": None,
            "unsealed_research_config_hash": None,
            "holdout_ledger_sha256": "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            "holdout_metrics_included": False,
            "holdout_sealed_notice": "Holdout 自 2022-01-04 起封存，本报告不含任何 Holdout 指标。",
            "global_holdout_state_note": None,
        },
        "universe_disclosure": {
            "universe_rule_version": constants.UNIVERSE_RULE_VERSION,
            "universe_includes_delisted": universe_includes_delisted,
            "delisted_staging_ref": (
                {"uri": "delisted/m.json", "sha256": "sha256:" + "f" * 64, "as_of_date": "2021-12-31"}
                if universe_includes_delisted else None
            ),
            "delisted_missing_ratio_by_year": {"2017": 0.0},
            "missing_stock_days_estimate": 0,
            "missing_stock_days_basis": "exact_daily_listing_compare",
            "n_stocks_by_year": {"2017": 120},
            "bj_excluded_count": 0,
            "suspended_excluded_stock_days": 12,
            "is_st_locf_share": 0.01,
            "input_snapshot_as_of_date": "2021-12-31",
            "non_pit_disclosure": ["行业分类采用 PIT 生效日映射；未上市/退市区间归属 U_t 掩码"],
        },
        "survivorship_footer_present": True,
        "ap_consistency_status": "not_run",
        "by_sample_split": {
            "dev_repro": block_for("dev_repro"),
            "selection": block_for("selection"),
            "holdout": {
                "window_start": "2022-01-04",
                "window_end": constants.HOLDOUT_END,
                "holdout_state": "sealed",
                "metrics_included": False,
            },
        },
        "by_year": {"2017": {"model_ic_mean_d2": 0.02}},
        "single_factor_table_reference": {
            "report_table7_ann": -0.0107, "report_table8_ir": -1.16,
            "report_table9_ic": 0.057, "report_table9_tstat": 18.23, "report_table9_win_rate": 0.887,
            "table10_ref": {}, "report_fig20_mean_corr": -0.0057, "report_fig20_abs_corr_lt_0_1": 0.94,
        },
        "provenance_and_audit": {
            "input_files": [{"path": "input/manifest.json", "sha256": "sha256:" + "d" * 64, "rows": 100}],
            "run_manifest_ref": None,
            "alphapurify_lock": None,
            "ap_source_override": None,
            "cost_assumptions_ap_quantile": None,
            "series_files": [],
            "recompute_check": {
                "performed": True,
                "method": "independent_disk_parquet_reaggregation_v1",
                "max_abs_diff_factor_ir_report": None,
                "max_abs_diff_model_ic_mean": None,
                "max_abs_diff_model_ic_tstat": None,
                "max_abs_diff_win_rate": None,
                "tolerance": 1e-10,
                "passed": True,
            },
        },
    }
    metrics["by_sample_split"]["dev_repro"]["report_literal_comparison"]["ir_unavailable_demo"] = float("nan")
    series = {
        "series/factor_returns_daily.parquet": fr_df,
        "series/alpha_ic_daily.parquet": ic_df,
        "series/topn_ic_daily.parquet": tn_df,
        "series/factor_autocorr_daily.parquet": pl.DataFrame(ac_rows),
        "series/factor_return_corr_matrix.parquet": pl.DataFrame(cm_rows),
    }
    if with_ap_ic:
        series["series/ap_aux_ic_daily.parquet"] = pl.DataFrame({
            "trade_date": dev_dates[:2], "factor_id": ["Alpha1", "Alpha5"], "horizon_d": [2, 2],
            "metric_kind": ["rank_ic", "rank_ic"], "value": [0.03, 0.01],
            "source": ["self_research", "self_research"],
        })
    return metrics, series


def _table_rows_under(md: str, heading: str) -> list[str]:
    lines = md.splitlines()
    idx = lines.index(heading)
    out = []
    for line in lines[idx + 1 :]:
        if line.startswith("## "):
            break
        if line.startswith("|"):
            if not line.startswith("|---") and not line.startswith("| ---"):
                out.append(line)
        elif out:
            break
    return out


def test_markdown_survivor_texts_and_five_row_layer_table():
    m_false, _ = _bundle(universe_includes_delisted=False)
    md_false = render_report_markdown(m_false)
    for h in ("# 因子研究报告", LAYER_TABLE_TITLE, "## Universe 与幸存者偏差披露", "## 报告对齐主口径", "## 独立稳健推断并列", "## 分年度结果"):
        assert h in md_false, h
    assert SURVIVOR_TEXT_WITHOUT_DELISTED in md_false
    assert "剔除已退市股使纯多头反转类结论偏乐观（2012–2015 截面缺失约 7%–9.2%）" in md_false
    assert "本结果**不得表述为无幸存者偏差的全 A 历史检验**" in md_false
    assert "已并入退市 staging 快照" not in md_false
    assert "行业正交残差未在 Step1 二次风格正交" in md_false
    rows_false = _table_rows_under(md_false, LAYER_TABLE_TITLE)
    assert len(rows_false) == 6  # 表头 1 + 5 行口径（#406 五层）
    assert sum(r.count("① 报告主裁决") for r in rows_false) == 1

    m_true, _ = _bundle(universe_includes_delisted=True)
    md_true = render_report_markdown(m_true)
    assert "本结果已并入退市 staging 快照" in md_true
    assert SURVIVOR_TEXT_WITHOUT_DELISTED not in md_true
    assert "剔除已退市股使纯多头反转类结论偏乐观" not in md_true


def test_write_and_publish_report_passes_schema_receipt_and_index(tmp_path):
    metrics, series = _bundle(universe_includes_delisted=True, with_ap_ic=True)
    store_root = tmp_path / "store"
    res = write_research_report(
        store_root,
        "research_test_pub1",
        metrics=metrics,
        series_frames=series,
        input_files=[{"path": "in/manifest.json", "sha256": "sha256:" + "e" * 64}],
        run_manifest={"run_id": "research_test_pub1", "kind": "research"},
    )
    rdir = Path(res["report_dir"])
    assert rdir.is_dir()
    assert not (store_root / "reports" / ".tmp-research_test_pub1").exists()
    m_text = (rdir / "metrics.json").read_text(encoding="utf-8")
    assert "NaN" not in m_text and "Infinity" not in m_text and "exposure_attribution" not in m_text
    loaded = json.loads(m_text)
    assert contracts.validate_metrics(loaded) == []
    assert loaded["provenance_and_audit"]["recompute_check"]["passed"] is True
    assert loaded["by_sample_split"]["dev_repro"]["report_literal_comparison"]["ir_unavailable_demo"] is None
    assert len(loaded["provenance_and_audit"]["series_files"]) == 6
    assert (rdir / "report.md").read_text(encoding="utf-8").find("工件索引") >= 0

    for name in (
        "series/factor_returns_daily.parquet",
        "series/alpha_ic_daily.parquet",
        "series/topn_ic_daily.parquet",
        "series/factor_autocorr_daily.parquet",
        "series/factor_return_corr_matrix.parquet",
        "series/ap_aux_ic_daily.parquet",
    ):
        assert (rdir / name).is_file(), name
    assert (rdir / "report.md").is_file()
    assert (store_root / "runs" / "research_test_pub1" / "run_manifest.json").is_file()
    assert (store_root / "runs" / "research_test_pub1" / "receipt.json").is_file()
    idx = (store_root / "registry" / "output_index.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert any("research_test_pub1" in line for line in idx)

    metrics2, series2 = _bundle(universe_includes_delisted=False, with_ap_ic=False)
    res2 = write_research_report(
        store_root,
        "research_test_pub2",
        metrics=metrics2,
        series_frames=series2,
        input_files=[],
        run_manifest={"run_id": "research_test_pub2", "kind": "research"},
    )
    series_files = sorted(p.name for p in (Path(res2["report_dir"]) / "series").glob("*.parquet"))
    assert len(series_files) == 5 and "ap_aux_ic_daily.parquet" not in series_files


def test_recompute_check_detects_tampering_and_refuses_rename(tmp_path):
    # 1) 发布后篡改 Parquet → run_recompute_check 独立发现失败（IR 与 Top-N ic_tstat 两个文件）
    for target in ("series/factor_returns_daily.parquet", "series/topn_ic_daily.parquet"):
        metrics, series = _bundle()
        store_root = tmp_path / ("store_a_" + Path(target).stem)
        res = write_research_report(
            store_root, "research_tamper_post", metrics=metrics, series_frames=series,
            input_files=[], run_manifest={"run_id": "research_tamper_post"},
        )
        rdir = Path(res["report_dir"])
        p = rdir / target
        df = pl.read_parquet(p)
        col = "f_k" if "factor_returns" in target else "ic_pearson"
        vals = df[col].to_list()
        vals[-1] = float(vals[-1]) * 1.7 + 0.02
        df.with_columns(pl.Series(col, vals)).write_parquet(p)
        chk = run_recompute_check(rdir)
        assert chk["passed"] is False

    # 2) 写出后落盘前篡改 metrics.json → write_research_report 拒绝 rename
    metrics2, series2 = _bundle()
    store_root2 = tmp_path / "store_b"

    def corrupt_metrics(tmp_dir: Path) -> None:
        mp = tmp_dir / "metrics.json"
        doc = json.loads(mp.read_text(encoding="utf-8"))
        doc["by_sample_split"]["dev_repro"]["single_factor"][0]["factor_ir_report"] += 0.05
        mp.write_text(json.dumps(doc), encoding="utf-8")

    with pytest.raises(FactorCliError) as ei:
        write_research_report(
            store_root2, "research_tamper_pre", metrics=metrics2, series_frames=series2,
            input_files=[], run_manifest={"run_id": "research_tamper_pre"},
            _after_write_hook=corrupt_metrics,
        )
    assert ei.value.error_kind == "recompute_check_failed"
    assert ei.value.exit_code == 1
    assert not (store_root2 / "reports" / "research_tamper_pre").exists()
    assert not (store_root2 / "runs" / "research_tamper_pre").exists()
