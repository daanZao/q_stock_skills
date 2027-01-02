"""Factor Set Manifest 正式加载、跨字段与双哈希校验（Spec #459 T5 / Issue #467）。

纯校验逻辑复用 `domain/contracts.py`（T1），本模块负责文件加载、`SELECTION_RULES` 规则版本闭包、
`prototype`/`exposure_attribution` 禁键、审批状态强制约束，以及统一映射到闭包 `error_kind`。
"""
from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from qstock_factor import resources
from qstock_factor.domain import contracts
from qstock_factor.domain.selection_rules import SELECTION_RULES
from qstock_factor.errors import FactorCliError

__all__ = [
    "compute_manifest_hash",
    "compute_research_config_hash",
    "load_manifest",
    "load_manifest_file",
    "manifest_reference_paths",
    "manifest_schema",
    "resolve_approved_default_manifest",
    "validate_factor_set_manifest",
    "validate_manifest",
    "verify_manifest_hashes",
]

compute_manifest_hash = contracts.compute_manifest_hash
compute_research_config_hash = contracts.compute_research_config_hash

APPROVED_STATUSES = frozenset({"draft", "candidate", "approved_default"})
_EXTRA_FORBIDDEN_KEYS = ("prototype", "exposure_attribution", "not_in_run_factors")


def manifest_schema() -> dict[str, Any]:
    """返回正式 Manifest Schema（34 顶层必需键，selection 5 / approval 4 闭合）。"""
    return resources.load_schema("manifest")


def _find_keys_recursive(obj: Any, keys: tuple[str, ...], path: str = "$") -> list[str]:
    found: list[str] = []
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            p = f"{path}.{k}"
            if k in keys:
                found.append(p)
            found.extend(_find_keys_recursive(v, keys, p))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            found.extend(_find_keys_recursive(v, keys, f"{path}[{i}]"))
    return found


def validate_factor_set_manifest(
    m: Any,
    *,
    ref_base_dir: str | Path | None = None,
    check_files: bool = False,
    require_status: str | None = None,
    holdout_state: str | Mapping[str, Any] | None = None,
) -> list[str]:
    """完整返回错误列表（空列表表示通过）。

    - 基础 Schema + 跨字段 + 双哈希 + 禁键（含 T1 的 sign/direction 等）复用 `contracts.validate_manifest`；
    - 追加 `prototype` / `exposure_attribution` 禁键与 `SELECTION_RULES` 规则版本校验；
    - `check_files=True` 时验证所有引用文件 SHA256；若 `approval.status == "approved_default"`，
      强制 `style_snapshot_ref` 为 `x_style_payload_index/v1` 且逐段核 SHA；
    - `require_status` 指定时必须匹配的审批状态；
    - `holdout_state` 为 `broken`（或映射含 `holdout_state == 'broken'`）时拒绝 `approved_default`。
    """
    base = Path(ref_base_dir) if ref_base_dir is not None else None
    errs = contracts.validate_manifest(m, ref_base_dir=base, check_files=check_files)
    if not isinstance(m, dict):
        return errs

    for p in _find_keys_recursive(m, _EXTRA_FORBIDDEN_KEYS):
        errs.append(f"禁用字段 prototype/exposure_attribution/not_in_run_factors: {p}")

    approval_raw = m.get("approval")
    approval: Mapping[str, Any] = approval_raw if isinstance(approval_raw, Mapping) else {}
    status = approval.get("status")
    if require_status is not None and status != require_status:
        errs.append(f"approval.status 必须为 {require_status}，当前为 {status}")
    if isinstance(status, str) and status not in APPROVED_STATUSES:
        errs.append(f"未知 approval.status: {status}")

    sel_raw = m.get("selection")
    sel: Mapping[str, Any] = sel_raw if isinstance(sel_raw, Mapping) else {}
    rule_ver = sel.get("selection_rule_version")
    source = sel.get("selection_source")
    if rule_ver is not None and rule_ver not in SELECTION_RULES:
        errs.append(f"selection_rule_version 不在 SELECTION_RULES 注册表内: {rule_ver!r}")
    elif rule_ver == "external_input_exclusion_v1":
        if m.get("excluded_factors") != ["Alpha30"]:
            errs.append("external_input_exclusion_v1 仅排除外源阻断的 Alpha30（excluded_factors 必须为 ['Alpha30']）")
        if source != "local_screened":
            errs.append("external_input_exclusion_v1 要求 selection.selection_source == 'local_screened'")

    hs = holdout_state.get("holdout_state") if isinstance(holdout_state, Mapping) else holdout_state
    effective_status = require_status if require_status is not None else status
    if effective_status == "approved_default":
        if hs == "broken":
            errs.append("Holdout 状态为 broken 时禁止设为 approved_default")
        elif hs == "unsealed_once":
            note = str(approval.get("approval_note") or "")
            low = note.lower()
            if not any(tok in note or tok in low for tok in ("holdout", "解封", "破封", "未读", "#")):
                errs.append("Holdout 已破封一次时，approved_default 的 approval_note 须说明未读取破封指标或附决策引用")

    # 若审批状态已改（如 promote 预检），重算 style/segment 校验（contracts 按 m 内 status 判断）
    if check_files and effective_status == "approved_default" and status != "approved_default":
        probe = copy.deepcopy(m)
        probe["approval"]["status"] = "approved_default"
        errs.extend(contracts.validate_manifest(probe, ref_base_dir=base, check_files=True))
    return errs


# 与 T1 `contracts.validate_manifest` 同名别名，便于调用方按直觉导入
validate_manifest = validate_factor_set_manifest


def verify_manifest_hashes(m: Mapping[str, Any]) -> None:
    """校验双哈希与当前载荷一致；不一致抛 `manifest_hash_mismatch`。"""
    if "warmup_max_missing_slots" not in m:
        raise FactorCliError("manifest_hash_mismatch", "缺少 warmup_max_missing_slots，无法重算 research_config_hash")
    try:
        rc = compute_research_config_hash(dict(m))
        mh = compute_manifest_hash(dict(m))
    except (KeyError, TypeError, ValueError) as exc:
        raise FactorCliError("manifest_hash_mismatch", f"Manifest 双哈希重算失败: {exc}") from exc
    if m.get("research_config_hash") != rc:
        raise FactorCliError(
            "manifest_hash_mismatch",
            f"research_config_hash 不匹配: {m.get('research_config_hash')} != {rc}",
        )
    if m.get("manifest_hash") != mh:
        raise FactorCliError(
            "manifest_hash_mismatch",
            f"manifest_hash 不匹配: {m.get('manifest_hash')} != {mh}",
        )


def _raise_validation_error(errs: list[str], *, approved_default: bool) -> None:
    non_hash = [e for e in errs if "hash" not in e.lower() and "重算" not in e]
    hash_only = bool(errs) and not non_hash
    if hash_only:
        raise FactorCliError("manifest_hash_mismatch", "Manifest 哈希校验失败: " + "; ".join(errs[:4]))
    msg = "Manifest 校验失败: " + "; ".join(errs[:8])
    if approved_default and any(
        tok in e for e in errs for tok in ("approved_default", "style_snapshot_ref", "Holdout", "excluded_factors", "gate_metrics_snapshot_ref")
    ):
        raise FactorCliError("approved_default_gate_failed", msg)
    raise FactorCliError("manifest_schema_invalid", msg)


def load_manifest(
    source: str | Path | Mapping[str, Any],
    *,
    ref_base_dir: str | Path | None = None,
    check_files: bool = False,
    require_status: str | None = None,
    holdout_state: str | Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """从 dict / Mapping 或 JSON 文件路径加载并校验 Manifest；失败抛 `FactorCliError`。"""
    if isinstance(source, Mapping):
        m: Any = dict(source)
        base = Path(ref_base_dir) if ref_base_dir is not None else None
    else:
        path = Path(source)
        if not path.is_file():
            raise FactorCliError("manifest_schema_invalid", f"Manifest 文件不存在: {path}")
        try:
            m = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise FactorCliError("manifest_schema_invalid", f"Manifest JSON 不可读 {path}: {exc}") from exc
        base = Path(ref_base_dir) if ref_base_dir is not None else path.parent

    if not isinstance(m, dict):
        raise FactorCliError("manifest_schema_invalid", "Manifest 顶层必须是 JSON 对象")

    errs = validate_factor_set_manifest(
        m,
        ref_base_dir=base,
        check_files=check_files,
        require_status=require_status,
        holdout_state=holdout_state,
    )
    if errs:
        effective = require_status if require_status is not None else m.get("approval", {}).get("status")
        _raise_validation_error(errs, approved_default=(effective == "approved_default"))
    verify_manifest_hashes(m)
    return m


def load_manifest_file(path: str | Path, **kwargs: Any) -> dict[str, Any]:
    return load_manifest(path, **kwargs)


def resolve_approved_default_manifest(
    store_root: str | Path,
    *,
    check_files: bool = True,
    holdout_state: str | Mapping[str, Any] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """按 `registry/approved_default.json` 解析并核验默认指针与目标 Manifest。

    指针使用 `uri`（T3 兼容绝对或相对指针目录路径）或 `manifest_path`（store_root 相对路径）；
    指针内记录的 `factor_set_manifest_hash` 若存在必须与目标 Manifest 一致。
    """
    root = Path(store_root)
    ptr_path = root / "registry" / "approved_default.json"
    if not ptr_path.is_file():
        raise FactorCliError("no_approved_default", f"尚无 approved_default 默认指针: {ptr_path}")
    try:
        ptr = json.loads(ptr_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FactorCliError("approved_default_gate_failed", f"默认指针 JSON 不可读: {exc}") from exc
    if not isinstance(ptr, dict):
        raise FactorCliError("approved_default_gate_failed", "默认指针顶层必须为对象")

    target: Path | None = None
    uri = ptr.get("uri")
    if isinstance(uri, str) and uri:
        p = Path(uri)
        target = p if p.is_absolute() else (ptr_path.parent / p)
    else:
        mp = ptr.get("manifest_path")
        if isinstance(mp, str) and mp:
            p = Path(mp)
            target = p if p.is_absolute() else (root / p)
    if target is None or not target.is_file():
        raise FactorCliError("approved_default_gate_failed", f"默认指针目标 Manifest 不存在: {target}")

    m = load_manifest(
        target,
        check_files=check_files,
        require_status="approved_default",
        holdout_state=holdout_state,
    )
    expected_hash = ptr.get("factor_set_manifest_hash")
    if isinstance(expected_hash, str) and expected_hash and expected_hash != m["manifest_hash"]:
        raise FactorCliError(
            "manifest_hash_mismatch",
            f"默认指针记录的 manifest_hash ({expected_hash}) 与目标文件 ({m['manifest_hash']}) 不一致",
        )
    return target.resolve(), m


def manifest_reference_paths(m: Mapping[str, Any], ref_base_dir: str | Path) -> list[Path]:
    """返回 Manifest 引用的本地文件绝对路径列表（供引用计数视图使用）。"""
    base = Path(ref_base_dir)
    out: list[Path] = []
    for key in ("style_snapshot_ref", "gate_metrics_snapshot_ref", "delisted_staging_ref"):
        ref = m.get(key)
        if not isinstance(ref, Mapping):
            continue
        uri = ref.get("uri")
        if not isinstance(uri, str) or not uri:
            continue
        p = Path(uri)
        resolved = (p if p.is_absolute() else base / p).resolve()
        out.append(resolved)
        if key == "style_snapshot_ref" and resolved.is_file():
            try:
                doc = json.loads(resolved.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                doc = {}
            if isinstance(doc, dict) and doc.get("schema") == "x_style_payload_index/v1":
                for seg in doc.get("segments", []):
                    if isinstance(seg, dict) and isinstance(seg.get("path"), str):
                        sp = Path(seg["path"])
                        out.append((sp if sp.is_absolute() else resolved.parent / sp).resolve())
    return out
