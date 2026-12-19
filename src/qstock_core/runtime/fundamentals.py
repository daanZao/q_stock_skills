"""基本面透传上游能力（issue #6/#115/#242）：MCP proxy 能力面的唯一上游面。

落点是共享核心 runtime 而不是某个入口包（#241 review 转入项、#242 定案）：
基本面透传不落库、只经 fallback 链向上游取数，但它的两个承载源（akshare /
baostock）与 CLI 的市场采集适配器共用可选依赖接缝。放进入口包就会让 MCP
连带上 CLI 采集代码（或反之），因此协议、实现与默认链一起下沉到 core，
MCP 只经 core 拿链。CLI 不消费这条链。

承载源（issue #115/#121 定稿）：akshare → baostock。
- akshare：新浪财务摘要（financial_abstract）+ 百度股市通估值日序列
  （valuation），section 级容错，全部无数据才抛 FetchError 触发 fallback；
- baostock：最近季度 profit/growth 兜底透传，北交所代码明确拒绝。

字段名保留上游原名（仅做 JSON 安全化），工具层原样回传。
"""

import logging
from typing import Protocol, Sequence

from qstock_core.domain.codes import is_bse_code, to_baostock_code
from qstock_core.domain.deprecations import PLANNED_ABSENT_SECTIONS
from qstock_core.domain.errors import FetchError
from qstock_core.domain.output import error as _error
from qstock_core.runtime.baostock_api import BaostockApi
from qstock_core.runtime.baostock_errors import (
    BaostockError,
    BaostockTimeout,
    BaostockUpstreamError,
)
from qstock_core.runtime.baostock_lease import BaostockLease, current_lease_context
from qstock_core.runtime.baostock_lock import baostock_error
from qstock_core.runtime.fallback import (
    DEFAULT_MAX_RETRIES,
    AllSourcesFailed,
    with_retry_fallback,
)
from qstock_core.runtime.upstream import import_akshare  # noqa: F401 - 补丁接缝与再导出
from qstock_core.utils.json_safe import json_safe
log = logging.getLogger(__name__)


class FundamentalsAdapter(Protocol):
    """基本面透传（issue #6）协议：proxy 能力面，不规格化、不落库。

    fetch_fundamentals 返回 {section: 原始记录} 的透传 payload：section 名对应
    上游接口，记录保留上游原始字段名（仅做 JSON 安全化），工具层原样回传。
    失败抛 FetchError；空 payload（所有 section 均无数据）视为该源失败。
    """

    name: str

    def fetch_fundamentals(self, stock_code: str) -> dict: ...


# ---------------------------------------------------------------- 百度股市通估值（issue #115）

# stock_zh_valuation_baidu 的指标枚举（akshare docstring 定稿）；
# period 取近一年：单股单指标一次请求即全年日序列，与调研实测一致
#（docs/research/2026-10-20-fundamental-gaps.md）。
_BAIDU_VALUATION_INDICATORS = ("总市值", "市盈率(TTM)", "市盈率(静)", "市净率", "市现率")
_BAIDU_VALUATION_PERIOD = "近一年"


def _fetch_baidu_valuation(ak, stock_code: str) -> tuple[dict, list[str]]:
    """百度股市通估值日序列：逐指标抓取（date/value 列原样保留上游）。

    单指标失败只记 errors 不拖垮其他指标；全部指标无数据返回空 dict
    （由调用方记 valuation section 失败）。上游列为 date（日期）/value
    （数值），经 json_safe 序列化为 ISO 字符串/数值。
    """
    series: dict = {}
    errors: list[str] = []
    for indicator in _BAIDU_VALUATION_INDICATORS:
        try:
            df = ak.stock_zh_valuation_baidu(
                symbol=stock_code, indicator=indicator, period=_BAIDU_VALUATION_PERIOD
            )
        except Exception as e:  # noqa: BLE001 - 单指标失败不拖垮其他指标
            errors.append(f"{indicator}: {e}")
            continue
        if df is not None and not df.empty:
            series[indicator] = json_safe(df.to_dict("records"))
        else:
            errors.append(f"{indicator}: 空返回")
    return series, errors


class AkshareFundamentalsAdapter:
    """akshare 基本面透传：新浪财务摘要 + 百度股市通估值日序列。"""

    name = "akshare"

    def fetch_fundamentals(self, stock_code: str) -> dict:
        """财务摘要 + 估值序列透传：section 名对应上游接口，字段名原样保留。

        financial_abstract 为新浪财务摘要（幸存，非东财）；valuation 为百度
        股市通估值日序列（issue #115，替代已被 akshare 移除的乐咕
        stock_a_indicator_lg——原 valuation_indicator section 随之退役）。
        section 级容错：拿到什么传什么（失败 section 记入 errors 键），
        全部无数据才抛 FetchError 触发 fallback。
        """
        ak = import_akshare()
        payload: dict = {}
        errors: list[str] = []
        try:
            df = ak.stock_financial_abstract(symbol=stock_code)
        except Exception as e:  # noqa: BLE001 - 单 section 失败不拖垮其他
            errors.append(f"financial_abstract: {e}")
        else:
            if df is not None and not df.empty:
                payload["financial_abstract"] = json_safe(df.to_dict("records"))
            else:
                errors.append("financial_abstract: 空返回")
        valuation, valuation_errors = _fetch_baidu_valuation(ak, stock_code)
        if valuation:
            payload["valuation"] = valuation
        errors.extend(f"valuation: {e}" for e in valuation_errors)
        if not payload:
            raise FetchError(
                f"akshare 基本面无数据（{stock_code}）: {'; '.join(errors) or '空返回'}"
            )
        if errors:
            log.warning("akshare 基本面部分 section 失败: %s", "; ".join(errors))
            payload["errors"] = errors
        return payload


class BaostockFundamentalsAdapter:
    """baostock 基本面兜底：最近季度利润/成长数据透传。"""

    name = "baostock"

    def _call_api(self, method: str, *args, **kwargs):
        context = current_lease_context()
        BaostockLease().require(auto=context.identity.entry == "cli")
        try:
            return getattr(BaostockApi.get(), method)(*args, **kwargs)
        except BaostockTimeout as exc:
            raise FetchError(str(exc), kind="connection") from exc
        except BaostockUpstreamError as exc:
            kind = "connection" if exc.details.get("retryable") else None
            raise FetchError(str(exc), kind=kind) from exc

    def fetch_fundamentals(self, stock_code: str) -> dict:
        """最近季度利润/成长数据透传：字段名原样保留上游。

        北交所代码明确拒绝（同日线约束）；接口按年+季度查询，从当前季度
        向前最多回溯 4 季取最新有数据的一季。profit/growth 彼此独立，
        均无数据才抛 FetchError 结束 fallback 链。
        """
        if is_bse_code(stock_code):
            raise FetchError(
                f"baostock 不支持北交所代码 {stock_code}（4/8/9 开头）",
                kind="unsupported",
            )
        bs_code = to_baostock_code(stock_code)
        payload = self._call_api("fetch_fundamentals", bs_code)
        return json_safe(payload)


def default_fundamentals_adapters() -> list[FundamentalsAdapter]:
    """基本面透传（issue #6）fallback 链：akshare → baostock（issue #115）。

    akshare 提供新浪财务摘要（financial_abstract）+ 百度股市通估值日序列
    （valuation）；base_info 随东财链路退役（planned_absent，见
    deprecations，#113 第四态机制接管）；baostock 兜底最近季度
    profit/growth。
    """
    return [AkshareFundamentalsAdapter(), BaostockFundamentalsAdapter()]


def fetch_fundamentals_with_fallback(
    adapters: Sequence[FundamentalsAdapter],
    stock_code: str,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> dict:
    """基本面透传（issue #6），成功返回 {data, source, attempted_sources}。

    data 为适配器返回的 {section: 原始记录} 透传 payload；无数据的源由适配器
    自行抛 FetchError（空 payload 不落到这里），全失败抛 AllSourcesFailed。
    """
    r = with_retry_fallback(
        adapters,
        lambda a: a.fetch_fundamentals(stock_code),
        max_retries,
    )
    return {
        "data": r["result"],
        "source": r["source"],
        "attempted_sources": r["attempted_sources"],
    }


def get_fundamentals(
    stock_code: str,
    adapters: Sequence[FundamentalsAdapter] | None = None,
) -> dict:
    """基本面数据透传响应（CLI `fundamentals` 命令与 MCP get_fundamentals 共用）。

    按个股代码返回上游原始数据，不规格化、不落库。响应带 planned_absent 键
    （弃用清单 deprecations，第四态先行承载）：弃用 section（base_info）是
    决策性缺席——明确列出原因，不进 errors、不误报故障（issue #115；编排侧
    第四态由 #113 接管）。
    """
    tool = "get_fundamentals"
    params = {"stock_code": stock_code}
    if adapters is None:
        adapters = default_fundamentals_adapters()
    try:
        result = fetch_fundamentals_with_fallback(adapters, stock_code)
    except BaostockError as exc:
        return baostock_error(tool, params, exc)
    except AllSourcesFailed as e:
        return _error(
            tool,
            params,
            "全部数据源失败（各源错误见 attempted_sources）",
            attempted_sources=e.attempted,
            planned_absent=dict(PLANNED_ABSENT_SECTIONS),
        )
    return {
        "status": "ok",
        "tool": tool,
        "params": params,
        "source": result["source"],
        "data": result["data"],
        "attempted_sources": result["attempted_sources"],
        "planned_absent": dict(PLANNED_ABSENT_SECTIONS),
    }


__all__ = [
    "FundamentalsAdapter",
    "AkshareFundamentalsAdapter",
    "BaostockFundamentalsAdapter",
    "default_fundamentals_adapters",
    "fetch_fundamentals_with_fallback",
    "get_fundamentals",
]
