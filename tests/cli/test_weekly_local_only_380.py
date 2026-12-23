"""#380：周线 100% 本地自算（取消来源 B）与每日增量本地同步回归。"""

from datetime import datetime, timezone
import json

import psycopg2
import pytest

from qstock_cli import scheduler
from qstock_cli.weekly_qfq import (
    classify_daily_window,
    run_weekly_batch,
    run_weekly_refresh,
)


class _ForbidUpstreamWeeklyAdapter:
    name = "baostock"

    def __init__(self):
        self.calls = []

    def fetch_weekly_result(self, *args, **kwargs):
        self.calls.append(args)
        raise AssertionError("周线写链不得请求上游 frequency=w")


def _seed_daily(dsn, code, date, *, adjustflag=2, adjustment_status=None):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO stock_daily_qfq ("
                " stock_code, trade_date, open, high, low, close, preclose,"
                " volume, amount, adjustflag, turnover_rate, tradestatus,"
                " change_percent, is_st, source, value_origin,"
                " qfq_anchor_date, adjustment_status) VALUES ("
                " %s,%s,10,11,9,10.5,9.5,100,100, %s,1.0,1,0,NULL,"
                " 'baostock','upstream_qfq','20240112',%s)",
                (code, date, adjustflag, adjustment_status),
            )
        conn.commit()
    finally:
        conn.close()


def _weekly_codes(dsn):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT stock_code, value_origin FROM stock_weekly_qfq"
                " ORDER BY stock_code"
            )
            return cur.fetchall()
    finally:
        conn.close()


def test_mixed_stock_refresh_blocked_locally_zero_upstream(pg_test):
    _seed_daily(pg_test, "301116", "20240102", adjustflag=3)
    _seed_daily(pg_test, "301116", "20240105")
    _seed_daily(pg_test, "301116", "20240112")
    adapter = _ForbidUpstreamWeeklyAdapter()

    out = run_weekly_refresh(
        code="301116", start="20120101", end="20240112", reason="local only",
        adapters=[adapter], now=None,
    )
    assert out["status"] == "blocked", out
    assert out["ok"] is False
    assert out["error_kind"] == "mixed_isolated_no_weekly"
    assert out["requests"] == 0 and out["rows_written"] == 0
    assert adapter.calls == []
    assert _weekly_codes(pg_test) == []



def test_classify_mixed_source_mode_not_upstream(pg_test):
    _seed_daily(pg_test, "301116", "20240102", adjustflag=3)
    _seed_daily(pg_test, "301116", "20240105")
    conn = psycopg2.connect(pg_test)
    try:
        cls = classify_daily_window(conn, "301116", "20120101", "20240112")
    finally:
        conn.close()
    assert cls["state"] == "mixed_isolated"
    assert cls["source_mode"] is None


def test_batch_local_only_and_include_upstream_rejected(pg_test, capsys):
    _seed_daily(pg_test, "600519", "20240108")
    _seed_daily(pg_test, "600519", "20240112")
    _seed_daily(pg_test, "301116", "20240108", adjustflag=3)
    _seed_daily(pg_test, "301116", "20240112")
    adapter = _ForbidUpstreamWeeklyAdapter()

    local = run_weekly_batch(
        start="20120101", end="20240112", reason="batch local",
        include_upstream=False, adapters=[adapter], now=None,
    )
    assert local["status"] == "ok", local
    assert adapter.calls == []
    assert _weekly_codes(pg_test) == [("600519", "local_derived")]

    rejected = run_weekly_batch(
        start="20120101", end="20240112", reason="reject upstream",
        include_upstream=True, adapters=[adapter], now=None,
    )
    assert rejected["status"] == "error", rejected
    assert rejected["error_kind"] == "upstream_weekly_disabled"
    assert rejected["requests"] == 0
    assert _weekly_codes(pg_test) == [("600519", "local_derived")]

    before = _weekly_codes(pg_test)
    rc = scheduler.main([
        "qfq-refresh", "--frequency", "w", "--all-market", "--reason", "cli",
        "--include-upstream-weekly",
    ])
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 2, payload
    assert payload["error_kind"] == "upstream_weekly_disabled"
    assert _weekly_codes(pg_test) == before


def _seed_index_days(dsn, days, code="000300"):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            for d in days:
                cur.execute(
                    "INSERT INTO index_daily (index_code, trade_date, source)"
                    " VALUES (%s, %s, 'test') ON CONFLICT (index_code, trade_date)"
                    " DO NOTHING",
                    (code, d),
                )
        conn.commit()
    finally:
        conn.close()


def _seed_priced_daily(dsn, code, date, open_v, close_v, vol, preclose_v):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO stock_daily_qfq ("
                " stock_code, trade_date, open, high, low, close, preclose,"
                " volume, amount, adjustflag, turnover_rate, tradestatus,"
                " change_percent, is_st, source, value_origin,"
                " qfq_anchor_date, adjustment_status) VALUES ("
                " %s,%s,%s,%s,%s,%s,%s,%s,%s,2,1.0,1,0,NULL,"
                " 'baostock','upstream_qfq','20240112',NULL)",
                (code, date, open_v, max(open_v, close_v) + 1,
                 min(open_v, close_v) - 1, close_v, preclose_v,
                 vol, float(vol) * float(close_v)),
            )
        conn.commit()
    finally:
        conn.close()


def _sync(conn, target, history_changed=None, now=None):
    from qstock_cli.weekly_qfq import sync_weekly_after_daily_increment

    return sync_weekly_after_daily_increment(
        conn, target, history_changed_codes=history_changed or [], now=now,
    )


def test_sync_non_contiguous_week_and_missing_target_day(pg_test):
    # 合成非连续交易周：周一开、周二休、周三–周五开（用 index_daily 钉死交易日）
    trading_days = [
        "20240304", "20240306", "20240307", "20240308", "20240311",
        "20240318",  # 让 known_max 越过 3/15，证明 3/15（周五）休市
    ]
    _seed_index_days(pg_test, trading_days)
    # 再为第二周 3/11–3/14 落指数行（周五 3/15 不落表示休市），补充 3/15 之后的交易日
    _seed_index_days(pg_test, [
        "20240311", "20240312", "20240313", "20240314", "20240318",
    ])

    for d, op, cl, v in [
        ("20240304", 10, 10, 100),
        ("20240306", 12, 13, 200),
        ("20240307", 13, 14, 300),
        ("20240308", 14, 16, 400),
    ]:
        _seed_priced_daily(pg_test, "600519", d, op, cl, v, op)
        _seed_priced_daily(pg_test, "000002", d, op, cl, v, op)
    # 000002 缺目标日 20240308 的日线行
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM stock_daily_qfq WHERE stock_code='000002'"
                " AND trade_date='20240308'"
            )
        conn.commit()

        mon = _sync(conn, "20240304")
        assert mon["current_week"]["status"] == "skipped"
        assert mon["current_week"]["reason"] == "week_in_progress"
        assert _weekly_map_codes(pg_test, "600519") == {}

        thu = _sync(conn, "20240307")
        assert thu["current_week"]["status"] == "skipped"
        assert _weekly_map_codes(pg_test, "600519") == {}

        fri = _sync(conn, "20240308")
        assert fri["current_week"]["status"] == "ok", fri
        assert "000002" in fri["current_week"]["skipped_missing_target_day"]
        w1 = _weekly_map_codes(pg_test, "600519")
        assert list(w1) == ["20240308"]
        assert float(w1["20240308"]["open"]) == pytest.approx(10.0)
        assert float(w1["20240308"]["close"]) == pytest.approx(16.0)
        assert int(w1["20240308"]["volume"]) == 1000
        assert "000002" not in _all_weekly_codes(pg_test)
    finally:
        conn.close()

    # 第二周：周一~周四交易，周五 20240315 休市 → 周四即本周末交易日
    for d in ("20240311", "20240312", "20240313", "20240314"):
        _seed_priced_daily(pg_test, "600519", d, 20, 20, 50, 20)
    conn = psycopg2.connect(pg_test)
    try:
        wed = _sync(conn, "20240313")
        assert wed["current_week"]["status"] == "skipped"
        thu = _sync(conn, "20240314")
        assert thu["current_week"]["status"] == "ok", thu
        w = _weekly_map_codes(pg_test, "600519")
        assert "20240314" in w and w["20240314"]["volume"] == 200
    finally:
        conn.close()


def test_holiday_calendar_uncovered_year_skips_current_week(pg_test):
    _seed_priced_daily(pg_test, "600519", "20271228", 10, 10, 100, 10)
    conn = psycopg2.connect(pg_test)
    try:
        out = _sync(conn, "20271228")
    finally:
        conn.close()
    assert out["current_week"]["status"] == "skipped"
    assert out["current_week"]["reason"] == "holiday_calendar_uncovered"


def test_full_window_excludes_incomplete_end_week_keeps_stock_last_day(pg_test):
    from qstock_cli.weekly_qfq import derive_weekly_rows

    # index 覆盖到周五 20240112（周五为交易日，个股缺周五日线）
    _seed_index_days(pg_test, [
        "20240108", "20240109", "20240110", "20240111", "20240112",
    ])
    for d in ("20240108", "20240109", "20240110", "20240111"):
        _seed_priced_daily(pg_test, "600519", d, 10, 11, 100, 10)
    conn = psycopg2.connect(pg_test)
    try:
        mid = derive_weekly_rows(
            conn, "600519", start="20240108", end="20240110"
        )
        assert mid == [], mid
        full = derive_weekly_rows(
            conn, "600519", start="20240108", end="20240112"
        )
        assert [r["trade_date"] for r in full] == ["20240111"]
    finally:
        conn.close()


def test_event_reanchor_recomputes_prior_weeks_not_current_incomplete(pg_test):
    from qstock_cli.weekly_qfq import derive_weekly_rows

    _seed_index_days(pg_test, [
        "20240108", "20240109", "20240110", "20240111", "20240112",
        "20240115", "20240116", "20240117", "20240118", "20240119",
    ])
    for i, d in enumerate(("20240108", "20240109", "20240110", "20240111", "20240112")):
        _seed_priced_daily(pg_test, "600519", d, 10 + i, 10 + i, 100, 10 + i - 1)
    # 本周已处理日线：周一、周二在除权前（稍后缩放），周三 T 为事件日不缩放
    _seed_priced_daily(pg_test, "600519", "20240115", 14, 14, 100, 14)
    _seed_priced_daily(pg_test, "600519", "20240116", 14, 14, 100, 14)
    _seed_priced_daily(pg_test, "600519", "20240117", 7.2, 7.4, 120, 7.0)

    conn = psycopg2.connect(pg_test)
    try:
        first = _sync(conn, "20240112")
        assert first["current_week"]["status"] == "ok"
        before_close = float(_weekly_map_codes(pg_test, "600519")["20240112"]["close"])
        assert before_close == pytest.approx(14.0)

        # 模拟日线 ADR 0021 重锚：T=20240117 之前的 OHLC/preclose 乘 0.5，非价格字段不变
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE stock_daily_qfq SET open=open*0.5, high=high*0.5,"
                " low=low*0.5, close=close*0.5, preclose=preclose*0.5"
                " WHERE stock_code='600519' AND trade_date < '20240117'"
            )
        conn.commit()

        out = _sync(conn, "20240117", history_changed=["600519"])
        assert out["current_week"]["status"] == "skipped"
        stored = _weekly_map_codes(pg_test, "600519")
        assert list(stored) == ["20240112"], stored  # 本周未收周未写入
        assert float(stored["20240112"]["close"]) == pytest.approx(7.0)

        expected = {
            r["trade_date"]: r
            for r in derive_weekly_rows(
                conn, "600519", start="20120101", end="20240117"
            )
            if r["trade_date"] < "20240115"
        }
        for k, v in expected.items():
            for col in ("open", "high", "low", "close", "volume", "amount",
                        "turnover_rate", "change_percent"):
                assert float(stored[k][col]) == pytest.approx(float(v[col]), abs=1e-8)
        # 独立手算字面量（不只用 derive_weekly_rows 作 oracle）：缩放后 open=[5..7]
        bar = stored["20240112"]
        assert float(bar["open"]) == pytest.approx(5.0)
        assert float(bar["close"]) == pytest.approx(7.0)
        assert float(bar["high"]) == pytest.approx(7.5)
        assert float(bar["low"]) == pytest.approx(4.5)
        assert int(bar["volume"]) == 500
        assert float(bar["amount"]) == pytest.approx(6000.0)
        assert float(bar["turnover_rate"]) == pytest.approx(5.0)
        assert float(bar["change_percent"]) == pytest.approx((7.0 - 4.5) / 4.5 * 100.0)

        # 本周收完后直接聚合已处理好的日线，无需事件乘子
        _seed_priced_daily(pg_test, "600519", "20240118", 7.5, 7.6, 100, 7.4)
        _seed_priced_daily(pg_test, "600519", "20240119", 7.6, 7.8, 100, 7.6)
        done = _sync(conn, "20240119")
        assert done["current_week"]["status"] == "ok"
        w2 = _weekly_map_codes(pg_test, "600519")["20240119"]
        exp_w2 = [
            r for r in derive_weekly_rows(conn, "600519", start="20240115", end="20240119")
        ][0]
        assert float(w2["open"]) == pytest.approx(float(exp_w2["open"]))
        assert float(w2["close"]) == pytest.approx(float(exp_w2["close"]))
        assert int(w2["volume"]) == int(exp_w2["volume"])
    finally:
        conn.close()


def _weekly_map_codes(dsn, code):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date, open, high, low, close, volume, amount,"
                " turnover_rate, change_percent"
                " FROM stock_weekly_qfq"
                " WHERE stock_code=%s ORDER BY trade_date",
                (code,),
            )
            return {
                r[0]: {
                    "open": r[1], "high": r[2], "low": r[3], "close": r[4],
                    "volume": r[5], "amount": r[6], "turnover_rate": r[7],
                    "change_percent": r[8],
                }
                for r in cur.fetchall()
            }
    finally:
        conn.close()


def _all_weekly_codes(dsn):
    return {r[0] for r in _weekly_codes(dsn)}


def test_morning_stock_qfq_part_non_core_weekly_hook(pg_test, monkeypatch):
    from qstock_cli import tools_morning

    target = "20240112"  # 周五
    _seed_priced_daily(pg_test, "600519", "20240108", 10, 10, 100, 10)
    _seed_priced_daily(pg_test, "600519", target, 11, 11, 100, 10)

    fake_summary = {
        "status": "ok", "appended": 1, "new_initialized": 0,
        "expected_quarantined": 0, "applied_events": 0, "requests": 1,
        "failures": [], "history_changed_stock_codes": [],
        "days": [{"raw_status": "ok", "raw_rows": 1}],
    }
    monkeypatch.setattr(
        tools_morning, "run_daily_qfq_increment", lambda *a, **k: fake_summary
    )
    adapter = type("A", (), {"name": "fake"})()
    conn = psycopg2.connect(pg_test)
    try:
        _, qfq_part = tools_morning._stock_qfq_parts(conn, adapter, target)
        assert qfq_part["status"] == "ok"
        assert qfq_part["weekly_local_derived"]["status"] == "ok"
        assert target in _weekly_map_codes(pg_test, "600519")

        # 周线段抛异常不影响 morning 核心 part，也不破坏共享 conn 事务状态
        import qstock_cli.weekly_qfq as wq

        def _boom(*a, **k):
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM table_that_does_not_exist")

        monkeypatch.setattr(wq, "sync_weekly_after_daily_increment", _boom)
        _, qfq_part2 = tools_morning._stock_qfq_parts(conn, adapter, target)
        assert qfq_part2["status"] == "ok"
        assert qfq_part2["weekly_local_derived"]["status"] == "error"
        log_conn = psycopg2.connect(pg_test)
        try:
            with log_conn.cursor() as cur:
                cur.execute(
                    "SELECT count(*) FROM collection_log"
                    " WHERE section='stock_weekly_qfq' AND status='error'"
                    " AND error_kind='weekly_local_sync_failed'"
                )
                assert cur.fetchone()[0] >= 1
        finally:
            log_conn.close()
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            assert cur.fetchone()[0] == 1
    finally:
        conn.close()


def test_end_week_friday_weekend_never_false_uncovered(pg_test):
    # 2027-01-01 与 2015-01-09 均为周五：周六/周日恒休，不应报 holiday_calendar_uncovered
    from datetime import timezone
    for fri, fake_now in (
        ("20270101", datetime(2027, 1, 1, 20, 0, tzinfo=timezone.utc)),
        ("20150109", None),
    ):
        _seed_priced_daily(pg_test, "600519", fri, 10, 10, 100, 10)
        conn = psycopg2.connect(pg_test)
        try:
            out = _sync(conn, fri, now=fake_now)
        finally:
            conn.close()
        assert out["current_week"]["status"] == "ok", (fri, out)
        assert fri in _weekly_map_codes(pg_test, "600519")
        conn = psycopg2.connect(pg_test)
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM stock_weekly_qfq WHERE trade_date=%s", (fri,))
            conn.commit()
        finally:
            conn.close()


def test_index_gap_day_with_stock_daily_rows_still_counts_as_trading(pg_test):
    # index_daily 缺周五 20240315（有 3/18 使 known_max 越过周五），但个股日线周五有行 → 周四不得落本周
    _seed_index_days(pg_test, [
        "20240311", "20240312", "20240313", "20240314", "20240318",
    ])
    for d in ("20240311", "20240312", "20240313", "20240314", "20240315"):
        _seed_priced_daily(pg_test, "600519", d, 10, 10, 100, 10)
    conn = psycopg2.connect(pg_test)
    try:
        thu = _sync(conn, "20240314")
    finally:
        conn.close()
    assert thu["current_week"]["status"] == "skipped", thu
    assert thu["current_week"]["reason"] == "week_in_progress"
    assert _weekly_map_codes(pg_test, "600519") == {}


def test_stale_current_week_bar_deleted_when_week_incomplete(pg_test):
    _seed_index_days(pg_test, ["20240304", "20240305", "20240306"])
    _seed_priced_daily(pg_test, "600519", "20240304", 10, 10, 100, 10)
    _seed_priced_daily(pg_test, "600519", "20240306", 9, 9, 100, 10)
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO stock_weekly_qfq (stock_code, trade_date, open, high,"
                " low, close, volume, amount, adjustflag, source, value_origin)"
                " VALUES ('600519', '20240306', 1, 1, 1, 1, 1, 1, 2,"
                " 'local_derived', 'local_derived')"
            )
        conn.commit()
        out = _sync(conn, "20240306", history_changed=["600519"])
        assert out["current_week"]["status"] == "skipped"
        assert out["current_week"].get("deleted_stale_rows") == 1, out["current_week"]
        assert _weekly_map_codes(pg_test, "600519") == {}
    finally:
        conn.close()


def test_missing_target_includes_stock_with_zero_rows_this_week(pg_test):
    _seed_index_days(pg_test, [
        "20240226", "20240304", "20240306", "20240308",
    ])
    _seed_priced_daily(pg_test, "600519", "20240308", 10, 10, 100, 10)
    # 000003 本周 0 行，仅有更早历史日线
    _seed_priced_daily(pg_test, "000003", "20240226", 10, 10, 100, 10)
    conn = psycopg2.connect(pg_test)
    try:
        out = _sync(conn, "20240308")
    finally:
        conn.close()
    assert "000003" in out["current_week"]["skipped_missing_target_day"], out["current_week"]


def test_per_stock_failure_propagates_status_and_error_ledger(pg_test, monkeypatch):
    import qstock_cli.weekly_qfq as wq

    _seed_priced_daily(pg_test, "600519", "20240112", 10, 10, 100, 10)
    _seed_priced_daily(pg_test, "000001", "20240112", 10, 10, 100, 10)
    orig = wq.derive_weekly_for_stock

    def flaky(conn, code, *args, **kwargs):
        if code == "000001":
            raise RuntimeError("simulated write failure")
        return orig(conn, code, *args, **kwargs)

    monkeypatch.setattr(wq, "derive_weekly_for_stock", flaky)
    conn = psycopg2.connect(pg_test)
    try:
        out = _sync(conn, "20240112")
    finally:
        conn.close()
    assert out["status"] == "partial_error", out
    assert out["failures"], out
    lconn = psycopg2.connect(pg_test)
    try:
        with lconn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM collection_log"
                " WHERE section='stock_weekly_qfq' AND status='error'"
                " AND detail LIKE 'weekly_local_increment%'"
            )
            assert cur.fetchone()[0] >= 1
    finally:
        lconn.close()


def test_out_of_order_historical_target_preserves_valid_week_rows(pg_test):
    # 库里本周日线已完整到周五 20261218，周线也已生成；再用周三 20261216 回补增量不得删行
    days = ["20261214", "20261215", "20261216", "20261217", "20261218"]
    _seed_index_days(pg_test, days + ["20261221"])
    for d in days:
        _seed_priced_daily(pg_test, "600519", d, 10, 12, 100, 10)
        _seed_priced_daily(pg_test, "000001", d, 20, 22, 100, 20)
    conn = psycopg2.connect(pg_test)
    try:
        first = _sync(conn, "20261218")
        assert first["current_week"]["status"] == "ok"
        snap_600519 = _weekly_map_codes(pg_test, "600519")
        snap_000001 = _weekly_map_codes(pg_test, "000001")
        assert sorted(snap_600519) == ["20261218"]
        assert sorted(snap_000001) == ["20261218"]

        # 乱序回补：history_changed 只含 600519
        out = _sync(conn, "20261216", history_changed=["600519"])
        assert out["current_week"]["status"] == "skipped", out["current_week"]
        assert out["current_week"]["reason"] == "week_in_progress"
        assert out["current_week"]["deleted_stale_rows"] == 0
        assert _weekly_map_codes(pg_test, "600519") == snap_600519
        assert _weekly_map_codes(pg_test, "000001") == snap_000001

        # history_changed 为空也不误删且不改数值
        out2 = _sync(conn, "20261216")
        assert out2["current_week"]["deleted_stale_rows"] == 0
        assert _weekly_map_codes(pg_test, "600519") == snap_600519
        assert _weekly_map_codes(pg_test, "000001") == snap_000001
    finally:
        conn.close()


def test_surgical_cleanup_only_scope_codes_and_not_after_target(pg_test):
    # 真正周中（库里日线只有周一~周三）：只清 history_changed 内且 <= target 的行
    days = ["20240304", "20240305", "20240306"]
    _seed_index_days(pg_test, days + ["20240307", "20240308"])
    for d in days:
        _seed_priced_daily(pg_test, "600519", d, 10, 10, 100, 10)
        _seed_priced_daily(pg_test, "000001", d, 20, 20, 100, 20)
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            for code, td in (
                ("600519", "20240306"),  # A 在 scope 内、<= target → 清
                ("600519", "20240308"),  # A 但 > target → 保留
                ("000001", "20240306"),  # B 不在 scope 内 → 保留
            ):
                cur.execute(
                    "INSERT INTO stock_weekly_qfq (stock_code, trade_date, open,"
                    " high, low, close, volume, amount, adjustflag, source,"
                    " value_origin) VALUES (%s,%s,1,1,1,1,1,1,2,"
                    " 'local_derived','local_derived')",
                    (code, td),
                )
        conn.commit()
        out = _sync(conn, "20240306", history_changed=["600519"])
        assert out["current_week"]["status"] == "skipped"
        assert out["current_week"]["deleted_stale_rows"] == 1, out["current_week"]
        a_dates = sorted(_weekly_map_codes(pg_test, "600519"))
        b_dates = sorted(_weekly_map_codes(pg_test, "000001"))
        assert a_dates == ["20240308"], a_dates
        assert b_dates == ["20240306"], b_dates
    finally:
        conn.close()
