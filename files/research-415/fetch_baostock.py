#!/usr/bin/env python3
"""Issue #415 small-sample baostock lease fetcher (ONE authorized small lease).

Fetches ONLY non-Holdout windows (<= 2018-12-31 < 2022-01-04 Holdout start):
- query_adjust_factor via BaostockApi.fetch_qfq_factor_history (5 logical queries, limit <= 10)
- raw daily adjustflag=3 via BaostockApi.fetch_daily (5 logical queries, limit <= 5; total <= 15)

Discipline (ADR 0019):
- Single process acquire -> with use_lease_context(context): BaostockApi singleton -> finally
  BaostockApi.reset_instance() (logout) then BaostockLease(identity=context.identity).release().
- If another instance holds the lock (baostock_locked), exit immediately without retry/force.
- Writes raw response snapshots to scratch staging (never PG), with SHA256 + lease receipt.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

CHINA_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")

SAMPLE_STOCKS = [
    {"bs_code": "sh.600519", "stock_code": "600519", "name": "贵州茅台", "board": "SH_main", "profile": "高股息白酒/年度大额现金分红"},
    {"bs_code": "sh.600036", "stock_code": "600036", "name": "招商银行", "board": "SH_main", "profile": "银行/年度现金分红/2015短停牌"},
    {"bs_code": "sz.000001", "stock_code": "000001", "name": "平安银行", "board": "SZ_main", "profile": "深市银行/分红送转"},
    {"bs_code": "sz.000002", "stock_code": "000002", "name": "万科A", "board": "SZ_main", "profile": "深市地产/2015-2016长停牌135日"},
    {"bs_code": "sh.600276", "stock_code": "600276", "name": "恒瑞医药", "board": "SH_main", "profile": "医药/高频送转大比例跳变"},
]

# Non-Holdout only. Factor history starts 2012-01-01 so piecewise-constant foreAdjustFactor
# regime is fully known at window start 2014-12-01 (single query per stock either way).
FACTOR_START = "20120101"
FACTOR_END = "20181231"
DAILY_START = "20141201"
DAILY_END = "20181231"
RAW_FIELDS = "date,code,open,high,low,close,volume,amount,tradestatus"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def now_iso() -> str:
    return datetime.now(CHINA_TZ).isoformat(timespec="milliseconds")


def write_rows_csv(path: Path, fields: list[str], rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(fields)
        w.writerows(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--worktree", required=True)
    ap.add_argument("--staging", required=True)
    args = ap.parse_args()

    sys.path.insert(0, str(Path(args.worktree) / "src"))
    from qstock_core.runtime.baostock_api import BaostockApi
    from qstock_core.runtime.baostock_lease import (
        BaostockBudget,
        BaostockLease,
        LeaseContext,
        use_lease_context,
    )
    from qstock_core.runtime.baostock_errors import BaostockLocked

    staging = Path(args.staging)
    staging.mkdir(parents=True, exist_ok=True)

    pre_status = BaostockLease().status()
    budget_pre = BaostockBudget().snapshot()
    if pre_status["lock_present"] or pre_status["leased"]:
        out = {
            "ok": False,
            "error_kind": "baostock_locked",
            "pre_status": pre_status,
            "started_at": now_iso(),
            "note": "另一进程持有 baostock 租约/锁文件；按纪律不重试、不 --force、不换源，立即退出。",
        }
        (staging / "lease_receipt.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 2

    context = LeaseContext.create("cli", "research-415 #415 vwap-scale small-sample probe (1 lease)")
    lease = BaostockLease(identity=context.identity)
    action_log: list[dict] = []
    query_log: list[dict] = []
    files_meta: dict[str, dict] = {}

    def observer(action: str, wait: float) -> None:
        action_log.append({
            "ts": now_iso(),
            "monotonic": time.monotonic(),
            "action": action,
            "scheduled_wait_s": round(float(wait), 6),
        })

    started_at = now_iso()
    t0 = time.monotonic()
    acquired = False
    fatal_error = None
    release_info = None
    reset_error = None
    release_error = None
    throttle_cfg = None

    try:
        lease.acquire(
            owner="research-415-agent",
            reason="#415 1-lease m_t foreAdjustFactor + adjustflag=3 raw daily small probe",
            command=context.command,
        )
        acquired = True
        context.auto_acquired = True
        with use_lease_context(context):
            api = BaostockApi.get(action_observer=observer)
            throttle_cfg = api._throttle_policy.to_dict()
            for s in SAMPLE_STOCKS:
                bs = s["bs_code"]
                # 1) foreAdjustFactor (m_t authoritative source)
                qt0 = time.monotonic()
                qrec = {
                    "bs_code": bs, "interface": "query_adjust_factor",
                    "method": "BaostockApi.fetch_qfq_factor_history",
                    "start_date": FACTOR_START, "end_date": FACTOR_END,
                    "started_at": now_iso(),
                }
                try:
                    res = api.fetch_qfq_factor_history(bs, FACTOR_START, FACTOR_END)
                    qrec.update({
                        "ok": True, "rows": len(res.rows), "pages": res.pages,
                        "fields": list(res.fields), "ended_at": now_iso(),
                        "elapsed_s": round(time.monotonic() - qt0, 4),
                    })
                    fname = f"baostock_factor_{bs.replace('.', '_')}.csv"
                    fpath = staging / fname
                    write_rows_csv(fpath, list(res.fields), list(res.rows))
                    qrec["file"] = fname
                    qrec["sha256"] = sha256_file(fpath)
                    files_meta[fname] = {"path": str(fpath), "sha256": qrec["sha256"], "rows": len(res.rows), "fields": list(res.fields)}
                except Exception as exc:  # noqa: BLE001
                    qrec.update({"ok": False, "error": f"{type(exc).__name__}: {exc}", "ended_at": now_iso()})
                    query_log.append(qrec)
                    raise
                query_log.append(qrec)

                # 2) raw daily adjustflag=3
                qt1 = time.monotonic()
                qrec2 = {
                    "bs_code": bs, "interface": "query_history_k_data_plus",
                    "method": "BaostockApi.fetch_daily",
                    "params": {"adjustflag": "3", "frequency": "d", "fields": RAW_FIELDS},
                    "start_date": DAILY_START, "end_date": DAILY_END,
                    "started_at": now_iso(),
                }
                try:
                    res2 = api.fetch_daily(bs, DAILY_START, DAILY_END, fields=RAW_FIELDS, adjustflag="3", frequency="d")
                    qrec2.update({
                        "ok": True, "rows": len(res2.rows), "pages": res2.pages,
                        "fields": list(res2.fields), "ended_at": now_iso(),
                        "elapsed_s": round(time.monotonic() - qt1, 4),
                    })
                    fname2 = f"baostock_raw_daily_{bs.replace('.', '_')}.csv"
                    fpath2 = staging / fname2
                    write_rows_csv(fpath2, list(res2.fields), list(res2.rows))
                    qrec2["file"] = fname2
                    qrec2["sha256"] = sha256_file(fpath2)
                    files_meta[fname2] = {"path": str(fpath2), "sha256": qrec2["sha256"], "rows": len(res2.rows), "fields": list(res2.fields)}
                except Exception as exc:  # noqa: BLE001
                    qrec2.update({"ok": False, "error": f"{type(exc).__name__}: {exc}", "ended_at": now_iso()})
                    query_log.append(qrec2)
                    raise
                query_log.append(qrec2)
    except BaostockLocked as exc:
        fatal_error = {"type": type(exc).__name__, "error_kind": getattr(exc, "error_kind", "baostock_locked"), "message": str(exc)}
    except Exception as exc:  # noqa: BLE001
        fatal_error = {"type": type(exc).__name__, "error_kind": getattr(exc, "error_kind", None), "message": str(exc)}
    finally:
        ended_at = now_iso()
        if acquired:
            try:
                BaostockApi.reset_instance()
            except Exception as exc:  # noqa: BLE001
                reset_error = f"{type(exc).__name__}: {exc}"
            try:
                release_info = BaostockLease(identity=context.identity).release()
            except Exception as exc:  # noqa: BLE001
                release_error = f"{type(exc).__name__}: {exc}"

    post_status = BaostockLease().status()
    budget_post = BaostockBudget().snapshot()
    actions_from_budget = {k: budget_post[k] - budget_pre[k] for k in ("login", "logout", "query", "page")}
    # Adjacent action wall-clock gaps from observer log
    mono_ts = [a["monotonic"] for a in action_log]
    gaps = [round(mono_ts[i] - mono_ts[i - 1], 6) for i in range(1, len(mono_ts))]
    receipt = {
        "ok": fatal_error is None and reset_error is None and release_error is None,
        "issue": 415,
        "sample_stocks": SAMPLE_STOCKS,
        "windows": {"factor_start": "2012-01-01", "factor_end": "2018-12-31", "daily_start": "2014-12-01", "daily_end": "2018-12-31", "holdout_start": "2022-01-04"},
        "started_at": started_at,
        "ended_at": ended_at,
        "elapsed_s": round(time.monotonic() - t0, 4),
        "lease_identity": {"entry": context.identity.entry, "pid": context.identity.pid, "instance_id": context.identity.instance_id},
        "lease_acquired": acquired,
        "lease_released": release_info is not None,
        "release_result": release_info,
        "reset_session_error": reset_error,
        "release_error": release_error,
        "fatal_error": fatal_error,
        "pre_lease_status": pre_status,
        "post_lease_status": post_status,
        "budget_before": budget_pre,
        "budget_after": budget_post,
        "protocol_actions_delta": {**actions_from_budget, "total": sum(actions_from_budget.values())},
        "logical_queries": {
            "query_adjust_factor": sum(1 for q in query_log if q["interface"] == "query_adjust_factor"),
            "query_history_k_data_plus_raw": sum(1 for q in query_log if q["interface"] == "query_history_k_data_plus"),
            "total": len(query_log),
        },
        "throttle_policy": throttle_cfg if acquired else None,
        "throttle_long_term_safety_note": "默认 uniform 50-888ms 为 #225 已接受默认策略，长期安全性仍待验证（ADR 0019 §6）；未叠加外层 Pacer。",
        "observer_action_count": len(action_log),
        "observer_action_breakdown": {a: sum(1 for x in action_log if x["action"] == a) for a in ("login", "logout", "query", "page")},
        "adjacent_action_gap_s": {"min": min(gaps) if gaps else None, "max": max(gaps) if gaps else None, "mean": round(sum(gaps) / len(gaps), 6) if gaps else None, "n_gaps": len(gaps)},
        "action_log": action_log,
        "query_log": query_log,
        "staging_files": files_meta,
    }
    (staging / "lease_receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in receipt.items() if k not in ("action_log",)}, ensure_ascii=False, indent=2))
    return 0 if receipt["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
