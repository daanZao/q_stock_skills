"""首次使用主路径：轻量 init + qfq 全量初始化 + 90 交易日刷新与覆盖验收。"""

import json

import psycopg2

from qstock_mcp import scheduler
from qstock_mcp.adapters.baostock_adapter import map_qfq_rows
from qstock_mcp.dates import trading_day_window, trading_days_between
from qstock_mcp.qfq_backfill import FIELDS
from fakes import (
    FakeInitAdapter, FakeSwBoardsAdapter, SW_BOARD_LIST, _sw_history_row,
    trading_rows,
)

WINDOW_END = "20261023"
WINDOW_START, _ = trading_day_window(90, end=WINDOW_END)
WINDOW_DAYS = trading_days_between(WINDOW_START, WINDOW_END)
WINDOW = ["--trading-days", "90", "--end", WINDOW_END]


class IndexAdapter:
    name = "tencent"

    def fetch_index_daily(self, index_code, start, end):
        return trading_rows(start, end)


class FakeQfqAdapter:
    name = "baostock"

    def __init__(self, raw_rows_by_code):
        self.raw_rows_by_code = raw_rows_by_code
        self.calls = []

    def fetch_qfq_daily_result(self, stock_code, start, end):
        self.calls.append((stock_code, start, end))
        raw_rows = [
            row for row in self.raw_rows_by_code[stock_code]
            if start <= row[0].replace("-", "") <= end
        ]
        return {
            "fields": list(FIELDS),
            "raw_rows": raw_rows,
            "rows": map_qfq_rows(list(FIELDS), raw_rows),
            "pages": 1,
        }


def _qfq_raw_rows(code):
    bs_code = f"sh.{code}" if code.startswith("6") else f"sz.{code}"
    return [
        [
            f"{day[:4]}-{day[4:6]}-{day[6:]}", bs_code,
            "10", "11", "9", "10", "9.5", "1000", "100000",
            "2", "1.0", "1", "0.5", "0",
        ]
        for day in WINDOW_DAYS
    ]


class SwAdapter(FakeSwBoardsAdapter):
    def fetch_sw_board_history(self, board, start, end):
        self.calls.append("history")
        return [
            dict(
                _sw_history_row(day),
                board_type={1: "industry_l1", 2: "industry_l2"}[board["level"]],
                board_code=board["board_code"],
                board_name=board["board_name"],
            )
            for day in (r["trade_date"] for r in trading_rows(start, end))
        ]


class LhbAdapter:
    name = "exchange"

    def fetch_lhb(self, trade_date):
        return {
            "lhb_basic": [{
                "trade_date": trade_date,
                "stock_code": "600519",
                "stock_name": "贵州茅台",
                "lhb_reason": "日涨幅偏离值达到7%",
                "buy_amount": 200.0,
                "sell_amount": 100.0,
                "net_buy_amount": 100.0,
                "total_amount": 300.0,
            }],
            "lhb_stock_detail": [{
                "trade_date": trade_date, "stock_code": "600519",
                "lhb_reason": "日涨幅偏离值达到7%", "seat_name": "上海席位",
                "seat_code": None, "seat_type": "buy", "amount": 200.0,
                "amount_percent": None, "buy_count_3m": None,
                "sell_count_3m": None, "buy_amount": 200.0,
                "sell_amount": None, "net_buy_amount": None,
            }],
            "lhb_yyb_capital": [{"rank": 1, "seat_name": "历史禁写"}],
            "lhb_yyb_most": [{"rank": 1, "seat_name": "历史禁写"}],
        }


def _run(capsys, argv, **adapters):
    rc = scheduler.main(argv, **adapters)
    return rc, json.loads(capsys.readouterr().out)


def test_first_run_90_trading_day_path(
    pg_test, capsys, monkeypatch, tmp_path
):
    init_adapter = FakeInitAdapter(
        "ifake", index_rows=trading_rows(WINDOW_START, WINDOW_END),
    )
    qfq_adapter = FakeQfqAdapter({
        "600519": _qfq_raw_rows("600519"),
        "000001": _qfq_raw_rows("000001"),
    })
    monkeypatch.setattr(
        "qstock_mcp.qfq_backfill._default_adapter", lambda: qfq_adapter
    )
    monkeypatch.setattr(
        "qstock_mcp.tools_coverage.load_sw_industry_meta_seed",
        lambda: [
            {"industry_code": b["board_code"], "name": b["board_name"], "level": b["level"]}
            for b in SW_BOARD_LIST
        ],
    )

    rc, init = _run(capsys, ["init"], adapters=[init_adapter])
    assert rc == 0 and init["status"] == "ok"
    assert init["parts"]["stock_list"]["rows"] == 2
    assert init["parts"]["market_snapshot"]["rows"] == 2
    assert init["parts"]["index_daily"]["rows"] == 7 * 90

    rc, before = _run(capsys, ["coverage", *WINDOW])
    assert rc == 1
    assert before["summary"]["gaps"] > 0

    report_dir = tmp_path / "qfq-backfill"
    rc, qfq = _run(capsys, [
        "qfq-backfill", "--all", "--start", "20120101", "--end", WINDOW_END,
        "--report-dir", str(report_dir), "--throttle", "0",
    ])
    assert rc == 0 and qfq["status"] == "ok"
    assert qfq["summary"]["committed"] == 2
    assert [call[0] for call in qfq_adapter.calls] == ["000001", "600519"]
    assert (report_dir / "manifest.json").exists()
    assert (report_dir / "summary.json").exists()

    rc, index = _run(capsys, ["index", *WINDOW], index_adapters=[IndexAdapter()])
    assert rc == 0 and len(index["indices"]) == 7

    sw = SwAdapter()
    monkeypatch.setattr(
        "qstock_mcp.adapters.sw_adapter.SwSResearchAdapter", lambda: sw
    )
    rc, boards = _run(capsys, ["backfill", *WINDOW, "--force"])
    assert rc == 0 and boards["failed_boards"] == []

    rc, lhb = _run(
        capsys, ["lhb", *WINDOW, "--force"], lhb_adapters=[LhbAdapter()]
    )
    assert rc == 0 and lhb["failed"] == 0

    rc, after = _run(capsys, ["coverage", *WINDOW, "--adj", "qfq"])
    assert rc == 0, {"summary": after["summary"], "sections": after["sections"]["stock_daily"]}
    assert after["status"] == "ok"
    assert after["summary"]["gaps"] == 0
    assert after["calendar_days"] == 90

    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM stock_daily_qfq")
            assert cur.fetchone()[0] == 2 * 90
            cur.execute(
                "SELECT COUNT(*) FROM stock_daily_qfq"
                " WHERE value_origin='upstream_qfq' AND source='baostock'"
            )
            assert cur.fetchone()[0] == 2 * 90
            cur.execute("SELECT COUNT(*) FROM stock_daily_raw")
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT COUNT(*) FROM stock_qfq_event")
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT COUNT(*) FROM index_daily")
            assert cur.fetchone()[0] == 7 * 90
            cur.execute("SELECT COUNT(*) FROM market_boards")
            assert cur.fetchone()[0] == len(SW_BOARD_LIST) * 90
            cur.execute("SELECT COUNT(*) FROM lhb_basic")
            assert cur.fetchone()[0] == 90
            cur.execute("SELECT COUNT(*) FROM lhb_stock_detail")
            assert cur.fetchone()[0] == 90
            cur.execute("SELECT COUNT(*) FROM lhb_stock_statistic")
            assert cur.fetchone()[0] == 90
            cur.execute("SELECT COUNT(*) FROM lhb_yyb_capital")
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT COUNT(*) FROM lhb_yyb_most")
            assert cur.fetchone()[0] == 0
            cur.execute(
                "DELETE FROM lhb_stock_statistic WHERE trade_date = %s",
                (WINDOW_END,),
            )
        conn.commit()
    finally:
        conn.close()

    rc, incomplete = _run(capsys, ["coverage", *WINDOW, "--adj", "qfq"])
    assert rc == 1
    lhb_day = next(
        row for row in incomplete["sections"]["lhb"]
        if row["trade_date"] == WINDOW_END
    )
    assert lhb_day["basic_rows"] > 0
    assert lhb_day["statistic_rows"] == 0
    assert lhb_day["status"] == "gap"
