"""T3 因子值存储与 CLI 测试的共享输入快照/配方 fixture 构造器（纯本地 Parquet/JSON）。"""
from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import polars as pl

from qstock_factor import constants
from qstock_factor.domain import contracts
from tests.support.factor_fixtures import make_valid_manifest

# 与 docs/factor-input-snapshot-contract.md §2/§3 完全一致的 22 个身份载荷键（独立字面清单）
EXPECTED_INPUT_HASH_KEYS = [
    "coverage_gaps",
    "date_end",
    "date_start",
    "delisted_staging_ref",
    "files",
    "m_common_sha256",
    "m_t_source",
    "m_t_source_snapshot_sha256",
    "panel_source_mix",
    "partial_test_mode",
    "price_common_anchor_date",
    "price_scale_policy_version",
    "report_type_priority",
    "restatement_bias",
    "row_counts",
    "schema_version",
    "snapshot_version",
    "source_manifest_sha256s",
    "universe_codes_sha256",
    "universe_includes_delisted",
    "universe_rule_version",
    "version_observation_mode",
]


def _sha_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> str:
    return _sha_bytes(path.read_bytes())


def _business_dates(start: date, count: int) -> list[str]:
    out: list[str] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def build_input_snapshot_fixture(
    root: Path,
    *,
    n_stocks: int = 8,
    n_days: int = 280,
    partial_test_mode: bool = False,
    price_shift: float = 0.0,
    m_break: bool = True,
) -> dict[str, Any]:
    """在 `root` 生成符合 T1 `factor_input_snapshot_manifest/v1` 契约的 Parquet 输入快照。"""

    dates = _business_dates(date(2010, 12, 22), n_days)
    codes = [f"60{str(1000 + i).zfill(4)}" for i in range(n_stocks)]
    # 保证日期均在非 Holdout 区间
    assert max(dates) < "2022-01-04"

    rows: list[dict[str, Any]] = []
    for t, d in enumerate(dates):
        m_row = (0.5 if (m_break and t >= 90) else 1.0) * 1.0
        for j, code in enumerate(codes):
            suspended = (t == 120 and j == 1) or (t == 45 and j == 2)
            base_p = 20.0 + price_shift + 0.02 * t + 0.1 * j
            raw_c = (base_p + price_shift) / (m_row if m_break else 1.0)  # 除权时 raw 反向缩放保持 qfq 连续
            if suspended:
                rows.append({
                    "trade_date": d, "stock_code": code,
                    "raw_open": None, "raw_high": None, "raw_low": None, "raw_close": None,
                    "volume": 0.0, "amount_wan": 0.0, "preclose_raw": base_p / m_row,
                    "m_common": m_row, "tradestatus": 0, "is_st": False,
                })
                continue
            raw_c = raw_c * (1.0 + 0.0005 * j)
            is_st = (j == 5 and 20 <= t < 40)
            rows.append({
                "trade_date": d, "stock_code": code,
                "raw_open": raw_c * 0.995, "raw_high": raw_c * 1.01, "raw_low": raw_c * 0.99, "raw_close": raw_c,
                "volume": 1_000_000.0, "amount_wan": 1_000_000.0 * raw_c / 10000.0,
                "preclose_raw": raw_c - 0.01,
                "m_common": m_row, "tradestatus": 1, "is_st": is_st,
            })

    panel_rel = "panel/daily.parquet"
    panel_path = root / panel_rel
    panel_path.parent.mkdir(parents=True, exist_ok=True)
    df = pl.DataFrame(rows).sort(["trade_date", "stock_code"])
    df.write_parquet(panel_path, compression="zstd")
    file_entry = {
        "path": panel_rel,
        "rows": df.height,
        "sha256": _sha_file(panel_path),
        "columns": df.columns,
        "kind": "daily_panel",
        "date_start": min(dates),
        "date_end": max(dates),
    }
    sorted_codes = sorted(codes)
    manifest: dict[str, Any] = {
        "schema_version": "factor_input_snapshot_manifest/v1",
        "snapshot_version": "1.0.0",
        "files": [file_entry],
        "row_counts": {"daily_panel": df.height},
        "date_start": min(dates),
        "date_end": max(dates),
        "universe_rule_version": constants.UNIVERSE_RULE_VERSION,
        "universe_codes_sha256": constants.canonical_sha256(sorted_codes),
        "universe_includes_delisted": False,
        "delisted_staging_ref": None,
        "price_scale_policy_version": "input_base_400_v1",
        "price_common_anchor_date": dates[0],
        "m_t_source": "fixture_foreAdjustFactor",
        "m_t_source_snapshot_sha256": _sha_bytes(b"fixture m source"),
        "m_common_sha256": _sha_bytes(b"fixture m_common"),
        "version_observation_mode": "single_f_ann_date_observed_only",
        "restatement_bias": "possible_unobserved_in_place_revision",
        "report_type_priority": ["1"],
        "panel_source_mix": {"fixture_days": n_days},
        "partial_test_mode": partial_test_mode,
        "coverage_gaps": [],
        "source_manifest_sha256s": [],
        "created_at": "2026-12-27T00:00:00Z",
    }
    # 独立按字面 21 键组载荷计算，不调用生产 compute_input_data_version，避免循环自证
    identity_payload = {k: manifest[k] for k in EXPECTED_INPUT_HASH_KEYS}
    assert len(EXPECTED_INPUT_HASH_KEYS) == 22
    assert set(identity_payload) == set(EXPECTED_INPUT_HASH_KEYS)
    manifest["input_data_version"] = constants.canonical_sha256(identity_payload)
    manifest_path = root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {
        "dir": root,
        "manifest_path": manifest_path,
        "manifest": manifest,
        "dates": dates,
        "codes": codes,
    }


def write_factor_set_manifest_for(
    root: Path,
    factor_ids: list[str],
    *,
    tag: str = "m1",
    approval_status: str = "candidate",
) -> tuple[Path, dict[str, Any]]:
    sub = root / f"manifest_{tag}"
    sub.mkdir(parents=True, exist_ok=True)
    m = make_valid_manifest(sub)
    m["factor_ids"] = list(factor_ids)
    m["excluded_factors"] = []
    m["exclusion_reason"] = None
    m["approval"]["status"] = approval_status
    if approval_status == "draft":
        m["approval"]["approved_by"] = None
        m["approval"]["approved_at"] = None
    contracts.refresh_hashes(m)
    path = sub / "factor_set.json"
    path.write_text(json.dumps(m, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    assert contracts.validate_manifest(m, ref_base_dir=sub, check_files=True) == []
    return path, m
