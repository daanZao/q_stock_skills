"""集合竞价个股机会落库与 CLI / `close` 段测试（issue #341）。

覆盖：`fetch_auction_opportunity` 落行（业务键 `(trade_date, thscode, warn_type,
warn_timestamp)`）+ 台账一行（`detail` 含 `mode`/`requests`/`rows_fetched`/`written`/
`upstream_total`）；同键重跑幂等（行数不变、覆盖上游最新值）、新键追加不删旧行；
同批同键重复 → `duplicates` 计数进台账（不静默丢行）；非法业务键整批拒绝；
非交易日 / 09:25 前 `planned_absent`（零请求、占位台账）；上游失败 error 三态；
`close` 的 `auction_opportunity` 段（同样落行 + 台账、历史日期被实时防线拒收零请求、
段登记契约）；`qstock-scheduler auction-opportunity` CLI 输出与退出码；
`query_board_data("auction_opportunity", ...)` 只读可用。

fake 适配器离线不触网；落库断言打真实 PG。时点门（`tools_auction._local_now` /
`is_trading_day`）在用例内钉死，不读墙钟。
"""

import json
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest

from qstock_cli import scheduler, tools_auction, tools_board
from qstock_cli.adapters import fuyao_opportunity_adapter
from qstock_cli.ddl import ensure_schema
from qstock_cli.repository import upsert_auction_opportunity_rows
from qstock_cli.tools_opportunity import fetch_auction_opportunity
from qstock_core.domain.errors import FetchError
from qstock_core.read_model.board import query_board_data
from qstock_core.read_model.ledger import select_collection_log
from qstock_core.utils.dates import today_str
from tests.support.fakes import FakeBoardAdapter

TZ8 = timezone(timedelta(hours=8))
TODAY = today_str()
NOW_AFTER_FINAL = datetime.now(TZ8).replace(
    hour=15, minute=30, second=0, microsecond=0
)
NOW_BEFORE_FINAL = datetime.now(TZ8).replace(
    hour=9, minute=20, second=0, microsecond=0
)
HISTORICAL_DAY = "20260105"
WARN_TS = 1766366704000


def _row(thscode="600519.SH", warn_type="68713", warn_ts=WARN_TS, **over):
    row = {
        "trade_date": TODAY,
        "thscode": thscode,
        "ticker": thscode.split(".")[0],
        "name": "贵州茅台",
        "warn_type": warn_type,
        "warn_name": "竞价抢筹",
        "warn_timestamp": warn_ts,
        "bid_price": 3.29,
        "bid_change_ratio": -0.00303,
        "bid_amount": 841.9768,
        "previous_amount": 50477.411,
        "bid_volume": 2559200,
        "previous_volume": 157505500,
        "explain": "-0.099",
        "grade": "2",
        "related_block": None,
    }
    row.update(over)
    return row


class FakeOpportunityAdapter:
    """协议级 fake：`fetch_auction_opportunities(trade_date)` → 已映射行 + 元信息。"""

    name = "fuyao"

    def __init__(self, rows=None, *, pages=42, total=840, mode="real_time",
                 exc=None, as_callable=False):
        self._rows = rows
        self._pages = pages
        self._total = total
        self._mode = mode
        self._exc = exc
        self._as_callable = as_callable
        self.calls: list[str] = []

    def fetch_auction_opportunities(self, trade_date):
        self.calls.append(trade_date)
        if self._exc is not None:
            raise self._exc
        rows = self._rows(trade_date) if self._as_callable else self._rows
        if rows is None:
            rows = [_row()]
        return {
            "rows": rows,
            "pages": self._pages,
            "total": self._total,
            "mode": self._mode,
            "trade_date": trade_date,
        }


def _init(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()


@pytest.fixture
def pg_ready(pg_test):
    _init(pg_test)
    return pg_test


def _run(capsys, argv, adapters=None):
    rc = scheduler.main(argv, adapters=adapters)
    return rc, json.loads(capsys.readouterr().out)


def _table_rows(pg_test, trade_date=TODAY) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT thscode, trade_date, warn_type, warn_name, warn_timestamp,"
                " bid_amount, previous_amount, bid_volume, bid_change_ratio,"
                " explain, grade, related_block, source"
                " FROM auction_opportunity WHERE trade_date = %s"
                " ORDER BY thscode, warn_type, warn_timestamp",
                (trade_date,),
            )
            cols = [d.name for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def _ledger(pg_test):
    conn = psycopg2.connect(pg_test)
    try:
        return select_collection_log(
            conn, section="auction_opportunity", limit=20
        )
    finally:
        conn.close()


class TestFetchAuctionOpportunity:
    def test_lands_rows_and_ledger_with_cost_disclosure(self, pg_ready):
        adapter = FakeOpportunityAdapter([_row(), _row("000001.SZ", "68714")])
        result = fetch_auction_opportunity(adapter=adapter, now=NOW_AFTER_FINAL)
        assert result["status"] == "ok"
        assert result["trade_date"] == TODAY
        assert result["source"] == "fuyao"
        assert result["mode"] == "real_time"
        assert result["requests"] == 42
        assert result["rows"] == 2
        assert result["rows_fetched"] == 2
        assert result["duplicates"] == 0
        assert result["upstream_total"] == 840
        assert "未公布" in result["disclosure"] or "不是已验证结论" in result["disclosure"]
        assert adapter.calls == [TODAY]
        rows = _table_rows(pg_ready)
        assert [r["thscode"] for r in rows] == ["000001.SZ", "600519.SH"]
        first = rows[0]
        assert first["warn_type"] == "68714"
        assert first["warn_name"] == "竞价抢筹"
        assert first["warn_timestamp"] == WARN_TS
        assert first["bid_amount"] == pytest.approx(841.9768)
        assert first["bid_volume"] == 2559200
        assert first["explain"] == "-0.099"
        assert first["grade"] == "2"
        assert first["related_block"] is None
        assert all(r["source"] == "fuyao" for r in rows)
        ledger = _ledger(pg_ready)
        assert len(ledger) == 1
        assert ledger[0]["trade_date"] == TODAY
        assert ledger[0]["status"] == "ok"
        assert ledger[0]["rows"] == 2
        assert ledger[0]["source"] == "fuyao"
        detail = ledger[0]["detail"]
        assert f"date={TODAY}" in detail
        assert "mode=real_time" in detail
        assert "requests=42" in detail
        assert "rows_fetched=2" in detail
        assert "written=2" in detail
        assert "upstream_total=840" in detail

    def test_same_key_rerun_overwrites_without_adding_rows(self, pg_ready):
        first = FakeOpportunityAdapter([_row(bid_amount=1.0, grade="0")])
        fetch_auction_opportunity(adapter=first, now=NOW_AFTER_FINAL)
        second = FakeOpportunityAdapter([_row(bid_amount=2.5, grade="4")])
        result = fetch_auction_opportunity(adapter=second, now=NOW_AFTER_FINAL)
        assert result["rows"] == 1
        rows = _table_rows(pg_ready)
        assert len(rows) == 1  # 同键幂等覆盖，行数不变
        assert rows[0]["bid_amount"] == pytest.approx(2.5)
        assert rows[0]["grade"] == "4"

    def test_new_key_appends_and_never_deletes_old_rows(self, pg_ready):
        fetch_auction_opportunity(
            adapter=FakeOpportunityAdapter([_row()]), now=NOW_AFTER_FINAL
        )
        # 上游撤下旧键 + 出一条新键（不同 warn_timestamp）
        result = fetch_auction_opportunity(
            adapter=FakeOpportunityAdapter([_row(warn_ts=WARN_TS + 1000)]),
            now=NOW_AFTER_FINAL,
        )
        assert result["rows"] == 1
        rows = _table_rows(pg_ready)
        assert [r["warn_timestamp"] for r in rows] == [WARN_TS, WARN_TS + 1000]

    def test_duplicate_business_key_in_batch_is_counted(self, pg_ready):
        adapter = FakeOpportunityAdapter(
            [_row(bid_amount=1.0), _row(bid_amount=9.0)]
        )
        result = fetch_auction_opportunity(adapter=adapter, now=NOW_AFTER_FINAL)
        assert result["rows"] == 1
        assert result["rows_fetched"] == 2
        assert result["duplicates"] == 1
        rows = _table_rows(pg_ready)
        assert len(rows) == 1
        assert rows[0]["bid_amount"] == pytest.approx(9.0)  # last-wins
        ledger = _ledger(pg_ready)
        assert "duplicates=1" in ledger[0]["detail"]

    @pytest.mark.parametrize(
        "now",
        [NOW_BEFORE_FINAL, datetime(2026, 12, 20, 14, 0, tzinfo=TZ8)],
        ids=["before_final", "non_trading_day"],
    )
    def test_gate_planned_absent_without_request(self, pg_ready, now):
        adapter = FakeOpportunityAdapter([])
        result = fetch_auction_opportunity(adapter=adapter, now=now)
        assert result["status"] == "planned_absent"
        assert result["rows"] == 0
        assert adapter.calls == []  # 零请求
        assert _table_rows(pg_ready, result["trade_date"]) == []
        ledger = _ledger(pg_ready)
        assert len(ledger) == 1
        assert ledger[0]["status"] == "planned_absent"
        assert ledger[0]["rows"] == 0
        assert "planned_absent:" in ledger[0]["detail"]

    def test_adapter_failure_is_structured_error(self, pg_ready):
        adapter = FakeOpportunityAdapter(exc=FetchError("fuyao 500 boom"))
        result = fetch_auction_opportunity(adapter=adapter, now=NOW_AFTER_FINAL)
        assert result["status"] == "error"
        assert result["error_kind"] == "fetch_failed"
        assert result["rows"] == 0
        assert _table_rows(pg_ready) == []
        ledger = _ledger(pg_ready)
        assert ledger[0]["status"] == "error"
        assert ledger[0]["error_kind"] == "fetch_failed"

    def test_connection_failure_is_upstream_unreachable(self, pg_ready):
        cause = ConnectionResetError("Connection aborted")
        exc = FetchError("fuyao 连接失败")
        exc.__cause__ = cause
        adapter = FakeOpportunityAdapter(exc=exc)
        result = fetch_auction_opportunity(adapter=adapter, now=NOW_AFTER_FINAL)
        assert result["status"] == "error"
        assert result["error_kind"] == "upstream_unreachable"
        assert result.get("retry_advice")
        assert _ledger(pg_ready)[0]["error_kind"] == "upstream_unreachable"

    def test_business_key_missing_rejects_whole_batch(self, pg_ready):
        adapter = FakeOpportunityAdapter(
            [_row(), _row(thscode="000001.SZ", warn_timestamp=None)]
        )
        result = fetch_auction_opportunity(adapter=adapter, now=NOW_AFTER_FINAL)
        assert result["status"] == "error"
        assert result["error_kind"] == "fetch_failed"
        assert "整批拒绝" in result["error"]
        assert _table_rows(pg_ready) == []  # 整批拒绝：一行都不落
        ledger = _ledger(pg_ready)
        assert ledger[0]["status"] == "error"
        assert "batch_reject" in ledger[0]["detail"]

    def test_empty_rows_is_empty_not_failure(self, pg_ready):
        adapter = FakeOpportunityAdapter([])
        result = fetch_auction_opportunity(adapter=adapter, now=NOW_AFTER_FINAL)
        assert result["status"] == "ok"
        assert result["rows"] == 0
        assert result["empty_kind"] == "no_data_for_date"
        ledger = _ledger(pg_ready)
        assert ledger[0]["status"] == "empty"
        assert ledger[0]["error_kind"] == "no_data_for_date"


class TestUpsertAuctionOpportunityRows:
    def test_blank_rows_is_noop(self, pg_ready):
        conn = psycopg2.connect(pg_ready)
        try:
            assert upsert_auction_opportunity_rows(conn, []) == (0, 0)
            assert upsert_auction_opportunity_rows(conn, None) == (0, 0)
        finally:
            conn.close()

    def test_missing_business_key_raises(self, pg_ready):
        conn = psycopg2.connect(pg_ready)
        try:
            with pytest.raises(ValueError, match="业务键"):
                upsert_auction_opportunity_rows(conn, [_row(warn_type=None)])
        finally:
            conn.close()


class TestCloseSectionAuctionOpportunity:
    def test_close_section_lands_rows_and_ledger(self, pg_ready, capsys):
        fake = FakeBoardAdapter("fake")
        rc, out = _run(
            capsys, ["close", "--sections", "auction_opportunity"], adapters=[fake]
        )
        assert rc == 0
        assert out["failed_sections"] == []
        sec = out["sections"]["auction_opportunity"]
        assert sec["status"] == "ok"
        assert sec["rows"] == 1
        assert sec["source"] == "fake"
        assert sec["mode"] == "real_time"
        assert sec["requests"] == 1
        assert "disclosure" in sec
        assert fake.opportunity_calls == [TODAY]
        assert len(_table_rows(pg_ready)) == 1
        assert len(_ledger(pg_ready)) == 1

    def test_close_historical_date_rejected_without_request(self, pg_ready, capsys):
        fake = FakeBoardAdapter("fake")
        rc, out = _run(
            capsys,
            ["close", "--date", HISTORICAL_DAY, "--sections", "auction_opportunity"],
            adapters=[fake],
        )
        assert rc == 1
        sec = out["sections"]["auction_opportunity"]
        assert sec["status"] == "error"
        assert sec["error_kind"] == "unsupported"
        assert sec["detail"] == "realtime_section_no_backfill"
        assert fake.opportunity_calls == []  # 零请求
        assert _table_rows(pg_ready, HISTORICAL_DAY) == []
        ledger = _ledger(pg_ready)
        assert ledger[0]["trade_date"] == HISTORICAL_DAY
        assert ledger[0]["error_kind"] == "unsupported"

    def test_section_registration_contract(self):
        assert "auction_opportunity" in tools_board.ALL_SECTIONS
        assert "auction_opportunity" in tools_board.REALTIME_SECTIONS
        assert "auction_opportunity" not in tools_board.CORE_SECTIONS
        assert "auction_opportunity" not in tools_board.PLANNED_ABSENT_SECTIONS
        assert "auction_opportunity" in scheduler.CLOSE_SECTIONS
        assert (
            scheduler.CLOSE_SECTIONS.index("auction_snapshot")
            < scheduler.CLOSE_SECTIONS.index("auction_opportunity")
        )


class TestAuctionOpportunityCli:
    def test_cli_happy_path(self, pg_ready, monkeypatch, capsys):
        adapter = FakeOpportunityAdapter([_row()])
        monkeypatch.setattr(
            fuyao_opportunity_adapter,
            "FuyaoOpportunityAdapter",
            lambda *a, **k: adapter,
        )
        monkeypatch.setattr(tools_auction, "_local_now", lambda: NOW_AFTER_FINAL)
        monkeypatch.setattr(tools_auction, "is_trading_day", lambda day: True)
        rc = scheduler.main(["auction-opportunity"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["job"] == "auction-opportunity"
        assert out["status"] == "ok"
        assert out["mode"] == "real_time"
        assert out["requests"] == 42
        assert out["rows"] == 1
        assert len(_table_rows(pg_ready)) == 1

    def test_cli_planned_absent_exits_zero(self, pg_ready, monkeypatch, capsys):
        adapter = FakeOpportunityAdapter([_row()])
        monkeypatch.setattr(
            fuyao_opportunity_adapter,
            "FuyaoOpportunityAdapter",
            lambda *a, **k: adapter,
        )
        monkeypatch.setattr(tools_auction, "_local_now", lambda: NOW_BEFORE_FINAL)
        monkeypatch.setattr(tools_auction, "is_trading_day", lambda day: True)
        rc = scheduler.main(["auction-opportunity"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["status"] == "planned_absent"
        assert adapter.calls == []
        assert _table_rows(pg_ready) == []

    def test_cli_error_exits_one(self, pg_ready, monkeypatch, capsys):
        adapter = FakeOpportunityAdapter(exc=FetchError("boom"))
        monkeypatch.setattr(
            fuyao_opportunity_adapter,
            "FuyaoOpportunityAdapter",
            lambda *a, **k: adapter,
        )
        monkeypatch.setattr(tools_auction, "_local_now", lambda: NOW_AFTER_FINAL)
        monkeypatch.setattr(tools_auction, "is_trading_day", lambda day: True)
        rc = scheduler.main(["auction-opportunity"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"


def test_query_board_data_reads_auction_opportunity(pg_ready):
    conn = psycopg2.connect(pg_ready)
    try:
        assert upsert_auction_opportunity_rows(conn, [_row()]) == (1, 0)
    finally:
        conn.close()
    result = query_board_data(
        table="auction_opportunity", trade_date=TODAY, code="600519.SH"
    )
    assert result["status"] == "ok"
    assert result["table"] == "auction_opportunity"
    assert result["count"] == 1
    row = result["rows"][0]
    assert row["warn_type"] == "68713"
    assert row["warn_name"] == "竞价抢筹"
    assert row["grade"] == "2"
    assert row["trade_date"] == TODAY
    assert "id" not in row and "created_at" not in row
    miss = query_board_data(
        table="auction_opportunity", trade_date=TODAY, code="000001.SZ"
    )
    assert miss["status"] == "ok"
    assert miss["count"] == 0


# 历史回补（issue #360）：本地交易日历、断点续跑、未来日期拒收、熔断
HIST_DAY_A = "20260105"
HIST_DAY_B = "20260106"
TODAY_FIXED = "20261222"


def _patch_history_clock(monkeypatch, days=(HIST_DAY_A, HIST_DAY_B),
                         today=TODAY_FIXED):
    """把交易日历与"今天"钉死（不读墙钟）：只有 `days` 是交易日。"""
    from qstock_cli import tools_opportunity

    monkeypatch.setattr(tools_auction, "is_trading_day", lambda day: day in days)
    monkeypatch.setattr(tools_auction, "_local_now", lambda: NOW_AFTER_FINAL)
    monkeypatch.setattr(tools_opportunity, "today_str", lambda now=None: today)


class TestAuctionOpportunityBackfill:
    def test_backfill_lands_rows_and_ledger_per_day(
        self, pg_ready, monkeypatch, capsys
    ):
        adapter = FakeOpportunityAdapter(
            lambda day: [_row(trade_date=day)],
            as_callable=True, pages=48, total=958, mode="history",
        )
        monkeypatch.setattr(
            fuyao_opportunity_adapter, "FuyaoOpportunityAdapter",
            lambda *a, **k: adapter,
        )
        _patch_history_clock(monkeypatch)
        rc, out = _run(
            capsys, ["auction-opportunity", "--start", HIST_DAY_A, "--end", HIST_DAY_B]
        )
        assert rc == 0
        assert out["mode"] == "backfill"
        assert out["status"] == "ok"
        assert out["trading_days"] == 2
        assert out["processed_days"] == 2
        assert out["rows"] == 2
        assert out["requests"] == 96
        assert adapter.calls == [HIST_DAY_A, HIST_DAY_B]
        assert len(_table_rows(pg_ready, trade_date=HIST_DAY_A)) == 1
        assert len(_table_rows(pg_ready, trade_date=HIST_DAY_B)) == 1
        ledger = _ledger(pg_ready)
        assert {row["trade_date"] for row in ledger} == {HIST_DAY_A, HIST_DAY_B}
        assert all(row["status"] == "ok" for row in ledger)

    def test_backfill_skips_done_days_on_rerun(self, pg_ready, monkeypatch, capsys):
        adapter = FakeOpportunityAdapter(
            lambda day: [_row(trade_date=day)],
            as_callable=True, pages=48, total=958, mode="history",
        )
        monkeypatch.setattr(
            fuyao_opportunity_adapter, "FuyaoOpportunityAdapter",
            lambda *a, **k: adapter,
        )
        _patch_history_clock(monkeypatch)
        argv = ["auction-opportunity", "--start", HIST_DAY_A, "--end", HIST_DAY_B]
        _run(capsys, argv)
        adapter.calls.clear()
        rc, out = _run(capsys, argv)
        assert rc == 0
        assert out["skipped_day_count"] == 2
        assert out["processed_days"] == 0
        assert out["rows"] == 0
        assert adapter.calls == []

    def test_backfill_force_reruns_done_days(self, pg_ready, monkeypatch, capsys):
        adapter = FakeOpportunityAdapter(
            lambda day: [_row(trade_date=day)],
            as_callable=True, pages=48, total=958, mode="history",
        )
        monkeypatch.setattr(
            fuyao_opportunity_adapter, "FuyaoOpportunityAdapter",
            lambda *a, **k: adapter,
        )
        _patch_history_clock(monkeypatch)
        argv = [
            "auction-opportunity", "--start", HIST_DAY_A, "--end", HIST_DAY_B,
        ]
        _run(capsys, argv)
        adapter.calls.clear()
        rc, out = _run(capsys, argv + ["--force"])
        assert rc == 0
        assert out["skipped_day_count"] == 0
        assert adapter.calls == [HIST_DAY_A, HIST_DAY_B]
        # 业务键 upsert：重跑不产生重复行
        assert len(_table_rows(pg_ready, trade_date=HIST_DAY_A)) == 1

    def test_backfill_single_day_via_date_flag(self, pg_ready, monkeypatch, capsys):
        adapter = FakeOpportunityAdapter(
            lambda day: [_row(trade_date=day)],
            as_callable=True, pages=48, total=958, mode="history",
        )
        monkeypatch.setattr(
            fuyao_opportunity_adapter, "FuyaoOpportunityAdapter",
            lambda *a, **k: adapter,
        )
        _patch_history_clock(monkeypatch)
        rc, out = _run(capsys, ["auction-opportunity", "--date", HIST_DAY_A])
        assert rc == 0
        assert out["mode"] == "history"
        assert out["trading_days"] == 1
        assert adapter.calls == [HIST_DAY_A]
        assert len(_table_rows(pg_ready, trade_date=HIST_DAY_A)) == 1

    def test_backfill_non_trading_day_makes_no_request(
        self, pg_ready, monkeypatch, capsys
    ):
        adapter = FakeOpportunityAdapter([_row()])
        monkeypatch.setattr(
            fuyao_opportunity_adapter, "FuyaoOpportunityAdapter",
            lambda *a, **k: adapter,
        )
        # 该日不是交易日 → 日期轴里直接没有这一天
        _patch_history_clock(monkeypatch, days=(HIST_DAY_B,))
        rc, out = _run(capsys, ["auction-opportunity", "--date", HIST_DAY_A])
        assert rc == 0
        assert out["trading_days"] == 0
        assert adapter.calls == []
        assert _ledger(pg_ready) == []

    def test_backfill_rejects_future_end(self, pg_ready, monkeypatch, capsys):
        adapter = FakeOpportunityAdapter([_row()])
        monkeypatch.setattr(
            fuyao_opportunity_adapter, "FuyaoOpportunityAdapter",
            lambda *a, **k: adapter,
        )
        _patch_history_clock(monkeypatch, days=("20261231",), today="20261222")
        rc, out = _run(
            capsys, ["auction-opportunity", "--start", "20261231", "--end", "20261231"]
        )
        assert rc == 1
        assert out["status"] == "error"
        assert "未来日期" in out["error"]
        assert adapter.calls == []

    def test_backfill_requires_paired_start_end(self, pg_ready, capsys):
        rc, out = _run(capsys, ["auction-opportunity", "--start", HIST_DAY_A])
        assert rc == 1
        assert "--start 与 --end" in out["error"]

    def test_backfill_date_flag_and_range_are_exclusive(self, pg_ready, capsys):
        rc, out = _run(capsys, [
            "auction-opportunity", "--date", HIST_DAY_A, "--start", HIST_DAY_A,
            "--end", HIST_DAY_B,
        ])
        assert rc == 1
        assert "互斥" in out["error"]

    def test_backfill_daily_limited_stops_round(self, pg_ready, monkeypatch, capsys):
        adapter = FakeOpportunityAdapter(
            exc=FetchError("fuyao 今日额度已上限 daily_limited"),
        )
        monkeypatch.setattr(
            fuyao_opportunity_adapter, "FuyaoOpportunityAdapter",
            lambda *a, **k: adapter,
        )
        _patch_history_clock(monkeypatch)
        rc, out = _run(
            capsys, ["auction-opportunity", "--start", HIST_DAY_A, "--end", HIST_DAY_B]
        )
        assert rc == 1
        assert out["status"] == "error"
        assert out["failed_day_count"] == 1
        assert "daily_limited" in out["stopped_reason"]
        assert adapter.calls == [HIST_DAY_A]

    def test_backfill_consecutive_failures_breaker(self, pg_ready, monkeypatch, capsys):
        days = ("20260105", "20260106", "20260107", "20260108")
        adapter = FakeOpportunityAdapter(exc=FetchError("boom"))
        monkeypatch.setattr(
            fuyao_opportunity_adapter, "FuyaoOpportunityAdapter",
            lambda *a, **k: adapter,
        )
        _patch_history_clock(monkeypatch, days=days)
        rc, out = _run(
            capsys, ["auction-opportunity", "--start", days[0], "--end", days[-1]]
        )
        assert rc == 1
        assert out["failed_day_count"] == 3
        assert adapter.calls == list(days[:3])
        assert "熔断" in out["stopped_reason"]

    def test_derived_thscode_counted_in_output_and_ledger(
        self, pg_ready, monkeypatch, capsys
    ):
        """issue #374：thscode 由 ticker 推导的数量在 CLI 输出与台账 detail 披露。"""

        class DerivingAdapter(FakeOpportunityAdapter):
            def fetch_auction_opportunities(self, trade_date):
                out = super().fetch_auction_opportunities(trade_date)
                out["derived_thscode"] = 2
                return out

        adapter = DerivingAdapter(
            lambda day: [_row(trade_date=day)],
            as_callable=True, pages=48, total=958, mode="history",
        )
        monkeypatch.setattr(
            fuyao_opportunity_adapter, "FuyaoOpportunityAdapter",
            lambda *a, **k: adapter,
        )
        _patch_history_clock(monkeypatch)
        rc, out = _run(capsys, ["auction-opportunity", "--date", HIST_DAY_A])
        assert rc == 0
        assert out["derived_thscode"] == 2
        ledger = _ledger(pg_ready)
        assert any(
            "derived_thscode=2" in (row.get("detail") or "") for row in ledger
        )
