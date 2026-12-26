#!/usr/bin/env python3
"""#413 user-approved Tushare + ChinaBond RF staging runner (baostock bulk NOT enabled here).

Stages (each independently resumable via StagingStore SHA256 manifests):
  local_pg      : 0-upstream read-only local PG index_daily + sw_industry_class snapshot
  rf            : ChinaBond 1Y treasury yield annual segments (strictly <1y each, 2010..2021)
  daily_basic   : Tushare daily_basic by trade_date 20100630..20211231 (2,800 trading days)
  adj_factor    : Tushare adj_factor by trade_date 20100630..20211231 (M_A m_t source)
  balancesheet  : Tushare balancesheet per HS-A ts_code, ann window 20100101..20210630

User decisions recorded (2026-12-26):
- Scope: Tushare + RF staging first; baostock bulk later.
- m_t: M_A (Tushare adj_factor daily as #400 m_t implementation-equivalent source).
- Rate limit: user-provided official quota sheet 200 req/min (docs.qq.com link in
  staging_fetchers.py); runner default min_interval_s=0.35s (~171/min).
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from staging_common import StagingStore, assert_non_holdout_ymd, atomic_write_json, now_iso  # noqa: E402
from staging_fetchers import (  # noqa: E402
    TushareHttpClient,
    export_local_pg_nonholdout_snapshot,
    run_chinabond_rf_segments,
    run_tushare_adj_factor_shards,
    run_tushare_daily_basic_shards,
    run_tushare_balancesheet_shards,
)


def is_hs_a_ts_code(ts_code: str) -> bool:
    if not ts_code.endswith((".SH", ".SZ")):
        return False
    c6 = ts_code[:6]
    return c6.startswith(("60", "68")) if ts_code.endswith(".SH") else c6.startswith(("00", "30"))


def pg_trading_days(pg_dsn: str, start: str, end: str) -> list[str]:
    import psycopg2

    assert_non_holdout_ymd(start)
    assert_non_holdout_ymd(end)
    conn = psycopg2.connect(pg_dsn)
    try:
        conn.set_session(readonly=True, isolation_level="READ COMMITTED")
        cur = conn.cursor()
        cur.execute(
            "SELECT trade_date FROM index_daily WHERE index_code='000905' "
            "AND trade_date BETWEEN %s AND %s AND trade_date < '20220104' ORDER BY 1",
            (start, end),
        )
        return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def stock_basic_candidates(csv_path: Path) -> list[str]:
    out = set()
    with csv_path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            ipo = str(r.get("ipoDate") or "")[:10]
            if not ipo or ipo > "2021-12-31":
                continue
            bs_code = r["code"]
            ts = bs_code[-6:] + (".SH" if bs_code.startswith("sh.") else ".SZ")
            if is_hs_a_ts_code(ts):
                out.add(ts)
    return sorted(out)


def daily_basic_union_ts_codes(store: StagingStore) -> set[str]:
    import pyarrow.parquet as pq

    codes = set()
    for key, rec in store.manifest["shards"].items():
        if not key.startswith("daily_basic_"):
            continue
        p = store.root / rec["file"]
        if not p.exists():
            continue
        t = pq.read_table(str(p), columns=["ts_code"])
        for v in t.column("ts_code").to_pylist():
            if v and is_hs_a_ts_code(str(v)):
                codes.add(str(v))
    return codes


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", required=True, choices=["local_pg", "rf", "daily_basic", "adj_factor", "balancesheet", "smoke"])
    ap.add_argument("--root", required=True, help="Staging root directory (outside git or ignored)")
    ap.add_argument("--env-file", default="/Users/noasasme/Documents/workspace/project_q_stock/q_stock_skills/.env")
    ap.add_argument("--pg-dsn", default="postgresql://localhost/qstock_prod")
    ap.add_argument("--stock-basic-csv", default="")
    ap.add_argument("--reuse-rf-html", default="")
    ap.add_argument("--min-interval-s", type=float, default=0.35)
    ap.add_argument("--max-runtime-s", type=float, default=18000.0)
    ap.add_argument("--max-requests-per-run", type=int, default=20000)
    ap.add_argument("--days-limit", type=int, default=None, help="Smoke only: limit first N days")
    ap.add_argument("--codes-limit", type=int, default=None, help="Smoke only: limit first N codes")
    ap.add_argument("--code-start-index", type=int, default=0, help="Slice start offset into sorted target codes")
    ap.add_argument("--max-codes-this-run", type=int, default=None, help="Optional cap on NEW codes attempted this run")
    args = ap.parse_args()

    root = Path(args.root)
    root.mkdir(parents=True, exist_ok=True)
    stage = args.stage
    summary: dict = {"stage": stage, "started_at": now_iso(), "user_m_t_choice": "M_A_tushare_adj_factor"}

    if stage == "local_pg":
        store = StagingStore(
            root / "local_pg",
            artifact_name="research413_local_pg_nonholdout_ref",
            window_start="20050101",
            window_end="20211231",
            source_params={"indexes": ["000905", "000001", "000300"], "sw_effective_max": "20211231"},
        )
        info = export_local_pg_nonholdout_snapshot(store, args.pg_dsn)
        summary.update(ok=True, info=info, store_manifest_sha=store.manifest["shards"])
        atomic_write_json(root / "receipt_local_pg.json", {k: v for k, v in summary.items() if k != "store_manifest_sha"})

    elif stage == "rf":
        segs = [(f"{y}0101", f"{y}1230") for y in range(2010, 2022)]
        store = StagingStore(
            root / "rf_chinabond_1y",
            artifact_name="research413_chinabond_1y_treasury_rf",
            window_start="20100101",
            window_end="20211230",
            source_params={"segments": segs, "curve_name": "中债国债收益率曲线", "column": "1年", "unit": "percent_per_annum"},
        )
        reuse = {}
        if args.reuse_rf_html:
            reuse["20100101_20101230"] = Path(args.reuse_rf_html)
        res = run_chinabond_rf_segments(store=store, segments=segs, reuse_html=reuse, timeout_s=90.0, min_interval_s=2.5, max_retries_per_segment=1)
        summary.update(ok=(res["segments_failed"] == 0), rf=res)
        atomic_write_json(root / "receipt_rf.json", summary)

    elif stage in ("daily_basic", "adj_factor", "smoke"):
        days = pg_trading_days(args.pg_dsn, "20100630", "20211231")
        if args.days_limit is not None:
            days = days[: args.days_limit]
        client = TushareHttpClient(
            env_path=Path(args.env_file),
            state_dir=root / "_state",
            min_interval_s=args.min_interval_s,
            max_requests_per_run=args.max_requests_per_run,
            daily_cap=30000,
        )
        if stage == "daily_basic":
            store = StagingStore(
                root / "tushare_daily_basic",
                artifact_name="research413_tushare_daily_basic_20100630_20211231",
                window_start="20100630",
                window_end="20211231",
                source_params={"api_name": "daily_basic", "fields": "ts_code,trade_date,close,total_mv,total_share", "unit_note": "total_mv=万元, close=元"},
            )
            res = run_tushare_daily_basic_shards(client=client, store=store, days=days, max_runtime_s=args.max_runtime_s)
        else:
            # smoke tests adj_factor first N days
            store = StagingStore(
                root / "tushare_adj_factor_smoke" if stage == "smoke" else root / "tushare_adj_factor",
                artifact_name="research413_tushare_adj_factor_smoke" if stage == "smoke" else "research413_tushare_adj_factor_20100630_20211231",
                window_start="20100630",
                window_end="20211231",
                source_params={"api_name": "adj_factor", "fields": "ts_code,trade_date,adj_factor", "role": "m_t M_A"},
            )
            res = run_tushare_adj_factor_shards(client=client, store=store, days=days, max_runtime_s=args.max_runtime_s)
        summary.update(
            ok=(res["stop_reason"] is None and res["failed_this_run"] == 0 and res["completed_this_run"] + res["skipped_resumed"] == len(days)),
            trading_days_target=len(days),
            min_interval_s_target=args.min_interval_s,
            min_start_interval_actual_s=min((r["start_interval_s"] for r in client.log if r["start_interval_s"] is not None), default=None),
            result=res,
        )
        fname = f"receipt_{stage}" + (f"_limit{args.days_limit}" if args.days_limit else "") + ".json"
        atomic_write_json(root / fname, summary)

    elif stage == "balancesheet":
        db_store = StagingStore(
            root / "tushare_daily_basic",
            artifact_name="research413_tushare_daily_basic_20100630_20211231",
            window_start="20100630",
            window_end="20211231",
            source_params={"api_name": "daily_basic", "fields": "ts_code,trade_date,close,total_mv,total_share", "unit_note": "total_mv=万元, close=元"},
        )
        targets = set(daily_basic_union_ts_codes(db_store))
        sb_count = 0
        if args.stock_basic_csv:
            sb = stock_basic_candidates(Path(args.stock_basic_csv))
            sb_count = len(sb)
            targets.update(sb)
        codes_all = sorted(targets)
        # Preflight manifest recording exact universe source counts
        atomic_write_json(root / "balancesheet_target_universe.json", {
            "generated_at": now_iso(),
            "daily_basic_union_hs_a_codes": len(daily_basic_union_ts_codes(db_store)),
            "stock_basic_candidate_hs_a_codes": sb_count,
            "union_target_codes_count": len(codes_all),
            "window_announcement_start": "20100101",
            "window_announcement_end": "20210630",
        })
        codes = codes_all[args.code_start_index:]
        if args.codes_limit is not None:
            codes = codes[: args.codes_limit]
        if args.max_codes_this_run is not None:
            # Slice code list to a bounded batch size (resume uses code_start_index or skip-valid)
            codes = codes[: args.max_codes_this_run]
        client = TushareHttpClient(
            env_path=Path(args.env_file),
            state_dir=root / "_state",
            min_interval_s=args.min_interval_s,
            max_requests_per_run=args.max_requests_per_run,
            daily_cap=30000,
        )
        store = StagingStore(
            root / "tushare_balancesheet",
            artifact_name="research413_tushare_balancesheet_ann20100101_20210630",
            window_start="20100101",
            window_end="20210630",
            source_params={"api_name": "balancesheet", "window_start_param": "20100101", "window_end_param": "20210630", "fields_version": "BE_common_v1"},
        )
        from staging_fetchers import BS_BALANCESHEET_FIELDS, fetch_balancesheet_untruncated, TushareRateOrDailyLimit, TushareConfigError
        import time

        t0 = time.monotonic()
        completed = skipped = failed = 0
        stop_reason = None
        attempted_new = 0
        for code in codes:
            key = f"bs_{code.replace('.', '_')}"
            if store.has_valid_shard(key):
                skipped += 1
                continue
            if time.monotonic() - t0 >= args.max_runtime_s:
                stop_reason = "runtime_cap_reached"
                break
            attempted_new += 1
            try:
                rows, stats = fetch_balancesheet_untruncated(client, code, "20100101", "20210630", BS_BALANCESHEET_FIELDS)
                store.put_parquet_shard(
                    key,
                    f"balancesheet/{code.replace('.', '_')}.parquet",
                    rows,
                    columns=BS_BALANCESHEET_FIELDS.split(","),
                    date_columns=("f_ann_date",),
                )
                store.manifest["shards"][key]["fetch_stats"] = stats
                if "stock_failures" in store.manifest and code in store.manifest["stock_failures"]:
                    del store.manifest["stock_failures"][code]
                store._save()
                completed += 1
            except (TushareRateOrDailyLimit, TushareConfigError) as exc:
                stop_reason = f"{type(exc).__name__}: {exc}"
                break
            except Exception as exc:  # noqa: BLE001
                failed += 1
                store.manifest.setdefault("stock_failures", {})[code] = f"{type(exc).__name__}: {exc}"
                store._save()
        summary.update(
            ok=(stop_reason is None and failed == 0),
            union_targets_total=len(codes_all),
            selected_codes_in_slice=len(codes),
            completed_this_run=completed,
            skipped_resumed=skipped,
            failed_this_run=failed,
            total_shards_done=len([k for k in store.manifest["shards"] if store.has_valid_shard(k)]),
            requests_this_run=client.requests_this_run,
            min_start_interval_actual_s=min((r["start_interval_s"] for r in client.log if r["start_interval_s"] is not None), default=None),
            stop_reason=stop_reason,
            elapsed_s=round(time.monotonic() - t0, 2),
        )
        atomic_write_json(root / "receipt_balancesheet_last_run.json", summary)

    print(json.dumps(summary, ensure_ascii=False)[:4000])
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
