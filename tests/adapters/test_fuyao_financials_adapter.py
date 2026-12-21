"""fuyao 三大报表**落库**适配器测试（issue #331，Spec #309 D8）：全离线、不触网、不触库。

fixture 来源：`tests/fixtures/fuyao/financials_*_batch_600519.json` —— 字段名与
**`-batch` 信封形状**（`data.item[]` 是逐代码块 `{thscode, timestamp, item[]}`）按
2026-12-20 一手探针核对后的形状**手写**，数值为合成样例（非真实响应录制，不含凭据）；
探针只确认字段面与信封形状（见 `docs/financial-statements-cli.md` 的「一手核对」段）。
HTTP 层以 monkeypatch 替换 `urllib.request.urlopen`，等待以注入的 sleep 记录器断言
（不读墙钟、不真睡）。
"""

import json
import urllib.error
import urllib.parse

import pytest

from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_financials_adapter import (
    AMOUNT_FIELDS,
    DEFAULT_LIMIT,
    MAX_BATCH_CODES,
    MAX_LIMIT,
    STATEMENT_BATCH_PATHS,
    STATEMENTS,
    FuyaoFinancialsAdapter,
    map_statement_items,
)
from qstock_core.domain.errors import FetchError
from qstock_core.domain.fields import FINANCIAL_STATEMENTS
from qstock_core.runtime.fuyao import (
    API_KEY_ENV,
    MIN_INTERVAL_S,
    FuyaoConfigError,
    FuyaoDailyLimitError,
)
from tests.support.fixtures import fixtures

FIXTURES = fixtures("fuyao")
API_KEY = "test-api-key"
THSCODE = "600519.SH"
CODES = [THSCODE]

FIXTURE_BY_STATEMENT = {
    "income": "financials_income_batch_600519.json",
    "balance": "financials_balance_batch_600519.json",
    "cash_flow": "financials_cash_flow_batch_600519.json",
}
# 三个样例的 request_id（手写 fixture 的固定值，断言透传用）
REQUEST_ID = {
    "income": "4a5b6c7d8e9f0011a2b3c4d5e6f70819",
    "balance": "5b6c7d8e9f0011a2b3c4d5e6f7081920",
    "cash_flow": "6c7d8e9f0011a2b3c4d5e6f708192a31",
}


def _payload(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _records(statement: str = "income") -> list[dict]:
    """fixture 的逐代码块 → 扁平记录（与适配器 `_records_of` 同语义）。"""
    blocks = _payload(FIXTURE_BY_STATEMENT[statement])["data"]["item"]
    return [r for block in blocks for r in block.get("item") or []]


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
    """按脚本回放 (status, body) 或异常；记录每次请求的 URL 与请求头。"""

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

    def paths(self) -> list[str]:
        return [urllib.parse.urlparse(url).path for url, _ in self.requests]

    def queries(self) -> list[dict]:
        return [
            {
                k: v[0]
                for k, v in urllib.parse.parse_qs(
                    urllib.parse.urlparse(url).query
                ).items()
            }
            for url, _ in self.requests
        ]


def _install(monkeypatch, responses) -> ScriptedUrlopen:
    scripted = ScriptedUrlopen(responses)
    monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", scripted)
    return scripted


def _ok(statement: str) -> tuple[int, str]:
    return 200, json.dumps(_payload(FIXTURE_BY_STATEMENT[statement]))


def _error_body(code: int, message: str = "boom") -> tuple[int, str]:
    return 200, json.dumps(
        {"code": code, "message": message, "request_id": "x", "data": None}
    )


@pytest.fixture(autouse=True)
def _api_key_env(monkeypatch, tmp_path):
    """本文件默认给足 Key，并把 `.env` 定位钉到不存在的文件（避免本机 .env 渗入）。"""
    monkeypatch.setenv(API_KEY_ENV, API_KEY)
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))


def _adapter(sleeps: list[float] | None = None) -> FuyaoFinancialsAdapter:
    return FuyaoFinancialsAdapter(sleep=(sleeps if sleeps is not None else []).append)


# ---------------------------------------------------------------- 字段映射


class TestMapping:
    def test_row_keys_are_exactly_the_declared_field_tuple(self):
        for statement in STATEMENTS:
            rows = map_statement_items(_records(statement), statement, "quarterly")["rows"]
            assert rows, statement
            assert set(rows[0]) == set(FINANCIAL_STATEMENTS[statement][1]), statement

    def test_income_row_values_and_units(self):
        (row, *_) = map_statement_items(_records("income"), "income", "quarterly")["rows"]
        # 金额列：上游原币元 → 万元（ADR 0006）
        assert row["operating_income"] == pytest.approx(14090000.0)
        assert row["net_profit"] == pytest.approx(7730000.0)
        assert row["operating_costs"] == pytest.approx(1171000.0)
        # 每股收益是元/股、不是金额 → 不套万元
        assert row["basic_eps"] == pytest.approx(61.56)
        assert "basic_eps" not in AMOUNT_FIELDS["income"]
        # 元信息原值保留
        assert row["thscode"] == THSCODE
        assert row["report_period"] == "20250930"  # period_end_ms → 东八区 yyyymmdd
        assert row["report_type"] == "quarterly"
        assert row["fiscal_year"] == 2025
        assert row["fiscal_period"] == "Q3"
        assert row["period_end_ms"] == 1759161600000
        assert row["report_date_ms"] == 1761840000000
        assert row["currency"] == "CNY"
        assert row["source"] == "fuyao"

    def test_null_values_stay_none(self):
        (a, b) = map_statement_items(_records("income"), "income", "quarterly")["rows"]
        assert a["interest_expenses"] is None  # 上游 null → None（不补零）
        assert b["interest_expenses"] is None
        (cash_q2,) = map_statement_items(
            _records("cash_flow"), "cash_flow", "quarterly"
        )["rows"][1:]
        assert cash_q2["invest_cash_flow_net"] is None
        assert cash_q2["act_cash_flow_net"] == pytest.approx(4970000.0)

    def test_negative_amount_is_scaled_not_abs(self):
        (row, *_) = map_statement_items(
            _records("cash_flow"), "cash_flow", "quarterly"
        )["rows"]
        assert row["invest_cash_flow_net"] == pytest.approx(-1100000.0)
        assert row["financing_cash_flow_net"] == pytest.approx(-5200000.0)

    def test_report_type_comes_from_the_request_not_the_row(self):
        """`report_type` 落库取入参（本次请求的 `period`），不采信行内 `period` 字段。"""
        (row, *_) = map_statement_items(_records("income"), "income", "annual")["rows"]
        assert row["report_type"] == "annual"  # 行内 period 是 "quarterly"
        assert row["fiscal_period"] == "Q3"  # 其余元信息仍照上游原值

    def test_missing_business_key_parts_are_skipped_not_faked(self):
        items = [
            {"thscode": "600519.SH", "period_end_ms": 1759161600000},  # 合法
            {"period_end_ms": 1759161600000},  # 缺 thscode
            {"thscode": "600519.SH"},  # 缺 period_end_ms
            "not-an-object",
        ]
        mapped = map_statement_items(items, "income", "quarterly")
        assert len(mapped["rows"]) == 1
        assert mapped["skipped"] == 3
        assert mapped["reasons"] == {
            "missing_thscode": 1,
            "missing_period_end_ms": 1,
            "not_object": 1,
        }

    def test_unknown_statement_is_rejected(self):
        with pytest.raises(FetchError):
            map_statement_items([], "balance_sheet", "quarterly")

    def test_every_declared_amount_field_is_actually_scaled(self):
        """金额列集合 = 字段元组去掉元信息与 basic_eps；逐个断言换算成立。"""
        for statement in STATEMENTS:
            fields = FINANCIAL_STATEMENTS[statement][1]
            expected = tuple(
                f
                for f in fields
                if f not in set(AMOUNT_FIELDS_META) and f != "basic_eps"
            )
            assert AMOUNT_FIELDS[statement] == expected
            item = {"thscode": THSCODE, "period_end_ms": 1759161600000}
            item.update({field: 10000.0 for field in expected})
            (row,) = map_statement_items([item], statement, "quarterly")["rows"]
            for field in expected:
                assert row[field] == pytest.approx(1.0), field


# 元信息列（不参与金额换算），测试内固定一份以免断言依赖实现细节
AMOUNT_FIELDS_META = (
    "thscode",
    "report_period",
    "report_type",
    "fiscal_year",
    "fiscal_period",
    "period_end_ms",
    "report_date_ms",
    "currency",
    "source",
)


# ---------------------------------------------------------------- 请求形状


class TestRequestShape:
    def test_batch_endpoint_with_thscodes_period_limit_and_no_range_params(
        self, monkeypatch
    ):
        scripted = _install(monkeypatch, [_ok("income")])
        result = _adapter().fetch_batch("income", "quarterly", CODES)

        assert scripted.paths() == [STATEMENT_BATCH_PATHS["income"]]
        assert scripted.paths()[0].endswith("/api/a-share/financials/income-statements-batch")
        assert scripted.queries() == [
            {"thscodes": THSCODE, "period": "quarterly", "limit": str(DEFAULT_LIMIT)}
        ]
        # 不接 start/end 区间模式（取值格式未验证），也不混用单只 thscode 形态
        query = scripted.queries()[0]
        assert "start" not in query and "end" not in query and "thscode" not in query
        assert result["request_id"] == REQUEST_ID["income"]

    def test_multi_code_thscodes_are_comma_joined(self, monkeypatch):
        scripted = _install(monkeypatch, [_ok("balance")])
        _adapter().fetch_batch(
            "balance", "annual", ["600519.SH", "000001.SZ"], limit=2
        )
        assert scripted.queries() == [
            {"thscodes": "600519.SH,000001.SZ", "period": "annual", "limit": "2"}
        ]

    def test_requests_carry_api_key_header_and_serial_throttle(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [_ok("income"), _ok("income")])
        adapter = _adapter(sleeps)
        adapter.fetch_batch("income", "quarterly", CODES)
        adapter.fetch_batch("income", "annual", CODES)
        assert len(scripted.requests) == 2
        for _url, headers in scripted.requests:
            assert headers.get("X-api-key") == API_KEY
        assert sleeps == [MIN_INTERVAL_S]

    def test_non_batch_blocks_are_flattened_in_upstream_order(self, monkeypatch):
        _install(monkeypatch, [_ok("balance")])
        result = _adapter().fetch_batch(
            "balance", "quarterly", ["600519.SH", "000001.SZ"]
        )
        # 三块：600519 一行、000001 一行、301639 空块（正常语义不是错误）
        assert [row["thscode"] for row in result["rows"]] == ["600519.SH", "000001.SZ"]
        assert result["rows"][1]["total_current_assets"] is None
        assert result["skipped"] == 0

    def test_empty_blocks_list_is_empty_rows_not_error(self, monkeypatch):
        body = json.dumps(
            {"code": 0, "message": "success", "request_id": "r", "data": {"item": []}}
        )
        _install(monkeypatch, [(200, body)])
        result = _adapter().fetch_batch("income", "quarterly", CODES)
        assert result["rows"] == []
        assert result["skipped"] == 0
        assert result["request_id"] == "r"


# ---------------------------------------------------------------- 参数守卫（发请求之前拒绝）


class TestArgumentGuards:
    def test_unknown_statement_rejected_without_request(self, monkeypatch):
        scripted = _install(monkeypatch, [])
        with pytest.raises(FetchError):
            _adapter().fetch_batch("indicators", "quarterly", CODES)
        assert scripted.requests == []

    def test_unknown_report_type_rejected_without_request(self, monkeypatch):
        scripted = _install(monkeypatch, [])
        with pytest.raises(FetchError):
            _adapter().fetch_batch("income", "yearly", CODES)
        assert scripted.requests == []

    def test_empty_and_blank_codes_rejected(self, monkeypatch):
        scripted = _install(monkeypatch, [])
        for codes in ([], [""], ["  "]):
            with pytest.raises(FetchError):
                _adapter().fetch_batch("income", "quarterly", codes)
        assert scripted.requests == []

    def test_duplicate_codes_rejected(self, monkeypatch):
        scripted = _install(monkeypatch, [])
        with pytest.raises(FetchError):
            _adapter().fetch_batch("income", "quarterly", ["600519.SH", "600519.SH"])
        assert scripted.requests == []

    def test_more_than_max_batch_codes_rejected(self, monkeypatch):
        scripted = _install(monkeypatch, [])
        codes = [f"60000{i}.SH" for i in range(MAX_BATCH_CODES + 1)]
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_batch("income", "quarterly", codes)
        assert "分批" in str(excinfo.value)
        assert scripted.requests == []

    def test_max_batch_codes_is_accepted(self, monkeypatch):
        scripted = _install(monkeypatch, [_ok("income")])
        codes = [f"60000{i}.SH" for i in range(MAX_BATCH_CODES)]
        _adapter().fetch_batch("income", "quarterly", codes)
        assert len(scripted.queries()[0]["thscodes"].split(",")) == MAX_BATCH_CODES

    @pytest.mark.parametrize("limit", [0, -1, MAX_LIMIT + 1, True, "4"])
    def test_limit_out_of_range_rejected(self, monkeypatch, limit):
        scripted = _install(monkeypatch, [])
        with pytest.raises(FetchError):
            _adapter().fetch_batch("income", "quarterly", CODES, limit=limit)
        assert scripted.requests == []

    def test_limit_bounds_are_accepted(self, monkeypatch):
        scripted = _install(monkeypatch, [_ok("income"), _ok("income")])
        adapter = _adapter()
        adapter.fetch_batch("income", "quarterly", CODES, limit=1)
        adapter.fetch_batch("income", "quarterly", CODES, limit=MAX_LIMIT)
        assert [q["limit"] for q in scripted.queries()] == ["1", str(MAX_LIMIT)]


# ---------------------------------------------------------------- 信封与失败分派


class TestEnvelopeAndErrors:
    def test_missing_api_key_is_config_error_and_sends_nothing(self, monkeypatch):
        monkeypatch.delenv(API_KEY_ENV, raising=False)
        scripted = _install(monkeypatch, [])
        with pytest.raises(FuyaoConfigError):
            _adapter().fetch_batch("income", "quarterly", CODES)
        assert scripted.requests == []

    def test_2003_is_config_error(self, monkeypatch):
        _install(monkeypatch, [_error_body(2003, "invalid api key")])
        with pytest.raises(FuyaoConfigError):
            _adapter().fetch_batch("income", "quarterly", CODES)

    def test_daily_limited_raises_daily_limit_error_without_retry(self, monkeypatch):
        scripted = _install(monkeypatch, [_error_body(4001, "daily_limited")])
        with pytest.raises(FuyaoDailyLimitError) as excinfo:
            _adapter().fetch_batch("income", "quarterly", CODES)
        assert excinfo.value.no_retry is True
        assert len(scripted.requests) == 1  # 不重试

    def test_client_error_is_not_retried(self, monkeypatch):
        scripted = _install(monkeypatch, [_error_body(1002, "bad period")])
        with pytest.raises(FetchError):
            _adapter().fetch_batch("income", "quarterly", CODES)
        assert len(scripted.requests) == 1

    def test_server_error_is_retried_within_network_budget(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [_error_body(5001), _ok("income")])
        result = _adapter(sleeps).fetch_batch("income", "quarterly", CODES)
        assert len(scripted.requests) == 2
        assert sleeps == [1.0]  # 网络预算首个退避
        assert result["rows"]

    def test_network_error_exhausts_budget(self, monkeypatch):
        sleeps: list[float] = []
        _install(monkeypatch, [urllib.error.URLError("no route")] * 4)
        with pytest.raises(FetchError):
            _adapter(sleeps).fetch_batch("income", "quarterly", CODES)
        assert sleeps == [1.0, 2.0, 4.0]

    def test_missing_data_raises_and_does_not_pretend_empty(self, monkeypatch):
        body = json.dumps({"code": 0, "message": "success", "request_id": "r", "data": None})
        _install(monkeypatch, [(200, body)])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_batch("income", "quarterly", CODES)
        assert "data" in str(excinfo.value)

    def test_missing_data_item_raises_and_does_not_pretend_empty(self, monkeypatch):
        body = json.dumps(
            {"code": 0, "message": "success", "request_id": "r", "data": {"item": None}}
        )
        _install(monkeypatch, [(200, body)])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_batch("income", "quarterly", CODES)
        assert "data.item" in str(excinfo.value)

    def test_inner_item_not_a_list_raises(self, monkeypatch):
        body = json.dumps(
            {
                "code": 0,
                "message": "success",
                "request_id": "r",
                "data": {"item": [{"thscode": "600519.SH", "item": {"bad": 1}}]},
            }
        )
        _install(monkeypatch, [(200, body)])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_batch("income", "quarterly", CODES)
        assert "不是列表" in str(excinfo.value)


def test_batch_paths_are_derived_from_core_statement_paths():
    """落库面与 #312 透传面共用同一批端点路径（core 是唯一来源），只多 `-batch` 后缀。"""
    from qstock_core.runtime.fundamentals import FUYAO_STATEMENT_PATHS

    assert STATEMENT_BATCH_PATHS == {
        key: f"{path}-batch" for key, path in FUYAO_STATEMENT_PATHS.items()
    }
    assert tuple(STATEMENT_BATCH_PATHS) == tuple(STATEMENTS)


class TestWindowMode:
    """区间模式（issue #342）：start/end 毫秒戳、互斥与跨度校验。"""

    def test_window_bounds_ms_match_probe_values(self):
        from qstock_cli.adapters.fuyao_financials_adapter import window_bounds_ms

        assert window_bounds_ms("20250101", "20251231") == (
            1735660800000, 1767196799000,
        )

    def test_window_mode_sends_start_end_without_limit(self, monkeypatch):
        scripted = _install(monkeypatch, [_ok("income")])
        start_ms, end_ms = 1735660800000, 1767196799000
        _adapter().fetch_batch(
            "income", "quarterly", CODES, start_ms=start_ms, end_ms=end_ms
        )
        query = scripted.queries()[0]
        assert query["start"] == str(start_ms)
        assert query["end"] == str(end_ms)
        assert "limit" not in query
        assert query["period"] == "quarterly"
        assert query["thscodes"] == THSCODE

    def test_limit_and_window_are_mutually_exclusive(self, monkeypatch):
        scripted = _install(monkeypatch, [])
        with pytest.raises(FetchError, match="互斥"):
            _adapter().fetch_batch(
                "income", "quarterly", CODES, limit=4, start_ms=1, end_ms=2
            )
        assert scripted.requests == []

    def test_window_requires_both_bounds(self, monkeypatch):
        scripted = _install(monkeypatch, [])
        with pytest.raises(FetchError, match="成对"):
            _adapter().fetch_batch("income", "quarterly", CODES, start_ms=1)
        assert scripted.requests == []

    def test_window_span_over_ten_natural_years_rejected(self, monkeypatch):
        from qstock_cli.adapters.fuyao_financials_adapter import window_bounds_ms

        scripted = _install(monkeypatch, [])
        start_ms, end_ms = window_bounds_ms("20150101", "20251231")  # 11 自然年
        with pytest.raises(FetchError, match="自然年"):
            _adapter().fetch_batch(
                "income", "quarterly", CODES, start_ms=start_ms, end_ms=end_ms
            )
        assert scripted.requests == []

    def test_window_end_before_start_rejected(self, monkeypatch):
        scripted = _install(monkeypatch, [])
        with pytest.raises(FetchError, match="早于"):
            _adapter().fetch_batch(
                "income", "quarterly", CODES,
                start_ms=1767196799000, end_ms=1735660800000,
            )
        assert scripted.requests == []

    def test_window_non_millisecond_values_rejected(self, monkeypatch):
        scripted = _install(monkeypatch, [])
        with pytest.raises(FetchError, match="毫秒戳"):
            _adapter().fetch_batch(
                "income", "quarterly", CODES,
                start_ms="20250101", end_ms=1767196799000,
            )
        assert scripted.requests == []
