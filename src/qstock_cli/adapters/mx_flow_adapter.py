"""妙想个股主力资金流规格化解析与硬校验器（issue #442 / T8，ADR 0037）。

固定问句（沿用 #420 实测 p2 形态）：`{entities}，这{n}只股票今日主力净流入与超大单净流入`。
响应可混用多种 DTO 排布（#420 单样本实测）：
- 区间/日表：单指标 × 实体列，`headName` 为日期；
- 实时块：单实体 × 指标列（`headName` 为分钟戳）或多实体 × 指标列（`title` 为分钟戳）。

硬校验（任一不符整批拒收，调用方零业务行 + 台账 error）：
- 实时块分钟戳 >= 当日 15:00:00 且日期为采集日（Asia/Shanghai）；
- `field.startDate` 日期 == 当日；
- 日表/条件窗口/实时块日期 == 采集日（`trade_date == 采集日`）；
- `rawTable` 存在、同列长、数值可解析；单位确认 `unit=1`、`unitName='元'`；
- 实体白名单只留请求批内 `.SH/.SZ`（只认 6 位 A 股代码）；`.HK`/`.US` 等全部剔除
  并记入 `unexpected_entities`（不参与时间/单位校验，其 `unitName` 不可信）；
- 金额只读 `rawTable`：元 ÷10000 → 万元。

请求实体缺漏/多塞按 `partial_error` 披露（`missing_codes`/`unexpected_entities`），
已校验通过实体行照落；请求实体全不匹配或任一时点/单位/数值门失败则整批零行。
只落当日截面，不做历史回读/p4；本模块不触网、不连库。
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Any, Sequence
from zoneinfo import ZoneInfo

from .mx_consensus_adapter import _parse_decimal, _quantize

TZ8 = ZoneInfo("Asia/Shanghai")

FLOW_TEMPLATE = "{entities}，这{n}只股票今日主力净流入与超大单净流入"

# 用户/规格固定阈值：收盘后批采必须校验实时分钟戳不早于 15:00。
MIN_REALTIME = (15, 0)

_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_MINUTE_RE = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})"
)
_ENTITY_SUFFIX_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Za-z0-9]{1,10})\.(SH|SZ|BJ|HK|US)(?![A-Za-z0-9])",
    re.IGNORECASE,
)


def build_flow_query(entities: Sequence[tuple[str, str]]) -> str:
    """构建主力资金流固定问句；entities = [(6 位代码, 名称), ...]。"""
    formatted = "、".join(f"{name}({code})" for code, name in entities)
    return FLOW_TEMPLATE.format(entities=formatted, n=len(entities))


def _collect_date(day: str) -> str:
    cleaned = str(day).strip().replace("-", "")
    if len(cleaned) != 8 or not cleaned.isdigit():
        raise ValueError(f"采集日格式非法: {day!r}")
    return cleaned


def _date_from_label(label: Any) -> str | None:
    match = _DATE_RE.search(str(label or ""))
    if not match:
        return None
    year, month, day = match.groups()
    return f"{year}{month}{day}"


def _minute_from_label(label: Any) -> datetime | None:
    match = _MINUTE_RE.search(str(label or ""))
    if not match:
        return None
    year, month, day, hour, minute = (int(g) for g in match.groups())
    return datetime(year, month, day, hour, minute, tzinfo=TZ8)


def _extract_entity(label: Any) -> tuple[str, str, str | None] | None:
    """从 `名称(300308.SZ)` / `300308.SZ` / `01398.HK` / `AAPL.US` 提取 (ticker, 原标识, 后缀)。"""
    text = str(label or "").strip()
    if not text:
        return None
    match = _ENTITY_SUFFIX_RE.search(text)
    if not match:
        return None
    ticker = match.group(1).upper()
    suffix = match.group(2).upper()
    return ticker, f"{ticker}.{suffix}", suffix


def _flow_metric(field: dict) -> str | None:
    text = " ".join(
        str(field.get(key) or "")
        for key in ("returnName", "matchWord", "returnSourceName", "returnSourceCode", "returnCode")
    )
    source = " ".join(
        str(field.get(key) or "")
        for key in ("returnCode", "returnSourceCode")
    ).upper()
    if "超大单" in text or re.search(r"(?:^|_)F66(?:_|$)", source) or "SUPERDEAL" in source or "CDDJE" in source:
        return "super_large"
    if "主力" in text or re.search(r"(?:^|_)F62(?:_|$)", source) or "ZLJE" in source or "PERIODMFDINFLOW" in source:
        return "main"
    return None


def _failure(error: str, *, error_kind: str = "validation_failed") -> dict:
    return {
        "ok": False,
        "error": error,
        "error_kind": error_kind,
        "rows": [],
        "missing_codes": [],
        "unexpected_entities": [],
    }


def _check_condition_window(result_dto: dict, collect: str) -> str | None:
    condition = result_dto.get("condition")
    if not isinstance(condition, dict):
        return None
    tasks = condition.get("search_data_task_0")
    if not isinstance(tasks, list):
        return None
    for item in tasks:
        if not isinstance(item, str):
            continue
        dates = [f"{y}{m}{d}" for y, m, d in _DATE_RE.findall(item)]
        if not dates:
            continue
        # 仅当该任务串是「起始至结束」日期窗口时视为 trade_date 条件
        if "至" in item and any(date != collect for date in dates):
            return f"条件窗口日期 {dates} != 采集日 {collect}（trade_date 校验失败）"
    return None


def _form_field_meta_error(fields: list[dict], collect: str) -> str | None:
    wanted = f"{collect[:4]}-{collect[4:6]}-{collect[6:]}"
    for field in fields:
        start = field.get("startDate")
        if not isinstance(start, str) or not start.startswith(wanted):
            return f"startDate={start!r} != 当日 {wanted}（时间归属校验失败）"
        unit = field.get("unit")
        unit_name = field.get("unitName")
        if unit != "1" or unit_name != "元":
            return (
                f"单位无法确认：unit={unit!r}, unitName={unit_name!r}（期望 '1'/'元'）"
            )
    return None


def parse_flow_response(
    body: dict,
    requested_codes: Sequence[str],
    collect_date: str,
    reasons: dict[str, str] | None = None,
) -> dict:
    """解析单个请求批的主力资金流响应并执行全部硬校验（语义见模块头注）。"""
    try:
        requested = list(dict.fromkeys(
            str(c).strip() for c in requested_codes if str(c).strip()
        ))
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
    window_err = _check_condition_window(result_dto, collect)
    if window_err:
        return _failure(window_err)

    requested_set = set(requested)
    reasons = reasons or {}
    present: set[str] = set()
    unexpected: set[str] = set()
    # code -> metric -> {timestamp: Decimal}（只收实时分钟块）
    realtime: dict[str, dict[str, dict[datetime, Decimal]]] = {}

    for dto in dtos:
        if not isinstance(dto, dict):
            return _failure("DTO 非对象")
        fields = dto.get("fieldSet")
        if not isinstance(fields, list) or not fields:
            primary = dto.get("field_primary")
            fields = [primary] if isinstance(primary, dict) else []
        metric_by_alias: dict[str, str] = {}
        recognized_fields: list[dict] = []
        for field in fields:
            if not isinstance(field, dict):
                continue
            metric = _flow_metric(field)
            if metric is None:
                continue
            recognized_fields.append(field)
            for key in ("returnCode", "returnSourceCode"):
                alias = str(field.get(key) or "")
                if alias:
                    metric_by_alias[alias] = metric
            if len(recognized_fields) == 1:
                # 单指标 DTO 用占位键便于按单指标解析
                metric_by_alias.setdefault("__single__", metric)
        if not recognized_fields:
            continue
        unique_metrics = {m for m in metric_by_alias.values()}
        single_metric = next(iter(unique_metrics)) if len(unique_metrics) == 1 else None
        meta_err = _form_field_meta_error(recognized_fields, collect)

        raw_table = dto.get("rawTable")
        if not isinstance(raw_table, dict):
            return _failure("rawTable 缺失，无法读取精确数值")
        head = raw_table.get("headName")
        if not isinstance(head, list) or not head:
            return _failure("rawTable.headName 缺失")
        data_cols = [key for key in raw_table if key != "headName"]
        if not data_cols:
            return _failure("rawTable 无数据列")

        dto_code = _extract_entity(dto.get("code"))
        dto_title = dto.get("title") or dto.get("entityName") or ""
        title_minute = _minute_from_label(dto_title)
        title_date = _date_from_label(dto_title)

        for col in data_cols:
            col_values = raw_table[col]
            if not isinstance(col_values, list) or len(col_values) != len(head):
                if col in metric_by_alias or _extract_entity(col):
                    return _failure(f"rawTable 列 {col!r} 长度与 headName 不一致")
                continue
            col_metric = metric_by_alias.get(col)
            col_entity = _extract_entity(col)
            # 列名是实体但单指标 DTO 未给别名时，按唯一指标解析
            if col_metric is None and col_entity is None:
                continue
            if col_metric is None and col_entity is not None:
                col_metric = single_metric
                if col_metric is None:
                    return _failure(f"实体列 {col!r} 对应多个指标，无法唯一映射")
            for idx, raw_val in enumerate(col_values):
                row_label = head[idx]
                row_entity = _extract_entity(row_label)
                row_minute = _minute_from_label(row_label)
                row_date = _date_from_label(row_label)

                entity: tuple[str, str, str | None] | None
                if col_entity is not None:
                    entity = col_entity
                elif row_entity is not None:
                    entity = row_entity
                else:
                    entity = dto_code
                if entity is None:
                    continue
                metric = col_metric
                if metric is None:
                    metric = single_metric
                if metric is None:
                    continue

                ticker, raw_id, suffix = entity
                is_requested = (
                    ticker in requested_set and suffix in ("SH", "SZ")
                )
                if not is_requested:
                    unexpected.add(raw_id)
                    continue

                if meta_err is not None:
                    return _failure(meta_err)
                present.add(ticker)

                # 解析 rawTable 数值（元）；table 展示串不读取
                try:
                    raw_dec = _parse_decimal(raw_val)
                except ValueError as exc:
                    return _failure(f"实体 {ticker} {metric} {exc}")

                # 时间归属：分钟戳优先；无分钟戳时只能是日表日期（必须 == 采集日）
                minute_label: str | None = None
                if row_minute is not None and col_metric is not None and col_entity is None:
                    minute_label = str(row_label)
                elif row_minute is not None:
                    minute_label = str(row_label)
                elif title_minute is not None and (col_entity is not None or row_entity is not None):
                    minute_label = str(dto_title)

                if minute_label is not None:
                    ts = _minute_from_label(minute_label)
                    assert ts is not None
                    ts_date = ts.strftime("%Y%m%d")
                    if ts_date != collect:
                        return _failure(
                            f"实时块分钟戳日期 {ts_date} != 采集日 {collect}"
                            "（trade_date 校验失败）"
                        )
                    if (ts.hour, ts.minute) < MIN_REALTIME:
                        return _failure(
                            f"实时块分钟戳 {ts.strftime('%Y-%m-%d %H:%M')} 早于当日 15:00:00"
                        )
                    bucket = realtime.setdefault(ticker, {}).setdefault(metric, {})
                    existing = bucket.get(ts)
                    if existing is not None and existing != raw_dec:
                        return _failure(
                            f"实体 {ticker} {metric} 同时点 {ts.isoformat()} 数值不一致"
                        )
                    bucket[ts] = raw_dec
                    continue

                # 日表/日期块：必须有日期且 == 采集日
                effective_date = row_date or (title_date if dto_title else None)
                if effective_date is None:
                    return _failure(
                        f"实体 {ticker} {metric} 缺少可校验的时间标签（分钟戳/日期）"
                    )
                if effective_date != collect:
                    return _failure(
                        f"日表日期 {effective_date} != 采集日 {collect}"
                        "（trade_date 校验失败）"
                    )
                # 日表值只做时间/数值校验，不用于落库（实时块为准）

        # 若 title 本身带分钟戳且该 DTO 被请求实体使用，也要满足 >=15:00
        # （在校验 requested 单元时已检查；此处仅捕获 title 时间本身）

    if not present:
        return _failure("请求实体集合与返回全不匹配，拒收整批")

    rows: list[dict] = []
    for code in sorted(present):
        metrics = realtime.get(code) or {}
        main_bucket = metrics.get("main") or {}
        super_bucket = metrics.get("super_large") or {}
        if not main_bucket or not super_bucket:
            return _failure(
                f"实体 {code} 缺少实时块主力/超大单数值（分钟戳 >=15:00 为硬门）"
            )
        main_ts = max(main_bucket)
        super_ts = max(super_bucket)
        as_of_ts = max(main_ts, super_ts)
        main_val = main_bucket[main_ts]
        super_val = super_bucket[super_ts]
        rows.append({
            "trade_date": collect,
            "stock_code": code,
            "main_net_inflow_wan": _quantize(main_val / Decimal(10000)),
            "super_large_net_inflow_wan": _quantize(super_val / Decimal(10000)),
            "as_of_ts": as_of_ts,
            "reason": str(reasons.get(code) or ""),
        })

    missing_codes = sorted(set(requested) - present)
    return {
        "ok": True,
        "error": None,
        "error_kind": None,
        "rows": rows,
        "missing_codes": missing_codes,
        "unexpected_entities": sorted(unexpected),
    }


__all__ = ["FLOW_TEMPLATE", "build_flow_query", "parse_flow_response"]
