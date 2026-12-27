"""fetch 能力面核心：海外收盘锚点 `overseas_daily`（issue #436，Spec #431 T5，ADR 0038）。

独立顶层命令 `qstock-scheduler global-close` 的唯一核心写入口（不塞进 `morning`/
`close` 的 section，不改 ADR 0029 契约与 A 股目标日语义）。

模式（按参数选择，互斥）：
- **缺省（无日期参数）= 最新已收盘美股交易日（quote 模式）**：1 次新浪批量报价
  （`hq.sinajs.cn`，带 `Referer`）拿到候选交易日后，逐标的（白名单 23 只）新浪日 K
  做**写前交叉核对**：日 K 最新行日期 `d` 必须等于报价 `f25` 解析出的美东交易日，
  且报价时间不得晚于当前时刻（已收盘），才允许写 `fetch_method='quote'` 行；
  不一致拒写该标的（`date_mismatch` 语义、零写该行）。
- **`--start/--end` 历史区间 / `--date` 单日（daily_k 模式）**：逐标的取新浪日 K
  （单票一次返回全历史），只按给定美股交易日闭区间过滤落库；回补行
  `pre_close`/`change_percent`/`quote_time` 恒 NULL（禁止用不复权相邻收盘硬算，
  杜绝拆股日假跌幅）。

日期与单位（详见 `docs/global-close-cli.md` 与 `docs/database-dictionary.md`）：
- `trade_date` = 美股（America/New_York）实际交易日 `yyyymmdd`，由上游自证
  （`f25`/日 K `d`），禁止用 A 股交易日或「A 股日 −1 自然日」推算；
  `collection_log.trade_date` 用同一美股交易日（区间回补记区间尾日）。
- 价格保留美元/点位原值（不复权、不换算人民币）；`volume` 股；`amount` 万美元
  （上游美元成交额 ÷10000，ADR 0006 万元单位、币种 USD）；指数行 `volume`/`amount`
  恒 NULL；0/缺失 → NULL，不落 0 冒充成交。

失败语义（ADR 0007 三态 + `partial_error`）：
- 逐标的失败不冒充成功：成功行照常落库、失败标的进 `partial_error`/`failures`；
- 全部无有效行 → `status='error'`（`date_mismatch` / `fetch_failed` /
  `upstream_unreachable` / `no_data_for_date` 等）；
- 上游正常无该交易日数据（区间内无行/无报价）→ `status='ok'` + `empty_kind=
  no_data_for_date`，台账 `status='empty'`、零业务行（非故障）；
- 有落库行且部分失败 → `status='ok'` + `partial_error`，台账 `status='ok'` 且
  detail 记明（`collection_log.status` 只有四值 ok/empty/error/planned_absent）。

请求纪律（常量见 `adapters/sina_overseas_adapter.py`，验证日期/条件与「待验证」
标在实现旁）：串行、相邻请求 ≥1 秒；单请求不重试；**连续 3 个连接级失败熔断停轮**
（保留已成功行、剩余标的记 `skipped_codes`、`aborted` 原因入响应与台账）；参数/
配置校验错误在发任何请求前直接拒绝（零请求、零写、零重试）。阈值是保守缺省
（Spec §4.5 / ADR 0038 §2），长期限流/TPS 未验证（待验证）。
"""

import logging
from datetime import datetime, timezone
from typing import Any, Sequence

from qstock_core.domain.errors import fetch_failure_kind
from qstock_core.domain.output import error as _error
from qstock_core.domain.overseas import OVERSEAS_ASSET_TYPES, OVERSEAS_CODES
from qstock_core.runtime.db import connect
from qstock_core.utils.dates import normalize_date, today_str
from .ledger import record_collection
from .repository import upsert_overseas_daily_rows

log = logging.getLogger(__name__)

TOOL = "fetch_overseas_daily"
SECTION = "overseas_daily"
SOURCE = "sina"

# 连续连接级失败熔断阈值：Spec §4.5 / ADR 0038 §2 保守缺省（2026-12-24 决策模板，
# 未经长期实测，待验证）；任意收到响应（含 HTTP/解析/数据校验失败）重置计数。
MAX_CONSECUTIVE_CONNECTION_FAILURES = 3

RETRY_ADVICE = (
    "新浪海外源为公开接口（无密钥）：连接级失败可稍后人工重跑（按业务键 upsert 幂等）；"
    "本命令串行、单请求不重试、不自动换源；连续 3 个连接级失败熔断停轮（保守缺省，"
    "待验证）；新浪长期限流/TPS 未验证"
)

COST_DISCLOSURE = (
    "缺省最新日：1 次批量报价 + 逐标的日 K 交叉核对（约 24 请求/轮）；历史回补："
    "逐标的日 K（单票一次全历史，约 23 请求/轮）；串行、相邻请求 ≥1 秒；"
    "连续 3 个连接级失败熔断停轮（保守缺省，待验证）；单轮探针样本不外推长期限流/TPS"
)


def normalize_overseas_codes(codes: Sequence[str] | str | None) -> list[str]:
    """规范代码并校验固定白名单；None → 全部 23 只（规范顺序）。"""
    if codes is None:
        return list(OVERSEAS_CODES)
    if isinstance(codes, str):
        raw: Sequence[str] = codes.split(",")
    else:
        raw = list(codes)
    seen: set[str] = set()
    out: list[str] = []
    unknown: list[str] = []
    for item in raw:
        code = str(item).strip().upper()
        if not code:
            continue
        if code not in OVERSEAS_ASSET_TYPES:
            unknown.append(code)
            continue
        if code not in seen:
            seen.add(code)
            out.append(code)
    if unknown:
        raise ValueError(
            f"非海外白名单代码: {', '.join(sorted(set(unknown)))}"
            f"（固定白名单 23 只: {', '.join(OVERSEAS_CODES)}）"
        )
    if not out:
        raise ValueError("海外代码列表为空（需要白名单子集；缺省为全部 23 只）")
    return out


def _resolve_mode(
    trade_date: str | None, start: str | None, end: str | None
) -> tuple[str, str | None, str | None]:
    """参数 → `(mode, range_start, range_end)`；非法组合抛 ValueError（零请求）。"""
    if trade_date is not None and (start is not None or end is not None):
        raise ValueError("--date 与 --start/--end 互斥（单日与区间二选一）")
    if (start is None) != (end is None):
        raise ValueError("--start 与 --end 必须成对给出（区间是闭区间）")
    if trade_date is not None:
        day = normalize_date(trade_date)
        return "daily_k", day, day
    if start is not None:
        assert end is not None
        first = normalize_date(start)
        last = normalize_date(end)
        if first > last:
            raise ValueError(f"--start {first} 晚于 --end {last}")
        return "daily_k", first, last
    return "quote", None, None


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _sanitize_row(
    row: dict, code: str, fetch_method: str
) -> dict | None:
    """按业务口径校验/规范化一行（无效返回 None，不伪造）。"""
    if not isinstance(row, dict):
        return None
    asset_type = OVERSEAS_ASSET_TYPES[code]
    trade_date = str(row.get("trade_date") or "").strip()
    if len(trade_date) != 8 or not trade_date.isdigit():
        return None
    try:
        datetime.strptime(trade_date, "%Y%m%d")
    except ValueError:
        return None
    open_ = _to_float(row.get("open"))
    high = _to_float(row.get("high"))
    low = _to_float(row.get("low"))
    close = _to_float(row.get("close"))
    if any(v is None or v <= 0 for v in (open_, high, low, close)):
        return None
    if asset_type == "index":
        volume = None
        amount = None
    else:
        raw_volume = _to_float(row.get("volume"))
        volume = (
            int(raw_volume)
            if raw_volume is not None and raw_volume > 0
            else None
        )
        raw_amount = _to_float(row.get("amount"))
        amount = (
            raw_amount
            if raw_amount is not None and raw_amount > 0
            else None
        )
    if fetch_method == "quote":
        quote_time = row.get("quote_time")
        if not isinstance(quote_time, datetime) or quote_time.tzinfo is None:
            return None
        pre_close = _to_float(row.get("pre_close"))
        if pre_close is not None and pre_close <= 0:
            pre_close = None
        change_percent = _to_float(row.get("change_percent"))
        quote_time_utc = quote_time.astimezone(timezone.utc)
    else:
        # 日 K 回补行必须 NULL（不采信/不传递上游之外的推算值）
        pre_close = None
        change_percent = None
        quote_time_utc = None
    return {
        "instrument_code": code,
        "asset_type": asset_type,
        "trade_date": trade_date,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "pre_close": pre_close,
        "change_percent": change_percent,
        "volume": volume,
        "amount": amount,
        "quote_time": quote_time_utc,
        "source": SOURCE,
        "fetch_method": fetch_method,
    }


def _failure_text(failures: list[dict]) -> str:
    return "; ".join(
        f"{item['code'] or 'quote'}: {item['error']}" for item in failures
    )


def _aggregate_error_kind(attempted: list[dict], failures: list[dict]) -> str:
    """聚合 error_kind（ADR 0007）：连接级优先 upstream_unreachable。"""
    if any(a.get("failure_kind") == "connection" for a in attempted):
        return "upstream_unreachable"
    kinds = {item.get("error_kind") for item in failures}
    if failures and kinds == {"date_mismatch"}:
        return "date_mismatch"
    if failures and kinds == {"no_data_for_date"}:
        return "no_data_for_date"
    return "fetch_failed"


def _ledger_date(
    mode: str,
    target_date: str | None,
    range_end: str | None,
    now: datetime,
) -> str:
    if mode == "quote":
        return target_date or today_str(now)
    return range_end or today_str(now)


def _finish(
    conn,
    *,
    params: dict,
    mode: str,
    selected: list[str],
    started: datetime,
    now: datetime,
    target_date: str | None,
    range_start: str | None,
    range_end: str | None,
    written: int,
    rows_ready: int,
    invalid_rows: int,
    requests: int,
    failures: list[dict],
    attempted: list[dict],
    no_data_codes: list[str],
    skipped_codes: list[str],
    aborted: str | None,
    protected_rows: int = 0,
) -> dict:
    partial = _failure_text(failures)
    if aborted:
        aborted_note = f"{aborted}；未请求 {len(skipped_codes)} 只"
        partial = f"{partial}; {aborted_note}" if partial else aborted_note
    base_detail = (
        f"mode={mode} target={target_date or (range_end or 'unknown')} "
        f"codes={len(selected)} requests={requests} rows={written} "
        f"rows_fetched={rows_ready} invalid_rows={invalid_rows} "
        f"failed={len(failures)} skipped={len(skipped_codes)}"
    )
    if mode == "quote":
        out_trade_date = target_date
    else:
        out_trade_date = range_start if range_start == range_end else None
    if written > 0:
        ledger_status = "ok"
        ledger_error_kind = None
        status = "ok"
        out_error_kind = None
    elif failures:
        ledger_status = "error"
        ledger_error_kind = _aggregate_error_kind(attempted, failures)
        status = "error"
        out_error_kind = ledger_error_kind
    elif rows_ready > 0 and protected_rows > 0:
        ledger_status = "ok"
        ledger_error_kind = None
        status = "ok"
        out_error_kind = None
    elif invalid_rows > 0:
        ledger_status = "error"
        ledger_error_kind = "fetch_failed"
        status = "error"
        out_error_kind = "fetch_failed"
    else:
        ledger_status = "empty"
        ledger_error_kind = "no_data_for_date"
        status = "ok"
        out_error_kind = None

    detail_parts = [base_detail]
    if partial:
        detail_parts.append(f"partial_error: {partial}")
    if no_data_codes:
        detail_parts.append(f"no_data_codes={','.join(no_data_codes)}")
    if protected_rows:
        detail_parts.append(f"protected_quote_rows={protected_rows}")
    if aborted:
        detail_parts.append(f"aborted: {abort_note_for_detail(aborted, skipped_codes)}")
    detail = "; ".join(detail_parts)

    record_collection(
        conn,
        trade_date=_ledger_date(mode, target_date, range_end, now),
        section=SECTION,
        status=ledger_status,
        source=SOURCE,
        rows=written,
        error_kind=ledger_error_kind,
        detail=detail,
        started_at=started,
    )

    out: dict[str, Any] = {
        "status": status,
        "tool": TOOL,
        "mode": mode,
        "params": params,
        "source": SOURCE,
        "codes": selected,
        "trade_date": out_trade_date,
        "range": (
            {"start": range_start, "end": range_end}
            if mode == "daily_k"
            else None
        ),
        "requests": requests,
        "rows": written,
        "rows_fetched": rows_ready,
        "invalid_rows": invalid_rows,
        "no_data_codes": no_data_codes[:50],
        "skipped_codes": skipped_codes[:50],
        "failures": failures[:50],
        "disclosure": COST_DISCLOSURE,
    }
    if protected_rows:
        out["protected_rows"] = protected_rows
    if partial:
        out["partial_error"] = partial
    if aborted:
        out["aborted"] = aborted
    if status == "error":
        out["error"] = partial or (
            "全部行无效（invalid_rows 见上）" if invalid_rows else "无有效行"
        )
        out["error_kind"] = out_error_kind
        if out_error_kind == "upstream_unreachable":
            out["retry_advice"] = RETRY_ADVICE
    elif ledger_status == "empty":
        out["empty_kind"] = "no_data_for_date"
        out["note"] = (
            "上游正常响应但目标美股交易日/区间无有效数据（非故障；"
            "未用 A 股日期或相邻收盘推算）"
        )
    return out


def abort_note_for_detail(aborted: str, skipped_codes: list[str]) -> str:
    if not skipped_codes:
        return aborted
    head = ",".join(skipped_codes[:10])
    more = f"...(+{len(skipped_codes) - 10})" if len(skipped_codes) > 10 else ""
    return f"{aborted}; skipped={len(skipped_codes)}({head}{more})"


def fetch_overseas_daily(
    *,
    codes: Sequence[str] | str | None = None,
    trade_date: str | None = None,
    start: str | None = None,
    end: str | None = None,
    adapter: Any = None,
    now: datetime | None = None,
) -> dict:
    """采海外收盘锚点并落 `overseas_daily`（语义见模块头注）。

    参数校验错误（非白名单代码/坏日期/互斥参数）在连库与发请求前以
    `error_kind='invalid_args'` 返回（零请求、零写、零重试）。
    `adapter` 为测试接缝（缺省 `SinaOverseasAdapter()`）；`now` 为时钟接缝
    （缺省当前 UTC，用于「已收盘」判断与 `f25` 年份参照由适配器 f3 解析）。
    写路径的 `ensure_schema` 由 CLI 入口显式执行。
    """
    tool = TOOL
    params: dict[str, Any] = {
        "codes": codes if not isinstance(codes, (list, tuple)) else list(codes),
        "date": trade_date,
        "start": start,
        "end": end,
    }
    try:
        selected = normalize_overseas_codes(codes)
        mode, range_start, range_end = _resolve_mode(trade_date, start, end)
    except ValueError as exc:
        return _error(
            tool, params, str(exc), error_kind="invalid_args", rows=0
        )

    if now is None:
        current = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        current = now.replace(tzinfo=timezone.utc)
    else:
        current = now.astimezone(timezone.utc)

    conn, err = connect()
    if err:
        return _error(tool, params, err)
    if adapter is None:
        from .adapters.sina_overseas_adapter import SinaOverseasAdapter

        adapter = SinaOverseasAdapter()
    source = getattr(adapter, "name", SOURCE)

    try:
        started = datetime.now(timezone.utc)
        requests = 0
        invalid_rows = 0
        faults: list[dict] = []
        attempted: list[dict] = []
        no_data_codes: list[str] = []
        skipped_codes: list[str] = []
        aborted: str | None = None
        consecutive_connection = 0
        rows_to_write: list[dict] = []
        target_date: str | None = None

        if mode == "quote":
            requests += 1
            try:
                quote_result = adapter.fetch_overseas_quotes(selected)
            except Exception as exc:  # noqa: BLE001 - 收敛为结构化错误
                kind = fetch_failure_kind(exc)
                faults.append({
                    "code": None,
                    "stage": "quote",
                    "error": str(exc)[:300],
                    "error_kind": (
                        "upstream_unreachable" if kind == "connection"
                        else "fetch_failed"
                    ),
                })
                attempted.append({
                    "source": source,
                    "attempts": 1,
                    "error": str(exc)[:300],
                    "failure_kind": kind,
                })
                return _finish(
                    conn, params=params, mode=mode, selected=selected,
                    started=started, now=current, target_date=None,
                    range_start=None, range_end=None, written=0,
                    rows_ready=0, invalid_rows=0, requests=requests,
                    failures=faults, attempted=attempted,
                    no_data_codes=no_data_codes, skipped_codes=skipped_codes,
                    aborted=None,
                )
            if not isinstance(quote_result, dict):
                quote_result = {}
            quote_rows: dict[str, dict] = {}
            for item in quote_result.get("rows") or []:
                if not isinstance(item, dict):
                    continue
                c = str(item.get("instrument_code") or "").strip().upper()
                if c in OVERSEAS_ASSET_TYPES and c not in quote_rows:
                    quote_rows[c] = item
            adapter_errors = quote_result.get("errors") or {}
            if not isinstance(adapter_errors, dict):
                adapter_errors = {}
            date_candidates = []
            for c, item in quote_rows.items():
                td = str(item.get("trade_date") or "")
                if len(td) == 8 and td.isdigit():
                    date_candidates.append(td)
            target_date = max(date_candidates) if date_candidates else None

            for idx, code in enumerate(selected):
                if aborted is not None:
                    skipped_codes.extend(selected[idx:])
                    break
                item = quote_rows.get(code)
                if item is None:
                    if code in adapter_errors:
                        faults.append({
                            "code": code,
                            "stage": "quote",
                            "error": str(adapter_errors[code])[:300],
                            "error_kind": "fetch_failed",
                        })
                        consecutive_connection = 0
                    else:
                        no_data_codes.append(code)
                        consecutive_connection = 0
                    continue
                td = str(item.get("trade_date") or "")
                if target_date is None or td != target_date:
                    faults.append({
                        "code": code,
                        "stage": "quote",
                        "error": (
                            f"报价日期 {td!r} 与目标美股交易日 "
                            f"{target_date!r} 不一致（date_mismatch）"
                        ),
                        "error_kind": "date_mismatch",
                    })
                    consecutive_connection = 0
                    continue
                quote_time = item.get("quote_time")
                if not isinstance(quote_time, datetime) or quote_time.tzinfo is None:
                    faults.append({
                        "code": code,
                        "stage": "quote",
                        "error": "报价时间缺失或非时区时间（date_mismatch）",
                        "error_kind": "date_mismatch",
                    })
                    consecutive_connection = 0
                    continue
                if quote_time.astimezone(timezone.utc) > current:
                    faults.append({
                        "code": code,
                        "stage": "quote",
                        "error": (
                            f"报价时间 {quote_time.astimezone(timezone.utc).isoformat()}"
                            " 晚于当前时刻，交易日尚未收盘（date_mismatch）"
                        ),
                        "error_kind": "date_mismatch",
                    })
                    consecutive_connection = 0
                    continue
                requests += 1
                try:
                    kres = adapter.fetch_overseas_daily_k(code)
                except Exception as exc:  # noqa: BLE001
                    kind = fetch_failure_kind(exc)
                    faults.append({
                        "code": code,
                        "stage": "daily_k",
                        "error": str(exc)[:300],
                        "error_kind": (
                            "upstream_unreachable" if kind == "connection"
                            else "fetch_failed"
                        ),
                    })
                    attempted.append({
                        "source": source,
                        "attempts": 1,
                        "error": str(exc)[:300],
                        "failure_kind": kind,
                    })
                    if kind == "connection":
                        consecutive_connection += 1
                        if consecutive_connection >= MAX_CONSECUTIVE_CONNECTION_FAILURES:
                            aborted = (
                                "连续 "
                                f"{consecutive_connection} 个连接级失败熔断停轮"
                                f"（于 {code}）"
                            )
                    else:
                        consecutive_connection = 0
                    continue
                consecutive_connection = 0
                if not isinstance(kres, dict):
                    kres = {}
                kinvalid = int(kres.get("invalid_rows") or 0)
                invalid_rows += kinvalid
                krows: dict[str, dict] = {}
                for kr in kres.get("rows") or []:
                    clean = _sanitize_row(kr, code, "daily_k")
                    if clean is None:
                        invalid_rows += 1
                        continue
                    krows[clean["trade_date"]] = clean
                if not krows:
                    if kinvalid > 0:
                        faults.append({
                            "code": code,
                            "stage": "daily_k",
                            "error": f"日K全部无效（invalid_rows={kinvalid}）",
                            "error_kind": "fetch_failed",
                        })
                    else:
                        faults.append({
                            "code": code,
                            "stage": "daily_k",
                            "error": "日K无有效行，无法完成日期交叉核对",
                            "error_kind": "no_data_for_date",
                        })
                    continue
                latest = max(krows)
                if latest != target_date:
                    faults.append({
                        "code": code,
                        "stage": "daily_k",
                        "error": (
                            f"日K最新日期 {latest} 与报价日期 {target_date} "
                            "不一致（date_mismatch）"
                        ),
                        "error_kind": "date_mismatch",
                    })
                    continue
                clean_quote = _sanitize_row(item, code, "quote")
                if clean_quote is None:
                    faults.append({
                        "code": code,
                        "stage": "quote",
                        "error": "报价行 OHLC/时间字段无效",
                        "error_kind": "fetch_failed",
                    })
                    continue
                clean_quote["trade_date"] = target_date
                rows_to_write.append(clean_quote)
        else:
            assert range_start is not None and range_end is not None
            for idx, code in enumerate(selected):
                if aborted is not None:
                    skipped_codes.extend(selected[idx:])
                    break
                requests += 1
                try:
                    kres = adapter.fetch_overseas_daily_k(code)
                except Exception as exc:  # noqa: BLE001
                    kind = fetch_failure_kind(exc)
                    faults.append({
                        "code": code,
                        "stage": "daily_k",
                        "error": str(exc)[:300],
                        "error_kind": (
                            "upstream_unreachable" if kind == "connection"
                            else "fetch_failed"
                        ),
                    })
                    attempted.append({
                        "source": source,
                        "attempts": 1,
                        "error": str(exc)[:300],
                        "failure_kind": kind,
                    })
                    if kind == "connection":
                        consecutive_connection += 1
                        if consecutive_connection >= MAX_CONSECUTIVE_CONNECTION_FAILURES:
                            aborted = (
                                "连续 "
                                f"{consecutive_connection} 个连接级失败熔断停轮"
                                f"（于 {code}）"
                            )
                    else:
                        consecutive_connection = 0
                    continue
                consecutive_connection = 0
                if not isinstance(kres, dict):
                    kres = {}
                kinvalid = int(kres.get("invalid_rows") or 0)
                invalid_rows += kinvalid
                filtered: list[dict] = []
                invalid_in_range = 0
                has_valid_any = False
                for kr in kres.get("rows") or []:
                    clean = _sanitize_row(kr, code, "daily_k")
                    if clean is None:
                        invalid_rows += 1
                        invalid_in_range += 1
                        continue
                    has_valid_any = True
                    if range_start <= clean["trade_date"] <= range_end:
                        filtered.append(clean)
                if filtered:
                    rows_to_write.extend(filtered)
                    continue
                if not has_valid_any and kinvalid > 0:
                    faults.append({
                        "code": code,
                        "stage": "daily_k",
                        "error": f"日K全部无效（invalid_rows={kinvalid}）",
                        "error_kind": "fetch_failed",
                    })
                elif invalid_in_range:
                    faults.append({
                        "code": code,
                        "stage": "daily_k",
                        "error": (
                            f"{range_start}..{range_end} 区间内日K行全部无效"
                            f"（invalid_rows={invalid_in_range}）"
                        ),
                        "error_kind": "fetch_failed",
                    })
                else:
                    no_data_codes.append(code)

        written = 0
        protected_rows = 0
        rows_ready = len(rows_to_write)
        if rows_to_write:
            try:
                written = upsert_overseas_daily_rows(conn, rows_to_write)
                protected_rows = max(0, rows_ready - written)
            except Exception as exc:  # noqa: BLE001 - 落库失败按抓取失败上报
                log.exception("overseas_daily upsert 失败")
                faults.append({
                    "code": None,
                    "stage": "write",
                    "error": f"{type(exc).__name__}: {exc}"[:300],
                    "error_kind": "fetch_failed",
                })
                written = 0
        return _finish(
            conn, params=params, mode=mode, selected=selected,
            started=started, now=current, target_date=target_date,
            range_start=range_start, range_end=range_end,
            written=written, rows_ready=rows_ready, invalid_rows=invalid_rows,
            requests=requests, failures=faults, attempted=attempted,
            no_data_codes=no_data_codes, skipped_codes=skipped_codes,
            aborted=aborted, protected_rows=protected_rows,
        )
    finally:
        conn.close()
