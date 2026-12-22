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
)


def run_qfq_refresh(
    *,
    code: str,
    end: str | None = None,
    reason: str | None = None,
    start: str = DEFAULT_START,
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
) -> dict:
    """默认日线路径一字不变；`--frequency 60|w` 经 `run_frequency_refresh` 分派。"""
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
        codes=None if resume else [code], start=start, end=end, reason=reason,
        report_dir=report_dir, throttle=throttle,
        max_runtime_seconds=max_runtime_seconds, resume=resume,
        backup_dir=backup_dir, adapters=adapters, now=now,
        budget_provider=budget_provider, progress=progress,
        operation=REFRESH_TOOL,
        allow_full_history_test=allow_full_history_test,
        frequency=frequency,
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
    """非日线频率 refresh 分派 seam（#364 接线；T4/T5 填实各自 hook）。

    T4 接入 `run_minute60_refresh`（60 分钟 qfq 本地自算），T5 接入
    `run_weekly_refresh`（干净票本地聚合 / 混合隔离票上游直取）。当前两者均
    返回结构化 `unsupported`，保证非 d 频率绝不落入日线 `stock_daily_qfq` 链路。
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


def _refresh_not_implemented(frequency: str) -> dict:
    return {
        "status": "error",
        "stage": "unsupported",
        "job": REFRESH_TOOL,
        "frequency": frequency,
        "error": (
            f"qfq-refresh --frequency {frequency} 尚未实现（#365/#366 接入）；"
            "尚无任何写入"
        ),
        "error_kind": "unsupported",
    }


def run_minute60_refresh(**_kwargs: Any) -> dict:
    """T4：60 分钟 qfq 本地自算刷新（#365，spec #354 §2.3，ADR 0030 §2）。"""
    from .minute60_qfq import run_minute60_refresh as _run

    return _run(**_kwargs)


def run_weekly_refresh(**kwargs: Any) -> dict:
    """T5 周线双来源刷新（#366）：按日线状态分流到来源 A/B（实现见 weekly_qfq）。"""
    from .weekly_qfq import run_weekly_refresh as _run_weekly_refresh

    return _run_weekly_refresh(**kwargs)
