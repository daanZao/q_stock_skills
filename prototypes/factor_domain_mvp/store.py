"""THROWAWAY PROTOTYPE (#454) immutable factor value store & run manifests."""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import polars as pl

from .dsl_parser import parse
from .engine import Evaluator, contains_id, macro_expand

ENGINE_VERSION = "prototype_454_engine_v1"
UNIVERSE_RULE_VERSION = "prototype_hs_a_non_st_bj_excl_local_v1"
SHARDS = [
    ("Alpha001_032", 1, 32),
    ("Alpha033_064", 33, 64),
    ("Alpha065_096", 65, 96),
    ("Alpha097_128", 97, 128),
    ("Alpha129_160", 129, 160),
    ("Alpha161_191", 161, 191),
]


def canonical_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def canonical_hash(obj) -> str:
    return "sha256:" + hashlib.sha256(canonical_bytes(obj)).hexdigest()


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def load_formula_spec() -> dict:
    p = Path(__file__).resolve().parent / "data" / "alpha191_errata_decision.json"
    return json.loads(p.read_text(encoding="utf-8"))


def macro_nodes(spec: dict) -> dict:
    raw = spec.get("macro_definitions", {})
    out = {}
    for k, v in raw.items():
        expr = v if isinstance(v, str) else (v.get("expr") or v.get("expression") or v.get("canonical_string"))
        if expr:
            out[k] = parse(expr, False, False)
    return out


def plan_factors(spec: dict, factor_ids: list[str] | None = None, limit_factors: int | None = None) -> tuple[list[dict], list[dict], list[str]]:
    all_f = spec["factors"]
    mnodes = macro_nodes(spec)
    excluded = []
    candidates = []
    for f in all_f:
        ast = parse(f["canonical_string"], False, False)
        reason = None
        if contains_id(ast, "VWAP"):
            reason = "missing_exact_m_t_in_dev_window"
        elif contains_id(ast, "MKT") or contains_id(ast, "SMB") or contains_id(ast, "HML") or f["factor_id"] == "Alpha30":
            reason = "blocked_on_external_input_ff3"
        if reason:
            excluded.append({"factor_id": f["factor_id"], "reason": reason})
            continue
        candidates.append({
            "factor_id": f["factor_id"],
            "num": int(f["num"]),
            "canonical_string": f["canonical_string"],
            "definition_hash": f["definition_hash"],
            "ast": macro_expand(ast, mnodes),
        })
    candidates.sort(key=lambda x: x["num"])
    if factor_ids:
        want = set(factor_ids)
        unknown = want - {f["factor_id"] for f in all_f}
        assert not unknown, f"unknown factor ids: {sorted(unknown)}"
        candidates = [c for c in candidates if c["factor_id"] in want]
    if limit_factors:
        candidates = candidates[:limit_factors]
    comp_set = {c["factor_id"] for c in candidates}
    excl_set = {e["factor_id"] for e in excluded}
    not_in_run = sorted(
        [f["factor_id"] for f in all_f if f["factor_id"] not in comp_set and f["factor_id"] not in excl_set],
        key=lambda x: int(x[5:]),
    )
    excluded.sort(key=lambda x: int(x["factor_id"][5:]))
    return candidates, excluded, not_in_run


def materialize(input_dir: str | Path, store_dir: str | Path, factors_arg: str | None = None, limit_factors: int | None = None) -> dict:
    store = Path(store_dir)
    input_dir = Path(input_dir)
    iman = json.loads((input_dir / "input_manifest.json").read_text(encoding="utf-8"))
    for k, info in iman["files"].items():
        assert sha256_file(input_dir / info["path"]) == info["sha256"], f"input sha256 mismatch: {k}"

    from .panel import InputPanel
    panel = InputPanel(input_dir)
    spec = load_formula_spec()
    fids_req = [x.strip() for x in factors_arg.split(",") if x.strip()] if factors_arg else None
    cands, excluded, not_in_run = plan_factors(spec, fids_req, limit_factors)
    computed_ids = [c["factor_id"] for c in cands]

    mat_spec = {
        "factor_ids": sorted(computed_ids, key=lambda x: int(x[5:])),
        "formula_set_hash": spec["formula_set_hash"],
        "op_semantics_version": spec["op_semantics_version"],
        "input_data_version": iman["input_data_version"],
        "universe_rule_version": UNIVERSE_RULE_VERSION,
        "external_input_binding": {"bench_index_code": "000905"},
        "recursion": {"init_value": 1.0, "anchor_date": "2010-12-22", "prototype_actual_history_start": panel.dates[0]},
        "filter_history_start": panel.dates[0],
        "engine_version": ENGINE_VERSION,
        "smoke_limit": limit_factors,
    }
    mkey = canonical_hash(mat_spec)
    snapshot_id = mkey.split(":", 1)[1][:16]
    snap_root = store / "factor_values"
    final_dir = snap_root / "snapshots" / snapshot_id
    manifest_path = final_dir / "manifest.json"

    if final_dir.exists() and manifest_path.exists():
        old = json.loads(manifest_path.read_text(encoding="utf-8"))
        ok = old.get("materialization_key") == mkey and all(
            sha256_file(final_dir / f["path"]) == f["sha256"] for f in old.get("files", [])
        )
        if ok:
            return {
                "status": "ok",
                "reused": True,
                "snapshot_id": snapshot_id,
                "materialization_key": mkey,
                "snapshot_dir": str(final_dir),
                "computed_count": len(old["factor_ids"]),
            }
        raise RuntimeError(f"snapshot {snapshot_id} exists with drift; refusing overwrite")

    run_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    run_dir = store / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    run_manifest = {
        "schema_version": "prototype_run_manifest/v1",
        "prototype": True,
        "run_id": run_id,
        "kind": "materialize",
        "frozen_at": datetime.now(timezone.utc).isoformat(),
        "input_snapshot_dir": str(input_dir),
        "input_data_version": iman["input_data_version"],
        "input_files": iman["files"],
        "formula_version": spec["formula_version"],
        "formula_set_hash": spec["formula_set_hash"],
        "op_semantics_version": spec["op_semantics_version"],
        "materialization_spec": mat_spec,
        "materialization_key": mkey,
        "universe_stats_from_input": panel.universe_stats,
        "prototype_disclosures": {
            "history_start_actual": panel.dates[0],
            "formal_history_start": "2010-12-22",
            "rank_universe_mask_applied": True,
            "suspended_rule": "tradestatus!=1 行不进 Universe 与 RANK 分母、原值输出 NaN；时序窗口按面板现有 bar 计算",
        },
    }
    (run_dir / "run_manifest.json").write_bytes(canonical_bytes(run_manifest) + b"\n")

    tmp_dir = snap_root / f".tmp-{snapshot_id}-{run_id[:8]}"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True)

    t_start = time.perf_counter()
    ev = Evaluator(panel.base, panel.univ, panel.tradestatus)
    matrices: dict[str, np.ndarray] = {}
    timings = []
    for i, c in enumerate(cands):
        t0 = time.perf_counter()
        mat, _ = ev.eval_factor(c["ast"])
        dt = time.perf_counter() - t0
        timings.append({"factor_id": c["factor_id"], "seconds": round(dt, 3)})
        matrices[c["factor_id"]] = mat
        if (i + 1) % 10 == 0 or i == 0:
            print(f"[materialize] {i+1}/{len(cands)} {c['factor_id']} {dt:.2f}s", flush=True, file=sys.stderr)

    files_meta = []
    years = sorted({d[:4] for d in panel.dates})
    for shard_name, lo, hi in SHARDS:
        cols = [c["factor_id"] for c in cands if lo <= c["num"] <= hi]
        if not cols:
            continue
        shard_rel_dir = Path("values") / f"shard={shard_name}"
        (tmp_dir / shard_rel_dir).mkdir(parents=True, exist_ok=True)
        for yr in years:
            row_mask = np.array([d.startswith(yr) for d in panel.dates]) & panel.present.any(axis=1)
            t_idx = np.flatnonzero(row_mask)
            rr, cc = np.nonzero(panel.present[t_idx])
            t_sel = t_idx[rr]
            s_sel = cc
            data = {
                "trade_date": [panel.dates[t] for t in t_sel],
                "stock_code": [panel.codes[s] for s in s_sel],
            }
            for col in cols:
                data[col] = matrices[col][t_sel, s_sel].astype(np.float64)
            df = pl.DataFrame(data).sort(["trade_date", "stock_code"])
            rel = shard_rel_dir / f"year={yr}.parquet"
            df.write_parquet(tmp_dir / rel, compression="zstd")
            files_meta.append({
                "path": str(rel),
                "sha256": sha256_file(tmp_dir / rel),
                "rows": df.height,
                "min_date": df["trade_date"].min(),
                "max_date": df["trade_date"].max(),
                "factor_columns": cols,
            })

    snap_manifest = {
        "schema_version": "prototype_factor_value_snapshot/v1",
        "prototype": True,
        "snapshot_id": snapshot_id,
        "materialization_key": mkey,
        "materialization_spec": mat_spec,
        "formula_version": spec["formula_version"],
        "formula_set_hash": spec["formula_set_hash"],
        "input_data_version": iman["input_data_version"],
        "run_id": run_id,
        "run_manifest_ref": str(run_dir / "run_manifest.json"),
        "factor_ids": computed_ids,
        "unavailable_factors": excluded,
        "not_in_run_factors": not_in_run,
        "recursion": {
            "init_value": 1.0,
            "formal_anchor_date": "2010-12-22",
            "prototype_actual_anchor_date": panel.dates[0],
            "schedule": "sequential_daily",
        },
        "files": files_meta,
    }
    (tmp_dir / "manifest.json").write_text(json.dumps(snap_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    final_dir.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir.rename(final_dir)

    fs_dir = store / "factor_sets" / "prototype_local_available_v1"
    fs_dir.mkdir(parents=True, exist_ok=True)
    fs = {
        "schema_version": "factor_set_manifest/v1",
        "prototype": True,
        "factor_set_id": "prototype_local_available_v1",
        "factor_set_version": "1.0.0",
        "factor_ids": sorted(computed_ids, key=lambda x: int(x[5:])),
        "excluded_factors": [e["factor_id"] for e in excluded],
        "not_in_run_factors": not_in_run,
        "exclusion_details": excluded,
        "formula_version": spec["formula_version"],
        "formula_set_hash": spec["formula_set_hash"],
        "op_semantics_version": spec["op_semantics_version"],
        "risk_model_version": "prototype_local_4style_v1",
        "style_snapshot_ref": {"mode": "computed_from_same_input_snapshot", "risk_model_version": "prototype_local_4style_v1"},
        "universe_rule_version": UNIVERSE_RULE_VERSION,
        "universe_includes_delisted": False,
        "external_input_status": "partial_prototype_missing_vwap_and_ff3",
        "snapshot_id": snapshot_id,
        "snapshot_manifest_path": str(final_dir / "manifest.json"),
        "approval": {
            "status": "draft",
            "approved_by": None,
            "approved_at": None,
            "approval_note": "PROTOTYPE non-default draft; excludes VWAP factors & Alpha30 due missing local inputs; never report191",
        },
    }
    fs["manifest_hash"] = canonical_hash({k: v for k, v in fs.items() if k not in ("approval", "manifest_hash")})
    fs_path = fs_dir / "1.0.0.json"
    fs_path.write_text(json.dumps(fs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    elapsed = time.perf_counter() - t_start
    receipt = {
        "status": "ok",
        "run_id": run_id,
        "snapshot_id": snapshot_id,
        "elapsed_seconds": round(elapsed, 3),
        "computed_count": len(computed_ids),
        "excluded_count": len(excluded),
        "not_in_run_count": len(not_in_run),
        "mean_factor_seconds": round(sum(x["seconds"] for x in timings) / max(len(timings), 1), 3),
        "slowest_factors": sorted(timings, key=lambda x: -x["seconds"])[:8],
        "snapshot_dir": str(final_dir),
        "factor_set_manifest_path": str(fs_path),
    }
    (run_dir / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    idx_p = store / "runs" / "index.json"
    idx = json.loads(idx_p.read_text()) if idx_p.exists() else {"runs": {}}
    idx["runs"][run_id] = {"kind": "materialize", "status": "ok", "snapshot_id": snapshot_id, "receipt": str(run_dir / "receipt.json")}
    idx_p.write_text(json.dumps(idx, ensure_ascii=False, indent=2) + "\n")

    return {"status": "ok", "reused": False, **receipt}


def resolve_snapshot_dir(store_dir: str | Path, snapshot: str) -> Path:
    p = Path(snapshot)
    if p.is_dir():
        return p
    return Path(store_dir) / "factor_values" / "snapshots" / snapshot


def load_snapshot_matrices(store_dir: str | Path, snapshot_dir: str | Path, factor_ids: list[str]) -> tuple[dict[str, np.ndarray], list[str], list[str]]:
    sman = json.loads((Path(snapshot_dir) / "manifest.json").read_text(encoding="utf-8"))
    for f in sman["files"]:
        p = Path(snapshot_dir) / f["path"]
        if not p.exists() or sha256_file(p) != f["sha256"]:
            raise RuntimeError(f"snapshot file missing or sha mismatch: {p}")
    run_man = json.loads(Path(sman["run_manifest_ref"]).read_text(encoding="utf-8"))
    input_dir = Path(run_man["input_snapshot_dir"])
    daily = pl.read_parquet(input_dir / "daily.parquet", columns=["trade_date", "stock_code"]).sort(["trade_date", "stock_code"])
    dates = sorted(daily["trade_date"].unique().to_list())
    codes = sorted(daily["stock_code"].unique().to_list())
    T, N = len(dates), len(codes)
    didx = {d: i for i, d in enumerate(dates)}
    sidx = {c: i for i, c in enumerate(codes)}
    keys = pl.DataFrame({
        "trade_date": daily["trade_date"].to_list(),
        "stock_code": daily["stock_code"].to_list(),
    })
    flat_index = (np.array([didx[d] for d in keys["trade_date"].to_list()]) * N
                  + np.array([sidx[s] for s in keys["stock_code"].to_list()]))

    # Group year files by identical column set (i.e. fixed shard), concat full shard once, join once, write once.
    groups: dict[tuple, list[dict]] = {}
    for fmeta in sman["files"]:
        cols = [c for c in factor_ids if c in fmeta["factor_columns"]]
        if cols:
            groups.setdefault(tuple(fmeta["factor_columns"]), []).append((fmeta, cols))
    out: dict[str, np.ndarray] = {}
    for _, items in groups.items():
        cols = items[0][1]
        dfs = [pl.read_parquet(Path(snapshot_dir) / fm["path"], columns=["trade_date", "stock_code"] + cols) for fm, _ in items]
        shard_df = pl.concat(dfs).sort(["trade_date", "stock_code"])
        assert shard_df.height == sum(len(d) for d in dfs), "unexpected duplicate keys in snapshot shard"
        j = keys.join(shard_df, on=["trade_date", "stock_code"], how="left", maintain_order="left")
        assert (j["trade_date"].to_numpy() == keys["trade_date"].to_numpy()).all(), "join order drifted from keys"
        for c in cols:
            vals = j[c].to_numpy()
            m = np.full(T * N, np.nan, dtype=np.float64)
            m[flat_index] = vals.astype(np.float64)
            out[c] = m.reshape(T, N)
    missing = [c for c in factor_ids if c not in out]
    assert not missing, f"could not reconstruct factors {missing[:5]}"
    return out, dates, codes
