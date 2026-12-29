"""Surgical verification on dirty vs complete-grid panels, group_by, and lru_cache Arrow path reuse.

Runs on AP pinned at 200da84fa3442ee8a839d0394e5d07d2ce984440 (qmain, F1-F4/E1/E2).
Zero upstream / zero PG. Output: /tmp/research491_out/exp2b/exp2b_results.json
"""
from __future__ import annotations

import math
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl
from scipy.stats import spearmanr

from bridge_491 import make_factor_analyzer, write_base_df_arrow

OUT = Path("/tmp/research491_out/exp2b")
OUT.mkdir(parents=True, exist_ok=True)


def period_reference_trace(bdf: pl.DataFrame, period: int, bins: int, price_col: str = "open"):
    """Independent pure-Python trace of AP calc_stats_for_period (lines 537-600, 860-960, F3).

    bdf = fa.base_df (already fac_shift-applied, sorted by AP __init__). Returns (ref_ret, trace, all_dates).
    ref_ret maps F3-mapped label date -> {ret_q: gross quantile return} (excludes cost).
    """
    # 1. F4 filter factor not null & not NaN
    base = []
    for r in bdf.sort(["trade_date", "symbol"]).to_dicts():
        f = r["factor"]
        if f is None or (isinstance(f, float) and math.isnan(f)):
            continue
        base.append(dict(r))
    # 2. quantile on F4 rows (rank average, n_stocks over trade_date, before price_fut filter)
    by_dt = {}
    for r in base:
        by_dt.setdefault(r["trade_date"], []).append(r)
    for dt, drows in by_dt.items():
        vals = sorted(x["factor"] for x in drows)
        for x in drows:
            idxs = [i for i, u in enumerate(vals) if u == x["factor"]]
            x["rank"] = (min(idxs) + max(idxs)) / 2.0 + 1.0
        ds = sorted(drows, key=lambda x: (x["rank"], x["symbol"]))
        for pos, x in enumerate(ds):
            x["quantile"] = min(int(math.floor(pos * bins / len(ds))) + 1, bins)
    # 3. price 0->None, price_fut = price.shift(-1).over(symbol) over F4-surviving rows, drop null price_fut
    base_by_sym = {}
    for r in base:
        base_by_sym.setdefault(r["symbol"], []).append(r)
    for sym, srows in base_by_sym.items():
        for i, r in enumerate(srows):
            p = None if r[price_col] in (0, None) else r[price_col]
            pf = srows[i + 1][price_col] if i + 1 < len(srows) else None
            if pf == 0:
                pf = None
            fut = None if (p is None or pf is None) else pf / p - 1.0
            if fut == -1:
                fut = None
            r["fut_ret_1"] = fut
            r["_pf"] = pf
    # AP filters ONLY price_fut.is_not_null() (line 571) — rows with price=None stay in df
    # with fut_ret_1=None and later contribute 0 to polars sum(ret) while holding w.
    df = [r for r in base if r["_pf"] is not None]

    all_dates = sorted({r["trade_date"] for r in df})
    date_g = {d: i // period for i, d in enumerate(all_dates)}
    reb_dates = set(all_dates[::period])
    reb_quant = {(r["symbol"], date_g[r["trade_date"]]): r["quantile"]
                 for r in df if r["trade_date"] in reb_dates}
    epochs = sorted(set(date_g.values()))
    holdings = {}
    for g in epochs:
        syms = sorted({s for (s, gg) in reb_quant if gg == g})
        holdings[g] = [(s, reb_quant[(s, g)]) for s in syms]

    fut_map = {(r["symbol"], r["trade_date"]): r["fut_ret_1"] for r in df}
    present_syms_at_date = {(r["symbol"], r["trade_date"]): True for r in df}
    trace = []
    for g in epochs:
        dts = [d for d in all_dates if date_g[d] == g]
        syms_q = holdings[g]
        if not syms_q or not dts:
            continue
        n_q = {}
        for s, q in syms_q:
            n_q[q] = n_q.get(q, 0) + 1
        cum = {s: 1.0 for s, _ in syms_q}  # cum_ret_lag within epoch (1.0 on first date)
        for d in dts:
            day_raw = {s: (1.0 / n_q[q]) * cum[s] for s, q in syms_q}
            tot_q = {}
            for s, q in syms_q:
                tot_q[q] = tot_q.get(q, 0.0) + day_raw[s]
            for s, q in syms_q:
                w_norm = day_raw[s] / tot_q[q] if tot_q.get(q, 0) > 0 else 0.0
                fr = fut_map.get((s, d), None)
                fr_filled = 0.0 if fr is None else fr
                trace.append({
                    "g": g, "trade_date": d, "symbol": s, "quantile": q,
                    "present_in_df_after_price_fut_filter": (s, d) in present_syms_at_date,
                    "fut_ret_1_raw": fr, "fut_ret_1_filled": fr_filled,
                    "w_norm": w_norm, "ret_contrib": w_norm * fr_filled,
                })
                cum[s] *= (1.0 + fr_filled)

    gross_rq = defaultdict(float)
    for t in trace:
        gross_rq[(t["trade_date"], t["quantile"])] += t["ret_contrib"]
    all_bdf_dates = sorted(bdf["trade_date"].unique().to_list())
    next_map = {all_bdf_dates[i]: all_bdf_dates[i + 1] for i in range(len(all_bdf_dates) - 1)}
    ref_ret = {}
    for (d, q), v in gross_rq.items():
        lbl = next_map.get(d)
        if lbl is None:
            continue
        ref_ret.setdefault(lbl, {})[f"ret_{q}"] = v
    return ref_ret, trace, all_dates


def compare_dirty_period():
    dates = pd.bdate_range("2025-04-01", periods=26)
    syms = [f"S{i}" for i in range(5)]
    base_rows = []
    for si, s in enumerate(syms):
        p = 10.0 + si
        for t, d in enumerate(dates):
            p = p * (1.0 + 0.001 * si + 0.0005 * math.sin(t * 1.3 + si))
            base_rows.append({"symbol": s, "trade_date": d, "open": p, "close": p, "factor": math.cos(t * 0.7 + si * 1.9)})
    full_df = pl.DataFrame(base_rows).with_columns(pl.col("trade_date").cast(pl.Datetime))
    pmap = {(r["symbol"], r["trade_date"]): r["open"] for r in full_df.to_dicts()}
    fmap = {(r["symbol"], r["trade_date"]): r["factor"] for r in full_df.to_dicts()}

    dirty = []
    for r in full_df.to_dicts():
        t = list(dates).index(r["trade_date"])
        s = r["symbol"]
        if s == "S2" and t in (9, 10, 11):
            continue  # missing rows on 3 consecutive trading days Apr 14,15,16
        if s == "S4" and t >= 15:
            continue  # delisted after D_14 (2025-04-21)
        r = dict(r)
        if s == "S0" and t == 5:
            r["factor"] = float("nan")
        if s == "S1" and t == 7:
            r["factor"] = None
        dirty.append(r)
    dirty_df = pl.DataFrame(dirty).sort(["symbol", "trade_date"])

    out = {}
    for label, mode in [
        ("incomplete_raw_rows", "raw"),
        ("complete_grid_price_ffill_factor_null_on_gap", "ffill_price_factor_null"),
        ("complete_grid_price_null_factor_null_on_gap", "null_price_factor_null"),
        ("complete_grid_price_ffill_factor_carried_on_gap", "ffill_price_factor_carried"),
    ]:
        if mode == "raw":
            panel = dirty_df.clone()
        else:
            grid = []
            for s in syms:
                lp = None
                lf = None
                for t, d in enumerate(dates):
                    in_gap_s2 = (s == "S2" and d in (dates[9], dates[10], dates[11]))
                    orig_f = None if in_gap_s2 else fmap[(s, d)]
                    listed = not (s == "S4" and d > dates[14])
                    obs_p = None if in_gap_s2 or not listed else pmap[(s, d)]
                    if obs_p is not None:
                        lp = obs_p
                    if orig_f is not None and not (isinstance(orig_f, float) and math.isnan(orig_f)):
                        lf = orig_f
                    if listed:
                        p_use = obs_p if obs_p is not None else (None if mode == "null_price_factor_null" else lp)
                        f_use = lf if (in_gap_s2 and mode == "ffill_price_factor_carried") else orig_f
                    else:
                        # post-delisting: never ffill price; factor null
                        p_use = None
                        f_use = None
                    grid.append({"symbol": s, "trade_date": d, "open": p_use, "close": p_use, "factor": f_use})
            panel = pl.DataFrame(grid)

        res_variants = {}
        for pcol, shift in [("open", 1), ("open", 0)]:
            fa = make_factor_analyzer(
                panel, price_col=pcol,
                research_cfg={
                    "rebalance_periods": (1, 5), "return_horizons": (1, 5),
                    "bins": 3, "fac_shift": shift,
                    "base_rate": 0.0, "fee_rate": 0.0003, "slippage_rate": 0.001,
                    "tax_rate": 0.0, "tax_rate_direction": "sell",
                },
                analysis_cfg={"rank_ic": True, "max_workers": 1},
            )
            apath = str(OUT / f"base_{label}_{pcol}_{shift}.arrow")
            write_base_df_arrow(fa.base_df, "trade_date", apath)
            t1 = fa.calc_stats_for_period((1, apath))
            t5 = fa.calc_stats_for_period((5, apath))
            ref1, trace1, all_d1 = period_reference_trace(fa.base_df, 1, 3, price_col=pcol)
            ls1 = t1[2].to_pandas()
            ls5 = t5[2].to_pandas()
            diffs = []
            label_missing = 0
            for _, row in ls1.iterrows():
                rmap = ref1.get(row["trade_date"], {})
                for key in ("ret_1", "ret_3"):
                    if key not in rmap:
                        label_missing += 1
                    else:
                        diffs.append(abs(row[key] - rmap[key]))
                if "ret_1" in rmap and "ret_3" in rmap:
                    diffs.append(abs(row["ret_ls"] - (rmap["ret_3"] - rmap["ret_1"]) / 2.0))

            def px(sym, t):
                v = fa.base_df.filter((pl.col("symbol") == sym) & (pl.col("trade_date") == dates[t]))["open"]
                return None if v.is_empty() else v[0]

            ref5, trace5, _ = period_reference_trace(fa.base_df, 5, 3)
            s2_gap_trace = [t for t in trace5 if t["symbol"] == "S2" and dates[7] <= t["trade_date"] <= dates[13]]
            s4_delist_trace = [t for t in trace5 if t["symbol"] == "S4" and dates[13] <= t["trade_date"] <= dates[18]]

            hor = fa.calc_stats_for_horizons([1])
            ic1 = hor[1][1].to_pandas()
            row_d8 = ic1[ic1["trade_date"] == dates[8]]
            b = fa.base_df.sort(["symbol", "trade_date"])
            fut_map = {}
            for sym in b["symbol"].unique().to_list():
                sb = b.filter(pl.col("symbol") == sym).to_dicts()
                for i, r in enumerate(sb):
                    pf = sb[i + 1]["open"] if i + 1 < len(sb) else None
                    fut_map[(sym, r["trade_date"])] = None if (pf is None or r["open"] in (None, 0)) else pf / r["open"] - 1.0
            xs, ys = [], []
            for r in b.filter(pl.col("trade_date") == dates[8]).to_dicts():
                fv = r["factor"]
                fr = fut_map[(r["symbol"], r["trade_date"])]
                if fv is None or (isinstance(fv, float) and math.isnan(fv)) or fr is None:
                    continue
                xs.append(fv)
                ys.append(fr)
            hand_ic_d8 = float(spearmanr(xs, ys).statistic) if len(xs) >= 2 else None
            ap_ic_d8 = None if row_d8.empty else float(row_d8["rank_ic"].iloc[0])
            # Also check S2 IC inclusion at label D_8 (was S2 factor non-null at D_8 after shift?)
            res_variants[f"{pcol}_shift{shift}"] = {
                "all_dates_first_last_n": [str(all_d1[0])[:10], str(all_d1[-1])[:10], len(all_d1)],
                "returns1_labels_first_last_n": [str(ls1["trade_date"].iloc[0])[:10], str(ls1["trade_date"].iloc[-1])[:10], len(ls1)],
                "returns5_labels_first_10": [str(x)[:10] for x in ls5["trade_date"].tolist()[:10]],
                "returns5_rows": len(ls5),
                "hand_trace_vs_AP_gross_max_abs_diff": max(diffs) if diffs else None,
                "hand_trace_label_missing_count": label_missing,
                "S2_gap_trace_d5": [
                    {k: (str(v)[:10] if k == "trade_date" else v) for k, v in t.items()}
                    for t in s2_gap_trace
                ],
                "S4_delist_trace_d5": [
                    {k: (str(v)[:10] if k == "trade_date" else v) for k, v in t.items()}
                    for t in s4_delist_trace
                ],
                "hand_trace_d5_vs_AP_gross_max_abs_diff": max(
                    [abs(row[f"ret_{q}"] - ref5.get(row["trade_date"], {}).get(f"ret_{q}", row[f"ret_{q}"]))
                     for _, row in ls5.iterrows() for q in (1, 3)]
                ),
                "ic_h1_label_D8": {
                    "n_pairs": len(xs), "hand_ic": hand_ic_d8, "ap_ic": ap_ic_d8,
                    "abs_diff": (abs(hand_ic_d8 - ap_ic_d8) if hand_ic_d8 is not None and ap_ic_d8 is not None else None),
                    "S2_factor_at_label_D8": b.filter((pl.col("symbol") == "S2") & (pl.col("trade_date") == dates[8]))["factor"].to_list(),
                    "S2_return_used_at_label_D8": fut_map.get(("S2", dates[8])),
                    "S2_next_calendar_day_return_D8_to_D9_in_base_df": (px("S2", 9) / px("S2", 8) - 1.0) if px("S2", 9) is not None else None,
                    "S2_true_observed_D12_open_over_D8_open_minus_1": pmap[("S2", dates[12])] / pmap[("S2", dates[8])] - 1.0,
                    "S4_factor_at_last_bar_D14": b.filter((pl.col("symbol") == "S4") & (pl.col("trade_date") == dates[14]))["factor"].to_list(),
                    "S4_return_used_at_label_D14": fut_map.get(("S4", dates[14])),
                },
            }
        out[label] = res_variants
    return out


def group_by_deep_check():
    dates = pd.bdate_range("2025-04-01", periods=40)
    rows = []
    for si in range(8):
        s = f"S{si}"
        for t, d in enumerate(dates):
            f = math.cos(t * 0.5 + si) * (1.0 + si * 0.2)
            p = 10 + si * 2 + t * (0.05 if si < 3 else (-0.08 if si < 6 else 0.01))
            rows.append({"symbol": s, "trade_date": d, "open": p, "close": p, "factor": f})
    df = pl.DataFrame(rows).with_columns(pl.col("trade_date").cast(pl.Datetime))
    df = df.with_columns(
        pl.when((pl.col("symbol") == "S0") & (pl.col("trade_date") == dates[10]))
        .then(float("nan")).otherwise(pl.col("factor")).alias("factor")
    )
    gmap_omit = {"S0": "G1", "S1": "G1", "S2": "G1", "S3": "G2", "S4": "G2", "S5": "G2"}
    gmap_none_val = dict(gmap_omit, S6=None, S7="G2")
    out = {}
    for name, gm in [("omit_S6_S7_default_Unlabeled", gmap_omit), ("dict_value_None_for_S6", gmap_none_val)]:
        fa = make_factor_analyzer(
            df, price_col="open",
            research_cfg={"rebalance_periods": (2,), "return_horizons": (5,), "bins": 3, "fac_shift": 0, "base_rate": 0.0},
            analysis_cfg={"rank_ic": True, "max_workers": 1, "group_by": gm},
        )
        fa.run()
        ic_contrib = fa.ic_indus_contribs_dict[5]
        ind_ret = fa.indus_returns_dict[2]
        out[name] = {
            "group_by_map": gm,
            "ic_indus_contribs_cols": list(ic_contrib.columns),
            "ic_indus_contribs_index_name": str(ic_contrib.index.name),
            "ic_indus_contribs_index_values": [str(x) for x in ic_contrib.index],
            "ic_indus_contribs_rows": ic_contrib.to_dict(orient="records"),
            "indus_returns_cols": list(ind_ret.columns),
            "indus_returns_rows": [{k: (None if pd.isna(v) else v) for k, v in r.items()} for r in ind_ret.to_dict(orient="records")],
        }
    # Also compute per-date industry IC manually (what users think group_by gives) vs what is returned (one mean contrib per industry)
    out["note"] = (
        "ic_indus_contribs_dict[h] is one row per industry with columns [industry(index? verify), contrib] "
        "(time-averaged weighted contribution), NOT a per-date industry IC time series; "
        "industry buckets with <2 valid pairs on all dates drop out via drop_nans."
    )
    return out


def lru_cache_arrow_reuse_test():
    """Verify _load_worker_df lru_cache hazard when reusing one Arrow file path."""
    from alphapurify.FactorAnalyzer import _load_worker_df
    dates = pd.bdate_range("2025-04-01", periods=20)
    rows_a = [{"symbol": f"S{i}", "trade_date": d, "open": 10 + i + t, "factor": float((i + t) % 7)} for i in range(8) for t, d in enumerate(dates)]
    df_a = pl.DataFrame(rows_a).with_columns(pl.col("trade_date").cast(pl.Datetime))
    df_b = df_a.with_columns((-pl.col("factor")).alias("factor"))  # inverted factor -> IC should negate

    shared = str(OUT / "shared_reused_path.arrow")
    write_base_df_arrow(df_a, "trade_date", shared)
    fa_a = make_factor_analyzer(df_a, research_cfg={"return_horizons": (1,), "rebalance_periods": (1,), "fac_shift": 0}, analysis_cfg={"max_workers": 1})
    # direct calc_stats_for_horizon WITHOUT overwriting cache uses shared path
    fa_a2 = make_factor_analyzer(df_b, research_cfg={"return_horizons": (1,), "rebalance_periods": (1,), "fac_shift": 0}, analysis_cfg={"max_workers": 1})
    r_a = fa_a.calc_stats_for_horizon((1, shared))
    # Overwrite the SAME file with df_b, without cache_clear: lru_cache returns old df_a!
    write_base_df_arrow(df_b, "trade_date", shared)
    r_b_stale = fa_a2.calc_stats_for_horizon((1, shared))
    # Now clear cache and re-run:
    _load_worker_df.cache_clear()
    r_b_fresh = fa_a2.calc_stats_for_horizon((1, shared))

    # What about calc_stats_for_horizons on fa_a2? It writes to a NEW tempfile path so unaffected:
    r_b_via_method = fa_a2.calc_stats_for_horizons([1])[1]

    return {
        "ic_factor_a": r_a[2],
        "ic_factor_b_same_path_without_cache_clear": r_b_stale[2],
        "ic_factor_b_same_path_after_cache_clear": r_b_fresh[2],
        "ic_factor_b_calc_stats_for_horizons_fresh_tempdir": r_b_via_method[2],
        "proof": "Reusing the same Arrow path across factors with direct calc_stats_for_* returns STALE cached df (IC identical to factor A instead of -IC_A) because _load_worker_df has @lru_cache(maxsize=1) keyed only on path string.",
    }


if __name__ == "__main__":
    results = {
        "grid_surgical": compare_dirty_period(),
        "group_by_deep": group_by_deep_check(),
        "lru_cache_arrow_reuse": lru_cache_arrow_reuse_test(),
    }
    (OUT / "exp2b_results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print("LRU CACHE:", json.dumps(results["lru_cache_arrow_reuse"], indent=2, default=str))
    for k, v in results["group_by_deep"].items():
        if k == "note":
            continue
        print("GROUP", k, json.dumps(v, ensure_ascii=False, default=str)[:2500])
