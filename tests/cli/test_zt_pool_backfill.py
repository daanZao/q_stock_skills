"""zt_pool 三池区间历史回补固定入口的测试（issue #290 票 A）。

覆盖：批量入口参数与形状（`limitpool --start/--end`，与 `--date`/`--probe`
互斥）、**只补缺的**（已有行的池跳过不覆盖 / 缺池才抓，含「当日已有 ok 台账行
但个别池无行」的守卫细化）、**连续 3 个交易日连接级失败即熔断停轮**（收到响应
重置、整日跳过不计不重置）、失败日写原因台账、**幂等重跑 / 断点续跑**。

fuyao 适配器用按交易日脚本化的 fake（`fuyao_adapter.FuyaoAdapter` 被替换），
不触网；落库与台账断言打真实 PG 测试库。行集取 `tests/fixtures/fuyao/` 的三池
fixture（每池 2 行，共 6 行）。
"""

import json
import urllib.error

import psycopg2
import pytest

from qstock_cli import scheduler
from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import map_pool_rows
from qstock_cli.repository import upsert_board_rows
from qstock_cli.tools_board import fetch_board_snapshot
from qstock_core.domain.errors import FetchError
from qstock_core.domain.fields import ZT_POOL_FIELDS
from qstock_core.read_model.ledger import select_collection_log
from tests.support.fixtures import fixtures

FIXTURES = fixtures("fuyao")
POOL_FIXTURES = {
    "zt": "limit_up_pool.json",
    "dt": "limit_down_pool.json",
    "zb": "limit_break_pool.json",
}

# 固定交易日窗口（不读墙钟）：20261201–20261207 内交易日 = 01/02/03/04/07
D1, D2, D3, D4, D5 = "20261201", "20261202", "20261203", "20261204", "20261207"

ROWS_PER_DAY = 6  # 三池各 2 行


def _fixture_rows(pool: str = "zt") -> list[dict]:
    payload = json.loads(
        (FIXTURES / POOL_FIXTURES[pool]).read_text(encoding="utf-8")
    )
    return map_pool_rows(payload["data"]["item"], pool)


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


def _seed_rows(pg_test, rows: list[dict], trade_date: str) -> None:
    """直接落旧行（不写台账），模拟库内既有数据。"""
    conn = psycopg2.connect(pg_test)
    upsert_board_rows(conn, "zt_pool", "trade_date",
                      ("pool_type", "stock_code"), ZT_POOL_FIELDS,
                      trade_date, rows)
    conn.close()


def _pool_codes(pg_test, trade_date: str) -> dict[str, set[str]]:
    """当日各池落库代码集合（三种池都出现，空池为空集）。"""
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT pool_type, stock_code FROM zt_pool WHERE trade_date = %s",
            (trade_date,),
        )
        rows = cur.fetchall()
    conn.close()
    out: dict[str, set[str]] = {"zt": set(), "dt": set(), "zb": set()}
    for pool_type, code in rows:
        out.setdefault(pool_type, set()).add(code)
    return out


def _ledger(pg_test, trade_date: str | None = None) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    try:
        return select_collection_log(
            conn, trade_date=trade_date, section="zt_pool", limit=50
        )
    finally:
        conn.close()


class ScriptedFuyaoAdapter:
    """按交易日脚本化的 fuyao fake（`plan[trade_date]` 决定该日三池成败）。

    每个交易日 spec 可给 `exc`（三池皆抛）、`pool_exc`（按池抛）、
    `pool_rows`（按池返回给定行/None/空列表）；缺省返回三池 fixture 行。
    记录每次调用 `(trade_date, pool)`，供断言「串行、只打缺失池、零请求」。
    """

    name = "fuyao"

    def __init__(self, plan=None):
        self._plan = dict(plan or {})
        self.calls: list[tuple[str, str]] = []

    def _fetch(self, pool: str, trade_date: str):
        self.calls.append((trade_date, pool))
        spec = self._plan.get(trade_date, {})
        pool_exc = spec.get("pool_exc") or {}
        if pool in pool_exc:
            raise pool_exc[pool]
        exc = spec.get("exc")
        if exc is not None:
            raise exc
        pool_rows = spec.get("pool_rows") or {}
        if pool in pool_rows:
            return pool_rows[pool]
        return _fixture_rows(pool)

    def fetch_zt_pool(self, trade_date):
        return self._fetch("zt", trade_date)

    def fetch_dt_pool(self, trade_date):
        return self._fetch("dt", trade_date)

    def fetch_zb_pool(self, trade_date):
        return self._fetch("zb", trade_date)

    @property
    def called_days(self) -> list[str]:
        """被调用过的交易日（保持调用顺序，去重）。"""
        days: list[str] = []
        for day, _ in self.calls:
            if day not in days:
                days.append(day)
        return days


def _install_fake(monkeypatch, adapter: ScriptedFuyaoAdapter) -> ScriptedFuyaoAdapter:
    monkeypatch.setattr(fuyao_adapter, "FuyaoAdapter", lambda *a, **k: adapter)
    return adapter


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    """默认给足 Key 并把 .env 定位钉到不存在的文件。"""
    monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, "test-key")
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))


class TestBackfillEntryPoint:
    def test_window_lands_every_trading_day_serially(
        self, pg_test, monkeypatch, capsys
    ):
        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        rc = scheduler.main(["limitpool", "--start", D1, "--end", D4])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["job"] == "limitpool"
        assert out["mode"] == "backfill"
        assert out["status"] == "ok"
        assert out["start"] == D1 and out["end"] == D4
        assert out["trading_days"] == 4  # 20261201–20261204 四个交易日
        assert out["visited_days"] == 4
        assert out["attempted_days"] == 4
        assert out["skipped_days"] == 0
        assert out["failed_days"] == 0
        assert out["rows_written"] == 4 * ROWS_PER_DAY
        assert "aborted" not in out
        assert [d["trade_date"] for d in out["days"]] == [D1, D2, D3, D4]
        for day in out["days"]:
            assert day["status"] == "ok"
            assert day["rows"] == ROWS_PER_DAY
            assert day["written_rows"] == ROWS_PER_DAY
            assert day["fetched_pools"] == ["zt", "dt", "zb"]
            assert day["skipped_pools"] == []

        # 串行：逐日三池按 zt/dt/zb 顺序，前一日三池全跑完才进下一日
        assert fake.calls == [
            (day, pool) for day in (D1, D2, D3, D4) for pool in ("zt", "dt", "zb")
        ]
        for day in (D1, D2, D3, D4):
            pools = _pool_codes(pg_test, day)
            assert pools == {
                "zt": {"603986", "000555"},
                "dt": {"603009", "000826"},
                "zb": {"002242", "002256"},
            }
            (log,) = _ledger(pg_test, day)
            assert log["status"] == "ok"
            assert log["source"] == "fuyao"
            assert log["rows"] == ROWS_PER_DAY

    def test_weekend_only_range_errors_without_upstream_request(
        self, pg_test, monkeypatch, capsys
    ):
        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        rc = scheduler.main(["limitpool", "--start", "20261128", "--end", "20261129"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert out["mode"] == "backfill"
        assert "无交易日" in out["error"]
        assert fake.calls == []

    def test_start_after_end_errors(self, pg_test, monkeypatch, capsys):
        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        rc = scheduler.main(["limitpool", "--start", D4, "--end", D1])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert "晚于" in out["error"]
        assert fake.calls == []

    def test_start_requires_end(self, pg_test, monkeypatch, capsys):
        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        rc = scheduler.main(["limitpool", "--start", D1])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert "--start" in out["error"] and "--end" in out["error"]
        assert fake.calls == []

    def test_start_end_exclusive_with_date(self, pg_test, monkeypatch, capsys):
        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        rc = scheduler.main(
            ["limitpool", "--date", D1, "--start", D1, "--end", D2]
        )
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert "互斥" in out["error"]
        assert fake.calls == []

    def test_start_end_exclusive_with_probe(self, pg_test, monkeypatch, capsys):
        monkeypatch.setattr(
            fuyao_adapter, "probe",
            lambda: pytest.fail("--probe 与 --start/--end 互斥，不得探活"),
        )
        rc = scheduler.main(["limitpool", "--probe", "--start", D1, "--end", D2])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert "互斥" in out["error"]

    def test_date_mode_still_single_day(self, pg_test, monkeypatch, capsys):
        """`--date` 语义不变：只跑当日两段（zt_pool + strong_stocks 自算）。"""
        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        rc = scheduler.main(["limitpool", "--date", D1])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["trade_date"] == D1
        assert "mode" not in out  # 单日入口输出形状未变
        assert out["sections"]["zt_pool"]["source"] == "fuyao"
        assert out["sections"]["strong_stocks"]["source"] == "selfcalc"
        assert fake.calls == [(D1, "zt"), (D1, "dt"), (D1, "zb")]


class TestOnlyMissingPools:
    def test_days_with_all_three_pools_are_skipped_and_rerun_is_idempotent(
        self, pg_test, monkeypatch, capsys
    ):
        _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        rc = scheduler.main(["limitpool", "--start", D1, "--end", D2])
        assert rc == 0
        capsys.readouterr()
        before = {day: _pool_codes(pg_test, day) for day in (D1, D2)}

        # 断点续跑/幂等重跑：同一条命令再跑一遍，零上游请求、行集不动
        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        rc = scheduler.main(["limitpool", "--start", D1, "--end", D2])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["status"] == "ok"
        assert out["attempted_days"] == 0
        assert out["skipped_days"] == 2
        assert out["rows_written"] == 0
        assert fake.calls == []
        assert [d["status"] for d in out["days"]] == ["skipped", "skipped"]
        for day in (D1, D2):
            assert out_day(out, day)["fetched_pools"] == []
            assert out_day(out, day)["skipped_pools"] == ["zt", "dt", "zb"]
            assert _pool_codes(pg_test, day) == before[day]
            # 跳过也落一行台账（skip 明细可审计）
            logs = _ledger(pg_test, day)
            assert logs[0]["status"] == "ok"
            assert "skip" in logs[0]["detail"]

    def test_missing_pool_is_refetched_after_ok_ledger_and_existing_rows_kept(
        self, pg_test, monkeypatch, capsys
    ):
        """守卫细化（issue #290）：当日有 ok 台账行但缺 dt 池 → 只补 dt，不覆盖 zt/zb。"""
        _seed_rows(pg_test, [
            _old_row("600001"), _old_row("600002"),
            _old_row("600004", pool_type="zb"),
        ], D1)
        # 当日已有 ok 台账行（旧守卫会整日跳过、洞永远补不上）
        from qstock_cli.ledger import record_collection

        conn = psycopg2.connect(pg_test)
        record_collection(conn, trade_date=D1, section="zt_pool", status="ok",
                          source="fuyao", rows=3, detail="三池抓取")
        conn.close()

        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        rc = scheduler.main(["limitpool", "--start", D1, "--end", D1])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["status"] == "ok"
        assert out["attempted_days"] == 1
        assert out["rows_written"] == 2  # 只补 dt 两行
        day = out["days"][0]
        assert day["status"] == "ok"
        assert day["fetched_pools"] == ["dt"]
        assert day["skipped_pools"] == ["zt", "zb"]
        assert day["rows"] == 5  # zt 2 + zb 1 既有 + dt 2 新补
        # 只打缺失池：已有行的 zt/zb 一个请求都没发
        assert fake.calls == [(D1, "dt")]

        pools = _pool_codes(pg_test, D1)
        assert pools["zt"] == {"600001", "600002"}  # 旧行原样保留、未被覆盖
        assert pools["zb"] == {"600004"}
        assert pools["dt"] == {"603009", "000826"}  # 缺池补齐
        logs = _ledger(pg_test, D1)
        assert logs[0]["status"] == "ok"
        assert logs[0]["rows"] == 5
        assert "skip: zt,zb" in logs[0]["detail"]

    def test_partial_day_failure_is_repaired_by_missing_pool_on_rerun(
        self, pg_test, monkeypatch, capsys
    ):
        """首轮 dt 连接级失败（zt/zb 已落库）→ 重跑只补 dt（断点续跑）。"""
        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter(
            plan={D1: {"pool_exc": {"dt": urllib.error.URLError("dt no route")}}}
        ))
        rc = scheduler.main(["limitpool", "--start", D1, "--end", D1])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0  # 部分成功：段仍 ok，失败池进 partial_error
        day = out["days"][0]
        assert day["status"] == "ok"
        assert day["partial_error"].startswith("dt: ")
        assert day["fetched_pools"] == ["zt", "zb"]
        assert _pool_codes(pg_test, D1)["dt"] == set()
        assert fake.calls == [(D1, "zt"), (D1, "dt"), (D1, "zb")]

        fake2 = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        rc = scheduler.main(["limitpool", "--start", D1, "--end", D1])
        out2 = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out2["days"][0]["fetched_pools"] == ["dt"]
        assert out2["days"][0]["skipped_pools"] == ["zt", "zb"]
        assert fake2.calls == [(D1, "dt")]
        assert _pool_codes(pg_test, D1)["dt"] == {"603009", "000826"}

    def test_non_connection_failure_records_reason_and_continues(
        self, pg_test, monkeypatch, capsys
    ):
        """非连接级失败（日额度上限）：当日记 error 台账、不熔断、下一日照常跑。"""
        _install_fake(monkeypatch, ScriptedFuyaoAdapter(
            plan={D1: {"exc": FetchError(
                "fuyao 今日额度已达上限（HTTP 429 code=4001 daily_limited）")}}
        ))
        rc = scheduler.main(["limitpool", "--start", D1, "--end", D2])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert out["failed_days"] == 1
        assert out["attempted_days"] == 2
        assert "aborted" not in out
        failed = out_day(out, D1)
        assert failed["status"] == "error"
        assert failed["error_kind"] == "fetch_failed"  # 收到响应，非连接级
        assert "daily_limited" in failed["error"]
        assert out_day(out, D2)["status"] == "ok"
        logs = _ledger(pg_test, D1)
        assert logs[0]["status"] == "error"
        assert logs[0]["error_kind"] == "fetch_failed"


class TestCircuitBreaker:
    def test_three_consecutive_connection_failures_stop_the_round(
        self, pg_test, monkeypatch, capsys
    ):
        plan = {day: {"exc": urllib.error.URLError("no route")}
                for day in (D1, D2, D3, D4, D5)}
        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter(plan=plan))
        rc = scheduler.main(["limitpool", "--start", D1, "--end", D5])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert out["trading_days"] == 5
        assert out["visited_days"] == 3  # 熔断在第三个失败日之后
        assert out["failed_days"] == 3
        assert out["skipped_days"] == 0
        assert out["rows_written"] == 0
        assert out["consecutive_failure_limit"] == 3
        assert out["aborted"] == {
            "reason": "consecutive_connection_failures",
            "consecutive_failures": 3,
            "limit": 3,
            "last_trade_date": D3,
            "remaining_days": 2,
        }
        assert [d["trade_date"] for d in out["days"]] == [D1, D2, D3]
        for day in out["days"]:
            assert day["status"] == "error"
            assert day["error_kind"] == "upstream_unreachable"
            assert day["fetched_pools"] == []
        # 熔断后不再打余下交易日（D4/D5 零请求）
        assert fake.called_days == [D1, D2, D3]
        assert (D4, "zt") not in fake.calls and (D5, "zt") not in fake.calls
        for day in (D1, D2, D3):
            (log,) = _ledger(pg_test, day)
            assert log["status"] == "error"
            assert log["error_kind"] == "upstream_unreachable"
        assert _ledger(pg_test, D4) == []
        assert _pool_codes(pg_test, D1) == {"zt": set(), "dt": set(), "zb": set()}

    def test_response_resets_consecutive_failure_counter(
        self, pg_test, monkeypatch, capsys
    ):
        """收到响应即重置：两败一成两败（窗口 5 日）不触发熔断。"""
        fail = {"exc": urllib.error.URLError("no route")}
        _install_fake(monkeypatch, ScriptedFuyaoAdapter(plan={
            D1: fail, D2: fail, D3: {}, D4: fail, D5: fail,
        }))
        rc = scheduler.main(["limitpool", "--start", D1, "--end", D5])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1  # 有失败日 → 整体 error，但未被熔断截断
        assert out["status"] == "error"
        assert "aborted" not in out
        assert out["visited_days"] == 5
        assert out["attempted_days"] == 5
        assert out["failed_days"] == 4
        assert [d["trade_date"] for d in out["days"]] == [D1, D2, D3, D4, D5]
        assert out_day(out, D3)["status"] == "ok"
        assert out_day(out, D3)["written_rows"] == ROWS_PER_DAY

    def test_skipped_days_neither_count_nor_reset(
        self, pg_test, monkeypatch, capsys
    ):
        """整日跳过（零请求）既不计入连续失败、也不重置：隔一天的两次失败仍累计。"""
        _seed_rows(pg_test, [
            _old_row("600001"), _old_row("600004", pool_type="dt"),
            _old_row("600005", pool_type="zb"),
        ], D2)  # D2 三池全有行 → 整日跳过
        fail = {"exc": urllib.error.URLError("no route")}
        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter(plan={
            D1: fail, D3: fail, D4: fail, D5: fail,
        }))
        rc = scheduler.main(["limitpool", "--start", D1, "--end", D5])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["visited_days"] == 4  # D1 败、D2 跳过、D3 败、D4 败 → 熔断
        assert out_day(out, D2)["status"] == "skipped"
        assert out["aborted"]["last_trade_date"] == D4
        assert out["aborted"]["remaining_days"] == 1
        assert fake.called_days == [D1, D3, D4]
        assert _ledger(pg_test, D5) == []

    def test_counter_reset_by_rerun_after_abort(self, pg_test, monkeypatch, capsys):
        """熔断后重跑同命令：从缺口继续（已熔断的失败日重新尝试、成功的日跳过）。"""
        fail = {day: {"exc": urllib.error.URLError("no route")}
                for day in (D1, D2, D3)}
        _install_fake(monkeypatch, ScriptedFuyaoAdapter(plan=fail))
        rc = scheduler.main(["limitpool", "--start", D1, "--end", D4])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["visited_days"] == 3 and out["aborted"]["remaining_days"] == 1
        capsys.readouterr()

        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        rc = scheduler.main(["limitpool", "--start", D1, "--end", D4])
        out2 = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out2["status"] == "ok"
        assert out2["attempted_days"] == 4  # 三个失败日 + 未跑到的 D4 全部补上
        assert out2["failed_days"] == 0
        assert out2["rows_written"] == 4 * ROWS_PER_DAY
        assert fake.calls == [
            (day, pool) for day in (D1, D2, D3, D4) for pool in ("zt", "dt", "zb")
        ]
        for day in (D1, D2, D3, D4):
            assert len(_pool_codes(pg_test, day)["zt"]) == 2


class TestSectionGuardRefinement:
    """`--date` 与回补共用同一守卫（tools_board._zt_pool_section）。"""

    def test_all_pools_present_skips_whole_day_without_upstream(self, pg_test, monkeypatch):
        _seed_rows(pg_test, [
            _old_row("600001"), _old_row("600004", pool_type="dt"),
            _old_row("600005", pool_type="zb"),
        ], D1)
        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        result = fetch_board_snapshot(trade_date=D1, sections=["zt_pool"])
        section = result["sections"]["zt_pool"]
        assert section["status"] == "ok"
        assert section["rows"] == 3
        assert section["fetched_pools"] == []
        assert section["skipped_pools"] == ["zt", "dt", "zb"]
        assert "每日一次" in section["note"]
        assert fake.calls == []

    def test_missing_pools_only_are_fetched(self, pg_test, monkeypatch):
        _seed_rows(pg_test, [_old_row("600001")], D1)  # 只有 zt 有行
        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        result = fetch_board_snapshot(trade_date=D1, sections=["zt_pool"])
        section = result["sections"]["zt_pool"]
        assert section["status"] == "ok"
        assert section["fetched_pools"] == ["dt", "zb"]
        assert section["skipped_pools"] == ["zt"]
        assert section["written_rows"] == 4
        assert section["rows"] == 5
        assert fake.calls == [(D1, "dt"), (D1, "zb")]


def out_day(out: dict, trade_date: str) -> dict:
    """从回补输出里取指定交易日的逐日结果。"""
    for entry in out.get("days", []):
        if entry["trade_date"] == trade_date:
            return entry
    raise AssertionError(f"逐日结果缺 {trade_date}: {out.get('days')}")
