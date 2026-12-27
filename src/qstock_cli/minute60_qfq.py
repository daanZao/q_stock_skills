"""60 分钟线 qfq 读模型：上游前复权初始化 + 前向事件重锚（#365/#451，ADR 0030）。

本模块承载 `stock_minute60_qfq` 的事件重锚、pending 状态与
`qfq-refresh --frequency 60` / `qfq-catchup --frequency 60` 的固定入口实现；
初始化写入在 `qfq_backfill._commit_stock` 的 `frequency="60"` 提交事务内
（`replace_minute60_qfq_rows`），与日线同构（#451 推翻 ADR 0030 §2 的本地比值口径）：

- 初始化来源：上游 `frequency="60"`、`adjustflag="2"` 的完整单票响应 →
  `value_origin='upstream_qfq'`、逐行 `adjustflag` 原样（2026-12-27 拍板允许
  2/3 混合，如 688808 上市首日）、`qfq_anchor_date` = 窗口内最后
  交易日（日期粒度）、`adjustment_status=NULL`；`source` 逐行继承原始请求来源
  （当前 `baostock`）。不再按日线比值本地乘算，也不依赖 `stock_daily_raw` /
  `stock_daily_qfq`。
- `preclose` 恒 NULL（60 分钟线无来源列，能力降级）。
- 前向事件与日线同形：事件日 T、`f_T = fore_prev / fore_cur`、只缩放
  `trade_date < T` 的 bar、成功则统一推进水位；事件登记进共用 `stock_qfq_event`
  （`ON CONFLICT (stock_code, ex_date) DO NOTHING`，不修改日线因子行），分钟线
  水位只取 `stock_minute60_qfq.qfq_anchor_date`，不以共享事件行存在为判据。
  缩放过的历史行 `value_origin='local_reanchor'`。
- 事件重锚失败：在 `stock_minute60_qfq` 整票标 `adjustment_status='reanchor_pending'`
  并停止该票后续事件处理（单事件 savepoint 回滚，不写日线）；重试全部成功后清除
  分钟线 pending。
- 停牌日上游存在 0 行或返回 bar（如 4 根全 0 bar，OHLC=0、volume=0、amount=0）
  双形态（#346 P8、#372 实测）：返回的 bar 原样落库/重锚、不过滤（0 乘因子仍 0）；
  0 行则无行、不臆造。
- 依赖边界：`stock_minute60_qfq` 只依赖 `stock_minute60_raw`（同源原始事实）与
  `stock_qfq_event`（事件登记）；不读写日线价格表，也不受日线 pending/混合隔离
  门禁连带阻断（#451）。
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
    同事务写入 `stock_minute60_raw`（上游 `adjustflag=3`）与
    `stock_minute60_qfq` 整窗替换（上游 `adjustflag=2`，`value_origin='upstream_qfq'`），
    不清除也不修改日线表（#451 与日线同构）。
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
    `frequency="60"` 的 raw（`adjustflag="3"`）与上游前复权 qfq
    （`adjustflag="2"`）两份响应，事务内替换 `stock_minute60_raw` +
    `stock_minute60_qfq`（`value_origin='upstream_qfq'`）+ 写
    `qfq_backfill_commit`（frequency='60'）作为 `--resume` 断点。全程不触碰
    `stock_daily_raw` / `stock_daily_qfq` / 其他日线表与状态（#451）。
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
        qfq_rows_written = 0
        failures: list[dict[str, Any]] = []
        stopped: str | None = None
        stopped_at: str | None = None
        stop_error_kind: str | None = None
        connection_failures = 0
        committed_codes: list[str] = []
        failed_codes: set[str] = set()
        resume_skipped_codes: set[str] = set()
        from .repository import replace_minute60_qfq_rows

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
                    # #451：已提交票 0 上游请求直接跳过；60 分钟 qfq 来自上游
                    # adjustflag=2 响应，本地无替代来源，缺失/异常需新建 refresh 重抓。
                    skipped_committed += 1
                    resume_skipped_codes.add(code)
                    continue
            try:
                payload = _adapter_result(
                    adapter, code, start, end_d, frequency=MINUTE60_FREQUENCY
                )
                qfq_payload = _adapter_result(
                    adapter, code, start, end_d,
                    frequency=MINUTE60_FREQUENCY, adjustflag="2",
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
                qfq_validation = validate_qfq_payload(
                    stock_code=code, start=start, end=end_d, source=source,
                    fields=qfq_payload["fields"], raw_rows=qfq_payload["raw_rows"],
                    mapped_rows=qfq_payload["rows"], pages=qfq_payload["pages"],
                    frequency=MINUTE60_FREQUENCY,
                    adjustflag=2, value_origin="upstream_qfq",
                )
                if not validation["ok"] or not qfq_validation["ok"]:
                    failed_codes.add(code)
                    failures.append({
                        "stock_code": code,
                        "stage": "validation",
                        "error_kind": (
                            validation["error_kind"]
                            or qfq_validation["error_kind"]
                            or "invalid_response"
                        ),
                        "error": "; ".join(
                            list(validation["errors"])
                            + list(qfq_validation["errors"])
                        )[:500],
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
                        qfq_count = replace_minute60_qfq_rows(
                            cur, code, start, end_d, qfq_validation["rows"], source,
                            value_origin="upstream_qfq",
                            anchor=qfq_validation["anchor"],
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
                qfq_rows_written += int(qfq_count)
                record_collection(
                    conn,
                    trade_date=end_d,
                    section="stock_minute60_raw",
                    status="ok",
                    source=source,
                    rows=count,
                    detail=(
                        f"qfq-catchup frequency=60 run={run_id} code={code}"
                        f" {start}~{end_d} qfq_rows={qfq_count}"
                        " value_origin=upstream_qfq"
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
            "qfq_rows": qfq_rows_written,
            "value_origin": "upstream_qfq",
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
            "qfq_rows": qfq_rows_written,
            "value_origin": "upstream_qfq",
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
