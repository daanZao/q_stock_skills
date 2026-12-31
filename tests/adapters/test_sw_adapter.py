"""申万官网薄封装（issue #118，spec #111）：录制响应解析 + 量纲换算 + 窗口过滤。

fixture 为 2026-10-23/24 实抓响应裁剪（tests/fixtures/sw/，README 见
docs/research/2026-10-20-sw-boards-mapping.md 与量纲对拍记录）。测试不触网：
解析为纯函数直喂 fixture；fetch_sw_board_history 的窗口过滤经 monkeypatch
替换 _get_json 驱动。
"""

import json

import pytest

from qstock_cli.adapters._sw_board import (
    check_sw_envelope,
    map_sw_analysis_rows,
    map_sw_board_list,
    map_sw_current_rows,
    map_sw_trend_rows,
)
from qstock_core.domain.errors import FetchError
from qstock_cli.adapters.sw_adapter import SwSResearchAdapter
from tests.support.fixtures import fixtures

FIXTURES = fixtures("sw")


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- current（实时快照）

def test_current_l1_rows_units_and_derived():
    rows = map_sw_current_rows(_load("current_l1.json")["data"]["results"], 1)
    assert len(rows) == 3
    agri = next(r for r in rows if r["board_code"] == "801010")
    assert agri["board_type"] == "industry_l1"
    assert agri["board_name"] == "农林牧渔"
    # 量纲：l5 百万元→万元 ×1e2；l11 万手→股 ×1e6（2026-10-24 收盘对拍核实）
    assert agri["amount"] == pytest.approx(22352.71 * 1e2)
    assert agri["volume"] == int(2963.00 * 1e6)
    # 价格直取 + 派生（最新/昨收派生涨跌幅、高低/昨收派生振幅）
    assert agri["latest_price"] == 2491.17
    assert agri["pre_close"] == 2491.92
    assert agri["open"] == 2475.69
    assert agri["change_amount"] == pytest.approx(2491.17 - 2491.92)
    assert agri["change_percent"] == pytest.approx(
        (2491.17 - 2491.92) / 2491.92 * 100
    )
    assert agri["amplitude"] == pytest.approx(
        (2494.40 - 2440.51) / 2491.92 * 100
    )
    # 申万不发布列恒 None（三字段第四态废弃口径）
    assert agri["volume_ratio"] is None
    assert agri["leading_stock"] is None
    assert agri["leading_change"] is None
    assert agri["stock_count"] is None


def test_current_l2_rows_board_type():
    rows = map_sw_current_rows(_load("current_l2.json")["data"]["results"], 2)
    assert all(r["board_type"] == "industry_l2" for r in rows)
    assert all(r["board_code"].startswith("801") for r in rows)


def test_current_missing_values_not_fabricated():
    records = _load("current_l1.json")["data"]["results"]
    broken = dict(records[0], l3="-", l5="", l11=None)
    row = map_sw_current_rows([broken], 1)[0]
    assert row["pre_close"] is None
    assert row["amount"] is None
    assert row["volume"] is None
    # 昨收缺失：派生涨跌/振幅不可算，置 None 不伪造
    assert row["change_percent"] is None
    assert row["change_amount"] is None
    assert row["amplitude"] is None


# ---------------------------------------------------------------- trend（历史 K 线）

def test_trend_rows_units_markup_and_amplitude():
    data = _load("trend_801010.json")["data"]
    rows = map_sw_trend_rows(data, 1, "801010", "农林牧渔")
    assert len(rows) == 4
    last = rows[-1]
    assert last["trade_date"] == "20261023"
    # markup/hike 接口直给（akshare 封装会丢弃，自写适配取回）
    assert last["change_percent"] == -0.03
    assert last["change_amount"] == -0.75
    # 量纲：bargainsum 亿元→万元 ×1e4；bargainamount 亿股→股 ×1e8
    assert last["amount"] == pytest.approx(223.52707228 * 1e4)
    assert last["volume"] == int(29.62997614 * 1e8)
    # 振幅 = (最高−最低)/昨收（昨收=上一行收盘）；首行无昨收为 None
    prev_close = rows[-2]["latest_price"]
    assert last["amplitude"] == pytest.approx((2493.67 - 2442.52) / prev_close * 100)
    assert rows[0]["trade_date"] == "19991230"  # 历史深度至 1999
    assert rows[0]["amplitude"] is None
    assert all(r["board_type"] == "industry_l1" for r in rows)
    assert all(r["board_code"] == "801010" for r in rows)


# ---------------------------------------------------------------- analysis（每日分析报表）

def test_analysis_rows_valuation_dims():
    records = _load("analysis_l1.json")["data"]["results"]
    rows = map_sw_analysis_rows(records, 1)
    agri = next(r for r in rows if r["board_code"] == "801010")
    # bargaindate ISO 带时区 → yyyymmdd
    assert agri["trade_date"] == "20261023"
    assert agri["level"] == 1
    assert agri["close_index"] == 2491.17
    assert agri["turnover_rate"] == 4.65
    assert agri["pe_ratio"] == 78.88
    assert agri["pb_ratio"] == 2.37
    assert agri["dividend_yield"] == 1.43
    # 流通市值 亿元→万元 ×1e4（ADR 0006）
    assert agri["float_cap"] == pytest.approx(5664.54 * 1e4)


# ---------------------------------------------------------------- 板块清单

def test_board_list_from_current_raw():
    raw = {
        1: _load("current_l1.json")["data"]["results"],
        2: _load("current_l2.json")["data"]["results"],
    }
    boards = map_sw_board_list(raw)
    assert {b["level"] for b in boards} == {1, 2}
    assert all({"board_code", "board_name", "level"} <= set(b) for b in boards)


# ---------------------------------------------------------------- 信封校验

def test_envelope_rejects_bad_code_and_shape():
    with pytest.raises(ValueError):
        check_sw_envelope({"code": "500", "message": "boom", "data": {}}, "t")
    with pytest.raises(ValueError):
        check_sw_envelope({"code": "200", "data": None}, "t")
    with pytest.raises(ValueError):
        check_sw_envelope([1, 2], "t")
    check_sw_envelope({"code": "200", "message": "ok", "data": {"count": 0}}, "t")


# ---------------------------------------------------------------- 窗口过滤（HTTP 层 monkeypatch）

def test_history_window_filter(monkeypatch):
    """fetch_sw_board_history 客户端过滤 [start, end]：trend 一次调用即全历史。"""
    adapter = SwSResearchAdapter(request_interval_s=0)
    payload = _load("trend_801010.json")
    monkeypatch.setattr(adapter, "_get_json", lambda *a, **k: payload)
    board = {"board_code": "801010", "board_name": "农林牧渔", "level": 1}
    rows = adapter.fetch_sw_board_history(board, "20261020", "20261023")
    assert [r["trade_date"] for r in rows] == ["20261022", "20261023"]
    assert adapter.fetch_sw_board_history(board, "19990101", "19990131") == []


def test_fetch_sw_board_trend_rows_keeps_unparseable_bargaindate(monkeypatch):
    """未过滤全量 trend 行保留 bargaindate 无法解析（trade_date=None）的行供 close 先验。"""
    adapter = SwSResearchAdapter(request_interval_s=0)
    payload = _load("trend_801010.json")
    records = list(payload["data"])
    bad = dict(records[0], bargaindate=None)
    monkeypatch.setattr(
        adapter, "_get_json", lambda *a, **k: {"code": "200", "data": [bad] + records}
    )
    board = {"board_code": "801010", "board_name": "农林牧渔", "level": 1}
    trend_rows = adapter.fetch_sw_board_trend_rows(board)
    assert len(trend_rows) == len(records) + 1
    assert trend_rows[0]["trade_date"] is None
    hist = adapter.fetch_sw_board_history(board, "19990101", "20991231")
    assert all(r["trade_date"] is not None for r in hist)
    assert len(hist) == len(records)


# ---------------------------------------------------------------- 分页参数化与区间回补（issue #501）

class _FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return self._body


def test_paged_results_custom_page_size_multi_page_and_early_stop(monkeypatch):
    """单季 >2000 行多页拼接完整；达到 count 即停止，不再拉空页。"""
    adapter = SwSResearchAdapter(request_interval_s=0)
    seen = []
    records = [{"i": i} for i in range(4500)]

    def fake_get_json(url, params, context, **kwargs):
        seen.append((params["page"], params["page_size"]))
        start = (params["page"] - 1) * params["page_size"]
        return {
            "code": "200",
            "data": {
                "count": len(records),
                "results": records[start : start + params["page_size"]],
            },
        }

    monkeypatch.setattr(adapter, "_get_json", fake_get_json)
    results = adapter._get_paged_results(
        "u", {}, "ctx", page_size=2000, max_pages=50
    )
    assert len(results) == 4500
    assert seen == [(1, 2000), (2, 2000), (3, 2000)]


def test_paged_results_stops_at_count_without_extra_page(monkeypatch):
    adapter = SwSResearchAdapter(request_interval_s=0)
    seen = []

    def fake_get_json(url, params, context, **kwargs):
        seen.append(params["page"])
        return {"code": "200", "data": {"count": 2, "results": [{"a": 1}, {"a": 2}]}}

    monkeypatch.setattr(adapter, "_get_json", fake_get_json)
    results = adapter._get_paged_results(
        "u", {}, "ctx", page_size=2000, max_pages=50
    )
    assert len(results) == 2
    assert seen == [1]


def test_paged_results_max_pages_custom_guard(monkeypatch):
    adapter = SwSResearchAdapter(request_interval_s=0)
    seen = []

    def fake_get_json(url, params, context, **kwargs):
        seen.append(params["page"])
        return {"code": "200", "data": {"count": 999999, "results": [{"a": 1}]}}

    monkeypatch.setattr(adapter, "_get_json", fake_get_json)
    adapter._get_paged_results("u", {}, "ctx", page_size=7, max_pages=2)
    assert seen == [1, 2]


def test_analysis_default_paging_keeps_legacy_guard(monkeypatch):
    """不传新区间参数：单日估值请求仍用 page_size=50、max_pages=20 原护栏。"""
    adapter = SwSResearchAdapter(request_interval_s=0)
    calls = []

    def fake_get_json(url, params, context, **kwargs):
        calls.append(dict(params))
        return {"code": "200", "data": {"count": 999999, "results": [{"x": 1}]}}

    monkeypatch.setattr(adapter, "_get_json", fake_get_json)
    adapter.fetch_sw_board_analysis("20261023", "20261023")
    # 双级 × 20 页护栏，page_size 固定 50
    assert len(calls) == 40
    assert all(c["page_size"] == 50 for c in calls)
    assert {c["index_type"] for c in calls} == {"一级行业", "二级行业"}
    for lvl in ("一级行业", "二级行业"):
        assert [c["page"] for c in calls if c["index_type"] == lvl] == list(range(1, 21))
    assert all(c["start_date"] == "2026-10-23" and c["end_date"] == "2026-10-23" for c in calls)
    assert all(c["type"] == "DAY" and c["swindexcode"] == "all" for c in calls)


def test_get_json_retries_timeout_with_exponential_backoff(monkeypatch):
    from qstock_cli.adapters import sw_adapter as mod

    adapter = SwSResearchAdapter(request_interval_s=0)
    sleeps = []
    attempts = {"n": 0}
    payload = {"code": "200", "data": {"count": 0, "results": []}}

    def fake_urlopen(req, timeout, context):
        attempts["n"] += 1
        if attempts["n"] <= 2:
            raise TimeoutError("timed out")
        return _FakeResponse(json.dumps(payload).encode())

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(mod, "sleep", sleeps.append)
    out = adapter._get_json("https://example.test/x", {}, "ctx", retry_backoff_s=(5.0, 15.0))
    assert out == payload
    assert attempts["n"] == 3
    assert sleeps == [5.0, 15.0]


def test_get_json_retries_http_5xx(monkeypatch):
    import urllib.error

    from qstock_cli.adapters import sw_adapter as mod

    adapter = SwSResearchAdapter(request_interval_s=0)
    sleeps = []
    attempts = {"n": 0}
    payload = {"code": "200", "data": {"count": 0, "results": []}}

    def fake_urlopen(req, timeout, context):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise urllib.error.HTTPError("u", 503, "busy", {}, None)
        return _FakeResponse(json.dumps(payload).encode())

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(mod, "sleep", sleeps.append)
    out = adapter._get_json("https://example.test/x", {}, "ctx", retry_backoff_s=(5.0, 15.0, 45.0))
    assert out == payload
    assert attempts["n"] == 2
    assert sleeps == [5.0]


def test_get_json_retry_exhausted_raises_after_max_attempts(monkeypatch):
    from qstock_cli.adapters import sw_adapter as mod

    adapter = SwSResearchAdapter(request_interval_s=0)
    sleeps = []

    def fake_urlopen(req, timeout, context):
        raise TimeoutError("timed out")

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(mod, "sleep", sleeps.append)
    with pytest.raises(FetchError):
        adapter._get_json("https://example.test/x", {}, "ctx", retry_backoff_s=(5.0, 15.0, 45.0))
    assert sleeps == [5.0, 15.0, 45.0]


def test_get_json_does_not_retry_4xx_or_business_error(monkeypatch):
    import urllib.error

    from qstock_cli.adapters import sw_adapter as mod

    adapter = SwSResearchAdapter(request_interval_s=0)
    sleeps = []
    monkeypatch.setattr(mod, "sleep", sleeps.append)

    def fake_4xx(req, timeout, context):
        raise urllib.error.HTTPError("u", 400, "bad", {}, None)

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_4xx)
    with pytest.raises(FetchError):
        adapter._get_json("https://example.test/x", {}, "ctx", retry_backoff_s=(5.0, 15.0))
    assert sleeps == []

    attempts = {"n": 0}

    def fake_biz(req, timeout, context):
        attempts["n"] += 1
        return _FakeResponse(json.dumps({"code": "500", "message": "x", "data": {}}).encode())

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_biz)
    with pytest.raises(FetchError):
        adapter._get_json("https://example.test/x", {}, "ctx", retry_backoff_s=(5.0, 15.0))
    assert attempts["n"] == 1
    assert sleeps == []


def test_range_backfill_default_interval_floor_and_page_size():
    from qstock_cli.adapters.sw_adapter import (
        MIN_RANGE_REQUEST_INTERVAL_S,
        RANGE_MAX_PAGES,
        RANGE_PAGE_SIZE,
        RANGE_REQUEST_INTERVAL_S,
    )

    assert RANGE_PAGE_SIZE == 2000
    assert RANGE_MAX_PAGES >= 4
    assert RANGE_REQUEST_INTERVAL_S >= 1.5 and MIN_RANGE_REQUEST_INTERVAL_S == 1.5


def test_paged_results_require_complete_rejects_truncation(monkeypatch):
    adapter = SwSResearchAdapter(request_interval_s=0)

    def fake_get_json(url, params, context, **kwargs):
        start = (params["page"] - 1) * params["page_size"]
        return {
            "code": "200",
            "data": {"count": 4500, "results": [{"i": i} for i in range(start, min(start + params["page_size"], 4500))]},
        }

    monkeypatch.setattr(adapter, "_get_json", fake_get_json)
    # 默认不严格要求完整性（兼容单日原行为）：只拿到护栏内两页
    partial = adapter._get_paged_results("u", {}, "ctx", page_size=2000, max_pages=2)
    assert len(partial) == 4000
    # 区间回补严格要求：未拿满 count 抛 FetchError，绝不静默落部分行
    with pytest.raises(FetchError, match="分页不完整"):
        adapter._get_paged_results(
            "u", {}, "ctx", page_size=2000, max_pages=2, require_complete=True
        )


def test_paged_results_require_complete_accepts_exact_count(monkeypatch):
    adapter = SwSResearchAdapter(request_interval_s=0)

    def fake_get_json(url, params, context, **kwargs):
        start = (params["page"] - 1) * params["page_size"]
        return {
            "code": "200",
            "data": {"count": 4500, "results": [{"i": i} for i in range(start, min(start + params["page_size"], 4500))]},
        }

    monkeypatch.setattr(adapter, "_get_json", fake_get_json)
    rows = adapter._get_paged_results(
        "u", {}, "ctx", page_size=2000, max_pages=50, require_complete=True
    )
    assert len(rows) == 4500
