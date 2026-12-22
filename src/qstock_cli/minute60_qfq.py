"""60 分钟线本地自算前复权读模型（#365，spec #354 §2.3，ADR 0030 §2）。

本模块是 `stock_minute60_qfq` 的唯一写入链：日线比值初始化 + 前向事件重锚，
以及 `qfq-refresh --frequency 60` / `qfq-catchup --frequency 60` 的固定入口实现。

固定约定（实现、测试与文档共用；不随实现细节漂移）：

- 初始化基准：同一 `trade_date` 的日线比值
  `stock_daily_qfq.close / stock_daily_raw.close` 作为该交易日全部 4 根 bar 的
  统一乘数（除权在开盘生效，日内同尺度）；OHLC 各自 `round(price * ratio, 10)`
  （Decimal 精度先乘后舍入，与日线重锚 `round(numeric, 10)` 同口径），
  `volume`/`amount` 原样保留，`preclose` 恒 NULL（60 分钟线无来源列，能力降级）。
- `value_origin`：日线比值初始化的行 = `raw_identity`（原始事实按已锚定日线
  水平求比，非上游分钟 qfq）；前向事件重锚缩放过的历史行 = `local_reanchor`
  （与日线 `reanchor_daily_qfq` 同语义）。
- `adjustflag`：`stock_minute60_qfq` 行恒 2（前复权读模型；表 CHECK 允许 2/3）。
- `source`：逐行继承 `stock_minute60_raw.source`（当前为 `baostock`），记录原始
  事实来源；本地乘算不伪造新来源。
- `qfq_anchor_date`：**日期粒度**水位。初始化继承该票当前日线锚
  `max(stock_daily_qfq.qfq_anchor_date)`（日线比值已含该锚之前全部事件，故历史
  事件不重放）；前向事件仅当 `ex_date >` 分钟线水位时作用于 `trade_date < ex_date`
  的 bar，并将水位单调推进到 `ex_date`。分钟线水位**只**取
  `stock_minute60_qfq.qfq_anchor_date`，绝不以共享 `stock_qfq_event` 行的存在
  性作判据——日线可能已先登记该事件而未缩放分钟线。
- 事件登记：`stock_qfq_event` 与日线共用（频率正交），
  `ON CONFLICT (stock_code, ex_date) DO NOTHING` 保留既有因子行，不改写日线已登记
  的 `fore_latest`/`event_factor`；分钟线链路不修改 `stock_daily_qfq` 任何价格、
  `adjustment_status` 或锚（`set_minute60_adjustment_status` 只写分钟线表）。
- 依赖门禁（硬）：该票日线存在 `adjustment_status IS NOT NULL`（整票 pending）或
  `adjustflag=3` 混合隔离 → 整票 60 分钟 qfq 不派生、不写，返回 `blocked` 及原因
  披露（`pending_rows` / `mixed_trade_date`）；逐日缺日线 qfq 或日线 raw 缺失/
  close 为空或 `<= 0` → 该日不派生并计入 `skipped_dates`。
- 事件重锚失败：在 `stock_minute60_qfq` 整票标 `adjustment_status='reanchor_pending'`
  并停止该票后续事件处理（单事件 savepoint 回滚，不写日线）；重试全部成功后清除
  分钟线 pending。
- 停牌日上游存在 0 行或返回 bar（如 4 根全 0 bar，OHLC=0、volume=0、
  amount=0）双形态（#346 P8、#372 实测）：返回的 bar 原样派生落库、不过滤
  （0 价格乘任何因子仍为 0）；0 行则无派生行、不臆造。
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Sequence

from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.runtime.baostock_errors import (
    BaostockBlacklisted,
    BaostockBudgetExhausted,
    BaostockError,
    BaostockLocked,
    BaostockLoginLimit,
)
from qstock_core.utils.dates import normalize_date, trading_days_between

_UTC = timezone.utc
MINUTE60_QFQ_ADJUSTFLAG = 2
MINUTE60_FREQUENCY = "60"


def _start_after(baseline_date: str) -> str:
    return (
        datetime.strptime(baseline_date, "%Y%m%d") + timedelta(days=1)
    ).strftime("%Y%m%d")


def _minute60_anchor(cur, stock_code: str) -> str | None:
    cur.execute(
        "SELECT max(qfq_anchor_date) FROM stock_minute60_qfq WHERE stock_code=%s",
        (stock_code,),
    )
    row = cur.fetchone()
    return str(row[0]) if row and row[0] is not None else None


def _daily_anchor(cur, stock_code: str) -> str | None:
    cur.execute(
        "SELECT max(qfq_anchor_date) FROM stock_daily_qfq WHERE stock_code=%s",
        (stock_code,),
    )
    row = cur.fetchone()
    return str(row[0]) if row and row[0] is not None else None


def set_minute60_adjustment_status(
    cur, stock_code: str, status: str | None
) -> int:
    """在调用方事务内更新 60 分钟 qfq 整票 pending 状态；不提交、不碰日线。"""
    if status is None:
        cur.execute(
            "UPDATE stock_minute60_qfq SET adjustment_status=NULL,"
            " updated_at=CURRENT_TIMESTAMP"
            " WHERE stock_code=%s AND adjustment_status IS NOT NULL",
            (stock_code,),
        )
    else:
        cur.execute(
            "UPDATE stock_minute60_qfq SET adjustment_status=%s,"
            " updated_at=CURRENT_TIMESTAMP"
            " WHERE stock_code=%s AND adjustment_status IS DISTINCT FROM %s",
            (status, stock_code, status),
        )
    return cur.rowcount


def _daily_dependency_gate(cur, stock_code: str) -> dict[str, Any]:
    """日线可用性硬门禁：整票 pending 或混合隔离存在即整票阻断。"""
    cur.execute(
        "SELECT trade_date, adjustment_status FROM stock_daily_qfq"
        " WHERE stock_code=%s AND adjustment_status IS NOT NULL"
        " ORDER BY trade_date",
        (stock_code,),
    )
    pending = [
        {"trade_date": str(day), "adjustment_status": str(status)}
        for day, status in cur.fetchall()
    ]
    cur.execute(
        "SELECT trade_date FROM stock_daily_qfq"
        " WHERE stock_code=%s AND adjustflag=3 ORDER BY trade_date LIMIT 1",
        (stock_code,),
    )
    mixed_row = cur.fetchone()
    reasons: list[str] = []
    if pending:
        reasons.append("daily_adjustment_pending")
    if mixed_row is not None:
        reasons.append("mixed_adjustflag")
    return {
        "blocked": bool(reasons),
        "blocked_reasons": reasons,
        "blocked_reason": "+".join(reasons) if reasons else None,
        "pending_rows": pending,
        "mixed_trade_date": str(mixed_row[0]) if mixed_row is not None else None,
    }


def _scale_minute60_before(
    cur, stock_code: str, ex_date: str, factor: Decimal
) -> int:
    """把 `trade_date < ex_date` 的分钟线 qfq 行乘以事件因子；不提交。"""
    cur.execute(
        "UPDATE stock_minute60_qfq SET"
        " open=round(open * %s, 10), high=round(high * %s, 10),"
        " low=round(low * %s, 10), close=round(close * %s, 10),"
        " value_origin='local_reanchor', qfq_anchor_date=%s,"
        " updated_at=CURRENT_TIMESTAMP"
        " WHERE stock_code=%s AND trade_date < %s",
        (factor, factor, factor, factor, ex_date, stock_code, ex_date),
    )
    return cur.rowcount


def apply_minute60_event(
    cur,
    stock_code: str,
    ex_date: str,
    fore_latest: Decimal | str | float,
    event_factor: Decimal | str | float,
    source: str,
) -> tuple[bool, int]:
    """在调用方事务内登记一次 fore 事件并重锚分钟线 qfq；不提交。

    幂等判据是分钟线自己的水位 `max(stock_minute60_qfq.qfq_anchor_date)`：
    `ex_date <= 水位` 视为已应用（不重复缩放）；共享 `stock_qfq_event` 行存在
    与否不影响分钟线缩放。事件行 `ON CONFLICT (stock_code, ex_date) DO NOTHING`
    登记，不改写日线因子行，不触碰 `stock_daily_qfq`。
    """
    ex_date_n = normalize_date(str(ex_date))
    fore = Decimal(str(fore_latest))
    factor = Decimal(str(event_factor))
    if fore <= 0:
        raise ValueError(f"fore_latest 必须为正数: {fore}")
    if factor <= 0:
        raise ValueError(f"event_factor 必须为正数: {factor}")
    watermark = _minute60_anchor(cur, stock_code)
    if watermark is not None and ex_date_n <= watermark:
        return False, 0
    changed = 0
    if factor != Decimal(1):
        changed = _scale_minute60_before(cur, stock_code, ex_date_n, factor)
    cur.execute(
        "INSERT INTO stock_qfq_event"
        " (stock_code, ex_date, fore_latest, event_factor, source)"
        " VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (stock_code, ex_date) DO NOTHING",
        (stock_code, ex_date_n, fore, factor, source),
    )
    cur.execute(
        "UPDATE stock_minute60_qfq SET qfq_anchor_date=%s,"
        " updated_at=CURRENT_TIMESTAMP"
        " WHERE stock_code=%s"
        " AND (qfq_anchor_date IS NULL OR qfq_anchor_date < %s)",
        (ex_date_n, stock_code, ex_date_n),
    )
    return True, changed


def sync_minute60_events(cur, stock_code: str) -> dict[str, Any]:
    """按水位应用 `stock_qfq_event` 中分钟线尚未应用的前向事件。

    单事件使用 savepoint：失败回滚该事件、整票标 `reanchor_pending` 并停止
    该票后续事件（不继续后面的 ex_date）。全部成功时清除分钟线 pending。
    """
    watermark_before = _minute60_anchor(cur, stock_code)
    cur.execute(
        "SELECT ex_date, fore_latest, event_factor, source"
        " FROM stock_qfq_event"
        " WHERE stock_code=%s AND ex_date > %s"
        " ORDER BY ex_date",
        (stock_code, watermark_before or ""),
    )
    events = cur.fetchall()
    applied = 0
    reanchored = 0
    failures: list[dict[str, Any]] = []
    pending = False
    for ex_date, fore_latest, event_factor, source in events:
        event_day = str(ex_date)
        cur.execute("SAVEPOINT minute60_event")
        try:
            did_apply, changed = apply_minute60_event(
                cur, stock_code, event_day, fore_latest, event_factor, source
            )
        except Exception as exc:  # noqa: BLE001 - 失败结构化并停后续事件
            cur.execute("ROLLBACK TO SAVEPOINT minute60_event")
            cur.execute("RELEASE SAVEPOINT minute60_event")
            pending = True
            set_minute60_adjustment_status(cur, stock_code, "reanchor_pending")
            failures.append({
                "ex_date": event_day,
                "error_kind": type(exc).__name__,
                "error": str(exc),
            })
            break
        else:
            cur.execute("RELEASE SAVEPOINT minute60_event")
        if did_apply:
            applied += 1
            reanchored += changed
    if events and not pending:
        set_minute60_adjustment_status(cur, stock_code, None)
    return {
        "events_seen": len(events),
        "events_applied": applied,
        "reanchored_rows": reanchored,
        "reanchor_pending": pending,
        "failures": failures,
        "watermark_before": watermark_before,
        "watermark_after": _minute60_anchor(cur, stock_code),
    }


def _missing_dates(
    cur, stock_code: str, window_start: str, window_end: str
) -> list[str]:
    cur.execute(
        "SELECT r.trade_date FROM stock_minute60_raw r"
        " LEFT JOIN stock_minute60_qfq q"
        "   ON q.stock_code=r.stock_code"
        "  AND q.trade_date=r.trade_date"
        "  AND q.bar_time=r.bar_time"
        " WHERE r.stock_code=%s"
        "   AND r.trade_date BETWEEN %s AND %s"
        "   AND q.stock_code IS NULL"
        " GROUP BY r.trade_date ORDER BY r.trade_date",
        (stock_code, window_start, window_end),
    )
    return [str(row[0]) for row in cur.fetchall()]


def _daily_ratio(
    cur, stock_code: str, trade_date: str
) -> tuple[Decimal | None, str | None]:
    """返回 (ratio, skip_reason)；ratio 为 None 时 skip_reason 说明不可用原因。"""
    cur.execute(
        "SELECT q.close, q.adjustflag, r.stock_code IS NOT NULL, r.close"
        " FROM stock_daily_qfq q"
        " LEFT JOIN stock_daily_raw r"
        "   ON r.stock_code=q.stock_code AND r.trade_date=q.trade_date"
        " WHERE q.stock_code=%s AND q.trade_date=%s",
        (stock_code, trade_date),
    )
    row = cur.fetchone()
    if row is None:
        return None, "daily_qfq_missing"
    qfq_close, adjustflag, raw_exists, raw_close = row
    if int(adjustflag) == 3:
        return None, "daily_adjustflag_mixed"
    if qfq_close is None or Decimal(qfq_close) <= 0:
        return None, "daily_qfq_close_invalid"
    if not raw_exists:
        return None, "daily_raw_missing"
    if raw_close is None:
        return None, "daily_raw_close_invalid"
    raw_decimal = Decimal(str(raw_close))
    if raw_decimal <= 0:
        return None, "daily_raw_close_invalid"
    return Decimal(qfq_close) / raw_decimal, None


def _insert_minute60_qfq_day(
    cur,
    stock_code: str,
    trade_date: str,
    ratio: Decimal,
    anchor: str | None,
) -> int:
    cur.execute(
        "INSERT INTO stock_minute60_qfq ("
        " stock_code, trade_date, bar_time, open, high, low, close, preclose,"
        " volume, amount, adjustflag, turnover_rate, change_percent, tradestatus,"
        " is_st, source, value_origin, qfq_anchor_date, adjustment_status)"
        " SELECT r.stock_code, r.trade_date, r.bar_time,"
        "  round(r.open::numeric * %s, 10),"
        "  round(r.high::numeric * %s, 10),"
        "  round(r.low::numeric * %s, 10),"
        "  round(r.close::numeric * %s, 10),"
        "  NULL, r.volume, r.amount, %s, r.turnover_rate, r.change_percent,"
        "  r.tradestatus, r.is_st, r.source, 'raw_identity', %s, NULL"
        " FROM stock_minute60_raw r"
        " WHERE r.stock_code=%s AND r.trade_date=%s"
        " ON CONFLICT (stock_code, trade_date, bar_time) DO NOTHING",
        (
            ratio, ratio, ratio, ratio, MINUTE60_QFQ_ADJUSTFLAG, anchor,
            stock_code, trade_date,
        ),
    )
    return cur.rowcount


def derive_minute60_qfq_rows(
    cur,
    stock_code: str,
    start: str | None = None,
    end: str | None = None,
    *,
    replace_window: bool = False,
) -> dict[str, Any]:
    """在调用方事务内从 raw + 日线比值派生 60 分钟 qfq，并同步未来事件；不提交。

    `replace_window=True` 用于人工刷新：门禁通过后先删除窗口内既有分钟线 qfq
    行再按当前日线比值重建（清除本地 pending），使刷新语义与日线 refresh 的
    整窗重置一致；`replace_window=False` 用于回填/追赶：只补缺失行并应用水位
    之后的新事件，保护既有 `local_reanchor` 历史行。
    """
    gate = _daily_dependency_gate(cur, stock_code)
    if gate["blocked"]:
        return {
            "status": "blocked",
            "blocked_reason": gate["blocked_reason"],
            "blocked_reasons": gate["blocked_reasons"],
            "pending_rows": gate["pending_rows"],
            "mixed_trade_date": gate["mixed_trade_date"],
            "derived_rows": 0,
            "derived_dates": [],
            "skipped_dates": {},
            "skipped_reason_counts": {},
            "events_seen": 0,
            "events_applied": 0,
            "reanchored_rows": 0,
            "reanchor_rows": 0,
            "reanchor_pending": False,
            "reanchor_failures": [],
            "anchor": _minute60_anchor(cur, stock_code),
            "daily_anchor": _daily_anchor(cur, stock_code),
        }
    window_start = start or "00000000"
    window_end = end or "99999999"
    if replace_window:
        cur.execute(
            "DELETE FROM stock_minute60_qfq"
            " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s",
            (stock_code, window_start, window_end),
        )
    cur.execute(
        "SELECT count(*) FROM stock_minute60_qfq WHERE stock_code=%s",
        (stock_code,),
    )
    existing_rows = int(cur.fetchone()[0])
    sync: dict[str, Any] = {
        "events_seen": 0,
        "events_applied": 0,
        "reanchored_rows": 0,
        "reanchor_pending": False,
        "failures": [],
        "watermark_before": _minute60_anchor(cur, stock_code),
        "watermark_after": _minute60_anchor(cur, stock_code),
    }
    if existing_rows > 0:
        sync = sync_minute60_events(cur, stock_code)
    watermark = _minute60_anchor(cur, stock_code)
    daily_anchor = _daily_anchor(cur, stock_code)
    anchors = [value for value in (watermark, daily_anchor) if value is not None]
    target_anchor = max(anchors) if anchors else None
    derived_dates: list[str] = []
    skipped: dict[str, list[str]] = {}
    derived_rows = 0
    for day in _missing_dates(cur, stock_code, window_start, window_end):
        ratio, reason = _daily_ratio(cur, stock_code, day)
        if ratio is None:
            skipped.setdefault(reason or "daily_ratio_unavailable", []).append(day)
            continue
        inserted = _insert_minute60_qfq_day(cur, stock_code, day, ratio, target_anchor)
        derived_rows += max(0, inserted)
        derived_dates.append(day)
    if target_anchor is not None:
        cur.execute(
            "UPDATE stock_minute60_qfq SET qfq_anchor_date=%s,"
            " updated_at=CURRENT_TIMESTAMP"
            " WHERE stock_code=%s"
            " AND (qfq_anchor_date IS NULL OR qfq_anchor_date < %s)",
            (target_anchor, stock_code, target_anchor),
        )
    if derived_rows > 0 and not sync["reanchor_pending"]:
        post_sync = sync_minute60_events(cur, stock_code)
        sync = {
            "events_seen": sync["events_seen"] + post_sync["events_seen"],
            "events_applied": sync["events_applied"] + post_sync["events_applied"],
            "reanchored_rows": (
                sync["reanchored_rows"] + post_sync["reanchored_rows"]
            ),
            "reanchor_pending": (
                sync["reanchor_pending"] or post_sync["reanchor_pending"]
            ),
            "failures": list(sync["failures"]) + list(post_sync["failures"]),
            "watermark_before": sync["watermark_before"],
            "watermark_after": post_sync["watermark_after"],
        }
    if replace_window and not sync["reanchor_pending"]:
        set_minute60_adjustment_status(cur, stock_code, None)
    if sync["reanchor_pending"]:
        status = "reanchor_pending"
    elif derived_rows:
        status = "derived"
    else:
        status = "up_to_date"
    return {
        "status": status,
        "blocked_reason": None,
        "blocked_reasons": [],
        "pending_rows": [],
        "mixed_trade_date": None,
        "derived_rows": derived_rows,
        "derived_dates": derived_dates,
        "skipped_dates": skipped,
        "skipped_reason_counts": {key: len(value) for key, value in skipped.items()},
        "events_seen": sync["events_seen"],
        "events_applied": sync["events_applied"],
        "reanchored_rows": sync["reanchored_rows"],
        "reanchor_rows": sync["reanchored_rows"],
        "reanchor_pending": sync["reanchor_pending"],
        "reanchor_failures": sync["failures"],
        "anchor": _minute60_anchor(cur, stock_code),
        "daily_anchor": daily_anchor,
    }


def derive_minute60_qfq(
    conn,
    stock_code: str,
    *,
    start: str | None = None,
    end: str | None = None,
    replace_window: bool = False,
) -> dict[str, Any]:
    """单票 60 分钟 qfq 派生（独立事务 + 每股咨询锁 `qfq_stock:{code}`）。"""
    from .qfq_backfill import lock_qfq_stock

    with conn:
        with conn.cursor() as cur:
            lock_qfq_stock(cur, stock_code)
            return derive_minute60_qfq_rows(
                cur, stock_code, start, end, replace_window=replace_window
            )


def reanchor_minute60_qfq(
    conn,
    stock_code: str,
    ex_date: str,
    fore_latest: Decimal | str | float,
    event_factor: Decimal | str | float,
    source: str,
) -> tuple[bool, int]:
    """单票 60 分钟前向事件重锚（独立事务 + 每股咨询锁），不触碰日线。"""
    from .qfq_backfill import lock_qfq_stock

    with conn:
        with conn.cursor() as cur:
            lock_qfq_stock(cur, stock_code)
            return apply_minute60_event(
                cur, stock_code, ex_date, fore_latest, event_factor, source
            )


def _aggregate_derivation(
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    """把逐票派生摘要聚合成回填/刷新 summary 的 `minute60_qfq` 块。"""
    skipped_counts: dict[str, int] = {}
    blocked: list[dict[str, Any]] = []
    reanchor_pending: list[dict[str, Any]] = []
    derived_codes: list[str] = []
    derived_rows = 0
    reanchored_rows = 0
    events_applied = 0
    for item in items:
        stock_code = item["stock_code"]
        result = item["result"]
        derived_rows += int(result.get("derived_rows") or 0)
        reanchored_rows += int(result.get("reanchored_rows") or 0)
        events_applied += int(result.get("events_applied") or 0)
        if result.get("derived_rows"):
            derived_codes.append(stock_code)
        for reason, count in (result.get("skipped_reason_counts") or {}).items():
            skipped_counts[reason] = skipped_counts.get(reason, 0) + int(count)
        if result.get("blocked_reason"):
            blocked.append({
                "stock_code": stock_code,
                "blocked_reason": result["blocked_reason"],
                "pending_rows": result.get("pending_rows") or [],
                "mixed_trade_date": result.get("mixed_trade_date"),
            })
        if result.get("reanchor_pending"):
            reanchor_pending.append({
                "stock_code": stock_code,
                "failures": result.get("reanchor_failures") or [],
            })
    return {
        "derived_rows": derived_rows,
        "derived_codes": derived_codes,
        "skipped_reason_counts": skipped_counts,
        "events_applied": events_applied,
        "reanchored_rows": reanchored_rows,
        "blocked": blocked,
        "reanchor_pending": reanchor_pending,
    }


def _default_adapter():
    from .qfq_backfill import _default_adapter as _backfill_default_adapter

    return _backfill_default_adapter()


# --------------------------------------------------------------- 固定入口：refresh


def run_minute60_refresh(
    *,
    code: str = "",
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
    budget_provider: Any = None,
    progress: Any = None,
    allow_full_history_test: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    """`qfq-refresh --frequency 60`：人工单票恢复 60 分钟 raw 并重建 qfq。

    复用回填运行骨架（manifest/preflight/租约与节流/暂存/`--resume` 矩阵），
    提交 `stock_minute60_raw` 后在同一事务内按当前日线比值整窗重建
    `stock_minute60_qfq`（`replace_window=True`），不清除也不修改日线表。
    默认起点为 60 分钟线窗口 `20260101`；生产 start 白名单由频率配置约束。
    """
    from .qfq_backfill import (
        DEFAULT_START,
        REFRESH_TOOL,
        _run_qfq_operation,
        frequency_config,
    )

    if not resume and (start is None or start == DEFAULT_START):
        start = frequency_config(MINUTE60_FREQUENCY).default_start
    result = _run_qfq_operation(
        codes=None if resume else [code],
        start=None if resume else start,
        end=end,
        reason=reason,
        report_dir=report_dir,
        throttle=throttle,
        max_runtime_seconds=max_runtime_seconds,
        resume=resume,
        backup_dir=backup_dir,
        adapters=adapters,
        now=now,
        budget_provider=budget_provider,
        progress=progress,
        operation=REFRESH_TOOL,
        allow_full_history_test=allow_full_history_test,
        frequency=MINUTE60_FREQUENCY,
    )
    result["job"] = REFRESH_TOOL
    return result


# --------------------------------------------------------------- 固定入口：catchup


def _catchup_error(
    error: str, *, kind: str, stage: str = "catchup", **extra: Any
) -> dict[str, Any]:
    return {
        "status": "error",
        "stage": stage,
        "job": "qfq-catchup",
        "frequency": MINUTE60_FREQUENCY,
        "error": error,
        "error_kind": kind,
        "requests": 0,
        **extra,
    }


def run_minute60_catchup(
    *,
    end: str,
    report_dir: str,
    backup_path: str,
    restore_baseline: str | None,
    max_runtime_seconds: int | None = None,
    resume: bool = False,
    adapters: Sequence[Any] | None = None,
    codes: Sequence[str] | None = None,
    now: datetime | None = None,
    allow_production: bool = False,
    budget_provider: Any = None,
    progress: Any = None,
    **extra: Any,
) -> dict[str, Any]:
    """`qfq-catchup --frequency 60`：从恢复基线推导窗口的有界 60 分钟追赶。

    起点 = 恢复基线 `baseline_date` 次日，终点 = `end`；逐票拉取
    `frequency="60"`、`adjustflag="3"` 的 raw 响应，事务内替换
    `stock_minute60_raw` + 从当前日线比值派生 `stock_minute60_qfq` + 写
    `qfq_backfill_commit`（frequency='60'）作为 `--resume` 断点。全程不触碰
    `stock_daily_raw` / `stock_daily_qfq` / 其他日线表与状态。
    """
    from qstock_core.runtime.db import connect
    from qstock_core.runtime.pg_tools import validate_backup
    from qstock_core.runtime.runtime_policy import (
        DEFAULT_INCREMENTAL_MAX_RUNTIME_SECONDS,
        is_production_enabled,
    )
    from qstock_core.read_model.repository import select_qfq_business_rows

    from .ledger import record_collection
    from .qfq_backfill import (
        _adapter_result,
        _is_connection_failure,
        _is_test_database,
        _write_json,
        business_hash,
        codes_sha256,
        database_name,
        db_identity,
        insert_qfq_commit,
        lock_qfq_stock,
        new_run_id,
        try_lock_qfq_run,
        unlock_qfq_run,
        validate_qfq_payload,
    )
    from .qfq_restore_baseline import load_restore_baseline
    from .repository import replace_minute60_raw_rows

    if max_runtime_seconds is None:
        max_runtime_seconds = DEFAULT_INCREMENTAL_MAX_RUNTIME_SECONDS
    try:
        end_d = normalize_date(str(end))
    except (TypeError, ValueError) as exc:
        return _catchup_error(f"追赶参数不可读: {exc}", kind="invalid_args")
    if not report_dir:
        return _catchup_error("必须提供 --report-dir", kind="invalid_args")
    if not restore_baseline:
        return _catchup_error("必须提供 --restore-baseline", kind="restore_baseline_required")
    if not backup_path or not Path(backup_path).exists():
        return _catchup_error("追赶回滚备份不存在", kind="backup_required")
    try:
        validate_backup(backup_path)
        baseline_bytes = Path(restore_baseline).read_bytes()
    except Exception as exc:  # noqa: BLE001 - 结构化错误
        return _catchup_error(f"追赶备份或基线不可读: {exc}", kind="backup_invalid")
    baseline_sha256 = hashlib.sha256(baseline_bytes).hexdigest()
    output = Path(report_dir)
    output.mkdir(parents=True, exist_ok=True)
    manifest_path = output / "minute60-catchup-manifest.json"
    conn, err = connect()
    if err:
        return _catchup_error(err, kind="db_unavailable")
    run_lock_held = False
    try:
        production = not _is_test_database(database_name(conn))
        if production and not is_production_enabled():
            return _catchup_error(
                "生产追赶需要 QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true",
                kind="production_write_disabled",
            )
        if not try_lock_qfq_run(conn):
            return _catchup_error(
                "另一个 qfq 运行正在运行（全局命令锁）", kind="qfq_locked"
            )
        run_lock_held = True
        current_db_identity = db_identity(conn)
        manifest: dict[str, Any]
        if resume:
            if not manifest_path.exists():
                return _catchup_error(
                    "resume 需要同报告目录的 minute60-catchup-manifest.json",
                    kind="resume_manifest_required",
                )
            try:
                manifest = json.loads(manifest_path.read_text())
            except (OSError, ValueError) as exc:
                return _catchup_error(
                    f"resume 工件不可读: {exc}", kind="resume_manifest_mismatch"
                )
            loaded = load_restore_baseline(restore_baseline, require_source=production)
            if loaded["status"] != "ok":
                return {"stage": "catchup", "job": "qfq-catchup",
                        "frequency": MINUTE60_FREQUENCY, "requests": 0, **loaded}
            baseline = loaded["baseline"]
            baseline_date = baseline["baseline_date"]
            start = _start_after(baseline_date)
            expected_codes = list(codes) if codes is not None else None
            if (
                manifest.get("frequency") != MINUTE60_FREQUENCY
                or manifest.get("end") != end_d
                or manifest.get("backup_path") != backup_path
                or manifest.get("restore_baseline") != restore_baseline
                or manifest.get("restore_baseline_sha256") != baseline_sha256
                or manifest.get("db_identity") != current_db_identity
                or manifest.get("baseline_date") != baseline_date
                or manifest.get("start") != start
                or (expected_codes is not None and manifest.get("codes") != expected_codes)
            ):
                return _catchup_error(
                    "resume 的基线、窗口、备份或 Universe 与原 manifest 不符",
                    kind="resume_manifest_mismatch",
                )
            codes_list = list(manifest.get("codes") or [])
            run_id = str(manifest["run_id"])
        else:
            loaded = load_restore_baseline(restore_baseline, require_source=production)
            if loaded["status"] != "ok":
                return {"stage": "catchup", "job": "qfq-catchup",
                        "frequency": MINUTE60_FREQUENCY, "requests": 0, **loaded}
            baseline = loaded["baseline"]
            baseline_date = baseline["baseline_date"]
            start = _start_after(baseline_date)
            if codes is not None:
                codes_list = list(codes)
            else:
                codes_list = list((baseline.get("universe") or {}).get("codes") or [])
            if not codes_list:
                return _catchup_error("Universe 为空", kind="empty_universe")
            if start > end_d or not trading_days_between(start, end_d):
                return _catchup_error(
                    f"恢复基线推导窗口为空或反向: {start}~{end_d}",
                    kind="invalid_window",
                )
            run_id = new_run_id(now)
            manifest = {
                "schema_version": 1,
                "frequency": MINUTE60_FREQUENCY,
                "run_id": run_id,
                "created_at": (now or datetime.now(_UTC)).isoformat(timespec="seconds"),
                "db_identity": current_db_identity,
                "start": start,
                "end": end_d,
                "baseline_date": baseline_date,
                "restore_baseline": restore_baseline,
                "restore_baseline_sha256": baseline_sha256,
                "backup_path": backup_path,
                "codes": codes_list,
                "codes_sha256": codes_sha256(codes_list),
            }
            _write_json(manifest_path, manifest)
        adapter = adapters[0] if adapters else _default_adapter()
        source = getattr(adapter, "name", "baostock")
        started = time.monotonic()
        requests = 0
        committed = 0
        skipped_committed = 0
        derived_rows = 0
        derived_codes: list[str] = []
        blocked: list[dict[str, Any]] = []
        reanchor_pending: list[dict[str, Any]] = []
        skipped_counts: dict[str, int] = {}
        failures: list[dict[str, Any]] = []
        stopped: str | None = None
        stopped_at: str | None = None
        stop_error_kind: str | None = None
        connection_failures = 0
        committed_codes: list[str] = []
        failed_codes: set[str] = set()
        resume_skipped_codes: set[str] = set()
        local_derivations: list[dict[str, Any]] = []
        local_derived_rows = 0
        for code in codes_list:
            if (
                max_runtime_seconds is not None
                and time.monotonic() - started >= max_runtime_seconds
            ):
                stopped = "runtime"
                stopped_at = code
                stop_error_kind = "max_runtime_seconds"
                break
            if resume:
                with conn.cursor() as cur_check:
                    cur_check.execute(
                        "SELECT 1 FROM qfq_backfill_commit"
                        " WHERE run_id=%s AND stock_code=%s AND frequency=%s",
                        (run_id, code, MINUTE60_FREQUENCY),
                    )
                    already = cur_check.fetchone() is not None
                if already:
                    skipped_committed += 1
                    resume_skipped_codes.add(code)
                    # F1：已提交票 0 上游请求；仅当 qfq 缺失/pending 时本地补齐
                    with conn.cursor() as cur_gap:
                        cur_gap.execute(
                            "SELECT 1 FROM stock_minute60_raw r"
                            " LEFT JOIN stock_minute60_qfq q"
                            "   ON q.stock_code=r.stock_code"
                            "  AND q.trade_date=r.trade_date"
                            "  AND q.bar_time=r.bar_time"
                            " WHERE r.stock_code=%s"
                            "   AND r.trade_date BETWEEN %s AND %s"
                            "   AND q.stock_code IS NULL LIMIT 1",
                            (code, start, end_d),
                        )
                        needs_heal = cur_gap.fetchone() is not None
                        if not needs_heal:
                            cur_gap.execute(
                                "SELECT 1 FROM stock_minute60_qfq"
                                " WHERE stock_code=%s"
                                "   AND adjustment_status IS NOT NULL LIMIT 1",
                                (code,),
                            )
                            needs_heal = cur_gap.fetchone() is not None
                    if not needs_heal:
                        continue
                    try:
                        with conn:
                            with conn.cursor() as cur_heal:
                                lock_qfq_stock(cur_heal, code)
                                healed = derive_minute60_qfq_rows(
                                    cur_heal, code, start, end_d,
                                    replace_window=False,
                                )
                    except Exception as exc:  # noqa: BLE001 - 单票失败隔离
                        try:
                            conn.rollback()
                        except Exception:  # noqa: BLE001
                            pass
                        failed_codes.add(code)
                        failures.append({
                            "stock_code": code,
                            "stage": "local_derivation",
                            "error_kind": "write_failed",
                            "error": f"{type(exc).__name__}: {exc}"[:500],
                        })
                    else:
                        healed_rows = int(healed.get("derived_rows") or 0)
                        local_derived_rows += healed_rows
                        local_derivations.append({
                            "stock_code": code,
                            "status": str(healed.get("status") or "unknown"),
                            "derived_rows": healed_rows,
                        })
                        for reason, count_days in (
                            healed.get("skipped_reason_counts") or {}
                        ).items():
                            skipped_counts[reason] = (
                                skipped_counts.get(reason, 0) + int(count_days)
                            )
                        if healed.get("blocked_reason"):
                            blocked.append({
                                "stock_code": code,
                                "blocked_reason": healed["blocked_reason"],
                                "pending_rows": healed.get("pending_rows") or [],
                                "mixed_trade_date": healed.get("mixed_trade_date"),
                            })
                        if healed.get("reanchor_pending"):
                            reanchor_pending.append({
                                "stock_code": code,
                                "failures": healed.get("reanchor_failures") or [],
                            })
                    continue
            try:
                payload = _adapter_result(
                    adapter, code, start, end_d, frequency=MINUTE60_FREQUENCY
                )
            except BaostockBudgetExhausted as exc:
                requests += 1
                kind = str(getattr(exc, "kind", "baostock_budget_exhausted"))
                failed_codes.add(code)
                failures.append({
                    "stock_code": code,
                    "stage": "fetching",
                    "error_kind": kind,
                    "error": f"{type(exc).__name__}: {exc}"[:500],
                })
                stopped = "budget"
                stopped_at = code
                stop_error_kind = kind
                break
            except (BaostockLocked, BaostockBlacklisted, BaostockLoginLimit) as exc:
                requests += 1
                kind = str(getattr(exc, "kind", "baostock_fatal"))
                failed_codes.add(code)
                failures.append({
                    "stock_code": code,
                    "stage": "fetching",
                    "error_kind": kind,
                    "error": f"{type(exc).__name__}: {exc}"[:500],
                })
                stopped = "fatal"
                stopped_at = code
                stop_error_kind = kind
                break
            except BaostockError as exc:
                requests += 1
                kind = str(getattr(exc, "kind", "baostock_error"))
                failed_codes.add(code)
                failures.append({
                    "stock_code": code,
                    "stage": "fetching",
                    "error_kind": kind,
                    "error": f"{type(exc).__name__}: {exc}"[:500],
                })
                if _is_connection_failure(exc):
                    connection_failures += 1
                    if connection_failures >= 3:
                        stopped = "upstream_unreachable"
                        stopped_at = code
                        stop_error_kind = "upstream_unreachable"
                        break
                else:
                    connection_failures = 0
                continue
            except FetchError as exc:
                requests += 1
                failure_kind = fetch_failure_kind(exc)
                kind = (
                    "upstream_unreachable" if failure_kind == "connection"
                    else "unsupported" if failure_kind == "unsupported"
                    else "fetch_failed"
                )
                failed_codes.add(code)
                failures.append({
                    "stock_code": code,
                    "stage": "fetching",
                    "error_kind": kind,
                    "error": f"{type(exc).__name__}: {exc}"[:500],
                })
                if _is_connection_failure(exc):
                    connection_failures += 1
                    if connection_failures >= 3:
                        stopped = "upstream_unreachable"
                        stopped_at = code
                        stop_error_kind = "upstream_unreachable"
                        break
                else:
                    connection_failures = 0
                continue
            except Exception as exc:  # noqa: BLE001 - 非预期抓取失败单票隔离
                requests += 1
                failed_codes.add(code)
                connection_failures = 0
                failures.append({
                    "stock_code": code,
                    "stage": "fetching",
                    "error_kind": "fetch_failed",
                    "error": f"{type(exc).__name__}: {exc}"[:500],
                })
                continue
            requests += 1
            connection_failures = 0
            try:
                validation = validate_qfq_payload(
                    stock_code=code, start=start, end=end_d, source=source,
                    fields=payload["fields"], raw_rows=payload["raw_rows"],
                    mapped_rows=payload["rows"], pages=payload["pages"],
                    frequency=MINUTE60_FREQUENCY,
                )
                if not validation["ok"]:
                    failed_codes.add(code)
                    failures.append({
                        "stock_code": code,
                        "stage": "validation",
                        "error_kind": validation["error_kind"] or "invalid_response",
                        "error": "; ".join(validation["errors"])[:500],
                    })
                    continue
                pre_rows = select_qfq_business_rows(
                    conn, code, start, end_d, frequency=MINUTE60_FREQUENCY
                )
                pre_hash = business_hash(pre_rows, MINUTE60_FREQUENCY)
                with conn:
                    with conn.cursor() as cur:
                        lock_qfq_stock(cur, code)
                        count = replace_minute60_raw_rows(
                            cur, code, start, end_d, validation["rows"], source
                        )
                        derivation = derive_minute60_qfq_rows(
                            cur, code, start, end_d
                        )
                        insert_qfq_commit(
                            cur,
                            run_id=run_id,
                            stock_code=code,
                            frequency=MINUTE60_FREQUENCY,
                            target_hash=validation["target_hash"],
                            pre_hash=pre_hash,
                            rows=validation["count"],
                            first_date=validation["first_date"],
                            last_date=validation["last_date"],
                            anchor_date=validation["anchor"],
                            window_start=start,
                            window_end=end_d,
                        )
                committed += 1
                committed_codes.append(code)
                derived_rows += int(derivation.get("derived_rows") or 0)
                if derivation.get("derived_rows"):
                    derived_codes.append(code)
                for reason, count_days in (
                    derivation.get("skipped_reason_counts") or {}
                ).items():
                    skipped_counts[reason] = (
                        skipped_counts.get(reason, 0) + int(count_days)
                    )
                if derivation.get("blocked_reason"):
                    blocked.append({
                        "stock_code": code,
                        "blocked_reason": derivation["blocked_reason"],
                        "pending_rows": derivation.get("pending_rows") or [],
                        "mixed_trade_date": derivation.get("mixed_trade_date"),
                    })
                if derivation.get("reanchor_pending"):
                    reanchor_pending.append({
                        "stock_code": code,
                        "failures": derivation.get("reanchor_failures") or [],
                    })
                record_collection(
                    conn,
                    trade_date=end_d,
                    section="stock_minute60_raw",
                    status="ok",
                    source=source,
                    rows=count,
                    detail=(
                        f"qfq-catchup frequency=60 run={run_id} code={code}"
                        f" {start}~{end_d} qfq_rows="
                        f"{derivation.get('derived_rows', 0)}"
                    ),
                )
            except Exception as exc:  # noqa: BLE001 - 单票写失败隔离
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
                failed_codes.add(code)
                failures.append({
                    "stock_code": code,
                    "stage": "catchup",
                    "error_kind": "write_failed",
                    "error": f"{type(exc).__name__}: {exc}"[:500],
                })
        processed = set(committed_codes) | failed_codes | resume_skipped_codes
        remaining_codes = [c for c in codes_list if c not in processed]
        if stopped in ("fatal", "budget"):
            status = "error" if committed == 0 else "partial_error"
        elif stopped in ("runtime", "upstream_unreachable") or failures:
            status = "partial_error"
        else:
            status = "ok"
        elapsed = time.monotonic() - started
        summary: dict[str, Any] = {
            "status": status,
            "frequency": MINUTE60_FREQUENCY,
            "run_id": run_id,
            "start": start,
            "end": end_d,
            "baseline_date": baseline_date,
            "codes": len(codes_list),
            "committed": committed,
            "skipped_committed": skipped_committed,
            "requests": requests,
            "derived_rows": derived_rows,
            "derived_codes": derived_codes,
            "local_derived_rows": local_derived_rows,
            "resumed_local_derivations": local_derivations,
            "skipped_reason_counts": skipped_counts,
            "blocked": blocked,
            "reanchor_pending": reanchor_pending,
            "failures": failures,
            "stopped": stopped,
            "stopped_at": stopped_at,
            "stop_error_kind": stop_error_kind,
            "connection_failures": connection_failures,
            "remaining_codes": remaining_codes,
            "max_runtime_seconds": max_runtime_seconds,
            "resumed": resume,
            "elapsed_s": round(elapsed, 1),
        }
        _write_json(output / "summary.json", summary)
        _write_json(output / "minute60-catchup-summary.json", summary)
        result: dict[str, Any] = {
            "status": status,
            "stage": "catchup",
            "job": "qfq-catchup",
            "frequency": MINUTE60_FREQUENCY,
            "run_id": run_id,
            "start": start,
            "end": end_d,
            "report_dir": str(output),
            "committed": committed,
            "appended": committed,
            "skipped_committed": skipped_committed,
            "requests": requests,
            "derived_rows": derived_rows,
            "local_derived_rows": local_derived_rows,
            "resumed_local_derivations": local_derivations,
            "blocked": blocked,
            "reanchor_pending": reanchor_pending,
            "skipped_reason_counts": skipped_counts,
            "failures": failures,
            "stopped": stopped,
            "stopped_at": stopped_at,
            "stop_error_kind": stop_error_kind,
            "connection_failures": connection_failures,
            "remaining_codes": remaining_codes,
            "max_runtime_seconds": max_runtime_seconds,
            "summary": summary,
        }
        if status != "ok":
            result["error_kind"] = (
                stop_error_kind
                if stop_error_kind is not None
                else "error" if status == "error" else "partial_error"
            )
            if stopped in ("fatal", "budget", "upstream_unreachable") and failures:
                result["error"] = failures[-1]["error"]
        return result
    finally:
        if run_lock_held:
            try:
                unlock_qfq_run(conn)
            except Exception:  # noqa: BLE001 - 会话关闭也会释放锁
                pass
        conn.close()
