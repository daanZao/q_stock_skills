"""#364（T3，spec #354）：回填骨架频率参数化——哈希/校验/manifest/preflight/
提交台账/`--resume`/`--frequency` 接线（ADR 0030）。"""

import json
from datetime import date, timedelta

import psycopg2
import pytest

from qstock_cli.qfq_backfill import (
    DEFAULT_FREQUENCY,
    FIELDS,
    FIELDS_TEXT,
    FREQUENCIES,
    MINUTE60_FIELDS,
    MINUTE60_HASH_FIELDS,
    WEEKLY_FIELDS,
    Universe,
    build_manifest,
    business_hash,
    frequency_config,
    run_qfq_backfill,
    select_universe,
    validate_manifest_for_resume,
    validate_qfq_payload,
)
from qstock_cli.repository import upsert_stock_list
from qstock_core.read_model.repository import (
    select_qfq_business_rows,
    select_qfq_commit,
)

from tests.cli.qfq_workbench import (
    END,
    MINUTE60_START,
    NOW,
    START,
    FakeQfqAdapter,
    NoCallAdapter,
    days_from,
    minute60_payload,
    minute60_qfq_payload,
    qfq_payload,
    run_backfill,
    weekly_payload,
)

TOOL = "qfq-backfill"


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


def _manifest(**overrides):
    kwargs = dict(
        run_id="qfq-freq",
        created_at=NOW,
        db_id="db-hash",
        start=START,
        end=END,
        universe=Universe(codes=("000001", "600519"), excluded=()),
        universe_mode="codes",
        limit=None,
        throttle=1.5,
        max_runtime_seconds=600,
        production_enabled=False,
    )
    kwargs.update(overrides)
    return build_manifest(**kwargs)


# ------------------------------------------------------------------ 频率配置/哈希


def test_frequency_config_matches_adapter_fieldsets_and_keys():
    from qstock_cli.adapters import baostock_adapter as adapter

    assert list(MINUTE60_FIELDS) == adapter._MINUTE60_FIELDS.split(",")
    assert list(WEEKLY_FIELDS) == adapter._WEEKLY_FIELDS.split(",")
    assert FREQUENCIES == ("d", "w", "60")

    daily = frequency_config("d")
    assert daily.fields == FIELDS
    assert daily.hash_fields[0] == "trade_date"
    assert "bar_time" not in daily.hash_fields
    assert daily.business_key == ("trade_date",)
    assert daily.adjustflag == 2
    assert daily.business_table == "stock_daily_qfq"

    minute60 = frequency_config("60")
    assert minute60.business_key == ("trade_date", "bar_time")
    assert minute60.hash_fields == MINUTE60_HASH_FIELDS
    assert "bar_time" in minute60.hash_fields
    assert "adjustflag" not in minute60.hash_fields
    assert minute60.adjustflag == 3
    assert minute60.business_table == "stock_minute60_raw"
    assert minute60.production_starts == (MINUTE60_START,)
    assert minute60.default_start == MINUTE60_START

    weekly = frequency_config("w")
    assert weekly.fields == WEEKLY_FIELDS
    assert weekly.business_key == ("trade_date",)
    assert weekly.business_table == "stock_weekly_qfq"
    assert weekly.supports_backfill is False
    with pytest.raises(ValueError, match="不支持的 frequency"):
        frequency_config("5")


def test_minute60_business_hash_orders_four_bars_and_includes_bar_time():
    payload = minute60_payload("600519", ["2026-01-05", "2026-01-06"])
    rows = payload["rows"]
    baseline = business_hash(rows, "60")
    assert business_hash(list(reversed(rows)), "60") == baseline
    # 同日 4 根 bar 顺序打乱也归一（按 (trade_date, bar_time) 排序）
    shuffled = rows[4:] + list(reversed(rows[:4]))
    assert business_hash(shuffled, "60") == baseline
    # bar_time 变更必须改变哈希（进入业务键/哈希字段）
    mutated = [dict(row) for row in rows]
    mutated[0]["bar_time"] = "20260105140000000"
    assert business_hash(mutated, "60") != baseline
    # 日线默认哈希接口保持原有形状
    daily_rows = [
        {"trade_date": "20240102", "open": 1, "high": 1, "low": 1, "close": 1,
         "preclose": 1, "volume": 1, "amount": 1, "adjustflag": 2,
         "turnover_rate": 1, "tradestatus": 1, "change_percent": 0,
         "isST": 0, "source": "baostock", "value_origin": "upstream_qfq",
         "qfq_anchor_date": "20240102", "adjustment_status": None},
    ]
    assert business_hash(daily_rows) == business_hash(daily_rows, "d")


# ------------------------------------------------------------------ 响应校验


def test_validate_minute60_accepts_four_bars_including_zero_suspension_day():
    payload = minute60_payload(
        "600519", ["2026-01-05", "2026-01-06"], zero_days={"2026-01-06"}
    )
    result = validate_qfq_payload(
        stock_code="600519", start=MINUTE60_START, end=END, source="baostock",
        fields=payload["fields"], raw_rows=payload["raw_rows"],
        mapped_rows=payload["rows"], pages=payload["pages"], frequency="60",
    )
    assert result["ok"] is True, result
    assert result["count"] == 8
    assert result["first_date"] == "20260105"
    assert result["last_date"] == "20260106"
    assert result["anchor"] == "20260106"
    assert result["completeness"] == "complete"
    assert result["bar_completeness"]["complete"] is True
    assert result["bar_completeness"]["days"] == {
        "20260105": 4, "20260106": 4,
    }
    assert result["null_counts"]["is_st"] == 8  # 无来源列能力降级：显式 NULL
    # raw 事实表无 value_origin/qfq_anchor_date/adjustment_status 元数据
    assert "value_origin" not in result["rows"][0]
    assert result["rows"][0]["source"] == "baostock"
    # 停牌日 4 根全 0 行原样保留、不被拒绝或过滤
    zero_rows = [r for r in result["rows"] if r["trade_date"] == "20260106"]
    assert len(zero_rows) == 4
    assert all(r["close"] == 0 and r["volume"] == 0 for r in zero_rows)


def test_validate_minute60_rejects_partial_day_duplicate_and_wrong_fields():
    payload = minute60_payload("600519", ["2026-01-05"])
    partial = validate_qfq_payload(
        stock_code="600519", start=MINUTE60_START, end=END, source="baostock",
        fields=payload["fields"], raw_rows=payload["raw_rows"][:3],
        mapped_rows=payload["rows"][:3], pages=1, frequency="60",
    )
    assert partial["ok"] is False
    assert partial["error_kind"] == "completeness_unverified"
    assert partial["bar_completeness"]["missing_bars"] == {
        "20260105": ["150000000"],
    }

    duplicate_rows = list(payload["rows"]) + [dict(payload["rows"][0])]
    duplicate_raw = list(payload["raw_rows"]) + [list(payload["raw_rows"][0])]
    duplicate = validate_qfq_payload(
        stock_code="600519", start=MINUTE60_START, end=END, source="baostock",
        fields=payload["fields"], raw_rows=duplicate_raw,
        mapped_rows=duplicate_rows, pages=1, frequency="60",
    )
    assert duplicate["ok"] is False
    assert any("重复" in error for error in duplicate["errors"])

    daily_fields = validate_qfq_payload(
        stock_code="600519", start=MINUTE60_START, end=END, source="baostock",
        fields=list(FIELDS), raw_rows=payload["raw_rows"],
        mapped_rows=payload["rows"], pages=1, frequency="60",
    )
    assert daily_fields["ok"] is False
    assert any("fields 不一致" in error for error in daily_fields["errors"])

    wrong_flag_raw = [list(row) for row in payload["raw_rows"]]
    wrong_flag_raw[0][-1] = "2"
    wrong_flag = validate_qfq_payload(
        stock_code="600519", start=MINUTE60_START, end=END, source="baostock",
        fields=payload["fields"], raw_rows=wrong_flag_raw,
        mapped_rows=payload["rows"], pages=1, frequency="60",
    )
    assert wrong_flag["ok"] is False
    assert wrong_flag["error_kind"] == "invalid_response"
    assert any("adjustflag" in error for error in wrong_flag["errors"])


def test_validate_minute60_qfq_accepts_mixed_adjustflag_2_and_3():
    # #451（2026-12-27 生产实测 688808）：qfq 请求逐行允许上游返回 2/3，原样保留
    payload = minute60_qfq_payload(
        "688808", ["2026-01-05", "2026-01-06"],
        unadjusted_days=["2026-01-05"],
    )
    result = validate_qfq_payload(
        stock_code="688808", start=MINUTE60_START, end=END, source="baostock",
        fields=payload["fields"], raw_rows=payload["raw_rows"],
        mapped_rows=payload["rows"], pages=payload["pages"], frequency="60",
        adjustflag=2, value_origin="upstream_qfq",
    )
    assert result["ok"] is True, result["errors"]
    flags = {(r["trade_date"], r["adjustflag"]) for r in result["rows"]}
    assert flags == {("20260105", 3), ("20260106", 2)}

    other_raw = [list(row) for row in payload["raw_rows"]]
    other_raw[0][-1] = "1"  # 1=后复权：不在 2/3 允许集
    other = validate_qfq_payload(
        stock_code="688808", start=MINUTE60_START, end=END, source="baostock",
        fields=payload["fields"], raw_rows=other_raw,
        mapped_rows=payload["rows"], pages=payload["pages"], frequency="60",
        adjustflag=2, value_origin="upstream_qfq",
    )
    assert other["ok"] is False
    assert other["error_kind"] == "invalid_response"
    assert any("adjustflag" in error for error in other["errors"])


def test_validate_minute60_multi_page_requires_page_proof():
    days = [
        (date(2024, 1, 1) + timedelta(days=index)).strftime("%Y-%m-%d")
        for index in range(501)
    ]
    payload = minute60_payload("600519", days)
    assert len(payload["raw_rows"]) == 2004
    assert payload["pages"] == 2
    complete = validate_qfq_payload(
        stock_code="600519", start="20240101", end=END, source="baostock",
        fields=payload["fields"], raw_rows=payload["raw_rows"],
        mapped_rows=payload["rows"], pages=2, frequency="60",
    )
    assert complete["ok"] is True, complete["errors"][:3]
    assert complete["count"] == 2004
    assert complete["pages"] == 2
    truncated = validate_qfq_payload(
        stock_code="600519", start="20240101", end=END, source="baostock",
        fields=payload["fields"], raw_rows=payload["raw_rows"],
        mapped_rows=payload["rows"], pages=1, frequency="60",
    )
    assert truncated["ok"] is False
    assert truncated["error_kind"] == "completeness_unverified"


def test_validate_weekly_payload_fields_duplicate_and_origin():
    payload = weekly_payload("600519", ["2024-01-05", "2024-01-12"])
    result = validate_qfq_payload(
        stock_code="600519", start=START, end=END, source="baostock",
        fields=payload["fields"], raw_rows=payload["raw_rows"],
        mapped_rows=payload["rows"], pages=1, frequency="w",
    )
    assert result["ok"] is True, result
    assert result["frequency"] == "w"
    assert result["anchor"] == "20240112"
    assert result["rows"][0]["value_origin"] == "upstream_weekly"
    assert result["rows"][0]["source"] == "baostock"

    duplicate = weekly_payload("600519", ["2024-01-05", "2024-01-05"])
    bad = validate_qfq_payload(
        stock_code="600519", start=START, end=END, source="baostock",
        fields=duplicate["fields"], raw_rows=duplicate["raw_rows"],
        mapped_rows=duplicate["rows"], pages=1, frequency="w",
    )
    assert bad["ok"] is False
    assert any("重复" in error for error in bad["errors"])

    wrong_fields = validate_qfq_payload(
        stock_code="600519", start=START, end=END, source="baostock",
        fields=list(FIELDS), raw_rows=payload["raw_rows"],
        mapped_rows=payload["rows"], pages=1, frequency="w",
    )
    assert wrong_fields["ok"] is False
    assert any("fields 不一致" in error for error in wrong_fields["errors"])


def test_validate_daily_default_frequency_unchanged():
    payload = qfq_payload("600519", ["2024-01-02"])
    result = validate_qfq_payload(
        stock_code="600519", start=START, end=END, source="baostock",
        fields=payload["fields"], raw_rows=payload["raw_rows"],
        mapped_rows=payload["rows"], pages=payload["pages"],
    )
    assert result["ok"] is True
    assert result["frequency"] == "d"
    assert result["rows"][0]["value_origin"] == "upstream_qfq"
    assert "bar_completeness" not in result


# ------------------------------------------------------------------ manifest


def test_build_manifest_frequency_fields_and_resume_validation():
    daily = _manifest()
    assert daily["frequency"] == "d"
    assert daily["fields"] == list(FIELDS)
    assert daily["fields_text"] == FIELDS_TEXT
    assert daily["adjustflag"] == 2
    assert daily["business_key"] == ["trade_date"]

    minute60 = _manifest(frequency="60")
    assert minute60["frequency"] == "60"
    assert minute60["fields"] == list(MINUTE60_FIELDS)
    assert minute60["adjustflag"] == 3
    assert minute60["business_key"] == ["trade_date", "bar_time"]

    weekly = _manifest(frequency="w")
    assert weekly["frequency"] == "w"
    assert weekly["fields"] == list(WEEKLY_FIELDS)
    assert weekly["adjustflag"] == 2

    validate_manifest_for_resume(daily, db_id="db-hash")
    validate_manifest_for_resume(minute60, db_id="db-hash", frequency="60")
    validate_manifest_for_resume(weekly, db_id="db-hash", frequency="w")

    legacy = dict(daily)
    del legacy["frequency"]
    validate_manifest_for_resume(legacy, db_id="db-hash")
    validate_manifest_for_resume(legacy, db_id="db-hash", frequency="d")

    with pytest.raises(ValueError, match="frequency"):
        validate_manifest_for_resume(minute60, db_id="db-hash", frequency="d")
    with pytest.raises(ValueError, match="frequency"):
        validate_manifest_for_resume(legacy, db_id="db-hash", frequency="60")
    tampered_fields = dict(minute60, fields=list(FIELDS))
    with pytest.raises(ValueError, match="fields"):
        validate_manifest_for_resume(tampered_fields, db_id="db-hash")
    bad_frequency = dict(daily, frequency="5")
    with pytest.raises(ValueError, match="不支持"):
        validate_manifest_for_resume(bad_frequency, db_id="db-hash")


# ------------------------------------------------------------------ 60 分钟提交


def test_minute60_backfill_commits_raw_ledger_and_readback_hash(pg_test, tmp_path):
    adapter = FakeQfqAdapter(minute60_responses={
        "600519": minute60_payload(
            "600519", ["2026-01-05", "2026-01-06"], zero_days={"2026-01-06"}
        ),
    })
    run_dir = tmp_path / "run60"
    out = run_backfill(run_dir, adapter, codes=("600519",), frequency="60")

    assert out["status"] == "ok", out
    assert out["stage"] == "ingested"
    # #451：每票两次上游请求（raw adjustflag=3 + qfq adjustflag=2）
    assert adapter.calls == [
        ("600519", MINUTE60_START, END),
        ("600519", MINUTE60_START, END),
    ]

    rows = _fetch(
        pg_test,
        "SELECT trade_date, bar_time, close, volume, amount, source, preclose,"
        " is_st, turnover_rate, change_percent, tradestatus"
        " FROM stock_minute60_raw WHERE stock_code='600519'"
        " ORDER BY trade_date, bar_time",
    )
    assert len(rows) == 8
    assert [row[1] for row in rows[:4]] == [
        "20260105103000000", "20260105113000000",
        "20260105140000000", "20260105150000000",
    ]
    assert rows[0][0] == "20260105"
    assert float(rows[0][2]) == pytest.approx(10.1234567891)
    assert rows[0][3] == 1000
    assert float(rows[0][4]) == pytest.approx(12.3456789)  # 元 → 万元
    assert rows[0][5] == "baostock"
    assert rows[0][6] is None and rows[0][7] is None
    assert rows[0][8] is None and rows[0][9] is None and rows[0][10] is None
    # 停牌日 4 根全 0 行原样落库
    zero_rows = rows[4:]
    assert all(row[0] == "20260106" for row in zero_rows)
    assert all(float(row[2]) == 0.0 and row[3] == 0 for row in zero_rows)

    assert _fetch(pg_test, "SELECT count(*) FROM stock_daily_qfq")[0][0] == 0
    # #451：60 分钟 qfq 由上游 adjustflag=2 响应写入（8 行，value_origin=upstream_qfq）
    assert _fetch(
        pg_test,
        "SELECT count(*), count(*) FILTER (WHERE value_origin='upstream_qfq')"
        " FROM stock_minute60_qfq",
    )[0] == (8, 8)

    ledger = _fetch(
        pg_test,
        "SELECT frequency, rows, first_date, last_date, anchor_date,"
        " window_start, window_end, target_hash"
        " FROM qfq_backfill_commit WHERE stock_code='600519'",
    )
    assert len(ledger) == 1
    assert ledger[0][0] == "60"
    assert ledger[0][1] == 8
    assert ledger[0][2] == "20260105"
    assert ledger[0][3] == "20260106"
    assert ledger[0][4] == "20260106"
    assert ledger[0][5] == MINUTE60_START and ledger[0][6] == END
    target_hash = ledger[0][7]

    assert _fetch(
        pg_test,
        "SELECT count(*) FROM collection_log WHERE section='stock_minute60_raw'",
    )[0][0] == 1
    assert _fetch(
        pg_test,
        "SELECT count(*) FROM collection_log WHERE section='stock_daily_qfq'",
    )[0][0] == 0

    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert manifest["frequency"] == "60"
    assert manifest["fields"] == list(MINUTE60_FIELDS)
    assert manifest["adjustflag"] == 3
    assert manifest["business_key"] == ["trade_date", "bar_time"]
    assert manifest["start"] == MINUTE60_START

    validation = json.loads(
        (run_dir / "stocks" / "600519" / "validation.json").read_text()
    )
    assert validation["frequency"] == "60"
    assert validation["count"] == 8
    assert validation["pages"] == 1
    assert validation["completeness"] == "complete"
    assert validation["bar_completeness"]["complete"] is True

    commit = json.loads(
        (run_dir / "stocks" / "600519" / "commit.json").read_text()
    )
    assert commit["state"] == "committed"
    assert commit["target_hash"] == target_hash

    preflight = json.loads((run_dir / "preflight.json").read_text())
    assert preflight["frequency"] == "60"
    assert preflight["write_tables"] == [
        "stock_minute60_raw", "stock_minute60_qfq", "qfq_backfill_commit", "collection_log",
    ]
    # #451：60 分钟每票两次逻辑查询（raw + qfq），预检估算相应翻倍
    assert preflight["request_estimate"]["logical_queries"] == 2
    assert preflight["request_estimate"]["pages_estimate"] == 2.0

    conn = psycopg2.connect(pg_test)
    try:
        readback = select_qfq_business_rows(
            conn, "600519", MINUTE60_START, END, frequency="60"
        )
        assert business_hash(readback, "60") == target_hash
        ledger_row = select_qfq_commit(
            conn, manifest["run_id"], "600519", frequency="60"
        )
        assert ledger_row is not None
        assert ledger_row["frequency"] == "60"
        assert ledger_row["target_hash"] == target_hash
        assert select_qfq_commit(conn, manifest["run_id"], "600519") is None
    finally:
        conn.close()


def test_minute60_resume_committed_skips_with_zero_requests(pg_test, tmp_path):
    adapter = FakeQfqAdapter(minute60_responses={
        "600519": minute60_payload("600519", ["2026-01-05", "2026-01-06"]),
    })
    run_dir = tmp_path / "run60"
    assert run_backfill(
        run_dir, adapter, codes=("600519",), frequency="60"
    )["status"] == "ok"

    no_call = NoCallAdapter()
    out = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[no_call], now=NOW
    )
    assert out["status"] == "ok", out
    assert no_call.calls == []
    assert out["summary"]["skipped_committed"] == 1
    assert out["summary"]["this_run_requests"] == 0
    assert out["summary"]["requests"] == 1
    assert _fetch(
        pg_test, "SELECT count(*) FROM stock_minute60_raw WHERE stock_code='600519'"
    )[0][0] == 8

    # 显式给出与 manifest 一致的 frequency 也通过
    explicit = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[NoCallAdapter()],
        now=NOW, frequency="60",
    )
    assert explicit["status"] == "ok", explicit


def test_minute60_resume_fetched_valid_commits_without_upstream(
    pg_test, tmp_path, monkeypatch
):
    import qstock_cli.qfq_backfill as qb

    original = qb._commit_stock

    def boom(*args, **kwargs):
        raise RuntimeError("模拟提交前崩溃")

    monkeypatch.setattr(qb, "_commit_stock", boom)
    adapter = FakeQfqAdapter(minute60_responses={
        "600519": minute60_payload("600519", ["2026-01-05"]),
    })
    run_dir = tmp_path / "run60"
    first = run_backfill(run_dir, adapter, codes=("600519",), frequency="60")
    assert first["status"] == "error"
    assert _fetch(pg_test, "SELECT count(*) FROM stock_minute60_raw")[0][0] == 0
    state = json.loads(
        (run_dir / "stocks" / "600519" / "state.json").read_text()
    )
    assert state["state"] == "fetched_valid"

    monkeypatch.setattr(qb, "_commit_stock", original)
    no_call = NoCallAdapter()
    second = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[no_call], now=NOW
    )
    assert second["status"] == "ok", second
    assert no_call.calls == []
    assert _fetch(pg_test, "SELECT count(*) FROM stock_minute60_raw")[0][0] == 4
    assert _fetch(
        pg_test,
        "SELECT count(*) FROM qfq_backfill_commit WHERE frequency='60'",
    )[0][0] == 1


def test_minute60_resume_committing_recovers_with_ledger_hash(pg_test, tmp_path):
    adapter = FakeQfqAdapter(minute60_responses={
        "600519": minute60_payload("600519", ["2026-01-05", "2026-01-06"]),
    })
    run_dir = tmp_path / "run60"
    assert run_backfill(
        run_dir, adapter, codes=("600519",), frequency="60"
    )["status"] == "ok"

    stock = run_dir / "stocks" / "600519"
    commit = json.loads((stock / "commit.json").read_text())
    state = json.loads((stock / "state.json").read_text())
    state["state"] = "committing"
    state["target_hash"] = commit["target_hash"]
    state["pre_hash"] = commit["pre_hash"]
    (stock / "state.json").write_text(json.dumps(state))
    (stock / "commit.json").unlink()

    no_call = NoCallAdapter()
    out = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[no_call], now=NOW
    )
    assert out["status"] == "ok", out
    assert no_call.calls == []
    recovered = json.loads((stock / "commit.json").read_text())
    assert recovered["state"] == "committed"
    assert recovered["recovered"] is True
    assert recovered["rows"] == 8
    assert recovered["first_date"] == "20260105"
    assert recovered["last_date"] == "20260106"


def test_minute60_checkpoint_conflict_does_not_refetch(pg_test, tmp_path):
    adapter = FakeQfqAdapter(minute60_responses={
        "600519": minute60_payload("600519", ["2026-01-05", "2026-01-06"]),
    })
    run_dir = tmp_path / "run60"
    assert run_backfill(
        run_dir, adapter, codes=("600519",), frequency="60"
    )["status"] == "ok"
    _exec(
        pg_test,
        "UPDATE stock_minute60_raw SET close = close + 1"
        " WHERE stock_code='600519' AND bar_time='20260105103000000'",
    )

    stock = run_dir / "stocks" / "600519"
    commit = json.loads((stock / "commit.json").read_text())
    state = json.loads((stock / "state.json").read_text())
    state["state"] = "committing"
    state["target_hash"] = commit["target_hash"]
    state["pre_hash"] = commit["pre_hash"]
    (stock / "state.json").write_text(json.dumps(state))
    (stock / "commit.json").unlink()

    no_call = NoCallAdapter()
    out = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[no_call], now=NOW
    )
    assert out["status"] != "ok"
    assert no_call.calls == []
    assert "checkpoint_conflict" in (run_dir / "failures.csv").read_text()
    # 不覆盖冲突现场
    value = _fetch(
        pg_test,
        "SELECT close FROM stock_minute60_raw"
        " WHERE stock_code='600519' AND bar_time='20260105103000000'",
    )[0][0]
    assert float(value) == pytest.approx(11.1234567891)


def test_minute60_resume_rejects_frequency_manifest_mismatch(pg_test, tmp_path):
    adapter = FakeQfqAdapter(minute60_responses={
        "600519": minute60_payload("600519", ["2026-01-05"]),
    })
    run_dir = tmp_path / "run60"
    assert run_backfill(
        run_dir, adapter, codes=("600519",), frequency="60"
    )["status"] == "ok"

    no_call = NoCallAdapter()
    mismatch = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[no_call], now=NOW,
        frequency="d",
    )
    assert mismatch["status"] == "error"
    assert mismatch["error_kind"] == "manifest_mismatch"
    assert "frequency" in mismatch["error"]
    assert no_call.calls == []

    manifest_path = run_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["frequency"] = "d"
    manifest_path.write_text(json.dumps(manifest))
    no_call = NoCallAdapter()
    tampered = run_qfq_backfill(
        report_dir=str(run_dir), resume=True, adapters=[no_call], now=NOW
    )
    assert tampered["status"] == "error"
    assert tampered["error_kind"] == "manifest_mismatch"
    assert "fields" in tampered["error"]
    assert no_call.calls == []


def test_minute60_multi_page_commit_accepts_pages_two(pg_test, tmp_path):
    days = [
        (date(2024, 1, 1) + timedelta(days=index)).strftime("%Y-%m-%d")
        for index in range(501)
    ]
    adapter = FakeQfqAdapter(minute60_responses={
        "600519": minute60_payload("600519", days),
    })
    run_dir = tmp_path / "run60-pages"
    out = run_backfill(
        run_dir, adapter, codes=("600519",), frequency="60",
        start="20240101", end=END,
    )
    assert out["status"] == "ok", out
    assert adapter.calls == [
        ("600519", "20240101", END),
        ("600519", "20240101", END),
    ]
    assert _fetch(
        pg_test,
        "SELECT count(*) FROM stock_minute60_raw WHERE stock_code='600519'",
    )[0][0] == 2004
    ledger = _fetch(
        pg_test,
        "SELECT rows, frequency FROM qfq_backfill_commit"
        " WHERE stock_code='600519'",
    )
    assert ledger == [(2004, "60")]
    validation = json.loads(
        (run_dir / "stocks" / "600519" / "validation.json").read_text()
    )
    assert validation["pages"] == 2
    assert validation["completeness"] == "complete"


def test_backfill_weekly_frequency_rejected_cleanly(pg_test, tmp_path):
    adapter = NoCallAdapter()
    run_dir = tmp_path / "run-weekly"
    out = run_backfill(run_dir, adapter, codes=("600519",), frequency="w")
    assert out["status"] == "error"
    assert out["error_kind"] == "unsupported"
    assert "周线" in out["error"]
    assert adapter.calls == []
    assert not run_dir.exists()
    assert _fetch(pg_test, "SELECT count(*) FROM stock_weekly_qfq")[0][0] == 0
    assert _fetch(pg_test, "SELECT count(*) FROM stock_daily_qfq")[0][0] == 0
    assert _fetch(pg_test, "SELECT count(*) FROM qfq_backfill_commit")[0][0] == 0


def test_minute60_production_start_requires_20260101(
    pg_test, tmp_path, monkeypatch
):
    conn = psycopg2.connect(pg_test)
    try:
        upsert_stock_list(
            conn, [{"stock_code": "600519", "stock_name": "贵州茅台"}], "test"
        )
    finally:
        conn.close()
    monkeypatch.setattr(
        "qstock_cli.qfq_backfill.database_name", lambda conn: "qstock_prod"
    )
    monkeypatch.setenv("QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION", "true")

    rejected_dir = tmp_path / "prod-rejected"
    backup1 = tmp_path / "backup1"
    backup1.mkdir()
    rejected = run_qfq_backfill(
        all_market=True, frequency="60", start="20120101", end=END,
        report_dir=str(rejected_dir), backup_dir=str(backup1),
        max_runtime_seconds=600, adapters=[NoCallAdapter()], throttle=0, now=NOW,
    )
    assert rejected["status"] == "error"
    assert rejected["error_kind"] == "invalid_args"
    assert "20260101" in rejected["error"]

    backup2 = tmp_path / "backup2"
    backup2.mkdir()
    adapter = FakeQfqAdapter(minute60_responses={
        "600519": minute60_payload("600519", ["2026-01-05"]),
    })
    accepted_dir = tmp_path / "prod-accepted"
    accepted = run_qfq_backfill(
        all_market=True, frequency="60", start=MINUTE60_START, end=END,
        report_dir=str(accepted_dir), backup_dir=str(backup2),
        max_runtime_seconds=600, adapters=[adapter], throttle=0, now=NOW,
    )
    assert accepted["status"] == "ok", accepted
    assert adapter.calls == [
        ("600519", MINUTE60_START, END),
        ("600519", MINUTE60_START, END),
    ]
    manifest = json.loads((accepted_dir / "manifest.json").read_text())
    assert manifest["frequency"] == "60"
    assert manifest["start"] == MINUTE60_START
    assert _fetch(pg_test, "SELECT count(*) FROM stock_minute60_raw")[0][0] == 4


# ------------------------------------------------------------------ scheduler 接线


def test_scheduler_backfill_frequency_w_is_clean_rejection(capsys):
    from qstock_cli import scheduler

    rc = scheduler.main([
        "qfq-backfill", "--frequency", "w", "--codes", "600519",
        "--end", END,
    ])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["status"] == "error"
    assert payload["error_kind"] == "unsupported"
    assert "周线" in payload["error"]


def test_scheduler_backfill_passes_frequency_and_default_start(
    pg_test, tmp_path, monkeypatch, capsys
):
    from qstock_cli import scheduler

    captured = {}

    def fake_run(**kwargs):
        captured.clear()
        captured.update(kwargs)
        return {"status": "ok", "job": "qfq-backfill", "summary": {}}

    monkeypatch.setattr(scheduler, "run_qfq_backfill", fake_run)
    rc = scheduler.main([
        "qfq-backfill", "--frequency", "60", "--codes", "600519",
        "--end", END, "--report-dir", str(tmp_path / "r60"),
    ])
    assert rc == 0
    capsys.readouterr()
    assert captured["frequency"] == "60"
    assert captured["start"] == MINUTE60_START
    assert captured["codes"] == ["600519"]

    rc = scheduler.main([
        "qfq-backfill", "--codes", "600519", "--end", END,
        "--report-dir", str(tmp_path / "rd"),
    ])
    assert rc == 0
    capsys.readouterr()
    assert captured["frequency"] == "d"
    assert captured["start"] == "20120101"


def test_scheduler_refresh_passes_frequency_and_seam_rejects_non_d(
    pg_test, tmp_path, monkeypatch, capsys
):
    from qstock_cli import scheduler

    captured = {}

    def fake_refresh(**kwargs):
        captured.clear()
        captured.update(kwargs)
        return {"status": "ok", "job": "qfq-refresh"}

    fake_refresh_original = scheduler.run_qfq_refresh
    monkeypatch.setattr(scheduler, "run_qfq_refresh", fake_refresh)
    rc = scheduler.main([
        "qfq-refresh", "--frequency", "60", "--code", "600519",
        "--reason", "test", "--end", END, "--report-dir", str(tmp_path / "r1"),
    ])
    assert rc == 0
    capsys.readouterr()
    assert captured["frequency"] == "60"
    rc = scheduler.main([
        "qfq-refresh", "--code", "600519", "--reason", "test",
        "--end", END, "--report-dir", str(tmp_path / "r2"),
    ])
    assert rc == 0
    capsys.readouterr()
    assert captured["frequency"] == "d"

    monkeypatch.setattr(scheduler, "run_qfq_refresh", fake_refresh_original)
    rc = scheduler.main([
        "qfq-refresh", "--frequency", "w", "--code", "600519",
        "--reason", "test", "--end", END, "--report-dir", str(tmp_path / "r3"),
    ])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["job"] == "qfq-refresh"
    assert payload["frequency"] == "w"
    # #366：周线已接线——测试库无该票日线行 → 结构化 no_daily_rows（零写入）
    assert payload["error_kind"] == "no_daily_rows"
    assert payload["stage"] == "weekly_refresh"
    assert payload["rows_written"] == 0


def test_scheduler_catchup_frequency_passthrough_and_default_d(
    tmp_path, monkeypatch, capsys
):
    from qstock_cli import scheduler

    calls = {"incremental": [], "frequency": []}

    def fake_incremental(**kwargs):
        calls["incremental"].append(kwargs)
        return {"status": "ok", "stage": "incremental", "appended": 1}

    def fake_frequency(**kwargs):
        calls["frequency"].append(kwargs)
        return {"status": "ok", "stage": "incremental", "appended": 2}

    monkeypatch.setattr(scheduler, "run_incremental_acceptance", fake_incremental)
    monkeypatch.setattr(scheduler, "run_frequency_catchup", fake_frequency)

    base = [
        "qfq-catchup", "--end", "20261211",
        "--report-dir", str(tmp_path / "c"), "--backup", "backup",
        "--restore-baseline", "baseline.json",
    ]
    assert scheduler.main(base) == 0
    capsys.readouterr()
    assert len(calls["incremental"]) == 1
    assert "frequency" not in calls["incremental"][0]
    assert calls["frequency"] == []

    assert scheduler.main([*base, "--frequency", "60"]) == 0
    capsys.readouterr()
    assert len(calls["incremental"]) == 1
    assert calls["frequency"][0]["frequency"] == "60"
    assert calls["frequency"][0]["end"] == "20261211"
    assert calls["frequency"][0]["backup_path"] == "backup"
    assert calls["frequency"][0]["restore_baseline"] == "baseline.json"

    assert scheduler.main([*base, "--frequency", "w", "--resume"]) == 0
    capsys.readouterr()
    assert calls["frequency"][1]["frequency"] == "w"
    assert calls["frequency"][1]["resume"] is True

    monkeypatch.undo()
    rc = scheduler.main([*base, "--frequency", "w"])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["job"] == "qfq-catchup"
    assert payload["frequency"] == "w"
    # #366：周线追赶已接线——缺基线文件时结构化拒绝且零写入
    assert payload["error_kind"] == "restore_baseline_required"
    assert payload["requests"] == 0

    # #365 T4：60 分钟追赶已实现；缺备份时结构化拒绝且 0 请求（不触上游/不写库）
    rc = scheduler.main([*base, "--frequency", "60"])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["job"] == "qfq-catchup"
    assert payload["frequency"] == "60"
    assert payload["error_kind"] == "backup_required"
    assert payload["requests"] == 0


def test_scheduler_cli_backfill_frequency_60_end_to_end(
    pg_test, tmp_path, monkeypatch, capsys
):
    from qstock_cli import scheduler

    adapter = FakeQfqAdapter(minute60_responses={
        "600519": minute60_payload("600519", ["2026-01-05"]),
    })
    monkeypatch.setattr("qstock_cli.qfq_backfill._default_adapter", lambda: adapter)
    run_dir = tmp_path / "cli60"
    rc = scheduler.main([
        "qfq-backfill", "--frequency", "60", "--codes", "600519",
        "--end", END, "--report-dir", str(run_dir),
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["status"] == "ok"
    assert payload["params"]["frequency"] == "60"
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert manifest["frequency"] == "60"
    assert manifest["start"] == MINUTE60_START
    assert _fetch(pg_test, "SELECT count(*) FROM stock_minute60_raw")[0][0] == 4


def test_default_frequency_constant_is_daily():
    assert DEFAULT_FREQUENCY == "d"
    assert select_universe(["600519"]).codes == ("600519",)
    assert Universe(codes=("600519",), excluded=()).codes == ("600519",)
    # defaults 不变：日线助手仍用旧窗口常量
    assert START == "20050101"


def test_scheduler_cli_backfill_60_resume_default_reads_manifest(
    pg_test, tmp_path, monkeypatch, capsys
):
    from qstock_cli import scheduler

    adapter = FakeQfqAdapter(minute60_responses={
        "600519": minute60_payload("600519", ["2026-01-05"]),
    })
    monkeypatch.setattr(
        "qstock_cli.qfq_backfill._default_adapter", lambda: adapter
    )
    run_dir = tmp_path / "cli60-resume"
    rc = scheduler.main([
        "qfq-backfill", "--frequency", "60", "--codes", "600519",
        "--end", END, "--report-dir", str(run_dir),
    ])
    assert rc == 0
    capsys.readouterr()

    no_call = NoCallAdapter()
    monkeypatch.setattr(
        "qstock_cli.qfq_backfill._default_adapter", lambda: no_call
    )
    rc = scheduler.main([
        "qfq-backfill", "--resume", "--report-dir", str(run_dir),
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["status"] == "ok"
    assert payload["summary"]["skipped_committed"] == 1
    assert no_call.calls == []

    rc = scheduler.main([
        "qfq-backfill", "--resume", "--report-dir", str(run_dir),
        "--frequency", "d",
    ])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["error_kind"] == "manifest_mismatch"
    assert no_call.calls == []
