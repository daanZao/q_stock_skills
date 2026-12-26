#!/usr/bin/env python3
"""Build Alpha30 FF3 ff3_classic_bm_v1 offline from consolidated panel + balancesheet staging.

Per #404: FF artifact can only be marked approved=True if CH-3 gate passes:
  corr(MKT_local, mktrf_CH3) >= 0.5 AND corr(SMB_local, SMB_CH3) >= 0.5 on overlap non-Holdout dates.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parent))
from staging_common import sha256_file, atomic_write_json  # noqa: E402
from ff3_classic_bm import build_ff3  # noqa: E402


def pearson(a: np.ndarray, b: np.ndarray) -> float | None:
    ok = np.isfinite(a) & np.isfinite(b)
    a, b = a[ok], b[ok]
    if len(a) < 30:
        return None
    a = a - a.mean()
    b = b - b.mean()
    den = np.sqrt(float(np.dot(a, a) * np.dot(b, b)))
    return float(np.dot(a, b) / den) if den > 0 else None


def load_be_lookup(bs_root: Path, dates_min: str = "20091231", dates_max: str = "20201231") -> dict[str, list[tuple[str, float | None]]]:
    # Only end_date in year-end set {20091231..20201231} needed for formations 2010..2021
    wanted_end = {f"{y}1231" for y in range(2009, 2021)}
    out: dict[str, list[tuple[str, float | None]]] = {}
    for p in sorted((bs_root / "balancesheet").glob("*.parquet")):
        t = pq.read_table(str(p), columns=["ts_code", "end_date", "f_ann_date", "report_type", "total_hldr_eqy_exc_min_int", "oth_eqt_tools"]).to_pylist()
        for r in t:
            ed = str(r["end_date"])
            if ed not in wanted_end:
                continue
            if r["report_type"] not in ("1", None):
                continue
            ts = str(r["ts_code"])
            fa = str(r["f_ann_date"])
            be = None
            if r["total_hldr_eqy_exc_min_int"] is not None:
                pe = float(r["oth_eqt_tools"]) if r["oth_eqt_tools"] is not None else 0.0
                be = (float(r["total_hldr_eqy_exc_min_int"]) - pe) / 10000.0
            out.setdefault(f"{ed}|{ts.split(chr(46))[0]}", []).append((fa, be))  # key by bare 6-digit code to match build_ff3 codes
    # Deterministic sort per key by (f_ann_date, be) for tie stability
    for k in out:
        out[k].sort(key=lambda x: (x[0], x[1] if x[1] is not None else 0.0))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--npz", required=True, help="Consolidated panel npz (complete, non-partial)")
    ap.add_argument("--staging-root", required=True)
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()

    npz = np.load(args.npz, allow_pickle=False)
    meta = json.loads(str(npz["panel_meta_json"].item()))
    if meta.get("partial_test_mode"):
        raise RuntimeError("refusing to build formal FF3 from partial test npz")
    all_dates = [str(d) for d in npz["dates"]]
    codes6 = [str(c) for c in npz["codes6"]]
    codes_ts = [c + (".SH" if c.startswith("6") else ".SZ") for c in codes6]

    close_raw = npz["raw_close"]
    preclose_raw = npz["raw_preclose"]
    ts_status = npz["tradestatus"]
    is_st = np.nan_to_num(npz["is_st"], nan=1.0)  # unknown is_st treated conservatively as ST (excluded from 6 pool)
    total_mv = np.full_like(close_raw, np.nan)
    for t, d in enumerate(all_dates):
        p = Path(args.staging_root) / "tushare_daily_basic" / "daily_basic" / f"{d}.parquet"
        rows = pq.read_table(str(p), columns=["ts_code", "total_mv"]).to_pylist()
        m = {r["ts_code"]: (float(r["total_mv"]) if r["total_mv"] is not None else np.nan) for r in rows}
        for i, ts in enumerate(codes_ts):
            v = m.get(ts)
            if v is not None:
                total_mv[t, i] = v

    # RF curve from merged RF parquet (dates YYYY-MM-DD -> yyyymmdd)
    rf_pq = Path(args.staging_root) / "rf_chinabond_1y" / "rf_china_1y_20100101_20211230_merged.parquet"
    rf_rows = pq.read_table(str(rf_pq)).to_pylist()
    rf_curve = [(str(r["date"]).replace("-", ""), float(r["y_1y_pct"])) for r in rf_rows]

    list_dates = {codes6[i]: str(npz["list_dates"][i]) for i in range(len(codes6))}
    delist_dates = {codes6[i]: str(npz["delist_dates"][i]) for i in range(len(codes6))}

    be_lookup = load_be_lookup(Path(args.staging_root) / "tushare_balancesheet")

    # Slice dates from 20100630 (already all_dates starts 20100630)
    ff = build_ff3(
        all_dates, codes6,
        close_raw=close_raw, preclose_raw=preclose_raw, tradestatus=ts_status, is_st=is_st, total_mv=total_mv,
        be_lookup=be_lookup, list_dates=list_dates, delist_dates=delist_dates, rf_curve_points=rf_curve,
        series_start="20100701",
    )

    # CH-3 gate on overlap (CH-3 CSV has date yyyymmdd)
    ch_csv = Path(args.staging_root) / "ch3_reference" / "ch3_factors_pre2022_only.csv"
    ch_map = {}
    with ch_csv.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            d = str(r["date"]).strip()
            assert d < "20220104"
            ch_map[d] = (float(r["mktrf"]), float(r["SMB"]))
    m_arr, s_arr, ch_m, ch_s = [], [], [], []
    for i, d in enumerate(all_dates):
        if not np.isfinite(ff["MKT"][i]) or not np.isfinite(ff["SMB"][i]) or d not in ch_map:
            continue
        m_arr.append(ff["MKT"][i])
        s_arr.append(ff["SMB"][i])
        ch_m.append(ch_map[d][0])
        ch_s.append(ch_map[d][1])
    corr_mkt = pearson(np.array(m_arr), np.array(ch_m))
    corr_smb = pearson(np.array(s_arr), np.array(ch_s))
    approved = bool(corr_mkt is not None and corr_smb is not None and corr_mkt >= 0.5 and corr_smb >= 0.5)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_pq = out_dir / "ff3_classic_bm_v1_series.parquet"
    rows_out = []
    for i, d in enumerate(all_dates):
        if all_dates[i] < "20100701":
            continue
        rows_out.append({
            "trade_date": d, "MKT": float(ff["MKT"][i]), "SMB": float(ff["SMB"][i]), "HML": float(ff["HML"][i]),
            "R_mkt": float(ff["R_mkt"][i]), "RF": float(ff["RF"][i]),
            "rf_fallback_zero_t": bool(ff["rf_fallback_zero_t"][i]), "rf_locf_used": bool(ff["rf_locf_used"][i]),
        })
    pq.write_table(__import__("pyarrow").Table.from_pylist(rows_out), str(out_pq), compression="zstd")

    formations_summary = {}
    for y, info in sorted(ff["formations"].items()):
        formations_summary[str(y)] = {k: v for k, v in info.items() if k != "gw_init"}

    manifest = {
        "ff_spec_version": "ff3_classic_bm_v1",
        "series_parquet": str(out_pq),
        "series_parquet_sha256": sha256_file(out_pq),
        "series_start": "20100701",
        "series_end": all_dates[-1],
        "n_days_series": len(rows_out),
        "ch3_gate": {
            "gate_threshold": 0.5,
            "corr_MKT_vs_mktrf_CH3": corr_mkt,
            "corr_SMB_vs_SMB_CH3": corr_smb,
            "overlap_days_n": len(m_arr),
            "approved": approved,
            "note": "CH-3 VMG is EP-based, NOT used for HML per #404; gate checks MKT and SMB correlations only.",
        },
        "rf_diagnostics": {
            "rf_fallback_zero_days_n": int(np.sum(ff["rf_fallback_zero_t"][np.array(all_dates) >= "20100701"])),
            "rf_locf_used_days_n": int(np.sum(ff["rf_locf_used"][np.array(all_dates) >= "20100701"])),
        },
        "formations": formations_summary,
        "delist_weight_removals_count": ff["delist_weight_removals_count"],
        "m_t_input_for_ff_is_not_used": "FF3 uses raw close/preclose returns per #404 (close/preclose-1 on trading, suspended r=0); m_t only enters factor qfq panel",
        "be_lookup_keys_n": len(be_lookup),
    }
    atomic_write_json(out_dir / "ff3_manifest.json", manifest)
    print(json.dumps({"approved": approved, "ch3_gate": manifest["ch3_gate"], "rf_diag": manifest["rf_diagnostics"]}, ensure_ascii=False, indent=2))
    return 0 if approved else 2


if __name__ == "__main__":
    raise SystemExit(main())
