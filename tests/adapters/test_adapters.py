"""真实适配器的纯逻辑接缝测试：列映射与代码规则，不触网、不需要安装第三方库。

契约（issue #3）：baostock 兜底时拒绝北交所代码（4/8/9 开头）；缺列
（amplitude/turnover 等）置 null；缺失值不伪造。东财列映射（efinance/
akshare *_em/push2his）已随 issue #121（spec #111 收口）整体退役，本文件
只保留现存承载源的映射测试。
"""

import socket

import pytest

import qstock_cli.adapters  # noqa: F401 - 导入即装配全局 socket 超时（issue #88）

from qstock_cli.adapters._num import _money_cn
from qstock_cli.adapters._lhb_yyb import (
    map_lhb_yyb_capital_rows,
    map_lhb_yyb_most_rows,
)
from qstock_cli.adapters.baostock_adapter import (
    BaostockAdapter,
    map_astock_daily_rows,
    map_baostock_rows,
    map_minute60_rows,
    map_stock_basic_rows,
    map_weekly_rows,
    minute60_completeness,
)
from qstock_core.domain.codes import is_bse_code, to_baostock_code
from qstock_core.domain.errors import FetchError


def test_default_socket_timeout_assembled():
    """全局 socket 超时装配（issue #88，spec #86）：akshare 等第三方封装不透传
    timeout，requests/urllib3 在 timeout=None 时回落到 socket 默认值；
    导入 adapters 包即生效，连接挂死从无限阻塞变为 60s 有界失败。"""
    assert socket.getdefaulttimeout() == 60


def test_baostock_mapping_missing_columns_are_none():
    fields = "date,open,high,low,close,volume,amount,pctChg".split(",")
    rows = [["2024-01-05", "10.0", "10.5", "9.8", "10.2", "12345.0", "125000.5", "2.0"]]
    (bar,) = map_baostock_rows(fields, rows)
    assert bar["trade_date"] == "20240105"
    assert bar["close"] == 10.2
    assert bar["volume"] == 12345
    assert bar["change_percent"] == 2.0
    # baostock 无振幅/涨跌额/换手率列 → null，不伪造
    assert bar["amplitude"] is None
    assert bar["change_amount"] is None
    assert bar["turnover_rate"] is None


def test_astock_daily_mapping_full_row():
    """次晨批一把抓（issue #83）：字段映射 + adjustflag → adj + 前缀过滤。"""
    fields = ("date,code,open,high,low,close,preclose,volume,amount,adjustflag,"
              "turn,tradestatus,pctChg,peTTM,pbMRQ,psTTM,pcfNcfTTM,isST").split(",")
    rows = [
        ["2026-10-16", "sh.600519", "1700.0", "1720.0", "1690.0", "1710.0",
         "1700.0", "3000000", "5130000000", "3", "0.24", "1", "0.59",
         "20.0", "8.0", "5.0", "30.0", "0"],
        ["2026-10-16", "sz.002813", "26.38", "26.38", "26.38", "26.38",
         "26.38", "", "", "3", "", "0", "", "", "", "", "", "0"],
    ]
    bars = map_astock_daily_rows(fields, rows)
    assert len(bars) == 2
    normal, suspended = bars
    assert normal["stock_code"] == "600519"
    assert normal["trade_date"] == "20261016"
    assert normal["volume"] == 3000000  # 股口径透传（ADR 0008）
    assert normal["amount"] == 513000.0  # 元 → 万元（ADR 0006）
    assert normal["turnover_rate"] == 0.24  # turn 列映射
    assert normal["tradestatus"] == 1
    assert normal["adj"] == "none"  # adjustflag=3 不复权
    assert suspended["tradestatus"] == 0  # 停牌权威标注
    assert suspended["volume"] is None
    assert suspended["turnover_rate"] is None


def test_astock_daily_mapping_filters_non_a_share():
    fields = "date,code,close,volume,amount,adjustflag,turn,tradestatus,pctChg".split(",")
    rows = [
        ["2026-10-16", "sz.200002", "1", "1", "1", "3", "1", "1", "1"],  # 深 B 股
        ["2026-10-16", "sh.000001", "1", "1", "1", "3", "1", "1", "1"],  # 指数
        ["2026-10-16", "sz.300408", "1", "1", "1", "3", "1", "1", "1"],
    ]
    bars = map_astock_daily_rows(fields, rows)
    assert [b["stock_code"] for b in bars] == ["300408"]


def test_astock_daily_mapping_unknown_adjustflag_defaults_none():
    fields = "date,code,close,volume,amount,adjustflag,turn,tradestatus,pctChg".split(",")
    rows = [["2026-10-16", "sh.600519", "1", "1", "1", "", "1", "1", "1"]]
    (bar,) = map_astock_daily_rows(fields, rows)
    assert bar["adj"] == "none"


def test_bse_code_detection():
    assert is_bse_code("430047") and is_bse_code("830799") and is_bse_code("920001")
    assert not is_bse_code("600519") and not is_bse_code("000001") and not is_bse_code("300408")


def test_baostock_rejects_bse_code_before_any_network():
    # 不装 baostock 库也必须能明确拒绝（检查在 import 之前）
    with pytest.raises(FetchError, match="北交所"):
        BaostockAdapter().fetch_daily("920001", "20240101", "20240131")


def test_to_baostock_code():
    assert to_baostock_code("600519") == "sh.600519"
    assert to_baostock_code("000001") == "sz.000001"
    assert to_baostock_code("300408") == "sz.300408"
    assert to_baostock_code("688981") == "sh.688981"  # 科创板归 sh
    with pytest.raises(FetchError):
        to_baostock_code("110001")  # 未覆盖前缀明确报错


def test_baostock_rejects_market_snapshot():
    with pytest.raises(FetchError, match="不支持全市场快照"):
        BaostockAdapter().fetch_market_snapshot()


# --- 股票清单映射（issue #8）：baostock query_stock_basic 过滤 ---


def test_stock_basic_mapping_filters_b_share_index_and_delisted():
    fields = ["code", "code_name", "status"]
    rows = [
        ["sh.600519", "贵州茅台", "1"],  # 沪主板 A 股
        ["sz.000001", "平安银行", "1"],  # 深主板 A 股
        ["sz.300408", "三环集团", "1"],  # 创业板 A 股
        ["sz.200002", "万科B", "1"],     # 深圳 B 股 → 剔除
        ["sh.000001", "上证指数", "1"],  # 指数 → 剔除
        ["sz.399001", "深证成指", "1"],  # 深市指数同属 sz.3 前缀 → 剔除
        ["sh.600000", "浦发银行", "0"],  # 退市（status=0）→ 剔除
    ]
    assert map_stock_basic_rows(fields, rows) == [
        {"stock_code": "600519", "stock_name": "贵州茅台"},
        {"stock_code": "000001", "stock_name": "平安银行"},
        {"stock_code": "300408", "stock_name": "三环集团"},
    ]


def test_stock_basic_mapping_missing_status_kept():
    # status 列缺失时保留该行（不臆断）；前缀剥掉 sh./sz.
    fields = ["code", "code_name"]
    (row,) = map_stock_basic_rows(fields, [["sh.600519", "贵州茅台"]])
    assert row == {"stock_code": "600519", "stock_name": "贵州茅台"}


# --- 龙虎榜营业部两子表（issue #114，同花顺口径非东财） ---


def test_lhb_yyb_mapping():
    (cap,) = map_lhb_yyb_capital_rows(
        [{"序号": "1", "营业部名称": "机构专用",
          "累计参与金额": "6.59亿", "累计买入金额": "9785.87万"}])
    assert cap["rank"] == 1
    assert cap["seat_name"] == "机构专用"
    assert cap["total_amount"] == 65900.0  # 万元
    assert cap["buy_amount"] == 9785.87  # 万元
    (most,) = map_lhb_yyb_most_rows(
        [{"序号": "1", "营业部名称": "机构专用", "上榜次数": "10",
          "合计动用资金": "5.26亿", "年内买入股票只数": "5"}])
    assert most["appear_count"] == 10
    assert most["buy_amount"] == 52600.0  # 万元；上游口径为"合计动用资金"非纯买入
    assert most["buy_count"] == 5


def test_money_cn_formats():
    """中文金额 → 万元："亿"换算、"万"原值、"元"除万、无单位纯数字按万元计
    （上游实测推断）、缺失值 None（ADR 0006）。"""
    assert _money_cn("3.55亿") == 35500.0
    assert _money_cn("9785.87万") == 9785.87
    assert _money_cn("-8772.00元") == pytest.approx(-0.8772)
    assert _money_cn("9950.85") == 9950.85  # 无单位按万元
    assert _money_cn(9950.85) == 9950.85
    assert _money_cn(None) is None
    assert _money_cn("-") is None
    assert _money_cn("") is None


def test_baostock_rejects_all_board_sections():
    bs = BaostockAdapter()
    for fn in (bs.fetch_indices, bs.fetch_boards, bs.fetch_zt_pool,
               bs.fetch_strong_stocks, bs.fetch_lhb):
        with pytest.raises(FetchError, match="不支持"):
            fn("20240105")
    with pytest.raises(FetchError, match="不支持"):
        bs.fetch_index_spot("000688")


def test_baostock_fields_include_turn():
    """issue #112：单股日线 _FIELDS 补 turn，恢复换手率（个股/指数实测均可用）。"""
    from qstock_cli.adapters.baostock_adapter import _FIELDS

    assert "turn" in _FIELDS.split(",")


def test_baostock_mapping_turnover_rate_from_turn():
    fields = "date,open,high,low,close,volume,amount,pctChg,tradestatus,turn".split(",")
    rows = [["2026-10-20", "1321.01", "1335.00", "1316.14", "1331.88",
             "3413565", "4525398958.59", "0.5215", "1", "0.2731"]]
    (bar,) = map_baostock_rows(fields, rows)
    assert bar["turnover_rate"] == 0.2731  # 百分数口径直接入库
    assert bar["tradestatus"] == 1


def test_legacy_adjustment_adapter_surface_removed():
    """#234：旧 B 适配器链与旧因子映射退出，raw/qfq 现役入口保留。"""
    from qstock_cli import adapters
    from qstock_cli.adapters import baostock_adapter, base
    from qstock_cli.adapters.akshare_adapter import AkshareAdapter

    assert not hasattr(adapters, "default_adjustment_adapters")
    assert "default_adjustment_adapters" not in adapters.__all__
    assert not hasattr(base.AStockDailyAdapter, "fetch_daily_adjust_factor")
    assert not hasattr(baostock_adapter, "map_adjust_factor_rows")
    assert not hasattr(BaostockAdapter, "fetch_daily_adjust_factor")
    assert not hasattr(AkshareAdapter, "fetch_daily")
    assert hasattr(adapters, "default_daily_adapters")
    assert hasattr(adapters, "default_qfq_adapters")
    assert hasattr(adapters, "default_qfq_event_adapters")
    assert hasattr(BaostockAdapter, "fetch_astock_daily")
    assert hasattr(BaostockAdapter, "fetch_qfq_daily_events")
    assert hasattr(BaostockAdapter, "fetch_qfq_factor_history")


def test_qfq_factor_mapping_uses_fore_only():
    """#212/#234：单票 qfq 因子历史只映射 fore，不读取 back/adjustFacto(r)。"""
    from decimal import Decimal

    from qstock_cli.adapters.baostock_adapter import map_qfq_factor_rows

    fields = "code,dividOperateDate,foreAdjustFactor,backAdjustFactor,adjustFacto".split(",")
    rows = [["sh.600519", "2023-06-30", "0.898366", "6.889798", "0.988591"]]
    assert map_qfq_factor_rows(fields, rows) == [
        {
            "stock_code": "600519",
            "ex_date": "20230630",
            "foreAdjustFactor": Decimal("0.898366"),
        }
    ]


def test_baostock_raw_mapping_preserves_preclose_and_wan_amount():
    fields = "date,code,open,high,low,close,preclose,volume,amount,pctChg,tradestatus,turn".split(",")
    rows = [["2026-10-16", "sh.688300", "104.62", "105", "100", "102.70",
             "104.62", "1000", "10270000", "-1.8352", "1", "0.1"]]
    (raw,) = map_astock_daily_rows(fields, rows)
    (bar,) = map_baostock_rows(fields, rows)
    assert raw["preclose"] == 104.62
    assert bar["preclose"] == 104.62
    assert raw["amount"] == 1027.0
    assert bar["amount"] == 1027.0

# --- 60 分钟 / 周线字段串与映射（issue #363，spec #354，ADR 0030） ---


def test_minute60_and_weekly_field_strings_match_official_sets():
    from qstock_cli.adapters.baostock_adapter import (
        _MINUTE60_FIELDS,
        _WEEKLY_FIELDS,
    )

    assert _MINUTE60_FIELDS == (
        "date,time,code,open,high,low,close,volume,amount,adjustflag"
    )
    assert _WEEKLY_FIELDS == (
        "date,code,open,high,low,close,volume,amount,adjustflag,turn,pctChg"
    )


MINUTE60_FIELDS = (
    "date,time,code,open,high,low,close,volume,amount,adjustflag".split(",")
)
WEEKLY_FIELDS = (
    "date,code,open,high,low,close,volume,amount,adjustflag,turn,pctChg".split(",")
)


def test_minute60_mapping_field_by_field_with_null_degraded_columns():
    rows = [[
        "2026-01-05",
        "20260105103000000",
        "sh.600519",
        "10.1234567891",
        "10.2",
        "10.1",
        "10.15",
        "3000",
        "30500",
        "3",
    ]]
    (bar,) = map_minute60_rows(MINUTE60_FIELDS, rows)
    assert bar == {
        "stock_code": "600519",
        "trade_date": "20260105",
        "bar_time": "20260105103000000",
        "open": 10.1234567891,
        "high": 10.2,
        "low": 10.1,
        "close": 10.15,
        "preclose": None,
        "volume": 3000,  # 上游已是股，不换算（ADR 0008）
        "amount": 3.05,  # 元 → 万元 ÷10000（ADR 0006）
        "adjustflag": 3,
        "turnover_rate": None,
        "change_percent": None,
        "tradestatus": None,
        "isST": None,
    }


def test_minute60_mapping_derives_trade_date_from_time_prefix():
    """trade_date 取上游 17 位 time 前 8 位，不取 date 列（ADR 0030）。"""
    rows = [[
        "2026-01-05",
        "20260106103000000",
        "sh.600519",
        "1", "1", "1", "1", "1", "1", "3",
    ]]
    (bar,) = map_minute60_rows(MINUTE60_FIELDS, rows)
    assert bar["trade_date"] == "20260106"
    assert bar["bar_time"] == "20260106103000000"


def test_minute60_mapping_preserves_all_zero_suspension_bars():
    """停牌日 4 根全 0 行原样保留（#346 P8 实测），不过滤不臆造。"""
    rows = [
        ["2026-01-06", "20260106103000000", "sh.603359",
         "0", "0", "0", "0", "0", "0", "3"],
        ["2026-01-06", "20260106113000000", "sh.603359",
         "0", "0", "0", "0", "0", "0", "3"],
    ]
    bars = map_minute60_rows(MINUTE60_FIELDS, rows)
    assert len(bars) == 2
    assert [bar["bar_time"] for bar in bars] == [
        "20260106103000000",
        "20260106113000000",
    ]
    assert all(bar["trade_date"] == "20260106" for bar in bars)
    assert all(bar["close"] == 0.0 for bar in bars)
    assert all(bar["volume"] == 0 for bar in bars)
    assert all(bar["amount"] == 0.0 for bar in bars)


def test_minute60_mapping_empty_numeric_cells_are_none():
    rows = [[
        "2026-01-07", "20260107103000000", "sh.600519",
        "10", "10", "10", "10", "", "", "3",
    ]]
    (bar,) = map_minute60_rows(MINUTE60_FIELDS, rows)
    assert bar["volume"] is None
    assert bar["amount"] is None
    assert bar["open"] == 10.0


def test_weekly_mapping_field_by_field_with_null_degraded_columns():
    rows = [[
        "2026-01-09",
        "sh.600519",
        "1500.0",
        "1520.0",
        "1480.0",
        "1510.5",
        "45000",
        "68000000",
        "2",
        "1.25",
        "3.75",
    ]]
    (bar,) = map_weekly_rows(WEEKLY_FIELDS, rows)
    assert bar == {
        "stock_code": "600519",
        "trade_date": "20260109",
        "open": 1500.0,
        "high": 1520.0,
        "low": 1480.0,
        "close": 1510.5,
        "preclose": None,
        "volume": 45000,  # 上游已是股，不换算（ADR 0008）
        "amount": 6800.0,  # 元 → 万元 ÷10000（ADR 0006）
        "adjustflag": 2,
        "turnover_rate": 1.25,  # turn → turnover_rate
        "change_percent": 3.75,  # pctChg → change_percent
        "tradestatus": None,
        "isST": None,
    }


def test_weekly_mapping_preserves_suspended_week_turn_zero():
    """停牌周上游仍有行且 turn=0（官方文档口径），原样保留不丢弃。"""
    rows = [[
        "2025-12-26", "sh.603359",
        "0", "0", "0", "0", "0", "0", "2", "0", "0",
    ]]
    (bar,) = map_weekly_rows(WEEKLY_FIELDS, rows)
    assert bar["trade_date"] == "20251226"
    assert bar["turnover_rate"] == 0.0
    assert bar["change_percent"] == 0.0
    assert bar["volume"] == 0
    assert bar["amount"] == 0.0
    assert bar["preclose"] is None
    assert bar["tradestatus"] is None
    assert bar["isST"] is None


def test_weekly_mapping_empty_columns_are_none():
    rows = [[
        "2026-01-09", "sh.600519",
        "", "", "", "", "", "", "2", "", "",
    ]]
    (bar,) = map_weekly_rows(WEEKLY_FIELDS, rows)
    assert bar["open"] is None
    assert bar["high"] is None
    assert bar["low"] is None
    assert bar["close"] is None
    assert bar["volume"] is None
    assert bar["amount"] is None
    assert bar["turnover_rate"] is None
    assert bar["change_percent"] is None
    assert bar["adjustflag"] == 2

# --- 60 分钟完整性判据：每交易日 4 根（issue #363，spec #354 §2.4 / #346 P8） ---

# 独立于实现的字面量：bar 收盘时刻 10:30 / 11:30 / 14:00 / 15:00
_BAR_SUFFIXES = ("103000000", "113000000", "140000000", "150000000")


def _day_bars(day: str) -> list[dict]:
    return [
        {"trade_date": day, "bar_time": f"{day}{suffix}"}
        for suffix in _BAR_SUFFIXES
    ]


def test_minute60_completeness_accepts_four_bars_per_trading_day():
    rows = _day_bars("20260105") + _day_bars("20260106")

    result = minute60_completeness(rows)

    assert result["complete"] is True
    assert result["row_count"] == 8
    assert result["days"] == {"20260105": 4, "20260106": 4}
    assert result["missing_bars"] == {}
    assert result["missing_days"] == []
    assert result["unexpected_bars"] == []
    assert result["duplicate_bars"] == []
    assert result["invalid_bar_times"] == []


def test_minute60_completeness_counts_all_zero_suspension_day_complete():
    """停牌日 4 根全 0 行（#346 P8 实测）照常计为完整，不被过滤或当作缺失。"""
    raw = [
        ["2026-01-05", f"20260105{suffix}", "sh.600519",
         "10", "10", "10", "10", "100", "1000", "3"]
        for suffix in _BAR_SUFFIXES
    ] + [
        ["2026-01-06", f"20260106{suffix}", "sh.600519",
         "0", "0", "0", "0", "0", "0", "3"]
        for suffix in _BAR_SUFFIXES
    ]
    rows = map_minute60_rows(MINUTE60_FIELDS, raw)

    result = minute60_completeness(rows, expected_days=["20260105", "20260106"])

    assert result["complete"] is True
    assert result["days"] == {"20260105": 4, "20260106": 4}
    assert result["missing_bars"] == {}
    assert result["missing_days"] == []


def test_minute60_completeness_reports_missing_bar_in_day():
    rows = [
        row for row in _day_bars("20260105")
        if row["bar_time"] != "20260105140000000"
    ]

    result = minute60_completeness(rows, expected_days=["20260105"])

    assert result["complete"] is False
    assert result["days"] == {"20260105": 3}
    assert result["missing_bars"] == {"20260105": ["140000000"]}
    assert result["missing_days"] == []


def test_minute60_completeness_reports_missing_expected_day():
    rows = _day_bars("20260105")

    result = minute60_completeness(rows, expected_days=["20260105", "20260106"])

    assert result["complete"] is False
    assert result["missing_days"] == ["20260106"]
    assert result["missing_bars"] == {}
    assert result["days"] == {"20260105": 4}


def test_minute60_completeness_reports_duplicate_unexpected_and_invalid():
    rows = _day_bars("20260105")
    rows.append({"trade_date": "20260105", "bar_time": "20260105103000000"})
    rows.append({"trade_date": "20260105", "bar_time": "20260105100000000"})
    rows.append({"trade_date": "20260106", "bar_time": "2026010610300000"})

    result = minute60_completeness(rows)

    assert result["complete"] is False
    assert result["duplicate_bars"] == [["20260105", "20260105103000000"]]
    assert result["unexpected_bars"] == [["20260105", "20260105100000000"]]
    assert result["invalid_bar_times"] == [["20260106", "2026010610300000"]]
    assert result["missing_bars"] == {"20260106": list(_BAR_SUFFIXES)}


def test_minute60_completeness_requires_bar_time_prefix_match_trade_date():
    rows = [{"trade_date": "20260105", "bar_time": "20260106103000000"}]

    result = minute60_completeness(rows)

    assert result["complete"] is False
    assert result["invalid_bar_times"] == [["20260105", "20260106103000000"]]
    assert result["missing_bars"] == {"20260105": list(_BAR_SUFFIXES)}


def test_minute60_completeness_rejects_empty_rows():
    result = minute60_completeness([])

    assert result["complete"] is False
    assert result["row_count"] == 0
    assert result["days"] == {}


def test_minute_weekly_protocol_exposed_and_implemented_by_baostock():
    from qstock_cli import adapters
    from qstock_cli.adapters import base

    assert "MinuteWeeklyAdapter" in adapters.__all__
    assert adapters.MinuteWeeklyAdapter is base.MinuteWeeklyAdapter
    for method in ("fetch_qfq_minute60_result", "fetch_weekly_result"):
        assert callable(getattr(base.MinuteWeeklyAdapter, method))
        assert callable(getattr(BaostockAdapter, method))
    # 新能力走独立窄协议，不扩既有 QfqDailyAdapter（既有 fake 无需改动）
    assert not hasattr(base.QfqDailyAdapter, "fetch_qfq_minute60_result")
    assert not hasattr(base.QfqDailyAdapter, "fetch_weekly_result")
