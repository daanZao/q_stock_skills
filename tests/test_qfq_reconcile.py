import json
from decimal import Decimal

import psycopg2

from qstock_core.domain.errors import FetchError
from qstock_cli.adapters.baostock_adapter import map_qfq_rows
from qstock_cli.qfq_backfill import FIELDS
from qstock_cli.qfq_reconcile import reconcile_qfq_event
from qstock_cli.tools_daily import initialize_daily_qfq


class InitAdapter:
    name = "baostock"

    def __init__(self, rows):
        self.rows = rows

    def fetch_qfq_daily(self, stock_code, start, end):
        return self.rows


class ReconcileAdapter:
    name = "baostock"

    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def fetch_qfq_daily_result(self, stock_code, start, end):
        self.calls.append((stock_code, start, end))
        raw_rows = [
            [
                row["trade_date"], "sh.600519",
                *[format(row[field], "f") for field in ("open", "high", "low", "close", "preclose")],
                "1000", "123456.7890", "2", "1.25", "1", "0.50", "0",
            ]
            for row in self.rows
        ]
        return {
            "fields": list(FIELDS), "raw_rows": raw_rows,
            "rows": map_qfq_rows(list(FIELDS), raw_rows), "pages": 1,
        }


def _rows():
    return [
        {
            "stock_code": "600519", "trade_date": day,
            "open": Decimal("10.1234567891"), "high": Decimal("11.1234567891"),
            "low": Decimal("9.1234567891"), "close": Decimal("10.1234567891"),
            "preclose": Decimal("9.8765432109"), "volume": 1000,
            "amount": Decimal("123456.7890"), "adjustflag": 2,
            "turnover_rate": Decimal("1.25"), "tradestatus": 1,
            "change_percent": Decimal("0.50"), "isST": 0,
        }
        for day in ("20240102", "20240103")
    ]


def test_reconcile_compares_distinct_samples_and_writes_audit_json(pg_test, tmp_path):
    rows = _rows()
    assert initialize_daily_qfq(
        "600519", "20240101", "20240131", adapters=[InitAdapter(rows)]
    )["status"] == "ok"
    adapter = ReconcileAdapter(rows)

    out = reconcile_qfq_event(
        "600519", "20240104", adapters=[adapter],
        report_root=str(tmp_path / "reconcile"),
    )

    assert out["status"] == "passed", out
    assert adapter.calls == [("600519", "20240102", "20240104")]
    artifact = tmp_path / "reconcile" / "qfq-reconcile_20240104" / "600519.json"
    report = json.loads(artifact.read_text())
    assert report["status"] == "passed"
    assert report["tolerance"] == {"absolute": "1E-9", "relative": "1E-9"}
    assert [(s["sample_kind"], s["status"]) for s in report["samples"]] == [
        ("earliest_stored", "passed"),
        ("event_previous", "passed"),
        ("fixed_history", "not_applicable"),
    ]
    assert report["samples"][0]["local"]["close"] == "10.1234567891"
    assert report["samples"][0]["upstream"]["close"] == "10.1234567891"
    assert out["artifact"] == str(artifact)


def test_reconcile_mismatch_is_audited_without_rewriting_local_rows(pg_test, tmp_path):
    local_rows = _rows()
    assert initialize_daily_qfq(
        "600519", "20240101", "20240131", adapters=[InitAdapter(local_rows)]
    )["status"] == "ok"
    upstream_rows = _rows()
    upstream_rows[0]["close"] = Decimal("10.1234567911")
    adapter = ReconcileAdapter(upstream_rows)

    out = reconcile_qfq_event(
        "600519", "20240104", adapters=[adapter],
        report_root=str(tmp_path / "mismatch"),
    )

    assert out["status"] == "mismatch"
    sample = out["samples"][0]
    assert sample["status"] == "mismatch"
    assert Decimal(sample["abs_error"]["close"]) == Decimal("2E-9")
    assert sample["relative_error"]["close"] is not None
    report = json.loads((tmp_path / "mismatch" / "qfq-reconcile_20240104" / "600519.json").read_text())
    assert report["status"] == "mismatch"


def test_reconcile_checks_direct_raw_times_fore_exactly(pg_test, tmp_path):
    qfq_rows = _rows()
    raw_prices = {
        "open": Decimal("5"), "high": Decimal("5.5"), "low": Decimal("4.5"),
        "close": Decimal("5"), "preclose": Decimal("4.93827160455"),
    }
    for row in qfq_rows:
        for field, value in raw_prices.items():
            row[field] = value * 2
    assert initialize_daily_qfq(
        "600519", "20240101", "20240131", adapters=[InitAdapter(qfq_rows)]
    )["status"] == "ok"
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        for day in ("20240102", "20240103"):
            cur.execute(
                "INSERT INTO stock_daily_raw (stock_code, trade_date, open, high, low,"
                " close, preclose, volume, amount, turnover_rate, tradestatus,"
                " change_percent, source) VALUES ('600519', %s, %s, %s, %s, %s, %s,"
                " 1000, 123456.7890, 1.25, 1, 0.5, 'baostock')",
                (day, *[raw_prices[field] for field in ("open", "high", "low", "close", "preclose")]),
            )
    conn.commit()
    conn.close()
    history = [
        {"stock_code": "600519", "ex_date": "20240101", "foreAdjustFactor": "2"},
        {"stock_code": "600519", "ex_date": "20240104", "foreAdjustFactor": "1"},
    ]

    out = reconcile_qfq_event(
        "600519", "20240104", adapters=[ReconcileAdapter(qfq_rows)],
        report_root=str(tmp_path / "direct"), factor_history=history,
    )

    assert out["status"] == "passed", out
    for sample in out["samples"][:2]:
        assert sample["direct_status"] == "passed"
        assert sample["direct"]["close"] == "10.0"


def test_reconcile_upstream_failure_is_unverified_not_passed(pg_test, tmp_path):
    rows = _rows()
    assert initialize_daily_qfq(
        "600519", "20240101", "20240131", adapters=[InitAdapter(rows)]
    )["status"] == "ok"

    class FailingAdapter:
        name = "baostock"

        def fetch_qfq_daily_result(self, stock_code, start, end):
            raise FetchError("upstream unavailable")

    out = reconcile_qfq_event(
        "600519", "20240104", adapters=[FailingAdapter()],
        report_root=str(tmp_path / "unverified"),
    )

    assert out["status"] == "unverified"
    assert "upstream unavailable" in out["error"]
    assert [s["status"] for s in out["samples"][:2]] == ["unverified", "unverified"]
    artifact = tmp_path / "unverified" / "qfq-reconcile_20240104" / "600519.json"
    assert json.loads(artifact.read_text())["status"] == "unverified"


def test_reconcile_fixed_day_hit_is_deduplicated_with_earliest_sample(pg_test, tmp_path):
    rows = _rows()
    for row, day in zip(rows, ("20150105", "20150106"), strict=True):
        row["trade_date"] = day
    assert initialize_daily_qfq(
        "600519", "20150101", "20150131", adapters=[InitAdapter(rows)]
    )["status"] == "ok"
    adapter = ReconcileAdapter(rows)

    out = reconcile_qfq_event(
        "600519", "20150107", adapters=[adapter],
        report_root=str(tmp_path / "dedup"),
    )

    assert out["status"] == "passed", out
    assert [s["sample_kind"] for s in out["samples"]] == [
        "earliest_stored", "event_previous",
    ]
    assert out["samples"][0]["sample_date"] == "20150105"
    assert adapter.calls == [("600519", "20150105", "20150107")]
