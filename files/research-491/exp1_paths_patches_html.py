"""Exp 1 (#491): Path (a) run() vs Path (b) serial; F1-F4/E1/E2 outside run(); HTML show/write."""

from __future__ import annotations

import json
import os
import tempfile
import time
import webbrowser
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl
import plotly.io as pio
from scipy import stats as sps

from alphapurify.FactorAnalyzer import FactorAnalyzer, _load_worker_df
# Safety: never allow any accidental real browser popup during tests
pio.renderers.default = "json"

from bridge_491 import (
    STAT_ATTR_NAMES,
    make_factor_analyzer,
    write_four_sheets,
    make_index_html,
    assemble_stats_dict_from_serial,
    block_plotly_show,
)

OUT = Path(os.environ.get("R491_OUT", "/tmp/research491_out")) / "exp1"
OUT.mkdir(parents=True, exist_ok=True)
results = {}


def synthetic_clean_panel(n_stocks=30, n_days=120, seed=7):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2025-01-02", periods=n_days)
    rows = []
    latent = rng.normal(size=(n_stocks, n_days))
    for i in range(n_stocks):
        sym = f"S{i:03d}"
        p_open = 10.0 + i * 0.1
        for t in range(n_days):
            # factor predicts next open return mildly
            f = latent[i, t] + 0.05 * i
            p_close = p_open * (1 + 0.02 * np.tanh(f))
            rows.append({
                "symbol": sym,
                "trade_date": dates[t],
                "open": round(p_open, 6),
                "close": round(p_close, 6),
                "vwap": round((p_open + p_close) / 2, 6),
                "factor": float(f),
            })
            # next open has signal component
            p_open = p_close * (1 + 0.015 * latent[i, t] + 0.004 * rng.normal())
    return pl.from_pandas(pd.DataFrame(rows))


panel = synthetic_clean_panel()
# Plant factor anomalies: day 40 two stocks NaN, two null; day 41 ALL stocks null (cross-section empty)
p_mod = panel.clone()
dates_sorted = sorted(p_mod["trade_date"].unique().to_list())
d40, d41 = dates_sorted[40], dates_sorted[41]
syms = sorted(p_mod["symbol"].unique().to_list())
p_mod = p_mod.with_columns(
    pl.when(pl.col("trade_date") == d40)
    .then(
        pl.when(pl.col("symbol").is_in(syms[:2]))
        .then(pl.lit(float("nan")))
        .when(pl.col("symbol").is_in(syms[2:4]))
        .then(pl.lit(None, dtype=pl.Float64))
        .otherwise(pl.col("factor"))
    )
    .when(pl.col("trade_date") == d41)
    .then(pl.lit(None, dtype=pl.Float64))
    .otherwise(pl.col("factor"))
    .alias("factor")
)

rcfg_common = {
    "rebalance_periods": (2, 5),
    "return_horizons": (1, 5),
    "bins": 5,
    "fac_shift": 1,
    "base_rate": 0.0,
    "fee_rate": 0.0003,
    "slippage_rate": 0.001,
    "tax_rate": 0.0005,
    "tax_rate_direction": "sell",
}

# ---------- Path (a): run() with max_workers=1 ----------
fa_a = make_factor_analyzer(
    p_mod, research_cfg=rcfg_common, analysis_cfg={"rank_ic": True, "max_workers": 1}
)
t0 = time.perf_counter()
ret = fa_a.run()
t_run = time.perf_counter() - t0
assert ret is None

summary_a = {}
for name in STAT_ATTR_NAMES:
    obj = getattr(fa_a, name)
    info = {"type": type(obj).__name__}
    if isinstance(obj, dict):
        info["keys"] = list(obj.keys())
        info["value_types"] = {str(k): type(v).__name__ for k, v in obj.items()}
        first = next(iter(obj.values())) if obj else None
        if isinstance(first, pd.DataFrame):
            info["first_shape"] = list(first.shape)
            info["first_cols"] = list(first.columns)
    elif isinstance(obj, pd.DataFrame):
        info["shape"] = list(obj.shape)
        info["cols"] = list(obj.columns)
    summary_a[name] = info
results["path_a"] = {"wall_sec": t_run, "run_return": None, "attrs": summary_a}

# Inspect specific details of returns_dict, ics_dict, agg_dfs_dict
rd = fa_a.returns_dict[2]
ic5 = fa_a.ics_dict[5]
agg2 = fa_a.agg_dfs_dict[2]
base_dates = sorted(fa_a.base_df["trade_date"].unique().to_list())
results["path_a"]["returns_dict_2"] = {
    "cols": list(rd.columns),
    "min_date": str(rd["trade_date"].min()),
    "max_date": str(rd["trade_date"].max()),
    "last_base_date": str(base_dates[-1]),
    "n_null_dates": int(rd["trade_date"].isna().sum()),
    "n_rows": len(rd),
}
results["path_a"]["ics_dict_5"] = {
    "cols": list(ic5.columns),
    "n_rows": len(ic5),
    "n_null_ic": int(ic5["rank_ic"].isna().sum()),
    "min_date": str(ic5["trade_date"].min()),
    "max_date": str(ic5["trade_date"].max()),
    "null_ic_dates": [str(x) for x in ic5.loc[ic5["rank_ic"].isna(), "trade_date"].tolist()],
}
results["path_a"]["agg_dfs_dict_2"] = {
    "cols": list(agg2.columns),
    "n_rows": len(agg2),
    "min_date": str(agg2["trade_date"].min()),
    "max_date": str(agg2["trade_date"].max()),
    "is_1_bar_earlier_max_than_returns": str(agg2["trade_date"].max()) < str(rd["trade_date"].max()),
}
results["path_a"]["base_df_cols"] = list(fa_a.base_df.columns)

# Direct single-method returns (polars vs pandas, tuple lengths)
fa_direct_check = make_factor_analyzer(
    p_mod, research_cfg=rcfg_common, analysis_cfg={"max_workers": 1}
)
with tempfile.TemporaryDirectory() as td:
    arrow_p = str(Path(td) / "b.arrow")
    t_arrow = fa_direct_check.base_df.to_arrow()
    import pyarrow as pa
    with pa.OSFile(arrow_p, "wb") as sink:
        w = pa.RecordBatchFileWriter(sink, t_arrow.schema)
        w.write_table(t_arrow)
        w.close()
    p_tup = fa_direct_check.calc_stats_for_period((2, arrow_p))
    h_tup = fa_direct_check.calc_stats_for_horizon((5, arrow_p))
results["direct_call_types"] = {
    "period_tuple_len": len(p_tup),
    "period_elem_types": [type(x).__name__ for x in p_tup],
    "horizon_tuple_len": len(h_tup),
    "horizon_elem_types": [type(x).__name__ for x in h_tup],
    "horizon_df_polars_cols": list(h_tup[1].columns),
}

# ---------- Path (b1): run_stats_parallel(max_workers=1) ----------
fa_b1 = make_factor_analyzer(
    p_mod, research_cfg=rcfg_common, analysis_cfg={"max_workers": 1}
)
t0 = time.perf_counter()
tup_b1 = fa_b1.run_stats_parallel()
results["path_b1_run_stats_parallel"] = {
    "wall_sec": time.perf_counter() - t0,
    "tuple_len": len(tup_b1),
}

# ---------- Path (b2): explicit serial calls bypassing run() and run_stats_parallel ----------
fa_b2 = make_factor_analyzer(
    p_mod, research_cfg=rcfg_common, analysis_cfg={"max_workers": 1}
)
t0 = time.perf_counter()
d_serial, breakdown = assemble_stats_dict_from_serial(
    fa_b2, rcfg_common["rebalance_periods"], rcfg_common["return_horizons"]
)
t_serial_total = time.perf_counter() - t0
for k, v in d_serial.items():
    setattr(fa_b2, k, v)

diff_report = {}
for name in STAT_ATTR_NAMES:
    a_obj = getattr(fa_a, name)
    b_obj = getattr(fa_b2, name)
    if isinstance(a_obj, dict):
        same_keys = set(a_obj.keys()) == set(b_obj.keys())
        max_diff = 0.0
        shape_ok = True
        col_order_identical = True
        for k in a_obj:
            va, vb = a_obj[k], b_obj[k]
            if isinstance(va, pd.DataFrame):
                shape_ok &= va.shape == vb.shape and set(va.columns) == set(vb.columns)
                col_order_identical &= list(va.columns) == list(vb.columns)
                vb = vb[va.columns]
                for c in va.select_dtypes(include=[np.number]).columns:
                    if c in vb.columns:
                        arr_a = va[c].to_numpy(dtype=float)
                        arr_b = vb[c].to_numpy(dtype=float)
                        diff = np.nanmax(np.abs(arr_a - arr_b)) if len(arr_a) else 0.0
                        max_diff = max(max_diff, float(0 if np.isnan(diff) else diff))
            elif isinstance(va, (int, float, np.floating)):
                max_diff = max(max_diff, abs(float(va) - float(vb)))
        diff_report[name] = {"same_keys": same_keys, "shape_and_colset_ok": shape_ok, "col_order_identical": col_order_identical, "max_abs_diff_after_col_reindex": max_diff}
    elif isinstance(a_obj, pd.DataFrame):
        max_diff = 0.0
        for c in a_obj.select_dtypes(include=[np.number]).columns:
            arr_a = a_obj[c].to_numpy(dtype=float)
            arr_b = b_obj[c].to_numpy(dtype=float)
            diff = np.nanmax(np.abs(arr_a - arr_b)) if len(arr_a) else 0.0
            max_diff = max(max_diff, float(0 if np.isnan(diff) else diff))
        same_period_col = a_obj["period"].tolist() == b_obj["period"].tolist() if "period" in a_obj else True
        diff_report[name] = {
            "shape_ok": a_obj.shape == b_obj.shape,
            "period_col_same": same_period_col,
            "max_abs_diff": max_diff,
        }
results["path_b_serial_vs_a"] = {
    "wall_sec_serial_total": t_serial_total,
    "breakdown": breakdown,
    "comparison": diff_report,
}

# Directly verify E2: calc_stats_for_horizons equals per-h calc_stats_for_horizon manual loop
fa_e2 = make_factor_analyzer(
    p_mod, research_cfg={"rebalance_periods": (), "return_horizons": (1, 5)}, analysis_cfg={"max_workers": 1}
)
res_e2_batch = fa_e2.calc_stats_for_horizons(horizons=[1, 5])
with tempfile.TemporaryDirectory() as td:
    import pyarrow as pa
    arrow_p = str(Path(td) / "b.arrow")
    t_arrow = fa_e2.base_df.to_arrow()
    with pa.OSFile(arrow_p, "wb") as sink:
        w = pa.RecordBatchFileWriter(sink, t_arrow.schema)
        w.write_table(t_arrow)
        w.close()
    res_manual = {h: fa_e2.calc_stats_for_horizon((h, arrow_p)) for h in (1, 5)}

e2_eq = {}
for h in (1, 5):
    e2_eq[str(h)] = {
        "df_max_diff": float(
            np.nanmax(np.abs(res_e2_batch[h][1]["rank_ic"].to_numpy() - res_manual[h][1]["rank_ic"].to_numpy()))
        ),
        "mean_ic_eq": res_e2_batch[h][2] == res_manual[h][2],
        "stats_dict_eq": all(
            (np.isnan(res_e2_batch[h][3][k]) and np.isnan(res_manual[h][3][k])) or res_e2_batch[h][3][k] == res_manual[h][3][k]
            for k in res_e2_batch[h][3]
        ),
    }
results["E2_outside_run_with_empty_periods"] = {
    "horizons_keys": list(res_e2_batch.keys()),
    "equal_to_manual_loop": e2_eq,
    "empty_horizons_returns": fa_e2.calc_stats_for_horizons(horizons=[]),
}
# E2 does not call run(): check 19 attrs not populated
results["E2_no_run_attrs_populated"] = all(not hasattr(fa_e2, n) for n in STAT_ATTR_NAMES)

# E1 with fac_shift=0: plant NaN/null on day 40 and ALL-null on day 41, price index must stay on rows
p_e1_0 = panel.clone()
p_e1_0 = p_e1_0.with_columns(
    pl.when(pl.col("trade_date") == d40)
    .then(
        pl.when(pl.col("symbol").is_in(syms[:2]))
        .then(pl.lit(float("nan")))
        .when(pl.col("symbol").is_in(syms[2:4]))
        .then(pl.lit(None, dtype=pl.Float64))
        .otherwise(pl.col("factor"))
    )
    .when(pl.col("trade_date") == d41)
    .then(pl.lit(None, dtype=pl.Float64))
    .otherwise(pl.col("factor"))
    .alias("factor")
)
fa_e1_0 = make_factor_analyzer(
    p_e1_0, research_cfg={**rcfg_common, "fac_shift": 0, "rebalance_periods": (1,)},
    analysis_cfg={"rank_ic": True, "max_workers": 1},
)
res_e1_0 = fa_e1_0.calc_stats_for_horizons([1, 5])
ic1_e1 = res_e1_0[1][1].to_pandas()
day40_row = ic1_e1[ic1_e1["trade_date"] == d40]
day41_row = ic1_e1[ic1_e1["trade_date"] == d41]
# Hand Spearman at d40 over surviving 26 stocks: factor on d40 vs price[d41]/price[d40]-1
# (note stocks with NaN on d40 still have valid price_fut on d39 — verify d39 IC too)
f40 = p_e1_0.filter(pl.col("trade_date") == d40).sort("symbol")
f41_next = p_e1_0.filter(pl.col("trade_date") == dates_sorted[41]).sort("symbol")
pairs = []
for r in f40.to_dicts():
    nxt = [x for x in f41_next.to_dicts() if x["symbol"] == r["symbol"]][0]
    fv = r["factor"]
    if fv is None or (isinstance(fv, float) and np.isnan(fv)):
        continue
    pairs.append((fv, nxt["open"] / r["open"] - 1))
hand_ic40 = sps.spearmanr([x[0] for x in pairs], [x[1] for x in pairs]).statistic
d39 = dates_sorted[39]
day39_ap = float(ic1_e1.loc[ic1_e1["trade_date"] == d39, "rank_ic"].iloc[0])
# Hand d39 IC: all 30 stocks have factor on d39 and price on d40 (d40 price unaffected by factor NaN on d40)
f39 = p_e1_0.filter(pl.col("trade_date") == d39).sort("symbol")
pairs39 = [(r["factor"], f40.to_dicts()[i]["open"] / r["open"] - 1) for i, r in enumerate(f39.to_dicts())]
hand_ic39 = sps.spearmanr([x[0] for x in pairs39], [x[1] for x in pairs39]).statistic

# Also inspect direct horizon df before .to_pandas() to count polars null vs NaN
with tempfile.TemporaryDirectory() as td:
    import pyarrow as pa
    arrow_p = str(Path(td) / "b.arrow")
    t_arrow = fa_e2.base_df.to_arrow()
    with pa.OSFile(arrow_p, "wb") as sink:
        w = pa.RecordBatchFileWriter(sink, t_arrow.schema)
        w.write_table(t_arrow)
        w.close()
    _, ic_polars_df, *_ = fa_e2.calc_stats_for_horizon((5, arrow_p))
results["E1_ic_details"] = {
    "fac_shift0_day40_valid_pairs": len(pairs),
    "day40_hand_spearman": float(hand_ic40),
    "day40_ap_ic_in_horizons": float(day40_row["rank_ic"].iloc[0]) if len(day40_row) else None,
    "day40_abs_diff": abs(float(hand_ic40) - float(day40_row["rank_ic"].iloc[0])),
    "day39_ap_ic": day39_ap, "day39_hand_ic": float(hand_ic39), "day39_abs_diff": abs(day39_ap - float(hand_ic39)),
    "day41_all_factor_null_present_in_ics_dict_rows": len(day41_row),
    "horizon5_direct_polars_height": ic_polars_df.height,
    "horizon5_direct_polars_null_rank_ic": ic_polars_df["rank_ic"].null_count(),
    "horizon5_direct_polars_nan_rank_ic": int(ic_polars_df["rank_ic"].is_nan().fill_null(False).sum()),
    "polars_version": pl.__version__,
    "pl_corr_null_semantics_note": "In polars 1.35.2 pl.corr returns float NaN (not null) for <2 pairs or constant series; .drop_nans() drops those dates entirely, so ics_dict dates are compacted non-null subset.",
}

# F1: tuple/list unpack for fee/base_rate/tax/tax_direction and string safety
fa_f1 = make_factor_analyzer(
    p_mod,
    research_cfg={
        **rcfg_common,
        "base_rate": (0.012,),
        "fee_rate": [0.0002],
        "slippage_rate": (0.0005, 0.001),
        "tax_rate": (0.001,),
        "tax_rate_direction": ("sell",),
    },
)
fa_f1_scalar = make_factor_analyzer(
    p_mod,
    research_cfg={
        **rcfg_common,
        "base_rate": 0.012,
        "fee_rate": 0.0002,
        "slippage_rate": 0.0005,
        "tax_rate": 0.001,
        "tax_rate_direction": "sell",
    },
)
fa_f1.run()
fa_f1_scalar.run()
results["F1_unpack"] = {
    "attrs": [fa_f1.base_rate, fa_f1.fee_rate, fa_f1.slippage_rate, fa_f1.tax_rate, fa_f1.tax_rate_direction],
    "scalar_string_survives_default_tax_dir": type(fa_f1_scalar.tax_rate_direction).__name__,
    "sharpe_equal_to_scalar_config": float(np.max(np.abs(fa_f1.ls_stats_panel["Ann. Sharpe"] - fa_f1_scalar.ls_stats_panel["Ann. Sharpe"]))),
}

# F4 negative control via raw polars rank without F4 filter: where does NaN rank go?
nan_df = pl.DataFrame({"f": [1.0, 2.0, float("nan"), None, 5.0]})
rank_no_f4 = nan_df.select(pl.col("f").rank("average"), pl.col("f").is_nan().alias("is_nan")).to_dicts()
# With F4 inside direct calc_stats_for_period on a tiny deterministic 5-stock panel:
tiny_rows = []
tdates = pd.bdate_range("2025-03-03", periods=12)
for si, sym in enumerate(["A", "B", "C", "D", "E"]):
    for di, dt in enumerate(tdates):
        # factor: A highest except A has NaN on day 1 -> F4 must exclude A from day 1 quantiles
        fv = float(10 + si)
        if sym == "A" and di in (1, 2):
            fv = float("nan")
        if sym == "B" and di == 2:
            fv = None
        tiny_rows.append({"symbol": sym, "trade_date": dt, "open": 10.0 + 0.1 * di + si, "factor": fv})
tiny_panel = pl.from_pandas(pd.DataFrame(tiny_rows))
# Run with NaN vs run with NaN replaced by extreme -1e9 (both should exclude A from top bin on day 1, but F4 excludes it from denominator n_stocks)
fa_nan = make_factor_analyzer(
    tiny_panel, research_cfg={"rebalance_periods": (1,), "return_horizons": (1,), "bins": 3, "fac_shift": 0},
    analysis_cfg={"max_workers": 1},
)
with tempfile.TemporaryDirectory() as td:
    import pyarrow as pa
    arrow_p = str(Path(td) / "b.arrow")
    t_arrow = fa_nan.base_df.to_arrow()
    with pa.OSFile(arrow_p, "wb") as sink:
        w = pa.RecordBatchFileWriter(sink, t_arrow.schema)
        w.write_table(t_arrow)
        w.close()
    ls_polars_nan = fa_nan.calc_stats_for_period((1, arrow_p))[2]
results["F4_details"] = {
    "polars_rank_average_without_F4": rank_no_f4,
    "ls_cols_from_direct_call": list(ls_polars_nan.columns),
    "has_price_fut_or_quantile_col": any(c in ls_polars_nan.columns for c in ("price_fut", "quantile", "w", "fut_ret_1")),
}

# F2: construct short leg cum_nv <= 0 by a 10x jump in Q1 stock
f2_rows = []
for si, sym in enumerate([f"S{i}" for i in range(10)]):
    for di, dt in enumerate(pd.bdate_range("2025-01-01", periods=30)):
        mult = 1.0
        if sym == "S0" and di == 3:
            mult = 20.0  # S0 price jumps 20x -> short leg loses >100% -> 1+ret_s_1 < 0
        base_p = 10.0 * mult * (1.0 + 0.001 * di * (si + 1))
        f2_rows.append({"symbol": sym, "trade_date": dt, "open": base_p, "factor": float(si)})
fa_f2 = make_factor_analyzer(
    pl.from_pandas(pd.DataFrame(f2_rows)),
    research_cfg={"rebalance_periods": (1,), "return_horizons": (1,), "bins": 3, "fac_shift": 0},
)
fa_f2.run()
results["F2_guard"] = {
    "s_stats_ann_return": float(fa_f2.s_stats_panel["Ann. Return"].iloc[0]),
    "s_stats_is_nan_or_float": type(fa_f2.s_stats_panel["Ann. Return"].iloc[0]).__name__,
    "no_complex": not isinstance(fa_f2.s_stats_panel["Ann. Return"].iloc[0], complex),
    "l_pl_when_no_loss": float(fa_f2.l_stats_panel["P/L"].iloc[0]) if fa_f2.l_stats_panel["P/L"].iloc[0] is not None else None,
}

# ---------- HTML: fig.show() behavior & 100% blocking ----------
fa_h = make_factor_analyzer(
    p_mod, research_cfg=rcfg_common, analysis_cfg={"rank_ic": True, "max_workers": 1, "group_by": {s: ("IndA" if int(s[1:]) % 2 == 0 else "IndB") for s in syms}}
)
fa_h.run()

# 1) Without patching pio.show: wrap BaseFigure.show (no-op return) to prove fig.show() itself is called
import plotly.basedatatypes as pbd
orig_base_fig_show = pbd.BaseFigure.show
fig_show_calls = {"n": 0}
def _counting_noop_show(self, *args, **kwargs):
    fig_show_calls["n"] += 1
    return None
pbd.BaseFigure.show = _counting_noop_show
try:
    fig_unpatched = fa_h.create_single_fac_ic_sheet(staticPlot=False, return_fig=True)
finally:
    pbd.BaseFigure.show = orig_base_fig_show
results["html_unpatched_return_fig_true"] = {
    "BaseFigure_show_calls": fig_show_calls["n"],
    "returned_fig": type(fig_unpatched).__name__,
    "proof_note": "With pio.show left untouched and only BaseFigure.show replaced by no-op counter, fig.show() is invoked once per sheet even when return_fig=True.",
}

# 2) With block_plotly_show: all 4 sheets return Figure, show intercepted 4 times, zero webbrowser calls
wb_calls2 = {"n": 0}
orig_wb_open = webbrowser.open
def _fake_wb_open2(url, new=0, autoraise=True):
    wb_calls2["n"] += 1
    return True
webbrowser.open = _fake_wb_open2
try:
    sheets_inline, n_shows_inline = write_four_sheets(fa_h, OUT / "html_inline", include_plotlyjs="inline")
finally:
    webbrowser.open = orig_wb_open

# Also test inline WITHOUT group_by for clean size comparison
fa_plain = make_factor_analyzer(p_mod, research_cfg=rcfg_common, analysis_cfg={"max_workers": 1})
fa_plain.run()
sheets_plain_inline, shows_plain = write_four_sheets(fa_plain, OUT / "html_plain_inline", include_plotlyjs="inline")
sheets_plain_cdn, shows_cdn = write_four_sheets(fa_plain, OUT / "html_plain_cdn", include_plotlyjs="cdn")
sheets_plain_dir, shows_dir = write_four_sheets(fa_plain, OUT / "html_plain_dir", include_plotlyjs="directory")

# Inspect self-containment markers of inline HTML
ic_html_text = Path(sheets_plain_inline[0]["path"]).read_text(encoding="utf-8")
import re
script_srcs = re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', ic_html_text)
has_newplot = "Plotly.newPlot(" in ic_html_text or "Plotly.react(" in ic_html_text

# Directory-mode script tags and shared plotly.min.js
dir_dir = Path(sheets_plain_dir[0]["path"]).parent
dir_script_srcs = []
for s in sheets_plain_dir:
    txt = Path(s["path"]).read_text(encoding="utf-8")
    dir_script_srcs.extend(re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', txt))
dir_extra_files = sorted(str(p.relative_to(dir_dir)) for p in dir_dir.rglob("*") if p.is_file() and p.name != "index.html")

idx_path, idx_bytes = make_index_html(OUT / "html_plain_inline", titles=["IC", "LS", "Long", "Short"])

# create_single_fac_full_sheet returns None and fires 4 shows
with block_plotly_show() as full_show_state:
    full_ret = fa_plain.create_single_fac_full_sheet(staticPlot=False, return_fig=True)

results["html"] = {
    "four_sheets_with_group_by": {
        "intercepted_show_calls": n_shows_inline,
        "webbrowser_calls": wb_calls2["n"],
        "files": sheets_inline,
    },
    "plain_four_sheets": {
        "inline": sheets_plain_inline,
        "inline_total_bytes": sum(r["bytes"] for r in sheets_plain_inline),
        "cdn": sheets_plain_cdn,
        "cdn_total_bytes": sum(r["bytes"] for r in sheets_plain_cdn),
        "directory_mode": sheets_plain_dir,
        "directory_mode_html_total_bytes": sum(r["bytes"] for r in sheets_plain_dir),
        "directory_mode_total_dir_bytes_including_plotly_js": sum(p.stat().st_size for p in dir_dir.rglob("*") if p.is_file()),
    },
    "inline_self_contained": {
        "script_srcs": script_srcs,
        "has_external_script_tag": len(script_srcs) > 0,
        "has_inline_plotly_call": has_newplot,
        "html_mb": round(sheets_plain_inline[0]["bytes"] / 1e6, 3),
    },
    "directory_mode_script_srcs": sorted(set(dir_script_srcs)),
    "directory_mode_files": dir_extra_files,
    "index_html_bytes": idx_bytes,
    "full_sheet_returns": str(type(full_ret)),
    "full_sheet_intercepted_shows": full_show_state["calls"],
}

# Monthly panels with agg_freq="1mo" vs default (freq inferred "20d")
fa_mo = make_factor_analyzer(p_mod, research_cfg=rcfg_common, analysis_cfg={"max_workers": 1, "agg_freq": "1mo"})
fa_mo.run()
with block_plotly_show() as s_mo:
    fig_mo = fa_mo.create_single_fac_ic_sheet(return_fig=True)
results["monthly_panels"] = {
    "default_freq_attr": fa_plain.freq,
    "default_ic_monthly_panel_shape": list(fa_plain.ic_monthly_panel.shape),
    "default_ic_monthly_index_type": [type(x).__name__ for x in fa_plain.ic_monthly_panel.index[:3]],
    "agg_freq_1mo_freq_attr": fa_mo.freq,
    "agg_freq_1mo_ls_monthly_panel_shape": list(fa_mo.ls_monthly_panel.shape),
    "agg_freq_1mo_ic_monthly_panel_shape": list(fa_mo.ic_monthly_panel.shape),
    "agg_freq_1mo_ic_sheet_ok": fig_mo is not None,
}

# agg_freq=None when freq is neither 1y/None/20d: test agg_freq falsy with custom self.freq forced to "5d"
fa_5d = make_factor_analyzer(p_mod, research_cfg=rcfg_common, analysis_cfg={"max_workers": 1})
fa_5d.freq = "5d"
err_5d = None
try:
    fa_5d.run_stats_parallel()
except Exception as e:
    err_5d = f"{type(e).__name__}: {e}"
results["freq_5d_agg_freq_None_error"] = err_5d

(OUT / "exp1_results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
print(json.dumps(results, indent=2, ensure_ascii=False, default=str)[:18000])
print("\nWrote", OUT / "exp1_results.json")
