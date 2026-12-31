"""数据源适配层接缝：协议 + 错误类型 + 代码工具。

真实适配器（tencent/sina/akshare/baostock 及 lhb/ths/sw 专用适配器）与测试
注入的 fake 都实现同一协议：
    name: str
    fetch_daily(stock_code, start, end, adj) -> list[bar]
bar 为 dict，键见 BAR_FIELDS；trade_date 为 yyyymmdd 字符串，数值缺失为 None。
失败一律抛 FetchError；返回空列表表示该区间无数据（停牌/非交易日），不是错误。

全市场快照（issue #4）走另一协议：fetch_market_snapshot() 一次调用返回
{"trade_date": str | None, "rows": [snapshot]}；trade_date 为 None 表示 API 未报告，
由工具层回退到传入日期/当天。snapshot 键见 SNAPSHOT_FIELDS。

init 轻量初始化（issue #8）新增两协议：fetch_stock_list() 返回股票清单行
（键见 STOCK_LIST_FIELDS）；fetch_index_daily(index_code, start, end) 返回
指数日线 bar（键同 BAR_FIELDS，无复权概念）。
"""

from typing import Protocol


class DailyAdapter(Protocol):
    name: str

    def fetch_daily(
        self, stock_code: str, start: str, end: str, adj: str = "qfq"
    ) -> list[dict]: ...


class QfqDailyAdapter(Protocol):
    """完整单票 qfq 响应；价格用 Decimal 字符串精度，amount 已转为万元。"""

    name: str

    def fetch_qfq_daily(self, stock_code: str, start: str, end: str) -> list[dict]: ...

    def fetch_qfq_daily_result(
        self, stock_code: str, start: str, end: str
    ) -> dict:
        """原始 fields/rows、映射行与页数；#211 暂存、分页终止证明和工件使用。"""
        ...


class QfqEventAdapter(Protocol):
    """qfq 日常事件检测与单票 fore 历史；不读取 back/adjustFacto(r)。"""

    name: str

    def fetch_qfq_daily_events(self, trade_date: str) -> list[dict]: ...

    def fetch_qfq_factor_history(
        self, stock_code: str, start: str, end: str
    ) -> list[dict]: ...


class MinuteWeeklyAdapter(Protocol):
    """60 分钟/周线逐票完整响应协议（#363，spec #354，ADR 0030）。

    两个方法都返回与 `QfqDailyAdapter.fetch_qfq_daily_result` 同形的
    `{fields, raw_rows, rows, pages}`：`rows` 为映射行（60 分钟为不复权 raw
    事实，`adjustflag=3`；周线为混合隔离票上游直取，`adjustflag=2`），
    `raw_rows` 保真供暂存、响应哈希与完整性证明使用。

    独立窄协议：不扩既有 `QfqDailyAdapter`，既有 fake 适配器无需实现新方法。
    """

    name: str

    def fetch_qfq_minute60_result(
        self, stock_code: str, start: str, end: str, *, adjustflag: str = "3"
    ) -> dict: ...

    def fetch_weekly_result(
        self, stock_code: str, start: str, end: str
    ) -> dict: ...


class SnapshotAdapter(Protocol):
    name: str

    def fetch_market_snapshot(self) -> dict:
        """单次全市场快照 → {"trade_date": str | None, "rows": [snapshot dict]}。"""
        ...


class IndexSpotAdapter(Protocol):
    name: str

    def fetch_indices(self, trade_date: str) -> list[dict]: ...
    def fetch_index_spot(self, index_code: str) -> list[dict]: ...


class LhbAdapter(Protocol):
    name: str

    def fetch_lhb(self, trade_date: str) -> dict: ...


class BoardAdapter(Protocol):
    """盘面快照（issue #5）协议：按 section 抓取，trade_date 为 yyyymmdd。

    前四个方法返回行 dict 列表（键见 *_FIELDS）；fetch_lhb 返回
    {"lhb_basic": [...], "lhb_stock_statistic": [...], "lhb_yyb_capital": [...],
     "lhb_yyb_most": [...]}；子项部分失败时额外带 "errors" 键（原因列表），
    工具层据此报告 partial_error。盘中/非交易日 lhb_basic 为空列表是正常语义
    （盘后发布），适配器应将其归一化为空列表而非抛错；不支持某 section 的源
    抛 FetchError。

    fetch_index_spot（issue #49 白名单定点补漏）：按单 code 取指数行情，返回
    0 或 1 行（键同 fetch_indices）；空列表表示源口径不含该指数（非错误，
    工具层转下一源），抓取失败抛 FetchError。
    """

    name: str

    def fetch_indices(self, trade_date: str) -> list[dict]: ...
    def fetch_index_spot(self, index_code: str) -> list[dict]: ...
    def fetch_boards(self, trade_date: str) -> list[dict]: ...
    def fetch_zt_pool(self, trade_date: str) -> list[dict]: ...
    def fetch_strong_stocks(self, trade_date: str) -> list[dict]: ...
    def fetch_lhb(self, trade_date: str) -> dict: ...


class ListAdapter(Protocol):
    """股票清单（issue #8）协议：单次全市场代码/名称抓取。"""

    name: str

    def fetch_stock_list(self) -> list[dict]:
        """→ [{stock_code, stock_name}]（键见 STOCK_LIST_FIELDS）；失败抛 FetchError。"""
        ...


class IndexDailyAdapter(Protocol):
    """指数日线（issue #8）协议：bar 键同 BAR_FIELDS，trade_date 为 yyyymmdd。

    指数无复权概念，接口不带 adj 参数；返回空列表表示该区间无数据，不是错误。
    """

    name: str

    def fetch_index_daily(
        self, index_code: str, start: str, end: str
    ) -> list[dict]: ...


class IndexMinute60Adapter(Protocol):
    """指数 60 分钟线（Spec #431 T11，ADR 0039）协议。

    返回行键：trade_date（yyyymmdd）、bar_time（规范 17 位）、open/high/low/close、
    volume（股）、amount（万元；Tencent 为 None）。区间无数据返回 []，不是错误；
    上游/解析失败抛 FetchError。适配器不写库、不静默换源。
    """

    name: str

    def fetch_index_minute60(
        self, index_code: str, start: str, end: str
    ) -> list[dict]: ...


class AStockDailyAdapter(Protocol):
    """全市场单日 A 股日线一把抓（issue #83 次晨批）协议：trade_date 为 yyyymmdd。

    单次调用返回当日全市场日线行（映射见 map_astock_daily_rows），adj='none'
    不复权口径；当日无数据返回 []。单源接口，不走 fallback 链。
    """

    name: str

    def fetch_astock_daily(self, trade_date: str) -> list[dict]: ...


class SwBoardsAdapter(Protocol):
    """申万官网板块能力（issue #118，spec #111）协议。

    SwSResearchAdapter 实现：boards 行业段主承载（fetch_boards 见
    BoardAdapter 协议）+ 调度 CLI 申万专属能力。申万单源无 fallback 链，
    失败一律抛 FetchError；行结构见 _sw_board 映射（落库单位万元/股，
    ADR 0006/0008）。

    fetch_sw_board_list：申万双级板块清单（board_code/board_name/level），
    回补与对拍的目标集。
    fetch_sw_board_history：trend 指数全历史（1999 起，T+1）按 board
    （board_code/board_name/level 的 dict）+ yyyymmdd 闭区间取数，行自带
    trade_date；空区间返回 []（非错误）。
    fetch_sw_board_analysis：每日分析报表（T+1）双级一把抓，yymmdd 闭区间，
    行键见 sw_board_valuation 表（换手率/PE/PB/流通市值/股息率）。
    fetch_sw_class_file：成分分类 xls 直链下载（成分字典在线刷新源）。
    """

    name: str

    def fetch_sw_board_list(self) -> list[dict]: ...

    def fetch_sw_board_history(
        self, board: dict, start: str, end: str
    ) -> list[dict]: ...

    def fetch_sw_board_analysis(
        self, start: str, end: str, **kwargs
    ) -> list[dict]: ...

    def fetch_sw_class_file(self, url: str) -> bytes: ...


class DataAdapter(
    DailyAdapter,
    SnapshotAdapter,
    BoardAdapter,
    ListAdapter,
    IndexDailyAdapter,
    Protocol,
):
    """同时支持日线、全市场快照、盘面快照、股票清单与指数日线的适配器
    （fallback 链元素类型；板块历史回补协议随东财 push2his 回补退役，
    issue #121，已从本复合协议摘除）。

    基本面透传不在本复合协议内：它归共享核心（`qstock_core.runtime.fundamentals`），
    CLI 适配器不再承载 #242。
    """
