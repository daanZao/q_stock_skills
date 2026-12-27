"""#451（spec #354）：60 分钟 qfq 上游前复权初始化 + 事件重锚 + 固定入口。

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
    reanchor_minute60_qfq,
    sync_minute60_events,
)
from qstock_cli.qfq_backfill import MINUTE60_FIELDS
from qstock_cli.qfq_catchup_gate import run_frequency_catchup
from qstock_cli.qfq_refresh import run_qfq_refresh
from qstock_cli.qfq_restore_baseline import generate_restore_baseline
from qstock_cli.repository import (
    replace_minute60_qfq_rows,
    replace_minute60_raw_rows,
)

from tests.cli.qfq_workbench import (
    END,
    MINUTE60_START,
    NOW,
    FakeQfqAdapter,
    NoCallAdapter,
    minute60_payload,
    minute60_qfq_payload,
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


def _seed_minute60_qfq(
    dsn, code, payload, *, anchor, start="20260101", end="20261231",
    value_origin="upstream_qfq",
):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            replace_minute60_qfq_rows(
                cur, code, start, end, payload["rows"], "baostock",
                value_origin=value_origin, anchor=anchor,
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


def _seed_daily(dsn, code, days, *, anchor):
    """最小对齐日线水位（restore-baseline 门禁需要 qfq/raw/锚一致）。"""
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            for day in days:
                cur.execute(
                    "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high,"
                    " low, close, preclose, volume, amount, source)"
                    " VALUES (%s,%s,10,10,10,10,10,1000,200000,'baostock')"
                    " ON CONFLICT (stock_code, trade_date) DO NOTHING",
                    (code, day),
                )
                cur.execute(
                    "INSERT INTO stock_daily_qfq (stock_code, trade_date, open, high,"
                    " low, close, preclose, volume, amount, adjustflag, source,"
                    " value_origin, qfq_anchor_date, adjustment_status)"
                    " VALUES (%s,%s,10,10,10,10,10,1000,200000,2,'baostock',"
                    " 'upstream_qfq',%s,NULL)"
                    " ON CONFLICT (stock_code, trade_date) DO NOTHING",
                    (code, day, anchor),
                )
        conn.commit()
    finally:
        conn.close()


def _sync_events(conn, code):
    with conn:
        with conn.cursor() as cur:
            return sync_minute60_events(cur, code)


def _quant(value):
    return Decimal(value).quantize(
        Decimal("0.0000000001"), rounding=ROUND_HALF_UP
    )


# ------------------------------------------------------------------ 初始化


def test_minute60_qfq_init_from_upstream_adjustflag2(pg_test, tmp_path):
    code = "600519"
    raw_payload = minute60_payload(
        code, ["2026-01-05", "2026-01-06"], close="10.1234567891"
    )
    qfq_payload = minute60_qfq_payload(
        code, ["2026-01-05", "2026-01-06"], close="12.5"
    )
    adapter = FakeQfqAdapter(
        minute60_responses={code: raw_payload},
        minute60_qfq_responses={code: qfq_payload},
    )
    # 日线表保持为空：60 分钟 qfq 初始化不得依赖或触碰日线（#451）
    result = run_backfill(
        tmp_path / "backfill60", adapter, codes=(code,),
        frequency="60", end=END,
    )
    assert result["status"] == "ok", result
    assert result["summary"]["minute60_qfq"]["value_origin"] == "upstream_qfq"
    assert result["summary"]["minute60_qfq"]["rows"] == 8
    rows = _minute60_qfq_rows(pg_test, code)
    assert len(rows) == 8
    for row in rows:
        assert row[5] == _quant("12.5")  # qfq 价来自上游 adjustflag=2 响应
        assert row[6] is None  # preclose 恒 NULL（无来源列能力降级）
        assert row[7] == 1000  # volume 不缩放
        assert float(row[8]) == pytest.approx(12.3456789)
        assert row[9] == 2  # adjustflag 恒 2
        assert row[10] == "baostock"
        assert row[11] == "upstream_qfq"
        assert row[12] == "20260106"  # 锚 = 窗口内最后交易日
        assert row[13] is None
    raw_rows = _fetch(
        pg_test,
        "SELECT close FROM stock_minute60_raw WHERE stock_code=%s"
        " ORDER BY trade_date, bar_time",
        (code,),
    )
    assert raw_rows[0][0] == pytest.approx(10.1234567891)
    # 回填/刷新不改动日线表
    assert _fetch(
        pg_test, "SELECT count(*) FROM stock_daily_qfq WHERE stock_code=%s",
        (code,),
    )[0][0] == 0
    assert _fetch(
        pg_test,
        "SELECT frequency, rows FROM qfq_backfill_commit WHERE stock_code=%s",
        (code,),
    ) == [("60", 8)]


def test_minute60_qfq_init_keeps_mixed_adjustflag_3_rows(pg_test, tmp_path):
    # #451（2026-12-27 生产实测 688808）：qfq 请求响应逐行混合 2/3 时原样落库
    code = "688808"
    raw_payload = minute60_payload(code, ["2026-01-05", "2026-01-06"])
    qfq_payload = minute60_qfq_payload(
        code, ["2026-01-05", "2026-01-06"],
        unadjusted_days=["2026-01-05"],
        close="12.5",
    )
    adapter = FakeQfqAdapter(
        minute60_responses={code: raw_payload},
        minute60_qfq_responses={code: qfq_payload},
    )
    result = run_backfill(
        tmp_path / "mixed", adapter, codes=(code,), frequency="60", end=END,
    )
    assert result["status"] == "ok", result
    assert result["summary"]["minute60_qfq"]["rows"] == 8
    rows = _minute60_qfq_rows(pg_test, code)
    assert {(row[0], row[9]) for row in rows} == {
        ("20260105", 3), ("20260106", 2),
    }
    assert all(row[11] == "upstream_qfq" for row in rows)
    assert all(row[5] == _quant("12.5") for row in rows)


# ------------------------------------------------------------------ 事件重锚边界


def test_minute60_event_reanchors_only_before_ex_date_and_is_idempotent(pg_test):
    code = "600519"
    payload = minute60_qfq_payload(
        code, ["2026-01-05", "2026-01-06", "2026-01-07"]
    )
    _seed_minute60_qfq(pg_test, code, payload, anchor="20260106")
    before = _minute60_qfq_rows(pg_test, code)
    _exec(
        pg_test,
        "INSERT INTO stock_qfq_event (stock_code, ex_date, fore_latest,"
        " event_factor, source) VALUES (%s,'20260107', 2, 0.5, 'baostock')",
        (code,),
    )
    conn = psycopg2.connect(pg_test)
    try:
        first = _sync_events(conn, code)
    finally:
        conn.close()
    assert first["events_applied"] == 1
    assert first["reanchored_rows"] == 8
    after = _minute60_qfq_rows(pg_test, code)
    assert len(after) == 12
    for i in range(8):
        assert after[i][5] == _quant(before[i][5] * Decimal("0.5"))
        assert after[i][11] == "local_reanchor"
    for i in range(8, 12):
        assert after[i][5] == before[i][5]
        assert after[i][11] == "upstream_qfq"
    assert all(row[12] == "20260107" for row in after)
    events = _fetch(
        pg_test,
        "SELECT ex_date, event_factor, fore_latest FROM stock_qfq_event"
        " WHERE stock_code=%s",
        (code,),
    )
    assert events == [("20260107", Decimal("0.5"), Decimal("2"))]

    # 第二次同步幂等：0 重复缩放、事件条数不变
    conn = psycopg2.connect(pg_test)
    try:
        third = _sync_events(conn, code)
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
    payload = minute60_qfq_payload(
        code, ["2026-01-05", "2026-01-06", "2026-01-07"]
    )
    _seed_minute60_qfq(pg_test, code, payload, anchor="20260105")
    base_rows = _minute60_qfq_rows(pg_test, code)
    for ex_date, factor in (
        ("20260106", "0.5"), ("20260107", "0.25"), ("20260108", "0.125"),
    ):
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
        result = _sync_events(conn, code)
    finally:
        conn.close()
    assert result["reanchor_pending"] is True
    assert result["events_applied"] == 1
    assert result["failures"][0]["ex_date"] == "20260107"
    rows = _minute60_qfq_rows(pg_test, code)
    assert all(row[13] == "reanchor_pending" for row in rows)
    for i in range(4):
        assert rows[i][5] == _quant(base_rows[i][5] * Decimal("0.5"))
    assert all(rows[i][5] == base_rows[i][5] for i in range(4, 12))
    assert all(row[12] == "20260106" for row in rows)

    # 失败解除后重试：从水位 20260106 继续应用 E2、E3 并清除 pending
    monkeypatch.setattr(m60, "_scale_minute60_before", original)
    conn = psycopg2.connect(pg_test)
    try:
        recovered = _sync_events(conn, code)
    finally:
        conn.close()
    assert recovered["reanchor_pending"] is False
    assert recovered["events_applied"] == 2
    rows = _minute60_qfq_rows(pg_test, code)
    assert all(row[13] is None for row in rows)
    assert all(row[12] == "20260108" for row in rows)
    expected = _quant(
        Decimal(base_rows[0][5]) * Decimal("0.5") * Decimal("0.25")
        * Decimal("0.125")
    )
    assert rows[0][5] == expected


# ------------------------------------------------------------------ 停牌 4 根全 0


def test_minute60_suspension_zero_bars_preserved_and_stay_zero_after_reanchor(
    pg_test,
):
    code = "600519"
    payload = minute60_qfq_payload(
        code, ["2026-01-05", "2026-01-06"], zero_days={"2026-01-06"}
    )
    _seed_minute60_qfq(pg_test, code, payload, anchor="20260106")
    rows = _minute60_qfq_rows(pg_test, code)
    zero_rows = [row for row in rows if row[0] == "20260106"]
    assert len(zero_rows) == 4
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


def test_minute60_backfill_writes_qfq_from_upstream_payload(pg_test, tmp_path):
    code = "600519"
    raw_payload = minute60_payload(
        code, ["2026-01-05", "2026-01-06"], close="10.1234567891"
    )
    qfq_payload = minute60_qfq_payload(
        code, ["2026-01-05", "2026-01-06"], close="12.5"
    )
    adapter = FakeQfqAdapter(
        minute60_responses={code: raw_payload},
        minute60_qfq_responses={code: qfq_payload},
    )
    run_dir = tmp_path / "backfill60"
    result = run_backfill(
        run_dir, adapter, codes=(code,), frequency="60", end=END
    )
    assert result["status"] == "ok", result
    # 每票两次上游请求：raw(adjustflag=3) + qfq(adjustflag=2)
    assert len(adapter.calls) == 2
    rows = _minute60_qfq_rows(pg_test, code)
    assert len(rows) == 8
    assert all(row[5] == _quant("12.5") for row in rows)
    assert all(row[11] == "upstream_qfq" and row[12] == "20260106" for row in rows)
    assert _fetch(
        pg_test,
        "SELECT status, rows FROM collection_log"
        " WHERE trade_date=%s AND section='stock_minute60_raw'"
        " ORDER BY id DESC LIMIT 1",
        (END,),
    ) == [("ok", 8)]


def test_minute60_refresh_populates_qfq_and_resume_skips_upstream(pg_test, tmp_path):
    code = "600519"
    raw_payload = minute60_payload(code, ["2026-01-05", "2026-01-06"])
    qfq_payload = minute60_qfq_payload(
        code, ["2026-01-05", "2026-01-06"], close="12.5"
    )
    adapter = FakeQfqAdapter(
        minute60_responses={code: raw_payload},
        minute60_qfq_responses={code: qfq_payload},
    )
    report = tmp_path / "refresh60"
    result = run_qfq_refresh(
        code=code, end="20260110", reason="人工恢复 60 分钟线",
        report_dir=str(report), adapters=[adapter], throttle=0,
        frequency="60", now=NOW,
    )
    assert result["status"] == "ok", result
    assert result["stage"] == "restored"
    assert result["job"] == "qfq-refresh"
    assert adapter.calls == [
        (code, MINUTE60_START, "20260110"),
        (code, MINUTE60_START, "20260110"),
    ]
    manifest = json.loads((report / "manifest.json").read_text())
    assert manifest["frequency"] == "60"
    assert manifest["start"] == MINUTE60_START
    assert manifest["fields"] == list(MINUTE60_FIELDS)
    rows = _minute60_qfq_rows(pg_test, code)
    assert len(rows) == 8
    assert all(row[5] == _quant("12.5") for row in rows)
    assert all(row[11] == "upstream_qfq" for row in rows)
    assert _fetch(
        pg_test, "SELECT count(*) FROM stock_minute60_raw WHERE stock_code=%s",
        (code,),
    )[0][0] == 8

    # 刷新为整窗重建：新响应覆盖既有 qfq 行
    changed = FakeQfqAdapter(
        minute60_responses={code: minute60_payload(code, ["2026-01-05"])},
        minute60_qfq_responses={
            code: minute60_qfq_payload(code, ["2026-01-05"], close="20"),
        },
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
    assert rows[0][5] == _quant("20")

    # resume：同 manifest 零上游请求
    no_call = NoCallAdapter()
    report3 = tmp_path / "refresh60-resume"
    fresh = run_qfq_refresh(
        code=code, end="20260110", reason="人工恢复 60 分钟线",
        start="20260105", report_dir=str(report3),
        adapters=[FakeQfqAdapter(
            minute60_responses={code: minute60_payload(code, ["2026-01-05"])},
            minute60_qfq_responses={
                code: minute60_qfq_payload(code, ["2026-01-05"]),
            },
        )], throttle=0, frequency="60", now=NOW,
    )
    assert fresh["status"] == "ok", fresh
    resumed = run_qfq_refresh(
        code="", resume=True, report_dir=str(report3),
        adapters=[no_call], frequency="60", now=NOW,
    )
    assert resumed["status"] == "ok", resumed
    assert no_call.calls == []
    assert resumed["summary"]["skipped_committed"] == 1


def test_minute60_refresh_ignores_daily_pending_and_does_not_modify_daily(
    pg_test, tmp_path
):
    """#451：分钟 qfq 不再依赖日线，日线 pending/混合隔离不再阻断也不被清除。"""
    code = "600519"
    _exec(
        pg_test,
        "INSERT INTO stock_daily_qfq (stock_code, trade_date, open, high, low,"
        " close, preclose, volume, amount, adjustflag, source, value_origin,"
        " qfq_anchor_date, adjustment_status)"
        " VALUES (%s,'20260105',10,10,10,10,10,1000,200000,3,'baostock',"
        " 'upstream_qfq','20260105','factor_unverified')",
        (code,),
    )
    raw_payload = minute60_payload(code, ["2026-01-05"])
    qfq_payload = minute60_qfq_payload(code, ["2026-01-05"], close="12.5")
    adapter = FakeQfqAdapter(
        minute60_responses={code: raw_payload},
        minute60_qfq_responses={code: qfq_payload},
    )
    result = run_qfq_refresh(
        code=code, end="20260110", reason="pending 票刷新",
        start="20260105", report_dir=str(tmp_path / "refresh-pending"),
        adapters=[adapter], throttle=0, frequency="60", now=NOW,
    )
    assert result["status"] == "ok", result
    assert _fetch(
        pg_test, "SELECT count(*) FROM stock_minute60_raw WHERE stock_code=%s",
        (code,),
    )[0][0] == 4
    rows = _minute60_qfq_rows(pg_test, code)
    assert len(rows) == 4
    assert all(row[5] == _quant("12.5") and row[11] == "upstream_qfq" for row in rows)
    # 日线状态与价格未被清理/改写
    daily = _fetch(
        pg_test,
        "SELECT close, adjustflag, adjustment_status FROM stock_daily_qfq"
        " WHERE stock_code=%s",
        (code,),
    )
    assert daily == [(Decimal("10.0000000000"), 3, "factor_unverified")]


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
    _seed_daily(pg_test, code, ["20240102", "20240103"], anchor="20240103")
    baseline = tmp_path / "restore-baseline.json"
    generated = generate_restore_baseline(output=str(baseline))
    assert generated["status"] == "ok", generated
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    adapter = FakeQfqAdapter(
        minute60_responses={code: minute60_payload(code, ["2024-01-04"])},
        minute60_qfq_responses={
            code: minute60_qfq_payload(code, ["2024-01-04"], close="12.5"),
        },
    )
    report = tmp_path / "catchup60"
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
    assert result["qfq_rows"] == 4
    assert adapter.calls == [
        (code, "20240104", "20240104"),
        (code, "20240104", "20240104"),
    ]
    rows = _minute60_qfq_rows(pg_test, code)
    assert len(rows) == 4
    assert all(row[5] == _quant("12.5") for row in rows)
    assert all(row[11] == "upstream_qfq" and row[12] == "20240104" for row in rows)
    assert _fetch(
        pg_test,
        "SELECT frequency, rows FROM qfq_backfill_commit WHERE stock_code=%s",
        (code,),
    ) == [("60", 4)]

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
    _seed_daily(pg_test, code, ["20240102", "20240103"], anchor="20240103")
    baseline = tmp_path / "restore-baseline.json"
    assert generate_restore_baseline(output=str(baseline))["status"] == "ok"
    backup = tmp_path / "backup.dump"
    _make_backup(pg_test, backup)
    result = run_frequency_catchup(
        frequency="60", end="20240104", report_dir=str(tmp_path / "rt"),
        backup_path=str(backup), restore_baseline=str(baseline),
        max_runtime_seconds=0, resume=False,
    )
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
    payload = minute60_qfq_payload(code, ["2026-01-05"])
    _seed_minute60_qfq(pg_test, code, payload, anchor="20260105")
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
    adapter = FakeQfqAdapter(
        minute60_responses={code: minute60_payload(code, ["2026-01-05"])},
        minute60_qfq_responses={
            code: minute60_qfq_payload(code, ["2026-01-05"], close="12.5"),
        },
    )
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
    assert len(adapter.calls) == 2
    rows = _minute60_qfq_rows(pg_test, code)
    assert len(rows) == 4
    assert all(row[5] == _quant("12.5") for row in rows)
    assert all(row[11] == "upstream_qfq" for row in rows)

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
