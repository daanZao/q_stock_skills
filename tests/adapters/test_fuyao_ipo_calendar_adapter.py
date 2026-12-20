"""fuyao 官方 REST 打新日历适配器测试（issue #332，Spec #309 D7）：全离线、不触网。

fixture 来源：`tests/fixtures/fuyao/ipo_calendar_*.json` **按 2026-12-20 一手实测字段
形状手写**（`data = {market, status, item[]}`、无分页；item 7 字段 `thscode/ticker/
name/subscription_code/subscription_date/listing_date/issue_price`），非真实响应录制。
HTTP 层以 monkeypatch 替换 `urllib.request.urlopen`，等待以注入的 sleep 记录器断言
（不读墙钟、不真睡）。本套件不触 PG。
"""

import json
import urllib.error
import urllib.parse

import pytest

from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import (
    IPO_CALENDAR_PATH,
    IPO_MARKETS,
    IPO_STATUSES,
    MIN_INTERVAL_S,
    NETWORK_BACKOFF_S,
    RATE_LIMIT_BACKOFF_S,
    FuyaoAdapter,
    map_ipo_calendar_rows,
)
from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.domain.fields import IPO_CALENDAR_FIELDS
from tests.support.fixtures import fixtures

FIXTURES = fixtures("fuyao")
API_KEY = "test-api-key"
SH_UPCOMING = "ipo_calendar_sh_sz_upcoming.json"
SH_SUBSCRIBABLE = "ipo_calendar_sh_sz_subscribable.json"
SH_AWAITING = "ipo_calendar_sh_sz_awaiting_listing.json"
BJ_UPCOMING = "ipo_calendar_bj_upcoming.json"


def _payload(name: str = SH_UPCOMING) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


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
            raise AssertionError("请求次数超出脚本预期")
        outcome = self._responses.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        status, body = outcome
        return FakeResponse(status, body)

    def queries(self) -> list[dict]:
        return [
            {k: v[0] for k, v in urllib.parse.parse_qs(
                urllib.parse.urlparse(url).query).items()}
            for url, _ in self.requests
        ]


def _install(monkeypatch, responses) -> ScriptedUrlopen:
    scripted = ScriptedUrlopen(responses)
    monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", scripted)
    return scripted


@pytest.fixture(autouse=True)
def _api_key_env(monkeypatch, tmp_path):
    """本文件默认给足 Key，并把 `.env` 定位钉到不存在的文件（避免本机 .env 渗入）。"""
    monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, API_KEY)
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))


def _adapter(sleeps: list[float] | None = None) -> FuyaoAdapter:
    return FuyaoAdapter(sleep=(sleeps if sleeps is not None else []).append)


def _items(name: str = SH_UPCOMING) -> list[dict]:
    return _payload(name)["data"]["item"]


class TestMapping:
    def test_maps_exactly_all_9_columns(self):
        rows = map_ipo_calendar_rows(_items(), "sh_sz", "upcoming")
        assert len(rows) == 1
        assert set(rows[0]) == set(IPO_CALENDAR_FIELDS)
        assert len(IPO_CALENDAR_FIELDS) == 9

    def test_first_row_field_values(self):
        row = map_ipo_calendar_rows(_items(), "sh_sz", "upcoming")[0]
        assert row["market"] == "sh_sz"
        assert row["thscode"] == "301698.SZ"  # 上游原值（业务键）
        assert row["ticker"] == "301698"
        assert row["name"] == "宇隆科技"
        assert row["subscription_code"] == "301698"
        assert row["subscription_date"] == "20261223"  # yyyy-MM-dd → yyyymmdd
        assert row["listing_date"] is None  # 上游 null（未确定）→ NULL 不补造
        assert row["issue_price"] is None  # 未定价 → NULL 不补造
        assert row["status"] == "upcoming"

    def test_issue_price_is_yuan_and_never_divided(self):
        """发行价单位是元（价格不是金额）：ADR 0006 万元约定不适用，不得 ÷10000。"""
        rows = map_ipo_calendar_rows(_items(SH_SUBSCRIBABLE), "sh_sz", "subscribable")
        by_code = {r["thscode"]: r for r in rows}
        assert by_code["301698.SZ"]["issue_price"] == 12.5
        assert by_code["301639.SZ"]["issue_price"] == 28.08

    def test_listing_date_normalized_when_present(self):
        (row,) = map_ipo_calendar_rows(_items(SH_AWAITING), "sh_sz", "awaiting_listing")
        assert row["listing_date"] == "20261225"
        assert row["status"] == "awaiting_listing"

    def test_subscription_code_can_differ_from_ticker(self):
        (row,) = map_ipo_calendar_rows(
            [{
                "thscode": "688815.SH",
                "ticker": "688815",
                "name": "羲禾科技",
                "subscription_code": "787815",
                "subscription_date": "2026-12-16",
                "listing_date": None,
                "issue_price": 88.7,
            }],
            "sh_sz",
            "subscribable",
        )
        assert row["ticker"] == "688815"
        assert row["subscription_code"] == "787815"  # 申购代码可与代码不同，原样落库

    def test_missing_thscode_rejects_whole_group(self):
        """业务键不可伪造：缺 thscode 整组拒绝，不落半组行。"""
        with pytest.raises(FetchError) as excinfo:
            map_ipo_calendar_rows(
                [
                    {"thscode": "301698.SZ", "subscription_date": "2026-12-23"},
                    {"name": "缺代码", "subscription_date": "2026-12-24"},
                ],
                "sh_sz",
                "upcoming",
            )
        assert "缺 thscode" in str(excinfo.value)

    def test_accepts_yyyymmdd_and_missing_optional_fields(self):
        (row,) = map_ipo_calendar_rows(
            [{"thscode": "920316.BJ", "subscription_date": "20261224"}],
            "bj",
            "upcoming",
        )
        assert row["subscription_date"] == "20261224"
        assert row["ticker"] is None
        assert row["name"] is None
        assert row["subscription_code"] is None
        assert row["listing_date"] is None
        assert row["issue_price"] is None

    def test_missing_thscode_rejects_whole_group(self):
        """业务键不可伪造：缺 thscode 整组拒绝，不落半组行。"""
        with pytest.raises(FetchError) as excinfo:
            map_ipo_calendar_rows(
                _items(), "sh_sz", "upcoming"
            ) and map_ipo_calendar_rows(
                [{"thscode": "301698.SZ", "subscription_date": "2026-12-23"},
                 {"name": "缺代码", "subscription_date": "2026-12-24"}],
                "sh_sz",
                "upcoming",
            )
        assert "缺 thscode" in str(excinfo.value)

    def test_missing_subscription_date_rejects_whole_group(self):
        with pytest.raises(FetchError) as excinfo:
            map_ipo_calendar_rows(
                [{"thscode": "301698.SZ", "subscription_date": None}],
                "sh_sz",
                "upcoming",
            )
        assert "subscription_date" in str(excinfo.value)

    def test_malformed_date_raises_instead_of_faking_null(self):
        """日期形态不符属契约不符 → 报错（不静默当「未确定」NULL）。"""
        with pytest.raises(FetchError) as excinfo:
            map_ipo_calendar_rows(
                [{"thscode": "301698.SZ", "subscription_date": "2026/12/23"}],
                "sh_sz",
                "upcoming",
            )
        assert "subscription_date" in str(excinfo.value)
        with pytest.raises(FetchError):
            map_ipo_calendar_rows(
                [{"thscode": "301698.SZ", "subscription_date": "2026-12-23",
                  "listing_date": "2026-13-45"}],
                "sh_sz",
                "upcoming",
            )

    def test_unknown_market_or_status_rejected(self):
        with pytest.raises(ValueError):
            map_ipo_calendar_rows(_items(), "us", "upcoming")
        with pytest.raises(ValueError):
            map_ipo_calendar_rows(_items(), "sh_sz", "listed")


class TestEndpointsAndParams:
    def test_path_and_required_query_params(self, monkeypatch):
        scripted = _install(monkeypatch, [(200, json.dumps(_payload()))])
        rows = _adapter().fetch_ipo_calendar("sh_sz", "upcoming")
        assert len(rows) == 1
        url, headers = scripted.requests[0]
        assert url.startswith(fuyao_adapter.BASE_URL + IPO_CALENDAR_PATH)
        assert headers.get("X-api-key") == API_KEY
        query = scripted.queries()[0]
        assert query == {"market": "sh_sz", "status": "upcoming"}
        assert "page" not in query and "date_ms" not in query  # 无分页、无日期参数

    def test_six_groups_share_one_serial_interval(self, monkeypatch):
        """6 组在同一适配器实例上串行：相邻请求最短间隔 0.5 秒（5 次等待）。"""
        payloads = {
            ("sh_sz", "upcoming"): _payload(SH_UPCOMING),
            ("sh_sz", "subscribable"): _payload(SH_SUBSCRIBABLE),
            ("sh_sz", "awaiting_listing"): _payload(SH_AWAITING),
            ("bj", "upcoming"): _payload(BJ_UPCOMING),
        }
        responses = []
        for market in IPO_MARKETS:
            for status in IPO_STATUSES:
                body = payloads.get((market, status))
                if body is None:
                    body = _payload(BJ_UPCOMING)
                    body["data"]["market"] = market
                    body["data"]["status"] = status
                    body["data"]["item"] = []
                responses.append((200, json.dumps(body)))
        sleeps: list[float] = []
        scripted = _install(monkeypatch, responses)
        adapter = _adapter(sleeps)
        total = 0
        for market in IPO_MARKETS:
            for status in IPO_STATUSES:
                total += len(adapter.fetch_ipo_calendar(market, status))
        assert len(scripted.requests) == 6  # 2 market × 3 status
        assert sleeps == [MIN_INTERVAL_S] * 5  # 串行、相邻请求守最短间隔
        assert total == 5  # 1 + 2 + 1 + 1
        assert scripted.queries() == [
            {"market": m, "status": s} for m in IPO_MARKETS for s in IPO_STATUSES
        ]

    def test_empty_item_returns_empty_list_not_error(self, monkeypatch):
        payload = _payload(BJ_UPCOMING)
        payload["data"]["item"] = []
        _install(monkeypatch, [(200, json.dumps(payload))])
        assert _adapter().fetch_ipo_calendar("bj", "upcoming") == []

    def test_missing_item_key_raises_instead_of_silent_empty(self, monkeypatch):
        payload = _payload()
        payload["data"].pop("item")
        _install(monkeypatch, [(200, json.dumps(payload))])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_ipo_calendar("sh_sz", "upcoming")
        assert "data.item" in str(excinfo.value)

    def test_data_null_raises(self, monkeypatch):
        payload = _payload()
        payload["data"] = None
        _install(monkeypatch, [(200, json.dumps(payload))])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_ipo_calendar("sh_sz", "upcoming")
        assert "缺 data" in str(excinfo.value)

    def test_echo_mismatch_rejected(self, monkeypatch):
        """响应回显 market/status 与请求不符 → 拒收（契约不符，不落错组）。"""
        payload = _payload()
        payload["data"]["status"] = "subscribable"
        _install(monkeypatch, [(200, json.dumps(payload))])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_ipo_calendar("sh_sz", "upcoming")
        assert "status=subscribable" in str(excinfo.value)
        payload = _payload()
        payload["data"]["market"] = "bj"
        _install(monkeypatch, [(200, json.dumps(payload))])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_ipo_calendar("sh_sz", "upcoming")
        assert "market=bj" in str(excinfo.value)

    @pytest.mark.parametrize(("market", "status"), [
        ("us", "upcoming"), ("sh_sz", "listed"), ("", ""),
    ])
    def test_unknown_params_rejected_before_any_request(
        self, monkeypatch, market, status
    ):
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("未知 market/status 不得发任何请求"),
        )
        with pytest.raises(FetchError):
            _adapter().fetch_ipo_calendar(market, status)


class TestErrorsReuseCoreBudget:
    """打新日历与三池/热榜共用 `_request` 的失败分派与两份有界退避预算。"""

    def test_rate_limited_backs_off_then_succeeds(self, monkeypatch):
        sleeps: list[float] = []
        limited = (429, json.dumps(_payload("rate_limited.json")))
        scripted = _install(monkeypatch, [
            limited,
            limited,
            (200, json.dumps(_payload())),
        ])
        rows = _adapter(sleeps).fetch_ipo_calendar("sh_sz", "upcoming")
        assert len(scripted.requests) == 3
        assert sleeps == [1.0, 2.0]
        assert len(rows) == 1

    def test_rate_limited_exhausts_all_three_retries_then_fails(self, monkeypatch):
        sleeps: list[float] = []
        limited = (429, json.dumps(_payload("rate_limited.json")))
        scripted = _install(monkeypatch, [limited] * (1 + len(RATE_LIMIT_BACKOFF_S)))
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_ipo_calendar("sh_sz", "upcoming")
        assert len(scripted.requests) == 4
        assert sleeps == list(RATE_LIMIT_BACKOFF_S)
        assert "用尽" in str(excinfo.value)

    def test_daily_limited_is_fatal_without_any_retry(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (429, json.dumps(_payload("daily_limited.json"))),
        ])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_ipo_calendar("sh_sz", "upcoming")
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert "daily_limited" in str(excinfo.value)
        assert fetch_failure_kind(excinfo.value) == "other"

    def test_caller_error_1003_is_not_retried(self, monkeypatch):
        """非法参数类 `1xxx` 属调用方可修复错误：不重试、不进入退避。"""
        sleeps: list[float] = []
        body = {"code": 1003, "message": "Invalid parameter: market must be sh_sz or bj",
                "request_id": "x", "data": None}
        scripted = _install(monkeypatch, [(200, json.dumps(body))])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_ipo_calendar("sh_sz", "upcoming")
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert "1003" in str(excinfo.value)

    def test_5xxx_retries_bounded_then_fails(self, monkeypatch):
        sleeps: list[float] = []
        body = {"code": 5001, "message": "internal", "request_id": "x", "data": None}
        failed = (500, json.dumps(body))
        scripted = _install(monkeypatch, [failed] * (1 + len(NETWORK_BACKOFF_S)))
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_ipo_calendar("sh_sz", "upcoming")
        assert len(scripted.requests) == 4
        assert sleeps == list(NETWORK_BACKOFF_S)
        assert "5001" in str(excinfo.value) and "用尽" in str(excinfo.value)

    def test_transport_error_retries_bounded_then_stays_connection_level(
        self, monkeypatch
    ):
        sleeps: list[float] = []
        scripted = _install(
            monkeypatch, [urllib.error.URLError("no route")] * (1 + len(NETWORK_BACKOFF_S))
        )
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_ipo_calendar("sh_sz", "upcoming")
        assert len(scripted.requests) == 4
        assert sleeps == list(NETWORK_BACKOFF_S)
        assert fetch_failure_kind(excinfo.value) == "connection"

    def test_missing_api_key_raises_before_any_request(self, monkeypatch, tmp_path):
        monkeypatch.delenv(fuyao_adapter.API_KEY_ENV, raising=False)
        monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("缺 Key 时不得发任何请求"),
        )
        with pytest.raises(FetchError) as excinfo:
            FuyaoAdapter(sleep=lambda _s: None).fetch_ipo_calendar("sh_sz", "upcoming")
        assert fuyao_adapter.API_KEY_ENV in str(excinfo.value)
        assert "配置错误" in str(excinfo.value)
