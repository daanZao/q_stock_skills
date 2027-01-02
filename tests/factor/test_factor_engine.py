"""T2 Cycle 4：`FactorEngine`/`compute_factors`、价格尺度合成、SELF checkpoint 与手算金标。"""
from __future__ import annotations

import copy
import dataclasses
import math

import numpy as np
import pytest

from qstock_factor import constants
from qstock_factor.domain import price_scale, universe
from qstock_factor.domain.engine import (
    CheckpointIntegrityError,
    FactorEngine,
    FactorInputArrays,
    compute_factors,
)
from qstock_factor.domain.formula_registry import FormulaRegistry


def _common_price_base_from_raw(raw_close: np.ndarray, m: np.ndarray, ts: np.ndarray) -> dict[str, np.ndarray]:
    vwap_raw = np.where(ts == 1, raw_close, np.nan)
    return price_scale.build_common_price_base(
        raw_open=raw_close - 0.2, raw_high=raw_close + 0.5, raw_low=raw_close - 0.5, raw_close=raw_close,
        vwap_raw=vwap_raw, m_common=m, volume=np.full_like(raw_close, 1000.0),
        amount_wan=np.full_like(raw_close, 1000.0), tradestatus=ts,
    )


def test_expression_precedence_kleene_and_macro_expansion_values() -> None:
    T = 5
    base = {
        "CLOSE": np.tile(np.array([10.0, 20.0, 30.0]), (T, 1)),
        "OPEN": np.tile(np.array([9.0, 21.0, 31.0]), (T, 1)),
        "HIGH": np.tile(np.array([11.0, 22.0, 33.0]), (T, 1)),
        "LOW": np.tile(np.array([8.0, 18.0, 29.0]), (T, 1)),
    }
    base["CLOSE"] = np.array([
        [10.0, 20.0, np.nan], [11.0, 19.0, 33.0], [12.0, 21.0, 34.0],
        [13.0, 20.0, 36.0], [14.0, 22.0, 35.0],
    ])
    eng = FactorEngine(base)
    assert np.all(eng.evaluate_expression("-2 ^ -3") == -0.125)
    assert np.all(eng.evaluate_expression("(-2) ^ 2") == 4.0)
    assert np.all(eng.evaluate_expression("2 ^ 3 ^ 2") == 512.0)
    assert np.all(eng.evaluate_expression("0 ? (1 / 0) : 5") == 5.0)
    assert np.all(eng.evaluate_expression("1 ? 7 : (1 / 0)") == 7.0)

    r = eng.evaluate_expression("(CLOSE > DELAY(CLOSE, 1)) ? 10 : 20")
    assert np.isnan(r[0]).all()
    assert r[1, 0] == 10.0 and r[1, 1] == 20.0

    hd = eng.evaluate_expression("HD")
    assert np.allclose(hd[1], [0.0, 0.0, 0.0], equal_nan=True)


def test_regbeta_sequence_and_missing_external_series_nan_not_zero() -> None:
    T, N = 60, 2
    close = np.array([[float(i + 1)] * N for i in range(T)])
    base = {"CLOSE": close, "OPEN": close - 0.1, "HIGH": close + 0.2, "LOW": close - 0.3, "VOLUME": np.full_like(close, 1000.0)}
    eng = FactorEngine(base)
    slope = eng.evaluate_expression("REGBETA(CLOSE, SEQUENCE(4), 4)")
    assert np.all(slope[3:] == pytest.approx(1.0))
    s = eng.evaluate_expression("SUM(CLOSE, 3)")
    sumac = eng.evaluate_expression("SUMAC(CLOSE, 3)")
    assert np.allclose(s[2:], sumac[2:], equal_nan=True)
    with pytest.raises(ValueError):
        eng.evaluate_expression("SEQUENCE(4)")
    with pytest.raises(ValueError):
        eng.evaluate_expression("FILTER(CLOSE, CLOSE > 0)")

    reg = FormulaRegistry()
    for fid in ("Alpha75", "Alpha30", "Alpha181", "Alpha182"):
        mat = eng.evaluate_expression(reg.by_id(fid).expanded_ast, row_end=60)
        assert np.isfinite(mat).sum() == 0, f"{fid} 缺外源不得产出非 NaN 值"

    bench_close = np.linspace(5000.0, 5100.0, T)
    bench_open = bench_close + np.where(np.arange(T) % 2 == 0, -5.0, 5.0)  # 隔日阴/阳线使 COUNT 分母非零
    eng2 = FactorEngine(base, external_inputs={
        "BENCH_CLOSE": bench_close, "BENCH_OPEN": bench_open,
        "MKT": np.full(T, 0.001), "SMB": np.full(T, 0.0005), "HML": np.full(T, -0.0002),
    })
    a75 = eng2.evaluate_expression(reg.by_id("Alpha75").expanded_ast)
    assert np.all(np.isfinite(a75[49:])), "外源齐全且满 50 窗时 Alpha75 应产出有限比值"
    assert np.all(np.isnan(a75[:49])), "未满 50 槽窗口须为 NaN"


def _hand_sma(values: list[float], n: int, m: float) -> list[float]:
    alpha = m / n
    state: float | None = None
    out: list[float] = []
    for v in values:
        if math.isnan(v):
            out.append(math.nan)
            continue
        state = v if state is None else alpha * v + (1.0 - alpha) * state
        out.append(state)
    return out


def test_hand_golden_alpha34_a34th_188_and_b12_190() -> None:
    T = 50
    t_idx = np.arange(T, dtype=float)
    close0 = 10.0 + 0.3 * t_idx + np.sin(t_idx) * 0.5
    close1 = 20.0 + 0.2 * t_idx + np.cos(t_idx) * 0.4
    high0 = close0 + 1.2 + 0.2 * np.sin(0.5 * t_idx)
    low0 = close0 - 1.1 - 0.1 * np.cos(0.3 * t_idx)
    high1 = close1 + 1.0
    low1 = close1 - 0.9
    raw_close = np.column_stack([close0, close1])
    raw_high = np.column_stack([high0, high1])
    raw_low = np.column_stack([low0, low1])

    inputs = FactorInputArrays(
        raw_open=raw_close - 0.2, raw_high=raw_high, raw_low=raw_low, raw_close=raw_close,
        m_common=np.ones_like(raw_close), volume=np.full_like(raw_close, 10000.0),
        amount_wan=np.full_like(raw_close, 500.0), preclose_raw=np.vstack([raw_close[:1], raw_close[:-1]]),
        tradestatus=np.ones((T, 2)), stock_codes=["600001", "000002"],
    )
    res = compute_factors(inputs, ["Alpha190", "Alpha34", "Alpha188"], 39, T)
    assert res.factor_ids == ("Alpha34", "Alpha188", "Alpha190")
    assert not ({34, 188, 190} & set(constants.DELTA_FACTOR_NUMS))

    for col in range(2):
        cs = list(close0 if col == 0 else close1)
        hs = list(high0 if col == 0 else high1)
        ls = list(low0 if col == 0 else low1)
        for local_t, global_t in enumerate(range(39, T)):
            mean12 = sum(cs[global_t - 11 : global_t + 1]) / 12.0
            assert res.values["Alpha34"][local_t, col] == pytest.approx(mean12 / cs[global_t], abs=1e-12)

            hl = hs[global_t] - ls[global_t]
            full_hl = [hs[i] - ls[i] for i in range(global_t + 1)]
            sma_val = _hand_sma(full_hl, 11, 2)[global_t]
            expected188 = (hl - sma_val) / sma_val * 100.0
            assert res.values["Alpha188"][local_t, col] == pytest.approx(expected188, abs=1e-10)

            c_gt = c_lt = 0
            s_lt_sq = s_gt_sq = 0.0
            for s in range(global_t - 19, global_t + 1):
                r1 = cs[s] / cs[s - 1] - 1.0
                g = (cs[s] / cs[s - 19]) ** (1.0 / 20.0) - 1.0
                sq = (r1 - g) ** 2
                if r1 > g:
                    c_gt += 1
                    s_gt_sq += sq
                elif r1 < g:
                    c_lt += 1
                    s_lt_sq += sq
            den = c_lt * s_gt_sq
            num = (c_gt - 1) * s_lt_sq
            ratio = num / den if den != 0.0 else math.nan
            expected190 = math.log(ratio) if ratio > 0.0 and not math.isnan(ratio) else math.nan
            got190 = res.values["Alpha190"][local_t, col]
            if math.isnan(expected190):
                assert math.isnan(got190)
            else:
                assert got190 == pytest.approx(expected190, abs=1e-11)


def test_27_delta_factors_lag0_and_hand_subtract_scale() -> None:
    T, N = 30, 4
    m = np.ones((T, N))
    m[12:, :] = 0.5
    m[20:, :] = 0.25
    raw_close = np.zeros((T, N))
    for t in range(T):
        base = 20.0 * m[t] * (1.0 + 0.002 * t)
        raw_close[t] = base * np.array([1.0, 1.05, 1.1, 0.95])
    ts = np.ones((T, N))
    ts[15, 1] = 0.0
    inputs = FactorInputArrays(
        raw_open=raw_close * 0.99, raw_high=raw_close * 1.02, raw_low=raw_close * 0.98, raw_close=raw_close,
        m_common=m, volume=np.full((T, N), 100000.0), amount_wan=np.full((T, N), 200.0),
        preclose_raw=np.vstack([raw_close[:1], raw_close[:-1]]), tradestatus=ts,
        stock_codes=["600001", "000001", "300001", "600002"],
    )
    reg = FormulaRegistry()
    res = compute_factors(inputs, sorted(f"Alpha{i}" for i in reg.delta_factor_nums), 20, 25)
    assert set(res.values.keys()) == {f"Alpha{i}" for i in reg.delta_factor_nums}
    assert res.max_asof_lag0_close_rel_err is not None
    assert res.max_asof_lag0_close_rel_err < 1e-12

    common_base = _common_price_base_from_raw(raw_close, m, ts)
    t = 21
    w0 = t - 10
    asof_base = price_scale.build_asof_base_inputs({k: v[w0 : t + 1] for k, v in common_base.items()}, m, t)
    eng = FactorEngine(asof_base)
    val = eng.evaluate_expression("CLOSE - DELAY(CLOSE, 3)")[-1]
    expected = raw_close[t] - raw_close[t - 3] * m[t - 3] / m[t]
    assert np.allclose(val[[0, 2, 3]], expected[[0, 2, 3]], atol=1e-12)


def _self_panel() -> FactorInputArrays:
    T = 18
    ts = np.ones((T, 3))
    raw_close = np.array([
        [10.0, 20.0, np.nan],
        [11.0, 19.0, np.nan],
        [12.0, 19.0, np.nan],
        [13.0, 20.0, 30.0],
        [12.0, np.nan, 31.0],
        [13.5, 20.5, 32.0],
        [15.0, 22.0, 31.0],
        [14.0, 21.0, 32.0],
        [15.0, 22.0, 33.0],
        [16.0, 23.0, 34.0],
        [17.0, 22.0, 35.0],
        [18.0, 24.0, 36.0],
        [19.0, 25.0, 37.0],
        [20.0, 26.0, 38.0],
        [21.0, 27.0, 39.0],
        [22.0, 28.0, 40.0],
        [23.0, 29.0, 41.0],
        [24.0, 30.0, 42.0],
    ])
    ts[4, 1] = 0.0
    return FactorInputArrays(
        raw_open=raw_close, raw_high=raw_close, raw_low=raw_close, raw_close=raw_close,
        m_common=np.ones_like(raw_close), volume=np.full_like(raw_close, 1000.0),
        amount_wan=np.full_like(raw_close, 10.0), tradestatus=ts, is_st=np.zeros_like(ts, dtype=bool),
        stock_codes=["600001", "000001", "300001"],
        trade_dates=[f"2020-01-{i + 1:02d}" for i in range(T)],
    )


def test_self_alpha143_hand_state_and_checkpoint_resume_and_tamper() -> None:
    inputs = _self_panel()
    rc = inputs.raw_close
    full = compute_factors(inputs, ["Alpha143"], 0, len(rc))
    vals = full.values["Alpha143"]

    assert math.isnan(vals[0, 0])
    s = 1.0
    for t in range(1, len(rc)):
        if rc[t, 0] > rc[t - 1, 0]:
            s = (rc[t, 0] / rc[t - 1, 0]) * s
        assert vals[t, 0] == pytest.approx(s, abs=1e-12)

    assert math.isnan(vals[4, 1]) and math.isnan(vals[5, 1])
    assert vals[3, 1] == pytest.approx(20.0 / 19.0)
    assert vals[6, 1] == pytest.approx((22.0 / 20.5) * (20.0 / 19.0))

    K = 8
    part1 = compute_factors(inputs, ["Alpha143"], 0, K)
    ck = part1.checkpoints["Alpha143"]
    assert ck.next_index == K and ck.last_trade_date == inputs.trade_dates[K - 1]
    part2 = compute_factors(inputs, ["Alpha143"], K, len(rc), recursion_state=ck)
    assert np.array_equal(part2.values["Alpha143"], vals[K:], equal_nan=True)
    part_direct = compute_factors(inputs, ["Alpha143"], K, len(rc))
    assert np.array_equal(part_direct.values["Alpha143"], vals[K:], equal_nan=True)

    bad1 = copy.deepcopy(ck)
    bad1.state = ck.state.copy()
    bad1.state[0] += 0.5
    with pytest.raises(CheckpointIntegrityError):
        compute_factors(inputs, ["Alpha143"], K, len(rc), recursion_state=bad1)

    bad2 = copy.deepcopy(ck)
    bad2.checkpoint_sha256 = "sha256:" + "0" * 64
    with pytest.raises(CheckpointIntegrityError):
        compute_factors(inputs, ["Alpha143"], K, len(rc), recursion_state=bad2)

    bad3 = copy.deepcopy(ck)
    bad3.anchor_date = "2012-01-04"
    with pytest.raises(CheckpointIntegrityError):
        compute_factors(inputs, ["Alpha143"], K, len(rc), recursion_state=bad3)

    rc_changed = inputs.raw_close.copy()
    rc_changed[2, 0] += 1.0
    inputs_changed = dataclasses.replace(inputs, raw_close=rc_changed)
    with pytest.raises(CheckpointIntegrityError):
        compute_factors(inputs_changed, ["Alpha143"], K, len(rc), recursion_state=ck)


def test_alpha149_filter_compact_126_threshold_and_monotonic_no_fallback() -> None:
    T, N = 420, 2
    bench_close = np.zeros(T)
    v = 100.0
    for t in range(T):
        v = v + 1.0 if t % 3 == 0 else v - 0.5
        bench_close[t] = v

    b_prev = np.concatenate([[np.nan], bench_close[:-1]])
    b_ret = np.full(T, np.nan)
    b_ret[1:] = bench_close[1:] / bench_close[:-1] - 1.0
    close = np.zeros((T, N))
    close[0] = 10.0
    for t in range(1, T):
        stock_r = 0.5 * b_ret[t] + 0.0003 * math.sin(t * 0.37) + 0.001
        close[t] = close[t - 1] * (1.0 + stock_r)

    ts = np.ones((T, N))
    inputs = FactorInputArrays(
        raw_open=close, raw_high=close, raw_low=close, raw_close=close, m_common=np.ones((T, N)),
        volume=np.full((T, N), 1000.0), amount_wan=np.full((T, N), 10.0),
        preclose_raw=np.vstack([close[:1], close[:-1]]), tradestatus=ts,
        bench_close=bench_close, bench_open=bench_close - 1.0,
        stock_codes=["600001", "000001"],
    )
    col = compute_factors(inputs, ["Alpha149"], 0, T).values["Alpha149"][:, 0]

    cond_series = np.where(bench_close < b_prev, 1.0, 0.0)
    cond_series[0] = np.nan
    pairs: list[tuple[float, float]] = []
    ever_non_nan = False
    for t in range(T):
        y_t = close[t, 0] / close[t - 1, 0] - 1.0 if t >= 1 else math.nan
        x_t = b_ret[t]
        if cond_series[t] == 1.0 and math.isfinite(y_t) and math.isfinite(x_t):
            pairs.append((y_t, x_t))
            if len(pairs) > 252:
                pairs = pairs[-252:]
        if len(pairs) < 126:
            exp = math.nan
        else:
            ys = [p[0] for p in pairs]
            xs = [p[1] for p in pairs]
            mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
            sxx = sum((x - mx) ** 2 for x in xs)
            sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
            exp = sxy / sxx if sxx > 0.0 else math.nan
        if math.isfinite(exp):
            ever_non_nan = True
        elif ever_non_nan:
            raise AssertionError(f"t={t} 满 126 后样本计数回落到 NaN")
        if math.isnan(exp):
            assert math.isnan(col[t])
        else:
            assert col[t] == pytest.approx(exp, abs=1e-9)


def test_compute_factors_subinterval_and_universe_rank_consistency() -> None:
    T, N = 45, 35
    x = np.arange(1, T + 1, dtype=float)[:, None] * np.ones((1, N)) + np.arange(N)[None, :] * 0.07
    ts = np.ones((T, N))
    ts[:, 0] = 0.0
    is_st = np.zeros((T, N), dtype=bool)
    is_st[:, 1] = True
    inputs = FactorInputArrays(
        raw_open=x - 0.1, raw_high=x + 0.3, raw_low=x - 0.3, raw_close=x, m_common=np.ones_like(x),
        volume=np.full_like(x, 1000.0), amount_wan=np.full_like(x, 10.0),
        preclose_raw=np.vstack([x[:1], x[:-1]]), tradestatus=ts, is_st=is_st,
        stock_codes=[f"60{str(i).zfill(4)}" for i in range(N)],
    )
    ids = ["Alpha34", "Alpha2", "Alpha190"]
    full = compute_factors(inputs, ids, 0, T)
    part = compute_factors(inputs, ids, 15, T)
    for fid in full.factor_ids:
        assert np.array_equal(part.values[fid], full.values[fid][15:], equal_nan=True), fid

    # 非 Universe 股票即使输入价格非 NaN 也被 Universe 掩码置 NaN，且不进 RANK 分母
    custom_x = np.arange(1, N + 1, dtype=float)[None, :] * np.ones((T, 1)) + np.arange(N)[None, :] * 0.001
    custom_x[:, 0] = 1000.0
    custom_x[:, 1] = 900.0
    u = inputs_universe_of(inputs)
    eng = FactorEngine({"XVAL": custom_x}, universe_mask=u)
    r = eng.evaluate_expression("RANK(XVAL)")
    # 35 只排除 2 只 -> N_valid=33：最小值（原第 3 只）名次 1/33，最大值（最后一只）名次 1.0
    assert r[2, 2] == pytest.approx(1.0 / 33.0)
    assert r[2, N - 1] == pytest.approx(1.0)
    assert math.isnan(r[2, 0]) and math.isnan(r[2, 1])

    with pytest.raises(ValueError):
        compute_factors(inputs, ["Alpha34"], 20, 20)


def inputs_universe_of(inputs: FactorInputArrays) -> np.ndarray:
    return universe.compute_universe_mask(
        inputs.stock_codes, is_st=inputs.is_st, tradestatus=inputs.tradestatus, volume=inputs.volume,
        listed_mask=np.isfinite(inputs.raw_close),
    ).mask
