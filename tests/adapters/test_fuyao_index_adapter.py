"""fuyao 指数与复权事件适配器测试（issue #314，ADR 0026 §5）——全离线、不触网。

fixture **按 #302 报告
（`docs/research/2026-12-20-fuyao-field-parity-302.md` §3.1/§3.3）的实测字段形状
手写**（bar 7 字段：`date_ms`/`open_price`/`high_price`/`low_price`/`close_price`/
`volume`/`turnover`；`data={adjust, interval, timestamp, item[]}`），非真实响应录制。
HTTP 层以 monkeypatch 替换 `urllib.request.urlopen`，等待以注入的 sleep 记录器断言。
本套件不触 PG。指数快照面的逐字段名与复权事件端点路径前缀仍属**待验证**
（#314 零真实上游请求）。
"""

import json
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone

import pytest

from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import (
    ADJUSTMENT_FACTORS_PATH,
    INDEX_HISTORICAL_PATH,
    INDEX_THSCODES,
    INDEX_SNAPSHOT_PATH,
    FuyaoAdapter,
    index_thscode,
    map_adjustment_event_rows,
    map_index_daily_rows,
    map_index_snapshot_rows,
)
from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.domain.fields import BAR_FIELDS, INDEX_FIELDS
from qstock_core.domain.indices import MAJOR_INDICES

_TZ8 = timezone(timedelta(hours=8))
API_KEY = "test-api-key"


def _ms(yyyymmdd: str) -> int:
    return int(
        datetime.strptime(yyyymmdd, "%Y%m%d").replace(tzinfo=_TZ8).timestamp() * 1000
    )


class FakeResponse:
    def __init__(self, status: int, body: str):
        self.status = status
        self._body = body.encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class ScriptedUrlopen:
    """按脚本回放 (status, body) 或异常；记录每次请求的完整 URL 与请求头。"""

    def __init__(self, responses):
        self._responses = list(responses)
        self.requests: list[tuple[str, dict]] = []

    def __call__(self, req, timeout=None):
        self.requests.append((req.full_url, dict(req.header_items())))
        if not self._responses:
            raise AssertionError("请求次数超出脚本预期（不得多发请求）")
        outcome = self._responses.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        status, body = outcome
        return FakeResponse(status, body)

    def queries(self) -> list[dict]:
        return [
            {
                k: v[0]
                for k, v in urllib.parse.parse_qs(
                    urllib.parse.urlparse(url).query
                ).items()
            }
            for url, _ in self.requests
        ]


def _install(monkeypatch, responses) -> ScriptedUrlopen:
    scripted = ScriptedUrlopen(responses)
    monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", scripted)
    return scripted


@pytest.fixture(autouse=True)
def _api_key(monkeypatch, tmp_path):
    monkeypatch.setenv("HITHINK_FINANCE_API_KEY", API_KEY)
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
    monkeypatch.delenv("HITHINK_FINANCE_API_KEY", raising=False)
    monkeypatch.setenv("HITHINK_FINANCE_API_KEY", API_KEY)


def _adapter() -> FuyaoAdapter:
    return FuyaoAdapter(sleep=lambda _s: None)


def _index_bars(**overrides) -> dict:
    """#302 §3.3 实测形状的 6 根 bar 中的 2 根（20261217 / 20261218）。"""
    item = [
        {
            "date_ms": _ms("20261217"),
            "open_price": 4003.41,
            "high_price": 4015.23,
            "low_price": 3987.81,
            "close_price": 3992.54,
            "volume": 14_173_685_400,
            "turnover": 392_092_820_000,
        },
        {
            "date_ms": _ms("20261218"),
            "open_price": 4008.44,
            "high_price": 4018.04,
            "low_price": 3974.10,
            "close_price": 3990.70,
            "volume": 13_970_015_900,
            "turnover": 365_652_700_000,
        },
    ]
    payload = {
        "code": 0,
        "message": "success",
        "request_id": "test",
        "data": {
            "adjust": None,
            "interval": "1d",
            "timestamp": _ms("20261218"),
            "item": item,
        },
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------- thscode 白名单
def test_index_thscode_uses_explicit_whitelist():
    assert index_thscode("000001") == "000001.SH"  # 上证指数，不是平安银行
    assert index_thscode("399006") == "399006.SZ"
    assert set(INDEX_THSCODES) == {code for code, _ in MAJOR_INDICES}


def test_index_thscode_unknown_code_raises_without_request(monkeypatch):
    scripted = _install(monkeypatch, [])
    with pytest.raises(FetchError) as excinfo:
        _adapter().fetch_index_daily("000852", "20261218", "20261218")
    assert "白名单" in str(excinfo.value)
    assert scripted.requests == []


# ---------------------------------------------------------------- 指数历史
def test_fetch_index_daily_params_and_mapping(monkeypatch):
    scripted = _install(
        monkeypatch, [(200, json.dumps(_index_bars()))]
    )
    rows = _adapter().fetch_index_daily("000300", "20261217", "20261218")

    assert len(scripted.requests) == 1
    url = scripted.requests[0][0]
    assert INDEX_HISTORICAL_PATH in url
    query = scripted.queries()[0]
    assert query["thscode"] == "000300.SH"  # 单只、带交易所后缀
    assert query["interval"] == "1d"
    assert query["start"] == str(_ms("20261217"))
    assert query["end"] == str(_ms("20261218") + 86_399_000)

    assert [r["trade_date"] for r in rows] == ["20261217", "20261218"]
    first = rows[0]
    assert set(first) == set(BAR_FIELDS)
    assert first["open"] == 4003.41 and first["close"] == 3992.54
    assert first["volume"] == 14_173_685_400  # 股（ADR 0008，上游原值）
    assert first["amount"] == pytest.approx(39_209_282.0)  # 元 ÷ 10000 → 万元（ADR 0006）
    # 上游无源的 4 列恒 NULL，不伪造
    for column in ("amplitude", "change_percent", "change_amount", "turnover_rate"):
        assert first[column] is None


def test_fetch_index_daily_drops_rows_outside_requested_range(monkeypatch):
    _install(monkeypatch, [(200, json.dumps(_index_bars()))])
    rows = _adapter().fetch_index_daily("000300", "20261218", "20261218")
    assert [r["trade_date"] for r in rows] == ["20261218"]


def test_fetch_index_daily_missing_item_raises(monkeypatch):
    payload = _index_bars()
    del payload["data"]["item"]
    _install(monkeypatch, [(200, json.dumps(payload))])
    with pytest.raises(FetchError) as excinfo:
        _adapter().fetch_index_daily("000300", "20261217", "20261218")
    assert "data.item" in str(excinfo.value)


def test_fetch_index_daily_empty_item_returns_empty_rows(monkeypatch):
    payload = _index_bars()
    payload["data"]["item"] = []
    _install(monkeypatch, [(200, json.dumps(payload))])
    assert _adapter().fetch_index_daily("000300", "20261219", "20261220") == []


def test_out_of_range_business_code_1003_is_fatal_without_retry(monkeypatch):
    """`1003`（1xxx）属调用方错误：不重试、不伪造行（#302 §3.2 越界实测形态）。"""
    scripted = _install(
        monkeypatch,
        [
            (
                200,
                json.dumps({
                    "code": 1003,
                    "message": "Parameter value out of range: start (recent five years only)",
                    "request_id": "test",
                    "data": None,
                }),
            )
        ],
    )
    with pytest.raises(FetchError) as excinfo:
        _adapter().fetch_index_daily("000300", "20200101", "20261220")
    assert len(scripted.requests) == 1  # 不重试
    assert "1003" in str(excinfo.value)
    assert fetch_failure_kind(excinfo.value) == "other"  # 收到响应 → 非连接级


def test_index_daily_network_failure_is_connection_kind(monkeypatch):
    sleeps: list[float] = []
    _install(
        monkeypatch,
        [urllib.error.URLError("boom"), urllib.error.URLError("boom"),
         urllib.error.URLError("boom"), urllib.error.URLError("boom")],
    )
    adapter = FuyaoAdapter(sleep=sleeps.append)
    with pytest.raises(FetchError) as excinfo:
        adapter.fetch_index_daily("000300", "20261217", "20261218")
    assert fetch_failure_kind(excinfo.value) == "connection"
    # 首次 + 网络预算 3 次重试：退避 (1,2,4) 没变（ADR 0024 未验证缺省）
    assert sleeps == [1.0, 2.0, 4.0]


def test_map_index_daily_requires_date_ms():
    with pytest.raises(FetchError) as excinfo:
        map_index_daily_rows([{"open_price": 1.0, "close_price": 2.0}])
    assert "date_ms" in str(excinfo.value)


def test_map_index_daily_rejects_all_empty_prices():
    with pytest.raises(FetchError) as excinfo:
        map_index_daily_rows([{"date_ms": _ms("20261218"), "volume": 1}])
    assert "四价全空" in str(excinfo.value)


# ---------------------------------------------------------------- 指数快照
def _snapshot_payload():
    return {
        "code": 0,
        "message": "success",
        "request_id": "test",
        "data": {
            "timestamp": 1797732000000,  # 响应时刻，不作行情日期
            "item": [
                {
                    "thscode": "000300.SH",
                    "last_price": 3990.70,
                    "prev_price": 3992.54,
                    "open_price": 4008.44,
                    "high_price": 4018.04,
                    "low_price": 3974.10,
                    "price_change": -1.84,
                    "price_change_ratio_pct": -0.05,
                    "volume": 13_970_015_900,
                    "turnover": 365_652_700_000,
                },
                {
                    "thscode": "000001.SH",
                    "last_price": 3300.0,
                    "prev_price": 3290.0,
                    "open_price": 3291.0,
                    "high_price": 3305.0,
                    "low_price": 3288.0,
                    "price_change": 10.0,
                    "price_change_ratio_pct": 0.30,
                    "volume": 1_000_000,
                    "turnover": 2_000_000_000,
                },
            ],
        },
    }


def test_fetch_indices_requires_thscodes_and_maps_missing_volume_ratio(monkeypatch):
    scripted = _install(monkeypatch, [(200, json.dumps(_snapshot_payload()))])
    rows = _adapter().fetch_indices("20261218")

    query = scripted.queries()[0]
    assert INDEX_SNAPSHOT_PATH in scripted.requests[0][0]
    assert query["thscodes"].split(",") == [
        INDEX_THSCODES[code] for code, _ in MAJOR_INDICES
    ]  # 必传 thscodes、7 大指数显式列举
    assert "thscode" not in query  # 单只参数名与批量不同，不混用

    by_code = {r["index_code"]: r for r in rows}
    assert set(by_code) == {"000300", "000001"}
    assert set(by_code["000300"]) == set(INDEX_FIELDS) | {"trade_date"}
    row = by_code["000300"]
    assert row["trade_date"] == "20261218"  # 本地日历入参，不取 data.timestamp
    assert row["index_name"] == "沪深300"  # 本地白名单常量（上游快照无名称字段）
    assert row["latest_price"] == 3990.70
    assert row["pre_close"] == 3992.54
    assert row["change_percent"] == -0.05
    assert row["change_amount"] == -1.84
    assert row["volume"] == 13_970_015_900
    assert row["amount"] == pytest.approx(36_565_270.0)  # 元 → 万元
    assert row["volume_ratio"] is None  # 上游无源 → NULL（并披露）


def test_fetch_indices_unknown_thscode_raises(monkeypatch):
    payload = _snapshot_payload()
    payload["data"]["item"].append({"thscode": "886042.TI", "last_price": 1.0})
    _install(monkeypatch, [(200, json.dumps(payload))])
    with pytest.raises(FetchError) as excinfo:
        _adapter().fetch_indices("20261218")
    assert "886042.TI" in str(excinfo.value)


def test_map_index_snapshot_rejects_rows_without_prices():
    with pytest.raises(FetchError) as excinfo:
        map_index_snapshot_rows([{"thscode": "000300.SH"}], "20261218")
    assert "四价全空" in str(excinfo.value)


# ---------------------------------------------------------------- 复权事件（只读旁证）
def _events_payload():
    return {
        "code": 0,
        "message": "success",
        "request_id": "test",
        "data": {
            "timestamp": 1797732000000,
            "item": [
                {
                    "ex_date": "2026-12-18",
                    "dividend_per_share": 25.6,
                    "per_share_bonus": 0,
                },
                {
                    "ex_date_ms": _ms("20261215"),
                    "dividend_per_share": 0,
                    "per_share_bonus": 3.0,
                },
            ],
        },
    }


def test_fetch_adjustment_events_single_stock_params_and_mapping(monkeypatch):
    scripted = _install(monkeypatch, [(200, json.dumps(_events_payload()))])
    events = _adapter().fetch_adjustment_events("600519", "20261215", "20261218")

    assert ADJUSTMENT_FACTORS_PATH in scripted.requests[0][0]
    query = scripted.queries()[0]
    assert query["thscode"] == "600519.SH"  # 单只、不接受逗号
    assert "," not in query["thscode"]
    assert query["from"] == str(_ms("20261215"))
    assert query["to"] == str(_ms("20261218") + 86_399_000)

    assert [e["ex_date"] for e in events] == ["20261215", "20261218"]
    assert events[1]["dividend_per_share"] == 25.6
    assert events[0]["per_share_bonus"] == 3.0
    # 只输出比对用最小事件记录：没有 event_type / record_date / adjust_factor
    assert set(events[0]) == {"ex_date", "dividend_per_share", "per_share_bonus"}


def test_map_adjustment_events_requires_ex_date():
    with pytest.raises(FetchError) as excinfo:
        map_adjustment_event_rows([{"dividend_per_share": 1.0}])
    assert "ex_date" in str(excinfo.value)
