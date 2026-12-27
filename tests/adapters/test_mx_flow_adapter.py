"""妙想个股主力资金流规格化解析/校验器接缝测试（issue #442，ADR 0037）。

三处时间归属校验（实时分钟戳 >= 15:00、startDate=当日、trade_date=采集日）、
实体白名单（只留请求批内 .SH/.SZ；.HK/.US 剔入 unexpected_entities）、
rawTable 元÷10000 → 万元与双布局（实体列/指标列）解析。
"""

from datetime import datetime
from decimal import Decimal

from qstock_cli.adapters.mx_flow_adapter import (
    build_flow_query,
    parse_flow_response,
)
from tests.support.mx_fixtures import flow_body

CODES = ["300308", "300502", "002463", "600183", "002371"]
REASONS = {code: "new_in" for code in CODES}


def test_query_template_is_fixed_and_entity_bounded() -> None:
    query = build_flow_query([
        ("300308", "中际旭创"), ("300502", "新易盛"),
    ])
    assert query == "中际旭创(300308)、新易盛(300502)，这2只股票今日主力净流入与超大单净流入"


def test_mixed_period_and_realtime_layouts_parse_rawtable_units() -> None:
    body = flow_body(CODES)
    result = parse_flow_response(body, CODES, "20261224", REASONS)
    assert result["ok"] is True
    assert result["missing_codes"] == []
    assert result["unexpected_entities"] == []
    rows = {r["stock_code"]: r for r in result["rows"]}
    assert set(rows) == set(CODES)
    r = rows["300308"]
    assert r["trade_date"] == "20261224"
    assert r["main_net_inflow_wan"] == Decimal("5000.8768")
    assert r["super_large_net_inflow_wan"] == Decimal("5041.6484")
    assert r["reason"] == "new_in"
    assert isinstance(r["as_of_ts"], datetime)
    assert r["as_of_ts"].hour == 15 and r["as_of_ts"].minute == 30
    assert rows["300502"]["main_net_inflow_wan"] == Decimal("5001.8768")


def test_multi_entity_realtime_block_with_title_minute_and_metric_columns() -> None:
    """#420 实测 DTO[2] 排布：headName=实体、列为 f62/f66、title=分钟戳。"""
    body = flow_body(CODES, include_period=False, include_realtime=False)
    dtos = body["data"]["data"]["searchDataResultDTO"]["dataTableDTOList"]
    from tests.support.mx_fixtures import flow_field, entity_label

    labels = [entity_label(c) for c in CODES]
    flds = [
        flow_field("f62", "主力净流入资金", "ZLJE_f62_3",
                   start_date="2026-12-24 00:00:00", metric="main"),
        flow_field("f66", "超大单净流入资金", "CDDJE_f66_3",
                   start_date="2026-12-24 00:00:00", metric="super"),
    ]
    dtos.append({
        "code": CODES[0] + ".SZ",
        "entityName": "2026-12-24 15:30",
        "title": "2026-12-24 15:30",
        "fieldSet": flds,
        "rawTable": {
            "f62": ["500087680", "500187680", "500287680", "500387680", "500487680"],
            "f66": ["504164848", "504264848", "504364848", "504464848", "504564848"],
            "headName": labels,
        },
        "table": {
            "f62": ["x"] * 5, "f66": ["x"] * 5,
            "headName": labels,
        },
    })
    result = parse_flow_response(body, CODES, "20261224", REASONS)
    assert result["ok"] is True, result.get("error")
    rows = {r["stock_code"]: r for r in result["rows"]}
    assert rows["300308"]["main_net_inflow_wan"] == Decimal("50008.7680")
    assert rows["300308"]["super_large_net_inflow_wan"] == Decimal("50416.4848")


def test_minute_timestamp_before_1500_rejects_batch() -> None:
    body = flow_body(CODES, minute="14:59")
    result = parse_flow_response(body, CODES, "20261224", REASONS)
    assert result["ok"] is False
    assert result["rows"] == []
    assert "15:00" in result["error"]


def test_startdate_not_today_rejects_batch() -> None:
    body = flow_body(CODES, start_date="2026-12-23 00:00:00")
    result = parse_flow_response(body, CODES, "20261224", REASONS)
    assert result["ok"] is False and result["rows"] == []
    assert "startDate" in result["error"] or "start_date" in result["error"]


def test_headname_date_not_trade_date_rejects_batch() -> None:
    body = flow_body(CODES, trade_date="2026-12-23")
    result = parse_flow_response(body, CODES, "20261224", REASONS)
    assert result["ok"] is False and result["rows"] == []


def test_rawtable_missing_or_unit_unconfirmed_rejects_batch() -> None:
    body = flow_body(CODES)
    dtos = body["data"]["data"]["searchDataResultDTO"]["dataTableDTOList"]
    del dtos[-1]["rawTable"]
    result = parse_flow_response(body, CODES, "20261224", REASONS)
    assert result["ok"] is False and result["rows"] == []

    body2 = flow_body(CODES)
    dtos2 = body2["data"]["data"]["searchDataResultDTO"]["dataTableDTOList"]
    dtos2[0]["fieldSet"][0]["unitName"] = "万元"
    result2 = parse_flow_response(body2, CODES, "20261224", REASONS)
    assert result2["ok"] is False and result2["rows"] == []
    assert "单位" in result2["error"]


def test_hk_entities_are_filtered_into_unexpected_entities() -> None:
    body = flow_body(CODES[:4], extra_entities=["01398.HK", "AAPL.US"])
    result = parse_flow_response(body, CODES[:4], "20261224", REASONS)
    assert result["ok"] is True
    assert result["unexpected_entities"] == ["01398.HK", "AAPL.US"]
    assert {r["stock_code"] for r in result["rows"]} == set(CODES[:4])


def test_missing_requested_code_is_disclosed_partial_error() -> None:
    body = flow_body(CODES[:4])
    result = parse_flow_response(body, CODES, "20261224", REASONS)
    assert result["ok"] is True
    assert result["missing_codes"] == ["002371"]
    assert {r["stock_code"] for r in result["rows"]} == set(CODES[:4])


def test_all_missing_or_missing_realtime_block_rejects_batch() -> None:
    body = flow_body(["600519"])
    result = parse_flow_response(body, CODES, "20261224", REASONS)
    assert result["ok"] is False and result["rows"] == []

    body2 = flow_body(CODES, include_realtime=False)
    result2 = parse_flow_response(body2, CODES, "20261224", REASONS)
    assert result2["ok"] is False and result2["rows"] == []


def test_reason_required_and_non_numeric_rawvalue_rejected() -> None:
    body = flow_body(CODES, values={"300308": {"main": "bad"}})
    result = parse_flow_response(body, CODES, "20261224", REASONS)
    assert result["ok"] is False and result["rows"] == []
