# 主 Spec 蓝本（全文附件）03：因子应用层契约（CNE5 / 基准 / FF3 / LP / 回测）

## 5. 因子应用层契约

### 5.1 风险模型：`CNE5-full` 与 `CNE5-avail`（#401 + #450 实测硬化，ADR 0044）

#### 5.1.1 双层版本预设（同一参数化描述符引擎）

| 契约 | `risk_model_version` | `style_columns` 列序 | 公式基准 | 行业矩阵 |
|---|---|---|---|---|
| 首版可落地契约 `CNE5-avail`（默认） | `"cne5_avail_report14_v1"` | **9 列**：`["Beta", "Momentum", "Size", "Earnings_Yield", "Volatility", "Growth", "Value", "Leverage", "Liquidity"]`（不含 `NLSIZE`） | 报告表 14 小类公式与参数（`CMRA` 用 `barra_zrange` 代理，`RSTR` 跳过最近 21 日）+ MSCI 官方小类权重（裁剪后重归一生效权重） | 消费同一 `X_industry`（39 列申万一级 + `UNKNOWN`，非 Barra 商业行业分类） |
| 目标契约 `CNE5-full` | `"cne5_full_official_v1"` | **10 列**：`["Beta", "Momentum", "Size", "Earnings_Yield", "Volatility", "Growth", "Value", "Leverage", "Liquidity", "NLSIZE"]` | MSCI 2013 公开 Descriptor 定义与参数（分析师 3 小类首版同样裁剪，目标原式保留；解锁须升版本） | 同上，披露申万分类差异 |

实现形态 = **一个参数化描述符计算引擎 + 两套版本化参数预设**，不维护两份独立代码。若显式切 `CNE5-full` 预设，Factor Set Manifest 的 `risk_model_version`/`style_columns`/`style_snapshot_ref` 同步为该预设，LP 风格带行数随之对应（`strategy_params_v1` 默认主验收只绑定 `cne5_avail_report14_v1` 9 列）。首版主链 Step1/Step2 主矩阵按 ADR 0043 仍固定为 `X_industry` 39 列（不随 `X_style` 列数自动变 48/49）。产品对外说明「参考 CNE5 定义的自研风格风险集」，不宣称 MSCI 授权。

#### 5.1.2 小类逐项表（20 小类 + `NLSIZE` + 行业）

通用单位：`total_mv` = Tushare `daily_basic.total_mv`（**万元**）；财报字段（`income`/`balancesheet`/`cashflow`）金额单位为**元**，与市值相除前一律 **`÷ 10,000` 转万元**；纯报表内比值（`DTOA`）单位自消。取行函数 `row_at(i, P, t)` 与统一锚 `P_ref(t)`/`FY_ref(t)` 见 §5.1.4。

| 大类 | 小类（官方权重） | `CNE5-avail` 取舍与精确公式 / PIT 门控 | `CNE5-full` 差异（取舍：除标注外同 avail） |
|---|---|---|---|
| 1 盈利（Earnings_Yield） | `EPIBS`（0.68） | **全截面统一裁剪**：首版不计算、不填常数、不进合成，披露缺失官方 0.68 权重前瞻预期维度 | 首版同左；目标态原式 `est_eps / P` 保留，未来接 PIT 一致预期源须升 `risk_model_version` |
| 同上 | `ETOP`（0.11） | **原式保留**（分母消歧总市值）：`ETOP = (NP_TTM / 10000) / total_mv`；`NP_TTM` 用 `income.n_income_attr_p`（归母净利累计值，元）按 §5.1.4 TTM 公式在统一锚 `P_ref` 计算，各组成报告期均 `f_ann_date <= t` 可见，未齐 NaN；保留负值 | 同左（`row_at` 按 full 版本优先级一致） |
| 同上 | `CETOP`（0.21） | **用指定 PIT 代理替代**：`CETOP = (OCF_TTM / 10000) / total_mv`，`OCF_TTM` 用 `cashflow.n_cashflow_act`（经营现金流净额，元）按与 `ETOP` 相同 TTM/门控，未齐 NaN，保留负值。manifest 标 `cetop_proxy = "ocf_ttm_over_total_mv"`（禁用 baostock `pcfNcfTTM` 含投资筹资口径） | 同左（同 `cetop_proxy`） |
| 2 成长（Growth） | `SGRO`（0.47） | **原式保留**（报告营业总收入 5 年 CAGR）：`SGRO = (total_revenue(FY_ref) / total_revenue(FY_ref − 5yr))^(1/5) − 1`；字段 `income.total_revenue`（元）；末期 `row_at(i, FY_ref, t)`、基期 `row_at(i, (Y−5)-12-31, t)` 各自 `f_ann_date <= t` 可见，任一不可见或 `<= 0` 记 `NaN` | **原式保留（官方每股 OLS 参数）**：要求锚年报本身 `row_at(i, FY_ref, t)` 可见（否则直接 NaN 不往前跳），自 `FY_ref` 向前回溯连续可见年度取最近 `min(5, k)` 个连续年（`k >= 4` 否则 NaN），自变量 `x = 0..n−1`（0 最老、`n−1` 最新）OLS 斜率 `β_slope / |mean|`（`|mean|<1e-12` 或分子缺失记 NaN）。复权每股序列：`sps_j = (total_revenue_j / total_share_j) × adj_factor(d_j)`（`total_share` 取同一可见年报资产负债表行，单位股；`adj_factor` Tushare 后复权因子按年末交易日 `d_j`（非交易日取前一交易日）对齐） |
| 同上 | `EGRO`（0.24） | **原式保留**：同 `SGRO` 结构与门控，字段换 `income.n_income_attr_p`（归母净利 5 年 CAGR；基期或末期 `<= 0` 记 NaN） | **原式保留（官方每股 OLS）**：`eps_j = (n_income_attr_p_j / total_share_j) × adj_factor(d_j)`，其余同 `SGRO` full |
| 同上 | `EGIB`（官方 EGIBS，0.18） | **全截面统一裁剪**，并入 Growth 预期维度残余披露（目标文字定义「未来 3 年一致预期净利润增长率」保留于文档） | 首版同左裁剪 |
| 同上 | `EGIB_S`（官方 EGIBS_s，0.11） | **全截面统一裁剪**（与 `EGIB` 合计披露缺失官方权重 `0.29`；目标「未来 1 年」定义保留） | 首版同左裁剪 |
| 3 杠杆（Leverage） | `MLEV`（0.38） | **原式保留**（报告不含 `PE`）：`MLEV = (ME + LD) / ME`，`ME = total_mv`（万元），`LD = total_ncl`（`balancesheet.total_ncl` 非流动负债合计，`ld_caliber = "total_noncurrent_liabilities"`，元 `÷10000` 转万元），取 `row_at(i, P_ref, t)` 同一可见 MRQ 行；`ME <= 0` 记 NaN 标异常；`LD` 为 NULL 时 `MLEV = NaN`（银行规则见 §5.1.3） | **原式保留（官方含 `PE`）**：`MLEV = (ME + PE + LD)/ME`，`PE = COALESCE(oth_eqt_tools, 0)`（同一可见 MRQ 行，`oth_eqt_tools` 元→万元与 ME 统一单位；披露含永续债近似） |
| 同上 | `DTOA`（0.35） | **原式保留**：`DTOA = total_liab / total_assets`（`row_at(i, P_ref, t)` 同一可见 MRQ 行，单位自消）；`total_assets <= 0` 记 NaN | 同左 |
| 同上 | `BLEV`（0.27） | **原式保留**：`BE_common = total_hldr_eqy_exc_min_int − COALESCE(oth_eqt_tools, 0)`（同一可见 MRQ 行），`BLEV = (BE_common + LD) / BE_common`（同表元值直接相除单位自消；此处 `LD` 用 `total_ncl` 元原值）；**`BE_common <= 0` 或 `LD` 缺失记 NaN**（负分母杠杆无经济含义） | **原式保留（官方含 `PE`）**：`BLEV = (BE_common + PE + LD) / BE_common`，`PE = COALESCE(oth_eqt_tools, 0)`（与 `BE_common` 扣减项互补）；`BE_common <= 0` 仍 NaN |
| 4 市值（Size） | `LNCAP`（1.00） | **原式保留**：`LNCAP = ln(total_mv)`（万元，`total_mv > 0`；常数平移经 z-score 消去）；PIT 为 `t` 日收盘总市值，缺失走 §5.1.5 三级兜底链 | 同左 |
| 5 价值（Value / BTOP） | `BTOP`（1.00） | **原式保留**：`BTOP = (BE_common / 10000) / total_mv`（`BE_common` 元 ÷10000 转万元，分母当日 `total_mv` 万元）；**`BE_common <= 0` 保留负值**参与缩尾与 z-score（披露与聚宽负 BP 置 NaN 差异）；`total_mv <= 0` 记 NaN | 同左 |
| 6 流动性（Liquidity） | `STOM`（0.35） | **原式保留**：`turn_u = turnover_rate_u / 100`（来源为输入快照内同源换手率序列：baostock `turn` 流通股口径或快照声明的同源 `turn`；**风险模型全历史同源不混接外部换手率**）：`STOM = ln(Σ_{u∈W_21(t)} turn_u)`（固定 21 个市场交易日含 `t`；停牌 `turn = 0`，上市不足 21 日或 `Σ turn <= 0` 记 `NaN`） | 同左（若外部换手率源统一为 Tushare 换手率须在预设版本参数中固定来源，不混源；默认按 baostock `turn`） |
| 同上 | `STOQ`（0.35） | **原式保留**（固定窗恒等）：`STOQ = ln(Σ_{u∈W_63(t)} turn_u) − ln(3)`（固定 63 市场交易日；上市满 63 日且 `Σ turn > 0` 否则 NaN） | 同左 |
| 同上 | `STOA`（0.30） | **原式保留**：`STOA = ln(Σ_{u∈W_252(t)} turn_u) − ln(12)`（固定 252 市场交易日；上市满 252 日且 `Σ turn > 0` 否则 NaN） | 同左 |
| 7 贝塔（Beta） | `BETA`（1.00） | **原式保留**：个股收益 `r_{i,u} = close_qfq/preclose_qfq − 1`（停牌 `r = 0`），市场收益 `r_{m,u}` = 沪深300 `index_daily`（`000300`）日收益；窗口 `W_250(t)`（250 市场交易日含 `t`）、半衰 `h = 60` 指数权重归一**含截距 WLS** 斜率 `β`；`Var_w(r_m) = 0` 或上市不足 250 市场交易日（见固定市场窗口规则）记 NaN | **原式保留（官方参数）**：个股超额收益 `r_{i,u} − rf_u` 对全 A 估计池总市值加权超额收益（按当日 PIT 总市值加权，缺失收益股剔除并权重重归一）回归，窗口 `252`、半衰 `63`，WLS 斜率 |
| 8 动量（Momentum） | `RSTR`（1.00） | **原式保留**（跳过最近 21 日）：位置 `s = idx(t)`，区间 `p ∈ [s−520, s−21]`（`T=500, L=21` 恰 500 个观测，跳过最近 21 日）算 `x_p = ln(1+r_p)`，`RSTR = Σ w_p x_p`（半衰 `120` 指数权重归一，由近及远衰减）；上市覆盖须含 `[s−520, s−21]` 或满足满窗规则（上市不足所需回看跨度记 NaN） | **原式保留（官方参数）**：`T=504, L=21`（`p ∈ [s−524, s−21]` 恰 504 个观测，跨度 525 含 t），半衰 `126`，`x_p = ln(1+r_p) − ln(1+rf_p)` |
| 9 波动（Volatility / Residual Volatility） | `DASTD`（0.74） | **原式保留**：`DASTD = sqrt(Σ_{u∈W_250(t)} w_u (r_u − μ_w)^2)`，`μ_w = Σ w_u r_u`（`Σ w_u = 1`，半衰 `h=40`，停牌 `r=0`；上市满 250 市场交易日否则 NaN；不加 Bessel 修正） | **原式保留（官方参数）**：日超额收益 `r_u − rf_u` 指数加权波动率，窗口 `252`、半衰 `42` |
| 同上 | `CMRA`（0.16） | **用指定 PIT 代理替代**（以官方 `Zmax−Zmin` 替换报告有定义域缺陷字面式）：过去 252 市场交易日从近到远每 21 日分 12 个不重叠月块 `B_1..B_12`（`B_1` 最近），`l_k = ln(Π_{u∈B_k}(1+r_u))`，`Z(T) = Σ_{k=1..T} l_k`（`T=1..12`），`CMRA = max_T Z(T) − min_T Z(T)`；上市满 252 日否则 NaN；`cmra_variant = "barra_zrange"` | **`CNE5-full` 原式保留（官方）**：结构同上但 `l_k = Σ_{u∈B_k}[ln(1+r_u) − ln(1+rf_u)]`（超额对数月收益），`cmra_variant = "barra_zrange_excess"` |
| 同上 | `HSIGMA`（0.10） | **原式保留**：复用 `BETA` 同窗同权 WLS 残差 `e_u = r_{i,u} − (α_w + β r_{m,u})`（`u ∈ W_250(t)`）：`HSIGMA = sqrt(Σ w_u e_u^2)`（窗口 250、半衰 60，与 `BETA` 严格同参） | **原式保留（官方参数）**：复用 full `BETA` 残差，窗口 `252`、半衰 `63` |
| 官方第 10 风格（仅 full） | `NLSIZE`（1.00） | **不纳入 `cne5_avail_report14_v1`**（不进 avail `X_style`；研究对照如需只作独立命名诊断列） | **原式保留（官方派生）**：`z = 市值加权 z-score(LNCAP)` → `u = z^3` → 以 `√ME` 为权重对 `(1, z)` 截面 WLS 取残差 → `winsorize(3σ)` → 市值加权 z-score（纯 `LNCAP` 派生，零额外外部数据） |
| 行业（独立因子） | `X_industry` | 消费 #404 输出 PIT 申万一级矩阵（39 列含 `UNKNOWN`），透传 `industry_classification_source` 与未匹配处理；披露「行业中性用申万而非 Barra 商业行业分类」 | 同左 |

**无风险利率 `rf`**（仅 `CNE5-full` 减 rf 处使用）：免费中国债券信息网 1 年期国债收益率 `y_1y`（akshare `bond_china_yield`，接口深度/限流**标待验证**），按日利率折算（年化小数 ÷365，或 `%` 原值先 ÷100——实现按数据源字段单位统一转为小数年化后 `/365`，并在 manifest 记单位断言）；数据获取失败时兜底 `rf = 0` 并在当日 manifest 标 `rf_fallback_zero = true`。`CNE5-avail` 报告预设不减 rf。`CNE5-avail` 与 `CNE5-full` 首版 `MLEV`/`BLEV` 的 `LD` 缺失时均走小类缺失规则。

#### 5.1.3 首版生效权重、载荷流水线与银行 LD 规则

**首版合成生效权重**（manifest 显式记录原始官方权重 `raw_weights` 与生效权重 `effective_weights` 以及 `omitted_subfactors`）：
- 单小类大类：`Beta`（1.00 BETA）、`Momentum`（1.00 RSTR）、`Size`（1.00 LNCAP）、`Value`（1.00 BTOP）；`NLSIZE`（1.00，仅 full）。
- `Earnings_Yield`（两预设首版相同）：`ETOP = 0.11/0.32 = 0.34375`、`CETOP = 0.21/0.32 = 0.65625`（`EPIBS` 原始 0.68 记 omitted）。
- `Growth`（两预设首版相同）：`SGRO = 0.47/0.71`（≈0.6620）、`EGRO = 0.24/0.71`（≈0.3380）（`EGIB` 0.18、`EGIB_S` 0.11 记 omitted，合计缺失权重 0.29）。
- `Volatility`：`DASTD 0.74 + CMRA 0.16 + HSIGMA 0.10`；`Leverage`：`MLEV 0.38 + DTOA 0.35 + BLEV 0.27`（`0.35`/`0.27`/`0.38` 按名义权重表）；`Liquidity`：`STOM 0.35 + STOQ 0.35 + STOA 0.30`。

**银行 `total_ncl` NULL 处理（#450 实测硬化，消除待决策留白）**：
- `LD` 保持 `total_ncl` 原值定义（NULL 不替换 `total_liab`）。银行 `total_ncl` 实测 100% NULL 时，`MLEV` 与 `BLEV` 因 `LD` 缺失输出 `NaN`（`DTOA` 用 `total_liab/total_assets` 仍可算）。
- 该股 `Leverage` 大类按 #401 §五「个股偶发缺失」规则对非缺失小类按名义权重重归一：只剩 `DTOA` 时 `Leverage_i = DTOA_i`（归一权重 1）；若 `DTOA` 也 NaN 则走「大类所有小类全 NaN → 填 0 + `style_missing_mask`」规则。manifest 记录 `ld_total_ncl_null_share` 与各大类有效覆盖率，报告头部披露「银行股 Leverage 在 v1 主要由 DTOA 承载（`total_ncl` 上游 NULL 未填非流动负债）」。不给银行偷换 `LD` 代理科目；若未来决定改银行 `LD` 公式须递增 `risk_model_version`。
- `oth_eqt_tools` NULL 按 0 处理（#450 非银 0% 非空/有永续债银行股 66% 非空支持「NULL 表无其他权益工具」），全量 staging 做非空分布审计并写 manifest `oth_eqt_tools_null_audit`；若审计发现异常说明该 NULL 非「无工具」则记 NaN 而非盲目填 0。

**风格载荷预处理、合成与正交流水线（顺序严格固定）**：
1. **小类层**：原始值 `±inf → NaN` → 截面 `mean ± 3σ` 截断缩尾（截断赋值边界、不删行；标平台惯例参数）→ **市值加权均值 / 等权标准差 z-score**：`z_i = (x_i − μ_w) / σ_eq`（`μ_w` 用截面非缺失股票 PIT 总市值加权归一权重；`σ_eq` 为普通等权标准差 `ddof=1` 固定；`σ_eq < 1e-12` 该小类当日全截面无区分度记全截面缺失并告警）。
2. **小类 → 大类合成**：结构性全截面裁剪小类用上述固定重归一 `effective_weights`（全截面同一公式）；个股偶发缺失对该股非缺失小类按名义权重重归一 `Σ_{k∈avail_i} w_k z_{k,i} / Σ_{k∈avail_i} w_k`；该股某大类所有非结构性小类全 NaN → 该股该大类暴露填 **`0`**，同时输出逐股 `style_missing_mask`（记录各大类缺失来源与缺失小类）和每日各大类原始有效覆盖率。
3. **大类后处理**：合成大类再做一次 `mean ± 3σ` 截断缩尾 + 市值加权均值/等权 std（`ddof=1`）z-score，得基础 `X_style`。
4. **正交化（只做 MSCI 明文两项，不多做）**：`Residual Volatility`（报告 `Volatility` 列）对 `Beta`：以 `√ME` 为 WLS 权重，自变量含截距与 `Beta` 载荷用 `lstsq` 做截面 WLS 取残差，残差再按「市值加权均值/等权 std `ddof=1`」z-score（`Beta` 零方差时跳过正交并在 manifest 告警）；`NLSIZE`（仅 `CNE5-full`）按四步顺序（`√ME` 权重对 `(1, z)`）。**不做** Size 对其他风格正交、不做全风格两两正交、不做 Liquidity⊥Size 正交。消费端（LP 与 `multiOLS` 辅助）直接消费该持久化尺度，**严禁二次 z-score**。平台惯例参数（`3σ` 缩尾、市值加权均值/等权 std、`√ME` WLS、`CETOP`/`CMRA`/`PE` 代理）在文档与 manifest 标「平台惯例/代理参数（非 MSCI 手册已证实原文）」。

#### 5.1.4 财报 PIT 门控与统一截面报告期锚

1. **禁用 `report_date_ms` 做首披露门控**（#398 证实为最近比较期重披日）。主路径门控 `f_ann_date <= t`（不用 `ann_date` 单独替代），组成项（TTM 各期、CAGR 基末、每股 OLS 各年）各自独立过门控，任一必需项不可见即该小类 `NaN`，**绝不回退该股较旧报告期**。
2. **窄公告日分段采集与版本/去重规则**（D0 采集侧执行，因子域消费冻结快照中的规范行表）：
   - `start_date` 总下限 `'20050101'`（过滤**公告日**，#450 实测 `ann_date`/`f_ann_date` 均落在区间内）；默认按公告日每 **≤4 个自然年**（如 `[2005-01-01,2008-12-31]`、`[2009-01-01,2012-12-31]` 等连续覆盖至当前）分段，每段必须满足 `rows < 100`；若某段返回行数 `>= 100` 自动二分日期区间重拉（下限细分至单月），直到每段 `< 100` 行并校验窗口首尾无缺口；分段与请求参数全部写入采集 manifest。
   - `report_type` 优先级：首版默认 `report_type_priority = ["1"]`（合并报表优先）；在 D0 正式放量前先做 **P0 受控只读探针**（预算单列，见 §9）实测显式 `report_type` 非 `'1'` 是否返回不同 `f_ann_date` 版本以及 `limit/offset` 是否支持分页：若证实某 `report_type`（如 `'4'` 调整合并报表）携带更早公告日版本，按探针结果把固定 `report_type_priority` 表写入采集 manifest 与 `X_style` 派生 manifest；未探针证实前只用 `report_type='1'`，不盲混母公司表/单季表。
   - 对固定 `end_date` 与 `f_ann_date <= t`：先按 `report_type_priority` 顺序选最高优先类别中存在的行，再在该类别内取 **`f_ann_date` 最大**的行；若同一 `(end_date, report_type, f_ann_date)` 有多行（#450 实测存在同公告日重复行）：先请求全业务字段比对，业务字段完全相同的重复行直接 dedup 保留 1 行；业务字段有差异的行按「固定排序键 = 全部请求字段按字段名排序后的 canonical JSON 字符串升序」取第一行并累计 `n_duplicate_key_conflicts` 披露（确定性可复算，不按接口返回顺序任取）。
   - **版本观测状态字段**：派生 manifest 统一写 `version_observation_mode`（枚举 `"multi_version_f_ann_date"` 或 `"single_f_ann_date_observed_only"`，与 C8 及 `input_data_version` 载荷同名）与 `restatement_bias`：当 `version_observation_mode == "single_f_ann_date_observed_only"` 时固定 `"possible_unobserved_in_place_revision"`，当 `"multi_version_f_ann_date"` 时固定 `"multi_version_pit_filtered"`。若降级使用仅含最新值且无历史公告日链的表，门控改为 `first_disclosure_date <= t` 并写 `version_observation_mode = "single_f_ann_date_observed_only"`、`restatement_bias = "possible_unobserved_in_place_revision"`。
3. **首披露日交叉核对**：免费巨潮 `getPrbookInfo`（`pagesize=10000`，全市场约 60 次请求，串行间隔 `>=2s`）与 Tushare `disclosure_date` 交叉核对 `(stock_code, end_date) → first_disclosure_date`（`f006d_0102` 实际披露日）；仅在多版本路径缺行降级时按上述规则使用。巨潮个别缺失期兜底**法定披露截止日次日**：Q1→当年 `05-01`、半年报→`09-01`、Q3→`11-01`、年报→次年 `05-01`。注意 #450 样本 `f_ann_date` 与巨潮实际披露日对 `600519` 年报核对一致（`20130329`），可作正向验证记录。
4. **统一截面报告期锚（硬契约）**：同一截面 `t` 同一小类所有非 NaN 股票使用完全相同的目标报告期（MRQ/TTM 用 `P_ref(t)`，年度成长用 `FY_ref(t)`，两者独立计算），但**个股仍须自身满足 `f_ann_date <= t`**，未披露该股 NaN 绝不回退旧期；新股在 `P_ref` 后才上市无该期合并行也记 NaN（不拼招股书）。
5. **默认 `report_anchor_strategy = "dominant_coverage"`（`min_cov = 0.90` 参数化）**：
   - `vis(i, P, t) = 1` 若 `income` staging 中 `(i, end_date=P)` 存在 `f_ann_date <= t` 有效合并行（或财报可见性基准表），否则 0；`cov(P, t) = (Σ_{i∈U_t} vis(i,P,t)) / |U_t|`。
   - 季度流量/MRQ 锚 `P_ref(t)`：候选集 `C_q` 为 `2005-03-31` 起全部 `0331/0630/0930/1231` 报告期 `end_date`；先取 `P*_q(t) = max_{end_date(P)} { P ∈ C_q : cov(P,t) >= 0.90 }`（更早历史覆盖率近 100%，最大值非空），再施加**单调不回退** `P_ref(t) = max_by_end_date(P_ref(t−1交易日), P*_q(t))`（首日直接取 `P*_q(t)`，比较键为报告期期末日 `end_date`）。效果：年报覆盖过 90% 时全截面统一进纯年报窗口，一季报再过 90% 后统一进 `03-31`。
   - 年度成长锚 `FY_ref(t)`：候选仅 `C_a = {YYYY-12-31}`，同理取 `>= 0.90` 最大 `end_date` 并做 `end_date` 单调不回退，年度标签 `Y = year(FY_ref)`。
   - 取值 `row_at(i, P, t)`：该股 `end_date = P` 且 `f_ann_date <= t` 的行按上述优先级/版本/去重选出的行；不存在返回缺失。
   - TTM：`P_ref` 为 `1231` 直接取年报累计 `Cum(P_ref)`；为 `0331/0630/0930` 时 `TTM = Cum(FY_prev_annual) + Cum(P_ref) − Cum(P_prev_year_same_period)`（`FY_prev_annual` = `year(P_ref)−1` 的 `1231` 年报，`P_prev_year_same_period` = `year(P_ref)−1` 同月日报告期；三项各经 `row_at` 取行，任一缺失或字段 NULL 则小类 NaN）。
   - MRQ 资产负债表（`BTOP`/`MLEV`/`BLEV`/`DTOA`）全取 `row_at(i, P_ref, t)` **同一行**。
   - `CNE5-avail` CAGR：`FY_ref` 年度 `Y` 取末期 `row_at(i, Y-12-31, t)` 与基期 `row_at(i, (Y−5)-12-31, t)`，均 `>0` 才计算 `(V_end/V_base)^(1/5) − 1`，否则 NaN。
   - 备选枚举 `report_anchor_strategy = "statutory_deadline"`（`01-01`–`04-30` 锚上年 `0930`，年报/一季报 `04-30` 后首个交易日切 `0331`，`08-31` 后切 `0630`，`10-31` 后切 `0930`；年度锚 `04-30` 后切当年最新已截止年报）保留作参数诊断对照，首版默认不启用，其诊断锚值每日写 manifest。
6. **审计参数（进 `derived_inputs/x_style` manifest）**：`report_anchor_strategy`、`min_cov`、`P_ref(t)`/`FY_ref(t)`、当日锚覆盖率与法定截止日参考锚、`raw_weights`/`effective_weights`/`omitted_subfactors`、`analyst_subfactors_status`、`cetop_proxy`、`cmra_variant`、`ld_caliber`、`version_observation_mode`、`restatement_bias`、`n_duplicate_key_conflicts`、各大类 `style_coverage` 与 `size_total_mv_coverage`。修改策略或阈值必须改变 `risk_model_version` 或派生输入参数哈希。

#### 5.1.5 价量窗口、WLS、风险模型窗前 staging 与 `LNCAP` 兜底

- **风险模型专用窗前 staging 扩窗**：Alpha 因子 `t0 = 2012-01-04`、`L_max = 252`、staging 首日 `2010-12-22` 不变；**风险模型行情 staging（及对应外部 raw 采集窗口）起点前移至 `2009-11-01`**（覆盖 `CNE5-full` RSTR `s−524` 回看与余量，确保 `2009-11-01` 至 `2012-01-04` 之间满窗；实施预检按交易日历核对 `CAL[idx(2012-01-04)−524]` 不早于 `2009-11-01`——若早于 `2009-11-01` 则前移到满足 `idx(t0)−524` 的交易日并在 manifest 记录实际起点，默认目标起点 `2009-11-01`）。全量 staging 落本地 Parquet 不写生产表。
- **固定市场交易日窗口规则**：先在 A 股市场交易日历上构造连续交易日索引：
  - **已上市停牌日**（`tradestatus=0`）：收益率 `r = 0`、日换手 `turn = 0`（`turnover_rate` NULL 补 0 后 `sum`，禁止 `.mean()` 跳过 NaN 改分母）；窗口内 `Σ turn <= 0`（全窗长期停牌）时 `ln` 小类记 NaN。
  - **上市未满窗口长度的新股**：上市前日期不填 0 凑数，该小类直接记 NaN（不用 `min_periods` 部分窗近似）。
  - 个股日收益 `r = close_qfq / preclose_qfq − 1`（与 #400 `RET` 同口径），`ln(1+r)` 要求 `1+r > 0`（负价异常或 `1+r <= 0` 脏数据记 NaN 并告警）。
- **半衰指数权重与 WLS**：对参与加权的 `W'` 个有效观测按时间从旧到新第 `j = 1..W'`（RSTR 只对跳过 `L` 日后的 `T` 个观测从旧到新排序赋权，最近被保留的那期权重最大）`raw_j = 0.5^((W' − j)/h)`，`w_j = raw_j / Σ raw`（`Σ w_j = 1`）。`BETA` 含截距 WLS：`α_w = μ_{i,w} − β μ_{m,w}`，`β = Σ w_j(r_{i,j}−μ_{i,w})(r_{m,j}−μ_{m,w}) / Σ w_j(r_{m,j}−μ_{m,w})^2`（加权均值 `μ`，禁普通 OLS 事后加权；分母 `Var_w(r_m) = 0` 记 NaN）；`HSIGMA = sqrt(Σ w_j e_j^2)`（同 `w_j` 与 WLS 残差）；`DASTD` 同理用归一 `w_j` 加权方差开方（不加 Bessel 修正）。
- **`LNCAP` 总市值三级兜底链**（外部兜底采集归 D0，因子域只读快照内分片）：
  - 主值：`daily_basic.total_mv`（万元，`>0`）。
  - 一级兜底（当日 `daily_basic` 行存在但 `total_mv` 空或 `<=0`）：同行 `close × total_share`（`close` 元/股 × `total_share` 万股 = 万元；`total_share <= 0` 不兜底）。
  - 二级兜底（个股当日整行缺失 `daily_basic`，如部分退市股）：对快照内预采的股本变更表（东财 `stock_zh_a_gbjg_em` 或地图外股本事件 staging，按 `变更日期` 展开当日时点总股本 `S(t)` 股）用未复权收盘价 `close_raw`（Tushare `daily.close` 或 raw 快照）计算 `total_mv_fallback = close_raw × S(t) ÷ 10000`（万元）。**严禁拿最近财报期末股本乘除权后股价**；股本端点无法确认当日股本记 NaN。D0 采集东财兜底只对缺失股票清单定向串行拉取、间隔 `>=2s` 礼貌等待、记请求台账与断点；其对退市股覆盖与反爬阈值**标待验证**，若探针被拒/反爬立即停止并披露。
  - 末端缺失：仍无市值 → 该股 `LNCAP = NaN`（Size 为单小类大类 → 个股 Size 暴露填 0 + `size_missing_mask`），其他以市值为分母的 `ETOP/CETOP/BTOP` 因分母缺失 NaN 走各自大类缺失规则。
- **覆盖监控**：manifest 记录每日 `size_total_mv_coverage` 与 `style_coverage`；`size_total_mv_coverage < 0.98` 时标 `coverage_warning = true` 并附缺失股票代码清单，不静默删股。财务分子全历史统一取自 Tushare staging 单一来源，本地 PG 2019 后 fuyao 三表只作抽样对拍参照，不拼接混接。

### 5.2 行业矩阵、基准权重向量 `b`、外源指数与 Alpha30 FF3（#404）

#### 5.2.1 `X_industry` 使用规则汇总

生成规则与 39 列固定 `const` 数组见 §3.4（申万 `level1_code`、`801890→640000`、`board_code DESC`、`UNKNOWN` 恒列和 1、字典外 fail fast）。`X_industry` 同一张矩阵与列序贯穿 Step1 投影、Step2 行业项与 LP 行业约束左侧 `X_ind'w` 及基准行业权重 `b_ind = X_ind'b`（LP 约束只用前 38 个经济行业列，`UNKNOWN` 不进带约束只出诊断权重 `portfolio_unknown_weight`/`benchmark_unknown_weight`；回归中 `UNKNOWN` 是完整一组）。回归求解等权 OLS `lstsq(rcond=None)`，某日某行业列 0 股票时保留全 0 列，若单列输出行业收益诊断 `f_ind,g` 则记 NaN 并 `industry_empty_g = true`（主报告 `f_k` 不取行业参数，不伪造行业收益 0%）。

#### 5.2.2 基准权重向量 `b`（`w_benchmark`）与 `b_ind`（#404 Q2 + #450）

1. **主源与精确取数**：Tushare `index_weight`（`index_code = "000905.SH"`，仅当报错或无数据核对 `399905.SZ` 并记录，不混用重复代码），由 D0 落不可变 Parquet staging。`weight` 单位 `%`（#450 实测每期 500 行、权重和 `100.011%/99.995%/100.01%` 等，在 `100% ± 0.02%` 舍入内）→ 除以 100 转小数后归一使 `Σ b_{i,m} = 1`。合格月末锚条件：权重和与 100% 偏差在容差内（如 `abs(sum_w − 100) <= 0.5` 百分点，参数写 manifest）且成分行数 `>= 475`。日期必须对齐 A 股交易日历上的有效月末锚日期（#450 两样本期均为月末最后交易日；若出现非月末异常日期行按「非月末锚不自动认作月末锚」处理并记审计告警，防文档样例异常日期混作锚）。
2. **PIT 锚与月内漂移（B-a 纯月末锚漂移）**：
   - 只允许使用锚定日 **`m < t`（严格早于信号日 `t`）** 的最新合格月末权重锚，消除月末文件当日晚间发布时点不确定性。
   - 在 `(m, t]` 内按成分股收益漂移：`b̃_{i,t} = b_{i,m} · ∏_{s∈(m,t]} (1 + r_{i,s})`，其中 `r_{i,s} = close_s / preclose_s − 1`（除权参考前收口径，取自输入快照同源 raw 序列，严禁混非 PIT 异锚价差）；停牌（`tradestatus=0` 或无成交行）`r = 0`；正式摘牌后（`delist_date <= t`）该股权重清 0 并从分母移除。`preclose` 缺失导致 `r` 不可定义的非停牌行当日按 `r = 0` 保守处理并计数告警（`n_preclose_missing_fallback_zero`）。
   - 归一化：`b_{i,t} = b̃_{i,t} / Σ_j b̃_{j,t}`（若分母 `<= 0` 该日 `b` 异常进入 L2/L4 判定，不产 NaN 向量）。
   - **月内调样方案 B-a**：首版**不解析中证调样公告 PDF 改月内成分**；6 月/12 月定期调样生效后至下一月末锚日期之间接受最长约 1 个月「成分名单近似滞后」，在 manifest 与报告显式披露。
   - **强制跟踪偏离诊断**：每期/汇总输出漂移 `b` 组合日收益（`Σ_i b_{i,s−1} r_{i,s}`）相对真实中证500 指数日收益（`index_daily` `000905` `close/prev_close − 1`）的日均跟踪差、年化跟踪差（×252）、跟踪差标准差年化 TE（√252）、最大单日绝对偏离，及四级 `benchmark_weight_mode` 占比（`index_weight_drift` / `stale_anchor_drift` / `constituent_proxy_weight` / `benchmark_constraints_unavailable`）。**业绩超额与 IR 的基准收益始终取 `000905` 指数点位收益**（披露其为价格指数非全收益指数、分红差异），不用近似 `b` 组合收益替代业绩基准；`b` 仅作中性约束参考向量。披露 `close/preclose` 漂移含分红调整与点位收益轻微口径差。
3. **四级降级链（manifest 记 `benchmark_weight_mode` 与原因）**：
   - **L1 `index_weight_drift`**：存在合格月末锚 `m < t`（未归一权重和容差内、成分行数 `>= 475`）→ 正常漂移。
   - **L2 `stale_anchor_drift`**：当期快照缺失或异常 → 沿用上一期**合格**锚继续漂移，记 `stale_anchor_days`（`t` 减锚日 `m` 的自然日数）；距锚日自然日差 **`> 45` 天**仍无新合格锚时停止续漂进入 L3（`<=45` 天允许 L2，`46` 天起进 L3）。
   - **L3 `constituent_proxy_weight`**：无合格 `index_weight` 锚（含起点晚于目标日或长期断档）→ 用当期 **PIT 成分名单 + 代理权重**。PIT 成分来源优先级（均由 D0 预采入输入快照，因子域不联网）：① 若 D0 已建「中证官网调样公告重建 PIT 成分」工件则用之（免费公告回溯 #398 核至 `2005-06-22`）；② 未建时可用 D0 预采的 baostock `query_zz500_stocks(date=t)` 周度快照（官方周一快照，2006 起，需在 baostock 租约内由 D0 按 ADR 0019 纪律采集落 Parquet）按 `<= t` 最近快照近似当日成分并披露「周度快照粒度误差」。代理权重顺序：`daily_basic.circ_mv`（成分股 `circ_mv` 缺失率 `<= 5%` 时剔缺失行归一）→ 若缺失率 `> 5%` 退 `daily_basic.total_mv` → 再缺退「当期 PIT 成分内等权」。全部标「代理权重 ≠ 中证自由流通调整市值权重」，并记录 `benchmark_weight_coverage`。
   - **L4 `benchmark_constraints_unavailable`（fail closed）**：连 PIT 成分名单也无法获得（或整期成分覆盖完全失真，如有效成分覆盖低于声明下限——固定诊断下限写入 manifest，默认 `coverage < 0.5` 视为完全失真）→ `b` 标记不可用。应用层行为按 #408：signal 模式 fail closed `exit 1`、`error_kind="benchmark_constraints_unavailable"`；backtest 不调 LP、保持原仓（`benchmark_unavailable_hold_prev`）。
   - 任何级别**严禁**拿当前成分回填历史、严禁用全 Universe 等权或全 Universe 市值权重冒充中证500 `b`。
4. **定义域（`b` 不缩到 Alpha `U_t`）**：`b`、`b_ind = X_ind'b`、`d_S = X_style'b` 全部在**完整中证500 成分向量**上计算（含当日停牌或戴帽 ST 的成分股——其 `X_style` 与 `X_ind` 仍按规则计算，`X_style` 无 NaN）；**不把 `b` 重归一到 `U_t`**。LP 变量 `w` 只覆盖当期可买候选与锁定持仓，`b` 在非 LP 变量成分上的贡献按 §5.3 约束矩阵形式作为常数并入约束右端。中证500 成分股中 `X_style` 若有个股行业 `UNKNOWN` 则计入 `b_ind,UNKNOWN` 诊断。

#### 5.2.3 `BENCH_CLOSE` / `BENCH_OPEN` 绑定

`bench_index_code = "000905"`：`BENCH_CLOSE = index_daily['000905'].close`、`BENCH_OPEN = index_daily['000905'].open`（原始指数点位，不复权、不减基期；`000905` 在库内 2005 起零缺口已实测，快照仍逐日核验覆盖），按 `trade_date` 精确广播对齐到个股面板（**严禁按数组位置 `dropna` 拼接**）。用于 `Alpha75, Alpha149, Alpha181, Alpha182`；`Alpha190` 不用。Alpha75 分母 `COUNT(BENCH_CLOSE < BENCH_OPEN, 50)` 可为 0 按 G-NAN 置 NaN；Alpha181 保留点位原值幂次；`BENCH_*` 序列自身缺失时依赖因子当日 NaN 不填 0/LOCF。`beta_market_index_code = "000300"` 属风险模型参数与之分离。

#### 5.2.4 经典 BM 口径 FF3（`ff_spec_version = "ff3_classic_bm_v1"`）

| 参数项 | 冻结取值（全部计入 `ff_params_hash` 参数载荷；`ff_params_hash` = 参数表对象 canonical JSON SHA256） |
|---|---|
| 市场范围与在市条件 | 沪深 A 股（排除北交所）；形成日 `F_y` 在市条件 `list_date <= F_y` 且（`delist_date` 为空或 `delist_date > F_y`） |
| 形成频率与生效时点 | **年度**：形成日 `F_y` = 第 `y` 年 6 月最后一个交易日；新组合自 `s > F_y` 的第一个交易日（7 月首个交易日）起生效，`F_y` 当日收益仍归旧组合，持有至下一形成日 `F_{y+1}`（含当日——即组合权重在 `[F_y` 后首个交易日, `F_{y+1}]` 区间使用 `F_y` 形成权重，`F_{y+1}` 当日收益用 `F_y` 组合的漂移权重计算，收盘后才切新组合；与「`F_y` 当日收益归旧组合」自洽无重叠） |
| 6 组合入池过滤 | `F_y` 当日：`isST = 0`（PIT `isST`）、`tradestatus = 1`（未停牌）、`ME = daily_basic.total_mv`（万元）非空且 `> 0`；上一财年年报 `end_date = '{y-1}-12-31'` 的 `BE_common` 按 `f_ann_date <= F_y` 可见并存在（版本与去重规则同 §5.1.4） |
| `BE_common` 与 `BM` | `BE_common = total_hldr_eqy_exc_min_int − COALESCE(oth_eqt_tools, 0)`（元 `÷10,000` 转万元；NULL 审计规则同 §5.1.3）；`BM = BE_common(FY_{y−1}) / ME(F_y)`（两者万元，无量纲；分母为 6 月末形成日总市值） |
| Size / BM 阈值 | 仅在通过 6 组合入池过滤的股票池内计算：`ME` 中位数二分（`<= median` → `S`，`> median` → `B`）；`BM` 按 `np.quantile(bm, [0.3, 0.7], method="linear")` 得 `p30, p70`（`BM <= p30` → `L`，`p30 < BM <= p70` → `M`，`BM > p70` → `H`）；独立交叉成 6 组合：键名在代码中用 `S_L, S_M, S_H, B_L, B_M, B_H`（下划线避免与变量 `BM` 混淆），语义对应 `SL, SM, SH, BL, BM(med), BH` |
| 组内收益加权与漂移 | 形成日按 `ME(F_y)` 总市值加权初始化组内权重；持有期逐日自然漂移不再平衡：`w_{i,s} ∝ w_{i,s−1}(1 + r_{i,s})` 组内归一，`R_{p,s} = Σ w_{i,s−1} r_{i,s}`（`r = close/preclose − 1`，停牌 `r = 0`）。正式摘牌后该股权重从组内移除并将残余权重按比例分配给组内其余在市股票归一（披露「退市残值按比例再投资本组其余股票」简化假设；摘牌前停牌期 `r = 0`） |
| `SMB_t` / `HML_t` | `SMB_t = (R_{S_L} + R_{S_M} + R_{S_H})/3 − (R_{B_L} + R_{B_M} + R_{B_H})/3`；`HML_t = (R_{S_H} + R_{B_H})/2 − (R_{S_L} + R_{B_L})/2`（单位小数收益） |
| 市场组合收益 `R_{mkt,t}` | `AllA_t` = 当日在市全部沪深 A 股（含 ST 与 `BE<=0` 股，排除北交所），权重取**前一交易日收盘总市值 `ME_{i,t−1}`**：`R_{mkt,t} = Σ_{i∈AllA_t, ME_{i,t−1}>0} ME_{i,t−1} r_{i,t} / Σ ME_{i,t−1}`（停牌 `r = 0`，仅纳入 `r` 可定义的股票） |
| 无风险利率 `RF_t` 与 `MKT_t` | 中债 1 年期收益率 `y_1y`（`bond_china_yield`）：日利率 `RF_t = y_1y / 100 / 365`（`y_1y` 为百分数数值如 `2.3`）。PIT 门控：只用 `<= t−1`（`t` 之前最近已发布交易日）的曲线值；缺失时前值 LOCF 最多 **5 个交易日**，仍缺则 `RF_t = 0` 并标 `rf_fallback_zero_t = true`。`MKT_t = R_{mkt,t} − RF_t`（小数收益） |
| 序列起点与顺延 | 默认从 **`2010-07-01`** 起连续产出（用 `2010-06-30` 形成日与 `FY2009` 年报 `BE`；#450 已实测 `2010-06-30` `daily_basic` 1,769 行 100% 非空、`daily_basic` 起点可用）。若全量 staging 显示 `FY2009` 财报起始覆盖不足，顺延起点到「首个市值与财报均满足完整入池条件的 6 月形成日之后第一个交易日」，在 manifest 如实登记顺延起点与 `t0` 后 A30 可用偏移 |
| CH-3 对照诊断门禁 | 下载鸣石公开 `CH3_factors_daily` xlsx（由 D0/外部预检下载，记录 URL、数据截止日期、文件 SHA256，**不入 git、不二次分发**），对齐重叠交易日计算 Pearson `corr(MKT_local, mktrf_CH3)` 与 `corr(SMB_local, SMB_CH3)`，并列均值与 std 比。**任一相关系数 `< 0.5`（或方向显著反号）触发人工复核门禁**：FF 工件 `approved = false`，暂停排查单位/口径/分位/权重，**严禁自动调参凑相关**。CH-3 `VMG` 只作额外参考列打印，不混入默认（#413 已实测正式构建 `corr=0.998187 / 0.947609` 过门禁，可作实施参照而非免跑依据） |
| 输出与单位契约 | Parquet 主列 `MKT, SMB, HML`（**小数日收益**，如 `0.01` = 1%，满足 `daily_decimal_return`）+ 诊断列 `R_mkt, RF, rf_fallback_zero, rf_locf_flag, 各组合股票数, bm_excluded_share` 等；不可变分段 Parquet + manifest（含输入 staging 哈希、`ff_params_hash`、CH-3 门禁结果与下载文件 SHA、实际起点）。基线前缀文件 SHA256 即 `ff_parquet_sha256` |

- **A30 缺失铁律与过渡子集**：任一 FF 列在窗口内缺失或 staging 未覆盖时 Alpha30 输出 `NaN`，快照 manifest 与报告记录不可用段与覆盖率，**严禁填 0**。`report191`（`approved_default`）要求 A30 外源 staging 就绪且 CH-3 门禁 `approved=true`。过渡期可用独立 ID 子集 `report190_no_a30_dev`（`excluded_factors: ["Alpha30"]`、`exclusion_reason: "ff_staging_not_ready"`、`approval.status` 非 `approved_default`），联合回归因子维数按实际子集重估，严禁从 191 截列。披露 A30 个股腿 `CLOSE/DELAY(CLOSE,1)-1` 与 `MKT = R_mkt − RF` 的口径差（日频 RF 小，含截距 OLS 主要吸收进截距）。


### 5.3 `strategy_params_v1` 参数契约与 LP 建模（#408）

#### 5.3.1 参数版本、哈希与覆盖优先级

- `strategy_params_version = "strategy_params_v1"`；JSON Schema = 本蓝本 [`strategy-params-v1.schema.json`](../schemas/strategy-params-v1.schema.json)（35 个顶层 required 键全闭包）。`strategy_params` 存**解析合并后的完整参数对象**（结构见下表，默认值由 `default_strategy_params()` 常数给出；本蓝本 `validate_blueprint.py` 中同名函数即默认字面量参考）。
- **`strategy_params_hash`** = 对解析后完整 `strategy_params` 字典按 canonical JSON（`json.dumps(p, ensure_ascii=False, sort_keys=True, separators=(',',':'), allow_nan=False)` UTF-8）计算 `"sha256:" + sha256_hex`。**非有限值硬化**：#408 原文写「剔除浮点非有限值」——本蓝本明确为**遇到 NaN/±inf 直接拒绝（`ValueError` → 参数错误 `exit 2`），绝不静默剔键**，否则删去某键与给默认值可能撞哈希。
- **覆盖优先级**：`内置默认 < --strategy-params-file <JSON> < 显式 CLI 参数`（唯一例外：`--tc` 对 `tradable_sim` 非法直接 `exit 2`，不进入覆盖合并）。JSON 参数文件只允许多层点路径或扁平点路径键？**统一扁平键名**：参数文件 JSON 为顶层参数键对象（只允许 `strategy_params_v1` Schema 的顶层键名，嵌套对象如 `solver_options` 整对象给出或按 `key.subkey` 不支持——**定稿：参数文件与 CLI 只覆盖 Schema 顶层键；覆盖 `solver_options`/`lambda_leg_split`/`fallback_policy` 时给完整子对象，`lambda_leg_split` 若用户只给 `lambda_opt` 未显式给 `lambda_leg_split` 则由系统同步把两腿设为 `lambda_opt/2`，但若用户显式给了不相容的 `lambda_leg_split` 则加载校验报错 `exit 2`**，避免 `lambda_b+s != lambda_opt`）。
- Run Manifest 必写：完整解析 `strategy_params` 快照、`override_diff`（相对内置默认逐键路径差异对象：`{"lambda_opt": {"default": 0.003, "resolved": 0.005}}` 格式——**统一 `override_diff` 类型为 `object`，key 为点路径如 `"delta_ind"`、`"solver_options.primal_feasibility_tolerance"`，value 为 `{"default": ..., "resolved": ...}`**，加载时核与默认值差异一致）、`strategy_params_hash`、非默认旗标 `non_default_strategy_params`（`strategy_params_hash != strategy_params_hash(default_strategy_params())` 即 `true`；注意 `lambda_leg_split` 随 `lambda_opt` 自动同步时若 `strategy_params_hash` 改变同样判 `non_default=true`，保证主验收只认纯默认参数）。非默认时报告头部大字披露。

#### 5.3.2 完整参数表（默认值、单位与口径）

| 参数键 | 默认值（类型） | 单位 / 口径与规则 |
|---|---|---|
| `strategy_params_version` | `"strategy_params_v1"`（const string） | 参数契约版本 |
| `simulation_mode_primary` | `"tradable_sim"`（enum：`tradable_sim`/`report_sim`） | 主回测/信号仿真口径；`tradable_sim` 是唯一主验收口径，`report_sim` 仅方法对拍参照 |
| `execution_lag_open_bars` / `holding_bars` | `1` / `2`（int，`>=1`） | 交易日 bar；信号 `t` 收盘 → `t+1` 开盘成交 → 持有 2 个 open-to-open bar |
| `rebalance_phase_anchor_date` | `"2012-01-04"`（ISO date） | 调仓日判定：`(idx(t) − idx(anchor)) % holding_bars == 0` |
| `factor_return_lookback_T` (`T`) | `250`（int，`>=1`） | 有效联合因子收益天数（恒精确平均 250 个真实 `f^{(J)}`） |
| `warmup_max_missing_slots` (`K_max`) | `20`（int，`>=0`） | 交易日槽整数；最大扫描 `T + K_max = 270` 槽（与 Manifest `research_config_hash` 同源一致——`apply` 启动断言解析后 `strategy_params` 的 `factor_return_lookback_T`/`warmup_max_missing_slots`/`min_cross_section_n`/`min_joint_residual_df`/`rebalance_phase_anchor_date` 与 Factor Set Manifest 同名键一致；若不一致属非默认覆盖但会导致预测窗与 Manifest 研究配置漂移：**规则统一：这 5 个研究口径键在 `apply` 中强制与清单一致，CLI/文件传入不同值直接报参数冲突 `exit 2`（`research_config_mismatch`）**，防应用层绕开 `research_config_hash` 改窗口） |
| `min_cross_section_n` / `min_joint_residual_df` | `250` / `100`（int） | 与 Manifest 一致性断言同上；每日联合 `f^{(J)}` 估计门禁 |
| `return_price_basis` | `"next_open_to_next_open"`（enum） | `E(ε)` 为 `holding_bars=2` 日 open-to-open 周期收益；LP 目标内**不除 2、不乘 252**，成本**不乘 126** |
| `industry_columns` | 39 列 `const` 数组 | LP 只用前 38 个经济行业；`UNKNOWN` 不进带约束，仅输出 `portfolio_unknown_weight` 与 `benchmark_unknown_weight` 诊断；字典外新一级码 fail fast |
| `delta_ind` | `0.05`（number `0..1`） | 无量纲相对比例；38 行业带 `[(1−δ_ind)·b_ind,g, (1+δ_ind)·b_ind,g]`（`b_ind,g=0 ⇒ w_ind,g=0`，无绝对百分点下限） |
| `delta_style` | `0.1`（number `>=0`） | z-score 载荷带：9 个 `cne5_avail_report14_v1` 风格列 `d_{S,m} − δ_style ≤ X_style,m'w ≤ d_{S,m} + δ_style`，中心 `d_S = X_style'b`（非 0，含池外固定权重贡献按全组合 RHS 形式），与 #401/#404 同一 `X_style` 快照不二次标准化 |
| `risk_model_version` | `"cne5_avail_report14_v1"`（string） | 必须与 Factor Set Manifest `risk_model_version` 一致（`apply --risk-model` 若传也仅作一致性断言，不等报 `risk_model_mismatch` `exit 1`） |
| `strict_comparison_params` | `{"delta_ind": 0.0, "delta_style": 0.0}`（闭包 object） | 仅对照情景标签 `report_literal_strict` 引用（运行器构造第 ⑦ 对照臂时读取） |
| `lambda_opt` | `0.003`（number `>=0`） | 无量纲（每单位单边权重金额的收益单位）：目标 `max w'E(ε) − λ_opt·(1/2)Σ\|Δw\|`；备选 `0.002` |
| `lambda_leg_split` | `{"lambda_b": 0.0015, "lambda_s": 0.0015}`（闭包 object） | `lambda_b = lambda_s = lambda_opt / 2`；买卖腿变量 `b, s >= 0` 满足 `w − b + s = w_prev_drift`（即 `Δw = b − s`）；目标写 `− lambda_b·Σ b − lambda_s·Σ s`，因最优解不会同时让同一 `i` 的 `b_i, s_i` 非零（目标系数均为正时同增只会降目标），其和精确等于 `λ_opt·Σ max(Δw_i,0)`；在满仓 `Σ b = Σ s` 下等于 `λ_opt/2 · Σ(b+s) = λ_opt·B`，与报告 `λ_opt·(1/2)Σ\|Δw\|` 恒等（`Fraction` 手算金标验证） |
| `cost_binding_mode` | `"decoupled"`（enum：`decoupled`/`bound_tc`） | `tradable_sim` 固定 `"decoupled"`（`simulation_mode_primary=="tradable_sim"` 必须 `cost_binding_mode=="decoupled"`，`report_sim` 必须 `"bound_tc"`，加载交叉校验）；`report_sim` 表 13 对拍用 `"bound_tc"` |
| `report_tc_grid` | `[0.003, 0.004, 0.005, 0.006, 0.007, 0.008, 0.009, 0.010]`（array number>0） | 绑定模式 `λ_opt = TC`、`c_buy = TC/3`、`c_sell = 2TC/3`（`c_buy+c_sell=TC`）、滑点 0；默认参照 `TC=0.003` |
| `solver_method` / `solver_options` | `"highs"` / `{"primal_feasibility_tolerance": 1e-9, "dual_feasibility_tolerance": 1e-9}` | `scipy.optimize.linprog(method="highs", options={...})`；容差写 Run Manifest。解后**只核验不修改**权重（禁手工 clip/清零/归一），硬约束或 bounds 违约 `>= 1e-9` 判求解异常 |
| `track_error_in_objective` | `false`（const false） | 跟踪误差只作事后指标，不进目标或 LP 约束（报告 3.6.1 原则） |
| `budget_mode` | `"full_investment_sum_w_eq_1"`（const string） | LP 内 `Σ_{i∈var} w_i = budget_rhs`（池外固定权重 `w_fixed_sum` 扣除后 `budget_rhs = 1 − w_fixed_sum`）；全组合含现金表述见下；`w >= 0` |
| `limit_detection_mode` | `"exact_raw_limit_price"`（enum） | 正式默认：用输入快照 raw `preclose` 以 `Decimal` `ROUND_HALF_UP` 精确到 `0.01` 元算 `limit_up_raw`/`limit_down_raw`，与 `open_raw` 比较。降级 `"ratio_approx_degraded"`（用 `open/preclose − 1` 阈值 `lim − 0.002`）只许非正式运行且 `main_acceptance_passed` 恒 false |
| `limit_rule_table_version` | `"cn_limit_bands_v1"`（string） | 绑定 §5.4.2 板块涨跌幅分段常量表版本（进 `strategy_params_hash`） |
| `exclude_prev_close_limit_up` | `false`（bool） | 默认**不**额外剔除 `t` 收盘涨停股（回测与信号同源；设 true 属非默认覆盖） |
| `held_missing_alpha_policy` | `"zero_neutral_alpha"`（enum） | 池内持仓 `E(ε)` NaN 时目标系数取 0 并计 `n_held_zero_alpha_imputed`；备选 `"lock_sell"`（`s_leg=0` 锁卖）与 `"force_sell"`（可卖时强制清出）仅作对照参数 |
| `delisted_residual_recovery_rate` | `0.0`（number `0..1`） | 摘牌残余回收率，默认 0 纯核销（规则见 §5.4.4） |
| `commission_rate_buy` / `commission_rate_sell` | `0.0003` / `0.0003`（number `>=0`） | 双边全佣（含经手费/过户费）；`min_commission_modeled = false`（最低 5 元不建模，manifest 与报告披露小资金影响） |
| `min_commission_modeled` | `false`（const false） | 最低佣金建模关闭标识 |
| `stamp_tax_sell_schedule` | `[{"end_exclusive":"2023-08-28","rate":0.001}, {"start_inclusive":"2023-08-28","rate":0.0005}]`（闭包分段数组） | 仅卖出计收（起点 `2012-01-04` 无更早分段；相邻段 `end_exclusive == 下一段 start_inclusive` 机检）。2023-08-28 减半对应财政部/税务总局 2023 年第 39 号公告线索，官方原文未取到正文 → 实施前 P0 核验官方 URL，核验前 manifest `stamp_tax_official_text_verified=false` 并在报告头部标「印花税费率切点官方原文待核验」 |
| `slippage_buy` / `slippage_sell` | `0.001` / `0.001`（number `>=0`） | 每边滑点 0.1%（10bp），进 §5.5 固定点成交价与账本；敏感性四档 `[0, 0.0005, 0.001, 0.002]`（其余默认不变） |
| `fallback_policy` | `{"mode":"b_lex","ladder_delta_style":0.5,"ladder_delta_ind":0.15}`（闭包 object） | `mode` 枚举 `b_lex`（唯一主策略）/`fixed_ladder_relax`（对照臂 A：无解先把 `delta_style` 放宽至 `ladder_delta_style`（默认 0.5）重解，仍无解再把 `delta_ind` 放宽至 `ladder_delta_ind`（默认 0.15）重解，记 `constraint_relaxations`，仍无解保持原仓）/`hold_prev`（对照臂 C：基础无解即保持原仓不放宽）。后两者仅作 `comparison_arm=true` 对照情景，永不作默认 `main_acceptance_passed` 路径 |

> 说明 `w_fixed` 与预算关系：池内 `w_prev = w_prev_drift` 在 `var_cols` 的分量，池外固定持仓权重 `w_fixed`（`Σ w_fixed = w_fixed_sum`）与现金权重 `w_cash_prev = 1 − Σ_{全部持仓} w_prev_drift_i` 保持。因预算硬约束写为全组合目标权重 `Σ_{i∈var} w_i + w_fixed_sum = 1`（即 `Σ_{var} w = budget_rhs = 1 − w_fixed_sum`，满仓预算由 LP 内池内目标吸收可用预算），调仓前存在现金占比 `w_cash_prev` 时 `Σ_{var} w_prev + w_fixed_sum <= 1`，差额即现金权重。若 `w_fixed_sum > 1 + 1e-9`（容 `1e-12` 浮点尘，超过即账本异常 fail closed）抛错；**禁止像原型那样 `np.clip` 静默裁剪**。池外固定持仓（极个别缺 `X_style` 行的持仓不进变量池）在行业/风格约束 RHS 中以 `fixed_ind_w = X_ind,fixed' w_fixed`、`fixed_style_w = X_style,fixed' w_fixed` 常数扣除：`约束左侧对 LP 变量部分为 A_var w_var`，上下界分别为 `lower_full − fixed_*`、`upper_full − fixed_*`（若 `fixed_ind_w` 已在经济行业上则逐行扣；池外固定持仓仍贡献行业/风格暴露）。基准 `b` 的非变量成分**不减去 RHS**：因为 `b` 的暴露中心 `b_ind` 与 `d_S` 本身就是完整基准组合暴露（标量向量 RHS），只对组合变量左侧 `w` 求和并按 `fixed` 调整，确保约束含义为全组合暴露 `X' w_total` 落在 `b` 的带内。若池外固定权重 `w_fixed` 中个股不在完整 `b` 里，`b_ind` 与 `d_S` 仍按完整基准算（全组合相对基准暴露约束的标准 RHS 写法：`lower_b − X_fixed'w_fixed <= X_var'w_var <= upper_b − X_fixed'w_fixed`）。同时断言 `budget_rhs = 1 − w_fixed_sum` 必须满足 `0 <= budget_rhs <= 1`（由 `w_fixed_sum` 断言保证）；若现金存在 `w_cash_prev > 0`，LP 预算仍要求调仓后满仓 `Σ w_target_full = 1`（把可用现金投入池内目标），成交账本不动点则按现金守恒决定实际成交股数使现金趋近 0（见 §5.5 公式，二者一致：`V_post_open` 为扣费后净值，`w_var` 目标比例 `var_share = wv / sum(wv)` 作用于可投资资产）。

#### 5.3.3 LP 变量池与权重定义汇总

- **池内股票** = 当日新买候选 ∪ 全部现有持仓（含 ST/停牌/退市持仓，只要有 `X_style` 行）。极个别缺 `X_style` 行的持仓不进变量池，其权重 `w_fixed` 作常数扣除并记 `n_fixed_outside_lp_holdings` 与 `w_fixed_sum`。
- **`w_prev_drift`（调仓前漂移权重）**：各持仓在成交前开盘标记价值 `v_open_i = q_prev_i · P_open_ref_i` 除以 `V_pre = cash_prev + Σ v_open_all`（全部持仓含池外，现金含 `cash_prev`）。`P_open_ref_i` 为**同固定快照 qfq 尺度开盘价**：非停牌且开盘价有效时为 `open_raw_i × m_i,t`（qfq 尺度），停牌或开盘价无效时用该快照同尺度的最近收盘标记价 `P_close_mark_prev`（估值连续用，不进因子截面）。
- **新买候选过滤**：`U_t`（沪深 A 非 ST 排除北交所）∩ 非当日停牌 ∩ 非退市整理期 ∩ `E(ε)` 非 NaN（风格行可用，`X_style` 完整）∩（按 `exclude_prev_close_limit_up` 配置，默认 false 不剔昨收涨停）。

### 5.4 不可成交 bounds、精确限价、ST/退市规则（全部经 LP bounds 表达）

#### 5.4.1 精确涨跌停价与分段幅度

- **`exact_raw_limit_price`**：`limit_up_raw = (Decimal(str(preclose_raw)) * Decimal(str(1 + lim))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)`，`limit_down_raw = (Decimal(str(preclose_raw)) * Decimal(str(1 - lim))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)`（其中 `lim` 用 `Decimal` 字符串精确值如 `"0.10"`，不经过二进制浮点误差后再舍入）。比较容差 `1e-9` 元。无 `preclose_raw` 时该标的当日按开盘锁不可用保守处理（禁买 `b_leg=0`，若持仓按不可确认卖出锁 `s_leg=0` 并记 `n_limit_price_missing_locked`，不计入可精确限价主验收干净集除非快照已补齐）。
- **板块涨跌幅 `lim` 分段表（`limit_rule_table_version = "cn_limit_bands_v1"`）**：

| 板块 / 状态 | 生效日期条件 | `lim` |
|---|---|---|
| 主板非 ST（`60`/`000`/`001`/`002`/`003` 等沪深主板代码前缀，非 ST） | 全窗 | `0.10`（10%） |
| 创业板（`300`/`301`），含创业板 ST（跟板块幅度，不套 5%） | `< "2020-08-24"` | `0.10` |
| 创业板 | `>= "2020-08-24"` | `0.20` |
| 科创板（`688`），含科创板 ST | 全窗 | `0.20` |
| 主板 ST（`isST=1` 或当日上游 `isST` 标记） | `< "2026-07-06"` | `0.05` |
| 主板 ST | `>= "2026-07-06"` | `0.10` |

主板 ST `2026-07-06` 切点来自 #397 库内实测，**官方文号未核** → manifest 写 `limit_rule_official_doc_verified = false` 并披露（实施前 P0 核官方公告文号与原文 URL，核验通过后才可改 true）。ST 状态来源优先当日 PIT `isST` 输入快照值，缺失按输入规则 LOCF 并打标。

#### 5.4.2 开盘锁与交易边界表

LP 交易恒等式：`w_i − b_{leg,i} + s_{leg,i} = w_prev_drift_pool_i`（对池内个股；现金权重由预算行平衡），`b_{leg}, s_{leg} >= 0`，或直接对 `w` 变量施加等价上下界（实现用 `b_leg`/`s_leg` 显式变量时 LP 变量向量含 `w, b_leg, s_leg` 拼接，`linprog` 的 `bounds` 数组对应每段上下界设置）。**注意与约束 `w_target` 的关系**：`w` 变量段即为池内个股目标权重，交易恒等式保证 `w_i = w_prev_drift_i + b_leg_i − s_leg_i`，故通过 `b_leg`/`s_leg` 的上下界约束 `w` 的上下移动区间，二者严格一致：

| 情形 | 判定条件 | LP bounds / 处理 |
|---|---|---|
| 开盘双向锁（停牌/无成交） | 当日 `tradestatus=0` 或 `volume=0` 或 `open_raw` 缺失/非正 | `b_leg` 与 `s_leg` 上界均 `0`（`lb=0, ub=0`）→ `w = w_prev_drift`（不可买也不可卖） |
| 开盘禁买锁（开盘涨停） | 非停牌且 `open_raw >= limit_up_raw − 1e-9` | `b_leg` 上界 `0`（`w` 可低于 `w_prev_drift` 即可继续卖出）；**绝不设 `w=0` 强卖涨停持仓**，未持仓则自然 `w=0` |
| 开盘禁卖锁（开盘跌停） | 非停牌且 `open_raw <= limit_down_raw + 1e-9` | `s_leg` 上界 `0` → `w >= w_prev_drift`（可买不可卖） |
| 新买候选过滤 | §5.3.3 候选条件不满足（非 `U_t` 新买候选、退市整理期等） | 对未持仓或掉出可买池的新买变量禁买（`b_leg` 上界 0）；已有持仓仍保留在变量池决定可卖量 |
| 持仓中途 ST / 掉出 `U_t` | 已是当前持仓但不满足新买非 ST 条件 | **不强平、只禁买**（`b_leg` 上界 0），保留在 LP 变量池由 LP 决定可卖时的卖出量 |
| 退市整理期（新买禁） | 当日证券简称含「退」或 PIT staging 中当日已公开生效的退市整理期标志（**严格 PIT，禁止用事后 `delist_date` 提前倒推禁买**） | 禁新开仓：`b_leg` 上界 0。`delist_date` 本身取交易所摘牌生效日（baostock `outDate` 须经 staging 核验与摘牌日语义对齐后落 `delist_date`） |
| 退市整理期（持仓强制清出） | 上述退市整理期持仓，且处于可卖窗口（非停牌且 `open_raw > limit_down_raw + 1e-9`） | 强制清出硬上界 `w_i <= 0`（配合 `b_leg=0` 使 `w_i=0`）；不可卖日（跌停锁/停牌）`s_leg=0` 锁定，下一可卖日继续强制清出。该 `w_i<=0` 硬上界仅在 B_lex 失败回退步骤允许按 §5.6 转为 `forced_exit_deferred`（退为仅禁买），其余锁绝不放松 |

- `held_missing_alpha_policy`：池内持仓 `E(ε)` 为 NaN 时（如该股当期不在共同截面）：默认 `"zero_neutral_alpha"` 显式将目标 `E(ε)` 系数取 `0` 并计 `n_held_zero_alpha_imputed`（不是无名静默填值）；备选 `"lock_sell"`（缺失则 `s_leg` 上界 0 锁卖，与停牌锁叠加不冲突）与 `"force_sell"`（可卖时强制清出，硬上界按可卖窗口处理）仅作非默认对照参数。

### 5.5 `tradable_sim` 实际费率、滑点与精确股数/现金账本

| 项 | 冻结定义 |
|---|---|
| 综合扣费费率（按成交额） | `f_buy = commission_rate_buy`（默认 `0.0003`）；`f_sell(t) = commission_rate_sell + stamp_tax_sell(t)`（默认 `<2023-08-28` 为 `0.0013`，`>=2023-08-28` 为 `0.0008`）。只对实际成交腿成交额计费，未成交零费用；`min_commission` 5 元不建模（披露）。`report_sim` 绑定模式用 `c_buy = TC/3, c_sell = 2TC/3` 替代综合费率且滑点 `0` |
| 成交价（raw 空间与 qfq 折算） | `p_buy_raw = min(open_raw · (1 + s_buy), limit_up_raw)`、`p_sell_raw = max(open_raw · (1 − s_sell), limit_down_raw)`（限价封顶/封底，`s_buy = slippage_buy`、`s_sell = slippage_sell`）；折算 qfq 账本价 `p_exec_qfq = p_exec_raw · m_{i,t}`（`m_{i,t}` 为冻结输入快照内同股同日相对同一公共锚的固定复权乘数，与 `P_open_ref` 同一 qfq 尺度） |
| 成本敏感性网格 | 滑点四档 `[0, 0.0005, 0.001, 0.002]`（固定默认 `lambda_opt`）；`λ` 三档 `[0.002, 0.003, 0.005]`（固定默认滑点）。标准情景内对照臂 `comparison_arm=true` 且 `main_acceptance_passed=false` |

**精确固定点成交账本（单位：同一快照 qfq 尺度市值；滑点为 0 时与 #407 已验证闭合账本严格等价）**：
1. 成交前：`v_cur` 为变量池持仓在 `P_open_ref` 下的市值（向量，长度 `n_var`），`v_fixed_val` 为池外固定持仓开盘标记市值，`V_pre = cash_prev + v_fixed_val + sum(v_cur)`；LP 解得池内目标权重向量 `wv`（满足 `Σ wv = budget_rhs`），池内归一比例 `var_share = wv / sum(wv)`（`sum(wv) > 0`；若 `budget_rhs == 0` 即全部资产被池外锁定，则池内目标市值直接 0，不计算除零比值，走纯锁定分支）。
2. **不动点迭代求扣费与滑点后开盘标记净值 `V_post_open`**（初值 `V_post_open = V_pre`，最多 **20** 次）：
   - 每轮算目标市值向量 `v_des = max(0, V_post_open − v_fixed_val) · var_share`、`dv = v_des − v_cur`，`b_open = max(dv, 0)`、`s_open = max(−dv, 0)`。
   - 买入现金乘子 `k_buy_cash_i = (p_buy_i / P_open_ref_i) · (1 + f_buy)`、卖出回收乘子 `k_sell_cash_i = (p_sell_i / P_open_ref_i) · (1 − f_sell)`。
   - 现金支出 `B_cash = Σ b_open · k_buy_cash`、现金回收 `S_cash = Σ s_open · k_sell_cash`。
   - 更新 `V_post_open_new = V_pre − [(B_cash − sum(b_open)) + (sum(s_open) − S_cash)]`（即扣除买入滑点+费用与卖出滑点+费用造成的总市值拖累；`sum(b_open) − B_cash` 为负所以 `B_cash − sum(b_open)` 为买入额外现金负担，`sum(s_open) − S_cash` 为卖出少收负担，二者相加为正的总摩擦成本，符号核验单测必测）。
   - 终止条件：`|cash_new| < 1e-12`，其中 `cash_new = cash_prev + S_cash − B_cash`（注意当 `V_post_open` 收敛时 `V_post_open_new` 亦收敛，且由预算 `Σ v_des = V_post_open − v_fixed_val` 可得 `cash_new` 与残差自洽）；若 20 次未满足 `|cash_new| < 1e-12`（例如极端费用参数）记账本收敛失败、走 `solver_error_hold_prev`（不在非默认极端参数下强行发布假现金账）。
3. 收敛后最终 `v_des` 与 `dv` 用最终 `V_post_open` 重算一次并定账：`q_new_i = v_des_i / P_open_ref_i`（`q` 为同快照 qfq 尺度持仓数量），`cash = cash_new`（**不再对残差做非零手工抹零**；`<1e-12` 残差如实记录 `abs_cash_residual` 与实际迭代次数 `ledger_iterations`）。
4. 现金守恒与净值闭合断言：`|cash + Σ q_new · P_open_ref − V_post_open| < 1e-9`（浮点尘容差，账本自检记录精确值）。收盘后净值按固定快照 qfq 收盘标记价 `p_close_mark` 计算 `NAV_{p,t} = cash + Σ q · p_close_mark`（池外持仓亦计入 `Σ q·p_close_mark`；摘牌核销当日先执行核销再估值）。换手率定义：
   - 单次单边换手 `turnover_oneway = 0.5 · Σ_i |v_open_after_i − v_open_pre_i| / V_pre`（全持仓口径，池外未动持仓 `Δv = 0`；其中 `v_open_after_i = q_new_i · P_open_ref_i`，`v_open_pre_i` 为成交前同价标记市值）。
   - `turnover_twoleg_sum = Σ_i |Δv_open| / V_pre = 2 · turnover_oneway`（数值断言关系误差 `<1e-12`）。并列记录 `fee_frac_of_vpre = F_cash / V_pre` 与 `slippage_frac_of_vpre`（滑点拖累 / `V_pre`，`F_cash` 为纯佣金+印花税现金支出）。

### 5.6 无解与异常处理主策略（`B_lex`）与每日决策树

字段语义统一约定：
- `solver_status` **6 态枚举**：`optimal`、`optimal_relaxed`、`signal_unavailable_hold_prev`、`benchmark_unavailable_hold_prev`、`hard_infeasible_hold_prev`、`solver_error_hold_prev`。
- `skip_reason` **只在未发生新成交调仓（保持原仓）时非空**，4 个枚举值：`"signal_unavailable" | "benchmark_unavailable" | "lp_hard_infeasible" | "solver_error"`；`optimal` 与 `optimal_relaxed`（已成交）均为 `null`。对应关系严格为：`signal_unavailable_hold_prev ↔ "signal_unavailable"`、`benchmark_unavailable_hold_prev ↔ "benchmark_unavailable"`、`hard_infeasible_hold_prev ↔ "lp_hard_infeasible"`、`solver_error_hold_prev ↔ "solver_error"`。基础 LP 无解由独立布尔 `base_infeasible_flag` 与全局 `base_infeasible_count` 表达。
- 约束越界检查基准统一为 **LP 目标权重 `w_target`（全组合目标：变量池 `w` 加池外固定权重 `w_fixed` 后的全组合权重向量）**：`active_*` 偏离均按 `w_target` 相对 `b` 计算（扣费、滑点与收盘漂移后的实际持仓偏差另作诊断字段，不混作 LP 违约）。非放宽 `optimal` 期要求约束与 bounds 违约 `< 1e-9`；`optimal_relaxed` 单独报告实际带外松弛量，不计入「非放宽 0 违约」统计。

**每一交易日 `d` 决策顺序（严格执行）**：
1. **非调仓日**（相位 `(idx(d) − idx(rebalance_phase_anchor_date)) % holding_bars != 0`，或首个信号可预测调仓之前的预热日，或当日已有持仓但当日非目标评估调仓相位）：不跑 LP、股数与现金不动，按收盘标记价估值（**当日若有摘牌核销事件先执行核销入账再估值**，回收现金留账；预热期现金 `NAV` 记 1 基准或现金值，绩效分母从首个可执行调仓后起算）。
2. **调仓日先查信号**：`E(ε)` 因窗口 `warmup_incomplete` 或当期共同截面 `< min_cross_section_n` 而不可用时：不调 LP、零成交零费，`solver_status="signal_unavailable_hold_prev"`、`skip_reason="signal_unavailable"`。若当日基准同时 L4 不可用，另写诊断布尔 `benchmark_unavailable_flag=true`（不改变 `skip_reason` 主因优先级，信号优先）。
3. **信号可用再查基准 `b`**：若触发 L4 `benchmark_constraints_unavailable`：
   - `apply --mode signal`：**fail closed**，`exit 1`、`error_kind="benchmark_constraints_unavailable"`，不产出组合权重文件（只写 stdout 错误 JSON；staging 临时目录清理或标失败不写权重文件）。
   - 回测：不调 LP、保持原仓，`solver_status="benchmark_unavailable_hold_prev"`、`skip_reason="benchmark_unavailable"`，单列计数且整轮 `main_acceptance_passed=false`。
4. **建 LP 变量池与 bounds，解基础 LP**（`fallback_policy.mode="b_lex"` 时主路径硬约束：相位预算、`w>=0`、交易恒等式、不可成交 bounds、强制清出 `w_i<=0`、行业 38 行与风格 9 行原带）：
   - `status=0` 且解后硬约束/bounds 违约 `< 1e-9` → 执行固定点账本成交，`solver_status="optimal"`、`skip_reason=null`。
   - `status=0` 但解后核验违约 `>= 1e-9`，或 `status` 非 0/2（数值异常/无界等，如 status=1 迭代异常、status=3 无界、status=4 数值困难）→ **不手工改权重**，保持原仓漂移，`solver_status="solver_error_hold_prev"`、`skip_reason="solver_error"`，落 `linprog_status_code` 并告警。
5. **基础 LP `status=2`（infeasible）→ 按 `fallback_policy.mode` 处理**：
   - **主默认 `mode="b_lex"`**（`base_infeasible_flag=true`、`base_infeasible_count += 1`）：
     - **不可成交 bounds、`w>=0`、交易恒等式与预算 `Σw_var = budget_rhs` 永远保持硬约束，绝不放松交易锁**。只对 38 行行业带与 9 行风格带引入非负松弛变量 `s_ind^±_g, s_sty^±_m` 改写上下界 RHS（上界加 `s^+`、下界减 `s^-`）。
     - **Stage 1**：最小化归一化总松弛 `S = Σ_g (s_ind^+_g + s_ind^-_g)/0.01 + Σ_m (s_sty^+_m + s_sty^-_m)/0.1`（每 1pp 行业权重偏差与 1 个风格带宽单位等权，常数 `0.01` 与 `0.1` 固定写死），解得最优值 `S*`（`sum_norm_slack` 记录 `S*`）。
     - **Stage 2**：增加线性约束 `S <= S* · (1 + 1e-6) + 1e-7`（把 `S` 的线性表达式作为一行 `A_ub` 加入），最大化原目标 `w'E(ε) − λ_opt/2 · Σ(b+s)`（即最小化其相反数给 `linprog`）。
     - 若 Stage 1 或 Stage 2 不可行（`status=2`）且当前启用了强制清出硬上界 `w_i <= 0` → **移除该强制清出硬上界（退为仅禁买 `b_leg` 上界 0）**，置 `forced_exit_deferred = true`，完整重跑一次 Stage 1 + Stage 2（基础 `B_lex` 首次成功时 `forced_exit_deferred=false`）。
     - 最终成功（`status=0`）且解后硬约束/交易锁核验 `< 1e-9` → 执行固定点账本成交，`solver_status="optimal_relaxed"`、`skip_reason=null`。仍失败或核验不过 → 保持原仓零成交，`solver_status="hard_infeasible_hold_prev"`、`skip_reason="lp_hard_infeasible"` 并告警。
   - **对照 `mode="fixed_ladder_relax"`（对照臂 A）**：不解 `B_lex`，先把 `delta_style` 改为 `ladder_delta_style`（默认 `0.5`）重解基础 LP；若仍 `status=2` 再把 `delta_ind` 改为 `ladder_delta_ind`（默认 `0.15`）重解；仍无解保持原仓 `hard_infeasible_hold_prev`。阶梯放宽过程与最终带宽记入 `constraint_relaxations`（含 `fallback_kind="fixed_ladder_relax"` 说明），`solver_status` 成功成交记 `"optimal_relaxed"`（对照臂），`main_acceptance_passed` 恒 false（`comparison_arm=true`）。
   - **对照 `mode="hold_prev"`（对照臂 C）**：基础无解直接保持原仓，`solver_status="hard_infeasible_hold_prev"`、`skip_reason="lp_hard_infeasible"`（`base_infeasible_flag=true` 且计数），`comparison_arm=true`。
6. **每期 `constraint_relaxations` 披露**（数组/对象，未触发松弛时为 `null` 或空列表且 `base_infeasible_flag` 另列——本蓝本统一：每期一条记录写入 `rebalance_records.parquet` 的 `constraint_relaxations_json` 列，未触发为 `null`；触发时对象含全部下列字段）：
   - `base_infeasible_flag`（bool）、`sum_norm_slack`（Stage 1 `S*` 或对照臂等效归一量；非 B_lex 对照可 null 并记 ladder 参数）、`active_ind_abs_dev_max = max_g |w_ind,g − b_ind,g|`（38 经济行业上的最大绝对偏离，小数权重）、`active_ind_band_excess_max = max_g max(0, |w_ind,g − b_ind,g| − δ_ind · b_ind,g)`（超出原行业带的绝对量，小数权重，0.10 阈值即超 10 个百分点）、`active_style_dev_max = max_m |X_style,m'(w − b)|`（总风格偏离绝对值）、`active_style_band_excess_max = max_m max(0, |X_style,m'(w−b)| − δ_style)`（超原风格带的量）、越界行业代码列表 `relaxed_industries`（实际偏离超原带的行业码数组）、越界风格代码列表 `relaxed_styles`（偏离超原带的风格列名数组）、`forced_exit_deferred`（bool）。其中 `w` 在公式中均指全组合目标权重 `w_target`（含池外固定权重）。

**换手与被迫持有分离指标（汇总必出）**：
- 总换手：年化主键 `mean(turnover_oneway) × 126`（按调仓频率 2 日一次年化约 126 次的口径：**明确分母**：`mean(turnover_oneway)` 是对**全部调仓信号日（相位日）**求均值（非成交日为 0 计入均值）×126 作为全期摊薄年化主键？#408 原文同时写「汇总必出总换手（主键 `mean(turnover_oneway)×126` 年化与单次均值；并列 `mean(turnover_twoleg_sum)×126`）」与「`active_turnover_oneway_mean`（仅正常成交日计算）及 `turnover_oneway_ann_over_all_days`（全期摊薄口径）」——为消除 `mean` 分母歧义，本蓝本固定：**`mean(turnover_oneway)` 主键分母 = 窗口内全部计划调仓日数 `n_rebalance_days_total`**（含未成交保持原仓日，未成交 `turnover=0`），此时 `mean(turnover_oneway)×126` 与 `turnover_oneway_ann_over_all_days = sum(turnover_oneway) / n_evaluation_days × 252`（按全部自然交易日摊薄年化）并存：前者按调仓网格频率年化、后者按全部交易日摊薄年化，二者同时输出并在报告表头注明各自分母；单次正常成交均值另由 `active_turnover_oneway_mean` 承担。分年度表同理给出。）
- `active_turnover_oneway_mean`（仅正常成交调仓日 `optimal`/`optimal_relaxed` 的单次平均单边换手）、`turnover_oneway_ann_over_all_days`（全期交易日摊薄年化）、`turnover_twoleg_sum` 均值与年化并列。
- `forced_hold_days`（各 `skip_reason` 分别计数 + 合计）与 `forced_hold_ratio = forced_hold_days / n_rebalance_days_total`。

### 5.7 信号模式产物契约（衔接 `apply --mode signal`）

| 场景 | `weight_stage` | 规则 |
|---|---|---|
| `apply --mode signal` 默认（收盘后运行） | `"planned_at_signal_close"` | `t` 收盘运行（遵守 §1.2 目标日已收盘规则），LP bounds 只用 `t` 收盘已知锁：停牌禁买卖、非候选/持仓 ST 禁买、退市整理期禁买与按已知收盘标记判断的可卖强制清出（开盘涨跌停未知故开盘价格锁不施加），写 **`open_locks_unresolved = true`**。同时输出三层产物中的 **`ranked_candidates`**（按 `E(ε)` 降序、并列按 `stock_code` 升序决胜的完整候选名单，含顺序位次与参考打分）。操作手册规定：实盘次日开盘遇买单标的涨停/停牌买不进时，该笔不成交，资金按 `ranked_candidates` 顺序顺延递补或留现金（属人工执行层行为，**不伪造回测净值**） |
| `apply --mode signal --as-of-open` | `"executable_at_open"` | 需显式同时传 `--open-input-snapshot <path>`（开盘竞价后冻结输入快照引用，含当日开盘价/open_raw、开盘掩码及文件 SHA；禁止隐式拉最新、禁止上游抓取；缺 `--open-input-snapshot` 报 `exit 2`），bounds 与回测 `tradable_sim` **完全一致** |
| 回测 `tradable_sim` | `"executable_at_open"` | 用 `t` 收盘 `E(ε)` 与 `t+1` 开盘实际可成交掩码建 bounds（注意下条时点对齐：在 `t+1` 开盘执行 `t` 信号时，信号日的下一交易日 `d_exec = t+1` 的开盘掩码用于该笔调仓的成交与 LP 权重求解；`weight_stage` 标 `"executable_at_open"`） |
| 回测 `report_sim` | `"executable_at_open"` | 同上，但附 `report_sim_idealized_exclusion = true` 与固定乐观偏差页脚 |

`weight_stage` 必须在 `summary.json`、运行/快照清单和 `report.md` 头部一致标注（Schema/加载器交叉核对相等）。产物中 `weight` 对应的是**该调仓信号对应成交日的目标权重**；对于 `--mode signal` 默认收盘预案，`weight` 标注为信号日 `t` 的预案目标（次日 `t+1` open 执行）。

**`report_sim` 参照语义（沿用 #407 与 #408）**：在成交日 `t+1` 开盘把开盘停牌/涨停/跌停股从 LP 变量池剔除重解，其中不可交易的旧持仓视同理想化按开盘价出清重配（计 `n_idealized_sold_holdings`），并在报告固定披露其乐观偏差与 2015 危机期池子萎缩（原型最小 12 只）局限。`report_sim` 绑定 `TC` 情景按 `cost_binding_mode="bound_tc"` 计费（`λ_opt=TC`、`c_buy=TC/3`、`c_sell=2TC/3`、滑点 0），非绑定 `report_sim`（若用户显式设）允许 decoupled? 前面 5.3.2 已规定 `report_sim` 固定 `bound_tc` 以对应 #408 `cost_binding_mode` 表（`tradable_sim: decoupled; report_sim 表 13 对拍为 bound_tc`）。为消除 `report_sim` 非绑定歧义：**v1 规定 `simulation_mode_primary="report_sim"` 时 `cost_binding_mode` 恒为 `"bound_tc"`**（Schema/加载器交叉规则已在 `validate_strategy_params` 实现），`report_sim` 只用于报告表 11/13 方法对拍，永远 `comparison_arm=true`、`main_acceptance_passed=false`。

### 5.8 绩效、容量、17 情景矩阵与验收门禁

#### 5.8.1 绩效与容量公式

| 项 | 冻结定义 |
|---|---|
| 组合与基准日收益 | 组合每日收盘净值 `NAV_{p,t}`（固定快照 qfq 尺度，`cash + Σ q · p_close_mark`），日收益 `r_{p,t} = NAV_{p,t}/NAV_{p,t−1} − 1`（评估起点前一日记 `NAV_{p,start_base}`，序列含起点基期行 `NAV=初始净值` 或 `R_0=1` 基期行）；基准 `r_{b,t} = C_{905,t}/C_{905,t−1} − 1` 取 `index_daily` `000905` 点位（不扣交易费，披露其为价格指数非全收益指数、分红差异），`NAV_b` 为其累计净值（起点归一 1.0） |
| 主动收益与主绩效键 | `a_t = r_{p,t} − r_{b,t}`（对评估窗口内 `N` 个日收益计算）。`annual_excess_arithmetic = mean(a) · 252`（**主键**）、`tracking_error_ann = std(a, ddof=1) · √252`、`IR = mean(a) / (std(a, ddof=1) · √252)`（`std=0` 时输出 `null`；非退化时满足恒等式 `IR == annual_excess_arithmetic / tracking_error_ann`，误差 `<1e-12` 作为自检断言）。并列输出几何年化超额 `annual_excess_geometric = (NAV_{p,end}/NAV_{b,end})^(252/N) − 1`（`N` 为评估窗口内日收益个数）与组合自身年化收益、组合自身最大回撤 |
| 超额最大回撤（主键） | 相对净值 `R_t = NAV_{p,t}/NAV_{b,t}`（评估起点 `R_0 = 1` 计入历史峰值）的最大回撤 `max_t (1 − R_t / max_{s<=t} R_s)`，并列起止日期（峰顶日、谷底日、修复日或 `null`——未修复时修复日为 `null`） |
| 分年报告 | 每个自然年必出：年化超额（算术/几何）、IR、TE、超额最大回撤、平均持仓数（及持仓数 p10–p90：`position_count_p10`, `position_count_median`/`mean_position_count`, `position_count_p90`）、单边年化换手、正常成交调仓占比与各类保持原仓次数（各 `solver_status` 计数） |
| 基准跟踪诊断 | 每期/汇总输出漂移 `b` 组合日收益 vs `000905` 指数日收益的日均跟踪差、年化跟踪差（×252）、跟踪差标准差年化 TE（√252）、最大单日绝对偏离，及 `benchmark_weight_mode` 四级占比（`index_weight_drift`/`stale_anchor_drift`/`constituent_proxy_weight`/`benchmark_constraints_unavailable`） |
| 容量估算（标准输出，只诊断不进 LP） | 每次调仓对目标全组合权重 `w_target_full_i > 0` 的股票：`cap_i = (capacity_participation_rate × amount_{i,t} × 10^4 元/万元) / w_target_full_i`，其中 **`capacity_participation_rate = 0.10`**，`amount_{i,t}` 为信号日 `t` 成交额（**万元**，收盘已知无前视）。组合容量上限 `capacity_portfolio = np.quantile(cap, 0.05, method="linear")`（升序 **5% 分位**，即报告「倒序排列 95% 分位」位置：约 95% 个股自身上限不低于该规模）。并列输出 `min / p25 / median / p95`、时序均值与 p10/p50、`capacity_n_holdings`（持仓约 39 只时分位落在第 2–3 小值附近的序统计敏感性披露）及 `capacity_ex_post_t1_amount`（用 `t+1` 成交额的 ex-post 研究对照，显式标事后 `is_ex_post=true`）。`amount=0` 股票 `cap_i=0` 自然落入低分位（如实保留不剔） |

#### 5.8.2 正式验收窗口与标准回测默认情景矩阵（17 情景）

- **正式验收窗口**：`dev_repro`（`2012-01-04`–`2017-04-28`，内附报告表 11/13 参考值对拍：表 11 报告值超额 `50.20%`、波动/回撤参考 `10.73%`、IR `4.67` 作并排参考，标明本地参数不同与不复刻声明）+ `selection`（`2017-05-02`–`2021-12-31`，预注册 `λ_opt ∈ {0.002, 0.003, 0.005}` 稳健参照，**不在 selection 重挑新 λ**）。`holdout`（`>= 2022-01-04`）严格封存共用账本（§4.13）。
- **标准回测默认情景矩阵（一次运行生成同 Run 组汇总或 17 个明确子情景写入同一 `scenario_matrix_summary.json`）**：
  - **`tradable_sim` 9 个**：
    1. **主默认臂**（`comparison_arm = false`，唯一可 `main_acceptance_passed=true` 的候选；其余条件仍须满足 §5.8.3 七条）。
    2–3. 额外 `lambda_opt ∈ {0.002, 0.005}`（`comparison_arm_kind = "lambda_opt_grid"`）。
    4–6. 额外滑点（`slippage_buy = slippage_sell ∈ {0, 0.0005, 0.002}`，`comparison_arm_kind = "slippage_grid"`；默认 0.001 由主臂覆盖）。
    7. 严格带对照 `(delta_ind = 0.0, delta_style = 0.0)`（标签 `report_literal_strict`，`comparison_arm_kind = "report_literal_strict"`）。
    8. A 固定阶梯放宽对照（`fallback_policy.mode = "fixed_ladder_relax"`，先 `delta_style → 0.5` 再 `delta_ind → 0.15`，记录 `constraint_relaxations`，`comparison_arm_kind = "fixed_ladder_relax_A"`）。
    9. C 保持原仓对照（`fallback_policy.mode = "hold_prev"`，无解即 `hold_prev` 不放宽，`comparison_arm_kind = "hold_prev_C"`）。
    ②–⑨ 全部标 `comparison_arm = true` 与具体 `comparison_arm_kind`（字符串常量固定为上述 8 类命名：`lambda_opt_grid`、`slippage_grid`、`report_literal_strict`、`fixed_ladder_relax_A`、`hold_prev_C`）。
  - **`report_sim` 绑定 8 个**：`TC ∈ report_tc_grid`（默认 `[0.003..0.010]` 8 档，`λ_opt = TC, c_buy = TC/3, c_sell = 2TC/3`、滑点 0、`cost_binding_mode = "bound_tc"`），`TC = 0.003` 兼作报告表 11 基准参照；全部 `comparison_arm = true`、`comparison_arm_kind = "report_sim_tc_binding"`，`main_acceptance_passed = false`。
  - 每个情景独立 Run Manifest / 子目录或同组内独立 scenario 子目录与 `receipt` 哈希（推荐：一次 CLI 调起 `--scenario-matrix default17` 作为一个总 Run 下的 17 个独立 scenario 子目录 `applications/<group_run_id>/scenarios/<scenario_id>/`，每个子目录含自己的 Run Manifest/参数哈希、完整 Parquet 明细、`recompute_check` 与 `main_acceptance_passed`，总目录另有 `scenario_matrix_summary.json` 汇总对比；同时支持单次 `apply --mode backtest` 默认只跑主默认臂（`--scenario-matrix` 显式指定 `default17` 才一次跑 17 情景），避免用户日常单次 `apply` 意外跑 17 倍耗时。**定稿 CLI 默认**：`apply --mode backtest` 默认跑当前解析参数对应的单情景（主默认配置下即主默认臂）；显式传 `--scenario-matrix default17` 才一次运行 17 情景并产汇总。二者契约字段一致。

#### 5.8.3 `recompute_check`（完整性门禁）与 `main_acceptance_passed`（资格旗标）

**`recompute_check`（回测/应用产物）四条全部满足才 `passed=true`**：
1. 从落盘 Parquet（日度净值、逐日持仓/成交明细）用**独立代码路径**重算年化超额、IR、TE、最大回撤、换手，最大误差 `< 1e-10`（落 `max_abs_diff` 各值字段，与研究报告 `tolerance: 1e-10` 对应）。
2. 抽样 **`>= 3` 个调仓日**（且若全期发生过松弛 `optimal_relaxed` 或强制清出/锁仓，样本**至少各覆盖 1 次**该类事件；若全期某类事件一次都没发生则抽样说明该类不存在）用独立 `Decimal`/`Fraction` 账本核对股数、现金、费用、滑点闭合，残差 **`< 1e-8` 元**（记录抽样日期清单与各日残差）。
3. 全期非放宽 `optimal` 期 `w_target` 行业/风格带与 bounds 违约 **`< 1e-9`**。
4. 各子情景/产物 `manifest.json`（快照/产物清单）文件 SHA256 与 Run Manifest / receipt 登记一致（运行启动 Run Manifest 不变，产物清单哈希核对引用路径一致）。

- `passed=false` → **不原子 rename 发布**，CLI `exit 1`、`error_kind="recompute_check_failed"`（即使没传 `--require-main-acceptance`）。成功发布的 `summary.json`/`manifest.json`/`report.md` 记录 `recompute_check` 完整结果块。

**`main_acceptance_passed` 七条（全部同时满足才为 `true`，任一不满足写入 `acceptance_block_reasons[]` 字符串数组，元素为稳定 snake_case 原因码）**：
1. `recompute_check.passed == true`（否则原因码 `"recompute_check_failed"`；且失败本来就不发布）。
2. `simulation_mode == "tradable_sim"`（对应参数 `simulation_mode_primary`；否则 `"simulation_mode_not_tradable_sim"`）。
3. `universe_includes_delisted == true`（实际输入面板含退市股实测）且含退市 raw/`isST`/`preclose` 输入校验通过（且 `limit_detection_mode == "exact_raw_limit_price"`，无降级近似）；不满足写对应原因码（如 `"universe_missing_delisted_inputs"`、`"limit_detection_degraded"`）。
4. `benchmark_weight_mode` 全程为 L1/L2/L3（即取值属于 `index_weight_drift`/`stale_anchor_drift`/`constituent_proxy_weight`）且 `benchmark_unavailable_hold_prev` 次数 `== 0`（允许 L2/L3 参与主验收但披露占比与跟踪诊断；若用户要求纯 L1 可作附加诊断，不在 #408 七条外加硬条件）。
5. Factor Set Manifest `approval.status == "approved_default"` 且运行时复核 `external_input_status == "ready"`（`report191` 全集或经用户显式批准的全门禁默认集——#408 第 ⑤ 条括号写「`report191` 全集、A30 就绪门禁」：首版主验收固定要求 `factor_set_id == "report191"` 且全集 `factor_ids=191`，候选集即使在用户另行批准切默认后若用于回测也须满足其 `approved_default` 审批与 `external_input_status` ready；本蓝本按 #405/#456「`report191` 保持默认、切默认需另行拍板」兼容规则写：**须 `approval.status=="approved_default"` 且 `external_input_status` 实时复核 `"ready"`，且若是 `report191` 必须满足全集与 A30 门禁；任何候选集未获默认指针批准则第 ⑤ 条不过**）。
6. `non_default_strategy_params == false` **且** `comparison_arm == false`。
7. 若窗口触及 `holdout`（`>= 2022-01-04`）：本次运行是持合法 `unseal_id` 且 `factor_set_manifest_hash`/`research_config_hash` 与 `unseal_granted` 完全一致的**唯一一次**授权验收（或事后严格按 §4.13 规则 3 原封引用账本登记产物且零重算），且 `holdout_state` 不为 `"broken"`（重算重跑一律不许标 true）。非 Holdout 窗口（`dev_repro`/`selection`）第 ⑦ 条自动满足但仍校验账本未发生导致域 `broken` 的冲突。

**`severe_warnings[]`（非空时报告首页红框并置 `forced_hold_ratio` 与主动换手于首屏，但不单独把 `main_acceptance_passed` 判 false）**：
1. 非预热段 `signal_available_ratio < 0.95`（`signal_available_ratio` 分母为非预热期计划调仓信号日数，分子为未发生 `signal_unavailable_hold_prev` 的调仓日数）或单段连续 `signal_unavailable_hold_prev > 20` 个交易日（自然连续交易日序列中的连续保持原仓长度；warning 码 `"signal_available_ratio_low"` / `"signal_unavailable_streak_gt_20"`）。
2. `optimal_relaxed` 期占全部调仓日比例 `> 0.10`（分母 `n_rebalance_days_total`；warning 码 `"optimal_relaxed_ratio_gt_0_10"`）。
3. 任一调仓期实际行业偏离超出原带绝对量 `active_ind_band_excess_max > 0.10`（超原带宽后再超 10pp）或 `active_style_band_excess_max > 0.20`（即总风格暴露偏离 `> δ_style + 0.20 = 0.30`；warning 码 `"industry_band_excess_gt_0_10"` / `"style_band_excess_gt_0_20"`）。

**退出码与 CLI 开关一致性**：
- 普通运行 `main_acceptance_passed=false` 属预期对照结果 → 工件正常原子发布、`exit 0` 并列 `acceptance_block_reasons`。
- `--require-main-acceptance`（bool flag，默认 `false`）：传入时若 `main_acceptance_passed=false` 则 `exit 1`、`error_kind="main_acceptance_not_met"`（产物已过 `recompute_check` 可保留发布供审计，stdout 返回错误对象并附 `artifact_dir`/`run_id`；正式验收 runbook 只把 `exit 0` 视为通过）。正式验收 runbook 强制带 `--require-main-acceptance`。
- `recompute_check` 失败**恒** `exit 1`（`recompute_check_failed`，不发布）即使未传该开关。
- 业绩及格线不硬编码：年化超额、IR、回撤、换手、持仓数偏离 52 只均不设硬及格线（守不承诺复刻 50.2% 与反过拟合）。

#### 5.8.4 应用产物目录内部文件与三层产物列契约

`applications/<run_id>/`（17 情景组为 `applications/<group_run_id>/` 下各 scenario 子目录，每个子目录同构）：
- `summary.json`（机器可读主摘要：`schema_version = "factor_application_summary/v1"`、`run_id`、`command_mode`（`signal`/`backtest`）、`weight_stage`、`solver_params` 快照哈希引用、`factor_set_manifest_hash`、实际 `input_data_version`、`materialization_key`/`factor_snapshot_id`、`style_snapshot_sha256_used`、`strategy_params_hash`、`non_default_strategy_params`、`comparison_arm`、`comparison_arm_kind`、`simulation_mode`、`target_date`/`window_start`/`window_end`、`holdout` 块（同 §4.13.4 结构）、`signal_diagnostics`（`warmup_status` 汇总、`first_predictable_trade_date`、`signal_available_ratio` 等）、`performance`（§5.8.1 全指标或 signal 为 null 注明）、`turnover` 指标组、`forced_hold` 统计、`solver_status_counts`、`skip_reason_counts`、`base_infeasible_count`、`constraint_relaxations_summary`、`benchmark_diagnostics`（跟踪差与四级占比）、`capacity` 块、`delisted_writeoff_summary`（事件数与合计损失/回收额及 `delisted_residual_recovery_rate`）、`severe_warnings`、`main_acceptance_passed`、`acceptance_block_reasons`、`recompute_check`、`files`（相对路径+行数+SHA256））。
- `report.md`（人类可读报告：头部非默认/非验收红标条件展示、Holdout 状态与警示、信号可用率与被迫持有占比、主绩效与对照差异、`severe_warnings` 红框、退市/非 PIT/印花税与限价未核文号声明、三层产物说明、「非投资建议」）。
- Parquet 明细文件与三层产物 Schema：

| 文件 | 对应产物/用途 | 主键与必需列（全列 `float64` 比率/价格、`string` 代码、`date32` 日期、`int64` 计数） |
|---|---|---|
| `alpha_scores.parquet` | 第一层「阿尔法打分」 | 主键 `(signal_date, stock_code)`；列 `signal_date`、`execution_date`（预定成交交易日，`signal` 收盘预案为下一交易日 `t+1`，无下一交易日信息时 null）、`stock_code`、`alpha_score`（`E(ε)_i`，NaN 股票不进该表或保留 NaN 列并 `is_in_joint_cross_section` 标记——**定稿**：保留全部候选池 `U_t` 可评估股票行，不在共同截面的 `alpha_score=null` 且 `is_in_joint_cross_section=false`，显式可见缺失）、`is_in_joint_cross_section: bool`、`factor_set_manifest_hash` |
| `ranked_candidates.parquet` | 第二层「排序候选名单」 | 主键 `(signal_date, rank)`；由 `alpha_scores` 中 `is_in_joint_cross_section=true` 且 `alpha_score` 非 null 的股票按 `alpha_score` **降序**、并列按 `stock_code` **升序** 确定性排序生成；列 `signal_date`、`rank: int32`（从 1 连续整数无跳号）、`stock_code`、`alpha_score`、`is_st: bool`、`in_delist_period: bool`、`unknown_industry_flag: bool`（诊断），附 `weight_stage` 在文件 metadata/summary |
| `target_weights.parquet` | 第三层「目标权重」 | 主键 `(signal_date, stock_code)`（或 `rebalance_date` 回测用信号对应执行期——统一以 `signal_date` 标识产生该权重的信号日，并含 `effective_trade_date` 目标生效成交日）：`signal_date`、`effective_trade_date`、`stock_code`、`w_target_full`（含池外固定持仓合并后的全组合目标权重，`w_fixed` 部分也写入使全表 `sum(w_target_full) ≈ 1` 现金残差披露）、`w_lp_var`、`w_prev_drift`、`b_leg_weight`/`s_leg_weight`（计划买卖腿）、`is_held_prev`、`is_new_candidate`、`solver_status`、`skip_reason`（可空）、`base_infeasible_flag`、`weight_stage`、`open_locks_unresolved`（bool） |
| `rebalance_orders.parquet`（回测）/ `rebalance_plan.parquet`（信号） | 「调仓清单」 | 信号模式统一文件名 `rebalance_plan.parquet`（计划调仓方向与建议权重变化，**不冒充已成交**），回测模式 `rebalance_orders.parquet` 存实际成交明细：`signal_date`、`trade_date`（成交日）、`stock_code`、`side`（`buy`/`sell`，未成交不入）、`planned_weight_change`、`executed_weight_change`、`quantity_shares_equiv`（qfq 尺度数量或股数说明：`q` 为 qfq 尺度数量时列名用 `qty_qfq_units` 并在文档注明其非交易所股数，`notional_qfq` 为成交金额——**防误导：单位与现金账本一致用 `notional_amount_yuan`（由 qfq 尺度市值映射回元口径或声明为固定快照尺度金额单位；由于固定快照 qfq 尺度与真实人民币在除权日按 m_t 缩放，最干净做法是账本内部统一以「元/股」真实经济金额计算现金与股数，LP 权重无量纲不变！**） |

> **账本单位硬化（重要防坑）**：#408 写「单位 qfq 尺度市值、`q` 为 qfq 尺度持仓数量」。在固定快照尺度下 `m_{i,t}` 随时间变（除权日 `m` 跳变）会导致若直接用固定锚 qfq 价 `P` 与「qfq 股数 q」而不做送股股数调整产生假收益！#408 的 qfq 记账能自洽的前提是：固定公共锚下 qfq 价格本身在除权日连续（`close_qfq` 已含复权因子调整，跨除权日比值即真实总回报或价格回报口径——`close_qfq/preclose_qfq−1` 连续），持有固定 qfq 单位 `q` 跨除权日 `q*close_qfq` 不变除权缺口（qfq 价格比值连续保证 `NAV` 不产生除权假跌）。因此「固定 qfq 尺度数量 `q`」在**跨期持有估值**时是自洽的（除权日 `close_qfq` 连续）。但 `p_exec_qfq = p_exec_raw * m_{i,t}` 与 `P_open_ref` 若同用相对固定公共锚 `T_a` 的 `m_common`，则所有价格与 `q` 都统一在同一固定尺度上，跨期闭合成立。为避免把 `q` 误读成真实交易所股数，所有 Parquet 数量列命名 **`qty_qfq_units`**、成交金额列命名 **`turnover_value_qfq_scale`** 并在文档写清「与快照固定公共锚 qfq 尺度一致的记账单位，跨期收益与净值连续；不等于券商账户股数」。`rebalance_plan.parquet` 与 `rebalance_orders.parquet` 据此给出无歧义列名。
- 回测明细文件另含：`daily_nav.parquet`（主键 `(trade_date)`：日期、`nav_portfolio`、`nav_benchmark_000905`、`nav_relative`、`daily_return_portfolio`、`daily_return_benchmark`、`active_return`、现金占比、持仓数、`is_rebalance_day`、`solver_status`/`skip_reason`）、`positions_daily.parquet`（主键 `(trade_date, stock_code)`：日末持仓 `qty_qfq_units`、收盘标记价、`market_value`、`weight`、`is_st`、`is_suspended`、`delisted_flag`）、`trades_daily.parquet`（主键 `(trade_date, signal_date, stock_code, side)`：成交腿明细、`price_open_ref`、`price_exec`、`notional`、`commission`、`stamp_tax`、`slippage_cost`、`fee_total`）、`rebalance_events.parquet`（每次调仓一条：`signal_date`、`trade_date`、`solver_status`、`skip_reason`、`linprog_status_code`、`base_infeasible_flag`、`base_infeasible_stage`、边界核验最大违约、`ledger_iterations`、`abs_cash_residual`、`turnover_oneway`、`turnover_twoleg_sum`、`fee_frac_of_vpre`、`slippage_frac_of_vpre`、`n_held_zero_alpha_imputed`、`n_idealized_sold_holdings`、`n_fixed_outside_lp_holdings`、`w_fixed_sum`、`constraint_relaxations_json` 可空、`benchmark_weight_mode`）、`delisted_writeoff_events.parquet`（每次核销一条：`stock_code`、`delist_date`、`event_date`（首个 `d >= delist_date` 交易日）、`qty_before`、`v_last`（最后交易日收盘市值）、`recovery_rate`、`cash_recovered`、`delisted_writeoff_loss`）。

**摘牌残余核销精确规则（#408）**：首个满足 `d >= delist_date` 的交易日估值时，若仍持有该票（`q_i > 0`）：将持仓 `q_i` 清 0，回收现金 `C_rec = r_recovery × V_last`（`r_recovery = delisted_residual_recovery_rate`，默认 0；`V_last` 为该票最后交易日收盘市值，按同快照尺度估值）计入 `cash`（默认 0 即纯核销不产生现金）。`delisted_writeoff_loss = V_last − C_rec` 与事件明细单列落盘；默认 0 下无现金流入、剩余持仓不动，剩余权重自然按新净值归一（全组合 `cash + Σ q·p_close` 闭合，`Σ w_i + w_cash = 1`）。若配置非 0 回收率，现金留至下一正常调仓日由 LP 满仓预算自然投入，**不在非调仓日造合成再投资交易**。同时并列输出一条「不核销（按最后收盘价留存冻结残值）」敏感性对照净值 `nav_portfolio_no_writeoff_sensitivity`（在 `daily_nav.parquet` 增加该列并在 `summary.json.performance` 并列其超额指标块 `no_writeoff_sensitivity`），并披露换股吸收合并对价未单独建模、0 残值属保守兜底；非默认回收率须在报告头部大字披露。

**长期停牌估值**：停牌日收益 `r = 0`（估值标记价 `p_close_mark` 沿用最近收盘标记价），仅用于持仓估值连续性，**绝不进因子截面或 `RANK` 分母**（与 #400 因子停牌不 LOCF 规则分开）。报告披露停牌锁定资产权重峰值 `suspended_locked_weight_peak` 与估值平滑对波动/回撤的影响。

**信号产物当日无法调仓的边界**：`apply --mode signal` 若信号可用但基础 LP 无解→按 `B_lex` 尝试，若最终 `hard_infeasible_hold_prev`（需已有持仓输入；若收盘 signal 未提供当前持仓则无法定义「保持原仓」）——**信号模式持仓输入规则**：`apply --mode signal` 必须显式提供当前持仓与现金快照（`--portfolio-state <path>`，JSON 含 `as_of_trade_date`（须等于信号日 `t` 或明确持仓所属日）、`cash`（同尺度）、`holdings: [{stock_code, qty_qfq_units}]`，或为空持仓 `qty=0` 的全现金初始组合声明）；若用户未传 `--portfolio-state`，默认按**全现金初始组合**（`holdings={}`、`cash=1` 归一初始资金）求解并把 `initial_cash_portfolio_assumed=true` 写入 summary 与头部（明确披露非真实账户持仓）。LP `hard_infeasible_hold_prev` 时：若有原持仓（或假设初始现金组合），`target_weights` 输出当前漂移权重（保持原仓），`skip_reason` 非空，`weight` 文件仍产（它是目标保持方案）并在头部注明未发生新调仓；只有 L4 基准不可用（signal）按 §5.6 不产组合权重文件（`exit 1`）。
