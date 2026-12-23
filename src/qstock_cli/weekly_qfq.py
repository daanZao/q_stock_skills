"""周线前复权读模型的全本地自算写入链（#380；原 #366 双来源由本票收口，ADR 0030 §3）。

周线只从已重锚的本地 `stock_daily_qfq` 按「股票 × 自然周（周一起）」聚合派生
（`value_origin='local_derived'`），**不再使用上游周线来源 B**，所有写路径 0 上游
请求、0 租约（上游周线实测存在跨年假期短周缺行与 O/H/L/量区间混拼，见 #373 D1）。

- 干净票（分类窗口 `20120101` 起无 `adjustflag=3`、`adjustment_status` 为空）→
  本地聚合：`trade_date` = 该周最后一个有日线行的交易日；`open` = 首日 open、
  `high` = max、`low` = min、`close` = 末日 close；`volume`/`amount` 求和；
  `turnover_rate` 整周零成交为 0、否则对非 NULL 日换手率求和；`change_percent`
  = `(末日 close − 首日 preclose) / 首日 preclose × 100`（首日 preclose 空/0 → NULL）；
  `qfq_anchor_date` 取输入窗口日线 `max(qfq_anchor_date)`。
- 混合隔离票（窗口内存在 `adjustflag=3`）→ **不派生、不请求上游周线**，返回
  `blocked`（`error_kind='mixed_isolated_no_weekly'`）并披露，待日线洗纯后再本地重算。
- `adjustment_status` pending 票 → 不派生新行，返回 `pending_blocked`，既有
  `local_derived` 周线行同步标代表 pending 状态（恢复干净后重算回 NULL）。
- 除权同步：日线事件重锚改变 `stock_daily_qfq` 后，对受影响票历史已完成周线重新
  聚合（`sync_weekly_after_daily_increment`），不对周线整根乘因子。

写库约定：
- `source` / `value_origin` 恒 `'local_derived'`。
- 每股单事务持 `qfq_stock:{code}` 咨询锁，成功后追加一条 `collection_log`
  （`section='stock_weekly_qfq'`）审计记录。
- 删/写窗口按周行 `trade_date` 落在 `[start, end]`；日线输入起点默认回退到 `start`
  所在自然周周一（显式 `derive_start` 亦对齐周一），避免边界半周输入。
"""

from __future__ import annotations

import json
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from qstock_core.domain.codes import is_bse_code
from qstock_core.runtime.db import connect
from qstock_core.runtime.runtime_policy import is_production_enabled
from qstock_core.utils.dates import (
    holiday_calendar_covers,
    is_trading_day,
    normalize_date,
    today_str,
)

from .ddl import ensure_schema
from .ledger import record_collection
from .qfq_backfill import (
    REFRESH_TOOL,
    _is_test_database,
    database_name,
    lock_qfq_stock,
    resolve_end,
)

WEEKLY_FREQUENCY = "w"
_UTC = timezone.utc
# 单调时钟接缝（测试注入 fake 时钟；生产 = time.monotonic）。
_monotonic = time.monotonic

# 周线窗口与 stock_daily_qfq 可用窗口同窗（ADR 0030 §1 / spec #354 §1）。
WEEKLY_DEFAULT_START = "20120101"
SECTION = "stock_weekly_qfq"

SOURCE_LOCAL_DERIVED = "local_derived"

STAGE_REFRESH = "weekly_refresh"
STAGE_LOCAL_DERIVED = "weekly_local_derived"
STAGE_LOCAL_BATCH = "weekly_local_derive"
STAGE_CATCHUP = "weekly_catchup"

COLUMNS = (
    "stock_code", "trade_date", "open", "high", "low", "close", "preclose",
    "volume", "amount", "adjustflag", "turnover_rate", "change_percent",
    "tradestatus", "is_st", "source", "value_origin", "qfq_anchor_date",
    "adjustment_status",
)

_CLASSIFY_SQL = (
    "SELECT count(*),"
    " count(*) FILTER (WHERE adjustflag=3),"
    " count(*) FILTER (WHERE adjustment_status IS NOT NULL),"
    " max(qfq_anchor_date), min(trade_date), max(trade_date)"
    " FROM stock_daily_qfq"
    " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s"
)

_CLASSIFY_BATCH_SQL = (
    "SELECT stock_code, count(*),"
    " count(*) FILTER (WHERE adjustflag=3),"
    " count(*) FILTER (WHERE adjustment_status IS NOT NULL),"
    " max(qfq_anchor_date), min(trade_date), max(trade_date)"
    " FROM stock_daily_qfq"
    " WHERE trade_date BETWEEN %s AND %s"
)

# 来源 A 聚合：自然周按 Postgres `date_trunc('week', ...)`（周一起）。
# 日线窗口 [derive_start, end] 供输入；输出只保留 max(trade_date) 落在
# [output_start, end] 的周（追赶场景避免半周边界周）；incomplete_end_week 时不写
# 截止日所在未收完自然周。参数顺序：
# (stock_code, derive_start, end, output_start, end, include_end_week, end)。
_DERIVED_SELECT = """
WITH daily AS (
    SELECT
        stock_code, trade_date, open, high, low, close, preclose,
        volume, amount, turnover_rate, qfq_anchor_date,
        date_trunc('week', to_date(trade_date, 'YYYYMMDD')) AS week_start
    FROM stock_daily_qfq
    WHERE stock_code = %s AND trade_date BETWEEN %s AND %s
),
grouped AS (
    SELECT
        stock_code,
        week_start,
        max(trade_date) AS trade_date,
        (array_agg(open ORDER BY trade_date ASC))[1] AS open,
        max(high) AS high,
        min(low) AS low,
        (array_agg(close ORDER BY trade_date DESC))[1] AS close,
        (array_agg(preclose ORDER BY trade_date ASC))[1] AS first_preclose,
        COALESCE(sum(volume), 0) AS volume,
        COALESCE(sum(amount), 0) AS amount,
        CASE
            WHEN COALESCE(sum(volume), 0) = 0 THEN 0::double precision
            ELSE sum(turnover_rate)
        END AS turnover_rate
    FROM daily
    GROUP BY stock_code, week_start
)
SELECT
    stock_code,
    trade_date,
    open,
    high,
    low,
    close,
    volume,
    amount,
    turnover_rate,
    CASE
        WHEN first_preclose IS NULL OR first_preclose = 0 THEN NULL
        ELSE ((close - first_preclose) / first_preclose * 100)::double precision
    END AS change_percent,
    window_anchor.qfq_anchor_date AS qfq_anchor_date
FROM grouped
CROSS JOIN (
    SELECT max(qfq_anchor_date) AS qfq_anchor_date FROM daily
) AS window_anchor
WHERE grouped.trade_date BETWEEN %s AND %s
AND (%s::boolean OR grouped.week_start <> date_trunc('week', to_date(%s, 'YYYYMMDD')))
ORDER BY trade_date
"""

_INSERT_DERIVED_SQL = (
    "INSERT INTO stock_weekly_qfq ("
    "stock_code, trade_date, open, high, low, close, preclose, volume, amount,"
    " adjustflag, turnover_rate, change_percent, tradestatus, is_st, source,"
    " value_origin, qfq_anchor_date, adjustment_status)"
    " SELECT stock_code, trade_date, open, high, low, close, NULL, volume,"
    " amount, 2, turnover_rate, change_percent, NULL, NULL, %s,"
    f" '{SOURCE_LOCAL_DERIVED}', qfq_anchor_date, NULL"
    f" FROM ({_DERIVED_SELECT}) AS derived"
    " ORDER BY trade_date"
    " RETURNING trade_date, qfq_anchor_date"
)


# --------------------------------------------------------------------- 分流

def _classification(
    stock_code: str,
    start: str,
    end: str,
    counts: tuple[Any, Any, Any, Any, Any, Any],
) -> dict:
    daily_rows, mixed_rows, pending_rows, anchor, first_date, last_date = counts
    daily = int(daily_rows or 0)
    mixed = int(mixed_rows or 0)
    pending = int(pending_rows or 0)
    if mixed > 0:
        state = "mixed_isolated"
    elif pending > 0:
        state = "pending"
    elif daily == 0:
        state = "no_daily_rows"
    else:
        state = "clean"
    return {
        "stock_code": stock_code,
        "window_start": start,
        "window_end": end,
        "daily_rows": daily,
        "mixed_rows": mixed,
        "pending_rows": pending,
        "state": state,
        "source_mode": (
            SOURCE_LOCAL_DERIVED if state == "clean" else None
        ),
        "daily_anchor": str(anchor) if anchor is not None else None,
        "first_daily_date": first_date,
        "last_daily_date": last_date,
    }


def _classify_cursor(
    cur, stock_code: str, start: str, end: str
) -> dict:
    cur.execute(_CLASSIFY_SQL, (stock_code, start, end))
    return _classification(stock_code, start, end, cur.fetchone())


def classify_daily_window(
    conn, stock_code: str, start: str, end: str
) -> dict:
    """单票窗口日线 qfq 分流结论（只读）：clean / mixed_isolated / pending /
    no_daily_rows；`source_mode` 给出来源 A/B 或 None（pending）。"""
    window_start = normalize_date(start)
    window_end = normalize_date(end)
    with conn.cursor() as cur:
        return _classify_cursor(cur, stock_code, window_start, window_end)


def classify_daily_windows(
    conn,
    *,
    codes: Sequence[str] | None = None,
    start: str = WEEKLY_DEFAULT_START,
    end: str = WEEKLY_DEFAULT_START,
) -> list[dict]:
    """窗口内全部（或指定）股票的日线 qfq 分流结论，按 stock_code 升序。"""
    window_start = normalize_date(start)
    window_end = normalize_date(end)
    requested: list[str] | None = None
    if codes is not None:
        requested = sorted({str(code).strip() for code in codes if str(code).strip()})
    with conn.cursor() as cur:
        if requested is not None:
            if not requested:
                return []
            cur.execute(
                "SELECT stock_code, count(*),"
                " count(*) FILTER (WHERE adjustflag=3),"
                " count(*) FILTER (WHERE adjustment_status IS NOT NULL),"
                " max(qfq_anchor_date), min(trade_date), max(trade_date)"
                " FROM stock_daily_qfq"
                " WHERE trade_date BETWEEN %s AND %s AND stock_code = ANY(%s)"
                " GROUP BY stock_code ORDER BY stock_code",
                (window_start, window_end, requested),
            )
        else:
            cur.execute(
                _CLASSIFY_BATCH_SQL + " GROUP BY stock_code ORDER BY stock_code",
                (window_start, window_end),
            )
        result = [
            _classification(row[0], window_start, window_end, row[1:])
            for row in cur.fetchall()
        ]
    if requested is not None:
        seen = {item["stock_code"] for item in result}
        for code in requested:
            if code not in seen:
                result.append(
                    _classification(
                        code, window_start, window_end, (0, 0, 0, None, None, None)
                    )
                )
        result.sort(key=lambda item: item["stock_code"])
    return result


# ------------------------------------------------------------- 来源 A（纯 SQL）

def _end_week_complete(conn, end_d: str) -> tuple[bool, str]:
    """截止日所在自然周是否已收完（之后到本周日无交易日）。

    交易日判定优先用库内实际观测（`index_daily` ∪ `stock_daily_qfq` ∪
    `stock_daily_raw` 在已知指数覆盖区间内的日期，避免单一指数断档把交易日误判成休市）；
    周末恒休优先判断；超出库内指数已知最大日期的前瞻日才使用公告休市表
    `dates.is_trading_day`，超出其覆盖年份时返回 `holiday_calendar_uncovered`。
    """
    day = datetime.strptime(end_d, "%Y%m%d").date()
    sunday = (day + timedelta(days=6 - day.weekday())).strftime("%Y%m%d")
    if end_d >= sunday:
        return True, "ok"
    with conn.cursor() as cur:
        cur.execute("SELECT max(trade_date) FROM index_daily")
        row = cur.fetchone()
        known_max = str(row[0]) if row and row[0] else None
        cur.execute(
            "SELECT DISTINCT trade_date FROM ("
            " SELECT trade_date FROM index_daily WHERE trade_date > %s AND trade_date <= %s"
            " UNION SELECT trade_date FROM stock_daily_qfq WHERE trade_date > %s AND trade_date <= %s"
            " UNION SELECT trade_date FROM stock_daily_raw WHERE trade_date > %s AND trade_date <= %s"
            ") AS observed_days",
            (end_d, sunday, end_d, sunday, end_d, sunday),
        )
        observed = {str(r[0]) for r in cur.fetchall()}
    cur_d = end_d
    while True:
        cur_day = datetime.strptime(cur_d, "%Y%m%d").date() + timedelta(days=1)
        cur_d = cur_day.strftime("%Y%m%d")
        if cur_d > sunday:
            break
        if cur_day.weekday() >= 5:
            continue  # 周末恒休，不依赖节假日表年份
        if cur_d in observed:
            return False, "week_in_progress"
        if known_max is not None and cur_d <= known_max:
            continue  # 已知覆盖区间内三张交易日表均无行 → 休市日
        if not holiday_calendar_covers(cur_d):
            return False, "holiday_calendar_uncovered"
        if is_trading_day(cur_d):
            return False, "week_in_progress"
    return True, "ok"


def _resolve_derive_input_start(
    output_start: str, derive_start: str | None
) -> str:
    """来源 A 日线输入起点统一对齐周一，避免首周只读半周。"""
    return _week_monday(
        normalize_date(derive_start) if derive_start else output_start
    )


def _normalize_weekly_codes(
    codes: Sequence[str] | None,
) -> list[str] | None:
    if codes is None:
        return None
    return sorted({str(c).strip() for c in codes if str(c).strip()})


def derive_weekly_rows(
    conn,
    stock_code: str,
    *,
    start: str,
    end: str | None = None,
    derive_start: str | None = None,
    now: datetime | None = None,
) -> list[dict]:
    """纯 SQL 读出单票的周线派生行（不写库）；不判分流、不触达上游。

    返回列：`stock_code, trade_date, open, high, low, close, volume, amount,
    turnover_rate, change_percent, qfq_anchor_date`（价格保持 Decimal）。
    """
    output_start = normalize_date(start)
    end_d = (
        resolve_end(end, now=now) if end is not None else today_str(now)
    )
    input_start = _resolve_derive_input_start(output_start, derive_start)
    columns = (
        "stock_code", "trade_date", "open", "high", "low", "close", "volume",
        "amount", "turnover_rate", "change_percent", "qfq_anchor_date",
    )
    include_end_week, _ = _end_week_complete(conn, end_d)
    with conn.cursor() as cur:
        cur.execute(
            _DERIVED_SELECT,
            (stock_code, input_start, end_d, output_start, end_d, include_end_week, end_d),
        )
        return [dict(zip(columns, row)) for row in cur.fetchall()]


def pick_pending_status(statuses: Sequence[str]) -> str:
    """从日线 pending 状态集合选一个 weekly 表 CHECK 允许的代表状态。"""
    values = [str(item) for item in statuses if item]
    if "reanchor_pending" in values:
        return "reanchor_pending"
    if "factor_unverified" in values:
        return "factor_unverified"
    return values[0] if values else "factor_unverified"


def _pending_statuses_cursor(
    cur, stock_code: str, start: str, end: str
) -> list[str]:
    cur.execute(
        "SELECT DISTINCT adjustment_status FROM stock_daily_qfq"
        " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s"
        " AND adjustment_status IS NOT NULL ORDER BY adjustment_status",
        (stock_code, start, end),
    )
    return [str(row[0]) for row in cur.fetchall()]


def _sync_pending_rows_cursor(
    cur, stock_code: str, statuses: Sequence[str]
) -> tuple[int, str | None]:
    """把既有本地派生周线行标为日线 pending 状态（不派生、不删除）；不提交。"""
    if not statuses:
        return 0, None
    status = pick_pending_status(statuses)
    cur.execute(
        "UPDATE stock_weekly_qfq SET adjustment_status=%s,"
        " updated_at=CURRENT_TIMESTAMP"
        " WHERE stock_code=%s AND value_origin=%s"
        " AND adjustment_status IS DISTINCT FROM %s",
        (status, stock_code, SOURCE_LOCAL_DERIVED, status),
    )
    return int(cur.rowcount), status


def sync_weekly_pending_status(
    conn,
    stock_code: str,
    *,
    start: str,
    end: str,
    statuses: Sequence[str] | None = None,
) -> tuple[int, str | None]:
    """独立事务：读取日线 pending 并更新既有本地派生周线行状态（每股锁）。"""
    with conn:
        with conn.cursor() as cur:
            lock_qfq_stock(cur, stock_code)
            resolved = (
                list(statuses) if statuses is not None
                else _pending_statuses_cursor(cur, stock_code, start, end)
            )
            return _sync_pending_rows_cursor(cur, stock_code, resolved)


def _blocked_local(
    classification: dict,
    *,
    stock_code: str,
    start: str,
    end: str,
    error_kind: str,
    disclosure: str,
) -> dict:
    return {
        "ok": False,
        "status": "blocked",
        "stage": STAGE_REFRESH,
        "job": REFRESH_TOOL,
        "frequency": WEEKLY_FREQUENCY,
        "stock_code": stock_code,
        "start": start,
        "end": end,
        "value_origin": None,
        "source_mode": None,
        "rows_written": 0,
        "rows_deleted": 0,
        "requests": 0,
        "error_kind": error_kind,
        "error": disclosure,
        "disclosure": [disclosure],
        "classification": classification,
    }


def derive_weekly_for_stock(
    conn,
    stock_code: str,
    *,
    start: str,
    end: str,
    derive_start: str | None = None,
    source: str = SOURCE_LOCAL_DERIVED,
) -> dict:
    """来源 A：对干净票在单事务内替换 `[start, end]` 的周线派生行。

    非干净票不派生、不写，返回结构化 blocked：`pending` → `pending_blocked`；
    `mixed_isolated` → `mixed_isolated_no_weekly`（全本地自算不走上游）；
    `no_daily_rows` → `no_daily_rows`。写库异常回滚后上抛（由调用方结构化）。
    """
    output_start = normalize_date(start)
    end_d = normalize_date(end)
    input_start = _resolve_derive_input_start(output_start, derive_start)
    classify_start = min(input_start, WEEKLY_DEFAULT_START)
    dates: list[str] = []
    deleted = 0
    with conn:
        with conn.cursor() as cur:
            lock_qfq_stock(cur, stock_code)
            classification = _classify_cursor(
                cur, stock_code, classify_start, end_d
            )
            if classification["state"] == "mixed_isolated":
                return _blocked_local(
                    classification, stock_code=stock_code,
                    start=output_start, end=end_d,
                    error_kind="mixed_isolated_no_weekly",
                    disclosure=(
                        "日线窗口含 adjustflag=3 混合隔离行；周线全本地自算（#380），"
                        "混合隔离票不派生也不请求上游周线，待日线洗纯后重算"
                    ),
                )
            if classification["state"] == "pending":
                statuses = _pending_statuses_cursor(
                    cur, stock_code, classify_start, end_d
                )
                updated, pending_status = _sync_pending_rows_cursor(
                    cur, stock_code, statuses
                )
                blocked = _blocked_local(
                    classification, stock_code=stock_code,
                    start=output_start, end=end_d,
                    error_kind="pending_blocked",
                    disclosure=(
                        "日线 qfq 存在 adjustment_status pending，"
                        "周线不派生、不新增行；既有本地派生行同步标 pending"
                    ),
                )
                blocked["pending_status_updates"] = updated
                blocked["pending_status"] = pending_status
                return blocked
            if classification["state"] == "no_daily_rows":
                return _blocked_local(
                    classification, stock_code=stock_code,
                    start=output_start, end=end_d,
                    error_kind="no_daily_rows",
                    disclosure="窗口内无 stock_daily_qfq 日线行，无法分流/派生",
                )
            cur.execute(
                "SELECT 1 FROM stock_daily_qfq"
                " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s LIMIT 1",
                (stock_code, input_start, end_d),
            )
            if cur.fetchone() is None:
                return _blocked_local(
                    {**classification, "state": "no_daily_rows", "source_mode": None},
                    stock_code=stock_code, start=output_start, end=end_d,
                    error_kind="no_daily_rows",
                    disclosure=(
                        "派生输入窗口内无 stock_daily_qfq 日线行，不做本地派生"
                    ),
                )
            cur.execute(
                "DELETE FROM stock_weekly_qfq"
                " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s",
                (stock_code, output_start, end_d),
            )
            deleted = cur.rowcount
            include_end_week, _ = _end_week_complete(conn, end_d)
            cur.execute(
                _INSERT_DERIVED_SQL,
                (
                    source, stock_code, input_start, end_d, output_start, end_d,
                    include_end_week, end_d,
                ),
            )
            inserted = cur.fetchall()
            dates = [str(row[0]) for row in inserted]
            result_anchor = (
                str(inserted[0][1])
                if inserted and inserted[0][1] is not None
                else classification["daily_anchor"]
            )
    if dates:
        record_collection(
            conn,
            trade_date=dates[-1],
            section=SECTION,
            status="ok",
            source=source,
            rows=len(dates),
            detail=(
                f"weekly local_derived code={stock_code}"
                f" {output_start}~{end_d} weeks={len(dates)}"
                f" anchor={result_anchor}"
            ),
        )
    return {
        "ok": True,
        "status": "ok",
        "stage": STAGE_LOCAL_DERIVED,
        "job": REFRESH_TOOL,
        "frequency": WEEKLY_FREQUENCY,
        "value_origin": SOURCE_LOCAL_DERIVED,
        "source_mode": SOURCE_LOCAL_DERIVED,
        "stock_code": stock_code,
        "source": source,
        "start": output_start,
        "derive_start": input_start,
        "excluded_incomplete_end_week": not include_end_week,
        "end": end_d,
        "rows_written": len(dates),
        "rows_deleted": int(deleted),
        "trade_dates": dates,
        "first_date": dates[0] if dates else None,
        "last_date": dates[-1] if dates else None,
        "qfq_anchor_date": result_anchor,
        "daily_state": classification["state"],
        "classification": classification,
        "requests": 0,
        "pages": 0,
        "disclosure": [
            "周线本地自算（local_derived）：由 stock_daily_qfq 本地 SQL 聚合派生"
            "（0 上游请求）；换手率求和与区间涨跌幅为本地计算口径"
        ],
    }


# ------------------------------------------------------- 本地批量重算（全本地自算）

def recompute_weekly_from_daily(
    conn,
    *,
    codes: Sequence[str] | None = None,
    start: str = WEEKLY_DEFAULT_START,
    end: str | None = None,
    derive_start: str | None = None,
    classify_start: str | None = None,
    now: datetime | None = None,
    progress: Callable[[dict], None] | None = None,
    max_runtime_seconds: int | None = None,
) -> dict:
    """批量纯 SQL 本地重算干净票的周线（0 上游请求，混合/pending 只披露不写）。

    混合隔离票不派生（全本地自算不走上游，披露 mixed_codes）；pending 票不新增
    周线行，但会同步其既有 `local_derived` 周线行的 `adjustment_status`。
    `derive_start` 给出跨边界周的日线输入起点，缺省回退到 `start` 所在自然周周一，
    删/写窗口仍按周行 `trade_date` 落在 `[start, end]`。`classify_start` 给出分流
    判据起点，缺省为周线全窗下界 `20120101`（或更早的 input_start）；显式值也会被
    约束到不晚于 `20120101`，窗口切片不得把历史混合隔离票误判为干净票。
    `max_runtime_seconds` 在每只票之间检查，到期后完成当前票并停止，返回
    `stopped="runtime"`/`stop_reason="max_runtime_seconds"` 与剩余票列表。
    """
    output_start = normalize_date(start)
    end_d = resolve_end(end, now=now) if end is not None else today_str(now)
    input_start = _resolve_derive_input_start(output_start, derive_start)
    classify_window_start = (
        min(normalize_date(classify_start), WEEKLY_DEFAULT_START)
        if classify_start
        else min(input_start, WEEKLY_DEFAULT_START)
    )
    started = _monotonic()
    if output_start > end_d:
        return {
            "status": "error",
            "stage": STAGE_LOCAL_BATCH,
            "frequency": WEEKLY_FREQUENCY,
            "error": f"start({output_start}) 晚于 end({end_d})",
            "error_kind": "invalid_window",
            "requests": 0,
            "rows_written": 0,
            "rows_deleted": 0,
            "stocks_written": 0,
            "failures": [],
        }
    requested_codes = _normalize_weekly_codes(codes)
    with conn.cursor() as cur:
        if requested_codes is not None:
            if not requested_codes:
                candidates: list[str] = []
            else:
                cur.execute(
                    "SELECT DISTINCT stock_code FROM stock_daily_qfq"
                    " WHERE trade_date BETWEEN %s AND %s"
                    " AND stock_code = ANY(%s) ORDER BY stock_code",
                    (input_start, end_d, requested_codes),
                )
                candidates = sorted(
                    set(row[0] for row in cur.fetchall()) | set(requested_codes)
                )
        else:
            cur.execute(
                "SELECT DISTINCT stock_code FROM stock_daily_qfq"
                " WHERE trade_date BETWEEN %s AND %s ORDER BY stock_code",
                (input_start, end_d),
            )
            candidates = [row[0] for row in cur.fetchall()]
    classifications = classify_daily_windows(
        conn, codes=candidates, start=classify_window_start, end=end_d,
    )
    counts = {"clean": 0, "mixed_isolated": 0, "pending": 0, "no_daily_rows": 0}
    mixed_codes: list[dict] = []
    pending_codes: list[dict] = []
    no_daily_codes: list[str] = []
    clean_codes: list[str] = []
    for item in classifications:
        counts[item["state"]] = counts.get(item["state"], 0) + 1
        if item["state"] == "mixed_isolated":
            mixed_codes.append({
                "stock_code": item["stock_code"],
                "mixed_rows": item["mixed_rows"],
            })
        elif item["state"] == "pending":
            pending_codes.append({
                "stock_code": item["stock_code"],
                "pending_rows": item["pending_rows"],
            })
        elif item["state"] == "no_daily_rows":
            no_daily_codes.append(item["stock_code"])
        else:
            clean_codes.append(item["stock_code"])

    derived: list[dict] = []
    failures: list[dict] = []
    rows_written = 0
    rows_deleted = 0
    pending_status_updates = 0
    stopped: str | None = None
    stop_reason: str | None = None
    stopped_at: str | None = None
    pending_remaining: list[str] = []
    clean_remaining: list[str] = []
    for index, item in enumerate(pending_codes):
        stock_code = item["stock_code"]
        if (
            max_runtime_seconds is not None
            and _monotonic() - started >= max_runtime_seconds
        ):
            stopped = "runtime"
            stop_reason = "max_runtime_seconds"
            stopped_at = stock_code
            pending_remaining = [
                p["stock_code"] for p in pending_codes[index:]
            ]
            break
        try:
            updated, pending_status = sync_weekly_pending_status(
                conn, stock_code, start=classify_window_start, end=end_d
            )
        except Exception as exc:  # noqa: BLE001 - 单票失败隔离
            failures.append({
                "stock_code": stock_code,
                "stage": "pending_status",
                "error_kind": "unexpected",
                "error": f"{type(exc).__name__}: {exc}",
            })
            continue
        pending_status_updates += updated
        item["adjustment_status"] = pending_status
        item["rows_updated"] = updated

    total = len(clean_codes)
    for index, stock_code in enumerate(clean_codes, 1):
        if stopped is not None:
            clean_remaining = clean_codes[index - 1:]
            break
        if (
            max_runtime_seconds is not None
            and _monotonic() - started >= max_runtime_seconds
        ):
            stopped = "runtime"
            stop_reason = "max_runtime_seconds"
            stopped_at = stock_code
            clean_remaining = clean_codes[index - 1:]
            break
        try:
            result = derive_weekly_for_stock(
                conn, stock_code, start=output_start, end=end_d,
                derive_start=input_start,
            )
        except Exception as exc:  # noqa: BLE001 - 单票失败隔离
            failures.append({
                "stock_code": stock_code,
                "stage": "deriving",
                "error_kind": "unexpected",
                "error": f"{type(exc).__name__}: {exc}",
            })
            continue
        if not result["ok"]:
            failures.append({
                "stock_code": stock_code,
                "stage": result.get("stage") or STAGE_LOCAL_BATCH,
                "error_kind": result.get("error_kind") or "blocked",
                "error": result.get("error") or "",
            })
            continue
        rows_written += int(result["rows_written"])
        rows_deleted += int(result["rows_deleted"])
        if result["rows_written"]:
            derived.append({
                "stock_code": stock_code,
                "rows_written": result["rows_written"],
                "first_date": result["first_date"],
                "last_date": result["last_date"],
                "qfq_anchor_date": result["qfq_anchor_date"],
            })
        if progress is not None:
            progress({
                "index": index,
                "total": total,
                "stock_code": stock_code,
                "rows_written": result["rows_written"],
            })

    remaining_codes = pending_remaining + clean_remaining
    disclosure = [
        "周线周线本地计算口径（换手率求和 / 区间涨跌幅公式），"
        "不声称与上游周线恒等（#346 仅 7 个非假期周样本）"
    ]
    if mixed_codes:
        disclosure.append(
            f"{len(mixed_codes)} 只混合隔离票（窗口含 adjustflag=3）不派生；"
            "全本地自算（#380）不请求上游周线；待日线洗纯后本地重算"
        )
    if pending_codes:
        disclosure.append(
            f"{len(pending_codes)} 只日线 pending 票不派生、不新增行；"
            f"既有本地派生行同步标 pending（更新 {pending_status_updates} 行）"
        )
    if no_daily_codes:
        disclosure.append(f"{len(no_daily_codes)} 只窗口内无日线行，未派生")
    if stopped == "runtime":
        disclosure.append(
            f"达到 --max-runtime-seconds={max_runtime_seconds}，在"
            f" {stopped_at} 前停止；剩余 {len(remaining_codes)} 只未处理，"
            "可幂等重算续跑"
        )
    if failures:
        status = "partial_error" if (derived or rows_written) else "error"
    elif stopped == "runtime":
        status = "partial"
    else:
        status = "ok"
    return {
        "status": status,
        "stage": STAGE_LOCAL_BATCH,
        "frequency": WEEKLY_FREQUENCY,
        "start": output_start,
        "derive_start": input_start,
        "classify_start": classify_window_start,
        "end": end_d,
        "value_origin": SOURCE_LOCAL_DERIVED,
        "requests": 0,
        "rows_written": rows_written,
        "rows_deleted": rows_deleted,
        "stocks_written": len(derived),
        "pending_status_updates": pending_status_updates,
        "classified": counts,
        "derived": derived,
        "mixed_codes": mixed_codes,
        "pending_codes": pending_codes,
        "no_daily_codes": no_daily_codes,
        "failures": failures,
        "stopped": stopped,
        "stop_reason": stop_reason,
        "stopped_at": stopped_at,
        "limited": stopped == "runtime",
        "remaining_codes": remaining_codes,
        "max_runtime_seconds": max_runtime_seconds,
        "disclosure": disclosure,
    }


def _day_before(yyyymmdd: str) -> str:
    return (
        datetime.strptime(yyyymmdd, "%Y%m%d").date() - timedelta(days=1)
    ).strftime("%Y%m%d")


def sync_weekly_after_daily_increment(
    conn,
    target_trade_date: str,
    *,
    history_changed_codes: Sequence[str] | None = None,
    now: datetime | None = None,
) -> dict:
    """日线 qfq 增量与事件重锚完成后的纯本地周线同步（#380，0 上游请求）。

    1. `history_changed_codes`（历史重锚、全窗刷新恢复或新初始化的票）：用当前已重锚
       `stock_daily_qfq` 重算 `< 本周周一` 的已完成历史周线（幂等覆盖最早受影响周到前周）。
    2. 本周是否收完严格按目标日 `target` 的交易日历判定；未收完时不写本周新行，且只清理
       `history_changed_codes` 内、`trade_date <= target` 的残留 `local_derived` 行（绝不碰
       其他票或 `trade_date > target` 的有效周行，兼容历史乱序回补）；收完时聚合本周日线到达
       `target` 的票，其余截至目标日有历史但未达目标日的票列入 `skipped_missing_target_day`。
    3. 逐票失败不被吞掉：汇总 `recompute_weekly_from_daily` 的 failures，顶层与本周子段
       如实返回 `partial_error`，并写一条汇总级 `collection_log`（ok/error 词表）。
    """
    target_d = normalize_date(target_trade_date)
    week_monday = _week_monday(target_d)
    hist_codes = sorted({
        str(c).strip() for c in (history_changed_codes or []) if str(c).strip()
    })
    hist_end = _day_before(week_monday)
    history_out: dict[str, Any] | None = None
    history_failures: list[dict] = []
    history_rows = 0
    if hist_codes and hist_end >= WEEKLY_DEFAULT_START:
        history_out = recompute_weekly_from_daily(
            conn, codes=hist_codes, start=WEEKLY_DEFAULT_START, end=hist_end,
            derive_start=WEEKLY_DEFAULT_START, now=now,
        )
        history_rows = int(history_out["rows_written"])
        history_failures = list(history_out.get("failures") or [])

    complete, reason = _end_week_complete(conn, target_d)
    current_failures: list[dict] = []
    deleted_stale = 0
    missing_target: list[str] = []
    mixed_codes: list[dict] = []
    pending_codes: list[dict] = []
    if not complete:
        if hist_codes:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM stock_weekly_qfq"
                        " WHERE stock_code = ANY(%s)"
                        " AND trade_date BETWEEN %s AND %s AND value_origin=%s",
                        (hist_codes, week_monday, target_d, SOURCE_LOCAL_DERIVED),
                    )
                    deleted_stale = int(cur.rowcount or 0)
        current_out: dict[str, Any] = {
            "status": "skipped", "reason": reason,
            "rows_written": 0, "stocks_written": 0,
            "deleted_stale_rows": deleted_stale,
            "skipped_missing_target_day": [],
            "failures": [],
        }
    else:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT stock_code, max(trade_date) FROM stock_daily_qfq"
                " WHERE trade_date <= %s GROUP BY stock_code ORDER BY stock_code",
                (target_d,),
            )
            rows = cur.fetchall()
        ready_codes = [str(r[0]) for r in rows if str(r[1]) == target_d]
        missing_target = [str(r[0]) for r in rows if str(r[1]) < target_d]
        current_rows = 0
        current_stocks = 0
        current_status = "ok"
        if ready_codes:
            cur_summary = recompute_weekly_from_daily(
                conn, codes=ready_codes, start=week_monday, end=target_d,
                derive_start=week_monday, now=now,
            )
            current_rows = int(cur_summary["rows_written"])
            current_stocks = int(cur_summary["stocks_written"])
            current_status = str(cur_summary["status"])
            current_failures = list(cur_summary.get("failures") or [])
            mixed_codes = list(cur_summary.get("mixed_codes") or [])
            pending_codes = list(cur_summary.get("pending_codes") or [])
        current_out = {
            "status": current_status, "reason": "week_closed",
            "rows_written": current_rows, "stocks_written": current_stocks,
            "deleted_stale_rows": 0,
            "skipped_missing_target_day": missing_target,
            "skipped_missing_target_day_count": len(missing_target),
            "failures": current_failures,
        }

    all_failures = history_failures + current_failures
    overall_status = "ok" if not all_failures else "partial_error"
    disclosure = []
    if mixed_codes or (history_out and history_out.get("mixed_codes")):
        m_n = len(mixed_codes) + (len(history_out.get("mixed_codes") or []) if history_out else 0)
        disclosure.append(f"{m_n} 只次混合隔离票本地不派生（不走上游），详见 mixed_codes")
    if missing_target:
        disclosure.append(
            f"{len(missing_target)} 只截至目标日有日线历史但未达目标日，本周未写并披露"
        )
    if deleted_stale:
        disclosure.append(f"清理当前未收周残留 local_derived 行 {deleted_stale} 行")
    total_rows = history_rows + int(current_out["rows_written"])
    result = {
        "status": overall_status,
        "target_trade_date": target_d,
        "requests": 0,
        "history_changed_requested": len(hist_codes),
        "history": history_out,
        "current_week": current_out,
        "mixed_codes": mixed_codes,
        "pending_codes": pending_codes,
        "failures": all_failures,
        "disclosure": disclosure,
        "rows_written": total_rows,
    }
    record_collection(
        conn, trade_date=target_d, section=SECTION,
        status="ok" if overall_status == "ok" else "error",
        source=SOURCE_LOCAL_DERIVED, rows=total_rows,
        error_kind=None if overall_status == "ok" else "partial_failure",
        detail=(
            f"weekly_local_increment target={target_d} current={current_out['status']}"
            f" rows={total_rows} failures={len(all_failures)}"
            f" missing_target={len(missing_target)} deleted_stale={deleted_stale}"
        ),
    )
    return result


def _refresh_error(
    error: str, *, error_kind: str, stock_code: str | None = None,
    start: str | None = None, end: str | None = None,
) -> dict:
    return {
        "ok": False,
        "status": "error",
        "stage": STAGE_REFRESH,
        "job": REFRESH_TOOL,
        "frequency": WEEKLY_FREQUENCY,
        "stock_code": stock_code,
        "start": start,
        "end": end,
        "value_origin": None,
        "source_mode": None,
        "rows_written": 0,
        "requests": 0,
        "error": error,
        "error_kind": error_kind,
        "disclosure": [],
    }


def _write_summary(report_dir: str | None, payload: dict) -> None:
    if not report_dir:
        return
    path = Path(report_dir)
    path.mkdir(parents=True, exist_ok=True)
    (path / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )


def _backup_weekly_rows(
    conn, stock_code: str, backup_dir: str
) -> dict:
    """单票周线写前逻辑备份（#367：schema 2 `frequency='w'`，按票整体可还原）。"""
    from .qfq_backup import backup_frequency

    stamp = datetime.now(_UTC).strftime("%Y%m%dT%H%M%SZ")
    backup_path = Path(backup_dir) / (
        f"qfq_backup_w_{stock_code}_{stamp}.json.gz"
    )
    backup = backup_frequency(
        conn, backup_path, frequency=WEEKLY_FREQUENCY,
        stock_codes=[stock_code], run_id=None,
    )
    Path(backup_dir).mkdir(parents=True, exist_ok=True)
    (Path(backup_dir) / "backup.json").write_text(
        json.dumps(
            {**backup, "stock_code": stock_code, "frequency": WEEKLY_FREQUENCY},
            ensure_ascii=False, indent=2, default=str,
        ) + "\n",
        encoding="utf-8",
    )
    return backup


def _pending_statuses(
    conn, stock_code: str, start: str, end: str
) -> list[str]:
    with conn.cursor() as cur:
        return _pending_statuses_cursor(cur, stock_code, start, end)


def run_weekly_refresh(
    *,
    code: str,
    end: str | None = None,
    reason: str | None = None,
    start: str | None = None,
    report_dir: str | None = None,
    throttle: float | None = None,
    max_runtime_seconds: int | None = None,
    resume: bool = False,
    backup_dir: str | None = None,
    adapters: Sequence[Any] | None = None,
    now: datetime | None = None,
    budget_provider: Callable[[], dict | None] | None = None,
    progress: Callable[[dict], None] | None = None,
) -> dict:
    """`qfq-refresh --frequency w --code ...`：纯本地自算刷新（0 上游请求）。

    `backup_dir`（#367）：提供时在写库前用 schema 2 `frequency='w'` 备份该票
    `stock_weekly_qfq` 全部旧行并写 `backup.json`；备份失败零写入退出。
    `budget_provider` 仅为与 `run_qfq_refresh` 跨频率分派签名对齐保留，周线不做预算门控。
    """
    started = _monotonic()

    if resume:
        if not report_dir:
            return _refresh_error(
                "--resume 需要 --report-dir", error_kind="invalid_args"
            )
        summary_path = Path(report_dir) / "summary.json"
        if not summary_path.exists():
            return _refresh_error(
                f"resume 缺少运行工件: {summary_path}",
                error_kind="resume_manifest_required",
            )
        try:
            stored = json.loads(summary_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return _refresh_error(
                f"resume 工件不可读: {exc}", error_kind="resume_manifest_required"
            )
        if (
            not isinstance(stored, dict)
            or stored.get("frequency") != WEEKLY_FREQUENCY
        ):
            out = _refresh_error(
                "resume summary 不是周线刷新工件（frequency 非 w）",
                error_kind="resume_conflict",
            )
            out["resumed"] = False
            return out
        if stored.get("status") != "ok":
            return {
                **stored,
                "resumed": True,
                "error_kind": stored.get("error_kind") or "resume_not_completed",
                "error": "前次周线刷新未成功；单票刷新幂等无断点，请新建运行",
            }
        requested_code = str(code or "").strip()
        stored_code = str(stored.get("stock_code") or "").strip()
        requested_start = (
            normalize_date(start) if start else WEEKLY_DEFAULT_START
        )
        requested_end = normalize_date(end) if end is not None else None
        params = (
            stored.get("params")
            if isinstance(stored.get("params"), dict) else {}
        )
        identity_ok = (
            bool(stored_code)
            and (not requested_code or stored_code == requested_code)
            and (requested_end is None or stored.get("end") == requested_end)
            and (start is None or stored.get("start") == requested_start)
            and (not params or params.get("code") == stored_code)
        )
        if not identity_ok:
            out = _refresh_error(
                "resume summary 与请求的 frequency/stock_code/start/end 不一致；"
                "请核对报告目录或新建运行",
                error_kind="resume_conflict",
                stock_code=requested_code or stored_code or None,
            )
            out["resumed"] = False
            return out
        return {**stored, "resumed": True, "requests": 0}

    stock_code = str(code or "").strip()
    if not stock_code:
        return _refresh_error(
            "qfq-refresh --frequency w 必须提供 --code", error_kind="invalid_args"
        )
    if throttle is not None and (
        not math.isfinite(throttle) or throttle < 0
    ):
        return _refresh_error(
            "throttle 必须是有限的非负数", error_kind="invalid_args",
            stock_code=stock_code,
        )
    if is_bse_code(stock_code):
        return _refresh_error(
            f"baostock 不支持北交所代码 {stock_code}（4/8/9 开头）",
            error_kind="unsupported", stock_code=stock_code,
        )
    try:
        start_d = normalize_date(start) if start else WEEKLY_DEFAULT_START
        end_d = resolve_end(end, now=now) if end is not None else today_str(now)
        if start_d > end_d:
            raise ValueError(f"start({start_d}) 晚于 end({end_d})")
    except ValueError as exc:
        return _refresh_error(
            str(exc), error_kind="invalid_args", stock_code=stock_code
        )
    if (
        max_runtime_seconds is not None
        and _monotonic() - started >= max_runtime_seconds
    ):
        return {
            "ok": False,
            "status": "partial",
            "stage": "limited",
            "job": REFRESH_TOOL,
            "frequency": WEEKLY_FREQUENCY,
            "stock_code": stock_code,
            "start": start_d,
            "end": end_d,
            "value_origin": None,
            "source_mode": None,
            "rows_written": 0,
            "requests": 0,
            "stopped": "runtime",
            "stop_reason": "max_runtime_seconds",
            "max_runtime_seconds": max_runtime_seconds,
            "reason": reason,
            "resumed": False,
            "params": {
                "code": stock_code,
                "start": start_d,
                "end": end_d,
                "reason": reason,
                "frequency": WEEKLY_FREQUENCY,
                "max_runtime_seconds": max_runtime_seconds,
            },
            "error": "达到 --max-runtime-seconds，本轮未开始",
            "disclosure": [
                "达到 --max-runtime-seconds，本轮在开始前停止；可幂等重跑"
            ],
        }
    conn, err = connect()
    if err:
        return _refresh_error(
            err, error_kind="db_unavailable", stock_code=stock_code,
            start=start_d, end=end_d,
        )
    try:
        db = database_name(conn)
        if not _is_test_database(db) and not is_production_enabled():
            return _refresh_error(
                f"目标库 {db} 不是 qstock_test*，且未启用生产写；零上游、零写入退出",
                error_kind="production_disabled", stock_code=stock_code,
                start=start_d, end=end_d,
            )
        try:
            ensure_schema(conn)
        except Exception as exc:  # noqa: BLE001
            return _refresh_error(
                f"建表失败: {exc}", error_kind="schema_failed",
                stock_code=stock_code, start=start_d, end=end_d,
            )
        classify_start = min(start_d, WEEKLY_DEFAULT_START)
        classification = classify_daily_window(
            conn, stock_code, classify_start, end_d
        )
        state = classification["state"]
        if state == "pending":
            statuses = _pending_statuses(conn, stock_code, classify_start, end_d)
            updated_rows, pending_status = sync_weekly_pending_status(
                conn, stock_code, start=classify_start, end=end_d,
                statuses=statuses,
            )
            disclosure = (
                f"日线 qfq 存在 {classification['pending_rows']} 行"
                f" adjustment_status pending（{', '.join(statuses)}）；"
                "周线不派生、不新增行；既有本地派生行同步标 pending"
                f"（更新 {updated_rows} 行）"
            )
            result: dict[str, Any] = {
                "ok": False,
                "status": "blocked",
                "stage": STAGE_REFRESH,
                "job": REFRESH_TOOL,
                "frequency": WEEKLY_FREQUENCY,
                "stock_code": stock_code,
                "start": start_d,
                "end": end_d,
                "value_origin": None,
                "source_mode": None,
                "rows_written": 0,
                "requests": 0,
                "daily_state": state,
                "classification": classification,
                "pending_rows": classification["pending_rows"],
                "pending_statuses": statuses,
                "pending_status_updates": updated_rows,
                "pending_status": pending_status,
                "error": disclosure,
                "error_kind": "pending_blocked",
                "disclosure": [disclosure],
                "mixed_isolated": False,
            }
        elif state == "no_daily_rows":
            disclosure = "窗口内无 stock_daily_qfq 日线行，无法本地派生、不写"
            result = {
                "ok": False,
                "status": "error",
                "stage": STAGE_REFRESH,
                "job": REFRESH_TOOL,
                "frequency": WEEKLY_FREQUENCY,
                "stock_code": stock_code,
                "start": start_d,
                "end": end_d,
                "value_origin": None,
                "source_mode": None,
                "rows_written": 0,
                "requests": 0,
                "daily_state": state,
                "classification": classification,
                "error": disclosure,
                "error_kind": "no_daily_rows",
                "disclosure": [disclosure],
                "mixed_isolated": False,
            }
        elif state == "clean":
            backup_info = None
            if backup_dir:
                try:
                    backup_info = _backup_weekly_rows(
                        conn, stock_code, backup_dir
                    )
                except Exception as exc:  # noqa: BLE001 - 备份失败零写入退出
                    return _refresh_error(
                        f"周线写前备份失败: {type(exc).__name__}: {exc}",
                        error_kind="backup_failed", stock_code=stock_code,
                        start=start_d, end=end_d,
                    )
            result = derive_weekly_for_stock(
                conn, stock_code, start=start_d, end=end_d,
                source=SOURCE_LOCAL_DERIVED,
            )
            if backup_dir:
                result["backup"] = backup_info
        else:  # mixed_isolated → 全本地自算不派生、不请求上游周线
            disclosure = (
                f"日线窗口含 {classification['mixed_rows']} 行 adjustflag=3 混合隔离行；"
                "周线已改为全本地自算（#380），混合隔离票不派生也不请求上游周线"
            )
            result = {
                "ok": False,
                "status": "blocked",
                "stage": STAGE_REFRESH,
                "job": REFRESH_TOOL,
                "frequency": WEEKLY_FREQUENCY,
                "stock_code": stock_code,
                "start": start_d,
                "end": end_d,
                "value_origin": None,
                "source_mode": None,
                "rows_written": 0,
                "rows_deleted": 0,
                "requests": 0,
                "error": disclosure,
                "error_kind": "mixed_isolated_no_weekly",
                "disclosure": [disclosure],
            }
        result.setdefault("effective_start", start_d)
        result.update({
            "job": REFRESH_TOOL,
            "frequency": WEEKLY_FREQUENCY,
            "daily_state": state,
            "classification_start": classify_start,
            "mixed_isolated": state == "mixed_isolated",
            "classification": classification,
            "reason": reason,
            "resumed": False,
            "max_runtime_seconds": max_runtime_seconds,
            "params": {
                "code": stock_code,
                "start": start_d,
                "end": end_d,
                "reason": reason,
                "frequency": WEEKLY_FREQUENCY,
                "max_runtime_seconds": max_runtime_seconds,
            },
        })
        result.setdefault("value_origin", None)
        result.setdefault("source_mode", None)
        _write_summary(report_dir, result)
        if progress is not None:
            progress({
                "stage": result.get("stage"),
                "stock_code": stock_code,
                "state": state,
                "rows_written": result.get("rows_written", 0),
            })
        return result
    finally:
        conn.close()


# --------------------------------------------------------- 周线有界追赶

def _day_after(yyyymmdd: str) -> str:
    return (
        datetime.strptime(yyyymmdd, "%Y%m%d") + timedelta(days=1)
    ).strftime("%Y%m%d")


def _week_monday(yyyymmdd: str) -> str:
    day = datetime.strptime(yyyymmdd, "%Y%m%d").date()
    return (day - timedelta(days=day.weekday())).strftime("%Y%m%d")


def run_weekly_catchup(
    *,
    end: str,
    report_dir: str | None = None,
    backup_path: str | None = None,
    restore_baseline: str | None = None,
    max_runtime_seconds: int | None = None,
    resume: bool = False,
    codes: Sequence[str] | None = None,
    now: datetime | None = None,
) -> dict:
    """`qfq-catchup --frequency w`：有界本地重算清洁票周线，绝不写日线表。

    起点：提供 `restore_baseline`（schema 2、status ok）时取基线日次日，否则按
    周线默认窗口 `20120101` 全窗重算（并在 disclosure 显式披露）。删/写窗口为
    `[start, end]`；跨 `start` 的自然周按**完整周**（周一至 end）重算，避免半周
    聚合。混合隔离票与 pending 票不写、披露；本入口**不发任何上游请求**。
    """
    import json

    try:
        end_d = normalize_date(end)
    except ValueError as exc:
        return {
            "status": "error", "stage": STAGE_CATCHUP, "job": "qfq-catchup",
            "frequency": WEEKLY_FREQUENCY, "error": str(exc),
            "error_kind": "invalid_args", "requests": 0, "rows_written": 0,
        }
    disclosure: list[str] = []
    baseline_date: str | None = None
    start_d = WEEKLY_DEFAULT_START
    if restore_baseline:
        from .qfq_restore_baseline import load_restore_baseline

        loaded = load_restore_baseline(restore_baseline, require_source=False)
        if loaded["status"] != "ok":
            return {
                **loaded,
                "status": "error", "stage": STAGE_CATCHUP,
                "job": "qfq-catchup", "frequency": WEEKLY_FREQUENCY,
                "requests": 0, "rows_written": 0,
            }
        baseline_date = str(loaded["baseline"]["baseline_date"])
        start_d = _day_after(baseline_date)
    else:
        disclosure.append(
            "未提供 restore_baseline：周线追赶按默认窗口"
            f" {WEEKLY_DEFAULT_START}~{end_d} 全窗本地重算"
        )
    if start_d > end_d:
        return {
            "status": "error", "stage": STAGE_CATCHUP, "job": "qfq-catchup",
            "frequency": WEEKLY_FREQUENCY, "start": start_d, "end": end_d,
            "baseline_date": baseline_date,
            "error": f"追赶窗口为空或反向: {start_d}~{end_d}",
            "error_kind": "invalid_window", "requests": 0, "rows_written": 0,
            "disclosure": disclosure,
        }
    requested_codes = _normalize_weekly_codes(codes)
    summary_path = (
        Path(report_dir) / "summary.json" if report_dir else None
    )
    if resume and summary_path is not None and summary_path.exists():
        try:
            stored = json.loads(summary_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stored = None
        if (
            isinstance(stored, dict)
            and stored.get("status") == "ok"
            and stored.get("frequency") == WEEKLY_FREQUENCY
            and stored.get("end") == end_d
            and stored.get("start") == start_d
            and stored.get("baseline_date") == baseline_date
            and stored.get("codes") == requested_codes
        ):
            return {**stored, "resumed": True, "requests": 0}

    derive_start_d = _week_monday(start_d)
    conn, err = connect()
    if err:
        return {
            "status": "error", "stage": STAGE_CATCHUP, "job": "qfq-catchup",
            "frequency": WEEKLY_FREQUENCY, "error": err,
            "error_kind": "db_unavailable", "requests": 0, "rows_written": 0,
        }
    try:
        db = database_name(conn)
        if not _is_test_database(db) and not is_production_enabled():
            return {
                "status": "error", "stage": STAGE_CATCHUP, "job": "qfq-catchup",
                "frequency": WEEKLY_FREQUENCY,
                "error": (
                    f"目标库 {db} 不是 qstock_test*，且未启用生产写；"
                    "零上游、零写入退出"
                ),
                "error_kind": "production_disabled",
                "requests": 0, "rows_written": 0,
            }
        try:
            ensure_schema(conn)
        except Exception as exc:  # noqa: BLE001
            return {
                "status": "error", "stage": STAGE_CATCHUP, "job": "qfq-catchup",
                "frequency": WEEKLY_FREQUENCY, "error": f"建表失败: {exc}",
                "error_kind": "schema_failed", "requests": 0, "rows_written": 0,
            }
        summary = recompute_weekly_from_daily(
            conn, codes=codes, start=start_d, end=end_d,
            derive_start=derive_start_d, classify_start=WEEKLY_DEFAULT_START,
            now=now, max_runtime_seconds=max_runtime_seconds,
        )
    finally:
        conn.close()

    result = {
        "status": summary["status"],
        "stage": STAGE_CATCHUP,
        "job": "qfq-catchup",
        "frequency": WEEKLY_FREQUENCY,
        "start": start_d,
        "derive_start": derive_start_d,
        "end": end_d,
        "baseline_date": baseline_date,
        "codes": requested_codes,
        "backup_path": backup_path,
        "max_runtime_seconds": max_runtime_seconds,
        "stopped": summary.get("stopped"),
        "stop_reason": summary.get("stop_reason"),
        "stopped_at": summary.get("stopped_at"),
        "limited": bool(summary.get("limited")),
        "remaining_codes": list(summary.get("remaining_codes") or []),
        "pending_status_updates": summary.get("pending_status_updates", 0),
        "resumed": bool(resume),
        "requests": 0,
        "daily_writes": 0,
        "write_tables": [SECTION, "collection_log"],
        "rows_written": summary["rows_written"],
        "rows_deleted": summary["rows_deleted"],
        "stocks_written": summary["stocks_written"],
        "classified": summary["classified"],
        "mixed_codes": summary["mixed_codes"],
        "pending_codes": summary["pending_codes"],
        "no_daily_codes": summary["no_daily_codes"],
        "failures": summary["failures"],
        "disclosure": disclosure + summary["disclosure"],
    }
    if summary.get("error_kind"):
        result["error_kind"] = summary["error_kind"]
        result["error"] = summary.get("error")
    _write_summary(report_dir, result)
    return result


# --------------------------------------------------- 本地批量构建固定入口

def build_weekly_local_only(
    *,
    start: str = WEEKLY_DEFAULT_START,
    end: str | None = None,
    codes: Sequence[str] | None = None,
    include_upstream: bool = False,
    now: datetime | None = None,
    conn: Any = None,
    progress: Callable[[dict], None] | None = None,
    max_runtime_seconds: int | None = None,
) -> dict:
    """全市场/指定票纯本地周线构建（#380，0 上游请求、0 租约）。

    混合隔离票与 pending 票按本地门禁跳过并披露；`include_upstream=True` 显式拒绝
    （`error_kind="upstream_weekly_disabled"`），绝不静默忽略或抓取上游周线。
    """
    if include_upstream:
        return {
            "status": "error", "stage": STAGE_LOCAL_BATCH,
            "frequency": WEEKLY_FREQUENCY,
            "error_kind": "upstream_weekly_disabled",
            "error": "上游来源 B 已取消（#380），周线仅本地自算",
            "requests": 0, "rows_written": 0,
        }
    try:
        start_d = normalize_date(start)
        end_d = resolve_end(end, now=now) if end is not None else today_str(now)
        if start_d > end_d:
            raise ValueError(f"start({start_d}) 晚于 end({end_d})")
    except ValueError as exc:
        return {
            "status": "error", "stage": STAGE_LOCAL_BATCH,
            "frequency": WEEKLY_FREQUENCY, "error": str(exc),
            "error_kind": "invalid_args", "requests": 0, "rows_written": 0,
        }
    own_conn = conn is None
    connection = conn
    if own_conn:
        connection, err = connect()
        if err:
            return {
                "status": "error", "stage": STAGE_LOCAL_BATCH,
                "frequency": WEEKLY_FREQUENCY, "error": err,
                "error_kind": "db_unavailable", "requests": 0, "rows_written": 0,
            }
    try:
        db = database_name(connection)
        if not _is_test_database(db) and not is_production_enabled():
            return {
                "status": "error", "stage": STAGE_LOCAL_BATCH,
                "frequency": WEEKLY_FREQUENCY,
                "error": f"目标库 {db} 不是 qstock_test*，且未启用生产写；零写入退出",
                "error_kind": "production_disabled", "requests": 0,
                "rows_written": 0,
            }
        ensure_schema(connection)
        local = recompute_weekly_from_daily(
            connection, codes=codes, start=start_d, end=end_d, now=now,
            classify_start=min(start_d, WEEKLY_DEFAULT_START),
            max_runtime_seconds=max_runtime_seconds,
            progress=progress,
        )
        disclosure = list(local["disclosure"])
        mixed_n = len(local["mixed_codes"])
        if mixed_n:
            disclosure.append(
                f"{mixed_n} 只混合隔离票未派生（全本地自算不走上游，待日线洗纯）"
            )
        result = {
            "status": local["status"],
            "stage": STAGE_LOCAL_BATCH,
            "frequency": WEEKLY_FREQUENCY,
            "start": start_d,
            "end": end_d,
            "max_runtime_seconds": max_runtime_seconds,
            "stopped": local.get("stopped"),
            "stop_reason": local.get("stop_reason"),
            "stopped_at": local.get("stopped_at"),
            "remaining_codes": list(local.get("remaining_codes") or []),
            "limited": bool(local.get("limited")),
            "value_origins": {SOURCE_LOCAL_DERIVED: local["stocks_written"]},
            "local": local,
            "mixed_codes": local["mixed_codes"],
            "pending_codes": local["pending_codes"],
            "no_daily_codes": local["no_daily_codes"],
            "failures": list(local["failures"]),
            "requests": 0,
            "rows_written": local["rows_written"],
            "disclosure": disclosure,
        }
        if local.get("error_kind"):
            result["error_kind"] = local["error_kind"]
        return result
    finally:
        if own_conn and connection is not None:
            connection.close()


def run_weekly_batch(
    *,
    start: str = WEEKLY_DEFAULT_START,
    end: str | None = None,
    reason: str | None = None,
    report_dir: str | None = None,
    throttle: float | None = None,
    backup_dir: str | None = None,
    include_upstream: bool = False,
    adapters: Sequence[Any] | None = None,
    now: datetime | None = None,
    progress: Callable[[dict], None] | None = None,
    max_runtime_seconds: int | None = None,
) -> dict:
    """`qstock-scheduler qfq-refresh --frequency w --all-market` 固定批次入口。

    生产批量写固定入口（#380 全本地自算）：
    - 干净票：纯 SQL 本地聚合（0 上游请求、0 租约）；
    - 混合隔离票：不派生、不发上游请求，披露 `mixed_codes`（日线洗纯后重算）；
    - `include_upstream=True`（CLI `--include-upstream-weekly`）显式拒绝
      `error_kind="upstream_weekly_disabled"`；
    - pending 票：不写、披露；
    - 写前备份：全市场周线不在本入口做 JSON 逐表快照（260 万行物化），
      用 `restore-backup`（pg_dump 全库，覆盖 35 张现役表含 `stock_weekly_qfq`）
      作为生产前置备份；显式传入 `backup_dir` 返回结构化
      `error_kind="backup_unsupported"`（不静默忽略）。
    """
    def _error(message: str, kind: str) -> dict[str, Any]:
        return {
            "status": "error",
            "stage": STAGE_LOCAL_BATCH,
            "job": REFRESH_TOOL,
            "frequency": WEEKLY_FREQUENCY,
            "scope": "all_market",
            "all_market": True,
            "include_upstream_weekly": include_upstream,
            "error": message,
            "error_kind": kind,
            "requests": 0,
            "rows_written": 0,
        }

    if include_upstream:
        return _error(
            "上游来源 B 已取消（#380），--include-upstream-weekly 不再支持；"
            "周线仅本地自算",
            "upstream_weekly_disabled",
        )
    if not reason or not str(reason).strip():
        return _error(
            "周线全市场批量构建必须提供 --reason（写 manifest/汇总审计）",
            "invalid_args",
        )
    if backup_dir is not None:
        return _error(
            "周线全市场批量不支持 --backup-dir（避免物化 ~260 万行 JSON 快照）；"
            "写前备份请用 restore-backup（pg_dump 全库，已覆盖 stock_weekly_qfq）；"
            "--backup-dir 仅支持单票 qfq-refresh --frequency w --code 与 "
            "60 分钟回填",
            "backup_unsupported",
        )
    result = build_weekly_local_only(
        start=start, end=end, codes=None, include_upstream=False,
        now=now, progress=progress,
        max_runtime_seconds=max_runtime_seconds,
    )
    result.update({
        "job": REFRESH_TOOL,
        "scope": "all_market",
        "all_market": True,
        "include_upstream_weekly": include_upstream,
        "reason": str(reason).strip(),
        "resumed": False,
        "max_runtime_seconds": max_runtime_seconds,
        "backup": None,
        "backup_note": (
            "全市场周线写前备份用 restore-backup（pg_dump 全库，"
            "已覆盖 stock_weekly_qfq）"
        ),
        "params": {
            "start": result.get("start", start),
            "end": result.get("end"),
            "frequency": WEEKLY_FREQUENCY,
            "reason": str(reason).strip(),
            "all_market": True,
            "include_upstream_weekly": include_upstream,
            "max_runtime_seconds": max_runtime_seconds,
        },
    })
    if report_dir:
        path = Path(report_dir)
        path.mkdir(parents=True, exist_ok=True)
        (path / "weekly-batch-summary.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
    return result
