"""zt_pool 三池区间历史回补固定入口（issue #290 票 A）。

`qstock-scheduler limitpool --start D1 --end D2` 的实现层：**逐交易日串行**抓三池
（zt 涨停 / dt 跌停 / zb 炸板）→ 落 `zt_pool`，逐日写采集台账（由
`tools_board._zt_pool_section` 内联落账）。本模块只负责「按交易日窗口循环 +
熔断 + 逐日报告」，抓取、守卫、写入、台账全部复用 `fetch_board_snapshot` 的
`zt_pool` 段（生产路径 = 同花顺官方 fuyao REST，ADR 0024），不新建抓取路径、
不改写入口径。

只补缺的（issue #290 方案 2）：逐日逐池的「已有行即跳过、缺失池才抓」由
`_zt_pool_section` 的行级守卫判断（判据 = 当日该池在 `zt_pool` 是否有行），
本层不重复实现；因此**断点续跑无需额外状态**——重跑同一条命令即从缺口继续，
已有行的日/池一个上游请求都不会发。

限流 / 重试 / 熔断（issue #290 方案 3）：

- 串行：一个交易日完全处理完才进下一个，全程无并发；相邻上游请求的最短间隔
  沿用适配器现值（`fuyao_adapter.MIN_INTERVAL_S = 0.5`，未验证缺省，待验证）。
- 重试：网络错误与 5xxx 走适配器内的有界退避（1/2/4 秒 × 3 次），限流 4001
  走另一份独立预算；本层不叠加同源重试。
- 熔断：**连续 3 个交易日**都因连接级失败（`error_kind=upstream_unreachable`，
  即请求未获得任何 HTTP 响应）→ 停止本轮，不再打余下交易日；收到响应（成功、
  部分成功或非连接级失败）即重置计数；整日跳过（当日三池均已有行、未发请求）
  既不计入也不重置。熔断后重跑同一条命令即从缺口继续。
- 失败日写原因台账（`collection_log` error 行 + 逐日结果的 error/error_kind），
  不静默丢日。

本入口只写 `zt_pool`（不写 `strong_stocks` 自算段，那是每日 `limitpool --date`
的事；历史强势股重放走 `derived-replay` 固定入口）。窗口外（超官方「今日 −1
年」滚动窗口，ADR 0024）无源可补，本入口不额外设窗口护栏——由上游响应决定，
失败照实记台账。
"""

import logging

from qstock_core.utils.dates import normalize_date, trading_days_between
from .tools_board import fetch_board_snapshot

log = logging.getLogger(__name__)

# 连续 N 个交易日连接级失败即熔断停轮（issue #290 方案 3，未验证缺省：沿用
# baostock 侧既有「连续 3 个逻辑查询连接失败即停止本轮，收到响应重置」口径）。
CONSECUTIVE_CONNECTION_FAILURE_LIMIT = 3

# 本入口只跑 zt_pool 段（三池）；strong_stocks 自算不在回补范围
_BACKFILL_SECTIONS = ("zt_pool",)

# 逐日结果中透传展示的 section 字段（有值才带，保持输出紧凑）
_ENTRY_PASSTHROUGH_KEYS = ("error", "error_kind", "partial_error", "note",
                           "empty_kind")


def _day_entry(trade_date: str, section: dict) -> dict:
    """单日 section 结果 → 逐日报告行（status 区分 skipped：未发任何上游请求）。"""
    requested = list(section.get("requested_pools") or [])
    status = section.get("status")
    entry: dict = {
        "trade_date": trade_date,
        # 整日跳过（当日三池均已有行、零上游请求）单列一态，与「本次抓过」可区分
        "status": "skipped" if status == "ok" and not requested else status,
        "rows": section.get("rows", 0),
        "written_rows": section.get("written_rows", 0),
        "requested_pools": requested,
        "fetched_pools": list(section.get("fetched_pools") or []),
        "skipped_pools": list(section.get("skipped_pools") or []),
    }
    for key in _ENTRY_PASSTHROUGH_KEYS:
        if section.get(key):
            entry[key] = section[key]
    return entry


def backfill_zt_pool(
    start: str,
    end: str,
    *,
    consecutive_failure_limit: int = CONSECUTIVE_CONNECTION_FAILURE_LIMIT,
) -> dict:
    """闭区间 `start`~`end` 内逐交易日回补三池（只补缺的，串行，连续失败熔断）。

    返回结构：
    `{status, mode, start, end, trading_days, visited_days, attempted_days,
    skipped_days, failed_days, rows_written, consecutive_failure_limit, days,
    [aborted]}`；`status="error"` 当且仅当有失败日或被熔断中止。逐日结果在
    `days`（每项 `trade_date` / `status` ok|skipped|error / `rows`（当日三池
    总行数）/ `written_rows` / `requested_pools` / `fetched_pools` /
    `skipped_pools` + 失败原因）。
    """
    tool = "limitpool"
    base: dict = {"mode": "backfill", "start": start, "end": end}
    try:
        start_d, end_d = normalize_date(start), normalize_date(end)
    except (ValueError, AttributeError) as exc:
        return {"status": "error", "error": f"交易日非法：{exc}", **base}
    if start_d > end_d:
        return {
            "status": "error",
            "error": f"start({start_d}) 晚于 end({end_d})",
            **base,
        }
    if consecutive_failure_limit < 1:
        return {
            "status": "error",
            "error": f"连续失败熔断阈值必须 ≥1（收到 {consecutive_failure_limit}）",
            **base,
        }
    days = trading_days_between(start_d, end_d)
    if not days:
        return {
            "status": "error",
            "error": f"区间 {start_d}~{end_d} 内无交易日（未发任何上游请求）",
            **base,
        }
    entries: list[dict] = []
    consecutive_failures = 0
    aborted: dict | None = None
    for day in days:
        log.info("%s 回补 zt_pool %s（剩 %d 交易日）",
                 tool, day, len(days) - len(entries) - 1)
        snapshot = fetch_board_snapshot(
            trade_date=day, sections=list(_BACKFILL_SECTIONS)
        )
        sections = snapshot.get("sections")
        if not isinstance(sections, dict):
            # 参数/DB 级错误（未进入逐段流程）：照实记一行并中止本轮，不静默跳过
            aborted = {
                "reason": "day_run_error",
                "trade_date": day,
                "error": snapshot.get("error", "未知错误"),
            }
            entries.append({
                "trade_date": day,
                "status": "error",
                "error": snapshot.get("error", "未知错误"),
                "requested_pools": [],
                "fetched_pools": [],
                "skipped_pools": [],
                "rows": 0,
                "written_rows": 0,
            })
            break
        section = sections.get("zt_pool") or {}
        entry = _day_entry(day, section)
        entries.append(entry)
        connection_failure = (
            entry["status"] == "error"
            and section.get("error_kind") == "upstream_unreachable"
        )
        if connection_failure:
            consecutive_failures += 1
        elif entry["requested_pools"]:
            # 收到了上游响应（成功/部分成功/非连接级失败）→ 重置连续失败计数
            consecutive_failures = 0
        # 整日跳过（未发请求）既不计入也不重置
        if consecutive_failures >= consecutive_failure_limit:
            aborted = {
                "reason": "consecutive_connection_failures",
                "consecutive_failures": consecutive_failures,
                "limit": consecutive_failure_limit,
                "last_trade_date": day,
                "remaining_days": len(days) - len(entries),
            }
            break
    attempted = [e for e in entries if e["requested_pools"]]
    skipped = [e for e in entries if e["status"] == "skipped"]
    failed = [e for e in entries if e["status"] == "error"]
    rows_written = sum(
        e.get("written_rows", 0) for e in entries if e["status"] == "ok"
    )
    out: dict = {
        "status": "ok" if not failed and aborted is None else "error",
        "mode": "backfill",
        "start": start_d,
        "end": end_d,
        "trading_days": len(days),
        "visited_days": len(entries),
        "attempted_days": len(attempted),
        "skipped_days": len(skipped),
        "failed_days": len(failed),
        "rows_written": rows_written,
        "consecutive_failure_limit": consecutive_failure_limit,
        "days": entries,
    }
    if aborted is not None:
        out["aborted"] = aborted
    return out
