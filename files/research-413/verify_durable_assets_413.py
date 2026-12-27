#!/usr/bin/env python3
"""Read-only verifier for #413 durable local assets outside session scratch.

Never writes into staging directories; only writes the summary index JSON(s) requested.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from staging_common import sha256_file  # noqa: E402


def canonical_sha256(obj) -> str:
    blob = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(blob).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--durable-root", required=True)
    ap.add_argument("--out-json", action="append", default=[])
    args = ap.parse_args()

    root = Path(args.durable_root)
    R = root / "staging"
    fm = json.loads((R / "INPUT_SNAPSHOT_MANIFEST_FULL.json").read_text(encoding="utf-8"))

    # 1. Core single-file hashes
    npz_p = R / "panel_full.npz"
    npz_sha = sha256_file(npz_p)
    ff_dir = R / "ff3_formal"
    ff_man = json.loads((ff_dir / "ff3_manifest.json").read_text(encoding="utf-8"))
    ff_pq = ff_dir / "ff3_classic_bm_v1_series.parquet"
    ff_pq_sha = sha256_file(ff_pq)
    rf_pq = R / "rf_chinabond_1y" / "rf_china_1y_20100101_20211230_merged.parquet"
    pg_qfq_pq = R / "local_pg" / "stock_daily_qfq_nonholdout_20101222_20211231.parquet"

    # 2. Store & extra file manifests unchanged vs prior partial snapshot
    prior_mp = R / "INPUT_SNAPSHOT_MANIFEST.json"
    prior = json.loads(prior_mp.read_text(encoding="utf-8"))
    store_ok = {name: sha256_file(R / name / "manifest.json") == info["manifest_sha256"] for name, info in prior["stores"].items()}
    extra_ok = {}
    for name, info in prior["extra_files"].items():
        fp = next(R.glob(f"*/{Path(info['path']).name}"), None)
        extra_ok[name] = fp is not None and sha256_file(fp) == info["sha256"]

    # 3. Recompute canonical input_data_version from binding_payload -> must equal recorded formal version
    idv_recomputed = canonical_sha256(fm["binding_payload"])

    # 4. Full SHA256 audit of all 2,800 daily raw inputs (baostock + Tushare fill on uncovered days)
    m_bs = json.loads((R / "baostock_raw_daily" / "manifest.json").read_text(encoding="utf-8"))
    m_fill = json.loads((R / "tushare_raw_daily_fill" / "manifest.json").read_text(encoding="utf-8"))
    m_adj = json.loads((R / "tushare_adj_factor" / "manifest.json").read_text(encoding="utf-8"))
    days = sorted(k[11:] for k in m_adj["shards"] if k.startswith("adj_factor_") and len(k) == 19)
    n_bs_ok = n_fill_ok = 0
    for d in days:
        rec = m_bs["shards"].get(f"raw_daily_{d}")
        if rec and sha256_file(R / "baostock_raw_daily" / rec["file"]) == rec["sha256"]:
            n_bs_ok += 1
            continue
        frec = m_fill["shards"].get(f"raw_daily_{d}")
        if frec and sha256_file(R / "tushare_raw_daily_fill" / frec["file"]) == frec["sha256"]:
            n_fill_ok += 1
    raw_root_hash_recomputed = canonical_sha256([{"day": d, "sha256": m_bs["shards"][f"raw_daily_{d}"]["sha256"]} for d in sorted(days) if f"raw_daily_{d}" in m_bs["shards"]])

    checks = {
        "panel_npz_sha256_matches_formal_manifest": npz_sha == fm["panel_npz"]["sha256"],
        "ff3_parquet_sha256_matches_ff3_manifest": ff_pq_sha == ff_man["series_parquet_sha256"],
        "ff3_ch3_gate_approved": bool(ff_man["ch3_gate"]["approved"]) is True,
        "all_prior_store_manifests_unchanged": all(store_ok.values()),
        "all_prior_extra_files_unchanged": all(extra_ok.values()),
        "input_data_version_canonical_recompute_matches": idv_recomputed == fm["input_data_version"],
        "all_2800_daily_raw_shards_sha256_ok": (n_bs_ok + n_fill_ok == 2800 and n_bs_ok == fm["raw_shard_sha256_audit"]["baostock_verified_shards_sha256_ok"]),
        "baostock_raw_root_hash_matches": raw_root_hash_recomputed == fm["binding_payload"]["baostock_sorted_shard_set_root_sha256"],
        "results_repo_copy_present": (root / "staging" / "formal_analysis_out" / "metrics.json").exists(),
    }
    # Formal results repo copy also committed in git; verify formal_analysis_out metrics hash equals repo results metrics if repo arg given

    index = {
        "artifact_name": "issue413_durable_asset_index",
        "purpose": "Persist #413 formal staging, panel.npz, FF3, raw/derived inputs and receipts outside ephemeral session scratch (moved via atomic rename, SHA256 re-verified after move).",
        "durable_root": str(root),
        "staging_root": str(R),
        "supersedes_ephemeral_scratch_path": "/Users/noasasme/.pi-desktop/scratch/7b19f8bb-3a39-4729-9f83-c058762e8bcf/staging-413-full (ephemeral, moved away; manifests retain build-time path strings as immutable audit records while relative rec['file'] paths remain valid under durable staging_root)",
        "research_branch": "research/413-alpha191-real-panel",
        "formal_report_and_results_commit_sha": "9d832a1b084193c6d88ac25decc554adf8304c65",
        "input_data_version": fm["input_data_version"],
        "key_files": {
            "formal_panel_npz": {"path": str(npz_p), "sha256": npz_sha, "bytes": npz_p.stat().st_size},
            "formal_input_snapshot_manifest": {"path": str(R / "INPUT_SNAPSHOT_MANIFEST_FULL.json"), "sha256": sha256_file(R / "INPUT_SNAPSHOT_MANIFEST_FULL.json")},
            "formal_ff3_parquet": {"path": str(ff_pq), "sha256": ff_pq_sha},
            "formal_ff3_manifest": {"path": str(ff_dir / "ff3_manifest.json"), "sha256": sha256_file(ff_dir / "ff3_manifest.json")},
            "rf_merged_parquet": {"path": str(rf_pq), "sha256": sha256_file(rf_pq)},
            "local_pg_qfq_nonholdout_parquet": {"path": str(pg_qfq_pq), "sha256": sha256_file(pg_qfq_pq)},
            "baostock_raw_manifest": {"path": str(R / "baostock_raw_daily" / "manifest.json"), "sha256": sha256_file(R / "baostock_raw_daily" / "manifest.json")},
            "tushare_fill_manifest": {"path": str(R / "tushare_raw_daily_fill" / "manifest.json"), "sha256": sha256_file(R / "tushare_raw_daily_fill" / "manifest.json")},
            "tushare_namechange_manifest": {"path": str(R / "tushare_namechange" / "manifest.json"), "sha256": sha256_file(R / "tushare_namechange" / "manifest.json")},
        },
        "raw_source_counts": {"baostock_raw_daily_days": n_bs_ok, "tushare_daily_fill_days": n_fill_ok, "total_days": len(days)},
        "checks": checks,
        "all_checks_passed": all(checks.values()),
        "reproduce_load_snippet": (
            "sys.path.insert(0, '<repo>/files/research-413'); from panel_loader import load_staging_panel_to_npz; "
            f"np.load('{npz_p}')  # or load_staging_panel_to_npz(Path('{R}'), days, out, allow_partial_for_test=False, price_common_anchor_date='20211231', extra_raw_fill_manifest=Path('{R}/tushare_raw_daily_fill/manifest.json'))"
        ),
        "environment_note": "Use Python 3.12 venv with pinned packages in requirements-research-413.txt (main repo .venv lacks pyarrow/scipy; venv-413 in session scratch is ephemeral).",
    }
    for out in args.out_json:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"all_checks_passed": index["all_checks_passed"], "checks": checks, "key_file_hashes": {k: v["sha256"] for k, v in index["key_files"].items()}}, ensure_ascii=False, indent=2))
    return 0 if index["all_checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
