from decimal import Decimal
from types import SimpleNamespace

import psycopg2

from qstock_mcp.db import ensure_schema
from qstock_mcp.tools_daily import initialize_daily_qfq, query_daily_qfq, query_daily_raw


class FakeQfqAdapter:
    name = "baostock"

    def __init__(self, rows):
        self.rows = rows

    def fetch_qfq_daily(self, stock_code, start, end):
        return self.rows


class FakeQfqEventAdapter:
    name = "baostock"

    def __init__(self, *, daily_events=None, factor_history=None):
        self.daily_events = daily_events or []
        self.factor_history = factor_history or []
        self.daily_calls = []
        self.factor_calls = []

    def fetch_qfq_daily_events(self, trade_date):
        self.daily_calls.append(trade_date)
        return self.daily_events

    def fetch_qfq_factor_history(self, stock_code, start, end):
        self.factor_calls.append((stock_code, start, end))
        return self.factor_history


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


def test_append_without_event_copies_raw_identity_without_factor_history(pg_test):
    from qstock_mcp.tools_daily import append_daily_qfq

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
    raw = query_daily_raw("600519", start="20240104", end="20240104")
    assert raw["count"] == 1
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
    assert latest["qfq_anchor_date"] is None
    assert latest["adjustment_status"] is None


def test_single_event_reanchors_only_prior_prices_and_saves_forward_factor(pg_test):
    from qstock_mcp.tools_daily import append_daily_qfq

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
    assert rows[2]["qfq_anchor_date"] is None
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
    from qstock_mcp.tools_daily import append_daily_qfq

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
    from qstock_mcp.tools_daily import append_daily_qfq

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
    assert after["rows"][:2] == before["rows"]
    assert after["rows"][2]["value_origin"] == "raw_identity"
    assert after["adjustment_pending"] is False
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT fore_latest, event_factor FROM stock_qfq_event")
        assert cur.fetchone() == (Decimal("0.781647"), Decimal("1"))
    conn.close()


def test_baostock_qfq_event_adapter_ignores_back_and_adjust_factor(monkeypatch):
    from qstock_mcp.adapters.baostock_adapter import BaostockAdapter

    adapter = BaostockAdapter()
    calls = []
    fields = [
        "code", "dividOperateDate", "foreAdjustFactor", "backAdjustFactor",
        "adjustFacto",
    ]

    def call_api(method, *args):
        calls.append((method, *args))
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
