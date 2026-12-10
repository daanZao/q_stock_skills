"""strong_stocks 公共自算入口（issue #120/#215，ADR 0012/0021）。

规则与输入完整性统一委托 #224 已验证的固定口径核心：60 交易日 qfq 收盘新高
∪ 近 10 交易日 zt_pool 至少 2 次涨停。窗口、当日截面、pending 和混合响应隔离
均直接读取 stock_daily_qfq / zt_pool，不再经过旧 PriceReader 或 hfq/state。
"""

from .derived_replay import (
    HIGH_WINDOW_DAYS,
    MULTI_ZT_MIN_COUNT,
    MULTI_ZT_WINDOW_DAYS,
    check_strong_input,
    compute_strong_rows_frozen,
)


def compute_strong_result(conn, trade_date: str) -> dict:
    """返回固定口径强势股行及输入、pending、混合隔离披露。"""
    check = check_strong_input(conn, trade_date)
    if not check["complete"]:
        return {**check, "rows": None}
    computed = compute_strong_rows_frozen(conn, trade_date, check)
    computed["complete"] = True
    quarantined = set(computed["quarantined_codes"])
    selected_quarantined = [
        row["stock_code"] for row in computed["rows"]
        if row["stock_code"] in quarantined
    ]
    non_price = {}
    if selected_quarantined:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT stock_code, change_percent, volume, amount, turnover_rate"
                " FROM stock_daily_qfq WHERE trade_date=%s AND stock_code=ANY(%s)",
                (trade_date, selected_quarantined),
            )
            non_price = {
                row[0]: dict(zip(
                    ("change_percent", "volume", "amount", "turnover_rate"), row[1:],
                ))
                for row in cur.fetchall()
            }
    for row in computed["rows"]:
        if row["stock_code"] in quarantined:
            row["latest_price"] = None
            row.update(non_price.get(row["stock_code"], {}))
    return computed


def compute_strong_rows(conn, trade_date: str) -> list[dict] | None:
    """返回固定 qfq 口径强势股行；必需输入不完整时返回 None。"""
    return compute_strong_result(conn, trade_date)["rows"]
