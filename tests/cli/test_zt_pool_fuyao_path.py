"""zt_pool 换源同花顺官方 fuyao REST 的生产路径测试（issue #269，ADR 0024）。

生产路径（adapters=None，未注入适配器）走 tools_board 的 `_zt_pool_section`：
FuyaoAdapter 抓取 + `replace_zt_pool_day` 按 (trade_date, 'zt') 整日整池替换。
真实 FuyaoAdapter 以 monkeypatch 换成脚本 fake（或把 `urllib.request.urlopen`
打桩成离线响应），不触网；落库断言打真实 PG 测试库。fixture
`tests/fixtures/fuyao/limit_up_pool.json` **手写自官方文档响应示例**，非真实响应
录制——真实响应核对留 #272。

覆盖：行集落库（列值/单位/时间格式 + 上游缺失列 NULL）、重采少行后旧行消失、
`rows is None` 保留旧行 / 空列表删空该日该池、缺 Key 与上游 2003 为配置错误（整次
采集报错、不写任何行）、连接级故障触发核心 section 中止线、limitpool CLI 与
`--probe` 改探 fuyao 的形状与退出码。
"""

import json
import urllib.error

import psycopg2
import pytest

from qstock_cli import scheduler
from qstock_cli.adapters import fuyao_adapter, ths_adapter
from qstock_cli.adapters.fuyao_adapter import map_limit_up_pool_rows
from qstock_cli.repository import replace_zt_pool_day, upsert_board_rows
from qstock_cli.tools_board import fetch_board_snapshot
from qstock_core.domain.errors import FetchError
from qstock_core.domain.fields import ZT_POOL_FIELDS
from qstock_core.read_model.ledger import select_collection_log
from tests.support.fixtures import fixtures

# 固定交易日（不读墙钟）：本轮用例只关心「日」本身，不依赖今天是不是交易日。
TODAY = "20261201"
OTHER_DAY = "20261128"
FIXTURES = fixtures("fuyao")


def _payload(name: str = "limit_up_pool.json") -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _fixture_rows() -> list[dict]:
    """fixture item[] → 已映射的 16 列行（2 行：603986 / 000555）。"""
    return map_limit_up_pool_rows(_payload()["data"]["item"])


def _table_rows(pg_test, table: str, trade_date: str) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM {table} WHERE trade_date = %s ORDER BY stock_code",
            (trade_date,),
        )
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    conn.close()
    return rows


def _ledger(pg_test, section: str = "zt_pool") -> list[dict]:
    conn = psycopg2.connect(pg_test)
    rows = select_collection_log(conn, trade_date=TODAY, section=section,
                                 limit=20)
    conn.close()
    return rows


def _seed_rows(pg_test, rows: list[dict], trade_date: str = TODAY) -> None:
    """直接落旧行（不写台账），模拟换源前的存量行。"""
    conn = psycopg2.connect(pg_test)
    upsert_board_rows(conn, "zt_pool", "trade_date",
                      ("pool_type", "stock_code"), ZT_POOL_FIELDS,
                      trade_date, rows)
    conn.close()


def _old_row(stock_code: str, pool_type: str = "zt") -> dict:
    return {
        "pool_type": pool_type,
        "stock_code": stock_code,
        "stock_name": f"旧行{stock_code}",
        "latest_price": 1.0,
        "change_percent": 10.0,
        "limit_up_time": "100000",
        "consecutive_boards": 1,
    }


class FakeFuyaoAdapter:
    """协议级 fake：fetch_zt_pool 返回已映射行；异常脚本模拟上游/配置错误。"""

    name = "fuyao"

    def __init__(self, rows=None, exc=None):
        self._rows = rows
        self._exc = exc
        self.calls = 0

    def fetch_zt_pool(self, trade_date):
        self.calls += 1
        if self._exc is not None:
            raise self._exc
        return self._rows if self._rows is not None else _fixture_rows()


def _install_fake(monkeypatch, adapter: FakeFuyaoAdapter) -> FakeFuyaoAdapter:
    """替换 `_zt_pool_section` 内 `from .adapters.fuyao_adapter import FuyaoAdapter`。"""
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


def _stub_urlopen(monkeypatch, outcome) -> None:
    """把真实 FuyaoAdapter 的 HTTP 层打桩：outcome 为 (status, body) 或异常。"""
    def _urlopen(req, timeout=None):
        if isinstance(outcome, BaseException):
            raise outcome
        status, body = outcome
        return _FakeResponse(status, body)

    monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", _urlopen)


def _absent_env_file(monkeypatch, tmp_path) -> None:
    """把 `.env` 定位钉到不存在的文件：避免本机仓库根 .env 渗入缺 Key 用例。"""
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))


class TestZtPoolFuyaoPath:
    def test_rows_land_with_fuyao_columns_and_source(self, pg_test, monkeypatch):
        fake = _install_fake(monkeypatch, FakeFuyaoAdapter())
        result = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        assert result["status"] == "ok"
        assert result["failed_sections"] == []
        section = result["sections"]["zt_pool"]
        assert section["status"] == "ok"
        assert section["source"] == "fuyao"
        assert section["rows"] == 2
        assert fake.calls == 1

        rows = _table_rows(pg_test, "zt_pool", TODAY)
        assert len(rows) == 2
        assert {r["pool_type"] for r in rows} == {"zt"}
        by_code = {r["stock_code"]: r for r in rows}
        assert set(by_code) == {"603986", "000555"}  # ticker 6 位纯代码

        first = by_code["603986"]
        assert first["stock_name"] == "兆易创新"
        assert first["latest_price"] == pytest.approx(118.23)
        assert first["change_percent"] == pytest.approx(10.0008)
        assert first["limit_up_time"] == "093400"  # HH:MM → HHMMSS
        assert first["consecutive_boards"] == 2
        assert first["sealed_amount"] == pytest.approx(12345.678912)  # 元 → 万元
        assert first["reason_type"] == "存储芯片"

        second = by_code["000555"]
        assert second["limit_up_time"] == "145700"
        assert second["consecutive_boards"] == 1
        assert second["sealed_amount"] == pytest.approx(6800.0)
        assert second["reason_type"] is None

        # 上游不给的列一律 NULL（不补零不伪造）
        for row in rows:
            for column in ("zt_price", "volume", "amount", "limit_up_type",
                           "industry", "dt_price", "zb_info"):
                assert row[column] is None, (row["stock_code"], column)

        # 台账：单次 ok 行，source=fuyao
        (log,) = _ledger(pg_test)
        assert log["status"] == "ok"
        assert log["source"] == "fuyao"
        assert log["rows"] == 2

    def test_recollect_with_fewer_rows_drops_old_rows(self, pg_test, monkeypatch):
        """整日整池替换：重采少行后旧行消失（不残留在换源前的并集里）。"""
        _seed_rows(pg_test, [
            _old_row("600001"), _old_row("600002"), _old_row("600003"),
            _old_row("600001", pool_type="dt"),  # 其他池不属本票范围，须保留
        ])
        _seed_rows(pg_test, [_old_row("600009")], trade_date=OTHER_DAY)
        _install_fake(monkeypatch, FakeFuyaoAdapter(rows=_fixture_rows()[:1]))
        result = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        assert result["sections"]["zt_pool"]["rows"] == 1
        zt_rows = [r for r in _table_rows(pg_test, "zt_pool", TODAY)
                   if r["pool_type"] == "zt"]
        assert [r["stock_code"] for r in zt_rows] == ["603986"]
        # 其他池与其他日期的旧行不受影响
        conn = psycopg2.connect(pg_test)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date, pool_type, stock_code FROM zt_pool"
            )
            all_rows = cur.fetchall()
        conn.close()
        assert (TODAY, "dt", "600001") in all_rows
        assert (OTHER_DAY, "zt", "600009") in all_rows

    def test_empty_fetch_clears_day_pool_and_records_empty(
        self, pg_test, monkeypatch
    ):
        _seed_rows(pg_test, [_old_row("600001")])
        _install_fake(monkeypatch, FakeFuyaoAdapter(rows=[]))
        result = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        section = result["sections"]["zt_pool"]
        assert section["status"] == "ok"
        assert section["rows"] == 0
        assert section["empty_kind"] == "no_data_for_date"
        assert _table_rows(pg_test, "zt_pool", TODAY) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "empty"
        assert log["error_kind"] == "no_data_for_date"

    def test_missing_api_key_fails_whole_snapshot_and_writes_nothing(
        self, pg_test, monkeypatch, tmp_path
    ):
        _seed_rows(pg_test, [_old_row("600001")])
        monkeypatch.delenv(fuyao_adapter.API_KEY_ENV, raising=False)
        _absent_env_file(monkeypatch, tmp_path)
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("缺 Key 时不得发任何请求"),
        )
        result = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        assert result["status"] == "error"
        assert result["failed_sections"] == ["zt_pool"]
        section = result["sections"]["zt_pool"]
        assert section["status"] == "error"
        assert section["error_kind"] == "fetch_failed"  # 非连接级，但段仍报 error
        assert fuyao_adapter.API_KEY_ENV in section["error"]
        # 不静默跳过、不回退旧源、不写任何行：旧行原样保留、无新行
        rows = _table_rows(pg_test, "zt_pool", TODAY)
        assert [r["stock_code"] for r in rows] == ["600001"]
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"
        assert log["source"] == "fuyao"

    def test_upstream_2003_config_error_fails_whole_snapshot_and_writes_nothing(
        self, pg_test, monkeypatch
    ):
        monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, "test-key")
        body = json.dumps(
            {"code": 2003, "message": "permission denied",
             "request_id": "x", "data": None}
        )
        _stub_urlopen(monkeypatch, (403, body))
        result = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        assert result["status"] == "error"
        assert result["failed_sections"] == ["zt_pool"]
        section = result["sections"]["zt_pool"]
        assert section["status"] == "error"
        assert "2003" in section["error"]
        assert "配置错误" in section["error"]
        assert _table_rows(pg_test, "zt_pool", TODAY) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"

    def test_connection_error_triggers_core_section_fail_fast(
        self, pg_test, monkeypatch
    ):
        monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, "test-key")
        _stub_urlopen(monkeypatch, urllib.error.URLError("no route"))
        result = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        assert result["status"] == "error"  # 核心 section 中止线
        assert result["error_kind"] == "upstream_unreachable"
        section = result["sections"]["zt_pool"]
        assert section["error_kind"] == "upstream_unreachable"
        assert section["retry_advice"]
        assert "fuyao" in section["retry_advice"]
        assert _table_rows(pg_test, "zt_pool", TODAY) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"
        assert log["error_kind"] == "upstream_unreachable"

    def test_real_adapter_paginates_through_stubbed_http(
        self, pg_test, monkeypatch
    ):
        """真实 FuyaoAdapter 路径：HTTP 层打桩为两页，串行间隔不真睡（注入 sleep）。"""
        monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, "test-key")
        page1 = _payload()
        page1["data"]["pagination"].update({"total": 3, "pages": 2, "page": 1})
        page2 = _payload()
        third = dict(page2["data"]["item"][1], ticker="300750", thscode="300750.SZ",
                     name="示例第三只")
        page2["data"]["item"] = [third]  # 第二页 1 只新代码（不与第一页重复）
        page2["data"]["pagination"].update({"total": 3, "pages": 2, "page": 2})
        responses = [(200, json.dumps(page1)), (200, json.dumps(page2))]
        seen: list[str] = []

        def _urlopen(req, timeout=None):
            seen.append(req.full_url)
            status, body = responses.pop(0)
            return _FakeResponse(status, body)

        monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", _urlopen)
        real_cls = fuyao_adapter.FuyaoAdapter
        monkeypatch.setattr(
            fuyao_adapter, "FuyaoAdapter",
            lambda *a, **k: real_cls(*a, sleep=lambda _s: None, **k),
        )
        result = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        section = result["sections"]["zt_pool"]
        assert section["source"] == "fuyao"
        assert section["rows"] == 3  # 2 + 1，两页全取
        assert len(seen) == 2
        assert "page=1" in seen[0] and "page=2" in seen[1]
        assert len(_table_rows(pg_test, "zt_pool", TODAY)) == 3

    def test_daily_once_guard_skips_second_run(self, pg_test, monkeypatch):
        _install_fake(monkeypatch, FakeFuyaoAdapter())
        first = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        assert first["sections"]["zt_pool"]["rows"] == 2
        fake = _install_fake(monkeypatch, FakeFuyaoAdapter())
        second = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        section = second["sections"]["zt_pool"]
        assert section["status"] == "ok"
        assert section["rows"] == 2
        assert "每日一次" in section["note"]
        assert fake.calls == 0  # 第二次未打上游

    def test_injected_adapters_keep_old_fetch_path(self, pg_test):
        """注入适配器（测试缝）仍走原 fetch 路径 + upsert_board_rows（边界不变）。"""
        from tests.support.fakes import ZT_POOL_ROWS, FakeBoardAdapter

        result = fetch_board_snapshot(
            trade_date=TODAY, sections=["zt_pool"],
            adapters=[FakeBoardAdapter("fake")])
        assert result["sections"]["zt_pool"]["source"] == "fake"
        assert _table_rows(pg_test, "zt_pool", TODAY)[0]["stock_code"] == \
            ZT_POOL_ROWS[0]["stock_code"]


class TestReplaceZtPoolDay:
    """整日整池替换的边界（ADR 0024 §3）：None 保留旧行 / 空列表删空该日该池。"""

    def test_rows_none_keeps_old_rows_untouched(self, pg_test):
        _seed_rows(pg_test, [_old_row("600001"), _old_row("600002")])
        conn = psycopg2.connect(pg_test)
        try:
            written = replace_zt_pool_day(conn, TODAY, "zt", None)
        finally:
            conn.close()
        assert written == 0
        rows = _table_rows(pg_test, "zt_pool", TODAY)
        assert [r["stock_code"] for r in rows] == ["600001", "600002"]

    def test_empty_list_clears_only_that_day_and_pool(self, pg_test):
        _seed_rows(pg_test, [_old_row("600001"), _old_row("600001", "dt")])
        _seed_rows(pg_test, [_old_row("600009")], trade_date=OTHER_DAY)
        conn = psycopg2.connect(pg_test)
        try:
            written = replace_zt_pool_day(conn, TODAY, "zt", [])
        finally:
            conn.close()
        assert written == 0
        conn = psycopg2.connect(pg_test)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date, pool_type, stock_code FROM zt_pool"
                " ORDER BY trade_date, pool_type, stock_code"
            )
            remaining = cur.fetchall()
        conn.close()
        assert remaining == [(OTHER_DAY, "zt", "600009"), (TODAY, "dt", "600001")]

    def test_replaces_with_dedup_and_pool_type_from_argument(self, pg_test):
        _seed_rows(pg_test, [_old_row("600001")])
        rows = [
            dict(_fixture_rows()[0], pool_type="bogus"),  # 脏值不生效：以入参为准
            dict(_fixture_rows()[0], stock_name="后写覆盖"),  # 同代码 last-wins
            _fixture_rows()[1],
        ]
        conn = psycopg2.connect(pg_test)
        try:
            written = replace_zt_pool_day(conn, TODAY, "zt", rows)
        finally:
            conn.close()
        assert written == 2
        db_rows = {r["stock_code"]: r for r in _table_rows(pg_test, "zt_pool", TODAY)}
        assert set(db_rows) == {"603986", "000555"}
        assert db_rows["603986"]["pool_type"] == "zt"
        assert db_rows["603986"]["stock_name"] == "后写覆盖"


class TestLimitpoolCli:
    def test_limitpool_happy_path_uses_fuyao(self, pg_test, monkeypatch, capsys):
        fake = _install_fake(monkeypatch, FakeFuyaoAdapter())
        rc = scheduler.main(["limitpool", "--date", TODAY])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["job"] == "limitpool"
        assert out["trade_date"] == TODAY
        assert out["failed_sections"] == []
        assert out["sections"]["zt_pool"]["source"] == "fuyao"
        assert out["sections"]["zt_pool"]["rows"] == 2
        assert out["sections"]["strong_stocks"]["source"] == "selfcalc"
        assert fake.calls == 1

    def test_limitpool_upstream_error_exit_1(self, pg_test, monkeypatch, capsys):
        _install_fake(monkeypatch, FakeFuyaoAdapter(
            exc=FetchError("fuyao 今日额度已达上限（HTTP 429 code=4001 daily_limited）")))
        rc = scheduler.main(["limitpool", "--date", TODAY])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert out["failed_sections"] == ["zt_pool"]
        assert out["sections"]["zt_pool"]["status"] == "error"
        assert out["sections"]["zt_pool"]["error_kind"] == "fetch_failed"

    def test_production_path_does_not_call_old_ths_adapter(
        self, pg_test, monkeypatch, capsys
    ):
        """旧 dataapi 封装不再被自动采集调用（ADR 0024 §2）。"""
        def _forbidden(*a, **k):
            raise AssertionError("生产路径不得调用旧 dataapi ThsAdapter")

        monkeypatch.setattr(ths_adapter, "ThsAdapter", _forbidden)
        _install_fake(monkeypatch, FakeFuyaoAdapter())
        rc = scheduler.main(["limitpool", "--date", TODAY])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["sections"]["zt_pool"]["source"] == "fuyao"

    def test_limitpool_probe_uses_fuyao_probe(self, pg_test, monkeypatch, capsys):
        monkeypatch.setattr(
            fuyao_adapter, "probe",
            lambda: {"reachable": True, "banned": False,
                     "detail": "HTTP 200，code=0，涨停池接口正常（page=1&size=1）"},
        )
        monkeypatch.setattr(
            ths_adapter, "probe",
            lambda: pytest.fail("--probe 已改探 fuyao，不得调用旧 THS 页面探测"),
        )
        rc = scheduler.main(["limitpool", "--probe"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["job"] == "limitpool"
        assert out["mode"] == "probe"
        assert out["reachable"] is True
        assert out["banned"] is False

    def test_limitpool_probe_unreachable_exit_1(self, pg_test, monkeypatch, capsys):
        monkeypatch.setattr(
            fuyao_adapter, "probe",
            lambda: {"reachable": False, "banned": False,
                     "detail": "fuyao 配置错误：未设置 HITHINK_FINANCE_API_KEY"},
        )
        rc = scheduler.main(["limitpool", "--probe"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["reachable"] is False
        assert out["mode"] == "probe"

    def test_limitpool_probe_real_fuyao_with_stubbed_http(
        self, pg_test, monkeypatch, capsys
    ):
        monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, "test-key")
        _stub_urlopen(monkeypatch, (200, json.dumps(_payload())))
        rc = scheduler.main(["limitpool", "--probe"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["reachable"] is True
        assert out["banned"] is False


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    """默认给足 Key 并把 .env 定位钉到不存在的文件（缺 Key 用例自行 delenv）。"""
    monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, "test-key")
    _absent_env_file(monkeypatch, tmp_path)

