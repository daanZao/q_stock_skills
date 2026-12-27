#!/usr/bin/env python3
"""Build #413 formal full non-Holdout panel.npz and FULL INPUT_SNAPSHOT_MANIFEST.

0 upstream requests; PG 0 connections (calendar derived from frozen 2,800 daily_basic/adj_factor shard keys).
Verifies prior store manifests/extra files unchanged since INPUT_SNAPSHOT_MANIFEST.json (0f6f...),
verifies all 2,800 baostock raw shards by SHA256, builds panel with price_common_anchor_date=20211231,
partial_test_mode=False, and writes formal input_data_version binding every constituent.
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
    ap.add_argument("--verify-raw-only", action="store_true")
    ap.add_argument("--out-npz", default=None)
    ap.add_argument("--manifest-out", default=None, help="Optional repo path to also write formal manifest JSON")
    args = ap.parse_args()

    R = Path(args.staging_root)
    prior_mp = R / "INPUT_SNAPSHOT_MANIFEST.json"
    prior = json.loads(prior_mp.read_text(encoding="utf-8"))

    # 1. Re-verify all prior store manifests and extra files unchanged
    store_checks = {}
    for name, info in prior["stores"].items():
        cur_h = sha256_file(Path(info["manifest_path"]))
        store_checks[name] = {"expected": info["manifest_sha256"], "actual": cur_h, "match": cur_h == info["manifest_sha256"]}
    extra_checks = {}
    for name, info in prior["extra_files"].items():
        cur_h = sha256_file(Path(info["path"]))
        extra_checks[name] = {"expected": info["sha256"], "actual": cur_h, "match": cur_h == info["sha256"]}
    assert all(v["match"] for v in store_checks.values()), f"store manifest drift: {store_checks}"
    assert all(v["match"] for v in extra_checks.values()), f"extra file drift: {extra_checks}"

    # 2. Trading days from frozen tushare_adj_factor manifest (2800 days, all < Holdout)
    m_adj = json.loads((R / "tushare_adj_factor" / "manifest.json").read_text(encoding="utf-8"))
    days = sorted(k[len("adj_factor_"):] for k in m_adj["shards"] if k.startswith("adj_factor_") and len(k) == len("adj_factor_") + 8)
    assert len(days) == 2800, f"expected 2800 trading days, got {len(days)}"
    assert days[0] == "20100630" and days[-1] == "20211231"
    assert all(d < HOLDOUT_START_YMD for d in days)

    # 3. Verify raw shards SHA256 independently
    t0 = time.monotonic()
    raw_mp = R / "baostock_raw_daily" / "manifest.json"
    m_raw = json.loads(raw_mp.read_text(encoding="utf-8"))
    missing = []
    bad_hash = []
    day_to_sha = {}
    for d in days:
        k = f"raw_daily_{d}"
        rec = m_raw["shards"].get(k)
        if not rec:
            missing.append(d)
            continue
        fp = raw_mp.parent / rec["file"]
        if not fp.exists():
            missing.append(d)
            continue
        actual_h = sha256_file(fp)
        exp_hex = str(rec["sha256"]).replace("sha256:", "")
        if actual_h.replace("sha256:", "") != exp_hex:
            bad_hash.append(d)
            continue
        day_to_sha[d] = f"sha256:{exp_hex}"

    raw_root_hash = canonical_sha256([{"day": d, "sha256": day_to_sha[d]} for d in sorted(day_to_sha)])
    raw_summary = {
        "target_days": 2800,
        "verified_shards_sha256_ok": len(day_to_sha),
        "missing_count": len(missing),
        "missing_dates_first10": missing[:10],
        "bad_sha256_count": len(bad_hash),
        "bad_sha256_dates": bad_hash[:10],
        "baostock_raw_sorted_shard_set_root_sha256": raw_root_hash,
        "baostock_raw_manifest_file_sha256": sha256_file(raw_mp),
        "verify_elapsed_seconds": round(time.monotonic() - t0, 2),
        "upstream_requests_in_this_verification": 0,
        "pg_connections_in_this_verification": 0,
    }
    print(json.dumps({"raw_verify": raw_summary}, ensure_ascii=False), flush=True)
    if args.verify_raw_only:
        atomic_write_json(R / "raw_sha256_verify_latest.json", {"created_at": now_iso(), "raw_verify": raw_summary})
        return 0 if (not missing and not bad_hash) else 3

    if missing or bad_hash:
        raise RuntimeError(f"refusing formal panel build: missing={len(missing)} bad_hash={len(bad_hash)}")

    pg_qfq_mp = R / "local_pg" / "stock_daily_qfq_nonholdout_manifest.json"
    pg_qfq_pq = R / "local_pg" / "stock_daily_qfq_nonholdout_20101222_20211231.parquet"
    assert pg_qfq_mp.exists() and pg_qfq_pq.exists()
    pg_qfq_mp_hash = sha256_file(pg_qfq_mp)
    pg_qfq_pq_hash = sha256_file(pg_qfq_pq)

    binding_payload = {
        "schema_version": 1,
        "scope_status": "FORMAL_FULL_191_NONHOLDOUT_COMPLETE_20100630_20211231",
        "prior_partial_input_data_version": prior["input_data_version"],
        "prior_partial_manifest_file_sha256": sha256_file(prior_mp),
        "prior_constituents": prior["constituents"],
        "prior_extra_files_sha256": {k: v["sha256"] for k, v in prior["extra_files"].items()},
        "baostock_raw_sorted_shard_set_root_sha256": raw_root_hash,
        "baostock_raw_days_verified_sha256": len(day_to_sha),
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
    meta_ret = load_staging_panel_to_npz(
        R, days, out_npz, allow_partial_for_test=False, price_common_anchor_date="20211231"
    )
    z = np.load(str(out_npz), allow_pickle=False)
    pmeta = json.loads(str(z["panel_meta_json"].item()))
    dates_npz = [str(x) for x in z["dates"]]
    assert dates_npz == days, "npz dates axis != 2800 trading days"
    assert max(dates_npz) < HOLDOUT_START_YMD
    assert pmeta.get("partial_test_mode") is False, f"formal panel flagged partial: {pmeta}"
    assert pmeta.get("price_common_anchor_date_actual") == "20211231"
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
    out_mp_path = R / "INPUT_SNAPSHOT_MANIFEST_FULL.json"
    atomic_write_json(out_mp_path, full_manifest)
    if args.manifest_out:
        atomic_write_json(Path(args.manifest_out), full_manifest)
    print(json.dumps({"ok": True, "input_data_version": input_data_version, "panel_npz_sha256": panel_npz_sha, "codes6_n": full_manifest["panel_npz"]["codes6_n"], "adj_locf_cells": pmeta.get("adj_locf_cells")}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
