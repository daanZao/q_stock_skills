"""新浪海外收盘适配器测试（issue #436，Spec #431 T5，ADR 0038）。

全离线：HTTP 层 monkeypatch `urllib.request.urlopen`，等待注入 sleep 记录器，
不触网、不真睡、不读墙钟（f25 年份参照 f3 响应戳，不取系统时钟）。
fixture 形状按 2026-12-24 一手实测字段位（`f1/f2/f3/f5/f6/f7/f10/f25/f26`）
手写，非录制响应。
"""

import urllib.error
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from qstock_cli.adapters import sina_overseas_adapter
from qstock_cli.adapters.sina_overseas_adapter import (
    OVERSEAS_KLINE_SYMBOLS,
    OVERSEAS_QUOTE_SYMBOLS,
    SINA_OVERSEAS_MIN_INTERVAL_S,
    SinaOverseasAdapter,
    parse_quote_time,
    parse_sina_overseas_daily_k,
    parse_sina_overseas_quotes,
)
from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.domain.overseas import OVERSEAS_ASSET_TYPES, OVERSEAS_CODES

EXPECTED_WHITELIST = {
    "SOX": "index",
    "IXIC": "index",
    "SPX": "index",
    "HXC": "index",
    "IWM": "etf",
    "NVDA": "stock",
    "TSM": "stock",
    "ANT": "stock",
    "MU": "stock",
    "SPCX": "stock",
    "AAPL": "stock",
    "TSLA": "stock",
    "AMD": "stock",
    "AVGO": "stock",
    "AMZN": "stock",
    "META": "stock",
    "SNDK": "stock",
    "GOOGL": "stock",
    "MSFT": "stock",
    "WMT": "stock",
    "NFLX": "stock",
    "CRWV": "stock",
    "PLTR": "stock",
}

NY = ZoneInfo("America/New_York")


def _quote_line(
    symbol: str,
    *,
    close: str = "140.8100",
    change_percent: str = "1.73",
    open_: str = "141.0000",
    high: str = "143.0000",
    low: str = "139.5000",
    volume: str = "38545526",
    pre_close: str = "138.4200",
    f3: str = "2026-12-24 15:55:00",
    f25: str = "Dec 23 04:00PM EST",
) -> str:
    fields = ["0"] * 30
    fields[0] = "标的"
    fields[1] = close
    fields[2] = change_percent
    fields[3] = f3
    fields[5] = open_
    fields[6] = high
    fields[7] = low
    fields[10] = volume
    fields[25] = f25
    fields[26] = pre_close
    return f'var hq_str_{symbol}="{",".join(fields)}";'


def _daily_k_text(rows: list[dict]) -> str:
    import json

    body = json.dumps(rows, ensure_ascii=False)
    return f"var _US_DAILY=[{body[1:]}"


def _row(d="2026-12-23", o="141.00", h="143.00", l="139.50", c="140.81",
         v="1000", a="140810.00"):
    return {"d": d, "o": o, "h": h, "l": l, "c": c, "v": v, "a": a}


class TestWhitelistAndSymbolMapping:
    def test_fixed_23_whitelist_and_asset_types(self):
        assert len(OVERSEAS_CODES) == 23
        assert dict(OVERSEAS_ASSET_TYPES) == EXPECTED_WHITELIST
        assert OVERSEAS_CODES == tuple(EXPECTED_WHITELIST)

    def test_quote_and_kline_symbols_are_adapter_only_mapping(self):
        assert set(OVERSEAS_QUOTE_SYMBOLS) == set(EXPECTED_WHITELIST)
        assert set(OVERSEAS_KLINE_SYMBOLS) == set(EXPECTED_WHITELIST)
        assert OVERSEAS_QUOTE_SYMBOLS["SOX"] == "gb_sox"
        assert OVERSEAS_QUOTE_SYMBOLS["HXC"] == "gb_$hxc"
        assert OVERSEAS_QUOTE_SYMBOLS["SPX"] == "gb_inx"
        assert OVERSEAS_QUOTE_SYMBOLS["IXIC"] == "gb_ixic"
        assert OVERSEAS_QUOTE_SYMBOLS["NVDA"] == "gb_nvda"
        assert OVERSEAS_QUOTE_SYMBOLS["IWM"] == "gb_iwm"
        assert OVERSEAS_KLINE_SYMBOLS["SOX"] == ".sox"
        assert OVERSEAS_KLINE_SYMBOLS["IXIC"] == ".ixic"
        assert OVERSEAS_KLINE_SYMBOLS["SPX"] == ".inx"
        assert OVERSEAS_KLINE_SYMBOLS["HXC"] == ".hxc"
        assert OVERSEAS_KLINE_SYMBOLS["NVDA"] == "nvda"
        assert OVERSEAS_KLINE_SYMBOLS["IWM"] == "iwm"
        # 坑位符号不入映射：gb_hxc 是另一证券、gb_spx 为空
        assert "gb_hxc" not in OVERSEAS_QUOTE_SYMBOLS.values()
        assert "gb_spx" not in OVERSEAS_QUOTE_SYMBOLS.values()


class TestQuoteTimeParsing:
    def test_winter_est_and_summer_edt_use_zoneinfo_not_fixed_utc_minus_5(self):
        winter = parse_quote_time("Dec 23 04:00PM EST", reference="20261224")
        summer = parse_quote_time("Jul 15 04:00PM EDT", reference="20260716")
        assert winter == datetime(2026, 12, 23, 21, 0, tzinfo=timezone.utc)
        assert summer == datetime(2026, 7, 15, 20, 0, tzinfo=timezone.utc)
        # EST 与 EDT 差 1 小时（固定 UTC-5 会错）
        assert (summer - winter).total_seconds() != 0
        assert winter.astimezone(NY).hour == 16
        assert summer.astimezone(NY).hour == 16

    def test_early_close_time_is_stored_as_actual_quote_time(self):
        early = parse_quote_time("Dec 24 01:00PM EST", reference="20261224")
        assert early == datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc)
        assert early.astimezone(NY).strftime("%Y%m%d %H:%M") == "20261224 13:00"

    def test_noon_and_midnight_12h_conversion(self):
        noon = parse_quote_time("Dec 23 12:00PM EST", reference="20261224")
        midnight = parse_quote_time("Dec 23 12:00AM EST", reference="20261224")
        assert noon.astimezone(NY).hour == 12
        assert midnight.astimezone(NY).hour == 0

    def test_year_rollover_uses_reference_date(self):
        # 北京时间 1/1 凌晨取到的美股 12/31 收盘：年份按参照日回退
        got = parse_quote_time("Dec 31 04:00PM EST", reference="20270101")
        assert got.astimezone(NY).strftime("%Y%m%d") == "20261231"

    def test_invalid_f25_rejected(self):
        with pytest.raises(ValueError):
            parse_quote_time("not-a-time", reference="20261224")


class TestQuoteParsing:
    def test_parses_quote_fields_units_and_date_self_evidence(self):
        text = ";".join(
            [
                _quote_line("gb_sox", close="9831.2600", volume="123456"),
                _quote_line("gb_inx", close="6123.4500"),
                _quote_line("gb_$hxc", close="5490.8760"),
                _quote_line("gb_nvda", close="140.8100", volume="38545526"),
                _quote_line("gb_iwm", close="225.1234", volume="1000"),
            ]
        )
        result = parse_sina_overseas_quotes(text)
        rows = {r["instrument_code"]: r for r in result["rows"]}
        assert set(rows) == {"SOX", "SPX", "HXC", "NVDA", "IWM"}
        assert result["errors"] == {}

        nvda = rows["NVDA"]
        assert nvda["asset_type"] == "stock"
        assert nvda["trade_date"] == "20261223"
        assert nvda["open"] == 141.0
        assert nvda["high"] == 143.0
        assert nvda["low"] == 139.5
        assert nvda["close"] == 140.81
        assert nvda["pre_close"] == 138.42
        assert nvda["change_percent"] == 1.73
        assert nvda["volume"] == 38545526  # 股
        assert nvda["amount"] is None  # 报价响应无成交额字段，不伪造
        assert nvda["quote_time"] == datetime(2026, 12, 23, 21, 0, tzinfo=timezone.utc)
        assert nvda["source"] == "sina"
        assert nvda["fetch_method"] == "quote"

        sox = rows["SOX"]
        assert sox["asset_type"] == "index"
        assert sox["volume"] is None  # 指数行恒 NULL
        assert sox["amount"] is None
        assert rows["SPX"]["close"] == 6123.45
        assert rows["HXC"]["close"] == 5490.876  # 4 位小数
        assert rows["IWM"]["asset_type"] == "etf"

    def test_gb_hxc_is_not_aliased_to_hxc(self):
        result = parse_sina_overseas_quotes(_quote_line("gb_hxc"))
        assert result["rows"] == []
        assert result["errors"] == {}

    def test_empty_quote_line_is_absence_not_row(self):
        text = 'var hq_str_gb_nvda="";'
        result = parse_sina_overseas_quotes(text)
        assert result["rows"] == []
        assert result["errors"] == {}

    def test_invalid_quote_fields_reported_per_code(self):
        bad = _quote_line("gb_nvda", close="0")
        result = parse_sina_overseas_quotes(bad)
        assert result["rows"] == []
        assert "NVDA" in result["errors"]

    def test_zero_volume_and_missing_fields_map_null(self):
        text = ";".join(
            [
                _quote_line("gb_nvda", volume="0"),
                _quote_line("gb_tsm", volume="", pre_close="0"),
            ]
        )
        result = parse_sina_overseas_quotes(text)
        rows = {r["instrument_code"]: r for r in result["rows"]}
        assert rows["NVDA"]["volume"] is None
        assert rows["TSM"]["volume"] is None
        assert rows["TSM"]["pre_close"] is None

    def test_f3_only_anchors_year_not_trade_date(self):
        # f3 是北京时间刷新日 2026-12-24；f25 美东 12-23 → trade_date 必须是 20261223
        result = parse_sina_overseas_quotes(
            _quote_line("gb_nvda", f3="2026-12-24 15:55:00",
                        f25="Dec 23 04:00PM EST")
        )
        assert result["rows"][0]["trade_date"] == "20261223"


class TestDailyKParsing:
    def test_daily_k_maps_units_and_nulls_quote_only_fields(self):
        text = _daily_k_text(
            [
                _row(d="2026-12-22", o="139.00", h="141.00", l="138.00", c="140.00",
                     v="1000", a="140000.00"),
                _row(d="2026-12-23", o="141.00", h="143.00", l="139.50", c="140.81",
                     v="2000", a="281620.00"),
            ]
        )
        result = parse_sina_overseas_daily_k(text, "NVDA")
        assert result["invalid_rows"] == 0
        first, second = result["rows"]
        assert first["instrument_code"] == "NVDA"
        assert first["asset_type"] == "stock"
        assert first["trade_date"] == "20261222"
        assert first["close"] == 140.0
        assert first["volume"] == 1000
        assert first["amount"] == pytest.approx(14.0)  # 美元 ÷10000 → 万美元
        assert second["amount"] == pytest.approx(28.162)
        for row in (first, second):
            assert row["pre_close"] is None
            assert row["change_percent"] is None
            assert row["quote_time"] is None
            assert row["fetch_method"] == "daily_k"
            assert row["source"] == "sina"

    def test_index_rows_force_volume_and_amount_null(self):
        text = _daily_k_text([_row(v="900", a="999999.00")])
        result = parse_sina_overseas_daily_k(text, "SOX")
        row = result["rows"][0]
        assert row["asset_type"] == "index"
        assert row["volume"] is None
        assert row["amount"] is None

    def test_zero_or_missing_volume_amount_become_null(self):
        text = _daily_k_text(
            [
                _row(d="2026-12-22", v="0", a="0"),
                {"d": "2026-12-23", "o": "1", "h": "2", "l": "1", "c": "2"},
            ]
        )
        rows = parse_sina_overseas_daily_k(text, "NVDA")["rows"]
        assert rows[0]["volume"] is None
        assert rows[0]["amount"] is None
        assert rows[1]["volume"] is None
        assert rows[1]["amount"] is None

    def test_invalid_rows_counted_and_skipped(self):
        text = _daily_k_text(
            [
                _row(d="2026-12-23"),  # valid
                _row(d="2026-12-24", c="0"),  # invalid close
                _row(d="bad-date"),  # invalid date
                {"d": "2026-12-25", "o": "1", "h": "2", "l": "1"},  # missing close
            ]
        )
        result = parse_sina_overseas_daily_k(text, "NVDA")
        assert len(result["rows"]) == 1
        assert result["rows"][0]["trade_date"] == "20261223"
        assert result["invalid_rows"] == 3

    def test_duplicate_dates_are_deduped(self):
        text = _daily_k_text(
            [
                _row(d="2026-12-23", c="140.00"),
                _row(d="2026-12-23", c="140.81"),
            ]
        )
        rows = parse_sina_overseas_daily_k(text, "NVDA")["rows"]
        assert len(rows) == 1
        assert rows[0]["close"] == 140.81

    def test_invalid_json_raises_fetch_error(self):
        with pytest.raises(FetchError):
            parse_sina_overseas_daily_k("var _X=not-json", "NVDA")


class _FakeResponse:
    def __init__(self, body: str):
        self._body = body.encode("gbk")

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestHttpAndThrottle:
    def test_quote_request_uses_referer_and_canonical_symbols(self, monkeypatch):
        seen = []

        def _urlopen(req, timeout=None):
            seen.append((req.full_url, dict(req.header_items())))
            return _FakeResponse(
                ";".join(
                    [
                        _quote_line("gb_sox"),
                        _quote_line("gb_$hxc"),
                        _quote_line("gb_inx"),
                        _quote_line("gb_nvda"),
                    ]
                )
            )

        monkeypatch.setattr(sina_overseas_adapter.urllib.request, "urlopen", _urlopen)
        adapter = SinaOverseasAdapter(sleep=lambda _s: None)
        result = adapter.fetch_overseas_quotes(["SOX", "HXC", "SPX", "NVDA"])
        assert {r["instrument_code"] for r in result["rows"]} == {
            "SOX", "HXC", "SPX", "NVDA"
        }
        url, headers = seen[0]
        assert "gb_sox,gb_$hxc,gb_inx,gb_nvda" in url
        assert "gb_hxc" not in url
        assert "gb_spx" not in url
        assert headers.get("Referer") == "https://finance.sina.com.cn"

    def test_daily_k_request_uses_symbol_mapping(self, monkeypatch):
        seen = []

        def _urlopen(req, timeout=None):
            seen.append(req.full_url)
            return _FakeResponse(_daily_k_text([_row()]))

        monkeypatch.setattr(sina_overseas_adapter.urllib.request, "urlopen", _urlopen)
        adapter = SinaOverseasAdapter(sleep=lambda _s: None)
        adapter.fetch_overseas_daily_k("SOX")
        adapter.fetch_overseas_daily_k("SPX")
        adapter.fetch_overseas_daily_k("HXC")
        adapter.fetch_overseas_daily_k("NVDA")
        assert "symbol=.sox" in seen[0]
        assert "symbol=.inx" in seen[1]
        assert "symbol=.hxc" in seen[2]
        assert "symbol=nvda" in seen[3]

    def test_requests_are_serial_with_min_interval_one_second(self, monkeypatch):
        def _urlopen(req, timeout=None):
            if "hq.sinajs.cn" in req.full_url:
                return _FakeResponse(_quote_line("gb_nvda"))
            return _FakeResponse(_daily_k_text([_row()]))

        monkeypatch.setattr(sina_overseas_adapter.urllib.request, "urlopen", _urlopen)
        sleeps: list[float] = []
        adapter = SinaOverseasAdapter(sleep=sleeps.append)
        adapter.fetch_overseas_quotes(["NVDA"])
        adapter.fetch_overseas_daily_k("NVDA")
        adapter.fetch_overseas_daily_k("SOX")
        # 3 次请求之间 2 个间隔，均为缺省 1 秒（保守缺省，待验证）
        assert SINA_OVERSEAS_MIN_INTERVAL_S == 1.0
        assert sleeps == [1.0, 1.0]

    def test_http_errors_classified_connection_vs_other(self, monkeypatch):
        def _url_error(req, timeout=None):
            raise urllib.error.URLError("timed out")

        monkeypatch.setattr(
            sina_overseas_adapter.urllib.request, "urlopen", _url_error
        )
        adapter = SinaOverseasAdapter(sleep=lambda _s: None)
        with pytest.raises(FetchError) as ei:
            adapter.fetch_overseas_daily_k("NVDA")
        assert fetch_failure_kind(ei.value) == "connection"

        def _http_error(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url, 403, "Forbidden", None, None
            )

        monkeypatch.setattr(
            sina_overseas_adapter.urllib.request, "urlopen", _http_error
        )
        with pytest.raises(FetchError) as ei2:
            adapter.fetch_overseas_daily_k("NVDA")
        assert fetch_failure_kind(ei2.value) == "other"
