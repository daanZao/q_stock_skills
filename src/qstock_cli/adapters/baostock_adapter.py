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

from collections.abc import Iterable, Sequence
from decimal import Decimal
from typing import NoReturn

from qstock_core.runtime.baostock_api import BaostockApi
from qstock_core.runtime.baostock_errors import BaostockTimeout, BaostockUpstreamError
from qstock_core.runtime.baostock_lease import BaostockLease, current_lease_context
from ._num import _decimal, _int, _num, _wan
from ..minute60_bars import (
    MINUTE60_BAR_SUFFIXES,
    classify_minute60_bar_times,
)
from qstock_core.domain.codes import is_bse_code, to_baostock_code
from qstock_core.domain.errors import FetchError

_FIELDS = "date,open,high,low,close,preclose,volume,amount,pctChg,tradestatus,turn"
_QFQ_FIELDS = (
    "date,code,open,high,low,close,preclose,volume,amount,adjustflag,"
    "turn,tradestatus,pctChg,isST"
)
_ADJUSTFLAG = {"qfq": "2", "hfq": "1", "none": "3"}

# 60 分钟线与周线字段串（#363，ADR 0030；baostock 官方列集）：
# 60 分钟无 preclose/turn/tradestatus/isST 来源列；周线无 preclose/tradestatus/isST。
_MINUTE60_FIELDS = (
    "date,time,code,open,high,low,close,volume,amount,adjustflag"
)
_WEEKLY_FIELDS = (
    "date,code,open,high,low,close,volume,amount,adjustflag,turn,pctChg"
)


# 股票清单（issue #8）A 股个股前缀：sh.6 沪主板 / sz.0 深主板 / sz.3 创业板；
# sz.2 为深圳 B 股（如 sz.200002），sh.000 与 sz.399 等为指数，均排除（项目只做 A 股）
_STOCK_PREFIXES = ("sh.6", "sz.0", "sz.3")
_SZ_INDEX_PREFIX = "sz.399"


def map_stock_basic_rows(fields: list[str], rows: list[list[str]]) -> list[dict]:
    """query_stock_basic 行 → 股票清单行（stock_code 剥掉 sh./sz. 前缀）。

    只保留 A 股个股前缀且在上市状态的行：status 列 "1" 上市 / "0" 退市，
    该列缺失时保留（不臆断）。
    """
    result = []
    for row in rows:
        r = dict(zip(fields, row))
        code = r.get("code") or ""
        if code.startswith(_SZ_INDEX_PREFIX) or not code.startswith(_STOCK_PREFIXES):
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


def map_minute60_rows(fields: list[str], rows: list[list[str]]) -> list[dict]:
    """baostock 60 分钟线行 → bar dict（#363，spec #354，ADR 0030）。

    - `bar_time` 保存上游 17 位 `time` 原串（bar 收盘时刻 10:30/11:30/14:00/15:00）；
      `trade_date` 取 `time` 前 8 位派生（不取上游 `date` 列）；
    - `volume` 上游已是股原样透传（ADR 0008），`amount` 元 → 万元 ÷10000（ADR 0006）；
    - 停牌日上游存在 0 行或返回 bar（如 4 根全 0 行）双形态（#346 P8、#372 实测）；
      返回的 bar 原样保留、不过滤不臆造；
    - 无来源列 `preclose`/`turnover_rate`/`change_percent`/`tradestatus`/`isST`
      显式置 None（能力降级，不得由近邻值臆造）。
    """
    bars = []
    for row in rows:
        r = dict(zip(fields, row))
        bar_time = str(r.get("time") or "")
        bars.append({
            "stock_code": str(r.get("code") or "").split(".", 1)[-1],
            "trade_date": bar_time[:8],
            "bar_time": bar_time,
            "open": _num(r.get("open")),
            "high": _num(r.get("high")),
            "low": _num(r.get("low")),
            "close": _num(r.get("close")),
            "preclose": None,
            "volume": _int(r.get("volume")),
            "amount": _wan(r.get("amount")),
            "adjustflag": _int(r.get("adjustflag")),
            "turnover_rate": None,
            "change_percent": None,
            "tradestatus": None,
            "isST": None,
        })
    return bars


def map_weekly_rows(fields: list[str], rows: list[list[str]]) -> list[dict]:
    """baostock 周线行 → bar dict（#363，spec #354，ADR 0030）。

    - `trade_date` 取上游周 `date`（#346 非假期周样本为周五且等于该周最后交易日；
      半周/假期周仍待验证）；
    - `volume` 上游已是股原样透传（ADR 0008），`amount` 元 → 万元 ÷10000（ADR 0006）；
    - `turn` → `turnover_rate`、`pctChg` → `change_percent`；停牌周 `turn=0` 行原样保留；
    - 无来源列 `preclose`/`tradestatus`/`isST` 显式置 None（能力降级）。
    """
    bars = []
    for row in rows:
        r = dict(zip(fields, row))
        bars.append({
            "stock_code": str(r.get("code") or "").split(".", 1)[-1],
            "trade_date": str(r.get("date") or "").replace("-", ""),
            "open": _num(r.get("open")),
            "high": _num(r.get("high")),
            "low": _num(r.get("low")),
            "close": _num(r.get("close")),
            "preclose": None,
            "volume": _int(r.get("volume")),
            "amount": _wan(r.get("amount")),
            "adjustflag": _int(r.get("adjustflag")),
            "turnover_rate": _num(r.get("turn")),
            "change_percent": _num(r.get("pctChg")),
            "tradestatus": None,
            "isST": None,
        })
    return bars


# 60 分钟线完整性判据（#363，spec #354 §2.4；#346 P8 + #372 抽样纠偏）：
# 有 bar 的交易日须恰好 4 根、收盘时刻 10:30 / 11:30 / 14:00 / 15:00；bar_time 为
# 上游 17 位原串 (YYYYMMDD + HHMMSSsss)。停牌日上游存在双形态（0 行，或返回 bar
# 如 4 根全 0 行）：有行仍照常校验标准后缀（不按价格/成交量判存在），经日线
# tradestatus=0 确认的 0 行停牌日不计交易日缺口、单列 suspended_absent_days。
# 标准后缀与合法性判据由 `qstock_cli.minute60_bars` 统一提供（coverage 共用）。


def minute60_completeness(
    rows: Sequence[dict],
    *,
    expected_days: Iterable[str] | None = None,
    suspended_days: Iterable[str] | None = None,
) -> dict:
    """60 分钟窗口完整性判据（纯函数）：有 bar 的交易日 4 根标准收盘时刻，不看价格/成交量数值。

    `rows` 为映射行或 DB 读回行（至少含 `trade_date` 与 `bar_time`）。
    `expected_days` 给出窗口内应出现的交易日全集（如
    `trading_days_between(start, end)`）；缺省只用行内出现的交易日，不推断
    交易日历。`suspended_days` 为经日线 `tradestatus=0` 确认的停牌日：
    `expected_days` 中停牌日完全无行不计入 `missing_days`（仍单列
    `suspended_absent_days` 披露）；停牌日有 bar 时照常按 4 个标准收盘时刻
    校验（部分/错误 bar 不豁免）。未给 `suspended_days` 时 `missing_days` 与
    `complete` 行为不变。停牌日有 bars 或 0 行两种形态均有实测依据
    （#346 P8 与 #372，ADR 0030 §2.4）。空行集不构成完整（`complete=False`）。

    返回：
    - `complete`：无任何缺口/异常且行非空；
    - `row_count` / `days`：总行数与逐日行数；
    - `missing_bars`：出现的交易日缺失的标准 bar 后缀
      （`{trade_date: [suffix...]}`）；
    - `missing_days`：`expected_days` 中完全无行且非确认停牌的交易日（升序）；
    - `suspended_absent_days`：`suspended_days` 中完全无行的交易日（升序；
      给了 `expected_days` 时只取落入窗口者，用于披露豁免的停牌缺行）；
    - `unexpected_bars`：非 4 个标准收盘时刻的 `[trade_date, bar_time]`；
    - `duplicate_bars`：重复的 `[trade_date, bar_time]`；
    - `invalid_bar_times`：非 17 位数字或前 8 位与 `trade_date` 不一致的
      `[trade_date, bar_time]`。
    """
    day_bars: dict[str, list[str]] = {}
    for row in rows:
        day = str(row.get("trade_date") or "")
        bar_time = str(row.get("bar_time") or "")
        day_bars.setdefault(day, []).append(bar_time)
    summary = classify_minute60_bar_times(day_bars)
    day_counts = summary["days"]
    present = set(day_counts)
    suspended = set(suspended_days or ())
    if expected_days is not None:
        expected = set(expected_days)
        missing_days = sorted(expected - present - suspended)
        suspended_absent_days = sorted(
            day for day in suspended if day in expected and day not in present
        )
    else:
        missing_days = []
        suspended_absent_days = sorted(
            day for day in suspended if day not in present
        )
    complete = bool(rows) and not (
        summary["missing_bars"]
        or missing_days
        or summary["unexpected_bars"]
        or summary["duplicate_bars"]
        or summary["invalid_bar_times"]
    )
    return {
        "complete": complete,
        "row_count": len(rows),
        "days": day_counts,
        "missing_bars": summary["missing_bars"],
        "missing_days": missing_days,
        "suspended_absent_days": suspended_absent_days,
        "unexpected_bars": summary["unexpected_bars"],
        "duplicate_bars": summary["duplicate_bars"],
        "invalid_bar_times": summary["invalid_bar_times"],
    }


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

    def fetch_qfq_minute60_result(
        self,
        stock_code: str,
        start: str,
        end: str,
        *,
        adjustflag: str = "3",
    ) -> dict:
        """完整单票 60 分钟响应（#363/#451，spec #354，ADR 0030）。

        上游 `frequency="60"`：`adjustflag="3"` = 不复权 raw 事实（`stock_minute60_raw`）；
        `adjustflag="2"` = 上游前复权（#451 与日线同构，写 `stock_minute60_qfq`，
        `value_origin='upstream_qfq'`）。返回 `{fields, raw_rows, rows, pages}` 与
        `fetch_qfq_daily_result` 同形，供回填链 `_adapter_result` 零改造接；`rows` 由
        `map_minute60_rows` 映射（bar_time/time 原串与 trade_date 落列）。
        """
        if is_bse_code(stock_code):
            raise FetchError(
                f"baostock 不支持北交所代码 {stock_code}（4/8/9 开头）",
                kind="unsupported",
            )
        result = self._call_api(
            "fetch_history",
            to_baostock_code(stock_code),
            start,
            end,
            fields=_MINUTE60_FIELDS,
            frequency="60",
            adjustflag=str(adjustflag),
        )
        return {
            "fields": list(result.fields),
            "raw_rows": result.rows,
            "rows": map_minute60_rows(result.fields, result.rows),
            "pages": result.pages,
        }

    def fetch_weekly_result(
        self, stock_code: str, start: str, end: str
    ) -> dict:
        """完整单票周线响应（#363，spec #354，ADR 0030）。

        仅混合隔离票（日线窗口含 `adjustflag=3`）走上游直取，请求 `frequency="w"`、
        `adjustflag="2"`；干净票由 `stock_daily_qfq` 本地聚合派生（不发请求）。
        返回 `{fields, raw_rows, rows, pages}` 与 `fetch_qfq_daily_result` 同形，
        `rows` 由 `map_weekly_rows` 映射（上游周 `date` → `trade_date`）。
        响应若含 `adjustflag=3` 的混合窗口由 校验层整票拒绝（ADR 0030 §2.3）。
        """
        if is_bse_code(stock_code):
            raise FetchError(
                f"baostock 不支持北交所代码 {stock_code}（4/8/9 开头）",
                kind="unsupported",
            )
        result = self._call_api(
            "fetch_history",
            to_baostock_code(stock_code),
            start,
            end,
            fields=_WEEKLY_FIELDS,
            frequency="w",
            adjustflag="2",
        )
        return {
            "fields": list(result.fields),
            "raw_rows": result.rows,
            "rows": map_weekly_rows(result.fields, result.rows),
            "pages": result.pages,
        }

    def fetch_market_snapshot(self) -> dict:
        """baostock 无全市场快照接口，明确拒绝（不伪造）。"""
        raise FetchError("baostock 不支持全市场快照", kind="unsupported")

    def fetch_astock_daily(self, trade_date: str) -> list[dict]:
        """一把抓某日全市场 A 股日线（query_daily_history_k_AStock，次晨批用）。

        单次调用全量返回（上游单页上限 20000 行）；映射见 map_astock_daily_rows。
        """
        result = self._call_api("fetch_astock_daily", trade_date)
        return map_astock_daily_rows(result.fields, result.rows)

    def fetch_qfq_daily_events(self, trade_date: str) -> list[dict]:
        result = self._call_api("fetch_daily_adjust_factor", trade_date)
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
            "fetch_qfq_factor_history", to_baostock_code(stock_code), start, end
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
