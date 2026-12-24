"""按数据源独立限速配置的隔离测试（#327，D10 ①）：三源各一套参数、预算不共享。

拍板（#310 D10 / #309 §8）：baostock、妙想、fuyao **各一套独立限速参数、互不共享
预算**，不得把某一源的秒间隔/退避写成影响别源的全局常量。三个源各自的参数住在
自己的模块里：

| 源 | 参数所在 | 缺省（截至 2026-12-20） | 依据 |
| --- | --- | --- | --- |
| baostock | `baostock_throttle.ThrottlePolicy`（50–888 ms 区间节流）、`baostock_api.DEFAULT_RETRY_BACKOFF_S = 1.5`、`baostock_lease.WARN_AT/STOP_AT = 45,000/50,000`（本地自然日协议动作预算）、`baostock_breaker.ConnectionFailureBreaker(threshold=3)` | 长期安全性与 TPS 仍待验证 | ADR 0019 / #225 |
| 妙想 | `mx_quota.MxQuota`（`MX_DAILY_LIMIT` / `MX_DAILY_LIMIT_<SKILL>`，缺省 500/日） | 官方额度缺省（用户 2026-12-24 确认） | ADR 0005 / #416 |
| fuyao | `fuyao.FuyaoRateLimit`（`min_interval_s` / 两份退避 / `Retry-After` 上限） | 未验证缺省（用户 2026-12-19 决策） | ADR 0024 |

本文件只钉「共享状态的缺席」：fuyao 的限流退避/日额度致命不消耗 baostock 的日
预算、熔断计数或节流序列，不消耗妙想的日配额；反过来也一样；fuyao 的退避预算
挂在**客户端实例**上（不是模块/全局），第二个实例仍是完整预算。
全离线：HTTP 层由脚本替换，等待注入记录器（不触网、不真睡、不读墙钟）。
"""

from datetime import datetime, timezone

import pytest

from qstock_core.domain.errors import FetchError
from qstock_core.runtime import (
    baostock_api,
    baostock_breaker,
    baostock_lease,
    baostock_throttle,
    fallback,
    fuyao,
    mx_quota,
)

API_KEY = "test-api-key"
URL = "https://fuyao.aicubes.cn/api/a-share/special-data/limit-up-pool?page=1&size=1"
# 固定时刻（不读墙钟）：baostock 日预算与妙想配额都按自然日键计数
FIXED_NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
TODAY = "2026-12-20"


def _rate_limited(message: str = "rate_limited") -> tuple[int, dict]:
    return 429, {
        "code": 4001, "message": message, "request_id": "r", "data": None,
    }


def _daily_limited() -> tuple[int, dict]:
    return _rate_limited(
        "User quota exceeded: daily_limited; 今日额度已达上限，请明日重试"
    )


def _ok() -> tuple[int, dict]:
    return 200, {"code": 0, "message": "success", "request_id": "r", "data": {}}


class _ScriptedHttp:
    """替换 `fuyao.http_get_json` 的脚本回放；记录调用次数。"""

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
        if len(outcome) == 3:  # (status, payload, response_headers)
            return outcome
        status, payload = outcome
        return status, payload, {}


def _install(monkeypatch, outcomes) -> _ScriptedHttp:
    scripted = _ScriptedHttp(outcomes)
    monkeypatch.setattr(fuyao, "http_get_json", scripted)
    return scripted


def _client(sleeps: list[float], **kwargs) -> "fuyao.FuyaoRestClient":
    return fuyao.FuyaoRestClient(api_key=API_KEY, sleep=sleeps.append, **kwargs)


class TestOwnParameterSets:
    def test_fuyao_parameters_live_in_one_own_config_object(self):
        """fuyao 一套：秒间隔 + 限流/网络退避 + 单请求最坏次数 + Retry-After 上限。

        整组是未验证缺省（ADR 0024），这里钉的是「形状与归属」，不是「已验证安全」。
        """
        config = fuyao.DEFAULT_RATE_LIMIT
        assert config.source == "fuyao"
        assert config.min_interval_s == fuyao.MIN_INTERVAL_S == 0.5
        assert config.rate_limit_backoff_s == fuyao.RATE_LIMIT_BACKOFF_S == (1.0, 2.0, 4.0)
        assert config.network_backoff_s == fuyao.NETWORK_BACKOFF_S == (1.0, 2.0, 4.0)
        assert config.retry_after_cap_s == fuyao.RETRY_AFTER_CAP_S == 30.0
        # 单请求最坏尝试次数 = 首次 + 限流退避 3 + 网络退避 3（ADR 0024「单页最坏 7 次」）
        assert config.worst_case_attempts_per_request == 1 + 3 + 3 == 7

    def test_other_sources_keep_their_own_parameters(self):
        """baostock 与妙想的参数只住自己的模块，与 fuyao 无共用常量。"""
        fuyao_config = fuyao.DEFAULT_RATE_LIMIT
        policy = baostock_throttle.ThrottlePolicy.default()
        assert (policy.min_ms, policy.max_ms) == (50, 888)
        assert baostock_api.DEFAULT_RETRY_BACKOFF_S == 1.5
        assert baostock_api.DEFAULT_TIMEOUT_S == 60.0
        assert (baostock_lease.WARN_AT, baostock_lease.STOP_AT) == (45_000, 50_000)
        assert baostock_breaker.ConnectionFailureBreaker().threshold == 3
        assert mx_quota.DEFAULT_DAILY_LIMIT == 500

        # fuyao 的秒间隔/退避没有落进别源自己的参数集合（不是共享常量）
        assert fuyao_config.min_interval_s not in {
            baostock_throttle.DEFAULT_MIN_MS / 1000.0,
            baostock_throttle.DEFAULT_MAX_MS / 1000.0,
            baostock_api.DEFAULT_RETRY_BACKOFF_S,
            float(mx_quota.DEFAULT_DAILY_LIMIT),
        }
        # 跨源 fallback 的同源重试序列（±25% 抖动）也不是 fuyao 的任何一份退避
        assert tuple(fallback.RETRY_BACKOFF_S) not in (
            fuyao_config.rate_limit_backoff_s,
            fuyao_config.network_backoff_s,
        )

    def test_client_reads_its_injected_config_not_module_globals(self, monkeypatch):
        """客户端的间隔/退避只读注入的配置；改配置不改模块常量，反之亦然。"""
        sleeps: list[float] = []
        custom = fuyao.FuyaoRateLimit(
            min_interval_s=5.0,
            rate_limit_backoff_s=(0.25,),
            network_backoff_s=(0.5,),
        )
        _install(monkeypatch, [_rate_limited(), _ok(), _ok()])
        client = _client(sleeps, rate_limit=custom)
        client._request(API_KEY, URL, context="page=1")
        assert sleeps == [0.25]  # 用自定义退避档位，不是模块缺省的 1.0
        client._request(API_KEY, URL, context="page=2")
        assert sleeps == [0.25, 5.0]  # 相邻请求间隔也取自定义值
        assert fuyao.DEFAULT_RATE_LIMIT.min_interval_s == 0.5  # 模块缺省未被改
        assert fuyao.RATE_LIMIT_BACKOFF_S == (1.0, 2.0, 4.0)


class TestBudgetsAreNotShared:
    def test_fuyao_rate_backoff_budget_is_per_client_instance(self, monkeypatch):
        """退避预算挂在实例上：A 撞限烧完预算，B（另一实例）仍是完整预算。"""
        sleeps_a: list[float] = []
        _install(monkeypatch, [_rate_limited()] * 4)
        with _raises_fetch():
            _client(sleeps_a)._request(API_KEY, URL, context="page=1")
        assert sleeps_a == [1.0, 2.0, 4.0]  # A 的 3 档全烧完

        sleeps_b: list[float] = []
        scripted_b = _install(
            monkeypatch, [_rate_limited(), _rate_limited(), _rate_limited(), _ok()],
        )
        assert _client(sleeps_b)._request(API_KEY, URL, context="page=2")["code"] == 0
        assert scripted_b.calls == 4  # B 仍有完整的 3 次限流重试
        assert sleeps_b == [1.0, 2.0, 4.0]  # 未被 A 的耗尽传染

    def test_fuyao_backoff_does_not_shift_baostock_pacing(self, monkeypatch):
        """fuyao 撞限退避期间，baostock 的节流序列与预算计数一字不动。"""
        policy = baostock_throttle.ThrottlePolicy.default(seed=0)
        before = [policy.next_interval_s() for _ in range(3)]

        sleeps: list[float] = []
        _install(monkeypatch, [_rate_limited(), _rate_limited(), _ok()])
        _client(sleeps)._request(API_KEY, URL, context="page=1")

        after = [policy.next_interval_s() for _ in range(3)]
        # 与「fuyao 全程未发生」的对照序列逐位相等：没有共享 RNG / 共享节拍状态
        reference = baostock_throttle.ThrottlePolicy.default(seed=0)
        assert [s for s in before + after] == [
            reference.next_interval_s() for _ in range(6)
        ]
        assert all(0.05 <= s <= 0.888 for s in before + after)  # baostock 自己的区间
        # fuyao 只睡自己的两份预算档位，没有 baostock 的 1.5s 固定重试退避
        assert sleeps == [1.0, 2.0]
        assert baostock_api.DEFAULT_RETRY_BACKOFF_S not in sleeps

    def test_fuyao_activity_leaves_baostock_budget_and_mx_quota_untouched(
        self, monkeypatch, tmp_path
    ):
        """fuyao 退避与日额度致命都不消耗 baostock 日预算、熔断计数与妙想日配额。"""
        budget = baostock_lease.BaostockBudget(
            tmp_path / "baostock-budget.json", now=lambda: FIXED_NOW,
        )
        breaker = baostock_breaker.ConnectionFailureBreaker()
        quota = mx_quota.MxQuota(tmp_path / "quota.json", today=TODAY)

        sleeps: list[float] = []
        client = _client(sleeps)
        _install(monkeypatch, [_rate_limited(), _ok()])
        client._request(API_KEY, URL, context="page=1")
        _install(monkeypatch, [_daily_limited()])
        with _raises_fetch():
            client._request(API_KEY, URL, context="page=2")

        snapshot = budget.snapshot()
        assert snapshot["total"] == 0
        assert {action: snapshot[action] for action in baostock_lease.ACTIONS} == {
            action: 0 for action in baostock_lease.ACTIONS
        }
        assert breaker.failures == 0 and breaker.tripped is False
        assert quota.used("mx-data") == 0 and quota.is_exhausted("mx-data") is False
        assert quota.limit_for("mx-data") == mx_quota.DEFAULT_DAILY_LIMIT == 500

    def test_other_sources_activity_does_not_consume_fuyao_retry_budget(
        self, monkeypatch, tmp_path
    ):
        """反过来：baostock 记满动作、妙想记满配额，fuyao 仍是完整的两份预算。"""
        budget = baostock_lease.BaostockBudget(
            tmp_path / "baostock-budget.json", now=lambda: FIXED_NOW,
        )
        for action in baostock_lease.ACTIONS:
            budget.record(action)
        quota = mx_quota.MxQuota(tmp_path / "quota.json", today=TODAY)
        for _ in range(mx_quota.DEFAULT_DAILY_LIMIT):
            quota.record("mx-data")
        assert quota.is_exhausted("mx-data") is True

        sleeps: list[float] = []
        scripted = _install(
            monkeypatch, [_rate_limited()] * (1 + len(fuyao.RATE_LIMIT_BACKOFF_S)),
        )
        with _raises_fetch():
            _client(sleeps)._request(API_KEY, URL, context="page=1")
        assert scripted.calls == 1 + len(fuyao.RATE_LIMIT_BACKOFF_S) == 4
        assert sleeps == list(fuyao.RATE_LIMIT_BACKOFF_S) == [1.0, 2.0, 4.0]


def _raises_fetch():
    """`pytest.raises(FetchError)` 的薄包装（本文件只关心 FetchError 族）。"""
    import pytest

    return pytest.raises(FetchError)
