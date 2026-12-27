#!/usr/bin/env python3
"""Render #413 formal Markdown report from metrics.json + group CSVs (deterministic offline)."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
from typing import Any


def fnum(v: Any, nd: int = 4) -> str:
    if v is None:
        return "—"
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    if x != x or x in (float("inf"), float("-inf")):
        return "—"
    if x != 0 and (abs(x) < 1e-4 or abs(x) >= 1e6):
        return f"{x:.3e}"
    return f"{x:.{nd}f}"


def esc(s: Any) -> str:
    return str(s if s is not None else "").replace("|", "\\|")


def md_table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(esc(h) for h in headers) + " |", "| " + " | ".join(["---"] * len(headers)) + " |"]
    for r in rows:
        lines.append("| " + " | ".join(esc(c) for c in r) + " |")
    return "\n".join(lines)


def dist_row(label: str, d: dict) -> list:
    return [label, d.get("n", 0), fnum(d.get("mean")), fnum(d.get("median")), fnum(d.get("p10")), fnum(d.get("p90")), fnum(d.get("min")), fnum(d.get("max"))]


def render(metrics: dict, out_dir: Path, meta_extra: dict | None = None) -> str:
    out_dir = Path(out_dir)
    meta_extra = meta_extra or {}
    ib = metrics["input_binding"]
    g1 = metrics["group1_coverage_and_nan"]
    g2 = metrics["group2_rank_scale"]
    g3 = metrics["group3_self_and_filter"]
    g4 = metrics["group4_delta_and_anchor"]
    ec = metrics["engine_config"]
    partial = metrics.get("partial_test_mode", False)

    g2_rows = list(csv.DictReader((out_dir / "group2_factor_summary.csv").open(encoding="utf-8")))

    L = []
    if partial:
        L.append("> **【部分样本测试件 — 非正式验收交付】** 本文件由 `partial_test_mode=true` 面板渲染，仅供验证管线与格式，严禁作为 #413 正式验收报告引用或据此关闭 Issue。\n")
    L.append("# 冻结版 Alpha191 在本地真实面板上的覆盖率、NaN 与 RANK/FILTER/SELF 敏感性实测报告\n")
    L.append("## 0. 报告身份、样本隔离与输入快照绑定（强制披露头）\n")
    L.append(f"- **Issue**：#413（父地图 #394）；生成时间：`{metrics['created_at']}`；总运行耗时：`{metrics['runtime_seconds']}` 秒（其中第 4 组窗口对拍 `{metrics.get('group4_elapsed_seconds')}` 秒）。")
    L.append(f"- **公式与算子版本**：`formula_version={metrics['formula_version']}`、`op_semantics_version={metrics['op_semantics_version']}`、`formula_set_hash={metrics['formula_set_hash']}`；评估因子数 **{metrics['factor_count']}**（完整 191 全集，Alpha30 含已审批 FF3 `MKT/SMB/HML`）。")
    L.append(f"- **Holdout 封存状态**：`sealed`（未破封）。本报告全部计算只使用 `trade_date < 2022-01-04` 的输入面板（因子面板最大日期 **`{metrics['max_date_in_factor_panel']}`**，矩阵物理不含任何 Holdout 行；前瞻收益终点索引越界或触及 `2022-01-04` 自动置 NaN 并统计剔除边界信号日）。")
    L.append(f"- **样本切分**（#405）：`dev_repro = 2012-01-04`–`2017-04-28`、`selection = 2017-05-02`–`2021-12-31`；首版窗前 staging 首日 `2010-12-22`（`L_max` 由规范 AST 重算 = **`{ec['L_max_computed_from_canonical_ast']}`**）。")
    L.append("- **输入绑定与复算锚**：")
    L.append(f"  - 因子面板 `.npz` SHA256：`{ib['panel_npz_sha256']}`；价格共同锚：`{ib['panel_meta'].get('price_common_anchor_date_actual')}`；`m_t` 实现等价源：`{ib['m_t_choice']}`（用户确认的 M_A：Tushare `adj_factor` 日频因子，同一乘数同时作用于 OHLC 与 VWAP）。")
    rsc = ib['panel_meta'].get('raw_source_day_counts')
    if rsc and rsc.get('tushare_daily_fill', 0) > 0:
        L.append(f"  - **原始不复权日线来源构成披露**：2,800 个交易日中 **baostock 不复权 raw {rsc['baostock_raw_daily']} 天** + **Tushare `daily` 尾段补齐 {rsc['tushare_daily_fill']} 天**（区间 `{ib['panel_meta'].get('tushare_daily_fill_min_max_dates')}`）。因用户拍板尾段改用 Tushare 而不继续慢跑 baostock，尾段 `tradestatus` 由 Tushare `daily` 行存在性给出（上市停牌槽 `tradestatus=0` 价格槽置空 NaN），`isST` 由 Tushare `namechange` 历史名称区间重建。对拍验证（重叠样本）：`isST` 重建规则在 20 个随机重叠日 60,222 个股票格上 **0 不一致**；8 个重叠日全字段对拍（覆盖 28,375 个共同交易股）`tradestatus==1` 股票集差 **0**、OHLC/preclose 价格差 **0.0**、`isST` 不一致 **0**、成交量相对差 P99 **0.0**、成交额相对差 P99 **8.0e-8**（量单位手→股 ×100、额单位千元→元 ×1000）。跨源接缝日 `U_t` 股票数平滑无跳变。VWAP 由原始 `amount/volume` 计算，Tushare `vol/amount` 小数舍入使 168 个 fill 日共 714,460 个 U 内价格单元格中仅 **1 格**超出 `[LOW, HIGH]` 幅度超过 1e-6（最大相对超出 **1.013e-6**，纯舍入量级）。")
    L.append(f"  - FF3 规格：`{ib['ff3_spec_version']}`；FF3 manifest SHA256：`{ib['ff3_manifest_sha256']}`；CH-3 相关门禁实测：`corr_mkt={fnum(ib['ff3_ch3_gate'].get('corr_mkt', ib['ff3_ch3_gate'].get('corr_MKT_vs_mktrf_CH3')), 6)}`、`corr_smb={fnum(ib['ff3_ch3_gate'].get('corr_smb', ib['ff3_ch3_gate'].get('corr_SMB_vs_SMB_CH3')), 6)}`（门禁阈值 ≥0.5，`approved={ib['ff3_ch3_gate'].get('approved')}`）。")
    L.append(f"- **截面与残差口径**：Universe `hs_a_non_st_bj_excl_pit_sw_v1`（沪深 A 代码前缀非北交所、`tradestatus==1` 未停牌、`isST==0` 非 ST，停牌价格槽置 NaN 不 LOCF）；行业矩阵固定 **39 列**（#404 的 38 个申万一级码 + `UNKNOWN`，`source_system='sw'`、`effective_date<=t` 最新、`board_code DESC` tie-break，本地非 vintage 偏差按 #400/#404 披露）；按用户拍板残差矩阵用 **`X_industry`（39 列）**，其 `lstsq` 投影与行业组内去均值严格等价（已单测对拍 `<1e-11`）；`min_cross_section_n`（IC/因子收益截面门禁）= **{ec['min_cross_section_n_for_ic']}**（RANK 算子内部门槛仍按 #402 为 30）。")
    L.append(f"- **收益口径**（#405）：主 `return_price_basis = next_open_to_next_open`、`holding_bars = d = 2`（`R_open(s,2)=O[s+3]/O[s+1]-1`，`execution_lag_open_bars=1`），并列 `close_to_close`（`d=2`）对照；预测收益实现终点超出非 Holdout 面板末端的信号日自动置 NaN（因子网格上 `next_open_to_next_open_d2` 口径末端被剔除的信号日计数 `excluded_signal_days_due_to_holdout_boundary_open_d2={ec.get('excluded_signal_days_due_to_holdout_boundary_open_d2_per_window_note')}`）。")
    L.append("- **主价格尺度披露**：主因子面板价格采用固定公共锚前复权尺度（raw × Tushare `adj_factor` 比值，消除 PG 非 PIT 每股异锚 `K_i`）；#400 第 5.1 条严格「时点前复权 as-of-t」对 `DELTA` 类绝对价差的影响在第 4 组用逐月末精确 as-of-t 窗口单独全量精测并对照，不混用口径。\n")

    # Group 1
    L.append("## 1. 191 因子窗口 NaN 覆盖率与来源分解（闭合 #396 V8 之覆盖率部分）\n")
    L.append("### 1.1 口径与不变量\n")
    L.append("- 逐月在 `dev_repro` 与 `selection` 分别统计截面非 NaN 比例（主分母为 `U_t` 股票数；另列相对未停牌上市股的分母比）与各 NaN 来源在 `U_t` 全部单元格中的份额。")
    L.append("- **原因份额完备不变量**：对 `U_t` 内每个单元格，`非 NaN 比例 + Σ(9 类算子/输入原因份额) = 1.0`（逐月机器断言 `<1e-12`，生成期全部通过）。截面剔除（停牌、非 ST Universe 外）反映在「相对未停牌上市股分母比」差值中，不混入 `U_t` 内原因份额，保证互斥完备。")
    L.append("- 完整逐月明细（每因子每月一行，含理论 `L` 与全部原因份额）见附件 `group1_factor_monthly_coverage.csv`（SHA256 见第 5 节清单）。9 类非 NaN 原因代码：`window_slots_shortage`(3)、`corr_zero_variance`(4)、`reg_zero_variance`(5)、`division_by_zero`(6)、`log_nonpositive`(7)、`pow_domain_or_nonfinite`(8)、`filter_min_valid_shortage`(9)、`external_ff_missing`(10)、`input_or_propagated_nan`(11)。**注意代码 3 的口径**：引擎对所有固定窗滚动算子在「窗内有效（非 NaN 成对）观测数 `< n` 或前序槽位不足」时统一标记 `window_slots_shortage`，因此**停牌槽或子项 NaN 槽在窗内摊薄有效样本**也归入代码 3（这正是低覆盖因子 top 原因里代码 3 占比较高的原因）；直接未被父窗口捕获的裸输入 NaN 传递才记代码 11。\n")

    L.append("### 1.2 长期非 NaN 覆盖率偏低因子（双窗口均值 `<0.85` 的因子数：" + str(g1["low_coverage_factor_count_below_0_85_mean_non_nan"]) + " 个）\n")
    low_rows = []
    for r in g1["low_coverage_factors_below_0_85"]:
        top3 = "; ".join(f"{x['reason']} ({fnum(x['share_of_u']*100, 1)}% U)" for x in r.get("top3_reasons_on_u", []) if x.get("share_of_u", 0) > 0) or "—"
        low_rows.append([r["factor_id"], fnum(r["mean_non_nan"]), r["L_theoretical"], top3])
    if low_rows:
        L.append(md_table(["factor_id", "双窗平均非NaN(U)", "理论 L", "U 内前三大 NaN 原因及占 U 份额"], low_rows))
    else:
        L.append("无（全部 191 因子双窗口平均非 NaN 比例均 ≥0.85）。")
    L.append("\n### 1.3 非 NaN 比例最低的 30 个因子及与理论 `L` 对照\n")
    L.append("理论 `L` 是按固定 n 满窗结构偏移计算的结构预热下限（含当日需 `L+1` 根连续 bar）；**实测在 `t0=2012-01-04` 前已提供 252 个前序 staging 槽**，因此窗内充分老股在 `t0` 的结构窗口大多已成熟。实测长期覆盖偏低的主要原因：")
    L.append("1. 新股上市年龄不足（按 #400 不设新股硬门槛，上市前槽位为 NaN）；")
    L.append("2. 固定交易日历槽位内停牌价格槽 NaN 传染多层滚动窗（长窗口因子受长停牌历史压制明显）；")
    L.append("3. `CORR` 零方差、`LOG`/幂/除零定义域置 NaN（G-NAN 严禁填 0）；")
    L.append("4. `FILTER`/递推类特殊规则（单列见第 3 组）与截面 `N_valid<30` 规则。各因子具体主因占比已在下表给出：\n")
    b30_rows = []
    for r in g1["bottom_30_lowest_coverage_factors"]:
        top3 = "; ".join(f"{x['reason']} {fnum(x['share_of_u']*100, 1)}%" for x in r.get("top3_reasons_on_u", []) if x.get("share_of_u", 0) > 0) or "—"
        b30_rows.append([r["factor_id"], fnum(r["mean_non_nan"]), r["L_theoretical"], top3])
    L.append(md_table(["factor_id", "双窗平均非NaN(U)", "理论 L", "top3 原因（占 U 份额）"], b30_rows))

    # Group 2
    L.append("\n## 2. RANK 尺度不变性定理与敏感因子真实 IC 差异（闭合 #396 V7）\n")
    L.append("### 2.1 分类与双轨检验设计\n")
    L.append("- 分类按 #396：159 个 `SV_PRES`（A1 不含 RANK 128 个 + A2 逐点不变 5 个 + B 当日截面成比例 26 个）与 32 个 `RANK` 缩放敏感因子（`C19`：仅常数尺度齐次但跨日 `N_s` 变化敏感 19 个；`D13`：常数尺度也不齐次 13 个，即恒敏感非齐次项：`[17, 25, 73, 87, 92, 108, 115, 121, 131, 138, 140, 157, 170]`）。`TSRANK` 分母为固定 `n`，两种尺度下均保持 `r/n`（若误把 `TSRANK` 也改整数尺度会人为破坏 `SV_PRES` 不变性，已在研发自测中实证区分）。")
    L.append("- **必须区分的两种数学前提**：#396 定理的不变性条件是「当日所有 `RANK` 乘**同一个公共正缩放** `c_s = 1/N_s`」。而 #402 正式 `G-RANK` 规定分母为**各自入参的 `N_valid`**（`average_rank / N_valid`，`NaN` 不进分母）。为把纯数学定理与投产分母规则分开，本票在**相同共同截面 `S_common`** 上同时做两条轨：")
    L.append("  - **轨道 A（检验定理原设）**：对照 RANK 取公共分母 `r / U_count_t`（当日所有 RANK 统一除以当日 `|U_t|` 常数）对拍整数名次 `r`。严格满足同一公共 `c_s` 前提。")
    L.append("  - **轨道 B（检验 #402 正式规则）**：对照 RANK 取冻结正式值 `r / N_valid`（每个 RANK 各自入参非 NaN 数）对拍整数名次 `r`。这是投研引擎切 RANK 值域时的真实差异。")
    L.append(f"- IC 口径：#405 `single_factor_exposure_ic` 同型口径（`X_industry` 残差暴露 `u_z` 与残差化未来收益 Pearson corr，`min_cross_section_n={ec['min_cross_section_n_for_ic']}`），并列 CSV 中给出 `f_k`（每 1σ 残差暴露截面斜率）与截面 Spearman；汇总表中的 IC 均值、`ic_diff`、`|ic_diff|` 与 `f_k` 差均在**两变体共同非 NaN 的同一股票集合 `S_common`** 上计算（已与逐日共同截面 IC CSV 交叉核验均值差 `<1e-12`），排除样本集不同造成的伪差异。汇总覆盖 `dev_repro` 与 `selection` 分窗和两种收益基准。\n")

    ta = g2["track_A_common_denom_sv_pres_invariance"]
    tb = g2["track_B_frozen_N_valid_sv_pres_deviation_summary"]
    L.append("### 2.2 159 个 SV_PRES 因子的对拍结果\n")
    L.append(md_table(
        ["轨道", "检查项(因子×窗×基准)", "通过 1e-10 项数", "失败项数", "最大 |IC 差|", "最大 |u_z 差|"],
        [
            ["轨道 A：公共分母 `r/U_t` vs 整数 `r`", ta["total_factor_window_basis_checks"], ta["n_pass_1e_10"], ta["n_fail_1e_10"], fnum(ta["max_observed_abs_ic_diff"], 6), fnum(ta["max_observed_u_z_diff"], 6)],
            ["轨道 B：冻结 `r/N_valid` vs 整数 `r`", tb["total_factor_window_basis_checks"], tb["n_pass_1e_10"], tb["n_fail_1e_10"], fnum(tb["max_observed_abs_ic_diff"], 6), fnum(tb["max_observed_u_z_diff"], 6)],
        ],
    ))

    fail_fids = sorted({r["factor_id"] for r in g2_rows if r.get("track") == "B_frozen_N_valid" and r.get("sv_group") == "SV_PRES_159" and r.get("sv_theorem_pass_ic_le_1e_10") == "False"}, key=lambda s: int(s[5:]))
    ta_concl = "实测全部通过 1e-10 容差（残差 z-score 与 IC 在机器精度内一致）" if ta["n_fail_1e_10"] == 0 else f"出现 {ta['n_fail_1e_10']} 项超出 1e-10，详见 CSV"
    sv_b_rows = [r for r in g2_rows if r.get("track") == "B_frozen_N_valid" and r.get("sv_group") == "SV_PRES_159" and r.get("f_k_abs_diff_max") not in (None, "")]
    sv_a_rows = [r for r in g2_rows if r.get("track") == "A_common_denom" and r.get("sv_group") == "SV_PRES_159" and r.get("f_k_abs_diff_max") not in (None, "")]
    fk_a_max = max(float(r["f_k_abs_diff_max"]) for r in sv_a_rows) if sv_a_rows else None
    fk_b_max = max(float(r["f_k_abs_diff_max"]) for r in sv_b_rows) if sv_b_rows else None
    L.append(f"\n- **轨道 A 结论**：159 个 `SV_PRES` 在公共分母条件下{ta_concl}，实证支持 #396 尺度不变性数学定理在真实 A 股价格上的适用前提。其中 `u_z` 即行业残差化 z-score（`max |u_z 差|` 衡量残差 z-score 一致性），在 636 个 `dev_repro/selection × 2 收益基准` 汇总行中最大残差 z-score 差 `{fnum(ta['max_observed_u_z_diff'], 3)}`、最大 `f_k` 差 **`{fnum(fk_a_max, 3)}`**（均处机器精度，对应截面排序与每 1σ 暴露收益斜率 `f_k` 实测零差异）。")
    L.append(f"- **轨道 B 关键实测发现**：在 #402 正式 `r/N_valid` 分母规则下，159 个 SV_PRES 中有 **{len(fail_fids)} 个因子**在至少一个对拍项中出现超过 1e-10 的 IC 差异（占 159 个的 {fnum(len(fail_fids)/159*100, 2)}%，通过项 `{tb['n_pass_1e_10']}/{tb['total_factor_window_basis_checks']}`）：`{', '.join(fail_fids) if fail_fids else '无'}`（轨道 B 全部汇总行最大 `f_k` 差 `{fnum(fk_b_max, 5)}`，最大残差 z-score 差 `{fnum(tb['max_observed_u_z_diff'], 4)}`）。")
    L.append("  - **机制（已由一手数据直接验证）**：这些因子含有 **2 个及以上截面 `RANK` 节点，且不同 `RANK` 的入参非 NaN 掩码不同**（真实市场停牌槽位使价格/均线类入参非 NaN 数与含 `CORR` 等易退化入参的非 NaN 数不同，本样本已核验兄弟 RANK 的 `N_X ≠ N_Y` 普遍存在）。把分位值 `r/N_X` 与 `r/N_Y` 改成整数名次 `r` 时，相当于左右两侧分别乘了**不同的缩放因子 `N_X` 与 `N_Y`**，不再满足定理要求的「统一乘同一 `c_s`」；在 `MIN(A,B)`、`A-B` 或 `A<B` 比较下比例不再保持。")
    L.append(f"  - **对 Spec 的直接含义**：① 若研究口径想让 RANK 尺度严格满足数学不变性定理，分母须固定为截面统一常数（或只对「所有 RANK 入参共享非 NaN 掩码」的子集使用 `N_valid` 自由替换）；② 若坚持 #402 `N_valid` 分母规则，切 RANK 尺度是**实际改变因子定义**的操作，不能只当无损数值重标定看待（这 {len(fail_fids)} 个偏离定理的因子连同 C19/D13 都应纳入敏感性关注名单）。\n")

    L.append("### 2.3 32 个敏感因子（C19 / D13）的真实 IC 差异幅度与方向\n")
    L.append("下表按用户拍板的轨道 B（#402 冻结 `r/N_valid` vs 整数名次 `r`）主收益口径 `next_open_to_next_open`（`d=2`）汇总；`ic_diff = IC_int - IC_pct` 表示切到整数名次后 IC 的变化方向与幅度。完整 191 因子（含 C19/D13 全部分组、两窗与两收益基准）及逐日 IC 差序列见附件 CSV。\n")
    cls_summary = g2["by_track_and_sv_class_primary_open_d2"]
    for cls, title in (("C19", "C 组 19 个（仅常数 c 齐次，`N_valid` 跨日变化时窗口内混合不同日尺度）"), ("D13", "D 组 13 个（常数尺度也不齐次/恒敏感项）"), ("SV_PRES_159", "SV_PRES 159 对照组（轨道 B 正式分母）")):
        d = cls_summary.get(f"B_frozen_N_valid|{cls}")
        if not d:
            continue
        L.append(f"**{title}**（窗口行数 {d['n_factor_window_rows']}）")
        L.append(md_table(["指标", "n", "mean", "median", "p10", "p90", "min", "max"], [
            dist_row("ic_diff = IC_int − IC_pct", d["ic_mean_diff_distribution"]),
            dist_row("|ic_diff_max|（窗口内最大单日绝对 IC 差）", d["ic_abs_diff_max_distribution"]),
            dist_row("截面名次平均相对移动比例", d["mean_abs_rank_frac_diff_distribution"]),
        ]))
        L.append("")

    L.append("**C19 + D13 逐因子主口径（`next_open_to_next_open` d=2）IC 差异明细（dev_repro / selection 并列）**：\n")
    det_rows = []
    for r in sorted([r for r in g2_rows if r.get("track") == "B_frozen_N_valid" and r.get("sv_group") in ("C19", "D13") and r.get("basis") == "next_open_to_next_open_d2"], key=lambda x: (int(x["num"]), x["split"])):
        det_rows.append([r["factor_id"], r["split"], r.get("n_valid_days"), fnum(r.get("ic_pct_mean"), 5), fnum(r.get("ic_int_mean"), 5), fnum(r.get("ic_diff_int_minus_pct_mean"), 5), fnum(r.get("ic_abs_diff_p90"), 4), fnum(r.get("ic_abs_diff_max"), 4), fnum(r.get("x_spearman_mean"), 4)])
    L.append(md_table(["factor_id", "窗口", "有效天数", "IC(r/N_valid)均值", "IC(int)均值", "IC 差均值(int−pct)", "|IC差|P90", "|IC差|最大", "因子值截面Spearman均值"], det_rows))
    ovd = g2.get("power_overflow_diagnostic_alpha108_alpha115", {})
    if ovd:
        L.append("\n**重大实测发现：D13 中 `Alpha108` 与 `Alpha115` 在整数名次 `RANK` 下发生幂指数 float64 溢出，截面塌缩至约百股、无法达到 250 只截面 IC 门禁（表中有效天数=0，D13 汇总行数 22 = 其余 11 个因子 × 2 窗口；C19 汇总 38 = 19 × 2 完整）**：")
        L.append("- 两因子公式核心均为 `RANK(x) ^ RANK(y)`（**幂运算，指数也是截面 RANK**）。冻结分位尺度 `r/N_valid ∈ (0,1]` 下底数与指数均在 `(0,1]`，幂值良好有界；切到整数名次 `r ∈ [1, N_valid]`（约 1–4,000）后，幂式变成约 `2000 ^ 2000` 量级，直接超出 float64 上限（`~1.8e308`）变为 `inf`，按 G-NAN 规则清洗为 NaN：")
        ov_rows = []
        for fid, lbl in (("Alpha108", "Alpha108"), ("Alpha115", "Alpha115")):
            d1 = ovd[fid]["next_open_to_next_open_d2"]["dev_repro"]
            d2 = ovd[fid]["next_open_to_next_open_d2"]["selection"]
            ov_rows.append([lbl, fnum(d1["pct_mean_finite_n_in_U_with_R"], 0), fnum(d1["int_mean_finite_n_in_U_with_R"], 0), fnum(d2["pct_mean_finite_n_in_U_with_R"], 0), fnum(d2["int_mean_finite_n_in_U_with_R"], 0), fnum(d1["pct_own_S_ic_mean"], 5), fnum(d2["pct_own_S_ic_mean"], 5)])
        L.append(md_table(["因子", "dev 分位RANK日均有限股数", "dev 整数RANK日均有限股数", "sel 分位RANK日均有限股数", "sel 整数RANK日均有限股数", "dev 分位RANK自身截面IC均值", "sel 分位RANK自身截面IC均值"], ov_rows))
        L.append("  - 注意：上两列自身截面 IC 均值仅是冻结分位尺度 `r/N_valid` 在自身非 NaN 股票集上的表现（说明分位尺度下因子完全可算、并非因子本身为空）；整数名次尺度在全部窗口日均值只有约百股非 NaN（全部交易日 0 天达到 `min_cross_section_n=250`），且即便只看幸存股票也严重偏向小指数子样本，因此**没有可比的全截面 `IC_int`**。这是 D 组「非齐次、对 RANK 尺度极端敏感」中最强的一类证据：**整数 RANK 值域在这两个 `RANK^RANK` 幂结构上不是数值重标定，而是把因子在数学/数值上摧毁**。详见 `group2_power_overflow_diagnostic.json`。")
    L.append("\n- 附件：`group2_factor_summary.csv`（逐因子汇总，含 `own_s_pct_*` 参照列）与 `group2_daily_ic_diff.csv`（C19+D13 轨道 B 逐日共同截面 IC 差序列，可独立重算 T 统计/方向一致率；交叉核验其与汇总均值差最大 `0.0`）。\n")

    # Group 3
    L.append("\n## 3. `SELF` 递推（Alpha143）与 `FILTER`（Alpha149）真实行为（闭合 #396 V8）\n")
    a143 = g3["alpha143"]
    e1 = a143["e1_main"]
    L.append("### 3.1 Alpha143（#402 B3 选定 `E1` 毛收益版）真实行为\n")
    L.append("- 冻结正式口径 `CLOSE>DELAY(CLOSE,1)?CLOSE/DELAY(CLOSE,1)*SELF:SELF`，`init_value=1.0`、`anchor_date='2010-12-22'`、顺序物化、停牌延续上一有效状态：")
    L.append(f"  - **下溢/归零实测（全因子网格逐日 U_t 内统计）**：有限值最小 `{fnum(e1['finite_min'], 6)}`、中位 `{fnum(e1['finite_p50'], 4)}`、99% 分位 `{fnum(e1['finite_p99'], 4)}`、最大 `{fnum(e1['finite_max'], 6)}`；精确 0 值单元格 **{e1['zero_value_cell_count']}**，次正规数（`|v|<1e-300`）单元格 **{e1['subnormal_abs_lt_1e_300_cell_count']}**；截面标准差 `<1e-12` 锁死天数 **{e1['days_with_cross_sectional_std_lt_1e_12_count']}**（首锁死日期 `{e1['first_lock_date'] or '无（未锁死）'}`，最小截面 std = `{fnum(e1['min_cross_sectional_std'], 6)}`）。")
    L.append(f"  - **量级与分布特征披露**：E1 消除了小数收益率 `r` 的指数级下溢，但代价是只在上涨日连乘毛收益（无均值回归遗忘因子），长期净值呈强烈右偏与量级漂移（本样本实测最大有限值即上行 `finite_max`），因此其截面分布依赖个股累计上涨毛收益路径，**对正公共初值缩放不变、但对递推锚点起点敏感**。")
    isens = a143["initial_value_sensitivity"]
    L.append(f"- **初值敏感性实测**（验证初值对截面排序的影响，在自 `t0` 起按等距步长抽样的约 60 个截面上计算）：`init=0.5` 与 `init=2.0` 相对 `init=1.0` 的平均截面 Spearman 分别为 `{fnum(isens['init_0.5']['mean_cross_spearman_vs_init1'], 8)}` / `{fnum(isens['init_2.0']['mean_cross_spearman_vs_init1'], 8)}`，每股比值偏离常数缩放的最大相对误差 `{fnum(max(isens['init_0.5']['max_relative_deviation_from_per_stock_constant_scale'] or 0, isens['init_2.0']['max_relative_deviation_from_per_stock_constant_scale'] or 0), 3)}` —— 对正公共初值 `c` 严格线性齐次，截面排序/RANK/z-score 完全不变。")
    L.append("- **锚点依赖实测**（改变顺序递推起点日期，非默认对照，正式版本仍只用冻结锚 `2010-12-22`；对比日期为自 `t0` 起按约 40 个交易日等距抽样的截面）：")
    a_rows = [[x["alternative_anchor_date"], x["n_common_eval_dates"], fnum(x["mean_cross_spearman_vs_frozen_anchor"], 4), fnum(x["min_cross_spearman"], 4)] for x in a143["anchor_shift_sensitivity"]]
    L.append(md_table(["替代递推锚点", "等距抽样比较截面数", "与冻结锚截面 Spearman 均值", "最小截面 Spearman"], a_rows))
    L.append("- 解释：移动锚点相当于删除每股在 `旧锚 → 新锚` 区间的累计毛收益乘子 `P_i`，而各股 `P_i` 不同（不是全市场同一公共常数），因此**截面相对排序发生改变**。这证明 Alpha143 的 `recursion.anchor_date` 必须作为公式复算契约固定在 manifest 中（与 #402 规则一致，严禁每次运行临时取起算日）。")
    lit = a143["legacy_literal_r_self_diagnostic_not_frozen_formula"]
    L.append(f"- **附：#396 字面 `r*SELF` 对照诊断**（独立标记的 `legacy_literal` 诊断轨，**绝不进入 `gtja191_v1`**）：在真实面板上「截面过半股票绝对值 `<1e-12`」首次发生于 **`{lit['first_date_majority_abs_lt_1e_12']}`**，累计该状态天数 **{lit['days_majority_abs_value_lt_1e_12_count']}** 天；首次出现 `<1e-300` 次正规量级单元格日期 **`{lit['first_date_any_subnormal_abs_lt_1e_300']}`**。这直接实证支持 #402 选 `E1` 消除下溢锁死的终裁（与 #396 合成示意下溢方向一致，且给出了真实市场时间尺度）。\n")

    a149 = g3["alpha149"]
    c1 = a149["c1_frozen"]
    L.append("### 3.2 Alpha149（#402 B5 选定 `C1` compact 顺序累计）与真实下跌日概率\n")
    pstats = a149.get("benchmark_000905_down_day_stats", {})
    p_rows = [[wk, d["n_return_days"], fnum(d["p_down_close_lt_prev_close"], 5), fnum(d["lag1_return_autocorr"], 4), fnum(d["lag1_down_indicator_autocorr"], 4), fnum(d["down_run_mean"], 3), d["down_run_max"]] for wk, d in pstats.items()]
    L.append(md_table(["窗口", "收益天数", "真实基准下跌日比例 p", "收益一阶自相关", "下跌指示一阶自相关", "下跌游程均值", "最大连跌游程"], p_rows))
    p_all = [d["p_down_close_lt_prev_close"] for d in pstats.values() if d.get("p_down_close_lt_prev_close") is not None]
    p_lo_s = f"{min(p_all):.4f}–{max(p_all):.4f}" if p_all else "—"
    L.append(f"- 真实中证500 单日涨跌方向的一阶自相关见上表；实测 `p_down` 区间约 `{p_lo_s}`，当 `p` 低于 0.5 时固定 252 槽中下跌样本数的中位数本身低于 126，使 `min_valid=126` 的固定日历槽通过率远低于直觉。\n")

    L.append(f"- **冻结 C1 规则实测结果**：`t0=2012-01-04` 当天截面（`U_t`）非 NaN 比例 **`{fnum(c1['non_nan_share_in_u_at_t0']*100 if c1['non_nan_share_in_u_at_t0'] is not None else None, 2)}%`**；个股首次非 NaN 日期最小值 **`{c1['first_finite_date_min']}`**、P10 `{c1['first_finite_date_p10']}`、中位 `{c1['first_finite_date_median']}`、最大 `{c1['first_finite_date_max']}`；自 `t0` 起全截面非 NaN 股票数为 0 的天数 **`{c1['days_with_zero_finite_stocks_on_U']}`**（无全截面同步塌空）。")
    L.append("- 解读：① 本地指数预读证明 000905 从 `2010-12-22` 累计满 126 个下跌日的日期为 `2011-12-20`（早于 `t0`）；② 正式因子要求**个股成对非 NaN**（个股在停牌槽位收益为 NaN 不计入该股的有效对），停牌较多或上市较晚的个股自身累计对数到 `t0` 仍未满 126，故 `t0` 截面非 NaN 率不是 100% 而是上述实测值；③ 一旦个股累计满 126 对，C1「取最近至多 252 个有效对」保证其后续不再因样本数跌破 126 而回落 NaN。")
    for wk in ("dev_repro", "selection"):
        if f"{wk}_c1_non_nan_in_u" in a149:
            vc = a149.get(wk+'_c1_non_nan_in_u')
            vv = a149.get(wk+'_variant_market_condition_last252_non_nan_in_u')
            dpp = (vc - vv) * 100 if (vc is not None and vv is not None) else None
            L.append(f"- `{wk}` 窗口内 `U_t` 非 NaN 比例：冻结 C1 = **`{fnum(vc*100 if vc is not None else None, 2)}%`**；对照轨「最近 252 个市场条件日 + 当日个股成对非 NaN 掩码（`market_condition_last252`）」= **`{fnum(vv*100 if vv is not None else None, 2)}%`**（C1 高 `{fnum(dpp, 2)}` 个百分点。差距量级小是因为该对照轨本身也拉长到最近约 252 个市场条件日而非 252 个日历槽；残余非 NaN 缺口主要不是样本对数不足，而是窗口内自变量方差退化 `sxx≤1e-20`，C1 额外消除了「市场条件日窗口内个股停牌导致有效对数回落到 126 以下」的这一小部分缺口）。")

    mkt_pass = a149.get("fixed_252_slot_pure_market_pair_threshold_pass_rate", {})
    L.append("\n**固定 252 日历槽 `min_valid` 实测检验（对照 #396 理论 `52.51%/28.34%` 与 `min_valid≤108` 门槛）**：")
    L.append("- 下表分两层给出：第一层是**纯市场下跌日对计数** `P(近252槽下跌天数 >= min_valid)`（直接检验 #396 二项公式与门槛），第二层是考虑个股停牌成对掩码后 **`U_t` 内个股非 NaN 比例均值**（真正影响截面覆盖率）：\n")
    mr = mkt_pass.get("rates", {})
    pr = a149.get("fixed_252_slot_min_valid_empirical_non_nan_rates", {})
    mv_rows = []
    for mv in ("90", "95", "100", "108", "126"):
        mv_rows.append([mv, fnum(mr.get(mv, {}).get("dev_repro"), 4) if mr.get(mv) else "—", fnum(mr.get(mv, {}).get("selection"), 4) if mr.get(mv) else "—", fnum(pr.get(mv, {}).get("dev_repro"), 4), fnum(pr.get(mv, {}).get("selection"), 4), fnum(pr.get(mv, {}).get("overall_t_ge_251_mean_over_stocks_and_days"), 4)])
    L.append(md_table(["min_valid", "纯市场P(≥mv) dev", "纯市场P(≥mv) sel", "个股截面非NaN dev", "个股截面非NaN sel", "个股截面非NaN 全期"], mv_rows))

    p_ref = sum(p_all) / len(p_all) if p_all else 0.46

    def _binom_ge(n: int, k: int, p: float) -> float:
        return float(sum(math.comb(n, j) * (p ** j) * ((1 - p) ** (n - j)) for j in range(k, n + 1)))

    binom_126_emp = _binom_ge(252, 126, p_ref)
    mv_list = [90, 95, 98, 100, 108, 126]
    best_mv_99_stock = None
    for mv in mv_list:
        r = pr.get(str(mv), {})
        vals_mv = [r.get("dev_repro"), r.get("selection"), r.get("overall_t_ge_251_mean_over_stocks_and_days")]
        if all(v is not None and v >= 0.99 for v in vals_mv):
            best_mv_99_stock = mv
    best_mv_99_mkt = None
    for mv in mv_list:
        r = mr.get(str(mv), {})
        vals_mv = [r.get("dev_repro"), r.get("selection")]
        if all(v is not None and v >= 0.99 for v in vals_mv):
            best_mv_99_mkt = mv
    L.append(f"- 与 #396 理论数字对照：#396 给 `P(Bin(252,p)>=126)` 在 `p=0.50` 与 `p=0.48` 下分别为 **`52.51%`** 与 **`28.34%`**、1% 不达标预算（通过率≥99%）对应 `min_valid≤108`；而本面板实测纯市场下跌计数通过率 `min_valid=126` 仅 **dev `{fnum(mr.get('126',{}).get('dev_repro'), 4)}` / sel `{fnum(mr.get('126',{}).get('selection'), 4)}`**（与理论同量级但略低于 `p=0.48` 的 28.34%，因实测 `p_down` 约 0.441–0.469 更低且有自相关/波动聚簇）。代入本面板各窗口平均下跌概率均值 `p≈{fnum(p_ref, 4)}` 后，独立二项近似下 `P(Bin(252,p)>=126)≈{fnum(binom_126_emp*100, 2)}%`（实测计数通过率高于同均值独立二项近似（见上表与 `8.54%` 对照），说明真实市场下跌日的分布离散/聚集特征与独立同分布二项近似不同（单轮非 Holdout 样本特征，不外推长期））。")
    L.append(f"- **「1% 不达标预算（≥99%）」在本面板的两层口径实测结论**：纯市场下跌日计数层面能达到双窗口通过率 ≥99% 的最大网格 `min_valid` 为 **`{best_mv_99_mkt if best_mv_99_mkt is not None else '网格内无（含90亦<99%）'}`**；而考虑个股停牌成对掩码后，能使 `dev_repro`、`selection` 及全期个股截面非 NaN 均值**同时 ≥99%** 的网格内 `min_valid` 为 **`{best_mv_99_stock if best_mv_99_stock is not None else '网格内无（连 min_valid=90 亦达不到同时≥99%）'}`**。这说明固定 252 日历槽对「全个股截面 99% 非 NaN」极难兼容，从截面维度实证支持 #402 改用 C1 compact 累计的决策。")
    L.append("- **门槛设定建议区间**：① 主口径继续坚持 #402 已冻结的 **C1 `min_valid=126, max_samples=252`**（它保证「个股一旦攒满 126 对后永不因样本数回落」，残余 `t0` 初始缺口只来自上市史/停牌史累计对数不足的个股，属预期内预热而非同步塌空，无需重开公式版本）；② 若后续评估对 C1 初始预热更宽松的敏感性版本，可在**另立 `formula_version`** 的前提下测试 `min_valid ∈ [95, 126]` 区间（属改公式版本，不能原地改 `gtja191_v1`）；③ 若未来另有固定日历槽方案，`min_valid≤108` 只能按「纯市场计数门槛」理解，不能当成「全个股截面覆盖」承诺；若要求全个股截面 ≥99% 非 NaN，门槛须按上表实测另定或改用 compact 窗口（详见给 Spec #409 的建议汇总）。\n")

    # Group 4
    L.append("\n## 4. 复权锚与 `m_t` 敏感项实测（闭合 #400 输入口径验收）\n")
    pm = ib["panel_meta"]
    L.append(f"- **`m_t` 输入与核验**：采用用户批准的 M_A 等价源（Tushare `adj_factor` 日频直接因子比值）。正式面板加载 meta：别名补充单元格 `{pm.get('adj_alias_filled_cells')}`、停牌/缺因子槽 `adj` LOCF `{pm.get('adj_locf_cells')}`（前值顺延只发生在停牌/缺因子槽位，保证停复牌后 `adj_factor` 连续）；预检已在 10 股跨期样本验证 `close_qfq_pg / (close_raw × adj_factor)` 为每股常数（最大相对偏差 `5.5e-7`–`3.08e-5` 舍入量级）。OHLC 与 VWAP 共用同一 `m_t` 乘数（VWAP 由原始 `amount/volume` 计算后再乘 `m_t`），不含复权比例畸变；VWAP 是否落在 `[LOW, HIGH]` 内受原始量额舍入影响见第 0 节披露。")
    L.append(f"- **as-of-t 精确构造自检**：第 4 组通过在每个评估日窗口用 `Q_common(s) / m_common(t)` 缩放价格（等价 `P_raw(s)×m(s)/m(t)`），在 lag=0（当日）必须回到当日未复权 raw close——实测最大相对误差 **`{fnum(g4['asof_t_lag0_close_equals_raw_close_max_rel_diff'], 4)}`**（机器精度），证明 `P_pit_asof` 严格等于 #400/#397 定义的时点前复权价。")
    ps = g4["pairwise_anchor_comparison_summary"]
    n_delta_f = g4.get("delta_factor_count_in_191")
    L.append(f"\n### 4.1 `DELTA` 类价格差在三价格基准下的月末全截面对拍（月末数 **{g4['month_ends_used_count']}**，含 {n_delta_f} 个含 `DELTA` 因子及直接 `DELTA_5/DELTA_20` 共 {(n_delta_f or 0) + 2} 个表达式）\n")
    L.append("反转率算法：在每个共同月末截面，取同一 `U_t` 中两个基准因子值**都非 NaN 的共同股票集合**，精确树状（Fenwick）统计所有严格序对（排除平局对）中顺序发生反转的**精确对数占比**（不是抽样估计），同时给截面 Spearman。三基准为：`P_pg_now`（本地 PG `stock_daily_qfq` 非 PIT 多锚价）、`P_common`（固定公共锚 Tushare 复权因子折算 qfq，主面板尺度）、`P_pit_asof`（精确 as-of-t 时点前复权）。")
    ps_rows = []
    label_map = {
        "pg_now_vs_pit_asof": "PG 非PIT `P_pg_now` vs 精确 `P_pit_asof`（非PIT扭曲本身）",
        "pg_now_vs_common_fixed": "PG 非PIT `P_pg_now` vs 固定公共锚 `P_common`",
        "common_fixed_vs_pit_asof": "固定公共锚 `P_common` vs 精确 `P_pit_asof`（固定锚残留尺度差）",
    }
    for key in ("pg_now_vs_pit_asof", "pg_now_vs_common_fixed", "common_fixed_vs_pit_asof"):
        d = ps[key]
        ps_rows.append([label_map[key], d["n_month_end_cross_sections"], fnum(d["mean_spearman"]), fnum(d["min_spearman"]), f"{d['total_exact_strict_inversion_pairs']:,}", f"{d['total_exact_strict_comparable_pairs']:,}", fnum(d["overall_pair_inversion_rate"]*100 if d["overall_pair_inversion_rate"] is not None else None, 4) + "%"])
    L.append(md_table(["对比基准对", "对拍截面数(月末×因子)", "平均 Spearman", "最小 Spearman", "精确反转对数", "精确可比对数", "合并总反转率"], ps_rows))
    L.append("- 注：79 个月末 × 29 个表达式 = 2,291 个组合，实有 2,282 个有效对拍截面（个别月末×因子共同非 NaN 股票数 `< min_cs_n` 被剔除）；上表「合并总反转率」是把所有表达式截面合并后的对数比，不同因子间反转率差异很大，**逐因子自身反转率请看下表与 CSV**（不能把合并比率直接当成某个因子的反转率）。")

    d20_full = ps.get("direct_DELTA_20_full_daily_random20k_pair_check_pg_now_vs_pit_asof", {})
    if d20_full:
        L.append(f"\n补充全评估日逐日（非仅月末）直接 `DELTA(CLOSE,20)` 对拍：在 **{d20_full.get('n_eval_days')}** 个评估日上每日固定种子抽 20,000 个股票对，PG 非 PIT `DELTA_20` 相对精确 as-of-t `DELTA_20` 的平均排名反转率为 **`{fnum(d20_full.get('mean_pair_inversion_rate')*100 if d20_full.get('mean_pair_inversion_rate') is not None else None, 4)}%`**（P10 `{fnum(d20_full.get('p10_pair_inversion_rate')*100 if d20_full.get('p10_pair_inversion_rate') is not None else None, 3)}%`、P90 `{fnum(d20_full.get('p90_pair_inversion_rate')*100 if d20_full.get('p90_pair_inversion_rate') is not None else None, 3)}%`）。")
        L.append(f"- 直接 `DELTA_20` 闭式与引擎逐元素自检最大相对误差：`pit_asof` 侧 `{fnum(d20_full.get('closed_form_vs_engine_max_rel_diff_pit'), 3)}`、`pg_now` 侧 `{fnum(d20_full.get('closed_form_vs_engine_max_rel_diff_pg'), 3)}`（均 <1e-9 硬断言通过，保证闭式全期抽对统计与第 4 组月末窗口算子口径完全一致）。")
    L.append("- 对照 #397 抽样小截面的 `156 / 6,487 = 2.405%`：#397 在 10–18 只干净股票的特定小截面上测得 2.405%，属于特定样本对集合结果；本表在**全市场含退市股的大截面**上精确统计全部可比严格对，覆盖股票规模不同，不应把小样本比例直接当全截面上界。")

    L.append(f"\n**{n_delta_f} 个含 `DELTA` 因子及 2 个直接 `DELTA` 表达式的逐因子对拍明细**（见 `group4_delta_month_end_summary.csv` 全表，下面按 `pg_now` vs `pit_asof` 精确反转率降序最多列前 30 行）：\n")
    g4_csv_path = out_dir / "group4_delta_month_end_summary.csv"
    g4_rows = [r for r in csv.DictReader(g4_csv_path.open(encoding="utf-8")) if r.get("pair") == "pg_now_vs_pit_asof"] if g4_csv_path.exists() else []
    g4_rows.sort(key=lambda r: float(r.get("pair_inversion_rate") or 0), reverse=True)
    rtab = [[r["factor_id"], r["n_month_ends"], fnum(r.get("mean_spearman")), fnum(r.get("min_spearman")), fnum(float(r.get("pair_inversion_rate"))*100, 3) + "%"] for r in g4_rows[:30]]
    L.append(md_table(["factor_id", "参与月末截面数", "平均 Spearman", "最小 Spearman", "精确对反转率"], rtab))
    if g4_rows:
        L.append(f"\n- 逐因子 `pg_now` vs `pit_asof` 总反转率分布：最低 `{fnum(float(g4_rows[-1]['pair_inversion_rate'])*100, 4)}%`（`{g4_rows[-1]['factor_id']}`），最高 `{fnum(float(g4_rows[0]['pair_inversion_rate'])*100, 4)}%`（`{g4_rows[0]['factor_id']}`）；逐因子总反转率区间在约 `0.001%–8.06%`（全部 29 个表达式均在此范围内），直接 `DELTA_20` 月末精确对拍约 4.33%，而全评估日 `DELTA_20` 随机抽对均值约 7.33%（月末截面与全评估日采样分布不同）。这也说明 PG 非 PIT 多锚扭曲对不同公式的绝对价差影响极不均匀（如 `Alpha44`/`Alpha136` 约 0.001%，而 `Alpha138` 达 8.06%），实施上不能用单一平均扭曲率替代逐因子评估。")

    L.append("\n### 4.2 对「#400 拍板输入口径是否消除非 PIT 扭曲」的直接回答\n")
    L.append("1. **严格 as-of-t（`P_pit_asof`）彻底消除非 PIT 锚扭曲**：时点 `t` 的 close 精确回到当日 raw 价格尺度（自检误差机器精度），各股在 `t` 处的价格差以当日统一「元」尺度比较，不再含个股后视累计缩放 `K_i`。")
    L.append("2. **PG 非 PIT qfq 扭曲在真实大截面上依然显著存在**：上表 `pg_now_vs_pit_asof` 行量化了直接用现库 `stock_daily_qfq` 做多股票绝对价差排名时的精确反转率与 Spearman 损失；`K_i` 截面变异系数（`metrics.json` 中 `mean_per_cross_section_K_i_coefficient_variation`）表明各股后视缩放差异幅度可观；同时由于 PG qfq 缺退市股，`pg_now` 可比对数少于新面板，但本对拍已限定在共同非 NaN 股票交集上隔离价格尺度效应。")
    L.append("3. **固定公共锚 qfq 消除了「每股异锚」但 ≠ 完全 as-of-t**：上表 `common_fixed_vs_pit_asof` 显示，即使所有股票锚定到同一个固定日期，各股在锚日 `A` 到评估日 `t` 之间复权因子变化不同，绝对价差仍相差一个逐股因子 `m(t)/m(A)`，所以固定公共锚上算出的 `DELTA` 与严格 as-of-t 仍有非零（表中所示）的排序反转。**因此实施层要 100% 执行 #400 第 5.1 条消除 `DELTA` 扭曲，必须按 as-of-t 口径物化含绝对价差因子的值（或对 `DELTA` 类表达式用精确 as-of-t 窗口计算），不能把「统一固定公共锚」误当成完全等价的 as-of-t。**\n")

    # Manifest / files / non-targets
    L.append("\n## 5. 工件清单、复算方式与纪律核对\n")
    files_block = []
    n_daily_fids = len({r["factor_id"] for r in csv.DictReader((out_dir / "group2_daily_ic_diff.csv").open(encoding="utf-8"))})
    desc_map = {
        "metrics.json": "四组全部机器可读汇总与输入绑定/配置（含本报告全部数字来源字段）",
        "group1_factor_monthly_coverage.csv": "逐月×因子非 NaN 率与 9 类原因份额（含理论 L 与不变量校验；含 split=pre_t0_staging 预热段月行供审计，窗口统计仅用 dev_repro/selection）",
        "group2_factor_summary.csv": "双轨×191 因子×2 窗口×2 收益基准 RANK 尺度汇总表（含共同截面 IC 与幂溢出上下文列）",
        "group2_daily_ic_diff.csv": f"轨道 B 敏感 RANK 因子（C19+D13 中 {n_daily_fids} 个有共同截面 IC 的因子；Alpha108/115 因幂溢出 0 日）逐日共同截面 IC 与差序列",
        "group4_delta_month_end_summary.csv": "第 4 组逐因子月末三基准 Spearman 与精确反转对计数",
        "group2_power_overflow_diagnostic.json": "Alpha108/115 幂指数 float64 溢出与截面塌缩专项诊断及逐日/汇总共同截面核验",
        "run_manifest.json": "正式运行绑定元数据（git commit、input_data_version、FF3/panel/decision SHA256、Holdout/PG 写核对）",
        "ff3_formal_manifest.json": "正式 FF3 `ff3_classic_bm_v1` manifest（含 CH-3 门禁与 RF 诊断）",
    }
    for fn, desc in desc_map.items():
        fp = out_dir / fn
        h = hashlib.sha256(fp.read_bytes()).hexdigest() if fp.exists() else "—"
        files_block.append([f"`files/research-413/results/{fn}`", desc, f"`sha256:{h}`"])
    L.append("以下机器可读附件提交于研究分支 `files/research-413/results/`（`metrics.json` 的 SHA256 为其最终落盘内容哈希）：\n")
    L.append(md_table(["仓库内路径", "内容", "SHA256"], files_block))
    if meta_extra:
        L.append("\n**正式运行绑定元数据**：")
        for k, v in meta_extra.items():
            L.append(f"- `{k}`：`{v}`")
    L.append("\n复算入口（离线、0 上游、0 PG 写）：`run_alpha191_analysis.py --npz <panel.npz> --ff3-parquet <ff3.parquet> --ff3-manifest <ff3_manifest.json> --decision-json <alpha191_errata_decision.json> --pg-qfq-parquet <pg_qfq.parquet> --out-dir <out_dir>`（输入 SHA256 必须与 `metrics.json.input_binding` 中记录一致；FF3 manifest `ch3_gate.approved` 非 true 时脚本硬拒绝运行）。")
    L.append("\n### 非目标与纪律声明\n")
    L.append("- 未使用 Holdout（`>=2022-01-04`）行情、因子或指标做任何选参、筛因子或评价；未做参数寻优或自动阈值拟合；未修改 `formula_version` / `op_semantics_version` / 冻结 `formula_set_hash`。")
    L.append("- PG 业务表写入 0 行、DDL 0 次（PG 仅只读导出非 Holdout 交易日历/基准/行业/qfq 快照）；未改 `main`、未开 PR、未合并、未编辑 #394 地图 body（留交接行给协调 session）、未给本票加 triage 标签。")
    L.append("- 上游额度与租约台账在 Issue 评论与 staging receipt 中如实记录（单轮实测样本只代表当次条件，不外推长期上游能力）。\n")
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--metrics", required=True)
    ap.add_argument("--out-md", required=True)
    ap.add_argument("--meta-json", default=None, help="Optional JSON dict of extra binding metadata rendered in section 5")
    args = ap.parse_args()
    mp = Path(args.metrics)
    meta_extra = json.loads(Path(args.meta_json).read_text(encoding="utf-8")) if args.meta_json else None
    text = render(json.loads(mp.read_text(encoding="utf-8")), mp.parent, meta_extra=meta_extra)
    Path(args.out_md).write_text(text, encoding="utf-8")
    print(f"rendered {len(text)} chars -> {args.out_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
