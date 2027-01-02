"""#470 T8 精确限价 cn_limit_bands_v1 与 Decimal ROUND_HALF_UP 手算金标（零 PG 零网络）。"""

from __future__ import annotations

from decimal import Decimal

import pytest

from qstock_factor.apply.limits import (
    LIMIT_RULE_TABLE_VERSION,
    exact_limit_prices,
    limit_band_ratio,
    limit_detection_for_day,
)


def test_limit_rule_table_version_constant() -> None:
    assert LIMIT_RULE_TABLE_VERSION == "cn_limit_bands_v1"


@pytest.mark.parametrize(
    ("code", "is_st", "date", "expected"),
    [
        ("600519", 0, "2020-08-23", Decimal("0.10")),
        ("000001", False, "2020-08-23", Decimal("0.10")),
        ("001234", False, "2021-01-01", Decimal("0.10")),
        ("002594", False, "2021-01-01", Decimal("0.10")),
        ("003816", False, "2021-01-01", Decimal("0.10")),
        ("sh.600519", False, "2026-12-01", Decimal("0.10")),
        # 创业板与切点 2020-08-24（含创业板 ST）
        ("300750", False, "2020-08-23", Decimal("0.10")),
        ("300750", False, "2020-08-24", Decimal("0.20")),
        ("301999", True, "2020-08-23", Decimal("0.10")),
        ("301999", True, "2020-08-24", Decimal("0.20")),
        ("300001", True, "2026-07-06", Decimal("0.20")),
        # 科创板全窗 20%（含科创 ST）
        ("688981", False, "2019-07-22", Decimal("0.20")),
        ("688981", True, "2020-01-01", Decimal("0.20")),
        ("688981", True, "2026-07-06", Decimal("0.20")),
        # 主板 ST 切点 2026-07-06
        ("600519", True, "2026-07-05", Decimal("0.05")),
        ("600519", 1, "2026-07-06", Decimal("0.10")),
        ("000001", True, "2026-07-05", Decimal("0.05")),
        ("000001", True, "2026-07-06", Decimal("0.10")),
    ],
)
def test_limit_band_ratio_segments(code: str, is_st: bool | int, date: str, expected: Decimal) -> None:
    assert limit_band_ratio(code, is_st=is_st, trade_date=date) == expected


def test_exact_limit_prices_decimal_half_up_and_missing() -> None:
    # 主板非 ST preclose=10.005, lim=0.10: 10.005*1.1=11.0055 -> 11.01；down 10.005*0.9=9.0045 -> 9.00 (HALF_UP)
    r = exact_limit_prices(10.005, lim=Decimal("0.10"))
    assert r["limit_up_raw"] == pytest.approx(11.01)
    assert r["limit_down_raw"] == pytest.approx(9.0)
    assert r["exact"] is True and r["missing_preclose"] is False

    # 10.00 * 1.05 = 10.50；10.00 * 0.95 = 9.50
    r2 = exact_limit_prices("10.00", lim=Decimal("0.05"))
    assert r2["limit_up_raw"] == pytest.approx(10.50) and r2["limit_down_raw"] == pytest.approx(9.50)

    # 临界 half-up 进位方向：3.335 * 1.1 = 3.6685 -> 3.67（float 二进制易错，Decimal 精确）
    r3 = exact_limit_prices(3.335, lim=Decimal("0.10"))
    assert r3["limit_up_raw"] == pytest.approx(3.67)

    for bad in (None, float("nan"), 0.0, -1.0):
        rb = exact_limit_prices(bad, lim=Decimal("0.10"))
        assert rb["limit_up_raw"] is None and rb["limit_down_raw"] is None
        assert rb["exact"] is False and rb["missing_preclose"] is True


def test_limit_detection_day_modes_and_missing_locks() -> None:
    # 股票 0: 正常非 ST；股票 1: 停牌/缺 preclose；股票 2: preclose 缺失开盘有值
    codes = ["600000", "300001", "600002"]
    preclose = [10.0, float("nan"), 20.0]
    open_raw = [11.0, 10.0, 22.0]
    is_st = [False, True, False]
    out = limit_detection_for_day(
        codes, preclose, open_raw, is_st,
        trade_date="2026-07-06", mode="exact_raw_limit_price",
    )
    assert out["limit_detection_mode"] == "exact_raw_limit_price"
    assert out["main_acceptance_eligible"] is True
    assert out["limit_up"][0] == pytest.approx(11.0)
    assert out["limit_down"][0] == pytest.approx(9.0)
    assert out["limit_up"][1] is None and out["limit_down"][1] is None
    assert out["limit_up"][2] == pytest.approx(22.0) and out["limit_down"][2] == pytest.approx(18.0)
    assert out["n_limit_price_missing_locked"] == 1

    deg = limit_detection_for_day(
        codes, [10.0, 10.0, 10.0], [10.8, 11.0, 9.2], [False, False, False],
        trade_date="2021-01-01", mode="ratio_approx_degraded",
    )
    assert deg["limit_detection_mode"] == "ratio_approx_degraded"
    assert deg["degraded"] is True and deg["main_acceptance_eligible"] is False
    # 阈值 lim - 0.002 = 0.098：0.8% / 8% 都不触板，需用 ratio_open 判断在调用方或返回 ratio
    assert "open_over_preclose_ratio" in deg
    assert deg["open_over_preclose_ratio"][1] == pytest.approx(1.1)
