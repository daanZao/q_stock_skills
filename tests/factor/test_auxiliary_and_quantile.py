"""T7 (#469) 辅助块（自研 RankIC/自相关/39 行业 IC、preprocess_sensitivity/multiOLS 与 quantile_html 桥）测试。"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from qstock_factor.constants import INDUSTRY_39
from qstock_factor.errors import FactorCliError
from qstock_factor.research.ap_quantile import (
    run_ap_quantile_html_bridge,
    run_multiols_bridge,
)
from qstock_factor.research.auxiliary import (
    DISABLED_PREPROCESS_METHODS,
    MAD_DISCLOSURE,
    PREPROCESS_WHITELIST,
    apply_multiols_left_join,
    build_preprocess_sensitivity_block,
    clean_cs_values,
    industry_ic_table_39,
    rank_autocorr_daily,
    self_rank_ic_daily,
    self_rank_ic_summary,
)


def test_self_rank_ic_ties_min_cross_section_and_summary():
    raw = np.array([
        [1.0, 1.0, 2.0, 4.0],
        [1.0, 2.0, 3.0, 4.0],
        [4.0, 3.0, 2.0, 1.0],
    ])
    ret = np.array([
        [10.0, 20.0, 30.0, 40.0],
        [1.0, 2.0, 3.0, 4.0],
        [1.0, 2.0, 3.0, 4.0],
    ])
    u = np.ones_like(raw, dtype=bool)
    s_min4 = self_rank_ic_daily(raw, ret, u, min_cross_section_n=4)
    # day 0 ties x=[1,1,2,4] -> avg ranks [1.5,1.5,3,4]; y ranks [1,2,3,4]; hand Spearman:
    rx = np.array([1.5, 1.5, 3.0, 4.0])
    ry = np.array([1.0, 2.0, 3.0, 4.0])
    expected0 = float(np.corrcoef(rx, ry)[0, 1])
    assert s_min4[0] == pytest.approx(expected0, abs=1e-12)
    assert s_min4[1] == pytest.approx(1.0, abs=1e-12)
    assert s_min4[2] == pytest.approx(-1.0, abs=1e-12)
    s_min5 = self_rank_ic_daily(raw, ret, u, min_cross_section_n=5)
    assert np.all(np.isnan(s_min5))

    s = self_rank_ic_summary([0.2, 0.1, -0.1, 0.3])
    for k in ("rank_ic_mean", "rank_ic_std", "rank_ic_tstat", "rank_ic_win_rate", "rank_icir_unannualized", "rank_icir_ann"):
        assert k in s
    assert s["rank_ic_mean"] == pytest.approx(0.125)
    assert s["rank_ic_win_rate"] == pytest.approx(0.75)
    assert s["rank_icir_ann"] == pytest.approx(s["rank_icir_unannualized"] * math.sqrt(252.0), rel=1e-9)


def test_rank_autocorr_lag1_lag2_and_39_industry_table():
    t, n = 6, 300
    rng = np.random.default_rng(7)
    raw = rng.normal(size=(t, n))
    u = np.ones((t, n), dtype=bool)
    ac1 = rank_autocorr_daily(raw, u, lag_bars=1, min_cross_section_n=250)
    assert ac1["lag_bars"] == 1
    assert ac1["values"][0] is None
    assert len(ac1["values"]) == t
    # 完全重复列 lag=1 自相关必须为 1
    raw2 = np.tile(raw[0], (t, 1))
    ac_perfect = rank_autocorr_daily(raw2, u, lag_bars=2, min_cross_section_n=250)
    assert ac_perfect["values"][0] is None and ac_perfect["values"][1] is None
    assert ac_perfect["values"][2] == pytest.approx(1.0, abs=1e-12)

    # 行业矩阵：行业 0 有 20 只、行业 1 只有 5 只（<10 不计 t_obs）
    Z = np.zeros((t, n, 39))
    Z[:, :20, 0] = 1.0
    Z[:, 20:25, 1] = 1.0
    for j in range(2, 39):
        Z[:, 25 + (j - 2), j] = 1.0
    R = np.tile(np.arange(n, dtype=float), (t, 1))
    rows = industry_ic_table_39(raw, R, Z, INDUSTRY_39, u, min_group_n=10)
    assert len(rows) == 39
    assert [r["industry_code"] for r in rows] == list(INDUSTRY_39)
    assert rows[0]["t_obs"] == t
    assert rows[1]["t_obs"] == 0
    assert rows[1]["industry_rank_ic_mean"] is None
    assert rows[0]["mean_stock_share"] == pytest.approx(20.0 / n)
    assert sum(r["mean_stock_share"] for r in rows) <= 1.0 + 1e-12


def test_preprocess_whitelist_mad_iqr_rank_and_multiols_skip():
    assert PREPROCESS_WHITELIST == ("mean_std", "iqr", "mad", "zscore", "robust_zscore", "rank")
    x = np.array([0.0, 1.0, 2.0, 3.0, 4.0, 100.0, np.nan, np.inf])
    mad_out = clean_cs_values(x, "mad")
    # median([0,1,2,3,4,100]) = 2.5, raw MAD = median([2.5,1.5,0.5,0.5,1.5,97.5]) = 1.5 -> bounds [-2, 7]
    assert mad_out[5] == pytest.approx(7.0)
    assert np.isnan(mad_out[6]) and np.isnan(mad_out[7])
    assert "1.4826" in MAD_DISCLOSURE and "未乘" in MAD_DISCLOSURE

    z_rz = clean_cs_values(x, "robust_zscore")
    assert z_rz[5] == pytest.approx((100.0 - 2.5) / (1.5 * 1.4826))

    rk = clean_cs_values(np.array([10.0, 10.0, 30.0]), "rank")
    assert rk.tolist() == pytest.approx([0.5, 0.5, 1.0])

    iqr_out = clean_cs_values(np.array([0.0, 1.0, 2.0, 3.0, 100.0]), "iqr")
    assert np.isfinite(iqr_out[:4]).all() and iqr_out[4] < 100.0

    with pytest.raises(ValueError):
        clean_cs_values(x, "lasso")
    assert isinstance(DISABLED_PREPROCESS_METHODS, list) and len(DISABLED_PREPROCESS_METHODS) >= 10

    t, n = 4, 300
    rng = np.random.default_rng(11)
    raw = rng.normal(size=(t, n))
    ret = rng.normal(size=(t, n))
    u = np.ones((t, n), dtype=bool)
    block = build_preprocess_sensitivity_block(
        raw_factor_by_day=[raw[i] for i in range(t)],
        returns_by_day=[ret[i] for i in range(t)],
        universe_mask_by_day=[u[i] for i in range(t)],
        min_cross_section_n=250,
        x_style_available=False,
    )
    assert block["auxiliary"] is True
    assert "mean_std" in block["variants"] and len(block["variants"]) == 6
    assert block["multiOLS"] is None
    assert block["skipped_reason"] == "x_style_not_materialized"
    assert "mad" in block["formula_notes"]


def test_apply_multiols_left_join_preserves_row_order_and_factor():
    dates = [datetime(2021, 1, 1)] * 4
    orig = pl.DataFrame({
        "_row_id": [0, 1, 2, 3],
        "trade_date": dates,
        "stock_code": ["sh.600000", "sh.600001", "sh.600002", "sh.600003"],
        "factor": [1.0, 2.0, 3.0, 4.0],
    })
    # multiOLS 结果顺序打乱且丢掉 _row_id=1
    res = pl.DataFrame({"_row_id": [3, 2, 0], "factor_neut_in": [0.4, 0.2, 0.0]}).rename({"factor_neut_in": "factor_neut"})
    out = apply_multiols_left_join(orig, res, expected_rows=4)
    assert out["_row_id"].to_list() == [0, 1, 2, 3]
    assert out["factor"].to_list() == [1.0, 2.0, 3.0, 4.0]
    vals = out["factor_neut"].to_list()
    assert vals[0] == pytest.approx(0.0) and vals[2] == pytest.approx(0.2) and vals[3] == pytest.approx(0.4)
    assert vals[1] is None

    bad = pl.DataFrame({"_row_id": [0, 0], "factor_neut": [0.1, 0.2]})
    with pytest.raises(ValueError):
        apply_multiols_left_join(orig, bad, expected_rows=4)


def _make_panel_df(dates_list: list, codes: list[str], rng: np.random.Generator) -> pl.DataFrame:
    rows = []
    for d in dates_list:
        for c in codes:
            rows.append({
                "trade_date": d,
                "stock_code": c,
                "open": 10.0,
                "close": 10.0,
                "factor": float(rng.normal()),
            })
    return pl.DataFrame(rows)


def test_run_multiols_bridge_real_ap_subprocess_or_skip(tmp_path):
    ap_venv = Path.home() / ".venvs/qstock-factor-research"
    if not (ap_venv / "bin/python").is_file():
        pytest.skip("AP venv 未安装")
    base = datetime(2021, 6, 1)
    dates_list = [base + timedelta(days=i) for i in range(4)]
    codes = [f"sh.6{i:05d}" for i in range(300)]
    rng = np.random.default_rng(5)
    df = _make_panel_df(dates_list, codes, rng)
    df = df.with_columns([
        pl.int_range(0, pl.len()).alias("_row_id"),
        pl.col("stock_code").str.slice(3).cast(pl.Int64).alias("style_Size"),
    ]).with_columns([
        (pl.col("factor") * 1.0 + pl.col("style_Size") * 0.05).alias("factor_neut_in")
    ])
    out_df, info = run_multiols_bridge(
        df,
        neutralizer_cols=["style_Size"],
        dummy_cols=[],
        scale_X=False,
        min_obs_per_date=250,
        work_dir=tmp_path / "mols_work",
        ap_venv=ap_venv,
        timeout_s=120.0,
    )
    assert out_df.height == df.height
    assert out_df["_row_id"].to_list() == df["_row_id"].to_list()
    assert out_df["factor_neut"].null_count() == 0
    assert info["scale_X"] is False
    assert info["min_obs_per_date"] == 250
    # 残差与连续风格列近似正交（日截面内 corr ≈ 0）
    joined = out_df.join(df.select("_row_id", "style_Size"), on="_row_id")
    for d in dates_list:
        sub = joined.filter(pl.col("trade_date") == d)
        corr = np.corrcoef(sub["factor_neut"].to_numpy(), sub["style_Size"].to_numpy())[0, 1]
        assert abs(corr) < 1e-8


def test_quantile_enablement_rules(tmp_path):
    ids191 = [f"Alpha{i}" for i in range(1, 192)]
    res_default = run_ap_quantile_html_bridge(
        pl.DataFrame(),
        factor_ids=ids191,
        selection_source="report191",
        enabled=False,
        out_dir=tmp_path / "q0",
        work_dir=tmp_path / "w0",
    )
    assert res_default["skipped_reason"] == "quantile_html_not_enabled"
    assert res_default["value"] is None

    ids20 = [f"Alpha{i}" for i in range(1, 21)]
    # enabled=True 但 venv 不存在 → 只降级不抛错（exit 0 语义）
    res_unavail = run_ap_quantile_html_bridge(
        pl.DataFrame({
            "trade_date": [datetime(2021, 1, 1)] * 2,
            "stock_code": ["sh.600000", "sh.600001"],
            "open": [1.0, 2.0],
            "factor": [0.1, 0.2],
        }),
        factor_ids=ids20,
        selection_source="local_screened",
        enabled=True,
        out_dir=tmp_path / "q_unavail",
        work_dir=tmp_path / "w_unavail",
        ap_venv=tmp_path / "nonexistent_venv",
    )
    assert res_unavail["degradation_kind"] == "ap_quantile_html_partial_timeout"
    assert res_unavail["diagnostic_scope"] == "research_diagnostic_only_not_lp_nav"
    assert res_unavail["execution_lag_open_bars"] == 1


def test_quantile_batches_resume_and_timeout_degrade(tmp_path, monkeypatch):
    from qstock_factor.research import ap_quantile as aq

    dates_list = [datetime(2021, 1, 4) + timedelta(days=i) for i in range(6)]
    codes = [f"sh.6{i:05d}" for i in range(30)]
    np.random.default_rng(3)
    rows = []
    for d in dates_list:
        for c in codes:
            rows.append({"trade_date": d, "stock_code": c, "open": 10.0, "close": 10.1, "Alpha1": 1.0, "Alpha2": 2.0, "Alpha3": 3.0})
    panel = pl.DataFrame(rows)

    fake_pf = type("PF", (), {"python": "/fake/python", "env": {}, "ap_source_override": None})()
    monkeypatch.setattr(aq, "preflight_ap_environment", lambda *a, **k: fake_pf)

    calls: list[list[str]] = []
    timeouts_to_inject: set[int] = set()

    def fake_batch_runner(*, work_dir, worker_task, python_executable, env, timeout_s):
        fids = list(worker_task["factor_ids"])
        calls.append(fids)
        out_dir = Path(worker_task["out_dir"])
        if len(calls) in timeouts_to_inject:
            return {"timed_out": True, "returncode": None, "worker_result": {}}
        f_recs = []
        for fid in fids:
            fdir = out_dir / fid
            fdir.mkdir(parents=True, exist_ok=True)
            files = {}
            for name in ("long_return.html", "long_short_return.html", "single_fac_ic.html", "short_return.html"):
                p = fdir / name
                p.write_text(f"<html>{fid} {name}</html>", encoding="utf-8")
                files[name] = "sha256:" + "0" * 64
            for name in ("returns_dict.parquet", "agg_dfs_dict.parquet"):
                p = fdir / name
                pl.DataFrame({"x": [1.0]}).write_parquet(p)
                files[name] = "sha256:" + "1" * 64
            f_recs.append({"factor_id": fid, "status": "ok", "files": files, "summary": {"top_long_annual_return": 0.1}})
        return {"timed_out": False, "returncode": 0, "worker_result": {"status": "ok", "factors": f_recs}}

    out_dir = tmp_path / "q_out"
    work_dir = tmp_path / "q_work"

    # 第 1 次：3 个因子 batch_size=1 → 3 批；第 3 批超时
    timeouts_to_inject.add(3)
    r1 = run_ap_quantile_html_bridge(
        panel,
        factor_ids=["Alpha1", "Alpha2", "Alpha3"],
        selection_source="report191",
        enabled=True,
        out_dir=out_dir,
        work_dir=work_dir,
        batch_size=1,
        cost_assumptions={"commission_rate": 0.0003, "slippage_rate": 0.0, "stamp_tax_rate": 0.001},
        _batch_runner=fake_batch_runner,
    )
    assert len(calls) == 3
    assert r1["degradation_kind"] == "ap_quantile_html_partial_timeout"
    assert r1["partial_timeout"] is True
    assert set(r1["factors"].keys()) == {"Alpha1", "Alpha2"}
    assert r1["factors"]["Alpha1"]["summary"]["diagnostic_scope"] == "research_diagnostic_only_not_lp_nav"
    assert r1["factors"]["Alpha1"]["summary"]["cost_assumptions"]["commission_rate"] == 0.0003

    # 第 2 次：无超时注入 → Alpha1/Alpha2 命中断点续跑不重跑，只重跑失败的 Alpha3
    calls.clear()
    timeouts_to_inject.clear()
    # sha256 校验需真实匹配：先让桥按文件真实哈希核对
    r2 = run_ap_quantile_html_bridge(
        panel,
        factor_ids=["Alpha1", "Alpha2", "Alpha3"],
        selection_source="report191",
        enabled=True,
        out_dir=out_dir,
        work_dir=work_dir,
        batch_size=1,
        _batch_runner=fake_batch_runner,
    )
    assert calls == [["Alpha3"]]
    assert set(r2["factors"].keys()) == {"Alpha1", "Alpha2", "Alpha3"}
    assert r2["partial_timeout"] is False


def test_quantile_commit_mismatch_never_degrades(tmp_path, monkeypatch):
    from qstock_factor.research import ap_quantile as aq

    def fake_pf(*a, **k):
        raise FactorCliError("ap_commit_mismatch", "pin commit 不匹配")

    monkeypatch.setattr(aq, "preflight_ap_environment", fake_pf)
    with pytest.raises(FactorCliError) as ei:
        run_ap_quantile_html_bridge(
            pl.DataFrame(),
            factor_ids=["Alpha1"],
            selection_source="report191",
            enabled=True,
            out_dir=tmp_path / "o",
            work_dir=tmp_path / "w",
        )
    assert ei.value.error_kind == "ap_commit_mismatch"
    assert ei.value.exit_code == 1
