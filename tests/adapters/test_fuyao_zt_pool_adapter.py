"""fuyao 官方 REST 涨停股票池适配器测试（issue #269，ADR 0024）：全离线、不触网。

fixture 来源：`tests/fixtures/fuyao/*.json` **手写自官方文档响应示例**
（`docs/api/a-share/limit-up-data.md` 响应示例与 `docs/api/README.md` 错误处理段
的 HTTP 429 + `code=4001` 信封），非真实响应录制——真实响应核对留 #272。
HTTP 层以 monkeypatch 替换 `urllib.request.urlopen`，等待以注入的 sleep 记录器
断言（不读墙钟、不真睡）。本套件不触 PG。
"""

import io
import json
import urllib.error
import urllib.parse

import pytest

from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import (
    MAX_PAGES,
    MIN_INTERVAL_S,
    NETWORK_BACKOFF_S,
    PAGE_SIZE,
    RATE_LIMIT_BACKOFF_S,
    FuyaoAdapter,
    date_ms,
    map_limit_up_pool_rows,
    normalize_limit_time,
)
from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.domain.fields import ZT_POOL_FIELDS
from tests.support.fixtures import fixtures

FIXTURES = fixtures("fuyao")
TODAY = "20261201"
TODAY_MS = 1796054400000  # 20261201 上海零点 = date_ms("20261201")（固定常量，不读时钟）
API_KEY = "test-api-key"


def _payload(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _pool_payload(*, pages: int = 1, total: int | None = None, page: int = 1) -> dict:
    """手写自官方响应示例的信封，按用例改写 pagination 元数据。"""
    payload = _payload("limit_up_pool.json")
    items = payload["data"]["item"]
    payload["data"]["pagination"] = {
        "total": len(items) if total is None else total,
        "pages": pages,
        "size": 50,
        "page": page,
    }
    return payload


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


def _http_error(status: int, body: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://fuyao.aicubes.cn/", status, "error", {}, io.BytesIO(body.encode("utf-8"))
    )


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

    # 便于断言：逐请求解析出的 query 参数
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
def _api_key_env(monkeypatch):
    """本文件默认给足 Key；缺 Key 用例自行 delenv 并钉死 env 文件定位。"""
    monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, API_KEY)
    monkeypatch.delenv("QSTOCK_ENV_FILE", raising=False)


def _adapter(sleeps: list[float] | None = None) -> FuyaoAdapter:
    return FuyaoAdapter(sleep=(sleeps if sleeps is not None else []).append)


class TestMapping:
    def test_maps_exactly_existing_16_columns(self):
        rows = map_limit_up_pool_rows(_payload("limit_up_pool.json")["data"]["item"])
        assert len(rows) == 2
        assert set(rows[0]) == set(ZT_POOL_FIELDS)  # 只产出既有 16 列，不加 #270 新列

    def test_first_row_field_values(self):
        row = map_limit_up_pool_rows(
            _payload("limit_up_pool.json")["data"]["item"]
        )[0]
        assert row["pool_type"] == "zt"
        assert row["stock_code"] == "603986"  # ticker（6 位纯代码，非 thscode）
        assert row["stock_name"] == "兆易创新"
        assert row["latest_price"] == pytest.approx(118.23)
        assert row["change_percent"] == pytest.approx(10.0008)  # 百分数原值直传
        assert row["limit_up_time"] == "093400"  # HH:MM → HHMMSS
        assert row["consecutive_boards"] == 2
        assert row["sealed_amount"] == pytest.approx(12345.678912)  # 元 ÷ 10000 → 万元
        assert row["reason_type"] == "存储芯片"

    def test_second_row_first_board_and_null_reason(self):
        row = map_limit_up_pool_rows(
            _payload("limit_up_pool.json")["data"]["item"]
        )[1]
        assert row["stock_code"] == "000555"
        assert row["consecutive_boards"] == 1
        assert row["limit_up_time"] == "145700"
        assert row["reason_type"] is None  # 上游 null → None
        assert row["sealed_amount"] == pytest.approx(6800.0)

    def test_upstream_absent_columns_are_null_not_zero(self):
        row = map_limit_up_pool_rows(
            _payload("limit_up_pool.json")["data"]["item"]
        )[0]
        for column in (
            "zt_price",
            "volume",
            "amount",
            "limit_up_type",
            "industry",
            "dt_price",
            "zb_info",
        ):
            assert row[column] is None, column

    def test_new_source_columns_are_not_landed(self):
        row = map_limit_up_pool_rows(
            _payload("limit_up_pool.json")["data"]["item"]
        )[0]
        for not_landed in ("is_st", "is_new", "max_sealed_amount",
                           "continue_day_text", "thscode"):
            assert not_landed not in row

    @pytest.mark.parametrize(
        ("raw", "want"),
        [
            ("09:34", "093400"),
            ("9:34", "093400"),
            ("14:57", "145700"),
            ("00:00", "000000"),
            ("09:34:05", "093405"),
            ("24:00", None),
            ("09:60", None),
            ("", None),
            (None, None),
            ("abc", None),
            (934, None),
        ],
    )
    def test_normalize_limit_time(self, raw, want):
        assert normalize_limit_time(raw) == want

    def test_date_ms_is_shanghai_midnight_ms(self):
        assert date_ms(TODAY) == TODAY_MS

    def test_missing_upstream_fields_map_to_none(self):
        (row,) = map_limit_up_pool_rows([{"ticker": "600000"}])
        assert row["latest_price"] is None
        assert row["change_percent"] is None
        assert row["consecutive_boards"] is None
        assert row["sealed_amount"] is None
        assert row["reason_type"] is None
        assert row["limit_up_time"] is None

    def test_missing_ticker_rejects_whole_day_instead_of_faking_key(self):
        """业务键不可伪造：缺 ticker 不得 zfill 成 000000，整日拒绝。"""
        with pytest.raises(FetchError):
            map_limit_up_pool_rows([{"ticker": "600000"}, {"name": "缺代码"}])
        with pytest.raises(FetchError):
            map_limit_up_pool_rows([{"ticker": "   "}])


class TestPagination:
    def test_walks_all_pages_with_serial_interval(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (200, json.dumps(_pool_payload(pages=3, page=1))),
            (200, json.dumps(_pool_payload(pages=3, page=2))),
            (200, json.dumps(_pool_payload(pages=3, page=3))),
        ])
        rows = _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 3
        assert [q["page"] for q in scripted.queries()] == ["1", "2", "3"]
        assert all(q["size"] == str(PAGE_SIZE) for q in scripted.queries())
        assert all(q["date_ms"] == str(TODAY_MS) for q in scripted.queries())
        assert sleeps == [MIN_INTERVAL_S, MIN_INTERVAL_S]  # 分页之间串行最短间隔
        assert len(rows) == 6  # 3 页 × 2 行
        assert {r["pool_type"] for r in rows} == {"zt"}

    def test_single_page_makes_one_request_without_waiting(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (200, json.dumps(_pool_payload(pages=1))),
        ])
        rows = _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert len(rows) == 2

    def test_request_headers_carry_api_key(self, monkeypatch):
        scripted = _install(monkeypatch, [
            (200, json.dumps(_pool_payload(pages=1))),
        ])
        _adapter().fetch_zt_pool(TODAY)
        url, headers = scripted.requests[0]
        assert headers.get("X-api-key") == API_KEY
        assert url.startswith(fuyao_adapter.BASE_URL + fuyao_adapter.LIMIT_UP_POOL_PATH)

    def test_pages_over_limit_raises_instead_of_truncating(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (200, json.dumps(_pool_payload(pages=MAX_PAGES + 1))),
        ])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert "上限" in str(excinfo.value)
        assert len(scripted.requests) == 1  # 立即报错，不静默截断也不继续翻页
        assert sleeps == []

    def test_missing_pagination_pages_raises(self, monkeypatch):
        payload = _pool_payload(pages=1)
        payload["data"].pop("pagination")
        _install(monkeypatch, [(200, json.dumps(payload))])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_zt_pool(TODAY)
        assert "pagination.pages" in str(excinfo.value)

    def test_empty_pool_returns_empty_list_not_error(self, monkeypatch):
        payload = _pool_payload(pages=1)
        payload["data"]["item"] = []
        payload["data"]["pagination"]["total"] = 0
        _install(monkeypatch, [(200, json.dumps(payload))])
        assert _adapter().fetch_zt_pool(TODAY) == []


class TestRateLimit:
    def test_rate_limited_backs_off_then_succeeds(self, monkeypatch):
        sleeps: list[float] = []
        limited = (429, json.dumps(_payload("rate_limited.json")))
        scripted = _install(monkeypatch, [
            limited,
            limited,
            (200, json.dumps(_pool_payload(pages=1))),
        ])
        rows = _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 3
        assert sleeps == [1.0, 2.0]  # 有界退避序列前两项，退避后不再叠加 0.5s 间隔
        assert len(rows) == 2

    def test_rate_limited_exhausts_all_three_retries_then_fails(self, monkeypatch):
        sleeps: list[float] = []
        limited = (429, json.dumps(_payload("rate_limited.json")))
        scripted = _install(monkeypatch, [limited, limited, limited, limited])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1 + len(RATE_LIMIT_BACKOFF_S) == 4
        assert sleeps == list(RATE_LIMIT_BACKOFF_S) == [1.0, 2.0, 4.0]
        assert "用尽" in str(excinfo.value)

    def test_daily_limited_is_fatal_without_any_retry(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (429, json.dumps(_payload("daily_limited.json"))),
        ])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1  # 立即停本轮，不烧剩余重试
        assert sleeps == []
        assert "daily_limited" in str(excinfo.value)
        assert fetch_failure_kind(excinfo.value) == "other"  # 非连接级

    @pytest.mark.parametrize("payload", [
        {"code": 4001, "message": None, "request_id": "x", "data": None},
        {"code": 4001, "request_id": "x", "data": None},
        {"code": 4001, "message": "", "request_id": "x", "data": None},
        {"code": 4001, "message": "something_else", "request_id": "x", "data": None},
    ])
    def test_missing_or_unknown_4001_message_retries_then_fails(self, monkeypatch, payload):
        """官方「遇到其他限流提示时…稍后重试」：缺失/未知 message 与 rate_limited 同一份预算。"""
        sleeps: list[float] = []
        limited = (429, json.dumps(payload))
        scripted = _install(monkeypatch, [limited] * (1 + len(RATE_LIMIT_BACKOFF_S)))
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1 + len(RATE_LIMIT_BACKOFF_S) == 4
        assert sleeps == list(RATE_LIMIT_BACKOFF_S)
        assert "4001" in str(excinfo.value) and "用尽" in str(excinfo.value)


class TestNonRetryableErrors:
    def test_2003_key_invalid_is_config_error_without_retry(self, monkeypatch):
        sleeps: list[float] = []
        body = {"code": 2003, "message": "permission denied", "request_id": "x",
                "data": None}
        scripted = _install(monkeypatch, [(403, json.dumps(body))])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert "配置错误" in str(excinfo.value)
        assert "2003" in str(excinfo.value)

    @pytest.mark.parametrize("code", [1002, 1003, 2001, 2002])
    def test_caller_fixable_codes_are_not_retried(self, monkeypatch, code):
        sleeps: list[float] = []
        body = {"code": code, "message": "bad param", "request_id": "x", "data": None}
        scripted = _install(monkeypatch, [(400, json.dumps(body))])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert str(code) in str(excinfo.value)

    def test_5xxx_retries_bounded_then_fails(self, monkeypatch):
        """官方：`5xxx` 可在有界次数内退避重试（2026-12-19 按官方错误处理逻辑改）。"""
        sleeps: list[float] = []
        body = {"code": 5001, "message": "internal", "request_id": "x", "data": None}
        failed = (500, json.dumps(body))
        scripted = _install(monkeypatch, [failed] * (1 + len(NETWORK_BACKOFF_S)))
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1 + len(NETWORK_BACKOFF_S) == 4
        assert sleeps == list(NETWORK_BACKOFF_S) == [1.0, 2.0, 4.0]
        assert "5001" in str(excinfo.value) and "用尽" in str(excinfo.value)

    def test_5xxx_then_success_recovers(self, monkeypatch):
        sleeps: list[float] = []
        body = {"code": 5002, "message": "bad gateway", "request_id": "x", "data": None}
        scripted = _install(monkeypatch, [
            (502, json.dumps(body)),
            (200, json.dumps(_pool_payload(pages=1))),
        ])
        rows = _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 2
        assert sleeps == [NETWORK_BACKOFF_S[0]]
        assert len(rows) == len(_payload("limit_up_pool.json")["data"]["item"])

    def test_business_error_with_http_200_is_failure(self, monkeypatch):
        body = {"code": 1003, "message": "size out of range", "request_id": "x",
                "data": None}
        bags = _install(monkeypatch, [(200, json.dumps(body))])
        with pytest.raises(FetchError):
            _adapter().fetch_zt_pool(TODAY)
        assert len(bags.requests) == 1

    def test_code_zero_with_non_200_status_is_failure(self, monkeypatch):
        _install(monkeypatch, [(201, json.dumps(_pool_payload(pages=1)))])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_zt_pool(TODAY)
        assert "非成功" in str(excinfo.value)

    def test_non_json_body_retries_as_network_error_then_fails(self, monkeypatch):
        """HTTP 200 而响应体非 JSON：2026-12-19 决策算网络错误，有界重试后报错。"""
        sleeps: list[float] = []
        html = (200, "<html>oops</html>")
        scripted = _install(monkeypatch, [html] * (1 + len(NETWORK_BACKOFF_S)))
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1 + len(NETWORK_BACKOFF_S)
        assert sleeps == list(NETWORK_BACKOFF_S)
        assert "JSON" in str(excinfo.value)

    def test_http_error_without_envelope_retries_as_network_error_then_fails(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(
            monkeypatch, [_http_error(502, "bad gateway")] * (1 + len(NETWORK_BACKOFF_S))
        )
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1 + len(NETWORK_BACKOFF_S)
        assert sleeps == list(NETWORK_BACKOFF_S)
        assert "502" in str(excinfo.value)

    def test_transport_error_retries_bounded_then_stays_connection_level(self, monkeypatch):
        """传输层失败：有界退避重试耗尽后仍按连接级故障分类（核心中止线语义不变）。"""
        sleeps: list[float] = []
        scripted = _install(
            monkeypatch, [urllib.error.URLError("no route")] * (1 + len(NETWORK_BACKOFF_S))
        )
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1 + len(NETWORK_BACKOFF_S)
        assert sleeps == list(NETWORK_BACKOFF_S)
        # 连接级故障 → 核心 section 中止线（上游不可达）语义，不被改写为业务错
        assert fetch_failure_kind(excinfo.value) == "connection"

    def test_network_budget_and_rate_limit_budget_are_independent(self, monkeypatch):
        """两份预算各 3 次：限流重试用尽后再用网络重试，之后成功 → 共 5 次请求。"""
        sleeps: list[float] = []
        limited = (429, json.dumps(_payload("rate_limited.json")))
        ok = (200, json.dumps(_pool_payload(pages=1)))
        scripted = _install(monkeypatch, [
            limited, limited, limited, urllib.error.URLError("no route"), ok,
        ])
        rows = _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 5
        assert sleeps == [*RATE_LIMIT_BACKOFF_S, NETWORK_BACKOFF_S[0]]
        assert len(rows) == len(_payload("limit_up_pool.json")["data"]["item"])

    def test_network_and_5xxx_share_one_budget(self, monkeypatch):
        """网络错误与 5xxx 共用一份 3 次预算（不是各 3 次）。"""
        sleeps: list[float] = []
        body = {"code": 5003, "message": "upstream", "request_id": "x", "data": None}
        scripted = _install(monkeypatch, [
            urllib.error.URLError("no route"),
            (500, json.dumps(body)),
            urllib.error.URLError("reset"),
            urllib.error.URLError("reset again"),
        ])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1 + len(NETWORK_BACKOFF_S) == 4
        assert sleeps == list(NETWORK_BACKOFF_S)
        assert "用尽" in str(excinfo.value)


class TestConfig:
    def test_missing_api_key_raises_before_any_request(self, monkeypatch, tmp_path):
        monkeypatch.delenv(fuyao_adapter.API_KEY_ENV, raising=False)
        # 钉死 env 文件定位到不存在的文件：避免本机仓库根 .env（若存在）渗入用例
        monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("缺 Key 时不得发任何请求"),
        )
        with pytest.raises(FetchError) as excinfo:
            FuyaoAdapter(sleep=lambda _s: None).fetch_zt_pool(TODAY)
        assert fuyao_adapter.API_KEY_ENV in str(excinfo.value)
        assert "配置错误" in str(excinfo.value)

    def test_invalid_trade_date_raises_before_any_request(self, monkeypatch):
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("非法交易日不得发任何请求"),
        )
        with pytest.raises(FetchError) as excinfo:
            FuyaoAdapter(sleep=lambda _s: None).fetch_zt_pool("2026-12-01")
        assert "交易日非法" in str(excinfo.value)

    def test_other_sections_are_unsupported(self):
        adapter = FuyaoAdapter()
        for call in (
            lambda: adapter.fetch_strong_stocks(TODAY),
            lambda: adapter.fetch_indices(TODAY),
            lambda: adapter.fetch_index_spot("000001"),
            lambda: adapter.fetch_boards(TODAY),
            lambda: adapter.fetch_lhb(TODAY),
        ):
            with pytest.raises(FetchError) as excinfo:
                call()
            assert excinfo.value.kind == "unsupported"


class TestProbe:
    def test_probe_single_minimal_request_is_reachable(self, monkeypatch):
        scripted = _install(monkeypatch, [
            (200, json.dumps(_pool_payload(pages=1))),
        ])
        result = fuyao_adapter.probe()
        assert result["reachable"] is True
        assert result["banned"] is False
        assert len(scripted.requests) == 1
        query = scripted.queries()[0]
        assert query["page"] == "1"
        assert query["size"] == "1"
        assert "date_ms" not in query  # 不读本地时钟，由服务端回退当前自然日
        assert scripted.requests[0][1].get("X-api-key") == API_KEY

    def test_probe_missing_key_is_unreachable_without_request(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.delenv(fuyao_adapter.API_KEY_ENV, raising=False)
        monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("缺 Key 时探针不得发任何请求"),
        )
        result = fuyao_adapter.probe()
        assert result["reachable"] is False
        assert result["banned"] is False
        assert fuyao_adapter.API_KEY_ENV in result["detail"]

    def test_probe_rate_limited_is_unreachable(self, monkeypatch):
        _install(monkeypatch, [(429, json.dumps(_payload("rate_limited.json")))])
        result = fuyao_adapter.probe()
        assert result["reachable"] is False
        assert result["banned"] is False
        assert "4001" in result["detail"]

    def test_probe_transport_error_is_unreachable(self, monkeypatch):
        _install(monkeypatch, [urllib.error.URLError("no route")])
        result = fuyao_adapter.probe()
        assert result["reachable"] is False
        assert result["banned"] is False
