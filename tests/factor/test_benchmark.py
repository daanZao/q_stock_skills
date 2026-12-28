"""`benchmark.py`（中证500 `b` L1–L4、月内漂移、跟踪诊断、`UNKNOWN` 规则与不可变快照）测试。"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from qstock_factor import constants as C
from qstock_factor.errors import FactorCliError
from qstock_factor.risk.benchmark import (
    MODE_L1,
    MODE_L2,
    MODE_L3,
    MODE_L4,
    PROXY_WEIGHT_DISCLOSURE,
    compute_b_ind,
    compute_benchmark_weights,
    compute_d_s,
    compute_portfolio_industry_diagnostics,
    load_benchmark_weights,
    lp_industry_band_keys,
    materialize_benchmark_weights,
    resolve_unavailable_benchmark_action,
)
from qstock_factor.risk.data import RiskMarketData
from qstock_factor.risk.financials import FinancialStatementIndex


def _weekdays(start: str, end: str) -> list[str]:
    d0 = dt.date.fromisoformat(start)
    d1 = dt.date.fromisoformat(end)
    out: list[str] = []
    d = d0
    while d <= d1:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


def _fs() -> FinancialStatementIndex:
    return FinancialStatementIndex(pl.DataFrame(), report_type_priority=("1",))


def _mk_data(
    dates: list[str],
    codes: list[str],
    *,
    index_weights: pl.DataFrame | None = None,
    constituents: object = None,
    close: np.ndarray | None = None,
    preclose: np.ndarray | None = None,
    tradestatus: np.ndarray | None = None,
    circ_mv: np.ndarray | None = None,
    total_mv: np.ndarray | None = None,
    m_common: np.ndarray | None = None,
    is_st: np.ndarray | None = None,
    index_ret: dict[str, np.ndarray] | None = None,
    delist: dict[str, str] | None = None,
) -> RiskMarketData:
    T, N = len(dates), len(codes)
    if close is None:
        close = np.full((T, N), 10.0)
    if preclose is None:
        preclose = np.full((T, N), 10.0)
    return RiskMarketData(
        trade_dates=dates,
        stock_codes=codes,
        income=_fs(),
        balancesheet=_fs(),
        cashflow=_fs(),
        close_raw=close,
        preclose_raw=preclose,
        tradestatus=tradestatus if tradestatus is not None else np.ones((T, N)),
        total_mv_wan=total_mv if total_mv is not None else np.full((T, N), 100.0),
        circ_mv_wan=circ_mv,
        m_common=m_common,
        is_st=is_st,
        index_weights=index_weights,
        constituent_snapshots=constituents,
        index_ret=index_ret or {},
        delist_date_by_code=delist or {},
    )


def _iw_rows(date_iso: str, codes: list[str], weights_pct: np.ndarray, idx_code: str = "000905.SH") -> list[dict]:
    return [
        {"index_code": idx_code, "trade_date": date_iso, "stock_code": c, "weight": float(w)}
        for c, w in zip(codes, weights_pct)
    ]


def test_l1_strict_m_lt_t_475_rows_and_month_end_anchor() -> None:
    dates = _weekdays("2020-01-01", "2020-03-10")
    codes = [f"60{i:04d}" for i in range(480)]
    rows: list[dict] = []
    # 1) 非月末异常日期 2020-02-14 权重正常也不得认作锚
    rows += _iw_rows("2020-02-14", codes[:475], np.full(475, 100.0 / 475))
    # 2) 2020-01-31 只有 474 行 < 475 → 不合格
    rows += _iw_rows("2020-01-31", codes[:474], np.full(474, 100.0 / 474))
    # 3) 2020-02-28 有 475 行但权重和 102.0% 超容差 0.5 → 不合格
    rows += _iw_rows("2020-02-28", codes[:475], np.full(475, 102.0 / 475))
    iw = pl.DataFrame(rows)
    data = _mk_data(dates, codes, index_weights=iw)
    res = compute_benchmark_weights(data)

    assert "2020-01-31" not in res.anchor_audit["qualified_anchor_dates"]
    assert "2020-02-14" not in res.anchor_audit["qualified_anchor_dates"]
    assert "2020-02-28" not in res.anchor_audit["qualified_anchor_dates"]
    assert len(res.anchor_audit["non_month_end_audit_warnings"]) == 1
    # 全程无合格锚且无 PIT 成分 → L4（绝不用全 Universe 等权冒充）
    assert all(m == MODE_L4 for m in res.benchmark_weight_mode)
    assert not np.isnan(res.weights).any()
    assert np.all(res.weights == 0.0)

    # 补一个合格月末锚 2020-02-28（正好 475 行，和 100.0%），2020-01-31 仅非月末/474 行仍无锚
    rows2 = (
        _iw_rows("2020-02-14", codes[:475], np.full(475, 100.0 / 475))
        + _iw_rows("2020-01-31", codes[:474], np.full(474, 100.0 / 474))
        + _iw_rows("2020-02-28", codes[5:480], np.full(475, 100.0 / 475))
    )
    data2 = _mk_data(dates, codes, index_weights=pl.DataFrame(rows2))
    res2 = compute_benchmark_weights(data2)
    assert res2.anchor_audit["qualified_anchor_dates"] == ["2020-02-28"]

    # t = 2020-02-28 当日：m < t 严格 → 不能用 2020-02-28 锚，当日仍 L4
    i_feb28 = dates.index("2020-02-28")
    assert res2.benchmark_weight_mode[i_feb28] == MODE_L4
    # t = 2020-03-02（3 月首个交易日）：严格 m < t 可用 2020-02-28，且等于预期上一月末锚 → L1
    i_mar2 = dates.index("2020-03-02")
    assert res2.benchmark_weight_mode[i_mar2] == MODE_L1
    assert res2.audit_rows[i_mar2]["anchor_date"] == "2020-02-28"
    # 2020-02-14 非月末有行但未混入，权重全落在 2020-02-28 的 475 只成分上
    row_mar2 = res2.weights[i_mar2]
    assert row_mar2.sum() == pytest.approx(1.0, rel=1e-14)
    assert np.all(row_mar2[:5] == 0.0)


def test_l2_45_vs_46_natural_days_and_drift_rules_not_shrunk_to_u_t() -> None:
    dates = _weekdays("2020-01-01", "2020-03-31")
    codes = [f"60{i:04d}" for i in range(10)]
    # 1月31日合格锚（min_anchor_rows=3 参数化），2月28日缺失
    iw = pl.DataFrame(_iw_rows("2020-01-31", codes[:3], np.array([50.0, 30.0, 20.0])))
    close = np.full((len(dates), len(codes)), 10.0)
    preclose = np.full((len(dates), len(codes)), 10.0)
    tradestatus = np.ones((len(dates), len(codes)))
    i_feb3 = dates.index("2020-02-03")
    # 2020-02-03：股0 r=+0.10，股1 停牌 r=0（close 也 NaN），股2 r=-0.20
    close[i_feb3, 0] = 11.0
    preclose[i_feb3, 0] = 10.0
    close[i_feb3, 1] = np.nan
    preclose[i_feb3, 1] = np.nan
    tradestatus[i_feb3, 1] = 0.0
    close[i_feb3, 2] = 8.0
    preclose[i_feb3, 2] = 10.0

    m_common = np.ones((len(dates), len(codes)), dtype=bool)
    is_st = np.zeros((len(dates), len(codes)))
    m_common[i_feb3, :3] = False  # 成分股当日都不在 U_t！
    is_st[i_feb3, 0] = 1.0

    data = _mk_data(
        dates, codes, index_weights=iw, close=close, preclose=preclose,
        tradestatus=tradestatus, m_common=m_common, is_st=is_st,
        delist={"600002": "2020-02-05"},
    )
    res = compute_benchmark_weights(data, min_anchor_rows=3, expected_constituents=10)

    # 2020-02-03：b_tilde = [0.5*1.1, 0.3, 0.2*0.8] = [0.55, 0.30, 0.16]，和 = 1.01
    w_feb3 = res.weights[i_feb3]
    assert res.benchmark_weight_mode[i_feb3] == MODE_L1
    assert w_feb3[0] == pytest.approx(0.55 / 1.01, rel=1e-14)
    assert w_feb3[1] == pytest.approx(0.30 / 1.01, rel=1e-14)
    assert w_feb3[2] == pytest.approx(0.16 / 1.01, rel=1e-14)
    # 绝不缩到非 ST U_t（前三只当日均不在 U_t 仍有全额权重）
    assert w_feb3[3:].sum() == 0.0

    # 2020-02-05：股2 delist_date <= t → 权重清 0 并从分母移除，其余归一 Σb=1
    i_feb5 = dates.index("2020-02-05")
    w_feb5 = res.weights[i_feb5]
    assert w_feb5[2] == 0.0
    assert w_feb5.sum() == pytest.approx(1.0, rel=1e-14)
    assert w_feb5[0] > 0.0 and w_feb5[1] > 0.0

    # L2 45 vs 46 自然日（锚 2020-01-31）：2020-03-16 差 45 天 → L2；2020-03-17 差 46 天 → L3（有 PIT）或 L4（无 PIT）
    i_45 = dates.index("2020-03-16")
    i_46 = dates.index("2020-03-17")
    assert (dt.date(2020, 3, 16) - dt.date(2020, 1, 31)).days == 45
    assert (dt.date(2020, 3, 17) - dt.date(2020, 1, 31)).days == 46
    assert res.benchmark_weight_mode[i_45] == MODE_L2
    assert res.audit_rows[i_45]["stale_anchor_days"] == 45
    assert res.audit_rows[i_45]["anchor_date"] == "2020-01-31"
    # 无 PIT 成分时 46 天直接 L4
    assert res.benchmark_weight_mode[i_46] == MODE_L4

    pit = [("2020-03-15", codes[:4], "baostock_weekly_query_zz500_stocks")]
    data_pit = _mk_data(dates, codes, index_weights=iw, constituents=pit)
    res_pit = compute_benchmark_weights(
        data_pit, min_anchor_rows=3, expected_constituents=4
    )
    assert res_pit.benchmark_weight_mode[i_45] == MODE_L2
    assert res_pit.benchmark_weight_mode[i_46] == MODE_L3
    assert "周度快照粒度误差" in str(res_pit.audit_rows[i_46]["constituent_snapshot_granularity_note"])


def test_l3_circ_mv_5pct_vs_5_1pct_total_mv_equal_weight_and_l4() -> None:
    dates = _weekdays("2020-01-06", "2020-01-20")
    codes = [f"60{i:04d}" for i in range(1000)]
    t = "2020-01-15"
    pit_future = [("2020-02-01", codes[:800])]  # 未来快照绝不许回填历史
    data0 = _mk_data(dates, codes, constituents=pit_future)
    res0 = compute_benchmark_weights(data0)
    i_t = dates.index(t)
    assert res0.benchmark_weight_mode[i_t] == MODE_L4

    # 最近 <=t 快照优先级与来源披露
    pit = [
        ("2020-01-06", codes[:200], "csi_official_reconstructed"),
        ("2020-01-13", codes, "csi_official_reconstructed"),  # 2020-01-13 <= 2020-01-15，用这份 1000 只的
    ]
    circ = np.tile(np.arange(1, 1001, dtype=np.float64) * 10.0, (len(dates), 1))
    tmv = np.tile(np.arange(1, 1001, dtype=np.float64) * 100.0, (len(dates), 1))

    # 1) circ_mv 缺失恰 50/1000 = 5% → 用 circ_mv，剔缺失归一
    c5 = circ.copy()
    c5[:, :50] = np.nan
    d5 = _mk_data(dates, codes, constituents=pit, circ_mv=c5, total_mv=tmv)
    r5 = compute_benchmark_weights(d5)
    a5 = r5.audit_rows[i_t]
    assert a5["benchmark_weight_mode"] == MODE_L3
    assert a5["proxy_weight_field"] == "circ_mv"
    assert a5["benchmark_weight_coverage"] == pytest.approx(0.95)
    assert a5["constituent_snapshot_date"] == "2020-01-13"
    w5 = r5.weights[i_t]
    assert w5.sum() == pytest.approx(1.0, rel=1e-14)
    assert np.all(w5[:50] == 0.0)
    exp_w50 = (51 * 10.0) / float(circ[0, 50:].sum())
    assert w5[50] == pytest.approx(exp_w50, rel=1e-14)
    assert PROXY_WEIGHT_DISCLOSURE in r5.disclosures["l3_proxy_weight_disclosure"]

    # 2) circ_mv 缺失 51/1000 = 5.1% > 5% → 切 total_mv
    c51 = circ.copy()
    c51[:, :51] = np.nan
    d51 = _mk_data(dates, codes, constituents=pit, circ_mv=c51, total_mv=tmv)
    r51 = compute_benchmark_weights(d51)
    a51 = r51.audit_rows[i_t]
    assert a51["proxy_weight_field"] == "total_mv"
    assert a51["benchmark_weight_mode"] == MODE_L3
    w51 = r51.weights[i_t]
    # c51 仅设 circ_mv 为 NaN，total_mv 对 0..50 仍有效 → 切到 total_mv 后它们重新有权重！
    assert w51[0] > 0.0
    exp_w0 = tmv[0, 0] / tmv[0].sum()
    assert w51[0] == pytest.approx(exp_w0, rel=1e-14)

    # 3) total_mv 缺失 >5%（5.1% 或 60%）→ 退 PIT 成分内等权；恰 5% → 仍用 total_mv
    t51b = tmv.copy()
    t51b[:, :51] = np.nan
    a_t51b = compute_benchmark_weights(_mk_data(dates, codes, constituents=pit, circ_mv=c51, total_mv=t51b)).audit_rows[i_t]
    assert a_t51b["proxy_weight_field"] == "equal_weight_within_pit_constituents"
    t50 = tmv.copy()
    t50[:, :50] = np.nan
    a_t50 = compute_benchmark_weights(_mk_data(dates, codes, constituents=pit, circ_mv=c51, total_mv=t50)).audit_rows[i_t]
    assert a_t50["proxy_weight_field"] == "total_mv"

    t40 = tmv.copy()
    t40[:, :600] = np.nan
    d_eq = _mk_data(dates, codes, constituents=pit, circ_mv=c51, total_mv=t40)
    r_eq = compute_benchmark_weights(d_eq)
    a_eq = r_eq.audit_rows[i_t]
    assert a_eq["proxy_weight_field"] == "equal_weight_within_pit_constituents"
    assert np.allclose(r_eq.weights[i_t], 0.001, atol=1e-15)
    assert a_eq["benchmark_weight_coverage"] == pytest.approx(1.0)
    assert a_eq["benchmark_weight_mode"] == MODE_L3

    # 4) 仅当 PIT 成分列表覆盖失真（<0.5，如 100/1000 只）→ L4 fail closed，绝不产 NaN
    pit_low = [("2020-01-13", codes[:100], "csi_official_reconstructed")]
    r_l4 = compute_benchmark_weights(_mk_data(dates, codes, constituents=pit_low, circ_mv=c51, total_mv=tmv))
    assert r_l4.benchmark_weight_mode[i_t] == MODE_L4
    assert r_l4.available[i_t] is np.False_
    assert np.all(r_l4.weights[i_t] == 0.0)

    act = resolve_unavailable_benchmark_action("backtest", [0.5, 0.5])
    assert act["action"] == "benchmark_unavailable_hold_prev"
    with pytest.raises(FactorCliError) as ei:
        resolve_unavailable_benchmark_action("signal")
    assert ei.value.error_kind == "benchmark_constraints_unavailable"
    assert ei.value.exit_code == 1


def test_benchmark_reuse_verifies_daily_mode_parquet_sha256(tmp_path: Path) -> None:
    dates = _weekdays("2019-11-25", "2020-01-20")
    codes = [f"600{i:03d}" for i in range(600)]
    iw = pl.DataFrame(
        [
            {"index_code": "000905", "stock_code": c, "trade_date": "2019-11-29", "weight": 100.0 / 600.0}
            for c in codes
        ]
    )
    data = _mk_data(dates, codes, index_weights=iw)
    m1 = materialize_benchmark_weights(data, store_dir=tmp_path / "fs")
    assert m1.reused is False
    m2 = materialize_benchmark_weights(data, store_dir=tmp_path / "fs")
    assert m2.reused is True
    daily_p = m1.directory / m1.manifest["daily_mode_path"]
    with daily_p.open("ab") as fh:
        fh.write(b"\x00")
    with pytest.raises(FactorCliError) as exc:
        materialize_benchmark_weights(data, store_dir=tmp_path / "fs")
    assert exc.value.error_kind == "snapshot_integrity_mismatch"


def test_fallback_index_code_no_mix_and_tracking_diag_and_store(tmp_path: Path) -> None:
    dates = _weekdays("2020-01-01", "2020-03-31")
    codes = [f"60{i:04d}" for i in range(500)]
    # 主源 000905.SH 无数据 → 仅用备用 399905.SZ，记录 fallback；若两者同时有数据只用主源不混用
    iw_fb = pl.DataFrame(_iw_rows("2020-01-31", codes, np.full(500, 0.2), idx_code="399905.SZ"))
    data_fb = _mk_data(dates, codes, index_weights=iw_fb)
    res_fb = compute_benchmark_weights(data_fb)
    assert res_fb.index_code_used == "399905"
    assert res_fb.fallback_index_code_used is True

    iw_both = pl.concat([
        iw_fb,
        pl.DataFrame(_iw_rows("2020-01-31", codes[:500], np.full(500, 0.2), idx_code="000905.SH")),
    ])
    data_both = _mk_data(dates, codes, index_weights=iw_both)
    res_both = compute_benchmark_weights(data_both)
    assert res_both.index_code_used == "000905"
    assert res_both.fallback_index_code_used is False

    # 跟踪差诊断手算核对
    idx_ret = np.zeros(len(dates))
    idx_ret[dates.index("2020-02-03")] = 0.01
    data_tr = _mk_data(dates, codes, index_weights=iw_both, index_ret={"000905": idx_ret})
    res_tr = compute_benchmark_weights(data_tr)
    td = res_tr.tracking_diagnostics
    assert td["evaluated_days"] > 10
    assert td["mean_daily_diff"] is not None
    assert td["annualized_diff_x252"] == pytest.approx(td["mean_daily_diff"] * 252.0)
    assert sum(td["benchmark_weight_mode_shares"].values()) == pytest.approx(1.0)
    assert "000905" in td["performance_benchmark_return_binding"]

    # 不可变物化与加载对拍 + 逐段 SHA 篡改拒绝
    store = tmp_path / "store"
    m1 = materialize_benchmark_weights(data_tr, store_dir=store)
    assert m1.directory.parent == store / "derived_inputs" / "benchmark_weights"
    assert m1.manifest["schema"] == "benchmark_weights_manifest/v1"
    mtime0 = m1.manifest_path.stat().st_mtime_ns
    m2 = materialize_benchmark_weights(data_tr, store_dir=store)
    assert m2.reused is True and m2.derived_input_id == m1.derived_input_id
    assert m1.manifest_path.stat().st_mtime_ns == mtime0

    loaded = load_benchmark_weights({"uri": str(m1.directory), "sha256": m1.manifest_sha256})
    assert loaded.trade_dates == res_tr.trade_dates
    assert np.allclose(loaded.available, res_tr.available)
    # 比较 2020-02-03 非零权重向量一致性
    i_feb3 = res_tr.trade_dates.index("2020-02-03")
    orig_nz = {c: w for c, w in zip(res_tr.stock_codes, res_tr.weights[i_feb3]) if w > 0}
    load_nz = {c: w for c, w in zip(loaded.stock_codes, loaded.require_available_on("2020-02-03")) if w > 0}
    assert set(orig_nz.keys()) == set(load_nz.keys())
    for c, w in orig_nz.items():
        assert load_nz[c] == pytest.approx(w, rel=1e-14)

    # 篡改段 Parquet 字节 → SHA 校验拒绝
    seg0 = m1.directory / m1.manifest["segments"][0]["path"]
    with open(seg0, "ab") as f:
        f.write(b"tamper")
    with pytest.raises(FactorCliError) as ei2:
        load_benchmark_weights({"uri": str(m1.directory), "sha256": m1.manifest_sha256})
    assert ei2.value.error_kind == "snapshot_integrity_mismatch"


def test_unknown_not_in_lp_band_and_b_ind_d_s_full_domain() -> None:
    assert len(lp_industry_band_keys()) == 38
    assert "UNKNOWN" not in lp_industry_band_keys()
    unk_idx = list(C.INDUSTRY_39).index("UNKNOWN")

    N = 5
    K = 3
    x_ind = np.zeros((N, 39))
    # 3 只正常股在第 0、1 行业，1 只 UNKNOWN，1 只 ST（行业 0）——完整向量都参与 b_ind
    x_ind[0, 0] = 1.0
    x_ind[1, 0] = 1.0
    x_ind[2, 1] = 1.0
    x_ind[3, unk_idx] = 1.0
    x_ind[4, 0] = 1.0
    b = np.array([0.2, 0.2, 0.2, 0.3, 0.1])  # 含 UNKNOWN 0.3 与 ST 股 0.1

    b_ind, unk_w = compute_b_ind(b, x_ind)
    assert b_ind.sum() == pytest.approx(1.0)
    assert unk_w == pytest.approx(0.3)
    assert b_ind[0] == pytest.approx(0.5)  # ST 股对 b_ind 的贡献没有被剔除
    # LP 带内行业权重之和 = 1 - UNKNOWN 权重（若 LP 右侧只用前 38 列 b_ind，UNKNOWN 作诊断披露）
    assert b_ind[[i for i in range(39) if i != unk_idx]].sum() == pytest.approx(0.7)

    x_style = np.arange(N * K, dtype=np.float64).reshape(N, K) / 10.0
    d_s = compute_d_s(b, x_style)
    assert np.allclose(d_s, x_style.T @ b)

    pd_diag = compute_portfolio_industry_diagnostics(np.array([0.5, 0.5, 0.0, 0.0, 0.0]), x_ind)
    assert pd_diag["portfolio_unknown_weight"] == 0.0
