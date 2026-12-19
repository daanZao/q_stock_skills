"""akshare 适配器（股票清单承载源）。akshare 库懒加载，未安装时抛 FetchError。

承载面（issue #121 定稿，spec #111 剔东财收口）：
- 股票清单：交易所官网源 `stock_info_a_code_name`（清单链 akshare → baostock）。
基本面透传（新浪财务摘要 + 百度股市通估值）已随 #242 归共享核心
`qstock_core.runtime.fundamentals`，不在本适配器。

东财承载面全部退役：本适配器曾覆盖的盘面五 section / 全市场快照 /
指数日线 / 板块历史（spot_em、*_em 系列、push2his）均为东财接口，随
issue #121 从运行时代码摘除——相关方法保留为显式 `unsupported` 拒绝桩，
避免误接线后静默走回东财；个股日线退役桩已随 #234 删除。
"""

from typing import NoReturn

from qstock_core.domain.errors import FetchError
from qstock_core.runtime.upstream import import_akshare


class AkshareAdapter:
    name = "akshare"

    # ---------------------------------------------------------------- 东财退役桩（issue #121）

    _RETIRED = "akshare 东财承载已退役（issue #121，spec #111 剔东财收口）"

    def fetch_market_snapshot(self) -> NoReturn:
        raise FetchError(
            f"{self._RETIRED}：stock_zh_a_spot_em（东财 spot）不调用；"
            "全市场快照链 腾讯批量报价→腾讯rank→新浪直连（issue #116）",
            kind="unsupported",
        )

    def fetch_index_daily(self, index_code: str, start: str, end: str) -> NoReturn:
        raise FetchError(
            f"{self._RETIRED}：index_zh_a_hist（东财 push2his）不调用；"
            "指数日线链 腾讯→baostock（issue #117）",
            kind="unsupported",
        )

    def _retired_board(self, api: str, chain: str, ticket: str) -> NoReturn:
        raise FetchError(
            f"{self._RETIRED}：{api}（东财）不调用；承载链 {chain}（{ticket}）",
            kind="unsupported",
        )

    def fetch_indices(self, trade_date: str) -> NoReturn:
        self._retired_board("stock_zh_index_spot_em", "指数快照链 腾讯→新浪", "issue #117")

    def fetch_index_spot(self, index_code: str) -> NoReturn:
        self._retired_board("stock_zh_index_spot_em", "指数快照链 腾讯→新浪", "issue #117")

    def fetch_boards(self, trade_date: str) -> NoReturn:
        self._retired_board(
            "stock_board_industry/concept_name_em", "boards 行业段申万官网单源", "issue #118"
        )

    def fetch_zt_pool(self, trade_date: str) -> NoReturn:
        self._retired_board(
            "stock_zt_pool_*_em", "zt_pool 同花顺涨停揭秘单源（低频纪律）", "issue #120"
        )

    def fetch_strong_stocks(self, trade_date: str) -> NoReturn:
        self._retired_board("stock_zt_pool_strong_em", "strong_stocks 库内自算", "issue #120")

    def fetch_lhb(self, trade_date: str) -> NoReturn:
        self._retired_board(
            "stock_lhb_detail_em 等东财 lhb 函数", "lhb 交易所官方单源", "issue #114/#121"
        )

    # ---------------------------------------------------------------- 股票清单（issue #8）

    def fetch_stock_list(self) -> list[dict]:
        """股票清单：交易所官网源 stock_info_a_code_name（code/name 两列）。"""
        ak = import_akshare()
        try:
            df = ak.stock_info_a_code_name()
        except Exception as e:
            raise FetchError(f"akshare 股票清单抓取失败: {e}") from e
        if df is None or df.empty:
            raise FetchError("akshare 股票清单返回为空")
        return [
            {"stock_code": str(r["code"]), "stock_name": r.get("name")}
            for r in df.to_dict("records")
        ]
