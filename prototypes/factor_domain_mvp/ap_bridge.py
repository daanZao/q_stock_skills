"""THROWAWAY PROTOTYPE (#454) outer launcher for AlphaPurify isolated subprocess bridge."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import numpy as np
import polars as pl


def run_ap_auxiliary(report_dir: Path, input_dir: Path, snapshot_matrices_top: dict, ap_python: str | None = None) -> dict:
    if not ap_python:
        ap_python = os.environ.get("AP_PYTHON", "")
    if not ap_python or not Path(ap_python).exists():
        return {"status": "not_run", "reason": "未指定 --ap-python / AP_PYTHON 隔离解释器"}
    ap_out = report_dir / "ap_auxiliary"
    ap_out.mkdir(parents=True, exist_ok=True)

    # Build complete market trading-day grid from index_daily (000905 dates within dev input window).
    idx = pl.read_parquet(Path(input_dir) / "index_daily.parquet")
    all_dates = sorted(d for d in idx.filter(pl.col("index_code") == "000905")["trade_date"].unique().to_list() if d <= "20170428")
    # Grid stocks: union of codes present in window.
    daily = pl.read_parquet(Path(input_dir) / "daily.parquet", columns=["trade_date", "stock_code", "open"])
    grid_dates = pl.DataFrame({"trade_date": all_dates})
    grid_codes = pl.DataFrame({"stock_code": sorted(daily["stock_code"].unique().to_list())})
    full_grid = grid_dates.join(grid_codes, how="cross")
    # Anchor open prices per (date, stock); missing bar rows remain null (never forward-filled).
    full_grid = full_grid.join(daily, on=["trade_date", "stock_code"], how="left")
    assert len(all_dates) > 0 and max(all_dates) <= "20170428" and max(all_dates) < "20220104"

    # Map factor matrix onto full grid using (date, code) -> factor value.
    fids = list(snapshot_matrices_top.keys())[:8]
    first_dates = sorted(daily["trade_date"].unique().to_list())
    didx = {d: i for i, d in enumerate(first_dates)}
    codes_sorted = sorted(daily["stock_code"].unique().to_list())
    assert codes_sorted == grid_codes["stock_code"].to_list()

    ic_items = []
    html_items = []
    # Pre-map factor values to grid via long conversion for each fid.
    for fid in fids:
        mat = snapshot_matrices_top[fid]  # (T_stockdates, N_codes)
        # Stack to rows matching (date, code) pairs present in daily, then left-join onto full_grid.
        n_d = len(first_dates)
        n_s = len(codes_sorted)
        d_col = np.repeat(np.array(first_dates), n_s)
        c_col = np.tile(np.array(codes_sorted), n_d)
        v_col = mat.reshape(-1)
        long_df = pl.DataFrame({"trade_date": d_col.tolist(), "stock_code": c_col.tolist(), "factor": v_col})
        # Keep only present-bar keys by inner join on daily keys (then full_grid left-join puts null for non-present).
        panel = full_grid.select(["trade_date", "stock_code", "open"]).join(long_df, on=["trade_date", "stock_code"], how="left")
        # Filter rows to those with a bar in daily OR include full grid with null factor for missing bars:
        # AP needs complete grid rows per symbol; keep all full_grid rows (open null on missing bars, factor null).
        ts = np.array([np.datetime64(d[:4] + "-" + d[4:6] + "-" + d[6:8], "ns") for d in panel["trade_date"].to_list()])
        out_df = pl.DataFrame({
            "trade_date": ts,
            "stock_code": panel["stock_code"].to_list(),
            "open": panel["open"].to_numpy().astype(np.float64),
            "factor": panel["factor"].to_numpy().astype(np.float64),
        }).sort(["trade_date", "stock_code"])
        # CRITICAL (#454实测): numpy NaN 必须转 Polars null，否则 AP ic_only 的 pl.corr 不忽略 NaN，把 NaN 当极值排入截面虚增 RankIC。
        out_df = out_df.with_columns(pl.col("factor", "open").fill_nan(None))
        p = ap_out / f"panel_{fid}.parquet"
        out_df.write_parquet(p, compression="zstd")
        ic_items.append({"factor_id": fid, "panel_path": str(p)})
        if len(html_items) < 3:
            html_items.append({"factor_id": fid, "panel_path": str(p)})

    task = {
        "out_dir": str(ap_out),
        "ic_horizons": [1, 2],
        "ic_items": ic_items,
        "html_items": html_items,
    }
    task_path = ap_out / "task.json"
    task_path.write_text(json.dumps(task, indent=2), encoding="utf-8")
    worker = Path(__file__).resolve().parent / "ap_worker_inner.py"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [ap_python, str(worker), str(task_path)],
        capture_output=True,
        text=True,
        timeout=1200,
        cwd=str(ap_out),
        env=env,
    )
    (ap_out / "worker_stderr.txt").write_text(proc.stderr[-8000:], encoding="utf-8")
    if proc.returncode != 0:
        return {"status": "error", "error": f"AP worker exit={proc.returncode}", "stderr_tail": proc.stderr[-1200:]}
    res = json.loads((ap_out / "ap_worker_result.json").read_text(encoding="utf-8"))
    status = "ok" if res["ic_summary"] else ("partial" if res["html_links"] else "error")
    return {
        "status": status,
        "scope_note": "原型只对研究 Top-8 运行 ic_only、Top-3 运行 quantile_html；正式 #406 拍板为全量 ic_only 标配",
        "ic_summary": res["ic_summary"],
        "html_links": res["html_links"],
        "errors": res["errors"],
    }
