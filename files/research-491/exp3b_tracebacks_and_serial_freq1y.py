"""Exact tracebacks, freq kwarg keyword TypeError, and serial Path(b) survival on freq='1y' / agg_freq='1mo'."""
from __future__ import annotations

import json
import traceback
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

from alphapurify.FactorAnalyzer import FactorAnalyzer
from bridge_491 import make_factor_analyzer, assemble_stats_dict_from_serial, write_four_sheets, STAT_ATTR_NAMES

OUT = Path("/tmp/research491_out/exp3")
OUT.mkdir(parents=True, exist_ok=True)


def trace_summary(fn):
    try:
        fn()
        return {"ok": True}
    except Exception as e:
        tb = traceback.extract_tb(e.__traceback__)
        frames = [{"file": Path(f.filename).name, "line": f.lineno, "func": f.name, "code": f.line} for f in tb if "alphapurify" in f.filename]
        return {"ok": False, "error_type": type(e).__name__, "error_msg": str(e)[:300], "ap_frames": frames}


def make_daily(n_syms=30, n_days=120, seed=7):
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


panel = make_daily()
dates = sorted(panel["trade_date"].unique().to_list())
out = {}

# 1. keyword freq="1d"
out["init_freq_keyword"] = trace_summary(
    lambda: FactorAnalyzer(base_df=panel, trade_date_col="trade_date", symbol_col="symbol", price_col="open", factor_name="factor", freq="1d")
)

# 2. td=4s ZeroDivisionError traceback
t0 = pd.Timestamp("2025-01-02 09:30:00")
sec_rows = [{"symbol": f"S{i}", "trade_date": t0 + pd.Timedelta(seconds=4 * t), "open": 10.0 + t * 0.01, "close": 10.0 + t * 0.01, "factor": np.sin(t + i)}
            for i in range(10) for t in range(50)]
sec_df = pl.DataFrame(sec_rows)
fa_4s = make_factor_analyzer(sec_df, research_cfg={"rebalance_periods": (2,), "return_horizons": (1,)}, analysis_cfg={"max_workers": 1})
out["td_4s_run_trace"] = trace_summary(lambda: fa_4s.run())

# 3. freq='1y' ValueError traceback (first symbol 7-day gap)
bad_first = panel.filter(~((pl.col("symbol") == "S00") & (pl.col("trade_date").is_in(dates[1:5]))))
fa_y = make_factor_analyzer(bad_first, research_cfg={"rebalance_periods": (2, 5), "return_horizons": (1, 5, 10), "fac_shift": 1}, analysis_cfg={"max_workers": 1})
out["freq_1y_run_trace"] = trace_summary(lambda: fa_y.run())

# Serial Path(b) on freq='1y' -> 19 attrs -> 4 HTML
fa_y_serial = make_factor_analyzer(bad_first, research_cfg={"rebalance_periods": (2, 5), "return_horizons": (1, 5, 10), "fac_shift": 1}, analysis_cfg={"max_workers": 1})
attr_dict, timing = assemble_stats_dict_from_serial(fa_y_serial, periods=(2, 5), horizons=(1, 5, 10))
for name in STAT_ATTR_NAMES:
    setattr(fa_y_serial, name, attr_dict[name])
html_y_serial_dir = OUT / "freq1y_serial_html"
sheets_y, n_show_y = write_four_sheets(fa_y_serial, html_y_serial_dir, include_plotlyjs="directory")
out["freq_1y_serial_path_b"] = {
    "all_19_assembled": all(hasattr(fa_y_serial, n) for n in STAT_ATTR_NAMES),
    "returns1_rows": len(fa_y_serial.returns_dict[2]),
    "ics1_rows": len(fa_y_serial.ics_dict[1]),
    "ic_stats_shape": list(fa_y_serial.ic_stats_panel.shape),
    "monthly_panels_empty": [fa_y_serial.ls_monthly_panel.empty, fa_y_serial.ic_monthly_panel.empty],
    "four_html_written": [(Path(r["path"]).name, r["bytes"]) for r in sheets_y],
    "four_html_total_bytes": sum(r["bytes"] for r in sheets_y) + (html_y_serial_dir / "plotly.min.js").stat().st_size,
    "note": "calc_stats_for_period and calc_stats_for_horizons IC series & daily layer returns are complete on freq=1y; only monthly panels are empty and sheet monthly try/except renders fallback annotation.",
}

# agg_freq='1mo' on bad_first
fa_mo = make_factor_analyzer(bad_first, research_cfg={"rebalance_periods": (2, 5), "return_horizons": (1, 5, 10), "fac_shift": 1}, analysis_cfg={"max_workers": 1, "agg_freq": "1mo"})
fa_mo.run()
sheets_mo, n_show_mo = write_four_sheets(fa_mo, OUT / "agg1mo_html", include_plotlyjs="directory")
out["agg_freq_1mo_run_and_4html"] = {
    "freq": fa_mo.freq,
    "ls_monthly_panel_shape": list(fa_mo.ls_monthly_panel.shape),
    "ic_monthly_panel_shape": list(fa_mo.ic_monthly_panel.shape),
    "ls_monthly_col0": str(fa_mo.ls_monthly_panel.columns[0]),
    "four_html_bytes": [r["bytes"] for r in sheets_mo],
    "intercepted_shows": n_show_mo,
}

# 4. Constant factor tracebacks (run vs serial IC vs serial period)
const_df = panel.with_columns(pl.lit(1.0).alias("factor"))
fa_c_run = make_factor_analyzer(const_df, research_cfg={"rebalance_periods": (2,), "return_horizons": (1,), "bins": 5, "fac_shift": 1}, analysis_cfg={"max_workers": 1})
out["const_factor_run_trace"] = trace_summary(lambda: fa_c_run.run())
fa_c_serial = make_factor_analyzer(const_df, research_cfg={"rebalance_periods": (2,), "return_horizons": (1,), "bins": 5, "fac_shift": 1}, analysis_cfg={"max_workers": 1})
out["const_factor_serial_trace"] = trace_summary(
    lambda: assemble_stats_dict_from_serial(fa_c_serial, periods=(2,), horizons=(1,))
)

(OUT / "exp3b_results.json").write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
