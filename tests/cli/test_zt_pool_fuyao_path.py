"""zt_pool 换源同花顺官方 fuyao REST 的生产路径测试（issue #269/#271，ADR 0024）。

生产路径（adapters=None，未注入适配器）走 tools_board 的 `_zt_pool_section`：
FuyaoAdapter 逐池抓取三池（zt 涨停 / dt 跌停 / zb 炸板，各自独立成败）+
`replace_zt_pool_day` 按 (trade_date, pool_type) 整日整池替换。真实 FuyaoAdapter
以 monkeypatch 换成脚本 fake（或把 `urllib.request.urlopen` 打桩成离线响应），
不触网；落库断言打真实 PG 测试库。

fixture：zt `tests/fixtures/fuyao/limit_up_pool.json` 手写自官方文档响应示例；
dt `limit_down_pool.json` / zb `limit_break_pool.json` **按 2026-12-19 实测响应
形状手写**（zb 的 `first_seal_time`/`last_seal_time` 官方文档未列，实测有），
均非录制响应——真实响应核对留 #272。

覆盖：三池行集落库（列值/单位/时间格式 + 无源列 NULL + ST 原样）、单池失败
（partial_error，其余池照常落库）、三池全失败（连接级触发核心 section 中止线）、
只补缺的行级守卫（已有行的池跳过不覆盖 / 缺失池才抓，issue #290；整日整池替换
的 repository 边界见 `TestReplaceZtPoolDay`）、缺 Key 与上游 2003 为配置错误
（三池皆失败、整次采集报错、不写任何行）、limitpool CLI 与 `--probe` 改探 fuyao
的形状与退出码（区间回补入口 `--start/--end` 见 `test_zt_pool_backfill.py`）。
"""

import json
import urllib.error
import urllib.parse

import psycopg2
import pytest

from qstock_cli import scheduler
from qstock_cli.adapters import fuyao_adapter, ths_adapter
from qstock_cli.adapters.fuyao_adapter import map_pool_rows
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

POOL_FIXTURES = {
    "zt": "limit_up_pool.json",
    "dt": "limit_down_pool.json",
    "zb": "limit_break_pool.json",
}
POOLS = ("zt", "dt", "zb")
ZT_CODES = {"603986", "000555"}
DT_CODES = {"603009", "000826"}
ZB_CODES = {"002242", "002256"}


def _payload(pool_or_name: str = "zt") -> dict:
    name = POOL_FIXTURES.get(pool_or_name, pool_or_name)
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _fixture_rows(pool: str = "zt") -> list[dict]:
    """fixture item[] → 已映射的 22 列行（每池 2 行；默认 zt）。"""
    return map_pool_rows(_payload(pool)["data"]["item"], pool)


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
    """协议级 fake：按池 fetch_{zt,dt,zb}_pool 返回已映射行；异常脚本模拟上游/配置错误。

    `pool_rows` / `pool_exc` 按池覆盖（缺省各池返回自身 fixture 行；`pool_rows`
    值为 None 表示该池 `rows is None` 保留旧行）；`rows` / `exc` 为历史单池用例的
    简写（`rows` 只作用于 zt，`exc` 对所有池抛出）。
    """

    name = "fuyao"

    def __init__(self, rows=None, exc=None, pool_rows=None, pool_exc=None):
        self._rows = rows
        self._exc = exc
        self._pool_rows = dict(pool_rows or {})
        self._pool_exc = dict(pool_exc or {})
        self.calls = 0
        self.calls_by_pool: dict[str, int] = {}

    def _fetch(self, pool: str, trade_date: str):
        self.calls += 1
        self.calls_by_pool[pool] = self.calls_by_pool.get(pool, 0) + 1
        if pool in self._pool_exc:
            raise self._pool_exc[pool]
        if self._exc is not None:
            raise self._exc
        if pool in self._pool_rows:
            return self._pool_rows[pool]
        if pool == "zt" and self._rows is not None:
            return self._rows
        return _fixture_rows(pool)

    def fetch_zt_pool(self, trade_date):
        return self._fetch("zt", trade_date)

    def fetch_dt_pool(self, trade_date):
        return self._fetch("dt", trade_date)

    def fetch_zb_pool(self, trade_date):
        return self._fetch("zb", trade_date)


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


def _stub_urlopen(monkeypatch, outcome=None, *, by_path=None) -> list[str]:
    """把真实 FuyaoAdapter 的 HTTP 层打桩。

    `outcome` 为 (status, body) 或异常 → 对所有 URL 固定返回（历史用法）；
    `by_path` 为 {URL path: outcome | callable(req) -> outcome} 按 path 分派——
    section 会依次打三池端点，按 path 分派才能各池给不同响应。返回值记录每次
    请求的完整 URL。
    """
    routes = dict(by_path or {})
    seen: list[str] = []

    def _resolve(entry, req):
        if callable(entry) and not isinstance(entry, BaseException):
            return entry(req)
        return entry

    def _urlopen(req, timeout=None):
        seen.append(req.full_url)
        path = urllib.parse.urlparse(req.full_url).path
        entry = _resolve(routes.get(path, outcome), req)
        if entry is None:
            raise AssertionError(f"未配置响应的 URL path: {path}")
        if isinstance(entry, BaseException):
            raise entry
        status, body = entry
        return _FakeResponse(status, body)

    monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", _urlopen)
    return seen


def _absent_env_file(monkeypatch, tmp_path) -> None:
    """把 `.env` 定位钉到不存在的文件：避免本机仓库根 .env 渗入缺 Key 用例。"""
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))


class TestZtPoolFuyaoPath:
    def test_three_pools_land_with_fuyao_columns_and_source(
        self, pg_test, monkeypatch
    ):
        fake = _install_fake(monkeypatch, FakeFuyaoAdapter())
        result = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        assert result["status"] == "ok"
        assert result["failed_sections"] == []
        section = result["sections"]["zt_pool"]
        assert section["status"] == "ok"
        assert section["source"] == "fuyao"
        assert section["rows"] == 6  # 三池各 2 行之和
        assert "partial_error" not in section
        assert fake.calls_by_pool == {"zt": 1, "dt": 1, "zb": 1}

        rows = _table_rows(pg_test, "zt_pool", TODAY)
        assert len(rows) == 6
        assert {r["pool_type"] for r in rows} == {"zt", "dt", "zb"}
        by_key = {(r["pool_type"], r["stock_code"]): r for r in rows}
        assert {c for p, c in by_key if p == "zt"} == ZT_CODES
        assert {c for p, c in by_key if p == "dt"} == DT_CODES
        assert {c for p, c in by_key if p == "zb"} == ZB_CODES

        first = by_key[("zt", "603986")]
        assert first["stock_name"] == "兆易创新"
        assert first["latest_price"] == pytest.approx(118.23)
        assert first["change_percent"] == pytest.approx(10.0008)
        assert first["limit_up_time"] == "093400"  # HH:MM → HHMMSS
        assert first["consecutive_boards"] == 2
        assert first["sealed_amount"] == pytest.approx(12345.678912)  # 元 → 万元
        assert first["reason_type"] == "存储芯片"
        # #270 新列：zt 有源四列（保留 False）+ 无源两列 NULL
        assert first["is_st"] is False
        assert first["is_new"] is False
        assert first["max_sealed_amount"] == pytest.approx(23456.789012)  # 元 → 万元
        assert first["continue_day_text"] == "2连板"
        assert first["turnover_rate"] is None  # zt 接口无换手率字段
        assert first["last_limit_time"] is None  # zt 只有单一 limit_up_time

        second = by_key[("zt", "000555")]
        assert second["limit_up_time"] == "145700"
        assert second["consecutive_boards"] == 1
        assert second["sealed_amount"] == pytest.approx(6800.0)
        assert second["reason_type"] is None
        assert second["is_st"] is False
        assert second["is_new"] is True
        assert second["max_sealed_amount"] == pytest.approx(6800.0)
        assert second["continue_day_text"] == "首板"
        assert second["turnover_rate"] is None
        assert second["last_limit_time"] is None

        # dt：first_limit_time → limit_up_time；无源列 NULL
        dt_first = by_key[("dt", "603009")]
        assert dt_first["stock_name"] == "北特科技"
        assert dt_first["latest_price"] == pytest.approx(71.87)
        assert dt_first["change_percent"] == pytest.approx(-10.005)
        assert dt_first["limit_up_time"] == "134100"
        assert dt_first["turnover_rate"] == pytest.approx(8.8301)
        assert dt_first["last_limit_time"] == "143300"
        dt_second = by_key[("dt", "000826")]
        assert dt_second["stock_name"] == "*ST启环"  # 官方池含 ST，不伪造过滤
        assert dt_second["limit_up_time"] == "092500"
        assert dt_second["turnover_rate"] == pytest.approx(0.1895)
        assert dt_second["last_limit_time"] == "092500"
        for row in (dt_first, dt_second):
            for column in ("consecutive_boards", "sealed_amount", "reason_type",
                           "zb_info", "amount", "zt_price", "limit_up_type",
                           "volume", "industry", "dt_price", "is_st", "is_new",
                           "max_sealed_amount", "continue_day_text"):
                assert row[column] is None, (row["stock_code"], column)

        # zb：open_times → zb_info 文本；turnover 元 ÷ 10000 → 万元；
        # first_seal_time（实测字段）→ limit_up_time
        zb_first = by_key[("zb", "002242")]
        assert zb_first["stock_name"] == "九阳股份"
        assert zb_first["limit_up_time"] == "102500"
        assert zb_first["zb_info"] == "2"
        assert zb_first["amount"] == pytest.approx(442137.54)
        assert zb_first["turnover_rate"] == pytest.approx(16.9388)
        assert zb_first["last_limit_time"] == "112900"  # last_seal_time 11:29
        zb_second = by_key[("zb", "002256")]
        assert zb_second["limit_up_time"] == "093700"
        assert zb_second["zb_info"] == "1"
        assert zb_second["amount"] == pytest.approx(31793.793)
        assert zb_second["turnover_rate"] == pytest.approx(6.4557)
        assert zb_second["last_limit_time"] == "093900"  # last_seal_time 09:39
        for row in (zb_first, zb_second):
            for column in ("consecutive_boards", "sealed_amount", "reason_type",
                           "zt_price", "limit_up_type", "volume", "industry",
                           "dt_price", "is_st", "is_new", "max_sealed_amount",
                           "continue_day_text"):
                assert row[column] is None, (row["stock_code"], column)

        # 台账：单次 ok 行，source=fuyao，rows 为三池之和
        (log,) = _ledger(pg_test)
        assert log["status"] == "ok"
        assert log["source"] == "fuyao"
        assert log["rows"] == 6

    def test_single_pool_failure_keeps_other_pools_and_reports_partial_error(
        self, pg_test, monkeypatch
    ):
        """三池独立成败：dt 连接级失败不拖垮 zt/zb，失败进 partial_error。"""
        _install_fake(monkeypatch, FakeFuyaoAdapter(
            pool_exc={"dt": urllib.error.URLError("dt no route")}))
        result = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        assert result["status"] == "ok"
        assert result["failed_sections"] == []
        section = result["sections"]["zt_pool"]
        assert section["status"] == "ok"
        assert section["source"] == "fuyao"
        assert section["rows"] == 4  # zt 2 + zb 2
        assert section["partial_error"].startswith("dt: ")
        assert "dt" in section["partial_error"]

        rows = _table_rows(pg_test, "zt_pool", TODAY)
        assert {r["pool_type"] for r in rows} == {"zt", "zb"}
        assert {r["stock_code"] for r in rows if r["pool_type"] == "zt"} == ZT_CODES
        assert {r["stock_code"] for r in rows if r["pool_type"] == "zb"} == ZB_CODES
        assert [r for r in rows if r["pool_type"] == "dt"] == []

        (log,) = _ledger(pg_test)
        assert log["status"] == "ok"
        assert log["rows"] == 4
        assert "partial_error" in log["detail"]
        assert "dt" in log["detail"]

    def test_existing_pool_rows_are_skipped_and_missing_pool_filled(
        self, pg_test, monkeypatch
    ):
        """只补缺的（issue #290）：已有行的池不重抓不覆盖，缺失池才补；其他日期不动。

        旧语义（#269 首版）是「无台账 ok 行就整日重抓 + 整日整池替换」；#290 起
        守卫改为**行级**：某池当日已有行即跳过上游、不覆盖既有行。整日整池替换
        的边界（None 保留 / 空列表删空 / last-wins 去重）仍由
        `TestReplaceZtPoolDay` 在 repository 层覆盖。
        """
        _seed_rows(pg_test, [
            _old_row("600001"), _old_row("600002"),
            _old_row("600004", pool_type="dt"),
        ])
        _seed_rows(pg_test, [_old_row("600009")], trade_date=OTHER_DAY)
        fake = _install_fake(monkeypatch, FakeFuyaoAdapter(
            rows=_fixture_rows("zt")[:1]))
        result = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        section = result["sections"]["zt_pool"]
        assert section["status"] == "ok"
        # 只有 zb 池缺行 → 只打 zb 一个上游请求
        assert fake.calls_by_pool == {"zb": 1}
        assert section["fetched_pools"] == ["zb"]
        assert section["skipped_pools"] == ["zt", "dt"]
        assert section["written_rows"] == 2
        assert section["rows"] == 5  # 既有 3 行 + 新补 2 行
        assert "skip: zt,dt" in _ledger(pg_test)[0]["detail"]
        today_rows = _table_rows(pg_test, "zt_pool", TODAY)
        zt_rows = [r for r in today_rows if r["pool_type"] == "zt"]
        assert sorted(r["stock_code"] for r in zt_rows) == ["600001", "600002"]
        assert all(r["stock_name"].startswith("旧行") for r in zt_rows)  # 未被覆盖
        dt_rows = [r for r in today_rows if r["pool_type"] == "dt"]
        assert [r["stock_code"] for r in dt_rows] == ["600004"]
        zb_rows = [r for r in today_rows if r["pool_type"] == "zb"]
        assert {r["stock_code"] for r in zb_rows} == ZB_CODES
        conn = psycopg2.connect(pg_test)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date, pool_type, stock_code FROM zt_pool"
            )
            all_rows = cur.fetchall()
        conn.close()
        assert (OTHER_DAY, "zt", "600009") in all_rows

    def test_empty_fetch_with_no_existing_rows_records_empty(self, pg_test, monkeypatch):
        """当日无行且三池上游确认 0 家 → 空台账（既有 empty 语义不变）。"""
        _install_fake(monkeypatch, FakeFuyaoAdapter(
            pool_rows={"zt": [], "dt": [], "zb": []}))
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
        # 守卫按行判（#290）：zt 池当日已有行被跳过，只有缺失的 dt/zb 两池发过请求
        # → 两池皆失败（各自聚合）→ attempted_sources 合并两池、段仍按 error 上报
        assert len(section["attempted_sources"]) == 2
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
        seen = _stub_urlopen(monkeypatch, (403, body))
        result = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        assert result["status"] == "error"
        assert result["failed_sections"] == ["zt_pool"]
        section = result["sections"]["zt_pool"]
        assert section["status"] == "error"
        assert "2003" in section["error"]
        assert "配置错误" in section["error"]
        # 三池各打一次（2003 致命不重试）
        assert len(seen) == 3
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
        assert section["status"] == "error"
        assert section["error_kind"] == "upstream_unreachable"
        assert len(section["attempted_sources"]) == 3  # 三池各一条聚合
        assert section["retry_advice"]
        assert "fuyao" in section["retry_advice"]
        assert _table_rows(pg_test, "zt_pool", TODAY) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"
        assert log["error_kind"] == "upstream_unreachable"

    def test_all_pools_connection_failure_via_fake_triggers_core_fail_fast(
        self, pg_test, monkeypatch
    ):
        """fake 三池全连接级失败：段 error + upstream_unreachable + retry_advice。"""
        _install_fake(monkeypatch, FakeFuyaoAdapter(
            exc=urllib.error.URLError("no route")))
        result = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        assert result["status"] == "error"
        assert result["error_kind"] == "upstream_unreachable"
        section = result["sections"]["zt_pool"]
        assert section["status"] == "error"
        assert section["error_kind"] == "upstream_unreachable"
        assert section["retry_advice"]
        assert "fuyao" in section["retry_advice"]
        assert section["rows"] == 0
        assert _table_rows(pg_test, "zt_pool", TODAY) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"
        assert log["error_kind"] == "upstream_unreachable"

    def test_real_adapter_paginates_through_stubbed_http(
        self, pg_test, monkeypatch
    ):
        """真实 FuyaoAdapter 路径：HTTP 层按 URL path 分派（zt 两页，dt/zb 单页）。"""
        monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, "test-key")
        page1 = _payload("zt")
        page1["data"]["pagination"].update({"total": 3, "pages": 2, "page": 1})
        page2 = _payload("zt")
        third = dict(page2["data"]["item"][1], ticker="300750", thscode="300750.SZ",
                     name="示例第三只")
        page2["data"]["item"] = [third]  # 第二页 1 只新代码（不与第一页重复）
        page2["data"]["pagination"].update({"total": 3, "pages": 2, "page": 2})
        zt_responses = [(200, json.dumps(page1)), (200, json.dumps(page2))]
        paths = fuyao_adapter.POOL_PATHS
        _stub_urlopen(monkeypatch, by_path={
            paths["zt"]: lambda req: zt_responses.pop(0),
            paths["dt"]: (200, json.dumps(_payload("dt"))),
            paths["zb"]: (200, json.dumps(_payload("zb"))),
        })
        real_cls = fuyao_adapter.FuyaoAdapter
        monkeypatch.setattr(
            fuyao_adapter, "FuyaoAdapter",
            lambda *a, **k: real_cls(*a, sleep=lambda _s: None, **k),
        )
        result = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        section = result["sections"]["zt_pool"]
        assert section["source"] == "fuyao"
        assert section["rows"] == 7  # zt 3（两页）+ dt 2 + zb 2
        assert not zt_responses  # zt 两页都取完
        assert len(_table_rows(pg_test, "zt_pool", TODAY)) == 7

    def test_daily_once_guard_skips_second_run(self, pg_test, monkeypatch):
        _install_fake(monkeypatch, FakeFuyaoAdapter())
        first = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        assert first["sections"]["zt_pool"]["rows"] == 6
        fake = _install_fake(monkeypatch, FakeFuyaoAdapter())
        second = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        section = second["sections"]["zt_pool"]
        assert section["status"] == "ok"
        assert section["rows"] == 6
        assert "每日一次" in section["note"]
        assert fake.calls == 0  # 第二次未打上游（三池都不发请求）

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
        assert out["sections"]["zt_pool"]["rows"] == 6
        assert out["sections"]["strong_stocks"]["source"] == "selfcalc"
        assert fake.calls_by_pool == {"zt": 1, "dt": 1, "zb": 1}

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
