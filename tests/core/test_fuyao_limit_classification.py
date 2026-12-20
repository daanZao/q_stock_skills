"""`code=4001` 的 `message` 判据（#327，D10 ③）：两种真实形态 + `rate_limited` 复核。

现役缺陷（2026-12-20 复核）：传输内核 `qstock_core.runtime.fuyao._request` 用
`msg == "daily_limited"` **精确等值**判日额度，而官方 SDK/CLI 用正则
`^User quota exceeded: daily_limited(?:;|$)`（一手：官方 TS CLI `client.ts`，见
`docs/research/2026-12-19-ths-hot-list-fuyao-api.md` §13/§489）——真实日额度响应带
`User quota exceeded: ` 前缀与 `;` 后缀（样例
`User quota exceeded: daily_limited; 今日额度已达上限，请明日重试`），精确等值命中不了，
会被当成「4001 未知 message」白烧 3 次退避重试而不是立即停轮。

本文件钉住：

- 裸词 `daily_limited` 与「前缀 + `;`/end」两种形态都命中 → `FuyaoDailyLimitError`
  立即致命、**零重试零等待**（`no_retry=True` 使上游 fallback 单次即弃）；
- `rate_limited`（裸词 / 前缀形态 / 未知 message）同法核对：**不进**日额度分支，
  仍走限流预算 `(1,2,4)` 秒最多 3 次重试；
- 边界形态（前缀后既非 `;` 也非 end、子串、大小写不符）不误判成日额度。

全离线：`fuyao.http_get_json` 由脚本替换（不触网、不真睡），sleep 注入记录器。
"""

import json

import pytest

from qstock_core.domain.errors import FetchError
from qstock_core.runtime import fuyao
from tests.support.fixtures import fixtures

FIXTURES = fixtures("fuyao")
API_KEY = "test-api-key"
URL = "https://fuyao.aicubes.cn/api/a-share/special-data/limit-up-pool?page=1&size=1"

# 真实形态（官方 TS CLI 正则 `^User quota exceeded: daily_limited(?:;|$)`）
PREFIXED_DAILY_LIMITED = (
    "User quota exceeded: daily_limited; 今日额度已达上限，请明日重试"
)


def _payload(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _ok_envelope() -> dict:
    return {"code": 0, "message": "success", "request_id": "r", "data": {"item": []}}


class _ScriptedHttp:
    """替换 `fuyao.http_get_json`：按脚本回放 (status, payload) 或异常。"""

    def __init__(self, outcomes):
        self._outcomes = list(outcomes)
        self.calls: list[tuple[str, dict, float]] = []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers), timeout))
        if not self._outcomes:
            raise AssertionError("请求次数超出脚本预期")
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        if len(outcome) == 3:  # (status, payload, response_headers)
            return outcome
        status, payload = outcome
        return status, payload, {}


def _client(sleeps: list[float], **kwargs) -> "fuyao.FuyaoRestClient":
    return fuyao.FuyaoRestClient(api_key=API_KEY, sleep=sleeps.append, **kwargs)


def _install(monkeypatch, outcomes) -> _ScriptedHttp:
    scripted = _ScriptedHttp(outcomes)
    monkeypatch.setattr(fuyao, "http_get_json", scripted)
    return scripted


class TestClassifyLimitMessage:
    """`fuyao.limit_message_kind(message)`：4001 的 message → 三档。"""

    @pytest.mark.parametrize(
        "message",
        [
            "daily_limited",  # 裸词（本仓库既有 fixture / 文档表格形态）
            "  daily_limited  ",  # 裸词（两端空白，strip 后等价）
            PREFIXED_DAILY_LIMITED,  # 官方真实样例：前缀 + `;` + 中文说明
            "User quota exceeded: daily_limited",  # 前缀 + end
            "User quota exceeded: daily_limited;",
        ],
    )
    def test_daily_limited_forms(self, message):
        assert fuyao.limit_message_kind(message) == "daily_limited"

    @pytest.mark.parametrize(
        "message",
        [
            "rate_limited",  # 裸词
            "User quota exceeded: rate_limited; 请求过快，请降低请求频率并退避重试",
            "User quota exceeded: rate_limited",
        ],
    )
    def test_rate_limited_forms(self, message):
        assert fuyao.limit_message_kind(message) == "rate_limited"

    @pytest.mark.parametrize(
        "message",
        [
            None,
            "",
            "   ",
            "something_else",
            "quota_daily_limited",  # 子串不命中（不是裸词、无前缀）
            "daily_limited_soft",  # 裸词后缀不同 → 不是 `daily_limited`
            "User quota exceeded: daily_limited extra",  # 前缀后既非 `;` 也非 end
            "user quota exceeded: daily_limited;",  # 大小写不符（官方正则区分大小写）
        ],
    )
    def test_other_messages_are_unknown(self, message):
        """未知/missing 走限流预算（官方「遇到其他限流提示请稍后重试」），不误判日额度。"""
        assert fuyao.limit_message_kind(message) == "unknown"


class TestDailyLimitedDispatch:
    @pytest.mark.parametrize(
        "fixture_name",
        ["daily_limited.json", "daily_limited_prefixed.json"],
    )
    def test_both_real_forms_are_fatal_without_any_retry(
        self, monkeypatch, fixture_name
    ):
        """两种真实形态：立即致命、只发 1 次请求、零等待、`no_retry` 置真。"""
        sleeps: list[float] = []
        scripted = _install(
            monkeypatch, [(429, _payload(fixture_name))],
        )
        with pytest.raises(fuyao.FuyaoDailyLimitError) as excinfo:
            _client(sleeps)._request(API_KEY, URL, context="page=1")
        assert len(scripted.calls) == 1  # 立即停本轮，不烧剩余重试
        assert sleeps == []  # 零退避
        assert "daily_limited" in str(excinfo.value)
        assert excinfo.value.no_retry is True  # 上游 fallback 单次即弃
        assert isinstance(excinfo.value, FetchError)

    def test_prefix_not_followed_by_semicolon_takes_rate_budget(self, monkeypatch):
        """边界：前缀后跟空格（不符合官方正则）→ 仍按限流预算退避，不误判日额度。"""
        sleeps: list[float] = []
        payload = {
            "code": 4001,
            "message": "User quota exceeded: daily_limited extra",
            "request_id": "x",
            "data": None,
        }
        scripted = _install(monkeypatch, [(429, payload)] * 4)
        with pytest.raises(FetchError) as excinfo:
            _client(sleeps)._request(API_KEY, URL, context="page=1")
        assert not isinstance(excinfo.value, fuyao.FuyaoDailyLimitError)
        assert len(scripted.calls) == 1 + len(fuyao.RATE_LIMIT_BACKOFF_S) == 4
        assert sleeps == list(fuyao.RATE_LIMIT_BACKOFF_S) == [1.0, 2.0, 4.0]
        assert "用尽" in str(excinfo.value)


class TestRateLimitedDispatch:
    @pytest.mark.parametrize(
        "fixture_name",
        ["rate_limited.json", "rate_limited_prefixed.json"],
    )
    def test_rate_limited_forms_back_off_then_succeed(self, monkeypatch, fixture_name):
        """`rate_limited`（裸词/前缀形态）同法核对：走限流预算退避，恢复后成功。"""
        sleeps: list[float] = []
        limited = (429, _payload(fixture_name))
        scripted = _install(
            monkeypatch, [limited, limited, (200, _ok_envelope())],
        )
        payload = _client(sleeps)._request(API_KEY, URL, context="page=1")
        assert payload["code"] == 0
        assert len(scripted.calls) == 3
        assert sleeps == list(fuyao.RATE_LIMIT_BACKOFF_S[:2]) == [1.0, 2.0]

    @pytest.mark.parametrize(
        "message",
        [None, "", "something_else", "User quota exceeded: rate_limited extra"],
    )
    def test_missing_or_unknown_message_shares_rate_budget(self, monkeypatch, message):
        """缺失/未知 message 与 `rate_limited` 同一份限流预算（官方「稍后重试」）。"""
        sleeps: list[float] = []
        payload = {"code": 4001, "message": message, "request_id": "x", "data": None}
        scripted = _install(
            monkeypatch, [(429, payload)] * (1 + len(fuyao.RATE_LIMIT_BACKOFF_S)),
        )
        with pytest.raises(FetchError) as excinfo:
            _client(sleeps)._request(API_KEY, URL, context="page=1")
        assert not isinstance(excinfo.value, fuyao.FuyaoDailyLimitError)
        assert len(scripted.calls) == 4
        assert sleeps == list(fuyao.RATE_LIMIT_BACKOFF_S)
