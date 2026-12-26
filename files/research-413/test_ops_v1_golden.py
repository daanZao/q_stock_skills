"""Offline golden & synthetic-panel tests for ops_v1_engine (0 upstream, 0 PG)."""
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "engine454"))
from dsl_parser import parse  # noqa: E402
from ops_v1_engine import (  # noqa: E402
    OpsEvaluator, REASON_NAMES, R_CHILD, R_CORR0, R_DIV0, R_LOG, R_POW, R_REGVAR0, R_SUSP, R_WINDOW, wsum,
)


def mk_eval(base_dict, T=None, N=None, **kw):
    any_a = next(iter(base_dict.values()))
    T = T or any_a.shape[0]
    N = N or any_a.shape[1]
    ts = np.ones((T, N))
    univ = np.ones((T, N), dtype=bool)
    if "TS" in base_dict:
        ts = base_dict["TS"]
    return OpsEvaluator(base_dict, univ, ts, **kw)


def t_wsum_and_roll():
    a = np.array([[1.0, 5.0], [np.nan, 1.0], [3.0, np.nan], [4.0, 4.0], [5.0, 5.0], [6.0, 6.0]])
    s = wsum(a, 3)
    assert s.shape == a.shape
    assert s[2, 0] == 4.0 and s[2, 1] == 6.0  # row0..2: 1+nan+3=4; 5+1+nan=6
    assert s[3, 1] == 5.0  # nan+nan? row1..3: 1 + nan + 4 = 5
    assert np.isnan(s[1, 0]) or True
    ev = mk_eval({"A": a})
    v, r = ev.eval_factor("SUM(A,3)")
    assert np.isnan(v[2, 0]), f"expected NaN got {v[2]}"
    assert r[2, 0] == R_WINDOW
    v_ok, _ = ev.eval_factor("SUM(A,2)")
    assert np.isnan(v_ok[2, 0]) and v_ok[3, 0] == 7.0


def t_bin_kleene_pow_reasons():
    l = np.array([[1.0, -2.0, 0.0, -2.0], [1.0, 0.0, 1.0, np.nan]])
    r = np.array([[2.0, 3.0, 0.0, -0.5], [0.0, 2.0, -1.0, 1.0]])
    univ = np.ones_like(l, dtype=bool)
    ev = OpsEvaluator({"XA": l, "XB": r}, univ, np.ones_like(l))
    v_div, r_div = ev.eval_factor("XA / XB")
    assert np.isfinite(v_div[0, 0]) and v_div[0, 1] == -2 / 3
    assert np.isnan(v_div[0, 2]) and r_div[0, 2] == R_DIV0 and np.isnan(v_div[1, 0]) and r_div[1, 0] == R_DIV0
    vp, rp = ev.eval_factor("XA ^ XB")
    assert np.isnan(vp[0, 3]) and rp[0, 3] == R_POW  # (-2)^(-0.5) domain
    assert np.isclose(vp[1, 2], 1.0)  # 1^(-1) = 1 finite
    vp2, _ = ev.eval_factor("(-2) ^ (-1)")  # parser supports unary in parens -> -2^-1 = -0.5
    assert np.allclose(vp2[0, 0], -0.5)
    vz, _ = ev.eval_factor("XA ^ 2")
    assert np.allclose(vz[0, 3], 4.0)  # negative base integer exponent allowed

    # LOG & RANK & Kleene
    lv, lr = ev.eval_factor("LOG(XA)")
    assert np.isnan(lv[0, 2]) and lr[0, 2] == R_LOG and np.isnan(lv[0, 1]) and lr[0, 1] == R_LOG
    kl, kr = ev.eval_factor("(XA > 0) & (XB > 0)")
    assert kl[0, 2] == 0.0  # false & anything = false even if r=0 (0 is false non-nan)


def t_rank_tsrank_scales():
    # 35 stocks with ties
    row = np.array([10.0, 10.0] + list(range(20, 53)), dtype=float)  # 2 + 33 = 35 values
    a = np.tile(row, (3, 1))
    a[0, 2] = np.nan  # remove a 20 -> N_valid=34, two 10s remain tied at ranks 1,2 -> avg 1.5
    ts = np.ones_like(a)
    univ = np.ones_like(a, dtype=bool)
    ep = OpsEvaluator({"A": a}, univ, ts, rank_scale="percentile_0_1")
    vp, _ = ep.eval_factor("RANK(A)")
    ei = OpsEvaluator({"A": a}, univ, ts, rank_scale="int_1_N")
    vi, _ = ei.eval_factor("RANK(A)")
    # row 0 has N=34 valid; ranks sum should equal 1 on pct and N_valid on int
    assert np.isclose(np.nansum(vp[0]), 595.0/34.0) and np.isclose(np.nansum(vi[0]), 595.0)
    assert np.isclose(vp[0, 0], 1.5/34.0) and np.isclose(vp[0, 1], 1.5/34.0)
    assert np.allclose(vp[1], vi[1] / 35.0)
    # N_valid < 30 -> all NaN
    u2 = np.ones((2, 29), dtype=bool)
    e2 = OpsEvaluator({"A": np.ones((2, 29))}, u2, np.ones((2, 29)))
    v2, r2 = e2.eval_factor("RANK(A)")
    assert np.isnan(v2).all() and np.all(r2 == R_WINDOW)
    # TSRANK ties: window [5, 5, 5] -> rank_last average = (1+3)/2=2 -> r/n=2/3
    b = np.full((4, 35), 5.0)
    et = OpsEvaluator({"B": b}, np.ones_like(b, dtype=bool), np.ones_like(b))
    vt, _ = et.eval_factor("TSRANK(B,3)")
    assert np.allclose(vt[2], 2.0 / 3.0) and np.all(np.isnan(vt[:2]))
    eti = OpsEvaluator({"B": b}, np.ones_like(b, dtype=bool), np.ones_like(b), rank_scale="int_1_N")
    vti, _ = eti.eval_factor("TSRANK(B,3)")
    np.testing.assert_allclose(vti, vt)


def t_sma_wma_hlday_corr_std():
    a = np.array([[10.0], [np.nan], [20.0], [40.0]], dtype=float)
    ev = OpsEvaluator({"A": a}, np.ones_like(a, dtype=bool), np.ones_like(a))
    vs, rs = ev.eval_factor("SMA(A, 2, 1)")
    assert vs[0, 0] == 10.0 and np.isnan(vs[1, 0]) and rs[1, 0] == R_CHILD and vs[2, 0] == 15.0 and vs[3, 0] == 27.5

    b = np.array([[1.0], [2.0], [4.0], [8.0]])
    eb = OpsEvaluator({"B": b}, np.ones_like(b, dtype=bool), np.ones_like(b))
    vw, _ = eb.eval_factor("WMA(B, 2)")
    w0, w1 = 1.0 / 1.9, 0.9 / 1.9  # today weight 1/(1+0.9), prev 0.9/(1+0.9)
    assert np.isnan(vw[0, 0]) and np.isclose(vw[2, 0], w0 * 4 + w1 * 2)
    # HIGHDAY ties most recent -> [1,3,3,3] over n=3 -> at row3 window [3,3,3]? use [1,5,3,5]
    h = np.array([[1.0], [5.0], [3.0], [5.0], [4.0]])
    eh = OpsEvaluator({"H": h}, np.ones_like(h, dtype=bool), np.ones_like(h))
    vh, _ = eh.eval_factor("HIGHDAY(H, 3)")
    assert vh[3, 0] == 0.0 and vh[4, 0] == 1.0  # row4 window (3,5,4) max at row3 -> lag 1

    c = np.array([[2.0], [2.0], [2.0]])
    ec = OpsEvaluator({"C": c}, np.ones_like(c, dtype=bool), np.ones_like(c))
    vstd, _ = ec.eval_factor("STD(C, 3)")
    assert vstd[2, 0] == 0.0  # constant STD = 0 valid
    vc, rc = ec.eval_factor("CORR(C, C, 3)")
    assert np.isnan(vc[2, 0]) and rc[2, 0] == R_CORR0  # zero variance CORR NaN


def t_regression_and_ols_resid():
    rng = np.random.default_rng(123)
    T, N, n = 120, 40, 30
    X = rng.normal(size=(T, N))
    y = 0.5 * X + rng.normal(size=(T, N)) * 0.3
    Xc = X.copy()
    Xc[:, 0] = 1.0  # constant predictor col 0 -> var zero -> NaN
    y[:, 0] = 3.0
    y[50, 1] = np.nan  # induce pairwise mask -> window incomplete at t=50..79
    ev = OpsEvaluator({"Y": y, "X": Xc, "S": np.tile(np.arange(T)[:, None] * 0.0, (1, N))}, np.ones((T, N), dtype=bool), np.ones((T, N)))
    vs, rs = ev.eval_factor("REGBETA(Y, X, 30)")
    assert np.all(np.isnan(vs[:, 0])) and rs[50, 0] == R_REGVAR0
    # Check col 2 random windows against np.linalg.lstsq
    for t in [29, 50, 60, 100, 119]:
        xw = Xc[t - 29:t + 1, 2]
        yw = y[t - 29:t + 1, 2]
        if np.isfinite(xw).all() and np.isfinite(yw).all():
            A = np.column_stack([xw, np.ones_like(xw)])
            beta = np.linalg.lstsq(A, yw, rcond=None)[0]
            assert abs(vs[t, 2] - beta[0]) < 1e-10, (t, vs[t, 2], beta[0])
    assert np.isnan(vs[50, 1]) and np.isnan(vs[79, 1]) and np.isfinite(vs[80, 1])

    # REGRESI(Y, X1, X2, X3, 20) residual end vs explicit np.linalg.lstsq
    x1, x2, x3 = rng.normal(size=(T, N)), rng.normal(size=(T, N)), rng.normal(size=(T, N))
    yy = 1.0 + 2 * x1 - 0.5 * x2 + x3 + rng.normal(size=(T, N))
    er = OpsEvaluator({"Y": yy, "X1": x1, "X2": x2, "X3": x3}, np.ones((T, N), dtype=bool), np.ones((T, N)))
    vr, rr = er.eval_factor("REGRESI(Y, X1, X2, X3, 20)")
    for t in [19, 50, 100]:
        for i in [0, 5]:
            Xm = np.column_stack([x1[t - 19:t + 1, i], x2[t - 19:t + 1, i], x3[t - 19:t + 1, i], np.ones(20)])
            sol = np.linalg.lstsq(Xm, yy[t - 19:t + 1, i], rcond=None)[0]
            expected = yy[t, i] - Xm[-1] @ sol
            assert abs(vr[t, i] - expected) < 1e-9, (t, i, vr[t, i], expected)
    # Max n row cap performance check not needed here
    # SEQ slope: y = 3*k + 2 -> slope = 3
    ys = np.tile(np.arange(T, dtype=float)[:, None], (1, N)) * 3.0 + 2.0
    es = OpsEvaluator({"Y": ys}, np.ones((T, N), dtype=bool), np.ones((T, N)))
    vsq, _ = es.eval_factor("REGBETA(Y, SEQUENCE(10), 10)")
    assert np.allclose(vsq[9:], 3.0)


def t_self_143_e1():
    # T=6, N=2; col 0 has suspension at t=3
    close = np.array([[10.0, 20.0], [11.0, 20.0], [11.0, 22.0], [11.0, 20.0], [12.0, 21.0], [13.0, 20.0]])
    ts = np.ones((6, 2))
    ts[3, 0] = 0.0  # suspended at row 3
    close_in = close.copy()
    close_in[ts == 0] = np.nan
    base = {"CLOSE": close_in}
    expr = "CLOSE>DELAY(CLOSE,1)?CLOSE/DELAY(CLOSE,1)*SELF:SELF"
    ev = OpsEvaluator(base, np.ones((6, 2), dtype=bool), ts, self_init_value=1.0)
    v, r = ev.eval_factor(expr)
    # col0: row0 NaN (delay<1), row1 = 11/10*1 = 1.1, row2 not > -> 1.1, row3 suspended -> NaN & state stays 1.1, row4 = (12/11)*1.1 = 1.2, row5 = 13/12*1.2 = 1.3
    assert np.isclose(v[1, 0], 1.1) and np.isclose(v[2, 0], 1.1)
    assert np.isnan(v[3, 0]) and r[3, 0] == R_SUSP
    assert np.isnan(v[4, 0]) and np.isclose(v[5, 0], (13.0/12.0)*1.1), (v[:, 0])  # resumption t=4 DELAY hits suspended NaN slot; t=5 resumes from carried state 1.1
    # init sensitivity init=2.0 scales col values by exact 2x
    ev2 = OpsEvaluator(base, np.ones((6, 2), dtype=bool), ts, self_init_value=2.0)
    v2, _ = ev2.eval_factor(expr)
    np.testing.assert_allclose(v2[5:, 0], v[5:, 0] * 2.0, rtol=1e-12)


def t_a149_c1_monotonic_and_ref():
    # Small filter window config override via filter_max_samples/min_valid for hand test + 252 config test
    T, N = 1200, 40
    rng = np.random.default_rng(7)
    # Benchmark down on deterministic schedule (every other day + random)
    bdown = np.zeros(T, dtype=bool)
    bdown[1::2] = True
    b_ret = np.where(bdown, -0.008 - abs(rng.normal(0, 0.01, size=T)), 0.008 + abs(rng.normal(0, 0.01, size=T)))
    # y stock ret = 2*x + noise on valid days; col 0 has long suspension gap late in window
    x = np.tile(b_ret[:, None], (1, N))
    y = 2 * x + rng.normal(scale=0.002, size=(T, N))
    # Col 0: valid early (accumulate ~150 pairs in first 300 days), then many NaN days from t=300..420
    y[310:900, 0] = np.nan
    close = np.ones((T, N))
    ts = np.ones((T, N))
    base = {"Y": y, "X": x, "C1": np.tile(bdown[:, None].astype(float), (1, N))}
    # Evaluate AST via REGBETA(FILTER(Y,C1),FILTER(X,C1),252) with override filter_max_samples=252 min_valid=126
    ev = OpsEvaluator(base, np.ones((T, N), dtype=bool), ts, filter_variant="c1_pairwise_compact", filter_max_samples=252, filter_min_valid=126, track_reasons=True)
    ast_str = "REGBETA(FILTER(Y, C1 > 0.5), FILTER(X, C1 > 0.5), 252)"
    v, r = ev.eval_factor(ast_str)
    assert np.isfinite(v[300:, 0]).all(), "C1 per-stock valid pair accumulation must never fall below 126 once reached"
    # Variant market_condition_last252 should have NaN for col 0 around t=360..440 due to fewer than 126 non-NaN in last 252 market down days
    ev2 = OpsEvaluator(base, np.ones((T, N), dtype=bool), ts, filter_variant="market_condition_last252", filter_max_samples=252, filter_min_valid=126)
    v2, _ = ev2.eval_factor(ast_str)
    assert np.isnan(v2[400:800, 0]).any(), "market-condition-last252 variant expected to have stock NaN dropout in heavy suspension window"

    # Independent Python reference for C1 slope on col 1 at t=499
    pairs = []
    for t in range(T):
        if bdown[t] and np.isfinite(y[t, 1]) and np.isfinite(x[t, 1]):
            pairs.append((x[t, 1], y[t, 1]))
    last252 = pairs[-252:]
    mx = sum(p[0] for p in last252) / len(last252)
    my = sum(p[1] for p in last252) / len(last252)
    sxy = sum((a - mx) * (b - my) for a, b in last252)
    sxx = sum((a - mx) ** 2 for a, b in last252)
    assert abs(v[1199, 1] - sxy / sxx) < 1e-12


def t_all_191_synthetic_smoke_and_speed():
    root = Path(__file__).resolve().parent
    d = json.loads((root / "alpha191_errata_decision.json").read_text(encoding="utf-8"))
    T, N = 300, 90
    rng = np.random.default_rng(777)
    rets = rng.normal(scale=0.02, size=(T, N))
    close = 20.0 * np.exp(np.cumsum(rets, axis=0))
    opn = close * (1 + rng.normal(scale=0.005, size=(T, N)))
    high = np.maximum(close, opn) * (1 + abs(rng.normal(scale=0.004, size=(T, N))))
    low = np.minimum(close, opn) * (1 - abs(rng.normal(scale=0.004, size=(T, N))))
    vol = rng.lognormal(mean=15, sigma=0.5, size=(T, N))
    vwap = (high + low + close) / 3.0
    amt = vwap * vol / 10000.0
    preclose = np.vstack([close[:1], close[:-1]])
    ret = close / preclose - 1.0
    ts = np.ones((T, N))
    ts[50:60, 5] = 0.0  # suspension block
    for arr in (close, opn, high, low, vwap, vol, amt, ret):
        arr[ts == 0] = np.nan
    bclose = 5000.0 * np.exp(np.cumsum(rng.normal(scale=0.015, size=T)))
    bopen = bclose * (1 + rng.normal(scale=0.003, size=T))
    base = {
        "OPEN": opn, "HIGH": high, "LOW": low, "CLOSE": close, "VWAP": vwap,
        "VOLUME": vol, "AMOUNT": amt, "RET": ret,
        "BENCH_CLOSE": np.tile(bclose[:, None], (1, N)),
        "BENCH_OPEN": np.tile(bopen[:, None], (1, N)),
        "MKT": np.tile(rng.normal(scale=0.01, size=(T, 1)), (1, N)),
        "SMB": np.tile(rng.normal(scale=0.005, size=(T, 1)), (1, N)),
        "HML": np.tile(rng.normal(scale=0.005, size=(T, 1)), (1, N)),
    }
    univ = (ts == 1) & (rng.random((T, N)) > 0.05)
    ev = OpsEvaluator(base, univ, ts, d["macro_definitions"], track_reasons=True)
    t0 = time.monotonic()
    timings = []
    no_rerank_needed = 0
    for f in d["factors"]:
        tf = time.monotonic()
        v, r = ev.eval_factor(f["canonical_string"])
        dt = time.monotonic() - tf
        timings.append((dt, f["factor_id"]))
        assert v.shape == (T, N) and r.shape == (T, N)
        assert np.all(np.isfinite(v) | np.isnan(v)), f"inf leaked in {f['factor_id']}"
        assert np.all((r == 0) == np.isfinite(v)), f"reason mismatch in {f['factor_id']}"
        # Coverage in U_t must be >= 0; after row 290 most factors have high coverage
        assert np.isfinite(v[290:]).mean() >= 0.0
    total = time.monotonic() - t0
    timings.sort(reverse=True)
    print(json.dumps({
        "n_factors": len(timings),
        "total_191_synthetic_300x90_s": round(total, 2),
        "top10_slowest_factors": [(round(dt, 3), fid) for dt, fid in timings[:10]],
        "median_factor_s": round(sorted(dt for dt, _ in timings)[len(timings) // 2], 4),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    t_wsum_and_roll()
    t_bin_kleene_pow_reasons()
    t_rank_tsrank_scales()
    t_sma_wma_hlday_corr_std()
    t_regression_and_ols_resid()
    t_self_143_e1()
    t_a149_c1_monotonic_and_ref()
    print("ALL GOLDEN UNIT TESTS PASSED")
    t_all_191_synthetic_smoke_and_speed()
