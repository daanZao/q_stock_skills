"""Core math for #455: industry-FWL single-factor returns, IR/HAC/non-overlap/BH stats,
pairwise factor-return correlation and descriptive xi-threshold sensitivity.

OLS policy (#396 / #405): NO inv(X'X) and NO solve(X, y) anywhere in production paths.
For one-hot industry design matrix X_ind (39 cols, no intercept), OLS projection on S is
exact within-industry demeaning on S (FWL); we compute it via group sums of squares of
demeaned values (non-negative vx, no catastrophic cancellation). Independent verification
against np.linalg.lstsq is provided by `lstsq_reference_fk` and run in unit tests and on
sampled real factor-days in the formal run.

Window / boundary convention (#405 §2.1-2.3, §5 and #455 ticket):
- Series index is exposure date s (trade_date on factor grid).
- Primary return basis: next_open_to_next_open R_open(s, d) = O[s+1+d] / O[s+1] - 1
  (execution_lag_open_bars=1, holding_bars=d); realized_end_trade_date = date[s+1+d].
  Parallel control: close_to_close R_cc(s, d) = C[s+d] / C[s] - 1, realized_end = date[s+d].
- Scope membership is by exposure date s in [start, end]; endpoint guard is strictly
  realized_end_date < HOLDOUT_START ('2022-01-04') and in-panel. Window-end boundary-excluded
  exposure days are counted and listed explicitly.
- S_{k,t} (including R(d) finite) is the single cross-section on which winsorize (mean+-3sd,
  clip not drop), Step1 projection on X_industry(39), residual std scaling (u/std(u, ddof=1))
  and Step2 slope are computed together (FWL on S_{k,t}).
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
from scipy.stats import norm, rankdata

# skip reason codes (int8 in compact arrays)
SKIP_OK = 0
SKIP_INSUFFICIENT_CROSS_SECTION = 1
SKIP_BOUNDARY_FORWARD_RETURN = 2
SKIP_INSUFFICIENT_RESIDUAL_DF = 3
SKIP_DEGENERATE_RESIDUAL_STD = 4
SKIP_ZERO_EXPOSURE_VARIANCE = 5
SKIP_REASON_NAMES = {
    SKIP_OK: "ok",
    SKIP_INSUFFICIENT_CROSS_SECTION: "insufficient_cross_section",
    SKIP_BOUNDARY_FORWARD_RETURN: "boundary_forward_return_unavailable",
    SKIP_INSUFFICIENT_RESIDUAL_DF: "insufficient_residual_df",
    SKIP_DEGENERATE_RESIDUAL_STD: "degenerate_residual_std",
    SKIP_ZERO_EXPOSURE_VARIANCE: "degenerate_zero_exposure_variance",
}


def forward_return_matrix(
    open_mat: np.ndarray,
    close_mat: np.ndarray,
    d: int,
    basis: str,
    ymd_dates: list[str],
    holdout_start_ymd: str = "20220104",
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (R[T,N] float64 NaN where invalid, boundary_time_ok[T] bool, end_idx[T] int64).

    boundary_time_ok[t] is True iff the forward-return endpoint exists in panel and is
    strictly before holdout_start_ymd (independent of per-stock prices).
    """
    T, N = open_mat.shape
    R = np.full((T, N), np.nan, dtype=np.float64)
    end_idx = np.full(T, -1, dtype=np.int64)
    start_idx = np.full(T, -1, dtype=np.int64)
    if basis == "next_open_to_next_open":
        start_idx = np.arange(T) + 1
        end_idx = np.arange(T) + 1 + d
    elif basis == "close_to_close":
        start_idx = np.arange(T)
        end_idx = np.arange(T) + d
    else:
        raise ValueError(f"unsupported return_price_basis: {basis}")
    t_arr = np.arange(T)
    b_ok = (start_idx < T) & (end_idx < T) & (t_arr >= 0)
    valid_rows = t_arr[b_ok]
    s_idx = start_idx[valid_rows]
    e_idx = end_idx[valid_rows]
    b_ok_valid = np.array([ymd_dates[int(e)] < holdout_start_ymd for e in e_idx], dtype=bool)
    b_ok_rows = valid_rows[b_ok_valid]
    b_ok[:] = False
    b_ok[b_ok_rows] = True
    out_end_idx = np.where(b_ok, end_idx, -1)
    with np.errstate(all="ignore"):
        num = (open_mat if basis == "next_open_to_next_open" else close_mat)[e_idx]
        den = (open_mat if basis == "next_open_to_next_open" else close_mat)[s_idx]
        vals = num / np.where(den > 0, den, np.nan) - 1.0
    vals = np.where(np.isfinite(vals), vals, np.nan)
    R[b_ok_rows] = vals[b_ok_valid]
    out_start_idx = np.where(b_ok, start_idx, -1)
    return R, b_ok, out_end_idx, out_start_idx


def industry_fwl_factor_return(
    x: np.ndarray,
    r: np.ndarray,
    gids: np.ndarray,
    base_univ: np.ndarray,
    time_ok: np.ndarray,
    *,
    min_n: int = 250,
    min_resid_df: int = 100,
    scale_mode: str = "spec_recommended_zresid",
    winsor_k: float = 3.0,
    std_floor: float = 1e-12,
    n_groups: int = 39,
) -> dict[str, np.ndarray]:
    """Vectorized exact FWL single-factor slope on S_{k,t} for every row t.

    Returns dict with f_k (T,), n_cross_section (T,) int32, rank_z (T,) int32,
    residual_std (T,), and skip_reason (T,) int8.
    """
    if scale_mode not in ("spec_recommended_zresid", "report_literal_raw_resid"):
        raise ValueError(scale_mode)
    do_winsor = scale_mode == "spec_recommended_zresid"
    T, _ = x.shape
    S = base_univ & np.isfinite(x) & np.isfinite(r)
    n_all = S.sum(axis=1).astype(np.int64)

    f_k = np.full(T, np.nan, dtype=np.float64)
    resid_std = np.full(T, np.nan, dtype=np.float64)
    rank_z_out = np.zeros(T, dtype=np.int32)
    skip = np.full(T, SKIP_OK, dtype=np.int8)
    skip[~time_ok] = SKIP_BOUNDARY_FORWARD_RETURN
    skip[time_ok & (n_all < min_n)] = SKIP_INSUFFICIENT_CROSS_SECTION

    rows = np.flatnonzero(time_ok & (n_all >= min_n))
    if rows.size == 0:
        return {
            "f_k": f_k,
            "n_cross_section": n_all.astype(np.int32),
            "rank_z": rank_z_out,
            "residual_std": resid_std,
            "skip_reason": skip,
        }

    S_sub = S[rows]
    counts = n_all[rows]
    R_act = rows.size
    x_sub = x[rows]
    r_sub = r[rows]
    g_sub = gids[rows]

    # Overflow-proof per-row scaling: xs = x / row_max_abs(x) in [-1, 1] on S.
    # In zresid mode u_z is exactly invariant to positive per-row scale, so all winsorize,
    # demean and f_k math runs on O(1) scaled values (scale cancels analytically).
    # In raw_resid mode slope on x = slope on xs / scale.
    scale = np.max(np.where(S_sub, np.abs(x_sub), 0.0), axis=1)
    scale_safe = np.where(scale > 0.0, scale, 1.0)
    xs_mat = np.where(S_sub, x_sub / scale_safe[:, None], np.nan)

    elem_row = np.repeat(np.arange(R_act, dtype=np.int32), counts)
    xs = xs_mat[S_sub]
    rr_all = r_sub[S_sub]
    gv = g_sub[S_sub].astype(np.int64)

    # Row mean/std on scaled xs via row bincount (values in [-1,1] -> zero overflow)
    mu_s = np.bincount(elem_row, weights=xs, minlength=R_act) / counts
    xc = xs - mu_s[elem_row]
    sd_s = np.sqrt(np.maximum(np.bincount(elem_row, weights=xc * xc, minlength=R_act) / np.maximum(counts - 1, 1), 0.0))
    # Original-unit std for #405 std_floor=1e-12 contract check
    with np.errstate(all="ignore"):
        sd_orig = sd_s * scale
    sd_ok = np.isfinite(sd_s) & (sd_s > 1e-15) & np.isfinite(sd_orig) & (sd_orig >= std_floor)
    skip[rows[~sd_ok]] = SKIP_DEGENERATE_RESIDUAL_STD

    keep_rows_idx = np.flatnonzero(sd_ok)
    elem_keep = np.repeat(sd_ok, counts)
    orig_rows_k = rows[keep_rows_idx]
    remap = np.full(R_act, -1, dtype=np.int32)
    remap[keep_rows_idx] = np.arange(keep_rows_idx.size, dtype=np.int32)
    er = remap[elem_row[elem_keep]]
    ev_orig = elem_row[elem_keep]
    xw_in = xs[elem_keep]
    if do_winsor:
        xw = np.clip(xw_in, (mu_s - winsor_k * sd_s)[ev_orig], (mu_s + winsor_k * sd_s)[ev_orig])
    else:
        xw = xw_in
    rr = rr_all[elem_keep]
    gvk = gv[elem_keep]
    n_k = counts[keep_rows_idx]
    scale_k = scale[keep_rows_idx]

    R_keep = orig_rows_k.size
    M = R_keep * n_groups
    gl = (er.astype(np.int64) * n_groups + gvk).astype(np.intp)
    cnt_mat = np.bincount(gl, minlength=M).reshape(R_keep, n_groups)
    sx = np.bincount(gl, weights=xw, minlength=M).reshape(R_keep, n_groups)
    sr = np.bincount(gl, weights=rr, minlength=M).reshape(R_keep, n_groups)
    cnt_safe = np.maximum(cnt_mat, 1)
    ux = xw - (sx / cnt_safe).ravel()[gl]
    ur = rr - (sr / cnt_safe).ravel()[gl]
    vx_s = np.bincount(er, weights=ux * ux, minlength=R_keep)  # scaled residual ss, O(n), no overflow
    cov_s = np.bincount(er, weights=ux * ur, minlength=R_keep)
    rank_z_k = (cnt_mat > 0).sum(axis=1).astype(np.int32)
    df_resid = n_k - rank_z_k.astype(np.int64) - 1
    std_us = np.sqrt(np.where(n_k > 1, vx_s / np.maximum(n_k - 1, 1), 0.0))
    with np.errstate(all="ignore"):
        std_u_orig = std_us * scale_k

    reason_k = np.full(R_keep, SKIP_OK, dtype=np.int8)
    reason_k[df_resid < min_resid_df] = SKIP_INSUFFICIENT_RESIDUAL_DF
    degenerate_var = (~np.isfinite(std_us)) | (std_us < 1e-15) | (~np.isfinite(vx_s)) | (vx_s <= 1e-30)
    reason_k[degenerate_var & (reason_k == SKIP_OK)] = SKIP_DEGENERATE_RESIDUAL_STD

    with np.errstate(all="ignore"):
        if do_winsor:
            fk_vals = (cov_s / vx_s) * std_us  # exact u_z slope; scale cancels
        else:
            fk_vals = (cov_s / vx_s) / scale_k  # raw u slope
    finite_fk = np.isfinite(fk_vals)
    reason_k[~finite_fk & (reason_k == SKIP_OK)] = SKIP_ZERO_EXPOSURE_VARIANCE
    fk_vals = np.where(reason_k == SKIP_OK, fk_vals, np.nan)

    f_k[orig_rows_k] = fk_vals
    resid_std[orig_rows_k] = std_u_orig
    rank_z_out[orig_rows_k] = rank_z_k
    skip[orig_rows_k] = reason_k
    return {
        "f_k": f_k,
        "n_cross_section": n_all.astype(np.int32),
        "rank_z": rank_z_out,
        "residual_std": resid_std,
        "skip_reason": skip,
    }


def lstsq_reference_fk(
    x_vec: np.ndarray,
    r_vec: np.ndarray,
    gids_vec: np.ndarray,
    *,
    winsor_k: float | None = 3.0,
    scale_mode: str = "spec_recommended_zresid",
    n_groups: int = 39,
) -> dict[str, Any]:
    """Independent brute-force np.linalg.lstsq reference on ONE cross-section S (no NaNs).

    Design matrix Step2 = [one_hot(gids, 39), u]. Uses numpy.linalg.lstsq ONLY (SVD minimum-norm
    solution); forbidden inv/solve never called. Applies per-cross-section max-abs normalization
    first (exact scale invariance of u_z; raw slope divided by scale) so 1e200 values never overflow.
    """
    n = len(x_vec)
    scale = float(np.max(np.abs(x_vec))) if n else 0.0
    scale_safe = scale if scale > 0.0 else 1.0
    xs = np.asarray(x_vec, dtype=np.float64) / scale_safe
    Z = np.zeros((n, n_groups), dtype=np.float64)
    Z[np.arange(n), gids_vec] = 1.0
    rank_z = int(np.linalg.matrix_rank(Z))
    if scale_mode == "spec_recommended_zresid":
        if winsor_k is None:
            raise ValueError("winsor_k required for zresid")
        mu_s = float(np.mean(xs))
        sd_s = float(np.std(xs, ddof=1))
        if not np.isfinite(sd_s) or sd_s <= 1e-15:
            return {"f_k": None, "std_u": 0.0, "rank_z": rank_z}
        x_in = np.clip(xs, mu_s - winsor_k * sd_s, mu_s + winsor_k * sd_s)
    elif scale_mode == "report_literal_raw_resid":
        x_in = xs
    else:
        raise ValueError(scale_mode)
    beta_x = np.linalg.lstsq(Z, x_in, rcond=None)[0]
    u_s = x_in - Z @ beta_x
    std_us = float(np.std(u_s, ddof=1))
    with np.errstate(all="ignore"):
        std_u_orig = std_us * scale_safe
    if scale_mode == "spec_recommended_zresid":
        u_scale = u_s / std_us if std_us >= 1e-15 and np.isfinite(std_us) else None
    else:
        u_scale = u_s
    if u_scale is None:
        return {"f_k": None, "std_u": std_u_orig, "rank_z": rank_z}
    A = np.column_stack([Z, u_scale])
    beta = np.linalg.lstsq(A, r_vec, rcond=None)[0]
    beta_r = np.linalg.lstsq(Z, r_vec, rcond=None)[0]
    ur = r_vec - Z @ beta_r
    denom = float(np.dot(u_scale, u_scale))
    f_fwl_s = float(np.dot(u_scale, ur) / denom) if denom > 0 else float("nan")
    f_k_s = float(beta[-1])
    if scale_mode == "report_literal_raw_resid":
        f_k_s = f_k_s / scale_safe
        f_fwl_s = f_fwl_s / scale_safe
    return {
        "f_k": f_k_s,
        "f_fwl": f_fwl_s,
        "std_u": std_u_orig,
        "rank_z": rank_z,
    }


def single_factor_metrics(
    f_vals: np.ndarray,
    grid_indices: np.ndarray,
    d: int,
) -> dict[str, Any]:
    """Compute #405 report IR + standard IR + naive t + HAC NW + non-overlap stats for one series.

    f_vals: 1D array over the scope's exposure dates (NaN where skipped).
    grid_indices: absolute trading-day index on factor grid for each position (for phase mod d).
    """
    m = np.isfinite(f_vals)
    N_eff = int(m.sum())
    out: dict[str, Any] = {"N_eff": N_eff}
    if N_eff < 2:
        out.update({
            "factor_return_mean_daily": None, "factor_return_ann_report": None,
            "factor_ir_report": None, "factor_ir_std_scale": None,
            "factor_ir_tstat_naive_report": None, "degenerate_zero_variance": True,
            "t_hac_nw": None, "p_hac_nw": None, "hac_bandwidth_used": None,
            "t_hac_lag_dminus1": None, "p_hac_lag_dminus1": None,
            "nonoverlap_t_median": None, "nonoverlap_t_min": None, "nonoverlap_t_max": None,
            "n_phases_valid": 0,
        })
        return out

    f = f_vals[m].astype(np.float64)
    g = f / float(d)
    mu_g = float(np.mean(g))
    sd_g = float(np.std(g, ddof=1))
    mu_f = float(np.mean(f))
    sd_f = float(np.std(f, ddof=1))
    deg = bool(sd_g < 1e-15 or not np.isfinite(sd_g))
    out["factor_return_mean_daily"] = mu_f
    out["factor_return_ann_report"] = 252.0 * mu_g
    if deg:
        out.update({
            "factor_ir_report": None, "factor_ir_std_scale": None,
            "factor_ir_tstat_naive_report": None, "degenerate_zero_variance": True,
            "t_hac_nw": None, "p_hac_nw": None, "hac_bandwidth_used": None,
            "t_hac_lag_dminus1": None, "p_hac_lag_dminus1": None,
        })
    else:
        ir_report = math.sqrt(252.0) * mu_g / sd_g
        ir_std = math.sqrt(252.0 / float(d)) * mu_f / sd_f
        out["factor_ir_report"] = ir_report
        out["factor_ir_std_scale"] = ir_std
        out["factor_ir_tstat_naive_report"] = mu_g / (sd_g / math.sqrt(N_eff))
        out["degenerate_zero_variance"] = False

        # HAC Newey-West with Bartlett kernel, autocov denominator N_eff (#405 §2.3)
        def _hac(L: int) -> tuple[float, float]:
            gamma0 = float(np.dot(g - mu_g, g - mu_g)) / N_eff
            omega = gamma0
            for j in range(1, L + 1):
                gj = float(np.dot(g[j:] - mu_g, g[: N_eff - j] - mu_g)) / N_eff
                omega += 2.0 * (1.0 - j / float(L + 1)) * gj
            se = math.sqrt(max(omega, 1e-30) / N_eff)
            t = mu_g / se
            p = 2.0 * float(norm.sf(abs(t)))
            return t, p

        L_nw = max(d - 1, int(math.floor(4.0 * (N_eff / 100.0) ** (2.0 / 9.0))))
        t_nw, p_nw = _hac(L_nw)
        out["t_hac_nw"] = t_nw
        out["p_hac_nw"] = p_nw
        out["hac_bandwidth_used"] = L_nw
        if d - 1 != L_nw:
            t_d1, p_d1 = _hac(d - 1)
            out["t_hac_lag_dminus1"] = t_d1
            out["p_hac_lag_dminus1"] = p_d1
        else:
            out["t_hac_lag_dminus1"] = t_nw
            out["p_hac_lag_dminus1"] = p_nw

    # Non-overlapping phases on absolute factor-grid trading-day index modulo d
    ph_t: list[float] = []
    ph_pos = 0
    n_phases_valid = 0
    for phase in range(d):
        pm = m & ((grid_indices % d) == phase)
        gp = f_vals[pm] / float(d)
        n_p = int(pm.sum())
        if n_p >= 30:
            sd_p = float(np.std(gp, ddof=1))
            if sd_p >= 1e-15 and np.isfinite(sd_p):
                tp = float(np.mean(gp) / (sd_p / math.sqrt(n_p)))
                ph_t.append(tp)
                if abs(tp) > 1.959963984540054:
                    ph_pos += 1
                n_phases_valid += 1
    out["nonoverlap_t_median"] = float(np.median(ph_t)) if ph_t else None
    out["nonoverlap_t_min"] = float(min(ph_t)) if ph_t else None
    out["nonoverlap_t_max"] = float(max(ph_t)) if ph_t else None
    out["n_phases_valid"] = n_phases_valid
    out["n_phases_abs_t_gt_1_96_descriptive"] = ph_pos
    return out


def bh_adjusted_qvalues(pvals: list[float | None]) -> tuple[list[float | None], int]:
    """Benjamini-Hochberg step-up adjusted q-values on non-None p family.

    Returns (q in original order aligned with pvals, m_test). Monotone non-decreasing in
    sorted p order, in [0, 1]. Deterministic tie handling via sorted index.
    """
    valid = [(i, float(p)) for i, p in enumerate(pvals) if p is not None and np.isfinite(p)]
    m = len(valid)
    out: list[float | None] = [None] * len(pvals)
    if m == 0:
        return out, 0
    valid.sort(key=lambda t: (t[1], t[0]))
    raw_q = [valid[k][1] * m / float(k + 1) for k in range(m)]
    # Reverse cumulative minimum
    q_adj = [0.0] * m
    running = 1.0
    for k in range(m - 1, -1, -1):
        running = min(running, raw_q[k])
        q_adj[k] = min(max(running, 0.0), 1.0)
    for k in range(m):
        out[valid[k][0]] = q_adj[k]
    return out, m


def pairwise_corr_matrices(
    F: np.ndarray,
    *,
    min_overlap: int = 120,
    method: str = "pearson",
) -> dict[str, np.ndarray]:
    """Pairwise complete-observation correlation matrix of columns of F (T, K).

    Returns (corr KxK float64 with diag 1.0 for columns having >=min_overlap finite obs,
    n_overlap KxK int32, valid KxK bool). Off-diagonal valid iff n_overlap>=min_overlap and
    corr is finite. method: 'pearson' or 'spearman' (rankdata average on common subset).
    """
    _, K = F.shape
    corr = np.full((K, K), np.nan, dtype=np.float64)
    n_ov = np.zeros((K, K), dtype=np.int32)
    valid = np.zeros((K, K), dtype=bool)
    finite = np.isfinite(F)
    counts = finite.sum(axis=0)
    for i in range(K):
        if counts[i] >= min_overlap:
            corr[i, i] = 1.0
            n_ov[i, i] = int(counts[i])
            valid[i, i] = True
    for i in range(K):
        fi = finite[:, i]
        for j in range(i + 1, K):
            m = fi & finite[:, j]
            n = int(m.sum())
            n_ov[i, j] = n_ov[j, i] = n
            if n < min_overlap:
                continue
            x = F[m, i]
            y = F[m, j]
            if method == "spearman":
                x = rankdata(x, method="average")
                y = rankdata(y, method="average")
            x = x - x.mean()
            y = y - y.mean()
            vx = float(np.dot(x, x))
            vy = float(np.dot(y, y))
            if vx <= 1e-30 or vy <= 1e-30:
                continue
            c = float(np.dot(x, y) / math.sqrt(vx * vy))
            if np.isfinite(c):
                c = max(-1.0, min(1.0, c))
                corr[i, j] = corr[j, i] = c
                valid[i, j] = valid[j, i] = True
    return {"corr": corr, "n_overlap": n_ov, "valid": valid}


def corr_distribution_summary(mat_res: dict[str, np.ndarray], *, min_overlap: int = 120) -> dict[str, Any]:
    """Off-diagonal k<j summary per #405 §2.5 plus quantiles & threshold shares."""
    corr, valid = mat_res["corr"], mat_res["valid"]
    n_ov = mat_res["n_overlap"]
    K = corr.shape[0]
    iu = np.triu_indices(K, k=1)
    vals = corr[iu]
    vmask = valid[iu]
    v = vals[vmask]
    ov_v = n_ov[iu][vmask]
    total = K * (K - 1) // 2
    n_valid = int(v.size)
    # Separate excluded reasons: overlap < min vs degenerate variance
    # (valid False with corr NaN; count how many have min overlap by checking diag n_ov not enough -> pass externally)
    out: dict[str, Any] = {
        "pairwise_pairs_total": total,
        "pairwise_pairs_valid": n_valid,
        "pairwise_pairs_excluded_overlap_or_degenerate": total - n_valid,
        "pairwise_pairs_excluded_overlap": int(((~vmask) & (n_ov[iu] < min_overlap)).sum()),
    }
    if n_valid == 0:
        return out
    abs_v = np.abs(v)
    qs = [0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 0.99]
    out.update({
        "mean_pairwise_corr": float(np.mean(v)),
        "median_pairwise_corr": float(np.median(v)),
        "std_pairwise_corr": float(np.std(v, ddof=1)) if n_valid > 1 else None,
        "abs_corr_lt_0_1_ratio": float(np.mean(abs_v < 0.1)),
        "signed_positive_corr_ratio": float(np.mean(v > 0.0)),
        "signed_negative_corr_ratio": float(np.mean(v < 0.0)),
        "pairwise_quantiles": {f"p{int(q*100):02d}": float(np.quantile(v, q)) for q in qs},
        "abs_corr_quantiles": {f"p{int(q*100):02d}": float(np.quantile(abs_v, q)) for q in qs},
        "abs_corr_threshold_shares": {f"ge_{t:.1f}": float(np.mean(abs_v >= t)) for t in (0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)},
        "signed_le_minus_threshold_counts": {f"le_minus_{t:.1f}": int(np.sum(v <= -t)) for t in (0.3, 0.5, 0.6, 0.7, 0.8)},
        "signed_ge_plus_threshold_counts": {f"ge_plus_{t:.1f}": int(np.sum(v >= t)) for t in (0.3, 0.5, 0.6, 0.7, 0.8)},
        "min_n_overlap_among_valid_pairs": int(ov_v.min()),
        "median_n_overlap_among_valid_pairs": float(np.median(ov_v)),
        "histogram_40bins": {
            "bin_start": -1.0, "bin_end": 1.0, "bin_width": 0.05, "bin_count": 40,
            "counts": np.histogram(v, bins=np.linspace(-1.0, 1.0, 41))[0].astype(int).tolist(),
        },
    })
    return out


def connected_components_stats(
    corr: np.ndarray, valid: np.ndarray, xi: float, *, abs_mode: bool = True
) -> dict[str, Any]:
    """Undirected graph on all K columns (all K nodes kept; isolated nodes = singletons).

    Edge i-j (i != j) iff valid[i,j] and (|corr[i,j]| >= xi for abs_mode else corr[i,j] >= xi).
    Union-find deterministic by index.
    """
    K = corr.shape[0]
    parent = list(range(K))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for i in range(K):
        for j in range(i + 1, K):
            if not valid[i, j]:
                continue
            c = abs(corr[i, j]) if abs_mode else corr[i, j]
            if c >= xi:
                ri, rj = find(i), find(j)
                if ri != rj:
                    if ri < rj:
                        parent[rj] = ri
                    else:
                        parent[ri] = rj
    sizes_map: dict[int, int] = {}
    for i in range(K):
        r = find(i)
        sizes_map[r] = sizes_map.get(r, 0) + 1
    sizes = sorted(sizes_map.values(), reverse=True)
    return {
        "xi": xi,
        "edge_rule": "|corr| >= xi" if abs_mode else "signed corr >= xi",
        "n_nodes_total": K,
        "n_components": len(sizes),
        "n_singletons": sum(1 for s in sizes if s == 1),
        "largest_component_size": sizes[0] if sizes else 0,
        "top5_component_sizes": sizes[:5],
        "n_factors_in_non_singleton_components": sum(s for s in sizes if s > 1),
        "component_size_histogram": {str(s): sum(1 for x in sizes if x == s) for s in sorted(set(sizes), reverse=True)},
    }


def greedy_dedup_selection(
    corr: np.ndarray,
    valid: np.ndarray,
    ir_values: list[float | None],
    factor_nums: list[int],
    xi: float,
    *,
    abs_mode: bool = True,
    order_mode: str = "signed_ir_desc",
) -> dict[str, Any]:
    """Descriptive greedy forward selection over graph non-edges (kept pairwise non-redundant).

    Graph edge definition identical to connected_components_stats (abs_mode ? |corr|>=xi :
    corr>=xi on valid pairs). Greedy keeps candidate in given deterministic order iff it has
    NO edge to any already-selected factor. Pairs with invalid corr are graph non-edges (same
    convention as components). Orderings:
      - 'signed_ir_desc': #405 main sort key (signed IR_report desc, NaN last, tie factor num asc)
      - 'abs_ir_desc': |IR_report| desc, NaN last, tie factor num asc
      - 'factor_num_asc': neutral deterministic order
    """
    K = corr.shape[0]
    if order_mode == "signed_ir_desc":
        def key(i: int):
            v = ir_values[i]
            return (0, -float(v), factor_nums[i]) if v is not None and np.isfinite(v) else (1, 0.0, factor_nums[i])
    elif order_mode == "abs_ir_desc":
        def key(i: int):
            v = ir_values[i]
            return (0, -abs(float(v)), factor_nums[i]) if v is not None and np.isfinite(v) else (1, 0.0, factor_nums[i])
    elif order_mode == "factor_num_asc":
        def key(i: int):
            return (0, 0.0, factor_nums[i])
    else:
        raise ValueError(order_mode)
    order = sorted(range(K), key=key)
    selected: list[int] = []
    for cand in order:
        ok = True
        for s in selected:
            if not valid[cand, s]:
                continue
            c = abs(corr[cand, s]) if abs_mode else corr[cand, s]
            if c >= xi:
                ok = False
                break
        if ok:
            selected.append(cand)
    selected_sorted = sorted(selected, key=lambda i: factor_nums[i])
    return {
        "xi": xi,
        "order_mode": order_mode,
        "abs_mode": abs_mode,
        "selected_count": len(selected),
        "selected_factor_nums": [int(factor_nums[i]) for i in selected_sorted],
    }
