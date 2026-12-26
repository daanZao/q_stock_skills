#!/usr/bin/env python3
"""Runs INSIDE the isolated AlphaPurify venv (Python 3.11, polars 1.35.2)."""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import plotly.io as pio
import polars as pl

pio.show = lambda *a, **k: None


def clean_num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except Exception:
        return None


def main() -> None:
    task = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    out_dir = Path(task["out_dir"])
    (out_dir / "html").mkdir(parents=True, exist_ok=True)
    from alphapurify import FactorAnalyzer
    import pyarrow as pa
    import tempfile

    ic_summary = []
    ic_series_rows = []
    errors = []
    html_links = []

    for item in task["ic_items"]:
        fid = item["factor_id"]
        try:
            df = pl.read_parquet(item["panel_path"]).with_columns(pl.col("factor", "open").fill_nan(None))
            fa = FactorAnalyzer(
                base_df=df,
                trade_date_col="trade_date",
                symbol_col="stock_code",
                price_col="open",
                factor_name="factor",
                research_cfg={
                    "return_horizons": tuple(task["ic_horizons"]),
                    "rebalance_periods": (2,),
                    "bins": 10,
                    "fac_shift": 1,
                    "base_rate": (0.02,),
                    "fee_rate": (0.0003,),
                    "slippage_rate": (0.0,),
                    "tax_rate": (0.001,),
                    "tax_rate_direction": ("sell",),
                    "overnight": "on",
                },
                analysis_cfg={"max_workers": 1, "group_by": None, "rank_ic": True, "log_scale": False, "agg_freq": None},
            )
            base_df = fa.base_df.clone().with_columns(pl.col("trade_date").cast(pl.Datetime))
            with tempfile.TemporaryDirectory() as td:
                arrow_path = str(Path(td) / "base_df.arrow")
                arrow_table = base_df.to_arrow()
                with pa.OSFile(arrow_path, "wb") as sink:
                    writer = pa.RecordBatchFileWriter(sink, arrow_table.schema)
                    writer.write_table(arrow_table)
                    writer.close()
                for d in task["ic_horizons"]:
                    period, df_ic, mean_ic, ic_panal, mean_ic_autocorr, _, _ = fa.calc_stats_for_horizon((d, arrow_path))
                    col_name = "rank_ic" if "rank_ic" in df_ic.columns else "ic"
                    for r in df_ic.select(["trade_date", col_name]).to_dicts():
                        v = clean_num(r[col_name])
                        if v is not None:
                            ic_series_rows.append({"factor_id": fid, "horizon": d, "trade_date": str(r["trade_date"])[:10], "rank_ic": v})
                    # Recompute mean on cleaned series for consistency with exported series.
                    vals = [r["rank_ic"] for r in ic_series_rows if r["factor_id"] == fid and r["horizon"] == d]
                    m = sum(vals) / len(vals) if vals else None
                    sd = (sum((v - m) ** 2 for v in vals) / (len(vals) - 1)) ** 0.5 if len(vals) > 1 and m is not None else None
                    ic_summary.append({"factor_id": fid, "horizon": d, "mean_ic": m, "std": sd, "ir": (m / sd if sd and sd > 0 else None), "t_obs": len(vals), "source": "alphapurify_ic_only"})
            del fa, base_df
        except Exception as e:
            errors.append({"factor_id": fid, "stage": "ic_only", "error": f"{type(e).__name__}: {str(e)[:300]}"})

    for item in task.get("html_items", []):
        fid = item["factor_id"]
        try:
            df = pl.read_parquet(item["panel_path"]).with_columns(pl.col("factor", "open").fill_nan(None))
            fa = FactorAnalyzer(
                base_df=df,
                trade_date_col="trade_date",
                symbol_col="stock_code",
                price_col="open",
                factor_name="factor",
                research_cfg={
                    "return_horizons": (1, 2),
                    "rebalance_periods": (2,),
                    "bins": 10,
                    "fac_shift": 1,
                    "base_rate": (0.02,),
                    "fee_rate": (0.0003,),
                    "slippage_rate": (0.0,),
                    "tax_rate": (0.001,),
                    "tax_rate_direction": ("sell",),
                    "overnight": "on",
                },
                analysis_cfg={"max_workers": 1, "group_by": None, "rank_ic": True, "log_scale": False, "agg_freq": None},
            )
            fa.run()
            sheets = [
                ("long_return", fa.create_long_return_sheet),
                ("long_short_return", fa.create_long_short_return_sheet),
                ("ic_sheet", fa.create_single_fac_ic_sheet),
                ("short_return", fa.create_short_return_sheet),
            ]
            for sname, fn in sheets:
                fig = fn(staticPlot=False, return_fig=True)
                p = out_dir / "html" / f"{fid}_{sname}.html"
                fig.write_html(str(p), include_plotlyjs="cdn")
                html_links.append((f"{fid} — {sname}", f"ap_auxiliary/html/{p.name}"))
            del fa
        except Exception as e:
            errors.append({"factor_id": fid, "stage": "quantile_html", "error": f"{type(e).__name__}: {str(e)[:300]}"})

    summary = {"ic_summary": ic_summary, "html_links": html_links, "errors": errors}
    (out_dir / "ap_worker_result.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if ic_series_rows:
        pl.DataFrame(ic_series_rows).write_parquet(out_dir / "ap_ic_series.parquet")


if __name__ == "__main__":
    main()
