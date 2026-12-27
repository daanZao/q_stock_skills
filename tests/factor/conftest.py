"""因子域测试套件夹具：固定日期常量，零 PG、零网络、不注入 DSN。

覆盖根 `tests/conftest.py` 的同名 autouse `_single_test_runner`：本套件不触 PG，
因此不连接维护库、不获取跨套件 PG runner 咨询锁（`_prepared_test_db` 不在本套件使用）。
"""
from __future__ import annotations

from collections.abc import Iterator

import pytest

FIXED_TRADE_DATE = "2012-01-04"
FIXED_REFERENCE_DATE = "2026-12-27"
FIXED_NOW_ISO = "2026-12-27T00:00:00+08:00"


def _forbid_connection(*args: object, **kwargs: object) -> None:
    raise AssertionError("tests/factor 禁止任何真实 PG / socket 网络连接")


@pytest.fixture(scope="session")
def _single_test_runner() -> str:
    """覆盖根 conftest 的 session autouse runner 锁：返回哨兵供门禁自证生效。"""
    return "factor_suite_no_pg_runner_lock"


@pytest.fixture(autouse=True)
def _factor_no_pg_or_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr("psycopg2.connect", _forbid_connection)
    monkeypatch.setattr("socket.socket.connect", _forbid_connection)
    monkeypatch.setattr("socket.create_connection", _forbid_connection)
    yield


@pytest.fixture
def factor_fixed_dates() -> dict[str, str]:
    return {
        "trade_date": FIXED_TRADE_DATE,
        "reference_date": FIXED_REFERENCE_DATE,
        "now_iso": FIXED_NOW_ISO,
    }
