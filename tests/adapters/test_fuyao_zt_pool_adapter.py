"""fuyao 官方 REST 股票池适配器测试（issue #269/#271，ADR 0024）：全离线、不触网。

fixture 来源：`tests/fixtures/fuyao/*.json`。zt `limit_up_pool.json` **手写自官方
文档响应示例**（`docs/api/a-share/limit-up-data.md` 响应示例与 `docs/api/README.md`
错误处理段的 HTTP 429 + `code=4001` 信封），非真实响应录制——真实响应核对留 #272。
dt `limit_down_pool.json` / zb `limit_break_pool.json` **按 2026-12-19 实测响应
形状手写**（zb 的 `first_seal_time`/`last_seal_time` 官方文档未列，实测有）。
HTTP 层以 monkeypatch 替换 `urllib.request.urlopen`，等待以注入的 sleep 记录器
断言（不读墙钟、不真睡）。本套件不触 PG。
"""

import io
import json
import urllib.error
import urllib.parse

import pytest

from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import (
    MAX_PAGES,
    MIN_INTERVAL_S,
    NETWORK_BACKOFF_S,
    PAGE_SIZE,
    POOL_PATHS,
    RATE_LIMIT_BACKOFF_S,
    FuyaoAdapter,
    date_ms,
    map_limit_up_pool_rows,
    map_pool_rows,
    normalize_limit_time,
)
from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.domain.fields import ZT_POOL_FIELDS
from tests.support.fixtures import fixtures

FIXTURES = fixtures("fuyao")
TODAY = "20261201"
TODAY_MS = 1796054400000  # 20261201 上海零点 = date_ms("20261201")（固定常量，不读时钟）
API_KEY = "test-api-key"


def _payload(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _pool_payload(
    *, pages: int = 1, total: int | None = None, page: int = 1,
    name: str = "limit_up_pool.json",
) -> dict:
    """三池信封，按用例改写 pagination 元数据（默认取 zt fixture）。"""
    payload = _payload(name)
    items = payload["data"]["item"]
    payload["data"]["pagination"] = {
        "total": len(items) if total is None else total,
        "pages": pages,
        "size": 50,
        "page": page,
    }
    return payload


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


def _http_error(status: int, body: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://fuyao.aicubes.cn/", status, "error", {}, io.BytesIO(body.encode("utf-8"))
    )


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

    # 便于断言：逐请求解析出的 query 参数
    def queries(self) -> list[dict]:
        return [
            {k: v[0] for k, v in urllib.parse.parse_qs(
                urllib.parse.urlparse(url).query).items()}
            for url, _ in self.requests
        ]


def _install(monkeypatch, responses) -> ScriptedUrlopen:
    scripted = ScriptedUrlopen(responses)
    monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", scripted)
    return scripted


@pytest.fixture(autouse=True)
def _api_key_env(monkeypatch):
    """本文件默认给足 Key；缺 Key 用例自行 delenv 并钉死 env 文件定位。"""
    monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, API_KEY)
    monkeypatch.delenv("QSTOCK_ENV_FILE", raising=False)


def _adapter(sleeps: list[float] | None = None) -> FuyaoAdapter:
    return FuyaoAdapter(sleep=(sleeps if sleeps is not None else []).append)


class TestMapping:
    def test_maps_exactly_all_22_columns(self):
        rows = map_limit_up_pool_rows(_payload("limit_up_pool.json")["data"]["item"])
        assert len(rows) == 2
        assert set(rows[0]) == set(ZT_POOL_FIELDS)  # 全部 22 列（#270 新 6 列已落库）
        assert len(ZT_POOL_FIELDS) == 22

    def test_first_row_field_values(self):
        row = map_limit_up_pool_rows(
            _payload("limit_up_pool.json")["data"]["item"]
        )[0]
        assert row["pool_type"] == "zt"
        assert row["stock_code"] == "603986"  # ticker（6 位纯代码，非 thscode）
        assert row["stock_name"] == "兆易创新"
        assert row["latest_price"] == pytest.approx(118.23)
        assert row["change_percent"] == pytest.approx(10.0008)  # 百分数原值直传
        assert row["limit_up_time"] == "093400"  # HH:MM → HHMMSS
        assert row["consecutive_boards"] == 2
        assert row["sealed_amount"] == pytest.approx(12345.678912)  # 元 ÷ 10000 → 万元
        assert row["reason_type"] == "存储芯片"
        # #270 新列：zt 有源四列 + 无源两列
        assert row["is_st"] is False  # JSON false 保留，不当缺失
        assert row["is_new"] is False
        assert row["max_sealed_amount"] == pytest.approx(23456.789012)  # 元 ÷ 10000
        assert row["continue_day_text"] == "2连板"
        assert row["turnover_rate"] is None  # zt 接口无换手率字段
        assert row["last_limit_time"] is None  # zt 只有单一 limit_up_time

    def test_second_row_first_board_and_null_reason(self):
        row = map_limit_up_pool_rows(
            _payload("limit_up_pool.json")["data"]["item"]
        )[1]
        assert row["stock_code"] == "000555"
        assert row["consecutive_boards"] == 1
        assert row["limit_up_time"] == "145700"
        assert row["reason_type"] is None  # 上游 null → None
        assert row["sealed_amount"] == pytest.approx(6800.0)
        assert row["is_st"] is False
        assert row["is_new"] is True
        assert row["max_sealed_amount"] == pytest.approx(6800.0)
        assert row["continue_day_text"] == "首板"
        assert row["turnover_rate"] is None
        assert row["last_limit_time"] is None

    def test_upstream_absent_columns_are_null_not_zero(self):
        row = map_limit_up_pool_rows(
            _payload("limit_up_pool.json")["data"]["item"]
        )[0]
        for column in (
            "zt_price",
            "volume",
            "amount",
            "limit_up_type",
            "industry",
            "dt_price",
            "zb_info",
        ):
            assert row[column] is None, column

    def test_new_source_columns_are_landed(self):
        """#270：is_st/is_new/max_sealed_amount/continue_day_text 已落库；thscode 仍不落。"""
        row = map_limit_up_pool_rows(
            _payload("limit_up_pool.json")["data"]["item"]
        )[0]
        for landed in ("is_st", "is_new", "max_sealed_amount",
                       "continue_day_text", "turnover_rate", "last_limit_time"):
            assert landed in row
        assert "thscode" not in row
        assert all(key in ZT_POOL_FIELDS for key in row)

    def test_is_st_is_new_bool_semantics_and_empty_text(self):
        """bool 保留 False/True；缺失/None → None；continue_day_text 空串 → None。"""
        (row,) = map_limit_up_pool_rows([{
            "ticker": "600000",
            "is_st": True,
            "is_new": False,
            "continue_day_text": "",
        }])
        assert row["is_st"] is True
        assert row["is_new"] is False
        assert row["continue_day_text"] is None
        (missing,) = map_limit_up_pool_rows([{"ticker": "600001"}])
        assert missing["is_st"] is None
        assert missing["is_new"] is None
        assert missing["max_sealed_amount"] is None
        assert missing["continue_day_text"] is None
        assert missing["turnover_rate"] is None
        assert missing["last_limit_time"] is None

    @pytest.mark.parametrize(
        ("raw", "want"),
        [
            ("09:34", "093400"),
            ("9:34", "093400"),
            ("14:57", "145700"),
            ("00:00", "000000"),
            ("09:34:05", "093405"),
            ("24:00", None),
            ("09:60", None),
            ("", None),
            (None, None),
            ("abc", None),
            (934, None),
        ],
    )
    def test_normalize_limit_time(self, raw, want):
        assert normalize_limit_time(raw) == want

    def test_date_ms_is_shanghai_midnight_ms(self):
        assert date_ms(TODAY) == TODAY_MS

    def test_missing_upstream_fields_map_to_none(self):
        (row,) = map_limit_up_pool_rows([{"ticker": "600000"}])
        assert row["latest_price"] is None
        assert row["change_percent"] is None
        assert row["consecutive_boards"] is None
        assert row["sealed_amount"] is None
        assert row["reason_type"] is None
        assert row["limit_up_time"] is None

    def test_missing_ticker_rejects_whole_day_instead_of_faking_key(self):
        """业务键不可伪造：缺 ticker 不得 zfill 成 000000，整日拒绝。"""
        with pytest.raises(FetchError):
            map_limit_up_pool_rows([{"ticker": "600000"}, {"name": "缺代码"}])
        with pytest.raises(FetchError):
            map_limit_up_pool_rows([{"ticker": "   "}])


class TestDtAndZbMapping:
    """dt（跌停池）/ zb（炸板池）映射：fixture 按 2026-12-19 实测响应形状。"""

    def test_dt_maps_first_limit_time_and_nulls_unsourced_columns(self):
        items = _payload("limit_down_pool.json")["data"]["item"]
        rows = map_pool_rows(items, "dt")
        assert len(rows) == 2
        assert set(rows[0]) == set(ZT_POOL_FIELDS)
        first = rows[0]
        assert first["pool_type"] == "dt"
        assert first["stock_code"] == "603009"
        assert first["stock_name"] == "北特科技"
        assert first["latest_price"] == pytest.approx(71.87)
        assert first["change_percent"] == pytest.approx(-10.005)
        assert first["limit_up_time"] == "134100"  # first_limit_time HH:MM → HHMMSS
        # #270 新列：dt 有源两列 + 四列无源（zt 专属字段 NULL）
        assert first["turnover_rate"] == pytest.approx(8.8301)  # 百分数原值直传
        assert first["last_limit_time"] == "143300"  # 14:33 → HHMMSS
        for column in (
            "consecutive_boards", "sealed_amount", "reason_type", "zb_info",
            "amount", "zt_price", "limit_up_type", "volume", "industry",
            "dt_price", "is_st", "is_new", "max_sealed_amount",
            "continue_day_text",
        ):
            assert first[column] is None, column
        second = rows[1]
        assert second["stock_code"] == "000826"
        assert second["stock_name"] == "*ST启环"  # 官方池含 ST，不伪造过滤
        assert second["limit_up_time"] == "092500"
        assert second["turnover_rate"] == pytest.approx(0.1895)
        assert second["last_limit_time"] == "092500"
        assert second["is_st"] is None  # dt 无 is_st 源，不按名称猜（不伪造）
        assert second["is_new"] is None
        assert second["max_sealed_amount"] is None
        assert second["continue_day_text"] is None

    def test_zb_maps_open_times_to_zb_info_and_turnover_to_amount_wan(self):
        items = _payload("limit_break_pool.json")["data"]["item"]
        rows = map_pool_rows(items, "zb")
        assert len(rows) == 2
        assert set(rows[0]) == set(ZT_POOL_FIELDS)
        first = rows[0]
        assert first["pool_type"] == "zb"
        assert first["stock_code"] == "002242"
        assert first["stock_name"] == "九阳股份"
        assert first["latest_price"] == pytest.approx(33.36)
        assert first["change_percent"] == pytest.approx(1.8626)
        assert first["limit_up_time"] == "102500"  # first_seal_time（实测字段）
        assert first["zb_info"] == "2"  # open_times → 文本（与旧源 open_num 同构）
        assert first["amount"] == pytest.approx(442137.54)  # turnover 元 ÷ 10000
        # #270 新列：zb 有源两列 + 四列无源
        assert first["turnover_rate"] == pytest.approx(16.9388)  # 百分数原值直传
        assert first["last_limit_time"] == "112900"  # last_seal_time 11:29 → HHMMSS
        for column in (
            "consecutive_boards", "sealed_amount", "reason_type",
            "zt_price", "limit_up_type", "volume", "industry", "dt_price",
            "is_st", "is_new", "max_sealed_amount", "continue_day_text",
        ):
            assert first[column] is None, column
        second = rows[1]
        assert second["stock_code"] == "002256"
        assert second["zb_info"] == "1"
        assert second["amount"] == pytest.approx(31793.793)
        assert second["limit_up_time"] == "093700"
        assert second["turnover_rate"] == pytest.approx(6.4557)
        assert second["last_limit_time"] == "093900"  # last_seal_time 09:39
        assert second["is_st"] is None
        assert second["continue_day_text"] is None

    def test_zb_missing_first_seal_time_maps_to_none(self):
        """first_seal_time 缺失 → limit_up_time None（不伪造）；open_times 缺失同理。"""
        (row,) = map_pool_rows([{"ticker": "002242", "open_times": None}], "zb")
        assert row["limit_up_time"] is None
        assert row["zb_info"] is None
        assert row["amount"] is None

    def test_new_source_columns_are_landed_for_dt_zb(self):
        """#270：dt/zb 的 turnover_rate 与 last_limit_time 落库；上游原名不直接落库。"""
        for pool, name in (("dt", "limit_down_pool.json"),
                           ("zb", "limit_break_pool.json")):
            (row,) = map_pool_rows(_payload(name)["data"]["item"][:1], pool)
            assert set(row) == set(ZT_POOL_FIELDS)
            assert row["turnover_rate"] is not None
            assert row["last_limit_time"] is not None
            for not_landed in ("turnover_ratio_pct", "thscode",
                               "last_seal_time"):
                assert not_landed not in row, (pool, not_landed)

    def test_missing_dt_zb_new_source_fields_map_to_none(self):
        """dt/zb 上游缺 turnover_ratio_pct / 末次时间 → None（不伪造）。"""
        for pool in ("dt", "zb"):
            (row,) = map_pool_rows([{"ticker": "600000"}], pool)
            assert row["turnover_rate"] is None
            assert row["last_limit_time"] is None
            assert row["is_st"] is None
            assert row["is_new"] is None
            assert row["max_sealed_amount"] is None
            assert row["continue_day_text"] is None

    def test_unknown_pool_type_rejected(self):
        with pytest.raises(ValueError):
            map_pool_rows([{"ticker": "600000"}], "bogus")


class TestPoolPathsAndValidation:
    """三池端点 path、排序参数、ticker 缺失整日拒绝（dt/zb 同样生效）。"""

    @pytest.mark.parametrize(
        ("pool", "method", "fixture"),
        [
            ("zt", "fetch_zt_pool", "limit_up_pool.json"),
            ("dt", "fetch_dt_pool", "limit_down_pool.json"),
            ("zb", "fetch_zb_pool", "limit_break_pool.json"),
        ],
    )
    def test_each_pool_hits_its_own_path_and_shares_last_price_sort(
        self, monkeypatch, pool, method, fixture
    ):
        scripted = _install(monkeypatch, [
            (200, json.dumps(_pool_payload(pages=1, name=fixture))),
        ])
        rows = getattr(_adapter(), method)(TODAY)
        assert len(rows) == 2
        assert {r["pool_type"] for r in rows} == {pool}
        url, headers = scripted.requests[0]
        assert url.startswith(fuyao_adapter.BASE_URL + POOL_PATHS[pool])
        assert headers.get("X-api-key") == API_KEY
        query = scripted.queries()[0]
        assert query["sort_field"] == "last_price"  # 三池白名单都含 last_price
        assert query["sort_dir"] == "desc"
        assert query["date_ms"] == str(TODAY_MS)

    def test_fetch_pool_dispatches_by_pool_type(self, monkeypatch):
        scripted = _install(monkeypatch, [
            (200, json.dumps(_pool_payload(pages=1, name="limit_break_pool.json"))),
        ])
        rows = _adapter().fetch_pool(TODAY, "zb")
        assert scripted.requests[0][0].startswith(
            fuyao_adapter.BASE_URL + POOL_PATHS["zb"])
        assert {r["pool_type"] for r in rows} == {"zb"}

    def test_fetch_pool_unknown_pool_type_rejected_before_request(self, monkeypatch):
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("未知池类型不得发任何请求"),
        )
        with pytest.raises(FetchError):
            _adapter().fetch_pool(TODAY, "bogus")

    @pytest.mark.parametrize(
        ("pool", "method"),
        [("dt", "fetch_dt_pool"), ("zb", "fetch_zb_pool")],
    )
    def test_missing_ticker_rejects_whole_day_for_dt_and_zb(
        self, monkeypatch, pool, method
    ):
        payload = _pool_payload(pages=1)
        payload["data"]["item"] = [
            {"ticker": "600000"},
            {"name": "缺代码"},
        ]
        _install(monkeypatch, [(200, json.dumps(payload))])
        with pytest.raises(FetchError) as excinfo:
            getattr(_adapter(), method)(TODAY)
        assert "缺 ticker" in str(excinfo.value)


class TestPagination:
    def test_walks_all_pages_with_serial_interval(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (200, json.dumps(_pool_payload(pages=3, page=1))),
            (200, json.dumps(_pool_payload(pages=3, page=2))),
            (200, json.dumps(_pool_payload(pages=3, page=3))),
        ])
        rows = _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 3
        assert [q["page"] for q in scripted.queries()] == ["1", "2", "3"]
        assert all(q["size"] == str(PAGE_SIZE) for q in scripted.queries())
        assert all(q["date_ms"] == str(TODAY_MS) for q in scripted.queries())
        assert sleeps == [MIN_INTERVAL_S, MIN_INTERVAL_S]  # 分页之间串行最短间隔
        assert len(rows) == 6  # 3 页 × 2 行
        assert {r["pool_type"] for r in rows} == {"zt"}

    def test_single_page_makes_one_request_without_waiting(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (200, json.dumps(_pool_payload(pages=1))),
        ])
        rows = _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert len(rows) == 2

    def test_request_headers_carry_api_key(self, monkeypatch):
        scripted = _install(monkeypatch, [
            (200, json.dumps(_pool_payload(pages=1))),
        ])
        _adapter().fetch_zt_pool(TODAY)
        url, headers = scripted.requests[0]
        assert headers.get("X-api-key") == API_KEY
        assert url.startswith(fuyao_adapter.BASE_URL + fuyao_adapter.LIMIT_UP_POOL_PATH)

    def test_pages_over_limit_raises_instead_of_truncating(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (200, json.dumps(_pool_payload(pages=MAX_PAGES + 1))),
        ])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert "上限" in str(excinfo.value)
        assert len(scripted.requests) == 1  # 立即报错，不静默截断也不继续翻页
        assert sleeps == []

    def test_missing_pagination_pages_raises(self, monkeypatch):
        payload = _pool_payload(pages=1)
        payload["data"].pop("pagination")
        _install(monkeypatch, [(200, json.dumps(payload))])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_zt_pool(TODAY)
        assert "pagination.pages" in str(excinfo.value)

    def test_empty_pool_returns_empty_list_not_error(self, monkeypatch):
        payload = _pool_payload(pages=1)
        payload["data"]["item"] = []
        payload["data"]["pagination"]["total"] = 0
        _install(monkeypatch, [(200, json.dumps(payload))])
        assert _adapter().fetch_zt_pool(TODAY) == []


class TestRateLimit:
    def test_rate_limited_backs_off_then_succeeds(self, monkeypatch):
        sleeps: list[float] = []
        limited = (429, json.dumps(_payload("rate_limited.json")))
        scripted = _install(monkeypatch, [
            limited,
            limited,
            (200, json.dumps(_pool_payload(pages=1))),
        ])
        rows = _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 3
        assert sleeps == [1.0, 2.0]  # 有界退避序列前两项，退避后不再叠加 0.5s 间隔
        assert len(rows) == 2

    def test_rate_limited_exhausts_all_three_retries_then_fails(self, monkeypatch):
        sleeps: list[float] = []
        limited = (429, json.dumps(_payload("rate_limited.json")))
        scripted = _install(monkeypatch, [limited, limited, limited, limited])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1 + len(RATE_LIMIT_BACKOFF_S) == 4
        assert sleeps == list(RATE_LIMIT_BACKOFF_S) == [1.0, 2.0, 4.0]
        assert "用尽" in str(excinfo.value)

    def test_daily_limited_is_fatal_without_any_retry(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (429, json.dumps(_payload("daily_limited.json"))),
        ])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1  # 立即停本轮，不烧剩余重试
        assert sleeps == []
        assert "daily_limited" in str(excinfo.value)
        assert fetch_failure_kind(excinfo.value) == "other"  # 非连接级

    def test_prefixed_daily_limited_is_fatal_without_any_retry(self, monkeypatch):
        """官方 SDK/CLI 的真实形态（`User quota exceeded: daily_limited; …`，#327 缺陷）。

        精确等值判据下这条会掉进「4001 未知 message」白烧 3 次退避；修复后与裸词
        形态同样**立即停本轮**：只发 1 次请求、零等待、报错带 `daily_limited`。
        """
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (429, json.dumps(_payload("daily_limited_prefixed.json"))),
        ])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert "daily_limited" in str(excinfo.value)
        assert fetch_failure_kind(excinfo.value) == "other"  # 非连接级

    @pytest.mark.parametrize("payload", [
        {"code": 4001, "message": None, "request_id": "x", "data": None},
        {"code": 4001, "request_id": "x", "data": None},
        {"code": 4001, "message": "", "request_id": "x", "data": None},
        {"code": 4001, "message": "something_else", "request_id": "x", "data": None},
    ])
    def test_missing_or_unknown_4001_message_retries_then_fails(self, monkeypatch, payload):
        """官方「遇到其他限流提示时…稍后重试」：缺失/未知 message 与 rate_limited 同一份预算。"""
        sleeps: list[float] = []
        limited = (429, json.dumps(payload))
        scripted = _install(monkeypatch, [limited] * (1 + len(RATE_LIMIT_BACKOFF_S)))
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1 + len(RATE_LIMIT_BACKOFF_S) == 4
        assert sleeps == list(RATE_LIMIT_BACKOFF_S)
        assert "4001" in str(excinfo.value) and "用尽" in str(excinfo.value)


class TestNonRetryableErrors:
    def test_2003_key_invalid_is_config_error_without_retry(self, monkeypatch):
        sleeps: list[float] = []
        body = {"code": 2003, "message": "permission denied", "request_id": "x",
                "data": None}
        scripted = _install(monkeypatch, [(403, json.dumps(body))])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert "配置错误" in str(excinfo.value)
        assert "2003" in str(excinfo.value)

    @pytest.mark.parametrize("code", [1002, 1003, 2001, 2002])
    def test_caller_fixable_codes_are_not_retried(self, monkeypatch, code):
        sleeps: list[float] = []
        body = {"code": code, "message": "bad param", "request_id": "x", "data": None}
        scripted = _install(monkeypatch, [(400, json.dumps(body))])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert str(code) in str(excinfo.value)

    def test_5xxx_retries_bounded_then_fails(self, monkeypatch):
        """官方：`5xxx` 可在有界次数内退避重试（2026-12-19 按官方错误处理逻辑改）。"""
        sleeps: list[float] = []
        body = {"code": 5001, "message": "internal", "request_id": "x", "data": None}
        failed = (500, json.dumps(body))
        scripted = _install(monkeypatch, [failed] * (1 + len(NETWORK_BACKOFF_S)))
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1 + len(NETWORK_BACKOFF_S) == 4
        assert sleeps == list(NETWORK_BACKOFF_S) == [1.0, 2.0, 4.0]
        assert "5001" in str(excinfo.value) and "用尽" in str(excinfo.value)

    def test_5xxx_then_success_recovers(self, monkeypatch):
        sleeps: list[float] = []
        body = {"code": 5002, "message": "bad gateway", "request_id": "x", "data": None}
        scripted = _install(monkeypatch, [
            (502, json.dumps(body)),
            (200, json.dumps(_pool_payload(pages=1))),
        ])
        rows = _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 2
        assert sleeps == [NETWORK_BACKOFF_S[0]]
        assert len(rows) == len(_payload("limit_up_pool.json")["data"]["item"])

    def test_business_error_with_http_200_is_failure(self, monkeypatch):
        body = {"code": 1003, "message": "size out of range", "request_id": "x",
                "data": None}
        bags = _install(monkeypatch, [(200, json.dumps(body))])
        with pytest.raises(FetchError):
            _adapter().fetch_zt_pool(TODAY)
        assert len(bags.requests) == 1

    def test_code_zero_with_non_200_status_is_failure(self, monkeypatch):
        _install(monkeypatch, [(201, json.dumps(_pool_payload(pages=1)))])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_zt_pool(TODAY)
        assert "非成功" in str(excinfo.value)

    def test_non_json_body_retries_as_network_error_then_fails(self, monkeypatch):
        """HTTP 200 而响应体非 JSON：2026-12-19 决策算网络错误，有界重试后报错。"""
        sleeps: list[float] = []
        html = (200, "<html>oops</html>")
        scripted = _install(monkeypatch, [html] * (1 + len(NETWORK_BACKOFF_S)))
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1 + len(NETWORK_BACKOFF_S)
        assert sleeps == list(NETWORK_BACKOFF_S)
        assert "JSON" in str(excinfo.value)

    def test_http_error_without_envelope_retries_as_network_error_then_fails(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(
            monkeypatch, [_http_error(502, "bad gateway")] * (1 + len(NETWORK_BACKOFF_S))
        )
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1 + len(NETWORK_BACKOFF_S)
        assert sleeps == list(NETWORK_BACKOFF_S)
        assert "502" in str(excinfo.value)

    def test_transport_error_retries_bounded_then_stays_connection_level(self, monkeypatch):
        """传输层失败：有界退避重试耗尽后仍按连接级故障分类（核心中止线语义不变）。"""
        sleeps: list[float] = []
        scripted = _install(
            monkeypatch, [urllib.error.URLError("no route")] * (1 + len(NETWORK_BACKOFF_S))
        )
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1 + len(NETWORK_BACKOFF_S)
        assert sleeps == list(NETWORK_BACKOFF_S)
        # 连接级故障 → 核心 section 中止线（上游不可达）语义，不被改写为业务错
        assert fetch_failure_kind(excinfo.value) == "connection"

    def test_network_budget_and_rate_limit_budget_are_independent(self, monkeypatch):
        """两份预算各 3 次：限流重试用尽后再用网络重试，之后成功 → 共 5 次请求。"""
        sleeps: list[float] = []
        limited = (429, json.dumps(_payload("rate_limited.json")))
        ok = (200, json.dumps(_pool_payload(pages=1)))
        scripted = _install(monkeypatch, [
            limited, limited, limited, urllib.error.URLError("no route"), ok,
        ])
        rows = _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 5
        assert sleeps == [*RATE_LIMIT_BACKOFF_S, NETWORK_BACKOFF_S[0]]
        assert len(rows) == len(_payload("limit_up_pool.json")["data"]["item"])

    def test_network_and_5xxx_share_one_budget(self, monkeypatch):
        """网络错误与 5xxx 共用一份 3 次预算（不是各 3 次）。"""
        sleeps: list[float] = []
        body = {"code": 5003, "message": "upstream", "request_id": "x", "data": None}
        scripted = _install(monkeypatch, [
            urllib.error.URLError("no route"),
            (500, json.dumps(body)),
            urllib.error.URLError("reset"),
            urllib.error.URLError("reset again"),
        ])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_zt_pool(TODAY)
        assert len(scripted.requests) == 1 + len(NETWORK_BACKOFF_S) == 4
        assert sleeps == list(NETWORK_BACKOFF_S)
        assert "用尽" in str(excinfo.value)


class TestConfig:
    def test_missing_api_key_raises_before_any_request(self, monkeypatch, tmp_path):
        monkeypatch.delenv(fuyao_adapter.API_KEY_ENV, raising=False)
        # 钉死 env 文件定位到不存在的文件：避免本机仓库根 .env（若存在）渗入用例
        monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("缺 Key 时不得发任何请求"),
        )
        with pytest.raises(FetchError) as excinfo:
            FuyaoAdapter(sleep=lambda _s: None).fetch_zt_pool(TODAY)
        assert fuyao_adapter.API_KEY_ENV in str(excinfo.value)
        assert "配置错误" in str(excinfo.value)

    def test_invalid_trade_date_raises_before_any_request(self, monkeypatch):
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("非法交易日不得发任何请求"),
        )
        with pytest.raises(FetchError) as excinfo:
            FuyaoAdapter(sleep=lambda _s: None).fetch_zt_pool("2026-12-01")
        assert "交易日非法" in str(excinfo.value)

    def test_other_sections_are_unsupported(self):
        # indices 自 #314 起是显式灾备面（`--fallback fuyao`，默认不进任何链），
        # 但指数**单 code 补漏**（fetch_index_spot）仍由主源链承载 → 保持 unsupported；
        # fetch_indices 的实现与错误契约见 tests/adapters/test_fuyao_index_adapter.py
        # lhb 自 #313（D4/ADR 0027）起已承载：`fetch_lhb` 走 dragon-tiger-list，
        # 覆盖见 tests/adapters/test_fuyao_lhb_adapter.py；此处只留仍 unsupported 的面。
        adapter = FuyaoAdapter()
        for call in (
            lambda: adapter.fetch_strong_stocks(TODAY),
            lambda: adapter.fetch_index_spot("000001"),
            lambda: adapter.fetch_boards(TODAY),
        ):
            with pytest.raises(FetchError) as excinfo:
                call()
            assert excinfo.value.kind == "unsupported"


class TestProbe:
    def test_probe_single_minimal_request_is_reachable(self, monkeypatch):
        scripted = _install(monkeypatch, [
            (200, json.dumps(_pool_payload(pages=1))),
        ])
        result = fuyao_adapter.probe()
        assert result["reachable"] is True
        assert result["banned"] is False
        assert len(scripted.requests) == 1
        query = scripted.queries()[0]
        assert query["page"] == "1"
        assert query["size"] == "1"
        assert "date_ms" not in query  # 不读本地时钟，由服务端回退当前自然日
        assert scripted.requests[0][1].get("X-api-key") == API_KEY

    def test_probe_missing_key_is_unreachable_without_request(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.delenv(fuyao_adapter.API_KEY_ENV, raising=False)
        monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("缺 Key 时探针不得发任何请求"),
        )
        result = fuyao_adapter.probe()
        assert result["reachable"] is False
        assert result["banned"] is False
        assert fuyao_adapter.API_KEY_ENV in result["detail"]

    def test_probe_rate_limited_is_unreachable(self, monkeypatch):
        _install(monkeypatch, [(429, json.dumps(_payload("rate_limited.json")))])
        result = fuyao_adapter.probe()
        assert result["reachable"] is False
        assert result["banned"] is False
        assert "4001" in result["detail"]

    def test_probe_transport_error_is_unreachable(self, monkeypatch):
        _install(monkeypatch, [urllib.error.URLError("no route")])
        result = fuyao_adapter.probe()
        assert result["reachable"] is False
        assert result["banned"] is False
