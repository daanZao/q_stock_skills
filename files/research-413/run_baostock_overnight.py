#!/usr/bin/env python3
"""#413 overnight baostock raw_daily staging runner (user-authorized to a hard wall stop).

Outer loop of <=1h lease batches calling run_baostock_daily_shards with hard_stop_epoch.
Stops acquiring new leases once remaining time to hard_stop_epoch < lease_margin_s (240s).
Enforces a night-total protocol action cap (default 15,000, far below 45k daily warning).
Never forces a lock, never overlaps morning/close cron windows (checked per batch).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from staging_common import StagingStore, atomic_write_json, now_iso  # noqa: E402
from staging_fetchers import run_baostock_daily_shards  # noqa: E402

CHINA_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")


def compute_batch_runtime_s(now_ts: float, hard_stop_epoch: float, max_batch_s: float, margin_s: float) -> float | None:
    remaining = hard_stop_epoch - now_ts
    if remaining <= margin_s:
        return None
    return min(max_batch_s, remaining - margin_s)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--worktree-src", required=True)
    ap.add_argument("--staging-root", required=True)
    ap.add_argument("--pg-dsn", default="postgresql://localhost/qstock_prod")
    ap.add_argument("--hard-stop-iso", required=True, help="e.g. 2026-12-27T06:50:00+08:00")
    ap.add_argument("--max-batch-seconds", type=float, default=3600.0)
    ap.add_argument("--lease-margin-seconds", type=float, default=240.0)
    ap.add_argument("--night-action-cap", type=int, default=15000)
    args = ap.parse_args()

    import psycopg2

    hard_stop_epoch = datetime.fromisoformat(args.hard_stop_iso).timestamp()
    conn = psycopg2.connect(args.pg_dsn)
    try:
        conn.set_session(readonly=True)
        cur = conn.cursor()
        cur.execute(
            "SELECT trade_date FROM index_daily WHERE index_code='000905' "
            "AND trade_date BETWEEN '20100630' AND '20211231' AND trade_date < '20220104' ORDER BY 1"
        )
        days = [r[0] for r in cur.fetchall()]
    finally:
        conn.close()
    assert len(days) == 2800, f"expected 2800 trading days, got {len(days)}"

    store = StagingStore(
        Path(args.staging_root) / "baostock_raw_daily",
        artifact_name="research413_baostock_raw_daily_astock_20100630_20211231",
        window_start="20100630",
        window_end="20211231",
        source_params={
            "baostock_method": "fetch_astock_daily(query_daily_history_k_AStock)",
            "upstream_adjustflag_expected": "3",
            "store_all_18_fields_as_string": True,
            "role": "raw OHLC/preclose/volume/amount/isST/tradestatus incl delisted and suspended",
        },
    )

    sys.path.insert(0, args.worktree_src)
    from qstock_core.runtime.baostock_lease import BaostockBudget, BaostockLease

    runs_dir = Path(args.staging_root) / "baostock_raw_daily_runs"
    runs_dir.mkdir(parents=True, exist_ok=True)

    budget = BaostockBudget()
    night_start_total = int(budget.snapshot()["total"])
    started_at = now_iso()
    batches = []
    stop_reason = None
    batch_idx = 0

    while True:
        now_ts = time.time()
        batch_s = compute_batch_runtime_s(now_ts, hard_stop_epoch, args.max_batch_seconds, args.lease_margin_seconds)
        if batch_s is None:
            stop_reason = "hard_stop_window_reached"
            break
        # Already complete? Stop without acquiring lease.
        remaining_keys = [f"raw_daily_{d}" for d in days if not store.has_valid_shard(f"raw_daily_{d}")]
        if not remaining_keys:
            stop_reason = "all_2800_days_complete"
            break
        used_night = int(budget.snapshot()["total"]) - night_start_total
        if used_night >= args.night_action_cap:
            stop_reason = "night_protocol_action_cap_reached"
            break
        rem_cap = args.night_action_cap - used_night

        batch_idx += 1
        t_b = time.monotonic()
        res = run_baostock_daily_shards(
            store=store,
            worktree_src=Path(args.worktree_src),
            days=days,
            kind="raw_daily",
            max_runtime_s=batch_s,
            max_protocol_actions=min(8000, rem_cap),
            quiet_window_guard=True,
            hard_stop_epoch=now_ts + batch_s,
        )
        rec = {"batch_idx": batch_idx, "finished_at": now_iso(), "wall_s": round(time.monotonic() - t_b, 2), "result": res}
        atomic_write_json(runs_dir / f"batch_{batch_idx:03d}.json", rec)
        batches.append(rec)

        if res.get("error_kind") == "cron_quiet_window":
            stop_reason = "cron_quiet_window_entered"
            break
        if res.get("error_kind") == "baostock_locked":
            stop_reason = "baostock_locked_other_session"
            break
        # No-progress / high-failure circuit break for unattended loop (avoid churning budget)
        if res.get("completed_this_run", 0) == 0 and res.get("skipped_resumed", 0) < len(days):
            stop_reason = f"no_progress_batch_stopped:(stop={res.get('stop_reason')},failed={res.get('failed_this_run')})"
            break
        if res.get("failed_this_run", 0) >= 20:
            stop_reason = f"many_day_failures_batch_stopped:failed={res.get('failed_this_run')}"
            break
        if str(res.get("stop_reason") or "").startswith("baostock_error:"):
            stop_reason = res.get("stop_reason")
            break
        if res.get("stop_reason") == "circuit_breaker_3_consecutive_connection_failures":
            stop_reason = "circuit_breaker_tripped"
            break
        if res.get("stop_reason") in ("global_budget_exhausted", "fatal_baostock_blacklist_or_login_limit", "fatal_baostock"):
            stop_reason = res["stop_reason"]
            break
        # Otherwise loop and immediately start next batch (missing shards only) until hard stop window.

    used_night_final = int(budget.snapshot()["total"]) - night_start_total
    done_shards = sum(1 for d in days if store.has_valid_shard(f"raw_daily_{d}"))
    summary = {
        "started_at": started_at,
        "finished_at": now_iso(),
        "hard_stop_iso": args.hard_stop_iso,
        "stop_reason": stop_reason,
        "batches_executed": len(batches),
        "days_target": len(days),
        "days_completed_verified_sha256": done_shards,
        "days_remaining": len(days) - done_shards,
        "night_baostock_protocol_actions_used": used_night_final,
        "night_action_cap": args.night_action_cap,
        "budget_today_total": budget.snapshot()["total"],
        "post_lease_lock_present": BaostockLease().status()["lock_present"],
        "batches": batches,
    }
    atomic_write_json(Path(args.staging_root) / "overnight_baostock_raw_summary.json", summary)
    print(json.dumps({k: v for k, v in summary.items() if k != "batches"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
