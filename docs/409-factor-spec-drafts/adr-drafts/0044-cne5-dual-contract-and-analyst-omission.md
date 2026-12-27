# ADR 0044：CNE5 双层契约、分析师预期小类全截面统一裁剪与 Tushare 2000 积分外部源取舍

> 草案文件（#409 同步工件草案）。终审通过后目标路径 `docs/adr/0044-cne5-dual-contract-and-analyst-omission.md`。

Status: Proposed
Baseline: 0.1.0rc1
Map: #394
Draft-task: #409
Sources: #401 Resolution（§一–§十一）、#450 Resolution（含 100 行截断、银行 `total_ncl` NULL、多版本观测反例）、#409 跨票收敛

## Context

原研报 p.4 的「10 大类」实际是「行业 + 9 风格」（表 14 共 20 小类），而 MSCI 2013 官方 CNE5 含 10 个风格（多 `NLSIZE`）+ 行业、共 21 descriptors 且小类权重非等权。分析师一致预期 3 小类（`EPIBS` 0.68、`EGIB` 0.18、`EGIB_S` 0.11）在免费与 2000 积分档无可靠 PIT 来源（东财预测列错位、当前截面预测快照回填属未来函数、`report_rc` 试用额度不足）。

若按个股「有分析师预期就用 EPIBS、没有就退化历史估值」拼公式，会让同一截面的 `Earnings_Yield` 列含义因股票而异，正交化载荷与 LP 风格约束失去统一经济含义。此外 #450 实测暴露了 #401 设计时尚未验证的 Tushare 接口边界：单股默认 `balancesheet` 只返 100 行静默截断、只返 `report_type='1'` 且出现同 `end_date`、同 `f_ann_date` 重复行而未观测到多 `f_ann_date` 版本、银行 `total_ncl` 100% 为 NULL、非银 `oth_eqt_tools` 0% 非空（NULL 表无其他权益工具）。

## Decision

1. **双层契约共用一个参数化描述符引擎 + 两套版本化预设**（绝不维护两份同名不同参代码）：
   - **首版可落地契约 `CNE5-avail`**：`risk_model_version = "cne5_avail_report14_v1"`，9 个风格列固定顺序 `style_columns = ["Beta", "Momentum", "Size", "Earnings_Yield", "Volatility", "Growth", "Value", "Leverage", "Liquidity"]`（不含 `NLSIZE`）。小类公式忠于报告表 14（`RSTR` 跳过最近 21 日 `T=500, L=21` 半衰 120；`BETA`/`HSIGMA` 窗口 250 半衰 60 市场 `000300` 含截距 WLS；`DASTD` 窗口 250 半衰 40；`CMRA` 用官方 `Zmax−Zmin` 代理 `barra_zrange`；`SGRO/EGRO` 为报告 5 年 CAGR；`STOM/STOQ/STOA` 固定 21/63/252 市场交易日窗口恒等式；`CETOP` 用聚宽同名口径 `OCF_TTM/total_mv` 代理）。各小类完整窗口、权重、代理/裁剪表原样采用 #401 §三 20+1 行终裁表。
   - **目标契约 `CNE5-full`**：`risk_model_version = "cne5_full_official_v1"`，10 个风格（含 `NLSIZE`），采用官方参数（`BETA`/`HSIGMA` 252/63 全 A 市值加权超额收益、`RSTR` 504/21 半衰 126、`DASTD` 252/42、超额 `CMRA` `barra_zrange_excess`、含 `PE` 的 `MLEV`/`BLEV` 与官方每股 OLS `SGRO/EGRO`）。`NLSIZE` 纯 `LNCAP` 派生（市值加权 z-score → `z^3` → `√ME` 权重对 `(1,z)` WLS 取残差 → 3σ 缩尾 → 市值加权 z-score）；`rf` 用中债 1 年国债收益率 `y_1y/365`（失败 `rf=0` 兜底并标 `rf_fallback_zero=true`）。
   - 行业分类为申万一级而非 Barra 商业行业分类，产品对外说明注明「参考 CNE5 定义的自研风格风险集」，不宣称 MSCI 授权。
2. **分析师预期 3 小类首版全截面统一裁剪**（两预设首版均相同）：`EPIBS`（0.68）、`EGIB`（0.18）、`EGIB_S`（0.11）全截面所有股票一律不计算、不填常数、不从合成混入，manifest 固定记录：
   - `analyst_subfactors_status = "omitted_consistent_across_cross_section"`
   - 原始权重与生效权重：`Earnings_Yield` 生效 `ETOP = 0.11/0.32 = 0.34375`、`CETOP = 0.21/0.32 = 0.65625`（缺失官方权重 0.68 披露）；`Growth` 生效 `SGRO = 0.47/0.71`、`EGRO = 0.24/0.71`（缺失官方权重合计 0.29 披露）。其余大类权重：`Volatility` `DASTD 0.74 / CMRA 0.16 / HSIGMA 0.10`，`Leverage` `MLEV 0.38 / DTOA 0.35 / BLEV 0.27`，`Liquidity` `STOM 0.35 / STOQ 0.35 / STOA 0.30`。
   - 未来若接入 PIT 一致预期源恢复任一被裁小类，必须递增 `risk_model_version`。
3. **财报缺失与杠杆小类处理（含银行 `total_ncl` NULL 的确定性规则，消除 #450 遗留「待决策」）**：
   - `LD` 保持 #401 定义 `LD = total_ncl`（非流动负债合计），**不把银行 `total_liab` 替换充当 `total_ncl`**（银行总负债含存款，经济含义不同）。
   - 当银行 `total_ncl` 为 NULL 时，`MLEV`、`BLEV` 按原公式因 `LD` 缺失输出 `NaN`；该股 `Leverage` 大类按 #401 §五「个股偶发缺失按非缺失小类权重重归一」规则退化为由 `DTOA`（权重 `0.35/0.35 = 1.0`）合成（若 `DTOA` 也 NaN 则按 §五大类全缺填 0 并标 `style_missing_mask`）。这是 #401 既有缺失规则对实测字段空值的直接适用，**不修改 MLEV/BLEV 公式本身，无需升 `risk_model_version`**；但必须在小类与 manifest 中显式记录 `ld_total_ncl_null_share`、银行 `MLEV/BLEV` 缺失掩码与残余杠杆维度解释（披露「银行股 Leverage 在 v1 主要由 DTOA 承载」）。
   - `BE_common = total_hldr_eqy_exc_min_int − COALESCE(oth_eqt_tools, 0)`：`oth_eqt_tools` NULL 按 0 处理有 #450 正样本证据支持，但 staging 须做全量审计（记录非空率与 NULL 分布，`NULL` 语义审计通过前在 manifest 标 `oth_eqt_tools_null_zero_assumption = "sample_supported_full_audit_required"`）。`BTOP` 对 `BE_common <= 0` **保留负值**；`BLEV` 对 `BE_common <= 0` 记 `NaN`。
   - 结构性的全市场分析师小类缺失用「全截面统一裁剪」，个股/子板块字段级偶发缺失用「#401 §五 非缺失小类重归一」，两者绝不混用。若未来给银行单独设 `LD` 代理公式，须递增 `risk_model_version`。
4. **财报 PIT 与 #450 实测分页/版本规则的落地契约**：
   - **防 100 行静默截断（硬门禁）**：Tushare `balancesheet`/`income`/`cashflow` 按单股拉取时，`start_date='20050101'` 只是公告日总起点，实际采集必须按**公告日窄窗口分段**（默认每段 ≤4 个自然年，例如 `[2005-01-01, 2008-12-31]`… 连续覆盖至快照截止日，段间无缺口无重叠或重叠去重），每段请求后**断言 `len(rows) < 100`**；一旦某段返回 `>=100` 行立即把该段二分细化重拉并记录事件，最终仍 `>=100` 则整股标 `staging_incomplete` 不封板。`limit`/`offset` 是否可用在未实测前不依赖。
   - **版本选择与同键重复行去重**：主路径门控 `f_ann_date <= t`（不用 `ann_date` 单独替代，禁用 `report_date_ms` 做首披露门控）。默认 `report_type` 优先级：`"1"`（合并报表）优先，其他非合并/调整类型（显式 P0 探针确认枚举与字段差异后写入 `report_type_priority` 常量表）仅在 `type='1'` 不可见时按固定优先级表补入——未实测确认的 `report_type` 不擅自混入。同一 `(ts_code, end_date, report_type, f_ann_date)` 出现多行时，先按确定性规则去重（若全业务字段完全相同去重保留一行；若业务字段不同，按固定字段名排序拼接的 canonical JSON SHA256 升序取第一行，并在 manifest 记 `duplicate_same_key_rows_count` 与 `duplicate_value_conflict_count`），严禁依赖上游返回顺序。
   - **版本观测诚实披露**：#450 样本内未观测到不同 `f_ann_date` 多版本。实施 staging 前必须做一次用户授权的受控只读探针（显式 `report_type`、全字段、`limit/offset` 与窄窗对照）确认上游是否返回不同公告日版本。运行 `manifest` 记录 `version_observation_mode`（`"distinct_f_ann_date_observed"` 或 `"single_f_ann_date_in_probe_sample"`）；在后一种情况下，报告与 `X_style` manifest 必须标 `restatement_bias = "possible_unobserved_in_place_revision"`（上游可能存在原地更新值但未暴露新版本日期），**不得宣称完全消除了财报重述偏差**。门控仍严格 `f_ann_date <= t`，巨潮 `getPrbookInfo`（约 60 请求、串行 ≥2s）/`disclosure_date` 仅作首披露日交叉核对（若降级单值表必须 `first_disclosure_date <= t` 并标 `restatement_bias="latest_restated_values_disclosed"`，兜底法定截止日次日）。
   - 截面报告期统一对齐（#401 §六 `report_anchor_strategy = "dominant_coverage"`、`min_cov = 0.90`、`P_ref`/`FY_ref` 单调不回退、TTM 与 `row_at` 规则）与三级 `total_mv` 兜底链（`daily_basic.total_mv` → 同行 `close*total_share` → 仅对整行缺失股定向补股本表 × `close_raw` → 仍无则 `LNCAP` NaN 并触发 Size 缺失掩码；`size_total_mv_coverage < 0.98` 置 `coverage_warning=true`）原样保留。
5. **外部源预算与限流**：Tushare Pro 2000 积分档（已开通并核验 `TUSHARE_TOKEN`）；明确不购买 `report_rc`、因子库、盘前股本、BigQuant Pro，不接入东财错位预测列。Tushare 调用工程默认单实例串行、相邻启动间隔 **≥0.4s**（#450 实测 ≥0.5s 通过），官方标称 200 次/分、常规接口 10 万次/日只作官方文档上限，长期安全性标「待验证」；记录请求台账、断点与连续失败熔断，token 只从环境变量 `TUSHARE_TOKEN` 读取、绝不写日志/manifest。`bond_china_yield` 单次窗口 `<1 年`、串行间隔 `≥2s`（长深度「待验证」，先 2 段小样探针，失败走 `rf` LOCF≤5 日再 `0` 兜底并标布尔位）。

## Considered Options

- **分析师小类逐股缺失退化（有预期用 EPIBS、无预期用历史估值）**：单票与同业公式异构，行业中性后仍残留「分析师覆盖度」伪风格暴露；用户 #401 已否决。
- **银行为凑 `MLEV/BLEV` 非空直接用 `total_liab` 替代 `total_ncl` 或统一裁剪 Leverage**：前者偷换经济科目，后者使所有股票的 Leverage 公式偏离报告表 14；采用 `total_ncl` 原值 NaN + #401 既定个股非缺失小类重归一（DTOA 承载）并全量披露，不引入新科目假设。
- **直接假设默认 `balancesheet` 单股全历史返回完整多版本且不截断**：#450 已用 100 行截断样本证伪；改为窄公告日分段 `<100` 行硬断言 + 显式版本探针与 `restatement_bias` 状态披露。

## Consequences

- `Earnings_Yield` 与 `Growth` 首版分别缺 0.68 与 0.29 官方权重的前瞻预期维度，必须永久在报告头部披露残余风格暴露；`Volatility`/`Leverage`/`Liquidity` 等其余列仍按既定权重完整计算。
- 银行股的 `Leverage` 暴露与 `CNE5-avail` 非银部分的合成结构不同（以 DTOA 为主），在风格暴露归因解释时需结合 `ld_total_ncl_null_share` 披露；这一局限不会被静默掩盖。
- 窄窗口分段使财报采集请求数高于「单股 1 次」的理想估算：每只股 2005 起按 ≤4 年分段约 6–7 段（按公告日覆盖至 2026 约 6 段，若细分则更多），预算须按实施预检的实测分段参数重新计算并在回补前经用户授权确认（见主 Spec §生产前置条件与实施票 D2）。
