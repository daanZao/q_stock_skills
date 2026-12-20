"""同花顺官方数据服务 fuyao REST 股票池适配器（ADR 0024，issue #269/#271）。

承载 `zt_pool` section 的三座股票池（`pool_type` = `'zt'` 涨停 / `'dt'` 跌停 /
`'zb'` 炸板）：官方 REST 为唯一自动采集源（ADR 0024 §2），旧 dataapi 薄封装
（`ths_adapter.ThsAdapter`）保留代码但不再被自动采集调用、亦不做自动回退。
标准库 `urllib.request` 薄封装（先例见 `ths_adapter.py`/`tencent_adapter.py`），
不引新依赖。

官方契约（2026-12-19 复核，本地快照 `docs/api/a-share/limit-up-data.md` 与
`docs/api/README.md` 错误处理段；三池共用同一响应信封、分页与排序参数形状）：

- `GET https://fuyao.aicubes.cn/api/a-share/special-data/limit-up-pool`（zt）
- `GET https://fuyao.aicubes.cn/api/a-share/special-data/limit-down-pool`（dt）
- `GET https://fuyao.aicubes.cn/api/a-share/special-data/limit-break-pool`（zb）

  请求头 `X-api-key: <HITHINK_FINANCE_API_KEY>`。
- query：`date_ms`（交易日上海时区零点毫秒戳，long）、`page`（>=1）、`size`
  （1..200）、`sort_field`（各池白名单；三池都含 `last_price`，故本适配器统一钉
  `SORT_FIELD="last_price"`）、`sort_dir`（asc/desc）。非法 `sort_field` →
  `code=1002`；`page<1` 或 `size` 越界 → `code=1003`。
- 响应信封 `{code, message, request_id, data}`；成功 = HTTP 200 且 `code == 0`。
  `data = {timestamp, pagination:{total,pages,size,page}, item:[...]}`。
- 各池 `item[]` 字段（2026-12-19 复核 + 实测）：

  * zt：`thscode`/`ticker`/`name`/`is_st`/`is_new`/`last_price`/
    `price_change_ratio_pct`/`limit_up_time`(`HH:MM`)/`limit_up_reason`/
    `continue_day_text`/`continue_day_cnt`/`seal_money`/`max_seal_money`。
  * dt：`thscode`/`ticker`/`name`/`last_price`/`price_change_ratio_pct`/
    `first_limit_time`(`HH:MM`)/`last_limit_time`(`HH:MM`)/`turnover_ratio_pct`。
  * zb：`thscode`/`ticker`/`name`/`last_price`/`price_change_ratio_pct`/
    `open_times`(int)/`turnover_ratio_pct`/`turnover`；**实测还返回官方文档未列的
    `first_seal_time`/`last_seal_time`（`HH:MM`）**——本适配器以 `first_seal_time`
    作首封时间（文档未列字段，待官方确认）；`turnover` 官方文档只写「成交额」
    未标单位，按实测与同行量级自洽推为元（÷10000 → 万元），单位仍**待验证/
    待官方确认**。
  * ST 口径：官方池含 ST（如 `*ST启环`；zt 另有 `is_st` 仅展示不筛选），本适配器
    不伪造过滤，原样落库。
  * 落库映射（issue #270 起全部 22 列 `ZT_POOL_FIELDS`，详表见 `map_pool_rows`）：
    zt `is_st`/`is_new`/`max_seal_money`（元÷10000→万元→`max_sealed_amount`）/
    `continue_day_text` 落对应列；zt 接口没有换手率与末次时间字段（`turnover_rate`/
    `last_limit_time` 恒 NULL）。dt/zb `turnover_ratio_pct`→`turnover_rate`（百分数
    原值直传），dt `last_limit_time` / zb `last_seal_time`→`last_limit_time`
    （`HH:MM`→`HHMMSS`，同 `normalize_limit_time`）。无源一律 NULL 不伪造。
- 错误码分档：`1xxx`/`2xxx` 调用方可修复错误（不重试）；`2003` 无权限或 Key
  无效；`4001` 限流（REST 返回 HTTP 429 + `data=null`）；`5xxx` 服务端异常。
- **热榜当前榜（issue #292，ADR 0025）**：同一服务另有两条当前榜端点
  `GET /api/a-share/special-data/hot-stock-list`（A股热股榜单）与
  `GET /api/a-share/special-data/skyrocket-list`（飙升榜），`X-api-key` 与信封同三池，
  但**无分页**（无 `page`/`size`/`pagination`）也无 `date_ms`/排序参数：query 只有
  `period`（`day`|`hour`，默认 `day`）与 `limit`（1..100，默认 30；非法 `period` →
  `code=1002`）。`period=day` 是 24 小时级别滚动榜，实测与 `hot-stock-list-history`
  的当日日榜**不是同一份**（Top30 只重叠 21/30、Top1 不同），故只作「采集时刻快照」
  落 `hot_pool`（`period=day`、`limit=100` 一次取全；`hour` 不采；history 日榜与
  `hot-stock-rank-trend` 不落库——见 `docs/research/2026-12-19-ths-hot-list-fuyao-api.md`）。
  `data = {timestamp, item[]}`（无 `pagination`）；`timestamp` 实测≈请求时刻，仅作审计
  列 `snap_ts`，不作键、不当刷新时点或日切。`item[]` 7 字段：`thscode`/`ticker`/`name`/
  `rank`/`heat`（**字符串**，文档明示保留上游原串，落库 text 不转数值）/`rank_change`
  （整数，上游可 `null` → NULL）/`rank_trend`（`up`/`down`/`flat`/`unknown`），
  热榜不做 ST 过滤也不返回 `is_st`。落库 `HOT_POOL_FIELDS` 8 列（`list_type` 取入参、
  `stock_code`←`ticker` 缺/空白整榜拒绝、`stock_name`←`name`、`rank`、`heat`、
  `rank_change`、`rank_trend`、`snap_ts`←`data.timestamp`；`thscode` 不落库），成功判定与
  失败分派复用 `_request`（同三池：`1xxx`/`2xxx` 不重试、`daily_limited` 立即致命、
  网络错误与 `5xxx` 有界退避）；请求数 = 所选榜单数（1 或 2，两榜间同样守 0.5 秒
  串行最短间隔）。
- **龙虎榜当日榜（issue #313，D4，ADR 0027）**：`GET /api/a-share/special-data/dragon-tiger-list`
  （`board_type=all`、`date=yyyy-MM-dd`；**`date` 仅一年内**，非交易日 `code=1002`、
  超窗 `code=1003`）。`data = {timestamp, board_type, trade_date, count, stock_count,
  stock_items[], hot_money_items[]}`，单次返回全量**不分页**；`board_type=all` 下
  `hot_money_items` 实测为空数组（#303）。`stock_items[]` 实测字段面（#303 §3）：
  `ticker`（6 位，235/235 有值）/`thscode`（**4/235 为 null** → 不作业务键）/
  `name`/`range_days`（**实测取值 `1`/`3`/`10`**，`10` 官方文档未列）/`buy_value`/
  `sell_value`（1/235 为 `null`）/`net_value`/`net_rate`/`change`/`limit_reason`
  （仅 70/235 有值，语义是涨跌停原因/题材标签）/`hot_rank`/`concept_list`/
  `org_net_value`/`hot_money_net_value`；**文档写的 `amount` 235/235 未返回**。
  落库口径（`map_lhb_basic_rows`）：**只接受 `range_days == 1`**（3 日/10 日区间行
  不落 `lhb_basic`，只计数披露）；金额**元 ÷10000 → 万元**（ADR 0006）；
  `total_amount` **置 NULL 不伪造**（fuyao 无对应字段，`amount` 语义是成交额）；
  `lhb_reason` 不由本适配器填（上游无上榜原因 → 组合适配器 `lhb_fuyao_adapter`
  引用交易所官方披露）；`close_price`/`change_percent`/`turnover_rate` 无源 → NULL。
  fuyao 独有 UD 字段（`net_rate`/`hot_rank`/`concept_list`/`org_net_value`/
  fuyao 独有 UD 字段（`net_rate`/`hot_rank`/`concept_list`/`org_net_value`/
  `hot_money_net_value`）**本票不加列、不落库**——新增事实面需另立票。窗口判定
  在 `lhb_window_start`/`lhb_date_in_window`（按查询基准日向前滚动 1 个自然年，
  越界不发请求）；**切换日分流护栏**在 `LHB_FUYAO_SWITCH_DATE` / `lhb_fuyao_carried`
  （`trade_date >= 切换日` 且窗口内才走 fuyao，切换日前一律交易所官方——存量不覆盖，
  ADR 0027 §2）。席位端点 `dragon-tiger-stock-institution` 只给
  `{name, department_id}` 索引 + `org_*` 机构聚合金额、**无逐席金额**，且
  `department_id` 不是交易所 `seat_code` → **不承载 `lhb_stock_detail`**（ADR 0027）。

- **打新日历（issue #332，Spec #309 D7 拍板）**：`GET /api/a-share/ipo/calendar-list`
  两个**必填** query —— `market` ∈ `sh_sz`/`bj`、`status` ∈ `upcoming`/`subscribable`/
  `awaiting_listing` → 每轮 2 × 3 = **6 请求**（每日一次、串行）；`data = {market,
  status, item[]}`（无分页；`market`/`status` 回显查询参数，与请求不符即拒收）；
  `item[]` 字段逐字 `thscode/ticker/name/subscription_code/subscription_date/
  listing_date/issue_price`（2026-12-20 单样本实测）。落库映射 `map_ipo_calendar_rows`
  （`IPO_CALENDAR_FIELDS` 9 列：入参 `market`/`status` + 7 个上游字段）：
  `subscription_date` 与 `listing_date` 由 `yyyy-MM-dd` 规范化为 `yyyymmdd`，
  `listing_date` 上游 `null`（未确定）→ NULL **不补造**；**`issue_price` 单位是元**
  （价格不是金额，ADR 0006 万元约定不适用、不换算）；`thscode`/`subscription_date`
  是业务键，缺/非法**整组拒绝**（不伪造键）。深度未写 → 按天采即积累、不可回补。
- **异动监控（issue #330，Spec #309 D4）**：`GET /api/a-share/special-data/abnormal-monitor-list`
  （`state=current` 当前在监 | `history` 历史在监、`page`、`size` 1..30 缺省 30；实测
  `size=31` → `code=1003`）。`data = {item[], pagination:{page, size, total, has_next}}`，
  **`pagination.total` 可为 null——不把 total 当完整集合**，串行翻页唯一依据
  `pagination.has_next=false`（非布尔即报错不静默截断）。`item[]` 6 字段：`thscode`
  （含交易所后缀，样本含转债）/`name`（可 null）/`start_date_ms`/`end_date_ms`/
  `monitor_type`（原始业务类型码，实测 1/2）/`monitor_label`（实测恒「严重异动」）。
  落库口径（`map_abnormal_monitor_rows`，`ABNORMAL_MONITOR_FIELDS` 7 列）：
  `monitor_type`/`monitor_label` **逐字保留、不二次分类**（O1/O3 混合：交易所认定 + 平台
  归类）；`start_date_ms`/`end_date_ms` 按 `Asia/Shanghai` 折算成 `yyyymmdd`
  （`monitor_start_date` 是业务键、缺失整轮拒绝；`end_date` 可空、上游 null → NULL）；
  `thscode`/`name` 上游 null 原样 NULL 不补造；`source` 恒 `'fuyao'`。
- **集合竞价快照（issue #328，Spec #309 簇 B 行 B1 / §5.2）**：
  `GET /api/a-share/auction/snapshot?stage=final&thscodes=a,b,c`，`thscodes` ≤100 个
  token（**去重前校验**）→ 全市场 5,500+ 代码 = ≥55 请求/轮；`stage=live` 一律不发
  请求（只落 `final`）。响应 `data = {timestamp, auction_phase, data_status, total,
  item[]}`，`timestamp` 是**响应组装时刻**不是行情时间、响应里**没有任何日期字段**
  （实测 2026-12-20 周日 14:00 CST 仍返回 `code=0` + `data_status=final` + 上一交易日
  的 2 行 → 日期轴必须由**本地交易日历**判定，门在 `tools_auction`，不在这里）。
  `item[]` 15 字段逐字映射（`map_auction_snapshot_rows`）：`auction_volume` 上游是
  带小数的**手** → round(×100) 落股（自相矛盾行置 NULL 并计数）、`auction_amount`/`float_market_cap` 元 → 万元、`*_pct` 是
  **百分数值**原值直传、`auction_unmatched` 原值不换算（单位待验证）。
  契约与实测样本条件见常量 `AUCTION_SNAPSHOT_PATH` 上方注释；手册
  `docs/auction-snapshot-cli.md`。
**数据源纪律（ADR 0024 决策 7；官方只写机制、一个数值都不公布）**：#312 起串行节流、
`(1,2,4)` 秒两份有界退避预算、`daily_limited`/`2003`/其余 `1xxx`/`2xxx` 立即致命不重试
这些**未验证缺省**与「待验证」措辞随传输内核下沉 `qstock_core/runtime/fuyao.py` 模块头注，
本模块只引用不复述（`_request` 的行为由该内核提供）。

**传输内核（`BASE_URL`/`TIMEOUT_SEC`/`API_KEY_ENV`/`resolve_api_key`/串行节流与
限流·网络两份有界退避预算/错误码分派）已下沉 `qstock_core.runtime.fuyao`（issue
#312）：`qstock_core` 不得 import 入口包（门禁
`tests/infra/test_core_import_boundaries.py`），而基本面透传面必须住在 core
（ADR 0022 §5），故传输内核落 core、本适配器继承 `FuyaoRestClient` 复用。ADR 0024
的**未验证缺省**（串行 0.5 秒、`(1,2,4)` 秒各最多 3 次重试、`daily_limited`/`2003`/
其余 `1xxx`/`2xxx` 立即致命不重试）与「待验证」措辞、凭证缺失/`2003` 配置错误语义
都在那边（模块头注）；本模块把常量与 `resolve_api_key`/`_http_get_json` 原样再
导出，既有引用点（`probe` 与 `tests/adapters/test_fuyao_*`）不变、行为零漂移。
本模块只保留三池与热榜的端点、分页、映射与探测（另有 #314 的**灾备三面**：
指数历史、指数快照与复权事件旁证——只经显式 `--fallback fuyao` 生效）。

**B 级灾备面（issue #314，ADR 0026 §5：只经显式 `--fallback fuyao` 生效，默认关闭、
不进任何 `default_*` 自动链）**：`fetch_index_daily`（`a-share-index/prices/historical`，
单只 `thscode`、`interval=1d`、区间毫秒戳；近 5 个自然年滚动下界由调用方本地判定，
本适配器不判窗口）、`fetch_indices`（`a-share-index/prices/snapshot`，**必传 `thscodes`**，
降级行 `volume_ratio` 恒 NULL）、`fetch_adjustment_events`（`corporate-actions/
adjustment-factors`，**只读事后旁证**，不写 `stock_qfq_event`、不参与重锚）。
三面的字段形状依据 #302 报告（`docs/research/2026-12-20-fuyao-field-parity-302.md`）
与 `docs/research/2026-12-18-fuyao-hithink-finance-api.md`；
本交付零真实上游请求，指数快照的逐字段名与复权事件端点路径前缀仍属**待验证**。

**个股公告列表（issue #329，Spec #309 簇 D D1'/§5.3，拍板 D3）**：`GET /api/news/notice/list`
按票（`thscode` 必填）、`ctime` 向下翻页、`limit` 1..100。只落**列表元数据 + 原文链接**；
`notice/detail` 的 `summary.items[]` 与 `monthly_report_interpretation...` 是上游生成解读
（O4）→ 不请求、不落库（D5）。游标、池快照与覆盖边界见 `sql/032_stock_notice.sql`、
`tools_notice.py` 与 `docs/stock-notice-cli.md`。

"""

import logging
import math
import re
import urllib.parse
import urllib.request  # 既有测试经本模块 patch urlopen（monkeypatch urllib.request）
from datetime import datetime, timedelta, timezone
from typing import Sequence
from ._num import _first, _int, _num, _wan
from qstock_core.domain.errors import FetchError
# 传输内核再导出（#312 下沉 core）：常量与入口保持原有引用点可用，行为零漂移。
from qstock_core.runtime.fuyao import (
    API_KEY_ENV,
    BASE_URL,
    MIN_INTERVAL_S,
    NETWORK_BACKOFF_S,
    RATE_LIMIT_BACKOFF_S,
    TIMEOUT_SEC,
    FuyaoRestClient,
    RetryableNetworkFailure as _RetryableNetworkFailure,
    http_get_json as _http_get_json,
    resolve_api_key,
)
from qstock_core.utils.dates import today_str

log = logging.getLogger(__name__)

LIMIT_UP_POOL_PATH = "/api/a-share/special-data/limit-up-pool"
LIMIT_DOWN_POOL_PATH = "/api/a-share/special-data/limit-down-pool"
LIMIT_BREAK_POOL_PATH = "/api/a-share/special-data/limit-break-pool"

# 三池端点与池标识（`zt_pool` section 逐池独立成败，见 tools_board._zt_pool_section）
POOLS = ("zt", "dt", "zb")
POOL_PATHS = {
    "zt": LIMIT_UP_POOL_PATH,
    "dt": LIMIT_DOWN_POOL_PATH,
    "zb": LIMIT_BREAK_POOL_PATH,
}
_POOL_LABELS = {"zt": "涨停池", "dt": "跌停池", "zb": "炸板池"}

# 热榜当前榜两端点（issue #292，ADR 0025）：同花顺官方 fuyao special-data 当前榜，
# 与三池同一信封/认证/失败语义，但**无分页**（无 page/size/pagination）、无 date_ms、
# 无 sort_field/sort_dir；参数只有 period（day|hour，默认 day）与 limit（1..100，默认 30）。
# 只取 `period=day`（24 小时级别滚动榜，实测与 hot-stock-list-history 当日日榜不是
# 同一份，见 docs/research/2026-12-19-ths-hot-list-fuyao-api.md §1-4）与 `limit=100`
# （官方上限，单次取全）；`period=hour` 不采（节奏无官方口径、未验证，ADR 0025）；
# `hot-stock-list-history` 日榜与 `hot-stock-rank-trend` 不落库。
HOT_STOCK_LIST_PATH = "/api/a-share/special-data/hot-stock-list"
SKYROCKET_LIST_PATH = "/api/a-share/special-data/skyrocket-list"
HOT_LIST_TYPES = ("hot", "skyrocket")
HOT_LIST_PATHS = {
    "hot": HOT_STOCK_LIST_PATH,
    "skyrocket": SKYROCKET_LIST_PATH,
}
_HOT_LIST_LABELS = {"hot": "A股热股榜单", "skyrocket": "飙升榜"}
# 龙虎榜当日榜端点（issue #313，D4，ADR 0027）：`board_type=all`、`date=yyyy-MM-dd`；
# **`date` 仅一年内**（硬边界，非建议）——窗口外不发请求，由交易所官方适配器承载。
# 单次返回全量、不分页；`range_days` 是当日榜/区间榜的识别标记（实测 `1`/`3`/`10`）。
DRAGON_TIGER_LIST_PATH = "/api/a-share/special-data/dragon-tiger-list"
LHB_BOARD_TYPE = "all"
LHB_RANGE_DAYS_SINGLE = 1
LHB_WINDOW_YEARS = 1  # 官方文档：`date` 仅一年内
# 口径切换日（ADR 0027 §2）：上线后首个交易日。**分流护栏（硬边界，不是披露数字）**：
# `trade_date >= 本常量` 且在一年窗口内才由 fuyao 承载 `lhb_basic`；切换日之前（哪怕
# 仍在一年窗口内）一律走交易所官方——存量行是交易所官方口径的真实历史，不回填、
# 不覆盖、不重采（ADR 0027 §2「存量治理」）。若实际上线日晚于此日，须同步本常量与 ADR。
LHB_FUYAO_SWITCH_DATE = "20261221"

HOT_LIST_PERIOD = "day"
HOT_LIST_LIMIT = 100  # 官方 `limit` 取值范围 1..100、默认 30，取上限一次取全


# 打新日历端点（issue #332，Spec #309 簇 E / D7 拍板）：同花顺官方 fuyao
# `GET /api/a-share/ipo/calendar-list`。**两个查询参数都必填**：`market` ∈
# `sh_sz`（沪深）/ `bj`（北交所）、`status` ∈ `upcoming`（即将申购）/
# `subscribable`（可申购）/ `awaiting_listing`（待上市）→ 每轮 2 × 3 = **6 请求**，
# 每日一次、串行、相邻请求最短间隔 0.5 秒（继承 ADR 0024 的未验证缺省，待验证）。
# 2026-12-20 13:36–13:40 CST 单样本实测（3 次请求：`sh_sz/upcoming`、`bj/upcoming`、
# `sh_sz/awaiting_listing`，串行 1.5 s 间隔，HTTP 200 全部 `code=0`）：
#   `data = {market, status, item[]}`（**无分页**、无 `date_ms`/排序参数；`market`/
#   `status` 回显查询参数），`item[]` 字段逐字：
#   `thscode`（如 `301698.SZ` / `920316.BJ`，样本恒有值，业务键）/
#   `ticker`（6 位代码）/`name`（展示名原值）/`subscription_code`（申购代码，可与
#   `ticker` 不同：`688815.SH` 实测为 `787815`）/`subscription_date`（`yyyy-MM-dd`）/
#   `listing_date`（`yyyy-MM-dd` 或 `null` = 未确定）/`issue_price`（数值、单位**元**，
#   实测 `28.08`/`88.7`，未定价为 `null`）。
# 深度：官方文档未写历史深度 → **按天采即积累；过去的新股日历不可回补**（本票不做
# 历史回补）。`issue_price` 是价格不是金额 → ADR 0006 的万元约定不适用、不 ÷10000。
IPO_CALENDAR_PATH = "/api/a-share/ipo/calendar-list"
IPO_MARKETS = ("sh_sz", "bj")
IPO_STATUSES = ("upcoming", "subscribable", "awaiting_listing")
_IPO_MARKET_LABELS = {"sh_sz": "沪深", "bj": "北交所"}
_IPO_STATUS_LABELS = {
    "upcoming": "即将申购",
    "subscribable": "可申购",
    "awaiting_listing": "待上市",
}

# ---------------------------------------------------------------- 异动监控（#330，Spec #309 D4）
# 官方契约（2026-12-20 真实探针复核，请求条件与结果见手册 docs/abnormal-monitor-cli.md）：
# - `GET /api/a-share/special-data/abnormal-monitor-list`（信封/认证/失败分派同三池）；
# - query：`state`（`current` 当前在监 | `history` 历史在监；缺省 `current`）、`page`（>=1）、
#   `size`（**1..30**，缺省 30；实测 `size=31` → `code=1003`「size is out of range」）；
# - 响应 `data = {item[], pagination:{page, size, total, has_next}}`；**`pagination.total`
#   可为 null**——**不把 total 当完整集合**，翻页唯一依据是 `has_next`；`has_next` 非布尔
#   → 报错不静默截断；`data`/`data.item`/`data.pagination` 缺失同样报错不当空；
# - `item[]` 实测 6 字段：`thscode`（含交易所后缀，样本还含转债 `123270.SZ`）/`name`
#   （可 null）/`start_date_ms`/`end_date_ms`（毫秒戳，实测为上海时区零点）/`monitor_type`
#   （实测取 1/2）/`monitor_label`（实测恒「严重异动」）；`monitor_type`/`monitor_label`
#   两列**逐字原样落库、不二次分类**（O1/O3 混合：交易所认定 + 平台归类）。
ABNORMAL_MONITOR_PATH = "/api/a-share/special-data/abnormal-monitor-list"
ABNORMAL_MONITOR_STATES = ("current", "history")
ABNORMAL_MONITOR_PAGE_SIZE = 30  # 官方 `size` 取值范围 1..30，取上限减少请求数
# 防御：60×30=1800 行 > 实测 history 757 行（2026-12-20 单轮样本）；超限报错不静默截断
ABNORMAL_MONITOR_MAX_PAGES = 60

# 个股公告列表（issue #329，Spec #309 簇 D D1'/§5.3 拍板 D3）：同花顺官方
# `GET /api/news/notice/list`——只落公告**列表元数据 + 原文链接**，`notice/detail` 的
# `summary.items[]`/`monthly_report_interpretation...` 是上游生成解读（O4）→
# **不请求、不落库**（D5 已拍）。
# 上游形状（2026-12-20 探针实测：`600519.SH` 两次串行请求——`limit=5` 不带 ctime、
# 再带上一响应的 `next_ctime`，单轮样本，不外推深度/限流）：
# - `thscode` **必填**（如 `600519.SH`）→ 全市场 5,500 只 = 5,500 请求/日不可行，
#   只按重点池逐票查（池外公司的公告本库没有）；
# - `ctime` 是**向下翻更早一页**的分页入参（实测传上一响应 `next_ctime` 返回更早
#   日期的公告），不是「从某时刻起的新增」游标；
# - `limit` 1..100（官方默认 20）；本适配器缺省取上限 100 减少请求数；
# - `data = {is_classify, items[], next_ctime, total, types[]}`；`items[]` 8 字段
#   `seq/guid/title/time/date/type/pc_url/note_type`——**item 内没有 `thscode`
#   （thscode 是查询入参），也没有逐条 `ctime`**（增量水位取该票已见最新公告的 `time`，
#   设计见 `src/qstock_cli/sql/032_stock_notice.sql` 的 `stock_notice_cursor`）；
# - `time` 与 `next_ctime` 都是**科学计数法 epoch 秒字符串**（如 `1.795795606696029E9`
#   → 2026-11-27T16:06:46Z；`date` 是上海自然日 `yyyy-mm-dd`）；**实测 `time` 的整数部分
#   是日期级 epoch（东八区零点附近）、小数部分与 `seq` 末 6 位一致**（`seq=60715751` →
#   `.715751`）→ 它只是可排序的时点键，不保证是精确到分秒的发布时间（待验证；本适配器
#   原样换算 `publish_time`、原值存 `publish_ts`，不解读语义）；
# - `total` 是参考值：同一票 `limit=5` 不传 ctime 得 919、传 ctime 得 914 → **随游标
#   变化，不可当精确计数、不许用来算页数或家数**（本适配器不返回它）。
NOTICE_LIST_PATH = "/api/news/notice/list"
NOTICE_PAGE_LIMIT = 100  # 官方 `limit` 1..100（默认 20），取上限减少请求数
NOTICE_LIMIT_MIN = 1
_NOTICE_THSCODE_RE = re.compile(r"^[0-9]{6}\.(?:SH|SZ|BJ)$")

# 集合竞价快照端点（issue #328，Spec #309 簇 B 行 B1 / §5.2，D2 拍板「做，数据可以全面
# 一点」）：`GET /api/a-share/auction/snapshot?stage=final|live&thscodes=a,b,c`。
# - `thscodes` ≤ **100 个 token（去重前校验）**：超 100 直接 4xx/参数错，故全市场
#   5,500+ 代码 = **≥55 请求/轮**（`AUCTION_BATCH_MAX = 100`，`tools_auction` 分批）。
# - `stage`：`live`（未定盘）| `final`（定盘后）。**只落 `final`**——`live` 不落库，
#   否则同日多行/半截数据覆盖真值；本适配器在发请求前就拒绝 `live`。
# - 响应 `data = {timestamp, auction_phase, data_status, total, item[]}`：`timestamp` 是
#   **响应组装时刻**（实测 2026-12-20 14:00 CST = 1797746302857，与请求时刻同刻），
#   **不是行情时间**；`auction_phase`（实测 `closed`）与 `data_status`（实测 `final`）
#   只透传披露、不参与日期判定、不落列。响应**没有任何日期字段** → 日期轴 `trade_date`
#   一律取**本地交易日历判定**（`qstock_core.utils.dates.is_trading_day`，门在
#   `tools_auction.fetch_auction_snapshot`）。实测定性**待验证**：2026-12-20（周日）
#   14:00 CST 上游仍返回 `code=0` + `data_status=final` + `auction_phase=closed` + 2 行
#   （上一交易日快照）→ 非交易日/未定盘时点若不设门就会把旧竞价盖到新 `trade_date`。
# - `item[]` 15 字段逐字：`thscode`/`ticker`/`name`/`auction_price`/`auction_pct`/
#   `auction_volume`/`auction_amount`/`auction_unmatched`/`auction_turnover_pct`/
#   `auction_yesterday_ratio_pct`/`auction_volume_ratio`/`pre_close_price`/`open_price`/
#   `last_price`/`float_market_cap`（2026-12-20 单次真实样本 2/2 行全部出现，无一缺失）。
# - 单位（换算只在 `map_auction_snapshot_rows`，ADR 0006/0008）：
#   `auction_volume` **上游是手、且可带小数** → `round(手 × 100)` 落**股**（2026-12-20
#   共 11 行 / 9 只证券的样本：沪深 4 只与北交所 4 只的
#   `auction_amount/auction_price/auction_volume` 全部 == 100，且「手×100 ÷
#   (float_market_cap/last_price) ×100」与 `auction_turnover_pct` 自洽；北交所最小
#   申报 1 股 → 出现 58.79 / 156.75 这种两位小数手，故**不能 `_int` 截断**）；
#   **异常行**：同批 1/11 行（`920097.BJ` N泓毅，新股上市首日）的额与「量已是股」
#   自洽（额/价 = 958,000 = 原量）→ 上游自相矛盾 → 映射层把 `auction_volume` 置 NULL
#   并计数披露 `volume_unit_anomalies`（不写一个可能错 100 倍的值）。
#   `auction_amount`/`float_market_cap` 元 → **万元**（÷10000）；
#   `auction_pct` 是**百分数值**（(auction_price - pre_close_price)/pre_close_price*100
#   = 0.2422 / -0.2547 与响应逐字相等）→ 原值直传；`auction_unmatched` 可负（实测
#   -1978.0），**上游原值不换算、单位未证实（待验证）**。
# - 不可回补（ADR 0025 同族）：竞价只在时点可读，错过就是没有；没跑过的交易日没有行。
AUCTION_SNAPSHOT_PATH = "/api/a-share/auction/snapshot"
AUCTION_STAGE_FINAL = "final"
AUCTION_STAGES = ("live", "final")
AUCTION_BATCH_MAX = 100  # 官方 `thscodes` ≤100 个 token（去重前校验）

# 股票清单（issue #311，Spec #300 D2）：同花顺官方 `meta/tickers/list`。
# 官方契约（2026-12-20 复核 + #302 实采样本，见
# docs/research/2026-12-20-fuyao-field-parity-302.md §1/§4.1）：
# - `GET /api/meta/tickers/list?asset_type=a-share&limit=10000&offset=0`；
#   取尽规则 = 循环 `offset += limit` 直到 `len(item) < limit`（#302 实测 5,587 条
#   在 limit=10000 下 1 请求取尽；保留循环防未来突破 10,000）。
# - `ticker` 恒 6 位 = 库内 `stock_code`；`thscode == ticker + "." + exchange`
#   （单次快照 0 条不一致），`exchange ∈ {SH, SZ, BJ}`。
# - `name` 是**展示名**（`XD`/`N` 前缀、`-U/-W/-UW` 后缀、截断、全半角，77/5,580
#   与库内不同）→ 不覆盖库内既有 `stock_name`（写库层策略，见
#   `stock_list_refresh` 与 `repository._UPSERT_STOCK_LIST_SQL`）。
# - `list_date`/`end_date`/`last_trade_date` 不落列（#311 Q2，schema 不改）。
# - `data.timestamp` 是秒级 Unix 时间戳（#302 实测 1797732000 ≈ 2026-12-20
#   10:00:20 CST，与热榜毫秒戳不同），只透传作台账/披露的 `snapshot_ts`，不解读。
TICKERS_LIST_PATH = "/api/meta/tickers/list"
TICKER_LIST_ASSET_TYPE = "a-share"
TICKER_LIST_LIMIT = 10000  # 官方 `limit` 上限 10000（单页取尽；分页按 offset 递增）
TICKER_LIST_MAX_PAGES = 10  # 防御：10×10000=100,000 行 > 全市场，超限报错不静默截断
TICKER_EXCHANGES = ("SH", "SZ", "BJ")
# ---------------------------------------------------------------- 指数与复权事件（#314，ADR 0026 §5）
# 灾备显式开关 `--fallback fuyao` 的三个作用面中，本适配器承载其中两面的上游请求：
#   * `index_daily`：`GET /api/a-share-index/prices/historical`（单只、`interval=1d`，
#     区间 `start`/`end` 毫秒戳；#302 §3.1 探针原文
#     `/api/a-share-index/prices/historical?thscode=000300.SH&interval=1d&start=..&end=..`）。
#     指数历史只有**近 5 个自然年滚动下界**（#302 §3.2：越界 `code=1003` +
#     `data=null`，不是静默截断），窗口判定由调用方 `qstock_cli.fuyao_fallback`
#     在**发请求之前**本地做（不靠上游 `1003` 兜底，ADR 0026 §5.2）。
#   * `market_indices`：`GET /api/a-share-index/prices/snapshot`（**必传 `thscodes`**，
#     不支持空入参枚举全量；实测见 `docs/research/2026-12-19-ths-fuyao-source-triage.md`
#     §1/§2）。本面**没有 `volume_ratio`（量比）** → 降级行恒 NULL 并披露。
#   * `stock_qfq_event` 事后旁证：`corporate-actions/adjustment-factors`（单只、
#     `thscode` 不接受逗号，可传 `from`/`to`；只返回 `dividend_per_share`/
#     `per_share_bonus`，**不返回** `event_type`/`record_date`/`adjust_factor`）。
#     **只读比对，不写任何行、不参与重锚**（ADR 0026 §5.2）。
# 以上三端点的**字段形状**来自 #302 报告（`docs/research/2026-12-20-fuyao-field-parity-302.md`）
# 与 `docs/research/2026-12-18-fuyao-hithink-finance-api.md`；
# 本交付（#314）**零真实上游请求**，指数快照面的逐字段名与复权事件的端点路径前缀仍属
# **待验证**（首次真实使用前不得写成已验证结论，见 ADR 0026 §7 V1–V10）。
INDEX_HISTORICAL_PATH = "/api/a-share-index/prices/historical"
INDEX_SNAPSHOT_PATH = "/api/a-share-index/prices/snapshot"
ADJUSTMENT_FACTORS_PATH = "/api/a-share/corporate-actions/adjustment-factors"
INDEX_INTERVAL = "1d"  # REST 文档唯一枚举（#302 §4.3）
END_OF_DAY_MS = 86_399_000  # end 取当日 23:59:59（与 #302 §3.1 探针一致）

# 指数代码（库内 6 位无后缀）→ fuyao `thscode`（带交易所后缀）**显式白名单**：
# #302 §4.3 硬要求——`thscode` 必须是 `code + "." + 交易所`，而库内 `index_code` 是 6 位
# 无后缀；`000001` 既是指数（上证指数）也是平安银行，故**只走本白名单常量，不做前缀猜**。
# 白名单外代码（如自定义指数）→ 不降级、只报错（`FetchError`）。
# 覆盖集 = `qstock_core.domain.indices.MAJOR_INDICES`（main #319 已由 7→9，新增 000852/000680），
# 测试 `tests/adapters/test_fuyao_index_adapter.py` 断言两者集合相等。
# 2026-12-20 12:55–12:56 CST 实测（`a-share-index/prices/historical`，`interval=1d`，区间 20261211–20261218，
# 串行 4 次请求、间隔 2.0 s、单次样本，HTTP 200 全部 `code=0`）：
#   000852.SH → code=0 / 6 根 bar；000680.SH → code=0 / 6 根 bar
#   000852.CSI / 000680.CSI → `code=1002 Unknown thscode`（后缀必须是 .SH，不是 .CSI）
# 仍属单样本，长期稳定性与其他指数形态**待验证**（ADR 0026 §7 V7）。
INDEX_THSCODES: dict[str, str] = {
    "000001": "000001.SH",
    "399001": "399001.SZ",
    "399006": "399006.SZ",
    "000300": "000300.SH",
    "000016": "000016.SH",
    "000905": "000905.SH",
    "000688": "000688.SH",
    "000852": "000852.SH",
    "000680": "000680.SH",
}
INDEX_THSCODE_TO_CODE: dict[str, str] = {
    v: k for k, v in INDEX_THSCODES.items()
}


def index_thscode(index_code: str) -> str:
    """指数代码 → fuyao `thscode`（白名单查表，不做前缀猜测）。"""
    thscode = INDEX_THSCODES.get(str(index_code or "").strip())
    if thscode is None:
        raise FetchError(
            f"fuyao 指数代码未在 thscode 白名单内：{index_code!r}"
            f"（白名单：{', '.join(sorted(INDEX_THSCODES))}）——不做前缀猜，不降级"
        )
    return thscode


def stock_thscode(stock_code: str) -> str:
    """个股代码 → fuyao `thscode`（`ticker + "." + 交易所`，交易所走既有 `market_of`）。"""
    from qstock_core.domain.codes import market_of

    code = str(stock_code or "").strip()
    return f"{code}.{market_of(code).upper()}"


def _date_from_ms(value) -> str | None:
    """毫秒戳 → `yyyymmdd`（按东八区折算；缺失/非法 → None，不伪造）。"""
    ms = _int(value)
    if ms is None:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000, _TZ8).strftime("%Y%m%d")
    except (OverflowError, OSError, ValueError):
        return None


def _require_price_fields(row: dict, *, context: str) -> None:
    """映射后校验：四价全空视为上游字段契约不符（报错，不写空壳行、不伪造）。"""
    if all(row.get(k) is None for k in ("open", "high", "low", "close")):
        raise FetchError(
            f"fuyao {context} 映射后四价全空：上游字段名与映射契约不符，"
            "报错不写空壳行（不伪造）"
        )

# 凭证环境变量与节流/退避常量（`API_KEY_ENV` / `MIN_INTERVAL_S` /
# `RATE_LIMIT_BACKOFF_S` / `NETWORK_BACKOFF_S`）**不在本模块重复定义**：唯一来源是
# `qstock_core.runtime.fuyao`（#312 下沉），本模块只 import 后原样再导出（见文件头
# import 段）。改 core 的值即全局生效；就地再赋值一份会让 CLI 侧引用点继续读到旧值
# （评审 R2），故本模块不许再写一份定义。
PAGE_SIZE = 200  # 官方 `size` 取值范围 1..200，取上限减少请求数
MAX_PAGES = 50  # 防御：pages 超上限报错而非静默截断（50×200=10000 行 > 全市场）

# 排序参数钉住官方白名单值：排序只影响分页顺序，全池落库不依赖顺序；显式传参避免
# 上游默认值漂移（sort_field 白名单外 → code=1002，sort_dir 仅 asc/desc）。
# 三池白名单都含 `last_price`（2026-12-19 复核），故三池通用同一组排序参数。
SORT_FIELD = "last_price"
SORT_DIR = "desc"

_TZ8 = timezone(timedelta(hours=8))
_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")


def date_ms(trade_date: str) -> int:
    """交易日 `yyyymmdd` → 官方 `date_ms`（上海时区零点 Unix 毫秒戳）。"""
    day = datetime.strptime(trade_date, "%Y%m%d").replace(tzinfo=_TZ8)
    return int(day.timestamp() * 1000)


def lhb_window_start(reference_date: str) -> str:
    """fuyao 龙虎榜 `date` 可查询下界（yyyymmdd）：按**查询基准日**向前滚动 1 个自然年。

    窗口是相对查询时刻（不是相对目标交易日）的滚动边界：官方文档明写 `date` 仅一年内，
    超窗 `code=1003`。闰日（2/29）前一年无 2/29 时取 2/28——保守，不把越界日算作窗口内。
    """
    ref = datetime.strptime(reference_date, "%Y%m%d")
    year = ref.year - LHB_WINDOW_YEARS
    try:
        start = ref.replace(year=year)
    except ValueError:
        start = ref.replace(year=year, day=28)
    return start.strftime("%Y%m%d")


def lhb_date_in_window(trade_date: str, reference_date: str) -> bool:
    """目标交易日是否落在 fuyao 一年窗口内（`[下界, 基准日]` 两端含）。

    窗口外一律**不发请求**（`FuyaoAdapter.fetch_lhb` 直接抛错），由组合适配器
    `lhb_fuyao_adapter.FuyaoLhbAdapter` 改走交易所官方。切换日之前（但仍在窗口内）
    的分流由 `lhb_fuyao_carried` 判，不由本函数判。
    """
    return lhb_window_start(reference_date) <= trade_date <= reference_date


def lhb_fuyao_carried(trade_date: str, reference_date: str) -> bool:
    """该交易日的 `lhb_basic` 是否由 fuyao 承载（ADR 0027 §1/§2 的**分流护栏**）。

    两道闸门都过才走 fuyao：① `trade_date >= LHB_FUYAO_SWITCH_DATE`（切换日前的存量行是
    交易所官方口径的真实历史，不回填、不覆盖）；② 落在 fuyao 一年 `date` 窗口内
    （`[基准日-1 年, 基准日]`，越界不发请求）。任一不满足 → 整日交回交易所官方。

    工具层重试判定也读这个判据（fuyao 承载的日期在 `_request` 内已有 3 次限流 + 3 次
    网络退避预算 → 链上不叠同源重试，ADR 0027 §11）。
    """
    return (
        trade_date >= LHB_FUYAO_SWITCH_DATE
        and lhb_date_in_window(trade_date, reference_date)
    )


def normalize_limit_time(value) -> str | None:
    """官方时间字段（zt `limit_up_time` / dt `first_limit_time` / zb `first_seal_time`，
    `HH:MM`）→ 库内 `HHMMSS`（ADR 0024 §5：历史零迁移）。

    缺失/非 `HH:MM`（或 `HH:MM:SS`）形态/越界 → None（不伪造）。
    """
    if value is None:
        return None
    match = _TIME_RE.match(str(value).strip())
    if not match:
        return None
    hour, minute, second = match.group(1), match.group(2), match.group(3) or "00"
    if int(hour) > 23 or int(minute) > 59 or int(second) > 59:
        return None
    return f"{int(hour):02d}{minute}{second}"


def _open_times_text(value) -> str | None:
    """炸板池 `open_times`（int）→ `zb_info` 文本（与旧源 open_num→zb_info 同构）。

    None/空/非法 → None（不伪造）。
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    n = _int(value)
    return None if n is None else str(n)


def _bool_or_none(value) -> bool | None:
    """上游布尔字段 → 库内 boolean：缺失/None → None，否则 `bool(value)`。

    保留 JSON `false`（不把 `False` 误当缺失），不伪造。
    """
    if value is None:
        return None
    return bool(value)

def map_pool_rows(items: list[dict], pool_type: str = "zt") -> list[dict]:
    """fuyao 三池 `item[]` → `zt_pool` 落库行（产出全部 22 列 `ZT_POOL_FIELDS`）。

    以同花顺为准；**上游不给的列一律 NULL，不补零不伪造**。字段映射
    （库内列 ↔ 上游字段，按池）：

    | 库列 | zt | dt | zb |
    | --- | --- | --- | --- |
    | `pool_type` | `'zt'` | `'dt'` | `'zb'` |
    | `stock_code` | `ticker`（缺/空白 → 整日拒绝抛 FetchError） | 同 | 同 |
    | `stock_name` | `name` | `name` | `name` |
    | `latest_price` | `last_price` | `last_price` | `last_price` |
    | `change_percent` | `price_change_ratio_pct` | 同 | 同 |
    | `limit_up_time` | `limit_up_time` | `first_limit_time` | `first_seal_time` |
    | `consecutive_boards` | `continue_day_cnt` | None | None |
    | `sealed_amount` | `seal_money` 元÷10000→万元 | None | None |
    | `reason_type` | `limit_up_reason`（null/空→None） | None | None |
    | `zb_info` | None | None | `open_times` → 文本 |
    | `amount` | None | None | `turnover` 元÷10000→万元 |
    | `is_st` | `is_st`（保留 False；None→None） | None | None |
    | `is_new` | `is_new`（保留 False；None→None） | None | None |
    | `max_sealed_amount` | `max_seal_money` 元÷10000→万元 | None | None |
    | `turnover_rate` | None（zt 接口无换手率字段） | `turnover_ratio_pct` | 同 |
    | `continue_day_text` | `continue_day_text`（空→None） | None | None |
    | `last_limit_time` | None（zt 只有单一 `limit_up_time`） | `last_limit_time` | `last_seal_time` |
    | 其余列 | None | None | None |

    - 时间一律 `normalize_limit_time`（`HH:MM`→`HHMMSS`，非法→None）：zt 取涨停
      时间 `limit_up_time`；dt 取首次跌停时间 `first_limit_time`；zb 取首封时间
      `first_seal_time`（**实测返回而官方文档未列**，待官方确认）；`last_limit_time`
      取 dt `last_limit_time` / zb `last_seal_time`（同样实测返回、官方字段表未列）。
    - `stock_code` ← `ticker`（6 位纯代码，与库内既有格式一致；非 `thscode`）；
      业务键不可伪造：**任一 `ticker` 缺失/空白整日拒绝抛 `FetchError`**（不把
      空串 `zfill(6)` 成 `000000`，照 lhb「异常行整日拒绝」先例），三池同样生效。
    - `latest_price` ← `last_price`（元，未复权原价，ADR 0024 §1）；
      `change_percent` ← `price_change_ratio_pct`（百分数原值，不再 ×100）；
      `sealed_amount`/`max_sealed_amount`/`amount` 元 ÷ 10000 → 万元（ADR 0006）；
      `turnover_rate` ← `turnover_ratio_pct`（百分数原值直传，不再换算）。
    - `is_st`/`is_new` 保留 JSON `false`（缺失/None → None，否则 `bool(value)`）；
      `continue_day_text` 空串 → None。
    - 无源列恒 NULL，不补零不伪造：`zt_price`（涨停价）、`limit_up_type`（板型）、
      `volume`、`industry`、`dt_price` 三池均无源；`amount`（zb `turnover` →
      万元）与 `zb_info`（zb `open_times` → 文本）只有炸板池有源；
      `consecutive_boards`/`sealed_amount`/`reason_type`/`is_st`/`is_new`/
      `max_sealed_amount`/`continue_day_text` 只有涨停池有源；
      `turnover_rate`/`last_limit_time` 只有跌停池与炸板池有源（zt 无换手率字段、
      只有单一 `limit_up_time`）。
    - `thscode` 不落库；ST 口径：官方池含 ST（不伪造过滤），原样落库。
    """
    if pool_type not in POOLS:
        raise ValueError(
            f"未知 pool_type: {pool_type!r}（可选: {', '.join(POOLS)}）"
        )
    label = _POOL_LABELS[pool_type]
    rows: list[dict] = []
    for index, item in enumerate(items):
        ticker = str(item.get("ticker") or "").strip()
        if not ticker:
            raise FetchError(
                f"fuyao {label}第 {index} 行缺 ticker：业务键不可伪造，整日拒绝落库"
            )
        if pool_type == "zt":
            limit_up_time = normalize_limit_time(item.get("limit_up_time"))
            last_limit_time = None  # zt 只有单一 limit_up_time，无末次时间字段
        elif pool_type == "dt":
            limit_up_time = normalize_limit_time(item.get("first_limit_time"))
            last_limit_time = normalize_limit_time(item.get("last_limit_time"))
        else:
            limit_up_time = normalize_limit_time(item.get("first_seal_time"))
            # zb 的 last_seal_time 实测返回、官方字段表未列（待官方确认）
            last_limit_time = normalize_limit_time(item.get("last_seal_time"))
        rows.append(
            {
                "pool_type": pool_type,
                "stock_code": ticker.zfill(6),
                "stock_name": item.get("name"),
                "latest_price": _num(item.get("last_price")),
                "change_percent": _num(item.get("price_change_ratio_pct")),
                "zt_price": None,  # 上游不给 → NULL（不伪造）
                "volume": None,  # 上游不给 → NULL
                "amount": (  # 只有炸板池有源：turnover 元 → 万元
                    _wan(item.get("turnover")) if pool_type == "zb" else None
                ),
                "limit_up_time": limit_up_time,
                "limit_up_type": None,  # 上游不给 → NULL（板型）
                "consecutive_boards": (
                    _int(item.get("continue_day_cnt")) if pool_type == "zt" else None
                ),
                "industry": None,  # 上游不给 → NULL
                "dt_price": None,  # 上游不给 → NULL
                "zb_info": (  # 只有炸板池有源：open_times → 文本
                    _open_times_text(item.get("open_times"))
                    if pool_type == "zb"
                    else None
                ),
                "sealed_amount": (  # 只有涨停池有源：seal_money 元 → 万元
                    _wan(item.get("seal_money")) if pool_type == "zt" else None
                ),
                "reason_type": (
                    (item.get("limit_up_reason") or None)
                    if pool_type == "zt"
                    else None
                ),
                "is_st": (  # 只有涨停池有源：保留 JSON false
                    _bool_or_none(item.get("is_st")) if pool_type == "zt" else None
                ),
                "is_new": (  # 只有涨停池有源：保留 JSON false
                    _bool_or_none(item.get("is_new")) if pool_type == "zt" else None
                ),
                "max_sealed_amount": (  # 只有涨停池有源：max_seal_money 元 → 万元
                    _wan(item.get("max_seal_money")) if pool_type == "zt" else None
                ),
                "turnover_rate": (  # zt 接口无换手率字段；dt/zb 百分数原值直传
                    _num(item.get("turnover_ratio_pct"))
                    if pool_type in ("dt", "zb")
                    else None
                ),
                "continue_day_text": (  # 只有涨停池有源：空串 → None
                    (item.get("continue_day_text") or None)
                    if pool_type == "zt"
                    else None
                ),
                "last_limit_time": last_limit_time,
            }
        )
    return rows


def map_limit_up_pool_rows(
    items: list[dict], pool_type: str = "zt"
) -> list[dict]:
    """zt 池映射入口（保留既有函数名与行为）；实现见 `map_pool_rows`。"""
    return map_pool_rows(items, pool_type)


def _heat_text(value) -> str | None:
    """热榜 `heat` → 库内 text：保留上游原始字符串（文档明示不转数值、不做算术）。

    缺失/None/空串 → None（不伪造）。
    """
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def map_hot_list_rows(
    items: list[dict], list_type: str = "hot", snap_ts: int | None = None
) -> list[dict]:
    """fuyao 当前热榜 `item[]` → `hot_pool` 落库行（产出全部 8 列 `HOT_POOL_FIELDS`）。

    current 两端点（`hot-stock-list` / `skyrocket-list`）同构（2026-12-19 一手调研
    `docs/research/2026-12-19-ths-hot-list-fuyao-api.md` §3.1）。字段映射
    （库列 ← 上游）：

    | 库列 | 上游 | 说明 |
    | --- | --- | --- |
    | `list_type` | 入参 | `hot` A股热股榜单 / `skyrocket` 飙升榜 |
    | `stock_code` | `ticker` | 6 位纯代码；缺/空白 → **整榜拒绝抛 FetchError**（业务键不可伪造） |
    | `stock_name` | `name` | 上游原值（热榜不做 ST 过滤，名称原样落库） |
    | `rank` | `rank` | 名次（1 起，整数） |
    | `heat` | `heat` | 上游原串 text（不转数值、不做算术） |
    | `rank_change` | `rank_change` | 名次差整数；上游 `null`/缺失 → None |
    | `rank_trend` | `rank_trend` | `up`/`down`/`flat`/`unknown`；空串/缺失 → None |
    | `snap_ts` | `data.timestamp`（入参） | 榜单时间戳原值（实测≈请求时刻，仅审计） |

    `thscode` 不落库（可回推）；**上游不给的字段一律 NULL 不伪造**。
    """
    if list_type not in HOT_LIST_TYPES:
        raise ValueError(
            f"未知 list_type: {list_type!r}（可选: {', '.join(HOT_LIST_TYPES)}）"
        )
    label = _HOT_LIST_LABELS[list_type]
    rows: list[dict] = []
    for index, item in enumerate(items):
        ticker = str(item.get("ticker") or "").strip()
        if not ticker:
            raise FetchError(
                f"fuyao {label}第 {index} 行缺 ticker：业务键不可伪造，整榜拒绝落库"
            )
        rows.append(
            {
                "list_type": list_type,
                "stock_code": ticker.zfill(6),
                "stock_name": item.get("name"),
                "rank": _int(item.get("rank")),
                "heat": _heat_text(item.get("heat")),
                "rank_change": _int(item.get("rank_change")),
                "rank_trend": (item.get("rank_trend") or None),
                "snap_ts": snap_ts,
            }
        )
    return rows


def _ipo_date(value, *, field: str, context: str) -> str | None:
    """打新日历日期字段 → `yyyymmdd`（上游给 `yyyy-MM-dd`，也接受 `yyyymmdd`）。

    空/None → None（不伪造）。**非空但形态不可解 → 抛 `FetchError`**：上游改了日期
    形态属契约不符，不静默当缺失（否则会把未确定日期误当已确定 NULL）。
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    digits = text.replace("-", "")
    if len(digits) == 8 and digits.isdigit():
        try:
            datetime.strptime(digits, "%Y%m%d")
        except ValueError:
            pass
        else:
            return digits
    raise FetchError(
        f"fuyao {context} {field}={value!r} 不是 yyyy-MM-dd/yyyymmdd 日期："
        "上游字段形态与契约不符，不伪造日期"
    )


def map_ipo_calendar_rows(
    items: list[dict], market: str = "sh_sz", status: str = "upcoming"
) -> list[dict]:
    """fuyao 打新日历 `item[]` → `ipo_calendar` 落库行（产出全部 9 列 `IPO_CALENDAR_FIELDS`）。

    上游 `GET /api/a-share/ipo/calendar-list`（#332，Spec #309 D7；2026-12-20 单样本
    实测字段形状）。字段映射（库列 ← 上游）：

    | 库列 | 上游 | 说明 |
    | --- | --- | --- |
    | `market` | 入参 | `sh_sz`（沪深）/ `bj`（北交所） |
    | `status` | 入参 | `upcoming` / `subscribable` / `awaiting_listing`（阶段查询原值） |
    | `thscode` | `thscode` | 上游原值（`301698.SZ`）；**业务键**；缺/空白 → **整组拒绝**（不伪造键）|
    | `ticker` | `ticker` | 6 位代码；缺/空白 → None |
    | `name` | `name` | 上游展示名原值（不过滤 ST、不规范化） |
    | `subscription_code` | `subscription_code` | 申购代码（可与 `ticker` 不同）；缺/空白 → None |
    | `subscription_date` | `subscription_date` | `yyyy-MM-dd`→`yyyymmdd`；**业务键 + 日期主轴**；缺/非法 → **整组拒绝** |
    | `listing_date` | `listing_date` | `yyyy-MM-dd`→`yyyymmdd`；上游 `null`（未确定）→ None，**不补造**；非法形态 → 报错 |
    | `issue_price` | `issue_price` | 发行价，**单位「元」**（价格不是金额：ADR 0006 的万元约定不适用，**不 ÷10000**）；`null` → None |

    - 同一只票在 `upcoming`/`subscribable`/`awaiting_listing` 三个查询里会重复返回 →
      落库一律幂等 upsert（业务键 `(market, thscode, subscription_date)`；
      `status` 只作列，见 `repository.upsert_ipo_calendar`）。同组内业务键重复由
      写库层 last-wins 去重。
    - 上游不给的字段（中签率 / 上市涨幅等）**不落列也不伪造**。
    """
    if market not in IPO_MARKETS:
        raise ValueError(
            f"未知 market: {market!r}（可选: {', '.join(IPO_MARKETS)}）"
        )
    if status not in IPO_STATUSES:
        raise ValueError(
            f"未知 status: {status!r}（可选: {', '.join(IPO_STATUSES)}）"
        )
    context = f"打新日历（{market}/{status}）"
    rows: list[dict] = []
    for index, item in enumerate(items):
        thscode = str(item.get("thscode") or "").strip()
        if not thscode:
            raise FetchError(
                f"fuyao {context}第 {index} 行缺 thscode：业务键不可伪造，整组拒绝落库"
            )
        raw_subscription_date = item.get("subscription_date")
        subscription_date = _ipo_date(
            raw_subscription_date, field="subscription_date", context=context
        )
        if subscription_date is None:
            raise FetchError(
                f"fuyao {context}第 {index} 行（{thscode}）缺 subscription_date="
                f"{raw_subscription_date!r}：申购日是日期主轴与业务键，不伪造"
            )
        ticker = str(item.get("ticker") or "").strip() or None
        subscription_code = str(item.get("subscription_code") or "").strip() or None
        rows.append(
            {
                "market": market,
                "thscode": thscode,
                "ticker": ticker,
                "name": item.get("name"),
                "subscription_code": subscription_code,
                "subscription_date": subscription_date,
                "listing_date": _ipo_date(
                    item.get("listing_date"), field="listing_date", context=context
                ),
                # 发行价单位为元（价格不是金额）：ADR 0006 万元约定不适用，
                # 此处原样落数值、**绝不 ÷10000**。
                "issue_price": _num(item.get("issue_price")),
                "status": status,
            }
        )
    return rows


def map_abnormal_monitor_rows(items: list[dict]) -> list[dict]:
    """fuyao 异动监控 `item[]` → `abnormal_monitor` 落库行（产出全部 7 列
    `ABNORMAL_MONITOR_FIELDS`，issue #330 / Spec #309 D4）。

    字段映射（库列 ← 上游）：

    | 库列 | 上游 | 说明 |
    | --- | --- | --- |
    | `thscode` | `thscode` | **原值**（含交易所后缀，如 `603778.SH`）；不剥后缀、不换算 `stock_code`；上游 `null`/空 → NULL **不补造** |
    | `stock_name` | `name` | 原值；上游 `null`/空 → NULL **不补造** |
    | `monitor_start_date` | `start_date_ms` | 按 `Asia/Shanghai` 折算 `yyyymmdd`；**业务键：缺失/非法 → 整轮拒绝抛 FetchError**（不伪造日期轴） |
    | `end_date` | `end_date_ms` | 同法折算；上游 `null`/非法 → NULL 不补造（不在业务键内：同日可有多段监控区间） |
    | `monitor_type` | `monitor_type` | **原始业务类型码（整数）逐字保留、不二次分类**；缺失 → 整轮拒绝（业务键） |
    | `monitor_label` | `monitor_label` | 上游标签文本**原样落库，不改写上游标签语义**；空/缺失 → NULL |
    | `source` | 常量 | 恒 `'fuyao'` |

    语义（字典同口径）：交易所认定 + 平台归类 = **O1/O3 混合**——「某票自某日起进入异动
    监控期」是交易所公开认定的事实（O1），`monitor_type`/`monitor_label` 的归类码与标签
    文本是平台口径（O3），故两列不猜不改写。业务键
    `(thscode, monitor_start_date, monitor_type)`：同一票可多段区间、同一区间可同时有
    两个 `monitor_type`（实测 `688066.SH` 20261127 同时有 type=1 与 type=2）。
    """
    rows: list[dict] = []
    for index, item in enumerate(items):
        start_date = _date_from_ms(item.get("start_date_ms"))
        if start_date is None:
            raise FetchError(
                f"fuyao 异动监控第 {index} 行缺 start_date_ms：监控起始日是业务键，"
                "不伪造日期轴，整轮拒绝落库"
            )
        monitor_type = _int(item.get("monitor_type"))
        if monitor_type is None:
            raise FetchError(
                f"fuyao 异动监控第 {index} 行缺 monitor_type：业务键不可伪造，整轮拒绝落库"
            )
        raw_thscode = item.get("thscode")
        thscode = str(raw_thscode).strip() if raw_thscode is not None else ""
        raw_name = item.get("name")
        name = str(raw_name).strip() if raw_name is not None else ""
        raw_label = item.get("monitor_label")
        label = str(raw_label).strip() if raw_label is not None else ""
        rows.append(
            {
                # 上游 null/空白原样 NULL（不补造，也不拒绝：不是我们造得出来的键）
                "thscode": thscode or None,
                "stock_name": name or None,
                "monitor_start_date": start_date,
                "end_date": _date_from_ms(item.get("end_date_ms")),
                "monitor_type": monitor_type,
                "monitor_label": label or None,
                "source": "fuyao",
            }
        )
    return rows


def parse_epoch_seconds(value) -> float | None:
    """上游 `time`/`next_ctime` → epoch 秒浮点（**原值，不取整**）。

    2026-12-20 探针实测两处都是**科学计数法字符串**（`1.795795606696029E9` =
    1795795606.696029 秒）；也容忍数字与十进制字符串。缺失/空白/非数值/非有限/非正数
    → None（不伪造 0）。不取整是有意的：水位比较要能区分同一秒内的先后公告。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        seconds = float(value)
    else:
        try:
            seconds = float(str(value).strip())
        except (TypeError, ValueError):
            return None
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return seconds


def require_notice_thscode(thscode) -> str:
    """公告列表 `thscode` 必填且形如 `600519.SH`（上游按票查询）→ 规范化值。

    非字符串 / 空 / 缺交易所后缀 / 未知交易所 → `FetchError`（不发请求、不落库）。
    """
    if isinstance(thscode, str):
        value = thscode.strip().upper()
        if _NOTICE_THSCODE_RE.match(value):
            return value
    raise FetchError(
        f"fuyao 公告列表 thscode 必填且形如 600519.SH（上游按票查询），得到 {thscode!r}"
    )


def map_notice_list_items(items: list[dict], thscode: str) -> list[dict]:
    """fuyao 公告列表 `data.items[]` → `stock_notice` 落库行（产出全部 10 列
    `STOCK_NOTICE_FIELDS`）。上游形状见模块头注「个股公告列表」（2026-12-20 探针）。

    字段映射（库列 ← 上游）：

    | 库列 | 上游 | 说明 |
    | --- | --- | --- |
    | `thscode` | 入参（响应 item 无该字段） | `600519.SH`；必填、非入参形态整页拒绝 |
    | `seq` | `seq` | **原串**（不转整数）；缺/空白 → 整页拒绝（业务键不可伪造） |
    | `guid` | `guid` | 辅助唯一键原值；空/缺失 → None |
    | `title` | `title` | 上游原值 |
    | `notice_date` | `date` | 上游原值 `yyyy-mm-dd`（上海自然日，不改写） |
    | `publish_time` | `time` | epoch 秒（科学计数法字符串）→ UTC `timestamptz` |
    | `publish_ts` | `time` | 同值 epoch 秒原值浮点（游标水位比较 + 审计，不取整） |
    | `pc_url` | `pc_url` | 原文链接（只存链接，不抓正文） |
    | `type` | `type` | 上游原值（实测 `null`）；空串 → None |
    | `note_type` | `note_type` | 上游公告类型编码原值；空串 → None |

    **上游不给的字段一律 NULL 不伪造**；`time` 缺失/不可解析 → `publish_time` 与
    `publish_ts` 皆 None。只落列表元数据：`summary`/`monthly_report_interpretation`
    属 `notice/detail`（O4 上游生成解读）→ 不请求、不落库。
    """
    thscode_value = require_notice_thscode(thscode)
    rows: list[dict] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise FetchError(
                f"fuyao 公告列表第 {index} 行不是对象（thscode={thscode_value}）：整页拒绝落库"
            )
        seq = str(item.get("seq") or "").strip()
        if not seq:
            raise FetchError(
                f"fuyao 公告列表第 {index} 行缺 seq（thscode={thscode_value}）："
                "业务键不可伪造，整页拒绝落库"
            )
        seconds = parse_epoch_seconds(item.get("time"))
        guid = item.get("guid")
        guid_text = str(guid).strip() if guid not in (None, "") else None
        type_value = item.get("type")
        note_type = item.get("note_type")
        rows.append(
            {
                "thscode": thscode_value,
                "seq": seq,
                "guid": guid_text or None,
                "title": item.get("title"),
                "notice_date": item.get("date"),
                "publish_time": (
                    datetime.fromtimestamp(seconds, tz=timezone.utc)
                    if seconds is not None
                    else None
                ),
                "publish_ts": seconds,
                "pc_url": item.get("pc_url"),
                "type": None if type_value in (None, "") else str(type_value),
                "note_type": None if note_type in (None, "") else str(note_type),
            }
        )
    return rows


_AUCTION_THSCODE_RE = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")


def normalize_auction_thscode(value: object) -> str | None:
    """竞价快照 `thscode`（`600519.SH`）→ 规范形；非法 → None（不伪造）。

    规则与 `thscode_to_stock_code` 同口径：`<6 位数字>.<SH|SZ|BJ>`，大小写不敏感、
    容忍首尾空白；规范形一律大写。业务键列 `NOT NULL`，映射层缺/非法整批拒绝。
    """
    if not isinstance(value, str):
        return None
    token = value.strip().upper()
    return token if _AUCTION_THSCODE_RE.match(token) else None


def _auction_volume_shares(item: dict) -> tuple[int | None, bool]:
    """竞价量 → **股**：`(股数或 None, 单位自洽异常标记)`。

    上游 `auction_volume` 单位**实测为手且可带小数**（2026-12-20 11 行样本 / 9 只
    证券：沪深 5 只与北交所 4 只的 `auction_amount / auction_price / auction_volume`
    全部 == 100，且「×100 ÷（`float_market_cap`/`last_price`）×100」与
    `auction_turnover_pct` 自洽；北交所新规最小申报 1 股 → 出现 58.79 / 156.75 这种
    两位小数手）→ `round(手 × 100)` 落股（ADR 0008）。**不能用 `_gu`**（`_int` 会截掉
    小数手：58.79 手应 = 5,879 股，不是 5,800）。

    自洽检查（不猜、不补造）：若 `auction_amount`、`auction_price`、`auction_volume`
    齐全，用 `额 / 价` 反推股数并与「按手 ×100」/「按股 ×1」两种读法比相对误差；
    **按手差 >5% 且按股差 <1%** → 该行上游自相矛盾（实测 1/11 行：`920097.BJ`
    新股首日 N泓毅，额的量级只与「量已是股」自洽）→ `auction_volume` 置 **None**
    并置异常标记（调用方计数披露，不写一个可能错 100 倍的值）。
    """
    raw = _num(item.get("auction_volume"))
    if raw is None:
        return None, False
    price = _num(item.get("auction_price"))
    amount = _num(item.get("auction_amount"))
    if price and amount and raw:
        implied = amount / price
        if implied > 0:
            err_lots = abs(implied - raw * 100) / implied
            err_bare = abs(implied - raw) / implied
            if err_lots > 0.05 and err_bare < 0.01:
                return None, True
    return int(round(raw * 100)), False


def map_auction_snapshot_rows(items: list[dict]) -> list[dict]:
    """fuyao 集合竞价快照 `item[]` → `auction_snapshot` 落库行（15 列 `AUCTION_SNAPSHOT_FIELDS`）。

    字段逐字取官方 `a-share/auction/snapshot` 的 `item[]`（2026-12-20 真实样本 2/2 行
    全部出现；未见证字段走宽容解析 → None 不补造）。单位换算**只在本函数**（ADR 0006/0008）：

    | 库列 | 上游字段 | 换算 |
    | --- | --- | --- |
    | `thscode` | `thscode` | 原值（规范大写）；缺/非法 → **整批拒绝**抛 `FetchError`（业务键不可伪造） |
    | `ticker` | `ticker` | 原值（6 位纯代码；缺失 → NULL） |
    | `name` | `name` | 上游展位名原值（XD/ST 前缀不剥离） |
    | `auction_price` | `auction_price` | 元，原值 |
    | `auction_pct` | `auction_pct` | **百分数值原值直传**（(auction_price-pre_close_price)/pre_close_price*100 实测相等） |
    | `auction_volume` | `auction_volume` | **上游手（可带小数）→ round(×100) 落股**（ADR 0008）；单位自相矛盾的行置 NULL + 计数（`_auction_volume_shares`） |
    | `auction_amount` | `auction_amount` | 元 ÷10000 → **万元** |
    | `auction_unmatched` | `auction_unmatched` | **原值不换算**（可负；单位未证实 → 待验证） |
    | `auction_turnover_pct` | 同名 | 百分数值原值 |
    | `auction_yesterday_ratio_pct` | 同名 | 百分数值原值 |
    | `auction_volume_ratio` | 同名 | 原值 |
    | `pre_close_price` / `open_price` / `last_price` | 同名 | 元，原值 |
    | `float_market_cap` | `float_market_cap` | 元 ÷10000 → **万元** |
    """
    rows: list[dict] = []
    for index, item in enumerate(items):
        thscode = normalize_auction_thscode(item.get("thscode"))
        if thscode is None:
            raise FetchError(
                f"fuyao 集合竞价快照第 {index} 行缺/非法 thscode"
                f"（{item.get('thscode')!r}）：业务键不可伪造，整批拒绝落库"
            )
        rows.append(
            {
                "thscode": thscode,
                "ticker": item.get("ticker"),
                "name": item.get("name"),
                "auction_price": _num(item.get("auction_price")),
                "auction_pct": _num(item.get("auction_pct")),
                "auction_volume": _auction_volume_shares(item)[0],
                "auction_amount": _wan(item.get("auction_amount")),
                "auction_unmatched": _num(item.get("auction_unmatched")),
                "auction_turnover_pct": _num(item.get("auction_turnover_pct")),
                "auction_yesterday_ratio_pct": _num(
                    item.get("auction_yesterday_ratio_pct")
                ),
                "auction_volume_ratio": _num(item.get("auction_volume_ratio")),
                "pre_close_price": _num(item.get("pre_close_price")),
                "open_price": _num(item.get("open_price")),
                "last_price": _num(item.get("last_price")),
                "float_market_cap": _wan(item.get("float_market_cap")),
            }
        )
    return rows


def map_auction_snapshot_result(items: list[dict]) -> dict:
    """`map_auction_snapshot_rows` + 单位自洽计数（供适配器披露用，不落列）。

    返回 `{"rows": [...], "volume_unit_anomalies": int}`：`volume_unit_anomalies` 是
    「上游量与额/价自相矛盾、`auction_volume` 已置 NULL 不猜」的行数（见
    `_auction_volume_shares`）。0 出现在正常轮次；>0 时调用方应在响应/台账披露。
    """
    rows = map_auction_snapshot_rows(items)
    anomalies = sum(1 for item in items if _auction_volume_shares(item)[1])
    return {"rows": rows, "volume_unit_anomalies": anomalies}


_TICKER_RE = re.compile(r"^\d{6}$")


def thscode_to_stock_code(thscode: object) -> str | None:
    """同花顺 `thscode`（`ticker.exchange`，如 `600519.SH` / `920097.BJ`）→ 6 位 `stock_code`。

    纯字符串映射（#302：`thscode == ticker + "." + exchange`，5,587/5,587 一致）：
    必须 `<6 位数字>.<SH|SZ|BJ>`（交易所大小写不敏感，空白容忍）。任何不符
    （缺后缀、未知交易所、非 6 位数字、空值/非字符串）→ None（非法不伪造，
    调用方跳过并计数）。
    """
    if not isinstance(thscode, str):
        return None
    code, sep, exchange = thscode.strip().upper().partition(".")
    if not sep or exchange not in TICKER_EXCHANGES or not _TICKER_RE.match(code):
        return None
    return code


def stock_code_to_thscode(stock_code: object, exchange: object) -> str | None:
    """6 位 `stock_code` + 交易所（`SH`/`SZ`/`BJ`）→ `thscode`（`600519.SH`）。

    反向映射：代码必须 6 位数字、交易所必须 `SH`/`SZ`/`BJ`（大小写不敏感）；
    任一非法 → None（不伪造）。
    """
    code = str(stock_code or "").strip()
    ex = str(exchange or "").strip().upper()
    if not _TICKER_RE.match(code) or ex not in TICKER_EXCHANGES:
        return None
    return f"{code}.{ex}"


def map_stock_list_items(items: list[dict]) -> dict:
    """fuyao `meta/tickers/list` `item[]` → 清单落库行与跳过计数（`stock_list`，issue #311）。

    返回 `{"rows": [{"stock_code", "stock_name"}], "skipped": int, "reasons": {...}}`：
    - `stock_code` ← `ticker`（必须 **恰好 6 位数字**；不 `zfill`、不伪造）；
    - `stock_name` ← `name`（同花顺**展示名**原样透传，是否覆盖库内名称由写库层
      决定——`stock_list_refresh` + `repository._UPSERT_STOCK_LIST_SQL` 保留库内
      既有名称，只补空名）；
    - 行级校验（任一失败**跳过该行并计数**，不整表拒绝也不伪造）：
      `missing_ticker`（缺 `ticker`/空白）、`invalid_ticker`（非 6 位数字）、
      `thscode_mismatch`（给了 `thscode` 但与 `ticker` 不自洽，含非法形态）、
      `missing_name`（缺/空白，`stock_name` 为 NOT NULL 列）、
      `duplicate_ticker`（同一代码重复出现，保留首次出现）；
    - `list_date`/`end_date`/`last_trade_date`/`last_delivery_date`/`exchange`/
      `thscode` **不落列也不进落库行**（#311 Q2：schema 不改）；
    - 跳过行逐条记 log（含计数），不静默丢弃。
    """
    reasons = {
        "missing_ticker": 0,
        "invalid_ticker": 0,
        "thscode_mismatch": 0,
        "missing_name": 0,
        "duplicate_ticker": 0,
    }
    rows: list[dict] = []
    seen: set[str] = set()
    skipped_samples: list[str] = []
    for index, item in enumerate(items):
        raw_ticker = item.get("ticker")
        ticker = raw_ticker.strip() if isinstance(raw_ticker, str) else ""
        if not ticker:
            reasons["missing_ticker"] += 1
            skipped_samples.append(f"第{index}行:missing_ticker")
            continue
        if not _TICKER_RE.match(ticker):
            reasons["invalid_ticker"] += 1
            skipped_samples.append(f"第{index}行:invalid_ticker")
            continue
        raw_thscode = item.get("thscode")
        if raw_thscode is not None and str(raw_thscode).strip():
            if thscode_to_stock_code(raw_thscode) != ticker:
                reasons["thscode_mismatch"] += 1
                skipped_samples.append(f"第{index}行:thscode_mismatch")
                continue
        raw_name = item.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) else ""
        if not name:
            reasons["missing_name"] += 1
            skipped_samples.append(f"第{index}行:missing_name")
            continue
        if ticker in seen:
            reasons["duplicate_ticker"] += 1
            skipped_samples.append(f"第{index}行:duplicate_ticker:{ticker}")
            continue
        seen.add(ticker)
        rows.append({"stock_code": ticker, "stock_name": name})
    skipped = sum(reasons.values())
    if skipped:
        log.warning(
            "fuyao 股票清单跳过 %d 行（不伪造业务键/名称）：%s；样本：%s",
            skipped, reasons, skipped_samples[:5],
        )
    return {"rows": rows, "skipped": skipped, "reasons": reasons}
# ---------------------------------------------------------------- 指数与复权事件映射（#314）
def map_index_daily_rows(items: list[dict]) -> list[dict]:
    """fuyao 指数历史 `item[]` → `index_daily` 落库行（bar 键同 `BAR_FIELDS`）。

    字段映射（#302 §3.3 实测 bar 字段集 7 个）：

    | 库列 | 上游 | 说明 |
    | --- | --- | --- |
    | `trade_date` | `date_ms`（交易日 CST 零点毫秒戳） | **业务键，缺失即报错**（不伪造） |
    | `open`/`high`/`low`/`close` | `open_price`/`high_price`/`low_price`/`close_price` | 四价全空 → 报错（字段契约不符） |
    | `volume` | `volume` | 股（ADR 0008，上游原值） |
    | `amount` | `turnover` | 元 ÷ 10000 → 万元（ADR 0006） |
    | `amplitude`/`change_percent`/`change_amount`/`turnover_rate` | **无源** | 恒 NULL，**不伪造**；降级时在响应与台账披露 |

    `data.adjust` 恒 `null`（指数无复权语义），库内 `index_daily` 本就无 adj 列。
    """
    rows: list[dict] = []
    for index, item in enumerate(items):
        trade_date = _date_from_ms(item.get("date_ms"))
        if trade_date is None:
            raise FetchError(
                f"fuyao 指数日线第 {index} 根缺 date_ms：交易日是业务键，不伪造"
            )
        row = {
            "trade_date": trade_date,
            "open": _num(item.get("open_price")),
            "high": _num(item.get("high_price")),
            "low": _num(item.get("low_price")),
            "close": _num(item.get("close_price")),
            "volume": _int(item.get("volume")),  # 股（ADR 0008）
            "amount": _wan(item.get("turnover")),  # 元 ÷ 10000 → 万元（ADR 0006）
            "amplitude": None,  # 上游不给 → NULL（不伪造）
            "change_percent": None,
            "change_amount": None,
            "turnover_rate": None,
        }
        _require_price_fields(row, context=f"指数日线 {trade_date}")
        rows.append(row)
    return rows


# 指数快照列 ← 上游字段候选（**字段名待验证**：#314 零真实上游请求，指数快照端点
# 的逐字段名未做过一手核对；按 `a-share/prices/snapshot` 的命名习惯取候选，
# 映射后对「四价全空」直接报错而不是写空壳行——首轮真实使用须先对拍字段名）。
_INDEX_SNAPSHOT_FIELDS: dict[str, tuple[str, ...]] = {
    "latest_price": ("last_price", "latest_price", "price"),
    "change_percent": ("price_change_ratio_pct", "change_percent"),
    "change_amount": ("price_change", "change_amount"),
    "volume": ("volume",),
    "amount": ("turnover", "amount"),  # 元 → 万元
    "amplitude": ("amplitude_ratio_pct", "amplitude"),
    "high": ("high_price", "high"),
    "low": ("low_price", "low"),
    "open": ("open_price", "open"),
    "pre_close": ("prev_price", "pre_close"),
}


def map_index_snapshot_rows(items: list[dict], trade_date: str) -> list[dict]:
    """fuyao 指数快照 `item[]` → `market_indices` 落库行（`INDEX_FIELDS` 全列）。

    - `index_code`：上游 `thscode` 反查 `INDEX_THSCODES` 白名单（`000300.SH` → `000300`）；
      白名单外 `thscode` → 报错（响应与请求契约不符，不静默丢行）。
    - `index_name`：**本地白名单常量**（`qstock_core.domain.indices.INDEX_NAMES`）——
      上游指数快照不带名称字段，该列 NOT NULL 由本地常量填，披露里注明来源是本地常量。
    - `volume_ratio`（量比）：**上游无源，恒 NULL 并披露**（ADR 0026 §5.2/§5.6）。
    - `trade_date`：**入参**（本地交易日历判定，ADR 0026 §5.7）——fuyao 快照
      `data.timestamp` 是响应时刻，不作行情日期。
    - 金额元 → 万元（ADR 0006）、成交量股（ADR 0008）在映射层换算。
    """
    from qstock_core.domain.indices import INDEX_NAMES

    rows: list[dict] = []
    for index, item in enumerate(items):
        thscode = str(item.get("thscode") or "").strip()
        code = INDEX_THSCODE_TO_CODE.get(thscode)
        if code is None:
            raise FetchError(
                f"fuyao 指数快照第 {index} 行 thscode={thscode!r} 不在白名单内："
                "响应与请求契约不符，不静默丢行"
            )
        row: dict = {
            "trade_date": trade_date,
            "index_code": code,
            "index_name": INDEX_NAMES.get(code),
            "volume_ratio": None,  # 上游无源 → NULL，响应与台账同时披露
        }
        for column, keys in _INDEX_SNAPSHOT_FIELDS.items():
            raw = _first(item, *keys)
            if column == "amount":
                row[column] = _wan(raw)
            elif column == "volume":
                row[column] = _int(raw)
            else:
                row[column] = _num(raw)
        _require_price_fields(row, context=f"指数快照 {thscode}")
        rows.append(row)
    return rows


def map_adjustment_event_rows(items: list[dict]) -> list[dict]:
    """fuyao 复权事件 `item[]` → 旁证比对用的最小事件记录（**只读，不落库**）。

    上游只给 `ex_date`（或 dump 口径的 `ex_date_ms`）/`dividend_per_share`/
    `per_share_bonus`，**不返回** `event_type`/`record_date`/`adjust_factor`
    （#302 / `docs/research/2026-12-18-fuyao-hithink-finance-api.md` §2）→
    本结构只表达「某日有事件 + 每股分红/送转」，不能当 `stock_qfq_event` 的行源。
    """
    events: list[dict] = []
    for index, item in enumerate(items):
        raw_date = item.get("ex_date")
        ex_date: str | None = None
        if isinstance(raw_date, str) and raw_date.strip():
            text = raw_date.strip().replace("-", "")
            if len(text) == 8 and text.isdigit():
                ex_date = text
            elif text.isdigit():
                ex_date = _date_from_ms(int(text))
        elif raw_date is not None:
            ex_date = _date_from_ms(raw_date)
        if ex_date is None:
            ex_date = _date_from_ms(item.get("ex_date_ms"))
        if ex_date is None:
            raise FetchError(
                f"fuyao 复权事件第 {index} 条缺 ex_date/ex_date_ms：事件日不可伪造"
            )
        events.append(
            {
                "ex_date": ex_date,
                "dividend_per_share": _num(item.get("dividend_per_share")),
                "per_share_bonus": _num(item.get("per_share_bonus")),
            }
        )
    return events


def map_lhb_basic_rows(
    items: list[dict], trade_date: str
) -> tuple[list[dict], dict]:
    """fuyao 龙虎榜 `stock_items[]` → `lhb_basic` 落库行（ADR 0027）。

    只接受 **`range_days == 1`** 的当日榜行；`3`（3 日榜）与 `10`（10 日严重异常
    波动榜，官方文档未列）**不落 `lhb_basic`**（Q3：业务键 `(trade_date,
    stock_code, lhb_reason)` 语义是「当日因某原因上榜」，区间累计是另一种事实），
    只按取值计数进 `range_days_dropped` 供台账披露。`range_days` 缺失同样不落。

    字段映射（库列 ← 上游）：

    | 库列 | 上游 | 说明 |
    | --- | --- | --- |
    | `stock_code` | `ticker` | 6 位纯代码；缺/空白 → **整日拒绝抛 FetchError**（业务键不可伪造）|
    | `stock_name` | `name` | 原值 |
    | `buy_amount` | `buy_value` | 元 ÷10000 → 万元（ADR 0006）|
    | `sell_amount` | `sell_value` | 同上；上游 `null`（1/235）→ NULL 不伪造 |
    | `net_buy_amount` | `net_value` | 同上；上游原值，**不由 buy−sell 反推** |
    | `total_amount` | — | **恒 NULL**：fuyao 无对应字段（文档的 `amount` 语义是「成交额」且实测 235/235 未返回）→ 不伪造（#303 §5.4）|
    | `lhb_reason` | — | **恒空串**：上游无上榜原因（`limit_reason` 是涨跌停题材，**不得冒充**）；上榜原因由组合适配器引用交易所官方披露 |
    | `close_price`/`change_percent`/`turnover_rate` | — | 无源 → NULL（`change` 是小数涨跌幅，×100 换算未拍板，本票不落）|

    fuyao 独有字段 `net_rate`/`hot_rank`/`concept_list`/`org_net_value`/
    `hot_money_net_value` 属上游已算 UD，**本票不加列、不落库**（新增事实面需另立票）。
    同股当日多条 `range_days == 1` 行 → 业务键重复 → 抛 FetchError（整日拒绝）。
    """
    rows: list[dict] = []
    dropped: dict[str, int] = {}
    seen: set[str] = set()
    for index, item in enumerate(items):
        ticker = str(item.get("ticker") or "").strip()
        if not ticker:
            raise FetchError(
                f"fuyao 龙虎榜第 {index} 行缺 ticker：业务键不可伪造，整日拒绝落库"
            )
        range_days = _int(item.get("range_days"))
        if range_days != LHB_RANGE_DAYS_SINGLE:
            key = "missing" if range_days is None else str(range_days)
            dropped[key] = dropped.get(key, 0) + 1
            continue
        code = ticker.zfill(6)
        if code in seen:
            raise FetchError(
                f"fuyao 龙虎榜业务键重复（{code} range_days=1）：整日拒绝落库"
            )
        seen.add(code)
        rows.append(
            {
                "trade_date": trade_date,
                "stock_code": code,
                "stock_name": item.get("name"),
                "close_price": None,  # 上游不给 → NULL
                "change_percent": None,  # `change` 换算未拍板 → NULL
                "turnover_rate": None,  # 上游不给 → NULL
                "lhb_reason": "",  # 上游无上榜原因；不伪造（见函数注）
                "net_buy_amount": _wan(item.get("net_value")),
                "buy_amount": _wan(item.get("buy_value")),
                "sell_amount": _wan(item.get("sell_value")),
                "total_amount": None,  # fuyao 无对应字段 → NULL 不伪造
            }
        )
    return rows, {"range_days_dropped": dropped}


class FuyaoAdapter(FuyaoRestClient):
    """fuyao 官方 REST 三池股票池源（`zt_pool` 唯一自动采集源，ADR 0024 §2）。

    `fetch_pool(trade_date, pool_type)` 按 `date_ms` 逐页取指定池（`pool_type` ∈
    zt 涨停 / dt 跌停 / zb 炸板，`size=200`，串行 + 最短间隔 0.5 秒 + 限流/网络两份
    有界退避预算），映射为全部 22 列落库行（`ZT_POOL_FIELDS`；三池共用同一信封、
    分页与校验逻辑）。
    `fetch_zt_pool` / `fetch_dt_pool` / `fetch_zb_pool` 为三池薄包装（`tools_board`
    经 `fetch_section_with_fallback([adapter], f"{pool}_pool", ...)` 逐池调用）。
    失败一律抛 `FetchError`；成功但当日无池数据返回空列表（不是错误）。
    股票清单（issue #311，Spec #300 D2）走同类的 `fetch_stock_list` /
    `fetch_stock_list_result`（`meta/tickers/list`，清单链主源），节流与失败分派
    同样复用 `_request`（#312 起传输内核在 `qstock_core.runtime.fuyao.FuyaoRestClient`，
    本类只拼端点与映射）。旧 dataapi 薄封装（`ths_adapter.ThsAdapter`）保留代码但
    不再被调用、不做回退。
    """

    name = "fuyao"

    def __init__(
        self,
        api_key: str | None = None,
        *,
        sleep=None,
        timeout: float | None = None,
        today=None,
    ) -> None:
        # 传输内核（串行节流与 `_request` 的退避预算/错误码分派）继承
        # `qstock_core.runtime.fuyao.FuyaoRestClient`（#312 下沉）；本类只补
        # 龙虎榜一年窗口的查询基准日（yyyymmdd；测试注入固定值，生产用本地当日）。
        super().__init__(api_key, sleep=sleep, timeout=timeout)
        self._today = today if today is not None else today_str

    # ------------------------------------------------------------ 单页请求（三池）
    def _request_page(
        self, api_key: str, ms: int, page: int, pool_type: str = "zt"
    ) -> dict:
        """三池单页请求：拼 `date_ms/page/size/sort_*` query 后走 `_request`。"""
        params = urllib.parse.urlencode(
            {
                "date_ms": ms,
                "page": page,
                "size": PAGE_SIZE,
                "sort_field": SORT_FIELD,
                "sort_dir": SORT_DIR,
            }
        )
        url = f"{BASE_URL}{POOL_PATHS[pool_type]}?{params}"
        return self._request(api_key, url, context=f"page={page}")

    # ------------------------------------------------------------ 三池抓取
    def fetch_pool(self, trade_date: str, pool_type: str) -> list[dict]:
        """按 `date_ms` 逐页取指定池（`pool_type` ∈ zt/dt/zb）→ 22 列落库行。

        缺 Key 在当前函数的第一行解析（发任何请求之前）→ 配置错误 FetchError。
        分页按官方 `pagination.pages`；`pages` 缺失或超过 `MAX_PAGES` 报错而不是
        静默截断。当日无池数据 → 空列表（正常语义，非错误）。三池共用同一分页/
        校验/映射路径（同构），仅端点与字段来源按池不同（见 `map_pool_rows`）。
        """
        if pool_type not in POOLS:
            raise FetchError(
                f"fuyao 未知池类型：{pool_type!r}（可选: {', '.join(POOLS)}）"
            )
        label = _POOL_LABELS[pool_type]
        api_key = resolve_api_key(self._api_key)
        try:
            ms = date_ms(trade_date)
        except ValueError as exc:
            raise FetchError(
                f"fuyao 交易日非法：{trade_date!r}（需 yyyymmdd）"
            ) from exc
        items: list[dict] = []
        page = 1
        while True:
            payload = self._request_page(api_key, ms, page, pool_type)
            data = payload.get("data")
            data = data if isinstance(data, dict) else {}
            raw_items = data.get("item")
            if isinstance(raw_items, list):
                items.extend(r for r in raw_items if isinstance(r, dict))
            pagination = data.get("pagination")
            pagination = pagination if isinstance(pagination, dict) else {}
            pages = _int(pagination.get("pages"))
            if pages is None or pages < 1:
                raise FetchError(
                    f"fuyao {label}响应缺 pagination.pages（page={page}）："
                    "无法确认已取全，不静默截断"
                )
            if pages > MAX_PAGES:
                raise FetchError(
                    f"fuyao {label} pagination.pages={pages} 超过上限 {MAX_PAGES}"
                    f"（size={PAGE_SIZE}）：报错不静默截断"
                )
            if page >= pages:
                break
            page += 1
        total = _int(pagination.get("total"))
        if total is not None and total != len(items):
            log.warning(
                "fuyao %s pagination.total=%s 与实取行数 %d 不一致（%s）",
                label, total, len(items), trade_date,
            )
        return map_pool_rows(items, pool_type)

    def fetch_zt_pool(self, trade_date: str) -> list[dict]:
        """涨停池（`pool_type='zt'`）：`fetch_pool(trade_date, "zt")` 薄包装。"""
        return self.fetch_pool(trade_date, "zt")

    def fetch_dt_pool(self, trade_date: str) -> list[dict]:
        """跌停池（`pool_type='dt'`）：`fetch_pool(trade_date, "dt")` 薄包装。"""
        return self.fetch_pool(trade_date, "dt")

    def fetch_zb_pool(self, trade_date: str) -> list[dict]:
        """炸板池（`pool_type='zb'`）：`fetch_pool(trade_date, "zb")` 薄包装。"""
        return self.fetch_pool(trade_date, "zb")

    # ------------------------------------------------------------ 个股公告列表（#329）
    def fetch_notice_list(
        self,
        thscode: str,
        ctime: str | None = None,
        limit: int = NOTICE_PAGE_LIMIT,
    ) -> dict:
        """同花顺公告列表（**单票**）→ `{"thscode", "items", "next_ctime"}`。

        语义与边界见模块头注「个股公告列表」（2026-12-20 探针）：
        - `thscode` 必填（`600519.SH`），格式非法 → `FetchError` 不发请求；
        - `ctime` 仅在给定时入参（首页不带；下游传上一响应的 `next_ctime` 翻更早一页）；
        - `limit` 只接受 1..100 的整数（越界/非整数/`bool` → `FetchError` 不发请求），
          缺省取上限 100 减少请求数；
        - 成功但 `items: []` → 空行（上游确认该票本页无公告，正常语义）；响应缺 `data`
          或 `data.items` → `FetchError`，**不静默当空公告列表**；
        - `total` 是参考值（实测同票随 `ctime` 变 919→914）：不返回、不参与计数或分页；
        - 只请求列表端点，**不请求 `news/notice/detail`**（上游生成解读 O4 不落库）；
        - 节流与失败分派复用本类 `_request`（同「数据源纪律」：串行 0.5 秒加两份有界
          退避预算，`daily_limited`/`2003`/其余 `1xxx`/`2xxx` 立即致命不重试）。
        """
        thscode_value = require_notice_thscode(thscode)
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not (NOTICE_LIMIT_MIN <= limit <= NOTICE_PAGE_LIMIT)
        ):
            raise FetchError(
                f"fuyao 公告列表 limit 必须为 {NOTICE_LIMIT_MIN}..{NOTICE_PAGE_LIMIT} "
                f"的整数：{limit!r}"
            )
        api_key = resolve_api_key(self._api_key)
        query = {"thscode": thscode_value, "limit": limit}
        if ctime is not None and str(ctime).strip():
            query["ctime"] = str(ctime).strip()
        url = f"{BASE_URL}{NOTICE_LIST_PATH}?{urllib.parse.urlencode(query)}"
        payload = self._request(api_key, url, context=f"thscode={thscode_value}")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise FetchError(
                f"fuyao 公告列表响应缺 data（thscode={thscode_value}）：无法确认该票公告"
            )
        raw_items = data.get("items")
        if not isinstance(raw_items, list):
            raise FetchError(
                f"fuyao 公告列表响应缺 data.items（thscode={thscode_value}）："
                "无法确认该票公告，不静默当空列表"
            )
        next_ctime = data.get("next_ctime")
        return {
            "thscode": thscode_value,
            "items": map_notice_list_items(raw_items, thscode_value),
            "next_ctime": None if next_ctime in (None, "") else str(next_ctime),
        }

    # ------------------------------------------------------------ 热榜当前榜（ADR 0025）
    def fetch_hot_list(
        self,
        list_type: str = "hot",
        period: str = HOT_LIST_PERIOD,
        limit: int = HOT_LIST_LIMIT,
    ) -> list[dict]:
        """当前热榜快照（`hot-stock-list` 热股榜 / `skyrocket-list` 飙升榜）→ `hot_pool` 行。

        官方 current 端点**无分页**（无 page/size/pagination）：单次请求即该榜当前全量，
        `period` 固定 `day`（24 小时级别滚动榜，实测与 `hot-stock-list-history` 当日
        日榜不是同一份，ADR 0025 只落采集时刻快照）、`limit` 取官方上限 100。缺 Key
        在发任何请求之前解析（配置错误 FetchError）。成功但 `item` 为空列表 → 空列表
        （上游确认该榜为空，正常语义）；响应缺 `data` 或 `data.item` → FetchError 不静默
        当空榜（避免空列表触发删空当日快照）。节流与失败分派复用本类 `_request`
        （串行 0.5 秒 + 限流/网络两份有界退避预算，ADR 0024 的未验证缺省待验证）。
        """
        if list_type not in HOT_LIST_TYPES:
            raise FetchError(
                f"fuyao 未知热榜类型：{list_type!r}（可选: {', '.join(HOT_LIST_TYPES)}）"
            )
        api_key = resolve_api_key(self._api_key)
        params = urllib.parse.urlencode({"period": period, "limit": limit})
        url = f"{BASE_URL}{HOT_LIST_PATHS[list_type]}?{params}"
        payload = self._request(api_key, url, context=f"list_type={list_type}")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise FetchError(
                f"fuyao {_HOT_LIST_LABELS[list_type]}响应缺 data（list_type={list_type}）："
                "无法确认榜单内容"
            )
        raw_items = data.get("item")
        if not isinstance(raw_items, list):
            raise FetchError(
                f"fuyao {_HOT_LIST_LABELS[list_type]}响应缺 data.item（list_type={list_type}）："
                "无法确认榜单内容，不静默当空榜"
            )
        items = [r for r in raw_items if isinstance(r, dict)]
        return map_hot_list_rows(items, list_type, _int(data.get("timestamp")))

    # ------------------------------------------------------------ 打新日历（#332，D7）
    def fetch_ipo_calendar(
        self, market: str = "sh_sz", status: str = "upcoming"
    ) -> list[dict]:
        """打新日历单组（`market` × `status`）→ `ipo_calendar` 落库行（9 列）。

        `GET /api/a-share/ipo/calendar-list?market=<sh_sz|bj>&status=<upcoming|
        subscribable|awaiting_listing>`：两个参数**都必填**，单组单次请求即全量
        （**无分页**、无 `date_ms`/排序参数）。缺 Key 在发任何请求之前解析（配置错误
        `FetchError`）；节流与失败分派复用本类 `_request`（串行 0.5 秒、限流/网络
        各一份有界退避预算，ADR 0024 未验证缺省，待验证）——同一适配器实例连发 6 组
        时相邻请求之间同样守最短间隔。

        响应 `data = {market, status, item[]}`：缺 `data` 或缺 `data.item` → `FetchError`，
        不静默当空组；`item` 为空列表 → 空行（上游确认该组当前无新股，正常语义）；
        `data.market`/`data.status` 有回显但与请求不符 → 拒收（响应与请求契约不符）。
        业务键 `thscode`/`subscription_date` 缺失或非法 → 整组拒绝（不伪造键）。
        `issue_price` 单位是**元**（价格不是金额，不 ÷10000）；`listing_date` 上游
        `null`（未确定）→ NULL 不补造。
        """
        if market not in IPO_MARKETS:
            raise FetchError(
                f"fuyao 未知打新日历 market：{market!r}（可选: {', '.join(IPO_MARKETS)}）"
            )
        if status not in IPO_STATUSES:
            raise FetchError(
                f"fuyao 未知打新日历 status：{status!r}（可选: {', '.join(IPO_STATUSES)}）"
            )
        api_key = resolve_api_key(self._api_key)
        context = (
            f"ipo_calendar market={market}（{_IPO_MARKET_LABELS[market]}）"
            f" status={status}（{_IPO_STATUS_LABELS[status]}）"
        )
        params = urllib.parse.urlencode({"market": market, "status": status})
        url = f"{BASE_URL}{IPO_CALENDAR_PATH}?{params}"
        payload = self._request(api_key, url, context=context)
        data = payload.get("data")
        if not isinstance(data, dict):
            raise FetchError(
                f"fuyao {context} 响应缺 data：无法确认日历内容，不静默当空组"
            )
        raw_items = data.get("item")
        if not isinstance(raw_items, list):
            raise FetchError(
                f"fuyao {context} 响应缺 data.item：无法确认日历内容，不静默当空组"
            )
        echo_market = str(data.get("market") or "").strip()
        if echo_market and echo_market != market:
            raise FetchError(
                f"fuyao 打新日历响应 market={echo_market} != 请求 market={market}：拒收"
            )
        echo_status = str(data.get("status") or "").strip()
        if echo_status and echo_status != status:
            raise FetchError(
                f"fuyao 打新日历响应 status={echo_status} != 请求 status={status}：拒收"
            )
        items = [r for r in raw_items if isinstance(r, dict)]
        return map_ipo_calendar_rows(items, market, status)

    # ------------------------------------------------------------ 异动监控（#330）
    def fetch_abnormal_monitor_result(self, state: str = "current") -> dict:
        """异动监控 `state`（`current` 当前在监 | `history` 历史在监）→ 行 + 采集元信息。

        返回 `{"rows": [...], "pages": int, "total": int | None, "state": state}`：
        - 端点 `GET /api/a-share/special-data/abnormal-monitor-list`，query
          `state`/`page`/`size=30`（官方 `size` 1..30，取上限减少请求数）；**串行**分页、
          按上游顺序翻到 `pagination.has_next=false` 为止——**`pagination.total` 可为 null、
          不当完整集合**，翻页不依赖它；`pages` 上限 `ABNORMAL_MONITOR_MAX_PAGES`，超限报错
          不静默截断；分页之间同样守最短间隔（复用 `_request`，限流/网络两份有界退避预算）；
        - 缺 Key 在发任何请求之前解析（配置错误 FetchError，不写任何行、不回退）；
        - `data`/`data.item`/`data.pagination` 缺失、或 `has_next` 非布尔 → FetchError
          （无法确认取全，不静默当空/不静默截断）；上游确认空列表 → 空 rows（正常语义）；
        - `total` 仅披露：可为 null，非 null 且与实取行数不符时只记 warning。
        """
        if state not in ABNORMAL_MONITOR_STATES:
            raise FetchError(
                f"fuyao 未知异动监控 state：{state!r}"
                f"（可选: {', '.join(ABNORMAL_MONITOR_STATES)}）"
            )
        api_key = resolve_api_key(self._api_key)
        items: list[dict] = []
        pages = 0
        total: int | None = None
        while True:
            pages += 1
            if pages > ABNORMAL_MONITOR_MAX_PAGES:
                raise FetchError(
                    f"fuyao 异动监控（state={state}）翻页超过上限 "
                    f"{ABNORMAL_MONITOR_MAX_PAGES} 页（size={ABNORMAL_MONITOR_PAGE_SIZE}）："
                    "报错不静默截断"
                )
            params = urllib.parse.urlencode({
                "state": state,
                "page": pages,
                "size": ABNORMAL_MONITOR_PAGE_SIZE,
            })
            url = f"{BASE_URL}{ABNORMAL_MONITOR_PATH}?{params}"
            payload = self._request(api_key, url, context=f"state={state} page={pages}")
            data = payload.get("data")
            if not isinstance(data, dict):
                raise FetchError(
                    f"fuyao 异动监控响应缺 data（state={state} page={pages}）："
                    "无法确认内容，不静默当空"
                )
            raw_items = data.get("item")
            if not isinstance(raw_items, list):
                raise FetchError(
                    f"fuyao 异动监控响应缺 data.item（state={state} page={pages}）："
                    "无法确认取全，不静默当空"
                )
            pagination = data.get("pagination")
            if not isinstance(pagination, dict):
                raise FetchError(
                    f"fuyao 异动监控响应缺 data.pagination（state={state} page={pages}）："
                    "无法确认已取全，不静默截断"
                )
            has_next = pagination.get("has_next")
            if not isinstance(has_next, bool):
                raise FetchError(
                    f"fuyao 异动监控响应 pagination.has_next 非布尔"
                    f"（{has_next!r}，state={state} page={pages}）："
                    "无法确认已取全，不静默截断"
                )
            items.extend(r for r in raw_items if isinstance(r, dict))
            if total is None:
                total = _int(pagination.get("total"))  # 可为 null：只披露，不作完整集合
            if not has_next:
                break
        rows = map_abnormal_monitor_rows(items)
        if total is not None and total != len(items):
            log.warning(
                "fuyao 异动监控（state=%s）pagination.total=%s 与实取行数 %d 不一致",
                state, total, len(items),
            )
        return {"rows": rows, "pages": pages, "total": total, "state": state}

    def fetch_abnormal_monitor(self, state: str = "current") -> list[dict]:
        """异动监控行（只取行）：`fetch_abnormal_monitor_result` 薄包装。

        采集元信息（请求页数/上游 total）见 `fetch_abnormal_monitor_result`——台账
        「请求页数 / 实际覆盖起点」由工具层用它落账。
        """
        return self.fetch_abnormal_monitor_result(state)["rows"]

    # ------------------------------------------------------------ 集合竞价快照（issue #328）
    def _validate_auction_tokens(self, thscodes) -> list[str]:
        """`thscodes` 入参校验（发请求之前）：非空、≤100 token（**去重前**）、形态合法、
        无重复。任一不满足 → `FetchError`（不发请求、不写行）。"""
        tokens = list(thscodes or [])
        if not tokens:
            raise FetchError(
                "fuyao 集合竞价快照 thscodes 为空：至少 1 个 token（官方上限 "
                f"{AUCTION_BATCH_MAX} 个/请求）"
            )
        if len(tokens) > AUCTION_BATCH_MAX:
            raise FetchError(
                f"fuyao 集合竞价快照 thscodes={len(tokens)} 超过官方上限 "
                f"{AUCTION_BATCH_MAX} 个 token/请求（**去重前校验**）：请分批，"
                "不发请求、不静默截断"
            )
        normalised: list[str] = []
        seen: set[str] = set()
        for token in tokens:
            norm = normalize_auction_thscode(token)
            if norm is None:
                raise FetchError(
                    f"fuyao 集合竞价快照 thscode 非法：{token!r}"
                    "（需 `<6 位数字>.<SH|SZ|BJ>`，如 600519.SH）：不发请求"
                )
            if norm in seen:
                raise FetchError(
                    f"fuyao 集合竞价快照 thscodes 重复 token：{norm!r}"
                    "（去重前校验：重复 token 白占名额）：不发请求"
                )
            seen.add(norm)
            normalised.append(norm)
        return normalised

    def fetch_auction_snapshot(
        self,
        thscodes: Sequence[str],
        stage: str = AUCTION_STAGE_FINAL,
    ) -> dict:
        """集合竞价快照单批（`thscodes` ≤100 → `a-share/auction/snapshot`）。

        **只落 `stage=final`**：`stage != "final"` 在发任何请求之前抛 `FetchError`
        （`live` 未定盘，不落库、也不发请求——省额度）。`thscodes` 走
        `_validate_auction_tokens`（非空 / ≤`AUCTION_BATCH_MAX` 个 token / 形态合法 /
        无重复），校验不过不发请求。

        返回 `{"rows": [...], "meta": {...}, "tokens": int}`：
        - `rows` ← `map_auction_snapshot_rows`（15 列 + 单位换算）；
        - `meta` = 响应 `data` 的四个披露值 `auction_phase` / `data_status` / `total` /
          `timestamp`（**全部只披露不落列**：`timestamp` 是响应组装时刻，不是行情时间，
          不参与日期判定）；`timestamp`/`total` 非数字 → None（不伪造）。

        成功但 `item: []` → 空 rows（上游确认该批无数据，正常语义）；响应缺 `data` 或
        `data.item` → `FetchError`（不静默当空）。缺 Key 在发请求前解析（配置错误）。
        节流（串行、相邻批 ≥0.5 秒）与失败分派（限流/网络两份有界退避预算、
        `daily_limited`/`2003`/`1xxx`/`2xxx` 立即致命不重试）复用 core `_request`。
        """
        if stage != AUCTION_STAGE_FINAL:
            raise FetchError(
                f"fuyao 集合竞价快照只落 stage=final（收到 stage={stage!r}）："
                "live 未定盘不落库、不发请求"
            )
        tokens = self._validate_auction_tokens(thscodes)
        api_key = resolve_api_key(self._api_key)
        params = urllib.parse.urlencode(
            {"stage": stage, "thscodes": ",".join(tokens)}
        )
        url = f"{BASE_URL}{AUCTION_SNAPSHOT_PATH}?{params}"
        payload = self._request(
            api_key, url, context=f"stage={stage} tokens={len(tokens)}"
        )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise FetchError(
                f"fuyao 集合竞价快照响应缺 data（stage={stage}）：无法确认内容，不静默当空"
            )
        raw_items = data.get("item")
        if not isinstance(raw_items, list):
            raise FetchError(
                f"fuyao 集合竞价快照响应缺 data.item（stage={stage}）："
                "无法确认内容，不静默当空"
            )
        items = [r for r in raw_items if isinstance(r, dict)]
        mapped = map_auction_snapshot_result(items)
        return {
            "rows": mapped["rows"],
            "tokens": len(tokens),
            "meta": {
                "auction_phase": data.get("auction_phase"),
                "data_status": data.get("data_status"),
                "total": _int(data.get("total")),
                "timestamp": _int(data.get("timestamp")),
                "volume_unit_anomalies": mapped["volume_unit_anomalies"],
            },
        }

    # ------------------------------------------------------------ 股票清单（issue #311 / Spec #300 D2）
    def fetch_stock_list_result(self) -> dict:
        """同花顺官方 `meta/tickers/list` 全量清单 → 行 + 采集元信息。

        返回 `{"rows": [{stock_code, stock_name}], "skipped": int, "reasons": {...},
        "snapshot_ts": int | None, "pages": int}`：
        - `asset_type=a-share&limit=10000&offset=0` 起，循环 `offset += limit`
          直到 `len(item) < limit`（官方取尽规则；#302 实测 5,587 条 1 请求取尽，
          保留循环防未来突破 10,000）；翻页上限 `TICKER_LIST_MAX_PAGES`，超限报错
          不静默截断；
        - 缺 Key 在发任何请求之前解析（配置错误 FetchError）；节流（串行 0.5 秒、
          分页之间同样守最短间隔）与失败分派（限流/网络两份退避预算）复用本类
          `_request`（ADR 0024 未验证缺省，待验证）；
        - 响应缺 `data`/`data.item` → FetchError 不静默当空清单；`item` 为空列表
          → 空行（上游确认无数据，正常语义）；`item` 非空但**全部行非法** →
          FetchError（不把整表脏数据当空清单成功）；
        - `ticker`/`name` 非法行跳过并计数（`map_stock_list_items`），不伪造；
        - `snapshot_ts` ← `data.timestamp` 原值（秒级 Unix 戳，只审计不解读）。
        """
        api_key = resolve_api_key(self._api_key)
        items: list[dict] = []
        pages = 0
        snapshot_ts = None
        offset = 0
        while True:
            pages += 1
            if pages > TICKER_LIST_MAX_PAGES:
                raise FetchError(
                    f"fuyao 股票清单翻页超过上限 {TICKER_LIST_MAX_PAGES} 页"
                    f"（limit={TICKER_LIST_LIMIT}，offset={offset}）：报错不静默截断"
                )
            params = urllib.parse.urlencode({
                "asset_type": TICKER_LIST_ASSET_TYPE,
                "limit": TICKER_LIST_LIMIT,
                "offset": offset,
            })
            url = f"{BASE_URL}{TICKERS_LIST_PATH}?{params}"
            payload = self._request(api_key, url, context=f"offset={offset}")
            data = payload.get("data")
            if not isinstance(data, dict):
                raise FetchError(
                    f"fuyao 股票清单响应缺 data（offset={offset}）："
                    "无法确认清单内容，不静默当空"
                )
            raw_items = data.get("item")
            if not isinstance(raw_items, list):
                raise FetchError(
                    f"fuyao 股票清单响应缺 data.item（offset={offset}）："
                    "无法确认清单内容，不静默当空"
                )
            if snapshot_ts is None:
                snapshot_ts = _int(data.get("timestamp"))
            page_items = [r for r in raw_items if isinstance(r, dict)]
            items.extend(page_items)
            if len(raw_items) < TICKER_LIST_LIMIT:
                break
            offset += TICKER_LIST_LIMIT
        mapped = map_stock_list_items(items)
        if items and not mapped["rows"]:
            raise FetchError(
                f"fuyao 股票清单 {len(items)} 行全部非法（{mapped['reasons']}）："
                "不把整表脏数据当空清单成功"
            )
        return {
            "rows": mapped["rows"],
            "skipped": mapped["skipped"],
            "reasons": mapped["reasons"],
            "snapshot_ts": snapshot_ts,
            "pages": pages,
        }

    def fetch_stock_list(self) -> list[dict]:
        """股票清单（`ListAdapter` 协议）：`meta/tickers/list` 主源（#311，Spec #300 D2）。

        行键 `{stock_code, stock_name}`；采集元信息（跳过计数/快照时点/页数）见
        `fetch_stock_list_result`，链包装用其透传到响应与台账披露。
        """
        return self.fetch_stock_list_result()["rows"]

    # zt_pool 之外的 section 不由本适配器承载（strong_stocks 为库内自算）
    def fetch_strong_stocks(self, trade_date: str) -> list[dict]:
        raise FetchError(
            "fuyao 适配器只承载 zt_pool 三池（strong_stocks 为库内自算）",
            kind="unsupported",
        )

    # ------------------------------------------------------------ 指数与复权事件（#314 灾备）
    def _get_json(self, api_key: str, url: str, *, context: str) -> dict:
        """`_request` 的成功信封 + `data.item` 列表（缺失即报错，不静默当空）。"""
        payload = self._request(api_key, url, context=context)
        data = payload.get("data")
        if not isinstance(data, dict):
            raise FetchError(
                f"fuyao 响应缺 data（{context}）：无法确认内容，不静默当空"
            )
        raw_items = data.get("item")
        if not isinstance(raw_items, list):
            raise FetchError(
                f"fuyao 响应缺 data.item（{context}）：无法确认取全，不静默当空"
            )
        return data

    def fetch_index_daily(
        self, index_code: str, start: str, end: str
    ) -> list[dict]:
        """指数日线 `[start, end]`（#314 灾备降级面，ADR 0026 §5.2）。

        `GET /api/a-share-index/prices/historical?thscode=..&interval=1d&start=&end=`
        （#302 §3.1 探针原文）。`thscode` 走 `INDEX_THSCODES` 白名单（不做前缀猜）；
        单只、无分页、一次返回区间内全部 bar。

        **窗口判定不在本方法内**：近 5 个自然年滚动下界由调用方
        （`qstock_cli.fuyao_fallback.degrade_index_daily`）在**发请求之前**本地判定，
        越界不降级只报错。本方法只做「窗口已确认在界内」后的取数与映射。

        区间内无 bar → 空列表（正常语义，非错误，对应主源三态的 no_data_for_date）。
        """
        thscode = index_thscode(index_code)
        api_key = resolve_api_key(self._api_key)
        try:
            params = urllib.parse.urlencode(
                {
                    "thscode": thscode,
                    "interval": INDEX_INTERVAL,
                    "start": date_ms(start),
                    "end": date_ms(end) + END_OF_DAY_MS,
                }
            )
        except ValueError as exc:
            raise FetchError(
                f"fuyao 指数日线区间非法：{start!r}~{end!r}（需 yyyymmdd）"
            ) from exc
        url = f"{BASE_URL}{INDEX_HISTORICAL_PATH}?{params}"
        data = self._get_json(
            api_key, url, context=f"index_daily={index_code} {start}~{end}"
        )
        items = [r for r in data.get("item") or [] if isinstance(r, dict)]
        rows = map_index_daily_rows(items)
        # 只保留请求区间内的 bar（上游越界返回也不写区间外的行）
        return [
            row
            for row in sorted(rows, key=lambda r: r["trade_date"])
            if start <= row["trade_date"] <= end
        ]

    def fetch_indices(self, trade_date: str) -> list[dict]:
        """9 大指数当日截面（#314 灾备降级面，ADR 0026 §5.2）。

        `GET /api/a-share-index/prices/snapshot?thscodes=000001.SH,399001.SZ,...`
        ——官方**必传 `thscodes`**（不支持空入参枚举全量，调研 2026-12-19 §1）。
        行 `trade_date` = **入参**（调用方按本地交易日历判定，ADR 0026 §5.7）：
        fuyao 快照 `data.timestamp` 是响应时刻，不是行情日期。
        降级行 `volume_ratio` 恒 NULL（上游无源）并披露。
        """
        from qstock_core.domain.indices import MAJOR_INDICES

        api_key = resolve_api_key(self._api_key)
        thscodes = ",".join(INDEX_THSCODES[code] for code, _ in MAJOR_INDICES)
        params = urllib.parse.urlencode({"thscodes": thscodes})
        url = f"{BASE_URL}{INDEX_SNAPSHOT_PATH}?{params}"
        data = self._get_json(api_key, url, context=f"indices trade_date={trade_date}")
        items = [r for r in data.get("item") or [] if isinstance(r, dict)]
        return map_index_snapshot_rows(items, trade_date)

    def fetch_index_spot(self, index_code: str) -> list[dict]:
        """单 code 指数补抓（issue #49 白名单补漏）**不由 fuyao 承载**：
        补漏留在主源链（腾讯 → 新浪），灾备只做「主源全败后的当日 7 指数截面」。
        """
        raise FetchError("fuyao 适配器不支持指数补抓", kind="unsupported")

    def fetch_adjustment_events(
        self, stock_code: str, start: str, end: str
    ) -> list[dict]:
        """单只复权事件流（#314 **只读旁证**，ADR 0026 §5.2）：
        `GET /api/a-share/corporate-actions/adjustment-factors?thscode=..&from=&to=`
        （单只、`thscode` 不接受逗号；`from`/`to` 毫秒戳）。

        **只输出比对用事件日 + 每股分红/送转**：上游不返回 `event_type`/
        `record_date`/`adjust_factor` → 结果**不得**写 `stock_qfq_event`
        （该表行语义是「已登记并参与重锚」，写进去会污染重锚幂等判据），
        也不参与重锚。端点路径前缀属**待验证**（本交付零真实上游请求）。
        """
        thscode = stock_thscode(stock_code)
        api_key = resolve_api_key(self._api_key)
        try:
            params = urllib.parse.urlencode(
                {
                    "thscode": thscode,
                    "from": date_ms(start),
                    "to": date_ms(end) + END_OF_DAY_MS,
                }
            )
        except ValueError as exc:
            raise FetchError(
                f"fuyao 复权事件区间非法：{start!r}~{end!r}（需 yyyymmdd）"
            ) from exc
        url = f"{BASE_URL}{ADJUSTMENT_FACTORS_PATH}?{params}"
        data = self._get_json(
            api_key, url, context=f"adjustment_events={stock_code} {start}~{end}"
        )
        items = [r for r in data.get("item") or [] if isinstance(r, dict)]
        events = map_adjustment_event_rows(items)
        return [
            event
            for event in sorted(events, key=lambda e: e["ex_date"])
            if start <= event["ex_date"] <= end
        ]

    def fetch_boards(self, trade_date: str) -> list[dict]:
        raise FetchError("fuyao 适配器不支持 boards", kind="unsupported")

    # ------------------------------------------------------------ 龙虎榜当日榜（ADR 0027）

    def _fetch_lhb(self, trade_date: str) -> tuple[list[dict], dict]:
        """`dragon-tiger-list` 单次请求 → lhb_basic 行 + range_days 计数。

        缺 Key 在发任何请求之前解析（配置错误 FetchError）。**窗口外不发请求**：
        官方 `date` 仅一年内，越界由调用方（`FuyaoLhbAdapter`）改走交易所官方；
        这里直接抛错是第二道防线。**切换日之前**（但仍在一年窗口内）的分流在组合
        适配器 `lhb_fuyao_carried` 判（本适配器不承载存量日期，ADR 0027 §2）。
        `code=1003` 等 `1xxx` 由 `_request` 致命分派，不重试、不静默吞成空结果。
        """
        api_key = resolve_api_key(self._api_key)
        reference = self._today()
        if not lhb_date_in_window(trade_date, reference):
            raise FetchError(
                f"fuyao 龙虎榜 date 仅一年内（{lhb_window_start(reference)}~{reference}）："
                f"{trade_date} 越界，不发请求；窗口外由交易所官方承载（ADR 0027）"
            )
        dash = f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:]}"
        params = urllib.parse.urlencode(
            {"board_type": LHB_BOARD_TYPE, "date": dash}
        )
        url = f"{BASE_URL}{DRAGON_TIGER_LIST_PATH}?{params}"
        payload = self._request(api_key, url, context=f"date={dash}")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise FetchError(
                f"fuyao 龙虎榜响应缺 data（date={dash}）：无法确认榜单内容"
            )
        raw_items = data.get("stock_items")
        if not isinstance(raw_items, list):
            raise FetchError(
                f"fuyao 龙虎榜响应缺 data.stock_items（date={dash}）："
                "无法确认榜单内容，不静默当空日"
            )
        response_date = str(data.get("trade_date") or "").replace("-", "").strip()
        if response_date and response_date != trade_date:
            raise FetchError(
                f"fuyao 龙虎榜响应交易日 {response_date} != 请求日 {trade_date}：拒收"
            )
        items = [r for r in raw_items if isinstance(r, dict)]
        return map_lhb_basic_rows(items, trade_date)

    def fetch_lhb_basic(self, trade_date: str) -> list[dict]:
        """`lhb_basic` 行（只含 `range_days == 1`）：`_fetch_lhb` 薄包装。"""
        return self._fetch_lhb(trade_date)[0]

    def fetch_lhb(self, trade_date: str) -> dict:
        """龙虎榜当日榜 → `LhbAdapter` 形状（**只承载 `lhb_basic`**，ADR 0027）。

        `lhb_stock_detail`/`lhb_yyb_*` 恒空：fuyao 席位端点只有席位索引与机构聚合，
        **无逐席金额**（`department_id` 也不是交易所 `seat_code`），不可冒充逐席明细
        行——席位明细仍由交易所官方承载。生产链经 `lhb_fuyao_adapter.FuyaoLhbAdapter`
        组合本适配器与交易所官方，不直接把本适配器挂进公告链。
        空 `stock_items`（非交易日/未发布）是正常语义 → 空列表，不抛错。
        """
        rows, meta = self._fetch_lhb(trade_date)
        return {
            "lhb_basic": rows,
            "lhb_stock_detail": [],
            "lhb_yyb_capital": [],
            "lhb_yyb_most": [],
            "lhb_basic_source": "fuyao",
            "lhb_range_days_dropped": meta["range_days_dropped"],
        }


def probe(timeout: float | None = None) -> dict:
    """fuyao 涨停池探测（`limitpool --probe`）：只打一次最小请求 `page=1&size=1`。

    不落库、不触库；`date_ms` 省略（官方语义：回退服务端当前自然日），因此本函数
    不读本地时钟。输出形状沿用既有 `{"reachable", "banned", "detail"}`：
    `reachable` = 拿到 HTTP 200 且 `code=0`（服务与 Key 均正常）；fuyao 无 IP 级
    封禁语义，`banned` 恒 False（仅保持输出形状与退出码语义不变）。缺 Key、限流
    （4001）、业务错误、传输失败 → `reachable=False` + detail 说明。
    """
    adapter = FuyaoAdapter(timeout=timeout)
    try:
        api_key = resolve_api_key(adapter._api_key)
    except FetchError as e:
        return {"reachable": False, "banned": False, "detail": str(e)}
    params = urllib.parse.urlencode(
        {"page": 1, "size": 1, "sort_field": SORT_FIELD, "sort_dir": SORT_DIR}
    )
    url = f"{BASE_URL}{LIMIT_UP_POOL_PATH}?{params}"
    headers = {"X-api-key": api_key, "Accept": "application/json"}
    try:
        status, payload, _response_headers = _http_get_json(url, headers, adapter._timeout)
    except (_RetryableNetworkFailure, FetchError) as e:
        return {"reachable": False, "banned": False, "detail": str(e)}
    code = payload.get("code")
    if status == 200 and code == 0:
        return {
            "reachable": True,
            "banned": False,
            "detail": f"HTTP {status}，code=0，涨停池接口正常（page=1&size=1）",
        }
    return {
        "reachable": False,
        "banned": False,
        "detail": f"HTTP {status}，code={code}，message={payload.get('message')!r}",
    }
