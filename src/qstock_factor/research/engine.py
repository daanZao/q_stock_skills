"""T7 (#469) 自研主口径研究引擎：串联截面/窗口/统计/辅助模块并发布 `factor_research_report/v2`。

边界：
- 纯本地只读消费输入快照与因子值快照（零上游、零 PG、不 import alphapurify 到主进程）；
- 默认硬截断物理行 `trade_date < "2022-01-04"`，并在报告/receipt 记录 `max_loaded_trade_date`；
- 窗口内报告汇总直接基于落盘同口径序列与独立重算同公式生成，发布前通过 `run_recompute_check` 原子 rename。
"""

from __future__ import annotations

import hashlib
import json
import math
import shutil
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any, cast

import numpy as np
import polars as pl

from qstock_factor.constants import (
    DEV_REPRO_WINDOW,
    HOLDOUT_END,
    HOLDOUT_START,
    INDUSTRY_39,
    SELECTION_WINDOW,
)
from qstock_factor.domain import contracts, selection_rules
from qstock_factor.domain import universe as uni_mod
from qstock_factor.errors import FactorCliError
from qstock_factor.research import auxiliary as aux_mod
from qstock_factor.research import cross_section as cs_mod
from qstock_factor.research import stats as st_mod
from qstock_factor.research import windows as win_mod
from qstock_factor.research.ap_bridge import (
    DEFAULT_LOCK_PATH,
    load_ap_lock,
    run_ap_ic_only_bridge,
)
from qstock_factor.research.ap_quantile import run_ap_quantile_html_bridge
from qstock_factor.research.report import write_research_report
from qstock_factor.store import holdout as ho_mod
from qstock_factor.store import manifests as man_mod
from qstock_factor.store.input_snapshot import load_input_snapshot
from qstock_factor.store.runs import (
    new_run_id,
    resolve_store_root,
    sha256_file,
    utc_now_iso,
    write_json_atomic,
)
from qstock_factor.store.snapshots import load_factor_snapshot, scan_snapshot_columns

PRIMARY_BASIS = "next_open_to_next_open"
SECONDARY_BASIS = "close_to_close"
DEFAULT_HORIZONS = (1, 2, 3, 4, 5)
MAIN_ALPHA_HORIZONS = (2, 1)
EMPTY_LEDGER_SHA = "sha256:" + hashlib.sha256(b"").hexdigest()
SAMPLE_WINDOW_MAP = {"dev_repro": DEV_REPRO_WINDOW, "selection": SELECTION_WINDOW}

_BARE_6 = lambda c: str(c).split(".")[-1].strip() if len(str(c).split(".")[-1].strip()) == 6 else "".join(ch for ch in str(c) if ch.isdigit())[-6:]


def _clean_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _clean_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean_json(v) for v in value]
    if isinstance(value, np.ndarray):
        return [_clean_json(v) for v in value.tolist()]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    if isinstance(value, (np.bool_, bool)):
        return bool(value)
    if isinstance(value, (date, datetime)):
        return value.strftime("%Y-%m-%d")
    return value


def _recompute_ir(f_k_values: Sequence[Any], d: int) -> float | None:
    vals = np.asarray([float(v) for v in f_k_values if v is not None and math.isfinite(float(v))], dtype=float) / float(d)
    if vals.size < 2:
        return None
    sd = float(np.std(vals, ddof=1))
    if not (sd > 1e-15):
        return None
    return math.sqrt(252.0) * float(np.mean(vals)) / sd


def _recompute_ic_scalars(vals_list: Sequence[Any]) -> tuple[float | None, float | None, float | None, int, float | None]:
    vals = np.asarray([float(v) for v in vals_list if v is not None and math.isfinite(float(v))], dtype=float)
    n = int(vals.size)
    if n == 0:
        return None, None, None, 0, None
    mean_v = float(np.mean(vals))
    win_v = float(np.sum(vals > 0.0)) / float(n)
    sd = float(np.std(vals, ddof=1)) if n >= 2 else None
    t_v = None
    if n >= 2 and sd is not None and sd >= 1e-15:
        t_v = mean_v / (sd / math.sqrt(float(n)))
    return mean_v, t_v, win_v, n, sd


def _iso(d: Any) -> str:
    return str(d)[:10]


def _fast_single_factor_matrix(
    R: np.ndarray,
    X: np.ndarray,
    Z: np.ndarray,
    u_mask: np.ndarray,
    *,
    mode: str,
    min_cross_section_n: int,
) -> np.ndarray:
    """逐日一次 SVD 最小二乘投影出全部因子截面残差后取 FWL 单因子斜率（精确向量化）。"""
    T, m = R.shape[0], X.shape[2]
    out = np.full((T, m), np.nan, dtype=np.float64)
    for s in range(T):
        sm = np.asarray(u_mask[s], dtype=bool) & np.isfinite(R[s]) & np.all(np.isfinite(X[s]), axis=1)
        if int(sm.sum()) < min_cross_section_n:
            continue
        proj = cs_mod.project_residuals(X[s], Z[s], sm, mode=mode, min_cross_section_n=min_cross_section_n)
        U = proj.get("residuals")
        if U is None or proj.get("skip_reason") is not None:
            continue
        u2 = np.asarray(U, dtype=np.float64)  # (N, m)，s_mask 外已 NaN
        zs = Z[s][sm]
        r_s = R[s][sm]
        bz = np.linalg.lstsq(zs, r_s, rcond=None)[0]
        r_res = r_s - zs @ bz
        u_s = u2[sm]
        denom = np.einsum("ij,ij->j", u_s, u_s)
        numer = np.einsum("ij,i->j", u_s, r_res)
        finite_u = np.all(np.isfinite(u_s), axis=0) & (denom > 1e-24)
        out[s, finite_u] = numer[finite_u] / denom[finite_u]
    return out


def _load_industry_records(input_dir: Path, manifest: Mapping[str, Any]) -> list[uni_mod.IndustryRecord]:
    recs: list[uni_mod.IndustryRecord] = []
    for f in manifest.get("files") or []:
        if f.get("kind") != "sw_industry_class":
            continue
        p = input_dir / str(f["path"])
        if not p.is_file():
            continue
        df = pl.read_parquet(p)
        cols = set(df.columns)
        eff_col = "effective_date" if "effective_date" in cols else ("in_date" if "in_date" in cols else None)
        if eff_col is None or "board_code" not in cols or "stock_code" not in cols:
            continue
        src_col = "source_system" if "source_system" in cols else None
        for row in df.select(["stock_code", "board_code", eff_col] + ([src_col] if src_col else [])).iter_rows(named=True):
            src = str(row[src_col]) if src_col else "sw"
            if src != "sw":
                continue
            bc = str(row["board_code"] or "").strip()
            recs.append(uni_mod.IndustryRecord(
                stock_code=_BARE_6(row["stock_code"]),
                board_code=bc,
                effective_date=_iso(row[eff_col]),
                source_system="sw",
            ))
    return recs


def _build_factor_tensor(
    store_root: Path,
    snap_arg: str | Path,
    factor_ids: Sequence[str],
    dates: Sequence[str],
    codes: Sequence[str],
    cutoff: str | None,
) -> np.ndarray:
    """读取因子分片并对齐到 `(T, N, m)`（`trade_date`×`stock_code` 唯一网格）。"""
    T, N, m = len(dates), len(codes), len(factor_ids)
    df = scan_snapshot_columns(store_root, snap_arg, columns=list(factor_ids)).collect()
    df = df.with_columns(pl.col("trade_date").cast(pl.String).str.slice(0, 10).alias("_d"))
    if cutoff is not None:
        df = df.filter(pl.col("_d") < cutoff)
    df = df.with_columns(pl.col("stock_code").cast(pl.String).map_elements(_BARE_6, return_dtype=pl.String).alias("stock_code"))
    dmap = pl.DataFrame({"_d": list(dates), "_ti": list(range(T))}, schema={"_d": pl.String, "_ti": pl.Int64})
    cmap = pl.DataFrame({"stock_code": list(codes), "_ci": list(range(N))}, schema={"stock_code": pl.String, "_ci": pl.Int64})
    df = df.join(dmap, on="_d", how="inner").join(cmap, on="stock_code", how="inner")
    ti = df["_ti"].to_numpy()
    ci = df["_ci"].to_numpy()
    tensor = np.full((T, N, m), np.nan, dtype=np.float64)
    for k, fid in enumerate(factor_ids):
        vals = df[fid].cast(pl.Float64).to_numpy()
        tensor[ti, ci, k] = np.asarray(vals, dtype=np.float64)
    return tensor


def run_factor_research(
    *,
    input_snapshot: str | Path,
    factor_snapshot: str | Path,
    factor_set_manifest: str | Path | None = None,
    store_dir: str | Path | None = None,
    start: str | None = None,
    end: str | None = None,
    unseal_id: str | None = None,
    residual_scale_mode: str | None = None,
    quantile_factors: str | None = None,
    all_factors: bool = False,
    no_ap: bool = False,
    ap_venv: str | None = None,
    run_selection_rule: str | None = None,
    emit_candidate_manifest: Any = None,
    ap_total_timeout_seconds: float = 3600.0,
) -> dict[str, Any]:
    """执行 T7 自研研究并原子发布 `factor_research_report/v2` 到 `<store_root>/reports/<run_id>/`。"""
    # ---- 1. 纯参数层校验（exit 2，无 IO） ----
    if quantile_factors is not None and all_factors:
        raise FactorCliError("invalid_arguments", "--quantile-factors 与 --all-factors 互斥")
    if run_selection_rule is not None and run_selection_rule not in selection_rules.SELECTION_RULES:
        raise FactorCliError("invalid_arguments", f"未知 --run-selection-rule: {run_selection_rule!r}")
    if emit_candidate_manifest is not None and run_selection_rule is None:
        raise FactorCliError("invalid_arguments", "--emit-candidate-manifest 必须同时指定 --run-selection-rule")

    root = resolve_store_root(store_dir, for_write=True)

    # ---- 2. 载入 Factor Set Manifest 与残差尺度一致性 ----
    if factor_set_manifest is None:
        _mp, manifest = man_mod.resolve_approved_default_manifest(root, check_files=False)
    else:
        manifest = man_mod.load_manifest(factor_set_manifest, ref_base_dir=Path(factor_set_manifest).resolve().parent, check_files=False)
    manifest_path = Path(factor_set_manifest).resolve() if factor_set_manifest is not None else None

    mode_manifest = str(manifest.get("residual_scale_mode") or "spec_recommended_zresid")
    if residual_scale_mode is not None and residual_scale_mode not in cs_mod.RESIDUAL_SCALE_MODES:
        raise FactorCliError("invalid_arguments", f"非法 --residual-scale-mode: {residual_scale_mode!r}")
    if residual_scale_mode is not None and residual_scale_mode != mode_manifest:
        raise FactorCliError("research_config_mismatch", f"--residual-scale-mode={residual_scale_mode} 与 manifest {mode_manifest} 不一致")
    mode = mode_manifest

    factor_ids: list[str] = [str(x) for x in manifest.get("factor_ids") or []]
    if not factor_ids:
        raise FactorCliError("invalid_arguments", "manifest factor_ids 为空")

    min_cs = int(manifest.get("min_cross_section_n") or 250)
    min_df = int(manifest.get("min_joint_residual_df") or 100)
    lookback_T = int(manifest.get("factor_return_lookback_T") or 250)
    max_miss = int(manifest.get("warmup_max_missing_slots") or 20)
    lag = int(manifest.get("execution_lag_open_bars") or 1)
    holding_bars = int(manifest.get("holding_bars") or 2)
    anchor_date = str(manifest.get("rebalance_phase_anchor_date") or "2012-01-04")

    # ---- 3. 输入与因子快照完整性 / 版本一致性 / 物理行 Holdout 截断 ----
    loaded_in = load_input_snapshot(str(input_snapshot), allow_partial=False)  # partial 抛 partial_snapshot_forbidden
    input_dir = Path(loaded_in.manifest_path).resolve().parent if loaded_in.manifest_path else Path(input_snapshot).resolve()
    input_manifest = dict(loaded_in.manifest)
    in_idv = str(loaded_in.input_data_version)

    fs_manifest = load_factor_snapshot(root, factor_snapshot)
    fs_snap_dir = Path(root) / "factor_values" / "snapshots" / str(fs_manifest["snapshot_id"]) if (Path(root) / "factor_values" / "snapshots" / str(fs_manifest.get("snapshot_id"))).is_dir() else Path(factor_snapshot)
    if fs_manifest.get("partial_test_mode"):
        raise FactorCliError("partial_snapshot_forbidden", "因子快照 partial_test_mode=true，禁止正式研究")
    fs_idv = fs_manifest.get("input_data_version")
    if fs_idv is not None and str(fs_idv) != in_idv:
        raise FactorCliError("input_data_version_mismatch", f"因子快照绑定 input_data_version={fs_idv} 与输入快照 {in_idv} 不一致")

    available_cols: set[str] = set()
    for e in fs_manifest.get("files") or []:
        for c in e.get("columns") or []:
            if isinstance(c, str) and c.startswith("Alpha"):
                available_cols.add(c)
    missing_f = [f for f in factor_ids if f not in available_cols]
    if missing_f:
        raise FactorCliError("factor_not_in_snapshot", f"因子值快照缺少列: {missing_f}")

    dates_all = [_iso(d) for d in loaded_in.trade_dates]
    codes_all = [_BARE_6(c) for c in loaded_in.stock_codes]
    mhash = str(manifest.get("manifest_hash"))
    rhash = str(manifest.get("research_config_hash"))
    wants_holdout = bool(unseal_id)

    # ---- 3b. Holdout 门禁先行（任何截断/因子加载/收益计算之前判定） ----
    req_end = end or (HOLDOUT_END if wants_holdout else HOLDOUT_START)
    hctx = ho_mod.build_holdout_context(
        mhash, rhash, caller="research",
        start=start or DEV_REPRO_WINDOW["start"],
        end=req_end,
        requested_unseal_id=unseal_id,
        wants_holdout_metrics=wants_holdout,
        target_window={"start": HOLDOUT_START, "end": HOLDOUT_END} if wants_holdout else None,
    )
    hdecision = ho_mod.check_store_holdout_access(
        root, hctx,
        target_window={"start": HOLDOUT_START, "end": HOLDOUT_END} if wants_holdout else None,
    )
    ledger_sha = ho_mod.holdout_ledger_sha256(root) or EMPTY_LEDGER_SHA
    is_unseal_run = hdecision.get("allowed_action") == "run_holdout_unseal_once"
    # 只有账本显式放行 run_holdout_unseal_once 才允许加载 >=2022-01-04 物理行；其余一律硬截断
    allow_holdout_load = bool(is_unseal_run)
    cutoff = None if allow_holdout_load else HOLDOUT_START
    keep_idx = [i for i, d in enumerate(dates_all) if (cutoff is None or d < cutoff) and d <= HOLDOUT_END and (end is None or d <= end)]
    if not keep_idx:
        raise FactorCliError("invalid_arguments", f"截断后无可用交易日（cutoff={cutoff}）")
    max_loaded_trade_date = max(dates_all[i] for i in keep_idx)
    if not allow_holdout_load:
        assert max_loaded_trade_date < HOLDOUT_START, f"sealed 加载硬截断失守: {max_loaded_trade_date}"
    dates = [dates_all[i] for i in keep_idx]
    codes = codes_all
    T, N = len(dates), len(codes)

    arr = loaded_in.arrays
    def _sliced(name: str) -> np.ndarray | None:
        v = getattr(arr, name, None)
        return None if v is None else np.asarray(v)[keep_idx]

    raw_open = _sliced("raw_open")
    raw_close = _sliced("raw_close")
    m_common = _sliced("m_common")
    if raw_open is None or raw_close is None or m_common is None:
        raise FactorCliError("input_snapshot_not_ready", "输入快照缺少价格或 m_common 列")
    o_qfq = np.asarray(raw_open, dtype=float) * np.asarray(m_common, dtype=float)
    c_qfq = np.asarray(raw_close, dtype=float) * np.asarray(m_common, dtype=float)

    u_res = uni_mod.compute_universe_mask(
        codes,
        is_st=_sliced("is_st"),
        tradestatus=_sliced("tradestatus"),
        volume=_sliced("volume"),
    )
    u_arr = _sliced("universe_mask")
    u_mask = np.asarray(u_arr, dtype=bool) if u_arr is not None and u_arr.shape == (T, N) else np.asarray(u_res.mask, dtype=bool)

    X = _build_factor_tensor(root, factor_snapshot, factor_ids, dates, codes, cutoff=cutoff)
    industry_records = _load_industry_records(input_dir, input_manifest)
    Z = np.asarray(uni_mod.compute_x_industry(dates, codes, industry_records).x_industry, dtype=np.float64)
    assert Z.shape == (T, N, 39)

    # 报告 holdout 块：首次 unseal_once 授权运行时按 T5 §4.13.4 以 unsealed_once 语义落盘（recompute 通过并 rename 后才写 unseal_completed）
    holdout_metrics_included = bool(is_unseal_run)
    h_state = "unsealed_once" if is_unseal_run else str(hdecision.get("holdout_state") or "sealed")
    access_mode = "unseal_once_granted" if is_unseal_run else "sealed_blocked"
    ledger_global_state = str(hdecision.get("holdout_state") or "sealed")
    global_note = (
        f"账本全局 holdout_state={ledger_global_state}，本次报告不含 Holdout 指标，不构成未触碰样本外证据。"
        if (h_state in ("broken", "unsealed_once") and not holdout_metrics_included) else None
    )
    # ---- 5. 收益标签与前视截断 ----
    holdout_mask_param = None if holdout_metrics_included else HOLDOUT_START
    R_open: dict[int, np.ndarray] = {}
    R_cc: dict[int, np.ndarray] = {}
    end_idx_open: dict[int, np.ndarray] = {}
    for d in DEFAULT_HORIZONS:
        R_open[d], end_idx_open[d] = win_mod.compute_open_returns(o_qfq, d=d, lag=lag, trade_dates=dates, holdout_start=holdout_mask_param)
        R_cc[d], _ = win_mod.compute_close_returns(c_qfq, d=d, trade_dates=dates, holdout_start=holdout_mask_param)

    # ---- 6. 单因子与全集合联合截面因子收益序列 ----
    F_sf_open: dict[int, np.ndarray] = {}
    F_sf_raw_resid: dict[int, np.ndarray] = {}
    for d in DEFAULT_HORIZONS:
        F_sf_open[d] = _fast_single_factor_matrix(R_open[d], X, Z, u_mask, mode=mode, min_cross_section_n=min_cs)
        if mode != "report_literal_raw_resid":
            F_sf_raw_resid[d] = _fast_single_factor_matrix(R_open[d], X, Z, u_mask, mode="report_literal_raw_resid", min_cross_section_n=min_cs)

    F_joint_open: dict[int, np.ndarray] = {}
    joint_n_obs: dict[int, list[int]] = {}
    for d in sorted(set(MAIN_ALPHA_HORIZONS)):
        f_mat = np.full((T, len(factor_ids)), np.nan, dtype=np.float64)
        n_obs_list: list[int] = []
        for s in range(T):
            rj = cs_mod.joint_slopes(
                R_open[d][s], X[s], Z[s], mask=u_mask[s],
                mode=mode, min_cross_section_n=min_cs, min_joint_residual_df=min_df,
            )
            n_obs_list.append(int(rj.get("n_joint_obs") or 0))
            if rj.get("skip_reason") is None:
                f_mat[s] = np.asarray(rj["f"], dtype=np.float64)
        F_joint_open[d] = f_mat
        joint_n_obs[d] = n_obs_list

    m_cnt = len(factor_ids)
    f_joint_primary = F_joint_open[2]
    full_joint_start = next((dates[s] for s in range(T) if np.all(np.isfinite(f_joint_primary[s]))), None)

    # ---- 7. 组装序列容器（先收集，再生成汇总，保证与磁盘重算逐值一致） ----
    fr_rows: list[dict[str, Any]] = []
    ic_rows: list[dict[str, Any]] = []
    tn_rows: list[dict[str, Any]] = []
    ac_rows: list[dict[str, Any]] = []
    ap_aux_rows: list[dict[str, Any]] = []

    f_manifest_hash = str(manifest.get("manifest_hash"))
    input_files_audit: list[dict[str, Any]] = [
        {
            "path": str(Path(loaded_in.manifest_path).resolve()),
            "kind": "input_manifest",
            "sha256": loaded_in.manifest_sha256,
            "max_loaded_trade_date": max_loaded_trade_date,
            "input_data_version": in_idv,
        },
        {
            "path": str(fs_snap_dir),
            "kind": "factor_snapshot",
            "sha256": sha256_file(fs_snap_dir / "manifest.json") if (fs_snap_dir / "manifest.json").is_file() else None,
            "max_loaded_trade_date": max_loaded_trade_date,
            "input_data_version": in_idv,
        },
    ]

    # 单因子日度 Parquet 行（open 主口径，d=1..5）
    for d in DEFAULT_HORIZONS:
        fm = F_sf_open[d]
        for s in range(T):
            dt = date.fromisoformat(dates[s])
            r_d = R_open[d][s]
            for k, fid in enumerate(factor_ids):
                val = float(fm[s, k]) if math.isfinite(fm[s, k]) else None
                fr_rows.append({
                    "trade_date": dt,
                    "factor_id": fid,
                    "horizon_d": int(d),
                    "return_price_basis": PRIMARY_BASIS,
                    "residual_scale_mode": mode,
                    "winsorize_mean_3sd": mode == "spec_recommended_zresid",
                    "f_k": val,
                    "factor_set_manifest_hash": f_manifest_hash,
                    "realized_end_trade_date": (date.fromisoformat(dates[int(end_idx_open[d][s])]) if 0 <= int(end_idx_open[d][s]) < T else None),
                    "n_cross_section": int(np.sum(u_mask[s] & np.isfinite(r_d) & np.isfinite(X[s, :, k]))),
                    "skip_reason": (None if val is not None else "insufficient_or_degenerate_cross_section"),
                })

    # 全集合 Alpha Model IC（d=1,2）与 t0 元信息
    t0_info: dict[tuple[int, int], dict[str, Any]] = {}
    Z_err_buf = np.zeros((N,), dtype=np.float64)
    for d in MAIN_ALPHA_HORIZONS:
        r_d_all = R_open[d]
        for i0 in range(T):
            dt_s = dates[i0]
            sel = win_mod.select_factor_return_window(
                f_joint_primary if d == 2 else F_joint_open[d],
                dates,
                t0=i0, h=d, execution_lag_open_bars=lag,
                lookback_T=lookback_T, max_missing_slots=max_miss,
            )
            sig_m = u_mask[i0] & np.all(np.isfinite(X[i0]), axis=1)
            proj_u = cs_mod.project_residuals(X[i0], Z[i0], sig_m, mode=mode, min_cross_section_n=min_cs)["residuals"]
            alpha_hat = cs_mod.alpha_exposure_from_residuals(np.asarray(proj_u, dtype=float), sel.mu_hat_f)
            ic_val = None
            ic_sp = None
            eps_resid = Z_err_buf.copy()
            ic_mask = sig_m & np.isfinite(r_d_all[i0]) & np.isfinite(alpha_hat)
            n_ic = int(ic_mask.sum())
            real_end_ok = i0 + lag + d < T
            real_end_date = dates[i0 + lag + d] if real_end_ok else None
            if holdout_mask_param is not None and real_end_date is not None and real_end_date >= holdout_mask_param:
                real_end_ok = False
            if sel.warmup_status == "ready" and real_end_ok and n_ic >= max(2, min_cs):
                zs_ic = Z[i0][ic_mask]
                rv = r_d_all[i0][ic_mask]
                bz = np.linalg.lstsq(zs_ic, rv, rcond=None)[0]
                eps_resid = rv - zs_ic @ bz
                ah = alpha_hat[ic_mask]
                ic_val = st_mod.pearson_corr(cast(Any, ah), cast(Any, eps_resid), min_n=2)
                if ic_val is not None:
                    rk_a = st_mod.average_rank(ah)
                    rk_e = st_mod.average_rank(eps_resid)
                    ic_sp = st_mod.pearson_corr(cast(Any, rk_a), cast(Any, rk_e), min_n=2)
            t0_info[(d, i0)] = {"ic": ic_val, "sel": sel, "mu": sel.mu_hat_f, "sig_mask": sig_m, "u_sig": np.asarray(proj_u, dtype=float), "n_ic": n_ic}
            for wname, wr in SAMPLE_WINDOW_MAP.items():
                if wr["start"] <= dt_s <= wr["end"]:
                    ic_rows.append({
                        "trade_date": date.fromisoformat(dt_s),
                        "model_kind": "full_set_joint",
                        "factor_set_manifest_hash": f_manifest_hash,
                        "horizon_d": int(d),
                        "return_price_basis": PRIMARY_BASIS,
                        "residual_scale_mode": mode,
                        "ic_pearson": ic_val,
                        "ic_spearman_aux": ic_sp,
                        "n_ic_cross_section": int(n_ic),
                        "realized_end_trade_date": (date.fromisoformat(real_end_date) if real_end_date else None),
                        "window_earliest_exposure_date": (date.fromisoformat(sel.window_earliest_exposure_date) if sel.window_earliest_exposure_date else None),
                        "valid_factor_return_days": int(sel.valid_factor_return_days),
                        "window_calendar_span": int(sel.window_calendar_span),
                        "warmup_status": sel.warmup_status,
                    })

    first_pred_date = next((dates[i0] for (d, i0), info in sorted(t0_info.items(), key=lambda kv: kv[0][1]) if d == 2 and info["sel"].warmup_status == "ready" and info["ic"] is not None), None)

    # 辅助：自研 RankIC 序列（逐因子 2D 面板计算后按日均值汇总） & 平均秩自相关（主窗口 d_main）
    ric_per_factor = [aux_mod.self_rank_ic_daily(X[:, :, k], R_open[2], u_mask, min_cross_section_n=min_cs) for k in range(m_cnt)]
    if ric_per_factor:
        stacked = np.vstack([np.where(np.isfinite(r), r, np.nan) for r in ric_per_factor])
        fin_cnt = np.sum(np.isfinite(stacked), axis=0)
        self_ric_daily = np.where(fin_cnt > 0, np.nansum(stacked, axis=0) / np.maximum(fin_cnt, 1), np.nan)
    else:
        self_ric_daily = np.full(T, np.nan)
    self_ric_summary_all = aux_mod.self_rank_ic_summary(self_ric_daily.tolist())

    # 因子自相关 Parquet 行（大面板限前 32 因子控制行数，逐因子调用共享辅助函数）
    ac_ac_factors = list(range(min(m_cnt, 32)))
    lag_specs = [(1, 1), (holding_bars, 2)] if holding_bars != 1 else [(1, 1)]
    for lag_b, _tag in lag_specs:
        for k in ac_ac_factors:
            res_k = aux_mod.rank_autocorr_daily(X[:, :, k], u_mask, lag_bars=lag_b, min_cross_section_n=min_cs)
            vals = res_k["values"]
            fid = factor_ids[k]
            for s in range(lag_b, T):
                dt_s = dates[s]
                if not (DEV_REPRO_WINDOW["start"] <= dt_s <= SELECTION_WINDOW["end"]):
                    continue
                ac_rows.append({
                    "trade_date": date.fromisoformat(dt_s),
                    "factor_id": fid,
                    "lag_bars": int(lag_b),
                    "source": "self_research_average_rank",
                    "rank_autocorr": vals[s] if vals[s] is not None else None,
                    "n_common_stocks": int(np.sum(u_mask[s] & u_mask[s - lag_b] & np.isfinite(X[s, :, k]) & np.isfinite(X[s - lag_b, :, k]))),
                })
    ac_lag1 = aux_mod.rank_autocorr_daily(X[:, :, 0], u_mask, lag_bars=1, min_cross_section_n=min_cs)
    ac_lagh = aux_mod.rank_autocorr_daily(X[:, :, 0], u_mask, lag_bars=holding_bars, min_cross_section_n=min_cs)
    ac_rows_clean = ac_rows

    # ---- 8. Top-N 子集联合重估辅助函数 ----
    _sub_cache: dict[tuple[int, ...], tuple[np.ndarray, np.ndarray]] = {}

    def _subset_f_series(sub_cols: tuple[int, ...], d: int, s_lo: int, s_hi: int) -> tuple[np.ndarray, np.ndarray]:
        key = (d, *sub_cols)
        if key not in _sub_cache:
            _sub_cache[key] = (np.full((T, len(sub_cols)), np.nan), np.zeros(T, dtype=bool))
        arr_c, done = _sub_cache[key]
        hi = min(s_hi, T - 1)
        for s in range(max(0, s_lo), hi + 1):
            if done[s]:
                continue
            rj = cs_mod.joint_slopes(
                R_open[d][s], X[s][:, list(sub_cols)], Z[s], mask=u_mask[s],
                mode=mode, min_cross_section_n=min_cs, min_joint_residual_df=min_df,
            )
            done[s] = True
            if rj.get("skip_reason") is None:
                arr_c[s] = np.asarray(rj["f"], dtype=float)
        return arr_c, done

    def _eval_subset_at_t0(sub_cols: tuple[int, ...], d: int, i0: int) -> tuple[float | None, int]:
        s_max = i0 - lag - d
        if s_max < 0:
            return None, 0
        s_lo = max(0, s_max - lookback_T - max_miss - 2)
        arr_c, _ = _subset_f_series(sub_cols, d, s_lo, min(s_max, T - 1))
        sel = win_mod.select_factor_return_window(
            arr_c, dates, t0=i0, h=d, execution_lag_open_bars=lag,
            lookback_T=lookback_T, max_missing_slots=max_miss,
        )
        sub_ids = [factor_ids[j] for j in sub_cols]
        info_full = t0_info.get((d, i0))
        # 子集自身信号截面残差与可实现 ε
        sig_m = u_mask[i0] & np.all(np.isfinite(X[i0][:, list(sub_cols)]), axis=1)
        u_sub = cs_mod.project_residuals(X[i0][:, list(sub_cols)], Z[i0], sig_m, mode=mode, min_cross_section_n=min_cs)["residuals"]
        mu = sel.mu_hat_f
        alpha_hat = cs_mod.alpha_exposure_from_residuals(np.asarray(u_sub, dtype=float), mu)
        ic_mask = sig_m & np.isfinite(R_open[d][i0]) & np.isfinite(alpha_hat)
        n_ic = int(ic_mask.sum())
        ic_val = None
        if sel.warmup_status == "ready" and i0 + lag + d < T and (holdout_mask_param is None or dates[i0 + lag + d] < holdout_mask_param) and n_ic >= max(2, min_cs):
            rv = R_open[d][i0][ic_mask]
            zs = Z[i0][ic_mask]
            eps = rv - zs @ np.linalg.lstsq(zs, rv, rcond=None)[0]
            ic_val = st_mod.pearson_corr(alpha_hat[ic_mask], eps, min_n=2)
        assert sub_ids and len(sub_ids) == len(sub_cols)
        assert info_full is not None
        return ic_val, n_ic

    # 预计算自研滚动 IC（自相关摘要辅助）
    f_by_id_main = {fid: F_sf_open[2][:, k] for k, fid in enumerate(factor_ids)}

    # 用于滚动 Top-N 的窗口参数按 manifest 槽位数；小样本合成测试中 min_valid 自适应可用样本避免全空
    def _rolling_pick(i0: int, h: int, n_sel: int, sk: str) -> tuple[list[str], str | None]:
        # 用共享选择器语义，但 lookback 采用 manifest T（若全样本不足 T 也按固定窗口左界判定）
        res = st_mod.select_rolling_topn_at_t0(
            f_by_id_main, t0_index=i0, h=h, execution_lag_open_bars=lag,
            lookback_days=lookback_T, min_valid_days=max(min_cs, min(lookback_T, int(lookback_T * 0.8))),
            n_select=n_sel, d=h, sort_key=sk,
        )
        return list(res.get("selected_factor_ids") or []), res.get("skip_reason")

    # ---- 9. 分窗口汇总（严格从与落盘 Parquet 同源的序列行聚合） ----
    by_sample_split: dict[str, Any] = {}
    window_summaries_internal: dict[str, Any] = {}
    for wname, wr in SAMPLE_WINDOW_MAP.items():
        w_start, w_end = wr["start"], wr["end"]
        # 单因子汇总：与 run_recompute_check 相同过滤（trade_date∈窗口 & 主口径 & factor_id,horizon_d）
        fr_sub = [r for r in fr_rows if w_start <= r["trade_date"].isoformat() <= w_end and r["return_price_basis"] == PRIMARY_BASIS]
        sf_entries: list[dict[str, Any]] = []
        for d in DEFAULT_HORIZONS:
            for k, fid in enumerate(factor_ids):
                rows_k = [r for r in fr_sub if r["factor_id"] == fid and r["horizon_d"] == d]
                non_skip = [r for r in rows_k if r["skip_reason"] is None and r["f_k"] is not None]
                if not non_skip:
                    continue
                vals = np.asarray([float(r["f_k"]) for r in rows_k if r["f_k"] is not None and math.isfinite(float(r["f_k"]))], dtype=float)
                ir_rep = _recompute_ir([r["f_k"] for r in rows_k], d)
                if vals.size >= 2:
                    sd_v = float(np.std(vals, ddof=1))
                    ir_std = math.sqrt(252.0 / d) * float(np.mean(vals)) / sd_v if sd_v > 1e-15 else None
                else:
                    sd_v = None
                    ir_std = None
                mean_f = float(np.mean(vals)) if vals.size else None
                sf_entries.append({
                    "factor_id": fid,
                    "horizon_d": int(d),
                    "return_price_basis": PRIMARY_BASIS,
                    "factor_return_mean_daily": mean_f,
                    "factor_return_ann_report": (252.0 * mean_f / float(d) if mean_f is not None else None),
                    "factor_ir_report": ir_rep,
                    "factor_ir_std_scale": ir_std,
                    "n_eff": int(vals.size),
                    "n_skipped": int(len(rows_k) - len(non_skip)),
                })

        # report_literal_comparison（raw_resid 对照，不参与主裁决）
        rl_entries: list[dict[str, Any]] = []
        if mode != "report_literal_raw_resid":
            fr_raw_vals: dict[int, list[np.ndarray]] = {d: [] for d in DEFAULT_HORIZONS}
            for d in DEFAULT_HORIZONS:
                fmat = F_sf_raw_resid[d]
                idx_w = [s for s in range(T) if w_start <= dates[s] <= w_end]
                for k in range(m_cnt):
                    col_arr = fmat[idx_w, k]
                    fr_raw_vals[d].append(col_arr)
            for k, fid in enumerate(factor_ids):
                row_d2_arr = fr_raw_vals[2][k]
                row_d2_arr = row_d2_arr[np.isfinite(row_d2_arr)]
                ir2 = float(math.sqrt(252.0 / 2.0) * np.mean(row_d2_arr) / np.std(row_d2_arr, ddof=1)) if row_d2_arr.size >= 2 and np.std(row_d2_arr, ddof=1) > 1e-15 else None
                rl_entries.append({"factor_id": fid, "horizon_d": 2, "factor_ir_report": ir2, "residual_scale_mode": "report_literal_raw_resid"})

        # Alpha Model IC 汇总（直接复用 ic_rows 过滤逻辑）
        am_horizons: list[dict[str, Any]] = []
        for d in MAIN_ALPHA_HORIZONS:
            ic_vals = [r["ic_pearson"] for r in ic_rows if w_start <= r["trade_date"].isoformat() <= w_end and r["horizon_d"] == d and r["model_kind"] == "full_set_joint"]
            mean_v, t_v, win_v, n_v, sd_v = _recompute_ic_scalars(ic_vals)
            am_horizons.append({
                "horizon_d": int(d),
                "model_ic_mean": mean_v,
                "model_ic_std": sd_v,
                "model_ic_tstat_report": t_v,
                "model_ic_win_rate": win_v,
                "t_obs": int(n_v),
            })
        am_d2 = next(h for h in am_horizons if h["horizon_d"] == 2)

        # Top-N（d=2，只在 full IC 非空的 t0 集合上评估 report_insample_topn，保证 N=m 自洽）
        d_top = 2
        w_t0_all = [i0 for i0 in range(T) if w_start <= dates[i0] <= w_end and i0 + lag + d_top < T]
        w_t0_ready = [i0 for i0 in w_t0_all if t0_info.get((d_top, i0), {}).get("ic") is not None]
        # rolling_topn 若历史预热不足也按子集函数语义产出（skip_reason 标记），insample 在 ready t0 评估
        topn_summary: list[dict[str, Any]] = []
        f_w_exp = F_sf_open[d_top][[s for s in range(T) if w_start <= dates[s] <= w_end]]
        for sk in ("factor_ir_report", "abs_factor_ir_report"):
            ins_order = st_mod.rank_factor_order(f_w_exp, factor_ids, d_top, sort_key=sk)
            for ck in ("report_insample_topn", "rolling_topn"):
                t0_set = w_t0_ready if ck == "report_insample_topn" else w_t0_all
                # 对真实长序列限定固定相位（holding_bars 步长）评估以控计算预算；小样本全评
                step_t0 = 1 if len(t0_set) <= 80 else holding_bars
                t0_eval = t0_set[::step_t0]
                if w_t0_ready and t0_eval and not t0_eval[-1]:
                    t0_eval = t0_eval + [w_t0_ready[-1]]
                for n_sel in st_mod.topn_grid_for(m_cnt):
                    group_ic: list[Any] = []
                    ns: list[int] = []
                    last_reason: str | None = None
                    # N=m 的 report_insample_topn 语义即全集合，必须在完整 w_t0_ready 上评估，
                    # 才能与 Alpha Model IC（全 t0 集合）自洽；N<m 子集曲线仍按相位抽样控预算。
                    t0_iter = w_t0_ready if (ck == "report_insample_topn" and n_sel == m_cnt) else t0_eval
                    if not t0_iter:
                        # 与 single_factor 一致：无观测窗口不产出该 topn 组摘要，避免与空 parquet 分组键不一致
                        continue
                    for i0 in t0_iter:
                        if ck == "report_insample_topn" and n_sel == m_cnt:
                            chosen_ids = list(factor_ids)
                            sub_reason = None
                            ic_v = cast(Any, t0_info[(d_top, i0)]["ic"])
                            n_ic_v = int(t0_info[(d_top, i0)]["n_ic"])
                            group_ic.append(ic_v)
                            ns.append(n_ic_v)
                            tn_rows.append({
                                "trade_date": date.fromisoformat(dates[i0]),
                                "curve_kind": ck,
                                "sort_key": sk,
                                "horizon_d": int(d_top),
                                "factor_count": int(n_sel),
                                "factor_set_manifest_hash": f_manifest_hash,
                                "return_price_basis": PRIMARY_BASIS,
                                "residual_scale_mode": mode,
                                "ic_pearson": ic_v,
                                "n_ic_cross_section": int(n_ic_v),
                                "selected_factor_ids_json": json.dumps(chosen_ids, ensure_ascii=False),
                                "skip_reason": None,
                            })
                            continue
                        if ck == "report_insample_topn":
                            chosen_ids = ins_order[:n_sel]
                            sub_reason = None
                        else:
                            chosen_ids, sub_reason = _rolling_pick(i0, d_top, n_sel, sk)
                        if sub_reason is not None or len(chosen_ids) < n_sel:
                            last_reason = sub_reason or "insufficient_rankable_factors"
                            ic_v, n_ic_v = None, 0
                        else:
                            sub_cols = tuple(sorted(factor_ids.index(cid) for cid in chosen_ids))
                            ic_v, n_ic_v = _eval_subset_at_t0(sub_cols, d_top, i0)
                        group_ic.append(ic_v)
                        ns.append(n_ic_v)
                        tn_rows.append({
                            "trade_date": date.fromisoformat(dates[i0]),
                            "curve_kind": ck,
                            "sort_key": sk,
                            "horizon_d": int(d_top),
                            "factor_count": int(n_sel),
                            "factor_set_manifest_hash": f_manifest_hash,
                            "return_price_basis": PRIMARY_BASIS,
                            "residual_scale_mode": mode,
                            "ic_pearson": ic_v,
                            "n_ic_cross_section": int(n_ic_v),
                            "selected_factor_ids_json": json.dumps(chosen_ids, ensure_ascii=False),
                            "skip_reason": (None if ic_v is not None else (sub_reason or last_reason)),
                        })
                    mean_v, t_v, win_v, n_v, sd_v = _recompute_ic_scalars(group_ic)
                    ns_valid = [n for n, v in zip(ns, group_ic) if v is not None]
                    topn_summary.append({
                        "sort_key": sk,
                        "curve_kind": ck,
                        "horizon_d": int(d_top),
                        "factor_count": int(n_sel),
                        "in_sample_selection": (ck == "report_insample_topn"),
                        "model_ic_mean": mean_v,
                        "model_ic_std": sd_v,
                        "ic_tstat": t_v,
                        "model_ic_tstat_report": t_v,
                        "ic_win_rate": win_v,
                        "model_ic_win_rate": win_v,
                        "t_obs": int(n_v),
                        "mean_n_joint_cross_section": (float(np.mean(ns_valid)) if ns_valid else None),
                        "min_n_joint_cross_section": (int(min(ns_valid)) if ns_valid else None),
                        "skip_reason": (None if n_v > 0 else last_reason),
                    })

        # Top-N N=m 与全集合自洽自检（insample, factor_ir_report）
        tn_full_d2 = next(
            (t for t in topn_summary if t["curve_kind"] == "report_insample_topn" and t["sort_key"] == "factor_ir_report" and t["factor_count"] == m_cnt),
            None,
        )
        if tn_full_d2 is not None and tn_full_d2["model_ic_mean"] is not None and am_d2["model_ic_mean"] is not None:
            assert abs(float(tn_full_d2["model_ic_mean"]) - float(am_d2["model_ic_mean"])) < 1e-12, "N=m insample Top-N 与全集合 IC 不自洽"

        # 独立稳健推断并列（单因子 f_k，双 HAC 带宽 + 非重叠 + BH q）
        inf_entries: list[dict[str, Any]] = []
        w_exp_idx = [s for s in range(T) if w_start <= dates[s] <= w_end]
        for d in DEFAULT_HORIZONS:
            for k, fid in enumerate(factor_ids):
                fser = F_sf_open[d][w_exp_idx, k]
                inf = st_mod.inference_robust(fser, d, slots=np.asarray(w_exp_idx, dtype=np.int64))
                inf_entries.append({"factor_id": fid, "horizon_d": int(d), **inf})
        inf_entries = st_mod.attach_bh_fdr(inf_entries, d_key="horizon_d", p_key="p_hac_nw")

        # 两两相关分布（窗口内 d_main 单因子收益序列）
        cd_summary, cd_rows = st_mod.correlation_distribution(F_sf_open[d_top][w_exp_idx], factor_ids, min_pair_overlap_days=max(30, min(120, lookback_T // 2)))

        # 自研辅助指标 & 行业 IC（39 行）
        ric_window_vals = [self_ric_daily[s] for s in w_exp_idx]
        ric_w_sum = aux_mod.self_rank_ic_summary(ric_window_vals)
        ind_rows = aux_mod.industry_ic_table_39(
            X[:, :, 0], R_open[2], Z, INDUSTRY_39, u_mask, min_group_n=10,
        )

        # preprocess_sensitivity：白名单 6 法（在窗口抽样 t0 上算自研 RankIC） + multiOLS（X_style 未物化披露）
        style_ref = manifest.get("style_snapshot_ref")
        x_style_ok = bool(isinstance(style_ref, Mapping) and style_ref.get("schema") == "x_style_payload_index/v1" and style_ref.get("path") and (Path(str(style_ref.get("path"))).is_file()))
        ps_raw_list: list[np.ndarray] = []
        ps_ret_list: list[np.ndarray] = []
        ps_u_list: list[np.ndarray] = []
        for s in w_exp_idx[::max(1, len(w_exp_idx) // 25 or 1)]:
            ps_raw_list.append(X[s][:, 0])
            ps_ret_list.append(R_open[2][s])
            ps_u_list.append(u_mask[s])
        ps_block = aux_mod.build_preprocess_sensitivity_block(
            raw_factor_by_day=ps_raw_list, returns_by_day=ps_ret_list, universe_mask_by_day=ps_u_list,
            min_cross_section_n=min_cs, x_style_available=False, multiOLS_value=None,
        )
        ps_block["x_style_materialized"] = x_style_ok
        ps_block["factor_id"] = factor_ids[0]

        # 辅助块（quantile_html / ap_ic_only 在主循环后按窗口填入或共享同一辅助运行结果）
        aux_block: dict[str, Any] = {
            "auxiliary": True,
            "self_rank_ic": ric_w_sum,
            "self_rank_ic_loaded_span_summary": self_ric_summary_all,
            "rank_autocorr": {
                "lag_1": {"mean": ac_lag1.get("mean"), "t_obs": ac_lag1.get("t_obs")},
                "lag_holding": {"mean": ac_lagh.get("mean"), "t_obs": ac_lagh.get("t_obs")},
            },
            "industry_ic": ind_rows,
            "preprocess_sensitivity": ps_block,
            "ap_ic_only": None,  # 下方统一 AP 集成后填
            "ap_discrepancy_explanations": [],
            "quantile_html": None,  # 下方统一填
        }
        by_sample_split[wname] = {
            "single_factor": sf_entries,
            "alpha_model": {
                "primary_horizon_d": 2,
                "horizons": am_horizons,
                "self_rank_ic_aux": ric_w_sum,
                "conclusion_disclosure": "主口径行业正交残差 Pearson IC/IR 与自研 RankIC 均为研究判据；非全 A 无幸存者偏差检验。" if manifest.get("universe_includes_delisted") else "当前存活 Universe 近似回测，剔除已退市股使纯多头反转类结论偏乐观。",
            },
            "report_literal_comparison": {
                "single_factor": rl_entries,
                "mode": "report_literal_raw_resid",
                "close_to_close_reference_note": "R_cc 对照用于报告字面口径对拍，不作为主裁决口径。",
            },
            "inference_robust": {
                "entries": inf_entries,
                "policy": "报告对齐值主复现与排序；稳健推断并列参考，不作单一硬门禁。",
            },
            "topn": topn_summary,
            "corr_distribution": cd_summary,
            "auxiliary": aux_block,
        }
        window_summaries_internal[wname] = {"corr_rows": cd_rows, "am_d2": am_d2, "sf_entries": sf_entries}

    # ---- 10. 相关矩阵 parquet 行（全载入期 d_main 单因子 f_k，m×m 有序对唯一主键） ----
    corr_rows_all: list[dict[str, Any]] = []
    _cd_full, cd_full_rows = st_mod.correlation_distribution(F_sf_open[2], factor_ids, min_pair_overlap_days=max(30, min(120, lookback_T // 2)))
    for r in cd_full_rows:
        corr_rows_all.append({
            "factor_id": str(r["factor_k"]),
            "peer_factor_id": str(r["factor_k_prime"]),
            "horizon_d": 2,
            "residual_scale_mode": mode,
            "corr": (float(r["corr"]) if r.get("corr") is not None and math.isfinite(float(r["corr"])) else None),
            "n_overlap": int(r.get("n_overlap") or 0),
            "valid": bool(r.get("valid")),
        })

    # ---- 11. AP ic_only（默认全因子，--no-ap 跳过且不生第 6 序列；环境不可用降级不阻塞） ----
    ap_status_top = "not_run"
    alphapurify_lock_obj: dict[str, Any] | None = None
    ap_source_override: str | None = None
    if no_ap:
        for wname in by_sample_split:
            by_sample_split[wname]["auxiliary"]["ap_ic_only"] = {
                "auxiliary": True, "status": "skipped", "skipped_reason": "disabled_by_no_ap",
                "degradation_kind": None, "value": None,
            }
            by_sample_split[wname]["auxiliary"]["quantile_html"] = {
                "auxiliary": True, "enabled": False, "value": None,
                "skipped_reason": "disabled_by_no_ap", "factors": {},
            }
    else:
        try:
            alphapurify_lock_obj = dict(load_ap_lock(DEFAULT_LOCK_PATH))
        except Exception:  # noqa: BLE001 - lock 文件不可读交由 preflight 精确抛错
            alphapurify_lock_obj = None

        # 构建 T4 需要的全交易日网格面板（含信号窗口前缓冲）
        grid_rows = {
            "trade_date": np.repeat(np.asarray([np.datetime64(d, "ns") for d in dates]), N),
            "stock_code": np.tile(np.asarray(codes, dtype=object), T),
            "open": o_qfq.reshape(-1).astype(np.float64),
            "close": c_qfq.reshape(-1).astype(np.float64),
        }
        panel_pl = pl.DataFrame(grid_rows).with_columns([
            pl.col("trade_date").cast(pl.Datetime("ns")),
            pl.col("stock_code").cast(pl.String),
            pl.col("open").cast(pl.Float64),
            pl.col("close").cast(pl.Float64),
        ])
        for k, fid in enumerate(factor_ids):
            col_vals = X[:, :, k].reshape(-1)
            panel_pl = panel_pl.with_columns(pl.Series(fid, [None if not math.isfinite(v) else float(v) for v in col_vals], dtype=pl.Float64))

        # 全截面自研 RankIC（含均值/年化比值），作为 AP 不可用时第 6 序列辅助对照（source 区分）
        for k, fid in enumerate(factor_ids):
            for s in range(T):
                if DEV_REPRO_WINDOW["start"] <= dates[s] <= SELECTION_WINDOW["end"]:
                    val = float(ric_per_factor[k][s]) if k < len(ric_per_factor) and math.isfinite(float(ric_per_factor[k][s])) else None
                    if val is not None and math.isfinite(val):
                        ap_aux_rows.append({
                            "trade_date": date.fromisoformat(dates[s]),
                            "factor_id": fid,
                            "horizon_d": 2,
                            "metric_kind": "rank_ic",
                            "value": float(val),
                            "source": "self_research",
                        })

        ap_work = root / "runs" / f"research-ap-{new_run_id('ap')}"
        ap_work.mkdir(parents=True, exist_ok=True)
        task_base = {
            "horizons": [1, 2, 3, 4, 5],
            "price_col": "open",
            "fac_shift": lag,
            "execution_lag_open_bars": lag,
            "holding_bars": holding_bars,
            "rebalance_periods": [holding_bars],
            "bins": 5,
            "rank_ic": True,
            "min_cross_section_n": min_cs,
            "factors": list(factor_ids),
            "trade_dates": list(dates),
            "universe_codes": list(codes),
            "signal_start": DEV_REPRO_WINDOW["start"],
            "signal_end": min(SELECTION_WINDOW["end"], max_loaded_trade_date) if not holdout_metrics_included else max_loaded_trade_date,
            "rebalance_phase_anchor_date": anchor_date,
            "compare_self_rank_ic": True,
            "per_factor_timeout_seconds": 30.0,
            "batch_timeout_cap_seconds": 3600.0,
        }
        ap_res: dict[str, Any]
        try:
            ap_res = run_ap_ic_only_bridge(
                dict(task_base),
                panel_pl,
                out_dir=ap_work / "ic_out",
                ap_venv=ap_venv,
                work_dir=ap_work / "ic_work",
            )
        except FactorCliError:
            raise
        except Exception as exc:  # noqa: BLE001 - T4 辅助块非致命异常一律降级不阻塞主报告
            ap_res = {
                "status": "degraded", "degradation_kind": "ap_ic_only_unavailable",
                "skipped_reason": f"{type(exc).__name__}: {exc}", "ap_consistency_status": "not_run", "factors": {},
            }

        ap_degradation_kind = ap_res.get("degradation_kind")
        ap_skipped = ap_res.get("skipped_reason")
        ap_status_str = str(ap_res.get("status") or ("ok" if not ap_degradation_kind else "degraded"))
        ap_status_top = str(ap_res.get("ap_consistency_status") or "not_run")
        ap_source_override = ap_res.get("ap_source_override")
        if ap_res.get("alphapurify_lock") and isinstance(ap_res.get("alphapurify_lock"), dict):
            alphapurify_lock_obj = ap_res.get("alphapurify_lock")

        # 解析 signal_ic.parquet 写第 6 序列，并生成差异解释列表
        explanations: list[str] = []
        f_ap = ap_res.get("factors") or {}
        ap_comp_map: dict[str, Any] = {}
        ap_hz_summary_map: dict[str, Any] = {}
        if isinstance(f_ap, Mapping):
            for fid, f_entry in f_ap.items():
                if not isinstance(f_entry, Mapping):
                    continue
                hz_map = f_entry.get("horizons") or {}
                for h_k, h_v in hz_map.items():
                    files = (h_v or {}).get("files") or {}
                    sig_p = files.get("signal_ic_parquet")
                    if sig_p and Path(str(sig_p)).is_file():
                        sdf = pl.read_parquet(str(sig_p))
                        for row in sdf.iter_rows(named=True):
                            sd = _iso(row.get("signal_date")) if row.get("signal_date") is not None else None
                            if sd and row.get("ic") is not None:
                                ap_aux_rows.append({
                                    "trade_date": date.fromisoformat(sd),
                                    "factor_id": str(fid),
                                    "horizon_d": int(h_k),
                                    "metric_kind": ("rank_ic" if f_entry.get("metric_prefix", "ap_rank_ic_") == "ap_rank_ic_" else "ic"),
                                    "value": float(row["ic"]),
                                    "source": "alphapurify_ic_only",
                                })
                    cmp_d = (h_v or {}).get("rank_ic_comparison") or {}
                    if cmp_d:
                        ap_comp_map[f"{fid}|d={h_k}"] = _clean_json({
                            k_cmp: cmp_d.get(k_cmp) for k_cmp in (
                                "common_dates", "self_valid_dates", "ap_valid_dates",
                                "mean_abs_rank_ic_diff", "max_abs_rank_ic_diff", "p95_abs_rank_ic_diff",
                                "mismatch_flag", "discrepancy_reason", "ap_consistency_status",
                            )
                        })
                    ap_hz_summary_map[f"{fid}|d={h_k}"] = _clean_json((h_v or {}).get("summary") or {})
                    reason = cmp_d.get("discrepancy_reason")
                    if reason and reason != "none":
                        explanations.append(f"{fid} d={h_k}: discrepancy_reason={reason} max_abs_diff={cmp_d.get('max_abs_rank_ic_diff')}")
        for wname in by_sample_split:
            by_sample_split[wname]["auxiliary"]["ap_ic_only"] = _clean_json({
                "auxiliary": True,
                "status": ap_status_str,
                "skipped_reason": ap_skipped,
                "degradation_kind": ap_degradation_kind,
                "ap_consistency_status": ap_status_top,
                "bridge_ic_entry_mode": ap_res.get("bridge_ic_entry_mode"),
                "label_semantics": ap_res.get("label_semantics"),
                "n_factors_evaluated": len(f_ap),
                "horizon_summaries": ap_hz_summary_map,
                "rank_ic_comparisons": ap_comp_map,
            })
            by_sample_split[wname]["auxiliary"]["ap_discrepancy_explanations"] = explanations[:50]

        # quantile_html 辅助（默认按 selection_source 与因子数决定，--all-factors / --quantile-factors 显式控制）
        quant_arg = quantile_factors
        try:
            q_res = run_ap_quantile_html_bridge(
                panel_pl,
                factor_ids=factor_ids,
                selection_source=str((manifest.get("selection") or {}).get("selection_source") or "report191"),
                quantile_factors_arg=(quant_arg.split(",") if isinstance(quant_arg, str) else (list(quant_arg) if isinstance(quant_arg, (list, tuple)) else None)),
                all_factors=bool(all_factors),
                out_dir=ap_work / "quantile_out",
                work_dir=ap_work / "quantile_work",
                ap_venv=ap_venv,
                total_timeout_seconds=float(ap_total_timeout_seconds),
                holding_bars=holding_bars,
            )
        except FactorCliError:
            raise
        except Exception as exc:  # noqa: BLE001 - quantile_html 非致命辅助降级
            q_res = {
                "auxiliary": True, "enabled": True, "status": "degraded",
                "degradation_kind": "ap_quantile_html_partial_timeout",
                "skipped_reason": f"{type(exc).__name__}: {exc}", "partial_timeout": False,
                "factors": {}, "diagnostic_scope": "research_diagnostic_only_not_lp_nav",
                "execution_lag_open_bars": lag, "holding_bars": holding_bars,
                "cost_assumptions": {"commission_rate": 0.0003, "slippage_rate": 0.0, "stamp_tax_rate": 0.001},
            }
        for wname in by_sample_split:
            by_sample_split[wname]["auxiliary"]["quantile_html"] = _clean_json(q_res)
    # end AP branch

    # --no-ap 时也不运行 quantile（已填 skipped）；非 --no-ap 若 quantile 提前未跑兜底填 skipped
    for wname in by_sample_split:
        aux_b = by_sample_split[wname]["auxiliary"]
        if aux_b.get("quantile_html") is None:
            aux_b["quantile_html"] = {
                "auxiliary": True, "enabled": False, "value": None,
                "skipped_reason": "quantile_html_not_enabled", "factors": {},
            }

    # ---- 12. 分年度汇总 & 可选 local_screen_abs_ir_v1 门控与 draft 候选 ----
    by_year: dict[str, Any] = {}
    for y in sorted({d[:4] for d in dates}):
        y_ic = [r["ic_pearson"] for r in ic_rows if str(r["trade_date"]).startswith(y) and r["horizon_d"] == 2]
        mean_v, t_v, win_v, n_v, _ = _recompute_ic_scalars(y_ic)
        by_year[y] = {"model_ic_mean_d2": mean_v, "model_ic_tstat_d2": t_v, "win_rate_d2": win_v, "t_obs_d2": int(n_v)}

    candidate_out: dict[str, Any] | None = None
    gate_snapshot_path: Path | None = None
    if run_selection_rule == "local_screen_abs_ir_v1":
        # 门控窗口固定 dev_repro（非 Holdout），因子不足 191 时 run_local_screen 按输入子集计算
        dev_idx = [s for s in range(T) if DEV_REPRO_WINDOW["start"] <= dates[s] <= DEV_REPRO_WINDOW["end"]]
        f_mats = {d: {fid: F_sf_open[d][dev_idx, k] for k, fid in enumerate(factor_ids)} for d in DEFAULT_HORIZONS}
        gate_snap = selection_rules.run_local_screen(f_mats, config={"factor_ids": factor_ids})
        run_id = new_run_id("research")
        gate_snapshot_path = root / "runs" / run_id / "gate_snapshot.json"
        write_json_atomic(gate_snapshot_path, _clean_json(gate_snap), exclusive=True)
        per_det = gate_snap.get("per_factor_detail") or []
        selected = [str(r["factor_id"]) for r in per_det if r.get("selected") and str(r.get("factor_id")) in factor_ids]
        if not selected:
            sel_canon = gate_snap.get("selected_factor_ids_canonical") or []
            selected = [str(x) for x in sel_canon if str(x) in factor_ids]
        if not selected:
            raise FactorCliError("invalid_arguments", "local_screen_abs_ir_v1 在当前样本上未选出任何因子，不生成空 draft")
        if emit_candidate_manifest is not None:
            cand_p = Path(emit_candidate_manifest if isinstance(emit_candidate_manifest, str) and emit_candidate_manifest else str(root / "manifests" / f"candidate_draft_{run_id}.json")).resolve()
            cand_p.parent.mkdir(parents=True, exist_ok=True)
            gate_local_name = f"{cand_p.stem}_gate_snapshot.json"
            gate_local_p = cand_p.parent / gate_local_name
            if gate_local_p.exists():
                raise FactorCliError("factor_set_version_conflict", f"候选 gate 快照文件已存在（不可变）: {gate_local_p}")
            shutil.copyfile(gate_snapshot_path, gate_local_p)
            cand = json.loads(json.dumps(manifest, ensure_ascii=False))
            cand["factor_ids"] = list(selected)
            cand["excluded_factors"] = [f for f in factor_ids if f not in selected]
            cand["exclusion_reason"] = "local_screen_abs_ir_v1 未入选" if cand["excluded_factors"] else None
            cand["selection"] = {
                "selection_source": "local_screened",
                "screening_window": {"start": DEV_REPRO_WINDOW["start"], "end": DEV_REPRO_WINDOW["end"]},
                "random_seed": None,
                "selection_rule_version": "local_screen_abs_ir_v1",
                "evaluated_metrics_note": "dev_repro 窗口内 local_screen_abs_ir_v1 冻结阈值门控结果（非单因子事后挑选，draft 待人工审批）",
            }
            cand["gate_metrics_snapshot_ref"] = {
                "uri": gate_local_name,
                "sha256": sha256_file(gate_local_p),
                "evaluated_window": {"start": DEV_REPRO_WINDOW["start"], "end": DEV_REPRO_WINDOW["end"]},
                "excluded_holdout": True,
            }
            cand["approval"] = {
                "status": "draft",
                "approved_by": None,
                "approved_at": None,
                "approval_note": "由 qstock-factor research 生成的 draft 候选清单；绝不自动修改 approved_default 指针或注册正式版本。",
            }
            # style_snapshot_ref 相对 URI 以原 manifest 所在目录为基准重解析，保证候选落新目录后自洽
            sref = cand.get("style_snapshot_ref")
            if isinstance(sref, dict) and isinstance(sref.get("uri"), str):
                su = Path(sref["uri"])
                if not su.is_absolute():
                    base_dir_for_ref = manifest_path.parent if manifest_path is not None else Path.cwd()
                    sref["uri"] = str((base_dir_for_ref / su).resolve())
            contracts.refresh_hashes(cand)
            # 自校验 manifest（不校验 gate 文件路径存在性之外的业务态；文件已落盘在旁）
            cand_errs = man_mod.validate_factor_set_manifest(cand, ref_base_dir=cand_p.parent, check_files=True)
            if cand_errs:
                raise FactorCliError("manifest_schema_invalid", f"候选 manifest 自校验未过: {cand_errs[:5]}")
            try:
                write_json_atomic(cand_p, cand, exclusive=True)
            except FileExistsError as exc:
                raise FactorCliError("factor_set_version_conflict", f"候选 manifest 路径已存在: {cand_p}") from exc
            candidate_out = {"path": str(cand_p.resolve()), "manifest_hash": cand["manifest_hash"], "factor_ids": list(cand["factor_ids"]), "approval_status": "draft"}
    else:
        run_id = new_run_id("research")

    # ---- 13. Holdout 块（占位 or unseal_once 首次解封指标） ----
    holdout_block_split: dict[str, Any]
    if holdout_metrics_included:
        # 首次解封只在通过门禁后计算 Holdout 段 d=2 指标
        h_dates_idx = [i for i, d in enumerate(dates) if HOLDOUT_START <= d <= HOLDOUT_END and i + lag + 2 < T]
        h_ic_list: list[float] = []
        for i0 in h_dates_idx:
            info = t0_info.get((2, i0))
            if info and info.get("ic") is not None:
                h_ic_list.append(float(info["ic"]))
        mean_v, t_v, win_v, n_v, sd_v = _recompute_ic_scalars(h_ic_list)
        holdout_block_split = {
            "single_factor": [],
            "alpha_model": {"horizons": [{"horizon_d": 2, "model_ic_mean": mean_v, "model_ic_std": sd_v, "model_ic_tstat_report": t_v, "model_ic_win_rate": win_v, "t_obs": n_v}]},
            "report_literal_comparison": {"single_factor": []},
            "inference_robust": {"entries": []},
            "topn": [],
            "corr_distribution": {},
            "auxiliary": {"auxiliary": True},
        }
        holdout_split_obj: dict[str, Any] = holdout_block_split
    else:
        holdout_split_obj = {
            "window_start": HOLDOUT_START,
            "window_end": HOLDOUT_END,
            "holdout_state": h_state,
            "metrics_included": False,
        }
    by_sample_split["holdout"] = holdout_split_obj  # type: ignore[assignment]

    ledger_sha_final_for_metrics = ledger_sha
    metrics: dict[str, Any] = {
        "schema_version": "factor_research_report/v2",
        "report_id": run_id,
        "created_at": utc_now_iso(),
        "report_kind": ("holdout_acceptance" if holdout_metrics_included else "factor_set_research"),
        "identity": {
            "factor_set_id": str(manifest["factor_set_id"]),
            "factor_set_version": str(manifest["factor_set_version"]),
            "factor_set_manifest_hash": str(manifest["manifest_hash"]),
            "approval_status_snapshot": str((manifest.get("approval") or {}).get("status") or "candidate"),
            "formula_version": str(manifest.get("formula_version") or "gtja191_v1"),
            "formula_set_hash": str(manifest["formula_set_hash"]),
            "op_semantics_version": str(manifest.get("op_semantics_version") or "ops_v1"),
            "risk_model_version": str(manifest.get("risk_model_version") or "cne5_avail_report14_v1"),
            "universe_rule_version": str(manifest.get("universe_rule_version") or input_manifest.get("universe_rule_version") or "hs_a_non_st_bj_excl_pit_sw_v1"),
            "input_data_version": in_idv,
            "research_config_hash": str(manifest["research_config_hash"]),
            "residual_scale_mode": mode,
            "winsorize_mean_3sd": mode == "spec_recommended_zresid",
        },
        "time_and_sample_contract": {
            "return_price_basis_primary": PRIMARY_BASIS,
            "return_price_basis_secondary": SECONDARY_BASIS,
            "execution_lag_open_bars": lag if lag == 1 else 1,
            "holding_bars_primary": 2,
            "d_main": 2,
            "single_factor_horizons": [1, 2, 3, 4, 5],
            "min_cross_section_n": min_cs,
            "min_joint_residual_df": min_df,
            "factor_return_lookback_T": lookback_T,
            "warmup_max_missing_slots": max_miss,
            "step1_neutralization_matrix": "X_industry_39",
            "rebalance_phase_anchor_date": anchor_date,
            "factor_ids_evaluated": list(factor_ids),
            "n_factors_evaluated": len(factor_ids),
            "sample_windows": {
                "dev_repro": {"start": DEV_REPRO_WINDOW["start"], "end": DEV_REPRO_WINDOW["end"]},
                "selection": {"start": SELECTION_WINDOW["start"], "end": SELECTION_WINDOW["end"]},
                "holdout": {"start": HOLDOUT_START, "end": HOLDOUT_END},
            },
            "as_of_trade_date": max_loaded_trade_date,
            "full_joint_factor_return_start": full_joint_start,
            "first_predictable_trade_date": first_pred_date,
            "window_calendar_span": None,
            "valid_factor_return_days": None,
        },
        "holdout": {
            "holdout_state": h_state,
            "window_start": HOLDOUT_START,
            "window_end": HOLDOUT_END,
            "holdout_access_mode": access_mode,
            "unseal_id": (str(unseal_id) if (holdout_metrics_included and unseal_id) else None),
            "unseal_run_id": (run_id if holdout_metrics_included else None),
            "unsealed_manifest_hash": (mhash if holdout_metrics_included else None),
            "unsealed_research_config_hash": (rhash if holdout_metrics_included else None),
            "holdout_ledger_sha256": ledger_sha_final_for_metrics,
            "holdout_metrics_included": holdout_metrics_included,
            "holdout_sealed_notice": (
                "Holdout 未解封，本报告不含 2022-01-04 及以后样本指标，数据已在载入层硬截断。"
                if not holdout_metrics_included else
                "本次为 T5 账本授权的一次性 Holdout 解封检验（unseal_once），结果不构成未触碰样本外重复迭代依据。"
            ),
            "global_holdout_state_note": global_note,
        },
            "universe_disclosure": {
            "universe_rule_version": str(manifest.get("universe_rule_version") or "hs_a_non_st_bj_excl_pit_sw_v1"),
            "universe_includes_delisted": bool(manifest.get("universe_includes_delisted")),
            "delisted_staging_ref": manifest.get("delisted_staging_ref"),
            "delisted_missing_ratio_by_year": {},
            "missing_stock_days_estimate": None,
            "missing_stock_days_basis": "frozen_baseline_estimate",
            "n_stocks_by_year": {y: N for y in sorted({d[:4] for d in dates})},
            "bj_excluded_count": int(u_res.bj_excluded_count),
            "suspended_excluded_stock_days": int(u_res.excluded_suspended_stock_days),
            "is_st_locf_share": (float(np.nansum(np.where(u_mask, cast(Any, _sliced("is_st")), 0.0)) / max(1.0, float(np.sum(u_mask)))) if _sliced("is_st") is not None and np.sum(u_mask) > 0 else 0.0),
            "input_snapshot_as_of_date": str(input_manifest.get("date_end") or max_loaded_trade_date),
            "non_pit_disclosure": ["输入快照为封板截面口径；行业归属来自申万行业分类生效日期 PIT 映射，未披露成分行业缺失逐日补全比例。"],
        },
        "survivorship_footer_present": True,
        "ap_consistency_status": ap_status_top if ap_status_top in ("ok", "warning_unexplained", "not_run") else "not_run",
        "by_sample_split": by_sample_split,
        "by_year": by_year,
        "single_factor_table_reference": {
            "report_table7_ann": None,
            "report_table8_ir": None,
            "report_table9_ic": None,
            "report_table9_tstat": None,
            "report_table9_win_rate": None,
            "table10_ref": None,
            "report_fig20_mean_corr": -0.0057,
            "report_fig20_abs_corr_lt_0_1": 0.94,
        },
        "provenance_and_audit": {
            "input_files": input_files_audit,
            "run_manifest_ref": {"path": f"runs/{run_id}/run_manifest.json"},
            "alphapurify_lock": _clean_json(alphapurify_lock_obj),
            "ap_source_override": ap_source_override,
            "cost_assumptions_ap_quantile": (
                _clean_json((by_sample_split["dev_repro"]["auxiliary"].get("quantile_html") or {}).get("cost_assumptions"))
                if not no_ap else None
            ),
            "series_files": [],
            "recompute_check": {
                "performed": True, "method": "independent_disk_parquet_reaggregation_v1",
                "max_abs_diff_factor_ir_report": 0.0, "max_abs_diff_model_ic_mean": 0.0,
                "max_abs_diff_model_ic_tstat": 0.0, "max_abs_diff_win_rate": 0.0,
                "tolerance": 1e-10, "passed": True,
            },
        },
    }
    if ap_source_override:
        metrics["provenance_and_audit"]["ap_source_override"] = ap_source_override

    # ---- 14. 构造 Parquet frames（显式 schema 防 None 列 dtype 推断失败） ----
    series_frames = _build_series_frames(
        fr_rows=fr_rows, ic_rows=ic_rows, tn_rows=tn_rows, ac_rows=ac_rows_clean, corr_rows=corr_rows_all,
        ap_aux_rows=ap_aux_rows, include_ap=not no_ap, mode=mode, mhash=f_manifest_hash, factor_ids=factor_ids,
    )

    run_manifest_doc = {
        "run_id": run_id,
        "kind": "research",
        "created_at": utc_now_iso(),
        "input_data_version": in_idv,
        "factor_snapshot_id": fs_manifest.get("snapshot_id"),
        "factor_set_manifest_hash": mhash,
        "research_config_hash": rhash,
        "residual_scale_mode": mode,
        "no_ap": bool(no_ap),
        "start": start,
        "end": end,
        "max_loaded_trade_date": max_loaded_trade_date,
        "holdout_metrics_included": holdout_metrics_included,
        "unseal_id": unseal_id,
        "manifest_path": str(manifest_path) if manifest_path else None,
        "gate_snapshot_path": str(gate_snapshot_path) if gate_snapshot_path else None,
    }

    def _on_published(final_dir: Path) -> None:
        # 将 AP quantile_html 暂存 HTML 复制到报告目录 auxiliary/ap_quantile/<fid>/<name> 供 report.md 相对链接打开
        q_meta = (by_sample_split["dev_repro"]["auxiliary"].get("quantile_html") or {}) if not no_ap else {}
        q_factors = q_meta.get("factors") or {}
        if q_factors:
            dest_root = final_dir / "auxiliary" / "ap_quantile"
            for fid, fobj in q_factors.items():
                files = (fobj or {}).get("files") or {}
                for fname, src_ref in files.items():
                    # 源文件在 ap_work/quantile_out/<fid>/<fname>（文件名以 basename 定位，防目录穿越）
                    base_name = Path(str(fname)).name
                    cand_srcs = [
                        Path(str(src_ref)) if str(src_ref).startswith("/") else Path(""),
                        (Path(ap_work_str) / "quantile_out" / str(fid) / base_name),
                    ]
                    for cs in cand_srcs:
                        if str(cs) and cs.is_file():
                            dp = dest_root / str(fid) / base_name
                            dp.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copyfile(cs, dp)
                            break
        if holdout_metrics_included and unseal_id:
            ev = {
                "event_type": "unseal_completed",
                "unseal_id": unseal_id,
                "run_id": run_id,
                "created_at": utc_now_iso(),
                "factor_set_manifest_hash": mhash,
                "research_config_hash": rhash,
                "holdout_window": {"start": HOLDOUT_START, "end": HOLDOUT_END},
                "metrics_artifact_path": str(final_dir / "metrics.json"),
                "metrics_artifact_sha256": sha256_file(final_dir / "metrics.json"),
                "metrics_file_sha256_list": [sha256_file(p) for p in sorted((final_dir / "series").glob("*.parquet"))],
                "completed_at": utc_now_iso(),
            }
            ho_mod.append_holdout_event(root, ev)

    # ap_work 仅在非 --no-ap 分支存在；绑定字符串供闭包使用
    ap_work_str = str(ap_work) if not no_ap else ""

    try:
        pub = write_research_report(
            root,
            run_id,
            metrics=metrics,
            series_frames=series_frames,
            input_files=input_files_audit,
            run_manifest=run_manifest_doc,
            on_published=_on_published,
            receipt_extra={"max_loaded_trade_date": max_loaded_trade_date},
        )
    except Exception as exc:
        if holdout_metrics_included and unseal_id:
            try:
                ho_mod.append_holdout_event(root, {
                    "event_type": "unseal_failed",
                    "unseal_id": unseal_id,
                    "run_id": run_id,
                    "created_at": utc_now_iso(),
                    "factor_set_manifest_hash": mhash,
                    "research_config_hash": rhash,
                    "holdout_window": {"start": HOLDOUT_START, "end": HOLDOUT_END},
                    "failed_at": utc_now_iso(),
                    "failure_reason": f"{type(exc).__name__}: {exc}"[:400],
                    "partial_metrics_written": False,
                })
            except Exception as ledger_exc:  # noqa: BLE001
                import sys

                sys.stderr.write(f"unseal_failed 事件追加失败（保留原失败上抛）: {type(ledger_exc).__name__}: {ledger_exc}\n")
        if isinstance(exc, FactorCliError):
            raise
        raise FactorCliError("recompute_check_failed", f"研究报告发布失败: {type(exc).__name__}: {exc}") from exc

    out_result: dict[str, Any] = {
        "status": "ok",
        "run_id": run_id,
        "report_dir": pub["report_dir"],
        "metrics_path": pub["metrics_path"],
        "report_path": pub["report_path"],
        "report_md": pub["report_path"],
        "metrics_sha256": pub["metrics_sha256"],
        "max_loaded_trade_date": max_loaded_trade_date,
        "holdout_metrics_included": holdout_metrics_included,
        "recompute_check_passed": bool(pub["recompute_check"]["passed"]),
        "ap_consistency_status": metrics["ap_consistency_status"],
        "no_ap": bool(no_ap),
    }
    if candidate_out is not None:
        out_result["candidate_manifest"] = candidate_out
    return _clean_json(out_result)


def _df_or_empty(rows: list[dict[str, Any]], schema: dict[str, Any]) -> pl.DataFrame:
    if rows:
        return pl.DataFrame(rows, schema_overrides=schema)
    return pl.DataFrame(schema=schema)


def _build_series_frames(
    *,
    fr_rows: list[dict[str, Any]],
    ic_rows: list[dict[str, Any]],
    tn_rows: list[dict[str, Any]],
    ac_rows: list[dict[str, Any]],
    corr_rows: list[dict[str, Any]],
    ap_aux_rows: list[dict[str, Any]],
    include_ap: bool,
    mode: str,
    mhash: str,
    factor_ids: Sequence[str],
) -> dict[str, pl.DataFrame]:
    frames: dict[str, pl.DataFrame] = {}
    frames["series/factor_returns_daily.parquet"] = _df_or_empty(fr_rows, {
        "trade_date": pl.Date, "factor_id": pl.String, "horizon_d": pl.Int32,
        "return_price_basis": pl.String, "residual_scale_mode": pl.String, "winsorize_mean_3sd": pl.Boolean,
        "f_k": pl.Float64, "factor_set_manifest_hash": pl.String, "realized_end_trade_date": pl.Date,
        "n_cross_section": pl.Int64, "skip_reason": pl.String,
    })
    frames["series/alpha_ic_daily.parquet"] = _df_or_empty(ic_rows, {
        "trade_date": pl.Date, "model_kind": pl.String, "factor_set_manifest_hash": pl.String,
        "horizon_d": pl.Int32, "return_price_basis": pl.String, "residual_scale_mode": pl.String,
        "ic_pearson": pl.Float64, "ic_spearman_aux": pl.Float64, "n_ic_cross_section": pl.Int64,
        "realized_end_trade_date": pl.Date, "window_earliest_exposure_date": pl.Date,
        "valid_factor_return_days": pl.Int64, "window_calendar_span": pl.Int64, "warmup_status": pl.String,
    })
    frames["series/topn_ic_daily.parquet"] = _df_or_empty(tn_rows, {
        "trade_date": pl.Date, "curve_kind": pl.String, "sort_key": pl.String, "horizon_d": pl.Int32,
        "factor_count": pl.Int32, "factor_set_manifest_hash": pl.String, "return_price_basis": pl.String,
        "residual_scale_mode": pl.String, "ic_pearson": pl.Float64, "n_ic_cross_section": pl.Int64,
        "selected_factor_ids_json": pl.String, "skip_reason": pl.String,
    })
    frames["series/factor_autocorr_daily.parquet"] = _df_or_empty(ac_rows, {
        "trade_date": pl.Date, "factor_id": pl.String, "lag_bars": pl.Int32,
        "source": pl.String, "rank_autocorr": pl.Float64, "n_common_stocks": pl.Int64,
    })
    frames["series/factor_return_corr_matrix.parquet"] = _df_or_empty(corr_rows, {
        "factor_id": pl.String, "peer_factor_id": pl.String, "horizon_d": pl.Int32,
        "residual_scale_mode": pl.String, "corr": pl.Float64, "n_overlap": pl.Int64, "valid": pl.Boolean,
    })
    if include_ap:
        # 主键 (trade_date, factor_id, horizon_d, metric_kind, source) 去重防合并时源重叠
        dedup: dict[tuple[Any, ...], dict[str, Any]] = {}
        for r in ap_aux_rows:
            key = (str(r["trade_date"]), str(r["factor_id"]), int(r["horizon_d"]), str(r["metric_kind"]), str(r["source"]))
            dedup[key] = r
        frames["series/ap_aux_ic_daily.parquet"] = _df_or_empty(list(dedup.values()), {
            "trade_date": pl.Date, "factor_id": pl.String, "horizon_d": pl.Int32,
            "metric_kind": pl.String, "value": pl.Float64, "source": pl.String,
        })
    assert mode and mhash and factor_ids
    return frames
