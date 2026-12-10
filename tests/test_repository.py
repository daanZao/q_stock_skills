"""repository 旧表 upsert 接缝测试：真实 PG 测试库（issue #3）。

业务键 (stock_code, trade_date, adj)：重复 upsert 不产生重复行，且更新为最新值；
每行记录实际来源 source。旧公共读取委托已由 #220 删除。
"""

import psycopg2

from qstock_mcp.db import ensure_schema
from qstock_mcp.repository import upsert_daily

ROWS = [
    {"trade_date": "20240102", "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2,
     "volume": 1000, "amount": 10200.0, "amplitude": 7.0, "change_percent": 2.0,
     "change_amount": 0.2, "turnover_rate": 1.5},
    {"trade_date": "20240103", "open": 10.2, "high": 10.6, "low": 10.1, "close": 10.4,
     "volume": 1200, "amount": 12480.0, "amplitude": 4.9, "change_percent": 1.96,
     "change_amount": 0.2, "turnover_rate": 1.8},
]


def _conn(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    return conn


def _read_rows(conn, adj):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, close, source FROM stock_daily"
            " WHERE stock_code='600519' AND adj=%s"
            " AND trade_date BETWEEN '20240101' AND '20240131' ORDER BY trade_date",
            (adj,),
        )
        return [
            {"trade_date": day, "close": close, "source": source}
            for day, close, source in cur.fetchall()
        ]


def test_upsert_writes_legacy_rows(pg_test):
    conn = _conn(pg_test)
    upsert_daily(conn, "600519", "qfq", ROWS, "tencent")
    rows = _read_rows(conn, "qfq")
    assert [r["trade_date"] for r in rows] == ["20240102", "20240103"]
    assert rows[0]["close"] == 10.2
    assert rows[0]["source"] == "tencent"
    conn.close()


def test_upsert_is_idempotent_no_duplicate_rows(pg_test):
    conn = _conn(pg_test)
    upsert_daily(conn, "600519", "qfq", ROWS, "tencent")
    upsert_daily(conn, "600519", "qfq", ROWS, "tencent")
    assert len(_read_rows(conn, "qfq")) == 2
    conn.close()


def test_upsert_updates_existing_row_and_source(pg_test):
    conn = _conn(pg_test)
    upsert_daily(conn, "600519", "qfq", ROWS, "tencent")
    corrected = [dict(ROWS[0], close=99.9)]
    upsert_daily(conn, "600519", "qfq", corrected, "akshare")
    rows = _read_rows(conn, "qfq")
    assert len(rows) == 2
    assert rows[0]["close"] == 99.9
    assert rows[0]["source"] == "akshare"
    conn.close()


def test_adj_isolates_rows(pg_test):
    conn = _conn(pg_test)
    upsert_daily(conn, "600519", "qfq", ROWS, "tencent")
    assert _read_rows(conn, "hfq") == []
    conn.close()
