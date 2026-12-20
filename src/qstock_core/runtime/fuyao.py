"""同花顺官方数据服务 fuyao REST 传输内核（ADR 0024；issue #269/#271 定型，#312 下沉 core）。

本模块只放**传输内核**：BASE_URL、凭据解析、串行节流、限流/网络两份有界退避
预算与错误码分派、单次 GET 的信封解析。两个消费方共用同一份实现：

- `qstock_cli/adapters/fuyao_adapter.py`（`FuyaoAdapter`）：`zt_pool` 三池（ADR 0024）
  与 `hot_pool` 热榜（ADR 0025）的市场采集面——分页、端点、落库映射都在那边；
- `qstock_core/runtime/fundamentals.py`（`FuyaoFundamentalsAdapter`）：
  `get_fundamentals` 财务 sections 透传面（issue #312，Spec #300 D3）——请求按
  「查询」发起，不落库。

**为什么在 core 而不是 CLI**：`qstock_core` 不得 import 入口包（门禁
`tests/infra/test_core_import_boundaries.py`），而基本面透传面必须住在 core
（ADR 0022 §5：MCP 唯一向上游取数的能力面，CLI 不消费那条链），所以传输内核
只能落 core、CLI 反过来复用；`fuyao_adapter` 把这里的常量与 `resolve_api_key`
原样再导出，既有引用点（含 `probe` 与既有测试）零漂移。传输只依赖标准库
`urllib.request`（先例见 `ths_adapter.py`/`tencent_adapter.py`），不引新依赖。

官方契约（2026-12-19 复核，本地快照 `docs/api/README.md` 错误处理段）：
请求头 `X-api-key: <HITHINK_FINANCE_API_KEY>`；响应信封
`{code, message, request_id, data}`，**成功 = HTTP 200 且 `code == 0`**。
错误码分档：`1xxx`/`2xxx` 调用方可修复错误（不重试）；`2003` 无权限或 Key
无效；`4001` 限流（REST 返回 HTTP 429 + `data=null`）；`5xxx` 服务端异常。

**数据源纪律（ADR 0024 决策 7 与 Consequences；官方只写机制、一个数值都不公布）**：

- 官方文档仅写明「秒限额或日限额触发时 HTTP 429 + `code=4001`，`message` 分
  `rate_limited`（请求过快：降频退避重试）与 `daily_limited`（今日额度已上限：
  停止自动重试、明日再试）」，**秒限额数值、日额度数值、并发上限与窗口一律未
  公布**（2026-12-19 复核，未实测任何数值）。
- **请求失败的处理按官方错误处理逻辑**（2026-12-19 复核 `docs/api/README.md`：
  「`1xxx` 和 `2xxx` 属于调用方可修复错误，不应无条件重试。网络错误和 `5xxx` 可
  在有界次数内退避重试」；`4001` 限流「秒限时降频退避，日限时明日再试」）；
  2026-12-19 用户决策：可重试的**两类各给一份独立预算**，单个请求最坏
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
  * `MIN_INTERVAL_S = 0.5`：请求**串行**、无并发、单线程逐个发，相邻请求最短
    间隔 0.5 秒；实现为「上一请求完成后至少等 0.5 秒再发下一请求」，不引入单调
    时钟补偿（保守且可测）。
  * 两条退避序列各 3 个元素 = 各最多 3 次重试（ADR 0024「(1,2,4) 秒最多 3 次重试」，
    2026-12-19 用户确认取「重试 3 次」读法，否则第 3 个 4 秒元素永不使用）。
  * 节流状态只在进程内单实例持有，不跨进程/不并发共享；官方未公布并发上限，未采用
    任何并发。
- 待验证项（尚未实测，禁止抄成已验证结论）：0.5 秒间隔是否足以避免
  `rate_limited`；单日额度可支撑多少次全量池采集；`pages` 上限 50 的实际触达性；
  退避序列长度是否与官方真实限流窗口匹配（本仓库自选）。
  （#312 新接的 `financials/*` 三报表 + 指标端点的请求节奏同属这批**未验证**缺省：
  按查询发起、串行、不并发——未做过任何真实节奏实测。）

凭证：`HITHINK_FINANCE_API_KEY` 由仓库根 `.env` 或环境变量提供（`env_file`
最小加载器，环境变量永远优先）。缺键或上游 `2003` 为**配置错误**：抛
`FuyaoConfigError`（`FetchError` 子类）、不发任何请求、不写任何行。是否「不落到
下一个承载」由调用方决定：市场采集链按段级 error 上报（既有行为不变），基本面
透传链把配置错误当致命失败（issue #312：不静默回退成「无数据」）。
"""

import json
import logging
import os
import urllib.error
import urllib.request

from qstock_core.domain.errors import FetchError
from qstock_core.runtime import fallback as _fallback
from qstock_core.runtime.env_file import load_env_file

log = logging.getLogger(__name__)

BASE_URL = "https://fuyao.aicubes.cn"
TIMEOUT_SEC = 20

# 凭证环境变量（仓库根 .env 或进程环境；环境变量优先，见 env_file）
API_KEY_ENV = "HITHINK_FINANCE_API_KEY"

# 见模块头注「数据源纪律」：以下三个常量是用户 2026-12-19 决策的未验证缺省，待验证。
MIN_INTERVAL_S = 0.5
RATE_LIMIT_BACKOFF_S = (1.0, 2.0, 4.0)  # 4001 限流（rate_limited 与缺失/未知 message）
NETWORK_BACKOFF_S = (1.0, 2.0, 4.0)  # 网络错误与 5xxx：与限流分开的一份独立预算


class FuyaoDailyLimitError(FetchError):
    """fuyao 今日额度已上限（`code=4001` + `message=daily_limited`）。

    官方明示「停止自动重试、明日再试」：不重试、不做退避；基本面透传面据此
    **立即停本步**（不再发后续请求，issue #312），市场采集面按既有段级 error
    上报（`FetchError` 子类，行为不变）。`no_retry = True` 让
    `with_retry_fallback` 单次即弃、直接转下一个承载（不再打第二遍同一源）。
    """

    no_retry = True

class FuyaoConfigError(FetchError):
    """fuyao 配置错误（缺 `HITHINK_FINANCE_API_KEY` / 上游 `2003` 无权限）。

    仍是 `FetchError`（既有市场采集链按段级 error 上报的行为不变）；基本面透传
    链额外把它当**致命**处理：`with_retry_fallback(..., fatal=...)` 直接上抛，
    不重试、不落到下一个承载、不静默回退成「无数据」（issue #312）。
    """


def resolve_api_key(explicit: str | None = None) -> str:
    """取 `HITHINK_FINANCE_API_KEY`：显式入参 → 进程环境 → 仓库根 `.env`。

    只补未设置的键（环境变量永远优先，见 `env_file`）。缺失 → 抛配置错误
    `FuyaoConfigError`（调用方在发任何请求之前调用本函数）。
    """
    key = explicit if explicit else None
    if key is None:
        key = os.environ.get(API_KEY_ENV)
    if not (key and key.strip()):
        load_env_file()  # 定位规则见 env_file：QSTOCK_ENV_FILE 覆盖 / 向上找 pyproject.toml
        key = os.environ.get(API_KEY_ENV)
    if not (key and key.strip()):
        raise FuyaoConfigError(
            f"fuyao 配置错误：未设置 {API_KEY_ENV}（在仓库根 .env 或环境变量中提供，"
            "ADR 0024 §7）；不发请求、不回退旧源、不写任何行"
        )
    return key.strip()


class RetryableNetworkFailure(Exception):
    """传输内核内部信号：可重试的网络/服务端故障（官方「网络错误和 `5xxx` 可在有界
    次数内退避重试」）。不外泄——`FuyaoRestClient._request` 在预算内退避重试，耗尽
    后转成 `FetchError` 并沿异常链保留 `cause`，使 `fetch_failure_kind` 仍能判定
    连接级。
    """

    def __init__(self, message: str, *, cause: BaseException | None = None):
        super().__init__(message)
        self.cause = cause


def try_json_object(text: str) -> dict | None:
    """响应体 → dict；非合法 JSON 或非对象返回 None。"""
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def http_get_json(url: str, headers: dict, timeout: float) -> tuple[int, dict]:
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
        payload = try_json_object(body)
        if payload is None:
            raise RetryableNetworkFailure(
                f"fuyao HTTP 错误：status={e.code}（响应体非 JSON 信封）", cause=e
            ) from e
        return status, payload
    except Exception as e:  # noqa: BLE001 - URLError/超时/TLS 断连等传输错误
        raise RetryableNetworkFailure(f"fuyao 传输错误：{e}", cause=e) from e
    payload = try_json_object(body)
    if payload is None:
        raise RetryableNetworkFailure(f"fuyao 返回非法 JSON 信封：status={status}")
    return status, payload


class FuyaoRestClient:
    """fuyao REST 客户端内核：串行节流 + 两份有界退避预算 + 错误码分派。

    `_request(api_key, url, context=...)` 是唯一请求出口（含预算与分派）；子类只
    负责拼 URL、解析 `data` 与映射。`sleep` 可注入（测试断言间隔用，不真睡）。
    """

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

        `context` 只进日志/错误文案（如 `page=1` / `list_type=hot` / `statement=income`）。
        成功判定 = HTTP 200 且 `code == 0`（官方契约）。其余按官方错误处理逻辑：
        限流预算内重试 `code=4001`（`rate_limited`，及缺失/未知 message）；网络预算内
        重试网络错误（传输层、非 JSON 信封的 HTTP 错误、HTTP 200 非 JSON 响应体）与
        `5000..5999`；`daily_limited`、`2003` 与其余 `1xxx`/`2xxx` 立即致命不重试。
        预算耗尽一律 FetchError（`2003` 是 `FuyaoConfigError`）。
        """
        headers = {"X-api-key": api_key, "Accept": "application/json"}
        rate_retries = 0
        net_retries = 0
        while True:
            self._before_request()
            try:
                status, payload = http_get_json(url, headers, self._timeout)
            except RetryableNetworkFailure as exc:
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
                    raise FuyaoDailyLimitError(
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
                raise FuyaoConfigError(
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


__all__ = [
    "BASE_URL",
    "TIMEOUT_SEC",
    "API_KEY_ENV",
    "MIN_INTERVAL_S",
    "RATE_LIMIT_BACKOFF_S",
    "NETWORK_BACKOFF_S",
    "FuyaoConfigError",
    "FuyaoDailyLimitError",
    "RetryableNetworkFailure",
    "FuyaoRestClient",
    "resolve_api_key",
    "try_json_object",
    "http_get_json",
]
