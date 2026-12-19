"""共享只读查询：`query_daily_qfq`（个股固定 qfq 日线，纯读 `stock_daily_qfq`，不触发上游）。
"""

from qstock_core.domain.codes import normalize_stock_code
from qstock_core.domain.output import error as _error
from qstock_core.read_model.repository import select_daily_qfq, select_latest_qfq_trade_date, select_qfq_mixed_window, select_qfq_pending_rows
from qstock_core.runtime.db import connect
from qstock_core.utils.dates import resolve_range
from qstock_core.domain.errors import FetchError


def _data_range(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    return {"start": rows[0]["trade_date"], "end": rows[-1]["trade_date"]}

def _mark_suspension(row: dict) -> dict:
    """停牌标注（issue #80）：tradestatus 权威优先（0 停牌/1 正常），缺失时
    启发式兜底（OHLC 全等且 volume/change_percent 为 null 即停牌占位行）。

    停牌占位行（行存在但无成交）与数据缺失行（无行）由此在数据层可区分。
    """
    ts = row.get("tradestatus")
    if ts is not None:
        row["suspended"] = ts == 0
        row["suspended_basis"] = "tradestatus"
        return row
    ohlc = (row.get("open"), row.get("high"), row.get("low"), row.get("close"))
    if (
        None not in ohlc
        and ohlc[0] == ohlc[1] == ohlc[2] == ohlc[3]
        and row.get("volume") is None
        and row.get("change_percent") is None
    ):
        row["suspended"] = True
        row["suspended_basis"] = "heuristic"
    else:
        row["suspended"] = False
        row["suspended_basis"] = None
    return row

def _qfq_universe_exclusion(stock_code: str) -> tuple[str, str] | None:
    try:
        code = normalize_stock_code(stock_code)
    except FetchError:
        return "unsupported_stock_code", "无法识别的代码不在默认 qfq Universe；这不是普通空数据或全市场失败"
    if code.startswith("920"):
        return "bse_excluded", "北交所不进入默认 qfq Universe；这不是普通空数据或全市场失败"
    if code.startswith(("200", "900")):
        return "unsupported_stock_code", "沪深 B 股不进入默认 qfq Universe；这不是普通空数据或全市场失败"
    if code[:1] not in ("0", "3", "6"):
        return "unsupported_stock_code", "该代码不在默认 qfq Universe（仅沪深 A 股）；这不是普通空数据或全市场失败"
    return None

def query_daily_qfq(
    stock_code: str,
    days: int | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict:
    tool = "query_daily_qfq"
    params = {"stock_code": stock_code, "days": days, "start": start, "end": end}
    try:
        start_d, end_d = resolve_range(days, start, end)
    except ValueError as exc:
        return _error(tool, params, str(exc))
    universe_exclusion = _qfq_universe_exclusion(stock_code)
    try:
        query_code = normalize_stock_code(stock_code)
    except FetchError:
        query_code = stock_code
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    try:
        if universe_exclusion is not None and select_latest_qfq_trade_date(
            conn, query_code
        ) is None:
            reason, note = universe_exclusion
            return {
                "status": "ok",
                "tool": tool,
                "params": params,
                "price_basis": "qfq",
                "range": {"start": start_d, "end": end_d},
                "data_range": None,
                "count": 0,
                "healed": [],
                "rows": [],
                "adjustment_pending": False,
                "pending_event_dates": [],
                "empty_kind": "outside_qfq_universe",
                "universe": {"included": False, "reason": reason},
                "note": note,
            }
        mixed = select_qfq_mixed_window(conn, query_code, start_d, end_d)
        if mixed is not None:
            message = (
                "请求范围含 adjustflag=3 且缺少提交窗口元数据，"
                "无法证明可用 qfq 窗口，整窗不可用"
                if mixed.get("window_unverified") else
                f"窗口 {mixed['start']}~{mixed['end']} 含 adjustflag=3，整窗不可作为 qfq 使用"
            )
            return _error(
                tool, params, message,
                error_kind="mixed_adjustflag", count=0, rows=[],
                mixed_window=mixed,
            )
        rows = select_daily_qfq(conn, query_code, start_d, end_d)
        pending_rows = select_qfq_pending_rows(conn, query_code)
        pending_dates = [row["event_date"] for row in pending_rows]
    except Exception as exc:
        return _error(tool, params, f"日线查询失败: {exc}", error_kind="query_failed")
    finally:
        conn.close()
    rows = rows[-days:] if days is not None else rows
    rows = [_mark_suspension(dict(row)) for row in rows]
    out: dict = {
        "status": "ok",
        "tool": tool,
        "params": params,
        "price_basis": "qfq",
        "range": {"start": start_d, "end": end_d},
        "data_range": _data_range(rows),
        "count": len(rows),
        "healed": [],
        "rows": rows,
        "adjustment_pending": bool(pending_dates),
        "pending_event_dates": pending_dates,
    }
    if pending_dates:
        reasons = {row["reason"] for row in pending_rows}
        notes = []
        if "factor_unverified" in reasons:
            notes.append("部分日期除权事件集尚未核验")
        if "reanchor_pending" in reasons:
            notes.append("事件日前历史尚未完成重锚")
        out["note"] = "；".join([*notes, "当日及之后新行仍然有效"])
    return out
