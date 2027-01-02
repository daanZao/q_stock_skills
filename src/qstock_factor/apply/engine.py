"""T8 (#470) 组合构建 `apply` 引擎（首版仅交付 `--mode signal`，T9 交付 backtest/账本）。

主流程严格 fail-closed 顺序：
1. 参数/CLI 组合校验（exit 2）→ Manifest/输入/因子快照完整性、IDV、因子列与 X_style 预检（exit 1）。
2. Holdout 账本门禁先于任何 Holdout 物理行读取；信号默认目标日为快照最近已收盘交易日（§1.2 防线②）。
3. E(ε) 与 T7 研究完全同一代码路径（`joint_slopes` + `select_factor_return_window` + `project_residuals` + `alpha_exposure_from_residuals`），
   信号窗只依赖 `s <= i0 - (lag + h)` 的已实现收益，绝不偷看未来收益。
4. 基准 `b` L4 可用性（信号不可用时优先判 `signal_unavailable_hold_prev`，基准单独不可用且信号可用时抛 `benchmark_constraints_unavailable` 且不写 target_weights）。
5. `solve_lp_step`（scipy HiGHS，`optimal`/`optimal_relaxed`/hold_prev 6 态严格映射，绝不手工裁剪权重）。
6. 内存组装 → 临时目录 `.tmp-<run_id>` 落盘 → 从磁盘 Parquet 独立重算 `signal_consistency_check` / `recompute_check`
   全部通过才 `os.rename` 原子发布，随后写 `runs/<run_id>` 与 `registry/output_index.jsonl`。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any, cast

import numpy as np
import polars as pl

from qstock_factor import constants
from qstock_factor.domain import contracts as domain_contracts
from qstock_factor.domain import universe as uni_mod
from qstock_factor.errors import FactorCliError
from qstock_factor.risk.benchmark import load_benchmark_weights
from qstock_factor.risk.x_style_store import load_x_style_from_manifest
from qstock_factor.store import holdout as ho_mod
from qstock_factor.store import input_snapshot as ins
from qstock_factor.store import manifests as mans
from qstock_factor.store import runs as runs_mod
from qstock_factor.store.snapshots import load_factor_snapshot

from ..research import cross_section as cs_mod
from ..research import engine as reng
from ..research import windows as win_mod
from . import limits as lim_mod
from . import lp as lp_mod
from . import params as pm

EMPTY_LEDGER_SHA = "sha256:" + hashlib.sha256(b"").hexdigest()
HOLDOUT_START = constants.HOLDOUT_START
HOLDOUT_END = constants.HOLDOUT_END
SUMMARY_SCHEMA_VERSION = "factor_application_summary/v1"

BARE_PREFIXES_EXCLUDED = ("bj.", "8", "4")


def _iso(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, date):
        return val.isoformat()
    s = str(val).strip()
    if not s:
        return ""
    if len(s) >= 10 and s[4] == "-":
        return s[:10]
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return s


def _bare(code: Any) -> str:
    s = str(code).strip()
    parts = s.split(".")
    for p in parts:
        if len(p) == 6 and p.isdigit():
            return p
    digits = "".join(ch for ch in s if ch.isdigit())
    return digits[-6:]


def resolve_weight_stage(
    *,
    command_mode: str,
    simulation_mode: str = "tradable_sim",
    as_of_open: bool = False,
    open_input_snapshot: str | Path | None = None,
) -> tuple[str, bool]:
    """`weight_stage` 四场景映射，返回 `(weight_stage, open_locks_unresolved)`（Spec §5.7）。

    - signal 默认收盘信号：`planned_at_signal_close` / `True`
    - signal `--as-of-open` + `--open-input-snapshot`：`executable_at_open` / `False`
    - backtest `tradable_sim` / `report_sim`：`executable_at_open` / `False`
    - `--as-of-open` 仅 signal 且必须与 `--open-input-snapshot` 成对（违反 exit 2）。
    """
    if as_of_open and not open_input_snapshot:
        raise FactorCliError("invalid_arguments", "--as-of-open 必须与 --open-input-snapshot 成对提供")
    if open_input_snapshot and not as_of_open:
        raise FactorCliError("invalid_arguments", "--open-input-snapshot 仅在 --as-of-open 时可提供")
    if command_mode == "backtest" and as_of_open:
        raise FactorCliError("invalid_arguments", "--as-of-open 仅允许用于 --mode signal")
    if command_mode == "signal":
        if as_of_open:
            return "executable_at_open", False
        return "planned_at_signal_close", True
    if command_mode == "backtest":
        if simulation_mode not in ("tradable_sim", "report_sim"):
            raise FactorCliError("invalid_arguments", f"非法 simulation_mode={simulation_mode!r}")
        return "executable_at_open", False
    raise FactorCliError("invalid_arguments", f"非法 command_mode={command_mode!r}")


def in_delist_period_mask(
    namechange_rows: Sequence[Mapping[str, Any]] | None,
    codes: Sequence[str],
    trade_date_iso: str,
) -> np.ndarray:
    """PIT 退市整理期掩码：`ann_date <= t` 且 `start_date <= t <= end_date`（`end_date` 空为开区间）且名称含 `退`。

    绝不按 `delist_date` 回填回溯历史退市整理期；当日无 PIT 名称变更记录的股票一律为 False。
    """
    t = _iso(trade_date_iso)
    bare_codes = [_bare(c) for c in codes]
    out = np.zeros(len(bare_codes), dtype=bool)
    pos = {c: i for i, c in enumerate(bare_codes)}
    for row in namechange_rows or []:
        code_raw = row.get("ts_code") or row.get("stock_code") or row.get("code")
        if not code_raw:
            continue
        code = _bare(code_raw)
        if code not in pos:
            continue
        name = str(row.get("name") or row.get("code_name") or row.get("name_change") or "")
        if "退" not in name:
            continue
        ann_raw = row.get("ann_date")
        ann = _iso(ann_raw) if ann_raw not in (None, "") else ""
        sd = _iso(row.get("start_date")) if row.get("start_date") not in (None, "") else ""
        ed = _iso(row.get("end_date")) if row.get("end_date") not in (None, "") else ""
        if not ann or ann > t or not sd or sd > t:
            continue
        if ed and t > ed:
            continue
        out[pos[code]] = True
    return out


def _check_x_style_ref_materialized(manifest: Mapping[str, Any], *, ref_base_dir: Path) -> None:
    """把占位 `x_style_snapshot_spec_reference/v1` 统一前置映射为 `style_snapshot_not_materialized`。

    真正的 `risk_model_mismatch` 与 `snapshot_integrity_mismatch` 交给 T6 加载器原样抛出，绝不降级。
    """
    ref = manifest.get("style_snapshot_ref")
    if not isinstance(ref, Mapping) or not ref.get("uri"):
        raise FactorCliError("style_snapshot_not_materialized", "Manifest 未提供已物化的 X_style 快照引用")
    if ref.get("schema") is not None and ref.get("schema") != "x_style_payload_index/v1":
        raise FactorCliError("style_snapshot_not_materialized", f"style_snapshot_ref.schema={ref.get('schema')} 为未物化占位引用")
    p = Path(str(ref["uri"]))
    if not p.is_absolute():
        p = (ref_base_dir / p).resolve()
    if not p.is_file():
        raise FactorCliError("style_snapshot_not_materialized", f"X_style 索引文件不存在: {p}")
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise FactorCliError("style_snapshot_not_materialized", f"X_style 索引无法解析: {p}") from exc
    if not isinstance(doc, dict) or doc.get("schema") != "x_style_payload_index/v1":
        raise FactorCliError(
            "style_snapshot_not_materialized",
            f"X_style 引用非已物化载荷索引（schema={doc.get('schema') if isinstance(doc, dict) else None}）",
        )


def _load_kind_rows(input_dir: Path, input_manifest: Mapping[str, Any], kind: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for entry in input_manifest.get("files") or []:
        if entry.get("kind") != kind:
            continue
        p = input_dir / str(entry["path"])
        if not p.is_file():
            continue
        df = pl.read_parquet(p)
        rows.extend(df.to_dicts())
    return rows


def _trade_calendar_dates(input_dir: Path, input_manifest: Mapping[str, Any], fallback_dates: Sequence[str]) -> list[str]:
    cal = set()
    for row in _load_kind_rows(input_dir, input_manifest, "trade_calendar"):
        iso = _iso(row.get("trade_date") or row.get("cal_date"))
        is_open = row.get("is_open")
        if iso and (is_open is None or bool(is_open) is True or int(is_open or 1) == 1):
            cal.add(iso)
    if cal:
        return sorted(cal)
    return sorted(set(fallback_dates))


def _align_vector_by_code(
    values: np.ndarray,
    src_codes: Sequence[str],
    dst_codes: Sequence[str],
    *,
    fill: float = 0.0,
) -> np.ndarray:
    pos = {_bare(c): i for i, c in enumerate(src_codes)}
    out = np.full(len(dst_codes), fill, dtype=np.float64)
    arr = np.asarray(values, dtype=np.float64).reshape(-1)
    for j, c in enumerate(dst_codes):
        i = pos.get(_bare(c))
        if i is not None and 0 <= i < arr.shape[0]:
            out[j] = float(arr[i])
    return out


def _load_portfolio_state_weights(portfolio_state: str | Path, codes: Sequence[str]) -> np.ndarray:
    p = Path(portfolio_state)
    if not p.is_file():
        raise FactorCliError("invalid_arguments", f"--portfolio-state 文件不存在: {p}")
    if p.suffix == ".parquet":
        rows = pl.read_parquet(p).to_dicts()
    else:
        doc = json.loads(p.read_text(encoding="utf-8"))
        rows = doc if isinstance(doc, list) else list(doc.get("positions") or doc.get("weights") or [])
    raw = { _bare(r.get("stock_code") or r.get("code")): float(r.get("weight") or 0.0) for r in rows }
    w = np.array([max(0.0, raw.get(_bare(c), 0.0)) for c in codes], dtype=float)
    s = float(w.sum())
    if s > 0:
        w /= s
    return w


def run_factor_apply(
    *,
    mode: str,
    input_snapshot: str | Path,
    factor_snapshot: str | Path,
    store_dir: str | Path | None = None,
    factor_set_manifest: str | Path | None = None,
    risk_model: str | None = None,
    strategy_params_file: str | Path | None = None,
    start: str | None = None,
    end: str | None = None,
    as_of_date: str | None = None,
    as_of_open: bool = False,
    open_input_snapshot: str | Path | None = None,
    portfolio_state: str | Path | None = None,
    initial_capital: float = 1.0,
    delta_ind: float | None = None,
    delta_style: float | None = None,
    lambda_opt: float | None = None,
    slippage_buy: float | None = None,
    slippage_sell: float | None = None,
    limit_detection_mode: str | None = None,
    held_missing_alpha_policy: str | None = None,
    param: Sequence[str] | None = None,
    tc: float | None = None,
    simulation_mode: str | None = None,
    scenario_matrix: Any = None,
    unseal_id: str | None = None,
    require_main_acceptance: bool = False,
    benchmark_weights: str | Path | None = None,
) -> dict[str, Any]:
    """执行 T8 `apply`（首版仅 `signal`），返回 stdout JSON 所需的全部字段。"""
    if mode == "backtest":
        if as_of_date is not None or as_of_open or open_input_snapshot is not None:
            raise FactorCliError("invalid_arguments", "--as-of-date/--as-of-open/--open-input-snapshot 仅允许用于 --mode signal")
        from .backtest import run_factor_backtest
        cli_ov: dict[str, Any] = {}
        for k, v in (
            ("delta_ind", delta_ind), ("delta_style", delta_style), ("lambda_opt", lambda_opt),
            ("slippage_buy", slippage_buy), ("slippage_sell", slippage_sell),
            ("limit_detection_mode", limit_detection_mode), ("held_missing_alpha_policy", held_missing_alpha_policy),
        ):
            if v is not None:
                cli_ov[k] = v
        return run_factor_backtest(
            input_snapshot=input_snapshot, factor_snapshot=factor_snapshot,
            factor_set_manifest=factor_set_manifest, store_dir=store_dir,
            start=start, end=end, unseal_id=unseal_id, simulation_mode=simulation_mode,
            strategy_params_file=strategy_params_file, cli_overrides=cli_ov or None,
            param_overrides=param, tc=tc, scenario_matrix=scenario_matrix,
            initial_capital=initial_capital, portfolio_state=portfolio_state,
            benchmark_weights=benchmark_weights, require_main_acceptance=require_main_acceptance,
            risk_model=risk_model,
        )
    if mode != "signal":
        raise FactorCliError("invalid_arguments", f"未知 --mode: {mode!r}")
    if start is not None or end is not None:
        raise FactorCliError("invalid_arguments", "--mode signal 不使用 --start/--end（请用 --as-of-date 或 --mode backtest）")
    if scenario_matrix is not None:
        raise FactorCliError("invalid_arguments", "--scenario-matrix 仅允许用于 --mode backtest")

    weight_stage, open_locks_unresolved = resolve_weight_stage(
        command_mode=mode,
        simulation_mode=simulation_mode or "tradable_sim",
        as_of_open=as_of_open,
        open_input_snapshot=open_input_snapshot,
    )

    root = runs_mod.resolve_store_root(store_dir, for_write=True)
    # X_style 占位引用须先于 Manifest Schema 校验映射为 style_snapshot_not_materialized（Spec §5.8 / #470 AC）
    if factor_set_manifest is not None:
        raw_m = json.loads(Path(factor_set_manifest).resolve().read_text(encoding="utf-8"))
        _check_x_style_ref_materialized(raw_m, ref_base_dir=Path(factor_set_manifest).resolve().parent)
    if factor_set_manifest is None:
        manifest_path, manifest = mans.resolve_approved_default_manifest(root, check_files=False)
    else:
        manifest_path = Path(factor_set_manifest).resolve()
        manifest = mans.load_manifest(factor_set_manifest, ref_base_dir=manifest_path.parent, check_files=False)
    manifest_dir = manifest_path.parent

    factor_ids: list[str] = [str(x) for x in manifest.get("factor_ids") or []]
    if not factor_ids:
        raise FactorCliError("invalid_arguments", "Manifest factor_ids 为空")

    # ---- 参数解析与 5 研究锁键一致性（exit 2）----
    cli_overrides: dict[str, Any] = {}
    for k, v in (
        ("delta_ind", delta_ind), ("delta_style", delta_style), ("lambda_opt", lambda_opt),
        ("slippage_buy", slippage_buy), ("slippage_sell", slippage_sell),
        ("limit_detection_mode", limit_detection_mode), ("held_missing_alpha_policy", held_missing_alpha_policy),
    ):
        if v is not None:
            cli_overrides[k] = v
    params = pm.resolve_strategy_params(
        params_file=strategy_params_file,
        cli_overrides=cli_overrides or None,
        param_overrides=param,
        tc=tc,
        simulation_mode=simulation_mode,
        manifest=manifest,
    )

    # ---- 输入与因子快照完整性、IDV、partial 门禁 ----
    loaded_in = ins.load_input_snapshot(str(input_snapshot), allow_partial=False)
    input_dir = Path(loaded_in.manifest_path).resolve().parent
    input_manifest = dict(loaded_in.manifest)
    in_idv = str(loaded_in.input_data_version)

    fs_manifest = load_factor_snapshot(root, factor_snapshot)
    if fs_manifest.get("partial_test_mode"):
        raise FactorCliError("partial_snapshot_forbidden", "因子快照 partial_test_mode=true，禁止正式信号构建")
    fs_idv = fs_manifest.get("input_data_version")
    if fs_idv is not None and str(fs_idv) != in_idv:
        raise FactorCliError("input_data_version_mismatch", f"因子快照 input_data_version={fs_idv} 与输入快照 {in_idv} 不一致")
    available_cols: set[str] = set()
    for e in fs_manifest.get("files") or []:
        for c in e.get("columns") or []:
            if isinstance(c, str) and c.startswith("Alpha"):
                available_cols.add(c)
    missing_f = [f for f in factor_ids if f not in available_cols]
    if missing_f:
        raise FactorCliError("factor_not_in_snapshot", f"因子值快照缺少列: {missing_f}")

    # ---- X_style 物化与风险模型版本一致性（fail-closed，不降级）----
    _check_x_style_ref_materialized(manifest, ref_base_dir=manifest_dir)
    loaded_x = load_x_style_from_manifest(manifest, ref_base_dir=manifest_dir)
    expected_risk = str(risk_model or params.get("risk_model_version") or constants.RISK_MODEL_AVAIL)
    if str(loaded_x.risk_model_version) != expected_risk:
        raise FactorCliError("risk_model_mismatch", f"X_style risk_model_version={loaded_x.risk_model_version} != {expected_risk}")

    # ---- Holdout 门禁先于目标日与物理行截断 ----
    dates_all_iso = [_iso(d) for d in loaded_in.trade_dates]
    panel_pre_dates = sorted({d for d in dates_all_iso if d < HOLDOUT_START})
    if not panel_pre_dates:
        raise FactorCliError("input_snapshot_not_ready", "输入快照在非 Holdout 区间无可用收盘交易日")
    last_closed = max(panel_pre_dates)

    target_t = _iso(as_of_date) if as_of_date else last_closed
    if not target_t:
        raise FactorCliError("invalid_arguments", "--as-of-date 无法解析为有效日期")

    mhash = str(manifest.get("manifest_hash"))
    rhash = str(manifest.get("research_config_hash") or domain_contracts.compute_research_config_hash(manifest))
    wants_holdout = target_t >= HOLDOUT_START
    hctx = ho_mod.build_holdout_context(
        mhash, rhash, caller="apply", start=target_t, end=target_t,
        requested_unseal_id=unseal_id, wants_holdout_metrics=False,
        target_window={"start": HOLDOUT_START, "end": HOLDOUT_END} if wants_holdout else None,
    )
    hdec = ho_mod.check_store_holdout_access(
        root, hctx,
        target_window={"start": HOLDOUT_START, "end": HOLDOUT_END} if wants_holdout else None,
    )
    is_unseal_granted = hdec.get("allowed_action") == "run_holdout_unseal_once"
    if wants_holdout and not is_unseal_granted:
        raise FactorCliError("holdout_sealed", f"目标日 {target_t} 位于未解封 Holdout 区间（{HOLDOUT_START} 起），拒绝加载")

    if target_t not in panel_pre_dates and not is_unseal_granted:
        # 非交易日或晚于快照最近已收盘交易日且不属于已授权解封区间
        raise FactorCliError(
            "signal_target_not_closed",
            f"目标日 {target_t} 不是输入快照交易日历上的已收盘交易日（快照最近已收盘日 {last_closed}）",
        )

    historical_signal_as_of = (target_t < last_closed) if not is_unseal_granted else False
    cutoff = HOLDOUT_START if (not is_unseal_granted and not wants_holdout) else None
    keep_idx = [
        i for i, d in enumerate(dates_all_iso)
        if d <= target_t and (cutoff is None or d < cutoff)
    ]
    if not keep_idx:
        raise FactorCliError("input_snapshot_not_ready", f"目标日 {target_t} 截断后无可用交易日")
    dates = [dates_all_iso[i] for i in keep_idx]
    max_loaded_trade_date = max(dates)
    if not is_unseal_granted:
        assert max_loaded_trade_date < HOLDOUT_START, f"sealed 信号加载硬截断失守: {max_loaded_trade_date}"

    codes = [_bare(c) for c in loaded_in.stock_codes]
    T, N = len(dates), len(codes)

    arr = loaded_in.arrays

    def _sl(name: str) -> np.ndarray | None:
        v = getattr(arr, name, None)
        return None if v is None else np.asarray(v)[keep_idx]

    raw_open = _sl("raw_open")
    raw_close = _sl("raw_close")
    m_common = _sl("m_common")
    preclose_arr = _sl("preclose_raw")
    tradestatus_arr = _sl("tradestatus")
    volume_arr = _sl("volume")
    is_st_arr = _sl("is_st")
    if raw_open is None or raw_close is None or m_common is None:
        raise FactorCliError("input_snapshot_not_ready", "输入快照缺少价格或 m_common 列")

    u_res = uni_mod.compute_universe_mask(
        codes, is_st=is_st_arr, tradestatus=tradestatus_arr, volume=volume_arr,
    )
    u_arr = _sl("universe_mask")
    u_mask = np.asarray(u_arr, dtype=bool) if u_arr is not None and u_arr.shape == (T, N) else np.asarray(u_res.mask, dtype=bool)

    # ---- E(ε) 与 T7 研究完全相同的代码路径 ----
    mode_resid = str(manifest.get("residual_scale_mode") or "spec_recommended_zresid")
    min_cs = int(manifest.get("min_cross_section_n") or 250)
    min_df = int(manifest.get("min_joint_residual_df") or 100)
    lookback_T = int(manifest.get("factor_return_lookback_T") or 250)
    max_miss = int(manifest.get("warmup_max_missing_slots") or 20)
    lag = int(manifest.get("execution_lag_open_bars") or 1)

    X = reng._build_factor_tensor(root, factor_snapshot, factor_ids, dates, codes, cutoff=cutoff)
    Z = np.asarray(
        uni_mod.compute_x_industry(dates, codes, reng._load_industry_records(input_dir, input_manifest)).x_industry,
        dtype=np.float64,
    )
    o_qfq = np.asarray(raw_open, dtype=float) * np.asarray(m_common, dtype=float)
    holdout_param = None if is_unseal_granted and wants_holdout else HOLDOUT_START
    R2, _ = win_mod.compute_open_returns(o_qfq, d=2, lag=lag, trade_dates=dates, holdout_start=holdout_param)

    f_joint = np.full((T, len(factor_ids)), np.nan, dtype=np.float64)
    for s in range(T):
        rj = cs_mod.joint_slopes(
            R2[s], X[s], Z[s], mask=u_mask[s], mode=mode_resid,
            min_cross_section_n=min_cs, min_joint_residual_df=min_df,
        )
        if rj.get("skip_reason") is None:
            f_joint[s] = np.asarray(rj["f"], dtype=np.float64)

    i0 = len(dates) - 1
    sel = win_mod.select_factor_return_window(
        f_joint, dates, t0=i0, h=2, execution_lag_open_bars=lag,
        lookback_T=lookback_T, max_missing_slots=max_miss,
    )
    sig_m = u_mask[i0] & np.all(np.isfinite(X[i0]), axis=1)
    u_sig = cs_mod.project_residuals(X[i0], Z[i0], sig_m, mode=mode_resid, min_cross_section_n=min_cs)["residuals"]
    alpha_hat = cs_mod.alpha_exposure_from_residuals(np.asarray(u_sig, dtype=float), sel.mu_hat_f)
    n_cs_t0 = int(np.sum(np.isfinite(alpha_hat)))
    signal_available = bool(sel.warmup_status == "ready" and n_cs_t0 > 0)

    # ---- 目标日市场、限价与交易锁 ----
    close_t = np.asarray(raw_close[i0], dtype=float)
    pre_t = np.asarray(preclose_arr[i0], dtype=float) if preclose_arr is not None else np.full(N, np.nan)
    ts_t = np.asarray(tradestatus_arr[i0], dtype=float) if tradestatus_arr is not None else np.ones(N)
    vol_t = np.asarray(volume_arr[i0], dtype=float) if volume_arr is not None else np.full(N, np.nan)
    is_st_t = (np.asarray(is_st_arr[i0]).astype(bool) if is_st_arr is not None else np.zeros(N, dtype=bool))

    if not open_locks_unresolved:
        # executable_at_open：从开盘快照读取执行时点价格/状态
        open_loaded = ins.load_input_snapshot(str(open_input_snapshot), allow_partial=False)
        o_dates = [_iso(d) for d in open_loaded.trade_dates]
        o_codes_all = [_bare(c) for c in open_loaded.stock_codes]
        o_tidx = o_dates.index(target_t) if target_t in o_dates else None
        if o_tidx is None:
            raise FactorCliError("invalid_arguments", f"开盘输入快照不包含目标日 {target_t}")
        # 对齐 open 快照 stock 顺序到 codes
        o_code_pos = {c: j for j, c in enumerate(o_codes_all)}

        def _o_col(name: str, default: float = np.nan) -> np.ndarray:
            a = getattr(open_loaded.arrays, name, None)
            if a is None:
                return np.full(N, default)
            row = np.asarray(a)[o_tidx]
            out = np.full(N, default, dtype=float)
            for j, c in enumerate(codes):
                jj = o_code_pos.get(c)
                if jj is not None:
                    out[j] = float(row[jj])
            return out

        open_for_locks = _o_col("raw_open")
        pre_for_limits = _o_col("preclose_raw")
        ts_for_locks = _o_col("tradestatus", 1.0)
        vol_for_locks = _o_col("volume")
        susp_mask = (ts_for_locks == 0) | (vol_for_locks == 0) | ~np.isfinite(open_for_locks) | (open_for_locks <= 0)
    else:
        open_for_locks = close_t  # close 阶段只用信号收盘已可得的价格做卖出/退市可交易判断
        pre_for_limits = pre_t
        susp_mask = (ts_t == 0) | (vol_t == 0) | ~np.isfinite(close_t) | (close_t <= 0)

    lim_info = lim_mod.limit_detection_for_day(
        codes,
        cast("Sequence[float | None]", pre_for_limits),
        cast("Sequence[float | None]", open_for_locks),
        cast("Sequence[Any]", is_st_t),
        trade_date=target_t, mode=params["limit_detection_mode"],
    )
    preclose_missing = np.array(
        [not np.isfinite(v) or v <= 0 for v in pre_for_limits], dtype=bool,
    )
    if open_locks_unresolved:
        # planned_at_signal_close 不施加开盘涨跌停价格锁（Spec §5.7）
        lu_open = np.zeros(N, dtype=bool)
        ld_open = np.zeros(N, dtype=bool)
    else:
        lu_open = np.zeros(N, dtype=bool)
        ld_open = np.zeros(N, dtype=bool)
        ratios = lim_info.get("open_over_preclose_ratio") or [None] * N
        th = lim_info.get("ratio_approx_threshold") or [None] * N
        for j in range(N):
            lup = lim_info["limit_up"][j]
            ldn = lim_info["limit_down"][j]
            o_v = open_for_locks[j]
            if not np.isfinite(o_v):
                continue
            if params["limit_detection_mode"] == "ratio_approx_degraded":
                r_j = ratios[j] if ratios and j < len(ratios) else None
                t_j = th[j] if th and j < len(th) else None
                if r_j is not None and t_j is not None:
                    lu_open[j] = bool(float(r_j) >= 1.0 + float(t_j))
                    ld_open[j] = bool(float(r_j) <= 1.0 - float(t_j))
            else:
                if lup is not None and np.isfinite(float(lup)):
                    lu_open[j] = float(o_v) >= float(lup) - 1e-9
                if ldn is not None and np.isfinite(float(ldn)):
                    ld_open[j] = float(o_v) <= float(ldn) + 1e-9

    nc_rows = _load_kind_rows(input_dir, input_manifest, "namechange")
    delist_p_mask = in_delist_period_mask(nc_rows, codes, target_t)

    # X_style 与 style_missing 对齐到 codes
    xs_day_raw, xs_miss_raw = loaded_x.day(target_t)
    xs_day = np.zeros((N, xs_day_raw.shape[1]), dtype=np.float64)
    xs_miss = np.ones((N, xs_day_raw.shape[1]), dtype=bool)
    x_code_pos = {_bare(c): j for j, c in enumerate(loaded_x.stock_codes)}
    for j, c in enumerate(codes):
        src_j = x_code_pos.get(_bare(c))
        if src_j is not None:
            xs_day[j] = np.asarray(xs_day_raw[src_j], dtype=float)
            xs_miss[j] = np.asarray(xs_miss_raw[src_j], dtype=bool)
    x_style_missing_1d = np.any(xs_miss, axis=1) | ~np.all(np.isfinite(xs_day), axis=1)

    # 基准 b 与 L4 可用性
    b_ref_arg: Any = benchmark_weights
    if b_ref_arg is None:
        b_dir_root = root / "derived_inputs" / "benchmark_weights"
        candidates: list[Any] = []
        if b_dir_root.is_dir():
            for sub in sorted(b_dir_root.iterdir()):
                if (sub / "manifest.json").is_file():
                    candidates.append(sub)
        b_ref_arg = candidates[0] if candidates else None

    b_loaded = None
    b_available = False
    b_aligned = np.zeros(N, dtype=float)
    b_unavailable_reason: str | None = None
    if b_ref_arg is not None:
        try:
            b_loaded = load_benchmark_weights(b_ref_arg)
        except FactorCliError as exc:
            b_unavailable_reason = f"{exc.error_kind}: {exc.message}"
    else:
        b_unavailable_reason = "store 内未找到 derived_inputs/benchmark_weights 快照且未传 --benchmark-weights"

    if b_loaded is not None:
        try:
            b_row = b_loaded.require_available_on(target_t)
            b_aligned = _align_vector_by_code(np.asarray(b_row, dtype=float), b_loaded.stock_codes, codes, fill=0.0)
            b_aligned = np.where(np.isfinite(b_aligned) & (b_aligned > 0), b_aligned, 0.0)
            b_available = True
        except FactorCliError as exc:
            b_unavailable_reason = f"{exc.error_kind}: {exc.message}"

    # signal 阶段 prev_drift：显式 portfolio_state > 当日基准权重 > U_t 等权（纯初始化代理，非真实账户）
    if portfolio_state is not None:
        w_prev_drift = _load_portfolio_state_weights(portfolio_state, codes)
    else:
        w_prev_drift = np.zeros(N, dtype=float)

    initial_cash_portfolio_assumed = portfolio_state is None
    u_buy_mask = u_mask[i0] & ~delist_p_mask
    prev_close_lu_mask = None
    if params.get("exclude_prev_close_limit_up") and pre_t is not None:
        # 前收盘涨停判断（preclose / close 比值按昨收 limit_up 判别）
        prev_close_lu_mask = np.zeros(N, dtype=bool)
        for j in range(N):
            lup_t = lim_info["limit_up"][j]
            if lup_t is not None and np.isfinite(close_t[j]) and close_t[j] >= float(lup_t) - 1e-9:
                prev_close_lu_mask[j] = True

    lp_res = lp_mod.solve_lp_step(
        alpha=alpha_hat,
        x_industry=Z[i0],
        x_style=xs_day,
        b_benchmark=b_aligned if b_available else np.zeros(N),
        w_prev_drift=w_prev_drift,
        params=params,
        u_buy_mask=u_buy_mask,
        suspended_mask=susp_mask,
        limit_up_open_mask=lu_open,
        limit_down_open_mask=ld_open,
        preclose_missing_mask=preclose_missing,
        in_delist_period_mask=delist_p_mask,
        x_style_missing_mask=x_style_missing_1d,
        prev_close_limit_up_mask=prev_close_lu_mask,
        signal_available=signal_available,
        warmup_status=sel.warmup_status,
        n_cs_t0=n_cs_t0,
        benchmark_available=b_available,
        command_mode="signal",
    )

    # ---- 信号未收盘关闭（open stage execution_date 为下一交易日）----
    cal_dates = _trade_calendar_dates(input_dir, input_manifest, dates)
    exec_candidates = [d for d in cal_dates if d > target_t and (is_unseal_granted and wants_holdout or d < HOLDOUT_START)]
    execution_date_iso = exec_candidates[0] if exec_candidates else None

    signal_date_obj = date.fromisoformat(target_t)
    exec_date_obj = date.fromisoformat(execution_date_iso) if execution_date_iso else None
    f_set_hash = str(manifest.get("manifest_hash"))
    manifest_self_hash = fs_manifest.get("manifest_content_sha256") or fs_manifest.get("materialization_key")

    alpha_rows: list[dict[str, Any]] = []
    cand_rows: list[dict[str, Any]] = []
    for j, c in enumerate(codes):
        finite_a = bool(np.isfinite(alpha_hat[j]))
        in_cs = finite_a and bool(u_mask[i0, j]) and bool(sel.warmup_status == "ready")
        a_val = float(alpha_hat[j]) if finite_a else None
        alpha_rows.append({
            "signal_date": signal_date_obj,
            "execution_date": exec_date_obj,
            "stock_code": c,
            "alpha_score": a_val,
            "is_in_joint_cross_section": in_cs,
            "factor_set_manifest_hash": f_set_hash,
        })
        if in_cs and a_val is not None:
            cand_rows.append({
                "signal_date": signal_date_obj,
                "stock_code": c,
                "alpha_score": a_val,
                "is_st": bool(is_st_t[j]),
                "in_delist_period": bool(delist_p_mask[j]),
                "unknown_industry_flag": bool(Z[i0, j, 38] > 0.5),
            })
    cand_rows.sort(key=lambda r: (-r["alpha_score"], r["stock_code"]))
    for rank_i, r in enumerate(cand_rows, start=1):
        r["rank"] = rank_i
    cand_cols = ["signal_date", "rank", "stock_code", "alpha_score", "is_st", "in_delist_period", "unknown_industry_flag"]
    cand_rows = [{k: r[k] for k in cand_cols} for r in cand_rows]

    solver_status = str(lp_res["solver_status"])
    skip_reason = lp_res["skip_reason"]
    w_target = np.asarray(lp_res["w_target_full"], dtype=float)
    w_lp = np.asarray(lp_res["w_lp_var"], dtype=float)
    b_leg = np.asarray(lp_res["b_leg_weight"], dtype=float)
    s_leg = np.asarray(lp_res["s_leg_weight"], dtype=float)
    w_prev_out = np.asarray(w_prev_drift, dtype=float)
    w_fixed_out = np.asarray(lp_res.get("w_fixed"), dtype=float)
    is_held_prev = w_prev_out > 1e-15

    tw_rows: list[dict[str, Any]] = []
    rp_rows: list[dict[str, Any]] = []
    for j, c in enumerate(codes):
        diff = float(w_target[j] - w_prev_out[j])
        is_cand_buy = bool(u_buy_mask[j] and not is_held_prev[j])
        tw_rows.append({
            "signal_date": signal_date_obj,
            "effective_trade_date": exec_date_obj,
            "stock_code": c,
            "w_target_full": float(w_target[j]),
            "w_lp_var": float(w_lp[j]),
            "w_fixed": float(w_fixed_out[j]),
            "w_prev_drift": float(w_prev_out[j]),
            "b_leg_weight": float(b_leg[j]),
            "s_leg_weight": float(s_leg[j]),
            "is_held_prev": bool(is_held_prev[j]),
            "is_new_candidate": is_cand_buy,
            "solver_status": solver_status,
            "skip_reason": skip_reason,
            "base_infeasible_flag": bool(lp_res["base_infeasible_flag"]),
            "weight_stage": weight_stage,
            "open_locks_unresolved": bool(open_locks_unresolved),
        })
        if abs(diff) > 1e-12:
            rp_rows.append({
                "signal_date": signal_date_obj,
                "trade_date": exec_date_obj,
                "stock_code": c,
                "side": "buy" if diff > 0 else "sell",
                "planned_weight_change": diff,
                "weight_stage": weight_stage,
            })

    alpha_schema = {
        "signal_date": pl.Date, "execution_date": pl.Date, "stock_code": pl.String,
        "alpha_score": pl.Float64, "is_in_joint_cross_section": pl.Boolean, "factor_set_manifest_hash": pl.String,
    }
    rk_schema = {
        "signal_date": pl.Date, "rank": pl.Int32, "stock_code": pl.String, "alpha_score": pl.Float64,
        "is_st": pl.Boolean, "in_delist_period": pl.Boolean, "unknown_industry_flag": pl.Boolean,
    }
    tw_schema = {
        "signal_date": pl.Date, "effective_trade_date": pl.Date, "stock_code": pl.String,
        "w_target_full": pl.Float64, "w_lp_var": pl.Float64, "w_fixed": pl.Float64, "w_prev_drift": pl.Float64,
        "b_leg_weight": pl.Float64, "s_leg_weight": pl.Float64,
        "is_held_prev": pl.Boolean, "is_new_candidate": pl.Boolean,
        "solver_status": pl.String, "skip_reason": pl.String, "base_infeasible_flag": pl.Boolean,
        "weight_stage": pl.String, "open_locks_unresolved": pl.Boolean,
    }
    rp_schema = {
        "signal_date": pl.Date, "trade_date": pl.Date, "stock_code": pl.String,
        "side": pl.String, "planned_weight_change": pl.Float64, "weight_stage": pl.String,
    }

    # ---- main_acceptance 判定（信号默认非全样本验收通过）----
    non_default_params = pm.non_default_strategy_params(params)
    approval_status = str((manifest.get("approval") or {}).get("status") or "")
    non_default_factor_set = bool(approval_status != "approved_default" or len(factor_ids) != 191)
    comparison_arm = bool(params["fallback_policy"]["mode"] != "b_lex" or params.get("cost_binding_mode") == "bound_tc")
    block_reasons: list[str] = []
    if approval_status != "approved_default":
        block_reasons.append(f"manifest_approval_status={approval_status}（非 approved_default）")
    if non_default_factor_set:
        block_reasons.append("非 report191 完整默认因子集合")
    if non_default_params:
        block_reasons.append("存在非默认 strategy_params 覆盖")
    if params["limit_detection_mode"] != "exact_raw_limit_price":
        block_reasons.append(f"limit_detection_mode={params['limit_detection_mode']}（非 exact_raw_limit_price）")
    if int(lim_info.get("n_limit_price_missing_locked") or 0) > 0:
        block_reasons.append(f"存在 preclose 缺失保守锁定标的（n={lim_info.get('n_limit_price_missing_locked')}）")
    if open_locks_unresolved:
        block_reasons.append("weight_stage=planned_at_signal_close 开盘锁尚未裁决（非 executable_at_open）")
    if not pm.STAMP_TAX_OFFICIAL_TEXT_VERIFIED:
        block_reasons.append("stamp_tax_official_text_verified=False（P0 印花税官方原文未核验通过）")
    if not pm.LIMIT_RULE_OFFICIAL_DOC_VERIFIED:
        block_reasons.append("limit_rule_official_doc_verified=False（P0 涨跌停官方公告未核验通过）")
    if comparison_arm:
        block_reasons.append(f"comparison_arm=True（fallback={params['fallback_policy']['mode']} 或 bound_tc）")
    if solver_status not in ("optimal", "optimal_relaxed"):
        block_reasons.append(f"solver_status={solver_status}（非新最优解）")
    main_acceptance_passed = not block_reasons
    if require_main_acceptance and not main_acceptance_passed:
        raise FactorCliError("main_acceptance_not_met", "主验收未通过且指定了 --require-main-acceptance: " + "; ".join(block_reasons))

    run_id = runs_mod.new_run_id("apply")
    app_root = root / "applications"
    app_root.mkdir(parents=True, exist_ok=True)
    tmp_dir = app_root / f".tmp-{run_id}"
    final_dir = app_root / run_id
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=False)

    try:
        parquet_payload = {
            "alpha_scores.parquet": (alpha_rows, alpha_schema),
            "ranked_candidates.parquet": (cand_rows, rk_schema),
            "target_weights.parquet": (tw_rows, tw_schema),
            "rebalance_plan.parquet": (rp_rows, rp_schema),
        }
        for fname, (rows_payload, schema) in parquet_payload.items():
            df_out = pl.DataFrame(rows_payload, schema=schema) if rows_payload else pl.DataFrame(schema=schema)
            df_out.write_parquet(tmp_dir / fname, compression="zstd")

        # ---- 从磁盘独立重读 Parquet 计算 signal_consistency_check 与 recompute_check ----
        tw_disk = pl.read_parquet(tmp_dir / "target_weights.parquet")
        w_vals = np.asarray(tw_disk["w_target_full"].to_list(), dtype=float)
        finite_ok = bool(np.all(np.isfinite(w_vals)))
        nonneg_ok = bool(np.all(w_vals >= -1e-9))
        w_sum = float(w_vals.sum())
        budget_diff = abs(w_sum - 1.0)
        if solver_status in ("optimal", "optimal_relaxed"):
            budget_ok = budget_diff < 1e-7
        else:
            # hold_prev 路径必须等于原 prev_drift 总和（现金/预算关系自洽）
            w_prev_disk_sum = float(np.sum(np.asarray(tw_disk["w_prev_drift"].to_list(), dtype=float)))
            budget_ok = abs(w_sum - w_prev_disk_sum) < 1e-9 and w_sum <= 1.0 + 1e-9
        locks_ok = True
        # 交易腿非负性在落盘 parquet 上独立复核
        for j in range(N):
            r_b = float(tw_disk["b_leg_weight"][j])
            r_s = float(tw_disk["s_leg_weight"][j])
            if r_b < -1e-9 or r_s < -1e-9:
                locks_ok = False
                break
        consistency_passed = bool(finite_ok and nonneg_ok and budget_ok and locks_ok and tw_disk.height == N)
        signal_consistency_check = {
            "performed": True,
            "finite_weights": finite_ok,
            "nonnegative_weights": nonneg_ok,
            "budget_relation_ok": budget_ok,
            "weight_sum": w_sum,
            "abs_budget_diff_from_1": budget_diff,
            "trade_legs_consistent": locks_ok,
            "row_count_matches_codes": tw_disk.height == N,
            "passed": consistency_passed,
        }
        # 独立 recompute：按 w_lp_var + w_fixed 恒等式复算 w_target_full 并核对 b_leg - s_leg
        recomputed_w = np.asarray(tw_disk["w_lp_var"].to_list(), dtype=float)
        w_lp_sum = float(recomputed_w.sum())
        w_fixed_disk = np.asarray(tw_disk["w_fixed"].to_list(), dtype=float)
        w_comp_diff = float(np.max(np.abs(w_vals - (recomputed_w + w_fixed_disk)))) if N else 0.0
        leg_net = np.asarray(tw_disk["b_leg_weight"].to_list(), dtype=float) - np.asarray(tw_disk["s_leg_weight"].to_list(), dtype=float)
        leg_diff_max = float(np.max(np.abs((w_vals - np.asarray(tw_disk["w_prev_drift"].to_list(), dtype=float)) - leg_net))) if N else 0.0
        recompute_passed = consistency_passed and max(leg_diff_max, w_comp_diff) < 1e-7 and w_lp_sum <= 1.0 + 1e-7
        recompute_check = {
            "performed": True,
            "method": "independent_disk_target_weights_reaggregation_v1",
            "max_abs_leg_identity_diff": leg_diff_max,
            "max_abs_w_decomposition_diff": w_comp_diff,
            "abs_budget_diff_from_1": budget_diff,
            "tolerance": 1e-7,
            "passed": recompute_passed,
        }

        if not recompute_passed:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise FactorCliError("recompute_check_failed", f"signal 权重落盘复算未通过: {recompute_check}")

        ledger_sha = ho_mod.holdout_ledger_sha256(root) or EMPTY_LEDGER_SHA
        xs_index_sha = runs_mod.sha256_file(Path(loaded_x.index_path))
        files_meta: dict[str, dict[str, Any]] = {}
        for fname in parquet_payload:
            fp = tmp_dir / fname
            f_df = pl.read_parquet(fp)
            files_meta[fname] = {"rows": int(f_df.height), "sha256": runs_mod.sha256_file(fp)}

        summary: dict[str, Any] = {
            "schema_version": SUMMARY_SCHEMA_VERSION,
            "run_id": run_id,
            "command_mode": "signal",
            "weight_stage": weight_stage,
            "signal_date": target_t,
            "as_of_trade_date": target_t,
            "execution_date": execution_date_iso,
            "historical_signal_as_of": bool(historical_signal_as_of),
            "created_at": runs_mod.utc_now_iso(),
            "strategy_params": params,
            "strategy_params_hash": domain_contracts.strategy_params_hash(params),
            "override_diff": pm.compute_override_diff(params),
            "non_default_strategy_params": non_default_params,
            "official_doc_verification": pm.official_verification_disclosure(),
            "factor_set_manifest_hash": f_set_hash,
            "input_data_version": in_idv,
            "factor_snapshot_id": str(fs_manifest.get("snapshot_id") or fs_manifest.get("snapshot_id_str") or ""),
            "factor_snapshot_manifest_self_hash": manifest_self_hash,
            "style_snapshot_sha256_used": xs_index_sha,
            "comparison_arm": comparison_arm,
            "non_default_factor_set": non_default_factor_set,
            "main_acceptance_passed": main_acceptance_passed,
            "acceptance_block_reasons": block_reasons,
            "initial_capital": float(initial_capital),
            "initial_cash_portfolio_assumed": initial_cash_portfolio_assumed,
            "holdout": {
                "holdout_state": str(hdec.get("holdout_state") or "sealed"),
                "holdout_metrics_included": False,
                "holdout_access_mode": str(hdec.get("holdout_access_mode") or "sealed_blocked"),
                "holdout_window": {"start": HOLDOUT_START, "end": HOLDOUT_END},
                "holdout_ledger_sha256": ledger_sha,
            },
            "signal_diagnostics": {
                "warmup_status": sel.warmup_status,
                "signal_available": signal_available,
                "n_cs_t0": n_cs_t0,
                "min_cross_section_n_required": max(250, min_cs),
                "first_predictable_trade_date": (dates[lag + 2] if T > lag + 2 else None),
                "signal_available_ratio": (float(np.isfinite(alpha_hat).sum()) / N) if N else 0.0,
                "benchmark_available": b_available,
                "benchmark_unavailable_reason": b_unavailable_reason,
                "n_skipped_missing_slots": sel.n_skipped_missing_slots,
                "window_earliest_exposure_date": sel.window_earliest_exposure_date,
            },
            "solver_status": solver_status,
            "skip_reason": skip_reason,
            "solver_status_counts": dict(Counter({solver_status: N})) if N else {},
            "skip_reason_counts": ({str(skip_reason): N} if skip_reason else {}),
            "base_infeasible_count": int(lp_res.get("base_infeasible_count") or 0),
            "base_infeasible_flag": bool(lp_res["base_infeasible_flag"]),
            "constraint_relaxations": lp_res.get("constraint_relaxations"),
            "lp_diagnostics": {
                "w_fixed_sum": float(lp_res.get("w_fixed_sum") or 0.0),
                "budget_rhs": float(lp_res.get("budget_rhs") or 0.0),
                "n_held_zero_alpha_imputed": int(lp_res.get("n_held_zero_alpha_imputed") or 0),
                "n_limit_price_missing_locked": int(lp_res.get("n_limit_price_missing_locked") or 0),
                "portfolio_unknown_weight": float(lp_res.get("portfolio_unknown_weight") or 0.0),
                "benchmark_unknown_weight": float(lp_res.get("benchmark_unknown_weight") or 0.0),
                "forced_exit_deferred": bool(lp_res.get("forced_exit_deferred")),
                "linprog_status_code": lp_res.get("linprog_status_code"),
                "fallback_mode": lp_res.get("fallback_mode"),
            },
            "cost_assumptions": {
                "commission_rate_buy": params["commission_rate_buy"],
                "commission_rate_sell": params["commission_rate_sell"],
                "slippage_buy": params["slippage_buy"],
                "slippage_sell": params["slippage_sell"],
                "stamp_tax_sell_today": pm.stamp_tax_rate(params, target_t),
                "lp_leg_penalties": list(pm.lp_leg_penalties(params)),
            },
            "signal_consistency_check": signal_consistency_check,
            "recompute_check": recompute_check,
            "input_files_audit": [
                {
                    "path": str(Path(loaded_in.manifest_path).resolve()),
                    "sha256": loaded_in.manifest_sha256,
                    "max_loaded_trade_date": max_loaded_trade_date,
                }
            ],
            "files": files_meta,
        }
        runs_mod.write_json_atomic(tmp_dir / "summary.json", summary, exclusive=True)
        report_md = "\n".join([
            f"# 因子应用信号报告（run_id={run_id}）",
            "",
            f"- mode: `signal` | weight_stage: `{weight_stage}` | signal_date: `{target_t}` | execution_date: `{execution_date_iso}`",
            f"- solver_status: `{solver_status}` | skip_reason: `{skip_reason}` | historical_signal_as_of: `{historical_signal_as_of}`",
            f"- main_acceptance_passed: `{main_acceptance_passed}`（`apply --mode signal` 是信号构建产物，非 LP 净值验收）",
            f"- recompute_check: `{recompute_check['passed']}` | signal_consistency_check: `{signal_consistency_check['passed']}`",
            "",
            "> 本文件为 `signal` 模式组合目标权重产物摘要，不构成投资建议；backtest 与净值账本由 T9 交付。",
            "",
        ])
        (tmp_dir / "report.md").write_text(report_md, encoding="utf-8")
    except Exception:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    os.rename(tmp_dir, final_dir)

    run_manifest_doc = {
        "run_id": run_id,
        "kind": "signal",
        "command_mode": "signal",
        "weight_stage": weight_stage,
        "created_at": summary["created_at"],
        "signal_date": target_t,
        "execution_date": execution_date_iso,
        "historical_signal_as_of": bool(historical_signal_as_of),
        "initial_cash_portfolio_assumed": initial_cash_portfolio_assumed,
        "strategy_params_hash": summary["strategy_params_hash"],
        "factor_set_manifest_hash": f_set_hash,
        "input_data_version": in_idv,
        "solver_status": solver_status,
        "skip_reason": skip_reason,
        "main_acceptance_passed": main_acceptance_passed,
        "recompute_check": recompute_check,
        "files": files_meta,
    }
    runs_mod.write_run_manifest(root, run_id, run_manifest_doc)
    runs_mod.write_receipt(root, run_id, {
        "run_id": run_id,
        "status": "ok",
        "kind": "signal",
        "weight_stage": weight_stage,
        "application_dir": str(final_dir),
        "summary_sha256": runs_mod.sha256_file(final_dir / "summary.json"),
        "recompute_check_passed": recompute_check["passed"],
    })
    ho_mod.append_output_index_entry(root, {
        "run_id": run_id,
        "kind": "signal",
        "artifact_path": str(final_dir),
        "manifest_hash": f_set_hash,
        "factor_set_manifest_hash": f_set_hash,
        "research_config_hash": rhash,
        "holdout_state": summary["holdout"]["holdout_state"],
        "holdout_metrics_included": False,
        "contains_holdout_metrics": False,
        "created_at": summary["created_at"],
    })

    return {
        "status": "ok",
        "mode": "signal",
        "run_id": run_id,
        "application_dir": str(final_dir),
        "summary_path": str(final_dir / "summary.json"),
        "weight_stage": weight_stage,
        "solver_status": solver_status,
        "skip_reason": skip_reason,
        "non_default_factor_set": non_default_factor_set,
        "main_acceptance_passed": main_acceptance_passed,
        "acceptance_block_reasons": block_reasons,
        "recompute_check": recompute_check,
        "recompute_check_passed": bool(recompute_check["passed"]),
        "signal_consistency_check": signal_consistency_check,
        "historical_signal_as_of": bool(historical_signal_as_of),
        "initial_cash_portfolio_assumed": initial_cash_portfolio_assumed,
        "max_loaded_trade_date": max_loaded_trade_date,
    }
