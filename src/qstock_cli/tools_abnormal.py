"""fetch 能力面核心：异动监控在监记录落库 `abnormal_monitor`（issue #330，Spec #309 D4）。

`fetch_abnormal_monitor` 由 CLI `qstock-scheduler abnormal-monitor [--state current|history]`
调用（当前仅 CLI 写；MCP 无查询面——ADR 0022 固定 13 工具）。数据源唯一为同花顺官方
fuyao REST `GET /api/a-share/special-data/abnormal-monitor-list`
（`X-api-key: HITHINK_FINANCE_API_KEY`；query：`state` = `current` 当前在监 |
`history` 历史在监、`page` >= 1、`size` 1..30 本适配器取上限 30）。

口径：
- 语义 = **交易所认定 + 平台归类（同花顺）= O1/O3 混合**：「某票自某日起进入异动监控期」
  是交易所公开认定的事实，`monitor_type`/`monitor_label` 的归类码与标签文本是平台口径
  → 两列**逐字原样落库、不二次分类、不改写上游标签语义**（实测 `monitor_label` 恒
  「严重异动」、`monitor_type` 取 1/2）；
- `monitor_start_date`/`end_date` 由 `start_date_ms`/`end_date_ms` 按 `Asia/Shanghai`
  折算 `yyyymmdd`（`end_date` 上游 `null` → NULL 不补造）；`thscode` 上游原值（带交易所
  后缀，实测样本还含转债如 `123270.SZ`）；`thscode`/`name` 上游 null 原样 NULL 不补造；
- **`pagination.total` 可为 `null`——不把它当完整集合**：串行分页翻到
  `pagination.has_next=false` 为止；「当时能取到的记录不是完整历史全集」，台账 `detail`
  记请求页数与实覆盖起点（`coverage=最早..最晚` 业务日期）；
- 写入按业务键 upsert（`repository.upsert_abnormal_monitor_rows`），**不删行**；
- 台账 section `abnormal_monitor`，`collection_log.trade_date` 记**抓取日**上海自然日
  （本表无交易日轴列）；三态同其余 section（`rows>0` ok、空 empty + `no_data_for_date`、
  失败 error；连接级全败聚合为 `upstream_unreachable` 并带 `retry_advice`）；缺 Key 或
  上游 `2003` 为配置错误，不写任何行、不回退旧源。

请求节奏与限流复用 ADR 0024 的**未验证缺省**（串行、最短间隔 0.5 秒、限流/网络各
`(1,2,4)` 秒最多 3 次重试、`daily_limited`/`2003`/`1xxx`/`2xxx` 立即致命不重试），
标「待验证」：其上只有单轮样本（2026-12-20 `current` 1 页 13 条、`history` 26 页 757 条），
秒限额/日额度/并发上限官方仍未公布，不外推为长期稳定。
"""

import logging
from datetime import datetime, timezone
from typing import Any

from qstock_core.domain.errors import fetch_failure_kind
from qstock_core.domain.output import error as _error
from qstock_core.runtime.db import connect
from qstock_core.runtime.fallback import aggregate_error_kind
from qstock_core.utils.dates import today_str

from .ledger import record_collection, summarize_attempted
from .repository import upsert_abnormal_monitor_rows

log = logging.getLogger(__name__)

SECTION = "abnormal_monitor"

# 异动监控重试建议（沿用 ADR 0024 的限流语义）：rate_limited 已由适配器按有界退避
# 处理完，daily_limited 为今日额度上限——再重试无用，故给人工建议。
_ABNORMAL_RETRY_ADVICE = (
    "同花顺官方 fuyao REST：连接级失败可稍后人工重跑；限流（HTTP 429 + code=4001）"
    "rate_limited 需降频，daily_limited 为今日额度已上限、重试无用、等次日采集窗口；"
    "可用 qstock-scheduler limitpool --probe 探测接口与 Key 状态"
)


def _coverage(rows: list[dict]) -> tuple[str | None, str | None]:
    """实覆盖业务日期区间（最早/最晚 `monitor_start_date`）；空行集 → (None, None)。"""
    starts = [r["monitor_start_date"] for r in rows if r.get("monitor_start_date")]
    if not starts:
        return None, None
    return min(starts), max(starts)


def fetch_abnormal_monitor(state: str = "current", adapter: Any = None) -> dict:
    """抓取异动监控 `state`（`current` | `history`）并落 `abnormal_monitor`（语义见模块头注）。

    `state` 未知在发任何请求/连库之前以结构化错误返回；`adapter` 为测试接缝（缺省
    `FuyaoAdapter()`），只需实现 `fetch_abnormal_monitor_result(state)` →
    `{"rows", "pages", "total"}`。返回结构化 dict，不向调用方抛异常。
    无每日一次守卫（重跑幂等：按业务键 upsert，不删行）；写路径的 `ensure_schema`
    由 CLI 入口（`cmd_abnormal_monitor`）显式执行。
    """
    from .adapters.fuyao_adapter import ABNORMAL_MONITOR_STATES, FuyaoAdapter

    tool = "fetch_abnormal_monitor"
    params = {"state": state}
    if state not in ABNORMAL_MONITOR_STATES:
        return _error(
            tool, params,
            f"未知或非法的 state: {state!r}（可选: {', '.join(ABNORMAL_MONITOR_STATES)}）",
        )
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    if adapter is None:
        adapter = FuyaoAdapter()
    source = getattr(adapter, "name", "fuyao")
    fetch_date = today_str()  # 台账 trade_date 记抓取日（本表无交易日轴列）
    try:
        started = datetime.now(timezone.utc)
        attempted: list[dict] = []
        try:
            result = adapter.fetch_abnormal_monitor_result(state)
        except Exception as e:  # noqa: BLE001 - 与三池/热榜同口径：收敛为结构化错误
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
                trade_date=fetch_date,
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
                "state": state,
                "fetch_date": fetch_date,
                "error": str(e),
                "error_kind": aggregate,
                "attempted_sources": attempted,
            }
            if aggregate == "upstream_unreachable":
                entry["retry_advice"] = _ABNORMAL_RETRY_ADVICE
            return entry
        rows = result.get("rows") or []
        pages = result.get("pages")
        total = result.get("total")
        written = upsert_abnormal_monitor_rows(conn, rows)
        earliest, latest = _coverage(rows)
        empty = written == 0
        detail = (
            f"state={state} pages={pages} rows_fetched={len(rows)} written={written} "
            f"coverage={earliest or 'none'}..{latest or 'none'} "
            f"upstream_total={'null' if total is None else total}"
        )
        record_collection(
            conn,
            trade_date=fetch_date,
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
            "state": state,
            "source": source,
            "fetch_date": fetch_date,
            "rows": written,
            "rows_fetched": len(rows),
            "pages": pages,
            "upstream_total": total,
            "coverage": {
                "earliest_start_date": earliest,
                "latest_start_date": latest,
            },
            "note": (
                "这是当时能取到的记录，不是完整历史全集（上游 pagination.total 可为 null，"
                "不作完整集合；覆盖起点以实际翻到 has_next=false 的结果为准）"
            ),
        }
        if empty:
            out["empty_kind"] = "no_data_for_date"
        return out
    finally:
        conn.close()
