"""Cross-sectional industry neutralization and IC/factor-return helpers (FWL exact for X_ind).

For one-hot industry matrix X_ind (39 columns, no intercept), OLS projection of y onto X_ind
restricted to cross-section S is EXACTLY within-industry demeaning on S. Verified against
np.linalg.lstsq in unit tests. No X_style (user chose X_industry 39 cols for #413).
"""
from __future__ import annotations

import numpy as np

INDUSTRY_COLUMNS = [
    "110000", "210000", "220000", "230000", "240000", "250000", "260000", "270000",
    "280000", "310000", "320000", "330000", "340000", "350000", "360000", "370000",
    "410000", "420000", "430000", "440000", "450000", "460000", "470000", "480000",
    "490000", "510000", "610000", "620000", "630000", "640000", "650000", "710000",
    "720000", "730000", "740000", "750000", "760000", "770000", "UNKNOWN",
]
assert len(INDUSTRY_COLUMNS) == 39 and len(set(INDUSTRY_COLUMNS)) == 39
IND_COL_TO_INDEX = {c: i for i, c in enumerate(INDUSTRY_COLUMNS)}


def build_industry_index_matrix(sw_rows: list[dict], dates_ymd: list[str], codes6: list[str]) -> np.ndarray:
    """Per (date t, stock code6) industry group index 0..38 (index 38 = UNKNOWN) per #404/#400.

    Rule: source_system=='sw', effective_date <= t (ISO or yyyymmdd normalized), pick latest
    effective_date, tie-break board_code DESC. level1 = left(board_code,2)+'0000', with explicit
    mapping '801890' -> '640000' (#400 §3) before deriving level1. Fail fast on unknown level1 code.
    """
    col_to_ind_idx = {c: i for i, c in enumerate(INDUSTRY_COLUMNS[:-1])}
    # Build per code6 sorted list of (effective_yyyymmdd, board_code) sorted by effective desc, board desc
    hist: dict[str, list[tuple[str, str]]] = {}
    for r in sw_rows:
        if r.get("source_system") != "sw":
            continue
        c6 = str(r["stock_code"])[-6:]
        eff_raw = str(r.get("effective_date") or "")
        eff = "".join(ch for ch in eff_raw if ch.isdigit())[:8]
        bc = str(r.get("board_code") or "")
        if not eff or not bc:
            continue
        hist.setdefault(c6, []).append((eff, bc))
    for c6 in hist:
        # Sort by (effective asc, board_code asc) then lookup with bisect on effective for latest, tie max board
        hist[c6].sort(key=lambda x: (x[0], x[1]))

    T, N = len(dates_ymd), len(codes6)
    out = np.full((T, N), 38, dtype=np.int16)  # default UNKNOWN
    for j, c6 in enumerate(codes6):
        rows = hist.get(c6)
        if not rows:
            continue
        effs = [e for e, _ in rows]
        import bisect
        for t, d in enumerate(dates_ymd):
            pos = bisect.bisect_right(effs, d) - 1
            if pos < 0:
                continue  # no effective_date <= t -> UNKNOWN
            eff_t = rows[pos][0]
            # Collect all rows with same effective_date == eff_t and take max board_code DESC
            same_boards = [bc for e, bc in rows if e == eff_t]
            bc = max(same_boards)
            if bc.startswith("801890"):
                bc_for_level = "640000"
            else:
                bc_for_level = bc[:2] + "0000"
            idx = col_to_ind_idx.get(bc_for_level)
            if idx is None:
                raise ValueError(f"unknown level1 code {bc_for_level} derived from board_code {bc} for {c6} on {d} (fail fast per #404)")
            out[t, j] = idx
    return out


def group_means(x: np.ndarray, gids: np.ndarray, valid: np.ndarray, n_groups: int = 39) -> tuple[np.ndarray, np.ndarray]:
    """Compute per-group count and mean over valid mask. Returns (counts[N], means[N] broadcast per element)."""
    g_sel = gids[valid]
    x_sel = x[valid]
    cnts = np.bincount(g_sel, minlength=n_groups).astype(np.float64)
    sums = np.bincount(g_sel, weights=x_sel, minlength=n_groups)
    gmeans = sums / np.maximum(cnts, 1.0)
    out_m = np.full(x.shape, np.nan, dtype=np.float64)
    out_m[valid] = gmeans[g_sel]
    return cnts, out_m


def industry_demean(x: np.ndarray, gids: np.ndarray, mask: np.ndarray, n_groups: int = 39) -> np.ndarray:
    """Residual u of x on X_industry restricted to rows where mask is True (NaN elsewhere)."""
    valid = mask & np.isfinite(x)
    _, gm = group_means(x, gids, valid, n_groups)
    u = np.full(x.shape, np.nan, dtype=np.float64)
    u[valid] = x[valid] - gm[valid]
    return u


def residual_zscore(x: np.ndarray, gids: np.ndarray, base_univ: np.ndarray, std_floor: float = 1e-12) -> tuple[np.ndarray, np.ndarray]:
    """u_z = u / std_cs(u, ddof=1) computed on S = {i in base_univ: x_i finite}; std < floor -> all NaN.

    Returns (u_z_on_S, S_mask).
    """
    S = base_univ & np.isfinite(x)
    u = industry_demean(x, gids, base_univ)
    u_s = u[S]
    out = np.full(x.shape, np.nan, dtype=np.float64)
    if u_s.size >= 2:
        std = float(np.std(u_s, ddof=1))
        if std >= std_floor and np.isfinite(std):
            out[S] = u_s / std
    return out, S


def ic_and_factor_return_on_S(x_vec: np.ndarray, r_vec: np.ndarray, gids_vec: np.ndarray, scale_u: bool = True) -> tuple[float | None, float | None]:
    """Given aligned arrays already restricted to common S_eval (no NaNs), compute industry-neutral IC & f_k.

    Re-demean x and r within industry on S_eval (ensures exact FWL on S_eval even when r drops some stocks).
    f_k uses standardized u_z (scale_u=True -> per-1sigma exposure unit per #405 default, else raw residual unit).
    """
    n = len(x_vec)
    if n < 30:
        return None, None
    # Group demean via bincount over arbitrary labels in 0..38
    cnts = np.bincount(gids_vec, minlength=39).astype(np.float64)
    mx = np.bincount(gids_vec, weights=x_vec, minlength=39) / np.maximum(cnts, 1.0)
    mr = np.bincount(gids_vec, weights=r_vec, minlength=39) / np.maximum(cnts, 1.0)
    ux = x_vec - mx[gids_vec]
    ur = r_vec - mr[gids_vec]
    vx = float(np.dot(ux, ux))
    vr = float(np.dot(ur, ur))
    if vx <= 1e-24 or vr <= 1e-24:
        return None, None
    cov = float(np.dot(ux, ur))
    ic = cov / np.sqrt(vx * vr)
    if scale_u:
        std_u = np.sqrt(vx / (n - 1)) if n > 1 else 1.0
        if std_u < 1e-12:
            return float(ic), None
        f_k = (cov / vx) * std_u  # slope of r on (u/std_u) where Var(u/std_u, ddof=1)=1 -> slope = cov(r, u/std) = (cov/vx)*std_u
    else:
        f_k = cov / vx
    return float(ic), float(f_k)
