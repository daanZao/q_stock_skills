"""`index_daily` 的 fuyao 显式灾备开关（issue #314，ADR 0026 §5）测试。

覆盖：开关**默认关闭时零漂移**、开启后成功/失败/越界/缺失字段披露、
「主源成功不请求 fuyao」、fuyao 不进清单链之外的任何 `default_*` 自动链
（清单链 `default_adapters` 首位是 #311/Spec #300 D2 拍板的主源替换，不是灾备加链）。
fake 注入（monkeypatch `fuyao_adapter.FuyaoAdapter`）+ 真实 PG 测试库；不触网。
"""

import json
import psycopg2
import pytest

from qstock_cli import scheduler
from qstock_cli.adapters import fuyao_adapter
from qstock_cli.ddl import ensure_schema
from qstock_cli.fuyao_fallback import (
    INDEX_DAILY_UNSOURCED_FIELDS,
    FuyaoDegradeError,
    index_daily_window_floor,
    index_daily_window_state,
    degrade_index_daily,
)
from qstock_cli.tools_index import fetch_index_backfill
from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.read_model.repository import select_index_daily
from qstock_core.runtime.fallback import UPSTREAM_RETRY_ADVICE

from datetime import datetime, timedelta, timezone

_TZ8 = timezone(timedelta(hours=8))
# 2026-10-22（周四）15:00 后：非盘中；窗口下界 = 2021-10-22
NOW = datetime(2026, 10, 22, 16, 0, tzinfo=_TZ8)

BAR_ROWS = [
    {
        "trade_date": d, "open": 3980.0, "high": 4020.0, "low": 3960.0,
        "close": 4000.0, "volume": 14_000_000_000, "amount": 39_000_000.0,
        "amplitude": None, "change_percent": None, "change_amount": None,
        "turnover_rate": None,
    }
    for d in ("20261020", "20261021", "20261022")
]


class FailingMainAdapter:
    """主源（腾讯/baostock）fake：按脚本失败。"""

    def __init__(self, name="tencent", exc=None):
        self.name = name
        self._exc = exc or FetchError("tencent boom")  # kind=None → other
        self.calls: list[tuple[str, str, str]] = []

    def fetch_index_daily(self, index_code, start, end):
        self.calls.append((index_code, start, end))
        raise self._exc


class OkMainAdapter:
    def __init__(self, name="tencent", rows=None):
        self.name = name
        self._rows = rows or []

    def fetch_index_daily(self, index_code, start, end):
        return [dict(r) for r in self._rows]


class FakeFuyao:
    """fuyao fake：按脚本成功/失败；记录每次调用。"""

    instances: list["FakeFuyao"] = []
    rows: list[dict] = []
    exc: BaseException | None = None

    def __init__(self, *a, **k):
        self.calls: list[tuple] = []
        FakeFuyao.instances.append(self)

    def fetch_index_daily(self, index_code, start, end):
        self.calls.append(("fetch_index_daily", index_code, start, end))
        if FakeFuyao.exc is not None:
            raise FakeFuyao.exc
        return [dict(r) for r in FakeFuyao.rows]

    def fetch_indices(self, trade_date):
        self.calls.append(("fetch_indices", trade_date))
        raise AssertionError("index 面不得调用 fetch_indices")


@pytest.fixture
def fuyao(monkeypatch):
    FakeFuyao.instances = []
    FakeFuyao.rows = [dict(r) for r in BAR_ROWS]
    FakeFuyao.exc = None
    monkeypatch.setattr(fuyao_adapter, "FuyaoAdapter", FakeFuyao)
    return FakeFuyao


def _conn(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    return conn


def _ledger(pg_test):
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT section, status, source, rows, error_kind, detail"
            " FROM collection_log ORDER BY id"
        )
        rows = cur.fetchall()
    conn.close()
    return rows


def _landed(pg_test, code, start, end):
    conn = psycopg2.connect(pg_test)
    rows = select_index_daily(conn, code, start, end)
    conn.close()
    return rows


# ---------------------------------------------------------------- 零漂移（开关关闭）
def test_switch_off_zero_drift_when_main_chain_fails(pg_test, fuyao):
    """不传 fallback：fuyao 不被构造、发 0 请求，响应与台账形状与今天一致。"""
    out = fetch_index_backfill(
        codes="000300", start="20261020", end="20261022",
        adapters=[FailingMainAdapter()], now=NOW,
    )
    assert out["status"] == "error"
    assert "fallback" not in out["params"]
    entry = out["indices"][0]
    assert entry["error_kind"] == "fetch_failed"
    assert "degraded" not in entry and "fallback" not in entry
    assert set(entry) == {
        "index_code", "status", "error", "error_kind", "attempted_sources"
    }
    assert fuyao.instances == []  # 零 fuyao 请求
    assert _landed(pg_test, "000300", "20261020", "20261022") == []
    ledger = _ledger(pg_test)
    assert len(ledger) == 1
    section, status, source, rows, error_kind, detail = ledger[0]
    assert (section, status, source, rows, error_kind) == (
        "index_daily", "error", None, None, "fetch_failed"
    )
    assert "fuyao" not in detail


def test_switch_off_success_path_unchanged(pg_test, fuyao):
    out = fetch_index_backfill(
        codes="000300", start="20261020", end="20261022",
        adapters=[OkMainAdapter(rows=BAR_ROWS)], now=NOW,
    )
    assert out["status"] == "ok"
    entry = out["indices"][0]
    assert set(entry) == {"index_code", "status", "rows", "source"}
    assert entry["source"] == "tencent"
    assert fuyao.instances == []
    assert _ledger(pg_test)[0][2] == "tencent"



# ---------------------------------------------------------------- 开启后成功降级
def test_switch_on_degrades_writes_source_fuyao_and_discloses(pg_test, fuyao):
    out = fetch_index_backfill(
        codes="000300", start="20261020", end="20261022",
        adapters=[FailingMainAdapter()], now=NOW, fallback="fuyao",
    )
    assert out["status"] == "ok"
    assert out["params"]["fallback"] == "fuyao"
    entry = out["indices"][0]
    assert entry["source"] == "fuyao"
    assert entry["degraded"] is True and entry["fallback"] == "fuyao"
    assert entry["missing_fields"] == list(INDEX_DAILY_UNSOURCED_FIELDS)
    disclosure = entry["disclosure"]
    assert disclosure["face"] == "index_daily"
    assert disclosure["window"]["floor"] == "20211022"
    assert disclosure["window"]["in_window"] is True
    assert disclosure["missing_fields"] == list(INDEX_DAILY_UNSOURCED_FIELDS)
    # 主源明细仍照常列出（fuyao 只在主源全败后生效）
    assert [a["source"] for a in entry["attempted_sources"]] == ["tencent"]

    # fuyao 单次请求、按 thscode 由适配器转换（此 fake 收的就是库内 6 位代码）
    assert [c[1] for c in fuyao.instances[0].calls] == ["000300"]

    landed = _landed(pg_test, "000300", "20261020", "20261022")
    assert [r["trade_date"] for r in landed] == ["20261020", "20261021", "20261022"]
    assert {r["source"] for r in landed} == {"fuyao"}  # 降级行可归因
    # 上游无源列 NULL（不伪造）
    assert all(r["amplitude"] is None and r["turnover_rate"] is None for r in landed)

    ledger = _ledger(pg_test)
    assert len(ledger) == 1
    section, status, source, rows, error_kind, detail = ledger[0]
    assert (section, status, source, rows, error_kind) == (
        "index_daily", "ok", "fuyao", 3, None
    )
    assert "fuyao_degrade=index_daily" in detail
    assert "floor=20211022" in detail
    assert "amplitude,change_percent,change_amount,turnover_rate" in detail


def test_switch_on_main_success_never_requests_fuyao(pg_test, fuyao):
    out = fetch_index_backfill(
        codes="000300", start="20261020", end="20261022",
        adapters=[OkMainAdapter(rows=BAR_ROWS)], now=NOW, fallback="fuyao",
    )
    assert out["status"] == "ok"
    assert out["indices"][0]["source"] == "tencent"
    assert "degraded" not in out["indices"][0]
    assert fuyao.instances == []  # 主源成功 → 零 fuyao 请求


def test_switch_on_secondary_main_source_success_never_requests_fuyao(pg_test, fuyao):
    """腾讯挂、baostock 成功：主源链未全败 → 仍不请求 fuyao。"""
    out = fetch_index_backfill(
        codes="000300", start="20261020", end="20261022",
        adapters=[
            FailingMainAdapter("tencent"),
            OkMainAdapter("baostock", rows=BAR_ROWS),
        ],
        now=NOW, fallback="fuyao",
    )
    assert out["status"] == "ok"
    assert out["indices"][0]["source"] == "baostock"
    assert fuyao.instances == []


# ---------------------------------------------------------------- 窗口外不降级只报错
def test_switch_on_window_out_skips_without_request(pg_test, fuyao):
    """起点早于滚动下界：不发请求、不返回部分行，按主源失败三态报错。"""
    out = fetch_index_backfill(
        codes="000300", start="20200101", end="20261022",
        adapters=[FailingMainAdapter()], now=NOW, fallback="fuyao",
    )
    assert out["status"] == "error"
    entry = out["indices"][0]
    assert entry["error_kind"] == "fetch_failed"  # 主源失败的聚合三态
    assert "窗口" in entry["error"] and "20211022" in entry["error"]
    assert entry["attempted_sources"] and all(
        a["source"] != "fuyao" for a in entry["attempted_sources"]
    )
    assert fuyao.instances == []  # 越界不请求 fuyao
    assert _landed(pg_test, "000300", "20200101", "20261022") == []
    detail = _ledger(pg_test)[0][5]
    assert "fuyao_degrade_skipped" in detail and "窗口外不降级" in detail


def test_switch_on_window_out_preserves_upstream_unreachable_kind(pg_test, fuyao):
    """窗口外仍按**主源**三态报：主源是连接级 → upstream_unreachable + retry_advice。"""
    import urllib.error

    class ConnFailing(FailingMainAdapter):
        def __init__(self):
            exc = FetchError("tencent conn boom")
            exc.__cause__ = urllib.error.URLError("boom")
            super().__init__(exc=exc)

    out = fetch_index_backfill(
        codes="000300", start="20200101", end="20261022",
        adapters=[ConnFailing()], now=NOW, fallback="fuyao",
    )
    entry = out["indices"][0]
    assert entry["error_kind"] == "upstream_unreachable"
    assert entry["retry_advice"] == UPSTREAM_RETRY_ADVICE
    assert fuyao.instances == []


def test_switch_on_unknown_index_code_skips_without_request(pg_test, fuyao):
    out = fetch_index_backfill(
        codes="000852", start="20261020", end="20261022",
        adapters=[FailingMainAdapter()], now=NOW, fallback="fuyao",
    )
    entry = out["indices"][0]
    assert entry["status"] == "error"
    assert "白名单" in entry["error"]
    assert fuyao.instances == []


def test_window_floor_is_rolling_five_calendar_years():
    assert index_daily_window_floor(NOW) == "20211022"
    state = index_daily_window_state("20211022", "20261022", now=NOW)
    assert state["in_window"] is True and state["reason"] is None
    edged = index_daily_window_state("20211021", "20261022", now=NOW)
    assert edged["in_window"] is False and "20211022" in edged["reason"]
    # 2 月 29 日基准不抛异常（滚动到 2 月 28 日）
    leap = datetime(2028, 2, 29, 16, 0, tzinfo=_TZ8)
    assert index_daily_window_floor(leap) == "20230228"


# ---------------------------------------------------------------- fuyao 侧失败分派
def test_switch_on_fuyao_connection_failure_is_upstream_unreachable(pg_test, fuyao):
    import urllib.error

    exc = FetchError("fuyao 传输错误：boom（网络错误/5xxx 退避重试已用尽）")
    exc.__cause__ = urllib.error.URLError("boom")
    FakeFuyao.exc = exc

    out = fetch_index_backfill(
        codes="000300", start="20261020", end="20261022",
        adapters=[FailingMainAdapter()], now=NOW, fallback="fuyao",
    )
    entry = out["indices"][0]
    assert entry["status"] == "error"
    assert entry["error_kind"] == "upstream_unreachable"
    assert entry["retry_advice"] == UPSTREAM_RETRY_ADVICE
    fuyao_attempts = [a for a in entry["attempted_sources"] if a["source"] == "fuyao"]
    assert fuyao_attempts == [{
        "source": "fuyao", "attempts": 1, "error": str(exc),
        "failure_kind": "connection",
    }]
    assert _landed(pg_test, "000300", "20261020", "20261022") == []
    detail = _ledger(pg_test)[0][5]
    assert "fuyao_degrade_failed" in detail and "kind=connection" in detail


def test_switch_on_fuyao_response_failure_is_fetch_failed(pg_test, fuyao):
    FakeFuyao.exc = FetchError(
        "fuyao 调用方错误（HTTP 200 code=1003 message='out of range' "
        "index_daily=000300）：1xxx/2xxx 属可修复错误不重试，修复参数/日期后再采"
    )
    out = fetch_index_backfill(
        codes="000300", start="20261020", end="20261022",
        adapters=[FailingMainAdapter()], now=NOW, fallback="fuyao",
    )
    entry = out["indices"][0]
    assert entry["error_kind"] == "fetch_failed"
    assert "retry_advice" not in entry
    assert "1003" in entry["error"]
    assert _landed(pg_test, "000300", "20261020", "20261022") == []


def test_switch_on_daily_limited_is_fatal_without_rows(pg_test, fuyao):
    FakeFuyao.exc = FetchError(
        "fuyao 今日额度已达上限（HTTP 429 code=4001 daily_limited）："
        "停止自动重试，明日再试；index_daily=000300"
    )
    out = fetch_index_backfill(
        codes="000300", start="20261020", end="20261022",
        adapters=[FailingMainAdapter()], now=NOW, fallback="fuyao",
    )
    entry = out["indices"][0]
    assert entry["error_kind"] == "fetch_failed"  # 致命档 → 非连接级、不重试
    assert "daily_limited" in entry["error"]
    assert [a["attempts"] for a in entry["attempted_sources"] if a["source"] == "fuyao"] == [1]
    assert _landed(pg_test, "000300", "20261020", "20261022") == []
    detail = _ledger(pg_test)[0][5]
    assert "daily_limited" in detail


def test_switch_on_empty_fuyao_rows_is_no_data_for_date(pg_test, fuyao):
    """fuyao 正常但区间无数据 → no_data_for_date（非失败），不伪造行。"""
    FakeFuyao.rows = []
    out = fetch_index_backfill(
        codes="000300", start="20261020", end="20261022",
        adapters=[FailingMainAdapter()], now=NOW, fallback="fuyao",
    )
    assert out["status"] == "ok"
    entry = out["indices"][0]
    assert entry["status"] == "empty"
    assert entry["empty_kind"] == "no_data_for_date"
    assert entry["source"] == "fuyao" and entry["rows"] == 0
    ledger = _ledger(pg_test)[0]
    assert ledger[1] == "empty" and ledger[4] == "no_data_for_date"


# ---------------------------------------------------------------- 单面编排函数
def test_degrade_index_daily_raises_for_window_out():
    with pytest.raises(FuyaoDegradeError) as excinfo:
        degrade_index_daily(
            "000300", "20200101", "20261022",
            main_attempted=[{"source": "tencent", "failure_kind": "other", "error": "x"}],
            now=NOW, adapter=FakeFuyao(),
        )
    assert excinfo.value.error_kind == "fetch_failed"
    assert "窗口" in excinfo.value.detail


# ---------------------------------------------------------------- CLI
def test_cli_index_fallback_flag_passes_through(pg_test, capsys, fuyao):
    rc = scheduler.main(
        ["index", "--codes", "000300", "--start", "20261020", "--end", "20261022",
         "--fallback", "fuyao"],
        index_adapters=[FailingMainAdapter()],
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["job"] == "index" and out["params"]["fallback"] == "fuyao"
    assert out["indices"][0]["source"] == "fuyao"


def test_cli_index_rejects_unknown_fallback_value():
    with pytest.raises(SystemExit) as excinfo:
        scheduler.main(["index", "--codes", "000300", "--fallback", "ths"])
    assert excinfo.value.code == 2  # argparse choices 只允许 fuyao


# ---------------------------------------------------------------- 不进自动链
def test_fuyao_is_not_in_any_default_adapter_chain():
    from qstock_cli import adapters

    # A 级主源替换（拍板过的例外，不是灾备加链）：
    #   * 清单链 `default_adapters` 首位（#311/Spec #300 D2，`meta/tickers/list`）
    #   * lhb 专用链首位（#313/ADR 0027 D4，组合适配器 `FuyaoLhbAdapter`，一年窗口内）
    assert [a.name for a in adapters.default_adapters()][0] == "fuyao"
    for factory in ("default_lhb_adapters", "default_lhb_history_adapters"):
        assert getattr(adapters, factory)()[0].name == "fuyao"

    # B 级灾备不进自动链（ADR 0026 §5.3）：下列链仍不得含 fuyao
    factories = (
        "default_snapshot_adapters",
        "default_daily_adapters",
        "default_qfq_adapters",
        "default_qfq_event_adapters",
        "default_index_spot_adapters",
        "default_index_daily_adapters",
        "default_boards_adapters",
    )
    for factory in factories:
        names = [a.name for a in getattr(adapters, factory)()]
        assert "fuyao" not in names, f"{factory} 不得含 fuyao（ADR 0026 §5.3）"


def test_fuyao_adapter_is_not_imported_by_adapters_package():
    """`adapters/__init__.py` 只为清单链 import fuyao_adapter（#311/Spec #300 D2 唯一例外）。

    其它市场采集链（snapshot/daily/qfq/index_*/lhb/boards）不得出现 fuyao —— 这是
    「B 级灾备不进自动链」（ADR 0026 §5.3）的结构性保证。
    """
    import pathlib

    from tests.support.fixtures import REPO_ROOT

    text = (REPO_ROOT / "src" / "qstock_cli" / "adapters" / "__init__.py").read_text(
        encoding="utf-8"
    )
    assert text.count("from .fuyao_adapter import") == 1
    assert pathlib.Path(REPO_ROOT).exists()
