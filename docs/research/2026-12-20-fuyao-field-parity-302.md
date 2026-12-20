# 字段级对拍（#302）：`meta/tickers/list` 集合差、`financials/indicators` ↔ sections、指数 5 年窗口

- **日期**：2026-12-20（上游 3 次请求 10:27:06 / 10:27:13 / 10:27:17 CST；库内只读盘点同一会话）。
- **票**：#302（Spec #300「未验证项 V4/V5/V7」的字段级对拍票；拍板后成为 #311/#312 的门禁）。
- **分支**：`research/302-fuyao-field-parity`（调研分支，不开 PR、不合并）。
- **结论定位**：本文只报事实 + 判断「换主源 / 换标 / 灾备是否成立」，不做「哪个源更对」的裁决（#302 Q2 已拍板）；
  三个 Universe（清单 5,583 / `sw_industry_class` 5,934 distinct 股 / `stock_daily_qfq` 5,226 股）本就不一致，
  换清单源**不会**自动统一它们。
- **纪律**：只读。零写入、零 `collection_log`、不换源、不改代码/适配器/契约；**上游 3 次请求**（票面预算 ≤8）、
  全部串行、单次响应完成后 ≥2.0s 再发下一次；凭据仅以环境变量名 `HITHINK_FINANCE_API_KEY` 引用，值未入本文件、
  日志或提交；原始响应只留在会话临时目录（`probes/302/raw/`），不进仓库。

## 0. 三条判断（结论先行）

| 对拍项 | 判断 | 一句话依据 |
| --- | --- | --- |
| 1 `meta/tickers/list` vs `stock_list`（D2 / #311） | **换主源成立**（字段面严格更全 + 集合差已量化） | 同花顺 5,587（**1 请求取尽**）vs 库内 5,583：交集 5,580，同花顺独有 7、库内独有 3；`exchange` 枚举无空值且前缀↔交易所 100% 一致、`list_date` 可空率 0.07%。**但 `name` 是展示名（含 XD/-U/截断）**，`end_date/last_trade_date` 对 A 股 100% 空值 → 见 §1.5 的两处实施约束 |
| 2 `financials/indicators` ↔ 现 sections（D3 / #312） | **换标成立**（静态契约层面；0 次上游请求） | 24 个 `index_id` 分 5 能力块，与现 sections **块级可映射**；三类报表字段面严格超出 baostock `profit`/`growth`（资产负债表 7 字段、现金流量表 6 字段现链**完全无对应**）。**缺口**：新浪摘要 80 指标全表未入库，逐 `index_id` 的 sina 侧覆盖率**仍未验证**（fixture 只截了 8 指标），留给 #312 实施时 1 次真实响应对齐；估值日序列 fuyao 无 → 仍留百度（与 D3 一致） |
| 3 指数 5 年滚动下界（B / #314） | **灾备成立，但必须做显式窗口判定** | 越界返回 `code=1003`（`data=null`）+ `message="Parameter value out of range: start (recent five years only)"` → **不是静默截断**，适配层必须先判窗口；窗口内与库内腾讯行 OHLC **0 差异**（000300 六个交易日），`volume` 差 ≤500 股，`turnover`(元)÷1e4 ≈ `amount`(万元) |

---

## 1. `meta/tickers/list`（asset_type=a-share）vs 库内 `stock_list`

### 1.1 请求条件

| 项 | 值 |
| --- | --- |
| 端点 | `GET https://fuyao.aicubes.cn/api/meta/tickers/list` |
| 参数 | `asset_type=a-share&limit=10000&offset=0` |
| 次数 | **1**（返回 `item.length=5587 < limit=10000` → 按官方文档「循环到 `item.length < limit`」规则**已取尽**，**没有发第 2 页请求**） |
| 时刻 | 2026-12-20T10:27:06+08:00（02:27:06Z）；耗时 5.436s |
| 响应 | HTTP 200，`code=0`，`message=success`，`request_id=3ce68930eac244888acb80ccac85a0b9` |
| `data.timestamp` | 1797732000 ≈ **2026-12-20 10:00:20 CST**（代码表快照的上游加载时刻） |
| 库内基准 | `qstock_prod` 只读会话（`SET default_transaction_read_only = on`，仅 `SELECT`），`stock_list` 全表 5,583 行 |

### 1.2 结果表（总量与差集）

| 指标 | 数值 |
| --- | --- |
| 同花顺 `item` 条数 | **5,587**（无重复，distinct `ticker` 5,587） |
| 库内 `stock_list` 行数 | **5,583**（`baostock` 5,224 + `akshare` 359） |
| 交集（`thscode`→6 位 `ticker` 映射后与 `stock_code` 精确相等） | **5,580** |
| 仅同花顺 | **7** |
| 仅库内 | **3** |
| 名称不一致（交集内） | 77 / 5,580（见 §1.5） |

**映射**：`ticker` 恒为 6 位（5,587/5,587）；`thscode == ticker + "." + exchange`，**0 条不一致**；
`exchange ∈ {SH, SZ, BJ}` 无空值；`ticker` 首字符 ↔ `exchange` **100% 一致**（6→SH、0/3→SZ、9→BJ）。
→ `stock_code`（6 位无后缀）↔ `thscode` 的映射是纯字符串拼接，无需查表。

**仅同花顺（7 行）**

| 代码 | 名称 | exchange | list_date | end_date | last_trade_date |
| --- | --- | --- | --- | --- | --- |
| 301639 | 优邦科技 | SZ | null | null | null |
| 301698 | 宇隆科技 | SZ | null | null | null |
| 688815 | 羲禾科技 | SH | null | null | null |
| 920097 | N泓毅 | BJ | 2026-12-18 | null | null |
| 920113 | 邦泽创科 | BJ | 2026-12-11 | null | null |
| 920316 | 鑫巨宏 | BJ | null | null | null |
| 920319 | 天广实 | BJ | 2026-12-03 | null | null |

分布：BJ 4 / SZ 2 / SH 1（前缀 9→4、3→2、6→1）。其中 3 只有 `list_date`（均为 2026-12 新股），
4 只 `list_date=null`（300 两只 `301639`/`301698`、688 一只 `688815`、920 一只 `920316`）
——**单样本，不推断是"待上市"还是"上游缺字段"**。

**仅库内（3 行）**

| stock_code | stock_name | source |
| --- | --- | --- |
| 002717 | *ST岭南 | baostock |
| 688121 | *ST卓然 | akshare |
| 688496 | *ST清越 | akshare |

**三只全是 ST 名称**（本快照同花顺 A 股代码表未含这 3 只）。ST 名称计数：同花顺 195 / 库内 197
（同花顺 195 全部命中库内；差额由上面 3 只 + 1 只名称口径差 `688130`：库内「晶华微」、同花顺「*ST晶华」构成）。
**这是单次快照事实，不外推为"同花顺排除 *ST"的规则。**

### 1.3 交易所分布 vs 库内代码前缀

| 交易所 | 同花顺 `exchange` | 同花顺 `ticker` 首字符 | 库内 `stock_code` 首字符（票面预期） | 差 |
| --- | --- | --- | --- | --- |
| 上交所 | **SH 2,319** | 6 → 2,319 | 6 → **2,320** | −1 |
| 深交所 | **SZ 2,907** | 0 → 1,493 / 3 → 1,414 | 0 → **1,494** / 3 → **1,412** | −1 / +2 |
| 北交所 | **BJ 361** | 9 → 361（全部 `920xxx`） | 9 → **357**（全部 `920xxx`） | +4 |
| 合计 | **5,587** | — | **5,583** | +4 |

票面预期（`6→2,320 / 0→1,494 / 3→1,412 / 9→357`）与本次只读查询完全一致；同花顺侧 `920xxx` 361 只
（比库内多 4 只北交所，是 §1.2 里 4 只 BJ 独有行的来源）。

### 1.4 可空率（字段面，5,587 条）

| 字段 | 空值数 | 可空率 |
| --- | --- | --- |
| `thscode` / `ticker` / `name` / `exchange` / `asset_type` / `currency` | 0 | **0.00%** |
| `list_date` | 4 | **0.07%**（4/5587） |
| `end_date` | 5,587 | **100.00%** |
| `last_trade_date` | 5,587 | **100.00%** |
| `last_delivery_date` | 5,587 | **100.00%** |

- `asset_type` 全为 `a-share`（5,587/5,587）、`currency` 全为 `CNY`。
- `list_date` 范围 **1990-12-19 → 2026-12-18**（与库内 `index_daily` 最早日同源级别深度，非本次重点）。
- **`end_date` / `last_trade_date` / `last_delivery_date` 在 A 股样本里 100% 空** → 这三个字段是合约生命周期字段
  （期货/期权语义），**本次 A 股快照没有任何"退市/停牌"信息**：既不能用来筛退市股，也不能用来判停牌。
  → D2「`list_date/end_date` 不落列」对 `end_date` 而言**现状零信息损失**；`list_date` 有真值（0.07% 空）。

### 1.5 `name` 的两处实施约束（供 #311 拍板，不作为结论裁决）

交集 5,580 只里 **77 只名称与库内不一致（1.4%）**，构成：

| 类别 | 数量 | 例 |
| --- | --- | --- |
| 仅全角/半角 `Ａ` 差异 | 21 | 库内 `万科A` vs 同花顺 `万科Ａ` |
| **除权除息日临时前缀 `XD`**（每交易日变） | 5 | 600519 库内 `贵州茅台` vs 同花顺 `XD贵州茅`；600132 `XD重庆啤`；603508 `XD思维列`；920122 `XD中纺标`；920571 `XD国航远` |
| **`-U` / `-W` / `-UW` 后缀**（未盈利/特别表决权） | 46 | 688165 `埃夫特-U`（库内 `埃夫特`）、301666 `大普微-UW`（库内 `大普微`） |
| `N` 前缀（新股首日） | 1 | 920097 `N泓毅` |
| 名称被截断（同花顺展示名更短） | 3 | 300295 库内 `*ST三六五` vs 同花顺 `*ST三六`；001248 库内 `华润新能源` vs 同花顺 `华润新能`；002305 库内 `*ST南置` vs 同花顺 `ST南置` |
| ST 标记差异（与上面两类有重叠，不作加总） | 2 | 688130 库内 `晶华微` vs 同花顺 `*ST晶华`；002305 库内 `*ST南置` vs 同花顺 `ST南置` |

同花顺侧名称长度分布 2–7 字（4 字 4,726），库内 2–6 字 → 同花顺 `name` 是**随交易日变化的展示名**
（`XD`/`N` 前缀每天变，`-U/-W` 是标签，少数被截断），**不是稳定的证券简称**。
→ #311 必须显式决定 `stock_list.stock_name` 的来源（沿用现有源 / 或写入时剥离动态标记），
**不得无脑 `ON CONFLICT DO UPDATE` 覆盖**，否则每日名字会漂移、按名称匹配的下游（板块/名称检索）会受影响的。

另：库内 `stock_list.updated_at` 范围为 2026-12-11 15:56 → 2026-12-12 10:55，即**清单距今已 8 天未刷新**。

---

## 2. `financials/indicators` 的 `index_id` ↔ 现 `get_fundamentals` sections（**0 次上游请求**）

### 2.1 请求条件

**零上游请求**（不占 baostock 租约/预算；#302 Q3 已拍板静态对照优先）。依据只有三份静态材料：

| 来源 | 内容 |
| --- | --- |
| 官方契约快照 | `Hithink-Tech-Org/Financial-API` `main` @ **`ebf0d04`**（2026-12-18T09:17:57Z，与 Spec #300 记录的 `ebf0d04` / 快照 2026.12.18.2 **同一提交**）：`docs/api/a-share/financials-indicators.md`、`docs/api/a-share/financials.md`、`docs/api/README.md`（错误码表） |
| 现链代码 | `src/qstock_core/runtime/fundamentals.py`（`AkshareFundamentalsAdapter` 106-117 行、`BaostockFundamentalsAdapter` 129-158 行、`default_fundamentals_adapters` 161-169 行）、`src/qstock_core/runtime/baostock_api.py:261-310`（`fetch_fundamentals`） |
| 现字段证据 | `tests/fixtures/baidu_valuation/sina_abstract_600519.json`（14 行 / **8 指标**，测试夹具已裁剪）、`docs/research/2026-10-20-fundamental-gaps.md`（#101 实测：600519 新浪摘要 **80 指标 × 105 报告期**；baostock `profit`/`growth` 字段全列）、`akshare 1.18.94` 源码 `stock_fundamental/stock_finance_sina.py:94-178`（`选项` 七类枚举） |

现 `get_fundamentals` 返回 `{section: 原始记录}` 透传（ADR 0011 / ADR 0022 §5），当前 section：
`financial_abstract`（新浪摘要）、`valuation`（百度五指标日序列）、`profit`（baostock 11 字段）、
`growth`（baostock 9 字段）、`base_info` = **planned_absent**（随东财退役）。

### 2.2 五能力块 ↔ 现 sections 字段覆盖/缺口

fuyao `financials/indicators` 是**单只 + 单报告期**（`report=yyyy-1|2|3|4`），返回 5 个能力块（固定顺序）、
共 **24 个 `index_id`**（growth 4 / profitability 5 / solvency 5 / operation 5 / cash-flow 5）；`value` 为**字符串**
（保留上游精度）、缺失为 `null`、**百分比类按百分数值**（`89.12000000` = 89.12%）。

| 能力块 | `index_id` | 现 sections 对应 | 覆盖判定 |
| --- | --- | --- | --- |
| growth(4) | `total_assets_growth_ratio` | baostock `growth.YOYAsset` | 有（同义，字段名不同） |
| | `net_profit_yoy_growth_ratio` | baostock `growth.YOYNI` | 有（同义） |
| | `operating_income_yoy_growth_ratio` | 新浪摘要 `营业总收入增长率`（夹具已见） | 有（同义） |
| | `operating_profit_yoy_growth_ratio` | — | **缺口**（`growth` 5 个 YOY 里没有营业利润同比） |
| profitability(5) | `sale_gross_margin` | baostock `profit.gpMargin` + 新浪 `毛利率` | 有（两源都有） |
| | `sale_net_interest_ratio` | baostock `profit.npMargin` | 有（同义） |
| | `total_assets_net_ratio` | — | **缺口**（`profit.roeAvg` 是净资产口径，不是总资产） |
| | `index_deduct_weighted_avg_roe` | — | **缺口**（新浪有 `扣非净利润`，但没有扣非加权 ROE 字段） |
| | `index_weighted_avg_roe` | baostock `profit.roeAvg` + 新浪 `净资产收益率(ROE)` | 有（**但"加权"vs"平均"口径名不一致，未对齐**，实施时需注明） |
| solvency(5) | `current_ratio` / `quick_ratio` / `assets_debt_ratio` / `cash_ratio` / `earned_interest_multiple` | — | **baostock `profit`/`growth` 全无**；新浪摘要「财务风险」类是否含这 5 项**未验证** |
| operation(5) | `long_term_debt_equity_ratio` / `total_assets_turnover_ratio` / `inventory_turnover_ratio` / `current_assets_turnover_ratio` / `receive_account_turnover_ratio` | — | 同上；新浪摘要「营运能力」类覆盖**未验证** |
| cash-flow(5) | `cash_operating_index` / `operating_cash_flow_net_divide_income` / `net_profit_cash_content` / `operating_cash_net_yoy_growth_ratio` / `cash_meet_invest_ratio` | — | 同上；新浪摘要 `选项` 七类（常用指标/每股指标/盈利能力/成长能力/收益质量/财务风险/营运能力）**没有"现金流量"类**，覆盖存疑，**未验证** |

**静态缺口小结**：baostock 兜底（`profit` 11 字段 + `growth` 9 字段，含两表各 3 个元信息 `code`/`pubDate`/`statDate`）
只能对上 24 个 `index_id` 中的约 **5–6 项**（`gpMargin`/`npMargin`/`roeAvg`/`YOYAsset`/`YOYNI`，外加新浪侧的 `营业总收入增长率`）；
**sina 摘要侧 80 指标的逐 `index_id` 覆盖率本轮无法定论**——夹具只截了 8 个指标
（`归母净利润`/`营业总收入`/`扣非净利润`/`基本每股收益`/`毛利率`/`净资产收益率(ROE)`/`营业总收入增长率`/`归属母公司净利润增长率`），
仓库内没有完整响应。→ 这一项留给 #312 实施时**1 次真实 `get_fundamentals(600519)` 落盘**
（走现役 akshare 链，与 fuyao 无关，不影响 fuyao 预算）逐 `index_id` 对齐。

### 2.3 三类报表 vs 现 `profit`/`growth` 季度字段

fuyao 三报表（`income-statements`/`balance-sheets`/`cash-flow-statements`，单只；`-batch` ≤10 代码）
入参契约完全一致：`thscode` + `period ∈ {annual(仅 Q4), quarterly(每季末)}`；取数模式二选一——
不传 `start`/`end` → 最近 `limit` 期（`1..20`，默认 4）；同时传 `start`+`end` → 闭区间（跨度 ≤10 年）；
混用或半开区间 → `code=1004`。

| 报表 | 业务字段（共 26） | 现 `profit`(11 字段)/`growth`(9 字段) 对应 | 判定 |
| --- | --- | --- | --- |
| 利润表 | 13：`operating_income`、`operating_costs`、`operating_expenses`、`sales_fee`、`manage_fee`、`research_and_development_expenses`、`operating_profit`、`interest_expenses`、`profit_total`、`income_tax_expense`、`net_profit`、`parent_holder_net_profit`、`basic_eps` | `operating_income`↔`profit.MBRevenue`；`net_profit`↔`profit.netProfit`；`basic_eps`↔新浪 `基本每股收益`（`profit.epsTTM` 是 TTM ≠ 单期基本 EPS）；`parent_holder_net_profit`↔新浪 `归母净利润`。**其余 9 个字段现链无**（成本/费用/营业利润/利润总额/所得税） | **严格更全** |
| 资产负债表 | 7：`assets_total`、`total_current_assets`、`non_current_nets_total`、`cash`、`accounts_receivable`、`total_debt`、`holder_equity_total` | **无任何对应**（`profit.totalShare`/`liqaShare` 是股本，不是资产总计/负债合计） | **全新字段面** |
| 现金流量表 | 6：`act_cash_flow_net`、`invest_cash_flow_net`、`financing_cash_flow_net`、`pay_fixed_assets_etc_cash`、`pay_dividends_profits_interest_cash`、`cash_equivalents_net_addition` | **无任何对应**（baostock 有 `query_cash_flow_data` 但现役链未接） | **全新字段面** |

元信息（三表共用 8 个）：`thscode`/`ticker`/`period`/`fiscal_year`/`fiscal_period(FY·Q1–Q4)`/`report_date_ms`（披露日）/
`period_end_ms`（报告期末）/`currency`（恒 CNY）。对应关系：`period_end_ms` ↔ baostock `statDate`、
`report_date_ms` ↔ `pubDate`（现链是字符串日期，fuyao 是毫秒戳）。单位：**金额原币元**、`basic_eps` 元/股
（库内万元规约只约束落库列，proxy 面按 ADR 0011 保留上游单位）。

### 2.4 判断

**财务 sections 换标成立**（与 D3 拍板一致）：fuyao 官方契约在**块级与报表级**都严格覆盖现链
（24 指标 + 三报表 26 业务字段，其中资产负债表/现金流量表两面现链为空），且把「新浪摘要（报告期宽表、中文指标名）
+ baostock 季度兜底（英文驼峰字段）两份异源拼接」收敛成**一个源、同一报告期语义**（`fiscal_period` + 两个时间戳）。
代价与边界：
1. `get_fundamentals` 是 `{section: 原始记录}` 透传契约 → 换承载必须**以新 section 名共存**（D3 已定），
   旧 `financial_abstract`/`profit`/`growth` 保留作显式 fallback。
2. **`financials/indicators` 没有批量端点**（单只单报告期）→ 4 个季度 = 4 请求；报表侧有 `-batch`（≤10 代码）。
3. **估值日序列 fuyao 无**（只有 `valuations/snapshot` 最新快照）→ `valuation` section 保留百度（与 D3 的硬缺口一致）。
4. `index_weighted_avg_roe` 与 `profit.roeAvg` 的「加权 vs 平均」口径名差异未对齐，实施时须在 section 内保留 fuyao 原名并披露。

---

## 3. 指数 5 年滚动下界（`a-share-index/prices/historical`，`000300.SH`）

### 3.1 请求条件（2 次，串行）

| # | 端点 / 参数 | 时刻（CST） | HTTP / code | `request_id` | 结果 |
| --- | --- | --- | --- | --- | --- |
| 3 | `/api/a-share-index/prices/historical?thscode=000300.SH&interval=1d&start=1796918400000&end=1797782399000`（= 2026-12-11 00:00 → 2026-12-20 23:59:59，近 10 自然日） | 10:27:13 | 200 / **0** | `d3b93c099ed94a59aa1b93c062422097` | **6 根日线**（`data.adjust=null`、`data.interval=1d`、`data.timestamp=1797523200000` = 2026-12-18 00:00 CST）；耗时 2.164s |
| 4 | 同上 `&start=1577808000000&end=1797782399000`（= **2020-01-01** 00:00 → 2026-12-20，**故意越 5 年下界**） | 10:27:17 | 200 / **1003** | `79376357bb584a4c917e524b73b0cbb8` | **`data=null`**，`message="Parameter value out of range: start (recent five years only)"`；耗时 1.843s |

请求间隔：三次请求起始时刻 10:27:06 → 10:27:13 → 10:27:17（响应完成后各 ≥2.0s）；**全程未撞 4001/429**。

### 3.2 **下界行为结论：`1003`，不是静默截断**

越界请求回的是**业务错误码**（HTTP 200 + `code=1003` + `data=null`），不是"把 start 挪到下界、照常返回"。
→ #314 的灾备开关**不能依赖上游截断**，必须在适配层先算窗口、窗口外**不降级只报错**（与 Spec #300 实施要求 2 一致）。
文档口径（`docs/api/index/a-share-index.md:224`）与实测一致：下界 = **查询日（Asia/Shanghai）向前滚动 5 年的当地零点**；
本次查询日 2026-12-20 → 下界 **2021-12-20 00:00 CST**。（未做二分定位到秒/日的精确边界——预算纪律，只做了越界一次。）

### 3.3 窗口内与库内 `index_daily` 同口径比对（000300，6 个交易日）

| trade_date | fuyao open/high/low/close | 库内 open/high/low/close（`source=tencent`） | close 差 | fuyao volume | 库内 volume | 差（股） | fuyao turnover(元) | 库内 amount(万元) | turnover÷1e4 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 20261211 | 3976.23 / 3995.91 / 3952.37 / 3989.75 | 同 | **0** | 22,779,754,000 | 22,779,754,100 | −100 | 469,911,560,000 | 46,991,155.50 | 46,991,156.00 |
| 20261214 | 3993.10 / 4021.09 / 3986.73 / 3998.25 | 同 | **0** | 18,739,112,000 | 18,739,111,500 | +500 | 404,644,570,000 | 40,464,456.73 | 40,464,457.00 |
| 20261215 | 3976.16 / 4002.57 / 3976.16 / 3991.33 | 同 | **0** | 14,458,916,000 | 14,458,915,800 | +200 | 363,857,200,000 | 36,385,720.39 | 36,385,720.00 |
| 20261216 | 3967.76 / 4013.08 / 3965.31 / 3995.20 | 同 | **0** | 13,801,327,000 | 13,801,326,500 | +500 | 404,373,330,000 | 40,437,332.98 | 40,437,333.00 |
| 20261217 | 4003.41 / 4015.23 / 3987.81 / 3992.54 | 同 | **0** | 14,173,685,000 | 14,173,685,400 | −400 | 392,092,820,000 | 39,209,281.89 | 39,209,282.00 |
| 20261218 | 4008.44 / 4018.04 / 3974.10 / 3990.70 | 同 | **0** | 13,970,016,000 | 13,970,015,900 | +100 | 365,652,700,000 | 36,565,269.89 | 36,565,270.00 |

- **OHLC 6/6 全等（0 差异）**；成交量差绝对值 ≤500 股（相对 ~1e-8，疑似上游按百股取整口径差）；
  `turnover`（元）÷ 10000 与库内 `amount`（万元）在小数位内一致（库内 amount 保留两位小数，差异 ≤0.5 万元）。
- 6 根 bar 的 `date_ms` 折算（Asia/Shanghai）恰好是 20261211/14/15/16/17/18 六个交易日，区间内的周末无 bar；
  本次区间内库内 `index_daily` 无缺日（无行）。
- bar 字段集 7 个：`date_ms`/`open_price`/`high_price`/`low_price`/`close_price`/`volume`/`turnover`。
  **`amplitude`/`change_percent`/`change_amount`/`turnover_rate` 无源**——库内 000300（5,334 行）这四列
  非空行数是 5,333 / 5,333 / 5,333 / 5,334 → 灾备降级时必须把这 4 列置 NULL 并在响应里披露。
- `data.adjust` 恒 `null`（指数无复权语义）；库内 `index_daily` 本就无 adj 列 → 无冲突。
- `data.timestamp` = **最新 bar 的 `date_ms`**（2026-12-18 00:00 CST），**不是响应时刻** → 与 `market_indices`
  快照面的 `data.timestamp` 语义不同，不能照搬那边的"报告优先"防线。

### 3.4 窗口容量（只读库内，零上游）

| index_code | 库内总行数 | 最早 trade_date | 窗口内（`>= 20211220`）行数 | 最新 trade_date | source |
| --- | --- | --- | --- | --- | --- |
| 000001 | 8,778 | 19901219 | 1,212 | 20261218 | tencent |
| 000016 | 5,577 | 20040102 | 1,212 | 20261218 | tencent |
| **000300** | 5,334 | 20050104 | 1,212 | 20261218 | tencent |
| 000688 | 1,688 | 20200102 | 1,212 | 20261218 | tencent |
| 000905 | 5,334 | 20050104 | 1,212 | 20261218 | tencent |
| 399001 | 8,742 | 19910403 | 1,212 | 20261218 | tencent |
| 399006 | 4,019 | 20100601 | 1,212 | 20261218 | tencent |
| 合计 | **39,472** | — | **8,484** | — | 全部 `tencent` |

7 指数窗口内各 1,212 行（同口径同日数），占全史 21.5%——即**灾备只能覆盖近 5 年**，
000001 的 8,778 行里窗口内只占 13.8%。窗口外（< 2021-12-20）**不降级、只报错**。
000300 窗口首行 `20211220` 收盘 4,880.42（库内，本次未向 fuyao 取该日——预算纪律，未做第 4 次请求）。

### 3.5 判断

**指数灾备（#314）成立**，形态必须是**显式开关 + 适配层窗口判定**：
1. 触发条件：腾讯/baostock 连接级失败 **且** 目标日在窗口内（`trade_date >= 查询日往前滚动 5 年的当地零点`）；
   窗口外不降级、只报错（上游本来就是 `1003`，能对齐语义）。
2. 写入行必须标 `source='fuyao'`（`index_daily.source` 已存在，可与 `tencent` 并存）。
3. 降级行 4 列置 NULL 并在响应/台账 detail 里披露（`amplitude`/`change_percent`/`change_amount`/`turnover_rate`）。
4. 不默认进自动 fallback 链（窗口随查询日滚动，链的可用区间不稳定；#302 Q4 与 D6 已定"显式开关"）。

---

## 4. 下游实施可直接引用的事实

### 4.1 #311（D2 `stock_list` 换主源）

1. **取数**：`GET /api/meta/tickers/list?asset_type=a-share&limit=10000&offset=0` → **5,587 条、1 请求取尽**
   （`item.length < limit`）。实现仍保留 `offset += limit` 循环 + `item.length < limit` 终止条件（防未来突破 10,000）。
2. **映射**：`thscode = ticker + "." + exchange`，`ticker` 恒 6 位 = 库内 `stock_code`；`exchange ∈ {SH,SZ,BJ}`
   与代码前缀 100% 一致（6→SH、0/3→SZ、9→BJ）。可直接由 `exchange` 落"交易所"。
3. **集合差（2026-12-20 快照）**：同花顺 5,587 / 库内 5,583 / 交集 5,580 / 仅同花顺 7 / 仅库内 3。
   - 仅同花顺 7：`301639 优邦科技`、`301698 宇隆科技`、`688815 羲禾科技`、`920316 鑫巨宏`（`list_date=null`）；
     `920097 N泓毅`(2026-12-18)、`920113 邦泽创科`(2026-12-11)、`920319 天广实`(2026-12-03)。
   - 仅库内 3：`002717 *ST岭南`(baostock)、`688121 *ST卓然`(akshare)、`688496 *ST清越`(akshare) —— 三只全 `*ST`。
   → 换主源后 `stock_list` 会新增 7、丢失 3（`ON CONFLICT` upsert 不删除缺席代码时不会真删，
   但**新采集的全集断言**必须按 5,587 而非 5,583 写；三个 Universe 不等的既有事实不变，不裁决）。
4. **`list_date` 可用**（可空率 0.07%，4 只空；范围 1990-12-19 → 2026-12-18）；
   **`end_date`/`last_trade_date`/`last_delivery_date` 在 A 股样本 100% 空** → `end_date` 落列当前无信息量（D2 不落列不损失）。
5. ⚠ **`name` 是展示名**，77/5,580 与库内不同（XD 前缀 5、`-U/-W/-UW` 46、`N` 前缀 1、截断 3、全半角 `Ａ` 21、ST 标记 2）
   → `stock_name` 落库策略必须显式决策（原样 / 剥离动态标记 / 沿用旧源名称），否则每日漂移。
6. ⚠ 代码表**不含停牌/退市状态**（`end_date` 恒空、无 `tradestatus`）；ST 名称计数 195 vs 库内 197。
7. `data.timestamp`（2026-12-20 10:00:20 CST）可作为台账 detail 的快照时点；行内无"每行更新时间"。
8. 库内 `stock_list` 已 8 天未刷新（`updated_at` 最晚 2026-12-12 10:55）。

### 4.2 #312（D3 财务 sections 以同花顺为主）

1. **`financials/indicators`**：`GET /api/a-share/financials/indicators?thscode=600519.SH&report=2025-1`
   — 单只 + 单报告期（`report = yyyy-1|2|3|4`），**无批量端点、无区间端点** → 4 个季度 = 4 请求；
   返回 `data.abilities[]` 固定顺序 `growth`/`profitability`/`solvency`/`operation`/`cash-flow`，
   共 **24 个 `index_id`**（4/5/5/5/5，全集见 `docs/api/a-share/financials-indicators.md:93-142` 与本文 §2.2）。
   `value` 是**字符串**（`"89.12000000"`，保留上游精度）、缺失标准化为 `null`、**百分比类按百分数值**。
2. **三类报表**：`/api/a-share/financials/{income-statements,balance-sheets,cash-flow-statements}`（单只）
   与 `-batch`（同一时间窗、最多 10 个代码、重复代码占额度）。入参三端一致：
   `thscode`（不接受逗号、必须带后缀 `600519.SH`）+ `period ∈ {annual, quarterly}`；
   取数模式**互斥**：不传 `start`/`end` → 最近 `limit` 期（`1..20`，默认 4，按 `period_end` 降序）；
   同时传 `start`+`end` → 闭区间（**跨度 ≤10 年**）；混用 `limit` 与 `start`/`end` 或半开区间 → `code=1004`。
3. **字段面**：利润表 13 业务字段 + 资产负债表 7 + 现金流量表 6 + 三表共用 8 个元信息字段
   （`fiscal_year`/`fiscal_period ∈ {FY,Q1–Q4}`/`report_date_ms`/`period_end_ms`/`currency` 等）。
   金额单位**原币元**、`basic_eps` 元/股、`currency` 恒 `CNY`、`null` = 该期未披露（不补零）。
4. **现链缺口（可直接写进 #312 的完成说明）**：`profit`(11 字段) + `growth`(9 字段) 只对上 24 个 `index_id` 的约 5–6 项；
   **资产负债表 7 字段、现金流量表 6 字段、利润表其余的营业成本/三项费用/营业利润/利润总额/所得税 9 字段在现链完全无对应**。
5. **仍需 1 次对拍（留给 #312 实施阶段，不在本票预算内）**：`get_fundamentals("600519")` 真实响应落盘 vs 24 个 `index_id`
   的逐项覆盖（新浪摘要 80 指标全表未入库）；口径注意 `index_weighted_avg_roe`（加权）vs `profit.roeAvg`（平均）。
6. **估值日序列 fuyao 无**（只有 `valuations/snapshot` 最新快照）→ `valuation` section 保留百度，属 D3 已承认的硬缺口。
7. 换承载必须**新 section 名共存**（`{section: 原始记录}` 透传契约，ADR 0011/0022 §5），旧 section 保留作显式 fallback。

### 4.3 #314（D6 灾备开关，`index_daily`）

1. **越界是错误码不是截断**：`code=1003` + `message="Parameter value out of range: start (recent five years only)"`，
   `data=null`，HTTP 200 → **适配层必须做窗口判定**，不能等上游截断后写"部分行"。
2. **窗口定义**：下界 = 查询日（`Asia/Shanghai`）向前滚动 5 年的当地零点（文档 `index/a-share-index.md:224` 原文，
   与本次实测一致：查询日 2026-12-20 → 下界 2021-12-20 00:00 CST；`start=2020-01-01` 被 `1003` 拒）。
   实现建议：`target_date >= (today_cst 往前 5 年同日)` 才允许走 fuyao，否则不降级只报错。
3. **请求形态**：`thscode` 单只、**不接受逗号**、必须带交易所后缀（`000300.SH`；库内 `index_code` 是 6 位无后缀 → 需映射，
   且 `000001` 既是指数又是平安银行代码 → 映射只走指数白名单常量，不做前缀猜）；`interval=1d`（唯一枚举）；
   `start`/`end` 毫秒戳；**无 `offset`**、一次请求返回区间内全部 bar（本次 6 日 → 6 根）。
4. **窗口内数据质量（000300 六个交易日样本）**：OHLC 与库内 `source='tencent'` 行**0 差异**；
   `volume` 差 ≤500 股（疑似百股取整）；`turnover`(元) ÷ 10000 ≈ `amount`(万元)（差 ≤0.5 万元，库内两位小数）。
5. **字段映射**：`date_ms`（交易日 CST 零点毫秒）→ `trade_date`（yyyymmdd）；
   `open_price/high_price/low_price/close_price` → open/high/low/close；
   `volume` → volume（股）；`turnover`（元）→ `amount`（万元，÷10000，ADR 0006）。
   **无源 4 列**：`amplitude`/`change_percent`/`change_amount`/`turnover_rate` → 降级行恒 NULL 并披露。
   `data.adjust` 恒 `null`（库内表无 adj 列，无冲突）。
6. **窗口容量（只读库内）**：7 指数窗口内各 **1,212 行**（合计 8,484 / 全史 39,472 = 21.5%）；
   000001 全史 8,778 行里窗口内仅占 13.8%；000300 窗口首行 `20211220`（close 4880.42）。
7. `data.timestamp` = 最新 bar 的 `date_ms`（本次 2026-12-18 00:00 CST），**不是响应时刻** → 与 `market_indices`
   快照面的 `data.timestamp` 语义不同。
8. 写入必须可归因：`index_daily.source` 列已存在（现有行全 `tencent`），降级行写 `source='fuyao'`；
   台账 detail 记 `request_id`（本次越界样本 `79376357bb584a4c917e524b73b0cbb8`）。

---

## 5. Spec #300 未验证项 V4 / V5 / V7 的状态更新措辞

> 直接可粘贴到 Spec #300（或本票完成评论）的"未验证项"段；**每项都限定了样本条件，不得读作长期结论**。

- **V4（`meta/tickers/list` 集合差）**：**已证实（单次快照样本）**——2026-12-20 10:27 CST，`asset_type=a-share&limit=10000&offset=0`
  一次请求得 5,587 条（1 请求取尽），与 `qstock_prod.stock_list` 5,583 行交集 5,580、仅同花顺 7、仅库内 3，
  `exchange` 无空值且前缀↔交易所 100% 一致、`list_date` 可空率 0.07%、`end_date/last_trade_date` 对 A 股 100% 空；
  集合随新股上市与 ST 变动（仅库内 3 只全为 `*ST`）逐日可能变化，**长期稳定性与刷新时点仍待验证**（需 ≥5 个交易日复测）。
- **V5（`financials/indicators` 的 `index_id` ↔ sections 映射）**：**部分证实（静态对照，样本条件：官方契约 `ebf0d04` +
  仓库既有夹具/代码，零上游请求）**——24 个 `index_id` 分 5 能力块，块级与语义映射已定，三类报表字段面严格超出
  `profit`/`growth`（资产负债表 7 + 现金流量表 6 + 利润表 9 字段现链无对应）；**仍未验证**的是新浪摘要 80 个指标的
  逐 `index_id` 覆盖率（夹具只截 8 指标），需 #312 实施时 1 次真实 `get_fundamentals(600519)` 落盘对齐。
- **V7（指数 5 年窗口下界行为）**：**已证实（1 只指数 2 请求样本，样本条件：000300.SH、查询日 2026-12-20）**——
  越界 `start=2020-01-01` 返回 `code=1003` + `message="Parameter value out of range: start (recent five years only)"`、
  `data=null`（**不是静默截断**）；窗口内近 10 自然日 6 根 bar 与库内 `index_daily` 同日 OHLC 0 差异、
  `volume` 差 ≤500 股、`turnover` 元 ÷1e4 ≈ `amount` 万元；**未验证**：精确到日/秒的下界边界（未二分、预算纪律）、
  其他 6 只指数与其他 `thscode` 形态（`399xxx`/`.TI`）的窗口行为。

---

## 6. 请求台账与复现

| # | 端点 | 参数摘要 | 时刻（CST） | HTTP | code | `request_id` | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `/api/meta/tickers/list` | `asset_type=a-share, limit=10000, offset=0` | 2026-12-20 10:27:06 | 200 | 0 | `3ce68930eac244888acb80ccac85a0b9` | 5,587 条（1 请求取尽，无第 2 页） |
| 2 | `/api/a-share-index/prices/historical` | `thscode=000300.SH, interval=1d, start=2026-12-11, end=2026-12-20` | 2026-12-20 10:27:13 | 200 | 0 | `d3b93c099ed94a59aa1b93c062422097` | 6 根日线 |
| 3 | `/api/a-share-index/prices/historical` | `thscode=000300.SH, interval=1d, start=2020-01-01, end=2026-12-20` | 2026-12-20 10:27:17 | 200 | 1003 | `79376357bb584a4c917e524b73b0cbb8` | `data=null`（超 5 年下界） |

**合计 3 次上游请求**（票面预算 ≤8），全部串行、单次响应完成后 ≥2.0s 再发下一次；未撞 `4001`/`429`；
本会话没有与任何既有采集（`morning`/`close`/`daily`/`limitpool` 等）并发；**未触 baostock 租约与日预算**（财务对拍 0 请求）。

复现（脚本在会话临时目录 `probes/302/`，不进仓库）：

```bash
# 1) 上游最小探针（3–4 次请求，串行 ≥2.0s；凭据从仓库根 .env 的 HITHINK_FINANCE_API_KEY 读取）
python probes/302/probe_http.py          # 输出 requests.jsonl + raw/*.json
# 2) 只读库内快照（default_transaction_read_only=on，无写入）
python probes/302/probe_db.py > probes/302/db_snapshot.json
# 3) 集合差 / 可空率 / 首末收盘比对（零上游）
python probes/302/analyze.py
```

## 7. 引用

- 官方契约：`Hithink-Tech-Org/Financial-API` `main` @ `ebf0d04`（2026-12-18T09:17:57Z）——
  `docs/api/README.md`（信封、错误码、限流语义）、`docs/api/meta/tickers-list.md`、
  `docs/api/a-share/financials-indicators.md`、`docs/api/a-share/financials.md`、
  `docs/api/index/a-share-index.md`。本轮只读 `gh api` 取文档，**未改任何契约文件**。
- 库内基准：`qstock_prod` 只读会话（`default_transaction_read_only=on`，仅 `SELECT`，零写入；
  2026-12-20 本机会话，未记录 DSN/用户名）。`stock_list` 5,583 行 / `index_daily` 39,472 行（7 指数，全 `tencent`）。
- 同仓库既有实证：`docs/research/2026-12-19-ths-fuyao-source-triage.md`（分级与 V1–V10）、
  `docs/research/2026-12-18-fuyao-hithink-finance-api.md`（全市场日线对拍 / 差额法 / dump T-1）、
  `docs/research/2026-10-20-fundamental-gaps.md`（新浪摘要 80 指标 × 105 期、baostock profit/growth 字段全列，`git show 5d7bc80`）、
  `docs/adr/0011-fundamentals-baidu-valuation.md`（基本面 sections 与 `planned_absent`）、
  `docs/adr/0024-zt-pool-fuyao-official-rest-and-unadjusted-price.md`（fuyao 接入与失败预算）。
- 代码/夹具：`src/qstock_core/runtime/fundamentals.py`、`src/qstock_core/runtime/baostock_api.py:261-310`、
  `tests/fixtures/baidu_valuation/sina_abstract_600519.json`（8 指标裁剪夹具）、
  `akshare 1.18.94` `stock_fundamental/stock_finance_sina.py:94-178`（`选项` 七类枚举）。
