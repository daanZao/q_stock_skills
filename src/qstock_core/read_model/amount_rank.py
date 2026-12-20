"""共享只读查询：`query_amount_rank`（全市场按日成交额排行，纯读 `stock_daily_qfq`）。

issue #294 票 A（M8）：`daily-review` §四「成交额前 75」与 30 日上榜次数的排序来源
必须是「全市场逐日 `amount` 降序重排」，而 `market_snapshot` 全表只有 3 个交易日、
实时语义不可回补，不能承担历史重排。本模块只读固定 qfq 口径的日线截面，不触发上游、
不需要 baostock 租约、不写库。
"""

from qstock_core.domain.output import error as _error
from qstock_core.read_model.repository import select_amount_rank
from qstock_core.runtime.db import connect
from qstock_core.utils.dates import normalize_date


# 缺省取前 75（§四 成交额前 75 的既有口径）；上限 500 防止一次拉全市场截面
DEFAULT_AMOUNT_RANK_LIMIT = 75
MAX_AMOUNT_RANK_LIMIT = 500
# 库内 amount 统一万元（ADR 0006），响应回显单位避免与元混淆
AMOUNT_UNIT = "万元"


def query_amount_rank(
    trade_date: str, limit: int = DEFAULT_AMOUNT_RANK_LIMIT
) -> dict:
    """按日全市场成交额降序前 N；空结果 count:0 非错误。"""
    tool = "query_amount_rank"
    params = {"trade_date": trade_date, "limit": limit}
    try:
        day = normalize_date(trade_date)
    except ValueError as exc:
        return _error(tool, params, str(exc))
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        return _error(tool, params, f"limit 必须为正整数: {limit!r}")
    if limit > MAX_AMOUNT_RANK_LIMIT:
        return _error(
            tool, params, f"limit 超过上限 {MAX_AMOUNT_RANK_LIMIT}: {limit}"
        )
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    try:
        rows = select_amount_rank(conn, day, limit)
    except Exception as exc:  # noqa: BLE001 - 工具层收敛为自描述错误
        return _error(
            tool, params, f"成交额排行查询失败: {exc}", error_kind="query_failed"
        )
    finally:
        conn.close()
    ranked = [
        {"rank": index, "stock_code": row["stock_code"], "amount": row["amount"]}
        for index, row in enumerate(rows, start=1)
    ]
    return {
        "status": "ok",
        "tool": tool,
        "params": params,
        "trade_date": day,
        "amount_unit": AMOUNT_UNIT,
        "count": len(ranked),
        "rows": ranked,
    }
