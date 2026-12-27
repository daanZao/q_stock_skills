import json
import threading
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import psycopg2
import pytest

from qstock_core.domain.errors import FetchError
from qstock_cli.adapters.baostock_adapter import map_qfq_rows
from qstock_cli.qfq_backfill import FIELDS
from qstock_cli.ddl import ensure_schema
from qstock_cli.tools_daily import initialize_daily_qfq
from qstock_core.read_model.daily import query_daily_qfq
from qstock_core.read_model.repository import select_daily_raw_fixed


@pytest.fixture(autouse=True)
def _reconcile_artifacts(monkeypatch, tmp_path):
    monkeypatch.setenv(
        "QSTOCK_QFQ_RECONCILE_ROOT", str(tmp_path / "reconciliation")
    )


class FakeQfqAdapter:
    name = "baostock"

    def __init__(self, rows):
        self.rows = rows

    def fetch_qfq_daily(self, stock_code, start, end):
        return self.rows


class FakeQfqEventAdapter:
    name = "baostock"

    def __init__(
        self, *, daily_events=None, factor_history=None, daily_errors=None,
        factor_errors=None, qfq_payload=None,
    ):
        self.daily_events = daily_events or []
        self.factor_history = factor_history or []
        self.daily_errors = daily_errors or {}
        self.factor_errors = factor_errors or {}
        self.qfq_payload = qfq_payload
        self.daily_calls = []
        self.factor_calls = []
        self.qfq_calls = []

    def fetch_qfq_daily_events(self, trade_date):
        self.daily_calls.append(trade_date)
        if trade_date in self.daily_errors:
            raise self.daily_errors[trade_date]
        return self.daily_events

    def fetch_qfq_factor_history(self, stock_code, start, end):
        self.factor_calls.append((stock_code, start, end))
        if end in self.factor_errors:
            raise self.factor_errors[end]
        return [
            row for row in self.factor_history
            if str(row.get("ex_date") or "") <= end
        ]

    def fetch_qfq_daily_result(self, stock_code, start, end):
        self.qfq_calls.append((stock_code, start, end))
        if self.qfq_payload is None:
            raise FetchError("没有 fake 对账响应")
        raw_rows = [
            row for row in self.qfq_payload["raw_rows"]
            if start <= row[0].replace("-", "") <= end
        ]
        return {
            **self.qfq_payload,
            "raw_rows": raw_rows,
            "rows": map_qfq_rows(list(FIELDS), raw_rows),
        }


def _qfq_rows():
    return [
        {
            "stock_code": "600519",
            "trade_date": day,
            "open": Decimal("10.1234567891"),
            "high": Decimal("11.1234567891"),
            "low": Decimal("9.1234567891"),
            "close": Decimal("10.1234567891"),
            "preclose": Decimal("9.8765432109"),
            "volume": 123456,
            "amount": Decimal("1234.5678"),
            "adjustflag": 2,
            "turnover_rate": 1.25,
            "tradestatus": 1,
            "change_percent": 0.5,
            "isST": 0,
        }
        for day in ("20240102", "20240103")
    ]


def _init(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()
    assert initialize_daily_qfq(
        "600519",
        start="20240101",
        end="20240131",
        adapters=[FakeQfqAdapter(_qfq_rows())],
    )["status"] == "ok"
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE stock_daily_qfq SET created_at='2024-01-03 12:00+00'"
        )
    conn.commit()
    conn.close()


def _insert_raw(pg_test, **overrides):
    row = {
        "stock_code": "600519",
        "trade_date": "20240104",
        "open": Decimal("20.25"),
        "high": Decimal("21.5"),
        "low": Decimal("19.75"),
        "close": Decimal("20.0"),
        "preclose": Decimal("10.1234567891"),
        "volume": 654321,
        "amount": Decimal("2345.6789"),
        "turnover_rate": 2.5,
        "tradestatus": 1,
        "change_percent": 97.5,
        "source": "baostock",
    }
    row.update(overrides)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high, low, close,"
            " preclose, volume, amount, turnover_rate, tradestatus, change_percent, source)"
            " VALUES (%(stock_code)s, %(trade_date)s, %(open)s, %(high)s, %(low)s,"
            " %(close)s, %(preclose)s, %(volume)s, %(amount)s, %(turnover_rate)s,"
            " %(tradestatus)s, %(change_percent)s, %(source)s)",
            row,
        )
    conn.commit()
    conn.close()


def test_append_without_initialization_preserves_invalid_response_contract(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()
    _insert_raw(pg_test)

    result = append_daily_qfq(
        "600519", "20240104", adapters=[FakeQfqEventAdapter()]
    )

    assert result["status"] == "error"
    assert result["error_kind"] == "invalid_response"


def test_append_without_event_copies_raw_identity_without_factor_history(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    adapter = FakeQfqEventAdapter()

    result = append_daily_qfq("600519", "20240104", adapters=[adapter])

    assert result["status"] == "ok"
    assert result["tool"] == "append_daily_qfq"
    assert result["rows_upserted"] == 1
    assert result["event_applied"] is False
    assert adapter.daily_calls == ["20240104"]
    assert adapter.factor_calls == []
    conn = psycopg2.connect(pg_test)
    raw = select_daily_raw_fixed(conn, "600519", "20240104", "20240104")
    conn.close()
    assert len(raw) == 1
    qfq = query_daily_qfq("600519", start="20240101", end="20240131")
    assert qfq["count"] == 3
    latest = qfq["rows"][-1]
    assert latest["open"] == "20.2500000000"
    assert latest["high"] == "21.5000000000"
    assert latest["low"] == "19.7500000000"
    assert latest["close"] == "20.0000000000"
    assert latest["preclose"] == "10.1234567891"
    assert latest["volume"] == 654321
    assert latest["amount"] == 2345.6789
    assert latest["turnover_rate"] == 2.5
    assert latest["tradestatus"] == 1
    assert latest["change_percent"] == 97.5
    assert latest["source"] == "baostock"
    assert latest["value_origin"] == "raw_identity"
    assert latest["qfq_anchor_date"] == "20240103"
    assert latest["adjustment_status"] is None


def test_append_existing_past_row_is_idempotent_after_later_tail(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    _insert_raw(pg_test, trade_date="20240105")
    adapter = FakeQfqEventAdapter()
    assert append_daily_qfq("600519", "20240104", adapters=[adapter])["status"] == "ok"
    assert append_daily_qfq("600519", "20240105", adapters=[adapter])["status"] == "ok"

    result = append_daily_qfq("600519", "20240104", adapters=[adapter])

    assert result["status"] == "ok", result
    assert result["rows_upserted"] == 0
    assert query_daily_qfq("600519", start="20240101", end="20240131")["count"] == 4

    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("DELETE FROM stock_daily_qfq WHERE stock_code='600519' AND trade_date='20240104'")
    conn.commit()
    conn.close()
    rejected = append_daily_qfq("600519", "20240104", adapters=[adapter])
    assert rejected["status"] == "error"
    backfilled = append_daily_qfq(
        "600519", "20240104", adapters=[adapter], allow_backfill=True,
    )
    assert backfilled["status"] == "ok", backfilled
    assert backfilled["rows_upserted"] == 1
    assert query_daily_qfq("600519", start="20240101", end="20240131")["count"] == 4


@pytest.mark.parametrize("allow_backfill", [False, True])
def test_backfill_before_processed_event_is_rejected_without_inserting_raw_identity(
    pg_test, allow_backfill
):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    event = FakeQfqEventAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240104"}],
        factor_history=[{
            "stock_code": "600519",
            "ex_date": "20240104",
            "foreAdjustFactor": Decimal("0.5"),
        }],
    )
    assert append_daily_qfq("600519", "20240104", adapters=[event])["status"] == "ok"
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM stock_daily_qfq"
            " WHERE stock_code='600519' AND trade_date='20240103'"
        )
    conn.commit()
    conn.close()
    _insert_raw(pg_test, trade_date="20240103")

    result = append_daily_qfq(
        "600519", "20240103", adapters=[FakeQfqEventAdapter()],
        allow_backfill=allow_backfill,
    )

    assert result["status"] == "error"
    assert result["error_kind"] == "backfill_after_processed_event"
    assert result["rows_upserted"] == 0
    assert "qfq-refresh" in result["error"]
    rows = query_daily_qfq("600519", start="20240101", end="20240131")["rows"]
    assert [row["trade_date"] for row in rows] == ["20240102", "20240104"]
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT ex_date FROM stock_qfq_event WHERE stock_code='600519'")
        assert cur.fetchall() == [("20240104",)]
    conn.close()


def test_append_without_raw_preserves_existing_qfq_without_pending(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    adapter = FakeQfqEventAdapter(
        daily_errors={"20240104": FetchError("event reset", kind="connection")}
    )

    result = append_daily_qfq("600519", "20240104", adapters=[adapter])

    assert result["status"] == "ok"
    assert result["rows_upserted"] == 0
    assert result["empty_kind"] == "no_data_for_date"
    assert adapter.daily_calls == []
    qfq = query_daily_qfq("600519", start="20240101", end="20240131")
    assert qfq["count"] == 2
    assert qfq["adjustment_pending"] is False
    assert qfq["pending_event_dates"] == []


def test_append_without_raw_still_recovers_previous_pending(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    failing = FakeQfqEventAdapter(
        daily_errors={"20240104": FetchError("event reset", kind="connection")}
    )
    assert append_daily_qfq("600519", "20240104", adapters=[failing])["status"] == "error"
    assert query_daily_qfq("600519", days=400)["pending_event_dates"] == ["20240104"]

    recovering = FakeQfqEventAdapter(daily_events=[])
    result = append_daily_qfq("600519", "20240105", adapters=[recovering])

    assert result["status"] == "ok"
    assert result["rows_upserted"] == 0
    assert result["empty_kind"] == "no_data_for_date"
    assert recovering.daily_calls == ["20240104"]
    qfq = query_daily_qfq("600519", start="20240101", end="20240131")
    assert qfq["count"] == 3
    assert qfq["adjustment_pending"] is False
    assert qfq["pending_event_dates"] == []


def test_append_without_raw_preserves_same_day_factor_unverified(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    failing = FakeQfqEventAdapter(
        daily_errors={"20240104": FetchError("event reset", kind="connection")}
    )
    assert append_daily_qfq("600519", "20240104", adapters=[failing])["status"] == "error"
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM stock_daily_raw WHERE stock_code='600519' AND trade_date='20240104'"
        )
    conn.commit()
    conn.close()
    recovering = FakeQfqEventAdapter(daily_events=[])

    result = append_daily_qfq("600519", "20240104", adapters=[recovering])

    assert result["status"] == "ok"
    assert result["rows_upserted"] == 0
    assert result["empty_kind"] == "no_data_for_date"
    assert recovering.daily_calls == []
    qfq = query_daily_qfq("600519", start="20240101", end="20240131")
    assert qfq["pending_event_dates"] == ["20240104"]
    assert qfq["rows"][-1]["adjustment_status"] == "factor_unverified"


def test_previous_pending_failure_preserves_same_day_pending_without_raw(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    failing = FakeQfqEventAdapter(
        daily_errors={"20240104": FetchError("event reset", kind="connection")}
    )
    assert append_daily_qfq("600519", "20240104", adapters=[failing])["status"] == "error"
    _insert_raw(pg_test, trade_date="20240105")
    failing.daily_errors["20240105"] = FetchError("event reset", kind="connection")
    assert append_daily_qfq("600519", "20240105", adapters=[failing])["status"] == "error"
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM stock_daily_raw WHERE stock_code='600519' AND trade_date='20240105'"
        )
    conn.commit()
    conn.close()
    recovering = FakeQfqEventAdapter(
        daily_errors={"20240104": FetchError("still unavailable", kind="connection")}
    )

    result = append_daily_qfq("600519", "20240105", adapters=[recovering])

    assert result["status"] == "error"
    assert result["rows_upserted"] == 0
    qfq = query_daily_qfq("600519", start="20240101", end="20240131")
    assert qfq["pending_event_dates"] == ["20240104", "20240105"]
    assert qfq["rows"][-1]["adjustment_status"] == "factor_unverified"


def test_daily_event_failure_commits_new_row_and_marks_factor_unverified(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    adapter = FakeQfqEventAdapter(
        daily_errors={"20240104": FetchError("event reset", kind="connection")}
    )

    result = append_daily_qfq("600519", "20240104", adapters=[adapter])

    assert result["status"] == "error"
    assert result["error_kind"] == "upstream_unreachable"
    assert result["rows_upserted"] == 1
    assert adapter.factor_calls == []
    qfq = query_daily_qfq("600519", start="20240101", end="20240131")
    assert qfq["count"] == 3
    assert qfq["adjustment_pending"] is True
    assert qfq["pending_event_dates"] == ["20240104"]
    assert qfq["rows"][-1]["value_origin"] == "raw_identity"
    assert qfq["rows"][-1]["close"] == "20.0000000000"
    assert qfq["rows"][-1]["adjustment_status"] == "factor_unverified"


def test_factor_failure_commits_new_row_and_marks_reanchor_pending(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    before = query_daily_qfq("600519", start="20240101", end="20240103")["rows"]
    adapter = FakeQfqEventAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240104"}],
        factor_errors={"20240104": FetchError("factor reset", kind="connection")},
    )

    result = append_daily_qfq("600519", "20240104", adapters=[adapter])

    assert result["status"] == "error"
    assert result["error_kind"] == "upstream_unreachable"
    assert result["rows_upserted"] == 1
    qfq = query_daily_qfq("600519", start="20240101", end="20240131")
    assert qfq["rows"][:2] == before
    assert qfq["pending_event_dates"] == ["20240104"]
    assert qfq["rows"][-1]["value_origin"] == "raw_identity"
    assert qfq["rows"][-1]["adjustment_status"] == "reanchor_pending"


def test_same_day_recheck_clears_factor_unverified_on_confirmed_empty(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    failing = FakeQfqEventAdapter(
        daily_errors={"20240104": FetchError("event reset", kind="connection")}
    )
    append_daily_qfq("600519", "20240104", adapters=[failing])

    result = append_daily_qfq(
        "600519", "20240104", adapters=[FakeQfqEventAdapter()]
    )

    assert result["status"] == "ok"
    qfq = query_daily_qfq("600519", start="20240101", end="20240131")
    assert qfq["adjustment_pending"] is False
    assert qfq["pending_event_dates"] == []
    assert qfq["rows"][-1]["adjustment_status"] is None


def test_later_append_rechecks_unverified_date_and_clears_confirmed_empty(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    failing = FakeQfqEventAdapter(
        daily_errors={"20240104": FetchError("event reset", kind="connection")}
    )
    assert append_daily_qfq("600519", "20240104", adapters=[failing])["status"] == "error"

    _insert_raw(pg_test, trade_date="20240105")
    recovering = FakeQfqEventAdapter()
    result = append_daily_qfq("600519", "20240105", adapters=[recovering])

    assert result["status"] == "ok"
    assert result["rows_upserted"] == 1
    assert recovering.daily_calls.count("20240104") == 1
    qfq = query_daily_qfq("600519", start="20240101", end="20240131")
    assert qfq["count"] == 4
    assert qfq["adjustment_pending"] is False
    assert qfq["pending_event_dates"] == []
    assert qfq["rows"][2]["adjustment_status"] is None
    assert qfq["rows"][2]["close"] == "20.0000000000"
    assert qfq["rows"][3]["trade_date"] == "20240105"
    assert qfq["rows"][3]["value_origin"] == "raw_identity"


def test_compensation_failure_still_commits_later_new_row(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    failing = FakeQfqEventAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240104"}],
        factor_errors={"20240104": FetchError("factor reset", kind="connection")},
    )
    assert append_daily_qfq("600519", "20240104", adapters=[failing])["status"] == "error"

    _insert_raw(pg_test, trade_date="20240105")
    still_failing = FakeQfqEventAdapter(
        factor_errors={"20240104": FetchError("still reset", kind="connection")}
    )
    result = append_daily_qfq("600519", "20240105", adapters=[still_failing])

    assert result["status"] == "error"
    assert result["error_kind"] == "upstream_unreachable"
    assert result["rows_upserted"] == 1
    qfq = query_daily_qfq("600519", start="20240101", end="20240131")
    assert qfq["count"] == 4
    assert qfq["pending_event_dates"] == ["20240104"]
    assert qfq["rows"][2]["adjustment_status"] == "reanchor_pending"
    assert qfq["rows"][3]["trade_date"] == "20240105"
    assert qfq["rows"][3]["value_origin"] == "raw_identity"
    assert qfq["rows"][3]["adjustment_status"] is None


def test_daily_event_retry_failure_does_not_downgrade_reanchor_pending(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    factor_failure = FakeQfqEventAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240104"}],
        factor_errors={"20240104": FetchError("factor reset", kind="connection")},
    )
    assert append_daily_qfq("600519", "20240104", adapters=[factor_failure])["status"] == "error"

    event_failure = FakeQfqEventAdapter(
        daily_errors={"20240104": FetchError("event reset", kind="connection")}
    )
    result = append_daily_qfq("600519", "20240104", adapters=[event_failure])

    assert result["status"] == "error"
    assert result["rows_upserted"] == 1
    qfq = query_daily_qfq("600519", start="20240101", end="20240131")
    assert qfq["pending_event_dates"] == ["20240104"]
    assert qfq["rows"][-1]["adjustment_status"] == "reanchor_pending"


def test_confirmed_pending_event_becomes_reanchor_pending_when_factor_fails(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    event_failure = FakeQfqEventAdapter(
        daily_errors={"20240104": FetchError("event reset", kind="connection")}
    )
    assert append_daily_qfq("600519", "20240104", adapters=[event_failure])["status"] == "error"

    _insert_raw(pg_test, trade_date="20240105")
    factor_failure = FakeQfqEventAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240104"}],
        factor_errors={"20240104": FetchError("factor reset", kind="connection")},
    )
    result = append_daily_qfq("600519", "20240105", adapters=[factor_failure])

    assert result["status"] == "error"
    assert result["rows_upserted"] == 1
    qfq = query_daily_qfq("600519", start="20240101", end="20240131")
    assert qfq["pending_event_dates"] == ["20240104"]
    assert qfq["rows"][2]["adjustment_status"] == "reanchor_pending"
    assert qfq["rows"][3]["adjustment_status"] is None


def test_concurrent_append_cannot_pass_in_flight_older_pending(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    failing = FakeQfqEventAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240104"}],
        factor_errors={"20240104": FetchError("factor reset", kind="connection")},
    )
    append_daily_qfq("600519", "20240104", adapters=[failing])
    _insert_raw(pg_test, trade_date="20240105")
    _insert_raw(pg_test, trade_date="20240106")

    entered = threading.Event()
    release = threading.Event()
    newer_started = threading.Event()

    class BlockingAdapter(FakeQfqEventAdapter):
        def fetch_qfq_daily_events(self, trade_date):
            if trade_date == "20240106":
                newer_started.set()
            return []

        def fetch_qfq_factor_history(self, stock_code, start, end):
            self.factor_calls.append((stock_code, start, end))
            entered.set()
            assert release.wait(5)
            return [{
                "stock_code": "600519", "ex_date": "20240104",
                "foreAdjustFactor": Decimal("1"),
            }]

    payload = _identity_payload()
    payload["raw_rows"].append([
        "2024-01-05", "sh.600519", "20.25", "21.5", "19.75", "20.0",
        "10.1234567891", "654321", "2345.6789", "2", "2.5", "1", "97.5", "0",
    ])
    payload["rows"] = map_qfq_rows(list(FIELDS), payload["raw_rows"])
    adapter = BlockingAdapter(qfq_payload=payload)
    results = []
    errors = []

    def run(day):
        try:
            results.append(append_daily_qfq("600519", day, adapters=[adapter]))
        except Exception as exc:
            errors.append(exc)

    older = threading.Thread(target=run, args=("20240105",))
    newer = threading.Thread(target=run, args=("20240106",))
    older.start()
    assert entered.wait(5)
    newer.start()
    try:
        assert not newer_started.wait(0.2)
    finally:
        release.set()
        older.join(5)
        newer.join(5)

    assert not older.is_alive()
    assert not newer.is_alive()
    assert errors == []
    assert [result["status"] for result in results] == ["ok", "ok"]
    qfq = query_daily_qfq("600519", start="20240101", end="20240131")
    assert qfq["count"] == 5
    assert qfq["adjustment_pending"] is False
    assert qfq["rows"][-1]["trade_date"] == "20240106"


def _multi_pending_payload():
    raw_rows = [[
        day, "sh.600519", close, close, close, close, close,
        "1000", "200000", "2", "1", "1", "0.5", "0",
    ] for day, close in (
        ("2024-01-02", "80.9876543128"),
        ("2024-01-03", "80.9876543128"),
        ("2024-01-04", "640.0000000000"),
        ("2024-01-05", "320.0000000000"),
        ("2024-01-06", "160.0000000000"),
    )]
    return {
        "fields": list(FIELDS), "raw_rows": raw_rows,
        "rows": map_qfq_rows(list(FIELDS), raw_rows), "pages": 1,
    }


def test_multiple_pending_recover_in_event_order_and_replay_is_idempotent(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    failing = FakeQfqEventAdapter(
        daily_errors={
            day: FetchError("event reset", kind="connection")
            for day in ("20240104", "20240105")
        }
    )
    for day in ("20240104", "20240105"):
        _insert_raw(
            pg_test, trade_date=day, open=160, high=160, low=160,
            close=160, preclose=160,
        )
        assert append_daily_qfq("600519", day, adapters=[failing])["status"] == "error"
    assert query_daily_qfq("600519", days=1)["pending_event_dates"] == [
        "20240104", "20240105"
    ]

    _insert_raw(
        pg_test, trade_date="20240106", open=160, high=160, low=160,
        close=160, preclose=160,
    )
    recovering = FakeQfqEventAdapter(
        daily_events=[
            {"stock_code": "600519", "ex_date": day}
            for day in ("20240104", "20240105", "20240106")
        ],
        factor_history=[
            {
                "stock_code": "600519", "ex_date": day,
                "foreAdjustFactor": Decimal(factor),
            }
            for day, factor in (
                ("20200101", "1"), ("20240104", "0.5"),
                ("20240105", "0.25"), ("20240106", "0.125"),
            )
        ],
        qfq_payload=_multi_pending_payload(),
    )
    result = append_daily_qfq("600519", "20240106", adapters=[recovering])

    assert result["status"] == "ok"
    assert result["event_applied"] is False
    assert result["recovery"]["status"] == "refreshed"
    assert [call[2] for call in recovering.factor_calls] == [
        "20240104", "20240105", "20240106", "20240106"
    ]
    recovered = query_daily_qfq("600519", start="20240101", end="20240131")
    assert recovered["adjustment_pending"] is False
    assert [row["close"] for row in recovered["rows"]] == [
        "80.9876543128", "80.9876543128",
        "640.0000000000", "320.0000000000", "160.0000000000",
    ]
    assert [row["qfq_anchor_date"] for row in recovered["rows"][:2]] == [
        "20240106", "20240106"
    ]

    replay = append_daily_qfq("600519", "20240106", adapters=[recovering])
    assert replay["status"] == "ok"
    assert replay["event_applied"] is False
    assert query_daily_qfq("600519", start="20240101", end="20240131") == recovered


def test_first_pending_failure_stops_later_events_but_commits_current(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    failing = FakeQfqEventAdapter(
        daily_errors={
            day: FetchError("event reset", kind="connection")
            for day in ("20240104", "20240105")
        }
    )
    for day in ("20240104", "20240105"):
        _insert_raw(pg_test, trade_date=day)
        append_daily_qfq("600519", day, adapters=[failing])

    _insert_raw(pg_test, trade_date="20240106")
    recovering = FakeQfqEventAdapter(
        daily_events=[
            {"stock_code": "600519", "ex_date": day}
            for day in ("20240104", "20240105", "20240106")
        ],
        factor_errors={
            "20240104": FetchError("first factor still fails", kind="connection")
        },
    )
    result = append_daily_qfq("600519", "20240106", adapters=[recovering])

    assert result["status"] == "error"
    assert result["rows_upserted"] == 1
    assert [call[2] for call in recovering.factor_calls] == ["20240104"]
    qfq = query_daily_qfq("600519", start="20240101", end="20240131")
    assert qfq["pending_event_dates"] == ["20240104", "20240105", "20240106"]
    assert [row["adjustment_status"] for row in qfq["rows"][2:]] == [
        "reanchor_pending", "factor_unverified", "reanchor_pending"
    ]
    assert [row["close"] for row in qfq["rows"][2:]] == [
        "20.0000000000", "20.0000000000", "20.0000000000"
    ]


def test_reanchor_write_failure_preserves_new_row_and_pending(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    before = query_daily_qfq("600519", start="20240101", end="20240103")["rows"]
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "CREATE FUNCTION fail_qfq_reanchor_test() RETURNS trigger AS $$"
            " BEGIN IF OLD.trade_date < '20240104' THEN"
            " RAISE EXCEPTION 'injected reanchor failure'; END IF; RETURN NEW; END;"
            " $$ LANGUAGE plpgsql"
        )
        cur.execute(
            "CREATE TRIGGER fail_qfq_reanchor_test BEFORE UPDATE ON stock_daily_qfq"
            " FOR EACH ROW EXECUTE FUNCTION fail_qfq_reanchor_test()"
        )
    conn.commit()
    conn.close()
    adapter = FakeQfqEventAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240104"}],
        factor_history=[{
            "stock_code": "600519", "ex_date": "20240104",
            "foreAdjustFactor": Decimal("0.5"),
        }],
    )
    try:
        result = append_daily_qfq("600519", "20240104", adapters=[adapter])

        assert result["status"] == "error"
        assert result["error_kind"] == "write_failed"
        assert result["rows_upserted"] == 1
        qfq = query_daily_qfq("600519", start="20240101", end="20240131")
        assert qfq["count"] == 3
        assert qfq["rows"][:2] == before
        assert qfq["rows"][-1]["value_origin"] == "raw_identity"
        assert qfq["rows"][-1]["adjustment_status"] == "reanchor_pending"
    finally:
        conn = psycopg2.connect(pg_test)
        with conn.cursor() as cur:
            cur.execute(
                "DROP TRIGGER IF EXISTS fail_qfq_reanchor_test ON stock_daily_qfq"
            )
            cur.execute("DROP FUNCTION IF EXISTS fail_qfq_reanchor_test()")
        conn.commit()
        conn.close()


def test_query_discloses_all_pending_reasons_outside_empty_window(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    for day in ("20240104", "20240105"):
        _insert_raw(pg_test, trade_date=day)
        failing = FakeQfqEventAdapter(
            daily_errors={day: FetchError("event reset", kind="connection")}
        )
        append_daily_qfq("600519", day, adapters=[failing])

    current_event = FakeQfqEventAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240105"}],
        daily_errors={
            "20240104": FetchError("old event still unavailable", kind="connection")
        },
    )
    append_daily_qfq("600519", "20240105", adapters=[current_event])

    qfq = query_daily_qfq("600519", start="20250101", end="20250131")

    assert qfq["count"] == 0
    assert qfq["rows"] == []
    assert qfq["adjustment_pending"] is True
    assert qfq["pending_event_dates"] == ["20240104", "20240105"]
    assert "事件集尚未核验" in qfq["note"]
    assert "事件日前历史尚未完成重锚" in qfq["note"]
    assert "当日及之后新行仍然有效" in qfq["note"]


def _reconcile_payload():
    rows = []
    for day in ("2024-01-02", "2024-01-03"):
        rows.append([
            day, "sh.600519", "20.2469135782", "22.2469135782",
            "18.2469135782", "20.2469135782", "19.7530864218",
            "123456", "2345.6789", "2", "2.5", "1", "97.5", "0",
        ])
    rows.append([
        "2024-01-04", "sh.600519", "20.25", "21.5", "19.75", "20.0",
        "10.1234567891", "654321", "2345.6789", "2", "2.5", "1", "97.5", "0",
    ])
    return {
        "fields": list(FIELDS), "raw_rows": rows,
        "rows": map_qfq_rows(list(FIELDS), rows), "pages": 1,
    }


def _identity_payload():
    rows = []
    for day in ("2024-01-02", "2024-01-03"):
        rows.append([
            day, "sh.600519", "10.1234567891", "11.1234567891",
            "9.1234567891", "10.1234567891", "9.8765432109",
            "123456", "2345.6789", "2", "2.5", "1", "97.5", "0",
        ])
    rows.append([
        "2024-01-04", "sh.600519", "20.25", "21.5", "19.75", "20.0",
        "10.1234567891", "654321", "2345.6789", "2", "2.5", "1", "97.5", "0",
    ])
    return {
        "fields": list(FIELDS), "raw_rows": rows,
        "rows": map_qfq_rows(list(FIELDS), rows), "pages": 1,
    }


def test_candidate_event_already_in_baseline_only_advances_unified_anchor(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("UPDATE stock_daily_qfq SET created_at='2024-01-05 12:00+00'")
    conn.commit()
    conn.close()
    _insert_raw(pg_test)
    before = query_daily_qfq("600519", start="20240101", end="20240103")["rows"]
    adapter = FakeQfqEventAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240104"}],
        factor_history=[
            {"stock_code": "600519", "ex_date": "20200101", "foreAdjustFactor": Decimal("0.5")},
            {"stock_code": "600519", "ex_date": "20240104", "foreAdjustFactor": Decimal("1")},
        ],
        qfq_payload=_identity_payload(),
    )

    result = append_daily_qfq("600519", "20240104", adapters=[adapter])

    assert result["status"] == "ok", result
    assert result["event_applied"] is False
    assert result["reanchored_rows"] == 0
    assert result["reconciliation"]["status"] == "passed"
    assert any(
        sample["sample_date"] == "20240104" and sample["status"] == "passed"
        for sample in result["reconciliation"]["samples"]
    )
    after = query_daily_qfq("600519", start="20240101", end="20240131")["rows"]
    assert [row["close"] for row in after] == ["10.1234567891", "10.1234567891", "20.0000000000"]
    assert {row["qfq_anchor_date"] for row in after} == {"20240104"}
    assert [dict(row) for row in after[:2]] == [
        {**row, "qfq_anchor_date": "20240104"} for row in before
    ]
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM stock_qfq_event")
        assert cur.fetchone()[0] == 1
    conn.close()


def test_candidate_mismatch_refreshes_stock_and_unifies_anchor(pg_test, monkeypatch):
    from qstock_cli import tools_daily
    from qstock_cli.tools_daily import append_daily_qfq

    refresh_calls = {}
    original_refresh = tools_daily.run_qfq_refresh

    def refresh_spy(**kwargs):
        refresh_calls.update(kwargs)
        return original_refresh(**kwargs)

    monkeypatch.setattr(tools_daily, "run_qfq_refresh", refresh_spy)

    _init(pg_test)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("UPDATE stock_daily_qfq SET created_at='2024-01-05 12:00+00'")
    conn.commit()
    conn.close()
    _insert_raw(pg_test)
    payload = _reconcile_payload()
    payload["raw_rows"][0][5] = "20.2469135882"
    payload["raw_rows"][1][5] = "20.2469135882"
    payload["rows"] = map_qfq_rows(list(FIELDS), payload["raw_rows"])
    adapter = FakeQfqEventAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240104"}],
        factor_history=[
            {"stock_code": "600519", "ex_date": "20200101", "foreAdjustFactor": Decimal("0.5")},
            {"stock_code": "600519", "ex_date": "20240104", "foreAdjustFactor": Decimal("1")},
        ],
        qfq_payload=payload,
    )

    result = append_daily_qfq("600519", "20240104", adapters=[adapter])

    assert result["status"] == "ok", result
    assert result["recovery"]["status"] == "refreshed"
    assert refresh_calls["max_runtime_seconds"] == 7200
    rows = query_daily_qfq("600519", start="20240101", end="20240131")["rows"]
    assert [row["close"] for row in rows] == [
        "20.2469135882", "20.2469135882", "20.0000000000",
    ]
    assert {row["qfq_anchor_date"] for row in rows} == {"20240104"}
    assert [row["value_origin"] for row in rows] == [
        "upstream_qfq", "upstream_qfq", "raw_identity",
    ]
    assert query_daily_qfq("600519", days=1)["adjustment_pending"] is False
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM stock_qfq_event")
        assert cur.fetchone()[0] == 1
    conn.close()


def test_candidate_mismatch_recovery_authorized_on_production_without_switch(
    pg_test, monkeypatch
):
    """#432：生产库上的日常增量自愈不要求外部生产开关，并在 manifest/preflight 留审计。"""
    from qstock_cli import qfq_backfill
    from qstock_cli.tools_daily import append_daily_qfq

    monkeypatch.delenv("QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION", raising=False)
    monkeypatch.setattr(qfq_backfill, "database_name", lambda conn: "qstock_prod")
    _init(pg_test)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("UPDATE stock_daily_qfq SET created_at='2024-01-05 12:00+00'")
    conn.commit()
    conn.close()
    _insert_raw(pg_test)
    payload = _reconcile_payload()
    payload["raw_rows"][0][5] = "20.2469135882"
    payload["raw_rows"][1][5] = "20.2469135882"
    payload["rows"] = map_qfq_rows(list(FIELDS), payload["raw_rows"])
    adapter = FakeQfqEventAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240104"}],
        factor_history=[
            {"stock_code": "600519", "ex_date": "20200101", "foreAdjustFactor": Decimal("0.5")},
            {"stock_code": "600519", "ex_date": "20240104", "foreAdjustFactor": Decimal("1")},
        ],
        qfq_payload=payload,
    )

    result = append_daily_qfq("600519", "20240104", adapters=[adapter])

    assert result["status"] == "ok", result
    assert result["recovery"]["status"] == "refreshed"
    assert result["recovery"]["production_authorization"] == "daily_increment_recovery"
    report = Path(result["recovery"]["report_dir"])
    manifest = json.loads((report / "manifest.json").read_text())
    assert manifest["production_authorization"] == "daily_increment_recovery"
    assert manifest["production_enabled"] is False
    preflight = json.loads((report / "preflight.json").read_text())
    checks = {item["check"]: item for item in preflight["checks"]}
    assert checks["database_authorized"]["ok"] is True
    assert checks["production_write_enabled"]["ok"] is True
    assert "daily_increment_recovery" in checks["production_write_enabled"]["detail"]
    rows = query_daily_qfq("600519", start="20240101", end="20240131")["rows"]
    assert [row["close"] for row in rows] == [
        "20.2469135882", "20.2469135882", "20.0000000000",
    ]
    assert {row["qfq_anchor_date"] for row in rows} == {"20240104"}
    assert query_daily_qfq("600519", days=1)["adjustment_pending"] is False
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM stock_qfq_event")
        assert cur.fetchone()[0] == 1
    conn.close()


def test_candidate_refresh_failure_preserves_pending(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("UPDATE stock_daily_qfq SET created_at='2024-01-05 12:00+00'")
    conn.commit()
    conn.close()
    _insert_raw(pg_test)
    payload = _reconcile_payload()
    payload["raw_rows"][0][5] = "20.2469135882"
    payload["raw_rows"][1][5] = "20.2469135882"
    payload["rows"] = map_qfq_rows(list(FIELDS), payload["raw_rows"])

    class InvalidRefreshAdapter(FakeQfqEventAdapter):
        def fetch_qfq_daily_result(self, stock_code, start, end):
            if start == "20120101":
                raise FetchError("注入单票刷新失败")
            return super().fetch_qfq_daily_result(stock_code, start, end)

    adapter = InvalidRefreshAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240104"}],
        factor_history=[
            {"stock_code": "600519", "ex_date": "20200101", "foreAdjustFactor": Decimal("0.5")},
            {"stock_code": "600519", "ex_date": "20240104", "foreAdjustFactor": Decimal("1")},
        ],
        qfq_payload=payload,
    )

    result = append_daily_qfq("600519", "20240104", adapters=[adapter])

    assert result["status"] == "error", result
    assert result["recovery"]["status"] == "failed"
    qfq = query_daily_qfq("600519", start="20240101", end="20240131")
    assert qfq["adjustment_pending"] is True
    assert qfq["pending_event_dates"] == ["20240104"]
    assert qfq["rows"][-1]["adjustment_status"] == "reanchor_pending"
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM stock_qfq_event")
        assert cur.fetchone()[0] == 0
    conn.close()


def test_applied_event_runs_reconciliation_without_changing_append_contract(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    adapter = FakeQfqEventAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240104"}],
        factor_history=[
            {"stock_code": "600519", "ex_date": "20200101", "foreAdjustFactor": Decimal("0.5")},
            {"stock_code": "600519", "ex_date": "20240104", "foreAdjustFactor": Decimal("0.25")},
        ],
        qfq_payload=_reconcile_payload(),
    )

    result = append_daily_qfq("600519", "20240104", adapters=[adapter])

    assert result["status"] == "ok"
    assert result["event_applied"] is True
    assert result["reconciliation"]["status"] == "passed"
    artifact = Path(result["reconciliation"]["artifact"])
    assert json.loads(artifact.read_text())["status"] == "passed"
    assert adapter.qfq_calls == [("600519", "20240102", "20240104")]


def test_single_event_reanchors_only_prior_prices_and_saves_forward_factor(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    before = query_daily_qfq("600519", start="20240101", end="20240103")["rows"]
    adapter = FakeQfqEventAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240104"}],
        factor_history=[
            {
                "stock_code": "600519",
                "ex_date": "20200101",
                "foreAdjustFactor": Decimal("0.5"),
                "backAdjustFactor": "not-used",
            },
            {
                "stock_code": "600519",
                "ex_date": "20240104",
                "foreAdjustFactor": Decimal("0.25"),
                "backAdjustFactor": "also-not-used",
                "adjustFactor": "not-used-either",
            },
        ],
    )

    result = append_daily_qfq("600519", "20240104", adapters=[adapter])

    assert result["status"] == "ok"
    assert result["event_applied"] is True
    assert result["event_factor"] == "2"
    assert adapter.factor_calls == [("600519", "19900101", "20240104")]
    rows = query_daily_qfq("600519", start="20240101", end="20240131")["rows"]
    for actual, original in zip(rows[:2], before, strict=True):
        assert actual["open"] == "20.2469135782"
        assert actual["high"] == "22.2469135782"
        assert actual["low"] == "18.2469135782"
        assert actual["close"] == "20.2469135782"
        assert actual["preclose"] == "19.7530864218"
        assert actual["value_origin"] == "local_reanchor"
        assert actual["qfq_anchor_date"] == "20240104"
        assert actual["adjustment_status"] is None
        for field in (
            "volume", "amount", "adjustflag", "turnover_rate", "tradestatus",
            "change_percent", "isST", "source",
        ):
            assert actual[field] == original[field]
    assert rows[2]["close"] == "20.0000000000"
    assert rows[2]["value_origin"] == "raw_identity"
    assert rows[2]["qfq_anchor_date"] == "20240104"
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stock_code, ex_date, fore_latest, event_factor, source"
            " FROM stock_qfq_event ORDER BY ex_date"
        )
        assert cur.fetchall() == [
            ("600519", "20240104", Decimal("0.25"), Decimal("2"), "baostock")
        ]
    conn.close()


def test_new_stock_first_event_is_applied_at_most_once(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    adapter = FakeQfqEventAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240104"}],
        factor_history=[{
            "stock_code": "600519",
            "ex_date": "20240104",
            "foreAdjustFactor": Decimal("0.5"),
            "backAdjustFactor": "999999",
        }],
    )

    first = append_daily_qfq("600519", "20240104", adapters=[adapter])
    after_first = query_daily_qfq("600519", start="20240101", end="20240131")
    second = append_daily_qfq("600519", "20240104", adapters=[adapter])
    after_second = query_daily_qfq("600519", start="20240101", end="20240131")

    assert first["status"] == second["status"] == "ok"
    assert first["event_applied"] is True
    assert second["event_applied"] is False
    assert first["event_factor"] == second["event_factor"] == "2"
    assert [row["close"] for row in after_first["rows"]] == [
        "20.2469135782", "20.2469135782", "20.0000000000"
    ]
    assert after_second == after_first
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM stock_qfq_event")
        assert cur.fetchone()[0] == 1
    conn.close()


def test_back_only_anomaly_does_not_change_prices_or_pending(pg_test):
    from qstock_cli.tools_daily import append_daily_qfq

    _init(pg_test)
    _insert_raw(pg_test)
    before = query_daily_qfq("600519", start="20240101", end="20240131")
    adapter = FakeQfqEventAdapter(
        daily_events=[{"stock_code": "600519", "ex_date": "20240104"}],
        factor_history=[
            {
                "stock_code": "600519", "ex_date": "20200101",
                "foreAdjustFactor": Decimal("0.781647"),
                "backAdjustFactor": Decimal("119.960317"),
                "adjustFactor": Decimal("123.456"),
            },
            {
                "stock_code": "600519", "ex_date": "20240104",
                "foreAdjustFactor": Decimal("0.781647"),
                "backAdjustFactor": Decimal("99.787353"),
                "adjustFactor": "not-a-number",
            },
        ],
    )

    result = append_daily_qfq("600519", "20240104", adapters=[adapter])
    after = query_daily_qfq("600519", start="20240101", end="20240131")

    assert result["status"] == "ok"
    assert result["event_applied"] is True
    assert result["event_factor"] == "1"
    assert result["reanchored_rows"] == 0
    expected = [{**row, "qfq_anchor_date": "20240104"} for row in before["rows"]]
    assert after["rows"][:2] == expected
    assert after["rows"][2]["value_origin"] == "raw_identity"
    assert after["adjustment_pending"] is False
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT fore_latest, event_factor FROM stock_qfq_event")
        assert cur.fetchone() == (Decimal("0.781647"), Decimal("1"))
    conn.close()


def test_baostock_qfq_event_adapter_ignores_back_and_adjust_factor(monkeypatch):
    from qstock_cli.adapters.baostock_adapter import BaostockAdapter

    adapter = BaostockAdapter()
    calls = []
    intervals = []
    fields = [
        "code", "dividOperateDate", "foreAdjustFactor", "backAdjustFactor",
        "adjustFacto",
    ]

    def call_api(method, *args, **kwargs):
        calls.append((method, *args))
        intervals.append(kwargs.get("min_interval_s"))
        if method == "fetch_daily_adjust_factor":
            rows = [["sh.600519", "2024-01-04", "1", "not-a-number", "bad"]]
        else:
            assert method == "fetch_qfq_factor_history"
            rows = [["sh.600519", "2024-01-04", "0.781647", "bad", "bad"]]
        return SimpleNamespace(fields=fields, rows=rows, pages=1)

    monkeypatch.setattr(adapter, "_call_api", call_api)

    assert adapter.fetch_qfq_daily_events("20240104") == [
        {"stock_code": "600519", "ex_date": "20240104"}
    ]
    assert adapter.fetch_qfq_factor_history("600519", "19900101", "20240104") == [
        {
            "stock_code": "600519",
            "ex_date": "20240104",
            "foreAdjustFactor": Decimal("0.781647"),
        }
    ]
    assert calls == [
        ("fetch_daily_adjust_factor", "20240104"),
        ("fetch_qfq_factor_history", "sh.600519", "19900101", "20240104"),
    ]
    assert intervals == [None, None]
