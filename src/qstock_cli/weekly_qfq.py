"""周线前复权读模型的双来源写入链（issue #366，spec #354 §2.3，ADR 0030 §3）。

两条来源由**日线 qfq 状态**分流（不由人工选）：

- 干净票（窗口内无 `adjustflag=3`、`adjustment_status` 为空）→ **来源 A
  `local_derived`**：纯 SQL 由 `stock_daily_qfq` 按「股票 × 自然周（周一起）」
  聚合，0 上游请求。`trade_date` = 该周最后一个有日线行的交易日；`open` = 首日
  open、`high` = max、`low` = min、`close` = 末日 close；`volume`/`amount`/
  `turnover_rate` 求和（整周停牌 → 0）；`change_percent =
  (末日 close − 首日 preclose) / 首日 preclose × 100`（首日 preclose 缺失或为 0
  时置 NULL，不除零崩溃）；`qfq_anchor_date` 继承日线锚（`max(qfq_anchor_date)`）。
  换手率求和与区间涨跌幅是**本地计算口径**，不声称与上游周线恒等（#346 仅 7 个
  非假期周样本逐字段一致，单轮样本不外推）。
- 混合隔离票（窗口内存在 `adjustflag=3`）→ **来源 B `upstream_weekly`**：
  不派生；`qfq-refresh --frequency w --code ...` 向上游请求 `frequency="w"`、
  `adjustflag="2"` 的**周线全窗**（起点不晚于 `20120101`，窄 `start` 只披露
  不截断历史）完整响应，单事务**整票替换**（`DELETE ... WHERE stock_code=%s`
  + 批量 INSERT），写后按全量周线窗口回读哈希/行数校验。响应出现
  `adjustflag=3` 混合窗口、分页/完整性不可证明、字段/代码/日期非法、抓取失败
  或写后哈希不符 → 整票拒绝/回滚，旧行保持不变。`trade_date` 取上游周 `date`；
  `qfq_anchor_date` 置 NULL（上游周线无日线锚，不继承日线 pending/锚）；`source`
  记适配器名（如 `baostock`）。
- 非混合但 `adjustment_status` pending → **不派生新行、不写**，返回结构化
  `blocked` 披露其日线 pending 状态；既有 `local_derived` 周线行同步标
  `factor_unverified`/`reanchor_pending`（恢复干净后重算回 NULL）。来源 A 门禁
  不拦截混合隔离票的来源 B 写入。
- 分流判据窗口为**完整日线窗口**（`20120101` 起至 `end`），窄调用窗不得把历史
  混合隔离票误判为干净票。

写库约定：
- `source`：来源 A 写 `'local_derived'`（本地聚合是其直接来源）；来源 B 写适配器
  `name`（如 `'baostock'`）；`value_origin` 分别写 `'local_derived'` /
  `'upstream_weekly'`。
- 每股单事务持 `qfq_stock:{code}` 咨询锁（与日线/60 分钟链共用），成功后追加一条
  `collection_log`（`section='stock_weekly_qfq'`）审计记录。
- 来源 A 重算的删/写窗口为调用方给定 `[start, end]`（按 `trade_date`）；未显式
  传 `derive_start` 时日线输入起点默认回退到 `start` 所在自然周周一（`derive_start`
  也须为该周周一），但只插入 `trade_date` 落在 `[start, end]` 内的周行（避免半周口径）。
"""

from __future__ import annotations

import json
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from psycopg2.extras import execute_values

from qstock_core.domain.codes import is_bse_code
from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.read_model.repository import select_qfq_business_rows
from qstock_core.runtime.baostock_errors import (
    BaostockBlacklisted,
    BaostockBudgetExhausted,
    BaostockError,
    BaostockLocked,
    BaostockLoginLimit,
)
from qstock_core.runtime.db import connect
from qstock_core.runtime.runtime_policy import is_production_enabled
from qstock_core.utils.dates import normalize_date, today_str

from .adapters._num import _decimal
from .ddl import ensure_schema
from .ledger import record_collection
from .qfq_backfill import (
    REFRESH_TOOL,
    _adapter_result,
    _is_connection_failure,
    _is_test_database,
    business_hash,
    database_name,
    lock_qfq_stock,
    resolve_end,
    validate_qfq_payload,
)

WEEKLY_FREQUENCY = "w"
_UTC = timezone.utc
# 单调时钟接缝（测试注入 fake 时钟；生产 = time.monotonic）。
_monotonic = time.monotonic

# 周线窗口与 stock_daily_qfq 可用窗口同窗（ADR 0030 §1 / spec #354 §1）。
WEEKLY_DEFAULT_START = "20120101"
SECTION = "stock_weekly_qfq"

SOURCE_LOCAL_DERIVED = "local_derived"
SOURCE_UPSTREAM_WEEKLY = "upstream_weekly"

STAGE_REFRESH = "weekly_refresh"
STAGE_LOCAL_DERIVED = "weekly_local_derived"
STAGE_UPSTREAM_REPLACED = "weekly_upstream_replaced"
STAGE_LOCAL_BATCH = "weekly_local_derive"
STAGE_CATCHUP = "weekly_catchup"
STAGE_DUAL_SOURCE = "weekly_dual_source"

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
# [output_start, end] 的周（追赶场景避免半周边界周）。参数顺序：
# (stock_code, derive_start, end, output_start, end)。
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
            SOURCE_UPSTREAM_WEEKLY if state == "mixed_isolated"
            else SOURCE_LOCAL_DERIVED if state == "clean"
            else None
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
    with conn.cursor() as cur:
        cur.execute(
            _DERIVED_SELECT, (stock_code, input_start, end_d, output_start, end_d)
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
    `mixed_isolated` → `mixed_isolated_source_b_required`（由来源 B 承接）；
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
                    error_kind="mixed_isolated_source_b_required",
                    disclosure=(
                        "日线窗口含 adjustflag=3 混合隔离行，来源 A 不派生；"
                        "该票周线由来源 B（上游直连）承接"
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
            cur.execute(
                _INSERT_DERIVED_SQL,
                (source, stock_code, input_start, end_d, output_start, end_d),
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
            "周线来源 A（local_derived）：由 stock_daily_qfq 本地 SQL 聚合派生"
            "（0 上游请求）；换手率求和与区间涨跌幅为本地计算口径"
        ],
    }


# ------------------------------------------------------- 来源 B（上游整票替换）

def _classify_fetch_exception(exc: Exception) -> dict:
    """来源 B 抓取异常 → 真实 error_kind + fatal/stop_kind/连接故障标记。"""
    if isinstance(exc, BaostockBudgetExhausted):
        return {
            "error_kind": str(getattr(exc, "kind", "baostock_budget_exhausted")),
            "fatal": True,
            "stop_kind": "budget",
            "connection_failure": False,
        }
    if isinstance(exc, (BaostockLocked, BaostockBlacklisted, BaostockLoginLimit)):
        return {
            "error_kind": str(getattr(exc, "kind", "baostock_fatal")),
            "fatal": True,
            "stop_kind": "fatal",
            "connection_failure": False,
        }
    if isinstance(exc, BaostockError):
        return {
            "error_kind": str(getattr(exc, "kind", "baostock_error")),
            "fatal": False,
            "stop_kind": None,
            "connection_failure": _is_connection_failure(exc),
        }
    if isinstance(exc, FetchError):
        failure_kind = fetch_failure_kind(exc)
        error_kind = (
            "upstream_unreachable" if failure_kind == "connection"
            else "unsupported" if failure_kind == "unsupported"
            else "fetch_failed"
        )
        return {
            "error_kind": error_kind,
            "fatal": False,
            "stop_kind": None,
            "connection_failure": failure_kind == "connection",
        }
    return {
        "error_kind": "fetch_failed",
        "fatal": False,
        "stop_kind": None,
        "connection_failure": False,
    }


def _upstream_failure(
    stock_code: str,
    *,
    start: str,
    end: str,
    source: str,
    error_kind: str,
    error: str,
    requests: int,
    pages: int,
    errors: Sequence[str] = (),
    completeness: str | None = None,
    effective_start: str | None = None,
    fatal: bool = False,
    stop_kind: str | None = None,
    connection_failure: bool = False,
) -> dict:
    return {
        "ok": False,
        "status": "error",
        "stage": STAGE_REFRESH,
        "job": REFRESH_TOOL,
        "frequency": WEEKLY_FREQUENCY,
        "stock_code": stock_code,
        "start": start,
        "effective_start": effective_start or start,
        "end": end,
        "source": source,
        "value_origin": SOURCE_UPSTREAM_WEEKLY,
        "source_mode": SOURCE_UPSTREAM_WEEKLY,
        "rows_written": 0,
        "requests": requests,
        "pages": pages,
        "error_kind": error_kind,
        "error": error,
        "errors": list(errors)[:20],
        "completeness": completeness,
        "fatal": fatal,
        "stop_kind": stop_kind,
        "connection_failure": connection_failure,
        "disclosure": [
            f"周线来源 B 上游响应被拒绝（{error_kind}）：旧周线行保持不变、不部分放行"
        ],
    }


def _target_upstream_rows(
    stock_code: str, source: str, mapped_rows: Sequence[dict]
) -> list[dict]:
    return [
        {
            "stock_code": stock_code,
            "trade_date": str(row["trade_date"]),
            "open": _decimal(row.get("open")),
            "high": _decimal(row.get("high")),
            "low": _decimal(row.get("low")),
            "close": _decimal(row.get("close")),
            "preclose": None,
            "volume": row.get("volume"),
            "amount": row.get("amount"),
            "adjustflag": int(row["adjustflag"]),
            "turnover_rate": row.get("turnover_rate"),
            "change_percent": row.get("change_percent"),
            "tradestatus": None,
            "is_st": None,
            "source": source,
            "value_origin": SOURCE_UPSTREAM_WEEKLY,
            "qfq_anchor_date": None,
            "adjustment_status": None,
        }
        for row in mapped_rows
    ]


def refresh_weekly_from_upstream(
    conn,
    adapter: Any,
    stock_code: str,
    *,
    start: str,
    end: str,
    source: str | None = None,
) -> dict:
    """来源 B：单票上游周线完整响应 → 校验 → 单事务整票替换。

    整票替换必须请求周线完整窗口（至少从周线窗口下界 `20120101` 起）：
    调用方窄 `start` 只作为披露字段保留在 `start`/`effective_start`，不截断
    历史；若上游仅返回较晚起始（如晚上市），以全窗响应为准整票删除/写入。
    混合规则/完整性/失败一律不写：`DELETE FROM stock_weekly_qfq WHERE
    stock_code=%s` 与批量 INSERT 在同一个事务，异常回滚后旧行原样保留。
    """
    requested_start = normalize_date(start)
    window_end = normalize_date(end)
    fetch_start = min(requested_start, WEEKLY_DEFAULT_START)
    source_name = source or str(getattr(adapter, "name", "") or "baostock")
    try:
        payload = _adapter_result(
            adapter, stock_code, fetch_start, window_end,
            frequency=WEEKLY_FREQUENCY,
        )
    except Exception as exc:  # noqa: BLE001 - 上游失败结构化（失败保留旧版本）
        classified = _classify_fetch_exception(exc)
        return _upstream_failure(
            stock_code, start=requested_start, end=window_end, source=source_name,
            error_kind=classified["error_kind"],
            error=f"{type(exc).__name__}: {exc}",
            requests=1, pages=0, effective_start=fetch_start,
            fatal=classified["fatal"], stop_kind=classified["stop_kind"],
            connection_failure=classified["connection_failure"],
        )
    fields = list(payload["fields"])
    raw_rows = list(payload["raw_rows"])
    mapped_rows = list(payload["rows"])
    pages = int(payload["pages"])

    mixed_rows = [
        row for row in mapped_rows if str(row.get("adjustflag")) == "3"
    ]
    if mixed_rows:
        return _upstream_failure(
            stock_code, start=requested_start, end=window_end, source=source_name,
            error_kind="mixed_adjustflag_response",
            error=(
                f"上游周线响应含 {len(mixed_rows)} 行 adjustflag=3 混合窗口；"
                "整票拒绝写入，旧行保留"
            ),
            requests=1, pages=pages, effective_start=fetch_start,
        )

    validation = validate_qfq_payload(
        stock_code=stock_code,
        start=fetch_start,
        end=window_end,
        source=source_name,
        fields=fields,
        raw_rows=raw_rows,
        mapped_rows=mapped_rows,
        pages=pages,
        frequency=WEEKLY_FREQUENCY,
    )
    if not validation["ok"]:
        errors = list(validation["errors"])
        error_kind = str(validation["error_kind"] or "invalid_response")
        if any("adjustflag" in item for item in errors):
            error_kind = "mixed_adjustflag_response"
        return _upstream_failure(
            stock_code, start=requested_start, end=window_end, source=source_name,
            error_kind=error_kind,
            error="; ".join(errors)[:500] or "上游周线响应校验失败",
            requests=1, pages=pages, errors=errors,
            completeness=validation.get("completeness"),
            effective_start=fetch_start,
        )

    target_rows = _target_upstream_rows(
        stock_code, source_name, validation["rows"]
    )
    target_hash = business_hash(target_rows, WEEKLY_FREQUENCY)
    dates = [row["trade_date"] for row in target_rows]
    values = [[row[column] for column in COLUMNS] for row in target_rows]
    template = "(" + ", ".join(["%s"] * len(COLUMNS)) + ")"
    deleted = 0
    try:
        with conn:
            with conn.cursor() as cur:
                lock_qfq_stock(cur, stock_code)
                cur.execute(
                    "SELECT count(*) FROM stock_weekly_qfq WHERE stock_code=%s",
                    (stock_code,),
                )
                previous_rows = int(cur.fetchone()[0])
                cur.execute(
                    "DELETE FROM stock_weekly_qfq WHERE stock_code=%s",
                    (stock_code,),
                )
                deleted = int(cur.rowcount)
                execute_values(
                    cur,
                    "INSERT INTO stock_weekly_qfq ("
                    + ", ".join(COLUMNS)
                    + ") VALUES %s",
                    values,
                    template=template,
                )
            # 整票替换后按全量周线窗口回读校验（不得只看调用方窄窗）
            post_rows = select_qfq_business_rows(
                conn, stock_code, "00000000", "99999999",
                frequency=WEEKLY_FREQUENCY,
            )
            post_hash = business_hash(post_rows, WEEKLY_FREQUENCY)
            if post_hash != target_hash or len(post_rows) != len(target_rows):
                raise ValueError(
                    "周线上游写入后回读不一致:"
                    f" rows={len(post_rows)}/{len(target_rows)}"
                    f" hash={post_hash}/{target_hash}"
                )
    except Exception as exc:  # noqa: BLE001 - 整票回滚，旧行保留
        return _upstream_failure(
            stock_code, start=requested_start, end=window_end, source=source_name,
            error_kind="write_failed",
            error=f"{type(exc).__name__}: {exc}",
            requests=1, pages=pages, effective_start=fetch_start,
        )
    record_collection(
        conn,
        trade_date=dates[-1],
        section=SECTION,
        status="ok",
        source=source_name,
        rows=len(dates),
        detail=(
            f"weekly upstream_weekly code={stock_code}"
            f" {fetch_start}~{window_end} rows={len(dates)}"
            f" pages={pages} anchor=NULL"
        ),
    )
    disclosure = [
        "周线来源 B（upstream_weekly）：上游 frequency=w adjustflag=2 完整响应"
        "整票替换全部旧周线行",
        "qfq_anchor_date 置 NULL（上游周线无日线锚，不继承日线 pending/锚）",
        f"整票替换以周线全窗 {fetch_start}~{window_end} 上游响应为准"
        f"（调用方 start={requested_start} 仅披露，不截断历史）",
    ]
    return {
        "ok": True,
        "status": "ok",
        "stage": STAGE_UPSTREAM_REPLACED,
        "job": REFRESH_TOOL,
        "frequency": WEEKLY_FREQUENCY,
        "value_origin": SOURCE_UPSTREAM_WEEKLY,
        "source_mode": SOURCE_UPSTREAM_WEEKLY,
        "stock_code": stock_code,
        "source": source_name,
        "start": requested_start,
        "effective_start": fetch_start,
        "end": window_end,
        "rows_written": len(target_rows),
        "rows_deleted": deleted,
        "previous_rows": previous_rows,
        "trade_dates": dates,
        "first_date": dates[0],
        "last_date": dates[-1],
        "qfq_anchor_date": None,
        "adjustflag": 2,
        "target_hash": target_hash,
        "requests": 1,
        "pages": pages,
        "completeness": validation.get("completeness"),
        "fatal": False,
        "connection_failure": False,
        "disclosure": disclosure,
    }



# ---------------------------------------------------------- 批量本地重算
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

    混合隔离票不派生（由来源 B 单独承接，本函数不调用上游）；pending 票不新增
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
        "周线来源 A 本地计算口径（换手率求和 / 区间涨跌幅公式），"
        "不声称与上游周线恒等（#346 仅 7 个非假期周样本）"
    ]
    if mixed_codes:
        disclosure.append(
            f"{len(mixed_codes)} 只混合隔离票（窗口含 adjustflag=3）不派生；"
            "来源 B 经 qfq-refresh --frequency w 逐票上游整票替换"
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


# ------------------------------------------------------------ adapter 选择

def _configure_real_throttle(throttle: float | None) -> None:
    from qstock_core.runtime.baostock_api import BaostockApi
    from qstock_core.runtime.baostock_throttle import ThrottlePolicy

    policy = (
        None if throttle == 0
        else ThrottlePolicy.fixed(throttle, seed=0)
        if throttle is not None
        else ThrottlePolicy.default(seed=0)
    )
    BaostockApi.get(throttle_policy=policy)


def _pick_adapter(
    adapters: Sequence[Any] | None, throttle: float | None
) -> Any:
    if adapters is not None:
        if not adapters:
            raise ValueError("adapters 不能为空")
        return adapters[0]
    from .adapters import default_qfq_adapters

    _configure_real_throttle(throttle)
    return default_qfq_adapters()[0]


# --------------------------------------------------------- 单票周线刷新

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
    """`qfq-refresh --frequency w --code ...`：按日线状态分流到来源 A/B。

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
            disclosure = "窗口内无 stock_daily_qfq 日线行，无法分流/派生、不写"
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
        else:  # mixed_isolated → 来源 B 上游直取（来源 A 门禁不拦截）
            try:
                adapter = _pick_adapter(adapters, throttle)
            except ValueError as exc:
                return _refresh_error(
                    str(exc), error_kind="invalid_args",
                    stock_code=stock_code, start=start_d, end=end_d,
                )
            backup_info = None
            if backup_dir:
                try:
                    backup_info = _backup_weekly_rows(
                        conn, stock_code, backup_dir
                    )
                except Exception as exc:  # noqa: BLE001 - 备份失败零上游零写入
                    return _refresh_error(
                        f"周线写前备份失败: {type(exc).__name__}: {exc}",
                        error_kind="backup_failed", stock_code=stock_code,
                        start=start_d, end=end_d,
                    )
            result = refresh_weekly_from_upstream(
                conn, adapter, stock_code, start=start_d, end=end_d,
                source=str(getattr(adapter, "name", "") or "baostock"),
            )
            if backup_dir:
                result["backup"] = backup_info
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


# --------------------------------------------------- 双来源批量构建固定入口

def build_weekly_dual_source(
    *,
    start: str = WEEKLY_DEFAULT_START,
    end: str | None = None,
    codes: Sequence[str] | None = None,
    include_upstream: bool = False,
    adapters: Sequence[Any] | None = None,
    throttle: float | None = None,
    now: datetime | None = None,
    conn: Any = None,
    progress: Callable[[dict], None] | None = None,
    max_runtime_seconds: int | None = None,
) -> dict:
    """周线双来源批量构建固定入口（供 T6/生产 runbook 调用）。

    1. 干净票：纯 SQL 本地聚合派生（0 上游请求，始终执行）；
    2. 混合隔离票：**仅当 `include_upstream=True`** 时逐票上游 `frequency="w"`
       `adjustflag="2"` 整票替换（并发/节奏纪律沿用串行逐票；生产执行前另立
       备份/预检门禁）；默认 False 不静默发上游请求，状态记 `partial` 并披露；
    3. pending 票：不写、披露。

    返回合并 summary：`status` ∈ ok / partial / partial_error / error。
    """
    try:
        start_d = normalize_date(start)
        end_d = resolve_end(end, now=now) if end is not None else today_str(now)
        if start_d > end_d:
            raise ValueError(f"start({start_d}) 晚于 end({end_d})")
    except ValueError as exc:
        return {
            "status": "error", "stage": STAGE_DUAL_SOURCE,
            "frequency": WEEKLY_FREQUENCY, "error": str(exc),
            "error_kind": "invalid_args", "requests": 0, "rows_written": 0,
        }
    own_conn = conn is None
    connection = conn
    if own_conn:
        connection, err = connect()
        if err:
            return {
                "status": "error", "stage": STAGE_DUAL_SOURCE,
                "frequency": WEEKLY_FREQUENCY, "error": err,
                "error_kind": "db_unavailable", "requests": 0,
                "rows_written": 0,
            }
    started = _monotonic()
    try:
        db = database_name(connection)
        if not _is_test_database(db) and not is_production_enabled():
            return {
                "status": "error", "stage": STAGE_DUAL_SOURCE,
                "frequency": WEEKLY_FREQUENCY,
                "error": (
                    f"目标库 {db} 不是 qstock_test*，且未启用生产写；"
                    "零上游、零写入退出"
                ),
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
        mixed_codes = [item["stock_code"] for item in local["mixed_codes"]]
        stopped = local.get("stopped")
        stop_reason = local.get("stop_reason")
        stopped_at = local.get("stopped_at")
        stop_error_kind = (
            "max_runtime_seconds" if stopped == "runtime" else None
        )
        connection_failures = 0
        remaining_mixed: list[str] = []
        upstream: dict[str, Any] = {
            "skipped": not include_upstream,
            "reason": (
                None if include_upstream and mixed_codes
                else "include_upstream=False" if not include_upstream
                else "no_mixed_codes"
            ),
            "codes": mixed_codes,
            "rows_written": 0,
            "requests": 0,
            "failures": [],
            "results": [],
        }
        disclosure = list(local["disclosure"])
        if include_upstream and mixed_codes:
            if stopped is not None:
                remaining_mixed = list(mixed_codes)
            else:
                try:
                    adapter = _pick_adapter(adapters, throttle)
                except ValueError as exc:
                    return {
                        "status": "error", "stage": STAGE_DUAL_SOURCE,
                        "frequency": WEEKLY_FREQUENCY, "error": str(exc),
                        "error_kind": "invalid_args",
                        "requests": 0, "rows_written": 0,
                    }
                source_name = str(getattr(adapter, "name", "") or "baostock")
                results: list[dict] = []
                upstream_failures: list[dict] = []
                upstream_rows = 0
                upstream_requests = 0
                for index, stock_code in enumerate(mixed_codes):
                    if (
                        max_runtime_seconds is not None
                        and _monotonic() - started >= max_runtime_seconds
                    ):
                        stopped = "runtime"
                        stop_reason = "max_runtime_seconds"
                        stop_error_kind = "max_runtime_seconds"
                        stopped_at = stock_code
                        remaining_mixed = mixed_codes[index:]
                        break
                    result = refresh_weekly_from_upstream(
                        connection, adapter, stock_code,
                        start=start_d, end=end_d, source=source_name,
                    )
                    upstream_requests += int(result.get("requests") or 0)
                    if result["ok"]:
                        connection_failures = 0
                        upstream_rows += int(result["rows_written"])
                        results.append(result)
                        continue
                    upstream_failures.append({
                        "stock_code": stock_code,
                        "stage": result.get("stage") or STAGE_DUAL_SOURCE,
                        "error_kind": result.get("error_kind") or "failed",
                        "error": result.get("error") or "",
                        "fatal": bool(result.get("fatal")),
                        "connection_failure": bool(
                            result.get("connection_failure")
                        ),
                    })
                    if result.get("fatal"):
                        stopped = str(result.get("stop_kind") or "fatal")
                        stop_reason = str(result.get("error_kind") or "fatal")
                        stop_error_kind = stop_reason
                        stopped_at = stock_code
                        remaining_mixed = mixed_codes[index + 1:]
                        break
                    if result.get("connection_failure"):
                        connection_failures += 1
                        if connection_failures >= 3:
                            stopped = "upstream_unreachable"
                            stop_reason = "upstream_unreachable"
                            stop_error_kind = "upstream_unreachable"
                            stopped_at = stock_code
                            remaining_mixed = mixed_codes[index + 1:]
                            break
                    else:
                        connection_failures = 0
                upstream = {
                    "skipped": False,
                    "codes": mixed_codes,
                    "rows_written": upstream_rows,
                    "requests": upstream_requests,
                    "failures": upstream_failures,
                    "results": results,
                }
                disclosure.append(
                    f"{len(mixed_codes)} 只混合隔离票逐票上游整票替换"
                    f"（frequency=w adjustflag=2，请求 {upstream_requests}）"
                )
        elif mixed_codes:
            disclosure.append(
                f"{len(mixed_codes)} 只混合隔离票未写（include_upstream=False）；"
                "需显式 include_upstream=True 才发上游请求"
            )
        remaining_codes = (
            list(local.get("remaining_codes") or []) + remaining_mixed
        )
        if stopped is not None:
            disclosure.append(
                f"批次在上限处停止（stopped={stopped}，reason={stop_reason}，"
                f"stopped_at={stopped_at}）；剩余 {len(remaining_codes)} 只未处理"
            )
        failures = list(local["failures"]) + list(upstream["failures"])
        if stopped == "runtime":
            status = "partial_error" if failures else "partial"
        elif stopped is not None:
            any_success = bool(
                local["stocks_written"] or upstream["rows_written"]
            )
            status = "partial_error" if any_success else "error"
        elif failures:
            any_success = bool(
                local["stocks_written"] or upstream["rows_written"]
            )
            status = "partial_error" if any_success else "error"
        elif mixed_codes and not include_upstream:
            status = "partial"
        else:
            status = "ok"
        result = {
            "status": status,
            "stage": STAGE_DUAL_SOURCE,
            "frequency": WEEKLY_FREQUENCY,
            "start": start_d,
            "end": end_d,
            "max_runtime_seconds": max_runtime_seconds,
            "stopped": stopped,
            "stop_reason": stop_reason,
            "stopped_at": stopped_at,
            "connection_failures": connection_failures,
            "remaining_codes": remaining_codes,
            "limited": stopped == "runtime",
            "value_origins": {
                SOURCE_LOCAL_DERIVED: local["stocks_written"],
                SOURCE_UPSTREAM_WEEKLY: len(
                    [item for item in upstream["results"] if item["ok"]]
                ),
            },
            "local": local,
            "upstream": upstream,
            "mixed_codes": local["mixed_codes"],
            "pending_codes": local["pending_codes"],
            "no_daily_codes": local["no_daily_codes"],
            "failures": failures,
            "requests": upstream["requests"],
            "rows_written": local["rows_written"] + upstream["rows_written"],
            "disclosure": disclosure,
        }
        if stop_error_kind is not None:
            result["error_kind"] = stop_error_kind
        return result
    finally:
        if own_conn and connection is not None:
            connection.close()


# --------------------------------------------------- 全市场固定 CLI 入口（#367）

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

    生产批量写（spec #354 / AGENTS「大变更/批量回补」固定 CLI 入口）：
    - 干净票：`build_weekly_dual_source` 纯 SQL 本地聚合（0 上游请求、0 租约）；
    - 混合隔离票：仅当 `include_upstream=True`（CLI `--include-upstream-weekly`）
      才逐票上游 `frequency=w adjustflag=2` 整票替换，租约由 baostock 适配层
      首次实际抓取时自动 acquire（ADR 0019）；
    - pending 票：不写、披露；
    - 写前备份：全市场周线不在本入口做 JSON 逐表快照（260 万行物化），
      用 `restore-backup`（pg_dump 全库，覆盖 35 张现役表含 `stock_weekly_qfq`）
      作为生产前置备份；显式传入 `backup_dir` 返回结构化
      `error_kind="backup_unsupported"`（不静默忽略）。
    """
    def _error(message: str, kind: str) -> dict[str, Any]:
        return {
            "status": "error",
            "stage": STAGE_DUAL_SOURCE,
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
    result = build_weekly_dual_source(
        start=start, end=end, codes=None, include_upstream=include_upstream,
        adapters=adapters, throttle=throttle, now=now, progress=progress,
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
