"""股票清单刷新编排测试（issue #311，Spec #300 D2）：主源换 fuyao `meta/tickers/list`。

覆盖：链序断言（fuyao → akshare → baostock）、旧源 fallback 不静默披露（响应 note +
台账 detail）、幂等 upsert 不删缺席行、`stock_name` 策略（库内既有名称优先、只补空名）、
跳过行披露、全源失败台账。fake 适配器 + 真实 PG 测试库，不触网。
"""

import psycopg2
import pytest

from qstock_cli.fetch_chain import fetch_stock_list_with_fallback
from qstock_cli.stock_list_refresh import run_stock_list_refresh
from qstock_core.domain.errors import FetchError

TODAY = "20261220"

FUYAO_ROWS = [
    {"stock_code": "600519", "stock_name": "XD贵州茅"},
    {"stock_code": "920097", "stock_name": "N泓毅"},
    {"stock_code": "000001", "stock_name": "平安银行"},
]


class _ListFake:
    """仅 fetch_stock_list 的 fake（akshare/baostock 形态，无采集元信息）。"""

    def __init__(self, name, rows=None, exc=None):
        self.name = name
        self._rows = rows
        self._exc = exc
        self.calls = 0

    def fetch_stock_list(self):
        self.calls += 1
        if self._exc is not None:
            raise self._exc
        return self._rows


class _FuyaoListFake(_ListFake):
    """fuyao 形态：实现 `fetch_stock_list_result` 附带采集元信息。"""

    def __init__(self, rows=None, exc=None, skipped=0, snapshot_ts=1797732000, pages=1):
        super().__init__("fuyao", rows=rows, exc=exc)
        self._meta = {
            "skipped": skipped,
            "reasons": {"missing_ticker": skipped},
            "snapshot_ts": snapshot_ts,
            "pages": pages,
        }

    def fetch_stock_list_result(self):
        self.calls += 1
        if self._exc is not None:
            raise self._exc
        return {"rows": self._rows, **self._meta}


def _boom(name="fuyao"):
    exc = FetchError(f"{name} 上游不可达")
    exc.__cause__ = ConnectionResetError("reset")
    return exc


def _conn(dsn):
    return psycopg2.connect(dsn)


def _seed(dsn, entries):
    conn = _conn(dsn)
    with conn.cursor() as cur:
        for code, name, source in entries:
            cur.execute(
                "INSERT INTO stock_list (stock_code, stock_name, source)"
                " VALUES (%s, %s, %s)",
                (code, name, source),
            )
    conn.commit()
    conn.close()


def _stock_rows(dsn):
    conn = _conn(dsn)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stock_code, stock_name, source FROM stock_list ORDER BY stock_code"
        )
        rows = cur.fetchall()
    conn.close()
    return rows


def _ledger(dsn):
    conn = _conn(dsn)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, section, status, source, rows, error_kind, detail"
            " FROM collection_log WHERE section = 'stock_list' ORDER BY id"
        )
        rows = cur.fetchall()
    conn.close()
    return rows


# ------------------------------------------------------------------ 链序与链包装（不触库）


def test_default_adapters_order_is_fuyao_akshare_baostock():
    from qstock_cli.adapters import default_adapters

    names = [a.name for a in default_adapters()]
    assert names == ["fuyao", "akshare", "baostock"]
    assert default_adapters()[0].name == "fuyao"


def test_primary_success_has_no_legacy_note_and_carries_meta():
    fuyao = _FuyaoListFake(rows=FUYAO_ROWS, skipped=1, pages=1)
    ak = _ListFake("akshare", rows=[{"stock_code": "600519", "stock_name": "贵州茅台"}])
    r = fetch_stock_list_with_fallback([fuyao, ak])
    assert r["source"] == "fuyao"
    assert r["rows"] == FUYAO_ROWS
    assert r["attempted_sources"] == []
    assert r["note"] is None
    assert r["meta"]["skipped"] == 1
    assert r["meta"]["snapshot_ts"] == 1797732000
    assert ak.calls == 0  # 主源成功不碰旧源


def test_legacy_fallback_note_names_source_and_bse_coverage():
    fuyao = _FuyaoListFake(exc=_boom("fuyao"))
    ak = _ListFake("akshare", rows=FUYAO_ROWS)
    r = fetch_stock_list_with_fallback([fuyao, ak])
    assert r["source"] == "akshare"
    assert r["attempted_sources"][0]["source"] == "fuyao"
    assert r["note"] is not None
    assert "旧源" in r["note"] and "akshare" in r["note"]
    assert "北交所" in r["note"] and "口径" in r["note"]


def test_legacy_fallback_preserves_baostock_attribution():
    fuyao = _FuyaoListFake(exc=_boom("fuyao"))
    ak = _ListFake("akshare", exc=_boom("akshare"))
    bs = _ListFake("baostock", rows=FUYAO_ROWS)
    r = fetch_stock_list_with_fallback([fuyao, ak, bs])
    assert r["source"] == "baostock"
    assert [a["source"] for a in r["attempted_sources"]] == ["fuyao", "akshare"]
    assert "旧源" in r["note"] and "baostock" in r["note"]


def test_legacy_adapter_without_meta_still_works():
    fuyao = _FuyaoListFake(exc=_boom("fuyao"))
    ak = _ListFake("akshare", rows=FUYAO_ROWS)
    r = fetch_stock_list_with_fallback([fuyao, ak])
    assert r["meta"] == {}


# ------------------------------------------------------------------ 刷新编排（真实 PG）


def test_refresh_upserts_rows_and_records_ledger(pg_test):
    conn = _conn(pg_test)
    try:
        out = run_stock_list_refresh(
            conn, [_FuyaoListFake(rows=FUYAO_ROWS)], today=TODAY
        )
    finally:
        conn.close()
    assert out["status"] == "ok"
    assert out["rows_upserted"] == 3
    assert out["bse_rows"] == 1  # 920097
    assert out["source"] == "fuyao"
    assert out["note"] is None
    assert out["disclosure"]["fallback_from_primary"] is False
    assert out["disclosure"]["primary_source"] == "fuyao"
    assert out["disclosure"]["new_rows"] == 3
    assert out["disclosure"]["absent_from_source_count"] == 0

    assert _stock_rows(pg_test) == [
        ("000001", "平安银行", "fuyao"),
        ("600519", "XD贵州茅", "fuyao"),
        ("920097", "N泓毅", "fuyao"),
    ]
    (ledger,) = _ledger(pg_test)
    assert ledger[0] == TODAY
    assert ledger[1] == "stock_list" and ledger[2] == "ok"
    assert ledger[3] == "fuyao" and ledger[4] == 3


def test_refresh_same_day_rerun_is_idempotent(pg_test):
    conn = _conn(pg_test)
    try:
        first = run_stock_list_refresh(conn, [_FuyaoListFake(rows=FUYAO_ROWS)], today=TODAY)
        second = run_stock_list_refresh(conn, [_FuyaoListFake(rows=FUYAO_ROWS)], today=TODAY)
    finally:
        conn.close()
    assert first["rows_upserted"] == second["rows_upserted"] == 3
    assert len(_stock_rows(pg_test)) == 3
    # 第二次全部是既有代码：new_rows=0，无缺席
    assert second["disclosure"]["new_rows"] == 0
    assert second["disclosure"]["absent_from_source_count"] == 0
    ledger = _ledger(pg_test)
    assert len(ledger) == 2 and all(row[2] == "ok" for row in ledger)


def test_refresh_does_not_delete_rows_absent_from_source(pg_test):
    _seed(pg_test, [
        ("002717", "*ST岭南", "baostock"),
        ("688121", "*ST卓然", "akshare"),
        ("600519", "贵州茅台", "baostock"),
    ])
    conn = _conn(pg_test)
    try:
        out = run_stock_list_refresh(
            conn, [_FuyaoListFake(rows=FUYAO_ROWS)], today=TODAY
        )
    finally:
        conn.close()
    by_code = {code: (name, source) for code, name, source in _stock_rows(pg_test)}
    # 缺席行不删（#311 Q3）
    assert "002717" in by_code and "688121" in by_code
    assert by_code["002717"] == ("*ST岭南", "baostock")
    assert by_code["688121"] == ("*ST卓然", "akshare")
    # 披露计数与样本
    disc = out["disclosure"]
    assert disc["absent_from_source_count"] == 2
    assert disc["absent_from_source_sample"] == ["002717", "688121"]
    assert disc["new_rows"] == 2  # 920097 / 000001
    assert disc["new_codes_sample"] == ["000001", "920097"]
    assert "保留" in out["note"] and "002717" in out["note"]
    ledger = _ledger(pg_test)
    assert "002717" in ledger[0][6]  # 台账 detail 也披露缺席样本


def test_refresh_keeps_existing_name_and_only_fills_missing(pg_test):
    """#302 §1.5 `name` 是展示名：不覆盖库内既有名称；空名才补。"""
    _seed(pg_test, [
        ("600519", "贵州茅台", "baostock"),  # 同花顺返回 "XD贵州茅" → 保留
        ("000001", "", "baostock"),          # 库内空名 → 补 fuyao 名称
    ])
    conn = _conn(pg_test)
    try:
        out = run_stock_list_refresh(
            conn, [_FuyaoListFake(rows=FUYAO_ROWS)], today=TODAY
        )
    finally:
        conn.close()
    by_code = {code: (name, source) for code, name, source in _stock_rows(pg_test)}
    assert by_code["600519"] == ("贵州茅台", "fuyao")  # 名称保留，source 归因新源
    assert by_code["000001"] == ("平安银行", "fuyao")  # 空名补上
    assert by_code["920097"] == ("N泓毅", "fuyao")     # 新代码写入
    disc = out["disclosure"]
    assert disc["name_diff_count"] == 1
    assert disc["name_diff_sample"] == ["600519"]
    assert "名称" in out["note"] and "600519" in out["note"]


def test_refresh_legacy_fallback_disclosed_in_response_and_ledger(pg_test):
    conn = _conn(pg_test)
    try:
        out = run_stock_list_refresh(
            conn,
            [_FuyaoListFake(exc=_boom("fuyao")), _ListFake("akshare", rows=FUYAO_ROWS)],
            today=TODAY,
        )
    finally:
        conn.close()
    assert out["source"] == "akshare"  # source 仍如实记具体源名
    assert out["status"] == "ok"
    assert out["disclosure"]["fallback_from_primary"] is True
    assert out["disclosure"]["primary_source"] == "fuyao"
    assert "旧源" in out["note"] and "北交所" in out["note"]
    assert [a["source"] for a in out["attempted_sources"]] == ["fuyao"]
    (ledger,) = _ledger(pg_test)
    assert ledger[3] == "akshare"
    assert "旧源" in ledger[6] and "北交所" in ledger[6]
    assert "fuyao" in ledger[6]  # 归因：哪个主源回退下来的


def test_refresh_skipped_rows_are_disclosed(pg_test):
    conn = _conn(pg_test)
    try:
        out = run_stock_list_refresh(
            conn, [_FuyaoListFake(rows=FUYAO_ROWS, skipped=2)], today=TODAY
        )
    finally:
        conn.close()
    assert out["disclosure"]["skipped_rows"] == 2
    assert out["disclosure"]["skipped_reasons"] == {"missing_ticker": 2}
    assert "跳过" in out["note"] and "2" in out["note"]
    assert out["disclosure"]["snapshot_ts"] == 1797732000
    assert out["disclosure"]["pages"] == 1
    (ledger,) = _ledger(pg_test)
    assert "跳过" in ledger[6]


def test_refresh_all_sources_failed_ledgers_error(pg_test):
    conn = _conn(pg_test)
    try:
        out = run_stock_list_refresh(
            conn,
            [_FuyaoListFake(exc=_boom("fuyao")), _ListFake("akshare", exc=_boom("akshare"))],
            today=TODAY,
        )
    finally:
        conn.close()
    assert out["status"] == "error"
    assert out["error_kind"] == "upstream_unreachable"
    assert [a["source"] for a in out["attempted_sources"]] == ["fuyao", "akshare"]
    (ledger,) = _ledger(pg_test)
    assert ledger[2] == "error" and ledger[3] is None
    assert ledger[5] == "upstream_unreachable"


def test_refresh_empty_rows_records_empty_ledger(pg_test):
    conn = _conn(pg_test)
    try:
        out = run_stock_list_refresh(conn, [_FuyaoListFake(rows=[])], today=TODAY)
    finally:
        conn.close()
    assert out["status"] == "empty"
    assert out["rows_upserted"] == 0
    (ledger,) = _ledger(pg_test)
    assert ledger[2] == "empty" and ledger[3] == "fuyao"
    assert ledger[5] == "no_data_for_date"


def test_refresh_baostock_fallback_note_mentions_920_gap(pg_test):
    conn = _conn(pg_test)
    try:
        out = run_stock_list_refresh(
            conn,
            [
                _FuyaoListFake(exc=_boom("fuyao")),
                _ListFake("akshare", exc=_boom("akshare")),
                _ListFake("baostock", rows=[{"stock_code": "600519", "stock_name": "贵州茅台"}]),
            ],
            today=TODAY,
        )
    finally:
        conn.close()
    assert out["source"] == "baostock"
    assert out["bse_rows"] == 0
    assert "旧源 baostock" in out["note"]
    assert "920" in out["note"]  # 北交所覆盖口径差异点名 920xxx
