"""`global-close` 核心 / CLI / upsert 防降级 / 失败语义 / 节流熔断测试（issue #436）。"""

import json
from datetime import datetime, timezone

import psycopg2
import pytest

from qstock_cli import scheduler
from qstock_cli.adapters import sina_overseas_adapter
from qstock_cli.adapters.sina_overseas_adapter import SinaOverseasAdapter
from qstock_cli.repository import upsert_overseas_daily_rows
from qstock_cli.tools_overseas import (
    COST_DISCLOSURE,
    MAX_CONSECUTIVE_CONNECTION_FAILURES,
    fetch_overseas_daily,
)
from qstock_core.domain.errors import FetchError
from qstock_core.domain.overseas import OVERSEAS_ASSET_TYPES, OVERSEAS_CODES

NOW = datetime(2026, 12, 23, 22, 0, tzinfo=timezone.utc)  # 美东 12-23 17:00，已收盘
QUOTE_TIME = datetime(2026, 12, 23, 21, 0, tzinfo=timezone.utc)
DAY = "20261223"


def _quote_row(code: str, *, day: str = DAY, close: float = 140.8100) -> dict:
    return {
        "instrument_code": code,
        "asset_type": OVERSEAS_ASSET_TYPES[code],
        "trade_date": day,
        "open": 141.1234,
        "high": 143.4321,
        "low": 139.5678,
        "close": close,
        "pre_close": 138.4200,
        "change_percent": 1.73,
        "volume": 38545526,
        "amount": None,
        "quote_time": QUOTE_TIME,
        "source": "sina",
        "fetch_method": "quote",
    }


def _daily_row(
    code: str,
    *,
    day: str = DAY,
    open: float = 141.10,
    high: float = 143.10,
    low: float = 139.40,
    close: float = 140.81,
    volume: int = 5000,
    amount: float = 123.45,
) -> dict:
    return {
        "instrument_code": code,
        "asset_type": OVERSEAS_ASSET_TYPES[code],
        "trade_date": day,
        "open": open,
        "high": high,
        "low": low,
        "close": close,
        "pre_close": None,
        "change_percent": None,
        "volume": volume,
        "amount": amount,
        "quote_time": None,
        "source": "sina",
        "fetch_method": "daily_k",
    }


class FakeOverseasAdapter:
    name = "sina"

    def __init__(
        self,
        *,
        quote_rows=None,
        quote_errors=None,
        quote_exc=None,
        daily_by_code=None,
        daily_exc=None,
        daily_default=None,
    ):
        self.quote_rows = quote_rows
        self.quote_errors = dict(quote_errors or {})
        self.quote_exc = quote_exc
        self.daily_by_code = dict(daily_by_code or {})
        self.daily_exc = dict(daily_exc or {})
        self.daily_default = daily_default
        self.calls: list[tuple[str, object]] = []

    def fetch_overseas_quotes(self, codes):
        self.calls.append(("quote", list(codes)))
        if self.quote_exc is not None:
            raise self.quote_exc
        if self.quote_rows is not None:
            rows = self.quote_rows
        else:
            rows = [_quote_row(code) for code in codes]
        return {"rows": rows, "errors": dict(self.quote_errors)}

    def fetch_overseas_daily_k(self, code):
        self.calls.append(("daily_k", code))
        if code in self.daily_exc:
            raise self.daily_exc[code]
        if code in self.daily_by_code:
            return self.daily_by_code[code]
        if self.daily_default is not None:
            return self.daily_default(code)
        return {"rows": [_daily_row(code)], "invalid_rows": 0}

    def daily_calls(self) -> list[str]:
        return [c for kind, c in self.calls if kind == "daily_k"]


def _db_rows(pg_test, order: str = "instrument_code, trade_date") -> list[dict]:
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(f"SELECT * FROM overseas_daily ORDER BY {order}")
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    conn.close()
    return rows


def _ledger(pg_test) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, section, status, source, rows, error_kind, detail"
            " FROM collection_log WHERE section = 'overseas_daily' ORDER BY id"
        )
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    conn.close()
    return rows


class TestQuoteMode:
    def test_default_quote_path_writes_23_rows_and_ledger(self, pg_test):
        fake = FakeOverseasAdapter()
        result = fetch_overseas_daily(adapter=fake, now=NOW)

        assert result["status"] == "ok"
        assert result["mode"] == "quote"
        assert result["trade_date"] == DAY
        assert result["source"] == "sina"
        assert result["rows"] == 23
        assert result["requests"] == 24  # 1 批量报价 + 23 日 K 交叉核对
        assert result["failures"] == []
        assert result["disclosure"] == COST_DISCLOSURE
        assert "partial_error" not in result
        # 串行：先 1 次批量报价（全白名单），再逐标的日 K
        assert fake.calls[0] == ("quote", list(OVERSEAS_CODES))
        assert fake.daily_calls() == list(OVERSEAS_CODES)
        assert len(fake.calls) == 24

        rows = {r["instrument_code"]: r for r in _db_rows(pg_test)}
        assert set(rows) == set(OVERSEAS_CODES)
        nvda = rows["NVDA"]
        assert nvda["asset_type"] == "stock"
        assert nvda["trade_date"] == DAY
        assert float(nvda["open"]) == pytest.approx(141.1234)
        assert float(nvda["close"]) == pytest.approx(140.81)
        assert float(nvda["pre_close"]) == pytest.approx(138.42)
        assert float(nvda["change_percent"]) == pytest.approx(1.73)
        assert nvda["volume"] == 38545526
        assert nvda["amount"] is None  # 报价无额字段
        assert nvda["quote_time"] == QUOTE_TIME
        assert nvda["source"] == "sina"
        assert nvda["fetch_method"] == "quote"
        assert nvda["fetched_at"] is not None
        # 指数行 volume/amount 恒 NULL（即便 fake 给了值）
        sox = rows["SOX"]
        assert sox["asset_type"] == "index"
        assert sox["volume"] is None
        assert sox["amount"] is None
        assert rows["IWM"]["asset_type"] == "etf"
        assert rows["IWM"]["volume"] == 38545526

        logs = _ledger(pg_test)
        assert len(logs) == 1
        log = logs[0]
        assert log["trade_date"] == DAY
        assert log["status"] == "ok"
        assert log["source"] == "sina"
        assert log["rows"] == 23
        assert log["error_kind"] is None
        assert "mode=quote" in log["detail"]
        assert "requests=24" in log["detail"]

    def test_cross_check_date_mismatch_rejects_only_that_instrument(self, pg_test):
        fake = FakeOverseasAdapter(
            quote_rows=[_quote_row(c) for c in ("SOX", "NVDA", "IWM")],
            daily_by_code={
                "NVDA": {"rows": [_daily_row("NVDA", day="20261222")], "invalid_rows": 0},
            },
        )
        result = fetch_overseas_daily(codes=["SOX", "NVDA", "IWM"], adapter=fake, now=NOW)
        assert result["status"] == "ok"
        assert result["rows"] == 2
        assert "NVDA" in result["partial_error"]
        assert "date_mismatch" in result["partial_error"]
        assert result["failures"][0]["code"] == "NVDA"
        assert result["failures"][0]["error_kind"] == "date_mismatch"
        rows = {r["instrument_code"] for r in _db_rows(pg_test)}
        assert rows == {"SOX", "IWM"}
        logs = _ledger(pg_test)
        assert logs[0]["status"] == "ok"
        assert logs[0]["rows"] == 2
        assert "partial_error" in logs[0]["detail"]
        assert "NVDA" in logs[0]["detail"]

    def test_all_date_mismatch_zero_write_and_error_kind(self, pg_test):
        fake = FakeOverseasAdapter(
            daily_default=lambda code: {
                "rows": [_daily_row(code, day="20261222")], "invalid_rows": 0,
            }
        )
        result = fetch_overseas_daily(codes=["SOX", "NVDA"], adapter=fake, now=NOW)
        assert result["status"] == "error"
        assert result["error_kind"] == "date_mismatch"
        assert result["rows"] == 0
        assert _db_rows(pg_test) == []
        logs = _ledger(pg_test)
        assert logs[0]["status"] == "error"
        assert logs[0]["error_kind"] == "date_mismatch"
        assert logs[0]["trade_date"] == DAY

    def test_unclosed_quote_time_rejected_without_daily_k_requests(self, pg_test):
        fake = FakeOverseasAdapter()
        early_now = datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc)
        result = fetch_overseas_daily(codes=["NVDA", "SOX"], adapter=fake, now=early_now)
        assert result["status"] == "error"
        assert result["error_kind"] == "date_mismatch"
        assert result["rows"] == 0
        assert result["requests"] == 1  # 仅报价 1 次，未进入日 K
        assert fake.daily_calls() == []
        assert _db_rows(pg_test) == []

    def test_quote_batch_connection_failure_returns_structured_error(self, pg_test):
        fake = FakeOverseasAdapter(
            quote_exc=FetchError("connect reset", kind="connection")
        )
        result = fetch_overseas_daily(codes=["NVDA"], adapter=fake, now=NOW)
        assert result["status"] == "error"
        assert result["error_kind"] == "upstream_unreachable"
        assert result["requests"] == 1
        assert fake.daily_calls() == []
        assert "retry_advice" in result
        assert _db_rows(pg_test) == []
        logs = _ledger(pg_test)
        assert logs[0]["status"] == "error"
        assert logs[0]["error_kind"] == "upstream_unreachable"


class TestHistoricalDailyKMode:
    def test_start_end_filters_range_and_nulls_official_fields(self, pg_test):
        fake = FakeOverseasAdapter(
            daily_by_code={
                "NVDA": {
                    "rows": [
                        _daily_row("NVDA", day=d, close=c, amount=1000.0)
                        for d, c in (
                            ("20261221", 139.0), ("20261222", 140.0),
                            ("20261223", 141.0), ("20261224", 142.0),
                        )
                    ],
                    "invalid_rows": 0,
                },
                "SOX": {
                    "rows": [
                        _daily_row("SOX", day=str(d), close=9800.0,
                                   volume=999, amount=888.0)
                        for d in (20261222, 20261223, 20261224)
                    ],
                    "invalid_rows": 0,
                },
            }
        )
        result = fetch_overseas_daily(
            codes=["NVDA", "SOX"], start="20261223", end="20261224",
            adapter=fake, now=NOW,
        )
        assert result["status"] == "ok"
        assert result["mode"] == "daily_k"
        assert result["rows"] == 4
        assert result["requests"] == 2
        assert not any(kind == "quote" for kind, _ in fake.calls)
        assert fake.daily_calls() == ["NVDA", "SOX"]

        rows = _db_rows(pg_test)
        assert {(r["instrument_code"], r["trade_date"]) for r in rows} == {
            ("NVDA", "20261223"), ("NVDA", "20261224"),
            ("SOX", "20261223"), ("SOX", "20261224"),
        }
        for row in rows:
            assert row["fetch_method"] == "daily_k"
            assert row["pre_close"] is None
            assert row["change_percent"] is None
            assert row["quote_time"] is None
            assert row["source"] == "sina"
        by_code = {r["instrument_code"]: r for r in rows if r["trade_date"] == "20261223"}
        assert by_code["NVDA"]["volume"] == 5000
        assert float(by_code["NVDA"]["amount"]) == pytest.approx(1000.0)
        assert by_code["SOX"]["volume"] is None  # 指数行恒 NULL
        assert by_code["SOX"]["amount"] is None
        logs = _ledger(pg_test)
        assert logs[0]["status"] == "ok"
        assert logs[0]["trade_date"] == "20261224"  # 区间尾日
        assert logs[0]["rows"] == 4
        assert "mode=daily_k" in logs[0]["detail"]

    def test_single_date_alias_and_empty_no_data(self, pg_test):
        fake = FakeOverseasAdapter(
            daily_by_code={
                "NVDA": {"rows": [_daily_row("NVDA", day=DAY)], "invalid_rows": 0},
                "SOX": {"rows": [_daily_row("SOX", day=DAY)], "invalid_rows": 0},
            }
        )
        empty = fetch_overseas_daily(
            codes=["NVDA", "SOX"], trade_date="20261225",
            adapter=fake, now=NOW,
        )
        assert empty["status"] == "ok"
        assert empty["empty_kind"] == "no_data_for_date"
        assert empty["rows"] == 0
        assert empty["trade_date"] == "20261225"
        assert empty["no_data_codes"] == ["NVDA", "SOX"]
        assert _db_rows(pg_test) == []
        logs = _ledger(pg_test)
        assert logs[0]["status"] == "empty"
        assert logs[0]["error_kind"] == "no_data_for_date"
        assert logs[0]["trade_date"] == "20261225"

        ok = fetch_overseas_daily(
            codes=["NVDA"], trade_date=DAY, adapter=fake, now=NOW
        )
        assert ok["status"] == "ok"
        assert ok["rows"] == 1
        assert ok["trade_date"] == DAY
        assert _db_rows(pg_test)[0]["fetch_method"] == "daily_k"

    def test_historical_partial_failure_writes_successful_rows(self, pg_test):
        fake = FakeOverseasAdapter(
            daily_exc={"TSM": FetchError("bad payload")},
        )
        result = fetch_overseas_daily(
            codes=["NVDA", "TSM", "AAPL"], trade_date=DAY,
            adapter=fake, now=NOW,
        )
        assert result["status"] == "ok"
        assert result["rows"] == 2
        assert "TSM" in result["partial_error"]
        assert result["failures"][0]["error_kind"] == "fetch_failed"
        assert {r["instrument_code"] for r in _db_rows(pg_test)} == {"NVDA", "AAPL"}
        logs = _ledger(pg_test)
        assert logs[0]["status"] == "ok"
        assert "partial_error" in logs[0]["detail"]

    def test_all_invalid_rows_is_error_not_fake_row(self, pg_test):
        fake = FakeOverseasAdapter(
            daily_default=lambda code: {
                "rows": [],
                "invalid_rows": 3,
            }
        )
        result = fetch_overseas_daily(
            codes=["NVDA", "TSM"], trade_date=DAY, adapter=fake, now=NOW
        )
        assert result["status"] == "error"
        assert result["invalid_rows"] == 6
        assert result["rows"] == 0
        assert _db_rows(pg_test) == []
        logs = _ledger(pg_test)
        assert logs[0]["status"] == "error"
        assert logs[0]["error_kind"] == "fetch_failed"


class TestUpsertProtection:
    def test_quote_row_cannot_be_downgraded_by_daily_k_rerun(self, pg_test):
        # 先落 quote 行
        quote_fake = FakeOverseasAdapter(
            quote_rows=[_quote_row("NVDA")],
            daily_by_code={"NVDA": {"rows": [_daily_row("NVDA")], "invalid_rows": 0}},
        )
        first = fetch_overseas_daily(codes=["NVDA"], adapter=quote_fake, now=NOW)
        assert first["rows"] == 1
        before = _db_rows(pg_test)[0]
        assert before["fetch_method"] == "quote"
        assert float(before["open"]) == pytest.approx(141.1234)
        assert float(before["pre_close"]) == pytest.approx(138.42)

        # 再跑历史日 K（假跌/低精度）不得覆盖 Quote 行
        daily_fake = FakeOverseasAdapter(
            daily_by_code={
                "NVDA": {
                    "rows": [_daily_row("NVDA", open=1.0, high=2.0, low=0.5, close=1.5)],
                    "invalid_rows": 0,
                }
            }
        )
        second = fetch_overseas_daily(
            codes=["NVDA"], trade_date=DAY, adapter=daily_fake, now=NOW
        )
        assert second["status"] == "ok"
        assert second["rows"] == 0
        assert second["protected_rows"] == 1
        assert "protected_quote_rows=1" in _ledger(pg_test)[-1]["detail"]
        after = _db_rows(pg_test)[0]
        assert after["fetch_method"] == "quote"
        assert float(after["open"]) == pytest.approx(141.1234)
        assert float(after["pre_close"]) == pytest.approx(138.42)
        assert float(after["change_percent"]) == pytest.approx(1.73)
        assert after["quote_time"] == before["quote_time"]
        assert after["fetched_at"] == before["fetched_at"]

    def test_daily_k_row_upgrades_to_quote_with_official_fields(self, pg_test):
        daily_fake = FakeOverseasAdapter(
            daily_by_code={"NVDA": {"rows": [_daily_row("NVDA")], "invalid_rows": 0}}
        )
        fetch_overseas_daily(
            codes=["NVDA"], trade_date=DAY, adapter=daily_fake, now=NOW
        )
        seed = _db_rows(pg_test)[0]
        assert seed["fetch_method"] == "daily_k"
        assert seed["pre_close"] is None and seed["quote_time"] is None

        quote_fake = FakeOverseasAdapter(
            quote_rows=[_quote_row("NVDA")],
            daily_by_code={"NVDA": {"rows": [_daily_row("NVDA")], "invalid_rows": 0}},
        )
        result = fetch_overseas_daily(codes=["NVDA"], adapter=quote_fake, now=NOW)
        assert result["rows"] == 1
        upgraded = _db_rows(pg_test)[0]
        assert upgraded["fetch_method"] == "quote"
        assert float(upgraded["open"]) == pytest.approx(141.1234)
        assert float(upgraded["pre_close"]) == pytest.approx(138.42)
        assert float(upgraded["change_percent"]) == pytest.approx(1.73)
        assert upgraded["quote_time"] == QUOTE_TIME

    def test_repository_rejects_daily_k_with_official_fields(self, pg_test):
        conn = psycopg2.connect(pg_test)
        try:
            bad = _daily_row("NVDA")
            bad["pre_close"] = 138.42
            with pytest.raises(ValueError):
                upsert_overseas_daily_rows(conn, [bad])
            bad_unknown = dict(_daily_row("NVDA"))
            bad_unknown["instrument_code"] = "NDX"
            with pytest.raises(ValueError):
                upsert_overseas_daily_rows(conn, [bad_unknown])
        finally:
            conn.close()
        assert _db_rows(pg_test) == []


class TestBreakerAndFailureSemantics:
    def test_breaker_stops_round_after_3_connection_failures_preserving_rows(
        self, pg_test
    ):
        codes = ["NVDA", "TSM", "AAPL", "MSFT", "AMD", "MU"]
        fake = FakeOverseasAdapter(
            quote_rows=[_quote_row(c) for c in codes],
            daily_by_code={"NVDA": {"rows": [_daily_row("NVDA")], "invalid_rows": 0}},
            daily_exc={
                "TSM": FetchError("conn reset", kind="connection"),
                "AAPL": FetchError("conn reset", kind="connection"),
                "MSFT": FetchError("conn reset", kind="connection"),
                "AMD": FetchError("conn reset", kind="connection"),
                "MU": FetchError("conn reset", kind="connection"),
            },
        )
        result = fetch_overseas_daily(codes=codes, adapter=fake, now=NOW)
        assert MAX_CONSECUTIVE_CONNECTION_FAILURES == 3
        assert result["status"] == "ok"
        assert result["rows"] == 1  # 保留已成功行
        assert result["failures"] and len(result["failures"]) == 3
        # 第 3 个连续连接失败（MSFT）后停轮，AMD/MU 不再发请求
        assert fake.daily_calls() == ["NVDA", "TSM", "AAPL", "MSFT"]
        assert result["skipped_codes"] == ["AMD", "MU"]
        assert result["requests"] == 1 + 4
        assert "aborted" in result
        assert "连续 3 个连接级失败" in result["aborted"]
        assert {r["instrument_code"] for r in _db_rows(pg_test)} == {"NVDA"}
        log = _ledger(pg_test)[0]
        assert log["status"] == "ok"
        assert log["rows"] == 1
        assert "aborted" in log["detail"]

    def test_all_connection_failures_error_upstream_unreachable(self, pg_test):
        codes = ["NVDA", "TSM", "AAPL", "MSFT", "AMD"]
        fake = FakeOverseasAdapter(
            quote_rows=[_quote_row(c) for c in codes],
            daily_exc={
                c: FetchError("conn reset", kind="connection") for c in codes
            },
        )
        result = fetch_overseas_daily(codes=codes, adapter=fake, now=NOW)
        assert result["status"] == "error"
        assert result["error_kind"] == "upstream_unreachable"
        assert result["rows"] == 0
        assert "retry_advice" in result
        assert fake.daily_calls() == ["NVDA", "TSM", "AAPL"]
        assert result["skipped_codes"] == ["MSFT", "AMD"]
        assert _db_rows(pg_test) == []
        log = _ledger(pg_test)[0]
        assert log["status"] == "error"
        assert log["error_kind"] == "upstream_unreachable"

    def test_non_connection_failures_do_not_trip_breaker(self, pg_test):
        codes = ["TSM", "AAPL", "MSFT", "NVDA"]
        fake = FakeOverseasAdapter(
            quote_rows=[_quote_row(c) for c in codes],
            daily_by_code={"NVDA": {"rows": [_daily_row("NVDA")], "invalid_rows": 0}},
            daily_exc={
                c: FetchError("HTTP 500") for c in ("TSM", "AAPL", "MSFT")
            },
        )
        result = fetch_overseas_daily(codes=codes, adapter=fake, now=NOW)
        assert result["status"] == "ok"
        assert result["rows"] == 1
        assert len(result["failures"]) == 3
        assert "aborted" not in result
        assert result["skipped_codes"] == []
        assert fake.daily_calls() == codes  # 三个非连接失败后仍继续到 NVDA
        assert {r["instrument_code"] for r in _db_rows(pg_test)} == {"NVDA"}

    def test_retry_not_attempted_for_validation_and_param_errors(self, pg_test):
        fake = FakeOverseasAdapter()
        cases = [
            {"codes": ["NDX"]},
            {"codes": []},
            {"codes": ["nvda", "NDX"]},
            {"trade_date": "20261301"},
            {"trade_date": DAY, "start": DAY, "end": DAY},
            {"start": DAY},
            {"end": DAY},
            {"start": "20261224", "end": "20261223"},
        ]
        for kwargs in cases:
            result = fetch_overseas_daily(adapter=fake, now=NOW, **kwargs)
            assert result["status"] == "error", kwargs
            assert result["error_kind"] == "invalid_args", kwargs
            assert result["rows"] == 0
        assert fake.calls == []
        assert _db_rows(pg_test) == []
        assert _ledger(pg_test) == []


class TestCli:
    def test_cli_quote_and_historical_modes_and_invalid_args(self, pg_test, capsys):
        fake = FakeOverseasAdapter()
        rc = scheduler.main(
            ["global-close", "--codes", "SOX,NVDA"], overseas_adapter=fake
        )
        payload = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert payload["job"] == "global-close"
        assert payload["status"] == "ok"
        assert payload["mode"] == "quote"
        assert payload["rows"] == 2
        assert {r["instrument_code"] for r in _db_rows(pg_test)} == {"SOX", "NVDA"}
        assert fake.calls[0] == ("quote", ["SOX", "NVDA"])
        fake2 = FakeOverseasAdapter(
            daily_by_code={
                "NVDA": {"rows": [_daily_row("NVDA", day="20261222")], "invalid_rows": 0}
            }
        )
        rc2 = scheduler.main(
            ["global-close", "--date", "20261222", "--codes", "NVDA"],
            overseas_adapter=fake2,
        )
        payload2 = json.loads(capsys.readouterr().out)
        assert rc2 == 0
        assert payload2["mode"] == "daily_k"
        assert payload2["trade_date"] == "20261222"
        assert payload2["rows"] == 1

        fake3 = FakeOverseasAdapter()
        rc3 = scheduler.main(
            ["global-close", "--codes", "NDX"], overseas_adapter=fake3
        )
        payload3 = json.loads(capsys.readouterr().out)
        assert rc3 == 1
        assert payload3["status"] == "error"
        assert payload3["error_kind"] == "invalid_args"
        assert fake3.calls == []

        rc4 = scheduler.main(
            ["global-close", "--start", DAY], overseas_adapter=fake3
        )
        payload4 = json.loads(capsys.readouterr().out)
        assert rc4 == 1
        assert payload4["error_kind"] == "invalid_args"
        assert fake3.calls == []

    def test_cli_real_adapter_serial_throttle_with_stubbed_http(
        self, pg_test, capsys, monkeypatch
    ):
        def _quote_line(symbol):
            fields = ["0"] * 30
            fields[0] = "标的"
            fields[1] = "140.8100"
            fields[2] = "1.73"
            fields[3] = "2026-12-24 05:55:00"
            fields[5] = "141.0000"
            fields[6] = "143.0000"
            fields[7] = "139.5000"
            fields[9] = "100"
            fields[10] = "38545526"
            fields[25] = "Dec 23 04:00PM EST"
            fields[26] = "138.4200"
            return f'var hq_str_{symbol}="{",".join(fields)}";'

        def _kline_text():
            return (
                'var _US=[{"d":"2026-12-23","o":"141.00","h":"143.00",'
                '"l":"139.50","c":"140.81","v":"1000","a":"140810.00"}]'
            )

        class _Resp:
            def __init__(self, body):
                self._body = body.encode("gbk")

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        urls = []

        def _urlopen(req, timeout=None):
            urls.append(req.full_url)
            if "hq.sinajs.cn" in req.full_url:
                return _Resp(
                    ";".join([_quote_line("gb_$hxc"), _quote_line("gb_nvda")])
                )
            return _Resp(_kline_text())

        monkeypatch.setattr(
            sina_overseas_adapter.urllib.request, "urlopen", _urlopen
        )
        sleeps: list[float] = []
        real_cls = SinaOverseasAdapter
        monkeypatch.setattr(
            sina_overseas_adapter,
            "SinaOverseasAdapter",
            lambda *a, **k: real_cls(sleep=sleeps.append, **k),
        )
        fake_clock_now = datetime(2026, 12, 23, 22, 0, tzinfo=timezone.utc)
        rc = scheduler.main(
            ["global-close", "--codes", "HXC,NVDA"],
            overseas_adapter=SinaOverseasAdapter(sleep=sleeps.append),
        )
        # 注：CLI 直接注入的 adapter 不走 monkeypatch；时钟缺省为当前系统时间，
        # 但报价 f25（2026-12-23 21:00Z）不晚于当前，仍可通过「已收盘」门。
        payload = json.loads(capsys.readouterr().out)
        assert rc == 0, payload
        assert payload["mode"] == "quote"
        assert payload["rows"] == 2
        assert payload["requests"] == 3  # 1 报价 + 2 日 K
        assert len(urls) == 3
        assert "gb_$hxc" in urls[0] and "gb_hxc" not in urls[0]
        # 相邻 3 次请求之间 2 个 1 秒间隔（串行节流）
        assert sleeps == [1.0, 1.0]
        rows = {r["instrument_code"]: r for r in _db_rows(pg_test)}
        assert set(rows) == {"HXC", "NVDA"}
        assert rows["HXC"]["asset_type"] == "index"
        assert rows["HXC"]["volume"] is None and rows["HXC"]["amount"] is None
        assert rows["NVDA"]["fetch_method"] == "quote"
        assert rows["NVDA"]["quote_time"] == QUOTE_TIME
