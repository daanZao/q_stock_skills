"""init_database 轻量初始化接缝测试：fake 适配器 + 真实 PG 测试库。"""

import inspect
import json

import psycopg2

from tests.support.fakes import LIST_ROWS, SNAPSHOT_ROWS, FakeInitAdapter, weekday_rows
from qstock_cli import scheduler
from qstock_core.domain.indices import MAJOR_INDICES
from qstock_cli.tools_init import init_database

INDEX_ROWS = weekday_rows("20240101", "20240131")


def _fake(name="fake", **kwargs):
    return FakeInitAdapter(name, index_rows=INDEX_ROWS, **kwargs)


def _counts(pg_test) -> dict:
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        out = {}
        for table in (
            "stock_list", "market_snapshot", "index_daily",
            "stock_daily_raw", "stock_daily_qfq", "stock_qfq_event",
        ):
            cur.execute(f"SELECT count(*) FROM {table}")
            out[table] = cur.fetchone()[0]
    conn.close()
    return out


def test_init_has_no_raw_or_legacy_backfill_interface():
    parameters = inspect.signature(init_database).parameters

    assert "backfill_history" not in parameters
    assert "daily_adapters" not in parameters


def test_cli_init_uses_core_entry(pg_test, capsys, monkeypatch):
    calls = {}

    def fake_init(**kwargs):
        calls.update(kwargs)
        return {"status": "ok", "tool": "init_database", "parts": {}}

    monkeypatch.setattr(scheduler, "init_database", fake_init)

    rc = scheduler.main(
        ["init"], adapters=["board"], snapshot_adapters=["snapshot"],
        index_adapters=["index"],
    )

    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["job"] == "init"
    assert out["status"] == "ok"
    assert calls == {
        "adapters": ["board"],
        "snapshot_adapters": ["snapshot"],
        "index_adapters": ["index"],
    }


def test_default_init_reports_three_parts(pg_test):
    result = init_database(adapters=[_fake()])

    assert result["status"] == "ok"
    assert result["tool"] == "init_database"
    assert result["params"] == {}
    assert set(result["parts"]) == {"stock_list", "market_snapshot", "index_daily"}
    assert result["parts"]["stock_list"]["rows"] == len(LIST_ROWS)
    assert result["parts"]["market_snapshot"]["rows"] == len(SNAPSHOT_ROWS)
    assert result["parts"]["index_daily"]["rows"] > 0
    assert {item["index_code"] for item in result["parts"]["index_daily"]["indices"]} == {
        code for code, _ in MAJOR_INDICES
    }
    counts = _counts(pg_test)
    assert counts["stock_list"] == len(LIST_ROWS)
    assert counts["market_snapshot"] == len(SNAPSHOT_ROWS)
    assert counts["index_daily"] > 0
    assert counts["stock_daily_raw"] == 0
    assert counts["stock_daily_qfq"] == 0
    assert counts["stock_qfq_event"] == 0
    legacy = {
        "stock_daily", "stock_adjust_factor", "stock_daily_hfq",
        "stock_factor_state", "stock_adjustment_switch_state",
    }
    assert legacy.isdisjoint(result["tables"])


def test_snapshot_failure_isolated(pg_test):
    result = init_database(adapters=[
        _fake("a", fail={"snapshot"}),
        _fake("b", fail={"snapshot"}),
    ])

    assert result["status"] == "partial_error"
    assert result["failed_parts"] == ["market_snapshot"]
    part = result["parts"]["market_snapshot"]
    assert part["status"] == "error"
    assert [item["source"] for item in part["attempted_sources"]] == ["a", "b"]
    assert result["parts"]["stock_list"]["status"] == "ok"
    assert result["parts"]["index_daily"]["status"] == "ok"


def test_index_daily_failure_isolated(pg_test):
    result = init_database(adapters=[FakeInitAdapter("a", fail={"index"})])

    assert result["status"] == "partial_error"
    assert result["failed_parts"] == ["index_daily"]
    part = result["parts"]["index_daily"]
    assert part["status"] == "error"
    assert all(item["status"] == "error" and item["error"] for item in part["indices"])
    assert result["parts"]["stock_list"]["status"] == "ok"
    assert result["parts"]["market_snapshot"]["status"] == "ok"


def test_stock_list_skips_rows_without_code_or_name(pg_test):
    result = init_database(adapters=[_fake(list_rows=LIST_ROWS + [
        {"stock_code": "600000", "stock_name": None},
        {"stock_code": "", "stock_name": "无名氏"},
    ])])

    assert result["status"] == "ok"
    assert result["parts"]["stock_list"]["rows"] == len(LIST_ROWS)
    assert _counts(pg_test)["stock_list"] == len(LIST_ROWS)


def test_repeated_init_is_idempotent(pg_test):
    first = init_database(adapters=[_fake()])
    assert first["status"] == "ok"
    before = _counts(pg_test)

    second = init_database(adapters=[_fake()])

    assert second["status"] == "ok"
    assert _counts(pg_test) == before
    assert before["stock_list"] > 0
    assert before["market_snapshot"] > 0
    assert before["index_daily"] > 0


def test_stock_list_part_discloses_legacy_fallback_in_response_and_ledger(pg_test):
    """#311 Q1：init 清单 part 落到旧源同样不静默（part note + 台账 detail）。"""
    result = init_database(adapters=[
        _fake("fuyao", fail={"list"}),
        _fake("akshare"),
    ])

    assert result["status"] == "ok"
    part = result["parts"]["stock_list"]
    assert part["status"] == "ok"
    assert part["source"] == "akshare"
    assert "旧源" in part["note"] and "北交所" in part["note"]
    assert part["disclosure"]["fallback_from_primary"] is True
    assert part["disclosure"]["primary_source"] == "fuyao"
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT source, detail FROM collection_log"
            " WHERE section = 'stock_list' ORDER BY id DESC LIMIT 1")
        source, detail = cur.fetchone()
    conn.close()
    assert source == "akshare"
    assert "旧源" in detail and "北交所" in detail


def test_stock_list_part_primary_fuyao_has_no_legacy_note(pg_test):
    result = init_database(adapters=[_fake("fuyao")])

    assert result["status"] == "ok"
    part = result["parts"]["stock_list"]
    assert part["source"] == "fuyao"
    assert part["note"] is None
    assert part["disclosure"]["primary_source"] == "fuyao"
    assert part["disclosure"]["fallback_from_primary"] is False
