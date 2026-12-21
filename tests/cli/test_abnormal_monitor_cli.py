"""abnormal_monitor 异动监控落库与 `qstock-scheduler abnormal-monitor` CLI 测试（issue #330）。

生产路径 FuyaoAdapter 以 monkeypatch 换成脚本 fake 或打桩 `urllib.request.urlopen`
（不触网）；落库断言打真实 PG 测试库。fixture
`tests/fixtures/fuyao/abnormal_monitor_current.json` / `abnormal_monitor_history.json`
按 2026-12-20 真实探针的字段形状手写（非真实响应录制）。

覆盖：`state=current` 落库（7 列 + 台账：行数/页数/覆盖起点）、多页 history 翻到
has_next=false（pages 与覆盖起点进台账）、业务键 upsert 幂等且不删行（区间结束日
补上、名称变更、current/history 重叠不产生重复行）、上游 total=null 不当完整集合、
空结果 empty 语义、连接级全败 upstream_unreachable + retry_advice 且不写行、缺 Key /
上游 2003 配置错误不写行、未知 state 预拒（零请求零落库）、CLI 输出形状与退出码
（`--state`）、真实适配器路径经打桩 HTTP 分页。
"""

import json
import urllib.error
import urllib.parse

import psycopg2
import pytest

from qstock_cli import scheduler, tools_abnormal
from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import map_abnormal_monitor_rows
from qstock_cli.repository import upsert_abnormal_monitor_rows
from qstock_cli.tools_abnormal import fetch_abnormal_monitor
from qstock_core.domain.errors import FetchError
from qstock_core.domain.fields import ABNORMAL_MONITOR_FIELDS
from qstock_core.read_model.ledger import select_collection_log
from tests.support.fixtures import fixtures

TODAY = "20261220"   # 抓取日（周日，非交易日：本表无交易日轴列，台账 trade_date 记抓取日）
FIXTURES = fixtures("fuyao")
CURRENT_FIXTURE = "abnormal_monitor_current.json"
HISTORY_FIXTURE = "abnormal_monitor_history.json"


def _items(name: str = CURRENT_FIXTURE) -> list[dict]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))["data"]["item"]


def _rows(name: str = CURRENT_FIXTURE) -> list[dict]:
    return map_abnormal_monitor_rows(_items(name))


def _table_rows(pg_test) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM abnormal_monitor "
            "ORDER BY thscode NULLS LAST, monitor_start_date, monitor_type"
        )
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    conn.close()
    return rows


def _ledger(pg_test) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    rows = select_collection_log(conn, trade_date=TODAY, section="abnormal_monitor",
                                 limit=20)
    conn.close()
    return rows


class FakeAbnormalAdapter:
    """协议级 fake：`fetch_abnormal_monitor_result(state)` 返回已映射行 + 元信息。"""

    name = "fuyao"

    def __init__(self, result=None, exc=None, results_by_state=None):
        self._result = result
        self._exc = exc
        self._results_by_state = dict(results_by_state or {})
        self.calls: list[str] = []

    def fetch_abnormal_monitor_result(self, state: str):
        self.calls.append(state)
        if self._exc is not None:
            raise self._exc
        if state in self._results_by_state:
            return self._results_by_state[state]
        if self._result is not None:
            return self._result
        rows = _rows(CURRENT_FIXTURE if state == "current" else HISTORY_FIXTURE)
        return {"rows": rows, "pages": 1, "total": len(rows), "state": state}


def _install_fake(monkeypatch, adapter: FakeAbnormalAdapter) -> FakeAbnormalAdapter:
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


def _install_real_adapter(monkeypatch) -> None:
    """保留真实 FuyaoAdapter，但把 sleep 置空（不真睡、不读墙钟）。"""
    real_cls = fuyao_adapter.FuyaoAdapter
    monkeypatch.setattr(
        fuyao_adapter, "FuyaoAdapter",
        lambda *a, **k: real_cls(*a, sleep=lambda _s: None, **k),
    )


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    """默认给足 Key、钉死 .env 定位、并把抓取日钉为固定自然日（不读墙钟）。"""
    monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, "test-key")
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
    monkeypatch.setattr(tools_abnormal, "today_str", lambda: TODAY)


# ------------------------------------------------------------------ tools 层（真实 PG）
class TestFetchAbnormalMonitorTool:
    def test_current_lands_all_columns_and_ledger(self, pg_test, monkeypatch):
        fake = _install_fake(monkeypatch, FakeAbnormalAdapter())
        result = fetch_abnormal_monitor("current")
        assert result["status"] == "ok"
        assert result["state"] == "current"
        assert result["source"] == "fuyao"
        assert result["fetch_date"] == TODAY
        assert result["rows"] == 5
        assert result["rows_fetched"] == 5
        assert result["pages"] == 1
        assert result["upstream_total"] == 5
        assert result["coverage"] == {
            "earliest_start_date": "20261209", "latest_start_date": "20261221",
        }
        # 读方声明：不是完整历史全集
        assert "当时能取到的记录" in result["note"]
        assert "not" not in result["note"].lower()
        assert fake.calls == ["current"]  # 单轮、串行

        rows = _table_rows(pg_test)
        assert len(rows) == 5
        assert set(rows[0]) >= set(ABNORMAL_MONITOR_FIELDS) | {"id", "created_at"}
        by_key = {(r["thscode"], r["monitor_start_date"], r["monitor_type"]): r
                  for r in rows}
        first = by_key[("603778.SH", "20261221", 1)]
        assert first["stock_name"] == "ST国晟"
        assert first["end_date"] == "20270104"
        assert first["monitor_label"] == "严重异动"  # 逐字保留
        assert first["source"] == "fuyao"
        # 转债 thscode 原样落库（不剥后缀、不换算 stock_code）
        assert ("123270.SZ", "20261211", 1) in by_key

        (log,) = _ledger(pg_test)
        assert log["section"] == "abnormal_monitor"
        assert log["status"] == "ok"
        assert log["source"] == "fuyao"
        assert log["rows"] == 5
        assert log["trade_date"] == TODAY  # 抓取日，不是交易日
        assert "state=current" in log["detail"]
        assert "pages=1" in log["detail"]
        assert "coverage=20261209..20261221" in log["detail"]
        assert "upstream_total=5" in log["detail"]

    def test_history_multipage_records_pages_and_coverage_start(self, pg_test, monkeypatch):
        rows = _rows(HISTORY_FIXTURE)
        adapter = FakeAbnormalAdapter(result={
            "rows": rows, "pages": 26, "total": 757, "state": "history",
        })
        _install_fake(monkeypatch, adapter)
        result = fetch_abnormal_monitor("history")
        assert result["status"] == "ok"
        assert result["state"] == "history"
        assert result["pages"] == 26
        assert result["upstream_total"] == 757
        assert result["rows"] == 4  # 688066.SH 同区间两个 monitor_type 各占一行
        # 覆盖起点（最早监控起始日）写进响应与台账
        assert result["coverage"]["earliest_start_date"] == "20261026"
        assert adapter.calls == ["history"]
        (log,) = _ledger(pg_test)
        assert "state=history" in log["detail"]
        assert "pages=26" in log["detail"]
        assert "coverage=20261026..20261207" in log["detail"]
        assert log["rows"] == 4
        keys = {(r["thscode"], r["monitor_start_date"], r["monitor_type"])
                for r in _table_rows(pg_test)}
        assert keys == {
            ("688489.SH", "20261207", 1),
            ("688066.SH", "20261201", 1),
            ("688066.SH", "20261201", 2),
            ("688121.SH", "20261026", 1),
        }
        # 上游 name=null 原样 NULL，不补造
        null_name = [r for r in _table_rows(pg_test) if r["thscode"] == "688121.SH"]
        assert null_name[0]["stock_name"] is None

    def test_rerun_is_idempotent_and_updates_without_deleting(self, pg_test, monkeypatch):
        _install_fake(monkeypatch, FakeAbnormalAdapter())
        fetch_abnormal_monitor("current")
        assert len(_table_rows(pg_test)) == 5
        # 第二轮：区间结束日补上、名称变更、并新增一条区间不同的历史行
        changed = [dict(_rows()[0], end_date="20270111", stock_name="国晟*ST")]
        changed.append(dict(_rows()[0], monitor_start_date="20261101", end_date=None))
        _install_fake(monkeypatch, FakeAbnormalAdapter(
            result={"rows": changed, "pages": 1, "total": 2, "state": "current"}))
        result = fetch_abnormal_monitor("current")
        assert result["status"] == "ok"
        rows = _table_rows(pg_test)
        # 不删行：第一轮的 5 条仍在，只新增 1 条区间不同的
        assert len(rows) == 6
        by_key = {(r["thscode"], r["monitor_start_date"], r["monitor_type"]): r
                  for r in rows}
        updated = by_key[("603778.SH", "20261221", 1)]
        assert updated["end_date"] == "20270111"
        assert updated["stock_name"] == "国晟*ST"
        assert updated["monitor_label"] == "严重异动"
        assert by_key[("603778.SH", "20261101", 1)]["end_date"] is None  # null 不补造
        # 第二轮新增 1 行 → 台账 rows 记本轮写入行数（upsert 覆盖数）
        logs = _ledger(pg_test)
        assert [log["status"] for log in logs] == ["ok", "ok"]
        assert logs[0]["rows"] == 2

    def test_current_and_history_overlap_do_not_duplicate_rows(self, pg_test, monkeypatch):
        """两端点共用同一业务键空间：重叠记录 upsert 成一行，不产生重复。"""
        overlapping = _rows()[:2]
        _install_fake(monkeypatch, FakeAbnormalAdapter(result={
            "rows": overlapping, "pages": 1, "total": 2, "state": "history"}))
        fetch_abnormal_monitor("history")
        assert len(_table_rows(pg_test)) == 2
        again = fetch_abnormal_monitor("history")
        assert again["rows"] == 2
        assert len(_table_rows(pg_test)) == 2

    def test_null_upstream_total_is_disclosed_not_treated_as_complete(
        self, pg_test, monkeypatch
    ):
        rows = _rows()
        _install_fake(monkeypatch, FakeAbnormalAdapter(result={
            "rows": rows, "pages": 1, "total": None, "state": "current"}))
        result = fetch_abnormal_monitor("current")
        assert result["status"] == "ok"
        assert result["upstream_total"] is None
        assert "不是完整历史全集" in result["note"]
        (log,) = _ledger(pg_test)
        assert "upstream_total=null" in log["detail"]
        assert log["rows"] == 5

    def test_empty_result_is_empty_semantics(self, pg_test, monkeypatch):
        _install_fake(monkeypatch, FakeAbnormalAdapter(result={
            "rows": [], "pages": 1, "total": 0, "state": "current"}))
        result = fetch_abnormal_monitor("current")
        assert result["status"] == "ok"
        assert result["rows"] == 0
        assert result["empty_kind"] == "no_data_for_date"
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "empty"
        assert log["error_kind"] == "no_data_for_date"
        assert log["rows"] == 0

    def test_connection_failure_is_upstream_unreachable_with_retry_advice(
        self, pg_test, monkeypatch
    ):
        _install_fake(monkeypatch, FakeAbnormalAdapter())
        fetch_abnormal_monitor("current")
        assert len(_table_rows(pg_test)) == 5
        _install_fake(monkeypatch, FakeAbnormalAdapter(
            exc=urllib.error.URLError("abnormal no route")))
        result = fetch_abnormal_monitor("current")
        assert result["status"] == "error"
        assert result["error_kind"] == "upstream_unreachable"
        assert result["retry_advice"]
        assert "fuyao" in result["retry_advice"]
        assert result["attempted_sources"][0]["failure_kind"] == "connection"
        # 失败不删不写：既有行原样保留
        assert len(_table_rows(pg_test)) == 5
        logs = _ledger(pg_test)
        assert [log["status"] for log in logs] == ["error", "ok"]
        assert logs[0]["error_kind"] == "upstream_unreachable"

    def test_business_failure_is_fetch_failed_and_writes_nothing(self, pg_test, monkeypatch):
        _install_fake(monkeypatch, FakeAbnormalAdapter(
            exc=FetchError("fuyao 响应缺 data.item")))
        result = fetch_abnormal_monitor("history")
        assert result["status"] == "error"
        assert result["error_kind"] == "fetch_failed"
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"

    def test_config_error_missing_key_writes_no_row(self, pg_test, monkeypatch):
        """缺 Key 是配置错误：不发请求、不写行、不回退，只落 error 台账。"""
        _install_real_adapter(monkeypatch)
        monkeypatch.delenv(fuyao_adapter.API_KEY_ENV, raising=False)
        result = fetch_abnormal_monitor("current")
        assert result["status"] == "error"
        assert "HITHINK_FINANCE_API_KEY" in result["error"]
        assert _table_rows(pg_test) == []
        (log,) = _ledger(pg_test)
        assert log["status"] == "error"

    def test_unknown_state_is_rejected_before_any_request_or_write(
        self, pg_test, monkeypatch
    ):
        adapter = _install_fake(monkeypatch, FakeAbnormalAdapter())
        result = fetch_abnormal_monitor("history-v2")
        assert result["status"] == "error"
        assert "state" in result["error"]
        assert adapter.calls == []
        assert _table_rows(pg_test) == []
        assert _ledger(pg_test) == []


# ------------------------------------------------------------------ repository 边界
class TestUpsertAbnormalMonitorRows:
    def _write(self, pg_test, rows) -> int:
        conn = psycopg2.connect(pg_test)
        try:
            return upsert_abnormal_monitor_rows(conn, rows)
        finally:
            conn.close()

    def test_empty_rows_write_nothing_and_delete_nothing(self, pg_test):
        self._write(pg_test, _rows()[:1])
        assert self._write(pg_test, []) == 0
        assert len(_table_rows(pg_test)) == 1

    def test_duplicate_business_key_is_last_wins(self, pg_test):
        rows = [
            dict(_rows()[0], stock_name="先写"),
            dict(_rows()[0], stock_name="后写覆盖"),
            _rows()[1],
        ]
        assert self._write(pg_test, rows) == 2
        by_key = {(r["thscode"], r["monitor_start_date"], r["monitor_type"]): r
                  for r in _table_rows(pg_test)}
        assert set(by_key) == {("603778.SH", "20261221", 1), ("600537.SH", "20261218", 2)}
        assert by_key[("603778.SH", "20261221", 1)]["stock_name"] == "后写覆盖"

    def test_source_defaults_to_fuyao_when_missing(self, pg_test):
        row = dict(_rows()[0])
        row.pop("source")
        assert self._write(pg_test, [row]) == 1
        assert _table_rows(pg_test)[0]["source"] == "fuyao"

    def test_null_thscode_is_stored_as_null_not_fabricated(self, pg_test):
        row = dict(_rows()[0], thscode=None, stock_name=None)
        assert self._write(pg_test, [row]) == 1
        stored = _table_rows(pg_test)[0]
        assert stored["thscode"] is None
        assert stored["stock_name"] is None
        assert stored["monitor_start_date"] == "20261221"


# ------------------------------------------------------------------ CLI
class TestAbnormalMonitorCli:
    def test_cli_default_state_current_output_shape(self, pg_test, monkeypatch, capsys):
        fake = _install_fake(monkeypatch, FakeAbnormalAdapter())
        rc = scheduler.main(["abnormal-monitor"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["job"] == "abnormal-monitor"
        assert out["mode"] == "current"
        assert out["status"] == "ok"
        assert out["state"] == "current"
        assert out["rows"] == 5
        assert out["pages"] == 1
        assert out["fetch_date"] == TODAY
        assert fake.calls == ["current"]
        assert len(_table_rows(pg_test)) == 5

    def test_cli_state_history_selects_history(self, pg_test, monkeypatch, capsys):
        fake = _install_fake(monkeypatch, FakeAbnormalAdapter())
        rc = scheduler.main(["abnormal-monitor", "--state", "history"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["mode"] == "history"
        assert out["state"] == "history"
        assert out["rows"] == 4
        assert fake.calls == ["history"]
        assert {r["monitor_start_date"] for r in _table_rows(pg_test)} == {
            "20261207", "20261201", "20261026",
        }

    def test_cli_argparse_rejects_unknown_state(self, pg_test):
        with pytest.raises(SystemExit) as excinfo:
            scheduler.main(["abnormal-monitor", "--state", "bogus"])
        assert excinfo.value.code == 2

    def test_cli_failure_exits_1(self, pg_test, monkeypatch, capsys):
        _install_fake(monkeypatch, FakeAbnormalAdapter(
            exc=FetchError("fuyao 今日额度已达上限（HTTP 429 code=4001 daily_limited）")))
        rc = scheduler.main(["abnormal-monitor"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["job"] == "abnormal-monitor"
        assert out["status"] == "error"
        assert out["error_kind"] == "fetch_failed"
        assert _table_rows(pg_test) == []

    def test_cli_real_adapter_via_stubbed_http_pages_two_pages(
        self, pg_test, monkeypatch, capsys
    ):
        _install_real_adapter(monkeypatch)
        items = _items()
        pages = {
            "1": (200, json.dumps({
                "code": 0, "message": "success",
                "data": {"item": items[:3],
                         "pagination": {"page": 1, "size": 30, "total": 5,
                                        "has_next": True}},
            }, ensure_ascii=False)),
            "2": (200, json.dumps({
                "code": 0, "message": "success",
                "data": {"item": items[3:],
                         "pagination": {"page": 2, "size": 30, "total": 5,
                                        "has_next": False}},
            }, ensure_ascii=False)),
        }
        seen: list[str] = []

        def _urlopen(req, timeout=None):
            query = {k: v[0] for k, v in urllib.parse.parse_qs(
                urllib.parse.urlparse(req.full_url).query).items()}
            seen.append(f"{query.get('state')}/{query.get('page')}")
            status, body = pages[query["page"]]
            return _FakeResponse(status, body)

        monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", _urlopen)
        rc = scheduler.main(["abnormal-monitor", "--state", "history"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["rows"] == 5
        assert out["pages"] == 2
        assert seen == ["history/1", "history/2"]
        assert len(_table_rows(pg_test)) == 5
        (log,) = _ledger(pg_test)
        assert "pages=2" in log["detail"]
        assert "coverage=20261209..20261221" in log["detail"]

    def test_cli_real_adapter_2003_config_error_writes_no_row(
        self, pg_test, monkeypatch, capsys
    ):
        _install_real_adapter(monkeypatch)
        body = json.dumps({"code": 2003, "message": "no permission", "data": None})

        def _urlopen(req, timeout=None):
            return _FakeResponse(200, body)

        monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", _urlopen)
        rc = scheduler.main(["abnormal-monitor"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert "2003" in out["error"]
        assert _table_rows(pg_test) == []
