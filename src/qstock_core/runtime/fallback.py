"""抓取 fallback 编排内核（issue #92/#242，ADR 0007 三态契约）。

CLI 的市场采集链与 MCP 的基本面透传链共用同一套重试、退避、故障分类与
全失败结构；具体链成员（哪些适配器、抓什么）分别留在两个入口侧，本模块
只依赖适配器协议（name + fetch_*），不感知具体数据库或第三方库。

按给定适配器顺序尝试，每源最多重试 2 次（最多 3 次尝试）；同源重试间按
RETRY_BACKOFF_S 指数退避（±25% 抖动）；failure_kind=unsupported 的源为
by-design 不支持，单次即弃不重试。全失败抛 AllSourcesFailed，携带
attempted_sources（每源尝试次数、错误与 failure_kind）。
"""

import random
from time import sleep
from typing import Callable

from qstock_core.domain.errors import fetch_failure_kind, iter_exception_chain
from qstock_core.runtime.baostock_errors import BaostockError

DEFAULT_MAX_RETRIES = 2

# 同源重试退避基数（秒，issue #87）：第 i 次重试前睡 RETRY_BACKOFF_S[i-1]
# × ±25% 抖动；超出序列长度时沿用末值
RETRY_BACKOFF_S = (0.5, 1.0, 2.0)

UPSTREAM_RETRY_ADVICE = (
    "连接级故障通常为临时性，建议稍后重试；"
    "持续失败请按 attempted_sources 逐源检查数据源可达性"
)


class AllSourcesFailed(RuntimeError):
    """所有数据源在给定分段上均失败。

    attempted 为每源的 {source, attempts, error, failure_kind}；failure_kind 取值
    unsupported / connection / other（ADR 0007）；单 code 指数补漏路径
    （fetch_index_spot_with_fallback）另有 empty——源口径不含该指数，
    与 unsupported 一样不算抓取故障。
    """

    def __init__(self, attempted: list[dict]):
        self.attempted = attempted
        summary = "; ".join(f"{a['source']}: {a['error']}" for a in attempted)
        super().__init__(f"全部数据源失败（{summary}）")


def _originates_from_baostock_error(exc: BaseException) -> bool:
    """异常链里是否出现 BaostockError：租约/会话故障切链不重试。"""
    return any(isinstance(cur, BaostockError) for cur in iter_exception_chain(exc))


def aggregate_error_kind(attempted: list[dict]) -> str:
    """逐源 failure_kind 聚合 error_kind（ADR 0007）。

    by-design 不支持（unsupported）的源不算抓取故障、不参与判定；其余源中
    任一连接级故障即 upstream_unreachable，否则 fetch_failed。
    """
    failures = [a for a in attempted if a["failure_kind"] != "unsupported"]
    if any(a["failure_kind"] == "connection" for a in failures):
        return "upstream_unreachable"
    return "fetch_failed"


def aggregate_patch_error_kind(attempted: list[dict]) -> str:
    """单 code 指数补漏的 error_kind 聚合（issue #49，复用 ADR 0007 三态命名）。

    empty（源口径不含该指数）与 unsupported 一样不算抓取故障；其余源中任一
    连接级故障即 upstream_unreachable，有非连接级失败即 fetch_failed；
    全部 empty/unsupported 为 no_data_for_date（白名单指数当日全源无行情，
    正常语义，但覆盖目标未达成，由工具层列入 patch failed 明细）。
    """
    failures = [
        a for a in attempted if a["failure_kind"] not in ("unsupported", "empty")
    ]
    if any(a["failure_kind"] == "connection" for a in failures):
        return "upstream_unreachable"
    if failures:
        return "fetch_failed"
    return "no_data_for_date"


def with_retry_fallback(
    adapters,
    call: Callable,
    max_retries: int,
    fatal: Callable[[BaseException], bool] | None = None,
) -> dict:
    """按顺序尝试各数据源，成功返回 {result, source, attempted_sources}。

    每源最多 `max_retries + 1` 次尝试，循环语义：
    - 同源重试间按 RETRY_BACKOFF_S 退避（±25% 抖动）；
    - `failure_kind=unsupported`（by-design 不支持）或异常链含 `BaostockError`
      （租约/会话故障切链不重试）→ 该源**单次即弃**，直接转下一个源；
    - 抛出的异常若带 `no_retry = True` 属性 → 该源**单次即弃**（不重试、直接转下一个
      源；issue #312 fuyao `daily_limited`：官方「停止自动重试」，不该再打第二遍）；
    - `fatal(异常) is True` 的失败**不重试、也不落到下一个源**：直接上抛由调用方定性
      （issue #312：fuyao 缺 Key/`2003` 是配置错误，不能静默回退成「无数据」）；
      `fatal=None` 时不启用这条直抛路径（行为与既有一致）。
    """
    attempted: list[dict] = []
    for adapter in adapters:
        error = None
        kind = None
        source_meta = None
        attempts = 0
        for attempt in range(max_retries + 1):
            if attempt:
                base = RETRY_BACKOFF_S[min(attempt - 1, len(RETRY_BACKOFF_S) - 1)]
                sleep(base * random.uniform(0.75, 1.25))
            attempts += 1
            try:
                result = call(adapter)
                return {
                    "result": result,
                    "source": adapter.name,
                    "attempted_sources": attempted,
                }
            except BaostockError:
                raise
            except Exception as e:  # noqa: BLE001 - 适配器任何失败都收敛为"该源失败"
                if fatal is not None and fatal(e):
                    raise  # 致命失败：不重试、不落到下一个源（issue #312 配置错误）
                error = str(e)
                kind = fetch_failure_kind(e)
                source_meta = getattr(e, "source_meta", source_meta)
                if getattr(e, "no_retry", False):
                    break  # 显式单次即弃（如 fuyao daily_limited）：转下一个源，不打第二次
                if kind == "unsupported" or _originates_from_baostock_error(e):
                    break
        attempted.append(
            {
                "source": adapter.name,
                "attempts": attempts,
                "error": error,
                "failure_kind": kind,
            }
        )
        if source_meta is not None:
            attempted[-1]["source_meta"] = source_meta
    raise AllSourcesFailed(attempted)
