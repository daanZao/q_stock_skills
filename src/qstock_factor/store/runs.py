"""`<store_root>` 解析、Run Manifest（写后不改）、receipt 与 `materialization_key`（Spec §3.6，ADR 0041）。"""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import constants
from ..errors import FactorCliError


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_run_id(kind: str) -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{kind}-{uuid.uuid4().hex[:8]}"


def resolve_store_root(store_dir: str | Path | None = None, *, for_write: bool = False) -> Path:
    """按 `--store-dir` > `QSTOCK_FACTOR_STORE_DIR` > 默认家目录 解析，并拒绝任何 git 工作树内路径。"""
    raw = store_dir or os.environ.get("QSTOCK_FACTOR_STORE_DIR") or str(
        Path.home() / ".local" / "share" / "qstock" / "factor_store"
    )
    resolved = Path(raw).expanduser().resolve()
    for candidate in (resolved, *resolved.parents):
        if (candidate / ".git").exists():
            raise FactorCliError(
                "store_root_invalid",
                f"store_root 不能位于 git 工作区内（发现 {candidate / '.git'}）: {resolved}",
            )
    if for_write:
        try:
            resolved.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise FactorCliError("store_root_invalid", f"store_root 无法创建: {resolved}: {exc}") from exc
        if not os.access(resolved, os.W_OK):
            raise FactorCliError("store_root_invalid", f"store_root 不可写: {resolved}")
    return resolved


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def write_json_atomic(path: str | Path, obj: Any, *, exclusive: bool = False) -> str:
    target = Path(path)
    if exclusive and target.exists():
        raise FileExistsError(f"目标 JSON 已存在（写后不改）: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:6]}")
    data = (json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if exclusive and target.exists():
            raise FileExistsError(f"目标 JSON 已存在: {target}")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()
    return "sha256:" + hashlib.sha256(data).hexdigest()


def write_run_manifest(store_root: str | Path, run_id: str, manifest: Mapping[str, Any]) -> Path:
    path = Path(store_root) / "runs" / run_id / "run_manifest.json"
    write_json_atomic(path, manifest, exclusive=True)
    return path


def write_receipt(store_root: str | Path, run_id: str, receipt: Mapping[str, Any]) -> Path:
    path = Path(store_root) / "runs" / run_id / "receipt.json"
    write_json_atomic(path, receipt)
    return path


def compute_materialization_key(
    *,
    factor_ids: Sequence[str],
    formula_set_hash: str,
    op_semantics_version: str,
    input_data_version: str,
    universe_rule_version: str,
    external_input_binding: Mapping[str, Any],
    recursion: Mapping[str, Any],
    filter_history_start: str,
    engine_version: str,
) -> tuple[str, dict[str, Any]]:
    """按 Spec §3.6.2 计算 9 键 `materialization_key`（`beta_market_index_code` 不进外源 4 槽）。"""

    def _num(fid: str) -> int:
        return int(str(fid)[5:])

    ext_binding = {
        k: external_input_binding.get(k)
        for k in ("bench_index_code", "ff_spec_version", "ff_params_hash", "ff_parquet_sha256")
    }
    payload: dict[str, Any] = {
        "factor_ids": sorted({str(x) for x in factor_ids}, key=_num),
        "formula_set_hash": formula_set_hash,
        "op_semantics_version": op_semantics_version,
        "input_data_version": input_data_version,
        "universe_rule_version": universe_rule_version,
        "external_factor_binding": ext_binding,
        "recursion": dict(recursion),
        "filter_history_start": filter_history_start,
        "engine_version": engine_version,
    }
    return constants.canonical_sha256(payload), payload


def snapshot_id_from_key(materialization_key: str) -> str:
    if not materialization_key.startswith("sha256:") or len(materialization_key) != 71:
        raise ValueError(f"非法 materialization_key 格式: {materialization_key!r}")
    return materialization_key.split(":", 1)[1][:16]
