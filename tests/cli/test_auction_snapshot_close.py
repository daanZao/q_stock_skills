"""集合竞价快照纳入 close 每日批（issue #340，Spec #309 簇 B 行 B1 续）。

覆盖：`close` 的 `auction_snapshot` 段（池 = 当日 `zt_pool` 三池 ∪ 当日成交额前 75，
**不含指数**）落行 + 台账一行 + 缺源披露；池并集去重与 ≤100 分批；非法代码
`unmapped` 不伪造；**全源无池**落 error（零请求零落行）；历史日期 `close --date`
被实时防线拒收（`REALTIME_SECTIONS` 登记断言、零请求零落库）；`auction-snapshot
--pool` CLI 与 close 段同一份池定义；`--pool` 与 `--codes`/`--all-market` 互斥。

fake 上游（`FakeBoardAdapter.fetch_auction_snapshot`，离线）不触网；落库断言打真实 PG。
时点门（`tools_auction._local_now` / `is_trading_day`）在用例内钉死，不读墙钟。
"""

import json
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest

from qstock_cli import scheduler, tools_auction, tools_board
from qstock_cli.adapters import fuyao_adapter
from qstock_cli.auction_pool import compute_auction_pool
from qstock_cli.ddl import ensure_schema
from qstock_core.read_model.ledger import select_collection_log
from qstock_core.utils.dates import today_str
from tests.support.fakes import FakeBoardAdapter

TZ8 = timezone(timedelta(hours=8))
TODAY = today_str()
# 交易日 15:30（close 实际执行时刻）：09:25 定盘点之后
NOW_CLOSE = datetime.now(TZ8).replace(hour=15, minute=30, second=0, microsecond=0)
HISTORICAL_DAY = "20260105"


@pytest.fixture(autouse=True)
def _gate_open(monkeypatch):
    """时点门固定为「今日 15:30 交易日」（门自身语义见 test_auction_snapshot_cli）。"""
    monkeypatch.setattr(tools_auction, "_local_now", lambda: NOW_CLOSE)
    monkeypatch.setattr(tools_auction, "is_trading_day", lambda day: True)


def _init(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()


@pytest.fixture
def pg_ready(pg_test):
    _init(pg_test)
    return pg_test


def _run(capsys, argv, adapters=None):
    rc = scheduler.main(argv, adapters=adapters)
    return rc, json.loads(capsys.readouterr().out)


def _seed_zt_pool(pg_test, trade_date, codes) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO zt_pool (trade_date, pool_type, stock_code, stock_name)"
                " VALUES (%s, %s, %s, %s)",
                [(trade_date, pool, code, f"票{code}") for pool, code in codes],
            )
        conn.commit()
    finally:
        conn.close()


def _seed_amount(pg_test, trade_date, codes) -> None:
    """按给定顺序写入 stock_daily_qfq（amount 递减 → 名次与给定顺序一致）。"""
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO stock_daily_qfq"
                " (stock_code, trade_date, source, value_origin, amount)"
                " VALUES (%s, %s, 'baostock', 'raw_identity', %s)",
                [
                    (code, trade_date, 1000.0 - index)
                    for index, code in enumerate(codes)
                ],
            )
        conn.commit()
    finally:
        conn.close()


def _auction_rows(pg_test, trade_date=TODAY) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT thscode, trade_date, source, auction_price, ticker"
                " FROM auction_snapshot WHERE trade_date = %s ORDER BY thscode",
                (trade_date,),
            )
            return [
                {
                    "thscode": row[0],
                    "trade_date": row[1],
                    "source": row[2],
                    "auction_price": row[3],
                    "ticker": row[4],
                }
                for row in cur.fetchall()
            ]
    finally:
        conn.close()


def _ledger(pg_test, section="auction_snapshot"):
    conn = psycopg2.connect(pg_test)
    try:
        return select_collection_log(conn, section=section, limit=20)
    finally:
        conn.close()


class TestCloseSectionAuctionSnapshot:
    def test_zt_pool_only_pool_lands_rows_and_discloses_missing_source(
        self, pg_ready, capsys
    ):
        """缺源按已有源建池照落：amount_top75 为空 → 披露，不阻断。"""
        _seed_zt_pool(
            pg_ready,
            TODAY,
            [("zt", "600519"), ("dt", "000001"), ("zb", "300750")],
        )
        fake = FakeBoardAdapter("fake")
        rc, out = _run(
            capsys, ["close", "--sections", "auction_snapshot"], adapters=[fake]
        )
        assert rc == 0
        assert out["status"] == "ok"
        assert out["failed_sections"] == []
        sec = out["sections"]["auction_snapshot"]
        assert sec["status"] == "ok"
        assert sec["rows"] == 3
        assert sec["pool"]["size"] == 3
        assert sec["pool"]["composition"] == {"zt_pool": 3, "amount_top75": 0}
        assert "amount_top75" in sec["pool"]["missing_sources"]
        assert "zt_pool" not in sec["pool"]["missing_sources"]
        assert sec["batches"] == {"total": 1, "ok": 1, "stopped_at": None}
        rows = _auction_rows(pg_ready)
        assert [r["thscode"] for r in rows] == [
            "000001.SZ", "300750.SZ", "600519.SH",
        ]
        assert all(r["source"] == "fake" for r in rows)
        assert all(r["auction_price"] == 10.0 for r in rows)
        ledger = _ledger(pg_ready)
        assert len(ledger) == 1
        assert ledger[0]["trade_date"] == TODAY
        assert ledger[0]["status"] == "ok"
        assert ledger[0]["rows"] == 3
        assert ledger[0]["source"] == "fake"
        assert "pool=3(zt_pool=3,amount_top75=0)" in ledger[0]["detail"]
        assert "missing_sources=amount_top75" in ledger[0]["detail"]

    def test_union_dedupes_and_batches_by_100(self, pg_ready, capsys):
        """两源并集去重（600000 双源）、≤100 分批（193 token → 100+93）、
        非 A 股 900901 映射不到 thscode → unmapped 不伪造。"""
        zt_codes = [f"{600000 + index}" for index in range(120)]
        _seed_zt_pool(
            pg_ready,
            TODAY,
            [
                (("zt", "dt", "zb")[index % 3], code)
                for index, code in enumerate(zt_codes)
            ],
        )
        amount_codes = ["900901", "600000"] + [
            f"{300000 + index}" for index in range(73)
        ]
        _seed_amount(pg_ready, TODAY, amount_codes)
        fake = FakeBoardAdapter("fake")
        rc, out = _run(
            capsys, ["close", "--sections", "auction_snapshot"], adapters=[fake]
        )
        assert rc == 0
        sec = out["sections"]["auction_snapshot"]
        # composition 记该源唯一 code 数（含映射不到的 900901）
        assert sec["pool"]["composition"] == {"zt_pool": 120, "amount_top75": 75}
        assert sec["pool"]["unmapped"] == ["900901"]
        assert sec["pool"]["size"] == 193
        assert sec["rows"] == 193
        assert [len(batch) for batch in fake.auction_batches] == [100, 93]
        assert len(fake.auction_batches) == 2  # 2 请求/轮
        sent = sum(fake.auction_batches, [])
        assert len(sent) == len(set(sent)) == 193  # 去重后不重复 token
        assert "900901.SH" not in sent
        assert "600000.SH" in fake.auction_batches[0]
        assert len(_auction_rows(pg_ready)) == 193

    def test_empty_pool_across_all_sources_is_error_without_request(
        self, pg_ready, capsys
    ):
        """全源无池：零请求、零业务行、台账 error（detail 披露漏了哪些源）。"""
        fake = FakeBoardAdapter("fake")
        rc, out = _run(
            capsys, ["close", "--sections", "auction_snapshot"], adapters=[fake]
        )
        assert rc == 1
        assert out["failed_sections"] == ["auction_snapshot"]
        sec = out["sections"]["auction_snapshot"]
        assert sec["status"] == "error"
        assert sec["error_kind"] == "fetch_failed"
        assert sec["pool"]["size"] == 0
        assert set(sec["pool"]["missing_sources"]) == {"zt_pool", "amount_top75"}
        assert fake.auction_batches == []
        assert _auction_rows(pg_ready) == []
        ledger = _ledger(pg_ready)
        assert len(ledger) == 1
        assert ledger[0]["status"] == "error"
        assert ledger[0]["error_kind"] == "fetch_failed"
        assert "missing_sources=zt_pool,amount_top75" in ledger[0]["detail"]

    def test_historical_date_rejected_without_request_or_row(
        self, pg_ready, capsys
    ):
        """历史日期：实时防线拒收（unsupported），零请求零落库，拒收也落账。"""
        _seed_zt_pool(pg_ready, HISTORICAL_DAY, [("zt", "600519")])
        fake = FakeBoardAdapter("fake")
        rc, out = _run(
            capsys,
            ["close", "--date", HISTORICAL_DAY, "--sections",
             "zt_pool,auction_snapshot"],
            adapters=[fake],
        )
        assert rc == 1
        sec = out["sections"]["auction_snapshot"]
        assert sec["status"] == "error"
        assert sec["error_kind"] == "unsupported"
        assert sec["detail"] == "realtime_section_no_backfill"
        assert fake.auction_batches == []
        assert _auction_rows(pg_ready, HISTORICAL_DAY) == []
        assert _auction_rows(pg_ready, TODAY) == []
        ledger = _ledger(pg_ready)
        assert len(ledger) == 1
        assert ledger[0]["trade_date"] == HISTORICAL_DAY
        assert ledger[0]["status"] == "error"
        assert ledger[0]["error_kind"] == "unsupported"
        assert "guard_reject" in ledger[0]["detail"]

    def test_section_registration_contract(self):
        """段登记：在 ALL_SECTIONS 与 REALTIME_SECTIONS，不进 CORE_SECTIONS。"""
        assert "auction_snapshot" in tools_board.ALL_SECTIONS
        assert "auction_snapshot" in tools_board.REALTIME_SECTIONS
        assert "auction_snapshot" not in tools_board.CORE_SECTIONS
        assert "auction_snapshot" not in tools_board.PLANNED_ABSENT_SECTIONS
        assert "auction_snapshot" in scheduler.CLOSE_SECTIONS
        # 段顺序在 zt_pool 之后建池（当日 zt_pool 先落才有池）
        assert (
            scheduler.CLOSE_SECTIONS.index("zt_pool")
            < scheduler.CLOSE_SECTIONS.index("auction_snapshot")
        )


class TestAuctionPoolSharedDefinition:
    def test_pool_definition_is_single_source(self, pg_ready, monkeypatch):
        """`close` 段与 `auction-snapshot --pool` 走同一份 `compute_auction_pool`。"""
        _seed_zt_pool(pg_ready, TODAY, [("zt", "600519")])
        _seed_amount(pg_ready, TODAY, ["000001", "600519"])
        conn = psycopg2.connect(pg_ready)
        try:
            pool = compute_auction_pool(conn, TODAY)
        finally:
            conn.close()
        assert pool["composition"] == {"zt_pool": 1, "amount_top75": 2}
        assert pool["union_size"] == 2
        assert pool["missing_sources"] == {}
        codes = {item["stock_code"]: item for item in pool["codes"]}
        assert codes["600519"]["sources"] == ["zt_pool", "amount_top75"]
        assert codes["600519"]["amount_rank"] == 2
        assert codes["000001"]["sources"] == ["amount_top75"]
        assert codes["000001"]["amount_rank"] == 1
        assert codes["600519"]["thscode"] == "600519.SH"

    def test_cli_pool_mode_uses_same_pool_and_lands_rows(
        self, pg_ready, monkeypatch, capsys
    ):
        _seed_zt_pool(pg_ready, TODAY, [("zt", "600519"), ("zb", "300750")])
        seen: list[list[str]] = []

        class _Adapter:
            name = "fuyao"

            def fetch_auction_snapshot(self, tokens, stage="final"):
                seen.append(list(tokens))
                return {
                    "rows": [
                        {"thscode": t, "ticker": t.split(".")[0], "name": "竞价样本",
                         "auction_price": 10.0}
                        for t in tokens
                    ],
                    "tokens": len(tokens),
                    "meta": {"auction_phase": "closed", "data_status": "final",
                             "total": len(tokens), "timestamp": 1797746302857},
                }

        monkeypatch.setattr(fuyao_adapter, "FuyaoAdapter", lambda *a, **k: _Adapter())
        rc = scheduler.main(["auction-snapshot", "--pool"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["job"] == "auction-snapshot"
        assert out["status"] == "ok"
        assert out["params"]["pool"] is True
        assert out["params"]["codes"] is None
        assert out["rows"] == 2
        assert out["pool"]["composition"] == {"zt_pool": 2, "amount_top75": 0}
        assert "amount_top75" in out["pool"]["missing_sources"]
        assert seen == [["300750.SZ", "600519.SH"]]
        assert [r["thscode"] for r in _auction_rows(pg_ready)] == [
            "300750.SZ", "600519.SH",
        ]
        ledger = _ledger(pg_ready)
        assert len(ledger) == 1
        assert "pool=2(zt_pool=2,amount_top75=0)" in ledger[0]["detail"]
        assert "missing_sources=amount_top75" in ledger[0]["detail"]

    def test_cli_pool_empty_sources_exit_one_without_request(
        self, pg_ready, monkeypatch, capsys
    ):
        sent: list[list[str]] = []

        class _Adapter:
            name = "fuyao"

            def fetch_auction_snapshot(self, tokens, stage="final"):
                sent.append(list(tokens))
                raise AssertionError("全源无池不得发上游请求")

        monkeypatch.setattr(fuyao_adapter, "FuyaoAdapter", lambda *a, **k: _Adapter())
        rc = scheduler.main(["auction-snapshot", "--pool"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert out["error_kind"] == "fetch_failed"
        assert out["pool"]["size"] == 0
        assert sent == []
        assert _auction_rows(pg_ready) == []
        ledger = _ledger(pg_ready)
        assert len(ledger) == 1
        assert ledger[0]["status"] == "error"

    def test_cli_pool_and_codes_are_mutually_exclusive(
        self, pg_ready, monkeypatch, capsys
    ):
        class _Adapter:
            name = "fuyao"

            def fetch_auction_snapshot(self, tokens, stage="final"):
                raise AssertionError("互斥参数不得发上游请求")

        monkeypatch.setattr(fuyao_adapter, "FuyaoAdapter", lambda *a, **k: _Adapter())
        rc = scheduler.main(["auction-snapshot", "--pool", "--codes", "600519"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert "只能给一种" in out["error"]
        assert _ledger(pg_ready) == []
