"""`market_indices` 的 fuyao 显式灾备开关（issue #314，ADR 0026 §5）测试。

覆盖：开关关闭零漂移、开启后指数截面降级成功（`volume_ratio=NULL` 响应+台账
同时披露、`trade_date` 取本地交易日历、本表无 `source` 列 → 每次降级写一行台账）、
连接级/致命失败分派、白名单外的 section 不降级、实时 section 历史防线不解除。
fake 注入 + 真实 PG 测试库；不触网。
"""

import json
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest

from qstock_cli import scheduler
from qstock_cli.adapters import fuyao_adapter
from qstock_cli.ddl import ensure_schema
from qstock_cli.fuyao_fallback import (
    MARKET_INDICES_UNSOURCED_FIELDS,
    degrade_market_indices,
)
from qstock_cli.tools_board import fetch_board_snapshot
from qstock_core.domain.errors import FetchError
from qstock_core.domain.indices import MAJOR_INDICES
from qstock_core.runtime.fallback import UPSTREAM_RETRY_ADVICE
from qstock_core.utils.dates import last_closed_trading_day

_TZ8 = timezone(timedelta(hours=8))


def _index_rows(trade_date: str) -> list[dict]:
    return [
        {
            "trade_date": trade_date,
            "index_code": code,
            "index_name": name,
            "latest_price": 3000.0,
            "change_percent": 0.5,
            "change_amount": 15.0,
            "volume": 1_000_000,
            "amount": 200_000.0,
            "amplitude": 1.2,
            "high": 3010.0,
            "low": 2990.0,
            "open": 2995.0,
            "pre_close": 2985.0,
            "volume_ratio": None,  # 上游无源 → NULL
        }
        for code, name in MAJOR_INDICES
    ]


class FailingIndicesAdapter:
    """主源（腾讯/新浪）fake：指数截面失败。"""

    def __init__(self, name="tencent", exc=None):
        self.name = name
        self._exc = exc or FetchError("tencent indices boom")
        self.calls: list[str] = []

    def fetch_indices(self, trade_date):
        self.calls.append(trade_date)
        raise self._exc

    def fetch_boards(self, trade_date):
        self.calls.append(f"boards:{trade_date}")
        raise FetchError("boards boom")


class FakeFuyao:
    instances: list["FakeFuyao"] = []
    exc: BaseException | None = None

    def __init__(self, *a, **k):
        self.calls: list[tuple] = []
        FakeFuyao.instances.append(self)

    def fetch_indices(self, trade_date):
        self.calls.append(("fetch_indices", trade_date))
        if FakeFuyao.exc is not None:
            raise FakeFuyao.exc
        return _index_rows(trade_date)


@pytest.fixture
def fuyao(monkeypatch):
    FakeFuyao.instances = []
    FakeFuyao.exc = None
    monkeypatch.setattr(fuyao_adapter, "FuyaoAdapter", FakeFuyao)
    return FakeFuyao


def _conn(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    return conn


def _indices_rows(pg_test):
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, index_code, volume_ratio, latest_price"
            " FROM market_indices ORDER BY index_code"
        )
        rows = cur.fetchall()
    conn.close()
    return rows


def _ledger(pg_test):
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, section, status, source, rows, error_kind, detail"
            " FROM collection_log ORDER BY id"
        )
        rows = cur.fetchall()
    conn.close()
    return rows


# ---------------------------------------------------------------- 零漂移
def test_switch_off_indices_failure_has_no_degrade(pg_test, fuyao):
    out = fetch_board_snapshot(
        sections=["indices"], adapters=[FailingIndicesAdapter()]
    )
    assert out["status"] == "error"
    entry = out["sections"]["indices"]
    assert entry["status"] == "error" and entry["error_kind"] == "fetch_failed"
    assert "degraded" not in entry and "fallback" not in entry
    assert "fallback" not in out["params"]
    assert fuyao.instances == []
    assert _indices_rows(pg_test) == []
    ledger = _ledger(pg_test)
    assert len(ledger) == 1
    assert ledger[0][1:5] == ("indices", "error", None, None)
    assert "fuyao" not in (ledger[0][6] or "")


# ---------------------------------------------------------------- 开启后降级
def test_switch_on_degrades_indices_with_volume_ratio_disclosure(pg_test, fuyao):
    out = fetch_board_snapshot(
        sections=["indices"], adapters=[FailingIndicesAdapter()], fallback="fuyao"
    )
    assert out["status"] == "ok"
    assert out["params"]["fallback"] == "fuyao"
    entry = out["sections"]["indices"]
    calendar_date = last_closed_trading_day()

    assert entry["status"] == "ok"
    assert entry["source"] == "fuyao"
    assert entry["degraded"] is True and entry["fallback"] == "fuyao"
    assert entry["rows"] == len(MAJOR_INDICES)
    # 响应披露：缺失字段 + window/本地日历 trade_date + 降级面
    assert entry["missing_fields"] == list(MARKET_INDICES_UNSOURCED_FIELDS)
    assert entry["disclosure"]["face"] == "market_indices"
    assert entry["disclosure"]["missing_fields"] == ["volume_ratio"]
    assert entry["trade_date"] == calendar_date
    assert entry["disclosure"]["trade_date"] == calendar_date
    # 主源明细仍列（fuyao 只在主源链全败后生效；单次请求、无自动重试）
    assert [a["source"] for a in entry["attempted_sources"]] == ["tencent"]
    assert fuyao.instances[0].calls == [("fetch_indices", calendar_date)]

    landed = _indices_rows(pg_test)
    assert len(landed) == len(MAJOR_INDICES)
    assert {r[0] for r in landed} == {calendar_date}  # trade_date 取本地交易日历
    assert all(r[2] is None for r in landed)  # volume_ratio 恒 NULL
    assert all(r[3] == 3000.0 for r in landed)

    # 本表无 source 列 → 每次降级写一行台账归因
    ledger = _ledger(pg_test)
    assert len(ledger) == 1
    trade_date, section, status, source, rows, error_kind, detail = ledger[0]
    assert (trade_date, section, status, source, rows, error_kind) == (
        calendar_date, "indices", "ok", "fuyao", len(MAJOR_INDICES), None
    )
    assert "fuyao_degrade=market_indices" in detail
    assert "volume_ratio" in detail and "NULL" in detail
    assert "本地交易日历" in detail


def test_switch_on_only_indices_section_degrades(pg_test, fuyao):
    """白名单只有 indices：boards 段即使同链全败也不降级、不请求 fuyao。"""
    out = fetch_board_snapshot(
        sections=["indices", "boards"],
        adapters=[FailingIndicesAdapter()],
        fallback="fuyao",
    )
    assert out["sections"]["indices"]["source"] == "fuyao"
    boards = out["sections"]["boards"]
    assert boards["status"] == "error"
    assert "degraded" not in boards
    assert len(fuyao.instances) == 1  # 只构造一次，只服务 indices
    assert len(fuyao.instances[0].calls) == 1


def test_switch_on_history_date_still_rejected_by_realtime_guard(pg_test, fuyao):
    """实时 section 的历史日期防线不解除（ADR 0007 §3）。"""
    out = fetch_board_snapshot(
        trade_date="20200102", sections=["indices"],
        adapters=[FailingIndicesAdapter()], fallback="fuyao",
    )
    entry = out["sections"]["indices"]
    assert entry["status"] == "error"
    assert entry["error_kind"] == "unsupported"
    assert entry["detail"] == "realtime_section_no_backfill"
    assert fuyao.instances == []
    assert _indices_rows(pg_test) == []


# ---------------------------------------------------------------- 失败分派
def test_switch_on_connection_failure_is_upstream_unreachable(pg_test, fuyao):
    import urllib.error

    exc = FetchError("fuyao 传输错误：boom（网络错误/5xx 退避重试已用尽）")
    exc.__cause__ = urllib.error.URLError("boom")
    FakeFuyao.exc = exc

    out = fetch_board_snapshot(
        sections=["indices"], adapters=[FailingIndicesAdapter()], fallback="fuyao"
    )
    entry = out["sections"]["indices"]
    assert entry["status"] == "error"
    assert entry["error_kind"] == "upstream_unreachable"
    assert entry["retry_advice"] == UPSTREAM_RETRY_ADVICE
    assert [a["source"] for a in entry["attempted_sources"]] == ["tencent", "fuyao"]
    assert _indices_rows(pg_test) == []
    detail = _ledger(pg_test)[0][6]
    assert "fuyao_degrade_failed" in detail and "kind=connection" in detail


def test_switch_on_daily_limited_is_fatal_no_rows(pg_test, fuyao):
    FakeFuyao.exc = FetchError(
        "fuyao 今日额度已达上限（HTTP 429 code=4001 daily_limited）："
        "停止自动重试，明日再试；indices trade_date=20261022"
    )
    out = fetch_board_snapshot(
        sections=["indices"], adapters=[FailingIndicesAdapter()], fallback="fuyao"
    )
    entry = out["sections"]["indices"]
    assert entry["error_kind"] == "fetch_failed"  # 致命档不重试、不伪造成功
    assert "daily_limited" in entry["error"]
    assert [a["attempts"] for a in entry["attempted_sources"] if a["source"] == "fuyao"] == [1]
    assert _indices_rows(pg_test) == []
    assert "daily_limited" in _ledger(pg_test)[0][6]


# ---------------------------------------------------------------- 本地交易日历
def test_degrade_trade_date_comes_from_local_calendar_not_timestamp(fuyao):
    """周六调用 → trade_date 取最近已收盘交易日（周五），不取响应时刻。"""
    saturday = datetime(2026, 10, 24, 10, 0, tzinfo=_TZ8)
    deg = degrade_market_indices(
        main_attempted=[{"source": "tencent", "failure_kind": "other", "error": "x"}],
        now=saturday, adapter=FakeFuyao(),
    )
    assert deg["trade_date"] == "20261023"
    assert {r["trade_date"] for r in deg["rows"]} == {"20261023"}
    assert all(r["volume_ratio"] is None for r in deg["rows"])
    assert deg["missing_fields"] == ["volume_ratio"]
    assert deg["disclosure"]["trade_date"] == "20261023"


def test_degrade_after_close_uses_same_day(fuyao):
    evening = datetime(2026, 10, 22, 16, 0, tzinfo=_TZ8)  # 周四 15:00 后
    deg = degrade_market_indices(main_attempted=[], now=evening, adapter=FakeFuyao())
    assert deg["trade_date"] == "20261022"


# ---------------------------------------------------------------- CLI
def test_cli_close_sections_and_fallback(pg_test, capsys, fuyao, monkeypatch):
    from qstock_core.utils.dates import last_closed_trading_day as real_lct

    closed = real_lct()
    monkeypatch.setattr("qstock_cli.tools_board.today_str", lambda: closed)
    monkeypatch.setattr("qstock_cli.tools_board.last_closed_trading_day", lambda: closed)
    rc = scheduler.main(
        ["close", "--sections", "indices", "--fallback", "fuyao"],
        adapters=[FailingIndicesAdapter()],
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert list(out["sections"]) == ["indices"]
    assert out["sections"]["indices"]["source"] == "fuyao"


def test_cli_close_default_sections_unchanged():
    """不传 --sections 时是 CLOSE_SECTIONS 全集：既有七段（#340/#341 起含竞价两段）
    + ADR 0029 / #356 的 snapshot / index_daily / stock_daily 三段
    + #425/#445（ADR 0039）的 index_minute60 非核心段（排在 stock_daily 之后）
    + #442 / ADR 0037 的 mx_consensus / mx_flow 两非核心段（排在 index_minute60 之后）。"""
    from qstock_cli.scheduler import CLOSE_SECTIONS

    assert CLOSE_SECTIONS == (
        "indices", "boards", "zt_pool", "auction_snapshot", "auction_opportunity",
        "strong_stocks", "lhb", "snapshot", "index_daily", "stock_daily",
        "index_minute60", "mx_consensus", "mx_flow",
    )
