"""fetch 能力面核心：集合竞价个股机会落库 `auction_opportunity`（issue #341）。

来源唯一：同花顺官方 fuyao `GET /api/a-share/special-data/auction-stock-opportunities`
（见 `adapters/fuyao_opportunity_adapter.py` 的端点、单位与探针条件）。术语按上游叙述
**「集合竞价个股机会」**——与 `abnormal_monitor`（严重异动 / 重点监控，监管口径）是
两回事，**禁止互称**。

口径：上游归类 = **O3**（`warn_type` 枚举文档存在但不全、`warn_name` 是它的中文、
旁边有客观数值支撑）→ **逐字落库、不二次分类、不翻译标签**（改判见 ADR 0030）。
`trade_date` 取信封 `trade_date` 去连字符（缺失/非法 → 整批拒绝，不伪造）。

**采集成本（用户 2026-12-21 决策：接受约 42 请求/日）**：单日 840 条 ÷ `size` 上限
20 → 约 42 请求/轮，不做 `partial_run` 截断。该决策是在**日额度/秒限额未公布**
（ADR 0024 未验证缺省）的前提下作出的：实现保持**串行、单线程、相邻请求最短间隔
0.5 秒（内核）、网络/限流两份 `(1,2,4)` 重试预算、任一页失败停整轮（熔断）、遇
`daily_limited` 立即停轮不重试**，并**不得把「42 请求/日可行」写成已验证结论**；
台账 `detail` 与输出披露每轮真实请求数（`requests=N`，= 实际翻页数 / 端点请求数，
重试次数不计入页数、在内核预算内）。

**时点门（与集合竞价快照同族）**：非交易日 / 交易日 09:25 前 `date=今天` 的上游行为
**未验证** → 门槛沿用 `tools_auction._auction_gate` 思路，在发请求**之前**判：
非交易日或未到 09:25 定盘 → `planned_absent` 占位台账（零请求、零业务行、退出码 0）。

**不做历史回补**（一年 242 日 × 42 页 ≈ 1 万请求，不可行；另立票）。
"""

import logging
from datetime import datetime, timezone
from typing import Any

from qstock_core.domain.errors import fetch_failure_kind
from qstock_core.domain.output import error as _error
from qstock_core.runtime.db import connect
from qstock_core.runtime.fallback import aggregate_error_kind

from .ledger import record_collection, summarize_attempted
from .repository import upsert_auction_opportunity_rows

log = logging.getLogger(__name__)

SECTION = "auction_opportunity"

# 集合竞价个股机会重试建议（同 hot_pool / auction_snapshot 口径）
_AUCTION_OPPORTUNITY_RETRY_ADVICE = (
    "同花顺官方 fuyao REST：连接级失败可稍后人工重跑（按业务键 upsert 幂等）；"
    "限流（HTTP 429 + code=4001）rate_limited 需降频，daily_limited 为今日额度已上限、"
    "重试无用、等次日采集窗口；可用 qstock-scheduler limitpool --probe 探测接口与 Key 状态"
)

# 台账/输出披露：本表采集成本的未验证性质（不得写成已验证结论）
COST_DISCLOSURE = (
    "约 42 请求/轮（单日 840 条 ÷ size 上限 20）是用户 2026-12-21 接受的决策，"
    "日额度/秒限额未公布 → 不是已验证结论；本命令保持串行、最短间隔 0.5 秒、"
    "任一页失败即停整轮、daily_limited 立即停轮"
)


def fetch_auction_opportunity(*, adapter: Any = None, now: datetime | None = None) -> dict:
    """采当日集合竞价个股机会并落 `auction_opportunity`（语义见模块头注）。

    `adapter` 是测试接缝（缺省 `FuyaoOpportunityAdapter()`，只需实现
    `fetch_auction_opportunities(trade_date)` → `{"rows", "pages", "total", "mode",
    "trade_date"}`）；`now` 是时点门接缝（缺省本地此刻）。无日期参数（不做历史
    回补）。返回结构化 dict，不向调用方抛异常。写路径的 `ensure_schema` 由调用方
    （CLI 入口 / `close` 段）显式执行。
    """
    from .adapters._num import _int
    from .adapters.fuyao_opportunity_adapter import FuyaoOpportunityAdapter
    from .tools_auction import _auction_gate

    tool = "fetch_auction_opportunity"
    params: dict[str, Any] = {"date": None}
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    if adapter is None:
        adapter = FuyaoOpportunityAdapter()
    source = getattr(adapter, "name", "fuyao")
    try:
        started = datetime.now(timezone.utc)
        trade_date, absent_reason = _auction_gate(now)
        params["date"] = trade_date
        if absent_reason is not None:
            record_collection(
                conn,
                trade_date=trade_date,
                section=SECTION,
                status="planned_absent",
                source=source,
                rows=0,
                detail=f"planned_absent: {absent_reason}",
                started_at=started,
            )
            return {
                "status": "planned_absent",
                "tool": tool,
                "params": params,
                "trade_date": trade_date,
                "source": source,
                "rows": 0,
                "planned_absent_reason": absent_reason,
                "note": "计划缺席（无竞价时点）：不发请求、不落行，仅落占位台账",
            }
        attempted: list[dict] = []
        try:
            result = adapter.fetch_auction_opportunities(trade_date)
        except Exception as e:  # noqa: BLE001 - 与同族同口径：收敛为结构化错误
            kind = fetch_failure_kind(e)
            attempted.append({
                "source": source,
                "attempts": 1,
                "error": str(e),
                "failure_kind": kind,
            })
            aggregate = aggregate_error_kind(attempted)
            record_collection(
                conn,
                trade_date=trade_date,
                section=SECTION,
                status="error",
                source=source,
                error_kind=aggregate,
                detail=summarize_attempted(attempted),
                started_at=started,
            )
            entry: dict[str, Any] = {
                "status": "error",
                "tool": tool,
                "params": params,
                "trade_date": trade_date,
                "source": source,
                "rows": 0,
                "error": str(e),
                "error_kind": aggregate,
                "attempted_sources": attempted,
            }
            if aggregate == "upstream_unreachable":
                entry["retry_advice"] = _AUCTION_OPPORTUNITY_RETRY_ADVICE
            return entry
        rows = result.get("rows") or []
        pages = result.get("pages")
        total = _int(result.get("total"))
        mode = result.get("mode")
        try:
            written, duplicates = upsert_auction_opportunity_rows(conn, rows)
        except ValueError as exc:
            # 业务键缺/非法：整批拒绝（零落知、不伪造键）
            record_collection(
                conn,
                trade_date=trade_date,
                section=SECTION,
                status="error",
                source=source,
                error_kind="fetch_failed",
                detail=f"batch_reject: {exc}",
                started_at=started,
            )
            return {
                "status": "error",
                "tool": tool,
                "params": params,
                "trade_date": trade_date,
                "source": source,
                "rows": 0,
                "error": str(exc),
                "error_kind": "fetch_failed",
            }
        detail = (
            f"date={trade_date} mode={mode or 'unknown'} requests={pages} "
            f"rows_fetched={len(rows)} written={written} "
            f"upstream_total={'null' if total is None else total}"
        )
        if duplicates:
            detail = f"{detail} duplicates={duplicates}"
        empty = written == 0
        record_collection(
            conn,
            trade_date=trade_date,
            section=SECTION,
            status="empty" if empty else "ok",
            source=source,
            rows=written,
            error_kind="no_data_for_date" if empty else None,
            detail=detail,
            started_at=started,
        )
        out: dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "params": params,
            "trade_date": trade_date,
            "source": source,
            "mode": mode,
            "requests": pages,
            "rows": written,
            "rows_fetched": len(rows),
            "duplicates": duplicates,
            "upstream_total": total,
            "disclosure": COST_DISCLOSURE,
        }
        if empty:
            out["empty_kind"] = "no_data_for_date"
        return out
    finally:
        conn.close()
