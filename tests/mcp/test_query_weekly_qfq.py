"""query_weekly_qfq 接缝测试（issue #434 / ADR 0035 §5/§7）：真实 PG 测试库，纯读不补抓。

契约：
- 逐股模式（`stock_code`）：返回 `stock_weekly_qfq` 该股周线行（trade_date 升序、最近
  limit 行、价格 10 位小数字符串）；缺周不插值、不生成占位行。
- `aggregate="breadth"` 服务端聚合模式：按规范周末日（ISO 周分组、当周行数 ≥ 1000
  的最后一个交易日）过滤后返回全市场周线广度与历史分位、样本数、覆盖与排除周信息，
  **不返回原始行**；缺周不插值。两种模式互斥且必须二选一。
- 只经共享只读模型 + `MCP_PG_DSN`；参数错误走统一 error 契约，不连库。
"""

import json

import psycopg2

from qstock_core.read_model.weekly import (
    DEFAULT_WEEKLY_LIMIT,
    MAX_WEEKLY_LIMIT,
    WEEKLY_MIN_CANONICAL_ROWS,
    query_weekly_qfq,
)
from qstock_mcp import server
from tests.support.pg import ensure_schema


def _connect(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    return conn


def _insert_weekly(conn, stock_code: str, trade_date: str, **fields) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_weekly_qfq (stock_code, trade_date, open, high,"
            " low, close, preclose, volume, amount, turnover_rate,"
            " change_percent, source, value_origin)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'local_derived',"
            " 'local_derived')",
            (
                stock_code,
                trade_date,
                fields.get("open", 10.0),
                fields.get("high", 11.0),
                fields.get("low", 9.0),
                fields.get("close", 10.5),
                fields.get("preclose", None),
                fields.get("volume", 1000),
                fields.get("amount", 123.45),
                fields.get("turnover_rate", None),
                fields.get("change_percent", None),
            ),
        )


def _seed_week(
    conn,
    trade_date: str,
    total: int,
    *,
    up: int = 0,
    down: int = 0,
    flat: int = 0,
    up_change: float = 1.0,
    down_change: float = -1.0,
    prefix: str = "60",
) -> None:
    """批量写入一个（规范/非规范）周的 `total` 行；up/down/flat 之后余数 change NULL。"""
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_weekly_qfq (stock_code, trade_date, close,"
            " change_percent, source, value_origin)"
            " SELECT %s || lpad(gs::text, 5, '0'), %s, 10.0,"
            "  CASE WHEN gs <= %s THEN %s::double precision"
            "       WHEN gs <= %s THEN %s::double precision"
            "       WHEN gs <= %s THEN 0.0"
            "       ELSE NULL END,"
            "  'local_derived', 'local_derived'"
            " FROM generate_series(1, %s) AS gs",
            (
                prefix,
                trade_date,
                up,
                up_change,
                up + down,
                down_change,
                up + down + flat,
                total,
            ),
        )


def _seed_breadth_fixture(conn) -> None:
    """三规范周 + 一个不足 1000 行的排除周 + 同周非规范日行。

    - 20261204（ISO 2026-W49）：1000 行，200 涨 / 800 跌 → up_ratio=0.2,
      equal_weight=-0.6。
    - 20261211（W50）：999 行 → 排除周（< 1000）。
    - 20261218（W51）：1000 行 600 涨(+1) / 300 跌(−2) / 50 平 / 50 NULL →
      up_ratio=600/950=0.6316, equal_weight=(600−600)/950=0.0；
      同周 20261217（周四）另有 5 行，不计入规范周末日广度。
    - 20261225（W52）：1000 行 900 涨(+1) / 50 跌(−1) / 50 平 → up_ratio=0.9,
      equal_weight=850/1000=0.85。
    """
    _seed_week(conn, "20261204", 1000, up=200, down=800, prefix="60")
    _seed_week(conn, "20261211", 999, up=999, prefix="61")
    _seed_week(
        conn, "20261218", 1000, up=600, down=300, flat=50,
        up_change=1.0, down_change=-2.0, prefix="62",
    )
    _seed_week(conn, "20261217", 5, up=5, prefix="63")
    _seed_week(
        conn, "20261225", 1000, up=900, down=50, flat=50, prefix="64",
    )


# ------------------------------------------------------- 逐股模式


def _seed_stock_rows(conn) -> None:
    _insert_weekly(
        conn, "600519", "20260109",
        open=12.5, high=13.0, low=12.0, close=12.8, preclose=None,
        volume=5000, amount=6400.0, turnover_rate=None,
        change_percent=None,
    )
    _insert_weekly(
        conn, "600519", "20260116",
        open=12.8, high=13.5, low=12.7, close=13.2,
        volume=7000, amount=9240.0, turnover_rate=1.2, change_percent=3.125,
    )
    # 20260123 整周缺行：不插值、不生成占位行
    _insert_weekly(
        conn, "600519", "20260130",
        open=13.2, high=14.0, low=13.1, close=13.9,
        change_percent=5.303,
    )
    _insert_weekly(conn, "000001", "20260116", close=9.9, change_percent=1.0)


def test_query_weekly_qfq_returns_stock_rows_ascending_with_10_digit_prices(pg_test):
    conn = _connect(pg_test)
    _seed_stock_rows(conn)
    conn.commit()
    conn.close()

    out = query_weekly_qfq("600519")

    assert out["status"] == "ok"
    assert out["tool"] == "query_weekly_qfq"
    assert out["mode"] == "rows"
    assert out["stock_code"] == "600519"
    assert out["params"] == {
        "stock_code": "600519",
        "start": None,
        "end": None,
        "limit": DEFAULT_WEEKLY_LIMIT,
        "aggregate": None,
    }
    assert out["count"] == 3
    assert [r["trade_date"] for r in out["rows"]] == [
        "20260109", "20260116", "20260130",
    ]
    first = out["rows"][0]
    assert first["open"] == "12.5000000000"
    assert first["high"] == "13.0000000000"
    assert first["low"] == "12.0000000000"
    assert first["close"] == "12.8000000000"
    assert first["preclose"] is None
    assert first["volume"] == 5000
    assert first["amount"] == 6400.0
    assert first["source"] == "local_derived"
    assert first["value_origin"] == "local_derived"
    assert first["adjustflag"] == 2
    # 缺周不插值：行集里没有 20260123 的占位行，响应显式说明缺周不生成占位
    assert "20260123" not in [r["trade_date"] for r in out["rows"]]
    assert "缺周不插值" in out["note"]


def test_query_weekly_qfq_stock_filters_range_and_limit(pg_test):
    conn = _connect(pg_test)
    _seed_stock_rows(conn)
    conn.commit()
    conn.close()

    ranged = query_weekly_qfq("600519", start="2026-01-10", end="2026-01-30")
    assert [r["trade_date"] for r in ranged["rows"]] == ["20260116", "20260130"]
    assert ranged["range"] == {"start": "20260110", "end": "20260130"}

    limited = query_weekly_qfq("600519", limit=2)
    assert [r["trade_date"] for r in limited["rows"]] == ["20260116", "20260130"]
    assert limited["count"] == 2


def test_query_weekly_qfq_stock_empty_is_zero_count_not_error(pg_test):
    conn = _connect(pg_test)
    conn.close()

    out = query_weekly_qfq("300750", start="20260101", end="20260131")
    assert out["status"] == "ok"
    assert out["count"] == 0
    assert out["rows"] == []


# ------------------------------------------------------- aggregate="breadth"


def test_breadth_aggregates_canonical_weeks_and_excludes_small_weeks(pg_test):
    conn = _connect(pg_test)
    _seed_breadth_fixture(conn)
    conn.commit()
    conn.close()

    out = query_weekly_qfq(aggregate="breadth")

    assert out["status"] == "ok"
    assert out["tool"] == "query_weekly_qfq"
    assert out["mode"] == "aggregate"
    assert out["aggregate"] == "breadth"
    assert out["canonical_week_basis"]["min_rows"] == WEEKLY_MIN_CANONICAL_ROWS == 1000
    assert "ISO 周" in out["canonical_week_basis"]["rule"]
    assert "不插值" in out["canonical_week_basis"]["missing_week_policy"]

    # 排除周（999 行）不参与；同周非规范日（20261217 的 5 行）不参与广度
    weeks = out["weeks"]
    assert [w["trade_date"] for w in weeks] == [
        "20261204", "20261218", "20261225",
    ]
    assert out["count"] == 3
    assert out["canonical_week_count"] == 3

    by_date = {w["trade_date"]: w for w in weeks}
    w49 = by_date["20261204"]
    assert (w49["iso_year"], w49["iso_week"]) == (2026, 49)
    assert (w49["sample_count"], w49["up"], w49["down"], w49["flat"],
            w49["no_change_percent"]) == (1000, 200, 800, 0, 0)
    assert w49["up_ratio"] == 0.2
    assert w49["equal_weight_change_percent"] == -0.6

    w51 = by_date["20261218"]
    assert (w51["iso_year"], w51["iso_week"]) == (2026, 51)
    assert (w51["sample_count"], w51["up"], w51["down"], w51["flat"],
            w51["no_change_percent"]) == (1000, 600, 300, 50, 50)
    assert w51["up_ratio"] == 0.6316  # 600/(600+300+50)，NULL 不计入分母
    assert w51["equal_weight_change_percent"] == 0.0

    w52 = by_date["20261225"]
    assert (w52["sample_count"], w52["up"], w52["down"], w52["flat"],
            w52["no_change_percent"]) == (1000, 900, 50, 50, 0)
    assert w52["up_ratio"] == 0.9
    assert w52["equal_weight_change_percent"] == 0.85

    # percent_rank 在三个规范周上计算：0.0 / 0.5 / 1.0
    assert [w["up_ratio_pct_rank"] for w in weeks] == [0.0, 0.5, 1.0]
    assert [w["equal_weight_change_pct_rank"] for w in weeks] == [0.0, 0.5, 1.0]

    assert out["sample_rows"] == 3000
    assert out["coverage"]["canonical_weeks_in_range"] == 3
    assert out["coverage"]["returned_weeks"] == 3
    assert out["coverage"]["excluded_weeks_in_range"] == 1
    assert out["coverage"]["first_trade_date"] == "20261204"
    assert out["coverage"]["last_trade_date"] == "20261225"

    # 排除周披露（行数不足的伪周；缺周不插值，不生成周行）
    assert out["excluded_weeks"] == [
        {
            "iso_year": 2026,
            "iso_week": 50,
            "last_trade_date": "20261211",
            "week_rows": 999,
            "reason": "week_rows_below_min",
        }
    ]
    assert all(w["trade_date"] != "20261211" for w in weeks)
    assert any(g["kind"] == "excluded_weeks" for g in out["data_gaps"])

    # 不返回原始行：响应既没有 rows 字段，体量也远小于原始行数据
    assert "rows" not in out
    assert all("stock_code" not in w for w in weeks)
    payload = json.dumps(out, ensure_ascii=False)
    assert len(payload) < 4000


def test_breadth_range_filter_and_limit_keep_global_percentiles(pg_test):
    conn = _connect(pg_test)
    _seed_breadth_fixture(conn)
    conn.commit()
    conn.close()

    ranged = query_weekly_qfq(aggregate="breadth", start="20261212", end="20261220")
    assert [w["trade_date"] for w in ranged["weeks"]] == ["20261218"]
    # 分位仍在全部规范周（3 个）上计算，不因范围截断变成 0
    assert ranged["weeks"][0]["up_ratio_pct_rank"] == 0.5
    assert ranged["excluded_weeks"] == []
    assert ranged["coverage"]["canonical_weeks_in_range"] == 1

    limited = query_weekly_qfq(aggregate="breadth", limit=2)
    assert [w["trade_date"] for w in limited["weeks"]] == ["20261218", "20261225"]
    assert limited["count"] == 2
    assert limited["canonical_week_count"] == 3
    assert limited["sample_rows"] == 2000
    # 分位不受 limit 截断影响（W51 仍为 0.5，不是 0.0）
    assert [w["up_ratio_pct_rank"] for w in limited["weeks"]] == [0.5, 1.0]


def test_breadth_no_canonical_weeks_reports_gap_without_interpolation(pg_test):
    conn = _connect(pg_test)
    _seed_week(conn, "20261211", 10, up=10, prefix="61")
    conn.commit()
    conn.close()

    out = query_weekly_qfq(aggregate="breadth")
    assert out["status"] == "ok"
    assert out["weeks"] == []
    assert out["count"] == 0
    assert out["sample_rows"] == 0
    assert [w["last_trade_date"] for w in out["excluded_weeks"]] == ["20261211"]
    assert any(g["kind"] == "no_canonical_weeks" for g in out["data_gaps"])


def test_breadth_empty_table_is_zero_count_not_error(pg_test):
    conn = _connect(pg_test)
    conn.close()

    out = query_weekly_qfq(aggregate="breadth")
    assert out["status"] == "ok"
    assert out["weeks"] == []
    assert out["count"] == 0
    assert out["excluded_weeks"] == []
    assert any(g["kind"] == "no_canonical_weeks" for g in out["data_gaps"])


# ------------------------------------------------------- 参数校验 / MCP 包装层


def test_query_weekly_qfq_requires_exactly_one_mode():
    neither = query_weekly_qfq()
    assert neither["status"] == "error"
    assert neither["tool"] == "query_weekly_qfq"
    assert neither["params"] == {
        "stock_code": None,
        "start": None,
        "end": None,
        "limit": DEFAULT_WEEKLY_LIMIT,
        "aggregate": None,
    }
    assert "stock_code" in neither["error"] and "aggregate" in neither["error"]

    both = query_weekly_qfq("600519", aggregate="breadth")
    assert both["status"] == "error"
    assert "stock_code" in both["error"]

    unknown = query_weekly_qfq(aggregate="median")
    assert unknown["status"] == "error"
    assert "aggregate" in unknown["error"]


def test_query_weekly_qfq_rejects_bad_params():
    assert query_weekly_qfq("not-a-code")["status"] == "error"
    assert query_weekly_qfq("600519", start="2026-13-45")["status"] == "error"
    assert query_weekly_qfq("600519", end="bad")["status"] == "error"
    bad_range = query_weekly_qfq("600519", start="20260201", end="20260101")
    assert bad_range["status"] == "error"
    assert "start" in bad_range["error"]
    assert query_weekly_qfq("600519", limit=0)["status"] == "error"
    assert query_weekly_qfq("600519", limit=True)["status"] == "error"
    assert query_weekly_qfq("600519", limit="10")["status"] == "error"
    too_big = query_weekly_qfq("600519", limit=MAX_WEEKLY_LIMIT + 1)
    assert too_big["status"] == "error"
    assert "上限" in too_big["error"]
    agg_bad_date = query_weekly_qfq(aggregate="breadth", start="nope")
    assert agg_bad_date["status"] == "error"


def test_mcp_tool_wrapper_roundtrip(pg_test):
    conn = _connect(pg_test)
    _seed_stock_rows(conn)
    _seed_breadth_fixture(conn)
    conn.commit()
    conn.close()

    assert server.query_weekly_qfq("600519") == query_weekly_qfq("600519")
    assert server.query_weekly_qfq(aggregate="breadth") == query_weekly_qfq(
        aggregate="breadth"
    )
