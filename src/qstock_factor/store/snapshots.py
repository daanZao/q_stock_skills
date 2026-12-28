"""不可变因子值 Parquet 快照库（Spec #459 §3.6，ADR 0041；T3 交付）。

- 固定 6 分片宽表 `values/shard=<SHARD>/year=YYYY.parquet`（空片不产文件）；
- Arrow `date32`/`string`/`float64` + 冻结 key-value Parquet metadata，行按 `(trade_date, stock_code)` 唯一升序；
- 封板后永不覆盖；同 `materialization_key` 且全文件 SHA + manifest 自哈希通过 -> `reused=true` 不动旧文件；
- 先写同文件系统 `.tmp-<run_id>` 并记录批次 receipt，全部核验后原子 `os.rename` 发布。
"""
from __future__ import annotations

import json
import os
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from .. import constants, resources
from ..domain import contracts
from ..domain.engine import compute_factors
from ..errors import FactorCliError
from .input_snapshot import load_input_snapshot
from .runs import (
    compute_materialization_key,
    new_run_id,
    resolve_store_root,
    sha256_file,
    snapshot_id_from_key,
    utc_now_iso,
    write_json_atomic,
    write_receipt,
    write_run_manifest,
)

SHARD_SPECS: tuple[tuple[str, int, int], ...] = (
    ("Alpha001_032", 1, 32),
    ("Alpha033_064", 33, 64),
    ("Alpha065_096", 65, 96),
    ("Alpha097_128", 97, 128),
    ("Alpha129_160", 129, 160),
    ("Alpha161_191", 161, 191),
)


def _manifest_self_hash(m: dict[str, Any]) -> str:
    payload = {k: v for k, v in m.items() if k != "manifest_content_sha256"}
    return constants.canonical_sha256(payload)


def verify_snapshot_manifest_self_hash(m: dict[str, Any]) -> bool:
    try:
        return m.get("manifest_content_sha256") == _manifest_self_hash(m)
    except (TypeError, ValueError):
        return False


def _validate_iso_date(text: str, *, flag: str) -> str:
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except (ValueError, TypeError) as exc:
        raise FactorCliError("invalid_arguments", f"{flag} 日期格式须为 YYYY-MM-DD: {text!r}") from exc
    return text


def _load_factor_set_manifest(
    store_root: Path,
    manifest_arg: str | None,
) -> tuple[Path, dict[str, Any]]:
    path: Path
    if manifest_arg is None:
        ptr_path = store_root / "registry" / "approved_default.json"
        if not ptr_path.is_file():
            raise FactorCliError("no_approved_default", f"未指定 --factor-set-manifest 且默认指针不存在: {ptr_path}")
        ptr = json.loads(ptr_path.read_text(encoding="utf-8"))
        uri = ptr.get("uri") or ptr.get("manifest_path") or ptr.get("path")
        if not uri:
            raise FactorCliError("no_approved_default", "approved_default.json 缺少 manifest 路径引用")
        path = Path(str(uri))
        if not path.is_absolute():
            path = ptr_path.parent / path
    else:
        path = Path(manifest_arg)
    if not path.is_file():
        raise FactorCliError("manifest_schema_invalid", f"Factor Set Manifest 文件不存在: {path}")
    try:
        m = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise FactorCliError("manifest_schema_invalid", f"Factor Set Manifest JSON 不可解析: {exc}") from exc
    errs = contracts.validate_manifest(m)
    if errs:
        non_schema = [e for e in errs if not e.startswith("schema[")]
        kind = (
            "manifest_hash_mismatch"
            if (non_schema and all(("hash" in e.lower() or "重算" in e) for e in non_schema))
            else "manifest_schema_invalid"
        )
        raise FactorCliError(kind, f"Factor Set Manifest 校验失败: {errs[:3]}")
    return path.resolve(), m


def _verify_snapshot_dir(snap_dir: Path) -> dict[str, Any]:
    manifest_path = snap_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FactorCliError("snapshot_integrity_mismatch", f"封板快照缺 manifest.json: {snap_dir}")
    try:
        m = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FactorCliError("snapshot_integrity_mismatch", f"快照 manifest 损坏: {exc}") from exc
    if not isinstance(m, dict) or m.get("schema_version") != "factor_value_snapshot_manifest/v1":
        raise FactorCliError("snapshot_integrity_mismatch", f"快照 schema_version 非法: {snap_dir}")
    if not verify_snapshot_manifest_self_hash(m):
        raise FactorCliError("snapshot_integrity_mismatch", f"快照 manifest_content_sha256 不符: {snap_dir}")

    mk = m.get("materialization_key", "")
    payload = m.get("materialization_key_payload")
    if not isinstance(mk, str) or not isinstance(payload, dict) or constants.canonical_sha256(payload) != mk:
        raise FactorCliError("snapshot_integrity_mismatch", f"materialization_key 重算不符: {snap_dir}")
    try:
        expected_dir_id = snapshot_id_from_key(mk)
    except ValueError as exc:
        raise FactorCliError("snapshot_integrity_mismatch", str(exc)) from exc
    if m.get("snapshot_id") != expected_dir_id or snap_dir.name != expected_dir_id:
        raise FactorCliError("snapshot_integrity_mismatch", f"snapshot_id 目录/键前缀碰撞不一致: {snap_dir}")

    files = m.get("files")
    if not isinstance(files, list) or not files:
        raise FactorCliError("snapshot_integrity_mismatch", f"快照 files 列表为空: {snap_dir}")
    for entry in files:
        fp = snap_dir / str(entry["path"])
        if not fp.is_file():
            raise FactorCliError("snapshot_integrity_mismatch", f"封板快照文件缺失: {entry['path']}")
        if sha256_file(fp) != entry.get("sha256"):
            raise FactorCliError("snapshot_integrity_mismatch", f"封板快照文件 SHA256 不符（拒绝覆盖）: {entry['path']}")
    return m


def load_factor_snapshot(store_root: str | Path, snapshot_id_or_path: str | Path) -> dict[str, Any]:
    root = resolve_store_root(store_root, for_write=False)
    cand = Path(snapshot_id_or_path)
    snap_dir = cand if cand.is_dir() else (root / "factor_values" / "snapshots" / str(snapshot_id_or_path))
    if not snap_dir.is_dir():
        raise FactorCliError("snapshot_not_found", f"因子值快照不存在: {snapshot_id_or_path}")
    return _verify_snapshot_dir(snap_dir)


def _build_year_table(
    fid_cols: list[str],
    vals_by_fid: dict[str, np.ndarray],
    row_indices: np.ndarray,
    date_iso: list[str],
    stock_codes: list[str],
) -> pa.Table:
    dates_dt = [date.fromisoformat(date_iso[int(r)]) for r in row_indices for _ in stock_codes]
    codes_flat = [c for _ in row_indices for c in stock_codes]
    data: dict[str, Any] = {"trade_date": pl.Series(dates_dt, dtype=pl.Date), "stock_code": pl.Series(codes_flat, dtype=pl.String)}
    for fid in fid_cols:
        arr = vals_by_fid[fid][row_indices, :].reshape(-1)
        data[fid] = pl.Series(arr.astype(np.float64), dtype=pl.Float64)
    df = pl.DataFrame(data).sort(["trade_date", "stock_code"])
    tbl = df.to_arrow()
    # 确保 Arrow 类型精确为 date32 / string / float64
    fields = []
    for field in tbl.schema:
        if field.name == "trade_date":
            fields.append(pa.field("trade_date", pa.date32()))
        elif field.name == "stock_code":
            fields.append(pa.field("stock_code", pa.string()))
        else:
            fields.append(pa.field(field.name, pa.float64()))
    tbl = tbl.cast(pa.schema(fields))
    return tbl


def materialize_snapshot(
    *,
    input_snapshot: str,
    store_root: str | Path | None,
    factor_set_manifest: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    unseal_id: str | None = None,
    max_runtime_seconds: int = 3600,
    run_id: str | None = None,
    recursion_state: Any = None,
    allow_partial_input: bool = False,
) -> dict[str, Any]:
    if int(max_runtime_seconds) <= 0:
        raise FactorCliError("invalid_arguments", f"--max-runtime-seconds 必须为正整数: {max_runtime_seconds}")

    root = resolve_store_root(store_root, for_write=True)
    start = _validate_iso_date(start_date or "2012-01-04", flag="--start")
    end_req = _validate_iso_date(end_date, flag="--end") if end_date is not None else None
    if end_req is not None and start > end_req:
        raise FactorCliError("future_function_time_config", f"时间窗区间倒置: start={start} > end={end_req}")

    # Holdout 未授权门禁（在写 Run Manifest / 快照前快速拒绝；end 缺省时取非 Holdout 最大日）
    if end_req is not None and end_req >= constants.HOLDOUT_START and unseal_id is None:
        raise FactorCliError("holdout_sealed", f"--end {end_req} 触及 Holdout（>={constants.HOLDOUT_START}）且未带 --unseal-id")
    if end_req is not None and end_req >= constants.HOLDOUT_START and unseal_id is not None:
        raise FactorCliError("unseal_grant_invalid", "T5 Holdout 账本尚未接入，--unseal-id 无法核验，安全拒绝")

    loaded = load_input_snapshot(input_snapshot, allow_partial=allow_partial_input)
    manifest_path, fs_manifest = _load_factor_set_manifest(root, factor_set_manifest)
    factor_ids = list(fs_manifest["factor_ids"])
    fs_sha = sha256_file(manifest_path)

    dates = list(loaded.trade_dates)
    eff_end_date = end_req or min(str(loaded.manifest["date_end"]), "2021-12-31")
    _validate_iso_date(eff_end_date, flag="effective_end")
    if eff_end_date >= constants.HOLDOUT_START and unseal_id is None:
        raise FactorCliError("holdout_sealed", f"有效物化终点 {eff_end_date} 触及 Holdout 未授权")

    candidates_start = [i for i, d in enumerate(dates) if d >= start]
    candidates_end = [i for i, d in enumerate(dates) if d <= eff_end_date]
    if not candidates_start or not candidates_end:
        raise FactorCliError("input_snapshot_not_ready", f"请求区间 [{start}, {eff_end_date}] 不在输入快照交易日轴内")
    start_idx = candidates_start[0]
    end_idx = candidates_end[-1] + 1
    if start_idx >= end_idx:
        raise FactorCliError("input_snapshot_not_ready", f"请求窗口内无交易日: {start}..{eff_end_date}")

    mk, mk_payload = compute_materialization_key(
        factor_ids=factor_ids,
        formula_set_hash=str(fs_manifest.get("formula_set_hash") or constants.GTJA191_FORMULA_SET_HASH),
        op_semantics_version=str(fs_manifest.get("op_semantics_version") or constants.OP_SEMANTICS_VERSION),
        input_data_version=loaded.input_data_version,
        universe_rule_version=str(fs_manifest.get("universe_rule_version") or constants.UNIVERSE_RULE_VERSION),
        external_input_binding=dict(fs_manifest.get("external_input_binding") or {}),
        recursion=dict(fs_manifest.get("recursion") or resources.load_formula_set_payload()["recursion_config"]),
        filter_history_start=str(fs_manifest.get("filter_history_start") or "2010-12-22"),
        engine_version=constants.ENGINE_VERSION,
    )
    snapshot_id = snapshot_id_from_key(mk)
    snap_root = root / "factor_values" / "snapshots"
    snap_dir = snap_root / snapshot_id
    run_id = run_id or new_run_id("materialize")

    cli_args_redacted = {
        "input_snapshot": str(input_snapshot), "factor_set_manifest": str(factor_set_manifest) if factor_set_manifest else None,
        "start": start_date, "end": end_date, "unseal_id": unseal_id, "max_runtime_seconds": int(max_runtime_seconds),
    }
    rm = {
        "schema_version": "factor_run_manifest/v1",
        "run_id": run_id,
        "run_kind": "materialize",
        "created_at": utc_now_iso(),
        "command": "materialize",
        "cli_args_redacted": cli_args_redacted,
        "store_root": str(root),
        "factor_set_manifest_path": str(manifest_path),
        "factor_set_manifest_sha256": fs_sha,
        "factor_set_manifest_hash": fs_manifest.get("manifest_hash"),
        "input_snapshot_manifest_uri": str(loaded.manifest_path),
        "input_snapshot_manifest_sha256": loaded.manifest_sha256,
        "input_data_version": loaded.input_data_version,
        "factor_snapshot_id": None,
        "materialization_key": mk,
        "consumed_ff_segment_sha256": [],
        "consumed_style_segment_sha256": None,
        "style_snapshot_ref_sha256": None,
        "recursion_execution": {
            "anchor_date": str(payload_anchor_date(fs_manifest)),
            "mode": "from_checkpoint" if recursion_state is not None else "from_anchor",
            "checkpoint_sha256": getattr(recursion_state, "checkpoint_sha256", None),
            "checkpoint_last_date": getattr(recursion_state, "last_trade_date", None),
        },
        "price_scale_policy_version": constants.PRICE_SCALE_POLICY_VERSION,
        "engine_version": constants.ENGINE_VERSION,
        "code_commit": None,
        "strategy_params_version": None,
        "strategy_params": None,
        "strategy_params_hash": None,
        "override_diff": None,
        "non_default_strategy_params": False,
        "simulation_mode": None,
        "comparison_arm": None,
        "comparison_arm_kind": None,
        "target_start": dates[start_idx],
        "target_end": dates[end_idx - 1],
        "as_of_trade_date": loaded.manifest["date_end"],
        "unseal_id": unseal_id,
        "ap_requested": False,
    }
    rm_path = write_run_manifest(root, run_id, rm)

    # 已封板同键/碰撞目录：只核验与幂等复用，绝不触碰快照文件 mtime/字节
    if snap_dir.exists():
        try:
            existing_m = _verify_snapshot_dir(snap_dir)
        except FactorCliError:
            write_receipt(root, run_id, {
                "run_id": run_id, "run_manifest_path": str(rm_path), "run_manifest_sha256": sha256_file(rm_path),
                "status": "failed", "finished_at": utc_now_iso(), "reused": False,
                "snapshot_id": snapshot_id, "output_files": [], "error_kind": "snapshot_integrity_mismatch",
                "recompute_check": None,
            })
            raise
        if existing_m.get("materialization_key") != mk:
            write_receipt(root, run_id, {
                "run_id": run_id, "run_manifest_path": str(rm_path), "run_manifest_sha256": sha256_file(rm_path),
                "status": "failed", "finished_at": utc_now_iso(), "reused": False,
                "snapshot_id": snapshot_id, "output_files": [], "error_kind": "snapshot_integrity_mismatch",
                "recompute_check": None,
            })
            raise FactorCliError("snapshot_integrity_mismatch", "snapshot_id 16 位前缀碰撞但完整 materialization_key 不同")
        write_receipt(root, run_id, {
            "run_id": run_id, "run_manifest_path": str(rm_path), "run_manifest_sha256": sha256_file(rm_path),
            "status": "succeeded", "finished_at": utc_now_iso(), "reused": True,
            "snapshot_id": snapshot_id, "output_files": existing_m["files"], "error_kind": None,
            "recompute_check": {"passed": True, "kind": "reuse_sha256_verified"},
        })
        return _success_payload(root, run_id, snap_dir, existing_m, reused=True)

    start_mono = time.monotonic()
    tmp_dir = snap_root / f".tmp-{run_id}"
    if tmp_dir.exists():
        raise FactorCliError("store_root_invalid", f"同名临时目录已存在: {tmp_dir}")
    tmp_dir.mkdir(parents=True)

    try:
        result = compute_factors(loaded.arrays, factor_ids, start_idx, end_idx, recursion_state=recursion_state)
        date_iso_slice = dates[start_idx:end_idx]
        years = sorted({d[:4] for d in date_iso_slice})
        stock_codes = list(loaded.stock_codes)
        files_meta: list[dict[str, Any]] = []
        staging_receipt_dir = root / "runs" / run_id / "staging"
        staging_receipt_dir.mkdir(parents=True, exist_ok=True)

        vals_by_fid = {fid: np.asarray(mat, dtype=np.float64) for fid, mat in result.values.items()}
        for shard_name, lo, hi in SHARD_SPECS:
            shard_fids = [fid for fid in result.factor_ids if lo <= int(fid[5:]) <= hi]
            if not shard_fids:
                continue
            for yr in years:
                if (time.monotonic() - start_mono) > float(max_runtime_seconds):
                    raise FactorCliError("store_root_invalid", f"--max-runtime-seconds={max_runtime_seconds} 预算在封板批次边界前耗尽，已安全停止")
                row_idx = np.array([i for i, d in enumerate(date_iso_slice) if d.startswith(yr)], dtype=np.int64)
                if row_idx.size == 0:
                    continue
                tbl = _build_year_table(shard_fids, vals_by_fid, row_idx, date_iso_slice, stock_codes)
                metadata = {
                    k.encode("utf-8"): str(v).encode("utf-8")
                    for k, v in {
                        "factor_set_manifest_hash": fs_manifest.get("manifest_hash") or "",
                        "formula_version": fs_manifest.get("formula_version") or constants.FORMULA_VERSION,
                        "formula_set_hash": mk_payload["formula_set_hash"],
                        "materialization_key": mk,
                        "input_data_version": loaded.input_data_version,
                        "null_semantics": "float_nan_for_uncomputed",
                    }.items()
                }
                tbl = tbl.replace_schema_metadata(metadata)
                rel = f"values/shard={shard_name}/year={yr}.parquet"
                target_p = tmp_dir / rel
                target_p.parent.mkdir(parents=True, exist_ok=True)
                pq.write_table(tbl, str(target_p), compression="zstd")
                entry = {
                    "path": rel, "rows": int(tbl.num_rows), "sha256": sha256_file(target_p),
                    "columns": list(tbl.column_names), "shard": shard_name, "year": yr,
                }
                files_meta.append(entry)
                write_json_atomic(staging_receipt_dir / f"batch-{shard_name}-{yr}.json", entry)

        files_meta.sort(key=lambda e: e["path"])
        row_count = int(sum(e["rows"] for e in files_meta))
        coverage: dict[str, float] = {}
        for fid in result.factor_ids:
            arr = vals_by_fid[fid]
            coverage[fid] = float(np.isfinite(arr).mean()) if arr.size else 0.0

        m_out: dict[str, Any] = {
            "schema_version": "factor_value_snapshot_manifest/v1",
            "snapshot_id": snapshot_id,
            "materialization_key": mk,
            "materialization_key_payload": mk_payload,
            "factor_ids": list(result.factor_ids),
            "input_data_version": loaded.input_data_version,
            "price_common_anchor_date": str(loaded.manifest["price_common_anchor_date"]),
            "m_t_source": str(loaded.manifest["m_t_source"]),
            "universe_rule_version": mk_payload["universe_rule_version"],
            "external_input_binding": dict(fs_manifest.get("external_input_binding") or {}),
            "recursion": mk_payload["recursion"],
            "filter_history_start": mk_payload["filter_history_start"],
            "date_start": date_iso_slice[0],
            "date_end": date_iso_slice[-1],
            "row_count": row_count,
            "factor_non_nan_coverage": coverage,
            "external_factor_coverage": {},
            "partial_test_mode": False,
            "null_semantics": "float_nan_for_uncomputed",
            "sealed_at": utc_now_iso(),
            "files": files_meta,
        }
        m_out["manifest_content_sha256"] = _manifest_self_hash(m_out)
        manifest_path_out = tmp_dir / "manifest.json"
        manifest_file_sha = write_json_atomic(manifest_path_out, m_out)

        # 发布前再核每个暂存 Parquet SHA 与键一致
        for entry in files_meta:
            if sha256_file(tmp_dir / str(entry["path"])) != entry["sha256"]:
                raise FactorCliError("snapshot_integrity_mismatch", f"暂存文件发布前 SHA 异常: {entry['path']}")

        snap_root.mkdir(parents=True, exist_ok=True)
        os.rename(tmp_dir, snap_dir)  # 同文件系统原子 rename 封板
        write_receipt(root, run_id, {
            "run_id": run_id, "run_manifest_path": str(rm_path), "run_manifest_sha256": sha256_file(rm_path),
            "status": "succeeded", "finished_at": utc_now_iso(), "reused": False,
            "snapshot_id": snapshot_id, "output_files": files_meta, "error_kind": None,
            "recompute_check": {"passed": True, "kind": "staged_sha_and_manifest_key_verified"},
        })
        return _success_payload(root, run_id, snap_dir, m_out, reused=False, manifest_file_sha=manifest_file_sha)
    except Exception as exc:
        kind = exc.error_kind if isinstance(exc, FactorCliError) else "store_root_invalid"
        if isinstance(exc, FactorCliError) and exc.run_id is None:
            exc.run_id = run_id
        write_receipt(root, run_id, {
            "run_id": run_id, "run_manifest_path": str(rm_path), "run_manifest_sha256": sha256_file(rm_path),
            "status": "failed", "finished_at": utc_now_iso(), "reused": False,
            "snapshot_id": snapshot_id, "output_files": [], "error_kind": kind,
            "recompute_check": None,
        })
        if tmp_dir.exists():
            # 失败清临时目录，不动任何已封板快照
            import shutil

            shutil.rmtree(tmp_dir)
        raise


def payload_anchor_date(fs_manifest: dict[str, Any]) -> str:
    rec = fs_manifest.get("recursion") or {}
    return str(rec.get("anchor_date") or "2010-12-22")


def _success_payload(
    root: Path,
    run_id: str,
    snap_dir: Path,
    m: dict[str, Any],
    *,
    reused: bool,
    manifest_file_sha: str | None = None,
) -> dict[str, Any]:
    mpath = snap_dir / "manifest.json"
    return {
        "status": "ok",
        "command": "materialize",
        "run_id": run_id,
        "snapshot_id": m["snapshot_id"],
        "materialization_key": m["materialization_key"],
        "input_data_version": m["input_data_version"],
        "reused": reused,
        "factor_count": len(m["factor_ids"]),
        "row_count": m["row_count"],
        "date_start": m["date_start"],
        "date_end": m["date_end"],
        "snapshot_dir": str(snap_dir),
        "manifest_path": str(mpath),
        "manifest_sha256": manifest_file_sha or sha256_file(mpath),
    }


def scan_snapshot_columns(
    store_root: str | Path,
    snapshot_id: str | Path,
    *,
    columns: list[str],
) -> pl.LazyFrame:
    """只读单个因子值快照的 Polars lazy 列投影（禁跨快照拼列）。"""
    root = resolve_store_root(store_root, for_write=False)
    m = load_factor_snapshot(root, snapshot_id)
    requested = list(columns)
    missing = [c for c in requested if c not in m["factor_ids"]]
    if missing:
        raise FactorCliError("factor_not_in_snapshot", f"快照不含请求因子列: {missing}")

    snap_dir = root / "factor_values" / "snapshots" / str(snapshot_id)
    if isinstance(snapshot_id, Path) and snapshot_id.is_dir():
        snap_dir = snapshot_id
    elif isinstance(snapshot_id, str) and Path(snapshot_id).is_dir():
        snap_dir = Path(snapshot_id)

    # 只扫描含所需因子列的分片：同一分片多文件（年份）竖向 concat，跨分片按主键横向 join（禁竖向拼接宽片！）
    needed = set(requested)
    by_shard: dict[str, list[Path]] = {}
    for e in m["files"]:
        e_cols = {str(c) for c in e.get("columns", []) if str(c).startswith("Alpha")}
        if needed & e_cols:
            by_shard.setdefault(str(e.get("shard") or Path(e["path"]).parent.name), []).append(
                snap_dir / str(e["path"])
            )
    if not by_shard:
        raise FactorCliError("factor_not_in_snapshot", "找不到包含请求因子的分片")

    shard_frames: list[pl.LazyFrame] = []
    for items in sorted(by_shard.values(), key=lambda paths: str(paths[0])):
        lfs = [pl.scan_parquet(str(p)) for p in sorted(items)]
        part_lf = lfs[0] if len(lfs) == 1 else pl.concat(lfs, how="vertical")
        cols_in_part = {c for lf in lfs for c in lf.collect_schema().names()}
        shard_cols = sorted(cols_in_part & needed)
        shard_frames.append(part_lf.select(["trade_date", "stock_code", *shard_cols]))

    combined = shard_frames[0]
    for next_lf in shard_frames[1:]:
        combined = combined.join(next_lf, on=["trade_date", "stock_code"], how="inner")
    return combined.select(["trade_date", "stock_code", *requested]).sort(["trade_date", "stock_code"])


def read_factor_snapshot_frame(store_root: str | Path, snapshot_id: str | Path) -> pl.DataFrame:
    m = load_factor_snapshot(store_root, snapshot_id)
    return scan_snapshot_columns(store_root, snapshot_id, columns=list(m["factor_ids"])).collect()


__all__ = [
    "SHARD_SPECS",
    "load_factor_snapshot",
    "materialize_snapshot",
    "read_factor_snapshot_frame",
    "scan_snapshot_columns",
    "verify_snapshot_manifest_self_hash",
]