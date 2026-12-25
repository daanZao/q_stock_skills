"""妙想一致预期规格化解析/校验器接缝测试（issue #442，ADR 0037）。

只读 `rawTable`：元 ÷10000 → 万元、yoy 百分数值原值；双 DTO 排布；
未来日 headName 过滤；显式 FY1 + yoy 恒等式（0.5%）+ 单位确认；
实体缺漏/多塞按 partial_error 披露。
"""

from decimal import Decimal

from qstock_cli.adapters.mx_consensus_adapter import (
    QUERY_VERSION,
    build_consensus_query,
    parse_consensus_response,
)
from tests.support.mx_fixtures import consensus_body, fy1_field, fy2_field

CODES = ["300308", "300502", "002463", "600183", "002371"]
NAMES = [
    ("300308", "中际旭创"),
    ("300502", "新易盛"),
    ("002463", "沪电股份"),
    ("600183", "生益科技"),
    ("002371", "北方华创"),
]


def test_fixed_template_and_query_version() -> None:
    assert QUERY_VERSION == "mx-consensus-v1"
    query = build_consensus_query(NAMES, 2026)
    assert query == (
        "中际旭创(300308)、新易盛(300502)、沪电股份(002463)、"
        "生益科技(600183)、北方华创(002371)，这5只股票2026年度"
        "机构一致预测归属母公司净利润(FY1)、"
        "机构一致预测归属母公司净利润(FY2)及"
        "机构一致预测归属母公司净利润同比增长率(FY2)"
    )


def test_dual_layout_parses_rawtable_units_identity_and_as_of() -> None:
    body = consensus_body(CODES)
    result = parse_consensus_response(body, CODES, "20261225")
    assert result["ok"] is True
    assert result["missing_codes"] == []
    assert result["unexpected_entities"] == []
    assert result["as_of_date"] == "20261224"

    rows = {(r["stock_code"], r["target_fiscal_year"]): r for r in result["rows"]}
    assert len(rows) == 10  # FY1 + FY2 各 5 只

    fy1 = rows[("300308", 2026)]
    fy2 = rows[("300308", 2027)]
    assert fy1["as_of_date"] == "20261224"
    assert fy1["query_version"] == QUERY_VERSION
    assert fy1["net_profit_forecast_wan"] == Decimal("3394284.9167")
    assert fy1["yoy_pct"] is None
    assert fy2["net_profit_forecast_wan"] == Decimal("6903447.4583")
    assert fy2["yoy_pct"] == Decimal("103.3844")
    assert rows[("002371", 2026)]["net_profit_forecast_wan"] == Decimal("704738.7500")
    assert rows[("002371", 2027)]["yoy_pct"] == Decimal("50.1558")


def test_future_headnames_are_filtered_and_latest_valid_date_selected() -> None:
    # yoy 日度序列首部有未来日前向填充点；水平表月度点也含未来日。
    body = consensus_body(
        CODES,
        level_headnames=["2026-12-31", "2026-12-24", "2026-11-30"],
        yoy_headnames=["2026-12-31", "2026-12-25", "2026-12-24", "2026-12-23"],
        fy1_raw={"300308": "33942849166.666664"},
    )
    result = parse_consensus_response(body, CODES, "20261224")
    assert result["ok"] is True
    assert result["as_of_date"] == "20261224"
    assert sorted(result["future_dates_filtered"]) == ["20261225", "20261231"]
    row = next(
        r for r in result["rows"]
        if r["stock_code"] == "300308" and r["target_fiscal_year"] == 2026
    )
    assert row["net_profit_forecast_wan"] == Decimal("3394284.9167")


def test_yoy_identity_failure_rejects_whole_batch() -> None:
    body = consensus_body(
        CODES,
        yoy={"300308": "200.000000000000"},  # FY2/(1+2) != FY1
    )
    result = parse_consensus_response(body, CODES, "20261225")
    assert result["ok"] is False
    assert result["rows"] == []
    assert result["error_kind"] == "validation_failed"
    assert "yoy" in result["error"]


def test_explicit_fy1_missing_rejects_whole_batch() -> None:
    body = consensus_body(CODES, omit_fy1=True)
    result = parse_consensus_response(body, CODES, "20261225")
    assert result["ok"] is False
    assert result["rows"] == []
    assert "FY1" in result["error"]


def test_rawtable_missing_or_unit_unconfirmed_rejects_whole_batch() -> None:
    body = consensus_body(CODES)
    dtos = body["data"]["data"]["searchDataResultDTO"]["dataTableDTOList"]
    del dtos[0]["rawTable"]
    result = parse_consensus_response(body, CODES, "20261225")
    assert result["ok"] is False and result["rows"] == []

    body2 = consensus_body(CODES)
    dtos2 = body2["data"]["data"]["searchDataResultDTO"]["dataTableDTOList"]
    dtos2[0]["fieldSet"][0]["unitName"] = "万元"
    result2 = parse_consensus_response(body2, CODES, "20261225")
    assert result2["ok"] is False and result2["rows"] == []
    assert "单位" in result2["error"]

    body3 = consensus_body(CODES)
    dtos3 = body3["data"]["data"]["searchDataResultDTO"]["dataTableDTOList"]
    dtos3[-1]["fieldSet"][0]["unitName"] = "元"
    result3 = parse_consensus_response(body3, CODES, "20261225")
    assert result3["ok"] is False and result3["rows"] == []
    assert "单位" in result3["error"]


def test_all_headnames_future_rejects_batch() -> None:
    body = consensus_body(
        CODES,
        level_headnames=["2026-12-28"],
        yoy_headnames=["2026-12-28"],
    )
    result = parse_consensus_response(body, CODES, "20261225")
    assert result["ok"] is False
    assert result["rows"] == []
    assert result["as_of_date"] is None


def test_missing_entity_is_partial_error_with_valid_rows_kept() -> None:
    body = consensus_body(CODES[:4])
    result = parse_consensus_response(body, CODES, "20261225")
    assert result["ok"] is True
    assert result["missing_codes"] == ["002371"]
    assert result["unexpected_entities"] == []
    assert {r["stock_code"] for r in result["rows"]} == set(CODES[:4])


def test_unexpected_entity_is_disclosed_but_not_written() -> None:
    # 额外返回非请求实体：剔除并披露，不影响已请求实体行落库。
    body = consensus_body(CODES[:4])
    dtos = body["data"]["data"]["searchDataResultDTO"]["dataTableDTOList"]
    dtos.append({
        "code": "01398.HK",
        "entityName": "工商银行(01398.HK)",
        "fieldSet": [fy1_field(), fy2_field()],
        "rawTable": {
            "100000000031117": ["10000000000"],
            "100000000031098": ["15000000000"],
            "headName": ["2026-12-24"],
        },
        "table": {"headName": ["2026-12-24(月)"]},
    })
    yoy_dto = next(
        d for d in dtos
        if d["entityName"] == "一致预测归属母公司净利润同比增长率(FY2)"
    )
    yoy_dto["rawTable"]["工商银行(01398.HK)"] = ["50.0"]
    yoy_dto["table"]["工商银行(01398.HK)"] = ["x"]
    result = parse_consensus_response(body, CODES[:4], "20261225")
    assert result["ok"] is True
    assert result["unexpected_entities"] == ["01398.HK"]
    assert {r["stock_code"] for r in result["rows"]} == set(CODES[:4])


def test_all_requested_entities_missing_is_hard_rejection() -> None:
    body = consensus_body(["600519", "000001"])
    result = parse_consensus_response(body, CODES, "20261225")
    assert result["ok"] is False
    assert result["rows"] == []
    assert result["error_kind"] == "validation_failed"


def test_non_numeric_rawtable_rejects_batch() -> None:
    body = consensus_body(CODES, fy1_raw={"300308": "not-a-number"})
    result = parse_consensus_response(body, CODES, "20261225")
    assert result["ok"] is False
    assert result["rows"] == []
