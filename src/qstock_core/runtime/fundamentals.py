"""基本面透传上游能力（issue #6/#115/#242）：MCP proxy 能力面的唯一上游面。

落点是共享核心 runtime 而不是某个入口包（#241 review 转入项、#242 定案）：
基本面透传不落库、只经 fallback 链向上游取数，但它的两个承载源（akshare /
baostock）与 CLI 的市场采集适配器共用可选依赖接缝。放进入口包就会让 MCP
连带上 CLI 采集代码（或反之），因此协议、实现与默认链一起下沉到 core，
MCP 只经 core 拿链。CLI 不消费这条链。

承载源（issue #115/#121 定稿；#312 / Spec #300 D3 拍板财务主源换同花顺官方）：
fuyao → akshare → baostock（旧承载保留作**显式 fallback**，不删代码）。
- fuyao（`FuyaoFundamentalsAdapter`，**财务 sections 主源**，链首位）：同花顺官方
  `GET /api/a-share/financials/{income-statements,balance-sheets,cash-flow-statements}`
  （单只 + `period=quarterly` + `limit=4`）与 `financials/indicators`（单只单报告期），
  以**新 section 名共存**：`ths_income_statement` / `ths_balance_sheet` /
  `ths_cash_flow_statement` / `ths_financial_indicators`（旧 `financial_abstract`/
  `profit`/`growth` 形状不动）；未映射的 `index_id` 不进 sections、计入
  `unmapped_index_ids`；估值段仍由下面的百度股市通日序列承载（fuyao 只有
  `valuations/snapshot` 最新快照，issue #312 Q5 不接）；
- akshare：新浪财务摘要（financial_abstract）+ 百度股市通估值日序列
  （valuation），section 级容错，全部无数据才抛 FetchError 触发 fallback；
- baostock：最近季度 profit/growth 兜底透传，北交所代码明确拒绝。

字段名保留上游原名（仅做 JSON 安全化），工具层原样回传。
"""

import logging
import urllib.parse
from typing import Protocol, Sequence

from qstock_core.domain.codes import (
    is_bse_code,
    market_of,
    normalize_stock_code,
    to_baostock_code,
)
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
from qstock_core.runtime.fuyao import (
    BASE_URL,
    FuyaoConfigError,
    FuyaoDailyLimitError,
    FuyaoRestClient,
    resolve_api_key,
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


# ---------------------------------------------------------------- 同花顺官方 fuyao 财务（issue #312）

# Spec #300 D3 拍板：财务 sections 主源 = 同花顺官方，旧承载（akshare 新浪摘要 /
# baostock 季度）降为**显式 fallback**。透传契约（ADR 0005 / 0022 §5）：返回
# {section: 原始记录}，键名保留上游、仅 JSON 安全化，不规格化、不落库。
#
# 端点与参数选择（**按「查询」发起，不是批量采集**，issue #312 Q6）：
# - `GET /api/a-share/financials/indicators`：单只 + 单报告期（`report=yyyy-1|2|3|4`），
#   无批量端点、无区间端点 → 一只一期 = 1 请求；本面按查询发起，不做 4 个季度轮询。
# - `GET /api/a-share/financials/{income-statements,balance-sheets,cash-flow-statements}`：
#   单只 + `period=quarterly` + `limit=4`（官方 `limit` 1..20、默认 4，按 `period_end`
#   降序 = 最近 4 个季度，与旧 baostock 段「最近季度」语义连续）。
#   不用 `-batch`（≤10 只共用同一时间窗，属批量采集面）、不用 `start`+`end` 区间模式
#   （≤10 年闭区间，与 `limit` 互斥：混用或半开 → `code=1004`）。
# - `report` 不读本地时钟、不猜报告期：由同期 `income-statements` 最新一条记录的
#   `fiscal_year`/`fiscal_period` 推出（`FY` 视同 Q4）；推不出就不发指标请求。
# - 请求顺序固定：income → balance → cash_flow → indicators →（估值段走 akshare 百度）。
# - 估值段**不在 fuyao 承载范围内**：fuyao 只有 `valuations/snapshot`（仅最新、无历史、
#   无分页、≤100 token/次，issue #312 Q5 **不接**），百度股市通日序列保持不变
#   （ADR 0011），响应在 `section_notes` 里披露（见 SECTION_SOURCE_NOTES）。
#
# 单位与保真（issue #312 Q4 的三处坑，本面**透传不换算**）：
# ① 三报表金额是 `currency` 原币（恒 `CNY`）**元**——**不套** ADR 0006 的万元换算
#    （那条规约只约束落库列；proxy 面按 ADR 0011 保留上游单位），`basic_eps` 元/股，
#    `null` = 该期未披露（不补零）；
# ② `financials/indicators` 的 `value` 是**原始数值字符串**（保留上游精度，
#    `"89.12000000"`），百分比类是**百分数值**（`89.12` 就是 89.12%，不 ×100、不 /100），
#    缺失标准化为 `null`；
# ③ `report_date_ms`（披露日）/`period_end_ms`（报告期末）是**毫秒时间戳**，不得当
#    `yyyymmdd` 字符串处理（本面不落库，响应原样保真）。
# 口径提示：`index_weighted_avg_roe`（加权）与 baostock `profit.roeAvg`（平均）同名不同
# 口径，保留 fuyao 原名并在 section 内披露，不做换算对齐（#302 §2.4）。
#
# 新 section 名**共存**（issue #312 Q2，不原地改旧 section 形状）：
# `ths_income_statement` / `ths_balance_sheet` / `ths_cash_flow_statement` /
# `ths_financial_indicators`；未映射的 `index_id` 不进 sections（不伪造、不静默丢：
# 列进该 section 的 `unmapped_index_ids`）。
FUYAO_INDICATORS_PATH = "/api/a-share/financials/indicators"
FUYAO_STATEMENT_PATHS = {
    "income": "/api/a-share/financials/income-statements",
    "balance": "/api/a-share/financials/balance-sheets",
    "cash_flow": "/api/a-share/financials/cash-flow-statements",
}
THS_INDICATORS_SECTION = "ths_financial_indicators"
THS_STATEMENT_SECTIONS = {
    "income": "ths_income_statement",
    "balance": "ths_balance_sheet",
    "cash_flow": "ths_cash_flow_statement",
}
# 三报表请求参数（官方 `period ∈ {annual, quarterly}`，`annual` 仅 Q4）
STATEMENT_PERIOD = "quarterly"
STATEMENT_LIMIT = 4

# 官方契约 ebf0d04（2026-12-18）`financials-indicators.md` 的 24 个 `index_id` 全集
# （五能力块 4/5/5/5/5，见 docs/research/2026-12-20-fuyao-field-parity-302.md §2.2）。
# 只有这些进 sections；块里出现集合外的 id（上游新增指标）不进 sections，计入
# `unmapped_index_ids`——下游按已知 id 取数不会踩到未对齐口径。
# 注：V5 的逐 `index_id` ↔ 新浪摘要 80 指标覆盖率**仍待验证**（本票零真实上游请求）。
FUYAO_INDICATOR_IDS = frozenset(
    {
        # growth (4)
        "total_assets_growth_ratio",
        "net_profit_yoy_growth_ratio",
        "operating_income_yoy_growth_ratio",
        "operating_profit_yoy_growth_ratio",
        # profitability (5)
        "sale_gross_margin",
        "sale_net_interest_ratio",
        "total_assets_net_ratio",
        "index_deduct_weighted_avg_roe",
        "index_weighted_avg_roe",
        # solvency (5)
        "current_ratio",
        "quick_ratio",
        "assets_debt_ratio",
        "cash_ratio",
        "earned_interest_multiple",
        # operation (5)
        "long_term_debt_equity_ratio",
        "total_assets_turnover_ratio",
        "inventory_turnover_ratio",
        "current_assets_turnover_ratio",
        "receive_account_turnover_ratio",
        # cash-flow (5)
        "cash_operating_index",
        "operating_cash_flow_net_divide_income",
        "net_profit_cash_content",
        "operating_cash_net_yoy_growth_ratio",
        "cash_meet_invest_ratio",
    }
)

# `fiscal_period` → 官方 `report=yyyy-N` 的 N（`annual` 口径的 `FY` 就是 Q4）
_REPORT_QUARTERS = {"Q1": 1, "Q2": 2, "Q3": 3, "Q4": 4, "FY": 4}
# 市场 → `thscode` 交易所后缀（`qstock_core.domain.codes.market_of`；9 开头含
# 920xxx 北交所，900xxx 沪 B 由 market_of 明确拒绝）
_THS_MARKETS = {"sh": "SH", "sz": "SZ", "bj": "BJ"}

# 递归过滤未映射 index_id 用的哨兵（丢弃该节点）
_DROP = object()


def to_thscode(stock_code: str) -> str:
    """6 位 A 股代码 → 同花顺 `thscode`（`600519` → `600519.SH`）。

    映射规则（#302 §1.2 实测 5,587 条：`thscode == ticker + "." + exchange`
    0 条不一致、`exchange ∈ {SH,SZ,BJ}` 无空值、代码前缀 ↔ 交易所 100% 一致）
    **复用** `qstock_core.domain.codes` 的既有市场路由，不另立前缀表：
    `market_of` / `normalize_stock_code` 一并带来北交所旧码 → 920 归一化与
    `900xxx`/`200xxx` 等非 A 股代码的 `unsupported` 拒绝。
    """
    code = normalize_stock_code(stock_code)
    return f"{code}.{_THS_MARKETS[market_of(code)]}"


def _report_param(record: dict | None) -> str | None:
    """报表记录 → `financials/indicators` 的 `report` 参数（`yyyy-N`）。

    取 `fiscal_year` + `fiscal_period`（`FY` 视同 Q4）；缺任一或期别不在枚举内
    → None（调用方据此跳过指标请求，**不猜报告期**）。
    """
    if not isinstance(record, dict):
        return None
    year = record.get("fiscal_year")
    quarter = _REPORT_QUARTERS.get(
        str(record.get("fiscal_period") or "").strip().upper()
    )
    if not isinstance(year, int) or isinstance(year, bool) or quarter is None:
        return None
    return f"{year}-{quarter}"


def _records(data) -> list[dict]:
    """响应 `data` 里的记录列表（上游容器键名未在 V5 静态对照中确认）。

    取第一段「元素为 dict 的 list」并按上游原序返回（官方按 `period_end` 降序）；
    找不到 → 空列表（调用方按「空返回」记 section error，不伪造记录）。
    """
    if not isinstance(data, dict):
        return []
    for value in data.values():
        if isinstance(value, list) and any(isinstance(r, dict) for r in value):
            return [r for r in value if isinstance(r, dict)]
    return []


def _strip_unmapped(node, unmapped: list[str]):
    """递归剔除未映射的 `index_id` 条目，保留容器结构与上游键名（不规格化）。

    命中 `index_id` 但不在 `FUYAO_INDICATOR_IDS` → 丢弃并记入 `unmapped`；
    其余节点原样（深拷贝构造，不改上游对象）。返回 `_DROP` 表示该节点被剔除。
    """
    if isinstance(node, list):
        kept = []
        for item in node:
            value = _strip_unmapped(item, unmapped)
            if value is not _DROP:
                kept.append(value)
        return kept
    if isinstance(node, dict):
        index_id = node.get("index_id")
        if isinstance(index_id, str) and index_id not in FUYAO_INDICATOR_IDS:
            unmapped.append(index_id)
            return _DROP
        stripped = {}
        for key, value in node.items():
            cleaned = _strip_unmapped(value, unmapped)
            if cleaned is not _DROP:
                stripped[key] = cleaned
        return stripped
    return node

class FuyaoFundamentalsAdapter(FuyaoRestClient):
    """同花顺官方 fuyao 财务承载（issue #312，Spec #300 D3：财务 sections 主源）。

    `name="fuyao"`，传输（Key/串行节流/两份有界退避预算/错误码分派）继承
    `qstock_core.runtime.fuyao.FuyaoRestClient`——与 CLI 的 `zt_pool`/`hot_pool`
    同一份内核与 ADR 0024 的**未验证缺省**（待验证，见该模块头注）。

    错误分派（ADR 0007 三态 + issue #312）：

    - 缺 `HITHINK_FINANCE_API_KEY` / 上游 `2003` → `FuyaoConfigError`（配置错误）：
      不发请求、不重试、**不落到下一个承载**（`fetch_fundamentals_with_fallback`
      把它当致命，`get_fundamentals` 返回 `error_kind="config_error"`）；
    - `4001`：`rate_limited` → 限流预算内有界退避；`daily_limited` →
      `FuyaoDailyLimitError` 立即停本步（不再发后续请求），已拿到的 section 照常
      返回，全空才抛 FetchError；
    - 其余 `1xxx`/`2xxx` 与 `5xxx`/网络错误 → 内核按官方逻辑处理（前者不重试、
      后者有界退避），失败按 section 级容错记 `errors`；四类财务 section 全空才抛
      FetchError 让链落到下一个承载（akshare → baostock）。

    section 级容错与估值段：拿到什么传什么；**至少有一个财务 section 才补百度
    估值段**（`valuation`，与 akshare 段共用同一个 `_fetch_baidu_valuation`）——
    否则「财务全空 + 估值成功」会以 source=fuyao 伪装成功，把旧承载的财务覆盖挡掉。
    """

    name = "fuyao"

    def _get_data(self, api_key: str, path: str, params: dict, *, context: str):
        """单次 fuyao GET → 响应信封的 `data`（预算与错误分派在 `_request`）。"""
        url = f"{BASE_URL}{path}?{urllib.parse.urlencode(params)}"
        return self._request(api_key, url, context=context).get("data")

    def fetch_fundamentals(self, stock_code: str) -> dict:
        """财务 sections 透传：三报表 + 指标（新 section 名）+ 百度估值段。"""
        api_key = resolve_api_key(self._api_key)  # 配置错误：发任何请求之前就抛
        thscode = to_thscode(stock_code)  # 非 A 股代码 → FetchError(unsupported)
        payload: dict = {}
        errors: list[str] = []
        latest_income: dict | None = None
        daily_limited = False
        limit_error: FuyaoDailyLimitError | None = None
        for key in ("income", "balance", "cash_flow"):
            section = THS_STATEMENT_SECTIONS[key]
            try:
                data = self._get_data(
                    api_key,
                    FUYAO_STATEMENT_PATHS[key],
                    {
                        "thscode": thscode,
                        "period": STATEMENT_PERIOD,
                        "limit": STATEMENT_LIMIT,
                    },
                    context=f"statement={key}",
                )
            except FuyaoConfigError:
                raise  # 配置错误致命：不吞成 section error、不落到下一承载
            except FuyaoDailyLimitError as exc:
                errors.append(f"{section}: {exc}")
                daily_limited = True  # 立即停本步：不再发后续 fuyao 请求
                limit_error = exc
                break
            except FetchError as exc:
                errors.append(f"{section}: {exc}")
                continue
            records = _records(data)
            if not records:
                errors.append(f"{section}: 空返回")
                continue
            payload[section] = data  # 原样透传（上游键名/字段顺序不动）
            if key == "income":
                latest_income = records[0]  # 官方按 period_end 降序 → 最新一期
        if not daily_limited:
            report = _report_param(latest_income)
            if report is None:
                errors.append(
                    f"{THS_INDICATORS_SECTION}: 无法确定报告期（同期利润表无记录），"
                    "不猜 report、不发指标请求"
                )
            else:
                try:
                    data = self._get_data(
                        api_key,
                        FUYAO_INDICATORS_PATH,
                        {"thscode": thscode, "report": report},
                        context=f"indicators report={report}",
                    )
                except FuyaoConfigError:
                    raise
                except (FuyaoDailyLimitError, FetchError) as exc:
                    errors.append(f"{THS_INDICATORS_SECTION}: {exc}")
                else:
                    if not isinstance(data, dict):
                        errors.append(f"{THS_INDICATORS_SECTION}: 空返回")
                    else:
                        unmapped: list[str] = []
                        section = _strip_unmapped(data, unmapped)
                        section["unmapped_index_ids"] = sorted(set(unmapped))
                        payload[THS_INDICATORS_SECTION] = section
        if payload:  # 有任一财务 section 才补估值段（不为「只有估值」开绿灯）
            try:
                ak = import_akshare()
            except FetchError as exc:
                errors.append(f"valuation: {exc}")
            else:
                valuation, valuation_errors = _fetch_baidu_valuation(ak, stock_code)
                if valuation:
                    payload["valuation"] = valuation
                errors.extend(f"valuation: {e}" for e in valuation_errors)
        if not payload:
            if limit_error is not None:
                # 保留 `no_retry`：链不再打第二遍同一源，直接转下一个承载
                raise FuyaoDailyLimitError(
                    f"fuyao 基本面无数据（{stock_code}）: {'; '.join(errors)}"
                ) from limit_error
            raise FetchError(
                f"fuyao 基本面无数据（{stock_code}）: {'; '.join(errors) or '空返回'}"
            )
        if errors:
            log.warning("fuyao 基本面部分 section 失败: %s", "; ".join(errors))
            payload["errors"] = errors
        return json_safe(payload)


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


SECTION_SOURCE_NOTES: dict[str, str] = {
    "valuation": (
        "估值历史序列非同花顺承载：fuyao 只有 valuations/snapshot（仅最新、无历史、"
        "无分页、≤100 token/次，issue #312 Q5 不接），valuation section 仍是 akshare "
        "百度股市通近一年日序列（ADR 0011）——与本键同形的是 planned_absent 的"
        "「决策性缺席」披露，但 valuation 是在场 section、只是不由主源承载"
    ),
}


def default_fundamentals_adapters() -> list[FundamentalsAdapter]:
    """基本面透传 fallback 链：fuyao → akshare → baostock（issue #115/#312）。

    fuyao（Spec #300 D3 拍板，链首位）是同花顺官方财务承载：三报表 + 指标透传
    （新 section 名共存）并补百度估值段；akshare（新浪财务摘要 financial_abstract
    + 百度股市通 valuation）与 baostock（最近季度 profit/growth）**保留作显式
    fallback**，不删代码。base_info 随东财链路退役（planned_absent，见
    deprecations，#113 第四态机制接管）。
    """
    return [
        FuyaoFundamentalsAdapter(),
        AkshareFundamentalsAdapter(),
        BaostockFundamentalsAdapter(),
    ]

def fetch_fundamentals_with_fallback(
    adapters: Sequence[FundamentalsAdapter],
    stock_code: str,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> dict:
    """基本面透传（issue #6），成功返回 {data, source, attempted_sources}。

    data 为适配器返回的 {section: 原始记录} 透传 payload；无数据的源由适配器
    自行抛 FetchError（空 payload 不落到这里），全失败抛 AllSourcesFailed。
    fuyao 配置错误（缺 Key / 上游 `2003`）是**致命**的（`fatal=`）：不重试、
    不落到下一个承载，直接上抛给 `get_fundamentals` 定性（issue #312）。
    """
    r = with_retry_fallback(
        adapters,
        lambda a: a.fetch_fundamentals(stock_code),
        max_retries,
        fatal=lambda e: isinstance(e, FuyaoConfigError),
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

    `section_notes` 是同一套「{section: 中文说明}」披露语言的在场版（issue #312）：
    `valuation` 在场、但估值历史序列不是同花顺承载（百度日序列不变），
    `planned_absent` 则仍是决策性缺席——两者互不替代。
    """
    tool = "get_fundamentals"
    params = {"stock_code": stock_code}
    if adapters is None:
        adapters = default_fundamentals_adapters()
    try:
        result = fetch_fundamentals_with_fallback(adapters, stock_code)
    except BaostockError as exc:
        return baostock_error(tool, params, exc)
    except FuyaoConfigError as exc:
        # fuyao 配置错误（缺 Key / 上游 2003）：不重试、不落到下一个承载、
        # 不静默回退成「无数据」（issue #312）。
        return _error(
            tool,
            params,
            str(exc),
            error_kind="config_error",
            planned_absent=dict(PLANNED_ABSENT_SECTIONS),
            section_notes=dict(SECTION_SOURCE_NOTES),
        )
    except AllSourcesFailed as e:
        return _error(
            tool,
            params,
            "全部数据源失败（各源错误见 attempted_sources）",
            attempted_sources=e.attempted,
            planned_absent=dict(PLANNED_ABSENT_SECTIONS),
            section_notes=dict(SECTION_SOURCE_NOTES),
        )
    return {
        "status": "ok",
        "tool": tool,
        "params": params,
        "source": result["source"],
        "data": result["data"],
        "attempted_sources": result["attempted_sources"],
        "planned_absent": dict(PLANNED_ABSENT_SECTIONS),
        "section_notes": dict(SECTION_SOURCE_NOTES),
    }


__all__ = [
    "FundamentalsAdapter",
    "FuyaoFundamentalsAdapter",
    "AkshareFundamentalsAdapter",
    "BaostockFundamentalsAdapter",
    "FUYAO_INDICATOR_IDS",
    "THS_INDICATORS_SECTION",
    "THS_STATEMENT_SECTIONS",
    "SECTION_SOURCE_NOTES",
    "default_fundamentals_adapters",
    "fetch_fundamentals_with_fallback",
    "get_fundamentals",
]
