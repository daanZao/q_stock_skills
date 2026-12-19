# fuyao（同花顺官方数据服务）A 股域端点全量清点 → 「它有我们没有」差集清单

- **Issue**：#306（Part of #305）「研究：fuyao A 股域端点全量清点 → 「它有我们没有」差集清单（排除港股/基金）」
- **日期**：2026-12-20（本机时间；一手取数时点见 §5）
- **范围**：fuyao.aicubes.cn 的 **A 股域**（`/api/a-share/**`、`/api/a-share-index/**`、`/api/meta/**`、`/api/dump/market-dumps/**`、`/api/news/**`）——即 issue 列的「股票、指数、板块/行业、特色数据/龙虎榜、参考与基础数据、日历、资讯/事件」。
- **排除**：fund / futures / options / 港股 域（不进候选，不进计数）；端内专用 / 无公开接入只留一行汇总计数（文档正文写「暂未开放外部接入」「不作为端外接入入口」；**注意：本次抓取的 `llms-full.txt` 全文无 `2004` 这个码**，见 §1.4）。
- **非目标**：不评估「该不该引入」、不做客观性分级、不设计落库方案（属 Spec 票）；不做替换/灾备分级（#295 的范围）。
- **落点**：本文件为调研正文（由主代理落到 `docs/research/2026-12-19-fuyao-increment-inventory.md`）。**未改任何仓库文件、未发任何 `/api/**` 上游请求、未写库、未 commit。**

---

## 0. 结论摘要与计数

| 指标 | 计数 | 说明 |
|---|---|---|
| A 股域**全清单**（本次穷举到的数据面/端点行） | **64** | 61 个 有契约正文的端点 + 3 个 market-dumps 下载端点；每个端点一行，见 §2 |
| ↳ 公开可接（REST，文档正文未标「暂未开放外部接入」） | **53** | 其中 41 个另有公开 MCP Tool（a-share-mcp 33 + a-share-index-mcp 6 + meta-mcp 2） |
| ↳ 端内专用 / 无公开接入（「暂未开放外部接入」「不作为端外接入入口」） | **11** | 只做汇总计数（§1.4），不列候选 |
| ↳ 已在 MCP 清单但标「敬请期待」（未发布） | **2** | `get_a_share_index_overview`、`get_a_share_stock_basics`，无 REST 路径，见 §4 |

**差集三档（对 53 个公开端点，互斥、全覆盖 = 53）**

| 档 | 计数 | 含义 |
|---|---|---|
| ✅ **已有** | **27** | 库内现役 23 表或现役非表数据面（`get_fundamentals` 透传 / 交易日历）承载**同一业务语义**（字段面/口径可以不等价，逐条记差异） |
| 🔁 **可派生** | **5** | 能由现役表**本地算出来**（不是 fuyao 独有事实）；每条写清「由哪些现役表 + 哪些字段」。同花顺口径疑点见 §3.2 |
| 🆕 **完全没有** | **21** | 库内没有任何表/数据面、也无法由现役表现地算出；逐条列候选 |

**三条最硬的结论**

1. **fuyao A 股域的「我们有」覆盖面已经不低**：53 个公开端点里 27 个与现役 23 表/非表面同语义（覆盖行情、复权、报表、日历、指数、涨跌停三池、热榜、龙虎榜、估值、标的清单）。真正的缺口集中在 **4 个簇**：资讯域（8 个端点全空）、集合竞价（4 个端点全空）、同花顺板块体系（3 个端点全空）、异动/监控/营业部（5 个端点全空）+ A 股打新日历（1 个）。
2. **缺口的「不可替代性」按深度递减**：资讯域是**流式游标 + 结构化解读**（快讯 `seq` 游标、公告 `ctime` 游标、公告 `summary`/`monthly_report_interpretation` 结构化 findings、`important_flag`/`pinned_flag` 专题），库内 `news_items` 是妙想 `mx_search` 问句驱动的**当前搜索结果**（字典 §4.4：同问句不保证同集合，无法恢复未曾搜到的资讯），二者不是语义等价的补救关系；集合竞价快照/机会（`auction_price`/`auction_unmatched`/`bid_amount`/`warn_type`）是**竞价时点专属事实**，日线永远算不出来。
3. **「🔁可派生」只有 5 条，而且全部带口径疑点**：连板天梯 / 涨停强度统计可由 `zt_pool` 派生、历史热股榜 / 排名走势可由 `hot_pool` 逐日积累、财务指标可由报表科目自算——但 `seal_nextday`、`sign_level`、`page_boards` 档位、`min_net_buy_amount` 档位这类字段是**上游自算或页面口径的主观分类**，不是原始事实（逐条写在 §3.2）。另外 **11 个端内专用端点**（资金流 `capital-flow/*`、高频动向 `high-frequency/*`、筹码形态 `chip-shape-*`、成交额预测、指数资金流、新增概念、资讯事件库）里「资金流/筹码/高频」恰好是**我们完全没有且最想有**的能力——但文档明写「该能力暂未开放外部接入」，**不得当作可接候选**（只计一行，§1.4）。

---

## 1. 一手来源、方法与覆盖边界

### 1.1 本次实际到手的一手来源（2026-12-20）

| 来源 | 抓取方法 | 结果 | 本次用途 |
|---|---|---|---|
| **全站文档聚合** `https://fuyao.aicubes.cn/llms-full.txt` | `curl -sS -m 60 … -o` | **HTTP 200，588,214 B，16,075 行**（耗时 0.78s） | **主证据**：§2 全清单的端点路径、字段名、参数、上限、历史深度、行号都取自本文件 |
| 官方仓库 `Hithink-Tech-Org/Financial-API` | ① `git clone --depth 1 https://github.com/Hithink-Tech-Org/Financial-API.git "$PI_SCRATCH_DIR/fin-api"` | **失败**：`fatal: unable to access '…': Recv failure: Operation timed out`（超时 240s 内未完成，已重试一次；会话内曾残留一个损坏的 `.git` 目录，已删除重建后仍超时） | — |
| 官方仓库（备选路径） | ② `gh api repos/Hithink-Tech-Org/Financial-API/git/trees/main?recursive=1` | **成功**：1,064 个 blob 路径落到 `$PI_SCRATCH_DIR/fin-api-tree.txt`；仓库 `default_branch=main`、`pushed_at=2026-12-18T09:20:58Z`、`size=16537` | 用于**交叉核对**「文档里到底有哪些 A 股域 api/mcp 文档文件」，不用于字段级引用 |
| 我们自己的基线 | `git show origin/research/ths-fuyao-source-triage:docs/research/2026-12-19-ths-fuyao-source-triage.md` | **成功**：332 行，落到 `$PI_SCRATCH_DIR/baseline-ths-fuyao-source-triage.md` | §2 非表数据面 + §3 三档映射的基线 |
| 库内现状/口径 | `docs/database-dictionary.md` §3（23 表速查）+ §4 明细（只读） | 23 表逐表含义/键/日期轴/字段来源 | §3「✅ 已有」的判据 |
| 既有参考（只读，不作为新事实来源） | `docs/research/2026-12-18-fuyao-hithink-finance-api.md`、`docs/research/2026-12-19-ths-hot-list-fuyao-api.md`；工作区未跟踪的 `docs/research/2026-12-19-ths-boards-market-boards-impact.md` | 只读验证 | 引用其**已实测**事实时标注意日期与来源文件（§4 的「已实测」列） |

**没有做**（本票禁止）：任何 `/api/**` 真实请求（本机无 `HITHINK_FINANCE_API_KEY`）、写库、读写生产库、改仓库文件、commit/push、发 issue 评论。

### 1.2 关键覆盖计数（可从 `llms-full.txt` 复核）

| 口径 | 数 | 依据 |
|---|---|---|
| `llms-full.txt` 里的唯一 `/api/…`、`/dump/…` 路径字符串 | 176 | `grep -ohE "/(api\|dump)/[a-z0-9/_/-]+" \| sort -u`（`all-paths.txt`） |
| 有完整契约正文（`GET /api/...` 单独成行）的端点块 | **126** | 按 `GET /api`/`GET /dump` 行分段计数 |
| ↳ A 股域端点块 | **61** | a-share 42 + news 9 + a-share-index 8 + meta 2 |
| ↳ 被排除的域（fund 35 + futures 21 + options 6 + hk-share 3） | **65** | 不进任何候选与计数 |
| 公开 MCP Tool（文档自称「当前公开文档收录 **101 个工具**」） | **101** ✓ | 去重后 103 个工具名，去掉 2 个「敬请期待」（`get_a_share_index_overview`、`get_a_share_stock_basics`）= **101**，与文档字面一致 |
| ↳ A 股域可用 MCP Tool | **41** | `fuyao-a-share-mcp` 33 + `fuyao-a-share-index-mcp` 6 + `fuyao-meta-mcp` 2 |
| 端内专用 / 无公开接入端点（issue 与官方仓库 docs 快照里称 `2004`） | 全站 **13** / A 股域 **11** | §1.4 |
| market-dumps 下载端点（无独立正文块，只在表里出现） | **3** | `llms-full.txt:784-786` |

### 1.3 「我们有」的基线口径（23 表现役 + 非表数据面）

`docs/database-dictionary.md` §3 的 23 张现役表：`index_daily`、`market_indices`、`market_snapshot`、`stock_daily_raw`、`stock_daily_qfq`、`stock_qfq_event`、`qfq_backfill_commit`、`market_boards`、`zt_pool`、`hot_pool`、`strong_stocks`、`sw_board_valuation`、`sw_industry_meta`、`sw_industry_class`、`lhb_basic`、`lhb_stock_detail`、`lhb_stock_statistic`、`lhb_yyb_capital`、`lhb_yyb_most`、`stock_list`、`news_items`、`conclusions`、`collection_log`。

非表数据面（`docs/research/2026-12-19-ths-fuyao-source-triage.md` §2「非表数据面(4)」）：
1. `get_fundamentals` 透传 —— 财务 sections（`financial_abstract` ＝ akshare 新浪财务摘要）＋ 估值 sections（`valuation` ＝ akshare 百度股市通估值日序列）；
2. MCP 共 **13 个工具**（`src/qstock_mcp/server.py`：`baostock_lock`、`query_daily_qfq`、`query_sw_board_daily`、`query_index_daily`、`query_snapshot`、`query_board_data`、`query_collection_log`、`get_fundamentals`、`mx_query`、`mx_search`、`query_news`、`save_conclusion`、`query_conclusions`）；
3. 交易日历 —— `qstock_core.utils.dates` 的 `_MARKET_CLOSURES` + 7/5 换算 + 上游报告（无独立表）；
4. 端内专用能力面（未接）。

### 1.4 端内专用 / 无公开接入—— 只计一行

文档在「接口总览」表或正文页显式写「仅供同花顺 AI 客户端使用，暂未开放外部接入 / 本页接口结构用于说明同花顺AI客户端内的数据契约，当前不作为端外接入入口」（`llms-full.txt:369,372,397,405,407,408,3120,3128,3425,3433,4090,4098,7432,7440,8506,8514,9188,9196,9887,9895,10176,10184,11699,11707`）。

**全站 13 个 · A 股域 11 个（不列候选、不进三档计数）**：
`/api/a-share/capital-flow/snapshot`、`/api/a-share/capital-flow/historical`、`/api/a-share/capital-flow/intraday`、`/api/a-share/high-frequency/historical`、`/api/a-share/high-frequency/intraday`、`/api/a-share-index/capital-flow/intraday`、`/api/a-share-index/baseinfo/new-concepts`、`/api/a-share/special-data/chip-shape-dates`、`/api/a-share/special-data/chip-shape-stocks`、`/api/a-share/special-data/turnover-prediction-snapshot`、`/api/news/events/search`；另 2 个在排除域：`/api/fund/etf-flow/net-inflow-historical`、`/api/futures/fundamentals/indicators-historical`。

> 注：这 11 个里，「资金流 `capital-flow/*`（超大/大/中/小单 三金额）」「高频动向 (`hf_direction`/`hf_participation`)」「筹码形态」「成交额预测」正是我们完全没有且能力价值最高的一类——**但文档明确「API Key 不赋予端内专用能力的调用权限」，不得当作可接候选**。


---

## 2. 全清单：fuyao A 股域端点 / 数据面（64 行）

**列含义**：`端点路径` —— 文档里逐字的路径（不含 `https://fuyao.aicubes.cn`）｜`数据域` —— 本次归类｜`字段面` —— **响应字段名逐字**（含 `data.` 层级前缀；`item[]` 内层字段已展开）｜`粒度`｜`历史深度` —— 文档写的年限/窗口（未写 = 「未标注」）｜`分页与批量上限`｜`MCP Tool`｜`接入态`｜`出处` —— `llms-full.txt` 行号（该端点的 `GET /api/...` 行）。

**排序**：公开端点在前（按路径），端内专用在后。

| 端点路径 | 数据域 | 字段面（逐字） | 粒度 | 历史深度（文档写） | 分页与批量上限 | MCP Tool | 接入态 | 出处 |
|---|---|---|---|---|---|---|---|---|
| `api/a-share-index/catalog/ths-index-list` | 指数·THS目录 | `timestamp`, `item[].thscode`, `item[].name` | 静态清单（当前） | 当前全量 | 单 tag 一次性全量，无分页参数 | get_a_share_index_catalog_ths_index_list | 公开 | `llms-full.txt:1882` |
| `api/a-share-index/constituents/ths-index-list-by-stock` | 指数·个股反查板块 | `data.item`, `data.item[].thscode`, `data.item[].index_list`, `data.item[].index_list[].thscode`, `data.item[].index_list[].name`, `data.item[].index_list[].type` | 当前截面 | 仅当前 | thscode 1–100 只个股；type 四类；无分页 | get_a_share_index_constituents_ths_index_list_by_stock | 公开 | `llms-full.txt:2130` |
| `api/a-share-index/constituents/ths-stock-list` | 指数·成分股 | `timestamp`, `item[].thscode`, `item[].ticker`, `item[].name` | 当前截面 | 仅当前（无生效日期轴） | 单指数（不接受逗号） | get_a_share_index_constituents_ths_stock_list | 公开 | `llms-full.txt:1944` |
| `api/a-share-index/prices/historical` | 指数·行情 | `date_ms`, `open_price`, `high_price`, `low_price`, `close_price`, `volume`, `turnover`（`data.adjust` 恒 `null`） | 日线 | 近 5 个自然年（自查询日滚动） | 单 thscode（不接受逗号）；interval 仅 1d；无 adjust、无 offset | get_a_share_index_prices_historical | 公开 | `llms-full.txt:2067` |
| `api/a-share-index/prices/historical-batch` | 指数·行情 | `interval`, `adjust`, `item`, `item[].thscode`, `item[].timestamp`, `item[].item` | 日线 | 近 5 个自然年（自查询日滚动） | thscodes ≤10（去重前计数）；仅 1d | get_a_share_index_prices_historical_batch | 公开 | `llms-full.txt:2211` |
| `api/a-share-index/prices/snapshot` | 指数·行情 | `thscode`, `ticker`, `last_price`, `price_change`, `price_change_ratio_pct`, `open_price`, `high_price`, `low_price`, `prev_price`, `volume`, `turnover`（文档：字段结构与 A 股行情快照 `PriceSnapshotItem` 一致） | 时点截面 | 仅当前 | thscodes 必传（不支持空入参枚举全量）；limit/offset 无效 | get_a_share_index_prices_snapshot | 公开 | `llms-full.txt:2007` |
| `api/a-share/auction/short-term-benchmark` | A股·集合竞价 | `timestamp`, `date`, `date_ms`, `item`, `thscode`, `ticker`, `name`, `auction_pct`, `tags` | 日 | 单 date，非交易日不自动回退 | date 单日 | get_a_share_auction_short_term_benchmark | 公开 | `llms-full.txt:3037` |
| `api/a-share/auction/snapshot` | A股·集合竞价 | `data.timestamp`, `data.auction_phase`, `data.data_status`, `data.total`, `data.item`, `thscode`, `ticker`, `name`, `auction_price`, `auction_pct`, `auction_volume`, `auction_amount`, `auction_unmatched`, `auction_turnover_pct`, `auction_yesterday_ratio_pct`, `auction_volume_ratio`, `pre_close_price`, `open_price`, `last_price`, `float_market_cap` | 时点（live/final 两阶段） | 仅当前/当日 | thscodes ≤100（去重前 token 数）；stage=live\|final | get_a_share_auction_snapshot | 公开 | `llms-full.txt:2950` |
| `api/a-share/calendar/trading-days` | A股·日历 | `timestamp`, `item`, `date_ms`, `date` | 日 | 单次 ≤10 个自然年；默认 [今日-1年, 今日] | start_date/end_date 成对提供；yyyyMMdd | get_a_share_calendar_trading_days | 公开 | `llms-full.txt:1785` |
| `api/a-share/corporate-actions/adjustment-factors` | A股·除复权 | `thscode`, `ticker`, `item`, `ex_date_ms`, `dividend_per_share`, `per_share_bonus` | 事件 | from/to 区间（文档未给最大跨度） | 单 thscode；from/to 为 YYYY-MM-DD 字符串 | get_a_share_corporate_actions_adjustment_factors | 公开 | `llms-full.txt:1011` |
| `api/a-share/financials/balance-sheets` | A股·财务报表 | `assets_total`, `total_current_assets`, `non_current_nets_total`, `cash`, `accounts_receivable`, `total_debt`, `holder_equity_total` | 报告期 | 同上 | 同上 | get_a_share_financials_balance_sheets | 公开 | `llms-full.txt:1353` |
| `api/a-share/financials/balance-sheets-batch` | A股·财务报表 | `item`, `item[].thscode`, `item[].timestamp`, `item[].item` | 报告期 | 同上 | thscodes ≤10 | get_a_share_financials_balance_sheets_batch | 公开 | `llms-full.txt:1595` |
| `api/a-share/financials/cash-flow-statements` | A股·财务报表 | `act_cash_flow_net`, `invest_cash_flow_net`, `financing_cash_flow_net`, `pay_fixed_assets_etc_cash`, `pay_dividends_profits_interest_cash`, `cash_equivalents_net_addition` | 报告期 | 同上 | 同上 | get_a_share_financials_cash_flow_statements | 公开 | `llms-full.txt:1427` |
| `api/a-share/financials/cash-flow-statements-batch` | A股·财务报表 | `item`, `item[].thscode`, `item[].timestamp`, `item[].item` | 报告期 | 同上 | thscodes ≤10 | get_a_share_financials_cash_flow_statements_batch | 公开 | `llms-full.txt:1684` |
| `api/a-share/financials/income-statements` | A股·财务报表 | `operating_income`, `operating_costs`, `operating_expenses`, `sales_fee`, `manage_fee`, `research_and_development_expenses`, `operating_profit`, `interest_expenses`, `profit_total`, `income_tax_expense`, `net_profit`, `parent_holder_net_profit`, `basic_eps` | 报告期（季度/年度） | limit 1..20 或 start/end ≤10 年 | 单 thscode（不接受逗号）；period=annual/quarterly；limit 默认 4 | get_a_share_financials_income_statements | 公开 | `llms-full.txt:1261` |
| `api/a-share/financials/income-statements-batch` | A股·财务报表 | `item`, `item[].thscode`, `item[].timestamp`, `item[].item` | 报告期 | limit 1..20 或 ≤10 自然年 | thscodes ≤10（去重前计数） | get_a_share_financials_income_statements_batch | 公开 | `llms-full.txt:1501` |
| `api/a-share/financials/indicators` | A股·财务指标 | `code`, `message`, `request_id`, `data.thscode`, `data.report`, `data.abilities[]`, `data.abilities[].ability`, `data.abilities[].indicators[]`, `data.abilities[].indicators[].index_id`, `data.abilities[].indicators[].value` | 报告期（yyyy-1..4） | 单报告期查询（report 必填） | 单 thscode；report 格式 yyyy-1/2/3/4 | get_a_share_financials_indicators | 公开 | `llms-full.txt:4184` |
| `api/a-share/ipo/calendar-list` | A股·打新 | `market`, `status`, `item`, `thscode`, `ticker`, `name`, `subscription_code`, `subscription_date`, `listing_date`, `issue_price` | 事件（发行日历） | 按 market+status 当前在册 | market=sh_sz\|bj；status=upcoming\|subscribable\|awaiting_listing | get_a_share_ipo_calendar_list | 公开 | `llms-full.txt:2408` |
| `api/a-share/prices/historical` | A股·行情 | `timestamp`, `item`, `date_ms`, `open_price`, `high_price`, `low_price`, `close_price`, `volume`, `turnover` | 日线 | 单请求窗口 ≤10 年（end-start>10年 → 1003） | 单 thscode（不接受逗号）；interval 仅 1d；无 offset | get_a_share_prices_historical | 公开 | `llms-full.txt:597` |
| `api/a-share/prices/historical-batch` | A股·行情 | `interval`, `adjust`, `item`, `item[].thscode`, `item[].timestamp`, `item[].item` | 日/周/月线 | 窗口 ≤10 自然年 | thscodes ≤10（去重前计数）；interval 1d/1w/1mo | get_a_share_prices_historical_batch | 公开 | `llms-full.txt:670` |
| `api/a-share/prices/snapshot` | A股·行情 | `timestamp`, `total`, `item`, `thscode`, `ticker`, `last_price`, `price_change`, `price_change_ratio_pct`, `open_price`, `high_price`, `low_price`, `prev_price`, `volume`, `turnover` | 时点截面 | 仅当前 | thscodes 数组不分页；省略时 limit 默认 100、offset 默认 0 | get_a_share_prices_snapshot | 公开 | `llms-full.txt:507` |
| `api/a-share/special-data/abnormal-monitor-list` | 特色·异动监控 | `item`, `pagination`, `pagination.page`, `pagination.size`, `pagination.total`, `pagination.has_next`, `thscode`, `name`, `start_date_ms`, `end_date_ms`, `monitor_type`, `monitor_label`, `page`, `size`, `total`, `has_next` | 区间（start/end 日期） | current / history 两态，来源范围未给数字 | state=current/history；page/size（1..30，默认 30） | get_a_share_special_data_abnormal_monitor_list | 公开 | `llms-full.txt:2492` |
| `api/a-share/special-data/anomaly-analysis-list` | 特色·异动原因 | `timestamp`, `item`, `stock_name`, `analysis_content`, `keyword_list`, `thscode`, `tag_name` | 日（当日） | 当日快照 | tag_codes 可选过滤；不提供 MCP | —（不提供 MCP） | 公开 | `llms-full.txt:2604` |
| `api/a-share/special-data/anomaly-analysis-stock` | 特色·异动原因 | `stock_name`, `analysis_content`, `keyword_list`, `thscode`, `tag_name`（文档：与个股异动原因列表一致） | 日（当日） | 当日快照 | thscodes 去重前 ≤50 | get_a_share_special_data_anomaly_analysis_stock | 公开 | `llms-full.txt:2687` |
| `api/a-share/special-data/auction-opportunity-dates` | 特色·竞价机会 | `timestamp`, `source_updated_at`, `dates`, `latest_date` | 日历（可用交易日） | 由源日期集合决定 | 无入参；无分页 | get_a_share_special_data_auction_opportunity_dates | 公开 | `llms-full.txt:2878` |
| `api/a-share/special-data/auction-stock-opportunities` | 特色·竞价机会 | `timestamp`, `trade_date`, `mode`, `item`, `pagination`, `pagination.page`, `pagination.size`, `pagination.total`, `pagination.has_next`, `thscode`, `ticker`, `name`, `warn_type`, `warn_name`, `warn_timestamp`, `bid_price`, `bid_change_ratio`, `bid_amount`, `previous_amount`, `bid_volume`, `previous_volume`, `explain`, `grade`, `related_block`, `page`, `size`, `total`, `has_next` | 事件（一股多条） | 由 auction-opportunity-dates 暴露可用日期 | date+warn_types+market+exclude_st+thscodes+sort_by+sort_order+page+size | get_a_share_special_data_auction_stock_opportunities | 公开 | `llms-full.txt:2760` |
| `api/a-share/special-data/dragon-tiger-department-classic-record` | 特色·营业部 | `department_id`, `department_name`, `organization_id`, `classic_record`, `thscode`, `name`, `board_pattern` | 静态（营业部身份 + 一条代表战绩） | 未标注 | 单 department_id | get_a_share_special_data_dragon_tiger_department_classic_record | 公开 | `llms-full.txt:3731` |
| `api/a-share/special-data/dragon-tiger-department-history` | 特色·营业部 | `item`, `pagination`, `pagination.page`, `pagination.size`, `pagination.total`, `pagination.has_next`, `thscode`, `name`, `trade_date`, `change_ratio`, `net_buy_amount`, `rank_type`, `page`, `size`, `total`, `has_next` | 日（历史上榜记录） | 未标注年限 | department_id + page/size + min_net_buy_amount + sort_field/sort_dir | get_a_share_special_data_dragon_tiger_department_history | 公开 | `llms-full.txt:3797` |
| `api/a-share/special-data/dragon-tiger-list` | 特色·龙虎榜 | `timestamp`, `board_type`, `trade_date`, `count`, `stock_count`, `stock_items`, `hot_money_items`, `thscode`, `ticker`, `name`, `concept_list`, `concept_list[].name`, `change`, `net_value`, `net_rate`, `hot_rank`, `buy_value`, `sell_value`, `limit_reason`, `range_days`, `org_net_value`, `org_net_rate`, `org_buy_num`, `org_sell_num`, `amount`, `hot_money_net_value`, `hot_money_net_rate`, `hot_money_item_net_value`, `hot_money_item_net_rate`, `buying`, `rows` | 日 | date 仅支持一年内 | board_type=all/org/hot_money；固定返回全量不分页 | get_a_share_special_data_dragon_tiger_list | 公开 | `llms-full.txt:3594` |
| `api/a-share/special-data/dragon-tiger-stock-institution` | 特色·龙虎榜机构 | `thscode`, `trade_date`, `item`, `range_days`, `start_date`, `end_date`, `org_buy_value`, `org_sell_value`, `org_net_value`, `org_buy_num`, `org_sell_num`, `org_net_rate`, `buy_departments[]`, `sell_departments[]` | 日 / 区间（range_days） | date 查询范围为一年 | 单 thscode + date；range_days 1\|3 | get_a_share_special_data_dragon_tiger_stock_institution | 公开 | `llms-full.txt:3899` |
| `api/a-share/special-data/hot-stock-list` | 特色·热榜 | `thscode`, `ticker`, `name`, `rank`, `heat`, `rank_change`, `rank_trend`（文档：响应结构与飙升榜一致） | 时点榜单（24h / 小时级） | 仅当前榜 | period=day/hour；limit 1..100 默认 30 | get_a_share_special_data_hot_stock_list | 公开 | `llms-full.txt:8977` |
| `api/a-share/special-data/hot-stock-list-history` | 特色·热榜历史 | `date`, `date_ms`, `item`, `thscode`, `ticker`, `name`, `rank` | 日（自然日） | 仅一年内 | date 必填；无分页 | get_a_share_special_data_hot_stock_list_history | 公开 | `llms-full.txt:9033` |
| `api/a-share/special-data/hot-stock-rank-trend` | 特色·热榜个股走势 | `timestamp`, `item`, `thscode`, `ticker`, `date`, `date_ms`, `rank` | 日序列 | 窗口与日期均限一年内 | 单 thscode；start_date/end_date | get_a_share_special_data_hot_stock_rank_trend | 公开 | `llms-full.txt:9102` |
| `api/a-share/special-data/limit-break-pool` | 特色·炸板池 | `thscode`, `ticker`, `name`, `last_price`, `price_change_ratio_pct`, `open_times`, `first_seal_time`, `last_seal_time`, `turnover_ratio_pct`, `turnover` | 日 | 同上 | date_ms + page/size + sort | get_a_share_special_data_limit_break_pool | 公开 | `llms-full.txt:9560` |
| `api/a-share/special-data/limit-down-pool` | 特色·跌停池 | `thscode`, `ticker`, `name`, `last_price`, `price_change_ratio_pct`, `first_limit_time`, `last_limit_time`, `turnover_ratio_pct` | 日 | 同上 | date_ms + page/size + sort | get_a_share_special_data_limit_down_pool | 公开 | `llms-full.txt:9481` |
| `api/a-share/special-data/limit-up-ladder` | 特色·连板天梯 | `timestamp`, `window`, `item`, `length`, `date_list`, `board_caps`, `thscode`, `ticker`, `name`, `board_num`, `seal_nextday`, `sign_level` | 日×30交易日矩阵 | 近 30 个交易日 | 无入参、无分页 | get_a_share_special_data_limit_up_ladder | 公开 | `llms-full.txt:9643` |
| `api/a-share/special-data/limit-up-pool` | 特色·涨停池 | `timestamp`, `pagination`, `item`, `total`, `pages`, `size`, `page`, `thscode`, `ticker`, `name`, `is_st`, `is_new`, `last_price`, `price_change_ratio_pct`, `limit_up_time`, `limit_up_reason`, `continue_day_text`, `continue_day_cnt`, `seal_money`, `max_seal_money`, `open_times` | 日（交易日） | 仅「今日 −1 年」滚动窗口（库内字典记载实测 2025-12-18 可取 / 2025-12-01 → 1002） | date_ms + page/size + sort_field/sort_dir；固定取全部连板与 main,chinext,ssestar,north | get_a_share_special_data_limit_up_pool | 公开 | `llms-full.txt:9372` |
| `api/a-share/special-data/limit-up-statistics` | 特色·涨停强度 | `timestamp`, `trade_date`, `seal_rate`, `open_stock_count`, `limit_up_stock_count`, `touched_limit_up_stock_count`, `page_boards`, `exact_boards`, `board_level`, `stock_count`, `promotion_rate`, `board_num` | 日 | 单 date | date 单日；无分页 | get_a_share_special_data_limit_up_statistics | 公开 | `llms-full.txt:9759` |
| `api/a-share/special-data/skyrocket-list` | 特色·飙升榜 | `timestamp`, `item`, `thscode`, `ticker`, `name`, `rank`, `heat`, `rank_change`, `rank_trend` | 时点榜单（日榜/小时榜） | 仅当前榜 | period=day/hour；limit 1..100 默认 30 | get_a_share_special_data_skyrocket_list | 公开 | `llms-full.txt:8904` |
| `api/a-share/valuations/snapshot` | A股·估值 | `code`, `message`, `request_id`, `data.timestamp`, `data.total`, `data.item`, `data.item[].thscode`, `data.item[].ticker`, `data.item[].name`, `data.item[].pe_ttm`, `data.item[].pe_mrq`, `data.item[].pb_mrq`, `data.item[].ps_ttm`, `data.item[].pcf_ttm` | 时点截面 | 仅最新（不提供历史估值） | thscodes ≤100（默认最多 100 个原始 token） | get_a_share_valuations_snapshot | 公开 | `llms-full.txt:11790` |
| `api/dump/market-dumps/adjustment-factors/download-url` | A股·全市场dump | （Parquet 列：`thscode`,`currency`,`interval`,`adjusted`,`date_ms`,`open_price`,`high_price`,`low_price`,`close_price`,`volume`,`turnover`；复权因子 dump 列：`thscode`,`ticker`,`ex_date_ms`,`dividend_per_share`,`per_share_bonus`,`allotment_ratio`,`allotment_price`,`currency`） | 事件流 | 全量事件 | 整库 Parquet 单次预签名链接 | —(无MCP) | 公开 | `llms-full.txt:L786（表行）` |
| `api/dump/market-dumps/daily-k-10d/download-url` | A股·全市场dump | （Parquet 列：`thscode`,`currency`,`interval`,`adjusted`,`date_ms`,`open_price`,`high_price`,`low_price`,`close_price`,`volume`,`turnover`；复权因子 dump 列：`thscode`,`ticker`,`ex_date_ms`,`dividend_per_share`,`per_share_bonus`,`allotment_ratio`,`allotment_price`,`currency`） | 日线批量 | 最近 10 个交易日 | 整库 Parquet 单次预签名链接 | —(无MCP) | 公开 | `llms-full.txt:L786（表行）` |
| `api/dump/market-dumps/daily-k/download-url` | A股·全市场dump | （Parquet 列：`thscode`,`currency`,`interval`,`adjusted`,`date_ms`,`open_price`,`high_price`,`low_price`,`close_price`,`volume`,`turnover`；复权因子 dump 列：`thscode`,`ticker`,`ex_date_ms`,`dividend_per_share`,`per_share_bonus`,`allotment_ratio`,`allotment_price`,`currency`） | 日线批量 | 最近约 10 年（years=10） | 整库 Parquet 单次预签名链接 | —(无MCP) | 公开 | `llms-full.txt:L786（表行）` |
| `api/meta/tickers/list` | 元信息·标的列表 | `timestamp`, `item`, `thscode`, `ticker`, `name`, `exchange`, `asset_type`, `currency`, `list_date`, `end_date`, `last_trade_date`, `last_delivery_date`, `period`, `fiscal_year`, `fiscal_period`, `report_date_ms`, `period_end_ms` | 静态（当前代码表） | 当前 | limit 最大 10000，默认 1000；offset 分页 | get_meta_tickers_list | 公开 | `llms-full.txt:1107` |
| `api/meta/tickers/search` | 元信息·标的检索 | `timestamp`, `item`, `thscode`, `ticker`, `name`, `exchange`, `asset_type`, `currency`, `list_date`, `end_date`, `last_trade_date`, `last_delivery_date` | 静态（当前代码表） | 当前 | q/exchange/asset_type/limit | get_meta_tickers_search | 公开 | `llms-full.txt:897` |
| `api/news/anomaly/analysis` | 资讯·异动解读 | `items`, `items[].analysis_id`, `items[].domain`, `items[].analysis_content`, `items[].key_word_list`, `items[].anomaly_type`, `items[].tag_code`, `items[].tag_name`, `items[].link_url`, `items[].create_time`, `items[].last_anomaly_time`, `items[].first_publish_time`, `items[].tag_code_update_time`, `was_truncated` | 事件（按日期区间） | 按查询区间，建议 1–3 天分段 | begin_date/end_date/thscode | —（资讯域无 MCP） | 公开 | `llms-full.txt:9999` |
| `api/news/article/detail` | 资讯·详情 | `encoded_seq`, `title`, `author`, `summary`, `content`, `source`, `publish_time_ms`, `is_kuaixun` | 单篇 | — | encoded_seq 单路径段 | —（资讯域无 MCP） | 公开 | `llms-full.txt:10093` |
| `api/news/flash/list` | 资讯·快讯 | `items`, `items[].id`, `items[].seq`, `items[].title`, `items[].encoded_url`, `items[].summary`, `items[].tags`, `items[].tags[].id`, `items[].tags[].name`, `items[].type`, `items[].create_time_ms`, `items[].update_time_ms`, `items[].pic_url` | 流式（seq 游标） | 沿历史逐页向前 | tag_id + seq 游标 | —（资讯域无 MCP） | 公开 | `llms-full.txt:10440` |
| `api/news/flash/refresh` | 资讯·快讯增量 | `items`, `items[].id`, `items[].seq`, `items[].title`, `items[].encoded_url`, `items[].summary`, `items[].tags`, `items[].tags[].id`, `items[].tags[].name`, `items[].type`, `items[].create_time_ms`, `items[].update_time_ms`, `items[].pic_url` | 流式（seq+create_time_ms 增量） | 仅增量 | tag_id+seq+create_time_ms（须取自同一条记录） | —（资讯域无 MCP） | 公开 | `llms-full.txt:10557` |
| `api/news/notice/detail` | 资讯·公告解读 | `seq`, `guid`, `title`, `report_period`, `summary`, `summary.notice_type`, `summary.items`, `summary.items[].title`, `summary.items[].content`, `monthly_report_interpretation`, `monthly_report_interpretation.notice_type`, `monthly_report_interpretation.has_findings`, `monthly_report_interpretation.findings`, `monthly_report_interpretation.findings[].title`, `monthly_report_interpretation.findings[].blocks`, `monthly_report_interpretation.findings[].blocks[].sub_title`, `monthly_report_interpretation.findings[].blocks[].content_html`, `monthly_report_interpretation.summary_html` | 单篇 | — | seq 单个 | —（资讯域无 MCP） | 公开 | `llms-full.txt:10871` |
| `api/news/notice/list` | 资讯·公告 | `items`, `total`, `is_classify`, `types`, `next_ctime`, `seq`, `guid`, `title`, `time`, `date`, `pc_url`, `type`, `note_type`, `name`, `value`, `stat` | 流式（ctime 游标） | 沿历史逐页向前 | thscode+ctime+limit（1..100，默认 20）+classify | —（资讯域无 MCP） | 公开 | `llms-full.txt:10660` |
| `api/news/stock/timeline-list` | 资讯·个股分时新闻 | `items`, `items[].id`, `items[].type`, `items[].title`, `items[].author`, `items[].source`, `items[].summary`, `items[].publish_time_ms`, `items[].jump_url`, `items[].pic_url`, `has_more`, `offset` | 流式（offset 游标） | — | thscode+offset+size（1..100） | —（资讯域无 MCP） | 公开 | `llms-full.txt:10970` |
| `api/news/topic/hot-list` | 资讯·专题 | `items`, `items[].id`, `items[].title`, `items[].cover`, `items[].url`, `items[].type`, `items[].seo_key`, `items[].propagation_chain`, `items[].important_flag`, `items[].pinned_flag`, `items[].pin_label`, `items[].source_created_at`, `items[].source_updated_at`, `next_cursor`, `has_more` | 流式（cursor 游标） | — | cursor+limit（1..10）+important_only | —（资讯域无 MCP） | 公开 | `llms-full.txt:11077` |
| `api/a-share-index/baseinfo/new-concepts` | 指数·新增概念（2004 端内） | `item`, `pagination`, `pagination.page`, `pagination.size`, `pagination.total`, `pagination.has_next`, `record_id`, `concept_code`, `thscode`, `name`, `created_at`, `page`, `size`, `total`, `has_next` | 事件（概念创建时间） | — | page/size | — | 2004 端内专用 | `llms-full.txt:9901` |
| `api/a-share-index/capital-flow/intraday` | 指数·主力资金（2004 端内） | `timestamp`, `thscode`, `interval`, `series`, `series.date_ms`, `series.super_large`、`series.large`、`series.medium`、`series.small`, `inflow_amount`, `outflow_amount`, `net_amount` | 原生分时 / 1分钟 | 示例仅展示参数格式，近 7 自然日 | 单 thscode + interval + start/end | — | 2004 端内专用 | `llms-full.txt:9203` |
| `api/a-share/capital-flow/historical` | A股·资金流（2004 端内） | `timestamp`, `thscode`, `interval`, `item`, `date_ms`, `super_large`, `large`, `medium`, `small`, `inflow_amount`, `outflow_amount` | 1分钟 / 日 | 1m 窗口 ≤7 自然日；1d ≤1 年 | 单 thscode；interval=1m\|1d | — | 2004 端内专用 | `llms-full.txt:3214` |
| `api/a-share/capital-flow/intraday` | A股·主力资金分钟（2004 端内） | `timestamp`, `thscode`, `interval`, `series`, `series.date_ms`, `series.super_large`、`series.large`、`series.medium`、`series.small`, `inflow_amount`, `outflow_amount`, `net_amount` | 1分钟 | 仅可查含今天在内近 7 个自然日 | 单 thscode | — | 2004 端内专用 | `llms-full.txt:3305` |
| `api/a-share/capital-flow/snapshot` | A股·资金流（2004 端内） | `timestamp`, `super_large`, `large`, `medium`, `small`, `inflow_amount`, `outflow_amount`, `net_amount` | 时点截面 | — | 单 thscode；不支持批量 | — | 2004 端内专用 | `llms-full.txt:3137` |
| `api/a-share/high-frequency/historical` | A股·高频动向（2004 端内） | `timestamp`, `thscode`, `interval`, `item`, `date_ms`, `hf_direction`, `hf_participation` | 日线 / 1分钟 | 文档未给年限 | 单 thscode + interval + start/end | — | 2004 端内专用 | `llms-full.txt:8523` |
| `api/a-share/high-frequency/intraday` | A股·高频动向（2004 端内） | `timestamp`, `thscode`, `interval`, `item`, `date_ms`, `hf_direction` | 单日分时 | 单日，多日需逐日查询 | 单 thscode + date | — | 2004 端内专用 | `llms-full.txt:8591` |
| `api/a-share/special-data/chip-shape-dates` | 特色·筹码形态（2004 端内） | `latest_date`, `dates` | 日历 | — | 无入参 | — | 2004 端内专用 | `llms-full.txt:3441` |
| `api/a-share/special-data/chip-shape-stocks` | 特色·筹码形态（2004 端内） | `date`, `shape`, `item`, `pagination`, `pagination.page`, `pagination.size`, `pagination.total`, `pagination.has_next`, `thscode`, `name`, `page`, `size`, `total`, `has_next` | 日 | 由 chip-shape-dates 暴露 | shape+date+page+size | — | 2004 端内专用 | `llms-full.txt:3489` |
| `api/a-share/special-data/turnover-prediction-snapshot` | 特色·成交额预测（2004 端内） | `timestamp`, `source_updated_at`, `predict_turnover`, `previous_turnover`, `predict_turnover_change` | 时点截面 | 仅当前 | 无入参 | — | 2004 端内专用 | `llms-full.txt:11713` |
| `api/news/events/search` | 资讯·事件库（2004 端内） | `total`, `items`, `event_id`, `event_name`, `event_summary`, `standard_time`, `event_grading`, `related_industry`, `related_concept`, `url`, `content`, `event_type`, `event_subject`, `related_stock`, `event_time`, `create_time`, `publish_time`, `is_core`, `same_events`, `related_events`, `news_source`, `raw_semantic_score`, `score`, `score_reason`, `score_num`, `code`, `name`, `to_stock`, `influence`, `influence_reason`, `correlation`, `correlation_reason`, `source`, `id`, `standard_name` | 事件 | — | query ≤200 字；size 1..100 默认 20 | — | 2004 端内专用 | `llms-full.txt:10191` |

**表注（4 个端点的字段在文档里是「引用同族端点」，不在本行重复）**

- `a-share-index/prices/snapshot`：文档原文「`item[]` 为 `PriceSnapshotItem`，字段结构与 **A 股行情快照**一致」（`llms-full.txt:2061-2062`）。
- `a-share-index/prices/historical`：文档原文「`data` 为 `HistoricalData`，`item[]` 为 `PriceBarItem`，字段结构与 **A 股历史 K 线**一致。指数接口响应中的 `data.adjust` 固定为 `null`」（`llms-full.txt:2123-2125`）。
- `a-share/special-data/hot-stock-list`：文档原文「响应结构与 **飙升榜** 一致，`data.item[]` 为 A 股热股榜单股票条目」（`llms-full.txt:9024`）。
- `a-share/special-data/anomaly-analysis-stock`：文档原文「响应字段与 **个股异动原因列表** 一致」（`llms-full.txt:2734`）。

**另外两处必须披露的文档内部不一致**（不影响计数，但影响实现与验收）

1. **`interval` 枚举自相矛盾**：`prices/historical` 写「K 线周期，**当前仅支持** `1d`(日线)」（`llms-full.txt:610`），而 `prices/historical-batch` 写「支持 `1d` / `1w` / `1mo`」（`llms-full.txt:675`、685）。指数侧两者都只有 `1d`（2076、2216）。
2. **文档口径「10 年」的两种算法并存**：`prices/historical` 说「`end - start` 超过 10 年返回 `code=1003`」（612），`historical-batch` 说「窗口跨度最长 10 个自然年」（675）；同日历端点用「十个自然年」的日期算法（1790、1816-1817：允许恰好十年、`20200229` 的十年上限为 `20300228`）。

**数据语义要点（逐条有出处）**

- **A 股行情类价格单位为原始货币，A 股恒 `CNY`**（`llms-full.txt:501`）；价格快照 `volume` 单位**股**、`turnover` 单位**原始货币**（587-588）；`price_change_ratio_pct` 是**百分数值**（「`1.74` 表示 +1.74%」，582）。
- **快照不返回中文名 `name`**（`llms-full.txt:591`「快照响应不返回标的中文名 `name`」）→ 要 `meta/tickers/search` 或 `meta/tickers/list` 反查。
- **财务报表金额单位为原币元，`basic_eps` 单位为元/股**（`llms-full.txt:1218`）。
- **全市场 dump 是「未复权」**：日 K 列 `adjusted` 固定 `none`（`llms-full.txt:803`）；复权因子 dump 列含 `allotment_ratio`/`allotment_price`（819-823），而 REST 的 `corporate-actions/adjustment-factors` **只返回** `ticker`/`ex_date_ms`/`dividend_per_share`/`per_share_bonus`（`llms-full.txt:1082-1086`；并明写「响应中**不返回** `event_type` / `record_date` / `adjust_factor`」，1086）。
- **dump 是预签名链接**：「有效期非常短（通常 5 分钟），不要持久化或缓存」（`llms-full.txt:775`）。
- **指数域不暴露纯代码 `ticker`**（`llms-full.txt:1939`）；`ths-index-list` 的关键词是 `tag` 白名单 `cn_concept`/`region`/`tszs`/`industry`，大小写不敏感，默认 `cn_concept`（1894）。
- **`ths-index-list-by-stock` 的 `type` 大小写敏感**（与 `ths-index-list` 的 `tag` 相反：2142 说「大小写敏感」，1894 说「大小写不敏感」）；省略 = 全部四类，显式空串或多值非法（2147）。
- **龙虎榜「只支持一年内数据」**（`llms-full.txt:3607`、3911），越界 `code=1003`（3713）；**热榜历史/走势同样限一年内**（9044、9107、9169）；**指数历史限近 5 个自然年（自查询日滚动）**（2073、2216）；**连板天梯固定近 30 个交易日、无入参**（9648-9649）；**当日异动原因同步为当日快照**（2604、2687）。
- **`valuation/snapshot` 只有 5 个指标且只有最新**：「接口固定返回市盈率 TTM/MRQ、市净率 MRQ、市销率 TTM 和市现率 TTM 五个估值指标，**不提供历史估值、分页、指标选择或高低估结论**」（`llms-full.txt:11781`），服务端「不做估值计算、聚合、取绝对值或四舍五入」（11856）。
---

## 3. 差集三档（对 53 个公开端点，互斥、合计 53）

判据：**✅ 已有** = 库内 23 张现役表或 4 个非表数据面里，存在承载**同一业务语义**的对象（字段面/口径不等价另注）；**🔁 可派生** = 不由任何上游直供，但能用现役表的字段**本地算出来**（写清输入与算式方向）；**🆕 完全没有** = 库内无表无面、也无法由现役表算出。

### 3.1 ✅ 已有（27）

| # | fuyao 端点 | 库内对应（现役表/面） | 语义对照与差异（必须披露） | 出处 |
|---|---|---|---|---|
| 1 | `/api/a-share/prices/snapshot` | `market_snapshot` | 同语义（全市场个股时点截面）。**字段面不等价**：fuyao 快照**不含** `name`（591）、市值、换手率、振幅、量比；我们 `market_snapshot` 含 PE/PB 与市值（字典 §4.1）。fuyao 的 `prev_price` 是前收盘价（585），不是除权参考价 | `llms-full.txt:507` |
| 2 | `/api/a-share/prices/historical` | `stock_daily_qfq`（主）/ `stock_daily_raw` | 同语义（单票日线）。**口径不同**：fuyao `adjust=forward\|backward` 是**差额法**、我们 baostock `foreAdjustFactor` 是**乘数法**（ADR 0021；2026-12-18 实测 600519 恒差 25.6 元，来源 `docs/research/2026-12-18-fuyao-hithink-finance-api.md`）；fuyao 只有 `date_ms/open/high/low/close/volume/turnover` 7 列，**无** `turn`/`tradestatus`/`isST`/`pctChg` | `llms-full.txt:597` |
| 3 | `/api/a-share/prices/historical-batch` | 同 #2 | 批量化形态（`thscodes≤10`，返回 `{interval,adjust,item:[{thscode,timestamp,item:[]}]}`）。语义与 #2 一致，只多「10 码/次 + 1w/1mo」 | `llms-full.txt:670` |
| 4 | `/api/dump/market-dumps/daily-k/download-url` | `stock_daily_raw` | 同语义（全市场未复权日 K）。**只 6 列** `open_price/high_price/low_price/close_price/volume/turnover` + `thscode/currency/interval/adjusted/date_ms`（799-810）；我们的 15 列里 `preclose/amplitude/change_percent/change_amount/turnover_rate/tradestatus` **无源**（字典 §4.1 `stock_daily_raw`） | `llms-full.txt:784` |
| 5 | `/api/dump/market-dumps/daily-k-10d/download-url` | `stock_daily_raw` | 同 #4，窗口换成最近 10 个交易日（增量） | `llms-full.txt:785` |
| 6 | `/api/dump/market-dumps/adjustment-factors/download-url` | `stock_qfq_event` | 同语义（复权事件）。**dump 才有** `allotment_ratio`/`allotment_price`（822-823），REST 端点没有 | `llms-full.txt:786` |
| 7 | `/api/a-share/corporate-actions/adjustment-factors` | `stock_qfq_event` | 同语义。**明写不返回** `event_type`/`record_date`/`adjust_factor`（1086）；事件类型靠 `dividend_per_share`/`per_share_bonus` 隐式区分（1090） | `llms-full.txt:1011` |
| 8 | `/api/a-share/financials/income-statements` | `get_fundamentals` 的 `financial_abstract`（非表、透传） | 同语义（利润表多期序列）。**形状不同**：我们是 `{section: 原始记录}` 透传（字典 §4.2 非表面；`src/qstock_core/runtime/fundamentals.py:93-117`），fuyao 是 `{item:[{thscode,ticker,period,fiscal_year,fiscal_period,report_date_ms,period_end_ms,currency,...}]}` | `llms-full.txt:1261` |
| 9 | `/api/a-share/financials/balance-sheets` | 同上 | 同上 | `llms-full.txt:1353` |
| 10 | `/api/a-share/financials/cash-flow-statements` | 同上 | 同上 | `llms-full.txt:1427` |
| 11 | `/api/a-share/financials/income-statements-batch` | 同上 | 同上（批量 ≤10 码） | `llms-full.txt:1501` |
| 12 | `/api/a-share/financials/balance-sheets-batch` | 同上 | 同上 | `llms-full.txt:1595` |
| 13 | `/api/a-share/financials/cash-flow-statements-batch` | 同上 | 同上 | `llms-full.txt:1684` |
| 14 | `/api/a-share/calendar/trading-days` | `qstock_core.utils.dates` 的 `_MARKET_CLOSURES`（非表） | 同语义（A 股交易日序列）。**深度不同**：fuyao 单次 ≤10 个自然年、默认 `[今日-1年, 今日]`（1790、1816-1817）；我们长表无此上限 | `llms-full.txt:1785` |
| 15 | `/api/a-share-index/prices/snapshot` | `market_indices` | 同语义（指数时点截面）。fuyao **必须传 `thscodes`**、不能空入参枚举全量（2011-2012）；`limit`/`offset` 仅签名对齐无效（2014-2015）；**量比无源**（基线 §3.2 B2） | `llms-full.txt:2007` |
| 16 | `/api/a-share-index/prices/historical` | `index_daily` | 同语义。**深度差**：fuyao 仅**近 5 个自然年**（自查询日滚动，2073），我们 `index_daily` 1990 起（基线 §2 #12）；指数无复权语义，`data.adjust` 恒 `null`（2124） | `llms-full.txt:2067` |
| 17 | `/api/a-share-index/prices/historical-batch` | `index_daily` | 同 #16 + `thscodes≤10`、仅 `1d`（2216）；下界按本次查询日滚动（例：2026-11-03 → 下界 2021-11-03，2216） | `llms-full.txt:2211` |
| 18 | `/api/a-share/special-data/limit-up-pool` | `zt_pool`（`pool_type='zt'`） | **已接 fuyao 官方 REST**（ADR 0024、#269）。口径已变：官方池**含 ST**（2026-12-18 差 7/8 只全部由 ST 解释，字典 §4.2 `zt_pool`） | `llms-full.txt:9372` |
| 19 | `/api/a-share/special-data/limit-down-pool` | `zt_pool`（`dt`） | 已接（#271） | `llms-full.txt:9481` |
| 20 | `/api/a-share/special-data/limit-break-pool` | `zt_pool`（`zb`） | 已接（#271）；`open_times`→`zb_info`、`turnover`→`amount`（字典 §4.2） | `llms-full.txt:9560` |
| 21 | `/api/a-share/special-data/hot-stock-list` | `hot_pool`（`list_type='hot'`） | **已接、唯一源**（ADR 0025、#292）；`period=day,h limit=100`；`heat` 上游原串 text 不转数值（字典 §4.2 `hot_pool`） | `llms-full.txt:8977` |
| 22 | `/api/a-share/special-data/skyrocket-list` | `hot_pool`（`skyrocket`） | 同上 | `llms-full.txt:8904` |
| 23 | `/api/a-share/special-data/dragon-tiger-list` | `lhb_basic` | 同语义（按交易日榜单）。**口径不同**：fuyao 是**同花顺聚合口径**（`net_rate`/`hot_rank`/`org_net_value`/`org_net_rate`/`org_buy_num`/`org_sell_num`/`hot_money_*`/`range_days`/`limit_reason` 均无库内列），我们主源是交易所官方原始披露（字典 §4.3） | `llms-full.txt:3594` |
| 24 | `/api/a-share/special-data/dragon-tiger-stock-institution` | `lhb_stock_detail` + `lhb_basic` | 同语义（席位/机构）。**细度不够**：fuyao 只给 `buy_departments[]`/`sell_departments[]`（席位 ID + 名称索引 + 机构聚合），不是逐席 `buy_amount`/`sell_amount`/`net_buy_amount`（字典 §4.3；基线 §3.2 B4） | `llms-full.txt:3899` |
| 25 | `/api/a-share/valuations/snapshot` | `market_snapshot`（PE/PB）+ `get_fundamentals` 的 `valuation`（百度日序列） | 同语义（估值）。**方向相反**：fuyao 只 5 指标**仅最新**（11781 明写「不提供历史估值、分页、指标选择或高低估结论」）（`pe_ttm`/`pe_mrq`/`pb_mrq`/`ps_ttm`/`pcf_ttm`，`llms-full.txt:11848-11852`），我们百度 `valuation` 是**日序列**（`src/qstock_core/runtime/fundamentals.py:64-90`） | `llms-full.txt:11790` |
| 26 | `/api/meta/tickers/search` | `stock_list` | 同语义（标的解析/清单）。**字段面更全**：fuyao 另有 `exchange`/`asset_type`/`currency`/`list_date`/`end_date`/`last_trade_date`/`last_delivery_date`（976-992）；我们 `stock_list` 只有 `stock_code`+名称+source（字典 §4.4） | `llms-full.txt:897` |
| 27 | `/api/meta/tickers/list` | `stock_list` | 同 #26 + `limit≤10000`/`offset` 分页、`asset_type` 支持 `a-share`/`a-share-index`… 10 类（1123-1130） | `llms-full.txt:1107` |

### 3.2 🔁 可派生（5）——每条写「由哪些现役表 + 怎么算」与同花顺口径疑点

| # | fuyao 端点 | 可由哪个现役表派生 | 派生方向（输入 → 输出） | 同花顺口径疑点（自算？聚合？主观标签？） | 出处 |
|---|---|---|---|---|---|
| 1 | `/api/a-share/financials/indicators` | `get_fundamentals` 的 `financial_abstract`（已有 `营业总收入`/`基本每股收益`/`毛利率`/`扣非净利润`/`净资产收益率(ROE)` 等指标名，见 `tests/adapters/test_akshare_fundamentals.py:90`） | 报表科目 → 24 个 `index_id`（成长 4 + 盈利 5 + 偿债 5 + 营运 5 + 现金流 5，见 `llms-full.txt:4266-4300`）；现金/偿债类需报表科目自算 | **是上游自算**：`index_weighted_avg_roe` / `index_deduct_weighted_avg_roe` 的「加权」与「扣非」定义、各 `*_growth_ratio` 的基期与同比口径，文档只说名称、**未给公式**（4249-4308 只有 `index_id` + 中文名，无公式）；`value` 为**字符串**、百分比是百分数值（4253） | `llms-full.txt:4184` |
| 2 | `/api/a-share/special-data/limit-up-ladder` | `zt_pool`（`trade_date`,`pool_type='zt'`,`consecutive_boards`,`stock_code`,`seal_amount`） | `zt_pool` 逐日 `consecutive_boards` 分组 × 近 30 交易日 → `window`/`length`/`date_list`/`board_caps[]`/`item[]{thscode,ticker,name,board_num}` | `board_caps`/`length` 是 **6 个板位**固定桶（9648）；**`seal_nextday`（次日是否封板）与 `sign_level`（符号等级）是上游自算标签**，无原始字段支撑，且「次日」需要 T+1 数据才能判 → 本地只能事后补算 | `llms-full.txt:9643` |
| 3 | `/api/a-share/special-data/limit-up-statistics` | `zt_pool`（三池） | 三池当日行数/首封时间 → `limit_up_stock_count`/`open_stock_count`/`touched_limit_up_stock_count`/`seal_rate`；连板分布 → `exact_boards[]{board_num,stock_count}` | **`page_boards[]` 的 `promotion_rate` 是「页面口径」**：文档明写「二、三、四和五板以上的晋级率为**页面档位**口径；五板以上为**合并档位**」（9764）→ 该档位与 `exact_boards` 的精确家数**口径不同源**，不能互推 | `llms-full.txt:9759` |
| 4 | `/api/a-share/special-data/hot-stock-list-history` | `hot_pool`（`snap_date`,`list_type='hot'`,`rank`,`stock_code`） | `hot_pool` 按 `snap_date` 分组、`rank` 升序 → 「某自然日的热股榜」 | 语义可算，**但现役 `hot_pool` 只有 1 天**（`snap_date=20261219`、200 行、`hot`/`skyrocket` 各 100，字典 §4.2）→ **实际 0 条历史**；且 `snap_date` 是**自然日不是交易日**（ADR 0025），fuyao 的 `date` 也是自然日（9044），两者可对齐但**不保证每日有行** | `llms-full.txt:9033` |
| 5 | `/api/a-share/special-data/hot-stock-rank-trend` | `hot_pool`（同上） | `hot_pool` 按 `stock_code` 分组、`snap_date` 排序 → `{thscode,ticker,date,date_ms,rank}` 时间序列 | 同上「实际无行」；另外 fuyao 明写「**返回点位与上游日线序列对齐**」（9107）——即 fuyao 内部把热榜排名**补点对齐到交易日历**，本地 `hot_pool` 的非交易日快照行（20261219 是周六）无法自证与之等价 | `llms-full.txt:9102` |

### 3.3 🆕 完全没有（21）

「为什么我们没有」写库内最接近的对象与其缺口；「口径疑点」一句写清该端点是否存在自算/聚合/主观标签成分。

| # | fuyao 端点 | 它是什么东西（数据面） | 为什么我们没有 | 口径/客观性疑点 | 深度与上限 | 出处 |
|---|---|---|---|---|---|---|
| 1 | `/api/a-share-index/catalog/ths-index-list` | 同花顺指数目录清单（`tag` 四类 `cn_concept`/`region`/`tszs`/`industry`，`item[]={thscode,name}`，无 ticker） | 库内只有**申万**分类（`sw_industry_class`/`sw_industry_meta` 796 行种子）与退役东财留档；未接同花顺指数域（ADR 0013 概念维度已退役） | **不是原始事实而是分类体系**（主观/机构口径）；实测四类共 848 条：industry 320 / cn_concept 390 / region 33 / tszs 105（2026-12-19 11:12–11:15 CST，来源 `docs/research/2026-12-19-ths-boards-market-boards-impact.md` §9.2）；`880xxx/884xxx` 两级 vs `885/886` 新旧概念码对应**部分待验证** | 单 tag 全量，无分页 | `llms-full.txt:1882` |
| 2 | `/api/a-share-index/constituents/ths-stock-list` | 同花顺指数成分股清单（`item[]={thscode,ticker,name}`） | 无任何成分股表；`sw_industry_class` 是「个股→行业生效日期史」，不是指数成分；`market_boards` 是板块行情不是成分 | **主体自定**的分类；且**只有当前**、无生效日期轴 → 做不了 point-in-time（基线 §2 #8）。实测 `886042.TI` 返回 206 只（2026-12-19，同上文件 §9.5，单样本） | 单指数（不接受逗号）、单次 1 码；无分页 | `llms-full.txt:1944` |
| 3 | `/api/a-share-index/constituents/ths-index-list-by-stock` | 个股→同花顺板块反查（`data.item[].index_list[]{thscode,name,type}`，四类归属） | 同上：无同花顺板块映射表 | 同 #1；关系数据未就绪返回 `3002`、更新失败沿用最近一次成功数据（2206）→ **数据新鲜度不可见** | `thscode` 1–100 只；无分页；`type` **大小写敏感**（2142） | `llms-full.txt:2130` |
| 4 | `/api/a-share/special-data/anomaly-analysis-list` | 当日个股异动原因列表（`stock_name`,`analysis_content`,`keyword_list`,`thscode`,`tag_name`） | 库内无任何异动原因/解读字段；`strong_stocks` 是规则选股（60 日新高 ∪ 近 10 日 zt≥2），无文本归因 | **AI/编辑生成的解读文本 + 主观 `tag_name`/`keyword_list`**——「异动原因」不是可验证的原始事实；文档自称 `analysis_content` 是示例文本（「相关解读内容以服务端快照为准」，2646 列表 / 2719 按股票） | 当日快照；`tag_codes` 可选过滤；**不提供 MCP**（2380） | `llms-full.txt:2604` |
| 5 | `/api/a-share/special-data/anomaly-analysis-stock` | 按股票批量查当日异动原因（字段同 #4） | 同 #4 | 同 #4 | `thscodes` 去重前 ≤50；当日无数据 `3002` | `llms-full.txt:2687` |
| 6 | `/api/a-share/special-data/abnormal-monitor-list` | 严重异动与重点监控记录（`thscode`,`name`,`start_date_ms`,`end_date_ms`,`monitor_type`,`monitor_label`） | 库内无监控区间表 | **交易所/监管认定的主观标签**（`monitor_label`），类型码 `1`/`2`=严重异动、其余重点监控（2497）——不可由行情自算 | `state=current/history`；`page`/`size` 1..30 默认 30 | `llms-full.txt:2492` |
| 7 | `/api/a-share/special-data/auction-stock-opportunities` | 集合竞价个股机会筛选（22 字段：`warn_type`/`warn_name`/`warn_timestamp`/`bid_price`/`bid_change_ratio`/`bid_amount`/`previous_amount`/`bid_volume`/`previous_volume`/`explain`/`grade`/`related_block`…） | 库内无竞价数据；`market_snapshot` 是**连续竞价后**的截面，无 09:15–09:25 竞价事实 | **`grade`/`explain`/`warn_type` 是上游打标的主观机会分类**；`bid_amount` 等竞价数据属当日瞬时事实，**错过时点不可回补** | `date`+`warn_types`+`exclude_st`+`page`/`size`+排序 | `llms-full.txt:2760` |
| 8 | `/api/a-share/special-data/auction-opportunity-dates` | 集合竞价机会「实际可选交易日期」（`source_updated_at`,`dates`,`latest_date`） | 同上（辅助枚举端点） | 同 #7 | 无入参、无分页 | `llms-full.txt:2878` |
| 9 | `/api/a-share/auction/snapshot` | A 股集合竞价快照（16 字段：`auction_price`/`auction_pct`/`auction_volume`/`auction_amount`/`auction_unmatched`/`auction_turnover_pct`/`auction_yesterday_ratio_pct`/`auction_volume_ratio`/`pre_close_price`/`open_price`/`last_price`/`float_market_cap`… 顶层 `auction_phase`/`data_status`） | 库内无竞价表；日线只有开盘价，**没有未匹配量/竞价换手/竞价量比** | **原始事实（有真实数据），但只在竞价窗口内可读**；`auction_phase`=`live`/`final` 两态（2960）→ 只有 `final` 可落库；`auction_pct` 为百分数值口径一待核 | `thscodes` ≤100（去重前 token 数）；`stage=live\|final` | `llms-full.txt:2950` |
| 10 | `/api/a-share/auction/short-term-benchmark` | 短线风向标竞价基准（`thscode`,`ticker`,`name`,`auction_pct`,`tags[]`） | 同上 | **`tags[]`（如「高开」「放量」）是上游主观打标**；`auction_pct` 可核 | `date` 单日；非交易日不自动回退 | `llms-full.txt:3037` |
| 11 | `/api/a-share/special-data/dragon-tiger-department-classic-record` | 营业部身份 + 一条代表战绩（`department_id`,`department_name`,`organization_id`,`classic_record{thscode,name,board_pattern}`） | 库内 `lhb_yyb_capital`/`lhb_yyb_most` 是**当前累计榜/上榜排行**（akshare 同花顺网页，`trade_date`+`fetch_date`），无营业部身份与 `board_pattern`；`lhb_stock_detail` 只有席位名与金额 | **`board_pattern`（板型）是上游主观标签**；且无营业部枚举端点 → `department_id` 只能从机构详情反查（基线 §2 #19） | 单 `department_id` | `llms-full.txt:3731` |
| 12 | `/api/a-share/special-data/dragon-tiger-department-history` | 营业部历史上榜记录（`thscode`,`name`,`trade_date`,`change_ratio`,`net_buy_amount`,`rank_type`） | 库内 `lhb_yyb_*` 是「按 `trade_date` 快照的当前榜」，**无逐笔历史**且不可回补（ADR 0023） | **`net_buy_amount` 档位（`min_net_buy_amount`）与 `rank_type` 是上游聚合/分类口径**；同股不同上榜记录分别保留（3802）→ 「股×日」不一定唯一 | `department_id`+`page`/`size`+`min_net_buy_amount`+`sort_field`/`sort_dir` | `llms-full.txt:3797` |
| 13 | `/api/a-share/ipo/calendar-list` | A 股打新日历（`thscode`,`ticker`,`name`,`subscription_code`,`subscription_date`,`listing_date`,`issue_price`） | 库内无新股发行/申购表；`stock_list` 无 `list_date`（fuyao `meta/tickers/list` 才有 `list_date`，且那是标的清单不是发行流程） | 原始披露事实（发行价/申购日），可核；`listing_date`/`issue_price` 未确定时为 `null`（2413） | `market=sh_sz\|bj`；`status=upcoming\|subscribable\|awaiting_listing` | `llms-full.txt:2408` |
| 14 | `/api/news/anomaly/analysis` | 日期范围异动解读（`items[]` 14 字段含 `analysis_content`,`key_word_list`,`anomaly_type`,`tag_code`,`tag_name`,`link_url`,`create_time`…） | 库内 `news_items` 只有标题/内容/发布时间/主体（字典 §4.4），无解读文本与标签体系 | 同 #4：**AI/编辑解读文本 + 主观标签**；文档建议「按 1 至 3 天分段」查（10002）→ 区间过大被截断（`was_truncated`） | `begin_date`/`end_date`/`thscode`；长区间需 1–3 天分段 | `llms-full.txt:9999` |
| 15 | `/api/news/article/detail` | 资讯详情（`encoded_seq`,`title`,`author`,`summary`,`content`,`source`,`publish_time_ms`,`is_kuaixun`；正文保留 HTML） | `news_items` 来自妙想 `mx_search` 问句搜索、`news_code` 去重，**无 `encoded_seq` 体系、无正文 HTML 落库**；且 `news_items` 现 0 行（基线 §2 #21） | 原始发布内容，可核；「仅返回可对外提供的资讯」（10108）→ 有上游自审裁量 | 单篇；`client_type` ∈ `WEB`/`WEB_ENCRYPTED`/`PC`/`PC_LIST` | `llms-full.txt:10093` |
| 16 | `/api/news/flash/list` | 快讯列表（`items[]` 12 字段：`id`,`seq`,`title`,`encoded_url`,`summary`,`tags[]{id,name}`,`type`,`create_time_ms`,`update_time_ms`,`pic_url`；**seq 游标沿历史逐页向前**） | 同上；无快讯流表 | 原始事实；**`seq` 游标语义依赖上游序号连续**，本地无法重建序号 | 首屏 `seq=0`，翻历史传上一页末条 `items[].seq`；`items=[]` 即结束 | `llms-full.txt:10440` |
| 17 | `/api/news/flash/refresh` | 快讯增量刷新（`tag_id`+`seq`+`create_time_ms`，**两值必须取自同一条最新已知记录**） | 同上 | 同 #16；增量语义要求本地保存「最新已知记录」的 `seq` 与 `create_time_ms` | 同上，仅增量 | `llms-full.txt:10557` |
| 18 | `/api/news/notice/list` | 个股公告列表（`items[]` 含 `seq`,`guid`,`title`,`time`,`date`,`pc_url`,`type`,`note_type`；`ctime` 游标） | 同上；无公告表 | 原始披露（交易所公告）；`total` 是「数量参考值，可能随游标变化，不用于推算固定总页数」（10866）→ 不可当精确计数 | `thscode`+`ctime`+`limit` 1..100 默认 20+`classify` | `llms-full.txt:10660` |
| 19 | `/api/news/notice/detail` | 公告详情与结构化解读（`seq`,`guid`,`title`,`report_period`,`summary{notice_type,items[]}`,`monthly_report_interpretation{notice_type,has_findings,findings[]{title,blocks[]{sub_title,content_html}},summary_html}`） | 同上；无公告解读表 | **结构化解读是上游生成**（`findings`/`content_html`），不是原始披露；`summary`/`monthly_report_interpretation` 可为 `null`（10874） | 单 `seq` | `llms-full.txt:10871` |
| 20 | `/api/news/stock/timeline-list` | 个股分时新闻（`items[]` 含 `id`,`type`,`title`,`author`,`source`,`summary`,`publish_time_ms`,`jump_url`,`pic_url`；`offset` 游标） | 同上；`news_items` 无 `jump_url`/`pic_url`、无分页游标 | 原始事实；**相邻页可能重复**（10973，需按 `items[].id` 去重） | `thscode`+`offset`（首屏 `first`）+`size` 1..100 | `llms-full.txt:10970` |
| 21 | `/api/news/topic/hot-list` | 热门深度专题（`items[]` 含 `id`,`title`,`cover`,`url`,`type`,`seo_key`,`propagation_chain`,`important_flag`,`pinned_flag`,`pin_label`,`source_created_at`,`source_updated_at`；`next_cursor` 游标） | 同上；库内无专题表 | **`important_flag`/`pinned_flag`/`pin_label` 是人工编辑的运营标记**（主观）；`propagation_chain` 为运营字段 | `cursor`+`limit` 1..10 +`important_only`；**置顶条目不计入 limit 名额**（11080） | `llms-full.txt:11077` |

### 3.4 「🆕 完全没有」的候选排序（我的判断，前 10）

按「复盘/选股消费价值 × 不可替代性 × 实现门槛」主观排序，**只给候选，不评该不该引入**（Spec 票范围）：

1. **`/api/a-share/auction/snapshot`** —— A 股集合竞价快照（16 字段含 `auction_unmatched`/`auction_turnover_pct`/`auction_volume_ratio`）。库内无竞价事实；只能在竞价窗口内 `live`/`final` 取，**错过时点不可回补**。疑点：`auction_phase` 两态需选 `final` 才可落库。
2. **`/api/a-share/special-data/auction-stock-opportunities`** —— 集合竞价个股机会筛选（22 字段、`grade`/`explain`/`warn_type`）。同理不可回补。疑点：**`grade`/`explain` 是上游打标的主观机会分类**。
3. **`/api/a-share/special-data/anomaly-analysis-list`**（+`-stock`）—— 当日个股异动原因（`analysis_content`/`keyword_list`/`tag_name`）。库内只有规则选股 `strong_stocks`，无归因文本。疑点：**解读文本与 `tag_name` 为主观/AI 生成**；且「不提供 MCP」。
4. **`/api/a-share-index/catalog/ths-index-list`** —— 同花顺指数目录四类（实测 848 条，2026-12-19）。库内只有申万 + 退役东财。疑点：**分类体系是机构自定**，与申万不可互换；`885/886` 新旧概念码对应部分待验证。
5. **`/api/a-share-index/constituents/ths-index-list-by-stock`** —— 个股→同花顺板块反查（1–100 只/次，四类归属）。是最经济的个股↔板块映射入口（实测 `600519.SH` 返回四类含 `881273.TI 白酒`，2026-12-19）。疑点：**只有当前关系、无生效日期轴**，做不了 point-in-time；`type` 大小写敏感。
6. **`/api/a-share-index/constituents/ths-stock-list`** —— 同花顺指数成分股（实测 `886042.TI` 206 只，2026-12-19）。疑点：**单指数/次**、无历史；全量 848 个指数需 848 次请求（同一调研文件 §5）。
7. **`/api/a-share/special-data/abnormal-monitor-list`** —— 严重异动与重点监控记录（`monitor_type`/`monitor_label`/监控区间）。库内无任何监管标记面。疑点：**交易所认定标签，不可由行情自算**。
8. **`/api/a-share/special-data/dragon-tiger-department-history`** —— 营业部历史上榜记录（`net_buy_amount`/`rank_type`/`change_ratio`）。库内 `lhb_yyb_*` 只有「当前榜」且已实测挂过（`partial_error`）。疑点：**`net_buy_amount` 金额档位与 `rank_type` 是上游分类**；同股多记录分别保留。
9. **`/api/news/flash/list`**（+`refresh`）—— 快讯流（`seq` 游标沿历史逐页向前 + 增量刷新）。库内 `news_items` 是妙想问句搜索、0 行、无 seq 体系。疑点：**上游序号连续性决定游标可靠性**，本地无法重建。
10. **`/api/news/notice/list`**（+`detail`）—— 个股公告列表与**结构化解读**（`summary.items[]` / `monthly_report_interpretation.findings[].blocks[].content_html`）。库内无公告表。疑点：**解读是上游生成**、`total` 不可当精确计数、`summary` 可为 `null`。

**次席（11–21，同属 🆕 但优先级低于上表）**：`/api/a-share/auction/short-term-benchmark`（`tags[]` 主观打标）、`/api/a-share/special-data/auction-opportunity-dates`（辅助枚举）、`/api/a-share/special-data/dragon-tiger-department-classic-record`（`board_pattern` 主观标签）、`/api/a-share/ipo/calendar-list`、`/api/news/anomaly/analysis`、`/api/news/article/detail`、`/api/news/stock/timeline-list`、`/api/news/topic/hot-list`。

---

## 4. 未验证项与缺口（不得当结论）

### 4.1 事实等级：本文件的每条断言标了哪一级

| 等级 | 含义 | 本文件里的例子 |
|---|---|---|
| **文档级**（默认） | 只来自 fuyao 官方文档（`llms-full.txt`）或官方仓库 `docs/**`，**未发过上游请求验证** | §2 全清单的路径、字段名、参数、上限、历史深度、错误码；「2004 端内专用」判定 |
| **文档级 + 已实测（引用）** | 由同仓库既有一手调研在指定日期实测过，本文件引用时注明日期与来源文件 | 848 条四类目录、`886042.TI` 206 只成分、`600519.SH` 四类归属（2026-12-19）；指数 `volume` 单位股 / `turnover` 元、`price_change_ratio_pct` 百分数（2026-12-19）；dump 时效 T-1 `generated-at=2026-12-17T16:00+08`、前复权差额法（2026-12-17/18）；`zt_pool` 官方池含 ST（20261218 差 7/8 只） |
| **待验证** | 无任何实测支撑，文档也没写 | 限流数值、数据授权条款、5 年历史下界行为、dump 真实行数/10 年起点、`meta/tickers/list` 与现 `stock_list` 的集合差、各端点真实覆盖率 |

> 来源文件：`docs/research/2026-12-18-fuyao-hithink-finance-api.md`、`docs/research/2026-12-19-ths-hot-list-fuyao-api.md`、`docs/research/2026-12-19-ths-fuyao-source-triage.md`；工作区未跟踪的 `docs/research/2026-12-19-ths-boards-market-boards-impact.md`（实测段 §9）。**本票没有新增任何上游请求**，因此一条新的实测结论都没有。

### 4.2 仍未验证（不得当结论）

| # | 未验证项 | 文档现状 | 为什么不能用推测填上 |
|---|---|---|---|
| V1 | **限流数值**（秒限额 / 日额度 / 并发上限） | 文档只有 `HTTP 429 + code=4001` 与 `rate_limited`/`daily_limited` 语义（`llms-full.txt:7-9`、`435-437`、`11951`），**没有任何数字** | 全部 53 个公开端点的可承受节奏无法从文档推导；任何「批量拉 848 条」的请求数估算都只是请求数，不是限额 |
| V2 | **数据授权条款**（落库 / 再分发 / 商用） | 官方仓库 `LICENSE` 是 MIT（**仅代码许可**），数据条款原文未见 | 「能不能落库」是合规前置项，不能从 MIT 推 |
| V3 | **各端点的真实历史深度** | 文档给了窗口上限（10 年 / 5 年 / 30 交易日 / 一年 / 当日），但**没给「实际最早可查日」** | 文档窗口 ≠ 上游有数据；例如 `zt_pool` 文档未写「一年」，库内字典记的是实测「今日 −1 年」（2025-12-18 可取 / 2025-12-01 → 1002） |
| V4 | **`price_change_ratio_pct` / `auction_pct` / `change_ratio` / `net_rate` 的单位** | 文档：`price_change_ratio_pct` 是百分数值（582）；`dragon-tiger-list` 的 `change`/`net_rate` 文档写「比例为小数」（3725） | **两套口径并存**（`*_pct` 百分数 vs 「比例为小数」）→ 同一响应里混合；错误换算会直接改数值 |
| V5 | **`meta/tickers/list` 与现 `stock_list` 的集合差** | 文档给了字段与分页上限（≤10000） | 未对拍前不能宣称「fuyao 清单覆盖我们的 stock_list」 |
| V6 | **dump 的真实行数 / 10 年起点** | 文档只写 `years=10` / `trading_days=10` | 文档窗口不等于真实行数与首末日 |
| V7 | **`interval` 枚举**（`1w`/`1mo` 是否真在单票端点可用） | **文档自相矛盾**：单票只 `1d`（610）vs 批量 `1d/1w/1mo`（675、685） | 只能以响应为准；未验证前不得把单票当周/月线源 |
| V8 | **端内专用 11 个端点的契约能否变更** | 文档当前写「暂未开放外部接入」 | 只能记录现状，不能写「将来会有/不会有」 |

### 4.3 缺口（结构性的、本票只能记录）

1. **2 个未发布面（MCP 占位、无 REST 路径）** —— 文档标「敬请期待」：
   - `get_a_share_index_overview`（`指数概况`：**指数基本信息**「指数代码、名称、发布机构、基日、基点等基础属性查询」、**指数成分股**「支持**历史时点成分回溯**」、**指数权重**「成分股权重快照与历史序列查询」，`llms-full.txt:9323-9345`、`12957-12962`）；
   - `get_a_share_stock_basics`（`A 股标的基础信息`「（敬请期待）」，`llms-full.txt:11675-11685`、`14168-14173`）。
   - **本票不把它们计入三档**（没有可接路径，也没有「暂未开放外部接入」这类措辞）；但它们恰好补的是 §3.3 里 4 条（同花顺指数目录/成分/反查）缺的**历史时点与权重**那一半——**待发布，不可当现有能力**。
2. **端内专用 11 个 A 股域端点**（§1.4）：`capital-flow/*`（超大/大/中/小单三金额）、`high-frequency/*`（`hf_direction`/`hf_participation`）、`chip-shape-*`、`turnover-prediction-snapshot`、`a-share-index/capital-flow/intraday`、`baseinfo/new-concepts`、`news/events/search`。**文档明写「API Key 不赋予端内专用能力的调用权限」**，只计一行、不列候选。
3. **资讯域无公开 MCP**：`港股新股` 与 `资讯` 两个域「目前暂不支持公开 MCP」，只能走 REST（`llms-full.txt:75`、`11958-11968`）→ §3.3 的 8 个 news 端点**没有对应 MCP Tool**，与 A 股主干端点不同。
4. **`anomaly-analysis-list` 不提供 MCP**（`llms-full.txt:2380`、2598）——是 53 个公开端点里**唯一一个「公开 REST 但没有 MCP」**的 A 股主干端点。
5. **文档内部不一致点（未验证，只能记录）**：
   - `interval` 枚举（见 V7）；
   - **错误码 `2004` 在 `llms-full.txt` 里根本不存在**：通用错误码表只有 `1001/1002/1003/1004/2001/2003/3001/3002/3004/4001/5001/5002/5003`（`llms-full.txt:466-480`），`grep -c 2004` = 1 且命中的是时间戳 `1.789402004886703E9`（`llms-full.txt:10706`）；issue 与基线 §5 V10 里的 `2004`（以及 `2002`/`4040`）来自**官方仓库 docs 快照**（2026-12-18，基线 §1.1），不是本次抓到的 `llms-full.txt`。→ **本文件判定「端内专用」只以正文措辞为据（23 处「暂未开放外部接入 / 不作为端外接入入口」），不以任何错误码为据**；
   - `ths-index-list` 的 `tag`「大小写不敏感」（1894）vs `ths-index-list-by-stock` 的 `type`「大小写敏感」（2142）——**两个端点同类枚举的规范性不同**；
   - `market-dumps` 的下载入口三处不同：概览表写「`/dump/market-dumps`（浏览器）/ `/api/dump/market-dumps`（API Key）」（371）、文档正文写「本页下载按钮使用**登录态 Cookie** 调用接口」（766）、恢复后的 API 路径是 `/api/dump/market-dumps/{kind}/download-url`（784-786）。
6. **本票没做的对拍/覆盖验证**：所有「✅ 已有」行只证明**同语义对象在库内存在**，不证明**值级一致**（值级对拍属后续票，见基线 §5 V1–V10 的最小验证方法）。

### 4.4 环境限制（如实）

| 限制 | 现象 | 处置 |
|---|---|---|
| `git clone https://github.com/Hithink-Tech-Org/Financial-API.git` | **失败**：`Recv failure: Operation timed out`（240s 预算内；会话里先发现一个空的/损坏的 `.git` 残留目录，`rm -rf` 后重试仍超时） | 改走 issue 指定的备选路径 `gh api repos/…/git/trees/main?recursive=1`（**成功**，1,064 个 blob） |
| `raw.githubusercontent.com` | issue 已记录本机 40s 超时；本票**未尝试** | 未使用 |
| `https://fuyao.aicubes.cn/llms-full.txt` | **成功**：HTTP 200 / 588,214 B / 16,075 行 / 0.78s | 主证据 |
| `fuyao.aicubes.cn` 页面（HTML） | 未尝试（既有调研记录 403） | 未使用 |
| 无 `HITHINK_FINANCE_API_KEY` | 本票**禁止**任何 `/api/**` 请求 | 全程零上游请求 |
| `→` 笔误一类的纯文本问题 | — | 见 §5 复现说明 |

---

## 5. 方法学说明（可复现）

### 5.1 复现步骤（全部只读、零上游请求）

```bash
# 1) 主证据：全站文档聚合（588,214 B / 16,075 行）
curl -sS -m 60 https://fuyao.aicubes.cn/llms-full.txt -o "$PI_SCRATCH_DIR/llms-full.txt"

# 2) 官方仓库（git clone 在本机超时，改走 gh api）
gh api "repos/Hithink-Tech-Org/Financial-API/git/trees/main?recursive=1" \
  --jq '.tree[]|select(.type=="blob")|.path' > "$PI_SCRATCH_DIR/fin-api-tree.txt"

# 3) 枚举 A 股域端点块（按 GET /api 行分段）
grep -nE '^`?(GET|POST)\s+/(api|dump)/' "$PI_SCRATCH_DIR/llms-full.txt"

# 4) 「我们有」基线
git show origin/research/ths-fuyao-source-triage:docs/research/2026-12-19-ths-fuyao-source-triage.md
sed -n '74,300p' docs/database-dictionary.md   # §3 全表速查 + §4 逐表明细
```

### 5.2 计数规则（口径写死，便于复核）

1. **一个端点一行**：以 `llms-full.txt` 里**单独成行的 `GET /api/...` / `GET /dump/...` 块**为端点；`market-dumps` 的 3 个下载端点只在表里出现（784-786），按「接口总览」的 `GET /api/dump/...` 显式路径补齐 → A 股域 61 + 3 = **64**。
2. **域归属**按 issue：「股票（`a-share`）、指数（`a-share-index`）、板块/行业（`a-share-index/catalog|constituents`）、特色数据/龙虎榜（`a-share/special-data`）、参考与基础数据（`meta`）、日历（`a-share/calendar`）、资讯/事件（`news`）+ 全市场 dump（`dump`）」。
3. **三档互斥、全覆盖**：53 公开端点 = 27 ✅ + 5 🔁 + 21 🆕。端内专用 11 个**不进三档**（另计一行，§1.4）。
4. **✅ 已有** 的门槛是「库内存在承载同一业务语义的现役对象」（表或非表面），**不要求字段面/口径等价**——不等价逐条写在 §3.1 的「差异」列。
5. **🔁 可派生** 的门槛是「能写成一条从现役表字段出发的算式/聚合」，并把上游隐藏口径（自算标签、页面档位）显式列出。
6. **字段名逐字**：§2 的「字段面」列来自响应字段表的**原文**（保留 `data.` 前缀与 `item[]` 展开），未做重命名或归并。
7. **引用格式**：一律 `llms-full.txt:行号`（本文件抓取于 2026-12-20，16,075 行）；引用既有实测时写「日期 + 来源文件」。

### 5.3 你可能会问的三个「为什么不」

- **为什么不把端内专用的资金流/筹码/高频列进候选？** —— 因为它们在我们的库内确实**完全没有**且价值最高，但 issue 的硬约束明写「端内专用（文档 `2004`）只留一行汇总计数，不列候选」（该 `2004` 码见 §4.3 第 5 点的纠偏：`llms-full.txt` 里没有此码，但措辞与结论一致），且文档明写「API Key 不赋予端内专用能力的调用权限」（基线 §3.3 与 `llms-full.txt:3120`）。把它列入「🆕 候选」会造成「它文档里有这个端点所以能接」的误读。
- **为什么 `news_items` 不能算「资讯已有」？** —— 因为语义不同：`news_items` 是妙想 `mx_search` **问句驱动的当前搜索结果**（字典 §4.4：「同问句不保证同集合」「不能恢复未曾搜到的资讯或历史排名」），而 fuyao 资讯域是**游标式流**（快讯 `seq`、公告 `ctime`、专题 `cursor`）＋**结构化解读**（`summary.items[]` / `monthly_report_interpretation`）；字段面（`encoded_url`/`seq`/`guid`/`pc_url`/`jump_url`）无对应。基线 §2 #21 也把 `news_items` 判为「不同产品，不作为替代」。
- **为什么 `hot-stock-list-history` 算「可派生」而不是「完全没有」？** —— 因为 `hot_pool` 的物理键是 `(snap_date, list_type, stock_code)`，`rank` 与 `snap_date` 都在表里，**语义上就是**「某自然日某榜的名次」；fuyao 的这个端点正是同一件事（`date=yyyy-MM-dd` 自然日）。所以它能由现役表算出来——**但现仅 1 天行（`snap_date=20261219`），实际 0 条历史**，这条「可派生」是**路径存在、数据未积累**，必须在 Spec 里写成「不可回补、只能自采积累」。

### 5.4 本次没做 / 留给后续票

- 未做任何值级对拍（`meta/tickers/list` vs `stock_list`、财务三表 vs `financial_abstract`、龙虎榜 fuyao vs 交易所官方、指数 5 年下界）——基线 §5 已给 V1–V10 的最小验证方法，**本票只清点不验证**。
- 未评估「该不该引入」、未做客观性分级、未设计落库/表结构、未做替换/灾备分级（分别属 Spec 票与 #295）。
- 未核数据授权条款（V2）。
- 未获取 101 个 MCP Tool 的逐工具参数页（`docs/mcp/**/*.md`）：官方仓库 clone 失败后，本票只取到 `git tree` 路径清单（`fin-api-tree.txt`，含 `docs/mcp/a-share/*.md` 等 69 个 mcp 文档路径），**未逐文件拉正文**；MCP 侧字段/参数与对应 REST「完全一致」是文档自述（`llms-full.txt:11934`、`12240`），未逐工具核对。
