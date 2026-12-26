"""qstock-scheduler 收盘后批测试（issue #82，spec #71/W5）。

CLI 直调 tools_* 核心层（不经 MCP 协议层）：一次执行完成收盘后批六 section
（boards/zt_pool/auction_snapshot/strong_stocks/lhb/indices），各 section 独立成败报告并落
采集台账；任一 section 失败 exit 1（失败明细在 stdout JSON），参数错误 exit 2。
"""

import json
from datetime import date, datetime, timedelta, timezone

import psycopg2
import pytest

from qstock_cli import scheduler, tools_auction, tools_daily
from qstock_cli.ddl import ensure_schema
from tests.support.fakes import (
    FakeAdapter, FakeBoardAdapter, FakeInitAdapter, FakeSnapshotAdapter,
    FakeStockDailyAdapter, INDEX_ROWS, SNAPSHOT_ROWS,
)

TODAY = date.today().strftime("%Y%m%d")
_TZ8 = timezone(timedelta(hours=8))


@pytest.fixture(autouse=True)
def _auction_gate_open(monkeypatch):
    """`close` 的 `auction_snapshot` 段时点门固定为「今日 09:40 交易日」。

    消除墙钟依赖：否则 close 段在非交易日 / 09:25 前会走 `planned_absent`，
    这些用例的 sections 断言会随执行时刻漂移。时点门自身语义另测
    （tests/cli/test_auction_snapshot_cli.py、tests/cli/test_auction_snapshot_close.py）。
    """
    now = datetime.now(_TZ8).replace(hour=9, minute=40, second=0, microsecond=0)
    monkeypatch.setattr(tools_auction, "_local_now", lambda: now)
    monkeypatch.setattr(tools_auction, "is_trading_day", lambda day: True)


@pytest.fixture(autouse=True)
def _stub_mx_sections(monkeypatch):
    """#442：close 缺省新增 mx_consensus / mx_flow 非核心段；happy-path 测试
    以空成功 stub 隔离 MX 上游，核心 section 契约断言不变（MX 行为另见
    tests/cli/test_mx_close_sections.py）。"""
    from qstock_cli import tools_mx_consensus, tools_mx_flow

    def consensus(**kwargs):
        return {
            "status": "ok", "rows": 0, "requests": 0,
            "pool_date": kwargs.get("trade_date", TODAY), "pool_fallback": False,
            "empty_kind": "no_due", "deferred_codes": [], "ignored_codes": [],
            "codes_fetched": [],
        }

    def flow(**kwargs):
        return {
            "status": "ok", "rows": 0, "requests": 0,
            "pool_date": kwargs.get("trade_date", TODAY),
            "trigger_count": 0, "trigger_codes": [], "ignored_codes": [],
            "empty_kind": "no_trigger",
        }

    monkeypatch.setattr(tools_mx_consensus, "fetch_consensus_forecast", consensus)
    monkeypatch.setattr(tools_mx_flow, "fetch_stock_fund_flow", flow)


class _EmptyIndexMinute60Adapter:
    """#445：close 默认新增 index_minute60 非核心段；测试注入空适配器保持零网络。"""

    name = "fake"

    def fetch_index_minute60(self, index_code, start, end):
        return []


def _init(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()


@pytest.fixture
def pg_ready(pg_test):
    _init(pg_test)
    return pg_test


def _run(capsys, argv, adapters=None):
    kwargs = {}
    if argv and argv[0] == "close":
        # ADR 0029 / #356：close 默认含 snapshot / index_daily / stock_daily 三段，
        # 注入 fake 三面适配器保持零网络；各用例可另在响应/台账断言覆盖。
        kwargs = {
            "snapshot_adapters": [
                FakeSnapshotAdapter("fake_snapshot", trade_date=TODAY)
            ],
            "index_adapters": [FakeInitAdapter("fake_index", index_rows=[])],
            "stock_daily_adapter": FakeStockDailyAdapter(),
            "index_minute60_adapters": [_EmptyIndexMinute60Adapter()],
        }
    rc = scheduler.main(argv, adapters=adapters, **kwargs)
    out = json.loads(capsys.readouterr().out)
    return rc, out

@pytest.fixture
def close_after_hours(monkeypatch):
    """固定 close 当日时钟为已收盘（避免测试在盘中墙钟运行触发 ADR 0031 门禁）。"""
    from qstock_cli import tools_board
    from tests.support import fakes as fakes_mod
    monkeypatch.setattr(
        tools_board, "last_closed_trading_day", lambda: tools_board.today_str()
    )
    monkeypatch.setattr(tools_board, "is_trading_day", lambda _d: True)
    # ADR 0031 close indices（含当日）逐源验证行级 trade_date == effective
    monkeypatch.setitem(
        fakes_mod._BOARD_DEFAULTS,
        "indices",
        [{**r, "trade_date": tools_board.today_str()} for r in INDEX_ROWS],
    )

def test_live_sample_command_is_retired(capsys):
    with pytest.raises(SystemExit) as exc:
        scheduler.main(["live-sample", "--help"])

    assert exc.value.code == 2


@pytest.mark.parametrize(
    "command",
    ["qfq-mixed-import", "qfq-cutover-acceptance", "qfq-acceptance"],
)
def test_one_time_qfq_commands_are_retired(command):
    with pytest.raises(SystemExit) as exc:
        scheduler.main([command, "--help"])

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


@pytest.mark.usefixtures("close_after_hours")
class TestCloseHappyPath:
    def test_all_sections_ok_exit_0(self, pg_ready, capsys):
        rc, out = _run(capsys, ["close"], adapters=[FakeBoardAdapter("fake")])
        assert rc == 0
        assert out["status"] == "ok"
        assert out["job"] == "close"
        assert out["trade_date"] == TODAY
        assert set(out["sections"]) == {
            "indices", "boards", "zt_pool", "auction_snapshot", "auction_opportunity",
            "strong_stocks", "lhb", "snapshot", "index_daily", "stock_daily",
            "index_minute60", "mx_consensus", "mx_flow"}
        # ADR 0029 §2 内部顺序：仅 stock_daily 提前；zt_pool 仍先于 strong_stocks；
        # #442 的 mx 两非核心段排在 stock_daily 之后（CLOSE_SECTIONS 末尾）。
        assert list(out["sections"]) == [
            "stock_daily", "indices", "boards", "zt_pool", "auction_snapshot",
            "auction_opportunity", "strong_stocks", "lhb", "snapshot", "index_daily",
            "index_minute60", "mx_consensus", "mx_flow",
        ]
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
                if r[1] in ("indices", "boards", "zt_pool", "auction_snapshot",
                            "auction_opportunity", "strong_stocks", "lhb")]
        sections = {r[1] for r in rows}
        assert sections == {"indices", "boards", "zt_pool", "auction_snapshot",
                            "auction_opportunity", "strong_stocks", "lhb"}
        assert all(r[0] == TODAY for r in rows)
        assert all(r[2] == "ok" for r in rows)
        assert all(r[3] == "fake" for r in rows)
        assert all(r[4] > 0 for r in rows)

    def test_rerun_idempotent(self, pg_ready, capsys):
        """重复执行幂等：业务键 upsert，台账 append-only 追加。"""
        _run(capsys, ["close"], adapters=[FakeBoardAdapter("fake")])
        _run(capsys, ["close"], adapters=[FakeBoardAdapter("fake")])
        rows = [r for r in _ledger_rows(pg_ready)
                if r[1] in ("indices", "boards", "zt_pool", "auction_snapshot",
                            "auction_opportunity", "strong_stocks", "lhb")]
        assert len(rows) == 14  # 两轮各 7 行台账
        conn = psycopg2.connect(pg_ready)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM zt_pool")
                assert cur.fetchone()[0] == 1  # 业务表不重行
        finally:
            conn.close()


@pytest.mark.usefixtures("close_after_hours")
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

    def test_historical_non_trading_day_close_rejected(self, pg_ready, capsys, monkeypatch):
        """ADR 0031：close 非交易日目标统一收盘门禁拒收（零上游、零业务写、落审计台账）。"""
        from qstock_cli import tools_board
        from qstock_core.utils.dates import is_trading_day as real_is_trading_day
        monkeypatch.setattr(tools_board, "is_trading_day", real_is_trading_day)
        # 2026-01-03 为周六（非交易日）
        rc, out = _run(capsys, ["close", "--date", "20260103", "--sections", "indices,boards"],
                       adapters=[FakeBoardAdapter("fake")])
        assert rc == 1
        assert out["trade_date"] == "20260103"
        assert set(out["failed_sections"]) == {"indices", "boards"}
        for name in ("indices", "boards"):
            assert out["sections"][name]["detail"] == "close_target_not_closed"
            rows = _ledger_rows(pg_ready, section=name)
            assert len(rows) == 1 and rows[0][2] == "error" and rows[0][5] == "unsupported"
        assert len(_ledger_rows(pg_ready, section="zt_pool")) == 0

    def test_historical_closed_trading_day_indices_allowed(self, pg_ready, capsys):
        """ADR 0031：close 已收盘历史交易日 indices 走逐源日期验证放行（不再一刀切拒）。"""
        rows = [{**r, "trade_date": "20260105"} for r in INDEX_ROWS]
        rc, out = _run(capsys, ["close", "--date", "20260105", "--sections", "indices"],
                       adapters=[FakeBoardAdapter("fake", rows={"indices": rows})])
        assert rc == 0
        assert out["failed_sections"] == []
        assert out["sections"]["indices"]["status"] == "ok"

    def test_historical_close_keeps_auction_realtime_guard(self, pg_ready, capsys, monkeypatch):
        """合并语义（ADR 0031 + #358/#360）：close 历史放行只豁免 indices/boards，
        auction_snapshot/auction_opportunity 仍按实时段拒收、零上游请求零业务行。"""
        from qstock_cli import tools_auction, tools_opportunity
        from tests.support.fakes import INDEX_ROWS

        def boom(*_a, **_kw):
            raise AssertionError("历史 close 不得调用竞价段上游抓取")

        monkeypatch.setattr(tools_auction, "fetch_auction_snapshot", boom)
        monkeypatch.setattr(tools_opportunity, "fetch_auction_opportunity", boom)

        rows = [{**r, "trade_date": "20260105"} for r in INDEX_ROWS]
        rc, out = _run(
            capsys,
            ["close", "--date", "20260105",
             "--sections", "indices,auction_snapshot,auction_opportunity,zt_pool"],
            adapters=[FakeBoardAdapter("fake", rows={"indices": rows})],
        )
        assert rc == 1
        assert set(out["failed_sections"]) == {"auction_snapshot", "auction_opportunity"}
        for name in ("auction_snapshot", "auction_opportunity"):
            sec = out["sections"][name]
            assert sec["status"] == "error"
            assert sec["error_kind"] == "unsupported"
            assert sec["detail"] == "realtime_section_no_backfill"
            assert sec["rows"] == 0
            ledger = _ledger_rows(pg_ready, section=name)
            assert len(ledger) == 1 and ledger[0][2] == "error" and ledger[0][5] == "unsupported"
        assert out["sections"]["indices"]["status"] == "ok"
        assert out["sections"]["zt_pool"]["status"] == "ok"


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


# ---------------------------------------------------------------- 个股 raw 日线对拍（issue #234）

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


def _daily_run(capsys, argv, adapters=None):
    rc = scheduler.main(argv, daily_adapters=adapters)
    return rc, json.loads(capsys.readouterr().out)


def _raw_adapters(bar=None, **overrides):
    values = bar or BAR
    adapters = []
    for name in ("tencent", "sina", "baostock"):
        rows = [dict(overrides.get(name, values))]
        adapters.append(FakeAdapter(name, rows=rows))
    return adapters


def test_daily_check_exposes_fixed_raw_only_adj(capsys):
    adapters = _raw_adapters()
    rc, out = _daily_run(
        capsys,
        ["daily", "--check", "--codes", "600519", "--date", "20261020"],
        adapters,
    )
    assert rc == 0
    assert out["job"] == "daily" and out["mode"] == "check"
    assert out["status"] == "ok"
    assert out["params"]["adj"] == "none"
    assert out["results"][0]["stock_code"] == "600519"
    assert all(
        call["adj"] == "none"
        for adapter in adapters
        for call in adapter.calls
    )


def test_daily_check_defaults_to_today(capsys):
    today = date.today().strftime("%Y%m%d")
    adapters = _raw_adapters(dict(BAR, trade_date=today))
    rc, out = _daily_run(
        capsys, ["daily", "--check", "--codes", "600519"], adapters
    )
    assert rc == 0
    assert out["params"] == {
        "codes": ["600519"],
        "trade_date": today,
        "adj": "none",
    }


def test_daily_check_mismatch_exit_1(capsys):
    adapters = _raw_adapters(sina=dict(BAR, close=1340.0))
    rc, out = _daily_run(
        capsys,
        ["daily", "--check", "--codes", "600519", "--date", "20261020"],
        adapters,
    )
    assert rc == 1
    assert out["status"] == "mismatch"
    assert out["mismatch_count"] == 1


def test_daily_check_baostock_locked_returns_structured_error(capsys):
    from qstock_core.runtime.baostock_errors import BaostockLocked

    locked = FakeAdapter(
        "baostock",
        fail_times=99,
        exc=BaostockLocked("未持有有效的 baostock 租约"),
    )
    rc, out = _daily_run(
        capsys,
        ["daily", "--check", "--codes", "600519", "--date", "20261020"],
        [FakeAdapter("tencent", rows=[dict(BAR)]), locked],
    )
    assert rc == 1
    assert out["status"] == "error"
    assert out["error_kind"] == "baostock_locked"


def test_daily_check_never_connects_database(capsys, monkeypatch):
    def _forbidden():
        raise AssertionError("daily --check 不得访问数据库")

    monkeypatch.setattr(scheduler, "connect", _forbidden)
    rc, out = _daily_run(
        capsys,
        ["daily", "--check", "--codes", "600519", "--date", "20261020"],
        _raw_adapters(),
    )
    assert rc == 0
    assert out["status"] == "ok"


def test_cmd_daily_public_seam_emits_fixed_raw_result(capsys):
    adapters = _raw_adapters()
    rc = scheduler.cmd_daily(
        codes_arg="600519,000001",
        date_arg="20261020",
        check=True,
        daily_adapters=adapters,
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["params"]["codes"] == ["600519", "000001"]
    assert out["params"]["adj"] == "none"


@pytest.mark.parametrize("argv", [
    ["daily"],
    ["daily", "--codes", "600519"],
    ["daily", "--check"],
])
def test_daily_requires_check_and_codes(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        scheduler.main(argv)
    assert exc.value.code == 2


@pytest.mark.parametrize("extra", [
    ["--all"],
    ["--limit", "1"],
    ["--force"],
    ["--throttle", "0"],
    ["--adj", "none"],
    ["--start", "20261001"],
    ["--end", "20261020"],
    ["--trading-days", "3"],
])
def test_daily_removed_options_are_parser_errors(extra, capsys):
    with pytest.raises(SystemExit) as exc:
        scheduler.main(["daily", "--check", "--codes", "600519", *extra])
    assert exc.value.code == 2


@pytest.mark.parametrize("argv", [
    ["adj-backfill"],
    ["adj-backfill", "--help"],
    ["adj-acceptance", "--migration-dir", "files/migration"],
    ["adj-switch", "status"],
])
def test_removed_adjustment_subcommands_are_parser_errors(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        scheduler.main(argv)
    assert exc.value.code == 2


def test_help_omits_retired_adjustment_subcommands(capsys):
    with pytest.raises(SystemExit) as exc:
        scheduler.main(["--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    for name in ("adj-backfill", "adj-acceptance", "adj-switch"):
        assert name not in help_text


# ---------------------------------------------------------------- 基本面透传固定入口（issue #115）

FUNDAMENTALS_PAYLOAD = {
    "financial_abstract": [{"选项": "常用指标", "指标": "营业总收入", "20251231": 1.7e11}],
    "valuation": {"总市值": [{"date": "2026-10-20", "value": 1.64e12}]},
}


def _fund_run(capsys, argv, adapters):
    rc = scheduler.main(argv, fundamentals_adapters=adapters)
    return rc, json.loads(capsys.readouterr().out)


def test_fundamentals_ok_reports_sections_and_planned_absent(capsys):
    from tests.support.fakes import FakeFundamentalsAdapter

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
    from tests.support.fakes import FakeFundamentalsAdapter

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
    from tests.support.fakes import FakeFundamentalsAdapter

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
    from qstock_core.runtime.baostock_errors import BaostockLocked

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
