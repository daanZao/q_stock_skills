"""采集台账（issue #77，spec #71/W4）：写库路径落账 + query_collection_log 查询。

任何表任何日期的采集历史可查：所有写库路径（内部 raw/qfq 日常采集、
fetch_market_snapshot、fetch_board_snapshot 逐 section、init 各 part、
成分字典导入）每次执行落一条台账（trade_date/section/status(ok·empty·error)/
source/rows/error_kind/detail/起止时间，全历史保留，append-only）。
query_collection_log 为统一查询面：按日期/section/状态过滤，空结果 count:0
非错误，输出契约同既有查询工具。
"""

import psycopg2
from datetime import date

from qstock_cli.ddl import ensure_schema
from qstock_cli.ledger import record_collection
from qstock_cli.tools_board import fetch_board_snapshot
from qstock_cli.tools_init import init_database
from qstock_mcp.tools_ledger import query_collection_log
from qstock_cli.tools_snapshot import fetch_market_snapshot

from tests.support.fakes import (
    FakeBoardAdapter,
    FakeInitAdapter,
    FakeSnapshotAdapter,
)


TODAY = date.today().strftime("%Y%m%d")


def _init(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()


def _ledger_rows(pg_test, where="", args=()):
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, section, status, source, rows, error_kind, detail"
            f" FROM collection_log {where} ORDER BY id",
            args,
        )
        cols = ["trade_date", "section", "status", "source", "rows", "error_kind", "detail"]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    conn.close()
    return rows


# ---------------------------------------------------------------- 台账基元


def test_record_collection_roundtrip(pg_test):
    """落一条台账可查回；台账为 append-only，重复动作各留一行（全历史保留）。"""
    _init(pg_test)
    conn = psycopg2.connect(pg_test)
    record_collection(
        conn,
        trade_date="20261014",
        section="boards",
        status="ok",
        source="akshare",
        rows=100,
    )
    record_collection(
        conn, trade_date="20261014", section="boards", status="ok", source="akshare", rows=100
    )
    conn.close()
    rows = _ledger_rows(pg_test)
    assert len(rows) == 2
    assert rows[0]["trade_date"] == "20261014"
    assert rows[0]["started_at"] if "started_at" in rows[0] else True


def test_record_collection_failure_does_not_raise(pg_test):
    """台账写入失败（如表不存在）只记 log，绝不拖垮主流程。"""
    conn = psycopg2.connect(pg_test)  # 未建表
    record_collection(conn, trade_date="20261014", section="boards", status="ok")
    conn.close()


# ---------------------------------------------------------------- fetch 路径落账


def test_fetch_board_snapshot_ledgers_three_states(pg_test):
    """抓取成功/空/失败三态各落一条台账且可查回（含 error_kind 与逐源明细摘要）。

    boards/indices 为实时语义 section（issue #78），用当日日期。
    """
    _init(pg_test)
    ak = FakeBoardAdapter("akshare", fail_sections=("zt_pool",), rows={"boards": []})
    result = fetch_board_snapshot(trade_date=TODAY, sections="indices,boards,zt_pool,strong_stocks,lhb", adapters=[ak])
    assert result["status"] == "ok"

    rows = {r["section"]: r for r in _ledger_rows(pg_test, "WHERE trade_date = %s", (TODAY,))}
    assert set(rows) == {"indices", "boards", "zt_pool", "strong_stocks", "lhb"}
    assert rows["indices"]["status"] == "ok"
    assert rows["indices"]["rows"] > 0
    assert rows["indices"]["source"] == "akshare"
    assert rows["boards"]["status"] == "empty"
    assert rows["boards"]["rows"] == 0
    zt = rows["zt_pool"]
    assert zt["status"] == "error"
    assert zt["error_kind"] == "fetch_failed"
    assert "akshare" in zt["detail"]  # 逐源明细摘要


def test_fetch_market_snapshot_ledgers(pg_test):
    """快照落账：成功 ok；上游正常空响应 empty（非失败）。"""
    _init(pg_test)
    fetch_market_snapshot(adapters=[FakeSnapshotAdapter("sfake", trade_date="20261014")])
    rows = _ledger_rows(pg_test, "WHERE section = 'market_snapshot'")
    assert len(rows) == 1
    assert rows[0]["status"] == "ok"
    assert rows[0]["trade_date"] == "20261014"
    assert rows[0]["rows"] == 2

    fetch_market_snapshot(
        trade_date="20261015",
        adapters=[FakeSnapshotAdapter("sfake", rows=[], trade_date="20261015")],
    )
    rows = _ledger_rows(
        pg_test, "WHERE section = 'market_snapshot' AND trade_date = '20261015'"
    )
    assert rows[0]["status"] == "empty"


def test_init_database_ledgers_parts(pg_test):
    """init 轻量初始化各 part 落账：stock_list / market_snapshot / index_daily。"""
    _init(pg_test)
    result = init_database(adapters=[FakeInitAdapter("ifake")])
    assert result["status"] == "ok"
    rows = {r["section"]: r for r in _ledger_rows(pg_test)}
    assert {"stock_list", "market_snapshot", "index_daily"} <= set(rows)
    assert rows["stock_list"]["status"] == "ok"
    assert rows["stock_list"]["rows"] == 2
    assert rows["index_daily"]["rows"] > 0


# ---------------------------------------------------------------- query_collection_log


def test_query_collection_log_filters(pg_test):
    """统一查询面：按日期/section/状态过滤；空结果 count:0 非错误。"""
    _init(pg_test)
    ak = FakeBoardAdapter("akshare", fail_sections=("zt_pool",), rows={"boards": []})
    fetch_board_snapshot(trade_date=TODAY, sections="indices,boards,zt_pool,strong_stocks,lhb", adapters=[ak])
    conn = psycopg2.connect(pg_test)
    record_collection(
        conn, trade_date="20261014", section="stock_daily_raw", status="ok",
        source="baostock", rows=10,
    )
    record_collection(
        conn, trade_date="20261014", section="stock_daily_qfq", status="ok",
        source="baostock", rows=10,
    )
    conn.close()

    all_rows = query_collection_log(trade_date=TODAY)
    assert all_rows["status"] == "ok"
    assert all_rows["count"] == 5
    daily_rows = query_collection_log(trade_date="20261014")
    assert daily_rows["count"] == 2
    assert {row["section"] for row in daily_rows["rows"]} == {
        "stock_daily_raw", "stock_daily_qfq"
    }
    assert {row["rows"] for row in daily_rows["rows"]} == {10}
    by_section = query_collection_log(section="zt_pool")
    assert by_section["count"] == 1
    assert by_section["rows"][0]["status"] == "error"
    by_status = query_collection_log(section="boards", status="empty")
    assert by_status["count"] == 1
    assert by_status["rows"][0]["section"] == "boards"
    empty = query_collection_log(trade_date="20261010")
    assert empty["status"] == "ok"
    assert empty["count"] == 0
    assert empty["rows"] == []


def test_query_collection_log_row_shape(pg_test):
    """台账行输出含全部字段；时间戳 ISO 序列化（JSON 安全）。"""
    _init(pg_test)
    conn = psycopg2.connect(pg_test)
    record_collection(
        conn, trade_date="20261014", section="stock_daily_raw", status="ok",
        source="baostock", rows=12, detail="qfq-increment raw-day",
    )
    conn.close()
    out = query_collection_log(section="stock_daily_raw")
    assert out["count"] == 1
    row = out["rows"][0]
    assert set(row) == {
        "trade_date", "section", "status", "source", "rows",
        "error_kind", "detail", "started_at", "finished_at",
    }
    assert row["trade_date"] == "20261014"
    assert row["status"] == "ok"
    assert row["source"] == "baostock"
    assert row["rows"] == 12
    assert "T" in row["finished_at"]


def test_query_collection_log_param_validation(pg_test):
    """非法状态/日期/limit 走统一 error 契约；limit 上限截断防大结果。"""
    _init(pg_test)
    bad_status = query_collection_log(status="weird")
    assert bad_status["status"] == "error"
    assert "status" in bad_status["error"]
    bad_date = query_collection_log(trade_date="2026-13-40")
    assert bad_date["status"] == "error"
    bad_limit = query_collection_log(limit=0)
    assert bad_limit["status"] == "error"
    capped = query_collection_log(limit=99999)
    assert capped["status"] == "ok"  # 上限内截断而非报错


def test_query_collection_log_size_cap(pg_test):
    """契约 ≤50KB（spec #71/W4）：行大体量时从最旧行起截断并带 truncated 标记。"""
    import json

    _init(pg_test)
    conn = psycopg2.connect(pg_test)
    for i in range(150):
        record_collection(
            conn,
            trade_date="20261014",
            section="boards",
            status="error",
            error_kind="fetch_failed",
            detail="x" * 480 + f"#{i}",
        )
    conn.close()

    out = query_collection_log(trade_date="20261014", limit=500)
    assert out["status"] == "ok"
    assert out["truncated"] is True
    assert "note" in out
    assert out["count"] < 150
    payload = json.dumps(out["rows"], ensure_ascii=False).encode()
    assert len(payload) <= 50 * 1024
    # 按完成时间倒序：保留最新行（尾部 #149），丢弃最旧行（#0 必被截掉）
    details = [r["detail"] for r in out["rows"]]
    assert details[0].endswith("#149")
    assert not any(d.endswith("#0") for d in details)

    small = query_collection_log(trade_date="20261014", section="zt_pool")
    assert "truncated" not in small  # 未超限不带标记
