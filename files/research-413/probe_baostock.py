#!/usr/bin/env python3
"""#413 controlled baostock small-lease probe (user-approved, <=200 protocol actions).

ONE lease lifecycle: acquire -> use_lease_context + BaostockApi singleton -> finally
BaostockApi.reset_instance() (logout) then lease.release(). Never force, never retry
acquire on baostock_locked. All queried dates < 20220104 (Holdout hard guard).
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from staging_common import (  # noqa: E402
    HoldoutViolation,
    StagingStore,
    assert_non_holdout_ymd,
    atomic_write_json,
    iso_date,
    now_iso,
)

DAILY_DATES = ["20101222", "20150608", "20150707", "20170614", "20190107", "20211231"]
ADJ_DATES = ["20170614", "20180712", "20190107"]
# 3 delisted A-share samples (0 rows in stock_daily_qfq, verified read-only):
# (bs_code, stock_code, name, delist/last_trade reference from #411)
DELISTED_STOCKS = [
    ("sz.000018", "000018", "神城A退", "2020-01-06"),
    ("sh.600069", "600069", "退市银鸽", "2020-08-27"),
    ("sz.000024", "000024", "招商地产", "2015-12-29"),
]
RAW14_FIELDS = (
    "date,code,open,high,low,close,preclose,volume,amount,adjustflag,"
    "turn,tradestatus,pctChg,isST"
)


def is_hs_a_code(bs_code: str) -> bool:
    return bs_code.startswith(("sh.60", "sh.68", "sz.00", "sz.30"))


def fnum(v: Any) -> float | None:
    try:
        s = str(v).strip()
        if not s:
            return None
        return float(s)
    except (TypeError, ValueError):
        return None


def run_probe(staging_dir: Path, worktree: Path, max_actions: int, max_runtime_s: float, ref415_dir: Path, reuse_shards: bool = False, budget_baseline_total: int | None = None) -> dict:
    sys.path.insert(0, str(worktree / "src"))
    from qstock_core.runtime.baostock_api import BaostockApi
    from qstock_core.runtime.baostock_breaker import ConnectionFailureBreaker
    from qstock_core.runtime.baostock_errors import (
        BaostockBlacklisted,
        BaostockBudgetExhausted,
        BaostockError,
        BaostockLoginLimit,
        BaostockLocked,
        BaostockTimeout,
    )
    from qstock_core.runtime.baostock_lease import (
        BaostockBudget,
        BaostockLease,
        LeaseContext,
        use_lease_context,
    )

    t_start = time.monotonic()
    budget_shared = BaostockBudget()
    lease_pre = BaostockLease().status()
    if lease_pre["lock_present"] or lease_pre["leased"]:
        out = {"ok": False, "error_kind": "baostock_locked", "lease_pre": lease_pre, "checked_at": now_iso()}
        atomic_write_json(staging_dir / "probe_baostock_receipt.json", out)
        return out

    store = StagingStore(
        staging_dir,
        artifact_name="research413_baostock_controlled_probe",
        window_start="20101201",
        window_end="20211231",
        source_params={
            "daily_dates": DAILY_DATES,
            "adj_dates": ADJ_DATES,
            "delisted_codes": [c for _, c, _, _ in DELISTED_STOCKS],
            "raw14_fields": RAW14_FIELDS,
        },
    )

    context = LeaseContext.create("cli", "research-413 controlled small-lease probe (1 lease)")
    lease = BaostockLease(identity=context.identity)
    action_log: list[dict] = []
    query_log: list[dict] = []
    breaker = ConnectionFailureBreaker(threshold=3)
    fatal_notes: list[str] = []
    stop_reason: str | None = None

    def observer(action: str, wait: float) -> None:
        action_log.append({"ts": now_iso(), "action": action, "wait_s": round(float(wait), 4)})

    def budget_total() -> int:
        return int(budget_shared.snapshot()["total"])

    actual_budget_at_start = budget_total()
    start_budget = int(budget_baseline_total) if budget_baseline_total is not None else actual_budget_at_start
    acquired = False
    release_info = None
    reset_err = None
    release_err = None

    def guard() -> None:
        if time.monotonic() - t_start > max_runtime_s:
            raise TimeoutError(f"probe runtime cap {max_runtime_s}s exceeded")
        used = budget_total() - start_budget
        # Reserve headroom (12 actions) for logout/retries inside in-flight requests.
        if used >= max_actions - 12:
            raise BaostockBudgetExhausted(budget_shared.snapshot(), note=f"probe cap {max_actions} guard")

    def call_probe(name: str, fn, save_key: str | None = None, date_cols=("date",)) -> dict[str, Any]:
        nonlocal stop_reason
        if stop_reason is not None:
            return {"name": name, "skipped": True, "reason": stop_reason}
        try:
            guard()
        except Exception as exc:  # noqa: BLE001
            stop_reason = f"guard_stop: {type(exc).__name__}: {exc}"
            return {"name": name, "skipped": True, "reason": stop_reason}
        rec: dict[str, Any] = {"name": name, "started_at": now_iso(), "budget_total_before": budget_total()}
        tq = time.monotonic()
        try:
            res = fn()
            breaker.response()
            rec.update(
                ok=True,
                rows=len(res.rows),
                pages=int(res.pages),
                fields=list(res.fields),
                elapsed_s=round(time.monotonic() - tq, 4),
                ended_at=now_iso(),
                budget_total_after=budget_total(),
            )
            if save_key is not None:
                shard = store.put_csv_shard(save_key, f"{save_key}.csv", list(res.fields), list(res.rows), date_columns=date_cols)
                rec["shard"] = shard
            rec["_fields"] = list(res.fields)
            rec["_rows"] = list(res.rows)
        except (BaostockBlacklisted, BaostockLoginLimit) as exc:
            rec.update(ok=False, fatal=True, error=f"{type(exc).__name__}: {exc}", ended_at=now_iso())
            query_log.append({k: v for k, v in rec.items() if not k.startswith("_")})
            stop_reason = f"fatal_baostock: {type(exc).__name__}"
            raise
        except BaostockError as exc:
            # Budget cap / transient / timeout: do not hammer; stop run on budget/timeout breaker.
            kind = getattr(exc, "error_kind", None) or type(exc).__name__
            rec.update(ok=False, error=f"{type(exc).__name__}: {exc}", error_kind=str(kind), ended_at=now_iso())
            if isinstance(exc, BaostockBudgetExhausted):
                stop_reason = f"budget_stop: {exc}"
            elif isinstance(exc, BaostockTimeout) or getattr(exc, "retryable", False):
                breaker.fail()
                if breaker.tripped:
                    stop_reason = "circuit_breaker_3_consecutive_failures"
            query_log.append({k: v for k, v in rec.items() if not k.startswith("_")})
            return rec
        except Exception as exc:  # noqa: BLE001
            rec.update(ok=False, error=f"{type(exc).__name__}: {exc}", ended_at=now_iso())
            query_log.append({k: v for k, v in rec.items() if not k.startswith("_")})
            return rec
        query_log.append({k: v for k, v in rec.items() if not k.startswith("_")})
        return rec

    results: dict[str, Any] = {}

    prior_receipt_path = staging_dir / "probe_baostock_results.json"
    prior_receipt = json.loads(prior_receipt_path.read_text(encoding="utf-8")) if prior_receipt_path.exists() else None
    try:
        lease.acquire(owner="research-413-probe", reason="#413 user-authorized controlled small lease <=200 protocol actions", command=context.command)
        acquired = True
        context.auto_acquired = True
        with use_lease_context(context):
            api = BaostockApi.get(action_observer=observer)
            throttle_cfg = api._throttle_policy.to_dict()

            # 1) stock_basic all (incl status=0 delisted)
            r_basic = None
            if reuse_shards and store.has_valid_shard("bs_stock_basic_all") and prior_receipt:
                prior_q = next((q for q in prior_receipt.get("query_log", []) if q.get("name") == "stock_basic_all" and q.get("ok")), None)
                with (staging_dir / "bs_stock_basic_all.csv").open(encoding="utf-8") as f:
                    rd = list(csv.reader(f))
                fields_csv, rows_csv = rd[0], rd[1:]
                r_basic = {"ok": True, "rows": len(rows_csv), "pages": (prior_q or {}).get("pages"), "fields": fields_csv, "reused_from_prior_shard": True, "elapsed_s": (prior_q or {}).get("elapsed_s"), "_fields": fields_csv, "_rows": rows_csv}
            else:
                r_basic = call_probe("stock_basic_all", lambda: api.fetch_stock_list(), "bs_stock_basic_all", date_cols=())
            if r_basic.get("ok"):
                fields, rows = r_basic["_fields"], r_basic["_rows"]
                idx = {k: i for i, k in enumerate(fields)}
                a_rows = [
                    r for r in rows
                    if str(r[idx.get("type", 0)]) == "1" and is_hs_a_code(str(r[idx["code"]]))
                ]
                store.put_csv_shard("bs_a_share_basic_filtered", "bs_a_share_basic_filtered.csv", fields, a_rows, date_columns=())
                type_counts = dict(Counter(str(r[idx["type"]]) for r in rows))
                status_counts_a = dict(Counter(str(r[idx["status"]]) for r in a_rows))
                # Cross-check official delisted 341 list from #411 if available locally in scratch
                official_overlap = None
                delist_json = Path("/Users/noasasme/.pi-desktop/scratch/7b19f8bb-3a39-4729-9f83-c058762e8bcf/delist411.json")
                if delist_json.exists():
                    dj = json.loads(delist_json.read_text(encoding="utf-8"))["official_delisted_a_341"]
                    by_6 = {str(r[idx["code"]])[-6:]: r for r in a_rows}
                    present = [d for d in dj if d["code"] in by_6]
                    outdate_match = 0
                    for d in present:
                        row0 = by_6[d["code"]]
                        od = str(row0[idx["outDate"]] if idx.get("outDate") is not None else "")
                        if od[:10] == d["delist_date"]:
                            outdate_match += 1
                    official_overlap = {
                        "official_341_count": len(dj),
                        "found_in_baostock_a_basic": len(present),
                        "outdate_equals_official_delist_date_n": outdate_match,
                        "missing_codes_sample": [d["code"] for d in dj if d["code"] not in by_6][:20],
                    }
                results["stock_basic"] = {
                    "total_rows": len(rows),
                    "fields": fields,
                    "type_counts": type_counts,
                    "hs_a_share_count": len(a_rows),
                    "hs_a_status_counts": status_counts_a,
                    "hs_a_delisted_with_ipo_out": sum(
                        1 for r in a_rows if str(r[idx["status"]]) == "0" and str(r[idx.get("outDate", "")] or "")[:4].isdigit()
                    ),
                    "official_delisted_crosscheck": official_overlap,
                    "_a_rows": a_rows,
                    "_idx": idx,
                }

            # Expected active sets from stock_basic (compare both outDate conventions)
            basic_info = results.get("stock_basic")
            # Official delisted map for delisted coverage count per day
            off_delist_by_day = {}
            delist_json = Path("/Users/noasasme/.pi-desktop/scratch/7b19f8bb-3a39-4729-9f83-c058762e8bcf/delist411.json")
            dj_list = json.loads(delist_json.read_text(encoding="utf-8"))["official_delisted_a_341"] if delist_json.exists() else []

            # 2) daily whole-market AStock on 6 dates
            daily_summaries = []
            for d in DAILY_DATES:
                assert_non_holdout_ymd(d)
                r = call_probe(f"astock_daily_{d}", lambda d=d: api.fetch_astock_daily(d), f"bs_astock_daily_{d}", date_cols=("date",))
                if not r.get("ok"):
                    daily_summaries.append({"date": d, "ok": False, "error": r.get("error")})
                    continue
                fields, rows = r["_fields"], r["_rows"]
                fidx = {k: i for i, k in enumerate(fields)}
                codes = [str(row[fidx["code"]]) for row in rows]
                hs_codes = [c for c in codes if is_hs_a_code(c)]
                ts_i = fidx.get("tradestatus")
                st_i = fidx.get("isST")
                adj_i = fidx.get("adjustflag")
                susp_n = sum(1 for row in rows if ts_i is not None and str(row[ts_i]) == "0") if ts_i is not None else None
                st_n = sum(1 for row in rows if st_i is not None and str(row[st_i]) == "1") if st_i is not None else None
                # VWAP containment under assumption amount=yuan, volume=shares
                cont_n, cont_denom = 0, 0
                lo_i, hi_i, v_i, a_i = (fidx.get(k) for k in ("low", "high", "volume", "amount"))
                for row in rows:
                    if None in (lo_i, hi_i, v_i, a_i):
                        break
                    lo, hi, vol, amt = fnum(row[lo_i]), fnum(row[hi_i]), fnum(row[v_i]), fnum(row[a_i])
                    if lo is None or hi is None or not vol or not amt or vol <= 0 or lo <= 0:
                        continue
                    cont_denom += 1
                    vwap = amt / vol
                    if lo * (1 - 1e-5) - 1e-4 <= vwap <= hi * (1 + 1e-5) + 1e-4:
                        cont_n += 1
                # Expected active from baostock stock_basic (ipoDate <= d and (outDate empty or outDate > d))
                exp_count, exp_missing_n, delist_exp, delist_hit = None, None, None, None
                if basic_info:
                    idx_b, a_rows_b = basic_info["_idx"], basic_info["_a_rows"]
                    code_i, ipo_i, out_i = idx_b["code"], idx_b["ipoDate"], idx_b.get("outDate")
                    iso_d = iso_date(d)
                    exp_set = set()
                    for row in a_rows_b:
                        ipo = str(row[ipo_i] or "")[:10]
                        outd = str(row[out_i] or "")[:10] if out_i is not None else ""
                        if ipo and ipo <= iso_d and (not outd or outd > iso_d):
                            exp_set.add(str(row[code_i]))
                    got_set = set(hs_codes)
                    exp_count = len(exp_set)
                    exp_missing_n = len(exp_set - got_set)
                    off_active = [x["code"] for x in dj_list if x["list_date"] <= iso_d and x["last_trade_date"] >= iso_d] if dj_list else []
                    got6 = {c[-6:] for c in got_set}
                    delist_exp = len(off_active)
                    delist_hit = sum(1 for c in off_active if c in got6)
                sample_present = {}
                for bs_c, code6, _, _ in DELISTED_STOCKS:
                    sample_present[bs_c] = bs_c in set(codes)
                d_info = {
                    "date": d,
                    "ok": True,
                    "fields": fields,
                    "adjustflag_counts": dict(Counter(str(row[adj_i]) for row in rows)) if adj_i is not None else None,
                    "rows": len(rows),
                    "distinct_codes": len(set(codes)),
                    "hs_a_prefix_codes": len(set(hs_codes)),
                    "suspended_tradestatus0_rows": susp_n,
                    "isST_1_rows": st_n,
                    "vwap_amount_div_volume_containment_rate": round(cont_n / cont_denom, 6) if cont_denom else None,
                    "vwap_containment_denom": cont_denom,
                    "stock_basic_active_expected_count": exp_count,
                    "stock_basic_active_missing_in_daily_count": exp_missing_n,
                    "official_delisted_active_expected": delist_exp,
                    "official_delisted_present_in_daily": delist_hit,
                    "probe_delisted_samples_present": sample_present,
                }
                daily_summaries.append(d_info)
            results["astock_daily"] = daily_summaries

            # 3) daily adjust factor on 3 dates
            ref519_vals = {}
            if ref415_dir.exists():
                p = ref415_dir / "baostock_factor_sh_600036.csv"
                if p.exists():
                    with p.open(encoding="utf-8") as f:
                        for row in csv.DictReader(f):
                            ref519_vals[row["dividOperateDate"][:10]] = row["foreAdjustFactor"]
            adj_summaries = []
            for d in ADJ_DATES:
                r = call_probe(f"daily_adj_{d}", lambda d=d: api.fetch_daily_adjust_factor(d), f"bs_daily_adj_{d}", date_cols=("dividOperateDate",))
                if not r.get("ok"):
                    adj_summaries.append({"date": d, "ok": False, "error": r.get("error")})
                    continue
                fields, rows = r["_fields"], r["_rows"]
                fidx = {k: i for i, k in enumerate(fields)}
                iso_d = iso_date(d)
                dop_i = fidx.get("dividOperateDate")
                code_i = fidx.get("code")
                fa_i = fidx.get("foreAdjustFactor")
                same_day_n = sum(1 for row in rows if dop_i is not None and str(row[dop_i])[:10] == iso_d) if dop_i is not None else None
                fa_nonempty = sum(1 for row in rows if fa_i is not None and str(row[fa_i]).strip() != "") if fa_i is not None else None
                sh600036 = None
                for row in rows:
                    if code_i is not None and str(row[code_i]) == "sh.600036":
                        sh600036 = dict(zip(fields, row))
                ref_val = ref415_vals_for(ref519_vals, iso_d)
                adj_summaries.append({
                    "date": d,
                    "ok": True,
                    "fields": fields,
                    "rows": len(rows),
                    "distinct_codes": len({str(row[code_i]) for row in rows}) if code_i is not None else None,
                    "rows_dividOperateDate_eq_query_date": same_day_n,
                    "foreAdjustFactor_nonempty_rows": fa_nonempty,
                    "sh600036_row": sh600036,
                    "sh600036_ref415_query_adjust_factor_fore": ref_val,
                    "sh600036_exact_match_ref415": (str(sh600036.get("foreAdjustFactor")) == str(ref_val)) if sh600036 and ref_val else None,
                    "dividOperateDate_min": min((str(row[dop_i]) for row in rows), default=None) if dop_i is not None else None,
                    "dividOperateDate_max": max((str(row[dop_i]) for row in rows), default=None) if dop_i is not None else None,
                })
            results["daily_adjust_factor"] = adj_summaries

            # 4) 3 delisted stocks per-stock raw14 + query_adjust_factor
            delisted_probes = []
            for bs_code, code6, name, last_td in DELISTED_STOCKS:
                start_d = "20101201"
                end_d = (last_td.replace("-", "") if last_td < "2021-12-31" else "20211231")
                assert_non_holdout_ymd(start_d)
                assert_non_holdout_ymd(end_d)
                rr = call_probe(
                    f"delisted_raw14_{bs_code}",
                    lambda bs_code=bs_code, end_d=end_d: api.fetch_daily(bs_code, start_d, end_d, fields=RAW14_FIELDS, adjustflag="3"),
                    f"bs_delisted_raw14_{bs_code.replace('.', '_')}",
                    date_cols=("date",),
                )
                raw_info: dict[str, Any] = {"bs_code": bs_code, "name": name, "last_trade_ref": last_td, "start": start_d, "end": end_d, "ok": rr.get("ok", False)}
                if rr.get("ok"):
                    fields, rows = rr["_fields"], rr["_rows"]
                    fidx = {k: i for i, k in enumerate(fields)}
                    ds = sorted(str(row[fidx["date"]]) for row in rows if row[fidx["date"]])
                    raw_info.update(
                        rows=len(rows),
                        pages=rr["pages"],
                        first_date=ds[0] if ds else None,
                        last_date=ds[-1] if ds else None,
                        tradestatus0_rows=sum(1 for row in rows if str(row[fidx["tradestatus"]]) == "0") if "tradestatus" in fidx else None,
                        isST_nonempty_rows=sum(1 for row in rows if str(row[fidx["isST"]]).strip() != "") if "isST" in fidx else None,
                        isST_1_rows=sum(1 for row in rows if str(row[fidx["isST"]]) == "1") if "isST" in fidx else None,
                        preclose_nonempty_rows=sum(1 for row in rows if str(row[fidx["preclose"]]).strip() != "") if "preclose" in fidx else None,
                    )
                else:
                    raw_info["error"] = rr.get("error")

                rf = call_probe(
                    f"delisted_factor_{bs_code}",
                    lambda bs_code=bs_code, end_d=end_d: api.fetch_qfq_factor_history(bs_code, start_d, end_d),
                    f"bs_delisted_factor_{bs_code.replace('.', '_')}",
                    date_cols=("dividOperateDate",),
                )
                fac_info: dict[str, Any] = {"ok": rf.get("ok", False)}
                if rf.get("ok"):
                    fields, rows = rf["_fields"], rf["_rows"]
                    fidx = {k: i for i, k in enumerate(fields)}
                    dop = sorted(str(row[fidx["dividOperateDate"]]) for row in rows if row[fidx["dividOperateDate"]])
                    fa_vals = [fnum(row[fidx["foreAdjustFactor"]]) for row in rows if fidx.get("foreAdjustFactor") is not None]
                    fa_vals = [v for v in fa_vals if v is not None]
                    fac_info.update(
                        rows=len(rows),
                        pages=rf["pages"],
                        first_div_date=dop[0] if dop else None,
                        last_div_date=dop[-1] if dop else None,
                        foreAdjustFactor_min=min(fa_vals) if fa_vals else None,
                        foreAdjustFactor_max=max(fa_vals) if fa_vals else None,
                    )
                else:
                    fac_info["error"] = rf.get("error")
                delisted_probes.append({"raw14": raw_info, "factor": fac_info})
            results["delisted_per_stock"] = delisted_probes
            results["throttle_policy"] = throttle_cfg
    except BaostockLocked as exc:
        results["lease_acquire_error"] = str(exc)
        stop_reason = "baostock_locked"
    except (BaostockBlacklisted, BaostockLoginLimit, HoldoutViolation) as exc:
        results["fatal_error"] = f"{type(exc).__name__}: {exc}"
        stop_reason = f"fatal: {type(exc).__name__}"
        fatal_notes.append(str(exc))
    except Exception as exc:  # noqa: BLE001
        results["unhandled_error"] = f"{type(exc).__name__}: {exc}"
        import traceback
        results["unhandled_traceback"] = traceback.format_exc()
        stop_reason = f"exception: {type(exc).__name__}"
    finally:
        if acquired:
            try:
                BaostockApi.reset_instance()
            except Exception as exc:  # noqa: BLE001
                reset_err = f"{type(exc).__name__}: {exc}"
            try:
                release_info = lease.release(force=False)
            except Exception as exc:  # noqa: BLE001
                release_err = f"{type(exc).__name__}: {exc}"

    budget_post = budget_shared.snapshot()
    used_actions = int(budget_post["total"]) - int(start_budget)
    lease_post = BaostockLease().status()
    public_results = results
    receipt = {
        "ok": stop_reason is None and release_err is None and lease_post.get("lock_present") is False,
        "prior_run_actions_counted_in_total": (prior_receipt.get("baostock_protocol_actions_used") if (budget_baseline_total is not None and prior_receipt) else 0),
        "started_at": query_log[0]["started_at"] if query_log else now_iso(),
        "finished_at": now_iso(),
        "elapsed_s": round(time.monotonic() - t_start, 3),
        "max_actions_cap": max_actions,
        "baostock_protocol_actions_used": used_actions,
        "budget_pre_total": start_budget,
        "actual_budget_at_this_process_start": actual_budget_at_start,
        "budget_post": budget_post,
        "lease_post_lock_present": lease_post.get("lock_present"),
        "lease_post_leased": lease_post.get("leased"),
        "release_info": release_info,
        "reset_error": reset_err,
        "release_error": release_err,
        "stop_reason": stop_reason,
        "fatal_notes": fatal_notes,
        "query_count_logged": len(query_log),
        "query_log": query_log,
        "action_observer_events": len(action_log),
        "results": public_results,
    }
    # Strip private bulky arrays if any leaked into results
    def clean(obj):
        if isinstance(obj, dict):
            return {k: clean(v) for k, v in obj.items() if not k.startswith("_")}
        if isinstance(obj, list):
            return [clean(v) for v in obj]
        return obj

    receipt = clean(receipt)
    atomic_write_json(staging_dir / "probe_baostock_results.json", receipt)
    return receipt


def ref415_vals_for(mapping: dict[str, str], iso_d: str) -> str | None:
    return mapping.get(iso_d)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--worktree", required=True)
    ap.add_argument("--staging", required=True)
    ap.add_argument("--max-actions", type=int, default=200)
    ap.add_argument("--max-runtime-seconds", type=float, default=900.0)
    ap.add_argument("--ref415-dir", default="/Users/noasasme/.pi-desktop/scratch/41ad31b4-f32c-49c4-8914-36d9c2eb87d5/staging-415")
    ap.add_argument("--reuse-shards", action="store_true")
    ap.add_argument("--budget-baseline-total", type=int, default=None)
    args = ap.parse_args()
    out = run_probe(
        Path(args.staging),
        Path(args.worktree),
        args.max_actions,
        args.max_runtime_seconds,
        Path(args.ref415_dir),
        args.reuse_shards,
        args.budget_baseline_total,
    )
    print(json.dumps({k: out[k] for k in ("ok", "elapsed_s", "baostock_protocol_actions_used", "lease_post_lock_present", "stop_reason")}, ensure_ascii=False))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
