"""共享只读查询：`query_board_data`（盘面五表白名单读取、申万成分归属 point-in-time 分支与体量截断）。
"""

from qstock_core.domain.output import error as _error
from qstock_core.read_model.repository import BOARD_QUERY_TABLES, SW_CLASS_SOURCE_SYSTEM, SW_INDUSTRY_CLASS_TABLE, select_board_rows, select_latest_board_date, select_sw_dict_as_of, select_sw_industry_class_as_of
from qstock_core.runtime.db import connect
from qstock_core.utils.bytes import truncate_rows_to_bytes
from qstock_core.utils.dates import normalize_date



def _sw_industry_class_query(
    conn, tool: str, params: dict, as_of: str | None, code: str | None
) -> dict:
    """申万成分字典 point-in-time 归属查询（issue #256）。

    as_of 缺省取字典 max(effective_date)；按 effective_date <= as_of 取每股最新
    归属，一级/二级由行业码前缀派生、名称取自 sw_industry_meta。返回体量沿用
    采集台账的 50KB 硬上限，超限从 stock_code 序末尾截断并带 truncated 标记。
    """
    rows = (
        select_sw_industry_class_as_of(conn, as_of, code)
        if as_of is not None
        else []
    )
    rows, truncated = truncate_rows_to_bytes(rows)
    out: dict = {
        "status": "ok",
        "tool": tool,
        "params": params,
        "table": SW_INDUSTRY_CLASS_TABLE,
        "trade_date": as_of,
        "basis": "point_in_time",
        "source_system": SW_CLASS_SOURCE_SYSTEM,
        "count": len(rows),
        "rows": rows,
        "note": (
            "sw_industry_class 仅读 'sw' 体系：按 effective_date <= trade_date 取"
            "每股最新归属（point-in-time）；一级 = 行业码前 2 位 + 0000、二级 = 前 4 位"
            " + 00，名称取自 sw_industry_meta，缺码为 null。字典无该股归属时不出行，"
            "按归属未确认处理，不伪造。"
        ),
    }
    if truncated:
        out["truncated"] = True
        out["note"] += (
            " 返回体量超 50KB，已从 stock_code 序末尾截断；请用 code 过滤缩小范围。"
        )
    return out

def query_board_data(
    table: str,
    trade_date: str | None = None,
    code: str | None = None,
) -> dict:
    """库内盘面/成分数据查询：按表/日期/代码过滤；日期缺省取该表库内最新日期。

    lhb_yyb_* 两表按交易日快照（ADR 0023）：`trade_date` 为快照归属交易日（抓取
    时刻最近已收盘交易日）、`fetch_date` 为实际抓取日；查询与缺省最新都按
    `trade_date`，参数仍叫 trade_date。
    sw_industry_class（issue #256）为成分字典表：trade_date 是 point-in-time
    生效日上限（effective_date <= trade_date 取每股最新归属），缺省取字典
    max(effective_date)；code 为该表 stock_code。
    """
    tool = "query_board_data"
    params = {"table": table, "trade_date": trade_date, "code": code}
    if table not in BOARD_QUERY_TABLES:
        return _error(
            tool,
            params,
            f"未知表: {table}（可选: {', '.join(BOARD_QUERY_TABLES)}）",
        )
    if trade_date is not None:
        try:
            trade_date = normalize_date(trade_date)
        except ValueError as e:
            return _error(tool, params, str(e))
    date_col, code_col = BOARD_QUERY_TABLES[table]
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    try:
        if table == SW_INDUSTRY_CLASS_TABLE:
            as_of = trade_date if trade_date is not None else select_sw_dict_as_of(conn)
            return _sw_industry_class_query(conn, tool, params, as_of, code)
        if trade_date is None:
            trade_date = select_latest_board_date(conn, table, date_col)
        rows = (
            select_board_rows(conn, table, date_col, code_col, trade_date, code)
            if trade_date is not None
            else []
        )
    finally:
        conn.close()
    return {
        "status": "ok",
        "tool": tool,
        "params": params,
        "table": table,
        "trade_date": trade_date,
        "count": len(rows),
        "rows": rows,
    }
