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
