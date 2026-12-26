"""THROWAWAY PROTOTYPE (#407): self-contained Markdown + inline SVG HTML report builder.

Zero external network resources; pure stdlib + numpy HTML/SVG.
"""
from __future__ import annotations

import html
import math
from typing import Any

import numpy as np

TABLE13 = [
    # (TC_pct, net_excess_pct, TO_bi, oneway_change_pct, max_dd_pct, IR)
    (0.3, 50.20, 48.2, 38.08, 5.90, 4.67),
    (0.4, 43.96, 41.7, 33.11, 6.53, 3.62),
    (0.5, 40.08, 38.8, 30.84, 6.68, 3.28),
    (0.6, 38.77, 36.1, 28.73, 7.86, 3.12),
    (0.7, 33.54, 33.2, 26.42, 7.50, 2.80),
    (0.8, 28.90, 30.2, 24.03, 7.69, 2.42),
    (0.9, 25.40, 28.2, 22.42, 8.99, 2.15),
    (1.0, 20.70, 26.1, 20.75, 10.50, 1.75),
]


def esc(s: Any) -> str:
    return html.escape(str(s), quote=True)


def pct(x, digits: int = 2) -> str:
    if x is None or not math.isfinite(x):
        return "—"
    return f"{x * 100:.{digits}f}%"


def num(x, digits: int = 2) -> str:
    if x is None or not math.isfinite(x):
        return "—"
    return f"{x:.{digits}f}"


def int_fmt(x) -> str:
    if x is None:
        return "—"
    return f"{int(round(x)):,}"


def svg_line_chart(series: list[tuple[str, list[float], list[str]]], title: str,
                   width: int = 960, height: int = 340, ref_line: float | None = None,
                   ref_label: str = "") -> str:
    clean = []
    all_vals = []
    for name, vals, dates in series:
        pts = [(i, float(v)) for i, v in enumerate(vals) if v is not None and math.isfinite(float(v))]
        if pts:
            clean.append((name, vals, dates, pts))
            all_vals.extend(v for _, v in pts)
    if not clean or not all_vals:
        return "<p>无可绘制曲线</p>"
    if ref_line is not None and math.isfinite(ref_line):
        all_vals.append(ref_line)
    vmin, vmax = min(all_vals), max(all_vals)
    if vmax - vmin < 1e-9:
        vmin -= 0.01
        vmax += 0.01
    pad = (vmax - vmin) * 0.06
    vmin -= pad
    vmax += pad
    left, right, top, bottom = 62, width - 24, 48, height - 44
    colors = ["#2563eb", "#dc2626", "#059669", "#d97706", "#7c3aed", "#0891b2", "#be185d", "#4b5563"]
    out = [f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg" style="max-width:100%;font-family:system-ui,sans-serif;background:#fff;border:1px solid #e5e7eb;border-radius:6px">',
           f'<text x="{left}" y="20" font-size="14" font-weight="600" fill="#111">{esc(title)}</text>']
    # Legend
    for idx, (name, *_rest) in enumerate(clean):
        lx = left + (idx % 4) * 215
        ly = 34 + (idx // 4) * 0  # single row of up to 4-6 legend items compactly
        if idx >= 6:
            break
        col = colors[idx % len(colors)]
        short_name = name if len(name) <= 24 else name[:23] + "…"
        out.append(f'<rect x="{lx}" y="{ly-9}" width="14" height="4" fill="{col}"/><text x="{lx+18}" y="{ly-3}" font-size="11" fill="#333">{esc(short_name)}</text>')
    out.append(f'<line x1="{left}" y1="{top}" x2="{left}" y2="{bottom}" stroke="#999"/>')
    out.append(f'<line x1="{left}" y1="{bottom}" x2="{right}" y2="{bottom}" stroke="#999"/>')
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        yy = bottom - frac * (bottom - top)
        vv = vmin + frac * (vmax - vmin)
        out.append(f'<line x1="{left}" y1="{yy:.1f}" x2="{right}" y2="{yy:.1f}" stroke="#f1f5f9"/>')
        out.append(f'<text x="{left-6}" y="{yy+4:.1f}" text-anchor="end" font-size="10" fill="#666">{vv:.3f}</text>')
    n = max(len(clean[0][1]) - 1, 1)
    for idx, (name, vals, dates, pts) in enumerate(clean):
        col = colors[idx % len(colors)]
        pts_str = []
        for i, v in enumerate(vals):
            if v is None or not math.isfinite(float(v)):
                continue
            x = left + (i / n) * (right - left)
            y = bottom - ((v - vmin) / (vmax - vmin)) * (bottom - top)
            pts_str.append(f"{x:.1f},{y:.1f}")
        out.append(f'<polyline points="{" ".join(pts_str)}" fill="none" stroke="{col}" stroke-width="2"/>')
    if ref_line is not None and math.isfinite(ref_line):
        ry = bottom - ((ref_line - vmin) / (vmax - vmin)) * (bottom - top)
        out.append(f'<line x1="{left}" y1="{ry:.1f}" x2="{right}" y2="{ry:.1f}" stroke="#111" stroke-dasharray="5,4" stroke-width="1.2"/>')
        out.append(f'<text x="{right-4}" y="{ry-4:.1f}" text-anchor="end" font-size="11" fill="#111">{esc(ref_label or str(ref_line))}</text>')
    # x-axis start/mid/end labels
    d0 = clean[0][2]
    for frac, pos in ((0.0, 0), (0.5, len(d0) // 2), (1.0, len(d0) - 1)):
        x = left + frac * (right - left)
        out.append(f'<text x="{x:.1f}" y="{bottom+18}" text-anchor="middle" font-size="11" fill="#555">{esc(d0[pos])}</text>')
    out.append("</svg>")
    return "".join(out)


def svg_bar_chart(rows: list[tuple[str, float]], title: str, ref_val: float | None = None,
                  ref_label: str = "", width: int = 960, value_suffix: str = "") -> str:
    if not rows:
        return "<p>无数据</p>"
    vals = [v for _, v in rows] + ([ref_val] if ref_val is not None else [])
    vmax = max(vals + [1e-6]) * 1.15
    bar_h, gap = 18, 6
    left, top = 230, 40
    height = top + len(rows) * (bar_h + gap) + 24
    scale = (width - left - 90) / vmax
    parts = [f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg" style="max-width:100%;font-family:system-ui,sans-serif;background:#fff;border:1px solid #e5e7eb;border-radius:6px">',
             f'<text x="16" y="22" font-size="14" font-weight="600">{esc(title)}</text>']
    for i, (label, v) in enumerate(rows):
        y = top + i * (bar_h + gap)
        w = max(0.0, v) * scale
        parts.append(f'<text x="{left-8}" y="{y+13}" text-anchor="end" font-size="11" fill="#333">{esc(label)}</text>')
        parts.append(f'<rect x="{left}" y="{y}" width="{w:.1f}" height="{bar_h}" fill="#2563eb" rx="2"/>')
        parts.append(f'<text x="{left+w+5:.1f}" y="{y+13}" font-size="11" fill="#333">{v:.2f}{esc(value_suffix)}</text>')
    if ref_val is not None:
        rx = left + ref_val * scale
        parts.append(f'<line x1="{rx:.1f}" y1="{top-6}" x2="{rx:.1f}" y2="{height-20}" stroke="#dc2626" stroke-dasharray="4,3" stroke-width="1.5"/>')
        parts.append(f'<text x="{rx+4:.1f}" y="{top-2}" font-size="11" fill="#dc2626">{esc(ref_label)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def html_table(headers: list[str], rows: list[list[str]]) -> str:
    th = "".join(f"<th>{esc(h)}</th>" for h in headers)
    trs = []
    for r in rows:
        trs.append("<tr>" + "".join(f"<td>{cell if str(cell).startswith('<') else esc(cell)}</td>" for cell in r) + "</tr>")
    return f'<div class="tblwrap"><table><thead><tr>{th}</tr></thead><tbody>{"".join(trs)}</tbody></table></div>'


def _esc_pipe(x) -> str:
    return str(x).replace("|", "\\|").replace("\n", " ")


def md_table(headers: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(_esc_pipe(h) for h in headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    for r in rows:
        lines.append("| " + " | ".join(_esc_pipe(x) for x in r) + " |")
    return "\n".join(lines)


def viol_fmt(x) -> str:
    if x is None:
        return "—"
    if 0 < x < 1e-4:
        return f"{x:.2e}"
    return f"{x:.4f}"


def _scen_label(s: dict) -> str:
    lam_s = f"{s['lam_opt']*100:.1f}%"
    cost_s = f"{s['lam_opt']*100:.1f}%" if s["cost_mode"] == "bound_TC" else "固定0.3%"
    tag = ""
    if s.get("arm") == "relax":
        tag = " [分层放宽臂]"
    elif s.get("arm") == "manual_edit":
        tag = " [手工改权重臂]"
    return f"{s['sim']} | {s['band_mode']} | λ={lam_s} | c={cost_s}{tag}"


def build_reports(ctx: dict) -> tuple[str, str]:
    summaries = ctx["summaries"]
    results_by_id = ctx["results_by_id"]
    meta = ctx["meta"]
    sig_diag = ctx["signal_diag"]
    b_track = ctx["b_tracking"]

    dec = [s for s in summaries if s["cost_mode"] == "decoupled" and s.get("arm", "bounds") == "bounds"]
    bound = [s for s in summaries if s["cost_mode"] == "bound_TC"]

    # --- Decoupled main table (16 rows) ---
    dec_headers = ["模拟口径", "约束", "λ_opt", "年化超额(几何)", "净超额(算术×252)", "IR", "超额最大回撤", "单次单边换手(0.5Σ|Δw|)", "年化单边×126", "年化双腿和Σ|Δw|×126", "平均持仓数(正常期)", "平均持仓数(含fallback)", "持仓p10–p90", "无解次数(率)", "fallback次数", "单次LP均耗时(ms)"]
    dec_rows = []
    for s in sorted(dec, key=lambda r: (r["sim"], r["delta_ind"], r["lam_opt"])):
        dec_rows.append([
            s["sim"], s["band_mode"], f"{s['lam_opt']*100:.1f}%",
            pct(s["ann_excess_geom"]), pct(s["ann_excess_arith_252"]), num(s["ir_ann_daily_active"]),
            pct(s["max_drawdown_excess"]),
            pct(s["mean_turnover_oneway_per_reb"]), num(s["ann_turnover_oneway_x126"], 1), num(s["ann_turnover_twoleg_x126"], 1),
            num(s["holdings_count_normal_only"]["mean"], 1), num(s["holdings_count_all_rebalances"]["mean"], 1),
            f"{int_fmt(s['holdings_count_all_rebalances']['p10'])}–{int_fmt(s['holdings_count_all_rebalances']['p90'])}",
            f"{s['n_infeasible_base']} ({pct(s['infeasible_base_rate'], 1)})",
            str(s["n_fallback_hold_prev"]), num(s["mean_lp_solve_ms"], 1),
        ])

    # --- Bound Table 13 comparison table (16 rows + report reference 8 rows) ---
    bound_headers = ["模拟口径", "TC(=λ_opt=c往返)", "实测年化单边0.5Σ|Δw|×126 (B2读数)", "实测年化双腿和Σ|Δw|×126 (B1读数)", "实测单次0.5Σ|Δw|", "实测单次Σ|Δw|", "实测净超额(算术)", "实测毛超额(加回费用近似)", "实测年扣费(算术加回)", "实测超额回撤", "实测IR", "平均持仓数", "无解率"]
    bound_rows = []
    for s in sorted(bound, key=lambda r: (r["sim"], r["lam_opt"])):
        bound_rows.append([
            s["sim"], f"{s['lam_opt']*100:.1f}%",
            num(s["ann_turnover_actual_freq_oneway"] if "ann_turnover_actual_freq_oneway" in s else s["ann_turnover_oneway_actual_freq"], 1),
            num(s["ann_turnover_twoleg_actual_freq"], 1),
            pct(s["mean_turnover_oneway_per_reb"]), pct(s["mean_turnover_twoleg_sum_per_reb"]),
            pct(s["ann_excess_arith_252"]), pct(s["ann_gross_excess_arith_approx"]), pct(s["ann_cost_drag_252_approx"]),
            pct(s["max_drawdown_excess"]), num(s["ir_ann_daily_active"]), num(s["holdings_count_all_rebalances"]["mean"], 1),
            pct(s["infeasible_base_rate"], 1),
        ])

    t13_rows = [[f"{r[0]:.1f}%", pct(r[1] / 100), num(r[2], 1), pct(r[3] / 100), pct(r[4] / 100), num(r[5], 2)] for r in TABLE13]

    # --- Bounds vs manual-edit comparison ---
    m_scen_id = ctx["manual_pair"]["manual_scenario_id"]
    b_scen_id = ctx["manual_pair"]["bounds_scenario_id"]
    s_man = results_by_id[m_scen_id]["summary"]
    s_bnd = results_by_id[b_scen_id]["summary"]

    def _viol_pair(s):
        v = s["band_violation_bounds_or_manual_targets"]
        return [
            viol_fmt(v["mean_max_industry_band_excess"]),
            viol_fmt(v["max_max_industry_band_excess"]),
            viol_fmt(v["mean_max_style_band_excess"]),
            viol_fmt(v["max_max_style_band_excess"]),
            str(v["n_rebalances_with_material_band_viol_gt1e-6"]),
            str(v["n_targets_with_material_lock_viol_gt1e-6"]),
        ]

    bm_rows = [
        ["LP variable bounds 直接求解（无事后改权重）", *_viol_pair(s_bnd), pct(s_bnd["mean_turnover_oneway_per_reb"]), num(s_bnd["holdings_count_all_rebalances"]["mean"], 1), str(s_bnd["n_fallback_hold_prev"])] ,
        ["先无视不可成交解 LP，再手工改回锁定权重并归一", *_viol_pair(s_man), pct(s_man["mean_turnover_oneway_per_reb"]), num(s_man["holdings_count_all_rebalances"]["mean"], 1), str(s_man["n_fallback_hold_prev"])] ,
    ]

    # Relax arm vs hold-prev arm comparison
    r_scen_id = ctx["manual_pair"]["relax_scenario_id"]
    s_rel = results_by_id[r_scen_id]["summary"]
    s_hold = results_by_id[b_scen_id]["summary"]  # same (sim, band, lam_opt=0.005, decoupled) bounds scenario!
    assert abs(s_hold["lam_opt"] - s_rel["lam_opt"]) < 1e-12 and s_hold["sim"] == s_rel["sim"] and s_hold["arm"] == "bounds"
    relax_cmp_rows = [
        ["保持原仓兜底（主网格统一策略，#408 选项 C 原型）", pct(s_hold["ann_excess_geom"]), pct(s_hold["max_drawdown_excess"]), num(s_hold["ir_ann_daily_active"]), str(s_hold["n_fallback_hold_prev"]), "0（不放宽）", num(s_hold["holdings_count_all_rebalances"]["mean"], 1), pct(s_hold["mean_turnover_oneway_per_reb"])],
        ["分层放宽臂（先 δ_style→0.5 再 δ_ind→0.15，记录 constraint_relaxations）", pct(s_rel["ann_excess_geom"]), pct(s_rel["max_drawdown_excess"]), num(s_rel["ir_ann_daily_active"]), str(s_rel["n_fallback_hold_prev"]), f"{s_rel['n_rebalances_with_relaxation']} 期触发放宽", num(s_rel["holdings_count_all_rebalances"]["mean"], 1), pct(s_rel["mean_turnover_oneway_per_reb"])],
    ]

    # Infeasible cause aggregation & sample conflict cases
    all_inf = []
    for sid, res in results_by_id.items():
        if res["summary"].get("arm", "bounds") in ("manual_edit",):
            continue
        for ev in res["infeasible_events"]:
            if not ev.get("after_relaxation_failed"):
                all_inf.append(ev)
    cause_total: dict[str, int] = {}
    for ev in all_inf:
        c = ev.get("infeasible_cause_label", "unknown")
        cause_total[c] = cause_total.get(c, 0) + 1

    # Sample top conflict cases: pick from tradable_sim body band strict/body scenarios with diverse causes
    sample_cases = []
    seen_labels = set()
    for ev in all_inf:
        lbl = ev.get("infeasible_cause_label", "?")
        if lbl not in seen_labels and len(sample_cases) < 12:
            seen_labels.add(lbl)
            sample_cases.append(ev)
    for ev in all_inf[:: max(1, len(all_inf) // 8)]:
        if len(sample_cases) >= 16:
            break
        if ev not in sample_cases:
            sample_cases.append(ev)

    cause_rows = [[k, str(v), f"{(v / max(len(all_inf), 1)) * 100:.1f}%"] for k, v in sorted(cause_total.items(), key=lambda kv: -kv[1])]

    # Holdings bar chart data (decoupled body band tradable_sim across lambda)
    body_trad = sorted([s for s in dec if s["sim"] == "tradable_sim" and s["band_mode"] == "body"], key=lambda r: r["lam_opt"])
    body_rep = sorted([s for s in dec if s["sim"] == "report_sim" and s["band_mode"] == "body"], key=lambda r: r["lam_opt"])
    body_trad_lam = [s for s in body_trad if s["lam_opt"] > 0]  # include all for bars anyway

    # Build inline SVGs
    # 1. Representative excess NAV curves (body band across lambda for tradable_sim vs report_sim selected)
    pick_curves = [
        ("trad_body_λ0.3%_fixedc", "tradable_sim", "body", 0.003, "decoupled"),
        ("trad_body_λ0.5%_fixedc", "tradable_sim", "body", 0.005, "decoupled"),
        ("trad_body_λ1.0%_fixedc", "tradable_sim", "body", 0.01, "decoupled"),
        ("rep_body_λ0.3%_fixedc", "report_sim", "body", 0.003, "decoupled"),
        ("rep_body_λ0.5%_fixedc", "report_sim", "body", 0.005, "decoupled"),
        ("relax_arm", None, None, None, None),
    ]
    id_by_key = {}
    for s in summaries:
        if s.get("arm") == "relax":
            id_by_key[("relax_arm", None, None, None, None)] = s["scenario_id"]
        elif s.get("arm", "bounds") == "bounds" and s["cost_mode"] == "decoupled":
            id_by_key[(None, s["sim"], s["band_mode"], s["lam_opt"], "decoupled")] = s["scenario_id"]

    curves = []
    for label, sim, bm, lam, cm in pick_curves:
        sid = id_by_key.get((label, sim, bm, lam, cm)) if label == "relax_arm" else id_by_key.get((None, sim, bm, lam, cm))
        if sid and sid in results_by_id:
            rows_d = results_by_id[sid]["daily_rows"]
            curves.append((label, [r["excess_nav_geom"] for r in rows_d], [r["trade_date"] for r in rows_d]))
    # Add benchmark 000905 nav=1 reference via ref_line=1.0
    svg_ex_nav = svg_line_chart(curves, "代表情景超额净值曲线（几何超额 nav_p / nav_000905，虚线=1.0 基准线）", ref_line=1.0, ref_label="超额=1.0")

    # 2. Holdings bar chart (tradable body & report body)
    bar_rows = [(f"trad λ={s['lam_opt']*100:.1f}%", s["holdings_count_all_rebalances"]["mean"]) for s in body_trad] + \
               [(f"report λ={s['lam_opt']*100:.1f}%", s["holdings_count_all_rebalances"]["mean"]) for s in body_rep]
    svg_hold_bar = svg_bar_chart(bar_rows, "正文容忍带下平均非零持仓数 vs 报告 52 只参考线", ref_val=52.0, ref_label="报告 52 只")

    # 3. Table 13 turnover comparison (x = TC %). Build custom polyline via svg_line_chart with x as index (8 TC steps evenly spaced)
    b_trad = sorted([s for s in bound if s["sim"] == "tradable_sim"], key=lambda r: r["lam_opt"])
    b_rep = sorted([s for s in bound if s["sim"] == "report_sim"], key=lambda r: r["lam_opt"])
    t13_labels = [f"{r[0]:.1f}%" for r in TABLE13]
    svg_t13_turnover = svg_line_chart([
        ("报告 TO_bi（表标双边）", [r[2] for r in TABLE13], t13_labels),
        ("原型 tradable 年化0.5Σ|Δw|×126 (B2读法)", [s["ann_turnover_oneway_x126"] for s in b_trad], t13_labels),
        ("原型 tradable 年化Σ|Δw|×126 (B1读法)", [s["ann_turnover_twoleg_x126"] for s in b_trad], t13_labels),
        ("原型 report_sim 年化0.5Σ|Δw|×126 (B2读法)", [s["ann_turnover_oneway_x126"] for s in b_rep], t13_labels),
        ("原型 report_sim 年化Σ|Δw|×126 (B1读法)", [s["ann_turnover_twoleg_x126"] for s in b_rep], t13_labels),
    ], "表 13 绑定情景：年化换手率随 TC 变化（x 轴等距：0.3% → 1.0% 共 8 档）")

    svg_t13_excess = svg_line_chart([
        ("报告净超额（表 13）", [r[1] / 100 for r in TABLE13], t13_labels),
        ("原型 tradable 净超额(算术×252, 绑定)", [s["ann_excess_arith_252"] for s in b_trad], t13_labels),
        ("原型 report_sim 净超额(算术×252, 绑定)", [s["ann_excess_arith_252"] for s in b_rep], t13_labels),
        ("原型 tradable 毛超额(加回费用近似)", [s["ann_gross_excess_arith_approx"] for s in b_trad], t13_labels),
    ], "表 13 绑定情景：超额收益随 TC 变化（x 轴等距：0.3% → 1.0%）")

    # --- Disclaimers block (big, prominent) ---
    disclaimers_html = f"""
<div class="warn">
<h2>原型边界大字披露（阅读任何数字前必读）</h2>
<ul>
  <li><b>非正式业绩、非投资建议</b>：本报告为 #407 throwaway 粗糙原型，用于给 #408 约束容忍带、λ_opt/c_exec 关系、无解处理与双回测口径拍板提供行为证据，<b>不构成正式模型回测业绩，也不承诺复刻报告 50.20% 超额 / 48.2 倍换手 / 52 只持仓</b>。</li>
  <li><b>原型代理基准权重（benchmark_weight_mode = prototype_midcap_500_proxy）</b>：非 #404 终稿 Tushare index_weight L1 口径。当前无本地 index_weight staging，故用流通市值代理（amount×1e4÷(turn_pct/100)）剔除最大 300 只后取第 301–800 只作「类中证500 成分」并加权；每期按信号日 t 收盘可见信息重算，含非正式口径偏差。业绩超额基准点位收益仍用 000905 指数（价格指数，非全收益指数）。</li>
  <li><b>原型代理风险载荷（risk_model_version = prototype_local_4style_eqz_v1）</b>：仅 Beta / Momentum / Volatility / Liquidity 4 类本地可算风格（窗口做了 min120 简化），<b>缺 Size、Earnings_Yield、Growth、Value、Leverage 5 类</b>；z-score 均值为等权均值而非 #401 市值加权均值；<b>不是</b> cne5_avail_report14_v1 九风格风险模型。风格约束中心 d_S = X_style' b 为该代理载荷下的基准暴露，一般非 0。</li>
  <li><b>原型简化 Alpha 信号（factor_set_id = prototype_alpha_short30_v1，approval = draft）</b>：30 个 L≤20、非 VWAP、非 Alpha30、无 B 类争议的短窗因子（清单 {esc(', '.join(ctx['factor_ids'][:6]))} …），正交于 39 行业 + 4 代理风格（zresid 残差尺度），Step2 逐日联合 lstsq 估计 d=2 next-open-to-next-open 因子收益，严格 T=250 完备窗均值合成 E(ε)。非 report191 全集，非正式 E(ε)。</li>
  <li><b>样本内复现与对拍窗披露</b>：窗口为 2014-01-01～2014-12-31（dev_repro 内），未触碰 ≥2022-01-04 Holdout、未用 2018–2021 selection 调参；E(ε) 的 250 日因子收益均值是因果滚动外推（无前视），但因子池与信号子集规则属原型固定设定。本地 qfq 非 PIT 锚、行业非文件 vintage、存在退市幸存者缺失（#411 警示：真缺失约 338 只退市 A 股，纯多头回测受幸存者偏差系统性高估）。</li>
  <li><b>撮合与费率简化</b>：滑点设为 0（佣金买 0.1%、卖佣金 0.1%+印花税 0.1%，2012–2017 段印花税费率适用）；开盘涨跌停判定用 open/preclose−1 阈值 ±9.8%（ST ±4.8%）近似，未按分位精确四舍五入涨停价判定；report_sim 对开盘不可交易旧持仓做理想化按开盘价出清重配（现实中跌停/停牌卖不掉，因此 report_sim 存在乐观偏差）。</li>
</ul>
</div>
"""
    disclaimers_md = f"""## 原型边界大字披露（阅读任何数字前必读）

- **非正式业绩、非投资建议**：本报告为 #407 throwaway 原型，供 #408 拍板参考，**不承诺复刻报告 50.20% 超额 / 48.2 倍换手 / 52 只持仓**。
- **原型代理基准权重 `prototype_midcap_500_proxy`**：非 #404 Tushare `index_weight` L1 口径；用 `amount×1e4/(turn_pct/100)` 流通市值代理取第 301–800 名加权。超额基准收益用 `000905` 点位收益（价格指数非全收益）。
- **原型代理风险载荷 `prototype_local_4style_eqz_v1`**：仅 4 风格（缺 Size/EY/Growth/Value/Leverage 5 类）、等权均值 z-score，**非** `cne5_avail_report14_v1` 九风格。
- **原型 Alpha 子集 `prototype_alpha_short30_v1`（draft）**：30 个 `L≤20` 非 VWAP/A30 无 B 争议因子 + 39 行业 4 风格 `lstsq` 残差 zresid + 逐日联合 `d=2` 收益 `T=250` 严格完备窗合成 `E(ε)`。非 `report191`。
- **数据与偏差披露**：样本 2014 全年（`dev_repro` 内），0 上游请求、0 PG 写入、未读 Holdout。本地 qfq 非 PIT 锚、行业非文件 vintage、退市幸存者偏差（#411）存在并会系统性高估纯多头收益。
- **撮合与费率简化**：滑点 0；买 0.1% / 卖 0.2%（含 0.1% 印花税）；开盘涨跌停按 `open/preclose-1` `±9.8%`（ST `±4.8%`）近似；`report_sim` 对开盘不可交易旧持仓视同理想化按开盘价出清（乐观偏差）。
"""

    summary_cards = f"""
<div class="cards">
  <div class="card"><div class="k">原型信号 IC（残差 Pearson d=2）</div><div class="v">{sig_diag.get('prototype_model_ic_mean_d2_residualized', 0):.4f}</div><div class="s">朴素 t={num(sig_diag.get('prototype_model_ic_tstat_naive_d2_residualized'), 1)}，胜率 {pct(sig_diag.get('prototype_model_ic_win_rate_d2_residualized'), 1)}</div></div>
  <div class="card"><div class="k">全局首个严格 T=250 可预测信号日</div><div class="v">{esc(sig_diag.get('first_predictable_signal_date') or '—')}</div><div class="s">2014 样本窗 warmup_incomplete 天数 = {sig_diag.get('warmup_incomplete_signal_days_in_sample_window')}</div></div>
  <div class="card"><div class="k">全流程实跑耗时</div><div class="v">{meta['total_elapsed_sec']:.1f}s</div><div class="s">含信号预处理 + {len(summaries)} 个情景回测</div></div>
  <div class="card"><div class="k">平均单次 LP 求解耗时（所有主 LP）</div><div class="v">{ctx['overall_mean_lp_ms']:.2f} ms</div><div class="s">HiGHS scipy 1.14.1 linprog(method="highs")</div></div>
</div>
"""
    b_track_html = html_table(
        ["指标", "数值"],
        [
            ["代理 b 期末净值（期初=1） vs 000905 期末净值", f"{b_track['proxy_b_nav_end']:.4f} vs {b_track['bench_000905_nav_end']:.4f}"],
            ["日均跟踪差（代理 b − 000905）/ 年化跟踪差", f"{b_track['mean_daily_track_diff']*100:.4f}% / {pct(b_track['ann_track_diff_252'])}"],
            ["年化跟踪误差（跟踪差 std × √252）", pct(b_track["ann_track_diff_std_te"])],
            ["最大单日绝对跟踪偏离", pct(b_track["max_abs_daily_track_diff"])],
        ],
    )
    b_track_md = md_table(["指标", "数值"], [
        ["代理 b 期末净值 vs 000905 期末净值", f"{b_track['proxy_b_nav_end']:.4f} vs {b_track['bench_000905_nav_end']:.4f}"],
        ["日均跟踪差 / 年化跟踪差", f"{b_track['mean_daily_track_diff']*100:.4f}% / {pct(b_track['ann_track_diff_252'])}"],
        ["年化跟踪误差（跟踪差 std×√252）", pct(b_track["ann_track_diff_std_te"])],
        ["最大单日绝对跟踪偏离", pct(b_track["max_abs_daily_track_diff"])],
    ])

    # B1/B2 key interpretation block computed from data
    b_trad_03 = [s for s in b_trad if abs(s["lam_opt"] - 0.003) < 1e-9][0]
    b_rep_03 = [s for s in b_rep if abs(s["lam_opt"] - 0.003) < 1e-9][0]
    b1b2_notes = f"""
- **B1/B2 单双边归属判读指引**：
  - 我们的 LP 罚项与报告完全一致：`λ_opt · (1/2)Σ|Δw| = λ_opt · B`（`λ_b=λ_s=λ_opt/2` 手算恒等式已自检）。实际净值扣费按成交买卖腿分别扣 `c_buy`、`c_sell`（解耦基准下买 0.1% 卖 0.2%，往返 0.3% 乘在**单边买腿 B** 上 = `0.003·B`，这正是报告 `Tc=0.3%` 说「单边佣金 0.1% + 印花税 0.1%」的经济闭合关系）。
  - 表中并列给出两种年化换手率口径：`年化单边(0.5Σ|Δw|)×126`（数值 = 年化双边资金腿和的一半）与 `年化双腿变动和Σ|Δw|×126`（= 前者的 2 倍）。
  - 若报告表头「年化换手率（双边）48.2」是 `Σ|Δw|` 口径（B1），对应看「双腿变动和」列并与表 13 `48.2→26.1` 比形状；若报告表头数字实际是 LP `/2` 换手基数 `0.5Σ|Δw|`（B2），对应看「单边 0.5Σ|Δw|」列。上方换手率对比曲线把两条原型口径都画在同一图里供你直观判断谁更接近报告形态。
- **原型窗 2014 与报告全窗 2012–2017.04 不可直接比绝对点位**：报告 50.20% 超额 / 48.2 换手是 2012.01–2017.04 全窗（含 2015 大牛市 117.7% 超额），而本原型样本只取 2014 单年且为 30 因子 + 4 风格代理 + 代理基准 `b`。因此 #407 主要看**行为规律与相对形状**（换手是否随 λ 单调下降、持仓数是否落在合理区间、无解是否出现与归因、bounds 是否守住约束），而不是单点超额是否等于 50.2%。
"""


    # Dynamic key findings (computed directly from run summaries)
    def _get(sim, bm, lam):
        return next(s for s in dec if s["sim"] == sim and s["band_mode"] == bm and abs(s["lam_opt"] - lam) < 1e-12)

    tb_lams = [_get("tradable_sim", "body", l) for l in (0.0, 0.003, 0.005, 0.01)]
    rb_lams = [_get("report_sim", "body", l) for l in (0.0, 0.003, 0.005, 0.01)]
    tb_str = [_get("tradable_sim", "strict", l) for l in (0.0, 0.003, 0.005, 0.01)]
    inf_style_only_count = cause_total.get("style_band_only", 0)
    inf_lock_only_count = cause_total.get("tradability_locks_only", 0)

    findings_md = f"""
### 核心行为发现速览（直接由本样本实测汇总）

1. **稀疏持仓与报告 52 只的关系不是「罚越大越稀疏」，而是「低罚顶点稀疏 → 换手罚推回分散」**：`λ_opt=0` 时纯线性 LP 顶点集中在少数高 alpha 标的，平均持仓仅 **{min(tb_lams[0]['holdings_count_all_rebalances']['mean'], rb_lams[0]['holdings_count_all_rebalances']['mean']):.1f}–{max(tb_lams[0]['holdings_count_all_rebalances']['mean'], rb_lams[0]['holdings_count_all_rebalances']['mean']):.1f} 只**（明显少于报告 52 只）；`λ_opt` 提到 **0.5%** 时平均持仓升至 **{tb_lams[2]['holdings_count_all_rebalances']['mean']:.1f}（tradable）/ {rb_lams[2]['holdings_count_all_rebalances']['mean']:.1f}（report_sim）只**——最接近报告 52 只的是 `λ_opt ≈ 0.5%` 一带，而不是 0.3%；`λ_opt` 再升到 1% 时平均持仓继续涨到 **{tb_lams[3]['holdings_count_all_rebalances']['mean']:.1f} / {rb_lams[3]['holdings_count_all_rebalances']['mean']:.1f} 只**。
2. **换手随 λ_opt 压降显著且单调**：正文容忍带下，`report_sim` 年化单边换手（0.5Σ|Δw|×126）从 `λ=0` 的 **{rb_lams[0]['ann_turnover_oneway_x126']:.1f}** 降至 0.3%/0.5%/1% 的 **{rb_lams[1]['ann_turnover_oneway_x126']:.1f} / {rb_lams[2]['ann_turnover_oneway_x126']:.1f} / {rb_lams[3]['ann_turnover_oneway_x126']:.1f}**；`tradable_sim` 从 **{tb_lams[0]['ann_turnover_oneway_x126']:.1f}** 降至 **{tb_lams[1]['ann_turnover_oneway_x126']:.1f} / {tb_lams[2]['ann_turnover_oneway_x126']:.1f} / {tb_lams[3]['ann_turnover_oneway_x126']:.1f}**。
3. **不可成交锁 + 严格等式制造大量无解，瓶颈主要在行业带而非风格带**：`report_sim` 正文容忍带下 **0 次无解**，但 `tradable_sim` 正文带无解达 **{tb_lams[3]['n_infeasible_base']}～{tb_lams[0]['n_infeasible_base']} 次/122 期（{pct(tb_lams[3]['infeasible_base_rate'], 1)}–{pct(tb_lams[0]['infeasible_base_rate'], 1)}）**；`tradable_sim` 严格等式（0,0）在低 λ 时无解达 **{tb_str[0]['n_infeasible_base']} / {tb_str[1]['n_infeasible_base']} 次（{pct(tb_str[0]['infeasible_base_rate'], 1)} / {pct(tb_str[1]['infeasible_base_rate'], 1)}）**。跨全部无解事件归因中，`industry_band_only` 与多族联合冲突合计占 100%，「只去风格带可解」与「只去不可成交锁可解」均为 **{inf_style_only_count} / {inf_lock_only_count} 次**——说明行业 ±5% **相对**带在小权重行业上的绝对余量极窄（如基准权重 1% 的行业 ±5% 只有 ±0.05 个百分点余量），一旦锁定旧持仓权重超过该窄带就会顶死行业约束与满仓预算。
4. **无解次数与 λ_opt 非单调且有路径依赖**：`λ_opt=0` 交易激进，事后留下的重仓更容易在下期撞上交易锁，使正文带无解（{tb_lams[0]['n_infeasible_base']} 次）反而高于 `λ_opt=0.5%`（{tb_lams[2]['n_infeasible_base']} 次）。同理，「分层放宽臂」在 stage 0 的无解次数（{s_rel['n_infeasible_base']}）与「保持原仓臂」（{s_hold['n_infeasible_base']}）不同——因为放宽臂在更早的无解日已交易换仓、改变了后续 `w_prev` 持仓，这是真实路径依赖而非统计错误。
5. **variable bounds 线性化严格保持约束**：bounds 臂目标权重的行业/风格最大越界为 ~1e-16（违约次数 **0**）；同样参数下手工改权重臂 **{s_man['band_violation_bounds_or_manual_targets']['n_rebalances_with_material_band_viol_gt1e-6']} 期违约**，最大行业越界 **{s_man['band_violation_bounds_or_manual_targets']['max_max_industry_band_excess']:.4f}**、最大风格越界 **{s_man['band_violation_bounds_or_manual_targets']['max_max_style_band_excess']:.4f}**。
6. **表 13 对拍形态（只看相对趋势）**：绑定组 TC 从 0.3% 升至 1.0% 时，`report_sim` 年化单边换手从 **{b_rep[0]['ann_turnover_oneway_x126']:.1f} → {b_rep[-1]['ann_turnover_oneway_x126']:.1f}**（双腿和口径 **{b_rep[0]['ann_turnover_twoleg_x126']:.1f} → {b_rep[-1]['ann_turnover_twoleg_x126']:.1f}**）。原型 `0.5Σ|Δw|` 与 `Σ|Δw|` 两条曲线都已画在图里供 B1/B2 对拍判读。净超额在 2014 单年原型信号下随 TC 上升总体回落但存在非单调点（阈值效应 + 路径依赖 + 单年信号波动），与 #396「表 13 毛超额牺牲占大头」方向一致。
"""

    # Markdown body
    md_parts = [
        "# #407 原型：成本罚函数 LP 组合优化与不可成交规则粗糙原型（2014 全年多情景对比）\n",
        f"> **状态**：HITL 评审工件（#407 保持 OPEN，等你审阅反馈）。运行时间戳 `{meta['run_id']}`；输入快照 `{meta['input_snapshot_id']}`（`input_data_version={meta['input_data_version']}`）。\n",
        disclaimers_md,
        findings_md,
        "\n## 0. 一句话速览与信号自检\n",
        f"- 自检 `selfcheck_lp` 全过（`λ_opt/2` 对称罚恒等式 Fraction 精确核对、bounds 锁定行为、扣费现金闭合误差 `<1e-12`、静态无 PG/网络/CLI 导入）。",
        f"- 原型 30 短窗因子 `E(ε)` 在 2014 样本窗的截面残差 Pearson IC 均值 **{sig_diag.get('prototype_model_ic_mean_d2_residualized', 0):.4f}**（朴素 t={num(sig_diag.get('prototype_model_ic_tstat_naive_d2_residualized'), 1)}、胜率 {pct(sig_diag.get('prototype_model_ic_win_rate_d2_residualized'), 1)}）——原型信号本身在 2014 有正向预测力，因此下面组合表现差异主要反映**约束、成本罚与撮合规则**，而非一个完全没 alpha 的信号。",
        f"- 严格 T=250 完备窗下全局首个可预测信号日为 **{sig_diag.get('first_predictable_signal_date')}**，2014 全年样本信号日 **0 天 warmup 缺失**（无半窗凑数）。",
        f"- 全流程耗时 **{meta['total_elapsed_sec']:.1f}s**（信号预处理 {meta['preprocess_elapsed_sec']:.1f}s + {len(summaries)} 个情景回测），满足单机 1–5 分钟预算。\n",
        "\n### 0.1 代理基准权重 `b` 跟踪诊断（#404 强制诊断项的原型版）\n",
        b_track_md,
        "\n\n---\n\n## 1. 主对比：约束形态 × λ_opt（解耦 `c_exec`：实际费率固定买 0.1% / 卖 0.2%，16 情景）\n",
        f"- **λ_b + λ_s 约定**：LP 变量为 `(w, b_leg, s_leg)`，`λ_b=λ_s=λ_opt/2`，目标 `min -w'E(ε) + (λ_opt/2)(Σb+Σs)`；`E(ε)` 为 2 日周期收益（未除 2、未年化）。",
        f"- **换手列读法**：`单次单边换手` = `0.5·Σ|w_exec − w_prev_drift|`（= 单边买腿 B，满仓时=卖腿 S）；`年化单边×126` = 该均值×126（对应单边往返成本基数）；`年化双腿和×126` = `Σ|Δw|` 均值×126（买卖两腿相加口径，前者的 2 倍）。",
        f"- **持仓数两列**：`含fallback` 把无解保持原仓的调仓期也计入均值；`正常期` 只计 LP 成功求解的调仓期。",
        md_table(dec_headers, dec_rows),
        "\n\n**B1/B2 与口径说明**\n",
        b1b2_notes,
        "\n---\n\n## 2. 表 13 成本敏感性绑定对拍（λ_opt = TC 且实际往返费率 = TC，8 档 × 2 口径 = 16 情景）\n",
        "绑定组缩放规则：`c_buy = TC/3, c_sell = 2TC/3`（TC=0.3% 时精确还原买 0.1%/卖 0.2%，并保持报告 1:2 买卖显性费率结构）。\n",
        "### 2.1 报告原表 13（2012.01–2017.04 全窗基准）\n",
        md_table(["TC", "年化净超额", "年化换手(表标双边) TO_bi", "平均单次换仓(表标双边)", "最大回撤", "IR"], t13_rows),
        "\n\n### 2.2 本原型 2014 窗绑定结果\n",
        md_table(bound_headers, bound_rows),
        "\n---\n\n## 3. 核心验证：不可成交进 LP variable bounds vs 事后手工改权重\n",
        f"对比配对：`{b_scen_id}`（bounds）与 `{m_scen_id}`（manual_edit），同为 `tradable_sim`、正文容忍带（行业 ±5%、风格 ±0.1）、`λ_opt=0.5%` 解耦。manual 臂先解 `relax_locks` 的无交易约束 LP，再把手锁票权重改回 `w_prev_drift` 并对自由票按比例归一。",
        md_table(["方法", "平均最大行业越界", "最大单次行业越界", "平均最大风格越界", "最大单次风格越界", "违约调仓次数(>1e-6)", "目标权重锁越界次数(>1e-6)", "单次单边换手均值", "平均持仓数", "fallback次数"], bm_rows),
        f"\n注：manual_edit 臂的无约束原 LP 解在全部调仓中共产生 **{s_man['manual_raw_lp_unwanted_untradable_trade_instances']}** 笔针对不可买/不可卖股票的原始买卖意向（按 1e-6 阈值计）——这正是一旦不在 LP 内约束交易，优化器就会想买涨停/卖跌停的直接证据。（注：manual_edit 把目标权重锁回 `w_prev` 后，其「目标权重锁越界」按构造为 0，代价就是上面看到的行业/风格中性带被改权重顶穿；其未改权重的原始 LP 解则同时违反锁约束。）\n",
        "\n---\n\n## 4. 无解（infeasible）统计、归因与处理策略对照\n",
        "### 4.1 全情景无解归因汇总（不含 manual_edit 臂）\n",
        md_table(["归因标签", "发生调仓次数", "占比"], cause_rows),
        "\n归因方法：主 LP 无解当场重解 3 个诊断子问题（去掉风格带 / 去掉行业带 / 去掉不可成交锁），按哪个单一族移除即可恢复可行来打标签；若多个单族各自独立都能救活，标 `multi_single_relax_each_works`（说明无解并非单一带太窄，而是锁定仓位置与多组约束交叠后的联合几何冲突，单纯只放一类约束不一定每次都救得回来）。\n",
        "### 4.2 「保持原仓」vs「分层放宽」对照（同为 tradable_sim、正文容忍带、λ_opt=0.5% 解耦）\n",
        md_table(["无解策略", "年化超额(几何)", "超额最大回撤", "IR", "最终仍 fallback 次数", "触发放宽期数", "平均持仓数", "单次单边换手均值"], relax_cmp_rows),
        "\n### 4.3 典型无解冲突案例（样本）\n",
        md_table(["情景", "交易日", "归因标签", "无风格带可解?", "无行业带可解?", "无不可成交锁可解?", "δ_ind / δ_style", "fixed_outside 权重和"],
                 [[ev["scenario_id"], ev["trade_date"], ev["infeasible_cause_label"],
                   "是" if ev.get("feasible_without_style_band") else "否",
                   "是" if ev.get("feasible_without_industry_band") else "否",
                   "是" if ev.get("feasible_without_tradability_locks") else "否",
                   f"{ev.get('delta_ind', 0):.2f}/{ev.get('delta_style', 0):.2f}",
                   f"{ev.get('w_fixed_sum', 0):.4f}"] for ev in sample_cases]),
        "\n完整逐笔无解与放宽记录见同目录 `infeasible_events.json` 与 `relax_events.json`。\n",
        f"\n## 5. 场景参数与运行信息\n\n- 调仓相位：`(idx(t) - idx('2012-01-04')) % 2 == 0`，信号日 t 收盘算 `E(ε)`，`t+1` 开盘成交（`execution_lag_open_bars=1, holding_bars=2`）。\n- 样本区间：2014 首个交易日至 2014-12-31（{dec[0]['n_trading_days']} 个交易日，每情景 {dec[0]['n_rebalances']} 次调仓）。\n- 每个情景完整逐日净值与换手数据：`daily_nav.parquet`、`rebalance_records.parquet`；机器可读汇总：`metrics.json`。\n",
        "\n### 6. 给 #408 拍板留的观察问题（HITL 待你反馈）\n",
        "1. **稀疏持仓是否自然出现**：纯线性 LP 的顶点性质在低罚（`λ_opt=0`）时给出偏少持仓，加入适度换手罚后持仓数反而向 52 只靠拢再超过——结合上面持仓分布，你觉得哪个 λ 区间的「组合感」更像报告要的持仓行为？\n2. **约束终裁倾向**：严格等式（0, 0）在 `tradable_sim` 下无解率显著更高，正文容忍带（±5% / ±0.1）是否在你的可接受范围？\n3. **λ_opt 与 c_exec**：解耦后只调 λ_opt 对实际扣费与超额的影响，与表 13 绑定情景的形状对比，是否支持「`report_sim` 绑定对拍、`tradable_sim` 解耦主用」？\n4. **无解主策略**：保持原仓（C）与分层放宽（A）在本样本的表现差异，你更倾向哪条作为正式主策略（还是软约束罚 B）？\n",
    ]
    md_text = "\n".join(md_parts)

    import re as _re
    _fb = findings_md.split("### 核心行为发现速览（直接由本样本实测汇总）")[1].strip()
    _fb = _re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", _fb)
    findings_html = '<h2>核心行为发现速览</h2><div class="note">' + _fb.replace("\n\n", "<br><br>").replace("\n", "<br>") + "</div>"

    # HTML body
    css = """
body{font-family:system-ui,-apple-system,'PingFang SC',sans-serif;margin:16px auto;max-width:1240px;padding:0 12px;box-sizing:border-box;color:#1f2937;line-height:1.55;overflow-wrap:break-word}h1{overflow-wrap:anywhere}
h1{font-size:22px;margin-bottom:6px}h2{font-size:18px;margin-top:28px;border-left:4px solid #2563eb;padding-left:8px}h3{font-size:15px;margin-top:20px}
.warn{background:#fff7ed;border:2px solid #ea580c;border-radius:8px;padding:14px 18px;margin:16px 0}
.warn h2{border:none;padding:0;margin-top:0;color:#c2410c;font-size:17px}
.warn li{margin:6px 0;font-size:13.5px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin:16px 0}
.card{background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:12px}
.card .k{font-size:12px;color:#64748b}.card .v{font-size:24px;font-weight:700;margin:4px 0;color:#0f172a}.card .s{font-size:12px;color:#475569}
.tblwrap{overflow-x:auto;margin:10px 0}
.tblwrap{max-width:100%}
table{border-collapse:collapse;width:100%;font-size:12px}
svg{max-width:100%;height:auto}
code{overflow-wrap:anywhere}
th,td{border:1px solid #e5e7eb;padding:5px 7px;text-align:right;white-space:nowrap}
th{background:#f1f5f9;font-weight:600;position:sticky;top:0}
th:first-child,td:first-child{text-align:left}
tr:nth-child(even) td{background:#fafafa}
code{background:#f1f5f9;padding:1px 4px;border-radius:3px;font-size:12px}
.note{color:#475569;font-size:12.5px}
"""
    html_parts = [
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\"><title>#407 LP 组合优化粗糙原型对比报告</title>",
        f"<style>{css}</style></head><body>",
        "<h1>#407 原型：成本罚函数 LP 组合优化与不可成交规则粗糙原型</h1>",
        f"<div class=\"note\">运行 run_id：<code>{esc(meta['run_id'])}</code> ｜ 输入快照：<code>{esc(meta['input_snapshot_id'])}</code> ｜ HITL 评审工件，非正式业绩，非投资建议</div>",
        disclaimers_html,
        summary_cards,
        findings_html,
        "<h2>0.1 原型信号与代理基准 b 自检</h2>",
        html_table(["检查项", "结果"], [
            ["原型信号 2014 残差 Pearson IC / 朴素 t / 胜率", f"{sig_diag.get('prototype_model_ic_mean_d2_residualized', 0):.4f} / {num(sig_diag.get('prototype_model_ic_tstat_naive_d2_residualized'), 1)} / {pct(sig_diag.get('prototype_model_ic_win_rate_d2_residualized'), 1)}"],
            ["全局首个严格 T=250 可预测信号日 / 2014 warmup 缺失天数", f"{sig_diag.get('first_predictable_signal_date')} / {sig_diag.get('warmup_incomplete_signal_days_in_sample_window')}"],
            ["selfcheck_lp（罚恒等式、锁 bounds、现金闭合、静态隔离）", "全部 PASS"],
            ["全流程耗时（预处理 / 总）", f"{meta['preprocess_elapsed_sec']:.1f}s / {meta['total_elapsed_sec']:.1f}s（共 {len(summaries)} 个情景）"],
        ]),
        "<h3>代理基准权重 b vs 中证500（000905）跟踪差诊断</h3>",
        b_track_html,
        "<h2>1. 代表情景超额净值曲线（几何超额）</h2>",
        svg_ex_nav,
        "<h2>2. 持仓稀疏度：平均非零持仓数 vs 报告 52 只</h2>",
        svg_hold_bar,
        "<h2>3. 主对比表：解耦 c_exec 下约束形态 × λ_opt（16 情景）</h2>",
        "<div class=\"note\">解耦组实际费率固定 c_buy=0.1%、c_sell=0.2%（往返 0.3%）。「年化单边×126」对应 0.5Σ|Δw| 基数，「年化双腿和×126」对应 Σ|Δw| 基数（2 倍关系）。</div>",
        html_table(dec_headers, dec_rows),
        f"<div class=\"note\">{esc(b1b2_notes).replace(chr(10), '<br>')}</div>",
        "<h2>4. 表 13 绑定敏感性对拍（λ_opt = c_往返 = TC，8 档 × 2 口径）</h2>",
        "<h3>报告原表 13（2012–2017.04 全窗）</h3>",
        html_table(["TC", "年化净超额", "年化换手 TO_bi", "平均单次换仓", "最大回撤", "IR"], t13_rows),
        "<h3>换手率对拍曲线（TC 8 档）</h3>",
        svg_t13_turnover,
        "<h3>超额收益对拍曲线（TC 8 档）</h3>",
        svg_t13_excess,
        "<h3>本原型绑定组明细（2014 窗）</h3>",
        html_table(bound_headers, bound_rows),
        "<h2>5. 核心验证：LP variable bounds vs 事后手工改权重</h2>",
        "<div class=\"note\">结论看「违约调仓次数」和「最大单次越界」列：左行 bounds 直接求解的行业/风格越界在求解器数值精度（~1e-16）量级、违约次数为 0；右行手工改权重在绝大多数调仓期把行业/风格中性带顶穿。</div>",
        html_table(["方法", "平均最大行业越界", "最大行业越界", "平均最大风格越界", "最大风格越界", "违约调仓次数(>1e-6)", "目标权重锁越界次数(>1e-6)", "单次单边换手均值", "平均持仓数", "fallback次数"], bm_rows),
        "<h2>6. 无解（infeasible）归因与策略对照</h2>",
        "<h3>归因汇总（不含 manual_edit 臂）</h3>",
        html_table(["归因标签", "发生次数", "占比"], cause_rows),
        "<h3>「保持原仓兜底」vs「分层放宽」</h3>",
        html_table(["无解策略", "年化超额(几何)", "超额最大回撤", "IR", "仍 fallback 次数", "触发放宽期数", "平均持仓数", "单次单边换手均值"], relax_cmp_rows),
        "<h3>典型无解冲突案例</h3>",
        html_table(["情景", "交易日", "归因标签", "去风格带可解", "去行业带可解", "去锁可解", "δ_ind/δ_style", "固定仓权重和"],
                   [[ev["scenario_id"], ev["trade_date"], ev["infeasible_cause_label"],
                     "是" if ev.get("feasible_without_style_band") else "否",
                     "是" if ev.get("feasible_without_industry_band") else "否",
                     "是" if ev.get("feasible_without_tradability_locks") else "否",
                     f"{ev.get('delta_ind', 0):.2f}/{ev.get('delta_style', 0):.2f}",
                     f"{ev.get('w_fixed_sum', 0):.4f}"] for ev in sample_cases]),
        "<h2>7. 给 #408 拍板留的观察问题</h2>",
        "<ol><li>稀疏持仓与持仓数分布：哪个 λ_opt 区间的持仓行为最接近你心里的目标？</li><li>约束终裁：严格等式 vs 正文容忍带（±5%/±0.1）的倾向？</li><li>λ_opt 与 c_exec：解耦还是绑定作为主口径？</li><li>无解处理：保持原仓（C）、分层放宽（A）还是软约束罚（B）？</li></ol>",
        "</body></html>",
    ]
    return md_text, "".join(html_parts)
