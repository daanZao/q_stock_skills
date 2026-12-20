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
