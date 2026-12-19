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
