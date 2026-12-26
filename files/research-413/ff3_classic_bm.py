"""Local Fama-French 3 factor builder implementing #404 ff3_classic_bm_v1 (offline pure functions).

All monetary market caps in 万元; returns and RF in decimal daily returns.
Strict non-Holdout: all date inputs < 2022-01-04 asserted by caller/guards.
"""
from __future__ import annotations

import bisect
from typing import Any

import numpy as np

NAN = np.nan
GROUPS = ("SL", "SM", "SH", "BL", "BMP", "BH")  # BMP = BM portfolio (avoid name clash with book-to-market)


def rf_series_from_curve(
    dates: list[str],
    curve_points: list[tuple[str, float]],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """RF_t per #404: curve on latest published trading day <= t-1; if that day has no curve,
    carry previous RF via LOCF at most 5 market trading days, else RF_t=0 and rf_fallback_zero_t=True.

    Returns (rf_decimal[T], rf_fallback_zero[T] bool, rf_locf_used[T] bool).
    """
    cmap_iso: dict[str, float] = {}
    for d, v in curve_points:
        iso = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        cmap_iso[iso] = float(v)
    cdates_iso = sorted(cmap_iso)
    rf = np.zeros(len(dates), dtype=np.float64)
    fzero = np.zeros(len(dates), dtype=bool)
    locf_used = np.zeros(len(dates), dtype=bool)
    last_valid_rf: float | None = None
    missing_streak_td = 0

    for i, d in enumerate(dates):
        iso = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        if i == 0:
            j = bisect.bisect_left(cdates_iso, iso) - 1
            found_val = cmap_iso[cdates_iso[j]] if j >= 0 else None
        else:
            prev_iso = f"{dates[i-1][:4]}-{dates[i-1][4:6]}-{dates[i-1][6:]}"
            found_val = cmap_iso.get(prev_iso)
        if found_val is not None:
            last_valid_rf = float(found_val) / 100.0 / 365.0
            missing_streak_td = 0
            rf[i] = last_valid_rf
        else:
            missing_streak_td += 1
            if last_valid_rf is not None and missing_streak_td <= 5:
                rf[i] = last_valid_rf
                locf_used[i] = True
            else:
                rf[i] = 0.0
                fzero[i] = True
    return rf, fzero, locf_used


def classify_6_groups(me: np.ndarray, bm: np.ndarray) -> dict[str, np.ndarray]:
    """me, bm: 1D arrays of pool members (finite, me>0). Returns boolean masks per group."""
    med = float(np.median(me))
    p30, p70 = [float(x) for x in np.quantile(bm, [0.3, 0.7], method="linear")]
    s_mask = me <= med
    b_mask = me > med
    l_mask = bm <= p30
    m_mask = (bm > p30) & (bm <= p70)
    h_mask = bm > p70
    return {
        "SL": s_mask & l_mask, "SM": s_mask & m_mask, "SH": s_mask & h_mask,
        "BL": b_mask & l_mask, "BMP": b_mask & m_mask, "BH": b_mask & h_mask,
    }


def build_ff3(
    dates: list[str],
    codes: list[str],
    *,
    close_raw: np.ndarray,
    preclose_raw: np.ndarray,
    tradestatus: np.ndarray,
    is_st: np.ndarray,
    total_mv: np.ndarray,
    be_lookup: dict[str, list[tuple[str, float | None]]],
    list_dates: dict[str, str],
    delist_dates: dict[str, str],
    rf_curve_points: list[tuple[str, float]],
    series_start: str = "20100701",
) -> dict[str, Any]:
    """Construct FF3 MKT/SMB/HML per #404 ff3_classic_bm_v1.

    - dates: yyyymmdd sorted trading days (must be < 2022-01-04).
    - close_raw/preclose_raw: (T, N) raw prices (NaN when no row). r = close/preclose-1 on trading rows
      with preclose>0; r=0 on tradestatus==0 (suspended); NaN where stock not yet listed / no price basis.
    - total_mv: (T, N) 万元 from Tushare daily_basic (NaN on suspended/no-row days).
      Formation filter on F_y uses EXACT daily_basic row at F_y (no ffill); R_mkt and group drift weights
      carry last known total_mv across suspension days (market cap unchanged while r=0).
    - be_lookup: ts_code -> list of (f_ann_date yyyymmdd, be_common_wan or None) for end_date='{y-1}1231'
      selected by caller per FY period (or store per end_date -> caller passes be_by_fy[(y, ts_code)]).
    """
    T, N = close_raw.shape
    assert len(dates) == T and len(codes) == N
    for d in dates:
        assert int(d) < 20220104, f"Holdout date {d}"

    # Formation dates F_y = last trading day of June for years covered
    years = sorted({d[:4] for d in dates})
    F_by_y: dict[int, str] = {}
    for y in years:
        jun = [d for d in dates if d.startswith(f"{y}06")]
        if jun:
            F_by_y[int(y)] = jun[-1]
    f_dates_sorted = sorted(F_by_y.values())

    # Raw daily returns r: trading row with close & preclose -> close/preclose - 1; suspended -> 0; else NaN
    with np.errstate(all="ignore"):
        r = np.where((tradestatus == 1) & np.isfinite(close_raw) & np.isfinite(preclose_raw) & (preclose_raw > 0),
                     close_raw / np.where(preclose_raw > 0, preclose_raw, 1.0) - 1.0, NAN)
    r = np.where(tradestatus == 0, 0.0, r)

    # total_mv forward carry for weights (not for formation pool filter)
    mv_carry = np.full_like(total_mv, NAN)
    last_mv = np.full(N, NAN)
    for t in range(T):
        v = total_mv[t]
        ok = np.isfinite(v) & (v > 0)
        last_mv = np.where(ok, v, last_mv)
        mv_carry[t] = last_mv

    # RF series (curve dates formatted yyyymmdd)
    rf, rf_fzero, rf_locf = rf_series_from_curve(dates, rf_curve_points)

    # Build formation portfolios for each F_y where year >= first needed (series_start)
    formations: dict[int, dict[str, Any]] = {}
    for y, fy in F_by_y.items():
        if f"{fy}" < series_start[:4] + "0601":
            # Still need prior year's formation for early series days; handled by range below
            pass
        t_fy = dates.index(fy)
        # Pool membership: in-market on F_y via list/delist metadata + raw presence, is_st==0, tradestatus==1, ME(F_y)>0
        in_market = np.zeros(N, dtype=bool)
        for i, c in enumerate(codes):
            ld = list_dates.get(c, "")
            dd = delist_dates.get(c, "")
            c6 = c[:6]
            # Match raw ts_code format in list_dates (passed by caller in same code space)
            ld = list_dates.get(c, ld)
            dd = delist_dates.get(c, dd)
            in_market[i] = (bool(ld) and ld <= fy and (not dd or dd > fy))
        # BE lookup per end_date '{y-1}1231': caller passes be_lookup keyed by f"{end_period}|{ts_code}" -> list of (f_ann_date, be_wan)
        target_period = f"{y - 1}1231"
        be_vals = np.full(N, NAN)
        for i, c in enumerate(codes):
            rows = be_lookup.get(f"{target_period}|{c}", [])
            vis = [(fa, be) for fa, be in rows if fa <= fy and be is not None]
            if vis:
                max_fa = max(fa for fa, _ in vis)
                same = [be for fa, be in vis if fa == max_fa]
                be_vals[i] = same[0]
        me_fy = total_mv[t_fy]
        elig = (
            in_market & (is_st[t_fy] == 0) & (tradestatus[t_fy] == 1)
            & np.isfinite(me_fy) & (me_fy > 0) & np.isfinite(be_vals)
        )
        idx = np.flatnonzero(elig)
        me_sub = me_fy[idx]
        bm_sub = be_vals[idx] / me_fy[idx]
        groups_mask = classify_6_groups(me_sub, bm_sub) if len(idx) > 0 else {g: np.array([], dtype=bool) for g in GROUPS}
        # Group weights initialized on ME(F_y) normalized within group over selected member indices
        gw = np.zeros((len(GROUPS), N), dtype=np.float64)
        counts = {}
        for gi, g in enumerate(GROUPS):
            sub_mask = groups_mask[g]
            cols = idx[sub_mask]
            counts[g] = int(len(cols))
            if len(cols):
                w = me_fy[cols].astype(np.float64)
                w /= w.sum()
                gw[gi, cols] = w
        formations[y] = {
            "F_y": fy, "t_fy": t_fy, "gw_init": gw, "member_counts": counts,
            "pool_elig_n": int(elig.sum()),
            "in_market_total_n": int(in_market.sum()),
            "be_missing_or_nonfinite_excluded_n": int((in_market & (is_st[t_fy] == 0) & (tradestatus[t_fy] == 1) & np.isfinite(me_fy) & (me_fy > 0) & ~np.isfinite(be_vals)).sum()),
        }

    # Active formation for each date s: largest y such that F_y < s
    group_rets = {g: np.full(T, NAN, dtype=np.float64) for g in GROUPS}
    active_y_arr: list[int | None] = []
    # Maintain drifting weights per active formation year: compute sequentially
    # Track per-year current weights lazily as portfolio becomes active
    drift_w: dict[int, np.ndarray] = {}
    delist_removed_total = 0

    for t, d in enumerate(dates):
        elig_ys = [y for y in F_by_y if F_by_y[y] < d]
        y_active = max(elig_ys) if elig_ys else None
        active_y_arr.append(y_active)
        if y_active is None:
            continue
        info = formations[y_active]
        # Determine current weights entering day t
        if y_active not in drift_w:
            # First day of this formation's active window: use gw_init directly for today's R (weights from F_y)
            gw_in = info["gw_init"].copy()
        else:
            gw_in = drift_w[y_active]
        # Compute r for stocks in group: r=0 on suspended; for non-suspended r finite from r[t]; stocks no longer in market drop
        gw_out = np.zeros_like(gw_in)
        R_p = np.zeros(len(GROUPS), dtype=np.float64)
        any_group_valid = True
        for gi, g in enumerate(GROUPS):
            w = gw_in[gi]
            # A stock still eligible to remain in group: listed and not past delist_date (or has raw presence recently)
            present_today = (np.isfinite(close_raw[t]) | (tradestatus[t] == 0))
            # If tradestatus row exists in raw (including suspended rows), stock is still listed/tradable-or-suspended.
            # Treat NaN close & tradestatus!=0 as out-of-market (delisted / not yet listed)
            keep = w > 0
            # Weight on stocks whose return is NaN and not suspended -> drop weight and redistribute
            r_t = r[t]
            drop_mask = keep & np.isnan(r_t)
            delist_removed_total += int(drop_mask.sum())
            w_kept = np.where(keep & ~drop_mask, w, 0.0)
            r_clean = np.where(np.isfinite(r_t), r_t, 0.0)
            r_g = float(np.dot(w_kept, r_clean) / w_kept.sum()) if w_kept.sum() > 0 else NAN
            R_p[gi] = r_g
            w_end = w_kept * (1.0 + np.where(np.isfinite(r_t), r_t, 0.0))
            s_end = w_end.sum()
            if s_end > 0:
                w_end /= s_end
            gw_out[gi] = w_end
        drift_w[y_active] = gw_out
        for gi, g in enumerate(GROUPS):
            group_rets[g][t] = R_p[gi]

    # SMB / HML
    smb = (group_rets["SL"] + group_rets["SM"] + group_rets["SH"]) / 3.0 - (group_rets["BL"] + group_rets["BMP"] + group_rets["BH"]) / 3.0
    hml = (group_rets["SH"] + group_rets["BH"]) / 2.0 - (group_rets["SL"] + group_rets["BL"]) / 2.0

    # AllA market return R_mkt weighted by previous trading day total_mv (ME_{i,t-1})
    r_mkt = np.full(T, NAN, dtype=np.float64)
    for t in range(1, T):
        me_prev = mv_carry[t - 1]
        r_t = r[t]
        ok = np.isfinite(me_prev) & (me_prev > 0) & np.isfinite(r_t)
        if ok.any():
            r_mkt[t] = float(np.dot(me_prev[ok], r_t[ok]) / me_prev[ok].sum())
    mkt = r_mkt - rf

    mask_out = np.array([d >= series_start for d in dates])
    return {
        "dates": list(dates),
        "mask_series_start": mask_out,
        "MKT": np.where(mask_out, mkt, NAN),
        "SMB": np.where(mask_out, smb, NAN),
        "HML": np.where(mask_out, hml, NAN),
        "R_mkt": np.where(mask_out, r_mkt, NAN),
        "RF": np.where(mask_out, rf, NAN),
        "rf_fallback_zero_t": rf_fzero,
        "rf_locf_used": rf_locf,
        "formations": formations,
        "delist_weight_removals_count": delist_removed_total,
        "ff_spec_version": "ff3_classic_bm_v1",
    }
