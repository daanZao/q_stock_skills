"""fetch 能力面核心：A 股打新日历落库 `ipo_calendar`（issue #332，Spec #309 D7）。

`fetch_ipo_calendar` 由 CLI `qstock-scheduler ipo-calendar` 调用（**本轮只 CLI 可查**，
不加 MCP 工具：新增 MCP 工具要改 ADR 0022 的固定工具数，另立票）。数据源唯一为同花顺
官方 fuyao REST `GET /api/a-share/ipo/calendar-list`（`X-api-key:
HITHINK_FINANCE_API_KEY`），两个查询参数**都必填**：

- `market` ∈ `sh_sz`（沪深）/ `bj`（北交所）；
- `status` ∈ `upcoming`（即将申购）/ `subscribable`（可申购）/ `awaiting_listing`
  （待上市）。

每轮 = 2 market × 3 status = **6 请求**、**每日一次**、**串行**（同一适配器实例连发，
相邻请求最短间隔 0.5 秒，继承 ADR 0024 的未验证缺省，待验证）。响应无分页，单组单次
请求即全量。

深度声明：官方文档未写历史深度 → **按天采即积累；过去的新股日历不可回补**（本票不做
历史回补）。故本工具**没有日期/区间参数**，只采「此刻上游给出的日历」。

落库语义：

- 业务键 `(market, thscode, subscription_date)`；**同一只票会在 3 个阶段查询里重复
  返回** → 每组成功后即 `upsert_ipo_calendar`（`ON CONFLICT DO UPDATE`，幂等），
  重复跑一轮不产生重复行；`status` 只作列（记最近一次观测到的阶段），后采覆盖前采；
- 6 组**各自独立成败**：成功组照常落库、失败组入 `partial_error`；全败才 error
  （连接级故障聚合为 `upstream_unreachable` 并带 `retry_advice`）；
- 缺 Key / 上游 `2003`（`FuyaoConfigError`）与 `daily_limited`（`FuyaoDailyLimitError`）
  **立即停轮**：不再发后续组的请求（配置错误后续请求必然同样失败、额度上限官方明示
  停止自动重试、明日再试），未发请求的组标 `skipped`；配置错误不写任何行、不回退；
- 台账 section `ipo_calendar`（`collection_log.trade_date` 记执行时刻的上海自然日，
  非交易日也照常采）：三态同其余 section（`rows>0` 为 ok、全组空为 empty +
  `no_data_for_date`、全败为 error）。

字段口径：`issue_price` **单位是元**（发行价是价格不是金额，ADR 0006 的万元约定
不适用，不 ÷10000）；`listing_date` 上游 `null`（未确定）→ NULL 不补造；日期列落
`yyyymmdd`（上游 `yyyy-MM-dd` 规范化）；无源列一律 NULL 不伪造（中签率、上市涨幅等
不落库、不推算）。
"""

from datetime import datetime, timezone
from typing import Any

from qstock_core.domain.errors import fetch_failure_kind
from qstock_core.domain.output import error as _error
from qstock_core.runtime.db import connect
from qstock_core.runtime.fallback import aggregate_error_kind
from qstock_core.runtime.fuyao import FuyaoConfigError, FuyaoDailyLimitError
from qstock_core.utils.dates import today_str
from .ledger import record_collection, summarize_attempted
from .repository import upsert_ipo_calendar

# 打新日历重试建议（沿用 ADR 0024 的限流语义）：rate_limited 已由适配器按有界退避
# 处理完；daily_limited 为今日额度上限——再重试无用，故给人工建议。
_IPO_RETRY_ADVICE = (
    "同花顺官方 fuyao REST：连接级失败可稍后人工重跑；限流（HTTP 429 + code=4001）"
    "rate_limited 需降频，daily_limited 为今日额度已上限、重试无用、等次日采集窗口；"
    "可用 qstock-scheduler limitpool --probe 探测接口与 Key 状态"
)

# 触发「立即停轮」的两类致命错误（发后续组的请求必然同样失败）：
# - `FuyaoConfigError`：缺 HITHINK_FINANCE_API_KEY 或上游 2003 —— 内核明示「不发后续
#   请求、不回退旧源、不写任何行」；
# - `FuyaoDailyLimitError`：上游 4001 + daily_limited —— 官方明示「停止自动重试、
#   明日再试」。
_HALT_ERRORS = (FuyaoConfigError, FuyaoDailyLimitError)


def fetch_ipo_calendar(adapter: Any = None) -> dict:
    """采一轮 A 股打新日历（6 组）并幂等落 `ipo_calendar`（语义见模块头注）。

    固定 2 market × 3 status = 6 组、串行（相邻请求最短间隔由适配器 `_request` 守）。
    `adapter` 为测试接缝（缺省 `FuyaoAdapter()`）。返回结构化 dict，不向调用方抛异常。
    """
    from .adapters.fuyao_adapter import IPO_MARKETS, IPO_STATUSES, FuyaoAdapter

    tool = "fetch_ipo_calendar"
    params: dict[str, Any] = {
        "markets": list(IPO_MARKETS),
        "statuses": list(IPO_STATUSES),
    }
    collect_date = today_str()
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    if adapter is None:
        adapter = FuyaoAdapter()
    source = getattr(adapter, "name", "fuyao")
    try:
        started = datetime.now(timezone.utc)
        groups: dict[str, dict] = {}
        succeeded: dict[str, int] = {}
        failed: dict[str, str] = {}
        attempted: list[dict] = []
        detail_parts: list[str] = []
        halted_by: str | None = None
        for market in IPO_MARKETS:
            for status in IPO_STATUSES:
                key = f"{market}/{status}"
                if halted_by is not None:
                    groups[key] = {
                        "status": "skipped",
                        "reason": (
                            f"前一组 {halted_by} 触发致命错误（配置错误/额度上限），"
                            "本组未发请求"
                        ),
                    }
                    continue
                try:
                    rows = adapter.fetch_ipo_calendar(market, status)
                except _HALT_ERRORS as e:  # 立即停轮：后续组不再发请求
                    kind = fetch_failure_kind(e)
                    failed[key] = str(e)
                    groups[key] = {"status": "error", "error": str(e)}
                    attempted.append({
                        "source": source,
                        "attempts": 1,
                        "error": str(e),
                        "failure_kind": kind,
                    })
                    detail_parts.append(f"{key}: {source}:{kind}:{e}")
                    halted_by = key
                    continue
                except Exception as e:  # noqa: BLE001 - 单组失败不拖累其余组（与三池/热榜同口径）
                    kind = fetch_failure_kind(e)
                    failed[key] = str(e)
                    groups[key] = {"status": "error", "error": str(e)}
                    attempted.append({
                        "source": source,
                        "attempts": 1,
                        "error": str(e),
                        "failure_kind": kind,
                    })
                    detail_parts.append(f"{key}: {source}:{kind}:{e}")
                    continue
                n = upsert_ipo_calendar(conn, market, status, rows, source=source)
                succeeded[key] = n
                groups[key] = {"status": "ok", "rows": n}
                detail_parts.append(f"{key}: rows={n}")
        total = sum(succeeded.values())
        skipped = [k for k, g in groups.items() if g["status"] == "skipped"]
        if not succeeded:
            kind = aggregate_error_kind(attempted)
            detail = summarize_attempted(attempted)
            if skipped:
                detail = (
                    f"{detail}; 致命错误停轮（{halted_by}），未发请求的组 "
                    f"{len(skipped)} 个：{', '.join(skipped)}"
                )
            entry: dict[str, Any] = {
                "status": "error",
                "tool": tool,
                "params": params,
                "collect_date": collect_date,
                "source": source,
                "error": "; ".join(f"{k}: {msg}" for k, msg in failed.items()),
                "error_kind": kind,
                "attempted_sources": attempted,
                "groups": groups,
            }
            if kind == "upstream_unreachable":
                entry["retry_advice"] = _IPO_RETRY_ADVICE
            record_collection(
                conn,
                trade_date=collect_date,
                section="ipo_calendar",
                status="error",
                source=source,
                error_kind=kind,
                detail=detail,
                started_at=started,
            )
            return entry
        partial = "; ".join(f"{k}: {msg}" for k, msg in failed.items())
        detail = "; ".join(detail_parts)
        if partial:
            detail = f"{detail}; partial_error: {partial}"
        if skipped:
            detail = (
                f"{detail}; 致命错误停轮（{halted_by}），未发请求的组 {len(skipped)} 个："
                f"{', '.join(skipped)}"
            )
        empty = total == 0 and not failed
        record_collection(
            conn,
            trade_date=collect_date,
            section="ipo_calendar",
            status="empty" if empty else "ok",
            source=source,
            rows=total,
            error_kind="no_data_for_date" if empty else None,
            detail=detail,
            started_at=started,
        )
        out: dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "params": params,
            "collect_date": collect_date,
            "source": source,
            "rows": total,
            "groups": groups,
        }
        if partial:
            out["partial_error"] = partial
        if empty:
            out["empty_kind"] = "no_data_for_date"
            out["note"] = "上游正常响应但 6 组均无新股（当前无申购/上市安排，语义正常而非失败）"
        return out
    finally:
        conn.close()
