"""集合竞价个股机会适配器（issue #341，Spec #309 簇 B 续，改判 #309 §1 O4 举例）。

唯一端点：同花顺官方 fuyao
`GET /api/a-share/special-data/auction-stock-opportunities?date=YYYY-MM-DD&page=1&size=<1..20>`。
2026-12-21 探针（**单轮样本，不外推**）：

- 响应 `data = {item[], mode, pagination, timestamp, trade_date}`；`mode` ∈
  {`history`, `real_time`}（当日 `real_time`）；`pagination = {page, size, total,
  has_next}`；`trade_date` 回显请求日（`YYYY-MM-DD`）；`total` 变化（历史 824、当日
  840）→ 只披露、不拿来算页数。
- `item[]` 15 字段逐字：`thscode`/`ticker`/`name`/`warn_type`/`warn_name`/
  `warn_timestamp`/`bid_price`/`bid_change_ratio`/`bid_amount`/`previous_amount`/
  `bid_volume`/`previous_volume`/`explain`/`grade`/`related_block`。
- 口径：上游归类 = **O3**（`warn_type` 枚举文档存在但不全、`warn_name` 是它的中文、
  旁边有客观数值支撑）→ **逐字落库、不二次分类、不翻译标签**（`grade` 是字符串
  `"0"/"2"/"4"`、`explain` 是**数字串**阈值形态而非解读文本、`related_block` 样本
  全 null）。
- 单位（换算只在 `map_auction_opportunity_rows`，ADR 0006/0008，探针 20/20 精确）：
  `bid_price × bid_volume == bid_amount` → `bid_volume`/`previous_volume` 是**股**、
  `bid_amount`/`previous_amount` 是**元 → ÷10000 落万元**；`bid_change_ratio` 是
  **比率**原值（`-0.00303` = −0.303%，不是百分数）；`bid_price` 元；`warn_timestamp`
  毫秒原值（样本 1766366704000 ≈ 09:25:03 CST）。
- 分页：`size` 上限 **20**（官方）→ 单日 840 条 = **约 42 请求/轮**（用户 2026-12-21
  决策：**接受**，不做截断、不改独立子命令；该决策是在日额度/秒限额**未公布**的前提下
  作出的，**不得**把「42 请求/日可行」写成已验证结论）。串行单线程、相邻请求最短间隔
  0.5 秒（内核）、限流/网络各 `(1,2,4)` 秒最多 3 次重试、`daily_limited`/`2003`/其余
  `1xxx`/`2xxx` 立即致命不重试——分派全在 `FuyaoRestClient._request`；翻页中途任何
  一页失败即 **抛错停整轮**（已落库页不撤、已取到的行不落 —— 本轮整批失败，下一轮
  幂等重跑）。
- 不做历史回补（一年 242 日 × 42 页 ≈ 1 万请求，不可行）；不调 `auction-opportunity-dates`
  （242 个交易日的滚动一年窗口，本票不消费）。
"""

import urllib.parse
from typing import Any

from ._num import _int, _num, _wan
from qstock_core.domain.errors import FetchError
from qstock_core.runtime.fuyao import BASE_URL, FuyaoRestClient, resolve_api_key

AUCTION_OPPORTUNITY_PATH = "/api/a-share/special-data/auction-stock-opportunities"
# 探针见过的 dates 端点（242 个交易日滚动一年窗口）；本票不消费，仅记录入口
AUCTION_OPPORTUNITY_DATES_PATH = "/api/a-share/special-data/auction-opportunity-dates"
# 官方 `size` 上限 20（探针实测）→ 单日 840 条约 42 请求；取上限减少请求数
AUCTION_OPPORTUNITY_PAGE_SIZE = 20
# 防御上限：100 页 × 20 = 2000 行 > 实测 840 行；超限报错不静默截断
AUCTION_OPPORTUNITY_MAX_PAGES = 100


def _text(v: Any) -> str | None:
    """宽容文本：None / `"-"` / 空串 → None；其余原样（不翻译、不补造）。"""
    if v is None:
        return None
    text = str(v).strip()
    if text in ("", "-"):
        return None
    return text


def _envelope_trade_date(value: Any) -> str | None:
    """信封 `trade_date`（`YYYY-MM-DD`）→ `yyyymmdd`；缺失/非法 → None（不伪造）。"""
    text = _text(value)
    if text is None:
        return None
    compact = text.replace("-", "")
    if len(compact) != 8 or not compact.isdigit():
        return None
    return compact


def map_auction_opportunity_rows(
    items: list[dict], trade_date: str
) -> list[dict]:
    """fuyao `auction-stock-opportunities` `item[]` → `auction_opportunity` 落库行。

    15 列 `AUCTION_OPPORTUNITY_FIELDS` + `trade_date`（信封值，由调用方传入）。
    单位换算在此（ADR 0006/0008）：`bid_amount`/`previous_amount` 元 ÷10000 → 万元；
    `bid_volume`/`previous_volume` 落股（原值）；`bid_change_ratio` 比率原值；
    `warn_timestamp` 毫秒原值。`warn_type`/`warn_name`/`grade`/`explain`/
    `related_block` **逐字落库、不二次分类、不翻译**（O3 上游归类）。
    缺失 / `null` / `-` / 空串 → None（不补造）。
    **业务键缺/非法（`thscode` / `warn_type` / `warn_timestamp`）→ `ValueError`
    （整批拒绝，不伪造键）**。
    """
    rows: list[dict] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"集合竞价个股机会 item #{index} 非对象：整批拒绝")
        thscode = str(item.get("thscode") or "").strip().upper()
        warn_type = _text(item.get("warn_type"))
        warn_timestamp = _int(item.get("warn_timestamp"))
        if not thscode or warn_type is None or warn_timestamp is None:
            raise ValueError(
                "集合竞价个股机会业务键缺失/非法"
                f"（item #{index}: thscode={item.get('thscode')!r} "
                f"warn_type={item.get('warn_type')!r} "
                f"warn_timestamp={item.get('warn_timestamp')!r}）：整批拒绝"
            )
        rows.append(
            {
                "trade_date": trade_date,
                "thscode": thscode,
                "ticker": _text(item.get("ticker")),
                "name": _text(item.get("name")),
                "warn_type": warn_type,
                "warn_name": _text(item.get("warn_name")),
                "warn_timestamp": warn_timestamp,
                "bid_price": _num(item.get("bid_price")),
                "bid_change_ratio": _num(item.get("bid_change_ratio")),
                "bid_amount": _wan(item.get("bid_amount")),
                "previous_amount": _wan(item.get("previous_amount")),
                "bid_volume": _int(item.get("bid_volume")),
                "previous_volume": _int(item.get("previous_volume")),
                "explain": _text(item.get("explain")),
                "grade": _text(item.get("grade")),
                "related_block": _text(item.get("related_block")),
            }
        )
    return rows


class FuyaoOpportunityAdapter(FuyaoRestClient):
    """集合竞价个股机会（fuyao `auction-stock-opportunities`，只读结论面 + 原始数据）。"""

    name = "fuyao"

    def fetch_auction_opportunities(self, trade_date: str) -> dict:
        """按 `date` 串行翻页取当日全部集合竞价个股机会 → 已映射行 + 元信息。

        返回 `{"rows": [...], "pages": int, "total": int | None, "mode": str | None,
        "trade_date": yyyymmdd}`：
        - 串行单线程按 `page=1..` 翻到 `pagination.has_next=false` 为止（不依赖
          `total`，它随执行变化且可能为 null）；`pages` 上限
          `AUCTION_OPPORTUNITY_MAX_PAGES`，超限抛 `FetchError` 不静默截断；
        - 缺 Key 在发请求前解析（`resolve_api_key`，配置错误 → `FetchError`，
          不写任何行、不回退）；
        - `data` / `data.item` / `data.pagination` 缺失或 `has_next` 非布尔 →
          `FetchError`（无法确认取全，不静默当空/不静默截断）；
        - `trade_date` 取**信封** `data.trade_date` 去连字符：缺失/非法 → `FetchError`
          （业务键不可伪造，整批拒绝）；与请求日不符 → `FetchError`（不落库）；
        - 上游确认空列表 → 空 rows（正常语义）；业务键缺/非法由映射层 `ValueError`
          表示（整批拒绝）。
        节流与失败分派复用 `FuyaoRestClient._request`（串行 0.5 秒、限流/网络两份
        `(1,2,4)` 有界退避、`daily_limited`/`2003`/其余 `1xxx`/`2xxx` 立即致命不重试）；
        **任何一页失败即抛错停整轮**（不继续翻页）。
        """
        api_key = resolve_api_key(self._api_key)
        date_param = f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:]}"
        items: list[dict] = []
        pages = 0
        total: int | None = None
        mode: str | None = None
        envelope_date: Any = None
        while True:
            pages += 1
            if pages > AUCTION_OPPORTUNITY_MAX_PAGES:
                raise FetchError(
                    f"fuyao 集合竞价个股机会（date={date_param}）翻页超过上限 "
                    f"{AUCTION_OPPORTUNITY_MAX_PAGES} 页"
                    f"（size={AUCTION_OPPORTUNITY_PAGE_SIZE}）：报错不静默截断"
                )
            params = urllib.parse.urlencode(
                {
                    "date": date_param,
                    "page": pages,
                    "size": AUCTION_OPPORTUNITY_PAGE_SIZE,
                }
            )
            url = f"{BASE_URL}{AUCTION_OPPORTUNITY_PATH}?{params}"
            payload = self._request(
                api_key, url, context=f"date={date_param} page={pages}"
            )
            data = payload.get("data")
            if not isinstance(data, dict):
                raise FetchError(
                    f"fuyao 集合竞价个股机会响应缺 data（date={date_param} "
                    f"page={pages}）：无法确认内容，不静默当空"
                )
            raw_items = data.get("item")
            if not isinstance(raw_items, list):
                raise FetchError(
                    f"fuyao 集合竞价个股机会响应缺 data.item（date={date_param} "
                    f"page={pages}）：无法确认内容，不静默当空"
                )
            pagination = data.get("pagination")
            if not isinstance(pagination, dict):
                raise FetchError(
                    f"fuyao 集合竞价个股机会响应缺 data.pagination（date={date_param} "
                    f"page={pages}）：无法确认已取全，不静默截断"
                )
            has_next = pagination.get("has_next")
            if not isinstance(has_next, bool):
                raise FetchError(
                    f"fuyao 集合竞价个股机会响应 pagination.has_next 非布尔"
                    f"（{has_next!r}，date={date_param} page={pages}）：无法确认已取全"
                )
            if mode is None:
                mode = _text(data.get("mode")) or mode
            if total is None:
                total = _int(pagination.get("total"))
            if envelope_date is None and data.get("trade_date") is not None:
                envelope_date = data.get("trade_date")
            items.extend(item for item in raw_items if isinstance(item, dict))
            if not has_next:
                break
        resolved = _envelope_trade_date(envelope_date)
        if resolved is None:
            raise FetchError(
                f"fuyao 集合竞价个股机会响应缺 trade_date 或格式非法"
                f"（{envelope_date!r}，date={date_param}）：业务键不可伪造，整批拒绝"
            )
        if resolved != trade_date:
            raise FetchError(
                f"fuyao 集合竞价个股机会信封 trade_date={resolved} 与请求日 "
                f"{trade_date} 不符：不落库（不把别的交易日盖到请求日上）"
            )
        rows = map_auction_opportunity_rows(items, resolved)
        return {
            "rows": rows,
            "pages": pages,
            "total": total,
            "mode": mode,
            "trade_date": resolved,
        }
