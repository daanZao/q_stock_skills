"""T6 (#468) CNE5 小类公式、窗口对齐、权重合成与正交的精确黄金测试。"""
from __future__ import annotations

import math

import numpy as np
import pytest

from qstock_factor import constants as C
from qstock_factor.errors import FactorCliError
from qstock_factor.risk.descriptors import (
    beta_and_hsigma_from_windows,
    btop_from_wan,
    cmra_from_window,
    combine_style_subfactors,
    compute_nlsize,
    dastd_from_window,
    half_life_weights,
    leverage_subfactors,
    lncap_with_fallback,
    orthogonalize_volatility_on_beta,
    preset_config,
    rstr_from_window,
    stom_stoq_stoa_from_window,
    winsorize_3sigma,
    wls_residual_sqrt_me,
    zscore_mw_mean_eq_std,
)


def test_preset_dual_contract_and_effective_weights() -> None:
    a = preset_config(C.RISK_MODEL_AVAIL)
    f = preset_config(C.RISK_MODEL_FULL)
    assert a["style_columns"] == list(C.STYLE_9) and len(a["style_columns"]) == 9
    assert f["style_columns"] == list(C.STYLE_9) + ["NLSIZE"] and len(f["style_columns"]) == 10
    assert a["effective_weights"]["Earnings_Yield"] == {"ETOP": 0.34375, "CETOP": 21 / 32}
    assert a["effective_weights"]["Earnings_Yield"]["ETOP"] == 0.34375
    assert a["effective_weights"]["Growth"]["SGRO"] == 47 / 71
    assert a["effective_weights"]["Growth"]["EGRO"] == 24 / 71
    assert math.isclose(sum(a["effective_weights"]["Growth"].values()), 1.0, abs_tol=1e-15)
    assert math.isclose(sum(a["effective_weights"]["Volatility"].values()), 1.0, abs_tol=1e-12)
    assert set(a["omitted_subfactors"]) == {"EPIBS", "EGIB", "EGIB_S"}
    assert a["raw_weights"]["Earnings_Yield"]["EPIBS"] == 0.68
    assert a["raw_weights"]["Growth"]["EGIB"] == 0.18
    assert a["raw_weights"]["Growth"]["EGIB_S"] == 0.11
    assert a["cmra_variant"] == "barra_zrange"
    assert f["cmra_variant"] == "barra_zrange_excess"
    assert a["ld_caliber"] == "total_noncurrent_liabilities"
    with pytest.raises(FactorCliError) as exc:
        preset_config("cne5_wrong_v0")
    assert exc.value.error_kind == "risk_model_mismatch"


def test_half_life_weights_exact_formula() -> None:
    h = 60.0
    w = half_life_weights(250, h)
    raw = np.array([0.5 ** ((250 - j) / h) for j in range(1, 251)])
    np.testing.assert_allclose(w, raw / raw.sum(), rtol=0, atol=1e-16)
    assert abs(w.sum() - 1.0) < 1e-15
    assert np.all(np.diff(w) > 0)
    assert w[-1] / w[-2] == pytest.approx(2.0 ** (1.0 / h), rel=1e-12)


def test_leverage_mlev_dtoa_blev_units_and_bank_ld_null() -> None:
    # 金额：ME(万元)、LD/负债/资产/净资产(元)
    me = np.array([20000.0, 10000.0, 20000.0, 20000.0])
    ld_yuan = np.array([50_000_000.0, np.nan, 50_000_000.0, 50_000_000.0])
    total_liab = np.array([150_000_000.0, 800_000_000.0, 100_000_000.0, 100_000_000.0])
    total_assets = np.array([500_000_000.0] * 4)
    be = np.array([200_000_000.0, 100_000_000.0, -100_000_000.0, 100_000_000.0])
    pe_wan = np.array([0.0, 0.0, 0.0, 2000.0])  # 2000 万元 = 2e7 元

    a = leverage_subfactors(
        include_pe=False, me_wan=me, ld_yuan=ld_yuan, total_liab_yuan=total_liab,
        total_assets_yuan=total_assets, be_common_yuan=be, pe_wan=pe_wan,
    )
    # avail MLEV 不含 PE
    assert a["MLEV"][0] == pytest.approx(1.25)
    assert math.isnan(a["MLEV"][1])  # 银行 LD=NULL -> NaN（不偷换 total_liab）
    assert a["DTOA"][0] == pytest.approx(0.3)  # DTOA 用 total_liab / total_assets
    assert a["DTOA"][1] == pytest.approx(1.6)  # 银行 DTOA 仍可算（8e8 / 5e8）
    assert a["BLEV"][0] == pytest.approx(1.25)
    assert math.isnan(a["BLEV"][2])  # BE_common <= 0 -> BLEV NaN

    f = leverage_subfactors(
        include_pe=True, me_wan=me, ld_yuan=ld_yuan, total_liab_yuan=total_liab,
        total_assets_yuan=total_assets, be_common_yuan=be, pe_wan=pe_wan,
    )
    assert f["MLEV"][0] == pytest.approx(1.25)
    assert f["MLEV"][3] == pytest.approx((20000.0 + 2000.0 + 5000.0) / 20000.0)  # 含 PE
    assert f["BLEV"][3] == pytest.approx((1e8 + 2e7 + 5e7) / 1e8)

    # BTOP 保留负 BE
    btop = btop_from_wan(be / 10000.0, me)
    assert btop[2] == pytest.approx(-10000.0 / 20000.0)
    btop_bad_den = btop_from_wan(np.array([1e8]), np.array([0.0]))
    assert math.isnan(btop_bad_den[0])


def test_bank_leverage_idiosyncratic_renorm_and_all_missing_mask() -> None:
    # 3 只股票：0 号银行只有 DTOA；1 号正常三项；2 号全部 NaN
    z_sub = {
        "MLEV": np.array([np.nan, 0.5, np.nan]),
        "DTOA": np.array([1.2, -0.3, np.nan]),
        "BLEV": np.array([np.nan, -0.2, np.nan]),
    }
    pre, masks, cov = combine_style_subfactors(z_sub, {"Leverage": {"MLEV": 0.38, "DTOA": 0.35, "BLEV": 0.27}})
    assert pre["Leverage"][0] == pytest.approx(1.2)  # 只剩 DTOA -> Leverage_i = z_DTOA
    assert pre["Leverage"][1] == pytest.approx((0.38 * 0.5 + 0.35 * (-0.3) + 0.27 * (-0.2)) / 1.0)
    assert pre["Leverage"][2] == 0.0
    assert list(masks["Leverage"]) == [False, False, True]
    assert cov["Leverage"] == pytest.approx(2.0 / 3.0)

    # Liquidity 4/5 非缺失（此处 3 子类缺 1 个）按 0.35:0.30 重归一
    pre_l, m_l, _ = combine_style_subfactors(
        {"STOM": np.array([2.0]), "STOQ": np.array([np.nan]), "STOA": np.array([1.0])},
        {"Liquidity": {"STOM": 0.35, "STOQ": 0.35, "STOA": 0.30}},
    )
    assert pre_l["Liquidity"][0] == pytest.approx((0.35 * 2.0 + 0.30 * 1.0) / 0.65)
    assert not m_l["Liquidity"][0]


def test_lncap_three_tier_fallback_and_shares_change_pit() -> None:
    total_mv = np.array([50000.0, np.nan, np.nan, np.nan, np.nan])
    db_present = np.array([True, True, False, True, False])
    close_db = np.array([10.0, 20.0, np.nan, 0.0, np.nan])
    total_share_wan = np.array([5000.0, 3000.0, 9999.0, 1000.0, 9999.0])  # 万股
    close_raw = np.array([10.0, 20.0, 8.0, 5.0, 5.0])
    shares_s = np.array([5e7, 5e7, 2e8, 1e8, 0.0])  # S(t) 按变更日期展开（股）

    lncap, masks = lncap_with_fallback(total_mv, db_present, close_db, total_share_wan, close_raw, shares_s)
    assert lncap[0] == pytest.approx(math.log(50000.0))
    assert lncap[1] == pytest.approx(math.log(20.0 * 3000.0))  # 一级兜底 close × total_share(万股) = 60000 万元
    # 二级兜底：close_raw × S(t) / 10000 = 8 × 2e8 / 1e4 = 160000 万元；不能用其他股本或 qfq 价
    assert lncap[2] == pytest.approx(math.log(8.0 * 2e8 / 10000.0))
    assert math.isnan(lncap[3])  # daily_basic 存在但两法均不可用，不回退错误层
    assert math.isnan(lncap[4])  # S(t)<=0 无法确认股本 -> NaN
    assert list(masks["primary"]) == [True, False, False, False, False]
    assert list(masks["fallback_db"]) == [False, True, False, False, False]
    assert list(masks["fallback_shares"]) == [False, False, True, False, False]


def test_liquidity_stom_stoq_stoa_constant_turn_identity_and_listing_gate() -> None:
    turn_u = np.full(252, 0.02)  # 2% 换手 -> turn_u = 0.02
    stom, stoq, stoa = stom_stoq_stoa_from_window(turn_u, listed_days=252)
    assert stom == pytest.approx(math.log(0.42))
    assert stoq == pytest.approx(math.log(1.26) - math.log(3.0))
    assert stoa == pytest.approx(math.log(5.04) - math.log(12.0))
    # 恒等性：STOM == STOQ == STOA == ln(21*0.02)
    assert stom == pytest.approx(stoq, abs=1e-14) and stoa == pytest.approx(stom, abs=1e-14)

    # 新股 20 日 -> 全部 NaN；21 日 -> 仅 STOM；63 日 -> STOM/STOQ；上市前不填 0 凑数
    assert all(math.isnan(v) for v in stom_stoq_stoa_from_window(turn_u, 20))
    s21 = stom_stoq_stoa_from_window(turn_u, 21)
    assert math.isfinite(s21[0]) and math.isnan(s21[1]) and math.isnan(s21[2])
    s63 = stom_stoq_stoa_from_window(turn_u, 63)
    assert math.isfinite(s63[0]) and math.isfinite(s63[1]) and math.isnan(s63[2])
    # 全窗停牌 Σturn = 0 -> NaN（不是 -inf）
    assert all(math.isnan(v) for v in stom_stoq_stoa_from_window(np.zeros(252), 300))


def test_beta_hsigma_shared_weights_and_zero_var_market() -> None:
    rng = np.random.default_rng(42)
    rm = rng.normal(0.0005, 0.01, size=250)
    ri = 1.4 * rm + 0.0003
    beta, hsigma = beta_and_hsigma_from_windows(ri, rm, 60.0)
    assert beta == pytest.approx(1.4, rel=1e-11)
    assert hsigma < 1e-12

    # 带非零残差，独立手算 w 加权方差
    resid = rng.normal(0.0, 0.004, size=250)
    ri2 = 0.8 * rm + resid
    beta2, hs2 = beta_and_hsigma_from_windows(ri2, rm, 60.0)
    w = half_life_weights(250, 60)
    mu_i = np.sum(w * ri2)
    mu_m = np.sum(w * rm)
    b_exp = np.sum(w * (ri2 - mu_i) * (rm - mu_m)) / np.sum(w * (rm - mu_m) ** 2)
    alpha_exp = mu_i - b_exp * mu_m
    hs_exp = math.sqrt(float(np.sum(w * (ri2 - (alpha_exp + b_exp * rm)) ** 2)))
    assert beta2 == pytest.approx(b_exp, rel=1e-12)
    assert hs2 == pytest.approx(hs_exp, rel=1e-12)

    b_const, h_const = beta_and_hsigma_from_windows(np.ones(250) * 0.01, np.ones(250) * 0.01, 60.0)
    assert math.isnan(b_const) and math.isnan(h_const)


def test_dastd_no_bessel_and_excess_rf() -> None:
    r = np.array([0.02, -0.01, 0.03, -0.02] * 63)[:250]
    w = half_life_weights(250, 40)
    expected = math.sqrt(float(np.sum(w * (r - np.sum(w * r)) ** 2)))
    assert dastd_from_window(r, 40.0) == pytest.approx(expected, rel=1e-14)


def test_rstr_end_alignment_skips_21_days_and_weights_peak() -> None:
    T, L, h = 500, 21, 120.0
    s = 600
    # 在 [s-520, s-21] 的最后一个位置（p = s-21）放一个脉冲收益
    r_full = np.zeros(s + 1)
    r_full[s - L] = 0.05
    r_win = r_full[s - T - L + 1 : s - L + 1]
    assert len(r_win) == 500
    # 手工：j=1..500 对应 p=s-520..s-21，脉冲在 j=500 -> 权重 w[-1]
    expected = 0.5 ** ((500 - 500) / h) / np.sum([0.5 ** ((500 - j) / h) for j in range(1, 501)]) * math.log(1.05)
    assert rstr_from_window(r_win, h) == pytest.approx(expected, rel=1e-13)
    # 最近 21 日内的极端波动（p > s-21）完全不进入窗口
    r_full[s - L + 1 :] = 0.09
    r_win2 = r_full[s - T - L + 1 : s - L + 1]
    assert np.array_equal(r_win, r_win2)
    assert rstr_from_window(r_win2, h) == pytest.approx(expected, rel=1e-13)

    # full 参数 T=504, h=126 超额收益
    rf = np.full(504, 0.0001)
    r504 = np.full(504, 0.0002)
    w504 = half_life_weights(504, 126)
    exp_full = float(np.sum(w504 * (np.log(1.0002) - np.log(1.0001))))
    assert rstr_from_window(r504, 126.0, rf) == pytest.approx(exp_full, rel=1e-13)


def test_cmra_barra_zrange_nonoverlap_blocks() -> None:
    r = np.zeros(252)
    # B_1 最近 21 日 -> 索引 231:252
    r[231:252] = 0.01
    # B_2 -> 索引 210:231
    r[210:231] = -0.01
    # B_12 最老 21 日 -> 索引 0:21
    r[0:21] = 0.02
    l_blocks = []
    for k in range(1, 13):
        lo, hi = 252 - 21 * k, 252 - 21 * (k - 1)
        l_blocks.append(sum(math.log(1.0 + v) for v in r[lo:hi]))
    z = [sum(l_blocks[:t]) for t in range(1, 13)]
    expected = max(z) - min(z)
    assert cmra_from_window(r) == pytest.approx(expected, rel=1e-13)
    # 超额口径：rf 非零时结果不同
    rf = np.full(252, 0.0001)
    assert cmra_from_window(r, rf) != pytest.approx(cmra_from_window(r), abs=1e-6)


def test_zscore_weighted_mean_eq_std_and_winsorize() -> None:
    x = np.array([1.0, 2.0, 3.0, 100.0])
    me = np.array([100.0, 100.0, 100.0, 10000.0])  # 第 4 个市值极大
    wz = winsorize_3sigma(x)
    z, ok = zscore_mw_mean_eq_std(wz, me)
    assert ok
    fin = np.isfinite(z)
    mu_w_z = np.sum(me[fin] * z[fin]) / np.sum(me[fin])
    assert abs(mu_w_z) < 1e-12
    assert np.std(z[fin], ddof=1) == pytest.approx(1.0, rel=1e-12)
    # inf -> NaN
    z_inf, ok_inf = zscore_mw_mean_eq_std(np.array([np.inf, 1.0, 2.0]), np.array([1.0, 1.0, 1.0]))
    assert math.isnan(z_inf[0]) and ok_inf
    # 零方差 -> ok=False
    _, ok_const = zscore_mw_mean_eq_std(np.ones(5), np.ones(5))
    assert not ok_const


def test_wls_residual_and_nlsize_orthogonality() -> None:
    rng = np.random.default_rng(7)
    me = rng.uniform(1e4, 1e6, 50)
    z = rng.normal(size=50)
    u = z ** 3 + rng.normal(0, 0.1, 50)
    res, ok = wls_residual_sqrt_me(u, np.column_stack([np.ones(50), z]), me)
    assert ok
    assert abs(np.sum(me * res)) < 1e-8
    assert abs(np.sum(me * res * z)) < 1e-8
    nl = compute_nlsize(zscore_mw_mean_eq_std(z, me)[0], me)
    assert np.all(np.isfinite(nl))
    assert np.std(nl, ddof=1) == pytest.approx(1.0, rel=1e-10)


def test_volatility_beta_orthogonality_and_zero_var_skip() -> None:
    rng = np.random.default_rng(11)
    me = rng.uniform(1e4, 1e6, 100)
    beta = np.linspace(-2, 2, 100)
    vol = 0.5 * beta + rng.normal(0, 0.2, 100)
    out, applied, warn = orthogonalize_volatility_on_beta(vol, beta, me)
    assert applied and warn is None
    mw = me / np.sum(me)
    assert abs(np.sum(mw * out)) < 1e-12
    assert abs(np.sum(mw * out * beta)) < 1e-12
    assert np.std(out, ddof=1) == pytest.approx(1.0, rel=1e-10)

    out2, applied2, warn2 = orthogonalize_volatility_on_beta(vol, np.ones(100), me)
    assert not applied2 and warn2 is not None
    np.testing.assert_allclose(out2, vol)
