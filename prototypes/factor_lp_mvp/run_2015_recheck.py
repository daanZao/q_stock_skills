"""THROWAWAY PROTOTYPE (#407): cross-year replication runner (default 2015 full year).

Purpose: verify whether small-lambda preference (lambda_opt ~ 0.2%-0.3% from 2014 HITL feedback)
and other #407 behavioral findings hold in another non-Holdout year inside dev_repro.
2015 is INSIDE report's original backtest window and inside dev_repro: cross-year robustness
replication, NOT sealed Holdout. Zero upstream, zero PG, immutable new run/app dirs.
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import polars as pl

from .engine_lp import compute_b_tracking_diagnostic, mcap_circ_from_daily, run_scenario
from .panel import InputPanel
from .report_lp import esc, html_table, md_table, num, pct, svg_line_chart
from .selfcheck_lp import run_all_selfchecks
from .signals import compute_alpha_signals
from .store import canonical_hash, sha256_file
from .styles_proxy import build_4style_z


def make_recheck_scenarios() -> list[dict]:
    scens = []
    # Full decoupled main grid (16): same lambda grid as main run for apples-to-apples cross-year comparison
    for sim in ("report_sim", "tradable_sim"):
        for band_mode, di, ds in (("strict", 0.0, 0.0), ("body", 0.05, 0.1)):
            for lam in (0.0, 0.003, 0.005, 0.01):
                bp = int(round(lam * 10000))
                scens.append({
                    "scenario_id": f"recheck_{sim}_{band_mode}_lam{bp}bp",
                    "sim": sim, "band_mode": band_mode, "delta_ind": di, "delta_style": ds,
                    "lam_opt": lam, "c_buy": 0.001, "c_sell": 0.002, "c_exec_roundtrip_ref": 0.003,
                    "cost_mode": "decoupled", "arm": "bounds", "slippage_assumption": 0.0,
                })
    # Small-lambda fine points (6): lambda in {0.001, 0.002, 0.004} on body band -> full small-lambda curve
    for sim in ("report_sim", "tradable_sim"):
        for lam in (0.001, 0.002, 0.004):
            bp = int(round(lam * 10000))
            scens.append({
                "scenario_id": f"recheck_smalllam_{sim}_body_lam{bp}bp",
                "sim": sim, "band_mode": "body", "delta_ind": 0.05, "delta_style": 0.1,
                "lam_opt": lam, "c_buy": 0.001, "c_sell": 0.002, "c_exec_roundtrip_ref": 0.003,
                "cost_mode": "decoupled", "arm": "bounds", "slippage_assumption": 0.0,
            })
    # Relax arm matched at lambda_opt = 0.003 (chosen small-lambda preferred value) vs hold-prev bounds lam30bp
    scens.append({
        "scenario_id": "recheck_arm_relax_tradable_body_lam30bp_decoupled",
        "sim": "tradable_sim", "band_mode": "body", "delta_ind": 0.05, "delta_style": 0.1,
        "lam_opt": 0.003, "c_buy": 0.001, "c_sell": 0.002, "c_exec_roundtrip_ref": 0.003,
        "cost_mode": "decoupled", "arm": "relax", "slippage_assumption": 0.0,
    })
    assert len(scens) == 23
    return scens


def main() -> None:
    ap = argparse.ArgumentParser(description="THROWAWAY #407 cross-year LP prototype recheck")
    ap.add_argument("--input-snapshot", required=True)
    ap.add_argument("--store-dir", required=True)
    ap.add_argument("--sample-start", default="20150101")
    ap.add_argument("--sample-end", default="20151231")
    ap.add_argument("--prior-app-dir", required=True, help="Main 2014 run application dir")
    ap.add_argument("--prior-smalllam-app-dir", required=True, help="2014 small-lambda supplementary app dir")
    ap.add_argument("--min-exposure-n", type=int, default=250)
    ap.add_argument("--min-signal-n", type=int, default=250)
    args = ap.parse_args()

    t0 = time.perf_counter()
    input_dir = Path(args.input_snapshot).resolve()
    store_dir = Path(args.store_dir).resolve()
    repo_root = Path(__file__).resolve().parents[2]
    assert store_dir != repo_root and not str(store_dir).startswith(str(repo_root) + "/")

    now = datetime.now(timezone.utc)
    is_sens = (args.min_exposure_n != 250 or args.min_signal_n != 250)
    tag = f"{args.sample_start[:4]}" + (f"sens{args.min_exposure_n}" if is_sens else "strict")
    run_id = now.strftime("%Y%m%dT%H%M%S") + f"{now.microsecond // 1000:03d}Z-lp407-{tag}recheck"
    run_dir = store_dir / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    tmp_app = store_dir / "applications" / f".tmp-{run_id}"
    tmp_app.mkdir(parents=True, exist_ok=False)

    selfcheck = run_all_selfchecks()
    panel = InputPanel(input_dir, verify_hashes=True)
    assert panel.dates[-1] <= "20170428" and panel.dates[-1] < "20220104"
    s0 = next(i for i, d in enumerate(panel.dates) if d >= args.sample_start)
    s1 = max(i for i, d in enumerate(panel.dates) if d <= args.sample_end)
    sample_label = f"{panel.dates[s0]}–{panel.dates[s1]}"

    scens = make_recheck_scenarios()
    run_manifest = {
        "schema_version": "prototype_lp_run_manifest/v1",
        "issue": 407, "prototype": True, "throwaway": True,
        "run_id": run_id, "created_at_utc": now.isoformat(),
        "purpose": f"用户要求的 {args.sample_start[:4]} 全年跨年稳健性复验（dev_repro 内，非 Holdout）" + (" [信号截面门禁敏感性对照臂，非正式 #405 规则]" if is_sens else " [严格 #405 min_cross_section_n=250 门禁主复验]"),
        "cross_section_thresholds": {"min_exposure_cross_section_n": args.min_exposure_n, "min_signal_cross_section_n": args.min_signal_n},
        "prior_2014_run_ref": str(Path(args.prior_app_dir).resolve()),
        "input_snapshot_dir": str(input_dir),
        "input_snapshot_id": panel.manifest["input_snapshot_id"],
        "input_data_version": panel.manifest["input_data_version"],
        "input_max_trade_date": panel.dates[-1],
        "upstream_requests_made": 0, "pg_connections_opened": 0, "pg_rows_written": 0,
        "holdout_boundary_assertion": "all inputs < 20220104; sample inside dev_repro",
        "sample_window": {"start_date": panel.dates[s0], "end_date": panel.dates[s1], "anchor_date": "2012-01-04", "phase_rule": "(idx(t)-idx(anchor))%2==0", "execution_lag_open_bars": 1, "holding_bars": 2},
        "risk_model_version": "prototype_local_4style_eqz_v1",
        "benchmark_weight_mode": "prototype_midcap_500_proxy",
        "scenarios_planned": scens,
        "selfcheck_results": selfcheck,
    }
    run_manifest["run_manifest_payload_sha256"] = canonical_hash(run_manifest)
    (run_dir / "run_manifest.json").write_text(json.dumps(run_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    t_pre0 = time.perf_counter()
    styles_z, style_meta = build_4style_z(panel)
    mcap = mcap_circ_from_daily(panel)
    sig = compute_alpha_signals(panel, styles_z, s0, s1 - 1,
                                min_exposure_cross_section_n=args.min_exposure_n,
                                min_signal_cross_section_n=args.min_signal_n)
    alpha_pred = sig["alpha_pred"]
    b_track = compute_b_tracking_diagnostic(panel, styles_z, mcap, s0, s1)
    pre_sec = time.perf_counter() - t_pre0

    results_by_id = {}
    summaries = []
    all_d, all_r, all_inf, all_rel = [], [], [], []
    b_cache: dict[int, dict] = {}
    for i, sc in enumerate(scens, 1):
        out = run_scenario(panel, styles_z, alpha_pred, mcap, sc, s0, s1, shared_b_cache=b_cache)
        results_by_id[sc["scenario_id"]] = out
        summaries.append(out["summary"])
        for r in out["daily_rows"]:
            all_d.append({"scenario_id": sc["scenario_id"], **r})
        all_r.extend(out["rebalance_records"])
        all_inf.extend(out["infeasible_events"])
        all_rel.extend(out["relax_events"])
        s = out["summary"]
        print(f"[{i:02d}/{len(scens)}] {sc['scenario_id']} ann_ex_geom={s['ann_excess_geom']:.3f} "
              f"TO_on_x126={s['ann_turnover_oneway_x126']:.1f} hold={s['holdings_count_all_rebalances']['mean']:.1f} "
              f"inf={s['n_infeasible_base']}", flush=True)

    pl.DataFrame(all_d).write_parquet(tmp_app / "daily_nav.parquet")
    pl.DataFrame(all_r).write_parquet(tmp_app / "rebalance_records.parquet")
    (tmp_app / "infeasible_events.json").write_text(json.dumps(all_inf, ensure_ascii=False, indent=2), encoding="utf-8")
    (tmp_app / "relax_events.json").write_text(json.dumps(all_rel, ensure_ascii=False, indent=2), encoding="utf-8")

    # Recompute check from Parquet
    df_back = pl.read_parquet(tmp_app / "daily_nav.parquet")
    max_diff = 0.0
    for s in summaries:
        sub = df_back.filter(pl.col("scenario_id") == s["scenario_id"]).sort("trade_date")
        rp = np.array(sub["r_p"].to_list(), dtype=np.float64)
        rb = np.array(sub["r_b"].to_list(), dtype=np.float64)
        max_diff = max(max_diff, abs(float(np.mean(rp - rb) * 252.0) - s["ann_excess_arith_252"]))
    assert max_diff < 1e-12

    total_sec = time.perf_counter() - t0

    # Combine 2014 body curves from two prior runs with 2015 body curves
    prior_2014_main = json.loads((Path(args.prior_app_dir) / "metrics.json").read_text())["scenarios"]
    prior_2014_small = json.loads((Path(args.prior_smalllam_app_dir) / "small_lambda_summary.json").read_text())["new_scenarios"]
    body_2014 = [s for s in (prior_2014_main + prior_2014_small)
                 if s["cost_mode"] == "decoupled" and s.get("arm") == "bounds" and s["band_mode"] == "body"]
    body_2015 = [s for s in summaries if s["band_mode"] == "body" and s.get("arm") == "bounds"]

    # Table A: 2015 body band full small-lambda curve (0..0.5% plus 1%) for both sims
    headers_main = ["口径", "λ_opt", "年化超额(几何)", "年化超额(算术)", "IR", "超额回撤", "单次单边换手", "年化单边×126", "年化双腿和×126", "平均持仓", "p10–p90", "真LP无解", "信号不可用保持原仓"]
    rows_2015 = []
    for s in sorted(body_2015, key=lambda r: (r["sim"], r["lam_opt"])):
        hl = s["holdings_count_all_rebalances"]
        rows_2015.append([
            s["sim"], f"{s['lam_opt']*100:.1f}%", pct(s["ann_excess_geom"]), pct(s["ann_excess_arith_252"]),
            num(s["ir_ann_daily_active"]), pct(s["max_drawdown_excess"]), pct(s["mean_turnover_oneway_per_reb"]),
            num(s["ann_turnover_oneway_x126"], 1), num(s["ann_turnover_twoleg_x126"], 1), num(hl["mean"], 1),
            f"{int(hl['p10'])}–{int(hl['p90'])}", str(s["n_infeasible_base"]), str(s["n_signal_unavailable_hold_prev"]),
        ])

    # Table B: strict vs body on 2015 decoupled standard grid
    dec16 = [s for s in summaries if s.get("arm") == "bounds" and s["lam_opt"] in (0.0, 0.003, 0.005, 0.01)]
    rows_dec16 = []
    dec16_hdr = ["口径", "约束", "λ_opt", "年化超额(几何)", "IR", "超额回撤", "单次单边换手", "年化单边×126", "平均持仓", "信号可用期内的LP无解(率)"]
    for s in sorted(dec16, key=lambda r: (r["sim"], r["delta_ind"], r["lam_opt"])):
        rows_dec16.append([
            s["sim"], s["band_mode"], f"{s['lam_opt']*100:.1f}%", pct(s["ann_excess_geom"]),
            num(s["ir_ann_daily_active"]), pct(s["max_drawdown_excess"]), pct(s["mean_turnover_oneway_per_reb"]),
            num(s["ann_turnover_oneway_x126"], 1), num(s["holdings_count_all_rebalances"]["mean"], 1),
            f"{s['n_infeasible_base']} ({pct(s['n_infeasible_base']/max(s['signal_available_rebalance_count'],1), 1)})",
        ])

    # Table C: 2014 vs 2015 side-by-side for tradable_sim body at each lambda
    cmp_rows = []
    for s15 in sorted(body_2015, key=lambda r: (r["sim"], r["lam_opt"])):
        s14 = next(s for s in body_2014 if s["sim"] == s15["sim"] and abs(s["lam_opt"] - s15["lam_opt"]) < 1e-12)
        cmp_rows.append([
            s15["sim"], f"{s15['lam_opt']*100:.1f}%",
            f"{pct(s14['ann_excess_geom'])} → {pct(s15['ann_excess_geom'])}",
            f"{num(s14['ir_ann_daily_active'])} → {num(s15['ir_ann_daily_active'])}",
            f"{num(s14['ann_turnover_oneway_x126'], 1)} → {num(s15['ann_turnover_oneway_x126'], 1)}",
            f"{num(s14['holdings_count_all_rebalances']['mean'], 1)} → {num(s15['holdings_count_all_rebalances']['mean'], 1)}",
            f"{s14['n_infeasible_base']} → {s15['n_infeasible_base']}",
            f"{num(s14['ann_turnover_twoleg_x126'], 1)} → {num(s15['ann_turnover_twoleg_x126'], 1)}",
        ])

    # Relax vs hold-prev at lam=0.3%
    s_rel = next(s for s in summaries if s.get("arm") == "relax")
    s_hold = next(s for s in summaries if s["scenario_id"] == "recheck_tradable_sim_body_lam30bp")
    relax_rows = [
        ["保持原仓兜底（λ_opt=0.3%）", pct(s_hold["ann_excess_geom"]), num(s_hold["ir_ann_daily_active"]), pct(s_hold["max_drawdown_excess"]), str(s_hold["n_fallback_hold_prev"]), "0", pct(s_hold["mean_turnover_oneway_per_reb"]), num(s_hold["holdings_count_all_rebalances"]["mean"], 1)],
        ["分层放宽臂（δ_style→0.5 → δ_ind→0.15）", pct(s_rel["ann_excess_geom"]), num(s_rel["ir_ann_daily_active"]), pct(s_rel["max_drawdown_excess"]), str(s_rel["n_fallback_hold_prev"]), str(s_rel["n_rebalances_with_relaxation"]), pct(s_rel["mean_turnover_oneway_per_reb"]), num(s_rel["holdings_count_all_rebalances"]["mean"], 1)],
    ]


    rb_df = pl.read_parquet(tmp_app / "rebalance_records.parquet")
    rb_rs = rb_df.filter((pl.col("scenario_id") == "recheck_report_sim_body_lam30bp") & (pl.col("n_lp_var_pool") < 100)).sort("n_lp_var_pool").to_dicts()[:12]
    rb_ts = rb_df.filter((pl.col("scenario_id") == "recheck_tradable_sim_body_lam30bp") & (pl.col("n_lp_var_pool") < 100)).sort("n_lp_var_pool").to_dicts()[:12]
    stress_rows = [[r["scenario_id"], r["trade_date"], r["n_lp_var_pool"], r["n_limit_up_open"], r["n_limit_dn_open"], r["n_suspended_open"], r["status_label"]] for r in (rb_rs + rb_ts)]

    rs_03 = next(s for s in body_2015 if s["sim"] == "report_sim" and abs(s["lam_opt"] - 0.003) < 1e-12)
    # Curve: excess NAV on 2015 body tradable at 0, 0.2%, 0.3%, 0.5%, 1%
    curves = []
    for lam in (0.0, 0.002, 0.003, 0.005, 0.01):
        s = next(x for x in body_2015 if x["sim"] == "tradable_sim" and abs(x["lam_opt"] - lam) < 1e-12)
        dr = results_by_id[s["scenario_id"]]["daily_rows"]
        curves.append((f"trad λ={lam*100:.1f}%", [r["excess_nav_geom"] for r in dr], [r["trade_date"] for r in dr]))
    svg_curve = svg_line_chart(curves, f"2015 复验窗 tradable_sim 正文带超额净值（虚线=1.0）", ref_line=1.0, ref_label="超额=1.0")

    disclaim = f"""## 复验口径与边界披露（必读）

- **这是 dev_repro 内的跨年稳健性复验，不是封存 Holdout**：样本窗 `{sample_label}`（{s1 - s0 + 1} 个交易日，{s_hold['n_rebalances']} 次调仓），仍在报告原回测窗 `2012-01`–`2017.04` 内；2015 年 A 股经历上半年大牛市与年中股灾/流动性冲击，对高换手价量策略和行业/风格约束是强压力测试。
- 截面门禁设置：`min_exposure_cross_section_n = {args.min_exposure_n}`、`min_signal_cross_section_n = {args.min_signal_n}`（{"【敏感性对照臂】非正式 #405 的 250 门禁，仅用于隔离信号中断看 2015 组合层 λ_opt 行为" if is_sens else "【严格主复验】完全遵守 #405 冻结的 250 门禁"}）。
- 与首轮完全相同的代理设定：`prototype_midcap_500_proxy`（流通市值 301–800 名代理基准）、`prototype_local_4style_eqz_v1`（4 风格等权 z，缺 5 类）、`prototype_alpha_short30_v1`（同一组固定 30 个短窗因子，不重新挑因子、不改公式方向），Step1/Step2 均为 `zresid` 量纲一致的 `lstsq` 残差，严格 `T=250` 因果完备窗（窗口覆盖 2014 全年因子收益，对 2015 是真实滚动外推），相位锚仍为 `2012-01-04`（跨 2014→2015 连续交易日序号相位一致）。
- 不可成交、费率、持仓 ST 规则与首轮完全相同；`λ_opt` 小 λ 细网格与首轮规则一致。0 上游请求、0 PG 连接/写入、未触碰 ≥2022-01-04。
"""

    summary_findings = []
    t03 = next(s for s in body_2015 if s["sim"] == "tradable_sim" and abs(s["lam_opt"] - 0.003) < 1e-12)
    t02 = next(s for s in body_2015 if s["sim"] == "tradable_sim" and abs(s["lam_opt"] - 0.002) < 1e-12)
    t00 = next(s for s in body_2015 if s["sim"] == "tradable_sim" and abs(s["lam_opt"] - 0.0) < 1e-12)
    t05 = next(s for s in body_2015 if s["sim"] == "tradable_sim" and abs(s["lam_opt"] - 0.005) < 1e-12)
    t10 = next(s for s in body_2015 if s["sim"] == "tradable_sim" and abs(s["lam_opt"] - 0.01) < 1e-12)
    best_t05_ir = max(body_2015, key=lambda s: s["ir_ann_daily_active"] if s["sim"] == "tradable_sim" else -999)

    md = f"""# #407 原型 2015 全年跨年份复验报告（小 λ 稳健性检验）

> HITL 复验补充工件，#407 保持 OPEN；非正式业绩、非投资建议，不构成封存样本外 Holdout 验收。

{disclaim}

## 0. 复验运行指标

- 全流程耗时 **{total_sec:.2f}s**（预处理 {pre_sec:.2f}s + 23 情景）；独立 Parquet 重算最大年化超额差 **{max_diff:.1e}**；自检全过。
- 2015 窗信号 IC（30 固定因子 `E(ε)` 对残差收益 Pearson IC）：均值 **{sig['signal_diag']['prototype_model_ic_mean_d2_residualized']:.4f}**，朴素 t **{num(sig['signal_diag']['prototype_model_ic_tstat_naive_d2_residualized'], 1)}**，胜率 **{pct(sig['signal_diag']['prototype_model_ic_win_rate_d2_residualized'], 1)}**；warmup 缺失天数 **{sig['signal_diag']['warmup_incomplete_signal_days_in_sample_window']}**。
- 2015 代理 `b` vs `000905` 跟踪诊断：代理 b 净值 {b_track['proxy_b_nav_end']:.4f} vs 指数 {b_track['bench_000905_nav_end']:.4f}，年化跟踪差 {pct(b_track['ann_track_diff_252'])}，年化跟踪误差 {pct(b_track['ann_track_diff_std_te'])}，最大单日偏离 {pct(b_track['max_abs_daily_track_diff'])}。
- 000905 指数 2015 自身年化收益：**{pct(s_hold['ann_return_bench_000905'])}**（2014 对照：首轮基准年收益约 {pct(prior_2014_main[0]['ann_return_bench_000905'])}）。

## 0.5 信号不可用与 LP 无解分离口径（本轮工程修正）\n\n原型现已严格区分两种「不调仓」原因并分别计数：`E(ε)` 因严格 `T=250` 窗未凑满而 `warmup_incomplete`（NaN）时，直接记 `signal_unavailable_hold_prev`（不调 LP、零成交、不计入 `n_infeasible_base`）；只有信号可用且 LP 求解器真正返回不可行才计 `n_infeasible_base`。下表「fallback 总次数」为两者之和。\n\n## 1. 一句话结论速览（由数据直接汇总）

- **`tradable_sim` 正文带下 `λ_opt` 表现排序**：`0%`（超额 {pct(t00['ann_excess_geom'])}、IR {num(t00['ir_ann_daily_active'])}、无解 {t00['n_infeasible_base']}）/ `0.2%`（超额 {pct(t02['ann_excess_geom'])}、IR {num(t02['ir_ann_daily_active'])}、无解 {t02['n_infeasible_base']}）/ **`0.3%`（超额 {pct(t03['ann_excess_geom'])}、IR {num(t03['ir_ann_daily_active'])}、无解 {t03['n_infeasible_base']}）** / `0.5%`（超额 {pct(t05['ann_excess_geom'])}、IR {num(t05['ir_ann_daily_active'])}）/ `1%`（超额 {pct(t10['ann_excess_geom'])}、IR {num(t10['ir_ann_daily_active'])}）。小 λ 曲线中 `tradable_sim` 最高 IR 出现在 **{best_t05_ir['lam_opt']*100:.1f}%**（IR {best_t05_ir['ir_ann_daily_active']:.2f}）。
- **「保持原仓」vs「分层放宽」在 2015（λ_opt=0.3%）**：保持原仓超额 {pct(s_hold['ann_excess_geom'])}、IR {num(s_hold['ir_ann_daily_active'])}、fallback {s_hold['n_fallback_hold_prev']} 次；分层放宽超额 {pct(s_rel['ann_excess_geom'])}、IR {num(s_rel['ir_ann_daily_active'])}、触发放宽 {s_rel['n_rebalances_with_relaxation']} 期、最终 fallback {s_rel['n_fallback_hold_prev']} 次。

## 2. 2015 正文容忍带完整小 λ 曲线（解耦 c_exec，每情景 {t03['n_rebalances']} 次调仓）

{md_table(headers_main, rows_2015)}

## 3. 2014 vs 2015 跨年对照（正文容忍带、解耦 c_exec）

「A → B」列左为 2014 实测、右为 2015 实测。注意两列收益与基准本身不同（2014 vs 2015 市场 β 环境差异极大），重点看 **同一 λ_opt 下换手量级、持仓数与无解次数的跨年稳定性，以及 λ_opt 大小关系的方向是否一致**。

{md_table(["口径", "λ_opt", "年化几何超额 14→15", "IR 14→15", "年化单边换手 14→15", "平均持仓 14→15", "无解次数 14→15", "年化双腿和换手 14→15"], cmp_rows)}

## 4. 2015 严格等式 vs 正文容忍带（标准 λ 网格 16 情景）

{md_table(dec16_hdr, rows_dec16)}

## 4.5 极端行情候选池压力观测（LP 变量池最小 12 个调仓日示例）

2015 股灾期间千股停牌与千股涨跌停叠加：在 `λ_opt=0.3%` 正文带下，`report_sim` 开盘涨停股峰值 **{rs_03['max_limit_up_open_count_on_reb']} 只**、开盘跌停峰值 **{rs_03['max_limit_dn_open_count_on_reb']} 只**，LP 变量池最小 **{rs_03['min_lp_var_pool_size']}** 只（池 <50 的调仓达 {rs_03['n_rebalances_lp_pool_lt50']} 次）；`tradable_sim` LP 变量池最小 **{s_hold['min_lp_var_pool_size']}** 只（池 <50 的调仓 {s_hold['n_rebalances_lp_pool_lt50']} 次）。下表列出 LP 变量池最小的若干调仓日（`n_lp_var_pool` / `n_limit_up_open` / `n_limit_dn_open` / `n_suspended_open`）：

{md_table(["情景", "交易日", "LP变量池大小", "开盘涨停数", "开盘跌停数", "开盘停牌数", "调仓结果状态"], stress_rows)}

全窗极值统计（`report_sim` 正文带 `λ_opt=0.3%`）：最小 LP 池 **{rs_03['min_lp_var_pool_size']}** 只、池 <50 调仓次数 **{rs_03['n_rebalances_lp_pool_lt50']}**、真 LP 无解 **{rs_03['n_infeasible_base']}** 次、信号不可用保持原仓 **{rs_03['n_signal_unavailable_hold_prev']}** 次。

## 5. 无解处理在 2015 的对照（λ_opt=0.3%）

{md_table(["无解策略", "年化超额(几何)", "IR", "超额回撤", "最终 fallback 次数", "触发放宽期数", "单次单边换手", "平均持仓"], relax_rows)}

## 6. 移交 #408 的跨年小结（待你确认）

- 若 `λ_opt=0.2%–0.3%` 在 2015 与 2014 方向一致（比 λ=0 少无解/稳 IR，比 1% 大罚多超额），则「小 λ 惩罚」跨两个风格迥异的年份得到复验支持；若只在某一年占优，也如实写进 #408 提示跨样本不稳定、不可单靠单年定默认数值。
"""
    (tmp_app / "report_2015_recheck.md").write_text(md, encoding="utf-8")

    css = """
body{font-family:system-ui,'PingFang SC',sans-serif;margin:18px auto;max-width:1240px;padding:0 12px;color:#1f2937;line-height:1.55;overflow-wrap:break-word}
h2{border-left:4px solid #2563eb;padding-left:8px;margin-top:26px}.warn{background:#fff7ed;border:2px solid #ea580c;border-radius:8px;padding:10px 16px}
.tblwrap{overflow-x:auto}table{border-collapse:collapse;font-size:12px;width:100%}th,td{border:1px solid #e5e7eb;padding:5px 7px;text-align:right;white-space:nowrap}th{background:#f1f5f9}td:first-child,th:first-child{text-align:left}
svg{max-width:100%;height:auto}
"""
    html = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>#407 2015 全年跨年复验报告</title><style>{css}</style></head><body>
<h1>#407 原型 2015 全年跨年份复验报告（小 λ 稳健性检验）</h1>
<div class="warn"><b>dev_repro 内跨年复验，非封存 Holdout、非正式业绩、非投资建议。</b>复验窗 {esc(sample_label)}，30 固定短窗因子 + 4 风格代理载荷 + 流通市值中段 500 只代理 b。2015 信号残差 IC = {sig['signal_diag']['prototype_model_ic_mean_d2_residualized']:.4f}（胜率 {pct(sig['signal_diag']['prototype_model_ic_win_rate_d2_residualized'], 1)}）；全流程 {total_sec:.2f}s；重算核验通过。</div>
<h2>1. tradable_sim 正文容忍带超额净值曲线（小 λ 对比）</h2>
{svg_curve}
<h2>2. 2015 正文容忍带完整小 λ 曲线（解耦 c_exec）</h2>
{html_table(headers_main, rows_2015)}
<h2>3. 2014 vs 2015 跨年对照（正文容忍带）</h2>
{html_table(["口径", "λ_opt", "几何超额 14→15", "IR 14→15", "年化单边 14→15", "平均持仓 14→15", "无解 14→15", "年化双腿和 14→15"], cmp_rows)}
<h2>4. 2015 严格等式 vs 正文容忍带（16 情景）</h2>
{html_table(dec16_hdr, rows_dec16)}
<h2>4.5 极端行情候选池压力观测（LP 变量池最小调仓日）</h2>
{html_table(["情景", "交易日", "LP变量池大小", "开盘涨停数", "开盘跌停数", "开盘停牌数", "调仓结果状态"], stress_rows)}
<h2>5. 无解处理对照（2015，λ_opt=0.3%）</h2>
{html_table(["无解策略", "年化超额(几何)", "IR", "超额回撤", "最终 fallback 次数", "触发放宽期数", "单次单边换手", "平均持仓"], relax_rows)}
</body></html>"""
    (tmp_app / "report_2015_recheck.html").write_text(html, encoding="utf-8")

    (tmp_app / "metrics_2015_recheck.json").write_text(json.dumps({
        "schema_version": "factor_lp_prototype_report/v1",
        "run_id": run_id, "window": sample_label,
        "elapsed_sec": total_sec, "preprocess_sec": pre_sec,
        "recompute_max_ann_ex_arith_diff": max_diff,
        "signal_diag": sig["signal_diag"],
        "cross_section_thresholds": sig["cross_section_thresholds"],
        "b_tracking_diagnostic": {k: v for k, v in b_track.items() if not k.endswith("_series")},
        "style_meta": style_meta, "subset_meta": sig["subset_meta"],
        "scenarios": summaries,
        "body_2014_reference": body_2014,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    files = [{"path": f.name, "bytes": f.stat().st_size, "sha256": sha256_file(f)} for f in sorted(tmp_app.iterdir()) if f.is_file()]
    (tmp_app / "manifest.json").write_text(json.dumps({
        "schema_version": "prototype_lp_application_manifest/v1", "run_id": run_id,
        "run_manifest_sha256": sha256_file(run_dir / "run_manifest.json"), "files": files,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    final_app = store_dir / "applications" / run_id
    tmp_app.rename(final_app)
    (run_dir / "receipt.json").write_text(json.dumps({
        "status": "completed", "run_id": run_id, "application_dir": str(final_app),
        "manifest_sha256": sha256_file(final_app / "manifest.json"), "total_elapsed_sec": total_sec,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps({"run_id": run_id, "app_dir": str(final_app), "html": str(final_app / "report_2015_recheck.html"), "elapsed_sec": total_sec}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
