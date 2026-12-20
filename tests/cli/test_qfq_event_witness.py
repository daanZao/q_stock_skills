"""`stock_qfq_event` 事后旁证（issue #314，ADR 0026 §5.2）测试。

钉住三条硬边界：**不写 `stock_qfq_event` 行、不参与重锚、不写任何表**，
以及比对输出（`missing_in_db` 疑似漏登记）。fake 注入 + 真实 PG 测试库；不触网。
"""

import json

import psycopg2
import pytest

from qstock_cli import scheduler
from qstock_cli.adapters import fuyao_adapter
from qstock_cli.ddl import ensure_schema
from qstock_cli.qfq_event_witness import witness_qfq_events
from qstock_core.domain.errors import FetchError


def _index_rows():
    raise AssertionError("旁证只走复权事件端点，不得请求指数面")


class FakeFuyao:
    instances: list["FakeFuyao"] = []
    events: dict[str, list[dict]] = {}
    exc: BaseException | None = None

    def __init__(self, *a, **k):
        self.calls: list[tuple] = []
        FakeFuyao.instances.append(self)

    def fetch_adjustment_events(self, stock_code, start, end):
        self.calls.append((stock_code, start, end))
        if FakeFuyao.exc is not None:
            raise FakeFuyao.exc
        if stock_code not in FakeFuyao.events:
            raise FetchError(f"fuyao 无该股 {stock_code} 事件（fake 未脚本化）")
        return [dict(e) for e in FakeFuyao.events[stock_code]]

    def fetch_indices(self, trade_date):  # pragma: no cover - 不应被调用
        raise AssertionError("旁证不得取指数快照")

    def fetch_index_daily(self, *a):  # pragma: no cover - 不应被调用
        raise AssertionError("旁证不得取指数历史")


@pytest.fixture
def fuyao(monkeypatch):
    FakeFuyao.instances = []
    FakeFuyao.events = {}
    FakeFuyao.exc = None
    monkeypatch.setattr(fuyao_adapter, "FuyaoAdapter", FakeFuyao)
    return FakeFuyao


def _conn(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    return conn


def _seed_event(conn, stock_code: str, ex_date: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO stock_qfq_event"
            " (stock_code, ex_date, fore_latest, event_factor, source)"
            " VALUES (%s, %s, %s, %s, %s)",
            (stock_code, ex_date, "1.0", "0.5", "baostock"),
        )
    conn.commit()


def _snapshot_tables(pg_test):
    """两张不该被动到的表的整表快照（含行序与全部列）。"""
    conn = psycopg2.connect(pg_test)
    out = {}
    for table in ("stock_qfq_event", "collection_log", "stock_daily_qfq"):
        with conn.cursor() as cur:
            cur.execute(f"SELECT * FROM {table} ORDER BY 1, 2")
            out[table] = cur.fetchall()
    conn.close()
    return out


def test_witness_compares_and_writes_nothing(pg_test, fuyao):
    conn = _conn(pg_test)
    _seed_event(conn, "600519", "20261215")
    _seed_event(conn, "600519", "20261218")
    conn.close()
    FakeFuyao.events = {
        "600519": [
            {"ex_date": "20261218", "dividend_per_share": 25.6, "per_share_bonus": 0.0},
            {"ex_date": "20261220", "dividend_per_share": 3.0, "per_share_bonus": 0.0},
        ]
    }
    before = _snapshot_tables(pg_test)

    out = witness_qfq_events(
        "600519", "20261210", "20261220", adapter=FakeFuyao()
    )

    assert out["status"] == "ok"
    entry = out["codes"][0]
    assert entry["stock_code"] == "600519"
    assert entry["db_event_dates"] == ["20261215", "20261218"]
    assert entry["fuyao_event_dates"] == ["20261218", "20261220"]
    assert entry["matched_dates"] == ["20261218"]
    assert entry["missing_in_db"] == ["20261220"]  # 疑似漏登记
    assert entry["only_in_db"] == ["20261215"]
    assert out["summary"]["missing_in_db_dates"] == 1
    assert "不写 stock_qfq_event" in out["note"]

    # 硬边界：整表一字未动（事件行、台账、qfq 日线都不变）
    assert _snapshot_tables(pg_test) == before
    # 只发 1 次事件端点请求（单只）
    assert [c[0] for c in fuyao.instances[0].calls] == ["600519"]


def test_witness_does_not_insert_missing_events(pg_test, fuyao):
    conn = _conn(pg_test)
    conn.close()
    FakeFuyao.events = {
        "000001": [
            {"ex_date": "20261218", "dividend_per_share": 1.0, "per_share_bonus": 0.0}
        ]
    }
    out = witness_qfq_events("000001", "20261201", "20261220", adapter=FakeFuyao())
    assert out["codes"][0]["missing_in_db"] == ["20261218"]
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM stock_qfq_event")
        assert cur.fetchone()[0] == 0  # 绝不写行 → 不污染重锚幂等判据
    conn.close()


def test_witness_partial_error_when_one_code_fails(pg_test, fuyao):
    conn = _conn(pg_test)
    conn.close()
    FakeFuyao.events = {
        "600519": [
            {"ex_date": "20261218", "dividend_per_share": 25.6, "per_share_bonus": 0.0}
        ]
    }
    out = witness_qfq_events(
        "600519,000001", "20261201", "20261220", adapter=FakeFuyao()
    )
    assert out["status"] == "partial_error"
    assert out["codes"][0]["status"] == "ok"
    assert out["codes"][1]["status"] == "error"
    assert "复权事件抓取失败" in out["codes"][1]["error"]


def test_witness_requires_codes():
    out = witness_qfq_events(None, "20261201", "20261220", adapter=FakeFuyao())
    assert out["status"] == "error" and "codes" in out["error"]


def test_witness_rejects_reversed_range():
    out = witness_qfq_events("600519", "20261220", "20261201", adapter=FakeFuyao())
    assert out["status"] == "error" and "晚于" in out["error"]


def test_cli_witness_requires_explicit_fallback(pg_test, capsys, fuyao):
    rc = scheduler.main(["qfq-event-witness", "--codes", "600519"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert "--fallback fuyao" in out["error"]
    assert fuyao.instances == []  # 未开启 → 零 fuyao 请求


def test_cli_witness_with_fallback_outputs_comparison(pg_test, capsys, fuyao):
    conn = _conn(pg_test)
    _seed_event(conn, "600519", "20261218")
    conn.close()
    FakeFuyao.events = {
        "600519": [
            {"ex_date": "20261218", "dividend_per_share": 25.6, "per_share_bonus": 0.0}
        ]
    }
    before = _snapshot_tables(pg_test)
    rc = scheduler.main([
        "qfq-event-witness", "--codes", "600519",
        "--start", "20261210", "--end", "20261220", "--fallback", "fuyao",
    ])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["job"] == "qfq-event-witness" and out["mode"] == "witness"
    assert out["fallback"] == "fuyao"
    assert out["codes"][0]["matched_dates"] == ["20261218"]
    assert out["codes"][0]["missing_in_db"] == []
    assert _snapshot_tables(pg_test) == before
