"""三大报表落库与 `qstock-scheduler financials-store` CLI 测试（issue #331，Spec #309 D8）。

生产路径 `FuyaoFinancialsAdapter` 以 monkeypatch 换成脚本 fake 或打桩
`urllib.request.urlopen`（不触网）；落库断言打真实 PG 测试库。fixture
`tests/fixtures/fuyao/financials_*_batch_600519.json` 按 2026-12-20 一手探针核对后的
`-batch` 信封与字段形状**手写**（合成数值，非真实响应录制）。

覆盖：三表落库（科目名原样列、金额元→万元、`basic_eps` 元/股不换算、`report_period`
东八区换算、`report_type` 取入参、`source='fuyao'`）、台账 section=表名（rows/status/
detail 里的 requests 与 request_id）、重跑幂等覆盖不新增行且 `created_at` 不动、同一
报告期末 `annual`/`quarterly` 是两行、单报表失败 partial_error、全表失败 error
（连接级 `upstream_unreachable` + retry_advice）、缺 Key 与 `daily_limited` 立即停轮、
empty 三态、`thscodes` 去重与 ≤10 分批、参数非法预拒（零请求零台账）、真实适配器路径
经打桩 HTTP（断言 `-batch` URL 形状）、`tools_financials` 不碰 indicators。
"""

import json
import urllib.error
import urllib.parse

import psycopg2
import pytest

from qstock_cli import scheduler, tools_financials
from qstock_cli.adapters import fuyao_financials_adapter
from qstock_cli.adapters.fuyao_financials_adapter import (
    MAX_BATCH_CODES,
    STATEMENT_BATCH_PATHS,
    map_statement_items,
)
from qstock_cli.repository import upsert_financial_statement_rows
from qstock_cli.tools_financials import fetch_financial_statements
from qstock_core.domain.errors import FetchError
from qstock_core.read_model.ledger import select_collection_log
from qstock_core.runtime.fuyao import FuyaoConfigError, FuyaoDailyLimitError
from tests.support.fixtures import fixtures

TODAY = "20261220"  # 执行时刻的上海自然日（周日，报表无交易日轴）
FIXTURES = fixtures("fuyao")
CODE = "600519"
THSCODE = "600519.SH"

FIXTURE_BY_STATEMENT = {
    "income": "financials_income_batch_600519.json",
    "balance": "financials_balance_batch_600519.json",
    "cash_flow": "financials_cash_flow_batch_600519.json",
}
TABLE_BY_STATEMENT = {
    "income": "income_statement",
    "balance": "balance_sheet",
    "cash_flow": "cash_flow_statement",
}
REQUEST_ID = {
    "income": "4a5b6c7d8e9f0011a2b3c4d5e6f70819",
    "balance": "5b6c7d8e9f0011a2b3c4d5e6f7081920",
    "cash_flow": "6c7d8e9f0011a2b3c4d5e6f708192a31",
}


def _payload(statement: str) -> dict:
    return json.loads(
        (FIXTURES / FIXTURE_BY_STATEMENT[statement]).read_text(encoding="utf-8")
    )


def _records(statement: str) -> list[dict]:
    return [
        record
        for block in _payload(statement)["data"]["item"]
        for record in block.get("item") or []
    ]


def _fixture_rows(statement: str, report_type: str = "quarterly") -> list[dict]:
    """fixture 记录 → 落库行（走真实映射函数，单位换算随测试一起验）。"""
    return map_statement_items(_records(statement), statement, report_type)["rows"]


def _table_rows(pg_test, table: str) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT * FROM {table} ORDER BY thscode, report_period, report_type, id")
            cols = [d.name for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        conn.close()


def _ledger(pg_test, section: str | None = None) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    try:
        return select_collection_log(conn, trade_date=TODAY, section=section, limit=20)
    finally:
        conn.close()


class FakeFinancialsAdapter:
    """协议级 fake：`fetch_batch(statement, report_type, codes, *, limit)` 返回已映射行。"""

    name = "fuyao"

    def __init__(self, rows_by=None, exc_by=None, request_id_prefix="rid"):
        self._rows_by = dict(rows_by or {})
        self._exc_by = dict(exc_by or {})
        self._prefix = request_id_prefix
        self.calls: list[tuple[str, str, tuple[str, ...], int]] = []
        self.window_calls: list[tuple[str, str, tuple[str, ...], object, object]] = []

    def fetch_batch(
        self, statement, report_type, codes, *, limit=None,
        start_ms=None, end_ms=None,
    ):
        if start_ms is not None or end_ms is not None:
            # 区间模式（issue #342）：limit 必须为 None（互斥）
            self.window_calls.append(
                (statement, report_type, tuple(codes), start_ms, end_ms)
            )
        else:
            self.calls.append(
                (statement, report_type, tuple(codes),
                 4 if limit is None else limit)
            )
        if statement in self._exc_by:
            raise self._exc_by[statement]
        if report_type in self._exc_by:
            raise self._exc_by[report_type]
        rows = self._rows_by.get(statement)
        if rows is None:
            rows = _fixture_rows(statement, report_type)
        return {
            "rows": rows,
            "skipped": 0,
            "reasons": {},
            "request_id": f"{self._prefix}-{statement}-{report_type}",
        }


def _install_fake(monkeypatch, adapter: FakeFinancialsAdapter) -> FakeFinancialsAdapter:
    """替换 `tools_financials` 内 `from .adapters... import FuyaoFinancialsAdapter`。"""
    monkeypatch.setattr(
        fuyao_financials_adapter, "FuyaoFinancialsAdapter", lambda *a, **k: adapter
    )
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


def _stub_urlopen(monkeypatch, *, by_path=None) -> list[str]:
    """把真实适配器的 HTTP 层打桩：按 URL path 分派，返回每次完整 URL。"""
    routes = dict(by_path or {})
    seen: list[str] = []

    def _urlopen(req, timeout=None):
        seen.append(req.full_url)
        path = urllib.parse.urlparse(req.full_url).path
        entry = routes.get(path)
        if entry is None:
            raise AssertionError(f"未配置响应的 URL path: {path}")
        if isinstance(entry, BaseException):
            raise entry
        status, body = entry
        return _FakeResponse(status, body)

    monkeypatch.setattr(
        fuyao_financials_adapter.FuyaoRestClient, "__init__", _silent_init(
            fuyao_financials_adapter.FuyaoRestClient.__init__
        )
    )
    monkeypatch.setattr("urllib.request.urlopen", _urlopen)
    return seen


def _silent_init(original):
    """真实适配器的 sleep 置空（不真睡、不读墙钟），其余参数照旧。"""
    def _init(self, api_key=None, *, sleep=None, timeout=None):
        original(self, api_key, sleep=(lambda _s: None) if sleep is None else sleep,
                 timeout=timeout)
    return _init


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    """默认给足 Key、钉死 .env 定位、把执行时刻的自然日钉为固定值（不读墙钟）。"""
    monkeypatch.setenv("HITHINK_FINANCE_API_KEY", "test-key")
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
    monkeypatch.setattr(tools_financials, "today_str", lambda: TODAY)


# ---------------------------------------------------------------- 落库与台账


class TestStore:
    def test_three_tables_land_with_verbatim_columns_units_and_ledger(
        self, pg_test, monkeypatch
    ):
        fake = _install_fake(monkeypatch, FakeFinancialsAdapter())
        result = fetch_financial_statements([CODE])

        assert result["status"] == "ok"
        assert result["tool"] == "fetch_financial_statements"
        assert result["statement_date"] == TODAY
        assert result["source"] == "fuyao"
        assert result["thscodes"] == [THSCODE]
        # 3 报表 × 2 报告类型 × 1 批次
        assert result["requests"] == 6
        assert [c[0] for c in fake.calls] == [
            "income", "income", "balance", "balance", "cash_flow", "cash_flow"
        ]
        assert [c[1] for c in fake.calls] == ["annual", "quarterly"] * 3
        assert {c[2] for c in fake.calls} == {(THSCODE,)}
        assert {c[3] for c in fake.calls} == {4}  # 缺省 limit

        # 利润表：季度 2 期 + 年度 2 期（同报告期末不同 report_type 是两行）
        income_rows = _table_rows(pg_test, "income_statement")
        assert len(income_rows) == 4
        assert {r["report_type"] for r in income_rows} == {"annual", "quarterly"}
        q3 = next(
            r for r in income_rows
            if r["report_period"] == "20250930" and r["report_type"] == "quarterly"
        )
        assert q3["thscode"] == THSCODE
        # 金额列：元 ÷10000 落万元（ADR 0006）；basic_eps 元/股不换算
        assert q3["operating_income"] == pytest.approx(14090000.0)
        assert q3["net_profit"] == pytest.approx(7730000.0)
        assert q3["basic_eps"] == pytest.approx(61.56)
        # 元信息原值 + 台账列
        assert q3["fiscal_year"] == 2025
        assert q3["fiscal_period"] == "Q3"
        assert q3["period_end_ms"] == 1759161600000
        assert q3["report_date_ms"] == 1761840000000
        assert q3["currency"] == "CNY"
        assert q3["source"] == "fuyao"
        assert q3["interest_expenses"] is None  # null 不补零

        # 资产负债表：两期 + 另一只票（null 列保持 NULL）
        balance_rows = _table_rows(pg_test, "balance_sheet")
        assert {r["thscode"] for r in balance_rows} == {"600519.SH", "000001.SZ"}
        pingan = next(r for r in balance_rows if r["thscode"] == "000001.SZ")
        assert pingan["total_current_assets"] is None
        assert pingan["assets_total"] == pytest.approx(592577700.0)

        # 现金流量表：负数保留符号
        cash_rows = _table_rows(pg_test, "cash_flow_statement")
        q3_cash = next(r for r in cash_rows if r["report_period"] == "20250930")
        assert q3_cash["invest_cash_flow_net"] == pytest.approx(-1100000.0)
        assert q3_cash["financing_cash_flow_net"] == pytest.approx(-5200000.0)

        # 台账：一个报表一条，section = 表名，trade_date = 执行时刻上海自然日
        logs = _ledger(pg_test)
        assert {log["section"] for log in logs} == set(TABLE_BY_STATEMENT.values())
        for log in logs:
            assert log["status"] == "ok"
            assert log["source"] == "fuyao"
            assert log["rows"] == 4  # 2 期季度 + 2 期年度
            assert "requests=2" in log["detail"]
            assert "codes=1 batches=1" in log["detail"]
            assert "periods=annual,quarterly" in log["detail"]
            assert "limit=4" in log["detail"]
            assert "request_ids=" in log["detail"]

    def test_rerun_overwrites_same_key_without_new_rows(self, pg_test, monkeypatch):
        _install_fake(monkeypatch, FakeFinancialsAdapter())
        fetch_financial_statements([CODE], report_types=["quarterly"])
        assert len(_table_rows(pg_test, "income_statement")) == 2
        before = _table_rows(pg_test, "income_statement")

        changed = [dict(row, operating_income=1.0) for row in _fixture_rows("income")]
        _install_fake(
            monkeypatch, FakeFinancialsAdapter(rows_by={"income": changed})
        )
        fetch_financial_statements([CODE], report_types=["quarterly"])

        after = _table_rows(pg_test, "income_statement")
        assert len(after) == 2  # 同键覆盖，不新增行
        assert {r["operating_income"] for r in after} == {1.0}
        assert [r["created_at"] for r in after] == [r["created_at"] for r in before]
        assert [r["id"] for r in after] == [r["id"] for r in before]
        # 台账逐次 append-only：两次执行各 3 行（每报表一行）
        assert len(_ledger(pg_test)) == 6

    def test_report_type_is_part_of_the_business_key(self, pg_test, monkeypatch):
        _install_fake(monkeypatch, FakeFinancialsAdapter())
        fetch_financial_statements([CODE])
        rows = [
            r for r in _table_rows(pg_test, "income_statement")
            if r["report_period"] == "20250930"
        ]
        assert sorted(r["report_type"] for r in rows) == ["annual", "quarterly"]

    def test_empty_upstream_is_empty_state_not_error(self, pg_test, monkeypatch):
        empty = {"income": [], "balance": [], "cash_flow": []}
        _install_fake(monkeypatch, FakeFinancialsAdapter(rows_by=empty))
        result = fetch_financial_statements([CODE])

        assert result["status"] == "ok"
        assert result["rows"] == 0
        assert result["empty_kind"] == "no_data_for_date"
        assert result["note"]
        assert all(v["status"] == "ok" for v in result["statements"].values())
        logs = _ledger(pg_test)
        assert [log["status"] for log in logs] == ["empty"] * 3
        assert {log["error_kind"] for log in logs} == {"no_data_for_date"}
        assert {log["rows"] for log in logs} == {0}


# ---------------------------------------------------------------- 三态失败契约


class TestFailureContract:
    def test_single_statement_failure_keeps_other_tables_and_reports_partial_error(
        self, pg_test, monkeypatch
    ):
        _install_fake(
            monkeypatch,
            FakeFinancialsAdapter(
                exc_by={"cash_flow": urllib.error.URLError("cash no route")}
            ),
        )
        result = fetch_financial_statements([CODE])

        assert result["status"] == "ok"
        assert result["statements"]["income"]["status"] == "ok"
        assert result["statements"]["cash_flow"]["status"] == "error"
        assert "cash_flow" in result["partial_error"]
        assert len(_table_rows(pg_test, "income_statement")) == 4  # 季度 2 期 + 年度 2 期
        assert _table_rows(pg_test, "cash_flow_statement") == []
        logs = {log["section"]: log for log in _ledger(pg_test)}
        assert logs["cash_flow_statement"]["status"] == "error"
        assert logs["cash_flow_statement"]["error_kind"] == "upstream_unreachable"
        assert logs["income_statement"]["status"] == "ok"

    def test_all_statements_connection_failure_is_upstream_unreachable(
        self, pg_test, monkeypatch
    ):
        _install_fake(monkeypatch, FakeFinancialsAdapter())
        fetch_financial_statements([CODE], report_types=["quarterly"])
        landed = len(_table_rows(pg_test, "income_statement"))
        assert landed == 2

        _install_fake(
            monkeypatch,
            FakeFinancialsAdapter(
                exc_by={
                    st: urllib.error.URLError(f"{st} no route")
                    for st in TABLE_BY_STATEMENT
                }
            ),
        )
        result = fetch_financial_statements([CODE])

        assert result["status"] == "error"
        assert result["error_kind"] == "upstream_unreachable"
        assert "fuyao" in result["retry_advice"]
        assert {a["failure_kind"] for a in result["attempted_sources"]} == {
            "connection"
        }
        # 全败不写任何新行：既有行原样保留
        assert len(_table_rows(pg_test, "income_statement")) == 2
        statuses = [log["status"] for log in _ledger(pg_test)]
        assert statuses.count("error") == 3

    def test_missing_key_config_error_stops_and_writes_nothing(
        self, pg_test, monkeypatch
    ):
        fake = _install_fake(
            monkeypatch,
            FakeFinancialsAdapter(
                exc_by={"income": FuyaoConfigError("fuyao 配置错误：未设置 Key")}
            ),
        )
        result = fetch_financial_statements([CODE])

        assert result["status"] == "error"
        assert result["error_kind"] == "config_error"
        # 停轮：只打了第一张报表的第一个请求，后续报表零请求
        assert len(fake.calls) == 1
        assert result["requests"] == 1
        for table in TABLE_BY_STATEMENT.values():
            assert _table_rows(pg_test, table) == []
        logs = _ledger(pg_test)
        assert [log["status"] for log in logs] == ["error"]
        assert logs[0]["section"] == "income_statement"

    def test_daily_limited_stops_remaining_requests(self, pg_test, monkeypatch):
        fake = _install_fake(
            monkeypatch,
            FakeFinancialsAdapter(
                exc_by={
                    "income": FuyaoDailyLimitError(
                        "fuyao 今日额度已达上限（HTTP 429 code=4001 daily_limited）"
                    )
                }
            ),
        )
        result = fetch_financial_statements([CODE])

        assert result["status"] == "error"
        assert result["error_kind"] == "fetch_failed"
        assert len(fake.calls) == 1  # daily_limited 立即停轮，不试第二个报告类型
        assert result["requests"] == 1
        assert _table_rows(pg_test, "income_statement") == []

    def test_partial_failure_inside_statement_keeps_landed_rows(
        self, pg_test, monkeypatch
    ):
        """同一报表的第二个报告类型失败：已落库的第一批行保留、台账记 partial_error。"""
        _install_fake(
            monkeypatch,
            FakeFinancialsAdapter(exc_by={"annual": urllib.error.URLError("annual boom")}),
        )
        result = fetch_financial_statements([CODE])

        assert result["status"] == "ok"
        # annual 失败、quarterly 成功 → 每表只剩季度两期
        assert len(_table_rows(pg_test, "income_statement")) == 2
        assert {r["report_type"] for r in _table_rows(pg_test, "income_statement")} == {
            "quarterly"
        }
        entry = result["statements"]["income"]
        assert entry["status"] == "ok"
        assert "annual" in entry["partial_error"]
        logs = {log["section"]: log for log in _ledger(pg_test)}
        assert logs["income_statement"]["status"] == "ok"
        assert "partial_error" in logs["income_statement"]["detail"]
        assert logs["income_statement"]["rows"] == 2


# ---------------------------------------------------------------- 分批、去重与参数守卫


class TestBatchingAndGuards:
    def test_codes_are_deduplicated_and_split_into_batches_of_ten(
        self, pg_test, monkeypatch
    ):
        fake = _install_fake(monkeypatch, FakeFinancialsAdapter(rows_by={
            "income": [], "balance": [], "cash_flow": []
        }))
        codes = [f"60000{i}" for i in range(MAX_BATCH_CODES)] + ["000001", "600000"]
        result = fetch_financial_statements(codes, report_types=["annual"])

        assert result["status"] == "ok"
        assert result["dropped_duplicate_codes"] == 1  # 600000 重复
        assert len(result["thscodes"]) == MAX_BATCH_CODES + 1
        # 3 报表 × 1 报告类型 × 2 批次
        assert result["requests"] == 6
        assert len(fake.calls) == 6
        batches = [set(call[2]) for call in fake.calls[:2]]
        assert [len(call[2]) for call in fake.calls[:2]] == [MAX_BATCH_CODES, 1]
        assert set().union(*batches) == set(result["thscodes"])
        assert "batches=2" in _ledger(pg_test)[0]["detail"]

    @pytest.mark.parametrize(
        "kwargs, message",
        [
            ({"report_types": []}, "report_types"),
            ({"report_types": ["yearly"]}, "report_types"),
            ({"report_types": ["annual", "annual"]}, "report_types"),
            ({"statements": ["indicators"]}, "statements"),
            ({"limit": 0}, "limit"),
            ({"limit": MAX_BATCH_CODES * 2 + 1}, "limit"),
        ],
    )
    def test_invalid_arguments_rejected_before_any_request(
        self, pg_test, monkeypatch, kwargs, message
    ):
        fake = _install_fake(monkeypatch, FakeFinancialsAdapter())
        result = fetch_financial_statements([CODE], **kwargs)

        assert result["status"] == "error"
        assert message in result["error"]
        assert fake.calls == []
        assert _ledger(pg_test) == []

    def test_empty_and_unsupported_codes_rejected_before_any_request(
        self, pg_test, monkeypatch
    ):
        fake = _install_fake(monkeypatch, FakeFinancialsAdapter())
        assert fetch_financial_statements([])["status"] == "error"
        assert fetch_financial_statements(["  "])["status"] == "error"
        bad = fetch_financial_statements(["900001"])  # 沪 B 股：非 A 股代码
        assert bad["status"] == "error"
        assert bad["error_kind"] == "unsupported"
        assert fake.calls == []
        assert _ledger(pg_test) == []

    def test_indicators_are_never_requested(self, pg_test, monkeypatch):
        """`financials/indicators` 不落库（O3）：本路径不请求指标端点。"""
        fake = _install_fake(monkeypatch, FakeFinancialsAdapter())
        fetch_financial_statements([CODE])
        assert {call[0] for call in fake.calls} == set(TABLE_BY_STATEMENT)
        for statement, path in STATEMENT_BATCH_PATHS.items():
            assert "indicators" not in path
            assert path.endswith("-batch")


# ---------------------------------------------------------------- CLI 与真实适配器路径


class TestCli:
    def test_cli_happy_path_output_shape_and_exit_code(
        self, pg_test, monkeypatch, capsys
    ):
        _install_fake(monkeypatch, FakeFinancialsAdapter())
        rc = scheduler.main(["financials-store", "--codes", CODE])
        out = json.loads(capsys.readouterr().out)

        assert rc == 0
        assert out["job"] == "financials-store"
        assert out["mode"] == "store"
        assert out["status"] == "ok"
        assert out["source"] == "fuyao"
        assert out["statement_date"] == TODAY
        assert out["requests"] == 6
        assert out["rows"] == 12  # 收入 4 + 资产 4 + 现金 4
        assert set(out["statements"]) == set(TABLE_BY_STATEMENT)
        bundles = out["params"]["report_types"]
        assert bundles == ["annual", "quarterly"]

    def test_cli_period_and_limit_options_and_statements_filter(
        self, pg_test, monkeypatch, capsys
    ):
        fake = _install_fake(monkeypatch, FakeFinancialsAdapter())
        rc = scheduler.main([
            "financials-store", "--codes", CODE, "--period", "quarterly",
            "--limit", "2", "--statements", "income",
        ])
        out = json.loads(capsys.readouterr().out)

        assert rc == 0
        assert out["params"]["report_types"] == ["quarterly"]
        assert out["params"]["limit"] == 2
        assert fake.calls == [("income", "quarterly", (THSCODE,), 2)]
        assert len(_table_rows(pg_test, "income_statement")) == 2
        assert _table_rows(pg_test, "balance_sheet") == []
        assert [log["section"] for log in _ledger(pg_test)] == ["income_statement"]

    def test_cli_missing_codes_exit_1(self, pg_test, monkeypatch, capsys):
        rc = scheduler.main(["financials-store", "--codes", ","])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["job"] == "financials-store"
        assert out["status"] == "error"
        assert "--codes" in out["error"]

    def test_cli_error_exits_1(self, pg_test, monkeypatch, capsys):
        _install_fake(
            monkeypatch,
            FakeFinancialsAdapter(
                exc_by={st: urllib.error.URLError("down") for st in TABLE_BY_STATEMENT}
            ),
        )
        rc = scheduler.main(["financials-store", "--codes", CODE])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert out["error_kind"] == "upstream_unreachable"

    def test_cli_real_adapter_via_stubbed_http_uses_batch_urls(
        self, pg_test, monkeypatch, capsys
    ):
        seen = _stub_urlopen(monkeypatch, by_path={
            STATEMENT_BATCH_PATHS["income"]: (
                200, json.dumps(_payload("income"))
            ),
            STATEMENT_BATCH_PATHS["balance"]: (
                200, json.dumps(_payload("balance"))
            ),
            STATEMENT_BATCH_PATHS["cash_flow"]: (
                200, json.dumps(_payload("cash_flow"))
            ),
        })
        rc = scheduler.main([
            "financials-store", "--codes", CODE, "--period", "quarterly",
        ])
        out = json.loads(capsys.readouterr().out)

        assert rc == 0
        assert out["status"] == "ok"
        assert len(seen) == 3  # 三报表 × 单报告类型 × 1 批次
        for url in seen:
            parsed = urllib.parse.urlparse(url)
            assert parsed.path.endswith("-batch")
            query = urllib.parse.parse_qs(parsed.query)
            assert query["thscodes"] == [THSCODE]
            assert query["period"] == ["quarterly"]
            assert query["limit"] == ["4"]
            assert "start" not in query and "end" not in query
        assert out["requests"] == 3
        assert len(_table_rows(pg_test, "income_statement")) == 2
        # request_id 记进台账 detail（真实适配器从信封取）
        detail = _ledger(pg_test, section="income_statement")[0]["detail"]
        assert REQUEST_ID["income"] in detail


# ---------------------------------------------------------------- repository 边界


class TestRepository:
    def test_upsert_dedupes_duplicate_business_keys_last_wins(self, pg_test):
        rows = _fixture_rows("income")
        dup = [rows[0], dict(rows[0], net_profit=42.0)]
        conn = psycopg2.connect(pg_test)
        try:
            written = upsert_financial_statement_rows(conn, "income", dup)
        finally:
            conn.close()
        assert written == 1
        (landed,) = _table_rows(pg_test, "income_statement")
        assert landed["net_profit"] == pytest.approx(42.0)  # last-wins

    def test_upsert_empty_rows_is_noop(self, pg_test):
        conn = psycopg2.connect(pg_test)
        try:
            assert upsert_financial_statement_rows(conn, "balance", []) == 0
        finally:
            conn.close()
        assert _table_rows(pg_test, "balance_sheet") == []

    def test_upsert_unknown_statement_raises(self, pg_test):
        conn = psycopg2.connect(pg_test)
        try:
            with pytest.raises(ValueError):
                upsert_financial_statement_rows(conn, "indicators", [])
        finally:
            conn.close()

    def test_fetch_error_kind_is_connection_for_network_failures(self, pg_test):
        """回归：URLError 经 fetch_failure_kind 仍判连接级（三态聚合依据）。"""
        from qstock_core.domain.errors import fetch_failure_kind

        assert fetch_failure_kind(urllib.error.URLError("x")) == "connection"
        assert fetch_failure_kind(FetchError("biz")) == "other"


class TestWindowMode:
    """区间模式（issue #342）：start/end 毫秒戳、互斥/跨度校验、台账窗口披露。"""

    def _init(self, pg_test):
        from qstock_cli.ddl import ensure_schema

        conn = psycopg2.connect(pg_test)
        ensure_schema(conn)
        conn.close()

    def test_window_mode_passes_ms_and_ledger_detail(self, pg_test):
        self._init(pg_test)
        from qstock_cli.adapters.fuyao_financials_adapter import window_bounds_ms
        from qstock_cli.tools_financials import fetch_financial_statements
        from qstock_core.read_model.ledger import select_collection_log

        start_ms, end_ms = window_bounds_ms("20160101", "20251231")
        assert (start_ms, end_ms) == window_bounds_ms("20160101", "20251231")
        fake = FakeFinancialsAdapter()
        result = fetch_financial_statements(
            ["600519"], limit=None, start_ms=start_ms, end_ms=end_ms,
            adapter=fake,
        )
        assert result["status"] == "ok"
        # 请求数 = 3 报表 × 2 报告类型 × 1 批 = 6（区间不改变请求数公式）
        assert len(fake.window_calls) == 6
        assert fake.calls == []  # 没有 limit 模式请求
        assert all(c[3] == start_ms and c[4] == end_ms for c in fake.window_calls)
        conn = psycopg2.connect(pg_test)
        try:
            rows = select_collection_log(conn, section="income_statement", limit=5)
        finally:
            conn.close()
        assert rows
        detail = rows[0]["detail"]
        assert "window=20160101-20251231" in detail
        assert "limit=" not in detail
        assert "requests=2" in detail  # 单表：2 报告类型 × 1 批
        assert result["requests"] == 6  # 三表合计

    def test_window_and_limit_are_mutually_exclusive(self):
        from qstock_cli.adapters.fuyao_financials_adapter import window_bounds_ms
        from qstock_cli.tools_financials import fetch_financial_statements

        start_ms, end_ms = window_bounds_ms("20160101", "20251231")
        res = fetch_financial_statements(
            ["600519"], limit=4, start_ms=start_ms, end_ms=end_ms
        )
        assert res["status"] == "error"
        assert "互斥" in res["error"]

    def test_window_requires_both_bounds(self):
        from qstock_cli.adapters.fuyao_financials_adapter import window_bounds_ms
        from qstock_cli.tools_financials import fetch_financial_statements

        start_ms, _ = window_bounds_ms("20160101", "20251231")
        res = fetch_financial_statements(["600519"], start_ms=start_ms)
        assert res["status"] == "error"
        assert "成对" in res["error"]

    def test_window_span_over_ten_years_rejected(self):
        from qstock_cli.adapters.fuyao_financials_adapter import window_bounds_ms
        from qstock_cli.tools_financials import fetch_financial_statements

        start_ms, end_ms = window_bounds_ms("20150101", "20251231")  # 11 自然年
        res = fetch_financial_statements(["600519"], start_ms=start_ms, end_ms=end_ms)
        assert res["status"] == "error"
        assert "自然年" in res["error"]

    def _cli(self, monkeypatch, capsys, argv):
        fake = FakeFinancialsAdapter()
        monkeypatch.setattr(
            fuyao_financials_adapter, "FuyaoFinancialsAdapter",
            lambda *a, **k: fake,
        )
        rc = scheduler.main(argv)
        out = json.loads(capsys.readouterr().out)
        return rc, out, fake

    def test_cli_window_happy_path(self, pg_test, monkeypatch, capsys):
        self._init(pg_test)
        rc, out, fake = self._cli(
            monkeypatch, capsys,
            ["financials-store", "--codes", "600519",
             "--start", "20160101", "--end", "20251231"],
        )
        assert rc == 0
        assert out["status"] == "ok"
        assert out["params"]["start_ms"] == 1451577600000
        assert out["params"]["end_ms"] == 1767196799000
        assert out["params"]["limit"] is None
        assert len(fake.window_calls) == 6
        assert fake.calls == []

    def test_cli_window_requires_pair(self, pg_test, monkeypatch, capsys):
        self._init(pg_test)
        rc, out, fake = self._cli(
            monkeypatch, capsys,
            ["financials-store", "--codes", "600519", "--start", "20160101"],
        )
        assert rc == 1
        assert "成对" in out["error"]
        assert fake.calls == [] and fake.window_calls == []

    def test_cli_limit_and_window_mutually_exclusive(self, pg_test, monkeypatch, capsys):
        self._init(pg_test)
        rc, out, fake = self._cli(
            monkeypatch, capsys,
            ["financials-store", "--codes", "600519", "--limit", "4",
             "--start", "20160101", "--end", "20251231"],
        )
        assert rc == 1
        assert "互斥" in out["error"]
        assert fake.window_calls == []

    def test_cli_end_before_start_rejected(self, pg_test, monkeypatch, capsys):
        self._init(pg_test)
        rc, out, fake = self._cli(
            monkeypatch, capsys,
            ["financials-store", "--codes", "600519",
             "--start", "20251231", "--end", "20160101"],
        )
        assert rc == 1
        assert "早于" in out["error"]
        assert fake.window_calls == []

    def test_cli_span_over_ten_years_rejected_before_request(
        self, pg_test, monkeypatch, capsys
    ):
        self._init(pg_test)
        rc, out, fake = self._cli(
            monkeypatch, capsys,
            ["financials-store", "--codes", "600519",
             "--start", "20150101", "--end", "20251231"],
        )
        assert rc == 1
        assert "自然年" in out["error"]
        assert fake.window_calls == []
