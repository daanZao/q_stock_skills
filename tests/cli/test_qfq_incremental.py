import psycopg2

from qstock_core.domain.errors import FetchError
from qstock_cli.qfq_incremental import run_daily_qfq_increment
from qstock_cli.repository import replace_daily_qfq
from qstock_core.read_model.daily import query_daily_qfq


class _IncrementalAdapter:
    name = "baostock"

    def fetch_astock_daily(self, trade_date):
        return [{
            "stock_code": code,
            "trade_date": trade_date,
            "open": 20,
            "high": 21,
            "low": 19,
            "close": 20,
            "preclose": 10,
            "volume": 1000,
            "amount": 2000,
            "turnover_rate": 1,
            "tradestatus": 1,
            "change_percent": 100,
            "source": "baostock",
            "adj": "none",
        } for code in ("600519", "000603")]

    def fetch_qfq_daily_events(self, trade_date):
        return []

    def fetch_qfq_daily(self, stock_code, start, end):
        return [{
            "stock_code": stock_code,
            "trade_date": end,
            "open": 20,
            "high": 21,
            "low": 19,
            "close": 20,
            "preclose": 10,
            "volume": 1000,
            "amount": 2000,
            "adjustflag": 2,
            "turnover_rate": 1,
            "tradestatus": 1,
            "change_percent": 100,
            "isST": 0,
        }]


def test_daily_increment_appends_existing_and_initializes_new_listing(pg_test):
    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519",
        "trade_date": "20240103",
        "open": 10,
        "high": 11,
        "low": 9,
        "close": 10,
        "preclose": 9.5,
        "volume": 100,
        "amount": 1000,
        "adjustflag": 2,
        "turnover_rate": 1,
        "tradestatus": 1,
        "change_percent": 0.5,
        "isST": 0,
    }], "baostock")

    result = run_daily_qfq_increment(
        conn,
        _IncrementalAdapter(),
        start="20240104",
        end="20240104",
        codes=["600519", "000603"],
    )

    assert result["status"] == "ok", result
    assert result["appended"] == 1
    assert result["new_initialized"] == 1
    assert result["history_changed_stock_codes"] == ["000603"]
    existing = query_daily_qfq("600519", start="20240101", end="20240104")
    assert existing["count"] == 2
    assert [row["value_origin"] for row in existing["rows"]] == [
        "upstream_qfq", "raw_identity",
    ]
    initialized = query_daily_qfq("000603", start="20240101", end="20240104")
    assert initialized["count"] == 1
    assert initialized["rows"][0]["value_origin"] == "upstream_qfq"
    assert initialized["rows"][0]["close"] == "20.0000000000"
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stock_code, close, volume, amount, source"
            " FROM stock_daily_raw ORDER BY stock_code"
        )
        assert cur.fetchall() == [
            ("000603", 20, 1000, 2000, "baostock"),
            ("600519", 20, 1000, 2000, "baostock"),
        ]
        cur.execute("SELECT count(*) FROM stock_qfq_event")
        assert cur.fetchone()[0] == 0
    conn.close()


def test_daily_increment_event_failure_still_appends_raw_identity(pg_test):
    class EventFailureAdapter(_IncrementalAdapter):
        def fetch_qfq_daily_events(self, trade_date):
            raise FetchError("event unavailable", kind="connection")

        def fetch_astock_daily(self, trade_date):
            return super().fetch_astock_daily(trade_date)[:1]

    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519",
        "trade_date": "20240103",
        "open": 10,
        "high": 11,
        "low": 9,
        "close": 10,
        "preclose": 9.5,
        "volume": 100,
        "amount": 1000,
        "adjustflag": 2,
        "turnover_rate": 1,
        "tradestatus": 1,
        "change_percent": 0.5,
        "isST": 0,
    }], "baostock")

    result = run_daily_qfq_increment(
        conn,
        EventFailureAdapter(),
        start="20240104",
        end="20240104",
        codes=["600519"],
    )

    assert result["status"] == "partial_error"
    assert result["appended"] == 1
    qfq = query_daily_qfq("600519", start="20240101", end="20240104")
    assert qfq["count"] == 2
    assert qfq["rows"][-1]["value_origin"] == "raw_identity"
    assert qfq["pending_event_dates"] == ["20240104"]
    assert qfq["rows"][-1]["adjustment_status"] == "factor_unverified"
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, close, volume, amount, source"
            " FROM stock_daily_raw WHERE stock_code='600519'"
        )
        assert cur.fetchall() == [("20240104", 20, 1000, 2000, "baostock")]
        cur.execute("SELECT count(*) FROM stock_qfq_event")
        assert cur.fetchone()[0] == 0
    conn.close()


def test_daily_increment_retries_transient_raw_failure(pg_test):
    class TransientAdapter(_IncrementalAdapter):
        def __init__(self):
            self.raw_calls = []

        def fetch_astock_daily(self, trade_date):
            self.raw_calls.append(trade_date)
            if len(self.raw_calls) == 1:
                raise FetchError("temporary failure", kind="other")
            return super().fetch_astock_daily(trade_date)

    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519",
        "trade_date": "20240103",
        "open": 10,
        "high": 11,
        "low": 9,
        "close": 10,
        "preclose": 9.5,
        "volume": 100,
        "amount": 1000,
        "adjustflag": 2,
        "turnover_rate": 1,
        "tradestatus": 1,
        "change_percent": 0.5,
        "isST": 0,
    }], "baostock")
    adapter = TransientAdapter()

    result = run_daily_qfq_increment(
        conn,
        adapter,
        start="20240104",
        end="20240104",
        codes=["600519"],
    )

    assert result["status"] == "ok", result
    assert result["appended"] == 1
    assert adapter.raw_calls == ["20240104", "20240104"]
    conn.close()


def test_daily_increment_empty_raw_day_does_not_probe_every_stock(pg_test):
    class EmptyAdapter(_IncrementalAdapter):
        def __init__(self):
            self.probe_calls = []

        def fetch_astock_daily(self, trade_date):
            return []

        def fetch_daily(self, stock_code, start, end, adj="none"):
            self.probe_calls.append((stock_code, start, end))
            return []

    conn = psycopg2.connect(pg_test)
    replace_daily_qfq(conn, "600519", "20240101", "20240103", [{
        "stock_code": "600519",
        "trade_date": "20240103",
        "open": 10,
        "high": 11,
        "low": 9,
        "close": 10,
        "preclose": 9.5,
        "volume": 100,
        "amount": 1000,
        "adjustflag": 2,
        "turnover_rate": 1,
        "tradestatus": 1,
        "change_percent": 0.5,
        "isST": 0,
    }], "baostock")
    adapter = EmptyAdapter()

    result = run_daily_qfq_increment(
        conn,
        adapter,
        start="20240104",
        end="20240104",
        codes=["600519"],
    )

    assert result["status"] == "partial_error"
    assert result["days"][0]["failures"][0]["error_kind"] == "no_data_for_date"
    assert adapter.probe_calls == []
    conn.close()
