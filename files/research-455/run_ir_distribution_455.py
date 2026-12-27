"""#455 formal offline runner: 191 frozen Alpha factors (gtja191_v1 / ops_v1, RANK r/N_valid)
Factor Return f_k series for d=1..5 on local non-Holdout panel, IR/IR_std distributions,
HAC + non-overlap + BH-FDR robust inference reference columns, factor-return pairwise
Pearson & Spearman correlation matrices, descriptive xi sensitivity curves and Tushare
tail-fill source sensitivity.

Strict non-goals enforced:
- Offline 0 upstream requests (no baostock/Tushare/fuyao imports or calls), 0 PG connections,
  0 PG writes/DDL. Refuses any panel date >= 20220104 and asserts every realized return end
  date < 20220104.
- Does NOT select/recommend xi or significance thresholds; outputs descriptive curves only.
- Never edits main or any other branch; writes only under --out-dir.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import multiprocessing as mp
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pandas as pd
import scipy
from scipy.stats import spearmanr

HERE = Path(__file__).resolve().parent
RESEARCH413_DIR = HERE.parent / "research-413"
sys.path.insert(0, str(RESEARCH413_DIR))
sys.path.insert(0, str(HERE))

from dsl_parser import parse
from ops_v1_engine import OpsEvaluator
from fk_stats_core import (
    SKIP_OK,
    SKIP_REASON_NAMES,
    bh_adjusted_qvalues,
    connected_components_stats,
    corr_distribution_summary,
    forward_return_matrix,
    greedy_dedup_selection,
    industry_fwl_factor_return,
    lstsq_reference_fk,
    pairwise_corr_matrices,
    single_factor_metrics,
)

HOLDOUT_START_YMD = "20220104"
HOLDOUT_START_ISO = "2022-01-04"
DEV_START_ISO, DEV_END_ISO = "2012-01-04", "2017-04-28"
SEL_START_ISO, SEL_END_ISO = "2017-05-02", "2021-12-31"
DS = (1, 2, 3, 4, 5)
D_MAIN = 2
MIN_CS_N = 250
MIN_RESID_DF = 100
MIN_PAIR_OVERLAP = 120
XI_GRID = [0.3, 0.4, 0.5, 0.6, 0.7, 0.8]
EXPECTED_PANEL_SHA = "sha256:7af8c62ab47a0067c8c18ddca7204d2af98cd076cb019c43397a495449ed6914"
EXPECTED_FF3_SHA = "sha256:965648c54fb3a1d8ecbf335a15931bef87186f75683160e3bcdf1153bbc1763a"
EXPECTED_INPUT_DATA_VERSION = "sha256:e6eaad2e69cbda85508a26efe78ed2e0c30310854793eaa3fa0d35d734261419"
EXPECTED_FORMULA_SET_HASH = "sha256:9c7ff72b8d09c61914092e32750ae2f732138dbcc35fbf0cd5519a8b9eae9682"
BASE_COMMIT_413 = "96497061d84393457cd185eedebf0e65f40405cf"
DURABLE_PANEL_PATH = "/Users/noasasme/Documents/qstock_research_data/issue-413/staging/panel_full.npz"
DURABLE_FF3_PATH = "/Users/noasasme/Documents/qstock_research_data/issue-413/staging/ff3_formal/ff3_classic_bm_v1_series.parquet"

_G: dict[str, Any] = {}
_WORKER_EV: OpsEvaluator | None = None


def canonical_sha256(obj: Any) -> str:
    blob = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(blob).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 24), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def to_iso(ymd: str) -> str:
    return f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}"


def _get_worker_ev() -> OpsEvaluator:
    global _WORKER_EV
    if _WORKER_EV is None:
        _WORKER_EV = OpsEvaluator(
            _G["base"],
            _G["univ"],
            _G["ts_mat"],
            _G["macro_defs"],
            rank_scale="percentile_0_1",
            track_reasons=False,
        )
    return _WORKER_EV


def _eval_one_factor(task: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    fid = task["factor_id"]
    num = int(task["num"])
    ast = parse(task["canonical_string"])
    ev = _get_worker_ev()
    vp, _ = ev.eval_factor(ast)
    vp = np.asarray(vp, dtype=np.float64)
    with np.errstate(all="ignore"):
        vp = np.where(np.isfinite(vp), vp, np.nan)

    open_q = _G["base"]["OPEN"]
    close_q = _G["base"]["CLOSE"]
    gids = _G["gids"]
    univ = _G["univ"]
    dates = _G["dates"]
    T = len(dates)
    dev_m = _G["split_masks"]["dev_repro"]
    sel_m = _G["split_masks"]["selection"]

    fk_primary = np.full((5, T), np.nan, dtype=np.float64)
    fk_cc = np.full((5, T), np.nan, dtype=np.float64)
    fk_raw = np.full((5, T), np.nan, dtype=np.float64)
    ncs_primary = np.zeros((5, T), dtype=np.int32)
    skip_primary = np.zeros((5, T), dtype=np.int8)

    lstsq_max_abs_diff = 0.0
    lstsq_max_fwl_diff = 0.0
    lstsq_max_rank_diff = 0
    lstsq_n_checked = 0

    for basis in ("next_open_to_next_open", "close_to_close"):
        for di, d in enumerate(DS):
            R, time_ok, _end_idx, _start_idx = forward_return_matrix(
                open_q, close_q, d, basis, dates, HOLDOUT_START_YMD
            )
            res = industry_fwl_factor_return(
                vp, R, gids, univ, time_ok,
                min_n=MIN_CS_N, min_resid_df=MIN_RESID_DF,
                scale_mode="spec_recommended_zresid",
            )
            if basis == "next_open_to_next_open":
                fk_primary[di] = res["f_k"]
                ncs_primary[di] = res["n_cross_section"]
                skip_primary[di] = res["skip_reason"]

                # Deterministic sampled real cross-sections checked against brute-force np.linalg.lstsq
                rng = np.random.default_rng(455000 + num * 100 + d)
                for scope_m in (dev_m, sel_m):
                    cand_t = np.flatnonzero(scope_m & (res["skip_reason"] == SKIP_OK))
                    if cand_t.size:
                        picks = rng.choice(cand_t, size=min(2, cand_t.size), replace=False)
                        for t in picks:
                            t = int(t)
                            S = univ[t] & np.isfinite(vp[t]) & np.isfinite(R[t])
                            ref = lstsq_reference_fk(
                                vp[t][S], R[t][S], gids[t][S],
                                scale_mode="spec_recommended_zresid",
                            )
                            lstsq_n_checked += 1
                            if ref["f_k"] is None:
                                raise RuntimeError(f"lstsq ref None for {fid} d={d} t={t} despite skip==OK")
                            d_fk = abs(float(res["f_k"][t]) - float(ref["f_k"]))
                            d_fwl = abs(float(res["f_k"][t]) - float(ref["f_fwl"]))
                            d_rk = abs(int(res["rank_z"][t]) - int(ref["rank_z"]))
                            lstsq_max_abs_diff = max(lstsq_max_abs_diff, d_fk)
                            lstsq_max_fwl_diff = max(lstsq_max_fwl_diff, d_fwl)
                            lstsq_max_rank_diff = max(lstsq_max_rank_diff, d_rk)

                res_raw = industry_fwl_factor_return(
                    vp, R, gids, univ, time_ok,
                    min_n=MIN_CS_N, min_resid_df=MIN_RESID_DF,
                    scale_mode="report_literal_raw_resid",
                )
                fk_raw[di] = res_raw["f_k"]
            else:
                fk_cc[di] = res["f_k"]
            del R, res

    u_dev_n = int((univ & dev_m[:, None]).sum())
    u_sel_n = int((univ & sel_m[:, None]).sum())
    u_dev_fin = int(np.isfinite(vp[univ & dev_m[:, None]]).sum())
    u_sel_fin = int(np.isfinite(vp[univ & sel_m[:, None]]).sum())

    # First valid f_k dates per d (in primary basis)
    first_valid_by_d: dict[str, str | None] = {}
    for di, d in enumerate(DS):
        idxs = np.flatnonzero(np.isfinite(fk_primary[di]) & (dev_m | sel_m))
        first_valid_by_d[str(d)] = to_iso(dates[int(idxs[0])]) if idxs.size else None

    return {
        "num": num,
        "factor_id": fid,
        "fk_primary": fk_primary,
        "fk_cc": fk_cc,
        "fk_raw": fk_raw,
        "ncs_primary": ncs_primary,
        "skip_primary": skip_primary,
        "u_non_nan": {
            "dev_repro_pooled": u_dev_fin / u_dev_n if u_dev_n else None,
            "selection_pooled": u_sel_fin / u_sel_n if u_sel_n else None,
        },
        "first_valid_fk_date_primary": first_valid_by_d,
        "lstsq_check": {
            "n_checked": lstsq_n_checked,
            "max_abs_f_k_diff_vs_lstsq": lstsq_max_abs_diff,
            "max_abs_f_k_diff_vs_fwl_projection": lstsq_max_fwl_diff,
            "max_abs_rank_z_diff_vs_svd_rank": lstsq_max_rank_diff,
        },
        "elapsed_s": round(time.monotonic() - t0, 3),
    }


def _dist_of_values(vals: list[float | None]) -> dict[str, Any]:
    a = np.array([v for v in vals if v is not None and np.isfinite(v)], dtype=np.float64)
    if a.size == 0:
        return {"n_nonnull": 0, "n_total": len(vals), "mean": None, "median": None, "std": None,
                "p10": None, "p25": None, "p75": None, "p90": None, "min": None, "max": None, "positive_ratio": None}
    return {
        "n_nonnull": int(a.size),
        "n_total": len(vals),
        "mean": float(np.mean(a)),
        "median": float(np.median(a)),
        "std": float(np.std(a, ddof=1)) if a.size > 1 else None,
        "p10": float(np.quantile(a, 0.10)),
        "p25": float(np.quantile(a, 0.25)),
        "p75": float(np.quantile(a, 0.75)),
        "p90": float(np.quantile(a, 0.90)),
        "min": float(np.min(a)),
        "max": float(np.max(a)),
        "positive_ratio": float(np.mean(a > 0.0)),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="/Users/noasasme/.pi-desktop/scratch/qstock-455-data")
    ap.add_argument("--out-dir", default=str(HERE / "results"))
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--smoke", action="store_true", help="Only 8 factors for pipeline self-check; non-formal")
    args = ap.parse_args()

    t_start = time.monotonic()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir = Path(args.data_dir)

    # Verify code base branch / commit binding (record HEAD sha)
    import subprocess
    head_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=HERE, capture_output=True, text=True, check=True).stdout.strip()
    branch_name = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=HERE, capture_output=True, text=True, check=True).stdout.strip()

    # 1. Input integrity checks (SHA256 + canonical input_data_version + CH-3 gate)
    decision_path = RESEARCH413_DIR / "alpha191_errata_decision.json"
    decision_sha = sha256_file(decision_path)
    d_json = json.loads(decision_path.read_text(encoding="utf-8"))
    assert d_json["formula_version"] == "gtja191_v1"
    assert d_json["op_semantics_version"] == "ops_v1"
    assert d_json["formula_set_hash"] == EXPECTED_FORMULA_SET_HASH

    npz_path = data_dir / "panel_full.npz"
    ff3_path = data_dir / "ff3_formal" / "ff3_classic_bm_v1_series.parquet"
    ff3_man_path = data_dir / "ff3_formal" / "ff3_manifest.json"
    input_man_path = data_dir / "INPUT_SNAPSHOT_MANIFEST_FULL.json"
    fill_man_path = data_dir / "tushare_fill_manifest.json"

    npz_sha = sha256_file(npz_path)
    ff3_sha = sha256_file(ff3_path)
    assert npz_sha == EXPECTED_PANEL_SHA, f"panel sha mismatch: {npz_sha}"
    assert ff3_sha == EXPECTED_FF3_SHA, f"ff3 sha mismatch: {ff3_sha}"
    fm_in = json.loads(input_man_path.read_text(encoding="utf-8"))
    idv_recomputed = canonical_sha256(fm_in["binding_payload"])
    assert idv_recomputed == fm_in["input_data_version"] == EXPECTED_INPUT_DATA_VERSION
    ff_man = json.loads(ff3_man_path.read_text(encoding="utf-8"))
    assert ff_man["ch3_gate"]["approved"] is True
    ff3_man_sha = sha256_file(ff3_man_path)
    assert ff3_man_sha == "sha256:c0d39fce2d6cfd26328aaea7174742aff2d6dfe247d98cfde9df5a9b85b0e942"

    m_fill = json.loads(fill_man_path.read_text(encoding="utf-8"))
    fill_dates_ymd = sorted({str(rec["min_date"]) for rec in m_fill["shards"].values()})
    assert len(fill_dates_ymd) == 168 and fill_dates_ymd[0] == "20210427" and fill_dates_ymd[-1] == "20211231"
    fill_dates_set = set(fill_dates_ymd)

    # 2. Load formal panel on factor grid (from 2010-12-22 fixed staging anchor)
    npz_f = np.load(str(npz_path), allow_pickle=False)
    pmeta = json.loads(str(npz_f["panel_meta_json"].item()))
    assert not pmeta["partial_test_mode"]
    dates_all = [str(x) for x in npz_f["dates"]]
    assert max(int(x) for x in dates_all) < int(HOLDOUT_START_YMD), "panel contains Holdout dates!"
    i0 = dates_all.index("20101222")
    dates = dates_all[i0:]
    iso_dates = [to_iso(d) for d in dates]
    T = len(dates)
    N = len(npz_f["codes6"])
    assert all(int(d) < int(HOLDOUT_START_YMD) for d in dates)

    def sub(name: str) -> np.ndarray:
        return np.array(npz_f[name][i0:], dtype=np.float64)

    open_q = sub("open_qfq")
    close_q = sub("close_qfq")
    b_open = np.asarray(npz_f["b_open"][i0:], dtype=np.float64)[:, None]
    b_close = np.asarray(npz_f["b_close"][i0:], dtype=np.float64)[:, None]
    ff_rows = pq.read_table(str(ff3_path)).to_pylist()
    ff_by_d = {str(r["trade_date"]).replace("-", ""): (float(r["MKT"]), float(r["SMB"]), float(r["HML"])) for r in ff_rows}
    mkt_v = np.array([ff_by_d[d][0] if d in ff_by_d else np.nan for d in dates], dtype=np.float64)[:, None]
    smb_v = np.array([ff_by_d[d][1] if d in ff_by_d else np.nan for d in dates], dtype=np.float64)[:, None]
    hml_v = np.array([ff_by_d[d][2] if d in ff_by_d else np.nan for d in dates], dtype=np.float64)[:, None]
    for arr in (mkt_v, smb_v, hml_v):
        assert np.isfinite(arr).all(), "FF3 series missing on factor grid date"

    base = {
        "OPEN": open_q, "HIGH": sub("high_qfq"), "LOW": sub("low_qfq"), "CLOSE": close_q,
        "VWAP": sub("vwap_qfq"), "VOLUME": sub("volume"), "AMOUNT": sub("amount_wan"), "RET": sub("ret"),
        "BENCH_CLOSE": np.broadcast_to(b_close, (T, N)).copy(),
        "BENCH_OPEN": np.broadcast_to(b_open, (T, N)).copy(),
        "MKT": np.broadcast_to(mkt_v, (T, N)).copy(),
        "SMB": np.broadcast_to(smb_v, (T, N)).copy(),
        "HML": np.broadcast_to(hml_v, (T, N)).copy(),
    }
    univ = np.array(npz_f["univ"][i0:], dtype=bool)
    ts_mat = np.array(npz_f["tradestatus"][i0:], dtype=np.int64)
    gids = np.array(npz_f["industry_idx"][i0:], dtype=np.int32)
    assert int(gids.min()) >= 0 and int(gids.max()) <= 38
    npz_f.close()

    factors_all = sorted(d_json["factors"], key=lambda f: f["num"])
    if args.smoke:
        smoke_nums = {1, 30, 108, 115, 143, 149, 190, 191}
        factors = [f for f in factors_all if int(f["num"]) in smoke_nums]
    else:
        factors = factors_all
    K = len(factors)
    factor_ids = [f["factor_id"] for f in factors]
    factor_nums = [int(f["num"]) for f in factors]

    split_masks = {
        "dev_repro": np.array([(DEV_START_ISO <= s <= DEV_END_ISO) for s in iso_dates], dtype=bool),
        "selection": np.array([(SEL_START_ISO <= s <= SEL_END_ISO) for s in iso_dates], dtype=bool),
    }
    union_mask = split_masks["dev_repro"] | split_masks["selection"]
    # Verify dev and selection are adjacent trading days (no trading-day gap)
    dev_last_idx = int(np.flatnonzero(split_masks["dev_repro"])[-1])
    sel_first_idx = int(np.flatnonzero(split_masks["selection"])[0])
    assert sel_first_idx == dev_last_idx + 1, "unexpected trading-day gap between dev_repro and selection"

    _G.clear()
    _G.update({
        "base": base, "univ": univ, "ts_mat": ts_mat, "gids": gids,
        "dates": dates, "macro_defs": d_json["macro_definitions"], "split_masks": split_masks,
    })

    print(f"[455] starting factor loop K={K} T={T} N={N} workers={args.workers} smoke={args.smoke}", flush=True)
    fk_open = np.full((5, T, K), np.nan, dtype=np.float64)
    fk_cc = np.full((5, T, K), np.nan, dtype=np.float64)
    fk_raw = np.full((5, T, K), np.nan, dtype=np.float64)
    ncs_open = np.zeros((5, T, K), dtype=np.int32)
    skip_open = np.zeros((5, T, K), dtype=np.int8)
    per_factor_meta: dict[str, dict[str, Any]] = {}

    ctx = mp.get_context("fork")
    with ctx.Pool(processes=args.workers) as pool:
        for n_done, r in enumerate(pool.imap_unordered(_eval_one_factor, factors, chunksize=1), start=1):
            k_idx = factor_ids.index(r["factor_id"])
            fk_open[:, :, k_idx] = r["fk_primary"]
            fk_cc[:, :, k_idx] = r["fk_cc"]
            fk_raw[:, :, k_idx] = r["fk_raw"]
            ncs_open[:, :, k_idx] = r["ncs_primary"]
            skip_open[:, :, k_idx] = r["skip_primary"]
            per_factor_meta[r["factor_id"]] = {
                "factor_num": int(r["num"]),
                "u_non_nan": r["u_non_nan"],
                "first_valid_fk_date_primary": r["first_valid_fk_date_primary"],
                "lstsq_check": r["lstsq_check"],
                "elapsed_factor_total_s": r["elapsed_s"],
            }
            if n_done % 10 == 0 or n_done == K:
                el = time.monotonic() - t_start
                print(f"[455] finished {n_done}/{K} factors in {el:.1f}s (last {r['factor_id']} {r['elapsed_s']}s)", flush=True)

    lstsq_total_checked = sum(v["lstsq_check"]["n_checked"] for v in per_factor_meta.values())
    lstsq_max_abs = max(v["lstsq_check"]["max_abs_f_k_diff_vs_lstsq"] for v in per_factor_meta.values())
    lstsq_max_fwl = max(v["lstsq_check"]["max_abs_f_k_diff_vs_fwl_projection"] for v in per_factor_meta.values())
    lstsq_max_rk = max(v["lstsq_check"]["max_abs_rank_z_diff_vs_svd_rank"] for v in per_factor_meta.values())
    assert lstsq_max_abs < 1e-9 and lstsq_max_fwl < 1e-9 and lstsq_max_rk == 0, (
        f"lstsq cross-check failed: {lstsq_max_abs}, {lstsq_max_fwl}, {lstsq_max_rk}"
    )
    print(f"[455] lstsq cross-checks passed: {lstsq_total_checked} cross-sections, max |diff|={lstsq_max_abs:.3e}", flush=True)

    # 3. Endpoints per (basis, d) for exposure dates
    end_idx_map: dict[tuple[str, int], np.ndarray] = {}
    start_idx_map: dict[tuple[str, int], np.ndarray] = {}
    b_ok_map: dict[tuple[str, int], np.ndarray] = {}
    for basis in ("next_open_to_next_open", "close_to_close"):
        for d in DS:
            _R, b_ok, end_idx, start_idx = forward_return_matrix(
                open_q, close_q, d, basis, dates, HOLDOUT_START_YMD
            )
            b_ok_map[(basis, d)] = b_ok
            end_idx_map[(basis, d)] = end_idx
            start_idx_map[(basis, d)] = start_idx
            del _R

    # Precompute fill-touch masks per (basis, d) over exposure date t:
    # True iff entry or exit open price date is one of the 168 Tushare fill dates (next_open),
    # or close-to-close endpoint date is in fill dates.
    fill_touch_mask: dict[tuple[str, int], np.ndarray] = {}
    for basis in ("next_open_to_next_open", "close_to_close"):
        for d in DS:
            si = start_idx_map[(basis, d)]
            ei = end_idx_map[(basis, d)]
            tm = np.zeros(T, dtype=bool)
            for t in np.flatnonzero(union_mask):
                if not b_ok_map[(basis, d)][t]:
                    continue
                s_d = dates[int(si[t])]
                e_d = dates[int(ei[t])]
                tm[t] = (s_d in fill_dates_set) or (e_d in fill_dates_set)
            fill_touch_mask[(basis, d)] = tm

    # Window & boundary disclosure
    win_defs = {"dev_repro": (DEV_START_ISO, DEV_END_ISO), "selection": (SEL_START_ISO, SEL_END_ISO)}
    windows_block: dict[str, Any] = {}
    boundary_dates_lists: dict[str, Any] = {}
    for wk, (ws, we) in win_defs.items():
        ridx = np.flatnonzero(split_masks[wk])
        boundary_dates_lists[wk] = {}
        for basis in ("next_open_to_next_open", "close_to_close"):
            for d in DS:
                excl_idx = [int(t) for t in ridx if not b_ok_map[(basis, d)][t]]
                boundary_dates_lists[wk][f"{basis}_d{d}"] = {
                    "count": len(excl_idx),
                    "dates": [iso_dates[t] for t in excl_idx],
                }
        windows_block[wk] = {"start": ws, "end": we, "n_exposure_days": int(ridx.size)}
    windows_block["all_research"] = {
        "start": DEV_START_ISO, "end": SEL_END_ISO,
        "n_exposure_days": int(union_mask.sum()),
        "note": "Union of dev_repro and selection exposure dates; verified adjacent trading days (no gap).",
    }

    # 4. Persist daily factor return artifacts FIRST (so stats can be independently reloaded)
    factor_files: list[Path] = []
    # 4a. Primary long Parquet on union exposure dates (dev_repro U selection)
    u_rows = np.flatnonzero(union_mask)
    u_iso = [iso_dates[t] for t in u_rows]
    u_split = ["dev_repro" if split_masks["dev_repro"][t] else "selection" for t in u_rows]
    u_dates_dt = [dt.date(int(d[:4]), int(d[5:7]), int(d[8:10])) for d in u_iso]

    n_u = len(u_rows)
    total_rows = n_u * K * 5
    cols: dict[str, Any] = {
        "trade_date": np.empty(total_rows, dtype=object),
        "factor_id": np.empty(total_rows, dtype=object),
        "horizon_d": np.empty(total_rows, dtype=np.int32),
        "return_price_basis": np.empty(total_rows, dtype=object),
        "residual_scale_mode": np.empty(total_rows, dtype=object),
        "winsorize_mean_3sd": np.ones(total_rows, dtype=bool),
        "split": np.empty(total_rows, dtype=object),
        "f_k": np.empty(total_rows, dtype=np.float64),
        "realized_end_trade_date": np.empty(total_rows, dtype=object),
        "n_cross_section": np.empty(total_rows, dtype=np.int64),
        "skip_reason": np.empty(total_rows, dtype=object),
    }
    pos = 0
    for di, d in enumerate(DS):
        eidx = end_idx_map[("next_open_to_next_open", d)]
        end_dt_u: list[Any] = []
        for t in u_rows:
            e = int(eidx[t])
            end_dt_u.append(dt.date(int(dates[e][:4]), int(dates[e][4:6]), int(dates[e][6:])) if e >= 0 else None)
        # Block layout: d-major -> factor-major -> date
        for k in range(K):
            sl = slice(pos, pos + n_u)
            cols["trade_date"][sl] = u_dates_dt
            cols["factor_id"][sl] = factor_ids[k]
            cols["horizon_d"][sl] = d
            cols["return_price_basis"][sl] = "next_open_to_next_open"
            cols["residual_scale_mode"][sl] = "spec_recommended_zresid"
            cols["split"][sl] = u_split
            fk_col = fk_open[di][u_rows, k]
            cols["f_k"][sl] = fk_col
            cols["realized_end_trade_date"][sl] = end_dt_u
            cols["n_cross_section"][sl] = ncs_open[di][u_rows, k]
            skip_col = skip_open[di][u_rows, k]
            cols["skip_reason"][sl] = [None if int(c) == SKIP_OK else SKIP_REASON_NAMES[int(c)] for c in skip_col]
            pos += n_u
    df_long = pd.DataFrame(cols)
    pa_table = pa.Table.from_pandas(df_long, preserve_index=False).replace_schema_metadata(None)
    assert pa.types.is_date32(pa_table.schema.field("trade_date").type), str(pa_table.schema)
    assert pa.types.is_date32(pa_table.schema.field("realized_end_trade_date").type), str(pa_table.schema)
    parquet_path = out_dir / "factor_returns_daily.parquet"
    pq.write_table(pa_table, str(parquet_path), compression="zstd", compression_level=3)
    del pa_table, df_long, cols
    factor_files.append(parquet_path)

    # 4b. Compact matrix npz (primary + secondary modes)
    npz_primary_path = out_dir / "factor_returns_primary_matrices.npz"
    np.savez_compressed(
        str(npz_primary_path),
        f_k=fk_open[:, u_rows, :],
        n_cross_section=ncs_open[:, u_rows, :],
        skip_reason=skip_open[:, u_rows, :],
        trade_date_iso=np.array(u_iso),
        split=np.array(u_split),
        factor_ids=np.array(factor_ids),
        horizon_d=np.array(DS, dtype=np.int32),
        skip_reason_names_json=np.array(json.dumps(SKIP_REASON_NAMES, ensure_ascii=False)),
    )
    factor_files.append(npz_primary_path)
    npz_sec_path = out_dir / "factor_returns_secondary_modes.npz"
    np.savez_compressed(
        str(npz_sec_path),
        f_k_next_open_report_literal_raw_resid=fk_raw[:, u_rows, :],
        f_k_close_to_close_zresid=fk_cc[:, u_rows, :],
        trade_date_iso=np.array(u_iso),
        split=np.array(u_split),
        factor_ids=np.array(factor_ids),
        horizon_d=np.array(DS, dtype=np.int32),
    )
    factor_files.append(npz_sec_path)

    for p in factor_files:
        sz = p.stat().st_size
        print(f"[455] wrote {p.name}: {sz/1e6:.2f} MB", flush=True)
        assert sz < 95 * 1024 * 1024, f"artifact {p.name} exceeds 95 MiB GitHub safety limit"

    # 5. Scope definitions (function of basis & d where fill-price-touch is involved)
    fill_row_mask = np.array([d in fill_dates_set for d in dates], dtype=bool)
    dev_capped_base = split_masks["dev_repro"]

    def scope_indices(scope_name: str, basis: str, d: int) -> np.ndarray:
        if scope_name == "dev_repro":
            m = split_masks["dev_repro"]
        elif scope_name == "selection":
            m = split_masks["selection"]
        elif scope_name == "all_research":
            m = union_mask
        elif scope_name == "selection_excl_fill_dates":
            m = split_masks["selection"] & (~fill_row_mask)
        elif scope_name == "all_research_excl_fill_dates":
            m = union_mask & (~fill_row_mask)
        elif scope_name == "selection_excl_fill_price_touch":
            m = split_masks["selection"] & (~fill_touch_mask[(basis, d)])
        elif scope_name == "dev_repro_realized_end_capped":
            # Exposure dates in dev_repro whose realized return endpoint <= dev_repro.end
            ei = end_idx_map[(basis, d)]
            m = np.zeros(T, dtype=bool)
            for t in np.flatnonzero(dev_capped_base):
                e = int(ei[t])
                m[t] = (e >= 0) and (iso_dates[e] <= DEV_END_ISO)
        else:
            raise ValueError(scope_name)
        return np.flatnonzero(m)

    # Compute IR metrics for a given (scope, basis, mode, d) matrix slice F (len_idx, K)
    def compute_ir_block(scope_name: str, basis: str, mode: str, d: int, idx: np.ndarray) -> tuple[pd.DataFrame, dict[str, Any], np.ndarray]:
        di = DS.index(d)
        src = fk_open if (basis == "next_open_to_next_open" and mode == "spec_recommended_zresid") else (
            fk_cc if basis == "close_to_close" else fk_raw
        )
        F = src[di][idx, :]  # (n_idx, K)
        sk = skip_open[di][idx, :] if (basis == "next_open_to_next_open" and mode == "spec_recommended_zresid") else None
        grid_idx = idx.astype(np.int64)  # absolute factor-grid trading-day indices
        rows_out: list[dict[str, Any]] = []
        for k in range(K):
            met = single_factor_metrics(F[:, k], grid_idx, d)
            row: dict[str, Any] = {
                "scope": scope_name, "return_price_basis": basis, "residual_scale_mode": mode,
                "horizon_d": d, "factor_id": factor_ids[k], "factor_num": factor_nums[k],
                "n_scope_days": len(idx),
                **{kk: met[kk] for kk in (
                    "N_eff", "factor_return_mean_daily", "factor_return_ann_report",
                    "factor_ir_report", "factor_ir_std_scale", "factor_ir_tstat_naive_report",
                    "degenerate_zero_variance", "t_hac_nw", "p_hac_nw", "hac_bandwidth_used",
                    "t_hac_lag_dminus1", "p_hac_lag_dminus1",
                    "nonoverlap_t_median", "nonoverlap_t_min", "nonoverlap_t_max", "n_phases_valid",
                )},
            }
            # skip reason breakdown (for primary mode from exact skip codes; secondary approximate via NaN counts)
            if sk is not None:
                col_s = sk[:, k]
                for code, nm in SKIP_REASON_NAMES.items():
                    if code != SKIP_OK:
                        row[f"skip_{nm}"] = int(np.sum(col_s == code))
            else:
                row["skip_nan_total"] = int(len(idx) - met["N_eff"])
            rows_out.append(row)
        df_b = pd.DataFrame(rows_out)
        q_w, m_w = bh_adjusted_qvalues(df_b["p_hac_nw"].tolist())
        df_b["bh_qvalue_within_d"] = q_w
        df_b["m_test_within_d"] = m_w
        df_b["bh_q_within_d_lt_0_05"] = [None if q is None else bool(q < 0.05) for q in q_w]
        df_b["bh_q_within_d_lt_0_10"] = [None if q is None else bool(q < 0.10) for q in q_w]

        ir_vals = df_b["factor_ir_report"].tolist()
        q_b_counts = df_b["p_hac_nw"].notna()
        summary = {
            "horizon_d": d,
            "n_scope_days": len(idx),
            "factor_ir_report_dist": _dist_of_values(ir_vals),
            "factor_ir_std_scale_dist": _dist_of_values(df_b["factor_ir_std_scale"].tolist()),
            "abs_ir_report_mean": float(np.nanmean(np.abs(np.array([x for x in ir_vals if x is not None], dtype=float)))) if any(x is not None for x in ir_vals) else None,
            "n_median_n_eff_ge_1000": int((df_b["N_eff"] >= 1000).sum()),
            "min_N_eff": int(df_b["N_eff"].min()),
            "max_N_eff": int(df_b["N_eff"].max()),
            "n_p_hac_nw_nonnull": int(q_b_counts.sum()),
            "m_test_within_d": m_w,
            "n_p_hac_nw_lt_0_05": int((df_b["p_hac_nw"] < 0.05).sum()),
            "n_bh_q_within_d_lt_0_05": int(sum(1 for q in q_w if q is not None and q < 0.05)),
            "n_bh_q_within_d_lt_0_10": int(sum(1 for q in q_w if q is not None and q < 0.10)),
            "n_naive_t_abs_gt_1_96": int((df_b["factor_ir_tstat_naive_report"].abs() > 1.959963984540054).sum()),
            "nonoverlap_median_abs_t_gt_1_96_factor_count": int(sum(
                1 for v in df_b["nonoverlap_t_median"].tolist() if v is not None and abs(v) > 1.959963984540054
            )),
            "skip_breakdown_sum": {c: int(df_b[c].sum()) for c in df_b.columns if c.startswith("skip_")},
        }
        # top/bottom 10 by signed IR_report (non-null)
        nonnull = df_b.dropna(subset=["factor_ir_report"]).sort_values(
            ["factor_ir_report", "factor_num"], ascending=[False, True]
        )
        summary["top10_by_ir_report"] = [
            {"factor_id": r["factor_id"], "ir_report": float(r["factor_ir_report"]), "ir_std": float(r["factor_ir_std_scale"])}
            for _, r in nonnull.head(10).iterrows()
        ]
        summary["bottom10_by_ir_report"] = [
            {"factor_id": r["factor_id"], "ir_report": float(r["factor_ir_report"]), "ir_std": float(r["factor_ir_std_scale"])}
            for _, r in nonnull.tail(10).iloc[::-1].iterrows()
        ]
        return df_b, summary, F

    ir_frames: list[pd.DataFrame] = []
    ir_summary: dict[str, Any] = {}

    # Primary scopes/bases/modes to compute
    ir_jobs: list[tuple[str, str, str]] = []
    for scope in ("dev_repro", "selection", "all_research"):
        ir_jobs.append((scope, "next_open_to_next_open", "spec_recommended_zresid"))
    for scope in ("selection_excl_fill_dates", "all_research_excl_fill_dates"):
        ir_jobs.append((scope, "next_open_to_next_open", "spec_recommended_zresid"))
    for scope in ("dev_repro", "selection", "all_research"):
        ir_jobs.append((scope, "next_open_to_next_open", "report_literal_raw_resid"))
        ir_jobs.append((scope, "close_to_close", "spec_recommended_zresid"))
    for scope in ("selection_excl_fill_price_touch", "dev_repro_realized_end_capped"):
        ir_jobs.append((scope, "next_open_to_next_open", "spec_recommended_zresid"))

    # Organize storage so global BH per (scope, basis, mode) computed across d=1..5
    block_cache_F: dict[tuple[str, int], np.ndarray] = {}
    for (scope, basis, mode) in ir_jobs:
        key = f"{scope}|{basis}|{mode}"
        ir_summary[key] = {}
        sub_frames = []
        for d in DS:
            idx = scope_indices(scope, basis, d)
            df_b, summ, F = compute_ir_block(scope, basis, mode, d, idx)
            sub_frames.append(df_b)
            ir_summary[key][f"d{d}"] = summ
            if basis == "next_open_to_next_open" and mode == "spec_recommended_zresid":
                block_cache_F[(scope, d)] = F
        big_sub = pd.concat(sub_frames, ignore_index=True)
        # Global BH across all 5 d families for this (scope, basis, mode)
        q_g, m_g = bh_adjusted_qvalues(big_sub["p_hac_nw"].tolist())
        big_sub["bh_qvalue_global"] = q_g
        big_sub["m_test_global"] = m_g
        big_sub["bh_q_global_lt_0_05"] = [None if q is None else bool(q < 0.05) for q in q_g]
        big_sub["bh_q_global_lt_0_10"] = [None if q is None else bool(q < 0.10) for q in q_g]
        for d in DS:
            gm = (big_sub["horizon_d"] == d)
            ir_summary[key][f"d{d}"]["m_test_global"] = m_g
            ir_summary[key][f"d{d}"]["n_bh_q_global_lt_0_05"] = int(big_sub.loc[gm, "bh_q_global_lt_0_05"].fillna(False).sum())
            ir_summary[key][f"d{d}"]["n_bh_q_global_lt_0_10"] = int(big_sub.loc[gm, "bh_q_global_lt_0_10"].fillna(False).sum())
        ir_frames.append(big_sub)
        print(f"[455] IR block done: {key}", flush=True)

    # Also fill_touch scope per-d varying exposure days -> count distinct n_scope_days handled in rows
    ir_by_factor_all = pd.concat(ir_frames, ignore_index=True)
    ir_by_factor_csv = out_dir / "ir_by_factor.csv"
    ir_by_factor_all.to_csv(ir_by_factor_csv, index=False)
    factor_files.append(ir_by_factor_csv)

    # IR distribution summary CSV
    ir_dist_rows: list[dict[str, Any]] = []
    for key, dmap in ir_summary.items():
        scope, basis, mode = key.split("|")
        for d in DS:
            s = dmap[f"d{d}"]
            dist = s["factor_ir_report_dist"]
            sdist = s["factor_ir_std_scale_dist"]
            ir_dist_rows.append({
                "scope": scope, "return_price_basis": basis, "residual_scale_mode": mode, "horizon_d": d,
                "n_scope_days": s["n_scope_days"],
                "ir_report_mean": dist["mean"], "ir_report_median": dist["median"], "ir_report_std": dist["std"],
                "ir_report_p10": dist["p10"], "ir_report_p25": dist["p25"], "ir_report_p75": dist["p75"], "ir_report_p90": dist["p90"],
                "ir_report_min": dist["min"], "ir_report_max": dist["max"], "ir_report_positive_ratio": dist["positive_ratio"],
                "ir_std_mean": sdist["mean"], "ir_std_median": sdist["median"], "ir_std_std": sdist["std"],
                "ir_std_p10": sdist["p10"], "ir_std_p25": sdist["p25"], "ir_std_p75": sdist["p75"], "ir_std_p90": sdist["p90"],
                "ir_std_min": sdist["min"], "ir_std_max": sdist["max"], "ir_std_positive_ratio": sdist["positive_ratio"],
                "min_N_eff": s["min_N_eff"], "max_N_eff": s["max_N_eff"], "m_test_within_d": s["m_test_within_d"],
                "m_test_global": s["m_test_global"],
                "n_p_hac_nw_lt_0_05": s["n_p_hac_nw_lt_0_05"],
                "n_bh_q_within_d_lt_0_05": s["n_bh_q_within_d_lt_0_05"],
                "n_bh_q_within_d_lt_0_10": s["n_bh_q_within_d_lt_0_10"],
                "n_bh_q_global_lt_0_05": s["n_bh_q_global_lt_0_05"],
                "n_bh_q_global_lt_0_10": s["n_bh_q_global_lt_0_10"],
                "n_naive_t_abs_gt_1_96": s["n_naive_t_abs_gt_1_96"],
                "nonoverlap_median_abs_t_gt_1_96_factor_count": s["nonoverlap_median_abs_t_gt_1_96_factor_count"],
            })
    ir_dist_csv = out_dir / "ir_distribution_summary.csv"
    pd.DataFrame(ir_dist_rows).to_csv(ir_dist_csv, index=False)
    factor_files.append(ir_dist_csv)

    # 6. Correlation matrices, distributions, xi sensitivity, top pairs
    corr_scopes_pearson_all_d = ["dev_repro", "selection", "all_research", "selection_excl_fill_dates", "all_research_excl_fill_dates"]
    corr_summary_rows: list[dict[str, Any]] = []
    corr_summary_json: dict[str, Any] = {}
    pearson_matrices: dict[tuple[str, int], dict[str, np.ndarray]] = {}
    spearman_matrices: dict[tuple[str, int], dict[str, np.ndarray]] = {}

    def _write_corr_csv(arr: np.ndarray, name: str, *, integer: bool = False) -> None:
        arr_use = arr.astype(np.int64) if integer else arr
        df_m = pd.DataFrame(arr_use, index=factor_ids, columns=factor_ids)
        p = out_dir / name
        df_m.to_csv(p, index=True, index_label="factor_id")
        factor_files.append(p)

    for scope in corr_scopes_pearson_all_d:
        for d in DS:
            F = block_cache_F[(scope, d)]
            pm = pairwise_corr_matrices(F, min_overlap=MIN_PAIR_OVERLAP, method="pearson")
            if d == D_MAIN or scope == "selection":
                pearson_matrices[(scope, d)] = pm
            summ = corr_distribution_summary(pm, min_overlap=MIN_PAIR_OVERLAP)
            corr_summary_json[f"pearson|{scope}|d{d}"] = summ
            iu = np.triu_indices(K, k=1)
            corr_summary_rows.append({
                "matrix_method": "pearson", "scope": scope, "horizon_d": d,
                "pairwise_pairs_total": summ["pairwise_pairs_total"],
                "pairwise_pairs_valid": summ["pairwise_pairs_valid"],
                "pairwise_pairs_excluded_overlap": summ["pairwise_pairs_excluded_overlap"],
                "pairwise_pairs_excluded_overlap_or_degenerate": summ["pairwise_pairs_excluded_overlap_or_degenerate"],
                "mean_pairwise_corr": summ.get("mean_pairwise_corr"),
                "median_pairwise_corr": summ.get("median_pairwise_corr"),
                "abs_corr_lt_0_1_ratio": summ.get("abs_corr_lt_0_1_ratio"),
                "abs_corr_ge_0_3_share": (summ.get("abs_corr_threshold_shares") or {}).get("ge_0.3"),
                "abs_corr_ge_0_5_share": (summ.get("abs_corr_threshold_shares") or {}).get("ge_0.5"),
                "abs_corr_ge_0_6_share": (summ.get("abs_corr_threshold_shares") or {}).get("ge_0.6"),
                "abs_corr_ge_0_7_share": (summ.get("abs_corr_threshold_shares") or {}).get("ge_0.7"),
                "signed_negative_corr_ratio": summ.get("signed_negative_corr_ratio"),
                "corr_p05": (summ.get("pairwise_quantiles") or {}).get("p05"),
                "corr_p10": (summ.get("pairwise_quantiles") or {}).get("p10"),
                "corr_p25": (summ.get("pairwise_quantiles") or {}).get("p25"),
                "corr_p50": (summ.get("pairwise_quantiles") or {}).get("p50"),
                "corr_p75": (summ.get("pairwise_quantiles") or {}).get("p75"),
                "corr_p90": (summ.get("pairwise_quantiles") or {}).get("p90"),
                "corr_p95": (summ.get("pairwise_quantiles") or {}).get("p95"),
            })
            # Save CSV matrices: d=2 for all 5 scopes; all d for selection
            if d == D_MAIN or scope == "selection":
                _write_corr_csv(pm["corr"], f"corr_pearson_d{d}_{scope}.csv")
            if d == D_MAIN:
                _write_corr_csv(pm["n_overlap"], f"corr_n_overlap_d2_{scope}.csv", integer=True)

        # Spearman comparison matrices at d_main=2 (f_k time-series Spearman on common non-NaN dates)
        F2 = block_cache_F[(scope, D_MAIN)]
        sm = pairwise_corr_matrices(F2, min_overlap=MIN_PAIR_OVERLAP, method="spearman")
        spearman_matrices[(scope, D_MAIN)] = sm
        ssumm = corr_distribution_summary(sm, min_overlap=MIN_PAIR_OVERLAP)
        corr_summary_json[f"spearman|{scope}|d{D_MAIN}"] = ssumm
        _write_corr_csv(sm["corr"], f"corr_spearman_d{D_MAIN}_{scope}.csv")
        corr_summary_rows.append({
            "matrix_method": "spearman", "scope": scope, "horizon_d": D_MAIN,
            "pairwise_pairs_total": ssumm["pairwise_pairs_total"],
            "pairwise_pairs_valid": ssumm["pairwise_pairs_valid"],
            "pairwise_pairs_excluded_overlap": ssumm["pairwise_pairs_excluded_overlap"],
            "pairwise_pairs_excluded_overlap_or_degenerate": ssumm["pairwise_pairs_excluded_overlap_or_degenerate"],
            "mean_pairwise_corr": ssumm.get("mean_pairwise_corr"),
            "median_pairwise_corr": ssumm.get("median_pairwise_corr"),
            "abs_corr_lt_0_1_ratio": ssumm.get("abs_corr_lt_0_1_ratio"),
            "abs_corr_ge_0_3_share": (ssumm.get("abs_corr_threshold_shares") or {}).get("ge_0.3"),
            "abs_corr_ge_0_5_share": (ssumm.get("abs_corr_threshold_shares") or {}).get("ge_0.5"),
            "abs_corr_ge_0_6_share": (ssumm.get("abs_corr_threshold_shares") or {}).get("ge_0.6"),
            "abs_corr_ge_0_7_share": (ssumm.get("abs_corr_threshold_shares") or {}).get("ge_0.7"),
            "signed_negative_corr_ratio": ssumm.get("signed_negative_corr_ratio"),
            "corr_p05": (ssumm.get("pairwise_quantiles") or {}).get("p05"),
            "corr_p10": (ssumm.get("pairwise_quantiles") or {}).get("p10"),
            "corr_p25": (ssumm.get("pairwise_quantiles") or {}).get("p25"),
            "corr_p50": (ssumm.get("pairwise_quantiles") or {}).get("p50"),
            "corr_p75": (ssumm.get("pairwise_quantiles") or {}).get("p75"),
            "corr_p90": (ssumm.get("pairwise_quantiles") or {}).get("p90"),
            "corr_p95": (ssumm.get("pairwise_quantiles") or {}).get("p95"),
        })
        print(f"[455] correlation matrices done: {scope}", flush=True)

    # Tabular CSV of pairwise correlation distributions (all Pearson scopes/d + Spearman d_main=2)
    corr_dist_csv = out_dir / "corr_pairwise_distribution_summary.csv"
    pd.DataFrame(corr_summary_rows).to_csv(corr_dist_csv, index=False)
    factor_files.append(corr_dist_csv)

    # Long-form corr parquet per #405 §2.5 for all_research d_main=2 (ordered pairs incl diagonal)
    pm_all2 = pearson_matrices[("all_research", D_MAIN)]
    long_rows = {
        "factor_id": np.repeat(np.array(factor_ids), K),
        "peer_factor_id": np.tile(np.array(factor_ids), K),
        "corr": pm_all2["corr"].ravel(),
        "n_overlap": pm_all2["n_overlap"].ravel().astype(np.int64),
        "valid": pm_all2["valid"].ravel(),
    }
    corr_pq_path = out_dir / "factor_return_corr_matrix_d2_all_research.parquet"
    pq.write_table(pa.Table.from_pydict(long_rows).replace_schema_metadata(None), str(corr_pq_path), compression="zstd")
    factor_files.append(corr_pq_path)

    # xi descriptive curves (components + greedy) on Pearson d=1..5 and Spearman d=2
    xi_curve_rows: list[dict[str, Any]] = []
    xi_curves_json: dict[str, Any] = {}
    for scope in ("dev_repro", "selection", "all_research"):
        for d in DS:
            if (scope, d) not in pearson_matrices:
                pm = pairwise_corr_matrices(block_cache_F[(scope, d)], min_overlap=MIN_PAIR_OVERLAP, method="pearson")
            else:
                pm = pearson_matrices[(scope, d)]
            ir_vals = ir_by_factor_all.loc[
                (ir_by_factor_all["scope"] == scope) & (ir_by_factor_all["return_price_basis"] == "next_open_to_next_open")
                & (ir_by_factor_all["residual_scale_mode"] == "spec_recommended_zresid") & (ir_by_factor_all["horizon_d"] == d),
                "factor_ir_report",
            ].tolist()
            # Align order to factor_ids (ir_by_factor appended in factor_ids order per d)
            sub_df = ir_by_factor_all.loc[
                (ir_by_factor_all["scope"] == scope) & (ir_by_factor_all["return_price_basis"] == "next_open_to_next_open")
                & (ir_by_factor_all["residual_scale_mode"] == "spec_recommended_zresid") & (ir_by_factor_all["horizon_d"] == d)
            ].sort_values("factor_num")
            assert sub_df["factor_id"].tolist() == factor_ids
            ir_vals = sub_df["factor_ir_report"].tolist()
            c_key = f"pearson|{scope}|d{d}"
            xi_curves_json[c_key] = []
            for xi in XI_GRID:
                c_abs = connected_components_stats(pm["corr"], pm["valid"], xi, abs_mode=True)
                c_sgn = connected_components_stats(pm["corr"], pm["valid"], xi, abs_mode=False)
                for kind, cres in (("components_abs_corr", c_abs), ("components_signed_corr", c_sgn)):
                    xi_curves_json[c_key].append({"curve_kind": kind, **cres})
                    xi_curve_rows.append({
                        "matrix_method": "pearson", "scope": scope, "horizon_d": d, "curve_kind": kind,
                        "xi": xi, "n_selected_or_components": cres["n_components"],
                        "n_singletons": cres["n_singletons"], "largest_component_size": cres["largest_component_size"],
                        "n_factors_in_non_singleton_components": cres["n_factors_in_non_singleton_components"],
                    })
                for mode_abs, omode, label in (
                    (True, "signed_ir_desc", "greedy_abs_edge_order_signed_ir"),
                    (True, "abs_ir_desc", "greedy_abs_edge_order_abs_ir"),
                    (True, "factor_num_asc", "greedy_abs_edge_order_factor_num"),
                    (False, "signed_ir_desc", "greedy_signed_edge_order_signed_ir"),
                ):
                    g = greedy_dedup_selection(
                        pm["corr"], pm["valid"], ir_vals, factor_nums, xi,
                        abs_mode=mode_abs, order_mode=omode,
                    )
                    # Within-selected max |corr| & mean |corr| among valid selected pairs
                    sel_idx = [i for i, fid in enumerate(factor_ids) if int(fid[5:]) in g["selected_factor_nums"]]
                    pair_abs_c = []
                    for ii in range(len(sel_idx)):
                        for jj in range(ii + 1, len(sel_idx)):
                            a_i, b_i = sel_idx[ii], sel_idx[jj]
                            if pm["valid"][a_i, b_i]:
                                pair_abs_c.append(abs(pm["corr"][a_i, b_i]))
                    max_abs_sel = max(pair_abs_c) if pair_abs_c else None
                    mean_abs_sel = float(np.mean(pair_abs_c)) if pair_abs_c else None
                    xi_curves_json[c_key].append({"curve_kind": label, "max_abs_pair_corr_within_selected": max_abs_sel, "mean_abs_pair_corr_within_selected": mean_abs_sel, **g})
                    xi_curve_rows.append({
                        "matrix_method": "pearson", "scope": scope, "horizon_d": d, "curve_kind": label,
                        "xi": xi, "n_selected_or_components": g["selected_count"],
                        "n_singletons": None, "largest_component_size": None,
                        "n_factors_in_non_singleton_components": None,
                        "max_abs_pair_corr_within_selected": max_abs_sel,
                        "mean_abs_pair_corr_within_selected": mean_abs_sel,
                    })
    # Spearman d=2 curves for selection and all_research (robustness to Pearson-only tails)
    for scope in ("selection", "all_research"):
        sm = spearman_matrices[(scope, D_MAIN)]
        sub_df = ir_by_factor_all.loc[
            (ir_by_factor_all["scope"] == scope) & (ir_by_factor_all["return_price_basis"] == "next_open_to_next_open")
            & (ir_by_factor_all["residual_scale_mode"] == "spec_recommended_zresid") & (ir_by_factor_all["horizon_d"] == D_MAIN)
        ].sort_values("factor_num")
        ir_vals = sub_df["factor_ir_report"].tolist()
        c_key = f"spearman|{scope}|d{D_MAIN}"
        xi_curves_json[c_key] = []
        for xi in XI_GRID:
            c_abs = connected_components_stats(sm["corr"], sm["valid"], xi, abs_mode=True)
            g1 = greedy_dedup_selection(sm["corr"], sm["valid"], ir_vals, factor_nums, xi, abs_mode=True, order_mode="signed_ir_desc")
            xi_curves_json[c_key].append({"curve_kind": "components_abs_corr", **c_abs})
            xi_curves_json[c_key].append({"curve_kind": "greedy_abs_edge_order_signed_ir", **g1})
            xi_curve_rows.append({
                "matrix_method": "spearman", "scope": scope, "horizon_d": D_MAIN, "curve_kind": "components_abs_corr",
                "xi": xi, "n_selected_or_components": c_abs["n_components"],
                "n_singletons": c_abs["n_singletons"], "largest_component_size": c_abs["largest_component_size"],
                "n_factors_in_non_singleton_components": c_abs["n_factors_in_non_singleton_components"],
            })
            xi_curve_rows.append({
                "matrix_method": "spearman", "scope": scope, "horizon_d": D_MAIN, "curve_kind": "greedy_abs_edge_order_signed_ir",
                "xi": xi, "n_selected_or_components": g1["selected_count"],
                "n_singletons": None, "largest_component_size": None, "n_factors_in_non_singleton_components": None,
            })

    xi_curve_csv = out_dir / "xi_sensitivity_curves.csv"
    pd.DataFrame(xi_curve_rows).to_csv(xi_curve_csv, index=False)
    factor_files.append(xi_curve_csv)

    # Top correlated pairs for #456 concrete case discussion
    top_pairs_rows: list[dict[str, Any]] = []
    top_pairs_json: dict[str, Any] = {}
    for scope in ("dev_repro", "selection", "all_research", "selection_excl_fill_dates"):
        for meth, mat_dict in (("pearson", pearson_matrices.get((scope, D_MAIN)) or pairwise_corr_matrices(block_cache_F[(scope, D_MAIN)], min_overlap=MIN_PAIR_OVERLAP, method="pearson")),
                               ("spearman", spearman_matrices.get((scope, D_MAIN)))):
            if mat_dict is None:
                continue
            sub_ir = ir_by_factor_all.loc[
                (ir_by_factor_all["scope"] == scope) & (ir_by_factor_all["return_price_basis"] == "next_open_to_next_open")
                & (ir_by_factor_all["residual_scale_mode"] == "spec_recommended_zresid") & (ir_by_factor_all["horizon_d"] == D_MAIN)
            ].set_index("factor_id")
            corr, valid, nov = mat_dict["corr"], mat_dict["valid"], mat_dict["n_overlap"]
            iu = np.triu_indices(K, k=1)
            flat_idx = np.arange(len(iu[0]))
            valid_flat = flat_idx[valid[iu]]
            order_abs = sorted(valid_flat, key=lambda x: (-abs(corr[iu][x]), int(iu[0][x]), int(iu[1][x])))
            order_pos = sorted(valid_flat, key=lambda x: (-corr[iu][x], int(iu[0][x]), int(iu[1][x])))
            order_neg = sorted(valid_flat, key=lambda x: (corr[iu][x], int(iu[0][x]), int(iu[1][x])))

            def _mk_record(
                x: int, rk: int, kind: str, *,
                _iu=iu, _sub_ir=sub_ir, _meth=meth, _scope=scope, _corr=corr, _nov=nov,
            ) -> dict[str, Any]:
                i, j = int(_iu[0][x]), int(_iu[1][x])
                fa, fb = factor_ids[i], factor_ids[j]
                va, vb = _sub_ir.loc[fa, "factor_ir_report"], _sub_ir.loc[fb, "factor_ir_report"]
                ira = float(va) if pd.notna(va) else None
                irb = float(vb) if pd.notna(vb) else None
                same_sign = (ira is not None and irb is not None and (ira * irb > 0))
                rec = {
                    "pair_kind": kind, "rank": rk, "matrix_method": _meth, "scope": _scope, "horizon_d": D_MAIN,
                    "factor_a": fa, "factor_b": fb, "corr": float(_corr[i, j]), "abs_corr": abs(float(_corr[i, j])),
                    "n_overlap": int(_nov[i, j]), "ir_report_a": ira, "ir_report_b": irb, "same_ir_sign": same_sign,
                }
                top_pairs_rows.append(rec)
                return rec

            ge06 = [x for x in order_abs if abs(corr[iu][x]) >= 0.6]
            ge06_recs = [_mk_record(x, r + 1, "abs_corr_ge_0_6_by_abs_order") for r, x in enumerate(ge06[:100])]
            top100_abs_recs = [_mk_record(x, r + 1, "top100_by_abs_corr") for r, x in enumerate(order_abs[:100])]
            top15_pos = [_mk_record(x, r + 1, "top15_largest_signed_corr") for r, x in enumerate(order_pos[:15])]
            top15_neg = [_mk_record(x, r + 1, "top15_smallest_signed_corr") for r, x in enumerate(order_neg[:15])]
            key = f"{meth}|{scope}|d{D_MAIN}"
            top_pairs_json[key] = {
                "n_pairs_abs_corr_ge_0_6_valid": len(ge06),
                "n_pairs_abs_corr_ge_0_3_valid": sum(1 for x in valid_flat if abs(corr[iu][x]) >= 0.3),
                "top30_abs_corr_ge_0_6": ge06_recs[:30],
                "top30_abs_corr_ge_0_6_shortfall_note": (f"Only {len(ge06)} valid pairs have |corr|>=0.6" if len(ge06) < 30 else None),
                "top10_overall_by_abs_corr": top100_abs_recs[:10],
                "top15_largest_signed_corr": top15_pos,
                "top15_smallest_signed_corr": top15_neg,
            }
    # Fill CSV with unique rows (dedup identical records written by multiple pair_kind passes kept for ranking trace)
    top_pairs_df = pd.DataFrame(top_pairs_rows)
    top_pairs_csv = out_dir / "top_corr_pairs_d2.csv"
    top_pairs_df.to_csv(top_pairs_csv, index=False)
    factor_files.append(top_pairs_csv)

    # 7. Tushare fill 168-day sensitivity comparison (IR & correlation matrix & xi-edge flips)
    fill_sens: dict[str, Any] = {}
    for d in DS:
        for base_scope, excl_scope in (("selection", "selection_excl_fill_dates"), ("all_research", "all_research_excl_fill_dates")):
            df_full = ir_by_factor_all.loc[
                (ir_by_factor_all["scope"] == base_scope) & (ir_by_factor_all["return_price_basis"] == "next_open_to_next_open")
                & (ir_by_factor_all["residual_scale_mode"] == "spec_recommended_zresid") & (ir_by_factor_all["horizon_d"] == d)
            ].sort_values("factor_num")
            df_ex = ir_by_factor_all.loc[
                (ir_by_factor_all["scope"] == excl_scope) & (ir_by_factor_all["return_price_basis"] == "next_open_to_next_open")
                & (ir_by_factor_all["residual_scale_mode"] == "spec_recommended_zresid") & (ir_by_factor_all["horizon_d"] == d)
            ].sort_values("factor_num")
            a = df_full["factor_ir_report"].to_numpy(dtype=float)
            b = df_ex["factor_ir_report"].to_numpy(dtype=float)
            both = np.isfinite(a) & np.isfinite(b)
            diff = np.abs(a[both] - b[both])
            sp_corr = float(spearmanr(a[both], b[both]).statistic) if both.sum() > 2 else None
            ir_sign_flips = int(np.sum(np.sign(a[both]) != np.sign(b[both])))
            # Correlation matrices comparison
            pm_full = pearson_matrices.get((base_scope, d)) or pairwise_corr_matrices(block_cache_F[(base_scope, d)], min_overlap=MIN_PAIR_OVERLAP, method="pearson")
            F_ex_idx = scope_indices(excl_scope, "next_open_to_next_open", d)
            F_ex = fk_open[DS.index(d)][F_ex_idx, :]
            pm_ex = pairwise_corr_matrices(F_ex, min_overlap=MIN_PAIR_OVERLAP, method="pearson")
            if d == D_MAIN:
                pearson_matrices[(excl_scope, d)] = pm_ex  # cache d2 for reuse
            iu = np.triu_indices(K, k=1)
            v_both = pm_full["valid"][iu] & pm_ex["valid"][iu]
            cf = pm_full["corr"][iu][v_both]
            ce = pm_ex["corr"][iu][v_both]
            dc = np.abs(cf - ce)
            # Edge flip counts at xi grid on |corr|>=xi for pairs valid in BOTH matrices
            edge_flips = {}
            for xi in XI_GRID:
                ef = np.abs(cf) >= xi
                ee = np.abs(ce) >= xi
                edge_flips[f"{xi:.1f}"] = {
                    "n_edge_flips": int(np.sum(ef != ee)),
                    "n_pairs_valid_in_both": int(v_both.sum()),
                    "frac_of_valid_in_both": float(np.mean(ef != ee)),
                    "n_pairs_full_only_valid": int((pm_full["valid"][iu] & ~pm_ex["valid"][iu]).sum()),
                    "n_pairs_excl_only_valid": int((~pm_full["valid"][iu] & pm_ex["valid"][iu]).sum()),
                }
            key = f"{base_scope}_vs_{excl_scope}|d{d}"
            fill_sens[key] = {
                "n_exposure_days_full": int(df_full["n_scope_days"].iloc[0]),
                "n_exposure_days_excl_fill_dates": int(df_ex["n_scope_days"].iloc[0]),
                "n_exposure_days_removed": int(df_full["n_scope_days"].iloc[0] - df_ex["n_scope_days"].iloc[0]),
                "n_factors_ir_finite_in_both": int(both.sum()),
                "ir_abs_diff_mean": float(diff.mean()),
                "ir_abs_diff_median": float(np.median(diff)),
                "ir_abs_diff_p90": float(np.quantile(diff, 0.9)),
                "ir_abs_diff_max": float(diff.max()),
                "ir_spearman_rank_corr_before_after": sp_corr,
                "ir_sign_flip_factor_count": ir_sign_flips,
                "corr_pairs_valid_in_both": int(v_both.sum()),
                "corr_abs_diff_mean": float(dc.mean()),
                "corr_abs_diff_median": float(np.median(dc)),
                "corr_abs_diff_p95": float(np.quantile(dc, 0.95)),
                "corr_abs_diff_max": float(dc.max()),
                "corr_abs_diff_gt_0_1_share_of_valid_in_both": float(np.mean(dc > 0.1)),
                "abs_corr_lt_0_1_ratio_full": corr_distribution_summary(pm_full)["abs_corr_lt_0_1_ratio"],
                "abs_corr_lt_0_1_ratio_excl": corr_distribution_summary(pm_ex)["abs_corr_lt_0_1_ratio"],
                "mean_pairwise_corr_full": float(np.mean(cf)),
                "mean_pairwise_corr_excl_on_same_pairs": float(np.mean(ce)),
                "xi_abs_edge_flips": edge_flips,
            }
        # Also summary of strict fill price-touch scope IR vs full selection for this d
        idx_touch = scope_indices("selection_excl_fill_price_touch", "next_open_to_next_open", d)
        fill_sens[f"selection_excl_fill_price_touch|d{d}"] = {
            "n_exposure_days_removed_vs_full_selection": int(split_masks["selection"].sum() - len(idx_touch)),
            "note": "Drops any exposure date whose entry open O[s+1] or exit open O[s+1+d] falls on one of the 168 Tushare fill dates.",
        }

    # 8. Special factor & coverage checks
    factors_cov = {}
    for k, fid in enumerate(factor_ids):
        factors_cov[fid] = {
            **per_factor_meta[fid],
            "windows_d_primary": {},
        }
        for scope in ("dev_repro", "selection"):
            for d in DS:
                sub_df = ir_by_factor_all.loc[
                    (ir_by_factor_all["scope"] == scope) & (ir_by_factor_all["return_price_basis"] == "next_open_to_next_open")
                    & (ir_by_factor_all["residual_scale_mode"] == "spec_recommended_zresid") & (ir_by_factor_all["horizon_d"] == d)
                    & (ir_by_factor_all["factor_id"] == fid)
                ].iloc[0]
                di = DS.index(d)
                u_idx = scope_indices(scope, "next_open_to_next_open", d)
                u_cnts = ncs_open[di][u_idx, k]
                valid_ncs = u_cnts[u_cnts >= 0]
                factors_cov[fid]["windows_d_primary"][f"{scope}|d{d}"] = {
                    "N_eff": int(sub_df["N_eff"]),
                    "n_scope_days": int(sub_df["n_scope_days"]),
                    "mean_n_cross_section": float(np.mean(valid_ncs)),
                    "min_n_cross_section": int(np.min(valid_ncs)),
                    "ir_report": None if pd.isna(sub_df["factor_ir_report"]) else float(sub_df["factor_ir_report"]),
                    "ir_std": None if pd.isna(sub_df["factor_ir_std_scale"]) else float(sub_df["factor_ir_std_scale"]),
                }

    factors_with_zero_valid_days: dict[str, list[str]] = {}
    for scope in ("dev_repro", "selection"):
        for d in DS:
            bad = [
                fid for fid in factor_ids
                if factors_cov[fid]["windows_d_primary"][f"{scope}|d{d}"]["N_eff"] == 0
            ]
            if bad:
                factors_with_zero_valid_days[f"{scope}|d{d}"] = bad

    # 9. Independent recompute check from PERSISTED Parquet + CSV + npz (no in-memory reliance)
    df_pq = pq.read_table(str(parquet_path)).to_pandas()
    assert len(df_pq) == total_rows
    max_rt_iso = max(pd.Timestamp(d).strftime("%Y-%m-%d") for d in df_pq["trade_date"].dropna().tolist())
    max_re_iso = max(pd.Timestamp(d).strftime("%Y-%m-%d") for d in df_pq["realized_end_trade_date"].dropna().tolist())
    assert max_rt_iso < HOLDOUT_START_ISO and max_re_iso < HOLDOUT_START_ISO
    recompute_ir_max_diff = 0.0
    recompute_ir_std_max_diff = 0.0
    recompute_hac_t_max_diff = 0.0
    recompute_n_checked = 0
    # Reference stats from persisted CSV
    df_csv = pd.read_csv(ir_by_factor_csv)
    df_csv_ref = df_csv.loc[
        (df_csv["return_price_basis"] == "next_open_to_next_open")
        & (df_csv["residual_scale_mode"] == "spec_recommended_zresid")
        & (df_csv["scope"].isin(["dev_repro", "selection", "all_research"]))
    ]
    ref_lookup = {(r["scope"], int(r["horizon_d"]), r["factor_id"]): r for _, r in df_csv_ref.iterrows()}
    # Group persisted parquet by (horizon_d, factor_id)
    for (d_val, fid), grp in df_pq.groupby(["horizon_d", "factor_id"], sort=False):
        d_int = int(d_val)
        dates_ser = grp["trade_date"].to_numpy()
        vals = grp["f_k"].to_numpy(dtype=float)
        fin = np.isfinite(vals)
        iso_ser = np.array([pd.Timestamp(d).strftime("%Y-%m-%d") for d in dates_ser])
        for scope, msk in (
            ("dev_repro", (iso_ser >= DEV_START_ISO) & (iso_ser <= DEV_END_ISO)),
            ("selection", (iso_ser >= SEL_START_ISO) & (iso_ser <= SEL_END_ISO)),
            ("all_research", (iso_ser >= DEV_START_ISO) & (iso_ser <= SEL_END_ISO)),
        ):
            v = vals[msk & fin]
            r = ref_lookup[(scope, d_int, fid)]
            assert len(v) == int(r["N_eff"]), f"N_eff mismatch {scope} d={d_int} {fid}"
            mu = float(np.mean(v))
            sd = float(np.std(v, ddof=1))
            ir_r = math.sqrt(252.0) * (mu / d_int) / (sd / d_int)
            ir_s = math.sqrt(252.0 / d_int) * mu / sd
            if pd.notna(r["factor_ir_report"]):
                recompute_ir_max_diff = max(recompute_ir_max_diff, abs(ir_r - float(r["factor_ir_report"])))
            if pd.notna(r["factor_ir_std_scale"]):
                recompute_ir_std_max_diff = max(recompute_ir_std_max_diff, abs(ir_s - float(r["factor_ir_std_scale"])))
            # Independent HAC recompute with L=max(d-1, floor(4*(N/100)^(2/9)))
            N_v = len(v)
            L = max(d_int - 1, math.floor(4.0 * (N_v / 100.0) ** (2.0 / 9.0)))
            g = v / d_int
            mg = float(np.mean(g))
            omega = float(np.sum((g - mg) ** 2)) / N_v
            for j in range(1, L + 1):
                omega += 2.0 * (1.0 - j / (L + 1)) * (float(np.sum((g[j:] - mg) * (g[:-j] - mg))) / N_v)
            t_hac = mg / math.sqrt(max(omega, 1e-30) / N_v)
            if pd.notna(r["t_hac_nw"]):
                recompute_hac_t_max_diff = max(recompute_hac_t_max_diff, abs(t_hac - float(r["t_hac_nw"])))
            recompute_n_checked += 1

    # Full vectorized cross-artifact equality: reloaded Parquet (d-major, factor-major, date) vs reloaded npz
    npz_reload = np.load(str(npz_primary_path), allow_pickle=False)
    npz_dates = [str(x) for x in npz_reload["trade_date_iso"]]
    npz_factors = [str(x) for x in npz_reload["factor_ids"]]
    assert npz_dates == u_iso and npz_factors == factor_ids
    pq_fk_arr = df_pq["f_k"].to_numpy(dtype=float).reshape(5, K, n_u).transpose(0, 2, 1)
    npz_fk_arr = npz_reload["f_k"]
    assert np.array_equal(np.isnan(pq_fk_arr), np.isnan(npz_fk_arr))
    both_fin = np.isfinite(pq_fk_arr) & np.isfinite(npz_fk_arr)
    npz_max_diff = float(np.max(np.abs(pq_fk_arr[both_fin] - npz_fk_arr[both_fin]))) if both_fin.any() else 0.0
    # Verify skip_reason non-null mask per cell also matches between Parquet and npz
    pq_skip_blocks = df_pq["skip_reason"].notna().to_numpy().reshape(5, K, n_u).transpose(0, 2, 1)
    assert np.array_equal(pq_skip_blocks, (npz_reload["skip_reason"] != 0))

    recompute_passed = (
        recompute_n_checked == K * 5 * 3
        and recompute_ir_max_diff < 1e-9
        and recompute_ir_std_max_diff < 1e-9
        and recompute_hac_t_max_diff < 1e-9
        and npz_max_diff < 1e-12
        and (not factors_with_zero_valid_days if not args.smoke else True)
    )
    assert recompute_passed, f"recompute check failed: {recompute_ir_max_diff}, {recompute_hac_t_max_diff}, {npz_max_diff}"

    # 10. Assemble metrics JSON & run manifest
    metrics = {
        "artifact_name": "issue455_ir_and_corr_distribution_metrics",
        "issue": 455,
        "is_smoke_test_only_not_formal": bool(args.smoke),
        "created_at": dt.datetime.now(dt.UTC).isoformat(),
        "runtime_seconds": round(time.monotonic() - t_start, 2),
        "base_branch_and_commit": {"branch": branch_name, "head_at_run": head_sha, "research413_base_commit": BASE_COMMIT_413},
        "versions": {
            "formula_version": "gtja191_v1", "op_semantics_version": "ops_v1",
            "formula_set_hash": EXPECTED_FORMULA_SET_HASH,
            "input_data_version": EXPECTED_INPUT_DATA_VERSION,
            "universe_rule_version": "hs_a_non_st_bj_excl_pit_sw_v1",
        },
        "parameters": {
            "horizons_d": DS, "d_main": D_MAIN,
            "return_price_basis_primary": "next_open_to_next_open",
            "execution_lag_open_bars": 1, "holding_bars_rule": "holding_bars = d",
            "return_price_basis_parallel": "close_to_close",
            "residual_scale_mode_primary": "spec_recommended_zresid",
            "winsorize_mean_3sd": True,
            "residual_matrix_used": "X_industry 39 columns (38 SW L1 codes + UNKNOWN)",
            "rank_operator_scale": "r/N_valid (percentile_0_1 frozen #402)",
            "min_cross_section_n": MIN_CS_N, "min_joint_residual_df": MIN_RESID_DF,
            "min_pair_overlap_days": MIN_PAIR_OVERLAP,
            "xi_grid_descriptive_only": XI_GRID,
            "threshold_recommendation": None,
            "ir_report_formula": "sqrt(252) * mean(f_k/d) / std(f_k/d, ddof=1)",
            "ir_std_formula": "sqrt(252/d) * mean(f_k) / std(f_k, ddof=1)",
            "hac_bandwidth_rule": "L_NW = max(d-1, floor(4*(N_eff/100)^(2/9)))",
            "nonoverlap_phase_rule": "absolute factor-grid trading-day index % d == phase; drop NaN; phase t reported only when n>=30 and std>=1e-15",
            "bh_family_rules": "within_d: non-null p_hac_nw among 191 factors for (scope,basis,mode,d); global: across d=1..5",
        },
        "input_provenance_and_caveats": {
            "panel_durable_canonical_path": DURABLE_PANEL_PATH,
            "panel_read_path": str(npz_path.resolve()),
            "panel_sha256": npz_sha,
            "panel_bytes": int((npz_path).stat().st_size),
            "panel_sha256_matches_durable_formal": True,
            "ff3_parquet_canonical_path": DURABLE_FF3_PATH,
            "ff3_parquet_sha256": ff3_sha,
            "ff3_manifest_sha256": ff3_man_sha,
            "ff3_ch3_gate_approved": True,
            "panel_npz_sha256_from_index": EXPECTED_PANEL_SHA,
            "input_data_version_canonical_recompute": idv_recomputed,
            "alpha191_decision_json_sha256": decision_sha,
            "alpha191_decision_json_sha_matches_binding": decision_sha == fm_in["binding_payload"]["alpha191_decision_json_sha256"],
            "raw_source_day_counts": pmeta["raw_source_day_counts"],
            "tushare_daily_fill_min_max_dates_ymd": pmeta["tushare_daily_fill_min_max_dates"],
            "tushare_fill_date_count": len(fill_dates_ymd),
            "price_common_anchor_date_actual": pmeta["price_common_anchor_date_actual"],
            "m_t_choice": fm_in["binding_payload"]["m_t_choice"],
            "universe_non_nan_rule": "univ = non-BJ A-share prefix, tradestatus==1 (non-suspended), isST==0; suspension price slots NaN, no LOCF",
            "max_date_in_panel_ymd": max(dates_all),
            "holdout_dates_present_in_panel": 0,
            "holdout_start": HOLDOUT_START_ISO,
            "read_path_disclosure": (
                "Orca Agents.app (App-Sandboxed / TCC principal) lacks permission to open files directly under "
                "/Users/noasasme/Documents/qstock_research_data/...; data were APFS clone-copied (cp -c) via a Ghostty window "
                "into non-TCC-protected local scratch and SHA256-verified byte-identical to the formal durable files before use. "
                "Canonical durable files were left untouched."
            ),
            "del_non_pit_anchor_caveat_from_413": (
                "Factor values are computed on fixed common-anchor qfq price (anchor 20211231) from #413 formal panel, not strict "
                "point-in-time as-of-t m(t) anchor. Per #413 §4, fixed common anchor eliminates per-stock heterogeneous anchor K_i "
                "but still leaves residual scale difference m(t)/m(A) for absolute price DELTA terms: month-end exact pair rank "
                "inversion P_common vs P_pit_asof = 1.5926% (Spearman mean 0.9913, P10 0.7993), and per-factor total inversion for "
                "pg_now vs pit_asof ranges 0.0007%..8.0548%. Strict #400 §5.1 as-of-t materialization is left to formal implementation."
            ),
            "cross_ticket_z_matrix_discrepancy_for_409": (
                "#405 §2.1/§4 text writes Z=[X_industry(39), X_style(9)] 48 columns, whereas #413 user decision and #455 ticket "
                "specify X_industry 39 columns. This run uses X_industry 39 columns per #413/#455. #409 main Spec must explicitly "
                "reconcile this cross-ticket wording (and also note #405 IR/xi contracts reference X_style availability in S_{k,t})."
            ),
            "survivorship_and_pit_disclosures_from_413": (
                "Universe contains delisted stocks via code6 (4,683 columns; code-change codes not synthetically stitched; 3 legacy "
                "Tushare adj_factor codes mapped via #411 successor mapping; adj missing on suspended/missing slots LOCF 76,657 cells "
                "and alias filled 7,129 cells). SW industry is non-vintage approximation (effective_date<=t latest, board_code DESC "
                "tie-break, UNKNOWN retained in regression). Is_st rebuilt from Tushare namechange (0/60,222 overlap mismatch). "
                "Not survivorship-free to modern listed-only universe, but industry history is not strict bi-temporal vintage."
            ),
        },
        "windows": {**windows_block, "boundary_excluded_detail": boundary_dates_lists},
        "lstsq_cross_check_summary": {
            "method": "Vectorized industry-FWL group-mean residuals on S_{k,t} cross-checked against direct np.linalg.lstsq SVD on [X_ind(39), u_z] (and lstsq on Z for u and rank); NO inv(X'X) or solve anywhere in production code.",
            "n_cross_sections_checked_on_real_panel": lstsq_total_checked,
            "max_abs_f_k_diff_vs_lstsq": lstsq_max_abs,
            "max_abs_f_k_diff_vs_fwl_projection": lstsq_max_fwl,
            "max_abs_rank_z_diff_vs_svd_rank": lstsq_max_rk,
            "unit_test_collinear_inv_negative_control": "unittest test_lstsq_survives_collinearity_where_inv_fails asserts np.linalg.inv(X'X) raises LinAlgError on exact collinear design where lstsq achieves <1e-10 residual",
        },
        "ir_summary": ir_summary,
        "correlation_distribution_summary": corr_summary_json,
        "correlation_histogram_40bins": {},
        "xi_sensitivity_curves": xi_curves_json,
        "top_pairs": top_pairs_json,
        "tushare_fill_sensitivity": fill_sens,
        "special_factor_summary": {
            f: {
                "u_non_nan": factors_cov[f]["u_non_nan"],
                "first_valid_fk_date_primary": factors_cov[f]["first_valid_fk_date_primary"],
                "dev_d2": factors_cov[f]["windows_d_primary"]["dev_repro|d2"],
                "sel_d2": factors_cov[f]["windows_d_primary"]["selection|d2"],
            }
            for f in ("Alpha108", "Alpha115", "Alpha149", "Alpha138", "Alpha25", "Alpha30") if f in factors_cov
        },
        "factors_with_zero_valid_fk_days": factors_with_zero_valid_days,
        "factor_coverage_full": factors_cov,
        "recompute_check": {
            "passed": bool(recompute_passed),
            "n_ir_tuples_recomputed_from_reloaded_parquet": recompute_n_checked,
            "expected_ir_tuples": K * 5 * 3,
            "max_abs_ir_report_diff_vs_reloaded_csv": recompute_ir_max_diff,
            "max_abs_ir_std_diff_vs_reloaded_csv": recompute_ir_std_max_diff,
            "max_abs_hac_t_diff_vs_reloaded_csv": recompute_hac_t_max_diff,
            "npz_vs_parquet_all_cells_checked": int(pq_fk_arr.size),
            "npz_vs_parquet_all_cells_max_abs_diff": npz_max_diff,
            "parquet_vs_npz_skip_reason_masks_exact_equal": True,
            "max_trade_date_in_parquet": max_rt_iso,
            "max_realized_end_trade_date_in_parquet": max_re_iso,
        },
    }
    # Clean histograms for all Pearson & Spearman summary blocks
    clean_hists: dict[str, Any] = {}
    for scope in corr_scopes_pearson_all_d:
        for d in DS:
            if d == D_MAIN or scope == "selection":
                pm_h = pearson_matrices[(scope, d)]
            else:
                pm_h = pairwise_corr_matrices(block_cache_F[(scope, d)], min_overlap=MIN_PAIR_OVERLAP, method="pearson")
            clean_hists[f"pearson|{scope}|d{d}"] = corr_distribution_summary(pm_h)["histogram_40bins"]
        clean_hists[f"spearman|{scope}|d{D_MAIN}"] = corr_distribution_summary(spearman_matrices[(scope, D_MAIN)])["histogram_40bins"]
    metrics["correlation_histogram_40bins"] = clean_hists

    metrics_path = out_dir / "metrics_455.json"
    metrics_path.write_text(json.dumps(metrics, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    factor_files.append(metrics_path)

    file_manifest = [
        {"name": p.name, "bytes": int(p.stat().st_size), "sha256": sha256_file(p)}
        for p in sorted(factor_files, key=lambda x: x.name)
    ]
    run_manifest = {
        "artifact_name": "issue455_run_manifest",
        "issue": 455,
        "created_at": metrics["created_at"],
        "git_branch": branch_name,
        "git_base_commit": BASE_COMMIT_413,
        "git_head_before_commit": head_sha,
        "command": " ".join(sys.argv),
        "code_file_sha256": {
            name: sha256_file(HERE / name)
            for name in ("fk_stats_core.py", "run_ir_distribution_455.py")
        },
        "research413_engine_files_sha256": {
            name: sha256_file(RESEARCH413_DIR / name)
            for name in ("ops_v1_engine.py", "dsl_parser.py", "cross_section.py", "alpha191_errata_decision.json")
        },
        "is_smoke": bool(args.smoke),
        "workers": args.workers,
        "runtime_seconds": metrics["runtime_seconds"],
        "environment": {
            "python": sys.version,
            "numpy": np.__version__,
            "scipy": scipy.__version__,
            "pandas": pd.__version__,
            "pyarrow": pa.__version__,
        },
        "network_and_db_discipline": {
            "upstream_requests": 0,
            "baostock_login_or_query": 0,
            "tushare_api_calls": 0,
            "fuyao_requests": 0,
            "mx_calls": 0,
            "pg_connections": 0,
            "pg_writes_or_ddl": 0,
            "holdout_dates_accessed": 0,
            "holdout_definition": "trade_date >= 2022-01-04",
        },
        "labels_rule": "issue #455 labels must stay exactly ['wayfinder:research']",
        "outputs": file_manifest,
    }
    run_man_path = out_dir / "run_manifest_455.json"
    run_man_path.write_text(json.dumps(run_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[455] DONE in {metrics['runtime_seconds']}s -> {out_dir}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
