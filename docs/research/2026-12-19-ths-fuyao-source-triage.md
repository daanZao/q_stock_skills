# 同花顺官方数据服务（fuyao）对现有数据源与已落库数据的分级评估：替换 / 灾备 / 不可替换

- **日期**：2026-12-19（本机时间 23:0x CST；只读库存查询 15:06–15:08 UTC）。
- **问题**：「现在我们已有的数据源、已经落库的数据。有多少是同花顺源数据质量更优应该替换的？有哪些可以
  做灾备的？有哪些是不可替换的。」
- **回答范围**：本仓库 23 张现役表 + 3 个非表数据面（`get_fundamentals` 透传、交易日历、端内专用能力面）；
  只判定「该数据面要不要/如何用同花顺官方源（fuyao）」，不改代码、不改 schema、不写库、不发上游请求。
- **分支**：`research/ths-fuyao-source-triage`（调研分支，不开 PR、不合并，按 `docs/agents/issue-tracker.md`）。

## 0. 结论摘要

| 分级 | 表 | 非表数据面 |
| --- | --- | --- |
| **A 替换（同花顺更优，待拍板）** | `stock_daily_raw`（**有条件**）、`stock_list` | `get_fundamentals` 的财务 sections；以及「龙虎榜历史 basic 的**后备源**」从 THS 网页抓取换成 fuyao 官方 REST |
| **已由 fuyao 承载（追溯确认，不再是候选）** | `zt_pool`（#269/#271）、`hot_pool`（#292，唯一源） | — |
| **B 灾备（保持现主源，fuyao 只作显式降级 / 旁证）** | `index_daily`（仅近 5 年窗口内）、`market_indices`（量比无源） | `stock_qfq_event` 的事后事件旁证、交易日历的最近一年校验、`lhb_basic`/`lhb_stock_detail`（一年窗口内） |
| **C 不可替换** | `stock_daily_qfq`、`stock_qfq_event`（主源）、`qfq_backfill_commit`、`market_boards`、`sw_board_valuation`、`sw_industry_class`、`sw_industry_meta`、`market_snapshot`、`lhb_basic`/`lhb_stock_detail`（主源）、`lhb_stock_statistic`、`lhb_yyb_capital`、`lhb_yyb_most`、`strong_stocks`、`news_items`、`conclusions`、`collection_log`、`hot_pool`（唯一源） | 基本面**估值日序列**、交易日历（历史深度）、13 个端内专用端点面（资金流/高频/筹码/成交额预测/新增概念/ETF 净流入/资讯事件检索…） |

计数（23 张现役表，互斥主判定）：**A 替换候选 2 表**（`stock_daily_raw`、`stock_list`）、**已替换 1 表**
（`zt_pool`）、**B 灾备 2 表**（`index_daily`、`market_indices`）、**C 不可替换 18 表**（含唯一源
`hot_pool` 与本地派生/业务产物/系统记录）；非表面另行标注。**C 不是「质量差」，而是「口径不同 /
深度不够 / 字段面不够 / 没有对应端点 / 本来就是本地事实」**，四类理由逐项列在 §3。

三条最硬的结论：

1. **唯一能被「质量更优」说服而替换的承载源是两个身份/参考面**（`stock_list`、`get_fundamentals` 的财务
   sections）；行情面**只有 `stock_daily_raw` 的 OHLCV+成交额六列**算等价，其余六列（`preclose`、`amplitude`、
   `change_percent`、`change_amount`、`turnover_rate`、`tradestatus`）fuyao 全市场 dump **不提供**。
2. **`stock_daily_qfq` 不可替换**：fuyao `adjust=forward` 是**差额法**（2026-12-18 实测 600519 恒差 25.6
   元），本仓库是 baostock `foreAdjustFactor` **乘数法**（ADR 0021）；且 fuyao 文档未给因子公式、REST
   事件流不返回 `event_type`/`record_date`/`adjust_factor`。
3. **fuyao 是「深度受限」的源，不是「深度更好」的源**：指数历史仅近 5 个自然年滚动下界、龙虎榜与热榜仅
   一年内、交易日历固定 `[今日-1年, 今日]`、A 股 K 线单请求 ≤10 年且只有 `1d`。任何「把历史换成 fuyao」
   的想法都会在深度上撞墙；反过来，**fuyao 的文化价值在「广」（全市场 dump 3 请求、北交所覆盖）与「官方
   REST 替网页抓取」**，不在「长」。

---

## 1. 证据与方法

### 1.1 本次一手取证（均为只读，零上游请求）

| 证据 | 方法 | 时点 |
| --- | --- | --- |
| fuyao 端点目录与契约 | `gh api` 读官方仓库 `Hithink-Tech-Org/Financial-API` `main` @ `ebf0d04`（2026-12-18T09:17:57Z，快照 2026.12.18.2）：`docs/api/**`、`docs/mcp*`、`AGENTS.md`，共 195 文件缓存到会话临时目录；**未发任何 fuyao HTTP 请求、未用任何 Key**。直连 `raw.githubusercontent.com` 在本机超时，`fuyao.aicubes.cn` 页面返回 403，故走 `gh api` contents/tree | 2026-12-19 晚 |
| 库内现状 | `qstock_prod` **只读**（`PGOPTIONS='-c default_transaction_read_only=on'`，仅 `SELECT` / 系统目录）；精确 `count(*)`、`min/max` 日期、`collection_log` 聚合、来源列扫描（`information_schema.columns` 里 `%source%|%origin%|%provenance%%fetcher%|%provider%` 全部 13 列） | 15:06–15:08 UTC |
| 静态契约 | `src/qstock_cli/sql/*.sql` 现役 23 表列集、`docs/database-dictionary.md`、`docs/knowledge-graph.md`、`docs/contracts/qstock-external-contract.json` | 同会话 |

### 1.2 复用的既有实测（同为同仓库只读研究，不重复执行）

- `docs/research/2026-12-18-fuyao-hithink-finance-api.md`：2026-12-17 全市场未复权日线对拍 **5,218 只可比、
  四价 + 量 + 额 0 不一致**；同花顺独有 359 只北交所 `920xxx`、库内独有 5 只停牌（dump 里停牌股无行）；
  dump 体量（`daily-k` 183.7 MB / 约 945 万行、`daily-k-10d` 55,783 行 / 10 交易日、`adjustment-factors`
  约 58,000 行）、**dump 时效 T-1**（`generated-at=2026-12-17T16:00+08`）、预签名 URL 约 300 秒且绑 GET；
  前复权**差额法**、后复权**连量额一起改**（不可用于对账）；复权事件字段缺 `event_type`/登记日；
  3652 天上限（`10 × 365.25`）；涨停池 50 只全命中库内 47 只 + ST 口径差（20261218 zt 57/dt 20/zb 17 vs
  旧源 50/12/17，差全部由 ST 解释，炸板率 25.37%→22.97%）；未撞限流（两轮约 90 次请求）。
- `docs/research/2026-12-19-ths-hot-list-fuyao-api.md`：热榜 4 端点；`hot-stock-list-history` 仅一年内、
  最多 30 条；当前榜无历史、跨日不可回填。
- 工作区未入库调研 `docs/research/2026-12-19-ths-boards-market-boards-impact.md`（2026-12-19，未提交）：
  同花顺指数目录四类共 **848 条**（industry 320 = `881xxx` 90 + `884xxx` 230；cn_concept 390；region 33；
  tszs 105）；指数快照**必传 `thscodes`**（不支持空入参枚举全量）且**无涨跌家数/领涨股/资金流/量比/换手率**；
  指数历史仅近 5 个自然年；`constituents/ths-stock-list` 单指数可取成分（`886042.TI` 实测 206 只）；
  `ths-index-list-by-stock` 1–100 只可取四类归属；`baseinfo/new-concepts` 页面明写「该能力暂未开放外部接入」。
  该文件未随本分支提交，事实另可由 §1.1 的官方仓库文档独立复核。

### 1.3 本次没做

- 未发任何上游请求（fuyao 限流数值、dump 真实行数/10 年起点、清单集合差、龙虎榜同日对拍均为**未验证**，见 §5）。
- 未改代码、未改 schema、未写库、未建分支合并请求；工作区现存 2 个未跟踪调研文件保持原样。
- 未核数据授权条款（官方仓库 MIT 仅代码许可，数据落库/再分发条款未见原文）。

### 1.4 库存事实（`collection_log` 的实际上游来源，非猜测）

`collection_log` 89,373 行（`min(started_at)` 2026-12-09 09:42:44+08，`max(finished_at)` 2026-12-19
22:19:49+08；**没有 `completed_at` 列**，只有 `started_at`/`finished_at`）中出现的上游 source：

| source | sections | trade_date 跨度 |
| --- | --- | --- |
| `baostock` | `stock_daily_qfq`（逐股粒度，88,857 行中 26,195 行 `empty`）、`stock_daily_raw`、`stock_list` | 20261207 → 20261218 |
| `swsresearch` | `boards`、`market_boards`、`sw_board_valuation` | 20261209 → 20261218 |
| `ths` | `zt_pool`（这些行是旧 dataapi 源） | 20261113 → 20261218 |
| `ths+exchange` / `exchange` | `lhb` | 20261008 → 20261217 / 20261211 → 20261218 |
| `tencent` | `index_daily`、`indices`、`market_snapshot` | 20261211 → 20261218 |
| `selfcalc` / `derived_replay` | `strong_stocks` / `strong_stocks_derived` | 20261118 → 20261218 / 20261126 → 20261211 |
| `fuyao` | `hot_pool` | 20261219 → 20261219 |
| `NULL` | error / backfill 行（含 9 行 `status='ok'`） | 20261001 → 20261218 |

主计结论：**产线实际承载源 = baostock（日线/qfq/清单）+ 腾讯（指数/快照）+ 申万官网（板块）+ 交易所官方
（龙虎榜）+ akshare/THS（yyb、旧 zt_pool）+ fuyao（zt_pool 新源、hot_pool）**；同花顺官方源目前只占 2 个表。

---

## 2. 23 张现役表 + 3 个非表面速查

「fuyao 对应」列写官方端点的**文档名**（全部来自 `docs/api/**`）；「硬边界」写不得不接受的限制。
分级：**A** 替换候选（同花顺更优，需拍板）/ **已替换** / **B** 灾备 / **C** 不可替换。

| # | 表 | 现主源 | 库内规模（只读时点） | fuyao 对应能力 | 分级 | 硬边界 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `stock_daily_raw` | baostock | 52,238 行；20261207–20261218（10 日）；`source=baostock` 全量 | `dump/market-dumps/daily-k`、`daily-k-10d`；`a-share/prices/historical(-batch)` | **A（有条件）** | dump 只给 6 列；无 `preclose/amplitude/change_percent/change_amount/turnover_rate/tradestatus`；停牌股无行；需 `thscode`（带交易所后缀） |
| 2 | `stock_list` | akshare（交易所官网清单）→ baostock | 5,583 行（baostock 5,224 + akshare 359，全为 `920xxx`） | `meta/tickers/list`（`limit`≤10000 + `offset`） | **A** | 集差异未对拍；`stock_code` 无后缀 vs `thscode` 带后缀；无历史 Universe（`list_date/end_date` 可补一截） |
| 3 | `stock_daily_qfq` | baostock 乘数法 + `raw_identity` / `local_reanchor` | 13,136,967 行；20120104–20261218；5,226 股；`upstream_qfq` 13,033,777 / `raw_identity` 67,251 / `local_reanchor` 35,939 | `adjust=forward|backward`（差额法）；无因子 | **C** | 口径不同（ADR 0021 乘数法）；因子公式未写；重锚语义无法映射 |
| 4 | `stock_qfq_event` | baostock fore 因子 | 76 行；`ex_date` 20261207–20261218 | `corporate-actions/adjustment-factors`、dump `adjustment-factors` | **C（主源）** / B（旁证） | 不返回 `event_type/record_date/adjust_factor`；REST 无配股字段（`allotment_*` 只在 dump）；只适合事后比对 |
| 5 | `qfq_backfill_commit` | 本地提交台账 | 5,300 行 / 79 run_id / 跨 20120104–20261217 | 无 | **C** | 本地运行事实，只能备份恢复 |
| 6 | `market_boards` | 申万官网（SWS）current + trend | 571,060 行；1999-12-30 → 2026-12-18；`swsresearch` 570,905 + `source=NULL` 155（20261218） | 无申万端点；仅同花顺口径：`ths-index-list`（848 条、四类）+ 指数快照/历史 | **C**（口径）+ 新增面 | 申万 ≠ 同花顺分类体系；`query_board_data`/对拍/交付都按 `industry_l1/l2` 过滤；复用 `board_type` 会 `ON CONFLICT` 静默覆盖申万行 |
| 7 | `sw_board_valuation` | 申万 analysis report（T+1） | 324 行；20261217–20261218 | 无板块估值；仅个股 `a-share/valuations/snapshot` | **C** | 无历史估值、无行业估值口径、无换手/市值/股息率端点 |
| 8 | `sw_industry_class` | 申万分类 xls | 12,929 行；`source_system='sw'` 单一值；effective_date 1990-01-01 → 2026-10-14 | `a-share-index/constituents/ths-stock-list`、`ths-index-list-by-stock` | **C** | 体系不同；同花顺成分/反查**只当前**、无生效日期轴 → 做不了 point-in-time |
| 9 | `sw_industry_meta` | 内置 CSV 种子 | 796 行（L1 38 / L2 197 / L3 561） | 无 | **C** | 种子，非上游快照 |
| 10 | `market_snapshot` | 腾讯批量报价 → 腾讯 rank → 新浪 | 16,748 行；仅 3 个交易日（20261211–20261218）；`source=tencent` | `a-share/prices/snapshot`（全市场分页、无 name）、`valuations/snapshot`（≤100 token，仅最新） | **C**（字段面）/ B 低优 | fuyao 快照缺 **总/流通市值**（仅竞价快照有 `float_market_cap` 单字段）、换手率、振幅、量比、名称；PE/PB 要另外打 `valuations/snapshot`；无行情时间，`trade_date` 只能取本地日历 |
| 11 | `market_indices` | 腾讯批量 → 新浪 | 14 行 | `a-share-index/prices/snapshot`（必传 `thscodes`） | **B** | 缺 `volume_ratio`（量比）；`data.timestamp` 是响应时刻非行情日；无涨跌家数/领涨股 |
| 12 | `index_daily` | 腾讯（实测库内 39,472 行全部 `source='tencent'`）→ baostock | 7 指数；39,472 行；19901219–20261218（000001 起 1990-12-19） | `a-share-index/prices/historical(-batch)` | **C**（全历史）/ **B**（近 5 年） | 指数历史**仅近 5 个自然年滚动下界**；代替不了 1990 起的长史 |
| 13 | `zt_pool` | **fuyao 官方 REST**（三池，#269/#271） | 2,999 行（zt 1,789 / zb 648 / dt 562）；26 个交易日 20261113–20261218 | 已接：`limit-up-pool`/`limit-down-pool`/`limit-break-pool` | **已替换** | 池接口只「今日 −1 年」滚动窗口；窗口外历史不可重采；官方池含 ST（口径已变，旧源历史行与新源行混存需披露） |
| 14 | `hot_pool` | **fuyao 官方 REST**（唯一源，#292） | 200 行；`snap_date=20261219`（周六，非交易日） | 已接：`hot-stock-list`/`skyrocket-list`；`hot-stock-list-history` 未落库 | **C**（唯一源、不可回补） | 当前榜无历史端点 → 过去时点只能备份恢复；`history` 仅一年内/最多 30 条 |
| 15 | `strong_stocks` | 本地派生（`selfcalc`） | 4,255 行；17 个交易日 20261126–20261218 | 无 | **C** | 本地规则（60 日 qfq 新高 ∪ 近 10 日 zt≥2）；输入依赖 `stock_daily_qfq` + `zt_pool`，会随 #272/#273 口径变化 |
| 16 | `lhb_basic` | 交易所官方（深 JSON/上定宽文本/北 JSONP）；历史深圳 THS 网页主采 + 官方补缺 | 3,745 行；52 个交易日 20261008–20261218 | `special-data/dragon-tiger-list`（`all|org|hot_money`）、`-stock-institution` | **C**（主源）/ **B**（一年内） | fuyao `date` 仅一年内、金额元、且是**同花顺聚合口径**（`net_value/net_rate/org_*/hot_rank/range_days`）；交易所官方是原始披露且可重取 → 主源不该换 |
| 17 | `lhb_stock_detail` | 交易所官方（席位明细）；深圳可 THS | 33,038 行；52 日 | `dragon-tiger-stock-institution` 的 `buy_departments[]`/`sell_departments[]` | **C**（主源）/ **B**（席位索引级） | 官方席位明细可自算 buy/sell/total；fuyao 只给席位 ID/名称索引与机构聚合金额，不及逐席金额细度 |
| 18 | `lhb_stock_statistic` | 本地重算（近 60 日历日窗口） | 46,844 行；52 日 | 无 | **C** | 派生结果，缺 basic 窗口即不完整 |
| 19 | `lhb_yyb_capital` | akshare `stock_lh_yyb_capital`（同花顺网页） | 120 行；2 个交易日（20261217–20261218） | `dragon-tiger-department-*` 仅按 `department_id` 取历史/经典战绩 | **C** | 无「营业部当前累计资金榜」端点；无营业部枚举端点（ID 只能从机构详情反查）；该表语义是「`trade_date` 归属的**当前快照**」，错过时点不可回补 |
| 20 | `lhb_yyb_most` | akshare `stock_lh_yyb_most` | 76 行；1 个 `fetch_date` | 同上 | **C** | 同上；且 20261001 已实测 `partial_error`（宿主 `data.10jqka.com.cn` 不可达）——是**可靠性问题**，不是口径问题 |
| 21 | `news_items` | 妙想 `mx_search` | 0 行 | `news/*` 9 个公开端点（无 MCP）、`news/events/search` 端内 | **C** | 不同产品（问句驱动搜索 + 主体关联）；官方资讯域无 MCP；事件检索端内不可调；不作为替代 |
| 22 | `conclusions` | 本地业务产物（agent） | 4 行 | 无 | **C** | 不可从证券上游重建 |
| 23 | `collection_log` | 本地 append-only 台账 | 89,373 行 | 无 | **C** | 本地运行史，只能备份恢复 |

计数校验：A 2（#1 #2）+ 已替换 1（#13）+ B 2（#11 #12）+ C 18（其余）= **23** ✓

**非表数据面（4）**

| 面 | 现承载 | fuyao 对应 | 分级 | 硬边界 |
| --- | --- | --- | --- | --- |
| `get_fundamentals` 透传（财务 sections） | akshare 新浪 `financial_abstract` + baostock `profit`/`growth` | `financials/indicators`、`financials/{income,balance-sheet,cash-flow}-statements`（单只）+ `-batch`（≤10） | **A**（财务）；需 sections 契约决策 | 原始数值字符串、百分比为百分数值；单只单报告期；不落库（透传面） |
| `get_fundamentals` 估值序列 | akshare 百度估值（五指标 date/value 日序列） | 仅 `valuations/snapshot`（`pe_ttm/pe_mrq/pb_mrq/ps_ttm/pcf_ttm`，**仅最新**） | **C** | 无历史估值端点 → 百度段不能换 |
| 交易日历 | `qstock_core.utils.dates` 的 `_MARKET_CLOSURES` + 7/5 换算 + 上游报告 | `a-share/calendar/trading-days`（无入参） | **C**（深度）/ **B**（近一年校验） | 固定 `[今日-1年, 今日]`，无参数、无更早历史 |
| 端内专用能力面 | 未接 | 13 个端内端点：`capital-flow/*`、`high-frequency/*`、`chip-shape-*`、`turnover-prediction-snapshot`、`a-share-index/capital-flow/intraday`、`baseinfo/new-concepts`、`fund/etf-flow/*`、`futures/fundamentals/*`、`news/events/search` | **不可用** | 「API Key 不赋予端内专用能力的调用权限」；分钟 K / tick / Level-2 / 港美股行情 / 研报原文明确不在公开范围 |

---

## 3. 逐项理由（为什么 A / B / C）

### 3.1 A —— 同花顺更优、应该替换（或替换后备源）

**A1 `stock_list`（5,583 行）→ `meta/tickers/list`**
- 现状：`akshare`（交易所官网清单）→ `baostock`；`source` 混合 `baostock 5,224 + akshare 359`；**无
  exchange / market 列**，市场只能由代码前缀猜；无 `list_date`；`bse.cn` WAF 问题（#108）仍 OPEN，该链历史上已多次中断。
- fuyao：`meta/tickers/list`（`asset_type=a-share`，`limit` ≤10000 + `offset` 翻到底）返回
  `thscode/ticker/name/exchange/asset_type/currency/list_date/end_date/last_trade_date` —— **官方结构化、
  自带交易所与资产类型、自带上市/退市日期**。
- 判据：同一业务语义（当前参考清单），fuyao 字段面**严格更全**，值域更明确（`exchange` 枚举而不是猜），
  且与 `zt_pool`/`hot_pool` 已用的 key 同一接入面（无新增依赖）。
- 成本/风险：`stock_code`（6 位无后缀）↔ `thscode`（带 `.SH/.SZ/.BJ`）需要映射层；`list_date/end_date`
  落新列 = schema 变更（需拍板）；集合差未对拍（`stock_list` 5,583 vs 库内 `sw_industry_class` 5,934
  distinct 股 vs `stock_daily_qfq` 5,226 股，三个 Universe 不等）。
- **建议答案**：**替换主源**，`stock_list` 作为 `stock_daily_raw` 切换的共用前置（两者都从此源取清单/代码映射）；
  `list_date/end_date` 单独立票决定是否落列。**未对拍前不得当作已验证**。

**A2 `stock_daily_raw`（52,238 行 / 10 交易日）→ `dump/market-dumps/daily-k(-10d)`（有条件）**
- 等价证据（既有实测）：2026-12-17 全市场 5,218 只可比，`open/high/low/close/volume/amount` **0 不一致**；
  同花顺独有 359 只北交所 `920xxx`（baostock 缺口）。
- 成本：全市场 10 年回补从「逐票逐段」降到 **3 个 dump 请求**；不以 baostock 租约/日预算（45k 警告/50k 停）为瓶颈；
  许可与并发约束未公布（文档没写）。
- **硬缺口（不能忽略）**：现役 `stock_daily_raw` 15 列里，fuyao dump 只提供 6 列；`preclose`（除权参考价）、
  `amplitude`、`change_percent`、`change_amount`、`turnover_rate`、`tradestatus` **无源**。`preclose` 不是
  上一 `close`（字典 §4.1），dump 也不给 `prev_close` → 无法由 dump 自算涨跌幅/振幅；`tradestatus=0` 的
  **停牌行在 dump 里根本不存在**，而库内保留停牌行（2026-12-17 实测库内独有 5 只全是停牌）。
- **建议答案**：**分两步**（详见 §6 D1）——先做**灾备接线 + 同口径对拍**（保主源 baostock），把「替换主源」
  作为独立决策；若拍板替换，必须同时决定六列来源（建议：`preclose/涨跌幅/振幅/换手率/停牌状态` 继续由
  baostock 单票/全市场补，或停用该六列消费方），并接受 dump 的「T-1 + 停牌无行」语义（需新增 ADR）。
  **在六列来源未定前，「替换」不成立；能成立的是「baostock 故障时 3 请求应急重建 6 列」。**

**A3 `get_fundamentals` 财务 sections → `financials/*`**
- 现状：akshare 新浪 `financial_abstract` + baostock 季度 `profit`/`growth`（兜底）；无结构化指标树。
- fuyao：`financials/indicators`（五能力块：growth/profitability/solvency/operation/cash-flow，带
  `index_id` 指标 id，例如 `index_weighted_avg_roe`、`sale_gross_margin`）；三类报表单只 + 批量（≤10，
  `annual`/`quarterly`，`limit 1..20` 或 `start+end` ≤10 年）且带 `report_date_ms`/`period_end_ms`/`currency`。
- 判据：官方、结构化、报表与指标同一来源；现链是两份不同来源拼接（新浪摘要 + baostock 季度）。
- 堵点：`get_fundamentals` 是 `{section: 原始记录}` 透传契约（ADR 0005/0022 §5），换承载会改 section
  形状；`financials/indicators` 的 `index_id` 全集未与现 sections 做映射。
- **建议答案**：**替换财务 sections**（不落库，后向兼容可以新 section 名共存）；**估值序列保留百度**
  （fuyao 只有最新快照）。

**A4「后备源」替换：`lhb_basic` 历史 THS 网页主采/后备 → fuyao 官方 REST（一年窗口内）**
- 这一项**不是换主源**，而是把现役「脆弱的网页抓取后备」换成官方 REST：`lhb_ths_adapter.py` 直调
  `data.10jqka.com.cn/ifmarket/lhbggxq/report/{date}/` 解析 HTML，每日期 1 请求 + 日期间 20 秒退避 + 封禁
  停止；该路径是深市历史主采、沪市/北交所 `--fallback ths` 的唯一后备；20261001 已实测 `partial_error`
  （`lhb_yyb_most` 同宿主抓取失败）。
- fuyao：`dragon-tiger-list`（`date` 一年内，`stock_items` 含 `net_value/net_rate/buy_value/sell_value/
  amount/limit_reason/range_days/org_*` 与游资聚合 `hot_money_items`）+ `dragon-tiger-stock-institution`
  （单只 + `range_days=1|3`，含 `buy_departments[]/sell_departments[]`）。
- 判据：**官方、结构化、有 `request_id` 与错误码（可归因）；网页抓取无契约、可能被风控、且历史上已经挂过**。
  口径是「同花顺聚合口径」，不能冒充交易所官方行（主源判定仍是 C，见 §3.2 B4）。
- **建议答案**：后备源换为 fuyao（限一年窗口、显式 `--fallback fuyao`）；窗口外（更早日期）保持现状
  「交易所官方补缺 + 失败即披露」，不伪造。

### 3.2 B —— 灾备（保持现主源，fuyao 只作显式降级或旁证）

**B1 `index_daily`（近 5 年窗口内）**：库内长史是「1990 起」级别的，fuyao 指数历史只有**近 5 个自然年
滚动下界**（且无 `adjust` 语义，响应 `adjust=null`）。做灾备的合法形态是：腾讯/baostock 连接级失败且目标日在
5 年窗口内时，`--fallback fuyao` 补行并标 source；窗口外不降级、只报错。各指数均要按 `thscode`
显式传（`000688.SH`）。**不建议默认进链**：窗口随查询日滚动，链的可用区间不稳定。

**B2 `market_indices`（快照面）**：`market_indices` 现 13 列里 fuyao 能填 `latest_price/change_percent/
change_amount/volume/amount/amplitude/high/low/open/pre_close`，**填不了 `volume_ratio`（量比）**；并且
`data.timestamp` 是响应时刻而非行情日期，`trade_date` 必须取本地日历，不能照搬「API 报告优先」防线
（#78 / ADR 0007 的拒绝语义要重写为「本地日历判定」）。降级时必须把 `volume_ratio` 置 NULL 并披露——否则
SEPA 的量比列会静默变缺。

**B3 `stock_qfq_event` 事后旁证**：`corporate-actions/adjustment-factors` 只给 `dividend_per_share/
per_share_bonus`、不返回 `event_type/record_date/adjust_factor`，dump 另含 `allotment_ratio/
allotment_price`；差额法 ≠ 乘数法。合法用途只有一个：**事后比对「同期有无分红/送转事件」以检测漏登记**
（2026-12-18 已对 600519 做过一次，`ex_date=2026-12-18`、`dividend_per_share=25.6` 与库内自洽）。不得用它
写 `stock_qfq_event` 行、不得参与重锚。

**B4 `lhb_basic`/`lhb_stock_detail`（一年窗口内）**：官方主源是原始披露且不受一年限制；fuyao 只作交易所
官方连接级失败时的**显式降级**，且降级行必须标 `source='fuyao'`（现表无 source 列 → 只能进台账 detail，
**这个限制要在降级设计里拍板**）；`range_days=3` 区间口径与单日行不能混写；金额元→万元（ADR 0006）；
`change_ratio` 为小数比例。席位明细只能到「席位 ID + 名称索引 + 机构聚合」级，不能当交易所席位的
`buy_amount/sell_amount/net_buy_amount` 逐行等价值。

**B5 交易日历（近一年校验）** 与 **`lhb_yyb_*` 的可靠性问题**：
- 日历：`calendar/trading-days` 无入参、固定 `[今日-1年, 今日]` → 不能替代 `_MARKET_CLOSURES` 长表，
  但可做**近一年机器可读回归校对**（零写入，一次性对拍）。
- `lhb_yyb_capital`/`lhb_yyb_most`（#19/#20）是 akshare 直调 `data.10jqka.com.cn`，已实测挂过
  （`partial_error`）。fuyao **没有**对应的「当前累计榜」端点 → **换不了**；这两个表的真实问题是「可靠性
  靠弱网页源 + 错过时点不可回补」，处置选项（重试/告警/接受缺口/新立项用官方营业部历史端点）留在 §6 的
  D 项，不属于本次替换。**不要把「营业部历史/经典战绩端点存在」误读成「可以换 yyb 两榜」。**

### 3.3 C —— 不可替换（四类理由，逐项）

1. **口径不同**（不能当同一事实）
   - `stock_daily_qfq`：fuyao `adjust=forward` 是**差额法**（2026-12-18 实测 600519 在 35 根上「未复权 −
     前复权」恒为 25.6 元除息额），本仓库是 baostock `foreAdjustFactor` **乘数法**（ADR 0021）；且
     `backward` **连量额一起改**（12-18 实测 `volume` 269,096 vs 未复权 1,498,610）→ 不可用于任何对账。
     「换源」等于重做复权模型（新 ADR），不在本评估范围。
   - `market_boards` / `sw_board_valuation` / `sw_industry_class` / `sw_industry_meta`：申万分类体系与同花顺
     分类体系（`881xxx/884xxx/885xxx/886xxx/882xxx/883xxx` 共 848 条）不可互换；`market_boards` 唯一键
     `(trade_date, board_type, board_name)` **不含 source** → 复用 `industry_l1/l2` 会被 `ON CONFLICT DO UPDATE`
     静默覆盖申万行，复用 `industry/concept` 会覆盖 ADR 0013 只读留档的东财行。同花顺指数还缺
     涨跌家数/领涨股/量比/换手率/均价（见未入库调研）。
   - `lhb_basic` 主源：交易所官方是**原始披露**（席位明细自算 buy/sell/net、`total=buy+sell`、无一年限制）；
     fuyao 是聚合口径 + 一年窗口。
   - `zt_pool` 的 ST 口径已经因换源变化（官方池含 ST；20261218 zt/dt 差 7/8 只全部由 ST 解释，炸板率
     25.37%→22.97%）→ 旧源历史行不可用新源「修正」。
2. **深度不够**
   - `index_daily` 全历史（1990 起）、交易日历、`zt_pool` 一年窗口外历史、龙虎榜一年窗口外历史、K 线单请求
     ≤10 年（`10 × 365.25` 天，3652 可/3653 不可）、A 股公开 K 线只有 `1d`（无 5m/分钟 → 现有 `interval`
     枚举也只有一个）。
3. **字段面不够**
   - `market_snapshot`：fuyao 缺总/流通市值、换手率、振幅、量比、名称（PE/PB 要另调 `valuations/snapshot`，
     ≤100 token/次且只给最新）；竞价快照的 `float_market_cap` 覆盖不到全市场且属另一时间语义。
   - `market_indices`：量比无源。
   - `stock_daily_raw` 的六列无源（见 A2）。
4. **本地事实 / 无对应端点 / 不可用**
   - `strong_stocks`、`lhb_stock_statistic`（本地派生，输入为 qfq + zt_pool / lhb_basic）。
   - `qfq_backfill_commit`、`collection_log`（本地系统记录，只能备份恢复）。
   - `conclusions`（业务产物，agent 文本不会从证券上游回来）。
   - `news_items`（妙想 `mx_search` 问句搜索 + 主体关联；fuyao 资讯域无 MCP，`news/events/search` 端内不可调）。
   - `hot_pool`（fuyao 是唯一源 → 没有「替换」问题，但**过去时点不可回补**，历史行只能靠本地持续采集积累；
     当前 200 行是 `snap_date=20261219` 周六的一张周末榜）。
   - 端内专用 13 个端点：`capital-flow/*`（资金流）、`high-frequency/*`、`chip-shape-*`（筹码）、
     `turnover-prediction-snapshot`、`a-share-index/capital-flow/intraday`、`baseinfo/new-concepts`、
     `fund/etf-flow/net-inflow-historical`、`futures/fundamentals/indicators-historical`、`news/events/search`
     —— 明确「API Key 不赋予端内专用能力的调用权限」；分钟 K / tick / Level-2 / 港美股行情 / 研报原文
     不在公开范围。列在这里只为消除「它文档里有这个端点所以能接」的误读。

---

## 4. 已落库数据里「只能备份恢复」的清单（与替换无关，但属于「不可替换」）

即使换了主源，下面这些**也已经不能从任何上游重新取得**（参见 `docs/database-dictionary.md` §3 与
`collection_log` 只读结果）：

- `collection_log`（89,373 行，append-only，故意非幂等）、`qfq_backfill_commit`（5,300 行，run_id 绑定）、
  `conclusions`（4 行）。
- `hot_pool`（200 行；当前榜无历史端点，只能靠每一天自己在那跑）。
- `lhb_yyb_capital`（120 行 / 2 日）、`lhb_yyb_most`（76 行 / 1 `fetch_date`）：接口无日期参数、仅取当前，
  错过时点就没了。
- `market_snapshot`（16,748 行 / 3 交易日，`source=tencent`）与 `market_indices`（14 行）：仅取当前。
- `market_boards` 的 **current 行**（`source=NULL`，20261218 的 155 行；由 `BOARD_FIELDS` 通用 upsert，字段集
  不含 source）与 `market_boards` trend 行不同：前者只代表采集时刻截面。
- `stock_list` 的历史版本（无业务日期轴，upsert 不删除缺席代码）。
- `stock_daily_qfq` 的 `upstream_qfq`（13,033,777 行）与 `local_reanchor`（35,939 行）是特定锚与重锚路径的
  产物；用 baostock 重抓会**重锚**（不是同一张表）。
- `stock_daily_raw` 的第一行是 20261207（冻结边界），之前没有 raw 行；`stock_qfq_event` 76 行只覆盖
  20261207–20261218（10 个日期），而 `local_reanchor` 最早行是 20120104 → **2026-12 之前的重锚行在
  本库没有事件日账依据**（字典也标了这是既有事实，不是本次引入）。

这些不是「fuyao 抢不走的」，而是「**任何上游都重建不了**」；它们的保护手段只有 `restore-backup` /
`restore-verify`（#221 已验收）。

---

## 5. 未验证项与最小验证方法（不得当结论）

| # | 未验证项 | 现状与依据 | 最小验证（不写库、串行低频） |
| --- | --- | --- | --- |
| V1 | 限流数值（秒限额/日额度/并发） | 官方文档只有 `429 + code=4001` 与 `rate_limited`/`daily_limited` 语义，**无任何数字**；2026-12-18 两轮约 90 次、2026-12-19 的 13 次串行请求均未撞限（单样本，不外推） | 不要专门「压测」；在真实采集（`zt_pool`/`hot_pool`）的既有串行 0.5s 前提下记录 `request_id`/耗时/错误就够 |
| V2 | dump 更新时点（是否 T-1、几点生成） | 只观测到 1 次：`generated-at=2026-12-17T16:00+08`（2026-12-18 12:58 取到） | 连续 ≥5 个交易日、每日 1 次 `download-url`（3 请求/日）记录 `generated-at` 与最新日期 |
| V3 | `daily-k` 全量行数/10 年起点/全历史一致性 | 文档 ~945 万行；本轮只核了 1 个交日、5,218 只 | 一次 Range GET 估体积 + 解析后统计行数/日期范围；抽 1 票对拍 10 年窗口的首末行 |
| V4 | `meta/tickers/list` vs 现 `stock_list` 集合差 | 库内 5,583（baostock 5,224 + akshare 359 `920xxx`）；三个 Universe（清单 5,583 / 行业字典 5,934 / qfq 5,226）不等 | 1–2 个 `tickers/list` 请求（`asset_type=a-share`，`limit=10000` + 翻页）做集合差 + `thscode` 映射对比 |
| V5 | `financials/indicators` 的 `index_id` 全集 vs 现 `get_fundamentals` sections | 未做映射 | 只读对比 1 只代表股（如 600519）的单 `report` 响应与现 tools 响应字段名 |
| V6 | 龙虎榜 fuyao 与交易所官方同日口径（净额/口径/`range_days`） | 未对拍 | 选 1–3 个交易日（其中含 1 个深市历史 THS 后备日），逐股对 `net_value/buy_value/sell_value`（元→万元） |
| V7 | 指数 5 年窗口下界行为 | 文档写「按查询日向前滚动 5 年当地零点」；库内 7 指数只有 000001 等价这 5 年窗口 | 1 个指数 + 1 个目标日，对比 `index_daily` 同口径行 |
| V8 | 复权因子推导公式 | 文档**未写**因子公式（只给 `dividend_per_share/per_share_bonus/allotment_*`） | 不在本阶段；如需考虑对接 qfq 模型，先做 1 票差异复现（先确认「差额法 vs 乘数法」能否等价，预期不等价） |
| V9 | 数据授权条款（落库与再分发） | 官方仓库 MIT 仅代码许可；未见数据条款原文 | 由用户/法务确认（合规前置项） |
| V10 | 文档自相矛盾点（错误码） | `2004` 通用表 = 「当前凭据未获该能力授权」，`market-dumps.md` 却写「2002/2004 认证失败」；`2002`/`4040` 只出现在 dumps 页；`2001`（无认证）vs `2003`（Key 无效/无权限） | 以实际响应为准，先只写 `2003`/`4001`/`2004` 分支 |

---

## 6. 待用户拍板项（实施阻断）

> 每条都有「我建议的答案」，已在对应 issue 评论里展开；未拍板前不实施、不写入生产。

- **D1 `stock_daily_raw` 是否换主源到 fuyao dump**（涉及六列来源与停牌行语义 → 需新 ADR；建议先灾备 + 对拍，
  暂不换主源，六列问题未解）。
- **D2 `stock_list` 是否换主源并把 `list_date/end_date` 落新列**（schema 变更）。
- **D3 `get_fundamentals` 财务 sections 是否换 fuyao**（估值序列保留百度）。
- **D4 `lhb` 历史 basic 后备源是否从 THS 网页换成 fuyao 官方 REST**（一年窗口；窗口外不降级）。
- **D5 是否引入同花顺行业/概念板块作为新 `board_type`**（触 ADR 0013 概念维度永久退役 → 需新 ADR + 新证据；
  `region`/`tszs` 是新类别，从未纳入过）。
- **D6 灾备接线形态**：`--fallback fuyao` 手工显式开关 vs 自动链末位（限流数值未知前，**建议显式开关**，且不进
  「自动 fallback 链」）。

## 7. 引用

- 官方端点契约：`Hithink-Tech-Org/Financial-API` `main` @ `ebf0d04`，`docs/api/**`、`docs/mcp.md`、`AGENTS.md`
  （2026-12-18 快照 2026.12.18.2）；128 个 GET 端点、13 个端内专用、限流无数字。
- 同仓库既有实测：`docs/research/2026-12-18-fuyao-hithink-finance-api.md`、
  `docs/research/2026-12-19-ths-hot-list-fuyao-api.md`、ADR 0024、ADR 0025。
- 决策：ADR 0006（万元）、0007（三态错误）、0008（股）、0012/0013（zt_pool 历史承载 / 概念退役）、
  0019（baostock 租约与日预算）、0020（申万发布 vs 自算）、0021（raw/qfq/事件重锚）、0022（CLI 写 / MCP 只读）。
- 库内只读盘点：2026-12-19 15:06–15:08 UTC，`qstock_prod` 只读会话（`default_transaction_read_only=on`，
  未记录 DSN/用户名，零写入）。
