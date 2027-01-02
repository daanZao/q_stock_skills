"""指数日线固定入口核心层（issue #117，spec #111）：抓取落库与覆盖核验。

fetch_index_backfill：逐指数经指数日线 fallback 链（腾讯 → baostock，
issue #117）抓取 [start, end] 并 upsert index_daily（业务键
(index_code, trade_date) 幂等），逐指数独立成败、逐指数落采集台账
（section=index_daily，detail 记区间）。CLI 专用路径：不经 fetch 工具的
历史日期防线（指数日线本就有历史语义），用于断档回填（如科创50 自
2026-10-13 起缺口）与收盘后当晚 T+0 当日行补采。盘中禁写（issue #78）：
交易时段内当日行不落库（deferred 计数进报告，未收盘数据非最终值）。

verify_index_coverage：覆盖核验（纯读不写）——逐指数读库内区间行数/
首末日期/来源分布，并对照 A 股交易日历（dates.is_trading_day）列示窗口内
缺失交易日，供复盘主要指数清单逐一对照。缺口定位即回填命令的 --start。

**fuyao 灾备显式开关（issue #314，ADR 0026 §5）**：`fallback="fuyao"` 时，
逐指数在主源链（腾讯 → baostock）**全败之后**才按显式降级取一次 fuyao 指数历史
（`qstock_cli.fuyao_fallback.degrade_index_daily`）；窗口判定（近 5 个自然年滚动
下界）在**发请求之前**本地做，越界不降级只报错；降级行写 `source='fuyao'`，
上游无源的 4 列（amplitude/change_percent/change_amount/turnover_rate）恒 NULL
并在响应与台账 detail 披露。**默认关闭**（`fallback=None`）时行为与现役完全一致，
fuyao 不进任何 `default_*` 自动链、也不参与 `_with_fallback` 的重试预算。
"""

import logging
from datetime import datetime, timezone
from typing import Sequence

from .adapters import IndexDailyAdapter, default_index_daily_adapters
from qstock_core.runtime.baostock_errors import BaostockError
from qstock_core.utils.dates import add_days, is_trading_time, normalize_date, today_str, trading_days_between
from qstock_core.runtime.db import connect
from qstock_core.runtime.fallback import (
    AllSourcesFailed,
    aggregate_error_kind,
)
from .fetch_chain import fetch_index_daily_with_fallback
from .fuyao_fallback import (
    FuyaoDegradeError,
    degrade_index_daily,
    index_daily_degrade_detail,
    validate_fallback,
)
from .ledger import record_collection, summarize_attempted
from qstock_core.read_model.repository import select_index_daily
from qstock_cli.repository import upsert_index_daily, upsert_index_minute60
from qstock_core.runtime.baostock_lock import baostock_error
from qstock_core.domain.indices import MAJOR_INDICES
from qstock_core.domain.index_minute60 import validate_index_minute60_day

log = logging.getLogger(__name__)

# 覆盖核验缺省窗口：近 31 自然日（约 20 个交易日），足够发现复盘级断档
VERIFY_WINDOW_DAYS = 31


def _codes_or_default(codes: Sequence[str] | str | None) -> list[str]:
    """None → MAJOR_INDICES 7 代码（单一事实来源）；CSV 字符串/列表 → 去空去重。"""
    if codes is None:
        return [c for c, _ in MAJOR_INDICES]
    if isinstance(codes, str):
        raw = codes.split(",")
    else:
        raw = list(codes)
    seen: set[str] = set()
    out: list[str] = []
    for c in raw:
        c = str(c).strip()
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def fetch_index_backfill(
    codes: Sequence[str] | str | None = None,
    start: str | None = None,
    end: str | None = None,
    adapters: Sequence[IndexDailyAdapter] | None = None,
    now=None,
    fallback: str | None = None,
) -> dict:
    """指数日线区间抓取落库（固定入口核心）：断档回填与 T+0 当日行补采。

    start/end 缺省均为当日；逐指数独立成败（单指数失败不拖垮其他），
    结果带逐指数 source/rows/deferred；盘中（now 注入时钟，issue #78）
    当日行剔除并计 deferred。返回结构与退出码约定见 scheduler index。

    `fallback="fuyao"`＝显式灾备开关（ADR 0026 §5，issue #314）：只在主源链全败
    后生效，且目标区间须在近 5 个自然年滚动窗口内；默认 `None`＝关闭、零漂移。
    """
    tool = "fetch_index_backfill"
    params = {"codes": codes, "start": start, "end": end}
    try:
        fallback = validate_fallback(fallback)
    except ValueError as e:
        return {"status": "error", "tool": tool, "params": params, "error": str(e)}
    if fallback:
        params["fallback"] = fallback
    today = today_str(now)
    try:
        start_n = normalize_date(start) if start else today
        end_n = normalize_date(end) if end else today
    except ValueError as e:
        return {"status": "error", "tool": tool, "params": params, "error": str(e)}
    if start_n > end_n:
        return {
            "status": "error",
            "tool": tool,
            "params": params,
            "error": f"start({start_n}) 晚于 end({end_n})",
        }
    selected = _codes_or_default(codes)
    if not selected:
        return {"status": "error", "tool": tool, "params": params, "error": "无指数代码"}
    if adapters is None:
        adapters = default_index_daily_adapters()
    defer_today = today if is_trading_time(now) and start_n <= today <= end_n else None
    conn, err = connect()
    if err:
        return {"status": "error", "tool": tool, "params": params, "error": err}
    indices: list[dict] = []
    try:
        for code in selected:
            started = datetime.now(timezone.utc)
            degrade = None
            try:
                r = fetch_index_daily_with_fallback(adapters, code, start_n, end_n)
            except AllSourcesFailed as e:
                if fallback is None:
                    record_collection(
                        conn,
                        trade_date=end_n,
                        section="index_daily",
                        status="error",
                        error_kind=aggregate_error_kind(e.attempted),
                        detail=(
                            f"index_backfill {code} {start_n}~{end_n}: "
                            f"{summarize_attempted(e.attempted)}"
                        ),
                        started_at=started,
                    )
                    indices.append(
                        {
                            "index_code": code,
                            "status": "error",
                            "error": str(e),
                            "error_kind": aggregate_error_kind(e.attempted),
                            "attempted_sources": e.attempted,
                        }
                    )
                    continue
                # 显式降级（ADR 0026 §5.4）：主源链全败 → 窗口判定 → 单次 fuyao 请求
                try:
                    degrade = degrade_index_daily(
                        code, start_n, end_n, main_attempted=e.attempted, now=now
                    )
                except FuyaoDegradeError as fde:
                    entry = {
                        "index_code": code,
                        "status": "error",
                        "error": str(fde),
                        "error_kind": fde.error_kind,
                        "attempted_sources": e.attempted + fde.fuyao_attempted,
                    }
                    if fde.retry_advice:
                        entry["retry_advice"] = fde.retry_advice
                    record_collection(
                        conn,
                        trade_date=end_n,
                        section="index_daily",
                        status="error",
                        error_kind=fde.error_kind,
                        detail=(
                            f"index_backfill {code} {start_n}~{end_n}: "
                            f"{summarize_attempted(e.attempted)}; {fde.detail}"
                        ),
                        started_at=started,
                    )
                    indices.append(entry)
                    continue
                r = {
                    "rows": degrade["rows"],
                    "source": degrade["source"],
                    "attempted_sources": e.attempted,
                }
            rows = r["rows"]
            deferred = 0
            if defer_today is not None:
                keep = [row for row in rows if row["trade_date"] != defer_today]
                deferred = len(rows) - len(keep)
                rows = keep
            n = upsert_index_daily(conn, code, rows, r["source"])
            degrade_detail = (
                f"; {index_daily_degrade_detail(degrade['window'])}"
                if degrade is not None
                else ""
            )
            record_collection(
                conn,
                trade_date=end_n,
                section="index_daily",
                status="ok" if n > 0 else "empty",
                source=r["source"],
                rows=n,
                error_kind=None if n > 0 else "no_data_for_date",
                detail=f"index_backfill {code} {start_n}~{end_n}"
                + (f" deferred={deferred}" if deferred else "")
                + degrade_detail,
                started_at=started,
            )
            ok_entry: dict = {
                "index_code": code,
                "status": "ok" if n > 0 else "empty",
                "rows": n,
                "source": r["source"],
            }
            if degrade is not None:
                # 降级披露（ADR 0026 §5.4/§5.6）：降级面、窗口判定结果、缺失字段
                ok_entry["fallback"] = degrade["source"]
                ok_entry["degraded"] = True
                ok_entry["disclosure"] = degrade["disclosure"]
                ok_entry["missing_fields"] = degrade["missing_fields"]
                ok_entry["attempted_sources"] = r["attempted_sources"]
            if deferred:
                ok_entry["deferred"] = deferred
            if n == 0:
                ok_entry["empty_kind"] = "no_data_for_date"
            indices.append(ok_entry)
    except BaostockError as exc:
        return baostock_error(tool, params, exc)
    finally:
        conn.close()
    failed = [i for i in indices if i["status"] == "error"]
    if not failed:
        status = "ok"
    elif len(failed) == len(indices):
        status = "error"
    else:
        status = "partial_error"
    return {
        "status": status,
        "tool": tool,
        "params": params,
        "range": {"start": start_n, "end": end_n},
        "indices": indices,
    }


def verify_index_coverage(
    codes: Sequence[str] | str | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict:
    """主要指数覆盖核验（纯读）：区间行数/首末日期/来源/交易日历缺口。

    窗口缺省 = 近 VERIFY_WINDOW_DAYS 自然日；missing_days 对照
    dates.is_trading_day 日历列示窗口内库内缺席的交易日（空表全窗口缺）。
    """
    tool = "verify_index_coverage"
    params = {"codes": codes, "start": start, "end": end}
    today = today_str()
    try:
        start_n = normalize_date(start) if start else add_days(today, -VERIFY_WINDOW_DAYS)
        end_n = normalize_date(end) if end else today
    except ValueError as e:
        return {"status": "error", "tool": tool, "params": params, "error": str(e)}
    if start_n > end_n:
        return {
            "status": "error",
            "tool": tool,
            "params": params,
            "error": f"start({start_n}) 晚于 end({end_n})",
        }
    selected = _codes_or_default(codes)
    names = dict(MAJOR_INDICES)
    # 交易日历窗口（含端点），上限防御：窗口超过 366 自然日按 error 拒
    if (int(end_n) - int(start_n)) > 10000:
        return {
            "status": "error",
            "tool": tool,
            "params": params,
            "error": "核验窗口过大（>10000 日），请缩小范围",
        }
    calendar = trading_days_between(start_n, end_n)
    conn, err = connect()
    if err:
        return {"status": "error", "tool": tool, "params": params, "error": err}
    indices: list[dict] = []
    try:
        for code in selected:
            rows = select_index_daily(conn, code, start_n, end_n)
            present = {r["trade_date"] for r in rows}
            missing = [d for d in calendar if d not in present]
            indices.append(
                {
                    "index_code": code,
                    "index_name": names.get(code),
                    "rows": len(rows),
                    "first_date": rows[0]["trade_date"] if rows else None,
                    "last_date": rows[-1]["trade_date"] if rows else None,
                    "sources": sorted({r["source"] for r in rows if r.get("source")}),
                    "missing_days": missing,
                    "status": "ok" if not missing else "gap",
                }
            )
    finally:
        conn.close()
    gapped = [i for i in indices if i["status"] == "gap"]
    if not gapped:
        status = "ok"
    elif len(gapped) == len(indices):
        status = "error"
    else:
        status = "partial_error"
    return {
        "status": status,
        "tool": tool,
        "params": params,
        "range": {"start": start_n, "end": end_n},
        "calendar_days": len(calendar),
        "indices": indices,
    }


# ---------------------------------------------------------------- 指数 60 分钟线（Spec #431 T11，ADR 0039）

INDEX_MINUTE60_SOURCE_PRIORITY = ("sina", "tencent")
INDEX_MINUTE60_CIRCUIT_BREAKER_FAILURES = 3


def _minute60_reference_map(
    conn, index_code: str, start: str, end: str
) -> dict[str, dict]:
    """读取 index_daily 作为写前对拍参考（只读；缺参考的日期不落行）。"""
    return {
        row["trade_date"]: row
        for row in select_index_daily(conn, index_code, start, end)
    }


def _validate_minute60_candidate(
    rows: list[dict],
    daily_by_date: dict[str, dict],
    source: str,
) -> tuple[list[dict], dict[str, dict], list[str], list[str]]:
    """按交易日分组校验候选源：逐日判定，合规日入候选、超差日跳过披露。

    不再任一日超差就整源拒收（#479/ADR 0039）；整源无任何合规日时才交由
    调用方继续回退下一源。不跨源拼接同一指数同一窗口（回退按整指数选择）。
    """
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(str(row["trade_date"]), []).append(row)
    reports: dict[str, dict] = {}
    issues: list[str] = []
    valid_rows: list[dict] = []
    skipped_days: list[str] = []
    for day in sorted(grouped):
        report = validate_index_minute60_day(
            day, grouped[day], daily_by_date.get(day), source=source
        )
        reports[day] = report
        if report["ok"]:
            valid_rows.extend(grouped[day])
        else:
            skipped_days.append(day)
            issues.append(f"{day}:{'+'.join(report['issues']) or 'invalid'}")
    valid_rows.sort(
        key=lambda row: (str(row.get("trade_date") or ""), str(row.get("bar_time") or ""))
    )
    return valid_rows, reports, issues, skipped_days


def fetch_index_minute60(
    codes: Sequence[str] | str | None = None,
    start: str | None = None,
    end: str | None = None,
    adapters: Sequence | None = None,
    now=None,
) -> dict:
    """指数 60 分钟线区间抓取落库（Spec #431 T11，ADR 0039）。

    源优先级 Sina → Tencent（Eastmoney 末选待验证未启用）；逐指数按链尝试，
    Sina 失败/空/校验不通过时显式回退 Tencent 并把实际 source 写入响应、
    台账与行；Tencent 无 amount 时允许 NULL 并披露。写前校验以
    `index_minute60` 与 `index_daily` 对拍；缺日线参考的日期不落行。
    串行；连续 3 个连接级失败熔断停轮；不重试、不并发、不占 baostock 租约。
    """
    tool = "fetch_index_minute60"
    params = {"codes": codes, "start": start, "end": end}
    today = today_str(now)
    try:
        start_n = normalize_date(start) if start else today
        end_n = normalize_date(end) if end else today
    except ValueError as exc:
        return {"status": "error", "tool": tool, "params": params, "error": str(exc)}
    if start_n > end_n:
        return {
            "status": "error",
            "tool": tool,
            "params": params,
            "error": f"start({start_n}) 晚于 end({end_n})",
        }
    window_start = "20260101"
    if end_n < window_start:
        return {
            "status": "error",
            "tool": tool,
            "params": params,
            "error": f"index_minute60 窗口下界为 {window_start}，end({end_n}) 早于窗口",
        }
    if start_n < window_start:
        start_n = window_start
    selected = _codes_or_default(codes)
    if not selected:
        return {"status": "error", "tool": tool, "params": params, "error": "无指数代码"}
    if adapters is None:
        from .adapters import default_index_minute60_adapters

        adapters = default_index_minute60_adapters()
    conn, err = connect()
    if err:
        return {"status": "error", "tool": tool, "params": params, "error": err}
    indices: list[dict] = []
    requests = 0
    consecutive_connection_failures = 0
    aborted = False
    abort_reason: str | None = None
    try:
        for code in selected:
            if aborted:
                indices.append(
                    {
                        "index_code": code,
                        "status": "error",
                        "error": "round_aborted",
                        "error_kind": "upstream_unreachable",
                        "attempted_sources": [],
                    }
                )
                continue
            started = datetime.now(timezone.utc)
            daily_by_date = _minute60_reference_map(conn, code, start_n, end_n)
            attempted: list[dict] = []
            accepted_rows: list[dict] = []
            accepted_source: str | None = None
            day_reports: dict[str, dict] = {}
            accepted_skipped_days: list[str] = []
            accepted_skipped_issues: list[str] = []
            only_empty = True
            for idx, adapter in enumerate(adapters):
                source_name = str(getattr(adapter, "name", "unknown"))
                requests += 1
                try:
                    raw_rows = adapter.fetch_index_minute60(code, start_n, end_n)
                except Exception as exc:  # noqa: BLE001 - 逐源失败结构化，不静默
                    from qstock_core.domain.errors import fetch_failure_kind

                    kind = fetch_failure_kind(exc)
                    attempted.append(
                        {
                            "source": source_name,
                            "status": "error",
                            "error": str(exc),
                            "failure_kind": kind,
                        }
                    )
                    only_empty = False
                    if kind == "connection":
                        consecutive_connection_failures += 1
                        if (
                            consecutive_connection_failures
                            >= INDEX_MINUTE60_CIRCUIT_BREAKER_FAILURES
                        ):
                            aborted = True
                            abort_reason = "consecutive_connection_failures"
                            break
                    else:
                        # 已收到响应/配置或校验错误不计入连接级连续失败
                        consecutive_connection_failures = 0
                    continue
                # 收到响应即重置连接连续失败计数
                consecutive_connection_failures = 0
                rows = [
                    row
                    for row in (raw_rows or [])
                    if start_n <= str(row.get("trade_date")) <= end_n
                ]
                if not rows:
                    attempted.append(
                        {"source": source_name, "status": "empty", "rows": 0}
                    )
                    continue
                only_empty = False
                valid_rows, reports, issues, skipped_days = _validate_minute60_candidate(
                    rows, daily_by_date, source_name
                )
                if not valid_rows:
                    attempted.append(
                        {
                            "source": source_name,
                            "status": "rejected",
                            "rows": len(rows),
                            "issues": issues[:20],
                            "failure_kind": "validation",
                        }
                    )
                    continue
                valid_reports = {
                    day: report for day, report in reports.items() if report["ok"]
                }
                attempt_entry: dict = {
                    "source": source_name,
                    "status": "ok",
                    "rows": len(valid_rows),
                    "days": len(valid_reports),
                }
                if skipped_days:
                    attempt_entry["skipped_days"] = len(skipped_days)
                    attempt_entry["issues"] = issues[:20]
                attempted.append(attempt_entry)
                accepted_rows = valid_rows
                accepted_source = source_name
                day_reports = valid_reports
                accepted_skipped_days = skipped_days
                accepted_skipped_issues = issues
                break
            if accepted_rows and accepted_source:
                n = upsert_index_minute60(conn, code, accepted_rows, accepted_source)
                amount_missing = any(
                    report.get("amount_missing") for report in day_reports.values()
                )
                fallback = bool(attempted) and accepted_source != attempted[0]["source"]
                detail = f"index_minute60 {code} {start_n}~{end_n} source={accepted_source}"
                if fallback:
                    detail += f" fallback_from={attempted[0]['source']} attempted={attempted}"
                if amount_missing:
                    detail += " amount_missing=true"
                if accepted_skipped_days:
                    detail += (
                        f" skipped_days={len(accepted_skipped_days)}"
                        f" skipped={accepted_skipped_issues[:20]}"
                    )
                record_collection(
                    conn,
                    trade_date=end_n,
                    section="index_minute60",
                    status="ok",
                    source=accepted_source,
                    rows=n,
                    detail=detail,
                    started_at=started,
                )
                entry: dict = {
                    "index_code": code,
                    "status": "ok",
                    "rows": n,
                    "source": accepted_source,
                    "attempted_sources": attempted,
                    "days": len(day_reports),
                }
                if fallback:
                    entry["fallback"] = True
                    entry["fallback_from"] = attempted[0]["source"]
                if amount_missing:
                    entry["amount_missing"] = True
                if accepted_skipped_days:
                    entry["skipped_days"] = accepted_skipped_days
                    entry["skipped_day_issues"] = accepted_skipped_issues[:20]
                indices.append(entry)
                continue
            # 未接受任何源：全部为空且无错误 → empty；否则 error
            failure_kinds = [
                item.get("failure_kind")
                for item in attempted
                if item.get("status") in ("error", "rejected")
            ]
            is_error = bool(failure_kinds) or not only_empty
            error_kind = None
            if is_error:
                error_kind = (
                    "upstream_unreachable"
                    if "connection" in failure_kinds
                    else "fetch_failed"
                )
            status = "error" if is_error else "empty"
            detail = (
                f"index_minute60 {code} {start_n}~{end_n} "
                f"attempted={attempted}"
            )
            record_collection(
                conn,
                trade_date=end_n,
                section="index_minute60",
                status=status,
                source=None,
                rows=0,
                error_kind=error_kind if is_error else "no_data_for_date",
                detail=detail,
                started_at=started,
            )
            entry = {
                "index_code": code,
                "status": status,
                "rows": 0,
                "source": None,
                "attempted_sources": attempted,
            }
            if is_error:
                entry["error_kind"] = error_kind
                entry["error"] = "指数 60m 全部源失败/未通过校验"
            else:
                entry["empty_kind"] = "no_data_for_date"
            indices.append(entry)
    finally:
        conn.close()
    failed = [item for item in indices if item["status"] == "error"]
    if not failed:
        status = "ok"
    elif len(failed) == len(indices):
        status = "error"
    else:
        status = "partial_error"
    payload: dict = {
        "status": status,
        "tool": tool,
        "params": params,
        "range": {"start": start_n, "end": end_n},
        "indices": indices,
        "requests": requests,
        "source_priority": list(INDEX_MINUTE60_SOURCE_PRIORITY),
    }
    if aborted:
        payload["aborted"] = True
        payload["abort_reason"] = abort_reason
    return payload
