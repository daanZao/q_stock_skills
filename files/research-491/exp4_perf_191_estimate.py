"""Real-scale performance benchmark for AP main engine @200da84 (synthetic 400x1000, plus 300/500 checks).

Zero upstream, zero PG. Run inside isolated venv with PYTHONDONTWRITEBYTECODE=1.
Outputs: /tmp/research491_out/exp4/exp4_results.json
"""
from __future__ import annotations

import gc
import json
import os
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import pandas as pd
import plotly
import polars as pl
import pyarrow as pa

from bridge_491 import (
    FactorAnalyzer,
    STAT_ATTR_NAMES,
    make_factor_analyzer,
    assemble_stats_dict_from_serial,
    write_four_sheets,
    make_index_html,
)

OUT = Path("/tmp/research491_out/exp4")
OUT.mkdir(parents=True, exist_ok=True)


def maxrss_mb():
    # macOS ru_maxrss is in bytes (Linux KB); Darwin platform here
    v = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return v / (1024.0 * 1024.0) if sys.platform == "darwin" else v / 1024.0


def gen_panel(n_syms: int, n_days: int, seed: int = 123):
    t0 = time.perf_counter()
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2019-01-01", periods=n_days)
    # realistic cross-sectional factor correlated with future returns weakly + autocorrelated
    f_base = rng.normal(size=(n_syms, n_days))
    f = np.zeros_like(f_base)
    for t in range(n_days):
        f[:, t] = (0.7 * f[:, t - 1] if t > 0 else 0.0) + 0.714 * f_base[:, t]
    market = rng.normal(0.0003, 0.012, size=n_days)
    rets = market[None, :] + 0.012 * rng.normal(size=(n_syms, n_days)) + 0.002 * np.roll(f, 1, axis=1)
    close = 20.0 * np.exp(np.cumsum(np.log1p(np.clip(rets, -0.095, 0.095)), axis=1))
    open_ = close * (1.0 + 0.002 * rng.normal(size=(n_syms, n_days)))

    # build polars frame columnar (fast)
    df = pl.DataFrame({
        "symbol": np.repeat(np.array([f"S{i:04d}" for i in range(n_syms)]), n_days),
        "trade_date": np.tile(dates.to_numpy(), n_syms),
        "open": open_.reshape(-1),
        "close": close.reshape(-1),
        "factor": f.reshape(-1),
    }).with_columns(pl.col("trade_date").cast(pl.Datetime)).sort(["symbol", "trade_date"])
    return df, time.perf_counter() - t0


BASE_RC = {
    "rebalance_periods": (2, 5),
    "return_horizons": (1, 2, 3, 4, 5, 10),
    "bins": 5,
    "fac_shift": 1,
    "base_rate": 0.0,
    "fee_rate": 0.0003,
    "slippage_rate": 0.001,
    "tax_rate": 0.0,
    "tax_rate_direction": "sell",
}


def run_worker(mode: str, n_syms: int, n_days: int):
    t_start = time.perf_counter()
    df, gen_sec = gen_panel(n_syms, n_days)
    gc.collect()
    rss_before = maxrss_mb()
    res = {"mode": mode, "n_syms": n_syms, "n_days": n_days, "rows": df.height, "gen_sec": gen_sec, "rss_before_mb": rss_before}

    if mode in ("run_max_workers_1", "run_max_workers_neg1"):
        mw = 1 if mode.endswith("_1") else -1
        fa = make_factor_analyzer(df, price_col="open", research_cfg={**BASE_RC}, analysis_cfg={"max_workers": mw, "rank_ic": True})
        t0 = time.perf_counter()
        fa.run()
        res["run_wall_sec"] = time.perf_counter() - t0
        # 4 HTML inline + shared js
        html_inline_dir = OUT / f"html_inline_{n_syms}"
        t0 = time.perf_counter()
        rows_inline, nshow = write_four_sheets(fa, html_inline_dir, include_plotlyjs="inline")
        res["html_inline_sec"] = time.perf_counter() - t0
        res["html_inline_total_bytes"] = sum(r["bytes"] for r in rows_inline)
        res["intercepted_shows"] = nshow

        shared_dir = OUT / f"bundle_shared_{n_syms}"
        fac_dir = shared_dir / "F0001"
        # write custom include_plotlyjs path manually via write_four_sheets
        t0 = time.perf_counter()
        rows_shared, _ = write_four_sheets(fa, fac_dir, include_plotlyjs="../assets/plotly.min.js")
        assets_dir = shared_dir / "assets"
        assets_dir.mkdir(exist_ok=True)
        plotly_js_src = Path(plotly.__file__).parent / "package_data" / "plotly.min.js"
        shutil.copyfile(plotly_js_src, assets_dir / "plotly.min.js")
        idx_path, idx_bytes = make_index_html(fac_dir, ["ic", "long_short", "long", "short"])
        res["html_shared_js_sec"] = time.perf_counter() - t0
        res["html_shared_per_factor_bytes"] = sum(r["bytes"] for r in rows_shared)
        res["plotly_min_js_bytes"] = (assets_dir / "plotly.min.js").stat().st_size

    elif mode in ("rsp_max_workers_1", "rsp_max_workers_neg1"):
        mw = 1 if mode.endswith("_1") else -1
        fa = make_factor_analyzer(df, price_col="open", research_cfg={**BASE_RC}, analysis_cfg={"max_workers": mw, "rank_ic": True})
        t0 = time.perf_counter()
        tup = fa.run_stats_parallel()
        res["rsp_wall_sec"] = time.perf_counter() - t0
        res["rsp_tuple_len"] = len(tup)

    elif mode in ("serial_path_b_h1_5_10", "serial_path_b_h1to5_10"):
        horizons = (1, 5, 10) if mode == "serial_path_b_h1_5_10" else (1, 2, 3, 4, 5, 10)
        fa = make_factor_analyzer(df, price_col="open", research_cfg={**BASE_RC, "return_horizons": horizons}, analysis_cfg={"max_workers": 1, "rank_ic": True})
        t0 = time.perf_counter()
        attrs, timing = assemble_stats_dict_from_serial(fa, periods=(2, 5), horizons=horizons)
        res["serial_total_wall_sec"] = time.perf_counter() - t0
        res["serial_ic_sec"] = timing["ic_sec"]
        res["serial_period_sec"] = timing["period_sec"]
        for k, v in attrs.items():
            setattr(fa, k, v)
        # also measure Arrow file size written once per factor
        ap = OUT / f"bench_base_{n_syms}.arrow"
        from bridge_491 import write_base_df_arrow
        write_base_df_arrow(fa.base_df, fa.trade_date_col, str(ap))
        res["base_arrow_bytes"] = ap.stat().st_size
        ap.unlink()

        html_shared_dir = OUT / f"serial_shared_{n_syms}" / "F0001"
        t0 = time.perf_counter()
        rows_shared, _ = write_four_sheets(fa, html_shared_dir, include_plotlyjs="../assets/plotly.min.js")
        res["html_shared_js_sec"] = time.perf_counter() - t0
        res["html_shared_per_factor_bytes"] = sum(r["bytes"] for r in rows_shared)
        html_inline_dir = OUT / f"serial_inline_{n_syms}"
        t0 = time.perf_counter()
        rows_inline, _ = write_four_sheets(fa, html_inline_dir, include_plotlyjs="inline")
        res["html_inline_sec"] = time.perf_counter() - t0
        res["html_inline_total_bytes"] = sum(r["bytes"] for r in rows_inline)

    elif mode == "batch_serial_10_factors":
        # Simulate 10-factor sequential reuse in ONE process (fresh FactorAnalyzer per factor, shared temp Arrow path with cache_clear)
        per_factor = []
        shared_arrow = Path(tempfile.mkdtemp(prefix="ap491_batch_")) / "base_df.arrow"
        from bridge_491 import write_base_df_arrow
        from alphapurify.FactorAnalyzer import _load_worker_df
        for fi in range(10):
            t_f = time.perf_counter()
            # reuse SAME df but slightly perturb factor values to simulate different factors on same panel
            f_df = df.with_columns((pl.col("factor") * (1.0 + fi * 0.01)).alias("factor"))
            fa = make_factor_analyzer(f_df, price_col="open", research_cfg=BASE_RC, analysis_cfg={"max_workers": 1, "rank_ic": True})
            t_init = time.perf_counter()
            attrs, timing = assemble_stats_dict_from_serial(fa, periods=(2, 5), horizons=(1, 2, 3, 4, 5, 10))
            t_calc = time.perf_counter()
            # test reusing same arrow path safely via cache_clear for period loop (already unique tempdir inside assemble)
            for k, v in attrs.items():
                setattr(fa, k, v)
            rows_shared, _ = write_four_sheets(fa, Path(tempfile.mkdtemp(prefix=f"ap491_h_{fi}_")) / "html", include_plotlyjs="cdn")
            t_html = time.perf_counter()
            del fa, attrs
            gc.collect()
            _load_worker_df.cache_clear()
            per_factor.append({
                "fi": fi, "total_sec": time.perf_counter() - t_f, "init_sec": t_init - t_f,
                "calc_sec": t_calc - t_init, "html_sec": t_html - t_calc,
                "ic_sec": timing["ic_sec"], "period_sec": timing["period_sec"],
                "rss_mb_after_gc": maxrss_mb(),
            })
        res["per_factor"] = per_factor
        shutil.rmtree(shared_arrow.parent, ignore_errors=True)

    res["rss_peak_mb"] = maxrss_mb()
    res["worker_total_wall_sec"] = time.perf_counter() - t_start
    return res


def main():
    results = {}
    # measure cold subprocess import overhead
    t0 = time.perf_counter()
    subprocess.run([sys.executable, "-B", "-c", "import polars, pyarrow, alphapurify.FactorAnalyzer, plotly"], check=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    cold_import_sec = time.perf_counter() - t0

    specs = [
        ("run_max_workers_1", 400, 1000),
        ("run_max_workers_neg1", 400, 1000),
        ("rsp_max_workers_1", 400, 1000),
        ("rsp_max_workers_neg1", 400, 1000),
        ("serial_path_b_h1to5_10", 400, 1000),
        ("serial_path_b_h1_5_10", 400, 1000),
        ("serial_path_b_h1to5_10_300", 300, 1000),
        ("serial_path_b_h1to5_10_500", 500, 1000),
        ("batch_serial_10_factors", 400, 1000),
    ]
    for mode, ns, nd in specs:
        wmode = mode if not mode.endswith("_300") and not mode.endswith("_500") else mode.rsplit("_", 1)[0]
        cmd = [sys.executable, "-B", __file__, "--worker", wmode, str(ns), str(nd)]
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
        t0 = time.perf_counter()
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=600)
        wall_sub = time.perf_counter() - t0
        if proc.returncode != 0:
            results[mode] = {"ok": False, "returncode": proc.returncode, "stderr_tail": proc.stderr[-2500:]}
            print(mode, "FAILED:", proc.stderr[-600:])
            continue
        # last JSON line printed by worker
        last_line = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")][-1]
        r = json.loads(last_line)
        r["ok"] = True
        r["subprocess_total_wall_incl_import_gen_sec"] = wall_sub
        results[mode] = r
        print(mode, json.dumps({k: v for k, v in r.items() if k != "per_factor"})[:600])

    # also measure max_workers=-1 loky subprocess overhead vs serial for one run
    results["meta"] = {
        "cold_import_sec": cold_import_sec,
        "cpu_count": os.cpu_count(),
        "machine": "Apple M5 (arm64), 10 cores, 16 GiB RAM" if sys.platform == "darwin" else sys.platform,
        "python": sys.version.split()[0],
        "polars": pl.__version__,
        "plotly": plotly.__version__,
        "config": BASE_RC,
    }
    (OUT / "exp4_results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print("Wrote", OUT / "exp4_results.json")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        r = run_worker(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
        print(json.dumps(r))
    else:
        main()
