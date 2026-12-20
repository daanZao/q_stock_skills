"""fuyao 灾备**显式开关**（`--fallback fuyao`，ADR 0026 §5，issue #314）。

**默认关闭**：不传参数时不发任何 fuyao 请求、行为与现役完全一致（零漂移）；
**不进 `_with_fallback` 自动链**（`adapters/__init__.py` 的 `default_*_adapters()`
里没有它，也不许加）；值域只有 `fuyao`，与既有 `lhb --fallback ths` 同风格。

作用面白名单（ADR 0026 §5.2——**只有这三面**，白名单外一律不降级）：

| 作用面 | 实际入口（本仓库） | 硬边界 |
| --- | --- | --- |
| `index_daily` | `qstock-scheduler index --fallback fuyao` → `tools_index.fetch_index_backfill(fallback="fuyao")` | 目标区间起点须在「查询基准日向前滚动 5 个自然年」下界内；**越界不降级只报错**（不发请求、不返回部分行）；行写 `source='fuyao'`；4 列无源即 NULL 并披露 |
| `market_indices` | `qstock-scheduler close --sections indices --fallback fuyao` → `tools_board.fetch_board_snapshot(fallback="fuyao")` | 仅 indices section、仅主源链（腾讯 → 新浪）全败时；降级行 `volume_ratio=NULL` 并披露；`trade_date` 取本地交易日历；本表无 `source` 列 → 每次降级写一行 `collection_log` 归因 |
| `stock_qfq_event` 事后旁证 | `qstock-scheduler qfq-event-witness --codes .. --start .. --end .. --fallback fuyao` → `qfq_event_witness.witness_qfq_events` | 只输出比对结果；**不写 `stock_qfq_event` 行、不参与重锚、不写任何表** |

**错误契约（ADR 0007 三态 + ADR 0026 §5.4）**：

- 主源成功时**不请求** fuyao（开关只在主源链全败后生效），逐源明细仍照常列主源。
- 主源全败 → 目标在窗口内 → 显式降级成功：成功 + 降级披露（降级面、原因、缺失字段）。
- fuyao **连接级**失败 → `upstream_unreachable` + `retry_advice`；**收到响应但抓取失败**
  （业务错误、`1003`、响应结构不符）→ `fetch_failed`。
- `daily_limited`、重试用尽的 `rate_limited`、`2003`（含缺 `HITHINK_FINANCE_API_KEY`）
  沿用 ADR 0024/0025 的致命语义：**不重试、不给行、不伪造成功**，detail 注明 fuyao 侧原因
  （适配器 `_request` 已按此分档，本模块只转述，不叠加重试预算）。
- **窗口外不降级只报错**：不向 fuyao 发请求、不返回部分行，按主源失败的三态报错，
  detail 写明「窗口外不降级」。
- fuyao 正常响应但目标日无数据仍是 `no_data_for_date`（非失败），不覆盖主源的正常语义。

**请求纪律（ADR 0026 §5.8）**：fuyao 不占 baostock 租约与日预算（ADR 0019）；复用 ADR 0024
的**未验证缺省**（串行、最短间隔 0.5 秒、限流与网络各 `(1,2,4)` 秒最多 3 次重试、
`daily_limited`/`2003`/其余 `1xxx`/`2xxx` 立即致命不重试——数值仍是**待验证**，
官方文档一个数都没公布）。显式降级是一次人工动作：**每面各发一次请求，不叠
`_with_fallback` 的自动重试预算**，也不额外发起任何面之外的请求。
"""

from datetime import date, datetime

from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.runtime.fallback import UPSTREAM_RETRY_ADVICE, aggregate_error_kind
from qstock_core.utils.dates import last_closed_trading_day, today_str

#: `--fallback` 唯一合法取值（值域只有 `fuyao`，与 `lhb --fallback ths` 同风格）。
FALLBACK_CHOICES = ("fuyao",)
FUYAO_FALLBACK = "fuyao"

#: `index_daily` 滚动窗口：下界 = **查询基准日（Asia/Shanghai）向前滚动 5 个自然年的当地零点**
#: （官方文档口径 + #302 §3.2 实测：查询日 2026-12-20 → 下界 2021-12-20；`start=2020-01-01`
#: 被 `code=1003` + `message="Parameter value out of range: start (recent five years only)"` 拒）。
#:
#: **本地判定、不靠上游兜底**：越界在发请求之前就拒（ADR 0026 §5.2 / #302 §4.3）。
#: 依据 #302 报告（`docs/research/2026-12-20-fuyao-field-parity-302.md` §3.2，V7 部分证实）：
#: 越界是 `code=1003` + `data=null`，**不是静默截断**；但证据只有「1 只指数 + 2 请求」的
#: 单轮样本（窗口内 6 根 bar 与库内腾讯行 OHLC 0 差异），**窗口内边界（正好落在下界当天）
#: 与逐日边界仍属待验证**，不得写成已验证结论；本交付零真实上游请求。
INDEX_DAILY_WINDOW_YEARS = 5

#: `index_daily` 降级行上游**无源**的列（#302 §3.3：7 字段 bar 里没有这 4 个）→ 恒 NULL 并披露。
INDEX_DAILY_UNSOURCED_FIELDS = (
    "amplitude",
    "change_percent",
    "change_amount",
    "turnover_rate",
)

#: `market_indices` 降级行上游**无源**的列（ADR 0026 §5.2/§5.6）→ 恒 NULL 并披露。
MARKET_INDICES_UNSOURCED_FIELDS = ("volume_ratio",)


def validate_fallback(value: str | None) -> str | None:
    """校验 `--fallback` 取值（None/空 → 关闭；其余必须在白名单内）。"""
    if value in (None, ""):
        return None
    if value not in FALLBACK_CHOICES:
        raise ValueError(
            f"未知 fallback: {value!r}（可选: {', '.join(FALLBACK_CHOICES)}）"
        )
    return value


class FuyaoDegradeError(RuntimeError):
    """fuyao 显式降级失败（三态 + fuyao 侧原因）。

    - `error_kind`：`upstream_unreachable`（fuyao 连接级失败）或 `fetch_failed`
      （收到响应但失败、配置错误、`daily_limited`、限重用尽）或**窗口外/无法映射**时
      继承**主源失败**的聚合三态；
    - `detail`：动作摘要（fuyao 侧原因 / 窗口判定结果），进响应与 `collection_log.detail`；
    - `retry_advice`：仅 `upstream_unreachable` 时给出（ADR 0007）；
    - `fuyao_attempted`：可并入响应的 `attempted_sources`（单次尝试，不重试）。
    """

    def __init__(
        self,
        message: str,
        *,
        error_kind: str,
        detail: str,
        retry_advice: str | None = None,
        fuyao_attempted: list[dict] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_kind = error_kind
        self.detail = detail
        self.retry_advice = retry_advice
        self.fuyao_attempted = list(fuyao_attempted or [])


# ---------------------------------------------------------------- 窗口判定（本地）
def _shift_years(day: date, years: int) -> date:
    """向前滚动 N 个自然年（2 月 29 日 → 2 月 28 日，不抛异常）。"""
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


def index_daily_window_floor(now: datetime | None = None) -> str:
    """`index_daily` 滚动窗口下界（`yyyymmdd`）：查询基准日向前滚动 5 个自然年。"""
    baseline = datetime.strptime(today_str(now), "%Y%m%d").date()
    return _shift_years(baseline, INDEX_DAILY_WINDOW_YEARS).strftime("%Y%m%d")


def index_daily_window_state(
    start: str, end: str, now: datetime | None = None
) -> dict:
    """窗口判定结果（写进响应与台账 detail，供归因）。

    起点 `start` 早于下界即整段越界：**不发请求、不返回部分行**（ADR 0026 §5.4
    「窗口外不降级只报错」——拿「短了半截却看起来成功」的序列比报错更贵）。
    """
    baseline = today_str(now)
    floor = index_daily_window_floor(now)
    in_window = start >= floor
    reason = None
    if not in_window:
        reason = (
            f"窗口外不降级：目标区间起点 {start} 早于近 {INDEX_DAILY_WINDOW_YEARS} 个"
            f"自然年滚动下界 {floor}（查询基准日 {baseline}）"
        )
    return {
        "window_years": INDEX_DAILY_WINDOW_YEARS,
        "baseline": baseline,
        "floor": floor,
        "start": start,
        "end": end,
        "in_window": in_window,
        "reason": reason,
    }


# ---------------------------------------------------------------- 降级失败分派
def _degrade_failure(exc: FetchError, *, face: str) -> FuyaoDegradeError:
    """适配器 `FetchError` → 三态 + 披露摘要（ADR 0026 §5.4）。

    连接级（请求未拿到任何响应）→ `upstream_unreachable` + `retry_advice`；
    其余（收到响应但失败 / 配置错误 / `daily_limited` / 限重用尽）→ `fetch_failed`。
    两类都**不再重试**（适配器内部的两份退避预算已用尽或是致命档，ADR 0024）。
    """
    kind = fetch_failure_kind(exc)
    if kind == "connection":
        return FuyaoDegradeError(
            str(exc),
            error_kind="upstream_unreachable",
            detail=f"fuyao_degrade_failed: face={face} kind=connection 原因={exc}",
            retry_advice=UPSTREAM_RETRY_ADVICE,
            fuyao_attempted=[
                {
                    "source": "fuyao",
                    "attempts": 1,
                    "error": str(exc),
                    "failure_kind": "connection",
                }
            ],
        )
    return FuyaoDegradeError(
        str(exc),
        error_kind="fetch_failed",
        detail=f"fuyao_degrade_failed: face={face} kind=other 原因={exc}",
        fuyao_attempted=[
            {
                "source": "fuyao",
                "attempts": 1,
                "error": str(exc),
                "failure_kind": "other",
            }
        ],
    )


def _skipped_failure(
    reason: str, *, face: str, main_attempted: list[dict]
) -> FuyaoDegradeError:
    """未向 fuyao 发请求的拒绝（窗口外 / 无法映射 thscode）——按主源失败三态报错。"""
    kind = aggregate_error_kind(main_attempted)
    return FuyaoDegradeError(
        f"fuyao 降级跳过（{face}）：{reason}",
        error_kind=kind,
        detail=f"fuyao_degrade_skipped: face={face} 未向 fuyao 发请求 原因={reason}",
        retry_advice=UPSTREAM_RETRY_ADVICE if kind == "upstream_unreachable" else None,
    )


# ---------------------------------------------------------------- 面 1：index_daily
def degrade_index_daily(
    index_code: str,
    start: str,
    end: str,
    *,
    main_attempted: list[dict],
    now: datetime | None = None,
    adapter=None,
) -> dict:
    """主源链（腾讯 → baostock）全败后的 `index_daily` 显式降级（ADR 0026 §5.2）。

    顺序**写在代码里**：先本地窗口判定（越界不发请求）→ 再取数（单次请求，不叠加
    `_with_fallback` 重试预算）。成功返回
    `{rows, source, window, missing_fields, disclosure}`；失败抛 `FuyaoDegradeError`。
    空行（fuyao 正常但区间无数据）→ `rows=[]`，由调用方按 `no_data_for_date` 报。
    """
    from .adapters.fuyao_adapter import FuyaoAdapter, index_thscode

    state = index_daily_window_state(start, end, now=now)
    if not state["in_window"]:
        raise _skipped_failure(
            state["reason"] or "窗口外", face="index_daily",
            main_attempted=main_attempted,
        )
    try:
        index_thscode(index_code)  # thscode 白名单校验（不做前缀猜）
    except FetchError as exc:
        raise _skipped_failure(
            str(exc), face="index_daily", main_attempted=main_attempted
        ) from exc
    adapter = adapter if adapter is not None else FuyaoAdapter()
    try:
        rows = adapter.fetch_index_daily(index_code, start, end)
    except FetchError as exc:
        raise _degrade_failure(exc, face="index_daily") from exc
    return {
        "rows": rows,
        "source": FUYAO_FALLBACK,
        "window": state,
        "missing_fields": list(INDEX_DAILY_UNSOURCED_FIELDS),
        "disclosure": {
            "face": "index_daily",
            "fallback": FUYAO_FALLBACK,
            "degraded": True,
            "window": state,
            "missing_fields": list(INDEX_DAILY_UNSOURCED_FIELDS),
        },
    }


def index_daily_degrade_detail(state: dict) -> str:
    """`index_daily` 降级的台账/响应动作摘要（不是原始响应）。"""
    return (
        f"fuyao_degrade=index_daily source={FUYAO_FALLBACK} "
        f"window: floor={state['floor']} baseline={state['baseline']} "
        f"in_window=true({state['start']}~{state['end']}) "
        f"missing_fields={','.join(INDEX_DAILY_UNSOURCED_FIELDS)}"
    )


# ---------------------------------------------------------------- 面 2：market_indices
def degrade_market_indices(
    *,
    main_attempted: list[dict],
    now: datetime | None = None,
    adapter=None,
) -> dict:
    """主源链（腾讯 → 新浪）全败后的 `market_indices` 显式降级（ADR 0026 §5.2/§5.7）。

    **`trade_date` 取本地交易日历**（`last_closed_trading_day`）：fuyao 指数快照的
    `data.timestamp` 是响应时刻、不是行情日期（#304/调研 1219 §1），不能套「API
    报告优先」的旧口径。降级行 `volume_ratio` 恒 NULL 并在响应与台账同时披露。

    返回 `{rows, trade_date, source, missing_fields, disclosure}`；
    失败抛 `FuyaoDegradeError`（三态 + fuyao 侧原因）。
    """
    from .adapters.fuyao_adapter import FuyaoAdapter

    trade_date = last_closed_trading_day(now)
    adapter = adapter if adapter is not None else FuyaoAdapter()
    try:
        rows = adapter.fetch_indices(trade_date)
    except FetchError as exc:
        raise _degrade_failure(exc, face="market_indices") from exc
    return {
        "rows": rows,
        "trade_date": trade_date,
        "source": FUYAO_FALLBACK,
        "missing_fields": list(MARKET_INDICES_UNSOURCED_FIELDS),
        "disclosure": {
            "face": "market_indices",
            "fallback": FUYAO_FALLBACK,
            "degraded": True,
            "trade_date": trade_date,
            "missing_fields": list(MARKET_INDICES_UNSOURCED_FIELDS),
        },
    }


def market_indices_degrade_detail(trade_date: str, requested_date: str) -> str:
    """`market_indices` 降级的台账/响应动作摘要（本表无 `source` 列 → 归因只看本行）。"""
    return (
        f"fuyao_degrade=market_indices source={FUYAO_FALLBACK} "
        f"trade_date={trade_date}(本地交易日历判定，非 data.timestamp) "
        f"requested={requested_date} "
        f"missing_fields={','.join(MARKET_INDICES_UNSOURCED_FIELDS)}"
        "(降级行 volume_ratio=NULL 并披露)"
    )
