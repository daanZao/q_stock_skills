"""T9 独立回测审计：`recompute_check` 四项核验与 `--require-main-acceptance` 错误构造（Spec 03 §5.7.4 / §5.8.3）。

本模块只从磁盘 Parquet/JSON 读取并按独立公式（含 `Decimal` 账本抽样）复核，不信任引擎内存状态。
"""
from __future__ import annotations

import json
import math
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from qstock_factor.errors import FactorCliError
from qstock_factor.store.runs import sha256_file

TOL_METRICS = 1e-10
TOL_LEDGER = Decimal("1e-8")
TOL_PRICE = Decimal("1e-10")
TOL_CONSTRAINT = 1e-9


def main_acceptance_error_if_required(
    summary: dict[str, Any],
    *,
    require_main_acceptance: bool,
    application_dir: str | Path,
    mode: str = "backtest",
) -> FactorCliError | None:
    if not require_main_acceptance or bool(summary.get("main_acceptance_passed")):
        return None
    app_dir = Path(application_dir).resolve()
    rc_raw = summary.get("recompute_check")
    rc: dict[str, Any] = rc_raw if isinstance(rc_raw, dict) else {}
    exc = FactorCliError(
        "main_acceptance_not_met",
        f"回测已发布到 {app_dir}（审计 recompute_check 已通过），但 main_acceptance_passed=false："
        f"{summary.get('acceptance_block_reasons')}",
        run_id=summary.get("run_id") if isinstance(summary.get("run_id"), str) else None,
    )
    exc.details = {
        "mode": mode,
        "application_dir": str(app_dir),
        "artifact_dir": str(app_dir),
        "summary_path": str(app_dir / "summary.json"),
        "main_acceptance_passed": False,
        "acceptance_block_reasons": list(summary.get("acceptance_block_reasons") or []),
        "recompute_check_passed": bool(rc.get("passed", True)),
        "severe_warnings": list(summary.get("severe_warnings") or []),
    }
    return exc


def _diff_or_none(a: Any, b: Any) -> float | None:
    if a is None or b is None:
        return 0.0 if a is b else math.inf
    return abs(float(a) - float(b))


def _check_metrics(application_dir: Path, summary: dict[str, Any]) -> dict[str, Any]:
    nav_df = pl.read_parquet(application_dir / "daily_nav.parquet").sort("trade_date")
    ev_df = pl.read_parquet(application_dir / "rebalance_events.parquet")
    rows = nav_df.to_dicts()
    base_indices = [i for i, r in enumerate(rows) if bool(r.get("is_evaluation_base_row"))]
    if not base_indices:
        return {"passed": False, "error": "daily_nav 缺少 is_evaluation_base_row 基期行"}
    bidx = base_indices[0]
    sub = rows[bidx:]
    if len(sub) < 2:
        return {"passed": False, "error": "评估窗口收益天数 < 1"}
    base_pv = float(sub[0]["portfolio_value_qfq_scale"])
    base_nav_p = float(sub[0]["nav_portfolio"])
    base_nav_b = float(sub[0]["nav_benchmark"])
    max_nav_norm_diff = max(
        abs(float(r["nav_portfolio"]) - float(r["portfolio_value_qfq_scale"]) / base_pv * base_nav_p)
        for r in sub
    )
    rp = [float(sub[i]["nav_portfolio"]) / float(sub[i - 1]["nav_portfolio"]) - 1.0 for i in range(1, len(sub))]
    rb = [float(sub[i]["nav_benchmark"]) / float(sub[i - 1]["nav_benchmark"]) - 1.0 for i in range(1, len(sub))]
    a = np.asarray([x - y for x, y in zip(rp, rb)], dtype=float)
    mean_a = float(np.mean(a))
    sd = float(np.std(a, ddof=1)) if a.size >= 2 else 0.0
    ann = mean_a * 252.0
    te = sd * math.sqrt(252.0)
    ir = (ann / te) if te > 1e-15 else None
    rel = [float(r["nav_portfolio"]) / float(r["nav_benchmark"]) / (base_nav_p / base_nav_b) for r in sub]
    peak = rel[0]
    max_dd = 0.0
    for v in rel:
        peak = max(peak, v)
        max_dd = max(max_dd, 1.0 - v / peak)

    perf = summary.get("performance") or {}
    diffs = {
        "annual_excess_arithmetic": _diff_or_none(ann, perf.get("annual_excess_arithmetic")),
        "tracking_error_ann": _diff_or_none(te, perf.get("tracking_error_ann")),
        "ir": _diff_or_none(ir, perf.get("ir")),
        "max_drawdown_excess": _diff_or_none(max_dd, perf.get("max_drawdown_excess")),
        "nav_portfolio_normalization": max_nav_norm_diff,
    }
    base_date = str(sub[0]["trade_date"])[:10]
    ev_rows = [r for r in ev_df.to_dicts() if str(r["trade_date"])[:10] > base_date]
    ev_rows.sort(key=lambda r: str(r["trade_date"]))
    to_vals = [float(r.get("turnover_oneway") or 0.0) for r in ev_rows]
    to_mean = (sum(to_vals) / len(to_vals)) if to_vals else None
    t_sum = summary.get("turnover") or {}
    to_diff = _diff_or_none(to_mean, t_sum.get("turnover_oneway_mean_over_rebalance_days"))
    to_ann_diff = _diff_or_none((to_mean * 126.0) if to_mean is not None else None, t_sum.get("turnover_oneway_ann"))
    diffs["turnover_oneway_mean"] = to_diff
    diffs["turnover_oneway_ann"] = to_ann_diff
    numeric_diffs = [v for v in diffs.values() if v is not None]
    max_diff = max(numeric_diffs) if numeric_diffs else 0.0
    passed = max_diff < TOL_METRICS and all(v is not None and math.isfinite(v) for v in numeric_diffs)
    return {"passed": bool(passed), "max_abs_diff": max_diff, "diffs": diffs, "n_eval_returns": int(a.size), "n_eval_rebalance": len(ev_rows)}


def _select_sample_days(ev_rows: list[dict[str, Any]]) -> list[str]:
    """样本日选择：强制保留每类已发生场景至少 1 天（松弛/退市强平/锁定顺延）+ 首末调仓日，再均匀补足至 8 天。"""
    all_dates = sorted({str(r["trade_date"])[:10] for r in ev_rows})
    if len(all_dates) <= 8:
        return all_dates
    by_day: dict[str, list[dict[str, Any]]] = {}
    for r in sorted(ev_rows, key=lambda x: str(x["trade_date"])):
        by_day.setdefault(str(r["trade_date"])[:10], []).append(r)
    groups: list[list[str]] = [[], [], []]
    for dt in all_dates:
        rows = by_day.get(dt, [])
        if any(r.get("solver_status") == "optimal_relaxed" for r in rows):
            groups[0].append(dt)
        if any(bool(r.get("forced_exit_deferred")) or int(r.get("n_force_exit_planned") or 0) > 0 for r in rows):
            groups[1].append(dt)
        if any(r.get("skip_reason") is not None or int(r.get("n_held_sell_locked") or 0) > 0 for r in rows):
            groups[2].append(dt)
    must: list[str] = []
    for g in groups:
        for d in g:
            if d not in must:
                must.append(d)
                break
    for d in (all_dates[0], all_dates[-1]):
        if d not in must:
            must.append(d)
    spread = np.linspace(0, len(all_dates) - 1, num=min(8, len(all_dates))).round().astype(int).tolist()
    for i in spread:
        d = all_dates[i]
        if d not in must and len(must) < 8:
            must.append(d)
    return sorted(must[:8])


def _check_decimal_ledger(application_dir: Path) -> dict[str, Any]:
    nav_rows = pl.read_parquet(application_dir / "daily_nav.parquet").sort("trade_date").to_dicts()
    ev_rows = pl.read_parquet(application_dir / "rebalance_events.parquet").to_dicts()
    tr_df = pl.read_parquet(application_dir / "trades_daily.parquet")
    pos_df = pl.read_parquet(application_dir / "positions_daily.parquet")
    wo_df = pl.read_parquet(application_dir / "delisted_writeoff_events.parquet")

    tr_by_day: dict[str, list[dict[str, Any]]] = {}
    for r in tr_df.to_dicts():
        tr_by_day.setdefault(str(r["trade_date"])[:10], []).append(r)
    wo_by_day: dict[str, list[dict[str, Any]]] = {}
    for r in wo_df.to_dicts():
        wo_by_day.setdefault(str(r["event_date"])[:10], []).append(r)
    pos_by_day: dict[str, dict[str, Decimal]] = {}
    for r in pos_df.to_dicts():
        pos_by_day.setdefault(str(r["trade_date"])[:10], {})[str(r["stock_code"])] = Decimal(str(r["qty_qfq_units"]))
    ev_by_day: dict[str, list[dict[str, Any]]] = {}
    for r in ev_rows:
        ev_by_day.setdefault(str(r["trade_date"])[:10], []).append(r)

    sampled = _select_sample_days(ev_rows)
    nav_dates = [str(r["trade_date"])[:10] for r in nav_rows]
    nav_by_day = {str(r["trade_date"])[:10]: r for r in nav_rows}
    max_cash_res = Decimal(0)
    max_share_res = Decimal(0)
    max_fee_res = Decimal(0)
    max_slip_res = Decimal(0)
    max_price_res = Decimal(0)
    days_checked = list(sampled) if sampled else (nav_dates[1:2] or nav_dates)

    # 全部退市核销事件核对核销经济学（不依赖抽样日期）
    max_wo_econ_res = Decimal(0)
    for w in wo_df.to_dicts():
        vl_w = Decimal(str(w["v_last"]))
        rr_w = Decimal(str(w["recovery_rate"]))
        cr_w = Decimal(str(w["cash_recovered"]))
        loss_w = Decimal(str(w["delisted_writeoff_loss"]))
        if rr_w < 0:
            return {"passed": False, "error": f"recovery_rate 为负: {w}"}
        max_wo_econ_res = max(max_wo_econ_res, abs(cr_w - rr_w * vl_w), abs(loss_w - (vl_w - cr_w)))

    for dt in days_checked:
        nrow = nav_by_day[dt]
        i_nav = nav_dates.index(dt)
        prev_dt = nav_dates[i_nav - 1] if i_nav > 0 else None
        exp_qty: dict[str, Decimal] = dict(pos_by_day.get(prev_dt, {})) if prev_dt else {}
        for w in wo_by_day.get(dt, []):
            c = str(w["stock_code"])
            exp_qty[c] = exp_qty.get(c, Decimal(0)) - Decimal(str(w["qty_before"]))

        ev_list = ev_by_day.get(dt, [])
        erow = ev_list[0] if ev_list else None
        cash_sum_flow = Decimal(0)
        fee_sum = Decimal(0)
        slip_sum = Decimal(0)
        for t in tr_by_day.get(dt, []):
            c = str(t["stock_code"])
            q = Decimal(str(t["qty_qfq_units"]))
            p_open = Decimal(str(t["price_open_ref"]))
            px = Decimal(str(t["price_exec"]))
            lim_up = Decimal(str(t["limit_up_qfq"]))
            lim_dn = Decimal(str(t["limit_down_qfq"]))
            s_b = Decimal(str(erow["slippage_buy_rate"])) if erow is not None else Decimal(0)
            s_s = Decimal(str(erow["slippage_sell_rate"])) if erow is not None else Decimal(0)
            cb = Decimal(str(erow["commission_buy_rate"])) if erow is not None else Decimal(0)
            cs = Decimal(str(erow["commission_sell_rate"])) if erow is not None else Decimal(0)
            st = Decimal(str(erow["stamp_tax_sell_rate"])) if erow is not None else Decimal(0)
            if t["side"] == "buy":
                p_exp = min(p_open * (Decimal(1) + s_b), lim_up)
                comm_exp = q * px * cb
                tax_exp = Decimal(0)
                flow = -(q * px) - comm_exp - tax_exp
                exp_qty[c] = exp_qty.get(c, Decimal(0)) + q
            else:
                p_exp = max(p_open * (Decimal(1) - s_s), lim_dn)
                comm_exp = q * px * cs
                tax_exp = q * px * st
                flow = (q * px) - comm_exp - tax_exp
                exp_qty[c] = exp_qty.get(c, Decimal(0)) - q
            max_price_res = max(max_price_res, abs(px - p_exp))
            max_fee_res = max(
                max_fee_res,
                abs(Decimal(str(t["commission"])) - comm_exp),
                abs(Decimal(str(t["stamp_tax"])) - tax_exp),
                abs(Decimal(str(t["fee_total"])) - (comm_exp + tax_exp)),
            )
            max_slip_res = max(max_slip_res, abs(Decimal(str(t["slippage_cost"])) - q * abs(px - p_open)))
            fee_sum += comm_exp + tax_exp
            slip_sum += q * abs(px - p_open)
            cash_sum_flow += flow

        cash_expected = Decimal(str(nrow["cash_pre_open_qfq_scale"])) + cash_sum_flow
        max_cash_res = max(max_cash_res, abs(cash_expected - Decimal(str(nrow["cash_qfq_scale"]))))
        i_nav = nav_dates.index(dt)
        if i_nav > 0:
            prev_cash_close = Decimal(str(nav_rows[i_nav - 1]["cash_qfq_scale"]))
            wo_cash_today = sum((Decimal(str(w["cash_recovered"])) for w in wo_by_day.get(dt, [])), Decimal(0))
            expected_pre_open = prev_cash_close + wo_cash_today
            max_cash_res = max(max_cash_res, abs(expected_pre_open - Decimal(str(nrow["cash_pre_open_qfq_scale"]))))
        actual_pos = pos_by_day.get(dt, {})
        for c in set(exp_qty) | set(actual_pos):
            e_q = exp_qty.get(c, Decimal(0))
            a_q = actual_pos.get(c, Decimal(0))
            max_share_res = max(max_share_res, abs(e_q - a_q))

        if erow is not None:
            max_fee_res = max(max_fee_res, abs(fee_sum - Decimal(str(erow["fee_total"]))))
            max_slip_res = max(max_slip_res, abs(slip_sum - Decimal(str(erow["slippage_cost_total"]))))

    passed = (
        max_cash_res < TOL_LEDGER and max_share_res < TOL_LEDGER
        and max_fee_res < TOL_LEDGER and max_slip_res < TOL_LEDGER and max_price_res < TOL_PRICE and max_wo_econ_res < TOL_LEDGER
    )
    return {
        "passed": bool(passed),
        "sampled_days": days_checked,
        "max_cash_residual": float(max_cash_res),
        "max_share_residual": float(max_share_res),
        "max_fee_residual": float(max_fee_res),
        "max_slippage_residual": float(max_slip_res),
        "max_writeoff_economics_residual": float(max_wo_econ_res),
        "max_price_residual": float(max_price_res),
        "tolerance_ledger": "1e-8",
    }


def _check_optimal_constraints(application_dir: Path) -> dict[str, Any]:
    ev_rows = pl.read_parquet(application_dir / "rebalance_events.parquet").to_dicts()
    opt_dates = sorted({str(r["trade_date"])[:10] for r in ev_rows if r.get("solver_status") == "optimal" and r.get("skip_reason") is None})
    tw_df = pl.read_parquet(application_dir / "rebalance_target_weights.parquet")
    max_viol = 0.0
    checked = 0
    for dt in opt_dates:
        sub = tw_df.filter(pl.col("trade_date") == dt)
        w = sub["w_target_full"].to_numpy()
        w_prev = sub["w_prev_drift_open"].to_numpy()
        b_leg = sub["b_leg_weight"].to_numpy()
        s_leg = sub["s_leg_weight"].to_numpy()
        b_w = sub["b_weight"].to_numpy()
        di = float(sub["delta_ind"][0])
        ds = float(sub["delta_style"][0])
        viol = max(
            abs(float(np.sum(w)) - 1.0),
            float(np.max(np.abs(w - w_prev - (b_leg - s_leg)))),
            max(0.0, -float(np.min(w)), -float(np.min(b_leg)), -float(np.min(s_leg))),
        )
        can_buy = np.asarray(sub["can_buy"].to_list(), dtype=bool)
        can_sell = np.asarray(sub["can_sell"].to_list(), dtype=bool)
        if not np.all(can_buy):
            viol = max(viol, float(np.max(b_leg[~can_buy])))
        if not np.all(can_sell):
            viol = max(viol, float(np.max(s_leg[~can_sell])))
        inds = sub["industry_code"].to_list()
        for ind in set(inds):
            if ind == "UNKNOWN":
                continue  # 与 LP 一致：第 38 列 UNKNOWN 不纳入 38 行业带宽
            idx = [k for k, v in enumerate(inds) if v == ind]
            w_ind = float(np.sum(w[idx]))
            b_ind = float(np.sum(b_w[idx]))
            viol = max(viol, max(0.0, abs(w_ind - b_ind) - di * b_ind))
        for j in range(9):
            xj = sub[f"x_style_{j}"].to_numpy()
            d_exp = abs(float(np.sum(w * xj)) - float(np.sum(b_w * xj)))
            viol = max(viol, max(0.0, d_exp - ds))
        max_viol = max(max_viol, viol)
        checked += 1
    return {"passed": bool(max_viol < TOL_CONSTRAINT), "n_optimal_periods_checked": checked, "max_violation": max_viol, "tolerance": TOL_CONSTRAINT, "note": ("no_non_relaxed_optimal_rebalance_days" if checked == 0 else None)}


def _check_manifest_sha(application_dir: Path) -> dict[str, Any]:
    m_path = application_dir / "manifest.json"
    r_path = application_dir / "receipt.json"
    if not m_path.is_file() or not r_path.is_file():
        return {"passed": False, "error": "manifest.json 或 receipt.json 不存在"}
    m_doc = json.loads(m_path.read_text(encoding="utf-8"))
    r_doc = json.loads(r_path.read_text(encoding="utf-8"))
    m_files = m_doc.get("files") or {}
    r_files = r_doc.get("files") or {}
    m_shas = {k: (v.get("sha256") if isinstance(v, dict) else v) for k, v in m_files.items()}
    r_shas = {k: (v.get("sha256") if isinstance(v, dict) else v) for k, v in r_files.items()}
    errors: list[str] = []
    if m_shas != r_shas:
        errors.append("manifest.json 与 receipt.json 的 files SHA256 映射不一致")
    checked = 0
    for rel, sha in sorted(m_shas.items()):
        fp = application_dir / rel
        if not fp.is_file():
            errors.append(f"缺失文件 {rel}")
            continue
        actual = sha256_file(fp)
        if actual != sha:
            errors.append(f"SHA256 不匹配 {rel}")
        entry = m_files.get(rel)
        if isinstance(entry, dict) and rel.endswith(".parquet") and isinstance(entry.get("rows"), int):
            n_rows = int(pl.scan_parquet(str(fp)).select(pl.len()).collect().item())
            if n_rows != entry["rows"]:
                errors.append(f"行数不匹配 {rel}: {n_rows} != {entry['rows']}")
        checked += 1
    return {"passed": not errors, "n_files_checked": checked, "errors": errors[:10]}


def run_recompute_check(application_dir: str | Path, *, summary: dict[str, Any] | None = None) -> dict[str, Any]:
    """四项独立核验全部执行并汇总（单项失败不影响其他项独立报告）。"""
    d = Path(application_dir)
    summary_doc: dict[str, Any]
    if summary is not None:
        summary_doc = dict(summary)
    elif (d / "summary.json").is_file():
        summary_doc = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    else:
        summary_doc = {}

    def _run(fn: Any, *args: Any) -> dict[str, Any]:
        try:
            return fn(*args)
        except Exception as exc:  # noqa: BLE001 — 审计函数须把解析/篡改异常转成 passed=False 而非中断汇总
            return {"passed": False, "error": f"{type(exc).__name__}: {exc}"}

    checks = {
        "metrics_recompute": _run(_check_metrics, d, summary_doc),
        "decimal_ledger_sample": _run(_check_decimal_ledger, d),
        "optimal_constraints": _run(_check_optimal_constraints, d),
        "manifest_sha256": _run(_check_manifest_sha, d),
    }
    diffs = checks["metrics_recompute"].get("diffs") if isinstance(checks["metrics_recompute"], dict) else None
    return {
        "performed": True,
        "method": "independent_disk_parquet_decimal_fraction_audit_v1",
        "passed": all(bool(c.get("passed")) for c in checks.values()),
        "tolerance": TOL_METRICS,
        "max_abs_diff": (max((v for v in diffs.values() if v is not None and math.isfinite(v)), default=0.0) if isinstance(diffs, dict) else None),
        "checks": checks,
    }
