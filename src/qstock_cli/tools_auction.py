"""fetch 能力面核心：集合竞价快照落库 `auction_snapshot`（issue #328，Spec #309 簇 B 行 B1）。

`fetch_auction_snapshot` 由 CLI `qstock-scheduler auction-snapshot` 调用（本轮读面只 CLI；
**不加 MCP 工具**，固定 13 工具见 ADR 0022）。数据源唯一为同花顺官方 fuyao REST
`GET /api/a-share/auction/snapshot`（`X-api-key: HITHINK_FINANCE_API_KEY`），**只落
`stage=final`**（`live` 未定盘，不落库也不发请求）。

**日期轴 `trade_date` = 本地交易日历判定**（`qstock_core.utils.dates.is_trading_day`）；
响应 `data.timestamp` 是**响应组装时刻**、不是行情时间，响应里**没有任何日期字段**。
实测（2026-12-20 周日 14:00 CST，`stage=final&thscodes=600519.SH,000001.SZ`）上游在
**非交易日**仍返回 `code=0` + `data_status=final` + `auction_phase=closed` + 上一交易日
的 2 行 —— 不设本地日历门就会把旧竞价盖到非交易日的 `trade_date` 上，所以门必须在
发请求之前（`_auction_gate`）。

**不可回补语义与 `planned_absent` 定义（ADR 0025 同族，本轮先定义再写）**：
开盘集合竞价只在竞价时点可读，错过就是没有，事后任何上游都补不回来。因此

- `planned_absent`（第四态，`collection_log.status`）在这里指：**本轮未发起任何上游请求，
  且该轮按计划就没有可落库的快照**。两种情形：① 执行时刻所在上海自然日**不是交易日**
  （交易所无集合竞价）；② 是交易日但执行时刻**早于 09:25**（开盘集合竞价 09:15–09:25，
  09:25 集中撮合定盘，此前 `stage=final` 不可读）。两种情形都只落一行占位台账
  （`status='planned_absent'`、`section='auction_snapshot'`、`source='fuyao'`、`rows=0`、
  `error_kind=NULL`、`detail='planned_absent: <原因>'`），**不发请求、不落配置行、不计
  失败（退出码 0）**。消费方据此区分「计划缺席（本来就没有）」与 `empty`（跑了但上游
  返回空）/`error`（跑了但失败）。
- 台账 `collection_log` 记清「哪天跑过、哪天没跑」：跑过 = `ok`/`empty`/`error`，
  没跑 = `planned_absent`；**没有任何行** = 当天没跑过（错过的竞价补不回来）。
- `final` 实际可读时点（09:25 还是更晚）**待验证**；09:25 取交易所开盘集合竞价定盘时点。
  保守起见建议调度在 09:26–09:30 之间执行。

**范围三选一（显式，不设缺省）**：`codes`（显式代码列表，小范围采集/冒烟）、
`all_market=True`（读库内 `stock_list` 全量代码 → 按 `thscodes ≤100` 分批）或
`pool=True`（当日采集池，定义见 `auction_pool.compute_auction_pool`）。

**采集池（issue #340，Spec #309 簇 B 行 B1 续）**：池 = 当日 `zt_pool` 三池 ∪
当日成交额前 75（`stock_daily_qfq`，**不含指数**——2026-12-21 探针实测
`auction/snapshot` 对指数代码返回 `3001 Target not found`）。池定义只写一份
（`auction_pool.compute_auction_pool`），`close` 的 `auction_snapshot` 段（每日批）
与本命令 `--pool` 共用；`--codes` / `--all-market` 既有语义不变。**缺源策略**：
按已有源建池照落，漏了哪些源进 `pool.missing_sources` 与台账 `detail` 披露；
**只有全源无池**才落 error（竞价快照不可回补，能落一点是一点，零请求零落行）。

**请求数上界与限速纪律**：官方 `thscodes` ≤100 个 token（**去重前校验**），
`AUCTION_BATCH_MAX = 100`；全市场 5,500+ 代码 → **≥55 请求/轮**（5,500/100 = 55，
6,000/100 = 60）、串行单线程、相邻批 ≥0.5 秒（`FuyaoRestClient` 内核）；
#327 实测单请求耗时 2–10 s（`docs/research/2026-12-20-fuyao-rate-limit-probe.md`）→
一轮 **10 分钟量级**（55 × (0.5 + 2~10) s ≈ 2.3–9.6 分钟，不含退避）。秒级窗口与日额度
**仍待验证**（官方只写机制、一个数值都不公布）；`daily_limited`/`2003`/`1xxx`/`2xxx`
立即致命不重试，**任何批次失败即停整轮**（不再发后续请求）。

**历史回填不在本函数内**：上游只按当时取，没有历史端点，`--date` 之类改期参数不接；
`trade_date` 入参只把日期轴显式钉死（`close` 段传请求日；缺省取本地交易日历
判定值），不改变「不可回补」语义。
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

from qstock_core.domain.errors import fetch_failure_kind
from qstock_core.domain.output import error as _error
from qstock_core.runtime.db import connect
from qstock_core.runtime.fallback import aggregate_error_kind
from qstock_core.utils.dates import is_trading_day, normalize_date, today_str
from .ledger import record_collection, summarize_attempted
from .repository import upsert_auction_snapshot

log = logging.getLogger(__name__)

SECTION = "auction_snapshot"
STAGE_FINAL = "final"

# 开盘集合竞价 09:15–09:25（东八区），09:25 集中撮合定盘 → 此后 `stage=final` 才「应当」
# 可读。取 09:25 作为本地时点门；`final` 的实际可读时点未实测（待验证）。
AUCTION_FINAL_READY = (9, 25)

_TZ8 = timezone(timedelta(hours=8))

# 竞价快照重试建议（同 hot_pool 口径）：rate_limited 已由适配器按有界退避处理完，
# daily_limited 为今日额度上限——再重试无用，故给人工建议。
_AUCTION_RETRY_ADVICE = (
    "同花顺官方 fuyao REST：连接级失败可稍后人工重跑（竞价为时点数据，错过即无）；"
    "限流（HTTP 429 + code=4001）rate_limited 需降频，daily_limited 为今日额度已上限、"
    "重试无用、等次日采集窗口；可用 qstock-scheduler limitpool --probe 探测接口与 Key 状态"
)


def _local_now() -> datetime:
    """本地此刻（东八区）；测试注入接缝（不读墙钟）。"""
    return datetime.now(_TZ8)


def _auction_gate(
    now: datetime | None = None, trade_date: str | None = None
) -> tuple[str, str | None]:
    """时点门：→ `(trade_date yyyymmdd, 计划缺席原因或 None)`。

    原因非 None 表示本轮按 `planned_absent` 处理（不发任何上游请求）。判据见模块头注。
    `trade_date` 给定时以它为日期轴（`close` 段传请求日）；缺省取本地交易日历判定的
    当日。日期轴为「当日」时叠加 09:25 定盘点门；其它日期只判交易日历（历史日期的
    防线在 `tools_board.REALTIME_SECTIONS`，这里不重复）。
    """
    current = (now if now is not None else _local_now()).astimezone(_TZ8)
    today = today_str(current)
    effective = trade_date or today
    if not is_trading_day(effective):
        return effective, f"非交易日（{effective}）无开盘集合竞价，本轮不采集、不发请求"
    hour, minute = AUCTION_FINAL_READY
    if effective == today and (current.hour, current.minute) < (hour, minute):
        return effective, (
            f"交易日 {effective} 尚未定盘（{hour:02d}:{minute:02d} 前，开盘集合竞价未撮合），"
            "stage=final 不可读，本轮不采集、不发请求"
        )
    return effective, None


def _parse_codes(codes: Sequence[str]) -> list[str]:
    """显式代码列表 → 去空白后的 token 列表（保持入参顺序，不做任何隐式改写）。

    接受 6 位纯代码（`600519`）或 `thscode`（`600519.SH`）；空值/非法/重复 → ValueError
    （消息带 `codes`）。校验在连库与发请求之前（`fetch_auction_snapshot`）。
    """
    tokens: list[str] = []
    seen: set[str] = set()
    for raw in codes:
        token = str(raw or "").strip()
        if not token:
            raise ValueError(f"codes 含空值：{list(codes)!r}")
        if token in seen:
            raise ValueError(f"codes 含重复代码：{token!r}")
        seen.add(token)
        tokens.append(token)
    if not tokens:
        raise ValueError("codes 为空：至少给一个代码（或改用 --all-market）")
    return tokens


def _to_thscode(token: str) -> str:
    """token（6 位纯代码或 thscode）→ `600519.SH`；非法 → ValueError（消息带 `codes`）。"""
    from .adapters.fuyao_adapter import (
        normalize_auction_thscode,
        stock_thscode,
    )
    from qstock_core.domain.errors import FetchError

    if "." in token:
        norm = normalize_auction_thscode(token)
        if norm is None:
            raise ValueError(f"codes 非法 thscode：{token!r}（需 `<6 位数字>.<SH|SZ|BJ>`）")
        return norm
    code = token.strip()
    if len(code) != 6 or not code.isdigit():
        raise ValueError(f"codes 非法代码：{token!r}（6 位数字或 thscode，如 600519 / 600519.SH）")
    try:
        return stock_thscode(code)
    except FetchError as exc:
        raise ValueError(f"codes 无法映射为 thscode：{token!r}（{exc}）") from exc


def _normalise_codes(codes: Sequence[str]) -> list[str]:
    """显式代码列表 → 有序、去重校验后的 thscode 列表（重码按规范化后判）。"""
    tokens = _parse_codes(codes)
    thscodes: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        thscode = _to_thscode(token)
        if thscode in seen:
            raise ValueError(f"codes 含重复代码：{token!r}（规范形 {thscode}）")
        seen.add(thscode)
        thscodes.append(thscode)
    return thscodes


def _stock_list_thscodes(conn) -> tuple[list[str], int]:
    """库内 `stock_list` 全量代码 → `(thscode 有序列表, 跳过计数)`（本地库，零上游请求）。

    非 A 股代码（如沪 B `900xxx`）映射不到 thscode 时跳过并计数（不伪造、不猜）。
    读库失败不吞异常（调用方按结构化错误返回）。
    """
    from .adapters.fuyao_adapter import stock_thscode
    from qstock_core.domain.errors import FetchError

    with conn.cursor() as cur:
        cur.execute("SELECT stock_code FROM stock_list ORDER BY stock_code")
        codes = [row[0] for row in cur.fetchall()]
    thscodes: list[str] = []
    seen: set[str] = set()
    skipped = 0
    for code in codes:
        try:
            thscode = stock_thscode(code)
        except FetchError:
            skipped += 1
            continue
        if thscode in seen:
            continue
        seen.add(thscode)
        thscodes.append(thscode)
    return thscodes, skipped


def _chunks(items: list[str], size: int) -> list[list[str]]:
    return [items[i:i + size] for i in range(0, len(items), size)]


def fetch_auction_snapshot(
    *,
    codes: Sequence[str] | None = None,
    all_market: bool = False,
    pool: bool = False,
    adapter: Any = None,
    now: datetime | None = None,
    trade_date: str | None = None,
) -> dict:
    """采集集合竞价 `stage=final` 快照并落 `auction_snapshot`（语义见模块头注）。

    范围必须且只能给一种：`codes`（显式代码列表）、`all_market=True`（读库内
    `stock_list` 全市场 → 按 100 token 分批）或 `pool=True`（当日采集池，
    `auction_pool.compute_auction_pool`）。`adapter` 是测试接缝（缺省
    `FuyaoAdapter()`）；`now` 是时点门接缝（缺省本地此刻）；`trade_date` 给定时
    钉死日期轴（`close` 段的 `auction_snapshot` 段传请求日），缺省取本地交易日历
    判定值。返回结构化 dict，不向调用方抛异常。
    """
    from .adapters.fuyao_adapter import AUCTION_BATCH_MAX, FuyaoAdapter
    from .auction_pool import AUCTION_POOL_SOURCES, compute_auction_pool

    tool = "fetch_auction_snapshot"
    params = {
        "codes": list(codes) if codes is not None else None,
        "all_market": bool(all_market),
        "pool": bool(pool),
        "stage": STAGE_FINAL,
    }
    if sum((codes is not None, bool(all_market), bool(pool))) != 1:
        return _error(
            tool, params,
            "范围必须且只能给一种：显式代码列表（--codes）、全市场（--all-market）"
            "或采集池（--pool）",
        )
    if trade_date is not None:
        try:
            trade_date = normalize_date(trade_date)
        except ValueError as exc:
            return _error(tool, params, str(exc))
    thscodes: list[str] = []
    if codes is not None:
        try:
            thscodes = _normalise_codes(codes)
        except ValueError as exc:
            return _error(tool, params, str(exc))
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    if adapter is None:
        adapter = FuyaoAdapter()
    source = getattr(adapter, "name", "fuyao")
    try:
        started = datetime.now(timezone.utc)
        trade_date, absent_reason = _auction_gate(now, trade_date)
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
                "stage": STAGE_FINAL,
                "rows": 0,
                "planned_absent_reason": absent_reason,
                "note": "计划缺席（无竞价时点）：不发请求、不落行，仅落占位台账",
            }
        skipped_invalid = 0
        pool_block: dict | None = None
        pool_missing: dict[str, str] = {}
        composition_text = ""
        if pool:
            pool_info = compute_auction_pool(conn, trade_date)
            thscodes = [item["thscode"] for item in pool_info["codes"]]
            pool_missing = dict(pool_info["missing_sources"])
            composition_text = ",".join(
                f"{label}={pool_info['composition'][label]}"
                for label in AUCTION_POOL_SOURCES
            )
            pool_block = {
                "size": pool_info["union_size"],
                "composition": pool_info["composition"],
                "missing_sources": pool_missing,
                "unmapped": pool_info["unmapped"],
                "disclosure": pool_info["disclosure"],
            }
            if not thscodes:
                # 全源无池才落 error（缺源按已有源建池照落）：零请求、零业务行
                detail = (
                    f"pool=0({composition_text}); missing_sources="
                    f"{','.join(pool_missing) or '-'}; 全源无池 → 零请求零写行"
                )
                record_collection(
                    conn,
                    trade_date=trade_date,
                    section=SECTION,
                    status="error",
                    source=source,
                    rows=0,
                    error_kind="fetch_failed",
                    detail=detail,
                    started_at=started,
                )
                return {
                    "status": "error",
                    "tool": tool,
                    "params": params,
                    "trade_date": trade_date,
                    "source": source,
                    "stage": STAGE_FINAL,
                    "rows": 0,
                    "error": (
                        "竞价采集池全源为空（zt_pool 三池与成交额前 75 当日均无行）："
                        "先跑 close 的 zt_pool 段 / morning 的 stock_daily_qfq，或改用 --codes"
                    ),
                    "error_kind": "fetch_failed",
                    "pool": pool_block,
                }
        if all_market:
            thscodes, skipped_invalid = _stock_list_thscodes(conn)
            if not thscodes:
                return _error(
                    tool, params,
                    "全市场范围需要库内 stock_list 有 A 股代码，但当前为空"
                    f"（跳过非法 {skipped_invalid} 个）：先跑 qstock-scheduler init /"
                    " stock-list 初始化清单",
                )
        batches = _chunks(thscodes, AUCTION_BATCH_MAX)
        total_batches = len(batches)
        succeeded: list[int] = []
        attempted: list[dict] = []
        meta: dict | None = None
        failure: str | None = None
        stopped_at: int | None = None
        anomalies = 0
        for index, batch in enumerate(batches, start=1):
            try:
                result = adapter.fetch_auction_snapshot(batch, stage=STAGE_FINAL)
            except Exception as e:  # noqa: BLE001 - 任何批次失败即停整轮（保守停手）
                kind = fetch_failure_kind(e)
                failure = f"batch#{index}/{total_batches}: {source}:{kind}:{e}"
                stopped_at = index
                attempted.append({
                    "source": source,
                    "attempts": 1,
                    "error": str(e),
                    "failure_kind": kind,
                })
                log.warning(
                    "集合竞价快照批 #%d/%d 失败（%s），停整轮不再发后续请求：%s",
                    index, total_batches, kind, e,
                )
                break
            rows = result.get("rows")
            written = upsert_auction_snapshot(conn, trade_date, rows, source)
            succeeded.append(written)
            if meta is None and isinstance(result.get("meta"), dict):
                meta = dict(result["meta"])
            anomalies += int((result.get("meta") or {}).get("volume_unit_anomalies") or 0)
        total_rows = sum(succeeded)
        meta = meta or {}
        response = {
            "auction_phase": meta.get("auction_phase"),
            "data_status": meta.get("data_status"),
            "total": meta.get("total"),
            "timestamp": meta.get("timestamp"),
        }
        detail = (
            f"stage={STAGE_FINAL} batches={len(succeeded)}/{total_batches} "
            f"rows={total_rows} codes={len(thscodes)} "
            f"data_status={response['data_status']} "
            f"auction_phase={response['auction_phase']}"
        )
        if skipped_invalid:
            detail = f"{detail} skipped_invalid={skipped_invalid}"
        if anomalies:
            detail = f"{detail} volume_unit_anomalies={anomalies}"
        if pool_block is not None:
            detail = f"{detail} pool={pool_block['size']}({composition_text})"
            if pool_missing:
                detail = f"{detail} missing_sources={','.join(pool_missing)}"
        base = {
            "tool": tool,
            "params": params,
            "trade_date": trade_date,
            "source": source,
            "stage": STAGE_FINAL,
            "rows": total_rows,
            "volume_unit_anomalies": anomalies,
            "codes": {
                "requested": len(thscodes),
                "skipped_invalid": skipped_invalid,
            },
            "batches": {
                "total": total_batches,
                "ok": len(succeeded),
                "stopped_at": stopped_at,
            },
            "response": response,
        }
        if pool_block is not None:
            base["pool"] = pool_block
        if not succeeded:
            kind = aggregate_error_kind(attempted)
            entry: dict[str, Any] = {
                "status": "error",
                **base,
                "error": failure or "未知错误",
                "error_kind": kind,
                "attempted_sources": attempted,
            }
            if kind == "upstream_unreachable":
                entry["retry_advice"] = _AUCTION_RETRY_ADVICE
            record_collection(
                conn,
                trade_date=trade_date,
                section=SECTION,
                status="error",
                source=source,
                error_kind=kind,
                detail=summarize_attempted(attempted),
                started_at=started,
            )
            return entry
        if failure is not None:
            detail = f"{detail}; partial_error: {failure}"
        empty = total_rows == 0
        record_collection(
            conn,
            trade_date=trade_date,
            section=SECTION,
            status="empty" if empty else "ok",
            source=source,
            rows=total_rows,
            error_kind="no_data_for_date" if empty else None,
            detail=detail,
            started_at=started,
        )
        out: dict[str, Any] = {
            "status": "ok",
            **base,
        }
        if failure is not None:
            out["partial_error"] = failure
        if empty:
            out["empty_kind"] = "no_data_for_date"
            out["note"] = "上游正常响应但本轮无竞价行（该批无数据，语义正常而非失败）"
        return out
    finally:
        conn.close()
