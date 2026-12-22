"""#372（spec #354 纠偏）：60 分钟停牌双形态与覆盖/回填完备性判据。

2026-12-22 真实抽样（`docs/research/2026-12-22-baostock-minute-weekly-verify-354.md`）
实测停牌日上游存在「0 行」与「返回 bar（如 4 根全 0 行）」两种形态，因此：
- 有 bar 的交易日必须 4 根标准收盘时刻 bar（不得以价格/成交量非零判存在）；
- 经日线 `tradestatus=0` 确认的停牌日允许 0 行，不计作交易日缺口，并单列披露；
- 非停牌交易日 0 行仍是缺口，停牌日部分 bar 也不豁免。
"""

from datetime import date, timedelta

from qstock_cli.adapters.baostock_adapter import (
    map_minute60_rows,
    minute60_completeness,
)
from qstock_cli.qfq_backfill import validate_qfq_payload
from qstock_cli.tools_coverage import (
    minute60_bar_time_completeness,
    verify_history_coverage,
)

from tests.cli.qfq_workbench import (
    BAR_TIME_SUFFIXES,
    MINUTE60_START,
    minute60_payload,
)

SUFFIXES = ("103000000", "113000000", "140000000", "150000000")
assert tuple(SUFFIXES) == tuple(BAR_TIME_SUFFIXES)


def _bars(day: str, *, zero: bool = False) -> list[dict]:
    close = "0" if zero else "10.5"
    volume = 0 if zero else 1000
    return [
        {
            "trade_date": day,
            "bar_time": day + suffix,
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": volume,
            "amount": 0,
        }
        for suffix in SUFFIXES
    ]


# ------------------------------------------- 纯函数：minute60_completeness

def test_minute60_completeness_suspended_absent_day_is_not_a_gap():
    rows = _bars("20260105")
    expected = ["20260105", "20260106"]

    # 无 suspended_days：既有行为不变（缺日仍是缺口）
    plain = minute60_completeness(rows, expected_days=expected)
    assert plain["complete"] is False
    assert plain["missing_days"] == ["20260106"]
    assert plain["suspended_absent_days"] == []

    # 经日线确认的停牌日 0 行：不计 missing_days，单列披露
    suspended = minute60_completeness(
        rows, expected_days=expected, suspended_days=["20260106"]
    )
    assert suspended["complete"] is True
    assert suspended["missing_days"] == []
    assert suspended["suspended_absent_days"] == ["20260106"]

    # 有 4 根（含全 0）bar 的停牌日照常计为存在，不算 suspended_absent
    with_bars = minute60_completeness(
        rows + _bars("20260106", zero=True),
        expected_days=expected,
        suspended_days=["20260106"],
    )
    assert with_bars["complete"] is True
    assert with_bars["missing_days"] == []
    assert with_bars["suspended_absent_days"] == []

    # 停牌日 4 根但只有 2 根：不豁免
    partial_suspended = minute60_completeness(
        rows + _bars("20260106", zero=True)[:2],
        expected_days=expected,
        suspended_days=["20260106"],
    )
    assert partial_suspended["complete"] is False
    assert partial_suspended["suspended_absent_days"] == []
    assert partial_suspended["missing_bars"] == {
        "20260106": ["140000000", "150000000"],
    }


def test_minute60_completeness_non_suspended_absent_day_still_gap():
    rows = _bars("20260105")
    result = minute60_completeness(
        rows,
        expected_days=["20260105", "20260106", "20260107"],
        suspended_days=["20260106"],
    )
    assert result["complete"] is False
    assert result["missing_days"] == ["20260107"]
    assert result["suspended_absent_days"] == ["20260106"]


# ------------------------------------------- 纯函数：bar_time 完整性

def test_minute60_bar_time_completeness_excludes_confirmed_suspended_no_row():
    day_bars = {
        "20260105": ["20260105" + s for s in SUFFIXES],
        "20260107": ["20260107" + s for s in SUFFIXES],
    }
    calendar = ["20260105", "20260106", "20260107"]

    plain = minute60_bar_time_completeness(day_bars, calendar)
    assert plain["complete"] is False
    assert plain["missing_days"] == ["20260106"]

    result = minute60_bar_time_completeness(
        day_bars, calendar, suspended_days=["20260106"]
    )
    assert result["complete"] is True
    assert result["missing_days"] == []
    assert result["suspended_no_row_days"] == ["20260106"]

    # 停牌日有 bars 但只有 2 根 → 进 incomplete_days，不算 suspended_no_row_days
    partial = dict(day_bars)
    partial["20260106"] = ["20260106" + s for s in SUFFIXES[:2]]
    partial_result = minute60_bar_time_completeness(
        partial, calendar, suspended_days=["20260106"]
    )
    assert partial_result["complete"] is False
    assert partial_result["missing_days"] == []
    assert partial_result["incomplete_days"] == {"20260106": 2}
    assert partial_result["suspended_no_row_days"] == []


# ------------------------------------------- 回填载荷校验

def test_validate_minute60_payload_accepts_232_days_plus_suspension_zero_rows():
    days = [
        (date(2026, 1, 5) + timedelta(days=index)).strftime("%Y-%m-%d")
        for index in range(233)
    ]
    payload = minute60_payload("600519", days)
    assert len(payload["raw_rows"]) == 932
    result = validate_qfq_payload(
        stock_code="600519",
        start=MINUTE60_START,
        end="20261221",
        source="baostock",
        fields=payload["fields"],
        raw_rows=payload["raw_rows"],
        mapped_rows=payload["rows"],
        pages=payload["pages"],
        frequency="60",
    )
    assert result["ok"] is True, result
    assert result["completeness"] == "complete"
    assert result["count"] == 932
    assert result["bar_completeness"]["complete"] is True
    assert result["bar_completeness"]["days"] == {
        day.replace("-", ""): 4 for day in days
    }


def test_validate_minute60_payload_rejects_partial_and_wrong_suffix_days():
    days = [
        (date(2026, 1, 5) + timedelta(days=index)).strftime("%Y-%m-%d")
        for index in range(4)
    ]
    payload = minute60_payload("600519", days)
    fields = payload["fields"]

    # 某日少 1 根（3 根）
    raw_partial = payload["raw_rows"][:-1]
    partial = validate_qfq_payload(
        stock_code="600519",
        start=MINUTE60_START,
        end="20261221",
        source="baostock",
        fields=fields,
        raw_rows=raw_partial,
        mapped_rows=map_minute60_rows(fields, raw_partial),
        pages=1,
        frequency="60",
    )
    assert partial["ok"] is False
    assert partial["completeness"] == "unverified"
    assert partial["error_kind"] == "completeness_unverified"
    assert partial["bar_completeness"]["complete"] is False

    # 某日 4 根错误 bar 时刻
    raw_wrong = [list(row) for row in payload["raw_rows"]]
    for row in raw_wrong[:4]:
        row[1] = row[0].replace("-", "") + "093000000"
    wrong = validate_qfq_payload(
        stock_code="600519",
        start=MINUTE60_START,
        end="20261221",
        source="baostock",
        fields=fields,
        raw_rows=raw_wrong,
        mapped_rows=map_minute60_rows(fields, raw_wrong),
        pages=1,
        frequency="60",
    )
    assert wrong["ok"] is False
    assert wrong["completeness"] == "unverified"
    assert wrong["bar_completeness"]["complete"] is False
    assert wrong["bar_completeness"]["unexpected_bars"]


# ------------------------------------------- 覆盖核验（真实 PG 测试库）

def _seed_daily_qfq(dsn, code: str, rows: list[tuple[str, int]]) -> None:
    import psycopg2

    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            for day, tradestatus in rows:
                cur.execute(
                    "INSERT INTO stock_daily_qfq (stock_code, trade_date,"
                    " open, high, low, close, preclose, volume, amount,"
                    " adjustflag, turnover_rate, tradestatus, change_percent,"
                    " is_st, source, value_origin, qfq_anchor_date,"
                    " adjustment_status)"
                    " VALUES (%s,%s,10,10,10,10,10,100,100,2,1,%s,0,0,"
                    " 'baostock','upstream_qfq','20260105',NULL)"
                    " ON CONFLICT (stock_code, trade_date) DO NOTHING",
                    (code, day, tradestatus),
                )
        conn.commit()
    finally:
        conn.close()


def _upsert_stock(dsn, code: str) -> None:
    import psycopg2

    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO stock_list (stock_code, stock_name, source)"
                " VALUES (%s,'测试股','fake')"
                " ON CONFLICT (stock_code) DO NOTHING",
                (code,),
            )
        conn.commit()
    finally:
        conn.close()


def _seed_minute60(dsn, code: str, day_counts: dict[str, int]) -> None:
    import psycopg2

    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            for day, count in day_counts.items():
                for suffix in SUFFIXES[:count]:
                    cur.execute(
                        "INSERT INTO stock_minute60_qfq (stock_code, trade_date,"
                        " bar_time, open, high, low, close, preclose, volume,"
                        " amount, adjustflag, source, value_origin)"
                        " VALUES (%s,%s,%s,0,0,0,0,NULL,0,0,2,'baostock',"
                        " 'raw_identity')"
                        " ON CONFLICT (stock_code, trade_date, bar_time)"
                        " DO NOTHING",
                        (code, day, day + suffix),
                    )
        conn.commit()
    finally:
        conn.close()


def _delete_minute60_day(dsn, code: str, day: str) -> None:
    import psycopg2

    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM stock_minute60_qfq"
                " WHERE stock_code=%s AND trade_date=%s",
                (code, day),
            )
        conn.commit()
    finally:
        conn.close()


def test_minute60_coverage_discloses_confirmed_suspension_no_row_day(pg_test):
    code = "600519"
    _upsert_stock(pg_test, code)
    _seed_daily_qfq(
        pg_test, code,
        [("20260427", 1), ("20260428", 0), ("20260429", 1)],
    )
    _seed_minute60(pg_test, code, {"20260427": 4, "20260429": 4})

    result = verify_history_coverage(
        "20260427", "20260429", sections=["stock_minute60"]
    )
    assert result["status"] == "ok", result
    entry = result["sections"]["stock_minute60"][0]
    assert entry["status"] == "ok"
    assert entry["coverage"] == "complete"
    assert entry["missing_days"] == []
    assert entry["suspended_no_row_days"] == ["20260428"]
    assert entry["incomplete_days"] == {}

    # 非停牌交易日 0 行 → 仍是缺口
    _seed_daily_qfq(
        pg_test, code,
        [("20260427", 1), ("20260428", 0), ("20260429", 1)],
    )
    _delete_minute60_day(pg_test, code, "20260429")
    gap = verify_history_coverage(
        "20260427", "20260429", sections=["stock_minute60"]
    )
    gap_entry = gap["sections"]["stock_minute60"][0]
    assert gap["status"] == "error"
    assert gap_entry["status"] == "gap"
    assert gap_entry["coverage"] == "partial"
    assert gap_entry["missing_days"] == ["20260429"]
    assert gap_entry["suspended_no_row_days"] == ["20260428"]

    # 非停牌交易日部分 bar → incomplete，仍 gap
    _seed_minute60(pg_test, code, {"20260429": 2})
    partial = verify_history_coverage(
        "20260427", "20260429", sections=["stock_minute60"]
    )
    partial_entry = partial["sections"]["stock_minute60"][0]
    assert partial["status"] == "error"
    assert partial_entry["status"] == "gap"
    assert partial_entry["missing_days"] == []
    assert partial_entry["incomplete_days"] == {"20260429": 2}

    # 停牌日部分 bar 不豁免
    _seed_minute60(pg_test, code, {"20260428": 2, "20260429": 4})
    suspended_partial = verify_history_coverage(
        "20260427", "20260429", sections=["stock_minute60"]
    )
    sp_entry = suspended_partial["sections"]["stock_minute60"][0]
    assert suspended_partial["status"] == "error"
    assert sp_entry["status"] == "gap"
    assert sp_entry["suspended_no_row_days"] == []
    assert sp_entry["incomplete_days"] == {"20260428": 2}
