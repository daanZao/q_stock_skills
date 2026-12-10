"""公共内部消费者的 raw/qfq 固定口径迁移（issue #215）。"""

from datetime import date

import psycopg2
import pytest
from psycopg2.extras import execute_values

from qstock_mcp.dates import trading_day_window, trading_days_between
from qstock_mcp.ledger import record_collection
from qstock_mcp.tools_board import fetch_board_snapshot
from qstock_mcp.tools_coverage import verify_history_coverage
from qstock_mcp.tools_daily import query_daily_qfq
from qstock_mcp.tools_strong import compute_strong_rows
from qstock_mcp.tools_sw_board import query_sw_board_daily

END = "20261201"
TODAY = date.today().strftime("%Y%m%d")


def _conn(pg_test):
    return psycopg2.connect(pg_test)


def _seed_qfq(conn, code, days, closes, **today_overrides):
    rows = []
    for day, close in zip(days, closes):
        row = {
            "stock_code": code,
            "trade_date": day,
            "close": close,
            "change_percent": 1.0,
            "volume": 1000,
            "amount": 100.0,
            "turnover_rate": 2.0,
            "adjustflag": 2,
            "source": "fake",
            "value_origin": "local_reanchor",
        }
        if day == days[-1]:
            row.update(today_overrides)
        rows.append(row)
    cols = (
        "stock_code", "trade_date", "close", "change_percent", "volume", "amount",
        "turnover_rate", "adjustflag", "source", "value_origin", "adjustment_status",
    )
    execute_values(
        conn.cursor(),
        f"INSERT INTO stock_daily_qfq ({', '.join(cols)}) VALUES %s",
        [[row.get(col) for col in cols] for row in rows],
    )


def _seed_strong_input(conn, code="600001", **today_overrides):
    days = trading_days_between(*trading_day_window(60, END))
    _seed_qfq(conn, code, days, list(range(1, 61)), **today_overrides)
    conn.cursor().execute(
        "INSERT INTO stock_list (stock_code, stock_name, source) VALUES (%s, %s, 'fake')",
        (code, "固定口径股"),
    )
    for day in days[-10:]:
        record_collection(
            conn, trade_date=day, section="zt_pool", status="ok", source="ths", rows=0,
        )
    conn.commit()
    return days


def test_strong_public_entry_uses_reanchored_qfq_with_legacy_coexistence(pg_test):
    conn = _conn(pg_test)
    _seed_strong_input(
        conn,
        change_percent=2.5,
        volume=123456,
        amount=7890.5,
        turnover_rate=3.25,
        value_origin="raw_identity",
    )
    conn.cursor().execute(
        "INSERT INTO stock_daily (stock_code, trade_date, adj, close, change_percent,"
        " volume, amount, turnover_rate) VALUES"
        " ('600001', %s, 'qfq', 9999, -99, 1, 1, 1)",
        (END,),
    )
    conn.commit()

    rows = compute_strong_rows(conn, END)
    conn.close()

    assert rows is not None
    assert [(row["stock_code"], row["reason"]) for row in rows] == [
        ("600001", "60日新高")
    ]
    row = rows[0]
    assert row["latest_price"] == pytest.approx(60.0)
    assert row["change_percent"] == pytest.approx(2.5)
    assert row["volume"] == 123456
    assert row["amount"] == pytest.approx(7890.5)
    assert row["turnover_rate"] == pytest.approx(3.25)


def test_strong_section_discloses_pending_without_blocking_multi_zt_branch(pg_test):
    conn = _conn(pg_test)
    days = _seed_strong_input(conn)
    conn.cursor().execute(
        "UPDATE stock_daily_qfq SET adjustment_status='reanchor_pending'"
        " WHERE stock_code='600001' AND trade_date=%s",
        (days[-2],),
    )
    execute_values(
        conn.cursor(),
        "INSERT INTO zt_pool (trade_date, pool_type, stock_code, stock_name,"
        " consecutive_boards) VALUES %s",
        [(days[-2], "zt", "600001", "固定口径股", 1),
         (END, "zt", "600001", "固定口径股", 2)],
    )
    conn.commit()
    conn.close()

    result = fetch_board_snapshot(trade_date=END, sections=["strong_stocks"])

    section = result["sections"]["strong_stocks"]
    assert section["status"] == "ok"
    assert section["pending_codes"] == ["600001"]
    assert section["quarantined_codes"] == []
    conn = _conn(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT reason, consecutive_boards FROM strong_stocks"
            " WHERE trade_date=%s AND stock_code='600001'",
            (END,),
        )
        assert cur.fetchone() == ("多次涨停（近10日 2 次）", 2)
    conn.close()


def test_strong_mixed_window_exposes_no_qfq_price_but_keeps_valid_non_price_fields(pg_test):
    conn = _conn(pg_test)
    days = _seed_strong_input(conn, change_percent=4.5, volume=4567, amount=8765.0)
    conn.cursor().execute(
        "UPDATE stock_daily_qfq SET adjustflag=3 WHERE stock_code='600001'"
        " AND trade_date=%s",
        (days[-2],),
    )
    execute_values(
        conn.cursor(),
        "INSERT INTO zt_pool (trade_date, pool_type, stock_code, consecutive_boards)"
        " VALUES %s",
        [(days[-2], "zt", "600001", 1), (END, "zt", "600001", 2)],
    )
    conn.commit()
    conn.close()

    result = fetch_board_snapshot(trade_date=END, sections=["strong_stocks"])

    section = result["sections"]["strong_stocks"]
    assert section["quarantined_codes"] == ["600001"]
    assert section["pending_codes"] == []
    conn = _conn(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT latest_price, change_percent, volume, amount, reason"
            " FROM strong_stocks WHERE trade_date=%s AND stock_code='600001'",
            (END,),
        )
        row = cur.fetchone()
    conn.close()
    assert row[0] is None
    assert row[1:4] == (4.5, 4567, 8765.0)
    assert row[4] == "多次涨停（近10日 2 次）"


def test_sw_current_fallback_uses_qfq_non_price_fields_and_discloses_pending(pg_test):
    conn = _conn(pg_test)
    execute_values(
        conn.cursor(),
        "INSERT INTO sw_industry_meta (industry_code, name, level) VALUES %s",
        [("480000", "银行", 1)],
    )
    execute_values(
        conn.cursor(),
        "INSERT INTO sw_industry_class (source_system, stock_code, board_code,"
        " effective_date) VALUES %s",
        [("sw", "600001", "480100", "20200101"),
         ("sw", "600002", "480100", "20200101")],
    )
    _seed_qfq(conn, "600001", [TODAY], [10], change_percent=10.0, amount=100.0)
    _seed_qfq(
        conn, "600002", [TODAY], [20], change_percent=-5.0, amount=300.0,
        adjustment_status="reanchor_pending",
    )
    execute_values(
        conn.cursor(),
        "INSERT INTO stock_daily (stock_code, trade_date, adj, change_percent, amount)"
        " VALUES %s",
        [("600001", TODAY, "qfq", 99.0, 9999.0),
         ("600002", TODAY, "qfq", 99.0, 9999.0)],
    )
    conn.commit()
    conn.close()

    result = query_sw_board_daily(trade_date=TODAY, level=1)

    assert result["status"] == "ok"
    assert result["mode"] == "current_fallback"
    assert result["adj"] == "qfq"
    assert result["pending_disclosure"]["stocks"] == 1
    assert result["rows"] == [{
        "industry_code": "480000",
        "industry_name": "银行",
        "change_pct": -1.25,
        "up_count": 1,
        "down_count": 1,
        "flat_count": 0,
        "amount": 400.0,
        "stock_count": 2,
        "counted_count": 2,
        "adj": "qfq",
        "basis": "sw_amount_weighted",
    }]

    conn = _conn(pg_test)
    conn.cursor().execute(
        "INSERT INTO market_boards (trade_date, board_type, board_code, board_name)"
        " VALUES (%s, 'industry_l1', '801010', '银行')",
        (TODAY,),
    )
    conn.commit()
    conn.close()
    cross_check = query_sw_board_daily(trade_date=TODAY, level=1)
    assert cross_check["mode"] == "cross_validation"
    assert cross_check["rows"] == result["rows"]


def test_sw_mixed_window_keeps_non_price_calculation_and_quarantine_disclosure(pg_test):
    conn = _conn(pg_test)
    conn.cursor().execute(
        "INSERT INTO sw_industry_class (source_system, stock_code, board_code,"
        " effective_date) VALUES ('sw', '600001', '480100', '20200101')"
    )
    _seed_qfq(
        conn, "600001", [TODAY], [10], change_percent=2.0, amount=200.0,
        adjustflag=3,
    )
    conn.commit()
    conn.close()

    result = query_sw_board_daily(trade_date=TODAY, level=1)

    assert result["quarantined_codes"] == ["600001"]
    assert result["rows"][0]["change_pct"] == 2.0
    assert result["rows"][0]["amount"] == 200.0
    assert result["rows"][0]["basis"] == "sw_amount_weighted"


def test_sw_history_missing_is_disclosed_without_local_selfcalc(pg_test):
    conn = _conn(pg_test)
    conn.cursor().execute(
        "INSERT INTO sw_industry_class (source_system, stock_code, board_code,"
        " effective_date) VALUES ('sw', '600001', '480100', '20200101')"
    )
    _seed_qfq(conn, "600001", ["20240102"], [10], change_percent=10.0, amount=100.0)
    conn.commit()
    conn.close()

    result = query_sw_board_daily(trade_date="20240102", level=1)

    assert result["status"] == "ok"
    assert result["mode"] == "trend_readonly"
    assert result["basis"] is None
    assert result["missing_days"] == ["20240102"]
    assert result["source_coverage"]["covered"] is False
    assert result["rows"] == []
    assert result["count"] == 0
    assert "不转自算" in result["note"]


def test_coverage_reads_qfq_and_raw_independently(pg_test):
    conn = _conn(pg_test)
    conn.cursor().execute(
        "INSERT INTO stock_list (stock_code, stock_name, source)"
        " VALUES ('600001', '固定口径股', 'fake')"
    )
    days = ["20240102", "20240103"]
    _seed_qfq(conn, "600001", days, [10, 11])
    conn.cursor().execute(
        "INSERT INTO stock_daily_raw (stock_code, trade_date, close, source)"
        " VALUES ('600001', '20240103', 11, 'fake')"
    )
    conn.commit()
    conn.close()

    qfq = verify_history_coverage("20240102", "20240103", adj="qfq")
    raw = verify_history_coverage("20240102", "20240103", adj="none")

    qfq_entry = qfq["sections"]["stock_daily"][0]
    assert qfq_entry["missing_days"] == []
    assert qfq_entry["coverage"] == "complete"
    assert qfq_entry["status"] == "ok"
    raw_entry = raw["sections"]["stock_daily"][0]
    assert raw_entry["missing_days"] == ["20240102"]
    assert raw_entry["coverage"] == "partial"
    assert raw_entry["status"] == "gap"


def test_qfq_coverage_discloses_pending_outside_return_window(pg_test):
    conn = _conn(pg_test)
    conn.cursor().execute(
        "INSERT INTO stock_list (stock_code, stock_name, source)"
        " VALUES ('600001', '固定口径股', 'fake')"
    )
    _seed_qfq(conn, "600001", ["20240102", "20240103"], [10, 11])
    _seed_qfq(
        conn, "600001", ["20240104"], [12],
        adjustment_status="factor_unverified",
    )
    conn.commit()
    conn.close()

    result = verify_history_coverage("20240102", "20240103", adj="qfq")

    entry = result["sections"]["stock_daily"][0]
    assert entry["missing_days"] == []
    assert entry["coverage"] == "partial"
    assert entry["status"] == "gap"
    assert entry["adjustment_pending"] is True
    assert entry["pending_event_dates"] == ["20240104"]
    assert entry["pending_reasons"] == ["factor_unverified"]


def test_qfq_coverage_marks_entire_mixed_window_unavailable(pg_test):
    conn = _conn(pg_test)
    conn.cursor().execute(
        "INSERT INTO stock_list (stock_code, stock_name, source)"
        " VALUES ('600001', '固定口径股', 'fake')"
    )
    days = ["20240102", "20240103"]
    _seed_qfq(conn, "600001", days, [10, 11])
    conn.cursor().execute(
        "UPDATE stock_daily_qfq SET adjustflag=3 WHERE stock_code='600001'"
        " AND trade_date='20240102'"
    )
    conn.cursor().execute(
        "INSERT INTO qfq_backfill_commit (run_id, stock_code, target_hash, rows,"
        " first_date, last_date, window_start, window_end) VALUES"
        " ('mixed-test', '600001', 'hash', 2, '20240102', '20240103',"
        " '20240102', '20240103')"
    )
    conn.commit()
    conn.close()

    result = verify_history_coverage("20240102", "20240103", adj="qfq")

    entry = result["sections"]["stock_daily"][0]
    assert entry["missing_days"] == days
    assert entry["coverage"] == "unavailable"
    assert entry["status"] == "gap"
    assert entry["error_kind"] == "mixed_adjustflag"
    assert entry["mixed_window"] == {"start": days[0], "end": days[1]}


def test_qfq_coverage_rejects_orphan_mixed_row_without_commit_metadata(pg_test):
    conn = _conn(pg_test)
    conn.cursor().execute(
        "INSERT INTO stock_list (stock_code, stock_name, source)"
        " VALUES ('600001', '固定口径股', 'fake')"
    )
    days = ["20240102", "20240103"]
    _seed_qfq(conn, "600001", days, [10, 11])
    conn.cursor().execute(
        "UPDATE stock_daily_qfq SET adjustflag=3 WHERE stock_code='600001'"
        " AND trade_date='20240102'"
    )
    conn.commit()
    conn.close()

    result = verify_history_coverage("20240102", "20240103", adj="qfq")

    entry = result["sections"]["stock_daily"][0]
    assert entry["coverage"] == "unavailable"
    assert entry["missing_days"] == days
    assert entry["error_kind"] == "mixed_adjustflag"
    assert entry["mixed_window"] == {
        "start": None, "end": None, "window_unverified": True,
    }
    queried = query_daily_qfq("600001", start=days[0], end=days[1])
    assert queried["status"] == "error"
    assert queried["error_kind"] == "mixed_adjustflag"
    assert queried["count"] == 0
    assert queried["mixed_window"] == entry["mixed_window"]


def test_coverage_legacy_qfq_compatibility_is_explicit(pg_test):
    conn = _conn(pg_test)
    conn.cursor().execute(
        "INSERT INTO stock_list (stock_code, stock_name, source)"
        " VALUES ('600001', '旧口径股', 'fake')"
    )
    conn.cursor().execute(
        "INSERT INTO stock_daily (stock_code, trade_date, adj, close)"
        " VALUES ('600001', '20240102', 'qfq', 10)"
    )
    conn.commit()
    conn.close()

    legacy = verify_history_coverage("20240102", "20240102", adj="legacy_qfq")
    fixed = verify_history_coverage("20240102", "20240102", adj="qfq")

    assert legacy["sections"]["stock_daily"][0]["coverage"] == "complete"
    assert legacy["universe"]["price_basis"] == "legacy_qfq"
    assert fixed["sections"]["stock_daily"][0]["coverage"] == "partial"


def test_coverage_qfq_excludes_bse_without_hiding_raw_gap(pg_test):
    conn = _conn(pg_test)
    conn.cursor().execute(
        "INSERT INTO stock_list (stock_code, stock_name, source)"
        " VALUES ('920001', '北交所股', 'fake')"
    )
    conn.commit()
    conn.close()

    qfq = verify_history_coverage("20240102", "20240102", adj="qfq")
    raw = verify_history_coverage("20240102", "20240102", adj="none")

    assert qfq["sections"]["stock_daily"] == []
    assert qfq["universe"]["excluded_bse_codes"] == ["920001"]
    assert raw["universe"]["excluded_bse_codes"] == []
    assert raw["sections"]["stock_daily"][0]["missing_days"] == ["20240102"]
