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
