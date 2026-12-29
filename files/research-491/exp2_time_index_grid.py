"""Exp 2 (#491): time-index hand-verification, fac_shift, F3 labels, grid shaping, group_by, AlphaPurifier."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl
from scipy import stats as sps

from alphapurify.FactorAnalyzer import FactorAnalyzer
from alphapurify.AlphaPurifier import AlphaPurifier
from bridge_491 import make_factor_analyzer

OUT = Path(os.environ.get("R491_OUT", "/tmp/research491_out")) / "exp2"
OUT.mkdir(parents=True, exist_ok=True)
results = {}


def build_raw_panel():
    T = 26
    dates = pd.bdate_range("2025-04-01", periods=T)
    syms = [f"S{i}" for i in range(5)]
    open_p, close_p, vwap_p, fac = {}, {}, {}, {}
    rows = []
    for s, sym in enumerate(syms):
        for t in range(T):
            o = round(10 * (s + 2) + (t + 1) * (s + 1) * 0.3 + ((t * 7 + s * 3) % 5) * 0.11, 6)
            c = round(o * (1.0 + 0.004 * (s - 2) + 0.001 * ((t % 4) - 1)), 6)
            v = round((o + c) / 2.0, 6)
            f = round(3.0 * math.sin(0.35 * t + 1.3 * s) + 0.7 * s - 0.2 * t * ((s % 2) * 2 - 1), 6)
            open_p[(s, t)] = o
            close_p[(s, t)] = c
            vwap_p[(s, t)] = v
            fac[(s, t)] = f
            # Dirty-panel perturbations
            include = True
            fv = f
            if s == 0 and t == 5:
                fv = float("nan")
            if s == 1 and t == 7:
                fv = None
            if s == 2 and t in (9, 10, 11):
                include = False  # whole-day missing rows (suspension)
            if s == 4 and t > 14:
                include = False  # delisted after t=14
            if include:
                rows.append({
                    "symbol": sym, "trade_date": dates[t],
                    "open": o, "close": c, "vwap": v, "factor": fv, "_s": s, "_t": t,
                })
    full_rows = []
    for s, sym in enumerate(syms):
        for t in range(T):
            full_rows.append({
                "symbol": sym, "trade_date": dates[t],
                "open": open_p[(s, t)], "close": close_p[(s, t)], "vwap": vwap_p[(s, t)],
                "factor": fac[(s, t)], "_s": s, "_t": t,
            })
    return (
        pl.from_pandas(pd.DataFrame(full_rows)),
        pl.from_pandas(pd.DataFrame(rows)),
        dates,
        syms,
        open_p, close_p, vwap_p, fac,
    )


full_panel, dirty_panel, dates, syms, OPEN, CLOSE, VWAP, F = build_raw_panel()


# ---------------- Pure Python hand reference for IC ----------------
def pearson(xs, ys):
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    return cov / math.sqrt(vx * vy)


def spearman(xs, ys):
    def rankdata(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        ranks = [0.0] * len(v)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
                j += 1
            avg = (i + j) / 2.0 + 1.0
            for k in range(i, j + 1):
                ranks[order[k]] = avg
            i = j + 1
        return ranks
    return pearson(rankdata(xs), rankdata(ys))


def hand_ic_clean(price_dict, fac_shift, h, method="spearman"):
    # Complete grid S=0..4, t=0..25. At row date index u (label L = D_u):
    # factor = F[s, u - fac_shift], fut_ret = price[s, u+h]/price[s, u] - 1.
    T = len(dates)
    out = {}
    for u in range(T):
        pairs = []
        for s in range(len(syms)):
            fu = u - (fac_shift or 0)
            if fu < 0 or u + h >= T:
                continue
            fv = F[(s, fu)]
            if fv is None or math.isnan(fv):
                continue
            p0 = price_dict[(s, u)]
            pf = price_dict[(s, u + h)]
            if p0 == 0 or pf == 0:
                continue
            r = pf / p0 - 1.0
            if r == -1:
                continue
            pairs.append((fv, r))
        if len(pairs) >= 2:
            fvals = [p[0] for p in pairs]
            rvals = [p[1] for p in pairs]
            ic = spearman(fvals, rvals) if method == "spearman" else pearson(fvals, rvals)
            out[dates[u]] = ic
    return out


# ---------------- Pure Python hand reference for period (int d) ----------------
def hand_period_from_base_df(fa: FactorAnalyzer, period: int, bins: int, fee_buy: float, fee_sell: float):
    """Independent pure-Python re-implementation of AP int-period portfolio math.

    Input is fa.base_df (already fac_shifted by AP __init__). Returns pre-F3 and F3
    daily frame dict keyed by date label.
    """
    tcol, scol, pcol, fcol = fa.trade_date_col, fa.symbol_col, fa.price_col, fa.factor_name
    raw_rows = fa.base_df.to_dicts()
    # F4 filter
    f4_rows = [
        r for r in raw_rows
        if r[fcol] is not None and not (isinstance(r[fcol], float) and math.isnan(r[fcol]))
    ]
    # sort by [trade_date, rank average]
    from collections import defaultdict
    by_date = defaultdict(list)
    for r in f4_rows:
        by_date[r[tcol]].append(r)
    df_sorted = []
    for dt in sorted(by_date):
        rows_d = by_date[dt]
        # average rank
        vals = sorted(r[fcol] for r in rows_d)
        ranks = {}
        # map value -> average rank (unique values on test)
        rank_of = {}
        for v in vals:
            idxs = [i for i, x in enumerate(vals) if x == v]
            rank_of[v] = (idxs[0] + idxs[-1]) / 2.0 + 1.0
        rows_with_rank = sorted(rows_d, key=lambda r: rank_of[r[fcol]])
        n = len(rows_with_rank)
        for pos, r in enumerate(rows_with_rank):
            q = min(int(math.floor(pos * bins / n)) + 1, bins)
            rr = dict(r)
            rr["_q_init"] = q
            df_sorted.append(rr)

    # price 0->None, price_fut = next row for symbol in df_sorted (order is trade_date asc)
    # group row indices per symbol preserving order
    sym_rows = defaultdict(list)
    for r in df_sorted:
        sym_rows[r[scol]].append(r)
    with_fut = []
    for sym, srows in sym_rows.items():
        for i, r in enumerate(srows):
            pf = srows[i + 1][pcol] if i + 1 < len(srows) else None
            if pf is not None and pf != 0:
                r2 = dict(r)
                p0 = r2[pcol]
                r2["_pf"] = None if p0 is None else pf
                r2["_fut_ret_1"] = None if p0 is None else (pf / p0 - 1.0)
                if r2["_fut_ret_1"] == -1:
                    r2["_fut_ret_1"] = None
                with_fut.append(r2)

    all_dates = sorted({r[tcol] for r in with_fut})
    date_to_gid = {d: i for i, d in enumerate(all_dates)}
    rebalance_dates = all_dates[::period]
    reb_set = set(rebalance_dates)

    # epoch and rebalance quantile fixed per (symbol, g)
    for r in with_fut:
        r["_g"] = date_to_gid[r[tcol]] // period
    reb_rows = [r for r in with_fut if r[tcol] in reb_set]
    reb_q_map = {(r[scol], r["_g"]): r["_q_init"] for r in reb_rows}

    # inner join df with rebalance_df on [symbol, g]
    joined = []
    for r in with_fut:
        key = (r[scol], r["_g"])
        if key in reb_q_map:
            r2 = dict(r)
            r2["_q"] = reb_q_map[key]
            joined.append(r2)

    # w initial at rebalance dates = 1 / count of joined rows in [trade_date, quantile]
    cnt_q = defaultdict(int)
    for r in joined:
        if r[tcol] in reb_set:
            cnt_q[(r[tcol], r["_q"])] += 1
    for r in joined:
        r["_w_raw_init"] = (1.0 / cnt_q[(r[tcol], r["_q"])]) if r[tcol] in reb_set else 0.0

    # full = holdings x date_g
    holdings = sorted({(r[scol], r["_g"], r["_q_init"]) for r in reb_rows})
    date_g = sorted({(r[tcol], r["_g"]) for r in joined})
    df_small = {(r[scol], r[tcol], r["_g"]): r for r in joined}
    full_rows_p = []
    for sym, g, q in holdings:
        for dt, gg in date_g:
            if gg != g:
                continue
            src = df_small.get((sym, dt, g))
            fut_ret_1 = src["_fut_ret_1"] if (src is not None and src["_fut_ret_1"] is not None) else 0.0
            w_init = src["_w_raw_init"] if src is not None else 0.0
            full_rows_p.append({
                "symbol": sym, "dt": dt, "g": g, "q": q,
                "fut_ret_1": fut_ret_1, "w_init": w_init,
            })

    # sort by [symbol, dt]
    full_rows_p.sort(key=lambda r: (r["symbol"], r["dt"]))
    # forward_fill w0 per [symbol, g]
    last_w0 = {}
    for r in full_rows_p:
        key = (r["symbol"], r["g"])
        if r["w_init"] > 0:
            last_w0[key] = r["w_init"]
            r["w0"] = r["w_init"]
        else:
            r["w0"] = last_w0.get(key)
    # cum_ret per [symbol, g] and lag
    cum = {}
    for r in full_rows_p:
        key = (r["symbol"], r["g"])
        cum[key] = cum.get(key, 1.0) * (1.0 + r["fut_ret_1"])
        r["_cum"] = cum[key]
    # lag cum within sorted-by-(symbol,dt) order
    prev_cum = {}
    for r in full_rows_p:
        key = (r["symbol"], r["g"])
        r["cum_ret_lag"] = prev_cum.get(key, 1.0)
        prev_cum[key] = r["_cum"]
    # raw_w and normalized w per [dt, q]
    for r in full_rows_p:
        r["raw_w"] = r["w0"] * r["cum_ret_lag"]
    norm_sum = defaultdict(float)
    for r in full_rows_p:
        norm_sum[(r["dt"], r["q"])] += r["raw_w"]
    for r in full_rows_p:
        r["w"] = r["raw_w"] / norm_sum[(r["dt"], r["q"])]

    # g_info for df_new (turnover pairing weights at end of epoch)
    g_first, g_last = {}, {}
    for r in full_rows_p:
        g = r["g"]
        if g not in g_first:
            g_first[g] = r["dt"]
        g_last[g] = r["dt"]
    g_keys = sorted(g_first, key=lambda g: g_first[g])
    next_g_first = {g_keys[i]: g_first[g_keys[i + 1]] for i in range(len(g_keys) - 1)}
    last_rows = [r for r in full_rows_p if r["dt"] == g_last[r["g"]] and r["g"] in next_g_first]
    df_new = []
    for r in last_rows:
        r2 = dict(r)
        r2["dt"] = next_g_first[r["g"]]
        r2["raw_w"] = r["w0"] * r["_cum"]
        r2["fut_ret_1"] = None
        df_new.append(r2)
    norm_new = defaultdict(float)
    for r in df_new:
        norm_new[(r["dt"], r["q"])] += r["raw_w"]
    for r in df_new:
        r["w"] = r["raw_w"] / norm_new[(r["dt"], r["q"])]

    # df_reb for cost pairing: regular rebalance rows (g=k) + df_new rows (g=k-1) at date R_k
    reb_reg = [r for r in full_rows_p if r["dt"] in reb_set]
    # group by (dt, q)
    all_reb = reb_reg + df_new
    cost_by_dq = {}
    buy_by_dq = {}
    turnover_by_dq = {}
    reb_dates_sorted = sorted(reb_set)
    min_dt = reb_dates_sorted[0]
    for rdt in reb_dates_sorted:
        qs_here = sorted({q for (d, q) in [(rr["dt"], rr["q"]) for rr in all_reb if rr["dt"] == rdt]})
        for q in qs_here:
            if rdt == min_dt:
                # df_init: rows at min_dt and g == 0 (regular only)
                init_rows = [r for r in reb_reg if r["dt"] == rdt and r["g"] == 0 and r["q"] == q]
                b = sum(r["w"] for r in init_rows)
                s_ = 0.0
            else:
                # find prev g = current g - 1 pairing: AP pairs g_prev of g=k with g_prev=k-1 via shift
                # Identify the two g values present at (rdt, q): k-1 (df_new) and k (regular)
                rows_here = [r for r in all_reb if r["dt"] == rdt and r["q"] == q]
                gs = sorted({r["g"] for r in rows_here})
                # AP shift(1).over([trade_date, quantile]) on sorted unique (trade_date, quantile, g):
                # g_pairs gives (g_prev = gs[0], g_next = gs[1])
                if len(gs) < 2:
                    continue
                g_prev, g_next = gs[0], gs[1]
                prev_map = {r["symbol"]: r["w"] for r in rows_here if r["g"] == g_prev}
                next_map = {r["symbol"]: r["w"] for r in rows_here if r["g"] == g_next}
                b = 0.0
                s_ = 0.0
                for sym in set(prev_map) | set(next_map):
                    diff = next_map.get(sym, 0.0) - prev_map.get(sym, 0.0)
                    b += max(diff, 0.0)
                    s_ += max(-diff, 0.0)
            cost_by_dq[(rdt, q)] = cost_by_dq.get((rdt, q), 0.0) + b * fee_buy + s_ * fee_sell
            buy_by_dq[(rdt, q)] = buy_by_dq.get((rdt, q), 0.0) + b
            turnover_by_dq[(rdt, q)] = turnover_by_dq.get((rdt, q), 0.0) + b + s_

    # ret = w * fut_ret_1 on combined (regular + df_new), grouped by [dt, g, q] then summed over g per [dt, q]
    comb = full_rows_p + df_new
    ret_dq = defaultdict(float)
    cost_dq_sum = defaultdict(float)
    # For cost on non-rebalance dates AP df_main join gives buy=0/sell=0 only where matched; non-reb rows have cost null->sum 0
    for r in comb:
        rv = r["w"] * r["fut_ret_1"] if r["fut_ret_1"] is not None else None
        if rv is not None:
            ret_dq[(r["dt"], r["q"])] += rv
    for (dt, q), cv in cost_by_dq.items():
        cost_dq_sum[(dt, q)] += cv

    all_res_dates = sorted({dt for (dt, _) in ret_dq})
    base_all_dates = sorted(fa.base_df[tcol].unique().to_list())
    next_map = {base_all_dates[i]: base_all_dates[i + 1] for i in range(len(base_all_dates) - 1)}

    pre_f3 = {}
    for dt in all_res_dates:
        rec = {}
        for q in range(1, bins + 1):
            rv = ret_dq.get((dt, q), 0.0)
            cv = cost_dq_sum.get((dt, q), 0.0)
            rec[f"ret_{q}"] = rv
            rec[f"ret_net_{q}"] = rv - cv
            rec[f"ret_net_s_{q}"] = -rv - cv
        rec["ret_ls"] = (rec[f"ret_{bins}"] - rec["ret_1"]) / 2.0
        rec["ret_net_ls"] = rec["ret_ls"] - (cost_dq_sum.get((dt, 1), 0.0) + cost_dq_sum.get((dt, bins), 0.0)) / 2.0
        pre_f3[dt] = rec

    f3_rows = []
    for dt in all_res_dates:
        nd = next_map.get(dt)
        if nd is None:
            continue
        row = {tcol: nd}
        row.update(pre_f3[dt])
        f3_rows.append(row)
    f3_df = pd.DataFrame(f3_rows)
    agg_dates = sorted(reb_dates_sorted)
    agg_df = pd.DataFrame([
        {"trade_date": dt, "cost_ls": (cost_dq_sum.get((dt, 1), 0.0) + cost_dq_sum.get((dt, bins), 0.0)) / 2.0,
         "turnover_ls": (turnover_by_dq.get((dt, 1), 0.0) + turnover_by_dq.get((dt, bins), 0.0)) / 2.0}
        for dt in agg_dates
    ])
    return pre_f3, f3_df, all_dates


# Run AP on clean panel with open & fac_shift=1
for fac_shift in (1, 0):
    for price_col, price_dict in (("open", OPEN), ("close", CLOSE)):
        for d in (1, 2, 5):
            fa = make_factor_analyzer(
                full_panel, price_col=price_col,
                research_cfg={"rebalance_periods": (d,), "return_horizons": (1, 2, 5), "bins": 5, "fac_shift": fac_shift,
                              "base_rate": 0.0, "fee_rate": 0.0003, "slippage_rate": 0.001, "tax_rate": 0.0, "tax_rate_direction": "sell"},
            )
            pre, f3_exp, all_dates = hand_period_from_base_df(fa, d, 5, 0.0003 + 0.001, 0.0003 + 0.001)
            with_dates = fa.calc_stats_for_period  # not used; use explicit serial below
            from bridge_491 import write_base_df_arrow
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                arrow_p = str(Path(td) / "b.arrow")
                write_base_df_arrow(fa.base_df, fa.trade_date_col, arrow_p)
                p_tup = fa.calc_stats_for_period((d, arrow_p))
            ls_pol = p_tup[2].to_pandas()
            ls_pol = ls_pol.sort_values("trade_date").reset_index(drop=True)
            f3_exp_s = f3_exp.sort_values("trade_date").reset_index(drop=True)
            max_diffs = {}
            for col in ["ret_1", f"ret_5", "ret_ls", "ret_net_ls", "ret_net_1", "ret_net_s_1"]:
                max_diffs[col] = float(np.max(np.abs(ls_pol[col].to_numpy() - f3_exp_s[col].to_numpy()))) if len(ls_pol) == len(f3_exp_s) else None
            label_ok = len(ls_pol) == len(f3_exp_s) and all(ls_pol["trade_date"] == f3_exp_s["trade_date"])
            if d in (1, 2) and price_col == "open":
                fa.calc_stats_for_horizons([1, 2, 5])
                res_ic = fa.calc_stats_for_horizons([1, 2, 5])
                ic_hand = hand_ic_clean(price_dict, fac_shift, 5)
                ic_ap = res_ic[5][1]
                ic_ap_map = {r[0]: r[1] for r in ic_ap.select(["trade_date", "rank_ic"]).iter_rows()}
                ic_diff = max(abs(ic_hand[k] - ic_ap_map[k]) for k in ic_hand if k in ic_ap_map) if ic_hand else None
                key = f"{price_col}_shift{fac_shift}_d{d}"
                results.setdefault("hand_verify", {})[key] = {
                    "all_dates_first": str(all_dates[0]),
                    "all_dates_last": str(all_dates[-1]),
                    "n_all_dates": len(all_dates),
                    "returns_rows": len(ls_pol),
                    "returns_first_label": str(ls_pol["trade_date"].iloc[0]),
                    "returns_last_label": str(ls_pol["trade_date"].iloc[-1]),
                    "returns_last_base_date": str(sorted(fa.base_df["trade_date"].unique().to_list())[-1]),
                    "hand_max_abs_diffs": max_diffs,
                    "f3_labels_exact_match": bool(label_ok),
                    "ic5_hand_vs_ap_max_abs_diff": ic_diff,
                    "ic5_rows": ic_ap.height,
                    "ic5_first_label": str(ic_ap["trade_date"].min()),
                    "ic5_last_label": str(ic_ap["trade_date"].max()),
                    "ic5_last_date_equals_D_T_minus_h": ic_ap["trade_date"].max() == dates[-1 - 5],
                    "agg_dfs_n_rows": p_tup[11].height,
                }

# Explicit check of IC labels under (open, shift=0) and (open, shift=1) for h=1,2:
ic_time_table = []
for price_col, pdict in (("open", OPEN), ("close", CLOSE)):
    for shift in (0, 1):
        fa = make_factor_analyzer(
            full_panel, price_col=price_col,
            research_cfg={"rebalance_periods": (1,), "return_horizons": (2,), "bins": 3, "fac_shift": shift},
        )
        res_ic = fa.calc_stats_for_horizons([2])[2][1]
        hand_map = hand_ic_clean(pdict, shift, 2, method="spearman")
        ap_map = {r[0]: r[1] for r in res_ic.select(["trade_date", "rank_ic"]).iter_rows()}
        max_d = max(abs(hand_map[k] - ap_map[k]) for k in hand_map)
        # For a concrete label L = dates[10], find which F and return segment hand map used
        L = dates[10]
        f_idx = 10 - shift
        ic_time_table.append({
            "price_col": price_col, "fac_shift": shift, "h": 2,
            "label_L": str(L),
            "signal_factor_date": str(dates[f_idx]),
            "return_start_price_date": str(dates[10]),
            "return_end_price_date": str(dates[10 + 2]),
            "hand_vs_ap_max_abs_diff_over_all_dates": max_d,
        })
results["ic_label_formulas_verified"] = ic_time_table

# Verify fac_shift applied to factor column in __init__, not price; fac_shift=0 == None
fa_s1 = make_factor_analyzer(full_panel, research_cfg={"fac_shift": 1})
fa_s0 = make_factor_analyzer(full_panel, research_cfg={"fac_shift": 0})
fa_sNone = make_factor_analyzer(full_panel, research_cfg={"fac_shift": None})
s1_sorted = fa_s1.base_df.sort(["symbol", "trade_date"])
orig_sorted = full_panel.sort(["symbol", "trade_date"])
results["fac_shift_mechanics"] = {
    "price_unchanged_in_base_df": s1_sorted["open"].to_list() == orig_sorted["open"].to_list(),
    "factor_at_S0_t1_equals_F_S0_t0": abs(
        s1_sorted.filter((pl.col("symbol") == "S0") & (pl.col("trade_date") == dates[1]))["factor"][0] - F[(0, 0)]
    ) < 1e-12,
    "factor_at_S0_t0_is_null": s1_sorted.filter((pl.col("symbol") == "S0") & (pl.col("trade_date") == dates[0]))["factor"][0] is None,
    "fac_shift_0_equals_None": fa_s0.base_df.equals(fa_sNone.base_df),
}

# vwap price_col and price==0 handling
vwap_rows = full_panel.clone()
vwap_zero = vwap_rows.with_columns(
    pl.when((pl.col("symbol") == "S1") & (pl.col("trade_date") == dates[3]))
    .then(0.0).otherwise(pl.col("vwap")).alias("vwap")
)
fa_vwap = make_factor_analyzer(vwap_zero, price_col="vwap", research_cfg={"rebalance_periods": (1,), "return_horizons": (1,), "fac_shift": 0})
res_v = fa_vwap.calc_stats_for_horizons([1])[1]
results["vwap_price_col"] = {"works": res_v[1].height > 0, "mean_ic": res_v[2]}

# qfq vs raw ex-div and scale invariance
# Raw price: before ex-div D_10, then 10-for-10 split + cash dividend: raw open halves; qfq factor adjusts past prices.
raw_ex = []
qfq_ex = []
qfq_mult = []
exdiv_idx = 10
div_factor = 0.5  # simple 2-for-1 split: factor for dates < exdiv is 0.5
for t in range(len(dates)):
    base = 20.0 + 0.1 * t
    p_raw = base * 0.5 if t >= exdiv_idx else base
    f_qfq = 1.0 if t >= exdiv_idx else 0.5
    p_qfq = round(base * 0.5 if t >= exdiv_idx else base * 0.5, 8)  # continuous! pre-exdiv multiplied by 0.5
    # Actually build continuous raw economic path then apply adjustment factor:
    econ = 20.0 * (1.002 ** t)  # true total-return path (no economic jump)
    raw_p = econ * 0.5 if t >= exdiv_idx else econ  # raw drops ~50% at ex-div t=10
    qfq_p = raw_p * (1.0 if t >= exdiv_idx else 0.5)  # qfq = raw * cum_qfq_factor (0.5 before exdiv)
    raw_ex.append(raw_p)
    qfq_ex.append(qfq_p)
raw_ret_t10 = raw_ex[exdiv_idx] / raw_ex[exdiv_idx - 1] - 1
qfq_ret_t10 = qfq_ex[exdiv_idx] / qfq_ex[exdiv_idx - 1] - 1
# Scale invariance: multiply qfq by 1000 (or arbitrary positive scale) -> cross-day return unchanged
scale_c = 37.5
qfq_scaled = [x * scale_c for x in qfq_ex]
max_scale_diff = max(abs((qfq_scaled[t + 5] / qfq_scaled[t] - 1) - (qfq_ex[t + 5] / qfq_ex[t] - 1)) for t in range(len(dates) - 5))
results["price_scale_and_qfq"] = {
    "raw_return_on_exdiv_day": raw_ret_t10,
    "qfq_return_on_exdiv_day": qfq_ret_t10,
    "true_econ_return_on_exdiv_day": 1.002 - 1,
    "scale_invariance_max_abs_diff_h5": max_scale_diff,
    "note": "Multiplicative constant scale cancels exactly in P[t+h]/P[t]-1; qfq removes ex-div jump if same adjustment basis applied to the whole price series (open and close separately).",
}


# ---------------- Incomplete grid vs complete grid shaping ----------------
# Compare IC and period on:
# (A) dirty incomplete rows directly
# (B) complete grid, factor null outside/missing, price ffill only within [first_bar, last_bar] per symbol
# (C) complete grid, factor null outside/missing, price ffill across ALL missing dates (post-delisting flat price too)
def build_grid_variant(mode):
    out = []
    first_t = {0: 0, 1: 0, 2: 0, 3: 0, 4: 0}
    last_t = {0: 25, 1: 25, 2: 25, 3: 25, 4: 14}
    last_open = {s: None for s in range(5)}
    for t in range(len(dates)):
        for s in range(5):
            row = dirty_panel.filter((pl.col("_s") == s) & (pl.col("_t") == t))
            if row.height > 0:
                o = row["open"][0]
                last_open[s] = o
                fv = row["factor"][0]
                # normalize NaN to null on input
                if fv is not None and isinstance(fv, float) and math.isnan(fv):
                    fv = None
            else:
                fv = None
                if mode == "complete_ffill_in_listing":
                    o = last_open[s] if first_t[s] <= t <= last_t[s] else None
                elif mode == "complete_ffill_all_missing":
                    o = last_open[s] if t >= first_t[s] else None
            out.append({"symbol": syms[s], "trade_date": dates[t], "open": o, "factor": fv})
    return pl.from_pandas(pd.DataFrame(out))

variants = {"A_incomplete_raw": dirty_panel.select(["symbol", "trade_date", "open", "factor"])}
for m in ("complete_ffill_in_listing", "complete_ffill_all_missing"):
    variants[m] = build_grid_variant(m)

grid_cmp = {}
for name, df_in in variants.items():
    fa = make_factor_analyzer(
        df_in, price_col="open",
        research_cfg={"rebalance_periods": (2, 5), "return_horizons": (1, 5), "bins": 3, "fac_shift": 1,
                      "base_rate": 0.0, "fee_rate": 0.0, "slippage_rate": 0.0, "tax_rate": 0.0},
        analysis_cfg={"max_workers": 1},
    )
    fa.run()
    # S2 (index 2, symbol "S2") missing days 9,10,11 (t=9,10,11); last bar before gap is t=8.
    # In IC h=1 at date D_8 label: check what return segment S2 has.
    # For complete variants we can compute S2's price_fut at row D_8 directly via pl shift:
    bdf = fa.base_df.sort(["symbol", "trade_date"])
    # row position of (S2, D_8) and next row's open:
    s2_rows = bdf.filter(pl.col("symbol") == "S2").sort("trade_date").to_dicts()
    pos_d8 = next(i for i, r in enumerate(s2_rows) if r["trade_date"] == dates[8])
    s2_next_after_d8_dt = s2_rows[pos_d8 + 1]["trade_date"] if pos_d8 + 1 < len(s2_rows) else None
    # S2 return earned from D_8 to D_12 (first surviving row after gap) vs D_9:
    # Find S2's fut_ret_1 implied on date D_8 in period backtest: check df rows in period via hand trace or use price dict
    s2_first_after_gap_t = next(t for t in range(9, 26) if (s2_rows and dates[t] in [r["trade_date"] for r in s2_rows] and
                            bdf.filter((pl.col("symbol") == "S2") & (pl.col("trade_date") == dates[t]) & pl.col("open").is_not_null()).height > 0))
    # Compute effective return jump from D_8 to that first non-null-price surviving row
    o_d8 = OPEN[(2, 8)]
    # Find next date with non-null factor AND non-null price in bdf for S2
    next_valid = None
    for r in s2_rows:
        if r["trade_date"] > dates[8] and r["factor"] is not None and not (isinstance(r["factor"], float) and math.isnan(r["factor"])) and r["open"] is not None:
            next_valid = (r["trade_date"], r["open"])
            break
    # Also find actual label dates present in returns_dict[2] and whether date D_9,D_10,D_11 appear as labels or got collapsed
    ret_labels = [pd.Timestamp(x).to_pydatetime() for x in fa.returns_dict[2]["trade_date"]]
    missing_from_ret_labels = [str(d) for d in dates[1:26] if d not in ret_labels]
    # Check S4 delisted tail: last label date and last rows
    grid_cmp[name] = {
        "fa_td": str(fa.td), "fa_freq": fa.freq, "fa_days": fa.days,
        "ic1_rows": len(fa.ics_dict[1]), "ic1_max_date": str(fa.ics_dict[1]["trade_date"].max()),
        "returns2_rows": len(fa.returns_dict[2]),
        "returns2_first_label": str(fa.returns_dict[2]["trade_date"].min()),
        "returns2_last_label": str(fa.returns_dict[2]["trade_date"].max()),
        "panel_dates_missing_from_returns2_labels": missing_from_ret_labels,
        "s2_next_nonnull_factor_row_after_D8": (str(next_valid[0]) if next_valid else None),
        "s2_price_jump_if_shift_over_surviving_rows_pct": ((next_valid[1] / o_d8 - 1) if next_valid else None),
        "s2_return_from_D8_to_next_grid_day_D9_if_ffill_pct": (OPEN[(2, 9)] / o_d8 - 1),
        "ic5_dates_count_vs_25_expected": len(fa.ics_dict[5]),
        "s_stats_panel_columns": list(fa.s_stats_panel.columns),
    }
results["grid_variants"] = grid_cmp

# Explicit test of what calc_stats_for_period fut_ret_1 does on a stock missing from all_dates?
# Test whether all_dates drops a whole date when ALL stocks have price_fut null (only last base date does).
# Test delisted stock S4 post-t=14: in incomplete variant, S4 last bar D_14 has price_fut from next surviving row?
# S4 has NO surviving row after D_14 -> price_fut is None -> row D_14 removed by .filter(price_fut.is_not_null())!
# And during epoch containing D_14, holdings for S4 only exist if S4 present at rebalance date.

# group_by tests: industry IC table, industry returns, missing key & None value in mapping
g_map = {"S0": "Tech", "S1": "Tech", "S2": "Fin", "S3": None}  # S4 deliberately omitted -> "Unlabeled"
fa_g = make_factor_analyzer(
    full_panel, research_cfg={"rebalance_periods": (2,), "return_horizons": (5,), "bins": 3, "fac_shift": 1},
    analysis_cfg={"max_workers": 1, "group_by": g_map, "rank_ic": True},
)
fa_g.run()
ic_ind = fa_g.ic_indus_contribs_dict[5]
ind_ret = fa_g.indus_returns_dict[2]
# Recompute industry_contrib by hand for one industry? Use AP formula on ics:
# Hand check: compute per-date per-industry spearman corr on factor (post-shift base_df) vs fut_ret
bdf = fa_g.base_df.with_columns(pl.col("factor").fill_nan(None).alias("factor"))
p_fut = bdf.with_columns(pl.col("open").shift(-5).over("symbol").alias("pf")).with_columns((pl.col("pf") / pl.col("open") - 1).alias("fut_ret"))
ind_daily = []
for dt, sub in p_fut.group_by("trade_date"):
    inds = {}
    for sym, ind in g_map.items():
        pass
    # group via mapping
    rows_sub = sub.to_dicts()
    by_ind = {}
    for r in rows_sub:
        ind_lbl = g_map.get(r["symbol"], "Unlabeled")
        by_ind.setdefault(ind_lbl, []).append(r)
    for ind_lbl, rr in by_ind.items():
        pairs = [(x["factor"], x["fut_ret"]) for x in rr if x["factor"] is not None and x["fut_ret"] is not None]
        if len(pairs) >= 2:
            ic_v = spearman([x[0] for x in pairs], [x[1] for x in pairs])
            n_stocks_ap = len(rr)  # AP uses pl.count() = all rows in group (incl null factor/fut_ret)
            ind_daily.append({"dt": dt, "industry": ind_lbl, "ic": ic_v, "n_all": n_stocks_ap, "n_valid": len(pairs)})
idf = pd.DataFrame(ind_daily)
# AP weights by n_all / sum(n_all over date)
idf["w_ap"] = idf.groupby("dt")["n_all"].transform(lambda s: s / s.sum())
idf["contrib_ap"] = idf["ic"] * idf["w_ap"]
hand_contrib = idf.groupby("industry")["contrib_ap"].mean().to_dict()
ap_contrib = {r["industry"]: r["contrib"] for r in ic_ind.to_dict("records")}
results["group_by"] = {
    "ic_indus_contribs_cols": list(ic_ind.columns),
    "ic_indus_contribs_rows": ic_ind.to_dict("records"),
    "hand_contrib_by_industry_ap_formula": hand_contrib,
    "max_abs_diff_hand_vs_ap_contrib": max(abs(hand_contrib[k] - ap_contrib[k]) for k in hand_contrib if k in ap_contrib),
    "indus_returns_cols": list(ind_ret.columns),
    "indus_returns_sample": ind_ret.head(6).to_dict("records"),
    "indus_returns_ls_formula_note": "ret_net_ls_i_mean = mean(sum(ret_q_bins)-sum(cost_q_bins)) - mean(sum(-ret_q_1)-sum(cost_q_1)) = mean(sum(ret_q_bins)) + mean(sum(ret_q_1)) - costs (SUM not mean per stock!)",
}

# Verify indus_returns sign: ret_net_s_daily = sum(-ret) - sum(cost), then ret_net_ls_i_mean = ret_net_qt_mean - ret_net_s_qb_mean
# => equals mean(sum(ret_qt)) - mean(-sum(ret_q1)) - (cost_qt + cost_qb) = sum(ret_qt) + sum(ret_q1) - costs (both positive on rising market!)
# Check numbers on synthetic panel to show short leg mean is added not subtracted:
results["group_by"]["indus_returns_numeric_check"] = {
    ind: {"ret_net_s_qb_mean": float(r["ret_net_s_qb_mean"]), "ret_net_qt_mean": float(r["ret_net_qt_mean"]),
          "diff": float(r["ret_net_ls_i_mean"]), "check_sum_vs_diff": float(r["ret_net_qt_mean"] + r["ret_net_s_qb_mean"])}
    for ind, r in [(x["industry"], x) for x in ind_ret.to_dict("records")[:3]]
}

# AlphaPurifier traps re-verified on 200da84
# Build small df with industry None, size NaN, factor NaN, non-sorted order, extra column 'tag'
ap_rows = []
for t in range(6):
    dt = dates[t]
    for s, sym in enumerate(syms):
        ap_rows.append({
            "symbol": sym, "trade_date": dt,
            "size": (float("nan") if (s == 1 and t == 2) else float(10 + s)),
            "industry": (None if (s == 2 and t == 1) else ("IndA" if s % 2 == 0 else "IndB")),
            "factor": (float("nan") if (s == 0 and t == 1) else float(s * 1.5 + t)),
            "tag": f"{sym}_d{t}",
        })
# shuffle rows to test ordering
import random
random.Random(42).shuffle(ap_rows)
ap_in = pd.DataFrame(ap_rows)
pur = AlphaPurifier(ap_in, factor_name="factor", trade_date_col="trade_date", symbol_col="symbol")
out_pur = pur.winsorize("mad", 3).neutralize("multiOLS", ["size"], ["industry"]).standardize("zscore").to_result()
key_set_in = set(zip(ap_in["symbol"], ap_in["trade_date"]))
key_set_out = set(zip(out_pur["symbol"], out_pur["trade_date"]))
missing_keys = key_set_in - key_set_out
# Check industry=None row residuals vs non-null industry
none_row = out_pur[(out_pur["symbol"] == "S2") & (out_pur["trade_date"] == dates[1])]
# Row order check: is (symbol, trade_date) sorted back to original order or grouped by trade_date?
order_pairs = list(zip(out_pur["symbol"], out_pur["trade_date"]))
is_symbol_major = order_pairs == sorted(order_pairs)
is_date_major = list(out_pur["trade_date"]) == sorted(out_pur["trade_date"])
results["AlphaPurifier_traps"] = {
    "n_input_rows": len(ap_in), "n_output_rows": len(out_pur), "n_missing_rows": len(missing_keys),
    "dropped_keys_sample": [(s, str(d)) for (s, d) in sorted(missing_keys, key=lambda x: str(x))[:6]],
    "row_order_symbol_major": is_symbol_major, "row_order_date_major": is_date_major,
    "original_input_was_shuffled": True,
    "to_result_cols": list(out_pur.columns),
    "industry_None_row_present_at_t1": len(none_row) == 1,
    "polars_input_sorted_symbol_major_by_init": list(
        AlphaPurifier(pl.from_pandas(ap_in), "factor", "trade_date", "symbol").df.select(["symbol"]).to_series().to_list()
    )[:6],
}

# Safe external pre-clean + row-key join-back wrapper demonstration (assert 1:1 key join)
def safe_neutralize_external(df: pl.DataFrame, factor_col: str, neutralizer_cols: list[str], industry_col: str) -> pl.DataFrame:
    """External pre-clean + row-key join-back: never lets AP drop/reorder adapter rows."""
    df_in = df.with_row_index("_row_id")
    # Fill/validate industry with explicit category, never None (avoid silent reference-group mixing)
    clean_ind = df_in.with_columns(pl.col(industry_col).fill_null("__UNKNOWN__").alias(industry_col))
    # Rows with valid factor + neutralizers get neutralized; rows with missing factor stay null
    valid_mask = (
        pl.col(factor_col).is_not_null() & ~pl.col(factor_col).is_nan()
    )
    for c in neutralizer_cols:
        valid_mask = valid_mask & pl.col(c).is_not_null() & ~pl.col(c).is_nan()
    sub = clean_ind.filter(valid_mask).to_pandas()
    # Exclude reference-group collision by neutralizing inside each non-null industry via dummy_cols
    res = (
        AlphaPurifier(sub, factor_name=factor_col, trade_date_col="trade_date", symbol_col="symbol")
        .neutralize("multiOLS", neutralizer_cols, [industry_col])
        .to_result(cols=["_row_id", factor_col])
        .rename(columns={factor_col: factor_col + "_neut"})
    )
    merged = clean_ind.join(pl.from_pandas(res), on="_row_id", how="left")
    assert merged.height == df_in.height, "join-back row count mismatch"
    return merged.select(["_row_id", "symbol", "trade_date", factor_col, factor_col + "_neut"]).sort("_row_id")

sub_demo = pl.from_pandas(pd.DataFrame([
    {"symbol": s, "trade_date": dates[0], "size": 10.0 + i, "industry": ("A" if i % 2 == 0 else None), "factor": (float("nan") if i == 1 else float(i * i))}
    for i, s in enumerate(syms)
]))
out_safe = safe_neutralize_external(sub_demo, "factor", ["size"], "industry")
results["safe_external_joinback"] = {
    "rows_in": sub_demo.height, "rows_out": out_safe.height,
    "keys_preserved_exactly": out_safe["symbol"].to_list() == sub_demo["symbol"].to_list(),
    "nan_input_factor_stays_unjoined": out_safe.filter(pl.col("symbol") == "S1")["factor_neut"][0] is None,
}

(OUT / "exp2_results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
print("Saved", OUT / "exp2_results.json")
for k, v in results.items():
    print("\n==", k)
    print(json.dumps(v, indent=2, ensure_ascii=False, default=str)[:5000])
