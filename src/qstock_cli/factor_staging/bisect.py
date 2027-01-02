"""财报/公告窄窗切分与自动二分（C8 / Spec §5.1：段行数 <100 硬断言）。"""

from __future__ import annotations

from datetime import date, datetime, timedelta


def _d(ymd: str) -> date:
    return datetime.strptime(str(ymd).replace("-", ""), "%Y%m%d").date()


def _ymd(d: date) -> str:
    return d.strftime("%Y%m%d")


def bisect_windows(start_ymd: str, end_ymd: str, *, window_years: int = 4, window_days: int | None = None) -> list[tuple[str, str]]:
    """把 [start_ymd, end_ymd] 切成互不重叠、无缝衔接的闭区间窄窗（默认 ≤4 年）。"""
    d0, d1 = _d(start_ymd), _d(end_ymd)
    if d0 > d1:
        raise ValueError(f"窗口起点晚于终点: {start_ymd} > {end_ymd}")
    if window_years < 1 and not window_days:
        raise ValueError("window_years 或 window_days 至少一个为正")
    out: list[tuple[str, str]] = []
    cur = d0
    while cur <= d1:
        if window_days:
            nxt_last = cur + timedelta(days=int(window_days) - 1)
        else:
            try:
                nxt = cur.replace(year=cur.year + int(window_years))
            except ValueError:  # 2月29日
                nxt = cur.replace(month=3, day=1, year=cur.year + int(window_years))
            nxt_last = nxt - timedelta(days=1)
        end = min(nxt_last, d1)
        out.append((_ymd(cur), _ymd(end)))
        cur = end + timedelta(days=1)
    return out


def midpoint_split(start_ymd: str, end_ymd: str) -> tuple[tuple[str, str], tuple[str, str]]:
    """把闭区间 `[s, e]` 对半切成 `[s, mid]` 与 `[mid+1, e]`；单日区间不可再分时报 ValueError。"""
    d0, d1 = _d(start_ymd), _d(end_ymd)
    if d0 >= d1:
        raise ValueError(f"单日窗口 {start_ymd} 无法继续二分")
    mid = d0 + timedelta(days=(d1 - d0).days // 2)
    return (_ymd(d0), _ymd(mid)), (_ymd(mid + timedelta(days=1)), _ymd(d1))
