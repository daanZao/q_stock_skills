"""CNE5 双预设引擎集成金标（银行 LD NULL、P_ref 0.90/0.899 边界、窄窗不回退、双正交与无二次 z）。"""
from __future__ import annotations

import datetime as dt

import numpy as np
import polars as pl
import pytest

from qstock_factor import constants as C
from qstock_factor.risk.anchors import select_report_anchors, statutory_anchor_pair
from qstock_factor.risk.data import RiskMarketData
from qstock_factor.risk.descriptors import combine_style_subfactors
from qstock_factor.risk.engine import compute_x_style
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


def _stmt_frames(
    codes: list[str], *, bank_codes: set[str], extra_broken_bank: str | None = None
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    inc_rows: list[dict] = []
    bs_rows: list[dict] = []
    cf_rows: list[dict] = []
    periods: list[tuple[str, str]] = []
    for y in range(2012, 2022):
        periods.append((f"{y}-12-31", f"{y + 1}-03-25"))
    for y in range(2018, 2022):
        periods.append((f"{y}-03-31", f"{y}-04-20"))
        periods.append((f"{y}-06-30", f"{y}-08-20"))
        periods.append((f"{y}-09-30", f"{y}-10-20"))

    for i, c in enumerate(codes):
        for k, (p, f_ann) in enumerate(periods):
            y = int(p[:4])
            md = p[5:]
            mult = (1.07 + 0.008 * i) ** (k / 4.0)
            rev = 2.0e9 * mult * (0.25 if md != "12-31" else 1.0)
            np_p = 2.0e8 * mult * (0.25 if md != "12-31" else 1.0)
            ocf = 2.2e8 * mult * (0.25 if md != "12-31" else 1.0)
            # 故意加入 report_date_ms 远早于 f_ann_date，验证不按 report_date_ms 门控
            base_row = {
                "stock_code": c, "end_date": p, "f_ann_date": f_ann,
                "report_type": "1", "report_date_ms": 946684800000,
            }
            inc_rows.append({**base_row, "total_revenue": rev, "n_income_attr_p": np_p})
            cf_rows.append({**base_row, "n_cashflow_act": ocf})
            is_bank = c in bank_codes or c == extra_broken_bank
            total_ncl = None if is_bank else 5.0e8
            if c == extra_broken_bank:
                total_assets = 0.0  # 连 DTOA 都不可定义 → Leverage 小类全缺
            else:
                total_assets = 5.0e9
            bs_rows.append({
                **base_row,
                "total_ncl": total_ncl,  # 银行上游 NULL，绝不能偷换 total_liab
                "total_liab": (0.35 + 0.025 * i) * total_assets if total_assets > 0 else 0.0,
                "total_assets": total_assets,
                "total_hldr_eqy_exc_min_int": 1.2e9,
                "oth_eqt_tools": None,
                "total_share": 1.0e9,
            })
    return pl.DataFrame(inc_rows), pl.DataFrame(bs_rows), pl.DataFrame(cf_rows)


def _engine_data(*, n_stocks: int = 14, t_end: str = "2021-06-30") -> RiskMarketData:
    dates = _weekdays("2019-06-03", t_end)  # ~550 个交易日，足够 full RSTR 525 窗
    codes = [f"60{i:04d}" for i in range(n_stocks)]
    banks = {codes[1], codes[2]}
    broken = codes[3]
    inc, bs, cf = _stmt_frames(codes, bank_codes=banks, extra_broken_bank=broken)
    T, N = len(dates), len(codes)
    rng = np.random.default_rng(468)
    rm = rng.normal(0.0003, 0.011, size=T)
    # 股票收益与 rm 强相关 + 各自噪声，保证截面 Beta 有真实方差
    betas = np.linspace(0.7, 1.4, N)
    r_stock = betas[None, :] * rm[:, None] + rng.normal(0, 0.006, size=(T, N))
    preclose = np.tile(np.linspace(10.0, 20.0, N), (T, 1))
    close = preclose * (1.0 + r_stock)
    total_mv = np.tile(np.linspace(50.0, 300.0, N), (T, 1)) * 1e4
    turn_pct = np.tile(np.linspace(0.8, 4.0, N), (T, 1)) + rng.normal(0, 0.05, size=(T, N))
    turn_pct = np.maximum(turn_pct, 0.05)
    m_common = np.ones((T, N), dtype=bool)
    index_ret = {"000300": rm}
    rf = np.full(T, 0.02 / 365.0)
    return RiskMarketData(
        trade_dates=dates,
        stock_codes=codes,
        income=FinancialStatementIndex(inc, report_type_priority=("1",)),
        balancesheet=FinancialStatementIndex(bs, report_type_priority=("1",)),
        cashflow=FinancialStatementIndex(cf, report_type_priority=("1",)),
        close_raw=close,
        preclose_raw=preclose,
        tradestatus=np.ones((T, N)),
        total_mv_wan=total_mv,
        turn_pct=turn_pct,
        m_common=m_common,
        index_ret=index_ret,
        rf_daily=rf,
        rf_unit_assertion="chinabond_1y_yield_percent_divided_by_100_then_by_365_annual_decimal",
        version_observation_mode="multi_version_f_ann_date",
        restatement_bias="multi_version_pit_filtered",
    )


def test_bank_ld_null_leverage_equals_dtoa_and_masks_and_ld_null_share() -> None:
    data = _engine_data()
    comp = compute_x_style(data, risk_model_version=C.RISK_MODEL_AVAIL)
    lev_idx = comp.style_columns.index("Leverage")
    # 银行股（1、2 号）只有 DTOA 非缺 → 不触发全小类缺失掩码
    assert not comp.style_missing_mask[:, 1, lev_idx].any()
    assert not comp.style_missing_mask[:, 2, lev_idx].any()
    # 3 号 broken bank：LD NULL 且 total_assets=0 使 DTOA 也 NaN → Leverage 全缺填 0 + 掩码 True
    # （在锚覆盖建立后）持续掩码
    s_late = 450
    assert comp.style_missing_mask[s_late, 3, lev_idx]
    # LD NULL 占当日有可见 MRQ 行股票的比例 = 3/14（银行股 1、2 与 broken bank 3，绝不偷换 total_liab）
    expected_ld_null = 3.0 / 14.0
    assert comp.audit["ld_total_ncl_null_share"] == pytest.approx(expected_ld_null, rel=1e-12)
    assert comp.audit["ld_total_ncl_null_share_daily"][s_late] == pytest.approx(expected_ld_null)
    assert comp.audit["ld_caliber"] == "total_noncurrent_liabilities"
    assert comp.risk_model_version == "cne5_avail_report14_v1"
    assert comp.style_columns == C.STYLE_9
    assert np.isfinite(comp.x_style).all()

    # 直接验证 combine_style_subfactors 层面银行 Leverage_i == DTOA_i（归一权重 1）
    # 对仅 1 个非 NaN 小类的股票重归一；构造单只股票字典验证精确等式
    pre_b, mask_b, cov_b = combine_style_subfactors(
        {"MLEV": np.array([np.nan]), "DTOA": np.array([0.7]), "BLEV": np.array([np.nan])},
        {"Leverage": {"MLEV": 0.38, "DTOA": 0.35, "BLEV": 0.27}},
    )
    assert pre_b["Leverage"][0] == pytest.approx(0.7, rel=1e-15)
    assert not mask_b["Leverage"][0]
    pre_all, mask_all, _ = combine_style_subfactors(
        {"MLEV": np.array([np.nan]), "DTOA": np.array([np.nan]), "BLEV": np.array([np.nan])},
        {"Leverage": {"MLEV": 0.38, "DTOA": 0.35, "BLEV": 0.27}},
    )
    assert pre_all["Leverage"][0] == 0.0 and bool(mask_all["Leverage"][0])
    assert cov_b["Leverage"] == 1.0


def test_anchor_coverage_0_90_vs_0_899_and_monotonic_non_regression_and_no_narrow_fallback() -> None:
    # N=1000 只股票精确控制覆盖 900/1000=0.90 与 899/1000=0.899
    dates = ["2020-04-21", "2020-04-22", "2020-04-23", "2020-04-24"]
    codes = [f"60{i:04d}" for i in range(1000)]
    # 2019-12-31 年报 100% 已披露（f_ann <= 2020-04-21）；2020-03-31 Q1 仅前 900 只披露（f_ann <= 04-21）
    rows = []
    for i, c in enumerate(codes):
        rows.append({"stock_code": c, "end_date": "2019-12-31", "f_ann_date": "2020-03-25",
                     "report_type": "1", "total_revenue": 100.0, "n_income_attr_p": 10.0})
        if i < 900:
            rows.append({"stock_code": c, "end_date": "2020-03-31", "f_ann_date": "2020-04-21",
                         "report_type": "1", "total_revenue": 30.0, "n_income_attr_p": 3.0})
        elif i < 999:
            # 04-23 再补 99 只使 Q1 覆盖达 999/1000，但 stock[999] 始终未披露 Q1
            rows.append({"stock_code": c, "end_date": "2020-03-31", "f_ann_date": "2020-04-23",
                         "report_type": "1", "total_revenue": 31.0, "n_income_attr_p": 3.1})

    inc = FinancialStatementIndex(pl.DataFrame(rows), report_type_priority=("1",))
    m_common = np.ones((4, 1000), dtype=bool)
    # 第 2 天（2020-04-22）从 U_t 剔除 1 只有 Q1 的股票，使 Q1 可见数 = 899 / 999 ≈ 0.8989 < 0.90
    m_common[1, 0] = False

    data = RiskMarketData(
        trade_dates=dates, stock_codes=codes,
        income=inc, balancesheet=inc, cashflow=inc,
        close_raw=np.ones((4, 1000)) * 10, preclose_raw=np.ones((4, 1000)) * 10,
        tradestatus=np.ones((4, 1000)), total_mv_wan=np.ones((4, 1000)) * 100.0,
        u_mask=m_common,
    )
    anchors = select_report_anchors(inc, dates, data=data, min_cov=0.90)
    # 第 1 天覆盖 900/1000 = 0.90 恰好达到阈值 → P_ref 切到 2020-03-31
    assert anchors[0]["P_ref"] == "2020-03-31"
    assert anchors[0]["P_ref_coverage"] == pytest.approx(0.90)
    # 第 2 天可见 Q1 数 899/999 ≈ 0.8989 < 0.90 → P_star_q 掉回 2019-12-31，但 P_ref 单调不回退保持 03-31
    assert anchors[1]["P_star_q"] == "2019-12-31"
    assert anchors[1]["P_ref"] == "2020-03-31"
    assert anchors[1]["statutory_P_ref"] == "2019-09-30"  # 04-30 前法定诊断参考锚为上年 0930
    assert statutory_anchor_pair("2020-05-01") == ("2020-03-31", "2019-12-31")

    # 999/1000 = 0.999 >= 0.90 同样不回退；验证窄窗 stock[999] 未披露 Q1 时 TTM/row_at 不回退旧年报 2019-12-31
    assert data.income.row_at(codes[999], "2019-12-31", dates[0]) is not None
    assert data.income.row_at(codes[999], "2020-03-31", dates[0]) is None
    assert data.income.ttm_at(codes[999], "2020-03-31", dates[0], "n_income_attr_p") != data.income.ttm_at(
        codes[999], "2020-03-31", dates[0], "n_income_attr_p"
    )  # NaN（ttm 需要 2019Q1 同比项，此处未造 → NaN 不回退年报）

    # `f_ann_date == t` 当日可见、`f_ann_date > t` 当日不可见
    row_eq_t = data.income.row_at(codes[0], "2020-03-31", "2020-04-21")
    assert row_eq_t is not None
    assert data.income.row_at(codes[0], "2020-03-31", "2020-04-20") is None


def test_full_preset_ten_columns_two_orthogonalizations_and_persisted_scale_no_re_z(tmp_path) -> None:
    from qstock_factor.domain import contracts
    from qstock_factor.risk.x_style_store import (
        load_x_style_from_manifest,
        materialize_x_style,
    )
    from tests.support.factor_fixtures import make_valid_manifest

    data = _engine_data(n_stocks=20)
    comp = compute_x_style(data, risk_model_version=C.RISK_MODEL_FULL)
    assert comp.style_columns == list(C.STYLE_9) + ["NLSIZE"]
    assert comp.x_style.shape == (data.T, 20, 10)
    assert comp.audit["cmra_variant"] == "barra_zrange_excess"
    assert comp.audit["orthogonalizations_applied"] == ["Volatility_on_Beta", "NLSIZE_four_step"]
    assert np.isfinite(comp.x_style).all()

    # Volatility 与 Beta 正交化后横截面相关接近 0（仅在步骤 4 做一次残差化，Size 未正交）
    vol_j = comp.style_columns.index("Volatility")
    beta_j = comp.style_columns.index("Beta")
    s = data.T - 1
    v_s = comp.x_style[s, :, vol_j]
    b_s = comp.x_style[s, :, beta_j]
    me_w = data.total_mv_wan[s]
    vm = float(np.sum(me_w * v_s) / np.sum(me_w))
    bm = float(np.sum(me_w * b_s) / np.sum(me_w))
    w_cov = float(np.sum(me_w * (v_s - vm) * (b_s - bm)) / np.sum(me_w))
    w_sd_v = float(np.sqrt(np.sum(me_w * (v_s - vm) ** 2) / np.sum(me_w)))
    w_sd_b = float(np.sqrt(np.sum(me_w * (b_s - bm) ** 2) / np.sum(me_w)))
    assert abs(w_cov / (w_sd_v * w_sd_b)) < 0.05  # 市值加权相关近似 0（仅 3σ 缩尾轻微扰动）

    # 物化到 store 并用包内 T5 Manifest Schema + check_files 校验；加载结果逐位一致（消费端无二次 z-score）
    mat = materialize_x_style(data, store_dir=tmp_path / "store", risk_model_version=C.RISK_MODEL_FULL)
    sub = tmp_path / "m"
    sub.mkdir()
    m = make_valid_manifest(sub)
    m["risk_model_version"] = C.RISK_MODEL_FULL
    m["style_columns"] = comp.style_columns
    m["style_snapshot_ref"] = dict(mat.style_snapshot_ref)
    m["approval"]["status"] = "approved_default"
    contracts.refresh_hashes(m)
    assert contracts.validate_manifest(m, ref_base_dir=sub, check_files=True) == []

    loaded = load_x_style_from_manifest(m, ref_base_dir=sub)
    # 物化窗口未指定起止日 → 全序列行序一致，逐位相等（未发生消费端二次 z-score）
    assert loaded.trade_dates == comp.trade_dates
    np.testing.assert_array_equal(loaded.x_style, comp.x_style)
    assert loaded.x_style.shape[2] == 10


def test_risk_universe_mask_excludes_bj_and_delisted_keeps_st_and_m_common_is_multiplier() -> None:
    dates = ["2020-01-02", "2020-01-03", "2020-01-06"]
    codes = ["600001", "000002", "830799", "600004"]  # 830799 为北交所，须排除出风险截面 U_t
    T, N = len(dates), len(codes)
    empty_idx = FinancialStatementIndex(pl.DataFrame(), report_type_priority=("1",))
    m_adj = np.full((T, N), 0.85)  # 复权乘数 <1 若被当 bool 会出错，这里保持浮点且不改变 U_t
    data = RiskMarketData(
        trade_dates=dates, stock_codes=codes,
        income=empty_idx, balancesheet=empty_idx, cashflow=empty_idx,
        close_raw=np.full((T, N), 10.0), preclose_raw=np.full((T, N), 9.9),
        tradestatus=np.ones((T, N)), total_mv_wan=np.full((T, N), 100.0),
        m_common=m_adj, is_st=np.array([[0, 1, 0, 1]] * T),
        list_date_by_code={"600001": "2010-01-01", "000002": "2010-01-01", "830799": "2010-01-01", "600004": "2019-01-01"},
        delist_date_by_code={"600001": "2020-01-06"},
    )
    assert data.m_common[0, 0] == pytest.approx(0.85)
    assert data.universe_mask(0).tolist() == [True, True, False, True]  # ST 股 600004 保留在风险截面
    assert data.universe_mask(2).tolist() == [False, True, False, True]  # 600001 在 delist_date 当日已摘牌


def _w_u_exp(x: np.ndarray) -> np.ndarray:
    arr = np.array(x, dtype=np.float64, copy=True)
    vals = arr[np.isfinite(arr)]
    mu, sd = float(np.mean(vals)), float(np.std(vals, ddof=0))
    fin = np.isfinite(arr)
    if sd > 0.0:
        arr[fin] = np.clip(arr[fin], mu - 3.0 * sd, mu + 3.0 * sd)
    return arr


def _z_u_exp(x: np.ndarray, me: np.ndarray) -> np.ndarray:
    fin = np.isfinite(x)
    vals = x[fin]
    mw = np.where(np.isfinite(me[fin]) & (me[fin] > 0.0), me[fin], 0.0)
    mu_w = float(np.sum(mw * vals) / np.sum(mw))
    sd = float(np.std(vals, ddof=1))
    out = np.full(x.shape, np.nan, dtype=np.float64)
    out[fin] = (x[fin] - mu_w) / sd
    return out


def test_avail_growth_sgro_egro_5y_cagr_golden() -> None:
    n = 24
    codes = [f"{600000 + i}" for i in range(n)]
    dates = sorted(set(
        ["2015-12-31", "2016-12-30", "2017-12-29", "2018-12-28", "2019-12-31", "2020-12-31"]
        + _weekdays("2021-03-01", "2021-06-15")
    ))
    T = len(dates)
    inc_rows: list[dict] = []
    bs_rows: list[dict] = []
    for i, c in enumerate(codes):
        rev_b = 100.0 + 4.0 * i
        rev_e = rev_b * (1.25 + 0.03 * i)
        np_b = 40.0 + 2.0 * i
        np_e = np_b * (1.4 + 0.02 * i)
        if i == 0:
            rev_b = -80.0  # 负基期 → SGRO NaN，EGRO 保留并个股重归一
        if i == 1:
            np_b = 0.0  # 零基期 → EGRO NaN，SGRO 保留
        for yr in range(2015, 2021):
            if i == 2 and yr == 2015:
                continue  # 基期年报缺失 → 两者皆 NaN → Growth 填 0 且 mask=True
            rev = rev_b if yr == 2015 else (rev_e if yr == 2020 else rev_b * 1.08)
            npv = np_b if yr == 2015 else (np_e if yr == 2020 else np_b * 1.06)
            inc_rows.append({
                "stock_code": c, "end_date": f"{yr}-12-31", "f_ann_date": f"{yr + 1}-03-01",
                "report_type": "1", "total_revenue": rev, "n_income_attr_p": npv,
            })
            bs_rows.append({
                "stock_code": c, "end_date": f"{yr}-12-31", "f_ann_date": f"{yr + 1}-03-01",
                "report_type": "1", "total_assets": 5e8, "total_liab": 1.5e8 + i * 1e6,
                "total_ncl": 5e7, "total_hldr_eqy_exc_min_int": 3.5e8, "total_share": 1e8,
            })
    me_last = 1e4 * (1.0 + 0.15 * np.arange(n))
    mv = np.tile(me_last, (T, 1))
    data = RiskMarketData(
        trade_dates=dates, stock_codes=codes,
        income=FinancialStatementIndex(inc_rows), balancesheet=FinancialStatementIndex(bs_rows),
        cashflow=FinancialStatementIndex([]),
        close_raw=np.tile(np.linspace(10.0, 30.0, n), (T, 1)),
        preclose_raw=np.tile(np.linspace(9.9, 29.9, n), (T, 1)),
        tradestatus=np.ones((T, n)), total_mv_wan=mv,
        list_date_by_code={c: "2010-01-01" for c in codes},
    )
    comp = compute_x_style(data, risk_model_version=C.RISK_MODEL_AVAIL)
    anchors_last = comp.anchors[-1]
    assert anchors_last["FY_ref"] == "2020-12-31"

    sgro = np.full(n, np.nan)
    egro = np.full(n, np.nan)
    for i in range(n):
        re_, rb = (100.0 + 4.0 * i) * (1.25 + 0.03 * i), (100.0 + 4.0 * i)
        if i == 0:
            rb = -80.0
        pe_, pb = (40.0 + 2.0 * i) * (1.4 + 0.02 * i), (40.0 + 2.0 * i)
        if i == 1:
            pb = 0.0
        if i != 2:
            if rb > 0:
                sgro[i] = (re_ / rb) ** (1.0 / 5.0) - 1.0
            if pb > 0:
                egro[i] = (pe_ / pb) ** (1.0 / 5.0) - 1.0
    z_s, z_e = _z_u_exp(_w_u_exp(sgro), me_last), _z_u_exp(_w_u_exp(egro), me_last)
    pre, masks, _ = combine_style_subfactors(
        {"SGRO": z_s, "EGRO": z_e}, {"Growth": {"SGRO": 47 / 71, "EGRO": 24 / 71}}
    )
    exp_g = _z_u_exp(_w_u_exp(pre["Growth"]), me_last)
    k_g = comp.style_columns.index("Growth")
    np.testing.assert_allclose(comp.x_style[-1, :, k_g], exp_g, rtol=1e-12, atol=1e-12)
    np.testing.assert_array_equal(comp.style_missing_mask[-1, :, k_g], masks["Growth"])
    assert comp.style_missing_mask[-1, 2, k_g] and not comp.style_missing_mask[-1, 0, k_g]
    assert comp.audit["analyst_subfactors_status"] == "omitted_consistent_across_cross_section"


def test_full_growth_pershare_ols_and_chain_rules_golden() -> None:
    n = 20
    codes = [f"{600000 + i}" for i in range(n)]
    ye_dates = ["2015-12-31", "2016-12-30", "2017-12-29", "2018-12-28", "2019-12-31", "2020-12-31"]
    dates = sorted(set(ye_dates + _weekdays("2021-03-01", "2021-06-15")))
    T = len(dates)
    adj_by_yr = {2015: 0.7, 2016: 0.8, 2017: 0.9, 2018: 1.0, 2019: 1.15, 2020: 1.3}
    adj_arr = np.ones((T, n), dtype=np.float64)
    for d_idx, d in enumerate(dates):
        for yy, av in adj_by_yr.items():
            if d == ye_dates[yy - 2015]:
                adj_arr[d_idx, :] = av
    inc_rows: list[dict] = []
    bs_rows: list[dict] = []
    sh_val = 1e8  # 股
    sps_rev_true = np.zeros((5, n))
    sps_np_true = np.zeros((5, n))
    for i, c in enumerate(codes):
        for yi, yy in enumerate(range(2016, 2021)):
            # 个股 0：缺 2016、2017 → 从 2020 往回连续链只有 3 年 (<4) → NaN
            if i == 0 and yy in (2016, 2017):
                continue
            # 个股 1：FY 锚 2020 本身不可见，即便 2015..2019 全有也不得往前跳 → NaN
            if i == 1 and yy == 2020:
                continue
            sv = 8.0 + 0.5 * yi + 0.08 * ((i % 5) - 2) * (yi ** 2)
            pv = 3.0 + 0.3 * yi + 0.05 * i
            if i == 1:
                # 给 2015 也造一份干扰值，若错误跳年会走到 2019..2015
                sps_rev_true[yi, i] = np.nan
            else:
                sps_rev_true[yi, i] = sv
                sps_np_true[yi, i] = pv
            ann = f"{yy + 1}-03-01"
            inc_rows.append({
                "stock_code": c, "end_date": f"{yy}-12-31", "f_ann_date": ann, "report_type": "1",
                "total_revenue": sv * sh_val / adj_by_yr[yy], "n_income_attr_p": pv * sh_val / adj_by_yr[yy],
            })
            bs_rows.append({
                "stock_code": c, "end_date": f"{yy}-12-31", "f_ann_date": ann, "report_type": "1",
                "total_share": sh_val, "total_assets": 5e8, "total_liab": 1e8, "total_ncl": 3e7,
                "total_hldr_eqy_exc_min_int": 4e8,
            })
        if i == 1:
            # 2015 干扰年报存在，但 2020 锚缺失所以仍不可使用
            inc_rows.append({
                "stock_code": c, "end_date": "2015-12-31", "f_ann_date": "2016-03-01", "report_type": "1",
                "total_revenue": 1e8 * 100.0 / 0.7, "n_income_attr_p": 1e8 * 50.0 / 0.7,
            })
            bs_rows.append({
                "stock_code": c, "end_date": "2015-12-31", "f_ann_date": "2016-03-01", "report_type": "1",
                "total_share": sh_val,
            })
    me_last = 2e4 * (1.0 + 0.1 * np.arange(n))
    data = RiskMarketData(
        trade_dates=dates, stock_codes=codes,
        income=FinancialStatementIndex(inc_rows), balancesheet=FinancialStatementIndex(bs_rows),
        cashflow=FinancialStatementIndex([]),
        close_raw=np.tile(np.linspace(10.0, 30.0, n), (T, 1)),
        preclose_raw=np.tile(np.linspace(9.9, 29.9, n), (T, 1)),
        tradestatus=np.ones((T, n)), total_mv_wan=np.tile(me_last, (T, 1)), adj_factor=adj_arr,
        list_date_by_code={c: "2010-01-01" for c in codes},
    )
    comp = compute_x_style(data, risk_model_version=C.RISK_MODEL_FULL)
    assert comp.anchors[-1]["FY_ref"] == "2020-12-31"

    def _ols_s(v: np.ndarray) -> float:
        x = np.arange(len(v), dtype=np.float64)
        return float(np.sum((x - x.mean()) * (v - v.mean())) / np.sum((x - x.mean()) ** 2) / abs(v.mean()))

    sgro = np.full(n, np.nan)
    egro = np.full(n, np.nan)
    for i in range(n):
        if i in (0, 1):
            continue
        sgro[i] = _ols_s(sps_rev_true[:, i])
        egro[i] = _ols_s(sps_np_true[:, i])
    z_s, z_e = _z_u_exp(_w_u_exp(sgro), me_last), _z_u_exp(_w_u_exp(egro), me_last)
    pre, masks, _ = combine_style_subfactors(
        {"SGRO": z_s, "EGRO": z_e}, {"Growth": {"SGRO": 47 / 71, "EGRO": 24 / 71}}
    )
    exp_g = _z_u_exp(_w_u_exp(pre["Growth"]), me_last)
    k_g = comp.style_columns.index("Growth")
    np.testing.assert_allclose(comp.x_style[-1, :, k_g], exp_g, rtol=1e-10, atol=1e-10)
    np.testing.assert_array_equal(comp.style_missing_mask[-1, :, k_g], masks["Growth"])
    assert comp.style_missing_mask[-1, 0, k_g] and comp.style_missing_mask[-1, 1, k_g]


def test_full_beta_dastd_and_exact_vol_beta_orth_residual_golden() -> None:
    from qstock_factor.risk.descriptors import half_life_weights

    n = 16
    codes = [f"{600000 + i}" for i in range(n)]
    dates = _weekdays("2020-06-01", "2021-06-15")[-265:]
    T = len(dates)
    assert T >= 252
    rng = np.random.default_rng(12345)
    r_mat = rng.normal(0.0004, 0.018, size=(T, n))
    r_mat[:, 3] = r_mat[:, 0] * 1.3 + rng.normal(0.0, 0.002, size=T)  # 给 Beta 截面非零方差
    rf_daily = np.full(T, 0.00005, dtype=np.float64)
    mv = np.tile(np.linspace(1e4, 9e4, n), (T, 1)) * (1.0 + 0.0005 * np.arange(T)[:, None])
    data = RiskMarketData(
        trade_dates=dates, stock_codes=codes,
        income=FinancialStatementIndex([]), balancesheet=FinancialStatementIndex([]),
        cashflow=FinancialStatementIndex([]),
        close_raw=np.full((T, n), 10.0), preclose_raw=np.full((T, n), 10.0),
        tradestatus=np.ones((T, n)), total_mv_wan=mv, ret=r_mat, rf_daily=rf_daily,
        turn_pct=np.full((T, n), 1.5),
        list_date_by_code={c: "2010-01-01" for c in codes},
    )
    comp = compute_x_style(data, risk_model_version=C.RISK_MODEL_FULL)
    me_last = mv[-1]

    # 1) full Beta：窗口 252、h=63，r-rf 对全 A 前一日口径的 PIT 总市值加权超额市场收益（本截面权重按 finite 归一）
    r_ex = r_mat - rf_daily[:, None]
    rm_ex = np.array([
        float(np.sum(mv[u] * r_ex[u]) / np.sum(mv[u])) for u in range(T)
    ])
    w_b = half_life_weights(252, 63)
    ri_win, rm_win = r_ex[-252:], rm_ex[-252:]
    mu_i = np.sum(w_b[:, None] * ri_win, axis=0)
    mu_m = float(np.sum(w_b * rm_win))
    var_m = float(np.sum(w_b * (rm_win - mu_m) ** 2))
    beta_exp_raw = np.sum(w_b[:, None] * (ri_win - mu_i[None, :]) * (rm_win[:, None] - mu_m), axis=0) / var_m
    z_beta = _z_u_exp(_w_u_exp(beta_exp_raw), me_last)
    k_b = comp.style_columns.index("Beta")
    np.testing.assert_allclose(comp.x_style[-1, :, k_b], z_beta, rtol=1e-12, atol=1e-12)

    # 2) DASTD（252, h=42, r-rf 无贝塞尔）手算值与手算波动率链式比对
    w_d = half_life_weights(252, 42)[:, None]
    d_win = r_ex[-252:]
    mu_d = np.sum(w_d * d_win, axis=0)
    dastd_hand = np.sqrt(np.sum(w_d * (d_win - mu_d[None, :]) ** 2, axis=0))
    # HSIGMA 同 BETA 残差 sqrt(sum w e^2)
    alpha_b = mu_i - beta_exp_raw * mu_m
    resid_b = ri_win - (alpha_b[None, :] + beta_exp_raw[None, :] * rm_win[:, None])
    hsigma_hand = np.sqrt(np.sum(w_b[:, None] * resid_b ** 2, axis=0))
    # CMRA excess Z-range（与 descriptors.cmra_from_window 同定义手算 12 块）
    cmra_hand = np.zeros(n)
    log_r = np.log(1.0 + r_mat[-252:]) - np.log(1.0 + rf_daily[-252:, None])  # 超额对数收益 ln(1+r)-ln(1+rf)
    for i in range(n):
        l_k = np.array([np.sum(log_r[252 - 21 * (k + 1): 252 - 21 * k, i]) for k in range(12)])
        zz = np.cumsum(l_k)
        cmra_hand[i] = float(np.max(zz) - np.min(zz))
    z_d, z_c, z_h = (
        _z_u_exp(_w_u_exp(dastd_hand), me_last),
        _z_u_exp(_w_u_exp(cmra_hand), me_last),
        _z_u_exp(_w_u_exp(hsigma_hand), me_last),
    )
    pre_v, _, _ = combine_style_subfactors(
        {"DASTD": z_d, "CMRA": z_c, "HSIGMA": z_h},
        {"Volatility": {"DASTD": 0.74, "CMRA": 0.16, "HSIGMA": 0.10}},
    )
    y_vol = _z_u_exp(_w_u_exp(pre_v["Volatility"]), me_last)
    # Volatility ⊥ Beta：√ME 含截距 WLS 残差 → 仅 μ_w/σ_eq(ddof=1) z（不 3σ 缩尾）
    Xd = np.column_stack([np.ones(n), z_beta])
    sw = np.sqrt(me_last)
    coef = np.linalg.lstsq(Xd * sw[:, None], y_vol * sw, rcond=None)[0]
    res = y_vol - Xd @ coef
    mu_w_res = float(np.sum(me_last * res) / np.sum(me_last))
    z_res_exp = (res - mu_w_res) / np.std(res, ddof=1)

    k_v = comp.style_columns.index("Volatility")
    np.testing.assert_allclose(comp.x_style[-1, :, k_v], z_res_exp, rtol=1e-10, atol=1e-10)
    assert not np.any(comp.style_missing_mask[-1, :, k_v])
    # 全矩阵持久化尺度无任何 NaN/inf
    assert np.all(np.isfinite(comp.x_style))
    assert C.RISK_MODEL_FULL in comp.risk_model_version
