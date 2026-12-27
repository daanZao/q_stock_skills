"""单票 qfq 恢复入口（#214 人工恢复、#227 候选核验恢复）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Sequence

from .adapters.base import QfqDailyAdapter
from .qfq_backfill import (
    DEFAULT_FREQUENCY,
    DEFAULT_START,
    REFRESH_TOOL,
    _run_qfq_operation,
    _error as _qfq_error,
)


def run_qfq_refresh(
    *,
    code: str,
    end: str | None = None,
    reason: str | None = None,
    start: str | None = DEFAULT_START,
    report_dir: str | None = None,
    throttle: float | None = None,
    max_runtime_seconds: int | None = None,
    resume: bool = False,
    backup_dir: str | None = None,
    adapters: Sequence[QfqDailyAdapter] | None = None,
    now: datetime | None = None,
    budget_provider: Callable[[], dict | None] | None = None,
    progress: Callable[[dict], None] | None = None,
    allow_full_history_test: bool = False,
    frequency: str | None = DEFAULT_FREQUENCY,
    production_authorization: str | None = None,
) -> dict:
    """默认日线路径一字不变；`--frequency 60|w` 经 `run_frequency_refresh` 分派。

    #432：`production_authorization` 只由日常增量自愈（`append_daily_qfq`）在已授权
    运行上下文内传入，仅对日线单票 refresh 生效；非日线频率传入直接拒绝。
    """
    if production_authorization is not None and frequency not in (None, DEFAULT_FREQUENCY):
        return _qfq_error(
            "production_authorization 只允许日线单票 qfq-refresh 路径使用",
            kind="invalid_args",
        )
    if frequency not in (None, DEFAULT_FREQUENCY):
        return run_frequency_refresh(
            frequency=frequency,
            code=code,
            end=end,
            reason=reason,
            start=start,
            report_dir=report_dir,
            throttle=throttle,
            max_runtime_seconds=max_runtime_seconds,
            resume=resume,
            backup_dir=backup_dir,
            adapters=adapters,
            now=now,
            budget_provider=budget_provider,
            progress=progress,
        )
    result = _run_qfq_operation(
        codes=None if resume else [code],
        start=start if start is not None else DEFAULT_START, end=end, reason=reason,
        report_dir=report_dir, throttle=throttle,
        max_runtime_seconds=max_runtime_seconds, resume=resume,
        backup_dir=backup_dir, adapters=adapters, now=now,
        budget_provider=budget_provider, progress=progress,
        operation=REFRESH_TOOL,
        allow_full_history_test=allow_full_history_test,
        frequency=frequency,
        production_authorization=production_authorization,
    )
    result["job"] = REFRESH_TOOL
    return result


def run_frequency_refresh(
    *,
    frequency: str,
    code: str,
    end: str | None = None,
    reason: str | None = None,
    start: str | None = None,
    report_dir: str | None = None,
    throttle: float | None = None,
    max_runtime_seconds: int | None = None,
    resume: bool = False,
    backup_dir: str | None = None,
    adapters: Sequence[QfqDailyAdapter] | None = None,
    now: datetime | None = None,
    budget_provider: Callable[[], dict | None] | None = None,
    progress: Callable[[dict], None] | None = None,
) -> dict:
    """非日线频率 refresh 分派 seam（#364 接线；T4/T5 已各自填实）。

    `60` → `run_minute60_refresh`（60 分钟 qfq 本地自算）；
    `w` → `run_weekly_refresh`（干净票本地聚合 / 混合隔离票上游直取）。
    非 d 频率绝不落入日线 `stock_daily_qfq` 链路。
    """
    if frequency == "60":
        return run_minute60_refresh(
            code=code, end=end, reason=reason, start=start,
            report_dir=report_dir, throttle=throttle,
            max_runtime_seconds=max_runtime_seconds, resume=resume,
            backup_dir=backup_dir, adapters=adapters, now=now,
            budget_provider=budget_provider, progress=progress,
        )
    if frequency == "w":
        return run_weekly_refresh(
            code=code, end=end, reason=reason, start=start,
            report_dir=report_dir, throttle=throttle,
            max_runtime_seconds=max_runtime_seconds, resume=resume,
            backup_dir=backup_dir, adapters=adapters, now=now,
            budget_provider=budget_provider, progress=progress,
        )
    raise ValueError(f"不支持的 frequency: {frequency!r}")


def run_minute60_refresh(**_kwargs: Any) -> dict:
    """T4：60 分钟 qfq 本地自算刷新（#365，spec #354 §2.3，ADR 0030 §2）。"""
    from .minute60_qfq import run_minute60_refresh as _run

    return _run(**_kwargs)


def run_weekly_refresh(**kwargs: Any) -> dict:
    """T5 周线双来源刷新（#366）：按日线状态分流到来源 A/B（实现见 weekly_qfq）。"""
    from .weekly_qfq import run_weekly_refresh as _run_weekly_refresh

    return _run_weekly_refresh(**kwargs)
