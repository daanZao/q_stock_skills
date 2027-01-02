"""T7 (#469) factor_research_report/v2 报告渲染、独立重算门禁与原子发布（Spec 02 §4.9–4.10）。"""

from __future__ import annotations

import json
import math
import os
import shutil
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import numpy as np
import polars as pl

from qstock_factor import constants
from qstock_factor.domain import contracts
from qstock_factor.errors import FactorCliError
from qstock_factor.store.holdout import append_output_index_entry
from qstock_factor.store.runs import (
    resolve_store_root,
    sha256_file,
    utc_now_iso,
    write_json_atomic,
    write_receipt,
    write_run_manifest,
)

# Spec 02 §4.9.3 强制固定小节标题与动态幸存者句（保留两个常量供下游/测试引用）
SURVIVOR_TEXT_WITHOUT_DELISTED = (
    "「剔除已退市股使纯多头反转类结论偏乐观（2012–2015 截面缺失约 7%–9.2%）」。\n"
    "「当前存活 Universe 近似回测」：对短周期反转/超跌多头 Top-N 的超额收益、IC/IR 与回撤指标方向性偏乐观，"
    "对动量类多空 `Top−Bottom` 价差方向偏压缩。\n"
    "本结果**不得表述为无幸存者偏差的全 A 历史检验**。"
)
SURVIVOR_TEXT_WITH_DELISTED = (
    "本结果已并入退市 staging 快照覆盖的在市历史退市股；按当前可核对名单估计的残余年度缺失比例与缺失 stock-days "
    "见 `universe_disclosure`。本结果在 Universe 层面较纯存活样本更接近历史在市 A 股池，但仍非严格双时态 PIT"
)

LAYER_TABLE_TITLE = "## 口径分层表（#406 五层）"

# #406 五层口径分层表：① 报告主裁决 ② 自研对照 ③ AP ic_only ④ AP preprocess_sensitivity ⑤ AP quantile_html
LAYER_TABLE_ROWS: tuple[tuple[str, str, str, str, str], ...] = (
    ("① 报告主裁决", "自研行业正交 Pearson / f_k / IR_report（39 列 X_industry 无截距投影）", "行业正交残差未在 Step1 二次风格正交；IR_report=√d·IR_std", "主裁决唯一来源", "不以辅助指标翻案"),
    ("② 自研对照", "RankIC/RankICIR、平均秩自相关、raw_resid（report_literal_raw_resid）、R_cc close 对照", "同为自研公式复算", "自研口径对照", "解释口径差异，不替代主裁决"),
    ("③ AP ic_only", "AlphaPurify ic_only（open, fac_shift=1）隔离子进程 IC 辅助", "与自研 RankIC 在共同非 NaN 标签日比对", "外部实现对照", "超时/不可用降级，不阻塞主报告"),
    ("④ AP preprocess_sensitivity", "白名单预处理敏感性（mean_std/iqr/mad/zscore/robust_zscore/rank）与受限 multiOLS", "mad 未乘 1.4826；multiOLS 需 X_style 已物化", "辅助敏感性", "缺 X_style 输出 null + skipped_reason"),
    ("⑤ AP quantile_html", "AP 完整 run() 分层 HTML（4 子 sheet）与收益统计", "cost_assumptions 显式声明；research_diagnostic_only_not_lp_nav", "辅助诊断", "不是 LP 净值，不作主验收"),
)

SERIES_PRIMARY_KEYS: dict[str, list[str]] = {
    "series/factor_returns_daily.parquet": ["trade_date", "factor_id", "horizon_d", "return_price_basis", "residual_scale_mode"],
    "series/alpha_ic_daily.parquet": ["trade_date", "model_kind", "horizon_d", "return_price_basis", "residual_scale_mode"],
    "series/topn_ic_daily.parquet": ["trade_date", "curve_kind", "sort_key", "horizon_d", "factor_count", "factor_set_manifest_hash"],
    "series/factor_autocorr_daily.parquet": ["trade_date", "factor_id", "lag_bars", "source"],
    "series/factor_return_corr_matrix.parquet": ["factor_id", "peer_factor_id", "horizon_d", "residual_scale_mode"],
    "series/ap_aux_ic_daily.parquet": ["trade_date", "factor_id", "horizon_d", "metric_kind", "source"],
}

RECOMPUTE_METHOD = "independent_disk_parquet_reaggregation_v1"


def _survivor_with_text(u: Mapping[str, Any]) -> str:
    ref = u.get("delisted_staging_ref") or {}
    sha = ref.get("sha256") if isinstance(ref, Mapping) else None
    sha_str = sha or "null（未提供 SHA）"
    base = (
        f"「本结果已并入退市 staging 快照 `{sha_str}` 覆盖的在市历史退市股；按当前可核对名单估计的残余年度缺失比例"
        "与缺失 stock-days 见 `universe_disclosure`。本结果在 Universe 层面较纯存活样本更接近历史在市 A 股池，"
        "但仍非严格双时态 PIT（行业 vintage、非 PIT qfq 锚、外部财务重述与摘牌残值假设限制见下），"
        "不得表述为完全无偏的 PIT 全 A 历史检验。」"
    )
    ratios = u.get("delisted_missing_ratio_by_year") or {}
    nonzero = {k: v for k, v in ratios.items() if isinstance(v, (int, float)) and v != 0}
    if nonzero:
        y, r = max(nonzero.items(), key=lambda kv: kv[1])
        base += f"\n残余最大年度缺失率：{y} 年 {r:.4%}（明细见 `universe_disclosure.delisted_missing_ratio_by_year`）。"
    return base


def _survivor_block(u: Mapping[str, Any]) -> str:
    if u.get("universe_includes_delisted"):
        return _survivor_with_text(u)
    return SURVIVOR_TEXT_WITHOUT_DELISTED + "\n（中证500 `000905` 点位序列本身无缺口，但基准成分/权重代理与滞后漂移局限另行披露。）"


def _fmt(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, float):
        return f"{v:.6g}"
    return str(v)


def render_report_markdown(metrics: Mapping[str, Any]) -> str:
    ident = metrics["identity"]
    tsc = metrics["time_and_sample_contract"]
    u = metrics["universe_disclosure"]
    h = metrics["holdout"]
    prov = metrics["provenance_and_audit"]
    survivor = _survivor_block(u)
    non_default = ident.get("approval_status_snapshot") != "approved_default"

    lines: list[str] = [
        "# 因子研究报告",
        "",
        "## 头部披露块",
        "",
        f"- schema_version=`{metrics['schema_version']}`，report_id=`{metrics['report_id']}`，created_at=`{metrics.get('created_at')}`",
        f"- 因子集 `{ident['factor_set_id']}` v{ident['factor_set_version']}`，factor_set_manifest_hash（即清单 manifest_hash）=`{ident['factor_set_manifest_hash']}`，approval_status 快照=`{ident['approval_status_snapshot']}`",
        f"- formula_version=`{ident['formula_version']}`，formula_set_hash=`{ident['formula_set_hash']}`，risk_model_version=`{ident['risk_model_version']}`，universe_rule_version=`{ident['universe_rule_version']}`",
        f"- input_data_version=`{ident['input_data_version']}`，research_config_hash=`{ident['research_config_hash']}`，residual_scale_mode=`{ident['residual_scale_mode']}`（winsorize_mean_3sd={ident['winsorize_mean_3sd']}）",
        f"- 口径参数：return_price_basis=`{tsc['return_price_basis_primary']}`（辅 `{tsc['return_price_basis_secondary']}`），execution_lag_open_bars={tsc['execution_lag_open_bars']}，holding_bars 主={tsc['holding_bars_primary']}，d_main={tsc['d_main']}（并列 d=1），单因子 horizons={tsc['single_factor_horizons']}",
        f"- 截面门禁 min_cross_section_n={tsc['min_cross_section_n']}，min_joint_residual_df={tsc['min_joint_residual_df']}，factor_return_lookback_T={tsc['factor_return_lookback_T']}，warmup_max_missing_slots={tsc['warmup_max_missing_slots']}",
        f"- step1_neutralization_matrix=`{tsc['step1_neutralization_matrix']}`（行业正交残差未在 Step1 二次风格正交），rebalance_phase_anchor_date=`{tsc['rebalance_phase_anchor_date']}`，递推锚 recursion.anchor_date=`{(metrics.get('provenance_and_audit', {}).get('run_manifest_ref') or {}) if isinstance(prov.get('run_manifest_ref'), str) else (metrics.get('recursion_anchor_date') or tsc['rebalance_phase_anchor_date'])}`",
        f"- as_of_trade_date=`{tsc['as_of_trade_date']}`，full_joint_factor_return_start=`{tsc.get('full_joint_factor_return_start')}`，first_predictable_trade_date=`{tsc.get('first_predictable_trade_date')}`",
        f"- 窗口诊断（末信号日或当前契约）：window_calendar_span={tsc.get('window_calendar_span')}，valid_factor_return_days={tsc.get('valid_factor_return_days')}",
        f"- 样本窗口：dev_repro={tsc['sample_windows']['dev_repro']['start']}..{tsc['sample_windows']['dev_repro']['end']}，selection={tsc['sample_windows']['selection']['start']}..{tsc['sample_windows']['selection']['end']}",
        f"- Holdout：holdout_state=`{h['holdout_state']}`，window={h['window_start']}..{h['window_end']}，holdout_access_mode=`{h['holdout_access_mode']}`，holdout_metrics_included={h['holdout_metrics_included']}，unseal_id={h.get('unseal_id')}",
        f"- {h.get('holdout_sealed_notice')}",
        "- 价格尺度政策 `input_base_400_v1`；27 DELTA as-of-t 已按信号日截面闭合；非投资建议（仅研究复现与诊断用途）。",
        f"- ap_consistency_status：`{metrics.get('ap_consistency_status')}`",
        "",
        survivor,
        "",
    ]
    if h["holdout_state"] == "broken":
        lines += ["> **Holdout 已破封，不再构成未触碰样本外证据**", ""]
    if h.get("global_holdout_state_note"):
        lines += [f"> **全局红字说明**：{h['global_holdout_state_note']}", ""]
    if non_default:
        lines += ["**非默认候选清单**：本次评估的 Factor Set Manifest 非 `approved_default`（或 local_screened 候选），结果不得当作已批准默认配方。", ""]

    # 2. 报告对齐主口径章
    lines += ["## 报告对齐主口径", ""]
    lines.append("### 单因子 Factor Return 与 IR（d=1..5）")
    lines.append("")
    for w in ("dev_repro", "selection"):
        blk = metrics["by_sample_split"].get(w)
        lines.append(f"#### 窗口 `{w}` 单因子表")
        lines.append("")
        lines.append("| factor_id | horizon_d | f_k 均值(日) | IR_report | IR_std | 年化收益(report) | N_eff | skip 计数 |")
        lines.append("|---|---|---|---|---|---|---|---|")
        if isinstance(blk, Mapping):
            for r in blk.get("single_factor") or []:
                lines.append(
                    f"| {r.get('factor_id')} | {r.get('horizon_d')} | {_fmt(r.get('factor_return_mean_daily'))} | "
                    f"{_fmt(r.get('factor_ir_report'))} | {_fmt(r.get('factor_ir_std_scale'))} | {_fmt(r.get('factor_return_ann_report'))} | "
                    f"{r.get('n_eff')} | {r.get('n_skipped') or 0} |"
                )
    lines += [
        "",
        "### 与报告表 7/8/9/10 参考值并排（同方法论对拍，不承诺复刻）",
        "",
        f"参考值：表 7 年化 `{metrics.get('single_factor_table_reference', {}).get('report_table7_ann')}`，表 8 IR `{metrics.get('single_factor_table_reference', {}).get('report_table8_ir')}`，相关均值参考 `-0.0057`（|corr|<0.1 参考 `94%`）。",
        "`report_literal_comparison`（raw_resid / R_cc 字面口径）并置于各窗口 `metrics.json` 中：",
    ]
    for w in ("dev_repro", "selection"):
        blk = metrics["by_sample_split"].get(w) or {}
        rlc = blk.get("report_literal_comparison") if isinstance(blk, Mapping) else {}
        lines.append(f"- `{w}`：`report_literal_raw_resid` 对照条目数 {len((rlc or {}).get('single_factor') or [])}，摘要 `{json.dumps(_to_jsonable(rlc), ensure_ascii=False)[:400]}`")

    lines += ["", "### Alpha Model IC 与 IC/IR 结论段", ""]
    for w in ("dev_repro", "selection"):
        blk = metrics["by_sample_split"].get(w) or {}
        am = blk.get("alpha_model") or {}
        hz_map = {int(x["horizon_d"]): x for x in am.get("horizons") or []}
        lines.append(f"#### 窗口 `{w}`（d_main=2 主行，d=1 对拍）")
        lines.append("")
        lines.append("| horizon_d | IC 均值 | IC 标准差 | TStat | 胜率 | T_obs |")
        lines.append("|---|---|---|---|---|---|")
        for d in (2, 1):
            r = hz_map.get(d) or {}
            lines.append(f"| {d} | {_fmt(r.get('model_ic_mean'))} | {_fmt(r.get('model_ic_std'))} | {_fmt(r.get('model_ic_tstat_report'))} | {_fmt(r.get('model_ic_win_rate'))} | {r.get('t_obs')} |")
        lines.append("")
    lines.append(survivor)
    lines.append("")

    lines += ["### Top-N 曲线（report_insample_topn 与 rolling_topn 分列）", ""]
    for w in ("dev_repro", "selection"):
        blk = metrics["by_sample_split"].get(w) or {}
        trows = blk.get("topn") or [] if isinstance(blk, Mapping) else []
        for sk in ("factor_ir_report", "abs_factor_ir_report"):
            for ck in ("report_insample_topn", "rolling_topn"):
                sub = [t for t in trows if t.get("sort_key") == sk and t.get("curve_kind") == ck]
                if not sub:
                    continue
                lines.append(f"- `{w}` / `{ck}`（sort_key=`{sk}`，in_sample_selection={sub[0].get('in_sample_selection')}）：")
                for t in sub:
                    lines.append(
                        f"  - N={t.get('factor_count')}：IC 均值={_fmt(t.get('model_ic_mean'))}，ic_tstat={_fmt(t.get('ic_tstat'))}，"
                        f"ic_win_rate={_fmt(t.get('ic_win_rate'))}，t_obs={t.get('t_obs')}，skip={t.get('skip_reason')}"
                    )
    lines += ["", survivor, ""]

    lines.append("### 因子收益两两相关分布")
    lines.append("")
    for w in ("dev_repro", "selection"):
        blk = metrics["by_sample_split"].get(w) or {}
        cd = blk.get("corr_distribution", {}) if isinstance(blk, Mapping) else {}
        lines.append(f"- `{w}`：有效对 {cd.get('pairwise_pairs_valid')} / 总对 {cd.get('pairwise_pairs_total')}，均值相关 {_fmt(cd.get('mean_pairwise_corr'))}（报告参考 -0.0057），|corr|<0.1 占比 {_fmt(cd.get('abs_corr_lt_0_1_ratio'))}（参考 94%）")
    lines.append("")

    # 3. 独立稳健推断并列章
    lines += [
        "## 独立稳健推断并列",
        "",
        "报告对齐值主复现与排序；稳健推断并列参考，不作单一硬门禁（本地候选硬门禁仅见 `local_screen_abs_ir_v1` 规则段）。",
        "",
    ]
    for w in ("dev_repro", "selection"):
        blk = metrics["by_sample_split"].get(w) or {}
        inf = blk.get("inference_robust") or {} if isinstance(blk, Mapping) else {}
        entries = inf.get("entries") or []
        lines.append(f"- `{w}`：并列推断条目 {len(entries)} 条（每条含 L_NW 与 d-1 双带宽 HAC t/p、非重叠相位 t 中位/最小/最大与 BH 全局/窗内 q，完整字段见 metrics.json）")
        if entries:
            e0 = entries[0]
            lines.append(
                f"  - 示例：factor={e0.get('factor_id')} d={e0.get('horizon_d')} t_hac_nw={_fmt(e0.get('t_hac_nw'))} "
                f"t_hac_lag_dminus1={_fmt(e0.get('t_hac_lag_dminus1'))} nonoverlap_t_median={_fmt(e0.get('nonoverlap_t_median'))} "
                f"bh_qvalue_within_d={_fmt(e0.get('bh_qvalue_within_d'))} bh_qvalue_global={_fmt(e0.get('bh_qvalue_global'))}"
            )
    lines.append("")

    # 4. 口径分层表 + 辅助研究章
    lines += [LAYER_TABLE_TITLE, "", "| 层级 | 口径 | 截面处理与说明 | 主/辅定位 | 结论纪律 |", "|---|---|---|---|---|"]
    for row in LAYER_TABLE_ROWS:
        lines.append("| " + " | ".join(row) + " |")
    lines += [
        "",
        "### 辅助研究表（仅辅助披露，不作主判据）",
        "",
        f"- ap_consistency_status：`{metrics.get('ap_consistency_status')}`；所有 discrepancy_reason != \"none\" 的差异解释见下与各窗口 auxiliary.ap_ic_only。",
    ]
    for w in ("dev_repro", "selection"):
        blk = metrics["by_sample_split"].get(w) or {}
        aux = blk.get("auxiliary") or {} if isinstance(blk, Mapping) else {}
        ap = aux.get("ap_ic_only") or {}
        lines.append(f"- `{w}` auxiliary.ap_ic_only：status=`{ap.get('status', 'skipped')}`，skipped_reason=`{ap.get('skipped_reason')}`，degradation_kind=`{ap.get('degradation_kind')}`")
        expl = aux.get("ap_discrepancy_explanations") or []
        for e in expl:
            lines.append(f"  - 差异解释：`{w}` {e}")

        # 39 行业 IC 表（固定列出 39 行；若辅助块内另给完整 industry_ic 列表则取均值展示）
        lines += ["", f"#### `{w}` 39 行业 IC 表", "", "| industry_code | industry_rank_ic_mean | t_obs | mean_stock_share |", "|---|---|---|---|"]
        ic_rows = {r.get("industry_code"): r for r in (aux.get("industry_ic") or []) if isinstance(r, Mapping)}
        for code in constants.INDUSTRY_39:
            r = ic_rows.get(code) or {}
            lines.append(f"| {code} | {_fmt(r.get('industry_rank_ic_mean'))} | {r.get('t_obs', 0)} | {_fmt(r.get('mean_stock_share'))} |")

        ps = aux.get("preprocess_sensitivity") or {}
        lines += [
            "",
            f"- 预处理敏感性 preprocess_sensitivity：白名单 {ps.get('whitelist', list(aux.get('preprocess_whitelist') or []))}，multiOLS skipped_reason=`{ps.get('skipped_reason')}`。",
            "- **mad 口径披露**：AP `mad` 使用未乘 1.4826 的原始 MAD（`median±3*MAD`），未乘 1.4826 归一化系数；禁用方法见 `preprocess_sensitivity.disabled_methods`。",
        ]
        qt = aux.get("quantile_html") or {}
        lines.append(f"- quantile_html：enabled={qt.get('enabled')}，skipped_reason={qt.get('skipped_reason')}，水印 `research_diagnostic_only_not_lp_nav`。")
        for fid, fval in (qt.get("factors") or {}).items():
            for fname in (fval.get("files") or {}):
                rel = f"auxiliary/ap_quantile/{fid}/{fname}"
                lines.append(f"  - `{fid}` 候选分层 HTML（仅辅助诊断）：[{fname}]({rel}) —— research_diagnostic_only_not_lp_nav")

    # 5. 分年度结果章
    lines += ["", "## 分年度结果", "", "| year | 样本标记 | 摘要 |", "|---|---|---|"]
    for y in sorted((metrics.get("by_year") or {}).keys()):
        lines.append(f"| {y} | {('unsealed_once' if int(y) >= 2022 else 'pre_holdout')} | {_fmt(metrics['by_year'][y].get('model_ic_mean_d2')) if isinstance(metrics['by_year'][y], Mapping) else _fmt(metrics['by_year'][y])} |")

    # 6. Universe 与幸存者偏差披露 + 工件索引 + 独立重算校验结论
    lines += [
        "",
        "## Universe 与幸存者偏差披露",
        "",
        survivor,
        "",
        f"- 实测 universe_includes_delisted=`{u.get('universe_includes_delisted')}`（与 Manifest 目标不符时在 provenance 披露警告），delisted_staging_ref=`{u.get('delisted_staging_ref')}`，universe_rule_version=`{u.get('universe_rule_version')}`",
        f"- bj_excluded_count={u.get('bj_excluded_count')}，suspended_excluded_stock_days={u.get('suspended_excluded_stock_days')}，is_st_locf_share={_fmt(u.get('is_st_locf_share'))}，input_snapshot_as_of_date=`{u.get('input_snapshot_as_of_date')}`",
        f"- missing_stock_days_estimate={u.get('missing_stock_days_estimate')}，missing_stock_days_basis=`{u.get('missing_stock_days_basis')}`，n_stocks_by_year=`{u.get('n_stocks_by_year')}`",
        f"- 非 PIT / 局限披露：{'；'.join(u.get('non_pit_disclosure') or [])}；本结果不构成投资建议。",
        "",
        "### 工件索引（相对路径、行数、SHA256）",
        "",
        "| 文件 | 行数 | SHA256 |",
        "|---|---|---|",
    ]
    for sf in prov.get("series_files") or []:
        lines.append(f"| `{sf.get('path')}` | {sf.get('rows')} | `{sf.get('sha256')}` |")
    rc = prov.get("recompute_check") or {}
    lines += [
        "",
        "### 独立重算校验结论",
        "",
        (f"- recompute_check.passed=`{rc.get('passed')}`（method=`{rc.get('method')}`，tolerance={rc.get('tolerance')}），"
        f"max_abs_diff：factor_ir_report={rc.get('max_abs_diff_factor_ir_report')}，model_ic_mean={rc.get('max_abs_diff_model_ic_mean')}，"
        f"model_ic_tstat={rc.get('max_abs_diff_model_ic_tstat')}，win_rate={rc.get('max_abs_diff_win_rate')}。"),
        "",
    ]
    return "\n".join(lines)


def _to_jsonable(obj: Any) -> Any:
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, (float, np.floating)):
        f = float(obj)
        return f if math.isfinite(f) else None
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, Mapping):
        return {str(k): _to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, np.ndarray)):
        return [_to_jsonable(v) for v in obj]
    return str(obj)


def _window_date_filter(df: pl.DataFrame, w_start: str, w_end: str) -> pl.DataFrame:
    col = pl.col("trade_date").cast(pl.String).str.slice(0, 10)
    return df.filter((col >= w_start) & (col <= w_end))


def _finite_series(vals: list[Any]) -> np.ndarray:
    arr = np.asarray([v for v in vals if v is not None and math.isfinite(float(v))], dtype=float)
    return arr


def run_recompute_check(report_dir: Path | str) -> dict[str, Any]:
    """独立从磁盘 Parquet 与 metrics.json 重算汇总（不复用计算期内存对象）。"""
    rdir = Path(report_dir)
    out: dict[str, Any] = {
        "performed": True,
        "method": RECOMPUTE_METHOD,
        "max_abs_diff_factor_ir_report": 0.0,
        "max_abs_diff_model_ic_mean": 0.0,
        "max_abs_diff_model_ic_tstat": 0.0,
        "max_abs_diff_win_rate": 0.0,
        "tolerance": 1e-10,
        "passed": False,
    }
    mp = rdir / "metrics.json"
    fr_p = rdir / "series" / "factor_returns_daily.parquet"
    ic_p = rdir / "series" / "alpha_ic_daily.parquet"
    tn_p = rdir / "series" / "topn_ic_daily.parquet"
    if not (mp.is_file() and fr_p.is_file() and ic_p.is_file() and tn_p.is_file()):
        return out
    doc = json.loads(mp.read_text(encoding="utf-8"))
    fr_df = pl.read_parquet(fr_p)
    ic_df = pl.read_parquet(ic_p)
    tn_df = pl.read_parquet(tn_p)
    tsc = doc.get("time_and_sample_contract") or {}
    primary_basis = tsc.get("return_price_basis_primary") or "next_open_to_next_open"

    d_ir = d_icm = d_ict = d_win = 0.0
    windows = {"dev_repro": constants.DEV_REPRO_WINDOW, "selection": constants.SELECTION_WINDOW}
    for w, wr in windows.items():
        blk = (doc.get("by_sample_split") or {}).get(w)
        if not isinstance(blk, dict):
            continue
        fr_w = _window_date_filter(fr_df, wr["start"], wr["end"])
        ic_w = _window_date_filter(ic_df, wr["start"], wr["end"])
        tn_w = _window_date_filter(tn_df, wr["start"], wr["end"])

        expected_sf_keys = set()
        for r in fr_w.iter_rows(named=True):
            if r.get("skip_reason") is None and r.get("f_k") is not None:
                expected_sf_keys.add((str(r.get("factor_id")), int(cast(Any, r.get("horizon_d")))))
        reported_sf_keys = {
            (str(r.get("factor_id")), int(r.get("horizon_d"))) for r in (blk.get("single_factor") or [])
        }
        # 允许覆盖键集合是完整 Parquet 键集合的子集（部分因子跳过时以 skip_reason 或 null IR 条目声明）
        if not reported_sf_keys.issubset(expected_sf_keys):
            return out
        for row in blk.get("single_factor") or []:
            d_h = int(row.get("horizon_d"))
            sub_f = fr_w.filter(
                (pl.col("factor_id") == row.get("factor_id")) & (pl.col("horizon_d") == d_h)
            )
            if "return_price_basis" in sub_f.columns:
                sub_f = sub_f.filter(pl.col("return_price_basis") == primary_basis)
            vals = _finite_series(sub_f["f_k"].to_list()) / float(d_h)
            ir_re = None
            if vals.size >= 2:
                sd = float(np.std(vals, ddof=1))
                if sd > 1e-15:
                    ir_re = math.sqrt(252.0) * float(np.mean(vals)) / sd
            d_ir = max(d_ir, _safe_diff(row.get("factor_ir_report"), ir_re))

        hz_list = (blk.get("alpha_model") or {}).get("horizons") or []
        for hrow in hz_list:
            d_h = int(hrow["horizon_d"])
            sub_ic = ic_w.filter(pl.col("horizon_d") == d_h)
            if "model_kind" in sub_ic.columns:
                sub_ic = sub_ic.filter(pl.col("model_kind") == "full_set_joint")
            vals = _finite_series(sub_ic["ic_pearson"].to_list())
            mean_v, t_v, win_v = _ic_scalars(vals)
            d_icm = max(d_icm, _safe_diff(hrow.get("model_ic_mean"), mean_v))
            d_ict = max(d_ict, _safe_diff(hrow.get("model_ic_tstat_report"), t_v))
            d_win = max(d_win, _safe_diff(hrow.get("model_ic_win_rate"), win_v))

        # Top-N 每 N 的 ic_tstat 独立重算（并入 model_ic_tstat 差值）
        tn_groups: dict[tuple[Any, ...], list[Any]] = {}
        for r in tn_w.iter_rows(named=True):
            key = (str(r.get("curve_kind")), str(r.get("sort_key") or "factor_ir_report"), int(cast(Any, r.get("horizon_d"))), int(cast(Any, r.get("factor_count"))))
            tn_groups.setdefault(key, []).append(r.get("ic_pearson"))
        reported_tn_keys = {
            (str(t.get("curve_kind")), str(t.get("sort_key") or "factor_ir_report"), int(t.get("horizon_d") or 2), int(t["factor_count"]))
            for t in (blk.get("topn") or [])
        }
        if not reported_tn_keys.issubset(set(tn_groups.keys())):
            return out
        for trow in blk.get("topn") or []:
            key = (str(trow.get("curve_kind")), str(trow.get("sort_key") or "factor_ir_report"), int(trow.get("horizon_d") or 2), int(trow["factor_count"]))
            vals = _finite_series(tn_groups.get(key, []))
            _, t_v, _ = _ic_scalars(vals)
            t_expect = trow.get("ic_tstat", trow.get("model_ic_tstat_report"))
            d_ict = max(d_ict, _safe_diff(t_expect, t_v))

    for out_key, v in (
        ("max_abs_diff_factor_ir_report", d_ir),
        ("max_abs_diff_model_ic_mean", d_icm),
        ("max_abs_diff_model_ic_tstat", d_ict),
        ("max_abs_diff_win_rate", d_win),
    ):
        out[out_key] = v if math.isfinite(v) else None
    all_finite = all(math.isfinite(x) for x in (d_ir, d_icm, d_ict, d_win))
    out["passed"] = bool(all_finite and max(d_ir, d_icm, d_ict, d_win) < 1e-10)
    return out


def _ic_scalars(vals: np.ndarray) -> tuple[float | None, float | None, float | None]:
    n = vals.size
    if n == 0:
        return None, None, None
    mean_v = float(np.mean(vals))
    win_v = float(np.sum(vals > 0.0)) / float(n)
    t_v = None
    if n >= 2:
        sd = float(np.std(vals, ddof=1))
        if sd >= 1e-15:
            t_v = mean_v / (sd / math.sqrt(float(n)))
    return mean_v, t_v, win_v


def _safe_diff(a: float | None, b: float | None) -> float:
    if a is None and b is None:
        return 0.0
    if a is None or b is None:
        return float("inf")
    return abs(float(a) - float(b))


def write_research_report(
    store_root: Path | str | None,
    run_id: str,
    *,
    metrics: Mapping[str, Any],
    series_frames: Mapping[str, pl.DataFrame],
    input_files: list[dict[str, Any]] | None = None,
    run_manifest: Mapping[str, Any] | None = None,
    on_published: Callable[[Path], None] | None = None,
    _after_write_hook: Callable[[Path], None] | None = None,
    receipt_extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    root = resolve_store_root(store_root, for_write=True)
    reports_root = root / "reports"
    reports_root.mkdir(parents=True, exist_ok=True)
    final_dir = reports_root / run_id
    tmp_dir = reports_root / f".tmp-{run_id}"
    if final_dir.exists():
        raise FactorCliError("factor_set_version_conflict", f"报告目录已存在（不可变发布）: {final_dir}")
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=False)

    m_clean: dict[str, Any] = _to_jsonable(dict(metrics))
    if not isinstance(m_clean.get("created_at"), str) or not m_clean["created_at"]:
        m_clean["created_at"] = utc_now_iso()
    prov = m_clean.setdefault("provenance_and_audit", {})
    prov["input_files"] = _to_jsonable(input_files or prov.get("input_files") or [])
    series_rel = sorted(series_frames.keys())
    prov["series_files"] = []
    prov["recompute_check"] = {
        "performed": True, "method": RECOMPUTE_METHOD,
        "max_abs_diff_factor_ir_report": None, "max_abs_diff_model_ic_mean": None,
        "max_abs_diff_model_ic_tstat": None, "max_abs_diff_win_rate": None,
        "tolerance": 1e-10, "passed": True,
    }

    try:
        for rel, frame in series_frames.items():
            out_p = tmp_dir / rel
            out_p.parent.mkdir(parents=True, exist_ok=True)
            frame.write_parquet(out_p)

        (tmp_dir / "report.md").write_text(render_report_markdown(m_clean), encoding="utf-8")
        write_json_atomic(tmp_dir / "metrics.json", m_clean, exclusive=False)

        if _after_write_hook is not None:
            _after_write_hook(tmp_dir)

        rc1 = run_recompute_check(tmp_dir)
        if not rc1["passed"]:
            raise FactorCliError("recompute_check_failed", f"recompute_check 未通过，拒绝发布: {json.dumps(rc1, ensure_ascii=False)}")

        series_meta = [
            {
                "path": rel,
                "rows": int(series_frames[rel].height),
                "sha256": sha256_file(tmp_dir / rel),
                "primary_key": SERIES_PRIMARY_KEYS.get(rel, []),
            }
            for rel in series_rel
        ]
        prov["series_files"] = series_meta
        prov["recompute_check"] = rc1
        if prov.get("run_manifest_ref") is None:
            prov["run_manifest_ref"] = {"path": f"runs/{run_id}/run_manifest.json"}
        write_json_atomic(tmp_dir / "metrics.json", m_clean, exclusive=False)

        rc2 = run_recompute_check(tmp_dir)
        if not rc2["passed"]:
            raise FactorCliError("recompute_check_failed", "最终 metrics.json 落盘后重算不一致，拒绝发布")
        prov["recompute_check"] = rc2
        write_json_atomic(tmp_dir / "metrics.json", m_clean, exclusive=False)

        errs = contracts.validate_metrics(m_clean)
        if errs:
            raise FactorCliError("recompute_check_failed", f"metrics.json 未通过 schema/交叉校验: {errs[:6]}")
        (tmp_dir / "report.md").write_text(render_report_markdown(m_clean), encoding="utf-8")
        m_final_text = (tmp_dir / "metrics.json").read_text(encoding="utf-8")
        if "NaN" in m_final_text or "Infinity" in m_final_text or "exposure_attribution" in m_final_text:
            raise FactorCliError("recompute_check_failed", "metrics.json 文本含 NaN/Infinity 字面量或禁用键")

        receipt = {
            "run_id": run_id,
            "kind": "research",
            "status": "ok",
            "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "report_dir": f"reports/{run_id}",
            "metrics_sha256": sha256_file(tmp_dir / "metrics.json"),
            "report_md_sha256": sha256_file(tmp_dir / "report.md"),
            "series_files": series_meta,
            "recompute_check_passed": True,
        }
        if receipt_extra:
            receipt.update(_to_jsonable(dict(receipt_extra)))
        write_json_atomic(tmp_dir / "receipt.json", receipt, exclusive=False)
        os.rename(tmp_dir, final_dir)
    except Exception:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    rm_doc = dict(run_manifest or {"run_id": run_id, "kind": "research"})
    rm_doc.setdefault("run_id", run_id)
    write_run_manifest(root, run_id, rm_doc)
    write_receipt(root, run_id, receipt)
    append_output_index_entry(root, {
        "run_id": run_id,
        "kind": "research",
        "artifact_type": "factor_research_report",
        "path": f"reports/{run_id}",
        "metrics_sha256": receipt["metrics_sha256"],
        "created_at": receipt["created_at"],
        "input_data_version": m_clean.get("identity", {}).get("input_data_version"),
        "factor_set_manifest_hash": m_clean.get("identity", {}).get("factor_set_manifest_hash"),
    })
    if on_published is not None:
        on_published(final_dir)
    return {
        "run_id": run_id,
        "report_dir": str(final_dir),
        "metrics_path": str(final_dir / "metrics.json"),
        "report_path": str(final_dir / "report.md"),
        "metrics_sha256": receipt["metrics_sha256"],
        "recompute_check": rc2,
    }
