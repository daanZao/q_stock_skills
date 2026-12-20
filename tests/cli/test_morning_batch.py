"""次晨批回归：内部 raw、日常 qfq 增量、指数与申万估值。"""

import json
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest

from tests.support.fakes import FakeInitAdapter, FakeSwBoardsAdapter
from qstock_cli import scheduler
from qstock_cli.adapters.baostock_adapter import map_qfq_rows
from qstock_core.domain.errors import FetchError
from qstock_cli.ddl import ensure_schema
from qstock_cli.qfq_backfill import FIELDS
from qstock_cli.repository import replace_daily_qfq, upsert_index_daily
from qstock_core.read_model.repository import select_index_daily
from qstock_core.read_model.daily import query_daily_qfq
from qstock_cli.tools_morning import fetch_morning_batch

_TZ8 = timezone(timedelta(hours=8))
TARGET = "20261016"
NOW_MONDAY_AM = datetime(2026, 10, 19, 8, 30, tzinfo=_TZ8)


def _sw(fail=(), analysis=None):
    return [FakeSwBoardsAdapter(analysis=analysis, fail=fail)]


@pytest.fixture
def pg_ready(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()
    return pg_test


class FakeMorningAdapter:
    name = "baostock"

    def __init__(
        self, rows=None, exc=None, events=None, factor_exc=None,
        fore_history=None, qfq_payload=None,
    ):
        self._rows = rows or []
        self._exc = exc
        self._events = events or []
        self._factor_exc = factor_exc
        self._fore_history = fore_history or []
        self._qfq_payload = qfq_payload
        self.calls = []
        self.event_calls = []
        self.fore_calls = []

    def fetch_astock_daily(self, trade_date):
        self.calls.append(trade_date)
        if self._exc is not None:
            raise self._exc
        return list(self._rows)

    def fetch_qfq_daily_events(self, trade_date):
        self.event_calls.append(trade_date)
        if self._factor_exc is not None:
            raise self._factor_exc
        return [event for event in self._events if event.get("ex_date") == trade_date]

    def fetch_daily(self, stock_code, start, end, adj="none"):
        return []

    def fetch_qfq_daily(self, stock_code, start, end):
        return [{
            **row,
            "stock_code": stock_code,
            "trade_date": end,
            "adjustflag": 2,
            "isST": 0,
        } for row in self._rows if row["stock_code"] == stock_code]

    def fetch_qfq_factor_history(self, stock_code, start, end):
        self.fore_calls.append((stock_code, start, end))
        return [
            {**row, "stock_code": stock_code}
            for row in self._fore_history
            if start <= row["ex_date"] <= end
        ]

    def fetch_qfq_daily_result(self, stock_code, start, end):
        raw_rows = [
            row for row in self._qfq_payload["raw_rows"]
            if start <= row[0].replace("-", "") <= end
        ]
        return {
            **self._qfq_payload,
            "raw_rows": raw_rows,
            "rows": map_qfq_rows(list(FIELDS), raw_rows),
        }


def _morning_rows(target=TARGET):
    return [
        {
            "stock_code": "600519", "trade_date": target,
            "open": 1700.0, "high": 1720.0, "low": 1690.0, "close": 1710.0,
            "volume": 3000000, "amount": 513000.0,
            "amplitude": None, "change_percent": 0.59, "change_amount": None,
            "turnover_rate": 0.24, "tradestatus": 1, "adj": "none",
        },
        {
            "stock_code": "002813", "trade_date": target,
            "open": 26.38, "high": 26.38, "low": 26.38, "close": 26.38,
            "volume": None, "amount": None,
            "amplitude": None, "change_percent": None, "change_amount": None,
            "turnover_rate": None, "tradestatus": 0, "adj": "none",
        },
    ]


def _seed_qfq(dsn, rows, *, anchor=None, created_at=None):
    conn = psycopg2.connect(dsn)
    days = sorted(row["trade_date"] for row in rows)
    replace_daily_qfq(conn, rows[0]["stock_code"], days[0], days[-1], rows, "baostock")
    with conn.cursor() as cur:
        if anchor is not None:
            cur.execute(
                "UPDATE stock_daily_qfq SET qfq_anchor_date=%s WHERE stock_code=%s",
                (anchor, rows[0]["stock_code"]),
            )
        if created_at is not None:
            cur.execute(
                "UPDATE stock_daily_qfq SET created_at=%s WHERE stock_code=%s",
                (created_at, rows[0]["stock_code"]),
            )
    conn.commit()
    conn.close()


def _ledger(dsn, section):
    conn = psycopg2.connect(dsn)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, section, status, source, rows, error_kind, detail"
            " FROM collection_log WHERE section=%s ORDER BY id",
            (section,),
        )
        rows = cur.fetchall()
    conn.close()
    return rows


def test_baostock_locked_returns_structured_error(pg_ready):
    from qstock_core.runtime.baostock_errors import BaostockLocked

    adapter = FakeMorningAdapter(exc=BaostockLocked("未持有有效的 baostock 租约"))
    out = fetch_morning_batch(
        trade_date=TARGET, adapter=adapter,
        adapters=[FakeInitAdapter("fake")], sw_adapters=_sw(), now=NOW_MONDAY_AM,
    )

    assert out["status"] == "error"
    assert out["error_kind"] == "baostock_locked"
    assert adapter.calls == [TARGET]


def test_morning_appends_qfq_and_preserves_raw_fields(pg_ready):
    previous = {**_morning_rows("20261015")[0], "adjustflag": 2, "isST": 0}
    _seed_qfq(pg_ready, [previous])

    out = fetch_morning_batch(
        trade_date=TARGET,
        adapter=FakeMorningAdapter(rows=_morning_rows()[:1]),
        adapters=[FakeInitAdapter("fake")], sw_adapters=_sw(), now=NOW_MONDAY_AM,
    )

    assert out["status"] == "ok", out
    assert out["parts"]["stock_daily"] == {
        "status": "ok", "rows": 1, "source": "baostock",
    }
    assert out["parts"]["stock_daily_qfq"]["appended"] == 1
    assert set(out["parts"]) == {
        "stock_daily", "stock_daily_qfq", "index_daily", "sw_board_valuation",
    }
    qfq = query_daily_qfq("600519", start="20261015", end=TARGET)
    assert qfq["count"] == 2
    assert [row["value_origin"] for row in qfq["rows"]] == [
        "upstream_qfq", "raw_identity",
    ]
    assert qfq["rows"][-1]["close"] == "1710.0000000000"
    conn = psycopg2.connect(pg_ready)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT close, volume, amount, turnover_rate, tradestatus, source"
            " FROM stock_daily_raw WHERE stock_code='600519' AND trade_date=%s",
            (TARGET,),
        )
        assert cur.fetchone() == (1710.0, 3000000, 513000.0, 0.24, 1, "baostock")
        cur.execute("SELECT count(*) FROM stock_daily_raw")
        assert cur.fetchone()[0] == 1
        cur.execute("SELECT count(*) FROM stock_qfq_event")
        assert cur.fetchone()[0] == 0
    conn.close()


def test_morning_initializes_new_listing(pg_ready):
    out = fetch_morning_batch(
        trade_date=TARGET,
        adapter=FakeMorningAdapter(rows=_morning_rows()[1:]),
        adapters=[FakeInitAdapter("fake")], sw_adapters=_sw(), now=NOW_MONDAY_AM,
    )

    assert out["status"] == "ok", out
    assert out["parts"]["stock_daily_qfq"]["new_initialized"] == 1
    qfq = query_daily_qfq("002813", start=TARGET, end=TARGET)
    assert qfq["count"] == 1
    assert qfq["rows"][0]["value_origin"] == "upstream_qfq"
    assert qfq["rows"][0]["close"] == "26.3800000000"


def test_morning_applies_fore_only_event_reanchor(pg_ready):
    previous = {
        **_morning_rows("20261015")[0],
        "open": 10, "high": 11, "low": 9, "close": 10, "preclose": 9.5,
        "volume": 100, "amount": 1000, "adjustflag": 2, "isST": 0,
    }
    current = {
        **_morning_rows()[0],
        "open": 20, "high": 21, "low": 19, "close": 20, "preclose": 5,
        "volume": 1000, "amount": 2000, "change_percent": 100,
    }
    _seed_qfq(pg_ready, [previous], created_at="2026-10-15 12:00+00")
    payload = {
        "fields": list(FIELDS),
        "raw_rows": [
            ["2026-10-15", "sh.600519", "5", "5.5", "4.5", "5", "4.75",
             "100", "10000000", "2", "1", "1", "0.5", "0"],
            ["2026-10-16", "sh.600519", "20", "21", "19", "20", "5",
             "1000", "20000000", "2", "1", "1", "100", "0"],
        ],
        "pages": 1,
    }
    adapter = FakeMorningAdapter(
        rows=[current],
        events=[{"stock_code": "600519", "ex_date": TARGET}],
        fore_history=[
            {"ex_date": "20261015", "foreAdjustFactor": "0.5"},
            {"ex_date": TARGET, "foreAdjustFactor": "1"},
        ],
        qfq_payload=payload,
    )

    out = fetch_morning_batch(
        trade_date=TARGET, adapter=adapter,
        adapters=[FakeInitAdapter("fake")], sw_adapters=_sw(), now=NOW_MONDAY_AM,
    )

    assert out["status"] == "ok", out
    assert out["parts"]["stock_daily_qfq"]["applied_events"] == 1
    qfq = query_daily_qfq("600519", start="20261015", end=TARGET)
    assert [row["close"] for row in qfq["rows"]] == ["5.0000000000", "20.0000000000"]
    assert qfq["rows"][0]["preclose"] == "4.7500000000"
    assert [row["value_origin"] for row in qfq["rows"]] == [
        "local_reanchor", "raw_identity",
    ]
    conn = psycopg2.connect(pg_ready)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT event_factor, fore_latest FROM stock_qfq_event"
            " WHERE stock_code='600519' AND ex_date=%s",
            (TARGET,),
        )
        event_factor, fore_latest = cur.fetchone()
        assert float(event_factor) == 0.5
        assert float(fore_latest) == 1
        cur.execute("SELECT count(*) FROM stock_qfq_event")
        assert cur.fetchone()[0] == 1
        cur.execute(
            "SELECT count(*) FROM stock_daily_raw"
            " WHERE stock_code='600519' AND trade_date=%s",
            (TARGET,),
        )
        assert cur.fetchone()[0] == 1
    conn.close()


def test_morning_recovers_multiple_pending_in_event_date_order(pg_ready):
    days = ("20261013", "20261014", "20261015", TARGET)
    closes = (10, 20, 40, 80)
    qfq_rows = [{
        **_morning_rows(day)[0],
        "open": close, "high": close, "low": close, "close": close,
        "preclose": close / 2, "volume": 100, "amount": 1000,
        "change_percent": 0.5, "adjustflag": 2, "isST": 0,
    } for day, close in zip(days, closes)]
    _seed_qfq(pg_ready, qfq_rows, anchor="20261013", created_at="2026-10-13 12:00+00")
    conn = psycopg2.connect(pg_ready)
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE stock_daily_qfq SET adjustment_status='factor_unverified'"
            " WHERE stock_code='600519' AND trade_date IN ('20261014', '20261015')"
        )
        for day, close in zip(days[1:], closes[1:]):
            cur.execute(
                "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high, low,"
                " close, preclose, volume, amount, turnover_rate, tradestatus,"
                " change_percent, source) VALUES ('600519', %s, %s, %s, %s, %s, %s,"
                " 100, 1000, 1, 1, 0.5, 'baostock')",
                (day, close, close, close, close, close / 2),
            )
    conn.commit()
    conn.close()
    payload = {
        "fields": list(FIELDS),
        "raw_rows": [[
            f"{day[:4]}-{day[4:6]}-{day[6:]}", "sh.600519",
            str(close), str(close), str(close), str(close), str(close / 2),
            "100", "10000000", "2", "1", "1", "0.5", "0",
        ] for day, close in zip(days, closes)],
        "pages": 1,
    }
    adapter = FakeMorningAdapter(
        rows=[{**qfq_rows[-1], "adj": "none"}],
        events=[
            {"stock_code": "600519", "ex_date": "20261014"},
            {"stock_code": "600519", "ex_date": "20261015"},
        ],
        fore_history=[
            {"ex_date": day, "foreAdjustFactor": "1"} for day in days[:3]
        ],
        qfq_payload=payload,
    )

    out = fetch_morning_batch(
        trade_date=TARGET, adapter=adapter,
        adapters=[FakeInitAdapter("fake")], sw_adapters=_sw(), now=NOW_MONDAY_AM,
    )

    assert out["status"] == "ok", out
    assert [call[2] for call in adapter.fore_calls] == ["20261014", "20261015"]
    qfq = query_daily_qfq("600519", start=days[0], end=days[-1])
    assert [float(row["close"]) for row in qfq["rows"]] == list(closes)
    assert qfq["adjustment_pending"] is False


def test_event_failure_commits_raw_identity_and_pending(pg_ready):
    _seed_qfq(pg_ready, [{**_morning_rows("20261015")[0], "adjustflag": 2, "isST": 0}])
    adapter = FakeMorningAdapter(
        rows=_morning_rows()[:1], factor_exc=FetchError("event unavailable"),
    )

    out = fetch_morning_batch(
        trade_date=TARGET, adapter=adapter,
        adapters=[FakeInitAdapter("fake")], sw_adapters=_sw(), now=NOW_MONDAY_AM,
    )

    assert out["status"] == "partial_error"
    assert out["parts"]["stock_daily_qfq"]["appended"] == 1
    qfq = query_daily_qfq("600519", start="20261015", end=TARGET)
    assert qfq["rows"][-1]["value_origin"] == "raw_identity"
    assert qfq["pending_event_dates"] == [TARGET]
    assert qfq["rows"][-1]["adjustment_status"] == "factor_unverified"


def test_raw_failure_preserves_existing_qfq_without_pending(pg_ready):
    _seed_qfq(pg_ready, [{**_morning_rows("20261015")[0], "adjustflag": 2, "isST": 0}])
    exc = FetchError("baostock 登录失败")
    exc.__cause__ = ConnectionRefusedError("connection refused")

    out = fetch_morning_batch(
        trade_date=TARGET, adapter=FakeMorningAdapter(exc=exc),
        adapters=[FakeInitAdapter("fake")], sw_adapters=_sw(), now=NOW_MONDAY_AM,
    )

    assert out["status"] == "partial_error"
    assert out["parts"]["stock_daily"]["error_kind"] == "upstream_unreachable"
    qfq = query_daily_qfq("600519", start="20261015", end=TARGET)
    assert qfq["count"] == 1
    assert qfq["adjustment_pending"] is False
    assert _ledger(pg_ready, "stock_daily_raw")[0][2:6] == (
        "error", None, None, "upstream_unreachable",
    )


def test_empty_raw_is_normal_empty(pg_ready):
    out = fetch_morning_batch(
        trade_date=TARGET, adapter=FakeMorningAdapter(),
        adapters=[FakeInitAdapter("fake")], sw_adapters=_sw(), now=NOW_MONDAY_AM,
    )

    assert out["status"] == "ok", out
    assert out["parts"]["stock_daily"]["status"] == "empty"
    assert out["parts"]["stock_daily_qfq"]["status"] == "empty"
    assert _ledger(pg_ready, "stock_daily_raw")[0][2] == "empty"


def test_morning_rerun_is_idempotent(pg_ready):
    _seed_qfq(pg_ready, [{**_morning_rows("20261015")[0], "adjustflag": 2, "isST": 0}])
    for _ in range(2):
        out = fetch_morning_batch(
            trade_date=TARGET,
            adapter=FakeMorningAdapter(rows=_morning_rows()[:1]),
            adapters=[FakeInitAdapter("fake")], sw_adapters=_sw(), now=NOW_MONDAY_AM,
        )
        assert out["status"] == "ok"
    qfq = query_daily_qfq("600519", start="20261015", end=TARGET)
    assert qfq["count"] == 2
    conn = psycopg2.connect(pg_ready)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM stock_daily_raw")
        assert cur.fetchone()[0] == 1
    conn.close()


def test_default_target_is_previous_trading_day(pg_ready):
    adapter = FakeMorningAdapter()
    out = fetch_morning_batch(
        adapter=adapter, adapters=[FakeInitAdapter("fake")],
        sw_adapters=_sw(), now=NOW_MONDAY_AM,
    )
    assert out["trade_date"] == TARGET
    assert adapter.calls == [TARGET]


def test_intraday_today_is_rejected(pg_ready):
    out = fetch_morning_batch(
        trade_date="20261019",
        adapter=FakeMorningAdapter(rows=_morning_rows("20261019")),
        adapters=[FakeInitAdapter("fake")], sw_adapters=_sw(),
        now=datetime(2026, 10, 19, 10, 0, tzinfo=_TZ8),
    )
    assert out["status"] == "error"
    assert _ledger(pg_ready, "stock_daily_raw") == []


class TestIndexTailFill:
    def _seed_index(self, dsn, code, rows):
        conn = psycopg2.connect(dsn)
        upsert_index_daily(conn, code, rows, "seed")
        conn.close()

    def _index_row(self, day):
        return {
            "trade_date": day, "open": 1.0, "high": 1.0, "low": 1.0,
            "close": 1.0, "volume": 1, "amount": 1.0, "amplitude": None,
            "change_percent": 0.1, "change_amount": None, "turnover_rate": None,
        }

    def test_missing_tail_filled(self, pg_ready):
        for code in (
            "000001", "399001", "399006", "000300", "000016", "000905",
            "000688", "000852", "000680",
        ):
            last = "20261014" if code == "000001" else TARGET
            self._seed_index(pg_ready, code, [self._index_row(last)])
        filler = FakeInitAdapter("fake", index_rows=[self._index_row(TARGET)])

        out = fetch_morning_batch(
            trade_date=TARGET, adapter=FakeMorningAdapter(),
            adapters=[filler], sw_adapters=_sw(), now=NOW_MONDAY_AM,
        )

        assert out["parts"]["index_daily"]["status"] == "ok"
        conn = psycopg2.connect(pg_ready)
        assert select_index_daily(conn, "000001", limit=2)[-1]["trade_date"] == TARGET
        assert len(select_index_daily(conn, "399001", limit=2)) == 1
        conn.close()
        assert filler.calls == ["index"]

    def test_index_fill_failure_is_independent(self, pg_ready):
        self._seed_index(pg_ready, "000001", [self._index_row("20261014")])
        out = fetch_morning_batch(
            trade_date=TARGET, adapter=FakeMorningAdapter(),
            adapters=[FakeInitAdapter("fake", fail=("index",))],
            sw_adapters=_sw(), now=NOW_MONDAY_AM,
        )
        assert out["parts"]["index_daily"]["status"] == "error"
        assert out["parts"]["stock_daily"]["status"] == "empty"
        assert out["status"] == "partial_error"
        assert _ledger(pg_ready, "index_daily")[0][2] == "error"


class TestSchedulerMorningCli:
    def test_morning_subcommand(self, pg_ready, capsys, monkeypatch):
        monkeypatch.setattr(
            scheduler, "fetch_morning_batch",
            lambda **kw: {"status": "ok", "trade_date": TARGET, "parts": {}},
        )
        rc = scheduler.main(["morning"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["job"] == "morning"
        assert out["status"] == "ok"

    def test_morning_partial_failure_exit_1(self, pg_ready, capsys, monkeypatch):
        monkeypatch.setattr(
            scheduler, "fetch_morning_batch",
            lambda **kw: {
                "status": "partial_error", "trade_date": TARGET,
                "parts": {"stock_daily": {"status": "error"}},
            },
        )
        rc = scheduler.main(["morning"])
        assert rc == 1
        assert json.loads(capsys.readouterr().out)["status"] == "partial_error"


class TestSwBoardValuationPart:
    def _valuation_rows(self, dsn, trade_date):
        conn = psycopg2.connect(dsn)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT board_code, board_name, level, close_index, turnover_rate,"
                " pe_ratio, pb_ratio, float_cap, dividend_yield"
                " FROM sw_board_valuation WHERE trade_date=%s ORDER BY board_code",
                (trade_date,),
            )
            rows = cur.fetchall()
        conn.close()
        return rows

    def test_valuation_rows_land_and_remain_queryable(self, pg_ready):
        out = fetch_morning_batch(
            trade_date=TARGET, adapter=FakeMorningAdapter(),
            adapters=[FakeInitAdapter("fake")], sw_adapters=_sw(), now=NOW_MONDAY_AM,
        )
        assert out["parts"]["sw_board_valuation"]["status"] == "ok"
        rows = self._valuation_rows(pg_ready, TARGET)
        assert len(rows) == 2
        assert rows[0][:3] == ("801010", "农林牧渔", 1)
        assert rows[0][3:] == (2491.17, 4.65, 78.88, 2.37, 5_664_540_000.0, 1.43)
        from qstock_core.read_model.board import query_board_data

        queried = query_board_data("sw_board_valuation", trade_date=TARGET)
        assert queried["status"] == "ok"
        assert queried["count"] == 2

    def test_valuation_rerun_is_idempotent(self, pg_ready):
        for _ in range(2):
            fetch_morning_batch(
                trade_date=TARGET, adapter=FakeMorningAdapter(),
                adapters=[FakeInitAdapter("fake")], sw_adapters=_sw(), now=NOW_MONDAY_AM,
            )
        assert len(self._valuation_rows(pg_ready, TARGET)) == 2
        assert _ledger(pg_ready, "sw_board_valuation")[0][2:5] == ("ok", "swsresearch", 2)

    def test_valuation_empty_is_not_error(self, pg_ready):
        out = fetch_morning_batch(
            trade_date=TARGET, adapter=FakeMorningAdapter(),
            adapters=[FakeInitAdapter("fake")], sw_adapters=_sw(analysis=[]),
            now=NOW_MONDAY_AM,
        )
        assert out["parts"]["sw_board_valuation"]["status"] == "empty"
        assert _ledger(pg_ready, "sw_board_valuation")[0][2] == "empty"

    def test_valuation_failure_is_independent(self, pg_ready):
        out = fetch_morning_batch(
            trade_date=TARGET, adapter=FakeMorningAdapter(),
            adapters=[FakeInitAdapter("fake")], sw_adapters=_sw(fail=("analysis",)),
            now=NOW_MONDAY_AM,
        )
        assert out["parts"]["sw_board_valuation"]["status"] == "error"
        assert out["parts"]["stock_daily"]["status"] == "empty"
        assert out["status"] == "partial_error"
