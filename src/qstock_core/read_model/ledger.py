"""共享只读查询：采集台账 `collection_log` 的过滤读取与当日采集守卫。
"""

from datetime import datetime, timezone

# status 词表：ok/empty/error（ADR 0007 三态）+ planned_absent（第四态占位，
# issue #113）。CLI 落账（写入校验）与 MCP query_collection_log（过滤参数校验）
# 共用同一词表，故归共享只读模型而不是任一入口包（#242）。取词表外值属编程
# 错误，fail-fast 抛 ValueError（不落账、不吞没）。
LEDGER_STATUSES = ("ok", "empty", "error", "planned_absent")


def already_collected(conn, trade_date: str, section: str) -> bool:
    """当日该 section 已有 ok/empty 台账行（采集已成功完成）。

    低频纪律（issue #120，THS 涨停池"每日每池一次"）守卫依据：采集已成功
    的 section 当日不再打上游；error 不在其列（失败允许当日修复后重跑）。
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM collection_log WHERE trade_date = %s"
            " AND section = %s AND status IN ('ok', 'empty') LIMIT 1",
            (trade_date, section),
        )
        return cur.fetchone() is not None

_LOG_COLS = (
    "trade_date", "section", "status", "source", "rows",
    "error_kind", "detail", "started_at", "finished_at",
)

# 单次返回行数上限：约束输出体量（query_collection_log 契约 ≤50KB）
DEFAULT_LOG_LIMIT = 100

def select_collection_log(
    conn,
    trade_date: str | None = None,
    section: str | None = None,
    status: str | None = None,
    limit: int = DEFAULT_LOG_LIMIT,
) -> list[dict]:
    """按日期/section/状态过滤查台账，按完成时间倒序（最新采集在前）。"""
    filters = {"trade_date": trade_date, "section": section, "status": status}
    where = [f"{col} = %s" for col, val in filters.items() if val is not None]
    args: list = [val for val in filters.values() if val is not None]
    sql = f"SELECT {', '.join(_LOG_COLS)} FROM collection_log"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY finished_at DESC, id DESC LIMIT %s"
    args.append(limit)
    with conn.cursor() as cur:
        cur.execute(sql, args)
        rows = [dict(zip(_LOG_COLS, row)) for row in cur.fetchall()]
    for row in rows:
        for key in ("started_at", "finished_at"):
            if isinstance(row[key], datetime):
                row[key] = row[key].astimezone(timezone.utc).isoformat()
    return rows


MAX_LOG_LIMIT = 500
