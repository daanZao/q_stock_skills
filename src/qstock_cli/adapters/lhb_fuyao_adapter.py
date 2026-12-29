"""龙虎榜 `lhb` section 组合适配器（issue #313，D4，ADR 0027）。

D4 把 `lhb_basic` 的主源换成同花顺官方 fuyao REST（`dragon-tiger-list`），
交易所官方适配器**职责收窄**为三件：① 一年窗口外的历史 ② `lhb_stock_detail`
席位明细（fuyao 只有席位索引 + 机构聚合，**无逐席金额**）③ 可选校验。
本模块就是这条组合：**按目标交易日做两道闸门的分流判定**——① `trade_date >=
LHB_FUYAO_SWITCH_DATE`（口径切换日护栏：切换日之前的存量行是交易所官方口径的真实
历史，**不回填、不覆盖**）② 在 fuyao 一年 `date` 窗口内（窗口是相对查询基准日的一年
滚动边界，见 `fuyao_adapter.lhb_window_start`）；两道都过 → basic 取 fuyao、席位
明细取交易所官方，任一不满足 → 整日整体交回交易所官方（不降级、不伪造）。

口径变更（ADR 0027）：
- `buy/sell/net` 由「交易所席位自算（买前五/卖前五，`total = buy + sell`）」变为
  「同花顺聚合口径」；**切换日 = 上线日**（`LHB_FUYAO_SWITCH_DATE`，定义在
  `fuyao_adapter`，本模块再导出）。
- 存量行是交易所官方口径的**真实历史**：不回填、不覆盖、不重采（Q2/Q5）。
- `lhb_basic.total_amount` 在 fuyao 承载下置 **NULL**（上游无对应字段，`amount`
  语义是成交额且实测未返回）；`lhb_reason` 无 fuyao 来源 → 引用**同日交易所官方
  披露的上榜原因**（不用 `limit_reason` 冒充），无官方披露的行（fuyao 独有的科创板
  `688xxx`/可转债）置空串。业务键 `(trade_date, stock_code, lhb_reason)` 与
  「同股多原因多行」语义保持不变。
- 只落 `range_days == 1`；3 日/10 日区间行不落 `lhb_basic` ⇒ 官方**区间类**上榜
  原因的席位明细也没有父记录（FK 挂 basic 业务键），同轮丢弃并在台账披露。
- `lhb_basic`/`lhb_stock_detail` **没有 `source` 列**（ADR 0026 §5.5 既定限制）→
  当日实际承载源只能靠 `collection_log.detail` 归因，本模块把承载源与披露计数写进
  返回的 `data`（`lhb_source`/`lhb_basic_source`/`lhb_detail_source`/`lhb_disclosure`），
  由 `tools_board` 落台账；**不得从单条台账反推整表来源**。
"""

import logging

from qstock_core.domain.errors import FetchError
from qstock_core.utils.dates import add_days, today_str

from .fuyao_adapter import (
    LHB_FUYAO_SWITCH_DATE,  # 唯一来源在 fuyao_adapter；本模块原样再导出（既有引用点不变）
    FuyaoAdapter,
    lhb_fuyao_carried,
)
from .lhb_exchange_adapter import ExchangeLhbAdapter

log = logging.getLogger(__name__)

# 口径切换日（ADR 0027 §2「切换日 = 上线日」）**唯一定义在 `fuyao_adapter`**，本模块
# import 后原样再导出（既有引用点 `tools_board` 与本模块测试不变）。它不只是披露数字，
# 还是 `lhb_fuyao_carried` 里的**分流护栏**：切换日之前（即使仍在一年窗口内）的日期
# 一律走交易所官方，存量行不被回填覆盖。`lhb_stock_statistic` 的 60 日历日重算窗口
# 跨越此日的快照是「前段交易所官方式 + 后段同花顺式」的混合口径窗口，必须披露
# （不得据此改统计公式）。

# 「区间累计类」上榜原因的文本标记（既有启发式，先例见 `lhb_ths_adapter` 的
# day_amount 判定与 `tools_lhb._compare_one`）。区间榜（连续三日/异常期间）与
# 单日榜是**两种事实**：本票只落单日榜 basic，区间榜行与其席位明细同轮丢弃。
# 上游若新增别的原因文本，需同步本表（待验证——#303 样本 3 天覆盖 15/14/33 只
# 区间股，未覆盖全新文案）。
_RANGE_REASON_MARKERS = ("连续三个交易日", "连续3个交易日", "异常期间", "累计")


def is_range_reason(reason: str | None) -> bool:
    """上榜原因是否属「区间累计类」（非当日单日榜）。"""
    text = reason or ""
    return any(marker in text for marker in _RANGE_REASON_MARKERS)


def statistic_window_spans_switch(trade_date: str, window_days: int) -> bool:
    """`lhb_stock_statistic` 的 `[交易日-window_days, 交易日]` 窗口是否跨切换日。

    跨则统计快照是混合口径（前段交易所官方、后段同花顺），响应与台账都要披露。
    """
    window_start = add_days(trade_date, -window_days)
    return window_start < LHB_FUYAO_SWITCH_DATE <= trade_date


class FuyaoLhbAdapter:
    """lhb 组合适配器（`LhbAdapter` 协议）：切换日起且在一年窗口内 fuyao basic + 官方席位明细。

    - `fuyao`：`FuyaoAdapter`（`fetch_lhb` 走 `dragon-tiger-list`）。
    - `exchange`：交易所官方适配器；**切换日之前或一年窗口外**整日委托给它（保留历史链的
      `szse_primary=ths` 主采与 `include_yyb` 配置）。
    - `detail_exchange`：窗口内的席位明细与**上榜原因披露**承载方（交易所官方，**不带
      网页主采**，默认 `exchange`）。历史链把它设为纯官方实例，窗口内不产生同花顺网页
      请求。它整轮失败时当日**不出行**（ADR 0027 §1/§4：`lhb_reason` 必须来自同日交易所
      官方披露，不能拿空串凑行）。
    - `today`：查询基准日（yyyymmdd）取值器，缺省本地当日；测试注入固定值。
    """

    name = "fuyao"

    def __init__(
        self,
        fuyao=None,
        exchange=None,
        *,
        detail_exchange=None,
        today=None,
    ) -> None:
        self._fuyao = fuyao if fuyao is not None else FuyaoAdapter()
        self._exchange = exchange if exchange is not None else ExchangeLhbAdapter()
        self._detail_exchange = (
            detail_exchange if detail_exchange is not None else self._exchange
        )
        self._today = today

    # ------------------------------------------------------------ 入口

    def _reference(self) -> str:
        """查询基准日（yyyymmdd）：一年窗口的判定基准。"""
        return self._today() if self._today is not None else today_str()

    def carries_fuyao_lhb(self, trade_date: str) -> bool:
        """该交易日的 `lhb_basic` 是否由 fuyao 承载（工具层据此判是否叠同源重试）。

        判据与 `fetch_lhb` 的分流完全同源（`fuyao_adapter.lhb_fuyao_carried`）：切换日
        之前或一年窗口外返回 False（由交易所官方承载，链级重试语义保持）。
        """
        return lhb_fuyao_carried(trade_date, self._reference())

    def fetch_lhb(self, trade_date: str) -> dict:
        if not self.carries_fuyao_lhb(trade_date):
            return self._delegate(trade_date)
        return self._fetch_in_window(trade_date)

    # ------------------------------------------------------------ 切换日前 / 窗口外

    def _delegate(self, trade_date: str) -> dict:
        """切换日之前或一年窗口外：整日交回交易所官方（不请求 fuyao、不降级、不伪造）。"""
        data = dict(self._exchange.fetch_lhb(trade_date))
        data["lhb_basic_source"] = self._exchange.name
        data["lhb_detail_source"] = self._exchange.name
        data["lhb_source"] = self._delegated_source(data)
        data["detail_parent_rows"] = list(data.get("lhb_basic") or [])
        return data

    def _delegated_source(self, data: dict) -> str:
        """窗口外台账 source：与 tools_board 既有的组合口径一致
        （`szse_primary=ths` → `ths+exchange`；`basic_fallback` 追加在后）。"""
        sources = [self._exchange.name]
        szse_primary = data.get("szse_primary")
        if szse_primary and szse_primary.get("source") not in (None, self._exchange.name):
            sources.insert(0, szse_primary["source"])
        basic_fallback = data.get("basic_fallback")
        if basic_fallback and basic_fallback.get("source"):
            sources.append(basic_fallback["source"])
        return "+".join(dict.fromkeys(sources))

    # ------------------------------------------------------------ 窗口内

    def _fetch_in_window(self, trade_date: str) -> dict:
        """切换日起且窗口内：basic ← fuyao（只 range_days=1），席位明细/yyb ← 交易所官方。"""
        fuyao_data = self._fuyao.fetch_lhb(trade_date)
        # fuyao 失败即当日失败：主源不静默换源（`--fallback ths` 才是显式人工开关）。
        fuyao_rows = list(fuyao_data.get("lhb_basic") or [])
        dropped = dict(fuyao_data.get("lhb_range_days_dropped") or {})

        try:
            exchange_data = dict(self._detail_exchange.fetch_lhb(trade_date))
        except Exception as exc:  # noqa: BLE001 - 任何失败都按承载方整体失败处理
            # 交易所官方**整轮失败**（FetchError 或任何意外异常）→ **当日不出行**。
            # ADR 0027 §4：`lhb_reason` 只能引用「同日交易所官方披露的上榜原因」；
            # 拿不到就报错，不把 fuyao 行写成空原因——`tools_board` 走 `upsert_lhb_day`
            # （非整日替换），后续成功重跑会**追加**带真原因的行，空原因行会留下来并把
            # `lhb_stock_statistic.appear` 虚增（评审 R3）。按 ADR 0027 §1「当日失败、
            # 不落任何行」处理：承载方整轮失败即整日失败，不静默降级成空原因行。
            raise FetchError(
                f"lhb 上榜原因来源（交易所官方披露 {self._detail_exchange.name}）"
                f"整轮失败：{exc}；lhb_reason 只能引用同日交易所官方披露，"
                "当日不出行、不写空原因行（ADR 0027 §1/§4）"
            ) from exc

        official_basic = list(exchange_data.get("lhb_basic") or [])
        official_details = list(exchange_data.get("lhb_stock_detail") or [])
        single_official = [
            row for row in official_basic if not is_range_reason(row.get("lhb_reason"))
        ]
        range_official = [
            row for row in official_basic if is_range_reason(row.get("lhb_reason"))
        ]
        reasons_by_code: dict[str, list[str]] = {}
        for row in single_official:
            reasons = reasons_by_code.setdefault(row["stock_code"], [])
            reason = row.get("lhb_reason") or ""
            if reason not in reasons:
                reasons.append(reason)

        rows: list[dict] = []
        fuyao_only = 0
        for row in fuyao_rows:
            row_reasons = reasons_by_code.get(row["stock_code"])
            if not row_reasons:
                # fuyao 独有（科创板 688xxx / 可转债等）：官方无上榜原因 → 空串
                rows.append(dict(row))
                fuyao_only += 1
                continue
            for reason in row_reasons:
                # 同股当日多原因 → 多行（业务键 (trade_date, stock_code, lhb_reason)
                # 与多原因拆行语义保持；每行金额为同一条 fuyao 聚合金额，与存量
                # 交易所多原因行结构一致）
                rows.append(dict(row, lhb_reason=reason))

        written_keys = {(r["stock_code"], r.get("lhb_reason") or "") for r in rows}
        official_single_keys = {
            (x["stock_code"], x.get("lhb_reason") or "") for x in single_official
        }
        covered = {r["stock_code"] for r in fuyao_rows}
        official_uncovered = sorted(
            {r["stock_code"] for r in single_official} - covered
        )
        details = [
            row for row in official_details
            if (row["stock_code"], row.get("lhb_reason") or "") in written_keys
        ]
        detail_rows_unparented = len(official_details) - len(details)

        data = dict(exchange_data)
        data["lhb_basic"] = rows
        data["lhb_stock_detail"] = details
        data["lhb_yyb_capital"] = list(exchange_data.get("lhb_yyb_capital") or [])
        data["lhb_yyb_most"] = list(exchange_data.get("lhb_yyb_most") or [])
        # 席位明细完整性以「有官方上榜原因的父行」为准：fuyao 独有的科创板/可转债行
        # 本就没有官方席位明细，不计缺口（#303：库内 lhb_basic 整表零 688xxx）
        data["detail_parent_rows"] = [
            r for r in rows
            if (r["stock_code"], r.get("lhb_reason") or "") in official_single_keys
        ]
        data["lhb_basic_source"] = "fuyao"
        data["lhb_detail_source"] = self._detail_exchange.name
        data["lhb_source"] = "+".join(
            dict.fromkeys(["fuyao", self._detail_exchange.name])
        )
        data["lhb_range_days_dropped"] = dropped
        data["lhb_disclosure"] = {
            "switch_date": LHB_FUYAO_SWITCH_DATE,
            "window": "in",
            "basic_source": "fuyao",
            "detail_source": self._detail_exchange.name,
            "fuyao_only_rows": fuyao_only,
            "official_uncovered": official_uncovered,
            "range_reason_rows": len(range_official),
            "detail_rows_unparented": detail_rows_unparented,
        }
        if exchange_data.get("errors"):
            data["errors"] = list(exchange_data["errors"])
        return data
