"""fetch 能力面核心：同花顺官方 fuyao 三大报表落库（issue #331，Spec #309 D8）。

`fetch_financial_statements` 由 CLI `qstock-scheduler financials-store` 调用（当前仅 CLI
写；MCP 无查询面 —— ADR 0022 固定 13 工具，读面另立票）。

落三张自有事实表，一个报表 ↔ 一张表 ↔ 一条台账 section：

| 报表标识 | 上游 `-batch` 端点 | 表 | 台账 section |
| --- | --- | --- | --- |
| `income` | `financials/income-statements-batch` | `income_statement` | `income_statement` |
| `balance` | `financials/balance-sheets-batch` | `balance_sheet` | `balance_sheet` |
| `cash_flow` | `financials/cash-flow-statements-batch` | `cash_flow_statement` | `cash_flow_statement` |

**`financials/indicators` 不落库**（#310 D8 拍板：`indicators` 是 O3 —— 24 个 `index_id`
的加权/扣非/同比基期公式文档未给，落库会被下游当成「我们的数」）；指标继续只走 #312
`get_fundamentals` 的 `ths_financial_indicators` 透传 section，本模块不碰它。

请求形状（适配器 `adapters/fuyao_financials_adapter.py` 的 `fetch_batch` 负责一次请求与
映射，本模块负责「报表 × 报告类型 × 分批」的串行循环与三态收口）：

- `thscodes` 逗号分隔、**≤10 个代码 → 超过就按 10 个一批分批**（官方上限；重复代码占
  额度，本模块先进代码去重再分批）；
- 每个请求固定三参 `thscodes` + `period`（`annual`/`quarterly`）+ `limit`（1..20）；
- **不并发**：全程单线程串行、无并发、无跨进程共享，相邻请求的最短间隔由传输内核
  （`qstock_core.runtime.fuyao.FuyaoRestClient`）统一守 0.5 秒（ADR 0024 未验证缺省，
  待验证）；
- 单次执行请求数 = 报表数 × 报告类型数 × ceil(代码数 / 10)（缺省 3 × 2 × 1 = 6）；
- 历史窗口**两种互斥模式**（issue #342）：`limit`（1..20 期上限）或 `start_ms`/`end_ms`
  区间（毫秒戳东八区闭区间、须成对、跨度 ≤10 自然年、与 `limit` 互斥；10 年实测
  `quarterly` 40 行 + `annual` 10 行，**不受 `limit ≤20` 约束**）。参数校验全部在发请求
  之前本地完成（不试探上游 `1003`/`1004`）；
- 写路径幂等：`repository.upsert_financial_statement_rows` 按业务键
  `(thscode, report_period, report_type)` upsert（重跑覆盖上游最新值，不删旧键）；
  写路径由 CLI 显式 `ensure_schema`（ADR 0022）。

三态错误契约（ADR 0007）与失败分派（失败分类在传输内核，本模块只做收口）：

- 逐报表独立成败：某报表的某个（报告类型 × 分批）失败不拖累其他报表与其他批次，成功
  批次的行照常落库；失败报表报进 `partial_error`、台账 detail 记 `partial_error`；
- **有失败且该表本次一行未落 → 该表按 `error` 记**（连接级 → `error_kind=
  "upstream_unreachable"`、其余 → `fetch_failed`）：上游并没有确认「无数据」，不冒充 `empty`；
- 成功但三表全无行 → 三态里的 `empty`（`empty_kind="no_data_for_date"`，语义正常）；
- 全部报表都是 `error` 时才 `status="error"`（连接级 → `error_kind="upstream_unreachable"` +
  `retry_advice`；其余 → `fetch_failed`）；成功报表已写下的行不撤销；
- **配置错误**（缺 `HITHINK_FINANCE_API_KEY` 或上游 `2003`）与 **`daily_limited`** 是
  **立即停轮**：不再发后续请求；未开始的报表按失败记入响应（没有任何动作发生 → 不写台账
  行），`error_kind` 分别为 `config_error` / `fetch_failed`（这两类不重试，重试改参数/
  次日再跑才有意义）。

台账：一个报表一条 `collection_log` 行，section = 表名，`trade_date` = **执行时刻的上海
自然日**（`today_str()`；报表没有交易日轴，这一列只作「哪天的执行动作」用），
`rows` = 该表本次写入行数，`detail` 记代码数/报告类型/limit/请求数/`request_id` 与
`partial_error` 摘要（detail 是动作摘要，不是原始响应）。
"""

import logging
from datetime import datetime, timezone
from typing import Any, Sequence

from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.domain.fields import FINANCIAL_STATEMENTS
from qstock_core.domain.output import error as _error
from qstock_core.runtime.db import connect
from qstock_core.runtime.fallback import aggregate_error_kind
from qstock_core.runtime.fundamentals import to_thscode
from qstock_core.utils.dates import today_str

from .ledger import record_collection
from .repository import upsert_financial_statement_rows

log = logging.getLogger(__name__)

# 报表标识（与 core 的 `FUYAO_STATEMENT_PATHS` / `FINANCIAL_STATEMENTS` 同名）
STATEMENTS = ("income", "balance", "cash_flow")
REPORT_TYPES = ("annual", "quarterly")

# 批量分批大小（官方 `thscodes` ≤10）与 `limit` 上下限（官方 1..20、默认 4）。
BATCH_SIZE = 10
MAX_LIMIT = 20
DEFAULT_LIMIT = 4

# 重试建议（沿用 ADR 0024 的限流语义）：rate_limited 已由适配器按有界退避处理完，
# daily_limited 为今日额度上限——再重试无用，故给人工建议。
_FINANCIALS_RETRY_ADVICE = (
    "同花顺官方 fuyao REST：连接级失败可稍后人工重跑；限流（HTTP 429 + code=4001）"
    "rate_limited 需降频，daily_limited 为今日额度已上限、重试无用、等次日采集窗口；"
    "可用 qstock-scheduler limitpool --probe 探测接口与 Key 状态"
)


def _thscodes(codes: Sequence[str]) -> tuple[list[str], int]:
    """6 位 A 股代码 → 去重后的 `thscode` 列表（重复代码占额度，故先去重）。

    返回 `(thscodes, dropped_duplicates)`；非法代码抛 `FetchError`（unsupported）。
    """
    seen: dict[str, None] = {}
    for code in codes:
        thscode = to_thscode(str(code).strip())
        seen.setdefault(thscode, None)
    return list(seen), len(list(codes)) - len(seen)


def _batches(items: list[str], size: int = BATCH_SIZE) -> list[list[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _window_label(start_ms: int, end_ms: int) -> str:
    """区间台账标签 `window=yyyymmdd-yyyymmdd`（东八区折算）。"""
    from .adapters.fuyao_adapter import _date_from_ms

    return f"window={_date_from_ms(start_ms)}-{_date_from_ms(end_ms)}"


def fetch_financial_statements(
    codes: Sequence[str],
    *,
    report_types: Sequence[str] | None = None,
    limit: int | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    statements: Sequence[str] | None = None,
    adapter: Any = None,
) -> dict:
    """抓取三大报表并落 `income_statement`/`balance_sheet`/`cash_flow_statement`。

    `codes` 是 6 位 A 股代码（`--codes` 的逗号清单）；`report_types` 缺省两个都取
    （`annual`+`quarterly`）；取数窗口两种互斥模式：`limit` 1..20（缺省 4）或
    `start_ms`/`end_ms`（毫秒戳东八区闭区间、须成对、跨度 ≤10 自然年、与 limit 互斥）；
    `statements` 缺省三个报表都取（仅内部/测试接缝，CLI 不暴露）。`adapter` 为测试接缝
    （缺省 `FuyaoFinancialsAdapter()`）。参数非法在发任何请求/连库之前以结构化错误返回。
    返回结构化 dict，不向调用方抛异常（语义见模块头注）。
    """
    from .adapters.fuyao_financials_adapter import FuyaoFinancialsAdapter

    tool = "fetch_financial_statements"
    selected_types = list(REPORT_TYPES) if report_types is None else list(report_types)
    selected_statements = list(STATEMENTS) if statements is None else list(statements)
    params = {
        "codes": [str(code) for code in codes],
        "report_types": selected_types,
        "limit": limit,
        "start_ms": start_ms,
        "end_ms": end_ms,
    }
    if (
        not selected_types
        or len(set(selected_types)) != len(selected_types)
        or any(rt not in REPORT_TYPES for rt in selected_types)
    ):
        return _error(
            tool, params,
            f"未知或重复的 report_types: {selected_types!r}"
            f"（可选: {', '.join(REPORT_TYPES)}）",
        )
    if (
        not selected_statements
        or len(set(selected_statements)) != len(selected_statements)
        or any(st not in STATEMENTS for st in selected_statements)
    ):
        return _error(
            tool, params,
            f"未知或重复的 statements: {selected_statements!r}"
            f"（可选: {', '.join(STATEMENTS)}）",
        )
    from .adapters.fuyao_financials_adapter import validate_window_ms

    window_text: str | None = None
    if start_ms is not None or end_ms is not None:
        if start_ms is None or end_ms is None:
            return _error(tool, params, "start_ms 与 end_ms 必须成对（区间是闭区间，两端都要给）")
        if limit is not None:
            return _error(tool, params, "limit 与 start_ms/end_ms 互斥：一次执行只能选一种窗口")
        try:
            start_ms, end_ms = validate_window_ms(start_ms, end_ms)
        except FetchError as exc:
            return _error(tool, params, str(exc))
        window_text = _window_label(start_ms, end_ms)
    else:
        if limit is None:
            limit = DEFAULT_LIMIT
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
            return _error(tool, params, f"limit={limit!r} 越界（官方 1..{MAX_LIMIT}）")
    params["limit"] = limit
    params["start_ms"] = start_ms
    params["end_ms"] = end_ms
    if not [code for code in codes if str(code).strip()]:
        return _error(tool, params, "codes 为空：至少给 1 个 6 位 A 股代码")
    try:
        thscodes, dropped = _thscodes(codes)
    except FetchError as exc:
        return _error(tool, params, str(exc), error_kind=exc.kind or "unsupported")
    if not thscodes:
        return _error(tool, params, "codes 归一化后为空：至少给 1 个 6 位 A 股代码")
    chunks = _batches(thscodes)

    conn, err = connect()
    if err:
        return _error(tool, params, err)
    if adapter is None:
        adapter = FuyaoFinancialsAdapter()
    source = getattr(adapter, "name", "fuyao")
    exec_date = today_str()
    try:
        started = datetime.now(timezone.utc)
        window_part = window_text or f"limit={limit}"
        scope = (
            f"codes={len(thscodes)} batches={len(chunks)} "
            f"periods={','.join(selected_types)} {window_part}"
        )
        if dropped:
            scope += f" dropped_duplicate_codes={dropped}"
        per_statement: dict[str, dict] = {}
        overall_attempted: list[dict] = []
        total_rows = 0
        total_requests = 0
        stop_reason: str | None = None
        stop_message: str | None = None
        for statement in selected_statements:
            table, _ = FINANCIAL_STATEMENTS[statement]
            if stop_reason is not None:
                # 停轮后未开始的报表按失败记入（不再发任何请求）。
                per_statement[statement] = {
                    "status": "error",
                    "table": table,
                    "requests": 0,
                    "error": f"{stop_reason}: {stop_message}",
                }
                continue
            written = 0
            requests = 0
            request_ids: list[str] = []
            attempts: list[dict] = []
            failures: list[str] = []
            for report_type in selected_types:
                for batch in chunks:
                    if stop_reason is not None:
                        break
                    requests += 1
                    total_requests += 1
                    try:
                        result = adapter.fetch_batch(
                            statement, report_type, batch,
                            limit=limit, start_ms=start_ms, end_ms=end_ms,
                        )
                    except Exception as e:  # noqa: BLE001 - 逐报表失败不拖累其他报表
                        kind = fetch_failure_kind(e)
                        attempts.append({
                            "source": source,
                            "attempts": 1,
                            "error": str(e),
                            "failure_kind": kind,
                        })
                        failures.append(f"{report_type}: {e}")
                        if getattr(e, "no_retry", False) or type(e).__name__ in (
                            "FuyaoConfigError",
                            "FuyaoDailyLimitError",
                        ):
                            # 配置错误与 daily_limited：不重试、立即停本轮（不再发请求）
                            stop_reason = type(e).__name__
                            stop_message = str(e)
                            break
                        continue
                    rows = result.get("rows") or []
                    request_id = result.get("request_id")
                    if request_id:
                        request_ids.append(str(request_id))
                    n = upsert_financial_statement_rows(conn, statement, rows)
                    written += n
                    if result.get("skipped"):
                        failures.append(
                            f"{report_type}: 跳过 {result['skipped']} 行业务键不成立记录"
                            f"（{result.get('reasons')}）"
                        )
                if stop_reason is not None:
                    break
            overall_attempted.extend(attempts)
            partial = "; ".join(failures)
            detail_parts = [scope, f"rows={written}", f"requests={requests}"]
            if request_ids:
                shown = ",".join(request_ids[:4])
                if len(request_ids) > 4:
                    shown += f",+{len(request_ids) - 4}"
                detail_parts.append(f"request_ids={shown}")
            if partial:
                detail_parts.append(f"partial_error: {partial}")
            basic_detail = "; ".join(detail_parts)
            if attempts and not written:
                # 有失败且本次一行也没落 → error（上游并未确认「无数据」，不冒充 empty）
                kind = aggregate_error_kind(attempts)
                record_collection(
                    conn,
                    trade_date=exec_date,
                    section=table,
                    status="error",
                    source=source,
                    error_kind=kind,
                    detail=basic_detail,
                    started_at=started,
                )
                per_statement[statement] = {
                    "status": "error",
                    "table": table,
                    "requests": requests,
                    "error": "; ".join(failures),
                    "error_kind": kind,
                }
                continue
            empty = written == 0
            record_collection(
                conn,
                trade_date=exec_date,
                section=table,
                status="empty" if empty else "ok",
                source=source,
                rows=written,
                error_kind="no_data_for_date" if empty else None,
                detail=basic_detail,
                started_at=started,
            )
            entry: dict[str, Any] = {
                "status": "ok",
                "table": table,
                "requests": requests,
                "rows": written,
            }
            if request_ids:
                entry["request_ids"] = request_ids
            if empty:
                entry["empty_kind"] = "no_data_for_date"
            if partial:
                entry["partial_error"] = partial
            per_statement[statement] = entry
            total_rows += written
        failed = {
            st: entry["error"]
            for st, entry in per_statement.items()
            if entry["status"] == "error"
        }
        out: dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "params": params,
            "statement_date": exec_date,
            "source": source,
            "rows": total_rows,
            "requests": total_requests,
            "thscodes": thscodes,
            "statements": per_statement,
        }
        if dropped:
            out["dropped_duplicate_codes"] = dropped
        if stop_reason is not None:
            # 配置错误 / daily_limited：本轮已停，逐报表成败仍逐表给出，整体按 error 收口
            # （即便前面某表已写入行也不冒充成功——停轮原因必须让调用方看见）。
            out["status"] = "error"
            out["error"] = f"{stop_reason}: {stop_message}"
            out["error_kind"] = (
                "config_error" if stop_reason == "FuyaoConfigError" else aggregate_error_kind(
                    overall_attempted
                )
            )
            out["attempted_sources"] = overall_attempted
            if out["error_kind"] == "upstream_unreachable":
                out["retry_advice"] = _FINANCIALS_RETRY_ADVICE
            return out
        if len(failed) == len(per_statement):
            kind = aggregate_error_kind(overall_attempted)
            out["status"] = "error"
            out["error"] = "; ".join(f"{st}: {msg}" for st, msg in failed.items())
            out["error_kind"] = kind
            out["attempted_sources"] = overall_attempted
            if kind == "upstream_unreachable":
                out["retry_advice"] = _FINANCIALS_RETRY_ADVICE
            return out
        if failed:
            out["partial_error"] = "; ".join(
                f"{st}: {msg}" for st, msg in failed.items()
            )
        statements_empty = total_rows == 0 and all(
            entry["status"] == "ok" for entry in per_statement.values()
        )
        if statements_empty:
            out["empty_kind"] = "no_data_for_date"
            out["note"] = (
                "上游正常响应但所选报表与报告类型均无数据（该期为空，语义正常而非失败）"
            )
        return out
    finally:
        conn.close()


__all__ = [
    "STATEMENTS",
    "REPORT_TYPES",
    "BATCH_SIZE",
    "MAX_LIMIT",
    "DEFAULT_LIMIT",
    "fetch_financial_statements",
]
