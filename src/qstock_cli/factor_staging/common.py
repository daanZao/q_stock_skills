"""外部 staging / 输入快照封板共享原语（#462 D0，纯函数、零上游、零 PG）。

注意：本包只被外部数据获取侧工具使用，不 import `qstock_factor` 或 `qstock_mcp`
（跨包静态门禁）；22 键哈希口径与 `docs/factor-input-snapshot-contract.md` §3 及
`qstock_factor.domain.contracts.compute_input_data_version` 保持一致，由测试双向断言。
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "factor_input_snapshot_manifest/v1"
STAGING_MANIFEST_SCHEMA = "factor_staging_output/v1"
HOLDOUT_START_YMD = "20220104"
MIN_THROTTLE_INTERVAL_S = 0.4
DEFAULT_THROTTLE_INTERVAL_S = 0.5

FINANCIAL_APIS = ("income", "balancesheet", "cashflow")
TUSHARE_APIS = (
    *FINANCIAL_APIS,
    "daily_basic",
    "adj_factor",
    "index_weight",
    "namechange",
    "stock_basic",
)

RAW_14_FIELDS: tuple[str, ...] = (
    "date", "code", "open", "high", "low", "close", "preclose",
    "volume", "amount", "adjustflag", "turn", "tradestatus", "pctChg", "isST",
)
ADJUST_FACTOR_5_FIELDS: tuple[str, ...] = (
    "code", "dividOperateDate", "foreAdjustFactor", "backAdjustFactor", "adjustFacto",
)

RESTATEMENT_BIAS_BY_MODE: dict[str, str] = {
    "multi_version_f_ann_date": "multi_version_pit_filtered",
    "single_f_ann_date_observed_only": "possible_unobserved_in_place_revision",
}

INPUT_DATA_VERSION_PAYLOAD_KEYS: tuple[str, ...] = (
    "coverage_gaps", "date_end", "date_start", "delisted_staging_ref", "files",
    "m_common_sha256", "m_t_source", "m_t_source_snapshot_sha256", "panel_source_mix",
    "partial_test_mode", "price_common_anchor_date", "price_scale_policy_version",
    "report_type_priority", "restatement_bias", "row_counts", "schema_version",
    "snapshot_version", "source_manifest_sha256s", "universe_codes_sha256",
    "universe_includes_delisted", "universe_rule_version", "version_observation_mode",
)

_NON_BUSINESS_FIELDS = frozenset({"report_date_ms", "_input_row_ordinal"})
_REDACT = "***REDACTED***"


class FactorStagingError(Exception):
    """运行期 staging/封板错误（CLI 捕获后输出单 JSON 并 exit 1）。"""


class ContentValidationError(FactorStagingError):
    """上游返回内容未通过校验（写 content_validation_failed 收据后停止，不自动重试）。"""


class ContentValidationRefusalError(FactorStagingError):
    """发现未人工核查的 content_validation_failed 收据，拒绝自动重抓。"""


class PermissionOrQuotaError(FactorStagingError):
    """权限/积分/频率配额错误：立即停止批次，不重试。"""


class SnapshotIntegrityError(FactorStagingError):
    """输入快照 --verify 完整性校验失败。"""


def mask_secret(text: str, secret: str | None) -> str:
    s = str(text)
    if secret:
        s = s.replace(secret, _REDACT)
    # 同时脱敏 DSN 内嵌密码，避免连接错误把口令写进 stdout/收据
    s = re.sub(r"(://[^:/\s@]+:)[^@\s]+(@)", r"\1" + _REDACT + r"\2", s)
    return s


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def canonical_sha256(obj: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def compute_input_data_version(manifest: Mapping[str, Any]) -> str:
    """按契约 §3 计算内容身份哈希（只取 22 个身份键，files 按相对 path 排序）。"""
    payload = {k: copy.deepcopy(manifest[k]) for k in INPUT_DATA_VERSION_PAYLOAD_KEYS}
    payload["files"] = sorted(payload["files"], key=lambda item: item["path"])
    return canonical_sha256(payload)


def atomic_write_bytes(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def atomic_write_json(path: Path, obj: Any) -> None:
    atomic_write_bytes(path, (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8"))


def load_json_file(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def to_iso_date(value: Any) -> str:
    """YYYYMMDD / YYYY-MM-DD / date / datetime → YYYY-MM-DD（空值返回 ''）。"""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()[:10]
    s = str(value).strip()
    if not s or s.lower() in ("none", "nan", "nat"):
        return ""
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    if len(s) >= 8 and s[:8].isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    raise ValueError(f"无法识别日期值: {value!r}")


def to_ymd(value: Any) -> str:
    iso = to_iso_date(value)
    return iso.replace("-", "") if iso else ""


def bare_stock_code(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if "." in s:
        left, right = s.split(".", 1)
        s = right if len(left) == 2 and left.isalpha() else left
    elif len(s) > 2 and s[:2] in ("sh", "sz", "bj") and s[2:].isdigit():
        s = s[2:]
    if len(s) != 6 or not s.isdigit():
        raise ValueError(f"无法规范化为 6 位股票代码: {raw!r}")
    return s


def _to_python(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return str(v) if (math.isnan(v) or math.isinf(v)) else v
    if hasattr(v, "item") and callable(v.item):
        try:
            return _to_python(v.item())
        except ValueError:
            pass
    if isinstance(v, date):
        return v.isoformat()
    return v if isinstance(v, (dict, list)) else str(v)


def canonical_business_json(row: Mapping[str, Any]) -> str:
    """与 `qstock_factor.risk.financials.canonical_business_json` 字段口径一致的业务载荷序列化。"""
    out: dict[str, Any] = {}
    for k, v in row.items():
        if k in _NON_BUSINESS_FIELDS or k is None:
            continue
        key = str(k)
        if key in ("ts_code", "stock_code"):
            try:
                out[key] = bare_stock_code(v)
            except (ValueError, TypeError):
                out[key] = str(v)
        elif key in ("end_date", "f_ann_date", "ann_date", "first_disclosure_date"):
            out[key] = to_iso_date(v)
        elif key == "report_type":
            out[key] = "" if v is None else str(v)
        else:
            out[key] = _to_python(v)
    return json.dumps(out, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def dedup_financial_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    report_type_priority: Sequence[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """按 `(ts_code, end_date, report_type, f_ann_date)` 全字段 canonical JSON 去重与冲突计数。

    - `report_type_priority` 非空时仅保留优先序内的 `report_type`（字符串比较），其余计入
      `non_priority_report_type_rows` 披露；为 `None` 时不过滤（调用方已过滤或保留全部）。
    - 同一精确四元组下，相同 canonical JSON 去重并计 `identical_duplicates`；存在多个不同
      canonical JSON 时计入一次 `duplicate_key_conflicts` 并取 canonical JSON 字典序最小行。
    """
    prio = {str(x) for x in report_type_priority} if report_type_priority is not None else None
    non_priority = 0
    groups: dict[tuple[str, str, str, str], dict[str, dict[str, Any]]] = {}
    row_counts: dict[tuple[str, str, str, str], int] = {}
    identical_extra = 0

    for raw in rows:
        norm = {str(k): _to_python(v) for k, v in raw.items() if k is not None}
        code_raw = norm.get("ts_code", norm.get("stock_code"))
        try:
            code = bare_stock_code(code_raw)
        except (ValueError, TypeError):
            code = str(code_raw or "")
        end_iso = to_iso_date(norm.get("end_date"))
        f_ann_iso = to_iso_date(norm.get("f_ann_date")) if norm.get("f_ann_date") not in (None, "") else (to_iso_date(norm.get("ann_date")) if norm.get("ann_date") not in (None, "") else "")
        rt = "" if norm.get("report_type") is None else str(norm.get("report_type"))
        if prio is not None and rt not in prio:
            non_priority += 1
            continue
        norm["ts_code"] = code
        norm["end_date"] = end_iso
        if f_ann_iso:
            norm["f_ann_date"] = f_ann_iso
        norm["report_type"] = rt
        key = (code, end_iso, rt, f_ann_iso)
        cjson = canonical_business_json(norm)
        row_counts[key] = row_counts.get(key, 0) + 1
        slot = groups.setdefault(key, {})
        if cjson in slot:
            identical_extra += 1
        else:
            slot[cjson] = norm

    conflicts = sum(1 for key in groups if len(groups[key]) > 1)
    out_rows: list[dict[str, Any]] = []
    for key in sorted(groups):
        min_cjson = min(groups[key])
        chosen = dict(groups[key][min_cjson])
        chosen["stock_code"] = key[0]
        out_rows.append(chosen)
    stats = {
        "input_rows": len(rows),
        "deduped_rows": len(out_rows),
        "identical_duplicates": identical_extra,
        "duplicate_key_conflicts": conflicts,
        "non_priority_report_type_rows": non_priority,
    }
    return out_rows, stats


def validate_throttle_interval(min_interval_s: float, *, floor_s: float = MIN_THROTTLE_INTERVAL_S) -> float:
    import math

    val = float(min_interval_s)
    if math.isnan(val) or math.isinf(val) or val < floor_s:
        raise ValueError(f"Tushare 请求最小间隔 {min_interval_s} 低于硬下限 {floor_s}s（#462 纪律：默认 ≥0.5s、硬下限 ≥0.4s）")
    return val


def write_parquet_rows(path: Path, rows: Sequence[Mapping[str, Any]], *, columns: Sequence[str] | None = None) -> tuple[int, list[str]]:
    """惰性加载 pyarrow 写 Parquet（默认 snappy、确定性列序），返回 (行数, 列名列表)。"""
    import pyarrow as pa  # type: ignore[import-untyped]
    import pyarrow.parquet as pq  # type: ignore[import-untyped]

    path.parent.mkdir(parents=True, exist_ok=True)
    norm_rows = [{k: _to_python(v) for k, v in r.items()} for r in rows]
    cols = list(columns) if columns is not None else sorted({k for r in norm_rows for k in r})
    columns_data = {c: [r.get(c) for r in norm_rows] for c in cols}
    schema = pa.schema([(c, pa.string()) for c in cols]) if not norm_rows else None
    table = pa.Table.from_pydict(columns_data, schema=schema)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        pq.write_table(table, tmp, compression="snappy")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return table.num_rows, list(table.column_names)


def parquet_info(path: Path) -> tuple[int, list[str]]:
    import pyarrow.parquet as pq  # type: ignore[import-untyped]

    pf = pq.ParquetFile(str(path))
    return int(pf.metadata.num_rows), list(pf.schema_arrow.names)


def safe_relative_path(rel: str) -> str:
    from pathlib import PurePosixPath

    if not rel or "\\" in rel:
        raise ValueError(f"非法快照相对路径: {rel!r}")
    p = PurePosixPath(rel)
    if p.is_absolute() or ".." in p.parts or "." == rel:
        raise ValueError(f"非法快照相对路径（含越界或绝对路径）: {rel!r}")
    return str(p)


def sorted_unique(values: Iterable[str]) -> list[str]:
    return sorted(set(values))
