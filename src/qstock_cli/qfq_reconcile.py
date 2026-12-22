"""事件后的只读 qfq 抽样对账（issue #214，ADR 0021）。

频率范围（#367，spec #354）：本入口只服务**日线**（`frequency="d"`，默认；
固定抽样日 `20150105` 与静态容差口径一字不变）。`frequency="60"` 与
`frequency="w"` 显式返回结构化 `status="not_applicable"`（零上游请求、零写库）
并给出理由：

- `60`：固定抽样日 `20150105` 不在 60 分钟线窗口（`20260101` 起）；分钟 qfq
  为本地自算、不消费上游分钟 `adjustflag=2`（ADR 0030 §2 未证明
  「分钟 qfq ≡ 不复权 × fore」），不存在可信的第二来源基准。
- `w`：干净票周线由日线本地聚合派生、无独立第二来源；混合隔离票来源 B 本身
  即上游整票直取，无对照基准。
"""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path
from typing import Sequence

from .adapters import default_qfq_event_adapters
from qstock_core.utils.dates import is_trading_day
from qstock_core.runtime.db import connect
from .qfq_backfill import _adapter_result, _write_json, validate_qfq_payload
from qstock_core.read_model.repository import select_daily_raw_fixed, select_qfq_business_rows

FIXED_SAMPLE_DAY = "20150105"
ABSOLUTE_TOLERANCE = Decimal("1E-9")
RELATIVE_TOLERANCE = Decimal("1E-9")
PRICE_FIELDS = ("open", "high", "low", "close", "preclose")
SAMPLE_REPORT = "docs/research/2026-11-20-qfq-event-reanchor-sample-208.md"
TOLERANCE_VERSION = "208-static-20-approved-2026-11-28"
FREQUENCY_NOT_APPLICABLE: dict[str, str] = {
    "60": (
        "60 分钟线不支持事件抽样对账：固定抽样日 20150105 不在 60 分钟线窗口"
        "（20260101 起）；分钟 qfq 为本地自算且不消费上游分钟 adjustflag=2"
        "（ADR 0030 §2 未证明与「不复权 × fore」等价），无独立第二来源基准"
    ),
    "w": (
        "周线不支持事件抽样对账：干净票为日线本地聚合派生、无独立第二来源；"
        "混合隔离票来源 B 即为上游直取整票替换，无对照基准"
    ),
}


def reconcile_frequency_scope() -> dict:
    """频率对账归属声明（供文档/tests 查询）：d 支持；60/w 显式 not_applicable。"""
    return {
        "supported": ["d"],
        "not_applicable": dict(FREQUENCY_NOT_APPLICABLE),
    }


def _price_json(row: dict | None) -> dict | None:
    if row is None:
        return None
    return {
        field: format(Decimal(str(row[field])), "f")
        if row.get(field) is not None else None
        for field in PRICE_FIELDS
    }


def _compare(local: dict, upstream: dict) -> dict:
    absolute: dict[str, str | None] = {}
    relative: dict[str, str | None] = {}
    mismatch = False
    for field in PRICE_FIELDS:
        local_value = local.get(field)
        upstream_value = upstream.get(field)
        if local_value is None or upstream_value is None:
            absolute[field] = None
            relative[field] = None
            mismatch = True
            continue
        left = Decimal(str(local_value))
        right = Decimal(str(upstream_value))
        error = abs(left - right)
        absolute[field] = format(error, "f")
        if right == 0:
            relative_error = Decimal(0) if error == 0 else None
        else:
            relative_error = error / abs(right)
        relative[field] = (
            format(relative_error, "f") if relative_error is not None else None
        )
        if (
            error > ABSOLUTE_TOLERANCE
            or relative_error is None
            or relative_error > RELATIVE_TOLERANCE
        ):
            mismatch = True
    return {
        "status": "mismatch" if mismatch else "passed",
        "abs_error": absolute,
        "relative_error": relative,
    }


def _direct_qfq(
    raw: dict, upstream: dict, factor_history: Sequence[dict], day: str
) -> dict:
    eligible = [
        row for row in factor_history
        if str(row.get("ex_date") or "") <= day
    ]
    fore = (
        Decimal(str(max(eligible, key=lambda row: str(row["ex_date"]))["foreAdjustFactor"]))
        if eligible else Decimal(1)
    )
    direct = {
        field: Decimal(str(raw[field])) * fore
        if raw.get(field) is not None else None
        for field in PRICE_FIELDS
    }
    exact = all(
        direct[field] is not None
        and upstream.get(field) is not None
        and direct[field] == Decimal(str(upstream[field]))
        for field in PRICE_FIELDS
    )
    return {
        "direct": _price_json(direct),
        "direct_status": "passed" if exact else "mismatch",
        "fore": format(fore, "f"),
    }


def _not_applicable(kind: str, day: str | None, reason: str) -> dict:
    return {
        "sample_kind": kind,
        "sample_date": day,
        "status": "not_applicable",
        "reason": reason,
        "local": None,
        "upstream": None,
        "abs_error": None,
        "relative_error": None,
    }


def reconcile_qfq_event(
    stock_code: str,
    event_date: str,
    *,
    adapters: Sequence | None = None,
    report_root: str | None = None,
    factor_history: Sequence[dict] | None = None,
    required_sample_dates: Sequence[str] = (),
    frequency: str = "d",
) -> dict:
    """只读比较本地与上游样本；任何失败都形成 unverified 工件。

    `frequency="d"`（默认）保持 #214 既有日线口径；`60`/`w` 返回结构化
    `status="not_applicable"`（零上游、零写库）并写同形审计工件；其他值返回
    结构化 `error`（`error_kind="invalid_args"`）。
    """
    root = Path(
        report_root or os.environ.get("QSTOCK_QFQ_RECONCILE_ROOT", "files")
    )
    if frequency not in ("d", *FREQUENCY_NOT_APPLICABLE):
        return {
            "stock_code": stock_code,
            "event_date": event_date,
            "frequency": frequency,
            "status": "error",
            "error_kind": "invalid_args",
            "error": (
                f"不支持的对账 frequency: {frequency!r}（允许 d/w/60；"
                "w/60 返回 not_applicable）"
            ),
            "samples": [],
            "artifact": None,
        }
    if frequency != "d":
        artifact = (
            root / f"qfq-reconcile_{event_date}"
            / f"{stock_code}.f{frequency}.json"
        )
        na_report: dict = {
            "stock_code": stock_code,
            "event_date": event_date,
            "frequency": frequency,
            "status": "not_applicable",
            "reason": FREQUENCY_NOT_APPLICABLE[frequency],
            "error": None,
            "samples": [],
            "requests": 0,
            "tolerance": {"absolute": "1E-9", "relative": "1E-9"},
            "tolerance_version": TOLERANCE_VERSION,
            "sample_report": SAMPLE_REPORT,
        }
        _write_json(artifact, na_report)
        return {**na_report, "artifact": str(artifact)}
    artifact = root / f"qfq-reconcile_{event_date}" / f"{stock_code}.json"
    report: dict = {
        "stock_code": stock_code,
        "event_date": event_date,
        "frequency": "d",
        "status": "unverified",
        "samples": [],
        "error": None,
        "tolerance": {"absolute": "1E-9", "relative": "1E-9"},
        "tolerance_version": TOLERANCE_VERSION,
        "sample_report": SAMPLE_REPORT,
    }
    conn, err = connect()
    if err:
        report["error"] = err
        _write_json(artifact, report)
        return {**report, "artifact": str(artifact)}
    try:
        query_end = max([event_date, *required_sample_dates])
        local_rows = select_qfq_business_rows(conn, stock_code, "00000000", query_end)
        raw_by_date = {}
        if factor_history is not None and local_rows:
            raw_rows = select_daily_raw_fixed(
                conn, stock_code, str(local_rows[0]["trade_date"]), query_end
            )
            raw_by_date = {str(row["trade_date"]): row for row in raw_rows}
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        _write_json(artifact, report)
        conn.close()
        return {**report, "artifact": str(artifact)}
    conn.close()
    if not local_rows:
        report["error"] = "本地无事件日前 qfq 样本"
        _write_json(artifact, report)
        return {**report, "artifact": str(artifact)}

    by_date = {str(row["trade_date"]): row for row in local_rows}
    earliest = local_rows[0]
    previous = [row for row in local_rows if str(row["trade_date"]) < event_date]
    specs: list[tuple[str, str | None, dict | None, str | None]] = [
        ("earliest_stored", str(earliest["trade_date"]), earliest, None),
        (
            "event_previous",
            str(previous[-1]["trade_date"]) if previous else None,
            previous[-1] if previous else None,
            None if previous else "事件日前无本地行",
        ),
    ]
    fixed = by_date.get(FIXED_SAMPLE_DAY)
    fixed_reason = None
    if fixed is None:
        if (
            FIXED_SAMPLE_DAY < str(earliest["trade_date"])
            or FIXED_SAMPLE_DAY >= event_date
            or not is_trading_day(FIXED_SAMPLE_DAY)
        ):
            fixed_reason = "固定日不适用"
        else:
            fixed_reason = "固定交易日缺少本地行"
    specs.append(("fixed_history", FIXED_SAMPLE_DAY, fixed, fixed_reason))
    for required_day in required_sample_dates:
        local = by_date.get(required_day)
        specs.append((
            "required_anchor", required_day, local,
            None if local is not None else "原锚定日缺少本地行",
        ))

    samples: list[dict] = []
    seen_dates: set[str] = set()
    for kind, day, local, reason in specs:
        if local is None:
            status = (
                "unverified"
                if kind == "required_anchor"
                or (kind == "fixed_history" and reason == "固定交易日缺少本地行")
                else "not_applicable"
            )
            sample = _not_applicable(kind, day, reason or "无适用样本")
            sample["status"] = status
            samples.append(sample)
            continue
        assert day is not None
        if day in seen_dates:
            continue
        seen_dates.add(day)
        samples.append({
            "sample_kind": kind, "sample_date": day, "status": "unverified",
            "local": _price_json(local), "upstream": None,
            "abs_error": None, "relative_error": None,
        })
    report["samples"] = samples
    query_days = [s["sample_date"] for s in samples if s["status"] == "unverified" and s["local"]]
    if not query_days:
        report["status"] = "unverified"
        report["error"] = "没有可对账的本地样本"
        _write_json(artifact, report)
        return {**report, "artifact": str(artifact)}

    adapter = (adapters if adapters is not None else default_qfq_event_adapters())[0]
    start = min(query_days)
    try:
        payload = _adapter_result(adapter, stock_code, start, query_end)
        validation = validate_qfq_payload(
            stock_code=stock_code, start=start, end=query_end,
            source=adapter.name, fields=payload["fields"],
            raw_rows=payload["raw_rows"], mapped_rows=payload["rows"],
            pages=payload["pages"],
        )
        if not validation["ok"]:
            raise ValueError(
                f"{validation['error_kind']}: {'; '.join(validation['errors'])}"
            )
        upstream_by_date = {
            str(row["trade_date"]): row for row in validation["rows"]
        }
        for sample in samples:
            if sample["status"] != "unverified" or not sample["local"]:
                continue
            upstream = upstream_by_date.get(sample["sample_date"])
            if upstream is None:
                sample["reason"] = "上游响应对应样本日无行"
                continue
            sample["upstream"] = _price_json(upstream)
            local = by_date[sample["sample_date"]]
            sample.update(_compare(local, upstream))
            if factor_history is not None:
                raw = raw_by_date.get(sample["sample_date"])
                if raw is None:
                    sample["direct"] = None
                    sample["direct_status"] = "not_applicable"
                else:
                    sample.update(_direct_qfq(
                        raw, upstream, factor_history, sample["sample_date"]
                    ))
                    if sample["direct_status"] == "mismatch":
                        sample["status"] = "mismatch"
        statuses = {sample["status"] for sample in samples}
        if "mismatch" in statuses:
            report["status"] = "mismatch"
        elif "unverified" in statuses:
            report["status"] = "unverified"
        elif "passed" in statuses:
            report["status"] = "passed"
    except Exception as exc:
        report["status"] = "unverified"
        report["error"] = f"{type(exc).__name__}: {exc}"
    _write_json(artifact, report)
    return {**report, "artifact": str(artifact)}
