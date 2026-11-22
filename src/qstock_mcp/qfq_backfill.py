"""qfq 全市场初始化入口的核心决策（issue #211）。

设计见 `docs/qfq-cli-design.md`；本模块只放可测试的核心层，CLI 注册与
参数映射在 `scheduler.py`，SQL 细节在 `repository.py`。

Universe 口径（ADR 0021 §1.1）：默认只取沪深 A 股，北交所 4/8/9 显式排除并
记录，不计入失败；北交所的数据路径与 opt-in 归 #168，本模块不实现。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Iterable

from .adapters.base import is_bse_code
from .dates import is_trading_day, normalize_date, today_str

_TZ8 = timezone(timedelta(hours=8))
_CLOSE = time(15, 0)


@dataclass(frozen=True)
class Universe:
    """一次运行的固定 Universe：选中代码与被排除的北交所代码。"""

    codes: tuple[str, ...]
    excluded: tuple[str, ...]


def select_universe(codes: Iterable[str]) -> Universe:
    """排序去重后固定 Universe，默认排除北交所 4/8/9。"""
    normalized = sorted({str(code).strip() for code in codes if str(code).strip()})
    selected = tuple(code for code in normalized if not is_bse_code(code))
    excluded = tuple(code for code in normalized if is_bse_code(code))
    return Universe(codes=selected, excluded=excluded)


def resolve_end(end: str, *, now: datetime | None = None) -> str:
    """校验 --end：不得晚于今天；交易日当日仅在收盘后（15:00 起）允许。"""
    end_d = normalize_date(end)
    current = (now or datetime.now(_TZ8)).astimezone(_TZ8)
    today = today_str(current)
    if end_d > today:
        raise ValueError(f"--end({end_d}) 不能晚于今天({today})")
    if end_d == today and is_trading_day(today) and current.time() < _CLOSE:
        raise ValueError(
            f"--end({end_d}) 为当日时必须在收盘后（15:00 起）；"
            "上游未就绪按空/缺数据处理"
        )
    return end_d
