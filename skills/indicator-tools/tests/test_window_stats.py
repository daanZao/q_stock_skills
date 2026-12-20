"""窗口统计量指标（window_median / pct_rank / slope）管道行为测试。

覆盖 #294 M2/M3（52 周中位数、序列内排名百分位）与 #317 V8（最小二乘斜率）。
风格同 test_indicators.py：已知数据集手工计算冻结期望值 + CLI 契约
（insufficient_data / --on 列后缀 / --tail / 参数错误退出码）。
"""

import io
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import indicators  # noqa: E402


def _query_payload(closes, amounts=None, code="600519"):
    """构造 query_daily_qfq 输出结构（升序 rows）。"""
    rows = [
        {
            "trade_date": f"2026-01-{i + 1:02d}",
            "open": c,
            "high": c + 1,
            "low": c - 1,
            "close": c,
            "volume": 1000000 + i,
            "amount": (amounts[i] if amounts else 1000000 + i),
            "amplitude": None,
            "change_percent": None,
            "change_amount": None,
            "turnover_rate": None,
            "source": "fake",
            "price_basis": "qfq",
        }
        for i, c in enumerate(closes)
    ]
    return {
        "status": "ok",
        "tool": "query_daily_qfq",
        "params": {"stock_code": code, "days": None, "start": None, "end": None},
        "range": {"start": rows[0]["trade_date"], "end": rows[-1]["trade_date"]},
        "data_range": {"start": rows[0]["trade_date"], "end": rows[-1]["trade_date"]},
        "count": len(rows),
        "healed": [],
        "price_basis": "qfq",
        "adjustment_pending": False,
        "pending_event_dates": [],
        "rows": rows,
    }


def _run_cli(monkeypatch, capsys, payload, *argv):
    """以 payload 为 stdin 跑 main()，返回 (exit_code, 输出 JSON)。"""
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(sys, "argv", ["indicators.py", *argv])
    rc = indicators.main()
    return rc, json.loads(capsys.readouterr().out)


# ---------------------------------------------------------------- window_median

class TestWindowMedian:
    def test_odd_window_hand_computed(self):
        # base [1,3,2,5,4]，w=3：窗口 [1,3,2]→2；[3,2,5]→3；[2,5,4]→4
        cols = {"close": [1.0, 3.0, 2.0, 5.0, 4.0]}
        got = indicators.build_series(cols, "window_median",
                                      {"on": "close", "window": 3})
        assert got["window_median3_close"] == [None, None, 2.0, 3.0, 4.0]

    def test_even_window_averages_middle_two(self):
        # base [1,2,3,4,5]，w=4：[1,2,3,4]→(2+3)/2=2.5；[2,3,4,5]→3.5
        cols = {"close": [1.0, 2.0, 3.0, 4.0, 5.0]}
        got = indicators.build_series(cols, "window_median",
                                      {"on": "close", "window": 4})
        assert got["window_median4_close"] == [None, None, None, 2.5, 3.5]

    def test_window_one_is_identity(self):
        cols = {"close": [7.0, 8.0, 9.0]}
        got = indicators.build_series(cols, "window_median",
                                      {"on": "close", "window": 1})
        assert got["window_median1_close"] == [7.0, 8.0, 9.0]

    def test_on_ma_n_skips_head_nulls(self):
        # ma2=[_,1.5,2.5,3.5]；w=2 需 2 个有效点 → 前 2 点仍为 null
        cols = {"close": [1.0, 2.0, 3.0, 4.0]}
        got = indicators.build_series(cols, "window_median",
                                      {"on": "ma2", "window": 2})
        assert got["window_median2_ma2"] == [None, None, 2.0, 3.0]


# ---------------------------------------------------------------- pct_rank

class TestPctRank:
    def test_hand_computed(self):
        # base [1,3,2,5,4]，w=3：
        # t=2 [1,3,2] 当前 2 → <=2 有 2 个 → 2/3*100
        # t=3 [3,2,5] 当前 5 → 3/3*100 = 100
        # t=4 [2,5,4] 当前 4 → <=4 有 2 个 → 2/3*100
        cols = {"close": [1.0, 3.0, 2.0, 5.0, 4.0]}
        got = indicators.build_series(cols, "pct_rank",
                                      {"on": "close", "window": 3})
        s = got["pct_rank3_close"]
        assert s[:2] == [None, None]
        assert s[2] == pytest.approx(200 / 3, abs=1e-9)
        assert s[3] == pytest.approx(100.0, abs=1e-9)
        assert s[4] == pytest.approx(200 / 3, abs=1e-9)

    def test_ties_counted_as_le(self):
        # 并列按 <= 计入：全相等 → 100；[1,2,2] 当前 2 → 3/3*100
        cols = {"close": [5.0, 5.0, 5.0]}
        got = indicators.build_series(cols, "pct_rank",
                                      {"on": "close", "window": 3})
        assert got["pct_rank3_close"][2] == pytest.approx(100.0)

        cols = {"close": [1.0, 2.0, 2.0]}
        got = indicators.build_series(cols, "pct_rank",
                                      {"on": "close", "window": 3})
        assert got["pct_rank3_close"][2] == pytest.approx(100.0)

    def test_lowest_is_not_zero(self):
        # 窗口内最低值：<= 它只有自己 → 1/w*100（非 0），口径见 #294 M3
        cols = {"close": [3.0, 2.0, 1.0]}
        got = indicators.build_series(cols, "pct_rank",
                                      {"on": "close", "window": 3})
        assert got["pct_rank3_close"][2] == pytest.approx(100 / 3, abs=1e-9)

    def test_on_ma_n_skips_head_nulls(self):
        # ma2=[_,1.5,2.5,3.5]，w=2：t=2 窗口 [1.5,2.5] 当前 2.5 → 100；
        # t=3 窗口 [2.5,3.5] 当前 3.5 → 100
        cols = {"close": [1.0, 2.0, 3.0, 4.0]}
        got = indicators.build_series(cols, "pct_rank",
                                      {"on": "ma2", "window": 2})
        assert got["pct_rank2_ma2"] == [None, None, 100.0, 100.0]


# ---------------------------------------------------------------- slope

class TestSlope:
    def test_linear_series_constant_slope(self):
        cols = {"close": [1.0, 2.0, 3.0, 4.0, 5.0]}
        got = indicators.build_series(cols, "slope",
                                      {"on": "close", "window": 3})
        assert got["slope3_close"] == [None, None, 1.0, 1.0, 1.0]

    def test_hand_computed_non_linear(self):
        # [1,3,2,5]，w=3：
        #   t=2 窗口 [1,3,2]：Σ(x-x̄)(y-ȳ)/Σ(x-x̄)² = 1/2 = 0.5
        #   t=3 窗口 [3,2,5]：= 2/2 = 1.0
        cols = {"close": [1.0, 3.0, 2.0, 5.0]}
        got = indicators.build_series(cols, "slope",
                                      {"on": "close", "window": 3})
        assert got["slope3_close"][:2] == [None, None]
        assert got["slope3_close"][2] == pytest.approx(0.5, abs=1e-12)
        assert got["slope3_close"][3] == pytest.approx(1.0, abs=1e-12)

    def test_even_window_hand_computed(self):
        # [1,2,4,7,11]，w=4：t=3 窗口 [1,2,4,7] → 10/5 = 2.0；
        # t=4 窗口 [2,4,7,11] → 15/5 = 3.0
        cols = {"close": [1.0, 2.0, 4.0, 7.0, 11.0]}
        got = indicators.build_series(cols, "slope",
                                      {"on": "close", "window": 4})
        assert got["slope4_close"][:3] == [None, None, None]
        assert got["slope4_close"][3] == pytest.approx(2.0, abs=1e-12)
        assert got["slope4_close"][4] == pytest.approx(3.0, abs=1e-12)

    def test_flat_series_zero_slope(self):
        cols = {"close": [8.0, 8.0, 8.0]}
        got = indicators.build_series(cols, "slope",
                                      {"on": "close", "window": 3})
        assert got["slope3_close"][2] == pytest.approx(0.0)

    def test_window_two_is_single_diff(self):
        # w=2 时 OLS 斜率退化为相邻差分
        cols = {"close": [10.0, 12.0, 11.0]}
        got = indicators.build_series(cols, "slope",
                                      {"on": "close", "window": 2})
        assert got["slope2_close"] == [None, 2.0, -1.0]

    def test_window_lt_two_raises(self):
        with pytest.raises(ValueError):
            indicators.rolling_slope([1.0, 2.0], 1)


# ---------------------------------------------------------------- CLI 契约

class TestWindowStatsCLI:
    def test_ok_envelope_window_median(self, monkeypatch, capsys):
        rc, out = _run_cli(monkeypatch, capsys, _query_payload([1.0, 3.0, 2.0, 5.0, 4.0]),
                           "--indicator", "window_median", "--window", "3", "--tail", "0")
        assert rc == 0
        assert out["status"] == "ok"
        assert out["indicator"] == "window_median"
        assert out["stock_code"] == "600519"
        assert out["params"]["window"] == 3
        assert out["required_length"] == 3
        assert out["available_length"] == 5
        assert "min_periods=窗口" in out["boundary_rule"]
        pts = out["series"]
        assert len(pts) == 5
        assert pts[0]["window_median3_close"] is None
        assert pts[2]["window_median3_close"] == 2.0
        assert pts[4]["window_median3_close"] == 4.0

    def test_tail_takes_last_points(self, monkeypatch, capsys):
        rc, out = _run_cli(monkeypatch, capsys, _query_payload([1.0, 3.0, 2.0, 5.0, 4.0]),
                           "--indicator", "pct_rank", "--window", "3", "--tail", "2")
        assert rc == 0
        pts = out["series"]
        assert [p["trade_date"] for p in pts] == ["2026-01-04", "2026-01-05"]
        assert pts[0]["pct_rank3_close"] == 100.0
        assert pts[1]["pct_rank3_close"] == pytest.approx(66.6667, abs=1e-4)

    def test_slope_cli_series(self, monkeypatch, capsys):
        rc, out = _run_cli(monkeypatch, capsys, _query_payload([1.0, 3.0, 2.0, 5.0]),
                           "--indicator", "slope", "--window", "3", "--tail", "0")
        assert rc == 0
        pts = out["series"]
        assert pts[2]["slope3_close"] == pytest.approx(0.5, abs=1e-4)
        assert pts[3]["slope3_close"] == pytest.approx(1.0, abs=1e-4)

    def test_on_amount_key_suffix(self, monkeypatch, capsys):
        payload = _query_payload([1.0, 2.0, 3.0, 4.0],
                                 amounts=[100.0, 300.0, 200.0, 150.0])
        for indicator, value in (("window_median", 200.0),
                                 ("pct_rank", 33.3333),
                                 ("slope", -75.0)):
            rc, out = _run_cli(monkeypatch, capsys, payload,
                               "--indicator", indicator, "--window", "3",
                               "--on", "amount", "--tail", "1")
            assert rc == 0
            assert out["params"]["on"] == "amount"
            point = out["series"][-1]
            key = f"{indicator}3_amount"
            assert set(point) == {"trade_date", key}
            assert point[key] == pytest.approx(value, abs=1e-4)
        # 最后一点 amount 窗口 [300,200,150]：中位数 200；
        # 分位 <=150 仅 1 根 → 1/3*100=33.33；斜率 = -150/2 = -75
        # （Σ(x-x̄)(y-ȳ) = -250/3 + -200/3 = -150，Σ(x-x̄)² = 2）

    def test_on_volume_vs_close_differ(self, monkeypatch, capsys):
        # --on 不同列输出不同 key 与数值（volume 为 1000000+i 线性递增）
        payload = _query_payload([5.0, 4.0, 3.0])
        rc, out = _run_cli(monkeypatch, capsys, payload,
                           "--indicator", "slope", "--window", "3",
                           "--on", "volume", "--tail", "1")
        assert rc == 0
        assert out["series"][-1]["slope3_volume"] == pytest.approx(1.0, abs=1e-4)

    @pytest.mark.parametrize("indicator", ["window_median", "pct_rank", "slope"])
    def test_insufficient_data_exit_0(self, monkeypatch, capsys, indicator):
        rc, out = _run_cli(monkeypatch, capsys, _query_payload([10.0, 11.0]),
                           "--indicator", indicator, "--window", "3")
        assert rc == 0
        assert out["status"] == "insufficient_data"
        assert out["indicator"] == indicator
        assert out["required_length"] == 3
        assert out["available_length"] == 2

    def test_insufficient_after_suspended_rows_removed(self, monkeypatch, capsys):
        # 停牌占位行剔除后只剩 2 根，不足窗口 3
        payload = _query_payload([1.0, 3.0, 2.0])
        payload["rows"][1]["suspended"] = True
        rc, out = _run_cli(monkeypatch, capsys, payload,
                           "--indicator", "window_median", "--window", "3")
        assert rc == 0
        assert out["status"] == "insufficient_data"
        assert out["available_length"] == 2
        assert out["excluded_suspended"]["count"] == 1

    @pytest.mark.parametrize("indicator", ["window_median", "pct_rank"])
    def test_bad_window_exit_2(self, monkeypatch, capsys, indicator):
        rc, out = _run_cli(monkeypatch, capsys, _query_payload([1.0, 2.0, 3.0]),
                           "--indicator", indicator, "--window", "0")
        assert rc == 2
        assert out["status"] == "error"

    def test_slope_window_one_exit_2(self, monkeypatch, capsys):
        rc, out = _run_cli(monkeypatch, capsys, _query_payload([1.0, 2.0, 3.0]),
                           "--indicator", "slope", "--window", "1")
        assert rc == 2
        assert out["status"] == "error"

    def test_bad_on_param_exit_2(self, monkeypatch, capsys):
        rc, out = _run_cli(monkeypatch, capsys, _query_payload([1.0, 2.0, 3.0]),
                           "--indicator", "pct_rank", "--window", "3",
                           "--on", "change_percent")
        assert rc == 2
        assert out["status"] == "error"

    def test_required_length_entries(self):
        assert indicators.required_length("window_median", {"window": 250}) == 250
        assert indicators.required_length("pct_rank", {"window": 242}) == 242
        assert indicators.required_length("slope", {"window": 20}) == 20
