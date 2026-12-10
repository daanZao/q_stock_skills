"""历史分析窗口覆盖核验：纯读库内数据与采集台账，不触发抓取。"""

from ._sw_classify import load_sw_industry_meta_seed
from .adapters.base import is_bse_code
from .dates import normalize_date, trading_days_between
from .db import connect
from .output import error as _error
from .price_reader import LegacyPriceReader
from .repository import (
    select_qfq_mixed_window,
    select_qfq_pending_rows,
    select_stock_codes,
)
from .tools_init import MAJOR_INDICES


def _dates(conn, table: str, code_column: str, code: str, start: str, end: str,
           adj: str | None = None) -> set[str]:
    sql = (
        f"SELECT trade_date FROM {table} WHERE {code_column} = %s"
        " AND trade_date BETWEEN %s AND %s"
    )
    args: list = [code, start, end]
    if adj is not None:
        sql += " AND adj = %s"
        args.append(adj)
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return {row[0] for row in cur.fetchall()}


def _entry(code: str, name: str | None, present: set[str], calendar: list[str]) -> dict:
    missing = [day for day in calendar if day not in present]
    return {
        "code": code,
        "name": name,
        "rows": len(present),
        "first_date": min(present) if present else None,
        "last_date": max(present) if present else None,
        "missing_days": missing,
        "status": "gap" if missing else "ok",
    }


def verify_history_coverage(start: str, end: str, adj: str = "qfq") -> dict:
    """按交易日历核验覆盖；adj=qfq/none 为固定口径，legacy_qfq 仅供 live-sample 兼容。"""
    tool = "verify_history_coverage"
    params = {"start": start, "end": end, "adj": adj}
    try:
        start_d, end_d = normalize_date(start), normalize_date(end)
    except ValueError as e:
        return _error(tool, params, str(e))
    if start_d > end_d:
        return _error(tool, params, f"start({start_d}) 晚于 end({end_d})")
    if adj not in ("qfq", "none", "legacy_qfq"):
        return _error(
            tool, params,
            "覆盖核验支持固定 qfq、raw（adj=none）及 live-sample 显式 legacy_qfq 兼容口径",
        )
    calendar = trading_days_between(start_d, end_d)
    if not calendar:
        return _error(tool, params, "窗口内无交易日")
    conn, db_error = connect()
    if db_error:
        return _error(tool, params, db_error)
    try:
        stocks = []
        price_table = "stock_daily_qfq" if adj == "qfq" else "stock_daily_raw"
        stock_codes = select_stock_codes(conn)
        excluded_bse = [code for code in stock_codes if adj == "qfq" and is_bse_code(code)]
        for code in stock_codes:
            if code in excluded_bse:
                continue
            if adj == "legacy_qfq":
                present = LegacyPriceReader().select_dates(
                    conn, code, "qfq", start_d, end_d,
                )
            else:
                present = _dates(conn, price_table, "stock_code", code, start_d, end_d)
            pending = select_qfq_pending_rows(conn, code) if adj == "qfq" else []
            mixed = select_qfq_mixed_window(conn, code, start_d, end_d) if adj == "qfq" else None
            if mixed is not None:
                if mixed.get("window_unverified"):
                    present = set()
                else:
                    present = {
                        day for day in present
                        if not mixed["start"] <= day <= mixed["end"]
                    }
            entry = _entry(code, None, present, calendar)
            entry["coverage"] = "complete" if not entry["missing_days"] else "partial"
            if pending:
                entry["coverage"] = "partial"
                entry["adjustment_pending"] = True
                entry["pending_event_dates"] = [row["event_date"] for row in pending]
                entry["pending_reasons"] = sorted({row["reason"] for row in pending})
                entry["note"] = "qfq 存在未决 pending；当日及之后新行仍有效，不判 complete"
            if mixed is not None:
                entry["coverage"] = "unavailable"
                entry["error_kind"] = "mixed_adjustflag"
                entry["mixed_window"] = mixed
                entry["note"] = (
                    "请求范围含 adjustflag=3 且缺少提交窗口元数据，"
                    "无法证明可用 qfq 窗口，整窗不可用"
                    if mixed.get("window_unverified") else
                    "窗口含 adjustflag=3，整窗不可作为 qfq 使用"
                )
            if entry["coverage"] != "complete":
                entry["status"] = "gap"
            stocks.append(entry)
        if not stocks and not excluded_bse:
            stocks = [{
                "code": "stock_list", "name": None, "rows": 0,
                "first_date": None, "last_date": None,
                "missing_days": calendar, "status": "gap",
            }]

        indices = [
            _entry(
                code, name,
                _dates(conn, "index_daily", "index_code", code, start_d, end_d),
                calendar,
            )
            for code, name in MAJOR_INDICES
        ]

        boards = [
            _entry(
                board["industry_code"], board["name"],
                _dates(
                    conn, "market_boards", "board_code",
                    board["industry_code"], start_d, end_d,
                ),
                calendar,
            )
            for board in load_sw_industry_meta_seed()
            if board["level"] in (1, 2)
        ]

        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date, COUNT(*) FROM lhb_basic"
                " WHERE trade_date BETWEEN %s AND %s GROUP BY trade_date",
                (start_d, end_d),
            )
            basic_counts = dict(cur.fetchall())
            cur.execute(
                "SELECT trade_date, COUNT(*) FROM lhb_stock_statistic"
                " WHERE trade_date BETWEEN %s AND %s GROUP BY trade_date",
                (start_d, end_d),
            )
            statistic_counts = dict(cur.fetchall())
            cur.execute(
                "SELECT DISTINCT ON (trade_date) trade_date, status"
                " FROM collection_log WHERE section = 'lhb'"
                " AND trade_date BETWEEN %s AND %s ORDER BY trade_date, id DESC",
                (start_d, end_d),
            )
            ledger_status = dict(cur.fetchall())
        lhb = []
        for day in calendar:
            basic = basic_counts.get(day, 0)
            statistic = statistic_counts.get(day, 0)
            ledger = ledger_status.get(day)
            ready = (
                (basic == 0 and ledger in ("ok", "empty"))
                or (basic > 0 and statistic > 0)
            )
            lhb.append({
                "trade_date": day,
                "basic_rows": basic,
                "statistic_rows": statistic,
                "ledger_status": ledger,
                "status": "ok" if ready else "gap",
            })
    finally:
        conn.close()

    sections = {
        "stock_daily": stocks,
        "index_daily": indices,
        "market_boards": boards,
        "lhb": lhb,
    }
    gaps = sum(
        1
        for entries in sections.values()
        for entry in entries
        if entry["status"] != "ok"
    )
    return {
        "status": "ok" if gaps == 0 else "error",
        "tool": tool,
        "params": params,
        "range": {"start": start_d, "end": end_d},
        "calendar_days": len(calendar),
        "universe": {
            "price_basis": adj if adj == "legacy_qfq" else ("qfq" if adj == "qfq" else "raw"),
            "excluded_bse_codes": excluded_bse,
        },
        "summary": {"gaps": gaps},
        "sections": sections,
    }
