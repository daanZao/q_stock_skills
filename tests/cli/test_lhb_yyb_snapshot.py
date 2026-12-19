"""营业部两榜按交易日快照（ADR 0023）、与上交所解析修复的接缝测试。

覆盖：
- `dates.last_closed_trading_day`：盘中 / 收盘后 / 周末 / 跨长假
- `repository.replace_lhb_yyb_day`：写 trade_date+fetch_date、按交易日整体替换、
  子项失败（None）保留旧行、空列表清空
- `fetch_board_snapshot` 单日 lhb 写一份「最近已收盘交易日」快照
- `fetch_lhb_backfill` 整个运行只取一次 yyb 快照（ADR 0023 Q1=B）
"""

from datetime import datetime, timedelta, timezone

import psycopg2

from qstock_core.utils.dates import last_closed_trading_day
from qstock_cli.ddl import ensure_schema
from qstock_cli.repository import replace_lhb_yyb_day
from qstock_cli.tools_board import fetch_board_snapshot
from qstock_cli.tools_lhb import fetch_lhb_backfill

TZ8 = timezone(timedelta(hours=8))


def _init(dsn: str) -> psycopg2.extensions.connection:
    conn = psycopg2.connect(dsn)
    ensure_schema(conn)
    return conn


def _yyb_rows(*names: str) -> list[dict]:
    return [
        {"rank": i, "seat_name": name, "total_amount": float(i), "buy_amount": 1.0}
        for i, name in enumerate(names, 1)
    ]


def test_last_closed_trading_day_boundaries():
    # 交易日盘中（13:00，未收盘）→ 上一交易日
    assert last_closed_trading_day(datetime(2026, 12, 18, 13, 0, tzinfo=TZ8)) == "20261217"
    # 交易日 15:00 收盘线之后 → 当日
    assert last_closed_trading_day(datetime(2026, 12, 18, 15, 0, tzinfo=TZ8)) == "20261218"
    # 周末 → 上周五
    assert last_closed_trading_day(datetime(2026, 12, 19, 10, 0, tzinfo=TZ8)) == "20261218"
    # 国庆后首日盘中 → 节前最后一个交易日
    assert last_closed_trading_day(datetime(2026, 10, 8, 9, 35, tzinfo=TZ8)) == "20260930"


def test_replace_lhb_yyb_day_stamps_dates_and_replaces_whole_day(pg_test):
    conn = _init(pg_test)
    try:
        first = replace_lhb_yyb_day(
            conn, "20261217", "20261218", _yyb_rows("甲", "乙"), _yyb_rows("券商A")
        )
        assert first == 3
        # 同日重跑：席位集合变化 → 旧席位不残留；most=None 表示本次该榜未取到，保留旧行
        second = replace_lhb_yyb_day(
            conn, "20261217", "20261218", _yyb_rows("乙", "丙"), None
        )
        assert second == 2
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date, fetch_date, seat_name FROM lhb_yyb_capital"
            )
            assert set(cur.fetchall()) == {
                ("20261217", "20261218", "乙"),
                ("20261217", "20261218", "丙"),
            }
            cur.execute(
                "SELECT trade_date, fetch_date, seat_name FROM lhb_yyb_most"
            )
            assert cur.fetchall() == [("20261217", "20261218", "券商A")]
        # 另一交易日各自留一份（按 trade_date 分区，不互相覆盖）
        replace_lhb_yyb_day(conn, "20261216", "20261216", _yyb_rows("甲"), [])
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM lhb_yyb_capital")
            assert cur.fetchone()[0] == 3
    finally:
        conn.close()


class _YybFakeLhbAdapter:
    name = "yyb_fake"

    def fetch_lhb(self, trade_date):
        return {
            "lhb_basic": [{
                "trade_date": trade_date, "stock_code": "600302",
                "stock_name": "ST标准", "close_price": None,
                "change_percent": None, "turnover_rate": None,
                "lhb_reason": "一、涨幅偏离", "net_buy_amount": 0.0,
                "buy_amount": 1.0, "sell_amount": 2.0, "total_amount": 3.0,
            }],
            "lhb_stock_detail": [],
            "lhb_yyb_capital": _yyb_rows("机构专用"),
            "lhb_yyb_most": [{
                "rank": 1, "seat_name": "机构专用", "appear_count": 10,
                "buy_amount": 1.0e9, "buy_count": 5,
            }],
        }


def test_single_day_lhb_stamps_snapshot_trade_date_and_fetch_date(pg_test, monkeypatch):
    """单日路径：trade_date=抓取时刻最近已收盘交易日，fetch_date=实际抓取日。"""
    _init(pg_test).close()
    monkeypatch.setattr(
        "qstock_cli.tools_board.last_closed_trading_day", lambda: "20261217"
    )
    monkeypatch.setattr("qstock_cli.tools_board.today_str", lambda: "20261218")
    result = fetch_board_snapshot(
        trade_date="20261217", sections="lhb", adapters=[_YybFakeLhbAdapter()]
    )
    assert result["status"] == "ok"
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT trade_date, fetch_date, seat_name FROM lhb_yyb_capital")
            assert cur.fetchall() == [("20261217", "20261218", "机构专用")]
            cur.execute("SELECT trade_date, fetch_date FROM lhb_yyb_most")
            assert cur.fetchall() == [("20261217", "20261218")]
    finally:
        conn.close()


class _YybBackfillAdapter:
    name = "yyb_history_fake"

    def __init__(self):
        self.fetch_yyb_calls = 0

    def fetch_lhb(self, trade_date):
        return {
            "lhb_basic": [], "lhb_stock_detail": [],
            "lhb_yyb_capital": [], "lhb_yyb_most": [],
        }

    def fetch_yyb(self):
        self.fetch_yyb_calls += 1
        return {
            "lhb_yyb_capital": _yyb_rows("机构专用"),
            "lhb_yyb_most": [],
            "errors": [],
        }


def test_backfill_writes_yyb_snapshot_once(pg_test, monkeypatch):
    """回溯运行只取一次当前快照、写一个交易日（ADR 0023）；窗口内历史日无 yyb 行。"""
    _init(pg_test).close()
    monkeypatch.setattr(
        "qstock_cli.tools_lhb.last_closed_trading_day", lambda: "20261217"
    )
    monkeypatch.setattr("qstock_cli.tools_lhb.today_str", lambda: "20261218")
    adapter = _YybBackfillAdapter()
    result = fetch_lhb_backfill("20261020", "20261020", lhb_adapters=[adapter])
    assert result["status"] == "ok"
    assert adapter.fetch_yyb_calls == 1
    assert result["yyb"]["trade_date"] == "20261217"
    assert result["yyb"]["fetch_date"] == "20261218"
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date, fetch_date, seat_name FROM lhb_yyb_capital"
            )
            assert cur.fetchall() == [("20261217", "20261218", "机构专用")]
    finally:
        conn.close()
