"""baostock 适配器（个股日线 fallback 第 3 位，兜底）。

约束（issue #3）：北交所代码（4/8/9 开头）明确拒绝；baostock 无振幅/涨跌额列，
对应字段置 null（不伪造）。日期参数为 yyyy-mm-dd，adjustflag: 1 后复权/2 前复权/3 不复权。
issue #112：`_FIELDS` 补 turn 列恢复换手率（个股与指数接口实测均可用，
百分数口径直接入 turnover_rate）；`fetch_index_daily` 共用 `_FIELDS`，因此
`index_daily.turnover_rate` 同步恢复为 baostock 实测值（此前置 null）。
baostock 无全市场快照接口，fetch_market_snapshot 明确拒绝（issue #4）。
init 轻量初始化（issue #8）：支持股票清单（query_stock_basic 过滤 A 股前缀）
与指数日线（指数不复权，adjustflag=3）。
"""

from decimal import Decimal
from typing import NoReturn

from ..baostock_api import BaostockApi
from ..baostock_errors import BaostockTimeout, BaostockUpstreamError
from ..baostock_lease import BaostockLease, current_lease_context
from ._num import _decimal, _int, _num, _wan
from .base import FetchError, is_bse_code, json_safe

_FIELDS = "date,open,high,low,close,preclose,volume,amount,pctChg,tradestatus,turn"
_QFQ_FIELDS = (
    "date,code,open,high,low,close,preclose,volume,amount,adjustflag,"
    "turn,tradestatus,pctChg,isST"
)
_ADJUSTFLAG = {"qfq": "2", "hfq": "1", "none": "3"}
# #213 多 pending 补偿沿用 2026-10-31/11-04 单会话串行 ≥1.5 秒的实测节奏；
# BaostockApi 对每个协议动作（含翻页）执行，长期 TPS/并发上限仍待验证。
_QFQ_EVENT_MIN_INTERVAL_S = 1.5


def to_baostock_code(stock_code: str) -> str:
    """600519 → sh.600519，000001/300408 → sz.*；不识别的代码明确报错。"""
    if stock_code[:1] == "6":
        return f"sh.{stock_code}"
    if stock_code[:1] in ("0", "2", "3"):
        return f"sz.{stock_code}"
    raise FetchError(f"无法识别的 A 股代码: {stock_code}")


# 股票清单（issue #8）A 股个股前缀：sh.6 沪主板 / sz.0 深主板 / sz.3 创业板；
# sz.2 为深圳 B 股（如 sz.200002），sh.000 等为指数，均排除（项目只做 A 股）
_STOCK_PREFIXES = ("sh.6", "sz.0", "sz.3")


def map_stock_basic_rows(fields: list[str], rows: list[list[str]]) -> list[dict]:
    """query_stock_basic 行 → 股票清单行（stock_code 剥掉 sh./sz. 前缀）。

    只保留 A 股个股前缀且在上市状态的行：status 列 "1" 上市 / "0" 退市，
    该列缺失时保留（不臆断）。
    """
    result = []
    for row in rows:
        r = dict(zip(fields, row))
        code = r.get("code") or ""
        if not code.startswith(_STOCK_PREFIXES):
            continue
        if r.get("status", "1") != "1":
            continue
        result.append(
            {"stock_code": code.split(".", 1)[1], "stock_name": r.get("code_name")}
        )
    return result


def map_baostock_rows(fields: list[str], rows: list[list[str]]) -> list[dict]:
    """baostock 行数据 → bar dict；缺失列（amplitude/turnover 等）置 None。"""
    bars = []
    for row in rows:
        r = dict(zip(fields, row))
        bars.append(
            {
                "trade_date": str(r["date"]).replace("-", ""),
                "open": _num(r.get("open")),
                "high": _num(r.get("high")),
                "low": _num(r.get("low")),
                "close": _num(r.get("close")),
                "preclose": _num(r.get("preclose")),
                "volume": _int(r.get("volume")),
                "amount": _wan(r.get("amount")),
                "amplitude": None,
                "change_percent": _num(r.get("pctChg")),
                "change_amount": None,
                "turnover_rate": _num(r.get("turn")),  # issue #112：turn 列补换手率
                "tradestatus": _int(r.get("tradestatus")),  # 权威停牌状态（issue #80）
            }
        )
    return bars


def map_qfq_rows(fields: list[str], rows: list[list[str]]) -> list[dict]:
    bars = []
    for row in rows:
        r = dict(zip(fields, row))
        amount = _decimal(r.get("amount"))
        bars.append({
            "stock_code": str(r["code"]).split(".", 1)[-1],
            "trade_date": str(r["date"]).replace("-", ""),
            "open": _decimal(r.get("open")),
            "high": _decimal(r.get("high")),
            "low": _decimal(r.get("low")),
            "close": _decimal(r.get("close")),
            "preclose": _decimal(r.get("preclose")),
            "volume": _int(r.get("volume")),
            "amount": amount / Decimal(10000) if amount is not None else None,
            "adjustflag": _int(r.get("adjustflag")),
            "turnover_rate": _num(r.get("turn")),
            "tradestatus": _int(r.get("tradestatus")),
            "change_percent": _num(r.get("pctChg")),
            "isST": _int(r.get("isST")),
        })
    return bars


# adjustflag（次晨批一把抓返回列）→ 库内 adj 词汇；未知/缺失按不复权计
_ADJUSTFLAG_TO_ADJ = {"1": "hfq", "2": "qfq", "3": "none"}


def map_astock_daily_rows(fields: list[str], rows: list[list[str]]) -> list[dict]:
    """query_daily_history_k_AStock 行 → 全市场日线行 dict（次晨批，issue #83）。

    每行带 stock_code（剥 sh./sz. 前缀，过滤非 A 股个股前缀行）与 adj
    （adjustflag 列映射）；turn → turnover_rate，tradestatus 权威停牌状态，
    volume 原生为股透传、amount 元→万元（ADR 0006/0008）；无来源列
    （amplitude/change_amount）置 None 不伪造。
    """
    bars = []
    for row in rows:
        r = dict(zip(fields, row))
        code = r.get("code") or ""
        if not code.startswith(_STOCK_PREFIXES):
            continue
        bars.append(
            {
                "stock_code": code.split(".", 1)[1],
                "trade_date": str(r["date"]).replace("-", ""),
                "open": _num(r.get("open")),
                "high": _num(r.get("high")),
                "low": _num(r.get("low")),
                "close": _num(r.get("close")),
                "preclose": _num(r.get("preclose")),
                "volume": _int(r.get("volume")),
                "amount": _wan(r.get("amount")),
                "amplitude": None,
                "change_percent": _num(r.get("pctChg")),
                "change_amount": None,
                "turnover_rate": _num(r.get("turn")),
                "tradestatus": _int(r.get("tradestatus")),
                "adj": _ADJUSTFLAG_TO_ADJ.get(str(r.get("adjustflag") or ""), "none"),
            }
        )
    return bars


def map_adjust_factor_rows(fields: list[str], rows: list[list[str]]) -> list[dict]:
    """逐日因子响应 → 累计 B；第五列 adjustFacto 不参与业务派生（issue #160）。"""
    events = []
    for row in rows:
        r = dict(zip(fields, row))
        code = r.get("code") or ""
        if not code.startswith(_STOCK_PREFIXES):
            continue
        events.append({
            "stock_code": code.split(".", 1)[1],
            "ex_date": str(r["dividOperateDate"]).replace("-", ""),
            "factor_cum": _num(r.get("backAdjustFactor")),
        })
    return events


def map_qfq_daily_event_rows(fields: list[str], rows: list[list[str]]) -> list[dict]:
    """qfq 全日事件只保留代码与除权日，不解析任何因子值。"""
    events = []
    for row in rows:
        r = dict(zip(fields, row))
        code = r.get("code") or ""
        if code.startswith(_STOCK_PREFIXES):
            events.append({
                "stock_code": code.split(".", 1)[1],
                "ex_date": str(r["dividOperateDate"]).replace("-", ""),
            })
    return events


def map_qfq_factor_rows(fields: list[str], rows: list[list[str]]) -> list[dict]:
    """单票 qfq 因子历史只映射 fore；back/adjustFacto(r) 不读取。"""
    events = []
    for row in rows:
        r = dict(zip(fields, row))
        code = r.get("code") or ""
        if code.startswith(_STOCK_PREFIXES):
            events.append({
                "stock_code": code.split(".", 1)[1],
                "ex_date": str(r["dividOperateDate"]).replace("-", ""),
                "foreAdjustFactor": _decimal(r.get("foreAdjustFactor")),
            })
    return events


class BaostockAdapter:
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

    def fetch_daily(
        self, stock_code: str, start: str, end: str, adj: str = "qfq"
    ) -> list[dict]:
        if is_bse_code(stock_code):
            raise FetchError(
                f"baostock 不支持北交所代码 {stock_code}（4/8/9 开头）",
                kind="unsupported",
            )
        bs_code = to_baostock_code(stock_code)

        result = self._call_api(
            "fetch_daily",
            bs_code,
            start,
            end,
            fields=_FIELDS,
            adjustflag=_ADJUSTFLAG.get(adj, "2"),
        )
        return map_baostock_rows(result.fields, result.rows)

    def fetch_qfq_daily_result(
        self, stock_code: str, start: str, end: str
    ) -> dict:
        """完整单票 qfq 响应：原始 fields/rows、映射行与页数（#211 暂存/完整性证明）。"""
        if is_bse_code(stock_code):
            raise FetchError(
                f"baostock 不支持北交所代码 {stock_code}（4/8/9 开头）",
                kind="unsupported",
            )
        result = self._call_api(
            "fetch_daily",
            to_baostock_code(stock_code),
            start,
            end,
            fields=_QFQ_FIELDS,
            adjustflag="2",
        )
        return {
            "fields": list(result.fields),
            "raw_rows": result.rows,
            "rows": map_qfq_rows(result.fields, result.rows),
            "pages": result.pages,
        }

    def fetch_qfq_daily(self, stock_code: str, start: str, end: str) -> list[dict]:
        return self.fetch_qfq_daily_result(stock_code, start, end)["rows"]

    def fetch_market_snapshot(self) -> dict:
        """baostock 无全市场快照接口，明确拒绝（不伪造）。"""
        raise FetchError("baostock 不支持全市场快照", kind="unsupported")

    def fetch_astock_daily(self, trade_date: str) -> list[dict]:
        """一把抓某日全市场 A 股日线（query_daily_history_k_AStock，次晨批用）。

        单次调用全量返回（上游单页上限 20000 行）；映射见 map_astock_daily_rows。
        """
        result = self._call_api("fetch_astock_daily", trade_date)
        return map_astock_daily_rows(result.fields, result.rows)

    def fetch_daily_adjust_factor(self, trade_date: str) -> list[dict]:
        """逐日全市场事件；B 只取 backAdjustFactor（issue #160）。

        请求节奏、60s 超时、`10001001` 重登一次与瞬时错误一次退避均由
        `BaostockApi` 统一承载（ADR 0019）；长期 TPS/并发上限仍待验证。
        """
        result = self._call_api("fetch_daily_adjust_factor", trade_date)
        return map_adjust_factor_rows(result.fields, result.rows)

    def fetch_qfq_daily_events(self, trade_date: str) -> list[dict]:
        result = self._call_api(
            "fetch_daily_adjust_factor", trade_date,
            min_interval_s=_QFQ_EVENT_MIN_INTERVAL_S,
        )
        return map_qfq_daily_event_rows(result.fields, result.rows)

    def fetch_qfq_factor_history(
        self, stock_code: str, start: str, end: str
    ) -> list[dict]:
        if is_bse_code(stock_code):
            raise FetchError(
                f"baostock 不支持北交所代码 {stock_code}（4/8/9 开头）",
                kind="unsupported",
            )
        result = self._call_api(
            "fetch_qfq_factor_history", to_baostock_code(stock_code), start, end,
            min_interval_s=_QFQ_EVENT_MIN_INTERVAL_S,
        )
        return map_qfq_factor_rows(result.fields, result.rows)

    # ---------------------------------------------------------------- init 轻量初始化（issue #8）

    def fetch_stock_list(self) -> list[dict]:
        """股票清单：query_stock_basic 过滤 A 股个股前缀与退市股（映射见 map_stock_basic_rows）。"""
        result = self._call_api("fetch_stock_list")
        return map_stock_basic_rows(result.fields, result.rows)

    def fetch_index_daily(self, index_code: str, start: str, end: str) -> list[dict]:
        """指数日线：399xxx → sz.399xxx，其余 sh.{code}；指数不复权（adjustflag=3）。"""
        bs_code = f"sz.{index_code}" if index_code.startswith("399") else f"sh.{index_code}"
        result = self._call_api(
            "fetch_index_daily", bs_code, start, end, fields=_FIELDS
        )
        return map_baostock_rows(result.fields, result.rows)

    # ---------------------------------------------------------------- 基本面透传（issue #6）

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

    def _unsupported_board(self, section: str) -> NoReturn:
        """baostock 无盘面快照接口（issue #5），明确拒绝（不伪造）。"""
        raise FetchError(f"baostock 不支持盘面 section: {section}", kind="unsupported")

    def fetch_indices(self, trade_date: str) -> list[dict]:
        self._unsupported_board("indices")

    def fetch_index_spot(self, index_code: str) -> list[dict]:
        self._unsupported_board("index_spot")

    def fetch_boards(self, trade_date: str) -> list[dict]:
        self._unsupported_board("boards")

    def fetch_zt_pool(self, trade_date: str) -> list[dict]:
        self._unsupported_board("zt_pool")

    def fetch_strong_stocks(self, trade_date: str) -> list[dict]:
        self._unsupported_board("strong_stocks")

    def fetch_lhb(self, trade_date: str) -> dict:
        self._unsupported_board("lhb")
