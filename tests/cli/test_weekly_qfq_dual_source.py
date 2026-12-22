"""#366（T5，spec #354 §2.3 / ADR 0030 §3）：周线双来源写入链。

覆盖：
- 干净票来源 A `local_derived`：纯 SQL 聚合（0 上游请求）、跨月周、缺周五的周、
  换手率 NULL 求和、整周停牌零量零换手、首日 preclose 缺失/为 0 的边界；
- 非混合 pending 票：不派生、不写、披露；
- 混合隔离票来源 B `upstream_weekly`：`qfq-refresh --frequency w` 走上游整票替换，
  来源 A 门禁不拦截；上游失败/混合 adjustflag/分页不完整 → 保留旧行；
- 批量本地重算与双来源固定入口（默认不静默发上游请求）；
- `run_weekly_catchup` 有界重算（基线边界周完整聚合、绝不写日线表）。
"""

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import psycopg2
import pytest

from qstock_cli.adapters.baostock_adapter import map_weekly_rows
from qstock_cli.qfq_backfill import WEEKLY_FIELDS, FIELDS
from qstock_cli.qfq_refresh import run_weekly_refresh
from qstock_cli.qfq_catchup_gate import run_weekly_catchup
from qstock_cli.weekly_qfq import (
    build_weekly_dual_source,
    classify_daily_window,
    derive_weekly_rows,
    recompute_weekly_from_daily,
)
from qstock_core.domain.errors import FetchError

from tests.cli.qfq_workbench import weekly_payload

TZ8 = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 20, 20, 0, tzinfo=TZ8)
START = "20120101"


# --------------------------------------------------------------------- helpers

class RecordingWeeklyAdapter:
    """只有 `fetch_weekly_result` 的 fake；任何日线抓取都直接失败。"""

    name = "baostock"

    def __init__(self, responses=None, *, fail_on_call: bool = False):
        self.responses = dict(responses or {})
        self.fail_on_call = fail_on_call
        self.calls = []

    def fetch_weekly_result(self, stock_code, start, end):
        self.calls.append((stock_code, start, end))
        if self.fail_on_call:
            raise AssertionError(f"该路径不得触达上游: {stock_code}")
        result = self.responses.get(stock_code)
        if isinstance(result, Exception):
            raise result
        if result is None:
            raise AssertionError(f"没有 fake 周线响应: {stock_code}")
        return result

    def fetch_qfq_daily_result(self, stock_code, start, end):
        raise AssertionError("周线链路不得调用日线抓取")


def _connect(dsn):
    return psycopg2.connect(dsn)


def _fetch(dsn, sql, args=()):
    conn = _connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall()
    finally:
        conn.close()


def _seed_daily(dsn, rows):
    """rows: dict(code, date, open, high, low, close, preclose, volume, amount,
    turnover_rate, adjustflag, adjustment_status, anchor, source)。"""
    conn = _connect(dsn)
    try:
        with conn.cursor() as cur:
            for row in rows:
                cur.execute(
                    "INSERT INTO stock_daily_qfq ("
                    " stock_code, trade_date, open, high, low, close, preclose,"
                    " volume, amount, adjustflag, turnover_rate, tradestatus,"
                    " change_percent, is_st, source, value_origin,"
                    " qfq_anchor_date, adjustment_status)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        row["code"],
                        row["date"],
                        row.get("open"),
                        row.get("high"),
                        row.get("low"),
                        row.get("close"),
                        row.get("preclose"),
                        row.get("volume"),
                        row.get("amount"),
                        row.get("adjustflag", 2),
                        row.get("turnover_rate"),
                        row.get("tradestatus", 1),
                        row.get("change_percent", 0.0),
                        row.get("is_st"),
                        row.get("source", "baostock"),
                        row.get("value_origin", "upstream_qfq"),
                        row.get("anchor", "20240105"),
                        row.get("adjustment_status"),
                    ),
                )
        conn.commit()
    finally:
        conn.close()


def _seed_weekly(dsn, stock_code, rows):
    conn = _connect(dsn)
    try:
        with conn.cursor() as cur:
            for row in rows:
                cur.execute(
                    "INSERT INTO stock_weekly_qfq ("
                    " stock_code, trade_date, open, high, low, close, preclose,"
                    " volume, amount, adjustflag, turnover_rate, change_percent,"
                    " tradestatus, is_st, source, value_origin, qfq_anchor_date,"
                    " adjustment_status)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        stock_code,
                        row["date"],
                        row.get("open", 1.0),
                        row.get("high", 1.0),
                        row.get("low", 1.0),
                        row.get("close", 1.0),
                        None,
                        row.get("volume", 0),
                        row.get("amount", 0.0),
                        row.get("adjustflag", 2),
                        row.get("turnover_rate", 0.0),
                        row.get("change_percent", 0.0),
                        None,
                        None,
                        row.get("source", "local_derived"),
                        row.get("value_origin", "local_derived"),
                        row.get("anchor"),
                        row.get("adjustment_status"),
                    ),
                )
        conn.commit()
    finally:
        conn.close()


_WEEKLY_SELECT = (
    "SELECT trade_date, open, high, low, close, preclose, volume, amount,"
    " adjustflag, turnover_rate, change_percent, tradestatus, is_st, source,"
    " value_origin, qfq_anchor_date, adjustment_status"
    " FROM stock_weekly_qfq WHERE stock_code=%s ORDER BY trade_date"
)


def _weekly_rows(dsn, stock_code):
    columns = (
        "trade_date", "open", "high", "low", "close", "preclose", "volume",
        "amount", "adjustflag", "turnover_rate", "change_percent",
        "tradestatus", "is_st", "source", "value_origin", "qfq_anchor_date",
        "adjustment_status",
    )
    return [
        dict(zip(columns, row))
        for row in _fetch(dsn, _WEEKLY_SELECT, (stock_code,))
    ]


def _clean_week_rows(code="600519", anchor="20240105"):
    """两周干净日线：第 1 周跨年（首日 20240102）+ 第 2 周缺周五（末日周四 20240201）。"""
    return [
        # 第 1 周 20240102(二)~20240105(五)
        dict(code=code, date="20240102", open=10.0, high=10.8, low=9.8,
             close=10.5, preclose=9.5, volume=100, amount=100.25, turnover_rate=1.25),
        dict(code=code, date="20240103", open=10.5, high=11.25, low=10.4,
             close=11.0, preclose=10.5, volume=200, amount=200.5, turnover_rate=None),
        dict(code=code, date="20240104", open=11.0, high=11.5, low=10.9,
             close=11.2, preclose=11.0, volume=150, amount=150.75, turnover_rate=0.75),
        dict(code=code, date="20240105", open=11.2, high=12.0, low=11.1,
             close=11.8, preclose=11.2, volume=300, amount=300.0, turnover_rate=1.0),
        # 第 2 周 20240129(一)~20240201(四)；周五 20240202 无日线行（假期模拟）
        dict(code=code, date="20240129", open=20.0, high=21.0, low=19.5,
             close=20.5, preclose=20.0, volume=10, amount=10.0, turnover_rate=0.5),
        dict(code=code, date="20240130", open=20.5, high=22.0, low=20.0,
             close=21.0, preclose=20.5, volume=20, amount=20.0, turnover_rate=0.5),
        dict(code=code, date="20240131", open=21.0, high=21.5, low=20.8,
             close=21.2, preclose=21.0, volume=30, amount=30.0, turnover_rate=0.5),
        dict(code=code, date="20240201", open=21.2, high=22.5, low=21.0,
             close=22.0, preclose=21.2, volume=40, amount=40.0, turnover_rate=0.5),
    ]


# --------------------------------------------------------- 来源 A 本地聚合派生

def test_clean_stock_weekly_derived_by_pure_sql_zero_upstream(pg_test, tmp_path):
    _seed_daily(pg_test, _clean_week_rows())
    adapter = RecordingWeeklyAdapter(fail_on_call=True)

    out = run_weekly_refresh(
        code="600519", start=START, end="20240202", reason="weekly local build",
        report_dir=str(tmp_path / "refresh"), adapters=[adapter], now=NOW,
    )

    assert out["status"] == "ok", out
    assert out["frequency"] == "w"
    assert out["value_origin"] == "local_derived"
    assert out["source_mode"] == "local_derived"
    assert out["rows_written"] == 2
    assert out["requests"] == 0
    assert adapter.calls == []

    rows = _weekly_rows(pg_test, "600519")
    assert [row["trade_date"] for row in rows] == ["20240105", "20240201"]

    first = rows[0]
    assert float(first["open"]) == pytest.approx(10.0)
    assert float(first["high"]) == pytest.approx(12.0)
    assert float(first["low"]) == pytest.approx(9.8)
    assert float(first["close"]) == pytest.approx(11.8)
    assert first["volume"] == 750
    assert float(first["amount"]) == pytest.approx(751.5)
    assert float(first["turnover_rate"]) == pytest.approx(3.0)
    expected_change = (11.8 - 9.5) / 9.5 * 100
    assert float(first["change_percent"]) == pytest.approx(expected_change, abs=1e-9)
    assert first["adjustflag"] == 2
    assert first["preclose"] is None
    assert first["tradestatus"] is None
    assert first["is_st"] is None
    assert first["source"] == "local_derived"
    assert first["value_origin"] == "local_derived"
    assert first["qfq_anchor_date"] == "20240105"
    assert first["adjustment_status"] is None

    second = rows[1]
    # 缺周五 → trade_date 取该周最后一个有日线行的交易日（周四），不是周五
    assert second["trade_date"] == "20240201"
    assert float(second["open"]) == pytest.approx(20.0)
    assert float(second["high"]) == pytest.approx(22.5)
    assert float(second["low"]) == pytest.approx(19.5)
    assert float(second["close"]) == pytest.approx(22.0)
    assert second["volume"] == 100
    assert float(second["amount"]) == pytest.approx(100.0)
    assert float(second["turnover_rate"]) == pytest.approx(2.0)
    assert float(second["change_percent"]) == pytest.approx(10.0)
    assert second["qfq_anchor_date"] == "20240105"

    assert _fetch(
        pg_test,
        "SELECT count(*) FROM stock_weekly_qfq WHERE stock_code='600519'"
        " AND trade_date='20240202'",
    )[0][0] == 0


def test_derive_weekly_rows_matches_written_rows(pg_test):
    _seed_daily(pg_test, _clean_week_rows())
    conn = _connect(pg_test)
    try:
        derived = derive_weekly_rows(
            conn, "600519", start=START, end="20240202"
        )
    finally:
        conn.close()
    assert [row["trade_date"] for row in derived] == ["20240105", "20240201"]
    assert isinstance(derived[0]["open"], Decimal)
    assert derived[0]["open"] == Decimal("10.0000000000")
    assert derived[0]["change_percent"] == pytest.approx(
        (11.8 - 9.5) / 9.5 * 100, abs=1e-9
    )


def test_full_week_suspension_derives_zero_volume_and_turnover(pg_test):
    rows = [
        # 整周停牌：volume=0、turn 全 NULL、preclose 缺失
        dict(code="600519", date="20240304", open=0.0, high=0.0, low=0.0,
             close=0.0, preclose=None, volume=0, amount=0.0, turnover_rate=None,
             anchor="20240308"),
        dict(code="600519", date="20240305", open=0.0, high=0.0, low=0.0,
             close=0.0, preclose=0.0, volume=0, amount=0.0, turnover_rate=None,
             anchor="20240308"),
        # 下一周：turn 显式 0、首日 preclose=0（除零边界 → change_percent NULL）
        dict(code="600519", date="20240311", open=5.0, high=5.0, low=5.0,
             close=5.0, preclose=0.0, volume=0, amount=0.0, turnover_rate=0.0,
             anchor="20240315"),
        dict(code="600519", date="20240312", open=5.0, high=5.0, low=5.0,
             close=5.0, preclose=5.0, volume=0, amount=0.0, turnover_rate=0.0,
             anchor="20240315"),
    ]
    _seed_daily(pg_test, rows)
    adapter = RecordingWeeklyAdapter(fail_on_call=True)

    out = run_weekly_refresh(
        code="600519", start=START, end="20240315", adapters=[adapter], now=NOW,
    )

    assert out["status"] == "ok", out
    assert out["requests"] == 0
    assert adapter.calls == []
    written = _weekly_rows(pg_test, "600519")
    assert [row["trade_date"] for row in written] == ["20240305", "20240312"]
    for row in written:
        assert row["volume"] == 0
        assert float(row["turnover_rate"]) == 0.0
        assert row["change_percent"] is None
    assert written[0]["is_st"] is None
    assert written[0]["tradestatus"] is None
    assert written[0]["preclose"] is None


# ------------------------------------------------------------- pending 不派生

def test_pending_non_mixed_stock_not_derived_and_disclosed(pg_test, tmp_path):
    rows = _clean_week_rows()
    rows[1]["adjustment_status"] = "factor_unverified"
    _seed_daily(pg_test, rows)
    _seed_weekly(pg_test, "600519", [
        {"date": "20240105", "close": 1.23, "value_origin": "local_derived"},
    ])
    adapter = RecordingWeeklyAdapter(fail_on_call=True)

    out = run_weekly_refresh(
        code="600519", start=START, end="20240202", reason="pending check",
        report_dir=str(tmp_path / "pending"), adapters=[adapter], now=NOW,
    )

    assert out["status"] == "blocked", out
    assert out["error_kind"] == "pending_blocked"
    assert out["frequency"] == "w"
    assert out["rows_written"] == 0
    assert out["requests"] == 0
    assert out["value_origin"] is None
    assert out["source_mode"] is None
    assert out["classification"]["state"] == "pending"
    assert out["pending_rows"] == 1
    assert out["pending_statuses"] == ["factor_unverified"]
    assert out["disclosure"]
    assert adapter.calls == []

    # 既不重算也不删除既有周线行
    written = _weekly_rows(pg_test, "600519")
    assert len(written) == 1
    assert written[0]["trade_date"] == "20240105"
    assert float(written[0]["close"]) == pytest.approx(1.23)


def test_classify_daily_window_states(pg_test):
    _seed_daily(pg_test, [
        dict(code="600519", date="20240102", open=1, high=1, low=1, close=1,
             preclose=1, volume=1, amount=1),
        dict(code="301116", date="20240102", open=1, high=1, low=1, close=1,
             preclose=1, volume=1, amount=1, adjustflag=3),
        dict(code="000001", date="20240102", open=1, high=1, low=1, close=1,
             preclose=1, volume=1, amount=1, adjustment_status="reanchor_pending"),
    ])
    conn = _connect(pg_test)
    try:
        assert classify_daily_window(conn, "600519", START, "20240105")["state"] == "clean"
        mixed = classify_daily_window(conn, "301116", START, "20240105")
        assert mixed["state"] == "mixed_isolated"
        assert mixed["source_mode"] == "upstream_weekly"
        pending = classify_daily_window(conn, "000001", START, "20240105")
        assert pending["state"] == "pending"
        assert pending["source_mode"] is None
        assert classify_daily_window(conn, "600000", START, "20240105")["state"] == "no_daily_rows"
    finally:
        conn.close()


# ------------------------------------------- 来源 B：混合隔离票上游整票替换

def _mixed_daily_rows(code="301116"):
    return [
        dict(code=code, date="20240102", open=1.0, high=1.0, low=1.0, close=1.0,
             preclose=1.0, volume=1, amount=1.0, turnover_rate=1.0, adjustflag=3),
        dict(code=code, date="20240105", open=2.0, high=2.0, low=2.0, close=2.0,
             preclose=1.0, volume=2, amount=2.0, turnover_rate=1.0, adjustflag=2,
             adjustment_status="factor_unverified"),
        dict(code=code, date="20240112", open=3.0, high=3.0, low=3.0, close=3.0,
             preclose=2.0, volume=3, amount=3.0, turnover_rate=1.0, adjustflag=2),
    ]


def test_mixed_stock_routes_to_upstream_and_replaces_all_rows(pg_test):
    _seed_daily(pg_test, _mixed_daily_rows())
    _seed_weekly(pg_test, "301116", [
        {"date": "20231229", "close": 2.0, "value_origin": "upstream_weekly",
         "source": "baostock"},
        {"date": "20240105", "close": 1.0, "value_origin": "local_derived"},
    ])
    payload = weekly_payload(
        "301116", ["2024-01-05", "2024-01-12"], close="11.5"
    )
    adapter = RecordingWeeklyAdapter({"301116": payload})

    out = run_weekly_refresh(
        code="301116", start=START, end="20240112", reason="weekly upstream",
        adapters=[adapter], now=NOW,
    )

    assert out["status"] == "ok", out
    assert out["frequency"] == "w"
    assert out["value_origin"] == "upstream_weekly"
    assert out["source_mode"] == "upstream_weekly"
    assert out["rows_written"] == 2
    assert out["requests"] == 1
    assert adapter.calls == [("301116", START, "20240112")]
    assert out["mixed_isolated"] is True

    rows = _weekly_rows(pg_test, "301116")
    # 整票替换：旧 20231229 与旧 local_derived 行全部消失；trade_date 取上游周 date
    assert [row["trade_date"] for row in rows] == ["20240105", "20240112"]
    for row in rows:
        assert row["value_origin"] == "upstream_weekly"
        assert row["source"] == "baostock"
        assert row["adjustflag"] == 2
        assert float(row["open"]) == pytest.approx(11.5)
        assert float(row["high"]) == pytest.approx(11.5)
        assert float(row["low"]) == pytest.approx(11.5)
        assert float(row["close"]) == pytest.approx(11.5)
        assert row["volume"] == 1000
        assert float(row["amount"]) == pytest.approx(12.3456789)
        assert float(row["turnover_rate"]) == pytest.approx(1.25)
        assert float(row["change_percent"]) == pytest.approx(0.50)
        assert row["preclose"] is None
        assert row["tradestatus"] is None
        assert row["is_st"] is None
        assert row["qfq_anchor_date"] is None
        assert row["adjustment_status"] is None


def test_source_b_fetch_failure_keeps_previous_rows(pg_test):
    _seed_daily(pg_test, _mixed_daily_rows())
    previous = [
        {"date": "20240105", "close": 4.25, "value_origin": "upstream_weekly",
         "source": "baostock"},
    ]
    _seed_weekly(pg_test, "301116", previous)
    adapter = RecordingWeeklyAdapter(
        {"301116": FetchError("upstream down", kind="connection")}
    )

    out = run_weekly_refresh(
        code="301116", start=START, end="20240112", adapters=[adapter], now=NOW,
    )

    assert out["status"] == "error", out
    assert out["error_kind"] == "upstream_unreachable"
    assert out["rows_written"] == 0
    assert out["requests"] == 1
    assert out["value_origin"] == "upstream_weekly"
    rows = _weekly_rows(pg_test, "301116")
    assert [row["trade_date"] for row in rows] == ["20240105"]
    assert float(rows[0]["close"]) == pytest.approx(4.25)


def test_source_b_unexpected_exception_keeps_previous_rows(pg_test):
    _seed_daily(pg_test, _mixed_daily_rows())
    _seed_weekly(pg_test, "301116", [
        {"date": "20240105", "close": 4.25, "value_origin": "upstream_weekly",
         "source": "baostock"},
    ])
    adapter = RecordingWeeklyAdapter({"301116": RuntimeError("boom")})

    out = run_weekly_refresh(
        code="301116", start=START, end="20240112", adapters=[adapter], now=NOW,
    )

    assert out["status"] == "error"
    assert out["error_kind"] == "fetch_failed"
    assert out["rows_written"] == 0
    rows = _weekly_rows(pg_test, "301116")
    assert [row["trade_date"] for row in rows] == ["20240105"]
    assert float(rows[0]["close"]) == pytest.approx(4.25)


def _mixed_adjustflag_payload(code="301116"):
    fields = list(WEEKLY_FIELDS)
    raw_rows = [
        ["2024-01-05", "sz.301116", "10.0", "10.0", "10.0", "10.0",
         "100", "1000", "3", "1.0", "0.5"],
        ["2024-01-12", "sz.301116", "11.0", "11.0", "11.0", "11.0",
         "200", "2000", "2", "1.0", "0.5"],
    ]
    return {
        "fields": fields,
        "raw_rows": raw_rows,
        "rows": map_weekly_rows(fields, raw_rows),
        "pages": 1,
    }


def test_source_b_mixed_adjustflag_response_rejected_old_rows_keep(pg_test):
    _seed_daily(pg_test, _mixed_daily_rows())
    _seed_weekly(pg_test, "301116", [
        {"date": "20240105", "close": 4.25, "value_origin": "upstream_weekly",
         "source": "baostock"},
    ])
    adapter = RecordingWeeklyAdapter(
        {"301116": _mixed_adjustflag_payload()}
    )

    out = run_weekly_refresh(
        code="301116", start=START, end="20240112", adapters=[adapter], now=NOW,
    )

    assert out["status"] == "error", out
    assert out["error_kind"] == "mixed_adjustflag_response"
    assert out["rows_written"] == 0
    assert out["requests"] == 1
    assert out["disclosure"]
    rows = _weekly_rows(pg_test, "301116")
    assert [row["trade_date"] for row in rows] == ["20240105"]
    assert float(rows[0]["close"]) == pytest.approx(4.25)


def test_source_b_incomplete_pagination_rejected_old_rows_keep(pg_test):
    _seed_daily(pg_test, _mixed_daily_rows())
    _seed_weekly(pg_test, "301116", [
        {"date": "20240105", "close": 4.25, "value_origin": "upstream_weekly",
         "source": "baostock"},
    ])
    payload = weekly_payload("301116", ["2024-01-05", "2024-01-12"])
    payload["pages"] = 2  # 2 行按页大小应为 1 页 → 分页未证明完整
    adapter = RecordingWeeklyAdapter({"301116": payload})

    out = run_weekly_refresh(
        code="301116", start=START, end="20240112", adapters=[adapter], now=NOW,
    )

    assert out["status"] == "error", out
    assert out["error_kind"] == "completeness_unverified"
    assert out["rows_written"] == 0
    rows = _weekly_rows(pg_test, "301116")
    assert [row["trade_date"] for row in rows] == ["20240105"]
    assert float(rows[0]["close"]) == pytest.approx(4.25)


def test_source_b_duplicate_trade_date_rejected_old_rows_keep(pg_test):
    _seed_daily(pg_test, _mixed_daily_rows())
    _seed_weekly(pg_test, "301116", [
        {"date": "20240105", "close": 4.25, "value_origin": "upstream_weekly",
         "source": "baostock"},
    ])
    payload = weekly_payload(
        "301116", ["2024-01-05", "2024-01-05"]
    )
    adapter = RecordingWeeklyAdapter({"301116": payload})

    out = run_weekly_refresh(
        code="301116", start=START, end="20240112", adapters=[adapter], now=NOW,
    )

    assert out["status"] == "error", out
    assert out["error_kind"] == "invalid_response"
    assert out["rows_written"] == 0
    rows = _weekly_rows(pg_test, "301116")
    assert [row["trade_date"] for row in rows] == ["20240105"]


# ---------------------------------------------- 批量本地重算与双来源固定入口

def _seed_three_state_stocks(dsn):
    _seed_daily(dsn, _clean_week_rows())
    _seed_daily(dsn, _mixed_daily_rows())
    _seed_daily(dsn, [
        dict(code="000001", date="20240102", open=9.0, high=9.0, low=9.0,
             close=9.0, preclose=8.0, volume=5, amount=5.0, turnover_rate=0.1,
             adjustment_status="reanchor_pending"),
        dict(code="000001", date="20240105", open=9.5, high=9.5, low=9.5,
             close=9.5, preclose=9.0, volume=5, amount=5.0, turnover_rate=0.1),
    ])


def test_recompute_weekly_from_daily_batch_skips_mixed_and_pending(pg_test):
    _seed_three_state_stocks(pg_test)
    conn = _connect(pg_test)
    try:
        summary = recompute_weekly_from_daily(
            conn, start=START, end="20240202", now=NOW,
        )
    finally:
        conn.close()

    assert summary["status"] == "ok", summary
    assert summary["frequency"] == "w"
    assert summary["requests"] == 0
    assert summary["rows_written"] == 2
    assert summary["stocks_written"] == 1
    assert summary["classified"]["clean"] == 1
    assert summary["classified"]["mixed_isolated"] == 1
    assert summary["classified"]["pending"] == 1
    assert [item["stock_code"] for item in summary["mixed_codes"]] == ["301116"]
    assert [item["stock_code"] for item in summary["pending_codes"]] == ["000001"]
    assert summary["disclosure"]

    assert len(_weekly_rows(pg_test, "600519")) == 2
    assert _weekly_rows(pg_test, "301116") == []
    assert _weekly_rows(pg_test, "000001") == []


def test_build_weekly_dual_source_requires_explicit_upstream_request(pg_test):
    _seed_three_state_stocks(pg_test)
    payload = weekly_payload("301116", ["2024-01-05", "2024-01-12"], close="11.5")
    adapter = RecordingWeeklyAdapter({"301116": payload})

    local_only = build_weekly_dual_source(
        start=START, end="20240202", include_upstream=False,
        adapters=[adapter], now=NOW,
    )
    assert local_only["status"] == "partial", local_only
    assert local_only["value_origins"] == {"local_derived": 1, "upstream_weekly": 0}
    assert local_only["requests"] == 0
    assert adapter.calls == []
    assert local_only["upstream"]["skipped"] is True
    assert _weekly_rows(pg_test, "301116") == []

    both = build_weekly_dual_source(
        start=START, end="20240202", include_upstream=True,
        adapters=[adapter], now=NOW,
    )
    assert both["status"] == "ok", both
    assert both["value_origins"] == {"local_derived": 1, "upstream_weekly": 1}
    assert both["requests"] == 1
    # 干净票与 pending 票绝不被上游请求
    assert adapter.calls == [("301116", START, "20240202")]
    assert len(_weekly_rows(pg_test, "600519")) == 2
    assert len(_weekly_rows(pg_test, "301116")) == 2
    assert _weekly_rows(pg_test, "000001") == []
    assert [item["stock_code"] for item in both["pending_codes"]] == ["000001"]


# ---------------------------------------------------------- 周线有界追赶

def test_run_weekly_catchup_bounded_recompute_never_touches_daily(pg_test, tmp_path):
    daily = [
        # 基线前第 1 周
        dict(code="600519", date="20240102", open=10.0, high=10.8, low=9.8,
             close=10.5, preclose=9.5, volume=100, amount=100.25, turnover_rate=1.25),
        dict(code="600519", date="20240105", open=11.2, high=12.0, low=11.1,
             close=11.8, preclose=11.2, volume=300, amount=300.0, turnover_rate=1.0),
        # 跨越基线 20240110（周三）的一周：周一~周五齐全
        dict(code="600519", date="20240108", open=30.0, high=31.0, low=29.0,
             close=30.5, preclose=28.0, volume=10, amount=10.0, turnover_rate=0.1),
        dict(code="600519", date="20240109", open=30.5, high=32.0, low=30.0,
             close=31.0, preclose=30.5, volume=20, amount=20.0, turnover_rate=0.2),
        dict(code="600519", date="20240110", open=31.0, high=31.5, low=30.8,
             close=31.2, preclose=31.0, volume=30, amount=30.0, turnover_rate=0.3),
        dict(code="600519", date="20240111", open=31.2, high=32.5, low=31.0,
             close=32.0, preclose=31.2, volume=40, amount=40.0, turnover_rate=0.4),
        dict(code="600519", date="20240112", open=32.0, high=33.0, low=31.8,
             close=32.5, preclose=32.0, volume=50, amount=50.0, turnover_rate=0.5),
    ]
    daily += _mixed_daily_rows()
    daily.append(
        dict(code="000001", date="20240111", open=9.5, high=9.5, low=9.5,
             close=9.5, preclose=9.0, volume=5, amount=5.0, turnover_rate=0.1,
             adjustment_status="reanchor_pending")
    )
    _seed_daily(pg_test, daily)
    # 既有周线行：第 1 周（基线窗口外，应保持不动）+ 第 2 周旧值（应被重算替换）
    _seed_weekly(pg_test, "600519", [
        {"date": "20240105", "open": 7.0, "close": 7.77},
        {"date": "20240112", "open": 1.0, "close": 1.0},
    ])
    _seed_weekly(pg_test, "301116", [
        {"date": "20240105", "close": 9.99, "value_origin": "upstream_weekly",
         "source": "baostock"},
    ])
    _seed_weekly(pg_test, "000001", [
        {"date": "20240105", "close": 3.33},
    ])
    daily_before = _fetch(
        pg_test,
        "SELECT stock_code, trade_date, close, adjustment_status"
        " FROM stock_daily_qfq ORDER BY stock_code, trade_date",
    )

    baseline_path = tmp_path / "restore-baseline.json"
    baseline_path.write_text(json.dumps({
        "schema_version": 2, "status": "ok", "baseline_date": "20240110",
        "source": {},
    }))
    backup_path = tmp_path / "backup.dump"
    backup_path.write_bytes(b"not-used")

    out = run_weekly_catchup(
        end="20240112", report_dir=str(tmp_path / "catchup"),
        backup_path=str(backup_path), restore_baseline=str(baseline_path),
        max_runtime_seconds=60, resume=False,
    )

    assert out["status"] == "ok", out
    assert out["job"] == "qfq-catchup"
    assert out["frequency"] == "w"
    assert out["start"] == "20240111"
    assert out["end"] == "20240112"
    assert out["baseline_date"] == "20240110"
    assert out["requests"] == 0
    assert out["rows_written"] == 1
    assert out["stocks_written"] == 1
    assert out["daily_writes"] == 0

    # 干净票：基线窗口外第 1 周保持旧值；第 2 周按**完整自然周**重算（含基线前 08~10）
    clean = _weekly_rows(pg_test, "600519")
    assert [row["trade_date"] for row in clean] == ["20240105", "20240112"]
    assert float(clean[0]["close"]) == pytest.approx(7.77)
    week2 = clean[1]
    assert float(week2["open"]) == pytest.approx(30.0)
    assert float(week2["high"]) == pytest.approx(33.0)
    assert float(week2["low"]) == pytest.approx(29.0)
    assert float(week2["close"]) == pytest.approx(32.5)
    assert week2["volume"] == 150
    assert float(week2["amount"]) == pytest.approx(150.0)
    assert float(week2["turnover_rate"]) == pytest.approx(1.5)
    assert float(week2["change_percent"]) == pytest.approx((32.5 - 28.0) / 28.0 * 100)
    assert week2["value_origin"] == "local_derived"
    assert week2["qfq_anchor_date"] == "20240105"

    # 混合隔离票与 pending 票：不写、既有行不动
    mixed = _weekly_rows(pg_test, "301116")
    assert [row["trade_date"] for row in mixed] == ["20240105"]
    assert float(mixed[0]["close"]) == pytest.approx(9.99)
    pending = _weekly_rows(pg_test, "000001")
    assert [row["trade_date"] for row in pending] == ["20240105"]
    assert float(pending[0]["close"]) == pytest.approx(3.33)

    # 绝不写日线表
    daily_after = _fetch(
        pg_test,
        "SELECT stock_code, trade_date, close, adjustment_status"
        " FROM stock_daily_qfq ORDER BY stock_code, trade_date",
    )
    assert daily_after == daily_before


def test_run_weekly_catchup_without_baseline_falls_back_to_default_window(
    pg_test, tmp_path
):
    _seed_daily(pg_test, _clean_week_rows())

    out = run_weekly_catchup(
        end="20240202", report_dir=str(tmp_path / "catchup-fallback"),
        backup_path=str(tmp_path / "unused.dump"), restore_baseline=None,
        max_runtime_seconds=None, resume=False,
    )

    assert out["status"] == "ok", out
    assert out["start"] == START
    assert out["end"] == "20240202"
    assert out["baseline_date"] is None
    assert out["requests"] == 0
    assert out["rows_written"] == 2
    assert any("restore_baseline" in item for item in out["disclosure"])
    assert [row["trade_date"] for row in _weekly_rows(pg_test, "600519")] == [
        "20240105", "20240201",
    ]


# ------------------------------------------------------- 分派/调度器接线

def test_scheduler_qfq_refresh_frequency_w_clean_stock_end_to_end(
    pg_test, tmp_path, capsys
):
    from qstock_cli import scheduler

    _seed_daily(pg_test, _clean_week_rows())
    report_dir = tmp_path / "cli-weekly"
    rc = scheduler.main([
        "qfq-refresh", "--frequency", "w", "--code", "600519",
        "--reason", "weekly local rebuild", "--start", START,
        "--end", "20240202", "--report-dir", str(report_dir),
    ])

    assert rc == 0, capsys.readouterr().out
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["status"] == "ok"
    assert payload["job"] == "qfq-refresh"
    assert payload["frequency"] == "w"
    assert payload["value_origin"] == "local_derived"
    assert payload["requests"] == 0
    assert len(_weekly_rows(pg_test, "600519")) == 2
