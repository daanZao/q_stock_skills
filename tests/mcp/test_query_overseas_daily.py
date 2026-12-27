"""query_overseas_daily 接缝测试（issue #440，Spec #431 T6，ADR 0038）。

契约：只读 `overseas_daily`，只经 `MCP_PG_DSN`；不触发上游、不需要 baostock 租约、
不写库、不执行 DDL。`codes` 缺省全部 23 只固定白名单，非白名单报错（不静默过滤）；
`start_date`/`end_date` 闭区间（yyyymmdd 或 yyyy-mm-dd），`limit` 缺省 200、上限 1000。
行按 `instrument_code, trade_date` 升序返回原始字段；返回 `latest_trade_date`、
`is_latest_expected`、`lag_note` 保守披露——官方美股节假日/提前收盘日历未完整接入，
旧行不得被说成「昨夜新收盘」。
"""

from datetime import datetime, timezone

import psycopg2
import pytest

from qstock_core.domain.overseas import OVERSEAS_ASSET_TYPES, OVERSEAS_CODES
from qstock_core.read_model.overseas import (
    DEFAULT_OVERSEAS_LIMIT,
    MAX_OVERSEAS_LIMIT,
    query_overseas_daily,
)
from qstock_core.read_model.repository import (
    select_overseas_daily_rows,
    select_overseas_latest_trade_date,
)
from qstock_mcp import server
from tests.support.pg import ensure_schema, reset_test_schema

ROW_FIELDS = {
    "instrument_code",
    "asset_type",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "change_percent",
    "volume",
    "amount",
    "quote_time",
    "source",
    "fetch_method",
    "fetched_at",
}

FETCHED_AT = datetime(2026, 12, 23, 22, 0, tzinfo=timezone.utc)
QUOTE_TIME = datetime(2026, 12, 23, 21, 0, tzinfo=timezone.utc)  # 16:00 EST
# 2026-12-23（周三）17:00 EST，已过常规收盘 16:00 ET
NOW_NORMAL = datetime(2026, 12, 23, 22, 0, tzinfo=timezone.utc)
# 2026-12-20（周日）09:00 EST → 周末休市
NOW_SUNDAY = datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)
# 2026-12-24（周四）14:00 EST → 早于常规收盘 16:00 ET（提前收盘边界）
NOW_EARLY_CLOSE_DAY = datetime(2026, 12, 24, 19, 0, tzinfo=timezone.utc)
# 2026-12-25（周五）17:00 EST → 库内停在 12-23（可能是美股节假日休市或滞后）
NOW_HOLIDAY_OR_LAG = datetime(2026, 12, 25, 22, 0, tzinfo=timezone.utc)
# 2027-01-05（周二）17:00 EST → 旧数据
NOW_OLD_DATA = datetime(2027, 1, 5, 22, 0, tzinfo=timezone.utc)
# 2026-12-24（周四）17:00 EST → 已过常规收盘
NOW_AFTER_CLOSE_1224 = datetime(2026, 12, 24, 22, 0, tzinfo=timezone.utc)


def _insert(
    conn,
    code: str,
    trade_date: str,
    *,
    quote: bool = False,
    open_: float = 140.0,
    high: float = 143.0,
    low: float = 139.0,
    close: float = 141.5,
    pre_close: float = 139.0,
    change_percent: float = 1.8,
    volume: int | None = 1000,
    amount: float | None = 12.34,
    quote_time: datetime | None = None,
    fetched_at: datetime | None = None,
) -> None:
    asset_type = OVERSEAS_ASSET_TYPES[code]
    if asset_type == "index":
        volume = None
        amount = None
    if quote:
        fetch_method = "quote"
        qt = quote_time or QUOTE_TIME
        pc = pre_close
        cp = change_percent
    else:
        fetch_method = "daily_k"
        qt = None
        pc = None
        cp = None
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO overseas_daily (instrument_code, asset_type, trade_date,"
            " open, high, low, close, pre_close, change_percent, volume, amount,"
            " quote_time, source, fetch_method, fetched_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'sina', %s, %s)",
            (
                code,
                asset_type,
                trade_date,
                open_,
                high,
                low,
                close,
                pc,
                cp,
                volume,
                amount,
                qt,
                fetch_method,
                fetched_at or FETCHED_AT,
            ),
        )


def _connect(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    return conn


def _seed_all_codes_day(conn, trade_date: str, *, quote: bool = False) -> None:
    for code in OVERSEAS_CODES:
        _insert(conn, code, trade_date, quote=quote)


# ------------------------------------------------------- repository 只读基础


def test_select_rows_filters_by_codes_and_orders_ascending(pg_test):
    conn = _connect(pg_test)
    _insert(conn, "NVDA", "20261222")
    _insert(conn, "NVDA", "20261223")
    _insert(conn, "SOX", "20261223")
    _insert(conn, "AMD", "20261221")
    conn.commit()
    rows = select_overseas_daily_rows(conn, ["NVDA", "SOX"])
    assert [(r["instrument_code"], r["trade_date"]) for r in rows] == [
        ("NVDA", "20261222"),
        ("NVDA", "20261223"),
        ("SOX", "20261223"),
    ]
    conn.close()


def test_select_rows_limit_keeps_latest_window_then_sorts(pg_test):
    conn = _connect(pg_test)
    _insert(conn, "NVDA", "20261222")
    _insert(conn, "NVDA", "20261223")
    _insert(conn, "SOX", "20261224")
    conn.commit()
    rows = select_overseas_daily_rows(conn, ["NVDA", "SOX"], limit=2)
    # 取最近 2 行（SOX 20261224 / NVDA 20261223），再按 instrument_code, trade_date 升序
    assert [(r["instrument_code"], r["trade_date"]) for r in rows] == [
        ("NVDA", "20261223"),
        ("SOX", "20261224"),
    ]
    conn.close()


def test_select_latest_trade_date_respects_codes_and_range(pg_test):
    conn = _connect(pg_test)
    _insert(conn, "NVDA", "20261222")
    _insert(conn, "NVDA", "20261223")
    _insert(conn, "SOX", "20261224")
    conn.commit()
    assert select_overseas_latest_trade_date(conn, ["NVDA"]) == "20261223"
    assert (
        select_overseas_latest_trade_date(
            conn, ["NVDA"], start="20261218", end="20261222"
        )
        == "20261222"
    )
    assert select_overseas_latest_trade_date(conn, ["AMD"]) is None
    conn.close()


# ------------------------------------------------------- 默认 23 只 / 字段 / 排序


def test_query_default_returns_all_23_codes_fields_and_ordering(pg_test):
    conn = _connect(pg_test)
    _seed_all_codes_day(conn, "20261223")
    # 再加一个较早日期，验证按 instrument_code, trade_date 升序
    _insert(conn, "NVDA", "20261222", quote=True)
    conn.commit()
    conn.close()

    out = query_overseas_daily(now=NOW_NORMAL)

    assert out["status"] == "ok"
    assert out["tool"] == "query_overseas_daily"
    assert out["params"] == {
        "codes": None,
        "start_date": None,
        "end_date": None,
        "limit": DEFAULT_OVERSEAS_LIMIT,
    }
    assert out["count"] == 24
    assert out["amount_unit"] == "万美元"
    assert out["volume_unit"] == "股"
    assert "不换算人民币" in out["price_basis"]
    assert {r["instrument_code"] for r in out["rows"]} == set(OVERSEAS_CODES)
    keys = [(r["instrument_code"], r["trade_date"]) for r in out["rows"]]
    assert keys == sorted(keys)
    for row in out["rows"]:
        assert set(row) == ROW_FIELDS
        assert row["asset_type"] == OVERSEAS_ASSET_TYPES[row["instrument_code"]]
        assert row["source"] == "sina"
        assert isinstance(row["fetched_at"], str)
        assert row["fetched_at"].startswith("2026-12-23T22:00:00")
    nvda_latest = next(
        r for r in out["rows"]
        if r["instrument_code"] == "NVDA" and r["trade_date"] == "20261223"
    )
    assert nvda_latest["fetch_method"] == "daily_k"
    assert nvda_latest["pre_close"] is None
    assert nvda_latest["change_percent"] is None
    assert nvda_latest["quote_time"] is None
    assert nvda_latest["open"] == 140.0
    assert nvda_latest["close"] == 141.5
    assert nvda_latest["volume"] == 1000
    assert nvda_latest["amount"] == 12.34

    sox = next(r for r in out["rows"] if r["instrument_code"] == "SOX")
    assert sox["asset_type"] == "index"
    assert sox["volume"] is None and sox["amount"] is None

    assert out["latest_trade_date"] == "20261223"
    assert out["is_latest_expected"] is True
    assert isinstance(out["lag_note"], str) and out["lag_note"]
    assert out["date_basis"]["regular_close_et"] == "16:00"
    assert out["date_basis"]["holiday_calendar_integrated"] is False
    assert out["date_basis"]["early_close_calendar_integrated"] is False


def test_query_quote_row_returns_official_fields_and_quote_time_utc(pg_test):
    conn = _connect(pg_test)
    _insert(
        conn,
        "NVDA",
        "20261223",
        quote=True,
        pre_close=138.42,
        change_percent=1.73,
        quote_time=QUOTE_TIME,
    )
    conn.commit()
    conn.close()

    out = query_overseas_daily(codes=["NVDA"], now=NOW_NORMAL)

    assert out["status"] == "ok"
    row = out["rows"][0]
    assert row["fetch_method"] == "quote"
    assert row["pre_close"] == 138.42
    assert row["change_percent"] == 1.73
    assert row["quote_time"] == "2026-12-23T21:00:00+00:00"


# ------------------------------------------------------- codes / 日期 / limit 过滤与参数错误


def test_query_codes_subset_normalizes_case_and_dedupes(pg_test):
    conn = _connect(pg_test)
    _insert(conn, "SOX", "20261223")
    _insert(conn, "NVDA", "20261223")
    _insert(conn, "AMD", "20261223")
    conn.commit()
    conn.close()

    out = query_overseas_daily(codes=["nvda", "SOX", "NVDA"], now=NOW_NORMAL)

    assert out["status"] == "ok"
    assert out["params"]["codes"] == ["nvda", "SOX", "NVDA"]
    assert [r["instrument_code"] for r in out["rows"]] == ["NVDA", "SOX"]
    assert out["count"] == 2


@pytest.mark.parametrize(
    "codes",
    [["NDX"], ["gb_hxc"], ["gb_$hxc"], ["NVDA", "aapl.us"], [], ["  "]],
)
def test_query_rejects_non_whitelist_or_empty_codes_without_connect(
    monkeypatch, codes
):
    def _forbid_connect(*args, **kwargs):
        raise AssertionError("参数错误必须在连库前返回")

    monkeypatch.setattr(psycopg2, "connect", _forbid_connect)
    out = query_overseas_daily(codes=codes, now=NOW_NORMAL)

    assert out["status"] == "error"
    assert out["tool"] == "query_overseas_daily"
    assert out["params"] == {
        "codes": codes,
        "start_date": None,
        "end_date": None,
        "limit": DEFAULT_OVERSEAS_LIMIT,
    }
    assert "error" in out


def test_query_date_range_inclusive_and_accepts_dash_format(pg_test):
    conn = _connect(pg_test)
    for day in ("20261218", "20261221", "20261222", "20261223"):
        _insert(conn, "NVDA", day)
    conn.commit()
    conn.close()

    out = query_overseas_daily(
        codes=["NVDA"], start_date="2026-12-21", end_date="20261222", now=NOW_NORMAL
    )

    assert out["status"] == "ok"
    assert [r["trade_date"] for r in out["rows"]] == ["20261221", "20261222"]
    assert out["range"] == {"start": "20261221", "end": "20261222"}
    assert out["latest_trade_date"] == "20261222"


def test_query_rejects_bad_date_range_or_bad_limit_without_connect(monkeypatch):
    def _forbid_connect(*args, **kwargs):
        raise AssertionError("参数错误必须在连库前返回")

    monkeypatch.setattr(psycopg2, "connect", _forbid_connect)
    cases = [
        {"start_date": "2026-13-45"},
        {"end_date": "bad"},
        {"start_date": "20261223", "end_date": "20261222"},
        {"limit": 0},
        {"limit": -1},
        {"limit": True},
        {"limit": "200"},
        {"limit": MAX_OVERSEAS_LIMIT + 1},
        {"codes": "NVDA,NDX"},
    ]
    for kwargs in cases:
        out = query_overseas_daily(now=NOW_NORMAL, **kwargs)
        assert out["status"] == "error", kwargs
        assert out["tool"] == "query_overseas_daily"
        assert "error" in out


def test_query_limit_returns_latest_rows_then_sorted(pg_test):
    conn = _connect(pg_test)
    for day in ("20261218", "20261221", "20261222", "20261223"):
        _insert(conn, "NVDA", day)
    conn.commit()
    conn.close()

    out = query_overseas_daily(limit=2, now=NOW_NORMAL)

    assert out["status"] == "ok"
    assert out["count"] == 2
    assert [(r["instrument_code"], r["trade_date"]) for r in out["rows"]] == [
        ("NVDA", "20261222"),
        ("NVDA", "20261223"),
    ]
    # limit 只截断返回行，不改变库内最新交易日元数据
    assert out["latest_trade_date"] == "20261223"


def test_query_empty_result_is_count_zero_not_error(pg_test):
    conn = _connect(pg_test)
    ensure_schema(conn)
    conn.close()

    out = query_overseas_daily(now=NOW_NORMAL)

    assert out["status"] == "ok"
    assert out["count"] == 0
    assert out["rows"] == []
    assert out["latest_trade_date"] is None
    assert out["is_latest_expected"] is None
    assert "无" in out["lag_note"]


def test_query_filter_no_match_is_count_zero_not_error(pg_test):
    conn = _connect(pg_test)
    _insert(conn, "NVDA", "20261223")
    conn.commit()
    conn.close()

    out = query_overseas_daily(
        codes=["NVDA"], start_date="20261201", end_date="20261202", now=NOW_NORMAL
    )

    assert out["status"] == "ok"
    assert out["count"] == 0
    assert out["rows"] == []
    assert out["latest_trade_date"] is None
    assert out["is_latest_expected"] is None


# ------------------------------------------------------- 日期元信息保守披露


def test_metadata_weekend_suspension_discloses_last_friday_not_last_night(pg_test):
    conn = _connect(pg_test)
    _insert(conn, "NVDA", "20261218")
    conn.commit()
    conn.close()

    out = query_overseas_daily(codes=["NVDA"], now=NOW_SUNDAY)

    assert out["status"] == "ok"
    assert out["latest_trade_date"] == "20261218"
    assert out["is_latest_expected"] is True
    assert "周末" in out["lag_note"] and "休市" in out["lag_note"]
    assert out["date_basis"]["ny_date"] == "20261220"


def test_metadata_holiday_or_lag_returns_null_and_never_claims_latest(pg_test):
    conn = _connect(pg_test)
    _insert(conn, "NVDA", "20261223")
    conn.commit()
    conn.close()

    out = query_overseas_daily(codes=["NVDA"], now=NOW_HOLIDAY_OR_LAG)

    assert out["latest_trade_date"] == "20261223"
    assert out["is_latest_expected"] is None
    assert "待确认" in out["lag_note"]
    assert "节假日" in out["lag_note"]
    assert "不将 20261223 视为" in out["lag_note"] or "不视为" in out["lag_note"]
    assert out["date_basis"]["holiday_calendar_integrated"] is False


def test_metadata_early_close_before_regular_close_is_pending_not_latest(pg_test):
    conn = _connect(pg_test)
    _insert(
        conn,
        "NVDA",
        "20261224",
        quote=True,
        quote_time=datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc),  # 13:00 EST
    )
    conn.commit()
    conn.close()

    out = query_overseas_daily(codes=["NVDA"], now=NOW_EARLY_CLOSE_DAY)

    assert out["latest_trade_date"] == "20261224"
    assert out["is_latest_expected"] is None
    assert "16:00" in out["lag_note"]
    assert "提前收盘" in out["lag_note"]
    assert "待确认" in out["lag_note"] or "不判定" in out["lag_note"]
    # 原始 quote_time 保持上游实际时刻（13:00 EST → 18:00 UTC），不硬编码 16:00
    assert out["rows"][0]["quote_time"] == "2026-12-24T18:00:00+00:00"


def test_metadata_previous_day_before_regular_close_flags_early_close_boundary(
    pg_test,
):
    conn = _connect(pg_test)
    _insert(conn, "NVDA", "20261223")
    conn.commit()
    conn.close()

    out = query_overseas_daily(codes=["NVDA"], now=NOW_EARLY_CLOSE_DAY)

    assert out["latest_trade_date"] == "20261223"
    assert out["is_latest_expected"] is None
    assert "提前收盘" in out["lag_note"]
    assert "16:00" in out["lag_note"]


def test_metadata_after_regular_close_same_day_is_latest_even_if_early_close(
    pg_test,
):
    conn = _connect(pg_test)
    _insert(
        conn,
        "NVDA",
        "20261224",
        quote=True,
        quote_time=datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc),
    )
    conn.commit()
    conn.close()

    out = query_overseas_daily(codes=["NVDA"], now=NOW_AFTER_CLOSE_1224)

    assert out["latest_trade_date"] == "20261224"
    assert out["is_latest_expected"] is True
    assert "quote_time" in out["lag_note"]


def test_metadata_old_data_is_null_conservative_and_not_last_night(pg_test):
    conn = _connect(pg_test)
    _insert(conn, "NVDA", "20261223")
    conn.commit()
    conn.close()

    out = query_overseas_daily(codes=["NVDA"], now=NOW_OLD_DATA)

    assert out["latest_trade_date"] == "20261223"
    assert out["is_latest_expected"] is None
    assert "20261223" in out["lag_note"]
    assert "待确认" in out["lag_note"]
    assert "不视为" in out["lag_note"] or "不将" in out["lag_note"]
    assert "昨夜新收盘" in out["lag_note"]


def test_metadata_subset_older_than_other_whitelist_code_is_false(pg_test):
    conn = _connect(pg_test)
    _insert(conn, "NVDA", "20261223")
    _insert(conn, "SOX", "20261224")
    conn.commit()
    conn.close()

    out = query_overseas_daily(codes=["NVDA"], now=NOW_AFTER_CLOSE_1224)

    assert out["latest_trade_date"] == "20261223"
    assert out["is_latest_expected"] is False
    assert "20261224" in out["lag_note"]
    assert "滞后" in out["lag_note"] or "不是最新" in out["lag_note"]
    assert out["date_basis"]["global_latest_trade_date"] == "20261224"


# ------------------------------------------------------- MCP 边界：DSN / 只读 / 零上游


def test_server_query_overseas_daily_missing_dsn_error_echoes_params(monkeypatch):
    monkeypatch.delenv("MCP_PG_DSN", raising=False)
    monkeypatch.setenv(
        "PG_DSN", "postgresql://127.0.0.1:1/pg_dsn_should_not_be_used"
    )

    out = server.query_overseas_daily()

    assert set(out) == {"status", "tool", "params", "error"}
    assert out["status"] == "error"
    assert out["tool"] == "query_overseas_daily"
    assert out["params"] == {
        "codes": None,
        "start_date": None,
        "end_date": None,
        "limit": DEFAULT_OVERSEAS_LIMIT,
    }
    assert "MCP_PG_DSN" in out["error"]


def test_query_read_is_offline_and_does_not_ensure_schema(pg_test, monkeypatch):
    conn = _connect(pg_test)
    _insert(conn, "NVDA", "20261223")
    conn.commit()
    conn.close()

    def _forbid(*args, **kwargs):
        raise AssertionError("query_overseas_daily 不得触发上游请求")

    monkeypatch.setattr("urllib.request.urlopen", _forbid)
    monkeypatch.setattr("http.client.HTTPConnection.connect", _forbid)
    out = server.query_overseas_daily(codes=["NVDA"])
    assert out["status"] == "ok"
    assert out["count"] == 1

    # 空 schema 下不执行 DDL/ensure_schema，只报查询错误且不建表
    reset_test_schema(pg_test)
    out_empty = query_overseas_daily(now=NOW_NORMAL)
    assert out_empty["status"] == "error"
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            )
            assert cur.fetchall() == []
    finally:
        conn.close()
