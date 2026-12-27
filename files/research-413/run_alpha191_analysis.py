#!/usr/bin/env python3
"""#413 formal Alpha191 real-panel sensitivity & coverage runner (offline only).

Computes all 4 required groups on non-Holdout windows (dev_repro & selection), writes
machine-readable JSON + CSVs + Markdown report. Strictly refuses inputs with dates >= 20220104.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq
import pyarrow as pa

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dsl_parser import parse  # noqa: E402
from ops_v1_engine import OpsEvaluator, REASON_NAMES, wsum  # noqa: E402
from cross_section import INDUSTRY_COLUMNS, industry_demean, ic_and_factor_return_on_S  # noqa: E402
from staging_common import sha256_file, atomic_write_json, now_iso  # noqa: E402

HOLDOUT_START = "20220104"
SV_PRES_159_SET = set(range(1, 192)) - set([1, 16, 32, 36, 61, 62, 64, 74, 83, 90, 99, 101, 105, 119, 124, 130, 141, 176, 179] + [17, 25, 73, 87, 92, 108, 115, 121, 131, 138, 140, 157, 170])
C_GROUP_19 = [1, 16, 32, 36, 61, 62, 64, 74, 83, 90, 99, 101, 105, 119, 124, 130, 141, 176, 179]
D_GROUP_13 = [17, 25, 73, 87, 92, 108, 115, 121, 131, 138, 140, 157, 170]
assert len(SV_PRES_159_SET) == 159 and len(C_GROUP_19) == 19 and len(D_GROUP_13) == 13

REASON_CODE_TO_FIELD = {
    3: "window_slots_shortage",
    4: "corr_zero_variance",
    5: "reg_zero_variance",
    6: "division_by_zero",
    7: "log_nonpositive",
    8: "pow_domain_or_nonfinite",
    9: "filter_min_valid_shortage",
    10: "external_ff_missing",
    11: "input_or_propagated_nan",
}


def walk_ast(n):
    yield n
    tag = n[0]
    if tag == "call":
        for a in n[2]:
            yield from walk_ast(a)
    elif tag in ("bin", "un"):
        for ch in n[2:]:
            yield from walk_ast(ch)
    elif tag == "tern":
        for ch in n[1:]:
            yield from walk_ast(ch)


def has_calls(ast, names: set[str]) -> bool:
    return any(x[0] == "call" and x[1] in names for x in walk_ast(ast))


def ast_L(n) -> int:
    tag = n[0]
    if tag in ("num", "id"):
        return 0
    if tag == "un":
        return ast_L(n[2])
    if tag == "bin":
        return max(ast_L(n[2]), ast_L(n[3]))
    if tag == "tern":
        return max(ast_L(n[1]), ast_L(n[2]), ast_L(n[3]))
    name, args = n[1], n[2]
    if name == "FILTER":
        return ast_L(args[0])
    if name == "DELAY":
        return ast_L(args[0]) + int(float(args[1][1]))
    if name in ("SUM", "MEAN", "STD", "TSMAX", "TSMIN", "PROD", "WMA", "DECAYLINEAR", "TSRANK", "HIGHDAY", "LOWDAY", "COUNT"):
        return ast_L(args[0]) + int(float(args[1][1])) - 1
    if name == "SUMIF":
        return max(ast_L(args[0]), ast_L(args[2])) + int(float(args[1][1])) - 1
    if name in ("CORR", "COVIANCE"):
        return max(ast_L(args[0]), ast_L(args[1])) + int(float(args[2][1])) - 1
    if name == "REGBETA":
        return max(ast_L(args[0]), ast_L(args[1])) + int(float(args[2][1])) - 1
    if name == "REGRESI":
        return max(ast_L(a) for a in args[:-1]) + int(float(args[-1][1])) - 1
    return max((ast_L(a) for a in args), default=0)


def avg_ranks_1d(v: np.ndarray) -> np.ndarray:
    """1-based average ranks (all inputs finite)."""
    n = len(v)
    order = np.argsort(v, kind="mergesort")
    sv = v[order]
    starts = np.flatnonzero(np.r_[True, sv[1:] != sv[:-1]])
    ends = np.r_[starts[1:], len(sv)]
    avg_r = (starts + 1 + ends) / 2.0
    out = np.empty(n, dtype=np.float64)
    out[order] = np.repeat(avg_r, ends - starts)
    return out


def pearson(a: np.ndarray, b: np.ndarray) -> float | None:
    if len(a) < 2:
        return None
    a = a - a.mean()
    b = b - b.mean()
    den = math.sqrt(float(np.dot(a, a) * np.dot(b, b)))
    if den <= 1e-24:
        return None
    return float(np.dot(a, b) / den)


def spearman(a: np.ndarray, b: np.ndarray) -> float | None:
    return pearson(avg_ranks_1d(a), avg_ranks_1d(b))


def kendall_inversion_pairs(a: np.ndarray, b: np.ndarray) -> tuple[int, int]:
    """Exact pair count where order(a) disagrees with order(b) on strict pairs (ignore ties in both)."""
    n = len(a)
    if n < 2:
        return 0, 0
    # Sort by a ascending (stable); count inversions of b values on pairs with a_i != a_j
    # Simpler deterministic Fenwick over sorted by a: to handle ties in a cleanly, sort by a and use compressed b ranks
    order = sorted(range(n), key=lambda i: (a[i], b[i]))
    b_vals = sorted(set(float(b[i]) for i in range(n)))
    b_rank = {v: k + 1 for k, v in enumerate(b_vals)}
    # Brute force for small N<=200, Fenwick for larger with tie-in-a excluded
    total_pairs = 0
    inv_pairs = 0
    if n <= 250:
        for i in range(n):
            for j in range(i + 1, n):
                da = a[i] - a[j]
                db = b[i] - b[j]
                if da == 0 or db == 0:
                    continue
                total_pairs += 1
                if (da > 0 and db < 0) or (da < 0 and db > 0):
                    inv_pairs += 1
        return inv_pairs, total_pairs
    # Fenwick over b compressed ranks, processing groups of equal a together (pairs within same a skipped)
    bit = [0] * (len(b_vals) + 2)

    def bit_add(idx, v):
        while idx < len(bit):
            bit[idx] += v
            idx += idx & -idx

    def bit_sum(idx):
        s = 0
        while idx > 0:
            s += bit[idx]
            idx -= idx & -idx
        return s

    # Count pairs (i before j in a order with a_i < a_j) where b_i > b_j: inversion count in b sequence grouped by equal a
    bseq = [b_rank[float(b[idx])] for idx in order]
    aseq = [float(a[idx]) for idx in order]
    # First compute inversions on full bseq ignoring a ties via group adjustments:
    # Standard approach: process equal-a blocks as whole; for each element in block, count smaller b before block; sum across block.
    # Simpler O(N log N) with segment tree over b value indices processing a-sorted positions, excluding pairs with equal a:
    # Build sorted unique b ranks array and use segment tree count for each block, then insert whole block after computing block's pair contributions.
    seg_size = 1
    while seg_size < len(b_vals) + 1:
        seg_size *= 2
    seg = [0] * (2 * seg_size)

    def seg_add(pos, val):
        pos += seg_size
        seg[pos] += val
        pos //= 2
        while pos >= 1:
            seg[pos] = seg[2 * pos] + seg[2 * pos + 1]
            pos //= 2

    def seg_range_sum(l, r):  # [l, r] inclusive 1-based compressed ranks
        if l > r:
            return 0
        l, r = l + seg_size - 1, r + seg_size - 1
        s = 0
        while l <= r:
            if l % 2 == 1:
                s += seg[l]
                l += 1
            if r % 2 == 0:
                s += seg[r]
                r -= 1
            l //= 2
            r //= 2
        return s

    i = 0
    seen_n = 0
    while i < len(bseq):
        j = i + 1
        while j < len(bseq) and aseq[j] == aseq[i]:
            j += 1
        # Block [i..j) has same a; all prior elements have strictly smaller a
        for k in range(i, j):
            rk = bseq[k]
            # Inversion with prior element: prior b > current b (for ascending pair i<j with a_i<a_j, inversion when b_i > b_j -> count prior > b_k)
            prior_greater = seg_range_sum(rk + 1, len(b_vals))
            inv_pairs += prior_greater
            # Ties in b are not strict order reversals -> excluded from both numerator and denominator
            total_pairs += seen_n  # includes b ties; adjust denominator by subtracting b-tie pairs with prior block
        # Subtract prior b-ties in block from total_pairs to count only strict-in-b pairs
        for k in range(i, j):
            rk = bseq[k]
            total_pairs -= seg_range_sum(rk, rk)
        for k in range(i, j):
            seg_add(bseq[k], 1)
        seen_n += (j - i)
        i = j
    return int(inv_pairs), int(total_pairs)


def summarize_series(vals: list[float]) -> dict[str, Any]:
    arr = np.asarray([v for v in vals if v is not None and np.isfinite(v)], dtype=np.float64)
    if len(arr) == 0:
        return {"n": 0}
    return {
        "n": int(len(arr)), "mean": float(arr.mean()), "std": float(arr.std(ddof=1)) if len(arr) > 1 else 0.0,
        "median": float(np.median(arr)), "p10": float(np.quantile(arr, 0.1)), "p90": float(np.quantile(arr, 0.9)),
        "min": float(arr.min()), "max": float(arr.max()),
    }


def eval_ic_fk_pair(xp: np.ndarray, xi: np.ndarray, r_fwd: np.ndarray, gids: np.ndarray, u_mask: np.ndarray, min_n: int = 250) -> dict[str, Any]:
    """Compute on own-S (per #405 S_{k,s} with R non-NaN) and common-S comparison on date slice."""
    # Own S for each variant (U & x finite & R finite)
    Sp = u_mask & np.isfinite(xp) & np.isfinite(r_fwd)
    Si = u_mask & np.isfinite(xi) & np.isfinite(r_fwd)
    out: dict[str, Any] = {"np": int(Sp.sum()), "ni": int(Si.sum())}
    if Sp.sum() >= min_n and np.std(xp[Sp]) > 1e-12:
        ic_p, fk_p = ic_and_factor_return_on_S(xp[Sp], r_fwd[Sp], gids[Sp], scale_u=True)
        out["ic_p"], out["fk_p"] = ic_p, fk_p
    else:
        out["ic_p"] = out["fk_p"] = None
    if Si.sum() >= min_n and np.std(xi[Si]) > 1e-12:
        ic_i, fk_i = ic_and_factor_return_on_S(xi[Si], r_fwd[Si], gids[Si], scale_u=True)
        out["ic_i"], out["fk_i"] = ic_i, fk_i
    else:
        out["ic_i"] = out["fk_i"] = None
    out["same_S"] = bool(np.array_equal(Sp, Si))
    Sc = Sp & Si
    if Sc.sum() >= min_n:
        out["ic_pc"], out["fk_pc"] = ic_and_factor_return_on_S(xp[Sc], r_fwd[Sc], gids[Sc], scale_u=True)
        out["ic_ic"], out["fk_ic"] = ic_and_factor_return_on_S(xi[Sc], r_fwd[Sc], gids[Sc], scale_u=True)
    else:
        out["ic_pc"] = out["ic_ic"] = out["fk_pc"] = out["fk_ic"] = None
    out["n_common"] = int(Sc.sum())
    if Sc.sum() >= min_n:
        out["x_spearman_common"] = spearman(xp[Sc], xi[Sc])
        rp = avg_ranks_1d(xp[Sc])
        ri = avg_ranks_1d(xi[Sc])
        out["mean_abs_rank_frac_diff"] = float(np.mean(np.abs(rp - ri)) / Sc.sum())
        ux = industry_demean(xp, gids, Sc)[Sc]
        ui = industry_demean(xi, gids, Sc)[Sc]
        sx, si = float(np.std(ux, ddof=1)), float(np.std(ui, ddof=1))
        if sx >= 1e-12 and si >= 1e-12:
            out["max_abs_u_z_diff"] = float(np.max(np.abs(ux / sx - ui / si)))
    else:
        out["x_spearman_common"] = out["mean_abs_rank_frac_diff"] = out["max_abs_u_z_diff"] = None
    return out


def month_key(d: str) -> str:
    return f"{d[:4]}-{d[4:6]}"


def build_forward_return(open_mat: np.ndarray, close_mat: np.ndarray, d: int, basis: str, dates: list[str]) -> tuple[np.ndarray, int]:
    T, N = open_mat.shape
    out = np.full((T, N), np.nan)
    excluded_boundary_days = 0
    for t in range(T):
        end_idx = (t + 1 + d) if basis == "next_open_to_next_open" else (t + d)
        start_idx = (t + 1) if basis == "next_open_to_next_open" else t
        if end_idx >= T or start_idx >= T or dates[end_idx] >= HOLDOUT_START:
            if basis == "next_open_to_next_open" or True:
                pass
            if t < T and dates[t] < HOLDOUT_START:
                excluded_boundary_days += 1
            continue
        with np.errstate(all="ignore"):
            out[t] = open_mat[end_idx] / np.where(open_mat[start_idx] > 0, open_mat[start_idx], np.nan) - 1.0 if basis == "next_open_to_next_open" else close_mat[end_idx] / np.where(close_mat[start_idx] > 0, close_mat[start_idx], np.nan) - 1.0
    out = np.where(np.isfinite(out), out, np.nan)
    return out, excluded_boundary_days


def build_g2_class_summary(group2_rows: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for trk in ("B_frozen_N_valid", "A_common_denom"):
        for cls in ("SV_PRES_159", "C19", "D13"):
            rows_c = [r for r in group2_rows if r.get("track") == trk and r.get("sv_group") == cls and r.get("basis") == "next_open_to_next_open_d2" and r.get("n_valid_days", 0) > 0]
            if not rows_c:
                continue
            out[f"{trk}|{cls}"] = {
                "n_factor_window_rows": len(rows_c),
                "ic_abs_diff_max_distribution": summarize_series([r["ic_abs_diff_max"] for r in rows_c if r.get("ic_abs_diff_max") is not None]),
                "ic_mean_diff_distribution": summarize_series([r["ic_diff_int_minus_pct_mean"] for r in rows_c if r.get("ic_diff_int_minus_pct_mean") is not None]),
                "mean_abs_rank_frac_diff_distribution": summarize_series([r["mean_abs_rank_frac_diff"] for r in rows_c if r.get("mean_abs_rank_frac_diff") is not None]),
                "n_rows_passing_1e_10_invariance": sum(1 for r in rows_c if r.get("sv_theorem_pass_ic_le_1e_10") is True),
            }
    return out


def build_sv_track_summaries(sv_pres_checks: list[dict]) -> tuple[dict, dict]:
    def _s(trk):
        sub = [s for s in sv_pres_checks if s["track"] == trk]
        return {
            "total_factor_window_basis_checks": len(sub),
            "n_pass_1e_10": sum(1 for s in sub if s["pass"]),
            "n_fail_1e_10": sum(1 for s in sub if not s["pass"]),
            "max_observed_abs_ic_diff": max((s["max_abs_ic_diff"] for s in sub if s["max_abs_ic_diff"] is not None), default=None),
            "max_observed_u_z_diff": max((s["max_uz_diff"] for s in sub if s["max_uz_diff"] is not None), default=None),
            "failures_sample": [s for s in sub if not s["pass"]][:15],
        }
    return _s("A_common_denom"), _s("B_frozen_N_valid")


def run_analysis(
    *,
    npz_path: Path,
    ff3_parquet_path: Path,
    ff3_manifest_path: Path,
    decision_json_path: Path,
    out_dir: Path,
    smoke: bool = False,
    allow_partial_test_panel: bool = False,
) -> dict[str, Any]:
    t_start = time.monotonic()
    d_json = json.loads(Path(decision_json_path).read_text(encoding="utf-8"))
    assert d_json["formula_version"] == "gtja191_v1" and d_json["op_semantics_version"] == "ops_v1"
    assert d_json["formula_set_hash"] == "sha256:9c7ff72b8d09c61914092e32750ae2f732138dbcc35fbf0cd5519a8b9eae9682"

    ff_man = json.loads(Path(ff3_manifest_path).read_text(encoding="utf-8"))
    if not ff_man.get("ch3_gate", {}).get("approved"):
        raise RuntimeError("FF3 CH-3 correlation gate not approved; refusing formal Alpha30 / report191 analysis per #404")

    z = np.load(str(npz_path), allow_pickle=False)
    _pmeta = json.loads(str(z["panel_meta_json"].item()))
    if _pmeta.get("partial_test_mode") and not (allow_partial_test_panel or smoke):
        raise RuntimeError("refusing partial test panel in formal run mode")
    dates_all = [str(x) for x in z["dates"]]
    codes6 = [str(x) for x in z["codes6"]]
    for d in dates_all:
        assert int(d) < int(HOLDOUT_START), f"panel contains Holdout date {d}"

    ff_tbl = pq.read_table(str(ff3_parquet_path)).to_pylist()
    ff_by_d = {str(r["trade_date"]): (float(r["MKT"]), float(r["SMB"]), float(r["HML"])) for r in ff_tbl}

    # Factor grid from fixed staging anchor 2010-12-22 (or small smoke subset)
    stage_start = "20101222"
    i0 = dates_all.index(stage_start)
    dates = dates_all[i0:]
    T = len(dates)
    N = len(codes6)

    def sub(name):
        return np.asarray(z[name][i0:], dtype=np.float64)

    open_q = sub("open_qfq")
    close_q = sub("close_qfq")
    ts_mat = np.asarray(z["tradestatus"][i0:], dtype=np.int64)
    univ = np.asarray(z["univ"][i0:], dtype=bool)
    gids_all = np.asarray(z["industry_idx"][i0:], dtype=np.int16)
    b_open = np.asarray(z["b_open"][i0:], dtype=np.float64)[:, None]
    b_close = np.asarray(z["b_close"][i0:], dtype=np.float64)[:, None]

    mkt_v = np.array([ff_by_d[d][0] if d in ff_by_d else np.nan for d in dates], dtype=np.float64)[:, None]
    smb_v = np.array([ff_by_d[d][1] if d in ff_by_d else np.nan for d in dates], dtype=np.float64)[:, None]
    hml_v = np.array([ff_by_d[d][2] if d in ff_by_d else np.nan for d in dates], dtype=np.float64)[:, None]

    base = {
        "OPEN": open_q, "HIGH": sub("high_qfq"), "LOW": sub("low_qfq"), "CLOSE": close_q,
        "VWAP": sub("vwap_qfq"), "VOLUME": sub("volume"), "AMOUNT": sub("amount_wan"), "RET": sub("ret"),
        "BENCH_CLOSE": np.broadcast_to(b_close, (T, N)).copy(),
        "BENCH_OPEN": np.broadcast_to(b_open, (T, N)).copy(),
        "MKT": np.broadcast_to(mkt_v, (T, N)).copy(),
        "SMB": np.broadcast_to(smb_v, (T, N)).copy(),
        "HML": np.broadcast_to(hml_v, (T, N)).copy(),
    }
    assert np.all(np.isfinite(base["BENCH_CLOSE"]) | np.isnan(base["BENCH_CLOSE"]))
    # Verify all BENCH dates present on factor grid
    assert np.isfinite(base["BENCH_CLOSE"]).all(), "BENCH_CLOSE missing on factor grid dates"

    macro_defs = d_json["macro_definitions"]
    min_cs_n = 40 if smoke else 250

    # Forward returns (strict non-Holdout endpoint via end_idx < T and dates[end_idx] < HOLDOUT_START)
    R_open_d2, excl_open_d2 = build_forward_return(open_q, close_q, 2, "next_open_to_next_open", dates)
    R_cc_d2, excl_cc_d2 = build_forward_return(open_q, close_q, 2, "close_to_close", dates)

    iso_dates = [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in dates]
    # Windows by ISO date bounds per #405
    win_defs = {"dev_repro": ("2012-01-04", "2017-04-28"), "selection": ("2017-05-02", "2021-12-31")}
    if smoke:
        win_defs = {"dev_repro": (iso_dates[min(10, T - 2)], iso_dates[max(11, T // 2 - 1)]), "selection": (iso_dates[max(12, T // 2)], iso_dates[min(T - 1, T - 3)])}
    win_row_indices: dict[str, np.ndarray] = {}
    for wk, (ws, we) in win_defs.items():
        win_row_indices[wk] = np.flatnonzero(np.array([(ws <= s <= we) for s in iso_dates]))

    months_all = sorted({month_key(d) for d in dates})
    month_row_indices: dict[str, np.ndarray] = {}
    for m in months_all:
        month_row_indices[m] = np.flatnonzero(np.array([month_key(d) == m for d in dates]))

    U_count_per_day = univ.sum(axis=1).astype(np.float64)
    nonsusp_count_per_day = (ts_mat == 1).sum(axis=1).astype(np.float64)
    t0_ymd = "20120104"
    t0_idx = dates.index("20120104") if "20120104" in dates else min(range(T), key=lambda i: abs(i - T // 3))

    ev_pct = OpsEvaluator(base, univ, ts_mat, macro_defs, rank_scale="percentile_0_1", track_reasons=True)
    ev_int = OpsEvaluator(base, univ, ts_mat, macro_defs, rank_scale="int_1_N", track_reasons=False)
    ev_common_pct = OpsEvaluator(base, univ, ts_mat, macro_defs, rank_scale="common_denom_pct", track_reasons=False)

    factors = sorted(d_json["factors"], key=lambda f: f["num"])
    group1_rows: list[dict[str, Any]] = []
    month_to_split: dict[str, str] = {}
    for m in months_all:
        ov_dev = sum(1 for i in win_row_indices["dev_repro"] if month_key(dates[i]) == m)
        ov_sel = sum(1 for i in win_row_indices["selection"] if month_key(dates[i]) == m)
        month_to_split[m] = ("dev_repro" if ov_dev > 0 and ov_dev >= ov_sel else ("selection" if ov_sel > 0 else "pre_t0_staging"))
    group1_summary: dict[str, dict] = {}
    group2_rows: list[dict[str, Any]] = []
    group2_daily_rows: list[dict[str, Any]] = []
    a143_main = None
    a149_main = None
    sv_pres_checks: list[dict] = []

    L_map: dict[str, int] = {}
    for f in factors:
        L_map[f["factor_id"]] = int(ast_L(parse(f["canonical_string"])))
    L_max_computed = max(L_map.values())

    print(f"[run] starting streaming factor loop T={T} N={N} L_max={L_max_computed}", flush=True)

    for f in factors:
        fid = f["factor_id"]
        num = f["num"]
        tf0 = time.monotonic()
        ast = parse(f["canonical_string"])
        vp, rp = ev_pct.eval_factor(ast)
        if fid == "Alpha143":
            a143_main = vp.copy()
        if fid == "Alpha149":
            a149_main = vp.copy()

        factor_month_rows: list[dict[str, Any]] = []
        for m, ridx in month_row_indices.items():
            if len(ridx) == 0:
                continue
            # Restrict month to non-Holdout (already guaranteed by dates < HOLDOUT_START)
            u_sub = univ[ridx]
            v_sub = vp[ridx]
            r_sub = rp[ridx]
            n_u_cells = int(u_sub.sum())
            if n_u_cells == 0:
                continue
            n_fin_u = int(np.isfinite(v_sub[u_sub]).sum())
            non_nan_u = n_fin_u / n_u_cells
            # Per-day non-NaN ratio in U distribution
            day_ratios = []
            for t in ridx:
                uc = U_count_per_day[t]
                if uc > 0:
                    day_ratios.append(float(np.isfinite(vp[t][univ[t]]).sum() / uc))
            n_all_nonsusp_cells = int(((ts_mat[ridx] == 1)).sum())
            n_fin_all_nonsusp = int((np.isfinite(v_sub) & (ts_mat[ridx] == 1)).sum())
            row = {
                "month": m, "factor_id": fid, "L_theoretical": L_map[fid],
                "n_days": len(ridx), "mean_u_size": float(U_count_per_day[ridx].mean()),
                "non_nan_in_u": non_nan_u,
                "non_nan_in_u_day_p10": float(np.quantile(day_ratios, 0.1)) if day_ratios else None,
                "non_nan_in_u_day_min": min(day_ratios) if day_ratios else None,
                "non_nan_of_nonsusp_listed": (n_fin_all_nonsusp / n_all_nonsusp_cells) if n_all_nonsusp_cells else None,
            }
            r_vals_u = r_sub[u_sub]
            r_vals_u_nan = r_vals_u[r_vals_u != 0]
            for code, fname in REASON_CODE_TO_FIELD.items():
                cnt = int(np.sum(r_vals_u == code))
                row[f"rsn_{fname}_share_of_u"] = cnt / n_u_cells
            # Verify non_nan + sum reasons over U == 1.0 exact
            sum_rsn = sum(row[f"rsn_{fn}_share_of_u"] for fn in REASON_CODE_TO_FIELD.values())
            assert abs(non_nan_u + sum_rsn - 1.0) < 1e-12, f"reason decomposition not exhaustive on U for {fid} {m}"
            row["split"] = month_to_split[m]
            factor_month_rows.append(row)
            group1_rows.append(row)

        # Window-level group1 summary
        win_cov = {}
        for wk, ridx in win_row_indices.items():
            if len(ridx) == 0:
                continue
            vals = [row for row in factor_month_rows if row["split"] == wk]
            # Weighted by U cells for overall mean non-NaN
            u_sub = univ[ridx]
            v_sub = vp[ridx]
            ov_non_nan = float(np.isfinite(v_sub[u_sub]).mean()) if u_sub.sum() else 0.0
            win_cov[wk] = {
                "overall_non_nan_in_u": ov_non_nan,
                "monthly_non_nan_mean": float(np.mean([v["non_nan_in_u"] for v in vals])) if vals else None,
                "monthly_non_nan_min": min((v["non_nan_in_u"] for v in vals), default=None),
            }
        u_cells_tot = float(sum(univ[ridx].sum() for ridx in win_row_indices.values()))
        rsn_tot_shares = {}
        for code, fname in REASON_CODE_TO_FIELD.items():
            # compute exact share over all U cells in eval windows by re-evaluating vp reason mask on window rows
            cnt_code = sum(int(np.sum((rp[ridx] == code) & univ[ridx])) for ridx in win_row_indices.values() if len(ridx))
            rsn_tot_shares[fname] = (cnt_code / u_cells_tot) if u_cells_tot else 0.0
        top3_reasons = sorted([(k, v) for k, v in rsn_tot_shares.items() if v > 0.0], key=lambda kv: -kv[1])[:3]
        group1_summary[fid] = {
            "num": num, "L_theoretical": L_map[fid], "windows": win_cov,
            "overall_reason_shares_of_u": rsn_tot_shares,
            "top3_reasons_on_u": [{"reason": k, "share_of_u": v} for k, v in top3_reasons],
            "elapsed_factor_s": round(time.monotonic() - tf0, 4),
            "mean_non_nan_dev_and_sel": float(np.mean([w["overall_non_nan_in_u"] for w in win_cov.values() if w])) if win_cov else None,
        }

        # Group 2 RANK scale: Track B = frozen r/N_valid (pct) vs int r; Track A (for SV_PRES) = common-denominator r/U_count_t vs int r
        needs_int = has_calls(ast, {"RANK"})
        vi = (ev_int.eval_factor(ast)[0] if needs_int else vp)
        vi_common = None
        if needs_int and num in SV_PRES_159_SET:
            vi_common = (ev_common_pct.eval_factor(ast)[0] if num in SV_PRES_159_SET else None)

        for basis_name, r_mat in (("next_open_to_next_open_d2", R_open_d2), ("close_to_close_d2", R_cc_d2)):
            for wk, ridx in win_row_indices.items():
                if len(ridx) == 0:
                    continue
                if not needs_int:
                    for track_label in ("B_frozen_N_valid", "A_common_denom"):
                        if track_label == "A_common_denom" and num not in SV_PRES_159_SET:
                            continue
                        group2_rows.append({
                            "factor_id": fid, "num": num, "track": track_label,
                            "sv_group": ("SV_PRES_159" if num in SV_PRES_159_SET else ("C19" if num in C_GROUP_19 else "D13")),
                            "basis": basis_name, "split": wk, "n_valid_days": int(len(ridx)),
                            "same_cross_section_mask_rate": 1.0, "ic_pct_mean": None, "ic_int_mean": None,
                            "ic_diff_int_minus_pct_mean": 0.0, "ic_abs_diff_p50": 0.0, "ic_abs_diff_p90": 0.0, "ic_abs_diff_max": 0.0,
                            "ic_diff_series_std": 0.0, "f_k_abs_diff_max": 0.0, "u_z_max_abs_diff": 0.0,
                            "x_spearman_mean": 1.0, "x_spearman_min": 1.0, "x_spearman_p05": 1.0, "mean_abs_rank_frac_diff": 0.0,
                            "sv_theorem_pass_ic_le_1e_10": True if num in SV_PRES_159_SET else None,
                            "note": "no cross-sectional RANK in AST -> identical across RANK scale by construction",
                        })
                    continue

                tracks_to_run = [("B_frozen_N_valid", vp)]
                if num in SV_PRES_159_SET and vi_common is not None:
                    tracks_to_run.append(("A_common_denom", vi_common))

                for track_label, v_ref in tracks_to_run:
                    recs = []
                    daily_diffs = []
                    for t in ridx:
                        res = eval_ic_fk_pair(v_ref[t], vi[t], r_mat[t], gids_all[t], univ[t], min_n=min_cs_n)
                        if res.get("ic_pc") is not None and res.get("ic_ic") is not None:
                            recs.append(res)
                            daily_diffs.append((iso_dates[t], res["ic_pc"], res["ic_ic"]))
                    if track_label == "B_frozen_N_valid" and daily_diffs and num not in SV_PRES_159_SET:
                        for d_iso, icp, ici in daily_diffs:
                            group2_daily_rows.append({"factor_id": fid, "split": wk, "basis": basis_name, "trade_date": d_iso, "ic_pct": icp, "ic_int": ici, "ic_diff_int_minus_pct": ici - icp})

                    cls_name = "SV_PRES_159" if num in SV_PRES_159_SET else ("C19" if num in C_GROUP_19 else "D13")
                    if not recs:
                        group2_rows.append({"factor_id": fid, "num": num, "track": track_label, "sv_group": cls_name, "basis": basis_name, "split": wk, "n_valid_days": 0, "note": "no dates reach min_cross_section_n on common S (e.g. int-RANK power overflow)"})
                        continue
                    dic = [r["ic_ic"] - r["ic_pc"] for r in recs]  # common-S int minus reference IC diff
                    dfk = [(r["fk_ic"] - r["fk_pc"]) for r in recs if r["fk_ic"] is not None and r["fk_pc"] is not None]
                    sp_x = [r["x_spearman_common"] for r in recs if r["x_spearman_common"] is not None]
                    uz_diffs = [r["max_abs_u_z_diff"] for r in recs if r["max_abs_u_z_diff"] is not None]
                    ic_p_s = summarize_series([r["ic_pc"] for r in recs])
                    ic_i_s = summarize_series([r["ic_ic"] for r in recs])
                    max_uz = max(uz_diffs) if uz_diffs else None
                    max_abs_ic_d = max((abs(x) for x in dic), default=None)
                    row_g2 = {
                        "factor_id": fid, "num": num, "track": track_label, "sv_group": cls_name,
                        "basis": basis_name, "split": wk, "n_valid_days": len(recs),
                        "same_cross_section_mask_rate": sum(1 for r in recs if r["same_S"]) / len(recs),
                        "ic_pct_mean": ic_p_s["mean"], "ic_int_mean": ic_i_s["mean"],
                        "ic_diff_int_minus_pct_mean": float(np.mean(dic)),
                        "ic_abs_diff_p50": float(np.median(np.abs(dic))), "ic_abs_diff_p90": float(np.quantile(np.abs(dic), 0.9)),
                        "ic_abs_diff_max": max_abs_ic_d, "ic_diff_series_std": summarize_series(dic).get("std"),
                        "f_k_abs_diff_max": max((abs(x) for x in dfk), default=None),
                        "u_z_max_abs_diff": max_uz,
                        "x_spearman_mean": float(np.mean(sp_x)) if sp_x else None,
                        "x_spearman_min": min(sp_x) if sp_x else None,
                        "x_spearman_p05": float(np.quantile(sp_x, 0.05)) if sp_x else None,
                        "mean_abs_rank_frac_diff": float(np.mean([r["mean_abs_rank_frac_diff"] for r in recs if r["mean_abs_rank_frac_diff"] is not None])) if any(r["mean_abs_rank_frac_diff"] is not None for r in recs) else None,
                        "sv_theorem_pass_ic_le_1e_10": bool(max_abs_ic_d is not None and max_abs_ic_d <= 1e-10 and (max_uz is None or max_uz <= 1e-10)) if num in SV_PRES_159_SET else None,
                    }
                    group2_rows.append(row_g2)
                    if num in SV_PRES_159_SET:
                        sv_pres_checks.append({"track": track_label, "factor_id": fid, "split": wk, "basis": basis_name, "pass": row_g2["sv_theorem_pass_ic_le_1e_10"], "max_abs_ic_diff": max_abs_ic_d, "max_uz_diff": max_uz})

        print(f"[run] factor {num}/191 {fid} done in {time.monotonic()-tf0:.2f}s", flush=True)

    # ---------------- Group 3 SELF & FILTER diagnostics ----------------
    print("[run] computing group 3 SELF/FILTER diagnostics", flush=True)
    a143_stats = {}
    finite_a143 = a143_main[np.isfinite(a143_main) & univ]
    std_cs_a143 = []
    zero_lock_days = []
    for t in range(T):
        urow = a143_main[t][univ[t]]
        urow = urow[np.isfinite(urow)]
        if len(urow) >= min_cs_n:
            sd = float(np.std(urow, ddof=1))
            std_cs_a143.append((iso_dates[t], sd))
            if sd < 1e-12:
                zero_lock_days.append(iso_dates[t])
    a143_stats["e1_main"] = {
        "finite_min": float(finite_a143.min()), "finite_p50": float(np.median(finite_a143)), "finite_p99": float(np.quantile(finite_a143, 0.99)), "finite_max": float(finite_a143.max()),
        "zero_value_cell_count": int(np.sum(finite_a143 == 0)),
        "subnormal_abs_lt_1e_300_cell_count": int(np.sum(np.abs(finite_a143) < 1e-300)),
        "min_cross_sectional_std": min((s for _, s in std_cs_a143), default=None),
        "days_with_cross_sectional_std_lt_1e_12_count": len(zero_lock_days),
        "first_lock_date": zero_lock_days[0] if zero_lock_days else None,
        "never_locked_note": "E1 multiplies gross return CLOSE/DELAY(CLOSE,1), not small r; no float underflow expected.",
    }
    # Initial value sensitivity (init in 0.5, 2.0) on A143
    a143_expr = next(f["canonical_string"] for f in factors if f["factor_id"] == "Alpha143")
    init_sens = {}
    for init_v in (0.5, 2.0):
        ev_i = OpsEvaluator(base, univ, ts_mat, macro_defs, self_init_value=init_v, track_reasons=False)
        vi_a, _ = ev_i.eval_factor(a143_expr)
        sp_list = []
        ratio_rel_devs = []
        for t in range(max(t0_idx, 10), T, max(1, (T - max(t0_idx, 10)) // 60)):
            msk = univ[t] & np.isfinite(a143_main[t]) & np.isfinite(vi_a[t]) & (a143_main[t] != 0)
            if msk.sum() >= min_cs_n:
                sp_list.append(spearman(a143_main[t][msk], vi_a[t][msk]))
                ratios = vi_a[t][msk] / a143_main[t][msk]
                med_r = float(np.median(ratios))
                if med_r != 0:
                    ratio_rel_devs.append(float(np.max(np.abs(ratios / med_r - 1.0))))
        init_sens[f"init_{init_v}"] = {"mean_cross_spearman_vs_init1": float(np.mean([x for x in sp_list if x is not None])), "min_cross_spearman_vs_init1": min((x for x in sp_list if x is not None), default=None), "max_relative_deviation_from_per_stock_constant_scale": max(ratio_rel_devs) if ratio_rel_devs else None}
    a143_stats["initial_value_sensitivity"] = init_sens

    # Anchor shift sensitivity (run sequential from later anchors on window slices, compare cross-section on common dates >= 2012-01-04)
    a143_stats["anchor_shift_sensitivity"] = []
    for anchor_ymd in (["20120104"] if smoke else ["20110701", "20120104"]):
        if anchor_ymd not in dates:
            continue
        ai = dates.index(anchor_ymd)
        sub_base = {k: v[ai:] for k, v in base.items()}
        ev_a = OpsEvaluator(sub_base, univ[ai:], ts_mat[ai:], macro_defs, self_init_value=1.0, track_reasons=False)
        va, _ = ev_a.eval_factor(a143_expr)
        sp_list = []
        cmp_indices = range(max(t0_idx, ai), T, max(1, (T - max(t0_idx, ai)) // 60))
        for t in cmp_indices:
            msk = univ[t] & np.isfinite(a143_main[t]) & np.isfinite(va[t - ai])
            if msk.sum() >= min_cs_n:
                s = spearman(a143_main[t][msk], va[t - ai][msk])
                if s is not None:
                    sp_list.append(s)
        a143_stats["anchor_shift_sensitivity"].append({"alternative_anchor_date": iso_dates[ai], "n_common_eval_dates": len(sp_list), "mean_cross_spearman_vs_frozen_anchor": float(np.mean(sp_list)) if sp_list else None, "min_cross_spearman": min(sp_list) if sp_list else None})

    # Legacy literal r*SELF diagnostic (labeled non-default)
    ev_lit = OpsEvaluator(base, univ, ts_mat, macro_defs, self_init_value=1.0, track_reasons=True)
    vl, _ = ev_lit.eval_factor("CLOSE>DELAY(CLOSE,1)?(CLOSE/DELAY(CLOSE,1)-1)*SELF:SELF")
    lit_zero_dates = []
    lit_first_underflow_subnormal_date = None
    for t in range(T):
        row_u = vl[t][univ[t]]
        row_u = row_u[np.isfinite(row_u)]
        if len(row_u) >= min_cs_n:
            if np.mean(np.abs(row_u) < 1e-12) > 0.5:
                lit_zero_dates.append(iso_dates[t])
            if lit_first_underflow_subnormal_date is None and np.any(np.abs(row_u) < 1e-300):
                lit_first_underflow_subnormal_date = iso_dates[t]
    a143_stats["legacy_literal_r_self_diagnostic_not_frozen_formula"] = {
        "days_majority_abs_value_lt_1e_12_count": len(lit_zero_dates),
        "first_date_majority_abs_lt_1e_12": lit_zero_dates[0] if lit_zero_dates else None,
        "first_date_any_subnormal_abs_lt_1e_300": lit_first_underflow_subnormal_date,
        "disclosure": "Literal r*SELF shown ONLY as diagnostic comparison; gtja191_v1 frozen Alpha143 is E1 gross return.",
    }

    # FILTER A149 main stats
    a149_stats = {}
    u0 = univ[t0_idx]
    v0 = a149_main[t0_idx]
    first_valid_dates = []
    for j in range(N):
        col = a149_main[:, j]
        fin = np.flatnonzero(np.isfinite(col))
        if len(fin):
            first_valid_dates.append(iso_dates[int(fin[0])])
    a149_stats["c1_frozen"] = {
        "non_nan_share_in_u_at_t0": float(np.isfinite(v0[u0]).mean()) if u0.sum() else None,
        "n_stocks_ever_finite": len(first_valid_dates),
        "first_finite_date_min": min(first_valid_dates) if first_valid_dates else None,
        "first_finite_date_p10": sorted(first_valid_dates)[len(first_valid_dates) // 10] if first_valid_dates else None,
        "first_finite_date_median": sorted(first_valid_dates)[len(first_valid_dates) // 2] if first_valid_dates else None,
        "first_finite_date_max": max(first_valid_dates) if first_valid_dates else None,
        "days_with_zero_finite_stocks_on_U": int(sum(1 for t in range(t0_idx, T) if np.isfinite(a149_main[t][univ[t]]).sum() == 0)),
    }
    # Variant comparison on A149
    ev_fvar = OpsEvaluator(base, univ, ts_mat, macro_defs, filter_variant="market_condition_last252", track_reasons=False)
    v149_var, _ = ev_fvar.eval_factor(next(f["canonical_string"] for f in factors if f["factor_id"] == "Alpha149"))
    var_monthly = []
    c1_monthly_for_comp = [r for r in group1_rows if r["factor_id"] == "Alpha149"]
    for wk, ridx in win_row_indices.items():
        if len(ridx) == 0:
            continue
        a149_stats[f"{wk}_c1_non_nan_in_u"] = float(np.isfinite(a149_main[ridx][univ[ridx]]).mean())
        a149_stats[f"{wk}_variant_market_condition_last252_non_nan_in_u"] = float(np.isfinite(v149_var[ridx][univ[ridx]]).mean())

    # Fixed C=252 calendar slot min_valid grid on real benchmark down condition & stock pairwise valid returns
    # Use benchmark down condition from BENCH_CLOSE[t] < BENCH_CLOSE[t-1] on full factor dates (row 0 has prior day? use b_close diff from grid rows 1.., row0 False)
    bc = b_close[:, 0]
    bdown_vec = np.zeros(T, dtype=np.float64)
    bdown_vec[1:] = (bc[1:] < bc[:-1]).astype(np.float64)
    # Stock y = CLOSE/DELAY(CLOSE,1)-1 valid & bench x valid & condition true indicator
    stock_ret_valid = np.isfinite(base["CLOSE"]) & np.isfinite(delay1d_mat(base["CLOSE"])) & (delay1d_mat(base["CLOSE"]) != 0)
    pair_ok = (bdown_vec[:, None] > 0) & stock_ret_valid & (ts_mat == 1)
    fixed_cnt_252 = wsum(pair_ok.astype(np.float64), 252)  # number of down pairs in last 252 calendar slots
    mv_grid = [90, 95, 98, 100, 108, 126]
    a149_stats["fixed_252_slot_min_valid_empirical_non_nan_rates"] = {}
    for mv in mv_grid:
        ok_mv = fixed_cnt_252 >= mv
        # only evaluate after window maturity (t >= 251) and on dates within windows
        mat_t = np.arange(T) >= 251
        rec_m = {}
        for wk, ridx in win_row_indices.items():
            rr = ridx[mat_t[ridx]] if len(ridx) else ridx
            rec_m[wk] = float(np.mean([np.mean(ok_mv[t][univ[t]]) for t in rr])) if len(rr) else None
        rec_m["overall_t_ge_251_mean_over_stocks_and_days"] = float(np.mean([np.mean(ok_mv[t][univ[t]]) for t in range(251, T) if univ[t].sum() > 0]))
        a149_stats["fixed_252_slot_min_valid_empirical_non_nan_rates"][str(mv)] = rec_m

    # Benchmark 000905 real down-day p, autocorrelation and runs on factor grid and eval windows
    b_ret_vec = np.zeros(T, dtype=np.float64)
    b_ret_vec[1:] = bc[1:] / bc[:-1] - 1.0
    p_block = {}
    for wk, ridx in win_row_indices.items():
        rr = ridx[ridx >= 1]
        if len(rr) < 10:
            continue
        rvals = b_ret_vec[rr]
        dvals = (rvals < 0).astype(np.float64)
        runs, cur_r = [], 0
        for x in dvals:
            if x > 0: cur_r += 1
            elif cur_r: runs.append(cur_r); cur_r = 0
        if cur_r: runs.append(cur_r)
        p_block[wk] = {
            "n_return_days": len(rr), "p_down_close_lt_prev_close": float(dvals.mean()),
            "lag1_return_autocorr": float(np.corrcoef(rvals[:-1], rvals[1:])[0, 1]),
            "lag1_down_indicator_autocorr": float(np.corrcoef(dvals[:-1], dvals[1:])[0, 1]) if len(dvals) > 2 else None,
            "down_run_mean": float(np.mean(runs)) if runs else 0.0, "down_run_max": max(runs) if runs else 0,
        }
    a149_stats["benchmark_000905_down_day_stats"] = p_block

    # Pure market pair count in trailing 252 calendar slots (Bin(252,p) empirical check independent of stock suspensions)
    mkt_down_cnt_252 = wsum(bdown_vec[:, None], 252)[:, 0]  # count of benchmark down days in last 252 slots; t<251 excluded by mat_t
    mkt_pair_pass = {}
    mat_t = np.arange(T) >= 251
    for mv in (90, 95, 98, 100, 108, 126):
        okm = mkt_down_cnt_252 >= mv
        rec_w = {}
        for wk, ridx in win_row_indices.items():
            rr = ridx[mat_t[ridx]] if len(ridx) else ridx
            rec_w[wk] = float(np.mean([okm[t] for t in rr])) if len(rr) else None
        mkt_pair_pass[str(mv)] = rec_w
    a149_stats["fixed_252_slot_pure_market_pair_threshold_pass_rate"] = {
        "definition": "P(count of benchmark down days in last 252 calendar slots >= min_valid), measured over dates with t>=251 in each window (direct test of #396 52.51%/28.34% and min_valid<=108 threshold)",
        "rates": mkt_pair_pass,
        "binomial_theory_reference": {"p_0.50": {"108": 0.979, "126": 0.525106}, "p_0.48": {"108": None, "126": 0.283362}, "note": "#396 exact: P>=126 at p=0.50/0.48/0.45 = 52.51%/28.34%/6.30%; 1% failure min_valid cap at p=0.50/0.48/0.45 = 108/103/95"},
    }

    # ---------------- Group 4 DELTA / anchor sensitivity on month-ends ----------------
    print("[run] computing group 4 DELTA / price anchor sensitivity", flush=True)
    # Load PG non-PIT qfq close panel aligned to (dates, codes6)
    # Only month-end dates with full L_max=252 prior slots available in factor grid (or load from full npz before stage_start for P_pit slice)
    full_close_q = np.asarray(z["close_qfq"], dtype=np.float64)
    full_m = np.asarray(z["m_common"], dtype=np.float64)
    full_raw_close = np.asarray(z["raw_close"], dtype=np.float64)
    full_univ = np.asarray(z["univ"], dtype=bool)
    full_ts = np.asarray(z["tradestatus"], dtype=np.int64)

    # Month-end dates from full trading calendar within 2015-06-30..2021-12-31 (also non-Holdout subset of #397's every-other-month range)
    me_dates_by_month: dict[str, str] = {}
    for d in dates_all:
        if d < "20150630" or d >= HOLDOUT_START:
            continue
        me_dates_by_month[month_key(d)] = d
    all_month_ends = sorted(me_dates_by_month.values())
    # Also every-other-month subset to mirror #397 cadence within non-Holdout
    every2_month_ends = all_month_ends[::2]

    # Load PG qfq close into full (T_all, N) matrix for P_now comparison
    qfq_pq_path = Path(npz_path).parent / "local_pg_qfq_nonholdout.parquet"
    # Find PG qfq parquet path via staging root recorded or arg
    me_dates_used = [d for d in all_month_ends if d >= (("20110101") if smoke else "20150630")]
    t_g4_0 = time.monotonic()
    group4_res = run_group4_impl(
        z=z, dates_all=dates_all, codes6=codes6, factors=factors, macro_defs=macro_defs,
        month_end_dates=me_dates_used, t0_ymd="20120104", min_cs_n=min_cs_n,
        pg_qfq_parquet=Path(globals()["_PG_QFQ_PARQUET_PATH"]) if globals().get("_PG_QFQ_PARQUET_PATH") else None,
        base_main=base, univ_fac=univ, ts_fac=ts_mat, dates_fac=dates,
    )
    group4_elapsed_s = round(time.monotonic() - t_g4_0, 3)

    # ---------------- Assemble final JSON & CSV ----------------
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    def write_csv(name, rows):
        if not rows:
            return
        keys = list(rows[0].keys())
        # Union all keys preserving order
        seen = set(keys)
        for r in rows:
            for k in r.keys():
                if k not in seen:
                    keys.append(k)
                    seen.add(k)
        with (out_dir / name).open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow(r)

    write_csv("group1_factor_monthly_coverage.csv", group1_rows)
    write_csv("group2_factor_summary.csv", group2_rows)
    write_csv("group2_daily_ic_diff.csv", group2_daily_rows)

    # Low-coverage factor lists (threshold & bottom 30) for group 1
    low_sorted = sorted(group1_summary.items(), key=lambda kv: kv[1]["mean_non_nan_dev_and_sel"] if kv[1]["mean_non_nan_dev_and_sel"] is not None else 1.0)
    bottom30 = [{"factor_id": k, "mean_non_nan": v["mean_non_nan_dev_and_sel"], "L_theoretical": v["L_theoretical"], "top3_reasons_on_u": v["top3_reasons_on_u"], "windows": v["windows"]} for k, v in low_sorted[:30]]
    below85 = [{"factor_id": k, "mean_non_nan": v["mean_non_nan_dev_and_sel"], "L_theoretical": v["L_theoretical"], "top3_reasons_on_u": v["top3_reasons_on_u"]} for k, v in low_sorted if v["mean_non_nan_dev_and_sel"] is not None and v["mean_non_nan_dev_and_sel"] < 0.85]

    g2_class_summary = build_g2_class_summary(group2_rows)
    _sv_track_sum = None  # replaced by module-level build_sv_track_summaries below

    def _sv_track_sum(trk):
        sub = [s for s in sv_pres_checks if s["track"] == trk]
        return {
            "total_factor_window_basis_checks": len(sub),
            "n_pass_1e_10": sum(1 for s in sub if s["pass"]),
            "n_fail_1e_10": sum(1 for s in sub if not s["pass"]),
            "max_observed_abs_ic_diff": max((s["max_abs_ic_diff"] for s in sub if s["max_abs_ic_diff"] is not None), default=None),
            "max_observed_u_z_diff": max((s["max_uz_diff"] for s in sub if s["max_uz_diff"] is not None), default=None),
            "failures_sample": [s for s in sub if not s["pass"]][:15],
        }

    metrics = {
        "partial_test_mode": bool(_pmeta.get("partial_test_mode")),
        "schema_version": 1,
        "issue": 413,
        "created_at": now_iso(),
        "holdout_excluded": True,
        "holdout_start": "2022-01-04",
        "max_date_in_factor_panel": dates[-1],
        "formula_version": d_json["formula_version"],
        "op_semantics_version": d_json["op_semantics_version"],
        "formula_set_hash": d_json["formula_set_hash"],
        "factor_count": len(factors),
        "engine_config": {
            "residual_matrix": "X_industry 39 columns (lstsq equivalent group demean, verified <1e-11)",
            "min_cross_section_n_for_ic": min_cs_n,
            "rank_operator_min_valid": 30,
            "return_price_basis_primary": "next_open_to_next_open d=2 (execution_lag_open_bars=1, holding_bars=2 per #405)",
            "return_price_basis_parallel": "close_to_close d=2",
            "excluded_signal_days_due_to_holdout_boundary_open_d2_per_window_note": excl_open_d2,
            "rank_int_comparison_scope": "Cross-sectional RANK only (TSRANK fixed r/n unchanged). Track A reference RANK = r/U_count_t common per-date denominator; Track B reference = frozen #402 r/N_valid.",
            "L_max_computed_from_canonical_ast": L_max_computed,
        },
        "input_binding": {
            "panel_npz_sha256": sha256_file(Path(npz_path)),
            "panel_meta": json.loads(str(z["panel_meta_json"].item())),
            "ff3_manifest_sha256": sha256_file(Path(ff3_manifest_path)),
            "ff3_ch3_gate": ff_man["ch3_gate"],
            "ff3_spec_version": ff_man["ff_spec_version"],
            "m_t_choice": "M_A_tushare_adj_factor_daily_user_approved",
        },
        "group1_coverage_and_nan": {
            "low_coverage_factor_count_below_0_85_mean_non_nan": len(below85),
            "low_coverage_factors_below_0_85": below85,
            "bottom_30_lowest_coverage_factors": bottom30,
            "top10_lowest_coverage_brief": [{"factor_id": k, "mean_non_nan": v["mean_non_nan_dev_and_sel"]} for k, v in low_sorted[:10]],
            "reason_code_legend": REASON_NAMES,
            "files": {"monthly_csv": "group1_factor_monthly_coverage.csv"},
        },
        "group2_rank_scale": {
            "track_A_common_denom_sv_pres_invariance": _sv_track_sum("A_common_denom"),
            "track_B_frozen_N_valid_sv_pres_deviation_summary": _sv_track_sum("B_frozen_N_valid"),
            "by_track_and_sv_class_primary_open_d2": g2_class_summary,
            "dual_track_explanation": "Track A tests #396 pure common c_s scaling (all RANK divided by same U_count_t denominator, RANK-only scaling TSRANK fixed r/n); Track B tests #402 production r/N_valid per-input denominator vs integer r. On real panels, multi-RANK factors have sibling N_valid differences due to inner NaN mask heterogeneity (suspensions/zero-var CORR), breaking common c_s premise for part of the 159.",
            "C_group_19_factor_nums": C_GROUP_19,
            "D_group_13_factor_nums": D_GROUP_13,
            "files": {"factor_summary_csv": "group2_factor_summary.csv", "daily_ic_diff_csv": "group2_daily_ic_diff.csv"},
        },
        "group3_self_and_filter": {"alpha143": a143_stats, "alpha149": a149_stats},
        "group4_delta_and_anchor": group4_res,
        "runtime_seconds": round(time.monotonic() - t_start, 2),
        "group4_elapsed_seconds": group4_elapsed_s,
    }
    atomic_write_json(out_dir / "metrics.json", metrics)
    write_group4_csv(out_dir, group4_res)
    return metrics


def delay1d_mat(a: np.ndarray) -> np.ndarray:
    from ops_v1_engine import delay
    return delay(a, 1)





def write_group4_csv(out_dir: Path, group4_res: dict):
    rows = group4_res.pop("factor_rows_for_csv", None)
    if rows:
        keys = list(rows[0].keys())
        with (out_dir / "group4_delta_month_end_summary.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            for r in rows:
                w.writerow(r)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--npz", required=True)
    ap.add_argument("--ff3-parquet", required=True)
    ap.add_argument("--ff3-manifest", required=True)
    ap.add_argument("--decision-json", required=True)
    ap.add_argument("--pg-qfq-parquet", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--allow-partial-test-panel", action="store_true")
    args = ap.parse_args()
    globals()["_PG_QFQ_PARQUET_PATH"] = args.pg_qfq_parquet
    metrics = run_analysis(
        npz_path=Path(args.npz), ff3_parquet_path=Path(args.ff3_parquet), ff3_manifest_path=Path(args.ff3_manifest),
        decision_json_path=Path(args.decision_json), out_dir=Path(args.out_dir), smoke=args.smoke,
        allow_partial_test_panel=args.allow_partial_test_panel,
    )
    print(json.dumps({"ok": True, "runtime_s": metrics["runtime_seconds"], "factor_count": metrics["factor_count"], "track_A_sv_pres": metrics["group2_rank_scale"]["track_A_common_denom_sv_pres_invariance"], "track_B_sv_pres": metrics["group2_rank_scale"]["track_B_frozen_N_valid_sv_pres_deviation_summary"]}, ensure_ascii=False))
    return 0


def run_group4_impl(z, dates_all, codes6, factors, macro_defs, month_end_dates, t0_ymd, min_cs_n, pg_qfq_parquet, base_main, univ_fac, ts_fac, dates_fac):
    """Three price bases on month-end windows ending at t (slice ending row = t):
      P_pg_now   : local PG stock_daily_qfq non-PIT qfq prices (missing delisted stocks -> NaN)
      P_common   : fixed common-anchor qfq from raw × Tushare adj_factor (main input)
      P_pit_asof : exact as-of-t qfq (every price at s scaled to t currency: Q(s)/m_common(t)); at lag 0 equals raw close.
    """
    T_all = len(dates_all)
    N = len(codes6)
    i0 = dates_all.index("20101222") if "20101222" in dates_all else 0
    date_to_all_idx = {d: i for i, d in enumerate(dates_all)}

    # Load PG qfq close/high/low/open/preclose onto (T_all, N)
    pg_close = np.full((T_all, N), np.nan)
    if pg_qfq_parquet is not None and Path(pg_qfq_parquet).exists():
        pf_pg = pq.ParquetFile(str(pg_qfq_parquet))
        cidx = {c: j for j, c in enumerate(codes6)}
        didx = date_to_all_idx
        for batch in pf_pg.iter_batches(batch_size=250000, columns=["stock_code", "trade_date", "close"]):
            d_b = batch.to_pydict()
            for td, sc, cl in zip(d_b["trade_date"], d_b["stock_code"], d_b["close"]):
                if cl is None:
                    continue
                td_s = str(td).replace("-", "")[:8]
                if int(td_s) >= 20220104:
                    continue
                ti = didx.get(td_s)
                cj = cidx.get(str(sc))
                if ti is not None and cj is not None:
                    pg_close[ti, cj] = float(cl)
    # Map P_now into base_main window: scale all price leaves of base_main by ratio pg_close(t)/close_q_common(t)
    close_q_all = np.asarray(z["close_qfq"], dtype=np.float64)
    m_common_all = np.asarray(z["m_common"], dtype=np.float64)
    ratio_pg_over_common = pg_close / np.where(np.isfinite(close_q_all) & (close_q_all != 0), close_q_all, np.nan)
    # Where PG missing ratio NaN -> set P_now price NaN (stock dropped on that base)

    delta_factors = [f for f in factors if has_calls(parse(f["canonical_string"]), {"DELTA"})]
    eval_specs = [(f["factor_id"], f["canonical_string"]) for f in delta_factors]
    eval_specs += [("DELTA_CLOSE_20_direct", "CLOSE - DELAY(CLOSE, 20)"), ("DELTA_CLOSE_5_direct", "CLOSE - DELAY(CLOSE, 5)")]

    # Per spec accumulate Spearman & exact inversion pairs for pairs of bases:
    pair_specs = [
        ("pg_now_vs_pit_asof", ("pg_now", "pit_asof")),
        ("common_fixed_vs_pit_asof", ("common", "pit_asof")),
        ("pg_now_vs_common_fixed", ("pg_now", "common")),
    ]
    acc: dict[str, dict[str, list]] = {name: {"spearman": [], "inv_pairs": [], "tot_pairs": [], "k_cv": []} for name, _ in pair_specs}
    per_factor_acc: dict[tuple[str, str], dict] = {}
    raw_close_all = np.asarray(z["raw_close"], dtype=np.float64)
    max_asof_t0_check_diff = 0.0
    n_me_used = 0
    cf_check_samples: list[tuple[int, np.ndarray, np.ndarray]] = []

    for d_me in month_end_dates:
        if d_me not in date_to_all_idx:
            continue
        ti_full = date_to_all_idx[d_me]
        local_t = ti_full - i0
        if local_t < 0:
            continue
        w0_loc = max(0, local_t - 252)
        w1_loc = local_t + 1  # exclusive end -> slice includes t
        if local_t < 21:
            continue
        u_win = univ_fac[w0_loc:w1_loc]
        ts_win = ts_fac[w0_loc:w1_loc]

        # Common window base
        b_common = {k: v[w0_loc:w1_loc] for k, v in base_main.items()}
        m_t_row = m_common_all[ti_full]
        # P_pit as-of-t: scale price leaves by 1/m_common(t)
        inv_mt = np.where(np.isfinite(m_t_row) & (m_t_row > 0), 1.0 / np.where(m_t_row > 0, m_t_row, 1.0), np.nan)[None, :]
        b_pit = dict(b_common)
        for pk in ("OPEN", "HIGH", "LOW", "CLOSE", "VWAP"):
            b_pit[pk] = b_common[pk] * inv_mt
        # Self-check: as-of-t CLOSE at lag 0 must equal raw close on t
        raw_t_vec = raw_close_all[ti_full]
        asof_c_t = b_pit["CLOSE"][-1]
        chk_m = np.isfinite(raw_t_vec) & np.isfinite(asof_c_t) & (raw_t_vec > 0)
        if chk_m.any():
            max_asof_t0_check_diff = max(max_asof_t0_check_diff, float(np.max(np.abs(asof_c_t[chk_m] / raw_t_vec[chk_m] - 1.0))))

        # P_pg_now window base: multiply price leaves of common base by pg_close / close_q_common per row (preserves suspended NaN)
        pg_win_close = pg_close[w0_loc + i0:w1_loc + i0]
        cq_win = close_q_all[w0_loc + i0:w1_loc + i0]
        pg_ratio = np.where(np.isfinite(pg_win_close) & np.isfinite(cq_win) & (cq_win > 0), pg_win_close / np.where(cq_win > 0, cq_win, 1.0), np.nan)
        b_pg = dict(b_common)
        for pk in ("OPEN", "HIGH", "LOW", "CLOSE", "VWAP"):
            b_pg[pk] = b_common[pk] * pg_ratio

        ev_pg = OpsEvaluator(b_pg, u_win, ts_win, macro_defs, track_reasons=False)
        ev_cm = OpsEvaluator(b_common, u_win, ts_win, macro_defs, track_reasons=False)
        ev_pit = OpsEvaluator(b_pit, u_win, ts_win, macro_defs, track_reasons=False)

        row_u_mask = u_win[-1]
        k_vec = pg_close[ti_full] / np.where(raw_t_vec > 0, raw_t_vec, np.nan)
        k_valid = k_vec[np.isfinite(k_vec) & (k_vec > 0) & row_u_mask]
        k_cv = float(np.std(k_valid, ddof=1) / np.mean(k_valid)) if len(k_valid) > 10 else None
        for spec_name, expr in eval_specs:
            v_pg = ev_pg.eval_factor(expr)[0][-1]
            v_cm = ev_cm.eval_factor(expr)[0][-1]
            v_pit = ev_pit.eval_factor(expr)[0][-1]
            vecs = {"pg_now": v_pg, "common": v_cm, "pit_asof": v_pit}
            if spec_name == "DELTA_CLOSE_20_direct" and n_me_used < 3:
                cf_check_samples.append((local_t, v_pit.copy(), v_pg.copy()))

            for pair_label, (na, nb) in pair_specs:
                va, vb = vecs[na], vecs[nb]
                mfin = row_u_mask & np.isfinite(va) & np.isfinite(vb)
                if mfin.sum() < max(min_cs_n, 10):
                    continue
                a_v, b_v = va[mfin], vb[mfin]
                sp = spearman(a_v, b_v)
                inv_n, tot_n = kendall_inversion_pairs(a_v, b_v)
                a_acc = acc[pair_label]
                if sp is not None:
                    a_acc["spearman"].append(sp)
                a_acc["inv_pairs"].append(inv_n)
                a_acc["tot_pairs"].append(tot_n)
                if k_cv is not None:
                    a_acc["k_cv"].append(k_cv)
                fkey = (spec_name, pair_label)
                rec = per_factor_acc.setdefault(fkey, {"spearman": [], "inv": 0, "tot": 0, "factor_id": spec_name, "pair": pair_label})
                if sp is not None:
                    rec["spearman"].append(sp)
                rec["inv"] += inv_n
                rec["tot"] += tot_n
        n_me_used += 1

    pair_summary = {}
    for pair_label, _ in pair_specs:
        a = acc[pair_label]
        tot_inv = sum(a["inv_pairs"])
        tot_pairs = sum(a["tot_pairs"])
        pair_summary[pair_label] = {
            "n_month_end_cross_sections": len(a["spearman"]),
            "mean_spearman": float(np.mean(a["spearman"])) if a["spearman"] else None,
            "min_spearman": min(a["spearman"]) if a["spearman"] else None,
            "total_exact_strict_inversion_pairs": int(tot_inv),
            "total_exact_strict_comparable_pairs": int(tot_pairs),
            "overall_pair_inversion_rate": (tot_inv / tot_pairs) if tot_pairs else None,
            "mean_per_cross_section_K_i_coefficient_variation": float(np.mean(a["k_cv"])) if a["k_cv"] else None,
        }
    frows = []
    for (fname, plabel), rec in sorted(per_factor_acc.items()):
        frows.append({
            "factor_id": fname, "pair": plabel,
            "n_month_ends": len(rec["spearman"]),
            "mean_spearman": float(np.mean(rec["spearman"])) if rec["spearman"] else None,
            "min_spearman": min(rec["spearman"]) if rec["spearman"] else None,
            "inversion_pairs": rec["inv"], "comparable_pairs": rec["tot"],
            "pair_inversion_rate": (rec["inv"] / rec["tot"]) if rec["tot"] else None,
        })
    # Full daily exact closed-form DELTA_20 on all factor grid dates (no window loop):
    # P_pit(s;t) = raw_close(s) * adj(s) / adj(t) = close_q_common(s) / m_common(t)
    # => P_pit(t-20;t) = delay(raw_close, 20) * m_lag / m_cur (m = adj / adj(anchor), ratio cancels anchor)
    # Both legs masked by tradestatus==1 (CLOSE leaf NaN on suspended slots, matching OpsEvaluator CLOSE).
    from ops_v1_engine import delay as _delay2d
    m_full = np.asarray(z["m_common"][i0:], dtype=np.float64)
    rc_act = np.where(ts_fac == 1, np.asarray(z["raw_close"][i0:], dtype=np.float64), np.nan)
    m_lag = _delay2d(m_full, 20)
    m_cur_safe = np.where(np.isfinite(m_full) & (m_full != 0), m_full, np.nan)
    with np.errstate(all="ignore"):
        d20_asof_all = rc_act - _delay2d(rc_act, 20) * (m_lag / m_cur_safe)
        pg_close_fac = np.where(ts_fac == 1, pg_close[i0:], np.nan)
        d20_pg_all = pg_close_fac - _delay2d(pg_close_fac, 20)
    cf_err_pit = 0.0
    cf_err_pg = 0.0
    for loc_t_s, ref_pit_v, ref_pg_v in cf_check_samples:
        mp = np.isfinite(d20_asof_all[loc_t_s]) & np.isfinite(ref_pit_v) & (np.abs(ref_pit_v) > 1e-12)
        if mp.any():
            cf_err_pit = max(cf_err_pit, float(np.max(np.abs(d20_asof_all[loc_t_s][mp] / ref_pit_v[mp] - 1.0))))
        mg = np.isfinite(d20_pg_all[loc_t_s]) & np.isfinite(ref_pg_v) & (np.abs(ref_pg_v) > 1e-12)
        if mg.any():
            cf_err_pg = max(cf_err_pg, float(np.max(np.abs(d20_pg_all[loc_t_s][mg] / ref_pg_v[mg] - 1.0))))
    assert cf_err_pit < 1e-9 and cf_err_pg < 1e-9, f"closed-form DELTA20 mismatch vs engine: pit={cf_err_pit} pg={cf_err_pg}"
    d20_inv_rates = []
    rng_g4 = np.random.default_rng(413)
    for t in range(252, T_local := len(dates_fac)):
        uu = univ_fac[t] & np.isfinite(d20_asof_all[t]) & np.isfinite(d20_pg_all[t])
        cnt_u = int(uu.sum())
        if cnt_u < max(min_cs_n, 100):
            continue
        idx_u = np.flatnonzero(uu)
        # Sample up to 20,000 random pairs with fixed seed for daily series + compute exact on month-ends above
        n_samp = min(20000, cnt_u * (cnt_u - 1) // 2)
        pa = rng_g4.choice(idx_u, size=n_samp, replace=True)
        pb = rng_g4.choice(idx_u, size=n_samp, replace=True)
        diff_a = d20_asof_all[t][pa] - d20_asof_all[t][pb]
        diff_b = d20_pg_all[t][pa] - d20_pg_all[t][pb]
        valid_p = (pa != pb) & (diff_a != 0) & (diff_b != 0)
        if valid_p.sum() > 100:
            inv_r = float(np.mean(np.sign(diff_a[valid_p]) != np.sign(diff_b[valid_p])))
            d20_inv_rates.append(inv_r)
    pair_summary["direct_DELTA_20_full_daily_random20k_pair_check_pg_now_vs_pit_asof"] = {
        "n_eval_days": len(d20_inv_rates), "mean_pair_inversion_rate": float(np.mean(d20_inv_rates)) if d20_inv_rates else None,
        "p10_pair_inversion_rate": float(np.quantile(d20_inv_rates, 0.1)) if d20_inv_rates else None,
        "p90_pair_inversion_rate": float(np.quantile(d20_inv_rates, 0.9)) if d20_inv_rates else None,
        "method": "Closed-form exact as-of-t DELTA20 vs PG stock_daily_qfq DELTA20 on all factor grid dates, 20k fixed-seed random stock pairs per day",
        "closed_form_vs_engine_max_rel_diff_pit": cf_err_pit,
        "closed_form_vs_engine_max_rel_diff_pg": cf_err_pg,
    }
    return {
        "month_ends_used_count": n_me_used,
        "month_ends_range": [month_end_dates[0] if month_end_dates else None, month_end_dates[-1] if month_end_dates else None],
        "asof_t_lag0_close_equals_raw_close_max_rel_diff": max_asof_t0_check_diff,
        "pairwise_anchor_comparison_summary": pair_summary,
        "delta_factor_count_in_191": len(delta_factors),
        "delta_factor_nums": sorted(int(f["factor_id"][5:]) for f in delta_factors),
        "method_note": "Pair inversion counts exact over all comparable strict pairs on common Universe cross-section at each month-end (not subsampled); bases share same ops_v1 engine and same U_t mask.",
        "factor_rows_for_csv": frows,
    }


if __name__ == "__main__":
    raise SystemExit(main())
