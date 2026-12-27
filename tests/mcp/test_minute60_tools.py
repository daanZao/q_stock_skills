"""指数/个股 60m MCP 工具测试（Spec #431 T12）。"""

from __future__ import annotations

import psycopg2
import pytest

from qstock_core.read_model.minute60 import (
    query_index_minute60,
    query_minute60_qfq,
)
from qstock_core.utils.dates import prev_trading_day
from qstock_mcp import server
from tests.support.pg import ensure_schema

DAY = "20261224"
INDEX = "000001"
STOCK = "600519"
STOCK2 = "000001"
TIMES = ("103000000", "113000000", "140000000", "150000000")


def _bars(day: str, base: float = 100.0):
    rows = []
    ohlc = (
        (base, base + 1, base - 0.5, base + 0.5, 1000, 1000.0),
        (base + 0.5, base + 1.5, base, base + 1.0, 2000, 2000.0),
        (base + 1.0, base + 2.0, base + 0.5, base + 1.5, 3000, 3000.0),
        (base + 1.5, base + 2.5, base + 1.0, base + 2.0, 4000, 4000.0),
    )
    for suffix, (o, h, low, c, vol, amount) in zip(TIMES, ohlc):
        rows.append({
            "trade_date": day,
            "bar_time": day + suffix,
            "open": o, "high": h, "low": low, "close": c,
            "volume": vol, "amount": amount,
        })
    return rows


def _daily(day: str, base: float = 100.0):
    rows = _bars(day, base)
    return {
        "trade_date": day,
        "open": rows[0]["open"],
        "high": max(r["high"] for r in rows),
        "low": min(r["low"] for r in rows),
        "close": rows[-1]["close"],
        "volume": sum(r["volume"] for r in rows),
        "amount": sum(r["amount"] for r in rows),
    }


def _conn(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    return conn


def _seed_index(conn, code=INDEX, day=DAY, source="sina", amount=True):
    daily = _daily(day)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO index_daily (index_code, trade_date, open, high, low, close,"
            " volume, amount, source) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'tencent')"
            " ON CONFLICT (index_code, trade_date) DO UPDATE SET"
            " open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low,"
            " close=EXCLUDED.close, volume=EXCLUDED.volume, amount=EXCLUDED.amount",
            (
                code, day, daily["open"], daily["high"], daily["low"],
                daily["close"], daily["volume"], daily["amount"],
            ),
        )
        for row in _bars(day):
            cur.execute(
                "INSERT INTO index_minute60 (index_code, trade_date, bar_time, open,"
                " high, low, close, volume, amount, source) VALUES"
                " (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
                " ON CONFLICT (index_code, trade_date, bar_time) DO UPDATE SET"
                " open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low,"
                " close=EXCLUDED.close, volume=EXCLUDED.volume,"
                " amount=EXCLUDED.amount, source=EXCLUDED.source",
                (
                    code, day, row["bar_time"], row["open"], row["high"],
                    row["low"], row["close"], row["volume"],
                    row["amount"] if amount else None, source,
                ),
            )
    conn.commit()


def _seed_stock(conn, code=STOCK, day=DAY, bars=True, suspended=False, pending=False):
    daily = _daily(day)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_daily_qfq (stock_code, trade_date, open, high, low,"
            " close, volume, amount, source, value_origin, tradestatus,"
            " adjustment_status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'fake',"
            "'raw_identity',%s,%s)"
            " ON CONFLICT (stock_code, trade_date) DO UPDATE SET"
            " volume=EXCLUDED.volume, high=EXCLUDED.high, low=EXCLUDED.low,"
            " close=EXCLUDED.close, tradestatus=EXCLUDED.tradestatus,"
            " adjustment_status=EXCLUDED.adjustment_status",
            (
                code, day, daily["open"], daily["high"], daily["low"],
                daily["close"], daily["volume"], daily["amount"],
                0 if suspended else 1, "reanchor_pending" if pending else None,
            ),
        )
        if bars:
            for row in _bars(day):
                cur.execute(
                    "INSERT INTO stock_minute60_qfq (stock_code, trade_date, bar_time,"
                    " open, high, low, close, volume, amount, source, value_origin,"
                    " adjustment_status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,"
                    "'baostock','raw_identity',%s)"
                    " ON CONFLICT (stock_code, trade_date, bar_time) DO UPDATE SET"
                    " open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low,"
                    " close=EXCLUDED.close, volume=EXCLUDED.volume,"
                    " adjustment_status=EXCLUDED.adjustment_status",
                    (
                        code, day, row["bar_time"], row["open"], row["high"],
                        row["low"], row["close"], row["volume"], row["amount"],
                        "reanchor_pending" if pending else None,
                    ),
                )
    conn.commit()


def test_query_index_minute60_rows_and_readiness(pg_test):
    conn = _conn(pg_test)
    _seed_index(conn)
    conn.close()
    result = query_index_minute60(INDEX, trade_date=DAY)
    assert result["status"] == "ok"
    assert result["count"] == 4
    assert result["rows"][0]["bar_time"] == DAY + "103000000"
    assert result["rows"][0]["volume"] == 1000
    assert result["amount_unit"] == "万元"
    readiness = result["readiness"]
    assert readiness["ready"] is True
    assert readiness["applicable"] is True
    assert readiness["target_trade_date"] == DAY
    assert readiness["expected_bars_per_day"] == 4
    assert readiness["standard_bar_times"] == ["10:30", "11:30", "14:00", "15:00"]
    assert readiness["days"][DAY]["bar_count"] == 4
    assert readiness["missing_days"] == []
    assert readiness["incomplete_days"] == {}
    assert result["metadata"] is readiness


def test_query_index_minute60_window_missing_and_tencent_amount_missing(pg_test):
    conn = _conn(pg_test)
    _seed_index(conn, source="tencent", amount=False)
    conn.close()
    result = query_index_minute60(INDEX, trade_date=DAY)
    assert result["status"] == "ok"
    assert result["rows"][0]["amount"] is None
    readiness = result["readiness"]
    assert readiness["ready"] is True
    assert readiness["amount_missing_days"] == [DAY]
    assert readiness["days"][DAY]["amount_missing"] is True

    outside = query_index_minute60(INDEX, trade_date="20251231")
    assert outside["status"] == "ok"
    assert outside["count"] == 0
    assert outside["readiness"]["applicable"] is False
    assert outside["readiness"]["ready"] is False

    missing = query_index_minute60(INDEX, trade_date="20261225")
    assert missing["status"] == "ok"
    assert missing["readiness"]["ready"] is False
    assert missing["readiness"]["missing_days"] == ["20261225"]


def test_query_index_minute60_validation_errors(pg_test):
    bad_code = query_index_minute60("999999")
    assert bad_code["status"] == "error"
    bad_limit = query_index_minute60(INDEX, limit=0)
    assert bad_limit["status"] == "error"
    bad_date = query_index_minute60(INDEX, start="20261225", end="20261224")
    assert bad_date["status"] == "error"


def test_query_minute60_qfq_rows_suspension_and_pending(pg_test):
    conn = _conn(pg_test)
    _seed_stock(conn, STOCK, DAY)
    conn.close()
    result = query_minute60_qfq(STOCK, trade_date=DAY)
    assert result["status"] == "ok"
    assert result["mode"] == "rows"
    assert result["count"] == 4
    assert result["price_basis"] == "qfq"
    assert result["rows"][0]["open"] == "100.0000000000"
    readiness = result["readiness"]
    assert readiness["ready"] is True
    assert readiness["days"][DAY]["bar_count"] == 4
    assert readiness["suspended_no_row_days"] == []

    # 停牌日无行：不计缺口，单列 suspended_no_row_days
    suspend_day = "20261223"
    conn = _conn(pg_test)
    _seed_stock(conn, STOCK, suspend_day, bars=False, suspended=True)
    conn.close()
    suspended = query_minute60_qfq(STOCK, trade_date=suspend_day)
    assert suspended["readiness"]["ready"] is True
    assert suspended["readiness"]["missing_days"] == []
    assert suspended["readiness"]["suspended_no_row_days"] == [suspend_day]
    assert suspended["readiness"]["suspended_exempt_days"] == [suspend_day]

    # pending 行不判就绪
    conn = _conn(pg_test)
    _seed_stock(conn, STOCK2, DAY, pending=True)
    conn.close()
    pending = query_minute60_qfq(STOCK2, trade_date=DAY)
    assert pending["readiness"]["ready"] is False
    assert pending["readiness"]["adjustment_pending"] is True
    assert "reanchor_pending" in pending["readiness"]["pending_reasons"]
    assert DAY in pending["readiness"]["incomplete_days"]


def test_query_minute60_qfq_errors_and_empty(pg_test):
    assert query_minute60_qfq()["status"] == "error"
    assert query_minute60_qfq(STOCK, aggregate="market")["status"] == "error"
    assert query_minute60_qfq(aggregate="bogus")["status"] == "error"
    empty = query_minute60_qfq(STOCK, trade_date=DAY)
    assert empty["status"] == "ok"
    assert empty["count"] == 0


def test_query_minute60_qfq_market_aggregate_metrics_and_no_rows(pg_test):
    conn = _conn(pg_test)
    _seed_stock(conn, STOCK, DAY)
    # 补此前 20 个交易日，使 tail_volume_ratio 对比可计算
    prior = []
    day = DAY
    for _ in range(20):
        day = prev_trading_day(day)
        prior.append(day)
    for prior_day in prior:
        _seed_stock(conn, STOCK, prior_day)
    # 第二只股票当日缺行（覆盖率 50% < 95% → 不 ready；北交所代码不计入）
    _seed_stock(conn, STOCK2, DAY, bars=False)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_daily_qfq (stock_code, trade_date, volume, source,"
            " value_origin) VALUES ('830001', %s, 100, 'fake', 'raw_identity')",
            (DAY,),
        )
    conn.commit()
    conn.close()

    result = query_minute60_qfq(aggregate="market", trade_date=DAY)
    assert result["status"] == "ok"
    assert result["mode"] == "aggregate"
    assert result["aggregate"] == "market"
    assert result["rows_returned"] is False
    assert "rows" not in result
    assert result["count"] == 1  # 仅 STOCK 有效；北交所/缺行股票不计入样本
    readiness = result["readiness"]
    assert readiness["universe_symbols"] == 2
    assert readiness["covered_symbols"] == 1
    assert readiness["missing_symbols"] == 1
    assert readiness["missing_symbol_codes"] == [STOCK2]
    assert readiness["coverage_ratio"] == 0.5
    assert readiness["ready"] is False
    assert "minute60_layer_not_ready" in result["data_gaps"]
    assert "minute60_incomplete" not in result["data_gaps"]
    metrics = result["metrics"]
    assert set(metrics) == {
        "first_hour_return", "return_1030_1130", "return_1130_1400",
        "return_1400_1500", "tail_volume_ratio", "close_clv",
    }
    assert metrics["first_hour_return"]["sample_count"] == 1
    # bar1 open=100, close=100.5 -> +0.5%
    assert metrics["first_hour_return"]["mean"] == pytest.approx(0.005)
    assert metrics["tail_volume_ratio"]["sample_count"] == 1
    assert metrics["tail_volume_ratio"]["vs_20d_sample_count"] == 1
    assert metrics["tail_volume_ratio"]["mean_ratio_vs_20d"] == pytest.approx(1.0)
    # 日线 close=102, low=99.5, high=102.5 -> CLV=2.5/3
    assert metrics["close_clv"]["mean"] == pytest.approx(2.5 / 3.0, abs=1e-6)
    assert result["metric_basis"]["note"].startswith("60m 指标为描述性/探索性")


def test_query_minute60_qfq_market_ready_at_full_coverage(pg_test):
    conn = _conn(pg_test)
    _seed_stock(conn, STOCK, DAY)
    conn.commit()
    conn.close()
    result = query_minute60_qfq(aggregate="market", trade_date=DAY)
    assert result["readiness"]["ready"] is True
    assert result["readiness"]["coverage_ratio"] == 1.0
    assert result["data_gaps"] == []


def test_mcp_server_wrappers_use_mcp_dsn_and_return_payloads(pg_test):
    conn = _conn(pg_test)
    _seed_index(conn)
    _seed_stock(conn, STOCK, DAY)
    conn.close()
    idx = server.query_index_minute60(INDEX, trade_date=DAY)
    assert idx["status"] == "ok"
    assert idx["readiness"]["ready"] is True
    agg = server.query_minute60_qfq(aggregate="market", trade_date=DAY)
    assert agg["status"] == "ok"
    assert agg["readiness"]["ready"] is True
    assert "rows" not in agg
