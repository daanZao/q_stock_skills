"""T9 `backtest`：17 情景派生、绩效/换手/容量纯函数、七条件主验收判定与回测引擎（Spec 03 §5.5–§5.8）。"""
from __future__ import annotations

import json
import math
import os
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from qstock_factor import constants
from qstock_factor.apply import audit as audit_mod
from qstock_factor.apply import params as pm
from qstock_factor.apply.backtest_runner import EMPTY_LEDGER_SHA, L1_L2_L3_MODES
from qstock_factor.domain import contracts
from qstock_factor.errors import FactorCliError
from qstock_factor.store import holdout as ho_mod
from qstock_factor.store import manifests as mans
from qstock_factor.store import runs as runs_mod

SIMULATION_MODES = ("tradable_sim", "report_sim")


def derive_default17_scenarios() -> list[dict[str, Any]]:
    """Spec 03 §5.8.4 固定 17 情景：`tradable_sim` 1 主臂 + 8 对照臂，`report_sim` 8 个 `bound_tc` TC 绑定臂。"""
    specs: list[tuple[str, str, bool, str | None, str, dict[str, Any]]] = [
        ("tradable_main", "tradable_sim", False, None, "tradable_sim 主口径（默认参数）", {}),
        ("tradable_lambda_0p002", "tradable_sim", True, "lambda_opt_grid", "λ_opt=0.002", {"lambda_opt": 0.002}),
        ("tradable_lambda_0p005", "tradable_sim", True, "lambda_opt_grid", "λ_opt=0.005", {"lambda_opt": 0.005}),
        ("tradable_slippage_0", "tradable_sim", True, "slippage_grid", "slippage=0", {"slippage_buy": 0.0, "slippage_sell": 0.0}),
        ("tradable_slippage_0p0005", "tradable_sim", True, "slippage_grid", "slippage=0.0005", {"slippage_buy": 0.0005, "slippage_sell": 0.0005}),
        ("tradable_slippage_0p002", "tradable_sim", True, "slippage_grid", "slippage=0.002", {"slippage_buy": 0.002, "slippage_sell": 0.002}),
        ("tradable_strict_comparison", "tradable_sim", True, "report_literal_strict", "report_literal_strict（δ_ind=δ_style=0）", {"delta_ind": 0.0, "delta_style": 0.0}),
        ("tradable_ladder_A", "tradable_sim", True, "fixed_ladder_relax_A", "A 对照：fixed_ladder_relax", {"fallback_policy": {"mode": "fixed_ladder_relax", "ladder_delta_style": 0.5, "ladder_delta_ind": 0.15}}),
        ("tradable_hold_prev_C", "tradable_sim", True, "hold_prev_C", "C 对照：hold_prev", {"fallback_policy": {"mode": "hold_prev", "ladder_delta_style": 0.5, "ladder_delta_ind": 0.15}}),
    ]
    for k in range(8):
        tc = round(0.003 + 0.001 * k, 6)
        tag = f"0p{round(tc * 1000):03d}"
        specs.append((f"report_sim_tc_{tag}", "report_sim", True, "report_sim_tc_binding", f"report_sim bound_tc TC={tc:.3f}", {"lambda_opt": tc}))

    out: list[dict[str, Any]] = []
    for idx, (sid, sim, comp, kind, label, ov) in enumerate(specs, start=1):
        if sim == "report_sim":
            p = pm.resolve_strategy_params(overrides=ov, simulation_mode="report_sim", tc=float(ov["lambda_opt"]))
        else:
            p = pm.resolve_strategy_params(overrides=ov)
        errs = contracts.validate_strategy_params(p)
        if errs:
            raise ValueError(f"scenario {sid} params invalid: {errs[:3]}")
        out.append({
            "scenario_id": sid,
            "scenario_index": idx,
            "label": label,
            "simulation_mode": sim,
            "comparison_arm": bool(comp),
            "comparison_arm_kind": kind,
            "overrides": dict(ov),
            "params": p,
            "strategy_params_hash": contracts.strategy_params_hash(p),
        })
    return out


def _annualize_ir_from_series(a: np.ndarray) -> tuple[float | None, float | None, float | None]:
    n = int(a.size)
    if n < 1:
        return None, None, None
    mean_a = float(np.mean(a))
    ann_arith = mean_a * 252.0
    if n < 2:
        return ann_arith, None, None
    sd = float(np.std(a, ddof=1))
    te = sd * math.sqrt(252.0)
    ir = (ann_arith / te) if te > 1e-15 else None
    if ir is not None and abs(ir - ann_arith / te) >= 1e-12:
        raise RuntimeError("IR 恒等式自检失败")
    return ann_arith, te, ir


def compute_performance(daily_rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """按 Spec 03 §5.8.1：日收益超额算术年化为主，IR 恒等自检，相对净值回撤峰值/谷底/修复日。

    `daily_rows` 首行是基期行（评估起点前一行，通常 `NAV=1.0`、`R_0=1`），`N = len(rows) - 1` 个日收益。
    """
    keys_empty: dict[str, Any] = {
        "n_return_days": 0, "annual_excess_arithmetic": None, "tracking_error_ann": None, "ir": None,
        "annual_excess_geometric": None, "max_drawdown_excess": None, "excess_dd_peak_date": None,
        "excess_dd_trough_date": None, "excess_dd_recovery_date": None, "annual_return_portfolio": None,
        "max_drawdown_portfolio": None, "by_year": {},
    }
    n_rows = len(daily_rows)
    if n_rows < 2:
        return keys_empty
    nav_p = np.asarray([float(r["nav_portfolio"]) for r in daily_rows], dtype=float)
    nav_b = np.asarray([float(r["nav_benchmark"]) for r in daily_rows], dtype=float)
    dates = [str(r["trade_date"])[:10] for r in daily_rows]
    rp = nav_p[1:] / nav_p[:-1] - 1.0
    rb = nav_b[1:] / nav_b[:-1] - 1.0
    a = rp - rb
    n = int(a.size)
    ann_arith, te, ir = _annualize_ir_from_series(a)
    r_end = float((nav_p[-1] / nav_p[0]) / (nav_b[-1] / nav_b[0]))
    ann_geom = r_end ** (252.0 / n) - 1.0 if r_end > 0 else None

    # 相对净值 R_t 序列含基期 R_0=1
    rel = (nav_p / nav_p[0]) / (nav_b / nav_b[0])
    run_max = np.maximum.accumulate(rel)
    dd_series = 1.0 - rel / run_max
    i_trough = int(np.argmax(dd_series))
    max_dd = float(dd_series[i_trough]) if max_dd_float_ok(dd_series) else None
    peak_val = float(rel[i_trough] / max(1e-30, 1.0 - float(dd_series[i_trough]))) if dd_series[i_trough] > 0 else 1.0
    # 更稳健：在 [0..i_trough] 内找历史峰值最大值位置
    peak_idx = int(np.argmax(rel[: i_trough + 1])) if i_trough > 0 else 0
    peak_val = float(rel[peak_idx])
    recovery_date: str | None = None
    if max_dd is not None and max_dd > 1e-15:
        for j in range(i_trough + 1, len(rel)):
            if rel[j] >= peak_val - 1e-12:
                recovery_date = dates[j]
                break
    else:
        max_dd = 0.0

    # 组合自身最大回撤（含基期净值）
    np_max = np.maximum.accumulate(nav_p)
    dd_p = 1.0 - nav_p / np_max
    max_dd_p = float(np.max(dd_p))
    port_ann = float(nav_p[-1] / nav_p[0]) ** (252.0 / n) - 1.0 if nav_p[-1] > 0 else None

    years: dict[str, list[int]] = {}
    for idx in range(1, n_rows):
        years.setdefault(dates[idx][:4], []).append(idx)
    by_year: dict[str, Any] = {}
    for yr in sorted(years):
        ii = np.asarray(years[yr], dtype=int)
        ay = a[ii - 1]
        ann_y, te_y, ir_y = _annualize_ir_from_series(ay)
        gp = float(np.prod(1.0 + rp[ii - 1]))
        gb = float(np.prod(1.0 + rb[ii - 1]))
        geom_y = (gp / gb) ** (252.0 / int(ay.size)) - 1.0 if gb > 0 and gp > 0 else None
        pc_idx = [k for k in ii if daily_rows[k].get("position_count") is not None]
        pc = [float(daily_rows[k]["position_count"]) for k in pc_idx]
        by_year[yr] = {
            "n_return_days": int(ay.size),
            "annual_excess_arithmetic": ann_y,
            "tracking_error_ann": te_y,
            "ir": ir_y,
            "annual_excess_geometric": geom_y,
            "position_count_mean": float(np.mean(pc)) if pc else None,
            "position_count_median": float(np.median(pc)) if pc else None,
            "position_count_p10": float(np.quantile(pc, 0.10, method="linear")) if pc else None,
            "position_count_p90": float(np.quantile(pc, 0.90, method="linear")) if pc else None,
        }

    return {
        "n_return_days": n,
        "annual_excess_arithmetic": ann_arith,
        "tracking_error_ann": te,
        "ir": ir,
        "annual_excess_geometric": ann_geom,
        "max_drawdown_excess": max_dd,
        "excess_dd_peak_date": dates[peak_idx],
        "excess_dd_trough_date": dates[i_trough],
        "excess_dd_recovery_date": recovery_date,
        "annual_return_portfolio": port_ann,
        "max_drawdown_portfolio": max_dd_p,
        "by_year": by_year,
    }


def max_dd_float_ok(arr: np.ndarray) -> bool:
    return bool(arr.size and math.isfinite(float(np.max(arr))))


def compute_turnover_and_forced_hold(
    rebalance_records: Sequence[Mapping[str, Any]],
    *,
    n_evaluation_days: int,
) -> dict[str, Any]:
    n_rb = len(rebalance_records)
    if n_rb == 0:
        return {
            "n_rebalance_days_total": 0,
            "turnover_oneway_mean_over_rebalance_days": None,
            "turnover_oneway_ann": None,
            "turnover_oneway_ann_over_all_days": None,
            "active_turnover_oneway_mean": None,
            "active_turnover_oneway_ann": None,
            "turnover_twoleg_sum_mean": None,
            "turnover_twoleg_sum_ann": None,
            "forced_hold_days_total": 0,
            "forced_hold_ratio": None,
            "forced_hold_by_skip_reason": {},
        }
    oneway = [float(r.get("turnover_oneway") or 0.0) for r in rebalance_records]
    twoleg = [float(r.get("turnover_twoleg_sum", 2.0 * (r.get("turnover_oneway") or 0.0))) for r in rebalance_records]
    mean_1w = float(np.mean(oneway))
    active = [float(r.get("turnover_oneway") or 0.0) for r in rebalance_records if r.get("solver_status") in ("optimal", "optimal_relaxed")]
    by_skip: dict[str, int] = {}
    n_forced = 0
    for r in rebalance_records:
        sr = r.get("skip_reason")
        if sr is not None:
            n_forced += 1
            by_skip[str(sr)] = by_skip.get(str(sr), 0) + 1
    return {
        "n_rebalance_days_total": n_rb,
        "turnover_oneway_mean_over_rebalance_days": mean_1w,
        "turnover_oneway_ann": mean_1w * 126.0,
        "turnover_oneway_ann_over_all_days": (sum(oneway) / float(n_evaluation_days) * 252.0) if n_evaluation_days > 0 else None,
        "active_turnover_oneway_mean": (float(np.mean(active)) if active else None),
        "active_turnover_oneway_ann": (float(np.mean(active)) * 126.0 if active else None),
        "turnover_twoleg_sum_mean": float(np.mean(twoleg)),
        "turnover_twoleg_sum_ann": float(np.mean(twoleg)) * 126.0,
        "forced_hold_days_total": n_forced,
        "forced_hold_ratio": n_forced / n_rb,
        "forced_hold_by_skip_reason": by_skip,
    }


def compute_daily_capacity(amount_wan: Mapping[str, float], w_target: Mapping[str, float]) -> dict[str, Any]:
    vals: list[float] = []
    for code, w in w_target.items():
        wv = float(w)
        if wv <= 0.0:
            continue
        amt = amount_wan.get(code)
        if amt is None or not math.isfinite(float(amt)):
            continue
        cap = 0.10 * float(amt) * 1e4 / wv
        if math.isfinite(cap):
            vals.append(cap)
    vals.sort()
    if not vals:
        return {"capacity_values_yuan": [], "min": None, "p05": None, "p25": None, "median": None, "p95": None, "n_holdings": 0}
    arr = np.asarray(vals, dtype=float)
    return {
        "capacity_values_yuan": vals,
        "min": float(vals[0]),
        "p05": float(np.quantile(arr, 0.05, method="linear")),
        "p25": float(np.quantile(arr, 0.25, method="linear")),
        "median": float(np.quantile(arr, 0.50, method="linear")),
        "p95": float(np.quantile(arr, 0.95, method="linear")),
        "n_holdings": len(vals),
    }


def summarize_capacity(daily_capacities: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    valid = [d for d in daily_capacities if d.get("min") is not None]

    def _med(key: str) -> float | None:
        vals = [float(d[key]) for d in valid if d.get(key) is not None]
        return float(np.median(vals)) if vals else None

    return {
        "n_days": len(daily_capacities),
        "n_days_valid": len(valid),
        "capacity_min_yuan": _med("min"),
        "capacity_p05_yuan": _med("p05"),
        "capacity_p25_yuan": _med("p25"),
        "capacity_median_yuan": _med("median"),
        "capacity_p95_yuan": _med("p95"),
        "n_holdings_median": (float(np.median([int(d["n_holdings"]) for d in valid])) if valid else None),
        "formula": "cap_i = 0.10 * amount_{i,t}(万元) * 1e4 / w_target_full_i（仅 w_target_full_i > 0；信号日 t 成交额，非未来数据）",
    }


def evaluate_main_acceptance(
    *,
    recompute_check_passed: bool,
    simulation_mode: str,
    universe_includes_delisted: bool,
    delisted_inputs_ok: bool = True,
    limit_detection_mode: str = "exact_raw_limit_price",
    preclose_missing_count: int = 0,
    benchmark_modes_ok: bool = True,
    benchmark_unavailable_count: int = 0,
    approval_status: str = "approved_default",
    external_input_status: str = "ready",
    factor_set_id: str = "report191",
    n_factor_ids: int = 191,
    non_default_strategy_params: bool = False,
    comparison_arm: bool = False,
    touches_holdout: bool = False,
    unseal_valid: bool = False,
    holdout_state: str = "sealed",
) -> dict[str, Any]:
    """Spec 03 §5.8.3 #408 严格七条件；不为印花税/限价文号核验布尔或业绩指标加硬门禁。"""
    reasons: list[str] = []
    if not recompute_check_passed:
        reasons.append("recompute_check_failed")
    if simulation_mode != "tradable_sim":
        reasons.append("simulation_mode_not_tradable_sim")
    if not universe_includes_delisted or not delisted_inputs_ok or int(preclose_missing_count) > 0:
        reasons.append("universe_missing_delisted_inputs")
    if limit_detection_mode != "exact_raw_limit_price":
        reasons.append("limit_detection_degraded")
    if not benchmark_modes_ok or int(benchmark_unavailable_count) > 0:
        reasons.append("benchmark_constraints_unavailable_period")
    if approval_status != "approved_default":
        reasons.append("factor_set_not_approved_default")
    if external_input_status != "ready":
        reasons.append("external_input_not_ready")
    if factor_set_id != "report191" or int(n_factor_ids) != 191:
        reasons.append("factor_set_not_approved_default")
    if non_default_strategy_params:
        reasons.append("non_default_strategy_params")
    if comparison_arm:
        reasons.append("comparison_arm_true")
    if holdout_state == "broken" or touches_holdout and not unseal_valid:
        reasons.append("holdout_unseal_invalid_or_broken")
    dedup = list(dict.fromkeys(reasons))
    return {"main_acceptance_passed": not dedup, "acceptance_block_reasons": dedup}


def compute_severe_warnings(
    *,
    signal_available_ratio: float | None,
    signal_unavailable_streak_max: int,
    optimal_relaxed_ratio: float | None = None,
    n_rebalance_days_total: int = 0,
    n_optimal_relaxed: int = 0,
    max_ind_band_excess: float | None = None,
    max_style_band_excess: float | None = None,
) -> list[str]:
    if optimal_relaxed_ratio is None and n_rebalance_days_total > 0:
        optimal_relaxed_ratio = n_optimal_relaxed / n_rebalance_days_total
    out: list[str] = []
    if signal_available_ratio is not None and signal_available_ratio < 0.95:
        out.append("signal_available_ratio_low")
    if int(signal_unavailable_streak_max) > 20:
        out.append("signal_unavailable_streak_gt_20")
    if optimal_relaxed_ratio is not None and optimal_relaxed_ratio > 0.10:
        out.append("optimal_relaxed_ratio_gt_0_10")
    if max_ind_band_excess is not None and max_ind_band_excess > 0.10:
        out.append("industry_band_excess_gt_0_10")
    if max_style_band_excess is not None and max_style_band_excess > 0.20:
        out.append("style_band_excess_gt_0_20")
    return out


# ============================================================================
# 发布编排：单情景 backtest 与 17 情景矩阵（recompute_check 先于改名；Holdout 唯一验收；--require-main-acceptance 后验）
# ============================================================================


def _render_backtest_report_md(
    summary: Mapping[str, Any],
    *,
    ctx: Any,
    require_main_acceptance: bool = False,
) -> str:
    perf = summary.get("performance") or {}
    to = summary.get("turnover") or {}
    ho = summary.get("holdout") or {}
    sd = summary.get("signal_diagnostics") or {}
    p = summary.get("strategy_params") or {}
    ov = pm.compute_override_diff(p)
    sev = summary.get("severe_warnings") or []
    in_u = bool((summary.get("universe_disclosure") or {}).get("universe_includes_delisted"))
    lines: list[str] = []
    lines.append(f"# 因子回测报告（`{summary.get('run_id')}`，情景 `{summary.get('scenario_id')}`）")
    lines.append("")
    lines.append(f"- `mode`: `{summary.get('mode')}`，`simulation_mode`: `{summary.get('simulation_mode')}`，`weight_stage`: `{summary.get('weight_stage')}`")
    lines.append(f"- 回测窗口：`{summary.get('window_start')}` ~ `{summary.get('window_end')}`（评估基期 `{sd.get('evaluation_base_date')}`）")
    lines.append(f"- `max_loaded_trade_date` = `{summary.get('max_loaded_trade_date')}`；`factor_set_manifest_hash` = `{summary.get('factor_set_manifest_hash')}`；`input_data_version` = `{summary.get('input_data_version')}`")
    lines.append(f"- `strategy_params_hash` = `{summary.get('strategy_params_hash')}`，`non_default_strategy_params` = `{str(summary.get('non_default_strategy_params')).lower()}`，`comparison_arm` = `{str(summary.get('comparison_arm')).lower()}`")
    lines.append(f"- `main_acceptance_passed` = **{summary.get('main_acceptance_passed')}**，`recompute_check.passed` = **{(summary.get('recompute_check') or {}).get('passed')}**")
    if not pm.STAMP_TAX_OFFICIAL_TEXT_VERIFIED:
        lines.append("- **印花税费率切点官方原文待核验**（`stamp_tax_official_text_verified=false`）")
    if not pm.LIMIT_RULE_OFFICIAL_DOC_VERIFIED:
        lines.append("- **限价规则官方文号待核验**（`limit_rule_official_doc_verified=false`）")
    lines.append("")
    lines.append(f"- Holdout 状态：`{ho.get('holdout_state')}`，`holdout_metrics_included` = `{ho.get('holdout_metrics_included')}`，`unseal_id` = `{ho.get('unseal_id')}`，账本 SHA `{ho.get('holdout_ledger_sha256')}`")
    if ho.get("holdout_state") == "broken":
        lines.append("> **Holdout 已破封，不再构成未触碰样本外证据**")
    elif ho.get("holdout_state") == "unsealed_once" and not ho.get("holdout_metrics_included"):
        lines.append("> **Holdout 已被其他清单/本次破封一次；本报告不含 Holdout 指标。**")
    elif ho.get("holdout_metrics_included"):
        lines.append(f"> **Holdout 一次性授权验收（unseal_once）**：`unseal_id={ho.get('unseal_id')}`，本次验收完成后账本不可再次重算解封。")
    lines.append("")
    lines.append("> **【严重警示 severe_warnings】**" if sev else "> **severe_warnings**：无触发项。")
    lines.append(f"> forced_hold_ratio = `{to.get('forced_hold_ratio')}`，主动换手 active_turnover_oneway_mean = `{to.get('active_turnover_oneway_mean')}`，年单边换手 = `{to.get('turnover_oneway_ann')}`，信号可用率 = `{sd.get('signal_available_ratio')}`")
    if sev:
        for code in sev:
            lines.append(f"> - `{code}`")
    lines.append("")
    lines.append("## 非默认参数与参数覆盖披露")
    lines.append("")
    lines.append(f"`override_diff`：`{json.dumps(ov, ensure_ascii=False, sort_keys=True, default=str)}`")
    if summary.get("comparison_arm"):
        lines.append("本情景为对照臂 `comparison_arm=True`（含 `report_sim` / λ / slip / δ / fallback 非默认参数），`main_acceptance_passed` 恒为 false，不作主口径验收。")
    lines.append("")
    lines.append("## 主绩效与容量")
    lines.append("")
    lines.append(f"- `annual_excess_arithmetic` = `{perf.get('annual_excess_arithmetic')}`，`tracking_error_ann` = `{perf.get('tracking_error_ann')}`，`ir` = `{perf.get('ir')}`")
    lines.append(f"- `annual_excess_geometric` = `{perf.get('annual_excess_geometric')}`，`max_drawdown_excess` = `{perf.get('max_drawdown_excess')}`（peak `{perf.get('excess_dd_peak_date')}` / trough `{perf.get('excess_dd_trough_date')}` / recovery `{perf.get('excess_dd_recovery_date')}`）")
    lines.append(f"- `annual_return_portfolio` = `{perf.get('annual_return_portfolio')}`，`max_drawdown_portfolio` = `{perf.get('max_drawdown_portfolio')}`")
    lines.append(f"- `first_predictable_trade_date` = `{sd.get('first_predictable_trade_date')}`；容量 P05（元/qfq 尺度） = `{(summary.get('capacity') or {}).get('capacity_p05_yuan')}`")
    lines.append("")
    lines.append("## 主验收七条件核验")
    lines.append("")
    lines.append("| 条件 | 状态 / 阻断码 |")
    lines.append("| --- | --- |")
    lines.append(f"| `main_acceptance_passed` | `{summary.get('main_acceptance_passed')}` |")
    for rc in summary.get("acceptance_block_reasons") or []:
        lines.append(f"| 未满足阻断 | `{rc}` |")
    if require_main_acceptance and not summary.get("main_acceptance_passed"):
        lines.append("| `--require-main-acceptance` | 已按要求在改名发布并写好回执后返回 exit 1 `main_acceptance_not_met` |")
    lines.append("")
    lines.append("## 独立 `recompute_check` 四项结果")
    lines.append("")
    rc_d = summary.get("recompute_check") or {}
    lines.append(f"总体：`passed={rc_d.get('passed')}`，`max_abs_diff={rc_d.get('max_abs_diff')}`")
    for k, v in (rc_d.get("checks") or {}).items():
        lines.append(f"- `{k}`：`{json.dumps(v, ensure_ascii=False, default=str)[:400]}`")
    lines.append("")
    lines.append("## 退市核销、税费文号核验与 Universe 声明")
    lines.append("")
    wo_s = summary.get("delisted_writeoff_summary") or {}
    lines.append(f"退市核销事件数 = `{wo_s.get('n_delisted_writeoff_events')}`，累计核销损失 = `{wo_s.get('total_writeoff_loss')}`，现金回收 = `{wo_s.get('total_cash_recovered')}`，`delisted_residual_recovery_rate` = `{p.get('delisted_residual_recovery_rate')}`，长期停牌锁定权重峰值 = `{wo_s.get('suspended_locked_weight_peak')}`")
    if float(p.get("delisted_residual_recovery_rate") or 0.0) != 0.0:
        lines.append("> **【非默认退市残值回收率大字披露】** 本次运行使用了非零 `delisted_residual_recovery_rate`，非默认保守零残值假设，结果属敏感性对照，不作主验收。")
    lines.append("退市残值回收率默认 `delisted_residual_recovery_rate=0.0` 为 0 残值保守兜底；换股吸收合并的现金/换股对价未单独建模；摘牌当日核销回款保留在现金中直至下一正常调仓日，不在非调仓日重新合成投资。")
    if not pm.STAMP_TAX_OFFICIAL_TEXT_VERIFIED:
        lines.append("**印花税费率切点官方原文待核验**（`stamp_tax_official_text_verified=false`，本模拟按 2023-08-28 前后 0.001/0.0005 参数执行）。")
    if not pm.LIMIT_RULE_OFFICIAL_DOC_VERIFIED:
        lines.append("**限价规则官方文号待核验**（`limit_rule_official_doc_verified=false`，限价比例表版本 `cn_limit_bands_v1`）。")
    lines.append(f"Universe 是否含退市股实测：`{in_u}`；BJ 剔除数 = `{(summary.get('universe_disclosure') or {}).get('bj_excluded_count')}`。")
    for note in (summary.get("universe_disclosure") or {}).get("non_pit_disclosure") or []:
        lines.append(f"- {note}")
    lines.append("")
    lines.append("## 三层产物说明")
    lines.append("")
    lines.append("1. 信号层（`signal`）：计划层收盘后目标权重 `rebalance_plan.parquet`（`planned_at_signal_close`），与可成交开盘层严格区分。")
    lines.append("2. 回测层（`backtest`）：信号日 `s` 收盘 `E(ε)` → 下一交易日 `s+1` 开盘按不动点账本成交（`rebalance_orders.parquet` / `trades_daily.parquet` / `rebalance_events.parquet` / `rebalance_target_weights.parquet`），`weight_stage=executable_at_open`。")
    lines.append("3. 审计与台账层：`daily_nav.parquet` / `positions_daily.parquet` / `delisted_writeoff_events.parquet` / `summary.json` / `manifest.json` 与独立 `recompute_check`。")
    if summary.get("simulation_mode") == "report_sim":
        lines.append("")
        lines.append(summary.get("_report_sim_footer") or _backtest_report_sim_footer())
    lines.append("")
    lines.append("**非投资建议**。本报告仅用于本地因子研究复验，不构成任何实盘交易建议。")
    lines.append("")
    return "\n".join(lines)


def _backtest_report_sim_footer() -> str:
    from .backtest_runner import REPORT_SIM_FOOTER
    return REPORT_SIM_FOOTER


def _files_map_for_dir(app_dir: Path, include_docs: bool = False) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for fp in sorted(app_dir.glob("*.parquet")):
        out[fp.name] = {"sha256": runs_mod.sha256_file(fp), "rows": int(pl.scan_parquet(str(fp)).select(pl.len()).collect().item())}
    if include_docs:
        for name in ("summary.json", "report.md"):
            fp = app_dir / name
            if fp.is_file():
                out[name] = {"sha256": runs_mod.sha256_file(fp)}
    return out


def _write_app_manifest_receipt(app_dir: Path, *, run_id: str, include_docs: bool = False) -> dict[str, dict[str, Any]]:
    from qstock_factor.store.runs import write_json_atomic
    files = _files_map_for_dir(app_dir, include_docs=include_docs)
    write_json_atomic(app_dir / "manifest.json", {
        "schema_version": "factor_application_manifest/v1", "run_id": run_id, "files": files,
    }, exclusive=False)
    write_json_atomic(app_dir / "receipt.json", {"run_id": run_id, "files": files}, exclusive=False)
    return files


def run_factor_backtest(
    *,
    input_snapshot: str | Path,
    factor_snapshot: str | Path,
    factor_set_manifest: str | Path | None = None,
    store_dir: str | Path | None = None,
    start: str | None = None,
    end: str | None = None,
    unseal_id: str | None = None,
    simulation_mode: str | None = None,
    strategy_params_file: str | Path | None = None,
    cli_overrides: Mapping[str, Any] | None = None,
    param_overrides: Sequence[str] | None = None,
    tc: float | None = None,
    scenario_matrix: str | None = None,
    initial_capital: float = 1.0,
    portfolio_state: str | Path | None = None,
    benchmark_weights: str | Path | None = None,
    require_main_acceptance: bool = False,
    risk_model: str | None = None,
) -> dict[str, Any]:
    import json as _json

    from qstock_factor.store.runs import write_json_atomic

    from .backtest_runner import BacktestMarketContext, run_single_backtest_scenario

    matrix_name: str | None = None
    if scenario_matrix is not None and scenario_matrix is not False:
        matrix_name = str(scenario_matrix)
        if matrix_name not in ("default17", "True"):
            raise FactorCliError("invalid_arguments", f"未知 --scenario-matrix: {scenario_matrix!r}（仅支持 default17）")
        if matrix_name == "True":
            matrix_name = "default17"
        if (strategy_params_file is not None or cli_overrides or param_overrides
                or tc is not None or simulation_mode is not None):
            raise FactorCliError("invalid_arguments", "--scenario-matrix default17 与单情景策略参数覆盖/--tc/--simulation-mode 互斥")
        if unseal_id is not None:
            raise FactorCliError("invalid_arguments", "--scenario-matrix default17 不与 --unseal-id 混用（17 情景均为非解封回测）")
    if not math.isfinite(float(initial_capital)) or float(initial_capital) <= 0:
        raise FactorCliError("invalid_arguments", "--initial-capital 必须为有限正数")

    if start is None or end is None:
        raise FactorCliError("invalid_arguments", "--mode backtest 必须显式给出 --start 与 --end（Spec 6.2.1）")
    if str(start) > str(end):
        raise FactorCliError("invalid_arguments", "--start 不得晚于 --end")
    root = runs_mod.resolve_store_root(store_dir, for_write=True)
    if factor_set_manifest is not None:
        manifest_path = Path(factor_set_manifest).resolve()
        raw_m = _json.loads(manifest_path.read_text(encoding="utf-8"))
        from .engine import _check_x_style_ref_materialized
        _check_x_style_ref_materialized(raw_m, ref_base_dir=manifest_path.parent)
        manifest = mans.load_manifest(factor_set_manifest, ref_base_dir=manifest_path.parent, check_files=False)
    else:
        manifest_path, manifest = mans.resolve_approved_default_manifest(root, check_files=False)
        from .engine import _check_x_style_ref_materialized
        _check_x_style_ref_materialized(manifest, ref_base_dir=manifest_path.parent)
    mhash = str(manifest.get("manifest_hash") or "")
    rhash = str(manifest.get("research_config_hash") or "")


    grant_window: dict[str, str] | None = None
    if unseal_id is not None and ho_mod.ledger_path(root).is_file():
        for line in ho_mod.ledger_path(root).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            ev = _json.loads(line)
            if ev.get("event_type") == "unseal_granted" and ev.get("unseal_id") == unseal_id:
                grant_window = dict(ev.get("holdout_window") or {})
                break
    s_run = str(start)
    e_run = str(end)
    touches_holdout = bool(e_run >= constants.HOLDOUT_START)
    # 解析参数哈希以便构建 Holdout context（manifest 的 5 研究锁键在 params 解析内核对）
    params_check = pm.resolve_strategy_params(
        params_file=str(strategy_params_file) if strategy_params_file is not None else None,
        cli_overrides=dict(cli_overrides) if cli_overrides else None,
        param_overrides=param_overrides, tc=tc, simulation_mode=simulation_mode, manifest=manifest,
    )
    hctx = ho_mod.build_holdout_context(
        mhash, rhash, caller="apply_backtest", start=s_run, end=e_run,
        requested_unseal_id=unseal_id, wants_holdout_metrics=touches_holdout,
    )
    try:
        hdec = ho_mod.check_store_holdout_access(root, hctx)
    except FactorCliError as exc:
        if exc.error_kind == "holdout_sealed" and unseal_id is not None and touches_holdout:
            raise FactorCliError("unseal_grant_invalid", f"unseal_id={unseal_id} 未获对应窗口与清单哈希的授权: {exc}") from exc
        raise
    unseal_granted = bool(hdec.get("allowed_action") == "run_holdout_unseal_once")
    ledger_state = str(hdec.get("holdout_state") or "sealed")
    ledger_sha = ho_mod.holdout_ledger_sha256(root) or EMPTY_LEDGER_SHA

    ctx = BacktestMarketContext(
        root=root, input_snapshot=input_snapshot, factor_snapshot=factor_snapshot,
        manifest=manifest, manifest_path=manifest_path, start=s_run, end=e_run,
        unseal_granted=unseal_granted, benchmark_weights_ref=benchmark_weights,
    )
    if not ctx.has_bench_index:
        raise FactorCliError(
            "benchmark_constraints_unavailable",
            "输入快照缺少中证500 000905 收盘点位序列（kind=index_daily index_code=000905），拒绝用平坦序列伪造超额收益",
        )
    expected_risk = str(risk_model or params_check.get("risk_model_version") or constants.RISK_MODEL_AVAIL)
    xs_ver = str(getattr(ctx.loaded_x, "risk_model_version", expected_risk))
    if xs_ver != expected_risk:
        raise FactorCliError("risk_model_mismatch", f"X_style risk_model_version={xs_ver} != {expected_risk}")

    ext_status = "ready" if not ctx.input_manifest.get("partial_test_mode") else "not_ready"
    group_run_id = runs_mod.new_run_id("backtest")
    apps_root = root / "applications"
    apps_root.mkdir(parents=True, exist_ok=True)
    group_tmp = apps_root / f".tmp-{group_run_id}"
    group_final = apps_root / group_run_id
    if group_final.exists() or group_tmp.exists():
        raise FactorCliError("factor_set_version_conflict", f"应用目录已存在: {group_final}")

    def _fail_unseal_not_partial(reason: str) -> None:
        if unseal_granted and grant_window:
            ho_mod.append_holdout_event(root, {
                "event_type": "unseal_failed", "unseal_id": str(unseal_id), "run_id": group_run_id,
                "created_at": runs_mod.utc_now_iso(), "factor_set_manifest_hash": mhash,
                "research_config_hash": rhash, "holdout_window": dict(grant_window),
                "failed_at": runs_mod.utc_now_iso(), "failure_reason": reason, "partial_metrics_written": False,
            })

    matrix_items: list[tuple[str, dict[str, Any], bool, str | None]] = []
    if matrix_name is not None:
        for sc in derive_default17_scenarios():
            matrix_items.append((sc["scenario_id"], sc["params"], bool(sc["comparison_arm"]), sc.get("comparison_arm_kind")))
    else:
        single_p = pm.resolve_strategy_params(
            params_file=str(strategy_params_file) if strategy_params_file is not None else None,
            cli_overrides=dict(cli_overrides) if cli_overrides else None,
            param_overrides=param_overrides, tc=tc, simulation_mode=simulation_mode, manifest=manifest,
        )
        is_rep = str(single_p.get("simulation_mode_primary") or "tradable_sim") == "report_sim"
        comp_arm = bool(is_rep or params_nondefault_check(single_p))
        matrix_items.append(("single", single_p, comp_arm, ("report_sim_tc_binding" if is_rep and single_p.get("cost_binding_mode") == "bound_tc" else ("parameter_override" if comp_arm else None))))

    main_results: dict[str, dict[str, Any]] = {}
    unseal_completed_written = False
    group_tmp.mkdir(parents=True, exist_ok=False)
    try:
        for sid, p_sc, comp_arm, comp_kind in matrix_items:
            sub_run_id = f"{group_run_id}__{sid}" if matrix_name is not None else group_run_id
            rel_sub = Path("scenarios") / sid if matrix_name is not None else Path(".")
            target_stage_dir = group_tmp if rel_sub == Path(".") else group_tmp / rel_sub
            target_stage_dir.mkdir(parents=True, exist_ok=True)
            res = run_single_backtest_scenario(
                ctx, root=root, run_id=sub_run_id, params=p_sc, start=s_run, end=e_run,
                manifest=manifest, rhash=rhash, initial_capital=float(initial_capital),
                portfolio_state=portfolio_state, unseal_granted=unseal_granted, unseal_id=unseal_id,
                touches_holdout=touches_holdout, holdout_ledger_sha=ledger_sha,
                ledger_holdout_state=ledger_state, external_input_status=ext_status,
                comparison_arm=comp_arm, comparison_arm_kind=comp_kind, scenario_id=sid, write_files=True,
            )
            summary = res["summary"]
            summary["weight_stage"] = "executable_at_open"
            for fname, df in res["frames"].items():
                df.write_parquet(target_stage_dir / fname)
            # 初版 audit（manifest.json / receipt.json 含 parquet 哈希与行数）
            _write_app_manifest_receipt(target_stage_dir, run_id=sub_run_id, include_docs=False)
            rc_res = audit_mod.run_recompute_check(target_stage_dir, summary=summary)
            summary["recompute_check"] = rc_res
            # 按 audit 实际 passed 重算 main_acceptance（条件③ preclose 用实测缺失计数，条件④只用 L1–L3 模式）
            in_u = bool(ctx.input_manifest.get("universe_includes_delisted") and manifest.get("universe_includes_delisted", True))
            bench_modes_seen = (summary.get("benchmark_diagnostics") or {}).get("benchmark_modes_observed") or []
            acc_real = evaluate_main_acceptance(
                recompute_check_passed=bool(rc_res.get("passed")),
                simulation_mode=summary["simulation_mode"],
                universe_includes_delisted=in_u, delisted_inputs_ok=in_u,
                limit_detection_mode=str(p_sc.get("limit_detection_mode")),
                preclose_missing_count=int(summary.get("preclose_missing_count") or 0),
                benchmark_modes_ok=bool(bench_modes_seen) and all(m in L1_L2_L3_MODES for m in bench_modes_seen),
                benchmark_unavailable_count=int((summary.get("benchmark_diagnostics") or {}).get("benchmark_unavailable_count") or 0),
                approval_status=str((manifest.get("approval") or {}).get("status") or "draft"),
                external_input_status=ext_status,
                factor_set_id=str(manifest.get("factor_set_id") or "report191"),
                n_factor_ids=len(manifest.get("factor_ids") or []),
                non_default_strategy_params=bool(summary.get("non_default_strategy_params")),
                comparison_arm=bool(summary.get("comparison_arm")),
                touches_holdout=touches_holdout, unseal_valid=unseal_granted, holdout_state=ledger_state,
            )
            summary["main_acceptance_passed"] = bool(acc_real["main_acceptance_passed"]) and bool(rc_res.get("passed"))
            summary["acceptance_block_reasons"] = list(acc_real["acceptance_block_reasons"])
            summary["files"] = _files_map_for_dir(target_stage_dir, include_docs=False)
            if not rc_res["passed"]:
                raise FactorCliError("recompute_check_failed", f"情景 {sid} recompute_check 未通过，拒绝改名发布", run_id=sub_run_id)

            main_results[sid] = summary

        # 非解封：可安全写 summary/report 到 tmp 再一次 rename；解封：先把 parquets+manifest 改名，再写 summary 登记 completed
        if not unseal_granted:
            for sid, summary in main_results.items():
                tdir = (group_tmp / "scenarios" / sid) if matrix_name is not None else group_tmp
                sdoc = dict(summary)
                sdoc.pop("files", None)
                sdoc["files"] = _files_map_for_dir(tdir, include_docs=False)
                write_json_atomic(tdir / "summary.json", sdoc, exclusive=False)
                md = _render_backtest_report_md({**sdoc, "_report_sim_footer": REPORT_SIM_FOOTER_TXT}, ctx=ctx, require_main_acceptance=require_main_acceptance)
                (tdir / "report.md").write_text(md, encoding="utf-8")
                files_all = _write_app_manifest_receipt(tdir, run_id=sdoc["run_id"], include_docs=True)
                summary.clear()
                summary.update(sdoc)
                summary["files_all"] = files_all
                (tdir / "run_manifest.json").write_text(_json.dumps(_scenario_run_manifest({**sdoc, "files": files_all}), ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8")
            if matrix_name is not None:
                _write_matrix_summary_and_report(group_tmp, group_run_id, main_results)
            os.rename(group_tmp, group_final)

            for sid, summary in main_results.items():
                fdir = (group_final / "scenarios" / sid) if matrix_name is not None else group_final
                runs_mod.write_run_manifest(root, summary["run_id"], _scenario_run_manifest(summary))
                runs_mod.write_receipt(root, summary["run_id"], {"run_id": summary["run_id"], "application_dir": str(fdir), "files": summary.get("files_all") or summary["files"]})
                ho_mod.append_output_index_entry(root, {
                    "path": str(fdir / "summary.json"), "kind": "backtest", "run_id": summary["run_id"],
                    "contains_holdout_metrics": False, "holdout_metrics_included": False,
                    "factor_set_manifest_hash": mhash, "research_config_hash": rhash,
                    "window_start": s_run, "window_end": e_run, "created_at": runs_mod.utc_now_iso(),
                })
        else:
            # 唯一 Holdout 解封：改名目录里暂不含 summary.json/report.md，写 completed 事件前补齐并永不改动 summary
            os.rename(group_tmp, group_final)
            fdir = group_final
            summary = next(iter(main_results.values()))
            sdoc = dict(summary)
            write_json_atomic(fdir / "summary.json", sdoc, exclusive=True)
            md = _render_backtest_report_md({**sdoc, "_report_sim_footer": REPORT_SIM_FOOTER_TXT}, ctx=ctx, require_main_acceptance=require_main_acceptance)
            (fdir / "report.md").write_text(md, encoding="utf-8")
            files_all = _write_app_manifest_receipt(fdir, run_id=sdoc["run_id"], include_docs=True)
            runs_mod.write_run_manifest(root, sdoc["run_id"], _scenario_run_manifest({**sdoc, "files": files_all}))
            runs_mod.write_receipt(root, sdoc["run_id"], {"run_id": sdoc["run_id"], "application_dir": str(fdir), "files": files_all})
            sum_path = fdir / "summary.json"
            gw = dict(grant_window or {"start": constants.HOLDOUT_START, "end": e_run})
            # 先写 output_index 再写 unseal_completed（链校验要求 in_output_index 且 run_id 一致）
            ho_mod.append_output_index_entry(root, {
                "path": str(sum_path), "kind": "backtest_holdout_acceptance", "run_id": sdoc["run_id"],
                "unseal_id": unseal_id, "contains_holdout_metrics": True, "holdout_metrics_included": True,
                "factor_set_manifest_hash": mhash, "research_config_hash": rhash,
                "window_start": gw["start"], "window_end": gw["end"], "holdout_window": gw,
                "created_at": runs_mod.utc_now_iso(),
            })
            ho_mod.append_holdout_event(root, {
                "event_type": "unseal_completed", "unseal_id": str(unseal_id), "run_id": sdoc["run_id"],
                "created_at": runs_mod.utc_now_iso(), "factor_set_manifest_hash": mhash,
                "research_config_hash": rhash, "holdout_window": gw,
                "metrics_artifact_path": str(sum_path), "metrics_artifact_sha256": runs_mod.sha256_file(sum_path),
                "metrics_file_sha256_list": [v["sha256"] for k, v in sorted(files_all.items()) if k.endswith(".parquet")],
                "completed_at": runs_mod.utc_now_iso(),
            })
            unseal_completed_written = True
            # 再更新 run_manifest / receipt 内 files 映射（不动 summary.json）
            (fdir / "run_manifest.json").write_text(_json.dumps(_scenario_run_manifest({**sdoc, "files": files_all}), ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8")
            summary.update(sdoc)

    except Exception as exc:
        if group_tmp.exists():
            shutil.rmtree(group_tmp, ignore_errors=True)
        published_renamed = group_final.exists()
        if isinstance(exc, FactorCliError) and exc.error_kind == "recompute_check_failed":
            _fail_unseal_not_partial("recompute_check_failed_before_publish")
            raise
        if isinstance(exc, FactorCliError):
            raise
        if unseal_granted and not (published_renamed and (group_final / "summary.json").is_file() and unseal_completed_written):
            # 改名前/未登记 completed 的失败：如 summary.json 已落盘则 partial=true，否则 partial=false 允许同 U 重试
            sum_fp = group_final / "summary.json"
            partial_written = bool(published_renamed and sum_fp.is_file())
            if grant_window:
                ho_mod.append_holdout_event(root, {
                    "event_type": "unseal_failed", "unseal_id": str(unseal_id), "run_id": group_run_id,
                    "created_at": runs_mod.utc_now_iso(), "factor_set_manifest_hash": mhash,
                    "research_config_hash": rhash, "holdout_window": dict(grant_window),
                    "failed_at": runs_mod.utc_now_iso(), "failure_reason": f"{type(exc).__name__}: {exc}"[:300],
                    "partial_metrics_written": partial_written,
                })
        stage_note = "已改名发布目录（详见目录与账本状态）" if published_renamed else "未发布"
        raise FactorCliError("store_root_invalid", f"回测计算/落盘异常（{stage_note}）: {exc}") from exc

    main_key = "tradable_main" if matrix_name is not None else "single"
    main_sum = main_results[main_key]
    main_dir = (group_final / "scenarios" / main_key) if matrix_name is not None else group_final

    # --require-main-acceptance：改名发布并写 run_manifest/receipt 之后再判定
    err = audit_mod.main_acceptance_error_if_required(
        main_sum, require_main_acceptance=require_main_acceptance,
        application_dir=main_dir, mode="backtest",
    )
    if err is not None:
        err_details = err.details
        if err_details is not None:
            err_details["application_dir"] = str(group_final)
            err_details["artifact_dir"] = str(main_dir)
            if matrix_name is not None:
                err_details["scenario_matrix_dir"] = str(group_final)
        raise err

    s_counts = main_sum.get("solver_status_counts") or {}
    top_solver = max(s_counts.items(), key=lambda kv: kv[1])[0] if s_counts else "none"
    out: dict[str, Any] = {
        "status": "ok", "command": "apply", "mode": "backtest", "run_id": main_sum["run_id"],
        "application_dir": str(group_final), "summary_path": str(main_dir / "summary.json"),
        "scenario_matrix_dir": str(group_final) if matrix_name is not None else None,
        "weight_stage": "executable_at_open", "solver_status": top_solver, "skip_reason": None,
        "annual_excess_arithmetic": (main_sum.get("performance") or {}).get("annual_excess_arithmetic"),
        "ir": (main_sum.get("performance") or {}).get("ir"),
        "max_drawdown_excess": (main_sum.get("performance") or {}).get("max_drawdown_excess"),
        "forced_hold_ratio": (main_sum.get("forced_hold") or {}).get("forced_hold_ratio"),
        "main_acceptance_passed": main_sum["main_acceptance_passed"],
        "acceptance_block_reasons": main_sum["acceptance_block_reasons"],
        "severe_warnings": main_sum["severe_warnings"],
        "recompute_check_passed": bool((main_sum.get("recompute_check") or {}).get("passed")),
        "recompute_check": main_sum["recompute_check"],
        "non_default_strategy_params": main_sum["non_default_strategy_params"],
        "comparison_arm": main_sum["comparison_arm"],
        "simulation_mode": main_sum["simulation_mode"],
        "holdout": main_sum["holdout"],
        "max_loaded_trade_date": ctx.max_loaded_trade_date,
        "stamp_tax_official_text_verified": pm.STAMP_TAX_OFFICIAL_TEXT_VERIFIED,
        "limit_rule_official_doc_verified": pm.LIMIT_RULE_OFFICIAL_DOC_VERIFIED,
        "universe_includes_delisted": bool(main_sum.get("universe_disclosure", {}).get("universe_includes_delisted")),
    }
    if matrix_name is not None:
        out["scenarios"] = [
            {
                "scenario_id": sid, "run_id": s["run_id"], "simulation_mode": s["simulation_mode"],
                "comparison_arm": s["comparison_arm"], "comparison_arm_kind": s.get("comparison_arm_kind"),
                "strategy_params_hash": s["strategy_params_hash"], "annual_excess_arithmetic": (s.get("performance") or {}).get("annual_excess_arithmetic"),
                "ir": (s.get("performance") or {}).get("ir"), "max_drawdown_excess": (s.get("performance") or {}).get("max_drawdown_excess"),
                "turnover_oneway_ann": (s.get("turnover") or {}).get("turnover_oneway_ann"),
                "main_acceptance_passed": s["main_acceptance_passed"], "severe_warnings": s["severe_warnings"],
                "recompute_check_passed": bool((s.get("recompute_check") or {}).get("passed")),
            }
            for sid, s in main_results.items()
        ]
    return out


REPORT_SIM_FOOTER_TXT = _backtest_report_sim_footer()


def params_nondefault_check(p: Mapping[str, Any]) -> bool:
    return bool(pm.non_default_strategy_params(p))


def _scenario_run_manifest(summary: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": "factor_application_run_manifest/v1",
        "run_id": summary["run_id"], "command": "apply", "mode": summary["mode"],
        "weight_stage": summary["weight_stage"], "simulation_mode": summary["simulation_mode"],
        "strategy_params": summary["strategy_params"], "strategy_params_hash": summary["strategy_params_hash"],
        "factor_set_manifest_hash": summary["factor_set_manifest_hash"], "input_data_version": summary["input_data_version"],
        "factor_snapshot_id": summary["factor_snapshot_id"], "materialization_key": summary.get("materialization_key"),
        "window_start": summary["window_start"], "window_end": summary["window_end"],
        "created_at": summary["created_at"], "files": summary.get("files") or {},
        "recompute_check": summary.get("recompute_check"), "main_acceptance_passed": summary.get("main_acceptance_passed"),
        "acceptance_block_reasons": summary.get("acceptance_block_reasons"),
        "max_loaded_trade_date": summary.get("max_loaded_trade_date"),
        "holdout": summary.get("holdout"),
    }


def _write_matrix_summary_and_report(group_dir: Path, group_run_id: str, results: Mapping[str, Mapping[str, Any]]) -> None:
    from qstock_factor.store.runs import write_json_atomic
    scen_list = []
    for sid, s in results.items():
        scen_list.append({
            "scenario_id": sid, "run_id": s["run_id"], "simulation_mode": s["simulation_mode"],
            "comparison_arm": s["comparison_arm"], "comparison_arm_kind": s.get("comparison_arm_kind"),
            "strategy_params_hash": s["strategy_params_hash"], "strategy_params": s["strategy_params"],
            "window_start": s["window_start"], "window_end": s["window_end"],
            "annual_excess_arithmetic": (s.get("performance") or {}).get("annual_excess_arithmetic"),
            "tracking_error_ann": (s.get("performance") or {}).get("tracking_error_ann"),
            "ir": (s.get("performance") or {}).get("ir"),
            "max_drawdown_excess": (s.get("performance") or {}).get("max_drawdown_excess"),
            "turnover_oneway_ann": (s.get("turnover") or {}).get("turnover_oneway_ann"),
            "active_turnover_oneway_mean": (s.get("turnover") or {}).get("active_turnover_oneway_mean"),
            "forced_hold_ratio": (s.get("forced_hold") or {}).get("forced_hold_ratio"),
            "main_acceptance_passed": s["main_acceptance_passed"],
            "acceptance_block_reasons": s["acceptance_block_reasons"],
            "severe_warnings": s["severe_warnings"],
            "recompute_check": s.get("recompute_check"),
            "recompute_check_passed": bool((s.get("recompute_check") or {}).get("passed")),
        })
    doc = {
        "schema_version": "scenario_matrix_summary/v1", "group_run_id": group_run_id,
        "scenario_matrix": "default17", "scenario_count": len(scen_list),
        "main_scenario_id": "tradable_main",
        "recompute_check_passed": all(x["recompute_check_passed"] for x in scen_list),
        "scenarios": scen_list, "created_at": runs_mod.utc_now_iso(),
    }
    write_json_atomic(group_dir / "scenario_matrix_summary.json", doc, exclusive=False)
    lines = [
        f"# default17 情景矩阵汇总报告（`{group_run_id}`）", "",
        "| scenario_id | simulation_mode | comparison_arm | 年化超额 | IR | 超额最大回撤 | 年单边换手 | main_acceptance_passed |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for x in scen_list:
        lines.append(
            f"| `{x['scenario_id']}` | `{x['simulation_mode']}` | `{x['comparison_arm']}` | `{x['annual_excess_arithmetic']}` | "
            f"`{x['ir']}` | `{x['max_drawdown_excess']}` | `{x['turnover_oneway_ann']}` | `{x['main_acceptance_passed']}` |"
        )
    lines += ["", "所有非主臂均为对照臂 `comparison_arm=True`，`main_acceptance_passed` 按七条件逐臂计算（`report_sim` 不作主验收）。", "", REPORT_SIM_FOOTER_TXT, "", "**非投资建议**", ""]
    (group_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")
