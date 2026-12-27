"""qfq 回填测试工件：固定时钟、fake 适配器、payload 构造器与 runner（#243）。

这些工件原在 `tests/test_qfq_backfill.py` 内定义，被 `test_qfq_backup` 与
`test_direct_delivery` 以 `from test_qfq_backfill import ...` 取用（测试文件互相
import）。#243 起集中在同套件的这个模块，测试文件各自 import。

放在 `tests/cli/` 而不是 `tests/support/`：它依赖 `qstock_cli.qfq_backfill` 与
`qstock_cli.adapters.baostock_adapter`，不是中立设施——support 只放不带入口依赖的
fake/行构造器/录制响应/PG 生命周期。本模块不含 `test_` 名（不被收集）。
"""

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from qstock_core.domain.errors import FetchError
from qstock_cli.adapters.baostock_adapter import (
    map_minute60_rows,
    map_qfq_rows,
    map_weekly_rows,
)
from qstock_cli.qfq_backfill import (
    FIELDS,
    MINUTE60_FIELDS,
    WEEKLY_FIELDS,
    run_qfq_backfill,
)

TZ8 = timezone(timedelta(hours=8))
# 固定时钟与固定窗口：用例不读墙钟，任何日期跑都同一结果
NOW = datetime(2026, 11, 20, 20, 0, tzinfo=TZ8)
END = "20261119"
START = "20050101"
MINUTE60_START = "20260101"
# 60 分钟线固定 4 个 bar 收盘时刻（#346 P8 实测；bar_time 为上游 17 位原串）
BAR_TIME_SUFFIXES = ("103000000", "113000000", "140000000", "150000000")


class FakeQfqAdapter:
    name = "baostock"

    def __init__(
        self,
        responses=None,
        *,
        minute60_responses=None,
        minute60_qfq_responses=None,
        weekly_responses=None,
    ):
        self.responses = responses or {}
        self.minute60_responses = minute60_responses or {}
        self.minute60_qfq_responses = minute60_qfq_responses or {}
        self.weekly_responses = weekly_responses or {}
        self.calls = []

    def fetch_qfq_daily_result(self, stock_code, start, end):
        self.calls.append((stock_code, start, end))
        result = self.responses.get(stock_code)
        if isinstance(result, Exception):
            raise result
        if result is None:
            raise FetchError(f"没有 fake 响应: {stock_code}")
        return result

    def fetch_qfq_minute60_result(self, stock_code, start, end, *, adjustflag="3"):
        self.calls.append((stock_code, start, end))
        if adjustflag == "2":
            result = self.minute60_qfq_responses.get(stock_code)
            if result is None and stock_code in self.minute60_responses:
                raw = self.minute60_responses[stock_code]
                result = (
                    raw if isinstance(raw, Exception) else minute60_qfq_from_raw(raw)
                )
        else:
            result = self.minute60_responses.get(stock_code)
        if isinstance(result, Exception):
            raise result
        if result is None:
            raise FetchError(f"没有 fake 60 分钟响应: {stock_code}")
        return result

    def fetch_weekly_result(self, stock_code, start, end):
        self.calls.append((stock_code, start, end))
        result = self.weekly_responses.get(stock_code)
        if isinstance(result, Exception):
            raise result
        if result is None:
            raise FetchError(f"没有 fake 周线响应: {stock_code}")
        return result


class NoCallAdapter(FakeQfqAdapter):
    def fetch_qfq_daily_result(self, stock_code, start, end):
        self.calls.append((stock_code, start, end))
        raise AssertionError("该路径不应触达上游")

    def fetch_qfq_minute60_result(self, stock_code, start, end, *, adjustflag="3"):
        self.calls.append((stock_code, start, end))
        raise AssertionError("该路径不应触达上游")

    def fetch_weekly_result(self, stock_code, start, end):
        self.calls.append((stock_code, start, end))
        raise AssertionError("该路径不应触达上游")


def bs_code(code: str) -> str:
    return f"sh.{code}" if code.startswith("6") else f"sz.{code}"


def raw_row(code: str, day: str, close: str = "10.1234567891") -> list[str]:
    return [
        day, bs_code(code), close, close, close, close, "9.8765432109",
        "1000", "123456.7890", "2", "1.25", "1", "0.50", "0",
    ]


def days_from(count: int, start: date = date(2020, 1, 1)) -> list[str]:
    return [
        (start + timedelta(days=index)).strftime("%Y-%m-%d")
        for index in range(count)
    ]


def qfq_payload(
    code: str, days: list[str], *, pages: int | None = None, close: str = "10.1234567891"
) -> dict:
    raw_rows = [raw_row(code, day, close) for day in days]
    if pages is None:
        pages = max(1, (len(raw_rows) + 1999) // 2000)
    return {
        "fields": list(FIELDS),
        "raw_rows": raw_rows,
        "rows": map_qfq_rows(list(FIELDS), raw_rows),
        "pages": pages,
    }


def minute60_payload(
    code: str,
    days: list[str],
    *,
    pages: int | None = None,
    close: str = "10.1234567891",
    volume: str = "1000",
    amount: str = "123456.7890",
    zero_days: set[str] | None = None,
) -> dict:
    """60 分钟线完整响应（每交易日 4 根；停牌日 4 根全 0 行原样保留）。"""
    fields = list(MINUTE60_FIELDS)
    raw_rows: list[list[str]] = []
    zero = zero_days or set()
    for day in days:
        compact = day.replace("-", "")
        is_zero = day in zero
        bar_close = "0" if is_zero else close
        bar_volume = "0" if is_zero else volume
        bar_amount = "0" if is_zero else amount
        for suffix in BAR_TIME_SUFFIXES:
            raw_rows.append([
                day,
                compact + suffix,
                bs_code(code),
                bar_close,
                bar_close,
                bar_close,
                bar_close,
                bar_volume,
                bar_amount,
                "3",
            ])
    if pages is None:
        pages = max(1, (len(raw_rows) + 1999) // 2000)
    return {
        "fields": fields,
        "raw_rows": raw_rows,
        "rows": map_minute60_rows(fields, raw_rows),
        "pages": pages,
    }


def minute60_qfq_from_raw(payload: dict, *, unadjusted_days=()) -> dict:
    """把 60 分钟 raw 载荷改写成上游 qfq 形态（默认 adjustflag→2；#451 测试辅助）。

    `unadjusted_days` 指定仍保留 adjustflag=3 的日期（如上市首日混合 flag，
    2026-12-27 生产实测 688808）。
    """
    fields = list(payload["fields"])
    idx = fields.index("adjustflag")
    keep3 = {str(day).replace("-", "") for day in unadjusted_days}
    raw_rows = [
        list(row[:idx])
        + ["3" if str(row[0]).replace("-", "") in keep3 else "2"]
        + list(row[idx + 1:])
        for row in payload["raw_rows"]
    ]
    return {
        "fields": fields,
        "raw_rows": raw_rows,
        "rows": map_minute60_rows(fields, raw_rows),
        "pages": payload["pages"],
    }


def minute60_qfq_payload(
    code: str, days: list[str], *, unadjusted_days=(), **kwargs
) -> dict:
    """60 分钟上游前复权载荷（#451：逐行 adjustflag 2/3 混合允许）。"""
    return minute60_qfq_from_raw(
        minute60_payload(code, days, **kwargs),
        unadjusted_days=unadjusted_days,
    )


def weekly_raw_row(code: str, day: str, close: str = "10.1234567891") -> list[str]:
    return [
        day, bs_code(code), close, close, close, close,
        "1000", "123456.7890", "2", "1.25", "0.50",
    ]


def weekly_payload(
    code: str, days: list[str], *, pages: int | None = None,
    close: str = "10.1234567891",
) -> dict:
    fields = list(WEEKLY_FIELDS)
    raw_rows = [weekly_raw_row(code, day, close) for day in days]
    if pages is None:
        pages = max(1, (len(raw_rows) + 1999) // 2000)
    return {
        "fields": fields,
        "raw_rows": raw_rows,
        "rows": map_weekly_rows(fields, raw_rows),
        "pages": pages,
    }


def run_backfill(report_dir: Path, adapter, *, codes=("600519", "000001"), **kwargs):
    kwargs.setdefault("throttle", 0)
    if "start" not in kwargs:
        kwargs["start"] = (
            MINUTE60_START if kwargs.get("frequency") == "60" else START
        )
    kwargs.setdefault("end", END)
    return run_qfq_backfill(
        codes=None if codes is None else list(codes),
        report_dir=str(report_dir),
        adapters=[adapter],
        now=NOW,
        **kwargs,
    )
