"""个股公告列表落库核心：同花顺官方 fuyao 重点池增量采集 `stock_notice`（issue #329）。

`fetch_stock_notice` 由 CLI `qstock-scheduler stock-notice [--date D] [--limit N]` 调用
（本轮**不加 MCP 工具**，ADR 0022 固定工具数 → 只 CLI 可查）。数据源唯一为同花顺官方
fuyao REST `GET /api/news/notice/list`（`X-api-key: HITHINK_FINANCE_API_KEY`；上游形状
见 `adapters/fuyao_adapter.py` 模块头注「个股公告列表」，2026-12-20 探针实测）：
**只落公告列表元数据 + 原文链接**，`notice/detail` 的 `summary.items[]` 与
`monthly_report_interpretation...` 是上游生成解读（O4）→ **不请求、不落库**（D5 已拍）；
不做公告全文 NLP / 事件抽取 / 公告→事件库映射。

重点池（写死并披露，Spec #309 D3 拍板）：当日 `zt_pool`（三池 zt/dt/zb）∪ 当日
`hot_pool` 快照 ∪ 当日 `lhb_basic` ∪ **当日成交额前 75**（`stock_daily_qfq` 单日
`amount` 降序，沿用 daily-review #294「成交额前 75」口径，走共享只读
`select_amount_rank`；**`stock_daily_raw` 未参与**——票面写的「`stock_daily_qfq` /
`stock_daily_raw` 当日 `amount` 降序」按「与 daily-review #294 同一口径」收敛为只读
`stock_daily_qfq` 一张表，raw 是内部事实、不形成公共排行口径）。**池外公司的公告本表没有**——`thscode` 是必填入参，按票查询，
全市场 5,500 只 = 5,500 请求/日不可行，所以不做全市场公告。每次运行按 `pool_date`
整日替换 `stock_notice_pool` 快照落**完整定义**的 code 列表（`sources` 标签 + 成交额
名次），让「为什么只采这些」可复算可查；`--limit` 只截断本轮**实际请求**的票数（按
`stock_code` 升序取前 N），不改池定义、并在输出与台账披露 `partial_run`。

游标与增量（`stock_notice_cursor`，每票一行，设计见 `sql/032_stock_notice.sql`）：
上游响应**没有逐条 `ctime`**——`ctime` 只是分页入参，`data.next_ctime` 是「向下翻更早
一页」的入参（2026-12-20 探针）。故增量水位取「该票已见最新公告的 `time`」：
`watermark_ts` = 已落库 `publish_ts` 的最大值（epoch 秒**原值浮点，不取整**——取整会把
同一秒内的新公告误判为已知）。规则：

- **无游标（`watermark_ts IS NULL`，该票首次采集）不许全量重翻**：只取第 1 页（最新
  `limit=100` 条），不深翻历史（上游翻页深度文档未写，省市请求数）；
- **有游标**：从最新第 1 页起，只写 `publish_ts > watermark` 的新公告；一旦本页出现
  `publish_ts <= watermark` 的已知公告即停（`reached_watermark`）——正常增量只 1 次
  请求/票；若整页都是更新公告则用上一响应的 `next_ctime` 翻下一页，最多
  `NOTICE_MAX_PAGES_PER_CODE` 页（撞上限披露 `truncated`，不静默截断）。

`total` 是参考值（实测同票随 `ctime` 变 919→914）→ **不用于任何计数或分页**。

失败语义（ADR 0007 三态 + 熔断）：逐票独立成败，成功票照常写行并推进游标，失败票入
`partial_error`（不写游标、不在本票内重试）；全票失败才 error。`FuyaoDailyLimitError`
（今日额度已上限，官方「停止自动重试」）与 `FuyaoConfigError`（缺 Key / 上游 `2003`）
**立即停轮**不再发后续请求；连续 `CONSECUTIVE_CONNECTION_FAILURE_LIMIT` 只票连接级
失败即熔断停轮（与 zt_pool 区间回补的熔断同族，两侧都披露 `aborted`）。中途失败的票
已写入的行保留、游标不前进（下轮幂等重取）。

台账 section `stock_notice`（`collection_log.trade_date` 记 `pool_date`）：`rows > 0`
为 ok、零新行为 empty + `no_data_for_date`、失败为 error；`detail` 记池大小与组成、
请求数、新写入行数、`partial_error` / `aborted` / `partial_run` 与覆盖边界。
"""

from datetime import datetime, timezone
from typing import Any

from qstock_core.domain.codes import market_of, normalize_stock_code
from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.domain.output import error as _error
from qstock_core.read_model.repository import select_amount_rank
from qstock_core.runtime.db import connect
from qstock_core.runtime.fallback import aggregate_error_kind
from qstock_core.runtime.fuyao import FuyaoConfigError, FuyaoDailyLimitError
from qstock_core.utils.dates import normalize_date, today_str
from .ledger import record_collection
from .repository import (
    load_stock_notice_cursors,
    replace_stock_notice_pool_day,
    upsert_stock_notice_cursor,
    upsert_stock_notice_rows,
)

# 重点池来源标签（固定顺序；`stock_notice_pool.sources` 逗号分隔即按此序）
POOL_SOURCES = ("zt_pool", "hot_pool", "lhb_basic", "amount_top75")
# zt_pool 三池（涨停/跌停/炸板）：Spec #309 D3「当日 zt_pool（三池）」
ZT_POOL_TYPES = ("zt", "dt", "zb")
# 最后一源「当日成交额前 75」——沿用 daily-review #294 §四「成交额前 75」口径
AMOUNT_TOP_N = 75
# 台账 section（= 表名语义）
STOCK_NOTICE_SECTION = "stock_notice"
# 有游标时的单票翻页上限：防「一整年没采、上游每页都全新」把请求数放大到不可控；
# 撞上限披露 `truncated=True`，不静默截断（正常增量只 1 页）。
NOTICE_MAX_PAGES_PER_CODE = 3
# 连续多少只票连接级失败即熔断停轮（与 zt_pool 区间回补的熔断同族）
CONSECUTIVE_CONNECTION_FAILURE_LIMIT = 3

_POOL_DISCLOSURE = (
    "重点池 = 当日 zt_pool 三池 ∪ 当日 hot_pool 快照 ∪ 当日 lhb_basic ∪ 当日成交额前 75"
    "（stock_daily_qfq amount 降序，沿用 daily-review #294）；上游按票查询 thscode 必填 →"
    "**池外公司的公告本表没有**，不做全市场公告（5,500 请求/日不可行）"
)

_NOTICE_RETRY_ADVICE = (
    "同花顺官方 fuyao REST：连接级失败可稍后人工重跑（已写入的行保留、游标未前进，"
    "重跑幂等重取）；限流（HTTP 429 + code=4001）rate_limited 需降频，daily_limited "
    "为今日额度已上限、重试无用、等次日采集窗口；可用 qstock-scheduler limitpool "
    "--probe 探测接口与 Key 状态"
)

def _code_to_thscode(stock_code: str) -> str:
    """6 位 `stock_code` → 上游查询入参 `thscode`（`600519.SH`）。

    北交所旧码先经 `normalize_stock_code` 归一到 920 新码；无法识别市场（如 900xxx
    沪 B 股）→ `FetchError`（调用方跳过并计入 `unmapped`，不伪造交易所后缀）。
    """
    code = normalize_stock_code(str(stock_code or "").strip())
    return f"{code}.{market_of(code).upper()}"


def compute_notice_pool(conn, pool_date: str) -> dict:
    """重点池并集（**纯读**四个源，不写库）+ 组成披露。

    返回 `{"pool_date", "codes": [{stock_code, thscode, sources, amount_rank}],
    "composition": {来源: 该源唯一 code 数}, "union_size", "unmapped",
    "disclosure"}`；`codes` 按 `stock_code` 升序（确定性顺序 → `--limit` 截断可复现）。
    无法映射 `thscode` 的 code 跳过并列进 `unmapped`（不伪造）。四源口径见
    `_SOURCE_NOTES`；`amount_top75` 走共享只读 `select_amount_rank`（daily-review #294
    同一排序：`stock_daily_qfq` 当日 `amount` 降序、同额 `stock_code` 升序决胜、
    `amount IS NULL` 剔除；**`stock_daily_raw` 未参与**）。
    """
    sources_by_code: dict[str, list[str]] = {}
    composition: dict[str, int] = {}
    unmapped: set[str] = set()

    def _collect(codes: list[str], label: str) -> None:
        unique = sorted({str(code) for code in codes if code})
        composition[label] = len(unique)
        for code in unique:
            try:
                _code_to_thscode(code)
            except FetchError:
                unmapped.add(code)
                continue
            sources_by_code.setdefault(code, []).append(label)

    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT stock_code FROM zt_pool"
            " WHERE trade_date = %s AND pool_type = ANY(%s)",
            (pool_date, list(ZT_POOL_TYPES)),
        )
        _collect([row[0] for row in cur.fetchall()], "zt_pool")
        cur.execute(
            "SELECT DISTINCT stock_code FROM hot_pool WHERE snap_date = %s",
            (pool_date,),
        )
        _collect([row[0] for row in cur.fetchall()], "hot_pool")
        cur.execute(
            "SELECT DISTINCT stock_code FROM lhb_basic WHERE trade_date = %s",
            (pool_date,),
        )
        _collect([row[0] for row in cur.fetchall()], "lhb_basic")
    amount_rows = select_amount_rank(conn, pool_date, AMOUNT_TOP_N)
    amount_rank_by_code = {
        str(row["stock_code"]): index
        for index, row in enumerate(amount_rows, start=1)
    }
    _collect(list(amount_rank_by_code), "amount_top75")

    codes = [
        {
            "stock_code": code,
            "thscode": _code_to_thscode(code),
            "sources": [label for label in POOL_SOURCES if label in sources_by_code[code]],
            "amount_rank": amount_rank_by_code.get(code),
        }
        for code in sorted(sources_by_code)
    ]
    return {
        "pool_date": pool_date,
        "codes": codes,
        "composition": {label: composition.get(label, 0) for label in POOL_SOURCES},
        "union_size": len(codes),
        "unmapped": sorted(unmapped),
        "disclosure": _POOL_DISCLOSURE,
    }


def fetch_stock_notice(
    pool_date: str | None = None,
    limit: int | None = None,
    adapter: Any = None,
) -> dict:
    """抓取重点池个股公告并增量落 `stock_notice`（语义见模块头注）。

    `pool_date` 缺省 = 执行时刻的上海自然日（`today_str()`，也是四源池的日期轴）；
    显式传入只接受 yyyymmdd / yyyy-mm-dd 并规范化（受控补采/测试）。`limit` 缺省
    None = 池内全票；给正整数 = 只请求池内按 `stock_code` 升序前 N 只（显式截断，
    池快照仍按完整定义落，输出/台账披露 `partial_run`）。`adapter` 为测试接缝
    （缺省 `FuyaoAdapter()`）。返回结构化 dict，不向调用方抛异常。
    """
    from .adapters.fuyao_adapter import NOTICE_PAGE_LIMIT, FuyaoAdapter

    tool = "fetch_stock_notice"
    params = {"pool_date": pool_date, "limit": limit}
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0
    ):
        return _error(
            tool, params, f"limit 必须为正整数（截断本轮实际请求的票数）: {limit!r}"
        )
    if pool_date is None:
        effective = today_str()
        origin = "today"
    else:
        try:
            effective = normalize_date(pool_date)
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
        pool = compute_notice_pool(conn, effective)
        replace_stock_notice_pool_day(conn, effective, pool["codes"])
        size = pool["union_size"]
        selected = pool["codes"] if limit is None else pool["codes"][:limit]
        partial_run = len(selected) < size
        composition = pool["composition"]
        composition_text = ",".join(
            f"{label}={composition[label]}" for label in POOL_SOURCES
        )
        pool_block = {
            "size": size,
            "composition": composition,
            "requested": 0,
            "partial_run": partial_run,
            "unmapped": pool["unmapped"],
            "disclosure": pool["disclosure"],
        }
        if not selected:
            detail = (
                f"pool={size}({composition_text}); codes=0; requests=0;"
                " 重点池为空（当日 zt_pool/hot_pool/lhb_basic/stock_daily_qfq 无行或未采集）"
                " → 零请求零写行"
            )
            record_collection(
                conn,
                trade_date=effective,
                section=STOCK_NOTICE_SECTION,
                status="empty",
                source=source,
                rows=0,
                error_kind="no_data_for_date",
                detail=detail,
                started_at=started,
            )
            return {
                "status": "ok",
                "tool": tool,
                "params": params,
                "pool_date": effective,
                "pool_date_origin": origin,
                "source": source,
                "requests": 0,
                "rows": 0,
                "pool": pool_block,
                "codes": [],
                "empty_kind": "no_data_for_date",
                "note": (
                    "重点池为空（当日 zt_pool/hot_pool/lhb_basic/stock_daily_qfq 无行或未采集）"
                    " → 零请求、零写行；empty 非失败"
                ),
            }

        cursors = load_stock_notice_cursors(
            conn, [item["thscode"] for item in selected]
        )
        code_results: list[dict] = []
        attempted: list[dict] = []
        failed: dict[str, str] = {}
        skipped: list[str] = []
        aborted = False
        abort_reason: str | None = None
        consecutive_connection_failures = 0
        requested = 0
        total_rows = 0
        for item in selected:
            stock_code = item["stock_code"]
            thscode = item["thscode"]
            if aborted:
                skipped.append(stock_code)
                continue
            cursor = cursors.get(thscode) or {}
            watermark = cursor.get("watermark_ts")
            first_capture = watermark is None
            ctime = None
            pages = 0
            code_requests = 0
            fetched = 0
            new_rows = 0
            stop_reason = None
            truncated = False
            new_watermark = watermark
            last_next_ctime = cursor.get("last_ctime")
            try:
                while True:
                    # 先计请求次数再发请求：失败票的那次尝试同样算本轮请求数
                    code_requests += 1
                    requested += 1
                    response = adapter.fetch_notice_list(
                        thscode, ctime=ctime, limit=NOTICE_PAGE_LIMIT
                    )
                    pages += 1
                    rows = list(response.get("items") or [])
                    fetched += len(rows)
                    last_next_ctime = response.get("next_ctime")
                    if not rows:
                        stop_reason = "no_items"
                        break
                    if watermark is None:
                        to_write = rows  # 首次采集（无游标）：本页全部落库
                    else:
                        to_write = [
                            row for row in rows
                            if row.get("publish_ts") is None
                            or row["publish_ts"] > watermark
                        ]
                    if to_write:
                        new_rows += upsert_stock_notice_rows(
                            conn, to_write, source=source
                        )
                    page_ts = [
                        row["publish_ts"] for row in rows
                        if row.get("publish_ts") is not None
                    ]
                    if page_ts:
                        page_max = max(page_ts)
                        # 水位逐页单调抬升（不能只跟旧 watermark 比，否则翻到第 2 页
                        # 的旧公告会把本页抬起来的新水位覆盖回去）
                        new_watermark = (
                            page_max if new_watermark is None
                            else max(new_watermark, page_max)
                        )
                    if first_capture:
                        # 无游标不深翻历史：只取最新一页即止
                        stop_reason = "first_capture_one_page"
                        break
                    if any(ts <= watermark for ts in page_ts):
                        stop_reason = "reached_watermark"
                        break
                    if not last_next_ctime:
                        stop_reason = "no_next_ctime"
                        break
                    if pages >= NOTICE_MAX_PAGES_PER_CODE:
                        truncated = True
                        stop_reason = "page_cap"
                        break
                    ctime = last_next_ctime
            except Exception as e:  # noqa: BLE001 - 单票失败不拖累其余票（同 hot_pool 口径）
                kind = fetch_failure_kind(e)
                failed[thscode] = str(e)
                attempted.append({
                    "source": source,
                    "attempts": 1,
                    "error": str(e),
                    "failure_kind": kind,
                })
                code_results.append({
                    "stock_code": stock_code,
                    "thscode": thscode,
                    "status": "error",
                    "requests": code_requests,
                    "error": str(e),
                    "failure_kind": kind,
                })
                if isinstance(e, FuyaoDailyLimitError):
                    aborted, abort_reason = True, "daily_limited"
                elif isinstance(e, FuyaoConfigError):
                    aborted, abort_reason = True, "config_error"
                elif kind == "connection":
                    consecutive_connection_failures += 1
                    if (
                        consecutive_connection_failures
                        >= CONSECUTIVE_CONNECTION_FAILURE_LIMIT
                    ):
                        aborted, abort_reason = True, "consecutive_connection_failures"
                continue
            consecutive_connection_failures = 0
            total_rows += new_rows
            upsert_stock_notice_cursor(
                conn,
                thscode,
                watermark_ts=new_watermark,
                last_ctime=last_next_ctime,
                last_status="ok",
                last_rows=new_rows,
            )
            code_results.append({
                "stock_code": stock_code,
                "thscode": thscode,
                "status": "ok",
                "requests": code_requests,
                "pages": pages,
                "fetched": fetched,
                "new_rows": new_rows,
                "stop_reason": stop_reason,
                "truncated": truncated,
                "watermark_ts": new_watermark,
                "next_ctime": last_next_ctime,
            })

        succeeded = [r for r in code_results if r["status"] == "ok"]
        status = "error" if not succeeded else "ok"
        empty = status == "ok" and total_rows == 0
        detail_parts = [
            f"pool={size}({composition_text})",
            f"codes={len(selected)}"
            + (f"(limit={limit} partial_run)" if partial_run else ""),
            f"requests={requested}",
            f"new_rows={total_rows}",
        ]
        if pool["unmapped"]:
            detail_parts.append(f"unmapped={','.join(pool['unmapped'][:5])}")
        if skipped:
            detail_parts.append(f"skipped={len(skipped)}")
        if aborted:
            detail_parts.append(f"aborted={abort_reason}")
        if failed:
            detail_parts.append(
                "partial_error: "
                + "; ".join(f"{thscode}: {msg}" for thscode, msg in failed.items())
            )
        detail_parts.append("覆盖边界: 池外公司的公告本表没有")
        detail = "; ".join(detail_parts)
        error_kind = None
        if status == "error":
            error_kind = aggregate_error_kind(attempted)
        elif empty:
            error_kind = "no_data_for_date"
        record_collection(
            conn,
            trade_date=effective,
            section=STOCK_NOTICE_SECTION,
            status="error" if status == "error" else ("empty" if empty else "ok"),
            source=source,
            rows=total_rows,
            error_kind=error_kind,
            detail=detail,
            started_at=started,
        )
        pool_block["requested"] = len(selected) - len(skipped)
        out: dict[str, Any] = {
            "status": status,
            "tool": tool,
            "params": params,
            "pool_date": effective,
            "pool_date_origin": origin,
            "source": source,
            "requests": requested,
            "rows": total_rows,
            "pool": pool_block,
            "codes": code_results,
        }
        if status == "error":
            out["error"] = "; ".join(
                f"{thscode}: {msg}" for thscode, msg in failed.items()
            )
            out["error_kind"] = error_kind
            out["attempted_sources"] = attempted
            if error_kind == "upstream_unreachable":
                out["retry_advice"] = _NOTICE_RETRY_ADVICE
        elif failed:
            out["partial_error"] = "; ".join(
                f"{thscode}: {msg}" for thscode, msg in failed.items()
            )
        if aborted:
            out["aborted"] = True
            out["abort_reason"] = abort_reason
            out["skipped_codes"] = skipped
        if empty:
            out["empty_kind"] = "no_data_for_date"
            out["note"] = (
                "本轮零新公告（游标增量：上游确认无新公告或该票本页均已在库）；empty 非失败"
            )
        return out
    finally:
        conn.close()


__all__ = [
    "AMOUNT_TOP_N",
    "CONSECUTIVE_CONNECTION_FAILURE_LIMIT",
    "NOTICE_MAX_PAGES_PER_CODE",
    "POOL_SOURCES",
    "STOCK_NOTICE_SECTION",
    "ZT_POOL_TYPES",
    "compute_notice_pool",
    "fetch_stock_notice",
]
