"""fuyao 官方 REST 热榜当前榜适配器测试（issue #292，ADR 0025）：全离线、不触网。

fixture 来源：`tests/fixtures/fuyao/hot_stock_list.json` 与 `skyrocket_list.json`
**按 2026-12-19 一手调研（`docs/research/2026-12-19-ths-hot-list-fuyao-api.md` §3.1）
的实测字段形状手写**（current item 7 字段、`data={timestamp,item[]}`、无分页块），
非真实响应录制。HTTP 层以 monkeypatch 替换 `urllib.request.urlopen`，等待以注入的
sleep 记录器断言（不读墙钟、不真睡）。本套件不触 PG。
"""

import io
import json
import urllib.error
import urllib.parse

import pytest

from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import (
    HOT_LIST_LIMIT,
    HOT_LIST_PATHS,
    HOT_LIST_PERIOD,
    MIN_INTERVAL_S,
    NETWORK_BACKOFF_S,
    RATE_LIMIT_BACKOFF_S,
    FuyaoAdapter,
    map_hot_list_rows,
)
from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.domain.fields import HOT_POOL_FIELDS
from tests.support.fixtures import fixtures

FIXTURES = fixtures("fuyao")
API_KEY = "test-api-key"
SNAP_TS = 1797687097672  # hot_stock_list.json 的 data.timestamp（固定常量，不读时钟）


def _payload(name: str = "hot_stock_list.json") -> dict:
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


class TestMapping:
    def test_maps_exactly_all_8_columns(self):
        rows = map_hot_list_rows(_payload()["data"]["item"], "hot", SNAP_TS)
        assert len(rows) == 3
        assert set(rows[0]) == set(HOT_POOL_FIELDS)
        assert len(HOT_POOL_FIELDS) == 8

    def test_first_row_field_values(self):
        row = map_hot_list_rows(_payload()["data"]["item"], "hot", SNAP_TS)[0]
        assert row["list_type"] == "hot"
        assert row["stock_code"] == "600418"  # ticker（6 位纯代码，非 thscode）
        assert row["stock_name"] == "江淮汽车"
        assert row["rank"] == 1
        assert row["heat"] == "5592066"  # 上游原串 text，不转数值
        assert isinstance(row["heat"], str)
        assert row["rank_change"] == 4
        assert row["rank_trend"] == "up"
        assert row["snap_ts"] == SNAP_TS  # data.timestamp 原值（审计）

    def test_flat_and_down_rows(self):
        rows = map_hot_list_rows(_payload()["data"]["item"], "hot", SNAP_TS)
        assert rows[1]["rank_change"] == 0  # 名次差 0 保留（不误当缺失）
        assert rows[1]["rank_trend"] == "flat"
        assert rows[2]["rank_change"] == -2
        assert rows[2]["rank_trend"] == "down"
        assert rows[2]["stock_name"] == "ST示例"  # 热榜不做 ST 过滤，名称原样落库

    def test_skyrocket_null_rank_change_and_unknown_trend(self):
        rows = map_hot_list_rows(
            _payload("skyrocket_list.json")["data"]["item"], "skyrocket", SNAP_TS
        )
        assert {r["list_type"] for r in rows} == {"skyrocket"}
        assert rows[1]["rank_change"] is None  # 上游 null → None（不伪造 0）
        assert rows[1]["rank_trend"] == "unknown"

    def test_missing_upstream_fields_map_to_none(self):
        (row,) = map_hot_list_rows([{"ticker": "600000"}], "hot")
        assert row["stock_name"] is None
        assert row["rank"] is None
        assert row["heat"] is None
        assert row["rank_change"] is None
        assert row["rank_trend"] is None
        assert row["snap_ts"] is None
        (blank_heat,) = map_hot_list_rows(
            [{"ticker": "600001", "heat": "  ", "rank_trend": ""}], "hot")
        assert blank_heat["heat"] is None
        assert blank_heat["rank_trend"] is None

    def test_thscode_is_not_landed(self):
        row = map_hot_list_rows(_payload()["data"]["item"], "hot", SNAP_TS)[0]
        assert "thscode" not in row
        assert all(key in HOT_POOL_FIELDS for key in row)

    def test_missing_ticker_rejects_whole_list_instead_of_faking_key(self):
        """业务键不可伪造：缺 ticker 不得 zfill 成 000000，整榜拒绝。"""
        with pytest.raises(FetchError):
            map_hot_list_rows([{"ticker": "600000"}, {"name": "缺代码"}], "hot")
        with pytest.raises(FetchError):
            map_hot_list_rows([{"ticker": "   "}], "skyrocket")

    def test_unknown_list_type_rejected(self):
        with pytest.raises(ValueError):
            map_hot_list_rows([{"ticker": "600000"}], "bogus")


class TestEndpointsAndParams:
    @pytest.mark.parametrize(
        ("list_type", "fixture"),
        [("hot", "hot_stock_list.json"), ("skyrocket", "skyrocket_list.json")],
    )
    def test_each_list_hits_its_own_path_with_day_period_and_limit_100(
        self, monkeypatch, list_type, fixture
    ):
        scripted = _install(monkeypatch, [(200, json.dumps(_payload(fixture)))])
        rows = _adapter().fetch_hot_list(list_type)
        assert rows
        assert {r["list_type"] for r in rows} == {list_type}
        url, headers = scripted.requests[0]
        assert url.startswith(fuyao_adapter.BASE_URL + HOT_LIST_PATHS[list_type])
        assert headers.get("X-api-key") == API_KEY
        query = scripted.queries()[0]
        assert query["period"] == HOT_LIST_PERIOD == "day"
        assert query["limit"] == str(HOT_LIST_LIMIT) == "100"
        assert "page" not in query  # 无分页
        assert "date_ms" not in query

    def test_snap_ts_comes_from_data_timestamp_not_local_clock(self, monkeypatch):
        _install(monkeypatch, [(200, json.dumps(_payload()))])
        rows = _adapter().fetch_hot_list("hot")
        assert {r["snap_ts"] for r in rows} == {SNAP_TS}

    def test_two_lists_on_one_adapter_share_serial_interval(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (200, json.dumps(_payload("hot_stock_list.json"))),
            (200, json.dumps(_payload("skyrocket_list.json"))),
        ])
        adapter = _adapter(sleeps)
        adapter.fetch_hot_list("hot")
        adapter.fetch_hot_list("skyrocket")
        assert len(scripted.requests) == 2
        assert sleeps == [MIN_INTERVAL_S]  # 两榜之间同样守最短间隔
        assert urllib.parse.urlparse(scripted.requests[1][0]).path == (
            HOT_LIST_PATHS["skyrocket"]
        )

    def test_empty_item_returns_empty_list_not_error(self, monkeypatch):
        payload = _payload()
        payload["data"]["item"] = []
        _install(monkeypatch, [(200, json.dumps(payload))])
        assert _adapter().fetch_hot_list("hot") == []

    def test_missing_item_key_raises_instead_of_silent_empty(self, monkeypatch):
        """响应缺 data.item：报错不静默当空榜（空列表会触发删空当日快照）。"""
        payload = _payload()
        payload["data"].pop("item")
        _install(monkeypatch, [(200, json.dumps(payload))])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_hot_list("hot")
        assert "data.item" in str(excinfo.value)

    def test_data_null_raises(self, monkeypatch):
        payload = _payload()
        payload["data"] = None
        _install(monkeypatch, [(200, json.dumps(payload))])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_hot_list("hot")
        assert "缺 data" in str(excinfo.value)

    def test_unknown_fetch_list_type_rejected_before_request(self, monkeypatch):
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("未知热榜类型不得发任何请求"),
        )
        with pytest.raises(FetchError):
            _adapter().fetch_hot_list("bogus")

    def test_missing_ticker_in_response_rejects_whole_list(self, monkeypatch):
        payload = _payload()
        payload["data"]["item"] = [{"ticker": "600000"}, {"name": "缺代码"}]
        _install(monkeypatch, [(200, json.dumps(payload))])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_hot_list("hot")
        assert "缺 ticker" in str(excinfo.value)


class TestErrorsReuseCoreBudget:
    """热榜与三池共用 `_request` 的失败分派与两份有界退避预算（ADR 0024/0025）。"""

    def test_rate_limited_backs_off_then_succeeds(self, monkeypatch):
        sleeps: list[float] = []
        limited = (429, json.dumps(_payload("rate_limited.json")))
        scripted = _install(monkeypatch, [
            limited,
            limited,
            (200, json.dumps(_payload())),
        ])
        rows = _adapter(sleeps).fetch_hot_list("hot")
        assert len(scripted.requests) == 3
        assert sleeps == [1.0, 2.0]
        assert len(rows) == 3

    def test_rate_limited_exhausts_all_three_retries_then_fails(self, monkeypatch):
        sleeps: list[float] = []
        limited = (429, json.dumps(_payload("rate_limited.json")))
        scripted = _install(monkeypatch, [limited] * (1 + len(RATE_LIMIT_BACKOFF_S)))
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_hot_list("hot")
        assert len(scripted.requests) == 4
        assert sleeps == list(RATE_LIMIT_BACKOFF_S)
        assert "用尽" in str(excinfo.value)

    def test_daily_limited_is_fatal_without_any_retry(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (429, json.dumps(_payload("daily_limited.json"))),
        ])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_hot_list("hot")
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert "daily_limited" in str(excinfo.value)
        assert fetch_failure_kind(excinfo.value) == "other"

    def test_period_error_1002_is_not_retried(self, monkeypatch):
        """非法 period 的 1002 属调用方可修复错误：不重试、不进入退避。"""
        sleeps: list[float] = []
        body = {"code": 1002, "message": "Invalid parameter format: period must be day or hour",
                "request_id": "x", "data": None}
        scripted = _install(monkeypatch, [(200, json.dumps(body))])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_hot_list("hot")
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert "1002" in str(excinfo.value)

    def test_5xxx_retries_bounded_then_fails(self, monkeypatch):
        sleeps: list[float] = []
        body = {"code": 5001, "message": "internal", "request_id": "x", "data": None}
        failed = (500, json.dumps(body))
        scripted = _install(monkeypatch, [failed] * (1 + len(NETWORK_BACKOFF_S)))
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_hot_list("hot")
        assert len(scripted.requests) == 4
        assert sleeps == list(NETWORK_BACKOFF_S)
        assert "5001" in str(excinfo.value) and "用尽" in str(excinfo.value)

    def test_transport_error_retries_bounded_then_stays_connection_level(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(
            monkeypatch, [urllib.error.URLError("no route")] * (1 + len(NETWORK_BACKOFF_S))
        )
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_hot_list("hot")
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
            FuyaoAdapter(sleep=lambda _s: None).fetch_hot_list("hot")
        assert fuyao_adapter.API_KEY_ENV in str(excinfo.value)
        assert "配置错误" in str(excinfo.value)
