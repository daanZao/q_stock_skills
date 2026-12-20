"""fuyao 财务透传承载测试（issue #312，Spec #300 D3）：全离线、不触网、不触库。

fixture 来源：`tests/fixtures/fuyao/financials_*.json` —— **按官方文档字段形状
手写**（`docs/api/a-share/financials-indicators.md`、`docs/api/a-share/financials.md`
的字段清单，见 `docs/research/2026-12-20-fuyao-field-parity-302.md` §2），不是真实
响应录制、不含任何凭据；`abilities[]` 块内的容器键名（`ability`/`index`）与三报表
记录容器键名（`item`）按 fuyao 同族端点惯例手写，**待官方核对**（V5 的静态对照只
确认了 24 个 `index_id` 与三报表业务字段清单）。HTTP 层以 monkeypatch 替换
`urllib.request.urlopen`，等待以注入的 sleep 记录器断言（不读墙钟、不真睡）。
"""

import json
import urllib.error
import urllib.parse

import pytest

from qstock_core.domain.errors import FetchError
from qstock_core.runtime import fundamentals as fundamentals_module
from qstock_core.runtime.fundamentals import (
    FUYAO_INDICATOR_IDS,
    THS_INDICATORS_SECTION,
    THS_STATEMENT_SECTIONS,
    FuyaoFundamentalsAdapter,
    get_fundamentals,
)
from qstock_core.runtime.fuyao import (
    API_KEY_ENV,
    NETWORK_BACKOFF_S,
    RATE_LIMIT_BACKOFF_S,
    FuyaoConfigError,
)
from tests.support.fakes import FUNDAMENTALS_PAYLOAD, FakeFundamentalsAdapter
from tests.support.fixtures import fixtures

FIXTURES = fixtures("fuyao")
BAIDU_FIXTURES = fixtures("baidu_valuation")
API_KEY = "test-api-key"
CODE = "600519"
THSCODE = "600519.SH"

# 请求顺序（适配器定死）：income → balance → cash_flow → indicators → （估值走 akshare）
STATEMENT_FIXTURE = {
    "income": "financials_income_600519.json",
    "balance": "financials_balance_600519.json",
    "cash_flow": "financials_cash_flow_600519.json",
}


def _payload(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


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
                for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()
            }
            for url, _ in self.requests
        ]


def _install(monkeypatch, responses) -> ScriptedUrlopen:
    scripted = ScriptedUrlopen(responses)
    monkeypatch.setattr("urllib.request.urlopen", scripted)
    return scripted


def _ok(name: str) -> tuple[int, str]:
    return 200, json.dumps(_payload(name))


def _happy_responses() -> list[tuple[int, str]]:
    """三报表 + 指标四份成功响应（顺序与适配器请求顺序一致）。"""
    return [
        _ok(STATEMENT_FIXTURE["income"]),
        _ok(STATEMENT_FIXTURE["balance"]),
        _ok(STATEMENT_FIXTURE["cash_flow"]),
        _ok("financials_indicators_600519.json"),
    ]


class FakeAk:
    """只提供估值日序列接口的 fake akshare（百度股市通）。"""

    def __init__(self, *, fail_indicators=()):
        self._valuation = json.loads(
            (BAIDU_FIXTURES / "600519.json").read_text(encoding="utf-8")
        )
        self._fail_indicators = set(fail_indicators)
        self.valuation_calls: list[str] = []

    def stock_zh_valuation_baidu(self, symbol, indicator, period):
        import pandas as pd

        self.valuation_calls.append(indicator)
        if indicator in self._fail_indicators:
            raise RuntimeError(f"baidu {indicator} boom")
        return pd.DataFrame(
            [
                {"date": r["date"], "value": r["value"]}
                for r in self._valuation[indicator]
            ]
        )


@pytest.fixture(autouse=True)
def _api_key_env(monkeypatch):
    """本文件默认给足 Key；缺 Key 用例自行 delenv 并钉死 env 文件定位。"""
    monkeypatch.setenv(API_KEY_ENV, API_KEY)
    monkeypatch.delenv("QSTOCK_ENV_FILE", raising=False)
    # 估值段的 akshare 接缝默认给 fake（不读真实 akshare、不触网）
    monkeypatch.setattr(fundamentals_module, "import_akshare", lambda: FakeAk())


def _adapter(sleeps: list[float] | None = None) -> FuyaoFundamentalsAdapter:
    return FuyaoFundamentalsAdapter(sleep=(sleeps if sleeps is not None else []).append)


# ---------------------------------------------------------------- 端点与参数


class TestRequestShape:
    def test_four_requests_in_fixed_order_with_contract_params(self, monkeypatch):
        scripted = _install(monkeypatch, _happy_responses())
        _adapter().fetch_fundamentals(CODE)

        assert scripted.paths() == [
            "/api/a-share/financials/income-statements",
            "/api/a-share/financials/balance-sheets",
            "/api/a-share/financials/cash-flow-statements",
            "/api/a-share/financials/indicators",
        ]
        # 三报表：单只 + period=quarterly + limit=4（官方 limit 1..20、默认 4）
        for query in scripted.queries()[:3]:
            assert query == {
                "thscode": THSCODE,
                "period": "quarterly",
                "limit": "4",
            }
        # 指标：单只单报告期，report 由同期报表最新一条的 fiscal_year/fiscal_period 推出
        assert scripted.queries()[3] == {"thscode": THSCODE, "report": "2025-3"}

    def test_requests_carry_api_key_header_and_serial_throttle(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, _happy_responses())
        _adapter(sleeps).fetch_fundamentals(CODE)

        assert len(scripted.requests) == 4
        for _url, headers in scripted.requests:
            assert headers.get("X-api-key") == API_KEY
        # 串行节流：相邻请求之间补足 0.5 秒最短间隔（ADR 0024 未验证缺省）
        assert sleeps == [0.5, 0.5, 0.5]

    def test_no_batch_endpoint_used_and_no_start_end_range(self, monkeypatch):
        scripted = _install(monkeypatch, _happy_responses())
        _adapter().fetch_fundamentals(CODE)
        for url, _ in scripted.requests:
            assert "-batch" not in url
            assert "start=" not in url and "end=" not in url


# ---------------------------------------------------------------- 新 section 名共存


class TestSections:
    def test_returns_four_new_ths_sections_plus_valuation(self, monkeypatch):
        _install(monkeypatch, _happy_responses())
        payload = _adapter().fetch_fundamentals(CODE)

        assert set(payload) == {
            THS_INDICATORS_SECTION,
            THS_STATEMENT_SECTIONS["income"],
            THS_STATEMENT_SECTIONS["balance"],
            THS_STATEMENT_SECTIONS["cash_flow"],
            "valuation",
        }
        # 新 section 名与旧 akshare/baostock section 名不重名（共存、不原地改形状）
        assert not ({"financial_abstract", "profit", "growth"} & set(payload))
        assert THS_INDICATORS_SECTION == "ths_financial_indicators"
        assert THS_STATEMENT_SECTIONS == {
            "income": "ths_income_statement",
            "balance": "ths_balance_sheet",
            "cash_flow": "ths_cash_flow_statement",
        }
        assert "errors" not in payload

    def test_statement_sections_pass_upstream_data_through(self, monkeypatch):
        _install(monkeypatch, _happy_responses())
        payload = _adapter().fetch_fundamentals(CODE)

        income = payload[THS_STATEMENT_SECTIONS["income"]]
        upstream = _payload(STATEMENT_FIXTURE["income"])["data"]
        assert income == upstream  # 原样透传（键名/字段名/结构不动）

    def test_dict_cmds_sections_are_dicts_so_cli_lists_them(self, monkeypatch):
        """CLI `fundamentals` 以 isinstance(dict|list) 认 section：四个新 section 都是容器。"""
        _install(monkeypatch, _happy_responses())
        payload = _adapter().fetch_fundamentals(CODE)
        for key in (THS_INDICATORS_SECTION, *THS_STATEMENT_SECTIONS.values()):
            assert isinstance(payload[key], (dict, list))


class TestIndicatorFiltering:
    def test_unmapped_index_ids_are_not_in_sections(self, monkeypatch):
        _install(monkeypatch, _happy_responses())
        payload = _adapter().fetch_fundamentals(CODE)
        section = payload[THS_INDICATORS_SECTION]

        kept = {
            item["index_id"]
            for block in section["abilities"]
            for item in block["index"]
        }
        assert kept == set(FUYAO_INDICATOR_IDS)  # 恰好 24 个 V5 映射 id
        assert len(FUYAO_INDICATOR_IDS) == 24
        # 未映射的两个（pe_ttm 属估值面、另一个是假想新增指标）不进 sections、不伪造
        assert "pe_ttm" not in kept
        assert "not_in_v5_map_sample_ratio" not in kept

    def test_unmapped_index_ids_are_counted_and_disclosed(self, monkeypatch):
        _install(monkeypatch, _happy_responses())
        payload = _adapter().fetch_fundamentals(CODE)
        section = payload[THS_INDICATORS_SECTION]

        assert section["unmapped_index_ids"] == [
            "not_in_v5_map_sample_ratio",
            "pe_ttm",
        ]

    def test_empty_block_after_filtering_stays_but_hides_unmapped(self, monkeypatch):
        _install(monkeypatch, _happy_responses())
        payload = _adapter().fetch_fundamentals(CODE)
        abilities = payload[THS_INDICATORS_SECTION]["abilities"]
        # 上游 6 个能力块，过滤后仍是 6 块（valuation 块的两项都未映射 → 空列表）
        assert len(abilities) == 6
        assert abilities[-1] == {"ability": "valuation", "index": []}

    def test_indicator_block_order_and_container_keys_preserved(self, monkeypatch):
        _install(monkeypatch, _happy_responses())
        payload = _adapter().fetch_fundamentals(CODE)
        section = payload[THS_INDICATORS_SECTION]
        assert [b["ability"] for b in section["abilities"]] == [
            "growth",
            "profitability",
            "solvency",
            "operation",
            "cash-flow",
            "valuation",
        ]
        assert section["thscode"] == THSCODE
        assert section["report"] == "2025-3"


# ---------------------------------------------------------------- 单位与保真


class TestUnitFidelity:
    def test_percent_values_keep_raw_numeric_strings(self, monkeypatch):
        """`financials/indicators` 的 value 是原始数值字符串、百分比按百分数值（不 ×100）。"""
        _install(monkeypatch, _happy_responses())
        payload = _adapter().fetch_fundamentals(CODE)
        items = {
            item["index_id"]: item["value"]
            for block in payload[THS_INDICATORS_SECTION]["abilities"]
            for item in block["index"]
        }
        assert items["sale_gross_margin"] == "91.68000000"  # 字符串原样，不是 91.68
        assert items["sale_net_interest_ratio"] == "52.08000000"
        assert items["operating_cash_net_yoy_growth_ratio"] == "-4.20000000"
        assert items["total_assets_growth_ratio"] == "12.34000000"
        assert items["total_assets_net_ratio"] is None  # 缺失标准化为 null，不补零

    def test_statement_amounts_stay_in_yuan_without_wan_conversion(self, monkeypatch):
        """报表金额原币元、**不套** ADR 0006 万元换算（透传面保真）。"""
        _install(monkeypatch, _happy_responses())
        payload = _adapter().fetch_fundamentals(CODE)
        first = payload[THS_STATEMENT_SECTIONS["income"]]["item"][0]
        assert first["operating_income"] == 140900000000.0
        assert first["currency"] == "CNY"
        assert first["basic_eps"] == 61.56  # 元/股
        assert first["interest_expenses"] is None  # 未披露 → null，不补零

    def test_millisecond_timestamps_stay_integers_not_yyyymmdd(self, monkeypatch):
        _install(monkeypatch, _happy_responses())
        payload = _adapter().fetch_fundamentals(CODE)
        record = payload[THS_STATEMENT_SECTIONS["balance"]]["item"][0]
        assert record["report_date_ms"] == 1761840000000
        assert record["period_end_ms"] == 1759161600000
        assert isinstance(record["report_date_ms"], int)
        assert record["fiscal_year"] == 2025
        assert record["fiscal_period"] == "Q3"


# ---------------------------------------------------------------- 分段容错与空 payload


class TestSectionTolerance:
    def test_one_statement_failure_keeps_the_others(self, monkeypatch):
        bad = (500, json.dumps({"code": 5001, "message": "internal",
                                "request_id": "x", "data": None}))
        sleeps: list[float] = []
        _install(monkeypatch, [
            _ok(STATEMENT_FIXTURE["income"]),
            *[bad] * (1 + len(NETWORK_BACKOFF_S)),  # balance 网络预算耗尽
            _ok(STATEMENT_FIXTURE["cash_flow"]),
            _ok("financials_indicators_600519.json"),
        ])
        payload = _adapter(sleeps).fetch_fundamentals(CODE)

        assert THS_STATEMENT_SECTIONS["balance"] not in payload
        assert THS_STATEMENT_SECTIONS["income"] in payload
        assert THS_STATEMENT_SECTIONS["cash_flow"] in payload
        assert payload[THS_INDICATORS_SECTION]["report"] == "2025-3"
        assert any(
            e.startswith(THS_STATEMENT_SECTIONS["balance"]) for e in payload["errors"]
        )

    def test_indicators_skipped_when_no_report_can_be_derived(self, monkeypatch):
        empty = {"code": 0, "message": "success", "request_id": "x",
                 "data": {"thscode": THSCODE, "item": []}}
        scripted = _install(monkeypatch, [
            (200, json.dumps(empty)),
            _ok(STATEMENT_FIXTURE["balance"]),
            _ok(STATEMENT_FIXTURE["cash_flow"]),
        ])
        payload = _adapter().fetch_fundamentals(CODE)

        assert THS_INDICATORS_SECTION not in payload  # 不猜报告期、不伪造
        assert len(scripted.requests) == 3  # 没发指标请求
        assert THS_STATEMENT_SECTIONS["income"] not in payload
        assert payload[THS_STATEMENT_SECTIONS["balance"]]  # 其余报表仍在
        assert any(
            e.startswith(THS_INDICATORS_SECTION) for e in payload["errors"]
        )

    def test_all_sections_empty_raises_fetch_error_for_fallback(self, monkeypatch):
        empty = (200, json.dumps({"code": 0, "message": "success", "request_id": "x",
                                  "data": {"thscode": THSCODE, "item": []}}))
        _install(monkeypatch, [empty, empty, empty])
        monkeypatch.setattr(
            fundamentals_module, "import_akshare",
            lambda: FakeAk(
                fail_indicators=("总市值", "市盈率(TTM)", "市盈率(静)", "市净率", "市现率")
            ),
        )
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_fundamentals(CODE)
        assert "fuyao 基本面无数据" in str(excinfo.value)

    def test_unsupported_code_is_rejected_before_any_request(self, monkeypatch):
        scripted = _install(monkeypatch, [])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_fundamentals("900901")
        assert excinfo.value.kind == "unsupported"
    # 注：900xxx（沪 B）不在 6/0/3/9→SH/SZ/BJ 的 A 股映射内 → 前置拒绝、零请求


# ---------------------------------------------------------------- 错误分派


class TestErrorDispatch:
    def test_daily_limited_is_fatal_without_retry_or_backoff(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (429, json.dumps(_payload_limited("daily_limited"))),
        ])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_fundamentals(CODE)
        assert len(scripted.requests) == 1  # 立即停本步，不烧剩余预算
        assert sleeps == []
        assert "daily_limited" in str(excinfo.value)

    def test_rate_limited_backs_off_then_succeeds(self, monkeypatch):
        sleeps: list[float] = []
        limited = (429, json.dumps(_payload_limited("rate_limited")))
        scripted = _install(monkeypatch, [limited, *_happy_responses()])
        payload = _adapter(sleeps).fetch_fundamentals(CODE)

        assert len(scripted.requests) == 5
        assert sleeps[0] == RATE_LIMIT_BACKOFF_S[0]  # 有界退避第一档
        assert THS_STATEMENT_SECTIONS["income"] in payload

    def test_caller_fixable_1xxx_is_not_retried(self, monkeypatch):
        sleeps: list[float] = []
        bad = (400, json.dumps({"code": 1004, "message": "bad params",
                                "request_id": "x", "data": None}))
        scripted = _install(monkeypatch, [bad, bad, bad])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_fundamentals(CODE)
        # 三类报表各打一次即记 error：1xxx 不重试、不退避（只有串行 0.5s 间隔）
        assert len(scripted.requests) == 3
        assert sleeps == [0.5, 0.5]
        assert "1004" in str(excinfo.value)

    def test_missing_api_key_is_config_error_without_request(self, monkeypatch, tmp_path):
        monkeypatch.delenv(API_KEY_ENV, raising=False)
        monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
        _install(monkeypatch, [])  # 空脚本：任何请求都会 AssertionError
        with pytest.raises(FuyaoConfigError) as excinfo:
            _adapter().fetch_fundamentals(CODE)
        assert API_KEY_ENV in str(excinfo.value)
        assert "配置错误" in str(excinfo.value)

    def test_upstream_2003_is_config_error(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (403, json.dumps({"code": 2003, "message": "permission denied",
                              "request_id": "x", "data": None})),
        ])
        with pytest.raises(FuyaoConfigError) as excinfo:
            _adapter(sleeps).fetch_fundamentals(CODE)
        assert len(scripted.requests) == 1  # 2003 致命不重试
        assert sleeps == []
        assert "2003" in str(excinfo.value)


def _payload_limited(message: str) -> dict:
    return {"code": 4001, "message": message, "request_id": "x", "data": None}


# ---------------------------------------------------------------- 链级契约（get_fundamentals）


class TestChainContract:
    def test_fuyao_is_first_in_default_chain_and_old_carriers_kept(self):
        from qstock_core.runtime.fundamentals import (
            AkshareFundamentalsAdapter,
            BaostockFundamentalsAdapter,
            default_fundamentals_adapters,
        )

        adapters = default_fundamentals_adapters()
        assert [a.name for a in adapters] == ["fuyao", "akshare", "baostock"]
        assert isinstance(adapters[0], FuyaoFundamentalsAdapter)
        # 旧承载保留作显式 fallback（代码不删）
        assert isinstance(adapters[1], AkshareFundamentalsAdapter)
        assert isinstance(adapters[2], BaostockFundamentalsAdapter)

    def test_fuyao_failure_falls_back_to_old_carrier_sections_unchanged(self, monkeypatch):
        monkeypatch.setattr("qstock_core.runtime.fallback.sleep", lambda _s: None)
        bad = (400, json.dumps({"code": 1003, "message": "out of range",
                                "request_id": "x", "data": None}))
        scripted = _install(monkeypatch, [bad] * 9)  # 3 轮 × 三报表，均不退避
        ak = FakeFundamentalsAdapter("akshare")
        result = get_fundamentals(
            CODE, adapters=[_adapter(), ak]
        )

        assert result["status"] == "ok"
        assert result["source"] == "akshare"
        assert result["data"] == FUNDAMENTALS_PAYLOAD  # 旧 sections 形状未被破坏
        assert [a["source"] for a in result["attempted_sources"]] == ["fuyao"]
        assert len(scripted.requests) == 9
        assert ak.calls == [CODE]

    def test_config_error_does_not_fall_back_to_next_carrier(self, monkeypatch, tmp_path):
        monkeypatch.delenv(API_KEY_ENV, raising=False)
        monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
        _install(monkeypatch, [])
        ak = FakeFundamentalsAdapter("akshare")
        result = get_fundamentals(CODE, adapters=[_adapter(), ak])

        assert result["status"] == "error"
        assert result["error_kind"] == "config_error"
        assert API_KEY_ENV in result["error"]
        assert "data" not in result  # 不静默回退成「无数据」也不伪造
        assert ak.calls == []  # 没有落到下一个承载
        assert "attempted_sources" not in result

    def test_upstream_2003_does_not_fall_back_to_next_carrier(self, monkeypatch):
        scripted = _install(monkeypatch, [
            (403, json.dumps({"code": 2003, "message": "permission denied",
                              "request_id": "x", "data": None})),
        ])
        ak = FakeFundamentalsAdapter("akshare")
        result = get_fundamentals(CODE, adapters=[_adapter(), ak])

        assert result["status"] == "error"
        assert result["error_kind"] == "config_error"
        assert "2003" in result["error"]
        assert ak.calls == []
        assert len(scripted.requests) == 1

    def test_daily_limited_stops_this_step_only_and_falls_back(self, monkeypatch):
        monkeypatch.setattr("qstock_core.runtime.fallback.sleep", lambda _s: None)
        scripted = _install(monkeypatch, [
            (429, json.dumps(_payload_limited("daily_limited"))),
        ])
        ak = FakeFundamentalsAdapter("akshare")
        result = get_fundamentals(CODE, adapters=[_adapter(), ak])

        # 本轮立即停（不烧限流预算），但按 with_retry_fallback 语义落下一承载
        assert result["source"] == "akshare"
        assert [a["source"] for a in result["attempted_sources"]] == ["fuyao"]
        assert result["attempted_sources"][0]["attempts"] == 1
        assert len(scripted.requests) == 1

    def test_valuation_disclosure_in_ok_and_error_responses(self, monkeypatch, tmp_path):
        _install(monkeypatch, _happy_responses())
        ok = get_fundamentals(CODE, adapters=[_adapter()])
        assert ok["status"] == "ok"
        assert ok["source"] == "fuyao"
        assert "估值历史序列非同花顺承载" in ok["section_notes"]["valuation"]
        assert "valuation" in ok["data"]  # 百度日序列仍在场
        assert "base_info" in ok["planned_absent"]  # 弃用披露不变

        monkeypatch.delenv(API_KEY_ENV, raising=False)
        monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
        err = get_fundamentals(CODE, adapters=[_adapter()])
        assert err["status"] == "error"
        assert "估值历史序列非同花顺承载" in err["section_notes"]["valuation"]

    def test_all_sources_failed_keeps_existing_error_shape(self, monkeypatch):
        monkeypatch.setattr("qstock_core.runtime.fallback.sleep", lambda _s: None)
        bad = (400, json.dumps({"code": 1003, "message": "out of range",
                                "request_id": "x", "data": None}))
        _install(monkeypatch, [bad] * 3)
        result = get_fundamentals(
            CODE,
            adapters=[_adapter(), FakeFundamentalsAdapter("akshare", fail_times=99)],
        )
        assert result["status"] == "error"
        assert result["error"]
        assert "data" not in result
        assert [a["source"] for a in result["attempted_sources"]] == ["fuyao", "akshare"]
        assert result["attempted_sources"][0]["attempts"] == 3
        assert "base_info" in result["planned_absent"]
        assert "估值历史序列非同花顺承载" in result["section_notes"]["valuation"]


# ---------------------------------------------------------------- 纯函数


class TestReportParam:
    @pytest.mark.parametrize(
        ("fiscal_year", "fiscal_period", "expected"),
        [
            (2025, "Q1", "2025-1"),
            (2025, "Q2", "2025-2"),
            (2025, "Q3", "2025-3"),
            (2025, "Q4", "2025-4"),
            (2025, "FY", "2025-4"),  # 年报口径 = Q4（官方 period=annual 仅 Q4）
        ],
    )
    def test_quarter_mapping(self, fiscal_year, fiscal_period, expected):
        from qstock_core.runtime.fundamentals import _report_param

        assert _report_param(
            {"fiscal_year": fiscal_year, "fiscal_period": fiscal_period}
        ) == expected

    @pytest.mark.parametrize(
        "record",
        [
            {},
            {"fiscal_year": 2025},
            {"fiscal_period": "Q3"},
            {"fiscal_year": None, "fiscal_period": "Q3"},
            {"fiscal_year": 2025, "fiscal_period": "H1"},
        ],
    )
    def test_unusable_records_return_none(self, record):
        from qstock_core.runtime.fundamentals import _report_param

        assert _report_param(record) is None
