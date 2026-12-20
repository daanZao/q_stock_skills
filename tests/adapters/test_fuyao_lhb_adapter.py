"""fuyao 龙虎榜主源（D4 / issue #313 / ADR 0027）适配器测试：全离线、不触网。

fixture 来源：`tests/fixtures/fuyao/dragon_tiger_list.json`（手写自官方文档形状 +
`docs/research/2026-12-20-fuyao-lhb-parity-303.md` §3 实测字段面：`range_days`
取值 `1`/`3`/`10`、`thscode` 可为 null、`sell_value` 可为 null、`amount` 键缺失）
与 `dragon_tiger_stock_institution.json`（席位索引级 + 机构聚合，**无逐席金额**）。
HTTP 层以 monkeypatch 替换 `urllib.request.urlopen`，等待以注入的 sleep 记录器
断言（不读墙钟、不真睡）。本套件不触 PG。
"""

import json
import urllib.error
import urllib.parse

import pytest

from qstock_cli.adapters.fuyao_adapter import (
    DRAGON_TIGER_LIST_PATH,
    FuyaoAdapter,
    lhb_date_in_window,
    lhb_fuyao_carried,
    lhb_window_start,
    map_lhb_basic_rows,
)
from qstock_cli.adapters.lhb_fuyao_adapter import (
    LHB_FUYAO_SWITCH_DATE,
    FuyaoLhbAdapter,
    statistic_window_spans_switch,
)
from qstock_core.domain.errors import FetchError
from qstock_core.domain.fields import LHB_BASIC_FIELDS
from tests.support.fixtures import fixtures

FIXTURES = fixtures("fuyao")
API_KEY = "test-api-key"
REFERENCE = "20270301"  # 查询基准日（固定常量，不读时钟；一年窗口 = 20260301~20270301）
SWITCHED_DAY = "20270222"  # 切换日（20261221）之后且在一年窗口内 → fuyao 承载
PRE_SWITCH_DAY = "20261218"  # 一年窗口内、切换日之前 → 交易所官方（存量不覆盖）


def _payload(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _lhb_payload() -> dict:
    return _payload("dragon_tiger_list.json")


class _Resp:
    def __init__(self, payload: dict, status: int = 200):
        self._body = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _install_urlopen(monkeypatch, responses, calls=None):
    queue = list(responses)

    def fake_urlopen(req, timeout=None):
        if calls is not None:
            calls.append(req.full_url)
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, tuple):
            payload, status = item
            return _Resp(payload, status)
        return _Resp(item)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)


# ---------------------------------------------------------------- 一年窗口判定


def test_window_start_rolls_back_one_calendar_year() -> None:
    assert lhb_window_start("20261220") == "20251220"
    assert lhb_window_start("20240229") == "20230228"  # 闰日 → 前一年非闰年取 2/28


def test_window_boundary_inclusive_and_exclusive() -> None:
    assert lhb_date_in_window("20251220", "20261220") is True  # 窗口下界含
    assert lhb_date_in_window("20261220", "20261220") is True  # 上界含
    assert lhb_date_in_window("20251219", "20261220") is False  # 早于下界 1 天
    assert lhb_date_in_window("20261221", "20261220") is False  # 晚于基准日


# ---------------------------------------------------------------- 映射


def test_map_lhb_basic_rows_keeps_only_range_days_one() -> None:
    payload = _lhb_payload()
    rows, meta = map_lhb_basic_rows(
        payload["data"]["stock_items"], "20261218"
    )
    # fixture：range_days=1 共 4 条（600719/688130/113712/000721），
    # range_days=3 一条、range_days=10 一条 → 不落库但计数披露
    assert [row["stock_code"] for row in rows] == [
        "600719", "688130", "113712", "000721",
    ]
    assert meta["range_days_dropped"] == {"3": 1, "10": 1}
    assert set(rows[0]) == set(LHB_BASIC_FIELDS) | {"trade_date"}


def test_map_lhb_basic_rows_yuan_to_wan_and_no_forged_total() -> None:
    payload = _lhb_payload()
    rows, _meta = map_lhb_basic_rows(payload["data"]["stock_items"], "20261218")
    by_code = {row["stock_code"]: row for row in rows}
    dlrd = by_code["600719"]
    assert dlrd["buy_amount"] == pytest.approx(123456789.12 / 1e4)
    assert dlrd["sell_amount"] == pytest.approx(98765432.10 / 1e4)
    assert dlrd["net_buy_amount"] == pytest.approx(24691357.02 / 1e4)
    # fuyao 无 total_amount 对应字段（`amount` 语义是成交额且实测未返回）→ NULL 不伪造
    assert dlrd["total_amount"] is None
    # 上游无上榜原因：lhb_reason 固定空串，不用 limit_reason（涨跌停题材）冒充
    assert dlrd["lhb_reason"] == ""
    # 上游不为这几列提供值 → NULL 不伪造
    assert dlrd["close_price"] is None
    assert dlrd["change_percent"] is None
    assert dlrd["turnover_rate"] is None
    # sell_value 缺失（113712 可转债）→ NULL 不伪造，net_value 原值保留
    etf = by_code["113712"]
    assert etf["sell_amount"] is None
    assert etf["net_buy_amount"] == pytest.approx(14480200.0 / 1e4)
    assert etf["buy_amount"] == pytest.approx(14480200.0 / 1e4)


def test_map_lhb_basic_rows_does_not_fabricate_limit_reason() -> None:
    items = [{
        "ticker": "600719", "name": "大连热电", "range_days": 1,
        "buy_value": 1e6, "sell_value": 5e5, "net_value": 5e5,
        "limit_reason": "电力+寒潮", "net_rate": 0.05, "hot_rank": 23,
        "concept_list": [{"name": "电力"}], "change": 0.1,
    }]
    rows, _meta = map_lhb_basic_rows(items, "20261218")
    assert rows[0]["lhb_reason"] == ""
    # fuyao 独有字段（net_rate/hot_rank/concept_list/change）不落库、不加列
    assert "net_rate" not in rows[0] and "hot_rank" not in rows[0]
    assert "concept_list" not in rows[0] and "change" not in rows[0]


def test_map_lhb_basic_rows_rejects_missing_ticker() -> None:
    items = [{"ticker": "", "name": "无码", "range_days": 1, "buy_value": 1.0}]
    with pytest.raises(FetchError, match="ticker"):
        map_lhb_basic_rows(items, "20261218")


def test_map_lhb_basic_rows_rejects_duplicate_business_key() -> None:
    items = [{"ticker": "600719", "range_days": 1, "buy_value": 1.0}] * 2
    with pytest.raises(FetchError, match="重复"):
        map_lhb_basic_rows(items, "20261218")


def test_map_lhb_basic_rows_missing_range_days_is_dropped() -> None:
    items = [{"ticker": "600719", "buy_value": 1.0}]
    rows, meta = map_lhb_basic_rows(items, "20261218")
    assert rows == []
    assert meta["range_days_dropped"] == {"missing": 1}


# ---------------------------------------------------------------- fetch_lhb（窗口 + 失败分派）


def test_fetch_lhb_in_window_maps_rows_without_network_retries(monkeypatch) -> None:
    calls = []
    _install_urlopen(monkeypatch, [_lhb_payload()], calls)
    adapter = FuyaoAdapter(
        api_key=API_KEY, sleep=lambda _s: None, today=lambda: REFERENCE
    )
    data = adapter.fetch_lhb("20261218")
    assert len(calls) == 1
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0]).query)
    assert query == {"board_type": ["all"], "date": ["2026-12-18"]}
    assert DRAGON_TIGER_LIST_PATH in calls[0]
    assert data["lhb_basic_source"] == "fuyao"
    assert [row["stock_code"] for row in data["lhb_basic"]] == [
        "600719", "688130", "113712", "000721",
    ]
    assert data["lhb_range_days_dropped"] == {"3": 1, "10": 1}
    # 席位明细/yyb 不在 fuyao 能力内：不给伪造行
    assert data["lhb_stock_detail"] == []
    assert data["lhb_yyb_capital"] == [] and data["lhb_yyb_most"] == []


def test_fetch_lhb_out_of_window_makes_no_request(monkeypatch) -> None:
    calls = []
    _install_urlopen(monkeypatch, [_lhb_payload()], calls)
    adapter = FuyaoAdapter(
        api_key=API_KEY, sleep=lambda _s: None, today=lambda: REFERENCE
    )
    with pytest.raises(FetchError, match="一年"):
        adapter.fetch_lhb("20251219")
    assert calls == []


def test_fetch_lhb_1003_out_of_window_error_not_swallowed(monkeypatch) -> None:
    calls = []
    envelope = {"code": 1003, "message": "date out of range", "data": None}
    _install_urlopen(monkeypatch, [envelope], calls)
    adapter = FuyaoAdapter(
        api_key=API_KEY, sleep=lambda _s: None, today=lambda: REFERENCE
    )
    with pytest.raises(FetchError, match="1003"):
        adapter.fetch_lhb("20261218")
    assert len(calls) == 1  # 1xxx 可修复错误：不重试、不静默吞掉


def test_fetch_lhb_daily_limited_is_fatal_without_retry(monkeypatch) -> None:
    calls = []
    waits = []
    envelope = {
        "code": 4001, "message": "daily_limited", "request_id": "x", "data": None,
    }
    _install_urlopen(monkeypatch, [(envelope, 429)], calls)
    adapter = FuyaoAdapter(
        api_key=API_KEY, sleep=waits.append, today=lambda: REFERENCE
    )
    with pytest.raises(FetchError, match="daily_limited"):
        adapter.fetch_lhb("20261218")
    assert len(calls) == 1 and waits == []


def test_fetch_lhb_rate_limited_uses_bounded_backoff_then_raises(monkeypatch) -> None:
    calls = []
    waits = []
    envelope = {"code": 4001, "message": "rate_limited", "data": None}
    _install_urlopen(monkeypatch, [(envelope, 429)], calls)
    adapter = FuyaoAdapter(
        api_key=API_KEY, sleep=waits.append, today=lambda: REFERENCE
    )
    with pytest.raises(FetchError, match="限流"):
        adapter.fetch_lhb("20261218")
    assert len(calls) == 4  # 首次 + 3 次有界退避（1/2/4 秒）
    assert waits == [1.0, 2.0, 4.0]


def test_fetch_lhb_network_error_bounded_then_raises(monkeypatch) -> None:
    calls = []
    waits = []
    _install_urlopen(monkeypatch, [urllib.error.URLError("boom")], calls)
    adapter = FuyaoAdapter(
        api_key=API_KEY, sleep=waits.append, today=lambda: REFERENCE
    )
    with pytest.raises(FetchError):
        adapter.fetch_lhb("20261218")
    assert len(calls) == 4 and waits == [1.0, 2.0, 4.0]


def test_fetch_lhb_missing_key_fails_before_any_request(monkeypatch) -> None:
    calls = []
    _install_urlopen(monkeypatch, [_lhb_payload()], calls)
    # #312 起凭证解析下沉 core（`qstock_core.runtime.fuyao`），补丁目标随之下沉
    monkeypatch.setattr(
        "qstock_core.runtime.fuyao.load_env_file", lambda: None
    )
    monkeypatch.delenv("HITHINK_FINANCE_API_KEY", raising=False)
    adapter = FuyaoAdapter(sleep=lambda _s: None, today=lambda: REFERENCE)
    with pytest.raises(FetchError, match="HITHINK_FINANCE_API_KEY"):
        adapter.fetch_lhb("20261218")
    assert calls == []


def test_fetch_lhb_response_date_mismatch_rejected(monkeypatch) -> None:
    payload = _lhb_payload()
    payload["data"]["trade_date"] = "2026-12-17"
    _install_urlopen(monkeypatch, [payload], [])
    adapter = FuyaoAdapter(
        api_key=API_KEY, sleep=lambda _s: None, today=lambda: REFERENCE
    )
    with pytest.raises(FetchError, match="交易日"):
        adapter.fetch_lhb("20261218")


def test_fetch_lhb_missing_stock_items_is_error_not_empty(monkeypatch) -> None:
    payload = _lhb_payload()
    del payload["data"]["stock_items"]
    _install_urlopen(monkeypatch, [payload], [])
    adapter = FuyaoAdapter(
        api_key=API_KEY, sleep=lambda _s: None, today=lambda: REFERENCE
    )
    with pytest.raises(FetchError, match="stock_items"):
        adapter.fetch_lhb("20261218")


def test_fetch_lhb_empty_stock_items_is_normal_empty_day(monkeypatch) -> None:
    payload = _lhb_payload()
    payload["data"]["stock_items"] = []
    payload["data"]["count"] = 0
    payload["data"]["stock_count"] = 0
    _install_urlopen(monkeypatch, [payload], [])
    adapter = FuyaoAdapter(
        api_key=API_KEY, sleep=lambda _s: None, today=lambda: REFERENCE
    )
    data = adapter.fetch_lhb("20261218")
    assert data["lhb_basic"] == []  # 非交易日/未发布 → 空是正常语义，不抛错


# ---------------------------------------------------------------- 席位端点的能力边界


def test_institution_fixture_has_no_per_seat_amount() -> None:
    """ADR 0027：`dragon-tiger-stock-institution` 只给席位索引 + 机构聚合金额，
    无逐席金额 → 不能承载 `lhb_stock_detail`（逐席 amount/buy/sell/net）。"""
    payload = _payload("dragon_tiger_stock_institution.json")
    item = payload["data"]["item"][0]
    for side in ("buy_departments", "sell_departments"):
        assert item[side]
        for seat in item[side]:
            assert set(seat) == {"name", "department_id"}
    # 席位 ID 是站内 ID 体系（THS59 / T000… / Q001… / a3f4…），不是交易所 seat_code
    ids = [s["department_id"] for s in item["buy_departments"]]
    assert "THS59" not in ids  # 机构专用在卖侧
    assert any(i.startswith(("T0", "Q0", "a3f")) for i in ids)
    # 机构聚合金额是元级绝对值，且 org_buy_num 与金额不自洽（不可当机构家数）
    assert item["org_buy_num"] == 0 and item["org_buy_value"] > 0
    assert set(item) == {
        "range_days", "start_date", "end_date", "org_buy_value",
        "org_sell_value", "org_net_value", "org_buy_num", "org_sell_num",
        "org_net_rate", "buy_departments", "sell_departments",
    }


# ---------------------------------------------------------------- 组合适配器


class FakeFuyaoAdapter:
    name = "fuyao"

    def __init__(self, payload=None, exc=None):
        self._payload = payload
        self._exc = exc
        self.calls = []

    def fetch_lhb(self, trade_date):
        self.calls.append(trade_date)
        if self._exc is not None:
            raise self._exc
        if self._payload is not None:
            return self._payload
        rows, meta = map_lhb_basic_rows(
            _lhb_payload()["data"]["stock_items"], trade_date
        )
        return {
            "lhb_basic": rows,
            "lhb_stock_detail": [],
            "lhb_yyb_capital": [],
            "lhb_yyb_most": [],
            "lhb_basic_source": "fuyao",
            "lhb_range_days_dropped": meta["range_days_dropped"],
        }


REASON_1 = "一、有价格涨跌幅限制的日收盘价格涨幅偏离值达到7%的前五只证券"
REASON_2 = "三、有价格涨跌幅限制的日价格振幅达到15%的前五只证券"
RANGE_REASON = "六、连续三个交易日内，涨幅偏离值累计达到20%的证券"


def _exchange_basic(reason, code="600719", buy=3601.5, sell=5168.97):
    return {
        "trade_date": "20261218", "stock_code": code, "stock_name": "大连热电",
        "close_price": None, "change_percent": None, "turnover_rate": 18.39,
        "lhb_reason": reason, "net_buy_amount": buy - sell,
        "buy_amount": buy, "sell_amount": sell, "total_amount": buy + sell,
    }


def _exchange_detail(reason, code="600719", seat="深圳席位"):
    return {
        "trade_date": "20261218", "stock_code": code, "lhb_reason": reason,
        "seat_name": seat, "seat_code": "sz-seat-1", "seat_type": "buy",
        "amount": 3601.5, "amount_percent": None, "buy_count_3m": None,
        "sell_count_3m": None, "buy_amount": 3601.5, "sell_amount": 0.0,
        "net_buy_amount": 3601.5,
    }


class FakeExchangeAdapter:
    """交易所官方 fake：600719 两条单日上榜原因 + 一条区间类原因（逐原因一组席位）。"""

    name = "exchange"

    def __init__(self, payload=None, exc=None, source_meta=None):
        self._payload = payload
        self._exc = exc
        self._source_meta = source_meta
        self.calls = []

    def fetch_lhb(self, trade_date):
        self.calls.append(trade_date)
        if self._exc is not None:
            raise self._exc
        out = {
            "lhb_basic": [
                _exchange_basic(REASON_1),
                _exchange_basic(REASON_2),
                _exchange_basic(RANGE_REASON, buy=99999.0, sell=88888.0),
            ],
            "lhb_stock_detail": [
                _exchange_detail(REASON_1),
                _exchange_detail(REASON_2, seat="深圳卖出席位"),
                _exchange_detail(RANGE_REASON, seat="区间席位"),
            ],
            "lhb_yyb_capital": [],
            "lhb_yyb_most": [],
        }
        if self._payload is not None:
            out.update(self._payload)
        if self._source_meta:
            out.update(self._source_meta)
        return out


def _composite(fuyao=None, exchange=None, detail_exchange=None, today=REFERENCE):
    return FuyaoLhbAdapter(
        fuyao=fuyao if fuyao is not None else FakeFuyaoAdapter(),
        exchange=exchange if exchange is not None else FakeExchangeAdapter(),
        detail_exchange=detail_exchange,
        today=lambda: today,
    )


def test_composite_in_window_uses_fuyao_basic_and_exchange_details() -> None:
    fuyao, exchange = FakeFuyaoAdapter(), FakeExchangeAdapter()
    out = _composite(fuyao, exchange).fetch_lhb(SWITCHED_DAY)
    assert fuyao.calls == [SWITCHED_DAY] and exchange.calls == [SWITCHED_DAY]
    rows = out["lhb_basic"]
    # 600719 有 2 条官方单日上榜原因 → 2 行（多原因拆行语义保持）；
    # 688130/113712/000721 无官方单日原因 → 空串 lhb_reason 各 1 行
    assert [(r["stock_code"], r["lhb_reason"]) for r in rows] == [
        ("600719", REASON_1), ("600719", REASON_2),
        ("688130", ""), ("113712", ""), ("000721", ""),
    ]
    # 金额一律取 fuyao 聚合口径（元÷10000→万元），不是交易所官方自算值
    dlrd = rows[0]
    assert dlrd["buy_amount"] == pytest.approx(123456789.12 / 1e4)
    assert dlrd["sell_amount"] == pytest.approx(98765432.10 / 1e4)
    assert dlrd["net_buy_amount"] == pytest.approx(24691357.02 / 1e4)
    assert all(row["total_amount"] is None for row in rows)
    # 席位明细仍来自交易所官方，且只挂有父记录的单日原因组（区间组无父 → 丢弃）
    assert [row["seat_name"] for row in out["lhb_stock_detail"]] == [
        "深圳席位", "深圳卖出席位",
    ]
    assert out["lhb_disclosure"]["detail_rows_unparented"] == 1
    assert out["lhb_disclosure"]["range_reason_rows"] == 1
    assert out["lhb_disclosure"]["fuyao_only_rows"] == 3
    assert out["lhb_disclosure"]["official_uncovered"] == []
    assert out["lhb_basic_source"] == "fuyao"
    assert out["lhb_detail_source"] == "exchange"
    assert out["lhb_source"] == "fuyao+exchange"
    assert out["lhb_range_days_dropped"] == {"3": 1, "10": 1}
    # 明细完整性判定的父行 = 有官方单日原因的行（688130/113712 不计缺口）
    assert [r["lhb_reason"] for r in out["detail_parent_rows"]] == [
        REASON_1, REASON_2,
    ]


def test_composite_in_window_reports_official_rows_fuyao_does_not_cover() -> None:
    exchange = FakeExchangeAdapter(payload={
        "lhb_basic": [_exchange_basic(REASON_1, code="000530")],
        "lhb_stock_detail": [_exchange_detail(REASON_1, code="000530")],
    })
    out = _composite(FakeFuyaoAdapter(), exchange).fetch_lhb(SWITCHED_DAY)
    assert out["lhb_disclosure"]["official_uncovered"] == ["000530"]
    assert out["lhb_stock_detail"] == []  # 无父记录 → 不落，且计数披露
    assert out["lhb_disclosure"]["detail_rows_unparented"] == 1


def test_composite_out_of_window_delegates_to_exchange_only() -> None:
    fuyao, exchange = FakeFuyaoAdapter(), FakeExchangeAdapter()
    out = _composite(fuyao, exchange).fetch_lhb("20251219")
    assert fuyao.calls == []  # 窗口外不请求 fuyao
    assert exchange.calls == ["20251219"]
    # 窗口外 basic 就是交易所官方原样（含官方 total_amount = buy + sell）
    assert [row["lhb_reason"] for row in out["lhb_basic"]] == [
        REASON_1, REASON_2, RANGE_REASON,
    ]
    assert out["lhb_basic"][0]["total_amount"] == pytest.approx(3601.5 + 5168.97)
    assert len(out["lhb_stock_detail"]) == 3
    assert out["lhb_basic_source"] == "exchange"
    assert out["lhb_detail_source"] == "exchange"
    assert out["lhb_source"] == "exchange"
    assert "lhb_range_days_dropped" not in out
    assert "lhb_disclosure" not in out
    assert len(out["detail_parent_rows"]) == 3


def test_composite_out_of_window_keeps_szse_primary_attribution() -> None:
    exchange = FakeExchangeAdapter(source_meta={
        "szse_primary": {"requested": "ths", "source": "ths", "rows": 12},
    })
    out = _composite(FakeFuyaoAdapter(), exchange).fetch_lhb("20251219")
    assert out["lhb_source"] == "ths+exchange"
    assert out["lhb_basic_source"] == "exchange"


def test_composite_pre_switch_date_in_window_goes_to_exchange_only() -> None:
    """**切换日护栏（评审 R4）**：窗口内但切换日之前的日期一律走交易所官方。

    存量行是交易所官方口径的真实历史，不得被 fuyao 口径的 upsert 覆盖；因此这种日期
    连 fuyao 请求都不发（`fuyao.calls == []`），与窗口外同一路径。
    """
    fuyao, exchange = FakeFuyaoAdapter(), FakeExchangeAdapter()
    out = _composite(fuyao, exchange).fetch_lhb(PRE_SWITCH_DAY)
    assert fuyao.calls == []
    assert exchange.calls == [PRE_SWITCH_DAY]
    assert out["lhb_basic_source"] == "exchange"
    assert out["lhb_source"] == "exchange"
    # 交易所官方口径原样落（含 total_amount = buy + sell）
    assert out["lhb_basic"][0]["total_amount"] == pytest.approx(3601.5 + 5168.97)


def test_lhb_fuyao_carried_is_the_two_gate_guard() -> None:
    """两道闸门都过才由 fuyao 承载：`trade_date >= 切换日` 且落在一年窗口内。"""
    assert lhb_fuyao_carried("20261221", "20270301") is True  # 切换日含
    assert lhb_fuyao_carried("20261220", "20270301") is False  # 切换日前一天
    assert lhb_fuyao_carried("20260228", "20270301") is False  # 窗口外（下界 20260301）
    assert lhb_fuyao_carried("20270302", "20270301") is False  # 晚于基准日
    assert LHB_FUYAO_SWITCH_DATE == "20261221"


def test_composite_carries_fuyao_lhb_matches_the_routing_guard() -> None:
    """工具层按 `carries_fuyao_lhb` 判重试：切换日前/窗口外为 False（保留链级重试）。"""
    composite = _composite(FakeFuyaoAdapter(), FakeExchangeAdapter())
    assert composite.carries_fuyao_lhb(SWITCHED_DAY) is True
    assert composite.carries_fuyao_lhb(PRE_SWITCH_DAY) is False
    assert composite.carries_fuyao_lhb("20251219") is False


def test_composite_in_window_fuyao_failure_is_not_silently_downgraded() -> None:
    fuyao = FakeFuyaoAdapter(exc=FetchError("fuyao 限流 4001"))
    exchange = FakeExchangeAdapter()
    with pytest.raises(FetchError, match="限流"):
        _composite(fuyao, exchange).fetch_lhb(SWITCHED_DAY)


def test_composite_in_window_exchange_disclosure_failure_writes_no_rows() -> None:
    """交易所官方（上榜原因/席位明细承载方）**整轮失败** → 当日不出行（评审 R3）。

    ADR 0027 §4：`lhb_reason` 只能引用「同日交易所官方披露的上榜原因」。拿不到就必须
    报错而不是把 fuyao 行写成空原因——`tools_board` 的 `upsert_lhb_day` 不是整日替换，
    后续成功重跑会追加带真原因的行，空原因行会留下来并把
    `lhb_stock_statistic.appear` 虚增。
    """
    exchange = FakeExchangeAdapter(exc=FetchError("交易所龙虎榜抓取失败"))
    with pytest.raises(FetchError, match="上榜原因"):
        _composite(FakeFuyaoAdapter(), exchange).fetch_lhb(SWITCHED_DAY)


def test_composite_in_window_exchange_unexpected_error_also_blocks_the_day() -> None:
    """非 FetchError 的意外异常同样按「承载方整体失败」处理，不落空原因行。"""
    exchange = FakeExchangeAdapter(exc=RuntimeError("解析炸了"))
    with pytest.raises(FetchError, match="上榜原因"):
        _composite(FakeFuyaoAdapter(), exchange).fetch_lhb(SWITCHED_DAY)


def test_composite_in_window_uses_official_detail_exchange_when_given() -> None:
    """历史链的 `exchange` 带 szse_primary=ths；窗口内席位明细改用官方专用实例。"""
    chain_exchange = FakeExchangeAdapter(source_meta={
        "szse_primary": {"requested": "ths", "source": "ths", "rows": 3},
    })
    detail_exchange = FakeExchangeAdapter()
    out = _composite(
        FakeFuyaoAdapter(), chain_exchange, detail_exchange
    ).fetch_lhb(SWITCHED_DAY)
    assert chain_exchange.calls == [] and detail_exchange.calls == [SWITCHED_DAY]
    assert "szse_primary" not in out
    assert out["lhb_detail_source"] == "exchange"


def test_composite_in_window_keeps_yyb_rows_from_exchange() -> None:
    exchange = FakeExchangeAdapter(payload={
        "lhb_yyb_capital": [{"trade_date": SWITCHED_DAY, "seat_name": "某营业部"}],
        "lhb_yyb_most": [{"trade_date": SWITCHED_DAY, "seat_name": "某营业部"}],
    })
    out = _composite(FakeFuyaoAdapter(), exchange).fetch_lhb(SWITCHED_DAY)
    assert [r["seat_name"] for r in out["lhb_yyb_capital"]] == ["某营业部"]
    assert [r["seat_name"] for r in out["lhb_yyb_most"]] == ["某营业部"]


# ---------------------------------------------------------------- 统计窗口混合披露


def test_switch_date_constant_is_documented() -> None:
    # 切换日 = 上线日（ADR 0027）；上线后首个交易日 20261221
    assert LHB_FUYAO_SWITCH_DATE == "20261221"


def test_statistic_window_spans_switch() -> None:
    # 60 日历日窗口 [交易日-60, 交易日]
    assert statistic_window_spans_switch("20261220", 60) is False  # 窗口全在切换日前
    assert statistic_window_spans_switch("20261221", 60) is True   # 含切换当日
    assert statistic_window_spans_switch("20261225", 60) is True   # 前段官方 + 后段同花顺
    assert statistic_window_spans_switch("20270301", 60) is False  # 窗口已全部滑过切换日
