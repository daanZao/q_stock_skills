"""旧源 `zt_pool` 修复固定 CLI 测试（issue #435 / ADR 0035 §6）。

覆盖：dry-run 受影响日/行数与范围原因（零上游请求、零写库）、显式 repair
入口绕开「每日一次」守卫并以 fuyao 官方重取整日整池原子替换、逐日逻辑备份
与还原、断点续跑（已修复日跳过 / 失败日重试）、台账 `repair` 标记、
与日线事实不符行只披露不自算改写、不碰历史 `conclusions`。
"""

import json
from pathlib import Path

import psycopg2
import pytest

from qstock_cli import scheduler
from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import map_pool_rows
from qstock_cli.ledger import record_collection
from qstock_cli.repository import replace_zt_pool_day, upsert_board_rows
from qstock_core.domain.fields import ZT_POOL_FIELDS
from qstock_core.read_model.ledger import select_collection_log
from tests.support.fixtures import fixtures

FIXTURES = fixtures("fuyao")
POOL_FIXTURES = {
    "zt": "limit_up_pool.json",
    "dt": "limit_down_pool.json",
    "zb": "limit_break_pool.json",
}

D_BAD = "20261215"
D_MIX = "20261216"
D_CLEAN = "20261217"
D_REPAIRED = "20261218"
D_OUT = "20261221"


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
        "consecutive_boards": 5,
        "continue_day_text": None,
        "is_st": None,
    }


def _seed_rows(pg_test, trade_date: str, rows: list[dict]) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        upsert_board_rows(
            conn, "zt_pool", "trade_date",
            ("pool_type", "stock_code"), ZT_POOL_FIELDS,
            trade_date, rows,
        )
    finally:
        conn.close()


def _seed_ledger(pg_test, trade_date: str, *, status: str = "ok",
                 source: str | None = "ths", detail: str | None = None,
                 rows: int | None = None) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        record_collection(
            conn, trade_date=trade_date, section="zt_pool", status=status,
            source=source, rows=rows, detail=detail,
        )
    finally:
        conn.close()


def _ledger(pg_test, trade_date: str) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    try:
        return select_collection_log(
            conn, trade_date=trade_date, section="zt_pool", limit=50
        )
    finally:
        conn.close()


def _table_rows(pg_test, trade_date: str) -> list[dict]:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM zt_pool WHERE trade_date = %s"
                " ORDER BY pool_type, stock_code",
                (trade_date,),
            )
            cols = [d.name for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        conn.close()


class ScriptedFuyaoAdapter:
    """按交易日脚本化的 fuyao fake；记录所有 (trade_date, pool) 请求。"""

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
    monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, "test-key")
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))


class TestZtPoolRepairDryRun:
    def test_dry_run_reports_affected_days_and_rows_without_requests_or_writes(
        self, pg_test, monkeypatch, capsys, tmp_path
    ):
        _seed_rows(pg_test, D_BAD, [_old_row("600001"), _old_row("600002")])
        _seed_rows(pg_test, D_MIX, [_old_row("600001", "zt")])
        _seed_rows(pg_test, D_CLEAN, [_old_row("600001")])
        _seed_rows(pg_test, D_REPAIRED, [_old_row("600001")])
        _seed_rows(pg_test, D_OUT, [_old_row("600001")])
        _seed_ledger(pg_test, D_BAD, source="ths", rows=2)
        # 混源：旧源成功行 + fuyao 成功行
        _seed_ledger(pg_test, D_MIX, source="ths", rows=1)
        _seed_ledger(pg_test, D_MIX, source="fuyao", rows=1)
        _seed_ledger(pg_test, D_CLEAN, source="fuyao", rows=1)
        # 已修复标记：原旧源台账仍在（append-only），最新 repair 成功行覆盖判定
        _seed_ledger(pg_test, D_REPAIRED, source="ths", rows=1)
        _seed_ledger(
            pg_test, D_REPAIRED, source="fuyao", rows=1,
            detail="repair; pools=zt:1,dt:0,zb:0; rows=1; mismatches=0",
        )
        _seed_ledger(pg_test, D_OUT, source="ths", rows=1)

        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        backup_dir = tmp_path / "backup"
        rc = scheduler.main([
            "zt-pool-repair", "--start", D_BAD, "--end", D_REPAIRED,
            "--backup-dir", str(backup_dir), "--dry-run",
        ])
        out = json.loads(capsys.readouterr().out)

        assert rc == 0
        assert out["job"] == "zt-pool-repair"
        assert out["mode"] == "dry-run"
        assert out["dry_run"] is True
        assert out["status"] == "ok"
        assert out["start"] == D_BAD and out["end"] == D_REPAIRED
        assert out["affected_days"] == 2
        assert out["affected_rows"] == 3
        assert out["skipped_repaired_days"] == 1
        assert fake.calls == []
        assert not backup_dir.exists()
        by_day = {d["trade_date"]: d for d in out["days"]}
        assert sorted(by_day) == [D_BAD, D_MIX]
        assert by_day[D_BAD]["reason"] == "non_fuyao_source"
        assert by_day[D_BAD]["rows"] == 2
        assert by_day[D_MIX]["reason"] == "mixed_source"
        assert by_day[D_MIX]["rows"] == 1
        # 零写库：行与台账均保持原样
        assert len(_table_rows(pg_test, D_BAD)) == 2
        assert len(_ledger(pg_test, D_BAD)) == 1
        assert len(_table_rows(pg_test, D_OUT)) == 1


def _seed_daily_raw(pg_test, trade_date: str, rows: list[dict]) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            for row in rows:
                cur.execute(
                    "INSERT INTO stock_daily_raw (stock_code, trade_date, close,"
                    " change_percent, source) VALUES (%s, %s, %s, %s, %s)"
                    " ON CONFLICT (stock_code, trade_date) DO UPDATE SET"
                    " close=EXCLUDED.close, change_percent=EXCLUDED.change_percent",
                    (row["stock_code"], trade_date, row.get("close"),
                     row.get("change_percent"), "test"),
                )
        conn.commit()
    finally:
        conn.close()


def _seed_conclusion(pg_test, trade_date: str, payload_text: str) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO conclusions (subject_type, subject_code, trade_date,"
                " conclusion_type, payload) VALUES ('market', '_market', %s,"
                " 'daily_review.close', %s::jsonb)",
                (trade_date, payload_text),
            )
        conn.commit()
    finally:
        conn.close()


def _conclusion(pg_test, trade_date: str):
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT payload FROM conclusions WHERE trade_date = %s"
                " AND conclusion_type = 'daily_review.close'",
                (trade_date,),
            )
            row = cur.fetchone()
            return row[0] if row else None
    finally:
        conn.close()


class TestZtPoolRepairRun:
    def test_repair_replaces_affected_day_marks_ledger_and_discloses_mismatches(
        self, pg_test, monkeypatch, capsys, tmp_path
    ):
        # 受影响日：旧源行含幽灵代码、旧连板数、缺 is_st/continue_day_text
        _seed_rows(pg_test, D_BAD, [
            _old_row("600001"), _old_row("600002"),
            _old_row("600004", "dt"),
        ])
        # 干净 fuyao 日与窗口外日期不应被触碰
        _seed_rows(pg_test, D_CLEAN, [_old_row("600001")])
        _seed_rows(pg_test, D_OUT, [_old_row("600009")])
        _seed_ledger(pg_test, D_BAD, source="ths", rows=3)
        _seed_ledger(pg_test, D_CLEAN, source="fuyao", rows=1)
        _seed_ledger(pg_test, D_OUT, source="ths", rows=1)
        # 日线事实：603986 与官方价/涨跌幅不符；002242 无日线行（缺失只计数）
        _seed_daily_raw(pg_test, D_BAD, [
            {"stock_code": "603986", "close": 999.0, "change_percent": 0.0},
            {"stock_code": "000555", "close": 6.66, "change_percent": 9.96},
            {"stock_code": "603009", "close": 71.87, "change_percent": -10.005},
            {"stock_code": "000826", "close": 0.39, "change_percent": -9.3023},
            {"stock_code": "002256", "close": 2.44, "change_percent": 7.0175},
        ])
        # 历史结论不得被重写
        _seed_conclusion(pg_test, D_BAD, json.dumps({"verdict": "旧结论"}))
        conclusion_before = _conclusion(pg_test, D_BAD)

        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        backup_dir = tmp_path / "backup"
        rc = scheduler.main([
            "zt-pool-repair", "--start", D_BAD, "--end", D_CLEAN,
            "--backup-dir", str(backup_dir),
        ])
        out = json.loads(capsys.readouterr().out)

        assert rc == 0, json.dumps(out, ensure_ascii=False)
        assert out["job"] == "zt-pool-repair"
        assert out["mode"] == "repair"
        assert out["status"] == "ok"
        assert out["dry_run"] is False
        assert out["affected_days"] == 1
        assert out["repaired_days"] == 1
        assert out["failed_days"] == 0
        assert fake.called_days == [D_BAD]
        assert fake.calls == [
            (D_BAD, "zt"), (D_BAD, "dt"), (D_BAD, "zb")
        ]

        # 目标日整日整池替换为官方 6 行（幽灵旧行消失），官方列补齐
        rows = _table_rows(pg_test, D_BAD)
        assert len(rows) == 6
        by_key = {(r["pool_type"], r["stock_code"]): r for r in rows}
        assert set(by_key) == {
            ("zt", "603986"), ("zt", "000555"),
            ("dt", "603009"), ("dt", "000826"),
            ("zb", "002242"), ("zb", "002256"),
        }
        zt = by_key[("zt", "603986")]
        assert zt["consecutive_boards"] == 2
        assert zt["is_st"] is False
        assert zt["is_new"] is False
        assert zt["continue_day_text"] == "2连板"
        assert zt["latest_price"] == pytest.approx(118.23)
        assert "600001" not in {r["stock_code"] for r in rows}

        # 其他日期、历史结论未被触碰
        assert [r["stock_code"] for r in _table_rows(pg_test, D_CLEAN)] == ["600001"]
        assert [r["stock_code"] for r in _table_rows(pg_test, D_OUT)] == ["600009"]
        assert _conclusion(pg_test, D_BAD) == conclusion_before

        # 台账：新 repair 行（权限 append-only，旧 ths 行仍在）
        ledger = sorted(_ledger(pg_test, D_BAD), key=lambda r: r["finished_at"])
        assert len(ledger) == 2
        new = ledger[-1]
        assert new["status"] == "ok"
        assert new["source"] == "fuyao"
        assert new["rows"] == 6
        assert "repair" in new["detail"]
        assert "mismatches=1" in new["detail"]
        assert "zt_pool_20261215.json.gz" in new["detail"]

        # 备份文件存在且记录原旧行
        backup_file = backup_dir / f"zt_pool_{D_BAD}.json.gz"
        assert backup_file.exists()

        # 输出逐日明细与只披露不改写的日线不符行
        (day_entry,) = out["days"]
        assert day_entry["trade_date"] == D_BAD
        assert day_entry["status"] == "ok"
        assert day_entry["before_rows"] == 3
        assert day_entry["written_rows"] == 6
        assert day_entry["rows"] == 6
        assert day_entry["backup"]["path"] == str(backup_file)
        assert day_entry["backup"]["rows"] == 3
        assert day_entry["daily_raw_missing"] == 1
        # 603986 的官方值已落库（未被日线事实覆盖），只列披露
        assert zt["latest_price"] == pytest.approx(118.23)
        assert zt["change_percent"] == pytest.approx(10.0008)
        assert len(day_entry["mismatches"]) == 1
        mismatch = day_entry["mismatches"][0]
        assert mismatch["pool_type"] == "zt"
        assert mismatch["stock_code"] == "603986"
        assert set(mismatch["diffs"]) == {"latest_price", "change_percent"}
        assert mismatch["diffs"]["latest_price"]["daily_raw"] == pytest.approx(999.0)
        assert mismatch["diffs"]["latest_price"]["zt_pool"] == pytest.approx(118.23)


class TestZtPoolRepairRestore:
    def test_restore_round_trip_and_reopens_scope(
        self, pg_test, monkeypatch, capsys, tmp_path
    ):
        original = [_old_row("600001"), _old_row("600002")]
        _seed_rows(pg_test, D_BAD, original)
        _seed_ledger(pg_test, D_BAD, source="ths", rows=2)
        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        backup_dir = tmp_path / "backup"

        rc = scheduler.main([
            "zt-pool-repair", "--start", D_BAD, "--end", D_BAD,
            "--backup-dir", str(backup_dir),
        ])
        repair_out = json.loads(capsys.readouterr().out)
        assert rc == 0, repair_out
        assert len(_table_rows(pg_test, D_BAD)) == 6
        assert len(fake.calls) == 3

        # 先 dry-run restore：只校验不写库
        rc = scheduler.main([
            "zt-pool-repair", "--start", D_BAD, "--end", D_BAD,
            "--backup-dir", str(backup_dir), "--restore", "--dry-run",
        ])
        dry_out = json.loads(capsys.readouterr().out)
        assert rc == 0, dry_out
        assert dry_out["mode"] == "restore"
        assert dry_out["dry_run"] is True
        assert dry_out["restored_days"] == 1
        assert len(_table_rows(pg_test, D_BAD)) == 6
        assert len(fake.calls) == 3  # 还原零上游请求

        # 真正还原：恢复原始旧行与字段，写 repair_restore 台账
        rc = scheduler.main([
            "zt-pool-repair", "--start", D_BAD, "--end", D_BAD,
            "--backup-dir", str(backup_dir), "--restore",
        ])
        restore_out = json.loads(capsys.readouterr().out)
        assert rc == 0, restore_out
        assert restore_out["mode"] == "restore"
        assert restore_out["restored_days"] == 1
        assert len(fake.calls) == 3
        rows = _table_rows(pg_test, D_BAD)
        assert sorted((r["pool_type"], r["stock_code"]) for r in rows) == [
            ("zt", "600001"), ("zt", "600002"),
        ]
        assert all(r["stock_name"].startswith("旧行") for r in rows)
        assert all(r["consecutive_boards"] == 5 for r in rows)
        assert all(r["continue_day_text"] is None for r in rows)
        assert all(r["is_st"] is None for r in rows)
        ledger = sorted(_ledger(pg_test, D_BAD), key=lambda r: r["finished_at"])
        assert "repair_restore" in ledger[-1]["detail"]
        assert ledger[-1]["source"] is None

        # 还原后该日重新回到待修复范围
        rc = scheduler.main([
            "zt-pool-repair", "--start", D_BAD, "--end", D_BAD,
            "--backup-dir", str(backup_dir), "--dry-run",
        ])
        scope_out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert scope_out["affected_days"] == 1
        assert scope_out["skipped_repaired_days"] == 0
        assert len(fake.calls) == 3

    def test_restore_without_backup_returns_error(
        self, pg_test, monkeypatch, capsys, tmp_path
    ):
        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        backup_dir = tmp_path / "missing"
        backup_dir.mkdir()
        rc = scheduler.main([
            "zt-pool-repair", "--start", D_BAD, "--end", D_BAD,
            "--backup-dir", str(backup_dir), "--restore",
        ])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert out["error_kind"] == "backup_not_found"
        assert fake.calls == []


class TestZtPoolRepairResumeAndFailures:
    def test_partial_pool_failure_writes_nothing_and_resume_retries_only_failed_day(
        self, pg_test, monkeypatch, capsys, tmp_path
    ):
        from urllib.error import URLError

        _seed_rows(pg_test, D_BAD, [_old_row("600001")])
        _seed_rows(pg_test, D_MIX, [_old_row("600002")])
        _seed_ledger(pg_test, D_BAD, source="ths", rows=1)
        _seed_ledger(pg_test, D_MIX, source="ths", rows=1)

        # 第一次：D_BAD 成功；D_MIX 的 zb 池连接级失败 → 该日整日不写
        failing = ScriptedFuyaoAdapter(plan={
            D_MIX: {"pool_exc": {"zb": URLError("zb no route")}},
        })
        _install_fake(monkeypatch, failing)
        backup_dir = tmp_path / "backup"
        rc = scheduler.main([
            "zt-pool-repair", "--start", D_BAD, "--end", D_MIX,
            "--backup-dir", str(backup_dir),
        ])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert out["repaired_days"] == 1
        assert out["failed_days"] == 1
        assert failing.calls == [
            (D_BAD, "zt"), (D_BAD, "dt"), (D_BAD, "zb"),
            (D_MIX, "zt"), (D_MIX, "dt"), (D_MIX, "zb"),
        ]
        by_day = {d["trade_date"]: d for d in out["days"]}
        assert by_day[D_BAD]["status"] == "ok"
        assert by_day[D_MIX]["status"] == "error"
        assert by_day[D_MIX]["error_kind"] == "upstream_unreachable"
        assert by_day[D_MIX]["backup"] is None
        # D_MIX 未被部分写入（整日事务）
        rows = _table_rows(pg_test, D_MIX)
        assert [(r["pool_type"], r["stock_code"]) for r in rows] == [("zt", "600002")]
        # D_BAD 已写入官方 6 行且有备份
        assert len(_table_rows(pg_test, D_BAD)) == 6
        assert (backup_dir / f"zt_pool_{D_BAD}.json.gz").exists()
        assert not (backup_dir / f"zt_pool_{D_MIX}.json.gz").exists()
        # 失败日台账带 repair 标记的 error 行，不构成修复完成
        ledger = _ledger(pg_test, D_MIX)
        assert ledger[0]["status"] == "error"
        assert ledger[0]["detail"].startswith("repair")

        # 第二次：只有 D_MIX 会被重取（D_BAD 已有 repair 完成标记跳过）
        resumed = ScriptedFuyaoAdapter()
        _install_fake(monkeypatch, resumed)
        rc = scheduler.main([
            "zt-pool-repair", "--start", D_BAD, "--end", D_MIX,
            "--backup-dir", str(backup_dir),
        ])
        resumed_out = json.loads(capsys.readouterr().out)
        assert rc == 0, resumed_out
        assert resumed_out["status"] == "ok"
        assert resumed_out["repaired_days"] == 1
        assert resumed_out["skipped_repaired_days"] == 1
        assert resumed.called_days == [D_MIX]
        assert len(_table_rows(pg_test, D_MIX)) == 6
        # 重跑后日已全部修复，再跑零上游请求
        third = ScriptedFuyaoAdapter()
        _install_fake(monkeypatch, third)
        rc = scheduler.main([
            "zt-pool-repair", "--start", D_BAD, "--end", D_MIX,
            "--backup-dir", str(backup_dir),
        ])
        final_out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert final_out["affected_days"] == 0
        assert final_out["skipped_repaired_days"] == 2
        assert third.calls == []

    def test_fatal_config_error_aborts_immediately_without_continuing(
        self, pg_test, monkeypatch, capsys, tmp_path
    ):
        from qstock_core.runtime.fuyao import FuyaoConfigError

        _seed_rows(pg_test, D_BAD, [_old_row("600001")])
        _seed_rows(pg_test, D_MIX, [_old_row("600002")])
        _seed_ledger(pg_test, D_BAD, source="ths", rows=1)
        _seed_ledger(pg_test, D_MIX, source="ths", rows=1)
        fake = ScriptedFuyaoAdapter(plan={
            D_BAD: {"exc": FuyaoConfigError("fuyao 配置错误：未设置 key")},
        })
        _install_fake(monkeypatch, fake)
        rc = scheduler.main([
            "zt-pool-repair", "--start", D_BAD, "--end", D_MIX,
            "--backup-dir", str(tmp_path / "backup"),
        ])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert out["failed_days"] == 1
        assert out["aborted"]["reason"] == "fatal_error"
        assert fake.called_days == [D_BAD]
        assert len(_table_rows(pg_test, D_BAD)) == 1
        assert len(_table_rows(pg_test, D_MIX)) == 1

    def test_invalid_range_and_dates_return_error_without_requests(
        self, pg_test, monkeypatch, capsys, tmp_path
    ):
        fake = _install_fake(monkeypatch, ScriptedFuyaoAdapter())
        rc = scheduler.main([
            "zt-pool-repair", "--start", D_MIX, "--end", D_BAD,
            "--backup-dir", str(tmp_path / "backup"),
        ])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert "晚于" in out["error"]
        assert fake.calls == []

        rc = scheduler.main([
            "zt-pool-repair", "--start", "bad-date", "--end", D_BAD,
            "--backup-dir", str(tmp_path / "backup"), "--dry-run",
        ])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert fake.calls == []

    def test_ledger_skip_only_rows_keep_old_date_in_scope(
        self, pg_test, monkeypatch, capsys, tmp_path
    ):
        _seed_rows(pg_test, D_BAD, [_old_row("600001")])
        _seed_ledger(pg_test, D_BAD, source="ths", rows=1)
        _seed_ledger(
            pg_test, D_BAD, source=None, status="ok", rows=1,
            detail="skip: 每日一次纪律（当日三池均已有行，跳过上游请求）",
        )
        rc = scheduler.main([
            "zt-pool-repair", "--start", D_BAD, "--end", D_BAD,
            "--backup-dir", str(tmp_path / "backup"), "--dry-run",
        ])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["affected_days"] == 1
        assert out["days"][0]["reason"] == "non_fuyao_source"
        assert out["days"][0]["ledger_sources"] == ["ths"]

    def test_three_consecutive_connection_failure_days_break_round(
        self, pg_test, monkeypatch, capsys, tmp_path
    ):
        from urllib.error import URLError

        days = ["20261215", "20261216", "20261217", "20261218"]
        for day in days:
            _seed_rows(pg_test, day, [_old_row("600001")])
            _seed_ledger(pg_test, day, source="ths", rows=1)
        fake = ScriptedFuyaoAdapter(plan={
            day: {"exc": URLError("no route")} for day in days
        })
        _install_fake(monkeypatch, fake)
        rc = scheduler.main([
            "zt-pool-repair", "--start", days[0], "--end", days[-1],
            "--backup-dir", str(tmp_path / "backup"),
        ])
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["status"] == "error"
        assert out["failed_days"] == 3
        assert out["aborted"]["reason"] == "consecutive_connection_failures"
        assert out["aborted"]["last_trade_date"] == days[2]
        assert out["aborted"]["remaining_days"] == 1
        assert fake.called_days == days[:3]
        # 第 4 日未被触碰，仍是旧行
        assert len(_table_rows(pg_test, days[3])) == 1
