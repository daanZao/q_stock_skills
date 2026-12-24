"""query_financials 接缝测试（issue #434 / ADR 0035 §7–8）：真实 PG 测试库，纯读不补抓。

契约：按 6 位 A 股代码读三大报表（`income_statement` / `balance_sheet` /
`cash_flow_statement`），金额为万元（ADR 0006），`basic_eps` 为元/股不套万元，
上游 null（如银行 `operating_costs`）保持 null 不补零。

- `quarterly`：年累计差分出 Q1–Q3 单季（Q1 取原值、Q2=H1−Q1、Q3=Q3累计−H1），
  固定 Q1–Q3；资产负债表是时点值不做差分；基期缺失时字段留 null 并披露，不伪造。
- `annual`：取 FY 并去重（同一 `report_period` 的 annual/quarterly 两类型同值并存时
  保留 annual 行）。
- `as_of_date`：按法定披露截止日保守 PIT 过滤（Q1→当年0430、H1→当年0831、
  Q3→当年1031、FY→次年0430），显式声明 `report_date_ms` 不可信、不作时点判据。
- 缺行/缺季返回空字段并披露；参数错误走统一 error 契约，不连库。
"""

from decimal import Decimal

import psycopg2

from qstock_core.read_model.financials import (
    DEFAULT_FINANCIALS_LIMIT,
    MAX_FINANCIALS_LIMIT,
    query_financials,
)
from qstock_mcp import server
from tests.support.pg import ensure_schema

_INCOME_COLS = (
    "thscode, report_period, report_type, fiscal_year, fiscal_period,"
    " report_date_ms, operating_income, operating_costs,"
    " research_and_development_expenses, net_profit, basic_eps"
)


def _insert_income(conn, row: dict) -> None:
    with conn.cursor() as cur:
        cur.execute(
            f"INSERT INTO income_statement ({_INCOME_COLS})"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                row.get("thscode", "600519.SH"),
                row["report_period"],
                row.get("report_type", "quarterly"),
                row.get("fiscal_year", int(row["report_period"][:4])),
                row.get("fiscal_period"),
                row.get("report_date_ms"),
                row.get("operating_income"),
                row.get("operating_costs"),
                row.get("research_and_development_expenses"),
                row.get("net_profit"),
                row.get("basic_eps"),
            ),
        )


def _insert_balance(conn, row: dict) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO balance_sheet (thscode, report_period, report_type,"
            " fiscal_year, fiscal_period, report_date_ms, assets_total, cash)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                row.get("thscode", "600519.SH"),
                row["report_period"],
                row.get("report_type", "quarterly"),
                row.get("fiscal_year", int(row["report_period"][:4])),
                row.get("fiscal_period"),
                row.get("report_date_ms"),
                row.get("assets_total"),
                row.get("cash"),
            ),
        )


def _insert_cash_flow(conn, row: dict) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO cash_flow_statement (thscode, report_period, report_type,"
            " fiscal_year, fiscal_period, report_date_ms, act_cash_flow_net,"
            " financing_cash_flow_net)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                row.get("thscode", "600519.SH"),
                row["report_period"],
                row.get("report_type", "quarterly"),
                row.get("fiscal_year", int(row["report_period"][:4])),
                row.get("fiscal_period"),
                row.get("report_date_ms"),
                row.get("act_cash_flow_net"),
                row.get("financing_cash_flow_net"),
            ),
        )


def _connect_and_seed(pg_test, seeder):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    seeder(conn)
    conn.commit()
    return conn


def _seed_income_series(conn) -> None:
    """600519.SH：2024/2025 年报 + 2025Q1–2026Q3 年累计 + 20251231 两类型同值并存。"""
    for row in (
        {
            "report_period": "20241231",
            "report_type": "annual",
            "fiscal_period": "FY",
            "report_date_ms": 1746000000000,
            "operating_income": 100000.0,
            "net_profit": 5000.0,
            "basic_eps": 1.5,
        },
        {
            "report_period": "20251231",
            "report_type": "annual",
            "fiscal_period": "FY",
            "report_date_ms": 1776000000000,  # 2026-04 之后，不用于时点判定
            "operating_income": 120000.0,
            "operating_costs": 80000.0,
            "net_profit": 6000.0,
            "basic_eps": 1.8,
        },
        # 20251231 的 quarterly 行 = 年累计到 Q4（与 annual 同值并存）
        {
            "report_period": "20251231",
            "report_type": "quarterly",
            "fiscal_period": "Q4",
            "operating_income": 120000.0,
            "operating_costs": 80000.0,
            "net_profit": 6000.0,
            "basic_eps": 1.8,
        },
        {"report_period": "20250331", "fiscal_period": "Q1", "report_date_ms": 1746000000000,
         "operating_income": 30000.0, "net_profit": 1200.0, "basic_eps": 0.3},
        {"report_period": "20250630", "fiscal_period": "Q2", "operating_income": 65000.0,
         "net_profit": 2600.0, "basic_eps": 0.6},
        {"report_period": "20250930", "fiscal_period": "Q3", "operating_income": 100000.0,
         "net_profit": 4000.0, "basic_eps": 0.9},
        {"report_period": "20260331", "fiscal_period": "Q1", "report_date_ms": 1776600000000,
         "operating_income": 32000.0, "net_profit": 1300.0, "basic_eps": 0.32},
        {"report_period": "20260630", "fiscal_period": "Q2", "operating_income": 70000.0,
         "net_profit": 2900.0, "basic_eps": 0.7},
        {"report_period": "20260930", "fiscal_period": "Q3", "operating_income": 110000.0,
         "net_profit": 4700.0, "basic_eps": 1.1},
    ):
        _insert_income(conn, row)


def _seed_balance_series(conn) -> None:
    for row in (
        {"report_period": "20241231", "report_type": "annual", "fiscal_period": "FY",
         "assets_total": 900.0, "cash": 50.0},
        {"report_period": "20250331", "fiscal_period": "Q1",
         "assets_total": 1000.0, "cash": None},
        {"report_period": "20250630", "fiscal_period": "Q2", "assets_total": 1100.0},
        {"report_period": "20250930", "fiscal_period": "Q3", "assets_total": 1200.0},
        {"report_period": "20251231", "report_type": "annual", "fiscal_period": "FY",
         "assets_total": 1300.0},
        {"report_period": "20251231", "report_type": "quarterly", "fiscal_period": "Q4",
         "assets_total": 1300.0},
        {"report_period": "20260331", "fiscal_period": "Q1", "assets_total": 1400.0},
    ):
        _insert_balance(conn, row)


def _seed_cash_flow_series(conn) -> None:
    for row in (
        {"report_period": "20251231", "report_type": "annual", "fiscal_period": "FY",
         "act_cash_flow_net": 500.0, "financing_cash_flow_net": -30.0},
        {"report_period": "20250331", "fiscal_period": "Q1", "act_cash_flow_net": 100.0},
        {"report_period": "20250630", "fiscal_period": "Q2", "act_cash_flow_net": 250.0},
        {"report_period": "20250930", "fiscal_period": "Q3", "act_cash_flow_net": 400.0},
    ):
        _insert_cash_flow(conn, row)


def _seed_all(conn) -> None:
    _seed_income_series(conn)
    _seed_balance_series(conn)
    _seed_cash_flow_series(conn)


# ------------------------------------------------------- 基本读取 / 单位与口径元数据


def test_query_financials_returns_units_and_basis_metadata(pg_test):
    conn = _connect_and_seed(pg_test, _seed_all)
    conn.close()

    out = query_financials("600519")

    assert out["status"] == "ok"
    assert out["tool"] == "query_financials"
    assert out["params"] == {
        "stock_code": "600519",
        "statement": "all",
        "as_of_date": None,
        "limit": DEFAULT_FINANCIALS_LIMIT,
    }
    assert out["stock_code"] == "600519"
    assert out["thscode"] == "600519.SH"
    assert out["amount_unit"] == "万元"
    assert out["units"]["money"] == "万元"
    assert out["units"]["basic_eps"] == "元/股"
    assert "不补零" in out["units"]["note"]
    # report_date_ms 不可信的声明必须始终出现（即使未传 as_of_date）
    assert out["pit_basis"]["report_date_ms_trusted"] is False
    assert out["pit_basis"]["report_date_ms_used"] is False
    assert out["pit_basis"]["applied"] is False
    assert set(out["statements"]) == {"income", "balance", "cash_flow"}


def test_query_financials_statement_filter_and_metadata(pg_test):
    conn = _connect_and_seed(pg_test, _seed_all)
    conn.close()

    out = query_financials("600519", statement="balance")

    assert out["status"] == "ok"
    assert set(out["statements"]) == {"balance"}
    balance = out["statements"]["balance"]
    assert balance["table"] == "balance_sheet"


def test_annual_view_dedupes_same_period_two_report_types(pg_test):
    conn = _connect_and_seed(pg_test, _seed_all)
    conn.close()

    out = query_financials("600519", statement="income")
    annual = out["statements"]["income"]["annual"]

    assert [r["report_period"] for r in annual["rows"]] == ["20241231", "20251231"]
    assert annual["count"] == 2
    assert annual["deduped_report_periods"] == ["20251231"]
    row_2025 = annual["rows"][1]
    assert row_2025["report_type"] == "annual"
    assert row_2025["basis"] == "annual_fy"
    # 金额原样（库内已是万元），basic_eps 不套万元
    assert row_2025["operating_income"] == 120000.0
    assert row_2025["basic_eps"] == 1.8
    assert row_2025["report_type"] != "quarterly"


def test_annual_view_falls_back_to_quarterly_q4_when_annual_missing(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    _insert_income(conn, {
        "report_period": "20241231", "report_type": "quarterly",
        "fiscal_period": "Q4", "operating_income": 42000.0, "net_profit": 2100.0,
    })
    conn.commit()
    conn.close()

    out = query_financials("600519", statement="income")
    rows = out["statements"]["income"]["annual"]["rows"]
    assert len(rows) == 1
    assert rows[0]["report_period"] == "20241231"
    assert rows[0]["report_type"] == "quarterly"
    assert rows[0]["basis"] == "quarterly_q4_fy"
    assert rows[0]["operating_income"] == 42000.0


# ------------------------------------------------------- quarterly 单季差分 / 时点值


def test_quarterly_view_diffs_income_year_cumulative_into_q1_q3(pg_test):
    conn = _connect_and_seed(pg_test, _seed_all)
    conn.close()

    out = query_financials("600519", statement="income")
    quarterly = out["statements"]["income"]["quarterly"]

    assert [r["report_period"] for r in quarterly["rows"]] == [
        "20250331", "20250630", "20250930",
        "20260331", "20260630", "20260930",
    ]
    assert quarterly["count"] == 6
    by_period = {r["report_period"]: r for r in quarterly["rows"]}
    assert by_period["20250331"]["fiscal_quarter"] == "Q1"
    assert by_period["20250331"]["basis"] == "q1_as_reported"
    assert by_period["20250331"]["operating_income"] == 30000.0
    assert by_period["20250630"]["fiscal_quarter"] == "Q2"
    assert by_period["20250630"]["basis"] == "single_quarter_diff"
    assert by_period["20250630"]["operating_income"] == 35000.0  # 65000 − 30000
    assert by_period["20250630"]["net_profit"] == 1400.0  # 2600 − 1200
    assert by_period["20250930"]["operating_income"] == 35000.0  # 100000 − 65000
    assert by_period["20260331"]["operating_income"] == 32000.0
    assert by_period["20260630"]["operating_income"] == 38000.0  # 70000 − 32000
    assert by_period["20260930"]["operating_income"] == 40000.0  # 110000 − 70000
    # 固定取 Q1–Q3：20251231 的 Q4 年累计行不派生单季行
    assert "20251231" not in by_period
    assert all(r["fiscal_quarter"] in ("Q1", "Q2", "Q3") for r in quarterly["rows"])


def test_quarterly_view_diffs_cash_flow(pg_test):
    conn = _connect_and_seed(pg_test, _seed_all)
    conn.close()

    out = query_financials("600519", statement="cash_flow")
    rows = out["statements"]["cash_flow"]["quarterly"]["rows"]

    assert [r["act_cash_flow_net"] for r in rows] == [100.0, 150.0, 150.0]
    annual = out["statements"]["cash_flow"]["annual"]["rows"]
    assert [r["report_period"] for r in annual] == ["20251231"]
    assert annual[0]["financing_cash_flow_net"] == -30.0  # 负值保留符号


def test_quarterly_view_balance_sheet_is_point_in_time_without_diff(pg_test):
    conn = _connect_and_seed(pg_test, _seed_all)
    conn.close()

    out = query_financials("600519", statement="balance")
    quarterly = out["statements"]["balance"]["quarterly"]

    assert [r["report_period"] for r in quarterly["rows"]] == [
        "20250331", "20250630", "20250930", "20260331",
    ]
    by_period = {r["report_period"]: r for r in quarterly["rows"]}
    assert by_period["20250331"]["assets_total"] == 1000.0
    assert by_period["20250630"]["assets_total"] == 1100.0  # 时点值，不做差分
    assert by_period["20250930"]["assets_total"] == 1200.0
    assert by_period["20260331"]["assets_total"] == 1400.0
    assert all(r["basis"] == "point_in_time" for r in quarterly["rows"])
    annual = out["statements"]["balance"]["annual"]["rows"]
    assert [r["assets_total"] for r in annual] == [900.0, 1300.0]


# ------------------------------------------------------- PIT：法定披露截止日保守过滤


def test_as_of_date_filters_by_statutory_deadline_not_report_date_ms(pg_test):
    conn = _connect_and_seed(pg_test, _seed_all)
    conn.close()

    # 20260429：2025 年报（截止 20260430）与 2026Q1（截止 20260430）都还不可见
    before = query_financials("600519", statement="income", as_of_date="2026-04-29")
    assert before["status"] == "ok"
    assert before["as_of_date"] == "20260429"
    assert before["pit_basis"]["applied"] is True
    assert before["pit_basis"]["as_of_date"] == "20260429"
    assert "Q1(0331)→当年0430" in before["pit_basis"]["rule"]
    assert "FY(1231)→次年0430" in before["pit_basis"]["rule"]
    assert before["pit_basis"]["report_date_ms_trusted"] is False
    periods = [r["report_period"] for r in before["statements"]["income"]["annual"]["rows"]]
    assert periods == ["20241231"]  # 2024 年报截止 20250430 已可见
    qperiods = [r["report_period"] for r in before["statements"]["income"]["quarterly"]["rows"]]
    assert qperiods == ["20250331", "20250630", "20250930", "20251231"][:3]
    assert "20260331" not in qperiods

    # 20260430：2025 年报与 2026Q1 同时可见；尽管 2026Q1 的 report_date_ms 早于此日，
    # 20260429 时仍被拒（证明不使用 report_date_ms）
    on_deadline = query_financials("600519", statement="income", as_of_date="20260430")
    annual = [r["report_period"] for r in on_deadline["statements"]["income"]["annual"]["rows"]]
    assert annual == ["20241231", "20251231"]
    # 2025 年报 report_date_ms 晚于截止日，仍按截止日可见
    qperiods = [r["report_period"] for r in on_deadline["statements"]["income"]["quarterly"]["rows"]]
    assert qperiods == ["20250331", "20250630", "20250930", "20260331"]


def test_as_of_date_h1_and_q3_use_late_deadlines(pg_test):
    conn = _connect_and_seed(pg_test, _seed_all)
    conn.close()

    before_h1 = query_financials("600519", statement="income", as_of_date="20260830")
    qperiods = [r["report_period"] for r in before_h1["statements"]["income"]["quarterly"]["rows"]]
    assert "20260630" not in qperiods
    assert "20260331" in qperiods

    on_h1 = query_financials("600519", statement="income", as_of_date="20260831")
    qperiods = [r["report_period"] for r in on_h1["statements"]["income"]["quarterly"]["rows"]]
    assert "20260630" in qperiods
    assert "20260930" not in qperiods

    before_q3 = query_financials("600519", statement="income", as_of_date="20261030")
    qperiods = [r["report_period"] for r in before_q3["statements"]["income"]["quarterly"]["rows"]]
    assert "20260930" not in qperiods

    on_q3 = query_financials("600519", statement="income", as_of_date="20261031")
    qperiods = [r["report_period"] for r in on_q3["statements"]["income"]["quarterly"]["rows"]]
    assert "20260930" in qperiods


def test_as_of_date_excludes_unknown_period_pattern_and_discloses(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    _insert_income(conn, {
        "report_period": "20260228", "report_type": "annual",
        "fiscal_year": 2026, "operating_income": 1.0,
    })
    conn.commit()
    conn.close()

    out = query_financials("600519", statement="income", as_of_date="20261231")
    assert out["status"] == "ok"
    assert out["statements"]["income"]["annual"]["count"] == 0
    gaps = out["statements"]["income"]["data_gaps"]
    assert any(g["kind"] == "unknown_report_period_excluded"
               and g["report_period"] == "20260228" for g in gaps)


# ------------------------------------------------------- 银行 NULL 不补零


def test_bank_null_fields_are_preserved_not_zero_filled(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    for row in (
        {"thscode": "601398.SH", "report_period": "20251231", "report_type": "annual",
         "fiscal_period": "FY", "operating_costs": None, "net_profit": 400.0,
         "research_and_development_expenses": None},
        {"thscode": "601398.SH", "report_period": "20250331", "fiscal_period": "Q1",
         "operating_costs": None, "net_profit": 100.0},
        {"thscode": "601398.SH", "report_period": "20250630", "fiscal_period": "Q2",
         "operating_costs": 40.0, "net_profit": 220.0},
    ):
        _insert_income(conn, row)
    conn.commit()
    conn.close()

    out = query_financials("601398", statement="income")
    annual = out["statements"]["income"]["annual"]["rows"][0]
    assert annual["operating_costs"] is None
    assert annual["research_and_development_expenses"] is None
    assert annual["net_profit"] == 400.0
    quarterly = {r["report_period"]: r for r in out["statements"]["income"]["quarterly"]["rows"]}
    assert quarterly["20250331"]["operating_costs"] is None
    # Q1 缺 operating_costs → Q2 不得把缺失当 0 处理，字段仍为 null
    assert quarterly["20250630"]["operating_costs"] is None
    assert quarterly["20250630"]["net_profit"] == 120.0


# ------------------------------------------------------- 缺季 / 缺行披露，不伪造


def test_missing_quarter_basis_returns_null_fields_and_discloses(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    for row in (
        {"thscode": "000001.SZ", "report_period": "20250331", "fiscal_period": "Q1",
         "operating_income": 100.0, "net_profit": 10.0},
        {"thscode": "000001.SZ", "report_period": "20250930", "fiscal_period": "Q3",
         "operating_income": 300.0, "net_profit": 30.0},
    ):
        _insert_income(conn, row)
    conn.commit()
    conn.close()

    out = query_financials("000001", statement="income")
    assert out["status"] == "ok"
    quarterly = out["statements"]["income"]["quarterly"]
    # Q2 缺行不伪造，不补占位；仅 Q1 与基期缺失的 Q3 两行
    assert [r["report_period"] for r in quarterly["rows"]] == ["20250331", "20250930"]
    q1, q3 = quarterly["rows"]
    assert q1["operating_income"] == 100.0
    assert q3["basis"] == "missing_prior_cumulative"
    assert q3["operating_income"] is None
    assert q3["net_profit"] is None
    assert q3["basic_eps"] is None
    assert q3["missing_report_periods"] == ["20250630"]
    gaps = out["statements"]["income"]["data_gaps"]
    assert any(
        gap["kind"] == "missing_prior_cumulative"
        and gap["report_period"] == "20250930"
        and gap["missing_report_periods"] == ["20250630"]
        for gap in gaps
    )
    # 没有 annual 行：annual 空并披露
    assert out["statements"]["income"]["annual"]["count"] == 0
    assert any(
        gap["kind"] == "no_rows" and gap["series"] == "annual" for gap in gaps
    )


def test_no_rows_returns_empty_series_with_gap_disclosure(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()

    out = query_financials("300750")
    assert out["status"] == "ok"
    assert out["thscode"] == "300750.SZ"
    for name in ("income", "balance", "cash_flow"):
        statement = out["statements"][name]
        assert statement["annual"]["count"] == 0
        assert statement["annual"]["rows"] == []
        assert statement["quarterly"]["count"] == 0
        assert statement["quarterly"]["rows"] == []
        assert any(gap["kind"] == "no_rows" for gap in statement["data_gaps"])


# ------------------------------------------------------- limit / 参数校验 / 包装层


def test_limit_keeps_most_recent_rows_but_still_derives_bases(pg_test):
    conn = _connect_and_seed(pg_test, _seed_all)
    conn.close()

    out = query_financials("600519", statement="income", limit=2)
    quarterly = out["statements"]["income"]["quarterly"]
    assert [r["report_period"] for r in quarterly["rows"]] == ["20260630", "20260930"]
    # 即使只回最近 2 期，Q2/Q3 仍需基期数据完成差分
    assert [r["operating_income"] for r in quarterly["rows"]] == [38000.0, 40000.0]
    annual = out["statements"]["income"]["annual"]
    assert [r["report_period"] for r in annual["rows"]] == ["20241231", "20251231"]

    only_one = query_financials("600519", statement="income", limit=1)
    assert [r["report_period"] for r in only_one["statements"]["income"]["quarterly"]["rows"]] == [
        "20260930"
    ]
    assert only_one["statements"]["income"]["quarterly"]["rows"][0]["operating_income"] == 40000.0


def test_query_financials_rejects_bad_params_with_unified_error():
    bad_code = query_financials("not-a-code")
    assert bad_code["status"] == "error"
    assert bad_code["tool"] == "query_financials"
    assert bad_code["params"] == {
        "stock_code": "not-a-code",
        "statement": "all",
        "as_of_date": None,
        "limit": DEFAULT_FINANCIALS_LIMIT,
    }
    assert "error" in bad_code

    assert query_financials("900901")["status"] == "error"  # 非 A 股（沪 B）
    assert query_financials("600519", statement="profit")["status"] == "error"
    assert query_financials("600519", as_of_date="2026-13-45")["status"] == "error"
    assert query_financials("600519", limit=0)["status"] == "error"
    assert query_financials("600519", limit=-1)["status"] == "error"
    assert query_financials("600519", limit=True)["status"] == "error"
    assert query_financials("600519", limit="8")["status"] == "error"
    too_big = query_financials("600519", limit=MAX_FINANCIALS_LIMIT + 1)
    assert too_big["status"] == "error"
    assert "上限" in too_big["error"]


def test_mcp_tool_wrapper_roundtrip(pg_test):
    conn = _connect_and_seed(pg_test, _seed_income_series)
    conn.close()

    assert server.query_financials("600519", statement="income") == (
        query_financials("600519", statement="income")
    )
    assert server.query_financials("600519", statement="income", limit=1)[
        "statements"
    ]["income"]["quarterly"]["count"] == 1


def test_decimal_values_are_json_serializable(pg_test):
    import json

    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO income_statement (thscode, report_period, report_type,"
            " operating_income) VALUES ('600519.SH', '20251231', 'annual', %s)",
            (Decimal("12345.6789"),),
        )
    conn.commit()
    conn.close()

    out = query_financials("600519", statement="income")
    json.dumps(out, ensure_ascii=False)
    assert out["statements"]["income"]["annual"]["rows"][0]["operating_income"] == 12345.6789
