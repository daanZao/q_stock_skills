"""T7 (#469) AP 隔离子进程辅助桥：quantile_html 分层诊断与 multiOLS 预处理敏感性。

纪律：
- 主进程绝不 import alphapurify；AP 仅出现在隔离 worker 脚本字符串中，由独立 venv python 执行。
- 子进程以脚本文件启动（禁 `python -c` 与 stdin 脚本），独立进程组、超时 killpg。
- quantile_html 超时/非零退出仅降级辅助字段（ap_quantile_html_partial_timeout），不阻塞主报告、退出码仍为 0；
  但 pin 不匹配（ap_commit_mismatch / ap_lock_invalid）绝不降级，直接抛 FactorCliError(exit 1)。
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import polars as pl

from qstock_factor.errors import FactorCliError
from qstock_factor.research import ap_bridge
from qstock_factor.research.ap_bridge import (
    DEFAULT_LOCK_PATH,
    DEFAULT_REQUIREMENTS_LOCK_PATH,
    load_ap_lock,
    preflight_ap_environment,
)
from qstock_factor.research.auxiliary import apply_multiols_left_join
from qstock_factor.store.runs import sha256_file, write_json_atomic

DIAGNOSTIC_SCOPE = "research_diagnostic_only_not_lp_nav"
DEFAULT_COST_ASSUMPTIONS: dict[str, float] = {
    "commission_rate": 0.0003,
    "slippage_rate": 0.0,
    "stamp_tax_rate": 0.001,
}

SHEET_METHODS = (
    ("long_return.html", "create_long_return_sheet"),
    ("long_short_return.html", "create_long_short_return_sheet"),
    ("single_fac_ic.html", "create_single_fac_ic_sheet"),
    ("short_return.html", "create_short_return_sheet"),
)


def resolve_quantile_factors(
    factor_ids: Sequence[str],
    selection_source: str,
    quantile_factors_arg: Sequence[str] | str | None = None,
    all_factors: bool = False,
) -> list[str] | None:
    ids = list(factor_ids)
    id_set = set(ids)
    explicit: list[str] | None = None
    if quantile_factors_arg is not None:
        if isinstance(quantile_factors_arg, str):
            explicit = [x.strip() for x in quantile_factors_arg.split(",") if x.strip()]
        else:
            explicit = list(quantile_factors_arg)
    if explicit is not None and all_factors:
        raise FactorCliError("invalid_arguments", "--quantile-factors 与 --all-factors 互斥")
    if explicit is not None:
        unknown = [f for f in explicit if f not in id_set]
        if unknown:
            raise FactorCliError("invalid_arguments", f"--quantile-factors 含未知因子: {unknown}")
        return explicit
    if all_factors:
        return ids
    if selection_source != "report191" and len(ids) <= 40:
        return ids
    return None


def _default_batch_runner(
    *,
    work_dir: Path,
    worker_task: Mapping[str, Any],
    python_executable: str,
    env: Mapping[str, str],
    timeout_s: float,
) -> dict[str, Any]:
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    worker_py = work_dir / "ap_quantile_worker.py"
    worker_py.write_text(QUANTILE_WORKER_SCRIPT, encoding="utf-8")
    task = dict(worker_task)
    result_path = work_dir / "worker_result.json"
    task["result_path"] = str(result_path)
    task_json = work_dir / "task.json"
    write_json_atomic(task_json, task, exclusive=False)
    if result_path.exists():
        result_path.unlink()

    rc, _stdout, stderr, timed_out = ap_bridge._run_subprocess_group(
        [str(python_executable), "-B", str(worker_py), "--task", str(task_json)],
        env=dict(env),
        cwd=work_dir,
        timeout_s=timeout_s,
    )
    wres: dict[str, Any] = {}
    if result_path.is_file():
        try:
            loaded = json.loads(result_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                wres = loaded
        except (ValueError, OSError):
            wres = {}
    fatal_kind = wres.get("fatal_error_kind")
    if fatal_kind in ("ap_commit_mismatch", "ap_lock_invalid"):
        raise FactorCliError(fatal_kind, str(wres.get("fatal_message") or "AP pin mismatch"))
    return {"timed_out": timed_out, "returncode": rc, "worker_result": wres, "stdout": _stdout, "stderr_tail": stderr[-2000:]}


def run_ap_quantile_html_bridge(
    panel: pl.DataFrame,
    *,
    factor_ids: Sequence[str],
    selection_source: str = "report191",
    enabled: bool = True,
    quantile_factors_arg: Sequence[str] | str | None = None,
    all_factors: bool = False,
    out_dir: Path | str,
    work_dir: Path | str,
    ap_venv: Path | str | None = None,
    python_executable: Path | str | None = None,
    lock: Mapping[str, Any] | None = None,
    lock_path: Path | str = DEFAULT_LOCK_PATH,
    requirements_lock_path: Path | str = DEFAULT_REQUIREMENTS_LOCK_PATH,
    source_override: str | None = None,
    allow_source_override: bool = False,
    batch_size: int = 5,
    per_factor_timeout_s: float = 60.0,
    batch_timeout_cap_s: float = 1800.0,
    total_timeout_seconds: float = 3600.0,
    holding_bars: int = 2,
    horizons: Sequence[int] = (1, 2, 3, 4, 5),
    bins: int = 5,
    cost_assumptions: Mapping[str, float] | None = None,
    _batch_runner: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    out_dir = Path(out_dir)
    work_dir = Path(work_dir)
    cost = dict(DEFAULT_COST_ASSUMPTIONS)
    if cost_assumptions:
        cost.update(cost_assumptions)

    if enabled is False:
        target = None
    elif quantile_factors_arg is not None or all_factors:
        target = resolve_quantile_factors(factor_ids, selection_source, quantile_factors_arg, all_factors)
    else:
        target = list(factor_ids)
    if not enabled or target is None or len(target) == 0:
        return {
            "auxiliary": True,
            "enabled": False,
            "value": None,
            "skipped_reason": "quantile_html_not_enabled",
            "partial_timeout": False,
            "diagnostic_scope": DIAGNOSTIC_SCOPE,
            "execution_lag_open_bars": 1,
            "holding_bars": int(holding_bars),
            "cost_assumptions": cost,
            "factors": {},
        }

    lk = dict(lock) if lock is not None else load_ap_lock(lock_path)
    try:
        pf = preflight_ap_environment(
            lk,
            ap_venv=ap_venv,
            python_executable=python_executable,
            requirements_lock_path=requirements_lock_path,
            source_override=source_override,
            allow_source_override=allow_source_override,
        )
    except ap_bridge._ApUnavailable as exc:
        return {
            "auxiliary": True,
            "enabled": True,
            "status": "degraded",
            "degradation_kind": "ap_quantile_html_partial_timeout",
            "skipped_reason": f"ap_unavailable:{exc}"[:300],
            "partial_timeout": False,
            "diagnostic_scope": DIAGNOSTIC_SCOPE,
            "execution_lag_open_bars": 1,
            "holding_bars": int(holding_bars),
            "cost_assumptions": cost,
            "factors": {},
            "value": None,
            "ap_source_override": source_override if allow_source_override else None,
        }

    missing_cols = [fid for fid in target if fid not in panel.columns]
    if missing_cols:
        raise FactorCliError("factor_not_in_snapshot", f"quantile panel 缺少因子列 {missing_cols}")

    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    panel_path = work_dir / "quantile_panel.parquet"
    base_cols = [c for c in ("trade_date", "stock_code", "open", "close") if c in panel.columns]
    p_out = panel.select(base_cols + list(target)).clone()
    if not isinstance(p_out.schema["trade_date"], pl.Datetime):
        p_out = p_out.with_columns(pl.col("trade_date").cast(pl.Date).cast(pl.Datetime("ns")))
    elif p_out.schema["trade_date"].time_zone is not None or p_out.schema["trade_date"].time_unit != "ns":
        p_out = p_out.with_columns(pl.col("trade_date").dt.cast_time_unit("ns"))
    p_out = p_out.with_columns(pl.col("industry_code").fill_null("UNKNOWN") if "industry_code" in p_out.columns else pl.lit("UNKNOWN").alias("industry_code"))
    p_out.write_parquet(panel_path)

    ckpt_path = work_dir / "quantile_checkpoint.json"
    ckpt: dict[str, Any] = {"factors": {}, "skipped": {}}
    if ckpt_path.is_file():
        try:
            loaded = json.loads(ckpt_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("factors"), dict):
                ckpt["factors"] = loaded["factors"]
                ckpt["skipped"] = loaded.get("skipped") or {}
        except (ValueError, OSError):
            pass

    factors: dict[str, Any] = {}
    pending: list[str] = []
    for fid in target:
        rec = ckpt["factors"].get(fid)
        if rec and rec.get("status") == "ok" and isinstance(rec.get("files"), dict) and rec.get("files"):
            ok_all = True
            for rel_name, sha in rec["files"].items():
                fp = out_dir / fid / rel_name
                if not fp.is_file() or sha256_file(fp) != sha:
                    ok_all = False
                    break
            if ok_all:
                factors[fid] = rec
                continue
        pending.append(fid)

    runner = _batch_runner or _default_batch_runner
    research_cfg = {
        "return_horizons": list(horizons),
        "rebalance_periods": [int(holding_bars)],
        "bins": int(bins),
        "fac_shift": 1,
        "base_rate": 0.02,
        "fee_rate": float(cost["commission_rate"]),
        "slippage_rate": float(cost["slippage_rate"]),
        "tax_rate": float(cost["stamp_tax_rate"]),
        "tax_rate_direction": "sell",
        "overnight": "on",
    }
    analysis_cfg = {"max_workers": 1, "agg_freq": None, "group_by": None, "rank_ic": True}

    partial_timeout = False
    skipped_reason: str | None = None
    start_clock = time.monotonic()
    bsize = max(1, int(batch_size))
    batch_seq = 0

    for start in range(0, len(pending), bsize):
        elapsed = time.monotonic() - start_clock
        remaining_budget = float(total_timeout_seconds) - elapsed
        batch = pending[start : start + bsize]
        batch_seq += 1
        if remaining_budget <= 0:
            partial_timeout = True
            skipped_reason = "ap_total_timeout"
            for fid in pending[start:]:
                ckpt["skipped"][fid] = "ap_total_timeout"
            write_json_atomic(ckpt_path, ckpt, exclusive=False)
            break

        batch_timeout = min(float(batch_timeout_cap_s), remaining_budget, float(len(batch)) * float(per_factor_timeout_s))
        b_work = work_dir / f"batch_{batch_seq:03d}"
        worker_task = {
            "mode": "quantile_html",
            "panel_parquet": str(panel_path),
            "out_dir": str(out_dir),
            "factor_ids": list(batch),
            "research_cfg": research_cfg,
            "analysis_cfg": analysis_cfg,
            "holding_bars": int(holding_bars),
            "cost_assumptions": cost,
            "expected_commit_sha": lk.get("commit_sha"),
        }
        res = runner(
            work_dir=b_work,
            worker_task=worker_task,
            python_executable=pf.python,
            env=pf.env,
            timeout_s=batch_timeout,
        )
        if res.get("timed_out") or int(res.get("returncode") or 0) != 0:
            partial_timeout = True
            for fid in batch:
                ckpt["skipped"][fid] = "batch_timeout" if res.get("timed_out") else "batch_nonzero_exit"
            write_json_atomic(ckpt_path, ckpt, exclusive=False)
            continue

        got = set()
        wres = res.get("worker_result") or {}
        for item in wres.get("factors") or []:
            fid = item.get("factor_id")
            if fid not in batch or item.get("status") != "ok":
                continue
            real_files: dict[str, str] = {}
            all_present = True
            for rel_name in item.get("files", {}):
                fp = out_dir / fid / rel_name
                if not fp.is_file():
                    all_present = False
                    break
                real_files[rel_name] = sha256_file(fp)
            if not all_present or not real_files:
                continue
            raw_sum = dict(item.get("summary") or {})
            summary = {
                **raw_sum,
                "diagnostic_scope": DIAGNOSTIC_SCOPE,
                "cost_assumptions": cost,
                "execution_lag_open_bars": 1,
                "holding_bars": int(holding_bars),
            }
            rec = {
                "status": "ok",
                "files": real_files,
                "summary": summary,
            }
            factors[fid] = rec
            ckpt["factors"][fid] = rec
            ckpt["skipped"].pop(fid, None)
            got.add(fid)
        for fid in batch:
            if fid not in got and fid not in factors:
                ckpt["skipped"][fid] = "factor_error_in_batch"
        write_json_atomic(ckpt_path, ckpt, exclusive=False)

    status = "partial_timeout" if (partial_timeout or skipped_reason == "ap_total_timeout") else "ok"
    degradation_kind = "ap_quantile_html_partial_timeout" if status != "ok" else None
    if status == "ok" and not factors and pending:
        status = "partial_timeout"
        degradation_kind = "ap_quantile_html_partial_timeout"

    ordered_factors = {fid: factors[fid] for fid in target if fid in factors}
    return {
        "auxiliary": True,
        "enabled": True,
        "status": status,
        "partial_timeout": status != "ok",
        "degradation_kind": degradation_kind,
        "skipped_reason": skipped_reason if skipped_reason is not None else (None if status == "ok" else "batch_timeout_or_error"),
        "diagnostic_scope": DIAGNOSTIC_SCOPE,
        "execution_lag_open_bars": 1,
        "holding_bars": int(holding_bars),
        "cost_assumptions": cost,
        "factors": ordered_factors,
        "failed_or_skipped": {fid: reason for fid, reason in ckpt.get("skipped", {}).items() if fid in target and fid not in ordered_factors},
        "value": {
            "factor_ids_ok": list(ordered_factors.keys()),
            "n_ok": len(ordered_factors),
            "n_requested": len(target),
            "research_cfg": research_cfg,
            "diagnostic_scope": DIAGNOSTIC_SCOPE,
            "cost_assumptions": cost,
        },
        "ap_source_override": getattr(pf, "ap_source_override", None),
    }


def _default_multiols_runner(
    *,
    work_dir: Path,
    worker_task: Mapping[str, Any],
    python_executable: str,
    env: Mapping[str, str],
    timeout_s: float,
) -> dict[str, Any]:
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    worker_py = work_dir / "ap_multiols_worker.py"
    worker_py.write_text(MULTIOLS_WORKER_SCRIPT, encoding="utf-8")
    task = dict(worker_task)
    result_path = work_dir / "worker_result.json"
    task["result_path"] = str(result_path)
    task_json = work_dir / "task.json"
    write_json_atomic(task_json, task, exclusive=False)
    if result_path.exists():
        result_path.unlink()

    rc, _stdout, stderr, timed_out = ap_bridge._run_subprocess_group(
        [str(python_executable), "-B", str(worker_py), "--task", str(task_json)],
        env=dict(env),
        cwd=work_dir,
        timeout_s=timeout_s,
    )
    wres: dict[str, Any] = {}
    if result_path.is_file():
        loaded = json.loads(result_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            wres = loaded
    fatal_kind = wres.get("fatal_error_kind")
    if fatal_kind in ("ap_commit_mismatch", "ap_lock_invalid"):
        raise FactorCliError(fatal_kind, str(wres.get("fatal_message") or "AP pin mismatch"))
    if timed_out or rc != 0 or not wres.get("ok"):
        raise FactorCliError(
            "invalid_arguments",
            f"multiOLS worker 执行失败: rc={rc} timed_out={timed_out} stderr={stderr[-500:]}",
        )
    return wres


def run_multiols_bridge(
    df: pl.DataFrame,
    *,
    neutralizer_cols: Sequence[str],
    dummy_cols: Sequence[str],
    scale_X: bool = False,
    min_obs_per_date: int = 250,
    work_dir: Path | str,
    ap_venv: Path | str | None = None,
    python_executable: Path | str | None = None,
    timeout_s: float = 120.0,
    lock: Mapping[str, Any] | None = None,
    _runner: Callable[..., dict[str, Any]] | None = None,
) -> tuple[pl.DataFrame, dict[str, Any]]:
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    lk = dict(lock) if lock is not None else load_ap_lock(DEFAULT_LOCK_PATH)
    pf = preflight_ap_environment(lk, ap_venv=ap_venv, python_executable=python_executable)

    need_cols = ["factor_neut_in"] + list(neutralizer_cols)
    valid_mask = pl.all_horizontal([pl.col(c).is_not_null() & pl.col(c).is_not_nan() & pl.col(c).is_finite() for c in need_cols if df.schema[c].is_numeric()])
    d_sub = df.with_columns(pl.col("trade_date").cast(pl.String).alias("trade_date"))
    d_sub = d_sub.with_columns(valid_mask.alias("__valid_row"))
    counts = d_sub.filter(pl.col("__valid_row")).group_by("trade_date").len().rename({"len": "__n_valid"})
    d_sub = d_sub.join(counts, on="trade_date", how="left")
    worker_df = d_sub.filter(pl.col("__valid_row") & (pl.col("__n_valid") >= int(min_obs_per_date))).drop(["__valid_row", "__n_valid"])

    in_parquet = work_dir / "multiols_input.parquet"
    out_parquet = work_dir / "multiols_output.parquet"
    worker_df.write_parquet(in_parquet)
    if out_parquet.exists():
        out_parquet.unlink()

    task = {
        "mode": "multiols",
        "input_parquet": str(in_parquet),
        "output_parquet": str(out_parquet),
        "trade_date_col": "trade_date",
        "factor_col": "factor_neut_in",
        "neutralizer_cols": list(neutralizer_cols),
        "dummy_cols": list(dummy_cols),
        "scale_X": bool(scale_X),
        "min_obs_per_date": int(min_obs_per_date),
        "expected_commit_sha": lk.get("commit_sha"),
    }
    info = {
        "scale_X": bool(scale_X),
        "min_obs_per_date": int(min_obs_per_date),
        "neutralizer_cols": list(neutralizer_cols),
        "dummy_cols": list(dummy_cols),
        "n_input_rows": df.height,
        "n_passed_prefilter_rows": worker_df.height,
    }
    if worker_df.height == 0:
        out = df.with_columns(pl.lit(None, dtype=pl.Float64).alias("factor_neut"))
        info["all_dates_below_min_obs"] = True
        return out, info

    runner = _runner or _default_multiols_runner
    runner(
        work_dir=work_dir,
        worker_task=task,
        python_executable=pf.python,
        env=pf.env,
        timeout_s=float(timeout_s),
    )
    res_pl = pl.read_parquet(out_parquet)
    if "factor_neut" not in res_pl.columns and "factor_neut_in" in res_pl.columns:
        res_pl = res_pl.rename({"factor_neut_in": "factor_neut"})
    orig_for_check = df.select("_row_id", "trade_date", "stock_code", "factor")
    checked = apply_multiols_left_join(orig_for_check, res_pl.select("_row_id", "factor_neut"), expected_rows=df.height)
    out = df.with_columns(checked["factor_neut"].alias("factor_neut"))
    return out, info


QUANTILE_WORKER_SCRIPT = r'''
"""Isolated AP worker (quantile_html). Executed by isolated venv python via script file."""
import argparse
import importlib.metadata as md
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
import os
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

try:
    import plotly.io
    plotly.io.show = lambda *a, **k: None
except Exception:
    pass

import polars as pl
from alphapurify.FactorAnalyzer import FactorAnalyzer, ResearchConfig, AnalysisConfig


def _write_json(path, obj):
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False, default=str), encoding="utf-8")


def _check_pin(task):
    expected = task.get("expected_commit_sha")
    if not expected:
        return None
    dist = md.distribution("alphapurify")
    raw = dist.read_text("direct_url.json")
    if raw is None:
        return ("ap_commit_mismatch", "direct_url.json missing")
    info = json.loads(raw)
    vcs = (info.get("vcs_info") or {}).get("commit_id")
    if vcs != expected:
        return ("ap_commit_mismatch", f"commit {vcs} != pinned {expected}")
    if info.get("dir_info", {}).get("editable"):
        return ("ap_commit_mismatch", "editable install forbidden")
    return None


def _df_to_parquet(obj, path):
    if obj is None:
        pl.DataFrame().write_parquet(path)
        return
    if isinstance(obj, pl.DataFrame):
        df = obj
    elif isinstance(obj, dict):
        frames = []
        for k, v in obj.items():
            sub = pl.from_pandas(v) if not isinstance(v, pl.DataFrame) else v.clone()
            sub = sub.with_columns(pl.lit(str(k)).alias("rebalance_period"))
            frames.append(sub)
        if not frames:
            pl.DataFrame().write_parquet(path)
            return
        df = pl.concat(frames, how="diagonal_relaxed")
    else:
        df = pl.from_pandas(obj) if not isinstance(obj, pl.DataFrame) else obj.clone()
    # 将超宽或全 object 列安全化，避免 parquet 写入失败
    casts = []
    for c in df.columns:
        if df.schema[c] == pl.Object:
            casts.append(pl.col(c).cast(pl.String))
    if casts:
        df = df.with_columns(casts)
    df.write_parquet(path)


def _extract_stats(fa):
    out = {}
    for attr in ("ls_stats_panel", "l_stats_panel", "s_stats_panel"):
        df = getattr(fa, attr, None)
        if df is None:
            continue
        pl_df = pl.from_pandas(df) if not isinstance(df, pl.DataFrame) else df
        recs = []
        for row in pl_df.to_dicts():
            clean = {}
            for k, v in row.items():
                if isinstance(v, (int, float)):
                    fv = float(v)
                    clean[str(k)] = fv if fv == fv and abs(fv) != float("inf") else None
                elif v is None or isinstance(v, str):
                    clean[str(k)] = v
            recs.append(clean)
        out[attr] = recs
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True)
    args = ap.parse_args()
    task = json.loads(Path(args.task).read_text(encoding="utf-8"))
    result_path = Path(task["result_path"])
    pin_err = _check_pin(task)
    if pin_err is not None:
        _write_json(result_path, {"ok": False, "fatal_error_kind": pin_err[0], "fatal_message": pin_err[1]})
        return 3

    base = pl.read_parquet(task["panel_parquet"])
    out_dir = Path(task["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    rcfg = task["research_cfg"]
    rcfg["return_horizons"] = tuple(int(h) for h in rcfg["return_horizons"])
    rcfg["rebalance_periods"] = tuple(int(p) for p in rcfg["rebalance_periods"])
    acfg = task["analysis_cfg"]
    factors_out = []

    for fid in task["factor_ids"]:
        fdir = out_dir / fid
        fdir.mkdir(parents=True, exist_ok=True)
        try:
            sub = base.select([
                pl.col("trade_date").dt.cast_time_unit("ns"),
                pl.col("stock_code"),
                pl.col("open"),
                pl.col("close") if "close" in base.columns else pl.col("open").alias("close"),
                pl.col("industry_code") if "industry_code" in base.columns else pl.lit("UNKNOWN").alias("industry_code"),
                pl.col(fid).alias("factor"),
            ]).with_columns(pl.col("factor").fill_nan(None))
            fa = FactorAnalyzer(
                sub,
                trade_date_col="trade_date",
                symbol_col="stock_code",
                price_col="open",
                factor_name="factor",
                research_cfg=ResearchConfig(**rcfg),
                analysis_cfg=AnalysisConfig(**acfg),
            )
            fa.run()
            files = {}
            rdf_path = fdir / "returns_dict.parquet"
            _df_to_parquet(getattr(fa, "returns_dict", None), rdf_path)
            files["returns_dict.parquet"] = "ok"
            adf_path = fdir / "agg_dfs_dict.parquet"
            _df_to_parquet(getattr(fa, "agg_dfs_dict", None), adf_path)
            files["agg_dfs_dict.parquet"] = "ok"
            for html_name, method_name in [
                ("long_return.html", "create_long_return_sheet"),
                ("long_short_return.html", "create_long_short_return_sheet"),
                ("single_fac_ic.html", "create_single_fac_ic_sheet"),
                ("short_return.html", "create_short_return_sheet"),
            ]:
                fig = getattr(fa, method_name)(return_fig=True)
                html_path = fdir / html_name
                fig.write_html(str(html_path), include_plotlyjs=True)
                files[html_name] = "ok"
            stats = _extract_stats(fa)
            factors_out.append({"factor_id": fid, "status": "ok", "files": files, "summary": stats})
        except Exception as exc:
            factors_out.append({"factor_id": fid, "status": "error", "error": repr(exc)})

    _write_json(result_path, {"ok": True, "factors": factors_out})
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


MULTIOLS_WORKER_SCRIPT = r'''
"""Isolated AP worker (multiOLS). Executed by isolated venv python via script file."""
import argparse
import importlib.metadata as md
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

import polars as pl
from alphapurify.APr_utils import multiOLS_neutralize


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True)
    args = ap.parse_args()
    task = json.loads(Path(args.task).read_text(encoding="utf-8"))
    result_path = Path(task["result_path"])

    expected = task.get("expected_commit_sha")
    if expected:
        dist = md.distribution("alphapurify")
        raw = dist.read_text("direct_url.json")
        info = json.loads(raw) if raw else {}
        vcs = (info.get("vcs_info") or {}).get("commit_id")
        if vcs != expected or info.get("dir_info", {}).get("editable"):
            out = {"ok": False, "fatal_error_kind": "ap_commit_mismatch", "fatal_message": f"commit {vcs} != {expected}"}
            result_path.write_text(json.dumps(out), encoding="utf-8")
            return 3

    df = pl.read_parquet(task["input_parquet"])
    dummy_cols = list(task.get("dummy_cols") or [])
    res = multiOLS_neutralize(
        df,
        task["trade_date_col"],
        task["factor_col"],
        list(task["neutralizer_cols"]),
        dummy_cols=dummy_cols if dummy_cols else None,
        scale_X=bool(task.get("scale_X", False)),
    )
    if not isinstance(res, pl.DataFrame):
        res = pl.from_pandas(res)
    res.select(["_row_id", pl.col(task["factor_col"]).alias("factor_neut")]).write_parquet(task["output_parquet"])
    result_path.write_text(json.dumps({"ok": True, "rows": res.height}), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


__all__ = [
    "DEFAULT_COST_ASSUMPTIONS",
    "DIAGNOSTIC_SCOPE",
    "resolve_quantile_factors",
    "run_ap_quantile_html_bridge",
    "run_multiols_bridge",
]
