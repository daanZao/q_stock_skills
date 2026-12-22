"""#370（spec #354 评审修复）：周线双来源的致命错误纪律、运行时限、整票窗口、
全窗分类、pending 继承披露、换手率精度与 60 分钟覆盖判据对齐。
"""

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import psycopg2
import pytest

from qstock_cli import scheduler
from qstock_cli.qfq_refresh import run_weekly_refresh
from qstock_cli.qfq_catchup_gate import run_weekly_catchup
from qstock_cli.tools_coverage import verify_history_coverage
from qstock_cli.weekly_qfq import (
    build_weekly_dual_source,
    recompute_weekly_from_daily,
)
from qstock_core.domain.errors import FetchError
from qstock_core.runtime.baostock_errors import (
    BaostockBlacklisted,
    BaostockBudgetExhausted,
    BaostockLocked,
    BaostockLoginLimit,
)

from tests.cli.qfq_workbench import NOW, weekly_payload

TZ8 = timezone(timedelta(hours=8))
T0 = datetime(2026, 11, 20, 20, 0, tzinfo=TZ8)
START = "20120101"


class RecordingWeeklyAdapter:
    name = "baostock"

    def __init__(self, responses=None, *, fail_on_call=False):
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


def _exec(dsn, sql, args=()):
    conn = _connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


def _seed_daily(dsn, rows):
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
                        row["code"], row["date"], row.get("open", 1.0),
                        row.get("high", 1.0), row.get("low", 1.0),
                        row.get("close", 1.0), row.get("preclose", 1.0),
                        row.get("volume", 100), row.get("amount", 100.0),
                        row.get("adjustflag", 2), row.get("turnover_rate", 1.0),
                        row.get("tradestatus", 1), row.get("change_percent", 0.0),
                        row.get("is_st"), row.get("source", "baostock"),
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
                        stock_code, row["date"], row.get("open", 1.0),
                        row.get("high", 1.0), row.get("low", 1.0),
                        row.get("close", 1.0), None, row.get("volume", 0),
                        row.get("amount", 0.0), row.get("adjustflag", 2),
                        row.get("turnover_rate", 0.0),
                        row.get("change_percent", 0.0), None, None,
                        row.get("source", "local_derived"),
                        row.get("value_origin", "local_derived"),
                        row.get("anchor"), row.get("adjustment_status"),
                    ),
                )
        conn.commit()
    finally:
        conn.close()


def _weekly_rows(dsn, stock_code):
    rows = _fetch(
        dsn,
        "SELECT trade_date, close, volume, turnover_rate, value_origin,"
        " adjustment_status FROM stock_weekly_qfq"
        " WHERE stock_code=%s ORDER BY trade_date",
        (stock_code,),
    )
    return [
        {
            "trade_date": r[0], "close": r[1], "volume": r[2],
            "turnover_rate": r[3], "value_origin": r[4],
            "adjustment_status": r[5],
        }
        for r in rows
    ]


def _insert_stock(dsn, code):
    _exec(
        dsn,
        "INSERT INTO stock_list (stock_code, stock_name, source)"
        " VALUES (%s, '测试股', 'fake') ON CONFLICT (stock_code) DO NOTHING",
        (code,),
    )


def _mixed_daily_rows(code="301116", *, mixed_date="20160104"):
    return [
        dict(code=code, date=mixed_date, open=1.0, high=1.0, low=1.0, close=1.0,
             preclose=1.0, volume=1, amount=1.0, turnover_rate=1.0, adjustflag=3),
        dict(code=code, date="20240102", open=1.0, high=1.0, low=1.0, close=1.0,
             preclose=1.0, volume=1, amount=1.0, turnover_rate=1.0),
        dict(code=code, date="20240105", open=2.0, high=2.0, low=2.0, close=2.0,
             preclose=1.0, volume=2, amount=2.0, turnover_rate=1.0),
    ]


def _clean_2024_rows(code="600519"):
    return [
        dict(code=code, date="20240102", open=10.0, high=10.8, low=9.8,
             close=10.5, preclose=9.5, volume=100, amount=100.25,
             turnover_rate=1.25),
        dict(code=code, date="20240105", open=11.2, high=12.0, low=11.1,
             close=11.8, preclose=11.2, volume=300, amount=300.0,
             turnover_rate=1.0),
    ]


class FakeClock:
    def __init__(self, values):
        self.values = list(values)
        self.calls = 0

    def __call__(self):
        index = min(self.calls, len(self.values) - 1)
        self.calls += 1
        return self.values[index]


# ------------------------------------- C：来源 B 窄 start 不得丢历史（全窗替换）


def test_source_b_narrow_start_fetches_full_history_and_keeps_2015_rows(pg_test):
    _seed_daily(pg_test, _mixed_daily_rows("301116"))
    _seed_weekly(pg_test, "301116", [
        {"date": "20150109", "close": 1.5, "value_origin": "upstream_weekly",
         "source": "baostock"},
        {"date": "20240105", "close": 2.0, "value_origin": "upstream_weekly",
         "source": "baostock"},
    ])
    payload = weekly_payload(
        "301116", ["2015-01-09", "2024-01-05", "2024-01-12"], close="11.5"
    )
    adapter = RecordingWeeklyAdapter({"301116": payload})

    out = run_weekly_refresh(
        code="301116", start="20240101", end="20240112", reason="narrow start",
        adapters=[adapter], now=NOW,
    )

    assert out["status"] == "ok", out
    assert out["start"] == "20240101"
    assert out["effective_start"] == "20120101"
    assert out["requests"] == 1
    # 上游必须以周线全窗 20120101 起抓取，而非调用方窄窗
    assert adapter.calls == [("301116", "20120101", "20240112")]
    assert any("20120101" in item for item in out["disclosure"])
    rows = _weekly_rows(pg_test, "301116")
    assert [row["trade_date"] for row in rows] == [
        "20150109", "20240105", "20240112",
    ]
    assert float(rows[0]["close"]) == pytest.approx(11.5)


def test_source_b_narrow_start_failure_keeps_all_old_rows(pg_test):
    _seed_daily(pg_test, _mixed_daily_rows("301116"))
    _seed_weekly(pg_test, "301116", [
        {"date": "20150109", "close": 1.5, "value_origin": "upstream_weekly",
         "source": "baostock"},
        {"date": "20240105", "close": 2.0, "value_origin": "upstream_weekly",
         "source": "baostock"},
    ])
    adapter = RecordingWeeklyAdapter({
        "301116": FetchError("连接断开", kind="connection"),
    })

    out = run_weekly_refresh(
        code="301116", start="20240101", end="20240112",
        adapters=[adapter], now=NOW,
    )

    assert out["status"] == "error"
    assert out["error_kind"] == "upstream_unreachable"
    assert adapter.calls == [("301116", "20120101", "20240112")]
    assert [r["trade_date"] for r in _weekly_rows(pg_test, "301116")] == [
        "20150109", "20240105",
    ]


def test_source_b_whole_replace_matches_full_response_not_old_narrow_window(pg_test):
    _seed_daily(pg_test, _mixed_daily_rows("301116"))
    seed_rows = [
        {"date": "20150109", "close": 1.5, "value_origin": "upstream_weekly",
         "source": "baostock"},
        {"date": "20240105", "close": 2.0, "value_origin": "upstream_weekly",
         "source": "baostock"},
    ]
    _seed_weekly(pg_test, "301116", seed_rows)
    # 上游全窗请求只回 2024：请求参数仍证明全窗，写入与整票响应一致
    payload = weekly_payload("301116", ["2024-01-05", "2024-01-12"])
    adapter = RecordingWeeklyAdapter({"301116": payload})

    out = run_weekly_refresh(
        code="301116", start="20240101", end="20240112",
        adapters=[adapter], now=NOW,
    )

    assert out["status"] == "ok", out
    assert adapter.calls == [("301116", "20120101", "20240112")]
    assert [r["trade_date"] for r in _weekly_rows(pg_test, "301116")] == [
        "20240105", "20240112",
    ]


# ----------------------------------------- D：来源 B 分流判据必须是完整日线窗


def test_narrow_refresh_classifies_full_window_mixed_and_routes_source_b(pg_test):
    _seed_daily(pg_test, _mixed_daily_rows("301116", mixed_date="20160104"))
    payload = weekly_payload("301116", ["2024-01-05", "2024-01-12"], close="11.5")
    adapter = RecordingWeeklyAdapter({"301116": payload})

    out = run_weekly_refresh(
        code="301116", start="20240101", end="20240112", reason="full classify",
        adapters=[adapter], now=NOW,
    )

    assert out["status"] == "ok", out
    assert out["classification"]["state"] == "mixed_isolated"
    assert out["classification"]["mixed_rows"] == 1
    assert out["classification"]["window_start"] == "20120101"
    assert out["source_mode"] == "upstream_weekly"
    assert adapter.calls == [("301116", "20120101", "20240112")]
    rows = _weekly_rows(pg_test, "301116")
    assert rows and all(row["value_origin"] == "upstream_weekly" for row in rows)


def test_narrow_batch_recompute_classifies_mixed_in_old_window_not_clean(pg_test):
    _seed_daily(pg_test, _mixed_daily_rows("301116", mixed_date="20160104"))
    _seed_daily(pg_test, _clean_2024_rows("600519"))
    adapter = RecordingWeeklyAdapter(fail_on_call=True)

    out = build_weekly_dual_source(
        start="20240101", end="20240112", codes=["301116", "600519", "000002"],
        include_upstream=False, adapters=[adapter], now=NOW,
    )

    # 历史 2016 混合行 → 窄 2024 窗也必须判 mixed，绝不写 local_derived
    assert out["mixed_codes"] == [{"stock_code": "301116", "mixed_rows": 1}]
    assert out["local"]["classified"]["clean"] == 1
    assert out["local"]["classified"]["mixed_isolated"] == 1
    assert out["local"]["classified"]["no_daily_rows"] == 1
    assert "000002" in out["no_daily_codes"]
    assert _weekly_rows(pg_test, "301116") == []
    assert [r["trade_date"] for r in _weekly_rows(pg_test, "600519")] == [
        "20240105",
    ]
    assert out["status"] == "partial"
    assert adapter.calls == []


# --------------------------------- E：pending 继承（更新既有行状而不派生新行）


def test_pending_refresh_updates_existing_local_derived_status_then_clears(
    pg_test,
):
    rows = _clean_2024_rows("600519")
    rows[1]["adjustment_status"] = "factor_unverified"
    _seed_daily(pg_test, rows)
    _seed_weekly(pg_test, "600519", [
        {"date": "20150109", "close": 7.0},
        {"date": "20240105", "close": 8.0},
    ])
    adapter = RecordingWeeklyAdapter(fail_on_call=True)

    blocked = run_weekly_refresh(
        code="600519", start=START, end="20240112", reason="pending inherit",
        adapters=[adapter], now=NOW,
    )
    assert blocked["status"] == "blocked", blocked
    assert blocked["error_kind"] == "pending_blocked"
    assert blocked["rows_written"] == 0
    assert blocked["requests"] == 0
    assert adapter.calls == []
    existing = _weekly_rows(pg_test, "600519")
    # 不派生新行、不删旧行，仅把既有本地派生行标为日线 pending 状态
    assert [r["trade_date"] for r in existing] == ["20150109", "20240105"]
    assert [r["adjustment_status"] for r in existing] == [
        "factor_unverified", "factor_unverified",
    ]

    # 日线恢复干净后正常重算 → adjustment_status 回到 NULL
    _exec(
        pg_test,
        "UPDATE stock_daily_qfq SET adjustment_status=NULL"
        " WHERE stock_code='600519'",
    )
    recovered = run_weekly_refresh(
        code="600519", start=START, end="20240112", reason="recovered",
        adapters=[adapter], now=NOW,
    )
    assert recovered["status"] == "ok", recovered
    after = _weekly_rows(pg_test, "600519")
    assert all(r["adjustment_status"] is None for r in after)


def test_batch_recompute_pending_stock_updates_existing_rows_no_new_bars(pg_test):
    rows = _clean_2024_rows("600519")
    rows[0]["adjustment_status"] = "reanchor_pending"
    _seed_daily(pg_test, rows)
    _seed_weekly(pg_test, "600519", [
        {"date": "20150109", "close": 7.0},
    ])
    _seed_daily(pg_test, _clean_2024_rows("000001"))
    conn = _connect(pg_test)
    try:
        summary = recompute_weekly_from_daily(
            conn, codes=["600519", "000001"], start="20240101",
            end="20240112", classify_start="20120101", now=NOW,
        )
    finally:
        conn.close()

    assert summary["status"] == "ok", summary
    assert [item["stock_code"] for item in summary["pending_codes"]] == ["600519"]
    pending_rows = _weekly_rows(pg_test, "600519")
    assert [r["trade_date"] for r in pending_rows] == ["20150109"]
    assert pending_rows[0]["adjustment_status"] == "reanchor_pending"
    assert _weekly_rows(pg_test, "000001")


def test_weekly_coverage_discloses_daily_pending_and_mixed(pg_test):
    for code in ("600519", "000001", "301116"):
        _insert_stock(pg_test, code)
    rows = _clean_2024_rows("600519")
    rows[0]["adjustment_status"] = "factor_unverified"
    _seed_daily(pg_test, rows)
    _seed_daily(pg_test, _clean_2024_rows("000001"))
    _seed_daily(pg_test, _mixed_daily_rows("301116"))
    _seed_weekly(pg_test, "600519", [{"date": "20240105"}])
    _seed_weekly(pg_test, "000001", [{"date": "20240105"}])
    _seed_weekly(pg_test, "301116", [
        {"date": "20240105", "value_origin": "upstream_weekly",
         "source": "baostock"},
    ])

    result = verify_history_coverage(
        "20240102", "20240105", sections=["stock_weekly"]
    )

    entries = {e["code"]: e for e in result["sections"]["stock_weekly"]}
    pending = entries["600519"]
    assert pending["adjustment_pending"] is True
    assert "factor_unverified" in pending["pending_reasons"]
    assert pending["coverage"] == "partial"
    assert pending["status"] == "gap"

    healthy = entries["000001"]
    assert healthy["status"] == "ok"
    assert healthy["coverage"] == "complete"
    assert not healthy.get("adjustment_pending")

    mixed = entries["301116"]
    assert mixed["mixed_isolated"] is True
    assert mixed["mixed_trade_date"] == "20160104"


# ----------------------------------------- F2：换手率 NULL vs 零量停牌 0


def test_weekly_turnover_stays_null_when_volume_positive_and_turns_all_null(
    pg_test,
):
    rows = [
        dict(code="600519", date="20240304", open=5.0, high=5.0, low=5.0,
             close=5.0, preclose=5.0, volume=100, amount=10.0,
             turnover_rate=None),
        dict(code="600519", date="20240305", open=5.0, high=5.0, low=5.0,
             close=5.0, preclose=5.0, volume=200, amount=20.0,
             turnover_rate=None),
        # 下一周整周零量停牌：换手率按口径取 0
        dict(code="600519", date="20240311", volume=0, amount=0.0,
             turnover_rate=None),
        dict(code="600519", date="20240312", volume=0, amount=0.0,
             turnover_rate=None),
    ]
    _seed_daily(pg_test, rows)
    adapter = RecordingWeeklyAdapter(fail_on_call=True)

    out = run_weekly_refresh(
        code="600519", start=START, end="20240315", adapters=[adapter], now=NOW,
    )

    assert out["status"] == "ok", out
    written = _weekly_rows(pg_test, "600519")
    assert [r["trade_date"] for r in written] == ["20240305", "20240312"]
    assert written[0]["volume"] == 300
    assert written[0]["turnover_rate"] is None
    assert written[1]["volume"] == 0
    assert float(written[1]["turnover_rate"]) == 0.0


# ----------------------------------------------- A2：周线批次致命错误与熔断


@pytest.mark.parametrize(
    "exc_factory,expected_kind,expected_stopped",
    [
        (lambda: BaostockLocked("无租约"), "baostock_locked", "fatal"),
        (
            lambda: BaostockBudgetExhausted({"total": 50000, "stop_at": 50000}),
            "baostock_budget_exhausted",
            "budget",
        ),
        (lambda: BaostockBlacklisted("黑名单"), "baostock_blacklisted", "fatal"),
        (lambda: BaostockLoginLimit("登录上限"), "baostock_login_limit", "fatal"),
    ],
)
def test_weekly_batch_fatal_baostock_error_stops_upstream_loop(
    pg_test, exc_factory, expected_kind, expected_stopped
):
    for code in ("301101", "301102", "301103"):
        _seed_daily(pg_test, _mixed_daily_rows(code))
    ok_payload = weekly_payload("301101", ["2024-01-05", "2024-01-12"])
    adapter = RecordingWeeklyAdapter({
        "301101": ok_payload,
        "301102": exc_factory(),
        "301103": weekly_payload("301103", ["2024-01-05", "2024-01-12"]),
    })

    out = build_weekly_dual_source(
        start=START, end="20240112", include_upstream=True,
        adapters=[adapter], now=NOW,
    )

    assert out["status"] == "partial_error", out
    assert out["error_kind"] == expected_kind
    assert out["stopped"] == expected_stopped
    assert out["stopped_at"] == "301102"
    assert out["upstream"]["requests"] == 2
    assert adapter.calls == [
        ("301101", "20120101", "20240112"),
        ("301102", "20120101", "20240112"),
    ]
    failures = out["upstream"]["failures"]
    assert failures and failures[0]["error_kind"] == expected_kind
    assert _weekly_rows(pg_test, "301102") == []
    assert _weekly_rows(pg_test, "301103") == []
    assert len(_weekly_rows(pg_test, "301101")) == 2


def test_weekly_batch_three_consecutive_connection_failures_stop(pg_test):
    codes = ["301101", "301102", "301103", "301104", "301105"]
    for code in codes:
        _seed_daily(pg_test, _mixed_daily_rows(code))
    conn_err = lambda: FetchError("连接断开", kind="connection")  # noqa: E731
    adapter = RecordingWeeklyAdapter({
        "301101": weekly_payload("301101", ["2024-01-05", "2024-01-12"]),
        "301102": conn_err(),
        "301103": conn_err(),
        "301104": conn_err(),
        "301105": weekly_payload("301105", ["2024-01-05", "2024-01-12"]),
    })

    out = build_weekly_dual_source(
        start=START, end="20240112", include_upstream=True,
        adapters=[adapter], now=NOW,
    )

    assert out["status"] == "partial_error", out
    assert out["stopped"] == "upstream_unreachable"
    assert out["error_kind"] == "upstream_unreachable"
    assert adapter.calls == [
        ("301101", "20120101", "20240112"),
        ("301102", "20120101", "20240112"),
        ("301103", "20120101", "20240112"),
        ("301104", "20120101", "20240112"),
    ]
    assert out["upstream"]["requests"] == 4
    assert all(
        item["error_kind"] == "upstream_unreachable"
        for item in out["upstream"]["failures"]
    )
    assert _weekly_rows(pg_test, "301105") == []


def test_weekly_batch_success_resets_connection_failure_counter(pg_test):
    codes = ["301101", "301102", "301103", "301104", "301105", "301106"]
    for code in codes:
        _seed_daily(pg_test, _mixed_daily_rows(code))
    conn_err = lambda: FetchError("连接断开", kind="connection")  # noqa: E731
    adapter = RecordingWeeklyAdapter({
        "301101": conn_err(),
        "301102": conn_err(),
        "301103": weekly_payload("301103", ["2024-01-05", "2024-01-12"]),
        "301104": conn_err(),
        "301105": conn_err(),
        "301106": weekly_payload("301106", ["2024-01-05", "2024-01-12"]),
    })

    out = build_weekly_dual_source(
        start=START, end="20240112", include_upstream=True,
        adapters=[adapter], now=NOW,
    )

    assert out["stopped"] is None, out
    assert len(adapter.calls) == 6
    assert out["upstream"]["requests"] == 6
    assert len(out["upstream"]["failures"]) == 4
    assert len(out["upstream"]["results"]) == 2


@pytest.mark.parametrize(
    "exc_factory,expected_kind",
    [
        (lambda: BaostockLocked("无租约"), "baostock_locked"),
        (
            lambda: BaostockBudgetExhausted({"total": 50000, "stop_at": 50000}),
            "baostock_budget_exhausted",
        ),
        (lambda: BaostockBlacklisted("黑名单"), "baostock_blacklisted"),
        (lambda: BaostockLoginLimit("登录上限"), "baostock_login_limit"),
    ],
)
def test_single_weekly_refresh_reports_fatal_kind_and_keeps_old_rows(
    pg_test, exc_factory, expected_kind
):
    _seed_daily(pg_test, _mixed_daily_rows("301116"))
    _seed_weekly(pg_test, "301116", [
        {"date": "20240105", "close": 4.25, "value_origin": "upstream_weekly",
         "source": "baostock"},
    ])
    adapter = RecordingWeeklyAdapter({"301116": exc_factory()})

    out = run_weekly_refresh(
        code="301116", start=START, end="20240112", adapters=[adapter], now=NOW,
    )

    assert out["status"] == "error"
    assert out["error_kind"] == expected_kind
    assert out["rows_written"] == 0
    rows = _weekly_rows(pg_test, "301116")
    assert [r["trade_date"] for r in rows] == ["20240105"]
    assert float(rows[0]["close"]) == pytest.approx(4.25)
    assert out["fatal"] is True


# ---------------------------------------- B：--max-runtime-seconds 周线强制执行


def test_weekly_batch_max_runtime_stops_between_stocks_and_reports_reason(
    pg_test, monkeypatch
):
    for code in ("600519", "600999"):
        _seed_daily(pg_test, _clean_2024_rows(code))
    monkeypatch.setattr(
        "qstock_cli.weekly_qfq._monotonic",
        FakeClock([0.0, 0.0, 0.0, 100.0, 100.0]),
    )
    adapter = RecordingWeeklyAdapter(fail_on_call=True)

    out = build_weekly_dual_source(
        start="20240101", end="20240112", now=NOW, adapters=[adapter],
        max_runtime_seconds=50,
    )

    assert out["status"] == "partial", out
    assert out["stopped"] == "runtime"
    assert out["stop_reason"] == "max_runtime_seconds"
    assert out["stopped_at"] == "600999"
    assert out["remaining_codes"] == ["600999"]
    assert out["max_runtime_seconds"] == 50
    assert out["rows_written"] == 1
    assert _weekly_rows(pg_test, "600519")
    assert _weekly_rows(pg_test, "600999") == []


def test_weekly_catchup_enforces_max_runtime_and_reports_limited(pg_test, tmp_path):
    for code in ("600519", "600999"):
        _seed_daily(pg_test, _clean_2024_rows(code))
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(
            "qstock_cli.weekly_qfq._monotonic",
            FakeClock([0.0, 0.0, 100.0, 100.0, 100.0]),
        )
        out = run_weekly_catchup(
            end="20240112", report_dir=str(tmp_path / "catchup"),
            backup_path=None, restore_baseline=None, max_runtime_seconds=50,
            now=NOW,
        )
    finally:
        monkeypatch.undo()

    assert out["status"] == "partial", out
    assert out["stopped"] == "runtime"
    assert out["stop_reason"] == "max_runtime_seconds"
    assert out["max_runtime_seconds"] == 50
    assert out["rows_written"] == 1
    assert out["remaining_codes"] == ["600999"]
    assert _weekly_rows(pg_test, "600519")
    assert _weekly_rows(pg_test, "600999") == []

def test_weekly_batch_upstream_loop_respects_max_runtime(pg_test, monkeypatch):
    for code in ("301101", "301102"):
        _seed_daily(pg_test, _mixed_daily_rows(code))
    monkeypatch.setattr(
        "qstock_cli.weekly_qfq._monotonic", lambda: 0.0
    )
    adapter = RecordingWeeklyAdapter()

    out = build_weekly_dual_source(
        start="20240101", end="20240112", include_upstream=True,
        adapters=[adapter], now=NOW, max_runtime_seconds=0,
    )

    assert out["stopped"] == "runtime", out
    assert out["stop_reason"] == "max_runtime_seconds"
    assert out["requests"] == 0
    assert adapter.calls == []
    assert out["remaining_codes"] == ["301101", "301102"]
    assert out["status"] == "partial"


def test_single_weekly_refresh_max_runtime_zero_does_not_fetch(pg_test, monkeypatch):
    _seed_daily(pg_test, _mixed_daily_rows("301116"))
    adapter = RecordingWeeklyAdapter(fail_on_call=True)
    monkeypatch.setattr(
        "qstock_cli.weekly_qfq._monotonic", lambda: 0.0
    )

    out = run_weekly_refresh(
        code="301116", start="20240101", end="20240112",
        adapters=[adapter], now=NOW, max_runtime_seconds=0,
    )

    assert out["status"] == "partial", out
    assert out["stopped"] == "runtime"
    assert out["stop_reason"] == "max_runtime_seconds"
    assert out["max_runtime_seconds"] == 0
    assert out["rows_written"] == 0
    assert out["requests"] == 0
    assert adapter.calls == []
    assert _weekly_rows(pg_test, "301116") == []


def test_scheduler_weekly_batch_forwards_max_runtime_seconds(
    pg_test, tmp_path, monkeypatch, capsys
):
    _seed_daily(pg_test, _clean_2024_rows("600519"))
    adapter = RecordingWeeklyAdapter(fail_on_call=True)
    monkeypatch.setattr(
        "qstock_cli.weekly_qfq._monotonic", lambda: 0.0
    )
    rc = scheduler.main(
        [
            "qfq-refresh", "--frequency", "w", "--all-market",
            "--start", "20240101", "--end", "20240112",
            "--reason", "runtime forward", "--max-runtime-seconds", "0",
            "--report-dir", str(tmp_path / "batch-rt"),
        ],
        qfq_adapters=[adapter],
    )
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 0, payload
    assert payload["status"] == "partial"
    assert payload["stopped"] == "runtime"
    assert payload["stop_reason"] == "max_runtime_seconds"
    assert payload["max_runtime_seconds"] == 0
    assert payload["params"]["max_runtime_seconds"] == 0
    assert payload["rows_written"] == 0
    assert _weekly_rows(pg_test, "600519") == []


# ------------------------------------------- F3：60 分钟覆盖 4 根 bar 时刻对齐


def test_minute60_coverage_rejects_four_wrong_bar_times(pg_test):
    _insert_stock(pg_test, "600519")
    wrong = [
        "20260105093000000", "20260105100000000",
        "20260105130000000", "20260105140000000",
    ]
    conn = _connect(pg_test)
    try:
        with conn.cursor() as cur:
            for bar_time in wrong:
                cur.execute(
                    "INSERT INTO stock_minute60_qfq (stock_code, trade_date,"
                    " bar_time, open, high, low, close, preclose, volume,"
                    " amount, adjustflag, source, value_origin)"
                    " VALUES ('600519','20260105',%s,0,0,0,0,NULL,0,0,2,"
                    " 'baostock','raw_identity')",
                    (bar_time,),
                )
        conn.commit()
    finally:
        conn.close()

    bad = verify_history_coverage(
        "20260105", "20260105", sections=["stock_minute60"]
    )
    assert bad["status"] == "error"
    entry = bad["sections"]["stock_minute60"][0]
    assert entry["status"] == "gap"
    assert entry["coverage"] == "partial"
    assert entry["incomplete_days"] == {"20260105": 4}
    assert entry["unexpected_bars"]

    # 换成 4 个标准收盘时刻后缀后判 complete
    _exec(
        pg_test,
        "DELETE FROM stock_minute60_qfq WHERE stock_code='600519'"
        " AND trade_date='20260105'",
    )
    conn = _connect(pg_test)
    try:
        with conn.cursor() as cur:
            for suffix in ("103000000", "113000000", "140000000", "150000000"):
                cur.execute(
                    "INSERT INTO stock_minute60_qfq (stock_code, trade_date,"
                    " bar_time, open, high, low, close, preclose, volume,"
                    " amount, adjustflag, source, value_origin)"
                    " VALUES ('600519','20260105',%s,0,0,0,0,NULL,0,0,2,"
                    " 'baostock','raw_identity')",
                    ("20260105" + suffix,),
                )
        conn.commit()
    finally:
        conn.close()
    ok = verify_history_coverage(
        "20260105", "20260105", sections=["stock_minute60"]
    )
    assert ok["status"] == "ok", ok
    assert ok["sections"]["stock_minute60"][0]["coverage"] == "complete"


# --------------------------------------------------- F4：清理死代码与陈旧帮助文案


def test_dead_not_implemented_helpers_removed():
    from qstock_cli import qfq_catchup_gate, qfq_refresh

    assert not hasattr(qfq_refresh, "_refresh_not_implemented")
    assert not hasattr(qfq_catchup_gate, "_catchup_not_implemented")


def test_scheduler_catchup_frequency_help_is_accurate(capsys):
    from qstock_cli import scheduler

    try:
        scheduler.main(["qfq-catchup", "--help"])
    except SystemExit:
        pass
    out = capsys.readouterr().out
    assert "非 d 暂未实现" not in out
    assert "60 分钟线" in out and "周线" in out
