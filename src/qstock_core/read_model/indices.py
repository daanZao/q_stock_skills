"""共享只读查询：`query_index_daily`（`index_daily` 纯读，白名单为 7 大主要指数）。
"""

from qstock_core.domain.indices import DEFAULT_INDEX_DAILY_LIMIT, MAJOR_INDICES, _INDEX_NAMES
from qstock_core.domain.output import error as _error
from qstock_core.read_model.repository import select_index_daily
from qstock_core.runtime.db import connect
from qstock_core.utils.dates import normalize_date


def _normalize_or_error(tool: str, params: dict, value: str) -> tuple[str | None, dict | None]:
    """可选日期参数归一化；非法时返回 (None, error_dict)。"""
    try:
        return normalize_date(value), None
    except ValueError as e:
        return None, _error(tool, params, str(e))

def query_index_daily(
    index_code: str,
    start: str | None = None,
    end: str | None = None,
    limit: int = DEFAULT_INDEX_DAILY_LIMIT,
) -> dict:
    """库内主要指数日线查询（纯读，不补抓）：按日期范围过滤，升序返回最近
    limit 行；空结果 count:0 非错误。"""
    tool = "query_index_daily"
    params = {
        "index_code": index_code,
        "start": start,
        "end": end,
        "limit": limit,
    }
    if index_code not in _INDEX_NAMES:
        options = ", ".join(f"{c}({n})" for c, n in MAJOR_INDICES)
        return _error(tool, params, f"未知指数代码: {index_code}（可选: {options}）")
    if start is not None:
        start, date_err = _normalize_or_error(tool, params, start)
        if date_err:
            return date_err
    if end is not None:
        end, date_err = _normalize_or_error(tool, params, end)
        if date_err:
            return date_err
    if start is not None and end is not None and start > end:
        return _error(tool, params, f"start({start}) 晚于 end({end})")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        return _error(tool, params, f"limit 必须为正整数: {limit!r}")
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    try:
        rows = select_index_daily(conn, index_code, start, end, limit)
    finally:
        conn.close()
    return {
        "status": "ok",
        "tool": tool,
        "params": params,
        "index_code": index_code,
        "index_name": _INDEX_NAMES[index_code],
        "range": {"start": start, "end": end},
        "count": len(rows),
        "rows": rows,
    }
