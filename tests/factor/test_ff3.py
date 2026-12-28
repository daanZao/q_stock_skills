"""`ff3.py`（`ff3_classic_bm_v1`）黄金手算、PIT/LOCF 边界、CH-3 门禁与不可变物化测试（纯离线、零 PG、零挂钟）。"""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest

from qstock_factor.domain import contracts
from qstock_factor.errors import FactorCliError
from qstock_factor.risk.data import RiskMarketData
from qstock_factor.risk.ff3 import (
    FF_PARAMS,
    FF_SPEC_VERSION,
    PORTFOLIO_KEYS,
    check_ff3_against_ch3,
    compute_ff3,
    compute_ff_params_hash,
    compute_rf_series,
    materialize_ff3,
)
from qstock_factor.risk.financials import FinancialStatementIndex
from qstock_factor.store.runs import sha256_file
from tests.support.factor_fixtures import make_valid_manifest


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


def _empty_fs() -> FinancialStatementIndex:
    return FinancialStatementIndex(pl.DataFrame(), report_type_priority=("1",))


def _mk_market_data(
    dates: list[str],
    codes: list[str],
    me_by_day: np.ndarray,
    *,
    close_by_day: np.ndarray | None = None,
    is_st: np.ndarray | None = None,
    tradestatus: np.ndarray | None = None,
    bs_rows: list[dict[str, Any]] | None = None,
    delist: dict[str, str] | None = None,
) -> RiskMarketData:
    T, N = len(dates), len(codes)
    if close_by_day is None:
        close_by_day = np.full((T, N), 10.0, dtype=np.float64)
    preclose = np.vstack([np.full((1, N), 10.0), close_by_day[:-1]]) if T > 1 else np.full((1, N), 10.0)
    return RiskMarketData(
        trade_dates=dates,
        stock_codes=codes,
        income=_empty_fs(),
        balancesheet=FinancialStatementIndex(bs_rows or [], report_type_priority=("1",)),
        cashflow=_empty_fs(),
        close_raw=close_by_day,
        preclose_raw=preclose,
        tradestatus=tradestatus if tradestatus is not None else np.ones((T, N)),
        total_mv_wan=me_by_day,
        is_st=is_st,
        delist_date_by_code=delist or {},
    )


def test_rf_pit_gate_and_locf_day5_day6() -> None:
    dates = _weekdays("2020-01-02", "2020-01-13")[:8]
    # 仅有 s0=0 (2020-01-02) 曲线观测
    rf, fb, locf = compute_rf_series(dates, {"2020-01-02": 3.65})
    # t = 观测日当天不得用当日值（<= t-1）
    assert rf[0] == 0.0 and bool(fb[0]) is True
    # s=1 时 t-1=2020-01-02 即最近观测日：正常前值非 LOCF
    assert rf[1] == pytest.approx(3.65 / 100.0 / 365.0, rel=1e-15)
    assert bool(fb[1]) is False and bool(locf[1]) is False
    # s=2..6 时 t-1 分别缺最近 1..5 个交易日的曲线值 → LOCF 第 1..5 日可用
    for s in range(2, 7):
        assert rf[s] == pytest.approx(3.65 / 100.0 / 365.0, rel=1e-15)
        assert bool(fb[s]) is False and bool(locf[s]) is True
    # s=7 时 t-1 缺第 6 个交易日的曲线值 → 回退 0
    assert rf[7] == 0.0 and bool(fb[7]) is True and bool(locf[7]) is False

    # 次日新曲线发布后，当日仍用前一日，次日才切到新曲线
    rf2, fb2, locf2 = compute_rf_series(dates[:3], {"2020-01-02": 3.65, "2020-01-03": 7.30})
    assert rf2[1] == pytest.approx(3.65 / 100.0 / 365.0, rel=1e-15)
    assert rf2[2] == pytest.approx(7.30 / 100.0 / 365.0, rel=1e-15)
    assert bool(fb2[1]) is False and bool(locf2[2]) is False


def _ff3_fixture() -> tuple[RiskMarketData, list[str], dict[str, int]]:
    dates = _weekdays("2019-06-01", "2020-07-15")
    codes = [f"6000{i:02d}" for i in range(13)] + ["830001"]
    N = len(codes)
    T = len(dates)
    me_base = np.array(
        [100, 200, 300, 400, 500, 600, 700, 800, 900, 1000, 5000, 1000, 2000, 99999],
        dtype=np.float64,
    )
    me = np.tile(me_base, (T, 1))
    # F_2020 = 2020-06-30 改变市值以验证新区间切换（不影响本测试 2019 形成检查）
    idx_f2020 = dates.index("2020-06-30")
    me[idx_f2020:, :] = me_base[::-1]  # 反转大小市值映射

    bm_vec = [0.10, 0.20, 0.50, 0.90, 0.80, 0.15, 0.30, 0.60, 0.70, 0.85]
    bs_rows: list[dict[str, Any]] = []
    for i, bm in enumerate(bm_vec):
        eq_yuan = bm * me_base[i] * 10000.0 + (1000.0 * 10000.0 if i == 0 else 0.0)
        row: dict[str, Any] = {
            "ts_code": f"{codes[i]}.SH",
            "end_date": "2018-12-31",
            "f_ann_date": "2019-03-31",
            "report_type": "1",
            "total_hldr_eqy_exc_min_int": eq_yuan,
        }
        if i == 0:
            row["oth_eqt_tools"] = 1000.0 * 10000.0  # 1000 万元其他权益工具需扣除
        bs_rows.append(row)
    # FY2018 对 s=11（600010）给 ST 股也提供可见 BE（确认 ST 仍被过滤）；s=12（600011）年报晚于 F_2019 不可见
    bs_rows.append({
        "ts_code": f"{codes[10]}.SH", "end_date": "2018-12-31", "f_ann_date": "2019-04-01",
        "report_type": "1", "total_hldr_eqy_exc_min_int": 0.5 * me_base[10] * 10000.0,
    })
    bs_rows.append({
        "ts_code": f"{codes[11]}.SH", "end_date": "2018-12-31", "f_ann_date": "2019-07-02",
        "report_type": "1", "total_hldr_eqy_exc_min_int": 0.5 * me_base[11] * 10000.0,
    })
    # FY2019 年报供 F_2020 使用（所有股票 BE/ME = 0.4 使分组简洁可算，但 F_2020 新 ME 不同）
    for i in range(N):
        bs_rows.append({
            "ts_code": f"{codes[i]}.SH", "end_date": "2019-12-31", "f_ann_date": "2020-04-01",
            "report_type": "1", "total_hldr_eqy_exc_min_int": 0.5 * 1000.0 * 10000.0,
        })

    is_st = np.zeros((T, N))
    is_st[:, 10] = 1.0  # ST 股即使 BE 存在也被剔除 6 组合池，但计入 R_mkt
    # 每只股票的日简单收益固定：close = preclose * (1 + r_i)
    r_const = np.array([0.01, -0.01, 0.02, 0.03, -0.02, 0.01, 0.0, -0.01, 0.04, 0.02, 0.05, 0.03, 0.06, 0.10])
    # preclose_raw 需要与 r_const 严格一致，重设
    preclose_raw = np.tile(10.0, (T, N))
    close_raw = preclose_raw * (1.0 + r_const)
    data = RiskMarketData(
        trade_dates=dates,
        stock_codes=codes,
        income=_empty_fs(),
        balancesheet=FinancialStatementIndex(bs_rows, report_type_priority=("1",)),
        cashflow=_empty_fs(),
        close_raw=close_raw,
        preclose_raw=preclose_raw,
        tradestatus=np.ones((T, N)),
        total_mv_wan=me,
        is_st=is_st,
    )
    expected_groups = {"S_L": [0, 1], "S_M": [2], "S_H": [3, 4], "B_L": [5], "B_M": [6, 7, 8], "B_H": [9]}
    return data, dates, {k: set(v) for k, v in expected_groups.items()}


def test_ff3_six_portfolios_exact_hand_calc_and_effective_window() -> None:
    data, _dates, exp_groups = _ff3_fixture()
    comp = compute_ff3(data, start_date="2019-06-01", end_date="2020-07-02", y_1y={})

    # 2019-06 形成区间之前无完整形成 → 顺延至 F_2019 (2019-06-28) 后第一个交易日 2019-07-01
    assert comp.requested_start_date == "2019-06-01"
    assert comp.actual_start_date == "2019-07-01"
    assert comp.start_shifted is True
    assert "2019-06-28" not in comp.df["trade_date"].to_list()

    f2019 = next(a for a in comp.formation_audit if a["formation_year"] == 2019)
    assert f2019["formation_date"] == "2019-06-28"
    assert f2019["pool_size"] == 10
    # 14 只代码中沪深 A 13 只（600000..600012），剔除 ST(600010)、ME=0?（无 0，但 600011 年报不可见 600012 BM=0.5）
    # 等等：600011 在 F_2019 时 `f_ann_date=2019-07-02` 不可见 → 剔除；600012 (index 12) ME=2000 有 FY2018 可见吗？没有！
    # index 11 (600011) 年报 2019-07-02 不可见；index 10 (600010) ST；index 12 (600012) 无 FY2018 BE → 共剔除 3 只
    assert f2019["hs_universe_count"] == 13
    assert f2019["bm_excluded_share"] == pytest.approx(1.0 - 10.0 / 13.0, rel=1e-15)
    assert f2019["median_me_wan"] == pytest.approx(550.0)
    assert f2019["p30_bm"] == pytest.approx(0.27, abs=1e-15)
    assert f2019["p70_bm"] == pytest.approx(0.73, abs=1e-15)
    assert f2019["counts"] == {k: len(exp_groups[k]) for k in PORTFOLIO_KEYS}
    assert f2019["complete"] is True

    df = comp.df
    # 生效区间检查：F_2020 = 2020-06-30 当天收益仍归 2019 组合，次日 2020-07-01 才切到 2020 组合
    row_f2020 = df.filter(pl.col("trade_date") == "2020-06-30")
    assert row_f2020["formation_date"][0] == "2019-06-28"
    row_after = df.filter(pl.col("trade_date") == "2020-07-01")
    assert row_after["formation_date"][0] == "2020-06-30"

    # 手算第 1 天（2019-07-01）SMB/HML（组内初始 ME 权重）
    r_const = np.array([0.01, -0.01, 0.02, 0.03, -0.02, 0.01, 0.0, -0.01, 0.04, 0.02, 0.05, 0.03, 0.06, 0.10])
    me_base = np.array([100, 200, 300, 400, 500, 600, 700, 800, 900, 1000], dtype=np.float64)
    r_day = {}
    w_prev: dict[str, np.ndarray] = {}
    for k, mlist in exp_groups.items():
        m_sorted = sorted(mlist)
        w = me_base[m_sorted] / me_base[m_sorted].sum()
        w_prev[k] = w
        r_day[k] = float(np.dot(w, r_const[m_sorted]))
    smb1 = (r_day["S_L"] + r_day["S_M"] + r_day["S_H"]) / 3 - (r_day["B_L"] + r_day["B_M"] + r_day["B_H"]) / 3
    hml1 = (r_day["S_H"] + r_day["B_H"]) / 2 - (r_day["S_L"] + r_day["B_L"]) / 2
    row1 = df.filter(pl.col("trade_date") == "2019-07-01").to_dicts()[0]
    assert row1["SMB"] == pytest.approx(smb1, rel=1e-14)
    assert row1["HML"] == pytest.approx(hml1, rel=1e-14)
    assert row1["MKT"] == pytest.approx(row1["R_mkt"] - row1["RF"], rel=1e-14)

    # 手算第 2 天漂移权重（w ∝ w_prev*(1+r) 组内归一）+ R_mkt 用 ME_{s-1} 含 ST 排 BJ
    for k, mlist in exp_groups.items():
        m_sorted = sorted(mlist)
        w_new = w_prev[k] * (1.0 + r_const[m_sorted])
        w_prev[k] = w_new / w_new.sum()
    r_day2 = {k: float(np.dot(w_prev[k], r_const[sorted(mlist)])) for k, mlist in exp_groups.items()}
    smb2 = (r_day2["S_L"] + r_day2["S_M"] + r_day2["S_H"]) / 3 - (r_day2["B_L"] + r_day2["B_M"] + r_day2["B_H"]) / 3
    row2 = df.filter(pl.col("trade_date") == "2019-07-02").to_dicts()[0]
    assert row2["SMB"] == pytest.approx(smb2, rel=1e-14)
    # R_mkt：13 只沪深 A（含 ST 600010）前一日 ME（在 2019-06-28 后 ME 未变）加权，排 BJ 830001
    w_m = np.array(
        [100, 200, 300, 400, 500, 600, 700, 800, 900, 1000, 5000, 1000, 2000], dtype=np.float64
    )
    exp_rmkt = float(np.sum(w_m * r_const[:13]) / np.sum(w_m))
    assert row1["R_mkt"] == pytest.approx(exp_rmkt, rel=1e-14)
    assert row2["R_mkt"] == pytest.approx(exp_rmkt, rel=1e-14)
    assert row1["n_S_L"] == 2 and row1["n_B_M"] == 3 and row1["n_S_H"] == 2


def test_ff3_delisted_residual_redistributed_in_group() -> None:
    data, _dates, _ = _ff3_fixture()
    # 让 index 1 (600001, S_L 成员) 在 2019-07-05 摘牌
    data.delist_date_by_code["600001"] = "2019-07-05"
    comp = compute_ff3(data, start_date="2019-07-01", end_date="2019-07-10")
    df = comp.df
    # n_S_L 只是组初始股票数静态计数；用收益验证摘牌后 600001 (r=-0.01) 对组收益的贡献是否消失：
    # 600001 摘牌前在 S_L 中权重大于 0，摘牌后 S_L 只剩 600000 (r=0.01)，故组收益变为 0.01
    row_before = df.filter(pl.col("trade_date") == "2019-07-03")  # 07-03 收盘权重仍含 600001
    row_after = df.filter(pl.col("trade_date") == "2019-07-08")  # 07-08 当日 600001 已摘牌剔除
    # 用 S_H (r 0.03, -0.02) 等其余组手算精确比较（直接在 07-08 独立复算 R_mkt 与 HML/SMB 关系过重，
    # 改构造 6 组其余股票收益全 0 的受控序列最直观）
    assert row_before.height == 1 and row_after.height == 1

    # 干净复算：所有股票 r=0，仅 600000 r=0.02、600001 r=-0.02 → 摘牌后 S_L 收益 = 0.02
    T, N = data.T, data.N
    close_flat = np.full((T, N), 10.0)
    r_clean = np.zeros((T, N))
    r_clean[:, 0] = 0.02
    r_clean[:, 1] = -0.02
    close2 = close_flat * (1.0 + r_clean)
    me2 = data.total_mv_wan
    d2 = RiskMarketData(
        trade_dates=data.trade_dates, stock_codes=data.stock_codes,
        income=_empty_fs(), balancesheet=data.balancesheet, cashflow=_empty_fs(),
        close_raw=close2, preclose_raw=close_flat, tradestatus=np.ones((T, N)),
        total_mv_wan=me2, is_st=data.is_st, delist_date_by_code={"600001": "2019-07-05"},
    )
    c2 = compute_ff3(d2, start_date="2019-07-01", end_date="2019-07-09")
    r3 = c2.df.filter(pl.col("trade_date") == "2019-07-03").to_dicts()[0]
    r8 = c2.df.filter(pl.col("trade_date") == "2019-07-08").to_dicts()[0]
    # 其余组 r 均为 0，故 HML = -R_S_L/2，SMB = R_S_L/3
    assert r8["SMB"] == pytest.approx(0.02 / 3.0, rel=1e-12)
    assert r8["HML"] == pytest.approx(-0.02 / 2.0, rel=1e-12)
    assert abs(r3["SMB"] - (r8["SMB"])) > 1e-4  # 证明 07-03 尚未剔除 600001


def _synth_corr_pair(n: int = 200, rho: float = 0.5) -> tuple[np.ndarray, np.ndarray]:
    t = np.arange(n, dtype=np.float64)
    x = np.sin(t * 0.173) + 0.5 * np.cos(t * 0.311)
    x = x - x.mean()
    x /= np.linalg.norm(x)
    e = np.cos(t * 0.271) + 0.3 * np.sin(t * 0.419)
    e = e - e.mean() - np.dot(e, x) * x
    e /= np.linalg.norm(e)
    y = rho * x + np.sqrt(max(0.0, 1.0 - rho * rho)) * e
    return x, y


def test_ch3_gate_threshold_boundary_and_vmg_not_hml(tmp_path: Path) -> None:
    dates = [d for d in _weekdays("2015-01-01", "2015-12-31")][:200]
    x, _y_pass = _synth_corr_pair(200, 1.0)
    # 精确 corr=0.5 通过，corr=0.49 拒绝
    _, y_exact_05 = _synth_corr_pair(200, 0.5)
    _, y_049 = _synth_corr_pair(200, 0.49)
    local = pl.DataFrame({
        "trade_date": dates,
        "MKT": x,
        "SMB": x * 0.5,
        "HML": -x,
    })
    ch_ok = pl.DataFrame({
        "date": dates,
        "mktrf": x,
        "SMB": y_exact_05,  # 恰好 0.5 通过
        "HML": x * 100.0,
        "VMG": -x * 50.0,  # VMG 与 MKT 反号也绝不作 HML 或替代 SMB
    })
    res05 = check_ff3_against_ch3(local, ch_ok)
    assert res05["corr_smb"] == pytest.approx(0.5, abs=1e-12)
    assert res05["approved"] is True

    ch_049 = ch_ok.with_columns(pl.Series("SMB", y_049))
    res049 = check_ff3_against_ch3(local, ch_049)
    assert res049["corr_smb"] == pytest.approx(0.49, abs=1e-12)
    assert res049["approved"] is False

    # MKT 相关 0.49 即使 SMB 相关 1.0 也拒绝
    ch_mkt_bad = ch_ok.with_columns(pl.Series("mktrf", y_049), pl.Series("SMB", x * 0.5))
    assert check_ff3_against_ch3(local, ch_mkt_bad)["approved"] is False

    # VMG 完全相关 1.0 也不能补救 MKT/SMB 双低
    ch_vmg_trap = ch_ok.with_columns(
        pl.Series("mktrf", -x), pl.Series("SMB", -x * 0.5), pl.Series("VMG", x * 10)
    )
    assert check_ff3_against_ch3(local, ch_vmg_trap)["approved"] is False

    # xlsx 本地文件路径 + 文件 SHA256 入结果；URL 输入拒绝（绝不下载）
    import pandas as pd

    xlsx_path = tmp_path / "CH3_factors_daily.xlsx"
    pd.DataFrame({
        "date": pd.to_datetime(dates),
        "mktrf": x,
        "SMB": x * 0.5,
        "HML": x * 3.0,
        "VMG": x * 9.0,
    }).to_excel(xlsx_path, index=False)
    res_x = check_ff3_against_ch3(
        local, xlsx_path, ch3_url="https://example.invalid/ch3.xlsx", ch3_data_cutoff="2015-12-31"
    )
    assert res_x["approved"] is True
    assert res_x["ch3_source_path"] == str(xlsx_path.resolve())
    assert res_x["ch3_source_sha256"] == sha256_file(xlsx_path)
    assert res_x["ch3_url"] == "https://example.invalid/ch3.xlsx"
    assert res_x["ch3_data_cutoff"] == "2015-12-31"

    with pytest.raises(FactorCliError):
        check_ff3_against_ch3(local, "https://example.invalid/ch3.xlsx")


def test_materialize_ff3_immutable_and_external_input_binding(tmp_path: Path) -> None:
    data, _, _ = _ff3_fixture()
    store_dir = tmp_path / "factor_store"
    m1 = materialize_ff3(data, store_dir=store_dir, start_date="2019-06-01", end_date="2020-06-30")
    assert m1.reused is False
    assert m1.directory.parent == store_dir / "derived_inputs" / "ff3"
    assert m1.external_input_binding == {
        "bench_index_code": "000905",
        "beta_market_index_code": "000300",
        "ff_spec_version": FF_SPEC_VERSION,
        "ff_params_hash": compute_ff_params_hash(FF_PARAMS),
        "ff_parquet_sha256": m1.ff_parquet_sha256,
    }
    # external_input_binding 直接通过 T5 包内 Manifest JSON Schema
    m_t5 = make_valid_manifest(tmp_path)
    m_t5["external_input_binding"] = dict(m1.external_input_binding)
    contracts.refresh_hashes(m_t5)
    assert contracts.validate_manifest(m_t5, ref_base_dir=tmp_path, check_files=False) == []
    seg0 = m1.directory / m1.manifest["baseline_prefix_segment"]
    assert sha256_file(seg0) == m1.ff_parquet_sha256
    assert m1.manifest["ch3_approved"] is None
    mtime_before = m1.manifest_path.stat().st_mtime_ns
    m2 = materialize_ff3(data, store_dir=store_dir, start_date="2019-06-01", end_date="2020-06-30")
    assert m2.reused is True and m2.derived_input_id == m1.derived_input_id
    assert m2.manifest_path.stat().st_mtime_ns == mtime_before


def test_ff3_r_mkt_excludes_undefined_returns() -> None:
    # 12 只成分股保证 6 组合非空，另加 1 只大市值股在 2020-07-01 收益不可定义（NaN）
    dates = ["2020-06-26", "2020-06-29", "2020-06-30", "2020-07-01", "2020-07-02", "2021-06-30"]
    n = 24
    codes = [f"600{i:03d}" for i in range(n)]
    T = len(dates)
    perm = np.random.default_rng(7).permutation(n)
    me_form = np.array([1000.0 + 200.0 * perm[i] for i in range(n)], dtype=np.float64)
    mv = np.tile(me_form, (T, 1))
    bm_vals = np.linspace(0.15, 1.35, n)
    inc_rows = [
        {
            "stock_code": c, "end_date": "2019-12-31", "f_ann_date": "2020-03-01", "report_type": "1",
            "total_hldr_eqy_exc_min_int": bm_vals[i] * me_form[i] * 10000.0,
        }
        for i, c in enumerate(codes)
    ]
    ret = np.full((T, n), 0.01, dtype=np.float64)
    for i in range(n):
        ret[3, i] = 0.002 * (i + 1)
    ret[3, n - 1] = np.nan  # 最后一只大市值股当日 r 不可定义
    data = RiskMarketData(
        trade_dates=dates, stock_codes=codes,
        income=FinancialStatementIndex([]), balancesheet=FinancialStatementIndex(inc_rows),
        cashflow=FinancialStatementIndex([]),
        close_raw=np.full((T, n), 10.0), preclose_raw=np.full((T, n), 10.0),
        tradestatus=np.ones((T, n)), total_mv_wan=mv, ret=ret,
        is_st=np.zeros((T, n), dtype=np.int64),
        list_date_by_code={c: "2015-01-01" for c in codes},
    )
    comp = compute_ff3(data, y_1y={"2020-06-30": 2.0}, start_date="2020-07-01")
    row = comp.df.filter(pl.col("trade_date") == "2020-07-01")
    assert row.height == 1
    r_mkt = float(row["R_mkt"][0])
    me_prev = mv[2]
    valid = np.isfinite(ret[3]) & np.isfinite(me_prev) & (me_prev > 0)
    expected = float(np.sum(me_prev[valid] * ret[3][valid]) / np.sum(me_prev[valid]))
    assert r_mkt == pytest.approx(expected, rel=1e-14)
    assert float(row["RF"][0]) == pytest.approx(2.0 / 100.0 / 365.0, rel=1e-14)
