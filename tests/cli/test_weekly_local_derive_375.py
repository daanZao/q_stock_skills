"""#375：周线来源 A 本地聚合口径与边界修复回归。

覆盖接缝：
- `derive_weekly_rows` / `derive_weekly_for_stock`：部分 NULL 换手率口径、
  周中 `start` 默认按完整自然周输入聚合；
- `recompute_weekly_from_daily` / `run_weekly_refresh`：默认参数下跨周中点
  重算产出与全窗一致的完整周；
- 窄 `start` 下分类窗口仍从 `20120101` 起，`qfq_anchor_date` 取窗口日线最大锚；
- `run_weekly_refresh` / `run_weekly_catchup` 的 `--resume` 工件身份校验。
"""

from datetime import datetime, timedelta, timezone
import json

import psycopg2
import pytest

from qstock_cli.weekly_qfq import (
    derive_weekly_for_stock,
    derive_weekly_rows,
    recompute_weekly_from_daily,
    run_weekly_catchup,
    run_weekly_refresh,
)

TZ8 = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 22, 20, 0, tzinfo=TZ8)


class _NoUpstreamAdapter:
    name = "baostock"

    def fetch_weekly_result(self, *args, **kwargs):
        raise AssertionError("干净票来源 A 不得请求上游周线")


def _daily_row(date, open=10.0, high=11.0, low=9.0,
               close=10.5, preclose=9.5, volume=100, amount=100.0,
               turnover_rate=1.0, *, code="600519", tradestatus=1,
               adjustflag=2, anchor="20240105", adjustment_status=None):
    return (
        code, date, open, high, low, close, preclose, volume, amount,
        adjustflag, turnover_rate, tradestatus, 0.0, None, "baostock",
        "upstream_qfq", anchor, adjustment_status,
    )


def _seed_daily(dsn, rows):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO stock_daily_qfq ("
                " stock_code, trade_date, open, high, low, close, preclose,"
                " volume, amount, adjustflag, turnover_rate, tradestatus,"
                " change_percent, is_st, source, value_origin,"
                " qfq_anchor_date, adjustment_status) VALUES ("
                + ",".join(["%s"] * 18) + ")",
                rows,
            )
        conn.commit()
    finally:
        conn.close()


def _weekly_map(dsn, code="600519"):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date, open, high, low, close, volume, amount,"
                " turnover_rate, change_percent, qfq_anchor_date"
                " FROM stock_weekly_qfq WHERE stock_code=%s ORDER BY trade_date",
                (code,),
            )
            cols = [d.name for d in cur.description]
            return {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}
    finally:
        conn.close()


def _assert_bar_equal(actual, expected):
    for field in ("open", "high", "low", "close", "volume", "amount"):
        assert float(actual[field]) == pytest.approx(
            float(expected[field]), abs=1e-9
        ), (field, actual, expected)
    assert float(actual["change_percent"]) == pytest.approx(
        float(expected["change_percent"]), abs=1e-9
    )


def test_turnover_partial_null_sums_non_null_and_all_null_or_zero_volume(pg_test):
    rows = [
        # 第 1 周：部分交易日停牌 turn=NULL、其余交易日有值 → 对非 NULL 求和 3.0
        _daily_row("20240304", turnover_rate=1.0, volume=100),
        _daily_row("20240305", turnover_rate=None, volume=0, tradestatus=0),
        _daily_row("20240306", turnover_rate=2.0, volume=200),
        # 第 2 周：整周零量停牌 → turnover_rate = 0
        _daily_row("20240311", turnover_rate=None, volume=0, tradestatus=0),
        _daily_row("20240312", turnover_rate=None, volume=0, tradestatus=0),
        # 第 3 周：有成交量但全部日 turn=NULL → sum 为 NULL
        _daily_row("20240318", turnover_rate=None, volume=100),
        _daily_row("20240319", turnover_rate=None, volume=100),
    ]
    _seed_daily(pg_test, rows)

    conn = psycopg2.connect(pg_test)
    try:
        read_rows = derive_weekly_rows(
            conn, "600519", start="20240301", end="20240322"
        )
        written = derive_weekly_for_stock(
            conn, "600519", start="20240301", end="20240322"
        )
    finally:
        conn.close()

    assert float(read_rows[0]["turnover_rate"]) == pytest.approx(3.0)
    assert float(read_rows[1]["turnover_rate"]) == pytest.approx(0.0)
    assert read_rows[2]["turnover_rate"] is None
    assert written["status"] == "ok"
    stored = _weekly_map(pg_test)
    assert float(stored["20240306"]["turnover_rate"]) == pytest.approx(3.0)
    assert float(stored["20240312"]["turnover_rate"]) == pytest.approx(0.0)
    assert stored["20240319"]["turnover_rate"] is None


def test_midweek_start_produces_full_week_across_public_seams(pg_test):
    specs = [
        ("20240108", 30.0, 31.0, 29.0, 30.5, 28.0, 10, 10.0, 0.1),
        ("20240109", 30.5, 32.0, 30.0, 31.0, 30.5, 20, 20.0, 0.2),
        ("20240110", 31.0, 31.5, 30.8, 31.2, 31.0, 30, 30.0, 0.3),
        ("20240111", 31.2, 32.5, 31.0, 32.0, 31.2, 40, 40.0, 0.4),
        ("20240112", 32.0, 33.0, 31.8, 32.5, 32.0, 50, 50.0, 0.5),
        ("20240115", 40.0, 41.0, 39.0, 40.5, 38.0, 100, 100.0, 1.0),
        ("20240116", 40.5, 42.0, 40.0, 41.0, 40.5, 200, 200.0, 2.0),
        ("20240117", 41.0, 43.0, 41.0, 42.0, 41.0, 300, 300.0, 3.0),
    ]
    _seed_daily(pg_test, [_daily_row(*s) for s in specs])

    conn = psycopg2.connect(pg_test)
    try:
        full = {
            r["trade_date"]: r
            for r in derive_weekly_rows(
                conn, "600519", start="20240108", end="20240119"
            )
        }
        narrow_read = derive_weekly_rows(
            conn, "600519", start="20240110", end="20240119"
        )
        assert [r["trade_date"] for r in narrow_read] == [
            "20240112", "20240117",
        ]
        for row in narrow_read:
            _assert_bar_equal(row, full[row["trade_date"]])

        one = derive_weekly_for_stock(
            conn, "600519", start="20240110", end="20240119"
        )
        assert one["status"] == "ok", one
        stored = _weekly_map(pg_test)
        assert sorted(stored) == ["20240112", "20240117"]
        for td, expected in full.items():
            _assert_bar_equal(stored[td], expected)

        batch = recompute_weekly_from_daily(
            conn, codes=["600519"], start="20240110", end="20240119", now=NOW,
        )
        assert batch["status"] == "ok", batch
        stored = _weekly_map(pg_test)
        for td, expected in full.items():
            _assert_bar_equal(stored[td], expected)
    finally:
        conn.close()

    refreshed = run_weekly_refresh(
        code="600519", start="20240110", end="20240119",
        reason="narrow start regression", adapters=[_NoUpstreamAdapter()],
        now=NOW,
    )
    assert refreshed["status"] == "ok", refreshed
    stored = _weekly_map(pg_test)
    assert sorted(stored) == ["20240112", "20240117"]
    for td, expected in full.items():
        _assert_bar_equal(stored[td], expected)


def test_narrow_start_classification_uses_full_window(pg_test):
    mixed = "301116"
    _seed_daily(pg_test, [
        _daily_row("20240102", code=mixed, adjustflag=3),
        _daily_row("20240108", code=mixed, adjustflag=2),
        _daily_row("20240109", code=mixed, adjustflag=2),
        _daily_row("20240110", code=mixed, adjustflag=2),
    ])
    pending = "000001"
    _seed_daily(pg_test, [
        _daily_row("20240102", code=pending, adjustment_status="reanchor_pending"),
        _daily_row("20240108", code=pending),
        _daily_row("20240109", code=pending),
        _daily_row("20240110", code=pending),
    ])

    conn = psycopg2.connect(pg_test)
    try:
        mixed_out = derive_weekly_for_stock(
            conn, mixed, start="20240110", end="20240110"
        )
        assert mixed_out["ok"] is False, mixed_out
        assert mixed_out["error_kind"] == "mixed_isolated_source_b_required"

        pending_out = derive_weekly_for_stock(
            conn, pending, start="20240110", end="20240110"
        )
        assert pending_out["ok"] is False, pending_out
        assert pending_out["error_kind"] == "pending_blocked"

        batch = recompute_weekly_from_daily(
            conn, codes=[mixed], start="20240110", end="20240110",
            classify_start="20240101", now=NOW,
        )
        assert batch["classified"]["mixed_isolated"] == 1, batch
    finally:
        conn.close()

    assert _weekly_map(pg_test, mixed) == {}
    assert _weekly_map(pg_test, pending) == {}


def test_weekly_anchor_uses_window_max_anchor(pg_test):
    _seed_daily(pg_test, [
        _daily_row("20240102", anchor="20240105"),
        _daily_row("20240105", anchor="20240105"),
        _daily_row("20240108", anchor="20240112"),
        _daily_row("20240112", anchor="20240112"),
    ])
    conn = psycopg2.connect(pg_test)
    try:
        read_rows = derive_weekly_rows(
            conn, "600519", start="20240101", end="20240112"
        )
        out = derive_weekly_for_stock(
            conn, "600519", start="20240101", end="20240112"
        )
    finally:
        conn.close()

    assert [r["qfq_anchor_date"] for r in read_rows] == [
        "20240112", "20240112",
    ]
    assert out["qfq_anchor_date"] == "20240112"
    stored = _weekly_map(pg_test)
    assert {r["qfq_anchor_date"] for r in stored.values()} == {"20240112"}


def test_weekly_refresh_resume_validates_artifact_identity(pg_test, tmp_path):
    _seed_daily(pg_test, [
        _daily_row("20240102", code="600519"),
        _daily_row("20240105", code="600519"),
        _daily_row("20240102", code="000001"),
        _daily_row("20240105", code="000001"),
    ])
    report_dir = tmp_path / "weekly-refresh"
    first = run_weekly_refresh(
        code="600519", start="20120101", end="20240105", reason="first",
        report_dir=str(report_dir), adapters=[_NoUpstreamAdapter()], now=NOW,
    )
    assert first["status"] == "ok", first

    wrong_code = run_weekly_refresh(
        code="000001", resume=True, report_dir=str(report_dir),
        adapters=[_NoUpstreamAdapter()], now=NOW,
    )
    assert wrong_code["status"] == "error", wrong_code
    assert wrong_code["error_kind"] == "resume_conflict"
    assert wrong_code["requests"] == 0

    wrong_end = run_weekly_refresh(
        code="600519", end="20240112", resume=True,
        report_dir=str(report_dir), adapters=[_NoUpstreamAdapter()], now=NOW,
    )
    assert wrong_end["error_kind"] == "resume_conflict", wrong_end

    summary_path = report_dir / "summary.json"
    original_summary = json.loads(summary_path.read_text(encoding="utf-8"))
    summary_path.write_text(
        json.dumps({**original_summary, "frequency": "d"}), encoding="utf-8"
    )
    wrong_freq = run_weekly_refresh(
        code="", resume=True, report_dir=str(report_dir),
        adapters=[_NoUpstreamAdapter()], now=NOW,
    )
    assert wrong_freq["status"] == "error", wrong_freq
    assert wrong_freq["error_kind"] == "resume_conflict"
    assert wrong_freq["requests"] == 0

    summary_path.write_text(
        json.dumps(original_summary), encoding="utf-8"
    )
    resumed_cli_style = run_weekly_refresh(
        code="", start="20120101", resume=True, report_dir=str(report_dir),
        adapters=[_NoUpstreamAdapter()], now=NOW,
    )
    assert resumed_cli_style["status"] == "ok", resumed_cli_style
    assert resumed_cli_style["resumed"] is True
    assert resumed_cli_style["requests"] == 0


def test_weekly_catchup_resume_does_not_reuse_other_codes_summary(
    pg_test, tmp_path,
):
    _seed_daily(pg_test, [
        _daily_row("20240102", code="600519"),
        _daily_row("20240105", code="600519"),
        _daily_row("20240102", code="000001"),
        _daily_row("20240105", code="000001"),
    ])
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps({
        "schema_version": 2, "status": "ok", "baseline_date": "20240101",
        "source": {},
    }), encoding="utf-8")
    report_dir = tmp_path / "weekly-catchup"
    first = run_weekly_catchup(
        end="20240105", restore_baseline=str(baseline),
        report_dir=str(report_dir), codes=["600519"], now=NOW,
    )
    assert first["status"] == "ok", first
    assert _weekly_map(pg_test, "000001") == {}
    other = run_weekly_catchup(
        end="20240105", restore_baseline=str(baseline),
        report_dir=str(report_dir), codes=["000001"], resume=True, now=NOW,
    )
    assert other["status"] == "ok", other
    assert _weekly_map(pg_test, "000001") != {}


def test_non_monotonic_anchor_summary_matches_rows(pg_test):
    _seed_daily(pg_test, [
        _daily_row("20240102", anchor="20240120"),
        _daily_row("20240108", anchor="20240105"),
        _daily_row("20240109", anchor="20240105"),
        _daily_row("20240110", anchor="20240105"),
    ])
    conn = psycopg2.connect(pg_test)
    try:
        out = derive_weekly_for_stock(
            conn, "600519", start="20240110", end="20240110"
        )
    finally:
        conn.close()
    assert out["status"] == "ok", out
    stored = _weekly_map(pg_test)
    row_anchor = stored["20240110"]["qfq_anchor_date"]
    assert out["qfq_anchor_date"] == row_anchor == "20240105"


def test_resume_explicit_default_start_checked_and_real_cli(pg_test, tmp_path, capsys):
    from qstock_cli import scheduler

    _seed_daily(pg_test, [
        _daily_row("20240108"), _daily_row("20240109"), _daily_row("20240110"),
    ])
    report_dir = tmp_path / "narrow-weekly"
    first = run_weekly_refresh(
        code="600519", start="20240110", end="20240112", reason="narrow",
        report_dir=str(report_dir), adapters=[_NoUpstreamAdapter()], now=NOW,
    )
    assert first["status"] == "ok", first

    api_mismatch = run_weekly_refresh(
        code="600519", start="20120101", resume=True,
        report_dir=str(report_dir), adapters=[_NoUpstreamAdapter()], now=NOW,
    )
    assert api_mismatch["status"] == "error", api_mismatch
    assert api_mismatch["error_kind"] == "resume_conflict"

    cli_rc = scheduler.main([
        "qfq-refresh", "--frequency", "w", "--resume",
        "--report-dir", str(report_dir),
    ])
    cli_out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert cli_rc == 0, cli_out
    assert cli_out["resumed"] is True and cli_out["requests"] == 0

    summary_path = report_dir / "summary.json"
    stored = json.loads(summary_path.read_text(encoding="utf-8"))
    summary_path.write_text(
        json.dumps({**stored, "frequency": "d"}), encoding="utf-8"
    )
    bad_rc = scheduler.main([
        "qfq-refresh", "--frequency", "w", "--resume",
        "--report-dir", str(report_dir),
    ])
    bad_out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert bad_rc == 1 and bad_out["error_kind"] == "resume_conflict", bad_out


def test_narrow_slice_without_daily_rows_keeps_no_daily_rows(pg_test):
    _seed_daily(pg_test, [
        _daily_row("20240102"), _daily_row("20240105"),
    ])
    conn = psycopg2.connect(pg_test)
    try:
        out = derive_weekly_for_stock(
            conn, "600519", start="20240110", end="20240112"
        )
    finally:
        conn.close()
    assert out["ok"] is False, out
    assert out["error_kind"] == "no_daily_rows"
    assert _weekly_map(pg_test) == {}
