"""Internal suspension null-padding vs incomplete raw rows, and NaN price propagation probe."""
from __future__ import annotations

import json
import numpy as np
import pandas as pd
import polars as pl

from bridge_491 import make_factor_analyzer, assemble_stats_dict_from_serial


def main():
    dates = pd.bdate_range("2025-04-01", periods=30)
    D = [pd.Timestamp(d) for d in dates]
    rows = []
    for i in range(6):
        s = f"S{i}"
        for t in range(30):
            if s == "S1" and t in (10, 11, 12):
                continue
            if s == "S2" and t < 5:
                continue
            if s == "S3" and t > 20:
                continue
            p = 10.0 + i + 0.05 * t + 0.1 * np.sin(t + i)
            f = np.cos(0.2 * t + i)
            if s == "S4" and t == 8:
                f = float("nan")
            if s == "S4" and t == 12:
                p = float("nan")
            rows.append({"symbol": s, "trade_date": D[t], "open": p, "close": p + 0.01, "factor": f})
    raw = pl.DataFrame(rows).with_columns(pl.col("trade_date").cast(pl.Datetime)).sort(["symbol", "trade_date"])
    # raw already has NaN price on S4 t=12 -> also build raw_fnn where open.fill_nan(None)
    raw_fnn = raw.with_columns(pl.col("open").fill_nan(None))

    parts = []
    for key, g in raw_fnn.group_by("symbol", maintain_order=True):
        s = key[0] if isinstance(key, tuple) else key
        g = g.sort("trade_date")
        lo, hi = g["trade_date"].min(), g["trade_date"].max()
        cal = pl.DataFrame({"trade_date": [d for d in D if lo <= d <= hi]})
        gg = cal.join(g.drop("symbol"), on="trade_date", how="left").with_columns(pl.lit(s).alias("symbol"))
        parts.append(gg)
    grid_np = pl.concat(parts).select(raw.columns).sort(["symbol", "trade_date"])

    out = {"polars_nan_is_not_null": pl.Series([float("nan"), None]).is_not_null().to_list()}

    for label, bdf in (("incomplete_raw_with_price_NaN", raw), ("incomplete_raw_price_fill_nan_none", raw_fnn), ("complete_nullpad_in_listing_price_fnn", grid_np)):
        fa = make_factor_analyzer(bdf, price_col="open", research_cfg={"rebalance_periods": (2,), "return_horizons": (1, 5), "fac_shift": 1, "base_rate": 0.0, "fee_rate": 0.0003}, analysis_cfg={"max_workers": 1})
        attrs, _ = assemble_stats_dict_from_serial(fa, periods=(2,), horizons=(1, 5))
        r2 = attrs["returns_dict"][2]
        ics1 = attrs["ics_dict"][1]
        ics5 = attrs["ics_dict"][5]

        def ic_at(ics, dt):
            m = ics.loc[ics["trade_date"] == D[dt], "rank_ic"]
            return float(m.iloc[0]) if len(m) else "DROPPED"

        # also S1 IC correlation n pairs / label D_9, D_10 hand check from AP fa.base_df
        bdf_in = fa.base_df
        out[label] = {
            "fa_td": str(fa.td), "fa_freq": fa.freq,
            "r2_rows": len(r2),
            "r2_ret_1_isna_sum": int(r2["ret_1"].isna().sum()),
            "r2_ret_net_1_isna_sum": int(r2["ret_net_1"].isna().sum()),
            "r2_ret_net_ls_isna_sum": int(r2["ret_net_ls"].isna().sum()),
            "ics1_height": len(ics1), "ics5_height": len(ics5),
            "ics1_last_label": str(ics1["trade_date"].max()),
            "ics1_at_D9": ic_at(ics1, 9), "ics1_at_D10": ic_at(ics1, 10),
            "ls_ann_return_isnan": bool(pd.isna(attrs["ls_stats_panel"]["Ann. Return"].iloc[0])),
            "s4_open_at_t12_in_base_df": bdf_in.filter(pl.col("symbol") == "S4").sort("trade_date").row(12)[bdf_in.columns.index("open")],
        }
    with open("/tmp/research491_out/exp5_complete_grid_nullpad.json", "w") as f:
        json.dump(out, f, indent=2, default=str)
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()
