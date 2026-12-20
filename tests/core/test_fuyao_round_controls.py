"""#309 收口补齐的两项 fuyao 限速配置：`Retry-After` 接线 + 单轮请求上限。

- **`Retry-After`（Spec #309 §6 保守节奏模板「有 Retry-After 按其等待但上限 30s」）**：
  `FuyaoRestClient._request` 在 `code=4001` 且 message 属限流（`rate_limited` / 缺失 /
  未知；`daily_limited` 仍立即致命、不等待）时，若响应头带 `Retry-After`（**数字秒**，
  非法/负值/空串忽略）则等 `min(值, retry_after_cap_s)` 后走**同一份**限流重试预算；
  无该头时等待序列与旧行为逐位相同（`(1,2,4)` 秒）。
- **`max_requests_per_round`（#327 票「fuyao 一套参数含单轮请求上限」）**：缺省 `None`
  = 不设内核硬上限（由各采集面自带的页数/批数上限约束）；设正整数时对**每次 HTTP
  请求尝试**（含重试）在客户端**实例内**计数，超限即抛不可重试的
  `FuyaoRoundRequestCapError`（`no_retry = True`）。

全离线：`fuyao.http_get_json` 由脚本替换（不触网、不真睡），sleep 注入记录器。
两项都是**未验证缺省 / 待验证**（上游从未返回过 `Retry-After`，见
`docs/research/2026-12-20-fuyao-rate-limit-probe.md` V1-d），本文件只钉接线行为。
"""

import urllib.error

import pytest

from qstock_core.domain.errors import FetchError
from qstock_core.runtime import fuyao

API_KEY = "test-api-key"
URL = "https://fuyao.aicubes.cn/api/a-share/special-data/limit-up-pool?page=1&size=1"


def _rate_limited(message: str = "rate_limited") -> tuple[int, dict]:
    return 429, {"code": 4001, "message": message, "request_id": "r", "data": None}


def _daily_limited() -> tuple[int, dict]:
    return _rate_limited(
        "User quota exceeded: daily_limited; 今日额度已达上限，请明日重试"
    )


def _ok() -> tuple[int, dict]:
    return 200, {"code": 0, "message": "success", "request_id": "r", "data": {}}


class _ScriptedHttp:
    """替换 `fuyao.http_get_json`：回放 (status, payload, headers) 或异常。"""

    def __init__(self, outcomes):
        self._outcomes = list(outcomes)
        self.calls = 0

    def __call__(self, url, headers, timeout):
        self.calls += 1
        if not self._outcomes:
            raise AssertionError("请求次数超出脚本预期")
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        status, payload, response_headers = outcome
        return status, payload, response_headers


def _install(monkeypatch, outcomes) -> _ScriptedHttp:
    scripted = _ScriptedHttp(outcomes)
    monkeypatch.setattr(fuyao, "http_get_json", scripted)
    return scripted


def _client(sleeps: list[float], **kwargs) -> "fuyao.FuyaoRestClient":
    return fuyao.FuyaoRestClient(api_key=API_KEY, sleep=sleeps.append, **kwargs)


class TestParseRetryAfter:
    @pytest.mark.parametrize(
        ("headers", "expected"),
        [
            ({"retry-after": "5"}, 5.0),
            ({"Retry-After": "7"}, 7.0),
            ({"retry-after": " 2.5 "}, 2.5),
            ({"retry-after": "0"}, 0.0),
            ({"retry-after": "-1"}, None),
            ({"retry-after": ""}, None),
            ({"retry-after": "  "}, None),
            ({"retry-after": "abc"}, None),
            ({"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}, None),  # HTTP-date 不解析
            ({"retry-after": "nan"}, None),
            ({"retry-after": "inf"}, None),
            ({"x-ratelimit-limit": "60"}, None),
            (None, None),
            ({}, None),
        ],
    )
    def test_numeric_seconds_only(self, headers, expected):
        assert fuyao.parse_retry_after_seconds(headers) == expected


class TestRetryAfterWiring:
    def test_retry_after_waits_then_shares_rate_budget(self, monkeypatch):
        """限流 4001 带 `Retry-After: 5` → 等 5s 后重试成功；同一份限流预算。"""
        sleeps: list[float] = []
        limited = (*_rate_limited(), {"retry-after": "5"})
        scripted = _install(monkeypatch, [limited, (*_ok(), {})])
        payload = _client(sleeps)._request(API_KEY, URL, context="page=1")
        assert payload["code"] == 0
        assert scripted.calls == 2
        assert sleeps == [5.0]

    def test_retry_after_capped_by_retry_after_cap_s(self, monkeypatch):
        """`Retry-After` 超过上限 → 只等 `retry_after_cap_s`（缺省 30s）。"""
        sleeps: list[float] = []
        limited = (*_rate_limited(), {"retry-after": "120"})
        _install(monkeypatch, [limited, (*_ok(), {})])
        _client(sleeps)._request(API_KEY, URL, context="page=1")
        assert sleeps == [30.0]
        assert fuyao.RETRY_AFTER_CAP_S == 30.0

        sleeps_custom: list[float] = []
        limited_custom = (*_rate_limited(), {"retry-after": "120"})
        custom = fuyao.FuyaoRateLimit(retry_after_cap_s=4.0)
        _install(monkeypatch, [limited_custom, (*_ok(), {})])
        _client(sleeps_custom, rate_limit=custom)._request(API_KEY, URL, context="page=1")
        assert sleeps_custom == [4.0]

    def test_retry_after_header_missing_keeps_backoff_sequence(self, monkeypatch):
        """无该头（或头非法/负值）→ 等 `(1,2,4)` 秒，与旧行为逐位相同。"""
        for header_value in ("", "abc", "-3"):
            sleeps: list[float] = []
            limited = (*_rate_limited(), {"retry-after": header_value})
            _install(monkeypatch, [limited, limited, (*_ok(), {})])
            _client(sleeps)._request(API_KEY, URL, context="page=1")
            assert sleeps == list(fuyao.RATE_LIMIT_BACKOFF_S[:2]) == [1.0, 2.0]

    def test_retry_after_uses_same_rate_budget_until_exhausted(self, monkeypatch):
        """每次都带 `Retry-After` 仍只享同一份 3 次限流预算（不会无限等）。"""
        sleeps: list[float] = []
        limited = (*_rate_limited(), {"retry-after": "5"})
        scripted = _install(monkeypatch, [limited] * (1 + len(fuyao.RATE_LIMIT_BACKOFF_S)))
        with pytest.raises(FetchError) as excinfo:
            _client(sleeps)._request(API_KEY, URL, context="page=1")
        assert not isinstance(excinfo.value, fuyao.FuyaoDailyLimitError)
        assert scripted.calls == 4
        assert sleeps == [5.0, 5.0, 5.0]
        assert "用尽" in str(excinfo.value)

    def test_daily_limited_with_retry_after_is_still_immediate_fatal(self, monkeypatch):
        """`daily_limited` 仍立即致命、零等待（不因带 `Retry-After` 就等）。"""
        sleeps: list[float] = []
        scripted = _install(
            monkeypatch, [(*_daily_limited(), {"retry-after": "5"})]
        )
        with pytest.raises(fuyao.FuyaoDailyLimitError) as excinfo:
            _client(sleeps)._request(API_KEY, URL, context="page=1")
        assert scripted.calls == 1
        assert sleeps == []
        assert excinfo.value.no_retry is True

    def test_retry_after_does_not_leak_to_next_request(self, monkeypatch):
        """第二次请求（全新 4001 无该头）重回缺省退避序列。"""
        sleeps: list[float] = []
        limited_with_header = (*_rate_limited(), {"retry-after": "5"})
        _install(
            monkeypatch,
            [
                limited_with_header, (*_ok(), {}),
                (*_rate_limited(), {}), (*_ok(), {}),
            ],
        )
        client = _client(sleeps)
        client._request(API_KEY, URL, context="page=1")
        client._request(API_KEY, URL, context="page=2")
        # 第一段：Retry-After 5s（等待后间隔已满足）；第二段：先补 0.5s 最短间隔，
        # 再按缺省限流退避 1.0s（无该头）
        assert sleeps == [5.0, 0.5, 1.0]


class TestMaxRequestsPerRound:
    def test_default_none_does_not_cap(self, monkeypatch):
        """缺省 `None`：不触发内核硬上限（由各采集面自带页数/批数上限约束）。"""
        assert fuyao.DEFAULT_RATE_LIMIT.max_requests_per_round is None
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [(*_ok(), {})] * 5)
        client = _client(sleeps)
        for index in range(5):
            assert client._request(API_KEY, URL, context=f"page={index}")["code"] == 0
        assert scripted.calls == 5

    def test_third_request_refused_when_cap_is_two(self, monkeypatch):
        """`max_requests_per_round=2`：第 3 次请求被拒、不可重试、不再发 HTTP。"""
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [(*_ok(), {})] * 3)
        cap_limit = fuyao.FuyaoRateLimit(max_requests_per_round=2)
        client = _client(sleeps, rate_limit=cap_limit)
        client._request(API_KEY, URL, context="page=1")
        client._request(API_KEY, URL, context="page=2")
        with pytest.raises(fuyao.FuyaoRoundRequestCapError) as excinfo:
            client._request(API_KEY, URL, context="page=3")
        assert scripted.calls == 2  # 第 3 次没有发出去
        assert excinfo.value.no_retry is True
        assert isinstance(excinfo.value, FetchError)
        assert "max_requests_per_round=2" in str(excinfo.value)
        # 客户端没再为首个被拒的请求睡最短间隔（拒发前不做等待）
        assert sleeps == [0.5]

    def test_cap_counts_retries_within_one_request(self, monkeypatch):
        """上限按**每次 HTTP 尝试**计（含重试）：一次限流重试烧掉 2 次尝试后即被拒。"""
        sleeps: list[float] = []
        scripted = _install(
            monkeypatch, [(*_rate_limited(), {}), (*_ok(), {})],
        )
        cap_limit = fuyao.FuyaoRateLimit(max_requests_per_round=2)
        client = _client(sleeps, rate_limit=cap_limit)
        assert client._request(API_KEY, URL, context="page=1")["code"] == 0
        assert scripted.calls == 2  # 首次 + 1 次限流重试 = 已到上限
        assert sleeps == [1.0]
        with pytest.raises(fuyao.FuyaoRoundRequestCapError):
            client._request(API_KEY, URL, context="page=2")
        assert scripted.calls == 2  # 计数是实例内累计（不是按单次 _request 重置）

    def test_counter_is_per_client_instance(self, monkeypatch):
        """计数挂在实例上：A 用尽上限，另一个实例 B 仍是完整预算。"""
        sleeps_a: list[float] = []
        _install(monkeypatch, [(*_ok(), {})] * 4)
        cap_limit = fuyao.FuyaoRateLimit(max_requests_per_round=2)
        client_a = _client(sleeps_a, rate_limit=cap_limit)
        client_a._request(API_KEY, URL, context="page=1")
        client_a._request(API_KEY, URL, context="page=2")
        with pytest.raises(fuyao.FuyaoRoundRequestCapError):
            client_a._request(API_KEY, URL, context="page=3")

        sleeps_b: list[float] = []
        scripted_b = _install(monkeypatch, [(*_ok(), {})] * 2)
        client_b = _client(sleeps_b, rate_limit=cap_limit)
        assert client_b._request(API_KEY, URL, context="page=1")["code"] == 0
        assert client_b._request(API_KEY, URL, context="page=2")["code"] == 0
        assert scripted_b.calls == 2


class TestHttpGetJsonCarriesHeaders:
    def test_returns_lowercased_response_headers(self, monkeypatch):
        """`http_get_json` 第三项带回响应头（名小写）；无 `headers` 属性的 fake → `{}`。"""

        class _Resp:
            status = 200
            headers = {"Retry-After": "7", "X-RateLimit-Limit": "60"}

            def read(self):
                return b'{"code": 0, "message": "success", "data": {}}'

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr(
            fuyao.urllib.request, "urlopen", lambda req, timeout=None: _Resp()
        )
        status, payload, headers = fuyao.http_get_json(URL, {}, 20.0)
        assert (status, payload["code"]) == (200, 0)
        assert headers == {"retry-after": "7", "x-ratelimit-limit": "60"}

        class _BareResp:
            status = 200

            def read(self):
                return b'{"code": 0, "message": "success", "data": {}}'

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr(
            fuyao.urllib.request, "urlopen", lambda req, timeout=None: _BareResp()
        )
        status, _payload, headers = fuyao.http_get_json(URL, {}, 20.0)
        assert (status, headers) == (200, {})

    def test_http_error_envelope_keeps_its_headers(self, monkeypatch):
        """HTTP 429 走 HTTPError 时仍带回该错误响应的头（`Retry-After` 就在错误响应上）。"""

        class _Err(urllib.error.HTTPError):
            def __init__(self):
                super().__init__(
                    URL, 429, "Too Many Requests", {"Retry-After": "12"}, None
                )
                self._body = b'{"code": 4001, "message": "rate_limited", "data": null}'

            def read(self):
                return self._body

        def _raise(req, timeout=None):
            raise _Err()

        monkeypatch.setattr(fuyao.urllib.request, "urlopen", _raise)
        status, payload, headers = fuyao.http_get_json(URL, {}, 20.0)
        assert (status, payload["code"]) == (429, 4001)
        assert headers["retry-after"] == "12"
