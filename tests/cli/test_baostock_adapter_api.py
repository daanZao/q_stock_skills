"""BaostockAdapter 公开数据方法委托 BaostockApi 的契约（issue #171）。"""

from types import SimpleNamespace

import pytest

import qstock_cli.adapters.baostock_adapter as module
from qstock_core.runtime.baostock_api import QueryResult
from qstock_core.runtime.baostock_lease import BaostockLease


class FakeApi:
    def __init__(self):
        self.factor_dates = []
        self.min_intervals = []

    def fetch_daily_adjust_factor(self, trade_date, min_interval_s=None):
        self.factor_dates.append(trade_date)
        self.min_intervals.append(min_interval_s)
        return QueryResult(
            fields=[
                "code",
                "dividOperateDate",
                "foreAdjustFactor",
                "backAdjustFactor",
                "adjustFacto",
            ],
            rows=[["sh.688300", "2026-10-16", "1.0", "3.855379", "3.855379"]],
            pages=1,
        )


def _install_api(monkeypatch, tmp_path, api):
    BaostockLease(tmp_path).acquire(owner="test")
    monkeypatch.setenv("QSTOCK_BAOSTOCK_LOCK_DIR", str(tmp_path))
    monkeypatch.setattr(
        module, "BaostockApi", SimpleNamespace(get=lambda: api), raising=False
    )
    monkeypatch.setattr(
        module,
        "_login",
        lambda: pytest.fail("旧 _login 路径不得执行"),
        raising=False,
    )


def test_adapter_surface_drops_legacy_factor_method_upstream_kept():
    """#234：适配器不再暴露旧 factor 方法；BaostockApi 上游同名方法保留。"""
    from qstock_core.runtime.baostock_api import BaostockApi

    assert not hasattr(module.BaostockAdapter, "fetch_daily_adjust_factor")
    assert hasattr(BaostockApi, "fetch_daily_adjust_factor")


def test_qfq_daily_events_use_central_throttle_policy(monkeypatch, tmp_path):
    api = FakeApi()
    _install_api(monkeypatch, tmp_path, api)

    events = module.BaostockAdapter().fetch_qfq_daily_events("20261016")

    assert api.min_intervals == [None]
    assert events == [{"stock_code": "688300", "ex_date": "20261016"}]


def test_fetch_daily_delegates_to_api_and_preserves_mapping(monkeypatch, tmp_path):
    class DailyApi(FakeApi):
        def fetch_daily(self, code, start, end, *, fields, adjustflag):
            self.daily_call = (code, start, end, fields, adjustflag)
            return QueryResult(
                fields=["date", "close", "amount"],
                rows=[["2026-10-16", "102.70", "10270000"]],
                pages=1,
            )

    api = DailyApi()
    _install_api(monkeypatch, tmp_path, api)

    rows = module.BaostockAdapter().fetch_daily(
        "688300", "20261016", "20261016", adj="none"
    )

    assert api.daily_call == (
        "sh.688300",
        "20261016",
        "20261016",
        module._FIELDS,
        "3",
    )
    assert rows[0]["close"] == 102.70
    assert rows[0]["amount"] == 1027.0


def test_fetch_astock_daily_delegates_to_api(monkeypatch, tmp_path):
    class AStockApi(FakeApi):
        def fetch_astock_daily(self, trade_date):
            self.astock_date = trade_date
            return QueryResult(
                fields=["date", "code", "close", "adjustflag"],
                rows=[["2026-10-16", "sh.600519", "1700.0", "3"]],
                pages=1,
            )

    api = AStockApi()
    _install_api(monkeypatch, tmp_path, api)

    rows = module.BaostockAdapter().fetch_astock_daily("20261016")

    assert api.astock_date == "20261016"
    assert rows == [
        {
            "stock_code": "600519",
            "trade_date": "20261016",
            "open": None,
            "high": None,
            "low": None,
            "close": 1700.0,
            "preclose": None,
            "volume": None,
            "amount": None,
            "amplitude": None,
            "change_percent": None,
            "change_amount": None,
            "turnover_rate": None,
            "tradestatus": None,
            "adj": "none",
        }
    ]


def test_fetch_stock_list_delegates_to_api(monkeypatch, tmp_path):
    class StockListApi(FakeApi):
        def fetch_stock_list(self):
            self.stock_list_called = True
            return QueryResult(
                fields=["code", "code_name", "status"],
                rows=[
                    ["sh.600519", "贵州茅台", "1"],
                    ["sh.000001", "上证指数", "1"],
                ],
                pages=1,
            )

    api = StockListApi()
    _install_api(monkeypatch, tmp_path, api)

    rows = module.BaostockAdapter().fetch_stock_list()

    assert api.stock_list_called is True
    assert rows == [{"stock_code": "600519", "stock_name": "贵州茅台"}]


def test_fetch_index_daily_delegates_to_api(monkeypatch, tmp_path):
    class IndexApi(FakeApi):
        def fetch_index_daily(self, code, start, end, *, fields):
            self.index_call = (code, start, end, fields)
            return QueryResult(
                fields=["date", "close", "turn"],
                rows=[["2026-10-16", "102.70", "0.1"]],
                pages=1,
            )

    api = IndexApi()
    _install_api(monkeypatch, tmp_path, api)

    rows = module.BaostockAdapter().fetch_index_daily(
        "399001", "20261016", "20261016"
    )

    assert api.index_call == (
        "sz.399001",
        "20261016",
        "20261016",
        module._FIELDS,
    )
    assert rows[0]["close"] == 102.70
    assert rows[0]["turnover_rate"] == 0.1


def test_fetch_fundamentals_delegates_to_api(monkeypatch, tmp_path):
    """基本面透传实现已归共享核心（#242），委托契约在 core 侧验证。"""
    import qstock_core.runtime.fundamentals as fundamentals_module
    from qstock_core.runtime.fundamentals import BaostockFundamentalsAdapter
    class FundamentalsApi(FakeApi):
        def fetch_fundamentals(self, code):
            self.fundamentals_code = code
            return {
                "profit": [{"code": code, "roeAvg": "12.3"}],
                "errors": ["growth 2026Q4: 空返回"],
            }

    api = FundamentalsApi()
    _install_api(monkeypatch, tmp_path, api)
    monkeypatch.setattr(
        fundamentals_module, "BaostockApi", SimpleNamespace(get=lambda: api)
    )

    payload = BaostockFundamentalsAdapter().fetch_fundamentals("600519")

    assert api.fundamentals_code == "sh.600519"
    assert payload == {
        "profit": [{"code": "sh.600519", "roeAvg": "12.3"}],
        "errors": ["growth 2026Q4: 空返回"],
    }


def test_api_timeout_is_connection_fetch_error(monkeypatch, tmp_path):
    from qstock_core.domain.errors import fetch_failure_kind
    from qstock_core.runtime.baostock_errors import BaostockTimeout

    class TimeoutApi(FakeApi):
        def fetch_stock_list(self):
            raise BaostockTimeout("socket 超时", timeout_s=60)

    api = TimeoutApi()
    _install_api(monkeypatch, tmp_path, api)

    with pytest.raises(module.FetchError) as exc:
        module.BaostockAdapter().fetch_stock_list()

    assert fetch_failure_kind(exc.value) == "connection"


def test_missing_lease_interrupts_fallback_without_retry(monkeypatch, tmp_path):
    from qstock_core.domain.errors import FetchError
    from qstock_core.runtime.baostock_errors import BaostockLocked
    from qstock_cli.fetch_chain import fetch_stock_list_with_fallback

    class Primary:
        name = "primary"

        def __init__(self):
            self.calls = 0

        def fetch_stock_list(self):
            self.calls += 1
            raise FetchError("primary boom")

    api = FakeApi()
    monkeypatch.setenv("QSTOCK_BAOSTOCK_LOCK_DIR", str(tmp_path))
    monkeypatch.setattr(
        module, "BaostockApi", SimpleNamespace(get=lambda: api), raising=False
    )
    monkeypatch.setattr(
        module,
        "_login",
        lambda: pytest.fail("旧 _login 路径不得执行"),
        raising=False,
    )
    primary = Primary()

    with pytest.raises(BaostockLocked):
        fetch_stock_list_with_fallback([primary, module.BaostockAdapter()])

    assert primary.calls == 3


def test_proxy_failure_is_not_retried_again_by_fallback(monkeypatch, tmp_path):
    from qstock_core.runtime.baostock_errors import BaostockUpstreamError
    from qstock_core.runtime.fallback import AllSourcesFailed
    from qstock_cli.fetch_chain import fetch_stock_list_with_fallback

    class TransientApi(FakeApi):
        def fetch_stock_list(self):
            self.calls = getattr(self, "calls", 0) + 1
            raise BaostockUpstreamError("瞬时错误", retryable=True)

    api = TransientApi()
    _install_api(monkeypatch, tmp_path, api)

    with pytest.raises(AllSourcesFailed) as exc:
        fetch_stock_list_with_fallback([module.BaostockAdapter()])

    assert api.calls == 1
    assert exc.value.attempted[0]["attempts"] == 1
    assert exc.value.attempted[0]["failure_kind"] == "connection"


def test_minute60_and_weekly_result_shape_matches_qfq_daily_result(
    monkeypatch, tmp_path
):
    class ShapeApi(FakeApi):
        def fetch_daily(self, code, start, end, *, fields, adjustflag):
            return QueryResult(
                fields=["date", "code"],
                rows=[["2026-01-05", "sh.600519"]],
                pages=1,
            )

        def fetch_history(
            self, code, start, end, *, fields, frequency, adjustflag
        ):
            return QueryResult(
                fields=["time"], rows=[["20260105103000000"]], pages=1
            )

    _install_api(monkeypatch, tmp_path, ShapeApi())
    adapter = module.BaostockAdapter()

    daily = adapter.fetch_qfq_daily_result("600519", "20260105", "20260105")
    minute = adapter.fetch_qfq_minute60_result(
        "600519", "20260105", "20260105"
    )
    weekly = adapter.fetch_weekly_result("600519", "20260105", "20260109")

    keys = {"fields", "raw_rows", "rows", "pages"}
    assert set(daily) == keys
    assert set(minute) == keys
    assert set(weekly) == keys
    for result in (minute, weekly):
        assert isinstance(result["fields"], list)
        assert isinstance(result["raw_rows"], list)
        assert isinstance(result["rows"], list)
        assert isinstance(result["pages"], int)


def test_fetch_qfq_minute60_result_requests_frequency60_adjustflag3(
    monkeypatch, tmp_path
):
    class MinuteApi(FakeApi):
        def fetch_history(
            self, code, start, end, *, fields, frequency, adjustflag
        ):
            self.history_call = (code, start, end, fields, frequency, adjustflag)
            return QueryResult(
                fields=module._MINUTE60_FIELDS.split(","),
                rows=[
                    [
                        "2026-01-05", "20260105103000000", "sh.600519",
                        "10.0", "10.2", "9.9", "10.1", "3000", "30500", "3",
                    ],
                    [
                        "2026-01-05", "20260105113000000", "sh.600519",
                        "10.1", "10.3", "10.0", "10.2", "3200", "32640", "3",
                    ],
                ],
                pages=1,
            )

    api = MinuteApi()
    _install_api(monkeypatch, tmp_path, api)

    result = module.BaostockAdapter().fetch_qfq_minute60_result(
        "600519", "20260105", "20260105"
    )

    assert api.history_call == (
        "sh.600519",
        "20260105",
        "20260105",
        "date,time,code,open,high,low,close,volume,amount,adjustflag",
        "60",
        "3",
    )
    assert result["fields"] == module._MINUTE60_FIELDS.split(",")
    assert len(result["raw_rows"]) == 2
    assert result["pages"] == 1
    first = result["rows"][0]
    assert first["stock_code"] == "600519"
    assert first["trade_date"] == "20260105"
    assert first["bar_time"] == "20260105103000000"
    assert first["close"] == 10.1
    assert first["amount"] == 3.05
    assert first["volume"] == 3000
    assert first["preclose"] is None
    assert first["turnover_rate"] is None
    assert first["change_percent"] is None
    assert first["tradestatus"] is None
    assert first["isST"] is None


def test_fetch_weekly_result_requests_frequency_w_adjustflag2(monkeypatch, tmp_path):
    class WeeklyApi(FakeApi):
        def fetch_history(
            self, code, start, end, *, fields, frequency, adjustflag
        ):
            self.history_call = (code, start, end, fields, frequency, adjustflag)
            return QueryResult(
                fields=module._WEEKLY_FIELDS.split(","),
                rows=[[
                    "2026-01-09", "sh.600519",
                    "1500.0", "1520.0", "1480.0", "1510.5",
                    "45000", "68000000", "2", "1.25", "3.75",
                ]],
                pages=1,
            )

    api = WeeklyApi()
    _install_api(monkeypatch, tmp_path, api)

    result = module.BaostockAdapter().fetch_weekly_result(
        "600519", "20260101", "20260109"
    )

    assert api.history_call == (
        "sh.600519",
        "20260101",
        "20260109",
        module._WEEKLY_FIELDS,
        "w",
        "2",
    )
    assert result["fields"] == module._WEEKLY_FIELDS.split(",")
    assert len(result["raw_rows"]) == 1
    assert result["pages"] == 1
    (row,) = result["rows"]
    assert row["stock_code"] == "600519"
    assert row["trade_date"] == "20260109"
    assert row["close"] == 1510.5
    assert row["volume"] == 45000
    assert row["amount"] == 6800.0
    assert row["turnover_rate"] == 1.25
    assert row["change_percent"] == 3.75
    assert row["preclose"] is None
    assert row["tradestatus"] is None
    assert row["isST"] is None


def test_minute60_and_weekly_results_reject_bse_before_api(monkeypatch, tmp_path):
    class NoCallApi(FakeApi):
        def fetch_history(self, *args, **kwargs):
            raise AssertionError("北交所应在触达上游前拒绝")

    _install_api(monkeypatch, tmp_path, NoCallApi())
    adapter = module.BaostockAdapter()

    for call in (
        lambda: adapter.fetch_qfq_minute60_result("920001", "20260105", "20260109"),
        lambda: adapter.fetch_weekly_result("920001", "20260105", "20260109"),
    ):
        with pytest.raises(module.FetchError, match="北交所"):
            call()
