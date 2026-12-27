"""历史分析窗口覆盖核验：纯读库内数据与采集台账，不触发抓取。

必备清单口径（issue #274）：`stock_daily`（qfq/raw）、`index_daily`、
`market_boards`（库内申万 801xxx 双级码 universe）、`lhb`（basic+statistic 逐日）
逐标的/逐日核验；`zt_pool`/`strong_stocks`/`sw_board_valuation` 为逐日事实 + 台账核验。
实时语义快照（market_snapshot/market_indices）与营业部榜（ADR 0023）不可回补，不在此列。
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta

from qstock_core.domain.codes import is_bse_code
from qstock_core.utils.dates import normalize_date, trading_days_between
from qstock_core.runtime.db import connect
from qstock_core.domain.output import error as _error
from qstock_core.read_model.repository import (
    select_index_daily,
    select_index_minute60_days,
    select_qfq_mixed_window,
    select_qfq_pending_rows,
    select_stock_codes,
)
from qstock_core.domain.indices import MAJOR_INDICES
from qstock_core.domain.index_minute60 import validate_index_minute60_day
from .minute60_bars import classify_minute60_bar_times

MINUTE60_WINDOW_START = "20260101"
MINUTE60_BARS_PER_DAY = 4
WEEKLY_WINDOW_START = "20120101"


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
# #367（spec #354 / ADR 0030）：多频率覆盖核验为**可选子段**（不进入默认清单，
# 不改变既有 CLI 默认输出；MCP 无本工具、外部契约快照不收录参数）。60 分钟线
# 判据=有 bar 交易日 4 根标准收盘时刻（停牌日经日线 tradestatus=0 确认可 0 行，
# 单列 suspended_no_row_days；有 bar 如全 0 4 根照常校验）；周线判据=每自然周 1 行。显式经
# `coverage --sections stock_minute60,stock_weekly` 或 Python `sections=` 选用。
FREQUENCY_COVERAGE_SECTIONS = ("stock_minute60", "stock_weekly", "index_minute60")
ALL_COVERAGE_SECTIONS = COVERAGE_SECTIONS + FREQUENCY_COVERAGE_SECTIONS


def _week_monday(yyyymmdd: str) -> str:
    day = datetime.strptime(yyyymmdd, "%Y%m%d").date()
    return (day - timedelta(days=day.weekday())).strftime("%Y%m%d")


def expected_weekly_weeks(start_d: str, end_d: str) -> list[str]:
    """窗口内应存在的周线 ISO 周（周一日期）。

    周线行 `trade_date` = 该周最后一个交易日（本地自算来源）→ 只要求「周最后一个交易日落在窗口内」
    的整周有 1 行，避免半月边界周被误判缺口（ADR 0030 §3）。
    """
    if end_d < WEEKLY_WINDOW_START:
        return []
    effective_start = max(start_d, WEEKLY_WINDOW_START)
    week_start = _week_monday(effective_start)
    end_day = datetime.strptime(end_d, "%Y%m%d").date()
    week_end = (end_day + timedelta(days=6 - end_day.weekday())).strftime("%Y%m%d")
    by_week: dict[str, str] = {}
    for day in trading_days_between(week_start, week_end):
        week = _week_monday(day)
        if week not in by_week or day > by_week[week]:
            by_week[week] = day
    return sorted(
        week for week, last_day in by_week.items()
        if effective_start <= last_day <= end_d
    )


def minute60_bar_completeness(
    counts: dict[str, int],
    calendar: Sequence[str],
    *,
    suspended_days: Iterable[str] | None = None,
) -> dict:
    """60 分钟线每交易日 4 根判据（纯函数）。

    停牌日上游存在 0 行或返回 bar（如 4 根全 0 行）双形态（#346 P8、#372 实测）：
    有 bar 时照常计 4 根；`suspended_days` 给出经日线 `tradestatus=0` 确认的停牌日
    时，其 0 行不计 `missing_days` 并单列 `suspended_no_row_days`；未给
    `suspended_days` 时返回结构与既有行为不变。
    """
    suspended = set(suspended_days or ())
    calendar_set = set(calendar)
    missing = [
        day for day in calendar
        if counts.get(day, 0) == 0
        and not (suspended_days is not None and day in suspended)
    ]
    incomplete = {
        day: int(count) for day, count in sorted(counts.items())
        if 0 < int(count) < MINUTE60_BARS_PER_DAY
    }
    unexpected = {
        day: int(count) for day, count in sorted(counts.items())
        if int(count) > MINUTE60_BARS_PER_DAY
    }
    result = {
        "expected_bars_per_day": MINUTE60_BARS_PER_DAY,
        "missing_days": missing,
        "incomplete_days": incomplete,
        "excess_days": unexpected,
        "complete": not missing and not incomplete and not unexpected,
    }
    if suspended_days is not None:
        result["suspended_no_row_days"] = sorted(
            day for day in suspended
            if day in calendar_set and counts.get(day, 0) == 0
        )
    return result


def minute60_bar_time_completeness(
    day_bars: Mapping[str, Sequence[str]],
    calendar: Sequence[str],
    *,
    suspended_days: Iterable[str] | None = None,
) -> dict:
    """60 分钟线有 bar 交易日 4 根标准后缀判据（共享 minute60_bars 定义）。

    与 `minute60_completeness` 同口径：除行数=4 外还要求 4 个标准收盘时刻
    后缀（10:30/11:30/14:00/15:00）；4 根错误时刻/重复/非法 bar_time 的日期
    计入 `incomplete_days`，不得判 complete。`suspended_days` 为经日线
    `tradestatus=0` 确认的停牌日：其 0 行不计 `missing_days`，单列
    `suspended_no_row_days`；停牌日有 bar 时照常按 4 个标准后缀校验（部分/错误
    bar 不豁免，#346 P8 与 #372 实测双形态）。
    """
    summary = classify_minute60_bar_times(day_bars)
    counts = summary["days"]
    bad_days = set(summary["missing_bars"])
    for day, _ in summary["unexpected_bars"]:
        bad_days.add(day)
    for day, _ in summary["duplicate_bars"]:
        bad_days.add(day)
    for day, _ in summary["invalid_bar_times"]:
        bad_days.add(day)
    suspended = set(suspended_days or ())
    calendar_set = set(calendar)
    missing = [
        day for day in calendar
        if counts.get(day, 0) == 0 and day not in suspended
    ]
    suspended_no_row_days = sorted(
        day for day in suspended
        if day in calendar_set and counts.get(day, 0) == 0
    )
    incomplete = {
        day: int(count) for day, count in sorted(counts.items())
        if (0 < int(count) < MINUTE60_BARS_PER_DAY or day in bad_days)
    }
    excess = {
        day: int(count) for day, count in sorted(counts.items())
        if int(count) > MINUTE60_BARS_PER_DAY
    }
    return {
        "expected_bars_per_day": MINUTE60_BARS_PER_DAY,
        "missing_days": missing,
        "suspended_no_row_days": suspended_no_row_days,
        "incomplete_days": incomplete,
        "excess_days": excess,
        "missing_bars": summary["missing_bars"],
        "unexpected_bars": summary["unexpected_bars"],
        "duplicate_bars": summary["duplicate_bars"],
        "invalid_bar_times": summary["invalid_bar_times"],
        "complete": not missing and not incomplete and not excess,
    }


def weekly_row_completeness(
    week_counts: dict[str, int], expected_weeks: Sequence[str]
) -> dict:
    """周线每自然周 1 行判据（纯函数）。"""
    missing = [week for week in expected_weeks if week_counts.get(week, 0) == 0]
    duplicates = {
        week: int(count) for week, count in sorted(week_counts.items())
        if int(count) > 1
    }
    return {
        "missing_weeks": missing,
        "duplicate_weeks": duplicates,
        "complete": not missing and not duplicates,
    }



def _index_minute60_section(conn, start_d: str, end_d: str) -> list[dict]:
    """指数 60m 可选覆盖子段（Spec #431 T11，ADR 0039）：窗口 20260101 起。

    判据 = 每指数每交易日恒 4 根标准时刻 + 与 `index_daily` 对拍
    （volume 容差 0.1%+100 股；Sina amount 0.1%+1 万元；Tencent 允许
    amount_missing 并披露）。无停牌豁免；缺日/不完整计 gap。
    """
    if end_d < MINUTE60_WINDOW_START:
        return [{
            "status": "ok",
            "applicable": False,
            "rows": 0,
            "expected_bars_per_day": MINUTE60_BARS_PER_DAY,
            "missing_days": [],
            "incomplete_days": {},
            "excess_days": {},
            "note": (
                f"窗口早于指数 60 分钟线窗口下界 {MINUTE60_WINDOW_START}，本段不适用"
            ),
        }]
    effective_start = max(start_d, MINUTE60_WINDOW_START)
    calendar = trading_days_between(effective_start, end_d)
    entries: list[dict] = []
    for code, name in MAJOR_INDICES:
        grouped = select_index_minute60_days(conn, code, effective_start, end_d)
        daily_by_date = {
            row["trade_date"]: row
            for row in select_index_daily(conn, code, effective_start, end_d)
        }
        sources: set[str] = set()
        missing_days: list[str] = []
        incomplete: dict[str, list[str]] = {}
        missing_bars: dict[str, list[str]] = {}
        amount_missing_days: list[str] = []
        rows_count = 0
        dates: list[str] = []
        for day in calendar:
            bars = grouped.get(day, [])
            if not bars:
                missing_days.append(day)
                continue
            rows_count += len(bars)
            dates.append(day)
            day_sources = {
                str(bar.get("source")) for bar in bars if bar.get("source")
            }
            sources.update(day_sources)
            source = "tencent" if day_sources == {"tencent"} else "sina"
            report = validate_index_minute60_day(
                day, bars, daily_by_date.get(day), source=source
            )
            if report.get("amount_missing"):
                amount_missing_days.append(day)
            if not report["ok"]:
                incomplete[day] = list(report["issues"])
                if report.get("missing_bar_times"):
                    missing_bars[day] = list(report["missing_bar_times"])
        extra_days = sorted(set(grouped) - set(calendar))
        if extra_days:
            for day in extra_days:
                incomplete[day] = ["outside_calendar"]
                rows_count += len(grouped[day])
        complete = not missing_days and not incomplete
        entries.append({
            "code": code,
            "name": name,
            "rows": rows_count,
            "first_date": min(dates) if dates else None,
            "last_date": max(dates) if dates else None,
            "expected_bars_per_day": MINUTE60_BARS_PER_DAY,
            "missing_days": missing_days,
            "incomplete_days": incomplete,
            "missing_bar_times": missing_bars,
            "amount_missing_days": amount_missing_days,
            "sources": sorted(sources),
            "status": "ok" if complete else "gap",
            "coverage": "complete" if complete else "partial",
            "applicable": True,
            "window": {"start": effective_start, "end": end_d},
            "note": (
                "指数 60m 判据=每交易日恒 4 根标准时刻（10:30/11:30/14:00/15:00，"
                "无停牌豁免）+ 与 index_daily 量/额对拍；Tencent 回退行 "
                "amount=NULL 单列 amount_missing_days，不伪造金额"
            ),
        })
    return entries


def _minute60_section(conn, stock_codes: Sequence[str], start_d: str, end_d: str) -> list[dict]:
    if end_d < MINUTE60_WINDOW_START:
        return [{
            "status": "ok", "applicable": False, "rows": 0,
            "expected_bars_per_day": MINUTE60_BARS_PER_DAY,
            "missing_days": [], "incomplete_days": {}, "excess_days": {},
            "note": f"窗口早于 60 分钟线窗口下界 {MINUTE60_WINDOW_START}，本段不适用",
        }]
    effective_start = max(start_d, MINUTE60_WINDOW_START)
    calendar = trading_days_between(effective_start, end_d)
    entries: list[dict] = []
    for code in stock_codes:
        if is_bse_code(code):
            continue
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date, bar_time FROM stock_minute60_qfq"
                " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s"
                " ORDER BY trade_date, bar_time",
                (code, effective_start, end_d),
            )
            day_bars: dict[str, list[str]] = {}
            for day, bar_time in cur.fetchall():
                day_bars.setdefault(str(day), []).append(str(bar_time))
            cur.execute(
                "SELECT count(*), min(trade_date), max(trade_date)"
                " FROM stock_minute60_qfq"
                " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s",
                (code, effective_start, end_d),
            )
            rows, first_date, last_date = cur.fetchone()
            cur.execute(
                "SELECT DISTINCT adjustment_status FROM stock_minute60_qfq"
                " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s"
                " AND adjustment_status IS NOT NULL",
                (code, effective_start, end_d),
            )
            pending = sorted(str(row[0]) for row in cur.fetchall())
            cur.execute(
                "SELECT trade_date FROM stock_daily_qfq"
                " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s"
                " AND tradestatus = 0",
                (code, effective_start, end_d),
            )
            suspended_days = sorted(str(row[0]) for row in cur.fetchall())
        check = minute60_bar_time_completeness(
            day_bars, calendar, suspended_days=suspended_days
        )
        entry = {
            "code": code,
            "rows": int(rows or 0),
            "first_date": first_date,
            "last_date": last_date,
            "expected_bars_per_day": MINUTE60_BARS_PER_DAY,
            "suspended_no_row_days": check["suspended_no_row_days"],
            "missing_days": check["missing_days"],
            "incomplete_days": check["incomplete_days"],
            "excess_days": check["excess_days"],
            "missing_bars": check["missing_bars"],
            "unexpected_bars": check["unexpected_bars"],
            "duplicate_bars": check["duplicate_bars"],
            "invalid_bar_times": check["invalid_bar_times"],
            "status": "ok" if check["complete"] and not pending else "gap",
            "coverage": "complete" if check["complete"] else "partial",
            "window": {"start": effective_start, "end": end_d},
            "note": (
                "完整性判据=有 bar 交易日 4 根且 bar 时刻为 4 个标准收盘后缀"
                "（10:30/11:30/14:00/15:00）；停牌日（stock_daily_qfq"
                " tradestatus=0 确认）上游存在 0 行或返回 bar 双形态（ADR 0030"
                " §2.4，#346 P8 / #372 实测），0 行停牌日不计缺口并单列"
                " suspended_no_row_days，有 bar 仍照常校验；核验对象"
                " stock_minute60_qfq 读模型（#451：上游 adjustflag=2 初始化 +"
                " 前向事件重锚；停牌日 tradestatus 取自 stock_daily_qfq）"
            ),
        }
        if pending:
            entry["coverage"] = "partial"
            entry["adjustment_pending"] = True
            entry["pending_reasons"] = pending
            entry["note"] += "；存在 adjustment_status pending 行，不判 complete"
        entries.append(entry)
    return entries


def _weekly_section(conn, stock_codes: Sequence[str], start_d: str, end_d: str) -> list[dict]:
    if end_d < WEEKLY_WINDOW_START:
        return [{
            "status": "ok", "applicable": False, "rows": 0,
            "expected_rows_per_week": 1,
            "missing_weeks": [], "duplicate_weeks": {},
            "note": f"窗口早于周线窗口下界 {WEEKLY_WINDOW_START}，本段不适用",
        }]
    effective_start = max(start_d, WEEKLY_WINDOW_START)
    expected_weeks = expected_weekly_weeks(effective_start, end_d)
    entries: list[dict] = []
    for code in stock_codes:
        if is_bse_code(code):
            continue
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date, adjustment_status FROM stock_weekly_qfq"
                " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s"
                " ORDER BY trade_date",
                (code, effective_start, end_d),
            )
            rows = cur.fetchall()
            cur.execute(
                "SELECT DISTINCT adjustment_status FROM stock_daily_qfq"
                " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s"
                " AND adjustment_status IS NOT NULL ORDER BY adjustment_status",
                (code, WEEKLY_WINDOW_START, end_d),
            )
            daily_pending = [str(row[0]) for row in cur.fetchall()]
            cur.execute(
                "SELECT min(trade_date) FROM stock_daily_qfq"
                " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s"
                " AND adjustflag=3",
                (code, WEEKLY_WINDOW_START, end_d),
            )
            mixed_row = cur.fetchone()
        mixed_trade_date = (
            str(mixed_row[0])
            if mixed_row is not None and mixed_row[0] is not None
            else None
        )
        week_counts: dict[str, int] = {}
        pending: list[str] = []
        dates = [str(day) for day, _ in rows]
        for day, status in rows:
            week = _week_monday(str(day))
            week_counts[week] = week_counts.get(week, 0) + 1
            if status is not None:
                pending.append(str(status))
        check = weekly_row_completeness(week_counts, expected_weeks)
        pending_reasons = sorted(set(pending) | set(daily_pending))
        entry = {
            "code": code,
            "rows": len(dates),
            "first_date": dates[0] if dates else None,
            "last_date": dates[-1] if dates else None,
            "expected_rows_per_week": 1,
            "expected_weeks": len(expected_weeks),
            "missing_weeks": check["missing_weeks"],
            "duplicate_weeks": check["duplicate_weeks"],
            "status": "ok" if check["complete"] and not pending_reasons else "gap",
            "coverage": "complete" if check["complete"] else "partial",
            "window": {"start": effective_start, "end": end_d},
            "note": (
                "完整性判据=每自然周 1 行（ISO 周，按 trade_date 所在周归类；"
                "trade_date=周内最后有日线行交易日，ADR 0030 §3）"
            ),
        }
        if pending_reasons:
            entry["coverage"] = "partial"
            entry["adjustment_pending"] = True
            entry["pending_reasons"] = pending_reasons
            entry["daily_adjustment_pending"] = sorted(set(daily_pending))
            entry["note"] += (
                "；周线行或底层日线存在 adjustment_status pending，不判 complete"
            )
        if mixed_trade_date is not None:
            entry["mixed_isolated"] = True
            entry["mixed_trade_date"] = mixed_trade_date
            entry["status"] = "ok"
            entry["coverage"] = "not_applicable"
            entry["applicable"] = False
            entry["missing_weeks"] = []
            entry["note"] += (
                "；底层日线窗口含 adjustflag=3 混合隔离行，全本地自算不派生周线（不适用，#380）"
            )
        entries.append(entry)
    return entries


def verify_history_coverage(
    start: str, end: str, adj: str = "qfq",
    sections: Sequence[str] | None = None,
) -> dict:
    """按交易日历核验固定 qfq/raw 与（可选）多频率子段覆盖。

    默认 `COVERAGE_SECTIONS` 保持既有七段不变；`stock_minute60` /
    `stock_weekly` 为 #367 新增的可选子段（需显式 `sections=`）：60 分钟线
    判据=有 bar 交易日 4 根标准收盘时刻（确认停牌日 0 行不计缺口、单列
    `suspended_no_row_days`；有 bar 仍校验），周线判据=每自然周 1 行。
    """
    tool = "verify_history_coverage"
    params: dict = {"start": start, "end": end, "adj": adj}
    wanted = list(sections) if sections is not None else list(COVERAGE_SECTIONS)
    if sections is not None:
        params["sections"] = wanted
    unknown = [name for name in wanted if name not in ALL_COVERAGE_SECTIONS]
    if unknown or not wanted:
        return _error(
            tool, params,
            f"未知 sections: {', '.join(unknown) or '(空)'}"
            f"（可选: {', '.join(ALL_COVERAGE_SECTIONS)}）",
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
        minute60_cov = (
            _minute60_section(conn, stock_codes, start_d, end_d)
            if "stock_minute60" in wanted else None
        )
        weekly_cov = (
            _weekly_section(conn, stock_codes, start_d, end_d)
            if "stock_weekly" in wanted else None
        )
        index_minute60_cov = (
            _index_minute60_section(conn, start_d, end_d)
            if "index_minute60" in wanted else None
        )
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
    if minute60_cov is not None:
        all_sections["stock_minute60"] = minute60_cov
    if weekly_cov is not None:
        all_sections["stock_weekly"] = weekly_cov
    if index_minute60_cov is not None:
        all_sections["index_minute60"] = index_minute60_cov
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
