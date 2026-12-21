"""fuyao 官方 REST 个股公告列表适配器测试（issue #329，Spec #309 簇 D D1'/§5.3）：全离线、不触网。

fixture 来源：`tests/fixtures/fuyao/notice_list_600519.json` **按 2026-12-20 探针实测字段形状
手写**（`GET /api/news/notice/list`：`data={is_classify,items[],next_ctime,total,types[]}`；
item 8 字段 `seq/guid/title/time/date/type/pc_url/note_type`，**无逐条 `ctime`**；
`time` 与 `next_ctime` 都是科学计数法 epoch 秒字符串），非真实响应录制。
HTTP 层以 monkeypatch 替换 `urllib.request.urlopen`，等待以注入的 sleep 记录器断言
（不读墙钟、不真睡）。本套件不触 PG。
"""

import json
import urllib.error
import urllib.parse
from datetime import datetime, timezone

import pytest

from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import (
    MIN_INTERVAL_S,
    NOTICE_LIST_PATH,
    NOTICE_PAGE_LIMIT,
    FuyaoAdapter,
    map_notice_list_items,
    parse_epoch_seconds,
)
from qstock_core.domain.errors import FetchError
from qstock_core.domain.fields import STOCK_NOTICE_FIELDS
from qstock_core.runtime.fuyao import FuyaoConfigError, FuyaoDailyLimitError
from tests.support.fixtures import fixtures

FIXTURES = fixtures("fuyao")
API_KEY = "test-api-key"
THSCODE = "600519.SH"
# 1.795795606696029E9 → 2026-11-27T16:06:46.696029Z（= 上海 2026-11-28 00:06）
FIRST_TS = 1795795606.696029  # epoch 秒原值浮点（不取整）
FIRST_PUBLISH_TIME = datetime.fromtimestamp(
    1795795606.696029, tz=timezone.utc
)


def _payload() -> dict:
    return json.loads(
        (FIXTURES / "notice_list_600519.json").read_text(encoding="utf-8")
    )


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
    """按脚本回放 (status, body) 或异常；记录每次请求的完整 URL。"""

    def __init__(self, responses):
        self._responses = list(responses)
        self.requests: list[str] = []

    def __call__(self, req, timeout=None):
        self.requests.append(req.full_url)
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
            for url in self.requests
        ]

    def paths(self) -> list[str]:
        return [urllib.parse.urlparse(url).path for url in self.requests]


@pytest.fixture(autouse=True)
def _api_key_env(monkeypatch, tmp_path):
    """本文件默认给足 Key，并把 `.env` 定位钉到不存在的文件（避免本机 .env 渗入）。"""
    monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, API_KEY)
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))


def _install(monkeypatch, responses) -> ScriptedUrlopen:
    scripted = ScriptedUrlopen(responses)
    monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", scripted)
    return scripted


def _adapter(sleeps: list[float] | None = None) -> FuyaoAdapter:
    return FuyaoAdapter(sleep=(sleeps if sleeps is not None else []).append)


def _ok(payload: dict | None = None) -> tuple[int, str]:
    return 200, json.dumps(payload if payload is not None else _payload())


class TestEpochParsing:
    def test_scientific_notation_string_is_epoch_seconds(self):
        assert parse_epoch_seconds("1.795795606696029E9") == pytest.approx(
            1795795606.696029
        )

    def test_plain_number_and_numeric_string_and_none(self):
        assert parse_epoch_seconds(1795795606) == 1795795606.0
        assert parse_epoch_seconds("1795795606") == 1795795606.0
        assert parse_epoch_seconds(None) is None
        assert parse_epoch_seconds("") is None
        assert parse_epoch_seconds("not-a-time") is None
        assert parse_epoch_seconds(True) is None
        # 非正数不是有效 epoch（上游不给 0/负数）
        assert parse_epoch_seconds(0) is None
        assert parse_epoch_seconds("-1.0E9") is None


class TestMapping:
    def test_maps_exactly_all_columns(self):
        rows = map_notice_list_items(_payload()["data"]["items"], THSCODE)
        assert len(rows) == 3
        assert set(rows[0]) == set(STOCK_NOTICE_FIELDS)
        assert len(STOCK_NOTICE_FIELDS) == 10

    def test_first_row_field_values(self):
        row = map_notice_list_items(_payload()["data"]["items"], THSCODE)[0]
        assert row["thscode"] == THSCODE  # 入参（响应 item 无 thscode）
        assert row["seq"] == "60696029"  # 上游原串（不转整数）
        assert isinstance(row["seq"], str)
        assert row["guid"] == "ed4adc6fd6dd884e"
        assert row["title"] == "示例公司：2026年中期利润分配方案公告"
        assert row["notice_date"] == "2026-11-28"  # 上游 date 原值
        assert row["publish_time"] == FIRST_PUBLISH_TIME
        assert row["publish_ts"] == FIRST_TS
        assert row["pc_url"] == (
            "http://news.10jqka.com.cn/field/sn/20261128/60696029.shtml"
        )
        assert row["type"] is None  # 上游 null → None（不伪造空串）
        assert row["note_type"] == "001006001"

    def test_non_null_type_and_order_preserved(self):
        rows = map_notice_list_items(_payload()["data"]["items"], THSCODE)
        assert rows[2]["type"] == "1"
        assert [r["seq"] for r in rows] == ["60696029", "60696041", "60405947"]
        assert [r["publish_ts"] for r in rows] == [
            FIRST_TS, 1795795414.696041, 1793635200.405947
        ]

    def test_missing_upstream_fields_map_to_none(self):
        (row,) = map_notice_list_items([{"seq": "1"}], THSCODE)
        assert row["guid"] is None
        assert row["title"] is None
        assert row["notice_date"] is None
        assert row["publish_time"] is None
        assert row["publish_ts"] is None
        assert row["pc_url"] is None
        assert row["type"] is None
        assert row["note_type"] is None

    def test_missing_seq_rejects_page(self):
        with pytest.raises(FetchError) as excinfo:
            map_notice_list_items(
                [{"seq": "1"}, {"title": "缺序号"}], THSCODE
            )
        assert "seq" in str(excinfo.value)

    def test_blank_or_non_string_thscode_rejected(self):
        for bad in (None, "", "  ", 600519, "600519", "600519.HK"):
            with pytest.raises(FetchError):
                map_notice_list_items([{"seq": "1"}], bad)


class TestFetchNoticeList:
    def test_request_shape_and_parsed_result(self, monkeypatch):
        scripted = _install(monkeypatch, [_ok()])
        result = _adapter().fetch_notice_list(THSCODE)
        assert scripted.paths() == [NOTICE_LIST_PATH]
        assert scripted.queries() == [
            {"thscode": THSCODE, "limit": str(NOTICE_PAGE_LIMIT)}
        ]  # 首页不带 ctime
        assert result["thscode"] == THSCODE
        assert [r["seq"] for r in result["items"]] == [
            "60696029", "60696041", "60405947"
        ]
        assert result["next_ctime"] == "1.783000000000000E9"  # 原串透传
        assert "total" not in result  # total 是参考值：不返回、不许算家数/页数

    def test_ctime_cursor_passed_only_when_given(self, monkeypatch):
        scripted = _install(monkeypatch, [_ok(), _ok()])
        adapter = _adapter()
        adapter.fetch_notice_list(THSCODE, ctime="1.783000000000000E9", limit=5)
        assert scripted.queries() == [{
            "thscode": THSCODE,
            "ctime": "1.783000000000000E9",
            "limit": "5",
        }]

    def test_serial_throttle_between_requests(self, monkeypatch):
        sleeps: list[float] = []
        _install(monkeypatch, [_ok(), _ok()])
        adapter = _adapter(sleeps)
        adapter.fetch_notice_list(THSCODE)
        adapter.fetch_notice_list(THSCODE)
        assert sleeps == [MIN_INTERVAL_S]  # 串行：相邻请求补足最短间隔

    def test_empty_items_is_normal_and_next_ctime_null(self, monkeypatch):
        payload = {"code": 0, "message": "success", "data": {
            "items": [], "next_ctime": None, "total": 0, "is_classify": False,
            "types": []}}
        _install(monkeypatch, [_ok(payload)])
        result = _adapter().fetch_notice_list(THSCODE)
        assert result["items"] == []
        assert result["next_ctime"] is None

    def test_missing_data_or_items_is_fetch_error(self, monkeypatch):
        _install(monkeypatch, [
            _ok({"code": 0, "message": "success", "data": None}),
            _ok({"code": 0, "message": "success", "data": {"next_ctime": None}}),
        ])
        with pytest.raises(FetchError):
            _adapter().fetch_notice_list(THSCODE)
        with pytest.raises(FetchError):
            _adapter().fetch_notice_list(THSCODE)

    def test_invalid_thscode_rejected_before_request(self, monkeypatch):
        scripted = _install(monkeypatch, [])
        for bad in ("", "  ", "600519", "600519.HK", None):
            with pytest.raises(FetchError):
                _adapter().fetch_notice_list(bad)
        assert scripted.requests == []

    def test_limit_out_of_range_rejected_before_request(self, monkeypatch):
        scripted = _install(monkeypatch, [])
        for bad in (0, -1, 101, True, "10"):
            with pytest.raises(FetchError):
                _adapter().fetch_notice_list(THSCODE, limit=bad)
        assert scripted.requests == []

    def test_missing_api_key_is_config_error_without_request(self, monkeypatch):
        monkeypatch.delenv(fuyao_adapter.API_KEY_ENV, raising=False)
        scripted = _install(monkeypatch, [])
        with pytest.raises(FuyaoConfigError):
            _adapter().fetch_notice_list(THSCODE)
        assert scripted.requests == []

    def test_upstream_2003_is_config_error(self, monkeypatch):
        _install(monkeypatch, [(403, json.dumps(
            {"code": 2003, "message": "permission denied", "data": None}
        ))])
        with pytest.raises(FuyaoConfigError):
            _adapter().fetch_notice_list(THSCODE)

    def test_upstream_daily_limited_is_fatal_without_retry(self, monkeypatch):
        body = json.dumps({
            "code": 4001, "data": None,
            "message": "User quota exceeded: daily_limited; 今日额度已达上限，请明日重试",
        })
        scripted = _install(monkeypatch, [(429, body)])
        with pytest.raises(FuyaoDailyLimitError):
            _adapter().fetch_notice_list(THSCODE)
        assert len(scripted.requests) == 1  # 立即致命零重试

    def test_transport_failure_retried_then_raises_fetch_error(self, monkeypatch):
        _install(monkeypatch, [urllib.error.URLError("tls eof")] * 4)
        with pytest.raises(FetchError):
            _adapter().fetch_notice_list(THSCODE)
