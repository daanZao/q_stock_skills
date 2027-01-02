"""财报 PIT 可见性、去重与 TTM 派生（Spec #459 §5.1.4，Spec 03 固定规则）。"""
from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

import numpy as np
import polars as pl

from qstock_factor.domain.universe import bare_stock_code

RESTATEMENT_BIAS_BY_MODE: dict[str, str] = {
    "multi_version_f_ann_date": "multi_version_pit_filtered",
    "single_f_ann_date_observed_only": "possible_unobserved_in_place_revision",
}

# 不参与业务载荷比较的审计/内部元数据字段
_NON_BUSINESS_FIELDS = frozenset({"report_date_ms", "_input_row_ordinal"})


def to_iso_date(value: Any) -> str:
    """将 YYYYMMDD / YYYY-MM-DD / datetime / date / polars Date 统一为 YYYY-MM-DD。"""
    if value is None:
        return ""
    if isinstance(value, date):
        return value.isoformat()[:10]
    s = str(value).strip()
    if not s or s.lower() in ("none", "nan", "nat"):
        return ""
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    if len(s) >= 8 and s[:8].isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    raise ValueError(f"unrecognized date value: {value!r}")


def _statutory_deadline_next_day(end_iso: str) -> str:
    """降级单值表缺首披露日时的法定截止日次日兜底（Q1→05-01、中报→09-01、Q3→11-01、年报→次年 05-01）。"""
    y = int(end_iso[:4])
    md = end_iso[5:10]
    if md == "03-31":
        return f"{y}-05-01"
    if md == "06-30":
        return f"{y}-09-01"
    if md == "09-30":
        return f"{y}-11-01"
    if md == "12-31":
        return f"{y + 1}-05-01"
    return ""


def _to_python(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, (np.integer, np.floating, np.bool_)):
        return v.item()
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return str(v)
    if isinstance(v, date):
        return v.isoformat()
    return v


def canonical_business_json(row: Mapping[str, Any]) -> str:
    """字段名排序后的 canonical JSON（NaN/Infinity 转为稳定字符串，供并列冲突确定性选行）。"""
    out: dict[str, Any] = {}
    for k, v in row.items():
        if k in _NON_BUSINESS_FIELDS:
            continue
        key = str(k)
        if key in ("ts_code", "stock_code"):
            try:
                out[key] = bare_stock_code(str(v))
            except (ValueError, TypeError):
                out[key] = str(v)
        elif key in ("end_date", "f_ann_date", "ann_date", "first_disclosure_date"):
            out[key] = to_iso_date(v)
        elif key == "report_type":
            out[key] = "" if v is None else str(v)
        else:
            out[key] = _to_python(v)
    return json.dumps(out, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _norm_code(raw: Any) -> str:
    if raw is None:
        return ""
    try:
        return bare_stock_code(str(raw))
    except (ValueError, TypeError):
        s = str(raw).strip()
        return s[:6] if len(s) >= 6 and s[:6].isdigit() else s


class FinancialStatementIndex:
    """按 (股票, 报告期) 预索引的财报 PIT 视图。

    - 可见性主门控严格为 `f_ann_date <= t`（含 t 当日）；绝不使用 `report_date_ms` 或仅凭 `ann_date`。
    - 若表内完全没有 `f_ann_date` 但提供 `first_disclosure_date`，退化为用 `first_disclosure_date <= t`
      并在 `using_first_disclosure_fallback=True` 明示（对应 latest-only 表口径）。
    - 优先级：先取 `report_type_priority` 中序号最小的已可见 report_type，再取其中最大 `f_ann_date`，
      同键多条业务不同值按 canonical JSON 升序取第一行，并计入 `n_duplicate_key_conflicts`。
    """

    def __init__(
        self,
        df: pl.DataFrame | Sequence[Mapping[str, Any]] | None,
        report_type_priority: Sequence[str] = ("1",),
    ) -> None:
        self.report_type_priority: tuple[str, ...] = tuple(str(x) for x in report_type_priority) or ("1",)
        self._prio_rank = {rt: i for i, rt in enumerate(self.report_type_priority)}
        if df is None:
            raw_rows: list[dict[str, Any]] = []
        elif isinstance(df, pl.DataFrame):
            raw_rows = df.to_dicts()
        else:
            raw_rows = [dict(r) for r in df]

        # 探测是否走降级单值表路径：全表没有任何非空 f_ann_date（主路径缺 f_ann_date 的行绝不降级可见）
        has_f_ann = any(r.get("f_ann_date") is not None and str(r.get("f_ann_date")).strip() != "" for r in raw_rows)
        self.using_first_disclosure_fallback: bool = not has_f_ann

        # (code, end_iso) -> list of (priority_rank, eff_ann_iso, canonical_json, row)
        self._by_key: dict[tuple[str, str], list[tuple[int, str, str, dict[str, Any]]]] = {}
        # (code, end_iso, report_type, eff_ann_iso) -> set of canonical payloads (冲突统计)
        conflict_groups: dict[tuple[str, str, str, str], set[str]] = {}
        cg_row_counts: dict[tuple[str, str, str, str], int] = {}
        # 记录每个桶去重后选中的行（仅规范化后的行字典，避免非字符串键进 JSON）
        dedup_buckets: dict[tuple[str, str, int, str], dict[str, tuple[str, dict[str, Any]]]] = {}

        for ordinal, raw in enumerate(raw_rows):
            norm = {_norm_key(k): v for k, v in raw.items() if k is not None}
            code = _norm_code(norm.get("ts_code", norm.get("stock_code")))
            if not code:
                continue
            end_iso = to_iso_date(norm.get("end_date"))
            if not end_iso:
                continue
            f_ann_raw = norm.get("f_ann_date")
            eff_ann = to_iso_date(f_ann_raw)
            if not eff_ann and self.using_first_disclosure_fallback:
                eff_ann = to_iso_date(norm.get("first_disclosure_date")) or _statutory_deadline_next_day(end_iso)
            # 主口径下 f_ann_date 缺失的行直接不可见（不得用 ann_date 单独替代）
            if not eff_ann:
                continue
            rt = "" if norm.get("report_type") is None else str(norm.get("report_type"))
            norm["ts_code"] = code
            norm["end_date"] = end_iso
            if eff_ann:
                norm["f_ann_date"] = eff_ann
            norm["report_type"] = rt
            norm["_eff_ann_iso"] = eff_ann
            norm["_priority_rank"] = self._prio_rank.get(rt, len(self.report_type_priority))

            cjson = canonical_business_json(norm)
            cg_key = (code, end_iso, rt, eff_ann)
            conflict_groups.setdefault(cg_key, set()).add(cjson)
            cg_row_counts[cg_key] = cg_row_counts.get(cg_key, 0) + 1

            b_key = (code, end_iso, norm["_priority_rank"], eff_ann)
            slot = dedup_buckets.setdefault(b_key, {})
            if cjson not in slot:
                slot[cjson] = (cjson, norm)

        self.n_duplicate_key_conflicts: int = sum(1 for s in conflict_groups.values() if len(s) > 1)
        self.duplicate_value_conflict_count: int = self.n_duplicate_key_conflicts
        self.duplicate_same_key_rows_count: int = sum(
            n - 1 for n in cg_row_counts.values() if n > 1
        )

        for (code, end_iso, prank, eff_ann), slot in dedup_buckets.items():
            # canonical JSON 升序第一行
            _, chosen = min(slot.values(), key=lambda kv: kv[0])
            entry = (prank, eff_ann, min(slot), chosen)
            self._by_key.setdefault((code, end_iso), []).append(entry)

        for key in self._by_key:
            self._by_key[key].sort(key=lambda e: (e[0], e[1], e[2]))

    def visible_rows_for_period(
        self, stock_code: str, end_date: str, t: str
    ) -> list[dict[str, Any]]:
        """返回指定报告期在 t 可见、属于最高优先级 report_type 的去重后行（通常 0 或 1 行）。"""
        code = _norm_code(stock_code)
        end_iso = to_iso_date(end_date)
        entries = self._by_key.get((code, end_iso), [])
        best_rank: int | None = None
        out: list[dict[str, Any]] = []
        for prank, eff_ann, _cj, row in entries:
            if prank >= len(self.report_type_priority):
                continue
            if eff_ann > t:
                continue
            if best_rank is None or prank < best_rank:
                best_rank = prank
                out = [row]
            elif prank == best_rank:
                out.append(row)
        return out

    def row_at(self, stock_code: str, end_date: str, t: str) -> dict[str, Any] | None:
        """`row_at(i, P, t)`：end_date=P、可见且最高优先级的最新版本行；不存在返回 None。"""
        rows = self.visible_rows_for_period(stock_code, end_date, t)
        if not rows:
            return None
        # 同一 priority + end_date + eff_ann 已被 canonical 去重，仅可能多条同 rank 不同 eff_ann
        best_ann = max(r["_eff_ann_iso"] for r in rows)
        return next(r for r in rows if r["_eff_ann_iso"] == best_ann)

    def all_codes(self) -> set[str]:
        return {k[0] for k in self._by_key}

    def first_visible_ann_map(self, end_date: str) -> dict[str, str]:
        """指定报告期 `end_date` 在最高优先级 report_type 下各股票首次可见的公告日映射。"""
        end_iso = to_iso_date(end_date)
        out: dict[str, str] = {}
        for (code, eiso), entries in self._by_key.items():
            if eiso != end_iso:
                continue
            anns = [e[1] for e in entries if e[0] < len(self.report_type_priority)]
            if anns:
                out[code] = min(anns)
        return out

    def first_visible_ann_date(self, stock_code: str, end_date: str) -> str | None:
        """该报告期在 report_type_priority 内首次可见的公告日（仅优先级范围内）。"""
        code = _norm_code(stock_code)
        end_iso = to_iso_date(end_date)
        anns = [
            e[1]
            for e in self._by_key.get((code, end_iso), [])
            if e[0] < len(self.report_type_priority)
        ]
        return min(anns) if anns else None

    def ttm_at(self, stock_code: str, period_end: str, t: str, value_col: str) -> float:
        """累计口径 TTM：P=1231 直接取 Cum(P)；否则 Cum(上年1231)+Cum(P)-Cum(上年同月日)。"""
        P = to_iso_date(period_end)
        if not P or len(P) != 10:
            return math.nan
        if P[5:] == "12-31":
            r = self.row_at(stock_code, P, t)
            return _num_or_nan(r.get(value_col)) if r is not None else math.nan
        y = int(P[:4])
        r_fy = self.row_at(stock_code, f"{y - 1}-12-31", t)
        r_cur = self.row_at(stock_code, P, t)
        r_prev_same = self.row_at(stock_code, f"{y - 1}-{P[5:]}", t)
        if r_fy is None or r_cur is None or r_prev_same is None:
            return math.nan
        vals = (_num_or_nan(r_fy.get(value_col)), _num_or_nan(r_cur.get(value_col)), _num_or_nan(r_prev_same.get(value_col)))
        if any(not math.isfinite(v) for v in vals):
            return math.nan
        return vals[0] + vals[1] - vals[2]


def _num_or_nan(v: Any) -> float:
    if v is None:
        return math.nan
    try:
        f = float(v)
    except (TypeError, ValueError):
        return math.nan
    return f if math.isfinite(f) else math.nan


def _norm_key(k: Any) -> str:
    return str(k)
