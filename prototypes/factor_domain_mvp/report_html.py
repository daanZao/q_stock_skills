"""THROWAWAY PROTOTYPE (#454) self-contained HTML report (inline CSS/SVG, zero CDN)."""
from __future__ import annotations

import html
import json
from pathlib import Path

import numpy as np
import polars as pl


def esc(x) -> str:
    return html.escape(str(x))


def fmt(x, nd: int = 4) -> str:
    if x is None:
        return "—"
    try:
        if not np.isfinite(float(x)):
            return "—"
        return f"{float(x):.{nd}f}"
    except Exception:
        return esc(x)


def svg_bar_chart(rows: list[dict], value_key: str, title: str, width: int = 920) -> str:
    vals = [r[value_key] for r in rows if r.get(value_key) is not None]
    if not vals:
        return "<p>无可用数据绘图</p>"
    vmax = max([abs(v) for v in vals] + [1e-6])
    bar_h, gap = 22, 6
    left, top = 110, 30
    height = top + len(rows) * (bar_h + gap) + 30
    zero_x = left + 300
    scale = 260 / vmax
    parts = [f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg" style="max-width:100%;font-family:system-ui,sans-serif">',
             f'<text x="{left}" y="18" font-size="14" font-weight="600">{esc(title)}</text>',
             f'<line x1="{zero_x}" y1="{top}" x2="{zero_x}" y2="{height-20}" stroke="#888" stroke-width="1"/>']
    for i, r in enumerate(rows):
        v = r.get(value_key)
        y = top + i * (bar_h + gap)
        label = r.get("factor_id", "")
        if v is None:
            continue
        w = abs(v) * scale
        x = zero_x if v >= 0 else zero_x - w
        color = "#2563eb" if v >= 0 else "#dc2626"
        parts.append(f'<text x="{left-10}" y="{y+15}" text-anchor="end" font-size="12">{esc(label)}</text>')
        parts.append(f'<rect x="{x:.1f}" y="{y}" width="{max(w,0.5):.1f}" height="{bar_h}" fill="{color}" rx="3" />')
        parts.append(f'<text x="{(zero_x + w + 6) if v>=0 else (zero_x - w - 6):.1f}" y="{y+15}" text-anchor="{"start" if v>=0 else "end"}" font-size="11" fill="#333">{v:.3f}</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_line_chart(series_list: list[tuple[str, list[float], list[str]]], title: str, width: int = 920, height: int = 300) -> str:
    clean = []
    all_vals = []
    for name, vals, dates in series_list:
        pts = [(i, v) for i, v in enumerate(vals) if v is not None and np.isfinite(v)]
        if pts:
            clean.append((name, vals, dates))
            all_vals.extend(v for _, v in pts)
    if not clean or not all_vals:
        return "<p>暂无可绘制曲线</p>"
    vmin, vmax = min(all_vals), max(all_vals)
    if vmax - vmin < 1e-9:
        vmax += 1.0
    left, right, top, bottom = 60, width - 30, 30, height - 40
    colors = ["#2563eb", "#dc2626", "#059669", "#d97706", "#7c3aed", "#0891b2"]
    out = [f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg" style="max-width:100%;font-family:system-ui,sans-serif">',
           f'<text x="{left}" y="20" font-size="14" font-weight="600">{esc(title)}</text>',
           f'<line x1="{left}" y1="{top}" x2="{left}" y2="{bottom}" stroke="#999"/>',
           f'<line x1="{left}" y1="{bottom}" x2="{right}" y2="{bottom}" stroke="#999"/>']
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        yy = bottom - frac * (bottom - top)
        vv = vmin + frac * (vmax - vmin)
        out.append(f'<text x="{left-8}" y="{yy+4:.1f}" text-anchor="end" font-size="10" fill="#666">{vv:.3f}</text>')
    for idx, (name, vals, dates) in enumerate(clean):
        pts_str = []
        n = max(len(vals) - 1, 1)
        for i, v in enumerate(vals):
            if v is None or not np.isfinite(v):
                continue
            x = left + (i / n) * (right - left)
            y = bottom - ((v - vmin) / (vmax - vmin)) * (bottom - top)
            pts_str.append(f"{x:.1f},{y:.1f}")
        col = colors[idx % len(colors)]
        if pts_str:
            out.append(f'<polyline points="{" ".join(pts_str)}" fill="none" stroke="{col}" stroke-width="2"/>')
        out.append(f'<rect x="{right-180}" y="{top + 18*idx - 9}" width="10" height="10" fill="{col}"/>')
        out.append(f'<text x="{right-165}" y="{top + 18*idx}" font-size="11">{esc(name)}</text>')
    out.append(f'<text x="{left}" y="{height-10}" font-size="11" fill="#666">{esc(dates[0] if clean[0][2] else "")} → {esc(dates[-1] if clean[0][2] else "")}</text>')
    out.append("</svg>")
    return "".join(out)


def write_report_html(report_dir: Path, metrics: dict) -> None:
    top20 = metrics["single_factor_table"][:20]
    tbl_rows = []
    for i, r in enumerate(top20):
        tbl_rows.append(
            f"<tr><td>{i+1}</td><td>{esc(r['factor_id'])}</td><td>{fmt(r['factor_ir_report'],3)}</td>"
            f"<td>{fmt(r['factor_ir_std_scale'],3)}</td><td>{fmt(r['factor_return_mean_daily'],5)}</td>"
            f"<td>{fmt(r.get('rank_ic_mean_d2_aux'),4)}</td><td>{fmt(r.get('rank_icir_unannualized_aux'),3)}</td>"
            f"<td>{r['n_obs']}</td></tr>"
        )
    horizon_rows = []
    by_h = {}
    for r in metrics["single_factor_by_horizon"]:
        by_h.setdefault(r["factor_id"], {})[r["horizon_d"]] = r["factor_ir_report"]
    for fid in [r["factor_id"] for r in top20]:
        vals = by_h.get(fid, {})
        horizon_rows.append(f"<tr><td>{esc(fid)}</td>" + "".join(f"<td>{fmt(vals.get(d),3)}</td>" for d in [1, 2, 3, 4, 5]) + "</tr>")

    # Cumulative f/d curves for Top-5 from written series parquet.
    curve_series = []
    fk_path = report_dir / "series" / "single_factor_fk_daily.parquet"
    if fk_path.exists():
        fk_df = pl.read_parquet(fk_path).filter(pl.col("horizon_d") == 2)
        for r in top20[:5]:
            sub = fk_df.filter(pl.col("factor_id") == r["factor_id"]).sort("trade_date")
            vals = np.cumsum(sub["f_over_d"].to_numpy())
            curve_series.append((r["factor_id"] + " 累计日均化因子收益", vals.tolist(), sub["trade_date"].to_list()))

    mic_path = report_dir / "series" / "joint_ic_daily.parquet"
    mic_series = []
    if mic_path.exists():
        mdf = pl.read_parquet(mic_path).sort("trade_date")
        dates = mdf["trade_date"].to_list()
        ic_vals = [v for v in mdf["ic_pearson"].to_list() if v is not None]
        d_vals = [v for v in mdf["ic_pearson"].to_list()]
        # Cumulative sum treating None as 0 for display continuity, note in caption.
        cs, run = [], 0.0
        for v in d_vals:
            if v is not None:
                run += v
            cs.append(run)
        mic_series.append(("Top20 样本内合成模型累计 IC（None 期不累加）", cs, dates))

    ms = metrics["model_ic_summary"]
    ap = metrics.get("ap_auxiliary", {})
    ap_section = f"<p>AP 辅助状态：<code>{esc(ap.get('status'))}</code> — {esc(ap.get('reason') or ap.get('error') or '已完成')}</p>"
    if ap.get("status") == "ok":
        ic_rows = "".join(
            f"<tr><td>{esc(x['factor_id'])}</td><td>{esc(x.get('horizon'))}</td><td>{fmt(x.get('mean_ic'),4)}</td><td>{fmt(x.get('ir'),3)}</td></tr>"
            for x in ap.get("ic_summary", [])
        )
        links = " ".join(f'<li><a href="{esc(u)}" target="_blank">{esc(n)}</a></li>' for n, u in ap.get("html_links", []))
        ap_section += f"<h3>AP 辅助 ic_only（仅 Top-8 候选子集运行，正式契约为全量标配）</h3><table><tr><th>因子</th><th>周期</th><th>Mean RankIC</th><th>IR(未年化)</th></tr>{ic_rows}</table><h3>AP 分位诊断 Plotly HTML（Top 3）</h3><ul>{links}</ul>"

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>因子域原型报告 — #454</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;margin:0;background:#f8fafc;color:#0f172a;line-height:1.5}}
.wrap{{max-width:1080px;margin:0 auto;padding:24px}}
.banner{{background:#fff7ed;border:1px solid #fb923c;color:#9a3412;padding:14px 18px;border-radius:10px;font-weight:600;margin-bottom:20px}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px;margin:16px 0}}
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:14px}}
.card .k{{font-size:12px;color:#64748b}}.card .v{{font-size:20px;font-weight:700;margin-top:4px}}
section{{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:20px;margin-bottom:20px}}
table{{border-collapse:collapse;width:100%;font-size:13px}}
th,td{{border-bottom:1px solid #e2e8f0;padding:8px;text-align:left}}th{{background:#f1f5f9}}
code{{background:#f1f5f9;padding:2px 5px;border-radius:4px;font-size:12px;word-break:break-all}}
ul{{margin:6px 0;padding-left:20px}}
</style></head><body><div class="wrap">
<div class="banner">PROTOTYPE 原型（issue #454） · 非正式 Spec 验收 · 部分风格残差（非完整 CNE5-avail） · 36 个 VWAP 因子与 Alpha30 因缺本地输入显式排除（不填 0） · 仅用 dev_repro 窗口、未读取/评估 Holdout · 非投资建议</div>
<h1>多因子体系独立因子域：最小可运行切片报告</h1>
<div class="cards">
<div class="card"><div class="k">计算并评估的因子数</div><div class="v">{metrics['identity'].get('n_factors_evaluated', len(top20)) if 'n_factors_evaluated' in metrics['identity'] else len(metrics['single_factor_table'])} 个</div></div>
<div class="card"><div class="k">平均日度 Universe 股票数</div><div class="v">{fmt(metrics['universe_disclosure']['mean_daily_universe'],0)}</div></div>
<div class="card"><div class="k">原型 Top20 联合 IC 均值</div><div class="v">{fmt(ms.get('ic_mean'),4)}</div></div>
<div class="card"><div class="k">原型联合 IC T 统计（未NW）</div><div class="v">{fmt(ms.get('ic_tstat'),2)}</div></div>
<div class="card"><div class="k">研究阶段耗时</div><div class="v">{metrics['elapsed_seconds']:.1f}s</div></div>
<div class="card"><div class="k">独立重算校验</div><div class="v">{'PASS' if metrics['recompute_check']['passed'] else 'FAIL'}</div></div>
</div>
<section><h2>口径分层表（不要把不同口径混读）</h2>
<table><tr><th>层级</th><th>本原型使用的口径</th><th>与正式契约的差异</th></tr>
<tr><td>因子原值</td><td>冻结 #402 <code>gtja191_v1</code> 规范 AST 直接输出</td><td>非 VWAP/非 FF 的 {len(metrics['identity']['factor_ids']) if 'factor_ids' in metrics['identity'] else ''} 个可算因子；RANK 分母已应用 Universe 掩码</td></tr>
<tr><td>残差化</td><td><code>prototype_partial_style_residual</code>：39 行业 + 本地 4 风格（Beta/Momentum/Volatility/Liquidity），lstsq</td><td>缺 Size/EY/Growth/Value/Leverage 5 类 CNE5 风格；风格 z-score 用等权均值（无总市值）</td></tr>
<tr><td>单因子 IR 排序</td><td>有符号 <code>factor_ir_report = √252·mean(f/d)/std(f/d)</code>（d=2 主列）</td><td>信号按 {ms['signal_stride_trading_days']} 个交易日抽样（原型控时），截面 ≥250。<strong>注意：√252 日频年化公式用在 5 日抽样序列上会把 IR 放大 √5≈2.24 倍</strong>，故并列给出「IR÷√5」参考列（如需严格年化对照以 IR÷√5 及 RankIC 为主，正式全量逐日计算无此抽样放大）</td></tr>
<tr><td>联合模型 IC</td><td><code>{esc(ms['mode'])}</code>：Top20 样本内筛选 + 残差 IC，next-open 持有 d=2</td><td><strong>样本内选择偏差（in_sample_selection=true）</strong>；lookback 用 {ms['prototype_T_lookback_slots']} 个抽样槽替代正式逐日 T=250</td></tr>
<tr><td>AP 辅助口径</td><td>AlphaPurify 隔离 venv（打 F1–F4）直接消费 Parquet 面板</td><td>本原型只对 Top-8 跑 ic_only、Top-3 跑 quantile_html；正式拍板为 191 全量 ic_only 标配</td></tr>
</table></section>

<section><h2>单因子表现 Top 20（d=2，按有符号 IR_report 降序）</h2>
{svg_bar_chart(top20, 'factor_ir_report', 'Top 20 factor_ir_report(d=2)（蓝色正 / 红色负）')}
<table><tr><th>#</th><th>因子</th><th>IR_report(日频公式)</th><th>IR÷√5(步长折算参考)</th><th>IR_std</th><th>日均化因子收益均值</th><th>原始RankIC(辅)</th><th>RankICIR(辅)</th><th>有效日数(抽样)</th></tr>
{''.join(tbl_rows)}</table>
<h3>Top 20 在 d=1..5 上的 IR_report 周期曲线数值</h3>
<table><tr><th>因子</th><th>d=1</th><th>d=2</th><th>d=3</th><th>d=4</th><th>d=5</th></tr>{''.join(horizon_rows)}</table></section>

<section><h2>因子收益与模型 IC 走势</h2>
{svg_line_chart(curve_series, 'Top-5 因子累计日均化收益序列（仅展示，非净值）')}
{svg_line_chart(mic_series, '原型 Top20 联合模型累计 IC（样本内筛选 + 部分风格）')}</section>

<section><h2>AlphaPurify 辅助研究层</h2>{ap_section}</section>

<section><h2>强制披露、数据边界与非投资建议</h2>
<ul>
<li><strong>Identity</strong>：<code>factor_set_id = prototype_local_available_v1</code>（draft，非 approved_default，绝不叫 report191）；<code>formula_version = {esc(metrics['identity']['formula_version'])}</code>；<code>risk_model_version = {esc(metrics['identity']['risk_model_version'])}</code></li>
<li><strong>input_data_version</strong>：<code>{esc(metrics['identity']['input_data_version'])}</code></li>
<li><strong>Holdout 封存</strong>：holdout_state = <code>{esc(metrics['time_and_sample_contract']['holdout_state'])}</code>；本报告未读取或计算任何 ≥2022-01-04 的样本，max_input_date = {esc(metrics['time_and_sample_contract']['max_input_date'])}</li>
<li><strong>退市幸存者偏差</strong>：{esc(metrics['survivorship_disclosure'])}</li>
<li><strong>窗前 staging 起点偏移</strong>：正式窗前 staging 起点为 2010-12-22，本机 stock_daily_qfq 最早 2012-01-04；原型 SELF/FILTER 实际起算锚为 <code>2012-01-04</code> 并在 Run Manifest 记录。</li>
<li><strong>缺失输入显式排除</strong>：36 个引用 VWAP 的因子因 2012–2017 无精确历史复权乘数 m_t 全部置 NaN（未混用未复权 VWAP，避免 67% 尺度误差）；Alpha30 因缺 FF3 MKT/SMB/HML 输入置不可用（未填 0）。</li>
<li><strong>非 PIT 与行业 vintage</strong>：{''.join('<ul><li>'+esc(x)+'</li></ul>' for x in metrics['universe_disclosure']['non_pit_disclosure'])}</li>
<li><strong>本结果不构成投资建议</strong>，也不代表正式报告主裁决业绩或复现研报收益承诺。</li>
</ul></section>
</div></body></html>"""
    (report_dir / "report.html").write_text(doc, encoding="utf-8")


def write_markdown_summary(report_dir: Path, metrics: dict) -> None:
    top = metrics["single_factor_table"][:20]
    ms = metrics["model_ic_summary"]
    lines = [
        "# PROTOTYPE 因子研究报告摘要（#454 · 部分风格残差 · dev_repro only）",
        "",
        "> 原型口径：非完整 CNE5-avail、VWAP 36 因子与 Alpha30 显式不可用、in-sample Top20 联合 IC、未触碰 Holdout。非投资建议。",
        "",
        "## 模型 IC 摘要（原型样本内 Top20）",
        "",
        f"- mode: `{ms['mode']}`（in_sample_selection={ms['in_sample_selection']}）",
        f"- IC mean: `{fmt(ms['ic_mean'])}`, IC std: `{fmt(ms['ic_std'])}`, T: `{fmt(ms['ic_tstat'],2)}`, 胜率: `{fmt(ms['ic_win_rate'])}`, 有效观测: `{ms['t_obs']}`",
        f"- 独立重算校验 passed: `{metrics['recompute_check']['passed']}`",
        "",
        "## 单因子 IR_report(d=2) Top 20",
        "",
        "| 排名 | 因子 | IR_report | RankIC(自研辅助) | 有效抽样日 |",
        "|---|---|---|---|---|",
    ]
    lines += [f"| {i+1} | {r['factor_id']} | {fmt(r['factor_ir_report'],3)} | {fmt(r.get('rank_ic_mean_d2_aux'),4)} | {r['n_obs']} |" for i, r in enumerate(top)]
    (report_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
