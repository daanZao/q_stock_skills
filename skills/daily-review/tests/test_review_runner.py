"""review_runner 批量 runner 测试（issue #255）：单 MCP 会话批量、顺序与失败降级、
超时/挂起检测、分步耗时记录。全部走 fake MCP stdio server，不依赖真实 PG/网络。"""

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import review_runner  # noqa: E402

FAKE_SERVER = Path(__file__).resolve().parent / "fake_mcp_server.py"
TRADE_DATE = "20261217"


def _server_cmd() -> str:
    return f"{sys.executable} {FAKE_SERVER}"


def _run(capsys, tmp_path, *extra, trade_date=TRADE_DATE):
    out_dir = tmp_path / "review"
    argv = [
        "--trade-date", trade_date,
        "--out", str(out_dir),
        "--server", _server_cmd(),
        *extra,
    ]
    rc = review_runner.main(argv)
    captured = capsys.readouterr()
    return rc, captured, out_dir


def _summary(out_dir: Path) -> dict:
    return json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))


def _call_log(tmp_path: Path) -> list[dict]:
    path = tmp_path / "calls.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_batch_run_single_session_with_step_timings(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("FAKE_MCP_CALL_LOG", str(tmp_path / "calls.jsonl"))

    rc, captured, out_dir = _run(capsys, tmp_path)

    assert rc == 0
    summary = _summary(out_dir)
    # 单个 MCP 会话：只有一个 fake server 进程（session_start 仅 1 条）
    log = _call_log(tmp_path)
    assert sum(1 for e in log if e["event"] == "session_start") == 1
    assert len({e.get("pid") for e in log if e["event"] == "session_start"}) == 1
    calls = [e for e in log if e["event"] == "tools/call"]
    # 请求总数与调用日志一致（单会话批量调用，不再每次新起子进程）
    assert summary["totals"]["requests"] == len(calls)
    assert summary["totals"]["requests"] >= 75 + 75 + 7 + 7
    # 分步耗时与请求数逐步骤记录
    assert [s["step"] for s in summary["steps"]] == [
        "readiness",
        "index_history",
        "market_indices",
        "snapshot",
        "boards_history",
        "lhb",
        "top_daily",
        "top_industry",
        "indicators",
    ]
    for step in summary["steps"]:
        assert step["elapsed_s"] >= 0
        assert "requests" in step and "failures" in step
    by_step = {s["step"]: s for s in summary["steps"]}
    assert by_step["index_history"]["requests"] == 9
    assert by_step["market_indices"]["requests"] == 9
    assert by_step["top_daily"]["requests"] == 75
    assert by_step["top_industry"]["requests"] == 75
    assert by_step["indicators"]["pipeline_calls"] > 0
    assert summary["totals"]["pipeline_calls"] >= 75
    # 调用顺序：就绪探测在前、行业归属在个股日线之后
    tools = [e["tool"] for e in calls]
    assert tools[0] == "query_collection_log"
    assert tools.index("query_snapshot") < tools.index("query_index_daily")
    # 顺序：指数历史集中在第 2 步；行业归属（sw_industry_class）在个股日线之后
    index_history_positions = [
        i for i, e in enumerate(calls) if e["tool"] == "query_index_daily"
    ]
    assert index_history_positions == list(range(7, 16))  # 就绪 7 次之后 9 次连续调用
    daily_positions = [i for i, e in enumerate(calls) if e["tool"] == "query_daily_qfq"]
    industry_positions = [
        i
        for i, e in enumerate(calls)
        if e["tool"] == "query_board_data"
        and e["arguments"].get("table") == "sw_industry_class"
    ]
    assert len(daily_positions) == 75 and len(industry_positions) == 75
    assert max(daily_positions) < min(industry_positions)
    # stdout 只打印小摘要（不落大 JSON）
    printed = json.loads(captured.out)
    assert printed["status"] == "ok"
    assert printed["summary_path"].endswith("summary.json")
    assert printed["render_path"].endswith("render.md")
    assert (out_dir / "render.md").exists()
    # 就绪台账与指数/板块/前 75 数据齐备
    assert summary["readiness"]["market_snapshot"]["verdict"] == "就绪"
    assert summary["readiness"]["lhb_basic"]["rows"] == 2
    assert len(summary["indices"]) == 9
    assert all(i["market"] for i in summary["indices"])
    assert summary["index_corr"]["window_20"]["symbols"]
    assert summary["market_vol_price"]["vol_price"]
    assert summary["snapshot"]["amount_chg_pct"] is not None
    assert len(summary["top75"]) == 75
    assert summary["boards"]["count"] == 3
    assert all(row["chg5"] is not None for row in summary["boards"]["rows"])
    assert "data_gaps" in summary and "failures" in summary


def test_failure_degradation_is_recorded_not_fatal(monkeypatch, capsys, tmp_path):
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0  # 单股/单表失败降级，不算传输失败
    summary = _summary(out_dir)
    # 600569 日线整窗不可用 → 记入 failures 与 data_gaps，其余个股照常
    failed_codes = [
        f["params"]["stock_code"]
        for f in summary["failures"]
        if f["tool"] == "query_daily_qfq"
    ]
    assert failed_codes == ["600569"]
    assert any("600569" in gap for gap in summary["data_gaps"])
    entries = {row["stock_code"]: row for row in summary["top75"]}
    assert entries["600569"]["industry"] is not None  # 行业归属仍可取
    assert entries["600569"]["corr_20"] is None
    # 北交所代码：Universe 外空数据 + 无对应指数 + 行业归属未确认
    for code in ("430047", "830799"):
        assert entries[code]["industry"] is None
        assert entries[code]["benchmark"] is None
        assert entries[code]["corr_20"] is None
        assert entries[code]["empty_kind"] == "outside_qfq_universe"
    assert any("Universe 之外" in gap for gap in summary["data_gaps"])
    assert sum("Universe 之外" in gap for gap in summary["data_gaps"]) == 2
    # 归属未确认在渲染表里标注
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "归属未确认" in render


def test_step_timeout_detected_and_exits_nonzero(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("FAKE_MCP_HANG_ON", "query_index_daily")

    rc, _, out_dir = _run(capsys, tmp_path, "--step-timeout", "0.3")

    assert rc == 1  # 挂起不允许静默通过
    summary = _summary(out_dir)
    assert summary["status"] == "timeout"
    assert any("超时" in gap for gap in summary["data_gaps"])
    # 已完成的步骤仍记录耗时；后续步骤不再执行
    assert [s["step"] for s in summary["steps"]] == ["readiness", "index_history"]


def test_total_timeout_detected_and_exits_nonzero(monkeypatch, capsys, tmp_path):
    rc, _, out_dir = _run(capsys, tmp_path, "--total-timeout", "0.000001")

    assert rc == 1
    summary = _summary(out_dir)
    assert summary["status"] == "timeout"
    assert any("总耗时" in gap for gap in summary["data_gaps"])


def test_transport_error_exits_1(capsys, tmp_path):
    out_dir = tmp_path / "review"
    rc = review_runner.main(
        [
            "--trade-date", TRADE_DATE,
            "--out", str(out_dir),
            "--server", "/nonexistent/qstock-mcp",
        ]
    )
    assert rc == 1


def test_bad_params_exit_2(capsys, tmp_path):
    out_dir = tmp_path / "review"
    rc = review_runner.main(
        ["--trade-date", "2026-13-45", "--out", str(out_dir), "--server", _server_cmd()]
    )
    assert rc == 2
    rc = review_runner.main(
        ["--trade-date", TRADE_DATE, "--out", str(out_dir), "--top", "0",
         "--server", _server_cmd()]
    )
    assert rc == 2


# ---------------------------------------------------------------- 纯函数


@pytest.mark.parametrize(
    "code,expected",
    [
        ("600519", "000001"),
        ("688981", "000688"),
        ("000001", "399001"),
        ("300750", "399006"),
        ("430047", None),
        ("830799", None),
        ("920001", None),
    ],
)
def test_benchmark_index_for(code, expected):
    assert review_runner.benchmark_index_for(code) == expected


def test_amount_chg_pct_handles_missing():
    assert review_runner._amount_chg_pct(None, None) is None
    today = {"amount": {"total_amount": 110.0}}
    prev = {"amount": {"total_amount": 100.0}}
    assert review_runner._amount_chg_pct(today, prev) == pytest.approx(10.0)
    assert review_runner._amount_chg_pct(today, {"amount": {"total_amount": 0.0}}) is None


def test_pipeline_reuses_indicator_cli_semantics():
    """进程内管道与 CLI 同参数/退出码语义：insufficient_data 仍 exit 0。"""
    pipeline = review_runner.IndicatorPipeline()
    rows = [
        {"trade_date": f"2026010{i}", "open": 1.0, "high": 1.1, "low": 0.9,
         "close": 1.0 + i * 0.01, "volume": 100, "amount": 1000.0 + i,
         "change_percent": 1.0}
        for i in range(1, 4)
    ]
    rc, out = pipeline.run(
        ["vol_price", "--tail", "1"],
        {"status": "ok", "params": {"stock_code": "600519"}, "rows": rows},
    )
    assert rc == 0
    assert out["indicator"] == "vol_price"
    rc, out = pipeline.run(
        ["chg", "--window", "20", "--tail", "1"],
        {"status": "ok", "params": {"stock_code": "600519"}, "rows": rows},
    )
    assert rc == 0
    assert out["status"] == "insufficient_data"
    rc, out = pipeline.run(["chg", "--window", "5", "--on", "bogus"], {"rows": rows})
    assert rc == 2
    assert out["status"] == "error"


def test_industry_query_failure_is_distinguished_from_unmatched(
    monkeypatch, capsys, tmp_path
):
    """归属查询失败（status=error）与"字典无该股"必须可区分，并进 data_gaps。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    entries = {row["stock_code"]: row for row in summary["top75"]}
    # 600568：字典查询失败 → 标 industry_query_failed，且入 data_gaps
    assert entries["600568"]["industry"] is None
    assert entries["600568"]["industry_query_failed"] is True
    assert any(
        "600568" in gap and "归属查询失败" in gap for gap in summary["data_gaps"]
    )
    # 430047：字典无该股（Universe 外）→ 不是查询失败
    assert entries["430047"]["industry_query_failed"] is False
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "归属未确认（查询失败）" in render
    assert "| 430047 |" in render


def test_pipeline_unavailable_records_single_failure_and_gap(
    monkeypatch, capsys, tmp_path
):
    """指标管道不可用：只记一次失败 + data_gaps，取数与进度照常落盘。"""

    def _boom(*args, **kwargs):
        raise RuntimeError("指标管道不可用")

    monkeypatch.setattr(review_runner, "IndicatorPipeline", _boom)
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0  # 单点失败降级，不丢取数
    summary = _summary(out_dir)
    assert summary["status"] == "ok"
    assert any("指标管道不可用" in gap for gap in summary["data_gaps"])
    pipeline_failures = [f for f in summary["failures"] if f["tool"] == "pipeline"]
    assert len(pipeline_failures) == 1
    assert len(summary["top75"]) == 75


def test_unexpected_step_exception_still_writes_summary(
    monkeypatch, capsys, tmp_path
):
    """步骤内部未预期异常：写 status=runner_error 摘要与 render，exit 1。"""

    def _boom(self):
        raise RuntimeError("步骤内部炸了")

    monkeypatch.setattr(review_runner.ReviewRunner, "step_lhb", _boom)
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 1
    summary = _summary(out_dir)
    assert summary["status"] == "runner_error"
    assert any("步骤内部炸了" in gap for gap in summary["data_gaps"])
    assert any(f["step"] == "lhb" for f in summary["failures"])
    # 已完成的步骤仍记录耗时；摘要与渲染都写盘
    assert [s["step"] for s in summary["steps"]][:5] == [
        "readiness", "index_history", "market_indices", "snapshot", "boards_history",
    ]
    assert (out_dir / "render.md").exists()


def test_tool_iserror_with_timeout_text_is_not_classified_as_hang(
    monkeypatch, capsys, tmp_path
):
    monkeypatch.setenv("FAKE_MCP_ISERROR_ON", "query_collection_log")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 1
    summary = _summary(out_dir)
    assert summary["status"] == "transport_error"  # 不是 timeout
    assert any("调用失败" in gap for gap in summary["data_gaps"])


@pytest.mark.parametrize(
    "close,ma5,ma20,expected",
    [
        (10.0, 9.5, 9.0, "收>MA5>MA20"),
        (10.0, 9.0, 9.5, "收>MA20>MA5"),
        (9.5, 10.0, 9.0, "MA5>收>MA20"),
        (9.0, 10.0, 9.5, "MA5>MA20>收"),
        (9.5, 9.0, 10.0, "MA20>收>MA5"),
        (9.0, 9.5, 10.0, "MA20>MA5>收"),
        (10.0, 10.0, 9.0, None),  # 收=MA5 平局：不可判定，不套符号串
        (10.0, 9.0, None, None),  # 任一值缺失
    ],
)
def test_ma_order_symbol_six_permutations(close, ma5, ma20, expected):
    assert review_runner._ma_order_symbol(close, ma5, ma20) == expected


def test_index_trading_dates_uses_union_calendar():
    """最近 5 个交易日 = 九条 index_daily 日期并集（缺日指数不把更早交易日挤进 5 列）。"""
    rows = {
        "000001": [{"trade_date": d} for d in ("20261215", "20261216", "20261217")],
        "000688": [
            {"trade_date": d}
            for d in ("20261211", "20261214", "20261215", "20261216", "20261217")
        ],
    }
    assert review_runner._index_trading_dates(rows) == LAST5_DATES


def test_last5_sequence_aligns_hole_to_calendar():
    """序列内缺交易日：该日值 null 并进缺日列表，不用更早日补位。"""
    rows = [
        {"trade_date": "20261214", "change_percent": 1.234},
        {"trade_date": "20261215", "change_percent": -0.555},
        {"trade_date": "20261217", "change_percent": 0.004},
    ]
    sequence, missing = review_runner._last5_sequence(rows, LAST5_DATES)
    assert [p["trade_date"] for p in sequence] == LAST5_DATES
    assert [p["change_percent"] for p in sequence] == [None, 1.23, -0.56, None, 0.0]
    assert missing == ["20261211", "20261216"]


# ---------------------------------------------------------------- 指数三表字段（#288 票 2）

LAST5_DATES = ["20261211", "20261214", "20261215", "20261216", "20261217"]


def _expected_index_ma(code: str) -> dict:
    """独立数据真值：fake server 的 60 根 index_daily 序列公式（seed + i*0.1 递增）。"""
    seed = 3000.0 + int(code) % 100
    closes = [round(seed + i * 0.1, 4) for i in range(60)]
    amounts = [100000.0 + i * 1000.0 for i in range(60)]
    ma5 = round(sum(closes[-5:]) / 5, 4)
    ma20 = round(sum(closes[-20:]) / 20, 4)
    close = closes[-1]
    last5 = []
    for i in (55, 56, 57, 58, 59):
        raw = seed + i * 0.1  # fake 用未舍入 close 计算 change_percent
        cp = round((raw / (raw - 0.1) - 1) * 100, 4)
        last5.append({"trade_date": LAST5_DATES[i - 55], "change_percent": round(cp, 2)})
    return {
        "close": close,
        "amount": amounts[-1],
        "amplitude": 1.5,  # fake 固定振幅
        "ma5": ma5,
        "ma20": ma20,
        "ma20_amount": round(sum(amounts[-20:]) / 20, 4),
        "spread": round((close - ma20) / ma20 * 100, 4),
        "last5": last5,
        "change_percent": round(
            ((seed + 59 * 0.1) / (seed + 59 * 0.1 - 0.1) - 1) * 100, 4
        ),
    }


def test_index_three_table_fields_from_existing_history(monkeypatch, capsys, tmp_path):
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    entries = {item["index_code"]: item for item in summary["indices"]}
    assert list(entries) == list(review_runner.MAJOR_INDICES)
    for code in ("000001", "000852", "000680"):
        item = entries[code]
        exp = _expected_index_ma(code)
        assert item["ma5"] == pytest.approx(exp["ma5"], abs=1e-3)
        assert item["ma20"] == pytest.approx(exp["ma20"], abs=1e-3)
        assert item["ma20_amount"] == pytest.approx(exp["ma20_amount"], abs=1e-3)
        assert item["ma_order"] == "收>MA5>MA20"
        assert item["ma20_spread_pct"] == pytest.approx(exp["spread"], abs=1e-3)
        assert item["last5_change_pct"] == exp["last5"]  # 5 个交易日 + 2 位舍入
        # D9：close 模式表 1 的当日行取 index_daily，量比仍取 market_indices 快照
        daily = item["daily"]
        assert set(daily) == {"trade_date", "close", "change_percent", "amplitude", "amount"}
        assert daily["trade_date"] == TRADE_DATE
        assert daily["close"] == pytest.approx(exp["close"], abs=1e-3)
        assert daily["change_percent"] == pytest.approx(exp["change_percent"], abs=1e-3)
        assert daily["amplitude"] == exp["amplitude"]
        assert daily["amount"] == exp["amount"]
        assert item["market"]["latest_price"] == 3000.0
        assert item["market"]["volume_ratio"] == 1.1


def test_render_index_three_tables_in_close_mode(monkeypatch, capsys, tmp_path):
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "### 表 1 · 行情与量能" in render
    assert "### 表 2 · 均线关系" in render
    assert "### 表 3 · 近 5 日涨跌幅%" in render
    assert (
        "| 指数 | 收盘 | 涨跌幅% | 振幅% | 量比 | 成交额(亿元) | 20日均额(亿元) "
        "| 20日涨跌% | 20日区间位置% | 20日区间(低~高) |"
    ) in render
    assert "| 指数 | MA5 | MA20 | 序关系 | 距MA20% |" in render
    assert "| 指数 | " + " | ".join(LAST5_DATES) + " |" in render
    # 成交额/20 日均额亿元展示（万元 ÷1e4）；序关系串来自 runner；九指数三表齐备
    assert render.count("| 15.90 | 14.95 |") == 9
    assert render.count("| 收>MA5>MA20 |") == 9
    assert render.count("指数000852") == 3
    assert "历史根数" not in render  # close 模式不再出旧单表


def test_midday_mode_keeps_single_index_table(monkeypatch, capsys, tmp_path):
    """D12：午市不承诺三张新表——新字段 null，render 维持现行单表。"""
    rc, _, out_dir = _run(capsys, tmp_path, "--mode", "midday")
    assert rc == 0
    summary = _summary(out_dir)
    assert summary["mode"] == "midday"
    for item in summary["indices"]:
        assert item["daily"] is None
        assert item["ma5"] is None and item["ma20"] is None
        assert item["ma20_amount"] is None
        assert item["ma_order"] is None
        assert item["ma20_spread_pct"] is None
        assert item["last5_change_pct"] is None
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "表 2 · 均线关系" not in render
    assert "| 指数 | 收盘 | 涨跌幅% |" in render
    assert not any("index_daily 末日" in gap for gap in summary["data_gaps"])


def test_stale_index_daily_row_marks_gaps_not_yesterdays_numbers(
    monkeypatch, capsys, tmp_path
):
    """末日早于复盘日：新字段留 null + data_gaps，不以前一日行冒充当日（D9）。"""
    monkeypatch.setenv("FAKE_MCP_INDEX_END", "20261215")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    gaps = [g for g in summary["data_gaps"] if "index_daily 末日" in g]
    assert len(gaps) == 9
    assert all("20261215" in g for g in gaps)
    for item in summary["indices"]:
        assert item["daily"] is None
        assert item["ma5"] is None and item["ma20"] is None
        assert item["ma20_amount"] is None
        assert item["ma_order"] is None
        assert item["ma20_spread_pct"] is None
        assert item["last5_change_pct"] is None
        # 以当日为主的历史列同样留 null（不以前一日序列结果冒充当日）
        for key in ("chg20", "rolling_min20", "rolling_max20", "range_position_pct"):
            assert item["history"][key] is None
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    # 表 1 收盘/涨跌幅/振幅/成交额/20 日均额/20 日涨跌/区间位置/区间全「—」，量比仍取 market_indices
    assert "| 指数000001 | — | — | — | 1.10 | — | — | — | — | — |" in render

