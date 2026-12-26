#!/usr/bin/env python3
"""Reproducible probe for AlphaPurify PortfolioExposures / PureExposures (#453).

One-command run (uses isolated AP venv python; never imports AP internal functions
inside ref_model.py; sets bytecode off and blocks all outbound sockets):

    PYTHONDONTWRITEBYTECODE=1 /path/to/venv/bin/python files/research-453/probe_exposures.py \
        --ap-src /path/to/ap_git_archive_extract \
        --ap-commit ca5aa85553f343f66b864b5ea0387ecaeff2b6c5 \
        --venv-ap-pkg /path/to/venv/lib/python3.11/site-packages/alphapurify \
        --out files/research-453/results.json \
        --work-dir /tmp/probe-453-work

--ap-src must be an extracted source tree containing alphapurify/ (so importing
never writes __pycache__ into any real git checkout and never touches original
checkout files). Zero external security requests, zero PG connections, pure
synthetic data only.
"""
import sys
sys.dont_write_bytecode = True

import argparse
import hashlib
import json
import math
import os
import platform
import resource
import socket
import subprocess
import time
from datetime import datetime, timedelta
from fractions import Fraction
from pathlib import Path

# Outbound socket guard (hard proof of zero PG / network calls during probe).
def _blocked_net(*args, **kwargs):
    raise RuntimeError("network access forbidden in #453 probe")

socket.socket.connect = _blocked_net
socket.socket.connect_ex = _blocked_net
socket.create_connection = _blocked_net

import numpy as np
import pandas as pd
import polars as pl

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import ref_model as R  # independent stdlib-only reference simulator (no AP import)


def sha256_file(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def rows_to_pdf(rows, exposure_cols, extra_cols=(), price_alias="close"):
    data = {
        "dt": [r["dt"] for r in rows],
        "sym": [r["sym"] for r in rows],
        price_alias: [r["price"] for r in rows],
        "fac": [r["factor"] for r in rows],
    }
    for j, c in enumerate(exposure_cols):
        data[c] = [r["expos"][j] for r in rows]
    for c in extra_cols:
        data[c] = [r[c] for r in rows]
    return pd.DataFrame(data)


def pl_res_to_list(res_pl):
    """Convert AP result_df (datetime[us]) to list of dicts sorted by dt_us."""
    cols = res_pl.columns
    dt_name = cols[0]
    plr = res_pl.with_columns(pl.col(dt_name).cast(pl.Int64).alias("__dt_us")).drop(dt_name)
    pdf = plr.to_pandas()
    pdf["dt_us"] = plr["__dt_us"].to_numpy()
    pdf = pdf.drop(columns=["__dt_us"])
    pdf = pdf.sort_values("dt_us").reset_index(drop=True)
    out = []
    for rec in pdf.to_dict(orient="records"):
        out.append({k: (None if (isinstance(v, float) and math.isnan(v)) else v) for k, v in rec.items()})
    return out


def compare_ap_ref(ap_pl, ref_rows, label, tol=1e-12):
    ap_list = pl_res_to_list(ap_pl)
    ap_us = [r["dt_us"] for r in ap_list]
    ref_us = [r["dt_us"] for r in ref_rows]
    dates_match = ap_us == ref_us
    if not dates_match:
        common = sorted(set(ap_us) & set(ref_us))
        ap_map = {r["dt_us"]: r for r in ap_list}
        ref_map = {r["dt_us"]: r for r in ref_rows}
        ap_cmp = [ap_map[d] for d in common]
        ref_cmp = [ref_map[d] for d in common]
    else:
        ap_cmp, ref_cmp = ap_list, ref_rows
    per_col = {}
    max_err = 0.0
    nan_mismatch = 0
    for k in ref_rows[0].keys() if ref_rows else []:
        if k == "dt_us":
            continue
        e = 0.0
        for a, r in zip(ap_cmp, ref_cmp):
            av, rv = a.get(k), r[k]
            if av is None or (isinstance(av, float) and math.isnan(av)):
                if rv is None or (isinstance(rv, float) and math.isnan(rv)):
                    continue
                nan_mismatch += 1
                e = float("inf")
            elif isinstance(av, str):
                continue
            else:
                diff = abs(float(av) - float(r[k]))
                e = max(e, diff)
        per_col[k] = e
        if not math.isnan(e) and e != float("inf"):
            max_err = max(max_err, e)
        elif math.isinf(e):
            max_err = float("inf")
    passed = bool(dates_match and nan_mismatch == 0 and max_err <= tol)
    return {
        "label": label,
        "passed": passed,
        "tol": tol,
        "n_rows_ap": len(ap_list),
        "n_rows_ref": len(ref_rows),
        "dates_exact_match": dates_match,
        "n_common_dates": len(ap_cmp),
        "nan_mismatch_count": nan_mismatch,
        "max_abs_err": max_err,
        "max_err_by_col_top5": sorted(per_col.items(), key=lambda kv: -kv[1])[:5],
    }


def run_catching(fn):
    try:
        val = fn()
        return {"status": "ok", "value": val}
    except Exception as ex:
        return {"status": "exception", "exc_type": type(ex).__name__, "exc_msg": str(ex)[:300]}


# ---------------------------------------------------------------------------
# Panel builders (pure deterministic synthetic data)
# ---------------------------------------------------------------------------

def make_base_rows(nS=12, nT=15, start="2024-01-01", intraday=False):
    perm = [3, 9, 0, 11, 5, 1, 8, 4, 10, 2, 7, 6][:nS]
    # for nS != 12 build modular permutation coprime with nS
    if nS != 12:
        perm = sorted(range(nS), key=lambda x: (x * 5) % nS)
        # ensure distinct via simple coprime multiplier
        step = 5
        while math.gcd(step, nS) != 1:
            step += 2
        perm = [(i * step) % nS for i in range(nS)]
    if intraday:
        times = []
        base = datetime.fromisoformat(start + " 10:00:00")
        # 5 business days x 8 half-hour bars
        days = pd.bdate_range(start, periods=5).tolist()
        times = [datetime(d.year, d.month, d.day, 10, 0) + timedelta(minutes=30 * b)
                 for d in days for b in range(8)]
        nT_eff = len(times)
    else:
        times = [d.to_pydatetime() for d in pd.bdate_range(start, periods=nT)]
        nT_eff = nT
    rows = []
    for i in range(nS):
        for t, dt in enumerate(times):
            price = float(100 + 3 * i + ((t * (i % 5 + 2) + i) % 19) + 2 * t)
            fac = float(perm[(i + 3 * t) % nS] + 0.0 * t)
            # ensure uniqueness within date: perm mapping i -> (i + shift)%nS then perm is bijection
            ex1 = float(((i * 7 + t * 3) % 17) - 8)
            ex2 = float(((i * 5 - t * 4) % 13) + 1)
            ex3 = float(((i * 11 + t * 5) % 23) - 10)
            rows.append({"dt": dt, "sym": f"s{i:02d}", "price": price, "factor": fac,
                         "expos": [ex1, ex2, ex3],
                         "open": price + float(((i + t) % 5) - 2)})
    return rows


# ---------------------------------------------------------------------------
# Benchmark child worker (invoked via subprocess to isolate peak RSS)
# ---------------------------------------------------------------------------

def bench_child_main(kind, n_alpha_batch, work_dir):
    nS, nT, K = 500, 500, 20
    rng = np.random.default_rng(453)
    dates = pd.bdate_range("2021-01-04", periods=nT)
    syms = np.tile(np.array([f"S{i:04d}" for i in range(nS)]), nT)
    dts = np.repeat(dates.values, nS)
    rets = rng.normal(0.0003, 0.02, size=(nT, nS))
    px = 100 * np.cumprod(1 + rets, axis=0).T.ravel()
    t_data0 = time.perf_counter()
    data = {"dt": dts, "sym": syms, "close": px}
    for a in range(n_alpha_batch):
        data[f"fac_{a:02d}"] = rng.normal(size=nS * nT)
    for k in range(K):
        data[f"x{k:02d}"] = rng.normal(size=nS * nT)
    pdf = pd.DataFrame(data)
    t_data = time.perf_counter() - t_data0
    expo_cols = [f"x{k:02d}" for k in range(K)]

    # wrapper-side input parquet write I/O (bridge simulation, not AP native)
    work_dir.mkdir(parents=True, exist_ok=True)
    t_pq0 = time.perf_counter()
    in_pq = work_dir / f"input_{kind}_{n_alpha_batch}a.parquet"
    pl.from_pandas(pdf).write_parquet(in_pq)
    t_pq_in_write = time.perf_counter() - t_pq0

    t_loop0 = time.perf_counter()
    t_init_sum = 0.0
    t_run_sum = 0.0
    total_result_rows = 0
    result_cols_last = 0
    out_files = []
    out_write_s = 0.0
    for a in range(n_alpha_batch):
        fname = f"fac_{a:02d}"
        t0 = time.perf_counter()
        if kind == "pe":
            obj = E.PortfolioExposures(pdf, "dt", "sym", "close", fname, expo_cols,
                                       bins=5, position="l", overnight="on")
        else:
            obj = E.PureExposures(pdf, "dt", "sym", "close", fname, expo_cols,
                                  overnight="on")
        t_init = time.perf_counter() - t0
        t1 = time.perf_counter()
        ret_val = obj.run()
        t_run = time.perf_counter() - t1
        t_init_sum += t_init
        t_run_sum += t_run
        total_result_rows += obj.result_df.height
        result_cols_last = obj.result_df.width
        out_write_s0 = time.perf_counter()
        opq = work_dir / f"out_{kind}_{n_alpha_batch}a_{a:02d}.parquet"
        obj.result_df.write_parquet(opq)
        out_files.append({"name": opq.name, "bytes": opq.stat().st_size,
                          "rows": obj.result_df.height, "cols": obj.result_df.width})
        out_write_s += time.perf_counter() - out_write_s0
        extra = {}
        if kind == "pure" and a == 0:
            cdf_pq = work_dir / f"out_{kind}_{n_alpha_batch}a_corr_df.parquet"
            cm_pq = work_dir / f"out_{kind}_{n_alpha_batch}a_corr_matrix.parquet"
            obj.corr_df.to_parquet(cdf_pq, index=False)
            obj.corr_matrix.to_parquet(cm_pq)
            extra["corr_df_shape"] = list(obj.corr_df.shape)
            extra["corr_matrix_shape"] = list(obj.corr_matrix.shape)
            extra["corr_files"] = [
                {"name": cdf_pq.name, "bytes": cdf_pq.stat().st_size, "shape": list(obj.corr_df.shape)},
                {"name": cm_pq.name, "bytes": cm_pq.stat().st_size, "shape": list(obj.corr_matrix.shape)},
            ]
        if a == 0:
            first_extra = extra
            first_run_return_none = (ret_val is None)
            r_pdf = obj.result_df.to_pandas()
            zero_intercept_dates = int((r_pdf["intercept"] == 0).sum())
    t_loop_total = time.perf_counter() - t_loop0
    summary = {
        "kind": kind,
        "n_alpha_batch": n_alpha_batch,
        "input_panel_rows": int(len(pdf)),
        "input_panel_cols": int(pdf.shape[1]),
        "n_exposure_cols": K,
        "t_generate_data_s": t_data,
        "t_init_sum_s": t_init_sum,
        "t_run_sum_s": t_run_sum,
        "t_loop_including_output_write_s": t_loop_total,
        "t_input_parquet_write_s": t_pq_in_write,
        "input_parquet_bytes": in_pq.stat().st_size,
        "t_output_parquet_write_sum_s": out_write_s,
        "total_result_rows": total_result_rows,
        "result_cols": result_cols_last,
        "first_result_parquet_bytes": out_files[0]["bytes"],
        "result_parquet_total_bytes": sum(f["bytes"] for f in out_files),
        "result_parquet_min_bytes": min(f["bytes"] for f in out_files),
        "result_parquet_max_bytes": max(f["bytes"] for f in out_files),
        "result_parquet_files_sample": out_files[:3],
        "first_run_return_none": first_run_return_none,
        "first_result_zero_intercept_dates": zero_intercept_dates,
        "extra_first": first_extra if n_alpha_batch >= 1 and kind == "pure" else {},
        "child_maxrss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    }
    print("BENCH_JSON=" + json.dumps(summary))


# ---------------------------------------------------------------------------
# Main probe
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ap-src", required=True, help="Directory containing alphapurify/ package source")
    ap.add_argument("--ap-commit", default="ca5aa85553f343f66b864b5ea0387ecaeff2b6c5")
    ap.add_argument("--venv-ap-pkg", default="", help="venv site-packages alphapurify dir for F1-F4 diff")
    ap.add_argument("--out", required=True)
    ap.add_argument("--work-dir", default="")
    ap.add_argument("--skip-bench", action="store_true")
    ap.add_argument("--bench-child", action="store_true")
    ap.add_argument("--kind", default="pe")
    ap.add_argument("--n-alpha-batch", type=int, default=1)
    args = ap.parse_args()

    if args.bench_child:
        ap_src = os.environ["PROBE453_AP_SRC"]
        sys.path.insert(0, ap_src)
        import alphapurify.Exposures as E  # noqa: E402
        bench_child_main(args.kind, args.n_alpha_batch, Path(args.work_dir))
        return

    ap_src_path = Path(args.ap_src).resolve()
    sys.path.insert(0, str(ap_src_path))
    global E
    import alphapurify.Exposures as E  # noqa: E402

    e_file = Path(E.__file__).resolve()
    assert str(e_file).startswith(str(ap_src_path)), f"Wrong AP loaded: {e_file}"
    ex_src = e_file.read_text(encoding="utf-8")

    results = {
        "meta": {
            "issue": 453,
            "probe_date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "ap_base_commit": args.ap_commit,
            "ap_src_arg": str(ap_src_path),
            "E___file__": str(e_file),
            "exposures_py_sha256": sha256_file(e_file),
            "python_version": sys.version,
            "python_executable": sys.executable,
            "dont_write_bytecode": bool(sys.dont_write_bytecode),
            "cwd": os.getcwd(),
            "platform": platform.platform(),
            "versions": {"polars": pl.__version__, "pandas": pd.__version__, "numpy": np.__version__},
            "source_static_counts": {
                "_row_id_occurrences_in_Exposures_py": ex_src.count("_row_id"),
                "write_parquet_calls": ex_src.count("write_parquet"),
                "to_csv_calls": ex_src.count("to_csv"),
                "pinv_XtX_calls": ex_src.count("np.linalg.pinv(XtX)"),
                "drop_nulls_calls": ex_src.count("drop_nulls"),
            },
        },
        "sections": {},
    }
    # machine info via sysctl on macOS
    try:
        cpu = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
        mem = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True).strip())
        ncpu = int(subprocess.check_output(["sysctl", "-n", "hw.ncpu"], text=True).strip())
        results["meta"]["machine"] = {"cpu": cpu, "mem_bytes": mem, "logical_cores": ncpu}
    except Exception:
        results["meta"]["machine"] = {"platform": platform.platform()}

    # F1-F4 relevance check against venv installed files
    if args.venv_ap_pkg:
        vpkg = Path(args.venv_ap_pkg)
        f_cmp = {}
        for fname in ["Exposures.py", "FactorAnalyzer.py", "APr_utils.py"]:
            orig = Path(args.ap_src) / "alphapurify" / fname
            inst = vpkg / fname
            if orig.exists() and inst.exists():
                f_cmp[fname] = {"identical": orig.read_bytes() == inst.read_bytes(),
                                "orig_sha256": sha256_file(orig),
                                "venv_sha256": sha256_file(inst)}
        results["meta"]["venv_f1_f4_comparison"] = f_cmp

    # =========================================================================
    # Section 0: reference self-test (independent OLS vs numpy lstsq)
    # =========================================================================
    rng = np.random.default_rng(42)
    ls_errs = []
    for trial in range(20):
        m, k = 40, 5
        if trial < 10:
            X = rng.normal(size=(m, k))
        else:
            Xi = rng.integers(-9, 10, size=(m, k - 1)).astype(float)
            X = np.column_stack([Xi, 2 * Xi[:, 0] - Xi[:, 1]])
        y = rng.normal(size=m)
        Xd = [[R.d_of(float(v)) for v in row] for row in X]
        yd = [R.d_of(float(v)) for v in y]
        b_ref = np.array([float(v) for v in R.ols_min_norm(Xd, yd)])
        b_np = np.linalg.lstsq(X, y, rcond=None)[0]
        ls_errs.append(float(np.max(np.abs(b_ref - b_np))))
    sec_selftest = {"ols_min_norm_vs_numpy_lstsq_max_err": max(ls_errs),
                   "passed": max(ls_errs) < 1e-10}
    results["sections"]["reference_selftest"] = sec_selftest

    # =========================================================================
    # Section 1: baseline hand-checks (Fraction/Decimal exact reference, tol 1e-12)
    # =========================================================================
    EXPO3 = ["x1", "x2", "x3"]
    rows_d = make_base_rows(12, 15, intraday=False)
    pdf_d = rows_to_pdf(rows_d, EXPO3, price_alias="close")

    hc = {"configs": [], "financial_gap": {}, "pure_corr_checks": []}

    pe_cases = [
        ("pe_daily_l", dict(bins=5, position="l", rebalance_period=1, overnight="on", fac_shift=None)),
        ("pe_daily_s", dict(bins=5, position="s", rebalance_period=1, overnight="on", fac_shift=None)),
        ("pe_daily_ls", dict(bins=5, position="ls", rebalance_period=1, overnight="on", fac_shift=None)),
        ("pe_daily_ls_rp2_fs1", dict(bins=4, position="ls", rebalance_period=2, overnight="on", fac_shift=1)),
        ("pe_daily_l_rp3_fs2", dict(bins=4, position="l", rebalance_period=3, overnight="on", fac_shift=2)),
        ("pe_daily_s_fs2", dict(bins=5, position="s", rebalance_period=1, overnight="on", fac_shift=2)),
    ]
    for name, kw in pe_cases:
        pe = E.PortfolioExposures(pdf_d, "dt", "sym", "close", "fac", EXPO3, **kw)
        ret_none = pe.run() is None
        ref_rows, meta = R.simulate_pe(rows_d, EXPO3, rebalance_period=kw["rebalance_period"],
                                       bins=kw["bins"], position=kw["position"],
                                       overnight=kw["overnight"], fac_shift=kw["fac_shift"])
        cmp_r = compare_ap_ref(pe.result_df, ref_rows, name, tol=1e-12)
        cmp_r["run_return_none"] = ret_none
        cmp_r["columns"] = pe.result_df.columns
        cmp_r["passed"] = cmp_r["passed"] and ret_none
        hc["configs"].append(cmp_r)

        # financial truth cross-checks (pure independent formulas, not AP functions)
        ap_rows = pl_res_to_list(pe.result_df)
        ap_map = {r["dt_us"]: r for r in ap_rows}
        # 1) AP portfolio_ret vs realized group return over AP's OWN window & members
        gap_same_win = []
        for dt_us in sorted(ap_map.keys()):
            ar = ap_map[dt_us]
            md = meta[dt_us]
            if kw["position"] == "l":
                real_same = md["q1_realized_ap_window"]
            elif kw["position"] == "s":
                real_same = -md["q_bins_realized_ap_window"]
            else:
                # long-short spread realized on AP window: mean(q1 y) - mean(q_bins y)
                # note AP 'ls' pools both groups with equal row count -> half spread under equal n
                q1m = md["q1_realized_ap_window"]
                qbm = md["q_bins_realized_ap_window"]
                real_same = (q1m - qbm) if (q1m is not None and qbm is not None) else None
            if real_same is not None:
                gap_same_win.append(abs(ar["portfolio_ret"] - real_same))
        hc["financial_gap"][name] = {
            "max_abs_ap_port_ret_minus_realized_group_same_window": max(gap_same_win) if gap_same_win else None,
            "n_dates_compared": len(gap_same_win),
        }

    pure_cases = [
        ("pure_daily_on", dict(overnight="on", fac_shift=None)),
        ("pure_daily_fs1", dict(overnight="on", fac_shift=1)),
        ("pure_daily_fs2", dict(overnight="on", fac_shift=2)),
    ]
    for name, kw in pure_cases:
        pu = E.PureExposures(pdf_d, "dt", "sym", "close", "fac", EXPO3, **kw)
        ret_none = pu.run() is None
        ref_rows, meta, cdr, cm = R.simulate_pure(rows_d, EXPO3, "fac",
                                                  overnight=kw["overnight"], fac_shift=kw["fac_shift"])
        cmp_r = compare_ap_ref(pu.result_df, ref_rows, name, tol=1e-12)
        cmp_r["run_return_none"] = ret_none
        cmp_r["columns"] = pu.result_df.columns
        cmp_r["passed"] = cmp_r["passed"] and ret_none
        hc["configs"].append(cmp_r)

        cols = cm["columns"]
        cm_err = max(abs(pu.corr_matrix.loc[cols[i], cols[j]] - cm["rows"][i]["values"][j])
                     for i in range(len(cols)) for j in range(len(cols)))
        ap_cdf = pu.corr_df.sort_values("dt").reset_index(drop=True)
        cd_err = max(abs(float(ap_cdf.loc[k, c]) - r[c]) for k, r in enumerate(cdr) for c in EXPO3)
        hc["pure_corr_checks"].append({
            "label": name, "corr_df_max_abs_err_vs_ref": cd_err, "corr_matrix_max_abs_err_vs_ref": cm_err,
            "corr_df_shape": list(pu.corr_df.shape), "corr_matrix_shape": list(pu.corr_matrix.shape),
            "corr_matrix_columns": list(pu.corr_matrix.columns),
            "corr_df_columns": list(pu.corr_df.columns),
            "passed": cm_err < 1e-12 and cd_err < 1e-12,
        })

    # Pure economic identity checks on pure_daily_on: intercept == cross-sectional mean of y
    pu0 = E.PureExposures(pdf_d, "dt", "sym", "close", "fac", EXPO3)
    pu0.run()
    ref_pu0, meta_pu0, _, _ = R.simulate_pure(rows_d, EXPO3, "fac")
    ap_pu0 = pl_res_to_list(pu0.result_df)
    ap_pu0_map = {r["dt_us"]: r for r in ap_pu0}
    # compute pure-python mean(y) & realized w*y on non-null-fut dates directly from raw input
    # rebuild surviving per-symbol rows (no nulls in rows_d except first fut_ret)
    sym_sorted_dts = {s: sorted(dt for (sym2, dt) in [(r["sym"], r["dt"]) for r in rows_d] if sym2 == s)
                      for s in sorted({r["sym"] for r in rows_d})}
    price_at = {(r["sym"], R.dt_to_us(r["dt"])): r["price"] for r in rows_d}
    max_inter_minus_meany = 0.0
    max_pure_gap_vs_wy = 0.0
    n_nonnull_dates = 0
    for dt_us, wlist in meta_pu0["weights_by_date"].items():
        if meta_pu0["per_date"][dt_us]["n_null_fut_ret_in_ols"] == 0:
            n_nonnull_dates += 1
            # y for each symbol = prev surviving price / current price - 1 (period=1)
            ys = []
            wys = Fraction(0)
            w_sum = sum(w for _, w in wlist)
            for sym, w in wlist:
                sdt = sym_sorted_dts[sym]
                u = [R.dt_to_us(d) for d in sdt].index(dt_us)
                p_cur = Fraction(price_at[(sym, dt_us)])
                prev_us = R.dt_to_us(sdt[u - 1])
                p_prev = Fraction(price_at[(sym, prev_us)])
                y = p_prev / p_cur - 1
                ys.append(y)
                wys += Fraction(w) * y
            mean_y = sum(ys, Fraction(0)) / len(ys)
            ar = ap_pu0_map[dt_us]
            max_inter_minus_meany = max(max_inter_minus_meany, abs(ar["intercept"] - float(mean_y)))
            max_pure_gap_vs_wy = max(max_pure_gap_vs_wy, abs(ar["portfolio_ret"] - float(wys)))
    hc["financial_gap"]["pure_daily_on_identity"] = {
        "n_nonnull_ols_dates": n_nonnull_dates,
        "max_abs_intercept_minus_cross_section_mean_y": max_inter_minus_meany,
        "max_abs_portfolio_ret_minus_sum_w_y_over_ap_window": max_pure_gap_vs_wy,
        "first_row_intercept": ap_pu0[0]["intercept"],
        "first_row_x1_expo": ap_pu0[0]["x1_expo"],
        "last_row_portfolio_cum_ret_col_name": "fac_cum_ret",
        "ap_final_port_ret_cum": ap_pu0[-1]["fac_cum_ret"],
        "ap_final_Alpha": ap_pu0[-1]["Alpha"],
    }

    # Intraday exact hand-checks (overnight filtering non-degenerate here)
    rows_intra = make_base_rows(12, intraday=True)
    pdf_intra = rows_to_pdf(rows_intra, EXPO3, price_alias="close")
    for name, cls, kw in [
        ("pe_intra_rp1_on", "pe", dict(bins=5, position="l", rebalance_period=1, overnight="on", fac_shift=None)),
        ("pe_intra_rp1_off", "pe", dict(bins=5, position="l", rebalance_period=1, overnight="off", fac_shift=None)),
        ("pe_intra_rp1_only", "pe", dict(bins=5, position="l", rebalance_period=1, overnight="only", fac_shift=None)),
        ("pe_intra_rp2_ls_off", "pe", dict(bins=5, position="ls", rebalance_period=2, overnight="off", fac_shift=None)),
        ("pure_intra_off", "pure", dict(overnight="off", fac_shift=None)),
        ("pure_intra_only", "pure", dict(overnight="only", fac_shift=None)),
    ]:
        if cls == "pe":
            obj = E.PortfolioExposures(pdf_intra, "dt", "sym", "close", "fac", EXPO3, **kw)
            obj.run()
            ref_rows, _ = R.simulate_pe(rows_intra, EXPO3, rebalance_period=kw["rebalance_period"],
                                        bins=kw["bins"], position=kw["position"],
                                        overnight=kw["overnight"], fac_shift=kw["fac_shift"])
        else:
            obj = E.PureExposures(pdf_intra, "dt", "sym", "close", "fac", EXPO3, **kw)
            obj.run()
            ref_rows, _, _, _ = R.simulate_pure(rows_intra, EXPO3, "fac", overnight=kw["overnight"], fac_shift=kw["fac_shift"])
        hc["configs"].append(compare_ap_ref(obj.result_df, ref_rows, name, tol=1e-12))

    results["sections"]["handcheck"] = hc

    # =========================================================================
    # Section 2: time alignment (fac_shift, price_col, pulse, negative shift)
    # =========================================================================
    ta = {"mapping_table": [], "negative_fac_shift": {}, "param_validation": {}}
    # Build panel with distinct open and close columns on daily grid
    nS2, nT2 = 6, 10
    times2 = [d.to_pydatetime() for d in pd.bdate_range("2024-03-01", periods=nT2)]
    rows_tc = []
    for i in range(nS2):
        for t, dt in enumerate(times2):
            op = float(200 + 10 * i + (t * (i % 3 + 1) * 7) % 31)
            cl = op + float(3 + ((i * 2 + t) % 9))
            fac = float(((i * 5 + t * 4) % 19) + (0 if t % 2 == 0 else 100))  # alternating regimes
            ex1 = float(((i * 3 + t * 7) % 13) - 6)
            ex2 = float(((i * 9 - t * 2) % 17) + 3)
            rows_tc.append({"dt": dt, "sym": f"s{i}", "price": op, "open": op, "close": cl,
                           "factor": fac, "expos": [ex1, ex2]})

    for price_col in ["open", "close"]:
        for fs in [None, 0, 1, 2]:
            # run PE and verify exact reference match on chosen price basis
            pe = E.PortfolioExposures(pdf_for_tc(rows_tc, price_col), "dt", "sym", price_col, "fac", ["x1", "x2"],
                                      bins=3, position="l", rebalance_period=1, overnight="on", fac_shift=fs)
            pe.run()
            ref_pe, _ = R.simulate_pe(rows_tc, ["x1", "x2"], rebalance_period=1, bins=3, position="l",
                                      overnight="on", fac_shift=fs, price_key="price")
            # temporarily map rows_tc price to selected price_col for reference
            rows_sel = [dict(r, price=r[price_col]) for r in rows_tc]
            ref_pe, _ = R.simulate_pe(rows_sel, ["x1", "x2"], rebalance_period=1, bins=3, position="l",
                                      overnight="on", fac_shift=fs)
            cmp_pe = compare_ap_ref(pe.result_df, ref_pe, f"tc_{price_col}_fs{fs}_pe", tol=1e-12)

            pu = E.PureExposures(pdf_for_tc(rows_tc, price_col), "dt", "sym", price_col, "fac", ["x1", "x2"],
                                 overnight="on", fac_shift=fs)
            pu.run()
            ref_pu, _, _, _ = R.simulate_pure(rows_sel, ["x1", "x2"], "fac", overnight="on", fac_shift=fs)
            cmp_pu = compare_ap_ref(pu.result_df, ref_pu, f"tc_{price_col}_fs{fs}_pure", tol=1e-12)

            # trace s0 provenance for first 4 output dates (PE result_df dates)
            pe_dt_list = [r["dt_us"] for r in pl_res_to_list(pe.result_df)]
            s0_dts = times2  # s0 has no missing rows
            s0_op = {R.dt_to_us(r["dt"]): r["open"] for r in rows_tc if r["sym"] == "s0"}
            s0_cl = {R.dt_to_us(r["dt"]): r["close"] for r in rows_tc if r["sym"] == "s0"}
            s0_fac = {R.dt_to_us(r["dt"]): r["factor"] for r in rows_tc if r["sym"] == "s0"}
            ex_rows = []
            for dt_us in pe_dt_list[:4]:
                u = [R.dt_to_us(d) for d in s0_dts].index(dt_us)
                sig_u = u - (fs if fs else 0)
                sig_dt_us = R.dt_to_us(s0_dts[sig_u]) if 0 <= sig_u < len(s0_dts) else None
                price_lag_us = R.dt_to_us(s0_dts[u - 1]) if u - 1 >= 0 else None
                pmap = s0_op if price_col == "open" else s0_cl
                ratio = (float(pmap[price_lag_us]) / float(pmap[dt_us]) - 1.0) if price_lag_us is not None else None
                ex_rows.append({
                    "output_trade_date": str(R.us_to_dt(dt_us).date()),
                    "signal_source_date_for_s0": str(R.us_to_dt(sig_dt_us).date()) if sig_dt_us else None,
                    "return_numerator_price_date": str(R.us_to_dt(price_lag_us).date()) if price_lag_us else None,
                    "return_denominator_price_date": str(R.us_to_dt(dt_us).date()),
                    "s0_price_ratio_past_over_curr_minus_1": ratio,
                    "s0_shifted_factor_value_at_row": s0_fac.get(sig_dt_us) if sig_dt_us else None,
                })
            ta["mapping_table"].append({
                "price_col": price_col, "fac_shift": fs,
                "pe_rows": len(pe_dt_list), "pure_rows": pu.result_df.height,
                "pe_first_label": str(R.us_to_dt(pe_dt_list[0])), "pe_last_label": str(R.us_to_dt(pe_dt_list[-1])),
                "pe_ref_check_passed": cmp_pe["passed"], "pe_ref_max_err": cmp_pe["max_abs_err"],
                "pure_ref_check_passed": cmp_pu["passed"], "pure_ref_max_err": cmp_pu["max_abs_err"],
                "sample_rows_s0": ex_rows,
            })

    # negative fac_shift look-ahead check (fac_shift=-1)
    pdf_neg = pdf_for_tc(rows_tc, "close")
    pe_neg = E.PortfolioExposures(pdf_neg, "dt", "sym", "close", "fac", ["x1", "x2"], bins=3, position="l", fac_shift=-1)
    pe_neg.run()
    bdf_s0 = pe_neg.base_df.filter(pl.col("sym") == "s0").sort("dt")
    bfac = bdf_s0["fac"].to_list() if "fac" in bdf_s0.columns else None
    raw_s0_fac = [r["factor"] for r in sorted([r for r in rows_tc if r["sym"] == "s0"], key=lambda r: r["dt"])]
    # AP overwrites factor_name column "fac" in base_df
    ta["negative_fac_shift"] = {
        "fac_shift_param": -1,
        "ap_run_succeeded": True,
        "base_df_first3_fac_for_s0": bdf_s0["fac"].to_list()[:3],
        "raw_first3_fac_for_s0": raw_s0_fac[:3],
        "proves_row_u_gets_raw_factor_u_plus_1": bdf_s0["fac"].to_list()[:3] == raw_s0_fac[1:4],
    }

    # param validation errors: bins < 2, invalid position, invalid overnight
    ta["param_validation"]["bins_1"] = run_catching(lambda: E.PortfolioExposures(
        pdf_for_tc(rows_tc, "close"), "dt", "sym", "close", "fac", ["x1"], bins=1))
    def _run_bad_pos():
        o = E.PortfolioExposures(pdf_for_tc(rows_tc, "close"), "dt", "sym", "close", "fac", ["x1"], position="bad")
        o.run()
        return True
    ta["param_validation"]["position_bad"] = run_catching(_run_bad_pos)
    def _run_bad_ov(cls):
        o = (E.PortfolioExposures(pdf_for_tc(rows_tc, "close"), "dt", "sym", "close", "fac", ["x1"], overnight="bogus")
             if cls == "pe" else E.PureExposures(pdf_for_tc(rows_tc, "close"), "dt", "sym", "close", "fac", ["x1"], overnight="bogus"))
        o.run()
        return o.result_df.height
    ta["param_validation"]["pe_overnight_bogus"] = run_catching(lambda: _run_bad_ov("pe"))
    ta["param_validation"]["pure_overnight_bogus"] = run_catching(lambda: _run_bad_ov("pure"))
    results["sections"]["time_alignment"] = ta

    # =========================================================================
    # Section 3: overnight semantics & td sensitivity on daily and intraday
    # =========================================================================
    ov_sec = {"daily": {}, "intraday_td": {}}
    for rp in [1, 2]:
        pe_by_ov = {}
        for ov in ["on", "off", "only"]:
            oo = E.PortfolioExposures(pdf_d, "dt", "sym", "close", "fac", EXPO3,
                                      rebalance_period=rp, position="l", overnight=ov)
            oo.run()
            pe_by_ov[ov] = oo.result_df
        ov_sec["daily"][f"pe_rp{rp}"] = {
            "heights": {k: v.height for k, v in pe_by_ov.items()},
            "max_abs_diff_off_vs_on": float(np.max(np.abs(
                pe_by_ov["off"]["portfolio_ret"].to_numpy() - pe_by_ov["on"]["portfolio_ret"].to_numpy())))
            if pe_by_ov["off"].height == pe_by_ov["on"].height else None,
            "off_dates_equal_on_dates": pe_by_ov["off"]["dt"].equals(pe_by_ov["on"]["dt"]),
        }
    pu_daily = {}
    for ov in ["on", "only", "off", "bogus"]:
        def _go(ov=ov):
            o = E.PureExposures(pdf_d, "dt", "sym", "close", "fac", EXPO3, overnight=ov)
            o.run()
            return o.result_df
        rr = run_catching(_go)
        if rr["status"] == "ok":
            rdf = rr["value"]
            pu_daily[ov] = {"status": "ok", "height": rdf.height,
                            "first_portfolio_ret": rdf["portfolio_ret"][0],
                            "n_zero_intercept_rows": int((rdf["intercept"] == 0).sum()),
                            "result_df": rdf}
        else:
            pu_daily[ov] = {k: v for k, v in rr.items()}
    on_h = pu_daily["on"]["height"]
    ov_sec["daily"]["pure"] = {
        k: ({kk: vv for kk, vv in v.items() if kk != "result_df"} if v.get("status") == "ok" else v)
        for k, v in pu_daily.items()
    }
    ov_sec["daily"]["pure"]["only_vs_on_max_abs_diff"] = float(np.max(np.abs(
        pu_daily["only"]["result_df"]["portfolio_ret"].to_numpy() - pu_daily["on"]["result_df"]["portfolio_ret"].to_numpy())))
    ov_sec["daily"]["pure"]["bogus_vs_on_max_abs_diff"] = float(np.max(np.abs(
        pu_daily["bogus"]["result_df"]["portfolio_ret"].to_numpy() - pu_daily["on"]["result_df"]["portfolio_ret"].to_numpy())))

    # Intraday 8 bars/day x 5 days x 6 stocks with clean numeric series
    itimes = [datetime(2024, 2, 5, 10, 0) + timedelta(days=d, minutes=30 * b)
              for d in range(5) for b in range(8)]
    irows = []
    for i in range(6):
        for u, ts in enumerate(itimes):
            irows.append({"dt": ts, "sym": f"s{i}", "price": float(100 + 2 * i + 0.5 * u + (u % 3)),
                          "factor": float((i * 3 + u) % 7 + 0.1 * u),
                          "expos": [float(math.sin(i + u * 0.3) * 10), float(math.cos(2 * i + u * 0.2) * 10)]})
    ipdf = rows_to_pdf(irows, ["x1", "x2"], price_alias="close")

    def pure_i_metrics(pdf_arg, ov):
        o = E.PureExposures(pdf_arg, "dt", "sym", "close", "fac", ["x1", "x2"], overnight=ov)
        o.run()
        return {"height": o.result_df.height, "td_us": int((o.base_df["dt"][1] - o.base_df["dt"][0]).total_seconds() * 1_000_000),
                "first_label": str(o.result_df["dt"][0]), "last_label": str(o.result_df["dt"][-1])}

    ov_sec["intraday_td"]["baseline"] = {ov: run_catching(lambda ov=ov: pure_i_metrics(ipdf, ov)) for ov in ["on", "off", "only"]}
    # poison td: drop s0's 10:30 bar on day0 (whole row missing from input)
    irows_miss = [r for r in irows if not (r["sym"] == "s0" and r["dt"] == datetime(2024, 2, 5, 10, 30))]
    pdf_miss = rows_to_pdf(irows_miss, ["x1", "x2"], price_alias="close")
    ov_sec["intraday_td"]["first_symbol_missing_1030_row"] = {
        ov: run_catching(lambda ov=ov: pure_i_metrics(pdf_miss, ov)) for ov in ["off", "only"]
    }
    # first symbol has only 1 row -> row0 and row1 same timestamp across symbols -> td=0
    irows_1row = [irows[0]] + [r for r in irows if r["sym"] != "s0"]
    pdf_1row = rows_to_pdf(irows_1row, ["x1", "x2"], price_alias="close")
    ov_sec["intraday_td"]["first_symbol_only_1_row"] = {
        ov: run_catching(lambda ov=ov: pure_i_metrics(pdf_1row, ov)) for ov in ["off", "only"]
    }
    # PE intraday rp=1 on/off/only equality & heights
    pe_i_heights = {}
    for ov in ["on", "off", "only"]:
        o = E.PortfolioExposures(ipdf, "dt", "sym", "close", "fac", ["x1", "x2"], rebalance_period=1, position="l", overnight=ov)
        o.run()
        pe_i_heights[ov] = o.result_df.height
    ov_sec["intraday_td"]["pe_rp1_heights"] = pe_i_heights
    pe_i2 = {}
    for ov in ["on", "off", "only"]:
        o = E.PortfolioExposures(ipdf, "dt", "sym", "close", "fac", ["x1", "x2"], rebalance_period=2, position="l", overnight=ov)
        o.run()
        pe_i2[ov] = o.result_df
    ov_sec["intraday_td"]["pe_rp2"] = {
        "heights": {k: v.height for k, v in pe_i2.items()},
        "max_abs_port_ret_diff_off_vs_on_common_dates": float(np.max(np.abs(
            pe_i2["off"].join(pe_i2["on"], on="dt", suffix="_on")["portfolio_ret"].to_numpy()
            - pe_i2["off"].join(pe_i2["on"], on="dt", suffix="_on")["portfolio_ret_on"].to_numpy()))),
        "n_common_dates_off_vs_on": pe_i2["off"].join(pe_i2["on"], on="dt").height,
    }
    results["sections"]["overnight_and_td"] = ov_sec

    # =========================================================================
    # Section 4: null / NaN / missing price, denominators & sample size effects
    # =========================================================================
    na_sec = {}
    # N1: exposure null in Polars input -> dropped in __init__ before shift & td & price shift
    n1_rows = []
    n1_dates = pd.bdate_range("2024-04-01", periods=10)
    for i in range(10):
        for t, d in enumerate(n1_dates):
            p = float(100 + 2 * i + ((t * (i + 3)) % 13))
            fac = float((i * 3 + t * 7) % 10 + i * 0.01 + t)
            # make factor unique & vary order
            fac = float(((i + 4 * t) % 10) * 1.0)
            ex1 = float(((i * 7 + t * 5) % 19) - 9)
            ex2 = float(((i * 3 - t * 2) % 11) + 2)
            if i == 3 and t == 2:
                ex1 = None  # Polars null (explicit None in pl.Series)
            n1_rows.append({"dt": d.to_pydatetime(), "sym": f"s{i:02d}", "price": p, "factor": fac,
                            "expos": [ex1, ex2]})
    pl_n1 = pl.DataFrame({
        "dt": [r["dt"] for r in n1_rows], "sym": [r["sym"] for r in n1_rows],
        "close": pl.Series([r["price"] for r in n1_rows], dtype=pl.Float64),
        "fac": pl.Series([r["factor"] for r in n1_rows], dtype=pl.Float64),
        "x1": pl.Series([r["expos"][0] for r in n1_rows], dtype=pl.Float64),
        "x2": pl.Series([r["expos"][1] for r in n1_rows], dtype=pl.Float64),
    })
    pe_n1 = E.PortfolioExposures(pl_n1, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5, position="l")
    pe_n1.run()
    # Note: factor unique per date in n1_rows: (i+4t)%10 bijective in i -> distinct!
    ref_n1, meta_n1 = R.simulate_pe(n1_rows, ["x1", "x2"], rebalance_period=1, bins=5, position="l")
    cmp_n1 = compare_ap_ref(pe_n1.result_df, ref_n1, "n1_expo_null_pe", tol=1e-12)
    # s03 at day index 3: previous surviving row is day index 1 (day 2 dropped) -> price ratio window dates
    s03_base = pe_n1.base_df.filter(pl.col("sym") == "s03").sort("dt")["dt"].to_list()
    day3_dt = n1_dates[3].to_pydatetime()
    u_s03 = s03_base.index(day3_dt)
    prev_surv_dt = s03_base[u_s03 - 1]
    na_sec["n1_exposure_null_row_drop"] = {
        "input_rows": len(n1_rows), "self_base_df_rows": pe_n1.base_df.height,
        "dropped_rows_count": len(n1_rows) - pe_n1.base_df.height,
        "pe_result_dates_count": pe_n1.result_df.height,
        "s03_at_day3_fut_ret_uses_price_from": str(prev_surv_dt.date()),
        "s03_at_day3_label_date": str(day3_dt.date()),
        "peer_normal_start_date_for_day3": str(n1_dates[2].date()),
        "handcheck_vs_ref_passed": cmp_n1["passed"], "max_abs_err_vs_ref": cmp_n1["max_abs_err"],
    }
    # N1b: fac_shift=1 after null exposure drop -> s03 factor at day3 comes from day1 raw factor
    pe_n1_fs = E.PortfolioExposures(pl_n1, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5, position="l", fac_shift=1)
    pe_n1_fs.run()
    b_s03_fs = pe_n1_fs.base_df.filter((pl.col("sym") == "s03") & (pl.col("dt") == day3_dt))["fac"].to_list()
    raw_fac_s03_day1 = [r["factor"] for r in n1_rows if r["sym"] == "s03" and r["dt"] == n1_dates[1].to_pydatetime()][0]
    raw_fac_s03_day2 = [r["factor"] for r in n1_rows if r["sym"] == "s03" and r["dt"] == n1_dates[2].to_pydatetime()][0]
    na_sec["n1_exposure_null_row_drop"]["fac_shift1_factor_at_day3_for_s03"] = b_s03_fs
    na_sec["n1_exposure_null_row_drop"]["raw_factor_s03_day1"] = raw_fac_s03_day1
    na_sec["n1_exposure_null_row_drop"]["raw_factor_s03_day2_dropped_row"] = raw_fac_s03_day2
    na_sec["n1_exposure_null_row_drop"]["proves_shift_skips_dropped_row"] = (b_s03_fs == [raw_fac_s03_day1])

    # N2: price == 0 on day 2 for top-factor stock s09 -> fut_ret null on day2 & day3
    # Choose deterministic factor where s09 has highest factor on all days (so in quantile 1)
    n2_rows = []
    for i in range(10):
        for t, d in enumerate(n1_dates):
            p = float(100 + 2 * i + ((t * (i + 3)) % 13) + (0 if not (i == 9 and t == 2) else 0))
            if i == 9 and t == 2:
                p = 0.0
            fac = float(i)  # s09 always rank 1 -> quantile 1 (bins=5 -> s09, s08)
            ex1 = float(((i * 7 + t * 5) % 19) - 9)
            ex2 = float(((i * 3 - t * 2) % 11) + 2)
            n2_rows.append({"dt": d.to_pydatetime(), "sym": f"s{i:02d}", "price": p, "factor": fac,
                            "expos": [ex1, ex2]})
    pl_n2 = pl.DataFrame({
        "dt": [r["dt"] for r in n2_rows], "sym": [r["sym"] for r in n2_rows],
        "close": pl.Series([r["price"] for r in n2_rows], dtype=pl.Float64),
        "fac": pl.Series([r["factor"] for r in n2_rows], dtype=pl.Float64),
        "x1": pl.Series([r["expos"][0] for r in n2_rows], dtype=pl.Float64),
        "x2": pl.Series([r["expos"][1] for r in n2_rows], dtype=pl.Float64),
    })
    pe_n2 = E.PortfolioExposures(pl_n2, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5, position="l")
    pe_n2.run()
    ref_n2, meta_n2 = R.simulate_pe(n2_rows, ["x1", "x2"], rebalance_period=1, bins=5, position="l")
    cmp_n2 = compare_ap_ref(pe_n2.result_df, ref_n2, "n2_price0_pe", tol=1e-12)
    d2_us, d3_us = R.dt_to_us(n1_dates[2].to_pydatetime()), R.dt_to_us(n1_dates[3].to_pydatetime())

    pu_n2 = E.PureExposures(pl_n2, "dt", "sym", "close", "fac", ["x1", "x2"])
    pu_n2.run()
    ref_pun2, meta_pun2, _, _ = R.simulate_pure(n2_rows, ["x1", "x2"], "fac")
    cmp_pun2 = compare_ap_ref(pu_n2.result_df, ref_pun2, "n2_price0_pure", tol=1e-12)
    pu_n2_rows = {r["dt_us"]: r for r in pl_res_to_list(pu_n2.result_df)}
    na_sec["n2_price_zero_and_fut_null"] = {
        "pe": {
            "result_rows": pe_n2.result_df.height,
            "day3_n_stocks_denominator": meta_n2[d3_us]["n_stocks_denominator"],
            "day3_n_ols_rows": meta_n2[d3_us]["n_ols_rows"],
            "day3_q1_planned_members_before_fut_drop": meta_n2[d3_us]["q1_before_fut_null_drop"],
            "day3_q1_members_used_after_fut_drop": meta_n2[d3_us]["q1_members_used"],
            "handcheck_vs_ref_passed": cmp_n2["passed"], "max_abs_err_vs_ref": cmp_n2["max_abs_err"],
        },
        "pure": {
            "result_rows": pu_n2.result_df.height,
            "dates_with_all_zero_slopes": [str(R.us_to_dt(d).date()) for d, r in sorted(pu_n2_rows.items())
                                           if r["intercept"] == 0.0 and r["x1"] == 0.0 and r["x2"] == 0.0],
            "day2_x1_expo_nonzero": pu_n2_rows[d2_us]["x1_expo"],
            "day2_portfolio_ret": pu_n2_rows[d2_us]["portfolio_ret"],
            "day3_x1_expo_nonzero": pu_n2_rows[d3_us]["x1_expo"],
            "day3_portfolio_ret": pu_n2_rows[d3_us]["portfolio_ret"],
            "handcheck_vs_ref_passed": cmp_pun2["passed"], "max_abs_err_vs_ref": cmp_pun2["max_abs_err"],
        },
    }

    # N3: NaN conversion & Parquet bridge behavior
    pq_work = Path(args.work_dir) if args.work_dir else Path(os.environ.get("TMPDIR", "/tmp")) / "probe453_nan"
    pq_work.mkdir(parents=True, exist_ok=True)
    pdf_nan = pd.DataFrame({"dt": pd.to_datetime(["2024-01-01", "2024-01-02"]), "v": [1.0, np.nan]})
    pl_from_pd = pl.from_pandas(pdf_nan)
    pdf_pq = pq_work / "pandas_nan.parquet"
    pdf_nan.to_parquet(pdf_pq, index=False)
    pl_from_pd_pq = pl.read_parquet(pdf_pq)
    pl_native_nan = pl.DataFrame({"dt": [datetime(2024, 1, 1), datetime(2024, 1, 2)], "v": [1.0, float("nan")]})
    pl_nat_pq_path = pq_work / "polars_nan.parquet"
    pl_native_nan.write_parquet(pl_nat_pq_path)
    pl_read_nat_pq = pl.read_parquet(pl_nat_pq_path)
    na_sec["nan_conversion_paths"] = {
        "pl_from_pandas_nan_input": {"null_count": int(pl_from_pd["v"].null_count()), "nan_count": int(pl_from_pd["v"].is_nan().sum())},
        "pandas_to_parquet_then_pl_read_parquet": {"null_count": int(pl_from_pd_pq["v"].null_count()), "nan_count": int(pl_from_pd_pq["v"].is_nan().sum())},
        "polars_write_parquet_with_nan_then_pl_read_parquet": {"null_count": int(pl_read_nat_pq["v"].null_count()), "nan_count": int(pl_read_nat_pq["v"].is_nan().sum())},
    }

    # N3a: factor NaN on lowest-ranked stock s00 (Polars input) in PE and Pure
    nf_rows = []
    nfd = pd.bdate_range("2024-05-01", periods=8)
    for i in range(10):
        for t, d in enumerate(nfd):
            p = float(100 + 10 * i + t * (i + 1) + (i * t % 3))
            ex1 = float(math.sin(i + t) + 0.01 * t)
            ex2 = float(math.cos(i - t))
            nf_rows.append({"dt": d.to_pydatetime(), "sym": f"s{i:02d}", "price": p, "factor": float(i),
                            "expos": [ex1, ex2]})
    pdf_nf = rows_to_pdf(nf_rows, ["x1", "x2"], price_alias="close")
    pe_nf_clean = E.PortfolioExposures(pdf_nf, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5, position="l")
    pe_nf_clean.run()
    pl_nf_nan = pl.from_pandas(pdf_nf).with_columns(
        pl.when(pl.col("sym") == "s00").then(pl.lit(float("nan"))).otherwise(pl.col("fac")).alias("fac"))
    pe_nf_nan = E.PortfolioExposures(pl_nf_nan, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5, position="l")
    pe_nf_nan.run()
    # drop s00 entirely counterfactual
    pe_nf_drop = E.PortfolioExposures(pdf_nf[pdf_nf["sym"] != "s00"], "dt", "sym", "close", "fac", ["x1", "x2"], bins=5, position="l")
    pe_nf_drop.run()
    # null s00 factor counterfactual (Polars null)
    pl_nf_null = pl.from_pandas(pdf_nf).with_columns(
        pl.when(pl.col("sym") == "s00").then(None).otherwise(pl.col("fac")).alias("fac"))
    pe_nf_null = E.PortfolioExposures(pl_nf_null, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5, position="l")
    pe_nf_null.run()

    # compute z_x1 on date index 2 (3rd result date) from clean survivors for candidate group check
    # identify exact q1 members by matching x1_expo against all 2-stock subsets of the 10 stocks
    r_df = pe_nf_nan.result_df.sort("dt").to_pandas()
    dt_k = pe_nf_nan.result_df.sort("dt")["dt"][2]
    # z of x1 on date dt_k over all rows in df after drop_nulls (no nulls except fut_ret first date; dt_k is 3rd date -> no fut null)
    subk = pdf_nf[pdf_nf["dt"] == dt_k].copy()
    mu, sd = subk["x1"].mean(), subk["x1"].std(ddof=1)
    zmap = {row["sym"]: (row["x1"] - mu) / sd for _, row in subk.iterrows()}
    import itertools
    obs_expo = float(r_df[r_df["dt"] == dt_k]["x1_expo"].iloc[0])
    best_pairs = sorted(((abs((zmap[a] + zmap[b]) / 2 - obs_expo), (a, b)) for a, b in itertools.combinations(sorted(zmap), 2)), key=lambda x: x[0])
    na_sec["factor_nan_polars_input_pe"] = {
        "n_stocks_per_date": 10, "bins": 5,
        "clean_result_rows": pe_nf_clean.result_df.height,
        "nan_result_rows": pe_nf_nan.result_df.height,
        "clean_x1_expo_date2": float(pe_nf_clean.result_df.sort("dt")["x1_expo"][2]),
        "nan_x1_expo_date2": obs_expo,
        "drop_s00_x1_expo_date2": float(pe_nf_drop.result_df.sort("dt")["x1_expo"][2]),
        "null_s00_x1_expo_date2": float(pe_nf_null.result_df.sort("dt")["x1_expo"][2]),
        "inferred_q1_members_under_nan_input": best_pairs[0][1],
        "inferred_q1_match_abs_err": best_pairs[0][0],
        "clean_vs_nan_max_abs_slope_diff": float(np.max(np.abs(
            pe_nf_clean.result_df.sort("dt")["x1"].to_numpy() - pe_nf_nan.result_df.sort("dt")["x1"].to_numpy()))),
        "max_abs_expo_diff_clean_vs_nan": float(np.max(np.abs(
            pe_nf_clean.result_df.sort("dt")["x1_expo"].to_numpy() - pe_nf_nan.result_df.sort("dt")["x1_expo"].to_numpy()))),
        "note": "clean_x1_expo computed on clean universe; null_s00 equals clean if s00 null row dropped before ranking",
    }

    pu_nf_clean = E.PureExposures(pdf_nf, "dt", "sym", "close", "fac", ["x1", "x2"])
    pu_nf_clean.run()
    pu_nf_nan = E.PureExposures(pl_nf_nan, "dt", "sym", "close", "fac", ["x1", "x2"])
    pu_nf_nan.run()
    pr_pu_nan = pl_res_to_list(pu_nf_nan.result_df)
    max_p_ret_minus_inter = max(abs(r["portfolio_ret"] - r["intercept"]) for r in pr_pu_nan)
    na_sec["factor_nan_polars_input_pure"] = {
        "x1_expo_zero_rows_count": int(sum(1 for r in pr_pu_nan if r["x1_expo"] == 0.0)),
        "total_result_rows": pu_nf_nan.result_df.height,
        "clean_x1_expo_row1": float(pu_nf_clean.result_df.sort("dt")["x1_expo"][1]),
        "nan_x1_expo_row1": pr_pu_nan[1]["x1_expo"],
        "max_abs_portfolio_ret_minus_intercept": max_p_ret_minus_inter,
    }

    # N3b: exposure NaN in Polars input -> LinAlgError SVD did not converge
    pl_ex_nan = pl.from_pandas(pdf_nf).with_columns(
        pl.when(pl.col("sym") == "s00").then(pl.lit(float("nan"))).otherwise(pl.col("x1")).alias("x1"))
    def _run_pl(cls, pl_df):
        def _f():
            o = (E.PortfolioExposures(pl_df, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5)
                 if cls == "pe" else E.PureExposures(pl_df, "dt", "sym", "close", "fac", ["x1", "x2"]))
            o.run()
            return o.result_df.height
        return run_catching(_f)
    na_sec["exposure_nan_polars_input"] = {"pe": _run_pl("pe", pl_ex_nan), "pure": _run_pl("pure", pl_ex_nan)}

    # N3c: price NaN in Polars input -> fut_ret NaN survives drop_nulls -> betas silently zeroed
    pl_pr_nan = pl.from_pandas(pdf_nf).with_columns(
        pl.when((pl.col("sym") == "s00") & (pl.col("dt") == pl.lit(nfd[2].to_pydatetime())))
        .then(pl.lit(float("nan"))).otherwise(pl.col("close")).alias("close"))
    pe_pr_nan = E.PortfolioExposures(pl_pr_nan, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5, position="l")
    pe_pr_nan.run()
    pe_pr_rows = pl_res_to_list(pe_pr_nan.result_df)
    pu_pr_nan = E.PureExposures(pl_pr_nan, "dt", "sym", "close", "fac", ["x1", "x2"])
    pu_pr_nan.run()
    pu_pr_rows = pl_res_to_list(pu_pr_nan.result_df)
    na_sec["price_nan_polars_input"] = {
        "pe_zero_beta_dates": [str(R.us_to_dt(r["dt_us"]).date()) for r in pe_pr_rows if r["x1"] == 0.0 and r["intercept"] == 0.0],
        "pe_zero_portfolio_ret_on_those_dates": all(r["portfolio_ret"] == 0.0 for r in pe_pr_rows if r["x1"] == 0.0 and r["intercept"] == 0.0),
        "pe_result_rows": len(pe_pr_rows),
        "pure_zero_beta_dates": [str(R.us_to_dt(r["dt_us"]).date()) for r in pu_pr_rows if r["x1"] == 0.0 and r["intercept"] == 0.0],
        "pure_result_rows": len(pu_pr_rows),
    }

    results["sections"]["null_nan_boundaries"] = na_sec

    # =========================================================================
    # Section 5: degenerate cross-sections, collinearity, industry, row/join alignment
    # =========================================================================
    db = {}
    # constant exposure on all dates
    pdf_const = pdf_d.copy()
    pdf_const["xconst"] = 1.0
    db["constant_exposure_all_dates"] = {
        "pe": run_catching(lambda: _run_ap_obj(E.PortfolioExposures(pdf_const, "dt", "sym", "close", "fac", ["x1", "xconst"], bins=5))),
        "pure": run_catching(lambda: _run_ap_obj(E.PureExposures(pdf_const, "dt", "sym", "close", "fac", ["x1", "xconst"]))),
    }
    # constant exposure on just ONE date
    pdf_const1 = pdf_d.copy()
    d_one = pdf_d["dt"].sort_values().unique()[4]
    pdf_const1.loc[pdf_const1["dt"] == d_one, "x1"] = 5.0
    db["constant_exposure_single_date"] = {
        "pe": run_catching(lambda: _run_ap_obj(E.PortfolioExposures(pdf_const1, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5))),
        "pure": run_catching(lambda: _run_ap_obj(E.PureExposures(pdf_const1, "dt", "sym", "close", "fac", ["x1", "x2"]))),
    }
    # single stock per cross-section
    pdf_1s = pdf_d[pdf_d["sym"] == "s00"].copy()
    db["one_stock_cross_section"] = {
        "pe": run_catching(lambda: _run_ap_obj(E.PortfolioExposures(pdf_1s, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5))),
        "pure": run_catching(lambda: _run_ap_obj(E.PureExposures(pdf_1s, "dt", "sym", "close", "fac", ["x1", "x2"]))),
    }
    # n_stocks=4, bins=5 -> quantile 5 never assigned by floor(pos*bins/n)+1 formula
    pdf_4s = pdf_d[pdf_d["sym"].isin(["s00", "s01", "s02", "s03"])].copy()
    # remove first-date fut null differences? PE drops first date via fut_ret null, remaining dates n_stocks=4
    pe_4s_s = run_catching(lambda: _run_ap_obj(E.PortfolioExposures(pdf_4s, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5, position="s")))
    pe_4s_ls = run_catching(lambda: _run_ap_obj(E.PortfolioExposures(pdf_4s, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5, position="ls")))
    pe_4s_l = run_catching(lambda: _run_ap_obj(E.PortfolioExposures(pdf_4s, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5, position="l")))
    o_4_l = E.PortfolioExposures(pdf_4s, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5, position="l")
    o_4_l.run()
    o_4_ls = E.PortfolioExposures(pdf_4s, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5, position="ls")
    o_4_ls.run()
    db["bins5_with_4_stocks"] = {
        "l": pe_4s_l, "s": pe_4s_s, "ls": pe_4s_ls,
        "ls_equals_l_max_abs_diff": float(np.max(np.abs(o_4_l.result_df["portfolio_ret"].to_numpy() - o_4_ls.result_df["portfolio_ret"].to_numpy()))),
    }
    # also n_stocks=3 bins=5 position='s'

    # exact collinear exposure x4 = 2*x1 (integer x1 -> exact float)
    pdf_col = pdf_d.copy()
    pdf_col["xcol"] = 2.0 * pdf_col["x1"]
    rows_col = [dict(r, expos=[r["expos"][0], r["expos"][1], 2.0 * r["expos"][0]]) for r in rows_d]
    pe_col = E.PortfolioExposures(pdf_col, "dt", "sym", "close", "fac", ["x1", "x2", "xcol"], bins=5, position="l")
    pe_col.run()
    ref_col, _ = R.simulate_pe(rows_col, ["x1", "x2", "xcol"], rebalance_period=1, bins=5, position="l")
    cmp_col = compare_ap_ref(pe_col.result_df, ref_col, "exact_collinear_pe", tol=1e-12)
    db["exact_collinear_xcol_eq_2x1"] = {
        "handcheck_vs_min_norm_ref": cmp_col,
        "mean_abs_beta_x1_minus_beta_xcol": float(np.mean(np.abs(
            pe_col.result_df["x1"].to_numpy() - pe_col.result_df["xcol"].to_numpy()))),
        "max_abs_beta_x1": float(np.max(np.abs(pe_col.result_df["x1"].to_numpy()))),
    }
    pu_col = E.PureExposures(pdf_col, "dt", "sym", "close", "fac", ["x1", "x2", "xcol"])
    pu_col.run()
    ref_pcol, _, _, _ = R.simulate_pure(rows_col, ["x1", "x2", "xcol"], "fac")
    cmp_pcol = compare_ap_ref(pu_col.result_df, ref_pcol, "exact_collinear_pure", tol=1e-12)
    db["exact_collinear_xcol_eq_2x1"]["pure_handcheck_vs_min_norm_ref"] = cmp_pcol

    # near-collinear instability (eps=1e-7)
    rng_nc = np.random.RandomState(123)
    nc_rows = []
    for t in range(6):
        z1 = rng_nc.randn(80)
        for i in range(80):
            dt = pd.Timestamp("2024-01-01") + pd.Timedelta(days=t)
            nc_rows.append({"dt": dt.to_pydatetime(), "sym": f"s{i:03d}",
                            "price": float(100 + 10 * rng_nc.rand() + 5 * t + z1[i]),
                            "factor": float(z1[i] + rng_nc.randn() * 0.2),
                            "expos": [float(z1[i]), float(z1[i] + rng_nc.randn() * 1e-7)]})
    pdf_nc = rows_to_pdf(nc_rows, ["x1", "x2"], price_alias="close")
    pe_nc = E.PortfolioExposures(pdf_nc, "dt", "sym", "close", "fac", ["x1", "x2"], bins=5, position="l")
    pe_nc.run()
    ref_nc, _ = R.simulate_pe(nc_rows, ["x1", "x2"], rebalance_period=1, bins=5, position="l")
    cmp_nc = compare_ap_ref(pe_nc.result_df, ref_nc, "near_collinear_pe", tol=1e-12)
    ap_nc_rows = pl_res_to_list(pe_nc.result_df)
    ref_nc_max_beta = max(max(abs(r["x1"]), abs(r["x2"])) for r in ref_nc)
    ap_nc_max_beta = max(max(abs(r["x1"]), abs(r["x2"])) for r in ap_nc_rows)

    pu_nc = E.PureExposures(pdf_nc, "dt", "sym", "close", "fac", ["x1", "x2"])
    pu_nc.run()
    ref_pnc, _, _, _ = R.simulate_pure(nc_rows, ["x1", "x2"], "fac")
    cmp_pnc = compare_ap_ref(pu_nc.result_df, ref_pnc, "near_collinear_pure", tol=1e-12)
    ap_pnc_rows = pl_res_to_list(pu_nc.result_df)
    ref_pnc_max_beta = max(max(abs(r["x1"]), abs(r["x2"])) for r in ref_pnc)
    ap_pnc_max_beta = max(max(abs(r["x1"]), abs(r["x2"])) for r in ap_pnc_rows)
    # Pure solver-level sweep: pinv(XtX) @ X^T y vs np.linalg.lstsq(X, y) (rcond=None)
    rng_sw = np.random.RandomState(0)
    sweep = {}
    for eps_s in [1e-5, 1e-6, 1e-7, 1e-8]:
        m_d = 0.0
        for _t in range(200):
            x1_s = rng_sw.randn(60)
            x2_s = x1_s + rng_sw.randn(60) * eps_s
            y_s = 0.01 + 0.02 * x1_s - 0.01 * x2_s + rng_sw.randn(60) * 1e-3
            z1_s = (x1_s - x1_s.mean()) / x1_s.std(ddof=1)
            z2_s = (x2_s - x2_s.mean()) / x2_s.std(ddof=1)
            X_s = np.column_stack([np.ones(60), z1_s, z2_s])
            b_ap = np.linalg.pinv(X_s.T @ X_s) @ (X_s.T @ y_s)
            b_ls = np.linalg.lstsq(X_s, y_s, rcond=None)[0]
            m_d = max(m_d, float(np.max(np.abs(b_ap - b_ls))))
        sweep[str(eps_s)] = m_d
    db["pinv_XtX_vs_lstsq_solver_sweep_max_beta_diff_over_200_trials"] = sweep
    db["near_collinear_eps_1e_7"] = {
        "pe": {"handcheck_max_abs_err_vs_min_norm": cmp_nc["max_abs_err"], "top_err_cols": cmp_nc["max_err_by_col_top5"], "max_abs_portfolio_ret_diff_vs_ref": max(abs(a["portfolio_ret"] - r["portfolio_ret"]) for a, r in zip(ap_nc_rows, ref_nc)),
               "ap_max_abs_beta_x1_x2": ap_nc_max_beta, "ref_min_norm_max_abs_beta_x1_x2": ref_nc_max_beta,
               "ap_portfolio_cum_ret_last": ap_nc_rows[-1]["portfolio_cum_ret"],
               "ref_min_norm_portfolio_cum_ret_last": ref_nc[-1]["portfolio_cum_ret"],
               "sample_first2_betas_ap": [{"x1": r["x1"], "x2": r["x2"]} for r in ap_nc_rows[:2]],
               "sample_first2_betas_ref": [{"x1": r["x1"], "x2": r["x2"]} for r in ref_nc[:2]]},
        "pure": {"handcheck_max_abs_err_vs_min_norm": cmp_pnc["max_abs_err"], "top_err_cols": cmp_pnc["max_err_by_col_top5"], "max_abs_portfolio_ret_diff_vs_ref": max(abs(a["portfolio_ret"] - r["portfolio_ret"]) for a, r in zip(ap_pnc_rows, ref_pnc)),
                 "ap_max_abs_beta_x1_x2": ap_pnc_max_beta, "ref_min_norm_max_abs_beta_x1_x2": ref_pnc_max_beta,
                 "ap_fac_cum_ret_last": ap_pnc_rows[-1]["fac_cum_ret"],
                 "ref_min_norm_fac_cum_ret_last": ref_pnc[-1]["fac_cum_ret"],
                 "sample_first3_betas_ap": [{"x1": r["x1"], "x2": r["x2"], "portfolio_ret": r["portfolio_ret"]} for r in ap_pnc_rows[:3]]},
    }

    # Industry cases
    ind_sec = {}
    pdf_indstr = pdf_d.copy()
    pdf_indstr["ind_str"] = [f"I{int(s[-2:]) % 4}" for s in pdf_d["sym"]]
    ind_sec["string_industry_in_exposure_cols"] = run_catching(
        lambda: _run_ap_obj(E.PortfolioExposures(pdf_indstr, "dt", "sym", "close", "fac", ["ind_str", "x1"], bins=5)))

    # Industry missing values in dummies -> init drop_nulls drops rows
    pdf_indnull = pdf_d.copy()
    dummies = pd.get_dummies(pdf_indnull["ind_str"] if "ind_str" in pdf_indnull else ["I" + str(int(s[-2:]) % 4) for s in pdf_indnull["sym"]], dtype=float)
    pdf_indnull = pd.concat([pdf_d.reset_index(drop=True), dummies.reset_index(drop=True)], axis=1)
    ind_cols = list(dummies.columns)
    # set 5% of dummy cells on industry I1 to NaN in a pattern that makes all dummies NaN on selected rows -> drop_nulls row loss
    rows_ind_null = []
    for idx, r in pdf_indnull.iterrows():
        ind_name = f"I{int(r['sym'][-2:]) % 4}"
        exvals = [float(r[c]) for c in ind_cols] + [float(r["x1"])]
        if r["sym"] in ("s01", "s05") and pd.Timestamp(r["dt"]) in (pdf_d["dt"].sort_values().unique()[2], pdf_d["dt"].sort_values().unique()[3]):
            exvals[0] = None  # make one dummy null -> drop_nulls drops whole row
        rows_ind_null.append({"dt": pd.Timestamp(r["dt"]).to_pydatetime(), "sym": r["sym"],
                              "price": float(r["close"]), "factor": float(r["fac"]), "expos": exvals})
    ind_ex_cols = ind_cols + ["x1"]
    pdf_in_new = pd.DataFrame({
        "dt": [r["dt"] for r in rows_ind_null], "sym": [r["sym"] for r in rows_ind_null],
        "close": [r["price"] for r in rows_ind_null], "fac": [r["factor"] for r in rows_ind_null],
        **{c: [r["expos"][j] for r in rows_ind_null] for j, c in enumerate(ind_ex_cols)},
    })
    pe_indnull = E.PortfolioExposures(pdf_in_new, "dt", "sym", "close", "fac", ind_ex_cols, bins=5, position="l")
    pe_indnull.run()
    ind_sec["null_industry_dummy_cell_dropped_in_init"] = {
        "input_rows": len(pdf_in_new), "self_base_df_rows_after_init_drop_nulls": pe_indnull.base_df.height,
        "dropped_rows": len(pdf_in_new) - pe_indnull.base_df.height,
    }

    # One industry missing (0 stocks) on ONE date -> its dummy constant 0 -> z=NaN -> whole run LinAlgError
    pdf_indmiss = pdf_d.copy()
    inds_all = ["I0", "I1", "I2", "I3", "I4"]
    ind_series = [inds_all[int(s[-2:]) % 5] for s in pdf_indmiss["sym"]]
    dm = pd.get_dummies(pd.Series(ind_series), dtype=float)
    pdf_indmiss = pd.concat([pdf_d.reset_index(drop=True), dm.reset_index(drop=True)], axis=1)
    # on one date drop all I4 stocks by setting a shared exposure dummy? If set I4 dummy null it gets dropped ->
    # make I4 absent on one date by setting exposure "x_ind0" null? Simpler: set one style exposure null for ALL I4 rows on one date
    target_dt = pdf_indmiss["dt"].sort_values().unique()[3]
    i4_mask = (pdf_indmiss["sym"].apply(lambda s: inds_all[int(s[-2:]) % 5] == "I4")) & (pdf_indmiss["dt"] == target_dt)
    pdf_indmiss.loc[i4_mask, "x1"] = None
    icols = list(dm.columns)
    ind_sec["one_industry_absent_on_single_date"] = run_catching(
        lambda: _run_ap_obj(E.PortfolioExposures(pdf_indmiss, "dt", "sym", "close", "fac", icols + ["x1"], bins=5)))
    # note x3 in exposure_cols dropped via null in init; I4 dummy stays 0 for remaining stocks on that date -> I4 dummy constant 0 on that date

    # All-K equal-count dummies (collinear after z-score) and unequal-count
    for label, ind_map in [("equal_size_3_industries", {i: i % 3 for i in range(12)}),
                           ("unequal_size_3_industries", {i: (0 if i < 6 else (1 if i < 10 else 2)) for i in range(12)})]:
        dm2 = pd.get_dummies(pd.Series([f"I{ind_map[int(s[-2:])]}" for s in pdf_d["sym"]]), dtype=float)
        pdf_dk = pd.concat([pdf_d.reset_index(drop=True), dm2.reset_index(drop=True)], axis=1)
        kcols = list(dm2.columns)
        pk = E.PortfolioExposures(pdf_dk, "dt", "sym", "close", "fac", kcols + ["x1"], bins=5, position="l")
        pk.run()
        ind_sec[label] = {
            "n_rows": pk.result_df.height,
            "first_row_intercept_and_dummy_betas": {c: float(pk.result_df[c][0]) for c in ["intercept"] + kcols},
            "first_row_dummy_betas_sum": float(sum(pk.result_df[c][0] for c in kcols)),
            "first_row_dummy_expos_sum": float(sum(pk.result_df[f"{c}_expo"][0] for c in kcols)),
        }

    # Industry active weight vs z_expo illustration: compare indA_expo with true active weight share difference
    # Using equal_size case from above
    k0 = kcols[0]
    ap_ex = float(pk.result_df[f"{k0}_expo"][0])
    ind_sec["equal_size_3_industries"]["note_z_dummy_exposure_not_weight_share"] = (
        "f_expo is mean of z-scored 0/1 dummy over selected quantile, not portfolio weight share in industry")

    # preprocess_for_neutralization (APr_utils) None category handling comparison (static context for #406 rules)
    from alphapurify.APr_utils import preprocess_for_neutralization
    pl_neut_in = pl.DataFrame({
        "datetime": [datetime(2024, 1, 1)] * 4,
        "code": ["a", "b", "c", "d"],
        "fac": [0.1, 0.2, 0.3, 0.4],
        "ind": ["A", "B", None, "A"],
    })
    df_np_out, xcols_np = preprocess_for_neutralization(pl_neut_in, "fac", [], dummy_cols=["ind"], scale_X=False)
    ind_sec["aprp_preprocess_for_neutralization_None_industry"] = {
        "input_rows": pl_neut_in.height, "output_rows": len(df_np_out),
        "xcols": xcols_np,
        "row_for_None_industry_dummy_sum": float(df_np_out.loc[df_np_out["code"] == "c", xcols_np].sum(axis=1).iloc[0]),
        "source_citation": "alphapurify/APr_utils.py:1156-1164",
    }
    db["industry"] = ind_sec

    # Row order, duplicate keys, _row_id / join back
    row_sec = {"_row_id_in_Exposures_py": results["meta"]["source_static_counts"]["_row_id_occurrences_in_Exposures_py"]}
    outs_shuf = []
    for seed in range(20):
        shuf = pdf_d.sample(frac=1.0, random_state=seed).reset_index(drop=True)
        o = E.PortfolioExposures(shuf, "dt", "sym", "close", "fac", EXPO3, bins=5, position="l")
        o.run()
        outs_shuf.append(pl_res_to_list(o.result_df))
    max_shuf_diff = max(max(abs(outs_shuf[s][i]["portfolio_ret"] - outs_shuf[0][i]["portfolio_ret"]) for i in range(len(outs_shuf[0])))
                        for s in range(1, 20))
    row_sec["row_order_shuffle_20_permutations_max_port_ret_diff_unique_factor"] = max_shuf_diff

    # tied factors shuffle 20 permutations
    pdf_tie = pdf_d.copy()
    pdf_tie["fac"] = np.floor(pdf_tie["fac"] / 2.0)
    tie_outs = []
    for seed in range(20):
        shuf = pdf_tie.sample(frac=1.0, random_state=seed).reset_index(drop=True)
        o = E.PortfolioExposures(shuf, "dt", "sym", "close", "fac", EXPO3, bins=5, position="l")
        o.run()
        tie_outs.append(pl_res_to_list(o.result_df))
    row_sec["row_order_shuffle_20_permutations_max_port_ret_diff_tied_factor"] = max(
        max(abs(tie_outs[s][i]["portfolio_ret"] - tie_outs[0][i]["portfolio_ret"]) for i in range(len(tie_outs[0])))
        for s in range(1, 20))

    # duplicate (symbol, date) keys
    pdf_dup = pd.concat([pdf_d, pdf_d.iloc[:24]], ignore_index=True)
    pe_dup = E.PortfolioExposures(pdf_dup, "dt", "sym", "close", "fac", EXPO3, bins=5, position="l")
    pe_dup.run()
    pe_clean = E.PortfolioExposures(pdf_d, "dt", "sym", "close", "fac", EXPO3, bins=5, position="l")
    pe_clean.run()
    dup_dups = int(pdf_d.duplicated(subset=["sym", "dt"]).sum())
    row_sec["duplicate_symbol_date_rows"] = {
        "input_rows_clean": len(pdf_d), "input_rows_with_duplicates": len(pdf_dup),
        "duplicated_keys_added": 24, "ap_raises_on_duplicate_keys": False,
        "result_rows_clean": pe_clean.result_df.height, "result_rows_dup": pe_dup.result_df.height,
        "max_abs_port_ret_diff_vs_clean": float(np.max(np.abs(
            pe_dup.result_df["portfolio_ret"].to_numpy() - pe_clean.result_df["portfolio_ret"].to_numpy()))),
    }

    # join back on trade_date: raw dtype mismatch + fan-out after cast
    orig_pl = pl.from_pandas(pdf_d)
    res_pl = pe_clean.result_df.select(["dt", "portfolio_ret"])
    try:
        orig_pl.join(res_pl, on="dt", how="left")
        join_dtype_err = None
    except Exception as ex:
        join_dtype_err = {"exc_type": type(ex).__name__, "exc_msg": str(ex)[:200]}
    cast_join = orig_pl.with_columns(pl.col("dt").cast(pl.Datetime("us"))).join(res_pl, on="dt", how="left")
    row_sec["join_back_to_panel"] = {
        "result_grain": "one row per trade_date (date-level summary; no symbol or _row_id column)",
        "result_columns_for_join_test": ["dt", "portfolio_ret"],
        "direct_join_original_pl_from_pandas_dtype": join_dtype_err,
        "orig_pl_dt_dtype": str(orig_pl.schema["dt"]),
        "result_dt_dtype": str(res_pl.schema["dt"]),
        "after_casting_left_date_to_Datetime_us_row_count": cast_join.height,
        "input_left_row_count": orig_pl.height,
        "unique_non_null_portfolio_ret_per_date_after_broadcast": int(cast_join.group_by("dt").agg(pl.col("portfolio_ret").n_unique())["portfolio_ret"].max()),
    }
    db["row_alignment_and_join"] = row_sec

    # upstream test file broken assertion static check (tests/test_Exposures.py has assert not res.empty on object)
    has_empty_attr = hasattr(E.PureExposures, "empty")
    db["pure_exposures_has_empty_attribute"] = has_empty_attr
    results["sections"]["degenerate_collinear_industry_alignment"] = db

    # =========================================================================
    # Section 6: corr outputs vs report §2.5 f_k pairwise correlation
    # =========================================================================
    cr_sec = {}
    # (1) Price invariance: change all prices drastically -> corr_df & corr_matrix unchanged
    pu_c1 = E.PureExposures(pdf_d, "dt", "sym", "close", "fac", EXPO3)
    pu_c1.run()
    pdf_d_alt = pdf_d.copy()
    # completely different prices (reverse permuted price levels across stocks & days)
    pdf_d_alt["close"] = np.random.default_rng(999).uniform(5.0, 500.0, size=len(pdf_d))
    # ensure no zero prices and positive
    pu_c2 = E.PureExposures(pdf_d_alt, "dt", "sym", "close", "fac", EXPO3)
    pu_c2.run()
    cm_diff = float(np.max(np.abs(pu_c1.corr_matrix.values - pu_c2.corr_matrix.values)))
    cdf_diff = float(np.max(np.abs(pu_c1.corr_df.drop(columns=["dt"]).values - pu_c2.corr_df.drop(columns=["dt"]).values)))
    # also compute pairwise time-series corr of result_df slope columns for both panels
    slope_corr_c1 = float(np.corrcoef(pu_c1.result_df["x1"].to_numpy(), pu_c1.result_df["x2"].to_numpy())[0, 1])
    slope_corr_c2 = float(np.corrcoef(pu_c2.result_df["x1"].to_numpy(), pu_c2.result_df["x2"].to_numpy())[0, 1])
    cr_sec["price_change_invariance"] = {
        "max_abs_diff_in_corr_matrix": cm_diff,
        "max_abs_diff_in_corr_df": cdf_diff,
        "time_series_corr_of_slope_cols_x1_x2_panel1": slope_corr_c1,
        "time_series_corr_of_slope_cols_x1_x2_panel2": slope_corr_c2,
        "abs_diff_of_slope_corr_between_panels": abs(slope_corr_c1 - slope_corr_c2),
    }

    # (2) Constructed counterexample: pooled cross-sectional corr(x1,x2) ~ +0.95 while
    # time-series corr of their slope series corr_t(result.x1, result.x2) ~ target (e.g. near 0 or negative).
    nS_c, nT_c = 60, 60
    rng_c = np.random.default_rng(20261226)
    u = rng_c.normal(size=nS_c)
    u = (u - u.mean()) / u.std(ddof=1)
    v = rng_c.normal(size=nS_c)
    # make v orthogonal to u
    v = v - (v @ u) * u / (u @ u)
    v = (v - v.mean()) / v.std(ddof=1)
    rho_target = 0.95
    x1_vec = u
    x2_vec = rho_target * u + math.sqrt(1 - rho_target ** 2) * v
    # center & standardize both exactly like numpy for constructing target slopes
    x2_vec = (x2_vec - x2_vec.mean()) / x2_vec.std(ddof=1)
    # Choose prices recursively so AP's fut_ret = p_{u-1}/p_u - 1 equals exact target
    # cross-sectional OLS realization on constant z-scored [x1, x2] -> slopes exactly target_b1, target_b2.
    target_b1 = 0.002 * np.sin(np.arange(nT_c) * 0.5)
    target_b2 = -0.002 * np.sin(np.arange(nT_c) * 0.5) + 0.0001 * np.cos(np.arange(nT_c) * 0.9)
    z1_vec = (x1_vec - x1_vec.mean()) / x1_vec.std(ddof=1)
    z2_vec = (x2_vec - x2_vec.mean()) / x2_vec.std(ddof=1)
    Xz = np.column_stack([np.ones(nS_c), z1_vec, z2_vec])
    # Build price matrix forward from desired fut_ret[u] = p_{u-1}/p_u - 1 => p_u = p_{u-1}/(1+fut_ret[u])
    # Desired fut_ret at row t (u=t) = Xz @ [alpha_t, b1_t, b2_t]; note AP at label date t uses p_{t-1}/p_t-1
    # so setting p_t = p_{t-1}/(1+fut_ret_target_t) makes AP's fut_ret AT label t equal target exactly!
    rows_ce = []
    fr_target = np.zeros((nT_c, nS_c))
    for t in range(1, nT_c):
        fr_target[t, :] = Xz @ np.array([0.001, target_b1[t], target_b2[t]])
    pm = np.zeros((nT_c, nS_c))
    pm[0, :] = 100.0
    for t in range(1, nT_c):
        pm[t, :] = pm[t - 1, :] / (1.0 + fr_target[t, :])
    for i in range(nS_c):
        for t in range(nT_c):
            rows_ce.append({
                "dt": (pd.Timestamp("2023-01-02") + pd.Timedelta(days=t)).to_pydatetime(),
                "sym": f"s{i:03d}", "close": float(pm[t, i]), "fac": float(x1_vec[i] + 0.05 * math.sin(t * 0.7)),
                "x1": float(x1_vec[i]), "x2": float(x2_vec[i]),
            })
    pdf_ce = pd.DataFrame(rows_ce)
    pu_ce = E.PureExposures(pdf_ce, "dt", "sym", "close", "fac", ["x1", "x2"])
    pu_ce.run()
    ap_corr_matrix_val = float(pu_ce.corr_matrix.loc["x1", "x2"])
    ap_corr_df_mean_val = float(pu_ce.corr_df["x1"].mean())
    slope_corr_ts = float(np.corrcoef(pu_ce.result_df["x1"].to_numpy(), pu_ce.result_df["x2"].to_numpy())[0, 1])
    cr_sec["numeric_counterexample_exposure_corr_vs_slope_ts_corr"] = {
        "n_stocks": nS_c, "n_dates": nT_c,
        "corr_matrix_x1_x2_pooled_exposure_level_corr": ap_corr_matrix_val,
        "corr_df_x1_mean_cross_sectional_corr_fac_x1": ap_corr_df_mean_val,
        "time_series_corr_of_result_slope_columns_x1_x2": slope_corr_ts,
        "explanation": "corr_matrix is pooled Pearson over stacked per-date z-scored levels; slope time-series corr is over dates of OLS betas; report §2.5 ξ is pairwise Pearson over dates of forward-return Step2 slopes f_k.",
    }
    results["sections"]["correlations_vs_f_k"] = cr_sec

    # =========================================================================
    # Section 7: performance, peak RSS, files (fresh subprocesses)
    # =========================================================================
    bench_sec = {}
    if not args.skip_bench:
        wdir = Path(args.work_dir) if args.work_dir else Path("/tmp/probe-453-bench")
        wdir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PROBE453_AP_SRC"] = str(ap_src_path)
        for label, kind, batch in [
            ("pe_1alpha_20expo", "pe", 1),
            ("pure_1alpha_20expo", "pure", 1),
            ("pe_20alpha_20expo_batch", "pe", 20),
            ("pure_20alpha_20expo_batch", "pure", 20),
        ]:
            cmd = [sys.executable, str(Path(__file__).resolve()),
                   "--ap-src", str(ap_src_path), "--out", str(wdir / "unused.json"),
                   "--work-dir", str(wdir / label),
                   "--bench-child", "--kind", kind, "--n-alpha-batch", str(batch)]
            t0 = time.perf_counter()
            proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=900)
            wall = time.perf_counter() - t0
            if proc.returncode != 0:
                bench_sec[label] = {"status": "failed", "returncode": proc.returncode, "stderr_tail": proc.stderr[-2000:]}
            else:
                line = [l for l in proc.stdout.splitlines() if l.startswith("BENCH_JSON=")][-1]
                info = json.loads(line[len("BENCH_JSON="):])
                info["subprocess_wall_time_s_including_imports_and_pandas_build"] = wall
                info["peak_rss_mb"] = info["child_maxrss_bytes"] / (1024 ** 2)
                # clean up generated parquet files from bench work dir to avoid leaving big scratch clutter?
                # Keep sizes in results; delete files to keep disk tidy
                for p in (wdir / label).glob("*.parquet"):
                    p.unlink()
                try:
                    (wdir / label).rmdir()
                except OSError:
                    pass
                bench_sec[label] = info
    results["sections"]["performance"] = bench_sec

    # summary gate: hand-check passes & key expected-failure evidence verified
    hc_all_pass = all(c["passed"] for c in hc["configs"]) and all(c["passed"] for c in hc["pure_corr_checks"])
    tc_all_pass = all(m["pe_ref_check_passed"] and m["pure_ref_check_passed"] for m in ta["mapping_table"])
    results["summary"] = {
        "handcheck_all_configs_pass_tol_1e_12": hc_all_pass,
        "handcheck_n_configs": len(hc["configs"]),
        "handcheck_max_abs_err_overall": max(c["max_abs_err"] for c in hc["configs"]),
        "time_alignment_all_handchecks_pass": tc_all_pass,
        "selftest_pass": sec_selftest["passed"],
        "main_conclusion": "建议继续禁用（维持 #405 §2.6 首版排除裁决，当前准入白名单为空集）",
    }
    expected_evidence = {
        "constant_exposure_pe_linalg_error": db["constant_exposure_all_dates"]["pe"].get("exc_type") == "LinAlgError",
        "constant_exposure_pure_linalg_error": db["constant_exposure_all_dates"]["pure"].get("exc_type") == "LinAlgError",
        "constant_exposure_single_date_kills_run": db["constant_exposure_single_date"]["pe"].get("exc_type") == "LinAlgError" and db["constant_exposure_single_date"]["pure"].get("exc_type") == "LinAlgError",
        "one_stock_cross_section_schema_error": db["one_stock_cross_section"]["pe"].get("exc_type") == "SchemaError" and db["one_stock_cross_section"]["pure"].get("exc_type") == "SchemaError",
        "bins5_4stocks_s_empty_ls_equals_l": db["bins5_with_4_stocks"]["s"]["value"]["height"] == 0 and db["bins5_with_4_stocks"]["ls_equals_l_max_abs_diff"] < 1e-15,
        "exact_collinear_within_tol_1e_12": db["exact_collinear_xcol_eq_2x1"]["handcheck_vs_min_norm_ref"]["passed"] and db["exact_collinear_xcol_eq_2x1"]["pure_handcheck_vs_min_norm_ref"]["passed"],
        "near_collinear_beta_explosion_gt_10000": db["near_collinear_eps_1e_7"]["pe"]["ap_max_abs_beta_x1_x2"] > 10000 and db["near_collinear_eps_1e_7"]["pure"]["ap_max_abs_beta_x1_x2"] > 10000,
        "string_industry_invalid_op": db["industry"]["string_industry_in_exposure_cols"].get("exc_type") == "InvalidOperationError",
        "null_industry_dropped_4_rows": db["industry"]["null_industry_dummy_cell_dropped_in_init"]["dropped_rows"] == 4,
        "industry_absent_one_date_crashes": db["industry"]["one_industry_absent_on_single_date"].get("exc_type") == "LinAlgError",
        "duplicate_keys_silent_and_distort": row_sec["duplicate_symbol_date_rows"]["max_abs_port_ret_diff_vs_clean"] > 1e-3 and not row_sec["duplicate_symbol_date_rows"]["ap_raises_on_duplicate_keys"],
        "join_back_dtype_schema_error": row_sec["join_back_to_panel"]["direct_join_original_pl_from_pandas_dtype"]["exc_type"] == "SchemaError",
        "corr_matrix_price_invariant_0_diff": cr_sec["price_change_invariance"]["max_abs_diff_in_corr_matrix"] == 0.0 and cr_sec["price_change_invariance"]["max_abs_diff_in_corr_df"] == 0.0,
        "corr_counterexample_far_apart": abs(cr_sec["numeric_counterexample_exposure_corr_vs_slope_ts_corr"]["corr_matrix_x1_x2_pooled_exposure_level_corr"] - cr_sec["numeric_counterexample_exposure_corr_vs_slope_ts_corr"]["time_series_corr_of_result_slope_columns_x1_x2"]) > 1.5,
        "pe_nan_factor_in_top_q1": list(na_sec["factor_nan_polars_input_pe"]["inferred_q1_members_under_nan_input"]) == ["s00", "s09"] and na_sec["factor_nan_polars_input_pe"]["inferred_q1_match_abs_err"] < 1e-12,
        "pure_nan_factor_expos_zeroed": na_sec["factor_nan_polars_input_pure"]["x1_expo_zero_rows_count"] == na_sec["factor_nan_polars_input_pure"]["total_result_rows"] and na_sec["factor_nan_polars_input_pure"]["max_abs_portfolio_ret_minus_intercept"] == 0.0,
        "exposure_nan_polars_linalg_crash": na_sec["exposure_nan_polars_input"]["pe"].get("exc_type") == "LinAlgError" and na_sec["exposure_nan_polars_input"]["pure"].get("exc_type") == "LinAlgError",
        "pure_daily_ov_off_schema_error": ov_sec["daily"]["pure"]["off"].get("exc_type") == "SchemaError",
        "negative_fac_shift_look_ahead": ta["negative_fac_shift"]["proves_row_u_gets_raw_factor_u_plus_1"],
        "n1_shift_skips_dropped_null_row": na_sec["n1_exposure_null_row_drop"]["proves_shift_skips_dropped_row"],
    }
    expected_evidence = {k: bool(v) for k, v in expected_evidence.items()}
    results["summary"]["expected_evidence_checks"] = expected_evidence
    all_ok = bool(hc_all_pass and tc_all_pass and sec_selftest["passed"] and all(expected_evidence.values()))
    results["summary"]["expected_evidence_all_pass"] = all(expected_evidence.values())
    results["summary"]["script_exit_success"] = bool(all_ok)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("SUMMARY_JSON=" + json.dumps(results["summary"], ensure_ascii=False, default=str))
    if not all_ok:
        sys.exit(1)


def pdf_for_tc(rows_tc, price_col):
    # rows_tc has "price" (=open), "open", "close"; select desired price_col into "close" alias for AP
    return pd.DataFrame({
        "dt": [r["dt"] for r in rows_tc], "sym": [r["sym"] for r in rows_tc],
        price_col: [r[price_col] for r in rows_tc],
        "fac": [r["factor"] for r in rows_tc],
        "x1": [r["expos"][0] for r in rows_tc], "x2": [r["expos"][1] for r in rows_tc],
    })


def _run_ap_obj(obj):
    obj.run()
    r = obj.result_df
    return {"height": r.height, "width": r.width, "nonzero_portfolio_ret_rows": int((r["portfolio_ret"] != 0).sum()) if r.height else 0}


if __name__ == "__main__":
    main()
