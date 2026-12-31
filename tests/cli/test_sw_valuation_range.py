"""申万每日分析报表有界区间回补（issue #499/#501）。

覆盖：季度切窗、区间默认节流/分页参数、多窗口幂等写库与台账、
单窗口失败不中断整轮并在汇总与退出码体现。
"""

import json

import psycopg2
import pytest
from qstock_cli import scheduler
from qstock_cli.ddl import ensure_schema
from qstock_cli.tools_morning import (
    _quarter_windows,
    fetch_sw_board_valuation_range,
)
from qstock_core.domain.errors import FetchError
from tests.support.fakes import SW_VALUATION_ROWS


def _count(dsn: str, sql: str, args: tuple = ()) -> int:
    conn = psycopg2.connect(dsn)
    try:
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchone()[0]
    finally:
        conn.close()


class _WindowFake:
    name = "swsresearch"

    def __init__(self, fail_starts=()):
        self.fail_starts = set(fail_starts)
        self.calls = []

    def fetch_sw_board_analysis(self, start, end, **kwargs):
        self.calls.append((start, end, kwargs))
        if start in self.fail_starts:
            raise FetchError("synthetic timeout")
        return [dict(r, trade_date=end) for r in SW_VALUATION_ROWS]


def test_quarter_windows_full_and_partial_year():
    assert _quarter_windows("20240101", "20241231") == [
        ("20240101", "20240331"),
        ("20240401", "20240630"),
        ("20240701", "20240930"),
        ("20241001", "20241231"),
    ]
    assert _quarter_windows("20240215", "20240510") == [
        ("20240215", "20240331"),
        ("20240401", "20240510"),
    ]


def test_range_backfill_writes_idempotently_and_records_ledger(pg_test):
    fake = _WindowFake()
    first = fetch_sw_board_valuation_range(
        "20240101", "20240630", sw_adapters=[fake]
    )
    assert first["status"] == "ok"
    assert first["windows_total"] == 2 and first["windows_ok"] == 2
    assert first["rows"] == 4
    assert fake.calls[0][2]["page_size"] == 2000
    assert fake.calls[0][2]["max_pages"] == 50
    assert fake.calls[0][2]["retry_backoff_s"] == (5.0, 15.0, 45.0)
    assert fake.calls[0][2]["require_complete"] is True
    assert first["request_interval_s"] == 2.0

    second = fetch_sw_board_valuation_range(
        "20240101", "20240630", sw_adapters=[fake]
    )
    assert second["status"] == "ok"
    assert second["rows"] == 4
    assert _count(pg_test, "SELECT count(*) FROM sw_board_valuation") == 4
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT dividend_yield, float_cap, pe_ratio FROM sw_board_valuation"
                " WHERE trade_date=%s AND board_code=%s",
                ("20240331", "801010"),
            )
            row = cur.fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row[0] == pytest.approx(1.43)
    assert row[1] == pytest.approx(5_664_540_000.0, rel=1e-6)
    assert row[2] == pytest.approx(78.88)
    assert (
        _count(
            pg_test,
            "SELECT count(*) FROM collection_log"
            " WHERE section='sw_board_valuation' AND status='ok'"
            " AND detail LIKE 'range_backfill: %%'",
        )
        == 4
    )


def test_range_backfill_single_window_failure_continues_and_reports(pg_test):
    fake = _WindowFake(fail_starts={"20240401"})
    result = fetch_sw_board_valuation_range(
        "20240101", "20240630", sw_adapters=[fake]
    )
    assert result["status"] == "error"
    assert result["windows_total"] == 2
    assert result["windows_ok"] == 1
    assert result["windows_failed"] == 1
    assert result["rows"] == 2
    assert result["failures"][0]["start"] == "20240401"
    assert _count(pg_test, "SELECT count(*) FROM sw_board_valuation") == 2
    assert (
        _count(
            pg_test,
            "SELECT count(*) FROM collection_log"
            " WHERE section='sw_board_valuation' AND status='error'"
            " AND trade_date='20240630'",
        )
        == 1
    )


def test_range_backfill_rejects_interval_below_floor(pg_test):
    for bad in (1.0, float("nan"), float("inf")):
        result = fetch_sw_board_valuation_range(
            "20240101", "20240131",
            sw_adapters=[_WindowFake()], request_interval_s=bad,
        )
        assert result["status"] == "error", bad
        assert "1.5" in result["error"]


def test_range_backfill_rejects_non_positive_paging(pg_test):
    for kwargs in ({"page_size": 0}, {"max_pages": 0}):
        result = fetch_sw_board_valuation_range(
            "20240101", "20240131", sw_adapters=[_WindowFake()], **kwargs
        )
        assert result["status"] == "error", kwargs


def test_range_backfill_stops_after_three_consecutive_failed_windows(pg_test):
    fake = _WindowFake(fail_starts={
        "20230101", "20230401", "20230701", "20231001",
    })
    result = fetch_sw_board_valuation_range(
        "20230101", "20241231", sw_adapters=[fake]
    )
    assert result["status"] == "error"
    # 8 个季度窗口：前 3 个尝试并失败后熔断，剩余 5 个标记 skipped 且不再请求
    assert len(fake.calls) == 3
    assert result["windows_total"] == 8
    assert result["windows_failed"] == 8
    skipped = [f for f in result["failures"] if f.get("skipped")]
    assert len(skipped) == 5
    assert result["rows"] == 0


def test_cli_sw_boards_valuation_range_dispatch_and_validations(
    pg_test, capsys, monkeypatch
):
    created_kwargs = []

    def _make_adapter(**kwargs):
        created_kwargs.append(kwargs)
        return _WindowFake(fail_starts={"20240401"})

    monkeypatch.setattr(
        "qstock_cli.adapters.sw_adapter.SwSResearchAdapter", _make_adapter
    )
    rc = scheduler.main(
        [
            "sw-boards", "--valuation",
            "--start", "20240101", "--end", "20240630",
        ],
        adapters=[],
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert out["job"] == "sw-boards" and out["mode"] == "valuation_range"
    assert out["status"] == "error" and out["windows_failed"] == 1
    assert created_kwargs[-1] == {"request_interval_s": 2.0}

    rc = scheduler.main(
        [
            "sw-boards", "--valuation",
            "--start", "20240101", "--end", "20240630",
            "--interval", "3.0",
        ],
        adapters=[],
    )
    capsys.readouterr()
    assert rc == 1
    assert created_kwargs[-1] == {"request_interval_s": 3.0}

    bad_cases = [
        ["sw-boards", "--start", "20240101", "--end", "20240630"],
        ["sw-boards", "--valuation", "--start", "20240101"],
        ["sw-boards", "--valuation", "--start", "20240101",
         "--end", "20240630", "--interval", "1.0"],
        ["sw-boards", "--valuation", "--start", "20240101",
         "--end", "20240630", "--page-size", "0"],
        ["sw-boards", "--valuation", "--start", "20240101",
         "--end", "20240630", "--interval", "nan"],
        ["sw-boards", "--valuation", "--start", "20240101",
         "--end", "20240630", "--interval", "inf"],
        ["sw-boards", "--valuation", "--date", "20240102",
         "--start", "20240101", "--end", "20240630"],
    ]
    for args in bad_cases:
        rc = scheduler.main(args, adapters=[])
        out = json.loads(capsys.readouterr().out)
        assert rc == 2, args
        assert out["status"] == "error"
