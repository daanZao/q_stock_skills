"""Offline golden tests for ff3_classic_bm (pure synthetic + local read-only PG calendar)."""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ff3_classic_bm import build_ff3, classify_6_groups, rf_series_from_curve  # noqa: E402


def run():
    me = np.array([10., 20., 30., 40., 50., 60., 70., 80., 90., 100.])
    bm = np.arange(1., 11.)
    g = classify_6_groups(me, bm)
    assign_sum = sum(v.astype(int) for v in g.values())
    assert np.all(assign_sum == 1)
    assert np.array_equal(g["SL"], (me <= 55.0) & (bm <= 3.7)) and int(g["SL"].sum()) == 3

    dates = ['2021010' + str(i) for i in range(1, 10)]
    curve = [(dates[0], 3.0), (dates[1], 3.65)]
    rf, fz, lf = rf_series_from_curve(dates, curve)
    assert np.isclose(rf[1], 0.03 / 365) and np.isclose(rf[2], 0.0365 / 365)
    assert lf[3] and lf[7] and not fz[7]
    assert fz[8] and rf[8] == 0.0 and not lf[8]

    import psycopg2
    conn = psycopg2.connect('postgresql://localhost/qstock_prod')
    conn.set_session(readonly=True)
    cur = conn.cursor()
    cur.execute("SELECT trade_date FROM index_daily WHERE index_code='000905' AND trade_date BETWEEN '20100601' AND '20110729' ORDER BY 1")
    dts = [r[0] for r in cur.fetchall()]
    conn.close()
    N = 20
    codes = [f'{600000 + i}.SH' for i in range(N)]
    T = len(dts)
    preclose = np.ones((T, N)) * 10.0
    close = np.ones((T, N)) * 10.0
    rng = np.random.default_rng(1)
    rets = rng.normal(0, 0.01, size=(T, N))
    for t in range(T):
        if t > 0:
            preclose[t] = close[t - 1]
        close[t] = preclose[t] * (1 + rets[t])
    ts_status = np.ones((T, N))
    st = np.zeros((T, N))
    me = np.tile(np.linspace(10, 200, N)[None, :], (T, 1)) * 10000.0
    me = me * (close / 10.0)
    ld = {c: '20050101' for c in codes}
    be = {}
    for y in (2009, 2010):
        for i, c in enumerate(codes):
            be[f'{y}1231|{c}'] = [(f'{y + 1}0401', (i + 1) * 2000.0)]
    # rf curve on all dts dates
    curve_all = [(d, 3.0) for d in dts]
    out = build_ff3(dts, codes, close_raw=close, preclose_raw=preclose, tradestatus=ts_status, is_st=st, total_mv=me, be_lookup=be, list_dates=ld, delist_dates={}, rf_curve_points=curve_all, series_start='20100701')
    m = out['mask_series_start']
    assert np.isfinite(out['MKT'][m]).all() and np.isfinite(out['SMB'][m]).all() and np.isfinite(out['HML'][m]).all()
    f10 = out['formations'][2010]
    # Check active formation mapping: F_y itself belongs to old formation (not in F_y lists if first year) -> verify on F_2011
    assert f10['F_y'] < out['formations'][2011]['F_y']
    print('FF3 GOLDEN TESTS PASSED', {'F2010': f10['F_y'], 'F2011': out['formations'][2011]['F_y'], 'counts_2010': f10['member_counts']})


if __name__ == '__main__':
    run()
