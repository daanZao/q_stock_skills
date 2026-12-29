"""Default config candidates, freq inference traps, rank_ic switch, and degenerate factor behavior.

AP @200da84. Zero upstream, zero PG. Output: /tmp/research491_out/exp3/exp3_results.json
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

from bridge_491 import make_factor_analyzer, write_base_df_arrow, write_four_sheets, block_plotly_show

OUT = Path("/tmp/research491_out/exp3")
OUT.mkdir(parents=True, exist_ok=True)


def safe_run(label, fn):
    try:
        v = fn()
        return {"ok": True, "value": v}
    except Exception as e:
        return {"ok": False, "error_type": type(e).__name__, "error_msg": str(e)[:400]}


def make_daily(n_syms=30, n_days=120, seed=7, symbol_first="S00"):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2025-01-02", periods=n_days)
    rows = []
    for i in range(n_syms):
        s = f"S{i:02d}"
        p = 10.0 * np.exp(np.cumsum(rng.normal(0.0003, 0.015, size=n_days)))
        f = rng.normal(size=n_days)
        for t, d in enumerate(dates):
            rows.append({"symbol": s, "trade_date": d, "open": p[t] * 1.001, "close": p[t], "factor": f[t]})
    return pl.DataFrame(rows).with_columns(pl.col("trade_date").cast(pl.Datetime))


def main():
    out = {}
    panel = make_daily(30, 120)
    dates = sorted(panel["trade_date"].unique().to_list())

    # 1. freq kwarg in __init__
    out["init_freq_kwarg_typeerror"] = safe_run(
        "init freq",
        lambda: type(make_factor_analyzer(panel, research_cfg={})).__name__,
    )
    from alphapurify.FactorAnalyzer import FactorAnalyzer
    out["init_freq_kwarg_exact"] = safe_run(
        "init freq exact",
        lambda: FactorAnalyzer(panel, "trade_date", "symbol", "open", "factor", {"freq": "1d"}) and "no error",
    )

    # 2. First symbol first two bars 7 calendar days apart on a daily dataset
    # Remove S00 rows for t in 1..4 (keep t=0 Jan 2 and t=5 Jan 9 -> 7 calendar days apart)
    bad_first = panel.filter(
        ~((pl.col("symbol") == "S00") & (pl.col("trade_date").is_in(dates[1:5])))
    )
    fa_bad = make_factor_analyzer(bad_first, research_cfg={"rebalance_periods": (2, 5), "return_horizons": (1, 5, 10), "fac_shift": 1}, analysis_cfg={"max_workers": 1})
    fa_bad_run = safe_run("run on td=7d", lambda: (fa_bad.run(), "run returned")[1])
    # fresh instance for run_stats_parallel
    fa_bad2 = make_factor_analyzer(bad_first, research_cfg={"rebalance_periods": (2, 5), "return_horizons": (1, 5, 10), "fac_shift": 1}, analysis_cfg={"max_workers": 1})
    rsp = safe_run("run_stats_parallel td=7d", lambda: len(fa_bad2.run_stats_parallel()))

    # serial direct calls on td=7d instance
    apath = str(OUT / "bad_first_base.arrow")
    write_base_df_arrow(fa_bad.base_df, "trade_date", apath)
    hor_res = safe_run("calc_stats_for_horizons on freq=1y", lambda: {
        str(h): {"tuple5_type": type(v[5]).__name__, "df_height": v[1].height} for h, v in fa_bad.calc_stats_for_horizons((1, 5)).items()
    })
    per_res = safe_run("calc_stats_for_period on freq=1y", lambda: {
        "tuple_len": len(fa_bad.calc_stats_for_period((2, apath))),
        "monthly_ret_ls_height": fa_bad.calc_stats_for_period((2, apath))[4].height,
    })

    # Can serial direct calls + manual assembly + HTML work for freq=1y? Test via agg_freq="1mo" too.
    fa_bad_agg = make_factor_analyzer(bad_first, research_cfg={"rebalance_periods": (2, 5), "return_horizons": (1, 5, 10), "fac_shift": 1}, analysis_cfg={"max_workers": 1, "agg_freq": "1mo"})
    agg_run = safe_run("run with agg_freq=1mo on bad_first", lambda: (fa_bad_agg.run(), "ok")[1])
    agg_html_dir = OUT / "agg_1mo_html"
    agg_html_dir.mkdir(exist_ok=True)
    agg_html = safe_run("4 html with agg_freq=1mo", lambda: [(x["method"], x["bytes"]) for x in write_four_sheets(fa_bad_agg, agg_html_dir, include_plotlyjs="directory")[0]])

    # What about agg_freq="1w"?
    fa_w = make_factor_analyzer(panel, research_cfg={"rebalance_periods": (2, 5), "return_horizons": (1, 5), "fac_shift": 1}, analysis_cfg={"max_workers": 1, "agg_freq": "1w"})
    agg_w = safe_run("run with agg_freq=1w", lambda: (fa_w.run(), "ok")[1])
    w_sheets = safe_run("4 html with agg_freq=1w", lambda: len(write_four_sheets(fa_w, OUT / "agg_1w_html", include_plotlyjs="cdn")[0])) if agg_w.get("ok") else None

    # Complete grid (all symbols from day 0) -> td=1d -> freq='20d'
    fa_cg = make_factor_analyzer(panel, research_cfg={"rebalance_periods": (2, 5), "return_horizons": (1, 5, 10), "fac_shift": 1}, analysis_cfg={"max_workers": 1})
    fa_cg.run()
    complete_info = {
        "td": str(fa_cg.td), "freq": fa_cg.freq,
        "ls_monthly_shape": list(fa_cg.ls_monthly_panel.shape),
        "ls_monthly_cols_type": type(fa_cg.ls_monthly_panel.columns[0]).__name__,
        "agg_freq_1mo_ls_monthly_cols_type": type(fa_bad_agg.ls_monthly_panel.columns[0]).__name__ if fa_bad_agg.ls_monthly_panel.shape[1] else None,
    }

    # Also td = 3.5 days? 3-5s boundary: use intraday seconds to check None freq (td=4s -> map_freq returns None!)
    t0 = pd.Timestamp("2025-01-02 09:30:00")
    sec_rows = []
    for i in range(10):
        s = f"S{i}"
        for t in range(50):
            ts = t0 + pd.Timedelta(seconds=4 * t)
            sec_rows.append({"symbol": s, "trade_date": ts, "open": 10.0 + t * 0.01, "close": 10.0 + t * 0.01, "factor": math.sin(t + i)})
    sec_df = pl.DataFrame(sec_rows).with_columns(pl.col("trade_date").cast(pl.Datetime))
    fa_4s = make_factor_analyzer(sec_df, research_cfg={"rebalance_periods": (2,), "return_horizons": (1,)}, analysis_cfg={"max_workers": 1})
    out["td_4s_map_freq_none"] = {"td": str(fa_4s.td), "freq": fa_4s.freq, "run": safe_run("run td=4s", lambda: (fa_4s.run(), "ok")[1])}

    out["freq_inference"] = {
        "bad_first_td": str(fa_bad.td), "bad_first_freq": fa_bad.freq,
        "run_on_bad_first": fa_bad_run, "run_stats_parallel_on_bad_first": rsp,
        "serial_calc_stats_for_horizons_on_bad_first": hor_res,
        "serial_calc_stats_for_period_on_bad_first": per_res,
        "bad_first_with_agg_freq_1mo": {"td": str(fa_bad_agg.td), "freq": fa_bad_agg.freq, "run": agg_run, "four_html": agg_html},
        "agg_freq_1w": {"freq": fa_w.freq, "run": agg_w, "four_html_ok": w_sheets},
        "complete_daily_grid": complete_info,
        "td_4s": out["td_4s_map_freq_none"],
    }

    # 3. rank_ic=True vs False
    fa_ric = make_factor_analyzer(panel, research_cfg={"return_horizons": (1, 5), "rebalance_periods": (2,)}, analysis_cfg={"rank_ic": True, "max_workers": 1})
    fa_ric.run()
    fa_pic = make_factor_analyzer(panel, research_cfg={"return_horizons": (1, 5), "rebalance_periods": (2,)}, analysis_cfg={"rank_ic": False, "max_workers": 1})
    fa_pic.run()
    out["rank_ic_switch"] = {
        "rank_true_ics_cols": list(fa_ric.ics_dict[1].columns),
        "rank_true_stats_cols": list(fa_ric.ic_stats_panel.columns),
        "pearson_false_ics_cols": list(fa_pic.ics_dict[1].columns),
        "pearson_false_stats_cols": list(fa_pic.ic_stats_panel.columns),
        "same_mean_ic_abs_diff": abs(fa_ric.mean_ics_dict[1] - fa_pic.mean_ics_dict[1]),
        "no_single_run_both_pearson_and_spearman": True,
    }

    # 4. max_workers=2 loky vs serial
    fa_mw2 = make_factor_analyzer(panel, research_cfg={"return_horizons": (1, 5), "rebalance_periods": (2, 5)}, analysis_cfg={"max_workers": 2})
    mw2_run = safe_run("run max_workers=2 loky", lambda: (fa_mw2.run(), "ok")[1])
    max_diff_mw2 = None
    if mw2_run.get("ok"):
        max_diff_mw2 = float(np.nanmax(np.abs(fa_mw2.ics_dict[1]["rank_ic"].to_numpy() - fa_ric.ics_dict[1]["rank_ic"].to_numpy())))
    out["max_workers_loky"] = {"run_max_workers_2": mw2_run, "ics1_max_diff_vs_max_workers_1": max_diff_mw2}

    # 5. Degenerate factors: constant factor, all-NaN factor, fewer stocks than bins, one day < bins stocks
    const_f = panel.with_columns(pl.lit(1.0).alias("factor"))
    fa_const = make_factor_analyzer(const_f, research_cfg={"rebalance_periods": (2,), "return_horizons": (1,), "bins": 5, "fac_shift": 1}, analysis_cfg={"max_workers": 1})
    const_res = safe_run("constant factor run", lambda: (fa_const.run(), {"ics1_rows": len(fa_const.ics_dict[1]), "ic_panel_rows": len(fa_const.ic_stats_panel), "mean_ic": str(fa_const.mean_ics_dict.get(1))})[1])
    const_html = None
    if const_res.get("ok"):
        const_html = safe_run("constant factor ic html", lambda: write_four_sheets(fa_const, OUT / "const_html", include_plotlyjs="cdn")[0][0]["bytes"])
    out["degenerate_constant_factor"] = {"run": const_res, "ic_html_bytes": const_html}

    # 3 stocks per day with bins=5 (fewer valid stocks than bins)
    small_x = panel.filter(pl.col("symbol").is_in(["S00", "S01", "S02"]))
    fa_3s = make_factor_analyzer(small_x, research_cfg={"rebalance_periods": (2,), "return_horizons": (1,), "bins": 5, "fac_shift": 1}, analysis_cfg={"max_workers": 1})
    out["fewer_valid_stocks_than_bins_3_of_5"] = safe_run("3 stocks bins=5 run", lambda: (fa_3s.run(), "ok")[1])

    # Most days 30 stocks, one day only 3 non-null factors (missing whole quantiles on one day)
    sparse_one_day = panel.with_columns(
        pl.when((pl.col("trade_date") == dates[20]) & (~pl.col("symbol").is_in(["S00", "S01", "S02"])))
        .then(pl.lit(float("nan"))).otherwise(pl.col("factor")).alias("factor")
    )
    fa_sp = make_factor_analyzer(sparse_one_day, research_cfg={"rebalance_periods": (1,), "return_horizons": (1,), "bins": 5, "fac_shift": 0}, analysis_cfg={"max_workers": 1})
    out["one_day_only_3_valid_of_bins5_shift0"] = safe_run("one sparse day bins=5 d=1", lambda: (fa_sp.run(), "ok")[1])

    # Min cross-section for IC: 1 valid pair on a date -> date dropped from ics_dict (verified exp1 polars NaN)
    out["tax_direction_validation"] = {
        d: safe_run(f"tax_dir={d}", lambda d=d: (make_factor_analyzer(panel, research_cfg={"tax_rate_direction": d}).calc_stats_for_period((1, str(OUT / "td.arrow"))), "computed")[1])
        for d in []
    }
    # tax_rate_direction invalid error raised inside calc_stats_for_period
    bad_tax_fa = make_factor_analyzer(panel, research_cfg={"tax_rate_direction": "nonsense"})
    write_base_df_arrow(bad_tax_fa.base_df, "trade_date", str(OUT / "td.arrow"))
    out["tax_rate_direction_invalid_error"] = safe_run("bad tax dir", lambda: bad_tax_fa.calc_stats_for_period((1, str(OUT / "td.arrow"))))

    (OUT / "exp3_results.json").write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps(out, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
