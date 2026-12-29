"""冻结输入快照封板与纯只读核验（#462 D0，`factor_input_snapshot_manifest/v1`）。

- 组合多个已核验 staging 目录或显式分片，同卷硬链接（跨设备回退复制）优先，构建于临时兄弟目录后原子 `rename`。
- `input_data_version` 只覆盖契约 22 个身份键（`files` 按相对 `path` 排序），不含 `created_at` 与机器绝对路径。
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .common import (
    INPUT_DATA_VERSION_PAYLOAD_KEYS,
    RESTATEMENT_BIAS_BY_MODE,
    SCHEMA_VERSION,
    SnapshotIntegrityError,
    atomic_write_json,
    bare_stock_code,
    canonical_sha256,
    compute_input_data_version,
    load_json_file,
    parquet_info,
    safe_relative_path,
    sha256_file,
    to_iso_date,
)


def _link_or_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)
        with dst.open("rb") as fh:
            os.fsync(fh.fileno())


def _col_bounds(path: Path, date_col: str) -> tuple[str, str] | None:
    import pyarrow.compute as pc  # type: ignore[import-untyped]
    import pyarrow.parquet as pq  # type: ignore[import-untyped]

    arr = pq.read_table(str(path), columns=[date_col])[date_col]
    mn, mx = pc.min(arr).as_py(), pc.max(arr).as_py()
    if mn in (None, "") or mx in (None, ""):
        return None
    return to_iso_date(mn), to_iso_date(mx)


def _read_col(path: Path, col: str) -> list[Any]:
    import pyarrow.parquet as pq  # type: ignore[import-untyped]

    return pq.read_table(str(path), columns=[col])[col].to_pylist()


def freeze_input_snapshot(
    *,
    out_dir: str | Path,
    shards: Sequence[tuple[Any, ...]] = (),
    staging_dirs: Sequence[str | Path] = (),
    panel_npz: str | Path | None = None,
    date_start: str | None = None,
    date_end: str | None = None,
    price_common_anchor_date: str = "2021-12-31",
    snapshot_version: str = "1.0.0",
    universe_codes: Sequence[str] | None = None,
    universe_rule_version: str = "hs_a_non_st_bj_excl_pit_sw_v1",
    universe_includes_delisted: bool = False,
    delisted_staging_file: str | Path | None = None,
    delisted_as_of_date: str | None = None,
    price_scale_policy_version: str = "input_base_400_v1",
    m_t_source: str = "baostock.foreAdjustFactor",
    m_t_source_snapshot_sha256: str | None = None,
    m_common_sha256: str | None = None,
    panel_source_mix: Mapping[str, Any] | None = None,
    version_observation_mode: str = "single_f_ann_date_observed_only",
    report_type_priority: Sequence[str] = ("1",),
    coverage_gaps: Sequence[Mapping[str, Any]] | None = None,
    partial_test_mode: bool = False,
    allow_holdout_window: bool = False,
) -> dict[str, Any]:
    import numpy as np

    from .common import HOLDOUT_START_YMD, write_parquet_rows

    out = Path(out_dir)
    if out.exists():
        raise FileExistsError(f"不可变快照目标目录已存在，拒绝覆盖: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)

    if version_observation_mode not in RESTATEMENT_BIAS_BY_MODE:
        raise ValueError(f"未知 version_observation_mode: {version_observation_mode}（支持 {sorted(RESTATEMENT_BIAS_BY_MODE)}）")
    if universe_includes_delisted and not delisted_staging_file:
        raise ValueError("universe_includes_delisted=True 时必须提供 delisted_staging_file（契约 §2）")

    tmp_out = out.parent / f".{out.name}.build-{os.getpid()}"
    if tmp_out.exists():
        shutil.rmtree(tmp_out)
    tmp_out.mkdir(parents=True)

    plan: dict[str, tuple[Path, str]] = {}
    source_manifest_sha256s: list[str] = []
    source_manifest_set: set[str] = set()

    def add_item(src: Path, kind: str, rel: str) -> None:
        rel_norm = safe_relative_path(rel)
        if not src.is_file():
            raise FileNotFoundError(f"待封板分片不存在: {src}")
        if rel_norm in plan:
            prev_src, prev_kind = plan[rel_norm]
            if prev_src.resolve() == src.resolve() and prev_kind == kind:
                return
            raise ValueError(f"封板相对路径冲突（不同来源映射到同一 path）: {rel_norm}；请用 --shard SRC:KIND:REL 指定独立路径")
        plan[rel_norm] = (src, kind)

    for sdir_raw in staging_dirs:
        sdir = Path(sdir_raw)
        mpath = sdir / "manifest.json"
        if not mpath.is_file():
            raise SnapshotIntegrityError(f"staging 目录缺 manifest.json: {sdir}")
        sm_sha = sha256_file(mpath)
        if sm_sha not in source_manifest_set:
            source_manifest_set.add(sm_sha)
            source_manifest_sha256s.append(sm_sha)
        sm = load_json_file(mpath)
        for entry in sm.get("files") or []:
            rel_in = safe_relative_path(str(entry["path"]))
            src = sdir / rel_in
            if not src.is_file() or sha256_file(src) != entry.get("sha256"):
                raise SnapshotIntegrityError(f"staging 分片 SHA256 校验未通过，拒绝封板: {sdir}/{rel_in}")
            add_item(src, str(entry["kind"]), rel_in)

    for item in shards:
        if len(item) == 2:
            src_raw, kind = item
            src = Path(src_raw)
            rel = f"{kind}/{src.name}"
        elif len(item) == 3:
            src_raw, kind, rel_raw = item
            src = Path(src_raw)
            rel = str(rel_raw) if rel_raw else f"{kind}/{src.name}"
        else:
            raise ValueError(f"非法 shard 元组（期望 (src, kind[, rel])）: {item}")
        add_item(src, str(kind), rel)

    if panel_npz is not None:
        npz_path = Path(panel_npz)
        np_meta_raw = npz_path.parent / "panel_meta.json"
        npz = np.load(str(npz_path), allow_pickle=False)
        meta: dict[str, Any] = {}
        if "panel_meta_json" in npz:
            raw_meta = npz["panel_meta_json"].item()
            meta = json.loads(raw_meta.decode() if isinstance(raw_meta, (bytes, np.bytes_)) else str(raw_meta))
        elif np_meta_raw.is_file():
            meta = load_json_file(np_meta_raw)
        dates_arr = [str(x).replace("-", "") for x in npz["dates"]]
        codes_arr = [bare_stock_code(x) for x in npz["codes6"]]
        mix = meta.get("raw_source_day_counts") or {}
        if not panel_source_mix:
            panel_source_mix = dict(mix) if mix else {}
        rows_out: list[dict[str, Any]] = []
        n_d, n_c = len(dates_arr), len(codes_arr)
        rc = npz["raw_close"]
        for i in range(n_d):
            iso_d = f"{dates_arr[i][:4]}-{dates_arr[i][4:6]}-{dates_arr[i][6:8]}"
            for j in range(n_c):
                if not np.isfinite(rc[i, j]):
                    continue
                rows_out.append({
                    "trade_date": iso_d, "stock_code": codes_arr[j],
                    "raw_open": float(npz["raw_open"][i, j]) if "raw_open" in npz else None,
                    "raw_high": float(npz["raw_high"][i, j]) if "raw_high" in npz else None,
                    "raw_low": float(npz["raw_low"][i, j]) if "raw_low" in npz else None,
                    "raw_close": float(rc[i, j]),
                    "preclose_raw": float(npz["raw_preclose"][i, j]) if "raw_preclose" in npz else None,
                    "volume": float(npz["volume"][i, j]) if "volume" in npz else None,
                    "amount_wan": float(npz["amount_wan"][i, j]) if "amount_wan" in npz else None,
                    "m_common": float(npz["m_common"][i, j]) if "m_common" in npz else None,
                    "tradestatus": float(npz["tradestatus"][i, j]) if "tradestatus" in npz else 1.0,
                    "is_st": int(npz["is_st"][i, j]) if "is_st" in npz else 0,
                })
        panel_dst = tmp_out / "panel/daily.parquet"
        write_parquet_rows(panel_dst, rows_out)
        add_item(panel_dst, "daily_panel", "panel/daily.parquet")

    files: list[dict[str, Any]] = []
    cal_dates: set[str] = set()
    panel_dates: set[str] = set()
    panel_codes: set[str] = set()
    m_common_vals: list[Any] = []
    panel_min_date: str | None = None
    panel_max_date: str | None = None

    try:
        for rel in sorted(plan):
            src, kind = plan[rel]
            dst = tmp_out / rel
            _link_or_copy(src, dst)
            file_entry: dict[str, Any] = {"path": rel, "kind": kind, "sha256": sha256_file(dst)}
            if dst.suffix.lower() == ".parquet":
                n_rows, cols = parquet_info(dst)
                file_entry["rows"] = n_rows
                file_entry["columns"] = cols
                date_col = next((c for c in ("trade_date", "date") if c in cols), None)
                if date_col and n_rows:
                    b = _col_bounds(dst, date_col)
                    if b:
                        file_entry["date_start"], file_entry["date_end"] = b
                if kind == "trade_calendar" and "trade_date" in cols:
                    for v in _read_col(dst, "trade_date"):
                        iso_v = to_iso_date(v)
                        if date_start and date_end and not (to_iso_date(date_start) <= iso_v <= to_iso_date(date_end)):
                            continue
                        cal_dates.add(iso_v)
                if kind in ("daily_panel", "panel") and "trade_date" in cols and "stock_code" in cols:
                    ds_col = [to_iso_date(v) for v in _read_col(dst, "trade_date")]
                    panel_dates.update(ds_col)
                    if ds_col:
                        mn, mx = min(ds_col), max(ds_col)
                        panel_min_date = mn if panel_min_date is None else min(panel_min_date, mn)
                        panel_max_date = mx if panel_max_date is None else max(panel_max_date, mx)
                    panel_codes.update(bare_stock_code(c) for c in _read_col(dst, "stock_code"))
                    if m_common_sha256 is None and "m_common" in cols:
                        m_common_vals.extend(_read_col(dst, "m_common"))
            else:
                if dst.suffix.lower() == ".json":
                    payload = json.loads(dst.read_text(encoding="utf-8"))
                    file_entry["rows"] = len(payload) if isinstance(payload, list) else 1
                else:
                    file_entry["rows"] = 0
                file_entry["columns"] = []
            files.append(file_entry)

        if not files:
            raise ValueError("封板至少需要非空分片列表（shards / staging_dirs / panel_npz）")

        ds_iso = to_iso_date(date_start) if date_start else panel_min_date
        de_iso = to_iso_date(date_end) if date_end else panel_max_date
        if not ds_iso or not de_iso:
            raise ValueError("缺少 date_start/date_end 且无法从面板分片推导")
        if ds_iso > de_iso:
            raise ValueError(f"date_start > date_end: {ds_iso} > {de_iso}")
        if not allow_holdout_window and de_iso.replace("-", "") >= HOLDOUT_START_YMD:
            raise ValueError(f"快照窗口上界 {de_iso} 进入 Holdout（>={HOLDOUT_START_YMD}）；如确需显式 --allow-holdout-window")

        # 日历有而面板缺失的交易日 → coverage_gaps
        auto_gaps: list[dict[str, Any]] = []
        if cal_dates and panel_dates is not None:
            missing = sorted(d for d in (cal_dates - panel_dates) if ds_iso <= d <= de_iso)
            # 用交易日历相邻顺序合并连续缺失（而非自然日相邻，跨周末段也能合为一段）
            runs_idx: list[tuple[str, str]] = []
            cal_sorted = sorted(d for d in cal_dates if ds_iso <= d <= de_iso)
            cal_pos = {d: i for i, d in enumerate(cal_sorted)}
            if missing:
                rs = rp = missing[0]
                for m in missing[1:]:
                    if cal_pos[m] == cal_pos[rp] + 1:
                        rp = m
                    else:
                        runs_idx.append((rs, rp))
                        rs = rp = m
                runs_idx.append((rs, rp))
            for s, e in runs_idx:
                auto_gaps.append({"start": s, "end": e, "reason": "missing_panel_trade_dates", "dataset": "daily_panel"})

        gaps: list[dict[str, Any]] = []
        seen_gap: set[tuple[str, str, str]] = set()
        for g in list(coverage_gaps or []) + auto_gaps:
            gs, ge = to_iso_date(g["start"]), to_iso_date(g["end"])
            reason = str(g.get("reason") or "coverage_gap")
            key = (gs, ge, reason)
            if key in seen_gap:
                continue
            seen_gap.add(key)
            gaps.append({"start": gs, "end": ge, "reason": reason, "dataset": str(g.get("dataset") or "daily_panel")})
        gaps.sort(key=lambda x: (x["start"], x["end"], x["reason"]))

        row_counts: dict[str, int] = {}
        for f in files:
            row_counts[f["kind"]] = row_counts.get(f["kind"], 0) + int(f["rows"])
        row_counts = dict(sorted(row_counts.items()))
        total_rows = sum(int(f["rows"]) for f in files)
        assert sum(row_counts.values()) == total_rows

        if universe_codes is not None:
            uc_sorted = sorted({bare_stock_code(c) for c in universe_codes})
        elif panel_codes:
            uc_sorted = sorted(panel_codes)
        else:
            uc_sorted = []

        delisted_ref: dict[str, Any] | None = None
        if delisted_staging_file is not None:
            dsrc = Path(delisted_staging_file)
            drel = f"delisted/delisted_staging{dsrc.suffix or '.json'}"
            _link_or_copy(dsrc, tmp_out / drel)
            delisted_ref = {
                "uri": drel,
                "sha256": sha256_file(tmp_out / drel),
                "as_of_date": to_iso_date(delisted_as_of_date) if delisted_as_of_date else de_iso,
            }

        if m_common_sha256 is None:
            m_common_sha256 = canonical_sha256(m_common_vals)
        if m_t_source_snapshot_sha256 is None:
            adj_shas = sorted(f["sha256"] for f in files if f["kind"] in ("adjust_factor", "adj_factor"))
            m_t_source_snapshot_sha256 = canonical_sha256(adj_shas) if adj_shas else m_common_sha256

        manifest: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "snapshot_version": str(snapshot_version),
            "date_start": ds_iso, "date_end": de_iso,
            "price_common_anchor_date": to_iso_date(price_common_anchor_date),
            "price_scale_policy_version": price_scale_policy_version,
            "universe_rule_version": universe_rule_version,
            "universe_codes_sha256": canonical_sha256(uc_sorted),
            "universe_includes_delisted": bool(universe_includes_delisted),
            "delisted_staging_ref": delisted_ref,
            "files": sorted(files, key=lambda f: f["path"]),
            "row_counts": row_counts,
            "coverage_gaps": gaps,
            "m_common_sha256": m_common_sha256,
            "m_t_source": m_t_source,
            "m_t_source_snapshot_sha256": m_t_source_snapshot_sha256,
            "panel_source_mix": dict(panel_source_mix or {}),
            "source_manifest_sha256s": sorted(source_manifest_sha256s),
            "report_type_priority": [str(x) for x in report_type_priority],
            "version_observation_mode": version_observation_mode,
            "restatement_bias": RESTATEMENT_BIAS_BY_MODE[version_observation_mode],
            "partial_test_mode": bool(partial_test_mode),
            "created_at": datetime.now(UTC).isoformat(),
        }
        manifest["input_data_version"] = compute_input_data_version(manifest)
        atomic_write_json(tmp_out / "manifest.json", manifest)
        os.rename(tmp_out, out)
    finally:
        if tmp_out.exists():
            shutil.rmtree(tmp_out, ignore_errors=True)

    return {
        "ok": True, "out_dir": str(out), "input_data_version": manifest["input_data_version"],
        "files": len(files), "total_rows": sum(int(f["rows"]) for f in files), "manifest": manifest,
    }


def verify_input_snapshot(snapshot_dir: str | Path) -> dict[str, Any]:
    """纯只读复核：22 键齐全、`input_data_version` 重算、逐文件 SHA256/行数/列名与 row_counts 自洽。"""
    root = Path(snapshot_dir)
    mpath = root / "manifest.json"
    if not mpath.is_file():
        raise SnapshotIntegrityError(f"快照 manifest.json 不存在: {root}")
    try:
        manifest = load_json_file(mpath)
    except json.JSONDecodeError as exc:
        raise SnapshotIntegrityError(f"manifest.json 不是合法 JSON: {exc}") from exc
    if manifest.get("schema_version") != SCHEMA_VERSION:
        raise SnapshotIntegrityError(f"schema_version 非 {SCHEMA_VERSION}: {manifest.get('schema_version')}")
    missing_keys = [k for k in INPUT_DATA_VERSION_PAYLOAD_KEYS if k not in manifest]
    if missing_keys:
        raise SnapshotIntegrityError(f"manifest 缺契约字段: {missing_keys}")

    expected_idv = compute_input_data_version(manifest)
    if expected_idv != manifest.get("input_data_version"):
        raise SnapshotIntegrityError(f"input_data_version 重算不符（期望 {expected_idv}，记录 {manifest.get('input_data_version')}）")

    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise SnapshotIntegrityError("manifest files 为空或非列表")
    paths = [str(f.get("path", "")) for f in files]
    if paths != sorted(paths):
        raise SnapshotIntegrityError("manifest files 未按相对 path 排序")

    root_res = root.resolve()
    recomputed_counts: dict[str, int] = {}
    for entry in files:
        rel = safe_relative_path(str(entry["path"]))
        target = (root / rel).resolve()
        if not str(target).startswith(str(root_res) + os.sep) or target == root_res:
            raise SnapshotIntegrityError(f"文件路径越出快照根目录: {rel}")
        if not target.is_file():
            raise SnapshotIntegrityError(f"分片缺失: {rel}")
        actual_sha = sha256_file(target)
        if actual_sha != entry.get("sha256"):
            raise SnapshotIntegrityError(f"分片 SHA256 不符（疑似篡改）: {rel}")
        if target.suffix.lower() == ".parquet":
            n_rows, cols = parquet_info(target)
            if int(entry.get("rows", -1)) != n_rows:
                raise SnapshotIntegrityError(f"分片行数不符: {rel}（manifest={entry.get('rows')}, 实际={n_rows}）")
            if entry.get("columns") and list(entry["columns"]) != cols:
                raise SnapshotIntegrityError(f"分片列结构不符: {rel}")
        kind = str(entry["kind"])
        recomputed_counts[kind] = recomputed_counts.get(kind, 0) + int(entry["rows"])

    if manifest.get("row_counts") != dict(sorted(recomputed_counts.items())):
        raise SnapshotIntegrityError("row_counts 与分片行数聚合不一致")

    return {
        "ok": True, "out_dir": str(snapshot_dir),
        "input_data_version": expected_idv, "files_verified": len(files),
    }
