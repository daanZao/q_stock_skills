"""同花顺官方数据服务 fuyao REST 涨停股票池适配器（ADR 0024，issue #269）。

承载 `zt_pool` section 的涨停池（`pool_type='zt'`）：官方 REST 为唯一自动采集源
（ADR 0024 §2），旧 dataapi 薄封装（`ths_adapter.ThsAdapter`）保留代码但不再被
自动采集调用、亦不做自动回退。标准库 `urllib.request` 薄封装（先例见
`ths_adapter.py`/`tencent_adapter.py`），不引新依赖。

官方契约（2026-12-19 复核，本地快照 `docs/api/a-share/limit-up-data.md` 与
`docs/api/README.md` 错误处理段）：

- `GET https://fuyao.aicubes.cn/api/a-share/special-data/limit-up-pool`，请求头
  `X-api-key: <HITHINK_FINANCE_API_KEY>`。
- query：`date_ms`（交易日上海时区零点毫秒戳，long）、`page`（>=1）、`size`
  （1..200）、`sort_field`（白名单 last_price/continue_day_cnt/seal_money/
  limit_up_time）、`sort_dir`（asc/desc）。非法 `sort_field` → `code=1002`；
  `page<1` 或 `size` 越界 → `code=1003`。
- 响应信封 `{code, message, request_id, data}`；成功 = HTTP 200 且 `code == 0`。
  `data = {timestamp, pagination:{total,pages,size,page}, item:[...]}`。
- 错误码分档：`1xxx`/`2xxx` 调用方可修复错误（不重试）；`2003` 无权限或 Key
  无效；`4001` 限流（REST 返回 HTTP 429 + `data=null`）；`5xxx` 服务端异常。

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
from ._num import _int, _num, _wan
from qstock_core.domain.errors import FetchError
from qstock_core.runtime import fallback as _fallback
from qstock_core.runtime.env_file import load_env_file

log = logging.getLogger(__name__)

BASE_URL = "https://fuyao.aicubes.cn"
LIMIT_UP_POOL_PATH = "/api/a-share/special-data/limit-up-pool"
TIMEOUT_SEC = 20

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
SORT_FIELD = "last_price"
SORT_DIR = "desc"

_TZ8 = timezone(timedelta(hours=8))
_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")


def date_ms(trade_date: str) -> int:
    """交易日 `yyyymmdd` → 官方 `date_ms`（上海时区零点 Unix 毫秒戳）。"""
    day = datetime.strptime(trade_date, "%Y%m%d").replace(tzinfo=_TZ8)
    return int(day.timestamp() * 1000)


def normalize_limit_time(value) -> str | None:
    """官方 `limit_up_time`（`HH:MM`）→ 库内 `HHMMSS`（ADR 0024 §5：历史零迁移）。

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


def map_limit_up_pool_rows(
    items: list[dict], pool_type: str = "zt"
) -> list[dict]:
    """fuyao `item[]` → `zt_pool` 落库行（**只产出既有 16 列** `ZT_POOL_FIELDS`）。

    字段映射（库内列 ↔ 上游字段）：

    - `pool_type` ← 常量 `pool_type`（本适配器恒 `'zt'`）
    - `stock_code` ← `ticker`（6 位纯代码，与库内既有格式一致；非 `thscode`）；
      业务键不可伪造：**任一 `ticker` 缺失/空白整日拒绝抛 `FetchError`**（不把空串
      `zfill(6)` 成 `000000`，照 lhb「异常行整日拒绝」先例）
    - `stock_name` ← `name`
    - `latest_price` ← `last_price`（元，未复权原价，ADR 0024 §1）
    - `change_percent` ← `price_change_ratio_pct`（百分数原值，不再 ×100）
    - `limit_up_time` ← `limit_up_time`（`HH:MM` → `HHMMSS`，见 normalize_limit_time）
    - `consecutive_boards` ← `continue_day_cnt`（int）
    - `sealed_amount` ← `seal_money`（元 ÷ 10000 → 万元，ADR 0006）
    - `reason_type` ← `limit_up_reason`（上游空串已标准化为 null；空/缺 → None）

    **上游不给的列一律 NULL，不补零不伪造**（旧 dataapi 映射里这些列的来源见
    `_board_ths.map_ths_pool_rows`，换源后不再有值）：

    - `zt_price`：官方涨停池不返回涨停价（旧源取扩展字段 `limit_up_price`/`zt_price`）
    - `limit_up_type`：官方不返回板型（旧源取 `limit_up_type`，值如 换手板/一字板）
    - `zb_info`：官方不返回开板/炸板次数（旧源取 `open_num`）
    - `volume`/`amount`/`industry`/`dt_price`：旧源同样恒 NULL（上游无对应字段）

    官方另有 `is_st`/`is_new`/`max_seal_money`/`continue_day_text`、`thscode`：本票
    不加列、**不落库**（新列留 #270）。
    """
    rows: list[dict] = []
    for index, item in enumerate(items):
        ticker = str(item.get("ticker") or "").strip()
        if not ticker:
            raise FetchError(
                f"fuyao 涨停池第 {index} 行缺 ticker：业务键不可伪造，整日拒绝落库"
            )
        rows.append(
            {
                "pool_type": pool_type,
                "stock_code": ticker.zfill(6),
                "stock_name": item.get("name"),
                "latest_price": _num(item.get("last_price")),
                "change_percent": _num(item.get("price_change_ratio_pct")),
                "zt_price": None,  # 上游不给 → NULL（不伪造）
                "volume": None,  # 上游不给 → NULL
                "amount": None,  # 上游不给 → NULL
                "limit_up_time": normalize_limit_time(item.get("limit_up_time")),
                "limit_up_type": None,  # 上游不给 → NULL（板型）
                "consecutive_boards": _int(item.get("continue_day_cnt")),
                "industry": None,  # 上游不给 → NULL
                "dt_price": None,  # 上游不给 → NULL
                "zb_info": None,  # 上游不给 → NULL（开板次数）
                "sealed_amount": _wan(item.get("seal_money")),  # 元 → 万元
                "reason_type": item.get("limit_up_reason") or None,
            }
        )
    return rows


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
    """fuyao 官方 REST 涨停股票池源（`zt_pool` 唯一自动采集源，ADR 0024 §2）。

    `fetch_zt_pool` 按 `date_ms` 逐页取当日涨停池（`size=200`，串行 + 最短间隔
    0.5 秒 + 限流/网络两份有界退避预算），映射为既有 16 列行（`pool_type='zt'`）。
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

    # ------------------------------------------------------------ 单页请求
    def _request_page(self, api_key: str, ms: int, page: int) -> dict:
        """单页请求（含两份有界退避预算）→ 成功信封 dict。

        成功判定 = HTTP 200 且 `code == 0`（官方契约）。其余按官方错误处理逻辑：
        限流预算内重试 `code=4001`（`rate_limited`，及缺失/未知 message）；网络预算内
        重试网络错误（传输层、非 JSON 信封的 HTTP 错误、HTTP 200 非 JSON 响应体）与
        `5000..5999`；`daily_limited`、`2003` 与其余 `1xxx`/`2xxx` 立即致命不重试。
        预算耗尽一律 FetchError。
        """
        params = urllib.parse.urlencode(
            {
                "date_ms": ms,
                "page": page,
                "size": PAGE_SIZE,
                "sort_field": SORT_FIELD,
                "sort_dir": SORT_DIR,
            }
        )
        url = f"{BASE_URL}{LIMIT_UP_POOL_PATH}?{params}"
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
                        f"{exc}（page={page}）：网络错误/5xxx 退避重试已用尽"
                        f"（{len(NETWORK_BACKOFF_S)} 次）"
                    ) from (exc.cause or exc)
                wait = NETWORK_BACKOFF_S[net_retries]
                net_retries += 1
                log.warning(
                    "fuyao 网络类失败（page=%s）：%s；%.1fs 后第 %d 次重试",
                    page, exc, wait, net_retries,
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
                        f"daily_limited）：停止自动重试，明日再试；page={page}"
                    )
                # rate_limited 与缺失/未知 message 同一份限流预算（官方：请求过快请
                # 降频退避；遇到其他限流提示请降低并发量并稍后重试）。
                if rate_retries < len(RATE_LIMIT_BACKOFF_S):
                    wait = RATE_LIMIT_BACKOFF_S[rate_retries]
                    rate_retries += 1
                    log.warning(
                        "fuyao 限流 4001（message=%r，HTTP %s，page=%s）：%.1fs 后第 %d 次重试",
                        message, status, page, wait, rate_retries,
                    )
                    self._wait(wait)
                    continue
                raise FetchError(
                    f"fuyao 限流 4001：退避重试已用尽（{len(RATE_LIMIT_BACKOFF_S)} 次，"
                    f"message={message!r}，HTTP {status}，page={page}），需降频后人工重跑"
                )
            detail = f"HTTP {status} code={code} message={message!r} page={page}"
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

    # ------------------------------------------------------------ zt_pool
    def fetch_zt_pool(self, trade_date: str) -> list[dict]:
        """按 `date_ms` 逐页取当日涨停池 → 既有 16 列落库行（`pool_type='zt'`）。

        缺 Key 在当前函数的第一行解析（发任何请求之前）→ 配置错误 FetchError。
        分页按官方 `pagination.pages`；`pages` 缺失或超过 `MAX_PAGES` 报错而不是
        静默截断。当日无池数据 → 空列表（正常语义，非错误）。
        """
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
            payload = self._request_page(api_key, ms, page)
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
                    f"fuyao 涨停池响应缺 pagination.pages（page={page}）：无法确认已取全，"
                    "不静默截断"
                )
            if pages > MAX_PAGES:
                raise FetchError(
                    f"fuyao 涨停池 pagination.pages={pages} 超过上限 {MAX_PAGES}"
                    f"（size={PAGE_SIZE}）：报错不静默截断"
                )
            if page >= pages:
                break
            page += 1
        total = _int(pagination.get("total"))
        if total is not None and total != len(items):
            log.warning(
                "fuyao 涨停池 pagination.total=%s 与实取行数 %d 不一致（%s）",
                total, len(items), trade_date,
            )
        return map_limit_up_pool_rows(items, "zt")

    # zt_pool 之外的 section 不由本适配器承载（strong_stocks 为库内自算）
    def fetch_strong_stocks(self, trade_date: str) -> list[dict]:
        raise FetchError(
            "fuyao 适配器只承载涨停池（strong_stocks 为库内自算）", kind="unsupported"
        )

    def fetch_indices(self, trade_date: str) -> list[dict]:
        raise FetchError("fuyao 适配器不支持 indices", kind="unsupported")

    def fetch_index_spot(self, index_code: str) -> list[dict]:
        raise FetchError("fuyao 适配器不支持指数补抓", kind="unsupported")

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
