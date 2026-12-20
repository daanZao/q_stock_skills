"""hot_pool 热榜快照落库与 `qstock-scheduler hotpool` CLI 测试（issue #292，ADR 0025）。

生产路径 FuyaoAdapter 以 monkeypatch 换成脚本 fake 或打桩 `urllib.request.urlopen`
（不触网）；落库断言打真实 PG 测试库。fixture `tests/fixtures/fuyao/hot_stock_list.json`
/ `skyrocket_list.json` 按 2026-12-19 一手调研字段形状手写（非真实响应录制）。

覆盖：两榜落库（8 列 + snap_ts + 台账）、同日重跑覆盖当日快照 / 跨日隔离、单榜失败
partial_error、两榜全败（连接级 upstream_unreachable + retry_advice + 旧行保留）、
缺 Key 与上游 2003 配置错误（不写任何行）、空榜 empty 语义、未知 list_types 预拒、
真实适配器路径经打桩 HTTP（按 path 分派）、缺 ticker 整榜拒绝、CLI 输出形状与退出码
（含 `--list`）、`replace_hot_pool_day` 边界。
"""

import json
import urllib.error
import urllib.parse

import psycopg2
import pytest

from qstock_cli import scheduler, tools_hot
from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import map_hot_list_rows
from qstock_cli.repository import replace_hot_pool_day
from qstock_cli.tools_hot import fetch_hot_pool
from qstock_core.domain.errors import FetchError
from qstock_core.domain.fields import HOT_POOL_FIELDS
from qstock_core.read_model.ledger import select_collection_log
from tests.support.fixtures import fixtures

TODAY = "20261219"   # 自然日（周六，非交易日也照常落快照）
OTHER_DAY = "20261218"
FIXTURES = fixtures("fuyao")
SNAP_TS = 1797687097672
HOT_FIXTURE = "hot_stock_list.json"
SKY_FIXTURE = "skyrocket_list.json"
HOT_CODES = {"600418", "000158", "300750"}
SKY_CODES = {"688981", "002594"}


def _payload(name: str = HOT_FIXTURE) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _fixture_rows(list_type: str = "hot") -> list[dict]:
    name = HOT_FIXTURE if list_type == "hot" else SKY_FIXTURE
    return map_hot_list_rows(_payload(name)["data"]["item"], list_type, SNAP_TS)


def _table_rows(pg_test, snap_date: str = TODAY) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM hot_pool WHERE snap_date = %s ORDER BY list_type, rank",
            (snap_date,),
        )
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    conn.close()
    return rows


def _ledger(pg_test, snap_date: str = TODAY) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    rows = select_collection_log(conn, trade_date=snap_date, section="hot_pool",
                                 limit=20)
    conn.close()
    return rows


class FakeHotAdapter:
    """协议级 fake：`fetch_hot_list(list_type)` 返回已映射行；异常脚本模拟上游/配置错误。"""

    name = "fuyao"

    def __init__(self, rows_by_type=None, exc_by_type=None):
        self._rows_by_type = dict(rows_by_type or {})
        self._exc_by_type = dict(exc_by_type or {})
        self.calls: list[str] = []

    def fetch_hot_list(self, list_type: str):
        self.calls.append(list_type)
        if list_type in self._exc_by_type:
            raise self._exc_by_type[list_type]
        if list_type in self._rows_by_type:
            return self._rows_by_type[list_type]
        return _fixture_rows(list_type)


def _install_fake(monkeypatch, adapter: FakeHotAdapter) -> FakeHotAdapter:
    """替换 `tools_hot` 内 `from .adapters.fuyao_adapter import FuyaoAdapter`。"""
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


def _stub_urlopen(monkeypatch, *, by_path=None, outcome=None) -> list[str]:
    """把真实 FuyaoAdapter 的 HTTP 层打桩：按 URL path 分派响应，返回每次完整 URL。"""
    routes = dict(by_path or {})
    seen: list[str] = []

    def _urlopen(req, timeout=None):
        seen.append(req.full_url)
        path = urllib.parse.urlparse(req.full_url).path
        entry = routes.get(path, outcome)
        if entry is None:
            raise AssertionError(f"未配置响应的 URL path: {path}")
        if isinstance(entry, BaseException):
            raise entry
        status, body = entry
        return _FakeResponse(status, body)

    monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", _urlopen)
    return seen


def _install_real_adapter(monkeypatch) -> None:
    """保留真实 FuyaoAdapter，但把 sleep 置空（不真睡、不读墙钟）。"""
    real_cls = fuyao_adapter.FuyaoAdapter
    monkeypatch.setattr(
        fuyao_adapter, "FuyaoAdapter",
        lambda *a, **k: real_cls(*a, sleep=lambda _s: None, **k),
    )


def _absent_env_file(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    """默认给足 Key、钉死 .env 定位、并把快照日期钉为固定自然日（不读墙钟）。"""
    monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, "test-key")
    _absent_env_file(monkeypatch, tmp_path)
    monkeypatch.setattr(tools_hot, "today_str", lambda: TODAY)


class TestFetchHotPoolTool:
    def test_two_lists_land_as_snapshot_with_all_columns_and_ledger(
        self, pg_test, monkeypatch
    ):
        fake = _install_fake(monkeypatch, FakeHotAdapter())
        result = fetch_hot_pool()
        assert result["status"] == "ok"
        assert result["snap_date"] == TODAY
        assert result["snap_date_origin"] == "today"
        assert result["source"] == "fuyao"
        assert result["rows"] == 5  # hot 3 + skyrocket 2
        assert result["lists"]["hot"] == {"status": "ok", "rows": 3}
        assert result["lists"]["skyrocket"] == {"status": "ok", "rows": 2}
        assert "partial_error" not in result
        assert fake.calls == ["hot", "skyrocket"]  # 串行、按 HOT_LIST_TYPES 顺序

        rows = _table_rows(pg_test)
        assert len(rows) == 5
        assert {r["snap_date"] for r in rows} == {TODAY}
        assert {r["list_type"] for r in rows} == {"hot", "skyrocket"}
        by_key = {(r["list_type"], r["stock_code"]): r for r in rows}
        assert {c for lt, c in by_key if lt == "hot"} == HOT_CODES
        assert {c for lt, c in by_key if lt == "skyrocket"} == SKY_CODES

        first = by_key[("hot", "600418")]
        assert first["stock_name"] == "江淮汽车"
        assert first["rank"] == 1
        assert first["heat"] == "5592066"  # text 原串
        assert first["rank_change"] == 4
        assert first["rank_trend"] == "up"
        assert first["snap_ts"] == SNAP_TS
        sky_null = by_key[("skyrocket", "002594")]
        assert sky_null["rank_change"] is None  # 上游 null → NULL
        assert sky_null["rank_trend"] == "unknown"
        assert set(rows[0]) >= set(HOT_POOL_FIELDS) | {"snap_date", "created_at"}

        (log,) = _ledger(pg_test)
        assert log["status"] == "ok"
        assert log["source"] == "fuyao"
        assert log["rows"] == 5
        assert "hot: rows=3" in log["detail"]
        assert "skyrocket: rows=2" in log["detail"]

    def test_rerun_same_day_replaces_snapshot_and_other_day_is_isolated(self, pg_test):
        fetch_hot_pool(adapter=FakeHotAdapter())
        assert len(_table_rows(pg_test)) == 5
        # 跨日：另一自然日独立落库，不动 TODAY 的行
        other = fetch_hot_pool(snap_date=OTHER_DAY, adapter=FakeHotAdapter(
            rows_by_type={"hot": _fixture_rows("hot")[:1], "skyrocket": []}))
        assert other["status"] == "ok"
        assert other["snap_date"] == OTHER_DAY
        assert other["snap_date_origin"] == "param"
        assert len(_table_rows(pg_test, OTHER_DAY)) == 1
        assert len(_table_rows(pg_test, TODAY)) == 5
        # 同日重跑（榜单变化、行数变少）：当日旧行消失，不留幽灵行
        rerun = fetch_hot_pool(adapter=FakeHotAdapter(
            rows_by_type={"hot": _fixture_rows("hot")[:1], "skyrocket": []}))
        assert rerun["status"] == "ok"
        assert rerun["rows"] == 1
        today_rows = _table_rows(pg_test, TODAY)
        assert [(r["list_type"], r["stock_code"]) for r in today_rows] == [
            ("hot", "600418")
        ]
        assert len(_table_rows(pg_test, OTHER_DAY)) == 1  # 跨日不受影响
        statuses = [log["status"] for log in _ledger(pg_test)]
        assert statuses == ["ok", "ok"]

    def test_single_list_failure_keeps_other_list_and_reports_partial_error(
        self, pg_test, monkeypatch
    ):
        _install_fake(monkeypatch, FakeHotAdapter(
            exc_by_type={"skyrocket": urllib.error.URLError("sky no route")}))
        result = fetch_hot_pool()
        assert result["status"] == "ok"
        assert result["rows"] == 3
        assert result["lists"]["hot"] == {"status": "ok", "rows": 3}
        assert result["lists"]["skyrocket"]["status"] == "error"
        assert result["partial_error"].startswith("skyrocket: ")
        assert "sky no route" in result["partial_error"]
        rows = _table_rows(pg_test)
        assert {r["list_type"] for r in rows} == {"hot"}
        (log,) = _ledger(pg_test)
        assert log["status"] == "ok"
        assert log["rows"] == 3
        assert "partial_error" in log["detail"]
        assert "skyrocket" in log["detail"]

    def test_all_lists_connection_failure_is_upstream_unreachable_and_keeps_old_rows(
        self, pg_test, monkeypatch
    ):
        fetch_hot_pool(adapter=FakeHotAdapter())
        assert len(_table_rows(pg_test)) == 5
        _install_fake(monkeypatch, FakeHotAdapter(exc_by_type={
            "hot": urllib.error.URLError("hot no route"),
            "skyrocket": urllib.error.URLError("sky no route"),
        }))
        result = fetch_hot_pool()
        assert result["status"] == "error"
        assert result["error_kind"] == "upstream_unreachable"
        assert result["retry_advice"]
        assert "fuyao" in result["retry_advice"]
        assert len(result["attempted_sources"]) == 2
        assert {a["failure_kind"] for a in result["attempted_sources"]} == {"connection"}
        # 全败不写任何行：既有快照原样保留
        assert len(_table_rows(pg_test)) == 5
        logs = _ledger(pg_test)
        assert [log["status"] for log in logs] == ["error", "ok"]

    def test_all_lists_business_failure_is_fetch_failed(self, pg_test, monkeypatch):
        _install_fake(monkeypatch, FakeHotAdapter(exc_by_type={
            "hot": FetchError("fuyao 今日额度已达上限（HTTP 429 code=4001 daily_limited）"),
            "skyrocket": FetchError("fuyao 今日额度已达上限（HTTP 429 code=4001 daily_limited）"),
        }))
        result = fetch_hot_pool()
        assert result["status"] == "error"
        assert result["error_kind"] == "fetch_failed"
        assert "retry_advice" not in result
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"
        assert log["error_kind"] == "fetch_failed"

    def test_empty_lists_clear_day_rows_and_record_empty(self, pg_test, monkeypatch):
        fetch_hot_pool(adapter=FakeHotAdapter())
        assert len(_table_rows(pg_test)) == 5
        _install_fake(monkeypatch, FakeHotAdapter(rows_by_type={"hot": [], "skyrocket": []}))
        result = fetch_hot_pool()
        assert result["status"] == "ok"
        assert result["rows"] == 0
        assert result["empty_kind"] == "no_data_for_date"
        assert result["note"]
        assert _table_rows(pg_test) == []
        logs = _ledger(pg_test)
        assert logs[0]["status"] == "empty"
        assert logs[0]["error_kind"] == "no_data_for_date"

    def test_missing_api_key_is_config_error_without_request_or_rows(
        self, pg_test, monkeypatch, tmp_path
    ):
        monkeypatch.delenv(fuyao_adapter.API_KEY_ENV, raising=False)
        _absent_env_file(monkeypatch, tmp_path)
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("缺 Key 时不得发任何请求"),
        )
        result = fetch_hot_pool()
        assert result["status"] == "error"
        assert result["error_kind"] == "fetch_failed"  # 非连接级，但整次采集报错
        assert fuyao_adapter.API_KEY_ENV in result["error"]
        assert "配置错误" in result["error"]
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"
        assert log["source"] == "fuyao"

    def test_upstream_2003_config_error_fails_whole_run_and_writes_nothing(
        self, pg_test, monkeypatch
    ):
        body = json.dumps({"code": 2003, "message": "permission denied",
                           "request_id": "x", "data": None})
        seen = _stub_urlopen(monkeypatch, outcome=(403, body))
        result = fetch_hot_pool()
        assert result["status"] == "error"
        assert "2003" in result["error"]
        assert "配置错误" in result["error"]
        assert len(seen) == 2  # 两榜各打一次（2003 致命不重试）
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"

    def test_unknown_or_duplicate_list_types_rejected_before_connect(self, pg_test):
        bad = fetch_hot_pool(list_types=["bogus"])
        assert bad["status"] == "error"
        assert "list_types" in bad["error"]
        dup = fetch_hot_pool(list_types=["hot", "hot"])
        assert dup["status"] == "error"
        empty = fetch_hot_pool(list_types=[])
        assert empty["status"] == "error"
        assert _table_rows(pg_test) == []
        assert _ledger(pg_test) == []  # 预拒不入台账

    def test_real_adapter_path_through_stubbed_http_by_list(self, pg_test, monkeypatch):
        _install_real_adapter(monkeypatch)
        seen = _stub_urlopen(monkeypatch, by_path={
            fuyao_adapter.HOT_LIST_PATHS["hot"]: (200, json.dumps(_payload(HOT_FIXTURE))),
            fuyao_adapter.HOT_LIST_PATHS["skyrocket"]: (
                200, json.dumps(_payload(SKY_FIXTURE))),
        })
        result = fetch_hot_pool()
        assert result["status"] == "ok"
        assert result["rows"] == 5
        assert len(seen) == 2
        queries = [
            {k: v[0] for k, v in urllib.parse.parse_qs(
                urllib.parse.urlparse(url).query).items()}
            for url in seen
        ]
        assert all(q == {"period": "day", "limit": "100"} for q in queries)
        # 两榜各取响应 data.timestamp 原值作 snap_ts（fixture 各一个值，不读本地时钟）
        assert {r["snap_ts"] for r in _table_rows(pg_test)} == {SNAP_TS, SNAP_TS + 1}

    def test_missing_ticker_rejects_only_that_list(self, pg_test, monkeypatch):
        _install_real_adapter(monkeypatch)
        broken = _payload(HOT_FIXTURE)
        broken["data"]["item"] = [{"ticker": "600418"}, {"name": "缺代码"}]
        _stub_urlopen(monkeypatch, by_path={
            fuyao_adapter.HOT_LIST_PATHS["hot"]: (200, json.dumps(broken)),
            fuyao_adapter.HOT_LIST_PATHS["skyrocket"]: (
                200, json.dumps(_payload(SKY_FIXTURE))),
        })
        result = fetch_hot_pool()
        assert result["status"] == "ok"
        assert result["rows"] == 2  # 只有 skyrocket 落库
        assert result["partial_error"].startswith("hot: ")
        assert "缺 ticker" in result["partial_error"]
        rows = _table_rows(pg_test)
        assert {r["list_type"] for r in rows} == {"skyrocket"}


class TestReplaceHotPoolDay:
    """整日整榜替换的边界（ADR 0025）：None 保留旧行 / 空列表删空该日该榜。"""

    def _seed(self, pg_test, rows: list[dict], snap_date: str = TODAY,
              list_type: str = "hot") -> None:
        conn = psycopg2.connect(pg_test)
        try:
            replace_hot_pool_day(conn, snap_date, list_type, rows)
        finally:
            conn.close()

    def test_rows_none_keeps_old_rows_untouched(self, pg_test):
        self._seed(pg_test, _fixture_rows("hot"))
        conn = psycopg2.connect(pg_test)
        try:
            written = replace_hot_pool_day(conn, TODAY, "hot", None)
        finally:
            conn.close()
        assert written == 0
        assert {r["stock_code"] for r in _table_rows(pg_test)} == HOT_CODES

    def test_empty_list_clears_only_that_day_and_list(self, pg_test):
        self._seed(pg_test, _fixture_rows("hot"), TODAY, "hot")
        self._seed(pg_test, _fixture_rows("skyrocket"), TODAY, "skyrocket")
        self._seed(pg_test, _fixture_rows("hot"), OTHER_DAY, "hot")
        conn = psycopg2.connect(pg_test)
        try:
            written = replace_hot_pool_day(conn, TODAY, "hot", [])
        finally:
            conn.close()
        assert written == 0
        remaining = sorted(
            (r["snap_date"], r["list_type"], r["stock_code"]) for r in _table_rows(pg_test)
            + _table_rows(pg_test, OTHER_DAY)
        )
        assert remaining == sorted([
            (TODAY, "skyrocket", "688981"),
            (TODAY, "skyrocket", "002594"),
            (OTHER_DAY, "hot", "600418"),
            (OTHER_DAY, "hot", "000158"),
            (OTHER_DAY, "hot", "300750"),
        ])

    def test_replaces_with_dedup_and_list_type_from_argument(self, pg_test):
        self._seed(pg_test, _fixture_rows("hot")[:1])
        rows = [
            dict(_fixture_rows("hot")[0], list_type="bogus"),  # 脏值不生效：以入参为准
            dict(_fixture_rows("hot")[0], stock_name="后写覆盖"),  # 同代码 last-wins
            _fixture_rows("hot")[1],
        ]
        conn = psycopg2.connect(pg_test)
        try:
            written = replace_hot_pool_day(conn, TODAY, "hot", rows)
        finally:
            conn.close()
        assert written == 2
        db_rows = {r["stock_code"]: r for r in _table_rows(pg_test)}
        assert set(db_rows) == {"600418", "000158"}
        assert db_rows["600418"]["list_type"] == "hot"
        assert db_rows["600418"]["stock_name"] == "后写覆盖"


class TestHotpoolCli:
    def test_hotpool_happy_path_output_shape(self, pg_test, monkeypatch, capsys):
        fake = _install_fake(monkeypatch, FakeHotAdapter())
        rc = scheduler.main(["hotpool"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["job"] == "hotpool"
        assert out["mode"] == "snapshot"
        assert out["status"] == "ok"
        assert out["snap_date"] == TODAY
        assert out["source"] == "fuyao"
        assert out["rows"] == 5
        assert out["lists"]["hot"] == {"status": "ok", "rows": 3}
        assert out["lists"]["skyrocket"] == {"status": "ok", "rows": 2}
        assert fake.calls == ["hot", "skyrocket"]
        assert len(_table_rows(pg_test)) == 5

    def test_hotpool_list_option_selects_single_list(self, pg_test, monkeypatch, capsys):
        fake = _install_fake(monkeypatch, FakeHotAdapter())
        rc = scheduler.main(["hotpool", "--list", "hot"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert list(out["lists"]) == ["hot"]
        assert out["rows"] == 3
        assert fake.calls == ["hot"]
        assert {r["list_type"] for r in _table_rows(pg_test)} == {"hot"}

    def test_hotpool_all_lists_fail_exit_1(self, pg_test, monkeypatch, capsys):
        _install_fake(monkeypatch, FakeHotAdapter(exc_by_type={
            "hot": FetchError("fuyao 今日额度已达上限（HTTP 429 code=4001 daily_limited）"),
            "skyrocket": FetchError("fuyao 今日额度已达上限（HTTP 429 code=4001 daily_limited）"),
        }))
        rc = scheduler.main(["hotpool"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["job"] == "hotpool"
        assert out["status"] == "error"
        assert out["error_kind"] == "fetch_failed"
        assert _table_rows(pg_test) == []

    def test_hotpool_bogus_list_exit_1(self, pg_test, monkeypatch, capsys):
        rc = scheduler.main(["hotpool", "--list", "bogus"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["job"] == "hotpool"
        assert out["status"] == "error"
        assert "未知或重复的 list_types" in out["error"]

    def test_hotpool_real_adapter_via_stubbed_http(self, pg_test, monkeypatch, capsys):
        _install_real_adapter(monkeypatch)
        seen = _stub_urlopen(monkeypatch, by_path={
            fuyao_adapter.HOT_LIST_PATHS["hot"]: (200, json.dumps(_payload(HOT_FIXTURE))),
            fuyao_adapter.HOT_LIST_PATHS["skyrocket"]: (
                200, json.dumps(_payload(SKY_FIXTURE))),
        })
        rc = scheduler.main(["hotpool"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["rows"] == 5
        assert len(seen) == 2
        assert len(_table_rows(pg_test)) == 5
