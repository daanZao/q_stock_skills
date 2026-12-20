"""`stock_notice` 重点池公告落库与 `qstock-scheduler stock-notice` CLI 测试（issue #329）。

上游形状按 2026-12-20 探针手写 fixture（`tests/fixtures/fuyao/notice_list_600519.json`，
非真实响应录制）。生产路径 FuyaoAdapter 以 monkeypatch 换成脚本 fake 或打桩
`urllib.request.urlopen`（不触网）；落库断言打真实 PG 测试库。

覆盖：重点池并集（当日 zt_pool 三池 ∪ hot_pool 当日快照 ∪ lhb_basic 当日 ∪ 当日成交额前 75）
与池快照落库、首轮采集（每票只取最新一页）、游标幂等（同一票连续两轮：第二轮零新行、
不重复行、只 1 次请求）、增量跨页到水位即停、页数上限截断披露、`daily_limited`/配置错误
停轮、连续连接级失败熔断、单票失败 partial_error、空池零请求空台账、未知参数预拒、
真实适配器路径经打桩 HTTP、CLI 输出形状与退出码。
"""

import json
import urllib.error
import urllib.parse
from datetime import datetime, timezone

import psycopg2
import pytest

from qstock_cli import scheduler, tools_notice
from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import NOTICE_LIST_PATH, map_notice_list_items
from qstock_cli.repository import (
    replace_stock_notice_pool_day,
    load_stock_notice_cursors,
    upsert_stock_notice_rows,
)
from qstock_cli.tools_notice import (
    AMOUNT_TOP_N,
    POOL_SOURCES,
    compute_notice_pool,
    fetch_stock_notice,
)
from qstock_core.domain.errors import FetchError
from qstock_core.domain.fields import STOCK_NOTICE_FIELDS, STOCK_NOTICE_POOL_FIELDS
from qstock_core.read_model.ledger import select_collection_log
from qstock_core.read_model.repository import select_amount_rank
from qstock_core.runtime.fuyao import FuyaoConfigError, FuyaoDailyLimitError
from tests.support.fixtures import fixtures

POOL_DATE = "20261219"
OTHER_DATE = "20261218"
FIXTURES = fixtures("fuyao")
FIXTURE_FILE = "notice_list_600519.json"
FIXTURE_TS_MAX = 1795795606.696029  # 1.795795606696029E9 原值（浮点秒）
FIXTURE_SEQS = ["60696029", "60696041", "60405947"]


def _payload() -> dict:
    return json.loads((FIXTURES / FIXTURE_FILE).read_text(encoding="utf-8"))


def _fixture_items() -> list[dict]:
    return _payload()["data"]["items"]


def _raw_item(seq: str, *, guid: str | None = None,
              ts: str = "1.795795606696029E9", date: str = "2026-11-28") -> dict:
    return {
        "seq": seq,
        "guid": guid or f"guid{seq}",
        "title": f"示例公告{seq}",
        "time": ts,
        "date": date,
        "type": None,
        "pc_url": (
            f"http://news.10jqka.com.cn/field/sn/{date.replace('-', '')}/{seq}.shtml"
        ),
        "note_type": "001006001",
    }


def _page(items: list[dict], next_ctime: str | None = None) -> dict:
    return {"items": items, "next_ctime": next_ctime}


def _query(pg_test, sql: str, params=()) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            cols = [d.name for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        conn.close()


def _notice_rows(pg_test, thscode: str | None = None) -> list[dict]:
    if thscode is None:
        return _query(pg_test, "SELECT * FROM stock_notice ORDER BY thscode, seq")
    return _query(
        pg_test, "SELECT * FROM stock_notice WHERE thscode=%s ORDER BY seq", (thscode,)
    )


def _pool_rows(pg_test, pool_date: str = POOL_DATE) -> list[dict]:
    return _query(
        pg_test,
        "SELECT * FROM stock_notice_pool WHERE pool_date=%s ORDER BY stock_code",
        (pool_date,),
    )


def _cursors(pg_test) -> dict[str, dict]:
    rows = _query(pg_test, "SELECT * FROM stock_notice_cursor ORDER BY thscode")
    return {row["thscode"]: row for row in rows}


def _ledger(pg_test, trade_date: str = POOL_DATE) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    try:
        return select_collection_log(
            conn, trade_date=trade_date, section="stock_notice", limit=20
        )
    finally:
        conn.close()


def _seed(pg_test, sql: str, rows: list[tuple]) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            for row in rows:
                cur.execute(sql, row)
        conn.commit()
    finally:
        conn.close()


def _seed_zt(pg_test, pairs: list[tuple[str, str]], day: str = POOL_DATE) -> None:
    _seed(
        pg_test,
        "INSERT INTO zt_pool (trade_date, pool_type, stock_code) VALUES (%s, %s, %s)",
        [(day, pool_type, code) for pool_type, code in pairs],
    )


def _seed_hot(pg_test, codes: list[str], day: str = POOL_DATE) -> None:
    _seed(
        pg_test,
        "INSERT INTO hot_pool (snap_date, list_type, stock_code) VALUES (%s, %s, %s)",
        [(day, "hot", code) for code in codes],
    )


def _seed_lhb(pg_test, codes: list[str], day: str = POOL_DATE) -> None:
    _seed(
        pg_test,
        "INSERT INTO lhb_basic (trade_date, stock_code) VALUES (%s, %s)",
        [(day, code) for code in codes],
    )


def _seed_amounts(pg_test, pairs: list[tuple[str, float | None]],
                  day: str = POOL_DATE) -> None:
    _seed(
        pg_test,
        "INSERT INTO stock_daily_qfq (stock_code, trade_date, amount, source,"
        " value_origin) VALUES (%s, %s, %s, 'test', 'raw_identity')",
        [(code, day, amount) for code, amount in pairs],
    )

class FakeNoticeAdapter:
    """协议级 fake：`fetch_notice_list(thscode, ctime, limit)` 返回已映射行。"""

    name = "fuyao"

    def __init__(self, pages_by_code=None, exc_by_code=None, default_pages=None):
        self.pages_by_code = {k: list(v) for k, v in (pages_by_code or {}).items()}
        self.exc_by_code = dict(exc_by_code or {})
        self.default_pages = list(default_pages or [])
        self.calls: list[dict] = []
        self._served: dict[str, int] = {}

    def fetch_notice_list(self, thscode, ctime=None, limit=fuyao_adapter.NOTICE_PAGE_LIMIT):
        self.calls.append({"thscode": thscode, "ctime": ctime, "limit": limit})
        if thscode in self.exc_by_code:
            raise self.exc_by_code[thscode]
        series = self.pages_by_code.get(thscode) or self.default_pages
        index = self._served.get(thscode, 0)
        self._served[thscode] = index + 1
        page = series[min(index, len(series) - 1)] if series else _page([])
        # 上游 guid 全局唯一（stock_notice_guid_key）：fake 按 thscode 加前缀，
        # 使同一份 fixture 可服务多只票而不撞辅助唯一键。
        items = [
            dict(item, guid=f"{thscode}:{item.get('guid')}") if item.get("guid") else item
            for item in page["items"]
        ]
        return {
            "thscode": thscode,
            "items": map_notice_list_items(items, thscode),
            "next_ctime": page.get("next_ctime"),
        }


def _install_fake(monkeypatch, adapter: FakeNoticeAdapter) -> FakeNoticeAdapter:
    monkeypatch.setattr(fuyao_adapter, "FuyaoAdapter", lambda *a, **k: adapter)
    return adapter


class _FakeResponse:
    def __init__(self, status: int, body: str):
        self.status = status
        self._body = body.encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _stub_urlopen(monkeypatch, *, by_thscode=None, outcome=None) -> list[str]:
    seen: list[str] = []

    def _urlopen(req, timeout=None):
        seen.append(req.full_url)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(
            urllib.parse.urlparse(req.full_url).query).items()}
        entry = None
        if by_thscode is not None:
            entry = by_thscode.get(query.get("thscode"), outcome)
        else:
            entry = outcome
        if entry is None:
            raise AssertionError(f"未配置响应的 thscode: {query.get('thscode')}")
        if isinstance(entry, BaseException):
            raise entry
        status, body = entry
        return _FakeResponse(status, body)

    monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", _urlopen)
    return seen


def _install_real_adapter(monkeypatch) -> None:
    real_cls = fuyao_adapter.FuyaoAdapter
    monkeypatch.setattr(
        fuyao_adapter, "FuyaoAdapter",
        lambda *a, **k: real_cls(*a, sleep=lambda _s: None, **k),
    )


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    """默认给足 Key、钉死 .env 定位、并把池日期钉为固定自然日（不读墙钟）。"""
    monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, "test-key")
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
    monkeypatch.setattr(tools_notice, "today_str", lambda: POOL_DATE)


class TestComputePool:
    def test_union_of_four_sources_with_labels_and_deterministic_order(self, pg_test):
        _seed_zt(pg_test, [("zt", "000001"), ("dt", "600519"), ("zb", "300750")])
        _seed_hot(pg_test, ["600519", "002594"])
        _seed_lhb(pg_test, ["600519", "000002"])
        _seed_amounts(pg_test, [("600100", 999.0), ("600101", None)])
        conn = psycopg2.connect(pg_test)
        try:
            pool = compute_notice_pool(conn, POOL_DATE)
        finally:
            conn.close()
        assert [c["stock_code"] for c in pool["codes"]] == sorted(
            ["000001", "000002", "002594", "300750", "600100", "600519"]
        )
        by_code = {c["stock_code"]: c for c in pool["codes"]}
        assert by_code["600519"]["sources"] == ["zt_pool", "hot_pool", "lhb_basic"]
        assert by_code["600519"]["thscode"] == "600519.SH"
        assert by_code["600519"]["amount_rank"] is None
        assert by_code["000002"]["sources"] == ["lhb_basic"]
        assert by_code["000002"]["thscode"] == "000002.SZ"
        assert by_code["300750"]["sources"] == ["zt_pool"]  # 三池 zb 亦归 zt_pool 标签
        assert by_code["300750"]["thscode"] == "300750.SZ"
        assert by_code["600100"]["sources"] == ["amount_top75"]
        assert by_code["600100"]["amount_rank"] == 1
        assert pool["composition"] == {
            "zt_pool": 3, "hot_pool": 2, "lhb_basic": 2, "amount_top75": 1,
        }
        assert pool["union_size"] == 6
        assert pool["unmapped"] == []
        assert [s for s in POOL_SOURCES] == [
            "zt_pool", "hot_pool", "lhb_basic", "amount_top75"
        ]

    def test_other_dates_rows_are_not_in_todays_pool(self, pg_test):
        _seed_zt(pg_test, [("zt", "000001")], day=OTHER_DATE)
        _seed_hot(pg_test, ["600519"], day=OTHER_DATE)
        _seed_lhb(pg_test, ["000002"], day=OTHER_DATE)
        _seed_amounts(pg_test, [("600100", 999.0)], day=OTHER_DATE)
        conn = psycopg2.connect(pg_test)
        try:
            pool = compute_notice_pool(conn, POOL_DATE)
        finally:
            conn.close()
        assert pool["codes"] == []
        assert pool["union_size"] == 0

    def test_amount_top75_matches_amount_rank_and_cuts_at_75(self, pg_test):
        pairs = [(f"6000{i:02d}", 1000.0 + i) for i in range(1, 77)]  # 76 只非空
        pairs += [("600077", None), ("600078", None)]
        pairs += [("600079", 1000.0), ("600080", 500.0)]  # 与 600001 同额（按代码决胜）
        _seed_amounts(pg_test, pairs)
        conn = psycopg2.connect(pg_test)
        try:
            expected = select_amount_rank(conn, POOL_DATE, AMOUNT_TOP_N)
            pool = compute_notice_pool(conn, POOL_DATE)
        finally:
            conn.close()
        assert AMOUNT_TOP_N == 75
        assert pool["composition"]["amount_top75"] == 75
        assert {c["stock_code"]: c["amount_rank"] for c in pool["codes"]} == {
            row["stock_code"]: index
            for index, row in enumerate(expected, start=1)
        }
        codes = {c["stock_code"] for c in pool["codes"]}
        assert "600080" not in codes  # 第 76 名之后不入池
        assert "600077" not in codes and "600078" not in codes  # amount NULL 剔除

    def test_unmappable_codes_are_skipped_and_disclosed(self, pg_test):
        _seed_lhb(pg_test, ["900901", "000002"])
        _seed_amounts(pg_test, [("600100", 1.0)])
        conn = psycopg2.connect(pg_test)
        try:
            pool = compute_notice_pool(conn, POOL_DATE)
        finally:
            conn.close()
        assert [c["stock_code"] for c in pool["codes"]] == ["000002", "600100"]
        assert pool["unmapped"] == ["900901"]


class TestFetchStockNoticeTool:
    def _seed_minimal_pool(self, pg_test) -> None:
        _seed_hot(pg_test, ["600519", "002594"])
        _seed_lhb(pg_test, ["600519"])

    def test_first_capture_writes_rows_pool_snapshot_cursor_and_ledger(
        self, pg_test, monkeypatch
    ):
        self._seed_minimal_pool(pg_test)
        fake = _install_fake(monkeypatch, FakeNoticeAdapter(
            default_pages=[_page(_fixture_items(), next_ctime="1.783000000000000E9")]))
        result = fetch_stock_notice(limit=2)
        assert result["status"] == "ok"
        assert result["tool"] == "fetch_stock_notice"
        assert result["pool_date"] == POOL_DATE
        assert result["source"] == "fuyao"
        # 重点池完整定义（2 只）→ 按 code 升序取前 2 只，实发 2 次请求
        assert result["pool"]["size"] == 2
        assert result["pool"]["requested"] == 2
        assert result["pool"]["partial_run"] is False
        assert result["requests"] == 2
        assert result["rows"] == 6
        assert "池外公司的公告本表没有" in result["pool"]["disclosure"]
        assert [c["thscode"] for c in fake.calls] == ["002594.SZ", "600519.SH"]

        # 池快照：完整定义 2 行 + 来源标签（可复算「为什么只采这些」）
        pool_rows = _pool_rows(pg_test)
        assert [(r["stock_code"], r["thscode"], r["sources"]) for r in pool_rows] == [
            ("002594", "002594.SZ", "hot_pool"),
            ("600519", "600519.SH", "hot_pool,lhb_basic"),
        ]
        assert set(pool_rows[0]) >= set(STOCK_NOTICE_POOL_FIELDS) | {"pool_date"}
        # 公告行：每票 3 行、10 列 + source/时间戳
        rows = _notice_rows(pg_test, "600519.SH")
        assert [r["seq"] for r in rows] == sorted(FIXTURE_SEQS)
        assert {r["source"] for r in rows} == {"fuyao"}
        assert set(rows[0]) >= set(STOCK_NOTICE_FIELDS) | {"source", "created_at"}
        assert len(_notice_rows(pg_test)) == 6
        # 游标：每票一行水位（最新已知公告 time 原值）
        cursors = _cursors(pg_test)
        assert set(cursors) == {"002594.SZ", "600519.SH"}
        assert cursors["600519.SH"]["watermark_ts"] == pytest.approx(FIXTURE_TS_MAX)
        assert cursors["600519.SH"]["last_ctime"] == "1.783000000000000E9"
        assert cursors["600519.SH"]["last_rows"] == 3
        assert cursors["600519.SH"]["last_status"] == "ok"
        # 台账：池大小与请求数可归因
        (log,) = _ledger(pg_test)
        assert log["status"] == "ok"
        assert log["source"] == "fuyao"
        assert log["rows"] == 6
        assert "pool=2" in log["detail"]
        assert "requests=2" in log["detail"]
        assert "codes=2" in log["detail"]

    def test_second_round_same_data_is_incremental_no_duplicate_rows(
        self, pg_test, monkeypatch
    ):
        self._seed_minimal_pool(pg_test)
        _install_fake(monkeypatch, FakeNoticeAdapter(
            default_pages=[_page(_fixture_items())]))
        first = fetch_stock_notice(limit=1)
        assert first["rows"] == 3
        before = _notice_rows(pg_test)
        watermark = _cursors(pg_test)["002594.SZ"]["watermark_ts"]

        fake = _install_fake(monkeypatch, FakeNoticeAdapter(
            default_pages=[_page(_fixture_items())]))
        second = fetch_stock_notice(limit=1)
        assert second["status"] == "ok"
        assert second["rows"] == 0  # 只增量：无新公告
        assert second["requests"] == 1  # 只打 1 页（水位命中即停）
        assert second["empty_kind"] == "no_data_for_date"
        assert second["codes"][0]["stop_reason"] == "reached_watermark"
        assert second["codes"][0]["new_rows"] == 0
        assert len(fake.calls) == 1
        assert _notice_rows(pg_test) == before  # 不重复行、不重写旧行
        assert len(_notice_rows(pg_test)) == 3
        assert _cursors(pg_test)["002594.SZ"]["watermark_ts"] == watermark
        logs = _ledger(pg_test)
        assert [log["status"] for log in logs] == ["empty", "ok"]
        assert logs[0]["error_kind"] == "no_data_for_date"
        assert "requests=1" in logs[0]["detail"]

    def test_incremental_round_fetches_new_items_and_stops_at_watermark(
        self, pg_test, monkeypatch
    ):
        _seed_hot(pg_test, ["600519"])
        _install_fake(monkeypatch, FakeNoticeAdapter(
            default_pages=[_page(_fixture_items())]))
        fetch_stock_notice()
        assert len(_notice_rows(pg_test)) == 3

        newer = _raw_item("60700001", ts="1.796000000000000E9")
        newer2 = _raw_item("60700002", ts="1.795999999999000E9")
        known = _fixture_items()[0]  # 水位内的已知公告
        older = _fixture_items()[2]
        fake = _install_fake(monkeypatch, FakeNoticeAdapter(default_pages=[
            _page([newer, newer2], next_ctime="1.795900000000000E9"),
            _page([known, older], next_ctime="1.790000000000000E9"),
        ]))
        result = fetch_stock_notice()
        code = result["codes"][0]
        assert code["status"] == "ok"
        assert code["requests"] == 2  # 第 1 页全为新 → 翻第 2 页到水位即停
        assert code["stop_reason"] == "reached_watermark"
        assert code["truncated"] is False
        assert code["new_rows"] == 2
        assert [c["ctime"] for c in fake.calls] == [None, "1.795900000000000E9"]
        rows = _notice_rows(pg_test, "600519.SH")
        assert len(rows) == 5
        assert {r["seq"] for r in rows} >= {"60700001", "60700002"}
        assert _cursors(pg_test)["600519.SH"]["watermark_ts"] == pytest.approx(
            1796000000.0
        )
        assert result["requests"] == 2
        assert result["rows"] == 2

    def test_first_capture_stops_after_one_page_even_with_next_ctime(
        self, pg_test, monkeypatch
    ):
        _seed_hot(pg_test, ["600519"])
        fake = _install_fake(monkeypatch, FakeNoticeAdapter(default_pages=[
            _page(_fixture_items(), next_ctime="1.783000000000000E9"),
            _page([_raw_item("60000000", ts="1.780000000000000E9")]),
        ]))
        result = fetch_stock_notice()
        code = result["codes"][0]
        assert code["requests"] == 1  # 无游标：只取最新一页，不深翻历史
        assert code["stop_reason"] == "first_capture_one_page"
        assert code["truncated"] is False
        assert len(fake.calls) == 1
        assert len(_notice_rows(pg_test)) == 3

    def test_page_cap_truncates_and_discloses(self, pg_test, monkeypatch):
        _seed_hot(pg_test, ["600519"])
        _install_fake(monkeypatch, FakeNoticeAdapter(
            default_pages=[_page(_fixture_items())]))
        fetch_stock_notice()
        # 有游标且每页全为新（时间都晚于水位）→ 撞页数上限即停并披露截断
        pages = [
            _page([_raw_item(f"608000{i}", ts=f"1.80{i}000000000000E9")],
                   next_ctime=f"1.80{i}000000000000E9")
            for i in range(1, 6)
        ]
        fake = _install_fake(monkeypatch, FakeNoticeAdapter(default_pages=pages))
        result = fetch_stock_notice()
        code = result["codes"][0]
        assert code["requests"] == tools_notice.NOTICE_MAX_PAGES_PER_CODE
        assert code["stop_reason"] == "page_cap"
        assert code["truncated"] is True
        assert len(fake.calls) == tools_notice.NOTICE_MAX_PAGES_PER_CODE
        assert "truncated" in result["codes"][0]

    def test_daily_limited_stops_remaining_codes(self, pg_test, monkeypatch):
        _seed_hot(pg_test, ["600519", "002594", "300750"])
        fake = _install_fake(monkeypatch, FakeNoticeAdapter(exc_by_code={
            "002594.SZ": FuyaoDailyLimitError(
                "fuyao 今日额度已达上限（HTTP 429 code=4001 daily_limited）"),
        }))
        result = fetch_stock_notice()
        assert result["status"] == "error"
        assert result["requests"] == 1  # 立即停轮：后续票不再发请求
        assert result["aborted"] is True
        assert result["skipped_codes"] == ["300750", "600519"]
        assert result["error_kind"] == "fetch_failed"
        assert len(fake.calls) == 1
        assert _notice_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"
        assert log["error_kind"] == "fetch_failed"
        assert _cursors(pg_test) == {}  # 失败不写游标

    def test_config_error_stops_round_without_retry(self, pg_test, monkeypatch):
        _seed_hot(pg_test, ["600519", "002594"])
        fake = _install_fake(monkeypatch, FakeNoticeAdapter(exc_by_code={
            "002594.SZ": FuyaoConfigError(
                "fuyao 配置错误：未设置 " + fuyao_adapter.API_KEY_ENV),
        }))
        result = fetch_stock_notice()
        assert result["status"] == "error"
        assert result["aborted"] is True
        assert result["skipped_codes"] == ["600519"]
        assert len(fake.calls) == 1
        assert "配置错误" in result["error"]
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"

    def test_consecutive_connection_failures_trip_circuit_breaker(
        self, pg_test, monkeypatch
    ):
        _seed_hot(pg_test, ["600519", "600000", "600001", "002594", "300750"])
        fake = _install_fake(monkeypatch, FakeNoticeAdapter(exc_by_code={
            code: urllib.error.URLError("tls eof")
            for code in ("002594.SZ", "300750.SZ", "600000.SH", "600001.SH")
        }))
        result = fetch_stock_notice()
        assert result["status"] == "error"
        assert result["aborted"] is True
        assert len(fake.calls) == tools_notice.CONSECUTIVE_CONNECTION_FAILURE_LIMIT
        assert result["error_kind"] == "upstream_unreachable"
        assert result["retry_advice"]
        assert result["requests"] == len(fake.calls)

    def test_single_code_failure_keeps_others_and_reports_partial_error(
        self, pg_test, monkeypatch
    ):
        _seed_hot(pg_test, ["600519", "002594"])
        _install_fake(monkeypatch, FakeNoticeAdapter(
            default_pages=[_page(_fixture_items())],
            exc_by_code={"002594.SZ": FetchError("fuyao 502 服务端异常")}))
        result = fetch_stock_notice()
        assert result["status"] == "ok"
        assert result["rows"] == 3
        assert result["partial_error"].startswith("002594.SZ: ")
        assert result["pool"]["requested"] == 2
        assert {r["thscode"] for r in _notice_rows(pg_test)} == {"600519.SH"}
        assert set(_cursors(pg_test)) == {"600519.SH"}
        (log,) = _ledger(pg_test)
        assert log["status"] == "ok"
        assert "partial_error" in log["detail"]

    def test_empty_pool_makes_no_request_and_records_empty(self, pg_test, monkeypatch):
        fake = _install_fake(monkeypatch, FakeNoticeAdapter())
        result = fetch_stock_notice()
        assert result["status"] == "ok"
        assert result["rows"] == 0
        assert result["requests"] == 0
        assert result["pool"]["size"] == 0
        assert result["empty_kind"] == "no_data_for_date"
        assert result["note"]
        assert fake.calls == []
        assert _pool_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "empty"
        assert log["error_kind"] == "no_data_for_date"
        assert "pool=0" in log["detail"]

    def test_pool_snapshot_is_full_even_when_run_is_truncated(self, pg_test, monkeypatch):
        _seed_hot(pg_test, ["600519", "002594", "300750"])
        _install_fake(monkeypatch, FakeNoticeAdapter(
            default_pages=[_page(_fixture_items())]))
        result = fetch_stock_notice(limit=1)
        assert result["pool"]["size"] == 3
        assert result["pool"]["requested"] == 1
        assert result["pool"]["partial_run"] is True
        assert result["requests"] == 1
        assert len(_pool_rows(pg_test)) == 3  # 池快照按完整定义落
        assert {r["thscode"] for r in _notice_rows(pg_test)} == {"002594.SZ"}
        (log,) = _ledger(pg_test)
        assert "partial_run" in log["detail"]

    def test_invalid_limit_or_pool_date_rejected_before_connect(self, pg_test, monkeypatch):
        fake = _install_fake(monkeypatch, FakeNoticeAdapter())
        for bad_limit in (0, -3, True, "2"):
            bad = fetch_stock_notice(limit=bad_limit)
            assert bad["status"] == "error"
            assert "limit" in bad["error"]
        bad_date = fetch_stock_notice(pool_date="2026-13-99")
        assert bad_date["status"] == "error"
        assert _ledger(pg_test) == []
        assert fake.calls == []

    def test_real_adapter_path_through_stubbed_http(self, pg_test, monkeypatch):
        _seed_hot(pg_test, ["600519", "002594"])
        _install_real_adapter(monkeypatch)
        body = json.dumps(_payload())
        other = _payload()
        for item in other["data"]["items"]:  # guid/seq 全局唯一：第二只票换一套
            item["seq"] = "9" + item["seq"]
            item["guid"] = "9" + item["guid"]
        seen = _stub_urlopen(monkeypatch, by_thscode={
            "600519.SH": (200, body),
            "002594.SZ": (200, json.dumps(other)),
        })
        result = fetch_stock_notice()
        assert result["status"] == "ok"
        assert result["rows"] == 6
        assert len(seen) == 2
        queries = [
            {k: v[0] for k, v in urllib.parse.parse_qs(
                urllib.parse.urlparse(url).query).items()}
            for url in seen
        ]
        assert queries == [
            {"thscode": "002594.SZ", "limit": "100"},
            {"thscode": "600519.SH", "limit": "100"},
        ]
        assert {urllib.parse.urlparse(url).path for url in seen} == {NOTICE_LIST_PATH}
        rows = _notice_rows(pg_test, "600519.SH")
        first = next(r for r in rows if r["seq"] == "60696029")
        assert first["notice_date"] == "2026-11-28"
        assert first["publish_ts"] == pytest.approx(FIXTURE_TS_MAX)
        assert first["publish_time"].astimezone(timezone.utc) == datetime(
            2026, 11, 27, 16, 6, 46, 696029, tzinfo=timezone.utc
        )


class TestStockNoticeCli:
    def test_happy_path_output_shape(self, pg_test, monkeypatch, capsys):
        _seed_hot(pg_test, ["600519"])
        _install_fake(monkeypatch, FakeNoticeAdapter(
            default_pages=[_page(_fixture_items())]))
        rc = scheduler.main(["stock-notice", "--limit", "1"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["job"] == "stock-notice"
        assert out["status"] == "ok"
        assert out["pool_date"] == POOL_DATE
        assert out["requests"] == 1
        assert out["rows"] == 3
        assert len(_notice_rows(pg_test)) == 3

    def test_all_codes_failed_exits_1(self, pg_test, monkeypatch, capsys):
        _seed_hot(pg_test, ["600519"])
        _install_fake(monkeypatch, FakeNoticeAdapter(exc_by_code={
            "600519.SH": FetchError("fuyao 今日额度已达上限"),
        }))
        rc = scheduler.main(["stock-notice"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["job"] == "stock-notice"
        assert out["status"] == "error"

    def test_empty_pool_exits_0(self, pg_test, monkeypatch, capsys):
        _install_fake(monkeypatch, FakeNoticeAdapter())
        rc = scheduler.main(["stock-notice"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["status"] == "ok"
        assert out["empty_kind"] == "no_data_for_date"

    def test_date_option_selects_pool_day(self, pg_test, monkeypatch, capsys):
        _seed_hot(pg_test, ["600519"], day=OTHER_DATE)
        _install_fake(monkeypatch, FakeNoticeAdapter(
            default_pages=[_page(_fixture_items())]))
        rc = scheduler.main(["stock-notice", "--date", OTHER_DATE])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["pool_date"] == OTHER_DATE
        assert out["rows"] == 3
        assert _ledger(pg_test, OTHER_DATE)[0]["section"] == "stock_notice"


class TestRepositoryBoundaries:
    def test_replace_pool_day_none_keeps_rows_and_empty_clears(self, pg_test):
        rows = [
            {"stock_code": "600519", "thscode": "600519.SH",
             "sources": ["hot_pool", "lhb_basic"], "amount_rank": None},
            {"stock_code": "002594", "thscode": "002594.SZ",
             "sources": ["hot_pool"], "amount_rank": 7},
        ]
        conn = psycopg2.connect(pg_test)
        try:
            assert replace_stock_notice_pool_day(conn, POOL_DATE, rows) == 2
            assert replace_stock_notice_pool_day(conn, POOL_DATE, None) == 0
            kept = _pool_rows(pg_test)
            assert [r["stock_code"] for r in kept] == ["002594", "600519"]
            assert kept[1]["sources"] == "hot_pool,lhb_basic"
            assert kept[0]["amount_rank"] == 7
            replace_stock_notice_pool_day(conn, POOL_DATE, rows[:1])
            assert [r["stock_code"] for r in _pool_rows(pg_test)] == ["600519"]
            replace_stock_notice_pool_day(conn, POOL_DATE, [])
            assert _pool_rows(pg_test) == []
        finally:
            conn.close()

    def test_upsert_notice_rows_dedupes_and_counts_inserted_only(self, pg_test):
        rows = map_notice_list_items(_fixture_items(), "600519.SH")
        conn = psycopg2.connect(pg_test)
        try:
            inserted = upsert_stock_notice_rows(
                conn, rows + [dict(rows[0], title="后写覆盖")]
            )
            assert inserted == 3  # 同 (thscode, seq) last-wins 去重
            stored = _notice_rows(pg_test, "600519.SH")
            assert len(stored) == 3
            assert next(r for r in stored if r["seq"] == "60696029")["title"] == "后写覆盖"
            assert upsert_stock_notice_rows(conn, rows) == 0  # 再写零新行
            assert len(_notice_rows(pg_test, "600519.SH")) == 3
        finally:
            conn.close()

    def test_select_cursors_missing_codes_absent(self, pg_test):
        conn = psycopg2.connect(pg_test)
        try:
            assert load_stock_notice_cursors(conn, ["600519.SH"]) == {}
        finally:
            conn.close()
