"""固定口径派生重放与交付核验（#224，spec #203 验收矩阵）。"""

import json

import psycopg2
import pytest
from psycopg2.extras import execute_values

from qstock_mcp.dates import trading_day_window, trading_days_between
from qstock_mcp.derived_replay import (
    DERIVED_SECTION,
    check_strong_input,
    check_sw_window,
    compute_strong_rows_frozen,
    compute_sw_fallback_rows,
    export_derived_delivery,
    replay_strong_window,
    sample_strong_delivery,
    verify_strong_delivery,
)
from qstock_mcp.ledger import record_collection

END = "20261126"
PREV = trading_days_between(*trading_day_window(2, END))[0]


@pytest.fixture
def conn(pg_test):
    c = psycopg2.connect(pg_test)
    yield c
    c.close()


def _qfq_rows(code, days, closes, **overrides):
    rows = []
    for day, close in zip(days, closes):
        row = {
            "stock_code": code, "trade_date": day, "close": close,
            "change_percent": 1.0, "volume": 1000, "amount": 100.0,
            "turnover_rate": 2.0, "adjustflag": 2, "source": "fake",
            "value_origin": "upstream_qfq",
        }
        row.update(overrides.get(day, {}))
        rows.append(row)
    return rows


def _insert_qfq(conn, rows):
    cols = (
        "stock_code", "trade_date", "close", "change_percent", "volume", "amount",
        "turnover_rate", "adjustflag", "source", "value_origin", "adjustment_status",
    )
    execute_values(
        conn.cursor(),
        f"INSERT INTO stock_daily_qfq ({', '.join(cols)}) VALUES %s",
        [[r.get(c) for c in cols] for r in rows],
    )


def _seed_strong(conn, end=END, high_code="600001", zt_code="600002"):
    """61 个交易日的 qfq 全覆盖 + 全窗口 zt_pool 台账；支持末两个目标日。"""
    start = trading_day_window(61, end)[0]
    days = trading_days_between(start, end)
    rows = []
    # 新高股：收盘逐日 +1，末日必为窗口最高
    rows += _qfq_rows(high_code, days, [10 + i for i in range(len(days))])
    # 多次涨停股：前期高、近 10 日低平，末日不新高
    rows += _qfq_rows(zt_code, days, [20] * (len(days) - 10) + [10] * 10)
    # 平庸股：逐日递减，任何目标日都低于历史最高、无涨停
    rows += _qfq_rows("600003", days, [100 - i for i in range(len(days))])
    _insert_qfq(conn, rows)
    execute_values(
        conn.cursor(),
        "INSERT INTO stock_list (stock_code, stock_name, source) VALUES %s",
        [(high_code, "新高股", "fake"), (zt_code, "涨停股", "fake"), ("600003", "平庸股", "fake")],
    )
    for day in days:
        record_collection(
            conn, trade_date=day, section="zt_pool", status="ok", source="ths", rows=1,
        )
    zt_days = days[-10:]
    execute_values(
        conn.cursor(),
        "INSERT INTO zt_pool (trade_date, pool_type, stock_code, stock_name,"
        " consecutive_boards) VALUES %s",
        [(day, "zt", zt_code, "涨停股", 2) for day in zt_days[:2]],
    )
    conn.commit()
    return days


def _insert_old_strong(conn, trade_date, code="900001"):
    conn.cursor().execute(
        "INSERT INTO strong_stocks (trade_date, stock_code, stock_name, reason)"
        " VALUES (%s, %s, '旧行', '旧口径')",
        (trade_date, code),
    )
    conn.commit()


def _day_rows(conn, day):
    cur = conn.cursor()
    cur.execute(
        "SELECT stock_code, reason, stock_name, latest_price, consecutive_boards"
        " FROM strong_stocks WHERE trade_date = %s ORDER BY stock_code", (day,),
    )
    return cur.fetchall()


def test_replay_complete_window_and_legacy_reader_untouched(conn, monkeypatch):
    def _boom(*args, **kwargs):
        raise AssertionError("derived 不得读取旧影子 PriceReader")

    monkeypatch.setattr("qstock_mcp.price_reader.NewPriceReader.query_daily", _boom)
    days = _seed_strong(conn)
    _insert_old_strong(conn, days[0])  # 窗口外旧行不受影响

    result = replay_strong_window(conn, END, END)

    assert result["status"] == "ok", result
    assert result["delivery_complete"] is True
    assert result["upstream_requests"] == 0
    rows = _day_rows(conn, END)
    assert [r[0] for r in rows] == ["600001", "600002"]
    assert rows[0][1] == "60日新高"
    assert rows[0][2] == "新高股"
    assert rows[1][1] == "多次涨停（近10日 2 次）"
    assert rows[1][4] is None  # 两次涨停均在窗口早期，当日无连板数
    assert _day_rows(conn, days[0]) == [("900001", "旧口径", "旧行", None, None)]


def test_empty_day_clears_old_rows(conn):
    _seed_strong(conn)
    # 末日全市场收盘远低于历史最高且无涨停记录 → 空结果日
    conn.cursor().execute(
        "UPDATE stock_daily_qfq SET close = 0.01 WHERE trade_date = %s", (END,),
    )
    conn.cursor().execute("DELETE FROM zt_pool")
    conn.commit()
    _insert_old_strong(conn, END, "600001")

    result = replay_strong_window(conn, END, END)

    assert result["summary"]["empty"] == 1
    assert result["delivery_complete"] is True
    assert _day_rows(conn, END) == []


def test_input_incomplete_keeps_old_rows(conn):
    days = _seed_strong(conn)
    conn.cursor().execute(
        "DELETE FROM collection_log WHERE section = 'zt_pool' AND trade_date = %s",
        (days[-3],),
    )
    conn.commit()
    _insert_old_strong(conn, END)

    result = replay_strong_window(conn, END, END)

    assert result["days"][0]["status"] == "input_incomplete"
    assert result["days"][0]["zt_pool_days_missing"] == [days[-3]]
    assert result["delivery_complete"] is False
    assert _day_rows(conn, END) == [("900001", "旧口径", "旧行", None, None)]


def test_revision_removes_deselected_rows(conn):
    _seed_strong(conn)
    assert replay_strong_window(conn, END, END)["summary"]["ok"] == 1
    conn.cursor().execute(
        "UPDATE stock_daily_qfq SET close = 1 WHERE stock_code = '600001'"
        " AND trade_date = %s", (END,),
    )
    conn.cursor().execute("DELETE FROM zt_pool")
    conn.commit()

    result = replay_strong_window(conn, END, END, force=True)

    assert result["summary"]["empty"] == 1
    assert _day_rows(conn, END) == []


def test_failed_day_keeps_old_version_and_resume(conn, monkeypatch):
    _seed_strong(conn)
    _insert_old_strong(conn, PREV)
    import qstock_mcp.derived_replay as dr

    original = dr.compute_strong_rows_frozen

    def _fail_prev(conn, day, check=None):
        if day == PREV:
            raise RuntimeError("boom")
        return original(conn, day, check)

    monkeypatch.setattr(dr, "compute_strong_rows_frozen", _fail_prev)
    result = replay_strong_window(conn, PREV, END)
    assert result["status"] == "error"
    assert result["summary"]["failed"] == 1
    assert result["delivery_complete"] is False
    assert _day_rows(conn, PREV) == [("900001", "旧口径", "旧行", None, None)]

    monkeypatch.setattr(dr, "compute_strong_rows_frozen", original)
    resumed = replay_strong_window(conn, PREV, END)
    assert resumed["status"] == "ok"
    assert resumed["summary"] == {"ok": 1, "empty": 0, "input_incomplete": 0,
                                  "failed": 0, "skipped": 1}
    assert resumed["delivery_complete"] is True
    assert [r[0] for r in _day_rows(conn, PREV)] == ["600001", "600002"]


def test_pending_blocks_high_branch_only(conn):
    _seed_strong(conn)
    conn.cursor().execute(
        "UPDATE stock_daily_qfq SET adjustment_status = 'reanchor_pending'"
        " WHERE stock_code = '600001' AND trade_date = %s", (PREV,),
    )
    conn.commit()
    # 给 pending 股补两次涨停：多次涨停分支不受影响
    conn.cursor().execute(
        "INSERT INTO zt_pool (trade_date, pool_type, stock_code, consecutive_boards)"
        " SELECT trade_date, 'zt', '600001', 1 FROM (VALUES (%s), (%s)) AS v(trade_date)",
        (END, PREV),
    )
    conn.commit()

    check = check_strong_input(conn, END)
    assert check["complete"] is True
    assert check["pending_codes"] == ["600001"]
    computed = compute_strong_rows_frozen(conn, END, check)
    by_code = {r["stock_code"]: r for r in computed["rows"]}
    assert by_code["600001"]["reason"] == "多次涨停（近10日 2 次）"


def test_mixed_adjustflag_whole_window_quarantine(conn):
    _seed_strong(conn)
    # 含 3 行混在窗口内：即使纯 2 行可拼出新高，也整窗不可用
    conn.cursor().execute(
        "UPDATE stock_daily_qfq SET adjustflag = 3, close = 99999"
        " WHERE stock_code = '600001' AND trade_date = %s", (PREV,),
    )
    conn.commit()

    computed = compute_strong_rows_frozen(conn, END)
    assert computed["quarantined_codes"] == ["600001"]
    by_code = {r["stock_code"]: r for r in computed["rows"]}
    assert "600001" not in by_code  # 不取 2 行拼凑新高
    assert by_code["600002"]["reason"] == "多次涨停（近10日 2 次）"


def test_verify_export_and_tamper_detection(conn, tmp_path):
    _seed_strong(conn)
    assert replay_strong_window(conn, END, END)["delivery_complete"] is True
    input_manifest = tmp_path / "input.json"
    input_manifest.write_text(json.dumps({
        "run_id": "direct-fake", "families": {"qfq": {"manifest_sha256": "abc"}},
    }))

    verify = verify_strong_delivery(conn, END, END)
    assert verify["all_passed"] is True, verify
    assert verify["rows"] == 2
    assert sample_strong_delivery(conn, END, END)["all_passed"] is True

    exported = export_derived_delivery(
        conn, END, END, str(tmp_path / "out"), input_manifest=str(input_manifest),
    )
    assert exported["status"] == "ok", exported
    manifest = exported["manifest"]
    assert manifest["input"]["run_id"] == "direct-fake"
    assert manifest["input"]["families"] == {"qfq": "abc"}
    assert manifest["output"]["rows"] == 2
    assert manifest["output"]["content_sha256"] == verify["content_sha256"]
    assert manifest["delivery_complete"] is True
    assert manifest["production_imported"] is False
    assert manifest["effective_inputs"]["stock_list"]["rows"] == 3
    assert len(manifest["effective_inputs"]["stock_list"]["sha256"]) == 64
    effective = manifest["effective_inputs"]
    assert effective["qfq"]["window"] == {
        "start": trading_day_window(60, END)[0], "end": END,
    }
    assert effective["qfq"]["rows"] == 180
    assert len(effective["qfq"]["content_sha256"]) == 64
    assert effective["zt_pool"]["window"] == {
        "start": trading_day_window(10, END)[0], "end": END,
    }
    assert effective["zt_pool"]["rows"] == 2
    assert len(effective["zt_pool"]["content_sha256"]) == 64
    assert effective["zt_pool_ledger"]["rows"] == 10
    assert len(effective["zt_pool_ledger"]["content_sha256"]) == 64

    conn.cursor().execute(
        "UPDATE strong_stocks SET reason = '篡改' WHERE trade_date = %s"
        " AND stock_code = '600001'", (END,),
    )
    conn.commit()
    tampered = verify_strong_delivery(conn, END, END)
    assert tampered["all_passed"] is False
    assert tampered["days"][0]["mismatches"]


def test_outside_window_inputs_not_written_as_targets(conn):
    days = _seed_strong(conn)
    replay_strong_window(conn, END, END)
    verify = verify_strong_delivery(conn, END, END)
    assert verify["outside_window_derived_days"] == []
    # 60/10 日窗前输入日不产生派生行
    cur = conn.cursor()
    cur.execute(
        "SELECT COUNT(*) FROM strong_stocks WHERE trade_date >= %s AND trade_date < %s",
        (days[0], END),
    )
    assert cur.fetchone()[0] == 0


def test_run_derived_replay_entry_and_testdb_gate(conn, pg_test, tmp_path, monkeypatch):
    from qstock_mcp.derived_replay import run_derived_replay
    import qstock_mcp.derived_replay as dr

    _seed_strong(conn)
    input_manifest = tmp_path / "input.json"
    input_manifest.write_text(json.dumps({"run_id": "direct-fake", "families": {}}))

    result = run_derived_replay(
        start=END, end=END, export=True, report_dir=str(tmp_path / "out"),
        input_manifest=str(input_manifest), source_dsn=pg_test,
    )
    assert result["status"] == "ok", result
    assert result["export"]["status"] == "ok"
    assert result["upstream_requests"] == 0

    monkeypatch.setattr(dr, "database_name", lambda conn: "qstock")
    denied = run_derived_replay(start=END, end=END, source_dsn=pg_test)
    assert denied["status"] == "error"
    assert denied["error_kind"] == "test_db_required"
    assert denied["error"] == "derived-replay 生产调用必须经固定 CLI 并显式授权"

    missing = run_derived_replay(start=END, end=END, export=True, source_dsn=pg_test)
    assert missing["error_kind"] == "invalid_args"


def test_derived_replay_production_requires_explicit_write_enable(
    conn, pg_test, tmp_path, monkeypatch
):
    from qstock_mcp.derived_replay import run_derived_replay
    import qstock_mcp.derived_replay as dr

    _seed_strong(conn)
    monkeypatch.setattr(dr, "database_name", lambda conn: "qstock_prod")
    monkeypatch.delenv("QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION", raising=False)

    denied = run_derived_replay(
        start=END, end=END, source_dsn=pg_test, allow_production=True,
    )
    assert denied["status"] == "error"
    assert denied["error_kind"] == "production_write_disabled"

    monkeypatch.setenv("QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION", "true")
    backup = tmp_path / "backup.dump"
    backup.write_bytes(b"backup")
    monkeypatch.setattr("qstock_mcp.pg_tools.subprocess.run", lambda *args, **kwargs: None)
    no_export = run_derived_replay(
        start=END, end=END, source_dsn=pg_test, allow_production=True,
        backup_path=str(backup),
    )
    assert no_export["error_kind"] == "production_export_required"

    input_manifest = tmp_path / "input.json"
    input_manifest.write_text(json.dumps({"run_id": "direct-fake", "families": {}}))
    allowed = run_derived_replay(
        start=END, end=END, source_dsn=pg_test, allow_production=True,
        export=True, input_manifest=str(input_manifest),
        report_dir=str(tmp_path / "out"), backup_path=str(backup),
    )
    assert allowed["status"] == "ok", allowed
    assert allowed["delivery_complete"] is True
    assert allowed["export"]["manifest"]["production_imported"] is True
    assert allowed["export"]["manifest"]["cutover"] is False


def test_sw_history_missing_disclosed_not_selfcalc(conn):
    _seed_strong(conn)
    conn.cursor().execute(
        "INSERT INTO market_boards (trade_date, board_type, board_code, board_name, source)"
        " VALUES (%s, 'industry_l1', '480000', '一级行业', 'swsresearch')", (PREV,),
    )
    conn.commit()

    report = check_sw_window(conn, PREV, END)

    assert report["days"][0]["basis"] == "trend"
    assert report["missing_days"] == [END]
    assert report["selfcalc_history_rows"] == 0
    with pytest.raises(ValueError, match="历史缺失不转自算"):
        compute_sw_fallback_rows(conn, END, today="20261209")


def test_sw_current_fallback_amount_weighted(conn):
    day = "20261209"
    execute_values(
        conn.cursor(),
        "INSERT INTO sw_industry_class (source_system, stock_code, board_code,"
        " effective_date) VALUES %s",
        [("sw", "600001", "480100", "20200101"), ("sw", "600002", "480100", "20200101")],
    )
    execute_values(
        conn.cursor(),
        "INSERT INTO sw_industry_meta (industry_code, name, level) VALUES %s",
        [("480000", "一级行业", 1), ("480100", "二级行业", 2)],
    )
    _insert_qfq(conn, [
        {"stock_code": "600001", "trade_date": day, "close": 10,
         "change_percent": 10.0, "amount": 100.0, "adjustflag": 2,
         "source": "fake", "value_origin": "upstream_qfq"},
        {"stock_code": "600002", "trade_date": day, "close": 20,
         "change_percent": -5.0, "amount": None, "adjustflag": 2,
         "source": "fake", "value_origin": "upstream_qfq",
         "adjustment_status": "reanchor_pending"},
    ])
    conn.commit()

    result = compute_sw_fallback_rows(conn, day, today=day, level=1)

    assert result["rows"] == [{
        "industry_code": "480000", "industry_name": "一级行业",
        "change_pct": 10.0, "up_count": 1, "down_count": 0, "flat_count": 0,
        "amount": 100.0, "stock_count": 2, "counted_count": 1,
        "basis": "sw_amount_weighted_fallback",
    }]
    assert result["pending_disclosure"]["stocks"] == 1
    assert result["upstream_requests"] == 0
