"""历史分析窗口覆盖核验：纯读库内数据与采集台账，不触发抓取。

必备清单口径（issue #274）：`stock_daily`（qfq/raw）、`index_daily`、
`market_boards`（库内申万 801xxx 双级码 universe）、`lhb`（basic+statistic 逐日）
逐标的/逐日核验；`zt_pool`/`strong_stocks`/`sw_board_valuation` 为逐日事实 + 台账核验。
实时语义快照（market_snapshot/market_indices）与营业部榜（ADR 0023）不可回补，不在此列。
"""

from collections.abc import Sequence

from qstock_core.domain.codes import is_bse_code
from qstock_core.utils.dates import normalize_date, trading_days_between
from qstock_core.runtime.db import connect
from qstock_core.domain.output import error as _error
from qstock_core.read_model.repository import select_qfq_mixed_window, select_qfq_pending_rows, select_stock_codes
from qstock_core.domain.indices import MAJOR_INDICES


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


COVERAGE_SECTIONS = (
    "stock_daily", "index_daily", "market_boards", "lhb",
    "zt_pool", "strong_stocks", "sw_board_valuation",
)


def verify_history_coverage(
    start: str, end: str, adj: str = "qfq",
    sections: Sequence[str] | None = None,
) -> dict:
    """按交易日历核验固定 qfq 或内部 raw 覆盖；`sections` 可只核指定段。"""
    tool = "verify_history_coverage"
    params: dict = {"start": start, "end": end, "adj": adj}
    wanted = list(sections) if sections is not None else list(COVERAGE_SECTIONS)
    if sections is not None:
        params["sections"] = wanted
    unknown = [name for name in wanted if name not in COVERAGE_SECTIONS]
    if unknown or not wanted:
        return _error(
            tool, params,
            f"未知 sections: {', '.join(unknown) or '(空)'}"
            f"（可选: {', '.join(COVERAGE_SECTIONS)}）",
        )
    try:
        start_d, end_d = normalize_date(start), normalize_date(end)
    except ValueError as e:
        return _error(tool, params, str(e))
    if start_d > end_d:
        return _error(tool, params, f"start({start_d}) 晚于 end({end_d})")
    if adj not in ("qfq", "none"):
        return _error(tool, params, "覆盖核验仅支持固定 qfq 或内部 raw（adj=none）")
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

        # 板块 universe 取库内已记录的申万 2021 双级码（market_boards 的
        # industry_l1/l2，801xxx）：旧 sw_industry_meta 种子的 110xxx 码与落库
        # 码表不同源，会固定误报全部板块缺口（issue #274）。空库时 universe 为空。
        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT ON (board_code) board_code, board_name"
                " FROM market_boards"
                " WHERE board_type IN ('industry_l1', 'industry_l2')"
                " ORDER BY board_code, trade_date DESC"
            )
            board_universe = cur.fetchall()
        boards = [
            _entry(
                code, name,
                _dates(conn, "market_boards", "board_code", code, start_d, end_d),
                calendar,
            )
            for code, name in board_universe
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

        def _daily_status(table: str, section: str) -> list[dict]:
            """按交易日核验「每日事实 + 台账」。

            `rows>0` 或台账 `ok` 视为就绪；台账 `empty` 除 `selfcalc_skip:`
            （strong_stocks 输入不完整跳过自算，不是上游确认无数据）外视为就绪。
            """
            with conn.cursor() as cur2:
                cur2.execute(
                    f"SELECT trade_date, COUNT(*) FROM {table}"
                    " WHERE trade_date BETWEEN %s AND %s GROUP BY trade_date",
                    (start_d, end_d),
                )
                counts = dict(cur2.fetchall())
                cur2.execute(
                    "SELECT DISTINCT ON (trade_date) trade_date, status, detail"
                    " FROM collection_log WHERE section = %s"
                    " AND trade_date BETWEEN %s AND %s"
                    " ORDER BY trade_date, id DESC",
                    (section, start_d, end_d),
                )
                ledger_map = {
                    day: (status, detail or "")
                    for day, status, detail in cur2.fetchall()
                }
            out = []
            for day in calendar:
                rows = counts.get(day, 0)
                latest, detail = ledger_map.get(day, (None, ""))
                ready = (
                    rows > 0
                    or latest == "ok"
                    or (latest == "empty" and not detail.startswith("selfcalc_skip"))
                )
                out.append({
                    "trade_date": day,
                    "rows": rows,
                    "ledger_status": latest,
                    "status": "ok" if ready else "gap",
                })
            return out

        zt_pool_cov = _daily_status("zt_pool", "zt_pool")
        strong_cov = _daily_status("strong_stocks", "strong_stocks")
        valuation_cov = _daily_status("sw_board_valuation", "sw_board_valuation")
    finally:
        conn.close()

    all_sections = {
        "stock_daily": stocks,
        "index_daily": indices,
        "market_boards": boards,
        "lhb": lhb,
        "zt_pool": zt_pool_cov,
        "strong_stocks": strong_cov,
        "sw_board_valuation": valuation_cov,
    }
    selected = {k: v for k, v in all_sections.items() if k in wanted}
    gaps = sum(
        1
        for entries in selected.values()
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
            "price_basis": "qfq" if adj == "qfq" else "raw",
            "excluded_bse_codes": excluded_bse,
        },
        "summary": {"gaps": gaps},
        "sections": selected,
    }
