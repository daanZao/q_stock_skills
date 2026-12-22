"""#367（T6，spec #354）：覆盖/对账/恢复基线/备份/重置/交付对新频率的归属。

红线：零真实 baostock 请求（fake 适配器）、只用隔离任务测试库
`qstock_test_354_367`（不触 `qstock_prod` / `qstock_test_qfq`）。
"""

import gzip
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import psycopg2
import pytest

from qstock_cli import scheduler
from qstock_cli.direct_delivery import (
    NOT_INCLUDED_FREQUENCIES,
    _FAMILIES,
    frequency_delivery_scope,
    run_direct_export,
)
from qstock_cli.qfq_backup import backup_frequency, restore_qfq
from qstock_cli.qfq_reconcile import reconcile_frequency_scope, reconcile_qfq_event
from qstock_cli.qfq_restore_baseline import FREQUENCY_NOT_SUPPORTED, frequency_scope
from qstock_cli.tools_coverage import (
    ALL_COVERAGE_SECTIONS,
    COVERAGE_SECTIONS,
    FREQUENCY_COVERAGE_SECTIONS,
    expected_weekly_weeks,
    minute60_bar_completeness,
    verify_history_coverage,
    weekly_row_completeness,
)
from qstock_cli.weekly_qfq import run_weekly_refresh
from tests.cli.qfq_workbench import (
    END,
    MINUTE60_START,
    NOW,
    FakeQfqAdapter,
    minute60_payload,
    run_backfill,
)

TZ8 = timezone(timedelta(hours=8))
T0 = datetime(2026, 11, 20, 20, 0, tzinfo=TZ8)
RESET_SQL = Path("scripts/qfq_production_reset.sql")


def _exec(dsn, sql, args=()):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


def _fetch(dsn, sql, args=()):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall()
    finally:
        conn.close()


def _insert_stock(dsn, code="600519"):
    _exec(
        dsn,
        "INSERT INTO stock_list (stock_code, stock_name, source)"
        " VALUES (%s, '测试股', 'fake') ON CONFLICT (stock_code) DO NOTHING",
        (code,),
    )


def _seed_minute60_qfq(dsn, code="600519", counts=None):
    """counts: dict day -> bars；每根 bar_time 17 位。"""
    counts = counts or {}
    suffixes = ("103000000", "113000000", "140000000", "150000000")
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            for day, n in counts.items():
                for suffix in suffixes[:n]:
                    cur.execute(
                        "INSERT INTO stock_minute60_qfq (stock_code, trade_date,"
                        " bar_time, open, high, low, close, preclose, volume,"
                        " amount, adjustflag, source, value_origin)"
                        " VALUES (%s,%s,%s,0,0,0,0,NULL,0,0,2,'baostock',"
                        " 'raw_identity')",
                        (code, day, day + suffix),
                    )
        conn.commit()
    finally:
        conn.close()


def _seed_weekly(dsn, code, rows):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            for row in rows:
                cur.execute(
                    "INSERT INTO stock_weekly_qfq (stock_code, trade_date, open,"
                    " high, low, close, volume, amount, adjustflag,"
                    " turnover_rate, change_percent, source, value_origin,"
                    " adjustment_status)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        code, row["date"], row.get("open", 1.0),
                        row.get("high", 1.0), row.get("low", 1.0),
                        row.get("close", 1.0), row.get("volume", 0),
                        row.get("amount", 0.0), row.get("adjustflag", 2),
                        row.get("turnover_rate", 0.0),
                        row.get("change_percent", 0.0),
                        row.get("source", "local_derived"),
                        row.get("value_origin", "local_derived"),
                        row.get("adjustment_status"),
                    ),
                )
        conn.commit()
    finally:
        conn.close()


def _seed_daily(dsn, rows):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            for row in rows:
                cur.execute(
                    "INSERT INTO stock_daily_qfq (stock_code, trade_date, open,"
                    " high, low, close, preclose, volume, amount, adjustflag,"
                    " turnover_rate, tradestatus, change_percent, is_st,"
                    " source, value_origin, qfq_anchor_date,"
                    " adjustment_status)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,"
                    " %s,%s,%s)",
                    (
                        row["code"], row["date"], row.get("open"),
                        row.get("high"), row.get("low"), row.get("close"),
                        row.get("preclose"), row.get("volume"),
                        row.get("amount"), row.get("adjustflag", 2),
                        row.get("turnover_rate"), row.get("tradestatus", 1),
                        row.get("change_percent", 0.0), row.get("is_st"),
                        row.get("source", "baostock"),
                        row.get("value_origin", "upstream_qfq"),
                        row.get("anchor", "20240105"),
                        row.get("adjustment_status"),
                    ),
                )
        conn.commit()
    finally:
        conn.close()


def _clean_week_rows(code="600519"):
    return [
        dict(code=code, date="20240102", open=10.0, high=10.8, low=9.8,
             close=10.5, preclose=9.5, volume=100, amount=100.25,
             turnover_rate=1.25),
        dict(code=code, date="20240105", open=11.2, high=12.0, low=11.1,
             close=11.8, preclose=11.2, volume=300, amount=300.0,
             turnover_rate=1.0),
        dict(code=code, date="20240129", open=20.0, high=21.0, low=19.5,
             close=20.5, preclose=20.0, volume=10, amount=10.0,
             turnover_rate=0.5),
        dict(code=code, date="20240201", open=21.2, high=22.5, low=21.0,
             close=22.0, preclose=21.2, volume=40, amount=40.0,
             turnover_rate=0.5),
    ]


def _seed_three_state_stocks(dsn):
    daily = _clean_week_rows("600519")
    daily.append(dict(
        code="301116", date="20240105", open=9.0, high=9.5, low=8.8,
        close=9.5, preclose=9.0, volume=10, amount=10.0, adjustflag=3,
        anchor=None,
    ))
    daily.append(dict(
        code="000001", date="20240105", open=9.5, high=9.5, low=9.5,
        close=9.5, preclose=9.0, volume=5, amount=5.0,
        adjustment_status="reanchor_pending",
    ))
    _seed_daily(dsn, daily)


class _RecordingWeeklyAdapter:
    name = "baostock"

    def __init__(self, responses=None, *, lease_required=False,
                 fail=None):
        self.responses = dict(responses or {})
        self.lease_required = lease_required
        self.fail = fail
        self.calls = []
        self.lease_state = None

    def fetch_weekly_result(self, stock_code, start, end):
        self.calls.append((stock_code, start, end))
        if self.lease_required:
            from qstock_core.runtime.baostock_lease import BaostockLease

            self.lease_state = BaostockLease().require(auto=True)
        if self.fail:
            raise self.fail
        return self.responses[stock_code]

    def fetch_qfq_daily_result(self, stock_code, start, end):
        raise AssertionError("周线链路不得调用日线抓取")

    def fetch_qfq_minute60_result(self, stock_code, start, end):
        raise AssertionError("周线链路不得调用分钟线抓取")


def _weekly_payload(code, days, close="11.5"):
    from qstock_cli.adapters.baostock_adapter import map_weekly_rows
    from qstock_cli.qfq_backfill import WEEKLY_FIELDS

    def bs(code):
        return f"sh.{code}" if code.startswith("6") else f"sz.{code}"

    fields = list(WEEKLY_FIELDS)
    raw_rows = [
        [day, bs(code), close, close, close, close, "1000", "123456.7890",
         "2", "1.25", "0.50"]
        for day in days
    ]
    return {
        "fields": fields, "raw_rows": raw_rows,
        "rows": map_weekly_rows(fields, raw_rows), "pages": 1,
    }


# ------------------------------------------------------- 1) 覆盖核验（扩：可选子段）

def test_coverage_frequency_sections_are_opt_in_and_unchanged_defaults():
    assert COVERAGE_SECTIONS == (
        "stock_daily", "index_daily", "market_boards", "lhb",
        "zt_pool", "strong_stocks", "sw_board_valuation",
    )
    assert FREQUENCY_COVERAGE_SECTIONS == ("stock_minute60", "stock_weekly")
    assert ALL_COVERAGE_SECTIONS == COVERAGE_SECTIONS + FREQUENCY_COVERAGE_SECTIONS
    assert minute60_bar_completeness(
        {"20260105": 4, "20260106": 3, "20260107": 5},
        ["20260105", "20260106", "20260107", "20260108"],
    ) == {
        "expected_bars_per_day": 4,
        "missing_days": ["20260108"],
        "incomplete_days": {"20260106": 3},
        "excess_days": {"20260107": 5},
        "complete": False,
    }
    assert expected_weekly_weeks("20240102", "20240105") == ["20240101"]
    assert expected_weekly_weeks("20240102", "20240202") == [
        "20240101", "20240108", "20240115", "20240122", "20240129",
    ]
    assert weekly_row_completeness(
        {"20240101": 1, "20240108": 2}, ["20240101", "20240108", "20240115"]
    ) == {
        "missing_weeks": ["20240115"],
        "duplicate_weeks": {"20240108": 2},
        "complete": False,
    }


def test_coverage_minute60_four_bars_per_day_and_weekly_one_row(pg_test):
    _insert_stock(pg_test, "600519")
    # 停牌全 0 行仍计 4 根；20260106 只有 3 根 → incomplete
    _seed_minute60_qfq(pg_test, "600519", {"20260105": 4, "20260106": 3})
    result = verify_history_coverage(
        "20260105", "20260106", sections=["stock_minute60"]
    )
    assert result["status"] == "error"
    entry = result["sections"]["stock_minute60"][0]
    assert entry["code"] == "600519"
    assert entry["expected_bars_per_day"] == 4
    assert entry["missing_days"] == []
    assert entry["incomplete_days"] == {"20260106": 3}
    assert entry["status"] == "gap"

    _exec(
        pg_test,
        "INSERT INTO stock_minute60_qfq (stock_code, trade_date, bar_time,"
        " open, high, low, close, preclose, volume, amount, adjustflag,"
        " source, value_origin) VALUES ('600519','20260106',"
        " '20260106150000000',0,0,0,0,NULL,0,0,2,'baostock','raw_identity')",
    )
    ok = verify_history_coverage(
        "20260105", "20260106", sections=["stock_minute60"]
    )
    assert ok["status"] == "ok", ok
    assert ok["sections"]["stock_minute60"][0]["coverage"] == "complete"
    assert ok["sections"]["stock_minute60"][0]["incomplete_days"] == {}

    # 窗口早于 60 分钟线下界 → 显式不适用（ok、不计 gap）
    pre = verify_history_coverage(
        "20240102", "20240103", sections=["stock_minute60"]
    )
    assert pre["status"] == "ok"
    assert pre["sections"]["stock_minute60"][0]["applicable"] is False

    # 周线：每自然周 1 行（trade_date 落周内最后交易日）
    _seed_weekly(pg_test, "600519", [{"date": "20240105"}])
    week_ok = verify_history_coverage(
        "20240102", "20240105", sections=["stock_weekly"]
    )
    assert week_ok["status"] == "ok", week_ok
    week_entry = week_ok["sections"]["stock_weekly"][0]
    assert week_entry["expected_rows_per_week"] == 1
    assert week_entry["missing_weeks"] == []
    assert week_entry["duplicate_weeks"] == {}

    week_gap = verify_history_coverage(
        "20240102", "20240202", sections=["stock_weekly"]
    )
    assert week_gap["status"] == "error"
    missing = week_gap["sections"]["stock_weekly"][0]["missing_weeks"]
    assert missing == ["20240108", "20240115", "20240122", "20240129"]

    # 默认 section 清单不含新频率段（不改变既有默认输出）
    default = verify_history_coverage("20240102", "20240103")
    assert "stock_minute60" not in default["sections"]
    assert "stock_weekly" not in default["sections"]


# ------------------------------------------- 2) 对账（显式 not_applicable）

def test_reconcile_60_and_weekly_are_explicit_not_applicable(tmp_path):
    class BoomAdapter:
        name = "baostock"

        def fetch_qfq_daily_result(self, stock_code, start, end):
            raise AssertionError("not_applicable 路径不得触达上游")

    scope = reconcile_frequency_scope()
    assert scope["supported"] == ["d"]
    assert set(scope["not_applicable"]) == {"60", "w"}

    for frequency, keyword in (("60", "20150105"), ("w", "周线")):
        out = reconcile_qfq_event(
            "600519", "20260105", frequency=frequency,
            adapters=[BoomAdapter()], report_root=str(tmp_path / frequency),
        )
        assert out["status"] == "not_applicable"
        assert out["frequency"] == frequency
        assert out["samples"] == []
        assert out["requests"] == 0
        assert keyword in out["reason"]
        artifact = Path(out["artifact"])
        assert artifact.exists()
        stored = json.loads(artifact.read_text())
        assert stored["status"] == "not_applicable"
        assert stored["frequency"] == frequency

    bad = reconcile_qfq_event(
        "600519", "20260105", frequency="5", report_root=str(tmp_path / "bad"),
    )
    assert bad["status"] == "error"
    assert bad["error_kind"] == "invalid_args"
    assert bad["artifact"] is None


# ------------------------- 3a) 恢复基线（d-only + 显式 not_supported）
def test_restore_baseline_declares_daily_only_scope(pg_test, tmp_path, capsys):
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO stock_daily_qfq (stock_code, trade_date, open,"
                " high, low, close, preclose, volume, amount, adjustflag,"
                " source, value_origin, qfq_anchor_date)"
                " VALUES ('600519','20240103',10,11,9,10,9.5,100,1000,2,"
                " 'baostock','upstream_qfq','20240103')"
            )
            cur.execute(
                "INSERT INTO stock_daily_raw (stock_code, trade_date, open,"
                " high, low, close, preclose, volume, amount, source)"
                " VALUES ('600519','20240103',10,11,9,10,9.5,100,1000,"
                " 'baostock')"
            )
        conn.commit()
    finally:
        conn.close()
    output = tmp_path / "restore-baseline.json"
    rc = scheduler.main(["qfq-restore-baseline", "--output", str(output)])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0, payload
    assert payload["frequency_scope"] == "d"
    assert set(payload["frequency_not_supported"]) == {"60", "w"}
    assert set(FREQUENCY_NOT_SUPPORTED) == {"60", "w"}
    assert frequency_scope()["scope"] == "d"
    # 基线 JSON 维持 schema 2 原字段，不假装覆盖 60/w
    stored = json.loads(output.read_text())
    assert stored["schema_version"] == 2
    assert "frequency_scope" not in stored


# ------------------------------------ 3b) 备份（60/w schema 2 多表 + 回滚）

def _seed_minute60_both(dsn, code="600519", day="20260105", n=4):
    suffixes = ("103000000", "113000000", "140000000", "150000000")
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            for suffix in suffixes[:n]:
                bar_time = day + suffix
                cur.execute(
                    "INSERT INTO stock_minute60_raw (stock_code, trade_date,"
                    " bar_time, open, high, low, close, preclose, volume,"
                    " amount, source) VALUES (%s,%s,%s,10,11,9,10,9.5,100,"
                    " 123.45, 'baostock')",
                    (code, day, bar_time),
                )
                cur.execute(
                    "INSERT INTO stock_minute60_qfq (stock_code, trade_date,"
                    " bar_time, open, high, low, close, preclose, volume,"
                    " amount, adjustflag, source, value_origin,"
                    " qfq_anchor_date) VALUES (%s,%s,%s,10.5,11.5,9.5,10.5,"
                    " NULL,100,123.45,2,'baostock','raw_identity',%s)",
                    (code, day, bar_time, day),
                )
        conn.commit()
    finally:
        conn.close()


def test_backup_frequency_60_covers_raw_and_qfq_roundtrip(pg_test, tmp_path):
    _seed_minute60_both(pg_test)
    conn = psycopg2.connect(pg_test)
    try:
        backup = backup_frequency(
            conn, tmp_path / "b60", frequency="60",
            stock_codes=["600519"], run_id="run-60",
        )
        assert backup["status"] == "ok"
        assert backup["frequency"] == "60"
        assert backup["rows"] == 8
        assert set(backup["tables"]) == {
            "stock_minute60_raw", "stock_minute60_qfq",
        }
        assert backup["tables"]["stock_minute60_raw"] == 4
        assert backup["tables"]["stock_minute60_qfq"] == 4
        path = Path(backup["path"])
        payload = json.loads(gzip.decompress(path.read_bytes()))
        assert payload["schema_version"] == 2
        assert set(payload["tables"]) == {
            "stock_minute60_raw", "stock_minute60_qfq",
        }

        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM stock_minute60_raw WHERE stock_code='600519'"
            )
            cur.execute(
                "DELETE FROM stock_minute60_qfq WHERE stock_code='600519'"
            )
        conn.commit()

        dry = restore_qfq(conn, path, dry_run=True)
        assert dry["dry_run"] is True
        assert dry["frequency"] == "60"
        assert dry["verification"]["ok"] is False

        restored = restore_qfq(conn, path)
        assert restored["status"] == "ok"
        assert restored["frequency"] == "60"
        assert restored["verification"]["ok"] is True
        assert restored["rows"] == 8
        counts = _fetch(
            pg_test,
            "SELECT (SELECT count(*) FROM stock_minute60_raw),"
            " (SELECT count(*) FROM stock_minute60_qfq)",
        )
        assert counts == [(4, 4)]
    finally:
        conn.close()


def test_backup_frequency_60_tampered_hash_rejected_and_rolled_back(
    pg_test, tmp_path
):
    _seed_minute60_both(pg_test)
    conn = psycopg2.connect(pg_test)
    try:
        backup = backup_frequency(
            conn, tmp_path / "b60", frequency="60", stock_codes=["600519"],
        )
        path = Path(backup["path"])
        payload = json.loads(gzip.decompress(path.read_bytes()))
        payload["tables"]["stock_minute60_qfq"]["hashes"]["600519"] = "0" * 64
        path.write_bytes(gzip.compress(json.dumps(payload).encode(), mtime=0))
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE stock_minute60_qfq SET close=99 WHERE stock_code='600519'"
            )
        conn.commit()
        with pytest.raises(ValueError, match="恢复核验失败"):
            restore_qfq(conn, path)
        closes = _fetch(
            pg_test,
            "SELECT DISTINCT close FROM stock_minute60_qfq"
            " WHERE stock_code='600519'",
        )
        assert closes == [(Decimal("99.0000000000"),)]
    finally:
        conn.close()


def test_backup_frequency_invalid_and_weekly_roundtrip(pg_test, tmp_path):
    _seed_weekly(pg_test, "600519", [{"date": "20240105", "close": 7.5}])
    conn = psycopg2.connect(pg_test)
    try:
        with pytest.raises(ValueError, match="不支持的备份 frequency"):
            backup_frequency(conn, tmp_path / "bad", frequency="5")
        backup = backup_frequency(
            conn, tmp_path / "bw", frequency="w", stock_codes=["600519"],
        )
        assert backup["frequency"] == "w"
        assert backup["tables"] == {"stock_weekly_qfq": 1}
        with conn.cursor() as cur:
            cur.execute("DELETE FROM stock_weekly_qfq WHERE stock_code='600519'")
        conn.commit()
        restored = restore_qfq(conn, backup["path"])
        assert restored["status"] == "ok"
        assert restored["verification"]["ok"] is True
        rows = _fetch(
            pg_test,
            "SELECT close FROM stock_weekly_qfq WHERE stock_code='600519'",
        )
        assert rows == [(Decimal("7.5000000000"),)]
    finally:
        conn.close()


def test_qfq_backfill_60_backup_dir_writes_minute60_schema_not_daily(
    pg_test, tmp_path
):
    _seed_daily(pg_test, [dict(
        code="600519", date="20260105", open=10.0, high=10.0, low=10.0,
        close=12.5, preclose=10.0, volume=1000, amount=1000.0,
        anchor="20260105",
    )])
    _exec(
        pg_test,
        "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high,"
        " low, close, preclose, volume, amount, source)"
        " VALUES ('600519','20260105',10,10,10,10,10,1000,1000,'baostock')",
    )
    adapter = FakeQfqAdapter(minute60_responses={
        "600519": minute60_payload("600519", ["2026-01-05"]),
    })
    backup_dir = tmp_path / "backup60"
    out = run_backfill(
        tmp_path / "run60", adapter, codes=("600519",),
        frequency="60", backup_dir=str(backup_dir),
    )
    assert out["status"] == "ok", out
    meta = json.loads((backup_dir / "backup.json").read_text())
    assert meta["frequency"] == "60"
    assert set(meta["tables"]) == {
        "stock_minute60_raw", "stock_minute60_qfq",
    }
    files = list(backup_dir.glob("qfq_backup_*__60.json.gz"))
    assert len(files) == 1
    payload = json.loads(gzip.decompress(files[0].read_bytes()))
    assert payload["schema_version"] == 2
    assert payload["frequency"] == "60"
    assert set(payload["tables"]) == {
        "stock_minute60_raw", "stock_minute60_qfq",
    }


# ------------------------------------------- 3c) 生产重置 SQL（隔离库验证）

def test_production_reset_clears_new_derived_tables_keeps_minute60_raw(pg_test):
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO stock_daily_raw (stock_code, trade_date, source)"
                " VALUES ('600519','20240102','baostock')"
            )
            cur.execute(
                "INSERT INTO stock_daily_qfq (stock_code, trade_date, source,"
                " value_origin) VALUES ('600519','20240102','baostock',"
                " 'upstream_qfq')"
            )
            cur.execute(
                "INSERT INTO stock_minute60_raw (stock_code, trade_date,"
                " bar_time, source) VALUES ('600519','20260105',"
                " '20260105103000000','baostock')"
            )
            cur.execute(
                "INSERT INTO stock_minute60_qfq (stock_code, trade_date,"
                " bar_time, source, value_origin) VALUES ('600519',"
                " '20260105','20260105103000000','baostock','raw_identity')"
            )
            cur.execute(
                "INSERT INTO stock_weekly_qfq (stock_code, trade_date, source,"
                " value_origin) VALUES ('600519','20240105','local_derived',"
                " 'local_derived')"
            )
            cur.execute(
                "INSERT INTO qfq_backfill_commit (run_id, stock_code,"
                " frequency, target_hash, rows, first_date, last_date)"
                " VALUES ('run-d','600519','d','h',1,'20240102','20240102'),"
                " ('run-60','600519','60','h',1,'20260105','20260105')"
            )
            cur.execute(
                "INSERT INTO stock_qfq_event (stock_code, ex_date,"
                " fore_latest, event_factor, source)"
                " VALUES ('600519','20240102',1,1,'baostock')"
            )
            cur.execute(
                "INSERT INTO collection_log (trade_date, section, status)"
                " VALUES ('20240102','stock_daily_qfq','ok')"
            )
        conn.commit()
        cur = conn.cursor()
        cur.execute("SELECT set_config('qstock.expected_database', current_database(), false)")
        cur.execute("SELECT set_config('qstock.reset_confirmation', 'RESET_RAW_QFQ', false)")
        cur.execute(RESET_SQL.read_text(encoding="utf-8"))
        conn.commit()
        cur.execute(
            "SELECT (SELECT count(*) FROM stock_daily_raw),"
            " (SELECT count(*) FROM stock_daily_qfq),"
            " (SELECT count(*) FROM stock_minute60_raw),"
            " (SELECT count(*) FROM stock_minute60_qfq),"
            " (SELECT count(*) FROM stock_weekly_qfq),"
            " (SELECT count(*) FROM qfq_backfill_commit),"
            " (SELECT count(*) FROM stock_qfq_event),"
            " (SELECT count(*) FROM collection_log)"
        )
        assert cur.fetchone() == (0, 0, 1, 0, 0, 0, 1, 1)
    finally:
        conn.close()


# -------------------------------------- 4) 直接交付（显式 not_included）

def test_direct_delivery_families_unchanged_and_new_frequencies_not_included(
    tmp_path,
):
    assert _FAMILIES == frozenset({"qfq", "sw", "zt_pool", "reference"})
    assert set(NOT_INCLUDED_FREQUENCIES) == {"60", "w"}
    assert all(NOT_INCLUDED_FREQUENCIES.values())
    scope = frequency_delivery_scope()
    assert scope["families"] == ["qfq", "reference", "sw", "zt_pool"]
    assert scope["not_included"] == NOT_INCLUDED_FREQUENCIES
    for family in ("60", "w", "stock_minute60_qfq", "stock_weekly_qfq"):
        out = run_direct_export(
            family=family, report_dir=str(tmp_path / f"export-{family}")
        )
        assert out["status"] == "error"
        assert out["error_kind"] == "invalid_args"
        assert family in out["error"]


# -------------------------------------- 回归：周线单票 backup_dir 已生效

def test_weekly_refresh_backup_dir_captures_old_rows_and_restores(
    pg_test, tmp_path
):
    _seed_daily(pg_test, _clean_week_rows("600519"))
    _seed_weekly(pg_test, "600519", [{"date": "20240105", "close": 7.77}])
    backup_dir = tmp_path / "wbackup"
    out = run_weekly_refresh(
        code="600519", start="20240101", end="20240202",
        report_dir=str(tmp_path / "run"), backup_dir=str(backup_dir),
        now=T0,
    )
    assert out["status"] == "ok", out
    assert out["backup"]["frequency"] == "w"
    assert out["backup"]["tables"] == {"stock_weekly_qfq": 1}
    files = list(backup_dir.glob("qfq_backup_w_600519_*.json.gz"))
    assert len(files) == 1
    meta = json.loads((backup_dir / "backup.json").read_text())
    assert meta["frequency"] == "w" and meta["stock_code"] == "600519"
    # 写后新周线已生成（2 周），旧值 7.77 被替换
    closes = _fetch(
        pg_test,
        "SELECT close FROM stock_weekly_qfq WHERE stock_code='600519'"
        " ORDER BY trade_date",
    )
    assert len(closes) == 2
    # 用备份回滚：恢复旧快照（1 行旧值）
    conn = psycopg2.connect(pg_test)
    try:
        restored = restore_qfq(conn, files[0])
        assert restored["status"] == "ok"
        assert restored["verification"]["ok"] is True
    finally:
        conn.close()
    rows = _fetch(
        pg_test,
        "SELECT trade_date, close FROM stock_weekly_qfq"
        " WHERE stock_code='600519' ORDER BY trade_date",
    )
    assert rows == [("20240105", Decimal("7.7700000000"))]


# ------------------------- 5) 周线全市场批量固定 CLI 入口（--all-market）

def _run_cli(capsys, argv, **kwargs):
    rc = scheduler.main(argv, **kwargs)
    text = capsys.readouterr().out.strip().splitlines()
    return rc, (json.loads(text[-1]) if text else None)


def test_cli_weekly_all_market_clean_only_zero_upstream_zero_lease(
    pg_test, tmp_path, monkeypatch, capsys
):
    _seed_three_state_stocks(pg_test)
    lock_dir = tmp_path / "lock"
    monkeypatch.setenv("QSTOCK_BAOSTOCK_LOCK_DIR", str(lock_dir))
    adapter = _RecordingWeeklyAdapter()
    report_dir = tmp_path / "weekly-batch"
    rc, payload = _run_cli(
        capsys,
        [
            "qfq-refresh", "--frequency", "w", "--all-market",
            "--start", "20240101", "--end", "20240202",
            "--reason", "周线全市场构建(clean-only)",
            "--report-dir", str(report_dir),
        ],
        qfq_adapters=[adapter],
    )
    assert rc == 0, payload
    assert payload["status"] == "partial"
    assert payload["job"] == "qfq-refresh"
    assert payload["frequency"] == "w"
    assert payload["all_market"] is True
    assert payload["include_upstream_weekly"] is False
    assert payload["requests"] == 0
    assert payload["value_origins"] == {
        "local_derived": 1, "upstream_weekly": 0,
    }
    assert adapter.calls == []
    assert not (lock_dir / "baostock.lock").exists()
    assert [row[0] for row in _fetch(
        pg_test,
        "SELECT DISTINCT stock_code FROM stock_weekly_qfq ORDER BY stock_code",
    )] == ["600519"]
    assert len(_fetch(
        pg_test,
        "SELECT trade_date FROM stock_weekly_qfq WHERE stock_code='600519'"
        " ORDER BY trade_date",
    )) == 2
    assert payload["mixed_codes"] == [
        {"stock_code": "301116", "mixed_rows": 1},
    ]
    assert [item["stock_code"] for item in payload["pending_codes"]] == [
        "000001",
    ]
    assert any("include_upstream" in item for item in payload["disclosure"])
    assert (report_dir / "weekly-batch-summary.json").exists()


def test_cli_weekly_all_market_include_upstream_weekly_source_b_and_lease(
    pg_test, tmp_path, monkeypatch, capsys
):
    _seed_three_state_stocks(pg_test)
    lock_dir = tmp_path / "lock"
    monkeypatch.setenv("QSTOCK_BAOSTOCK_LOCK_DIR", str(lock_dir))
    adapter = _RecordingWeeklyAdapter(
        {"301116": _weekly_payload("301116", ["2024-01-05", "2024-01-12"])},
        lease_required=True,
    )
    rc, payload = _run_cli(
        capsys,
        [
            "qfq-refresh", "--frequency", "w", "--all-market",
            "--include-upstream-weekly",
            "--start", "20240101", "--end", "20240202",
            "--reason", "周线全市场构建(含混合票上游)",
        ],
        qfq_adapters=[adapter],
    )
    assert rc == 0, payload
    assert payload["status"] == "ok"
    assert payload["include_upstream_weekly"] is True
    assert payload["requests"] == 1
    assert adapter.calls == [("301116", "20240101", "20240202")]
    # 上游路径必须持有实例租约；命令结束后 finally 释放
    assert adapter.lease_state is not None
    assert adapter.lease_state["leased"] is True
    assert not (lock_dir / "baostock.lock").exists()
    origins = dict(_fetch(
        pg_test,
        "SELECT value_origin, count(*) FROM stock_weekly_qfq"
        " GROUP BY value_origin",
    ))
    assert origins == {"local_derived": 2, "upstream_weekly": 2}
    assert _fetch(
        pg_test,
        "SELECT count(*) FROM stock_weekly_qfq WHERE stock_code='000001'",
    ) == [(0,)]


def test_cli_weekly_all_market_validation_and_backup_dir_explicit_reject(
    pg_test, tmp_path, capsys
):
    _seed_three_state_stocks(pg_test)

    rc, payload = _run_cli(capsys, [
        "qfq-refresh", "--all-market", "--reason", "x", "--end", "20240202",
    ])
    assert rc == 2 and payload["error_kind"] == "invalid_args"

    rc, payload = _run_cli(capsys, [
        "qfq-refresh", "--frequency", "w", "--all-market",
        "--code", "600519", "--reason", "x", "--end", "20240202",
    ])
    assert rc == 2 and payload["error_kind"] == "invalid_args"

    rc, payload = _run_cli(capsys, [
        "qfq-refresh", "--frequency", "w", "--code", "600519",
        "--include-upstream-weekly", "--reason", "x", "--end", "20240202",
    ])
    assert rc == 2 and payload["error_kind"] == "invalid_args"

    rc, payload = _run_cli(capsys, [
        "qfq-refresh", "--frequency", "w", "--all-market",
        "--end", "20240202",
    ])
    assert rc == 2 and payload["error_kind"] == "invalid_args"

    rc, payload = _run_cli(capsys, [
        "qfq-refresh", "--frequency", "w", "--all-market", "--resume",
        "--reason", "x", "--report-dir", str(tmp_path / "r"),
    ])
    assert rc == 2 and payload["error_kind"] == "invalid_args"

    rc, payload = _run_cli(capsys, [
        "qfq-refresh", "--frequency", "w", "--all-market",
        "--reason", "x", "--start", "20240101", "--end", "20240202",
        "--backup-dir", str(tmp_path / "bak"),
    ])
    assert rc == 1
    assert payload["status"] == "error"
    assert payload["error_kind"] == "backup_unsupported"
    assert "restore-backup" in payload["error"]
    assert _fetch(
        pg_test, "SELECT count(*) FROM stock_weekly_qfq"
    ) == [(0,)]


def test_cli_weekly_all_market_production_switch_gate(
    pg_test, tmp_path, monkeypatch, capsys
):
    _seed_three_state_stocks(pg_test)
    monkeypatch.delenv("QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION", raising=False)
    monkeypatch.setattr(
        "qstock_cli.weekly_qfq.database_name", lambda conn: "qstock_prod"
    )
    rc, payload = _run_cli(capsys, [
        "qfq-refresh", "--frequency", "w", "--all-market",
        "--start", "20240101", "--end", "20240202", "--reason", "prod gate",
    ])
    assert rc == 1
    assert payload["status"] == "error"
    assert payload["error_kind"] == "production_disabled"
    assert _fetch(
        pg_test, "SELECT count(*) FROM stock_weekly_qfq"
    ) == [(0,)]
