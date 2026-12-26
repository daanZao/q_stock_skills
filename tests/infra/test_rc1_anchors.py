import json
from tests.support.fixtures import REPO_ROOT


ROOT = REPO_ROOT
ANCHOR = ROOT / "docs" / "contracts" / "qstock-rc1-database-anchor.json"
EXPECTED_KEYS = {
    "abnormal_monitor": ["thscode", "monitor_start_date", "monitor_type"],
    "auction_opportunity": ["trade_date", "thscode", "warn_type", "warn_timestamp"],
    "auction_snapshot": ["trade_date", "thscode"],
    "balance_sheet": ["thscode", "report_period", "report_type"],
    "cash_flow_statement": ["thscode", "report_period", "report_type"],
    "collection_log": ["id"],
    "conclusions": ["subject_type", "subject_code", "trade_date", "conclusion_type"],
    "consensus_forecast": ["stock_code", "as_of_date", "target_fiscal_year"],
    "hot_pool": ["snap_date", "list_type", "stock_code"],
    "income_statement": ["thscode", "report_period", "report_type"],
    "index_daily": ["index_code", "trade_date"],
    "index_minute60": ["index_code", "trade_date", "bar_time"],
    "ipo_calendar": ["market", "thscode", "subscription_date"],
    "lhb_basic": ["trade_date", "stock_code", "lhb_reason"],
    "lhb_stock_detail": ["id"],
    "lhb_stock_statistic": ["trade_date", "stock_code"],
    "lhb_yyb_capital": ["trade_date", "seat_name"],
    "lhb_yyb_most": ["trade_date", "seat_name"],
    "market_boards": ["trade_date", "board_type", "board_name"],
    "market_indices": ["trade_date", "index_code"],
    "market_snapshot": ["trade_date", "stock_code"],
    "news_items": ["news_code", "subject_type", "subject_code"],
    "overseas_daily": ["instrument_code", "trade_date"],
    "qfq_backfill_commit": ["run_id", "stock_code", "frequency"],
    "stock_daily_qfq": ["stock_code", "trade_date"],
    "stock_daily_raw": ["stock_code", "trade_date"],
    "stock_list": ["stock_code"],
    "stock_minute60_qfq": ["stock_code", "trade_date", "bar_time"],
    "stock_minute60_raw": ["stock_code", "trade_date", "bar_time"],
    "stock_notice": ["thscode", "seq"],
    "stock_notice_cursor": ["thscode"],
    "stock_notice_pool": ["pool_date", "stock_code"],
    "stock_qfq_event": ["stock_code", "ex_date"],
    "stock_weekly_qfq": ["stock_code", "trade_date"],
    "stock_fund_flow": ["trade_date", "stock_code"],
    "strong_stocks": ["trade_date", "stock_code"],
    "sw_board_valuation": ["trade_date", "board_code"],
    "sw_industry_class": ["source_system", "stock_code", "board_code", "effective_date"],
    "sw_industry_meta": ["industry_code"],
    "zt_pool": ["trade_date", "pool_type", "stock_code"],
}


def test_rc1_database_anchor_contains_schema_samples_and_queries() -> None:
    anchor = json.loads(ANCHOR.read_text(encoding="utf-8"))

    assert anchor["baseline"] == "0.1.0rc1"
    assert anchor["seed"] == 221
    assert anchor["upstream_requests"] == 0
    assert set(anchor["tables"]) == set(EXPECTED_KEYS)
    sampled_rows = 0
    for name, table in anchor["tables"].items():
        assert table["key_columns"] == EXPECTED_KEYS[name]
        assert table["schema"]["columns"]
        assert len(table["samples"]) == min(table["rows"], 20)
        for sample in table["samples"]:
            assert set(sample["key"]) == set(table["key_columns"])
            assert len(sample["row_hash"]) == 64
        sampled_rows += len(table["samples"])
    assert sampled_rows == 360
    assert len(anchor["mcp_queries"]) == 8
    assert all(call["status"] == "ok" for call in anchor["mcp_queries"])
