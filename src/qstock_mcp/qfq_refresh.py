"""单票 qfq 恢复入口（#214 人工恢复、#227 候选核验恢复）。"""

from __future__ import annotations

from datetime import datetime
from typing import Callable, Sequence

from .adapters.base import QfqDailyAdapter
from .qfq_backfill import DEFAULT_START, REFRESH_TOOL, _run_qfq_operation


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
) -> dict:
    result = _run_qfq_operation(
        codes=None if resume else [code], start=start, end=end, reason=reason,
        report_dir=report_dir, throttle=throttle,
        max_runtime_seconds=max_runtime_seconds, resume=resume,
        backup_dir=backup_dir, adapters=adapters, now=now,
        budget_provider=budget_provider, progress=progress,
        operation=REFRESH_TOOL,
        allow_full_history_test=allow_full_history_test,
    )
    result["job"] = REFRESH_TOOL
    return result
