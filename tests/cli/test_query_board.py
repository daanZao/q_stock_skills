"""query_board_data 接缝测试：真实 PG 测试库，数据经 fetch_board_snapshot 落入（issue #5）。

覆盖：按表/日期/代码过滤、日期缺省取库内最新、lhb_yyb_* 按交易日快照（trade_date）语义、
sw_industry_class point-in-time 归属（issue #256）、未知表与坏日期参数错误。

日期口径（issue #78 服务端防线）：boards/indices 为实时语义 section，历史日期
拒收——经 fetch 的落库种子一律用当日日期；需要历史日期的种子（最新日期缺省
测试）绕过 fetch、直写 repository。
"""

from datetime import date

import psycopg2

from qstock_core.domain.fields import INDEX_FIELDS
from qstock_cli.ddl import ensure_schema
from qstock_cli.repository import upsert_board_rows
from qstock_cli.tools_board import fetch_board_snapshot
from qstock_core.read_model.board import query_board_data

from tests.support.fakes import BOARD_ROWS, INDEX_ROWS, FakeBoardAdapter

TODAY = date.today().strftime("%Y%m%d")


def _init(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()


def _seed(pg_test):
    result = fetch_board_snapshot(
        trade_date=TODAY, adapters=[FakeBoardAdapter("akshare")]
    )
    assert result["status"] == "ok"


def _seed_indices_direct(pg_test, trade_date: str):
    """历史日期种子：实时 section 防线（issue #78）下不经 fetch，直写 repository。"""
    conn = psycopg2.connect(pg_test)
    upsert_board_rows(
        conn, "market_indices", "trade_date", ("index_code",), INDEX_FIELDS,
        trade_date, INDEX_ROWS,
    )
    conn.close()


def test_query_filters_by_table_date_and_code(pg_test):
    _init(pg_test)
    _seed(pg_test)
    result = query_board_data(
        table="market_boards", trade_date=TODAY, code="酿酒行业"
    )
    assert result["status"] == "ok"
    assert result["tool"] == "query_board_data"
    assert result["table"] == "market_boards"
    assert result["trade_date"] == TODAY
    assert result["count"] == 1
    row = result["rows"][0]
    assert row["board_name"] == "酿酒行业"
    assert row["board_type"] == "industry"
    assert row["leading_stock"] == "贵州茅台"
    assert "id" not in row and "created_at" not in row  # 内部列不外泄


def test_query_defaults_to_latest_date_in_table(pg_test):
    _init(pg_test)
    _seed_indices_direct(pg_test, "20240104")  # 历史日期种子直写（防线不经 fetch）
    _seed(pg_test)
    result = query_board_data(table="market_indices")
    assert result["status"] == "ok"
    assert result["trade_date"] == TODAY  # 缺省取库内最新交易日
    assert result["count"] == len(INDEX_ROWS)
    assert all(r["trade_date"] == TODAY for r in result["rows"])


def test_query_lhb_yyb_uses_trade_date(pg_test, monkeypatch):
    """yyb 两表按交易日快照（ADR 0023）：查询按 trade_date，fetch_date 只作溯源列。"""
    monkeypatch.setattr("qstock_cli.tools_board.last_closed_trading_day", lambda: TODAY)
    monkeypatch.setattr("qstock_cli.tools_board.today_str", lambda: TODAY)
    _init(pg_test)
    _seed(pg_test)
    result = query_board_data(table="lhb_yyb_capital", trade_date=TODAY)
    assert result["status"] == "ok"
    assert result["count"] == 1
    assert result["rows"][0]["seat_name"] == "机构专用"
    assert result["rows"][0]["trade_date"] == TODAY
    assert result["rows"][0]["fetch_date"] == TODAY


def test_query_unknown_table_is_param_error(pg_test):
    _init(pg_test)
    result = query_board_data(table="not_a_table")
    assert result["status"] == "error"
    assert "not_a_table" in result["error"]
    assert "zt_pool" in result["error"]  # 错误信息列出可选表


def test_query_rejects_bad_date_param(pg_test):
    _init(pg_test)
    result = query_board_data(table="zt_pool", trade_date="2024-13-45")
    assert result["status"] == "error"


# ------------------------------------------------- sw_industry_class（issue #256）

class _SeededSwClass:
    """写入 sw 成分字典与名称表种子（直写测试库，属测试夹具非生产路径）。"""

    def __init__(self, dsn):
        self.dsn = dsn

    def __call__(self, classes, meta=()):
        from psycopg2.extras import execute_values

        conn = psycopg2.connect(self.dsn)
        with conn.cursor() as cur:
            if meta:
                execute_values(
                    cur,
                    "INSERT INTO sw_industry_meta (industry_code, name, level)"
                    " VALUES %s",
                    list(meta),
                )
            if classes:
                execute_values(
                    cur,
                    "INSERT INTO sw_industry_class"
                    " (source_system, stock_code, board_code, effective_date)"
                    " VALUES %s",
                    list(classes),
                )
        conn.commit()
        conn.close()


def test_sw_class_point_in_time_and_level_names(pg_test):
    _init(pg_test)
    _SeededSwClass(pg_test)(
        [
            ("sw", "600519", "110101", "20200101"),  # 三级码：一级 110000 / 二级 110100
            ("sw", "600519", "220100", "20240101"),  # 换口径：最新生效日 20240101
            ("sw", "000001", "480100", "20240101"),
        ],
        meta=[("110000", "农林牧渔", 1), ("110100", "种植业", 2),
              ("220000", "基础化工", 1), ("220100", "化学原料", 2),
              ("480000", "银行", 1), ("480100", "银行Ⅱ", 2)],
    )

    # point-in-time：20230101 当日 600519 仍归 110101（edition 20200101）
    early = query_board_data(table="sw_industry_class", trade_date="20230101",
                             code="600519")
    assert early["status"] == "ok"
    assert early["table"] == "sw_industry_class"
    assert early["basis"] == "point_in_time"
    assert early["source_system"] == "sw"
    assert early["count"] == 1
    row = early["rows"][0]
    assert row["stock_code"] == "600519"
    assert row["board_code"] == "110101"
    assert row["effective_date"] == "20200101"
    assert row["level1_code"] == "110000" and row["level1_name"] == "农林牧渔"
    assert row["level2_code"] == "110100" and row["level2_name"] == "种植业"

    # 换口径后：同一股票返回 20240101 生效的新行业
    later = query_board_data(table="sw_industry_class", trade_date="20240101",
                             code="600519")
    new = later["rows"][0]
    assert new["board_code"] == "220100"
    assert new["effective_date"] == "20240101"
    assert new["level1_code"] == "220000" and new["level1_name"] == "基础化工"
    assert new["level2_code"] == "220100" and new["level2_name"] == "化学原料"


def test_sw_class_unmatched_and_out_of_scope_codes(pg_test):
    _init(pg_test)
    _SeededSwClass(pg_test)(
        [
            ("sw", "600519", "110101", "20200101"),
            ("em", "600520", "110101", "20200101"),  # em 留档不参与
        ],
    )
    # 字典无该股归属（Universe 外）→ count 0 非错误
    result = query_board_data(table="sw_industry_class", trade_date="20240101",
                              code="999999")
    assert result["status"] == "ok"
    assert result["count"] == 0 and result["rows"] == []
    # em 体系行不返回
    em = query_board_data(table="sw_industry_class", trade_date="20240101",
                          code="600520")
    assert em["count"] == 0
    # 生效日前无任何行 → count 0
    before = query_board_data(table="sw_industry_class", trade_date="20190101")
    assert before["count"] == 0
    assert before["trade_date"] == "20190101"


def test_sw_class_defaults_to_latest_effective_date_and_missing_names(pg_test):
    _init(pg_test)
    _SeededSwClass(pg_test)(
        [("sw", "600519", "480100", "20240101"),
         ("sw", "600520", "110101", "20220101")],
    )
    result = query_board_data(table="sw_industry_class")
    assert result["status"] == "ok"
    assert result["trade_date"] == "20240101"  # 缺省取字典 max(effective_date)
    assert result["count"] == 2
    codes = [r["stock_code"] for r in result["rows"]]
    assert codes == sorted(codes)  # stock_code 升序，截断点稳定
    # 名称表缺码 → 名称 null（不伪造），代码仍由行业码前缀派生
    row = next(r for r in result["rows"] if r["stock_code"] == "600519")
    assert row["level1_code"] == "480000" and row["level1_name"] is None
    assert row["level2_code"] == "480100" and row["level2_name"] is None


def test_sw_class_truncates_over_result_budget(pg_test):
    _init(pg_test)
    _SeededSwClass(pg_test)(
        [("sw", f"{600000 + i:06d}", "480100", "20240101") for i in range(600)],
    )
    result = query_board_data(table="sw_industry_class", trade_date="20240101")
    assert result["status"] == "ok"
    assert result.get("truncated") is True
    assert "截断" in result["note"]
    assert result["count"] == len(result["rows"])
    assert 0 < result["count"] < 600
    # 截断从 stock_code 序末尾开始，保留的是最小的一段
    assert result["rows"][0]["stock_code"] == "600000"
    assert result["rows"][-1]["stock_code"] < "600599"


def test_query_auction_snapshot_readonly_whitelisted(pg_test):
    """auction_snapshot 进 query_board_data 白名单（issue #340）：只读、代码列 thscode。"""
    from qstock_cli.repository import upsert_auction_snapshot

    _init(pg_test)
    conn = psycopg2.connect(pg_test)
    written = upsert_auction_snapshot(
        conn,
        TODAY,
        [
            {
                "thscode": "600519.SH",
                "ticker": "600519",
                "name": "贵州茅台",
                "auction_price": 1490.0,
                "auction_pct": 0.24,
            }
        ],
        "fuyao",
    )
    conn.close()
    assert written == 1
    result = query_board_data(
        table="auction_snapshot", trade_date=TODAY, code="600519.SH"
    )
    assert result["status"] == "ok"
    assert result["table"] == "auction_snapshot"
    assert result["count"] == 1
    row = result["rows"][0]
    assert row["thscode"] == "600519.SH"
    assert row["trade_date"] == TODAY
    assert row["auction_price"] == 1490.0
    assert row["source"] == "fuyao"
    assert "id" not in row and "created_at" not in row  # 内部列不外泄
    miss = query_board_data(
        table="auction_snapshot", trade_date=TODAY, code="000001.SZ"
    )
    assert miss["status"] == "ok"
    assert miss["count"] == 0
