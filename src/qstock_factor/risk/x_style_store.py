"""X_style 派生输入不可变物化（`derived_inputs/x_style/<derived_input_id>/`）与按引用核 SHA 加载器。

目录布局（Spec 01 §目录树 / Spec 06 T6 / T5 `style_snapshot_ref` 消费契约）：
- `segments/seg_00000.parquet` 等宽表段（`trade_date`, `stock_code`, 各 `style_columns` 列, `size_missing_mask`,
  `style_missing_mask`（list<bool>，顺序同 `style_columns`）, `style_missing_sources_json`）；
- `manifest.json`：完整审计 manifest（锚、覆盖率、`size_total_mv_coverage`、`coverage_warning`、权重、PIT 模式等）；
- `index.json`：`schema = "x_style_payload_index/v1"`，`segments[{path,sha256,start_date,end_date,rows}]`，
  每个 `path` 相对索引文件所在目录解析，`sha256` 为 `"sha256:<64hex>"`（与 T5 `check_files` 完全一致）。

消费纪律：`x_style` 已是最终持久化尺度，消费端严禁二次 z-score。
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from qstock_factor import constants as C
from qstock_factor.domain.universe import bare_stock_code
from qstock_factor.errors import FactorCliError
from qstock_factor.risk.data import RiskMarketData
from qstock_factor.risk.engine import XStyleComputation, compute_x_style
from qstock_factor.store.runs import (
    resolve_store_root,
    sha256_file,
    write_json_atomic,
)

X_STYLE_INDEX_SCHEMA = "x_style_payload_index/v1"
X_STYLE_MANIFEST_SCHEMA = "x_style_derived_input_manifest/v1"
NO_RESCORE_NOTE = "persisted_final_scale_no_secondary_zscore"


@dataclass
class XStyleMaterialization:
    derived_input_id: str
    directory: Path
    index_path: Path
    manifest_path: Path
    style_snapshot_ref: dict[str, str]
    index: dict[str, Any]
    manifest: dict[str, Any]
    reused: bool


@dataclass
class LoadedXStyle:
    trade_dates: tuple[str, ...]
    stock_codes: tuple[str, ...]
    style_columns: list[str]
    risk_model_version: str
    x_style: np.ndarray  # (T, N, K)
    size_missing_mask: np.ndarray  # (T, N) bool
    style_missing_mask: np.ndarray  # (T, N, K) bool
    index: dict[str, Any]
    manifest: dict[str, Any]
    index_path: Path

    def day(self, date_iso: str) -> tuple[np.ndarray, np.ndarray]:
        """按 ISO 日期取单日 `(N,K)` 暴露与 `(N,K)` 掩码；日期不存在抛 `style_snapshot_not_materialized`。"""
        try:
            pos = self.trade_dates.index(date_iso)
        except ValueError as exc:
            raise FactorCliError(
                "style_snapshot_not_materialized", f"X_style 快照不覆盖日期 {date_iso}"
            ) from exc
        return self.x_style[pos], self.style_missing_mask[pos]


def _build_segment_tables(
    comp: XStyleComputation, row_indices: list[int]
) -> list[tuple[pa.Table, str, str, int]]:
    """把选中的日期行按连续块切成若干段（每段内行序为 date 升序、code 升序）。"""
    codes = list(comp.stock_codes)
    styles = list(comp.style_columns)
    n_days = len(row_indices)
    n_stocks = len(codes)
    if n_days == 0:
        return []
    max_rows = max(1000, int(2_000_000 // max(1, n_stocks)))
    chunk_days = max(1, max_rows // max(1, n_stocks))
    out: list[tuple[pa.Table, str, str, int]] = []
    for c0 in range(0, n_days, chunk_days):
        chunk_t = row_indices[c0: c0 + chunk_days]
        t_rep = [comp.trade_dates[ti] for ti in chunk_t for _ in range(n_stocks)]
        c_tile = codes * len(chunk_t)
        data: dict[str, Any] = {"trade_date": t_rep, "stock_code": c_tile}
        for k, st in enumerate(styles):
            data[st] = np.concatenate([comp.x_style[ti, :, k] for ti in chunk_t]).tolist()
        data["size_missing_mask"] = np.concatenate(
            [comp.size_missing_mask[ti] for ti in chunk_t]
        ).tolist()
        data["style_missing_mask"] = [
            comp.style_missing_mask[ti, i, :].tolist() for ti in chunk_t for i in range(n_stocks)
        ]
        data["style_missing_sources_json"] = [
            json.dumps(comp.style_missing_sources[ti][i], ensure_ascii=False, sort_keys=True)
            for ti in chunk_t for i in range(n_stocks)
        ]
        table = pa.Table.from_pydict(data)
        out.append((table, comp.trade_dates[chunk_t[0]], comp.trade_dates[chunk_t[-1]], table.num_rows))
    return out


def write_x_style_artifact(
    comp: XStyleComputation,
    *,
    store_dir: str | Path | None = None,
    row_indices: list[int] | None = None,
    input_snapshot_ref: Mapping[str, Any] | None = None,
    input_data_version: str = "",
) -> XStyleMaterialization:
    store_root = resolve_store_root(store_dir, for_write=True)
    base_dir = store_root / "derived_inputs" / "x_style"
    base_dir.mkdir(parents=True, exist_ok=True)

    indices = list(row_indices) if row_indices is not None else list(range(len(comp.trade_dates)))
    if indices:
        indices.sort()
        trade_dates_sel = [comp.trade_dates[i] for i in indices]
    else:
        trade_dates_sel = []

    key_payload = {
        "kind": "x_style_materialization_v1",
        "risk_model_version": comp.risk_model_version,
        "style_columns": list(comp.style_columns),
        "stock_codes": list(comp.stock_codes),
        "trade_dates": trade_dates_sel,
        "input_data_version": input_data_version,
        "anchors": comp.anchors,
        "audit": comp.audit,
        # 载荷数值摘要指纹（避免对海量浮点逐字节哈希又保证同输入幂等、异输入隔离）
        "payload_sample_fingerprint": _payload_fingerprint(comp, indices),
    }
    materialization_key = C.canonical_sha256(key_payload)
    derived_input_id = materialization_key.split(":", 1)[1][:16]
    final_dir = base_dir / derived_input_id
    index_path = final_dir / "index.json"
    manifest_path = final_dir / "manifest.json"

    if final_dir.exists():
        return _reuse_existing(
            final_dir, derived_input_id, materialization_key, key_payload, index_path, manifest_path
        )

    tables = _build_segment_tables(comp, indices)
    tmp_dir = Path(tempfile.mkdtemp(prefix=f".tmp-{derived_input_id}-", dir=base_dir))
    try:
        (tmp_dir / "segments").mkdir(parents=True)

        seg_entries: list[dict[str, Any]] = []
        for i, (table, d0, d1, nrows) in enumerate(tables):
            rel = f"segments/seg_{i:05d}.parquet"
            seg_path = tmp_dir / rel
            pq.write_table(table, seg_path, compression="zstd")
            seg_entries.append({
                "path": rel,
                "sha256": sha256_file(seg_path),
                "start_date": d0,
                "end_date": d1,
                "rows": nrows,
            })

        # 掩码统计（Parquet 存布尔矩阵，manifest 记录列名与计数摘要）
        masked_by_style: dict[str, int] = {}
        for k, st in enumerate(comp.style_columns):
            cnt = sum(int(np.count_nonzero(comp.style_missing_mask[i, :, k])) for i in indices)
            masked_by_style[st] = cnt
        size_missing_cells = sum(int(np.count_nonzero(comp.size_missing_mask[i])) for i in indices)

        audit = comp.audit
        audit_sel = dict(audit)
        # 对选窗重算覆盖率均值以免外段稀释，同时保留全窗诊断于 full_window_audit
        if indices:
            size_cov_sel = [audit["size_total_mv_coverage_daily"][i] for i in indices]
            warn_days_sel = [
                comp.trade_dates[i] for i in indices
                if audit["size_total_mv_coverage_daily"][i] < 0.98
            ]
            audit_sel["size_total_mv_coverage"] = sum(size_cov_sel) / len(size_cov_sel)
            audit_sel["size_total_mv_coverage_daily"] = size_cov_sel
            audit_sel["coverage_warning"] = len(warn_days_sel) > 0
            audit_sel["coverage_warning_days"] = warn_days_sel
            audit_sel["size_missing_codes_by_warning_day"] = {
                d: audit["size_missing_codes_by_warning_day"][d] for d in warn_days_sel
            }
            style_cov_sel: dict[str, float] = {}
            for st in comp.style_columns:
                vals = [audit["style_coverage_daily"][i][st] for i in indices]
                style_cov_sel[st] = sum(vals) / len(vals) if vals else 0.0
            audit_sel["style_coverage"] = style_cov_sel
            audit_sel["style_coverage_daily"] = [audit["style_coverage_daily"][i] for i in indices]
            audit_sel["size_total_mv_coverage_min"] = min(size_cov_sel) if size_cov_sel else 0.0

        manifest: dict[str, Any] = {
            "schema": X_STYLE_MANIFEST_SCHEMA,
            "derived_input_id": derived_input_id,
            "materialization_key": materialization_key,
            "risk_model_version": comp.risk_model_version,
            "style_columns": list(comp.style_columns),
            "style_columns_semantics": NO_RESCORE_NOTE,
            "start_date": trade_dates_sel[0] if trade_dates_sel else None,
            "end_date": trade_dates_sel[-1] if trade_dates_sel else None,
            "trade_dates": trade_dates_sel,
            "stock_codes": list(comp.stock_codes),
            "row_count": len(trade_dates_sel) * len(comp.stock_codes),
            "input_snapshot_ref": dict(input_snapshot_ref) if input_snapshot_ref else None,
            "input_data_version": input_data_version or audit.get("input_data_version") or "",
            "industry_classification_source": "sw",
            # 核心审计字段（spec06 T6 点名项）
            "P_ref": [comp.anchors[i]["P_ref"] for i in indices],
            "FY_ref": [comp.anchors[i]["FY_ref"] for i in indices],
            "P_ref_coverage": [
                comp.anchors[i]["P_ref_coverage"] for i in indices
            ],
            "FY_ref_coverage": [
                comp.anchors[i]["FY_ref_coverage"] for i in indices
            ],
            "statutory_P_ref": [comp.anchors[i]["statutory_P_ref"] for i in indices],
            "statutory_FY_ref": [comp.anchors[i]["statutory_FY_ref"] for i in indices],
            "anchors_daily": [comp.anchors[i] for i in indices],
            "size_total_mv_coverage": audit_sel["size_total_mv_coverage"],
            "size_total_mv_coverage_daily": audit_sel["size_total_mv_coverage_daily"],
            "coverage_warning": audit_sel["coverage_warning"],
            "coverage_warning_days": audit_sel["coverage_warning_days"],
            "size_missing_codes_by_warning_day": audit_sel["size_missing_codes_by_warning_day"],
            "style_coverage": audit_sel["style_coverage"],
            "style_coverage_daily": audit_sel["style_coverage_daily"],
            "style_missing_mask": {
                "parquet_column": "style_missing_mask",
                "parquet_bool_dtype_order": "aligned_with_style_columns",
                "sources_parquet_column": "style_missing_sources_json",
                "masked_cells_count": sum(masked_by_style.values()),
                "masked_cells_by_style": masked_by_style,
                "size_missing_parquet_column": "size_missing_mask",
                "size_missing_cells_count": size_missing_cells,
            },
            "version_observation_mode": audit["version_observation_mode"],
            "restatement_bias": audit["restatement_bias"],
            "report_type_priority": audit["report_type_priority"],
            "raw_weights": audit["raw_weights"],
            "effective_weights": audit["effective_weights"],
            "omitted_subfactors": audit["omitted_subfactors"],
            "analyst_subfactors_status": audit["analyst_subfactors_status"],
            "analyst_subfactors_detail": audit.get("analyst_subfactors_detail", {}),
            "cetop_proxy": audit["cetop_proxy"],
            "cmra_variant": audit["cmra_variant"],
            "ld_caliber": audit["ld_caliber"],
            "ld_total_ncl_null_share": audit["ld_total_ncl_null_share"],
            "bank_leverage_disclosure": audit["bank_leverage_disclosure"],
            "oth_eqt_tools_null_audit": audit["oth_eqt_tools_null_audit"],
            "oth_eqt_tools_null_zero_assumption": audit["oth_eqt_tools_null_zero_assumption"],
            "n_duplicate_key_conflicts": audit["n_duplicate_key_conflicts"],
            "n_duplicate_key_conflicts_by_table": audit["n_duplicate_key_conflicts_by_table"],
            "duplicate_same_key_rows_count": audit["duplicate_same_key_rows_count"],
            "duplicate_value_conflict_count": audit["duplicate_value_conflict_count"],
            "beta_market_index_code": audit["beta_market_index_code"],
            "report_anchor_strategy": audit["report_anchor_strategy"],
            "min_cov": audit["min_cov"],
            "descriptor_params": audit["descriptor_params"],
            "platform_convention_note": audit["platform_convention_note"],
            "rf_unit_assertion": audit["rf_unit_assertion"],
            "rf_fallback_zero_day_count": audit["rf_fallback_zero_day_count"],
            "rf_fallback_zero_days": audit["rf_fallback_zero_days"],
            "dirty_ret_count": audit["dirty_ret_count"],
            "warnings": audit["warnings"],
            "warning_counts": audit["warning_counts"],
            "orthogonalizations_applied": audit["orthogonalizations_applied"],
            "no_secondary_zscore_notice": audit["no_secondary_zscore_notice"],
        }

        write_json_atomic(tmp_dir / "manifest.json", manifest)

        index_doc: dict[str, Any] = {
            "schema": X_STYLE_INDEX_SCHEMA,
            "derived_input_id": derived_input_id,
            "risk_model_version": comp.risk_model_version,
            "style_columns": list(comp.style_columns),
            "style_columns_semantics": NO_RESCORE_NOTE,
            "start_date": trade_dates_sel[0] if trade_dates_sel else None,
            "end_date": trade_dates_sel[-1] if trade_dates_sel else None,
            "total_rows": sum(s["rows"] for s in seg_entries),
            "manifest_path": "manifest.json",
            "manifest_sha256": sha256_file(tmp_dir / "manifest.json"),
            "size_missing_mask_column": "size_missing_mask",
            "style_missing_mask_column": "style_missing_mask",
            "segments": seg_entries,
        }
        tmp_index = tmp_dir / "index.json"
        write_json_atomic(tmp_index, index_doc)
    
        os.rename(tmp_dir, final_dir)
    except BaseException:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    style_snapshot_ref = {"uri": str(index_path.resolve()), "sha256": sha256_file(index_path)}
    return XStyleMaterialization(
        derived_input_id=derived_input_id,
        directory=final_dir,
        index_path=index_path,
        manifest_path=manifest_path,
        style_snapshot_ref=style_snapshot_ref,
        index=index_doc,
        manifest=manifest,
        reused=False,
    )


def _payload_fingerprint(comp: XStyleComputation, indices: list[int]) -> str:
    import hashlib

    h = hashlib.sha256()
    for i in indices:
        arr = np.ascontiguousarray(comp.x_style[i], dtype=np.float64)
        h.update(arr.tobytes())
        h.update(comp.style_missing_mask[i].tobytes())
    return "sha256:" + h.hexdigest()


def _reuse_existing(
    final_dir: Path,
    derived_input_id: str,
    materialization_key: str,
    key_payload: dict[str, Any],
    index_path: Path,
    manifest_path: Path,
) -> XStyleMaterialization:
    if not index_path.exists() or not manifest_path.exists():
        raise FactorCliError("snapshot_integrity_mismatch", f"派生输入目录不完整且不可变: {final_dir}")
    index_doc = json.loads(index_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("materialization_key") != materialization_key:
        raise FactorCliError("snapshot_integrity_mismatch", f"同 ID 派生输入内容键冲突: {final_dir}")
    if index_doc.get("manifest_sha256") != sha256_file(manifest_path):
        raise FactorCliError("snapshot_integrity_mismatch", f"X_style manifest SHA 与 index 记录不符: {manifest_path}")
    validate_x_style_index_files(index_doc, final_dir)
    return XStyleMaterialization(
        derived_input_id=derived_input_id,
        directory=final_dir,
        index_path=index_path,
        manifest_path=manifest_path,
        style_snapshot_ref={"uri": str(index_path.resolve()), "sha256": sha256_file(index_path)},
        index=index_doc,
        manifest=manifest,
        reused=True,
    )


def materialize_x_style(
    data: RiskMarketData,
    *,
    store_dir: str | Path | None = None,
    risk_model_version: str = C.RISK_MODEL_AVAIL,
    start_date: str | None = None,
    end_date: str | None = None,
    report_anchor_strategy: str = "dominant_coverage",
    min_cov: float = 0.90,
) -> XStyleMaterialization:
    """在全历史面板上算 CNE5（保留 `start_date` 前回看窗），再把 `[start_date, end_date]` 窗口落不可变目录。"""
    comp = compute_x_style(
        data,
        risk_model_version=risk_model_version,
        report_anchor_strategy=report_anchor_strategy,
        min_cov=min_cov,
    )
    idx = [
        i for i, d in enumerate(comp.trade_dates)
        if (start_date is None or d >= start_date) and (end_date is None or d <= end_date)
    ]
    snap_ref: dict[str, Any] | None = None
    if data.input_data_version:
        snap_ref = {"input_data_version": data.input_data_version}
    snap_ref = snap_ref or data.source_refs.get("input_snapshot_ref")
    return write_x_style_artifact(
        comp,
        store_dir=store_dir,
        row_indices=idx,
        input_snapshot_ref=snap_ref,
        input_data_version=data.input_data_version,
    )


def validate_x_style_index_files(index_doc: Mapping[str, Any], index_dir: str | Path) -> None:
    """索引结构、schema 与逐段 SHA256/存在性校验（失败抛 `FactorCliError`）。"""
    if index_doc.get("schema") != X_STYLE_INDEX_SCHEMA:
        raise FactorCliError("manifest_schema_invalid", f"非法 X_style 索引 schema: {index_doc.get('schema')!r}")
    styles = index_doc.get("style_columns")
    if not isinstance(styles, list) or not styles:
        raise FactorCliError("manifest_schema_invalid", "X_style 索引缺少非空 style_columns")
    segs = index_doc.get("segments")
    if not isinstance(segs, list):
        raise FactorCliError("manifest_schema_invalid", "X_style 索引缺少 segments 列表")
    root = Path(index_dir).resolve()
    for seg in segs:
        for key in ("path", "sha256", "start_date", "end_date", "rows"):
            if key not in seg:
                raise FactorCliError("manifest_schema_invalid", f"segment 缺少字段 {key}")
        sp = (root / str(seg["path"])).resolve()
        if root not in sp.parents and sp != root:
            raise FactorCliError("manifest_schema_invalid", f"segment 路径越出快照目录: {seg['path']}")
        if not sp.is_file():
            raise FactorCliError("snapshot_not_found", f"X_style 段文件不存在: {sp}")
        actual = sha256_file(sp)
        if actual != seg["sha256"]:
            raise FactorCliError(
                "snapshot_integrity_mismatch",
                f"X_style 段 SHA256 不匹配: {seg['path']} 期望 {seg['sha256']} 实际 {actual}",
            )


def load_x_style(
    style_snapshot_ref: Mapping[str, Any] | str | Path,
    *,
    ref_base_dir: str | Path | None = None,
    verify_manifest_sha: bool = True,
) -> LoadedXStyle:
    """按 `style_snapshot_ref`（`{uri, sha256}`）读取索引与全部 Parquet 段并逐段复算 SHA256。

    供 T7/T8 消费；`uri` 可为绝对路径或相对 `ref_base_dir` 路径。
    """
    if isinstance(style_snapshot_ref, Mapping):
        uri = style_snapshot_ref.get("uri")
        expected_sha = style_snapshot_ref.get("sha256")
        if not isinstance(uri, str) or not uri:
            raise FactorCliError("style_snapshot_not_materialized", "style_snapshot_ref 缺少 uri")
        base = Path(ref_base_dir) if ref_base_dir is not None else Path.cwd()
        ipath = Path(uri)
        if not ipath.is_absolute():
            ipath = (base / ipath).resolve()
        else:
            ipath = ipath.resolve()
        if not ipath.is_file():
            raise FactorCliError("style_snapshot_not_materialized", f"X_style 索引不存在: {ipath}")
        actual_sha = sha256_file(ipath)
        if not expected_sha or actual_sha != expected_sha:
            raise FactorCliError(
                "snapshot_integrity_mismatch",
                f"style_snapshot_ref SHA256 不匹配: 期望 {expected_sha} 实际 {actual_sha}",
            )
    else:
        ipath = Path(style_snapshot_ref).resolve()
        if not ipath.is_file():
            raise FactorCliError("style_snapshot_not_materialized", f"X_style 索引不存在: {ipath}")

    index_doc = json.loads(ipath.read_text(encoding="utf-8"))
    index_dir = ipath.parent
    validate_x_style_index_files(index_doc, index_dir)

    manifest: dict[str, Any] = {}
    mp_rel = index_doc.get("manifest_path", "manifest.json")
    mp = (index_dir / str(mp_rel)).resolve()
    if mp.is_file() and verify_manifest_sha and index_doc.get("manifest_sha256"):
        if sha256_file(mp) != index_doc["manifest_sha256"]:
            raise FactorCliError("snapshot_integrity_mismatch", f"X_style manifest SHA256 不匹配: {mp}")
        manifest = json.loads(mp.read_text(encoding="utf-8"))

    frames: list[pl.DataFrame] = []
    for seg in index_doc["segments"]:
        sp = (index_dir / str(seg["path"])).resolve()
        frames.append(pl.read_parquet(sp))
    if frames:
        df = pl.concat(frames, how="vertical").sort(["trade_date", "stock_code"])
    else:
        raise FactorCliError("style_snapshot_not_materialized", "X_style 快照 segments 为空，无载荷")

    styles = list(index_doc["style_columns"])
    rmodel = str(index_doc["risk_model_version"])
    t_dates = tuple(sorted(df["trade_date"].unique().to_list()))
    codes = tuple(sorted(df["stock_code"].map_elements(bare_stock_code, return_dtype=pl.String).unique().to_list()))
    t_pos = {d: i for i, d in enumerate(t_dates)}
    c_pos = {c: i for i, c in enumerate(codes)}
    T, N, K = len(t_dates), len(codes), len(styles)
    x_arr = np.full((T, N, K), np.nan, dtype=np.float64)
    sm = np.zeros((T, N), dtype=bool)
    mm = np.zeros((T, N, K), dtype=bool)

    t_col = df["trade_date"].to_list()
    c_col = [bare_stock_code(c) for c in df["stock_code"].to_list()]
    row_t = np.array([t_pos[t_col[r]] for r in range(len(t_col))], dtype=np.int64)
    row_c = np.array([c_pos[c_col[r]] for r in range(len(c_col))], dtype=np.int64)
    for k, st in enumerate(styles):
        vals = np.array(df[st].to_list(), dtype=np.float64)
        x_arr[row_t, row_c, k] = vals
    sm_vals = np.array(df["size_missing_mask"].to_list(), dtype=bool)
    sm[row_t, row_c] = sm_vals
    mask_lists = df["style_missing_mask"].to_list()
    for r in range(len(t_col)):
        mm[row_t[r], row_c[r], :] = np.asarray(mask_lists[r], dtype=bool)

    return LoadedXStyle(
        trade_dates=t_dates,
        stock_codes=codes,
        style_columns=styles,
        risk_model_version=rmodel,
        x_style=x_arr,
        size_missing_mask=sm,
        style_missing_mask=mm,
        index=index_doc,
        manifest=manifest,
        index_path=ipath,
    )


def load_x_style_from_manifest(
    factor_manifest: Mapping[str, Any],
    *,
    ref_base_dir: str | Path | None = None,
) -> LoadedXStyle:
    """从 Factor Set Manifest 读取 `style_snapshot_ref` 并核对 `risk_model_version`/`style_columns` 一致性。"""
    ref = factor_manifest.get("style_snapshot_ref")
    if not isinstance(ref, Mapping) or not ref.get("uri"):
        raise FactorCliError("style_snapshot_not_materialized", "Manifest 未提供已物化 style_snapshot_ref")
    loaded = load_x_style(ref, ref_base_dir=ref_base_dir)
    m_risk = factor_manifest.get("risk_model_version")
    if m_risk is not None and m_risk != loaded.risk_model_version:
        raise FactorCliError(
            "risk_model_mismatch",
            f"Manifest risk_model_version={m_risk} 与 X_style 快照 {loaded.risk_model_version} 不一致",
        )
    m_cols = factor_manifest.get("style_columns")
    if m_cols is not None and list(m_cols) != list(loaded.style_columns):
        raise FactorCliError(
            "risk_model_mismatch",
            f"Manifest style_columns={m_cols} 与 X_style 快照 {loaded.style_columns} 不一致",
        )
    return loaded
