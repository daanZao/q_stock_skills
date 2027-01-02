"""T9 `audit.recompute_check` 四项独立核验与拒发布门禁测试（纯离线零 PG）。"""
from __future__ import annotations

import math
from pathlib import Path

import polars as pl
import pytest

from qstock_factor.apply import audit
from qstock_factor.errors import FactorCliError
from qstock_factor.store.runs import sha256_file, write_json_atomic


def _build_clean_app(d: Path, *, tamper_kind: str | None = None) -> dict:
    d.mkdir(parents=True, exist_ok=True)
    dates = [f"2021-01-{day:02d}" for day in range(4, 16) if day not in (9, 10)]
    codes = ["600001", "600002", "600003"]
    ind_map = {"600001": "240000", "600002": "240000", "600003": "370000"}
    xs = {"600001": [0.2, -0.1, 0.0], "600002": [-0.1, 0.2, 0.1], "600003": [0.0, 0.0, -0.2]}
    nav_p, nav_b = [1.0], [1.0]
    daily_rows = []
    pos_by_day = []
    qty = {"600001": 0.0, "600002": 0.0, "600003": 0.0}
    trade_rows = []
    reb_ev_rows = []
    tw_rows = []
    writeoff_rows = []
    cash = 1_000_000.0
    for i, dt in enumerate(dates):
        is_rb = (i == 2) or (i == 5)
        ev = None
        trades_today: list[dict] = []
        writeoff_today = []
        if i == 4:
            # 非调仓日发生退市核销：qty 清零、现金回流、不合成买入
            wq = 50.0
            v_last = 5000.0
            qty["600003"] -= wq
            cash += 0.0
            wrow = {
                "stock_code": "600003", "delist_date": dt, "event_date": dt,
                "qty_before": wq, "v_last": v_last, "recovery_rate": 0.0,
                "cash_recovered": 0.0, "delisted_writeoff_loss": v_last,
            }
            writeoff_today.append(wrow)
            writeoff_rows.append(wrow)
        cash_pre = cash
        if is_rb:
            st_status = "optimal_relaxed" if i == 5 else "optimal"
            b_w = {"600001": 0.4, "600002": 0.3, "600003": 0.3}
            w_t = {"600001": 0.4, "600002": 0.3, "600003": 0.3} if st_status == "optimal_relaxed" else {"600001": 0.35, "600002": 0.35, "600003": 0.30}
            b_open_px = 10.0
            sl_b, sl_s, cb, cs, stamp = 0.001, 0.001, 0.0003, 0.0003, 0.001
            p_ref = b_open_px
            p_buy = min(p_ref * (1 + sl_b), 11.0)
            p_sell = max(p_ref * (1 - sl_s), 9.0)
            v_pre = cash_pre + sum(qty[c] * p_ref for c in codes)
            new_q = {c: (v_pre * w_t[c]) / p_ref for c in codes}
            if st_status == "optimal":
                # 微调一点点制造真实买卖腿
                new_q["600001"] += 10.0
                new_q["600002"] -= 10.0
            for c in codes:
                dq = new_q[c] - qty[c]
                if abs(dq) < 1e-12:
                    continue
                side = "buy" if dq > 0 else "sell"
                q_fill = abs(dq)
                px = p_buy if side == "buy" else p_sell
                comm = q_fill * px * (cb if side == "buy" else cs)
                tax = q_fill * px * stamp if side == "sell" else 0.0
                sl_cost = q_fill * abs(px - p_ref)
                cash += (-q_fill * px - comm - tax) if side == "buy" else (q_fill * px - comm - tax)
                qty[c] = new_q[c]
                trades_today.append({
                    "trade_date": dt, "signal_date": dates[i - 1], "stock_code": c, "side": side,
                    "qty_qfq_units": q_fill, "price_open_ref": p_ref, "price_exec": px,
                    "limit_up_qfq": 11.0, "limit_down_qfq": 9.0,
                    "commission": comm, "stamp_tax": tax, "fee_total": comm + tax,
                    "slippage_cost": sl_cost, "notional_open_ref": q_fill * p_ref,
                })
            trade_rows.extend(trades_today)
            to1 = sum(abs(t["qty_qfq_units"] * p_ref) for t in trades_today) / (2.0 * v_pre)
            n_locked = 1 if i == 5 else 0
            ev = {
                "trade_date": dt, "signal_date": dates[i - 1], "solver_status": st_status,
                "skip_reason": None, "base_infeasible_flag": st_status != "optimal",
                "turnover_oneway": to1, "turnover_twoleg_sum": 2 * to1,
                "fee_total": sum(t["fee_total"] for t in trades_today),
                "slippage_cost_total": sum(t["slippage_cost"] for t in trades_today),
                "v_pre_open": v_pre, "n_held_sell_locked": n_locked,
                "n_force_exit_planned": 0, "forced_exit_deferred": False,
                "slippage_buy_rate": sl_b, "slippage_sell_rate": sl_s,
                "commission_buy_rate": cb, "commission_sell_rate": cs, "stamp_tax_sell_rate": stamp,
                "benchmark_weight_mode": "index_weight_drift", "benchmark_unavailable_flag": False,
                "signal_unavailable_flag": False,
            }
            reb_ev_rows.append(ev)
            for c in codes:
                tw_rows.append({
                    "trade_date": dt, "signal_date": dates[i - 1], "stock_code": c, "industry_code": ind_map[c],
                    "w_target_full": w_t[c], "w_lp_var": w_t[c], "w_fixed": 0.0,
                    "w_prev_drift_open": (w_t[c] if st_status == "optimal_relaxed" else (0.4 if c == "600001" else 0.3)),
                    "b_leg_weight": max(0.0, w_t[c] - (w_t[c] if st_status == "optimal_relaxed" else (0.4 if c == "600001" else 0.3))),
                    "s_leg_weight": max(0.0, (w_t[c] if st_status == "optimal_relaxed" else (0.4 if c == "600001" else 0.3)) - w_t[c]),
                    "b_weight": b_w[c], "delta_ind": 0.5, "delta_style": 0.5,
                    "can_buy": True, "can_sell": True, "limit_up_qfq": 11.0, "limit_down_qfq": 9.0,
                    "x_style_0": xs[c][0], "x_style_1": xs[c][1], "x_style_2": xs[c][2],
                    "x_style_3": 0.0, "x_style_4": 0.0, "x_style_5": 0.0, "x_style_6": 0.0, "x_style_7": 0.0, "x_style_8": 0.0,
                })
        mv = sum(qty[c] * 10.0 for c in codes)
        pos_val = cash + mv
        nv_p = pos_val / 1_000_000.0
        nav_p.append(nv_p)
        nav_b.append(nav_b[-1] * (1.0 + (0.004 if i % 2 else -0.002)))
        daily_rows.append({
            "trade_date": dt, "nav_portfolio": 1.0,
            "nav_benchmark": nav_b[-1] / nav_b[1] if i >= 1 else 1.0,
            "nav_portfolio_no_writeoff_sensitivity": nv_p,
            "portfolio_value_qfq_scale": pos_val, "cash_qfq_scale": cash,
            "cash_pre_open_qfq_scale": cash_pre, "position_market_value_close_qfq_scale": mv,
            "position_count": sum(1 for c in codes if qty[c] > 1e-9), "excess_return_daily": None,
            "is_evaluation_base_row": False,
        })
        pos_by_day.append([
            {"trade_date": dt, "stock_code": c, "qty_qfq_units": qty[c], "close_price_qfq": 10.0,
             "market_value_close_qfq": qty[c] * 10.0, "weight_close": qty[c] * 10.0 / pos_val}
            for c in codes if qty[c] > 1e-9
        ])

    # 让前两个交易日作为预热/基期前段，基期行取 i=1（nav 归一到 i=1）
    for i in range(1, len(daily_rows)):
        base_pv = daily_rows[1]["portfolio_value_qfq_scale"]
        daily_rows[i]["nav_portfolio"] = daily_rows[i]["portfolio_value_qfq_scale"] / base_pv
        daily_rows[1]["nav_benchmark"] = 1.0
    # 简化：nav_benchmark 列统一相对 i=1 归一
    raw_b = []
    cur_b = 1.0
    for i, dt in enumerate(dates):
        if i >= 2:
            cur_b *= (1.0 + (0.004 if i % 2 else -0.002))
        raw_b.append(cur_b)
    b_ref = raw_b[1]
    for i in range(len(daily_rows)):
        daily_rows[i]["nav_benchmark"] = raw_b[i] / b_ref
        if i > 1:
            rp = daily_rows[i]["nav_portfolio"] / daily_rows[i - 1]["nav_portfolio"] - 1.0
            rb = daily_rows[i]["nav_benchmark"] / daily_rows[i - 1]["nav_benchmark"] - 1.0
            daily_rows[i]["excess_return_daily"] = rp - rb
        else:
            daily_rows[i]["excess_return_daily"] = None
            daily_rows[i]["is_evaluation_base_row"] = (i == 1)

    fr = _frames_from_rows(dates, daily_rows, trade_rows, reb_ev_rows, tw_rows, writeoff_rows, pos_by_day)
    for rel, df in fr.items():
        df.write_parquet(d / rel, compression="snappy")

    perf = _expected_perf_from_rows(daily_rows)
    to_vals = [r["turnover_oneway"] for r in reb_ev_rows]
    summary = {
        "schema_version": "factor_application_summary/v1", "run_id": "run_test_1", "command_mode": "backtest",
        "weight_stage": "executable_at_open", "performance": perf,
        "turnover": {
            "turnover_oneway_mean_over_rebalance_days": sum(to_vals) / len(to_vals),
            "turnover_oneway_ann": (sum(to_vals) / len(to_vals)) * 126.0,
        },
        "holdout": {"holdout_metrics_included": False},
    }
    write_json_atomic(d / "summary.json", summary)
    files_map = {}
    for rel in sorted(list(fr.keys()) + ["summary.json"]):
        p = d / rel
        entry: dict = {"sha256": sha256_file(p)}
        if rel.endswith(".parquet"):
            entry["rows"] = fr[rel].height
        files_map[rel] = entry
    manifest = {"schema_version": "factor_application_manifest/v1", "run_id": "run_test_1", "files": files_map}
    write_json_atomic(d / "manifest.json", manifest)
    write_json_atomic(d / "receipt.json", {"run_id": "run_test_1", "files": files_map})

    if tamper_kind == "nav_row":
        df = pl.read_parquet(d / "daily_nav.parquet").with_columns(
            pl.when(pl.arange(0, pl.len()) == 4).then(pl.col("portfolio_value_qfq_scale") * 1.5).otherwise(pl.col("portfolio_value_qfq_scale")).alias("portfolio_value_qfq_scale")
        )
        df.write_parquet(d / "daily_nav.parquet", compression="snappy")
    elif tamper_kind == "fee":
        df = pl.read_parquet(d / "trades_daily.parquet").with_columns((pl.col("fee_total") + 0.5).alias("fee_total"))
        df.write_parquet(d / "trades_daily.parquet", compression="snappy")
    elif tamper_kind == "optimal_constraint":
        tw = pl.read_parquet(d / "rebalance_target_weights.parquet")
        # 找到第一个 optimal 日的 600001，给它的 w_target_full 加 0.2（同时保持 b/s 不变，破坏权重与身份/行业带）
        first_opt_date = next(r["trade_date"] for r in reb_ev_rows if r["solver_status"] == "optimal")
        tw = tw.with_columns(
            pl.when((pl.col("trade_date") == first_opt_date) & (pl.col("stock_code") == "600001"))
            .then(pl.col("w_target_full") + 0.2)
            .otherwise(pl.col("w_target_full")).alias("w_target_full")
        )
        tw.write_parquet(d / "rebalance_target_weights.parquet", compression="snappy")
    elif tamper_kind == "manifest_sha":
        import json
        doc = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        doc["files"]["daily_nav.parquet"]["sha256"] = "sha256:" + "0" * 64
        write_json_atomic(d / "manifest.json", doc)
    return summary


def _frames_from_rows(dates, daily_rows, trade_rows, reb_ev_rows, tw_rows, writeoff_rows, pos_by_day):
    pos_rows = [r for day in pos_by_day for r in day]
    return {
        "daily_nav.parquet": pl.DataFrame(daily_rows),
        "trades_daily.parquet": pl.DataFrame(trade_rows) if trade_rows else pl.DataFrame(schema={"trade_date": pl.String}),
        "rebalance_events.parquet": pl.DataFrame(reb_ev_rows),
        "rebalance_target_weights.parquet": pl.DataFrame(tw_rows),
        "positions_daily.parquet": pl.DataFrame(pos_rows),
        "delisted_writeoff_events.parquet": pl.DataFrame(writeoff_rows) if writeoff_rows else pl.DataFrame(schema={"event_date": pl.String}),
    }


def _expected_perf_from_rows(rows):
    # 评估行从 i=1 基期开始
    sub = rows[1:]
    rp = [sub[i]["nav_portfolio"] / sub[i - 1]["nav_portfolio"] - 1.0 for i in range(1, len(sub))]
    rb = [sub[i]["nav_benchmark"] / sub[i - 1]["nav_benchmark"] - 1.0 for i in range(1, len(sub))]
    a = [x - y for x, y in zip(rp, rb)]
    mean_a = sum(a) / len(a)
    sd = math.sqrt(sum((x - mean_a) ** 2 for x in a) / (len(a) - 1))
    rel = [r["nav_portfolio"] / r["nav_benchmark"] for r in sub]
    peak = rel[0]
    max_dd = 0.0
    for v in rel:
        peak = max(peak, v)
        max_dd = max(max_dd, 1.0 - v / peak)
    return {
        "annual_excess_arithmetic": mean_a * 252.0,
        "tracking_error_ann": sd * math.sqrt(252.0),
        "ir": (mean_a * 252.0) / (sd * math.sqrt(252.0)) if sd > 1e-15 else None,
        "max_drawdown_excess": max_dd,
    }


def test_clean_artifacts_pass_all_four_checks(tmp_path: Path) -> None:
    d = tmp_path / "app"
    _build_clean_app(d)
    res = audit.run_recompute_check(d)
    assert res["passed"] is True, res
    assert set(res["checks"]) == {"metrics_recompute", "decimal_ledger_sample", "optimal_constraints", "manifest_sha256"}
    for name, sub in res["checks"].items():
        assert sub["passed"] is True, f"{name}: {sub}"
    assert len(res["checks"]["decimal_ledger_sample"]["sampled_days"]) >= 2


@pytest.mark.parametrize(
    "tamper_kind,expected_subcheck",
    [
        ("nav_row", "metrics_recompute"),
        ("fee", "decimal_ledger_sample"),
        ("optimal_constraint", "optimal_constraints"),
        ("manifest_sha", "manifest_sha256"),
    ],
)
def test_each_tamper_fails_its_targeted_check(tmp_path: Path, tamper_kind: str, expected_subcheck: str) -> None:
    d = tmp_path / f"app_{tamper_kind}"
    _build_clean_app(d, tamper_kind=tamper_kind)
    res = audit.run_recompute_check(d)
    assert res["passed"] is False
    assert res["checks"][expected_subcheck]["passed"] is False, f"{tamper_kind}: {res}"


def test_require_main_acceptance_error_carries_published_details(tmp_path: Path) -> None:
    app_dir = tmp_path / "applications" / "run_x"
    app_dir.mkdir(parents=True)
    (app_dir / "summary.json").write_text("{}", encoding="utf-8")
    summary = {
        "main_acceptance_passed": False,
        "recompute_check": {"passed": True},
        "acceptance_block_reasons": ["universe_missing_delisted_inputs"],
    }
    assert audit.main_acceptance_error_if_required(summary, require_main_acceptance=False, application_dir=app_dir) is None
    err = audit.main_acceptance_error_if_required(summary, require_main_acceptance=True, application_dir=app_dir)
    assert isinstance(err, FactorCliError) and err.error_kind == "main_acceptance_not_met" and err.exit_code == 1
    det = getattr(err, "details", None)
    assert det and det["main_acceptance_passed"] is False and det["recompute_check_passed"] is True
    assert Path(det["application_dir"]).is_dir() and (Path(det["application_dir"]) / "summary.json").is_file()
