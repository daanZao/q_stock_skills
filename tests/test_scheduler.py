"""qstock-scheduler 收盘后批测试（issue #82，spec #71/W5）。

CLI 直调 tools_* 核心层（不经 MCP 协议层）：一次执行完成收盘后批五 section
（boards/zt_pool/strong_stocks/lhb/indices），各 section 独立成败报告并落
采集台账；任一 section 失败 exit 1（失败明细在 stdout JSON），参数错误 exit 2。
"""

import json
from datetime import date

import psycopg2
import pytest

from qstock_mcp import scheduler, tools_daily
from qstock_mcp.db import ensure_schema
from fakes import (
    FakeAdjustmentAdapter, FakeAdapter, FakeBoardAdapter, FakeSnapshotAdapter,
    SNAPSHOT_ROWS, trading_rows,
)

TODAY = date.today().strftime("%Y%m%d")


def _init(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()


@pytest.fixture
def pg_ready(pg_test):
    _init(pg_test)
    return pg_test


def _seed_baseline(dsn, code="600519"):
    conn = psycopg2.connect(dsn)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_factor_state (stock_code, baseline_factor, factor_latest,"
            " latest_trade_date, rebuild_pending) VALUES (%s, 1.0, 1.0, '20231229', false)",
            (code,),
        )
    conn.commit()
    conn.close()


def _run(capsys, argv, adapters=None):
    rc = scheduler.main(argv, adapters=adapters)
    out = json.loads(capsys.readouterr().out)
    return rc, out


def test_live_sample_command_is_retired(capsys):
    with pytest.raises(SystemExit) as exc:
        scheduler.main(["live-sample", "--help"])

    assert exc.value.code == 2


def _ledger_rows(dsn, section=None):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            sql = "SELECT trade_date, section, status, source, rows, error_kind FROM collection_log"
            args = ()
            if section:
                sql += " WHERE section = %s"
                args = (section,)
            cur.execute(sql, args)
            return cur.fetchall()
    finally:
        conn.close()


class TestCloseHappyPath:
    def test_all_sections_ok_exit_0(self, pg_ready, capsys):
        rc, out = _run(capsys, ["close"], adapters=[FakeBoardAdapter("fake")])
        assert rc == 0
        assert out["status"] == "ok"
        assert out["job"] == "close"
        assert out["trade_date"] == TODAY
        assert set(out["sections"]) == {
            "indices", "boards", "zt_pool", "strong_stocks", "lhb"}
        assert out["failed_sections"] == []
        assert all(s["status"] == "ok" for s in out["sections"].values())
        assert out["adjustment_pending"] == {"count": 0, "items": []}

    def test_pending_summary_is_sorted_and_does_not_change_exit_code(self, pg_ready, capsys):
        conn = psycopg2.connect(pg_ready)
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO stock_daily_qfq"
                " (stock_code, trade_date, source, value_origin, adjustment_status)"
                " VALUES"
                " ('000001', '20240105', 'baostock', 'raw_identity', 'reanchor_pending'),"
                " ('600519', '20240104', 'baostock', 'raw_identity', 'factor_unverified'),"
                " ('600519', '20240103', 'baostock', 'raw_identity', 'reanchor_pending'),"
                " ('600000', '20240103', 'baostock', 'raw_identity', NULL)"
            )
        conn.commit()
        conn.close()

        rc, out = _run(capsys, ["close"], adapters=[FakeBoardAdapter("fake")])

        assert rc == 0
        assert out["status"] == "ok"
        assert out["adjustment_pending"] == {
            "count": 3,
            "items": [
                {
                    "stock_code": "000001", "event_date": "20240105",
                    "reason": "reanchor_pending",
                },
                {
                    "stock_code": "600519", "event_date": "20240103",
                    "reason": "reanchor_pending",
                },
                {
                    "stock_code": "600519", "event_date": "20240104",
                    "reason": "factor_unverified",
                },
            ],
        }

    def test_pending_disclosure_does_not_call_qfq_upstream(
        self, pg_ready, capsys, monkeypatch
    ):
        def _unexpected_upstream():
            raise AssertionError("close pending 披露不得请求 qfq 上游")

        monkeypatch.setattr(
            tools_daily, "default_qfq_event_adapters", _unexpected_upstream
        )

        rc, out = _run(capsys, ["close"], adapters=[FakeBoardAdapter("fake")])

        assert rc == 0
        assert out["adjustment_pending"] == {"count": 0, "items": []}

    def test_pending_read_failure_preserves_close_result(self, pg_ready, capsys, monkeypatch):
        monkeypatch.setattr(
            scheduler, "connect", lambda: (None, "pending database unavailable")
        )

        rc, out = _run(capsys, ["close"], adapters=[FakeBoardAdapter("fake")])

        assert rc == 0
        assert out["status"] == "ok"
        assert set(out["sections"]) == set(scheduler.CLOSE_SECTIONS)
        assert out["adjustment_pending"]["count"] is None
        assert out["adjustment_pending"]["items"] == []
        assert out["adjustment_pending"]["status"] == "error"
        assert "pending database unavailable" in out["adjustment_pending"]["error"]

    def test_ledger_records_all_sections(self, pg_ready, capsys):
        _run(capsys, ["close"], adapters=[FakeBoardAdapter("fake")])
        rows = [r for r in _ledger_rows(pg_ready)
                if r[1] in ("indices", "boards", "zt_pool", "strong_stocks", "lhb")]
        sections = {r[1] for r in rows}
        assert sections == {"indices", "boards", "zt_pool", "strong_stocks", "lhb"}
        assert all(r[0] == TODAY for r in rows)
        assert all(r[2] == "ok" for r in rows)
        assert all(r[3] == "fake" for r in rows)
        assert all(r[4] > 0 for r in rows)

    def test_rerun_idempotent(self, pg_ready, capsys):
        """重复执行幂等：业务键 upsert，台账 append-only 追加。"""
        _run(capsys, ["close"], adapters=[FakeBoardAdapter("fake")])
        _run(capsys, ["close"], adapters=[FakeBoardAdapter("fake")])
        rows = [r for r in _ledger_rows(pg_ready)
                if r[1] in ("indices", "boards", "zt_pool", "strong_stocks", "lhb")]
        assert len(rows) == 10  # 两轮各 5 行台账
        conn = psycopg2.connect(pg_ready)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM zt_pool")
                assert cur.fetchone()[0] == 1  # 业务表不重行
        finally:
            conn.close()


class TestClosePartialFailure:
    def test_lhb_detail_missing_is_visible_without_failing_close(self, pg_ready, capsys):
        lhb = {
            "lhb_basic": [{
                "stock_code": "600519", "stock_name": "贵州茅台",
                "lhb_reason": "涨幅偏离值达7%", "buy_amount": 2.0,
                "sell_amount": 1.0, "net_buy_amount": 1.0, "total_amount": 3.0,
            }],
            "lhb_yyb_capital": [], "lhb_yyb_most": [],
        }
        rc, out = _run(
            capsys, ["close"], adapters=[FakeBoardAdapter("fake", rows={"lhb": lhb})]
        )
        assert rc == 0
        assert out["status"] == "ok"
        assert out["partial_sections"] == ["lhb"]
        assert out["sections"]["lhb"]["detail_status"] == "missing"
        assert "席位详情缺失" in out["sections"]["lhb"]["partial_error"]

    def test_one_section_fails_exit_1(self, pg_ready, capsys):
        adapters = [FakeBoardAdapter("fake", fail_sections=("lhb",))]
        rc, out = _run(capsys, ["close"], adapters=adapters)
        assert rc == 1
        assert out["status"] == "error"
        assert out["failed_sections"] == ["lhb"]
        assert out["sections"]["lhb"]["status"] == "error"
        assert out["sections"]["boards"]["status"] == "ok"

    def test_real_section_failure_still_controls_exit_with_pending(self, pg_ready, capsys):
        conn = psycopg2.connect(pg_ready)
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO stock_daily_qfq"
                " (stock_code, trade_date, source, value_origin, adjustment_status)"
                " VALUES ('600519', '20240104', 'baostock', 'raw_identity',"
                " 'factor_unverified')"
            )
        conn.commit()
        conn.close()

        rc, out = _run(
            capsys, ["close"],
            adapters=[FakeBoardAdapter("fake", fail_sections=("lhb",))],
        )

        assert rc == 1
        assert out["status"] == "error"
        assert out["failed_sections"] == ["lhb"]
        assert out["adjustment_pending"]["count"] == 1

    def test_failure_recorded_in_ledger(self, pg_ready, capsys):
        adapters = [FakeBoardAdapter("fake", fail_sections=("lhb",))]
        _run(capsys, ["close"], adapters=adapters)
        rows = _ledger_rows(pg_ready, section="lhb")
        assert len(rows) == 1
        assert rows[0][2] == "error"
        assert rows[0][5] is not None  # error_kind

    def test_historical_date_realtime_sections_rejected(self, pg_ready, capsys):
        """历史日期：实时语义 section（indices/boards）被防线拒收，其余 section 正常。"""
        rc, out = _run(capsys, ["close", "--date", "20260105"],
                       adapters=[FakeBoardAdapter("fake")])
        assert rc == 1
        assert out["trade_date"] == "20260105"
        assert set(out["failed_sections"]) == {"indices", "boards"}
        assert out["sections"]["indices"]["error_kind"] == "unsupported"
        assert out["sections"]["zt_pool"]["status"] == "ok"
        # 拒收也落账（issue #77）：guard_reject 行留审计痕迹，业务零落库
        rows = _ledger_rows(pg_ready, section="indices")
        assert len(rows) == 1
        assert rows[0][2] == "error"
        assert rows[0][5] == "unsupported"
        assert len(_ledger_rows(pg_ready, section="zt_pool")) == 1


class TestCloseContract:
    def test_invalid_date_exit_1(self, pg_ready, capsys):
        rc, out = _run(capsys, ["close", "--date", "not-a-date"],
                       adapters=[FakeBoardAdapter("fake")])
        assert rc == 1
        assert out["status"] == "error"
        assert out["job"] == "close"

    def test_unexpected_exception_exit_1(self, capsys, monkeypatch):
        def _boom(**kwargs):
            raise RuntimeError("disk on fire")

        monkeypatch.setattr(scheduler, "fetch_board_snapshot", _boom)
        rc, out = _run(capsys, ["close"], adapters=[FakeBoardAdapter("fake")])
        assert rc == 1
        assert out["status"] == "error"
        assert "disk on fire" in out["error"]

    def test_missing_subcommand_exit_2(self, capsys):
        with pytest.raises(SystemExit) as e:
            scheduler.main([])
        assert e.value.code == 2


# ---------------------------------------------------------------- 个股日线固定入口（issue #112）

BAR = {
    "trade_date": "20261020",
    "open": 1321.01,
    "high": 1335.00,
    "low": 1316.14,
    "close": 1331.88,
    "volume": 3_413_600,
    "amount": 452539.90,
    "amplitude": 1.4234,
    "change_percent": 0.5215,
    "change_amount": 6.91,
    "turnover_rate": 0.27,
}


def _daily_run(capsys, argv, adapters):
    rc = scheduler.main(argv, daily_adapters=adapters)
    return rc, json.loads(capsys.readouterr().out)


def test_daily_check_ok(capsys):
    bar = dict(BAR)
    rc, out = _daily_run(
        capsys,
        ["daily", "--codes", "600519", "--date", "20261020", "--check"],
        [FakeAdapter("tencent", rows=[bar]),
         FakeAdapter("sina", rows=[bar]),
         FakeAdapter("baostock", rows=[bar])],
    )
    assert rc == 0
    assert out["job"] == "daily" and out["mode"] == "check"
    assert out["status"] == "ok"
    assert out["results"][0]["stock_code"] == "600519"


def test_daily_check_mismatch_exit_1(capsys):
    rc, out = _daily_run(
        capsys,
        ["daily", "--codes", "600519", "--date", "20261020", "--check"],
        [FakeAdapter("tencent", rows=[dict(BAR)]),
         FakeAdapter("sina", rows=[dict(BAR, close=1340.0)])],
    )
    assert rc == 1
    assert out["status"] == "mismatch"
    assert out["mismatch_count"] == 1


def test_daily_fetch_writes_rows_and_reports_source(pg_ready, capsys):
    _seed_baseline(pg_ready)
    rc, out = _daily_run(
        capsys,
        ["daily", "--codes", "600519", "--date", "20261020"],
        [FakeAdjustmentAdapter()],
    )
    assert rc == 0
    assert out["mode"] == "fetch"
    assert out["results"][0]["source"] == "baostock"
    assert out["results"][0]["rows_upserted"] == 1

    conn = psycopg2.connect(pg_ready)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stock_code, trade_date, source FROM stock_daily_raw"
            " WHERE stock_code = '600519' AND trade_date = '20261020'"
        )
        assert cur.fetchone() == ("600519", "20261020", "baostock")
        cur.execute("SELECT count(*) FROM stock_daily")
        assert cur.fetchone()[0] == 0
    conn.close()


def test_daily_baostock_locked_stops_batch(pg_ready, capsys):
    from qstock_mcp.baostock_errors import BaostockLocked

    locked = FakeAdapter(
        "baostock",
        fail_times=99,
        exc=BaostockLocked("未持有有效的 baostock 租约"),
    )
    rc, out = _daily_run(
        capsys,
        ["daily", "--codes", "600519,000001", "--date", "20261020"],
        [locked],
    )

    assert rc == 1
    assert out["status"] == "error"
    assert out["error_kind"] == "baostock_locked"
    assert out["total"] == 1
    assert out["results"][0]["error_kind"] == "baostock_locked"
    assert len(locked.calls) == 1


def test_daily_input_conflicts_exit_1(capsys):
    rc, out = _daily_run(capsys, ["daily", "--codes", "600519", "--all"], [])
    assert rc == 1 and "互斥" in out["error"]
    rc, out = _daily_run(
        capsys,
        ["daily", "--codes", "600519", "--date", "20261020", "--start", "20261001"],
        [],
    )
    assert rc == 1 and "互斥" in out["error"]
    rc, out = _daily_run(capsys, ["daily"], [])
    assert rc == 1 and "--codes" in out["error"]


def test_daily_fetch_rerun_reports_zero_gap(pg_ready, capsys):
    """已补过的区间重跑零抓取：source 为 null 并带 zero-gap note（幂等）。"""
    _seed_baseline(pg_ready)
    argv = ["daily", "--codes", "600519", "--date", "20261020"]
    _daily_run(capsys, argv, [FakeAdjustmentAdapter()])
    rc, out = _daily_run(capsys, argv, [FakeAdjustmentAdapter()])
    assert rc == 0
    assert out["results"][0]["source"] is None
    assert out["results"][0]["rows_upserted"] == 0
    assert "零抓取" in out["results"][0]["note"]


def test_daily_trading_day_window_uses_calendar_not_calendar_days(pg_ready, capsys):
    _seed_baseline(pg_ready)
    adapter = FakeAdjustmentAdapter()
    rc, out = _daily_run(
        capsys,
        ["daily", "--codes", "600519", "--trading-days", "3", "--end", "20261023", "--force"],
        [adapter],
    )
    assert rc == 0
    assert out["range"] == {"start": "20261021", "end": "20261023"}
    assert out["trading_days"] == 3
    assert out["force"] is True
    assert [(c["start"], c["end"]) for c in adapter.calls] == [("20261021", "20261023")]


# ---------------------------------------------------------------- 基本面透传固定入口（issue #115）

FUNDAMENTALS_PAYLOAD = {
    "financial_abstract": [{"选项": "常用指标", "指标": "营业总收入", "20251231": 1.7e11}],
    "valuation": {"总市值": [{"date": "2026-10-20", "value": 1.64e12}]},
}


def _fund_run(capsys, argv, adapters):
    rc = scheduler.main(argv, fundamentals_adapters=adapters)
    return rc, json.loads(capsys.readouterr().out)


def test_fundamentals_ok_reports_sections_and_planned_absent(capsys):
    from fakes import FakeFundamentalsAdapter

    rc, out = _fund_run(
        capsys,
        ["fundamentals", "--codes", "600519,000001"],
        [FakeFundamentalsAdapter("akshare")],
    )
    assert rc == 0
    assert out["job"] == "fundamentals"
    assert out["status"] == "ok"
    assert out["total"] == 2 and out["failed"] == 0
    assert [r["stock_code"] for r in out["results"]] == ["600519", "000001"]
    assert all(r["source"] == "akshare" for r in out["results"])
    assert all(
        r["sections"] == ["financial_abstract", "valuation"] for r in out["results"]
    )
    assert all("base_info" in r["planned_absent"] for r in out["results"])


def test_fundamentals_section_errors_reported_not_fatal(capsys):
    from fakes import FakeFundamentalsAdapter

    payload = dict(FUNDAMENTALS_PAYLOAD, errors=["valuation: 市净率: boom"])
    rc, out = _fund_run(
        capsys,
        ["fundamentals", "--codes", "600519"],
        [FakeFundamentalsAdapter("akshare", payload=payload)],
    )
    assert rc == 0
    r = out["results"][0]
    assert r["sections"] == ["financial_abstract", "valuation"]
    assert r["section_errors"] == ["valuation: 市净率: boom"]


def test_fundamentals_all_fail_exit_1_still_declares_planned_absent(capsys):
    from fakes import FakeFundamentalsAdapter

    rc, out = _fund_run(
        capsys,
        ["fundamentals", "--codes", "600519"],
        [FakeFundamentalsAdapter("akshare", fail_times=99),
         FakeFundamentalsAdapter("baostock", fail_times=99)],
    )
    assert rc == 1
    assert out["status"] == "error"
    r = out["results"][0]
    assert r["status"] == "error"
    assert "base_info" in r["planned_absent"]
    assert [a["source"] for a in r["attempted_sources"]] == ["akshare", "baostock"]


def test_fundamentals_baostock_locked_stops_batch(capsys):
    from qstock_mcp.baostock_errors import BaostockLocked

    class LockedAdapter:
        name = "baostock"

        def __init__(self):
            self.calls = []

        def fetch_fundamentals(self, stock_code):
            self.calls.append(stock_code)
            raise BaostockLocked("未持有有效的 baostock 租约")

    adapter = LockedAdapter()
    rc, out = _fund_run(
        capsys,
        ["fundamentals", "--codes", "600519,000001"],
        [adapter],
    )

    assert rc == 1
    assert out["status"] == "error"
    assert out["error_kind"] == "baostock_locked"
    assert out["total"] == 1
    assert out["results"][0]["error_kind"] == "baostock_locked"
    assert adapter.calls == ["600519"]


def test_fundamentals_requires_codes(capsys):
    rc, out = _fund_run(capsys, ["fundamentals"], [])
    assert rc == 1
    assert "--codes" in out["error"]


# ---------------------------------------------------------------- 全市场快照固定入口（issue #116）


def _snapshot_run(capsys, argv, adapters):
    rc = scheduler.main(argv, snapshot_adapters=adapters)
    return rc, json.loads(capsys.readouterr().out)


def test_snapshot_fetch_writes_rows_and_ledger(pg_ready, capsys):
    adapters = [FakeSnapshotAdapter("tencent", trade_date="20261021")]
    rc, out = _snapshot_run(capsys, ["snapshot"], adapters)
    assert rc == 0
    assert out["job"] == "snapshot" and out["mode"] == "fetch"
    assert out["status"] == "ok"
    assert out["source"] == "tencent"
    assert out["trade_date"] == "20261021"
    assert out["rows_upserted"] > 0

    conn = psycopg2.connect(pg_ready)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date, section, status, source FROM collection_log"
                " WHERE section = 'market_snapshot'"
            )
            assert cur.fetchone() == ("20261021", "market_snapshot", "ok", "tencent")
            cur.execute("SELECT count(*) FROM market_snapshot WHERE trade_date = '20261021'")
            assert cur.fetchone()[0] == out["rows_upserted"]
    finally:
        conn.close()


def test_snapshot_fetch_falls_back_to_rank(pg_ready, capsys):
    adapters = [
        FakeSnapshotAdapter("tencent", fail_times=99),
        FakeSnapshotAdapter("tencent_rank", trade_date=None),
    ]
    rc, out = _snapshot_run(capsys, ["snapshot"], adapters)
    assert rc == 0
    assert out["source"] == "tencent_rank"
    assert out["trade_date_origin"] == "today"  # rank 无时间戳 → 回退当天
    assert [a["source"] for a in out["attempted_sources"]] == ["tencent"]


def test_snapshot_fetch_all_sources_fail_exit_1(pg_ready, capsys):
    conn_err = ConnectionResetError("Connection aborted")
    adapters = [
        FakeSnapshotAdapter("tencent", fail_times=99, exc=conn_err),
        FakeSnapshotAdapter("tencent_rank", fail_times=99, exc=conn_err),
        FakeSnapshotAdapter("sina", fail_times=99, exc=conn_err),
    ]
    rc, out = _snapshot_run(capsys, ["snapshot"], adapters)
    assert rc == 1
    assert out["status"] == "error"
    assert out["error_kind"] == "upstream_unreachable"
    assert out["retry_advice"]


def test_snapshot_fetch_date_mismatch_guard_zero_writes(pg_ready, capsys):
    """issue #78 防线在 CLI 路径同样生效：API 生效日期与 --date 不符零落库。"""
    adapters = [FakeSnapshotAdapter("tencent", trade_date="20261021")]
    rc, out = _snapshot_run(capsys, ["snapshot", "--date", "20261020"], adapters)
    assert rc == 1
    assert out["detail"] == "date_mismatch"
    conn = psycopg2.connect(pg_ready)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM market_snapshot")
            assert cur.fetchone()[0] == 0
    finally:
        conn.close()


def test_snapshot_check_ok_exit_0(capsys):
    adapters = [
        FakeSnapshotAdapter("tencent", trade_date="20261021"),
        FakeSnapshotAdapter("tencent_rank", trade_date=None),
    ]
    rc, out = _snapshot_run(capsys, ["snapshot", "--check"], adapters)
    assert rc == 0
    assert out["job"] == "snapshot" and out["mode"] == "check"
    assert out["status"] == "ok"
    assert out["reference_source"] == "tencent"


def test_snapshot_check_mismatch_exit_1(capsys):
    changed = [dict(r, latest_price=r["latest_price"] + 1.0) for r in SNAPSHOT_ROWS]
    adapters = [
        FakeSnapshotAdapter("tencent", trade_date="20261021"),
        FakeSnapshotAdapter("sina", rows=changed, trade_date=None),
    ]
    rc, out = _snapshot_run(capsys, ["snapshot", "--check"], adapters)
    assert rc == 1
    assert out["status"] == "mismatch"
    assert out["diff_total"] > 0


def test_snapshot_check_bad_limit_exit_1(capsys):
    rc, out = _snapshot_run(capsys, ["snapshot", "--check", "--limit", "0"], [])
    assert rc == 1
    assert out["status"] == "error"
    assert "codes_limit" in out["error"]


def test_daily_all_baostock_failure_never_falls_back_to_market_sources(pg_ready, capsys):
    from fakes import FakeAdjustmentAdapter, LIST_ROWS
    from qstock_mcp.repository import upsert_stock_list

    conn = psycopg2.connect(pg_ready)
    upsert_stock_list(conn, LIST_ROWS, "test")
    conn.close()
    baostock = FakeAdjustmentAdapter(fail_times=99)
    tencent = FakeAdapter("tencent")

    rc, out = _daily_run(
        capsys,
        ["daily", "--all", "--date", "20261020"],
        [baostock, tencent],
    )

    assert rc == 1
    assert out["status"] == "error"
    assert tencent.calls == []
    rows = _ledger_rows(pg_ready, section="stock_daily_raw")
    assert any(row[2] == "error" for row in rows)


def test_daily_all_uses_daily_market_raw_and_factor_pipeline(pg_ready, capsys, monkeypatch):
    from fakes import LIST_ROWS
    from qstock_mcp.repository import upsert_stock_list

    monkeypatch.setenv("QSTOCK_ADJ_WINDOW_START", "20261020")
    conn = psycopg2.connect(pg_ready)
    upsert_stock_list(conn, LIST_ROWS, "test")
    conn.close()
    adapter = FakeAdjustmentAdapter()
    calls = {}
    original = scheduler.run_adjustment_backfill
    def capture(**kwargs):
        calls.update(kwargs)
        return original(**kwargs)
    monkeypatch.setattr(scheduler, "run_adjustment_backfill", capture)

    rc, out = _daily_run(
        capsys,
        ["daily", "--all", "--date", "20261020", "--throttle", "0"],
        [adapter],
    )

    assert rc == 0
    assert calls["throttle"] == 0
    assert out["failed"] == 0
    assert out["force"] is True
    assert out["summary"]["raw"]["rows"] == 2
    assert adapter.factor_calls == ["20261020"]
    assert [call["trade_date"] for call in adapter.calls] == ["20261019", "20261020"]
    conn = psycopg2.connect(pg_ready)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM stock_daily")
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT count(*) FROM stock_daily_raw")
        assert cur.fetchone()[0] == 4
        cur.execute("SELECT count(*) FROM stock_daily_hfq")
        assert cur.fetchone()[0] == 2
    conn.close()


def test_daily_all_preserves_baostock_lock_error(pg_ready, capsys):
    from qstock_mcp.baostock_errors import BaostockLocked
    from qstock_mcp.repository import upsert_stock_list
    from fakes import LIST_ROWS

    conn = psycopg2.connect(pg_ready)
    upsert_stock_list(conn, LIST_ROWS, "test")
    conn.close()
    locked = FakeAdjustmentAdapter(
        fail_times=99, exc=BaostockLocked("未持有有效的 baostock 租约")
    )

    rc, out = _daily_run(
        capsys, ["daily", "--all", "--date", "20261020"], [locked]
    )

    assert rc == 1
    assert out["status"] == "error"
    assert out["error_kind"] == "baostock_locked"
    assert out["error"]


def test_daily_stops_after_three_connection_failures(pg_ready, capsys, monkeypatch):
    monkeypatch.setattr(
        scheduler, "select_stock_codes",
        lambda conn: ["000001", "000002", "000003", "000004"],
    )
    calls = []

    def fail_daily(code, **kwargs):
        calls.append(code)
        breaker = kwargs["breaker"]
        breaker.fail()
        return {
            "status": "error",
            "error_kind": "upstream_unreachable",
            "stopped": "upstream_unreachable" if breaker.tripped else None,
        }

    monkeypatch.setattr(scheduler, "fetch_daily", fail_daily)

    rc, out = _daily_run(
        capsys,
        ["daily", "--codes", "000001,000002,000003,000004", "--date", "20261020"],
        [],
    )

    assert rc == 1
    assert out["status"] == "partial_error"
    assert out["stopped"] == "upstream_unreachable"
    assert out["connection_failures"] == 3
    assert calls == ["000001", "000002", "000003"]


def test_daily_counts_factor_connection_errors(pg_ready, capsys, monkeypatch):
    calls = []

    def fail_daily(code, **kwargs):
        calls.append(code)
        breaker = kwargs["breaker"]
        breaker.fail()
        return {
            "status": "partial_error",
            "stopped": "upstream_unreachable" if breaker.tripped else None,
            "factor_errors": [{
                "trade_date": "20261020",
                "error_kind": "upstream_unreachable",
            }],
        }

    monkeypatch.setattr(scheduler, "fetch_daily", fail_daily)

    rc, out = _daily_run(
        capsys,
        ["daily", "--codes", "000001,000002,000003,000004", "--date", "20261020"],
        [],
    )

    assert rc == 1
    assert out["status"] == "partial_error"
    assert out["stopped"] == "upstream_unreachable"
    assert out["connection_failures"] == 3
    assert calls == ["000001", "000002", "000003"]
