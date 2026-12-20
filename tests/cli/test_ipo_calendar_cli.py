"""ipo_calendar 打新日历落库与 `qstock-scheduler ipo-calendar` CLI 测试（issue #332）。

生产路径 FuyaoAdapter 以 monkeypatch 换成脚本 fake 或打桩 `urllib.request.urlopen`
（不触网）；落库断言打真实 PG 测试库。fixture `tests/fixtures/fuyao/ipo_calendar_*.json`
按 2026-12-20 一手实测字段形状手写（非真实响应录制）。

覆盖：6 组（2 market × 3 status）落库（9 列 + source + 台账）、**幂等**（重复跑一轮
不产生重复行、同一票在 3 个阶段重复返回后采覆盖前采）、局部失败 partial_error、全败
（连接级 upstream_unreachable + retry_advice）、配置错误/额度上限**立即停轮**、
全组空 empty 语义、`listing_date` null 原样保留不补造、`issue_price` 元不换算、
真实适配器路径经打桩 HTTP（按 query 分派）、CLI 输出形状与退出码、`upsert_ipo_calendar`
边界（None 不写、空列表不删、组内重复 last-wins、market/status 取入参）。
"""

import json
import urllib.error
import urllib.parse

import psycopg2
import pytest

from qstock_cli import scheduler, tools_ipo
from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import map_ipo_calendar_rows
from qstock_cli.repository import upsert_ipo_calendar
from qstock_cli.tools_ipo import fetch_ipo_calendar
from qstock_core.domain.errors import FetchError
from qstock_core.domain.fields import IPO_CALENDAR_FIELDS
from qstock_core.read_model.ledger import select_collection_log
from qstock_core.runtime.fuyao import FuyaoConfigError, FuyaoDailyLimitError
from tests.support.fixtures import fixtures

TODAY = "20261220"  # 执行时刻上海自然日（周六，非交易日也照常采）
FIXTURES = fixtures("fuyao")
PAYLOADS = {
    ("sh_sz", "upcoming"): "ipo_calendar_sh_sz_upcoming.json",
    ("sh_sz", "subscribable"): "ipo_calendar_sh_sz_subscribable.json",
    ("sh_sz", "awaiting_listing"): "ipo_calendar_sh_sz_awaiting_listing.json",
    ("bj", "upcoming"): "ipo_calendar_bj_upcoming.json",
}
ALL_GROUPS = [
    "sh_sz/upcoming",
    "sh_sz/subscribable",
    "sh_sz/awaiting_listing",
    "bj/upcoming",
    "bj/subscribable",
    "bj/awaiting_listing",
]
# 一轮之后的期望业务键（同一票在多个阶段重复返回，只留一行）
EXPECTED_KEYS = {
    ("sh_sz", "301698.SZ", "20261223"),
    ("sh_sz", "301639.SZ", "20261221"),
    ("bj", "920316.BJ", "20261224"),
}


def _payload(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _fixture_rows(market: str, status: str) -> list[dict]:
    name = PAYLOADS.get((market, status))
    items = _payload(name)["data"]["item"] if name else []
    return map_ipo_calendar_rows(items, market, status)


def _table_rows(pg_test) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM ipo_calendar ORDER BY market, thscode")
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    conn.close()
    return rows


def _ledger(pg_test, collect_date: str = TODAY) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    rows = select_collection_log(
        conn, trade_date=collect_date, section="ipo_calendar", limit=20
    )
    conn.close()
    return rows


class FakeIpoAdapter:
    """协议级 fake：`fetch_ipo_calendar(market, status)` 返回已映射行；异常脚本模拟上游。"""

    name = "fuyao"

    def __init__(self, rows_by_group=None, exc_by_group=None):
        self._rows_by_group = dict(rows_by_group or {})
        self._exc_by_group = dict(exc_by_group or {})
        self.calls: list[str] = []

    def fetch_ipo_calendar(self, market: str, status: str):
        key = f"{market}/{status}"
        self.calls.append(key)
        if key in self._exc_by_group:
            raise self._exc_by_group[key]
        if key in self._rows_by_group:
            return self._rows_by_group[key]
        return _fixture_rows(market, status)


def _install_fake(monkeypatch, adapter: FakeIpoAdapter) -> FakeIpoAdapter:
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


def _stub_urlopen(monkeypatch, *, by_group=None, outcome=None) -> list[dict]:
    """把真实 FuyaoAdapter 的 HTTP 层打桩：按 (market, status) query 分派响应。"""
    routes = dict(by_group or {})
    seen: list[dict] = []

    def _urlopen(req, timeout=None):
        query = {
            k: v[0] for k, v in urllib.parse.parse_qs(
                urllib.parse.urlparse(req.full_url).query).items()
        }
        seen.append(query)
        entry = routes.get((query.get("market"), query.get("status")), outcome)
        if entry is None:
            raise AssertionError(f"未配置响应的 query: {query}")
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
    """默认给足 Key、钉死 .env 定位、并把采集中日钉为固定自然日（不读墙钟）。"""
    monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, "test-key")
    _absent_env_file(monkeypatch, tmp_path)
    monkeypatch.setattr(tools_ipo, "today_str", lambda: TODAY)


class TestFetchIpoCalendarTool:
    def test_six_groups_land_as_calendar_rows_with_ledger(self, pg_test, monkeypatch):
        fake = _install_fake(monkeypatch, FakeIpoAdapter())
        result = fetch_ipo_calendar()
        assert result["status"] == "ok"
        assert result["collect_date"] == TODAY
        assert result["source"] == "fuyao"
        assert result["rows"] == 5  # 1 + 2 + 1 + 1（bj 两个空组 0 行）
        assert result["params"] == {
            "markets": ["sh_sz", "bj"],
            "statuses": ["upcoming", "subscribable", "awaiting_listing"],
        }
        assert "partial_error" not in result
        # 串行按 2 market × 3 status 顺序发 6 次请求
        assert fake.calls == ALL_GROUPS
        assert result["groups"]["sh_sz/upcoming"] == {"status": "ok", "rows": 1}
        assert result["groups"]["sh_sz/subscribable"] == {"status": "ok", "rows": 2}
        assert result["groups"]["bj/subscribable"] == {"status": "ok", "rows": 0}

        rows = _table_rows(pg_test)
        assert len(rows) == 3  # 5 行去重后 3 个业务键（同一票多阶段只留一行）
        assert {
            (r["market"], r["thscode"], r["subscription_date"]) for r in rows
        } == EXPECTED_KEYS
        assert {r["source"] for r in rows} == {"fuyao"}

        by_code = {r["thscode"]: r for r in rows}
        # 301698.SZ：upcoming 无价、subscribable 才给价 → 后采覆盖前采，status 取最后阶段
        now = by_code["301698.SZ"]
        assert now["status"] == "subscribable"
        assert float(now["issue_price"]) == 12.5
        assert now["listing_date"] is None  # 未确定 → NULL 不补造
        # 301639.SZ：最后在 awaiting_listing 见到，带上市日
        listed = by_code["301639.SZ"]
        assert listed["status"] == "awaiting_listing"
        assert listed["listing_date"] == "20261225"
        assert float(listed["issue_price"]) == 28.08  # 元，未 ÷10000
        assert listed["subscription_code"] == "301639"
        bj = by_code["920316.BJ"]
        assert bj["market"] == "bj"
        assert bj["status"] == "upcoming"
        assert bj["issue_price"] is None
        assert bj["listing_date"] is None
        assert set(rows[0]) >= set(IPO_CALENDAR_FIELDS) | {"id", "source", "created_at"}

        (log,) = _ledger(pg_test)
        assert log["status"] == "ok"
        assert log["source"] == "fuyao"
        assert log["rows"] == 5
        for group in ALL_GROUPS:
            assert f"{group}: rows=" in log["detail"]

    def test_rerun_is_idempotent_and_never_duplicates_rows(self, pg_test, monkeypatch):
        _install_fake(monkeypatch, FakeIpoAdapter())
        first = fetch_ipo_calendar()
        assert first["rows"] == 5
        assert len(_table_rows(pg_test)) == 3
        second = fetch_ipo_calendar()
        assert second["status"] == "ok"
        assert second["rows"] == 5
        rows = _table_rows(pg_test)
        assert len(rows) == 3  # 重复跑一轮不产生重复行
        assert {
            (r["market"], r["thscode"], r["subscription_date"]) for r in rows
        } == EXPECTED_KEYS
        assert len(_ledger(pg_test)) == 2  # 台账两次都记（append-only）

    def test_rerun_updates_row_in_place_when_upstream_changes(self, pg_test, monkeypatch):
        _install_fake(monkeypatch, FakeIpoAdapter())
        fetch_ipo_calendar()
        # 最后一组的观测覆盖前面的：改 awaiting_listing 组的 301639.SZ（该组在本轮最后被采）
        changed = _fixture_rows("sh_sz", "awaiting_listing")
        changed[0]["listing_date"] = "20261226"  # 上游把上市日改期
        changed[0]["issue_price"] = 30.0
        _install_fake(monkeypatch, FakeIpoAdapter(rows_by_group={
            "sh_sz/awaiting_listing": changed}))
        result = fetch_ipo_calendar()
        assert result["status"] == "ok"
        rows = _table_rows(pg_test)
        assert len(rows) == 3  # 同一业务键原地更新，不新增行
        listed = {r["thscode"]: r for r in rows}["301639.SZ"]
        assert listed["listing_date"] == "20261226"
        assert float(listed["issue_price"]) == 30.0

    def test_single_group_failure_keeps_other_groups_and_reports_partial_error(
        self, pg_test, monkeypatch
    ):
        _install_fake(monkeypatch, FakeIpoAdapter(exc_by_group={
            "bj/upcoming": urllib.error.URLError("bj no route")}))
        result = fetch_ipo_calendar()
        assert result["status"] == "ok"
        assert result["rows"] == 4  # sh_sz 三组 1 + 2 + 1（bj 两空组 0 行，bj/upcoming 失败）
        assert result["groups"]["bj/upcoming"]["status"] == "error"
        assert result["partial_error"].startswith("bj/upcoming: ")
        assert "bj no route" in result["partial_error"]
        assert {
            (r["market"], r["thscode"]) for r in _table_rows(pg_test)
        } == {("sh_sz", "301698.SZ"), ("sh_sz", "301639.SZ")}
        (log,) = _ledger(pg_test)
        assert log["status"] == "ok"
        assert log["rows"] == 4
        assert "partial_error" in log["detail"]
        assert "bj/upcoming" in log["detail"]

    def test_all_groups_connection_failure_is_upstream_unreachable(
        self, pg_test, monkeypatch
    ):
        _install_fake(monkeypatch, FakeIpoAdapter(exc_by_group={
            group: urllib.error.URLError(f"{group} no route") for group in ALL_GROUPS
        }))
        result = fetch_ipo_calendar()
        assert result["status"] == "error"
        assert result["error_kind"] == "upstream_unreachable"
        assert result["retry_advice"]
        assert "fuyao" in result["retry_advice"]
        assert len(result["attempted_sources"]) == 6  # 6 组全试过
        assert {a["failure_kind"] for a in result["attempted_sources"]} == {"connection"}
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"
        assert log["error_kind"] == "upstream_unreachable"
        assert log["source"] == "fuyao"

    def test_all_groups_business_failure_is_fetch_failed(self, pg_test, monkeypatch):
        _install_fake(monkeypatch, FakeIpoAdapter(exc_by_group={
            group: FetchError("fuyao 调用方错误（code=1003）") for group in ALL_GROUPS
        }))
        result = fetch_ipo_calendar()
        assert result["status"] == "error"
        assert result["error_kind"] == "fetch_failed"
        assert "retry_advice" not in result
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"
        assert log["error_kind"] == "fetch_failed"

    def test_daily_limited_halts_remaining_groups(self, pg_test, monkeypatch):
        """`daily_limited` 官方明示停止自动重试 → 立即停轮，后续组不再发请求。"""
        fake = _install_fake(monkeypatch, FakeIpoAdapter(exc_by_group={
            "sh_sz/subscribable": FuyaoDailyLimitError(
                "fuyao 今日额度已达上限（HTTP 429 code=4001 daily_limited）"),
        }))
        result = fetch_ipo_calendar()
        assert result["status"] == "ok"  # 前一组已成功落库
        assert result["rows"] == 1
        assert fake.calls == ["sh_sz/upcoming", "sh_sz/subscribable"]  # 只发 2 次
        assert result["partial_error"].startswith("sh_sz/subscribable: ")
        for group in ALL_GROUPS[2:]:
            assert result["groups"][group]["status"] == "skipped"
            assert "未发请求" in result["groups"][group]["reason"]
        assert len(_table_rows(pg_test)) == 1
        (log,) = _ledger(pg_test)
        assert "daily_limited" in log["detail"]
        assert "未发请求的组 4 个" in log["detail"]

    def test_config_error_on_first_group_halts_and_writes_nothing(
        self, pg_test, monkeypatch
    ):
        fake = _install_fake(monkeypatch, FakeIpoAdapter(exc_by_group={
            "sh_sz/upcoming": FuyaoConfigError(
                "fuyao 配置错误：无权限或 Key 无效（HTTP 403 code=2003）"),
        }))
        result = fetch_ipo_calendar()
        assert result["status"] == "error"
        assert fake.calls == ["sh_sz/upcoming"]  # 配置错误不发后续请求
        assert result["groups"]["sh_sz/upcoming"]["status"] == "error"
        assert [result["groups"][g]["status"] for g in ALL_GROUPS[1:]] == ["skipped"] * 5
        assert "2003" in result["error"]
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"
        assert "未发请求的组 5 个" in log["detail"]

    def test_empty_all_groups_recorded_as_empty(self, pg_test, monkeypatch):
        _install_fake(monkeypatch, FakeIpoAdapter(
            rows_by_group={group: [] for group in ALL_GROUPS}))
        result = fetch_ipo_calendar()
        assert result["status"] == "ok"
        assert result["rows"] == 0
        assert result["empty_kind"] == "no_data_for_date"
        assert result["note"]
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "empty"
        assert log["error_kind"] == "no_data_for_date"

    def test_empty_groups_do_not_delete_existing_rows(self, pg_test, monkeypatch):
        """按天采即积累：某组本次为空不得删掉既有日历行（与热榜整日替换语义不同）。"""
        _install_fake(monkeypatch, FakeIpoAdapter())
        fetch_ipo_calendar()
        assert len(_table_rows(pg_test)) == 3
        _install_fake(monkeypatch, FakeIpoAdapter(
            rows_by_group={group: [] for group in ALL_GROUPS}))
        result = fetch_ipo_calendar()
        assert result["status"] == "ok"
        assert result["rows"] == 0
        assert len(_table_rows(pg_test)) == 3  # 旧行原样保留

    def test_missing_api_key_is_config_error_without_request_or_rows(
        self, pg_test, monkeypatch, tmp_path
    ):
        monkeypatch.delenv(fuyao_adapter.API_KEY_ENV, raising=False)
        _absent_env_file(monkeypatch, tmp_path)
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("缺 Key 时不得发任何请求"),
        )
        result = fetch_ipo_calendar()
        assert result["status"] == "error"
        assert result["error_kind"] == "fetch_failed"  # 非连接级，但整次采集报错
        assert fuyao_adapter.API_KEY_ENV in result["error"]
        assert "配置错误" in result["error"]
        assert [result["groups"][g]["status"] for g in ALL_GROUPS[1:]] == ["skipped"] * 5
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"
        assert log["source"] == "fuyao"

    def test_upstream_2003_hits_http_once_and_writes_nothing(
        self, pg_test, monkeypatch
    ):
        body = json.dumps({"code": 2003, "message": "permission denied",
                           "request_id": "x", "data": None})
        seen = _stub_urlopen(monkeypatch, outcome=(403, body))
        result = fetch_ipo_calendar()
        assert result["status"] == "error"
        assert "2003" in result["error"]
        assert "配置错误" in result["error"]
        assert len(seen) == 1  # 2003 致命且配置错误 → 立即停轮，只打 1 次
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"

    def test_real_adapter_path_through_stubbed_http_by_group(
        self, pg_test, monkeypatch
    ):
        _install_real_adapter(monkeypatch)
        by_group = {}
        for group, name in PAYLOADS.items():
            by_group[group] = (200, json.dumps(_payload(name)))
        empty = _payload("ipo_calendar_bj_upcoming.json")
        empty["data"]["item"] = []
        for status in ("subscribable", "awaiting_listing"):
            body = json.loads(json.dumps(empty))
            body["data"]["status"] = status
            by_group[("bj", status)] = (200, json.dumps(body))
        seen = _stub_urlopen(monkeypatch, by_group=by_group)
        result = fetch_ipo_calendar()
        assert result["status"] == "ok"
        assert result["rows"] == 5
        assert len(seen) == 6
        assert seen == [
            {"market": m, "status": s}
            for m in ("sh_sz", "bj")
            for s in ("upcoming", "subscribable", "awaiting_listing")
        ]
        assert {
            (r["market"], r["thscode"], r["subscription_date"])
            for r in _table_rows(pg_test)
        } == EXPECTED_KEYS

    def test_missing_thscode_rejects_only_that_group(self, pg_test, monkeypatch):
        _install_real_adapter(monkeypatch)
        broken = _payload("ipo_calendar_sh_sz_upcoming.json")
        broken["data"]["item"] = [
            {"thscode": "301698.SZ", "subscription_date": "2026-12-23"},
            {"name": "缺代码", "subscription_date": "2026-12-24"},
        ]
        by_group = {group: (200, json.dumps(_payload(name)))
                    for group, name in PAYLOADS.items()}
        by_group[("sh_sz", "upcoming")] = (200, json.dumps(broken))
        empty = _payload("ipo_calendar_bj_upcoming.json")
        empty["data"]["item"] = []
        for status in ("subscribable", "awaiting_listing"):
            body = json.loads(json.dumps(empty))
            body["data"]["status"] = status
            by_group[("bj", status)] = (200, json.dumps(body))
        _stub_urlopen(monkeypatch, by_group=by_group)
        result = fetch_ipo_calendar()
        assert result["status"] == "ok"
        assert result["rows"] == 4  # 其余组照常落库（1 组整组拒绝 → 少 1 行）
        assert result["partial_error"].startswith("sh_sz/upcoming: ")
        assert "缺 thscode" in result["partial_error"]
        # 本组整组拒绝 → 没有 301698.SZ 的 upcoming 行（subscribable 那组仍落了它）
        rows = _table_rows(pg_test)
        assert {r["thscode"] for r in rows} == {"301698.SZ", "301639.SZ", "920316.BJ"}


class TestUpsertIpoCalendar:
    """`upsert_ipo_calendar` 的幂等与边界（issue #332）。"""

    def _upsert(self, pg_test, market, status, rows, **kwargs) -> int:
        conn = psycopg2.connect(pg_test)
        try:
            return upsert_ipo_calendar(conn, market, status, rows, **kwargs)
        finally:
            conn.close()

    def test_rows_none_writes_nothing(self, pg_test):
        assert self._upsert(pg_test, "sh_sz", "upcoming", None) == 0
        assert _table_rows(pg_test) == []

    def test_duplicate_business_key_in_one_batch_is_last_wins(self, pg_test):
        rows = _fixture_rows("sh_sz", "subscribable")
        dup = [dict(rows[0]), dict(rows[0], issue_price=99.9), rows[1]]
        written = self._upsert(pg_test, "sh_sz", "subscribable", dup)
        assert written == 2
        db_rows = {r["thscode"]: r for r in _table_rows(pg_test)}
        assert set(db_rows) == {"301698.SZ", "301639.SZ"}
        assert float(db_rows["301698.SZ"]["issue_price"]) == 99.9

    def test_market_and_status_come_from_arguments_not_row(self, pg_test):
        rows = _fixture_rows("sh_sz", "subscribable")
        dirty = [dict(rows[0], market="bj", status="bogus"), rows[1]]
        written = self._upsert(pg_test, "sh_sz", "subscribable", dirty, source="fuyao")
        assert written == 2
        db_rows = {r["thscode"]: r for r in _table_rows(pg_test)}
        assert db_rows["301698.SZ"]["market"] == "sh_sz"
        assert db_rows["301698.SZ"]["status"] == "subscribable"

    def test_second_call_updates_instead_of_inserting(self, pg_test):
        rows = _fixture_rows("sh_sz", "subscribable")
        assert self._upsert(pg_test, "sh_sz", "subscribable", rows) == 2
        assert self._upsert(pg_test, "sh_sz", "subscribable", rows) == 2
        assert len(_table_rows(pg_test)) == 2

    def test_later_observation_overwrites_listing_date_with_null(self, pg_test):
        """最新观测给 null（未确定）→ 置 NULL 不保留旧值、不补造（last-wins）。"""
        rows = _fixture_rows("sh_sz", "awaiting_listing")
        assert rows[0]["listing_date"] == "20261225"
        self._upsert(pg_test, "sh_sz", "awaiting_listing", rows)
        (row,) = _table_rows(pg_test)
        assert row["listing_date"] == "20261225"
        cleared = [dict(rows[0], listing_date=None)]
        self._upsert(pg_test, "sh_sz", "awaiting_listing", cleared)
        (row,) = _table_rows(pg_test)
        assert row["listing_date"] is None


class TestIpoCalendarCli:
    def test_ipo_calendar_happy_path_output_shape(self, pg_test, monkeypatch, capsys):
        fake = _install_fake(monkeypatch, FakeIpoAdapter())
        rc = scheduler.main(["ipo-calendar"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["job"] == "ipo-calendar"
        assert out["mode"] == "daily"
        assert out["status"] == "ok"
        assert out["collect_date"] == TODAY
        assert out["source"] == "fuyao"
        assert out["rows"] == 5
        assert list(out["groups"]) == ALL_GROUPS
        assert fake.calls == ALL_GROUPS
        assert len(_table_rows(pg_test)) == 3

    def test_ipo_calendar_all_groups_fail_exit_1(self, pg_test, monkeypatch, capsys):
        _install_fake(monkeypatch, FakeIpoAdapter(exc_by_group={
            group: FetchError("fuyao 调用方错误（code=1003）") for group in ALL_GROUPS
        }))
        rc = scheduler.main(["ipo-calendar"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["job"] == "ipo-calendar"
        assert out["status"] == "error"
        assert out["error_kind"] == "fetch_failed"
        assert _table_rows(pg_test) == []

    def test_ipo_calendar_real_adapter_via_stubbed_http(
        self, pg_test, monkeypatch, capsys
    ):
        _install_real_adapter(monkeypatch)
        by_group = {group: (200, json.dumps(_payload(name)))
                    for group, name in PAYLOADS.items()}
        empty = _payload("ipo_calendar_bj_upcoming.json")
        empty["data"]["item"] = []
        for status in ("subscribable", "awaiting_listing"):
            body = json.loads(json.dumps(empty))
            body["data"]["status"] = status
            by_group[("bj", status)] = (200, json.dumps(body))
        seen = _stub_urlopen(monkeypatch, by_group=by_group)
        rc = scheduler.main(["ipo-calendar"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["rows"] == 5
        assert len(seen) == 6
        assert len(_table_rows(pg_test)) == 3
