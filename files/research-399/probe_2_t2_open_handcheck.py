"""Probe 2: T+2 / 开盘成交时间索引手算对拍、调仓相位、缺失价格/因子的 fill_null(0.0) 行为与 IC 口径。

纯 Python 手算函数 hand_backtest / hand_sleeve_compact 不依赖 numpy/pandas/polars/AlphaPurify。
运行方式同 probe_1（带 if __name__ == "__main__" 保护，供 joblib/loky 安全运行）。
"""
import sys
sys.dont_write_bytecode = True

import json
import math
import os
import platform
import linecache

import numpy as np
import pandas as pd
import polars as pl
import pyarrow as pa
import plotly.io as pio

_SHOW_CALLS = []
pio.show = lambda *a, **k: _SHOW_CALLS.append(1)

import alphapurify
from alphapurify import FactorAnalyzer

AP_SRC = os.environ.get("AP_SRC", "/Users/noasasme/Documents/workspace/github/AlphaPurify")
assert alphapurify.__file__.startswith(os.path.join(AP_SRC, "alphapurify")), alphapurify.__file__

WORK_TMP = os.environ.get("PROBE_TMP") or os.path.join(os.environ.get("PROBE_OUT", "probe_results"), "tmp_arrow")
os.makedirs(WORK_TMP, exist_ok=True)

DATES = pd.date_range("2026-01-05", periods=15, freq="B")  # 2026-01-05(一) .. 2026-01-23(五)
SYMS = ["A", "B", "C", "D"]
OPENS = {
    "A": [10.0, 12.0, 11.0, 15.0, 14.0, 18.0, 16.0, 20.0, 19.0, 24.0, 22.0, 28.0, 26.0, 30.0, 29.0],
    "B": [30.0, 28.0, 27.0, 25.0, 26.0, 24.0, 23.0, 21.0, 22.0, 20.0, 18.0, 19.0, 17.0, 16.0, 15.0],
    "C": [20.0, 21.0, 20.0, 22.0, 21.0, 23.0, 22.0, 24.0, 23.0, 25.0, 24.0, 26.0, 25.0, 27.0, 26.0],
    "D": [15.0, 15.0, 18.0, 12.0, 20.0, 10.0, 22.0, 14.0, 25.0, 15.0, 28.0, 12.0, 30.0, 18.0, 33.0],
}
INTRADAY = {"A": [1, -1, 2, -2], "B": [-2, 3, -1, 1], "C": [0, 2, -1, 4], "D": [3, -3, 1, -2]}
BASE_SCORES = {"A": 40.0, "B": 30.0, "C": 20.0, "D": 10.0}


def raw_fac(sym, t):
    si = SYMS.index(sym)
    return BASE_SCORES[SYMS[(si + t) % 4]] + 0.1 * si  # 每日轮换名次，确保 fac_shift 改变选股


# ---------------- 15 行纯 Python 紧凑手算（无费用、完整行、price_col="open"） ----------------
def hand_sleeve_compact(O, F, dates, fac_shift, bins=3, period=2, top=True):
    nT = len(dates)
    shift = fac_shift or 0
    S = list(range(shift, nT - 1))                     # 行 u 因子 shift 后非空且下一根价格存在
    rebs = set(S[::period])                           # all_dates[::period]
    sleeve, out = {}, []
    for u in S:
        if u in rebs:                                 # 调仓 bar：在 open[u] 按 F[u-shift] 分组建仓
            order = sorted(O.keys(), key=lambda s: F[s][u - shift])
            members = order[-1:] if top else order[:2]  # bins=3,N=4 -> q3=最高分1只, q1=最低分2只
            sleeve = {s: 1.0 / len(members) for s in members}
        r = {s: O[s][u + 1] / O[s][u] - 1.0 for s in sleeve}  # price_fut/price - 1 = open[u+1]/open[u]-1
        ret = sum(w * r[s] for s, w in sleeve.items())
        gross = sum(w * (1.0 + r[s]) for s, w in sleeve.items())
        sleeve = {s: w * (1.0 + r[s]) / gross for s, w in sleeve.items()}  # 持有期权重漂移归一
        out.append((dates[u + 1], ret))                # 收益实现的 open 日期 = u+1（AP 将此行标签写成 u+1，末行例外为 NaT）
    return out


# ---------------- 完整纯 Python 手算（含 5 个分位、换手、方向费率/印花税、漂移与 df_new 配对） ----------------
def pure_rank_avg(vals):
    valid = [i for i, v in enumerate(vals) if v is not None and not (isinstance(v, float) and math.isnan(v))]
    sidx = sorted(valid, key=lambda i: vals[i])
    ranks = [None] * len(vals)
    k = 0
    while k < len(sidx):
        j = k
        while j + 1 < len(sidx) and vals[sidx[j + 1]] == vals[sidx[k]]:
            j += 1
        for m in range(k, j + 1):
            ranks[sidx[m]] = (k + 1 + j + 1) / 2.0
        k = j + 1
    return ranks


def pure_pearson(xs, ys):
    pairs = [(x, y) for x, y in zip(xs, ys)
             if x is not None and y is not None
             and not (isinstance(x, float) and math.isnan(x)) and not (isinstance(y, float) and math.isnan(y))]
    n = len(pairs)
    if n < 2:
        return None
    mx, my = sum(p[0] for p in pairs) / n, sum(p[1] for p in pairs) / n
    cov = sum((x - mx) * (y - my) for x, y in pairs)
    vx = sum((x - mx) ** 2 for x, _ in pairs)
    vy = sum((y - my) ** 2 for _, y in pairs)
    return cov / math.sqrt(vx * vy) if vx > 0 and vy > 0 else None


def hand_backtest(date_list, open_map, raw_f_map, fac_shift, bins, period, fee_buy, fee_sell, syms_list):
    sf = {}
    for s in syms_list:
        t_rows = sorted(t for t in range(len(date_list)) if (s, t) in open_map)
        for pos, t in enumerate(t_rows):
            if fac_shift:
                sf[(t, s)] = raw_f_map.get((s, t_rows[pos - fac_shift])) if pos >= fac_shift else None
            else:
                sf[(t, s)] = raw_f_map.get((s, t))
    q_at, keep_fac = {}, {}
    for t in range(len(date_list)):
        st = [s for s in syms_list if (s, t) in open_map]
        vals = [sf.get((t, s)) for s in st]
        n = len(st)
        nonnull = [v for v in vals if v is not None]

        def sk(v):
            return (1, 0.0) if isinstance(v, float) and math.isnan(v) else (0, v)

        rlist = []
        for v in vals:
            if v is None:
                rlist.append(None)
            else:
                less = sum(1 for u in nonnull if sk(u) < sk(v))
                eq = sum(1 for u in nonnull if sk(u) == sk(v))
                rlist.append(less + (eq + 1) / 2.0)
        order = sorted(range(n), key=lambda i: (0, 0.0) if rlist[i] is None else (1, rlist[i]))
        qt = [None] * n
        for pos, i in enumerate(order):
            qt[i] = min(math.floor(pos * bins / n) + 1, bins)
        q_at[t], keep_fac[t] = {}, set()
        for i, s in enumerate(st):
            if vals[i] is not None:  # is_not_null: 保留 NaN，仅丢 None/null
                q_at[t][s] = qt[i]
                keep_fac[t].add(s)

    survives, fut_ret_raw, price_used = set(), {}, {}
    for s in syms_list:
        t_in = [t for t in range(len(date_list)) if (s, t) in open_map and s in keep_fac[t]]
        for pos, t in enumerate(t_in):
            o = open_map[(s, t)]
            price_used[(t, s)] = None if o == 0 else o
            o_next = open_map[(s, t_in[pos + 1])] if pos + 1 < len(t_in) else None
            pf = None if (o_next == 0) else o_next
            if pf is None:
                continue
            survives.add((t, s))
            r = (pf / price_used[(t, s)] - 1.0) if price_used[(t, s)] is not None else None
            fut_ret_raw[(t, s)] = None if r == -1 else r

    all_t = sorted({t for (t, _) in survives})
    reb_t = all_t[::period]
    reb_set = set(reb_t)
    g_of = {t: i // period for i, t in enumerate(all_t)}
    gs = sorted(set(g_of.values()))
    g_first = {g: min(t for t in all_t if g_of[t] == g) for g in gs}
    g_last = {g: max(t for t in all_t if g_of[t] == g) for g in gs}
    next_gf = {g: (g_first[gs[i + 1]] if i + 1 < len(gs) else None) for i, g in enumerate(gs)}
    holdings = {g: {s: q_at[g_first[g]][s] for s in syms_list if (g_first[g], s) in survives} for g in gs}

    per_row = {}
    for s in syms_list:
        for g in gs:
            ts = [t for t in all_t if g_of[t] == g and s in holdings[g]]
            w0_prev, cp_prev = None, 1.0
            for t in ts:
                q = holdings[g][s]
                cnt = sum(1 for u in holdings[g] if holdings[g][u] == q and (t, u) in survives)
                w_mask = (1.0 / cnt) if (t in reb_set and (t, s) in survives and cnt > 0) else 0.0
                w0 = w_mask if w_mask > 0 else w0_prev
                w0_prev = w0
                r1 = fut_ret_raw.get((t, s)) if (t, s) in survives else None
                r1f = 0.0 if r1 is None else r1
                cr = cp_prev * (1.0 + r1f)
                per_row[(t, s)] = {"q": q, "g": g, "w0": w0, "cr_lag": cp_prev, "cr": cr, "r1": r1f}
                cp_prev = cr

    raw_w = {k: v["w0"] * v["cr_lag"] for k, v in per_row.items()}
    df_rows = []
    for (t, s), info in per_row.items():
        norm = sum(w for (t2, u2), w in raw_w.items() if t2 == t and per_row[(t2, u2)]["q"] == info["q"])
        df_rows.append({"t": t, "g": info["g"], "q": info["q"], "s": s,
                        "w": info["w0"] * info["cr_lag"] / norm, "r1": info["r1"]})
    new_rows = []
    for (t, s), info in per_row.items():
        g = info["g"]
        if t == g_last[g] and next_gf[g] is not None:
            new_rows.append({"t": next_gf[g], "g": g, "q": info["q"], "s": s, "rw": info["w0"] * info["cr"]})
    for nr in new_rows:
        denom = sum(x["rw"] for x in new_rows if x["t"] == nr["t"] and x["q"] == nr["q"])
        nr["w"], nr["r1"] = nr["rw"] / denom, None

    all_rows = df_rows + new_rows
    reb_rows = [r for r in all_rows if r["t"] in reb_set]
    min_dt = all_t[0]
    buy_map, sell_map = {}, {}
    for r in reb_rows:
        if r["t"] == min_dt and r["g"] == 0:
            buy_map[(r["t"], r["q"], r["g"], r["s"])] = r["w"]
            sell_map[(r["t"], r["q"], r["g"], r["s"])] = 0.0
    main_reb = [r for r in reb_rows if not (r["t"] == min_dt and r["g"] == 0)]
    by_tq = {}
    for (t, q, g) in sorted({(r["t"], r["q"], r["g"]) for r in main_reb}):
        by_tq.setdefault((t, q), []).append(g)
    for (t, q), gl in by_tq.items():
        for i in range(1, len(gl)):
            gp, gn = gl[i - 1], gl[i]
            prev_w = {r["s"]: r["w"] for r in main_reb if r["t"] == t and r["q"] == q and r["g"] == gp}
            next_w = {r["s"]: r["w"] for r in main_reb if r["t"] == t and r["q"] == q and r["g"] == gn}
            for s in set(prev_w) | set(next_w):
                wn, wp = next_w.get(s), prev_w.get(s)
                if wn is not None and wp is not None:
                    d = wn - wp
                    b, sl = (d if d > 0 else 0.0), (-d if d < 0 else 0.0)
                elif wp is not None:
                    b, sl = 0.0, wp
                else:
                    b, sl = wn, 0.0
                buy_map[(t, q, gn, s)] = b
                sell_map[(t, q, gp, s)] = sl

    t_list_out = sorted({r["t"] for r in all_rows})
    result = []
    for i, t in enumerate(t_list_out):
        row = {"orig_date": pd.Timestamp(date_list[t]), "label_date": (pd.Timestamp(date_list[t_list_out[i + 1]]) if i + 1 < len(t_list_out) else None)}
        for q in range(1, bins + 1):
            sub = [r for r in all_rows if r["t"] == t and r["q"] == q]
            rq = sum(r["w"] * r["r1"] for r in sub if r["w"] is not None and r["r1"] is not None)
            cq = sum(buy_map.get((r["t"], r["q"], r["g"], r["s"]), 0.0) * fee_buy +
                     sell_map.get((r["t"], r["q"], r["g"], r["s"]), 0.0) * fee_sell for r in sub)
            row[f"ret_{q}"] = rq
            row[f"ret_s_{q}"] = -rq
            row[f"ret_net_{q}"] = rq - cq
            row[f"ret_net_s_{q}"] = -rq - cq
            row[f"_cost_{q}"] = cq
        row["ret_ls"] = (row[f"ret_{bins}"] - row["ret_1"]) / 2.0
        row["ret_net_ls"] = row["ret_ls"] - (row["_cost_1"] + row[f"_cost_{bins}"]) / 2.0
        result.append(row)

    cg = {q: 1.0 for q in range(1, bins + 1)}
    cn = {q: 1.0 for q in range(1, bins + 1)}
    cs = {q: 1.0 for q in range(1, bins + 1)}
    cns = {q: 1.0 for q in range(1, bins + 1)}
    cls = cnls = 1.0
    for row in result:
        for q in range(1, bins + 1):
            cg[q] *= 1.0 + row[f"ret_{q}"]
            cn[q] *= 1.0 + row[f"ret_net_{q}"]
            cs[q] *= 1.0 + row[f"ret_s_{q}"]
            cns[q] *= 1.0 + row[f"ret_net_s_{q}"]
            row[f"cum_ret_net_{q}"] = cn[q]
            row[f"cum_ret_net_s_{q}"] = cns[q]
        row[f"cum_ret_{bins}"] = cg[bins]
        row["cum_ret_s_1"] = cs[1]
        cls *= 1.0 + row["ret_ls"]
        cnls *= 1.0 + row["ret_net_ls"]
        row["cum_ret_ls"] = cls
        row["cum_ret_net_ls"] = cnls
    # rebalance calendar dates
    reb_dates_real = [pd.Timestamp(date_list[i]) for i in reb_t]
    return result, reb_dates_real


def make_panel(open_override=None, fac_override=None, drop_rows=None):
    rows = []
    for t, dt in enumerate(DATES):
        for sym in SYMS:
            if drop_rows and (sym, t) in drop_rows:
                continue
            o = float(OPENS[sym][t])
            row = {"trade_date": dt, "symbol": sym, "open": o,
                   "close": o + float(INTRADAY[sym][(t + SYMS.index(sym)) % 4]), "f": raw_fac(sym, t)}
            if open_override and (sym, t) in open_override:
                row["open"] = open_override[(sym, t)]
            if fac_override and (sym, t) in fac_override:
                row["f"] = fac_override[(sym, t)]
            rows.append(row)
    return pd.DataFrame(rows)


def make_fa(df, fac_shift=1, bins=3, price_col="open", rank_ic=True, extra_cfg=None):
    cfg = dict(rebalance_periods=(2,), return_horizons=(1, 2, 3, 4, 5), bins=bins, fac_shift=fac_shift,
               base_rate=(0.02,), fee_rate=(0.0,), slippage_rate=(0.0,), tax_rate=(0.0,),
               tax_rate_direction=("sell",), overnight="on")
    if extra_cfg:
        cfg.update(extra_cfg)
    return FactorAnalyzer(df, "trade_date", "symbol", price_col, "f",
                          research_cfg=cfg, analysis_cfg={"rank_ic": rank_ic, "max_workers": 1})


def source_line_containing(snippet, lo, hi):
    path = os.path.join(os.path.dirname(alphapurify.__file__), "FactorAnalyzer.py")
    for ln in range(lo, hi):
        if snippet in linecache.getline(path, ln):
            return ln
    raise RuntimeError(f"line not found: {snippet}")


LN_DF_GROUP = source_line_containing("df_g = (", 995, 1010)


def capture_calc_period(fa, tag):
    fa.run()
    arrow_path = os.path.join(WORK_TMP, f"probe2_{tag}.arrow")
    tbl = fa.base_df.to_arrow()
    with pa.OSFile(arrow_path, "wb") as sink:
        wtr = pa.RecordBatchFileWriter(sink, tbl.schema)
        wtr.write_table(tbl)
        wtr.close()
    cap = {}

    def tr(frame, event, arg):
        if event == "line" and frame.f_code.co_name == "calc_stats_for_period" and frame.f_lineno == LN_DF_GROUP:
            cap["df"] = frame.f_locals["df"].to_pandas()
        return tr

    sys.settrace(tr)
    try:
        fa.calc_stats_for_period((2, arrow_path))
    finally:
        sys.settrace(None)
        if os.path.exists(arrow_path):
            os.remove(arrow_path)
    return fa, cap.get("df")


def compare_returns_dict(res_h, rd, bins):
    cols = [f"ret_{q}" for q in range(1, bins + 1)] + [f"ret_s_{q}" for q in range(1, bins + 1)] \
        + [f"ret_net_{q}" for q in range(1, bins + 1)] + [f"ret_net_s_{q}" for q in range(1, bins + 1)] \
        + [f"cum_ret_net_{q}" for q in range(1, bins + 1)] + [f"cum_ret_net_s_{q}" for q in range(1, bins + 1)] \
        + [f"cum_ret_{bins}", "cum_ret_s_1", "ret_ls", "ret_net_ls", "cum_ret_ls", "cum_ret_net_ls"]
    max_d, label_mm = 0.0, 0
    assert len(res_h) == len(rd), (len(res_h), len(rd))
    for i, hr in enumerate(res_h):
        ar = rd.iloc[i]
        ap_lbl = None if pd.isna(ar["trade_date"]) else pd.Timestamp(ar["trade_date"])
        expected_ap_label = hr["label_date"]  # 最后一行为 None（对应 AP 末行 NaT）
        if (ap_lbl is None) != (expected_ap_label is None):
            label_mm += 1
        elif ap_lbl is not None and ap_lbl != expected_ap_label:
            label_mm += 1
        for c in cols:
            max_d = max(max_d, abs(float(ar[c]) - float(hr[c])))
    return {"max_abs_diff": max_d, "label_mismatches_including_last_NaT": label_mm}


def maps_from_df(df, sub_dates):
    om, rm = {}, {}
    for i, dt in enumerate(sub_dates):
        for s in sorted(df["symbol"].unique()):
            m = df[(df.trade_date == dt) & (df.symbol == s)]
            if len(m):
                om[(s, i)] = float(m.iloc[0]["open"])
                rm[(s, i)] = float(m.iloc[0]["f"])
    return om, rm


def main():
    out = {"env": {"python": platform.python_version(), "pandas": pd.__version__, "polars": pl.__version__,
                   "numpy": np.__version__, "alphapurify_file": alphapurify.__file__}}

    # ---- A. 15 行紧凑纯 Python 手算 vs AP（fac_shift=1, price_col="open", bins=3） ----
    fa_c = make_fa(make_panel(), fac_shift=1, bins=3)
    fa_c.run()
    rd_c = fa_c.returns_dict[2]
    F_map = {s: [raw_fac(s, t) for t in range(15)] for s in SYMS}
    for label_col, top_flag in [("ret_3", True), ("ret_1", False)]:
        hs = hand_sleeve_compact(OPENS, F_map, list(DATES), 1, 3, 2, top_flag)
        d_all = max(abs(hs[i][1] - float(rd_c.iloc[i][label_col])) for i in range(len(hs)))
        lbl_match_first_12 = all(pd.Timestamp(rd_c.iloc[i]["trade_date"]) == hs[i][0] for i in range(len(hs) - 1))
        out[f"compact15_vs_AP_{label_col}"] = {
            "n_bars": len(hs), "max_abs_diff_all_rows_including_last": d_all,
            "first12_labels_equal_hs_dates": lbl_match_first_12,
            "last_row_AP_label": str(rd_c["trade_date"].iloc[-1]),
            "last_row_true_end_open_date": hs[-1][0].strftime("%Y-%m-%d"),
            "last_row_ret_AP": float(rd_c[label_col].iloc[-1]), "last_row_ret_hand": hs[-1][1],
        }
        assert d_all < 1e-12 and lbl_match_first_12

    # ---- B. 多配置完整对拍（returns_dict 所有 ret/net/cum/ls 列 + 手算调仓日 vs AP agg 非零换手日） ----
    cfgs = [
        ("fs1_bins3_zerofee", dict(fac_shift=1, bins=3), None, 0.0, 0.0),
        ("fsNone_bins3_zerofee", dict(fac_shift=None, bins=3), None, 0.0, 0.0),
        ("fs0_bins3_zerofee", dict(fac_shift=0, bins=3), None, 0.0, 0.0),
        ("fs2_bins3_zerofee", dict(fac_shift=2, bins=3), None, 0.0, 0.0),
        ("fs1_bins4_zerofee", dict(fac_shift=1, bins=4), None, 0.0, 0.0),
        ("fs1_bins3_withfee", dict(fac_shift=1, bins=3),
         {"fee_rate": (0.0003,), "slippage_rate": (0.0002,), "tax_rate": (0.001,), "tax_rate_direction": ("sell",)},
         0.0005, 0.0015),
    ]
    out["returns_dict_keys"] = list(fa_c.returns_dict.keys())
    out["ics_dict_keys"] = list(fa_c.ics_dict.keys())
    out["returns_dict_2_columns"] = list(rd_c.columns)
    out["ics_dict_1_columns_rank"] = list(fa_c.ics_dict[1].columns)
    out["returns_full_table_fs1_bins3"] = [
        {"label": (pd.Timestamp(r["trade_date"]).strftime("%Y-%m-%d") if pd.notna(r["trade_date"]) else "NaT"),
         "ret_1": float(r["ret_1"]), "ret_2": float(r["ret_2"]), "ret_3": float(r["ret_3"]),
         "ret_ls": float(r["ret_ls"]), "cum_ret_3": float(r["cum_ret_3"]), "cum_ret_net_3": float(r["cum_ret_net_3"])}
        for _, r in rd_c.iterrows()
    ]
    out["agg_dfs_2_columns"] = [str(c) for c in fa_c.agg_dfs_dict[2].columns]
    out["agg_dfs_2_turnover3"] = [
        {"date": pd.Timestamp(r["trade_date"]).strftime("%Y-%m-%d"), "turnover_3": (None if pd.isna(r.get("turnover_3")) else float(r["turnover_3"]))}
        for _, r in fa_c.agg_dfs_dict[2].iterrows()
    ]

    out["full_handcheck"] = {}
    for name, kw, ecfg, fb, fsell in cfgs:
        dfp = make_panel()
        fa = make_fa(dfp, **kw, extra_cfg=ecfg)
        fa.run()
        om, rm = maps_from_df(dfp, list(DATES))
        res_h, reb_h = hand_backtest(list(DATES), om, rm, kw["fac_shift"], kw["bins"], 2, fb, fsell, SYMS)
        cmp_r = compare_returns_dict(res_h, fa.returns_dict[2], kw["bins"])
        agg = fa.agg_dfs_dict[2]
        tcols = [c for c in agg.columns if str(c).startswith("turnover_")]
        ap_turn_dates = sorted(pd.Timestamp(r["trade_date"]).strftime("%Y-%m-%d") for _, r in agg.iterrows()
                               if sum(float(r[c]) for c in tcols if pd.notna(r[c])) > 1e-9)
        hand_reb_str = [x.strftime("%Y-%m-%d") for x in reb_h]
        out["full_handcheck"][name] = {
            **cmp_r, "hand_reb_dates": hand_reb_str, "ap_turnover_positive_dates": ap_turn_dates,
            "first_row_ret_3": float(fa.returns_dict[2]["ret_3"].iloc[0]),
            "first_label": str(fa.returns_dict[2]["trade_date"].iloc[0])[:10],
            "last_cum_ret_top": float(fa.returns_dict[2][f"cum_ret_{kw['bins']}"].iloc[-1]),
            "s_stats_ann_return_is_nan": bool(fa.s_stats_panel["Ann. Return"].isna().iloc[0]),
        }
        assert cmp_r["max_abs_diff"] < 1e-12 and cmp_r["label_mismatches_including_last_NaT"] == 0
        assert ap_turn_dates == hand_reb_str, (name, ap_turn_dates, hand_reb_str)

    # 同一 bar 窗口不同 fac_shift 的顶部腿收益差异（bins=4 -> q4 单票，信号日期一目了然）
    out["same_bar_window_top_leg_diff_bp"] = []
    rd_by_fs = {}
    for fs in (None, 1, 2):
        fa_x = make_fa(make_panel(), fac_shift=fs, bins=4)
        fa_x.run()
        rd_by_fs[str(fs)] = fa_x.returns_dict[2].set_index("trade_date")["ret_4"].to_dict()
    # 用紧凑手算在同一 bar u 对齐（AP 标签 u+1 之外最后一行 NaT）
    comp_by_fs = {fs: {d: r for d, r in hand_sleeve_compact(OPENS, F_map, list(DATES), fs, 4, 2, True)} for fs in (None, 1, 2)}
    for u in range(2, 13):
        lbl = DATES[u + 1]  # bar open[u] -> open[u+1] 的实现日期标签（对齐 fs=0/1/2 都有数据的公共区间）
        r1 = comp_by_fs[1][lbl]
        r0 = comp_by_fs[None][lbl]
        r2 = comp_by_fs[2].get(lbl)
        out["same_bar_window_top_leg_diff_bp"].append({
            "bar_open_to_open": f"{DATES[u].strftime('%m-%d')}->{DATES[u+1].strftime('%m-%d')}",
            "label_date": lbl.strftime("%Y-%m-%d"),
            "signal_close_fs0": DATES[u].strftime("%m-%d"), "signal_close_fs1": DATES[u - 1].strftime("%m-%d"),
            "signal_close_fs2": DATES[u - 2].strftime("%m-%d"),
            "top_ret_fs0": r0, "top_ret_fs1": r1, "top_ret_fs2": r2,
            "bp_fs1_minus_fs0_lookahead": (r1 - r0) * 1e4,
            "bp_fs1_vs_fs2_alt_signal": ((r1 - r2) * 1e4) if r2 is not None else None,
        })
    # 验证 compact 手算与 AP 对齐非 NaT 标签相等
    for fs in (None, 1):
        ap_d = rd_by_fs[str(fs)]
        ap_d = {pd.Timestamp(k): float(v) for k, v in ap_d.items() if pd.notna(k)}
        for lbl, rv in comp_by_fs[fs].items():
            if lbl in ap_d:
                assert abs(ap_d[lbl] - rv) < 1e-12

    # ---- C. 相位平移（面板起点后移 1 日 & 中间一日全因子 None） ----
    out["phase_tests"] = {}
    for fs in (None, 1, 2):
        for tag, dfp in [("full_15d", make_panel()), ("drop_day0", make_panel().iloc[4:].reset_index(drop=True))]:
            sub_dates = sorted(dfp.trade_date.unique())
            om, rm = maps_from_df(dfp, sub_dates)
            _, reb_h = hand_backtest(list(sub_dates), om, rm, fs, 3, 2, 0.0, 0.0, sorted(dfp.symbol.unique()))
            fa_p = make_fa(dfp, fac_shift=fs, bins=3)
            fa_p.run()
            agg = fa_p.agg_dfs_dict[2]
            tcols = [c for c in agg.columns if str(c).startswith("turnover_")]
            ap_turn = sorted(pd.Timestamp(r["trade_date"]).strftime("%Y-%m-%d") for _, r in agg.iterrows()
                             if sum(float(r[c]) for c in tcols if pd.notna(r[c])) > 1e-9)
            assert [x.strftime("%Y-%m-%d") for x in reb_h] == ap_turn
            out["phase_tests"][f"{tag}_fs{fs}"] = {
                "reb_dates": ap_turn,
                "returns_labels_first3_and_last": [str(x)[:10] if pd.notna(x) else "NaT" for x in list(fa_p.returns_dict[2]["trade_date"].head(3)) + [fa_p.returns_dict[2]["trade_date"].iloc[-1]]],
            }
    fa_mn = make_fa(make_panel(fac_override={(s, 5): None for s in SYMS}), fac_shift=1, bins=3)
    fa_mn.run()
    agg_mn = fa_mn.agg_dfs_dict[2]
    tcols = [c for c in agg_mn.columns if str(c).startswith("turnover_")]
    out["phase_tests"]["all_factor_None_on_day5_Jan12_fs1"] = {
        "ap_turnover_positive_dates": sorted(pd.Timestamp(r["trade_date"]).strftime("%Y-%m-%d") for _, r in agg_mn.iterrows()
                                             if sum(float(r[c]) for c in tcols if pd.notna(r[c])) > 1e-9),
        "returns_nonnull_labels": [str(x)[:10] for x in fa_mn.returns_dict[2]["trade_date"] if pd.notna(x)],
    }

    # ---- D. 缺失行 / open NULL / open=0 / fill_null(0.0) 稀释 / NaN 因子保留 ----
    miss_specs = [
        ("dilute_D_openNull_day7_q1", dict(open_override={("D", 7): None}), 3, "pd"),
        ("B_openNull_day7_alone_q2", dict(open_override={("B", 7): None}), 4, "pd"),
        ("B_openZero_day7_bins3", dict(open_override={("B", 7): 0.0}), 3, "pd"),
        ("B_row_missing_day7_bins3", dict(drop_rows={("B", 7)}), 3, "pd"),
        ("B_row_missing_day5_reb_bins3", dict(drop_rows={("B", 5)}), 3, "pd"),
        ("B_row_missing_day5_reb_bins4", dict(drop_rows={("B", 5)}), 4, "pd"),
        ("B_shiftedFactorNull_on_reb_u5_bins4", dict(fac_override={("B", 4): None}), 4, "pd"),
        ("two_nulls_empty_q1_bins3", dict(fac_override={("A", 4): None, ("B", 4): None}), 3, "pd"),
        ("polarsNaN_factor_on_row_u5_bins3", dict(), 3, "pl_direct_nan"),
    ]
    out["missing_and_fill0"] = {}
    for name, kw, bins, kind in miss_specs:
        dfp = make_panel(**kw)
        if kind == "pl_direct_nan":
            # 构造真正的 Polars IEEE NaN（pandas 输入会把 np.nan 转 null）
            dfp_pl = pl.from_pandas(make_panel()).with_columns(
                # fac_shift=1 会在 __init__ 用 t-1 行覆盖 f，因此把原始因子 t=4 置 NaN 使其落到调仓行 u=5
                pl.when((pl.col("symbol") == "B") & (pl.col("trade_date") == DATES[4])).then(pl.lit(float("nan"))).otherwise(pl.col("f")).alias("f")
            )
            fa = FactorAnalyzer(dfp_pl, "trade_date", "symbol", "open", "f",
                                research_cfg=dict(rebalance_periods=(2,), return_horizons=(1, 2, 3), bins=bins, fac_shift=1,
                                                  base_rate=(0.02,), fee_rate=(0.0,), slippage_rate=(0.0,), tax_rate=(0.0,), tax_rate_direction=("sell",), overnight="on"),
                                analysis_cfg={"rank_ic": True, "max_workers": 1})
            fa.run()
            rd_m = fa.returns_dict[2]
            mdf = None
            out["missing_and_fill0"][name] = {
                "returns_rows": len(rd_m), "nan_ret_3_count": int(rd_m["ret_3"].isna().sum()),
                "ret_3_rows_labels_Jan12_to_15": [(str(r["trade_date"])[:10] if pd.notna(r["trade_date"]) else "NaT", None if pd.isna(r["ret_3"]) else float(r["ret_3"])) for _, r in rd_m.iloc[4:8].iterrows()],
            }
            continue

        fa, mdf = capture_calc_period(make_fa(dfp, fac_shift=1, bins=bins), name)
        rd_m = fa.returns_dict[2]
        win_rows = []
        for _, r in mdf.sort_values(["trade_date", "g", "quantile", "symbol"]).iterrows():
            dt = pd.Timestamp(r["trade_date"])
            if DATES[5] <= dt <= DATES[7]:
                win_rows.append({"date": dt.strftime("%Y-%m-%d"), "g": int(r["g"]), "q": int(r["quantile"]), "sym": r["symbol"],
                                 "w": None if pd.isna(r["w"]) else round(float(r["w"]), 10),
                                 "r1": None if pd.isna(r["fut_ret_1"]) else round(float(r["fut_ret_1"]), 10)})
        rec = {
            "returns_rows": len(rd_m),
            "ret_1_nan_count": int(rd_m["ret_1"].isna().sum()),
            "ret_ls_nan_count": int(rd_m["ret_ls"].isna().sum()),
            "cum_ret_net_ls_nan_count": int(rd_m["cum_ret_net_ls"].isna().sum()),
            "rows_window_Jan12_to_14": win_rows,
            "returns_label_ret1_ret3": [(pd.Timestamp(r["trade_date"]).strftime("%Y-%m-%d") if pd.notna(r["trade_date"]) else "NaT",
                                         None if pd.isna(r["ret_1"]) else round(float(r["ret_1"]), 10),
                                         None if pd.isna(r["ret_3"]) else round(float(r["ret_3"]), 10))
                                        for _, r in rd_m.iterrows() if (pd.notna(r["trade_date"]) and DATES[6] <= pd.Timestamp(r["trade_date"]) <= DATES[9])],
        }
        out["missing_and_fill0"][name] = rec

    # 手算核对 fill_null(0.0) 稀释：D open 在 t=7(Jan14) 置 NULL -> label 2026-01-14 行 q1 收益 = w_C*r_C + w_D*0
    dil = out["missing_and_fill0"]["dilute_D_openNull_day7_q1"]
    q1_jan13 = [r for r in dil["rows_window_Jan12_to_14"] if r["date"] == "2026-01-13" and r["g"] == 2 and r["q"] == 1]
    # 实际 bar 为 open(Jan13)->open(Jan14)：label 2026-01-14 的 ret_1
    ap_ret1_lbl14 = [x[1] for x in dil["returns_label_ret1_ret3"] if x[0] == "2026-01-14"][0]
    w_map = {r["sym"]: r["w"] for r in q1_jan13}
    rC = OPENS["C"][7] / OPENS["C"][6] - 1.0
    hand_dil = w_map["C"] * rC + w_map["D"] * 0.0
    out["fill0_dilution_exact_check"] = {
        "weights_on_Jan13_row": w_map, "r_C": rC, "hand_wC_rC_plus_wD_0": hand_dil, "ap_ret_1_label_Jan14": ap_ret1_lbl14,
        "diff": abs(hand_dil - ap_ret1_lbl14), "renorm_C_only_ret": rC, "dilution_bp_vs_renorm_C": (hand_dil - rC) * 1e4,
    }
    assert abs(hand_dil - ap_ret1_lbl14) < 1e-9

    # ---- E. IC / RankIC 手算与 ic_stats_panel t 检验、IR ----
    out["ic_checks"] = {}
    ic_truth = {}
    for fs in (1, None):
        for ric in (True, False):
            fa_i = make_fa(make_panel(), fac_shift=fs, rank_ic=ric)
            fa_i.run()
            base_recs = fa_i.base_df.to_dicts()
            by_sym = {}
            for r in base_recs:
                by_sym.setdefault(r["symbol"], []).append(r)
            for s in by_sym:
                by_sym[s].sort(key=lambda r: r["trade_date"])
            colname = "rank_ic" if ric else "ic"
            key = f"fs{fs}_rankIC_{ric}"
            per_d = {}
            for d in (1, 2, 3, 4, 5):
                ap_ic = fa_i.ics_dict[d]
                ap_by_dt = {pd.Timestamp(r["trade_date"]): r[colname] for r in ap_ic.to_dict(orient="records")}
                h_by_dt = {}
                for t in range(15):
                    fvals = [by_sym[s][t]["f"] for s in SYMS]
                    rvals = [(OPENS[s][t + d] / OPENS[s][t] - 1.0) if t + d < 15 else None for s in SYMS]
                    if ric:
                        rf = pure_rank_avg(fvals)
                        rr = pure_rank_avg(rvals)
                        hic = pure_pearson(rf, rr) if (all(v is not None for v in rf) and all(v is not None for v in rr)) else None
                    else:
                        hic = pure_pearson(fvals, rvals)
                    h_by_dt[DATES[t]] = hic
                dmax = 0.0
                for dt, hv in h_by_dt.items():
                    av = ap_by_dt.get(dt)
                    av_v = None if (av is None or (isinstance(av, float) and math.isnan(av))) else float(av)
                    if hv is None or av_v is None:
                        assert hv is None and av_v is None, (key, d, dt, hv, av_v)
                    else:
                        dmax = max(dmax, abs(hv - av_v))
                vals = [v for v in h_by_dt.values() if v is not None]
                n = len(vals)
                mean_v = sum(vals) / n
                std_v = math.sqrt(sum((v - mean_v) ** 2 for v in vals) / (n - 1))
                t_v = mean_v / (std_v / math.sqrt(n))
                isprow = fa_i.ic_stats_panel[fa_i.ic_stats_panel["period"] == d].iloc[0]
                per_d[str(d)] = {
                    "ics_dict_rows": len(ap_ic), "nonnull_ic": n, "ic_max_abs_diff": dmax,
                    "mean_diff": abs(mean_v - float(isprow["Mean Rank IC" if ric else "Mean IC"])),
                    "std_diff": abs(std_v - float(isprow["Std"])),
                    "t_stat_hand_vs_ap_diff": abs(t_v - float(isprow["t-stat"])),
                    "IR_hand_vs_ap_diff": abs((mean_v / std_v) - float(isprow["IR"])),
                    "p_value_ap": float(isprow["p-Value"]),
                }
                assert dmax < 1e-12 and per_d[str(d)]["t_stat_hand_vs_ap_diff"] < 1e-10
            out["ic_checks"][key] = per_d
    out["ic_stats_panel_columns"] = list(fa_i.ic_stats_panel.columns)

    # IC timing truth table at label 2026-01-06 (d=1)
    from scipy.stats import spearmanr
    for pcol in ("open", "close"):
        for fs in (None, 1):
            fa_t = make_fa(make_panel(), fac_shift=fs, price_col=pcol)
            fa_t.run()
            lbl = DATES[1]
            ap_r = float(fa_t.ics_dict[1][fa_t.ics_dict[1]["trade_date"] == lbl].iloc[0]["rank_ic"])
            fv, rv = [], []
            for si, s in enumerate(SYMS):
                ft = (1 - fs) if fs else 1
                fv.append(raw_fac(s, ft))
                p_arr = OPENS[s] if pcol == "open" else [o + INTRADAY[s][(t + si) % 4] for t, o in enumerate(OPENS[s])]
                rv.append(p_arr[2] / p_arr[1] - 1.0)
            hv = float(spearmanr(fv, rv).statistic)
            ic_truth[f"price={pcol}_fac_shift={fs}_ics_label={lbl.strftime('%Y-%m-%d')}"] = {
                "ap_rank_ic_d1": ap_r, "hand_rank_ic": hv, "diff": abs(ap_r - hv),
                "factor_close_date": str(DATES[1 - fs if fs else 1].strftime("%Y-%m-%d")),
                "return_window": f"{pcol}({DATES[1].strftime('%m-%d')}) -> {pcol}({DATES[2].strftime('%m-%d')})",
            }
            assert abs(ap_r - hv) < 1e-12
    out["ic_timing_truth_table_label_Jan06"] = ic_truth

    # self.days / annualization fields & external NaT label fix
    out["annualization_meta"] = {
        "self_days": fa_c.days, "self_td_seconds": fa_c.td.total_seconds(), "self_freq": fa_c.freq,
        "l_stats_panel_columns": list(fa_c.l_stats_panel.columns),
    }

    out_dir = os.environ.get("PROBE_OUT", "probe_results")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "probe_2_t2_open_handcheck.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=False, default=str)
    print(json.dumps({k: out[k] for k in ("compact15_vs_AP_ret_3", "compact15_vs_AP_ret_1", "fill0_dilution_exact_check", "phase_tests", "ic_timing_truth_table_label_Jan06")}, indent=2, ensure_ascii=False, default=str))
    print("\n[probe_2] ALL ASSERTIONS PASSED ->", path)


if __name__ == "__main__":
    main()
