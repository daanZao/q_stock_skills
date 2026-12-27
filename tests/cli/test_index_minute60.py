"""指数 60 分钟线 CLI / DDL / close / coverage 测试（Spec #431 T11）。"""

from __future__ import annotations

import json

import psycopg2
import pytest

from qstock_cli import scheduler, tools_board
from qstock_cli.ddl import ensure_schema
from qstock_cli.tools_coverage import _index_minute60_section
from qstock_cli.tools_index import fetch_index_minute60
from qstock_core.domain.errors import FetchError
from qstock_core.domain.indices import MAJOR_INDICES

TIMES = ("1030", "1130", "1400", "1500")


def _bars(day: str, base: float = 100.0, volume_multiplier: int = 1):
    """四根标准 60m bar（OHLC 聚合与日线互相一致；amount=万元）。"""
    rows = []
    ohlc = (
        (base, base + 1, base - 0.5, base + 0.5, 1000, 1010.0),
        (base + 0.5, base + 1.5, base, base + 1.0, 2000, 2020.0),
        (base + 1.0, base + 2.0, base + 0.5, base + 1.5, 3000, 3040.0),
        (base + 1.5, base + 2.5, base + 1.0, base + 2.0, 4000, 4080.0),
    )
    for t, (open_, high, low, close, vol, amount) in zip(TIMES, ohlc):
        rows.append(
            {
                "trade_date": day,
                "bar_time": f"{day}{t}00000",
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "volume": vol * volume_multiplier,
                "amount": amount,
            }
        )
    return rows


def _daily(day: str, base: float = 100.0, volume_multiplier: int = 1):
    rows = _bars(day, base, volume_multiplier)
    return {
        "trade_date": day,
        "open": rows[0]["open"],
        "high": max(r["high"] for r in rows),
        "low": min(r["low"] for r in rows),
        "close": rows[-1]["close"],
        "volume": sum(r["volume"] for r in rows),
        "amount": sum(r["amount"] for r in rows),
    }


class FakeMinute60Adapter:
    def __init__(self, name, rows_by_code, error=None):
        self.name = name
        self.rows_by_code = rows_by_code
        self.error = error
        self.calls = []

    def fetch_index_minute60(self, index_code, start, end):
        self.calls.append((index_code, start, end))
        if self.error is not None:
            raise self.error
        return [
            dict(row)
            for row in self.rows_by_code.get(index_code, [])
            if start <= row["trade_date"] <= end
        ]


def _seed_daily(pg_test, code: str, days=("20261224", "20261225")):
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            for idx, day in enumerate(days):
                base = 100.0 + idx
                daily = _daily(day, base)
                cur.execute(
                    "INSERT INTO index_daily (index_code, trade_date, open, high, low,"
                    " close, volume, amount, source) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'tencent')"
                    " ON CONFLICT (index_code, trade_date) DO UPDATE SET"
                    " open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low,"
                    " close=EXCLUDED.close, volume=EXCLUDED.volume, amount=EXCLUDED.amount",
                    (
                        code, day, daily["open"], daily["high"], daily["low"],
                        daily["close"], daily["volume"], daily["amount"],
                    ),
                )
        conn.commit()
    finally:
        conn.close()


def _seed_daily_all(pg_test, day: str):
    for code, _name in MAJOR_INDICES:
        _seed_daily(pg_test, code, days=(day,))


def _rows_for(code: str, days=("20261224", "20261225")):
    rows = []
    for day in days:
        rows.extend(_bars(day, 100.0))
    return rows


def test_ddl_idempotent_primary_key_and_nullable_amount(pg_test):
    conn = psycopg2.connect(pg_test)
    try:
        ensure_schema(conn)
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT column_name, is_nullable, data_type FROM information_schema.columns"
                " WHERE table_name='index_minute60' ORDER BY ordinal_position"
            )
            cols = {name: (nullable, dtype) for name, nullable, dtype in cur.fetchall()}
            assert list(cols) == [
                "index_code", "trade_date", "bar_time", "open", "high", "low",
                "close", "volume", "amount", "source", "updated_at",
            ]
            assert cols["source"][0] == "NO"
            assert cols["amount"][0] == "YES"
            cur.execute(
                "SELECT pg_get_constraintdef(oid, true) FROM pg_constraint"
                " WHERE conrelid='public.index_minute60'::regclass AND contype='p'"
            )
            assert "PRIMARY KEY (index_code, trade_date, bar_time)" in cur.fetchone()[0]
            cur.execute(
                "INSERT INTO index_minute60 (index_code, trade_date, bar_time, amount, source)"
                " VALUES ('000001', '20261224', '20261224103000000', NULL, 'tencent')"
            )
            cur.execute(
                "INSERT INTO index_minute60 (index_code, trade_date, bar_time, amount, source)"
                " VALUES ('000001', '20261224', '20261224103000000', 1.0, 'sina')"
                " ON CONFLICT (index_code, trade_date, bar_time) DO UPDATE SET"
                " amount=EXCLUDED.amount, source=EXCLUDED.source"
            )
            cur.execute(
                "SELECT amount, source FROM index_minute60"
                " WHERE index_code='000001' AND bar_time='20261224103000000'"
            )
            assert cur.fetchone() == (1.0, "sina")
        conn.rollback()
    finally:
        conn.close()


def test_fetch_sina_primary_and_explicit_tencent_fallback(pg_test):
    _seed_daily_all(pg_test, "20261224")
    _seed_daily_all(pg_test, "20261225")

    sina_rows = {"000001": _rows_for("000001")}
    # 399001 模拟新浪量额异常（volume 仅 29% / amount 异常），应被校验拒绝并回退
    bad_sina_399001 = _bars("20261224", volume_multiplier=1)
    for row in bad_sina_399001:
        row["volume"] = int(row["volume"] * 0.29)
        row["amount"] = row["amount"] * 0.3
    bad_sina_399001 += [
        {**row, "trade_date": "20261225", "bar_time": row["bar_time"].replace("20261224", "20261225")}
        for row in bad_sina_399001
    ]
    sina_rows["399001"] = bad_sina_399001
    tencent_rows = {"399001": [
        {**row, "amount": None} for row in _rows_for("399001")
    ]}
    sina = FakeMinute60Adapter("sina", sina_rows)
    tencent = FakeMinute60Adapter("tencent", tencent_rows)

    result = fetch_index_minute60(
        codes=["000001", "399001"], start="20261224", end="20261225",
        adapters=[sina, tencent],
    )

    assert result["status"] == "ok"
    assert result["requests"] == 3  # 000001 sina + 399001 sina rejected + tencent
    by_code = {entry["index_code"]: entry for entry in result["indices"]}
    assert by_code["000001"]["source"] == "sina"
    assert by_code["000001"]["rows"] == 8
    assert "fallback" not in by_code["000001"]
    assert by_code["399001"]["source"] == "tencent"
    assert by_code["399001"]["rows"] == 8
    assert by_code["399001"]["fallback"] is True
    assert by_code["399001"]["fallback_from"] == "sina"
    assert by_code["399001"]["amount_missing"] is True
    assert by_code["399001"]["attempted_sources"][0]["status"] == "rejected"
    assert "volume_mismatch" in by_code["399001"]["attempted_sources"][0]["issues"][0]

    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT index_code, source, count(*), count(amount)"
                " FROM index_minute60 GROUP BY index_code, source ORDER BY index_code"
            )
            assert cur.fetchall() == [
                ("000001", "sina", 8, 8),
                ("399001", "tencent", 8, 0),
            ]
            cur.execute(
                "SELECT trade_date, sum(volume), sum(amount) FROM index_minute60"
                " WHERE index_code='000001' GROUP BY trade_date ORDER BY trade_date"
            )
            for day, volume, amount in cur.fetchall():
                daily = _daily(day)
                assert volume == daily["volume"]
                assert amount == pytest.approx(daily["amount"])
            cur.execute(
                "SELECT status, source, rows, detail FROM collection_log"
                " WHERE section='index_minute60' ORDER BY id"
            )
            ledger = cur.fetchall()
            assert [(r[0], r[1], r[2]) for r in ledger] == [
                ("ok", "sina", 8), ("ok", "tencent", 8),
            ]
            assert "fallback_from=sina" in ledger[1][3]
            assert "amount_missing=true" in ledger[1][3]
    finally:
        conn.close()

    # 幂等重跑不增行
    again = fetch_index_minute60(
        codes=["000001", "399001"], start="20261224", end="20261225",
        adapters=[sina, tencent],
    )
    assert again["status"] == "ok"
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM index_minute60")
        assert cur.fetchone()[0] == 16
    conn.close()


def test_fetch_empty_before_2030_is_empty_not_error(pg_test):
    empty = FakeMinute60Adapter("sina", {})
    result = fetch_index_minute60(
        codes=["000001"], start="20261225", end="20261225", adapters=[empty],
    )
    assert result["status"] == "ok"
    assert result["indices"][0]["status"] == "empty"
    assert result["indices"][0]["empty_kind"] == "no_data_for_date"
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT status, error_kind FROM collection_log"
            " WHERE section='index_minute60' ORDER BY id DESC LIMIT 1"
        )
        assert cur.fetchone() == ("empty", "no_data_for_date")
        cur.execute("SELECT count(*) FROM index_minute60")
        assert cur.fetchone()[0] == 0
    conn.close()


def test_fetch_invalid_only_source_is_error_zero_rows(pg_test):
    _seed_daily(pg_test, "000001", days=("20261224",))
    bad_rows = _bars("20261224", volume_multiplier=1)
    for row in bad_rows:
        row["volume"] = 1
        row["amount"] = 1.0
    result = fetch_index_minute60(
        codes=["000001"], start="20261224", end="20261224",
        adapters=[FakeMinute60Adapter("sina", {"000001": bad_rows})],
    )
    assert result["status"] == "error"
    assert result["indices"][0]["error_kind"] == "fetch_failed"
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM index_minute60")
        assert cur.fetchone()[0] == 0
    conn.close()


def test_fetch_circuit_breaker_after_three_connection_failures(pg_test):
    _seed_daily_all(pg_test, "20261224")
    bad = FakeMinute60Adapter(
        "sina", {}, error=FetchError("upstream down", kind="connection")
    )
    codes = [code for code, _ in MAJOR_INDICES[:5]]
    result = fetch_index_minute60(
        codes=codes, start="20261224", end="20261224", adapters=[bad],
    )
    assert result["aborted"] is True
    assert result["abort_reason"] == "consecutive_connection_failures"
    assert result["requests"] == 3
    statuses = {entry["index_code"]: entry["status"] for entry in result["indices"]}
    assert statuses[codes[0]] == "error"
    assert statuses[codes[2]] == "error"
    assert result["indices"][3]["error"] == "round_aborted"
    assert result["indices"][3]["attempted_sources"] == []
    assert result["status"] == "error"


def test_cli_index_frequency_60_and_verify_rejected(pg_test, capsys):
    _seed_daily(pg_test, "000001", days=("20261224",))
    fake = FakeMinute60Adapter("sina", {"000001": _rows_for("000001", days=("20261224",))})
    rc = scheduler.main(
        ["index", "--frequency", "60", "--codes", "000001", "--date", "20261224"],
        index_minute60_adapters=[fake],
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["frequency"] == "60"
    assert out["indices"][0]["source"] == "sina"
    assert out["indices"][0]["rows"] == 4
    rc2 = scheduler.main(
        ["index", "--frequency", "60", "--codes", "000001", "--date", "20261224",
         "--verify"],
        index_minute60_adapters=[fake],
    )
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 == 1
    assert "--verify" in out2["error"]


def test_close_section_and_membership_constants(pg_test):
    assert "index_minute60" in scheduler.CLOSE_SECTIONS
    assert "index_minute60" in tools_board.ALL_SECTIONS
    assert "index_minute60" in tools_board.REALTIME_SECTIONS
    assert "index_minute60" not in tools_board.CORE_SECTIONS
    assert "index_minute60" not in tools_board.DEFAULT_SECTIONS
    assert scheduler.CLOSE_SECTIONS[-2:] == ("mx_consensus", "mx_flow")

    today = tools_board.today_str()
    _seed_daily(pg_test, "000001", days=(today,))
    fake = FakeMinute60Adapter(
        "sina", {"000001": _rows_for("000001", days=(today,))}
    )
    result = tools_board.fetch_board_snapshot(
        trade_date=today,
        sections=["index_minute60"],
        index_minute60_adapters=[fake],
    )
    assert result["status"] == "ok"
    section = result["sections"]["index_minute60"]
    assert section["status"] == "ok"
    assert section["rows"] == 4
    assert section["source"] == "sina"

    empty = tools_board.fetch_board_snapshot(
        trade_date=today,
        sections=["index_minute60"],
        index_minute60_adapters=[FakeMinute60Adapter("sina", {})],
    )
    empty_section = empty["sections"]["index_minute60"]
    assert empty_section["status"] == "ok"
    assert empty_section["rows"] == 0
    assert empty_section["empty_kind"] == "no_data_for_date"


def test_coverage_optional_index_minute60_section(pg_test):
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            # 窗口外 applicable=false
            outside = _index_minute60_section(conn, "20251201", "20251231")
            assert outside[0]["applicable"] is False
            assert outside[0]["status"] == "ok"

            # 20260105 一个交易日内：000001 完整有效，其余 8 只缺日
            daily = _daily("20260105")
            cur.execute(
                "INSERT INTO index_daily (index_code, trade_date, open, high, low, close,"
                " volume, amount, source) VALUES ('000001','20260105',%s,%s,%s,%s,%s,%s,'tencent')",
                (
                    daily["open"], daily["high"], daily["low"], daily["close"],
                    daily["volume"], daily["amount"],
                ),
            )
            for row in _bars("20260105"):
                cur.execute(
                    "INSERT INTO index_minute60 (index_code, trade_date, bar_time, open,"
                    " high, low, close, volume, amount, source) VALUES"
                    " ('000001','20260105',%s,%s,%s,%s,%s,%s,%s,'sina')",
                    (
                        row["bar_time"], row["open"], row["high"], row["low"],
                        row["close"], row["volume"], row["amount"],
                    ),
                )
        conn.commit()
        entries = _index_minute60_section(conn, "20260105", "20260105")
    finally:
        conn.close()
    by_code = {entry["code"]: entry for entry in entries}
    assert by_code["000001"]["status"] == "ok"
    assert by_code["000001"]["rows"] == 4
    assert by_code["399001"]["status"] == "gap"
    assert by_code["399001"]["missing_days"] == ["20260105"]
    assert len(entries) == 9


def test_minute60_field_level_tolerances_and_per_day_skip(pg_test):
    """#479/#481：开收 0.1% / 高低 1% / 量 5%+1 手；逐日超差跳过不整源拒收。"""
    code = "000001"
    days = ("20261224", "20261225", "20261226", "20261227")
    _seed_daily(pg_test, code, days=days)
    good = _bars("20261224", 100.0)
    boundary = _bars("20261225", 101.0)
    # 边界内：开 +0.05（0.05% <0.1%）、高 +0.5（0.5% <1%）、量 -150（1.5% <2%）
    boundary[0]["open"] += 0.05
    boundary[0]["high"] += 0.5
    boundary[0]["volume"] -= 150
    bad_open = _bars("20261226", 102.0)
    bad_open[0]["open"] += 0.5  # 0.5% > 0.1%
    bad_high = _bars("20261227", 103.0)
    bad_high[0]["high"] += 3.0  # > 1%
    rows = good + boundary + bad_open + bad_high
    result = fetch_index_minute60(
        codes=[code], start=days[0], end=days[-1],
        adapters=[FakeMinute60Adapter("sina", {code: rows})],
    )
    assert result["status"] == "ok"
    entry = result["indices"][0]
    assert entry["status"] == "ok" and entry["source"] == "sina"
    assert entry["rows"] == 8  # 20261224 + 20261225 两日合规
    assert entry["days"] == 2
    assert entry["skipped_days"] == ["20261226", "20261227"]
    issues = entry["skipped_day_issues"]
    assert any("open_close_mismatch" in x for x in issues)
    assert any("high_low_mismatch" in x for x in issues)

    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date, count(*) FROM index_minute60"
                " GROUP BY trade_date ORDER BY trade_date"
            )
            assert cur.fetchall() == [("20261224", 4), ("20261225", 4)]
            cur.execute(
                "SELECT status, rows, detail FROM collection_log"
                " WHERE section='index_minute60' ORDER BY id DESC LIMIT 1"
            )
            status, n, detail = cur.fetchone()
            assert status == "ok" and n == 8
            assert "skipped_days=2" in detail
    finally:
        conn.close()


def test_minute60_volume_tolerance_5_percent_and_amount_kept(pg_test):
    """量容差 5%+1 手（#481）；amount 仍按 0.1%+1 万元（Sina 必过）。"""
    code = "000001"
    _seed_daily(pg_test, code, days=("20261224",))
    rows = _bars("20261224", 100.0)
    rows[0]["volume"] -= 400  # 4% ≤ 5%+1 手 → 接受（20260625 同类异常）
    ok_result = fetch_index_minute60(
        codes=[code], start="20261224", end="20261224",
        adapters=[FakeMinute60Adapter("sina", {code: rows})],
    )
    assert ok_result["status"] == "ok"
    assert ok_result["indices"][0]["rows"] == 4
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM index_minute60")
            cur.execute("DELETE FROM collection_log WHERE section='index_minute60'")
        conn.commit()
    finally:
        conn.close()
    rows = _bars("20261224", 100.0)
    rows[0]["volume"] -= 700  # 7% > 5%+1 手
    result = fetch_index_minute60(
        codes=[code], start="20261224", end="20261224",
        adapters=[FakeMinute60Adapter("sina", {code: rows})],
    )
    assert result["status"] == "error"
    assert result["indices"][0]["rows"] == 0
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM index_minute60")
            assert cur.fetchone()[0] == 0
    finally:
        conn.close()
