"""测试用妙想响应构造器（issue #442）：按 2026-12-25 T7P 探针工件与
2026-12-24 #420 探针字段形状手写，非真实录制、零网络。
"""

from decimal import Decimal

TODAY = "2026-12-24"

CONSENSUS_NAMES = {
    "300308": "中际旭创",
    "300502": "新易盛",
    "002463": "沪电股份",
    "600183": "生益科技",
    "002371": "北方华创",
}

# 2026-12-25 T7P 工件值（rawTable 元 / yoy 百分数值原值）
PROBE_VALUES = {
    "300308": ("33942849166.666664", "69034474583.33333", "103.384442609300"),
    "300502": ("19183123125", "37944603125", "97.802010015500"),
    "002463": ("7519438333.333333", "12250281111.11111", "62.914842413200"),
    "600183": ("8355058823.529411", "12706882352.941177", "52.086090850200"),
    "002371": ("7047387500", "10582062500", "50.155820153200"),
}


def _field(return_code, return_name, source, *, unit="1", unit_name=None,
           granularity="MONTH", start_date="2026-01-01 00:00:00",
           end_date="2026-12-24 00:00:00", fixed="StartDate={0},EndDate={1},Period={2}",
           unit_desc=None):
    return {
        "returnCode": return_code,
        "returnName": return_name,
        "classCode": "007102",
        "matchWord": return_name,
        "checkedRelatedIndicators": True,
        "startDate": start_date,
        "endDate": end_date,
        "fuzzy": False,
        "dateGranularity": granularity,
        "defineType": -1,
        "isLoopN": False,
        "fixedParamValue": fixed,
        "quantType": "2",
        "isGroup": False,
        "returnSourceCode": source,
        "returnSourceName": return_name,
        "graph": "0",
        "unit": unit,
        "tableType": "1",
        "unitName": unit_name,
        "unitDesc": unit_desc,
        "dcsdField": False,
    }


def fy1_field():
    return _field(
        "100000000031117", "一致预测归属母公司净利润(FY1)",
        "YZYCGSMGSJLRFY1",
    )


def fy2_field():
    return _field(
        "100000000031098", "一致预测归属母公司净利润(FY2)",
        "YZYCGSMGSJLRFY2",
    )


def fy2_yoy_field():
    return _field(
        "100000000042690", "一致预测归属母公司净利润同比增长率(FY2)",
        "AVGNP_YOY", unit_name="%", unit_desc="10802:%:%", granularity="DAY",
        fixed="TradeDate={0}",
    )


def entity_label(code, names=None):
    name = (names or CONSENSUS_NAMES).get(code, f"票{code}")
    suffix = "SH" if code.startswith(("6", "9")) else ("BJ" if code.startswith(("4", "8")) else "SZ")
    return f"{name}({code}.{suffix})"


def consensus_body(
    codes,
    *,
    names=None,
    as_of="2026-12-24",
    level_headnames=None,
    yoy_headnames=None,
    fy1_raw=None,
    fy2_raw=None,
    yoy=None,
    start_date="2026-01-01 00:00:00",
    end_date=None,
    omit_fy1=False,
    include_yoy=True,
    extra_dtos=None,
):
    """构造一致预期 mx-data 响应：每票 1 个水平 DTO（实体×指标列）+ 1 个日度同比 DTO。"""
    codes = list(codes)
    level_dates = list(level_headnames or [as_of])
    yoy_dates = list(yoy_headnames or [as_of])
    end_date = end_date or f"{as_of} 00:00:00"
    dtos = []
    yoy_raw = {}
    for idx, code in enumerate(codes):
        default_fy1, default_fy2, default_yoy = PROBE_VALUES.get(
            code,
            (
                str(10_000_000_000 + idx * 1_000_000_000),
                str(15_000_000_000 + idx * 1_500_000_000),
                "50.000000000000",
            ),
        )
        fy1_val = (
            fy1_raw.get(code, default_fy1)
            if isinstance(fy1_raw, dict)
            else (fy1_raw if fy1_raw is not None else default_fy1)
        )
        fy2_val = (
            fy2_raw.get(code, default_fy2)
            if isinstance(fy2_raw, dict)
            else (fy2_raw if fy2_raw is not None else default_fy2)
        )
        yoy_val = (
            yoy.get(code, default_yoy)
            if isinstance(yoy, dict)
            else (yoy if yoy is not None else default_yoy)
        )
        fields = [fy2_field() if not omit_fy1 else fy2_field()]
        if not omit_fy1:
            fields = [fy1_field(), fy2_field()]
        raw_table = {
            "100000000031098": [str(fy2_val)] * len(level_dates),
        }
        table = {
            "100000000031098": ["x"] * len(level_dates),
        }
        if not omit_fy1:
            raw_table["100000000031117"] = [str(fy1_val)] * len(level_dates)
            table["100000000031117"] = ["x"] * len(level_dates)
        raw_table["headName"] = list(level_dates)
        table["headName"] = [f"{d}(月)" for d in level_dates]
        label = entity_label(code, names)
        suffix = "SH" if code.startswith(("6", "9")) else "SZ"
        dtos.append({
            "code": f"{code}.{suffix}",
            "entityName": label,
            "field_primary": fields[0],
            "fieldSet": fields,
            "dataUpdate": {f"{level_dates[0]}(月)": False},
            "rawTable": raw_table,
            "table": table,
            "truncateRawTable": {},
        })
        yoy_raw[entity_label(code, names)] = [str(yoy_val)] * len(yoy_dates)
    if include_yoy:
        fields = [fy2_yoy_field()]
        dtos.append({
            "code": f"{codes[0]}.SZ" if codes else "000000.SZ",
            "entityName": "一致预测归属母公司净利润同比增长率(FY2)",
            "field_primary": fields[0],
            "fieldSet": fields,
            "dataUpdate": {yoy_dates[0]: False},
            "rawTable": {**yoy_raw, "headName": list(yoy_dates)},
            "table": {
                **{k: ["x"] * len(yoy_dates) for k in yoy_raw},
                "headName": [f"{d}(日)" for d in yoy_dates],
            },
            "truncateRawTable": {},
        })
    if extra_dtos:
        dtos.extend(extra_dtos)
    return {
        "success": True,
        "status": 0,
        "code": 0,
        "message": "ok",
        "data": {
            "requestId": None,
            "message": "OK",
            "code": 0,
            "data": {
                "protocolType": "SEARCH_DATA",
                "tableTruncated": False,
                "searchDataResultDTO": {
                    "dataTableDTOList": dtos,
                    "condition": {
                        "search_data_task_0": [
                            "".join((names or CONSENSUS_NAMES).get(c, c) for c in codes),
                            "一致预测归属母公司净利润(FY1)一致预测归属母公司净利润同比增长率(FY2)一致预测归属母公司净利润(FY2)",
                            f"{as_of[:4]}-01-01至{as_of[:4]}-12-31",
                        ],
                    },
                    "questionId": "fake-question-id",
                },
            },
        },
        "requestId": "fake-request-id",
    }


def flow_field(return_code, return_name, source, *, unit_name="元", start_date,
               end_date=None, metric=None):
    return {
        "returnCode": return_code,
        "returnName": return_name,
        "matchWord": return_name,
        "returnSourceCode": source,
        "startDate": start_date,
        "endDate": end_date or start_date,
        "dateGranularity": "DAY",
        "unit": "1",
        "unitName": unit_name,
        "unitDesc": f"101:{unit_name}:{unit_name}",
        "fixedParamValue": "TradeDate={0}",
        "tableType": "1",
    }


def flow_body(
    codes,
    *,
    names=None,
    trade_date="2026-12-24",
    minute="15:30",
    values=None,
    include_period=True,
    include_realtime=True,
    start_date=None,
    extra_entities=None,
):
    """构造主力资金流 mx-data 响应（#420 p2 形状：区间/日表 + 实时块）。"""
    codes = list(codes)
    names = names or CONSENSUS_NAMES
    start_date = start_date or f"{trade_date} 00:00:00"
    labels = {c: entity_label(c, names) for c in codes}
    default_values = {}
    for idx, code in enumerate(codes):
        default_values[code] = {
            "main": 50_008_768 + idx * 10_000,
            "super": 50_416_484 + idx * 10_000,
        }
    if values:
        for code, val in values.items():
            default_values[code] = {**default_values.get(code, {}), **val}
    dtos = []
    if include_period:
        main_field = flow_field(
            "100000000006404", "(区间)主力净流入资金", "PERIODMFDINFLOW",
            start_date=start_date,
        )
        super_field = flow_field(
            "327678", "超大单净流入资金", "SUPERDEAL_NETQ",
            start_date=start_date,
        )
        for fld, key, label in (
            (main_field, "main", "(区间)主力净流入资金"),
            (super_field, "super", "超大单净流入资金"),
        ):
            dtos.append({
                "code": f"{codes[0]}.SZ" if codes else "000000.SZ",
                "entityName": label,
                "field_primary": fld,
                "fieldSet": [fld],
                "rawTable": {
                    **{
                        labels[c]: [str(default_values[c][key])]
                        for c in codes
                    },
                    "headName": [trade_date],
                },
                "table": {
                    **{labels[c]: ["x"] for c in codes},
                    "headName": [f"{trade_date}(日)"],
                },
            })
    if include_realtime:
        minute_ts = f"{trade_date} {minute}"
        for code in codes:
            fields = [
                flow_field(
                    "f62", "主力净流入资金", "ZLJE_f62_3",
                    start_date=start_date, metric="main",
                ),
                flow_field(
                    "f66", "超大单净流入资金", "CDDJE_f66_3",
                    start_date=start_date, metric="super",
                ),
            ]
            dtos.append({
                "code": f"{code}.{'SH' if code.startswith(('6', '9')) else 'SZ'}",
                "entityName": labels[code],
                "title": f"{minute_ts}",
                "field_primary": fields[0],
                "fieldSet": fields,
                "rawTable": {
                    "f62": [str(default_values[code]["main"])],
                    "f66": [str(default_values[code]["super"])],
                    "headName": [minute_ts],
                },
                "table": {
                    "f62": ["x"],
                    "f66": ["x"],
                    "headName": [minute_ts],
                },
            })
    if extra_entities:
        for entity in extra_entities:
            flds = [
                flow_field("f62", "主力净流入资金", "ZLJE_f62_3",
                           start_date=start_date, metric="main"),
                flow_field("f66", "超大单净流入资金", "CDDJE_f66_3",
                           start_date=start_date, metric="super"),
            ]
            dtos.append({
                "code": entity,
                "entityName": entity,
                "title": f"{trade_date} {minute}",
                "field_primary": flds[0],
                "fieldSet": flds,
                "rawTable": {
                    "f62": ["-35079602"],
                    "f66": ["-73869026"],
                    "headName": [f"{trade_date} {minute}"],
                },
                "table": {
                    "f62": ["x"], "f66": ["x"],
                    "headName": [f"{trade_date} {minute}"],
                },
            })
    return {
        "success": True,
        "status": 0,
        "code": 0,
        "message": "ok",
        "data": {
            "requestId": None,
            "message": "OK",
            "code": 0,
            "data": {
                "protocolType": "SEARCH_DATA",
                "tableTruncated": False,
                "searchDataResultDTO": {
                    "dataTableDTOList": dtos,
                    "condition": {
                        "search_data_task_0": [
                            "".join(names.get(c, c) for c in codes),
                            "(区间)主力净流入资金超大单净流入资金主力净流入资金",
                            f"{trade_date}至{trade_date}",
                        ],
                    },
                    "questionId": "fake-flow-question-id",
                },
            },
        },
        "requestId": "fake-request-id",
    }


def decimal_of(value) -> Decimal:
    return Decimal(str(value))
