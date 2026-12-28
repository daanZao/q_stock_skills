"""Factor Set 不可变注册表、审批状态迁移审计与 `approved_default` 原子指针（Spec #459 §4.11 / T5 #467）。

纪律：
- `factor_sets/<factor_set_id>/<version>.json` 注册后 recipe 不可改；同 id+version 不同 `manifest_hash`
  报 `factor_set_version_conflict`；同 recipe 仅审批流可在排他锁内原子迁移 `approval`（`manifest_hash` 不变）。
- `approval_audit.jsonl` append-only、连续 `event_seq`、fsync；`default_pointer_updated` 与
  `approval_status_changed` 均落审计。
- 切换 `approved_default.json` 必须在排他文件锁内完成全门禁复核（check_files + 分段 SHA + Holdout 状态）
  后再原子替换，**绝不自动切换默认指针**。
"""
from __future__ import annotations

import copy
import fcntl
import json
import os
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from qstock_factor.domain import contracts
from qstock_factor.errors import FactorCliError
from qstock_factor.store import holdout, manifests
from qstock_factor.store.runs import resolve_store_root, utc_now_iso, write_json_atomic

APPROVED_STATUSES = frozenset({"draft", "candidate", "approved_default"})
DEFAULT_POINTER_FILENAME = "approved_default.json"
AUDIT_FILENAME = "approval_audit.jsonl"
AUDIT_EVENT_TYPES = frozenset({"approval_status_changed", "default_pointer_updated"})

_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _safe_component(value: str, label: str) -> str:
    if not isinstance(value, str) or not _SAFE_NAME.match(value) or value in (".", ".."):
        raise FactorCliError("manifest_schema_invalid", f"{label} 含非法路径字符: {value!r}")
    return value


def registry_dir(store_root: str | Path) -> Path:
    return Path(store_root) / "registry"


def audit_path(store_root: str | Path) -> Path:
    return registry_dir(store_root) / AUDIT_FILENAME


def default_pointer_path(store_root: str | Path) -> Path:
    return registry_dir(store_root) / DEFAULT_POINTER_FILENAME


def registered_manifest_path(store_root: str | Path, factor_set_id: str, factor_set_version: str) -> Path:
    return Path(store_root) / "factor_sets" / _safe_component(factor_set_id, "factor_set_id") / (
        _safe_component(factor_set_version, "factor_set_version") + ".json"
    )


@contextmanager
def _registry_exclusive_lock(store_root: Path) -> Iterator[None]:
    rdir = registry_dir(store_root)
    rdir.mkdir(parents=True, exist_ok=True)
    lock_path = rdir / ".registry.lock"
    with lock_path.open("a+b") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _read_audit_unlocked(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise FactorCliError("ledger_integrity_error", f"审批审计第 {lineno} 行损坏: {exc}") from exc
        expected = len(rows) + 1
        if not isinstance(row, dict) or row.get("event_seq") != expected:
            raise FactorCliError("ledger_integrity_error", f"审批审计 event_seq 不连续于第 {lineno} 行")
        rows.append(row)
    return rows


def _append_audit_unlocked(
    root: Path,
    *,
    event_type: str,
    timestamp: str,
    actor: str,
    factor_set_id: str,
    factor_set_version: str,
    manifest_hash: str,
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    reason: str | None,
    issue_ref: str | None,
) -> dict[str, Any]:
    if event_type not in AUDIT_EVENT_TYPES:
        raise ValueError(f"非法审计 event_type: {event_type!r}")
    path = audit_path(root)
    existing = _read_audit_unlocked(path)
    row = {
        "event_seq": len(existing) + 1,
        "event_type": event_type,
        "timestamp": timestamp,
        "actor": actor,
        "factor_set_id": factor_set_id,
        "factor_set_version": factor_set_version,
        "factor_set_manifest_hash": manifest_hash,
        "before": dict(before),
        "after": dict(after),
        "reason": reason,
        "issue_ref": issue_ref,
    }
    data = (json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    with path.open("ab") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    return row


def _approval_snapshot(m: Mapping[str, Any]) -> dict[str, Any]:
    ap_raw = m.get("approval")
    ap: Mapping[str, Any] = ap_raw if isinstance(ap_raw, Mapping) else {}
    return {
        "status": ap.get("status"),
        "approved_by": ap.get("approved_by"),
        "approved_at": ap.get("approved_at"),
        "approval_note": ap.get("approval_note"),
    }


def _with_approval(m: Mapping[str, Any], approval: Mapping[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(dict(m))
    out["approval"] = {
        "status": approval.get("status"),
        "approved_by": approval.get("approved_by"),
        "approved_at": approval.get("approved_at"),
        "approval_note": approval.get("approval_note"),
    }
    contracts.refresh_hashes(out)
    return out


def _validate_for_approved_default(root: Path, m: Mapping[str, Any], ref_base_dir: Path) -> None:
    hs = holdout.derive_store_holdout_state(
        root,
        manifest_hash=str(m.get("manifest_hash")),
        research_config_hash=str(m.get("research_config_hash")),
        wants_holdout_metrics=False,
    )
    errs = manifests.validate_factor_set_manifest(
        m,
        ref_base_dir=ref_base_dir,
        check_files=True,
        require_status="approved_default",
        holdout_state=hs,
    )
    if errs:
        raise FactorCliError("approved_default_gate_failed", "approved_default 门禁复核失败: " + "; ".join(errs[:8]))


def register_factor_set(
    store_root: str | Path,
    manifest: Mapping[str, Any] | str | Path,
    *,
    check_files: bool = False,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """注册不可变 Factor Set Manifest（同 recipe 幂等返回，不改写已有文件；recipe 冲突报错）。"""
    del timestamp  # 保留参数兼容；注册不改 approval 时间字段
    root = resolve_store_root(store_root, for_write=True)
    fs_id_hint = manifest.get("factor_set_id") if isinstance(manifest, Mapping) else None
    ver_hint = manifest.get("factor_set_version") if isinstance(manifest, Mapping) else None
    if isinstance(fs_id_hint, str):
        _safe_component(fs_id_hint, "factor_set_id")
    if isinstance(ver_hint, str):
        _safe_component(ver_hint, "factor_set_version")

    ref_base = Path(manifest).resolve().parent if isinstance(manifest, (str, Path)) else None
    pre = manifests.load_manifest(manifest, ref_base_dir=ref_base, check_files=False)
    fs_id = _safe_component(pre["factor_set_id"], "factor_set_id")
    ver = _safe_component(pre["factor_set_version"], "factor_set_version")
    target = registered_manifest_path(root, fs_id, ver)
    base_for_refs = target.parent

    m = manifests.load_manifest(
        pre,
        ref_base_dir=ref_base or base_for_refs,
        check_files=check_files or pre["approval"]["status"] == "approved_default",
        require_status=pre["approval"]["status"],
        holdout_state=(
            holdout.derive_store_holdout_state(
                root, manifest_hash=pre["manifest_hash"], research_config_hash=pre["research_config_hash"]
            )
            if pre["approval"]["status"] == "approved_default" else None
        ),
    )

    with _registry_exclusive_lock(root):
        if target.is_file():
            existing = manifests.load_manifest(target, check_files=False)
            existing_recipe_hash = contracts.compute_manifest_hash(existing)
            if existing_recipe_hash != m["manifest_hash"]:
                raise FactorCliError(
                    "factor_set_version_conflict",
                    f"factor_set {fs_id}@{ver} 已存在不同 recipe（{existing_recipe_hash} != {m['manifest_hash']}），禁止覆盖不可变版本",
                )
            return {
                "path": str(target.resolve()),
                "factor_set_id": fs_id,
                "factor_set_version": ver,
                "manifest_hash": existing["manifest_hash"],
                "created": False,
                "reused": True,
            }
        write_json_atomic(target, m, exclusive=True)
    return {
        "path": str(target.resolve()),
        "factor_set_id": fs_id,
        "factor_set_version": ver,
        "manifest_hash": m["manifest_hash"],
        "created": True,
        "reused": False,
    }


def load_registered_manifest(
    store_root: str | Path,
    factor_set_id: str,
    factor_set_version: str,
    *,
    check_files: bool = False,
) -> dict[str, Any]:
    path = registered_manifest_path(store_root, factor_set_id, factor_set_version)
    return manifests.load_manifest(path, check_files=check_files)


def list_factor_sets(
    store_root: str | Path,
    *,
    factor_set_id: str | None = None,
    factor_set_version: str | None = None,
) -> list[dict[str, Any]]:
    root = Path(store_root)
    base = root / "factor_sets"
    out: list[dict[str, Any]] = []
    if not base.is_dir():
        return out
    for fp in sorted(base.rglob("*.json")):
        if not fp.is_file():
            continue
        try:
            m = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(m, dict):
            continue
        fid, ver = m.get("factor_set_id"), m.get("factor_set_version")
        if factor_set_id is not None and fid != factor_set_id:
            continue
        if factor_set_version is not None and ver != factor_set_version:
            continue
        out.append({"path": str(fp), "manifest": m})
    return out


def transition_approval(
    store_root: str | Path,
    factor_set_id: str,
    factor_set_version: str,
    new_status: str,
    *,
    approved_by: str,
    approval_note: str | None = None,
    reason: str | None = None,
    issue_ref: str | None = None,
    timestamp: str | None = None,
    check_files: bool = True,
) -> dict[str, Any]:
    """迁移 `approval.status` 并原子落盘 + 追加审计；**不自动切换 `approved_default.json`**。"""
    if new_status not in APPROVED_STATUSES:
        raise FactorCliError("manifest_schema_invalid", f"非法 approval.status: {new_status!r}")
    if not isinstance(approved_by, str) or not approved_by.strip():
        raise FactorCliError("manifest_schema_invalid", "approved_by 必须非空")
    root = resolve_store_root(store_root, for_write=True)
    path = registered_manifest_path(root, factor_set_id, factor_set_version)
    ts = timestamp or utc_now_iso()

    with _registry_exclusive_lock(root):
        if not path.is_file():
            raise FactorCliError("manifest_schema_invalid", f"未注册的 Factor Set Manifest: {path}")
        cur = manifests.load_manifest(path, check_files=False)
        before_ap = _approval_snapshot(cur)
        after_ap = {
            "status": new_status,
            "approved_by": approved_by.strip(),
            "approved_at": ts,
            "approval_note": approval_note if approval_note is not None else before_ap["approval_note"],
        }
        updated = _with_approval(cur, after_ap)
        if updated["manifest_hash"] != cur["manifest_hash"]:
            raise FactorCliError("manifest_hash_mismatch", "approval 变更不得改变 manifest_hash")

        if new_status == "approved_default":
            hs = holdout.derive_store_holdout_state(
                root, manifest_hash=updated["manifest_hash"], research_config_hash=updated["research_config_hash"]
            )
            errs = manifests.validate_factor_set_manifest(
                updated, ref_base_dir=path.parent, check_files=check_files,
                require_status="approved_default", holdout_state=hs,
            )
            if errs:
                raise FactorCliError("approved_default_gate_failed", "审批升级门禁失败: " + "; ".join(errs[:8]))
        else:
            errs = manifests.validate_factor_set_manifest(updated, ref_base_dir=path.parent, check_files=False)
            if errs:
                raise FactorCliError("manifest_schema_invalid", "; ".join(errs[:8]))

        # 同一原子操作内先写清单、后追加审计（读侧只见到完整 JSON）
        write_json_atomic(path, updated)
        audit_row = _append_audit_unlocked(
            root,
            event_type="approval_status_changed",
            timestamp=ts,
            actor=approved_by.strip(),
            factor_set_id=factor_set_id,
            factor_set_version=factor_set_version,
            manifest_hash=updated["manifest_hash"],
            before=before_ap,
            after=_approval_snapshot(updated),
            reason=reason,
            issue_ref=issue_ref,
        )
    return {
        "manifest": updated,
        "path": str(path.resolve()),
        "manifest_hash": updated["manifest_hash"],
        "audit_event": audit_row,
    }


def _resolve_target_registered_path(
    root: Path,
    manifest_path: str | Path | None,
    factor_set_id: str | None,
    factor_set_version: str | None,
) -> Path:
    if manifest_path is not None:
        p = Path(manifest_path)
        candidates = [p] if p.is_absolute() else [root / p, Path.cwd() / p]
        chosen = next((c.resolve() for c in candidates if c.is_file()), candidates[0].resolve())
        fs_base = (root / "factor_sets").resolve()
        if fs_base not in chosen.parents:
            # 外部文件先走不可变注册流程落到 factor_sets/<id>/<ver>.json
            reg = register_factor_set(root, chosen, check_files=False)
            chosen = Path(reg["path"])
        return chosen
    if not factor_set_id or not factor_set_version:
        raise FactorCliError("approved_default_gate_failed", "须指定 manifest_path 或 factor_set_id + factor_set_version")
    return registered_manifest_path(root, factor_set_id, factor_set_version).resolve()


def set_approved_default(
    store_root: str | Path,
    manifest_path: str | Path | None = None,
    *,
    factor_set_id: str | None = None,
    factor_set_version: str | None = None,
    approved_by: str,
    approval_note: str | None = None,
    reason: str | None = None,
    issue_ref: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """在排他文件锁内复核全部门禁后原子替换 `approved_default.json`（含 T3 兼容 `uri` 键）。"""
    if not isinstance(approved_by, str) or not approved_by.strip():
        raise FactorCliError("approved_default_gate_failed", "切换默认指针必须提供非空 approved_by")
    root = resolve_store_root(store_root, for_write=True)
    target = _resolve_target_registered_path(root, manifest_path, factor_set_id, factor_set_version)
    ts = timestamp or utc_now_iso()

    with _registry_exclusive_lock(root):
        if not target.is_file():
            raise FactorCliError("approved_default_gate_failed", f"默认指针目标 Manifest 不存在: {target}")
        cur = manifests.load_manifest(target, check_files=False)
        before_ap = _approval_snapshot(cur)
        after_ap = {
            "status": "approved_default",
            "approved_by": approved_by.strip(),
            "approved_at": ts if before_ap["status"] != "approved_default" or approved_by else before_ap["approved_at"],
            "approval_note": approval_note if approval_note is not None else (before_ap["approval_note"] or "user approved"),
        }
        if before_ap["status"] == "approved_default" and approval_note is None:
            after_ap["approved_at"] = before_ap["approved_at"]
            after_ap["approved_by"] = before_ap["approved_by"]
        updated = _with_approval(cur, after_ap)

        # 先完整校验目标（含 x_style_payload_index/v1 分段 SHA 与 Holdout 门禁），任何写盘之前失败即抛
        _validate_for_approved_default(root, updated, target.parent)

        # 审批迁移与默认指针更新同锁串行，审计 event_seq 严格连续
        if updated["approval"] != cur["approval"]:
            write_json_atomic(target, updated)
            _append_audit_unlocked(
                root,
                event_type="approval_status_changed",
                timestamp=ts,
                actor=approved_by.strip(),
                factor_set_id=updated["factor_set_id"],
                factor_set_version=updated["factor_set_version"],
                manifest_hash=updated["manifest_hash"],
                before=before_ap,
                after=_approval_snapshot(updated),
                reason=reason,
                issue_ref=issue_ref,
            )

        rel_manifest_path = target.resolve().relative_to(root.resolve()).as_posix()
        pointer = {
            "factor_set_id": updated["factor_set_id"],
            "factor_set_version": updated["factor_set_version"],
            "manifest_path": rel_manifest_path,
            "uri": str(target.resolve()),
            "factor_set_manifest_hash": updated["manifest_hash"],
            "updated_at": ts,
            "approved_by": approved_by.strip(),
            "approval_note": updated["approval"]["approval_note"] or "",
        }
        ptr_path = default_pointer_path(root)
        write_json_atomic(ptr_path, pointer)

        after_pointer_state = _approval_snapshot(updated)
        _append_audit_unlocked(
            root,
            event_type="default_pointer_updated",
            timestamp=ts,
            actor=approved_by.strip(),
            factor_set_id=updated["factor_set_id"],
            factor_set_version=updated["factor_set_version"],
            manifest_hash=updated["manifest_hash"],
            before=before_ap,
            after=after_pointer_state,
            reason=reason,
            issue_ref=issue_ref,
        )
    return {"pointer": pointer, "pointer_path": str(ptr_path.resolve()), "manifest": updated}


def read_default_pointer(store_root: str | Path) -> dict[str, Any] | None:
    p = default_pointer_path(store_root)
    if not p.is_file():
        return None
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return obj if isinstance(obj, dict) else None


def verify_default_pointer(
    store_root: str | Path,
    *,
    check_files: bool = True,
) -> dict[str, Any]:
    root = Path(store_root)
    hs = holdout.derive_store_holdout_state(root, wants_holdout_metrics=False)
    target, m = manifests.resolve_approved_default_manifest(root, check_files=check_files, holdout_state=hs)
    return {"pointer": read_default_pointer(root), "manifest_path": str(target), "manifest": m}


def compute_reference_index(store_root: str | Path) -> dict[str, dict[str, Any]]:
    """汇总各 Factor Set `manifest_hash` 被默认指针、快照、运行引用的计数（纯只读）。"""
    root = Path(store_root)
    ptr = read_default_pointer(root)
    default_hash = ptr.get("factor_set_manifest_hash") if isinstance(ptr, dict) else None

    snap_refs: dict[str, list[str]] = {}
    fsnap_base = root / "factor_values" / "snapshots"
    if fsnap_base.is_dir():
        for sp in sorted(fsnap_base.glob("*/manifest.json")):
            try:
                sm = json.loads(sp.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(sm, dict) and isinstance(sm.get("factor_set_manifest_hash"), str):
                snap_refs.setdefault(sm["factor_set_manifest_hash"], []).append(str(sm.get("snapshot_id")))

    run_refs: dict[str, list[str]] = {}
    runs_base = root / "runs"
    if runs_base.is_dir():
        for rp in sorted(runs_base.glob("*/run_manifest.json")):
            try:
                rm = json.loads(rp.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(rm, dict) and isinstance(rm.get("factor_set_manifest_hash"), str):
                run_refs.setdefault(rm["factor_set_manifest_hash"], []).append(rp.parent.name)

    index: dict[str, dict[str, Any]] = {}
    for item in list_factor_sets(root):
        m = item["manifest"]
        h = m.get("manifest_hash")
        if not isinstance(h, str):
            continue
        entry = index.setdefault(h, {
            "factor_sets": [], "referenced_by": [], "ref_count": 0,
            "snapshots": [], "runs": [], "default_pointer": False,
        })
        label = f"{m.get('factor_set_id')}@{m.get('factor_set_version')}"
        entry["factor_sets"].append(label)
    all_hashes = set(index) | set(snap_refs) | set(run_refs) | ({default_hash} if isinstance(default_hash, str) else set())
    for h in all_hashes:
        entry = index.setdefault(h, {
            "factor_sets": [], "referenced_by": [], "ref_count": 0,
            "snapshots": [], "runs": [], "default_pointer": False,
        })
        refs: list[str] = []
        if h == default_hash:
            entry["default_pointer"] = True
            refs.append("approved_default.json")
        entry["snapshots"] = list(snap_refs.get(h, []))
        entry["runs"] = list(run_refs.get(h, []))
        refs.extend(f"snapshot:{s}" for s in entry["snapshots"])
        refs.extend(f"run:{r}" for r in entry["runs"])
        entry["referenced_by"] = refs
        # ref_count = 引用该 Factor Set 的外部实体数（默认指针/快照/运行）；注册文件自身不计
        entry["ref_count"] = len(refs)
    return index
