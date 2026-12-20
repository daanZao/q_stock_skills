"""`auction_snapshot` 集合竞价快照落库与 `qstock-scheduler auction-snapshot` CLI 测试（issue #328）。

生产路径 `FuyaoAdapter` 以 monkeypatch 换成脚本 fake 或打桩
`urllib.request.urlopen`（不触网）；落库断言打真实 PG 测试库。fixture
`tests/fixtures/fuyao/auction_snapshot.json` 取自 2026-12-20 14:00 CST 的一次真实只读
探针响应（2 行，删去 `request_id`），字段形状与换算判据见
`tests/adapters/test_fuyao_auction_adapter.py` 模块头注。

fixture 的 2 行取自 2026-12-20 14:00 CST 真实响应；同轮追加样本（含北交所 4 只与
1 只新股首日异常行）的判据见适配器测试模块头注。

覆盖：交易日 09:25 后落库（15 列 + trade_date + source + 台账）、同日重跑按
`(trade_date, thscode)` UPSERT 覆盖同码行且**不删其它码**、非交易日与 09:25 前
`planned_absent`（零请求零落库）、首批失败 error / 后续批失败停轮并保留已落行、
`daily_limited` 立即停轮（只发 1 次请求）、空响应 empty 语义、非法/重复/空代码预拒、
范围二选一、全市场读 `stock_list` 并 ≤100 分批（3 批）+ 非法代码跳过计数、
真实适配器路径经打桩 HTTP、CLI 输出形状与退出码、`upsert_auction_snapshot` 边界。
"""

import json
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest

from qstock_cli import scheduler, tools_auction
from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import AUCTION_BATCH_MAX, map_auction_snapshot_rows
from qstock_cli.repository import upsert_auction_snapshot
from qstock_cli.tools_auction import fetch_auction_snapshot
from qstock_core.domain.errors import FetchError
from qstock_core.domain.fields import AUCTION_SNAPSHOT_FIELDS
from qstock_core.read_model.ledger import select_collection_log
from qstock_core.runtime.fuyao import FuyaoDailyLimitError
from tests.support.fixtures import fixtures

TZ8 = timezone(timedelta(hours=8))
TRADING_DAY = "20261218"  # 周五（本地交易日历判定为交易日）
NON_TRADING_DAY = "20261220"  # 周日（非交易日）
NOW_AFTER_FINAL = datetime(2026, 12, 18, 9, 40, tzinfo=TZ8)
NOW_BEFORE_FINAL = datetime(2026, 12, 18, 9, 20, tzinfo=TZ8)
NOW_WEEKEND = datetime(2026, 12, 20, 14, 0, tzinfo=TZ8)
FIXTURES = fixtures("fuyao")
FIXTURE = "auction_snapshot.json"
SNAP_TS = 1797746302857
AUCTION_PATH = "/api/a-share/auction/snapshot"


def _payload(name: str = FIXTURE) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _fixture_rows() -> list[dict]:
    return map_auction_snapshot_rows(_payload()["data"]["item"])


def _table_rows(pg_test, trade_date: str = TRADING_DAY) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM auction_snapshot WHERE trade_date = %s ORDER BY thscode",
            (trade_date,),
        )
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    conn.close()
    return rows


def _ledger(pg_test, trade_date: str = TRADING_DAY) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    rows = select_collection_log(
        conn, trade_date=trade_date, section="auction_snapshot", limit=20
    )
    conn.close()
    return rows


class FakeAuctionAdapter:
    """协议级 fake：`fetch_auction_snapshot(tokens, stage=...)` 返回已映射行 + meta。"""

    name = "fuyao"

    def __init__(self, rows_by_token=None, exc_sequence=None, meta=None):
        self._rows_by_token = dict(rows_by_token or {})
        self._exc_sequence = list(exc_sequence or [])
        self._meta = dict(meta or {})
        self.calls: list[list[str]] = []

    def fetch_auction_snapshot(self, tokens, stage="final"):
        self.calls.append(list(tokens))
        index = len(self.calls) - 1
        if index < len(self._exc_sequence):
            exc = self._exc_sequence[index]
            if exc is not None:
                raise exc
        if not self._rows_by_token:
            rows = [r for r in _fixture_rows() if r["thscode"] in set(tokens)]
        else:
            rows = [self._rows_by_token[t] for t in tokens if t in self._rows_by_token]
        meta = {
            "auction_phase": "closed",
            "data_status": "final",
            "total": len(rows),
            "timestamp": SNAP_TS,
            **self._meta,
        }
        return {"rows": rows, "meta": meta, "tokens": len(tokens)}


def _install_fake(monkeypatch, adapter: FakeAuctionAdapter) -> FakeAuctionAdapter:
    monkeypatch.setattr(fuyao_adapter, "FuyaoAdapter", lambda *a, **k: adapter)
    return adapter


class _FakeResponse:
    def __init__(self, status: int, body: str):
        self.status = status
        self._body = body.encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _stub_urlopen(monkeypatch, body: str) -> list[str]:
    seen: list[str] = []

    def _urlopen(req, timeout=None):
        seen.append(req.full_url)
        return _FakeResponse(200, body)

    monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", _urlopen)
    return seen


def _install_real_adapter(monkeypatch) -> None:
    real_cls = fuyao_adapter.FuyaoAdapter
    monkeypatch.setattr(
        fuyao_adapter, "FuyaoAdapter",
        lambda *a, **k: real_cls(*a, sleep=lambda _s: None, **k),
    )


def _absent_env_file(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))


def _seed_stock_list(pg_test, codes: list[str]) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO stock_list (stock_code, stock_name, source)"
                " VALUES (%s, %s, 'fuyao')",
                [(code, f"票{code}") for code in codes],
            )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    """默认给足 Key、钉死 .env 定位、并把「本地此刻」钉成固定时刻（不读墙钟）。"""
    monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, "test-key")
    _absent_env_file(monkeypatch, tmp_path)
    monkeypatch.setattr(tools_auction, "_local_now", lambda: NOW_AFTER_FINAL)


class TestFetchAuctionSnapshot:
    def test_trading_day_after_final_lands_rows_and_ledger(self, pg_test, monkeypatch):
        fake = _install_fake(monkeypatch, FakeAuctionAdapter())
        result = fetch_auction_snapshot(codes=["600519", "000001"], now=NOW_AFTER_FINAL)
        assert result["status"] == "ok"
        assert result["trade_date"] == TRADING_DAY
        assert result["source"] == "fuyao"
        assert result["stage"] == "final"
        assert result["rows"] == 2
        assert result["volume_unit_anomalies"] == 0
        assert result["batches"] == {"total": 1, "ok": 1, "stopped_at": None}
        assert result["codes"]["requested"] == 2
        assert result["response"]["data_status"] == "final"
        assert result["response"]["auction_phase"] == "closed"
        assert result["response"]["total"] == 2
        assert fake.calls == [["600519.SH", "000001.SZ"]]  # 按入参顺序串行单批

        rows = _table_rows(pg_test)
        assert [r["thscode"] for r in rows] == ["000001.SZ", "600519.SH"]
        assert {r["trade_date"] for r in rows} == {TRADING_DAY}
        assert {r["source"] for r in rows} == {"fuyao"}
        by_code = {r["thscode"]: r for r in rows}
        first = by_code["600519.SH"]
        assert first["ticker"] == "600519"
        assert first["name"] == "XD贵州茅"
        assert first["auction_price"] == 1490.0
        assert first["auction_pct"] == pytest.approx(0.2422)
        assert first["auction_volume"] == 35_800  # 手 → 股（ADR 0008）
        assert first["auction_amount"] == pytest.approx(5334.2)  # 元 → 万元（ADR 0006）
        assert first["auction_unmatched"] == 3.0
        assert first["auction_turnover_pct"] == pytest.approx(0.0029)
        assert first["auction_yesterday_ratio_pct"] == pytest.approx(1.4973)
        assert first["auction_volume_ratio"] == pytest.approx(1.692)
        assert first["pre_close_price"] == 1486.4
        assert first["open_price"] == 1490.0
        assert first["last_price"] == 1516.44
        assert first["float_market_cap"] == pytest.approx(189567374.30204402)
        assert set(rows[0]) >= set(AUCTION_SNAPSHOT_FIELDS) | {"trade_date", "source", "created_at"}
        assert by_code["000001.SZ"]["auction_unmatched"] == -1978.0

        (log,) = _ledger(pg_test)
        assert log["status"] == "ok"
        assert log["source"] == "fuyao"
        assert log["rows"] == 2
        assert "stage=final" in log["detail"]
        assert "batches=1/1" in log["detail"]
        assert "data_status=final" in log["detail"]

    def test_rerun_same_day_overwrites_same_code_and_keeps_other_codes(
        self, pg_test, monkeypatch
    ):
        _install_fake(monkeypatch, FakeAuctionAdapter())
        fetch_auction_snapshot(codes=["600519", "000001"], now=NOW_AFTER_FINAL)
        assert len(_table_rows(pg_test)) == 2
        # 同日重跑只带一只、值变化：同码行被覆盖，另一只的行保留（不删不可回补的数据）
        changed = dict(_fixture_rows()[0], auction_price=1499.0, auction_pct=0.85)
        _install_fake(monkeypatch, FakeAuctionAdapter(rows_by_token={"600519.SH": changed}))
        rerun = fetch_auction_snapshot(codes=["600519"], now=NOW_AFTER_FINAL)
        assert rerun["status"] == "ok"
        assert rerun["rows"] == 1
        rows = _table_rows(pg_test)
        assert [r["thscode"] for r in rows] == ["000001.SZ", "600519.SH"]
        assert rows[1]["auction_price"] == 1499.0
        assert rows[1]["auction_pct"] == pytest.approx(0.85)
        assert [log["status"] for log in _ledger(pg_test)] == ["ok", "ok"]

    def test_non_trading_day_is_planned_absent_without_request(self, pg_test, monkeypatch):
        fake = _install_fake(monkeypatch, FakeAuctionAdapter())
        result = fetch_auction_snapshot(codes=["600519"], now=NOW_WEEKEND)
        assert result["status"] == "planned_absent"
        assert result["trade_date"] == NON_TRADING_DAY
        assert result["rows"] == 0
        assert "非交易日" in result["planned_absent_reason"]
        assert fake.calls == []  # 零上游请求
        assert _table_rows(pg_test, NON_TRADING_DAY) == []
        (log,) = _ledger(pg_test, NON_TRADING_DAY)
        assert log["status"] == "planned_absent"
        assert log["source"] == "fuyao"
        assert log["rows"] == 0
        assert log["error_kind"] is None
        assert log["detail"].startswith("planned_absent")

    def test_trading_day_before_final_is_planned_absent_without_request(
        self, pg_test, monkeypatch
    ):
        fake = _install_fake(monkeypatch, FakeAuctionAdapter())
        result = fetch_auction_snapshot(codes=["600519"], now=NOW_BEFORE_FINAL)
        assert result["status"] == "planned_absent"
        assert result["trade_date"] == TRADING_DAY
        assert "09:25" in result["planned_absent_reason"]
        assert fake.calls == []
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "planned_absent"
        assert log["source"] == "fuyao"

    def test_first_batch_connection_failure_is_upstream_unreachable(
        self, pg_test, monkeypatch
    ):
        _install_fake(monkeypatch, FakeAuctionAdapter(
            exc_sequence=[urllib.error.URLError("no route")]))
        result = fetch_auction_snapshot(codes=["600519"], now=NOW_AFTER_FINAL)
        assert result["status"] == "error"
        assert result["error_kind"] == "upstream_unreachable"
        assert result["retry_advice"]
        assert "fuyao" in result["retry_advice"]
        assert len(result["attempted_sources"]) == 1
        assert result["attempted_sources"][0]["failure_kind"] == "connection"
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"
        assert log["source"] == "fuyao"
        assert log["error_kind"] == "upstream_unreachable"

    def test_first_batch_business_failure_is_fetch_failed(self, pg_test, monkeypatch):
        _install_fake(monkeypatch, FakeAuctionAdapter(
            exc_sequence=[FetchError("fuyao 调用方错误（HTTP 200 code=1002）")]))
        result = fetch_auction_snapshot(codes=["600519"], now=NOW_AFTER_FINAL)
        assert result["status"] == "error"
        assert result["error_kind"] == "fetch_failed"
        assert "retry_advice" not in result
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"
        assert log["error_kind"] == "fetch_failed"

    def test_later_batch_failure_stops_round_and_keeps_landed_rows(
        self, pg_test, monkeypatch
    ):
        codes = ["600519"] + [f"{600000 + i}" for i in range(AUCTION_BATCH_MAX)]  # 101 → 2 批
        fake = _install_fake(monkeypatch, FakeAuctionAdapter(
            exc_sequence=[None, urllib.error.URLError("tls eof")]))
        result = fetch_auction_snapshot(codes=codes, now=NOW_AFTER_FINAL)
        assert result["status"] == "ok"
        assert result["partial_error"]
        assert "urllib" in result["partial_error"] or "tls eof" in result["partial_error"]
        assert result["batches"] == {"total": 2, "ok": 1, "stopped_at": 2}
        assert len(fake.calls) == 2
        assert [len(c) for c in fake.calls] == [AUCTION_BATCH_MAX, 1]
        rows = _table_rows(pg_test)
        assert len(rows) == 1  # 第一批已落的 600519（第二批失败后不再发请求）
        (log,) = _ledger(pg_test)
        assert log["status"] == "ok"
        assert log["rows"] == 1
        assert "partial_error" in log["detail"]
        assert "batches=1/2" in log["detail"]

    def test_daily_limited_stops_round_immediately(self, pg_test, monkeypatch):
        codes = [f"{600000 + i}" for i in range(AUCTION_BATCH_MAX + 2)]  # 102 → 2 批
        fake = _install_fake(monkeypatch, FakeAuctionAdapter(
            exc_sequence=[FuyaoDailyLimitError("fuyao 今日额度已达上限（4001 daily_limited）")]))
        result = fetch_auction_snapshot(codes=codes, now=NOW_AFTER_FINAL)
        assert result["status"] == "error"
        assert result["error_kind"] == "fetch_failed"
        assert len(fake.calls) == 1  # 只发 1 次请求：不重试、不续跑后续批
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"

    def test_empty_response_records_empty_no_data_for_date(self, pg_test, monkeypatch):
        # 显式 token 不在 fixture 里 → 上游成功但 0 行（空响应语义，非失败）
        _install_fake(monkeypatch, FakeAuctionAdapter())
        result = fetch_auction_snapshot(codes=["600000"], now=NOW_AFTER_FINAL)
        assert result["status"] == "ok"
        assert result["rows"] == 0
        assert result["empty_kind"] == "no_data_for_date"
        assert result["note"]
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "empty"
        assert log["error_kind"] == "no_data_for_date"
        assert log["source"] == "fuyao"

    def test_invalid_or_duplicate_codes_rejected_before_connect(self, pg_test):
        for bad in (["bogus"], ["600519", "600519"], [], ["60051"], ["600519.XX"]):
            result = fetch_auction_snapshot(codes=bad, now=NOW_AFTER_FINAL)
            assert result["status"] == "error", bad
            assert "codes" in result["error"] or "代码" in result["error"], bad
        assert _table_rows(pg_test) == []
        assert _ledger(pg_test) == []  # 预拒不入台账

    def test_scope_must_be_exactly_one_of_codes_or_all_market(self, pg_test):
        neither = fetch_auction_snapshot(now=NOW_AFTER_FINAL)
        assert neither["status"] == "error"
        assert "--codes" in neither["error"] or "all_market" in neither["error"]
        both = fetch_auction_snapshot(codes=["600519"], all_market=True, now=NOW_AFTER_FINAL)
        assert both["status"] == "error"
        assert _ledger(pg_test) == []

    def test_all_market_reads_stock_list_and_batches_by_100(self, pg_test, monkeypatch):
        codes = [f"{600000 + i}" for i in range(AUCTION_BATCH_MAX * 2 + 3)]  # 203 → 3 批
        _seed_stock_list(pg_test, codes)
        fake = _install_fake(monkeypatch, FakeAuctionAdapter())

        def _rows_for(tokens, stage="final"):
            fake.calls.append(list(tokens))
            return {
                "rows": [dict(_fixture_rows()[0], thscode=t) for t in tokens],
                "meta": {"auction_phase": "closed", "data_status": "final",
                         "total": len(tokens), "timestamp": SNAP_TS},
                "tokens": len(tokens),
            }

        monkeypatch.setattr(fake, "fetch_auction_snapshot", _rows_for)
        result = fetch_auction_snapshot(all_market=True, now=NOW_AFTER_FINAL)
        assert result["status"] == "ok"
        assert result["rows"] == 203
        assert result["batches"] == {"total": 3, "ok": 3, "stopped_at": None}
        assert [len(c) for c in fake.calls] == [100, 100, 3]
        assert all(len(c) <= AUCTION_BATCH_MAX for c in fake.calls)
        assert len(_table_rows(pg_test)) == 203

    def test_all_market_skips_invalid_stock_codes_and_discloses(self, pg_test, monkeypatch):
        _seed_stock_list(pg_test, ["600519", "900901", "000001"])  # 900901 沪 B 非 A 股
        fake = _install_fake(monkeypatch, FakeAuctionAdapter())
        result = fetch_auction_snapshot(all_market=True, now=NOW_AFTER_FINAL)
        assert result["status"] == "ok"
        assert result["codes"]["skipped_invalid"] == 1
        assert fake.calls == [["000001.SZ", "600519.SH"]]

    def test_all_market_with_empty_stock_list_errors_without_request(
        self, pg_test, monkeypatch
    ):
        fake = _install_fake(monkeypatch, FakeAuctionAdapter())
        result = fetch_auction_snapshot(all_market=True, now=NOW_AFTER_FINAL)
        assert result["status"] == "error"
        assert "stock_list" in result["error"]
        assert fake.calls == []
        assert _ledger(pg_test) == []

    def test_missing_api_key_is_config_error_and_writes_nothing(
        self, pg_test, monkeypatch, tmp_path
    ):
        monkeypatch.delenv(fuyao_adapter.API_KEY_ENV, raising=False)
        _absent_env_file(monkeypatch, tmp_path)
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("缺 Key 时不得发任何请求"),
        )
        result = fetch_auction_snapshot(codes=["600519"], now=NOW_AFTER_FINAL)
        assert result["status"] == "error"
        assert result["error_kind"] == "fetch_failed"
        assert fuyao_adapter.API_KEY_ENV in result["error"]
        assert "配置错误" in result["error"]
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"
        assert log["source"] == "fuyao"

    def test_real_adapter_path_through_stubbed_http(self, pg_test, monkeypatch):
        _install_real_adapter(monkeypatch)
        seen = _stub_urlopen(monkeypatch, json.dumps(_payload()))
        result = fetch_auction_snapshot(codes=["600519", "000001"], now=NOW_AFTER_FINAL)
        assert result["status"] == "ok"
        assert result["rows"] == 2
        assert len(seen) == 1
        url = urllib.parse.urlparse(seen[0])
        assert url.path == AUCTION_PATH
        query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        assert query == {"stage": "final", "thscodes": "600519.SH,000001.SZ"}
        assert len(_table_rows(pg_test)) == 2


class TestUpsertAuctionSnapshot:
    def _seed(self, pg_test, rows: list[dict], trade_date: str = TRADING_DAY) -> int:
        conn = psycopg2.connect(pg_test)
        try:
            return upsert_auction_snapshot(conn, trade_date, rows, "fuyao")
        finally:
            conn.close()

    def test_rows_none_keeps_old_rows_untouched(self, pg_test):
        self._seed(pg_test, _fixture_rows())
        conn = psycopg2.connect(pg_test)
        try:
            written = upsert_auction_snapshot(conn, TRADING_DAY, None, "fuyao")
        finally:
            conn.close()
        assert written == 0
        assert len(_table_rows(pg_test)) == 2

    def test_empty_list_keeps_old_rows(self, pg_test):
        """空响应不删旧行：竞价快照不可回补，删了补不回来。"""
        self._seed(pg_test, _fixture_rows())
        conn = psycopg2.connect(pg_test)
        try:
            written = upsert_auction_snapshot(conn, TRADING_DAY, [], "fuyao")
        finally:
            conn.close()
        assert written == 0
        assert len(_table_rows(pg_test)) == 2

    def test_same_code_deduped_last_wins_and_source_from_argument(self, pg_test):
        rows = [
            dict(_fixture_rows()[0], auction_price=1.0),
            dict(_fixture_rows()[0], auction_price=2.0),  # 同 thscode last-wins
            _fixture_rows()[1],
        ]
        assert self._seed(pg_test, rows) == 2
        by_code = {r["thscode"]: r for r in _table_rows(pg_test)}
        assert set(by_code) == {"600519.SH", "000001.SZ"}
        assert by_code["600519.SH"]["auction_price"] == 2.0

    def test_other_trade_date_is_isolated(self, pg_test):
        self._seed(pg_test, _fixture_rows(), "20261217")
        self._seed(pg_test, _fixture_rows(), TRADING_DAY)
        assert len(_table_rows(pg_test, "20261217")) == 2
        assert len(_table_rows(pg_test, TRADING_DAY)) == 2


class TestAuctionSnapshotCli:
    def test_cli_codes_happy_path_output_shape(self, pg_test, monkeypatch, capsys):
        fake = _install_fake(monkeypatch, FakeAuctionAdapter())
        rc = scheduler.main(["auction-snapshot", "--codes", "600519,000001"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["job"] == "auction-snapshot"
        assert out["mode"] == "snapshot"
        assert out["status"] == "ok"
        assert out["trade_date"] == TRADING_DAY
        assert out["source"] == "fuyao"
        assert out["stage"] == "final"
        assert out["rows"] == 2
        assert fake.calls == [["600519.SH", "000001.SZ"]]
        assert len(_table_rows(pg_test)) == 2

    def test_cli_planned_absent_exits_zero(self, pg_test, monkeypatch, capsys):
        fake = _install_fake(monkeypatch, FakeAuctionAdapter())
        monkeypatch.setattr(tools_auction, "_local_now", lambda: NOW_WEEKEND)
        rc = scheduler.main(["auction-snapshot", "--codes", "600519"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["job"] == "auction-snapshot"
        assert out["status"] == "planned_absent"
        assert out["rows"] == 0
        assert fake.calls == []
        assert len(_ledger(pg_test, NON_TRADING_DAY)) == 1

    def test_cli_without_scope_exits_one(self, pg_test, monkeypatch, capsys):
        rc = scheduler.main(["auction-snapshot"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["job"] == "auction-snapshot"
        assert out["status"] == "error"
        assert "--codes" in out["error"]

    def test_cli_all_market_flag(self, pg_test, monkeypatch, capsys):
        _seed_stock_list(pg_test, ["600519", "000001"])
        _install_fake(monkeypatch, FakeAuctionAdapter())
        rc = scheduler.main(["auction-snapshot", "--all-market"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["status"] == "ok"
        assert out["rows"] == 2
        assert out["params"]["all_market"] is True

    def test_cli_bad_codes_exit_one(self, pg_test, monkeypatch, capsys):
        rc = scheduler.main(["auction-snapshot", "--codes", "600519,600519"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"

    def test_cli_adapter_failure_exit_one(self, pg_test, monkeypatch, capsys):
        _install_fake(monkeypatch, FakeAuctionAdapter(
            exc_sequence=[FetchError("fuyao 调用方错误（code=1002）")]))
        rc = scheduler.main(["auction-snapshot", "--codes", "600519"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert out["error_kind"] == "fetch_failed"
        assert _table_rows(pg_test) == []

    def test_cli_real_adapter_via_stubbed_http(self, pg_test, monkeypatch, capsys):
        _install_real_adapter(monkeypatch)
        seen = _stub_urlopen(monkeypatch, json.dumps(_payload()))
        rc = scheduler.main(["auction-snapshot", "--codes", "600519,000001"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["rows"] == 2
        assert len(seen) == 1
        assert len(_table_rows(pg_test)) == 2
