"""交易所官方龙虎榜适配器（issue #114，spec #111）：沪深北三所一手披露。

主源组合（#97/#107 调研实测）：
- 深交所 ShowReport JSON（零鉴权；汇总翻页 + 个股席位明细）
- 上交所 showTradePublicFile.do 定宽文本（自写解析器，需 Referer）
- 北交所 bseinfo.net JSONP（curl_cffi TLS 指纹；**不走 bse.cn** 的 JS 挑战）

lhb_basic 金额口径：buy/sell/net 由席位明细自算（买前五合计/卖前五合计/差，
东财同口径），total_amount = buy + sell（与存量行口径一致）；全日成交金额
（万元）随行携带 day_amount 元数据键供对拍使用（repository 落库忽略非列键）。
close_price/change_percent 官方汇总不提供（偏离值≠涨跌幅，不伪造置 null；
可与 stock_daily_qfq join 补齐）；换手率仅在披露原因为"换手率达到X%"时从文本提取。
lhb_stock_statistic 不在本适配器承载（issue #114 code-review 修正，spec 冲突
修正）：由库内 lhb_basic 近 60 日历日窗口滚动自算（repository.
recompute_lhb_statistic，库内 basic 派生），新浪 ggtj 回归 `lhb --check`
对拍校验位。lhb_yyb_*：akshare 同花顺接口（非东财，#97 勘误幸存）——子项
委托原 akshare 适配器映射，保持表契约。

子项容错：单所/单个子项失败记入 errors（工具层报 partial_error），拿到什么落
什么；basic/yyb 全空且全部失败才抛 FetchError 触发链上回退
（default_lhb_adapters 交易所官方单源，issue #121 摘除东财 legacy 兜底；
新浪互补校验走 `qstock-scheduler lhb --check` 对拍，不落库）。
盘中/非交易日三所全空是正常语义（rows 0 + empty_kind，非失败）。
"""

import logging
import re
import time

from . import _lhb_bse, _lhb_sse, _lhb_szse
from qstock_core.domain.codes import market_of, normalize_stock_code
from ._lhb_yyb import map_lhb_yyb_capital_rows, map_lhb_yyb_most_rows
from qstock_core.domain.errors import FetchError
from qstock_core.runtime.upstream import import_akshare
from qstock_core.utils.dates import dash_date

log = logging.getLogger(__name__)

# 席位明细请求间礼貌间隔（秒）；每日量级 ≈ 1 汇总 + N 明细（几十次请求/日）
DETAIL_PAUSE_S = 0.2

_TURNOVER_RE = re.compile(r"换手率达到\s*([-\d.]+)\s*%")

#  Seat 抓取最小协议：adapters 注入用（测试以 fake 实现，不触网）
SZSE_CATALOG = "1842_xxpl"


def _sum_yuan(seats: list[dict]) -> float | None:
    """席位列表（yuan 键）合计 → 万元；全空返回 None（不伪造）。"""
    vals = [s["yuan"] for s in seats if s.get("yuan") is not None]
    if not vals:
        return None
    return sum(vals) / 1e4


def _detail_rows(trade_date, code, reason, buy_seats, sell_seats):
    rows = []
    for seat_type, seats in (("buy", buy_seats), ("sell", sell_seats)):
        for seat in seats:
            directional = seat.get("yuan")
            buy_yuan = seat.get("buy_yuan") if "buy_yuan" in seat else (
                directional if seat_type == "buy" else None
            )
            sell_yuan = seat.get("sell_yuan") if "sell_yuan" in seat else (
                directional if seat_type == "sell" else None
            )
            net_yuan = seat.get("net_yuan")
            rows.append({
                "trade_date": trade_date,
                "stock_code": code,
                "lhb_reason": reason or "",
                "seat_name": seat.get("seat") or "",
                "seat_code": seat.get("seat_code"),
                "seat_type": seat_type,
                "amount": None if directional is None else directional / 1e4,
                "amount_percent": None,
                "buy_count_3m": None,
                "sell_count_3m": None,
                "buy_amount": None if buy_yuan is None else buy_yuan / 1e4,
                "sell_amount": None if sell_yuan is None else sell_yuan / 1e4,
                "net_buy_amount": None if net_yuan is None else net_yuan / 1e4,
            })
    return rows


def _basic_row(trade_date, code, name, reason, buy_seats, sell_seats,
               day_amount=None, seat_day_amount=None, include_details=False):
    """席位明细 → lhb_basic 行（万元口径 + day_amount 对拍元数据键）。"""
    buy = _sum_yuan(buy_seats)
    sell = _sum_yuan(sell_seats)
    net = None if (buy is None and sell is None) else (buy or 0.0) - (sell or 0.0)
    m = _TURNOVER_RE.search(reason or "")
    row = {
        "trade_date": trade_date,
        "stock_code": code,
        "stock_name": name,
        "close_price": None,
        "change_percent": None,
        "turnover_rate": float(m.group(1)) if m else None,
        "lhb_reason": reason or "",
        "net_buy_amount": net,
        "buy_amount": buy,
        "sell_amount": sell,
        "total_amount": None if (buy is None and sell is None) else (buy or 0.0) + (sell or 0.0),
        # 对拍元数据（非落库列）：上游给出的全日成交金额（万元）
        "day_amount": day_amount if day_amount is not None else seat_day_amount,
    }
    if include_details:
        row["_detail_rows"] = _detail_rows(
            trade_date, code, reason, buy_seats, sell_seats
        )
    return row


def _market_or_none(stock_code: str) -> str | None:
    try:
        return market_of(stock_code)
    except FetchError as exc:
        if exc.kind == "unsupported":
            return None
        raise


class ExchangeLhbAdapter:
    """沪深北交易所官方龙虎榜适配器（BoardAdapter.fetch_lhb 契约）。

    返回 lhb_basic + 沪深 lhb_stock_detail + 两个 yyb 子表（`include_yyb=False`
    时跳过两个 yyb 子表，见 `default_lhb_history_adapters`）；
    lhb_stock_statistic 由库内自算，不在本适配器抓取范围。
    """

    name = "exchange"

    def __init__(
        self, *, pause_s: float = DETAIL_PAUSE_S, clock=time.sleep, szse_primary=None,
        include_yyb: bool = True,
    ):
        self._pause = pause_s
        self._clock = clock
        self._szse_primary = szse_primary
        # yyb 两表只有当前快照语义、上游无日期参数，历史回溯与统计前置 staging
        # 不写它们（docs/lhb-source-cli.md「链序」）；历史链置 False，既不做无效
        # 上游请求，也不让 yyb 瞬时失败把 staging/历史日判成 partial_error（#266）。
        self._include_yyb = include_yyb

    # ---------------------------------------------------------------- 入口

    def fetch_lhb(self, trade_date: str) -> dict:
        """basic、沪深详情与 yyb 抓取；basic 子项失败入 errors，详情失败入
        detail_errors；拿到什么落什么，basic/yyb 全空且全败才抛 FetchError。"""
        result: dict = {}
        errors: list[str] = []
        try:
            (
                result["lhb_basic"], basic_errs, source_meta,
                result["lhb_stock_detail"],
            ) = self._fetch_basic(trade_date)
            result.update(source_meta)
            errors += basic_errs
        except Exception as e:  # noqa: BLE001 - 单子项失败不拖垮其他
            errors.append(f"lhb_basic: {e}")
            result.update(getattr(e, "source_meta", {}))
            result["lhb_basic"] = []
            result["lhb_stock_detail"] = []
        result["lhb_yyb_capital"] = []
        result["lhb_yyb_most"] = []
        yyb_items = [
            ("lhb_yyb_capital", self._fetch_yyb_capital),
            ("lhb_yyb_most", self._fetch_yyb_most),
        ] if self._include_yyb else []
        for table, fn in yyb_items:
            try:
                result[table] = fn(trade_date)
            except Exception as e:  # noqa: BLE001 - 单子项失败不拖垮其他
                errors.append(f"{table}: {e}")
                result[table] = []
        if errors and not any(
            result.get(table)
            for table in ("lhb_basic", "lhb_yyb_capital", "lhb_yyb_most")
        ):
            error = FetchError(f"交易所龙虎榜抓取失败: {'; '.join(errors)}")
            error.source_meta = {
                key: result[key]
                for key in ("szse_primary", "ths_basic_rows") if key in result
            }
            raise error
        if errors:
            log.warning("交易所龙虎榜部分子项失败: %s", "; ".join(errors))
            result["errors"] = errors
        return result

    def fetch_yyb(self) -> dict:
        """营业部两榜当前快照（上游无日期参数）：返回两表行与子项错误。

        不受 `include_yyb` 门控：历史链 `fetch_lhb` 不逐日抓 yyb（ADR 0023），
        但回溯运行开始时仍经本方法取**一次**当前快照写入当日交易日（见
        tools_lhb 的回溯快照落库）。子项失败只进 `errors`，不抛异常。
        """
        out: dict = {"lhb_yyb_capital": [], "lhb_yyb_most": [], "errors": []}
        for table, fn in (
            ("lhb_yyb_capital", self._fetch_yyb_capital),
            ("lhb_yyb_most", self._fetch_yyb_most),
        ):
            try:
                out[table] = fn("")
            except Exception as e:  # noqa: BLE001 - 单子项失败不拖垮另一榜
                out["errors"].append(f"{table}: {e}")
        return out

    # ---------------------------------------------------------------- lhb_basic

    def _fetch_basic(
        self, trade_date: str
    ) -> tuple[list[dict], list[str], dict, list[dict]]:
        rows: list[dict] = []
        errors: list[str] = []
        metadata: dict = {}
        szse_rows: list[dict] = []
        primary_details: list[dict] = []
        primary_succeeded = False
        if self._szse_primary is not None:
            requested = self._szse_primary.name
            metadata["szse_primary"] = {
                "requested": requested, "source": self.name, "rows": 0,
            }
            try:
                fetch_primary = getattr(self._szse_primary, "fetch_lhb", None)
                if fetch_primary is not None:
                    primary_data = fetch_primary(trade_date)
                    ths_rows = primary_data["lhb_basic"]
                    primary_details = [
                        row for row in primary_data.get("lhb_stock_detail") or []
                        if _market_or_none(row["stock_code"]) == "sz"
                    ]
                    if primary_data.get("detail_errors"):
                        metadata["detail_errors"] = list(primary_data["detail_errors"])
                else:
                    ths_rows = self._szse_primary.fetch_lhb_basic(trade_date)
                if any(row.get("trade_date") != trade_date for row in ths_rows):
                    raise FetchError("深圳主源返回日期错位")
                szse_rows = [
                    row for row in ths_rows
                    if _market_or_none(row["stock_code"]) in (None, "sz")
                ]
                metadata["szse_primary"].update(
                    source=requested, rows=len(szse_rows)
                )
                metadata["ths_basic_rows"] = ths_rows
                primary_succeeded = True
            except Exception as e:  # noqa: BLE001 - 主源失败后由官方深圳补缺
                metadata["szse_primary"]["error"] = str(e)
        for market, fn in [
            ("szse", self._szse_basic),
            ("sse", self._sse_basic),
            ("bse", self._bse_basic),
        ]:
            if market == "szse" and primary_succeeded:
                rows += szse_rows
                continue
            try:
                market_rows = fn(trade_date)
                rows += market_rows
                if market == "szse" and self._szse_primary is not None:
                    metadata["szse_primary"]["rows"] = len(market_rows)
            except Exception as e:  # noqa: BLE001 - 单所失败不拖垮其他所
                errors.append(f"{market}: {e}")
        if errors and not rows:
            error = FetchError(f"lhb_basic 三所均失败: {'; '.join(errors)}")
            error.source_meta = metadata
            raise error
        if errors:
            log.warning("lhb_basic 部分市场失败: %s", "; ".join(errors))
        details = primary_details + [
            detail
            for row in rows
            for detail in row.pop("_detail_rows", [])
        ]
        return rows, errors, metadata, details

    def _retry_request(self, fn, *args, **kwargs):
        # 性能验证（2026-10-27）：深交所汇总单线程、5 秒间隔请求 3 页均断连；
        # 最小安全间隔、TPS 与并发能力待验证。汇总、个股明细与上交所文件的
        # 3 次尝试及 0.5/1 秒退避均为防御性参数，不代表上游已验证性能指标。
        for attempt in range(3):
            try:
                return fn(*args, **kwargs)
            except FetchError:
                if attempt == 2:
                    raise
                self._clock(0.5 * (2 ** attempt))
        raise AssertionError("unreachable")

    def _szse_summary(self, dash: str, page: int) -> dict:
        return self._retry_request(_lhb_szse.fetch_summary, dash, dash, page=page)

    def _szse_basic(self, trade_date: str) -> list[dict]:
        """深交所：汇总翻页 + 个股席位明细。"""
        dash = dash_date(trade_date)
        first = self._szse_summary(dash, page=1)
        pages = [first]
        for page in range(2, first["pagecount"] + 1):
            self._clock(self._pause)
            pages.append(self._szse_summary(dash, page=page))
        rows = []
        for pg in pages:
            for r in pg["rows"]:
                if not r["zqdm"]:
                    continue
                if r["zbdm"] is None:
                    # 实测个别榜单类型（如 301313）汇总行 bz 链接无 ZBDM 参数：
                    # 跳过该股并告警——单行形状异常不拖垮整个深市（拿到什么落什么）
                    log.warning(
                        "深交所汇总行缺 ZBDM，跳过该股明细（%s %s）", r["zqdm"], dash
                    )
                    continue
                self._clock(self._pause)
                d = self._retry_request(
                    _lhb_szse.fetch_detail, dash, r["zqdm"], r["zbdm"]
                )
                rows.append(
                    _basic_row(
                        d["trade_date"] or trade_date,
                        r["zqdm"],
                        d["stock_name"] or r["zqjc"],
                        r["plyy"],
                        d["buy_seats"],
                        d["sell_seats"],
                        day_amount=d["day_amount"],
                        include_details=True,
                    )
                )
        return rows

    def _sse_basic(self, trade_date: str) -> list[dict]:
        parsed = self._retry_request(
            _lhb_sse.fetch_trade_file, dash_date(trade_date)
        )
        rows = []
        for s in parsed["stocks"]:
            rows.append(
                _basic_row(
                    parsed["trade_date"] or trade_date,
                    s["code"],
                    s["name"],
                    s["reason"],
                    s["buy_seats"],
                    s["sell_seats"],
                    day_amount=s["amount_wan"],
                    include_details=True,
                )
            )
        return rows

    def _bse_basic(self, trade_date: str) -> list[dict]:
        dash = dash_date(trade_date)
        rows_all, _total = _lhb_bse.fetch_list(dash, dash)
        rows = []
        for r in rows_all:
            if r["jyrq"] != trade_date:
                continue  # 防御：窗口内其他交易日行不落当日
            code = normalize_stock_code(r["zqdm"])  # 历史旧码 → 920 新码
            self._clock(self._pause)
            seats = _lhb_bse.fetch_info(r["id"])
            rows.append(
                _basic_row(
                    trade_date,
                    code,
                    r["zqmc"],
                    r["plyy"],
                    seats["buy_seats"],
                    seats["sell_seats"],
                    day_amount=r["day_amount_wan"],
                )
            )
        return rows

    # ---------------------------------------------------------------- lhb_yyb_*（同花顺，委托 akshare 适配器映射）

    def _fetch_yyb_capital(self, trade_date: str) -> list[dict]:
        ak = import_akshare()
        try:
            df = ak.stock_lh_yyb_capital()
        except Exception as e:
            raise FetchError(f"同花顺营业部资金榜抓取失败: {e}") from e
        if df is None or df.empty:
            return []
        return map_lhb_yyb_capital_rows(df.to_dict("records"))

    def _fetch_yyb_most(self, trade_date: str) -> list[dict]:
        ak = import_akshare()
        try:
            df = ak.stock_lh_yyb_most()
        except Exception as e:
            raise FetchError(f"同花顺营业部排行抓取失败: {e}") from e
        if df is None or df.empty:
            return []
        return map_lhb_yyb_most_rows(df.to_dict("records"))
