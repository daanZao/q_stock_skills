"""init_database 接缝测试：tool 函数层 + 真实 PG 测试库。

只断言外部行为：返回的自描述 JSON 与落库结果，不碰内部实现。
issue #8 起 init 默认带数据初始化，测试注入 fake 适配器（真实源库懒加载、
本环境未安装，缺省调用会让全部数据部分失败）。
"""

import psycopg2

from qstock_cli.tools_init import init_database

from tests.support.pg import reset_test_schema
from tests.support.fakes import FakeInitAdapter

LEGACY_TABLES = {
    "stock_daily",
    "stock_adjust_factor",
    "stock_daily_hfq",
    "stock_factor_state",
    "stock_adjustment_switch_state",
}

EXPECTED_TABLES = {
    "abnormal_monitor",
    "auction_snapshot",
    "stock_daily_raw",
    "stock_daily_qfq",
    "stock_qfq_event",
    "overseas_daily",
    "stock_minute60_raw",
    "stock_minute60_qfq",
    "stock_weekly_qfq",
    "qfq_backfill_commit",
    "market_snapshot",
    "market_indices",
    "market_boards",
    "zt_pool",
    "hot_pool",
    "ipo_calendar",
    "income_statement",
    "balance_sheet",
    "cash_flow_statement",
    "strong_stocks",
    "lhb_basic",
    "lhb_stock_detail",
    "lhb_stock_statistic",
    "lhb_yyb_capital",
    "lhb_yyb_most",
    "conclusions",
    "stock_list",
    "stock_notice",
    "stock_notice_cursor",
    "stock_notice_pool",
    "index_daily",
    "index_minute60",
    "sw_industry_class",
    "sw_industry_meta",
    "sw_board_valuation",
    "news_items",
    "collection_log",
    "consensus_forecast",
    "stock_fund_flow",
}


def test_missing_pg_dsn_returns_clear_error(monkeypatch):
    monkeypatch.delenv("PG_DSN", raising=False)
    result = init_database()
    assert result["status"] == "error"
    assert "PG_DSN" in result["error"]


def test_init_baostock_locked_returns_structured_error(pg_test):
    from qstock_core.runtime.baostock_errors import BaostockLocked

    class LockedAdapter(FakeInitAdapter):
        def fetch_stock_list(self):
            raise BaostockLocked("未持有有效的 baostock 租约")

    result = init_database(adapters=[LockedAdapter("baostock")])

    assert result["status"] == "error"
    assert result["error_kind"] == "baostock_locked"
    assert result["tool"] == "init_database"


def test_init_creates_all_tables(pg_test):
    reset_test_schema(pg_test)
    result = init_database(adapters=[FakeInitAdapter("fake")])
    assert result["status"] == "ok"

    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        actual = {row[0] for row in cur.fetchall()}
    conn.close()
    assert EXPECTED_TABLES <= actual
    assert actual.isdisjoint(LEGACY_TABLES)


def test_new_schema_active_tables_usable_and_legacy_absent(pg_test):
    reset_test_schema(pg_test)
    result = init_database(adapters=[FakeInitAdapter("fake")])
    assert result["status"] == "ok"
    assert LEGACY_TABLES.isdisjoint(result["tables"])

    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_daily_raw"
            " (stock_code, trade_date, close, source)"
            " VALUES ('600519', '20261013', 10.0, 'baostock')"
        )
        cur.execute(
            "INSERT INTO stock_daily_qfq"
            " (stock_code, trade_date, close, source, value_origin)"
            " VALUES ('600519', '20261013', 10.0, 'baostock', 'upstream_qfq')"
        )
        cur.execute(
            "INSERT INTO stock_qfq_event"
            " (stock_code, ex_date, fore_latest, event_factor, source)"
            " VALUES ('600519', '20261013', 1.0, 1.0, 'baostock')"
        )
        cur.execute(
            "INSERT INTO qfq_backfill_commit"
            " (run_id, stock_code, target_hash, rows, first_date, last_date)"
            " VALUES ('run-1', '600519', 'abc', 1, '20261013', '20261013')"
        )
        cur.execute("SELECT close FROM stock_daily_raw WHERE stock_code='600519'")
        assert cur.fetchone()[0] == 10.0
    conn.rollback()
    conn.close()


def test_init_is_idempotent(pg_test):
    first = init_database(adapters=[FakeInitAdapter("fake")])
    second = init_database(adapters=[FakeInitAdapter("fake")])
    assert first["status"] == "ok"
    assert second["status"] == "ok"


def test_init_output_is_self_describing(pg_test):
    result = init_database(adapters=[FakeInitAdapter("fake")])
    assert result["status"] == "ok"
    assert result["tool"] == "init_database"
    assert EXPECTED_TABLES <= set(result["tables"])
    assert LEGACY_TABLES.isdisjoint(result["tables"])
