"""D0（#462）外部数据获取侧 Parquet staging 采集、PG 只读导出与输入快照封板测试。

非 PG 用例不请求 PG fixture（使用 fake transport / fake BaostockApi 接缝）；
PG 用例只请求 `pg_test`（指向 `QSTOCK_TEST_PG_DSN` 专属测试库，由夹具清表）。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg2
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from qstock_cli.factor_staging import (
    ADJUST_FACTOR_5_FIELDS,
    RAW_14_FIELDS,
    canonical_business_json,
    compute_input_data_version,
    dedup_financial_rows,
    map_baostock_stock_basic,
    validate_throttle_interval,
)
from qstock_cli.factor_staging.baostock_staging import run_baostock_raw_staging
from qstock_cli.factor_staging.bisect import bisect_windows
from qstock_cli.factor_staging.common import ContentValidationRefusalError, sha256_file
from qstock_cli.factor_staging.freeze import (
    freeze_input_snapshot,
    verify_input_snapshot,
)
from qstock_cli.factor_staging.pg_export import connect_readonly, export_pg_snapshot
from qstock_cli.factor_staging.tushare import run_tushare_staging
from qstock_cli.factor_staging_cli import main

TOKEN = "secret-tok-abc123"


# --------------------------------------------------------------------------- pure helpers


def test_throttle_floor_validation(tmp_path: Path) -> None:
    assert validate_throttle_interval(0.5) == 0.5
    assert validate_throttle_interval(0.4) == 0.4
    for bad in (0.399, 0.35, 0.0, -1.0):
        with pytest.raises(ValueError, match="0.4"):
            validate_throttle_interval(bad)
    with pytest.raises(ValueError, match="20050101"):
        run_tushare_staging(
            out_dir=tmp_path / "pre2005", apis=["income"], start_date="20040101", end_date="20200101",
            token=TOKEN, transport=lambda *a: [], sleep=lambda _s: None,
        )
    with pytest.raises(ValueError, match="4"):
        run_tushare_staging(
            out_dir=tmp_path / "wide", apis=["income"], start_date="20050101", end_date="20200101", window_years=6,
            token=TOKEN, transport=lambda *a: [], sleep=lambda _s: None,
        )


def test_financial_canonical_dedup_and_conflicts() -> None:
    rows = [
        {"ts_code": "600000.SH", "end_date": "20201231", "report_type": "1", "f_ann_date": "20210401", "revenue": 50, "report_date_ms": 1},
        # 同键、同业务字段（忽略 report_date_ms）→ 去重不算冲突
        {"ts_code": "600000.SH", "end_date": "2020-12-31", "report_type": "1", "f_ann_date": "2021-04-01", "revenue": 50, "report_date_ms": 99},
        # 同键、业务字段不同 → 冲突计数 1；canonical JSON 中 "120" < "50" → 120 胜出
        {"ts_code": "sh.600000", "end_date": "20201231", "report_type": "1", "f_ann_date": "20210401", "revenue": 120},
        {"ts_code": "600000.SH", "end_date": "20201231", "report_type": "2", "f_ann_date": "20210401", "revenue": 999},
        {"ts_code": "000001.SZ", "end_date": "20201231", "report_type": "1", "f_ann_date": "20210320", "revenue": 7},
    ]
    out, stats = dedup_financial_rows(rows, report_type_priority=["1"])
    assert len(out) == 2
    assert stats["non_priority_report_type_rows"] == 1
    assert stats["duplicate_key_conflicts"] == 1
    assert stats["identical_duplicates"] == 1
    r0 = next(r for r in out if r["stock_code"] == "600000")
    assert r0["revenue"] == 120
    assert canonical_business_json(rows[0]) == canonical_business_json(rows[1])


def test_bisect_windows_gap_free_le_4y() -> None:
    wins = bisect_windows("20050101", "20211231", window_years=4)
    assert wins[0][0] == "20050101" and wins[-1][1] == "20211231"
    for (s, e), (ns, _) in zip(wins, wins[1:]):
        de = datetime.strptime(e, "%Y%m%d").date()
        dns = datetime.strptime(ns, "%Y%m%d").date()
        assert dns - de == timedelta(days=1)
    for s, e in wins:
        ds = datetime.strptime(s, "%Y%m%d").date()
        de = datetime.strptime(e, "%Y%m%d").date()
        assert 0 <= (de - ds).days <= 1461


def test_map_baostock_stock_basic_keeps_delisted_status0() -> None:
    rows = [
        {"code": "sh.600000", "code_name": "浦发银行", "ipoDate": "1999-11-10", "outDate": "", "type": "1", "status": "1"},
        {"code": "sh.600001", "code_name": "退市样本", "ipoDate": "1998-01-01", "outDate": "2020-03-02", "type": "1", "status": "0"},
        {"code": "sz.399001", "code_name": "深证成指", "ipoDate": "1991-04-03", "outDate": "", "type": "2", "status": "1"},
        {"code": "sh.000001", "code_name": "上证指数", "ipoDate": "1991-07-15", "outDate": "", "type": "2", "status": "1"},
    ]
    mapped = map_baostock_stock_basic(rows)
    assert {r["stock_code"] for r in mapped} == {"600000", "600001"}
    by_code = {r["stock_code"]: r for r in mapped}
    assert by_code["600001"]["status"] == "0"
    assert by_code["600001"]["delist_date"] == "2020-03-02"
    assert by_code["600000"]["list_date"] == "1999-11-10"


# --------------------------------------------------------------------------- Tushare staging


class FakeTushareTransport:
    def __init__(self, corpus: dict[str, list[dict[str, Any]]], *, page_cap: int = 100, extra_tail: list[dict[str, Any]] | None = None) -> None:
        self.corpus = corpus
        self.page_cap = page_cap
        self.extra_tail = extra_tail or []
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, api: str, params: dict[str, Any], token: str | None, fields: str | None) -> list[dict[str, Any]]:
        assert token == TOKEN
        self.calls.append((api, dict(params)))
        rows = self.corpus.get(params.get("ts_code", "*"), self.corpus.get("*", []))
        sd, ed = params.get("start_date"), params.get("end_date")
        if sd and ed:
            rows = [r for r in rows if str(r.get("f_ann_date") or r.get("ann_date") or sd).replace("-", "") and sd <= str(r.get("f_ann_date") or r.get("ann_date")).replace("-", "") <= ed]
            # 模拟 Tushare start_date/end_date 按 ann_date 过滤带回 f_ann_date 越界重述行
            rows = rows + [r for r in self.extra_tail if sd <= str(r.get("f_ann_date", "")).replace("-", "") <= ed]
        return [dict(r) for r in rows[: self.page_cap]]


def _make_fin_corpus() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    # 20050101–20051231 内 220 条不同 f_ann_date → 必然触发多轮二分
    base = datetime(2005, 1, 1)
    for i in range(220):
        fa = (base + timedelta(days=i)).strftime("%Y%m%d")
        rows.append({
            "ts_code": "600000.SH", "end_date": "20041231", "report_type": "1",
            "f_ann_date": fa, "ann_date": fa, "revenue": 100 + (i % 5),
        })
    # 非优先 report_type='2' 与越界 f_ann_date 噪声
    rows.append({"ts_code": "600000.SH", "end_date": "20041231", "report_type": "2", "f_ann_date": "20050110", "revenue": 5})
    return rows


def test_tushare_financial_bisect_resume_and_tamper(tmp_path: Path) -> None:
    corpus = _make_fin_corpus()
    transport = FakeTushareTransport({"600000.SH": corpus})
    out = tmp_path / "ts"
    kwargs = dict(
        out_dir=out, apis=["income"], start_date="20050101", end_date="20051231",
        window_years=4, ts_codes=["600000.SH"], token=TOKEN, transport=transport,
        min_interval_s=0.5, sleep=lambda _s: None,
    )
    summary1 = run_tushare_staging(**kwargs)  # type: ignore[arg-type]
    assert summary1["ok"] is True
    assert len(transport.calls) > 1
    manifest1 = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    leaves = manifest1["announcement_leaf_segments"]
    # 非重叠、无缝覆盖 [20050101, 20051231]
    assert leaves[0]["window_start"] == "20050101" and leaves[-1]["window_end"] == "20051231"
    for a, b in zip(leaves, leaves[1:]):
        da = datetime.strptime(a["window_end"], "%Y%m%d").date()
        db = datetime.strptime(b["window_start"], "%Y%m%d").date()
        assert db - da == timedelta(days=1)
    for seg in leaves:
        assert seg["in_window_rows"] < 100, seg
        assert seg["kept_rows"] <= seg["in_window_rows"]

    # 第二次运行：0 上游请求
    transport.calls.clear()
    summary2 = run_tushare_staging(**kwargs)  # type: ignore[arg-type]
    assert summary2["ok"] is True
    assert transport.calls == []

    # 篡改一个叶子分片 1 字节 → 仅重抓受损段，未受损叶子不重抓
    target_rel = manifest1["files"][0]["path"]
    target = out / target_rel
    raw = target.read_bytes()
    target.write_bytes(raw[:-1] + bytes([raw[-1] ^ 0xFF]))
    transport.calls.clear()
    summary3 = run_tushare_staging(**kwargs)  # type: ignore[arg-type]
    assert summary3["ok"] is True
    assert 0 < len(transport.calls) < len(leaves)
    assert sha256_file(target) == manifest1["files"][0]["sha256"]


def test_tushare_single_day_ge_100_blocks_auto_resume_and_redacts_token(tmp_path: Path) -> None:
    rows = [
        {"ts_code": "600000.SH", "end_date": "20041231", "report_type": "1", "f_ann_date": "20050110", "revenue": i}
        for i in range(120)
    ]
    calls: list[Any] = []

    def transport(api: str, params: dict[str, Any], token: str | None, fields: str | None) -> list[dict[str, Any]]:
        assert token == TOKEN
        calls.append((api, dict(params)))
        return [dict(r) for r in rows]

    kwargs = dict(
        out_dir=tmp_path / "ts", apis=["income"], start_date="20050101", end_date="20050112",
        window_years=4, ts_codes=["600000.SH"], token=TOKEN, transport=transport,
        sleep=lambda _s: None,
    )
    with pytest.raises(Exception) as exc_info:
        run_tushare_staging(**kwargs)  # type: ignore[arg-type]
    assert TOKEN not in str(exc_info.value)
    assert calls  # 确实发起了请求
    receipt_blob = (tmp_path / "ts" / "receipts.json").read_text(encoding="utf-8")
    assert "content_validation_failed" in receipt_blob
    assert TOKEN not in receipt_blob

    # 即使上游恢复为正常数据，内容校验失败收据也不得自动重抓
    calls.clear()
    with pytest.raises(ContentValidationRefusalError) as exc2:
        run_tushare_staging(**kwargs)  # type: ignore[arg-type]
    assert TOKEN not in str(exc2.value)
    assert calls == []


def test_tushare_permission_stop_breaker_and_token_masking(tmp_path: Path) -> None:
    perm_calls: list[Any] = []

    def perm_transport(api: str, params: dict[str, Any], token: str | None, fields: str | None) -> list[dict[str, Any]]:
        perm_calls.append(1)
        raise RuntimeError("抱歉，您没有访问该接口的权限，请联系管理员")

    with pytest.raises(Exception) as exc_info:
        run_tushare_staging(
            out_dir=tmp_path / "perm", apis=["balancesheet"], start_date="20200101", end_date="20200131",
            ts_codes=["600000.SH"], token=TOKEN, transport=perm_transport, sleep=lambda _s: None,
        )
    assert len(perm_calls) <= 2  # 权限错误绝不无限重试
    assert TOKEN not in str(exc_info.value)

    net_calls: list[Any] = []

    def net_transport(api: str, params: dict[str, Any], token: str | None, fields: str | None) -> list[dict[str, Any]]:
        net_calls.append(1)
        raise TimeoutError(f"network timeout {token}")

    with pytest.raises(Exception) as exc2:
        run_tushare_staging(
            out_dir=tmp_path / "net", apis=["balancesheet"], start_date="20200101", end_date="20200131",
            ts_codes=["600000.SH"], token=TOKEN, transport=net_transport, sleep=lambda _s: None,
        )
    assert TOKEN not in str(exc2.value)
    assert len(net_calls) <= 10  # 连续失败熔断 + 有限重试


# --------------------------------------------------------------------------- Baostock staging


class FakeBaostockApi:
    def __init__(self, budget: Any, *, bad_daily_code: str | None = None) -> None:
        self.budget = budget
        self.bad_daily_code = bad_daily_code
        self.calls: list[tuple[str, str]] = []
        self.factor_starts: list[str] = []

    def fetch_stock_list(self) -> Any:
        self.calls.append(("stock_basic", "*"))
        return SimpleNamespace(
            fields=["code", "code_name", "ipoDate", "outDate", "type", "status"],
            rows=[
                ["sh.600000", "浦发银行", "1999-11-10", "", "1", "1"],
                ["sh.600001", "退市样本", "1998-01-01", "2020-03-02", "1", "0"],
            ],
            pages=1,
        )

    def fetch_history(self, code: str, start: str, end: str, *, fields: str, frequency: str, adjustflag: str) -> Any:
        assert frequency == "d" and adjustflag == "3"
        assert fields == ",".join(RAW_14_FIELDS)
        self.calls.append(("raw_daily", code))
        if self.bad_daily_code == code:
            row = ["19900101", code, "1", "1", "1", "1", "1", "100", "1", "3", "0.1", "1", "0.1", "0"]
            return SimpleNamespace(fields=list(RAW_14_FIELDS), rows=[row], pages=1)
        dates = [start.replace("-", "")[:8] + "01"] if len(start.replace("-", "")) != 8 else [start.replace("-", "")]
        rows = [[d, code, "10", "11", "9", "10.5", "10", "1000", "10.5", "3", "1.0", "1", "0.5", "0"] for d in dates]
        return SimpleNamespace(fields=list(RAW_14_FIELDS), rows=rows, pages=1)

    def fetch_qfq_factor_history(self, code: str, start: str, end: str) -> Any:
        self.calls.append(("adjust_factor", code))
        self.factor_starts.append(start)
        # 故意打乱上游字段顺序以验证按字段名对齐输出 5 列
        shuffled = list(reversed(ADJUST_FACTOR_5_FIELDS))
        by_name = {
            "code": code, "dividOperateDate": "2015-06-01",
            "foreAdjustFactor": "1.25", "backAdjustFactor": "2.5", "adjustFacto": "2.5",
        }
        return SimpleNamespace(fields=shuffled, rows=[[by_name[f] for f in shuffled]], pages=1)

    def close(self) -> None:
        pass


def test_baostock_staging_lease_resume_and_content_guard(tmp_path: Path) -> None:
    from qstock_core.runtime.baostock_lease import BaostockBudget

    lock_dir = tmp_path / "locks"
    budget = BaostockBudget(lock_dir / "baostock-budget.json")
    api = FakeBaostockApi(budget)
    out = tmp_path / "bs"

    kwargs = dict(
        out_dir=out, tasks=["stock_basic", "raw_daily", "adjust_factor"],
        codes=["sh.600000", "sh.600001"], start_date="20200101", end_date="20200131",
        approve_lease=True, lock_dir=lock_dir, manage_lease=True,
        api_factory=lambda: api, ignore_quiet_window=True,
    )
    s1 = run_baostock_raw_staging(**kwargs)
    assert s1["ok"] is True
    # 租约用后即释放（不遗留锁）
    assert not (lock_dir / "baostock.lock").exists()
    # raw_daily 2 票 + adjust_factor 2 票 + stock_basic 1 次
    assert len(api.calls) == 5

    sb_files = [p for p in (out / "stock_basic").glob("*.parquet")]
    sb_table = pq.read_table(str(sb_files[0])).to_pylist()
    assert {r["stock_code"] for r in sb_table} == {"600000", "600001"}  # status='0' 保留

    adj_files = list((out / "adjust_factor").glob("*.parquet"))
    assert pq.read_schema(str(adj_files[0])).names == list(ADJUST_FACTOR_5_FIELDS)
    raw_files = list((out / "raw_daily").glob("*.parquet"))
    assert pq.read_schema(str(raw_files[0])).names == list(RAW_14_FIELDS)

    # 第二次运行：0 上游请求（receipt + sha256 核验）
    api.calls.clear()
    s2 = run_baostock_raw_staging(**kwargs)
    assert s2["ok"] is True
    assert api.calls == []

    # 未经显式批准 --approve-lease 不 acquire 不抓上游
    api.calls.clear()
    with pytest.raises(Exception):
        run_baostock_raw_staging(**{**kwargs, "approve_lease": False, "out_dir": tmp_path / "bs_noapprove"})
    assert api.calls == []


def test_baostock_content_validation_failure_blocks_resume(tmp_path: Path) -> None:
    from qstock_core.runtime.baostock_lease import BaostockBudget

    lock_dir = tmp_path / "locks_bad"
    api = FakeBaostockApi(BaostockBudget(lock_dir / "baostock-budget.json"), bad_daily_code="sh.600001")
    kwargs = dict(
        out_dir=tmp_path / "bs_bad", tasks=["raw_daily"],
        codes=["sh.600001", "sh.600000"], start_date="20200101", end_date="20200131",
        approve_lease=True, lock_dir=lock_dir, manage_lease=True,
        api_factory=lambda: api, ignore_quiet_window=True,
    )
    with pytest.raises(Exception):
        run_baostock_raw_staging(**kwargs)
    assert ("raw_daily", "sh.600001") in api.calls

    api.calls.clear()
    with pytest.raises(ContentValidationRefusalError):
        run_baostock_raw_staging(**kwargs)
    # 不自动重抓失败代码，也不越过它继续抓取未核查批次
    assert api.calls == []


# --------------------------------------------------------------------------- PG read-only export


def test_export_pg_snapshot_readonly_and_counts(pg_test: str, tmp_path: Path) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO index_daily (index_code, trade_date, open, high, low, close, volume, amount, source) VALUES "
                "('000905','20200102',1,1,1,10.0,100,1.5,'test'),"
                "('000905','20200103',1,1,1,10.5,100,1.5,'test'),"
                "('000905','20200106',1,1,1,10.6,100,1.5,'test'),"
                "('000300','20200102',1,1,1,20.0,100,1.5,'test'),"
                "('000001','20200102',1,1,1,30.0,100,1.5,'test')"
            )
            cur.execute(
                "INSERT INTO sw_industry_class (source_system, stock_code, board_code, effective_date) VALUES "
                "('sw','600000','801780','2014-01-01'), ('em','600000','BK0001','2014-01-01')"
            )
            cur.execute("INSERT INTO sw_industry_meta (industry_code, name, level) VALUES ('801780', '银行', 1)")
        conn.commit()
    finally:
        conn.close()

    out = tmp_path / "pg_snap"
    res = export_pg_snapshot(
        dsn=pg_test, out_dir=out, index_codes=["000905", "000300"],
        calendar_index_code="000905", statement_timeout_ms=60000,
    )
    assert res["ok"] is True
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    by_kind = {f["kind"]: f for f in manifest["files"]}
    assert by_kind["index_daily"]["rows"] == 4  # 不含未声明的 000001
    assert by_kind["trade_calendar"]["rows"] == 3
    assert by_kind["sw_industry_class"]["rows"] == 1  # 不含 source_system='em'
    assert by_kind["sw_industry_meta"]["rows"] == 1
    assert manifest["read_only_verified"] is True

    # 在导出器同一连接工厂上验证 INSERT 与 DDL 均被数据库拒绝，且源表行数不变
    rc = connect_readonly(pg_test, statement_timeout_ms=60000)
    try:
        with rc.cursor() as cur:
            cur.execute("SELECT count(*) FROM index_daily")
            before = cur.fetchone()[0]
        for bad_sql in (
            "INSERT INTO sw_industry_meta (industry_code, name, level) VALUES ('801999', 'x', 1)",
            "CREATE TABLE public._d0_should_fail (id int)",
        ):
            with pytest.raises(psycopg2.Error):
                with rc.cursor() as cur:
                    cur.execute(bad_sql)
            rc.rollback()
        with rc.cursor() as cur:
            cur.execute("SELECT count(*) FROM index_daily")
            assert cur.fetchone()[0] == before == 5
    finally:
        rc.close()

    # 未显式批准外部源 DSN 时拒绝连接
    with pytest.raises(ValueError, match="approve_raw_source"):
        export_pg_snapshot(
            dsn=pg_test, out_dir=tmp_path / "pg_raw_no", raw_source_dsn=pg_test, approve_raw_source=False,
        )


# --------------------------------------------------------------------------- freeze + verify


def _write_panel(path: Path, dates: list[str]) -> None:
    rows = []
    for d in dates:
        for code in ("600000", "000001"):
            rows.append({
                "trade_date": d, "stock_code": code,
                "raw_open": 10.0, "raw_high": 11.0, "raw_low": 9.5, "raw_close": 10.5,
                "preclose_raw": 10.2, "volume": 1000, "amount_wan": 1050.0,
                "m_common": 1.0, "tradestatus": 1, "is_st": 0,
            })
    pq.write_table(pa.Table.from_pylist(rows), path)


def _panel_kwargs(out_dir: Path, panel_src: Path, cal_src: Path, sb_src: Path) -> dict[str, Any]:
    return dict(
        out_dir=out_dir,
        shards=[
            (panel_src, "daily_panel", "panel/daily.parquet"),
            (cal_src, "trade_calendar", "calendar/trade_calendar.parquet"),
            (sb_src, "stock_basic", "reference/stock_basic.parquet"),
        ],
        date_start="2021-12-29", date_end="2021-12-31",
        price_common_anchor_date="2021-12-31",
        partial_test_mode=False,
        universe_includes_delisted=False,
    )


def test_freeze_verify_and_t3_loader_parity(tmp_path: Path) -> None:
    from qstock_factor.domain.contracts import (
        compute_input_data_version as factor_compute_idv,
    )
    from qstock_factor.store.input_snapshot import load_input_snapshot

    panel_src = tmp_path / "src_panel.parquet"
    cal_src = tmp_path / "src_cal.parquet"
    sb_src = tmp_path / "src_sb.parquet"
    _write_panel(panel_src, ["2021-12-29", "2021-12-30", "2021-12-31"])
    pq.write_table(pa.Table.from_pylist([{"trade_date": d} for d in ["2021-12-29", "2021-12-30", "2021-12-31"]]), cal_src)
    pq.write_table(pa.Table.from_pylist(map_baostock_stock_basic([
        {"code": "sh.600000", "code_name": "浦发银行", "ipoDate": "1999-11-10", "outDate": "", "type": "1", "status": "1"},
        {"code": "sh.600001", "code_name": "退市样本", "ipoDate": "1998-01-01", "outDate": "2020-03-02", "type": "1", "status": "0"},
    ])), sb_src)

    d1, d2 = tmp_path / "snap1", tmp_path / "snap2"
    r1 = freeze_input_snapshot(**_panel_kwargs(d1, panel_src, cal_src, sb_src))  # type: ignore[arg-type]
    r2 = freeze_input_snapshot(**_panel_kwargs(d2, panel_src, cal_src, sb_src))  # type: ignore[arg-type]
    assert r1["input_data_version"] == r2["input_data_version"]

    m1 = json.loads((d1 / "manifest.json").read_text(encoding="utf-8"))
    assert m1["schema_version"] == "factor_input_snapshot_manifest/v1"
    assert compute_input_data_version(m1) == factor_compute_idv(m1) == m1["input_data_version"]
    # 同卷硬链接生效
    assert os.stat(d1 / "calendar/trade_calendar.parquet").st_ino == os.stat(cal_src).st_ino

    # --verify 纯只读通过 + T3 正式加载器直接接受（partial_test_mode=False）
    v = verify_input_snapshot(d1)
    assert v["ok"] is True and v["input_data_version"] == r1["input_data_version"]
    loaded = load_input_snapshot(d1)
    assert loaded.input_data_version == r1["input_data_version"]
    assert loaded.trade_dates == ("2021-12-29", "2021-12-30", "2021-12-31")

    # 篡改 1 字节 → --verify 失败（CLI exit 1，stdout 单 JSON）
    target = d1 / "reference/stock_basic.parquet"
    raw = target.read_bytes()
    target.write_bytes(raw[:-1] + bytes([raw[-1] ^ 0xFF]))
    with pytest.raises(Exception):
        verify_input_snapshot(d1)
    rc = main(["freeze-input-snapshot", "--verify", "--out-dir", str(d1)])
    assert rc == 1


def test_freeze_detects_calendar_coverage_gaps_and_delisted_ref(tmp_path: Path) -> None:
    panel_src = tmp_path / "p.parquet"
    cal_src = tmp_path / "c.parquet"
    sb_src = tmp_path / "sb.parquet"
    _write_panel(panel_src, ["2021-12-29", "2021-12-31"])
    pq.write_table(pa.Table.from_pylist([{"trade_date": d} for d in ["2021-12-29", "2021-12-30", "2021-12-31"]]), cal_src)
    pq.write_table(pa.Table.from_pylist(map_baostock_stock_basic([
        {"code": "sh.600001", "code_name": "退市样本", "ipoDate": "1998-01-01", "outDate": "2020-03-02", "type": "1", "status": "0"},
    ])), sb_src)
    delisted_json = tmp_path / "delisted.json"
    delisted_json.write_text(json.dumps(["600001"]), encoding="utf-8")

    kw = _panel_kwargs(tmp_path / "snap", panel_src, cal_src, sb_src)
    kw.update(universe_includes_delisted=True, delisted_staging_file=delisted_json, delisted_as_of_date="2021-12-31")
    r = freeze_input_snapshot(**kw)  # type: ignore[arg-type]
    m = json.loads((Path(r["out_dir"]) / "manifest.json").read_text(encoding="utf-8"))
    assert m["universe_includes_delisted"] is True
    assert m["delisted_staging_ref"] is not None and not m["delisted_staging_ref"]["uri"].startswith("/")
    assert any(g["start"] == "2021-12-30" and g["end"] == "2021-12-30" for g in m["coverage_gaps"])
    assert verify_input_snapshot(r["out_dir"])["ok"] is True


def test_cli_stdout_single_json_and_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["fetch-tushare-staging", "--out-dir", str(tmp_path / "x"), "--apis", "income", "--min-interval-s", "0.1"])
    assert rc != 0
    out = capsys.readouterr().out
    obj = json.loads(out)  # stdout 只打印一个 JSON
    assert obj["ok"] is False
    assert TOKEN not in out


def test_baostock_lock_conflict_no_retry_no_release_and_explicit_adjust_start(tmp_path: Path) -> None:
    from qstock_cli.factor_staging.common import to_ymd
    from qstock_core.runtime.baostock_errors import BaostockLocked
    from qstock_core.runtime.baostock_lease import (
        BaostockLease,
        LeaseContext,
        use_lease_context,
    )

    lock_dir = tmp_path / "locks"
    lock_dir.mkdir()
    ctx = LeaseContext.create("cli", "holder")
    with use_lease_context(ctx):
        holder = BaostockLease(root=str(lock_dir), identity=ctx.identity)
        holder.acquire(owner="holder", command="holder")
        try:
            fake_calls: list[Any] = []

            def factory() -> Any:
                fake_calls.append(1)
                raise AssertionError("锁冲突时绝不应触发上游抓取")

            with pytest.raises(BaostockLocked):
                run_baostock_raw_staging(
                    out_dir=tmp_path / "out_conflict", tasks=["raw_daily"], codes=["sh.600000"],
                    start_date="20200101", end_date="20200131", approve_lease=True,
                    lock_dir=str(lock_dir), ignore_quiet_window=True, api_factory=factory,
                )
            assert fake_calls == []
            assert (lock_dir / "baostock.lock").exists()  # 非持有者 release 不删除他人锁
        finally:
            holder.release(force=False)
    assert not (lock_dir / "baostock.lock").exists()

    # 释放后新命令可正常 acquire，并显式把 adjust_start_date 传给 query_adjust_factor（非上游默认 2015）
    from qstock_core.runtime.baostock_lease import BaostockBudget

    fakes: list[FakeBaostockApi] = []

    def factory2() -> FakeBaostockApi:
        f = FakeBaostockApi(BaostockBudget(lock_dir / "baostock-budget.json"))
        fakes.append(f)
        return f

    r = run_baostock_raw_staging(
        out_dir=tmp_path / "out_ok", tasks=["adjust_factor"], codes=["sh.600000"],
        start_date="20200101", end_date="20200131", adjust_start_date="20090105",
        approve_lease=True, lock_dir=str(lock_dir), ignore_quiet_window=True, api_factory=factory2,
    )
    assert r["ok"] is True and fakes[0].factor_starts
    assert all(to_ymd(s) == "20090105" for s in fakes[0].factor_starts)


def test_baostock_cli_lock_conflict_returns_kind_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from qstock_core.runtime.baostock_lease import (
        BaostockLease,
        LeaseContext,
        use_lease_context,
    )

    lock_dir = tmp_path / "locks"
    lock_dir.mkdir()
    ctx = LeaseContext.create("cli", "holder")
    with use_lease_context(ctx):
        holder = BaostockLease(root=str(lock_dir), identity=ctx.identity)
        holder.acquire(owner="holder", command="holder")
        try:
            rc = main([
                "fetch-baostock-raw-staging", "--out-dir", str(tmp_path / "cli_bs"),
                "--tasks", "stock_basic", "--approve-lease", "--lock-dir", str(lock_dir),
                "--ignore-quiet-window",
            ])
        finally:
            holder.release(force=False)
    assert rc == 1
    obj = json.loads(capsys.readouterr().out)
    assert obj["ok"] is False and obj["error"]["code"] == "baostock_locked"


def test_export_pg_snapshot_cli_approved_retired_raw(pg_test: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO index_daily (index_code, trade_date, open, high, low, close, volume, amount, source) VALUES "
                "('000905','20200102',1,1,1,10.0,100,1.5,'test')"
            )
            cur.execute(
                "INSERT INTO public.stock_daily_raw "
                "(stock_code, trade_date, open, high, low, close, preclose, volume, amount, tradestatus, source) VALUES "
                "('600000','20200102',10,11,9,10.5,10,1000,10.5,1,'d0_test'),"
                "('600001','20200103',5,6,4,5.5,5,500,5.5,1,'d0_test')"
            )
        conn.commit()
    finally:
        conn.close()
    try:
        # 未批准 --approve-raw-source：拒绝且不产生 raw 分片
        out_no = tmp_path / "pg_cli_no"
        rc_no = main([
            "export-pg-snapshot", "--dsn", pg_test, "--out-dir", str(out_no),
            "--index-codes", "000905", "--raw-source-dsn", pg_test,
        ])
        obj_no = json.loads(capsys.readouterr().out)
        assert rc_no == 2 and obj_no["ok"] is False
        assert not (out_no / "raw").exists()

        out_ok = tmp_path / "pg_cli_ok"
        rc_ok = main([
            "export-pg-snapshot", "--dsn", pg_test, "--out-dir", str(out_ok),
            "--index-codes", "000905", "--raw-source-dsn", pg_test, "--approve-raw-source",
        ])
        obj_ok = json.loads(capsys.readouterr().out)
        assert rc_ok == 0 and obj_ok["ok"] is True
        t = pq.read_table(str(out_ok / "raw/stock_daily_raw.parquet"))
        assert t.num_rows == 2
        assert t.column("trade_date").to_pylist() == ["2020-01-02", "2020-01-03"]
    finally:
        conn = psycopg2.connect(pg_test)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("DELETE FROM public.stock_daily_raw WHERE source = 'd0_test'")
        conn.commit()
        conn.close()


def test_freeze_from_staging_dirs_verifies_manifest_hashes(tmp_path: Path) -> None:
    from qstock_cli.factor_staging.common import (
        SnapshotIntegrityError,
        write_parquet_rows,
    )

    sdirs: list[Path] = []
    for i, kind in enumerate(("trade_calendar", "index_daily"), start=1):
        sd = tmp_path / f"stg_{i}"
        rel = f"{kind}/{kind}.parquet"
        rows = [{"trade_date": "2020-01-02", "close": 10.0}]
        write_parquet_rows(sd / rel, rows)
        (sd / "manifest.json").write_text(json.dumps({
            "files": [{"path": rel, "kind": kind, "rows": 1, "sha256": sha256_file(sd / rel)}],
        }), encoding="utf-8")
        sdirs.append(sd)

    out1 = tmp_path / "frozen_1"
    r1 = freeze_input_snapshot(
        out_dir=out1, staging_dirs=sdirs, date_start="2020-01-02", date_end="2020-01-02",
        universe_codes=["600000"],
    )
    assert verify_input_snapshot(out1)["ok"] is True
    m1 = json.loads((out1 / "manifest.json").read_text(encoding="utf-8"))
    assert len(m1["source_manifest_sha256s"]) == 2
    assert m1["row_counts"] == {"index_daily": 1, "trade_calendar": 1}

    # 篡改 staging 分片 1 字节 → 封板前源 manifest 核验即拒绝，且不留下半成品目标目录
    target_shard = sdirs[0] / "trade_calendar/trade_calendar.parquet"
    target_shard.write_bytes(target_shard.read_bytes() + b"\x00")
    out2 = tmp_path / "frozen_2"
    with pytest.raises(SnapshotIntegrityError):
        freeze_input_snapshot(
            out_dir=out2, staging_dirs=sdirs, date_start="2020-01-02", date_end="2020-01-02",
            universe_codes=["600000"],
        )
    assert not out2.exists() and not r1.get("error")
