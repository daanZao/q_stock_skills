"""review_runner 批量 runner 测试（issue #255）：单 MCP 会话批量、顺序与失败降级、
超时/挂起检测、分步耗时记录。全部走 fake MCP stdio server，不依赖真实 PG/网络。"""

import json
import statistics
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
        "zt_pool",
        "lhb",
        "top_daily",
        "top_industry",
        "amount_rank",
        "indicators",
        "weekly_labels",
        "financials",
        "overseas_anchors",
        "mx_consensus",
        "mx_flow",
        "minute60",
    ]
    for step in summary["steps"]:
        assert step["elapsed_s"] >= 0
        assert "requests" in step and "failures" in step
    by_step = {s["step"]: s for s in summary["steps"]}
    # #439：周线标签 1 次 aggregate="breadth" + 75 次逐股周线；财报 75 次 query_financials
    assert by_step["weekly_labels"]["requests"] == 76
    assert by_step["financials"]["requests"] == 75
    # #441：海外收盘锚点仅 1 次 query_overseas_daily（4 锚点），零外部请求
    assert by_step["overseas_anchors"]["requests"] == 1
    # #444：妙想两槽各 1 次只读查询 + 1 次只读台账 detail，零外部请求
    assert by_step["mx_consensus"]["requests"] == 2
    assert by_step["mx_flow"]["requests"] == 2
    # #447：指数层 9 + 全市场聚合 1 + 窄池逐股 75 = 85 次只读 MCP 请求
    assert by_step["minute60"]["requests"] == 85
    assert by_step["index_history"]["requests"] == 9
    assert by_step["market_indices"]["requests"] == 9
    assert by_step["top_daily"]["requests"] == 75
    assert by_step["top_industry"]["requests"] == 75
    # 30 日上榜次数（#294 M7/M8）：T-30..T-1 逐日 query_amount_rank 共 30 次
    assert by_step["amount_rank"]["requests"] == 30
    # 三池（#291）：当日三池行复用就绪探测（0 次）+ 1 次窗口台账 + 10 日回溯 + 6 只当日归属
    assert by_step["zt_pool"]["requests"] == 17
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
    assert index_history_positions == list(range(6, 15))  # 就绪 6 次之后 9 次连续调用
    daily_positions = [i for i, e in enumerate(calls) if e["tool"] == "query_daily_qfq"]
    # 前 75 归属在个股日线之后；三池（#291）当日个股归属另有 6 次（zt_pool 步内，更早）
    industry_positions = [
        i
        for i, e in enumerate(calls)
        if e["tool"] == "query_board_data"
        and e["arguments"].get("table") == "sw_industry_class"
        and i > max(daily_positions)
    ]
    pool_industry_positions = [
        i
        for i, e in enumerate(calls)
        if e["tool"] == "query_board_data"
        and e["arguments"].get("table") == "sw_industry_class"
        and i < min(daily_positions)
    ]
    assert len(daily_positions) == 75 and len(industry_positions) == 75
    assert max(daily_positions) < min(industry_positions)
    assert len(pool_industry_positions) == 6  # 当日三池 6 只（真实日 79 次量级）
    # stdout 只打印小摘要（不落大 JSON）
    printed = json.loads(captured.out)
    assert printed["status"] == "ok"
    assert printed["summary_path"].endswith("summary.json")
    assert printed["render_path"].endswith("render.md")
    assert (out_dir / "render.md").exists()
    # 就绪台账与指数/板块/前 75 数据齐备
    assert summary["readiness"]["market_snapshot"]["verdict"] == "就绪"
    assert summary["readiness"]["market_snapshot"]["role"] == "non_core_cross_check"
    assert summary["readiness"]["lhb_basic"]["rows"] == 2
    # 收盘复盘核心输入 3 槽（ADR 0035 / #433）+ 日线覆盖槽；market_indices/strong_stocks 不进台账
    assert list(summary["readiness"]) == [
        "market_boards", "zt_pool", "index_daily", "stock_daily",
        "market_snapshot", "lhb_basic",
    ]
    assert summary["readiness"]["index_daily"]["verdict"] == "就绪"
    assert summary["readiness"]["index_daily"]["rows"] == 9
    assert summary["readiness"]["stock_daily"]["rows"] == 75
    assert summary["readiness"]["stock_daily"]["verdict"] == "就绪"
    assert summary["core_missing_permanent"] == []
    assert len(summary["indices"]) == 9
    assert all(i["market"] for i in summary["indices"])
    assert summary["index_corr"]["window_20"]["symbols"]
    assert summary["market_vol_price"]["vol_price"]
    assert summary["snapshot"]["amount_chg_pct"] is not None
    assert summary["market_daily"]["amount_chg_pct"] is not None
    assert summary["market_daily"]["up"] is not None
    assert len(summary["top75"]) == 75
    assert summary["boards"]["count"] == 12  # 2 个申万一级 + 10 个申万二级（#317 V6 样本）
    assert all(row["chg5"] is not None for row in summary["boards"]["rows"])
    # 板块排名矩阵（#289，零新增查询）与三池小节（#291）
    assert summary["board_rotation"]["industry_l1"]["gain"]
    assert summary["zt_pool"]["overview"]["counts"] == {"zt": 3, "dt": 1, "zb": 2}
    # §四 52 周中位/分位 + 30 日上榜（#294 票 B）与 §五 相对强弱曲线（#317）
    assert summary["top75_52w"] and summary["top75_30d_rank"]
    assert summary["top75_rankings"]["a1_diff_max"]
    assert summary["board_rs"]["series"]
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
    # 中文指数名在三表之外还出现在 corr 矩阵与 RS 附录（#317 V1）
    assert render.count("指数000852") >= 3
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


# ------------------------------------------- 收盘复盘核心输入（ADR 0034 / #385）


def _market_indices_cells(render: str, index_code: str) -> dict:
    """解析 close 模式表 1 某指数行的单元格（列：指数/收盘/涨跌幅/振幅/量比/…）。"""
    line = next(
        row for row in render.splitlines() if row.startswith(f"| 指数{index_code} |")
    )
    cells = [cell.strip() for cell in line.strip("|").split("|")]
    return {
        "close": cells[1],
        "change_percent": cells[2],
        "amplitude": cells[3],
        "volume_ratio": cells[4],
        "amount": cells[5],
    }


@pytest.mark.parametrize("injection", ["error", "empty"])
def test_index_daily_ready_when_market_indices_missing(
    monkeypatch, capsys, tmp_path, injection
):
    """核心输入对齐 index_daily：快照缺失/date_mismatch 不影响指数就绪，量比「—」+ 单条缺口。"""
    if injection == "error":
        monkeypatch.setenv("FAKE_MCP_MARKET_INDICES_ERROR", "20261222")
    else:
        monkeypatch.setenv("FAKE_MCP_MARKET_INDICES_EMPTY", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    assert summary["readiness"]["index_daily"]["verdict"] == "就绪"
    assert "market_indices" not in summary["readiness"]
    assert "strong_stocks" not in summary["readiness"]
    assert summary["core_missing_permanent"] == []
    # market_indices 仍按 9 code 探测（量比原值来源），但只是可选列
    by_step = {step["step"]: step for step in summary["steps"]}
    assert by_step["market_indices"]["requests"] == 9
    for item in summary["indices"]:
        assert item["market"] is None
        assert item["daily"]["trade_date"] == TRADE_DATE
    # data_gaps 只记一条汇总量比快照缺口（无逐 code market_indices 缺刷屏）
    gaps = [gap for gap in summary["data_gaps"] if "market_indices" in gap]
    assert len(gaps) == 1
    assert "量比" in gaps[0] and "—" in gaps[0]
    assert not any("market_indices 缺 " in gap for gap in summary["data_gaps"])
    # 表 1 量比列「—」，其余当日行情仍来自 index_daily
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    cells = _market_indices_cells(render, "000001")
    assert cells["volume_ratio"] == "—"
    assert cells["close"] != "—" and cells["change_percent"] != "—"
    assert cells["amount"] != "—"


def test_index_daily_missing_today_rows_not_masked_by_snapshot(
    monkeypatch, capsys, tmp_path
):
    """当日行缺失且快照有最新价：index_daily 仍判未就绪，daily/长窗指标 null 不兜底。"""
    monkeypatch.setenv("FAKE_MCP_INDEX_END", "20261215")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    assert summary["readiness"]["index_daily"]["verdict"] == "未采集"
    assert summary["readiness"]["index_daily"]["rows"] == 0
    assert summary["core_missing_permanent"] == ["index_daily"]
    for item in summary["indices"]:
        assert item["daily"] is None
        assert item["ma5"] is None and item["ma20"] is None
        assert item["ma20_amount"] is None and item["ma_order"] is None
        assert item["ma20_spread_pct"] is None and item["last5_change_pct"] is None
        for key in ("chg20", "rolling_min20", "rolling_max20", "range_position_pct"):
            assert item["history"].get(key) is None
        # 快照行虽有最新价，但只供量比列，不参与指数核心与区间位置兜底
        assert item["market"]["latest_price"] == 3000.0
    assert any(
        "index_daily" in gap and "未采集" in gap for gap in summary["data_gaps"]
    )


@pytest.mark.parametrize(
    "ledger_status,expected_verdict,in_core_missing",
    [
        (None, "未采集", True),
        ("error", "采集失败", True),
        ("empty", "上游确认无数据", False),
        ("ok", "台账 ok 但当日行缺失", False),
    ],
)
def test_index_daily_missing_today_rows_attributed_by_ledger(
    monkeypatch, capsys, tmp_path, ledger_status, expected_verdict, in_core_missing
):
    """按 section="index_daily" 最新台账归因四态；永久缺失分子只收未采集/采集失败。"""
    monkeypatch.setenv("FAKE_MCP_INDEX_END", "20261215")
    if ledger_status:
        monkeypatch.setenv("FAKE_MCP_INDEX_DAILY_LEDGER", ledger_status)
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    info = summary["readiness"]["index_daily"]
    assert info["verdict"] == expected_verdict
    ledger = info["ledger"]
    if ledger_status is None:
        assert ledger is None
    else:
        assert ledger["status"] == ledger_status
    assert ("index_daily" in summary["core_missing_permanent"]) is in_core_missing
    assert any(
        expected_verdict in gap and "index_daily" in gap
        for gap in summary["data_gaps"]
    )


def test_index_daily_partial_missing_code_uses_ledger(monkeypatch, capsys, tmp_path):
    """当日行只缺一个指数也不判就绪；分子与归因按台账。"""
    monkeypatch.setenv("FAKE_MCP_INDEX_OMIT_CODE", "000680")
    monkeypatch.setenv("FAKE_MCP_INDEX_DAILY_LEDGER", "error")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    info = summary["readiness"]["index_daily"]
    assert info["rows"] == 8
    assert info["verdict"] == "采集失败"
    assert summary["core_missing_permanent"] == ["index_daily"]
    assert any("000680" in gap for gap in summary["data_gaps"])


def test_index_daily_complete_today_rows_win_over_stale_error_ledger(
    monkeypatch, capsys, tmp_path
):
    """当日行 9 指数齐全即就绪，不被历史遗留 error 台账推翻。"""
    monkeypatch.setenv("FAKE_MCP_INDEX_DAILY_LEDGER", "error")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    info = summary["readiness"]["index_daily"]
    assert info["rows"] == 9
    assert info["verdict"] == "就绪"
    assert summary["core_missing_permanent"] == []
    assert not any("核心输入" in gap for gap in summary["data_gaps"])


def test_index_daily_short_window_still_ready_but_degrades_long_window(
    monkeypatch, capsys, tmp_path
):
    """窗口不足 60 根：核心槽位仍就绪，只降级长窗指标并记窗口深度缺口。"""
    monkeypatch.setenv("FAKE_MCP_INDEX_COUNT", "30")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    info = summary["readiness"]["index_daily"]
    assert info["rows"] == 9
    assert info["verdict"] == "就绪"
    assert summary["core_missing_permanent"] == []
    window_gaps = [
        gap for gap in summary["data_gaps"] if "不足 60 根" in gap
    ]
    assert len(window_gaps) == 9
    assert all("历史仅 30 根" in gap for gap in window_gaps)


def test_strong_stocks_not_probed_or_counted_in_core(
    monkeypatch, capsys, tmp_path
):
    """strong_stocks 移出核心：不探测、不进就绪台账/永久缺失分子/补采判定。"""
    monkeypatch.setenv("FAKE_MCP_CALL_LOG", str(tmp_path / "calls.jsonl"))
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    assert "strong_stocks" not in summary["readiness"]
    assert "strong_stocks" not in summary["core_missing_permanent"]
    calls = _call_log(tmp_path)
    strong_calls = [
        event for event in calls
        if event["event"] == "tools/call"
        and event["arguments"].get("table") == "strong_stocks"
    ]
    assert strong_calls == []
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "strong_stocks" not in render


def test_close_mode_does_not_use_snapshot_price_for_range_close():
    """close 不再用 market_indices.latest_price 兜底区间位置收盘；midday 保持既有回退。"""
    rows = [{"trade_date": TRADE_DATE, "close": None}]
    market_row = {"latest_price": 3000.0}
    assert review_runner._index_range_close(rows, market_row, "close") is None
    assert review_runner._index_range_close(rows, market_row, "midday") == 3000.0
    assert review_runner._index_range_close(
        [{"trade_date": TRADE_DATE, "close": 3007.0}], market_row, "close"
    ) == 3007.0


def test_midday_keeps_market_indices_snapshot_reading(monkeypatch, capsys, tmp_path):
    """midday 回归：量比与单表仍整表读 market_indices；午市就绪口径保持旧探针集。"""
    rc, _, out_dir = _run(capsys, tmp_path, "--mode", "midday")
    assert rc == 0
    summary = _summary(out_dir)
    # ADR 0034 只约束 close：午市不就 index_daily 判就绪、仍保留旧 6 探针台账与旧核心集
    assert list(summary["readiness"]) == [
        "market_snapshot", "market_boards", "zt_pool",
        "strong_stocks", "market_indices", "lhb_basic",
    ]
    assert "index_daily" not in summary["readiness"]
    assert "index_daily" not in summary["core_missing_permanent"]
    assert summary["readiness"]["strong_stocks"]["verdict"] == "就绪"
    assert summary["readiness"]["market_indices"]["verdict"] == "就绪"
    assert not any("index_daily 核心输入" in gap for gap in summary["data_gaps"])
    for item in summary["indices"]:
        assert item["market"]["latest_price"] == 3000.0
        assert item["market"]["volume_ratio"] == 1.1
        assert item["daily"] is None
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "| 指数 | 收盘 | 涨跌幅% | 振幅% | 量比 |" in render
    assert "| 指数000001 | 3000.00 | 0.50 | 1.20 | 1.10 |" in render


def test_midday_market_indices_missing_records_single_summary_gap(
    monkeypatch, capsys, tmp_path
):
    """量比快照缺失（含 midday）：仍填字典不丢数据，缺口只记一条汇总。"""
    monkeypatch.setenv("FAKE_MCP_MARKET_INDICES_ERROR", "20261222")
    rc, _, out_dir = _run(capsys, tmp_path, "--mode", "midday")
    assert rc == 0
    summary = _summary(out_dir)
    assert all(item["market"] is None for item in summary["indices"])
    assert summary["readiness"]["market_indices"]["verdict"] == "台账 ok 但查询为空"
    assert summary["core_missing_permanent"] == []
    gaps = [gap for gap in summary["data_gaps"] if "market_indices" in gap]
    assert len(gaps) == 1
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "| 指数000001 | — | — | — | — |" in render


def test_runner_only_calls_read_only_mcp_query_tools(
    monkeypatch, capsys, tmp_path
):
    """历史/当日只读边界：runner 全流程只调 MCP 只读查询工具。"""
    monkeypatch.setenv("FAKE_MCP_CALL_LOG", str(tmp_path / "calls.jsonl"))
    rc, _, _ = _run(capsys, tmp_path)
    assert rc == 0
    calls = _call_log(tmp_path)
    tools = {
        event["tool"] for event in calls if event["event"] == "tools/call"
    }
    assert tools == {
        "query_collection_log",
        "query_snapshot",
        "query_board_data",
        "query_index_daily",
        "query_daily_qfq",
        "query_amount_rank",
        "query_weekly_qfq",
        "query_financials",
        "query_overseas_daily",
        "query_consensus_forecast",
        "query_stock_fund_flow",
        "query_index_minute60",
        "query_minute60_qfq",
    }



# ---------------------------------------------------------------- 板块排名矩阵（#289）


def test_rank_board_rows_orders_ties_by_board_code_and_keeps_negatives():
    """R4/R6：涨/跌幅榜排序、同值按 board_code 升序、不剔负值行、原值不重算。"""
    rows = [
        {"board_code": "480000", "board_name": "银行", "change_percent": 1.0},
        {"board_code": "110000", "board_name": "农林牧渔", "change_percent": 1.0},
        {"board_code": "430000", "board_name": "房地产", "change_percent": -2.5},
        {"board_code": "490000", "board_name": "非银金融", "change_percent": None},
    ]
    gain = review_runner._rank_board_rows(rows, descending=True)
    assert [r["board_code"] for r in gain] == ["110000", "480000", "430000", "490000"]
    assert [r["rank"] for r in gain] == [1, 2, 3, 4]
    assert gain[2]["change_percent"] == -2.5  # 不剔负值行
    loss = review_runner._rank_board_rows(rows, descending=False)
    assert [r["board_code"] for r in loss] == ["430000", "110000", "480000", "490000"]
    assert loss[0]["change_percent"] == -2.5  # 跌幅榜第 1 名 = 跌最多


def test_rank_board_rows_truncates_to_ten_rows():
    rows = [
        {
            "board_code": f"{100000 + i}",
            "board_name": f"板块{i}",
            "change_percent": round(i * 0.1, 4),
        }
        for i in range(14)
    ]
    ranked = review_runner._rank_board_rows(rows, descending=True)
    assert review_runner.BOARD_ROTATION_TOP_N == 10
    assert len(ranked) == 10
    assert [r["rank"] for r in ranked] == list(range(1, 11))
    assert ranked[0]["board_code"] == "100013"
    assert ranked[-1]["board_code"] == "100004"


def test_board_rotation_matrix_payload(monkeypatch, capsys, tmp_path):
    """R1–R6：一级/二级 × 涨幅/跌幅，按日期新→旧、每日 10 行、原值 change_percent。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    rotation = summary["board_rotation"]
    assert rotation["top_n"] == 10
    window = rotation["window_days"]
    assert len(window) == 10 and window[-1] == TRADE_DATE  # R3 含当日
    assert window == sorted(window)
    for board_type in ("industry_l1", "industry_l2"):
        for side in ("gain", "loss"):
            block = rotation[board_type][side]
            # R1：列 = 交易日（新→旧，最左 = 当日）
            assert [day["trade_date"] for day in block] == list(reversed(window))
            for day in block:
                rows = day["rows"]
                percents = [row["change_percent"] for row in rows]
                assert percents == sorted(percents, reverse=(side == "gain"))
                assert [row["rank"] for row in rows] == list(range(1, len(rows) + 1))
                assert all(
                    set(row) == {"rank", "board_code", "board_name", "change_percent"}
                    for row in rows
                )
    today_gain = rotation["industry_l1"]["gain"][0]
    assert today_gain["trade_date"] == TRADE_DATE
    assert [row["board_name"] for row in today_gain["rows"]] == ["农林牧渔", "银行"]
    assert [row["change_percent"] for row in today_gain["rows"]] == [0.6, 0.5]
    assert len(rotation["industry_l2"]["gain"][0]["rows"]) == 10  # 10 个申万二级行
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    for title in ("表 A · 一级行业每日涨幅前 10", "表 B · 一级行业每日跌幅前 10",
                  "表 C · 二级行业每日涨幅前 10", "表 D · 二级行业每日跌幅前 10"):
        assert f"### {title}" in render
    assert "| 排名 | " + " | ".join(reversed(window)) + " |" in render
    assert "农林牧渔 +0.60" in render  # 2 位小数带符号（R6）


def test_board_rotation_missing_day_is_empty_column(monkeypatch, capsys, tmp_path):
    """R3：窗口内缺日 → 该日 rows 空、整列「—」并进 data_gaps，不跳过凑窗。"""
    monkeypatch.setenv("FAKE_MCP_BOARDS_HOLE", "20261215")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    rotation = summary["board_rotation"]
    assert "20261215" in rotation["window_days"]  # 不跳过缺日凑窗
    assert len(rotation["window_days"]) == 10
    for board_type in ("industry_l1", "industry_l2"):
        for side in ("gain", "loss"):
            hole = next(
                day for day in rotation[board_type][side]
                if day["trade_date"] == "20261215"
            )
            assert hole["rows"] == []
    assert any(
        "板块轮动排名矩阵缺交易日" in gap and "20261215" in gap
        for gap in summary["data_gaps"]
    )
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "20261215" in render
    # 缺日列整列「—」（20261215 为窗口第 3 列）
    assert "| 1 | 农林牧渔 +0.60 | 农林牧渔 +0.60 | — |" in render


# ---------------------------------------------------------------- 三池（#291）


def test_zb_rate_pct_and_consecutive_distribution():
    assert review_runner._zb_rate_pct(50, 17) == pytest.approx(25.37)
    assert review_runner._zb_rate_pct(0, 0) is None
    distribution, missing = review_runner._consecutive_distribution(
        [
            {"consecutive_boards": 1},
            {"consecutive_boards": 3},
            {"consecutive_boards": 3},
            {"consecutive_boards": None},
        ]
    )
    assert distribution == [
        {"consecutive_boards": 3, "count": 2},
        {"consecutive_boards": 1, "count": 1},
    ]
    assert missing == 1  # L4 原值：null 不补 1


@pytest.mark.parametrize(
    "count,day_total,ledger,expected",
    [
        (2, 3, None, "就绪"),
        (0, 3, {"status": "ok", "detail": "zt: rows=3; partial_error=dt: 上游失败"}, "未采集"),
        (0, 3, {"status": "ok", "detail": "zt: rows=3; dt: rows=0"}, "上游确认无数据"),
        (0, 0, None, "未采集"),
        (0, 0, {"status": "error", "error_kind": "upstream_unreachable"}, "采集失败"),
        (0, 0, {"status": "empty", "error_kind": "no_data_for_date"}, "上游确认无数据"),
    ],
)
def test_pool_day_verdict_rules(count, day_total, ledger, expected):
    """L7：失败文本只认 detail 的 partial_error 段；台账无行按未采集同等。"""
    assert review_runner._pool_day_verdict(count, day_total, "dt", ledger) == expected


def test_zt_pool_overview_and_today_industry(monkeypatch, capsys, tmp_path):
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    pool = summary["zt_pool"]
    overview = pool["overview"]
    assert overview["counts"] == {"zt": 3, "dt": 1, "zb": 2}
    assert overview["total"] == 6 and overview["unique_stocks"] == 6
    # 炸板率 = 炸板 ÷（涨停 + 炸板）= 2/5
    assert overview["zb_rate_pct"] == pytest.approx(40.0)
    assert overview["consecutive_boards_distribution"][0] == {
        "consecutive_boards": 5,
        "count": 1,
    }
    assert overview["max_consecutive_boards"] == 5
    assert overview["missing_consecutive_boards_rows"] == 0
    # L5：只做当日三池个股的申万一级聚合，只列有家数的行业
    industry = pool["industry"]
    assert [b["level1_name"] for b in industry["level1"]] == ["银行", "房地产", "非银金融"]
    assert industry["level1"][0] == {
        "level1_code": "480000",
        "level1_name": "银行",
        "zt": 3,
        "dt": 0,
        "zb": 0,
        "total": 3,
    }
    assert industry["level1"][1]["zb"] == 2
    assert industry["level1"][2]["dt"] == 1
    assert [b["level1_name"] for b in industry["top_gainers"]] == ["银行"]
    assert industry["unattributed"]["total"] == 0
    assert industry["query_failed"] == []


def test_zt_pool_lookback_window_excludes_today_and_history_only(
    monkeypatch, capsys, tmp_path
):
    """L2 窗口不含当日、L3 只列窗口内有轨迹的今日三池个股、L4 原值。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    lookback = summary["zt_pool"]["lookback"]
    window = lookback["window"]
    assert len(window) == 10 and max(window) < TRADE_DATE  # T-10..T-1
    assert window == sorted(window)
    assert lookback["window_start"] == window[0]
    assert lookback["window_end"] == window[-1]
    rows = {row["stock_code"]: row for row in lookback["rows"]}
    assert [row["stock_code"] for row in lookback["rows"]] == [
        "600001", "600003", "600004", "600006",
    ]
    # 600099 只出现在窗口、不在今日三池 → 不进表；600002/600005 无窗口历史 → 不进表
    assert "600099" not in rows
    assert "600002" not in rows and "600005" not in rows
    assert lookback["total_today_stocks"] == 6
    assert lookback["omitted_count"] == 2
    assert rows["600001"]["today_pools"] == ["zt"]
    assert rows["600001"]["today_consecutive_boards"] == 3
    assert rows["600001"]["zt_count"] == 8 and rows["600001"]["dt_count"] == 1
    assert rows["600001"]["max_consecutive_boards"] == 5
    assert rows["600001"]["zt_dates"] == sorted(rows["600001"]["zt_dates"])
    assert TRADE_DATE not in rows["600001"]["zt_dates"]
    # 跌停/炸板行没有连板计数 → 「—」（null）
    assert rows["600004"]["max_consecutive_boards"] is None
    assert rows["600004"]["today_consecutive_boards"] is None
    assert rows["600004"]["dt_count"] == 5
    assert rows["600006"]["zb_count"] == 4


def test_zt_pool_missing_pool_days_use_ledger_detail(monkeypatch, capsys, tmp_path):
    """L7：行数 0 + 台账 partial_error 点名该池 → 未采集；台账 error → 采集失败。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    lookback = summary["zt_pool"]["lookback"]
    missing = {item["trade_date"]: item for item in lookback["missing_days"]}
    assert sorted(missing) == ["20261204", "20261209", "20261214"]
    assert missing["20261204"]["pools"] == ["dt", "zb"]
    assert missing["20261204"]["verdicts"]["dt"] == "未采集"
    assert missing["20261209"]["pools"] == ["zt"]
    assert missing["20261214"]["pools"] == ["zt", "dt", "zb"]
    assert missing["20261214"]["verdicts"]["zt"] == "采集失败"
    days = {day["trade_date"]: day for day in lookback["days"]}
    assert days["20261214"]["counts"] == {"zt": 0, "dt": 0, "zb": 0}  # 不补 0
    assert any(
        "缺跌停/炸板池" in gap and "20261204" in gap for gap in summary["data_gaps"]
    )
    assert any("可得日下界" in gap for gap in summary["data_gaps"])
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "### ① 三池概览" in render
    assert "### ③ 当日板块分布（申万一级，只列有家数的行业）" in render
    assert "### ④ 10 日回溯（今日三池个股的窗口轨迹）" in render
    assert "| 20261214 | 涨停/跌停/炸板 |" in render
    assert "## 三附、龙虎榜" in render  # L10：龙虎榜独立成块


def test_zt_pool_ledger_without_rows_is_not_normal_empty(monkeypatch, capsys, tmp_path):
    """台账无行（启用前/未落）按「未采集」同等，不得当正常空数据。"""
    monkeypatch.setenv("FAKE_MCP_ZT_LEDGER_OFF", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    lookback = summary["zt_pool"]["lookback"]
    day = next(d for d in lookback["days"] if d["trade_date"] == "20261214")
    assert day["ledger"] is None
    assert day["verdicts"] == {"zt": "未采集", "dt": "未采集", "zb": "未采集"}
    missing_dates = {item["trade_date"] for item in lookback["missing_days"]}
    assert {"20261204", "20261209", "20261214"} <= missing_dates


def test_zt_pool_today_detail_feeds_l12_blocks(monkeypatch, capsys, tmp_path):
    """L12：跌停只给家数 + 明细（时间 / 板型），炸板给 zb_info 原值，zt 保留旧块输入。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    today = summary["zt_pool"]["today"]
    # zt 明细按连板降序（旧块 题材聚类 / 封单额 / 连板 的输入）
    assert [r["stock_code"] for r in today["zt"]] == ["600003", "600001", "600002"]
    assert today["zt"][0]["consecutive_boards"] == 5
    assert today["zt"][0]["reason_type"] == "题材A"
    assert today["zt"][0]["limit_up_type"] == "连板"
    assert today["zt"][0]["sealed_amount"] == 12000.0
    # dt 行只有 limit_up_time + limit_up_type，没有连板计数与题材
    assert [r["stock_code"] for r in today["dt"]] == ["600004"]
    assert today["dt"][0]["limit_up_time"] == "10:15"
    assert today["dt"][0]["limit_up_type"] == "首封"
    assert today["dt"][0]["consecutive_boards"] is None
    assert today["dt"][0]["reason_type"] is None
    # zb 行只有 limit_up_time + zb_info 原值
    assert [r["stock_code"] for r in today["zb"]] == ["600005", "600006"]
    assert today["zb"][0]["zb_info"] == "2"
    assert today["zb"][0]["limit_up_time"] == "13:20"
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "### ①附 · 当日跌停 / 炸板明细（L12）" in render
    assert "| 600004 | 股票600004 | -10.00 | 10:15 | 首封 |" in render


# ---------------------------------------------------------------- §四 52 周 / 30 日（#294 票 B）


SHORT_HISTORY_CODE = "600567"  # fake 日线只 10 根（M6 样本不足）


def _fake_stock_closes(code: str) -> list[float]:
    """独立真值：fake server `_stock_bars` 的收盘序列（60 根，600567 只 10 根）。"""
    count = 10 if code == SHORT_HISTORY_CODE else 60
    num = int(code)
    seed = 20.0 + (num % 3)
    step = 0.05 + (num % 5) * 0.02
    if num % 2 == 0:
        step = -step
    return [round(seed + i * step, 4) for i in range(count)]


def test_top75_52w_median_diff_pct_rank_from_pipeline(monkeypatch, capsys, tmp_path):
    """M1–M4：52 周中位数/分位取管道输出；差值 = 收盘 − 中位（元，绝对差）。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    entries = {entry["code"]: entry for entry in summary["top75_52w"]}
    assert len(entries) == 75
    for code in ("600500", "600501", "000002", "300001"):
        entry = entries[code]
        closes = _fake_stock_closes(code)
        expected_median = statistics.median(closes)
        expected_rank = round(
            sum(1 for value in closes if value <= closes[-1]) / len(closes) * 100, 4
        )
        assert entry["status"] == "ok"
        assert entry["rows"] == 60  # 样本根数（窗口内交易日）
        assert entry["close"] == pytest.approx(closes[-1], abs=1e-3)
        assert entry["median"] == pytest.approx(expected_median, abs=1e-3)
        assert entry["diff"] == pytest.approx(closes[-1] - expected_median, abs=1e-3)
        assert entry["pct_rank"] == pytest.approx(expected_rank, abs=1e-3)
    # 分位是「在自身窗口序列里的排名百分位」：单调上行 100、单调下行 1/60×100
    assert entries["600501"]["pct_rank"] == pytest.approx(100.0)
    assert entries["600500"]["pct_rank"] == pytest.approx(100 / 60, abs=1e-3)
    assert entries["600501"]["diff"] > 0 and entries["600500"]["diff"] < 0
    # 输出顺序 = 分位降序（样本不足/缺失者列末）
    ranks = [
        entry["pct_rank"] for entry in summary["top75_52w"] if entry["status"] == "ok"
    ]
    assert ranks == sorted(ranks, reverse=True)
    assert summary["top75_rankings"]["window_52w"] == {
        "calendar_days": 365,
        "start": "20251217",
        "end": TRADE_DATE,
        "min_rows": 20,
        "insufficient_note": "上市交易日未满 20 日，不计算",
    }


def test_top75_52w_insufficient_and_missing_series_excluded(monkeypatch, capsys, tmp_path):
    """M6：窗口内交易日 < 20 → 写「未满20日」、不计算、不参与排序；序列缺失同样剔除。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    entries = {entry["code"]: entry for entry in summary["top75_52w"]}
    short = entries[SHORT_HISTORY_CODE]
    assert short["status"] == "未满20日"
    assert short["note"] == "上市交易日未满 20 日，不计算"
    assert short["rows"] == 10
    assert short["median"] is None and short["diff"] is None and short["pct_rank"] is None
    assert short["close"] is None
    for code in ("600569", "430047", "830799"):
        assert entries[code]["status"] == "序列缺失"
        assert entries[code]["median"] is None and entries[code]["pct_rank"] is None
    rankings = summary["top75_rankings"]
    excluded = {SHORT_HISTORY_CODE, "600569", "430047", "830799"}
    for key in ("a1_diff_max", "a2_diff_min", "a3_pct_rank_max", "a4_pct_rank_min"):
        assert not {row["code"] for row in rankings[key]} & excluded
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "上市交易日未满 20 日，不计算" in render
    # 表 A 四格均写同一文案（M6 §二 表样）
    assert (
        f"| {SHORT_HISTORY_CODE} | 股票{SHORT_HISTORY_CODE} | "
        + " | ".join(["上市交易日未满 20 日，不计算"] * 4)
        + " |"
    ) in render


def test_top_with_ties_expands_ties_at_tenth():
    """M10：第 10 名并列时向后全取；不足 10 行时全列。"""
    many = [
        {"code": f"{i:06d}", "stock_name": f"股{i}", "value": 10 if i < 12 else 5}
        for i in range(20)
    ]
    top = review_runner._top_with_ties(many, descending=True, limit=10)
    assert len(top) == 12 and {row["value"] for row in top} == {10}
    upward = [
        {"code": f"{i:06d}", "value": i} for i in range(15)
    ]
    assert len(review_runner._top_with_ties(upward, descending=True)) == 10
    low = [
        {"code": f"{i:06d}", "value": 1 if i < 11 else 2} for i in range(15)
    ]
    assert len(review_runner._top_with_ties(low, descending=False, limit=10)) == 11
    few = [{"code": c, "value": 1} for c in ("a", "b", "c")]
    assert len(review_runner._top_with_ties(few, descending=True)) == 3


def test_top75_rankings_and_30d_rank_from_amount_rank(monkeypatch, capsys, tmp_path):
    """M5/M7/M10：30 日窗口 T-30..T-1（不含当日）、30 次查询、六榜并列全列。"""
    monkeypatch.setenv("FAKE_MCP_CALL_LOG", str(tmp_path / "calls.jsonl"))
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    calls = _call_log(tmp_path)
    rank_calls = [
        e["arguments"]
        for e in calls
        if e["event"] == "tools/call" and e["tool"] == "query_amount_rank"
    ]
    assert len(rank_calls) == 31  # 就绪覆盖探针 1 次（当日）+ 30 日上榜窗口 30 次
    assert all(arg["limit"] == 75 for arg in rank_calls)
    queried = [arg["trade_date"] for arg in rank_calls]
    rankings = summary["top75_rankings"]
    window = rankings["window_30d"]["window"]
    assert [day for day in queried if day != TRADE_DATE] == window
    assert len(window) == 30 and window == sorted(window)
    assert TRADE_DATE not in window  # M7 不含当日
    assert rankings["window_30d"]["excludes_trade_date"] is True
    assert rankings["window_30d"]["window_start"] == window[0]
    assert rankings["window_30d"]["window_end"] == window[-1]
    entries = summary["top75_30d_rank"]
    assert len(entries) == 75
    days = [entry["days"] for entry in entries]
    assert days == sorted(days, reverse=True)
    assert all(value == 30 for value in days)
    # 榜 B1/B2 并列全列（同值且可 > 10 行）
    b1 = rankings["b1_days_max"]
    assert len(b1) >= 10 and len({row["value"] for row in b1}) == 1
    assert b1[0]["value"] == max(days)
    b2 = rankings["b2_days_min"]
    assert len({row["value"] for row in b2}) == 1
    assert b2[0]["value"] == min(days)
    # 榜 A3 分位并列全列（> 10 行）
    a3 = rankings["a3_pct_rank_max"]
    assert len(a3) > 10 and all(row["value"] == 100.0 for row in a3)
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    for title in (
        "表 A · 52 周位置（今日前 75，按分位降序）",
        "榜 A1 · 差值最大前 10",
        "榜 A2 · 差值最小前 10",
        "榜 A3 · 分位最高前 10",
        "榜 A4 · 分位最低前 10",
        "表 B · 30 日上榜次数（今日前 75）",
        "榜 B1 · 次数最多前 10",
        "榜 B2 · 次数最少前 10",
    ):
        assert f"### {title}" in render
    assert "| 代码 | 名称 | 收盘 | 52 周中位数 | 差值(元) | 分位% |" in render
    assert "| 代码 | 名称 | 上榜次数 |" in render
    assert "（T-30..T-1，不含当日）" in render
    assert "不是同一口径" in render  # 分位 ≠ 20 日区间位置


# ---------------------------------------------------------------- §五 中文矩阵 / RS（#317）


def test_corr_matrix_and_benchmark_use_chinese_index_names(monkeypatch, capsys, tmp_path):
    """V1：corr 矩阵行列头与附录前 75「所属指数」列用中文指数名，不裸代码。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    names = {item["index_code"]: item["index_name"] for item in summary["indices"]}
    symbols = summary["index_corr"]["window_20"]["symbols"]
    assert len(symbols) == 9  # 上限 9×9
    header = "| | " + " | ".join(names[code] for code in symbols) + " |"
    assert header in render
    assert "| " + names["000001"] + " |" in render
    corr_block = render.split("### 指数相关性 window_20")[1].split("\n\n")[0]
    for code in symbols:
        assert f"| {code} |" not in corr_block  # 行头不裸代码
    # summary 保留代码键（render 才转中文）
    assert summary["index_corr"]["window_20"]["matrix"]
    # 附录前 75「所属指数」列为中文名（北交所无所属指数 → 「—」）
    top_block = render.split("## 四、成交额前 75")[1].split("### 表 A")[0]
    assert "| 指数000001 |" in top_block
    assert "| — |" in top_block


def _ols_slope(values: list[float]) -> float:
    n = len(values)
    mean_x = (n - 1) / 2
    mean_y = sum(values) / n
    denom = sum((x - mean_x) ** 2 for x in range(n))
    numer = sum((x - mean_x) * (y - mean_y) for x, y in enumerate(values))
    return numer / denom


def test_board_rs_sample_curves_and_slope(monkeypatch, capsys, tmp_path):
    """V4–V8/V12：90 条 RS 曲线（10 板块 × 9 指数 × 20 点）+ 斜率 + 5 采样点。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    rs = summary["board_rs"]
    assert rs["exploratory"] is True
    assert rs["label"] == "探索类指标，口径未经验证"
    assert rs["rs_window"] == 20
    assert rs["board_days"] == 40  # board_days 11 → 40（V7）
    # V6：申万二级按 5 日累计涨跌幅 top5 + bottom5（并列 board_code 升序）
    level2 = [
        row for row in summary["boards"]["rows"] if row["board_type"] == "industry_l2"
    ]
    assert len(level2) == 10
    top5 = sorted(level2, key=lambda r: (-r["chg5"], r["board_code"]))[:5]
    bottom5 = sorted(level2, key=lambda r: (r["chg5"], r["board_code"]))[:5]
    assert [b["board_code"] for b in rs["boards"][:5]] == [r["board_code"] for r in top5]
    assert [b["board_code"] for b in rs["boards"][5:]] == [
        r["board_code"] for r in bottom5
    ]
    assert [b["sample_side"] for b in rs["boards"]] == ["top5"] * 5 + ["bottom5"] * 5
    # V5/V7：9 指数 × 10 板块 = 90 条曲线，每条 20 点
    assert [idx["index_code"] for idx in rs["indices"]] == list(
        review_runner.MAJOR_INDICES
    )
    assert len(rs["series"]) == 90
    dates = rs["sample_dates"]
    assert len(dates) == 20 and dates[-1] == TRADE_DATE and dates == sorted(dates)
    assert rs["sample_point_dates"] == [
        dates[0], dates[5], dates[10], dates[15], dates[19]
    ]
    for curve in rs["series"]:
        points = curve["points"]
        assert [point["trade_date"] for point in points] == dates
        values = [point["rs"] for point in points]
        assert all(value is not None for value in values)
        assert [p["trade_date"] for p in curve["samples"]] == rs["sample_point_dates"]
        # V8：斜率 = 20 点最小二乘（slope 管道输出，4 位小数）
        assert curve["slope"] == pytest.approx(_ols_slope(values), abs=1e-4)
        assert curve["index_name"]  # 中文指数名随曲线携带
    assert len({curve["slope"] for curve in rs["series"]}) > 1


def test_render_rs_one_line_summary_and_appendix(monkeypatch, capsys, tmp_path):
    """V9/V10：正文只一句概括，90 条曲线明细进附录，标注探索类。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert render.count("- 相对强弱（RS") == 1  # 正文只有一句概括
    assert "探索类指标，口径未经验证" in render
    appendix = render.split("## 附录 · 相对强弱（RS）曲线（探索类指标，口径未经验证）")
    assert len(appendix) == 2  # 附录存在且只出现一次
    body, tail = appendix[0], appendix[1]
    assert "RS 曲线" not in body.split("## 五、相关性与量价")[1].split("- 相对强弱")[0]
    sample_dates = summary["board_rs"]["sample_point_dates"]
    header = (
        "| 板块 | 指数 | 斜率(%/交易日) | " + " | ".join(sample_dates) + " |"
    )
    assert header in tail
    curve = summary["board_rs"]["series"][0]
    row_cells = " | ".join(
        f"{point['rs']:+.2f}" for point in curve["points"]
        if point["trade_date"] in sample_dates
    )
    assert f"| {curve['board_name']} | {curve['index_name']} |" in tail
    assert row_cells in tail
    assert "20 点完整序列与斜率见" in tail


# ---------------------------------------------------------------- v4 技术状态（#338）

def test_technical_states_close_reuse_existing_rows_without_mcp_calls(
    monkeypatch, capsys, tmp_path
):
    monkeypatch.setenv("FAKE_MCP_CALL_LOG", str(tmp_path / "calls.jsonl"))
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    technical = summary["technical"]
    assert technical["status"] == "ok"
    assert technical["rule_version"] == "proposal.1"
    assert technical["observation_bars"] == 10
    assert len(technical["indices"]) == 9
    assert len(technical["boards"]) == 10
    assert len(technical["top75"]) == 75
    assert technical["summary_counts"]["total"] == 94
    assert technical["summary_counts"]["error"] == 0
    # 两个组合指标完全复用 index_history / boards_history / top_daily，不新增 MCP 请求。
    by_step = {step["step"]: step for step in summary["steps"]}
    assert by_step["indicators"]["requests"] == 0
    assert summary["totals"]["requests"] == len([
        event for event in _call_log(tmp_path) if event["event"] == "tools/call"
    ])
    for group in ("indices", "boards", "top75"):
        entry = next(item for item in technical[group] if item["status"] == "ok")
        assert len(entry["price_action"]["series"]) == 10
        assert len(entry["volatility_state"]["series"]) == 10
        assert entry["price_action"]["latest"]["tags"]
        assert entry["volatility_state"]["latest"]["background"]["state"]
        assert "confirmation" in entry["volatility_state"]["latest"]
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "## 六、技术状态（proposal.1，待回测）" in render
    assert "proposal.1 不提升核心结论强度" in render


def test_technical_states_midday_skips_unfinished_daily_candle(capsys, tmp_path):
    rc, _, out_dir = _run(capsys, tmp_path, "--mode", "midday")
    assert rc == 0
    technical = _summary(out_dir)["technical"]
    assert technical["status"] == "skipped"
    assert "未完结" in technical["reason"]
    assert technical["indices"] == technical["boards"] == technical["top75"] == []
    assert "summary_counts" not in technical


def test_technical_states_short_and_missing_history_degrade_per_stock(capsys, tmp_path):
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    entries = {entry["code"]: entry for entry in _summary(out_dir)["technical"]["top75"]}
    short = entries[SHORT_HISTORY_CODE]
    assert short["status"] == "insufficient_data"
    assert short["price_action"]["status"] == "ok"  # 恰好 10 根可做 K 线观察
    assert short["volatility_state"]["status"] == "insufficient_data"  # 不足 39 根
    assert entries["600569"]["status"] == "no_data"
    assert entries["430047"]["status"] == "no_data"
    assert entries["830799"]["status"] == "no_data"

def test_technical_stock_outputs_keep_qfq_disclosures(capsys, tmp_path):
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    entries = _summary(out_dir)["technical"]["top75"]
    entry = next(item for item in entries if item["status"] == "ok")
    for indicator in ("price_action", "volatility_state"):
        assert entry[indicator]["price_basis"] == "qfq"
        assert entry[indicator]["disclosures"]["price_basis"] == "qfq"


def test_technical_error_takes_precedence_over_insufficient_data(monkeypatch):
    runner = review_runner.ReviewRunner(
        object(), trade_date=TRADE_DATE, mode="close", pipeline=object()
    )
    responses = iter([{"status": "insufficient_data", "message": "暖机不足"}, None])
    monkeypatch.setattr(runner, "_indicator", lambda *args: next(responses))
    rows = [{"trade_date": TRADE_DATE}]
    entry = runner._technical_entry("stock", "600519", "贵州茅台", rows)
    assert entry["status"] == "error"


# ---------------------------------------------------------------- #433 本地消费口径


def test_core_input_slots_three_and_snapshot_cross_only(monkeypatch, capsys, tmp_path):
    """ADR 0035 §1：3 槽 + 日线覆盖；快照移出核心，缺失只记 data_gaps 不阻断。"""
    assert review_runner.CORE_INPUT_SLOTS == (
        "market_boards", "zt_pool", "index_daily",
    )
    monkeypatch.setenv("FAKE_MCP_SNAPSHOT_MISSING", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    assert list(summary["readiness"]) == [
        "market_boards", "zt_pool", "index_daily", "stock_daily",
        "market_snapshot", "lhb_basic",
    ]
    snap = summary["readiness"]["market_snapshot"]
    assert snap["role"] == "non_core_cross_check"
    assert snap["verdict"] != "就绪"
    assert summary["core_missing_permanent"] == []
    assert summary["snapshot"]["available"] is False
    assert summary["market_daily"]["snapshot_cross"]["available"] is False
    assert summary["market_daily"]["up"] is not None
    assert any(
        "market_snapshot" in gap and "不阻断" in gap
        for gap in summary["data_gaps"]
    )
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "交叉披露（market_snapshot 快照口径）：缺失" in render


@pytest.mark.parametrize(
    "ledger,rows,verdict,permanent",
    [
        ("missing", 10, "未采集", True),
        ("error", 10, "采集失败", True),
        ("ok", 0, "台账 ok 但名单为空（异常缺口）", False),
        ("ok", 20, "台账 ok 但名单骤降（异常缺口）", False),
        ("ok", 74, "台账 ok 但名单未回满（异常缺口）", False),
        ("ok", 75, "就绪", False),
    ],
)
def test_stock_daily_coverage_verdict_and_attribution(
    monkeypatch, capsys, tmp_path, ledger, rows, verdict, permanent
):
    """3 槽替代就绪判据：台账 ok + 回满 75 行；覆盖不足按台账归因/异常披露。"""
    monkeypatch.setenv("FAKE_MCP_STOCK_DAILY_LEDGER", ledger)
    monkeypatch.setenv("FAKE_MCP_AMOUNT_RANK_ROWS", str(rows))
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    info = summary["readiness"]["stock_daily"]
    assert info["rows"] == rows
    assert info["required"] == 75
    assert info["verdict"] == verdict
    assert ("stock_daily" in summary["core_missing_permanent"]) is permanent
    if verdict != "就绪":
        assert any("stock_daily" in gap for gap in summary["data_gaps"])
    if verdict.startswith("台账 ok"):
        assert any(
            "异常缺口披露" in gap and "不冒充就绪" in gap
            for gap in summary["data_gaps"]
        )


def test_market_daily_main_basis_and_snapshot_cross_disclosure(
    monkeypatch, capsys, tmp_path
):
    """主口径日线聚合与快照口径并列披露，两口径家数差不混算。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    daily = summary["market_daily"]
    assert daily["source"] == "stock_daily_qfq"
    assert daily["excludes_bse"] is True
    assert daily["amount_unit"] == "万元"
    assert sum(
        daily[key] for key in ("up", "down", "flat", "no_change")
    ) == daily["total_rows"]
    cross = daily["snapshot_cross"]
    assert cross["available"] is True
    assert cross["status"] == "cross_disclosure_only"
    # fake 快照口径固定 up=20/down=10/flat=2，与日线主口径分开保存
    assert (cross["up"], cross["down"], cross["flat"]) == (20, 10, 2)
    assert cross["count_diff_vs_daily"] == {
        "up": cross["up"] - daily["up"],
        "down": cross["down"] - daily["down"],
        "flat": cross["flat"] - daily["flat"],
    }
    assert daily["down"] != cross["down"]  # 两口径数字不混算
    assert summary["snapshot"]["role"] == "non_core_cross_check"
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "主口径：stock_daily_qfq 全市场，剔北交所" in render
    assert "交叉披露（market_snapshot 快照口径" in render
    assert "两口径家数差" in render


def test_drawdown_indicators_formulas_and_median_reference(
    monkeypatch, capsys, tmp_path
):
    """断档三指标：连跌天数 / 两日累计跌幅分列 / 成交额相对前 5 日均额与中位数。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    dd = _summary(out_dir)["drawdown_indicators"]
    assert dd["consecutive_down_days"]["value"] == 0  # fake 上证序列单调上行
    two = dd["two_day_drop"]
    assert two["index_base_trade_date"] == "20261215"
    assert two["index_pct"] == pytest.approx(0.0067, abs=1e-4)

    def _ewr(day: str) -> float:
        ordinal = review_runner.parse_date(day).toordinal()
        return round(-0.5 + (ordinal % 7) * 0.15, 4)

    expected_breadth = round(
        ((1 + _ewr("20261216") / 100) * (1 + _ewr(TRADE_DATE) / 100) - 1) * 100, 4
    )
    assert two["breadth_pct"] == pytest.approx(expected_breadth, abs=1e-4)
    assert [p["trade_date"] for p in two["breadth_daily"]] == [
        "20261216", TRADE_DATE,
    ]
    amount = dd["amount_vs_normal"]
    prev5 = amount["prev5_dates"]
    assert len(prev5) == 5 and TRADE_DATE not in prev5

    def _total(day: str) -> float:
        ordinal = review_runner.parse_date(day).toordinal()
        return round(850000.0 + (ordinal % 5) * 1000.0, 2)

    expected_amounts = [_total(day) for day in prev5]
    assert amount["prev5_amounts"] == pytest.approx(expected_amounts)
    mean_amount = sum(expected_amounts) / 5
    median_amount = statistics.median(expected_amounts)
    today = _total(TRADE_DATE)
    assert amount["prev5_mean_amount"] == pytest.approx(mean_amount, abs=1e-3)
    assert amount["prev5_median_amount"] == pytest.approx(median_amount, abs=1e-3)
    assert amount["ratio_vs_mean"] == pytest.approx(today / mean_amount, abs=1e-5)
    assert amount["pct_vs_mean"] == pytest.approx(
        (today / mean_amount - 1) * 100, abs=1e-3
    )
    assert amount["ratio_vs_median"] == pytest.approx(today / median_amount, abs=1e-5)


def test_drawdown_missing_prior_day_is_null_with_gap(
    monkeypatch, capsys, tmp_path
):
    """缺任一交易日该项 null 记缺口，不代填（两日广度与成交额常态）。"""
    monkeypatch.setenv("FAKE_MCP_MARKET_SUMMARY_ZERO_DAYS", "20261216")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    dd = summary["drawdown_indicators"]
    assert dd["two_day_drop"]["breadth_pct"] is None
    amount = dd["amount_vs_normal"]
    assert amount["ratio_vs_mean"] is None
    assert amount["pct_vs_mean"] is None
    assert amount["ratio_vs_median"] is None
    assert any("两日累计跌幅（广度）" in gap for gap in summary["data_gaps"])
    assert any("成交额相对常态" in gap and "null" in gap for gap in summary["data_gaps"])


def test_attribution_blocks_v51_present_and_consistent(capsys, tmp_path):
    """v5.1 归因增强：前75节奏/ATR、热门板块、历史对比、板块联动、盘中时序。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)

    flow = summary["top75_flow"]
    assert flow["share_stats"] is not None
    assert flow["share_stats"]["sample_days"] >= 2
    assert flow["window"]["includes_today"] is True
    assert len(flow["share_series"]) >= 2
    assert isinstance(flow["new_entrants"], list)
    assert isinstance(flow["streak_rows"], list)
    assert flow["membership_buckets"]["persistent_20plus"] + flow[
        "membership_buckets"
    ]["frequent_10_19"] + flow["membership_buckets"]["new_or_streak1"] == len(
        flow["streak_rows"]
    )
    assert flow["stage_note"]
    assert "未验证" in flow["stage_note"]

    atr = summary["top75_atr_risk"]
    assert atr["covered"] == len(summary["top75"])
    assert len(atr["rows"]) == atr["covered"]
    assert atr["entered_1atr_count"] == sum(
        1 for row in atr["rows"] if row["entered_1atr_zone"]
    )
    assert atr["entered_2atr_count"] == sum(
        1 for row in atr["rows"] if row["entered_2atr_zone"]
    )
    assert "不构成止损指令" in atr["basis"]

    hot = summary["hot_boards"]["levels"]
    for level in ("industry_l1", "industry_l2"):
        assert hot[level]["board_count"] > 0
        assert hot[level]["top_today"]
        assert "rank_10d" in hot[level]["top_today"][0]
        assert "amount_ratio_10d" in hot[level]["top_today"][0]
        assert "leaders" in hot[level]["top_today"][0]
        assert "capacity_stocks" in hot[level]["top_today"][0]

    hist = summary["board_history_compare"]
    assert hist["months"]["current"] == TRADE_DATE[:6]
    assert hist["industry_l1"]["top_current_month"]
    top_l1 = hist["industry_l1"]["top_current_month"][0]
    for key in (
        "current_month_return_pct",
        "previous_month_return_pct",
        "last_year_same_month_return_pct",
        "last_year_full_return_pct",
    ):
        assert key in top_l1

    linkage = summary["board_linkage"]
    assert linkage["counts"]["l1_boards"] == 2  # fake 只有 2 个一级板块
    assert isinstance(linkage["l1_pairs_top"], list)
    assert isinstance(linkage["l1_l2_pairs_top"], list)

    timeline = summary["minute60"]["timeline"]
    assert len(timeline["periods"]) == 4
    assert timeline["focus_pool"]["expected"] == 75
    assert "partial" in timeline["focus_pool"]
    assert "不代表全市场" in timeline["basis"]


def test_market_daily_series_from_cached_summaries(capsys, tmp_path):
    """多日广度/等权/成交额序列从 30 日缓存导出：零新增请求、不缺日插值。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    series = _summary(out_dir)["market_daily_series"]
    assert series["excludes_bse"] is True
    assert series["amount_unit"] == "万元"
    assert series["missing_dates"] == []
    assert len(series["window"]) == 31
    assert series["window"][-1] == TRADE_DATE
    rows = series["rows"]
    assert [row["trade_date"] for row in rows] == series["window"]
    assert rows[0]["amount_chg_pct"] is None
    last, prev = rows[-1], rows[-2]
    expected = round(
        (last["amount_total"] / prev["amount_total"] - 1) * 100, 4
    )
    assert last["amount_chg_pct"] == pytest.approx(expected, abs=1e-4)
    assert sum(
        last[key] for key in ("up", "down", "flat", "no_change")
    ) == last["total_rows"]
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "多日广度与成交额（主口径）" in render


def test_market_daily_series_missing_day_not_interpolated(
    monkeypatch, capsys, tmp_path
):
    """某交易日汇总缺失：不插值、不前向填充，相邻环比置 null。"""
    monkeypatch.setenv("FAKE_MCP_MARKET_SUMMARY_ZERO_DAYS", "20261216")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    rows = {
        row["trade_date"]: row
        for row in _summary(out_dir)["market_daily_series"]["rows"]
    }
    zero = rows["20261216"]
    assert zero["equal_weight_return_pct"] is None
    assert zero["amount_total"] == 0.0
    assert zero["amount_chg_pct"] is None
    assert rows[TRADE_DATE]["amount_chg_pct"] is None


def test_clv_formula_high_equals_low_and_runner_wiring(capsys, tmp_path):
    """CLV=(close−low)/(high−low)；high==low → null 标「一字」，不写 0/1。"""
    assert review_runner._clv_values(10.0, 12.0, 8.0) == (0.5, None)
    assert review_runner._clv_values(10.0, 10.0, 10.0) == (None, "一字")
    assert review_runner._clv_values(None, 10.0, 8.0) == (None, None)
    assert review_runner._clv_values(1.0, 8.0, 10.0) == (None, None)
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    assert all(item["clv"] == pytest.approx(0.5) for item in summary["indices"])
    assert all(
        row["clv"] == pytest.approx(0.5) for row in summary["boards"]["rows"]
    )
    top = next(row for row in summary["top75"] if row["stock_code"] == "600500")
    assert top["clv"] == pytest.approx(0.5)
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "| CLV |" in render
    assert "CLV ≤ 0.1 不作买点、不进选股排序" in render


def test_board_crash_probe_user_decision_thresholds(
    monkeypatch, capsys, tmp_path
):
    """放量贴地暴跌探针：仅 industry_l2、用户决策阈值明确标注未验证。"""
    monkeypatch.setenv("FAKE_MCP_BOARD_CRASH_DAY", TRADE_DATE)
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    probe = summary["board_crash_probe"]
    assert "用户决策" in probe["threshold_basis"]
    assert "未验证" in probe["threshold_basis"]
    assert probe["thresholds"] == {
        "change_percent_max": -5.0,
        "amount_lookback_days": 10,
        "amount_ratio_min": 1.5,
        "clv_max": 0.1,
    }
    assert "industry_l2" in probe["scope"]
    assert "sw_amount_weighted" in probe["scope"]
    hits = probe["triggered"]
    assert len(hits) == 1
    hit = hits[0]
    assert hit["board_code"] == "480100"
    assert hit["change_percent"] == pytest.approx(-6.0)
    assert hit["prev10_avg_amount"] == pytest.approx(502000.0)
    assert hit["amount_ratio"] == pytest.approx(2000000.0 / 502000.0, abs=1e-3)
    assert hit["clv"] == pytest.approx(0.05)
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "板块放量贴地暴跌探针（申万官方 industry_l2）" in render
    assert "用户决策" in render
    assert "银行Ⅱ" in render


def test_board_crash_probe_one_word_excluded_only(
    monkeypatch, capsys, tmp_path
):
    """high==low 一字不触发探针，仅旁注；CLV 列标「一字」。"""
    monkeypatch.setenv("FAKE_MCP_BOARD_ONE_WORD_DAY", TRADE_DATE)
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    row = next(
        item for item in summary["boards"]["rows"]
        if item["board_code"] == "480100"
    )
    assert row["clv"] is None and row["clv_label"] == "一字"
    probe = summary["board_crash_probe"]
    assert probe["triggered"] == []
    assert len(probe["excluded_one_word"]) == 1
    excluded = probe["excluded_one_word"][0]
    assert excluded["board_code"] == "480100"
    assert excluded["clv_label"] == "一字"
    assert "high==low" in excluded["note"]
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "| 一字 |" in render
    assert "一字排除（high==low" in render


def test_zt_pool_st_reads_raw_is_st_and_no_name_prefix_filter(
    capsys, tmp_path
):
    """连板/晋级率与 ST 一律读 zt_pool 原值；ST 只读 zt_pool.is_st。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    overview = summary["zt_pool"]["overview"]
    assert overview["is_st_counts"] == {
        "zt": {"st": 1, "non_st": 2, "unknown": 0},
        "dt": {"st": 0, "non_st": 1, "unknown": 0},
        "zb": {"st": 0, "non_st": 1, "unknown": 1},
    }
    basis = overview["st_basis"]
    assert "zt_pool.is_st" in basis
    assert "stock_daily_qfq.is_st" in basis
    assert "不新增名称前缀过滤" in basis
    today_zt = {row["stock_code"]: row for row in summary["zt_pool"]["today"]["zt"]}
    assert today_zt["600003"]["is_st"] == 1
    assert today_zt["600001"]["is_st"] == 0
    # 连板仍为 zt_pool.consecutive_boards 原值，不自算改写
    assert today_zt["600003"]["consecutive_boards"] == 5
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "zt_pool.is_st" in render
    assert "不新增名称前缀过滤" in render


# ---------------------------------------------------------------- #439 周线标签与财报消费

WEEKLY_BIAS_WARN_CODE = "600511"
WEEKLY_BIAS_NO_CHASE_CODE = "600512"
WEEKLY_BIAS_HIGH_CODE = "600513"
WEEKLY_MISSING_WEEK_CODE = "600514"
WEEKLY_EMPTY_CODE = "600515"
WEEKLY_ERROR_CODE = "600516"
WEEKLY_BEAR_CODE = "600518"
FIN_MARGIN_CODE = "600520"
FIN_MISSING_RD_CODE = "600521"
FIN_MISSING_QUARTER_CODE = "600522"
FIN_EMPTY_CODE = "600523"
FIN_ERROR_CODE = "600524"


def test_weekly_labels_formula_canonical_weeks_and_timing_declaration(
    capsys, tmp_path
):
    """ADR 0035 §5：四项标签公式、规范周末日、排除/缺周不插值、禁择时声明。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["weekly_labels"]
    assert block["status"] == "ok"
    assert "只作结构成色与风控阈值" in block["declaration"]
    assert "不作下周涨跌择时器" in block["declaration"]
    basis = block["basis"]
    assert "dist20 = close / MA20周 − 1" in basis
    assert "bias10 = close / MA10周 − 1" in basis
    assert "ret4" in basis and "w_bull" in basis
    assert "不使用「高于 10 周线 +40%」旧口径" in basis
    assert block["thresholds"] == {
        "bias10_warn_pct": 15.0,
        "bias10_no_chase_pct": 20.0,
        "bias10_high_risk_pct": 30.0,
    }
    # 规范周末日：ISO 周分组、行数 ≥1000 的最后一个交易日（服务端过滤结果）
    assert block["min_canonical_rows"] == 1000
    assert block["canonical_weeks"]["last_trade_date"] == "20261211"
    assert block["canonical_weeks"]["last_iso_year"] == 2026
    assert block["canonical_weeks"]["last_iso_week"] == 50
    assert block["canonical_weeks"]["count"] == 59
    assert block["excluded_weeks"] == [
        {
            "iso_year": 2026,
            "iso_week": 11,
            "last_trade_date": "20260313",
            "week_rows": 999,
            "reason": "week_rows_below_min",
        }
    ]
    assert any(
        "20260313" in gap and "非规范周" in gap and "不插值" in gap
        for gap in summary["data_gaps"]
    )
    rows = {row["stock_code"]: row for row in block["rows"]}
    assert len(rows) == 75
    # 默认线性序列 close=10+j（59 个规范周，异常 999 行在非规范周被忽略）
    normal = rows["600500"]
    assert normal["status"] == "ok"
    assert normal["week_trade_date"] == "20261211"
    assert (normal["iso_year"], normal["iso_week"]) == (2026, 50)
    assert normal["close"] == pytest.approx(68.0)
    assert normal["ma20"] == pytest.approx(58.5)
    assert normal["dist20"] == pytest.approx(68.0 / 58.5 - 1, abs=1e-6)
    assert normal["dist20_pct"] == pytest.approx((68.0 / 58.5 - 1) * 100, abs=1e-3)
    assert normal["ma10"] == pytest.approx(63.5)
    assert normal["bias10"] == pytest.approx(68.0 / 63.5 - 1, abs=1e-6)
    assert normal["bias10_pct"] == pytest.approx((68.0 / 63.5 - 1) * 100, abs=1e-3)
    assert normal["bias10_level"] == "正常"
    assert normal["ma10_4w_ago"] == pytest.approx(59.5)
    assert normal["ret4"] == pytest.approx(0.0625)
    assert normal["ret4_pct"] == pytest.approx(6.25)
    assert normal["ret4_history_samples"] == 55
    assert normal["ret4_pct_rank"] == pytest.approx(100 / 55, abs=1e-3)
    assert normal["w_bull"] is True
    assert normal["missing_weeks"] == []
    # 只作结构成色/风控：报告强制声明且在 render.md 中可见
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "只作结构成色与风控阈值，不作下周涨跌择时器" in render
    assert "不使用「高于 10 周线 +40%」旧口径" in render


def test_weekly_labels_bias10_risk_thresholds_and_w_bull(capsys, tmp_path):
    """bias10 仅作乖离风控阈值（>15/>20/>30）；w_bull 需 close>MA10 且 MA10 上行。"""
    assert review_runner._bias10_level(None) is None
    assert review_runner._bias10_level(15.0) == "正常"
    assert review_runner._bias10_level(15.0001) == "警戒（>15%）"
    assert review_runner._bias10_level(20.0) == "警戒（>15%）"
    assert review_runner._bias10_level(20.0001) == "禁追买（>20%）"
    assert review_runner._bias10_level(30.0) == "禁追买（>20%）"
    assert review_runner._bias10_level(30.0001) == "高危（>30%）"

    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    rows = {
        row["stock_code"]: row
        for row in _summary(out_dir)["weekly_labels"]["rows"]
    }
    warn = rows[WEEKLY_BIAS_WARN_CODE]
    assert warn["bias10_level"] == "警戒（>15%）"
    assert warn["bias10_pct"] == pytest.approx(18.549, abs=0.01)
    no_chase = rows[WEEKLY_BIAS_NO_CHASE_CODE]
    assert no_chase["bias10_level"] == "禁追买（>20%）"
    assert no_chase["bias10_pct"] == pytest.approx(28.177, abs=0.01)
    high = rows[WEEKLY_BIAS_HIGH_CODE]
    assert high["bias10_level"] == "高危（>30%）"
    assert high["bias10_pct"] == pytest.approx(37.990, abs=0.01)
    # 上行序列 MA10(t) > MA10(t-4) 且 close > MA10 → w_bull=True
    assert warn["w_bull"] is True and high["w_bull"] is True
    bear = rows[WEEKLY_BEAR_CODE]
    assert bear["close"] == pytest.approx(10.0)
    assert bear["ma10"] == pytest.approx(14.5)
    assert bear["ma10_4w_ago"] == pytest.approx(18.5)
    assert bear["bias10"] == pytest.approx(10.0 / 14.5 - 1, abs=1e-6)
    assert bear["bias10_level"] == "正常"  # 负乖离不进入追买/高危档（只作上行风控阈值）
    assert bear["w_bull"] is False


def test_weekly_labels_missing_week_empty_and_error_degrade_no_interpolation(
    capsys, tmp_path
):
    """缺周不插值（MA 窗口留 null、缺口披露）；空结果/失败不阻断核心复盘。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    rows = {
        row["stock_code"]: row
        for row in summary["weekly_labels"]["rows"]
    }
    missing = rows[WEEKLY_MISSING_WEEK_CODE]
    assert missing["status"] == "ok"
    assert missing["missing_weeks"] == ["20260807"]
    # 缺周落在 MA20 窗口内 → dist20/MA20 留 null，不插值、不用相邻周补造
    assert missing["dist20"] is None and missing["ma20"] is None
    # MA10 / MA10(t-4) / ret4 不受该缺周影响，仍按规范周序列计算
    assert missing["bias10"] == pytest.approx(68.0 / 63.5 - 1, abs=1e-6)
    assert missing["w_bull"] is True
    assert missing["ret4"] == pytest.approx(0.0625)
    assert missing["ret4_history_samples"] == 53
    assert missing["ret4_pct_rank"] == pytest.approx(100 / 53, abs=1e-3)
    assert any(
        WEEKLY_MISSING_WEEK_CODE in gap and "20260807" in gap and "不插值" in gap
        for gap in summary["data_gaps"]
    )
    empty = rows[WEEKLY_EMPTY_CODE]
    assert empty["status"] == "no_data"
    assert empty["dist20"] is None and empty["bias10"] is None
    assert empty["ret4"] is None and empty["w_bull"] is None
    assert any(
        WEEKLY_EMPTY_CODE in gap and "空结果" in gap and "不插值" in gap
        for gap in summary["data_gaps"]
    )
    failed = rows[WEEKLY_ERROR_CODE]
    assert failed["status"] == "error"
    assert failed["dist20"] is None and failed["w_bull"] is None
    assert any(
        failure["tool"] == "query_weekly_qfq"
        and failure["params"].get("stock_code") == WEEKLY_ERROR_CODE
        for failure in summary["failures"]
    )
    assert any(WEEKLY_ERROR_CODE in gap for gap in summary["data_gaps"])
    # 不阻断核心复盘
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    assert summary["readiness"]["stock_daily"]["verdict"] == "就绪"


def test_weekly_labels_breadth_unavailable_degrades_without_blocking(
    monkeypatch, capsys, tmp_path
):
    monkeypatch.setenv("FAKE_MCP_WEEKLY_BREADTH_ERROR", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["weekly_labels"]
    assert block["status"] == "degraded"
    assert block["declaration"]
    assert len(block["rows"]) == 75
    assert all(
        row["status"] == "weekly_basis_unavailable"
        and row["dist20"] is None
        and row["bias10"] is None
        for row in block["rows"]
    )
    assert any(
        "规范周末日" in gap and "不阻断" in gap
        for gap in summary["data_gaps"]
    )
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []


def test_financials_constraints_pit_bank_missing_and_no_prediction_role(
    capsys, tmp_path
):
    """ADR 0035 §8 五约束：Q1–Q3 单季/FY 去重、保守 PIT 声明、银行不补零只算非银、
    万元、只作排雷+一致预期兑现门槛（不作增速排名预测因子）。"""
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["financials"]
    assert block["status"] == "ok"
    assert block["amount_unit"] == "万元"
    role = block["role"]
    assert "排雷" in role and "一致预期兑现门槛" in role
    assert "Q4 环比门槛" in role and "低 PE 陷阱" in role
    assert "不作增速排名预测因子" in role
    assert "不作选股排序因子" in role
    assert "不宣称预测力" in role
    basis = block["basis"]
    assert "Q1–Q3" in basis["quarterly"]
    assert "年累计" in basis["quarterly"] and "差分" in basis["quarterly"]
    assert "FY 去重" in basis["annual"] or "去重" in basis["annual"]
    assert "万元" in basis["amount_unit"] and "basic_eps" in basis["amount_unit"]
    assert "只算非银" in basis["bank_policy"]
    assert "不补零" in basis["bank_policy"]
    assert "不伪造" in basis["missing_policy"]
    assert "Q1–Q3" in block["series_basis"]["quarterly"]
    pit = block["pit_basis"]
    assert pit["applied"] is True
    assert pit["as_of_date"] == TRADE_DATE
    assert pit["report_date_ms_trusted"] is False
    assert pit["report_date_ms_used"] is False
    assert "report_date_ms" in pit["declaration"]
    assert "不可信" in pit["declaration"]
    assert "法定披露截止日" in pit["rule"]
    rows = {row["stock_code"]: row for row in block["rows"]}
    assert len(rows) == 75
    # 银行：operating_costs/研发 NULL，不补零、不计算毛利率/研发强度
    bank = rows["600500"]
    assert bank["status"] == "ok"
    assert bank["amount_unit"] == "万元"
    assert bank["bank_excluded"] is True
    assert bank["gross_margin_pct"] is None
    assert bank["rd_intensity_pct"] is None
    assert bank["quarterly"]["operating_costs"] is None
    assert bank["quarterly"]["research_and_development_expenses"] is None
    assert "银行" in bank["margin_note"] and "不补零" in bank["margin_note"]
    assert bank["risk_flags"] == []
    # annual FY 去重（20251231 同值并存只留 annual）与 quarterly 取 Q1–Q3 单季
    assert bank["deduped_report_periods"] == ["20251231"]
    assert bank["annual"]["report_period"] == "20251231"
    assert bank["annual"]["basis"] == "annual_fy"
    assert bank["annual"]["operating_income"] == 120000.0  # 已是万元，不再换算
    assert bank["annual"]["basic_eps"] == 1.8  # 元/股不套万元
    assert bank["quarterly"]["report_period"] == "20260930"
    assert bank["quarterly"]["fiscal_quarter"] == "Q3"
    assert bank["quarterly"]["basis"] == "single_quarter_diff"
    # 非银：毛利率与研发强度只在非银计算
    nonbank = rows[FIN_MARGIN_CODE]
    assert nonbank["bank_excluded"] is False
    assert nonbank["gross_margin_pct"] == pytest.approx(40.0)
    assert nonbank["rd_intensity_pct"] == pytest.approx(8.0)
    assert nonbank["margin_basis_period"] == "20260930"
    # 非银研发 NULL：毛利率照算，研发强度留 null（不补零）并披露
    miss_rd = rows[FIN_MISSING_RD_CODE]
    assert miss_rd["bank_excluded"] is False
    assert miss_rd["gross_margin_pct"] == pytest.approx(25.0)
    assert miss_rd["rd_intensity_pct"] is None
    assert any("研发费用缺失" in flag for flag in miss_rd["risk_flags"])
    assert any(
        FIN_MISSING_RD_CODE in gap and "不补零" in gap
        for gap in summary["data_gaps"]
    )
    # 缺季：单季差分基期缺失 → 字段 null 不伪造；缺口来自服务端并再披露
    miss_q = rows[FIN_MISSING_QUARTER_CODE]
    assert miss_q["quarterly"]["report_period"] == "20260930"
    assert miss_q["quarterly"]["basis"] == "missing_prior_cumulative"
    assert miss_q["quarterly"]["operating_income"] is None
    assert miss_q["quarterly"]["net_profit"] is None
    assert miss_q["quarterly"]["basic_eps"] is None
    assert miss_q["gross_margin_pct"] is None
    assert any(
        gap["kind"] == "missing_prior_cumulative"
        for gap in miss_q["data_gaps"]
    )
    assert any(
        "单季差分基期缺失" in flag for flag in miss_q["risk_flags"]
    )
    assert any(
        FIN_MISSING_QUARTER_CODE in gap and "missing_prior_cumulative" in gap
        for gap in summary["data_gaps"]
    )
    # 缺行：空字段 + 缺口披露，不伪造
    empty = rows[FIN_EMPTY_CODE]
    assert empty["status"] == "no_data"
    assert empty["annual"] is None and empty["quarterly"] is None
    assert any(gap["kind"] == "no_rows" for gap in empty["data_gaps"])
    assert any("缺年度" in flag or "缺单季" in flag for flag in empty["risk_flags"])
    assert any(FIN_EMPTY_CODE in gap for gap in summary["data_gaps"])
    # 查询失败：只记 failures/data_gaps，不阻断其余复盘
    failed = rows[FIN_ERROR_CODE]
    assert failed["status"] == "error"
    assert failed["annual"] is None and failed["quarterly"] is None
    assert failed["gross_margin_pct"] is None
    assert any(
        failure["tool"] == "query_financials"
        and failure["params"].get("stock_code") == FIN_ERROR_CODE
        for failure in summary["failures"]
    )
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    # render.md 强制披露
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "排雷" in render and "一致预期兑现门槛" in render
    assert "不作增速排名预测因子" in render
    assert "report_date_ms" in render and "法定披露截止日" in render
    assert "只算非银" in render
    assert "银行不适用" in render or "银行" in render and "不补零" in render


def test_weekly_financials_midday_skipped(capsys, tmp_path):
    rc, _, out_dir = _run(capsys, tmp_path, "--mode", "midday")
    assert rc == 0
    summary = _summary(out_dir)
    assert summary["weekly_labels"]["status"] == "skipped"
    assert summary["weekly_labels"]["rows"] == []
    assert summary["financials"]["status"] == "skipped"
    assert summary["financials"]["rows"] == []


# ---------------------------------------------------------------- 海外收盘锚点（#441，ADR 0038）


def _overseas_section(render: str) -> str:
    marker = "## 附：海外收盘锚点"
    assert marker in render
    return render.split(marker, 1)[1].split("\n## ", 1)[0]


def test_overseas_anchors_normal_latest_close_four_anchors(
    monkeypatch, capsys, tmp_path
):
    """正常最近已收盘：只请求/展示 4 锚点，附时点/是否昨夜新收盘/滞后说明。"""
    monkeypatch.setenv("FAKE_MCP_CALL_LOG", str(tmp_path / "calls.jsonl"))
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["overseas_anchors"]
    assert block["status"] == "ok"
    assert block["non_core"] is True
    assert block["overnight_scoring"] is False
    assert "非核心" in block["role"] and "海外先行变量" in block["role"]
    assert "不进 A 股个股/板块隔夜荐股预测打分" in block["role"]
    declaration = block["declaration"]
    assert "不进 A 股个股/板块隔夜荐股预测打分或排序" in declaration
    assert "不阻断收盘复盘就绪" in declaration
    assert "19 只" in declaration and "不进正文默认表" in declaration
    assert block["body_anchor_codes"] == ["SOX", "IXIC", "NVDA", "HXC"]
    assert block["non_anchor_policy"] == (
        "其余 19 只只落库/MCP 可查，不进正文默认表"
    )
    assert block["latest_trade_date"] == "20261217"
    assert block["is_latest_expected"] is True
    assert "是" in block["is_latest_expected_label"]
    assert "最近已收盘" in block["is_latest_expected_label"]
    assert "16:00" in block["lag_note"] and "20261217" in block["lag_note"]
    basis = block["date_basis"]
    assert basis["holiday_calendar_integrated"] is False
    assert basis["early_close_calendar_integrated"] is False
    assert basis["calendar_verified"] is False
    assert "未完整接入" in block["calendar_disclosure"]
    assert "待验证" in block["calendar_disclosure"]
    assert "昨夜新收盘" in block["calendar_disclosure"]
    rows = block["rows"]
    assert [row["instrument_code"] for row in rows] == [
        "SOX", "IXIC", "NVDA", "HXC",
    ]
    by_code = {row["instrument_code"]: row for row in rows}
    sox = by_code["SOX"]
    assert sox["status"] == "ok"
    assert sox["asset_type"] == "index"
    assert sox["trade_date"] == "20261217"
    assert sox["close"] == pytest.approx(5100.25)
    assert sox["change_percent"] == pytest.approx(1.25)
    assert sox["pre_close"] == pytest.approx(5037.28)
    assert sox["volume"] is None and sox["amount"] is None
    assert sox["quote_time"] == "2026-12-17T21:00:00+00:00"
    assert sox["source"] == "sina"
    nvda = by_code["NVDA"]
    assert nvda["asset_type"] == "stock"
    assert nvda["close"] == pytest.approx(185.4321)
    assert nvda["change_percent"] == pytest.approx(2.15)
    assert nvda["volume"] == 123456789
    assert nvda["amount"] == pytest.approx(2345678.9012)
    assert block["missing_codes"] == []
    assert block["data_gaps"] == []
    assert not any("海外收盘锚点" in gap for gap in summary["data_gaps"])
    # 单次只读 MCP，请求 codes 仅 4 锚点（其余 19 只不请求、不落正文）
    calls = [
        event for event in _call_log(tmp_path)
        if event["event"] == "tools/call"
        and event["tool"] == "query_overseas_daily"
    ]
    assert len(calls) == 1
    assert calls[0]["arguments"]["codes"] == ["SOX", "IXIC", "NVDA", "HXC"]
    assert calls[0]["arguments"]["limit"] == (
        review_runner.OVERSEAS_ANCHOR_LIMIT
    )
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _overseas_section(render)
    for code in ("SOX", "IXIC", "NVDA", "HXC"):
        assert code in section
    assert "20261217" in section
    assert "5100.25" in section and "185.4321" in section
    assert "2026-12-17T21:00:00+00:00" in section
    assert "最近已收盘美股交易日" in section
    assert "是否昨夜新收盘" in section
    assert "不阻断收盘复盘就绪" in section
    for code in (
        "SPX", "IWM", "TSM", "AAPL", "TSLA", "PLTR", "AVGO", "MSFT",
    ):
        assert code not in section
    # 非核心：不进入 A 股个股/板块隔夜荐股预测打分或排序字段
    assert not any(
        "overseas" in key.lower() for key in summary["top75"][0]
    )
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []


def test_overseas_anchors_stale_old_data_not_called_overnight(
    monkeypatch, capsys, tmp_path
):
    """旧数据/滞后：is_latest_expected=false，披露非昨夜新收盘，不伪造、不阻断。"""
    monkeypatch.setenv("FAKE_MCP_OVERSEAS_STALE", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["overseas_anchors"]
    assert block["status"] == "ok"
    assert block["latest_trade_date"] == "20261215"
    assert block["is_latest_expected"] is False
    assert "否" in block["is_latest_expected_label"]
    assert "非昨夜新收盘" in block["is_latest_expected_label"]
    assert "不是最新" in block["lag_note"] and "滞后" in block["lag_note"]
    assert all(row["trade_date"] == "20261215" for row in block["rows"])
    gaps = [
        gap for gap in summary["data_gaps"] if "海外收盘锚点" in gap
    ]
    assert gaps
    assert any(
        "is_latest_expected=false" in gap
        and ("滞后" in gap or "非最新" in gap)
        and "不阻断" in gap
        for gap in gaps
    )
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _overseas_section(render)
    assert "20261215" in section
    assert "否" in section and "非昨夜新收盘" in section
    assert "不是最新" in section
    assert "不视为已确认的昨夜新收盘" in section
    # 不阻断核心复盘就绪
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    assert summary["readiness"]["stock_daily"]["verdict"] == "就绪"
    assert summary["readiness"]["index_daily"]["verdict"] == "就绪"


def test_overseas_anchors_holiday_unconfirmed_disclosure(
    monkeypatch, capsys, tmp_path
):
    """休市可能（官方日历未接入）：null 三态保守披露，不说成昨夜新收盘。"""
    monkeypatch.setenv("FAKE_MCP_OVERSEAS_HOLIDAY", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["overseas_anchors"]
    assert block["latest_trade_date"] == "20261216"
    assert block["is_latest_expected"] is None
    assert "待确认" in block["is_latest_expected_label"]
    assert "节假日" in block["lag_note"]
    assert "待确认" in block["lag_note"] and "不将" in block["lag_note"]
    gaps = [
        gap for gap in summary["data_gaps"] if "海外收盘锚点" in gap
    ]
    assert any(
        "is_latest_expected=null" in gap
        and "待确认" in gap
        and "不视为已确认的昨夜新收盘" in gap
        for gap in gaps
    )
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _overseas_section(render)
    assert "20261216" in section
    assert "待确认" in section
    assert "null/旧行不视为已确认的昨夜新收盘" in section
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []


def test_overseas_anchors_early_close_quote_time_disclosure(
    monkeypatch, capsys, tmp_path
):
    """提前收盘：照实展示行内 quote_time（13:00 ET=18:00Z），不硬编码 16:00。"""
    monkeypatch.setenv("FAKE_MCP_OVERSEAS_EARLY_CLOSE", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["overseas_anchors"]
    assert block["latest_trade_date"] == "20261224"
    assert block["is_latest_expected"] is None
    assert "提前收盘" in block["lag_note"]
    assert "quote_time" in block["lag_note"]
    assert "13:00" in block["lag_note"]
    assert all(
        row["quote_time"] == "2026-12-24T18:00:00+00:00"
        for row in block["rows"]
    )
    gaps = [
        gap for gap in summary["data_gaps"] if "海外收盘锚点" in gap
    ]
    assert any("待确认" in gap and "不视为已确认的昨夜新收盘" in gap for gap in gaps)
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _overseas_section(render)
    assert "20261224" in section
    assert "2026-12-24T18:00:00+00:00" in section
    assert "提前收盘" in section and "不硬编码 16:00" in section
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []


def test_overseas_anchors_missing_anchor_degrades_without_blocking(
    monkeypatch, capsys, tmp_path
):
    """单锚点缺失：行留空不伪造、data_gaps 披露，不阻断核心复盘。"""
    monkeypatch.setenv("FAKE_MCP_OVERSEAS_MISSING_ANCHOR", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["overseas_anchors"]
    assert block["status"] == "degraded"
    assert block["missing_codes"] == ["HXC"]
    rows = {
        row["instrument_code"]: row for row in block["rows"]
    }
    assert [row["instrument_code"] for row in block["rows"]] == [
        "SOX", "IXIC", "NVDA", "HXC",
    ]
    missing = rows["HXC"]
    assert missing["status"] == "missing"
    assert missing["trade_date"] is None
    assert missing["close"] is None and missing["change_percent"] is None
    assert any(
        "HXC" in gap and "缺失" in gap and "不阻断" in gap
        for gap in summary["data_gaps"]
    )
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _overseas_section(render)
    hxc_line = next(
        line for line in section.splitlines() if line.startswith("| HXC |")
    )
    assert "缺失" in hxc_line and "—" in hxc_line
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    assert summary["readiness"]["index_daily"]["verdict"] == "就绪"
    assert summary["readiness"]["stock_daily"]["verdict"] == "就绪"


def test_overseas_anchors_empty_result_degrades_without_blocking(
    monkeypatch, capsys, tmp_path
):
    """空结果：4 锚点留空、时点/滞后原样披露，不补采、不阻断。"""
    monkeypatch.setenv("FAKE_MCP_OVERSEAS_EMPTY", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["overseas_anchors"]
    assert block["status"] == "degraded"
    assert block["latest_trade_date"] is None
    assert block["is_latest_expected"] is None
    assert "无 overseas_daily 行" in block["lag_note"]
    assert "不把任何旧行当昨夜新收盘" in block["lag_note"]
    assert [row["instrument_code"] for row in block["rows"]] == [
        "SOX", "IXIC", "NVDA", "HXC",
    ]
    assert all(row["status"] == "missing" for row in block["rows"])
    assert block["missing_codes"] == ["SOX", "IXIC", "NVDA", "HXC"]
    gaps = [
        gap for gap in summary["data_gaps"] if "海外收盘锚点" in gap
    ]
    assert any(
        "空结果" in gap and "不阻断" in gap and "不猜测" in gap
        for gap in gaps
    )
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _overseas_section(render)
    assert section.count("缺失") >= 4
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    assert summary["readiness"]["stock_daily"]["verdict"] == "就绪"


def test_overseas_anchors_mcp_error_only_in_data_gaps_not_failures(
    monkeypatch, capsys, tmp_path
):
    """MCP 错误：只进 data_gaps/披露段、不进 failures、不阻断其余步骤。"""
    monkeypatch.setenv("FAKE_MCP_OVERSEAS_ERROR", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["overseas_anchors"]
    assert block["status"] == "degraded"
    assert "海外收盘查询失败" in block["error"]
    assert block["latest_trade_date"] is None
    assert block["is_latest_expected"] is None
    assert "不伪造" in block["lag_note"] or "不视作" in block["lag_note"]
    assert all(row["status"] == "missing" for row in block["rows"])
    gaps = [
        gap for gap in summary["data_gaps"] if "海外收盘锚点" in gap
    ]
    assert any(
        "query_overseas_daily" in gap
        and "不可用" in gap
        and "不阻断" in gap
        for gap in gaps
    )
    assert not any(
        failure["tool"] == "query_overseas_daily"
        for failure in summary["failures"]
    )
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _overseas_section(render)
    assert "降级" in section
    assert "缺失" in section
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    assert summary["weekly_labels"]["status"] == "ok"
    assert summary["financials"]["status"] == "ok"
    assert summary["readiness"]["index_daily"]["verdict"] == "就绪"


def test_overseas_anchors_non_anchor_19_filtered_out_of_body(
    monkeypatch, capsys, tmp_path
):
    """其余 19 只（即使响应多返回）不进正文默认表；请求只报 4 锚点。"""
    monkeypatch.setenv("FAKE_MCP_CALL_LOG", str(tmp_path / "calls.jsonl"))
    monkeypatch.setenv("FAKE_MCP_OVERSEAS_EXTRA_NON_ANCHOR", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["overseas_anchors"]
    assert [row["instrument_code"] for row in block["rows"]] == [
        "SOX", "IXIC", "NVDA", "HXC",
    ]
    assert block["non_anchor_policy"] == (
        "其余 19 只只落库/MCP 可查，不进正文默认表"
    )
    calls = [
        event for event in _call_log(tmp_path)
        if event["event"] == "tools/call"
        and event["tool"] == "query_overseas_daily"
    ]
    assert calls[0]["arguments"]["codes"] == ["SOX", "IXIC", "NVDA", "HXC"]
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _overseas_section(render)
    for code in ("SPX", "TSM"):
        assert f"| {code} |" not in section
        assert code not in section


def test_overseas_anchors_daily_k_null_fields_not_backfilled(
    monkeypatch, capsys, tmp_path
):
    """daily_k 行 pre_close/change_percent/quote_time 恒 NULL，不硬算、不补造。"""
    monkeypatch.setenv("FAKE_MCP_OVERSEAS_DAILY_K", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    rows = {
        row["instrument_code"]: row
        for row in summary["overseas_anchors"]["rows"]
    }
    nvda = rows["NVDA"]
    assert nvda["fetch_method"] == "daily_k"
    assert nvda["close"] == pytest.approx(185.4321)
    assert nvda["pre_close"] is None
    assert nvda["change_percent"] is None
    assert nvda["quote_time"] is None
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _overseas_section(render)
    nvda_line = next(
        line for line in section.splitlines()
        if line.startswith("| NVDA |")
    )
    assert "日K回补" in nvda_line
    assert "2026-12-17T21:00:00+00:00" not in nvda_line
    assert "—" in nvda_line


def test_overseas_anchors_midday_skipped_no_query(
    monkeypatch, capsys, tmp_path
):
    """midday 午市跳过海外锚点消费：零 query_overseas_daily 请求、无缺口。"""
    monkeypatch.setenv("FAKE_MCP_CALL_LOG", str(tmp_path / "calls.jsonl"))
    rc, _, out_dir = _run(capsys, tmp_path, "--mode", "midday")
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["overseas_anchors"]
    assert block["status"] == "skipped"
    assert "midday" in block["reason"]
    assert block["rows"] == []
    assert block["latest_trade_date"] is None
    assert block["is_latest_expected"] is None
    assert block["body_anchor_codes"] == ["SOX", "IXIC", "NVDA", "HXC"]
    calls = [
        event for event in _call_log(tmp_path)
        if event["event"] == "tools/call"
    ]
    assert not any(
        event["tool"] == "query_overseas_daily" for event in calls
    )
    by_step = {step["step"]: step for step in summary["steps"]}
    assert by_step["overseas_anchors"]["requests"] == 0
    assert not any(
        "海外收盘锚点" in gap for gap in summary["data_gaps"]
    )
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _overseas_section(render)
    assert "midday" in section and "跳过" in section
    assert summary["status"] == "ok"


# ---------------------------------------------------------------- 妙想增强槽位（#444，ADR 0037）


def _mx_section(render: str, marker: str) -> str:
    assert marker in render
    return render.split(marker, 1)[1].split("\n## ", 1)[0]


def test_mx_consensus_normal_disclosure_and_non_core_boundary(
    monkeypatch, capsys, tmp_path
):
    """正常：只读 MCP 取一致预期 + 台账 detail 披露；非核心、非预测因子、不进排序。"""
    monkeypatch.setenv("FAKE_MCP_CALL_LOG", str(tmp_path / "calls.jsonl"))
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["mx_consensus"]
    assert block["status"] == "ok"
    assert block["non_core"] is True
    assert block["overnight_scoring"] is False
    assert block["predictive_factor"] is False
    assert block["independent_buy_point"] is False
    assert "非核心" in block["role"] and "非预测因子" in block["role"]
    assert "排雷" in block["role"] and "一致预期兑现门槛" in block["role"]
    assert "不作独立买点" in block["role"]
    assert "不进隔夜预测打分或选股排序" in block["role"]
    assert "Q4 环比门槛" in block["declaration"]
    assert "低 PE 陷阱" in block["declaration"]
    assert "不阻断收盘复盘核心就绪" in block["declaration"]
    assert "非 PIT" in block["declaration"] and "不回填" in block["declaration"]
    # 来源：只读 MCP + 台账 detail，零外部/直查 SQL
    assert "query_consensus_forecast" in block["source"]
    assert "不得" not in block["source"]
    assert "不直查 SQL" in block["source"]
    # 台账 detail 披露字段
    assert block["pool_date"] == "20261217"
    assert block["pool_fallback"] is False
    assert block["deferred_codes"] == 0
    assert block["missing_codes"] == []
    assert block["unexpected_entities"] == []
    assert block["partial_error"] is None
    assert block["ttl_days"] == 14
    assert block["sample_stocks"] == 3
    assert block["sample_rows"] == 4
    assert block["as_of_dates"] == ["20261216"]
    assert block["fetched_at_age_days_max"] == 0
    assert block["ttl_expired"] is False
    assert block["ttl_expired_codes"] == []
    ledger = block["ledger"]
    assert ledger["status"] == "ok" and ledger["source"] == "mx-data"
    assert "pool_date=20261217" in ledger["detail"]
    rows = block["rows"]
    assert [row["stock_code"] for row in rows] == [
        "600500", "600500", "600501", "600502",
    ]
    assert rows[0]["stock_name"] == "股票600500"
    assert rows[0]["net_profit_forecast_wan"] == pytest.approx(52000.0)
    assert rows[0]["yoy_pct"] == pytest.approx(12.5)
    assert rows[2]["yoy_pct"] == pytest.approx(-8.2)
    assert rows[3]["yoy_pct"] is None  # 上游 null 保持 null 不补零
    assert rows[0]["fetched_at"] == "2026-12-17T12:10:00+00:00"
    assert rows[0]["fetched_at_age_days"] == 0
    assert rows[0]["ttl_expired"] is False
    assert rows[0]["query_version"] == "mx-consensus-v1"
    # 无缺口、不阻断核心复盘；非核心不进 top75 排序/打分字段
    assert block["data_gaps"] == []
    assert not any("MX 一致预期" in gap for gap in summary["data_gaps"])
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    assert not any(
        any(
            token in key.lower()
            for token in ("mx", "consensus", "forecast")
        )
        for key in summary["top75"][0]
    )
    # 只读 MCP：1 次工具查询 + 1 次台账查询，零外部请求
    calls = [
        event for event in _call_log(tmp_path)
        if event["event"] == "tools/call"
    ]
    consensus_calls = [
        event for event in calls if event["tool"] == "query_consensus_forecast"
    ]
    assert len(consensus_calls) == 1
    assert consensus_calls[0]["arguments"] == {
        "limit": review_runner.MX_CONSENSUS_LIMIT
    }
    ledger_calls = [
        event for event in calls
        if event["tool"] == "query_collection_log"
        and event["arguments"].get("section") == "consensus_forecast"
    ]
    assert len(ledger_calls) == 1
    assert ledger_calls[0]["arguments"]["trade_date"] == TRADE_DATE
    by_step = {step["step"]: step for step in summary["steps"]}
    assert by_step["mx_consensus"]["requests"] == 2
    assert by_step["mx_consensus"]["failures"] == []
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _mx_section(render, "## 附：机构一致预期")
    assert "排雷 + 一致预期兑现门槛" in section
    assert "非预测因子" in section and "非核心" in section
    assert "不作独立买点" in section
    assert "不进隔夜预测打分或选股排序" in section
    assert "20261217" in section and "pool_date" in section
    assert "样本数：3 只 / 4 行" in section
    assert "TTL=14 自然日" in section
    assert "deferred_codes：0" in section
    assert "52000.00" in section and "-8.20" in section
    assert "600500" in section and "股票600500" in section
    for banned in ("作为预测因子", "作为独立买点", "买入信号", "推荐买入"):
        assert banned not in render


def test_mx_flow_normal_disclosure_and_auxiliary_role(
    monkeypatch, capsys, tmp_path
):
    """正常：个股主力资金流只作辅助交叉证据，非核心、非预测因子、不进排序。"""
    monkeypatch.setenv("FAKE_MCP_CALL_LOG", str(tmp_path / "calls.jsonl"))
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["mx_flow"]
    assert block["status"] == "ok"
    assert block["non_core"] is True
    assert block["overnight_scoring"] is False
    assert block["predictive_factor"] is False
    assert block["independent_buy_point"] is False
    assert "非核心" in block["role"] and "非预测因子" in block["role"]
    assert "辅助交叉证据" in block["role"]
    assert "不作独立买点" in block["role"]
    assert "不进隔夜预测打分或选股排序" in block["role"]
    assert "辅助交叉证据" in block["declaration"]
    assert "不阻断收盘复盘核心就绪" in block["declaration"]
    assert "不是板块/概念资金流" in block["declaration"]
    assert "query_stock_fund_flow" in block["source"]
    assert block["pool_date"] == "20261217"
    assert block["pool_size"] == 75
    assert block["trigger_count"] == 2
    assert block["deferred_codes"] is None
    assert "无每日顺延" in block["deferred_note"]
    assert block["ttl_days"] is None
    assert "未定义" in block["ttl_note"]
    assert block["missing_codes"] == []
    assert block["unexpected_entities"] == []
    assert block["partial_error"] is None
    assert block["sample_stocks"] == 2
    assert block["sample_rows"] == 2
    assert block["fetched_at_age_days_max"] == 0
    assert block["fetched_at_stale"] is False
    assert block["fetched_at_stale_codes"] == []
    rows = block["rows"]
    assert [row["stock_code"] for row in rows] == ["600500", "600503"]
    assert rows[0]["stock_name"] == "股票600500"
    assert rows[0]["main_net_inflow_wan"] == pytest.approx(1234.5678)
    assert rows[0]["super_large_net_inflow_wan"] == pytest.approx(500.25)
    assert rows[0]["reason"] == "new_in,vol_surge"
    assert rows[0]["as_of_ts"] == "2026-12-17T07:30:00+00:00"
    assert rows[0]["fetched_at_age_days"] == 0
    assert rows[0]["stale"] is False
    assert rows[1]["main_net_inflow_wan"] == pytest.approx(-800.0)
    assert block["data_gaps"] == []
    assert not any("MX 个股主力资金流" in gap for gap in summary["data_gaps"])
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    assert not any(
        any(token in key.lower() for token in ("mx", "flow"))
        for key in summary["top75"][0]
    )
    calls = [
        event for event in _call_log(tmp_path)
        if event["event"] == "tools/call"
    ]
    flow_calls = [
        event for event in calls if event["tool"] == "query_stock_fund_flow"
    ]
    assert len(flow_calls) == 1
    assert flow_calls[0]["arguments"] == {
        "trade_date": TRADE_DATE,
        "limit": review_runner.MX_FLOW_LIMIT,
    }
    ledger_calls = [
        event for event in calls
        if event["tool"] == "query_collection_log"
        and event["arguments"].get("section") == "stock_fund_flow"
    ]
    assert len(ledger_calls) == 1
    assert ledger_calls[0]["arguments"]["trade_date"] == TRADE_DATE
    by_step = {step["step"]: step for step in summary["steps"]}
    assert by_step["mx_flow"]["requests"] == 2
    assert by_step["mx_flow"]["failures"] == []
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _mx_section(render, "## 附：个股主力资金流")
    assert "辅助交叉证据" in section
    assert "非预测因子" in section and "非核心" in section
    assert "不作独立买点" in section
    assert "不进隔夜预测打分或选股排序" in section
    assert "pool_date" in section and "20261217" in section
    assert "样本数：2 只 / 2 行" in section
    assert "deferred_codes：—" in section
    assert "1234.57" in section and "-800.00" in section
    assert "new_in,vol_surge" in section
    assert "2026-12-17T07:30:00+00:00" in section
    for banned in ("作为预测因子", "作为独立买点", "买入信号", "推荐买入"):
        assert banned not in render


@pytest.mark.parametrize(
    "env_name,expect_ledger_gap,expect_last_gap",
    [
        ("FAKE_MCP_MX_CONSENSUS_EMPTY", "无待采", "空结果"),
        ("FAKE_MCP_MX_CONSENSUS_NO_LEDGER", "未采集", "空结果"),
        ("FAKE_MCP_MX_CONSENSUS_LEDGER_ERROR", "pool_unavailable", "空结果"),
    ],
)
def test_mx_consensus_empty_and_missing_ledger_degrade_without_blocking(
    monkeypatch, capsys, tmp_path, env_name, expect_ledger_gap, expect_last_gap
):
    """一致预期缺数/空/未采/台账 error：只记 data_gaps/披露，不阻断核心复盘。"""
    monkeypatch.setenv(env_name, "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["mx_consensus"]
    assert block["status"] == "degraded"
    assert block["rows"] == []
    assert block["sample_stocks"] == 0 and block["sample_rows"] == 0
    assert block["ttl_expired"] is False
    gaps = block["data_gaps"]
    assert gaps
    assert any(expect_ledger_gap in gap for gap in gaps)
    assert any(expect_last_gap in gap and "不阻断核心复盘" in gap for gap in gaps)
    if env_name == "FAKE_MCP_MX_CONSENSUS_EMPTY":
        assert block["ledger"]["status"] == "empty"
        assert block["pool_date"] == "20261217"
        assert any("no_due" in gap for gap in gaps)
    if env_name == "FAKE_MCP_MX_CONSENSUS_NO_LEDGER":
        assert block["ledger"] is None
    if env_name == "FAKE_MCP_MX_CONSENSUS_LEDGER_ERROR":
        assert block["ledger"]["status"] == "error"
        assert block["ledger"]["error_kind"] == "pool_unavailable"
        assert any("status=error" in gap for gap in gaps)
    # 不阻断核心复盘、不进 failures
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    assert summary["readiness"]["index_daily"]["verdict"] == "就绪"
    assert summary["readiness"]["stock_daily"]["verdict"] == "就绪"
    assert not any(
        failure["tool"] in ("query_consensus_forecast", "query_collection_log")
        for failure in summary["failures"]
    )
    assert any("MX 一致预期" in gap for gap in summary["data_gaps"])
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _mx_section(render, "## 附：机构一致预期")
    assert "降级" in section and "不阻断核心复盘" in section
    assert "无一致预期行" in section and "不伪造" in section
    assert "非预测因子" in section
    assert "不作独立买点" in section


@pytest.mark.parametrize(
    "env_name,expect_gap",
    [
        ("FAKE_MCP_MX_FLOW_EMPTY", "no_trigger"),
        ("FAKE_MCP_MX_FLOW_NO_LEDGER", "未采集"),
        ("FAKE_MCP_MX_FLOW_POOL_UNAVAILABLE", "pool_unavailable"),
    ],
)
def test_mx_flow_empty_and_pool_unavailable_degrade_without_blocking(
    monkeypatch, capsys, tmp_path, env_name, expect_gap
):
    """资金流空/无触发/未采/池不可用：只记 data_gaps/披露，不阻断核心复盘。"""
    monkeypatch.setenv(env_name, "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["mx_flow"]
    assert block["status"] == "degraded"
    assert block["rows"] == []
    assert block["sample_stocks"] == 0 and block["sample_rows"] == 0
    gaps = block["data_gaps"]
    assert any(expect_gap in gap for gap in gaps)
    assert any("空结果" in gap and "不阻断核心复盘" in gap for gap in gaps)
    if env_name == "FAKE_MCP_MX_FLOW_EMPTY":
        assert block["ledger"]["status"] == "empty"
        assert block["pool_date"] == "20261217"
        assert block["pool_size"] == 75
        assert block["trigger_count"] == 0
    if env_name == "FAKE_MCP_MX_FLOW_NO_LEDGER":
        assert block["ledger"] is None
    if env_name == "FAKE_MCP_MX_FLOW_POOL_UNAVAILABLE":
        assert block["ledger"]["status"] == "error"
        assert block["ledger"]["error_kind"] == "pool_unavailable"
        assert "不回退" in block["ledger"]["detail"]
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    assert summary["readiness"]["index_daily"]["verdict"] == "就绪"
    assert summary["readiness"]["stock_daily"]["verdict"] == "就绪"
    assert not any(
        failure["tool"] in ("query_stock_fund_flow", "query_collection_log")
        for failure in summary["failures"]
    )
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _mx_section(render, "## 附：个股主力资金流")
    assert "降级" in section and "不阻断核心复盘" in section
    assert "无个股主力资金流行" in section and "不伪造" in section
    assert "非预测因子" in section
    assert "不作独立买点" in section


def test_mx_consensus_partial_error_discloses_missing_and_unexpected(
    monkeypatch, capsys, tmp_path
):
    """一致预期 partial_error：missing_codes/unexpected_entities 披露且不阻断核心。"""
    monkeypatch.setenv("FAKE_MCP_MX_CONSENSUS_PARTIAL", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["mx_consensus"]
    assert block["status"] == "degraded"
    assert [row["stock_code"] for row in block["rows"]] == [
        "600500", "600500", "600501",
    ]
    assert block["sample_stocks"] == 2 and block["sample_rows"] == 3
    assert block["missing_codes"] == ["600502"]
    assert block["unexpected_entities"] == ["01398.HK"]
    assert block["partial_error"] is not None
    assert "missing_codes=600502" in block["partial_error"]
    assert "unexpected_entities=01398.HK" in block["partial_error"]
    gaps = block["data_gaps"]
    assert any(
        "partial_error" in gap
        and "missing_codes=600502" in gap
        and "unexpected_entities=01398.HK" in gap
        and "不阻断核心复盘" in gap
        for gap in gaps
    )
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    assert summary["readiness"]["index_daily"]["verdict"] == "就绪"
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _mx_section(render, "## 附：机构一致预期")
    assert "降级" in section
    assert "partial_error" in section and "missing_codes" in section
    assert "600502" in section and "01398.HK" in section
    assert "非核心" in section and "非预测因子" in section


def test_mx_flow_partial_error_discloses_missing_and_unexpected(
    monkeypatch, capsys, tmp_path
):
    """资金流 partial_error：missing_codes/unexpected_entities 披露且不阻断核心。"""
    monkeypatch.setenv("FAKE_MCP_MX_FLOW_PARTIAL", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["mx_flow"]
    assert block["status"] == "degraded"
    assert [row["stock_code"] for row in block["rows"]] == ["600500"]
    assert block["sample_stocks"] == 1 and block["sample_rows"] == 1
    assert block["missing_codes"] == ["600503"]
    assert block["unexpected_entities"] == ["01398.HK"]
    assert "missing_codes=600503" in block["partial_error"]
    assert "unexpected_entities=01398.HK" in block["partial_error"]
    gaps = block["data_gaps"]
    assert any(
        "partial_error" in gap
        and "missing_codes=600503" in gap
        and "unexpected_entities=01398.HK" in gap
        and "不阻断核心复盘" in gap
        for gap in gaps
    )
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _mx_section(render, "## 附：个股主力资金流")
    assert "降级" in section
    assert "partial_error" in section and "missing_codes" in section
    assert "600503" in section and "01398.HK" in section
    assert "非核心" in section and "非预测因子" in section


def test_mx_consensus_deferred_codes_and_pool_date_fallback(
    monkeypatch, capsys, tmp_path
):
    """顺延计数 deferred_codes 与 pool_date 回退披露（只披露、不阻断核心）。"""
    monkeypatch.setenv("FAKE_MCP_MX_CONSENSUS_DEFERRED", "1")
    monkeypatch.setenv("FAKE_MCP_MX_CONSENSUS_POOL_FALLBACK", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["mx_consensus"]
    assert block["status"] == "degraded"
    assert block["deferred_codes"] == 5
    assert block["pool_date"] == "20261216"
    assert block["pool_fallback"] is True
    assert len(block["rows"]) == 4
    gaps = block["data_gaps"]
    assert any(
        "deferred_codes=5" in gap and "顺延" in gap and "不阻断核心复盘" in gap
        for gap in gaps
    )
    assert any(
        "pool_date=20261216" in gap
        and "pool_fallback" in gap
        and "不阻断核心复盘" in gap
        for gap in gaps
    )
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _mx_section(render, "## 附：机构一致预期")
    assert "pool_date：20261216" in section
    assert "pool_fallback=True" in section
    assert "deferred_codes：5" in section
    assert "降级" in section


def test_mx_consensus_ttl_expired_and_fetched_at_age_disclosure(
    monkeypatch, capsys, tmp_path
):
    """TTL 过期/旧数据：fetched_at 年龄按复盘日保守披露，只记 data_gaps。"""
    monkeypatch.setenv("FAKE_MCP_MX_CONSENSUS_STALE", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["mx_consensus"]
    assert block["status"] == "degraded"
    assert block["ttl_days"] == 14
    assert block["fetched_at_age_days_max"] == 16
    assert block["ttl_expired"] is True
    assert block["ttl_expired_row_count"] == 4
    assert block["ttl_expired_codes"] == ["600500", "600501", "600502"]
    assert all(row["ttl_expired"] is True for row in block["rows"])
    assert all(row["fetched_at_age_days"] == 16 for row in block["rows"])
    gaps = block["data_gaps"]
    assert any(
        "TTL 14 自然日" in gap and "过期" in gap and "不阻断核心复盘" in gap
        for gap in gaps
    )
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _mx_section(render, "## 附：机构一致预期")
    assert "TTL 过期=True" in section
    assert "最老 16 天" in section
    assert "过期" in section and "600500" in section
    assert "降级" in section


def test_mx_flow_stale_fetched_at_old_data_disclosure(
    monkeypatch, capsys, tmp_path
):
    """资金流旧数据（fetched_at 早于复盘日）：披露年龄与旧数据标记、不阻断核心。"""
    monkeypatch.setenv("FAKE_MCP_MX_FLOW_STALE", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["mx_flow"]
    assert block["status"] == "degraded"
    assert block["fetched_at_age_days_max"] == 1
    assert block["fetched_at_stale"] is True
    assert block["fetched_at_stale_codes"] == ["600500", "600503"]
    assert all(row["stale"] is True for row in block["rows"])
    assert all(row["fetched_at_age_days"] == 1 for row in block["rows"])
    gaps = block["data_gaps"]
    assert any(
        "旧数据" in gap and "不阻断核心复盘" in gap for gap in gaps
    )
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    section = _mx_section(render, "## 附：个股主力资金流")
    assert "旧数据=True" in section
    assert "最老 1 天" in section
    assert "降级" in section


def test_mx_sections_mcp_error_only_in_data_gaps_not_failures_without_blocking(
    monkeypatch, capsys, tmp_path
):
    """MX 只读查询故障：只记 data_gaps/披露、不进 failures、不阻断核心复盘。"""
    monkeypatch.setenv("FAKE_MCP_MX_CONSENSUS_ERROR", "1")
    monkeypatch.setenv("FAKE_MCP_MX_FLOW_ERROR", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    consensus = summary["mx_consensus"]
    flow = summary["mx_flow"]
    for block, tool in (
        (consensus, "query_consensus_forecast"),
        (flow, "query_stock_fund_flow"),
    ):
        assert block["status"] == "degraded"
        assert block["rows"] == []
        assert "测试注入" in block["error"]
        assert any(
            tool in gap and "不可用" in gap and "不阻断核心复盘" in gap
            for gap in block["data_gaps"]
        )
    assert not any(
        failure["tool"] in ("query_consensus_forecast", "query_stock_fund_flow")
        for failure in summary["failures"]
    )
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    assert summary["weekly_labels"]["status"] == "ok"
    assert summary["financials"]["status"] == "ok"
    assert summary["readiness"]["index_daily"]["verdict"] == "就绪"
    assert any(
        "query_consensus_forecast" in gap and "不阻断核心复盘" in gap
        for gap in summary["data_gaps"]
    )
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    consensus_section = _mx_section(render, "## 附：机构一致预期")
    flow_section = _mx_section(render, "## 附：个股主力资金流")
    assert "降级" in consensus_section and "测试注入" in consensus_section
    assert "降级" in flow_section and "测试注入" in flow_section
    assert "不阻断核心复盘" in consensus_section
    assert "不阻断核心复盘" in flow_section


def test_mx_ledger_query_error_discloses_without_blocking(
    monkeypatch, capsys, tmp_path
):
    """台账 detail 查询失败：披露缺失但行仍展示（来自只读工具）、不阻断核心。"""
    monkeypatch.setenv("FAKE_MCP_MX_LEDGER_ERROR", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    for key, section_name in (
        ("mx_consensus", "consensus_forecast"),
        ("mx_flow", "stock_fund_flow"),
    ):
        block = summary[key]
        assert block["status"] == "degraded"
        assert len(block["rows"]) > 0
        assert block["ledger"]["query_error"] is True
        assert "测试注入" in block["ledger"]["error"]
        assert any(
            f"query_collection_log(section={section_name})" in gap
            and "不阻断核心复盘" in gap
            for gap in block["data_gaps"]
        )
    assert not any(
        failure["tool"] == "query_collection_log"
        for failure in summary["failures"]
    )
    assert summary["status"] == "ok"
    assert summary["core_missing_permanent"] == []
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    assert "降级" in _mx_section(render, "## 附：机构一致预期")
    assert "降级" in _mx_section(render, "## 附：个股主力资金流")


def test_mx_sections_midday_skipped_zero_queries(
    monkeypatch, capsys, tmp_path
):
    """midday 午市跳过两槽：零只读查询、零台账查询、无缺口。"""
    monkeypatch.setenv("FAKE_MCP_CALL_LOG", str(tmp_path / "calls.jsonl"))
    rc, _, out_dir = _run(capsys, tmp_path, "--mode", "midday")
    assert rc == 0
    summary = _summary(out_dir)
    for key in ("mx_consensus", "mx_flow"):
        block = summary[key]
        assert block["status"] == "skipped"
        assert "midday" in block["reason"]
        assert block["rows"] == []
        assert block["ledger"] is None
        assert block["data_gaps"] == []
        assert block["non_core"] is True
        assert block["predictive_factor"] is False
    calls = [
        event for event in _call_log(tmp_path)
        if event["event"] == "tools/call"
    ]
    assert not any(
        event["tool"] in ("query_consensus_forecast", "query_stock_fund_flow")
        for event in calls
    )
    assert not any(
        event["tool"] == "query_collection_log"
        and event["arguments"].get("section")
        in ("consensus_forecast", "stock_fund_flow")
        for event in calls
    )
    by_step = {step["step"]: step for step in summary["steps"]}
    assert by_step["mx_consensus"]["requests"] == 0
    assert by_step["mx_flow"]["requests"] == 0
    assert not any(
        "MX 一致预期" in gap or "MX 个股主力资金流" in gap
        for gap in summary["data_gaps"]
    )
    render = (out_dir / "render.md").read_text(encoding="utf-8")
    for marker in ("## 附：机构一致预期", "## 附：个股主力资金流"):
        section = _mx_section(render, marker)
        assert "midday" in section and "跳过" in section
        assert "非预测因子" in section


def _minute60_section(render: str) -> str:
    return render.split("## 60 分钟线", 1)[1].split("## 数据缺口", 1)[0]


def test_minute60_close_three_layers_ready_and_render(
    monkeypatch, capsys, tmp_path
):
    monkeypatch.setenv("FAKE_MCP_CALL_LOG", str(tmp_path / "calls.jsonl"))
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["minute60"]
    assert block["status"] == "ok"
    assert block["ready"] is True
    assert block["scope"] == "index+market+top75"
    assert block["gap_tags"] == []
    layers = block["layers"]
    assert layers["index"]["ready"] is True
    assert layers["index"]["covered_symbols"] == 9
    assert layers["market"]["ready"] is True
    assert layers["market"]["covered_symbols"] == 75
    assert layers["top75"]["ready"] is True
    assert layers["top75"]["covered_symbols"] == 75
    assert len(layers["top75"]["detail"]) == 75
    assert layers["index"]["data_gaps"] == []
    assert layers["market"]["data_gaps"] == []
    assert layers["top75"]["data_gaps"] == []
    assert not any(
        gap.startswith("minute60_") for gap in summary["data_gaps"]
    )
    # 只读 MCP：9 次指数 + 1 次全市场聚合 + 75 次窄池个股
    calls = [
        event for event in _call_log(tmp_path)
        if event["event"] == "tools/call"
    ]
    assert sum(1 for e in calls if e["tool"] == "query_index_minute60") == 9
    assert sum(1 for e in calls if e["tool"] == "query_minute60_qfq") == 76
    assert not any(
        e["tool"] in ("fetch_index_minute60",) for e in calls
    )
    render = _minute60_section(
        (out_dir / "render.md").read_text(encoding="utf-8")
    )
    assert "探索性/描述性" in render
    assert "指数层" in render
    assert "全市场个股聚合层" in render
    assert "窄池逐股明细层" in render
    assert "下影线=承接已被证伪" in render


def test_minute60_index_layer_degrades_without_bleeding(
    monkeypatch, capsys, tmp_path
):
    monkeypatch.setenv("FAKE_MCP_MINUTE60_INDEX_ERROR_CODE", "000001")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["minute60"]
    assert block["status"] == "degraded"
    assert block["ready"] is False
    index_layer = block["layers"]["index"]
    market_layer = block["layers"]["market"]
    top_layer = block["layers"]["top75"]
    assert index_layer["ready"] is False
    assert index_layer["missing_codes"] == ["000001"]
    assert index_layer["data_gaps"] == [
        "minute60_incomplete", "minute60_layer_not_ready",
    ]
    assert market_layer["ready"] is True
    assert market_layer["data_gaps"] == []
    assert top_layer["ready"] is True
    assert top_layer["data_gaps"] == []
    assert "minute60_incomplete" in blocksummary(block)


def blocksummary(block: dict) -> list[str]:
    return list(block.get("gap_tags") or [])


def test_minute60_market_layer_degrades_independently(
    monkeypatch, capsys, tmp_path
):
    monkeypatch.setenv("FAKE_MCP_MINUTE60_MARKET_NOT_READY", "1")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["minute60"]
    assert block["status"] == "degraded"
    assert block["layers"]["index"]["ready"] is True
    assert block["layers"]["index"]["data_gaps"] == []
    market = block["layers"]["market"]
    assert market["ready"] is False
    assert market["data_gaps"] == [
        "minute60_day_missing", "minute60_layer_not_ready",
    ]
    assert block["layers"]["top75"]["ready"] is True
    assert block["layers"]["top75"]["data_gaps"] == []
    render = _minute60_section(
        (out_dir / "render.md").read_text(encoding="utf-8")
    )
    assert "整层降级" in render


def test_minute60_top_layer_not_ready_withholds_detail(
    monkeypatch, capsys, tmp_path
):
    monkeypatch.setenv("FAKE_MCP_MINUTE60_TOP_MISSING_CODE", "600500")
    rc, _, out_dir = _run(capsys, tmp_path)
    assert rc == 0
    summary = _summary(out_dir)
    block = summary["minute60"]
    assert block["status"] == "degraded"
    top_layer = block["layers"]["top75"]
    assert top_layer["ready"] is False
    assert top_layer["missing_codes"] == ["600500"]
    assert top_layer["covered_symbols"] == 74
    assert top_layer["detail"] == []
    assert top_layer["data_gaps"] == [
        "minute60_day_missing", "minute60_layer_not_ready",
    ]
    assert block["layers"]["index"]["ready"] is True
    assert block["layers"]["market"]["ready"] is True
    render = _minute60_section(
        (out_dir / "render.md").read_text(encoding="utf-8")
    )
    assert "不出逐股明细" in render


def test_minute60_before_window_not_applicable_and_midday_skipped(
    monkeypatch, capsys, tmp_path
):
    monkeypatch.setenv("FAKE_MCP_CALL_LOG", str(tmp_path / "early.jsonl"))
    rc, _, out_dir = _run(capsys, tmp_path, trade_date="20251231")
    assert rc == 0
    early = _summary(out_dir)["minute60"]
    assert early["status"] == "not_applicable"
    assert early["gap_tags"] == [
        "minute60_not_backfilled", "minute60_layer_not_ready",
    ]
    early_calls = [
        event for event in _call_log(tmp_path)
        if event["event"] == "tools/call"
    ]
    assert not any(
        e["tool"] in ("query_index_minute60", "query_minute60_qfq")
        for e in early_calls
    )

    monkeypatch.setenv("FAKE_MCP_CALL_LOG", str(tmp_path / "midday.jsonl"))
    rc, _, out_dir = _run(capsys, tmp_path, "--mode", "midday")
    assert rc == 0
    summary = _summary(out_dir)
    midday = summary["minute60"]
    assert midday["status"] == "skipped"
    assert midday["ready"] is False
    assert midday["data_gaps"] == []
    assert "midday" in midday["reason"]
    by_step = {step["step"]: step for step in summary["steps"]}
    assert by_step["minute60"]["requests"] == 0
    midday_calls = [
        event for event in _call_log(tmp_path)
        if event["event"] == "tools/call"
    ]
    assert not any(
        e["tool"] in ("query_index_minute60", "query_minute60_qfq")
        for e in midday_calls
    )
    render = _minute60_section(
        (out_dir / "render.md").read_text(encoding="utf-8")
    )
    assert "midday" in render and "跳过" in render
