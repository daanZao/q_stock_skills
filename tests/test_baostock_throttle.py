import pytest

from qstock_core.runtime.baostock_api import BaostockApi
from qstock_core.runtime.baostock_lease import BaostockBudget
from qstock_core.runtime.baostock_throttle import ThrottlePolicy


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class Result:
    fields = ["code"]
    error_code = "0"
    error_msg = ""

    def __init__(self):
        self.data = [["sz.002529"]]
        self.per_page_count = 1
        self.cur_row_num = 1
        self.cur_page_num = 1
        self.next_calls = 0

    def next(self):
        self.next_calls += 1
        if self.next_calls == 1:
            self.cur_page_num = 2
            self.per_page_count = 2
            return True
        return False

    def get_row_data(self):
        return ["sz.002529"]


class Client:
    def __init__(self, result):
        self.result = result
        self.logout_calls = 0

    def login(self):
        return Result()

    def logout(self):
        self.logout_calls += 1
        return Result()

    def query_history_k_data_plus(self, *args, **kwargs):
        return self.result


def test_fixed_interval_is_degenerate_random_policy():
    policy = ThrottlePolicy(min_ms=1500, max_ms=1500, seed=7)

    assert [policy.next_interval_s() for _ in range(3)] == [1.5, 1.5, 1.5]
    assert policy.to_dict()["min_ms"] == 1500
    assert policy.to_dict()["max_ms"] == 1500


def test_random_interval_uses_seed_and_documented_bounds():
    first = ThrottlePolicy(min_ms=50, max_ms=888, seed=11)
    second = ThrottlePolicy(min_ms=50, max_ms=888, seed=11)

    values = [first.next_interval_s() for _ in range(20)]

    assert values == [second.next_interval_s() for _ in range(20)]
    assert all(0.050 <= value <= 0.888 for value in values)


@pytest.mark.parametrize("min_ms,max_ms", [(0, 100), (100, 99), (-1, 100)])
def test_policy_rejects_invalid_bounds(min_ms, max_ms):
    with pytest.raises(ValueError):
        ThrottlePolicy(min_ms=min_ms, max_ms=max_ms, seed=1)


def test_protocol_actions_log_login_query_page_and_logout(tmp_path):
    clock = Clock()
    actions = []
    client = Client(Result())
    api = BaostockApi(
        client_factory=lambda: client,
        budget=BaostockBudget(tmp_path / "budget.json"),
        sleep=clock.sleep,
        clock=clock,
        throttle_policy=ThrottlePolicy(min_ms=1500, max_ms=1500, seed=1),
        action_observer=lambda action, wait_s: actions.append((action, wait_s)),
    )

    api.fetch_daily("sz.002529", "20261120", "20261201", fields="code", adjustflag="2")
    api.close()

    assert [action for action, _ in actions] == ["login", "query", "page", "logout"]
    assert [wait for _, wait in actions] == [0.0, 1.5, 1.5, 1.5]
    assert client.logout_calls == 1


def test_request_interval_override_is_restored(tmp_path):
    clock = Clock()
    actions = []
    result = Result()
    result.per_page_count = 2
    client = Client(result)
    api = BaostockApi(
        client_factory=lambda: client,
        budget=BaostockBudget(tmp_path / "budget.json"),
        sleep=clock.sleep,
        clock=clock,
        throttle_policy=ThrottlePolicy(min_ms=1500, max_ms=1500, seed=1),
        action_observer=lambda action, wait_s: actions.append((action, wait_s)),
    )

    api.query(
        lambda session: session.query_history_k_data_plus(),
        min_interval_s=3.0,
    )
    api.fetch_daily("sz.002529", "20261120", "20261201", fields="code", adjustflag="2")
    api.close()

    assert actions == [("login", 0.0), ("query", 3.0), ("query", 1.5), ("logout", 1.5)]
