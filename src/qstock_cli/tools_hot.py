"""fetch 能力面核心：同花顺热榜快照落库 `hot_pool`（issue #292，ADR 0025）。

`fetch_hot_pool` 由 CLI `qstock-scheduler hotpool` 调用（当前仅 CLI 写；MCP 无查询面）。
数据源唯一为同花顺官方 fuyao REST 当前榜两端点（`hot-stock-list` A股热股榜单 /
`skyrocket-list` 飙升榜；`X-api-key: HITHINK_FINANCE_API_KEY`，`period=day`、
`limit=100`，均无分页）。不接 `hot-stock-list-history` 日榜、不接
`hot-stock-rank-trend`、不采 `period=hour`（一手调研
`docs/research/2026-12-19-ths-hot-list-fuyao-api.md`）。

快照语义（ADR 0025）：

- `snap_date` = CLI 执行时刻的上海自然日（`today_str()`；非交易日照常落，**不是**交易日）；
- 按 `(snap_date, list_type)` 事务内 DELETE + INSERT 整日整榜原子替换
  （`replace_hot_pool_day`：`rows is None` 保留旧行、确认空列表删空该日该榜）；
  **没有每日一次守卫**——同日重跑 = 用最新执行时刻的榜单覆盖当日快照，跨日互不覆盖；
- 两榜**各自独立成败**：成功榜照常替换、失败榜入 `partial_error`；两榜全败才 error
  （连接级故障聚合为 `upstream_unreachable` 并带 retry_advice）；缺 Key 或上游 `2003`
  为配置错误，不写任何行、不回退；
- 台账 section `hot_pool`（`collection_log.trade_date` 记 `snap_date` 自然日）：
  三态同其余 section（`rows>0` 为 ok、全榜空为 empty + `no_data_for_date`、全败为 error）。

字段口径：`heat` 按上游原串 text 落库不转数值；`rank`/`rank_change` 整数；
`rank_trend` 原值；`snap_ts` 记响应 `data.timestamp` 原值（审计）；`thscode` 不落库；
无源列一律 NULL 不伪造。

请求节奏与限流复用 ADR 0024 的**未验证缺省**（串行、最短间隔 0.5 秒、限流/网络各
`(1,2,4)` 秒最多 3 次重试、`daily_limited`/`2003`/`1xxx`/`2xxx` 立即致命不重试），
既有改注释与验收记录标「待验证」：热榜与三池共用同一账户额度是推断（未实测），
秒限额/日额度/并发上限数值官方仍未公布。单次执行请求数 = 所选榜单数（1 或 2）。
"""

import logging
from datetime import datetime, timezone
from typing import Any, Sequence

from qstock_core.domain.errors import fetch_failure_kind
from qstock_core.domain.output import error as _error
from qstock_core.runtime.db import connect
from qstock_core.runtime.fallback import aggregate_error_kind
from qstock_core.utils.dates import normalize_date, today_str
from .ledger import record_collection, summarize_attempted
from .repository import replace_hot_pool_day

log = logging.getLogger(__name__)

# 热榜重试建议（ADR 0025；沿用 ADR 0024 的限流语义）：rate_limited 已由适配器按有界
# 退避处理完，daily_limited 为今日额度上限——再重试无用，故给人工建议。
_HOT_POOL_RETRY_ADVICE = (
    "同花顺官方 fuyao REST：连接级失败可稍后人工重跑；限流（HTTP 429 + code=4001）"
    "rate_limited 需降频，daily_limited 为今日额度已上限、重试无用、等次日采集窗口；"
    "可用 qstock-scheduler limitpool --probe 探测接口与 Key 状态"
)


def fetch_hot_pool(
    list_types: Sequence[str] | None = None,
    snap_date: str | None = None,
    adapter: Any = None,
) -> dict:
    """抓取热榜当前榜并落 `hot_pool` 快照（语义见模块头注）。

    `list_types` 缺省两个榜单都取（`hot` 热股榜、`skyrocket` 飙升榜），可按需只取其一；
    未知或重复值在发任何请求/连库之前以结构化错误返回。`snap_date` 缺省 = 执行时刻的
    上海自然日（`today_str()`）；显式传入只接受 yyyymmdd / yyyy-mm-dd 并规范化，用于
    受控补录/测试，CLI 不暴露该参数（避免把当前榜标成别的日子）。`adapter` 为测试接缝
    （缺省 `FuyaoAdapter()`）。返回结构化 dict，不向调用方抛异常。
    """
    from .adapters.fuyao_adapter import HOT_LIST_TYPES, FuyaoAdapter

    tool = "fetch_hot_pool"
    params = {
        "list_types": list(list_types) if list_types is not None else None,
        "snap_date": snap_date,
    }
    selected = list(HOT_LIST_TYPES) if list_types is None else list(list_types)
    if (
        not selected
        or len(set(selected)) != len(selected)
        or any(lt not in HOT_LIST_TYPES for lt in selected)
    ):
        return _error(
            tool, params,
            f"未知或重复的 list_types: {list(selected)!r}"
            f"（可选: {', '.join(HOT_LIST_TYPES)}）",
        )
    if snap_date is None:
        effective = today_str()
        origin = "today"
    else:
        try:
            effective = normalize_date(snap_date)
        except ValueError as e:
            return _error(tool, params, str(e))
        origin = "param"
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    if adapter is None:
        adapter = FuyaoAdapter()
    source = getattr(adapter, "name", "fuyao")
    try:
        started = datetime.now(timezone.utc)
        succeeded: dict[str, int] = {}
        failed: dict[str, str] = {}
        attempted: list[dict] = []
        detail_parts: list[str] = []
        for list_type in selected:
            try:
                rows = adapter.fetch_hot_list(list_type)
            except Exception as e:  # noqa: BLE001 - 单榜失败不拖累另一榜（与三池同口径）
                kind = fetch_failure_kind(e)
                failed[list_type] = str(e)
                attempted.append({
                    "source": source,
                    "attempts": 1,
                    "error": str(e),
                    "failure_kind": kind,
                })
                detail_parts.append(f"{list_type}: {source}:{kind}:{e}")
                continue
            n = replace_hot_pool_day(conn, effective, list_type, rows)
            succeeded[list_type] = n
            detail_parts.append(f"{list_type}: rows={n}")
        total = sum(succeeded.values())
        if not succeeded:
            kind = aggregate_error_kind(attempted)
            entry: dict[str, Any] = {
                "status": "error",
                "tool": tool,
                "params": params,
                "snap_date": effective,
                "error": "; ".join(f"{lt}: {msg}" for lt, msg in failed.items()),
                "error_kind": kind,
                "attempted_sources": attempted,
            }
            if kind == "upstream_unreachable":
                entry["retry_advice"] = _HOT_POOL_RETRY_ADVICE
            record_collection(
                conn,
                trade_date=effective,
                section="hot_pool",
                status="error",
                source=source,
                error_kind=kind,
                detail=summarize_attempted(attempted),
                started_at=started,
            )
            return entry
        partial = "; ".join(f"{lt}: {msg}" for lt, msg in failed.items())
        detail = "; ".join(detail_parts)
        if partial:
            detail = f"{detail}; partial_error: {partial}"
        empty = total == 0
        record_collection(
            conn,
            trade_date=effective,
            section="hot_pool",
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
            "snap_date": effective,
            "snap_date_origin": origin,
            "source": source,
            "rows": total,
            "lists": {
                lt: (
                    {"status": "ok", "rows": succeeded[lt]}
                    if lt in succeeded
                    else {"status": "error", "error": failed[lt]}
                )
                for lt in selected
            },
        }
        if partial:
            out["partial_error"] = partial
        if empty:
            out["empty_kind"] = "no_data_for_date"
            out["note"] = "上游正常响应但所选榜单均无数据（该榜为空，语义正常而非失败）"
        return out
    finally:
        conn.close()
