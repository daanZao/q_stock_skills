"""D4（issue #313/ADR 0027）：`lhb_basic` 主源换同花顺官方 fuyao REST 的落库与披露测试。

fake 适配器注入 `fetch_lhb_day`/`fetch_lhb_backfill`（既有接缝）+ 真实 PG 测试库；
**零真实上游请求**（fuyao / 交易所 / akshare 都不打）。组合适配器
`FuyaoLhbAdapter` 在用例里注入固定 `today`，窗口判定不读时钟。
"""

import json

import psycopg2
import pytest

from qstock_cli.adapters.fuyao_adapter import map_lhb_basic_rows
from qstock_cli.adapters.lhb_fuyao_adapter import (
    LHB_FUYAO_SWITCH_DATE,
    FuyaoLhbAdapter,
)
from qstock_cli.ddl import ensure_schema
from qstock_cli.tools_lhb import fetch_lhb_backfill, fetch_lhb_day
from tests.support.fixtures import fixtures

FIXTURES = fixtures("fuyao")
REFERENCE = "20261220"  # 查询基准日：一年窗口下界 = 20251220

REASON_1 = "一、有价格涨跌幅限制的日收盘价格涨幅偏离值达到7%的前五只证券"
REASON_2 = "三、有价格涨跌幅限制的日价格振幅达到15%的前五只证券"
RANGE_REASON = "六、连续三个交易日内，涨幅偏离值累计达到20%的证券"


def _fuyao_rows(trade_date: str):
    payload = json.loads(
        (FIXTURES / "dragon_tiger_list.json").read_text(encoding="utf-8")
    )
    rows, meta = map_lhb_basic_rows(
        payload["data"]["stock_items"], trade_date
    )
    return rows, meta["range_days_dropped"]


class FakeFuyao:
    name = "fuyao"

    def __init__(self, trade_date_rows=None, exc=None):
        self._rows = trade_date_rows
        self._exc = exc
        self.calls = []

    def fetch_lhb(self, trade_date):
        self.calls.append(trade_date)
        if self._exc is not None:
            raise self._exc
        rows, dropped = (
            self._rows(trade_date) if self._rows is not None else _fuyao_rows(trade_date)
        )
        return {
            "lhb_basic": rows,
            "lhb_stock_detail": [],
            "lhb_yyb_capital": [],
            "lhb_yyb_most": [],
            "lhb_basic_source": "fuyao",
            "lhb_range_days_dropped": dropped,
        }


def _basic(trade_date, reason, code="600719", buy=3601.5, sell=5168.97):
    return {
        "trade_date": trade_date, "stock_code": code, "stock_name": "大连热电",
        "close_price": None, "change_percent": None, "turnover_rate": 18.39,
        "lhb_reason": reason, "net_buy_amount": buy - sell,
        "buy_amount": buy, "sell_amount": sell, "total_amount": buy + sell,
    }


def _seats(trade_date, reason, code="600719", seat="深圳席位"):
    return [
        {
            "trade_date": trade_date, "stock_code": code, "lhb_reason": reason,
            "seat_name": seat, "seat_code": "sz-seat-1", "seat_type": "buy",
            "amount": 3601.5, "amount_percent": None, "buy_count_3m": None,
            "sell_count_3m": None, "buy_amount": 3601.5, "sell_amount": 0.0,
            "net_buy_amount": 3601.5,
        },
        {
            "trade_date": trade_date, "stock_code": code, "lhb_reason": reason,
            "seat_name": "深圳卖出席位", "seat_code": "sz-seat-2",
            "seat_type": "sell", "amount": 5168.97, "amount_percent": None,
            "buy_count_3m": None, "sell_count_3m": None, "buy_amount": None,
            "sell_amount": 5168.97, "net_buy_amount": None,
        },
    ]


class FakeExchange:
    """交易所官方 fake：600719 两条单日原因 + 一条区间原因，逐原因一组席位。"""

    name = "exchange"

    def __init__(self, trade_date="20261218", exc=None):
        self._trade_date = trade_date
        self._exc = exc
        self.calls = []

    def fetch_lhb(self, trade_date):
        self.calls.append(trade_date)
        if self._exc is not None:
            raise self._exc
        return {
            "lhb_basic": [
                _basic(trade_date, REASON_1),
                _basic(trade_date, REASON_2),
                _basic(trade_date, RANGE_REASON, buy=99999.0, sell=88888.0),
            ],
            "lhb_stock_detail": (
                _seats(trade_date, REASON_1)
                + _seats(trade_date, REASON_2, seat="振幅席位")
                + _seats(trade_date, RANGE_REASON, seat="区间席位")
            ),
            "lhb_yyb_capital": [
                {"seat_name": "某营业部", "rank": 1, "total_amount": 100.0,
                 "buy_amount": 80.0},
            ],
            "lhb_yyb_most": [
                {"seat_name": "某营业部", "rank": 1, "appear_count": 3,
                 "buy_amount": 60.0},
            ],
        }


def _composite(fuyao=None, exchange=None, today=REFERENCE):
    return FuyaoLhbAdapter(
        fuyao=fuyao if fuyao is not None else FakeFuyao(),
        exchange=exchange if exchange is not None else FakeExchange(),
        today=lambda: today,
    )


@pytest.fixture
def pg_ready(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()
    return pg_test


def _fetch(dsn, sql, params=None):
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()
    finally:
        conn.close()


# ---------------------------------------------------------------- 窗口内：fuyao 主源


def test_in_window_basic_comes_from_fuyao_with_exchange_details(pg_ready):
    fuyao, exchange = FakeFuyao(), FakeExchange()
    result = fetch_lhb_day(
        "20261218", lhb_adapters=[_composite(fuyao, exchange)]
    )
    lhb = result["lhb"]
    assert lhb["source"] == "fuyao+exchange"
    assert lhb["detail_source"] == "exchange"
    # 席位明细完整性以官方单日原因为期望集：区间组与 fuyao 独有的科创板/可转债
    # 行不算缺口，否则每日假报 detail_missing
    assert lhb["detail_status"] == "ok"
    assert lhb["detail_missing"] == 0
    assert lhb["detail_rows"] == 4  # 2 条原因 × (买 1 + 卖 1)
    assert fuyao.calls == ["20261218"] and exchange.calls == ["20261218"]

    # basic 行：fuyao 只落 range_days=1；600719 两条官方单日原因 → 2 行（多原因拆行）
    rows = _fetch(
        pg_ready,
        "SELECT stock_code, lhb_reason, buy_amount, sell_amount, "
        "net_buy_amount, total_amount FROM lhb_basic ORDER BY stock_code, lhb_reason",
    )
    assert [(r[0], r[1]) for r in rows] == [
        ("000721", ""), ("113712", ""), ("600719", REASON_1),
        ("600719", REASON_2), ("688130", ""),
    ]
    for code, _reason, buy, sell, net, total in rows:
        assert total is None  # fuyao 无对应字段：total_amount 恒 NULL，不伪造
        if code == "600719":
            assert buy == pytest.approx(123456789.12 / 1e4)
            assert sell == pytest.approx(98765432.10 / 1e4)
            assert net == pytest.approx(24691357.02 / 1e4)
    # range_days=3（600719 第二条）与 range_days=10（002630 *ST华西）都没落库
    assert _fetch(
        pg_ready, "SELECT COUNT(*) FROM lhb_basic WHERE stock_code = '002630'"
    ) == [(0,)]
    assert _fetch(pg_ready, "SELECT COUNT(*) FROM lhb_basic") == [(5,)]
    # 席位明细只来自交易所官方（fuyao 无逐席金额），区间组无父记录 → 丢弃
    seats = _fetch(
        pg_ready,
        "SELECT DISTINCT seat_name FROM lhb_stock_detail ORDER BY seat_name",
    )
    assert {s[0] for s in seats} == {"振幅席位", "深圳席位", "深圳卖出席位"}


def test_in_window_ledger_and_response_disclose_source_and_drops(pg_ready):
    result = fetch_lhb_day("20261218", lhb_adapters=[_composite()])
    lhb = result["lhb"]
    assert lhb["lhb_disclosure"]["basic_source"] == "fuyao"
    assert lhb["lhb_disclosure"]["switch_date"] == LHB_FUYAO_SWITCH_DATE
    assert lhb["lhb_disclosure"]["range_days_dropped"] == {"3": 1, "10": 1}
    assert lhb["lhb_disclosure"]["total_amount"].startswith("NULL")
    assert "同花顺官方 fuyao" in lhb["note"]
    assert LHB_FUYAO_SWITCH_DATE in lhb["note"]

    ledger = _fetch(
        pg_ready,
        "SELECT source, detail FROM collection_log WHERE section = 'lhb'"
        " ORDER BY id DESC LIMIT 1",
    )
    source, detail = ledger[0]
    assert source == "fuyao+exchange"  # 台站如实记实际组合，不写成单源
    for fragment in (
        "lhb_basic_source=fuyao",
        "lhb_detail_source=exchange",
        f"lhb_switch={LHB_FUYAO_SWITCH_DATE}",
        "range_days_dropped=10:1,3:1",
        "fuyao_only_rows=3",
        "range_reason_rows=1",
        "detail_rows_unparented=2",
    ):
        assert fragment in detail, fragment
    # 本日窗口 [20261019, 20261218] 全在切换日之前 → 不报混合窗口
    assert "statistic_window" not in detail


def test_mixed_statistic_window_is_disclosed(pg_ready):
    """60 日历日重算窗口跨切换日 → 响应 note 与台账 detail 都明确披露混合口径。"""
    date_in_switch_window = "20261221"
    result = fetch_lhb_day(
        date_in_switch_window, lhb_adapters=[_composite()]
    )
    lhb = result["lhb"]
    window = lhb["lhb_disclosure"]["statistic_window"]
    assert window["mixed"] is True
    assert window["start"] == "20261022" and window["end"] == date_in_switch_window
    assert window["switch_date"] == LHB_FUYAO_SWITCH_DATE
    assert "混合窗口" in lhb["note"]
    ledger = _fetch(
        pg_ready,
        "SELECT detail FROM collection_log WHERE section = 'lhb'"
        " ORDER BY id DESC LIMIT 1",
    )
    assert (
        f"statistic_window=mixed(20261022~{date_in_switch_window},"
        f"switch={LHB_FUYAO_SWITCH_DATE})" in ledger[0][0]
    )


def test_in_window_fuyao_failure_is_not_silently_downgraded(pg_ready):
    from qstock_core.domain.errors import FetchError

    fuyao = FakeFuyao(exc=FetchError("fuyao 限流 4001"))
    exchange = FakeExchange()
    result = fetch_lhb_day("20261218", lhb_adapters=[_composite(fuyao, exchange)])
    assert result["lhb"]["status"] == "error"
    assert _fetch(pg_ready, "SELECT COUNT(*) FROM lhb_basic") == [(0,)]
    # 主源失败不换源：不落交易所官方 basic（那会静默把口径换掉）
    assert exchange.calls == []


def test_in_window_exchange_failure_keeps_fuyao_basic_and_reports(pg_ready):
    from qstock_core.domain.errors import FetchError

    exchange = FakeExchange(exc=FetchError("交易所龙虎榜抓取失败"))
    result = fetch_lhb_day("20261218", lhb_adapters=[_composite(None, exchange)])
    lhb = result["lhb"]
    assert lhb["status"] == "ok"
    # 席位明细承载方整体失败：basic 照落，但 partial_error 必须点名 —— 台账
    # `partial_error=` 让该日不算完整（回溯会重取），不会被静默当成完整日
    assert "lhb_stock_detail" in lhb["partial_error"]
    assert lhb["detail_rows"] == 0
    assert lhb["lhb_disclosure"]["detail_rows_unparented"] == 0
    # 没有官方上榜原因可引用 → 4 只各 1 行空串（600719 不再拆 2 行）
    assert _fetch(pg_ready, "SELECT COUNT(*) FROM lhb_basic") == [(4,)]


def test_yyb_tables_unaffected_by_fuyao_basic(pg_ready):
    fetch_lhb_day("20261218", lhb_adapters=[_composite()])
    capital = _fetch(
        pg_ready, "SELECT seat_name, total_amount FROM lhb_yyb_capital"
    )
    most = _fetch(pg_ready, "SELECT seat_name, appear_count FROM lhb_yyb_most")
    assert capital == [("某营业部", pytest.approx(100.0))]
    assert most == [("某营业部", 3)]


def test_statistic_recomputed_from_fuyao_rows(pg_ready):
    fetch_lhb_day("20261218", lhb_adapters=[_composite()])
    stats = _fetch(
        pg_ready,
        "SELECT stock_code, appear_count_3m, buy_amount_3m FROM lhb_stock_statistic"
        " ORDER BY stock_code",
    )
    assert [(s[0], s[1]) for s in stats] == [
        ("000721", 1), ("113712", 1), ("600719", 2), ("688130", 1),
    ]
    by_code = {s[0]: s[2] for s in stats}
    # appear=窗口行数（600719 两条原因各计一次 → 2，与存量多原因行口径一致）
    assert by_code["600719"] == pytest.approx(2 * 123456789.12 / 1e4)


# ---------------------------------------------------------------- 窗口外：交易所官方


def test_out_of_window_uses_exchange_official_only(pg_ready):
    fuyao, exchange = FakeFuyao(), FakeExchange()
    result = fetch_lhb_day(
        "20251219", lhb_adapters=[_composite(fuyao, exchange)]
    )
    lhb = result["lhb"]
    assert fuyao.calls == []  # 窗口外不请求 fuyao
    assert exchange.calls == ["20251219"]
    assert lhb["source"] == "exchange"
    assert lhb["detail_source"] == "exchange"
    rows = _fetch(
        pg_ready,
        "SELECT stock_code, lhb_reason, total_amount FROM lhb_basic"
        " ORDER BY lhb_reason",
    )
    totals = {r[1]: r[2] for r in rows}
    assert set(totals) == {RANGE_REASON, REASON_1, REASON_2}
    # 窗口外仍是交易所官方的 total_amount = buy + sell 口径（存量口径未变）
    assert totals[REASON_1] == pytest.approx(3601.5 + 5168.97)
    assert totals[REASON_2] == pytest.approx(3601.5 + 5168.97)
    assert totals[RANGE_REASON] == pytest.approx(99999.0 + 88888.0)
    assert _fetch(pg_ready, "SELECT COUNT(*) FROM lhb_stock_detail") == [(6,)]
    ledger = _fetch(
        pg_ready,
        "SELECT source, detail FROM collection_log WHERE section = 'lhb'"
        " ORDER BY id DESC LIMIT 5",
    )
    assert ledger[0][0] == "exchange"
    assert "range_days_dropped" not in ledger[0][1]


# ---------------------------------------------------------------- 存量治理


def test_existing_complete_fuyao_day_is_preserved_not_overwritten(pg_ready):
    fetch_lhb_day("20261218", lhb_adapters=[_composite()])
    before = _fetch(
        pg_ready,
        "SELECT stock_code, lhb_reason, buy_amount, total_amount"
        " FROM lhb_basic ORDER BY stock_code, lhb_reason",
    )
    spy_fuyao, spy_exchange = FakeFuyao(), FakeExchange()
    second = fetch_lhb_backfill(
        "20261218", "20261218",
        lhb_adapters=[_composite(spy_fuyao, spy_exchange)],
    )
    assert second["status"] == "ok"
    assert second["results"][0]["preserved"] is True
    # #313/ADR 0027：fuyao 承载的日期不是「交易所官方日」，不得被官方重采覆盖；
    # 完整日直接复用，连上游都不再请求
    assert "preserved_official" not in second["results"][0]["source_detail"]
    # 该日不再被请求（staging 只抓统计前瞻窗口 60 日历日内的日期）
    assert "20261218" not in spy_fuyao.calls
    assert "20261218" not in spy_exchange.calls
    after = _fetch(
        pg_ready,
        "SELECT stock_code, lhb_reason, buy_amount, total_amount"
        " FROM lhb_basic ORDER BY stock_code, lhb_reason",
    )
    assert after == before


def test_official_official_day_outside_window_still_official(pg_ready):
    """窗口外的交易所官方日仍按官方日保留（收窄后的老口径历史不回填不覆盖）。"""
    fetch_lhb_day("20251219", lhb_adapters=[_composite()])
    second = fetch_lhb_backfill("20251219", "20251220", lhb_adapters=[_composite()])
    day = next(r for r in second["results"] if r["trade_date"] == "20251219")
    assert day["preserved"] is True
    assert day["source_detail"].get("preserved_official") is True
