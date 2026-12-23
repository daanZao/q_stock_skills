"""fuyao 集合竞价个股机会 `auction-stock-opportunities` 适配器测试（issue #341）。

全离线、不触网：HTTP 层以 monkeypatch 替换 `urllib.request.urlopen`，等待以注入的
sleep 记录器断言（不读墙钟、不真睡）。本套件不触 PG。

样本取自 **2026-12-21 单轮只读探针**（`date=2026-12-21&page=1&size=20`，HTTP 200 /
`code=0`；当日 `total=840`、`mode=real_time`、`trade_date=2026-12-21`）：`bid_price ×
bid_volume == bid_amount` 20/20 精确 → `bid_volume` 是股、`bid_amount` 是元（÷10000 落
万元）；`bid_change_ratio` 是比率（-0.00303 = −0.303%）；`grade` 是字符串；
`explain` 是数字串（阈值形态，不是解读文本）；`related_block` 全 null。
"""

import json
import urllib.parse

import pytest

from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_opportunity_adapter import (
    AUCTION_OPPORTUNITY_MAX_PAGES,
    AUCTION_OPPORTUNITY_PAGE_SIZE,
    AUCTION_OPPORTUNITY_PATH,
    FuyaoOpportunityAdapter,
    map_auction_opportunity_rows,
)
from qstock_core.domain.errors import FetchError
from qstock_core.domain.fields import AUCTION_OPPORTUNITY_FIELDS

API_KEY = "test-api-key"
TRADE_DATE = "20261221"
DATE_PARAM = "2026-12-21"

# 探针首行（逐字）：{"thscode":"600108.SH","warn_type":"68714","warn_name":"竞价砸盘",
# "warn_timestamp":1766366704000,"bid_price":3.29,"bid_change_ratio":-0.00303,
# "bid_amount":8419768,"previous_amount":504774110.0,"bid_volume":2559200.0,
# "previous_volume":157505500.0,"explain":null,"grade":"2","related_block":null}
ITEM = {
    "thscode": "600108.SH",
    "ticker": "600108",
    "name": "亚盛集团",
    "warn_type": "68714",
    "warn_name": "竞价砸盘",
    "warn_timestamp": 1766366704000,
    "bid_price": 3.29,
    "bid_change_ratio": -0.00303,
    "bid_amount": 8419768,
    "previous_amount": 504774110.0,
    "bid_volume": 2559200.0,
    "previous_volume": 157505500.0,
    "explain": None,
    "grade": "2",
    "related_block": None,
}


def _envelope(items, *, has_next, page=1, total=840, mode="real_time",
              trade_date=DATE_PARAM):
    body = {
        "code": 0,
        "message": "success",
        "data": {
            "item": items,
            "mode": mode,
            "pagination": {"page": page, "size": 20, "total": total,
                           "has_next": has_next},
            "timestamp": 1766366705000,
            "trade_date": trade_date,
        },
    }
    return json.dumps(body, ensure_ascii=False)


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
    """按脚本回放 (status, body) 或异常；记录每次请求的 URL 与 query。"""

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


def _stub(monkeypatch, responses) -> ScriptedUrlopen:
    scripted = ScriptedUrlopen(responses)
    monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", scripted)
    return scripted


@pytest.fixture(autouse=True)
def _api_key(monkeypatch, tmp_path):
    monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, API_KEY)
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))


def _adapter() -> FuyaoOpportunityAdapter:
    return FuyaoOpportunityAdapter(API_KEY, sleep=lambda _s: None)


class TestMapAuctionOpportunityRows:
    def test_units_ratio_and_verbatim_labels(self):
        rows = map_auction_opportunity_rows([ITEM], TRADE_DATE)
        assert len(rows) == 1
        row = rows[0]
        assert set(rows[0]) == {"trade_date", *AUCTION_OPPORTUNITY_FIELDS}
        assert row["trade_date"] == TRADE_DATE
        # 金额 元 ÷10000 → 万元（ADR 0006）
        assert row["bid_amount"] == pytest.approx(841.9768)
        assert row["previous_amount"] == pytest.approx(50477.411)
        # 量：股（原值）
        assert row["bid_volume"] == 2559200
        assert row["previous_volume"] == 157505500
        # 比率原值（不是百分数）
        assert row["bid_change_ratio"] == pytest.approx(-0.00303)
        assert row["bid_price"] == pytest.approx(3.29)
        # 归类与标签逐字落库、不二次分类、不翻译
        assert row["warn_type"] == "68714"
        assert row["warn_name"] == "竞价砸盘"
        assert row["grade"] == "2"
        assert row["warn_timestamp"] == 1766366704000
        assert row["explain"] is None  # 上游 null → NULL 不补造
        assert row["related_block"] is None

    def test_missing_dash_and_empty_become_null(self):
        item = dict(ITEM, explain="-", grade="", related_block="", ticker=None)
        row = map_auction_opportunity_rows([item], TRADE_DATE)[0]
        assert row["explain"] is None
        assert row["grade"] is None
        assert row["related_block"] is None
        assert row["ticker"] is None

    def test_explain_numeric_string_kept_verbatim(self):
        row = map_auction_opportunity_rows(
            [dict(ITEM, explain="-0.099")], TRADE_DATE
        )[0]
        assert row["explain"] == "-0.099"

    @pytest.mark.parametrize(
        "patch",
        [
            # thscode 缺且 ticker 也推不出（无 ticker / 非 6 位 / 9 开头沪 B 不可判市场）
            {"thscode": None, "ticker": None},
            {"thscode": "", "ticker": ""},
            {"thscode": None, "ticker": "900901"},
            {"thscode": None, "ticker": "60051"},
            {"warn_type": None},
            {"warn_type": "-"},
            {"warn_timestamp": None},
            {"warn_timestamp": "abc"},
        ],
    )
    def test_business_key_missing_rejected(self, patch):
        with pytest.raises(ValueError, match="整批拒绝"):
            map_auction_opportunity_rows([dict(ITEM, **patch)], TRADE_DATE)

    @pytest.mark.parametrize(
        ("ticker", "expected"),
        [
            ("603007", "603007.SH"),   # 2026-01-05 实测 thscode=null（*ST花王）
            ("600730", "600730.SH"),   # 2026-01-05 实测 thscode=null（中国高科）
            ("000001", "000001.SZ"),
            ("300059", "300059.SZ"),
            ("920097", "920097.BJ"),
            ("430047", "430047.BJ"),   # 北交所旧码：市场按对照表判 bj，thscode 保留 ticker
        ],
    )
    def test_missing_thscode_derived_from_ticker(self, ticker, expected):
        """issue #374 用户决策 B：thscode 缺失时按本地市场规则由 ticker 推导并计数。"""
        stats: dict = {}
        rows = map_auction_opportunity_rows(
            [dict(ITEM, thscode=None, ticker=ticker)], TRADE_DATE, stats=stats
        )
        assert len(rows) == 1
        assert rows[0]["thscode"] == expected
        assert rows[0]["ticker"] == ticker  # ticker 列落上游原值
        assert stats["derived_thscode"] == 1

    def test_empty_thscode_also_derived_and_counted(self):
        stats: dict = {}
        items = [
            dict(ITEM, thscode=None, ticker="603007"),
            dict(ITEM, thscode="", ticker="000001", warn_timestamp=1766366704001),
            dict(ITEM, warn_timestamp=1766366704002),
        ]
        rows = map_auction_opportunity_rows(items, TRADE_DATE, stats=stats)
        assert [r["thscode"] for r in rows] == [
            "603007.SH", "000001.SZ", "600108.SH"
        ]
        assert stats["derived_thscode"] == 2

    def test_present_thscode_is_never_derived(self):
        stats: dict = {}
        rows = map_auction_opportunity_rows(
            [dict(ITEM, thscode="600519.SH", ticker="000001")], TRADE_DATE, stats=stats
        )
        assert rows[0]["thscode"] == "600519.SH"
        assert stats["derived_thscode"] == 0

class TestFetchAuctionOpportunities:
    def test_paginates_until_has_next_false(self, monkeypatch):
        page1 = [dict(ITEM, warn_timestamp=1766366704000 + i) for i in range(20)]
        page2 = [dict(ITEM, warn_timestamp=1766366704000 + 100 + i) for i in range(3)]
        scripted = _stub(monkeypatch, [
            (200, _envelope(page1, has_next=True, page=1)),
            (200, _envelope(page2, has_next=False, page=2)),
        ])
        result = _adapter().fetch_auction_opportunities(TRADE_DATE)
        assert result["pages"] == 2
        assert len(result["rows"]) == 23
        assert result["mode"] == "real_time"
        assert result["total"] == 840
        assert result["trade_date"] == TRADE_DATE
        queries = scripted.queries()
        assert [q["date"] for q in queries] == [DATE_PARAM, DATE_PARAM]
        assert [q["page"] for q in queries] == ["1", "2"]
        assert all(q["size"] == str(AUCTION_OPPORTUNITY_PAGE_SIZE) for q in queries)
        assert all(AUCTION_OPPORTUNITY_PATH in url for url in scripted.requests)

    def test_empty_items_is_normal(self, monkeypatch):
        _stub(monkeypatch, [(200, _envelope([], has_next=False, total=0))])
        result = _adapter().fetch_auction_opportunities(TRADE_DATE)
        assert result["rows"] == []
        assert result["pages"] == 1

    def test_envelope_trade_date_mismatch_rejected(self, monkeypatch):
        _stub(monkeypatch, [
            (200, _envelope([ITEM], has_next=False, trade_date="2026-12-20"))
        ])
        with pytest.raises(FetchError, match="与请求日"):
            _adapter().fetch_auction_opportunities(TRADE_DATE)

    def test_envelope_trade_date_missing_rejected(self, monkeypatch):
        _stub(monkeypatch, [(200, _envelope([ITEM], has_next=False, trade_date=None))])
        with pytest.raises(FetchError, match="trade_date"):
            _adapter().fetch_auction_opportunities(TRADE_DATE)

    def test_missing_pagination_rejected(self, monkeypatch):
        body = json.loads(_envelope([ITEM], has_next=False))
        body["data"].pop("pagination")
        _stub(monkeypatch, [(200, json.dumps(body, ensure_ascii=False))])
        with pytest.raises(FetchError, match="pagination"):
            _adapter().fetch_auction_opportunities(TRADE_DATE)

    def test_non_bool_has_next_rejected(self, monkeypatch):
        body = json.loads(_envelope([ITEM], has_next=False))
        body["data"]["pagination"]["has_next"] = "yes"
        _stub(monkeypatch, [(200, json.dumps(body, ensure_ascii=False))])
        with pytest.raises(FetchError, match="has_next"):
            _adapter().fetch_auction_opportunities(TRADE_DATE)

    def test_missing_data_rejected(self, monkeypatch):
        _stub(monkeypatch, [(200, json.dumps({"code": 0, "message": "success"}))])
        with pytest.raises(FetchError, match="缺 data"):
            _adapter().fetch_auction_opportunities(TRADE_DATE)

    def test_page_cap_prevents_silent_truncation(self, monkeypatch):
        responses = [
            (200, _envelope([ITEM], has_next=True, page=page))
            for page in range(1, AUCTION_OPPORTUNITY_MAX_PAGES + 2)
        ]
        scripted = _stub(monkeypatch, responses)
        with pytest.raises(FetchError, match="翻页超过上限"):
            _adapter().fetch_auction_opportunities(TRADE_DATE)
        assert len(scripted.requests) == AUCTION_OPPORTUNITY_MAX_PAGES

    def test_business_error_code_propagates(self, monkeypatch):
        body = json.dumps({"code": 2003, "message": "invalid api key", "data": None})
        _stub(monkeypatch, [(200, body)])
        with pytest.raises(FetchError):
            _adapter().fetch_auction_opportunities(TRADE_DATE)

    def test_missing_api_key_rejected_before_request(self, monkeypatch, tmp_path):
        scripted = _stub(monkeypatch, [])
        monkeypatch.delenv(fuyao_adapter.API_KEY_ENV)
        monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
        with pytest.raises(FetchError, match="HITHINK_FINANCE_API_KEY"):
            FuyaoOpportunityAdapter(sleep=lambda _s: None).fetch_auction_opportunities(
                TRADE_DATE
            )
        assert scripted.requests == []

    def test_derived_thscode_reported_in_result(self, monkeypatch):
        """issue #374：历史页里 thscode=null 的行推导后落在结果计数里。"""
        items = [
            dict(ITEM, warn_timestamp=1766366704000),
            dict(ITEM, thscode=None, ticker="603007", warn_timestamp=1767576305000),
        ]
        _stub(monkeypatch, [(200, _envelope(items, has_next=False, mode="history"))])
        result = _adapter().fetch_auction_opportunities(TRADE_DATE)
        assert result["derived_thscode"] == 1
        assert [r["thscode"] for r in result["rows"]] == ["600108.SH", "603007.SH"]

    def test_derived_thscode_zero_when_all_present(self, monkeypatch):
        _stub(monkeypatch, [(200, _envelope([ITEM], has_next=False))])
        assert _adapter().fetch_auction_opportunities(TRADE_DATE)["derived_thscode"] == 0
