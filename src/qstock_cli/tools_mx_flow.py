"""妙想个股主力资金流窄池采集核心（issue #442 / T8，ADR 0037）。

由 CLI `qstock-scheduler mx-flow` 与 `close` 非核心 section `mx_flow` 调用；
写 `stock_fund_flow` 当日截面并落台账 section `stock_fund_flow`。

纪律：
- 只用当日窄池（`stock_daily_qfq` 成交额前 75，不二次过滤）；当日 qfq 无行 →
  零请求、台账 `error`（`pool_unavailable`），**不**沿用一致预期的 `pool_date` 回退。
- 触发子集 = new_in ∪ new_in_streak ∪ vol_surge ∪ gain_top5 ∪ loss_top5，并集去重、
  stock_code 升序、每批 ≤5 只、**不截断**；空集零请求、台账 `empty`（`no_trigger`）。
- 三重时间校验（实时分钟戳 >=15:00、startDate=当日、trade_date=采集日）、实体白名单
  只留请求批内 `.SH/.SZ`、rawTable 元÷10000→万元；任一硬门失败整批零行 + error。
- 每批 ≤5 只、串行、批间静默 >=8 秒（保守缺省，旁注验证日期与待验证）；连续 3 个
  连接级失败熔断停轮；收到响应重置；配额触顶/配置错误立即停轮零重试。
- 只落当日截面，不开放历史 `--date` / p4 历史回读；不调用 mx_search；MCP proxy 不变。
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone

from qstock_core.domain.errors import fetch_failure_kind
from qstock_core.domain.output import error as _error
from qstock_core.runtime.db import connect
from qstock_core.runtime.mx_client import MxClient
from qstock_core.runtime.mx_quota import MxQuota
from qstock_core.utils.dates import normalize_date, today_str

from .adapters.mx_flow_adapter import build_flow_query, parse_flow_response
from .ledger import record_collection
from .mx_narrow_pool import FLOW_BATCH_SIZE, select_flow_triggers
from .repository import upsert_stock_fund_flow_rows

log = logging.getLogger(__name__)

SECTION = "stock_fund_flow"
SOURCE = "mx-data"
SKILL = "mx-data"
TOOL = "fetch_stock_fund_flow"

# 批间静默保守缺省（用户 #423 决策阈值 >=8 秒；长期可用性**待验证**）：
# 2026-12-25 T7P 单轮 3 次只读探针串行、相邻起始间隔 69.5s/52.5s（均 >=8s、全 code=0），
# 仅单样本盘前；资金流 20:30 close 时点的分钟戳/批量节奏尚未实测（#420 仅 15:30 单样本），
# 故首版按串行、批间 >=8 秒保守执行，不外推长期或高并发可用性。
BATCH_INTERVAL_SECONDS = 8.0
# 连续 3 个连接级失败即熔断停轮（AGENTS.md 数据源纪律 + 用户 #423 保守缺省；待长期验证）。
CONSECUTIVE_CONNECTION_FAILURE_LIMIT = 3
_CODE_RE = re.compile(r"^\d{6}$")


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _make_client() -> MxClient:
    return MxClient()


def _make_quota(day_iso: str) -> MxQuota:
    return MxQuota(today=day_iso)


def _record_quota(quota: MxQuota) -> None:
    try:
        quota.record(SKILL)
    except Exception:  # noqa: BLE001 - 账本写盘失败不拖垮采集结果
        log.warning("妙想配额账本记账失败（不影响本次结果）", exc_info=True)


def _load_names(conn, codes: list[str]) -> dict[str, str]:
    if not codes:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stock_code, stock_name FROM stock_list"
            " WHERE stock_code = ANY(%s)",
            (codes,),
        )
        found = {
            code: (name if name else code) for code, name in cur.fetchall()
        }
    return {code: found.get(code, code) for code in codes}


def _valid_codes(codes) -> tuple[list[str], list[str]]:
    valid: list[str] = []
    invalid: list[str] = []
    seen: set[str] = set()
    for raw in codes or []:
        code = str(raw).strip()
        if not code or code in seen:
            continue
        seen.add(code)
        (valid if _CODE_RE.match(code) else invalid).append(code)
    return valid, invalid


def _finish_ledger(
    conn,
    *,
    trade_date: str,
    started: datetime,
    status: str,
    rows: int,
    error_kind: str | None,
    detail: str,
) -> None:
    record_collection(
        conn,
        trade_date=trade_date,
        section=SECTION,
        status=status,
        source=SOURCE,
        rows=rows,
        error_kind=error_kind,
        detail=detail,
        started_at=started,
    )


def fetch_stock_fund_flow(
    *,
    codes: list[str] | None = None,
    trade_date: str | None = None,
    today: str | None = None,
    client=None,
    quota: MxQuota | None = None,
    sleep_fn=None,
) -> dict:
    """采集当日主力资金流触发子集并落 `stock_fund_flow`（语义见模块头注）。"""
    tool = TOOL
    started = datetime.now(timezone.utc)
    sleep_fn = sleep_fn or _sleep
    collect_day = normalize_date(trade_date or today or today_str())
    codes_filter: list[str] | None = None
    invalid_codes: list[str] = []
    if codes is not None:
        codes_filter, invalid_codes = _valid_codes(codes)
    params: dict = {"trade_date": collect_day, "codes": codes_filter}
    if invalid_codes:
        return _error(tool, params, f"非法股票代码: {','.join(invalid_codes)}（需 6 位数字）")

    conn, err = connect()
    if err:
        return _error(tool, params, err)

    try:
        triggers = select_flow_triggers(conn, collect_day)
        if triggers["pool_unavailable"]:
            detail = "pool_unavailable: 当日 stock_daily_qfq 无行（资金流只认当日，不回退）"
            _finish_ledger(
                conn, trade_date=collect_day, started=started,
                status="error", rows=0, error_kind="pool_unavailable", detail=detail,
            )
            return {
                "status": "error",
                "tool": tool,
                "params": params,
                "collect_date": collect_day,
                "pool_date": collect_day,
                "requests": 0,
                "rows": 0,
                "trigger_count": 0,
                "trigger_codes": [],
                "ignored_codes": [],
                "error": "窄池不可用：当日 stock_daily_qfq 无行（不回退）",
                "error_kind": "pool_unavailable",
            }

        reasons: dict[str, str] = triggers["reasons"]
        trigger_codes: list[str] = triggers["codes"]
        ignored: list[str] = []
        if codes_filter is not None:
            requested = list(dict.fromkeys(codes_filter))
            requested_set = set(requested)
            selected = [code for code in trigger_codes if code in requested_set]
            ignored = sorted(requested_set - set(trigger_codes))
        else:
            selected = list(trigger_codes)

        base_detail = (
            f"pool_date={collect_day}; pool_size={triggers['pool_size']}; "
            f"trigger_count={len(trigger_codes)}"
        )
        if ignored:
            base_detail += f"; ignored_codes={','.join(ignored)}"

        if not selected:
            detail = f"{base_detail}; requests=0; rows=0; no_trigger"
            _finish_ledger(
                conn, trade_date=collect_day, started=started,
                status="empty", rows=0, error_kind="no_data_for_date", detail=detail,
            )
            return {
                "status": "ok",
                "tool": tool,
                "params": params,
                "collect_date": collect_day,
                "pool_date": collect_day,
                "requests": 0,
                "rows": 0,
                "empty_kind": "no_trigger",
                "trigger_count": len(trigger_codes),
                "trigger_codes": trigger_codes,
                "ignored_codes": ignored,
            }

        if quota is None:
            quota = _make_quota(f"{collect_day[:4]}-{collect_day[4:6]}-{collect_day[6:]}")
        if client is None:
            try:
                client = _make_client()
            except Exception as exc:  # noqa: BLE001 - 缺 Key/配置错误不触上游
                detail = f"{base_detail}; requests=0; rows=0; config_error: {exc}"
                _finish_ledger(
                    conn, trade_date=collect_day, started=started,
                    status="error", rows=0, error_kind="config_error", detail=detail,
                )
                return {
                    "status": "error",
                    "tool": tool,
                    "params": params,
                    "collect_date": collect_day,
                    "pool_date": collect_day,
                    "requests": 0,
                    "rows": 0,
                    "trigger_count": len(trigger_codes),
                    "trigger_codes": trigger_codes,
                    "ignored_codes": ignored,
                    "error": str(exc),
                    "error_kind": "config_error",
                }

        names = _load_names(conn, selected)
        chunks = [
            selected[i : i + FLOW_BATCH_SIZE]
            for i in range(0, len(selected), FLOW_BATCH_SIZE)
        ]

        rows_written = 0
        requests = 0
        fetched_codes: list[str] = []
        partial_parts: list[str] = []
        hard_errors: list[str] = []
        batch_errors: list[str] = []
        unfinished: list[str] = []
        consecutive_connection_failures = 0
        stop_reason: str | None = None
        stop_message: str | None = None
        attempted: list[dict] = []

        for index, chunk in enumerate(chunks):
            if stop_reason is not None:
                unfinished.extend(chunk)
                continue
            if quota.is_exhausted(SKILL):
                stop_reason = "quota_exhausted"
                stop_message = (
                    f"本地 mx-data 配额触顶（{quota.used(SKILL)}/{quota.limit_for(SKILL)}）"
                )
                unfinished.extend(chunk)
                continue

            if index > 0:
                sleep_fn(BATCH_INTERVAL_SECONDS)
            requests += 1
            query = build_flow_query(
                [(code, names.get(code, code)) for code in chunk]
            )
            try:
                body = client.query(query)
            except Exception as exc:  # noqa: BLE001 - 单批失败不抛异常
                _record_quota(quota)
                kind = fetch_failure_kind(exc)
                attempted.append({
                    "source": SOURCE,
                    "attempts": 1,
                    "error": str(exc),
                    "failure_kind": kind,
                })
                msg = f"batch {index + 1} ({','.join(chunk)}): {exc}"
                batch_errors.append(msg)
                if kind == "connection":
                    consecutive_connection_failures += 1
                    if (
                        consecutive_connection_failures
                        >= CONSECUTIVE_CONNECTION_FAILURE_LIMIT
                    ):
                        stop_reason = "consecutive_connection_failures"
                        stop_message = (
                            f"连续 {consecutive_connection_failures} 个连接级失败熔断停轮：{exc}"
                        )
                        for later in chunks[index + 1 :]:
                            unfinished.extend(later)
                        break
                continue

            consecutive_connection_failures = 0
            _record_quota(quota)
            if not isinstance(body, dict):
                msg = f"batch {index + 1}: 响应非对象（{type(body).__name__}）"
                batch_errors.append(msg)
                attempted.append({
                    "source": SOURCE, "attempts": 1,
                    "error": msg, "failure_kind": "other",
                })
                continue
            code = body.get("code")
            if code != 0:
                upstream_msg = str(body.get("message") or "（无 message）")
                msg = f"batch {index + 1}: 上游错误 code={code}：{upstream_msg}"
                batch_errors.append(msg)
                attempted.append({
                    "source": SOURCE, "attempts": 1,
                    "error": msg, "failure_kind": "other",
                })
                if (
                    code == 113
                    or "quota" in upstream_msg.lower()
                    or "额度" in upstream_msg
                    or "daily_limited" in upstream_msg
                ):
                    stop_reason = "quota_exhausted"
                    stop_message = f"上游 code={code}：{upstream_msg}"
                    for later in chunks[index + 1 :]:
                        unfinished.extend(later)
                    break
                continue

            parsed = parse_flow_response(
                body,
                chunk,
                collect_day,
                {code_item: reasons.get(code_item, "") for code_item in chunk},
            )
            if not parsed["ok"]:
                msg = f"batch {index + 1} ({','.join(chunk)}): {parsed['error']}"
                hard_errors.append(msg)
                batch_errors.append(msg)
                continue
            if parsed["missing_codes"]:
                partial_parts.append(
                    f"missing_codes={','.join(parsed['missing_codes'])}"
                )
            if parsed["unexpected_entities"]:
                partial_parts.append(
                    f"unexpected_entities={','.join(parsed['unexpected_entities'])}"
                )
            batch_fetched = sorted({r["stock_code"] for r in parsed["rows"]})
            for code_fetched in batch_fetched:
                if code_fetched not in fetched_codes:
                    fetched_codes.append(code_fetched)
            written = upsert_stock_fund_flow_rows(conn, parsed["rows"])
            rows_written += written

        if stop_reason is not None:
            stop_text = f"{stop_reason}: {stop_message}" if stop_message else stop_reason
            partial_parts.append(stop_text)
        partial_parts.extend(batch_errors)
        partial_error = "; ".join(partial_parts) if partial_parts else None

        requests_detail = (
            f"{base_detail}; requests={requests}; rows={rows_written}"
        )
        if unfinished:
            requests_detail += f"; unfinished_codes={len(unfinished)}"
        if partial_error:
            requests_detail += f"; partial_error: {partial_error}"

        if rows_written > 0:
            status = "ok"
            error_kind = None
        else:
            status = "error"
            if stop_reason == "consecutive_connection_failures" or (
                attempted
                and all(a.get("failure_kind") == "connection" for a in attempted)
                and len(attempted) == requests
                and not hard_errors
            ):
                error_kind = "upstream_unreachable"
            else:
                error_kind = "fetch_failed"
        _finish_ledger(
            conn, trade_date=collect_day, started=started,
            status=status, rows=rows_written, error_kind=error_kind,
            detail=requests_detail,
        )
        out: dict = {
            "status": status,
            "tool": tool,
            "params": params,
            "collect_date": collect_day,
            "pool_date": collect_day,
            "requests": requests,
            "rows": rows_written,
            "trigger_count": len(trigger_codes),
            "trigger_codes": trigger_codes,
            "codes_fetched": fetched_codes,
            "ignored_codes": ignored,
            "quota": quota.snapshot(SKILL),
        }
        if partial_error:
            out["partial_error"] = partial_error
        if unfinished:
            out["unfinished_codes"] = unfinished
        if status == "error":
            out["error"] = partial_error or "妙想主力资金流采集失败"
            out["error_kind"] = error_kind
            if error_kind == "upstream_unreachable":
                out["retry_advice"] = (
                    "妙想 mx-data：连接级失败可稍后人工重跑；检查网络/代理与 MX_APIKEY，"
                    "勿并发放大请求；配额触顶等次日。"
                )
        return out
    finally:
        conn.close()


__all__ = [
    "SECTION",
    "SOURCE",
    "BATCH_INTERVAL_SECONDS",
    "CONSECUTIVE_CONNECTION_FAILURE_LIMIT",
    "fetch_stock_fund_flow",
]
