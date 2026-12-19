"""coverage 必备清单口径 + sw-boards --valuation 单日估值入口（issue #274）。

覆盖：
- coverage 的板块 universe 取库内 `market_boards` 的申万 2021 双级码（801xxx），
  不再用旧 `sw_industry_meta` 种子 110xxx；`zt_pool`/`strong_stocks`/
  `sw_board_valuation` 三个逐日段按「有行或台账 ok/empty 即就绪」判定。
- `fetch_sw_board_valuation_day` 单日落 `sw_board_valuation` + 台账（缺省最近已收盘
  交易日、`sw_adapters` 可注入、未发布日 empty）。
- `sw-boards --valuation` 派发与 `--valuation --check` 互斥参数错误。
"""

import json

import psycopg2
from qstock_cli import scheduler
from qstock_cli.ddl import ensure_schema
from qstock_cli.tools_coverage import verify_history_coverage
from qstock_cli.tools_morning import fetch_sw_board_valuation_day
from tests.support.fakes import FakeSwBoardsAdapter, SW_VALUATION_ROWS

TARGET = "20261217"


def _conn(dsn: str):
    conn = psycopg2.connect(dsn)
    ensure_schema(conn)
    return conn


def _exec(dsn: str, sql: str, args: tuple = ()) -> None:
    conn = _conn(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


def _count(dsn: str, sql: str, args: tuple = ()) -> int:
    conn = _conn(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchone()[0]
    finally:
        conn.close()


def test_coverage_boards_universe_uses_recorded_801_codes(pg_test):
    _exec(
        pg_test,
        "INSERT INTO market_boards (trade_date, board_type, board_code,"
        " board_name, latest_price) VALUES (%s, %s, %s, %s, %s)",
        ("20240102", "industry_l1", "801010", "农林牧渔", 2491.17),
    )
    result = verify_history_coverage("20240102", "20240103")
    boards = result["sections"]["market_boards"]
    assert [b["code"] for b in boards] == ["801010"]  # 库内 801 码，不是旧 110xxx
    assert boards[0]["name"] == "农林牧渔"
    assert boards[0]["missing_days"] == ["20240103"]
    assert boards[0]["status"] == "gap"


def test_coverage_daily_sections_ready_by_rows_or_ledger(pg_test):
    _exec(
        pg_test,
        "INSERT INTO zt_pool (trade_date, pool_type, stock_code)"
        " VALUES (%s, 'limit_up', '600000')",
        ("20240102",),
    )
    _exec(
        pg_test,
        "INSERT INTO collection_log (trade_date, section, status)"
        " VALUES (%s, 'zt_pool', 'ok')",
        ("20240103",),
    )
    _exec(
        pg_test,
        "INSERT INTO collection_log (trade_date, section, status)"
        " VALUES (%s, 'sw_board_valuation', 'empty')",
        ("20240102",),
    )
    # strong_stocks：selfcalc_skip 的 empty 是"输入不完整跳过自算"，不是就绪
    _exec(
        pg_test,
        "INSERT INTO collection_log (trade_date, section, status, detail)"
        " VALUES (%s, 'strong_stocks', 'empty', %s)",
        ("20240102", "selfcalc_skip: {'zt_pool_days_missing': ['20240102']}"),
    )
    _exec(
        pg_test,
        "INSERT INTO collection_log (trade_date, section, status, detail)"
        " VALUES (%s, 'strong_stocks', 'empty', %s)",
        ("20240103", "selfcalc: 固定口径当日无命中"),
    )
    result = verify_history_coverage("20240102", "20240103")
    sections = result["sections"]
    for name in ("zt_pool", "strong_stocks", "sw_board_valuation"):
        assert len(sections[name]) == 2  # 每个交易日一条
    zt = {e["trade_date"]: e for e in sections["zt_pool"]}
    assert zt["20240102"]["rows"] == 1 and zt["20240102"]["status"] == "ok"
    assert zt["20240103"]["ledger_status"] == "ok" and zt["20240103"]["status"] == "ok"
    strong = {e["trade_date"]: e for e in sections["strong_stocks"]}
    assert strong["20240102"]["status"] == "gap"  # selfcalc_skip 不算就绪
    assert strong["20240103"]["status"] == "ok"  # 真无命中的 empty 算就绪
    valuation = {e["trade_date"]: e for e in sections["sw_board_valuation"]}
    assert valuation["20240102"]["status"] == "ok"
    assert valuation["20240102"]["ledger_status"] == "empty"
    assert valuation["20240103"]["status"] == "gap"


def test_coverage_sections_filter_and_unknown_section(pg_test):
    result = verify_history_coverage("20240102", "20240103", sections=["lhb"])
    assert set(result["sections"]) == {"lhb"}
    bad = verify_history_coverage("20240102", "20240103", sections=["nope"])
    assert bad["status"] == "error"
    assert "nope" in bad["error"]


def test_fetch_sw_board_valuation_day_writes_rows_and_ledger(pg_test):
    result = fetch_sw_board_valuation_day(
        TARGET, sw_adapters=[FakeSwBoardsAdapter()]
    )
    assert result["status"] == "ok"
    assert result["trade_date"] == TARGET
    assert result["rows"] == len(SW_VALUATION_ROWS)
    assert (
        _count(
            pg_test,
            "SELECT count(*) FROM sw_board_valuation WHERE trade_date = %s",
            (TARGET,),
        )
        == len(SW_VALUATION_ROWS)
    )
    assert (
        _count(
            pg_test,
            "SELECT count(*) FROM collection_log WHERE section ="
            " 'sw_board_valuation' AND trade_date = %s AND status = 'ok'",
            (TARGET,),
        )
        == 1
    )


def test_fetch_sw_board_valuation_day_defaults_to_last_closed_trading_day(
    pg_test, monkeypatch
):
    monkeypatch.setattr(
        "qstock_core.utils.dates.last_closed_trading_day", lambda: TARGET
    )
    result = fetch_sw_board_valuation_day(sw_adapters=[FakeSwBoardsAdapter()])
    assert result["trade_date"] == TARGET


def test_fetch_sw_board_valuation_day_empty_when_report_not_published(pg_test):
    result = fetch_sw_board_valuation_day(
        TARGET, sw_adapters=[FakeSwBoardsAdapter(analysis=[])]
    )
    assert result["status"] == "empty"
    assert result["empty_kind"] == "no_data_for_date"
    assert (
        _count(pg_test, "SELECT count(*) FROM sw_board_valuation") == 0
    )


def test_cli_sw_boards_valuation_dispatch_and_conflict(pg_test, capsys, monkeypatch):
    monkeypatch.setattr(
        "qstock_cli.tools_morning.fetch_sw_board_valuation_day",
        lambda date_arg=None: {
            "tool": "fetch_sw_board_valuation_day",
            "trade_date": date_arg or TARGET,
            "status": "ok",
            "rows": 3,
        },
    )
    rc = scheduler.main(
        ["sw-boards", "--valuation", "--date", TARGET], adapters=[]
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["job"] == "sw-boards" and out["mode"] == "valuation"
    assert out["trade_date"] == TARGET and out["rows"] == 3

    rc = scheduler.main(
        ["sw-boards", "--valuation", "--check", "--date", TARGET], adapters=[]
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert out["status"] == "error"
