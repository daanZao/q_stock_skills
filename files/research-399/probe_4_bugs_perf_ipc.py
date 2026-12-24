"""Probe 4: bug 复核（DataBase.save / ResearchConfig / sheets / trace / PL None 除零）、100x500 run() 耗时与 IPC 清理。

运行方式同 probe_1（带 __main__ 保护）。所有测试文件均写到 PROBE_OUT / 系统临时目录，结束即清理。
"""
import sys
sys.dont_write_bytecode = True

import json
import logging
import math
import multiprocessing as mp
import os
import platform
import random
import shutil
import tempfile
import time
import traceback
import warnings

import numpy as np
import pandas as pd
import polars as pl
import pyarrow as pa
import plotly.io as pio
from plotly.graph_objects import Figure

_SHOW_CALLS = []
pio.show = lambda *a, **k: _SHOW_CALLS.append({"type0": type(a[0]).__name__ if a else None, "kwargs": sorted(k.keys())})

import alphapurify
import alphapurify.Database as DB_MOD
from alphapurify import DataBase, FactorAnalyzer, ResearchConfig

AP_SRC = os.environ.get("AP_SRC", "/Users/noasasme/Documents/workspace/github/AlphaPurify")
assert alphapurify.__file__.startswith(os.path.join(AP_SRC, "alphapurify")), alphapurify.__file__


def main():
    out = {"env": {"python": platform.python_version(), "pandas": pd.__version__, "polars": pl.__version__,
                   "numpy": np.__version__, "pyarrow": pa.__version__, "joblib": __import__("joblib").__version__,
                   "alphapurify_file": alphapurify.__file__, "tempfile_gettempdir": tempfile.gettempdir()}}
    out_dir = os.environ.get("PROBE_OUT", "probe_results")
    os.makedirs(out_dir, exist_ok=True)
    scratch_dir = os.path.join(out_dir, "probe4_scratch")
    os.makedirs(scratch_dir, exist_ok=True)

    # ---- 1. DataBase.save ----
    d_save = os.path.join(scratch_dir, "db_save")
    dts_s = pd.date_range("2026-01-05", periods=5, freq="B")
    df_s = pd.concat([pd.DataFrame({"trade_date": dts_s, "symbol": s, "f": np.arange(5, dtype=float) + i}) for i, s in enumerate(("S1", "S2"))], ignore_index=True)
    try:
        DataBase.save(df_s, ["f"], d_save, "trade_date", "symbol", max_workers=1)
        unpatched = {"status": "ok"}
    except Exception as e:
        unpatched = {"exc": f"{type(e).__name__}: {e}", "dir_created_before_error": os.path.isdir(d_save),
                     "files": os.listdir(d_save) if os.path.isdir(d_save) else None}
    shutil.rmtree(d_save, ignore_errors=True)

    # monkeypatch setup_logger 后测试：文件名 vs 内容 symbol 是否错配 + append 语义
    DB_MOD.setup_logger = lambda: logging.getLogger("ap")
    mismatches, checked, examples = 0, 0, []
    for trial in range(12):
        syms = [f"SYM_{i:02d}" for i in range(8)]
        random.Random(trial).shuffle(syms)
        df = pd.concat([pd.DataFrame({"trade_date": dts_s, "symbol": s, "f": [i] * 5}) for i, s in enumerate(syms)], ignore_index=True)
        df = df.sample(frac=1.0, random_state=trial).reset_index(drop=True)
        d = os.path.join(scratch_dir, f"db_zip_{trial}")
        DataBase.save(df, ["f"], d, "trade_date", "symbol", max_workers=1)
        for fn in os.listdir(d):
            sym_in_name = fn.replace(".parquet", "")
            content_syms = set(pl.read_parquet(os.path.join(d, fn))["symbol"].unique().to_list())
            checked += 1
            if content_syms != {sym_in_name}:
                mismatches += 1
                if len(examples) < 3:
                    examples.append({"file": fn, "content_symbols": sorted(content_syms)})
        shutil.rmtree(d)
    # append=False 是否插入新日期
    d_app = os.path.join(scratch_dir, "db_app")
    DataBase.save(df_s, ["f"], d_app, "trade_date", "symbol", append=False, max_workers=1)
    df_mix = pd.DataFrame({"trade_date": [dts_s[0], pd.Timestamp("2026-01-14")], "symbol": ["S1", "S1"], "f": [777.0, 888.0]})
    DataBase.save(df_mix, ["f"], d_app, "trade_date", "symbol", append=False, max_workers=1)
    files_s1 = [pl.read_parquet(os.path.join(d_app, fn)).filter(pl.col("symbol") == "S1") for fn in os.listdir(d_app)]
    s1_all = pl.concat(files_s1) if files_s1 else pl.DataFrame()
    new_dt_present = bool((s1_all["trade_date"] == pd.Timestamp("2026-01-14")).any()) if s1_all.height else False
    shutil.rmtree(d_app, ignore_errors=True)
    if hasattr(DB_MOD, "setup_logger"):
        delattr(DB_MOD, "setup_logger")
    out["DataBase_save"] = {
        "unpatched": unpatched,
        "after_runtime_monkeypatch_setup_logger": {
            "files_checked": checked, "filename_vs_content_symbol_mismatch_count": mismatches, "examples": examples,
            "append_false_mixed_batch_new_date_2026_01_14_inserted_anywhere": new_dt_present,
        },
        "scratch_db_dirs_cleaned": not os.path.exists(d_save) and not os.path.exists(d_app),
    }

    # ---- 2. ResearchConfig 尾随逗号与 [0] ----
    rc = ResearchConfig()
    out["ResearchConfig"] = {"defaults": {k: repr(v) for k, v in rc.__dict__.items()}}
    rng = np.random.default_rng(1)
    dts30 = pd.date_range("2025-01-06", periods=30, freq="B")
    rets = rng.normal(0.001, 0.02, (10, 30))
    px = 100 * np.cumprod(1 + rets, axis=0)
    df_rc = pd.DataFrame([{"trade_date": dts30[t], "symbol": f"S{i}", "open": px[i, t], "close": px[i, t], "f": float(rng.normal())}
                          for i in range(10) for t in range(30)])
    base_cfg = dict(rebalance_periods=(2,), return_horizons=(1, 2), bins=5, fac_shift=1,
                    base_rate=(0.02,), fee_rate=(0.0003,), slippage_rate=(0.0,), tax_rate=(0.001,), tax_rate_direction=("sell",), overnight="on")
    for field in ("base_rate", "fee_rate", "slippage_rate", "tax_rate"):
        cfg = dict(base_cfg)
        cfg[field] = 0.02 if field == "base_rate" else 0.001
        try:
            fa = FactorAnalyzer(df_rc, "trade_date", "symbol", "open", "f", research_cfg=cfg, analysis_cfg={"max_workers": 1})
            out["ResearchConfig"][f"float_{field}"] = "construct ok"
        except Exception as e:
            out["ResearchConfig"][f"float_{field}"] = f"{type(e).__name__}: {e}"
    for val in ("sell", "buy", "both"):
        cfg = dict(base_cfg)
        cfg["tax_rate_direction"] = val
        fa = FactorAnalyzer(df_rc, "trade_date", "symbol", "open", "f", research_cfg=cfg, analysis_cfg={"max_workers": 1})
        try:
            fa.run()
            rres = "run ok"
        except Exception as e:
            rres = f"{type(e).__name__}: {e}"
        out["ResearchConfig"][f"str_{val}"] = {"self_tax_rate_direction": fa.tax_rate_direction, "run_result": rres}
    cfg_e = dict(base_cfg)
    cfg_e["tax_rate_direction"] = ()
    try:
        FactorAnalyzer(df_rc, "trade_date", "symbol", "open", "f", research_cfg=cfg_e, analysis_cfg={"max_workers": 1})
        out["ResearchConfig"]["empty_tuple_dir"] = "ok"
    except Exception as e:
        out["ResearchConfig"]["empty_tuple_dir"] = f"{type(e).__name__}: {e}"
    fa_omit = FactorAnalyzer(df_rc, "trade_date", "symbol", "open", "f",
                             research_cfg={"rebalance_periods": (2,), "return_horizons": (1,), "bins": 5}, analysis_cfg={"max_workers": 1})
    out["ResearchConfig"]["omitted_rates_effective"] = {k: getattr(fa_omit, k) for k in ("base_rate", "fee_rate", "slippage_rate", "tax_rate", "tax_rate_direction")}

    # ---- 3. 100% 胜率 TypeError（行 1080 与行 1230）与负净值幂次 NaN（行 1270） ----
    def small_run(px_dict, f_dict, period=1):
        n = len(next(iter(px_dict.values())))
        dts = pd.date_range("2026-01-05", periods=n, freq="B")
        df = pd.DataFrame([{"trade_date": dt, "symbol": s, "p": px_dict[s][t], "f": f_dict[s][t]} for s in px_dict for t, dt in enumerate(dts)])
        fa = FactorAnalyzer(df, "trade_date", "symbol", "p", "f",
                            research_cfg=dict(rebalance_periods=(period,), return_horizons=(1,), bins=4, fac_shift=None,
                                              base_rate=(0.02,), fee_rate=(0.0,), slippage_rate=(0.0,), tax_rate=(0.0,), tax_rate_direction=("sell",), overnight="on"),
                            analysis_cfg={"rank_ic": False, "max_workers": 1})
        fa.run()
        return fa

    # 1080: ret_ls 全正
    N_d = 20
    pxA = [100.0 * (1.03 ** t) for t in range(N_d)]
    pxB = [100.0 * (1.02 ** t) for t in range(N_d)]
    pxC = [100.0 * (1.01 ** t) for t in range(N_d)]
    pxD = [100.0 * (1.005 ** t) for t in range(N_d)]
    try:
        small_run({"A": pxA, "B": pxB, "C": pxC, "D": pxD}, {"A": [40.0]*N_d, "B": [30.0]*N_d, "C": [20.0]*N_d, "D": [10.0]*N_d}, period=1)
        out["PL_none_line_1080"] = "no error"
    except Exception as e:
        out["PL_none_line_1080"] = f"{type(e).__name__}: {e}"

    # 1230: 多头腿全正但多空有正有负
    v = 100.0
    pxD2 = [v]
    for t in range(N_d - 1):
        v *= (1.03 if t % 2 == 0 else 0.98)
        pxD2.append(v)
    try:
        small_run({"A": pxA, "B": pxB, "C": pxC, "D": pxD2}, {"A": [40.0]*N_d, "B": [30.0]*N_d, "C": [20.0]*N_d, "D": [10.0]*N_d}, period=1)
        out["PL_none_line_1230"] = "no error"
    except Exception as e:
        out["PL_none_line_1230"] = f"{type(e).__name__}: {e}"

    # 负空头净值 cum_prod < 0 -> Ann.Return NaN + RuntimeWarning
    D_px = [10.0]
    for t in range(11):
        D_px.append(D_px[-1] * (2.5 if t < 5 else 0.5))
    a_px = [(10.0 * (1.01 ** t) if t not in (1, 5) else 10.0 * (1.01 ** t) * 0.9) for t in range(12)]
    try:
        with warnings.catch_warnings(record=True) as wl:
            warnings.simplefilter("always")
            fa_neg = small_run({"A": a_px, "B": [10.0*(1.02**t) for t in range(12)], "C": [10.0*(1.03**t) for t in range(12)], "D": D_px},
                               {"A": [40.0]*12, "B": [30.0]*12, "C": [20.0]*12, "D": [10.0]*12}, period=1)
        out["negative_nav_power"] = {
            "min_price": 10.0, "cum_ret_net_s_1_last": float(fa_neg.returns_dict[1]["cum_ret_net_s_1"].iloc[-1]),
            "s_stats_ann_return_is_nan": bool(fa_neg.s_stats_panel["Ann. Return"].isna().iloc[0]),
            "runtime_warnings": [str(w.message) for w in wl if issubclass(w.category, RuntimeWarning)],
        }
    except Exception as e:
        out["negative_nav_power"] = f"{type(e).__name__}: {e}"

    # ---- 4. Sheets 与 trace ----
    rng = np.random.default_rng(99)
    n_st, n_t = 60, 250
    dts_sheets = pd.date_range("2024-06-03", periods=n_t, freq="B")
    r_mat = rng.normal(0.0005, 0.02, (n_st, n_t))
    px_mat = 100 * np.cumprod(1 + r_mat, axis=0)
    rows_sh = [{"trade_date": dts_sheets[t], "symbol": f"ST{i:03d}", "open": px_mat[i, t], "close": px_mat[i, t],
                "f": 0.3 * r_mat[i, t] + rng.normal(0, 0.02)} for i in range(n_st) for t in range(n_t)]
    df_sheets = pd.DataFrame(rows_sh)
    out["sheets"] = {}
    for tag, rper in [("int_2", (2,)), ("str_WM", ("W", "M"))]:
        fa_sh = FactorAnalyzer(df_sheets, "trade_date", "symbol", "open", "f",
                               research_cfg=dict(rebalance_periods=rper, return_horizons=(1, 5), bins=5, fac_shift=1,
                                                 base_rate=(0.02,), fee_rate=(0.0003,), slippage_rate=(0.001,), tax_rate=(0.001,), tax_rate_direction=("sell",), overnight="on"),
                               analysis_cfg={"rank_ic": True, "max_workers": 1})
        fa_sh.run()
        sr = {}
        for meth in ("create_single_fac_ic_sheet", "create_long_short_return_sheet", "create_long_return_sheet", "create_short_return_sheet"):
            for rf in (True, False):
                _SHOW_CALLS.clear()
                try:
                    r = getattr(fa_sh, meth)(staticPlot=False, return_fig=rf)
                    sr[f"{meth}_rf{rf}"] = {"type": type(r).__name__, "is_figure": isinstance(r, Figure),
                                            "n_traces": len(r.data) if isinstance(r, Figure) else None, "fig_show_calls": len(_SHOW_CALLS)}
                except Exception as e:
                    sr[f"{meth}_rf{rf}"] = f"{type(e).__name__}: {str(e)[:150]}"
        for rf in (True, False):
            _SHOW_CALLS.clear()
            r_full = fa_sh.create_single_fac_full_sheet(staticPlot=False, return_fig=rf)
            sr[f"create_single_fac_full_sheet_rf{rf}"] = {"is_None": r_full is None, "type": type(r_full).__name__, "fig_show_calls": len(_SHOW_CALLS)}
        out["sheets"][tag] = sr

    # trace 诊断：逐个日期跑 trace 与 calc_stats_for_trace（bins 列表会被 AP 原地 sort，这里每次传新 list）
    fa_tr = FactorAnalyzer(df_sheets, "trade_date", "symbol", "open", "f",
                           research_cfg=dict(rebalance_periods=(2,), return_horizons=(1,), bins=5, fac_shift=1,
                                             base_rate=(0.02,), fee_rate=(0.0,), slippage_rate=(0.0,), tax_rate=(0.0,), tax_rate_direction=("sell",), overnight="on"),
                           analysis_cfg={"rank_ic": True, "max_workers": 1})
    fa_tr.run()
    # 找 surviving all_dates（用 calc_stats_for_trace 不报 date not exists 的日期集合来标定位置）
    valid_dates = []
    for dt in dts_sheets:
        try:
            fa_tr.calc_stats_for_trace(2, dt.strftime("%Y-%m-%d %H:%M:%S"))
            valid_dates.append(dt)
        except ValueError:
            pass
    trace_summary = {"n_valid_dates_in_calc_stats_for_trace": len(valid_dates), "by_surviving_index_pos": {}}
    sample_positions = sorted({0, 1, 2, 3, len(valid_dates)//2, len(valid_dates) - 2, len(valid_dates) - 1})
    for pos in sample_positions:
        dt = valid_dates[pos]
        try:
            df_f, df_r, d4, _ = fa_tr.calc_stats_for_trace(2, dt.strftime("%Y-%m-%d %H:%M:%S"))
            n_per, n_d4_after = df_r.height, len(sorted(d4)[1:])
        except Exception as e:
            n_per, n_d4_after = None, None
        errs = {}
        for rf in (False, True):
            _SHOW_CALLS.clear()
            b_arg = [1, 3, 5]
            try:
                r = fa_tr.trace(rebalance_period=2, date=dt.strftime("%Y-%m-%d %H:%M:%S"), bins=b_arg, position="l", return_fig=rf)
                st = {"status": "ok", "type": type(r).__name__, "bins_arg_after_call": list(b_arg), "fig_show_calls": len(_SHOW_CALLS)}
            except Exception as e:
                st = {"status": f"{type(e).__name__}: {str(e)[:70]}", "fig_show_calls": len(_SHOW_CALLS)}
            errs[f"return_fig={rf}"] = st
        trace_summary["by_surviving_index_pos"][str(pos)] = {"date": dt.strftime("%Y-%m-%d"), "n_periods": n_per, "len_Dates_after": n_d4_after, "trace_results": errs}
    # 边界不存在日期（首日/末日）
    boundary_check = {}
    for dt in (dts_sheets[0], dts_sheets[-1]):
        try:
            fa_tr.trace(rebalance_period=2, date=dt.strftime("%Y-%m-%d %H:%M:%S"), bins=[1, 5], return_fig=False)
            boundary_check[dt.strftime("%Y-%m-%d")] = "ok"
        except Exception as e:
            boundary_check[dt.strftime("%Y-%m-%d")] = f"{type(e).__name__}: {e}"
    trace_summary["first_and_last_panel_date_boundary"] = boundary_check
    # calc_stats_for_trace 在调仓日的 g 双份权重
    reb_dts = valid_dates[2]
    for dt in valid_dates[2:40]:
        df_f, _, _, _ = fa_tr.calc_stats_for_trace(2, dt.strftime("%Y-%m-%d %H:%M:%S"))
        sub = df_f.filter(pl.col("trade_date") == dt)
        if len(sub["g"].unique()) >= 2:
            reb_dts = dt
            break
    df_f, _, _, _ = fa_tr.calc_stats_for_trace(2, reb_dts.strftime("%Y-%m-%d %H:%M:%S"))
    sub = df_f.filter(pl.col("trade_date") == reb_dts)
    q = sub["quantile"].min()
    trace_summary["calc_stats_for_trace_on_rebalance_date_weight_sums"] = {
        "date": reb_dts.strftime("%Y-%m-%d"), "quantile_tested": int(q),
        "sum_w_all_rows": float(sub.filter(pl.col("quantile") == q)["w"].sum()),
        "sum_w_filter_g_eq_max": float(sub.filter((pl.col("quantile") == q) & (pl.col("g") == sub["g"].max()))["w"].sum()),
        "sum_w_filter_fut_ret_nonnull": float(sub.filter((pl.col("quantile") == q) & pl.col("fut_ret_1").is_not_null())["w"].sum()),
    }
    out["trace"] = trace_summary

    # ---- 5. 100 股 x 500 日 run() 基准与 IPC 临时文件生命周期 ----
    rng = np.random.default_rng(2026)
    N_b, T_b = 100, 500
    dts_b = pd.date_range("2024-01-02", periods=T_b, freq="B")
    rets_b = rng.normal(0.0003, 0.02, (N_b, T_b))
    px_b = 100.0 * np.cumprod(1 + rets_b, axis=0)
    f_b = np.zeros_like(rets_b)
    for t in range(T_b):
        f_b[:, t] = (0.15 * (rets_b[:, t + 1] / np.std(rets_b[:, t + 1])) if t + 1 < T_b else 0.0) + rng.normal(0, 1.0, N_b)
    df_bench = pd.DataFrame([{"trade_date": dts_b[t], "symbol": f"B{i:03d}", "open": px_b[i, t], "close": px_b[i, t], "f": f_b[i, t]}
                             for i in range(N_b) for t in range(T_b)])

    arrow_size_bytes = None
    p_measure = os.path.join(scratch_dir, "measure_base_df.arrow")
    fa_tmp = FactorAnalyzer(df_bench, "trade_date", "symbol", "open", "f",
                            research_cfg=dict(rebalance_periods=(2,), return_horizons=(1,), bins=5), analysis_cfg={"max_workers": 1})
    tbl_b = fa_tmp.base_df.to_arrow()
    with pa.OSFile(p_measure, "wb") as sink:
        wtr = pa.RecordBatchFileWriter(sink, tbl_b.schema)
        wtr.write_table(tbl_b)
        wtr.close()
    arrow_size_bytes = os.path.getsize(p_measure)
    os.remove(p_measure)

    orig_osfile = pa.OSFile

    def bench_case(name, rc_over, mw, run_twice=True):
        cfg = dict(rebalance_periods=(2,), return_horizons=(1, 2, 3, 4, 5), bins=5, fac_shift=1,
                   base_rate=(0.02,), fee_rate=(0.0003,), slippage_rate=(0.001,), tax_rate=(0.001,), tax_rate_direction=("sell",), overnight="on")
        cfg.update(rc_over)
        paths_written, all_dirs_ever = [], set()

        def recording_osfile(path, *a, **k):
            f = orig_osfile(path, *a, **k)
            if str(path).endswith(".arrow"):
                paths_written.append(str(path))
            return f

        cwd_before = sorted(f for f in os.listdir(os.getcwd()) if f.endswith(".arrow"))
        t0 = time.perf_counter()
        fa = FactorAnalyzer(df_bench, "trade_date", "symbol", "open", "f", research_cfg=cfg, analysis_cfg={"rank_ic": True, "max_workers": mw})
        t_init = time.perf_counter() - t0
        times = []
        for r_i in range(2 if run_twice else 1):
            paths_written.clear()
            pa.OSFile = recording_osfile
            try:
                t0 = time.perf_counter()
                fa.run()
                times.append(time.perf_counter() - t0)
            finally:
                pa.OSFile = orig_osfile
            all_dirs_ever.update(os.path.dirname(p) for p in paths_written)
        unique_paths = sorted(set(paths_written))
        rec_dirs = sorted(all_dirs_ever)
        cwd_after = sorted(f for f in os.listdir(os.getcwd()) if f.endswith(".arrow"))
        return {
            "init_s": t_init, "run_s_per_invocation": times, "n_run_invocations": len(times),
            "ipc_files_written_last_invocation": len(unique_paths),
            "all_ever_ipc_dirs_removed": all(not os.path.exists(d) for d in rec_dirs),
            "cwd_arrow_count_before_after": [len(cwd_before), len(cwd_after)],
            "tempdir_base_df_arrow_leftovers": [os.path.join(tempfile.gettempdir(), d, "base_df.arrow")
                                               for d in os.listdir(tempfile.gettempdir())
                                               if d.startswith("tmp") and os.path.exists(os.path.join(tempfile.gettempdir(), d, "base_df.arrow"))],
        }

    out["benchmark_100x500"] = {
        "panel_rows": len(df_bench), "base_df_arrow_bytes": arrow_size_bytes,
        "reb2_h1to5_mw1": bench_case("m1", {}, 1),
        "reb2_h1to5_mw4": bench_case("m4", {}, 4),
        "rebWMQ_h1510_mw1": bench_case("mw", {"rebalance_periods": ("W", "M", "Q"), "return_horizons": (1, 5, 10), "fac_shift": None}, 1),
    }

    # 异常路径（worker 内 ValueError）IPC 清理
    cfg_bad = dict(rebalance_periods=(2,), return_horizons=(1,), bins=5, fac_shift=1,
                   base_rate=(0.02,), fee_rate=(0.0003,), slippage_rate=(0.0,), tax_rate=(0.001,), tax_rate_direction=("bad",), overnight="on")
    fa_bad = FactorAnalyzer(df_bench, "trade_date", "symbol", "open", "f", research_cfg=cfg_bad, analysis_cfg={"rank_ic": True, "max_workers": 1})
    paths_e = []

    def rec_e(path, *a, **k):
        f = orig_osfile(path, *a, **k)
        if str(path).endswith(".arrow"):
            paths_e.append(str(path))
        return f

    pa.OSFile = rec_e
    try:
        fa_bad.run()
        exc_s = "no error"
    except Exception as e:
        exc_s = f"{type(e).__name__}: {str(e)[:140]}"
    finally:
        pa.OSFile = orig_osfile
    dirs_e = sorted({os.path.dirname(p) for p in paths_e})
    out["ipc_exception_cleanup"] = {"exception": exc_s, "ipc_dirs": dirs_e, "all_removed": all(not os.path.exists(d) for d in dirs_e)}

    loky_kids = [p.name for p in mp.active_children()]
    out["loky_workers_resident_after_runs"] = {"active_children_count": len(loky_kids), "names": loky_kids}

    # 清理 probe4_scratch 临时目录
    shutil.rmtree(scratch_dir, ignore_errors=True)
    out["probe4_scratch_removed"] = not os.path.exists(scratch_dir)

    path = os.path.join(out_dir, "probe_4_bugs_perf_ipc.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=False, default=str)
    print(json.dumps({k: out[k] for k in ("DataBase_save", "ResearchConfig", "PL_none_line_1080", "PL_none_line_1230", "negative_nav_power", "benchmark_100x500", "ipc_exception_cleanup", "loky_workers_resident_after_runs", "probe4_scratch_removed")}, indent=2, ensure_ascii=False, default=str))
    print("\n[probe_4] DONE ->", path)


if __name__ == "__main__":
    main()
