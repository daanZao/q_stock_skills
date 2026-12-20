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
**数据源纪律（ADR 0024 决策 7 与 Consequences；官方只写机制、一个数值都不公布）**：

- 官方文档仅写明「秒限额或日限额触发时 HTTP 429 + `code=4001`，`message` 分
  `rate_limited`（请求过快：降频退避重试）与 `daily_limited`（今日额度已上限：
  停止自动重试、明日再试）」，**秒限额数值、日额度数值、并发上限与窗口一律未
  公布**（2026-12-19 复核，未实测任何数值）。
- **请求失败的处理按官方错误处理逻辑**（2026-12-19 复核 `docs/api/README.md`：
  「`1xxx` 和 `2xxx` 属于调用方可修复错误，不应无条件重试。网络错误和 `5xxx` 可
  在有界次数内退避重试」；`4001` 限流「秒限时降频退避，日限时明日再试」）；
  2026-12-19 用户决策：可重试的**两类各给一份独立预算**，单页请求最坏
  `1 + 3 + 3 = 7` 次（首次 + 限流 3 次重试 + 网络/5xxx 3 次重试）：
  * `RATE_LIMIT_BACKOFF_S = (1.0, 2.0, 4.0)`：`code=4001` 且 `message` 为
    `rate_limited`，**或 `message` 缺失/未知**（官方「遇到其他限流提示时，请降低
    并发量并稍后重试」）——同一份限流预算内有界退避重试最多 3 次。
  * `NETWORK_BACKOFF_S = (1.0, 2.0, 4.0)`：**网络错误**（传输层异常 TLS/超时/连接/
    URLError、非 JSON 信封的 HTTP 错误、HTTP 200 但响应体非 JSON）与 `5000..5999`
    服务端异常——同一份网络预算内有界退避重试最多 3 次。
  * `daily_limited`（4001）：**立即致命、不重试**（今日额度已上限，官方明示停止
    自动重试、明日再试）；`2003` 配置错误致命；其余 `1xxx`/`2xxx` 致命不重试；
    其它未知业务码（含 HTTP 非 200 而 `code=0`）致命不重试。
- 下面这组参数是**用户 2026-12-19 决策的未验证缺省**（不是官方值、不是实测结论，
  不按「没写就是没有」处理、不做分级放量），**待验证**：
  * `MIN_INTERVAL_S = 0.5`：请求**串行**、无并发、单线程逐页，相邻请求（含分页之间）
    最短间隔 0.5 秒；实现为「上一请求完成后至少等 0.5 秒再发下一请求」，不引入单调
    时钟补偿（保守且可测）。
  * 两条退避序列各 3 个元素 = 各最多 3 次重试（ADR 0024「(1,2,4) 秒最多 3 次重试」，
    2026-12-19 用户确认取「重试 3 次」读法，否则第 3 个 4 秒元素永不使用）。
  * 节流状态只在进程内单实例持有，不跨进程/不并发共享；官方未公布并发上限，未采用
    任何并发。
- 待验证项（尚未实测，禁止抄成已验证结论）：0.5 秒间隔是否足以避免
  `rate_limited`；单日额度可支撑多少次全量池采集；`pages` 上限 50 的实际触达性；
  退避序列长度是否与官方真实限流窗口匹配（本仓库自选）。

**B 级灾备面（issue #314，ADR 0026 §5：只经显式 `--fallback fuyao` 生效，默认关闭、
不进任何 `default_*` 自动链）**：`fetch_index_daily`（`a-share-index/prices/historical`，
单只 `thscode`、`interval=1d`、区间毫秒戳；近 5 个自然年滚动下界由调用方本地判定，
本适配器不判窗口）、`fetch_indices`（`a-share-index/prices/snapshot`，**必传 `thscodes`**，
降级行 `volume_ratio` 恒 NULL）、`fetch_adjustment_events`（`corporate-actions/
adjustment-factors`，**只读事后旁证**，不写 `stock_qfq_event`、不参与重锚）。
三面的字段形状依据 #302 报告与 `docs/research/2026-12-18-fuyao-hithink-finance-api.md`；
本交付零真实上游请求，指数快照的逐字段名与复权事件端点路径前缀仍属**待验证**。

凭证：`HITHINK_FINANCE_API_KEY` 由仓库根 `.env` 或环境变量提供（`env_file`
最小加载器，环境变量永远优先）。缺键或上游 `2003` 为**配置错误**：抛 FetchError、
不发任何请求、不回退旧源、不写任何行（工具层按核心 section 语义让整次采集报错）。
"""

import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from ._num import _first, _int, _num, _wan
from qstock_core.domain.errors import FetchError
from qstock_core.runtime import fallback as _fallback
from qstock_core.runtime.env_file import load_env_file

log = logging.getLogger(__name__)

BASE_URL = "https://fuyao.aicubes.cn"
LIMIT_UP_POOL_PATH = "/api/a-share/special-data/limit-up-pool"
LIMIT_DOWN_POOL_PATH = "/api/a-share/special-data/limit-down-pool"
LIMIT_BREAK_POOL_PATH = "/api/a-share/special-data/limit-break-pool"
TIMEOUT_SEC = 20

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
HOT_LIST_PERIOD = "day"
HOT_LIST_LIMIT = 100  # 官方 `limit` 取值范围 1..100、默认 30，取上限一次取全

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
# 以上三端点的**字段形状**来自 #302 报告与 `docs/research/2026-12-18-fuyao-hithink-finance-api.md`；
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
INDEX_THSCODES: dict[str, str] = {
    "000001": "000001.SH",
    "399001": "399001.SZ",
    "399006": "399006.SZ",
    "000300": "000300.SH",
    "000016": "000016.SH",
    "000905": "000905.SH",
    "000688": "000688.SH",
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

# 凭证环境变量（仓库根 .env 或进程环境；环境变量优先，见 env_file）
API_KEY_ENV = "HITHINK_FINANCE_API_KEY"

# 见模块头注「数据源纪律」：以下三个常量是用户 2026-12-19 决策的未验证缺省，待验证。
MIN_INTERVAL_S = 0.5
RATE_LIMIT_BACKOFF_S = (1.0, 2.0, 4.0)  # 4001 限流（rate_limited 与缺失/未知 message）
NETWORK_BACKOFF_S = (1.0, 2.0, 4.0)  # 网络错误与 5xxx：与限流分开的一份独立预算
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


def resolve_api_key(explicit: str | None = None) -> str:
    """取 `HITHINK_FINANCE_API_KEY`：显式入参 → 进程环境 → 仓库根 `.env`。

    只补未设置的键（环境变量永远优先，见 `env_file`）。缺失 → 抛配置错误
    `FetchError`（调用方在发任何请求之前调用本函数）。
    """
    key = explicit if explicit else None
    if key is None:
        key = os.environ.get(API_KEY_ENV)
    if not (key and key.strip()):
        load_env_file()  # 定位规则见 env_file：QSTOCK_ENV_FILE 覆盖 / 向上找 pyproject.toml
        key = os.environ.get(API_KEY_ENV)
    if not (key and key.strip()):
        raise FetchError(
            f"fuyao 配置错误：未设置 {API_KEY_ENV}（在仓库根 .env 或环境变量中提供，"
            "ADR 0024 §7）；不发请求、不回退旧源、不写任何行"
        )
    return key.strip()


class _RetryableNetworkFailure(Exception):
    """适配器内部信号：可重试的网络/服务端故障（官方「网络错误和 `5xxx` 可在有界
    次数内退避重试」）。不外泄——`_request_page` 在预算内退避重试，耗尽后转成
    `FetchError` 并沿异常链保留 `cause`，使 `fetch_failure_kind` 仍能判定连接级。
    """

    def __init__(self, message: str, *, cause: BaseException | None = None):
        super().__init__(message)
        self.cause = cause


def _try_json_object(text: str) -> dict | None:
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _http_get_json(url: str, headers: dict, timeout: float) -> tuple[int, dict]:
    """单次 GET → (HTTP 状态码, 响应信封 dict)。传输错误/非 JSON 信封抛 FetchError。

    HTTP 错误若响应体是合法信封（如 HTTP 429 + code=4001）则照常返回状态码与信封，
    由调用方按 `code` 分派；否则视为传输级失败。
    """
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", None) or 200)
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        status = int(e.code)
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - 错误页读取失败不掩盖原始 HTTP 错误
            pass
        payload = _try_json_object(body)
        if payload is None:
            raise _RetryableNetworkFailure(
                f"fuyao HTTP 错误：status={e.code}（响应体非 JSON 信封）", cause=e
            ) from e
        return status, payload
    except Exception as e:  # noqa: BLE001 - URLError/超时/TLS 断连等传输错误
        raise _RetryableNetworkFailure(f"fuyao 传输错误：{e}", cause=e) from e
    payload = _try_json_object(body)
    if payload is None:
        raise _RetryableNetworkFailure(f"fuyao 返回非法 JSON 信封：status={status}")
    return status, payload


class FuyaoAdapter:
    """fuyao 官方 REST 三池股票池源（`zt_pool` 唯一自动采集源，ADR 0024 §2）。

    `fetch_pool(trade_date, pool_type)` 按 `date_ms` 逐页取指定池（`pool_type` ∈
    zt 涨停 / dt 跌停 / zb 炸板，`size=200`，串行 + 最短间隔 0.5 秒 + 限流/网络两份
    有界退避预算），映射为全部 22 列落库行（`ZT_POOL_FIELDS`；三池共用同一信封、
    分页与校验逻辑）。
    `fetch_zt_pool` / `fetch_dt_pool` / `fetch_zb_pool` 为三池薄包装（`tools_board`
    经 `fetch_section_with_fallback([adapter], f"{pool}_pool", ...)` 逐池调用）。
    失败一律抛 `FetchError`；成功但当日无池数据返回空列表（不是错误）。
    旧 dataapi 薄封装（`ths_adapter.ThsAdapter`）保留代码但不再被调用、不做回退。
    """

    name = "fuyao"

    def __init__(
        self,
        api_key: str | None = None,
        *,
        sleep=None,
        timeout: float | None = None,
    ) -> None:
        self._api_key = api_key
        # 默许走共享核心 `qstock_core.runtime.fallback.sleep`（测试夹具会把它置空）
        self._sleep = sleep if sleep is not None else (lambda s: _fallback.sleep(s))
        self._timeout = TIMEOUT_SEC if timeout is None else timeout
        # 已发过请求且此后未等待 → 下一请求前补足最短间隔（串行节流状态）
        self._requested = False

    # ------------------------------------------------------------ 节流（串行）
    def _wait(self, seconds: float) -> None:
        """唯一等待出口：测试注入 self._sleep 后可断言间隔。等待后间隔即已满足。"""
        self._sleep(seconds)
        self._requested = False

    def _before_request(self) -> None:
        if self._requested:
            self._wait(MIN_INTERVAL_S)
        self._requested = True

    # ------------------------------------------------------------ 单次请求（含退避预算）
    def _request(self, api_key: str, url: str, *, context: str) -> dict:
        """单次 GET 请求（含两份有界退避预算）→ 成功信封 dict。

        `context` 只进日志/错误文案（三池传 `page=N`，热榜传 `list_type=hot` 等）。
        成功判定 = HTTP 200 且 `code == 0`（官方契约）。其余按官方错误处理逻辑：
        限流预算内重试 `code=4001`（`rate_limited`，及缺失/未知 message）；网络预算内
        重试网络错误（传输层、非 JSON 信封的 HTTP 错误、HTTP 200 非 JSON 响应体）与
        `5000..5999`；`daily_limited`、`2003` 与其余 `1xxx`/`2xxx` 立即致命不重试。
        预算耗尽一律 FetchError。
        """
        headers = {"X-api-key": api_key, "Accept": "application/json"}
        rate_retries = 0
        net_retries = 0
        while True:
            self._before_request()
            try:
                status, payload = _http_get_json(url, headers, self._timeout)
            except _RetryableNetworkFailure as exc:
                if net_retries >= len(NETWORK_BACKOFF_S):
                    raise FetchError(
                        f"{exc}（{context}）：网络错误/5xxx 退避重试已用尽"
                        f"（{len(NETWORK_BACKOFF_S)} 次）"
                    ) from (exc.cause or exc)
                wait = NETWORK_BACKOFF_S[net_retries]
                net_retries += 1
                log.warning(
                    "fuyao 网络类失败（%s）：%s；%.1fs 后第 %d 次重试",
                    context, exc, wait, net_retries,
                )
                self._wait(wait)
                continue
            code = payload.get("code")
            message = payload.get("message")
            if status == 200 and code == 0:
                return payload
            if code == 4001:
                msg = str(message or "").strip()
                if msg == "daily_limited":
                    raise FetchError(
                        f"fuyao 今日额度已达上限（HTTP {status} code=4001 "
                        f"daily_limited）：停止自动重试，明日再试；{context}"
                    )
                # rate_limited 与缺失/未知 message 同一份限流预算（官方：请求过快请
                # 降频退避；遇到其他限流提示请降低并发量并稍后重试）。
                if rate_retries < len(RATE_LIMIT_BACKOFF_S):
                    wait = RATE_LIMIT_BACKOFF_S[rate_retries]
                    rate_retries += 1
                    log.warning(
                        "fuyao 限流 4001（message=%r，HTTP %s，%s）：%.1fs 后第 %d 次重试",
                        message, status, context, wait, rate_retries,
                    )
                    self._wait(wait)
                    continue
                raise FetchError(
                    f"fuyao 限流 4001：退避重试已用尽（{len(RATE_LIMIT_BACKOFF_S)} 次，"
                    f"message={message!r}，HTTP {status}，{context}），需降频后人工重跑"
                )
            detail = f"HTTP {status} code={code} message={message!r} {context}"
            if code == 2003:
                raise FetchError(
                    f"fuyao 配置错误：无权限或 Key 无效（{detail}）——"
                    f"核对 {API_KEY_ENV}；不发后续请求、不回退旧源、不写任何行"
                )
            if isinstance(code, int) and 1000 <= code < 3000:
                raise FetchError(
                    f"fuyao 调用方错误（{detail}）：1xxx/2xxx 属可修复错误不重试，"
                    "修复参数/日期后再采"
                )
            if isinstance(code, int) and 5000 <= code < 6000:
                if net_retries < len(NETWORK_BACKOFF_S):
                    wait = NETWORK_BACKOFF_S[net_retries]
                    net_retries += 1
                    log.warning(
                        "fuyao 服务端异常（%s）：%.1fs 后第 %d 次重试",
                        detail, wait, net_retries,
                    )
                    self._wait(wait)
                    continue
                raise FetchError(
                    f"fuyao 服务端异常（{detail}）：网络错误/5xxx 退避重试已用尽"
                    f"（{len(NETWORK_BACKOFF_S)} 次），下一轮采集重跑"
                )
            raise FetchError(f"fuyao 响应非成功（{detail}）")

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
        """7 大指数当日截面（#314 灾备降级面，ADR 0026 §5.2）。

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

    def fetch_lhb(self, trade_date: str) -> dict:
        raise FetchError("fuyao 适配器不支持 lhb", kind="unsupported")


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
        status, payload = _http_get_json(url, headers, adapter._timeout)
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
