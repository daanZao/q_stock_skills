"""指数 60 分钟线适配器解析测试（Spec #431 T11，ADR 0039）。"""

import json

from qstock_cli.adapters.sina_adapter import (
    parse_sina_index_minute60_text,
)
from qstock_cli.adapters.tencent_adapter import (
    parse_tencent_index_minute60_payload,
)


def _sina_text():
    rows = [
        {
            "day": "2026-12-24 10:30:00",
            "open": "3578.350",
            "high": "3579.780",
            "low": "3568.720",
            "close": "3571.560",
            "volume": "170211057",
            "amount": "241500000000",
        },
        {
            "day": "2026-12-24 11:30:00",
            "open": "3571.890",
            "high": "3586.270",
            "low": "3568.090",
            "close": "3574.930",
            "volume": "72353123",
            "amount": "102600000000",
        },
        {
            "day": "2026-12-24 14:00:00",
            "open": "3574.930",
            "high": "3580.640",
            "low": "3571.740",
            "close": "3576.800",
            "volume": "62939252",
            "amount": "89000000000",
        },
        {
            "day": "2026-12-24 15:00:00",
            "open": "3576.990",
            "high": "3583.720",
            "low": "3573.340",
            "close": "3583.720",
            "volume": "75262143",
            "amount": "106800000000",
        },
    ]
    return "=(" + json.dumps(rows) + ");"


def test_parse_sina_minute60_maps_units_and_17_digit_bar_time():
    rows = parse_sina_index_minute60_text(_sina_text())

    assert len(rows) == 4
    assert [r["bar_time"] for r in rows] == [
        "20261224103000000",
        "20261224113000000",
        "20261224140000000",
        "20261224150000000",
    ]
    assert rows[0]["trade_date"] == "20261224"
    # volume 原生股；amount 元 ÷10000 → 万元
    assert rows[0]["volume"] == 170211057
    assert rows[0]["amount"] == 24_150_000.0
    assert rows[0]["open"] == 3578.35
    assert rows[0]["close"] == 3571.56


def test_parse_tencent_minute60_maps_hands_to_shares_and_amount_null():
    payload = {
        "code": 0,
        "msg": "",
        "data": {
            "sz399001": {
                "m60": [
                    ["202612241030", "10480.32", "10485.59", "10494.35", "10442.43",
                     "221713499.90", {}, "89.6166"],
                    ["202612241130", "10484.97", "10458.79", "10556.88", "10455.79",
                     "89559451.34", {}, "36.1999"],
                    ["202612241400", "10459.34", "10471.77", "10498.69", "10439.16",
                     "69077957.64", {}, "27.9213"],
                    ["202612241500", "10471.98", "10478.06", "10490.67", "10457.04",
                     "95093664.06", {}, "38.4369"],
                ]
            }
        },
    }
    rows = parse_tencent_index_minute60_payload(payload, "sz399001")

    assert len(rows) == 4
    assert rows[0]["bar_time"] == "20261224103000000"
    # 列序为 open, close, high, low；volume 手×100 → 股；无 amount
    assert (rows[0]["open"], rows[0]["high"], rows[0]["low"], rows[0]["close"]) == (
        10480.32, 10494.35, 10442.43, 10485.59
    )
    assert rows[0]["volume"] == 22_171_349_990
    assert rows[0]["amount"] is None
    assert all(r["amount"] is None for r in rows)
    assert sum(r["volume"] for r in rows) == 47_544_457_294
