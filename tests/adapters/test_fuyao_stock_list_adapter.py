"""fuyao 股票清单适配器测试（issue #311，Spec #300 D2）：全离线、不触网。

fixture 来源：`tests/fixtures/fuyao/tickers_list.json` **按官方文档字段形状手写**
（`thscode/ticker/name/exchange/asset_type/currency/list_date/end_date/
last_trade_date/last_delivery_date`，`data={timestamp,item[]}`；字段面与 #302 报告
的单次快照一致），非真实响应录制、不含任何凭据。HTTP 层以 monkeypatch 替换
`urllib.request.urlopen`，等待以注入的 sleep 记录器断言（不读墙钟、不真睡）。
本套件不触 PG。
"""

import json
import urllib.error
import urllib.parse

import pytest

from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import (
    MIN_INTERVAL_S,
    NETWORK_BACKOFF_S,
    RATE_LIMIT_BACKOFF_S,
    TICKER_LIST_LIMIT,
    TICKERS_LIST_PATH,
    FuyaoAdapter,
    map_stock_list_items,
    stock_code_to_thscode,
    thscode_to_stock_code,
)
from qstock_core.domain.errors import FetchError
from tests.support.fixtures import fixtures

FIXTURES = fixtures("fuyao")
API_KEY = "test-api-key"
SNAPSHOT_TS = 1797732000  # tickers_list.json 的 data.timestamp（固定常量，不读时钟）


def _payload(name: str = "tickers_list.json") -> dict:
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


def _item(ticker, name=None, exchange=None, **extra) -> dict:
    code = ticker if isinstance(ticker, str) else ""
    item = {
        "thscode": extra.pop("thscode", f"{code}.{exchange}" if exchange else None),
        "ticker": ticker,
        "name": name,
        "exchange": exchange,
        "asset_type": "a-share",
        "currency": "CNY",
        "list_date": None,
        "end_date": None,
        "last_trade_date": None,
        "last_delivery_date": None,
    }
    item.update(extra)
    return item


def _page(items) -> str:
    return json.dumps({
        "code": 0,
        "message": "success",
        "request_id": "x",
        "data": {"timestamp": SNAPSHOT_TS, "item": items},
    })


class TestMapping:
    def test_fixture_maps_to_protocol_rows_only(self):
        mapped = map_stock_list_items(_payload()["data"]["item"])
        rows = mapped["rows"]
        assert len(rows) == 7
        assert mapped["skipped"] == 0
        assert all(set(row) == {"stock_code", "stock_name"} for row in rows)
        by_code = {r["stock_code"]: r["stock_name"] for r in rows}
        # 同花顺 name 是展示名，映射层原样透传（是否覆盖库内名称由写库层决策）
        assert by_code["600519"] == "XD贵州茅"
        assert by_code["688165"] == "埃夫特-U"
        assert by_code["920097"] == "N泓毅"
        assert by_code["000002"] == "万科Ａ"

    def test_list_date_and_lifecycle_fields_are_not_landed(self):
        """#311 Q2：list_date / end_date / last_trade_date 不落列、不进落库行。"""
        mapped = map_stock_list_items(_payload()["data"]["item"])
        for row in mapped["rows"]:
            assert "list_date" not in row
            assert "end_date" not in row
            assert "last_trade_date" not in row
            assert "last_delivery_date" not in row
            assert "thscode" not in row
            assert "exchange" not in row

    def test_thscode_stock_code_mapping_both_directions(self):
        assert thscode_to_stock_code("600519.SH") == "600519"
        assert thscode_to_stock_code("000001.SZ") == "000001"
        assert thscode_to_stock_code("920097.BJ") == "920097"
        assert thscode_to_stock_code(" 600519.sh ") == "600519"
        for bad in (
            "600519", "600519.HK", "60051.SH", "600519.SH.x",
            "ABCDEF.SH", "", "  ", None, 600519,
        ):
            assert thscode_to_stock_code(bad) is None, bad
        assert stock_code_to_thscode("920097", "BJ") == "920097.BJ"
        assert stock_code_to_thscode("600519", "sh") == "600519.SH"
        assert stock_code_to_thscode("60051", "SH") is None
        assert stock_code_to_thscode("600519", "HK") is None
        assert stock_code_to_thscode("", "SH") is None

    def test_missing_ticker_is_skipped_and_counted_not_faked(self):
        mapped = map_stock_list_items([
            _item("600000", "浦发银行", "SH"),
            {"name": "缺代码"},
            {"ticker": "   ", "name": "空白代码"},
            {"ticker": None, "name": "空代码"},
        ])
        assert [r["stock_code"] for r in mapped["rows"]] == ["600000"]
        assert mapped["skipped"] == 3
        assert mapped["reasons"]["missing_ticker"] == 3

    def test_invalid_ticker_is_skipped_not_zfilled(self):
        mapped = map_stock_list_items([
            _item("60051", "五位代码", "SH"),
            _item("60051A", "字母代码", "SH"),
            _item("600000", "浦发银行", "SH"),
        ])
        assert [r["stock_code"] for r in mapped["rows"]] == ["600000"]
        assert mapped["skipped"] == 2
        assert mapped["reasons"]["invalid_ticker"] == 2

    def test_thscode_disagreeing_with_ticker_is_skipped(self):
        """thscode ↔ ticker 不自洽的行不猜、不伪造：跳过并计数。"""
        mapped = map_stock_list_items([
            _item("600519", "贵州茅台", "SH", thscode="600520.SH"),
            _item("600519", "贵州茅台", "SH"),
        ])
        # 第一行被跳过，第二行正常落
        assert [r["stock_code"] for r in mapped["rows"]] == ["600519"]
        assert mapped["skipped"] == 1
        assert mapped["reasons"]["thscode_mismatch"] == 1

    def test_missing_or_blank_name_is_skipped(self):
        mapped = map_stock_list_items([
            _item("600000", None, "SH"),
            _item("600001", "  ", "SH"),
            _item("600002", "示例", "SH"),
        ])
        assert [r["stock_code"] for r in mapped["rows"]] == ["600002"]
        assert mapped["skipped"] == 2
        assert mapped["reasons"]["missing_name"] == 2

    def test_duplicate_ticker_keeps_first_and_counts_duplicate(self):
        mapped = map_stock_list_items([
            _item("600000", "浦发银行", "SH"),
            _item("600000", "浦发银行2", "SH"),
            _item("000001", "平安银行", "SZ"),
        ])
        assert [r["stock_code"] for r in mapped["rows"]] == ["600000", "000001"]
        assert mapped["rows"][0]["stock_name"] == "浦发银行"
        assert mapped["skipped"] == 1
        assert mapped["reasons"]["duplicate_ticker"] == 1

    def test_fixture_mapping_has_no_skipped_rows(self):
        mapped = map_stock_list_items(_payload()["data"]["item"])
        assert mapped["skipped"] == 0
        assert set(mapped["reasons"].values()) == {0}


class TestEndpointAndPagination:
    def test_request_params_path_and_header(self, monkeypatch):
        scripted = _install(monkeypatch, [(200, json.dumps(_payload()))])
        rows = _adapter().fetch_stock_list()
        assert len(rows) == 7
        assert len(scripted.requests) == 1
        url, headers = scripted.requests[0]
        assert url.startswith(fuyao_adapter.BASE_URL + TICKERS_LIST_PATH)
        assert TICKERS_LIST_PATH == "/api/meta/tickers/list"
        assert headers.get("X-api-key") == API_KEY
        query = scripted.queries()[0]
        assert query == {
            "asset_type": "a-share",
            "limit": str(TICKER_LIST_LIMIT),
            "offset": "0",
        }
        assert TICKER_LIST_LIMIT == 10000

    def test_short_page_stops_without_second_request(self, monkeypatch):
        """item.length < limit → 已取尽，不再发第 2 页请求。"""
        scripted = _install(monkeypatch, [(200, json.dumps(_payload()))])
        result = _adapter().fetch_stock_list_result()
        assert len(scripted.requests) == 1  # 再请求会触发脚本 AssertionError
        assert result["pages"] == 1
        assert result["snapshot_ts"] == SNAPSHOT_TS
        assert result["skipped"] == 0

    def test_full_page_loops_until_short_page(self, monkeypatch):
        sleeps: list[float] = []
        monkeypatch.setattr(fuyao_adapter, "TICKER_LIST_LIMIT", 2)
        scripted = _install(monkeypatch, [
            (200, _page([
                _item("600000", "浦发银行", "SH"),
                _item("000001", "平安银行", "SZ"),
            ])),
            (200, _page([_item("920097", "N泓毅", "BJ")])),
        ])
        adapter = _adapter(sleeps)
        result = adapter.fetch_stock_list_result()
        assert [r["stock_code"] for r in result["rows"]] == [
            "600000", "000001", "920097",
        ]
        assert len(scripted.requests) == 2
        assert [q["offset"] for q in scripted.queries()] == ["0", "2"]
        assert all(q["limit"] == "2" for q in scripted.queries())
        assert result["pages"] == 2
        assert sleeps == [MIN_INTERVAL_S]  # 分页之间同样守串行最短间隔

    def test_empty_item_returns_empty_list_not_error(self, monkeypatch):
        payload = _payload()
        payload["data"]["item"] = []
        _install(monkeypatch, [(200, json.dumps(payload))])
        result = _adapter().fetch_stock_list_result()
        assert result["rows"] == []
        assert result["pages"] == 1

    def test_all_rows_invalid_raises_instead_of_empty_success(self, monkeypatch):
        payload = _payload()
        payload["data"]["item"] = [{"name": "缺代码"}, {"ticker": "60051", "name": "坏码"}]
        _install(monkeypatch, [(200, json.dumps(payload))])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_stock_list()
        assert "全部" in str(excinfo.value)

    def test_missing_data_or_item_raises(self, monkeypatch):
        payload = _payload()
        payload["data"] = None
        _install(monkeypatch, [(200, json.dumps(payload))])
        with pytest.raises(FetchError):
            _adapter().fetch_stock_list()

        payload = _payload()
        payload["data"].pop("item")
        _install(monkeypatch, [(200, json.dumps(payload))])
        with pytest.raises(FetchError):
            _adapter().fetch_stock_list()

    def test_skipped_rows_are_reported_in_meta(self, monkeypatch):
        payload = _payload()
        payload["data"]["item"].append({"name": "缺代码"})
        _install(monkeypatch, [(200, json.dumps(payload))])
        result = _adapter().fetch_stock_list_result()
        assert len(result["rows"]) == 7
        assert result["skipped"] == 1
        assert result["reasons"]["missing_ticker"] == 1


class TestReusesCoreBudget:
    """复用 `_request` 的失败分派与两份有界退避预算（ADR 0024 未验证缺省，待验证）。"""

    def test_rate_limited_backs_off_then_succeeds(self, monkeypatch):
        sleeps: list[float] = []
        limited = (429, json.dumps(_payload("rate_limited.json")))
        scripted = _install(monkeypatch, [
            limited,
            (200, json.dumps(_payload())),
        ])
        rows = _adapter(sleeps).fetch_stock_list()
        assert len(scripted.requests) == 2
        assert sleeps == [RATE_LIMIT_BACKOFF_S[0]]
        assert len(rows) == 7

    def test_1002_is_fatal_without_retry(self, monkeypatch):
        sleeps: list[float] = []
        body = {"code": 1002, "message": "Invalid parameter: asset_type",
                "request_id": "x", "data": None}
        scripted = _install(monkeypatch, [(200, json.dumps(body))])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_stock_list()
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert "1002" in str(excinfo.value)

    def test_5xxx_retries_bounded_then_fails(self, monkeypatch):
        sleeps: list[float] = []
        body = {"code": 5001, "message": "internal", "request_id": "x", "data": None}
        failed = (500, json.dumps(body))
        scripted = _install(monkeypatch, [failed] * (1 + len(NETWORK_BACKOFF_S)))
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_stock_list()
        assert len(scripted.requests) == 4
        assert sleeps == list(NETWORK_BACKOFF_S)
        assert "用尽" in str(excinfo.value)

    def test_transport_error_keeps_connection_level_after_budget(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(
            monkeypatch, [urllib.error.URLError("no route")] * (1 + len(NETWORK_BACKOFF_S))
        )
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_stock_list()
        assert len(scripted.requests) == 4
        assert sleeps == list(NETWORK_BACKOFF_S)
        assert "传输错误" in str(excinfo.value)

    def test_missing_api_key_raises_before_any_request(self, monkeypatch, tmp_path):
        monkeypatch.delenv(fuyao_adapter.API_KEY_ENV, raising=False)
        monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("缺 Key 时不得发任何请求"),
        )
        with pytest.raises(FetchError) as excinfo:
            FuyaoAdapter(sleep=lambda _s: None).fetch_stock_list()
        assert fuyao_adapter.API_KEY_ENV in str(excinfo.value)
        assert "配置错误" in str(excinfo.value)
