"""close 收盘门禁与已收盘历史单日补采（ADR 0031，issue #379）。

接缝：CLI `scheduler.main(["close", ...])` / `cmd_close`、核心
`fetch_board_snapshot(..., close_eod=True)`；fake 适配器注入 + 真实隔离 PG。
"""

import json

import psycopg2
import pytest

from qstock_cli import scheduler, tools_board
from qstock_cli.repository import (
    BOARD_SECTION_TABLES,
    upsert_board_history,
    upsert_board_rows,
)
from qstock_cli.tools_board import fetch_board_snapshot
from qstock_core.domain.errors import FetchError
from tests.support.fakes import (
    INDEX_ROWS,
    SW_BOARD_LIST,
    SW_BOARD_ROWS,
    FakeBoardAdapter,
)

# 2026-10-15 周四、10-16 周五为交易日；10-17/10-18 周末休市；10-19 周一交易日
DAY1 = "20261015"
DAY2 = "20261016"
SAT = "20261017"
SUN = "20261018"
MON = "20261019"


def _set_clock(monkeypatch, today: str, last_closed: str) -> None:
    monkeypatch.setattr(tools_board, "today_str", lambda: today)
    monkeypatch.setattr(tools_board, "last_closed_trading_day", lambda: last_closed)


def _count(dsn: str, table: str) -> int:
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT count(*) FROM {table}")
            return cur.fetchone()[0]
    finally:
        conn.close()


def _ledger(dsn: str, section: str | None = None) -> list[dict]:
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            sql = (
                "SELECT trade_date, section, status, source, rows, error_kind, detail"
                " FROM collection_log"
            )
            args = ()
            if section is not None:
                sql += " WHERE section = %s"
                args = (section,)
            sql += " ORDER BY id"
            cur.execute(sql, args)
            cols = ("trade_date", "section", "status", "source", "rows", "error_kind", "detail")
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def _rows(dsn: str, table: str) -> list[dict]:
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT * FROM {table}")
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


# ---------------------------------------------------------------- A. 统一收盘门禁


@pytest.mark.parametrize("explicit_date", [None, DAY2])
def test_close_gate_intraday_today_rejected_zero_upstream_and_zero_business_write(
    pg_test, monkeypatch, explicit_date
):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    fake = FakeBoardAdapter("fake")
    result = fetch_board_snapshot(
        trade_date=explicit_date,
        sections="boards,indices,zt_pool",
        adapters=[fake],
        close_eod=True,
    )
    assert result["status"] == "error"
    assert result["trade_date"] == DAY2  # 缺省日期仍是当天，不自动改成最近收盘日
    assert result["detail"] == "close_target_not_closed"
    assert result["error_kind"] != "upstream_unreachable"
    assert set(result["failed_sections"]) == {"boards", "indices", "zt_pool"}
    for name in ("boards", "indices", "zt_pool"):
        sec = result["sections"][name]
        assert sec["status"] == "error"
        assert sec["detail"] == "close_target_not_closed"
    assert fake.calls == []
    assert fake.spot_calls == []
    for table in ("market_boards", "market_indices", "zt_pool"):
        assert _count(pg_test, table) == 0

    logs = _ledger(pg_test)
    assert {r["section"] for r in logs} == {"boards", "indices", "zt_pool"}
    for row in logs:
        assert row["trade_date"] == DAY2
        assert row["status"] == "error"
        assert row["error_kind"] not in (None, "upstream_unreachable")
        assert "close_target_not_closed" in row["detail"]


@pytest.mark.parametrize(
    ("today", "last_closed", "target", "expected_date"),
    [
        (DAY2, DAY1, DAY2, DAY2),  # 开盘前/盘中：当天交易日目标晚于最近已收盘日
        (DAY2, DAY1, None, DAY2),  # 缺省目标日仍是当天而非最近收盘日
        (MON, DAY2, SAT, SAT),     # 过去非交易日目标
        (SUN, DAY2, None, SUN),    # 当天非交易日目标（缺省）
    ],
)
def test_close_gate_non_closed_or_non_trading_targets_rejected(
    pg_test, monkeypatch, today, last_closed, target, expected_date
):
    _set_clock(monkeypatch, today=today, last_closed=last_closed)
    fake = FakeBoardAdapter("fake")
    result = fetch_board_snapshot(
        trade_date=target,
        sections="boards,indices",
        adapters=[fake],
        close_eod=True,
    )
    assert result["trade_date"] == expected_date
    assert result["status"] == "error"
    assert result["detail"] == "close_target_not_closed"
    assert set(result["failed_sections"]) == {"boards", "indices"}
    assert fake.calls == []
    assert _count(pg_test, "market_boards") == 0
    assert _count(pg_test, "market_indices") == 0


def test_close_gate_non_close_default_unchanged(pg_test, monkeypatch):
    """不传 close_eod 的现役契约完全不变：当日盘中 boards 可抓、历史仍拒。"""
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    today_result = fetch_board_snapshot(
        trade_date=DAY2, sections="boards", adapters=[FakeBoardAdapter("fake")]
    )
    assert today_result["sections"]["boards"]["status"] == "ok"
    assert _count(pg_test, "market_boards") > 0

    hist = fetch_board_snapshot(
        trade_date=DAY1, sections="boards,indices", adapters=[FakeBoardAdapter("fake")]
    )
    assert hist["status"] == "error"
    for name in ("boards", "indices"):
        assert hist["sections"][name]["detail"] == "realtime_section_no_backfill"


def test_cmd_close_gate_exit_1_intraday_and_exit_0_after_close(
    pg_test, monkeypatch, capsys
):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    fake = FakeBoardAdapter("fake")
    rc = scheduler.main(
        ["close", "--sections", "boards,indices"], adapters=[fake]
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert out["status"] == "error"
    assert out["detail"] == "close_target_not_closed"
    assert set(out["failed_sections"]) == {"boards", "indices"}
    assert fake.calls == []
    assert _count(pg_test, "market_boards") == 0
    assert _count(pg_test, "market_indices") == 0

    # 15:00 后（含 15:00 整点，last_closed_trading_day 返回当天）当日目标放行
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY2)
    rc2 = scheduler.main(["close", "--sections", "boards"], adapters=[fake])
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 == 0
    assert out2["status"] == "ok"
    assert out2["sections"]["boards"]["status"] == "ok"
    assert _count(pg_test, "market_boards") > 0

# ---------------------------------------------------------------- B. close 历史 indices 逐源日期证明


def _idx_rows(trade_date: str, missing: tuple = ()) -> list[dict]:
    return [
        {**r, "trade_date": trade_date}
        for r in INDEX_ROWS
        if r["index_code"] not in missing
    ]


def test_close_hist_indices_valid_rows_ok(pg_test, monkeypatch):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    primary = FakeBoardAdapter("tencent", rows={"indices": _idx_rows(DAY1)})
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="indices", adapters=[primary], close_eod=True
    )
    sec = result["sections"]["indices"]
    assert sec["status"] == "ok"
    assert sec["source"] == "tencent"
    rows = _rows(pg_test, "market_indices")
    assert len(rows) == len(INDEX_ROWS)
    assert all(r["trade_date"] == DAY1 for r in rows)
    logs = _ledger(pg_test, "indices")
    assert len(logs) == 1 and logs[0]["status"] == "ok"


def test_close_hist_indices_primary_mismatch_falls_back_without_same_source_retry(
    pg_test, monkeypatch
):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    # 非空列表中仅一行日期不符即整源作废，且不因日期不符做同源重试
    stale = _idx_rows(DAY1)
    stale[3]["trade_date"] = DAY2
    primary = FakeBoardAdapter("tencent", rows={"indices": stale})
    secondary = FakeBoardAdapter("sina", rows={"indices": _idx_rows(DAY1)})
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="indices", adapters=[primary, secondary], close_eod=True
    )
    sec = result["sections"]["indices"]
    assert sec["status"] == "ok"
    assert sec["source"] == "sina"
    assert primary.calls.count("indices") == 1  # 日期不符不重试（默认重试为 2 次）
    assert secondary.calls.count("indices") == 1
    tencent_attempts = [
        a for a in sec.get("attempted_sources", []) if a["source"] == "tencent"
    ]
    assert tencent_attempts and tencent_attempts[0]["failure_kind"] == "other"
    assert tencent_attempts[0]["reason"] == "date_mismatch"
    assert tencent_attempts[0]["attempts"] == 1
    assert all(
        a["failure_kind"] in {"unsupported", "connection", "other"}
        for a in sec.get("attempted_sources", [])
    )
    assert _count(pg_test, "market_indices") == len(INDEX_ROWS)


@pytest.mark.parametrize("bad_kind", ["none_date", "missing_key", "non_dict", "not_list"])
def test_close_hist_indices_unverifiable_source_falls_back(pg_test, monkeypatch, bad_kind):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    if bad_kind == "none_date":
        bad = _idx_rows(DAY1)
        bad[0]["trade_date"] = None
    elif bad_kind == "missing_key":
        bad = _idx_rows(DAY1)
        del bad[0]["trade_date"]
    elif bad_kind == "non_dict":
        bad = _idx_rows(DAY1) + ["not-a-dict"]
    else:
        bad = {"rows": _idx_rows(DAY1)}
    primary = FakeBoardAdapter("tencent", rows={"indices": bad})
    secondary = FakeBoardAdapter("sina", rows={"indices": _idx_rows(DAY1)})
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="indices", adapters=[primary, secondary], close_eod=True
    )
    assert result["sections"]["indices"]["status"] == "ok"
    assert result["sections"]["indices"]["source"] == "sina"
    assert primary.calls.count("indices") == 1
    assert _count(pg_test, "market_indices") == len(INDEX_ROWS)


def test_close_hist_indices_all_sources_unproven_zero_write_preserves_existing(
    pg_test, monkeypatch, capsys
):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    # 预置旧行：本段失败不得删改既有行
    conn = psycopg2.connect(pg_test)
    for table, date_col, key_cols, fcols in BOARD_SECTION_TABLES["indices"]:
        upsert_board_rows(
            conn, table, date_col, key_cols, fcols, DAY1,
            [{**INDEX_ROWS[0], "index_code": "999999", "latest_price": 1234.5, "trade_date": DAY1}],
        )
    conn.close()

    p = _idx_rows(DAY1)
    p[0]["trade_date"] = "20261014"
    primary = FakeBoardAdapter("tencent", rows={"indices": p})
    none_rows = _idx_rows(DAY1)
    none_rows[1]["trade_date"] = None
    secondary = FakeBoardAdapter("sina", rows={"indices": none_rows})

    rc = scheduler.main(
        ["close", "--date", DAY1, "--sections", "indices"],
        adapters=[primary, secondary],
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert out["failed_sections"] == ["indices"]
    sec = out["sections"]["indices"]
    assert sec["status"] == "error"
    assert sec["error_kind"] == "date_mismatch"
    assert sec["detail"] == "date_mismatch"
    assert sec.get("error")
    assert primary.calls.count("indices") == 1
    assert secondary.calls.count("indices") == 1

    rows = _rows(pg_test, "market_indices")
    assert len(rows) == 1 and rows[0]["index_code"] == "999999"
    assert rows[0]["latest_price"] == pytest.approx(1234.5)
    logs = _ledger(pg_test, "indices")
    assert len(logs) == 1
    assert logs[0]["status"] == "error"
    assert logs[0]["error_kind"] == "date_mismatch"


def test_close_hist_indices_connection_failure_not_masked_as_date_mismatch(
    pg_test, monkeypatch
):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    primary = FakeBoardAdapter(
        "tencent",
        fail_sections=("indices",),
        exc=FetchError("connection reset", kind="connection"),
    )
    secondary = FakeBoardAdapter("sina", rows={"indices": _idx_rows(DAY2)})
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="indices", adapters=[primary, secondary], close_eod=True
    )
    sec = result["sections"]["indices"]
    assert sec["status"] == "error"
    assert sec["error_kind"] == "upstream_unreachable"
    assert _ledger(pg_test, "indices")[0]["error_kind"] == "upstream_unreachable"
    assert _count(pg_test, "market_indices") == 0


def test_close_hist_indices_patch_valid_rows_and_in_source_scope(pg_test, monkeypatch):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    spot688 = {**[r for r in INDEX_ROWS if r["index_code"] == "000688"][0], "trade_date": DAY1}
    primary = FakeBoardAdapter(
        "tencent",
        rows={"indices": _idx_rows(DAY1, missing=("000688",))},
        spot_rows=[spot688],
    )
    secondary = FakeBoardAdapter("sina", rows={"indices": _idx_rows(DAY1)})
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="indices", adapters=[primary, secondary], close_eod=True
    )
    sec = result["sections"]["indices"]
    assert sec["status"] == "ok" and sec["source"] == "tencent"
    assert primary.spot_calls == ["000688"]
    assert secondary.calls == []  # 源内补漏，不向后续源补抓
    assert _count(pg_test, "market_indices") == len(INDEX_ROWS)


@pytest.mark.parametrize("patch_date", [DAY2, None])
def test_close_hist_indices_patch_bad_date_rejects_whole_source(
    pg_test, monkeypatch, patch_date
):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    spot688 = {
        **next(r for r in INDEX_ROWS if r["index_code"] == "000688"),
        "trade_date": patch_date,
    }
    primary_rows = [
        {**r, "latest_price": 1111.0}
        for r in _idx_rows(DAY1, missing=("000688",))
    ]
    primary = FakeBoardAdapter(
        "tencent", rows={"indices": primary_rows}, spot_rows=[spot688]
    )
    secondary_rows = [
        {**r, "latest_price": 5555.0} for r in _idx_rows(DAY1)
    ]
    secondary = FakeBoardAdapter("sina", rows={"indices": secondary_rows})
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="indices", adapters=[primary, secondary], close_eod=True
    )
    sec = result["sections"]["indices"]
    assert sec["status"] == "ok" and sec["source"] == "sina"
    rows = _rows(pg_test, "market_indices")
    assert len(rows) == len(INDEX_ROWS)
    assert all(r["latest_price"] == pytest.approx(5555.0) for r in rows)
    assert all(r["trade_date"] == DAY1 for r in rows)
    assert primary.calls.count("indices") == 1  # 补漏行污染不触发同源 indices 重试


def test_close_hist_indices_patch_network_failure_nonfatal(pg_test, monkeypatch):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    primary = FakeBoardAdapter(
        "tencent",
        rows={"indices": _idx_rows(DAY1, missing=("000688",))},
        spot_exc=FetchError("spot timeout", kind="connection"),
    )
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="indices", adapters=[primary], close_eod=True
    )
    sec = result["sections"]["indices"]
    assert sec["status"] == "ok"
    assert "000688" in sec["patch"]["failed"]
    assert _count(pg_test, "market_indices") == len(INDEX_ROWS) - 1


def test_close_hist_indices_empty_list_normal_empty_no_fallback(pg_test, monkeypatch):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    primary = FakeBoardAdapter("tencent", rows={"indices": []})
    secondary = FakeBoardAdapter("sina", rows={"indices": _idx_rows(DAY1)})
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="indices", adapters=[primary, secondary], close_eod=True
    )
    sec = result["sections"]["indices"]
    assert sec["status"] == "ok"
    assert sec["empty_kind"] == "no_data_for_date"
    assert sec["rows"] == 0
    assert secondary.calls == []  # 正常空不触发 fallback
    assert _count(pg_test, "market_indices") == 0
    logs = _ledger(pg_test, "indices")
    assert len(logs) == 1
    assert logs[0]["status"] == "empty"
    assert logs[0]["error_kind"] == "no_data_for_date"


def test_close_hist_indices_fuyao_fallback_disabled_on_history(
    pg_test, monkeypatch
):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)

    def _forbid_degrade(*args, **kwargs):
        raise AssertionError("历史目标不得调用 fuyao 降级")

    monkeypatch.setattr(tools_board, "degrade_market_indices", _forbid_degrade)
    primary = FakeBoardAdapter("tencent", rows={"indices": _idx_rows(DAY2)})
    secondary = FakeBoardAdapter("sina", rows={"indices": _idx_rows(DAY2)})
    result = fetch_board_snapshot(
        trade_date=DAY1,
        sections="indices",
        adapters=[primary, secondary],
        fallback="fuyao",
        close_eod=True,
    )
    sec = result["sections"]["indices"]
    assert sec["status"] == "error"
    assert "fuyao" in (sec.get("note") or "")
    assert _count(pg_test, "market_indices") == 0
    logs = _ledger(pg_test, "indices")
    assert len(logs) == 1 and "fuyao" in logs[0]["detail"]

# ---------------------------------------------------------------- C. close 历史 boards 申万 trend


def _trend_row(board: dict, d: str, close: float = 1000.0) -> dict:
    return {
        "trade_date": d,
        "board_type": "industry_l1" if board["level"] == 1 else "industry_l2",
        "board_code": board["board_code"],
        "board_name": board["board_name"],
        "latest_price": close,
        "change_percent": 0.5,
        "change_amount": 5.0,
        "volume": 1000,
        "amount": 2000.0,
        "amplitude": 1.2,
        "high": close + 5,
        "low": close - 5,
        "open": close - 1,
        "pre_close": close - 5,
    }


class _ScriptedSwAdapter:
    name = "swsresearch"

    def __init__(self, board_list=None, history_by_code=None, default="ok", list_exc=None):
        self._board_list = [
            dict(b) for b in (board_list if board_list is not None else SW_BOARD_LIST)
        ]
        self._history_by_code = history_by_code or {}
        self._default = default
        self._list_exc = list_exc
        self.list_calls = 0
        self.history_boards = []
        self.current_calls = []

    def fetch_boards(self, trade_date):
        self.current_calls.append(trade_date)
        return [dict(r) for r in SW_BOARD_ROWS]

    def fetch_sw_board_list(self):
        self.list_calls += 1
        if self._list_exc is not None:
            raise self._list_exc
        return [dict(b) for b in self._board_list]

    def fetch_sw_board_history(self, board, start, end):
        self.history_boards.append(board["board_code"])
        spec = self._history_by_code.get(board["board_code"], self._default)
        if isinstance(spec, BaseException):
            raise spec
        if callable(spec):
            return spec(board, start, end)
        if spec == "ok":
            return [_trend_row(board, end)]
        return list(spec) if isinstance(spec, list) else spec


def test_close_hist_boards_trend_ok_source_fields_and_no_current(pg_test, monkeypatch):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    sw = _ScriptedSwAdapter()
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="boards", adapters=[sw], close_eod=True
    )
    sec = result["sections"]["boards"]
    assert sec["status"] == "ok"
    assert sec["source"] == "swsresearch"
    assert sec["fetch_method"] == "trend"
    assert sec["planned_absent_fields"]
    assert sec["rows"] == len(SW_BOARD_LIST)
    assert sw.current_calls == []  # 历史不请求 current
    assert set(sw.history_boards) == {b["board_code"] for b in SW_BOARD_LIST}

    rows = _rows(pg_test, "market_boards")
    assert len(rows) == len(SW_BOARD_LIST)
    assert all(r["trade_date"] == DAY1 and r["source"] == "swsresearch" for r in rows)
    assert {r["board_type"] for r in rows} == {"industry_l1", "industry_l2"}
    logs = _ledger(pg_test, "boards")
    assert len(logs) == 1
    assert logs[0]["status"] == "ok"
    assert logs[0]["source"] == "swsresearch"
    assert "trend" in logs[0]["detail"]
    assert _ledger(pg_test, "market_boards") == []


def test_close_hist_boards_rerun_idempotent_no_ledger_skip(pg_test, monkeypatch, capsys):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    sw1 = _ScriptedSwAdapter()
    rc1 = scheduler.main(["close", "--date", DAY1, "--sections", "boards"], adapters=[sw1])
    out1 = json.loads(capsys.readouterr().out)
    assert rc1 == 0 and out1["status"] == "ok"

    # 即使库内已有行与 ok 台账，也不跳过上游日期验证
    sw2 = _ScriptedSwAdapter(
        history_by_code={
            b["board_code"]: lambda b, s, e: [_trend_row(b, e, close=2000.0)]
            for b in SW_BOARD_LIST
        }
    )
    rc2 = scheduler.main(["close", "--date", DAY1, "--sections", "boards"], adapters=[sw2])
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 == 0 and out2["status"] == "ok"
    assert len(sw2.history_boards) == len(SW_BOARD_LIST)  # 重跑重新请求上游

    rows = _rows(pg_test, "market_boards")
    assert len(rows) == len(SW_BOARD_LIST)  # 业务键幂等不新增行
    assert all(r["source"] == "swsresearch" for r in rows)
    assert all(r["latest_price"] == pytest.approx(2000.0) for r in rows)


def test_close_hist_boards_all_empty_normal_empty(pg_test, monkeypatch):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    sw = _ScriptedSwAdapter(default=[])
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="boards", adapters=[sw], close_eod=True
    )
    sec = result["sections"]["boards"]
    assert sec["status"] == "ok"
    assert sec["empty_kind"] == "no_data_for_date"
    assert sec["source"] == "swsresearch"
    assert _count(pg_test, "market_boards") == 0
    logs = _ledger(pg_test, "boards")
    assert len(logs) == 1
    assert logs[0]["status"] == "empty"
    assert logs[0]["error_kind"] == "no_data_for_date"
    assert logs[0]["source"] == "swsresearch"


@pytest.mark.parametrize(
    "pollution",
    ["wrong_date", "none_date", "code_mismatch", "type_mismatch", "non_dict", "not_list"],
)
def test_close_hist_boards_pollution_zero_write_stops_early_and_preserves_old(
    pg_test, monkeypatch, pollution
):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    conn = psycopg2.connect(pg_test)
    old_board = {"board_code": "OLD01", "board_name": "预置旧板", "level": 1}
    upsert_board_history(conn, [_trend_row(old_board, "20261014", close=77.0)], "swsresearch")
    conn.close()

    codes = [b["board_code"] for b in SW_BOARD_LIST]
    target_b = SW_BOARD_LIST[1]
    if pollution == "wrong_date":
        bad_rows = [_trend_row(target_b, DAY2)]
    elif pollution == "none_date":
        bad_rows = [_trend_row(target_b, DAY1)]
        bad_rows[0]["trade_date"] = None
    elif pollution == "code_mismatch":
        bad_rows = [_trend_row(target_b, DAY1)]
        bad_rows[0]["board_code"] = "999999"
    elif pollution == "type_mismatch":
        bad_rows = [_trend_row(target_b, DAY1)]
        bad_rows[0]["board_type"] = "industry_l2" if target_b["level"] == 1 else "industry_l1"
    elif pollution == "non_dict":
        bad_rows = ["not-a-dict"]
    else:
        bad_rows = {"unexpected": "dict"}

    sw = _ScriptedSwAdapter(history_by_code={codes[1]: bad_rows})
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="boards", adapters=[sw], close_eod=True
    )
    sec = result["sections"]["boards"]
    assert sec["status"] == "error"
    assert sec["error_kind"] == "date_mismatch"
    assert "boards" in result["failed_sections"]
    assert sec.get("written_rows", 0) == 0
    assert codes[1] in str(sec)
    # 第 2 板污染即中止，后续板块不再请求；第 1 板已验证行也绝不落库
    assert sw.history_boards == codes[:2]

    rows = _rows(pg_test, "market_boards")
    assert len(rows) == 1 and rows[0]["board_code"] == "OLD01"
    assert rows[0]["latest_price"] == pytest.approx(77.0)
    logs = _ledger(pg_test, "boards")
    assert len(logs) == 1
    assert logs[0]["status"] == "error"
    assert logs[0]["error_kind"] == "date_mismatch"
    assert logs[0]["rows"] == 0


def test_close_hist_boards_partial_failure_keeps_rows_but_error_exit_1(
    pg_test, monkeypatch, capsys
):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    codes = [b["board_code"] for b in SW_BOARD_LIST]
    sw = _ScriptedSwAdapter(
        history_by_code={
            codes[1]: FetchError("sw 500 error", kind="other"),
        }
    )
    rc = scheduler.main(["close", "--date", DAY1, "--sections", "boards"], adapters=[sw])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1  # 库里有已验证行也不就绪、exit 1
    assert out["status"] == "error"
    assert out["failed_sections"] == ["boards"]
    sec = out["sections"]["boards"]
    assert sec["status"] == "error"
    assert sec["error_kind"] is not None
    assert sec["written_rows"] == 3
    failed_codes = [b["board_code"] for b in sec["failed_boards"]]
    assert failed_codes == [codes[1]]
    assert codes[3] in sw.history_boards  # 逐板失败不中止整轮

    rows = _rows(pg_test, "market_boards")
    assert len(rows) == 3
    assert {r["board_code"] for r in rows} == set(codes) - {codes[1]}
    assert all(r["source"] == "swsresearch" for r in rows)
    logs = _ledger(pg_test, "boards")
    summary = [l for l in logs if l["rows"] == 3]
    assert len(summary) == 1
    assert summary[0]["status"] == "error"
    assert summary[0]["source"] == "swsresearch"
    assert summary[0]["error_kind"] is not None


def test_close_hist_boards_partial_connection_failure_kind(pg_test, monkeypatch):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    codes = [b["board_code"] for b in SW_BOARD_LIST]
    sw = _ScriptedSwAdapter(
        history_by_code={codes[0]: FetchError("conn refused", kind="connection")}
    )
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="boards", adapters=[sw], close_eod=True
    )
    sec = result["sections"]["boards"]
    assert sec["status"] == "error"
    assert sec["error_kind"] == "upstream_unreachable"
    assert _count(pg_test, "market_boards") == 3


def test_close_hist_boards_circuit_breaker_and_counter_reset(pg_test, monkeypatch):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    boards12 = [
        {"board_code": f"8010{i:02d}", "board_name": f"板块{i}", "level": 1}
        for i in range(12)
    ]
    fail_map = {b["board_code"]: FetchError("boom", kind="other") for b in boards12[:10]}
    sw = _ScriptedSwAdapter(board_list=boards12, history_by_code=fail_map)
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="boards", adapters=[sw], close_eod=True
    )
    sec = result["sections"]["boards"]
    assert sec["status"] == "error"
    assert sec["aborted"] is True
    assert sec["abort_reason"]
    assert set(sw.history_boards) == {b["board_code"] for b in boards12[:10]}  # 后 2 板未抓
    assert _count(pg_test, "market_boards") == 0

    # 连续计数遇 ok 重置：9 败 → 1 成 → 9 败 → 1 成，共 20 板不触发 10 连败熔断
    boards20 = [
        {"board_code": f"8020{i:02d}", "board_name": f"板块{i}", "level": 1}
        for i in range(20)
    ]
    fail20 = {}
    for i in list(range(9)) + list(range(10, 19)):
        fail20[boards20[i]["board_code"]] = FetchError("boom", kind="other")
    sw2 = _ScriptedSwAdapter(board_list=boards20, history_by_code=fail20)
    result2 = fetch_board_snapshot(
        trade_date=DAY1, sections="boards", adapters=[sw2], close_eod=True
    )
    sec2 = result2["sections"]["boards"]
    assert sec2.get("aborted") is not True
    assert set(sw2.history_boards) == {b["board_code"] for b in boards20}
    assert sec2["status"] == "error"
    assert sec2["written_rows"] == 2
    assert _count(pg_test, "market_boards") == 2


def test_close_hist_boards_list_failure_zero_write_boards_ledger(pg_test, monkeypatch):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    sw = _ScriptedSwAdapter(list_exc=FetchError("list boom", kind="other"))
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="boards", adapters=[sw], close_eod=True
    )
    sec = result["sections"]["boards"]
    assert sec["status"] == "error"
    assert "boards" in result["failed_sections"]
    assert _count(pg_test, "market_boards") == 0
    logs = _ledger(pg_test, "boards")
    assert len(logs) == 1 and logs[0]["status"] == "error"


def test_close_hist_boards_adapters_none_instantiates_swsresearch(pg_test, monkeypatch):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    from qstock_cli.adapters import sw_adapter as sw_mod

    created = []

    def _factory(*args, **kwargs):
        inst = _ScriptedSwAdapter()
        created.append(inst)
        return inst

    monkeypatch.setattr(sw_mod, "SwSResearchAdapter", _factory)
    result = fetch_board_snapshot(trade_date=DAY1, sections="boards", close_eod=True)
    sec = result["sections"]["boards"]
    assert sec["status"] == "ok"
    assert len(created) == 1 and created[0].list_calls == 1


def test_close_today_boards_still_current_path(pg_test, monkeypatch):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY2)
    sw = _ScriptedSwAdapter()
    result = fetch_board_snapshot(
        trade_date=DAY2, sections="boards", adapters=[sw], close_eod=True
    )
    sec = result["sections"]["boards"]
    assert sec["status"] == "ok"
    assert sw.current_calls == [DAY2]
    assert sw.list_calls == 0 and sw.history_boards == []
    rows = _rows(pg_test, "market_boards")
    assert rows and all(r["source"] is None for r in rows)


# ---------------------------------------------------------------- D. close 当日 indices 逐源日期证明与 fuyao 降级

_FAILURE_KIND_VOCAB = {"unsupported", "connection", "other"}


def test_close_today_indices_none_date_falls_back(pg_test, monkeypatch):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY2)
    bad = _idx_rows(DAY2)
    bad[0]["trade_date"] = None
    primary = FakeBoardAdapter("tencent", rows={"indices": bad})
    secondary = FakeBoardAdapter("sina", rows={"indices": _idx_rows(DAY2)})
    result = fetch_board_snapshot(
        trade_date=DAY2, sections="indices", adapters=[primary, secondary], close_eod=True
    )
    sec = result["sections"]["indices"]
    assert sec["status"] == "ok" and sec["source"] == "sina"
    assert primary.calls.count("indices") == 1
    assert _count(pg_test, "market_indices") == len(INDEX_ROWS)
    assert all(r["trade_date"] == DAY2 for r in _rows(pg_test, "market_indices"))
    assert all(a["failure_kind"] in _FAILURE_KIND_VOCAB for a in sec["attempted_sources"])


def test_non_close_today_indices_none_date_keeps_old_behavior(pg_test, monkeypatch):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY2)
    bad = _idx_rows(DAY2)
    bad[0]["trade_date"] = None
    primary = FakeBoardAdapter("tencent", rows={"indices": bad})
    secondary = FakeBoardAdapter("sina", rows={"indices": _idx_rows(DAY2)})
    result = fetch_board_snapshot(
        trade_date=DAY2, sections="indices", adapters=[primary, secondary], close_eod=False
    )
    sec = result["sections"]["indices"]
    assert sec["status"] == "ok" and sec["source"] == "tencent"
    assert secondary.calls == []


def test_close_today_indices_primary_mismatch_no_retry_falls_back(pg_test, monkeypatch):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY2)
    stale = _idx_rows(DAY1)
    primary = FakeBoardAdapter("tencent", rows={"indices": stale})
    secondary = FakeBoardAdapter("sina", rows={"indices": _idx_rows(DAY2)})
    result = fetch_board_snapshot(
        trade_date=DAY2, sections="indices", adapters=[primary, secondary], close_eod=True
    )
    sec = result["sections"]["indices"]
    assert sec["status"] == "ok" and sec["source"] == "sina"
    assert primary.calls.count("indices") == 1
    assert _count(pg_test, "market_indices") == len(INDEX_ROWS)
    assert all(a["failure_kind"] in _FAILURE_KIND_VOCAB for a in sec["attempted_sources"])


def test_close_today_indices_all_date_unproven_zero_write_ledger(pg_test, monkeypatch, capsys):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY2)
    conn = psycopg2.connect(pg_test)
    for table, date_col, key_cols, fcols in BOARD_SECTION_TABLES["indices"]:
        upsert_board_rows(
            conn, table, date_col, key_cols, fcols, DAY2,
            [{**INDEX_ROWS[0], "index_code": "999999", "latest_price": 4321.0, "trade_date": DAY2}],
        )
    conn.close()

    p_rows = _idx_rows(DAY2)
    p_rows[2]["trade_date"] = DAY1
    s_rows = _idx_rows(DAY2)
    s_rows[1]["trade_date"] = None
    primary = FakeBoardAdapter("tencent", rows={"indices": p_rows})
    secondary = FakeBoardAdapter("sina", rows={"indices": s_rows})

    rc = scheduler.main(
        ["close", "--date", DAY2, "--sections", "indices"],
        adapters=[primary, secondary],
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 1
    sec = out["sections"]["indices"]
    assert sec["status"] == "error"
    assert sec["error_kind"] == "date_mismatch"
    assert sec["detail"] == "date_mismatch"
    assert primary.calls.count("indices") == 1
    assert secondary.calls.count("indices") == 1
    assert all(a["failure_kind"] in _FAILURE_KIND_VOCAB for a in sec["attempted_sources"])

    rows = _rows(pg_test, "market_indices")
    assert len(rows) == 1 and rows[0]["index_code"] == "999999"
    assert rows[0]["latest_price"] == pytest.approx(4321.0)
    logs = _ledger(pg_test, "indices")
    assert logs[-1]["status"] == "error" and logs[-1]["error_kind"] == "date_mismatch"


def test_close_today_indices_mixed_connection_and_date_mismatch_upstream_unreachable(
    pg_test, monkeypatch
):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY2)
    primary = FakeBoardAdapter(
        "tencent", fail_sections=("indices",),
        exc=FetchError("conn reset", kind="connection"),
    )
    secondary = FakeBoardAdapter("sina", rows={"indices": _idx_rows(DAY1)})
    result = fetch_board_snapshot(
        trade_date=DAY2, sections="indices", adapters=[primary, secondary], close_eod=True
    )
    sec = result["sections"]["indices"]
    assert sec["status"] == "error"
    assert sec["error_kind"] == "upstream_unreachable"
    assert sec.get("retry_advice")
    assert all(a["failure_kind"] in _FAILURE_KIND_VOCAB for a in sec["attempted_sources"])
    assert _count(pg_test, "market_indices") == 0


@pytest.mark.parametrize("patch_date", [DAY1, None])
def test_close_today_indices_patch_bad_date_discards_source(pg_test, monkeypatch, patch_date):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY2)
    spot688 = {
        **next(r for r in INDEX_ROWS if r["index_code"] == "000688"),
        "trade_date": patch_date,
    }
    primary_rows = [
        {**r, "latest_price": 1111.0}
        for r in _idx_rows(DAY2, missing=("000688",))
    ]
    primary = FakeBoardAdapter("tencent", rows={"indices": primary_rows}, spot_rows=[spot688])
    secondary_rows = [{**r, "latest_price": 5555.0} for r in _idx_rows(DAY2)]
    secondary = FakeBoardAdapter("sina", rows={"indices": secondary_rows})
    result = fetch_board_snapshot(
        trade_date=DAY2, sections="indices", adapters=[primary, secondary], close_eod=True
    )
    sec = result["sections"]["indices"]
    assert sec["status"] == "ok" and sec["source"] == "sina"
    rows = _rows(pg_test, "market_indices")
    assert len(rows) == len(INDEX_ROWS)
    assert all(r["latest_price"] == pytest.approx(5555.0) for r in rows)
    assert all(r["trade_date"] == DAY2 for r in rows)
    assert primary.calls.count("indices") == 1


@pytest.mark.parametrize("fail_mode", ["network", "date_mismatch"])
def test_close_today_indices_fuyao_degrade_allowed_after_main_failures(
    pg_test, monkeypatch, fail_mode
):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY2)
    calls = []

    def _fake_degrade(*, main_attempted):
        calls.append(list(main_attempted))
        return {
            "rows": _idx_rows(DAY2),
            "trade_date": DAY2,
            "source": "fuyao",
            "missing_fields": ["volume_ratio"],
            "disclosure": {
                "face": "market_indices", "fallback": "fuyao", "degraded": True,
                "trade_date": DAY2, "missing_fields": ["volume_ratio"],
            },
        }

    monkeypatch.setattr(tools_board, "degrade_market_indices", _fake_degrade)
    if fail_mode == "network":
        primary = FakeBoardAdapter(
            "tencent", fail_sections=("indices",),
            exc=FetchError("conn down", kind="connection"),
        )
        secondary = FakeBoardAdapter(
            "sina", fail_sections=("indices",),
            exc=FetchError("conn down 2", kind="connection"),
        )
    else:
        primary = FakeBoardAdapter("tencent", rows={"indices": _idx_rows(DAY1)})
        secondary = FakeBoardAdapter("sina", rows={"indices": [] + [{**r, "trade_date": None} for r in _idx_rows(DAY2)]})

    result = fetch_board_snapshot(
        trade_date=DAY2, sections="indices", adapters=[primary, secondary],
        fallback="fuyao", close_eod=True,
    )
    sec = result["sections"]["indices"]
    assert sec["status"] == "ok" and sec["degraded"] is True and sec["fallback"] == "fuyao"
    assert sec["trade_date"] == DAY2 and "volume_ratio" in sec["missing_fields"]
    assert len(calls) == 1 and calls[0]
    assert sec["attempted_sources"]
    assert _count(pg_test, "market_indices") == len(INDEX_ROWS)
    logs = _ledger(pg_test, "indices")
    assert len(logs) == 1 and logs[0]["status"] == "ok"
    assert "volume_ratio" in logs[0]["detail"] and "fuyao" in logs[0]["detail"]


def test_close_today_indices_fuyao_trade_date_clock_mismatch_rejected(pg_test, monkeypatch):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY2)
    monkeypatch.setattr(
        tools_board, "degrade_market_indices",
        lambda **kw: {
            "rows": _idx_rows(DAY1), "trade_date": DAY1, "source": "fuyao",
            "missing_fields": ["volume_ratio"], "disclosure": {},
        },
    )
    primary = FakeBoardAdapter("tencent", fail_sections=("indices",))
    result = fetch_board_snapshot(
        trade_date=DAY2, sections="indices", adapters=[primary],
        fallback="fuyao", close_eod=True,
    )
    sec = result["sections"]["indices"]
    assert sec["status"] == "error" and sec["error_kind"] == "date_mismatch"
    assert _count(pg_test, "market_indices") == 0


# ---------------------------------------------------------------- E. close boards trend 原始 bargaindate 与断点重跑


def _raw_trend_item(bargaindate, close=1000.0):
    return {
        "swindexcode": "801010",
        "bargaindate": bargaindate,
        "openindex": close - 1,
        "maxindex": close + 5,
        "minindex": close - 5,
        "closeindex": close,
        "hike": 5.0,
        "markup": 0.5,
        "bargainamount": 1.5,
        "bargainsum": 10.0,
    }


def _real_sw_adapter(monkeypatch, raw_by_code):
    from qstock_cli.adapters.sw_adapter import SwSResearchAdapter

    adapter = SwSResearchAdapter(request_interval_s=0)
    monkeypatch.setattr(
        adapter, "fetch_sw_board_list",
        lambda: [
            {"board_code": code, "board_name": f"板块{code}", "level": 1}
            for code in raw_by_code
        ],
    )
    calls = []

    def _fake_get_json(url, params, context):
        calls.append(params["swindexcode"])
        return {"code": "200", "message": "ok", "data": raw_by_code[params["swindexcode"]]}

    monkeypatch.setattr(adapter, "_get_json", _fake_get_json)
    return adapter, calls


@pytest.mark.parametrize("bad_bargaindate", [None, ""])
def test_close_hist_boards_real_sw_adapter_missing_bargaindate_rejects_section(
    pg_test, monkeypatch, bad_bargaindate
):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    adapter, calls = _real_sw_adapter(
        monkeypatch,
        {
            "801010": [_raw_trend_item(bad_bargaindate), _raw_trend_item("2026-10-15", 1010.0)],
            "801020": [_raw_trend_item("2026-10-15", 1020.0)],
        },
    )
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="boards", adapters=[adapter], close_eod=True
    )
    sec = result["sections"]["boards"]
    assert sec["status"] == "error" and sec["error_kind"] == "date_mismatch"
    assert calls == ["801010"]  # 第 1 板 bargaindate 缺失即中止，第 2 板不再请求
    assert _count(pg_test, "market_boards") == 0
    logs = _ledger(pg_test, "boards")
    assert logs[-1]["status"] == "error" and logs[-1]["error_kind"] == "date_mismatch"


def test_close_hist_boards_real_sw_adapter_multi_history_keeps_only_target_day(
    pg_test, monkeypatch
):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    adapter, _ = _real_sw_adapter(
        monkeypatch,
        {"801010": [_raw_trend_item("2026-10-14", 990.0), _raw_trend_item("2026-10-15", 1010.0)]},
    )
    result = fetch_board_snapshot(
        trade_date=DAY1, sections="boards", adapters=[adapter], close_eod=True
    )
    sec = result["sections"]["boards"]
    assert sec["status"] == "ok"
    rows = _rows(pg_test, "market_boards")
    assert len(rows) == 1
    assert rows[0]["trade_date"] == DAY1
    assert rows[0]["board_code"] == "801010"
    assert rows[0]["source"] == "swsresearch"
    assert rows[0]["latest_price"] == pytest.approx(1010.0)


def test_close_hist_boards_partial_failure_then_rerun_recovers_all(pg_test, monkeypatch, capsys):
    _set_clock(monkeypatch, today=DAY2, last_closed=DAY1)
    codes = [b["board_code"] for b in SW_BOARD_LIST]
    sw = _ScriptedSwAdapter(
        history_by_code={codes[1]: FetchError("sw 500", kind="other")}
    )
    rc1 = scheduler.main(["close", "--date", DAY1, "--sections", "boards"], adapters=[sw])
    out1 = json.loads(capsys.readouterr().out)
    assert rc1 == 1
    sec1 = out1["sections"]["boards"]
    assert sec1["status"] == "error"
    assert [b["board_code"] for b in sec1["failed_boards"]] == [codes[1]]
    rows1 = _rows(pg_test, "market_boards")
    assert len(rows1) == len(SW_BOARD_LIST) - 1
    assert all(r["source"] == "swsresearch" for r in rows1)
    logs1 = _ledger(pg_test, "boards")
    assert logs1[-1]["status"] == "error"

    # 修复上游后重跑同一日期：已成功板块也重新请求，缺失板块补齐且无重复业务键
    sw._history_by_code = {}
    sw.history_boards.clear()
    rc2 = scheduler.main(["close", "--date", DAY1, "--sections", "boards"], adapters=[sw])
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 == 0 and out2["status"] == "ok"
    assert len(sw.history_boards) == len(SW_BOARD_LIST)
    assert set(sw.history_boards) == set(codes)
    rows2 = _rows(pg_test, "market_boards")
    assert len(rows2) == len(SW_BOARD_LIST)
    assert len({(r["board_type"], r["board_name"]) for r in rows2}) == len(SW_BOARD_LIST)
    assert all(r["trade_date"] == DAY1 and r["source"] == "swsresearch" for r in rows2)
    assert codes[1] in {r["board_code"] for r in rows2}
    logs2 = _ledger(pg_test, "boards")
    assert logs2[-1]["status"] == "ok"
