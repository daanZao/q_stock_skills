# 因子筛选与组合验证方法解读报告（模板）

> 使用规则：本模板供 `factor-selection` 方法论 skill 步骤 5 解读落盘报告时使用。所有 `{{...}}` 占位符必须来自落盘 `report.md`/`metrics.json`（研究）或 `summary.json`/`report.md`（应用）与 `qstock-factor inspect` 的真实字段；未知项如实写 `null（未落盘）` 并列入待验证，**禁止编造数值**。本 skill **不写** `conclusions` / `collection_log` 表，只产出本解读稿。

## 头部披露块

> **非默认候选提示（条件触发，首屏大字）**：若 `approval_status_snapshot != "approved_default"` 或本次清单由 `--run-selection-rule local_screen_abs_ir_v1` 生成，在此以加粗引用块写明：「**本次使用非默认候选清单（draft/candidate / local_screened），未替换全局 approved_default 指针**」。若声明 `P_common` 研究对照轨（非 `input_base_400_v1` 正式物化口径），也在此首屏大字标注。

| 披露项 | 本次取值（从落盘 JSON 读取） |
|---|---|
| 产物类型 / `schema_version` / `run_id` / `report_id` / `created_at` | `{{schema_version}}` / `{{run_id}}` / `{{report_id}}` / `{{created_at}}` |
| 因子集 `factor_set_id` @ `factor_set_version` | `{{factor_set_id}}` @ `{{factor_set_version}}` |
| `factor_set_manifest_hash`（即清单 `manifest_hash`，跨文件引用统一用此名） | `{{factor_set_manifest_hash}}` |
| `approval_status` 快照 / 审批人 / 审批说明 | `{{approval_status_snapshot}}` / `{{approved_by}}` / `{{approval_note}}` |
| 选择来源（`selection_source`：全 191 / `local_screened` 等）、候选生成窗口 | `{{selection_source}}` / `{{screening_window}}`（`local_screened` 固定 `2012-01-04`–`2017-04-28`） |
| `formula_version` / `formula_set_hash` | `{{formula_version}}` / `{{formula_set_hash}}` |
| `risk_model_version`（LP 主验收绑 `cne5_avail_report14_v1`） | `{{risk_model_version}}` |
| `universe_rule_version` / `input_data_version` / `research_config_hash` | `{{universe_rule_version}}` / `{{input_data_version}}` / `{{research_config_hash}}` |
| `return_price_basis`（主口径 `next_open_to_next_open`）与价格尺度政策 | `{{return_price_basis}}` / `{{price_scale_policy}}` |
| 执行滞后与持有期：**`execution_lag_open_bars=1`**、主 **`holding_bars=2`**（`d_main=2`，并列 `d=1` 对拍与单因子 `d=1..5`；明确写滞后 1 与持有 2，不只写「T+2」） | `execution_lag_open_bars=1` / `holding_bars={{holding_bars_main}}`（`d=1` 对拍值 `{{d1_ic_ir}}`） |
| 截面处理与样本参数（`step1_neutralization_matrix="X_industry_39"` 行业正交非风格正交、`residual_scale_mode` 与 `winsorize_mean_3sd`、`min_cross_section_n=250`、`min_joint_residual_df=100`、`factor_return_lookback_T=250`、`warmup_max_missing_slots=20`、`rebalance_phase_anchor_date`、`recursion.anchor_date`） | `{{time_and_sample_contract}}` |
| 请求样本窗与实际起点（`full_joint_factor_return_start` / `first_predictable_trade_date` / `as_of_trade_date` / `input_max_date_loaded`） | `{{window_and_actual_start}}` |
| AP 一致性 `ap_consistency_status` 与隔离环境 lock sha / AP commit pin | `{{ap_consistency_status}}` / `{{ap_lock_sha256}}` / `200da84fa3442ee8a839d0394e5d07d2ce984440` |
| Holdout 块（`holdout_state` / `holdout_access_mode` / `holdout_metrics_included` / `unseal_id`（若有）/ 窗口；若 `broken` 加粗披露） | `{{holdout_block}}` |

- **代理与全截面裁剪清单（分析师 3 小类缺失权重，两预设全截面统一裁剪）**：
  - `CNE5-avail`（`cne5_avail_report14_v1`，9 列风格，LP 主验收绑定）与 `CNE5-full`（`cne5_full_official_v1`，10 列加 `NLSIZE`）均为自研风格集，**非 MSCI 授权**；申万 39 行业口径与 MSCI Barra 行业不同。单小类大类（`Beta`/`Momentum`/`Size`/`Value`/`NLSIZE`）生效权重 1；`Volatility`=`DASTD 0.74 + CMRA 0.16 + HSIGMA 0.10`、`Liquidity`=`STOM 0.35 + STOQ 0.35 + STOA 0.30`（以清单 `style_columns` 与落盘生效权重为准）。
  - **`EPIBS`（官方权重 0.68）omitted**：Earnings_Yield 缺失前瞻预期维度（官方 0.68 权重），生效权重 `ETOP 0.34375 + CETOP 0.65625`；目标态原式 `est_eps / P` 保留。
  - **`EGIB`（`EGIBS`，0.18）与 `EGIB_S`（0.11）合计 0.29 omitted**：Growth 缺失未来 3 年一致预期净利润增长率维度，生效权重 `SGRO 0.47/0.71 + EGRO 0.24/0.71`。
  - 解锁上述分析师 3 小类须先接 PIT 一致预期源并升 `risk_model_version`；首版不计算、不填常数、不进合成。平台惯例/代理参数（`3σ` 缩尾、`√ME` 权重、`CETOP`/`CMRA` 等）标为平台惯例而非 MSCI Handbook 原文。
- **银行 `LD` 缺失与 `DTOA` 承载披露**：银行 `LD` 保留上游 `total_ncl` 原值（上游 NULL 未填非流动负债，NULL 绝不换 `total_liab`）→ `MLEV`/`BLEV` 为 NaN → 按非缺失小类重归一由 **`DTOA` 承载**银行股 `Leverage` 并置掩码（银行 Leverage 在 v1 主要由 DTOA 承载），披露 `ld_total_ncl_null_share={{ld_total_ncl_null_share}}`；非银 `Leverage = MLEV 0.38 + DTOA 0.35 + BLEV 0.27`。
- **非 PIT 局限披露**：① 申万行业历史 vintage 非双时态 PIT；② 非 PIT qfq 锚水位与 27 DELTA as-of-t qfq 价格尺度（含 VWAP 公式禁 raw VWAP 混 qfq 价）；③ `is_st` 名称 LOCF 占比 `{{is_st_locf_share}}`；④ 财报重述观测状态 `version_observation_mode={{version_observation_mode}}`、`restatement_bias={{restatement_bias}}`（若为 `single_f_ann_date_observed_only` + `possible_unobserved_in_place_revision`，明确写存在未观测原位重述可能，**不宣称无重述偏差**）；⑤ 基准 `b` 成分/权重代理与滞后漂移局限（`000905` 点位序列本身无缺口）。

- **Holdout 警示行**：若 `holdout_state == "broken"`，必须原样加粗写出：**「Holdout 已破封，不再构成未触碰样本外证据」**。若 `holdout_metrics_included=false`（封存占位），写明「本报告 Holdout 区间仅含封存占位（`metrics_included=false`），不含 Holdout 真实评估指标」。
- **严重告警首屏展示（`severe_warnings` 非空时放在本块最上方）**：`{{severe_warnings}}`（逐项解释阈值：`signal_available_ratio_low` `<0.95`、`signal_unavailable_streak_gt_20` `>20`、`optimal_relaxed_ratio_gt_0_10` `>0.10`、`industry_band_excess_gt_0_10` `>0.10`、`style_band_excess_gt_0_20` `>0.20`；为空写「无」）。
- **非投资建议声明**：本解读仅为方法论与模型对拍研究，**非投资建议**，不构成任何买卖建议或收益承诺。

## 报告对齐主口径

> 说明：`dev_repro`（`2012-01-04`–`2017-04-28`）为报告原窗对拍段（原报告研究窗 2010-01–2017-04、策略回测窗 2012-01–2017-04，本地不追 2010 起数据，且 `T=250` 联合 IC 起点受 `first_predictable_trade_date` 顺延）——以下表 7/8/9/10/11/13 对比均为**同方法论对拍，不承诺复刻**逐点同区间数值。

- **单因子 Factor Return / IR（`d=1..5`）**：列 `IR_report` 与 `IR_std`（恒等关系 `IR_report=√d·IR_std`，偏差超限即触发身份门禁）、样本天数 `n_obs`、`n_eff` 与 `n_skipped_dates_by_reason`（`insufficient_cross_section`、`insufficient_joint_df`、`degenerate_zero_exposure_variance`、`degenerate_residual_std` 等分类计数）。
  - 填入落盘汇总表或引用相对路径：`{{factor_ir_table_or_ref}}`。
- **与报告表 7/8/9/10 参考值并排**：`dev_repro` 与 `report_literal_raw_resid` 对照块并置，附 `0.057 / 18.23 / 0.887`（表 9 参考）与 `-0.0057 / 94%`（两两相关参考）等参考值及本地差异说明：`{{report_benchmark_comparison}}`。
- **Alpha Model IC 与 IC/IR 结论段**：主行 `d_main=2`、对拍行 `d=1`（`IC 均值 / 标准差 / TStat（报告对齐 TStat）/ 胜率 / T_obs`），联合估计基于子集共同截面 `S^f`（不跨截面拼接）：`{{alpha_model_ic_summary}}`。
- **Top-N 曲线（`report_insample_topn` 与 `rolling_topn` 分列）**：`topn_grid_used`（子集 `m<191` 时取 `<m` 且补 `m`，不标含 191 的网格）、`report_insample_topn`（`in_sample_selection=true` 窗内选择偏差披露）、`rolling_topn`（`in_sample_selection=false`，`rolling_ir_lookback_days=250` 且窗内有效 `>=200` 天方可参与，`insufficient_rankable_factors` 处置 null）；`abs_ir_ranking_curve` 对照；附表 10 `ic_win_rate` 与 `ic_tstat`：`{{topn_summary}}`。
- **因子收益两两相关分布**：均值、`|corr|<0.1` 占比、直方图分箱与 `-0.0057 / 94%` 参考对拍：`{{corr_distribution_summary}}`。
- **应用模式补充（仅 `apply` 产物填写；`tradable_sim` vs `report_sim` 严格分开）**：
  - `tradable_sim`（可交易主验收）：`main_acceptance_passed={{main_acceptance_passed}}`；`acceptance_block_reasons` **逐条列出**：`{{acceptance_block_reasons}}`（说明 #408 七项硬条件：独立重算通过、`tradable_sim`、含退市完整输入且 `preclose_missing_count=0`、`exact_raw_limit_price`、基准约束全程可用、`approved_default` 的 `report191` 191 因子默认参数非对照臂、`external_input_status="ready"`，叠加合法 Holdout 解封要求视运行窗口；印花税/限价文号核验布尔不入硬门禁但披露未核验状态）。净值/年化超额/IR（`ir = annual_excess_arithmetic / tracking_error_ann`）、最大回撤、`forced_hold_ratio`（被迫持有/锁定占比与最长连续锁定天数）：`{{tradable_sim_metrics}}`。
  - `report_sim`（报告对齐参照，非可交易主验收）：`bound_tc` 时 `lambda_opt=TC`（参数记录腿 `TC/2` 但 LP 腿罚为 `TC/3` 与 `2TC/3`），其净值/年化超额只作参照，不与 `tradable_sim` 混写：`{{report_sim_metrics}}`。
  - 换手说明：区分主动单边换手 `turnover_oneway`（均值与年化 `turnover_oneway_ann`）、两腿合计 `turnover_twoleg_sum` 与被动/强制调仓来源；`signal_unavailable` / `benchmark_unavailable` / `hard_infeasible` 持有前权重的处理统计：`{{turnover_and_hold_stats}}`。
  - 独立重算结论：`recompute_check_passed={{recompute_check_passed}}`（容差 `<1e-10`）；若报告为 `apply --mode signal`，写明权重阶段 `weight_stage`（`planned_at_signal_close` 计划权重 vs `executable_at_open` 可执行权重）与 `style_snapshot_not_materialized` fail-closed 纪律。

## 独立稳健推断并列

- HAC Newey–West 双带宽 t/p（固定主带宽与对照带宽）与全相位非重叠 t 摘要：`{{hac_and_nonoverlap_summary}}`。
- BH 双族校正（族内 `d=2` 与跨 `d=1..5` 全局族）q 值与参考标签分布：`{{bh_q_summary}}`。
- 结论纪律声明：「报告对齐值用于主复现与排序；稳健推断并列参考，不作单一硬门禁（本地候选硬门禁仅见 `local_screen_abs_ir_v1` 规则段：`|IR_report(d=2)| >= 1.2` 且贪心去重 pairwise `|corr| < 0.5`、重叠 `<120` 天不触发剔除）」。重叠收益使朴素 i.i.d. t 误拒率偏高，不单独据朴素 t 判死活。

## 口径分层表（#406 五层）

| 层级 | 口径 | 截面处理与说明 | 主/辅定位 | 结论纪律 |
|---|---|---|---|---|
| ① 报告主裁决 | 自研行业正交 Pearson / f_k / IR_report（39 列 X_industry 无截距投影） | 行业正交残差未在 Step1 二次风格正交；IR_report=√d·IR_std | 主裁决唯一来源 | 不以辅助指标翻案 |
| ② 自研对照 | RankIC/RankICIR、平均秩自相关、raw_resid（report_literal_raw_resid）、R_cc close 对照 | 同为自研公式复算 | 自研口径对照 | 解释口径差异，不替代主裁决 |
| ③ AP ic_only | AlphaPurify ic_only（open, fac_shift=1）隔离子进程 IC 辅助 | 与自研 RankIC 在共同非 NaN 标签日比对 | 外部实现对照 | 超时/不可用降级，不阻塞主报告 |
| ④ AP preprocess_sensitivity | 白名单预处理敏感性（mean_std/iqr/mad/zscore/robust_zscore/rank）与受限 multiOLS | mad 未乘 1.4826；multiOLS 需 X_style 已物化 | 辅助敏感性 | 缺 X_style 输出 null + skipped_reason |
| ⑤ AP quantile_html | AP 完整 run() 分层 HTML（4 子 sheet）与收益统计 | cost_assumptions 显式声明；research_diagnostic_only_not_lp_nav | 辅助诊断 | 不是 LP 净值，不作主验收 |

- 辅助研究摘要：`ap_consistency_status={{ap_consistency_status}}`；所有 `discrepancy_reason != "none"` 的逐项差异解释：`{{ap_discrepancy_notes}}`。
- 39 行业 IC 表摘要与方向矩阵影响说明（引用 #411）：`{{industry_ic_summary}}`。
- `preprocess_sensitivity` 摘要（白名单 `mean_std/iqr/mad/zscore/robust_zscore/rank` 6 种；**`mad` 未乘 `1.4826` 一致性常数**）；受限 `multiOLS` 缺 `X_style` 时 `skipped_reason=x_style_not_materialized`：`{{preprocess_sensitivity_summary}}`。
- 分层 HTML 相对链接列表（**`research_diagnostic_only_not_lp_nav`** 水印声明：AP 分层净值仅作分层单调性诊断，**不是 LP 组合净值**，不作主验收）：`{{quantile_html_links}}`。
- 非 PIT 与退市样本对五层口径影响的说明（引用 #411 方向矩阵）：`{{layer_bias_notes}}`。

## 分年度结果

- 样本切分说明：`dev_repro`（`2012-01-04`–`2017-04-28`）为固定筛选与对拍段；`selection`（`2017-05-02`–`2021-12-31`）只作冻结候选的样本外分布验证展示，**不反向调参**；`holdout`（`2022-01-04` 起）默认封存。
- 前瞻标签边界：`realized_end_trade_date` 越过 `2022-01-04` 或超出非 Holdout 输入快照最大日期时该暴露日 `R` 置 NaN 并计边界剔除（按 `d` 剔除末端 `2/3/4/5/6` 个暴露日），引用落盘剔除计数。
- 非 Holdout 分年度主口径与辅助摘要（`by_year`）：`{{by_year_non_holdout_table}}`。
- 解封报告才填写：Holdout 年份单列并标 `unsealed_once`（引用合法 `unseal_id` 与 `grant` 事件哈希），否则写「Holdout 未解封，无分年指标」：`{{by_year_holdout_unsealed_once}}`。

## Universe 与幸存者偏差披露

- Universe 规则版本 `{{universe_rule_version}}`（默认 `hs_a_non_st_bj_excl_pit_sw_v1`）与实际排除项统计（ST、北交所、上市未满窗口、退市边界与 39 行业映射缺失剔除等以 `universe_disclosure` 为准）：`{{universe_exclusion_summary}}`。
- 实测 `universe_includes_delisted={{universe_includes_delisted}}`（由输入快照实测成分判定）；若与清单目标声明不符，在此加粗警告：`{{universe_target_mismatch_warning}}`。
- **动态幸存者页脚（按 `universe_includes_delisted` 二选一原样保留对应块，删除另一块）**：

  - 情况 A：`universe_includes_delisted` 为 `false` 时保留本段——

「剔除已退市股使纯多头反转类结论偏乐观（2012–2015 截面缺失约 7%–9.2%）」。
「当前存活 Universe 近似回测」：对短周期反转/超跌多头 Top-N 的超额收益、IC/IR 与回撤指标方向性偏乐观，对动量类多空 `Top−Bottom` 价差方向偏压缩。
本结果**不得表述为无幸存者偏差的全 A 历史检验**。

  （中证500 `000905` 点位序列本身无缺口，但基准成分/权重代理与滞后漂移局限另行披露。）

  - 情况 B：`universe_includes_delisted` 为 `true` 时保留本段（将 `<delisted_staging_ref.sha256>` 替换为实际 SHA；如有非零残余缺失年度，追加「残余最大年度缺失率：`<year>` 年 `<ratio_pct>`」）——

「本结果已并入退市 staging 快照 `<delisted_staging_ref.sha256>` 覆盖的在市历史退市股；按当前可核对名单估计的残余年度缺失比例与缺失 stock-days 见 `universe_disclosure`。本结果在 Universe 层面较纯存活样本更接近历史在市 A 股池，但仍非严格双时态 PIT（行业 vintage、非 PIT qfq 锚、外部财务重述与摘牌残值假设限制见下），不得表述为完全无偏的 PIT 全 A 历史检验。」

- `universe_disclosure` 附表（残余年度缺失比例 `delisted_missing_ratio_by_year`、缺失 stock-days、退市 staging `as_of_date` 与快照引用）：`{{universe_disclosure_details}}`。

### 工件索引（相对路径、行数、SHA256）

| 相对路径 | 行数 | SHA256 |
|---|---|---|
| `{{artifact_rel_path_1}}` | `{{rows_1}}` | `{{sha256_1}}` |
| `{{artifact_rel_path_2}}` | `{{rows_2}}` | `{{sha256_2}}` |

（按落盘 `metrics.json`/`manifest.json`/`receipt.json` 的 `files` 索引逐行列出，可附行；正式报告序列含 5 必需 + 条件 AP 序列 Parquet。）

### 独立重算校验结论

- `recompute_check.performed={{recompute_check_performed}}`、`recompute_check.passed={{recompute_check_passed}}`、`tolerance={{recompute_tolerance}}`（默认 `1e-10`）、各比对项 `max_abs_diff_*`：`{{recompute_max_abs_diffs}}`。
- 若 `passed != true`：明确写「**本次报告独立重算未通过，判为无效产物，不作为筛选、门禁或验收证据**」，并停止一切基于该报告正向结论的推导。

---

**非投资建议**：以上内容仅为因子与组合模型的方法论研究、对拍与验证记录，不构成任何证券投资建议、买卖指令或收益承诺。过往样本内/样本外表现不代表未来收益，模型受行业 vintage、非 PIT 财报重述观测、qfq 锚水位、分析师预期小类裁剪、退市残值与涨跌停/滑点假设限制。
