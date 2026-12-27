#!/usr/bin/env python3
"""Build #413 formal full non-Holdout panel.npz and FULL INPUT_SNAPSHOT_MANIFEST.

0 upstream requests; PG 0 connections (calendar derived from frozen 2,800 adj_factor shard keys).
Verifies prior store manifests/extra files unchanged since INPUT_SNAPSHOT_MANIFEST.json (0f6f...),
verifies baostock raw shards + explicit optional Tushare fill shards by SHA256, builds panel with
price_common_anchor_date=20211231, partial_test_mode=False, and binds all constituent hashes into
formal input_data_version.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from staging_common import sha256_file, atomic_write_json, now_iso  # noqa: E402
from panel_loader import load_staging_panel_to_npz  # noqa: E402

FROZEN_FORMULA_SET_HASH = "sha256:9c7ff72b8d09c61914092e32750ae2f732138dbcc35fbf0cd5519a8b9eae9682"
HOLDOUT_START_YMD = "20220104"


def canonical_sha256(obj) -> str:
    blob = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(blob).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--staging-root", required=True)
    ap.add_argument("--decision-json", required=True)
    ap.add_argument("--tushare-fill-manifest", default=None)
    ap.add_argument("--verify-raw-only", action="store_true")
    ap.add_argument("--out-npz", default=None)
    ap.add_argument("--manifest-out", default=None)
    args = ap.parse_args()

    R = Path(args.staging_root)
    prior_mp = R / "INPUT_SNAPSHOT_MANIFEST.json"
    prior = json.loads(prior_mp.read_text(encoding="utf-8"))

    store_checks = {}
    for name, info in prior["stores"].items():
        mp_cand = R / name / "manifest.json"
        cur_mp = mp_cand if mp_cand.exists() else Path(info["manifest_path"])
        cur_h = sha256_file(cur_mp)
        store_checks[name] = {"expected": info["manifest_sha256"], "actual": cur_h, "match": cur_h == info["manifest_sha256"]}
    extra_checks = {}
    for name, info in prior["extra_files"].items():
        fp_cand = next(R.glob(f"*/{Path(info['path']).name}"), None)
        cur_h = sha256_file(fp_cand) if fp_cand is not None else None
        extra_checks[name] = {"expected": info["sha256"], "actual": cur_h, "match": cur_h == info["sha256"]}
    assert all(v["match"] for v in store_checks.values()), f"store manifest drift: {store_checks}"
    assert all(v["match"] for v in extra_checks.values()), f"extra file drift: {extra_checks}"

    m_adj = json.loads((R / "tushare_adj_factor" / "manifest.json").read_text(encoding="utf-8"))
    days = sorted(k[11:] for k in m_adj["shards"] if k.startswith("adj_factor_") and len(k) == 19)
    assert len(days) == 2800, f"expected 2800 trading days, got {len(days)}"
    assert days[0] == "20100630" and days[-1] == "20211231"
    assert all(d < HOLDOUT_START_YMD for d in days)

    t0 = time.monotonic()
    raw_mp = R / "baostock_raw_daily" / "manifest.json"
    m_raw = json.loads(raw_mp.read_text(encoding="utf-8"))
    bs_missing = []
    bad_hash = []
    bs_day_to_sha = {}
    for d in days:
        rec = m_raw["shards"].get(f"raw_daily_{d}")
        fp = raw_mp.parent / rec["file"] if rec else None
        if not rec or not fp.exists():
            bs_missing.append(d)
            continue
        actual_h = sha256_file(fp)
        exp_hex = str(rec["sha256"]).replace("sha256:", "")
        if actual_h.replace("sha256:", "") != exp_hex:
            bad_hash.append(d)
            continue
        bs_day_to_sha[d] = f"sha256:{exp_hex}"

    fill_mp = Path(args.tushare_fill_manifest) if args.tushare_fill_manifest else None
    fill_day_to_sha = {}
    if fill_mp is not None:
        m_fill = json.loads(fill_mp.read_text(encoding="utf-8"))
        for d in bs_missing:  # only fill days genuinely missing from verified baostock
            rec = m_fill["shards"].get(f"raw_daily_{d}")
            fp = fill_mp.parent / rec["file"] if rec else None
            if rec and fp.exists():
                actual_h = sha256_file(fp)
                exp_hex = str(rec["sha256"]).replace("sha256:", "")
                if actual_h.replace("sha256:", "") == exp_hex:
                    fill_day_to_sha[d] = f"sha256:{exp_hex}"
                else:
                    bad_hash.append(d)

    uncovered_days = [d for d in days if d not in bs_day_to_sha and d not in fill_day_to_sha]
    bs_root_hash = canonical_sha256([{"day": d, "sha256": bs_day_to_sha[d]} for d in sorted(bs_day_to_sha)])
    fill_root_hash = canonical_sha256([{"day": d, "sha256": fill_day_to_sha[d]} for d in sorted(fill_day_to_sha)]) if fill_day_to_sha else None
    raw_summary = {
        "target_days": 2800,
        "baostock_verified_shards_sha256_ok": len(bs_day_to_sha),
        "tushare_fill_verified_shards_sha256_ok_for_uncovered_days": len(fill_day_to_sha),
        "uncovered_days_count": len(uncovered_days),
        "uncovered_dates_first10": uncovered_days[:10],
        "baostock_missing_dates_min_max": [bs_missing[0], bs_missing[-1]] if bs_missing else None,
        "bad_sha256_count": len(bad_hash),
        "baostock_sorted_shard_set_root_sha256": bs_root_hash,
        "tushare_fill_sorted_shard_set_root_sha256": fill_root_hash,
        "baostock_raw_manifest_file_sha256": sha256_file(raw_mp),
        "tushare_fill_manifest_file_sha256": sha256_file(fill_mp) if fill_mp else None,
        "verify_elapsed_seconds": round(time.monotonic() - t0, 2),
        "upstream_requests_in_this_verification": 0,
        "pg_connections_in_this_verification": 0,
    }
    print(json.dumps({"raw_verify": raw_summary}, ensure_ascii=False), flush=True)
    if args.verify_raw_only:
        atomic_write_json(R / "raw_sha256_verify_latest.json", {"created_at": now_iso(), "raw_verify": raw_summary})
        return 0 if (not uncovered_days and not bad_hash) else 3

    if uncovered_days or bad_hash:
        raise RuntimeError(f"refusing formal panel build: uncovered={len(uncovered_days)} bad_hash={len(bad_hash)}")

    pg_qfq_mp = R / "local_pg" / "stock_daily_qfq_nonholdout_manifest.json"
    pg_qfq_pq = R / "local_pg" / "stock_daily_qfq_nonholdout_20101222_20211231.parquet"
    pg_qfq_mp_hash = sha256_file(pg_qfq_mp)
    pg_qfq_pq_hash = sha256_file(pg_qfq_pq)

    fill_parity_p = fill_mp.parent / "parity_audit.json" if fill_mp else None
    nc_man_p = R / "tushare_namechange" / "manifest.json"
    binding_payload = {
        "schema_version": 1,
        "scope_status": "FORMAL_FULL_191_NONHOLDOUT_COMPLETE_20100630_20211231",
        "raw_source_mix": {
            "baostock_raw_daily_days": len(bs_day_to_sha),
            "tushare_daily_fill_days": len(fill_day_to_sha),
            "tushare_fill_dates_min_max": [min(fill_day_to_sha), max(fill_day_to_sha)] if fill_day_to_sha else None,
            "user_decision_note": "User 2026-12-27: unadjusted daily available from Tushare/fuyao, do not run slow baostock for tail; Tushare daily tail + namechange isST used for uncovered 168 days after 0-diff parity audit on overlap days.",
        },
        "prior_partial_input_data_version": prior["input_data_version"],
        "prior_partial_manifest_file_sha256": sha256_file(prior_mp),
        "prior_constituents": prior["constituents"],
        "prior_extra_files_sha256": {k: v["sha256"] for k, v in prior["extra_files"].items()},
        "baostock_sorted_shard_set_root_sha256": bs_root_hash,
        "tushare_fill_sorted_shard_set_root_sha256": fill_root_hash,
        "tushare_fill_parity_audit_sha256": sha256_file(fill_parity_p) if (fill_parity_p and fill_parity_p.exists()) else None,
        "tushare_namechange_manifest_sha256": sha256_file(nc_man_p) if (fill_day_to_sha and nc_man_p.exists()) else None,
        "local_pg_qfq_nonholdout_manifest_sha256": pg_qfq_mp_hash,
        "local_pg_qfq_nonholdout_parquet_sha256": pg_qfq_pq_hash,
        "price_common_anchor_date": "20211231",
        "m_t_choice": "M_A_tushare_adj_factor_daily_user_approved",
        "residual_matrix": "X_industry_39cols",
        "formula_version": "gtja191_v1",
        "op_semantics_version": "ops_v1",
        "formula_set_hash": FROZEN_FORMULA_SET_HASH,
        "alpha191_decision_json_sha256": sha256_file(Path(args.decision_json)),
    }
    input_data_version = canonical_sha256(binding_payload)

    out_npz = Path(args.out_npz) if args.out_npz else R / "panel_full.npz"
    if out_npz.exists():
        out_npz.unlink()
    load_staging_panel_to_npz(
        R, days, out_npz, allow_partial_for_test=False, price_common_anchor_date="20211231",
        extra_raw_fill_manifest=fill_mp,
    )
    z = np.load(str(out_npz), allow_pickle=False)
    pmeta = json.loads(str(z["panel_meta_json"].item()))
    dates_npz = [str(x) for x in z["dates"]]
    assert dates_npz == days, "npz dates axis != 2800 trading days"
    assert max(dates_npz) < HOLDOUT_START_YMD
    assert pmeta.get("partial_test_mode") is False, f"formal panel flagged partial: {pmeta}"
    assert pmeta.get("price_common_anchor_date_actual") == "20211231"
    assert pmeta.get("raw_source_day_counts", {}).get("tushare_daily_fill") == len(fill_day_to_sha)
    panel_npz_sha = sha256_file(out_npz)

    full_manifest = {
        "schema_version": 1,
        "artifact_name": "research413_formal_full_input_snapshot_191_nonholdout",
        "created_at": now_iso(),
        "scope_status": binding_payload["scope_status"],
        "input_data_version": input_data_version,
        "binding_payload": binding_payload,
        "prior_store_manifest_recheck": store_checks,
        "prior_extra_files_recheck": extra_checks,
        "raw_shard_sha256_audit": raw_summary,
        "panel_npz": {
            "path": str(out_npz),
            "sha256": panel_npz_sha,
            "trading_days": len(dates_npz),
            "min_date": min(dates_npz),
            "max_date": max(dates_npz),
            "codes6_n": len(z["codes6"]),
            "panel_meta": pmeta,
        },
        "holdout_guard": {
            "holdout_start": "2022-01-04",
            "max_trade_date_used": max(dates_npz),
            "holdout_rows_in_panel": 0,
            "pg_business_write_rows": 0,
            "pg_ddl_count": 0,
        },
    }
    atomic_write_json(R / "INPUT_SNAPSHOT_MANIFEST_FULL.json", full_manifest)
    if args.manifest_out:
        atomic_write_json(Path(args.manifest_out), full_manifest)
    print(json.dumps({"ok": True, "input_data_version": input_data_version, "panel_npz_sha256": panel_npz_sha, "codes6_n": full_manifest["panel_npz"]["codes6_n"], "raw_source_day_counts": pmeta.get("raw_source_day_counts")}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
