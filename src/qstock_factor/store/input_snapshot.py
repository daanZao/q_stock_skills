"""外部冻结因子输入快照 `factor_input_snapshot_manifest/v1` 只读加载与完整性核验。

只消费本地 Parquet/JSON（零 PG、零上游网络）。字段口径遵循 T1 冻结的
`docs/factor-input-snapshot-contract.md`，把面板行组装为 `FactorInputArrays`（T, N）矩阵。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from ..domain.contracts import compute_input_data_version
from ..domain.engine import FactorInputArrays
from ..domain.universe import bare_stock_code
from ..errors import FactorCliError
from .runs import sha256_file


@dataclass
class LoadedInputSnapshot:
    manifest: dict[str, Any]
    manifest_path: Path
    manifest_sha256: str
    input_data_version: str
    arrays: FactorInputArrays
    trade_dates: tuple[str, ...]
    stock_codes: tuple[str, ...]


def _norm_date_iso(value: Any) -> str:
    if isinstance(value, date):
        return value.isoformat()
    s = str(value).strip()
    if "-" in s:
        return s[:10]
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    raise ValueError(f"无法识别 trade_date 格式: {value!r}")


def load_input_snapshot(
    input_snapshot: str | Path,
    *,
    allow_partial: bool = False,
) -> LoadedInputSnapshot:
    """加载并校验输入快照：`manifest` Schema 版本、逐文件 SHA/行数、`input_data_version` 与分区唯一性。"""
    p = Path(input_snapshot)
    manifest_path = (p / "manifest.json") if p.is_dir() else p
    if not manifest_path.is_file():
        raise FactorCliError("input_snapshot_not_ready", f"输入快照 manifest.json 不存在: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FactorCliError("input_snapshot_not_ready", f"输入快照 manifest 不可解析: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("schema_version") != "factor_input_snapshot_manifest/v1":
        raise FactorCliError("input_snapshot_not_ready", "manifest schema_version 非 factor_input_snapshot_manifest/v1")

    if manifest.get("partial_test_mode") is True and not allow_partial:
        raise FactorCliError("partial_snapshot_forbidden", "正式模式禁止加载 partial_test_mode=true 的输入快照")

    base_dir = manifest_path.resolve().parent
    file_entries = manifest.get("files")
    if not isinstance(file_entries, list) or not file_entries:
        raise FactorCliError("input_snapshot_not_ready", "输入快照 files 列表缺失或为空")

    parquet_panel_paths: list[Path] = []
    for entry in file_entries:
        rel = str(entry.get("path", ""))
        target = (base_dir / rel).resolve()
        if not target.is_relative_to(base_dir):
            raise FactorCliError("input_snapshot_integrity_error", f"快照文件路径越界: {rel}")
        if not target.is_file():
            raise FactorCliError("input_snapshot_integrity_error", f"快照分片缺失: {rel}")
        actual_sha = sha256_file(target)
        if actual_sha != entry.get("sha256"):
            raise FactorCliError("input_snapshot_integrity_error", f"分片 SHA256 不符: {rel}")
        if target.suffix.lower() == ".parquet":
            num_rows = pq.ParquetFile(str(target)).metadata.num_rows
            if "rows" in entry and int(entry["rows"]) != int(num_rows):
                raise FactorCliError("input_snapshot_integrity_error", f"分片行数与 manifest 不符: {rel}")
            schema_cols = pq.read_schema(str(target)).names
            if "trade_date" in schema_cols and "stock_code" in schema_cols and (
                "raw_close" in schema_cols or "close" in schema_cols
            ):
                parquet_panel_paths.append(target)

    if not parquet_panel_paths:
        raise FactorCliError("input_snapshot_not_ready", "输入快照缺少含 trade_date/stock_code/raw_close 的日频面板分片")

    try:
        expected_idv = compute_input_data_version(manifest)
    except (KeyError, TypeError, ValueError) as exc:
        raise FactorCliError("input_snapshot_not_ready", f"input_data_version 身份载荷字段不完整: {exc}") from exc
    if expected_idv != manifest.get("input_data_version"):
        raise FactorCliError("input_snapshot_integrity_error", f"input_data_version 重算不符: {expected_idv}")

    frames = [pl.read_parquet(str(p_parquet)) for p_parquet in sorted(parquet_panel_paths)]
    df = pl.concat(frames, how="diagonal_relaxed")

    d_iso = [_norm_date_iso(v) for v in df["trade_date"].to_list()]
    codes_bare = [bare_stock_code(v) for v in df["stock_code"].to_list()]
    keys = set(zip(d_iso, codes_bare))
    if len(keys) != len(d_iso):
        raise FactorCliError("input_snapshot_not_ready", "输入快照面板存在重复 (trade_date, stock_code) 主键行")

    trade_dates = tuple(sorted(set(d_iso)))
    stock_codes = tuple(sorted(set(codes_bare)))
    T, N = len(trade_dates), len(stock_codes)
    d_map = {d: i for i, d in enumerate(trade_dates)}
    c_map = {c: i for i, c in enumerate(stock_codes)}
    ti = np.array([d_map[d] for d in d_iso], dtype=np.int64)
    ci = np.array([c_map[c] for c in codes_bare], dtype=np.int64)

    def take(cands: tuple[str, ...]) -> np.ndarray | None:
        for name in cands:
            if name in df.columns:
                vals = df[name].cast(pl.Float64, strict=False).to_numpy(allow_copy=True)
                out = np.full((T, N), np.nan, dtype=np.float64)
                out[ti, ci] = vals
                return out
        return None

    raw_close = take(("raw_close", "close"))
    if raw_close is None:
        raise FactorCliError("input_snapshot_not_ready", "面板缺 raw_close 列")
    raw_open = take(("raw_open", "open"))
    raw_high = take(("raw_high", "high"))
    raw_low = take(("raw_low", "low"))
    volume = take(("volume",))
    amount = take(("amount_wan", "amount"))
    if any(x is None for x in (raw_open, raw_high, raw_low, volume, amount)):
        raise FactorCliError("input_snapshot_not_ready", "面板缺 OHLC/volume/amount 必要列")
    # 若 amount 来自元列（amount_unit=yuan 或未命名的 amount 且 manifest 声明 yuan）折算万元
    assert raw_open is not None and raw_high is not None and raw_low is not None
    assert volume is not None and amount is not None
    amount_wan: np.ndarray = amount
    if "amount_wan" not in df.columns and manifest.get("amount_unit") == "yuan":
        amount_wan = amount / 10000.0

    m_common = take(("m_common", "m_t"))
    if m_common is None:
        raise FactorCliError("input_snapshot_not_ready", "面板缺 m_common（复权乘数）列")
    preclose_raw = take(("preclose_raw", "preclose"))
    ts = take(("tradestatus",))
    if ts is None:
        ts = np.where(np.isfinite(raw_close), 1.0, 0.0)
    is_st_f = take(("is_st",))
    is_st = (is_st_f > 0.5) if is_st_f is not None else np.zeros((T, N), dtype=bool)

    arrays = FactorInputArrays(
        raw_open=raw_open, raw_high=raw_high, raw_low=raw_low, raw_close=raw_close,
        m_common=m_common, volume=volume, amount_wan=amount_wan, preclose_raw=preclose_raw,
        tradestatus=ts, is_st=is_st, stock_codes=stock_codes, trade_dates=trade_dates,
    )
    return LoadedInputSnapshot(
        manifest=manifest,
        manifest_path=manifest_path,
        manifest_sha256=sha256_file(manifest_path),
        input_data_version=expected_idv,
        arrays=arrays,
        trade_dates=trade_dates,
        stock_codes=stock_codes,
    )
