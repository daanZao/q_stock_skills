"""fuyao 官方 REST 异动监控适配器测试（issue #330，Spec #309 D4）：全离线、不触网。

fixture `tests/fixtures/fuyao/abnormal_monitor_current.json` /
`abnormal_monitor_history.json` **按 2026-12-20 真实探针（`state=current` 1 页 13 条、
`state=history` 26 页 757 条，请求条件见 `docs/abnormal-monitor-cli.md`）的实测字段
形状手写**（`data={item[], pagination:{page,size,total,has_next}}`、item 6 字段），
非真实响应录制。HTTP 层以 monkeypatch 替换 `urllib.request.urlopen`，等待以注入的
sleep 记录器断言（不读墙钟、不真睡）。本套件不触 PG。
"""

import json
import urllib.parse

import pytest

from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import (
    ABNORMAL_MONITOR_MAX_PAGES,
    ABNORMAL_MONITOR_PAGE_SIZE,
    ABNORMAL_MONITOR_PATH,
    MIN_INTERVAL_S,
    FuyaoAdapter,
    map_abnormal_monitor_rows,
)
from qstock_core.domain.errors import FetchError
from qstock_core.runtime.fuyao import FuyaoConfigError, FuyaoDailyLimitError
from qstock_core.domain.fields import ABNORMAL_MONITOR_FIELDS
from tests.support.fixtures import fixtures

FIXTURES = fixtures("fuyao")
API_KEY = "test-api-key"


def _payload(name: str = "abnormal_monitor_current.json") -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _items(name: str = "abnormal_monitor_current.json") -> list[dict]:
    return _payload(name)["data"]["item"]


class FakeResponse:
    def __init__(self, status: int, body: str):
        self.status = status
        self._body = body.encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class ScriptedUrlopen:
    """按脚本回放 (status, body) 或异常；记录每次请求的完整 URL 与请求头。"""

    def __init__(self, responses):
        self._responses = list(responses)
        self.requests: list[tuple[str, dict]] = []

    def __call__(self, req, timeout=None):
        self.requests.append((req.full_url, dict(req.header_items())))
        if not self._responses:
            raise AssertionError("请求次数超出脚本预期")
        outcome = self._responses.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        status, body = outcome
        return FakeResponse(status, body)

    def queries(self) -> list[dict]:
        return [
            {k: v[0] for k, v in urllib.parse.parse_qs(
                urllib.parse.urlparse(url).query).items()}
            for url, _ in self.requests
        ]

    def paths(self) -> list[str]:
        return [urllib.parse.urlparse(url).path for url, _ in self.requests]


def _install(monkeypatch, responses) -> ScriptedUrlopen:
    scripted = ScriptedUrlopen(responses)
    monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", scripted)
    return scripted


def _page(items: list[dict], *, page: int = 1, has_next: bool = False,
          total=... ) -> str:
    pagination = {"page": page, "size": ABNORMAL_MONITOR_PAGE_SIZE,
                  "has_next": has_next}
    if total is not ...:
        pagination["total"] = total
    else:
        pagination["total"] = len(items)
    return (
        200,
        json.dumps(
            {"code": 0, "message": "success",
             "data": {"item": items, "pagination": pagination}},
            ensure_ascii=False,
        ),
    )


def _ok(payload: dict) -> tuple[int, str]:
    return 200, json.dumps(payload, ensure_ascii=False)


@pytest.fixture(autouse=True)
def _api_key_env(monkeypatch, tmp_path):
    """本文件默认给足 Key，并把 `.env` 定位钉到不存在的文件（避免本机 .env 渗入）。"""
    monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, API_KEY)
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))


def _adapter(sleeps: list[float] | None = None) -> FuyaoAdapter:
    return FuyaoAdapter(sleep=(sleeps if sleeps is not None else []).append)


# ------------------------------------------------------------------ 映射（纯函数）
def test_map_rows_covers_all_fields_and_converts_ms_dates() -> None:
    rows = map_abnormal_monitor_rows(_items())
    assert [set(row) for row in rows] == [set(ABNORMAL_MONITOR_FIELDS)] * len(rows)
    first = rows[0]
    # 1797782400000 = 2026-12-21 00:00 CST；1798992000000 = 2027-01-04 00:00 CST
    assert first == {
        "thscode": "603778.SH",
        "stock_name": "ST国晟",
        "monitor_start_date": "20261221",
        "end_date": "20270104",
        "monitor_type": 1,
        "monitor_label": "严重异动",
        "source": "fuyao",
    }
    # 转债 thscode 原样保留（不剥后缀、不换算 stock_code）
    assert rows[3]["thscode"] == "123270.SZ"
    assert rows[3]["stock_name"] == "盛德转债"


def test_map_rows_keeps_raw_monitor_type_and_label_without_reclassifying() -> None:
    items = [
        {"thscode": "600000.SH", "name": "浦发银行",
         "start_date_ms": 1797782400000, "end_date_ms": 1798992000000,
         "monitor_type": 7, "monitor_label": "重点监控（上游原文）"},
    ]
    row = map_abnormal_monitor_rows(items)[0]
    assert row["monitor_type"] == 7  # 不二次分类、不改写
    assert row["monitor_label"] == "重点监控（上游原文）"


def test_map_rows_preserves_null_name_and_null_thscode_as_null() -> None:
    items = [
        {"thscode": "688121.SH", "name": None,
         "start_date_ms": 1792944000000, "end_date_ms": 1793894400000,
         "monitor_type": 1, "monitor_label": "严重异动"},
        {"thscode": None, "name": None,
         "start_date_ms": 1792944000000, "end_date_ms": None,
         "monitor_type": 1, "monitor_label": "严重异动"},
    ]
    rows = map_abnormal_monitor_rows(items)
    assert rows[0]["stock_name"] is None
    assert rows[1]["thscode"] is None  # 不补造业务键
    assert rows[1]["end_date"] is None  # 上游 null → NULL
    assert rows[1]["monitor_start_date"] == "20261026"


def test_map_rows_rejects_missing_business_key_fields() -> None:
    with pytest.raises(FetchError, match="start_date_ms"):
        map_abnormal_monitor_rows([{"thscode": "600000.SH", "monitor_type": 1}])
    with pytest.raises(FetchError, match="monitor_type"):
        map_abnormal_monitor_rows(
            [{"thscode": "600000.SH", "start_date_ms": 1797782400000}]
        )


# ------------------------------------------------------------------ 抓取与分页
def test_fetch_current_single_page_uses_state_page_size(monkeypatch) -> None:
    scripted = _install(monkeypatch, [_ok(_payload())])
    result = _adapter().fetch_abnormal_monitor_result("current")
    assert result["pages"] == 1
    assert result["total"] == 5
    assert result["state"] == "current"
    assert len(result["rows"]) == 5
    assert scripted.queries() == [
        {"state": "current", "page": "1", "size": str(ABNORMAL_MONITOR_PAGE_SIZE)}
    ]
    assert scripted.paths() == [ABNORMAL_MONITOR_PATH]
    assert scripted.requests[0][1]["X-api-key"] == API_KEY


def test_fetch_pages_until_has_next_false_in_upstream_order(monkeypatch) -> None:
    first = _items()[:3]
    second = _items()[3:]
    sleeps: list[float] = []
    scripted = _install(monkeypatch, [_page(first, page=1, has_next=True, total=5),
                                      _page(second, page=2, has_next=False, total=5)])
    result = _adapter(sleeps).fetch_abnormal_monitor_result("history")
    assert [q["page"] for q in scripted.queries()] == ["1", "2"]
    assert {q["state"] for q in scripted.queries()} == {"history"}
    assert result["pages"] == 2
    assert len(result["rows"]) == 5
    # 按上游顺序保留（不做本地重排）：第一条仍是第 1 页首行
    assert result["rows"][0]["thscode"] == "603778.SH"
    assert result["rows"][3]["thscode"] == "123270.SZ"
    # 分页之间守最短间隔（串行、无并发）
    assert sleeps == [MIN_INTERVAL_S]


def test_fetch_tolerates_null_total_and_still_stops_on_has_next(monkeypatch) -> None:
    items = _items()
    _install(monkeypatch, [_page(items, page=1, has_next=False, total=None)])
    result = _adapter().fetch_abnormal_monitor_result("current")
    assert result["total"] is None  # 上游 total 可 null：不当完整集合，只披露
    assert len(result["rows"]) == len(items)
    assert result["pages"] == 1


def test_fetch_empty_item_list_is_not_an_error(monkeypatch) -> None:
    _install(monkeypatch, [_page([], page=1, has_next=False, total=0)])
    result = _adapter().fetch_abnormal_monitor_result("current")
    assert result["rows"] == []
    assert result["pages"] == 1


def test_fetch_rejects_non_bool_has_next(monkeypatch) -> None:
    body = json.dumps({"code": 0, "message": "success", "data": {
        "item": [], "pagination": {"page": 1, "size": 30, "total": 0, "has_next": None},
    }})
    _install(monkeypatch, [(200, body)])
    with pytest.raises(FetchError, match="has_next"):
        _adapter().fetch_abnormal_monitor_result("history")


def test_fetch_rejects_missing_pagination_and_item_and_data(monkeypatch) -> None:
    no_pagination = json.dumps({"code": 0, "message": "success",
                                "data": {"item": []}})
    _install(monkeypatch, [(200, no_pagination)])
    with pytest.raises(FetchError, match="pagination"):
        _adapter().fetch_abnormal_monitor_result("history")

    no_item = json.dumps({"code": 0, "message": "success",
                          "data": {"pagination": {"has_next": False}}})
    _install(monkeypatch, [(200, no_item)])
    with pytest.raises(FetchError, match="data.item"):
        _adapter().fetch_abnormal_monitor_result("history")

    no_data = json.dumps({"code": 0, "message": "success", "data": None})
    _install(monkeypatch, [(200, no_data)])
    with pytest.raises(FetchError, match="缺 data"):
        _adapter().fetch_abnormal_monitor_result("history")


def test_fetch_errors_out_instead_of_silently_truncating_past_max_pages(monkeypatch) -> None:
    responses = [_page(_items(), page=i, has_next=True)
                 for i in range(1, ABNORMAL_MONITOR_MAX_PAGES + 1)]
    scripted = _install(monkeypatch, responses)
    with pytest.raises(FetchError, match="上限"):
        _adapter().fetch_abnormal_monitor_result("history")
    assert len(scripted.requests) == ABNORMAL_MONITOR_MAX_PAGES


def test_unknown_state_makes_no_request(monkeypatch) -> None:
    scripted = _install(monkeypatch, [])
    with pytest.raises(FetchError, match="state"):
        _adapter().fetch_abnormal_monitor_result("history-v2")
    assert scripted.requests == []


def test_missing_api_key_is_config_error_and_makes_no_request(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv(fuyao_adapter.API_KEY_ENV, raising=False)
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
    scripted = _install(monkeypatch, [])
    with pytest.raises(FuyaoConfigError, match="HITHINK_FINANCE_API_KEY"):
        _adapter().fetch_abnormal_monitor_result("current")
    assert scripted.requests == []


def test_upstream_2003_is_config_error(monkeypatch) -> None:
    body = json.dumps({"code": 2003, "message": "no permission", "data": None})
    scripted = _install(monkeypatch, [(200, body)])
    with pytest.raises(FuyaoConfigError):
        _adapter().fetch_abnormal_monitor_result("current")
    assert len(scripted.requests) == 1


def test_daily_limited_is_fatal_without_retry(monkeypatch) -> None:
    body = json.dumps({"code": 4001, "message": "daily_limited", "data": None})
    scripted = _install(monkeypatch, [(429, body)])
    with pytest.raises(FuyaoDailyLimitError):
        _adapter().fetch_abnormal_monitor_result("history")
    assert len(scripted.requests) == 1


def test_fetch_abnormal_monitor_returns_rows_only(monkeypatch) -> None:
    _install(monkeypatch, [_ok(_payload())])
    rows = _adapter().fetch_abnormal_monitor("current")
    assert len(rows) == 5
    assert rows[0]["monitor_start_date"] == "20261221"


def test_history_fixture_shape_matches_current_contract() -> None:
    """history 与 current 同构（同一 `data.pagination` 块），fixture 自身自洽。"""
    payload = _payload("abnormal_monitor_history.json")
    pagination = payload["data"]["pagination"]
    assert set(pagination) == {"page", "size", "total", "has_next"}
    assert pagination["has_next"] is False
    assert len(payload["data"]["item"]) == pagination["total"]
