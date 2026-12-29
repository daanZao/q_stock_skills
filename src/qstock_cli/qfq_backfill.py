"""qfq 全市场初始化入口的核心实现（issue #211）。

设计见 `docs/qfq-cli-design.md`；本模块承载可测试的核心层：Universe/窗口
校验、manifest 与断点、单票暂存-校验-提交、提交台账、工件和汇总。
CLI 注册与参数映射在 `scheduler.py`，SQL 细节在 `repository.py`。

关键不变量：
- 全市场默认只取 `stock_list` 中的沪深 A 股，北交所 4/8/9 显式排除；
  BSE 数据路径与 opt-in 归 #168，本模块不实现。
- 单票完整响应先暂存、校验、再在单事务内替换；分页/响应不完整不提交半段。
- `qfq_backfill_commit` 与业务行同事务写入，是 committing 的断点判据；
  `collection_log` 只是追加审计。
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import logging
import math
import os
import sys
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, time as dt_time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence, cast

from .adapters.base import QfqDailyAdapter
from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.domain.codes import is_bse_code
from qstock_core.runtime.baostock_errors import (
    BaostockBlacklisted,
    BaostockBudgetExhausted,
    BaostockError,
    BaostockLocked,
    BaostockLoginLimit,
    BaostockTimeout,
    BaostockUpstreamError,
)
from qstock_core.runtime.baostock_throttle import ThrottlePolicy
from qstock_core.runtime.db import connect
from .ddl import ensure_schema
from qstock_core.utils.dates import is_trading_day, normalize_date, today_str
from .ledger import record_collection
from qstock_core.domain.output import aggregate_batch_status
from qstock_core.runtime.runtime_policy import PRODUCTION_ENV, is_production_enabled
from qstock_cli.repository import (
    clear_qfq_pending,
    insert_qfq_commit,
    replace_daily_qfq_rows,
    replace_minute60_qfq_rows,
    replace_minute60_raw_rows,
)
from qstock_core.read_model.repository import (
    select_minute60_qfq_rows,
    select_qfq_business_rows,
    select_qfq_commit,
    select_stock_codes,
)

log = logging.getLogger(__name__)

TOOL = "qfq-backfill"
REFRESH_TOOL = "qfq-refresh"
PAGE_SIZE = 2000
# 2026-11-22 决策：首轮全市场默认从 2012 起取，减少历史量；
# 2005 起点保留为经批准的全历史扩展，不因默认值改变 qfq 语义。
DEFAULT_START = "20120101"
FULL_HISTORY_START = "20050101"
PRODUCTION_STARTS = (DEFAULT_START, FULL_HISTORY_START)
# 2026-12-03 用户接受 #225 默认随机 50–888ms 并直接启用；长期 TPS、
# 并发上限和全市场工期仍未验证。旧固定 1.5 秒由 min=max 策略表达。
FIELDS = (
    "date", "code", "open", "high", "low", "close", "preclose", "volume",
    "amount", "adjustflag", "turn", "tradestatus", "pctChg", "isST",
)
FIELDS_TEXT = ",".join(FIELDS)
HASH_FIELDS = (
    "trade_date", "open", "high", "low", "close", "preclose", "volume",
    "amount", "adjustflag", "turnover_rate", "tradestatus", "change_percent",
    "is_st", "source", "value_origin", "qfq_anchor_date", "adjustment_status",
)
PRICE_FIELDS = ("open", "high", "low", "close", "preclose")
PRICE_QUANTUM = Decimal("0.0000000001")

DEFAULT_FREQUENCY = "d"
FREQUENCIES = ("d", "w", "60")
# 60 分钟线字段串（#363 适配层 _MINUTE60_FIELDS 同构；频率配置在 #364 集中）。
MINUTE60_FIELDS = (
    "date", "time", "code", "open", "high", "low", "close", "volume",
    "amount", "adjustflag",
)
# 周线字段串（#363 适配层 _WEEKLY_FIELDS 同构）。
WEEKLY_FIELDS = (
    "date", "code", "open", "high", "low", "close", "volume", "amount",
    "adjustflag", "turn", "pctChg",
)
# 60 分钟线业务哈希字段：与 `stock_minute60_raw` 列集同构（无 adjustflag/
# value_origin/qfq_anchor_date/adjustment_status 列），并把 bar_time 并入哈希与
# 排序键，否则同日 4 根 bar 顺序不定、提交回读必挂（spec #354 §3）。
MINUTE60_HASH_FIELDS = (
    "trade_date", "bar_time", "open", "high", "low", "close", "preclose",
    "volume", "amount", "turnover_rate", "change_percent", "tradestatus",
    "is_st", "source",
)
# 60 分钟线窗口固定 20260101 起（ADR 0030 §1；生产起点白名单仅此一项）。
MINUTE60_DEFAULT_START = "20260101"
PRODUCTION_STARTS_60 = (MINUTE60_DEFAULT_START,)


@dataclass(frozen=True)
class FrequencyConfig:
    """单频率回填配置（spec #354 / ADR 0030）：字段集、业务键、哈希与落库面。

    `business_key`/`hash_fields` 决定暂存-提交-读回共用的规范哈希；日线
    （默认 `d`）字段集与哈希字段保持 #211 口径不变，60 分钟线把 `bar_time`
    并入业务键与哈希（同日 4 根 bar 排序确定）。
    """

    frequency: str
    fields: tuple[str, ...]
    business_key: tuple[str, ...]
    hash_fields: tuple[str, ...]
    adjustflag: int
    business_table: str
    log_section: str
    production_starts: tuple[str, ...]
    default_start: str
    pages_per_code: float
    pages_note: str
    write_tables: tuple[str, ...]
    value_origin: str | None
    supports_backfill: bool = True


_FREQUENCY_CONFIGS: dict[str, FrequencyConfig] = {
    "d": FrequencyConfig(
        frequency="d",
        fields=FIELDS,
        business_key=("trade_date",),
        hash_fields=HASH_FIELDS,
        adjustflag=2,
        business_table="stock_daily_qfq",
        log_section="stock_daily_qfq",
        production_starts=PRODUCTION_STARTS,
        default_start=DEFAULT_START,
        pages_per_code=2.2,
        pages_note="按 #208 的 20 只样本线性估算，不代表全市场工期或 TPS",
        write_tables=(
            "stock_daily_qfq", "qfq_backfill_commit", "collection_log",
        ),
        value_origin="upstream_qfq",
    ),
    "60": FrequencyConfig(
        frequency="60",
        fields=MINUTE60_FIELDS,
        business_key=("trade_date", "bar_time"),
        hash_fields=MINUTE60_HASH_FIELDS,
        adjustflag=3,
        business_table="stock_minute60_raw",
        log_section="stock_minute60_raw",
        production_starts=PRODUCTION_STARTS_60,
        default_start=MINUTE60_DEFAULT_START,
        pages_per_code=1.0,
        pages_note=(
            "60 分钟线单票单页（#346 2026-12-22 单样本 936 行/1 页），"
            "仅作预检估算"
        ),
        write_tables=(
            "stock_minute60_raw", "stock_minute60_qfq", "qfq_backfill_commit", "collection_log",
        ),
        value_origin=None,
    ),
    "w": FrequencyConfig(
        frequency="w",
        fields=WEEKLY_FIELDS,
        business_key=("trade_date",),
        hash_fields=HASH_FIELDS,
        adjustflag=2,
        business_table="stock_weekly_qfq",
        log_section="stock_weekly_qfq",
        production_starts=PRODUCTION_STARTS,
        default_start=DEFAULT_START,
        pages_per_code=1.0,
        pages_note="周线 payload 校验仅供研究对拍（产品写链已取消来源 B，#380）；本地自算零上游",
        write_tables=(
            "stock_weekly_qfq", "qfq_backfill_commit", "collection_log",
        ),
        value_origin="upstream_weekly",
        supports_backfill=False,
    ),
}


def frequency_config(frequency: str) -> FrequencyConfig:
    """取频率配置；未知频率抛 ValueError（不静默回落 d）。"""
    try:
        return _FREQUENCY_CONFIGS[frequency]
    except KeyError:
        raise ValueError(
            f"不支持的 frequency: {frequency!r}（允许 {', '.join(FREQUENCIES)}）"
        ) from None


def _manifest_config(manifest: dict) -> FrequencyConfig:
    """manifest → 频率配置；旧 manifest 缺 frequency 字段按日线 `d` 兼容。"""
    return frequency_config(str(manifest.get("frequency") or DEFAULT_FREQUENCY))

_TZ8 = timezone(timedelta(hours=8))
_CLOSE = dt_time(15, 0)
_UTC = timezone.utc


# --------------------------------------------------------------------- 基础

@dataclass(frozen=True)
class Universe:
    """一次运行的固定 Universe：选中代码与被排除的北交所代码。"""

    codes: tuple[str, ...]
    excluded: tuple[str, ...]


def select_universe(codes: Iterable[str]) -> Universe:
    """排序去重后固定 Universe，默认排除北交所 4/8/9。"""
    normalized = sorted({str(code).strip() for code in codes if str(code).strip()})
    selected = tuple(code for code in normalized if not is_bse_code(code))
    excluded = tuple(code for code in normalized if is_bse_code(code))
    return Universe(codes=selected, excluded=excluded)


def resolve_end(end: str | None, *, now: datetime | None = None) -> str:
    """校验 --end：不得晚于今天；交易日当日仅在收盘后（15:00 起）允许。"""
    if end is None:
        raise ValueError("--end 必填")
    end_d = normalize_date(end)
    current = (now or datetime.now(_TZ8)).astimezone(_TZ8)
    today = today_str(current)
    if end_d > today:
        raise ValueError(f"--end({end_d}) 不能晚于今天({today})")
    if end_d == today and is_trading_day(today) and current.time() < _CLOSE:
        raise ValueError(
            f"--end({end_d}) 为当日时必须在收盘后（15:00 起）；"
            "上游未就绪按空/缺数据处理"
        )
    return end_d


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(_UTC)
    return now.astimezone(_UTC)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def codes_sha256(codes: Sequence[str]) -> str:
    return _sha256_text("\n".join(codes))


def new_run_id(now: datetime | None = None) -> str:
    stamp = _utc_now(now).strftime("%Y%m%dT%H%M%SZ")
    return f"qfq-{stamp}-{uuid.uuid4().hex[:8]}"


def db_identity(conn) -> str:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT current_database(),"
            " coalesce(inet_server_addr()::text, 'local'),"
            " coalesce(inet_server_port(), 0)"
        )
        database, host, port = cur.fetchone()
    return _sha256_text(f"{database}|{host}|{int(port)}")


def database_name(conn) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        return cur.fetchone()[0]


def _is_test_database(name: str) -> bool:
    return name.startswith("qstock_test")


# ------------------------------------------------------------------ 业务哈希

def _canon_decimal(value: Any) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    d = value if isinstance(value, Decimal) else Decimal(str(value))
    return format(d.quantize(PRICE_QUANTUM), "f")


def _canon_float(value: Any) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    return repr(float(value))


def _canon_int(value: Any) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    return int(value)


def _canon_row(row: dict) -> dict:
    is_st = row.get("is_st", row.get("isST"))
    return {
        "trade_date": str(row["trade_date"]),
        "bar_time": (
            None if row.get("bar_time") is None else str(row.get("bar_time"))
        ),
        "open": _canon_decimal(row.get("open")),
        "high": _canon_decimal(row.get("high")),
        "low": _canon_decimal(row.get("low")),
        "close": _canon_decimal(row.get("close")),
        "preclose": _canon_decimal(row.get("preclose")),
        "volume": _canon_int(row.get("volume")),
        "amount": _canon_float(row.get("amount")),
        "adjustflag": _canon_int(row.get("adjustflag")),
        "turnover_rate": _canon_float(row.get("turnover_rate")),
        "tradestatus": _canon_int(row.get("tradestatus")),
        "change_percent": _canon_float(row.get("change_percent")),
        "is_st": _canon_int(is_st),
        "source": row.get("source"),
        "value_origin": row.get("value_origin"),
        "qfq_anchor_date": row.get("qfq_anchor_date"),
        "adjustment_status": row.get("adjustment_status"),
    }


def business_hash(
    rows: Sequence[dict], frequency: str = DEFAULT_FREQUENCY
) -> str:
    """窗口内业务行的规范哈希；staged 与数据库读回使用同一规范。

    `frequency` 决定排序键与哈希字段集：60 分钟线按 (trade_date, bar_time)
    排序并把 bar_time 计入哈希（同日 4 根 bar 归一）；日线（默认）与周线
    保持 `HASH_FIELDS` 与 trade_date 排序，日线哈希输出不变。
    """
    config = frequency_config(frequency)

    def sort_key(row: dict) -> tuple[str, ...]:
        return tuple(str(row[field]) for field in config.business_key)

    payload = [
        [_canon_row(row)[field] for field in config.hash_fields]
        for row in sorted(rows, key=sort_key)
    ]
    return _sha256_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    )


# ------------------------------------------------------------------ 响应校验

def response_sha256(fields: Sequence[str], raw_rows: Sequence[Sequence[str]], pages: int) -> str:
    return _sha256_text(json.dumps(
        {"fields": list(fields), "rows": [list(row) for row in raw_rows], "pages": pages},
        ensure_ascii=False,
        separators=(",", ":"),
    ))


def _completeness(count: int, pages: int) -> str:
    if count <= 0:
        return "empty"
    if pages <= 0:
        return "unverified"
    expected = math.ceil(count / PAGE_SIZE)
    if count % PAGE_SIZE:
        return "complete" if pages == expected else "unverified"
    # 最后一页恰好满页：只有观察到“终止空页”才能证明正常结束。
    return "complete" if pages == expected + 1 else "unverified"


def validate_qfq_payload(
    *,
    stock_code: str,
    start: str,
    end: str,
    source: str,
    fields: Sequence[str],
    raw_rows: Sequence[Sequence[str]],
    mapped_rows: Sequence[dict],
    pages: int,
    frequency: str = DEFAULT_FREQUENCY,
    adjustflag: int | None = None,
    value_origin: str | None = None,
) -> dict:
    """校验单票完整响应，返回规范化行、哈希与完整性结论。

    `frequency` 决定字段集、adjustflag、重复判据与完整性判据（#364，spec #354
    §2.4/§3）：
    - d：既有日线口径一字不变（fields=14 列、adjustflag=2、按 date 去重）；
    - 60：fields=分钟 10 列、adjustflag=3、按 `(trade_date, bar_time)` 去重，
      完整性 = 分页证明 + `minute60_completeness`（有 bar 交易日 4 根标准收盘时刻；
      停牌日上游双形态 0 行或返回 bar——0 行由日线 tradestatus=0 确认并披露，
      不按停牌日无行判缺口；不套用日线 tradestatus 过滤、不臆造窗口外交易日）；
    - w：周线字段集、adjustflag=2、按周 `date` 去重（T5 复用）。
    """
    config = frequency_config(frequency)
    minute60 = config.frequency == "60"
    # #451：60 分钟一次运行抓两份载荷（raw adjustflag=3 / qfq adjustflag=2），
    # 期望 adjustflag 可由调用方显式覆盖；日线/周线缺省取频率配置。
    expected_adjustflag = (
        config.adjustflag if adjustflag is None else int(adjustflag)
    )
    # #451（2026-12-27 生产实测 688808）：上游对 adjustflag=2（前复权）请求会逐行
    # 返回 2/3 混合 flag——688808 上市首日 4 根 bar 返回 3（不复权值），其后 660 根
    # 返回 2，与该票日线 qfq 既有落库形态一致。qfq 口径（期望 2）逐行接受 2 或 3 并
    # 原样落库（不把 3 改写为 2）；raw 口径（期望 3）仍严格要求 3。
    allowed_adjustflags = (
        (2, 3) if expected_adjustflag == 2 else (expected_adjustflag,)
    )
    errors: list[str] = []
    expected_fields = list(config.fields)
    if list(fields) != expected_fields:
        errors.append(f"fields 不一致: {list(fields)!r}")
    if len(mapped_rows) != len(raw_rows):
        errors.append(
            f"映射行数({len(mapped_rows)})与原始行数({len(raw_rows)})不一致"
        )
    parsed: list[dict] = []
    seen: set[Any] = set()
    for index, raw in enumerate(raw_rows):
        if len(raw) != len(fields):
            errors.append(f"第 {index} 行列数 {len(raw)} != fields {len(fields)}")
            continue
        item = dict(zip(fields, raw))
        raw_code = str(item.get("code") or "")
        if raw_code.split(".", 1)[-1] != stock_code:
            errors.append(f"第 {index} 行 code={raw_code!r} 与请求 {stock_code} 不一致")
        if str(item.get("adjustflag") or "") not in {
            str(value) for value in allowed_adjustflags
        }:
            errors.append(
                f"第 {index} 行 adjustflag={item.get('adjustflag')!r}"
                f" 不在 {list(allowed_adjustflags)}"
            )
        if minute60:
            bar_time = str(item.get("time") or "")
            day = bar_time[:8]
            key: Any = (day, bar_time)
        else:
            day = str(item.get("date") or "").replace("-", "")
            key = day
        if not (start <= day <= end):
            errors.append(f"第 {index} 行日期 {day!r} 不在窗口 {start}~{end}")
        if key in seen:
            if minute60:
                errors.append(
                    f"第 {index} 行 (trade_date, bar_time)={key!r} 重复"
                )
            else:
                errors.append(f"第 {index} 行日期 {day!r} 重复")
        seen.add(key)
        parsed.append(item)

    mapped: list[dict] = []
    for index, row in enumerate(mapped_rows):
        code = str(row.get("stock_code") or "")
        day = str(row.get("trade_date") or "")
        if code != stock_code:
            errors.append(f"映射第 {index} 行 code={code!r} 与请求 {stock_code} 不一致")
        if not (start <= day <= end):
            errors.append(f"映射第 {index} 行日期 {day!r} 不在窗口 {start}~{end}")
        if minute60 and str(row.get("bar_time") or "")[:8] != day:
            errors.append(
                f"映射第 {index} 行 bar_time={row.get('bar_time')!r}"
                f" 与 trade_date={day!r} 不一致"
            )
        mapped.append(dict(row))

    bar_check: dict | None = None
    if minute60:
        from .adapters.baostock_adapter import minute60_completeness

        mapped.sort(
            key=lambda row: (
                str(row["trade_date"]), str(row.get("bar_time") or "")
            )
        )
        bar_check = minute60_completeness(mapped)
        page_completeness = _completeness(len(mapped), pages)
        if not mapped:
            completeness = "empty"
        elif page_completeness != "complete" or not bar_check["complete"]:
            completeness = "unverified"
        else:
            completeness = "complete"
    else:
        mapped.sort(key=lambda row: str(row["trade_date"]))
        completeness = _completeness(len(mapped), pages)

    if not mapped:
        error_kind = "no_data_for_date"
    elif completeness != "complete":
        error_kind = "completeness_unverified"
    elif errors:
        error_kind = "invalid_response"
    else:
        error_kind = None

    anchor = str(mapped[-1]["trade_date"]) if mapped else None
    if config.frequency == "60" and value_origin is None:
        # 60 分钟 raw 事实表无 value_origin/qfq_anchor_date/adjustment_status 列
        target_rows = [{**row, "source": source} for row in mapped]
    else:
        resolved_origin = value_origin or config.value_origin or "upstream_qfq"
        target_rows = [
            {
                **row,
                "source": source,
                "value_origin": resolved_origin,
                "qfq_anchor_date": anchor,
                "adjustment_status": None,
            }
            for row in mapped
        ]
    target_hash = (
        business_hash(target_rows, config.frequency)
        if target_rows else business_hash([], config.frequency)
    )
    null_sources = {
        "volume": "volume",
        "amount": "amount",
        "turnover_rate": "turnover_rate",
        "change_percent": "change_percent",
        "tradestatus": "tradestatus",
        "is_st": "isST",
    }
    null_counts = {
        name: sum(1 for row in mapped if row.get(source) in (None, ""))
        for name, source in null_sources.items()
    }
    result = {
        "ok": error_kind is None,
        "error_kind": error_kind,
        "errors": errors,
        "rows": target_rows,
        "count": len(mapped),
        "frequency": config.frequency,
        "first_date": str(mapped[0]["trade_date"]) if mapped else None,
        "last_date": anchor,
        "anchor": anchor,
        "completeness": completeness,
        "pages": pages,
        "response_sha256": response_sha256(fields, raw_rows, pages),
        "target_hash": target_hash,
        "null_counts": null_counts,
        "parsed_rows": parsed,
    }
    if bar_check is not None:
        result["bar_completeness"] = bar_check
    return result


def _adapter_result(
    adapter,
    stock_code: str,
    start: str,
    end: str,
    frequency: str = DEFAULT_FREQUENCY,
    adjustflag: str | None = None,
) -> dict:
    """按频率调用适配器逐票完整响应（#364；默认日线保持既有入口）。

    #451：`frequency="60"` 由 `adjustflag` 选择载荷口径——`"3"`=不复权 raw 事实
    （默认），`"2"`=上游前复权 qfq 初始化载荷（与日线同构）。
    """
    if frequency == "60":
        result = adapter.fetch_qfq_minute60_result(
            stock_code, start, end, adjustflag=adjustflag or "3"
        )
    elif frequency == "w":
        result = adapter.fetch_weekly_result(stock_code, start, end)
    else:
        result = adapter.fetch_qfq_daily_result(stock_code, start, end)
    return {
        "fields": list(result.get("fields") or []),
        "raw_rows": list(result.get("raw_rows") or []),
        "rows": list(result.get("rows") or []),
        "pages": int(result.get("pages") or 0),
    }


# --------------------------------------------------------------- manifest

def _policy_seed(run_id: str) -> int:
    return int.from_bytes(hashlib.sha256(run_id.encode()).digest()[:8], "big")


def build_manifest(
    *,
    run_id: str,
    created_at: datetime,
    db_id: str,
    start: str,
    end: str,
    universe: Universe,
    universe_mode: str,
    limit: int | None,
    throttle: float | None,
    max_runtime_seconds: int | None,
    production_enabled: bool,
    backup_dir: str | None = None,
    command: str = TOOL,
    reason: str | None = None,
    frequency: str = DEFAULT_FREQUENCY,
    production_authorization: str | None = None,
) -> dict:
    config = frequency_config(frequency)
    codes = list(universe.codes)
    policy = (
        None if throttle == 0
        else ThrottlePolicy.fixed(throttle, seed=_policy_seed(run_id))
        if throttle is not None
        else ThrottlePolicy.default(seed=_policy_seed(run_id))
    )
    policy_payload = policy.to_dict() if policy is not None else None
    manifest = {
        "schema_version": 2,
        "issue": "214" if command == REFRESH_TOOL else "211",
        "command": command,
        "run_id": run_id,
        "created_at": created_at.isoformat(timespec="seconds"),
        "frequency": config.frequency,
        "db_identity": db_id,
        "start": start,
        "end": end,
        "codes": codes,
        "universe_mode": universe_mode,
        "excluded": list(universe.excluded),
        "universe_count": len(codes) + len(universe.excluded),
        "selected_count": len(codes),
        "limited": limit is not None,
        "limit": limit,
        "fields": list(config.fields),
        "fields_text": ",".join(config.fields),
        "business_key": list(config.business_key),
        "adjustflag": config.adjustflag,
        "throttle": throttle,
        "throttle_policy": policy_payload,
        "throttle_history": [{
            "reason": "run_created",
            "recorded_at": created_at.isoformat(timespec="seconds"),
            "policy": policy_payload,
        }],
        "max_runtime_seconds": max_runtime_seconds,
        "production_enabled": production_enabled,
        "backup_dir": backup_dir,
        "reason": reason,
        "implementation_version": 1,
        "normalization_version": 1,
        "hash_algorithm": "sha256-canonical-v1",
        "codes_sha256": codes_sha256(codes),
    }
    if production_authorization:
        # #432：无外部生产开关时由调用方显式授权的单票 refresh 自愈路径（审计字段）。
        manifest["production_authorization"] = production_authorization
    return manifest


def validate_manifest_for_resume(
    manifest: dict, *, db_id: str, command: str = TOOL,
    frequency: str | None = None,
) -> None:
    """resume 前校验 manifest 身份（含 frequency 与按频率的 fields 字段集）。

    旧 manifest 缺 `frequency` 字段时按 `d` 兼容（仅当日线字段集匹配时通过）；
    `frequency` 显式给出时须与 manifest 精确一致，不匹配直接 ValueError。
    """
    if manifest.get("schema_version") not in (1, 2):
        raise ValueError("manifest schema_version 不兼容")
    manifest_frequency = manifest.get("frequency", DEFAULT_FREQUENCY)
    config = frequency_config(str(manifest_frequency))
    if frequency is not None and frequency != config.frequency:
        raise ValueError(
            f"manifest frequency={config.frequency!r} 与请求 {frequency!r} 不一致"
        )
    if manifest.get("throttle_policy") is not None:
        ThrottlePolicy.from_dict(manifest["throttle_policy"])
    if manifest.get("command") != command:
        raise ValueError(f"manifest command={manifest.get('command')!r} 不是 {command}")
    if manifest.get("db_identity") != db_id:
        raise ValueError("目标数据库 db_identity 与 manifest 不一致")
    if manifest.get("fields") != list(config.fields):
        raise ValueError("manifest fields 与当前实现不一致")
    if manifest.get("hash_algorithm") != "sha256-canonical-v1":
        raise ValueError("manifest hash_algorithm 不兼容")
    if manifest.get("codes_sha256") != codes_sha256(manifest.get("codes") or []):
        raise ValueError("manifest codes 哈希不自洽")
    if bool(manifest.get("production_enabled")) != is_production_enabled():
        raise ValueError("生产开关状态与 manifest 不一致；零上游、零写入退出")


def _manifest_throttle_policy(manifest: dict) -> ThrottlePolicy | None:
    payload = manifest.get("throttle_policy")
    if payload is not None:
        return ThrottlePolicy.from_dict(payload)
    legacy = manifest.get("throttle")
    if legacy is not None and float(legacy) > 0:
        return ThrottlePolicy.fixed(float(legacy), seed=_policy_seed(manifest["run_id"]))
    return None


def _migrate_manifest_throttle(manifest: dict, *, migrated_at: str) -> None:
    if manifest.get("throttle_policy") is not None:
        raise ValueError("当前 manifest 已有区间策略，无需迁移")
    legacy_policy = _manifest_throttle_policy(manifest)
    history = list(manifest.get("throttle_history") or [])
    history.append({
        "reason": "legacy_fixed",
        "recorded_at": migrated_at,
        "policy": legacy_policy.to_dict() if legacy_policy else None,
    })
    new_policy = ThrottlePolicy.default(seed=_policy_seed(manifest["run_id"]))
    history.append({
        "reason": "user_approved_225",
        "recorded_at": migrated_at,
        "policy": new_policy.to_dict(),
    })
    manifest["schema_version"] = 2
    manifest["throttle"] = None
    manifest["throttle_policy"] = new_policy.to_dict()
    manifest["throttle_history"] = history


# ---------------------------------------------------------------- 工件写入

def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _json_default(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    raise TypeError(f"不支持的 JSON 值: {type(value).__name__}")


def _write_json(path: Path, payload: dict) -> None:
    _atomic_write(
        path,
        (
            json.dumps(
                payload, ensure_ascii=False, indent=2, default=_json_default
            ) + "\n"
        ).encode("utf-8"),
    )


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json_gz(path: Path, payload: dict) -> None:
    raw = (
        json.dumps(
            payload, ensure_ascii=False, indent=2, default=_json_default
        ) + "\n"
    ).encode("utf-8")
    _atomic_write(path, gzip.compress(raw, mtime=0))


def _read_json_gz(path: Path) -> dict:
    return json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))


def _append_jsonl(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")


def _report_dir(
    report_dir: str | None,
    start: str,
    end: str,
    command: str = TOOL,
    frequency: str = DEFAULT_FREQUENCY,
) -> Path:
    if report_dir:
        return Path(report_dir)
    if frequency != DEFAULT_FREQUENCY:
        return Path("files") / f"{command}_{frequency}_{start}_{end}"
    return Path("files") / f"{command}_{start}_{end}"


def _prepare_new_report_dir(path: Path) -> None:
    if path.exists():
        if not path.is_dir():
            raise ValueError(f"报告目录不是目录: {path}")
        if any(path.iterdir()):
            raise ValueError(f"报告目录必须不存在或为空: {path}")
    path.mkdir(parents=True, exist_ok=True)
    (path / "stocks").mkdir(exist_ok=True)


def _stock_dir(report: Path, stock_code: str) -> Path:
    return report / "stocks" / stock_code


def _read_state(report: Path, stock_code: str) -> dict | None:
    path = _stock_dir(report, stock_code) / "state.json"
    if not path.exists():
        return None
    try:
        return _read_json(path)
    except (OSError, ValueError):
        return None


def _write_state(report: Path, stock_code: str, **payload) -> dict:
    state = {"updated_at": datetime.now(_UTC).isoformat(timespec="seconds"), **payload}
    _write_json(_stock_dir(report, stock_code) / "state.json", state)
    return state


def _load_staged(
    report: Path, stock_code: str, *, frequency: str = DEFAULT_FREQUENCY
) -> dict:
    directory = _stock_dir(report, stock_code)
    response = _read_json_gz(directory / "response.json.gz")
    validation = _read_json(directory / "validation.json")
    if response.get("stock_code") != stock_code:
        raise ValueError("暂存股票代码不一致")
    validation_frequency = validation.get("frequency", DEFAULT_FREQUENCY)
    if validation_frequency != frequency:
        raise ValueError(
            f"暂存频率 {validation_frequency!r} 与当前运行 {frequency!r} 不一致"
        )
    if response.get("response_sha256") != validation.get("response_sha256"):
        raise ValueError("暂存响应哈希不一致")
    computed = response_sha256(
        response.get("fields") or [], response.get("raw_rows") or [],
        int(response.get("pages") or 0),
    )
    if computed != response.get("response_sha256"):
        raise ValueError("暂存响应内容哈希不一致")
    result = validate_qfq_payload(
        stock_code=stock_code,
        start=validation["start"],
        end=validation["end"],
        source=validation["source"],
        fields=response.get("fields") or [],
        raw_rows=response.get("raw_rows") or [],
        mapped_rows=response.get("mapped_rows") or [],
        pages=int(response.get("pages") or 0),
        frequency=frequency,
    )
    if not result["ok"]:
        raise ValueError(f"暂存响应复验失败: {result['error_kind']}")
    if result["target_hash"] != validation.get("target_hash"):
        raise ValueError("暂存目标哈希与 validation 不一致")
    staged = {"response": response, "validation": validation, **result}
    if frequency == "60":
        staged["minute60_qfq"] = _load_staged_minute60_qfq(
            directory, stock_code, validation
        )
    return staged


def _minute60_qfq_summary(validation: dict) -> dict:
    """#451：60 分钟上游 qfq 载荷的暂存/提交摘要（与 raw 的 validation 分开存）。"""
    return {
        "rows": validation["rows"],
        "target_hash": validation["target_hash"],
        "count": validation["count"],
        "first_date": validation["first_date"],
        "last_date": validation["last_date"],
        "anchor": validation["anchor"],
        "completeness": validation["completeness"],
        "response_sha256": validation["response_sha256"],
    }


def _load_staged_minute60_qfq(
    directory: Path, stock_code: str, validation: dict
) -> dict:
    """#451：读取并复验 60 分钟上游 qfq 暂存载荷（response_qfq/validation_qfq）。"""
    response_path = directory / "response_qfq.json.gz"
    validation_path = directory / "validation_qfq.json"
    if not response_path.exists() or not validation_path.exists():
        raise ValueError(
            "暂存缺少 60 分钟上游 qfq 载荷（response_qfq.json.gz / validation_qfq.json，"
            "#451 口径）；请新建运行"
        )
    response = _read_json_gz(response_path)
    qvalidation = _read_json(validation_path)
    if response.get("stock_code") != stock_code:
        raise ValueError("暂存 60 分钟 qfq 股票代码不一致")
    if response.get("response_sha256") != qvalidation.get("response_sha256"):
        raise ValueError("暂存 60 分钟 qfq 响应哈希不一致")
    computed = response_sha256(
        response.get("fields") or [], response.get("raw_rows") or [],
        int(response.get("pages") or 0),
    )
    if computed != response.get("response_sha256"):
        raise ValueError("暂存 60 分钟 qfq 响应内容哈希不一致")
    result = validate_qfq_payload(
        stock_code=stock_code,
        start=validation["start"],
        end=validation["end"],
        source=qvalidation["source"],
        fields=response.get("fields") or [],
        raw_rows=response.get("raw_rows") or [],
        mapped_rows=response.get("mapped_rows") or [],
        pages=int(response.get("pages") or 0),
        frequency="60",
        adjustflag=2,
        value_origin="upstream_qfq",
    )
    if not result["ok"]:
        raise ValueError(f"暂存 60 分钟 qfq 响应复验失败: {result['error_kind']}")
    if result["target_hash"] != qvalidation.get("target_hash"):
        raise ValueError("暂存 60 分钟 qfq 目标哈希与 validation 不一致")
    return _minute60_qfq_summary(result)


# ---------------------------------------------------------------- preflight

def _preflight(
    conn,
    *,
    manifest: dict,
    report: Path,
    production_enabled: bool,
    run_mode: str,
    production_authorization: str | None = None,
) -> dict:
    db = database_name(conn)
    test_db = _is_test_database(db)
    refresh = manifest.get("command") == REFRESH_TOOL
    config = _manifest_config(manifest)
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: Any = None) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    check("target_db", True, db)
    check(
        "database_authorized",
        test_db or production_enabled or bool(production_authorization),
        db,
    )
    if not test_db:
        check(
            "production_write_enabled",
            production_enabled or bool(production_authorization),
            f"{PRODUCTION_ENV}=true" if production_enabled else (
                f"production_authorization={production_authorization}"
                if production_authorization else "未启用生产写"
            ),
        )
        check(
            "production_universe",
            (
                manifest.get("universe_mode") == "refresh"
                and manifest.get("selected_count") == 1
                and bool(manifest.get("reason"))
                if refresh else
                manifest.get("universe_mode") == "all" and not manifest.get("limited")
            ),
            {
                "universe_mode": manifest.get("universe_mode"),
                "limited": manifest.get("limited"),
                "reason": manifest.get("reason"),
            },
        )
        check(
            "production_start",
            manifest.get("start") in config.production_starts,
            manifest.get("start"),
        )

    with conn.cursor() as cur:
        if refresh:
            cur.execute(
                f"SELECT max(trade_date) FROM {config.business_table}"
                " WHERE stock_code=%s",
                (manifest["codes"][0],),
            )
        else:
            cur.execute(f"SELECT max(trade_date) FROM {config.business_table}")
        qfq_max = cur.fetchone()[0]
    conn.commit()
    check("qfq_max_date", qfq_max is None or qfq_max <= manifest["end"], qfq_max)

    backup_dir = manifest.get("backup_dir")
    if not test_db:
        check("backup_dir", bool(backup_dir), backup_dir)

    state_counts: dict[str, int] = {}
    for code in manifest.get("codes") or []:
        state = _read_state(report, code)
        key = str(state.get("state") or "missing") if state else "missing"
        state_counts[key] = state_counts.get(key, 0) + 1
    ok = all(item["ok"] for item in checks)
    payload = {
        "run_id": manifest["run_id"],
        "run_mode": run_mode,
        "frequency": config.frequency,
        "checkpoints": state_counts,
        "target_db": db,
        "test_db": test_db,
        "start": manifest["start"],
        "end": manifest["end"],
        "selected_count": manifest["selected_count"],
        "universe_count": manifest["universe_count"],
        "excluded_count": len(manifest.get("excluded") or []),
        "limited": bool(manifest.get("limited")),
        "qfq_max_date": qfq_max,
        "request_estimate": {
            # #451：60 分钟每次运行逐票抓两份载荷（raw adjustflag=3 + qfq adjustflag=2）
            "logical_queries": manifest["selected_count"]
            * (2 if config.frequency == "60" else 1),
            "pages_estimate": round(
                manifest["selected_count"]
                * config.pages_per_code
                * (2 if config.frequency == "60" else 1),
                1,
            ),
            "note": config.pages_note,
        },
        "write_tables": list(config.write_tables),
        "max_runtime_seconds": manifest.get("max_runtime_seconds"),
        "backup_dir": backup_dir,
        "throttle_policy": (
            policy.to_dict() if (policy := _manifest_throttle_policy(manifest))
            else None
        ),
        "throttle_history": manifest.get("throttle_history") or [],
        "connection_failure_breaker": {"threshold": 3, "scope": "logical_query"},
        "checks": checks,
        "ok": ok,
    }
    _write_json(report / "preflight.json", payload)
    return payload


# ------------------------------------------------------------------ 提交

def _qfq_lock_key(stock_code: str) -> str:
    return f"qfq_stock:{stock_code}"


def lock_qfq_stock(cur, stock_code: str) -> None:
    """事务级每股咨询锁；与 #212 事件管线共用同一 key。"""
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (_qfq_lock_key(stock_code),))


def lock_qfq_stock_session(conn, stock_code: str) -> None:
    """会话级每股锁：覆盖 #213 整轮追加、上游补偿和逐事件事务。"""
    with conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_lock(hashtext(%s))", (_qfq_lock_key(stock_code),))


def unlock_qfq_stock_session(conn, stock_code: str) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_unlock(hashtext(%s))", (_qfq_lock_key(stock_code),))

_GLOBAL_RUN_LOCK_KEY = 0x211_0001


class QfqWindowBehindData(RuntimeError):
    kind = "window_behind_data"


class QfqCommitConflict(RuntimeError):
    kind = "commit_conflict"


def try_lock_qfq_run(conn) -> bool:
    """会话级全局命令锁：同一目标库只允许一个 qfq-backfill。"""
    with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", (_GLOBAL_RUN_LOCK_KEY,))
        return bool(cur.fetchone()[0])


def unlock_qfq_run(conn) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_unlock(%s)", (_GLOBAL_RUN_LOCK_KEY,))


def _commit_stock(
    conn,
    *,
    report: Path,
    manifest: dict,
    stock_code: str,
    start: str,
    end: str,
    staged: dict,
    source: str,
) -> dict:
    config = _manifest_config(manifest)
    frequency = config.frequency
    target_rows = staged["rows"]
    target_hash = staged["target_hash"]
    anchor = staged["anchor"]
    directory = _stock_dir(report, stock_code)
    pre_rows = select_qfq_business_rows(
        conn, stock_code, start, end, frequency=frequency
    )
    pre_hash = business_hash(pre_rows, frequency)
    refresh = manifest.get("command") == REFRESH_TOOL
    refresh_daily = refresh and frequency == "d"
    minute60_qfq_staged = staged.get("minute60_qfq") if frequency == "60" else None
    minute60_qfq_result: dict[str, Any] | None = None
    pending_cleared = 0
    state = _write_state(
        report, stock_code, state="committing", run_id=manifest["run_id"],
        target_hash=target_hash, pre_hash=pre_hash, anchor=anchor,
        rows=len(target_rows), first_date=staged["first_date"],
        last_date=staged["last_date"],
    )
    try:
        with conn:  # 单事务：锁 + 冲突检查 + 替换 + 台账 + 回读校验
            with conn.cursor() as cur:
                lock_qfq_stock(cur, stock_code)
                cur.execute(
                    f"SELECT max(trade_date) FROM {config.business_table}"
                    " WHERE stock_code=%s",
                    (stock_code,),
                )
                latest = cur.fetchone()[0]
                if latest is not None and str(latest) > end:
                    raise QfqWindowBehindData(
                        f"库内 {stock_code} 最新日期 {latest} 晚于 end={end}；"
                        "禁止用旧窗口覆盖较新事实"
                    )
            pre_rows = select_qfq_business_rows(
                conn, stock_code, start, end, frequency=frequency
            )
            pre_hash = business_hash(pre_rows, frequency)
            with conn.cursor() as cur:
                if refresh_daily:
                    cur.execute(
                        "SELECT count(*) FROM stock_daily_qfq"
                        " WHERE stock_code=%s AND adjustment_status IS NOT NULL",
                        (stock_code,),
                    )
                    pending_cleared = cur.fetchone()[0]
                cur.execute(
                    "SELECT target_hash, window_start, window_end"
                    " FROM qfq_backfill_commit"
                    " WHERE stock_code=%s AND run_id<>%s AND frequency=%s"
                    " AND window_start=%s AND window_end=%s"
                    " ORDER BY committed_at DESC LIMIT 1",
                    (stock_code, manifest["run_id"], frequency, start, end),
                )
                other = cur.fetchone()
            if (
                not refresh
                and other is not None
                and other[1] == start
                and other[2] == end
                and other[0] != pre_hash
            ):
                raise QfqCommitConflict(
                    f"同一窗口 {start}~{end} 内 {stock_code} 存在其他运行的"
                    f"较新业务版本（{other[0]} != 当前 {pre_hash}）；禁止覆盖"
                )
            state["pre_hash"] = pre_hash
            state["pending_cleared"] = pending_cleared
            _write_json(directory / "state.json", state)
            with conn.cursor() as cur:
                if refresh_daily:
                    cleared = clear_qfq_pending(cur, stock_code)
                    if cleared != pending_cleared:
                        raise ValueError(
                            f"pending 清除数不一致: {cleared} != {pending_cleared}"
                        )
                if frequency == "d":
                    replace_daily_qfq_rows(
                        cur, stock_code, start, end, target_rows, source,
                        anchor=anchor,
                    )
                elif frequency == "60":
                    minute60_staged = cast(dict[str, Any], minute60_qfq_staged)
                    replace_minute60_raw_rows(
                        cur, stock_code, start, end, target_rows, source
                    )
                    replace_minute60_qfq_rows(
                        cur, stock_code, start, end,
                        minute60_staged["rows"], source,
                        value_origin="upstream_qfq",
                        anchor=minute60_staged["anchor"],
                    )
                else:
                    raise ValueError(
                        f"qfq 提交不支持 frequency={frequency!r}"
                    )
                insert_qfq_commit(
                    cur,
                    run_id=manifest["run_id"],
                    stock_code=stock_code,
                    frequency=frequency,
                    target_hash=target_hash,
                    pre_hash=pre_hash,
                    rows=len(target_rows),
                    first_date=staged["first_date"],
                    last_date=staged["last_date"],
                    anchor_date=anchor,
                    window_start=start,
                    window_end=end,
                )
            post_rows = select_qfq_business_rows(
                conn, stock_code, start, end, frequency=frequency
            )
            post_hash = business_hash(post_rows, frequency)
            if post_hash != target_hash:
                raise ValueError(
                    f"提交后业务哈希不一致: {post_hash} != {target_hash}"
                )
            if len(post_rows) != len(target_rows):
                raise ValueError(
                    f"提交后行数不一致: {len(post_rows)} != {len(target_rows)}"
                )
            if post_rows and (
                str(post_rows[0]["trade_date"]) != staged["first_date"]
                or str(post_rows[-1]["trade_date"]) != staged["last_date"]
            ):
                raise ValueError("提交后首末日期不一致")
            if frequency == "60":
                minute60_staged = cast(dict[str, Any], minute60_qfq_staged)
                post_qfq = select_minute60_qfq_rows(conn, stock_code, start, end)
                post_qfq_hash = business_hash(post_qfq, frequency)
                if post_qfq_hash != minute60_staged["target_hash"]:
                    raise ValueError(
                        "提交后 60 分钟 qfq 业务哈希不一致: "
                        f"{post_qfq_hash} != {minute60_staged['target_hash']}"
                    )
                if len(post_qfq) != len(minute60_staged["rows"]):
                    raise ValueError(
                        "提交后 60 分钟 qfq 行数不一致: "
                        f"{len(post_qfq)} != {len(minute60_staged['rows'])}"
                    )
                if post_qfq and (
                    str(post_qfq[0]["trade_date"])
                    != minute60_staged["first_date"]
                    or str(post_qfq[-1]["trade_date"])
                    != minute60_staged["last_date"]
                ):
                    raise ValueError("提交后 60 分钟 qfq 首末日期不一致")
                minute60_qfq_result = {
                    "rows": len(post_qfq),
                    "target_hash": post_qfq_hash,
                    "anchor": minute60_staged["anchor"],
                    "value_origin": "upstream_qfq",
                }
            ledger = select_qfq_commit(
                conn, manifest["run_id"], stock_code, frequency=frequency
            )
            if ledger is None:
                raise ValueError("提交台账缺失")
            if ledger["target_hash"] != target_hash:
                raise ValueError("提交台账 target_hash 不一致")
    except Exception as exc:
        _write_json(directory / "commit.json", {
            "state": "commit_failed",
            "run_id": manifest["run_id"],
            "error": f"{type(exc).__name__}: {exc}",
            "pre_hash": pre_hash,
            "target_hash": target_hash,
            "at": datetime.now(_UTC).isoformat(timespec="seconds"),
        })
        raise
    _write_json(directory / "commit.json", {
        "state": "committed",
        "run_id": manifest["run_id"],
        "pre_hash": pre_hash,
        "target_hash": target_hash,
        "rows": len(target_rows),
        "first_date": staged["first_date"],
        "last_date": staged["last_date"],
        "anchor_date": anchor,
        "pending_cleared": pending_cleared,
        "committed_at": datetime.now(_UTC).isoformat(timespec="seconds"),
        **({"minute60_qfq": minute60_qfq_result}
           if minute60_qfq_result is not None else {}),
    })
    _write_state(
        report, stock_code, state="committed", run_id=manifest["run_id"],
        target_hash=target_hash, pre_hash=pre_hash, anchor=anchor,
        rows=len(target_rows), first_date=staged["first_date"],
        last_date=staged["last_date"], pending_cleared=pending_cleared,
    )
    record_collection(
        conn,
        trade_date=end,
        section=config.log_section,
        status="ok",
        source=source,
        rows=len(target_rows),
        detail=(
            f"{manifest['command']} run={manifest['run_id']} code={stock_code}"
            f" {start}~{end} anchor={anchor} pending_cleared={pending_cleared}"
        ),
        started_at=None,
    )
    return {
        "committed": True,
        "rows": len(target_rows),
        "first_date": staged["first_date"],
        "last_date": staged["last_date"],
        "pre_hash": pre_hash,
        "target_hash": target_hash,
        "anchor": anchor,
        "pending_cleared": pending_cleared,
        "minute60_qfq": minute60_qfq_result,
    }


def _recover_committing(
    conn,
    *,
    report: Path,
    manifest: dict,
    stock_code: str,
    start: str,
    end: str,
    state: dict,
    source: str,
) -> dict:
    frequency = _manifest_config(manifest).frequency
    post_rows = select_qfq_business_rows(
        conn, stock_code, start, end, frequency=frequency
    )
    post_hash = business_hash(post_rows, frequency)
    ledger = select_qfq_commit(
        conn, manifest["run_id"], stock_code, frequency=frequency
    )
    target_hash = state.get("target_hash")
    if ledger is not None and ledger["target_hash"] == target_hash == post_hash:
        _write_json(_stock_dir(report, stock_code) / "commit.json", {
            "state": "committed",
            "recovered": True,
            "run_id": manifest["run_id"],
            "target_hash": target_hash,
            "pre_hash": state.get("pre_hash"),
            "rows": len(post_rows),
            "first_date": post_rows[0]["trade_date"] if post_rows else None,
            "last_date": post_rows[-1]["trade_date"] if post_rows else None,
            "anchor_date": state.get("anchor"),
            "pending_cleared": state.get("pending_cleared"),
            "committed_at": datetime.now(_UTC).isoformat(timespec="seconds"),
        })
        _write_state(
            report, stock_code, state="committed", run_id=manifest["run_id"],
            target_hash=target_hash, pre_hash=state.get("pre_hash"),
            anchor=state.get("anchor"), rows=len(post_rows),
            first_date=post_rows[0]["trade_date"] if post_rows else None,
            last_date=post_rows[-1]["trade_date"] if post_rows else None,
            pending_cleared=state.get("pending_cleared"),
        )
        return {
            "recovered": "committed",
            "rows": len(post_rows),
            "first_date": post_rows[0]["trade_date"] if post_rows else None,
            "last_date": post_rows[-1]["trade_date"] if post_rows else None,
            "target_hash": target_hash,
            "pre_hash": state.get("pre_hash"),
            "anchor": state.get("anchor"),
            "pending_cleared": state.get("pending_cleared"),
        }
    if ledger is None and post_hash == state.get("pre_hash"):
        staged = _load_staged(report, stock_code, frequency=frequency)
        if staged["target_hash"] != target_hash:
            raise ValueError("暂存目标哈希与 committing 状态不一致")
        return _commit_stock(
            conn, report=report, manifest=manifest, stock_code=stock_code,
            start=start, end=end, staged=staged, source=source,
        )
    raise ValueError(
        "checkpoint_conflict：无法用台账/哈希证明已提交或未提交，禁止自动重抓"
    )


# ---------------------------------------------------------------- 运行主体

# 正常协议节奏统一由 BaostockApi 承载（#225）；本模块不再叠加每股 Pacer。


def _budget_total(provider: Callable[[], dict | None] | None) -> int | None:
    if provider is None:
        return None
    try:
        snapshot = provider()
    except Exception:  # noqa: BLE001 - 预算读取不拖垮主流程
        return None
    if not isinstance(snapshot, dict):
        return None
    total = snapshot.get("total")
    return int(total) if total is not None else None


def _is_connection_failure(exc: Exception) -> bool:
    if isinstance(exc, BaostockTimeout):
        return True
    if isinstance(exc, BaostockUpstreamError):
        return bool(exc.details.get("retryable"))
    return isinstance(exc, FetchError) and exc.kind == "connection"


def _failure(
    stock_code: str,
    stage: str,
    error_kind: str,
    error: str,
    *,
    resumable: bool,
    committed: bool = False,
    next_action: str = "",
) -> dict:
    return {
        "stock_code": stock_code,
        "stage": stage,
        "error_kind": error_kind,
        "error": error,
        "resumable": resumable,
        "committed": committed,
        "next_action": next_action,
    }


def _log_request(
    report: Path,
    *,
    stock_code: str,
    start: str,
    end: str,
    pages: int,
    actions: int | None,
    before: int | None,
    after: int | None,
    duration: float,
    outcome: str,
    error: str | None = None,
) -> int:
    if actions is None:
        actions = (after - before) if (after is not None and before is not None) else 0
    actions = max(0, int(actions))
    _append_jsonl(report / "requests.jsonl", {
        "stock_code": stock_code,
        "start": start,
        "end": end,
        "pages": pages,
        "protocol_actions": actions,
        "budget_before": before,
        "budget_after": after,
        "duration_s": round(duration, 3),
        "outcome": outcome,
        "error": error,
    })
    return actions


def _write_csv(path: Path, fields: Sequence[str], rows: Sequence[dict]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(fields))
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field) for field in fields})
    os.replace(tmp, path)


def _progress_log(
    started: float, index: int, total: int, stock_code: str,
    committed: int, failed: int, requests: int,
) -> None:
    elapsed = time.monotonic() - started
    if index % 50 == 0 or elapsed >= 60:
        sys.stderr.write(
            f"[qfq-backfill] {index}/{total} current={stock_code}"
            f" committed={committed} failed={failed} requests={requests}"
            f" elapsed={elapsed:.0f}s\n"
        )
        sys.stderr.flush()


def _error(msg: str, *, kind: str | None = None, **extra) -> dict:
    payload = {
        "status": "error",
        "job": TOOL,
        "error": msg,
        "error_kind": kind,
    }
    payload.update(extra)
    return payload


def _load_resume_plan(
    report: Path, *, db_id: str, command: str = TOOL,
    frequency: str | None = None,
) -> dict:
    manifest_path = report / "manifest.json"
    if not manifest_path.exists():
        raise ValueError(f"resume 缺少 manifest: {manifest_path}")
    manifest = _read_json(manifest_path)
    validate_manifest_for_resume(
        manifest, db_id=db_id, command=command, frequency=frequency
    )
    return manifest


def _normalize_codes(codes: str | Sequence[str] | None) -> list[str] | None:
    if codes is None:
        return None
    parts = codes.split(",") if isinstance(codes, str) else list(codes)
    return [str(part).strip() for part in parts if str(part).strip()]


def _refresh_window_over_limit(start: str, end: str) -> bool:
    return (
        datetime.strptime(end, "%Y%m%d") - datetime.strptime(start, "%Y%m%d")
    ).days > 183


def _run_qfq_operation(
    *,
    all_market: bool = False,
    codes: str | Sequence[str] | None = None,
    start: str | None = None,
    end: str | None = None,
    report_dir: str | None = None,
    throttle: float | None = None,
    max_runtime_seconds: int | None = None,
    limit: int | None = None,
    resume: bool = False,
    backup_dir: str | None = None,
    adapters: Sequence[QfqDailyAdapter] | None = None,
    now: datetime | None = None,
    budget_provider: Callable[[], dict | None] | None = None,
    progress: Callable[[dict], None] | None = None,
    operation: str = TOOL,
    reason: str | None = None,
    migrate_throttle: bool = False,
    allow_full_history_test: bool = False,
    frequency: str | None = None,
    production_authorization: str | None = None,
) -> dict:
    """执行 qfq 初始化或单票恢复；返回结构化结果，不抛业务异常。"""
    refresh = operation == REFRESH_TOOL
    authorization = (production_authorization or "").strip() or None
    if authorization is not None and not refresh:
        return _error(
            "production_authorization 只允许单票 qfq-refresh 路径使用",
            kind="invalid_args",
        )
    if frequency is not None and frequency not in FREQUENCIES:
        return _error(
            f"不支持的 frequency: {frequency!r}（允许 {', '.join(FREQUENCIES)}）",
            kind="invalid_args",
        )
    if frequency is not None:
        config = frequency_config(frequency)
        if not refresh and not config.supports_backfill:
            return _error(
                f"qfq-backfill 不支持 --frequency {frequency}：周线不建 raw 事实表、"
                "不做历史回填（ADR 0030 §1）；混合隔离票刷新请用 "
                "qfq-refresh --frequency w",
                kind="unsupported",
            )
    if refresh and frequency not in (None, "d", "60"):
        return _error(
            f"qfq-refresh --frequency {frequency} 由 run_frequency_refresh 分派承接"
            "（周线走 run_weekly_refresh），不进入本日线回填操作",
            kind="unsupported",
        )
    params = {
        "all": all_market, "codes": codes if isinstance(codes, str) else None,
        "start": start, "end": end, "report_dir": report_dir,
        "throttle": throttle, "max_runtime_seconds": max_runtime_seconds,
        "limit": limit, "resume": resume, "reason": reason,
        "migrate_throttle": migrate_throttle, "frequency": frequency,
    }
    code_list = _normalize_codes(codes)
    if migrate_throttle and not resume:
        return _error("--migrate-throttle 只能与 --resume 一起使用", kind="invalid_args")
    if throttle is not None and (not math.isfinite(throttle) or throttle < 0):
        return _error("throttle 必须是有限的非负数", kind="invalid_args")
    if resume:
        if (
            all_market or code_list is not None or limit is not None
            or end is not None
            or (start is not None and start != DEFAULT_START)
            or throttle is not None
            or backup_dir is not None
        ):
            return _error(
                "--resume 只能配 --report-dir；运行参数从 manifest 读取",
                kind="invalid_args",
            )
        if not report_dir:
            return _error("--resume 必须提供 --report-dir", kind="invalid_args")
    else:
        if refresh:
            if all_market or code_list is None or len(code_list) != 1 or limit is not None:
                return _error(
                    "qfq-refresh 必须且只能指定一个 --code，不支持 --all/--limit",
                    kind="invalid_args",
                )
            if not reason or not reason.strip():
                return _error("qfq-refresh 必须提供 --reason", kind="invalid_args")
        elif all_market == (code_list is not None):
            return _error(
                "必须且只能选择 --all 或 --codes", kind="invalid_args"
            )
        if limit is not None and limit <= 0:
            return _error("--limit 必须为正整数", kind="invalid_args")
    conn, err = connect()
    if err:
        return _error(err, kind="db_unavailable")
    try:
        # 先判定目标库与生产开关，再执行任何 DDL；未授权时严格零写入退出。
        # #432：日常增量自愈传入的 production_authorization 只对单票 qfq-refresh
        # 放开此门（须已有 report/backup 目录与 max_runtime_seconds），批量入口不变。
        db_id = db_identity(conn)
        production_enabled = is_production_enabled()
        db = database_name(conn)
        test_db = _is_test_database(db)
        if not test_db and not production_enabled and authorization is None:
            return _error(
                f"目标库 {db} 不是 qstock_test*，且未设置 {PRODUCTION_ENV}=true；"
                "零上游、零写入退出",
                kind="production_disabled",
            )
        if not test_db and max_runtime_seconds is None and not resume:
            return _error(
                "生产初始化必须提供 --max-runtime-seconds", kind="invalid_args"
            )
        try:
            ensure_schema(conn)
        except Exception as exc:  # noqa: BLE001
            return _error(f"建表失败: {exc}", kind="schema_failed")
        if not try_lock_qfq_run(conn):
            return _error(
                "另一个 qfq-backfill 正在运行（全局命令锁）",
                kind="qfq_locked",
            )

        if resume:
            assert report_dir is not None
            report = Path(report_dir)
            try:
                manifest = _load_resume_plan(
                    report, db_id=db_id, command=operation, frequency=frequency
                )
            except (OSError, ValueError) as exc:
                return _error(str(exc), kind="manifest_mismatch")
            config = _manifest_config(manifest)
            if refresh and config.frequency not in ("d", "60"):
                return _error(
                    f"qfq-refresh --frequency {config.frequency} 由 "
                    "run_frequency_refresh 分派承接（周线走 run_weekly_refresh），"
                    "不进入本 qfq 回填操作",
                    kind="unsupported",
                )
            if not refresh and not config.supports_backfill:
                return _error(
                    "qfq-backfill 不支持 --frequency w：周线不建 raw 事实表、"
                    "不做历史回填（ADR 0030 §1）",
                    kind="unsupported",
                )
            start_d = manifest["start"]
            end_d = manifest["end"]
            if (
                refresh and config.frequency == "d" and test_db and adapters is None
                and _refresh_window_over_limit(start_d, end_d)
            ):
                needs_fetch = any(
                    (_read_state(report, code) or {}).get("state") in (None, "fetching")
                    for code in manifest.get("codes") or []
                )
                if needs_fetch:
                    return _error(
                        "真实上游 refresh resume 窗口不得超过 183 个自然日；"
                        "完整 2012 行为请使用 fake/暂存响应",
                        kind="invalid_args",
                    )
            if not test_db and manifest.get("limited"):
                return _error("--limit 只允许 qstock_test*", kind="test_db_required")
            if not test_db and manifest.get("universe_mode") != (
                "refresh" if refresh else "all"
            ):
                return _error(
                    "生产 refresh 必须是单票" if refresh else "--codes 只允许 qstock_test*",
                    kind="test_db_required" if not refresh else "invalid_args",
                )
            if not test_db and refresh and not manifest.get("reason"):
                return _error("生产 refresh 缺少 reason", kind="invalid_args")
            if not test_db and start_d not in config.production_starts:
                if config.frequency == "d":
                    message = (
                        f"生产初始化 --start 只允许 {DEFAULT_START}（默认）"
                        f" 或 {FULL_HISTORY_START}（全历史扩展）"
                    )
                else:
                    message = (
                        f"生产初始化 --frequency {config.frequency} --start 只允许 "
                        + " / ".join(config.production_starts)
                    )
                return _error(message, kind="invalid_args")
            if not test_db and not manifest.get("backup_dir"):
                return _error("生产 resume 缺少备份位置", kind="backup_required")
            if not test_db and manifest.get("max_runtime_seconds") is None:
                return _error(
                    "生产 resume 缺少 max_runtime_seconds", kind="invalid_args"
                )
            max_runtime_seconds = manifest.get("max_runtime_seconds")
            if migrate_throttle:
                try:
                    _migrate_manifest_throttle(
                        manifest,
                        migrated_at=_utc_now(now).isoformat(timespec="seconds"),
                    )
                except ValueError as exc:
                    return _error(str(exc), kind="manifest_mismatch")
                _write_json(report / "manifest.json", manifest)
        else:
            config = frequency_config(frequency or DEFAULT_FREQUENCY)
            requested_start = (
                start if start is not None else config.default_start
            )
            try:
                end_d = resolve_end(end, now=now)
                start_d = normalize_date(requested_start)
            except ValueError as exc:
                return _error(str(exc), kind="invalid_args")
            if start_d > end_d:
                return _error(f"start({start_d}) 晚于 end({end_d})", kind="invalid_args")
            if (refresh and test_db and adapters is None and not allow_full_history_test
                    and config.frequency == "d"):
                if _refresh_window_over_limit(start_d, end_d):
                    return _error(
                        "真实上游 refresh 测试窗口不得超过 183 个自然日；"
                        "完整 2012 行为请使用 fake/暂存响应",
                        kind="invalid_args",
                    )
            if not test_db and code_list is not None and not refresh:
                return _error("--codes 只允许 qstock_test*", kind="test_db_required")
            if not test_db and limit is not None:
                return _error("--limit 只允许 qstock_test*", kind="test_db_required")
            if not test_db and start_d not in config.production_starts:
                if config.frequency == "d":
                    message = (
                        f"生产初始化 --start 只允许 {DEFAULT_START}（默认）"
                        f" 或 {FULL_HISTORY_START}（全历史扩展）"
                    )
                else:
                    message = (
                        f"生产初始化 --frequency {config.frequency} --start 只允许 "
                        + " / ".join(config.production_starts)
                    )
                return _error(message, kind="invalid_args")
            if not test_db and not backup_dir:
                return _error("生产初始化必须提供 --backup-dir", kind="backup_required")
            if all_market:
                all_codes = select_stock_codes(conn)
                conn.commit()
                universe = select_universe(all_codes)
            else:
                universe = select_universe(code_list or [])
                if universe.excluded:
                    return _error(
                        "北交所代码不在本票实现范围: "
                        + ",".join(universe.excluded)
                        + "；BSE opt-in 归 #168",
                        kind="unsupported",
                    )
            if not universe.codes:
                return _error("Universe 为空", kind="empty_universe")
            if limit is not None:
                universe = Universe(
                    codes=universe.codes[:limit], excluded=universe.excluded
                )
            run_id = new_run_id(now)
            created_at = _utc_now(now)
            manifest = build_manifest(
                run_id=run_id,
                created_at=created_at,
                db_id=db_id,
                start=start_d,
                end=end_d,
                universe=universe,
                universe_mode=(
                    "refresh" if refresh else "all" if all_market else "codes"
                ),
                limit=limit,
                throttle=throttle,
                max_runtime_seconds=max_runtime_seconds,
                production_enabled=production_enabled,
                backup_dir=backup_dir,
                command=operation,
                reason=reason.strip() if reason else None,
                frequency=config.frequency,
                production_authorization=authorization,
            )
            report = _report_dir(
                report_dir, start_d, end_d, command=operation,
                frequency=config.frequency,
            )
            try:
                _prepare_new_report_dir(report)
            except (OSError, ValueError) as exc:
                return _error(str(exc), kind="report_dir")
            _write_json(report / "manifest.json", manifest)

        preflight = _preflight(
            conn,
            manifest=manifest,
            report=report,
            production_enabled=production_enabled,
            run_mode="resume" if resume else "new",
            production_authorization=authorization,
        )
        if not preflight["ok"]:
            failed = [c for c in preflight["checks"] if not c["ok"]]
            return _error(
                "预检失败: " + "; ".join(f"{c['check']}={c['detail']}" for c in failed),
                kind="preflight_failed",
                preflight=preflight,
                report_dir=str(report),
            )

        if adapters is None:
            _configure_baostock_throttle(manifest, report)
        codes_all = list(manifest["codes"])
        if backup_dir and not resume:
            try:
                # #367：按频率备份（d=既有日线 schema 1；60=raw+qfq schema 2），
                # 不再让 60 分钟运行用日线-only 备份冒充 minute60 已备份。
                from .qfq_backup import backup_frequency

                suffix = "" if config.frequency == "d" else f"__{config.frequency}"
                backup_path = Path(backup_dir) / (
                    f"qfq_backup_{manifest['run_id']}{suffix}.json.gz"
                )
                backup = backup_frequency(
                    conn, backup_path, frequency=config.frequency,
                    stock_codes=codes_all, run_id=manifest["run_id"],
                )
                _write_json(Path(backup_dir) / "backup.json", {
                    **backup, "run_id": manifest["run_id"],
                    "frequency": config.frequency,
                })
            except Exception as exc:  # noqa: BLE001 - 备份失败必须先于第一次写入停止
                return _error(
                    f"备份失败: {type(exc).__name__}: {exc}",
                    kind="backup_failed", report_dir=str(report),
                )
        if resume and manifest.get("backup_dir") and not test_db:
            if not (Path(manifest["backup_dir"]) / "backup.json").exists():
                return _error(
                    "resume 缺少备份工件", kind="backup_missing",
                    report_dir=str(report),
                )

        adapter = adapters[0] if adapters else _default_adapter()
        source = getattr(adapter, "name", "baostock")
        frequency = config.frequency
        started = time.monotonic()
        total = len(codes_all)
        previous_summary: dict = {}
        if resume:
            try:
                previous_summary = _read_json(report / "summary.json")
            except (OSError, ValueError):
                previous_summary = {}
        committed = 0
        skipped = 0
        failed_rows: list[dict] = []
        failures: dict[str, dict] = {}
        committed_hashes: list[dict] = []
        minute60_results: list[dict] = []
        requests = int(previous_summary.get("requests") or 0)
        pages_total = int(previous_summary.get("pages") or 0)
        actions_total = int(previous_summary.get("protocol_actions") or 0)
        previous_elapsed = float(
            previous_summary.get("total_elapsed_s")
            or previous_summary.get("elapsed_s")
            or 0
        )
        previous_requests = requests
        budget_before = _budget_total(budget_provider)
        stopped: str | None = None
        connection_failures = 0
        index = 0

        for index, stock_code in enumerate(codes_all, 1):
            if max_runtime_seconds is not None and (
                time.monotonic() - started >= max_runtime_seconds
            ):
                stopped = "runtime"
                break
            state = _read_state(report, stock_code) or {}
            state_name = state.get("state")
            stage = state_name or "fetching"
            try:
                if state_name == "committed":
                    stage = "committed"
                    post_rows = select_qfq_business_rows(
                        conn, stock_code, start_d, end_d, frequency=frequency
                    )
                    if business_hash(post_rows, frequency) != state.get("target_hash"):
                        raise ValueError("committed 状态与库内业务哈希不一致")
                    conn.commit()
                    skipped += 1
                    committed += 1
                    committed_hashes.append({
                        "stock_code": stock_code,
                        "rows": len(post_rows),
                        "first_date": post_rows[0]["trade_date"] if post_rows else None,
                        "last_date": post_rows[-1]["trade_date"] if post_rows else None,
                        "hash": state.get("target_hash"),
                    })
                    continue
                if state_name in ("invalid", "conflict"):
                    stage = state_name
                    failures[stock_code] = _failure(
                        stock_code, state_name, state.get("error_kind") or state_name,
                        state.get("error") or "此前运行已停止，resume 不自动重抓",
                        resumable=False, next_action="人工核对后新建运行",
                    )
                    continue
                if state_name == "committing":
                    stage = "committing"
                    result = _recover_committing(
                        conn, report=report, manifest=manifest,
                        stock_code=stock_code, start=start_d, end=end_d,
                        state=state, source=source,
                    )
                    committed += 1
                    committed_hashes.append({
                        "stock_code": stock_code,
                        "rows": result.get("rows"),
                        "first_date": result.get("first_date"),
                        "last_date": result.get("last_date"),
                        "hash": result.get("target_hash"),
                    })
                    continue
                if state_name == "fetched_valid":
                    stage = "committing"
                    staged = _load_staged(
                        report, stock_code, frequency=frequency
                    )
                    result = _commit_stock(
                        conn, report=report, manifest=manifest,
                        stock_code=stock_code, start=start_d, end=end_d,
                        staged=staged, source=source,
                    )
                    committed += 1
                    if result.get("minute60_qfq") is not None:
                        minute60_results.append({
                            "stock_code": stock_code,
                            "result": result["minute60_qfq"],
                        })
                    committed_hashes.append({
                        "stock_code": stock_code,
                        "rows": result["rows"],
                        "first_date": result["first_date"],
                        "last_date": result["last_date"],
                        "hash": result["target_hash"],
                    })
                    continue

                # 新抓取（state 缺失或 fetching）
                _write_state(
                    report, stock_code, state="fetching", run_id=manifest["run_id"],
                    start=start_d, end=end_d,
                )
                before = _budget_total(budget_provider)
                fetch_started = time.monotonic()
                try:
                    payload = _adapter_result(
                        adapter, stock_code, start_d, end_d, frequency=frequency
                    )
                    qfq_payload = (
                        _adapter_result(
                            adapter, stock_code, start_d, end_d,
                            frequency=frequency, adjustflag="2",
                        )
                        if frequency == "60" else None
                    )
                except BaostockBudgetExhausted as exc:
                    stopped = "budget"
                    failures[stock_code] = _failure(
                        stock_code, "fetching", "baostock_budget_exhausted",
                        str(exc), resumable=True, next_action="次日 resume",
                    )
                    after = _budget_total(budget_provider)
                    actions_total += _log_request(
                        report, stock_code=stock_code, start=start_d, end=end_d,
                        pages=0, actions=None, before=before, after=after,
                        duration=time.monotonic() - fetch_started,
                        outcome="baostock_budget_exhausted", error=str(exc),
                    )
                    requests += 1
                    break
                except (BaostockLocked, BaostockBlacklisted, BaostockLoginLimit) as exc:
                    stopped = "fatal"
                    kind = getattr(exc, "kind", "baostock_fatal")
                    failures[stock_code] = _failure(
                        stock_code, "fetching", kind, str(exc),
                        resumable=False, next_action="人工核对租约/账号状态",
                    )
                    after = _budget_total(budget_provider)
                    actions_total += _log_request(
                        report, stock_code=stock_code, start=start_d, end=end_d,
                        pages=0, actions=None, before=before, after=after,
                        duration=time.monotonic() - fetch_started,
                        outcome=kind, error=str(exc),
                    )
                    requests += 1
                    break
                except BaostockError as exc:
                    # 超时/上游瞬时错误按单票失败隔离；致命错误已在上面的分支停止。
                    kind = getattr(exc, "kind", "baostock_error")
                    failures[stock_code] = _failure(
                        stock_code, "fetching", kind, str(exc),
                        resumable=True, next_action="resume 重抓该票",
                    )
                    after = _budget_total(budget_provider)
                    actions_total += _log_request(
                        report, stock_code=stock_code, start=start_d, end=end_d,
                        pages=0, actions=None, before=before, after=after,
                        duration=time.monotonic() - fetch_started,
                        outcome=kind, error=str(exc),
                    )
                    requests += 1
                    if _is_connection_failure(exc):
                        connection_failures += 1
                        if connection_failures >= 3:
                            stopped = "upstream_unreachable"
                            break
                    else:
                        connection_failures = 0
                    continue
                except FetchError as exc:
                    kind = fetch_failure_kind(exc)
                    error_kind = (
                        "upstream_unreachable" if kind == "connection"
                        else "unsupported" if kind == "unsupported"
                        else "fetch_failed"
                    )
                    failures[stock_code] = _failure(
                        stock_code, "fetching", error_kind, str(exc),
                        resumable=True, next_action="resume 重抓该票",
                    )
                    after = _budget_total(budget_provider)
                    actions_total += _log_request(
                        report, stock_code=stock_code, start=start_d, end=end_d,
                        pages=0, actions=None, before=before, after=after,
                        duration=time.monotonic() - fetch_started,
                        outcome=error_kind, error=str(exc),
                    )
                    requests += 1
                    if _is_connection_failure(exc):
                        connection_failures += 1
                        if connection_failures >= 3:
                            stopped = "upstream_unreachable"
                            break
                    else:
                        connection_failures = 0
                    continue
                connection_failures = 0
                duration = time.monotonic() - fetch_started
                after = _budget_total(budget_provider)
                total_pages = payload["pages"] + (
                    qfq_payload["pages"] if qfq_payload is not None else 0
                )
                fetch_queries = 2 if qfq_payload is not None else 1
                actions = (
                    (after - before)
                    if (after is not None and before is not None)
                    else fetch_queries + total_pages
                )
                pages_total += total_pages
                actions_total += max(0, int(actions))
                requests += 1
                validation = validate_qfq_payload(
                    stock_code=stock_code, start=start_d, end=end_d,
                    source=source, fields=payload["fields"],
                    raw_rows=payload["raw_rows"], mapped_rows=payload["rows"],
                    pages=payload["pages"], frequency=frequency,
                )
                qfq_validation = None
                if qfq_payload is not None:
                    qfq_validation = validate_qfq_payload(
                        stock_code=stock_code, start=start_d, end=end_d,
                        source=source, fields=qfq_payload["fields"],
                        raw_rows=qfq_payload["raw_rows"],
                        mapped_rows=qfq_payload["rows"],
                        pages=qfq_payload["pages"], frequency=frequency,
                        adjustflag=2, value_origin="upstream_qfq",
                    )
                both_ok = validation["ok"] and (
                    qfq_validation is None or qfq_validation["ok"]
                )
                failed_validation = (
                    validation if not validation["ok"]
                    else (qfq_validation or validation)
                )
                _write_json_gz(_stock_dir(report, stock_code) / "response.json.gz", {
                    "stock_code": stock_code,
                    "start": start_d,
                    "end": end_d,
                    "fields": payload["fields"],
                    "raw_rows": payload["raw_rows"],
                    "mapped_rows": payload["rows"],
                    "pages": payload["pages"],
                    "response_sha256": validation["response_sha256"],
                    "fetched_at": datetime.now(_UTC).isoformat(timespec="seconds"),
                })
                _write_json(_stock_dir(report, stock_code) / "validation.json", {
                    "stock_code": stock_code, "start": start_d, "end": end_d,
                    "frequency": frequency,
                    "source": source, "ok": validation["ok"],
                    "error_kind": validation["error_kind"],
                    "errors": validation["errors"],
                    "count": validation["count"],
                    "first_date": validation["first_date"],
                    "last_date": validation["last_date"],
                    "anchor": validation["anchor"],
                    "completeness": validation["completeness"],
                    "pages": validation["pages"],
                    "response_sha256": validation["response_sha256"],
                    "target_hash": validation["target_hash"],
                    "null_counts": validation["null_counts"],
                    **(
                        {"bar_completeness": validation["bar_completeness"]}
                        if "bar_completeness" in validation else {}
                    ),
                })
                if qfq_payload is not None:
                    qfq_check = cast(dict[str, Any], qfq_validation)
                    _write_json_gz(
                        _stock_dir(report, stock_code) / "response_qfq.json.gz",
                        {
                            "stock_code": stock_code,
                            "start": start_d,
                            "end": end_d,
                            "fields": qfq_payload["fields"],
                            "raw_rows": qfq_payload["raw_rows"],
                            "mapped_rows": qfq_payload["rows"],
                            "pages": qfq_payload["pages"],
                            "response_sha256": qfq_check["response_sha256"],
                            "fetched_at": datetime.now(_UTC).isoformat(timespec="seconds"),
                        },
                    )
                    _write_json(
                        _stock_dir(report, stock_code) / "validation_qfq.json",
                        {
                            "stock_code": stock_code, "start": start_d, "end": end_d,
                            "frequency": frequency,
                            "source": source, "ok": qfq_check["ok"],
                            "error_kind": qfq_check["error_kind"],
                            "errors": qfq_check["errors"],
                            "count": qfq_check["count"],
                            "first_date": qfq_check["first_date"],
                            "last_date": qfq_check["last_date"],
                            "anchor": qfq_check["anchor"],
                            "completeness": qfq_check["completeness"],
                            "pages": qfq_check["pages"],
                            "response_sha256": qfq_check["response_sha256"],
                            "target_hash": qfq_check["target_hash"],
                            "null_counts": qfq_check["null_counts"],
                            **(
                                {"bar_completeness": qfq_check["bar_completeness"]}
                                if "bar_completeness" in qfq_check else {}
                            ),
                        },
                    )
                _log_request(
                    report, stock_code=stock_code, start=start_d, end=end_d,
                    pages=total_pages, actions=actions, before=before,
                    after=after, duration=duration,
                    outcome="ok" if both_ok else failed_validation["error_kind"],
                    error=None if both_ok else "; ".join(failed_validation["errors"]),
                )
                if not both_ok:
                    _write_state(
                        report, stock_code, state="invalid",
                        run_id=manifest["run_id"],
                        error_kind=failed_validation["error_kind"],
                        error="; ".join(failed_validation["errors"])[:500],
                    )
                    failures[stock_code] = _failure(
                        stock_code, "validation",
                        failed_validation["error_kind"] or "invalid_response",
                        "; ".join(failed_validation["errors"])[:500] or "响应不完整",
                        resumable=False, next_action="新建运行重抓该票",
                    )
                    continue
                staged_payload = validation
                if qfq_validation is not None:
                    staged_payload = {
                        **validation,
                        "minute60_qfq": _minute60_qfq_summary(qfq_validation),
                    }
                _write_state(
                    report, stock_code, state="fetched_valid",
                    run_id=manifest["run_id"], target_hash=validation["target_hash"],
                    anchor=validation["anchor"], rows=validation["count"],
                    first_date=validation["first_date"],
                    last_date=validation["last_date"],
                    **(
                        {"qfq_target_hash": qfq_validation["target_hash"]}
                        if qfq_validation is not None else {}
                    ),
                )
                stage = "committing"
                result = _commit_stock(
                    conn, report=report, manifest=manifest,
                    stock_code=stock_code, start=start_d, end=end_d,
                    staged=staged_payload, source=source,
                )
                committed += 1
                if result.get("minute60_qfq") is not None:
                    minute60_results.append({
                        "stock_code": stock_code,
                        "result": result["minute60_qfq"],
                    })
                committed_hashes.append({
                    "stock_code": stock_code,
                    "rows": result["rows"],
                    "first_date": result["first_date"],
                    "last_date": result["last_date"],
                    "hash": result["target_hash"],
                })
            except (QfqWindowBehindData, QfqCommitConflict) as exc:
                _write_state(
                    report, stock_code, state="conflict",
                    run_id=manifest["run_id"], error_kind=exc.kind,
                    error=str(exc)[:500],
                )
                failures[stock_code] = _failure(
                    stock_code, "committing", exc.kind, str(exc),
                    resumable=False, next_action="人工核对后新建运行",
                )
            except Exception as exc:  # noqa: BLE001 - 单票失败隔离
                failures[stock_code] = _failure(
                    stock_code, stage, "unexpected", str(exc),
                    resumable=True, next_action="resume 或人工核对",
                )
            finally:
                record = {
                    "index": index,
                    "total": total,
                    "remaining": max(0, total - index),
                    "stock_code": stock_code,
                    "state": (_read_state(report, stock_code) or {}).get("state"),
                    "committed": stock_code not in failures,
                    "error_kind": (failures.get(stock_code) or {}).get("error_kind"),
                    "pages": pages_total,
                    "protocol_actions": actions_total,
                    "connection_failures": connection_failures,
                    "stopped": stopped,
                    "budget_total": _budget_total(budget_provider),
                    "next_checkpoint": codes_all[index] if index < total else None,
                }
                _append_jsonl(report / "progress.jsonl", record)
                if progress is not None:
                    progress(record)
                _progress_log(
                    started, index, total, stock_code, committed,
                    len(failures), requests,
                )

        # 未跑到/被停止的股票标记为剩余
        processed = {item["stock_code"] for item in committed_hashes} | set(failures)
        remaining = [code for code in codes_all if code not in processed]
        for code in remaining:
            failures[code] = _failure(
                code, "pending", "not_processed",
                "本轮未处理" if stopped else "未处理",
                resumable=True, next_action="resume",
            )
        failed_rows = [
            {
                **item,
                "connection_failures": connection_failures,
                "stopped": stopped,
            }
            for item in failures.values()
        ]
        _write_csv(
            report / "failures.csv",
            (
                "stock_code", "stage", "error_kind", "error", "resumable",
                "committed", "next_action", "connection_failures", "stopped",
            ),
            failed_rows,
        )
        _write_csv(
            report / "stock_hashes.csv",
            ("stock_code", "rows", "first_date", "last_date", "hash"),
            committed_hashes,
        )
        budget_after = _budget_total(budget_provider)
        elapsed = time.monotonic() - started
        if stopped == "upstream_unreachable":
            status = "partial_error"
            stage = "partial"
        elif (
            committed == total
            and not failed_rows
            and not stopped
            and not manifest.get("limited")
        ):
            status = "ok"
            stage = "restored" if refresh else "ingested"
        elif committed == 0 and failed_rows:
            status = "error"
            stage = "failed"
        else:
            status = "partial_error"
            stage = "limited" if manifest.get("limited") else "partial"
        minute60_summary = None
        if frequency == "60":
            qfq_results = [item["result"] for item in minute60_results]
            minute60_summary = {
                "status": "ok",
                "codes": len(qfq_results),
                "rows": sum(int(item.get("rows") or 0) for item in qfq_results),
                "value_origin": "upstream_qfq",
                "reanchor_pending": [],
                "events_applied": 0,
                "reanchored_rows": 0,
            }
        summary = {
            "status": status,
            "stage": stage,
            "run_id": manifest["run_id"],
            "report_dir": str(report),
            "universe_count": manifest["universe_count"],
            "selected_count": total,
            "excluded_count": len(manifest.get("excluded") or []),
            "limited": bool(manifest.get("limited")),
            "fetched": committed + sum(
                1 for item in failures.values()
                if item["error_kind"] not in ("not_processed",)
            ),
            "committed": committed,
            "skipped_committed": skipped,
            "failed": len(failed_rows),
            "remaining": len(remaining),
            "requests": requests,
            "this_run_requests": requests - previous_requests,
            "pages": pages_total,
            "protocol_actions": actions_total,
            "budget_before": budget_before,
            "budget_after": budget_after,
            "elapsed_s": round(elapsed, 1),
            "total_elapsed_s": round(previous_elapsed + elapsed, 1),
            "resumed": bool(resume),
            "pending_cleared": (
                sum(
                    int((_read_state(report, code) or {}).get("pending_cleared") or 0)
                    for code in codes_all
                    if (_read_state(report, code) or {}).get("state") == "committed"
                ) if refresh else 0
            ),
            "stopped": stopped,
            "connection_failures": connection_failures,
            "throttle_policy": (
                policy.to_dict() if (policy := _manifest_throttle_policy(manifest))
                else None
            ),
            "throttle_history": manifest.get("throttle_history") or [],
            **({"reason": manifest.get("reason")} if refresh else {}),
            **({"minute60_qfq": minute60_summary}
               if minute60_summary is not None else {}),
            "excluded": list(manifest.get("excluded") or []),
            **(
                {"production_authorization": authorization}
                if authorization is not None else {}
            ),
        }
        _write_json(report / "summary.json", summary)
        result = {
            "status": status,
            "stage": stage,
            "job": operation,
            "run_id": manifest["run_id"],
            "report_dir": str(report),
            "summary": summary,
            "params": params,
            **(
                {"production_authorization": authorization}
                if authorization is not None else {}
            ),
        }
        if status != "ok":
            result["error"] = (
                f"{len(failed_rows)} 只未完成；见 {report / 'failures.csv'}"
            )
            result["error_kind"] = "partial_error" if status == "partial_error" else "failed"
        return result
    finally:
        try:
            unlock_qfq_run(conn)
        except Exception:  # noqa: BLE001 - 会话关闭也会释放锁
            pass
        conn.close()


def run_qfq_backfill(
    *,
    all_market: bool = False,
    codes: str | Sequence[str] | None = None,
    start: str | None = None,
    end: str | None = None,
    report_dir: str | None = None,
    throttle: float | None = None,
    max_runtime_seconds: int | None = None,
    limit: int | None = None,
    resume: bool = False,
    backup_dir: str | None = None,
    adapters: Sequence[QfqDailyAdapter] | None = None,
    now: datetime | None = None,
    budget_provider: Callable[[], dict | None] | None = None,
    progress: Callable[[dict], None] | None = None,
    migrate_throttle: bool = False,
    frequency: str | None = None,
) -> dict:
    return _run_qfq_operation(
        all_market=all_market, codes=codes, start=start, end=end,
        report_dir=report_dir, throttle=throttle,
        max_runtime_seconds=max_runtime_seconds, limit=limit, resume=resume,
        backup_dir=backup_dir, adapters=adapters, now=now,
        budget_provider=budget_provider, progress=progress,
        migrate_throttle=migrate_throttle, frequency=frequency,
    )


def finalize_qfq_backfill_cleanup(
    result: dict, *, budget_after: int | None
) -> None:
    summary = result.get("summary")
    report_dir = result.get("report_dir")
    if not isinstance(summary, dict) or not report_dir or budget_after is None:
        return
    previous_after = summary.get("budget_after")
    if previous_after is not None:
        summary["protocol_actions"] = int(summary.get("protocol_actions") or 0) + max(
            0, budget_after - int(previous_after)
        )
    summary["budget_after"] = budget_after
    _write_json(Path(report_dir) / "summary.json", summary)


def _configure_baostock_throttle(manifest: dict, report: Path) -> None:
    from qstock_core.runtime.baostock_api import BaostockApi

    policy = _manifest_throttle_policy(manifest)
    if policy is None:
        return
    action_index = 0

    def observe(action: str, wait_s: float) -> None:
        nonlocal action_index
        action_index += 1
        payload = {
            "action_index": action_index,
            "action": action,
            "wait_s": round(wait_s, 6),
            "recorded_at": _utc_now(None).isoformat(timespec="seconds"),
        }
        with (report / "actions.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")

    BaostockApi.get(throttle_policy=policy, action_observer=observe)


def _default_adapter() -> QfqDailyAdapter:
    from .adapters import default_qfq_adapters

    return default_qfq_adapters()[0]
