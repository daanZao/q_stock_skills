"""Probe 1: AlphaPurifier.neutralize("multiOLS", ...) 行丢失、行序、scale_X、dummy/共线与安全外层范式。

运行（必须在 AlphaPurify 仓库之外的工作目录执行）：
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/path/to/AlphaPurify \
        /path/to/venv/bin/python probe_1_neutralize.py
输出 JSON 到环境变量 PROBE_OUT 指定目录（默认 ./probe_results），不写任何仓库目录。
"""
import sys
sys.dont_write_bytecode = True

import json
import math
import os
import platform
import numpy as np
import pandas as pd
import polars as pl

import alphapurify
from alphapurify import AlphaPurifier
from alphapurify.APr_utils import preprocess_for_neutralization

AP_SRC = os.environ.get("AP_SRC", "/Users/noasasme/Documents/workspace/github/AlphaPurify")
assert alphapurify.__file__.startswith(os.path.join(AP_SRC, "alphapurify")), alphapurify.__file__


def jclean(obj):
    if isinstance(obj, dict):
        return {str(k): jclean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [jclean(x) for x in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        return None if math.isnan(float(obj)) else float(obj)
    return obj


def main():
    out = {
        "env": {
            "python": platform.python_version(),
            "pandas": pd.__version__,
            "polars": pl.__version__,
            "numpy": np.__version__,
            "alphapurify_file": alphapurify.__file__,
        }
    }

    # ---- Build clean 4 dates x 8 stocks panel in non-chronological, interleaved row order ----
    rng = np.random.default_rng(42)
    dates = pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"])
    syms = [f"S{i}" for i in range(8)]
    inds = ["IndA", "IndB", "IndC", "IndA", "IndB", "IndC", "IndA", "IndC"]
    ind_eff = {"IndA": 0.5, "IndB": -0.3, "IndC": 1.2}
    rows = []
    for d_i, dt in enumerate(dates):
        for s_i, sym in enumerate(syms):
            size = 10.0 + s_i * 1.5 + rng.normal(0, 0.3) + d_i * 0.2
            beta = 0.8 + 0.13 * s_i + rng.normal(0, 0.08) - d_i * 0.05
            fac = 3.0 + 2.0 * size - 0.7 * beta + ind_eff[inds[s_i]] + rng.normal(0, 1.0)
            rows.append(dict(trade_date=dt, symbol=sym, size=size, beta=beta, industry=inds[s_i], factor=fac))
    df_clean = pd.DataFrame(rows)
    order = []
    for dt in reversed(dates):
        sub = df_clean[df_clean.trade_date == dt]
        order.extend(sub.index[[0, 3, 1, 7, 2, 6, 4, 5]].tolist())
    df_shuf = df_clean.loc[order].reset_index(drop=True)
    df_shuf.insert(0, "row_id", np.arange(len(df_shuf)))

    # X_cols & hand OLS check
    prep_f, xcols = preprocess_for_neutralization(pl.from_pandas(df_shuf), "factor", ["size", "beta"], ["industry"], False)
    prep_t, _ = preprocess_for_neutralization(pl.from_pandas(df_shuf), "factor", ["size", "beta"], ["industry"], True)
    out["xcols"] = xcols
    out["prep_cols_false"] = list(prep_f.columns)

    res_f = AlphaPurifier(df_shuf, "factor", "trade_date", "symbol").neutralize(
        "multiOLS", ["size", "beta"], ["industry"], False).to_result()
    res_t = AlphaPurifier(df_shuf, "factor", "trade_date", "symbol").neutralize(
        "multiOLS", ["size", "beta"], ["industry"], True).to_result()

    d1 = df_shuf[df_shuf.trade_date == pd.Timestamp("2026-01-05")]
    dum1 = pd.get_dummies(d1[["industry"]], drop_first=True, dtype=float)
    X1 = np.column_stack([np.ones(len(d1)), d1[["size", "beta"]].to_numpy(), dum1.to_numpy()])
    y1 = d1["factor"].to_numpy()
    r1_hand = y1 - X1 @ np.linalg.lstsq(X1, y1, rcond=None)[0]
    r1_ap = res_f[res_f.trade_date == d1["trade_date"].iloc[0]].set_index("symbol").loc[d1["symbol"], "factor"].to_numpy()
    hand_max_diff = float(np.max(np.abs(r1_hand - r1_ap)))
    out["hand_ols_vs_multiOLS_max_abs_diff"] = hand_max_diff
    assert hand_max_diff < 1e-11

    # Row order on shuffled pandas input vs polars input
    out["pd_shuf_output_date_blocks"] = [k.strftime("%Y-%m-%d") for k in res_f["trade_date"].drop_duplicates().tolist()]
    out["pd_shuf_output_first16_row_id"] = res_f["row_id"].head(16).tolist()
    res_pl = AlphaPurifier(pl.from_pandas(df_shuf), "factor", "trade_date", "symbol").neutralize(
        "multiOLS", ["size", "beta"], ["industry"], False).to_result()
    out["pl_shuf_output_first10_pairs"] = [(str(a)[:10], b) for a, b in res_pl[["trade_date", "symbol"]].head(10).itertuples(index=False)]
    out["pd_input_trade_date_dtype_after"] = str(res_f["trade_date"].dtype)
    out["to_result_drops_dummy_cols"] = "industry_IndB" not in res_f.columns

    # scale_X True vs False
    st_cmp = []
    for dt, g in res_f.groupby("trade_date", sort=False):
        gt = res_t.set_index("row_id").loc[g["row_id"]]
        a, b = g["factor"].to_numpy(), gt["factor"].to_numpy()
        st_cmp.append({
            "date": dt.strftime("%Y-%m-%d"),
            "pearson": float(np.corrcoef(a, b)[0, 1]),
            "spearman": float(pd.Series(a).corr(pd.Series(b), method="spearman")),
            "max_abs_diff": float(np.max(np.abs(a - b))),
        })
    out["scale_X_true_vs_false"] = st_cmp
    assert all(c["pearson"] > 1.0 - 1e-12 and c["max_abs_diff"] < 1e-10 for c in st_cmp)

    # NaN / None drop & keep behavior
    df_na = df_shuf.copy()

    def idx_of(dt_s, sym):
        return df_na.index[(df_na.trade_date == pd.Timestamp(dt_s)) & (df_na.symbol == sym)][0]

    cases = [
        ("d1_factor_NaN", idx_of("2026-01-05", "S0"), "factor", float("nan")),
        ("d1_size_None", idx_of("2026-01-05", "S1"), "size", None),
        ("d2_beta_NaN", idx_of("2026-01-06", "S2"), "beta", float("nan")),
        ("d2_industry_None", idx_of("2026-01-06", "S3"), "industry", None),
        ("d3_factor_None", idx_of("2026-01-07", "S4"), "factor", None),
        ("d3_size_NaN", idx_of("2026-01-07", "S5"), "size", float("nan")),
        ("d4_industry_None", idx_of("2026-01-08", "S6"), "industry", None),
    ]
    for _, i, col, val in cases:
        df_na.loc[i, col] = val
    na_out = {}
    for sc in (False, True):
        o = AlphaPurifier(df_na, "factor", "trade_date", "symbol").neutralize(
            "multiOLS", ["size", "beta"], ["industry"], sc).to_result()
        keys = set(zip(o["trade_date"].dt.strftime("%Y-%m-%d"), o["symbol"]))
        dropped, kept = [], []
        for name, i, col, val in cases:
            key = (df_na.loc[i, "trade_date"].strftime("%Y-%m-%d"), df_na.loc[i, "symbol"])
            (kept if key in keys else dropped).append({"case": name, "key": list(key), "col": col})
        na_out[str(sc)] = {
            "input_rows": len(df_na), "output_rows": len(o),
            "per_date_counts": {k.strftime("%Y-%m-%d"): int(v) for k, v in o.groupby("trade_date").size().items()},
            "dropped": dropped, "kept": kept,
            "any_nan_in_residual": bool(o["factor"].isna().any()),
        }
    out["na_drop_keep"] = na_out
    assert na_out["False"]["output_rows"] == 27  # 5 dropped (factor/size/beta), 2 industry=None kept!

    # Safe outer wrapper: row_id left-join back
    r_safe = AlphaPurifier(df_na, "factor", "trade_date", "symbol").neutralize(
        "multiOLS", ["size", "beta"], ["industry"], False).to_result()
    back = df_na[["row_id", "trade_date", "symbol"]].merge(
        r_safe[["row_id", "trade_date", "symbol", "factor"]].rename(
            columns={"trade_date": "rt", "symbol": "rs", "factor": "factor_neut"}),
        on="row_id", how="left", validate="one_to_one")
    out["safe_wrapper"] = {
        "joined_rows": len(back),
        "row_order_preserved": bool((back["row_id"].to_numpy() == np.arange(len(df_na))).all()),
        "date_mismatch_nonnull": int((back["rt"].notna() & (back["rt"] != back["trade_date"])).sum()),
        "nonnull_residuals": int(back["factor_neut"].notna().sum()),
    }
    assert out["safe_wrapper"]["joined_rows"] == 32 and out["safe_wrapper"]["row_order_preserved"]

    # scale_X=True + genuine IEEE NaN in Polars continuous neutralizer -> global mean/std NaN -> whole panel wiped -> pd.concat([]) crash
    size_nan_pl = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, float("nan"), 9.0, 10.0]
    pldf_nan = pl.DataFrame({
        "trade_date": pl.Series(list(pd.to_datetime(["2026-01-05"] * 5 + ["2026-01-06"] * 5))).cast(pl.Datetime),
        "symbol": [f"S{i}" for i in range(5)] * 2,
        "size": size_nan_pl,
        "industry": ["A", "A", "B", "B", "C"] * 2,
        "factor": [float(i) + 0.3 for i in range(10)],
    })
    out["polars_pl_series_nan_mean_is_nan"] = bool(math.isnan(pl.Series([1.0, float("nan"), 3.0]).mean()))
    out["pl_from_pandas_converts_nan_to_null"] = {
        "null_count": int(pl.from_pandas(pd.DataFrame({"x": [1.0, np.nan]}))["x"].null_count()),
        "nan_count": int(pl.from_pandas(pd.DataFrame({"x": [1.0, np.nan]}))["x"].is_nan().sum()),
    }
    for sc in (False, True):
        try:
            o = AlphaPurifier(pldf_nan, "factor", "trade_date", "symbol").neutralize("multiOLS", ["size"], ["industry"], sc).to_result()
            out[f"pl_NaN_scale_{sc}"] = {"status": "ok", "rows": len(o)}
        except Exception as e:
            out[f"pl_NaN_scale_{sc}"] = {"status": f"{type(e).__name__}: {e}"}

    # Tiny cross-sections (non-collinear factor): n_remaining <= rank(X) -> exact interpolation -> residuals ~0
    rows_t = []
    for dt in pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07"]):
        for i in range(8):
            rows_t.append({"trade_date": dt, "symbol": f"S{i}", "size": 10.0 + i + rng.normal(0, 0.1),
                           "beta": 1.0 + 0.13 * i + rng.normal(0, 0.05), "industry": f"I{i % 3}", "factor": float(rng.normal(0, 2))})
    df_tiny = pd.DataFrame(rows_t)
    df_tiny.loc[(df_tiny.trade_date == "2026-01-06") & (df_tiny.symbol != "S0"), "factor"] = np.nan
    df_tiny.loc[(df_tiny.trade_date == "2026-01-07") & (~df_tiny.symbol.isin(["S0", "S1"])), "factor"] = np.nan
    o_tiny = AlphaPurifier(df_tiny, "factor", "trade_date", "symbol").neutralize("multiOLS", ["size", "beta"], ["industry"], False).to_result()
    out["tiny_cross_section_max_abs_resid"] = {
        k.strftime("%Y-%m-%d"): float(g["factor"].abs().max()) for k, g in o_tiny.groupby("trade_date")
    }

    # Numeric dummy_cols & pre-existing dummy name collision & collinearity & to_result extra cols
    df_num = df_shuf.copy()
    df_num["ind_id"] = df_num["industry"].map({"IndA": 0, "IndB": 1, "IndC": 2})
    try:
        AlphaPurifier(df_num, "factor", "trade_date", "symbol").neutralize("multiOLS", ["size"], ["ind_id"], False)
        out["numeric_dummy_cols"] = "no error"
    except Exception as e:
        out["numeric_dummy_cols"] = f"{type(e).__name__}: {str(e)[:120]}"

    df_coll = df_shuf.copy()
    df_coll["industry_IndB"] = 99.0
    try:
        AlphaPurifier(df_coll, "factor", "trade_date", "symbol").neutralize("multiOLS", ["size"], ["industry"], False)
        out["dummy_name_collision"] = "no error"
    except Exception as e:
        out["dummy_name_collision"] = f"{type(e).__name__}: {str(e)[:120]}"

    df_col = df_shuf.copy()
    df_col["size_copy"] = 3.0 * df_col["size"] + 1.0
    r_col = AlphaPurifier(df_col, "factor", "trade_date", "symbol").neutralize(
        "multiOLS", ["size", "size_copy", "beta"], ["industry"], False).to_result()
    out["collinear_size_copy_max_abs_diff_vs_base"] = float(np.max(np.abs(
        r_col["factor"].to_numpy() - AlphaPurifier(df_col, "factor", "trade_date", "symbol").neutralize(
            "multiOLS", ["size", "beta"], ["industry"], False).to_result()["factor"].to_numpy())))

    try:
        AlphaPurifier(df_shuf, "factor", "trade_date", "symbol").neutralize(
            "multiOLS", ["size"], ["industry"], False).to_result(cols=["trade_date", "industry_IndB"])
        out["to_result_extra_dummy_col"] = "no error"
    except Exception as e:
        out["to_result_extra_dummy_col"] = f"{type(e).__name__}: {str(e)[:120]}"

    out_dir = os.environ.get("PROBE_OUT", "probe_results")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "probe_1_neutralize.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(jclean(out), f, indent=2, ensure_ascii=False)
    print(json.dumps(jclean(out), indent=2, ensure_ascii=False))
    print("\n[probe_1] ALL ASSERTIONS PASSED ->", path)


if __name__ == "__main__":
    main()
