"""#365（T4，spec #354）：60 分钟线 qfq 初始化 + 事件重锚 + 依赖门禁 + 固定入口。

全部用例只用 fake 适配器（零真实 baostock 请求）与隔离测试库
`qstock_test_354_365`；不触碰 `qstock_prod` / `qstock_test_qfq`。
"""

import json
import shutil
import subprocess
from decimal import Decimal, ROUND_HALF_UP

import psycopg2
import pytest

from qstock_cli.minute60_qfq import (
    apply_minute60_event,
    derive_minute60_qfq,
    reanchor_minute60_qfq,
)
from qstock_cli.qfq_backfill import MINUTE60_FIELDS
from qstock_cli.qfq_catchup_gate import run_frequency_catchup
from qstock_cli.qfq_refresh import run_qfq_refresh
from qstock_cli.qfq_restore_baseline import generate_restore_baseline
from qstock_cli.repository import replace_minute60_raw_rows

from tests.cli.qfq_workbench import (
    END,
    MINUTE60_START,
    NOW,
    FakeQfqAdapter,
    NoCallAdapter,
    minute60_payload,
    run_backfill,
)


def _fetch(dsn, sql, args=()):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall()
    finally:
        conn.close()


def _exec(dsn, sql, args=()):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


def _seed_daily(dsn, code, days, *, anchor, qfq_close="12.5", raw_close="10",
                adjustflag=2, status=None, raw_close_override=None,
                qfq_close_override=None):
    """按日写 `stock_daily_raw` + `stock_daily_qfq` 读表；返回无。

    `days` 为 yyyymmdd 列表；可逐日覆盖 raw/qfq close（缺省/None 仍可显式注入）。
    """
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            for index, day in enumerate(days):
                raw = (
                    raw_close_override[index] if raw_close_override is not None
                    else raw_close
                )
                qfq = (
                    qfq_close_override[index] if qfq_close_override is not None
                    else qfq_close
                )
                cur.execute(
                    "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high,"
                    " low, close, preclose, volume, amount, source)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'baostock')"
                    " ON CONFLICT (stock_code, trade_date) DO UPDATE SET"
                    " close=EXCLUDED.close",
                    (code, day, raw, raw, raw, raw, raw, 1000, 200000),
                )
                cur.execute(
                    "INSERT INTO stock_daily_qfq (stock_code, trade_date, open, high,"
                    " low, close, preclose, volume, amount, adjustflag, source,"
                    " value_origin, qfq_anchor_date, adjustment_status)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'baostock',"
                    " 'upstream_qfq',%s,%s)"
                    " ON CONFLICT (stock_code, trade_date) DO UPDATE SET"
                    " close=EXCLUDED.close, adjustflag=EXCLUDED.adjustflag,"
                    " qfq_anchor_date=EXCLUDED.qfq_anchor_date,"
                    " adjustment_status=EXCLUDED.adjustment_status",
                    (
                        code, day, qfq, qfq, qfq, qfq, qfq, 1000, 200000,
                        adjustflag, anchor, status,
                    ),
                )
        conn.commit()
    finally:
        conn.close()


def _seed_minute60_raw(dsn, code, payload, *, start="20260101", end="20261231"):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            replace_minute60_raw_rows(
                cur, code, start, end, payload["rows"], "baostock"
            )
        conn.commit()
    finally:
        conn.close()


def _minute60_qfq_rows(dsn, code="600519"):
    return _fetch(
        dsn,
        "SELECT trade_date, bar_time, open, high, low, close, preclose, volume,"
        " amount, adjustflag, source, value_origin, qfq_anchor_date,"
        " adjustment_status"
        " FROM stock_minute60_qfq WHERE stock_code=%s"
        " ORDER BY trade_date, bar_time",
        (code,),
    )


def _expected(value: str, ratio: str) -> Decimal:
    return (Decimal(value) * Decimal(ratio)).quantize(Decimal("0.0000000001"), rounding=ROUND_HALF_UP)


# ------------------------------------------------------------------ 初始化


def test_minute60_qfq_init_uses_per_day_daily_ratio_and_inherits_anchor(pg_test):
    code = "600519"
    days = ["20260105", "20260106"]
    _seed_daily(
        pg_test, code, ["20260105", "20260106"], anchor="20260106",
        qfq_close_override=["12.5", "8"], raw_close="10",
    )
    payload = minute60_payload(code, ["2026-01-05", "2026-01-06"])
    _seed_minute60_raw(pg_test, code, payload)

    conn = psycopg2.connect(pg_test)
    try:
        summary = derive_minute60_qfq(
            conn, code, start=MINUTE60_START, end="20261231"
        )
    finally:
        conn.close()

    assert summary["status"] == "derived", summary
    assert summary["derived_rows"] == 8
    assert summary["skipped_dates"] == {}
    assert summary["anchor"] == "20260106"
    rows = _minute60_qfq_rows(pg_test, code)
    assert len(rows) == 8
    day1 = rows[:4]
    day2 = rows[4:]
    assert all(row[0] == "20260105" for row in day1)
    assert all(row[0] == "20260106" for row in day2)
    # 同一交易日 4 根 bar 共用当日日线比值（day1=12.5/10=1.25, day2=8/10=0.8）
    for row in day1:
        assert row[2] == _expected("10.1234567891", "1.25")
        assert row[3] == _expected("10.1234567891", "1.25")
        assert row[4] == _expected("10.1234567891", "1.25")
        assert row[5] == _expected("10.1234567891", "1.25")
    for row in day2:
        assert row[2] == _expected("10.1234567891", "0.8")
        assert row[5] == _expected("10.1234567891", "0.8")
    for row in rows:
        assert row[6] is None  # preclose 恒 NULL（无来源列能力降级）
        assert row[7] == 1000  # volume 不缩放
        assert float(row[8]) == pytest.approx(12.3456789)  # amount 万元口径不变
        assert row[9] == 2  # adjustflag 恒 2（前复权读模型）
        assert row[10] == "baostock"  # source 继承 raw
        assert row[11] == "raw_identity"
        assert row[12] == "20260106"
        assert row[13] is None
    # 日线表未被改写
    daily = _fetch(
        pg_test,
        "SELECT close, qfq_anchor_date, value_origin FROM stock_daily_qfq"
        " WHERE stock_code=%s ORDER BY trade_date",
        (code,),
    )
    assert daily == [
        (Decimal("12.5000000000"), "20260106", "upstream_qfq"),
        (Decimal("8.0000000000"), "20260106", "upstream_qfq"),
    ]


# ------------------------------------------------------------------ 事件重锚边界


def test_minute60_event_reanchors_only_before_ex_date_and_is_idempotent(pg_test):
    code = "600519"
    # 日线锚停在 event 之前；raw minute60 含事件日 T 当天 4 根
    days = ["20260105", "20260106", "20260107"]
    _seed_daily(
        pg_test, code, days, anchor="20260106",
        qfq_close_override=["12", "11", "10"], raw_close="10",
    )
    payload = minute60_payload(
        code, ["2026-01-05", "2026-01-06", "2026-01-07"]
    )
    _seed_minute60_raw(pg_test, code, payload)

    conn = psycopg2.connect(pg_test)
    try:
        first = derive_minute60_qfq(conn, code, start=MINUTE60_START, end="20261231")
    finally:
        conn.close()
    assert first["derived_rows"] == 12
    before = _minute60_qfq_rows(pg_test, code)
    d1_close = before[0][5]
    d2_close = before[4][5]
    t_close = before[8][5]
    assert d1_close == _expected("10.1234567891", "1.2")
    assert d2_close == _expected("10.1234567891", "1.1")
    assert t_close == _expected("10.1234567891", "1.0")
    assert all(row[11] == "raw_identity" for row in before)

    # 提前模拟日线已登记事件（共享 stock_qfq_event 已有该行），不得阻止分钟线缩放
    _exec(
        pg_test,
        "INSERT INTO stock_qfq_event (stock_code, ex_date, fore_latest,"
        " event_factor, source) VALUES (%s,'20260107', 2, 0.5, 'baostock')",
        (code,),
    )
    # 日线锚推进到事件日 T，日线价格仍保持原样（分钟线不得改日线）
    daily_before = _fetch(
        pg_test,
        "SELECT trade_date, close, qfq_anchor_date, adjustment_status"
        " FROM stock_daily_qfq WHERE stock_code=%s ORDER BY trade_date",
        (code,),
    )
    _exec(
        pg_test,
        "UPDATE stock_daily_qfq SET qfq_anchor_date='20260107'"
        " WHERE stock_code=%s",
        (code,),
    )

    conn = psycopg2.connect(pg_test)
    try:
        second = derive_minute60_qfq(
            conn, code, start=MINUTE60_START, end="20261231"
        )
    finally:
        conn.close()
    assert second["status"] == "up_to_date", second
    assert second["events_applied"] == 1
    assert second["reanchored_rows"] == 8
    after = _minute60_qfq_rows(pg_test, code)
    assert len(after) == 12
    # T 之前（前两日 8 根）乘 0.5；T 当天 4 根不缩放
    assert all(row[5] == (before[i][5] * Decimal("0.5")).quantize(Decimal("0.0000000001"), rounding=ROUND_HALF_UP)
               for i, row in enumerate(after[:8]))
    assert all(row[5] == before[i][5] for i, row in enumerate(after[8:], start=8))
    assert all(row[11] == "local_reanchor" for row in after[:8])
    assert all(row[11] == "raw_identity" for row in after[8:])
    assert all(row[12] == "20260107" for row in after)
    # stock_qfq_event 只有一行（ON CONFLICT DO NOTHING 不重复）
    events = _fetch(
        pg_test,
        "SELECT ex_date, event_factor, fore_latest FROM stock_qfq_event"
        " WHERE stock_code=%s",
        (code,),
    )
    assert events == [("20260107", Decimal("0.5"), Decimal("2"))]
    # 日线除锚外未被修改
    daily_after = _fetch(
        pg_test,
        "SELECT trade_date, close, qfq_anchor_date, adjustment_status"
        " FROM stock_daily_qfq WHERE stock_code=%s ORDER BY trade_date",
        (code,),
    )
    assert [row[:2] for row in daily_after] == [row[:2] for row in daily_before]
    assert all(row[3] is None for row in daily_after)
    assert all(row[2] == "20260107" for row in daily_after)

    # 第二次重跑幂等：0 重复缩放、事件条数不变
    conn = psycopg2.connect(pg_test)
    try:
        third = derive_minute60_qfq(
            conn, code, start=MINUTE60_START, end="20261231"
        )
    finally:
        conn.close()
    assert third["events_applied"] == 0
    assert third["reanchored_rows"] == 0
    assert _minute60_qfq_rows(pg_test, code) == after
    assert _fetch(
        pg_test,
        "SELECT count(*) FROM stock_qfq_event WHERE stock_code=%s",
        (code,),
    )[0][0] == 1


def test_minute60_event_failure_marks_pending_and_stops_subsequent_events(
    pg_test, monkeypatch
):
    code = "600519"
    days = ["20260105", "20260106", "20260107"]
    _seed_daily(
        pg_test, code, days, anchor="20260105",
        qfq_close_override=["10", "10", "10"], raw_close="10",
    )
    payload = minute60_payload(
        code, ["2026-01-05", "2026-01-06", "2026-01-07"]
    )
    _seed_minute60_raw(pg_test, code, payload)
    conn = psycopg2.connect(pg_test)
    try:
        initial = derive_minute60_qfq(
            conn, code, start=MINUTE60_START, end="20261231"
        )
    finally:
        conn.close()
    assert initial["derived_rows"] == 12
    base_rows = _minute60_qfq_rows(pg_test, code)
    daily_before = _fetch(
        pg_test,
        "SELECT trade_date, close, qfq_anchor_date, adjustment_status"
        " FROM stock_daily_qfq WHERE stock_code=%s ORDER BY trade_date",
        (code,),
    )

    # 三个未来事件（模拟日线已登记）：E1 成功，E2 失败，E3 必须停止不处理
    for ex_date, factor in (("20260106", "0.5"), ("20260107", "0.25"),
                            ("20260108", "0.125")):
        _exec(
            pg_test,
            "INSERT INTO stock_qfq_event (stock_code, ex_date, fore_latest,"
            " event_factor, source) VALUES (%s,%s, 2, %s, 'baostock')",
            (code, ex_date, Decimal(factor)),
        )

    import qstock_cli.minute60_qfq as m60

    original = m60._scale_minute60_before

    def flaky(cur, stock_code, ex_date, factor):
        if ex_date == "20260107":
            raise RuntimeError("模拟重锚写入失败")
        return original(cur, stock_code, ex_date, factor)

    monkeypatch.setattr(m60, "_scale_minute60_before", flaky)

    conn = psycopg2.connect(pg_test)
    try:
        result = derive_minute60_qfq(
            conn, code, start=MINUTE60_START, end="20261231"
        )
    finally:
        conn.close()

    assert result["status"] == "reanchor_pending", result
    assert result["reanchor_pending"] is True
    assert result["events_applied"] == 1
    assert result["reanchor_failures"][0]["ex_date"] == "20260107"
    rows = _minute60_qfq_rows(pg_test, code)
    assert all(row[13] == "reanchor_pending" for row in rows)
    # E1 已作用于 20260105（4 根），E2/E3 未生效：20260106/20260107 未被 E3 缩放
    assert all(
        row[5] == (base_rows[i][5] * Decimal("0.5")).quantize(Decimal("0.0000000001"), rounding=ROUND_HALF_UP)
        for i, row in enumerate(rows[:4])
    )
    assert all(row[5] == base_rows[i][5] for i, row in enumerate(rows[4:], start=4))
    assert all(row[12] == "20260106" for row in rows)
    # 日线保持原样（未被分钟线链路改写或标 pending）
    daily_after = _fetch(
        pg_test,
        "SELECT trade_date, close, qfq_anchor_date, adjustment_status"
        " FROM stock_daily_qfq WHERE stock_code=%s ORDER BY trade_date",
        (code,),
    )
    assert daily_after == daily_before

    # 失败解除后重试：从水位 20260106 继续应用 E2、E3 并清除 pending
    monkeypatch.setattr(m60, "_scale_minute60_before", original)
    conn = psycopg2.connect(pg_test)
    try:
        recovered = derive_minute60_qfq(
            conn, code, start=MINUTE60_START, end="20261231"
        )
    finally:
        conn.close()
    assert recovered["reanchor_pending"] is False
    assert recovered["events_applied"] == 2
    rows = _minute60_qfq_rows(pg_test, code)
    assert all(row[13] is None for row in rows)
    assert all(row[12] == "20260108" for row in rows)
    expected_0805 = (
        base_rows[0][5] * Decimal("0.5") * Decimal("0.25") * Decimal("0.125")
    ).quantize(Decimal("0.0000000001"), rounding=ROUND_HALF_UP)
    assert rows[0][5] == expected_0805


# ------------------------------------------------------------------ 依赖门禁


def test_minute60_dependency_gate_blocks_daily_pending_and_mixed(pg_test):
    code = "600519"
    days = ["20260105", "20260106"]
    _seed_daily(
        pg_test, code, days, anchor="20260106", qfq_close="12.5",
        raw_close="10", status="reanchor_pending",
    )
    payload = minute60_payload(code, ["2026-01-05", "2026-01-06"])
    _seed_minute60_raw(pg_test, code, payload)
    daily_before = _fetch(
        pg_test,
        "SELECT trade_date, close, adjustflag, adjustment_status, qfq_anchor_date"
        " FROM stock_daily_qfq WHERE stock_code=%s ORDER BY trade_date",
        (code,),
    )
    conn = psycopg2.connect(pg_test)
    try:
        blocked = derive_minute60_qfq(
            conn, code, start=MINUTE60_START, end="20261231"
        )
    finally:
        conn.close()
    assert blocked["status"] == "blocked"
    assert "daily_adjustment_pending" in blocked["blocked_reasons"]
    assert blocked["pending_rows"][0]["adjustment_status"] == "reanchor_pending"
    assert blocked["derived_rows"] == 0
    assert _minute60_qfq_rows(pg_test, code) == []
    assert _fetch(
        pg_test,
        "SELECT trade_date, close, adjustflag, adjustment_status, qfq_anchor_date"
        " FROM stock_daily_qfq WHERE stock_code=%s ORDER BY trade_date",
        (code,),
    ) == daily_before

    # 清除日线 pending，但注入混合隔离（adjustflag=3）→ 仍整票阻断
    _exec(
        pg_test,
        "UPDATE stock_daily_qfq SET adjustment_status=NULL,"
        " adjustflag=CASE WHEN trade_date='20260105' THEN 3 ELSE 2 END"
        " WHERE stock_code=%s",
        (code,),
    )
    conn = psycopg2.connect(pg_test)
    try:
        mixed = derive_minute60_qfq(
            conn, code, start=MINUTE60_START, end="20261231"
        )
    finally:
        conn.close()
    assert mixed["status"] == "blocked"
    assert "mixed_adjustflag" in mixed["blocked_reasons"]
    assert mixed["mixed_trade_date"] == "20260105"
    assert mixed["derived_rows"] == 0
    assert _minute60_qfq_rows(pg_test, code) == []


def test_minute60_missing_or_invalid_daily_ratio_is_skipped_and_disclosed(pg_test):
    code = "600519"
    days = ["20260105", "20260106", "20260107"]
    _seed_daily(
        pg_test, code, ["20260105", "20260106"], anchor="20260106",
        qfq_close="12.5", raw_close_override=["10", "0"],
    )
    payload = minute60_payload(code, ["2026-01-05", "2026-01-06", "2026-01-07"])
    _seed_minute60_raw(pg_test, code, payload)
    conn = psycopg2.connect(pg_test)
    try:
        result = derive_minute60_qfq(
            conn, code, start=MINUTE60_START, end="20261231"
        )
    finally:
        conn.close()
    assert result["derived_rows"] == 4
    assert result["skipped_dates"]["daily_raw_close_invalid"] == ["20260106"]
    assert result["skipped_dates"]["daily_qfq_missing"] == ["20260107"]
    assert result["skipped_reason_counts"] == {
        "daily_raw_close_invalid": 1, "daily_qfq_missing": 1,
    }
    rows = _minute60_qfq_rows(pg_test, code)
    assert {row[0] for row in rows} == {"20260105"}


# ------------------------------------------------------------------ 停牌 4 根全 0


def test_minute60_suspension_zero_bars_preserved_and_stay_zero_after_reanchor(
    pg_test,
):
    code = "600519"
    days = ["20260105", "20260106"]
    _seed_daily(
        pg_test, code, days, anchor="20260106", qfq_close="12.5", raw_close="10",
    )
    payload = minute60_payload(
        code, ["2026-01-05", "2026-01-06"], zero_days={"2026-01-06"}
    )
    _seed_minute60_raw(pg_test, code, payload)
    conn = psycopg2.connect(pg_test)
    try:
        result = derive_minute60_qfq(
            conn, code, start=MINUTE60_START, end="20261231"
        )
    finally:
        conn.close()
    assert result["derived_rows"] == 8
    rows = _minute60_qfq_rows(pg_test, code)
    zero_rows = [row for row in rows if row[0] == "20260106"]
    assert len(zero_rows) == 4  # 停牌日 4 根全 0 行不过滤
    for row in zero_rows:
        assert row[2] == row[3] == row[4] == row[5] == Decimal("0")
        assert row[7] == 0 and float(row[8]) == 0.0
    # 事件重锚：0 价格乘任何因子仍为 0，4 根保留
    conn = psycopg2.connect(pg_test)
    try:
        applied, changed = reanchor_minute60_qfq(
            conn, code, "20260107", Decimal("2"), Decimal("0.5"), "baostock"
        )
    finally:
        conn.close()
    assert applied is True
    assert changed == 8
    rows = _minute60_qfq_rows(pg_test, code)
    zero_rows = [row for row in rows if row[0] == "20260106"]
    assert len(zero_rows) == 4
    for row in zero_rows:
        assert row[2] == row[3] == row[4] == row[5] == Decimal("0")
        assert row[11] == "local_reanchor"
        assert row[13] is None


# ------------------------------------------------------------------ 回填/刷新/追赶固定入口


def test_minute60_backfill_writes_qfq_from_daily_ratio(pg_test, tmp_path):
    code = "600519"
    _seed_daily(
        pg_test, code, ["20260105", "20260106"], anchor="20260106",
        qfq_close_override=["12.5", "8"], raw_close="10",
    )
    adapter = FakeQfqAdapter(minute60_responses={
        code: minute60_payload(code, ["2026-01-05", "2026-01-06"]),
    })
    run_dir = tmp_path / "backfill60"
    result = run_backfill(
        run_dir, adapter, codes=(code,), frequency="60", end=END
    )
    assert result["status"] == "ok", result
    assert result["summary"]["minute60_qfq"]["derived_rows"] == 8
    rows = _minute60_qfq_rows(pg_test, code)
    assert len(rows) == 8
    assert rows[0][5] == _expected("10.1234567891", "1.25")
    assert rows[4][5] == _expected("10.1234567891", "0.8")
    assert all(row[11] == "raw_identity" and row[12] == "20260106" for row in rows)
    # 日线表保持原样
    assert _fetch(
        pg_test,
        "SELECT count(*) FROM stock_daily_qfq WHERE stock_code=%s",
        (code,),
    )[0][0] == 2
    assert _fetch(
        pg_test,
        "SELECT frequency, rows FROM qfq_backfill_commit WHERE stock_code=%s",
        (code,),
    ) == [("60", 8)]


def test_minute60_refresh_populates_qfq_and_resume_skips_upstream(pg_test, tmp_path):
    code = "600519"
    _seed_daily(
        pg_test, code, ["20260105", "20260106"], anchor="20260106",
        qfq_close_override=["12.5", "8"], raw_close="10",
    )
    adapter = FakeQfqAdapter(minute60_responses={
        code: minute60_payload(code, ["2026-01-05", "2026-01-06"]),
    })
    report = tmp_path / "refresh60"
    result = run_qfq_refresh(
        code=code, end="20260110", reason="人工恢复 60 分钟线",
        report_dir=str(report), adapters=[adapter], throttle=0,
        frequency="60", now=NOW,
    )
    assert result["status"] == "ok", result
    assert result["stage"] == "restored"
    assert result["job"] == "qfq-refresh"
    assert adapter.calls == [(code, MINUTE60_START, "20260110")]
    manifest = json.loads((report / "manifest.json").read_text())
    assert manifest["frequency"] == "60"
    assert manifest["start"] == MINUTE60_START
    assert manifest["fields"] == list(MINUTE60_FIELDS)
    rows = _minute60_qfq_rows(pg_test, code)
    assert len(rows) == 8
    assert rows[0][5] == _expected("10.1234567891", "1.25")
    assert rows[4][5] == _expected("10.1234567891", "0.8")
    assert all(row[11] == "raw_identity" for row in rows)
    assert _fetch(
        pg_test, "SELECT count(*) FROM stock_minute60_raw WHERE stock_code=%s",
        (code,),
    )[0][0] == 8

    # 刷新为整窗重建：新响应覆盖既有 qfq 行
    changed = FakeQfqAdapter(minute60_responses={
        code: minute60_payload(
            code, ["2026-01-05"], close="20"
        ),
    })
    _exec(
        pg_test,
        "UPDATE stock_daily_qfq SET close=25 WHERE stock_code=%s"
        " AND trade_date='20260105'",
        (code,),
    )
    report2 = tmp_path / "refresh60-2"
    again = run_qfq_refresh(
        code=code, end="20260110", reason="再次人工恢复",
        start="20260105", report_dir=str(report2),
        adapters=[changed], throttle=0, frequency="60", now=NOW,
    )
    assert again["status"] == "ok", again
    rows = _minute60_qfq_rows(pg_test, code)
    assert len(rows) == 4
    assert rows[0][5] == _expected("20", "2.5")

    # resume：同 manifest 零上游请求
    no_call = NoCallAdapter()
    report3 = tmp_path / "refresh60-resume"
    fresh = run_qfq_refresh(
        code=code, end="20260110", reason="人工恢复 60 分钟线",
        start="20260105", report_dir=str(report3),
        adapters=[FakeQfqAdapter(minute60_responses={
            code: minute60_payload(code, ["2026-01-05"]),
        })], throttle=0, frequency="60", now=NOW,
    )
    assert fresh["status"] == "ok", fresh
    resumed = run_qfq_refresh(
        code="", resume=True, report_dir=str(report3),
        adapters=[no_call], frequency="60", now=NOW,
    )
    assert resumed["status"] == "ok", resumed
    assert no_call.calls == []
    assert resumed["summary"]["skipped_committed"] == 1


def test_minute60_refresh_does_not_clear_daily_pending_and_discloses_block(pg_test, tmp_path):
    code = "600519"
    _seed_daily(
        pg_test, code, ["20260105"], anchor="20260105", qfq_close="12.5",
        raw_close="10", status="factor_unverified",
    )
    adapter = FakeQfqAdapter(minute60_responses={
        code: minute60_payload(code, ["2026-01-05"]),
    })
    result = run_qfq_refresh(
        code=code, end="20260110", reason="pending 票刷新",
        start="20260105", report_dir=str(tmp_path / "refresh-pending"),
        adapters=[adapter], throttle=0, frequency="60", now=NOW,
    )
    assert result["status"] == "ok", result
    # raw 已提交；qfq 被日线 pending 门禁阻断并披露
    assert _fetch(
        pg_test, "SELECT count(*) FROM stock_minute60_raw WHERE stock_code=%s",
        (code,),
    )[0][0] == 4
    assert _minute60_qfq_rows(pg_test, code) == []
    blocked = result["summary"]["minute60_qfq"]["blocked"]
    assert blocked and blocked[0]["stock_code"] == code
    assert "daily_adjustment_pending" in blocked[0]["blocked_reason"]
    # 日线状态与价格未被清理/改写
    daily = _fetch(
        pg_test,
        "SELECT close, adjustment_status FROM stock_daily_qfq"
        " WHERE stock_code=%s",
        (code,),
    )
    assert daily == [(Decimal("12.5000000000"), "factor_unverified")]


def _make_backup(dsn, path):
    tool = shutil.which("pg_dump") or (
        "/Applications/Postgres.app/Contents/Versions/18/bin/pg_dump"
    )
    subprocess.run(
        [tool, dsn, "--format=custom", f"--file={path}"],
        check=True, capture_output=True,
    )


def test_minute60_catchup_from_baseline_populates_qfq_and_resume(
    pg_test, tmp_path, monkeypatch
):
    code = "600519"
    _seed_daily(pg_test, code, ["20240102", "20240103"], anchor="20240103",
                qfq_close="10", raw_close="10")
    baseline = tmp_path / "restore-baseline.json"
    generated = generate_restore_baseline(output=str(baseline))
    assert generated["status"] == "ok", generated
    # 基线之后的新交易日：日线 qfq/raw 已可用，供分钟线比值
    _seed_daily(pg_test, code, ["20240104"], anchor="20240103",
                qfq_close="12.5", raw_close="10")
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    adapter = FakeQfqAdapter(minute60_responses={
        code: minute60_payload(code, ["2024-01-04"]),
    })
    report = tmp_path / "catchup60"
    # 通过 hook 注入 fake：替换模块默认适配器
    monkeypatch.setattr(
        "qstock_cli.minute60_qfq._default_adapter", lambda: adapter
    )
    result = run_frequency_catchup(
        frequency="60", end="20240104", report_dir=str(report),
        backup_path=str(backup), restore_baseline=str(baseline),
        max_runtime_seconds=60, resume=False,
    )
    assert result["status"] == "ok", result
    assert result["frequency"] == "60"
    assert result["start"] == "20240104"
    assert result["committed"] == 1
    assert adapter.calls == [(code, "20240104", "20240104")]
    rows = _minute60_qfq_rows(pg_test, code)
    assert len(rows) == 4
    assert rows[0][5] == _expected("10.1234567891", "1.25")
    assert all(row[12] == "20240103" for row in rows)
    assert _fetch(
        pg_test,
        "SELECT frequency, rows FROM qfq_backfill_commit WHERE stock_code=%s",
        (code,),
    ) == [("60", 4)]
    # 基线文件与日线表未被触碰
    assert json.loads(baseline.read_text())["baseline_date"] == "20240103"
    assert _fetch(
        pg_test, "SELECT count(*) FROM stock_daily_qfq WHERE stock_code=%s",
        (code,),
    )[0][0] == 3

    # resume：已 committed 的票 0 请求跳过
    no_call = NoCallAdapter()
    monkeypatch.setattr(
        "qstock_cli.minute60_qfq._default_adapter", lambda: no_call
    )
    resumed = run_frequency_catchup(
        frequency="60", end="20240104", report_dir=str(report),
        backup_path=str(backup), restore_baseline=str(baseline),
        max_runtime_seconds=60, resume=True,
    )
    assert resumed["status"] == "ok", resumed
    assert resumed["skipped_committed"] == 1
    assert resumed["requests"] == 0
    assert no_call.calls == []

    # resume manifest 篡改 → 拒绝且 0 请求
    manifest_path = report / "minute60-catchup-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["end"] = "20240105"
    manifest_path.write_text(json.dumps(manifest))
    bad = run_frequency_catchup(
        frequency="60", end="20240104", report_dir=str(report),
        backup_path=str(backup), restore_baseline=str(baseline),
        max_runtime_seconds=60, resume=True,
    )
    assert bad["status"] == "error"
    assert bad["error_kind"] == "resume_manifest_mismatch"
    assert bad["requests"] == 0


def test_minute60_catchup_runtime_limit_stops_before_requests(pg_test, tmp_path):
    code = "600519"
    _seed_daily(pg_test, code, ["20240102", "20240103"], anchor="20240103",
                qfq_close="10", raw_close="10")
    baseline = tmp_path / "restore-baseline.json"
    assert generate_restore_baseline(output=str(baseline))["status"] == "ok"
    _seed_daily(pg_test, code, ["20240104"], anchor="20240103",
                qfq_close="12.5", raw_close="10")
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    adapter = FakeQfqAdapter(minute60_responses={
        code: minute60_payload(code, ["2024-01-04"]),
    })
    result = run_frequency_catchup(
        frequency="60", end="20240104", report_dir=str(tmp_path / "rt"),
        backup_path=str(backup), restore_baseline=str(baseline),
        max_runtime_seconds=0, resume=False,
    )
    # 注意 run_frequency_catchup 不注入 adapters；runtime=0 在首请求前即停
    assert result["status"] == "partial_error"
    assert result["stopped"] == "runtime"
    assert result["requests"] == 0
    assert _fetch(
        pg_test, "SELECT count(*) FROM stock_minute60_raw WHERE stock_code=%s",
        (code,),
    )[0][0] == 0


# ------------------------------------------------------------------ 单元：直接事件接口


def test_apply_minute60_event_idempotent_and_validates_positive_factor(pg_test):
    code = "600519"
    _seed_daily(pg_test, code, ["20260105"], anchor="20260105",
                qfq_close="10", raw_close="10")
    payload = minute60_payload(code, ["2026-01-05"])
    _seed_minute60_raw(pg_test, code, payload)
    conn = psycopg2.connect(pg_test)
    try:
        derive_minute60_qfq(conn, code, start=MINUTE60_START, end="20261231")
    finally:
        conn.close()
    conn = psycopg2.connect(pg_test)
    try:
        with pytest.raises(ValueError, match="正数"):
            apply_minute60_event(
                conn.cursor(), code, "20260106", Decimal("1"),
                Decimal("-1"), "baostock",
            )
        with conn:
            with conn.cursor() as cur:
                applied, changed = apply_minute60_event(
                    cur, code, "20260106", Decimal("2"), Decimal("0.5"),
                    "baostock",
                )
            assert (applied, changed) == (True, 4)
        with conn:
            with conn.cursor() as cur:
                again = apply_minute60_event(
                    cur, code, "20260106", Decimal("2"), Decimal("0.5"),
                    "baostock",
                )
            assert again == (False, 0)
    finally:
        conn.close()


def test_scheduler_cli_refresh_60_end_to_end_and_resume_via_manifest(
    pg_test, tmp_path, monkeypatch, capsys
):
    from qstock_cli import scheduler

    code = "600519"
    _seed_daily(
        pg_test, code, ["20260105"], anchor="20260105",
        qfq_close="12.5", raw_close="10",
    )
    adapter = FakeQfqAdapter(minute60_responses={
        code: minute60_payload(code, ["2026-01-05"]),
    })
    monkeypatch.setattr(
        "qstock_cli.qfq_backfill._default_adapter", lambda: adapter
    )
    report = tmp_path / "cli-refresh60"
    rc = scheduler.main([
        "qfq-refresh", "--frequency", "60", "--code", code,
        "--reason", "cli 60 refresh", "--start", "20260105",
        "--end", "20260110", "--report-dir", str(report),
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["status"] == "ok", payload
    assert payload["job"] == "qfq-refresh"
    assert payload["params"]["frequency"] == "60"
    assert adapter.calls == [(code, "20260105", "20260110")]
    rows = _minute60_qfq_rows(pg_test, code)
    assert len(rows) == 4
    assert rows[0][5] == _expected("10.1234567891", "1.25")

    # resume 不带 --frequency：manifest 自述 60，仍走 60 分钟链路且零上游请求
    no_call = NoCallAdapter()
    monkeypatch.setattr(
        "qstock_cli.qfq_backfill._default_adapter", lambda: no_call
    )
    rc = scheduler.main([
        "qfq-refresh", "--resume", "--report-dir", str(report),
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["status"] == "ok", payload
    assert payload["summary"]["skipped_committed"] == 1
    assert no_call.calls == []
    assert _fetch(
        pg_test, "SELECT count(*) FROM stock_minute60_qfq WHERE stock_code=%s",
        (code,),
    )[0][0] == 4
