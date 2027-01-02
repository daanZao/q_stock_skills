"""T2 Cycle 3：`input_base_400_v1` 价格尺度、VWAP 单位、RET 与 Universe/39 行业手算测试。"""
from __future__ import annotations

import math

import numpy as np
import pytest

from qstock_factor import constants
from qstock_factor.domain import price_scale, universe


def test_vwap_units_wan_vs_yuan_and_qfq_range_and_nan_rules() -> None:
    # 1000 万元 = 10,000,000 元，成交量 1,000,000 股 -> 全天 VWAP_raw = 10 元/股
    amount_wan = np.array([[1000.0]])
    amount_yuan = np.array([[10_000_000.0]])
    vol = np.array([[1_000_000.0]])
    ts = np.array([[1.0]])
    v_wan = price_scale.compute_vwap_raw(amount_wan, vol, amount_unit="wan_yuan", tradestatus=ts)
    v_yuan = price_scale.compute_vwap_raw(amount_yuan, vol, amount_unit="yuan", tradestatus=ts)
    assert v_wan[0, 0] == pytest.approx(10.0)
    assert v_yuan[0, 0] == pytest.approx(10.0)
    # 元口径绝不能再乘 10000：若误用万元公式会得到 100000
    assert price_scale.vwap_raw_wan_yuan(amount_yuan, vol, tradestatus=ts)[0, 0] == pytest.approx(100000.0)

    m = np.array([[0.5]])
    raw_low, raw_high = 8.0, 12.0
    q_low, q_high = raw_low * 0.5, raw_high * 0.5
    v_qfq = price_scale.scale_vwap_to_qfq(v_wan, m)[0, 0]
    assert v_qfq == pytest.approx(5.0)
    assert q_low <= v_qfq <= q_high  # 4 <= 5 <= 6 落内
    assert not (q_low <= v_wan[0, 0] <= q_high), "朴素 raw VWAP 混 qfq 极值区间必然失真落外"

    # volume=0、停牌 tradestatus=0、m=0/NaN 均输出 NaN，不填 0 不 LOCF
    assert math.isnan(price_scale.compute_vwap_raw(amount_wan, np.array([[0.0]]), tradestatus=ts)[0, 0])
    assert math.isnan(price_scale.compute_vwap_raw(amount_wan, vol, tradestatus=np.array([[0.0]]))[0, 0])
    assert math.isnan(price_scale.scale_vwap_to_qfq(v_wan, np.array([[0.0]]))[0, 0])
    assert math.isnan(price_scale.scale_vwap_to_qfq(v_wan, np.array([[np.nan]]))[0, 0])
    with pytest.raises(ValueError):
        price_scale.compute_vwap_raw(amount_wan, vol, amount_unit="bad_unit")


def test_price_scale_27_delta_asof_and_lag0_identity() -> None:
    from qstock_factor.domain.formula_registry import FormulaRegistry

    reg = FormulaRegistry()
    assert set(reg.delta_factor_nums) == set(constants.DELTA_FACTOR_NUMS)
    # 非 DELTA 因子（164 个）中无一个被误判，DELAY 不被子串误扫
    assert len(reg.factor_ids) - len(reg.delta_factor_nums) == 164

    # 构造 4 天 × 2 股票面板，m 在 t=2 发生 0.5 -> 0.25 的跳变（除权）
    raw_close = np.array([[10.0, 20.0], [10.0, 20.0], [5.0, 40.0], [5.5, 42.0]])
    m_common = np.array([[1.0, 1.0], [1.0, 1.0], [0.5, 0.5], [0.5, 0.5]])
    price_qfq = raw_close * m_common  # [[10,20],[10,20],[2.5,20],[2.75,21]]

    common_base = {
        "OPEN": raw_close * m_common - 0.1,
        "HIGH": raw_close * m_common + 1.0,
        "LOW": raw_close * m_common - 1.0,
        "CLOSE": price_qfq,
        "VWAP": price_qfq,
        "VOLUME": np.full((4, 2), 100.0),
        "AMOUNT": np.full((4, 2), 1000.0),
        "RET": np.zeros((4, 2)),
    }
    asof_base = price_scale.build_asof_base_inputs(common_base, m_common, t=3)
    # lag=0 CLOSE 精确回到 raw_close(t=3)（相对误差 < 1e-12）
    rel_err = np.abs(asof_base["CLOSE"][-1] / raw_close[3] - 1.0)
    assert np.all(rel_err < 1e-12)
    # 同一信号日 t 下所有历史价格叶子共享同一个分母 m(t)=0.5（手算 P_qfq(u)/m(3)）
    assert asof_base["CLOSE"][0, 0] == pytest.approx(10.0 / 0.5)  # 20.0，不是 raw_close(0)=10
    assert asof_base["VWAP"][2, 0] == pytest.approx(2.5 / 0.5)    # 5.0
    assert asof_base["VOLUME"][2, 0] == 100.0                    # 非价格量不变

    # 非 DELTA 固定公共锚 price base 不随 t 变尺度：lag0 close = raw_close * m_common
    base_fixed = price_scale.build_common_price_base(
        raw_open=raw_close - 1, raw_high=raw_close + 1, raw_low=raw_close - 1, raw_close=raw_close,
        vwap_raw=np.full_like(raw_close, 10.0), m_common=m_common,
        volume=np.full((4, 2), 100.0), amount_wan=np.full((4, 2), 1000.0), tradestatus=np.ones((4, 2)),
    )
    assert base_fixed["CLOSE"][3, 0] == pytest.approx(5.5 * 0.5)  # 2.75


def test_ret_uses_exright_preclose_not_literal_prev_slot_close() -> None:
    # t=0 close=20，t=1 停牌（close NaN, tradestatus=0），t=2 raw_close=19.5, preclose=20
    raw_close = np.array([[20.0], [np.nan], [19.5]])
    preclose = np.array([[np.nan], [np.nan], [20.0]])
    ts = np.array([[1.0], [0.0], [1.0]])
    m = np.array([[1.0], [1.0], [1.0]])
    ret = price_scale.compute_ret(raw_close=raw_close, preclose_raw=preclose, m_common=m, tradestatus=ts)
    # t=2 用除权参考 preclose=20 算出 -0.025，不受上一日历槽停牌影响
    assert ret[2, 0] == pytest.approx(-0.025)
    assert math.isnan(ret[1, 0])

    # 字面 CLOSE/DELAY(CLOSE,1)-1 在 t=2 因 DELAY 取到停牌槽 NaN 而输出 NaN，证两者不同源
    from qstock_factor.domain import ops

    literal_ratio_ret = ops.rolling_delta(raw_close, 1) / ops.delay(raw_close, 1)
    assert math.isnan(literal_ratio_ret[2, 0])


def test_universe_excludes_bse_bshares_st_suspended_and_counts() -> None:
    codes = ["600519", "000001", "300750", "688981", "920001", "830001", "900901", "200011"]
    T = 2
    is_st = np.zeros((T, 8), dtype=bool)
    is_st[:, 1] = True  # 000001 全程 ST
    ts = np.ones((T, 8))
    ts[0, 2] = 0.0     # 300750 在 t=0 停牌

    res = universe.compute_universe_mask(codes, is_st=is_st, tradestatus=ts)
    assert res.mask.shape == (T, 8)
    # 仅 600519 与 688981 在 t=0 全有效（300750 停牌、000001 ST），t=1 三只（000001 仍 ST）
    assert np.array_equal(res.mask[0], [True, False, False, True, False, False, False, False])
    assert np.array_equal(res.mask[1], [True, False, True, True, False, False, False, False])
    assert res.bj_excluded_count == 2  # 920001 与 830001
    assert res.excluded_suspended_stock_days == 1
    assert res.is_st_excluded_stock_days == 2
    # 沪深 A 非北交所代码判定：6/0/3 为真，4/8/92/900/200 均非
    for ok_code in ("600000", "000001", "300001", "688001"):
        assert universe.is_hs_a_share_code(ok_code)
    for bad_code in ("430001", "830001", "920001", "920002", "900901", "200011"):
        assert not universe.is_hs_a_share_code(bad_code)


def test_x_industry_39_one_hot_lookback_tie_desc_unknown_and_fail_fast() -> None:
    dates = ["2012-01-04", "2012-01-06"]
    codes = ["600001", "600002", "600003", "600004"]
    recs = [
        # c0: 2011 年生效行允许回看（不因 <2012 被截断）；同日多码取 board_code DESC
        universe.IndustryRecord("600001", "110100", "2011-05-01", "sw"),
        universe.IndustryRecord("600001", "110200", "2011-05-01", "sw"),
        universe.IndustryRecord("600001", "210100", "2012-01-05", "sw"),  # 第二天新归属 210000
        # c1: 801890 特殊映射 640000
        universe.IndustryRecord("600002", "801890", "2010-01-01", "sw"),
        # c2: 非 'sw' 来源忽略 -> 无有效归属 -> UNKNOWN
        universe.IndustryRecord("600003", "220100", "2010-01-01", "other_source"),
        # c3: 无任何记录 -> UNKNOWN
    ]
    out = universe.compute_x_industry(dates, codes, recs)
    x = out.x_industry
    assert x.shape == (2, 4, 39)
    assert np.all(x.sum(axis=2) == 1.0), "39 列每行和必须为 1"
    col = {code: i for i, code in enumerate(constants.INDUSTRY_39)}

    # t=0: 110100/110200 同生效日取 board_code DESC -> 110200 -> left2=110000
    assert out.level1_codes[0, 0] == "110000" and x[0, 0, col["110000"]] == 1.0
    # t=1: 2012-01-05 生效新行 210100 -> 210000
    assert out.level1_codes[1, 0] == "210000" and x[1, 0, col["210000"]] == 1.0
    # c1: 801890 -> 640000（不能是 800000）
    assert out.level1_codes[0, 1] == "640000" and x[0, 1, col["640000"]] == 1.0
    assert x[0, 1, col["UNKNOWN"]] == 0.0
    # c2/c3: UNKNOWN=1 留在矩阵内不丢股
    assert out.level1_codes[0, 2] == "UNKNOWN" and x[0, 2, col["UNKNOWN"]] == 1.0
    assert out.level1_codes[0, 3] == "UNKNOWN" and x[0, 3, col["UNKNOWN"]] == 1.0

    # 字典外非空 level1 立即 fail fast（不静默塞 UNKNOWN）
    bad = [universe.IndustryRecord("600001", "999999", "2010-01-01", "sw")]
    with pytest.raises(ValueError, match="level1"):
        universe.compute_x_industry(dates, codes, bad)
