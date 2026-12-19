"""共享只读查询：`query_snapshot`（全市场快照读取、聚合与服务端排序取前 N）。
"""

from qstock_core.domain.output import error as _error
from qstock_core.read_model.repository import SNAPSHOT_ORDER_COLUMNS, select_latest_snapshot_date, select_snapshot, select_snapshot_aggregate
from qstock_core.runtime.db import connect
from qstock_core.utils.dates import normalize_date


# 聚合模式（issue #48）可选聚合项；环比由调用方对当日/前一日各调一次完成
_SNAPSHOT_AGGREGATE_KINDS = ("breadth", "amount")

def query_snapshot(
    trade_date: str | None = None,
    stock_code: str | None = None,
    aggregate: str | None = None,
    order_by: str | None = None,
    order: str = "desc",
    limit: int | None = None,
) -> dict:
    """库内快照查询：按日期/代码过滤；日期缺省取库内最新交易日。

    aggregate（逗号分隔，可选 breadth,amount）为服务端聚合模式：返回涨跌
    家数（有昨收按最新价 vs 昨收，昨收缺失改由 change_percent 判定，issue
    #116；含沪/深/北分市场口径；无法判定的停牌行计入 no_price 桶，
    up+down+flat+no_price = 过滤后总行数）与两市成交额合计（万元，ADR 0006），
    不返回行；order_by/limit/order 在聚合模式下
    不生效。order_by（快照列）+ limit 为排序取前 N（order asc/desc，缺省
    desc），行字段与整表查询一致；order_by 必须配 limit（不带 limit 的排序
    会退化为排序后全表，按参数校验错误拒绝）。limit 单独使用时按 stock_code
    升序截断。不传新参数时行为与整表查询完全一致。
    """
    tool = "query_snapshot"
    params: dict = {"trade_date": trade_date, "stock_code": stock_code}
    kinds: tuple[str, ...] = ()
    if aggregate is not None:
        kinds = tuple(k.strip() for k in aggregate.split(","))
        unknown = [k for k in kinds if k not in _SNAPSHOT_AGGREGATE_KINDS]
        if not any(kinds) or unknown:
            return _error(
                tool,
                params,
                f"未知聚合项: {aggregate}（可选: {', '.join(_SNAPSHOT_AGGREGATE_KINDS)}）",
            )
        params["aggregate"] = aggregate
    if order_by is not None:
        params["order_by"] = order_by
        params["order"] = order
    if limit is not None:
        params["limit"] = limit
    if order_by is not None and order_by not in SNAPSHOT_ORDER_COLUMNS:
        return _error(
            tool,
            params,
            f"未知快照排序列: {order_by}（可选: {', '.join(SNAPSHOT_ORDER_COLUMNS)}）",
        )
    if aggregate is None and order_by is not None and limit is None:
        return _error(
            tool,
            params,
            f"order_by 需配合 limit 使用（排序取前 N；不带 limit 会退化为排序后全表）: {order_by}",
        )
    if order not in ("asc", "desc"):
        return _error(tool, params, f"order 只能是 asc/desc: {order!r}")
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0
    ):
        return _error(tool, params, f"limit 必须为正整数: {limit!r}")
    if trade_date is not None:
        try:
            trade_date = normalize_date(trade_date)
        except ValueError as e:
            return _error(tool, params, str(e))
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    try:
        if trade_date is None:
            trade_date = select_latest_snapshot_date(conn)
        if aggregate is not None:
            aggregates = select_snapshot_aggregate(conn, trade_date, stock_code)
            return {
                "status": "ok",
                "tool": tool,
                "params": params,
                "trade_date": trade_date,
                "aggregates": {k: aggregates[k] for k in kinds},
            }
        rows = select_snapshot(conn, trade_date, stock_code, order_by, order, limit)
    finally:
        conn.close()
    return {
        "status": "ok",
        "tool": tool,
        "params": params,
        "trade_date": trade_date,
        "count": len(rows),
        "rows": rows,
    }
