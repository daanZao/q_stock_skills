"""`inspect` 纯只读视图（Spec #459 §6.2.2；零写、不建目录、不加排他写锁）。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..errors import FactorCliError
from . import holdout as holdout_mod
from . import registry as registry_mod
from .runs import resolve_store_root, sha256_file
from .snapshots import load_factor_snapshot

_WARNING_NOTE = "本地文件账本只防并发/误改，不防有磁盘权限者恶意篡改"


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _empty_view(root: Path) -> dict[str, Any]:
    return {
        "status": "ok",
        "command": "inspect",
        "store_root": str(root),
        "approved_default": None,
        "factor_sets": [],
        "factor_snapshots": [],
        "derived_inputs": [],
        "runs_summary": {"total": 0, "succeeded": 0, "failed": 0},
        "disk_usage_bytes": {
            "factor_values": 0, "derived_inputs": 0, "reports": 0,
            "applications": 0, "runs": 0, "total": 0,
        },
        "references": {},
        "holdout": {"holdout_state": "sealed", "holdout_ledger_sha256": None, "event_count": 0},
        "warning_notes": [_WARNING_NOTE],
    }


def inspect_store(
    store_dir: str | Path | None = None,
    *,
    snapshot_id: str | None = None,
    factor_set_id: str | None = None,
    factor_set_version: str | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    root = resolve_store_root(store_dir, for_write=False)
    if not root.exists():
        if snapshot_id is not None or run_id is not None:
            raise FactorCliError("snapshot_not_found", f"store_root 不存在: {root}")
        return _empty_view(root)

    if snapshot_id is not None:
        m = load_factor_snapshot(root, snapshot_id)
        snap_dir = root / "factor_values" / "snapshots" / m["snapshot_id"]
        return {
            "status": "ok",
            "command": "inspect",
            "snapshot": {
                "snapshot_id": m["snapshot_id"],
                "factor_count": len(m["factor_ids"]),
                "row_count": m["row_count"],
                "date_start": m["date_start"],
                "date_end": m["date_end"],
                "factor_ids": m["factor_ids"],
                "materialization_key": m["materialization_key"],
                "partial_test_mode": m.get("partial_test_mode", False),
                "size_bytes": _dir_size_bytes(snap_dir),
                "integrity_ok": True,
                "files_verified": True,
            },
        }

    if run_id is not None:
        rdir = root / "runs" / run_id
        rm_path = rdir / "run_manifest.json"
        rc_path = rdir / "receipt.json"
        if not rm_path.is_file() and not rc_path.is_file():
            raise FactorCliError("snapshot_not_found", f"run_id 不存在: {run_id}")
        rm = json.loads(rm_path.read_text(encoding="utf-8")) if rm_path.is_file() else None
        rc = json.loads(rc_path.read_text(encoding="utf-8")) if rc_path.is_file() else None
        return {
            "status": "ok",
            "command": "inspect",
            "run_id": run_id,
            "run_manifest": rm,
            "receipt": rc,
            "run_status": rc.get("status") if isinstance(rc, dict) else "running",
            "run_manifest_sha256": sha256_file(rm_path) if rm_path.is_file() else None,
        }

    view = _empty_view(root)

    snap_base = root / "factor_values" / "snapshots"
    if snap_base.is_dir():
        for d in sorted(snap_base.iterdir(), key=lambda p: p.name):
            if not d.is_dir() or d.name.startswith("."):
                continue
            mpath = d / "manifest.json"
            if not mpath.is_file():
                continue
            m = json.loads(mpath.read_text(encoding="utf-8"))
            view["factor_snapshots"].append({
                "snapshot_id": m["snapshot_id"],
                "factor_count": len(m.get("factor_ids", [])),
                "row_count": m.get("row_count"),
                "date_start": m.get("date_start"),
                "date_end": m.get("date_end"),
                "size_bytes": _dir_size_bytes(d),
                "materialization_key": m.get("materialization_key"),
            })
            view["references"][m["snapshot_id"]] = {"referenced_by": [], "ref_count": 0}

    fs_base = root / "factor_sets"
    if fs_base.is_dir():
        for fp in sorted(fs_base.rglob("*.json")):
            try:
                m = json.loads(fp.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            fid = m.get("factor_set_id")
            ver = m.get("factor_set_version")
            if factor_set_id is not None and fid != factor_set_id:
                continue
            if factor_set_version is not None and ver != factor_set_version:
                continue
            view["factor_sets"].append({
                "factor_set_id": fid,
                "factor_set_version": ver,
                "approval_status": (m.get("approval") or {}).get("status"),
                "manifest_hash": m.get("manifest_hash"),
                "external_input_status": m.get("external_input_status"),
                "factor_count": len(m.get("factor_ids", [])),
            })

    ptr_path = root / "registry" / "approved_default.json"
    default_hash: Any = None
    if ptr_path.is_file():
        ptr = json.loads(ptr_path.read_text(encoding="utf-8"))
        default_hash = ptr.get("factor_set_manifest_hash") if isinstance(ptr, dict) else None
        verified = False
        resolved_hash: str | None = None
        try:
            info = registry_mod.verify_default_pointer(root, check_files=False)
            resolved_hash = info["manifest"].get("manifest_hash")
            verified = resolved_hash == default_hash and resolved_hash is not None
        except FactorCliError:
            verified = False
        view["approved_default"] = {
            "content": ptr,
            "pointer_sha256": sha256_file(ptr_path),
            "resolved_manifest_hash": resolved_hash,
            "verified": verified,
        }

    ref_index = registry_mod.compute_reference_index(root)
    for row in view["factor_sets"]:
        mh = row.get("manifest_hash")
        row["is_approved_default"] = bool(default_hash is not None and mh == default_hash)
        row["ref_count"] = ref_index.get(mh, {}).get("ref_count", 0) if isinstance(mh, str) else 0
    for mh, info in ref_index.items():
        view["references"][mh] = info

    di_base = root / "derived_inputs"
    if di_base.is_dir():
        view["derived_inputs"] = sorted(p.name for p in di_base.iterdir() if p.is_dir() and not p.name.startswith("."))

    runs_dir = root / "runs"
    r_summary = {"total": 0, "succeeded": 0, "failed": 0}
    if runs_dir.is_dir():
        for rdir in sorted(runs_dir.iterdir(), key=lambda p: p.name):
            if not rdir.is_dir() or rdir.name.startswith("."):
                continue
            r_summary["total"] += 1
            rc_path = rdir / "receipt.json"
            if rc_path.is_file():
                rc = json.loads(rc_path.read_text(encoding="utf-8"))
                st = rc.get("status")
                if st == "succeeded":
                    r_summary["succeeded"] += 1
                elif st == "failed":
                    r_summary["failed"] += 1
    view["runs_summary"] = r_summary

    usage = {
        k: _dir_size_bytes(root / k)
        for k in ("factor_values", "derived_inputs", "reports", "applications", "runs")
    }
    usage["total"] = sum(usage.values())
    view["disk_usage_bytes"] = usage

    ledger = root / "ledgers" / "holdout_ledger.jsonl"
    if ledger.is_file():
        text = ledger.read_text(encoding="utf-8")
        events = [line for line in text.splitlines() if line.strip()]
        decision = holdout_mod.derive_store_holdout_state(root, wants_holdout_metrics=False)
        view["holdout"] = {
            "holdout_state": decision["holdout_state"],
            "holdout_access_mode": decision["holdout_access_mode"],
            "reason_code": decision["reason_code"],
            "holdout_ledger_sha256": sha256_file(ledger),
            "event_count": len(events),
        }
    return view
