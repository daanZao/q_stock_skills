"""数据面字段契约（issue #241）。

各数据面（日线/快照/清单/指数/板块/涨停池/强势股/龙虎榜）的字段名元组，
是采集、落库、查询共用的业务契约；只有字段名，没有 IO。
"""


BAR_FIELDS = (
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "amplitude",
    "change_percent",
    "change_amount",
    "turnover_rate",
)

SNAPSHOT_FIELDS = (
    "stock_code",
    "stock_name",
    "latest_price",
    "change_percent",
    "change_amount",
    "amplitude",
    "high",
    "low",
    "open",
    "pre_close",
    "volume_ratio",
    "turnover_rate",
    "pe_ratio",
    "pb_ratio",
    "volume",
    "amount",
    "market_cap",
    "float_cap",
)

# 股票清单（issue #8）：fetch_stock_list 行 dict 的键集，与 stock_list 表对应
STOCK_LIST_FIELDS = ("stock_code", "stock_name")

# 盘面快照（issue #5）：各 section 行 dict 的键集，与落库表列一一对应（日期列除外，
# 见 repository.BOARD_SECTION_TABLES）。行可自带日期键（trade_date）覆盖工具层传入
# 的日期（如 lhb_basic 的"上榜日"、指数快照源的"最新交易日"列）；yyb 两表另带
# fetch_date 抓取日列（ADR 0023：trade_date 归属快照交易日、fetch_date 只记抓取日）。
INDEX_FIELDS = (
    "index_code",
    "index_name",
    "latest_price",
    "change_percent",
    "change_amount",
    "volume",
    "amount",
    "amplitude",
    "high",
    "low",
    "open",
    "pre_close",
    "volume_ratio",
)

BOARD_FIELDS = (
    "board_type",
    "board_code",
    "board_name",
    "latest_price",
    "change_percent",
    "change_amount",
    "volume",
    "amount",
    "amplitude",
    "high",
    "low",
    "open",
    "pre_close",
    "volume_ratio",
    "stock_count",
    "leading_stock",
    "leading_change",
)

ZT_POOL_FIELDS = (
    "pool_type",
    "stock_code",
    "stock_name",
    "latest_price",
    "change_percent",
    "zt_price",
    "volume",
    "amount",
    "limit_up_time",
    "limit_up_type",
    "consecutive_boards",
    "industry",
    "dt_price",
    "zb_info",
    "sealed_amount",
    "reason_type",
    "is_st",
    "is_new",
    "max_sealed_amount",
    "turnover_rate",
    "continue_day_text",
    "last_limit_time",
)

# 同花顺热榜快照（issue #292，ADR 0025）：`hot_pool` 行 dict 键集（日期列
# `snap_date` 除外，由 repository.replace_hot_pool_day 传入）。字段取官方 fuyao
# current 榜单原值：`heat` 保留上游原始字符串（text，不转数值不做算术）、
# `rank`/`rank_change` 整数、`rank_trend` 枚举文本；`snap_ts` 记响应
# `data.timestamp` 原值（审计用，不参与业务键）。
HOT_POOL_FIELDS = (
    "list_type",
    "stock_code",
    "stock_name",
    "rank",
    "heat",
    "rank_change",
    "rank_trend",
    "snap_ts",
)

# A 股打新日历（issue #332，Spec #309 D7 拍板）：`ipo_calendar` 行 dict 键集——上游
# `a-share/ipo/calendar-list` `item[]` 字段逐字 `thscode/ticker/name/subscription_code/
# subscription_date/listing_date/issue_price` + 两个查询参数列（`market` 取 `sh_sz`/`bj`、
# `status` 取 `upcoming`/`subscribable`/`awaiting_listing`，由 repository.upsert_ipo_calendar
# 按入参强制写入）。`source` 列不进本键集（恒 `'fuyao'`，由写库层按调用方给出的源填）。
# 单位：**`issue_price` 是发行价、单位「元」**——价格不是金额，ADR 0006 的万元约定不适用；
# 日期列 `subscription_date`/`listing_date` 落 `yyyymmdd` 文本（上游 `yyyy-MM-dd` 规范化）。
IPO_CALENDAR_FIELDS = (
    "market",
    "thscode",
    "ticker",
    "name",
    "subscription_code",
    "subscription_date",
    "listing_date",
    "issue_price",
    "status",
)

# 异动监控（issue #330，Spec #309 D4）：`abnormal_monitor` 行 dict 键集。字段取官方
# fuyao `special-data/abnormal-monitor-list` 原值：`monitor_type` 原始业务类型码与
# `monitor_label` 标签文本**逐字保留、不二次分类**（O1/O3 混合：交易所认定 + 平台归类）；
# `thscode` 是上游带交易所后缀的原值（含转债，不剥后缀不换算）；`monitor_start_date`/
# `end_date` 由 `start_date_ms`/`end_date_ms` 按 Asia/Shanghai 折算成 yyyymmdd（`end_date`
# 可空）；上游 null 原样 NULL 不补造。
ABNORMAL_MONITOR_FIELDS = (
    "thscode",
    "stock_name",
    "monitor_start_date",
    "end_date",
    "monitor_type",
    "monitor_label",
    "source",
)

# 集合竞价快照（issue #328，Spec #309 簇 B 行 B1）：`auction_snapshot` 行 dict 键集
# （日期列 `trade_date` 除外，由 repository.upsert_auction_snapshot 传入）。15 列逐字
# 取官方 fuyao `a-share/auction/snapshot` 的 `item[]` 字段名——**只落 `stage=final`**：
# 单位换算全在适配器映射层（ADR 0006/0008）——`auction_volume` 上游是**手** → ×100 落
# 股；`auction_amount`/`float_market_cap` 元 → 万元；`*_pct` 是**百分数值**原值直传；
# `auction_unmatched` 上游原值不换算（可负、单位待验证）。缺失字段一律 NULL 不补造。
AUCTION_SNAPSHOT_FIELDS = (
    "thscode",
    "ticker",
    "name",
    "auction_price",
    "auction_pct",
    "auction_volume",
    "auction_amount",
    "auction_unmatched",
    "auction_turnover_pct",
    "auction_yesterday_ratio_pct",
    "auction_volume_ratio",
    "pre_close_price",
    "open_price",
    "last_price",
    "float_market_cap",
)

# 集合竞价个股机会（issue #341，Spec #309 簇 B 续）：`auction_opportunity` 行 dict 键集
# （业务键 `trade_date` 除外，由 repository.upsert_auction_opportunity_rows 传入）。
# 15 列逐字取官方 fuyao `special-data/auction-stock-opportunities` 的 `item[]` 字段名
# （2026-12-21 探针）：`warn_type`/`warn_name`/`grade`/`explain`/`related_block` 一律
# **逐字落库、不二次分类、不翻译**（上游归类 O3）——单位换算只在适配器映射层。
AUCTION_OPPORTUNITY_FIELDS = (
    "thscode",
    "ticker",
    "name",
    "warn_type",
    "warn_name",
    "warn_timestamp",
    "bid_price",
    "bid_change_ratio",
    "bid_amount",
    "previous_amount",
    "bid_volume",
    "previous_volume",
    "explain",
    "grade",
    "related_block",
)

STRONG_FIELDS = (
    "stock_code",
    "stock_name",
    "latest_price",
    "change_percent",
    "volume",
    "amount",
    "turnover_rate",
    "market_cap",
    "consecutive_boards",
    "industry",
    "reason",
)

LHB_BASIC_FIELDS = (
    "stock_code",
    "stock_name",
    "close_price",
    "change_percent",
    "turnover_rate",
    "lhb_reason",
    "net_buy_amount",
    "buy_amount",
    "sell_amount",
    "total_amount",
)

LHB_DETAIL_FIELDS = (
    "seat_name",
    "seat_code",
    "seat_type",
    "amount",
    "amount_percent",
    "buy_count_3m",
    "sell_count_3m",
    "buy_amount",
    "sell_amount",
    "net_buy_amount",
)

LHB_STATISTIC_FIELDS = (
    "stock_code",
    "stock_name",
    "appear_count_3m",
    "buy_amount_3m",
    "sell_amount_3m",
    "net_buy_3m",
    "buy_seat_count",
    "sell_seat_count",
)

# 个股公告列表（issue #329，Spec #309 簇 D D1'/§5.3）：`stock_notice` 行 dict 键集（10 列）。
# 上游 `GET /api/news/notice/list` 的 item 8 字段里 7 个逐字入列（`seq`/`guid`/`thscode`/
# `title`/`pc_url`/`type`/`note_type`），`date` → `notice_date`、`time` → `publish_time`
# （Spec §5.3 的日期轴命名）。`thscode` 是**查询入参**（响应 item 不含该字段，2026-12-20 探针），
# `publish_time` 由上游 `time`（epoch 秒，科学计数法字符串）换算，`publish_ts` 记同值 epoch
# 秒原值（浮点，审计 + 游标水位比较）。`source`/`created_at` 由库列给出，不在行键集内。
STOCK_NOTICE_FIELDS = (
    "thscode",
    "seq",
    "guid",
    "title",
    "notice_date",
    "publish_time",
    "publish_ts",
    "pc_url",
    "type",
    "note_type",
)

# 重点池快照（issue #329）：`stock_notice_pool` 行 dict 键集（`pool_date` 由
# repository.replace_stock_notice_pool_day 传入）。`sources` 是池来源标签（逗号分隔）：
# 当日 `zt_pool` 三池 ∪ `hot_pool` 当日快照 ∪ `lhb_basic` 当日 ∪ 当日成交额前 75。
STOCK_NOTICE_POOL_FIELDS = (
    "stock_code",
    "thscode",
    "sources",
    "amount_rank",
)

LHB_YYB_CAPITAL_FIELDS = (
    "fetch_date",
    "rank",
    "seat_name",
    "total_amount",
    "buy_amount",
    "sell_amount",
    "net_buy_amount",
    "avg_amount_per_trade",
)

LHB_YYB_MOST_FIELDS = (
    "fetch_date",
    "rank",
    "seat_name",
    "appear_count",
    "buy_amount",
    "buy_count",
    "sell_amount",
    "sell_count",
    "net_buy_amount",
)

# 同花顺官方 fuyao 三大报表（issue #331，Spec #309 D8）：三张自有事实表
# （`income_statement` / `balance_sheet` / `cash_flow_statement`）的行 dict 键集，
# 不含代理列 `id` 与本地 `created_at`。业务键 `(thscode, report_period, report_type)`：
# `report_type` ∈ `annual`/`quarterly` 是上游 `period` 入参原值（`annual` 仅 Q4/FY 的
# 年度累计值，`quarterly` 是年累计到该季的值，同 `report_period` 两者不同口径）。
# 字段口径：**逐字照上游科目名落列，不重命名、不聚合、不换算口径**；`report_period`
# 由 `period_end_ms` 按 Asia/Shanghai 换算 `yyyymmdd`；`report_date_ms`/`period_end_ms`/
# `currency`/`fiscal_year`/`fiscal_period` 原值保留。除 `basic_eps`（元/股）外全是
# **金额列**，上游原币元 → 适配器映射层 ÷10000 落万元（ADR 0006）；`source` 恒 `'fuyao'`。
_FINANCIAL_STATEMENT_META_FIELDS = (
    "thscode",
    "report_period",
    "report_type",
    "fiscal_year",
    "fiscal_period",
    "period_end_ms",
    "report_date_ms",
    "currency",
)

INCOME_STATEMENT_FIELDS = _FINANCIAL_STATEMENT_META_FIELDS + (
    "operating_income",
    "operating_costs",
    "operating_expenses",
    "sales_fee",
    "manage_fee",
    "research_and_development_expenses",
    "operating_profit",
    "interest_expenses",
    "profit_total",
    "income_tax_expense",
    "net_profit",
    "parent_holder_net_profit",
    "basic_eps",
    "source",
)

BALANCE_SHEET_FIELDS = _FINANCIAL_STATEMENT_META_FIELDS + (
    "assets_total",
    "total_current_assets",
    "non_current_nets_total",
    "cash",
    "accounts_receivable",
    "total_debt",
    "holder_equity_total",
    "source",
)

CASH_FLOW_STATEMENT_FIELDS = _FINANCIAL_STATEMENT_META_FIELDS + (
    "act_cash_flow_net",
    "invest_cash_flow_net",
    "financing_cash_flow_net",
    "pay_fixed_assets_etc_cash",
    "pay_dividends_profits_interest_cash",
    "cash_equivalents_net_addition",
    "source",
)

# 报表标识 → (表名, 行字段元组)：适配器/工具层/repository 共用一份映射；键取自上游
# 三个端点（记成 `income`/`balance`/`cash_flow`，与 core 的 `FUYAO_STATEMENT_PATHS`
# 和 `THS_STATEMENT_SECTIONS` 同名）。
FINANCIAL_STATEMENTS = {
    "income": ("income_statement", INCOME_STATEMENT_FIELDS),
    "balance": ("balance_sheet", BALANCE_SHEET_FIELDS),
    "cash_flow": ("cash_flow_statement", CASH_FLOW_STATEMENT_FIELDS),
}

# 海外收盘锚点（issue #436，Spec #431 T5，ADR 0038）：`overseas_daily` 行 dict 键集
# （15 列，含 `source`/`fetch_method`；`fetched_at` 由库默认值/更新语句生成，不在行键集）。
# 价格保留美元/点位原值（不复权、不换算人民币）；`volume` 股（ADR 0008）；`amount`
# 万美元（上游美元成交额 ÷10000，ADR 0006 万元单位、币种 USD；指数行恒 NULL）；
# `pre_close`/`change_percent`/`quote_time` 仅 `fetch_method='quote'` 行可填，
# `daily_k` 行恒 NULL（禁止相邻不复权收盘硬算）。
OVERSEAS_DAILY_FIELDS = (
    "instrument_code",
    "asset_type",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "change_percent",
    "volume",
    "amount",
    "quote_time",
    "source",
    "fetch_method",
)

# 机构一致预期（issue #442 / T8，ADR 0037）：`consensus_forecast` 行 dict 键集（不含
# 本地 `fetched_at` 默认时间列；由 repository.upsert_consensus_forecast_rows 刷新）。
# 业务键 `(stock_code, as_of_date, target_fiscal_year)`；`net_profit_forecast_wan` 万元
# （rawTable 元 ÷10000）、`yoy_pct` 百分数值原值；`query_version` 固定问句模板版本；
# FY 年度映射（as_of 自然年=FY1、FY2=+1、FY3=+2）为推断、待官方确认。
CONSENSUS_FORECAST_FIELDS = (
    "stock_code",
    "as_of_date",
    "target_fiscal_year",
    "net_profit_forecast_wan",
    "yoy_pct",
    "query_version",
)

# 个股主力资金流当日截面（issue #442 / T8，ADR 0037）：`stock_fund_flow` 行 dict 键集
# （不含本地 `fetched_at` 默认时间列）。业务键 `(trade_date, stock_code)`；金额万元
# （rawTable 元 ÷10000）；`as_of_ts` 为实时块分钟戳（>= 当日 15:00）；`reason` 为固定
# 顺序逗号连接触发规则词表（new_in/new_in_streak/vol_surge/gain_top5/loss_top5）。
STOCK_FUND_FLOW_FIELDS = (
    "trade_date",
    "stock_code",
    "main_net_inflow_wan",
    "super_large_net_inflow_wan",
    "as_of_ts",
    "reason",
)
