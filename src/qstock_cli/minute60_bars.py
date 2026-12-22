"""60 分钟线 bar 时刻判据（轻量纯函数；adapter 校验与 coverage 读路径共用）。

标准 bar 收盘时刻后缀 10:30 / 11:30 / 14:00 / 15:00；`bar_time` 为上游 17 位
原串（`YYYYMMDD` + `HHMMSSsss`）。本模块不依赖 DB/适配器链，避免只读覆盖核验
引入重依赖；两处调用共享同一份「标准后缀 + 非法/重复/非标准」定义。
"""

from __future__ import annotations

from typing import Mapping, Sequence

MINUTE60_BAR_SUFFIXES = ("103000000", "113000000", "140000000", "150000000")


def classify_minute60_bar_times(
    day_bars: Mapping[str, Sequence[str]],
) -> dict:
    """按交易日汇总 bar_time 合法性/重复/非标准后缀/缺失标准后缀。

    输入 `day_bars`: `trade_date -> [bar_time, ...]`（保留重复行）。
    只看 bar 时刻，不看价格/成交量（停牌日有 bar 时照常计入，0 行日由调用方披露）。
    """
    days: dict[str, int] = {}
    day_suffixes: dict[str, set[str]] = {}
    seen: set[tuple[str, str]] = set()
    duplicate_bars: list[list[str]] = []
    unexpected_bars: list[list[str]] = []
    invalid_bar_times: list[list[str]] = []
    for day, bar_times in day_bars.items():
        for bar_time in bar_times:
            days[day] = days.get(day, 0) + 1
            if (
                len(bar_time) != 17
                or not bar_time.isdigit()
                or bar_time[:8] != day
            ):
                invalid_bar_times.append([day, bar_time])
                continue
            key = (day, bar_time)
            if key in seen:
                duplicate_bars.append([day, bar_time])
                continue
            seen.add(key)
            suffix = bar_time[8:]
            day_suffixes.setdefault(day, set()).add(suffix)
            if suffix not in MINUTE60_BAR_SUFFIXES:
                unexpected_bars.append([day, bar_time])
    missing_bars: dict[str, list[str]] = {}
    for day in sorted(days):
        present = day_suffixes.get(day, set())
        missing = [
            suffix for suffix in MINUTE60_BAR_SUFFIXES if suffix not in present
        ]
        if missing:
            missing_bars[day] = missing
    return {
        "days": {day: days[day] for day in sorted(days)},
        "missing_bars": missing_bars,
        "unexpected_bars": sorted(unexpected_bars),
        "duplicate_bars": sorted(duplicate_bars),
        "invalid_bar_times": sorted(invalid_bar_times),
    }
