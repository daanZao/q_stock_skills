"""妙想一致预期规格化解析与硬校验器（issue #442 / T8，ADR 0037）。

固定问句模板 `mx-consensus-v1`（2026-12-25 T7P 只读探针固化证据：
`docs/research/2026-12-25-mx-consensus-template-probe.md`）。

硬校验（任一不过整批拒收，调用方零业务行 + 台账 error）：
- 信封路径 `body[\"data\"][\"data\"][\"searchDataResultDTO\"][\"dataTableDTOList\"]`；
- 同时支持两种 DTO 排布（单实体×指标列 / 单指标×实体列）；
- 显式命中 `一致预测归属母公司净利润(FY1)`；
- 数值只读 `rawTable`：水平表单位元 ÷10000 → 万元，同比表百分数值原值；
- 单位确认：水平表 `unit=1` 且 `unitName` 为 null/元（上游不声明，2026-12-25 探针
  以 rawTable 与 table 亿后缀对位确认=元）；同比表 `unitName='%'`；
- 硬校验 `FY2 / (1 + yoyFY2/100) ≈ FY1`（容差 0.5%，用户/规格固定阈值）；
- `headName` 过滤未来日前向填充点（> 采集日 Asia/Shanghai 自然日），取
  `max(headName <= 采集日)` 为 `as_of_date`；
- `target_fiscal_year` 按「as_of 所在自然年 = FY1、FY2=+1、FY3=+2」滚动规则
  （yoy 恒等式 + 本地年报量级互校推断，**待官方确认**）。

实体缺漏/多塞不属于硬拒收：返回 `missing_codes`/`unexpected_entities` 由调用方
按 `partial_error` 披露，已校验通过的请求实体行照落；若请求实体全不匹配则硬拒收。

历史 as-of 序列不当 PIT、不回填；本模块只解析单次响应，不触网、不连库。
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Sequence

QUERY_VERSION = "mx-consensus-v1"

# T7P 固化模板正文（逐字来自探针报告 §2）；`{year}` 取采集日 Asia/Shanghai 自然年。
CONSENSUS_TEMPLATE = (
    "{entities}，这{n}只股票{year}年度"
    "机构一致预测归属母公司净利润(FY1)、"
    "机构一致预测归属母公司净利润(FY2)及"
    "机构一致预测归属母公司净利润同比增长率(FY2)"
)

# 用户/规格固定阈值（0.5% 容差；不写成长期统计结论）
YOY_IDENTITY_TOLERANCE = Decimal("0.005")
_Q4 = Decimal("0.0001")
_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_FY_RE = re.compile(r"FY([123])", re.IGNORECASE)


def _normalize_codes(codes: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(str(c).strip() for c in codes if str(c).strip()))


def build_consensus_query(entities: Sequence[tuple[str, str]], year: int) -> str:
    """构建固定模板问句；entities = [(6 位代码, 名称), ...]，每批严格 ≤5 只。"""
    formatted = "、".join(f"{name}({code})" for code, name in entities)
    return CONSENSUS_TEMPLATE.format(
        entities=formatted, n=len(entities), year=int(year)
    )


def _collect_date(day: str) -> str:
    cleaned = str(day).strip().replace("-", "")
    if len(cleaned) != 8 or not cleaned.isdigit():
        raise ValueError(f"采集日格式非法: {day!r}")
    return cleaned


def _parse_date_label(label: Any) -> str | None:
    match = _DATE_RE.search(str(label))
    if not match:
        return None
    year, month, day = match.groups()
    return f"{year}{month}{day}"


def _extract_entity(label: Any) -> tuple[str, str, str | None] | None:
    """从 `名称(600000.SH)` / `600000.SH` 提取 (6 位码, 原标识, 后缀)。"""
    text = str(label or "").strip()
    if not text:
        return None
    match = re.search(
        r"(?<![A-Za-z0-9])([A-Za-z0-9]{1,10})\.(SH|SZ|BJ|HK|US)(?![A-Za-z0-9])",
        text,
        re.IGNORECASE,
    )
    if match:
        ticker = match.group(1).upper()
        suffix = match.group(2).upper()
        return ticker, f"{ticker}.{suffix}", suffix
    match = re.fullmatch(r"(\d{6})", text)
    if match:
        return match.group(1), match.group(1), None
    return None


def _classify_field(field: dict) -> tuple[str, str] | None:
    """字段 → (kind, FY 标签)：kind ∈ level/yoy；FY 标签 ∈ FY1/FY2/FY3。"""
    name = " ".join(
        str(field.get(key) or "")
        for key in ("returnName", "matchWord", "returnSourceName")
    )
    source = str(field.get("returnSourceCode") or "").upper()
    fy_match = _FY_RE.search(name) or _FY_RE.search(source)
    if not fy_match:
        return None
    fy = f"FY{fy_match.group(1)}"
    if "同比增长率" in name or "YOY" in source:
        return ("yoy", fy)
    if "净利润" in name or "JLR" in source:
        return ("level", fy)
    return None


def _parse_decimal(raw: Any) -> Decimal:
    if raw is None or isinstance(raw, bool):
        raise ValueError("rawTable 值为空或布尔")
    text = str(raw).strip()
    if not text or text in ("-", "--", "null", "None"):
        raise ValueError("rawTable 值为空")
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"rawTable 值非数值: {raw!r}") from exc


def _quantize(raw: Decimal, *, scale: Decimal = _Q4) -> Decimal:
    return raw.quantize(scale, rounding=ROUND_HALF_UP)


def _unit_error(field: dict, cls: tuple[str, str]) -> str | None:
    kind, _ = cls
    unit = field.get("unit")
    unit_name = field.get("unitName")
    if unit != "1":
        return f"单位无法确认：unit={unit!r}（期望 '1'）"
    if kind == "level":
        if unit_name not in (None, "", "元"):
            return f"单位无法确认：水平表 unitName={unit_name!r}（期望 null/元）"
    elif unit_name != "%":
        return f"单位无法确认：同比表 unitName={unit_name!r}（期望 '%'）"
    return None


def _failure(error: str, *, error_kind: str = "validation_failed") -> dict:
    return {
        "ok": False,
        "error": error,
        "error_kind": error_kind,
        "rows": [],
        "missing_codes": [],
        "unexpected_entities": [],
        "as_of_date": None,
        "future_dates_filtered": [],
    }


def parse_consensus_response(
    body: dict,
    requested_codes: Sequence[str],
    collect_date: str,
    *,
    query_version: str = QUERY_VERSION,
) -> dict:
    """解析单个请求批的 mx-data 响应并执行全部硬校验（语义见模块头注）。"""
    try:
        requested = _normalize_codes(requested_codes)
        collect = _collect_date(collect_date)
    except ValueError as exc:
        return _failure(str(exc), error_kind="invalid_args")

    try:
        inner = body["data"]["data"]
        result_dto = inner["searchDataResultDTO"]
        dtos = result_dto["dataTableDTOList"]
    except (KeyError, TypeError):
        return _failure("响应缺少 data.searchDataResultDTO.dataTableDTOList")
    if not isinstance(dtos, list) or not dtos:
        return _failure("dataTableDTOList 为空，无法校验")

    # (code, (kind, fy)) -> {date_yyyymmdd: Decimal}
    values: dict[tuple[str, tuple[str, str]], dict[str, Decimal]] = {}
    present: set[str] = set()
    unexpected: set[str] = set()
    future_dates: set[str] = set()
    fy1_seen = False

    for dto in dtos:
        if not isinstance(dto, dict):
            return _failure("DTO 非对象")
        fields = dto.get("fieldSet")
        if not isinstance(fields, list) or not fields:
            primary = dto.get("field_primary")
            fields = [primary] if isinstance(primary, dict) else []
        field_cls: dict[str, tuple[str, str]] = {}
        field_by_cls: dict[tuple[str, str], dict] = {}
        for field in fields:
            if not isinstance(field, dict):
                continue
            cls = _classify_field(field)
            if cls is None:
                continue
            rc = str(field.get("returnCode") or "")
            if rc:
                field_cls[rc] = cls
            field_by_cls[cls] = field
            if cls == ("level", "FY1"):
                fy1_seen = True
        if not field_cls:
            continue
        for cls, field in field_by_cls.items():
            err = _unit_error(field, cls)
            if err is not None:
                return _failure(err)

        raw_table = dto.get("rawTable")
        if not isinstance(raw_table, dict):
            return _failure("rawTable 缺失，无法读取精确数值")
        head = raw_table.get("headName")
        if not isinstance(head, list) or not head:
            return _failure("rawTable.headName 缺失")
        row_dates = [_parse_date_label(label) for label in head]
        data_cols = [key for key in raw_table if key != "headName"]
        if not data_cols:
            return _failure("rawTable 无数据列")

        # 列名 → 指标或实体（同时支持双排布）
        source_by_rc = {
            str(field.get("returnCode") or ""): cls
            for field in fields
            if isinstance(field, dict)
            for cls in [_classify_field(field)]
            if cls is not None
        }
        for field in fields:
            if not isinstance(field, dict):
                continue
            cls = _classify_field(field)
            if cls is None:
                continue
            for alias_key in ("returnSourceCode",):
                alias = str(field.get(alias_key) or "")
                if alias:
                    source_by_rc[alias] = cls
        metric_cols: dict[str, tuple[str, str]] = {}
        entity_cols: dict[str, tuple[str, str, str | None]] = {}
        for col in data_cols:
            if col in source_by_rc:
                metric_cols[col] = source_by_rc[col]
                continue
            ent = _extract_entity(col)
            if ent is not None:
                entity_cols[col] = ent
                continue
            # 列名无法识别：若该 DTO 只含一个指标且列值像实体，忽略未知辅助列
        dto_code = _extract_entity(dto.get("code"))
        single_metric = (
            next(iter(field_cls.values())) if len(field_cls) == 1 else None
        )
        for col in data_cols:
            col_values = raw_table[col]
            if not isinstance(col_values, list) or len(col_values) != len(head):
                if col in metric_cols or col in entity_cols:
                    return _failure(f"rawTable 列 {col!r} 长度与 headName 不一致")
                continue
            if col in metric_cols:
                cls = metric_cols[col]
                if dto_code is None:
                    continue
                code, raw_id, _suffix = dto_code
                if code not in requested:
                    unexpected.add(raw_id)
                    continue
                present.add(code)
                store = values.setdefault((code, cls), {})
                for idx, raw_val in enumerate(col_values):
                    date = row_dates[idx]
                    if date is None:
                        continue
                    if date > collect:
                        future_dates.add(date)
                        continue
                    try:
                        val = _parse_decimal(raw_val)
                    except ValueError as exc:
                        return _failure(f"实体 {code} {cls[0]} {cls[1]} {exc}")
                    store[date] = val
            elif col in entity_cols:
                code, raw_id, _suffix = entity_cols[col]
                cls = single_metric
                if code not in requested:
                    unexpected.add(raw_id)
                    continue
                if cls is None:
                    return _failure(
                        f"实体列 {col!r} 对应多个指标，无法唯一映射"
                    )
                present.add(code)
                store = values.setdefault((code, cls), {})
                for idx, raw_val in enumerate(col_values):
                    date = row_dates[idx]
                    if date is None:
                        continue
                    if date > collect:
                        future_dates.add(date)
                        continue
                    try:
                        val = _parse_decimal(raw_val)
                    except ValueError as exc:
                        return _failure(f"实体 {code} {cls[0]} {cls[1]} {exc}")
                    store[date] = val

    if not fy1_seen:
        return _failure("未显式命中一致预测归属母公司净利润(FY1)，拒收整批")
    if not present:
        return _failure("请求实体集合与返回全不匹配，拒收整批")

    all_dates = sorted({d for store in values.values() for d in store})
    if not all_dates:
        return _failure("headName 无 <= 采集日的有效日期，拒收整批")
    as_of = all_dates[-1]
    as_of_year = int(as_of[:4])

    rows: list[dict] = []
    for code in sorted(present):
        fy1_store = values.get((code, ("level", "FY1")), {})
        fy2_store = values.get((code, ("level", "FY2")), {})
        yoy2_store = values.get((code, ("yoy", "FY2")), {})
        fy1 = fy1_store.get(as_of)
        fy2 = fy2_store.get(as_of)
        yoy2 = yoy2_store.get(as_of)
        if fy1 is None or fy2 is None or yoy2 is None:
            missing_parts = [
                name
                for name, value in (("FY1", fy1), ("FY2", fy2), ("yoyFY2", yoy2))
                if value is None
            ]
            return _failure(
                f"实体 {code} 在 as_of={as_of} 缺少必需指标: {','.join(missing_parts)}",
            )
        denom = Decimal(1) + yoy2 / Decimal(100)
        if denom == 0:
            return _failure(f"实体 {code} yoyFY2={yoy2} 导致 yoy 恒等式分母为 0")
        implied = fy2 / denom
        if fy1 != 0:
            rel_error = abs(implied - fy1) / abs(fy1)
        else:
            rel_error = abs(implied - fy1)
        if rel_error > YOY_IDENTITY_TOLERANCE:
            return _failure(
                f"实体 {code} yoy 恒等式失败: FY2/(1+yoyFY2/100)={implied} "
                f"与 FY1={fy1} 相对误差 {rel_error} > 0.5%"
            )

        # FY1 行（yoy 模板未请求 FY1 同比；若响应附带则一并落）
        yoy1 = values.get((code, ("yoy", "FY1")), {}).get(as_of)
        rows.append({
            "stock_code": code,
            "as_of_date": as_of,
            "target_fiscal_year": as_of_year,
            "net_profit_forecast_wan": _quantize(fy1 / Decimal(10000)),
            "yoy_pct": _quantize(yoy1) if yoy1 is not None else None,
            "query_version": query_version,
        })
        # FY2 行（yoy_pct = yoyFY2 百分数值原值）
        rows.append({
            "stock_code": code,
            "as_of_date": as_of,
            "target_fiscal_year": as_of_year + 1,
            "net_profit_forecast_wan": _quantize(fy2 / Decimal(10000)),
            "yoy_pct": _quantize(yoy2),
            "query_version": query_version,
        })
        # FY3 行：仅当响应显式返回 FY3 水平值时落列（当前固定模板不请求）
        fy3 = values.get((code, ("level", "FY3")), {}).get(as_of)
        if fy3 is not None:
            yoy3 = values.get((code, ("yoy", "FY3")), {}).get(as_of)
            rows.append({
                "stock_code": code,
                "as_of_date": as_of,
                "target_fiscal_year": as_of_year + 2,
                "net_profit_forecast_wan": _quantize(fy3 / Decimal(10000)),
                "yoy_pct": _quantize(yoy3) if yoy3 is not None else None,
                "query_version": query_version,
            })

    rows.sort(key=lambda r: (r["stock_code"], r["target_fiscal_year"], r["as_of_date"]))
    missing_codes = sorted(set(requested) - present)
    return {
        "ok": True,
        "error": None,
        "error_kind": None,
        "rows": rows,
        "missing_codes": missing_codes,
        "unexpected_entities": sorted(unexpected),
        "as_of_date": as_of,
        "future_dates_filtered": sorted(future_dates),
    }


__all__ = [
    "QUERY_VERSION",
    "CONSENSUS_TEMPLATE",
    "YOY_IDENTITY_TOLERANCE",
    "build_consensus_query",
    "parse_consensus_response",
]
