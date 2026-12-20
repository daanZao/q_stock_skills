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
