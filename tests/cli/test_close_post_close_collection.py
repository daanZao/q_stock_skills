"""收盘后批整合 snapshot / index_daily / stock_daily（ADR 0029，issue #356）。

接缝：CLI `scheduler.main(["close", ...])`、核心 `fetch_board_snapshot(close_eod=True)`、
`tools_morning.fetch_morning_batch`；fake 适配器注入 + 真实隔离 PG（零网络）。
"""

import json

import psycopg2
import pytest

from qstock_cli import scheduler, tools_board, tools_morning
from qstock_cli.ddl import ensure_schema
from qstock_core.domain.errors import FetchError
from tests.support.fakes import (
    FakeBoardAdapter,
    FakeInitAdapter,
    FakeSnapshotAdapter,
    FakeStockDailyAdapter,
    FakeSwBoardsAdapter,
)

DAY = "20261016"   # 周五交易日
PREV = "20261015"  # 前一交易日


@pytest.fixture
def pg_ready(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()
    return pg_test


@pytest.fixture(autouse=True)
def _fixed_clock(monkeypatch):
    """固定 close 时钟：DAY 已收盘、DAY 是交易日（避免墙钟门禁漂移）。"""
    monkeypatch.setattr(tools_board, "today_str", lambda: DAY)
    monkeypatch.setattr(tools_board, "last_closed_trading_day", lambda: DAY)
    monkeypatch.setattr(tools_board, "is_trading_day", lambda _day: True)


def _run(capsys, argv, **kwargs):
    rc = scheduler.main(argv, **kwargs)
    return rc, json.loads(capsys.readouterr().out)


def _snapshot_adapters(trade_date=DAY):
    return [FakeSnapshotAdapter("fake_snapshot", trade_date=trade_date)]


def _index_row(trade_date=DAY) -> dict:
    return {
        "trade_date": trade_date, "open": 1.0, "high": 1.2, "low": 0.9,
        "close": 1.1, "volume": 1000, "amount": 1100.0, "amplitude": None,
        "change_percent": 0.5, "change_amount": None, "turnover_rate": None,
    }


def _index_adapters(trade_date=DAY):
    return [FakeInitAdapter("fake_index", index_rows=[_index_row(trade_date)])]


def _raw_row(trade_date=DAY, stock_code="600519") -> dict:
    return {
        "stock_code": stock_code, "trade_date": trade_date,
        "open": 1700.0, "high": 1720.0, "low": 1690.0, "close": 1710.0,
        "volume": 3000000, "amount": 513000.0,
        "amplitude": None, "change_percent": 0.59, "change_amount": None,
        "turnover_rate": 0.24, "tradestatus": 1, "adj": "none",
    }


def _ledger(pg_test, section=None):
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            sql = (
                "SELECT id, trade_date, section, status, source, rows, error_kind, detail"
                " FROM collection_log"
            )
            args = ()
            if section is not None:
                sql += " WHERE section=%s"
                args = (section,)
            sql += " ORDER BY id"
            cur.execute(sql, args)
            return [
                dict(zip(
                    ("id", "trade_date", "section", "status", "source",
                     "rows", "error_kind", "detail"),
                    row,
                ))
                for row in cur.fetchall()
            ]
    finally:
        conn.close()


def _count(pg_test, table, trade_date=DAY):
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT count(*) FROM {table} WHERE trade_date=%s", (trade_date,)
            )
            return cur.fetchone()[0]
    finally:
        conn.close()


# ---------------------------------------------------------------- 单次 close 整合


def test_close_fills_snapshot_index_daily_and_stock_daily(pg_ready, capsys):
    stock = FakeStockDailyAdapter(rows=[_raw_row()])
    rc, out = _run(
        capsys,
        ["close", "--sections", "stock_daily,strong_stocks,index_daily,snapshot"],
        adapters=[FakeBoardAdapter("fake")],
        snapshot_adapters=_snapshot_adapters(),
        index_adapters=_index_adapters(),
        stock_daily_adapter=stock,
    )

    assert rc == 0
    assert out["status"] == "ok"
    assert out["failed_sections"] == []
    # 内部顺序：stock_daily（raw+qfq）→ strong_stocks → 其余 section（保持传入顺序）
    assert list(out["sections"]) == [
        "stock_daily", "strong_stocks", "index_daily", "snapshot",
    ]
    assert out["sections"]["stock_daily"]["status"] == "ok"
    assert out["sections"]["stock_daily"]["rows"] == 1
    assert out["sections"]["snapshot"]["status"] == "ok"
    assert out["sections"]["snapshot"]["rows"] > 0
    assert out["sections"]["index_daily"]["status"] == "ok"
    assert out["sections"]["index_daily"]["rows"] == 9

    # 业务表：12 张表中的三块新面（snapshot / index_daily / raw / qfq）落库
    assert _count(pg_ready, "market_snapshot") > 0
    assert _count(pg_ready, "index_daily") == 9
    assert _count(pg_ready, "stock_daily_raw") == 1
    assert _count(pg_ready, "stock_daily_qfq") == 1

    # 台账：新增面各自落账；stock_daily 的 raw 台账先于 strong_stocks 台账（顺序证据）
    snapshot_logs = _ledger(pg_ready, "market_snapshot")
    assert snapshot_logs and snapshot_logs[-1]["status"] == "ok"
    assert snapshot_logs[-1]["source"] == "fake_snapshot"
    index_logs = _ledger(pg_ready, "index_daily")
    assert index_logs and index_logs[-1]["status"] == "ok"
    assert index_logs[-1]["rows"] == 9
    raw_id = _ledger(pg_ready, "stock_daily_raw")[-1]["id"]
    strong_id = _ledger(pg_ready, "strong_stocks")[-1]["id"]
    assert raw_id < strong_id
    assert _ledger(pg_ready, "stock_daily_qfq")


@pytest.mark.parametrize("section", ["snapshot", "index_daily", "stock_daily"])
def test_close_accepts_new_section_single_retry(pg_ready, capsys, section):
    kwargs = {
        "adapters": [FakeBoardAdapter("fake")],
        "snapshot_adapters": _snapshot_adapters(),
        "index_adapters": _index_adapters(),
        "stock_daily_adapter": FakeStockDailyAdapter(rows=[_raw_row()]),
    }
    rc, out = _run(
        capsys, ["close", "--sections", section], **kwargs
    )
    assert rc == 0
    assert out["status"] == "ok"
    assert out["failed_sections"] == []
    assert set(out["sections"]) == {section}
    assert out["sections"][section]["status"] == "ok"


# ---------------------------------------------------------------- 共享当日守卫


def test_close_rerun_skips_stock_daily_with_zero_baostock_requests(
    pg_ready, capsys
):
    first = FakeStockDailyAdapter(rows=[_raw_row()])
    rc1, out1 = _run(
        capsys, ["close", "--sections", "stock_daily"],
        adapters=[FakeBoardAdapter("fake")],
        stock_daily_adapter=first,
    )
    assert rc1 == 0
    assert out1["sections"]["stock_daily"]["status"] == "ok"
    assert first.calls  # 首轮真实调用 raw / qfq

    second = FakeStockDailyAdapter(rows=[_raw_row()])
    rc2, out2 = _run(
        capsys, ["close", "--sections", "stock_daily"],
        adapters=[FakeBoardAdapter("fake")],
        stock_daily_adapter=second,
    )
    assert rc2 == 0
    sec = out2["sections"]["stock_daily"]
    assert sec["status"] == "skipped"
    assert sec["rows"] == 0
    assert sec["skip_detail"]["skip"] is True
    assert "skip" in sec["detail"]
    assert second.calls == []  # 零 baostock 请求
    # 台账 skip 明细可审计（status=ok 词表内，detail 记 skip）
    skip_log = _ledger(pg_ready, "stock_daily")[-1]
    assert skip_log["status"] == "ok"
    assert "skip" in skip_log["detail"]
    assert skip_log["trade_date"] == DAY
    # 业务表不重复写
    assert _count(pg_ready, "stock_daily_raw") == 1
    assert _count(pg_ready, "stock_daily_qfq") == 1


def test_morning_reuses_shared_guard_to_skip_stock_daily(pg_ready):
    first = FakeStockDailyAdapter(rows=[_raw_row()])
    out1 = tools_morning.fetch_morning_batch(
        trade_date=DAY, adapter=first,
        adapters=_index_adapters(),
        sw_adapters=[FakeSwBoardsAdapter()],
    )
    assert out1["status"] == "ok"
    assert first.calls
    assert out1["parts"]["stock_daily"]["status"] == "ok"

    second = FakeStockDailyAdapter(rows=[_raw_row()])
    index_second = FakeInitAdapter("fake_index", index_rows=[])
    out2 = tools_morning.fetch_morning_batch(
        trade_date=DAY, adapter=second,
        adapters=[index_second],
        sw_adapters=[FakeSwBoardsAdapter()],
    )
    assert out2["status"] == "ok"
    assert set(out2["parts"]) == {
        "stock_daily", "stock_daily_qfq", "index_daily", "sw_board_valuation",
    }
    assert out2["parts"]["stock_daily"]["status"] == "skipped"
    assert out2["parts"]["stock_daily_qfq"]["status"] == "skipped"
    assert out2["parts"]["stock_daily_qfq"]["requests"] == 0
    assert second.calls == []  # 次晨批不再重复抓取 raw/qfq
    assert index_second.calls == []  # 指数尾行已到目标日
    assert _count(pg_ready, "stock_daily_raw") == 1
    assert _count(pg_ready, "stock_daily_qfq") == 1
    skip_log = _ledger(pg_ready, "stock_daily")[-1]
    assert skip_log["status"] == "ok" and "skip" in skip_log["detail"]

def test_stock_daily_guard_retries_when_aggregate_ledger_not_ok(
    pg_ready, capsys
):
    """守卫细化：聚合台账最新行非 ok（如 qfq partial_error）时不跳过，允许单独重试。"""
    first = FakeStockDailyAdapter(rows=[_raw_row()])
    rc1, out1 = _run(
        capsys, ["close", "--sections", "stock_daily"],
        adapters=[FakeBoardAdapter("fake")],
        stock_daily_adapter=first,
    )
    assert rc1 == 0
    assert out1["sections"]["stock_daily"]["status"] == "ok"
    aggregate = _ledger(pg_ready, "stock_daily")[-1]
    assert aggregate["status"] == "ok"
    assert "stock_parts:" in aggregate["detail"]
    assert "stock_daily=ok" in aggregate["detail"]

    # 模拟上一轮 stock_daily 聚合失败（partial_error 落 error 台账）：守卫不得跳过
    conn = psycopg2.connect(pg_ready)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO collection_log"
                " (trade_date, section, status, error_kind, detail)"
                " VALUES (%s, 'stock_daily', 'error', 'fetch_failed',"
                " 'stock_parts: partial_error sim')",
                (DAY,),
            )
        conn.commit()
    finally:
        conn.close()

    second = FakeStockDailyAdapter(rows=[_raw_row()])
    rc2, out2 = _run(
        capsys, ["close", "--sections", "stock_daily"],
        adapters=[FakeBoardAdapter("fake")],
        stock_daily_adapter=second,
    )
    assert rc2 == 0
    assert out2["sections"]["stock_daily"]["status"] == "ok"
    assert second.calls  # 聚合台账非 ok → 真重试
    newest = _ledger(pg_ready, "stock_daily")[-1]
    assert newest["status"] == "ok" and "stock_parts:" in newest["detail"]


# ---------------------------------------------------------------- 失败语义与历史防线


def test_new_section_upstream_unreachable_does_not_trigger_batch_error(pg_ready):
    snapshot = FakeSnapshotAdapter(
        "tencent", fail_times=10,
        exc=FetchError("conn reset", kind="connection"),
    )
    result = fetch_result = tools_board.fetch_board_snapshot(
        trade_date=DAY, sections=["snapshot", "boards"], close_eod=True,
        adapters=[FakeBoardAdapter("fake")],
        snapshot_adapters=[snapshot],
    )
    assert result["status"] == "ok"  # 非核心新面失败不触发整批 error/fail-fast
    assert result["failed_sections"] == ["snapshot"]
    assert "error_kind" not in result
    sec = result["sections"]["snapshot"]
    assert sec["status"] == "error"
    assert sec["error_kind"] == "upstream_unreachable"
    assert result["sections"]["boards"]["status"] == "ok"
    assert _ledger(pg_ready, "market_snapshot")[-1]["status"] == "error"
    assert fetch_result is result


def test_core_section_upstream_unreachable_still_fails_fast(pg_ready):
    boards = FakeBoardAdapter(
        "fake", fail_sections=("boards",),
        exc=FetchError("conn reset", kind="connection"),
    )
    result = tools_board.fetch_board_snapshot(
        trade_date=DAY, sections=["boards", "snapshot"], close_eod=True,
        adapters=[boards],
        snapshot_adapters=_snapshot_adapters(),
    )
    assert result["status"] == "error"
    assert result["error_kind"] == "upstream_unreachable"
    assert result["failed_sections"] == ["boards"]
    assert result["sections"]["snapshot"]["status"] == "ok"


def test_close_historical_snapshot_rejected_unsupported_zero_upstream(
    pg_ready, monkeypatch
):
    snapshot = FakeSnapshotAdapter("fake_snapshot", trade_date=PREV)
    result = tools_board.fetch_board_snapshot(
        trade_date=PREV, sections=["snapshot"], close_eod=True,
        snapshot_adapters=[snapshot],
    )
    assert result["status"] == "error"
    assert result["error_kind"] == "unsupported"
    sec = result["sections"]["snapshot"]
    assert sec["status"] == "error"
    assert sec["error_kind"] == "unsupported"
    assert sec["detail"] == "realtime_section_no_backfill"
    assert snapshot.calls == 0
    logs = _ledger(pg_ready, "market_snapshot")
    assert logs and logs[-1]["trade_date"] == PREV
    assert logs[-1]["status"] == "error"
    assert logs[-1]["error_kind"] == "unsupported"


@pytest.mark.parametrize("section", ["index_daily", "stock_daily"])
def test_close_historical_kline_sections_rejected_unsupported_zero_upstream(
    pg_ready, section
):
    """ADR 0031 历史豁免仅 boards/indices：ADR 0029 新三段历史目标一律拒收。"""
    index_adapters = _index_adapters(PREV)
    stock = FakeStockDailyAdapter(rows=[_raw_row(PREV)])
    result = tools_board.fetch_board_snapshot(
        trade_date=PREV, sections=[section], close_eod=True,
        snapshot_adapters=_snapshot_adapters(PREV),
        index_adapters=index_adapters,
        stock_daily_adapter=stock,
    )
    assert result["status"] == "error"
    assert result["error_kind"] == "unsupported"
    sec = result["sections"][section]
    assert sec["status"] == "error"
    assert sec["error_kind"] == "unsupported"
    assert sec["detail"] == "realtime_section_no_backfill"
    assert stock.calls == []
    assert index_adapters[0].calls == []
    assert _count(pg_ready, "index_daily", PREV) == 0
    assert _count(pg_ready, "stock_daily_raw", PREV) == 0
    logs = _ledger(pg_ready, section)
    assert logs and logs[-1]["trade_date"] == PREV
    assert logs[-1]["status"] == "error"
    assert logs[-1]["error_kind"] == "unsupported"
