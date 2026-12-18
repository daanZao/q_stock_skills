import io
import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import indicators  # noqa: E402


def _payload(closes=(10.0, 11.0, 12.0)):
    rows = []
    for i, close in enumerate(closes):
        rows.append({
            "trade_date": f"2026010{i + 1}",
            "open": f"{close - 0.5:.10f}",
            "high": f"{close + 0.5:.10f}",
            "low": f"{close - 1:.10f}",
            "close": f"{close:.10f}",
            "preclose": f"{close - 0.25:.10f}",
            "volume": 1000 + i,
            "amount": 20000.5 + i,
            "change_percent": 1.25,
            "turnover_rate": 2.5,
            "tradestatus": 1,
            "source": "baostock",
            "value_origin": "upstream_qfq",
            "qfq_anchor_date": "20260103",
            "adjustment_status": None,
            "price_basis": "qfq",
        })
    return {
        "status": "ok",
        "tool": "query_daily_qfq",
        "params": {"stock_code": "600519", "days": None, "start": None, "end": None},
        "price_basis": "qfq",
        "range": {"start": "20260101", "end": "20260103"},
        "data_range": {"start": "20260101", "end": "20260103"},
        "count": len(rows),
        "healed": [],
        "adjustment_pending": False,
        "pending_event_dates": [],
        "rows": rows,
    }


def _run(monkeypatch, capsys, payload, *argv):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(sys, "argv", ["indicators.py", *argv])
    rc = indicators.main()
    return rc, json.loads(capsys.readouterr().out)


def test_pending_disclosure_survives_qfq_indicator_pipeline(monkeypatch, capsys):
    payload = _payload()
    payload["adjustment_pending"] = True
    payload["pending_event_dates"] = ["20260102"]
    payload["note"] = "事件日前历史尚未完成重锚；当日及之后新行仍然有效"

    rc, out = _run(monkeypatch, capsys, payload, "--indicator", "ma", "--periods", "2")

    assert rc == 0
    assert out["status"] == "ok"
    assert out["price_basis"] == "qfq"
    assert out["adjustment_pending"] is True
    assert out["pending_event_dates"] == ["20260102"]
    assert out["note"] == payload["note"]


def test_mixed_adjustflag_error_kind_is_not_collapsed(monkeypatch, capsys):
    payload = {
        "status": "error",
        "tool": "query_daily_qfq",
        "error_kind": "mixed_adjustflag",
        "error": "窗口含 adjustflag=3，整窗不可作为 qfq 使用",
        "count": 0,
        "rows": [],
    }

    rc, out = _run(monkeypatch, capsys, payload, "--indicator", "ma")

    assert rc == 1
    assert out["status"] == "error"
    assert out["error_kind"] == "mixed_adjustflag"
    assert "整窗不可作为 qfq 使用" in out["error"]


def test_corr_rejects_mixed_window_before_alignment(monkeypatch, capsys):
    mixed = {
        "status": "error",
        "tool": "query_daily_qfq",
        "error_kind": "mixed_adjustflag",
        "error": "混合响应整窗不可用",
        "rows": [],
    }
    payload = {"status": "ok", "series": {"001239": mixed, "600519": _payload()}}

    rc, out = _run(monkeypatch, capsys, payload, "--indicator", "corr")

    assert rc == 1
    assert out["status"] == "error"
    assert out["error_kind"] == "mixed_adjustflag"
    assert "001239" in out["error"]


def test_bse_exclusion_is_not_reported_as_plain_insufficient_data(monkeypatch, capsys):
    payload = _payload()
    payload.update({
        "count": 0,
        "data_range": None,
        "rows": [],
        "empty_kind": "outside_qfq_universe",
        "universe": {"included": False, "reason": "bse_excluded"},
        "note": "北交所不进入默认 qfq Universe；这不是普通空数据或全市场失败",
    })

    rc, out = _run(monkeypatch, capsys, payload, "--indicator", "ma")

    assert rc == 0
    assert out["status"] == "insufficient_data"
    assert out["empty_kind"] == "outside_qfq_universe"
    assert out["universe"] == {"included": False, "reason": "bse_excluded"}
    assert out["note"] == payload["note"]


def test_high_precision_qfq_strings_compute_known_ma(monkeypatch, capsys):
    payload = _payload((10.1234567891, 20.9876543211, 30.5))

    rc, out = _run(
        monkeypatch, capsys, payload,
        "--indicator", "ma", "--periods", "2", "--tail", "1",
    )

    assert rc == 0
    assert out["series"] == [{"trade_date": "20260103", "ma2": 25.7438}]


def test_corr_preserves_per_symbol_pending_disclosure(monkeypatch, capsys):
    first = _payload((10.0, 11.0, 12.0))
    first["adjustment_pending"] = True
    first["pending_event_dates"] = ["20260102"]
    first["note"] = "事件日前历史尚未完成重锚"
    second = _payload((20.0, 21.0, 22.0))
    payload = {"status": "ok", "series": {"600519": first, "000001": second}}

    rc, out = _run(monkeypatch, capsys, payload, "--indicator", "corr")

    assert rc == 0
    disclosure = out["series_disclosures"]["600519"]
    assert disclosure["price_basis"] == "qfq"
    assert disclosure["adjustment_pending"] is True
    assert disclosure["pending_event_dates"] == ["20260102"]
    assert disclosure["note"] == "事件日前历史尚未完成重锚"
    assert disclosure["price_metadata"]["20260103"]["value_origin"] == "upstream_qfq"
    assert out["series_disclosures"]["000001"]["adjustment_pending"] is False


def _deviation_payload(stock, benchmark):
    benchmark["params"] = {"index_code": "399001"}
    return {"status": "ok", "stock": stock, "benchmark": benchmark}


def test_deviation_rejects_mixed_window_before_alignment(monkeypatch, capsys):
    mixed = {
        "status": "error",
        "tool": "query_daily_qfq",
        "error_kind": "mixed_adjustflag",
        "error": "混合响应整窗不可用",
        "rows": [],
    }

    rc, out = _run(
        monkeypatch, capsys, _deviation_payload(mixed, _payload()),
        "--indicator", "deviation", "--windows", "2",
    )

    assert rc == 1
    assert out["error_kind"] == "mixed_adjustflag"
    assert "stock" in out["error"]


def test_deviation_preserves_leg_pending_disclosure(monkeypatch, capsys):
    stock = _payload()
    stock["adjustment_pending"] = True
    stock["pending_event_dates"] = ["20260102"]
    stock["note"] = "事件日前历史尚未完成重锚"

    rc, out = _run(
        monkeypatch, capsys, _deviation_payload(stock, _payload()),
        "--indicator", "deviation", "--windows", "2",
    )

    assert rc == 0
    disclosure = out["leg_disclosures"]["stock"]
    assert disclosure["price_basis"] == "qfq"
    assert disclosure["adjustment_pending"] is True
    assert disclosure["pending_event_dates"] == ["20260102"]
    assert disclosure["note"] == "事件日前历史尚未完成重锚"
    assert disclosure["price_metadata"]["20260103"]["qfq_anchor_date"] == "20260103"


def test_legacy_numeric_and_qfq_string_payloads_have_same_known_result(
    monkeypatch, capsys,
):
    qfq = _payload((10.0, 11.0, 12.0))
    legacy = json.loads(json.dumps(qfq))
    legacy["tool"] = "query_daily"
    legacy["params"]["adj"] = "qfq"
    legacy.pop("price_basis")
    legacy.pop("adjustment_pending")
    legacy.pop("pending_event_dates")
    for row in legacy["rows"]:
        for field in ("open", "high", "low", "close", "preclose"):
            row[field] = float(row[field])

    qfq_rc, qfq_out = _run(
        monkeypatch, capsys, qfq, "--indicator", "ma", "--periods", "2", "--tail", "0",
    )
    legacy_rc, legacy_out = _run(
        monkeypatch, capsys, legacy, "--indicator", "ma", "--periods", "2", "--tail", "0",
    )

    assert qfq_rc == legacy_rc == 0
    assert qfq_out["series"] == legacy_out["series"] == [
        {"trade_date": "20260101", "ma2": None},
        {"trade_date": "20260102", "ma2": 10.5},
        {"trade_date": "20260103", "ma2": 11.5},
    ]
    assert qfq_out["available_length"] == legacy_out["available_length"] == 3


def test_corr_legacy_series_without_status_remains_compatible(monkeypatch, capsys):
    legacy = _payload()
    legacy.pop("status")
    payload = {"status": "ok", "series": {"600519": legacy, "000001": _payload()}}

    rc, out = _run(monkeypatch, capsys, payload, "--indicator", "corr")

    assert rc == 0
    assert out["status"] == "ok"
    assert out["aligned_length"] == 3


def test_row_price_origin_and_anchor_survive_indicator_pipeline(monkeypatch, capsys):
    rc, out = _run(
        monkeypatch, capsys, _payload(), "--indicator", "ma", "--periods", "2",
    )

    assert rc == 0
    assert out["price_metadata"]["20260103"] == {
        "value_origin": "upstream_qfq",
        "qfq_anchor_date": "20260103",
    }
