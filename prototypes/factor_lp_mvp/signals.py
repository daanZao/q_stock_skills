"""THROWAWAY PROTOTYPE (#407): deterministic short-window alpha subset -> E(eps).

Signal contract (user-confirmed #407 Round 1 Q3):
- 30 deterministic factors: non-VWAP, non-A30, L_primary<=20 (#396 Appendix A),
  adjudication_group in {unchanged, A} (no B controversy), ascending factor number, first 30.
- Z = [X_ind(39 full dummies incl UNKNOWN), X_style(4 proxy cols)] -> lstsq residual + z-score.
- Step2: daily (NOT 5d stride) joint OLS factor returns f^(J)_s on exposure day s
  with next-open-to-next-open return R_open(s,2) = O[s+3]/O[s+1] - 1.
- E(eps)_t = sum_k mean_{250}(f^(J)_k) * u_{k,t}, strict T=250 complete window
  W_open(t) = [idx(t)-252, idx(t)-3]; insufficient -> warmup_incomplete (NaN).
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from .engine import Evaluator
from .store import load_formula_spec, plan_factors

LOOKBACK_T = 250
EXEC_LAG_OPEN_BARS = 1
HOLDING_BARS = 2
MIN_CROSS_SECTION_N = 250
MIN_JOINT_RESID_DF = 100
SUBSET_ID = "prototype_alpha_short30_v1"
N_FACTORS = 30


def select_alpha_subset(panel) -> tuple[list[dict], dict]:
    spec = load_formula_spec()
    l_raw = json.loads((Path(__file__).resolve().parent / "data" / "l_primary_191.json").read_text(encoding="utf-8"))
    l_map = l_raw["L_primary"]

    # First filter with plan_factors (excludes VWAP & FF3/A30 automatically).
    cands_all, excluded, _ = plan_factors(spec, None, None)
    cand_by_id = {c["factor_id"]: c for c in cands_all}
    selected_ids: list[str] = []
    for f in spec["factors"]:
        fid = f["factor_id"]
        if f.get("adjudication_group") not in ("unchanged", "A"):
            continue
        if l_map.get(fid, 999) > 20:
            continue
        if fid not in cand_by_id:
            continue
        selected_ids.append(fid)
        if len(selected_ids) == N_FACTORS:
            break
    assert len(selected_ids) == N_FACTORS, f"only got {len(selected_ids)} short factors"
    selected_ids.sort(key=lambda x: int(x[5:]))
    cands, _, _ = plan_factors(spec, selected_ids, None)
    cands_by_num = {c["num"]: c for c in cands}
    ordered = [cands_by_num[int(fid[5:])] for fid in selected_ids]

    meta = {
        "factor_set_id": SUBSET_ID,
        "approval": "draft",
        "approved_default": False,
        "selection_rule": "adjudication_group in {unchanged,A}; L_primary<=20 (from #396 Appendix A); non-VWAP; non-A30; sort by factor number asc; first 30",
        "l_primary_source": l_raw["source"],
        "factor_ids": selected_ids,
        "factor_l_primary": {fid: l_map[fid] for fid in selected_ids},
        "max_l_primary_in_subset": max(l_map[fid] for fid in selected_ids),
        "adjudication_groups": {f["factor_id"]: f["adjudication_group"] for f in spec["factors"] if f["factor_id"] in selected_ids},
        "formula_set_hash": spec["formula_set_hash"],
        "prototype_warning": "原型简化 alpha 信号子集，非正式 report191 与正式 E(ε) 业绩",
    }
    return ordered, meta


def _zscore_cols(u: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Column-wise z-score with ddof=1; columns with std<1e-12 marked bad."""
    n, k = u.shape
    mu = u.mean(axis=0)
    sd = u.std(axis=0, ddof=1)
    good = sd > 1e-12
    out = np.full_like(u, np.nan)
    out[:, good] = (u[:, good] - mu[good]) / sd[good]
    return out, good


def compute_alpha_signals(panel, styles_z: np.ndarray, t_start_signal: int, t_end_signal: int,
                          min_exposure_cross_section_n: int = MIN_CROSS_SECTION_N,
                          min_signal_cross_section_n: int = MIN_CROSS_SECTION_N) -> dict:
    """Compute Step1 residuals, daily joint f, and E(eps) for signal days t in [t_start_signal, t_end_signal]."""
    T, N = panel.T, panel.N
    ordered, subset_meta = select_alpha_subset(panel)
    factor_ids = subset_meta["factor_ids"]
    evaluator = Evaluator(panel.base, panel.univ, panel.tradestatus)

    # Evaluate raw factor matrices: shape (T, N, 30). Already masked to panel.univ by Evaluator.
    raw_list = []
    for c in ordered:
        mat, _ = evaluator.eval_factor(c["ast"])
        raw_list.append(mat)
    raw_all = np.stack(raw_list, axis=-1)  # (T, N, 30)

    open_m = panel.base["OPEN"]
    # Precompute R_open(s,2) = O[s+3]/O[s+1] - 1 for all s.
    r_open2 = np.full((T, N), np.nan)
    o1 = open_m[1:T - 2]
    o2 = open_m[3:T]
    r_open2[:T - 3] = np.where((o1 > 0) & np.isfinite(o1) & np.isfinite(o2), o2 / o1 - 1.0, np.nan)

    # Exposure days s whose f_s can be needed by signals in [t_start_signal, t_end_signal]:
    # s in [t_start_signal - (1+2) - 250 + 1, t_end_signal - 3] = [t_start_signal - 252, t_end_signal - 3].
    s_lo = max(1, min(t_start_signal - (EXEC_LAG_OPEN_BARS + HOLDING_BARS) - LOOKBACK_T + 1, 110))
    s_hi = min(T - 4, t_end_signal - (EXEC_LAG_OPEN_BARS + HOLDING_BARS))

    style_ok_all = np.all(np.isfinite(styles_z), axis=-1)  # (T, N)
    f_by_s: dict[int, np.ndarray | None] = {}
    skip_reasons: dict[str, int] = {}
    for s in range(s_lo, s_hi + 1):
        common = panel.univ[s] & style_ok_all[s]
        # All 30 factor values must be finite (common joint cross-section S_{s,J}).
        fmat = raw_all[s]  # (N, 30) already NaN outside univ
        common &= np.all(np.isfinite(fmat), axis=1)
        common &= np.isfinite(r_open2[s])
        n_s = int(common.sum())
        if n_s < min_exposure_cross_section_n:
            f_by_s[s] = None
            skip_reasons["insufficient_cross_section"] = skip_reasons.get("insufficient_cross_section", 0) + 1
            continue
        cols = np.flatnonzero(common)
        x_ind = panel.industry_onehot(s, cols)  # (n_s, 39) all 39 dummies incl UNKNOWN
        z_mat = np.column_stack([x_ind, styles_z[s][cols]])  # (n_s, 43), no intercept
        x_fac = fmat[cols]  # (n_s, 30)
        y_all = np.column_stack([x_fac, r_open2[s][cols]])  # (n_s, 31)
        beta, _, rank_z, _ = np.linalg.lstsq(z_mat, y_all, rcond=None)
        rank_z = int(rank_z)
        u_res_raw = y_all[:, :N_FACTORS] - z_mat @ beta[:, :N_FACTORS]  # U (n_s, 30) residualized jointly
        u_res, good_u = _zscore_cols(u_res_raw)  # zresid scale consistent with signal-day u_z units
        r_perp = y_all[:, N_FACTORS] - z_mat @ beta[:, N_FACTORS]
        if not np.all(good_u):
            f_by_s[s] = None
            skip_reasons["degenerate_exposure_resid_std"] = skip_reasons.get("degenerate_exposure_resid_std", 0) + 1
            continue
        # #405 §2.4: solve y_perp ~ U_J on common cross-section with lstsq (U in zresid 1-sigma units)
        f_coef = np.linalg.lstsq(u_res, r_perp, rcond=None)[0]
        m_j = N_FACTORS
        if (n_s - rank_z - m_j) < MIN_JOINT_RESID_DF or not np.all(np.isfinite(f_coef)):
            f_by_s[s] = None
            skip_reasons["insufficient_joint_df"] = skip_reasons.get("insufficient_joint_df", 0) + 1
            continue
        f_by_s[s] = f_coef

    # Signal-day alpha predictions E(eps)_{t0} on signal-day common cross-section C_{t0}.
    alpha_pred = np.full((T, N), np.nan, dtype=np.float64)
    warmup_info: dict[str, dict] = {}
    first_predictable_t = None
    warmup_incomplete_count = 0

    t_compute_start = max(1, min(t_start_signal - 400, s_lo + LOOKBACK_T))
    # Ensure exposure days cover t_compute_start's window too (extend f computation earlier if needed)
    s_ext_lo = max(1, t_compute_start - (EXEC_LAG_OPEN_BARS + HOLDING_BARS) - LOOKBACK_T + 1)
    if s_ext_lo < s_lo:
        for s in range(s_ext_lo, s_lo):
            common = panel.univ[s] & style_ok_all[s] & np.all(np.isfinite(raw_all[s]), axis=1) & np.isfinite(r_open2[s])
            n_s = int(common.sum())
            if n_s < min_exposure_cross_section_n:
                f_by_s[s] = None
                skip_reasons["insufficient_cross_section"] = skip_reasons.get("insufficient_cross_section", 0) + 1
                continue
            cols = np.flatnonzero(common)
            z_mat = np.column_stack([panel.industry_onehot(s, cols), styles_z[s][cols]])
            y_all = np.column_stack([raw_all[s][cols], r_open2[s][cols]])
            beta, _, rank_z, _ = np.linalg.lstsq(z_mat, y_all, rcond=None)
            u_res, good_u = _zscore_cols(y_all[:, :N_FACTORS] - z_mat @ beta[:, :N_FACTORS])
            r_perp = y_all[:, N_FACTORS] - z_mat @ beta[:, N_FACTORS]
            f_coef = np.linalg.lstsq(u_res, r_perp, rcond=None)[0] if np.all(good_u) else None
            if f_coef is None or (n_s - int(rank_z) - N_FACTORS) < MIN_JOINT_RESID_DF or not np.all(np.isfinite(f_coef)):
                f_by_s[s] = None
            else:
                f_by_s[s] = f_coef

    for t0 in range(t_compute_start, t_end_signal + 1):
        s_last = t0 - (EXEC_LAG_OPEN_BARS + HOLDING_BARS)  # idx(t0) - 3
        s_first = s_last - LOOKBACK_T + 1  # idx(t0) - 252
        slots = list(range(s_first, s_last + 1))
        n_valid_f = sum(1 for s in slots if f_by_s.get(s) is not None)
        info = {
            "valid_factor_return_days": n_valid_f,
            "window_expected_days": LOOKBACK_T,
            "window_first_exposure_date": panel.dates[max(s_first, 0)] if s_first >= 0 else None,
            "window_last_exposure_date": panel.dates[s_last] if 0 <= s_last < T else None,
        }
        if n_valid_f < LOOKBACK_T:
            warmup_info[panel.dates[t0]] = {**info, "warmup_status": "warmup_incomplete"}
            if t0 >= t_start_signal:
                warmup_incomplete_count += 1
            continue

        common_c = panel.univ[t0] & style_ok_all[t0] & np.all(np.isfinite(raw_all[t0]), axis=1)
        n_c = int(common_c.sum())
        if n_c < min_signal_cross_section_n:
            warmup_info[panel.dates[t0]] = {**info, "warmup_status": "insufficient_signal_cross_section", "n_cross_section": n_c}
            if t0 >= t_start_signal:
                warmup_incomplete_count += 1
            continue
        cols_c = np.flatnonzero(common_c)
        z_c = np.column_stack([panel.industry_onehot(t0, cols_c), styles_z[t0][cols_c]])
        u_c_raw = np.linalg.lstsq(z_c, raw_all[t0][cols_c], rcond=None)[0]
        resid_c = raw_all[t0][cols_c] - z_c @ u_c_raw
        u_z, good_cols = _zscore_cols(resid_c)
        if not np.all(good_cols):
            warmup_info[panel.dates[t0]] = {**info, "warmup_status": "degenerate_residual_std", "bad_factor_cols": [int(i) for i in np.flatnonzero(~good_cols)]}
            if t0 >= t_start_signal:
                warmup_incomplete_count += 1
            continue
        f_stack = np.vstack([f_by_s[s] for s in slots])  # (250, 30)
        mu_f = f_stack.mean(axis=0)
        mu_hat = u_z @ mu_f  # E(eps) vector on C_{t0}
        full = np.full(N, np.nan)
        full[cols_c] = mu_hat
        alpha_pred[t0] = full
        warmup_info[panel.dates[t0]] = {**info, "warmup_status": "ok", "n_signal_cross_section": n_c}
        if first_predictable_t is None:
            first_predictable_t = t0

    # Signal quality diagnostic:
    # (a) primary reference: Pearson IC vs realized residual return eps_actual (R_open residualized on Z on S^IC, #405 spirit)
    # (b) reference: Pearson IC vs raw unresidualized R_open(t,2).
    ic_list, ic_raw_list = [], []
    for t0 in range(t_start_signal, t_end_signal + 1):
        a = alpha_pred[t0]
        r = r_open2[t0]
        m = np.isfinite(a) & np.isfinite(r) & style_ok_all[t0]
        if m.sum() >= min_signal_cross_section_n:
            cols = np.flatnonzero(m)
            Zm = np.column_stack([panel.industry_onehot(t0, cols), styles_z[t0][cols]])
            rv_vec = r[cols]
            r_perp = rv_vec - Zm @ np.linalg.lstsq(Zm, rv_vec, rcond=None)[0]
            av = a[cols] - a[cols].mean()
            av0 = a[cols] - a[cols].mean()
            rv0 = rv_vec - rv_vec.mean()
            den1 = float(np.sqrt((av * av).sum() * (r_perp * r_perp).sum()))
            den2 = float(np.sqrt((av0 * av0).sum() * (rv0 * rv0).sum()))
            if den1 > 1e-12:
                ic_list.append(float((av * r_perp).sum() / den1))
            if den2 > 1e-12:
                ic_raw_list.append(float((av0 * rv0).sum() / den2))
    ic_arr = np.array(ic_list, dtype=np.float64)
    signal_diag = {
        "first_predictable_signal_date": panel.dates[first_predictable_t] if first_predictable_t is not None else None,
        "warmup_incomplete_signal_days_in_sample_window": warmup_incomplete_count,
        "exposure_f_skip_reasons": skip_reasons,

        "prototype_model_ic_mean_d2_residualized": float(ic_arr.mean()) if len(ic_arr) else None,
        "prototype_model_ic_std_d2_residualized": float(ic_arr.std(ddof=1)) if len(ic_arr) > 1 else None,
        "prototype_model_ic_tstat_naive_d2_residualized": float(ic_arr.mean() / (ic_arr.std(ddof=1) / np.sqrt(len(ic_arr)))) if len(ic_arr) > 1 and ic_arr.std(ddof=1) > 0 else None,
        "prototype_model_ic_win_rate_d2_residualized": float((ic_arr > 0).mean()) if len(ic_arr) else None,
        "prototype_raw_return_ic_mean_d2": float(np.mean(ic_raw_list)) if ic_raw_list else None,
        "ic_note": "prototype_model_ic_*_d2_residualized 为样本窗内 E(ε) 对 Z 正交化残差收益 ε_actual 的截面 Pearson IC（#405 精神，原型 30 因子+4 风格口径）；prototype_raw_return_ic_mean_d2 为对未正交化 R_open 的 Pearson IC 对照。",
    }

    return {
        "alpha_pred": alpha_pred,
        "raw_factor_values": raw_all,
        "factor_ids": factor_ids,
        "cross_section_thresholds": {
            "min_exposure_cross_section_n": min_exposure_cross_section_n,
            "min_signal_cross_section_n": min_signal_cross_section_n,
            "is_formal_250_gate": (min_exposure_cross_section_n == MIN_CROSS_SECTION_N and min_signal_cross_section_n == MIN_CROSS_SECTION_N),
        },
        "subset_meta": subset_meta,
        "signal_diag": signal_diag,
        "first_predictable_signal_date": panel.dates[first_predictable_t] if first_predictable_t is not None else None,
        "sample_warmup_info_summary": {
            "scope_start_date": panel.dates[t_start_signal],
            "scope_end_date": panel.dates[t_end_signal],
            "ok_days_in_sample": sum(1 for k, v in warmup_info.items() if panel.dates[t_start_signal] <= k <= panel.dates[t_end_signal] and v["warmup_status"] == "ok"),
            "non_ok_days_in_sample": sum(1 for k, v in warmup_info.items() if panel.dates[t_start_signal] <= k <= panel.dates[t_end_signal] and v["warmup_status"] != "ok"),
        },
    }
