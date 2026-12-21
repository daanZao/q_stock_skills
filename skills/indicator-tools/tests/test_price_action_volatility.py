"""#338 price_action / volatility_state（proposal.1）测试。

只依赖标准库与指标脚本本身：不连 PG、不访问网络。
纯函数用例直接验证数值真值（ATR 首值/RMA、几何标签、20 点分位、MACD 四象限、
触发自参照防护），CLI 用例通过 main() + 内存 stdin/stdout 验证管道行为与退出码语义。
"""

import io
import json
import math
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import indicators  # noqa: E402


def _run(monkeypatch, capsys, payload, *argv):
    """以 payload 为 stdin 跑 main()，返回 (exit_code, 输出 JSON)。"""
    text = payload if isinstance(payload, str) else json.dumps(payload)
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    monkeypatch.setattr(sys, "argv", ["indicators.py", *argv])
    rc = indicators.main()
    return rc, json.loads(capsys.readouterr().out)


def _date(i):
    return (date(2026, 1, 1) + timedelta(days=i)).isoformat()


def _bar(i, o, h, l, c, amount=100.0):
    return {"trade_date": _date(i), "open": o, "high": h, "low": l, "close": c,
            "volume": 1000.0, "amount": amount}


def _bars(specs, amounts=None):
    """specs: [(open, high, low, close), ...]；amounts 缺省全 100。"""
    return [_bar(i, o, h, l, c, 100.0 if amounts is None else amounts[i])
            for i, (o, h, l, c) in enumerate(specs)]


def _payload(bars, code="600519", **extra):
    payload = {"status": "ok", "tool": "query_daily_qfq",
               "params": {"stock_code": code}, "rows": bars}
    payload.update(extra)
    return payload


FLAT_BAR = (10.0, 10.1, 9.9, 10.0)  # open == close，平盘（不出阳/阴线标签）


def _trend_bars(n, start=10.0, step=0.1, amount=100.0):
    """线性上涨日线：o = 前收，c = o + step，h = c + 0.05，l = o - 0.05。"""
    bars = []
    prev = start
    for i in range(n):
        o = prev
        c = o + step
        bars.append(_bar(i, round(o, 6), round(c + 0.05, 6),
                         round(o - 0.05, 6), round(c, 6), amount))
        prev = c
    return bars


def _flat_bars(n, price=10.0, amount=100.0):
    """一字横盘：OHLC 全等（非停牌行，volume 非 null）。"""
    return [_bar(i, price, price, price, price, amount) for i in range(n)]


def _assert_json_finite(obj):
    """输出必须 JSON 可序列化且无 NaN/Inf（零分母必须落成 null）。"""
    if isinstance(obj, dict):
        for v in obj.values():
            _assert_json_finite(v)
    elif isinstance(obj, list):
        for v in obj:
            _assert_json_finite(v)
    elif isinstance(obj, float):
        assert math.isfinite(obj), obj


# ---------------------------------------------------------------- ATR(14) 真值

class TestWilderAtr:
    def test_rma_hand_computed(self):
        """period=3 手算：首 ATR = TR[1..3] 均值，之后 RMA alpha=1/3。"""
        high = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0]
        low = [9.0] * 6
        close = [10.0, 10.0, 11.0, 12.0, 13.0, 14.0]
        atr = indicators.wilder_atr(high, low, close, period=3)
        # TR = [入样跳过, 2, 3, 4, 5, 6]
        assert atr[0] is None and atr[1] is None and atr[2] is None
        assert atr[3] == pytest.approx((2 + 3 + 4) / 3, abs=1e-9)
        assert atr[4] == pytest.approx(5 / 3 + 2 / 3 * 3.0, abs=1e-9)
        assert atr[5] == pytest.approx(6 / 3 + 2 / 3 * atr[4], abs=1e-9)

    def test_first_value_is_mean_of_next_14_tr(self):
        high = [11.0] * 16
        low = [9.0] * 16
        close = [10.0] * 16
        atr = indicators.wilder_atr(high, low, close, period=14)
        # TR[i>=1] = max(2, 1, 1) = 2 → 首个 ATR (index 14) = 2，RMA 保持 2
        assert all(v is None for v in atr[:14])
        assert atr[14] == pytest.approx(2.0, abs=1e-12)
        assert atr[15] == pytest.approx(2.0, abs=1e-12)

    def test_first_bar_tr_not_used_as_sample(self):
        """首根无 prev close 的 TR 不入样：第 0 根全幅 50 不影响首个 ATR。"""
        high = [60.0] + [11.0] * 14
        low = [10.0] + [9.0] * 14
        close = [10.0] + [10.0] * 14
        atr = indicators.wilder_atr(high, low, close, period=14)
        assert atr[13] is None          # 若把 TR[0]=50 计入，index 13 会有值
        assert atr[14] == pytest.approx(2.0, abs=1e-12)

    def test_warmup_nulls_when_series_too_short(self):
        atr = indicators.wilder_atr([11.0] * 14, [9.0] * 14, [10.0] * 14, period=14)
        assert len(atr) == 14 and all(v is None for v in atr)

    def test_atr_reaches_price_action_input_scale(self):
        """ATR 供 volatility_state 使用：39 根后 latest.atr14 非 null（见 CLI 用例）。"""
        assert indicators.VOLATILITY_WINDOWS["atr_period"] == 14


# ---------------------------------------------------------------- K 线几何与单根标签

class TestCandleGeometry:
    def test_large_bull_body(self):
        geo = indicators.candle_geometry(10.0, 11.0, 10.0, 10.9)
        assert geo["body"] == pytest.approx(0.9, abs=1e-9)
        assert geo["body_pct_of_range"] == pytest.approx(90.0, abs=1e-9)
        assert geo["upper_shadow_pct_of_range"] == pytest.approx(10.0, abs=1e-9)
        assert geo["lower_shadow_pct_of_range"] == pytest.approx(0.0, abs=1e-9)
        assert geo["direction"] == "bull"
        assert geo["tags"] == ["阳线", "大实体"]

    def test_doji_with_both_long_shadows_multi_tags(self):
        """十字星 + 长上影 + 长下影可同时成立（允许多标签）。"""
        geo = indicators.candle_geometry(10.0, 11.0, 9.0, 10.0)
        assert geo["body_pct_of_range"] == pytest.approx(0.0, abs=1e-9)
        assert geo["direction"] == "flat"
        assert geo["tags"] == ["十字星", "长上影", "长下影"]

    def test_long_upper_shadow(self):
        geo = indicators.candle_geometry(10.0, 11.0, 10.0, 10.2)
        assert geo["body_pct_of_range"] == pytest.approx(20.0, abs=1e-9)
        assert geo["upper_shadow_pct_of_range"] == pytest.approx(80.0, abs=1e-9)
        assert geo["tags"] == ["阳线", "长上影"]

    def test_long_lower_shadow(self):
        geo = indicators.candle_geometry(10.2, 10.2, 9.0, 10.0)
        assert geo["lower_shadow_pct_of_range"] == pytest.approx(100.0 / 1.2, abs=1e-4)
        assert "长下影" in geo["tags"] and "阴线" in geo["tags"]
        assert "长上影" not in geo["tags"]

    def test_shadow_ratio_threshold_requires_twice_body(self):
        """影线占全幅 50% 但不足 2×|body| → 不算长影。"""
        geo = indicators.candle_geometry(10.2, 12.0, 10.0, 11.0)
        assert geo["upper_shadow_pct_of_range"] == pytest.approx(50.0, abs=1e-9)
        assert "长上影" not in geo["tags"] and "大实体" not in geo["tags"]

    def test_large_body_boundary_at_60_pct(self):
        geo = indicators.candle_geometry(10.0, 11.0, 10.0, 10.6)
        assert geo["body_pct_of_range"] == pytest.approx(60.0, abs=1e-9)
        assert "大实体" in geo["tags"]

    def test_doji_body_boundary_at_10_pct(self):
        geo = indicators.candle_geometry(10.0, 11.0, 10.0, 10.1)
        assert geo["body_pct_of_range"] == pytest.approx(10.0, abs=1e-9)
        assert "十字星" in geo["tags"]

    def test_zero_range_is_safe(self):
        """全幅为 0（一字）不得除零：占比 null、无几何标签。"""
        geo = indicators.candle_geometry(10.0, 10.0, 10.0, 10.0)
        assert geo["body"] == 0.0
        assert geo["body_pct_of_range"] is None
        assert geo["upper_shadow_pct_of_range"] is None
        assert geo["lower_shadow_pct_of_range"] is None
        assert geo["direction"] == "flat"
        assert geo["tags"] == []


# ---------------------------------------------------------------- price_action CLI

ENGULF_BASE = [FLAT_BAR] * 8


class TestPriceActionEngulfing:
    def test_bullish_engulfing(self, monkeypatch, capsys):
        specs = ENGULF_BASE + [(10.2, 10.25, 9.55, 9.6), (9.5, 10.3, 9.45, 10.25)]
        rc, out = _run(monkeypatch, capsys, _payload(_bars(specs)),
                       "--indicator", "price_action", "--tail", "0")
        assert rc == 0 and out["status"] == "ok"
        assert out["series"][8]["engulfing"] is None
        assert out["series"][9]["engulfing"] == "看涨吞没"
        assert "看涨吞没" in out["series"][9]["tags"]
        assert out["multi_pattern"]["engulfing"] == "看涨吞没"

    def test_bearish_engulfing(self, monkeypatch, capsys):
        specs = ENGULF_BASE + [(9.8, 10.25, 9.75, 10.2), (10.3, 10.35, 9.7, 9.75)]
        rc, out = _run(monkeypatch, capsys, _payload(_bars(specs)),
                       "--indicator", "price_action", "--tail", "0")
        assert rc == 0
        assert out["series"][9]["engulfing"] == "看跌吞没"
        assert "看跌吞没" in out["series"][9]["tags"]
        assert out["multi_pattern"]["engulfing"] == "看跌吞没"

    def test_body_coverage_failure_is_not_engulfing(self, monkeypatch, capsys):
        """实体更大但未覆盖前日实体（收盘未超前开）→ 不算吞没。"""
        specs = ENGULF_BASE + [(10.1, 10.15, 9.55, 9.6), (9.5, 10.05, 9.45, 10.05)]
        rc, out = _run(monkeypatch, capsys, _payload(_bars(specs)),
                       "--indicator", "price_action", "--tail", "0")
        assert rc == 0
        assert out["series"][9]["engulfing"] is None
        assert out["multi_pattern"]["engulfing"] is None

    def test_equal_body_is_not_engulfing(self, monkeypatch, capsys):
        """实体必须严格更大：等长实体不算严格吞没。"""
        specs = ENGULF_BASE + [(10.2, 10.25, 9.55, 9.6), (9.6, 10.2, 9.55, 10.2)]
        rc, out = _run(monkeypatch, capsys, _payload(_bars(specs)),
                       "--indicator", "price_action", "--tail", "0")
        assert rc == 0
        assert out["series"][9]["engulfing"] is None


class TestPriceActionConsecutive:
    def test_bullish_streak_needs_three_bars(self, monkeypatch, capsys):
        specs = [FLAT_BAR] * 6 + [
            (10.0, 10.2, 9.95, 10.15),
            (10.15, 10.35, 10.1, 10.3),
            (10.3, 10.5, 10.25, 10.45),
            FLAT_BAR,
        ]
        rc, out = _run(monkeypatch, capsys, _payload(_bars(specs)),
                       "--indicator", "price_action", "--tail", "0")
        assert rc == 0
        pts = out["series"]
        assert pts[6]["consecutive"] == {"direction": "up", "count": 1}
        assert pts[7]["consecutive"] == {"direction": "up", "count": 2}
        assert "连阳" not in pts[6]["tags"] and "连阳" not in pts[7]["tags"]
        assert pts[8]["consecutive"] == {"direction": "up", "count": 3}
        assert "连阳" in pts[8]["tags"]
        # 平盘（open == close）断开连阳
        assert pts[9]["consecutive"] == {"direction": None, "count": 0}
        assert out["multi_pattern"]["is_consecutive"] is False

    def test_bearish_streak(self, monkeypatch, capsys):
        specs = [FLAT_BAR] * 6 + [
            (10.15, 10.2, 9.95, 10.0),
            (10.0, 10.05, 9.8, 9.85),
            (9.85, 9.9, 9.65, 9.7),
            FLAT_BAR,
        ]
        rc, out = _run(monkeypatch, capsys, _payload(_bars(specs)),
                       "--indicator", "price_action", "--tail", "0")
        assert rc == 0
        pts = out["series"]
        assert pts[8]["consecutive"] == {"direction": "down", "count": 3}
        assert "连阴" in pts[8]["tags"] and "连阴" not in pts[7]["tags"]


class TestPriceActionStructure:
    def test_breakout_basis_excludes_current_bar(self, monkeypatch, capsys):
        """突破基准 = 前 10 根（不含当日）；当日高点虽创极值也不得进入基准。"""
        specs = [(9.5, 10.5, 9.0, 10.0)] * 10 + [(10.0, 20.0, 9.9, 10.6)]
        rc, out = _run(monkeypatch, capsys, _payload(_bars(specs)),
                       "--indicator", "price_action", "--tail", "0")
        assert rc == 0
        last = out["series"][10]
        assert last["breakout"] == "up"
        assert "前10日区间上破" in last["tags"]
        assert last["breakout_basis"] == {"bars": 10, "high": 10.5, "low": 9.0}
        # 位置以同一前 10 根基准算，可 >100（突破日）；前 10 日区间结构含当日，故 <100
        assert last["prior_range_position_pct"] == pytest.approx(
            (10.6 - 9.0) / (10.5 - 9.0) * 100, abs=1e-4)
        assert last["range10"]["bars"] == 10
        assert last["range10"]["high"] == 20.0
        assert last["range10"]["low"] == 9.0
        assert last["range10"]["position_pct"] == pytest.approx(
            (10.6 - 9.0) / (20.0 - 9.0) * 100, abs=1e-4)
        assert out["series"][0]["breakout"] is None
        assert out["series"][0]["prior_range_position_pct"] is None
        assert out["series"][0]["breakout_basis"] == {"bars": 0, "high": None, "low": None}
        # 第 10 根只有 9 根基准，即使创区间新高也不出突破标签。
        assert out["series"][9]["breakout"] is None
        assert "前10日区间上破" not in out["series"][9]["tags"]

    def test_breakout_down(self, monkeypatch, capsys):
        specs = [(9.5, 10.5, 9.0, 10.0)] * 10 + [(10.0, 10.1, 8.0, 8.9)]
        rc, out = _run(monkeypatch, capsys, _payload(_bars(specs)),
                       "--indicator", "price_action", "--tail", "0")
        assert rc == 0
        last = out["series"][10]
        assert last["breakout"] == "down"
        assert "前10日区间下破" in last["tags"]
        assert last["breakout_basis"]["low"] == 9.0
        assert last["prior_range_position_pct"] == pytest.approx(
            (8.9 - 9.0) / (10.5 - 9.0) * 100, abs=1e-4)

    def test_flat_prior_range_position_is_null(self, monkeypatch, capsys):
        """前序高低点重合 → 区间位置分母为 0，落 null 不报错。"""
        specs = [(10.0, 10.0, 10.0, 10.0)] * 9 + [(10.0, 10.2, 9.9, 10.1)]
        rc, out = _run(monkeypatch, capsys, _payload(_bars(specs)),
                       "--indicator", "price_action", "--tail", "0")
        assert rc == 0
        last = out["series"][9]
        assert last["breakout_basis"]["high"] == 10.0
        assert last["breakout_basis"]["low"] == 10.0
        assert last["prior_range_position_pct"] is None


class TestPriceActionAmount:
    def test_avg20_null_under_20_bars_with_disclosure(self, monkeypatch, capsys):
        """仅 10 根：K 线形态照常产出，avg20/ratio 为 null 并披露，不阻断。"""
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(10)),
                       "--indicator", "price_action")
        assert rc == 0 and out["status"] == "ok"
        assert len(out["series"]) == 10
        assert all(p["amount_avg20"] is None for p in out["series"])
        assert all(p["amount_ratio_5_20"] is None for p in out["series"])
        assert out["series"][4]["amount_avg5"] == pytest.approx(100.0, abs=1e-4)
        assert out["amount"]["latest"]["amount_avg20"] is None
        assert out["disclosures"]["degraded"], "20 日不足必须给披露"
        assert "amount_avg20" in out["disclosures"]["degraded"][0]

    def test_amount_series_values_at_20_bars(self, monkeypatch, capsys):
        amounts = [100.0] * 15 + [200.0] * 5
        rc, out = _run(monkeypatch, capsys,
                       _payload(_bars([FLAT_BAR] * 20, amounts)),
                       "--indicator", "price_action", "--tail", "0")
        assert rc == 0
        pts = out["series"]
        assert pts[0]["amount_chg_pct"] is None
        assert pts[15]["amount_chg_pct"] == pytest.approx(100.0, abs=1e-4)
        assert pts[19]["amount_chg_pct"] == pytest.approx(0.0, abs=1e-4)
        assert pts[18]["amount_avg20"] is None          # 第 19 根之前不足 20 根
        assert pts[19]["amount_avg20"] == pytest.approx(125.0, abs=1e-4)
        assert pts[19]["amount_avg5"] == pytest.approx(200.0, abs=1e-4)
        assert pts[19]["amount_ratio_5_20"] == pytest.approx(1.6, abs=1e-4)
        assert out["amount"]["latest"]["amount_ratio_5_20"] == pytest.approx(1.6, abs=1e-4)
        assert out["amount"]["direction_10"] == "上升"
        assert out["disclosures"]["degraded"] == []
        assert len(out["amount"]["series"]) == len(out["series"]) == 20

    def test_constant_amount_direction_flat(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(12)),
                       "--indicator", "price_action")
        assert rc == 0
        assert out["amount"]["direction_10"] == "持平"
        assert out["amount"]["slope10"] == pytest.approx(0.0, abs=1e-9)

    def test_zero_previous_amount_is_null(self, monkeypatch, capsys):
        bars = _trend_bars(10)
        bars[3]["amount"] = 0.0      # 前一日成交额为 0 → 环比无定义（不得除零）
        rc, out = _run(monkeypatch, capsys, _payload(bars),
                       "--indicator", "price_action", "--tail", "0")
        assert rc == 0
        assert out["series"][4]["amount_chg_pct"] is None


class TestPriceActionContract:
    def test_top_level_shape_and_metadata(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(12)),
                       "--indicator", "price_action")
        assert rc == 0
        assert out["indicator"] == "price_action"
        assert out["rule_version"] == "proposal.1"
        assert out["params"] == {"rule_version": "proposal.1", "tail": 10}
        assert out["windows"]["structure_bars"] == 10
        assert out["windows"]["breakout_basis_bars"] == 10
        assert out["windows"]["amount_avg_long"] == 20
        assert out["thresholds"]["doji_body_pct_max"] == 10.0
        assert out["thresholds"]["long_shadow_pct_min"] == 40.0
        assert out["thresholds"]["long_shadow_to_body_min"] == 2.0
        assert out["thresholds"]["large_body_pct_min"] == 60.0
        assert out["thresholds"]["consecutive_min"] == 3
        assert out["required_length"] == 10
        assert out["available_length"] == 12
        assert isinstance(out["boundary_rule"], str) and out["boundary_rule"]
        assert out["data_range"] == {"start": _date(0), "end": _date(11)}
        assert len(out["series"]) == 10                    # 默认输出最近 10 根
        assert out["latest"] == out["series"][-1]
        assert set(out["multi_pattern"]) == {
            "trade_date", "engulfing", "consecutive", "is_consecutive",
            "breakout", "breakout_basis", "prior_range_position_pct", "range10"}
        assert set(out["amount"]) == {
            "windows", "series", "latest", "direction_10", "slope10"}
        assert isinstance(out["disclosures"]["degraded"], list)
        point = out["series"][-1]
        for key in ("trade_date", "open", "high", "low", "close", "amount",
                    "body", "body_pct_of_range", "upper_shadow_pct_of_range",
                    "lower_shadow_pct_of_range", "tags"):
            assert key in point
        _assert_json_finite(out)

    def test_no_trading_advice_or_probability_fields(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(12)),
                       "--indicator", "price_action")
        assert rc == 0
        flat = json.dumps(out, ensure_ascii=False)
        for banned in ("概率", "胜率", "建议买入", "建议卖出", "目标价"):
            assert banned not in flat

    def test_insufficient_below_10_bars_exit_0(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(9)),
                       "--indicator", "price_action")
        assert rc == 0
        assert out["status"] == "insufficient_data"
        assert out["required_length"] == 10
        assert out["available_length"] == 9

    def test_tail_zero_outputs_all(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(15)),
                       "--indicator", "price_action", "--tail", "0")
        assert rc == 0
        assert len(out["series"]) == 15


def test_percent_b_and_bandwidth_are_standard_ratios():
    percent_b, bandwidth = indicators.percent_b_and_bandwidth(
        [11.0], [10.0], [12.0], [10.0]
    )
    assert percent_b == [0.5]
    assert bandwidth == [0.2]


# ---------------------------------------------------------------- 20 点分位 / 三轴背景

class TestPctRankAndBackground:
    def test_rolling_pct_rank_20_window(self):
        xs = [float(v) for v in range(1, 21)]
        ranks = indicators.rolling_pct_rank(xs, 20)
        assert all(r is None for r in ranks[:19])
        assert ranks[19] == pytest.approx(100.0, abs=1e-9)   # 最高值 = 100
        desc = [float(v) for v in range(20, 0, -1)]
        ranks_desc = indicators.rolling_pct_rank(desc, 20)
        assert ranks_desc[19] == pytest.approx(5.0, abs=1e-9)  # 1/20*100

    def test_rolling_pct_rank_ties_count_le(self):
        ranks = indicators.rolling_pct_rank([5.0] * 20, 20)
        assert ranks[19] == pytest.approx(100.0, abs=1e-9)   # 并列全部计入

    def test_rolling_pct_rank_one_short_is_null(self):
        ranks = indicators.rolling_pct_rank([float(v) for v in range(1, 21)], 20)
        assert ranks[18] is None

    def test_pct_rank_state_thresholds(self):
        assert indicators.pct_rank_state(20.0) == "compressed"
        assert indicators.pct_rank_state(20.0001) == "neutral"
        assert indicators.pct_rank_state(50.0) == "neutral"
        assert indicators.pct_rank_state(79.9999) == "neutral"
        assert indicators.pct_rank_state(80.0) == "expanded"
        assert indicators.pct_rank_state(None) is None

    def test_background_state_three_axes(self):
        assert indicators.background_state("compressed", "compressed", True) == "compressed"
        assert indicators.background_state("compressed", "compressed", False) == "neutral"
        # 扩张需高分位且 10 根方向均上升；额缩不参与 expanding。
        assert indicators.background_state(
            "expanded", "expanded", False, "上升", "上升") == "expanding"
        assert indicators.background_state(
            "expanded", "expanded", True, "上升", "上升") == "expanding"
        assert indicators.background_state(
            "expanded", "expanded", False, "下降", "上升") == "neutral"
        assert indicators.background_state("expanded", "neutral", False, "上升", "上升") == "neutral"
        assert indicators.background_state("neutral", "compressed", True) == "neutral"

    def test_background_state_null_when_warmup_missing(self):
        assert indicators.background_state(None, "compressed", True) is None
        assert indicators.background_state("compressed", None, True) is None
        assert indicators.background_state("compressed", "compressed", None) is None


# ---------------------------------------------------------------- MACD 四象限辅助函数

class TestMacdState:
    def _state(self, dif, dea):
        bars = [(d - e) * 2 if d is not None and e is not None else None
                for d, e in zip(dif, dea)]
        return indicators.macd_state(dif, dea, bars, 3)[-1]

    def test_golden_below_zero_is_rebound(self):
        st = self._state([-2.0, -1.0], [-1.5, -1.2])
        assert st["cross_type"] == "golden"
        assert st["zero_axis"] == "below"
        assert st["bias"] == "rebound"
        assert st["cross_bars_since"] == 0
        assert st["arrangement"] == "dif_above_dea"

    def test_golden_above_zero_is_bull_continuation(self):
        st = self._state([1.0, 2.0], [1.5, 1.6])
        assert st["cross_type"] == "golden"
        assert st["zero_axis"] == "above"
        assert st["bias"] == "bull_continuation"

    def test_death_above_zero_is_pullback(self):
        st = self._state([2.0, 1.0], [1.5, 1.6])
        assert st["cross_type"] == "death"
        assert st["zero_axis"] == "above"
        assert st["bias"] == "pullback"
        assert st["arrangement"] == "dif_below_dea"

    def test_death_below_zero_is_bear_continuation(self):
        st = self._state([-1.0, -2.0], [-1.5, -1.4])
        assert st["cross_type"] == "death"
        assert st["zero_axis"] == "below"
        assert st["bias"] == "bear_continuation"

    def test_no_cross_is_neutral_with_arrangement(self):
        st = self._state([-1.0, -1.2], [-1.5, -1.6])
        assert st["cross_type"] is None and st["cross_bars_since"] is None
        assert st["bias"] == "neutral"
        assert st["arrangement"] == "dif_above_dea"
        assert st["zero_axis"] == "below"

    def test_cross_bars_since_counts_back(self):
        st = self._state([-2.0, -1.0, -0.6], [-1.5, -1.2, -0.9])
        assert st["cross_type"] == "golden"
        assert st["cross_bars_since"] == 1
        assert st["cross_zero_axis"] == "below"
        assert st["bias"] == "rebound"

    def test_cross_older_than_lookback_ignored(self):
        """交叉发生在 3 根之前 → 不计入，bias 回到 neutral。"""
        dif = [-2.0, -1.0, -0.5, -0.4, -0.3]
        dea = [-1.5, -1.2, -1.1, -1.0, -0.9]
        states = indicators.macd_state(dif, dea, [None] * 5, 3)
        assert states[1]["cross_type"] == "golden"     # 交叉当根可见
        assert states[4]["cross_type"] is None
        assert states[4]["bias"] == "neutral"

    def test_warmup_nulls_give_neutral(self):
        states = indicators.macd_state([None, None], [None, None], [None, None], 3)
        assert all(s["bias"] == "neutral" for s in states)
        assert all(s["zero_axis"] is None for s in states)
        assert all(s["arrangement"] is None for s in states)


# ---------------------------------------------------------------- 触发：基准不含当日

def _vol_arrays(n=22):
    """触发基准数组：前若干根 high=10/low=9/close=9.5/amount=100，布林轨 10.5/9.5。"""
    cols = {"open": [9.6] * n, "high": [10.0] * n, "low": [9.0] * n,
            "close": [9.5] * n, "volume": [1000.0] * n, "amount": [100.0] * n}
    upper = [10.5] * n
    lower = [9.5] * n
    bandwidth = [0.1] * n
    atr = [0.5] * n
    return cols, upper, lower, bandwidth, atr


def _make_upside_trigger(cols, bandwidth, atr, i=20, amount=152.0):
    cols["open"][i] = 9.4
    cols["close"][i] = 10.2      # 实体 0.8 >= T-1 ATR 0.5
    cols["high"][i] = 12.0       # 当日高点很高，不得进入前 10 日基准
    cols["amount"][i] = amount
    bandwidth[i] = 0.2           # 较前日 0.1 上升
    atr[i] = 1.0                 # 较前日 0.5 上升


class TestTriggerEval:
    def test_upside_trigger_all_conditions(self):
        cols, upper, lower, bw, atr = _vol_arrays()
        _make_upside_trigger(cols, bw, atr)
        t = indicators.trigger_eval(20, cols, upper, lower, bw, atr)
        assert t is not None
        assert t["direction"] == "upside"
        assert t["conditions"]["upside_all"] is True
        assert t["breakout_level"] == pytest.approx(10.0, abs=1e-9)
        # 自参照防护：前 10 日高点/低点、成交额基准均不含当日
        assert t["basis"]["prior_10d_high"] == pytest.approx(10.0, abs=1e-9)
        assert t["basis"]["prior_10d_low"] == pytest.approx(9.0, abs=1e-9)
        assert t["basis"]["prev_avg_amount20"] == pytest.approx(100.0, abs=1e-9)
        assert t["basis"]["amount_threshold"] == pytest.approx(150.0, abs=1e-9)
        assert t["basis"]["prev_atr14"] == pytest.approx(0.5, abs=1e-9)

    def test_amount_basis_excludes_current_bar(self):
        """当日成交额不入 20 日基准：152 >= 1.5*100 通过；若含当日则阈值为 151.43 但基准已变。"""
        cols, upper, lower, bw, atr = _vol_arrays()
        _make_upside_trigger(cols, bw, atr, amount=152.0)
        t = indicators.trigger_eval(20, cols, upper, lower, bw, atr)
        assert t["basis"]["prev_avg_amount20"] == pytest.approx(100.0, abs=1e-9)
        # 边界：150 恰好通过，149.9 不通过
        cols2, upper2, lower2, bw2, atr2 = _vol_arrays()
        _make_upside_trigger(cols2, bw2, atr2, amount=150.0)
        assert indicators.trigger_eval(20, cols2, upper2, lower2, bw2, atr2)["direction"] == "upside"
        cols3, upper3, lower3, bw3, atr3 = _vol_arrays()
        _make_upside_trigger(cols3, bw3, atr3, amount=149.9)
        t3 = indicators.trigger_eval(20, cols3, upper3, lower3, bw3, atr3)
        assert t3["direction"] is None
        assert t3["conditions"]["amount_gte_prev_avg20_x_multiple"] is False

    def test_body_below_atr_blocks_trigger(self):
        cols, upper, lower, bw, atr = _vol_arrays()
        _make_upside_trigger(cols, bw, atr)
        cols["open"][20] = 9.9          # 实体 0.3 < T-1 ATR 0.5
        t = indicators.trigger_eval(20, cols, upper, lower, bw, atr)
        assert t["direction"] is None
        assert t["conditions"]["bull_body_gte_prev_atr"] is False
        assert t["conditions"]["price_break_up"] is True

    def test_bandwidth_or_atr_must_rise(self):
        cols, upper, lower, bw, atr = _vol_arrays()
        _make_upside_trigger(cols, bw, atr)
        bw[20] = 0.1                                    # 与前日持平
        t = indicators.trigger_eval(20, cols, upper, lower, bw, atr)
        assert t["direction"] is None
        assert t["conditions"]["bandwidth_rising"] is False
        cols, upper, lower, bw, atr = _vol_arrays()
        _make_upside_trigger(cols, bw, atr)
        atr[20] = 0.5                                   # 与前日持平
        t = indicators.trigger_eval(20, cols, upper, lower, bw, atr)
        assert t["direction"] is None
        assert t["conditions"]["atr_rising"] is False

    def test_prev_upper_path_and_tightest_level(self):
        """价格未破前 10 日高点但破前一日 upper：仍成立，基准取被突破的最紧位。"""
        cols, upper, lower, bw, atr = _vol_arrays()
        for i in range(20):
            cols["high"][i] = 20.0                      # 前 10 日高点上移
        _make_upside_trigger(cols, bw, atr)
        cols["open"][20] = 10.0
        cols["close"][20] = 10.8                        # 破 upper 10.5 但不破 20
        cols["high"][20] = 10.9
        t = indicators.trigger_eval(20, cols, upper, lower, bw, atr)
        assert t["direction"] == "upside"
        assert t["conditions"]["close_above_prior_10d_high"] is False
        assert t["conditions"]["close_above_prev_upper"] is True
        assert t["breakout_level"] == pytest.approx(10.5, abs=1e-9)

    def test_downside_symmetric_and_basis_excludes_current_low(self):
        cols, upper, lower, bw, atr = _vol_arrays()
        cols["open"][20] = 9.9
        cols["close"][20] = 8.9
        cols["low"][20] = 5.0                           # 当日低点很低，不得进入基准
        cols["amount"][20] = 200.0
        bw[20] = 0.2
        atr[20] = 1.0
        t = indicators.trigger_eval(20, cols, upper, lower, bw, atr)
        assert t["direction"] == "downside"
        assert t["basis"]["prior_10d_low"] == pytest.approx(9.0, abs=1e-9)
        assert t["basis"]["prior_10d_high"] == pytest.approx(10.0, abs=1e-9)
        assert t["breakout_level"] == pytest.approx(9.0, abs=1e-9)
        assert t["conditions"]["bear_body_gte_prev_atr"] is True

    def test_not_evaluable_before_min_index(self):
        cols, upper, lower, bw, atr = _vol_arrays(21)
        assert indicators.trigger_eval(19, cols, upper, lower, bw, atr) is None
        assert indicators.TRIGGER_MIN_INDEX == 20

    def test_not_evaluable_when_prev_indicators_missing(self):
        cols, upper, lower, bw, atr = _vol_arrays()
        _make_upside_trigger(cols, bw, atr)
        upper[19] = None
        assert indicators.trigger_eval(20, cols, upper, lower, bw, atr) is None
        cols, upper, lower, bw, atr = _vol_arrays()
        _make_upside_trigger(cols, bw, atr)
        atr[19] = 0.0                                   # 前日 ATR 为 0 无参考意义
        assert indicators.trigger_eval(20, cols, upper, lower, bw, atr) is None


class TestCompressedLookback:
    def test_only_previous_five_bars_and_excludes_current(self):
        bgs = ["neutral"] * 21
        bgs[15] = "compressed"
        assert indicators.compressed_lookback(bgs, 20, 5) is True   # T-5..T-1 含 15
        assert indicators.compressed_lookback(bgs, 21, 5) is False  # 16..20 不含 15
        assert indicators.compressed_lookback(bgs, 15, 5) is False  # 不含当根
        assert indicators.compressed_lookback(bgs, 16, 5) is True   # 11..15 含 15
        assert indicators.compressed_lookback(bgs, 19, 5) is True   # 14..18 含 15
        assert indicators.compressed_lookback(bgs, 14, 5) is False  # 9..13 不含 15

    def test_all_null_backgrounds_is_false(self):
        assert indicators.compressed_lookback([None] * 10, 9, 5) is False


# ---------------------------------------------------------------- 确认/失效评估

class TestConfirmationEval:
    def _setup(self, close_next):
        dates = [_date(i) for i in range(22)]
        cols, upper, lower, bw, atr = _vol_arrays(22)
        _make_upside_trigger(cols, bw, atr, i=20)
        cols["close"][21] = close_next
        return dates, cols, upper, lower, bw, atr

    def test_confirmed_when_close_stays_above_level(self):
        dates, cols, upper, lower, bw, atr = self._setup(10.5)
        c = indicators.confirmation_eval(dates, cols, upper, lower, bw, atr)
        assert c["prior_trigger_direction"] == "upside"
        assert c["breakout_level"] == pytest.approx(10.0, abs=1e-9)
        assert c["result"] == "confirmed"
        assert c["reason"] is None
        assert c["prior_trade_date"] == dates[20]

    def test_failed_when_close_falls_back_inside(self):
        dates, cols, upper, lower, bw, atr = self._setup(9.9)
        c = indicators.confirmation_eval(dates, cols, upper, lower, bw, atr)
        assert c["result"] == "failed"

    def test_no_prior_trigger_gives_null_result_with_reason(self):
        dates = [_date(i) for i in range(22)]
        cols, upper, lower, bw, atr = _vol_arrays(22)
        # 无触发（body 太小）
        cols["open"][20] = 9.6
        cols["close"][20] = 9.7
        c = indicators.confirmation_eval(dates, cols, upper, lower, bw, atr)
        assert c["prior_trigger_direction"] is None
        assert c["breakout_level"] is None
        assert c["result"] is None
        assert "触发" in c["reason"]

    def test_basis_insufficient_gives_null_result(self):
        dates = [_date(i) for i in range(21)]      # 前一根 i-1 = 19 < 20，基准不足
        cols, upper, lower, bw, atr = _vol_arrays(21)
        _make_upside_trigger(cols, bw, atr, i=20)
        c = indicators.confirmation_eval(dates, cols, upper, lower, bw, atr)
        assert c["result"] is None
        assert "历史长度不足" in c["reason"]


# ---------------------------------------------------------------- volatility_state CLI

class TestVolatilityStateCli:
    def test_insufficient_below_39_bars_exit_0(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(38)),
                       "--indicator", "volatility_state")
        assert rc == 0
        assert out["status"] == "insufficient_data"
        assert out["required_length"] == 39
        assert out["available_length"] == 38
        assert "至少需要 39" in out["message"]

    def test_ok_contract_and_warmup(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(39)),
                       "--indicator", "volatility_state")
        assert rc == 0 and out["status"] == "ok"
        assert out["indicator"] == "volatility_state"
        assert out["rule_version"] == "proposal.1"
        assert out["params"] == {"rule_version": "proposal.1", "tail": 10}
        assert out["required_length"] == 39
        assert out["available_length"] == 39
        assert out["windows"]["boll"] == {"period": 20, "k": 2.0}
        assert out["windows"]["macd"] == {"fast": 12, "slow": 26, "signal": 9}
        assert out["windows"]["atr_period"] == 14
        assert out["windows"]["pct_rank_window"] == 20
        assert out["thresholds"]["pct_rank_compressed_max"] == 20.0
        assert out["thresholds"]["pct_rank_expanded_min"] == 80.0
        assert out["thresholds"]["amount_contracted_ratio_max"] == 0.8
        assert out["thresholds"]["trigger_amount_multiple"] == 1.5
        assert len(out["series"]) == 10
        # 39 根时只有最后一根（index 38）有 bandwidth_pct_rank
        assert out["series"][-2]["bandwidth_pct_rank"] is None
        assert out["series"][-1]["bandwidth_pct_rank"] is not None
        assert out["latest"]["boll"]["bandwidth_pct_rank"] == out["series"][-1][
            "bandwidth_pct_rank"]
        latest = out["latest"]
        assert set(latest) == {"trade_date", "close", "boll", "atr",
                               "background", "macd", "trigger", "confirmation"}
        assert set(latest["boll"]) == {
            "mid", "upper", "lower", "percent_b", "bandwidth",
            "bandwidth_pct_rank", "bandwidth_state", "bandwidth_direction_10"}
        assert set(latest["atr"]) == {
            "atr14", "atr_pct", "atr_pct_rank", "atr_pct_state",
            "atr_pct_direction_10"}
        assert set(latest["macd"]) == {
            "dif", "dea", "bar", "arrangement", "zero_axis", "cross_type",
            "cross_bars_since", "cross_zero_axis", "bias"}
        assert latest["atr"]["atr14"] is not None
        assert latest["macd"]["dif"] is not None
        assert isinstance(latest["confirmation"], dict)
        _assert_json_finite(out)

    def test_trigger_and_confirmation_consistency_at_39_bars(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(39)),
                       "--indicator", "volatility_state")
        assert rc == 0
        trig = out["latest"]["trigger"]
        assert trig["evaluable"] is True
        assert trig["direction"] is None            # 小步上涨：实体 < T-1 ATR 且未放量
        assert trig["compressed_prior5"] is False   # 39 根时前 5 根无分位可用
        assert trig["compressed_trigger"] is False
        assert trig["compressed_trigger"] == (
            trig["direction"] is not None and trig["compressed_prior5"])
        conf = out["latest"]["confirmation"]
        assert conf["result"] is None
        assert isinstance(conf["reason"], str) and conf["reason"]
        # 触发基准全部来自 T-1 及更早：前 10 日高点应等于 T-10..T-1 的最高 high
        bars = _trend_bars(39)
        assert trig["basis"]["prior_10d_high"] == pytest.approx(
            max(b["high"] for b in bars[28:38]), abs=1e-4)
        assert trig["basis"]["prev_avg_amount20"] == pytest.approx(100.0, abs=1e-4)

    def test_flat_series_zero_denominators_are_null(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_flat_bars(39)),
                       "--indicator", "volatility_state")
        assert rc == 0 and out["status"] == "ok"
        latest = out["latest"]
        assert latest["boll"]["percent_b"] is None      # upper == lower → 零分母
        assert latest["boll"]["bandwidth"] == 0.0
        assert latest["atr"]["atr14"] == 0.0
        assert latest["atr"]["atr_pct"] == 0.0
        # 数值分位保留 <= 并列契约；恒定窗口的状态不得误报为扩张。
        assert latest["boll"]["bandwidth_pct_rank"] == pytest.approx(100.0, abs=1e-9)
        assert latest["background"]["bandwidth_state"] == "neutral"
        assert latest["background"]["state"] == "neutral"
        # 前日 ATR 为 0 → 明确按非正 ATR 降级，不伪称历史长度不足。
        assert latest["trigger"]["evaluable"] is False
        assert latest["trigger"]["direction"] is None
        assert "ATR 为非正值" in latest["trigger"]["reason"]
        assert latest["confirmation"]["result"] is None
        assert "ATR 为非正值" in latest["confirmation"]["reason"]
        _assert_json_finite(out)

    def test_tail_semantics(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(45)),
                       "--indicator", "volatility_state", "--tail", "0")
        assert rc == 0 and len(out["series"]) == 45
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(45)),
                       "--indicator", "volatility_state", "--tail", "5")
        assert rc == 0 and len(out["series"]) == 5

    def test_no_trading_advice_or_probability_fields(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(45)),
                       "--indicator", "volatility_state")
        assert rc == 0
        flat = json.dumps(out, ensure_ascii=False)
        for banned in ("概率", "胜率", "建议买入", "建议卖出", "目标价"):
            assert banned not in flat
        assert "方向未知" in out["latest"]["background"]["note"]


# ---------------------------------------------------------------- 共享契约（披露/停牌/退出码）

def _suspended_row(i):
    return {"trade_date": _date(i), "open": 10.0, "high": 10.0, "low": 10.0,
            "close": 10.0, "volume": None, "amount": None,
            "change_percent": None, "tradestatus": 0, "suspended": True}


class TestCompositeSharedContract:
    def test_required_length_entries(self):
        assert indicators.required_length("price_action", {}) == 10
        assert indicators.required_length("volatility_state", {}) == 39
        # 既有契约不受影响
        assert indicators.required_length("ma", {"periods": [5, 10, 20, 60]}) == 60
        assert indicators.required_length("macd", {"slow": 26, "signal": 9}) == 35
        assert indicators.required_length("boll", {"period": 20}) == 20
        assert indicators.required_length("vol_price", {}) == 2

    def test_existing_indicator_contract_unchanged(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(25)),
                       "--indicator", "boll", "--tail", "3")
        assert rc == 0
        assert set(out["series"][0]) == {"trade_date", "mid", "upper", "lower"}
        assert out["params"]["period"] == 20
        assert len(out["series"]) == 3

    def test_disclosures_pass_through(self, monkeypatch, capsys):
        payload = _payload(
            _trend_bars(12), price_basis="qfq", adjustment_pending=True,
            pending_event_dates=["2026-01-02"], note="事件日前历史尚未完成重锚")
        payload["rows"][0]["value_origin"] = "upstream_qfq"
        payload["rows"][0]["qfq_anchor_date"] = "2026-01-03"
        rc, out = _run(monkeypatch, capsys, payload,
                       "--indicator", "price_action")
        assert rc == 0
        assert out["price_basis"] == "qfq"
        assert out["adjustment_pending"] is True
        assert out["pending_event_dates"] == ["2026-01-02"]
        assert out["note"] == "事件日前历史尚未完成重锚"
        assert out["disclosures"]["price_basis"] == "qfq"
        assert out["disclosures"]["adjustment_pending"] is True
        assert out["disclosures"]["pending_event_dates"] == ["2026-01-02"]
        assert out["disclosures"]["note"] == "事件日前历史尚未完成重锚"
        assert out["disclosures"]["price_metadata"] == {
            _date(0): {"value_origin": "upstream_qfq",
                       "qfq_anchor_date": "2026-01-03"}}

    def test_disclosures_pass_through_insufficient(self, monkeypatch, capsys):
        payload = _payload(_trend_bars(9), price_basis="qfq",
                           adjustment_pending=True, note="pending")
        rc, out = _run(monkeypatch, capsys, payload,
                       "--indicator", "price_action")
        assert rc == 0
        assert out["status"] == "insufficient_data"
        assert out["price_basis"] == "qfq"
        assert out["adjustment_pending"] is True
        assert out["note"] == "pending"

    def test_empty_rows_is_insufficient(self, monkeypatch, capsys):
        payload = _payload([])
        payload["rows"] = []
        rc, out = _run(monkeypatch, capsys, payload,
                       "--indicator", "volatility_state")
        assert rc == 0
        assert out["status"] == "insufficient_data"
        assert out["available_length"] == 0
        assert out["required_length"] == 39

    def test_suspended_rows_excluded(self, monkeypatch, capsys):
        rows = _trend_bars(40)
        rows[10] = _suspended_row(10)
        rc, out = _run(monkeypatch, capsys, _payload(rows),
                       "--indicator", "volatility_state")
        assert rc == 0 and out["status"] == "ok"
        assert out["available_length"] == 39
        assert out["excluded_suspended"] == {"count": 1, "dates": [_date(10)]}

    def test_suspended_rows_can_drop_below_required(self, monkeypatch, capsys):
        rows = _trend_bars(39)
        rows[10] = _suspended_row(10)
        rc, out = _run(monkeypatch, capsys, _payload(rows),
                       "--indicator", "volatility_state")
        assert rc == 0
        assert out["status"] == "insufficient_data"
        assert out["available_length"] == 38
        assert out["excluded_suspended"] == {"count": 1, "dates": [_date(10)]}

    def test_no_excluded_field_when_no_suspended(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(12)),
                       "--indicator", "price_action")
        assert rc == 0
        assert "excluded_suspended" not in out

    def test_malformed_stdin_exit_1(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, "not json",
                       "--indicator", "price_action")
        assert rc == 1
        assert out["status"] == "error"

    def test_missing_rows_exit_1(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, {"status": "ok"},
                       "--indicator", "price_action")
        assert rc == 1
        assert out["status"] == "error"

    def test_bad_column_exit_1(self, monkeypatch, capsys):
        rows = _trend_bars(12)
        rows[3]["close"] = None
        rc, out = _run(monkeypatch, capsys, _payload(rows),
                       "--indicator", "price_action")
        assert rc == 1
        assert out["status"] == "error"

    def test_upstream_error_keeps_error_kind(self, monkeypatch, capsys):
        payload = {"status": "error", "tool": "query_daily_qfq",
                   "error_kind": "mixed_adjustflag",
                   "error": "窗口含 adjustflag=3，整窗不可作为 qfq 使用", "rows": []}
        rc, out = _run(monkeypatch, capsys, payload,
                       "--indicator", "volatility_state")
        assert rc == 1
        assert out["status"] == "error"
        assert out["error_kind"] == "mixed_adjustflag"

    @pytest.mark.parametrize("argv", [
        ("--period", "10"),
        ("--k", "3"),
        ("--fast", "5"),
        ("--slow", "20"),
        ("--signal", "5"),
        ("--window", "60"),
        ("--threshold", "0.5"),
        ("--on", "open"),
        ("--periods", "5"),
    ])
    def test_fixed_window_params_rejected_exit_2(self, monkeypatch, capsys, argv):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(45)),
                       "--indicator", "volatility_state", *argv)
        assert rc == 2
        assert out["status"] == "error"

    def test_fixed_window_params_rejected_for_price_action(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(12)),
                       "--indicator", "price_action", "--window", "10")
        assert rc == 2
        assert out["status"] == "error"
        assert "--window" in out["error"]

    def test_param_error_not_masked_by_insufficient_data(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(3)),
                       "--indicator", "volatility_state", "--period", "10")
        assert rc == 2
        assert out["status"] == "error"

    def test_explicit_default_params_accepted(self, monkeypatch, capsys):
        rc, out = _run(monkeypatch, capsys, _payload(_trend_bars(12)),
                       "--indicator", "price_action", "--period", "20",
                       "--k", "2", "--window", "250", "--threshold", "0.2",
                       "--on", "close")
        assert rc == 0
        assert out["status"] == "ok"

    def test_bad_indicator_choice_exit_2(self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "stdin",
                            io.StringIO(json.dumps(_payload(_trend_bars(12)))))
        monkeypatch.setattr(sys, "argv", ["indicators.py", "--indicator", "kdj"])
        with pytest.raises(SystemExit) as exc:
            indicators.main()
        assert exc.value.code == 2

    def test_no_db_or_network_imports(self):
        src = (SCRIPTS / "indicators.py").read_text(encoding="utf-8")
        for banned in ("psycopg2", "psycopg", "sqlite3", "requests",
                       "urllib.request", "import db"):
            assert banned not in src
