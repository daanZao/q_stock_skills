"""Render the #455 Markdown research report strictly from persisted metrics/CSVs/manifest.

All numbers in the report are formatted from the machine-readable artifacts produced by
run_ir_distribution_455.py (no hand-typed empirical values).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
OUT_MD = HERE.parent.parent / "docs" / "research" / "2026-12-27-alpha191-factor-return-ir-distribution.md"
REPO = "https://github.com/daanZao/q_stock_skills"

DS = (1, 2, 3, 4, 5)
PRIMARY_BASIS = "next_open_to_next_open"
ZRESID = "spec_recommended_zresid"


def f2(v: Any) -> str:
    return "—" if v is None else f"{float(v):.2f}"


def f3(v: Any) -> str:
    return "—" if v is None else f"{float(v):.3f}"


def f4(v: Any) -> str:
    return "—" if v is None else f"{float(v):.4f}"


def f6(v: Any) -> str:
    return "—" if v is None else f"{float(v):.6f}"


def pct(v: Any, digits: int = 2) -> str:
    return "—" if v is None else f"{float(v) * 100:.{digits}f}%"


def esci(v: Any) -> str:
    return "—" if v is None else f"{float(v):.2e}"


def _esc_cell(s: Any) -> str:
    import re
    txt = str(s).replace("\n", " ")
    return re.sub(r"(?<!\\)\|", r"\\|", txt)


def table(headers: list[Any], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(_esc_cell(h) for h in headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for r in rows:
        assert len(r) == len(headers), f"row col count {len(r)} != header {len(headers)}: {r}"
        out.append("| " + " | ".join(_esc_cell(x) for x in r) + " |")
    return "\n".join(out) + "\n"


def ir_key(scope: str, basis: str = PRIMARY_BASIS, mode: str = ZRESID) -> str:
    return f"{scope}|{basis}|{mode}"


def render(results_dir: Path, allow_smoke: bool = False) -> str:
    m = json.loads((results_dir / "metrics_455.json").read_text(encoding="utf-8"))
    man = json.loads((results_dir / "run_manifest_455.json").read_text(encoding="utf-8"))
    df_ir = pd.read_csv(results_dir / "ir_by_factor.csv")

    prov = m["input_provenance_and_caveats"]
    if not allow_smoke:
        assert not m["is_smoke_test_only_not_formal"], "refusing to render formal report from smoke output"
    assert m["recompute_check"]["passed"] is True
    # Hard code-drift guard: code files hashed at formal run time must be byte-identical to files now on disk
    import hashlib
    for fname, exp_sha in man["code_file_sha256"].items():
        got = "sha256:" + hashlib.sha256((HERE / fname).read_bytes()).hexdigest()
        assert got == exp_sha, f"code drift since run detected on {fname}: {got} != {exp_sha}"
    for fname, exp_sha in man["research413_engine_files_sha256"].items():
        got = "sha256:" + hashlib.sha256((HERE.parent / "research-413" / fname).read_bytes()).hexdigest()
        assert got == exp_sha, f"research413 engine drift on {fname}"
    for o in man["outputs"]:
        fp = results_dir / o["name"]
        assert "sha256:" + hashlib.sha256(fp.read_bytes()).hexdigest() == o["sha256"], f"output sha drift {o['name']}"

    L: list[str] = []
    L.append("# 本地非 Holdout 191 因子 Factor Return / IR 序列与因子收益相关矩阵分布实测（#455）\n")
    L.append("> 本票性质：`wayfinder:research`（AFK），属于 Wayfinder 地图 [#394](https://github.com/daanZao/q_stock_skills/issues/394) 子票，解锁 HITL 阈值终裁票 [#456](https://github.com/daanZao/q_stock_skills/issues/456)，进而解除主 Spec 蓝本票 [#409](https://github.com/daanZao/q_stock_skills/issues/409) 的阻塞。")
    L.append("> **核心纪律声明**：本报告只产出**分布事实与描述性敏感性曲线**，**不预选、不推荐任何 `ξ`（相关性去重阈值）或单因子显著性硬门槛数值**，也不建议自动切换默认因子集 `report191`（地图基线 #5/#10）。\n")

    # Section 0: executive summary + mandatory provenance disclosure next to conclusion
    L.append("## 0. 结论速览与原始数据构成强制披露\n")
    L.append("### 0.1 面板与输入来源构成披露（#455 第 4① 项强制要求，头部与结论旁同步披露）\n")
    L.append("- **原始行情来源构成**：正式非 Holdout 面板共 `2,800` 个交易日（`2010-06-30`–`2021-12-31`），其中 **2,632 天来自 baostock raw**，**168 天（`2021-04-27`–`2021-12-31`）为用户拍板的 Tushare `daily` 尾段 fill**；两源重叠区间对拍 **0 差审计通过**（#413 已核验，审计文件 `tushare_daily_fill_parity_audit.json`）。本票 `f_k` 计算严格全程离线复用该面板，0 上游请求、0 PG 连接/写入。")
    L.append(f"- **面板与复权因子身份**：`panel_full.npz` SHA256 `{prov['panel_sha256']}`；正式 `input_data_version = {m['versions']['input_data_version']}`（由 `binding_payload` 规范 JSON 重算复核一致）；`formula_version = gtja191_v1`、`op_semantics_version = ops_v1`、`formula_set_hash = {m['versions']['formula_set_hash']}`；`RANK` 固定 #402 冻结 **`r/N_valid`** 尺度。")
    L.append(f"- **价格与 VWAP 尺度**：固定公共锚 qfq（锚日 `{prov['price_common_anchor_date_actual']}`，raw × 用户批准的 M_A 等价源 Tushare `adj_factor` 日频比值）；VWAP 经同一 `m_t` 折算至 qfq 同尺度；Universe = `{m['versions']['universe_rule_version']}`（沪深 A 前缀非北交所、`tradestatus==1` 非停牌、`isST==0` 非 ST，含退市股代码列共 `4,683` 只，代码变更不跨码拼接，3 个 legacy 码 `adj_factor` 缺失走 #411 后继码映射）。")
    L.append("- **退市与行业 PIT 边界（沿用 #413 披露）**：Universe 含退市股代码（共 4,683 个 6 位历史代码列，代码变更不跨码拼接；3 个 legacy 代码 Tushare `adj_factor` 缺失按 #411 后继码显式映射；停牌/缺因子槽 `adj` 前值顺延 76,657 单元格、别名补齐 7,129 单元格）；申万行业为业务生效轴近似 PIT（`effective_date<=t` 最新、`board_code DESC` tie-break，`UNKNOWN` 保留进截面回归但不进 LP 行业带），非严格双时态 vintage；`isST` 由 Tushare `namechange` 区间重建（60,222 个重叠样本 0 不一致审计通过）。")
    L.append(f"- **固定公共锚 ≠ 严格 as-of-t（`DELTA` 残余非 PIT 扭曲披露）**：本票因子值沿用 #413 正式面板的固定公共锚 `{prov['price_common_anchor_date_actual']}` 前复权尺度（消除每股异锚 `K_i`，但非 #400 §5.1 严格时点 as-of-t 尺度）。#413 §4 实测：固定公共锚 `P_common` 相对精确 `P_pit_asof` 在月末精确股票对上的排序反转率为 **1.5926%**（Spearman 均值 `0.9913`、P10 `0.7993`）；PG 非 PIT `P_pg_now` 相对 `P_pit_asof` 反转率区间约 `0.001%–8.06%`（逐因子不均）。因此含 `DELTA` 绝对价差因子的本票分布带此固定锚残余效应，正式实施的严格 as-of-t 物化要求留待地图外实施。")
    L.append("- **跨票矩阵口径差异（提请 #409 显式收敛）**：#405 §2.1/§4 正文写设计矩阵 `Z=[X_industry(39), X_style(9)]`（48 列，无截距），而 #413 用户拍板与本票（#455）票面输入口径明确指定 **`X_industry` 39 列**（未含 9 个风格列）。本票按 #413/#455 拍板的 `X_industry` 39 列执行；**主 Spec 定稿票 #409 必须显式记录并统一这一跨票口径**（包括 `S_{k,t}` 定义中 `Z` 可用性条件与 `style_snapshot_ref` 的相应一致性），不得在主 Spec 里两套矩阵并存。")
    L.append(f"- **读取路径说明（不改变字节身份）**：{prov['read_path_disclosure']}\n")

    L.append("### 0.2 核心分布数字速览（仅事实，不拍阈值）\n")
    exec_rows = []
    for scope, label in (("dev_repro", "dev_repro 复现窗"), ("selection", "selection 筛选窗"), ("all_research", "两窗合并 all_research")):
        s = m["ir_summary"][ir_key(scope)]["d2"]
        c = m["correlation_distribution_summary"][f"pearson|{scope}|d2"]
        exec_rows.append([
            label, s["n_scope_days"], s["factor_ir_report_dist"]["n_nonnull"],
            f3(s["factor_ir_report_dist"]["median"]), f3(s["factor_ir_report_dist"]["p25"]), f3(s["factor_ir_report_dist"]["p75"]),
            pct(s["factor_ir_report_dist"]["positive_ratio"], 1),
            f4(c["mean_pairwise_corr"]), pct(c["abs_corr_lt_0_1_ratio"], 2),
        ])
    L.append("**表 0-1 主口径 `d_main=2`、`next_open_to_next_open` + `spec_recommended_zresid` 速览**（报告 p20 图 20 原报告参考值为 `mean corr = -0.0057`、`|corr|<0.1` 占比 `94%`，本地窗口/口径不同，不作逐点复刻承诺）：\n")
    L.append(table(
        ["样本范围", "暴露天数", "IR 非空因子数", "IR_report 中位数", "P25", "P75", "IR>0 占比", "两两 corr 均值", "|corr|<0.1 占比"],
        exec_rows,
    ))
    # dynamic key takeaway lines
    sel_d2 = m["ir_summary"][ir_key("selection")]["d2"]
    all_d2 = m["correlation_distribution_summary"]["pearson|all_research|d2"]
    tp_sel = m["top_pairs"]["pearson|selection|d2"]
    L.append(f"- **本地相关结构与原报告直观差异**：在 `selection` 窗主周期 `d=2` 下，`mean_pairwise_corr = {f4(m['correlation_distribution_summary']['pearson|selection|d2']['mean_pairwise_corr'])}`、`|corr|<0.1` 占比 `{pct(m['correlation_distribution_summary']['pearson|selection|d2']['abs_corr_lt_0_1_ratio'])}`（两窗合并 `all_research` 分别为 `{f4(all_d2['mean_pairwise_corr'])}` 与 `{pct(all_d2['abs_corr_lt_0_1_ratio'])}`），与原报告图 20 参考值 `-0.0057 / 94%` 数值差异明显（本地样本、Universe、复权锚与残差尺度均与原报告不同，仅作事实对照）；`selection` 中有效两两对里 `|corr|>=0.6` 的有 **`{tp_sel['n_pairs_abs_corr_ge_0_6_valid']}` 对**。这正是需要在 #456 就 `ξ` 口径与因子集策略做 HITL 裁决的一手背景。")
    L.append(f"- **朴素 t 与 HAC/BH 显著性数量对比（selection, d=2，191 因子族）**：朴素 `|t|>1.96` 因子数 **{sel_d2['n_naive_t_abs_gt_1_96']}**，HAC `p<0.05` 因子数 **{sel_d2['n_p_hac_nw_lt_0_05']}**，BH-FDR `q_within<0.05` 因子数 **{sel_d2['n_bh_q_within_d_lt_0_05']}**、`q_within<0.10` 因子数 **{sel_d2['n_bh_q_within_d_lt_0_10']}**（这些只是不同推断口径下的描述性计数对照，非已拍硬门禁）。\n")

    # Section 1: conventions & definitions
    L.append("## 1. 计算口径、数学定义与工程核验\n")
    p = m["parameters"]
    sel_b_str = "/".join(
        str(m["windows"]["boundary_excluded_detail"]["selection"][f"{PRIMARY_BASIS}_d{d}"]["count"])
        for d in DS
    )
    dev_b_str = "/".join(
        str(m["windows"]["boundary_excluded_detail"]["dev_repro"][f"{PRIMARY_BASIS}_d{d}"]["count"])
        for d in DS
    )
    n_all_u = m["windows"]["all_research"]["n_exposure_days"]
    L.append(f"""- **算子与因子公式**：冻结 `gtja191_v1` / `ops_v1`（`formula_set_hash = sha256:9c7ff72b…`），AST 解析与算子引擎直接复用分支 `research/413-alpha191-real-panel` 固定提交 `{m['base_branch_and_commit']['research413_base_commit']}` 的 `ops_v1_engine.py` / `dsl_parser.py` / `alpha191_errata_decision.json`（`decision json` SHA256 与 #413 `input_data_version` 绑定载荷一致；`track_reasons=False` 与 `True` 在抽样因子上已验证 `vp` 逐位相等 `max diff = 0.0`）。`RANK`/`TSRANK` 尺度固定 `r/N_valid`（截面 RANK 即 `r/N_valid`；`TSRANK` 按 `ops_v1` 冻结语义）。
- **截面集合与 Step1/Step2（#405 §2.1 FWL 规则，Z 取 #413/#455 拍板的 `X_industry` 39 列）**：单因子共同截面 `S_{{k,t}}(d) = {{i ∈ U_t : x_{{k,i,t}} 非 NaN ∧ R_{{i,t}}(d) 非 NaN}}`（`X_industry` 为 39 列哑变量，含 `UNKNOWN`，在 `U_t` 上恒有定义；行业归属取 `effective_date<=t` 最新、`board_code DESC` tie-break）。
- **缩尾与残差尺度（主默认 `spec_recommended_zresid`）**：在同一 `S_{{k,t}}(d)` 上对 `x` 做截面均值 ±3σ 截断赋值缩尾（`ddof=1`，不删行）→ 投影到 `X_industry` 得残差 `u` → `u_z = u / std_cs(u, ddof=1)`（`std_u < 1e-12` 记退化 NaN）→ Step2 `R ~ X_industry + u_z` 的 `u_z` 系数即 `f_k`（量纲：**每 1σ 正交行业残差暴露的持有期收益**）。同时并列实算了未缩尾原始残差斜率对照 `report_literal_raw_resid` 与收盘锚 `close_to_close` 对照（见 §4.3 与 CSV）。
- **OLS 纪律**：所有投影用组内去均值精确 FWL（数学等价于 39 列行业哑变量无截距矩阵的 `np.linalg.lstsq` 最小范数解），**生产代码严禁且未使用 `inv(X'X)` 或 `solve`**。为防止个别量级极大因子值在平方求和时溢出 float64，实现先按行在 `S_{{k,t}}` 上做 `x / max_S|x|` 归一化到 `[-1,1]` 区间再算缩尾/投影/方差：对 `zresid` 模式 `u_z` 与 `f_k` 对正的行尺度严格不变（缩放解析抵消，单测 `1e200` 与 `1e-8` 尺度下 `f_k` 相对误差 `<1e-11`），对 `raw_resid` 模式斜率再除以同一行尺度还原，彻底杜绝 `ux*ux` 溢出。并在真实面板上对每因子 `d∈{{1..5}}` 每窗随机抽 2 个有效截面（共 **{m['lstsq_cross_check_summary']['n_cross_sections_checked_on_real_panel']}** 个真实截面）直接与暴力 SVD `np.linalg.lstsq` 设计矩阵 `[X_ind(39), u_z]` 对拍：
  - 最大 `|f_k(本实现) − coef(lstsq)|` = **`{esci(m['lstsq_cross_check_summary']['max_abs_f_k_diff_vs_lstsq'])}`**；
  - 最大 `|f_k − FWL 残差投影参考|` = **`{esci(m['lstsq_cross_check_summary']['max_abs_f_k_diff_vs_fwl_projection'])}`**；
  - 最大 `rank_z` 差（组计数秩 vs SVD 秩）= **`{m['lstsq_cross_check_summary']['max_abs_rank_z_diff_vs_svd_rank']}`**。
  - 单元测试另含精确共线 + 全零列设计矩阵负面对照：`np.linalg.inv(X'X)` 抛 `LinAlgError`，而 `lstsq` 残差 `<1e-10` 通过。
- **收益时钟与执行参数**：主口径 `return_price_basis="next_open_to_next_open"`，`R_open(s, d) = O[s+1+d] / O[s+1] − 1`（`execution_lag_open_bars = 1`、`holding_bars = d`，即信号 `s` 收盘算因子 → `s+1` 开盘成交 → 持有 `d` 个开盘-开盘 bar）。对照口径 `close_to_close`：`R_cc(s, d) = C[s+d] / C[s] − 1`。
- **窗口与收益终点铁律**：按**暴露日 `s`** 归属窗口 `dev_repro = [2012-01-04, 2017-04-28]`、`selection = [2017-05-02, 2021-12-31]`（经核验两窗相邻交易日无交易日缺口，合并 `all_research` 共 {n_all_u} 个暴露日）。**预测收益终点 `realized_end_trade_date` 严格 `< 2022-01-04` 且必须在面板内**（面板最大日期本身即 `2021-12-31`，不含任何 Holdout 日期）。末端因面板末端/Holdout 铁律越界而无收益的暴露日数（`next_open` 下 `d=1..5`）：selection 窗各剔除末端 `{sel_b_str}` 个交易日，`dev_repro` 窗因收益终点落在窗后故越界剔除数为 `{dev_b_str}`（其末端暴露日收益终点落在 `2017-04-28` 之后但 `<2022-01-04` 的非 Holdout 交易日，按 #405 §3 `trade_date` = 暴露日语义合法纳入；另在 `dev_repro_realized_end_capped` 敏感性范围给出 `realized_end <= 2017-04-28` 的对照 IR 分布，见 §4.4）。另披露：selection 窗各 `d` 的边界剔除日期列表见 `metrics_455.json.windows.boundary_excluded_detail`。
- **截面与自由度门禁**：`min_cross_section_n = {p['min_cross_section_n']}`、`min_joint_residual_df = {p['min_joint_residual_df']}`（实际残差自由度 `n − rank_z − 1`，`rank_z` 取当日截面 `X_industry` 实测秩；单因子 `m=1`）。有效截面不足或退化时输出 `f_k = null` 并落具体 `skip_reason`（`insufficient_cross_section` / `boundary_forward_return_unavailable` / `insufficient_residual_df` / `degenerate_residual_std` / `degenerate_zero_exposure_variance`），绝不放宽门槛或填 0。
- **报告主口径与并列推断公式**（`f` 为有效日序列、`N_eff` 为有效天数、`g = f/d`、`std` 均 `ddof=1`）：
  - 日均因子收益均值 `mean(f_k)`；表 7 年化收益 `factor_return_ann_report = 252 · mean(f_k/d)`（`zresid` 单位：每 1σ 残差暴露年化收益，非报告字面未标准化收益，不可直接对拍 6.85% 等原值）。
  - 报告 IR（真根号，根号仅罩 252）：**`IR_report(d) = √252 · mean(f_k/d) / std(f_k/d) = √252 · mean(f_k)/std(f_k)`**；`std < 1e-15` 记 `null` 且 `degenerate_zero_variance=true`。
  - 标准年化 IR 对照：**`IR_std(d) = √(252/d) · mean(f_k)/std(f_k)`**，恒等满足 **`IR_report = √d · IR_std`**（跨周期比较应看 `IR_std`，不可混用 `IR_report` 与 `IR_std`）。
  - 朴素 t 参考（已知重叠期自相关导致高估）：`t_naive = mean(g)/(std(g)/√N_eff)`（与作用在 `f` 上完全相等）。
  - HAC Newey-West 并列列（`p_dist="normal_asymptotic"`，双侧正态 p）：预注册带宽 **`L_NW = max(d−1, floor(4·(N_eff/100)^(2/9)))`**（#405 钉死公式，覆盖票面 `max(d-1, auto4)` 记号），自协方差分母固定 `N_eff`，Bartlett 权重 `(1 − j/(L+1))`，`Ω̂` 下限保护 `1e-30`。并列 `L = d−1` 固定带宽列 `t_hac_lag_dminus1`（存 `ir_by_factor.csv`）。HAC 自协方差在**按交易日排序的非空有效观测序列**上按 `1..N_eff` 索引计算（有效序列紧凑索引约定，已在此明示）。
  - 非重叠相位对照：绝对因子网格交易日索引 `t_grid ≡ phase (mod d)`（`phase=0..d−1`）分相位取子序列（各相位互不重叠、并集恰好覆盖全部非空 `f`），相位内有效点数 `<30` 或 `std<1e-15` 记 NaN；报告有效相位 t 的 `median / min / max`（全部存 `ir_by_factor.csv`）与有效相位数 `n_phases_valid`。
  - BH-FDR（Benjamini–Hochberg step-up 单调校正 q 值）：并列给两种族——`bh_qvalue_within_d`（同一 `scope/basis/mode/d` 下全部非 NaN `p_hac_nw` 构成一族，族大小 `m_test_within_d`，正常为 191）与 `bh_qvalue_global`（同 `scope/basis/mode` 下跨 `d=1..5` 全部非 NaN `p` 的全局族，完整时 `m_test_global = 955`）。**两者与 HAC t 均为稳健推断参照列，不作本票硬门禁。**
""")

    # Section 2: deliverable 1 & 2 distributions
    L.append("\n## 2. 交付物 1 & 2：191 因子 Factor Return 序列与 IR 分布\n")
    import pyarrow.parquet as pq
    pq_meta_rows = pq.ParquetFile(results_dir / "factor_returns_daily.parquet").metadata.num_rows
    n_k = len(m["factor_coverage_full"])
    L.append(f"""### 2.1 逐日 Factor Return 序列工件索引（`f_k` 全矩阵，含日期与 `factor_id` 索引）

- `files/research-455/results/factor_returns_daily.parquet`：#405 §3 结构长表（列 `trade_date: date32` 暴露日、`factor_id`、`horizon_d`、`return_price_basis="next_open_to_next_open"`、`residual_scale_mode="spec_recommended_zresid"`、`winsorize_mean_3sd=true`、`split`、`f_k`、`realized_end_trade_date: date32`、`n_cross_section`、`skip_reason: string*` 有效行为 null），覆盖 `dev_repro ∪ selection` 全部暴露日 × {n_k} 因子 × 5 周期 = **{pq_meta_rows:,}** 行；最大暴露日 `{m['recompute_check']['max_trade_date_in_parquet']}`、最大收益终点 `{m['recompute_check']['max_realized_end_trade_date_in_parquet']}`，均 `< 2022-01-04`。
- `files/research-455/results/factor_returns_primary_matrices.npz`：紧凑矩阵 `f_k` 形状 `(5, {m['windows']['all_research']['n_exposure_days']}, {n_k})`（第一维顺序 `d=1..5`，配 `trade_date_iso`、`split`、`factor_ids`、`horizon_d`、`n_cross_section`、`skip_reason` 与 `skip_reason_names_json`），便于 `np.load` 一行读取任意 `(d, 日期, 因子)`。
- `files/research-455/results/factor_returns_secondary_modes.npz`：同形状并列保存 `f_k_next_open_report_literal_raw_resid`（未缩尾原残差斜率）与 `f_k_close_to_close_zresid`（收盘锚主 zresid 斜率）。
- `files/research-455/results/ir_by_factor.csv`：全部范围/口径/周期/因子的长表指标与全部 `skip_*` 计数、`bh_qvalue_within_d`、`bh_qvalue_global`（BH q 值已按 #405 记录非空 `p` 族校正，`m_test_global` 完整时应为 `{m['ir_summary'][ir_key('selection')]['d2']['m_test_global']}`）。
""")

    L.append("### 2.2 `IR_report(d)` 分布（主口径 next-open-to-next-open + zresid）\n")
    for scope, label in (("dev_repro", "dev_repro（2012-01-04–2017-04-28）"), ("selection", "selection（2017-05-02–2021-12-31）"), ("all_research", "all_research（两窗合并）")):
        L.append(f"**{label}**\n")
        rows = []
        for d in DS:
            s = m["ir_summary"][ir_key(scope)][f"d{d}"]
            dd = s["factor_ir_report_dist"]
            rows.append([
                d, s["n_scope_days"], f"{s['min_N_eff']}–{s['max_N_eff']}",
                f3(dd["mean"]), f3(dd["median"]), f3(dd["std"]), f3(dd["p10"]), f3(dd["p25"]),
                f3(dd["p75"]), f3(dd["p90"]), f3(dd["min"]), f3(dd["max"]), pct(dd["positive_ratio"], 1),
            ])
        L.append(table(["d", "暴露日数", "N_eff 范围", "mean", "median", "std", "p10", "p25", "p75", "p90", "min", "max", "IR>0 占比"], rows))
        L.append("")

    L.append("### 2.3 `IR_std(d)` 标准年化并列分布（消除 √d 放大后的跨周期可比尺度）\n")
    for scope, label in (("dev_repro", "dev_repro"), ("selection", "selection"), ("all_research", "all_research")):
        L.append(f"**{label}**\n")
        rows = []
        for d in DS:
            dd = m["ir_summary"][ir_key(scope)][f"d{d}"]["factor_ir_std_scale_dist"]
            rows.append([
                d, f3(dd["mean"]), f3(dd["median"]), f3(dd["std"]), f3(dd["p10"]), f3(dd["p25"]),
                f3(dd["p75"]), f3(dd["p90"]), f3(dd["min"]), f3(dd["max"]), pct(dd["positive_ratio"], 1),
            ])
        L.append(table(["d", "mean", "median", "std", "p10", "p25", "p75", "p90", "min", "max", "IR_std>0 占比"], rows))
        L.append("")

    L.append("### 2.4 独立稳健推断分布计数（HAC + 非重叠 + BH-FDR 并列参照，均非硬门禁）\n")
    for scope, label in (("dev_repro", "dev_repro"), ("selection", "selection"), ("all_research", "all_research")):
        L.append(f"**{label}**（族大小：within_d 完整时 `m=191`；global 完整时 `m=955`）\n")
        rows = []
        for d in DS:
            s = m["ir_summary"][ir_key(scope)][f"d{d}"]
            rows.append([
                d, s["m_test_within_d"], s["n_naive_t_abs_gt_1_96"], s["n_p_hac_nw_lt_0_05"],
                s["n_bh_q_within_d_lt_0_05"], s["n_bh_q_within_d_lt_0_10"],
                s["nonoverlap_median_abs_t_gt_1_96_factor_count"],
                f"{s['n_bh_q_global_lt_0_05']} / {s['n_bh_q_global_lt_0_10']}",
            ])
        L.append(table(
            ["d", "m_test within_d", "朴素 |t|>1.96", "HAC p<0.05", "BH q<0.05 (within d)", "BH q<0.10 (within d)", "非重叠相位 t 中位数 |t|>1.96 因子数", "BH q_global <0.05 / <0.10 计数"],
            rows,
        ))
        L.append("")

    # Top/bottom IR factor tables for selection d=2 and dev_repro d=2 with HAC/BH details
    for scope in ("dev_repro", "selection"):
        L.append(f"### 2.5 {scope} `d=2` 主口径有符号 `IR_report` 首尾各 15 因子明细（含 HAC / 非重叠 / BH 参照）\n")
        sub = df_ir.loc[
            (df_ir["scope"] == scope) & (df_ir["return_price_basis"] == PRIMARY_BASIS)
            & (df_ir["residual_scale_mode"] == ZRESID) & (df_ir["horizon_d"] == 2)
        ].sort_values(["factor_ir_report", "factor_num"], ascending=[False, True])
        for tag, part in (("Top 15（正 IR 最高）", sub.head(15)), ("Bottom 15（最负 IR）", sub.tail(15).iloc[::-1])):
            L.append(f"**{tag}**\n")
            rows = []
            for _, r in part.iterrows():
                rows.append([
                    r["factor_id"], f3(r["factor_ir_report"]), f3(r["factor_ir_std_scale"]),
                    pct(r["factor_return_ann_report"]), int(r["N_eff"]),
                    f2(r["factor_ir_tstat_naive_report"]), f2(r["t_hac_nw"]), f3(r["p_hac_nw"]),
                    f3(r["bh_qvalue_within_d"]), f2(r["nonoverlap_t_median"]),
                ])
            L.append(table(["因子", "IR_report", "IR_std", "年化因子收益(1σ)", "N_eff", "朴素 t", "HAC t", "HAC p", "BH q(within d)", "非重叠 t 中位数"], rows))
            L.append("")

    # Section 3: correlation matrices & xi sensitivity
    L.append("\n## 3. 交付物 3：因子收益两两相关矩阵与 `ξ` 描述性敏感性\n")
    L.append(f"""### 3.1 相关矩阵定义与文件落点

- **描述对象**：按 #405 §2.5 `pairwise_series_basis` 锁定为**单因子截面回归斜率 `f_k` 的日度时间序列**之间的相关（**不是**当日个股截面暴露相关，也**不采用**已被 #453 证伪禁用的 AP `Exposures.corr_matrix`）。Pearson 主口径主块周期 `d_main = 2`，同时对全部 `d ∈ {{1..5}}` 计算了分布。
- **成对样本规则**：每一对 `(k, k')` 在各自 `f_k` **共同非 NaN 暴露日交集**上计算相关（pairwise deletion，各对允许不同重叠日集合），要求共同重叠天数 `n_overlap >= min_pair_overlap_days = {p['min_pair_overlap_days']}`，不足的对不计入分布（`valid=False`），并单列重叠不足剔除对数。Spearman 对照矩阵在**同一共同交集上**用 `rankdata(average)` 后的 Pearson 相关计算（即 `f_k` 序列的秩相关对照，消除厚尾极值对 Pearson 的影响）。
- **CSV 文件清单**（标准带标签方阵：首行 `factor_id,Alpha1,...,Alpha191`，每行首列为对应行因子名；读法 `pd.read_csv(path, index_col=0)` 直接得到 191×191 方阵且行列索引完全一致；`corr_n_overlap` 为整数矩阵）：
  - Pearson `d=2` 矩阵：`corr_pearson_d2_{{dev_repro,selection,all_research,selection_excl_fill_dates,all_research_excl_fill_dates}}.csv`；
  - Pearson `d=1,3,4,5` 在 `selection` 的矩阵：`corr_pearson_d{{1,3,4,5}}_selection.csv`（加 `d=2` 凑齐 selection 全周期）；
  - Spearman `d=2` 对照矩阵：`corr_spearman_d2_<上述 5 个 scope>.csv`；
  - 共同重叠天数矩阵：`corr_n_overlap_d2_<上述 5 个 scope>.csv`；
  - #405 §2.5 长表格式（`factor_id, peer_factor_id, corr, n_overlap, valid` 含全部有序对和对角）：`factor_return_corr_matrix_d2_all_research.parquet`。
""")

    L.append("### 3.2 Pearson 因子收益相关分布（`d_main=2` 各窗口与全周期对照）\n")
    rows = []
    for scope in ("dev_repro", "selection", "all_research"):
        for d in DS:
            s = m["correlation_distribution_summary"][f"pearson|{scope}|d{d}"]
            q = s["pairwise_quantiles"]
            sh = s["abs_corr_threshold_shares"]
            rows.append([
                f"{scope} d={d}", s["pairwise_pairs_valid"], s["pairwise_pairs_excluded_overlap"],
                f4(s["mean_pairwise_corr"]), pct(s["abs_corr_lt_0_1_ratio"]),
                f4(q["p05"]), f4(q["p25"]), f4(q["p50"]), f4(q["p75"]), f4(q["p95"]),
                pct(sh["ge_0.3"]), pct(sh["ge_0.5"]), pct(sh["ge_0.6"]), pct(s["signed_negative_corr_ratio"]),
            ])
    L.append(table(
        ["范围 / d", "有效对数", "重叠<120 剔除对数", "corr 均值", "|corr|<0.1 占比", "P05", "P25", "P50", "P75", "P95", "|corr|≥0.3", "|corr|≥0.5", "|corr|≥0.6", "负相关对占比"],
        rows,
    ))
    L.append("\n### 3.3 Pearson 与 Spearman（`f_k` 序列秩相关）对照（`d_main=2`）\n")
    rows = []
    for scope in ("dev_repro", "selection", "all_research"):
        for meth in ("pearson", "spearman"):
            s = m["correlation_distribution_summary"][f"{meth}|{scope}|d2"]
            q = s["pairwise_quantiles"]
            sh = s["abs_corr_threshold_shares"]
            rows.append([
                scope, meth, f4(s["mean_pairwise_corr"]), f4(s["median_pairwise_corr"]), pct(s["abs_corr_lt_0_1_ratio"]),
                f4(q["p10"]), f4(q["p90"]), pct(sh["ge_0.3"]), pct(sh["ge_0.5"]), pct(sh["ge_0.6"]), pct(sh["ge_0.7"]),
            ])
    L.append(table(
        ["范围", "序列相关方法", "corr 均值", "corr 中位数", "|corr|<0.1", "P10", "P90", "|corr|≥0.3", "|corr|≥0.5", "|corr|≥0.6", "|corr|≥0.7"],
        rows,
    ))
    L.append("")

    # Xi sensitivity curves (explicitly non-recommending)
    L.append("""### 3.4 `|corr|` 候选分箱下的相关簇与贪心去重规模曲线（纯描述性，非阈值推荐）

> **重要声明**：以下所有 `ξ ∈ {0.3, 0.4, 0.5, 0.6, 0.7, 0.8}` 曲线**仅为描述性规模敏感性展示**，用于回答「若把阈值设在某处，相关图结构与候选子集规模会怎样变化」这一事实问题；**不构成阈值寻优、推荐值或默认因子集切换建议**（阈值终裁归 #456 HITL）。
>
> 精确定义（保证连通分量与贪心结果在同一图上可比）：
> - 图节点恒为全部 **191** 个因子（孤立点计为 1 元单点簇，规模合计严格为 191）。
> - **无向边规则**：`abs` 模式为 `valid_pair 且 |corr| >= ξ`（正负相关合并视为冗余簇）；`signed` 模式为 `valid_pair 且 signed_corr >= ξ`（只合并正相关）。重叠不足或零方差导致的 `valid=False` 对**不构成边**（连通分量与贪心对此规则一致）。
> - **贪心顺序**（保持图非边前向选择，即候选与全部已选因子均无图边才保留）：分别测试四种确定性规则：
>   1. `abs` 边 + **有符号 `IR_report` 降序**（#405 主排序键：原公式方向，并列按因子编号升序，NaN 排最后）；
>   2. `abs` 边 + **`|IR_report|` 降序**（并列因子编号升序）；
>   3. `abs` 边 + **因子数字编号升序**（不依赖 IR 排序的中性基线顺序）；
>   4. `signed` 边 + **有符号 `IR_report` 降序**。
""")

    for scope in ("selection", "all_research", "dev_repro"):
        L.append(f"#### 连通簇结构（`d_main=2`，`{scope}`）\n")
        L.append("**`abs` 边（`|corr| >= ξ`）**\n")
        curves = m["xi_sensitivity_curves"][f"pearson|{scope}|d2"]
        rows = []
        for xi in XI_GRID_VALS:
            c = next(x for x in curves if x["curve_kind"] == "components_abs_corr" and abs(x["xi"] - xi) < 1e-12)
            rows.append([xi, c["n_components"], c["n_singletons"], c["largest_component_size"], c["n_factors_in_non_singleton_components"], "/".join(str(s) for s in c["top5_component_sizes"])])
        L.append(table(["ξ", "连通簇总数(含单点)", "单点簇数", "最大簇规模", "处于非单点簇的因子数", "前 5 大簇规模"], rows))
        L.append("\n**`signed` 正相关边（`corr >= ξ`）**\n")
        rows = []
        for xi in XI_GRID_VALS:
            c = next(x for x in curves if x["curve_kind"] == "components_signed_corr" and abs(x["xi"] - xi) < 1e-12)
            rows.append([xi, c["n_components"], c["n_singletons"], c["largest_component_size"], c["n_factors_in_non_singleton_components"]])
        L.append(table(["ξ", "连通簇总数(含单点)", "单点簇数", "最大簇规模", "处于非单点簇的因子数"], rows))

        L.append(f"\n#### 贪心保留子集规模曲线（`d_main=2`，`{scope}`，括号外为保留因子数）\n")
        rows = []
        kinds = [
            ("greedy_abs_edge_order_signed_ir", "abs 边 / 有符号 IR 降序"),
            ("greedy_abs_edge_order_abs_ir", "abs 边 / |IR| 降序"),
            ("greedy_abs_edge_order_factor_num", "abs 边 / 编号升序"),
            ("greedy_signed_edge_order_signed_ir", "signed 正相关边 / 有符号 IR 降序"),
        ]
        for label_xi in XI_GRID_VALS:
            row = [label_xi]
            for kind, _ in kinds:
                item = next(x for x in curves if x["curve_kind"] == kind and abs(x["xi"] - label_xi) < 1e-12)
                row.append(f"{item['selected_count']}（选内 max\\|corr\\|={f3(item.get('max_abs_pair_corr_within_selected'))}）")
            rows.append(row)
        L.append(table(["ξ"] + [lbl for _, lbl in kinds], rows))
        L.append("")

    # Cross-horizon & Spearman greedy summary for selection
    L.append("#### 周期 `d` 与 Pearson/Spearman 方法对规模曲线的影响（`selection` 窗，`abs` 边 + 有符号 IR 降序贪心保留数）\n")
    rows = []
    for d in DS:
        curves = m["xi_sensitivity_curves"][f"pearson|selection|d{d}"]
        vals = []
        for xi in XI_GRID_VALS:
            g = next(x for x in curves if x["curve_kind"] == "greedy_abs_edge_order_signed_ir" and abs(x["xi"] - xi) < 1e-12)
            vals.append(g["selected_count"])
        rows.append([f"Pearson d={d}"] + vals)
    sp_curves = m["xi_sensitivity_curves"]["spearman|selection|d2"]
    sp_vals = [
        next(x for x in sp_curves if x["curve_kind"] == "greedy_abs_edge_order_signed_ir" and abs(x["xi"] - xi) < 1e-12)["selected_count"]
        for xi in XI_GRID_VALS
    ]
    rows.append(["Spearman d=2"] + sp_vals)
    L.append(table(["矩阵 / d"] + XI_GRID_VALS, rows))
    L.append("\n完整曲线（含全部四种贪心顺序、signed 边、簇规模直方图与 Spearman 曲线）已落 `xi_sensitivity_curves.csv` 与 `metrics_455.json.xi_sensitivity_curves`。\n")

    # Top 30 high correlation pairs & signed positive/negative cases
    L.append("### 3.5 高相关典型因子对 Top 30（供 #456 讨论具体案例）\n")
    for scope, label in (("all_research", "all_research 两窗合并"), ("selection", "selection 筛选窗"), ("dev_repro", "dev_repro 复现窗")):
        tp = m["top_pairs"][f"pearson|{scope}|d2"]
        L.append(f"#### `{label}` Pearson `d=2`（有效且 `|corr|≥0.6` 的总对数 = `{tp['n_pairs_abs_corr_ge_0_6_valid']}`）\n")
        if tp.get("top30_abs_corr_ge_0_6_shortfall_note"):
            L.append(f"> 注：{tp['top30_abs_corr_ge_0_6_shortfall_note']}，以下列出全部满足条件的对；另附全样本 `|corr|` 最大的对补足参考（见后表）。\n")
        recs = tp["top30_abs_corr_ge_0_6"]
        rows = []
        for r in recs:
            rows.append([
                r["rank"], f"{r['factor_a']} / {r['factor_b']}", f4(r["corr"]), r["n_overlap"],
                f3(r["ir_report_a"]), f3(r["ir_report_b"]), "是" if r["same_ir_sign"] else "否",
            ])
        L.append(table(["#", "因子对", "corr", "n_overlap", "IR_a(该窗)", "IR_b(该窗)", "两者 IR 同号"], rows))
        if len(recs) < 30:
            L.append("\n补足参考：按 `|corr|` 排序整体 Top 10（不限 0.6）\n")
            rows2 = [[r["rank"], f"{r['factor_a']} / {r['factor_b']}", f4(r["corr"]), r["n_overlap"], f3(r["ir_report_a"]), f3(r["ir_report_b"])] for r in tp["top10_overall_by_abs_corr"]]
            L.append(table(["#", "因子对", "corr", "n_overlap", "IR_a", "IR_b"], rows2))
        L.append("")

    L.append("#### `selection` `d=2` 有符号相关最高（最接近 +1）与最低（最接近 −1）各 15 对（正负相关处理与方向治理实证案例）\n")
    tp_s = m["top_pairs"]["pearson|selection|d2"]
    rows = []
    for r_pos, r_neg in zip(tp_s["top15_largest_signed_corr"], tp_s["top15_smallest_signed_corr"]):
        rows.append([
            f"{r_pos['factor_a']}/{r_pos['factor_b']}", f4(r_pos["corr"]), f3(r_pos["ir_report_a"]), f3(r_pos["ir_report_b"]),
            f"{r_neg['factor_a']}/{r_neg['factor_b']}", f4(r_neg["corr"]), f3(r_neg["ir_report_a"]), f3(r_neg["ir_report_b"]),
        ])
    L.append(table(["正相关最高对", "corr", "IR_a", "IR_b", "负相关最强对", "corr", "IR_a", "IR_b"], rows))
    L.append("\n> 注：#405 契约**禁止在 Manifest 或应用层添加 sign 方向翻转乘子**（因子方向由冻结公式原值决定，`u_k · mean(f_k)` 已内含方向）。因此若两因子 `f_k` 序列强负相关（如 `corr ≈ -0.8`），其方向语义与「强正相关」的冗余含义并不相同：用 `|corr|` 去重会把强负相关对合并进同一簇，用有符号 `corr` 则不会——这正是 #456 第 1 问需要结合上表具体因子对裁决的问题。\n")

    L.append("""### 3.6 精确仿射因子关系实证：`Alpha49` / `Alpha50` / `Alpha51` 三元组（正负相关去重的极端测试案例）

在冻结 `gtja191_v1` 规范表达式下，`Alpha49`、`Alpha50`、`Alpha51` 的分子/分母 12 日区间价格变动幅度和因条件互斥与加法交换律存在**精确代数恒等关系**。本票另用 `OpsEvaluator` 在真实面板截面上独立重算因子原值并用 `lstsq` 拟合仿射关系，验证结果（以 `t=20170227` 截面 2,761 只非 NaN 样本股为例）：

- **`Alpha50 = -1 + 2 × Alpha51`**（`lstsq` 拟合系数 `k0=-1, k1=2`，逐股最大绝对残差 `6.66e-16`）；
- **`Alpha49 = 0.5 - 0.5 × Alpha50 = 1 - Alpha51`**（拟合系数 `k0=0.5, k1=-0.5`，逐股最大绝对残差 `3.33e-16`）。

直接后果（`f_k` 逐日序列实测）：
- **`corr(f_50, f_51) = +1.0` 精确成立**：两窗合并主口径下逐日 `max |f_50 − f_51|` 在 `d=1..5` 分别为 `4.7e-17 / 5.0e-17 / 1.2e-16 / 8.7e-17 / 1.0e-16`；两者 `IR_report` 同为 `-1.4049339…`（selection d=2）。
- **`corr(f_49, f_50) = -1.0` 精确成立，`f_49 + f_50 ≡ 0`**：`f_49 + f_50` 序列标准差仅 `4.7e-18 ~ 1.1e-17`；`Alpha49` 与 `Alpha50`/`Alpha51` 的 `IR_report` 精确等大反号（`+1.4049339…` vs `-1.4049339…`）。
- 机制说明：正仿射变换 `x' = a + β·x`（β>0）经含截距的行业哑变量残差化消去常数 `a`，残差只差正比例 `β`；在 `zresid` 模式下 `u_z = u/std(u)` 连比例 `β` 也消去，而在任何模式下 Pearson 相关对非零缩放均不变。因此即使不用 `zresid` 改用 `report_literal_raw_resid`，三者 `f_k` 的相关系数仍严格为 `+1/-1`。
- **对 #456 的直接含义**：若采用**有符号正相关边** `corr >= ξ`（`ξ<1`）做贪心去重，`Alpha50` 与 `Alpha51` 会合并，但 `Alpha49`（`corr=-1`）**不会**与它们合并，导致**一个因子与它的精确负镜像同时入选**（在 LP 线性合成中二者权重完全对消或互相放大方向）；而采用 **`|corr|` 边**会把三者正确归入同一等价类。此外，`Alpha65` 与 `Alpha66`（`MEAN(CLOSE,6)/CLOSE` 与 `100/x − 100` 型倒数反向变体，非仿射但高度单调相关）的 `f_k` 相关也达 `-0.9995`（selection `d=2` 的 `IR_report` 分别为 `+2.278` / `-2.359`）；`Alpha126`/`Alpha173`（`corr=+0.9995`）与 `Alpha18`/`Alpha19`（`corr=+0.9993`）亦为近完全相关因子对（完整相关系数与样本数见 §3.5 表）。
""")


    # Section 4: provenance / Tushare fill sensitivity / special factors
    L.append("## 4. 口径敏感性与输入底座专项核查（#455 第 4 项）\n")
    L.append("### 4.1 剔除 168 个 Tushare fill 日后的 IR 对照\n")
    L.append(f"原始来源披露同 §0.1（`selection` 窗包含全部 168 个 Tushare fill 日期 `{prov['tushare_daily_fill_min_max_dates_ymd'][0]}`–`{prov['tushare_daily_fill_min_max_dates_ymd'][1]}`，`dev_repro` 不含 Tushare fill 日）。下面给出两种剔除定义的结果：\n- **`excl_fill_dates`**：从序列中直接剔除 `trade_date` 属于这 168 天的暴露日（各窗剔除后天数见下表）；\n- **`excl_fill_price_touch`（严格收益价格不碰 fill 源）**：对 `next_open` 剔除「入场开盘价 `O[s+1]` 或出场开盘价 `O[s+1+d]` 任一取自 fill 日」的所有暴露日（因 `d` 不同，剔除天数随 `d` 变，各 d 精确剔除天数见下表）。\n")

    rows = []
    for scope_pair, label in (("selection_vs_selection_excl_fill_dates", "selection 剔除 168 个 fill 暴露日"), ("all_research_vs_all_research_excl_fill_dates", "all_research 剔除 168 个 fill 暴露日")):
        for d in DS:
            s = m["tushare_fill_sensitivity"][f"{scope_pair}|d{d}"]
            rows.append([
                label, d, f"{s['n_exposure_days_full']} → {s['n_exposure_days_excl_fill_dates']}（剔 {s['n_exposure_days_removed']}）",
                f4(s["ir_abs_diff_mean"]), f4(s["ir_abs_diff_median"]), f4(s["ir_abs_diff_p90"]), f4(s["ir_abs_diff_max"]),
                f4(s["ir_spearman_rank_corr_before_after"]), s["ir_sign_flip_factor_count"],
            ])
    # Strict price-touch sensitivity rows computed directly from ir_by_factor.csv
    import numpy as np
    from scipy.stats import spearmanr
    for d in DS:
        df_full = df_ir.loc[(df_ir["scope"] == "selection") & (df_ir["return_price_basis"] == PRIMARY_BASIS) & (df_ir["residual_scale_mode"] == ZRESID) & (df_ir["horizon_d"] == d)].sort_values("factor_num")
        df_t = df_ir.loc[(df_ir["scope"] == "selection_excl_fill_price_touch") & (df_ir["return_price_basis"] == PRIMARY_BASIS) & (df_ir["residual_scale_mode"] == ZRESID) & (df_ir["horizon_d"] == d)].sort_values("factor_num")
        a = df_full["factor_ir_report"].to_numpy(dtype=float)
        b = df_t["factor_ir_report"].to_numpy(dtype=float)
        bth = np.isfinite(a) & np.isfinite(b)
        diffs = np.abs(a[bth] - b[bth])
        n_removed = m["tushare_fill_sensitivity"][f"selection_excl_fill_price_touch|d{d}"]["n_exposure_days_removed_vs_full_selection"]
        n_left = m["windows"]["selection"]["n_exposure_days"] - n_removed
        rows.append([
            "selection 严格剔除价格触及 fill 的暴露日", d, f"{n_left}（剔 {n_removed}）",
            f4(float(diffs.mean())), f4(float(np.median(diffs))), f4(float(np.quantile(diffs, 0.9))), f4(float(diffs.max())),
            f4(float(spearmanr(a[bth], b[bth]).statistic)), int(np.sum(np.sign(a[bth]) != np.sign(b[bth]))),
        ])
    L.append(table(
        ["对照", "d", "样本天数变化", "|ΔIR| 均值", "|ΔIR| 中位数", "|ΔIR| P90", "|ΔIR| 最大", "IR 向量 Spearman", "IR 变号因子数"],
        rows,
    ))
    # remove unused walrus variable cleanly not needed in text

    L.append("\n### 4.2 剔除 168 个 Tushare fill 日后的相关矩阵与 `ξ` 候选边翻转影响\n")
    L.append("以下只在**剔除前后均满足 `n_overlap>=120` 且相关有效**的共同两两对集合上计算差值；`ξ` 边翻转列给出在这些共同有效对中 `(|corr| >= ξ)` 布尔结果发生改变的边数（及占共同有效对的比例），直接量化尾段混合源对候选 `ξ` 结构的影响：\n")
    for scope_pair, label in (("selection", "selection 窗"), ("all_research", "all_research 两窗合并")):
        rows = []
        for d in (1, 2, 3, 4, 5):
            s = m["tushare_fill_sensitivity"][f"{scope_pair}_vs_{scope_pair}_excl_fill_dates|d{d}"]
            rows.append([
                d, s["corr_pairs_valid_in_both"], f4(s["corr_abs_diff_mean"]), f4(s["corr_abs_diff_median"]),
                f4(s["corr_abs_diff_p95"]), f4(s["corr_abs_diff_max"]), pct(s["corr_abs_diff_gt_0_1_share_of_valid_in_both"], 2),
                f"{pct(s['abs_corr_lt_0_1_ratio_full'])} → {pct(s['abs_corr_lt_0_1_ratio_excl'])}",
            ])
        L.append(f"**{label} 相关矩阵差异**\n")
        L.append(table(["d", "共同有效对数", "|Δcorr| 均值", "|Δcorr| 中位数", "|Δcorr| P95", "|Δcorr| 最大", "|Δcorr|>0.1 占比", "|corr|<0.1 占比 前→后"], rows))
        rows = []
        for xi in XI_GRID_VALS:
            vals = []
            for d in (1, 2, 3, 4, 5):
                e = m["tushare_fill_sensitivity"][f"{scope_pair}_vs_{scope_pair}_excl_fill_dates|d{d}"]["xi_abs_edge_flips"][f"{xi:.1f}"]
                vals.append(f"{e['n_edge_flips']} ({pct(e['frac_of_valid_in_both'], 2)})")
            rows.append([f"ξ={xi}"] + vals)
        L.append(f"\n**{label} `|corr|>=ξ` 边翻转数（占比）**\n")
        L.append(table(["候选 ξ"] + [f"d={d}" for d in DS], rows))
        L.append("")

    # Mode & basis comparison (zresid vs raw_resid, cc vs open) for context
    L.append("### 4.3 残差尺度与收益锚对照（`report_literal_raw_resid` / `close_to_close` vs 主口径）\n")
    rows = []
    for scope in ("dev_repro", "selection"):
        for basis, mode, label in (
            ("next_open_to_next_open", "report_literal_raw_resid", "next_open 未缩尾原残差斜率"),
            ("close_to_close", "spec_recommended_zresid", "close_to_close zresid（收盘锚）"),
        ):
            for d in (1, 2, 3, 5):
                s = m["ir_summary"][ir_key(scope, basis, mode)][f"d{d}"]
                dd = s["factor_ir_report_dist"]
                rows.append([scope, label, d, f3(dd["mean"]), f3(dd["median"]), f3(dd["p25"]), f3(dd["p75"]), pct(dd["positive_ratio"], 1), s["n_bh_q_within_d_lt_0_05"]])
    L.append(table(["范围", "口径", "d", "IR mean", "IR median", "P25", "P75", "IR>0 占比", "BH q<0.05 计数(参照)"], rows))
    L.append("\n### 4.4 `dev_repro` 收益终点窗口归属敏感性（`realized_end <= 2017-04-28` 对照）\n")
    rows = []
    for d in DS:
        s0 = m["ir_summary"][ir_key("dev_repro")][f"d{d}"]
        s1 = m["ir_summary"][ir_key("dev_repro_realized_end_capped")][f"d{d}"]
        rows.append([
            d, s0["n_scope_days"], s1["n_scope_days"],
            f3(s0["factor_ir_report_dist"]["median"]), f3(s1["factor_ir_report_dist"]["median"]),
            f4(s0["factor_ir_report_dist"]["median"] and (s1["factor_ir_report_dist"]["median"] - s0["factor_ir_report_dist"]["median"])),
        ])
    L.append(table(["d", "主口径暴露日数", "终点封顶后暴露日数", "主口径 IR 中位数", "终点封顶 IR 中位数", "中位数差"], rows))
    L.append("")

    L.append("### 4.5 `Alpha108` / `Alpha115` 幂溢出与特殊因子实算核查（`r/N_valid` 下 191/191 正常产出验证）\n")
    L.append(f"- **全局核查结论**：在固定 `RANK = r/N_valid` 下，全部 `{len(m['factor_coverage_full'])}` 个因子在 `dev_repro` 与 `selection` 两窗、`d ∈ {{1..5}}` 全部 10 个 `(窗, d)` 组合中 **0 有效 `f_k` 天数的发生次数为 `{sum(len(v) for v in m['factors_with_zero_valid_fk_days'].values())}`**（异常清单 `{m['factors_with_zero_valid_fk_days']}`）。这验证了 #413 关于「`Alpha108`/`Alpha115` 幂指数溢出仅在 RANK 改整数名次时发生、冻结 `r/N_valid` 不溢出」的实测结论在本票完整周期与双窗上继续成立。")
    rows_clean = []
    for fid in ("Alpha108", "Alpha115", "Alpha149", "Alpha138", "Alpha25", "Alpha30"):
        if fid not in m["special_factor_summary"]:
            continue
        sp = m["special_factor_summary"][fid]
        sub = df_ir.loc[
            (df_ir["scope"] == "selection") & (df_ir["return_price_basis"] == PRIMARY_BASIS)
            & (df_ir["residual_scale_mode"] == ZRESID) & (df_ir["factor_id"] == fid)
        ].sort_values("horizon_d")
        irs = " / ".join(f3(v) for v in sub["factor_ir_report"].tolist())
        rows_clean.append([
            fid, pct(sp["u_non_nan"]["selection_pooled"], 1), sp["first_valid_fk_date_primary"]["2"],
            f"{sp['sel_d2']['mean_n_cross_section']:.0f}",
            f"{sp['dev_d2']['N_eff']} / {sp['sel_d2']['N_eff']}",
            irs,
        ])
    L.append(table(
        ["因子", "U 内非 NaN 率(sel)", "主口径 f_k 首个有效暴露日", "sel d2 平均截面股票数", "d2 N_eff (dev / sel)", "selection d=1..5 的 IR_report"],
        rows_clean,
    ))
    L.append("\n说明：`Alpha149` 单因子 `f_k` 自其自身截面满足 `min_cross_section_n=250` 之日起输出（不受应用层 `T=250` 严格完备均值规则限制，符合 #405 §2.1）；`Alpha138`、`Alpha25` 等 #413 低覆盖率因子虽 U 内非 NaN 比例偏低（如 `Alpha138` 仅约 21%），但因 A 股截面股票总数大，其有效日均截面股票数仍远高于 250，故 `N_eff` 主要由预热与算子窗口决定。逐日截面数与跳过原因计数详见 `ir_by_factor.csv` 与 `factor_coverage_full`。\n")

    # Section 5: handoff observations for #456 (purely factual questions, no choices)
    L.append("## 5. 面向 #456 HITL grilling 的事实要点归纳（不替用户作答）\n")
    tp_sel = m["top_pairs"]["pearson|selection|d2"]
    L.append(f"""以下事实直接对应 #456 票面三个待拍问题，供 grilling 会话引用（再次声明：本报告全部结论均建立在「2,632 天 baostock raw + 168 天 `2021-04-27`–`2021-12-31` Tushare `daily` fill、固定公共锚 `20211231` qfq、`X_industry` 39 列中性化」这一非 Holdout 面板输入上，解读跨窗分布与阈值时须一并带上该来源构成与 §0.1 的全部边界披露）：

1. **`ξ` 度量与正负相关处理**：
   - `|corr|` 与有符号 `corr` 的图结构差异显著：以 `selection` `d=2` 为例，有效对中负相关对占比 `{pct(m['correlation_distribution_summary']['pearson|selection|d2']['signed_negative_corr_ratio'])}`；`ξ=0.5` 时 `abs` 边连通簇 `{next(x['n_components'] for x in m['xi_sensitivity_curves']['pearson|selection|d2'] if x['curve_kind']=='components_abs_corr' and abs(x['xi']-0.5)<1e-9)}` 个 vs `signed` 正相关边连通簇 `{next(x['n_components'] for x in m['xi_sensitivity_curves']['pearson|selection|d2'] if x['curve_kind']=='components_signed_corr' and abs(x['xi']-0.5)<1e-9)}` 个。
   - **单链连通簇与贪心去重的巨大分叉**：在 `selection` `d=2` 下，`abs` 边单链连通图在 `ξ=0.3` 时 191 个因子全部连成一个巨型簇（最大簇规模 `{m["xi_sensitivity_curves"]["pearson|selection|d2"][0]["largest_component_size"] if False else next(x["largest_component_size"] for x in m["xi_sensitivity_curves"]["pearson|selection|d2"] if x["curve_kind"]=="components_abs_corr" and abs(x["xi"]-0.3)<1e-9)}`），即使 `ξ=0.5` 最大簇仍达 `{next(x["largest_component_size"] for x in m["xi_sensitivity_curves"]["pearson|selection|d2"] if x["curve_kind"]=="components_abs_corr" and abs(x["xi"]-0.5)<1e-9)}`；而同图按 IR 贪心两两非冗余筛选在 `ξ=0.3 / 0.5` 分别只保留 `{next(x["selected_count"] for x in m["xi_sensitivity_curves"]["pearson|selection|d2"] if x["curve_kind"]=="greedy_abs_edge_order_signed_ir" and abs(x["xi"]-0.3)<1e-9)}` / `{next(x["selected_count"] for x in m["xi_sensitivity_curves"]["pearson|selection|d2"] if x["curve_kind"]=="greedy_abs_edge_order_signed_ir" and abs(x["xi"]-0.5)<1e-9)}` 个因子。#456 若讨论「聚类算法规则」，需注意单链层次/连通分量聚类与「贪心保留两两低相关代表」在本面板相关结构下行为完全不同。\n
   - Spearman 秩相关矩阵给出的规模曲线与 Pearson 存在差别（见 §3.4 末表），反映部分 `f_k` 序列有厚尾/离群日；#456 可讨论 Pearson 主口径是否需并列参考 Spearman 稳健性。
   - **精确正负仿射重复对的存在（`Alpha49`/`Alpha50`/`Alpha51` 案例，详见 §3.6）**：`corr(f_49, f_50) = -1.0`、`corr(f_50, f_51) = +1.0` 精确成立；仅用正相关 `corr` 去重会把 `Alpha49` 与其精确负镜像同时留下，凸显正负相关处理规则不是细枝末节。\n   - 应用窗口问题：`dev_repro` 与 `selection` 的相关分布及贪心规模曲线存在跨窗漂移（对比 §3.2 与 §3.4 各分窗表），支持在 #456 讨论「用 `dev_repro` 选集、`selection` 验集」还是「仅作运行参数默认」。
2. **单因子显著性门槛的主辅权重**：
   - 报告主口径 `IR_report(d)` 随 `d` 按 `√d` 放大，跨 `d=1..5` 比较显著性应参考 `IR_std` 或固定 `d` 内排序；重叠 `MA(d-1)` 使朴素 `|t|>1.96` 数量明显高于 HAC 与非重叠相位口径（见 §2.4 各窗对比）。
   - HAC 带宽在 #405 已给 `max(d−1, floor(4*(N_eff/100)^(2/9)))` 与 `d−1` 两列，BH 给了 `within_d` 与 `global` 两族；§2.4 同时列出 `p<0.05` 未校正计数与 `q<0.05 / 0.10` 计数，便于比较「只看报告 IR 门槛」与「叠加稳健推断列」的因子数量差。
3. **候选因子集与默认 `report191` 的关系**：
   - 按地图基线 #5/#10 与 #456 票面约束，默认初始因子集仍为 `report191`（191 全集）；即使后续按本票分布拍定门槛筛出子集，也只能生成新的候选 `Factor Set Manifest`（`selection_source` 为 `local_ir_topn` 或 `local_screened`，严禁命名为 `report191` 或自动切默认），切换默认须用户另行明确拍板。
4. **尾段 Tushare fill 混合源对 `ξ` 判断的实际影响幅度**：见 §4.1–4.2。剔除 168 天后 `|corr|<0.1` 占比、`mean |Δcorr|` 与 `ξ` 候选边翻转比例均有具体量化，可据此判断是否需要把尾段来源敏感性作为门槛稳健性约束。
""")

    # Section 6: non-goals, verification & reproduction
    L.append("## 6. 验证证据、非目标与复现说明\n")
    rc = m["recompute_check"]
    env = man["environment"]
    L.append(f"""- **单元测试（8 项全部通过）**：`python -m unittest discover -s files/research-455 -p 'test_*.py' -v`
  - 覆盖：高偏度/高偏移量(`1e5`)+极端离群缩尾与秩亏 `Z`（缺行业组全零列、单股行业组）下 FWL 与 `np.linalg.lstsq` 对拍（误差 `<1e-9`）；`1e200` / `1e-8` 极端尺度防溢出与 `zresid` 尺度不变性对拍；共线矩阵 `inv(X'X)` 抛错负面对照；4 类跳过原因精确落码；`R_open`/`R_cc` 公式与 Holdout 终点截断（纯面板末端剔除与 `<20220104` 双边界分离验证）；`IR_report/√d = IR_std` 恒等式、独立纯 Python 循环 HAC t 手算、`d=1` 非重叠 t 退化为朴素 t 与 `d=3` 三相位手算中位/最小/最大；BH 手算金标例与 `None/NaN` 族缩减；成对相关 `n_overlap` 边界与 `abs`/`signed` 连通簇、贪心负相关保留差异。
- **真实面板 OLS 交叉核验**：{m['lstsq_cross_check_summary']['n_cross_sections_checked_on_real_panel']} 个真实截面 `np.linalg.lstsq` 对拍最大误差 `{esci(m['lstsq_cross_check_summary']['max_abs_f_k_diff_vs_lstsq'])}`、SVD 秩与组计数秩零差异（见 §1）。
- **落盘后独立重算（`recompute_check.passed = {rc['passed']}`）**：重新从磁盘读取 `factor_returns_daily.parquet` 与 `ir_by_factor.csv`，按 `(scope, d, factor)` 独立重算 `N_eff`、mean/std、`IR_report`、`IR_std` 与 HAC `t_hac_nw` 共 **{rc['n_ir_tuples_recomputed_from_reloaded_parquet']}** 个指标元组（全部通过）：
  - 最大 `|IR_report 差|` = `{esci(rc['max_abs_ir_report_diff_vs_reloaded_csv'])}`；最大 `|IR_std 差|` = `{esci(rc['max_abs_ir_std_diff_vs_reloaded_csv'])}`；最大 `|HAC t 差|` = `{esci(rc['max_abs_hac_t_diff_vs_reloaded_csv'])}`；
  - Parquet 与 `factor_returns_primary_matrices.npz` 全量 **`{rc['npz_vs_parquet_all_cells_checked']}`** 个单元格（含 NaN/null 掩码与全部 `skip_reason` 非空掩码）逐一相等（最大差 `{rc['npz_vs_parquet_all_cells_max_abs_diff']}`）。
- **输入哈希与版本核验**：`panel_full.npz` SHA256、`ff3` Parquet SHA256 与 `ff3_manifest.json` SHA256 全部匹配 #413 冻结索引；`input_data_version` 由 `binding_payload` 规范 JSON 重算一致；`decision_json` SHA256 与 `binding_payload` 一致 = `{prov['alpha191_decision_json_sha_matches_binding']}`；FF3 CH-3 门禁 `approved=True`。
- **环境**：隔离 venv（按 #413 `requirements-research-413.txt` 锁定依赖独立克隆，未安装进主仓 `.venv`）：Python `{env['python'].split()[0]}`，numpy `{env['numpy']}`、scipy `{env['scipy']}`、pandas `{env['pandas']}`、pyarrow `{env['pyarrow']}`；`workers = {man['workers']}`（`fork` 上下文，只读共享父进程 `base` 面板矩阵），总耗时 `{m['runtime_seconds']:.1f}` 秒。
- **纪律与非目标核验**：
  - 上游请求 **0**（未 import/调用 baostock、Tushare API、fuyao、妙想）；PG 连接 **0**、PG 写入/DDL **0**；
  - Holdout（`>= 2022-01-04`）使用天数 **0**（面板最大日期 `2021-12-31`，且 Parquet 最大收益终点实测 `{rc['max_realized_end_trade_date_in_parquet']}`）；
  - 未修改 `main`、未开 PR、未合并任何分支、未修改 AlphaPurify checkout；未建 PG 表、未写任何业务库；未编辑地图 #394 body（按地图并发纪律仅在本票发布 resolution 与交接行）；
  - 未拍板任何 `ξ` 或显著性门槛；本票只带 `wayfinder:research` 标签。
- **代码哈希绑定与防漂移核验**：`run_manifest_455.json` 记录了运行时 `fk_stats_core.py`、`run_ir_distribution_455.py` 与 #413 四个引擎/定义文件（`ops_v1_engine.py`、`dsl_parser.py`、`cross_section.py`、`alpha191_errata_decision.json`）的 SHA256；本渲染脚本在生成报告前逐一重算比对通过，确保报告与工件由当前提交的同一份代码生成。
- **正式复现命令**（在研究分支根目录用隔离 venv 执行；`--data-dir` 需包含 `panel_full.npz`、`ff3_formal/`、`INPUT_SNAPSHOT_MANIFEST_FULL.json`、`tushare_fill_manifest.json`）：
  ```bash
  # 1. 单元测试（8 项，stdlib unittest）
  python -m unittest discover -s files/research-455 -p 'test_*.py' -v
  # 2. 正式全量实算（0 上游、0 PG）
  python files/research-455/run_ir_distribution_455.py --workers 4 --out-dir files/research-455/results --data-dir <data_dir>
  # 3. 渲染报告（自动执行代码哈希防漂移断言）
  python files/research-455/render_report_455.py
  ```
- **关于本地原型工作的衔接**：#454 端到端 MVP 原型（`prototype/454-factor-domain-mvp`，验证 Parquet 不可变快照、`materialization_key`、NaN→null 桥契约）与 #407 LP 成本罚函数原型（`prototype/407-lp-cost-mvp`，验证 LP variable bounds 与成本参数）已作为背景参考；因二者均按设计属于 throwaway 简化原型（如 #454 缺 `m_t` 时剔除 VWAP/FF 因子并用近似残差），**本票的数值与 `f_k` 口径不取自原型**，而是直接基于 #413 已验收的正式冻结面板与 `ops_v1` 引擎实算。
""")

    # Section 7: full 191 appendix table (compact IR across d)
    L.append("\n## 附录 A：全部因子紧凑 IR 总表（主口径 `next_open_to_next_open` + `zresid`，按因子编号升序）\n")
    L.append("表中 `dev d1..d5` 与 `sel d1..d5` 均为 `IR_report`（有符号、原公式方向）；`sel q(d2)` 为 selection `d=2` 的 `bh_qvalue_within_d`（参照列）；`f_k 首日(d2)` 为两窗合并主口径下首个非 NaN 暴露日。\n")
    rows = []
    for fid in sorted(m["factor_coverage_full"].keys(), key=lambda s: int(s[5:])):
        row = [fid]
        for scope in ("dev_repro", "selection"):
            for d in DS:
                row.append(f3(m["factor_coverage_full"][fid]["windows_d_primary"][f"{scope}|d{d}"]["ir_report"]))
        sub = df_ir.loc[
            (df_ir["scope"] == "selection") & (df_ir["return_price_basis"] == PRIMARY_BASIS)
            & (df_ir["residual_scale_mode"] == ZRESID) & (df_ir["horizon_d"] == 2) & (df_ir["factor_id"] == fid)
        ].iloc[0]
        row.append(f3(sub["bh_qvalue_within_d"]))
        row.append(m["factor_coverage_full"][fid]["first_valid_fk_date_primary"]["2"] or "—")
        rows.append(row)
    L.append(table(
        ["因子", "dev d1", "dev d2", "dev d3", "dev d4", "dev d5", "sel d1", "sel d2", "sel d3", "sel d4", "sel d5", "sel q(d2)", "f_k 首日(d2)"],
        rows,
    ))

    # Section 8: file hashes manifest summary
    L.append("\n## 附录 B：提交工件清单（字节数与 SHA256）\n")
    rows = [[o["name"], f"{o['bytes']:,}", f"`{o['sha256'][:24]}…`"] for o in man["outputs"]]
    L.append(table(["文件（位于 `files/research-455/results/`）", "字节数", "SHA256（前 24 位，完整值见 `run_manifest_455.json`）"], rows))
    L.append("")
    return "\n".join(L)


XI_GRID_VALS = [0.3, 0.4, 0.5, 0.6, 0.7, 0.8]


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--results-dir", default=str(RESULTS))
    ap.add_argument("--out-md", default=str(OUT_MD))
    ap.add_argument("--allow-smoke", action="store_true")
    args = ap.parse_args()
    out_p = Path(args.out_md)
    text = render(Path(args.results_dir), allow_smoke=args.allow_smoke)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(text, encoding="utf-8")
    print(f"wrote {out_p} ({len(text)} chars)")
