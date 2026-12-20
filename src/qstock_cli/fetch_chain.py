"""CLI 市场抓取 fallback 编排：按给定适配器顺序尝试，每源最多重试 2 次。

重试/退避/故障分类/全失败结构（ADR 0007 三态契约）由共享核心
`qstock_core.runtime.fallback` 承担；本模块只定义 CLI 各 section 的链包装
（谁调用适配器的哪个方法、成功结果怎么裁剪）。故障分类、失败聚合与
`AllSourcesFailed` 由消费方直接从 `qstock_core.runtime.fallback` 取——入口不自持
契约再导出（ADR 0022 §5）。

空结果视为成功（该区间无交易日或停牌），不触发 fallback；全失败抛
AllSourcesFailed，携带 attempted_sources（每源尝试次数、错误与 failure_kind）。
"""

from typing import Any, Sequence

from qstock_cli.adapters.base import (
    IndexDailyAdapter,
    IndexSpotAdapter,
    ListAdapter,
    SnapshotAdapter,
)
from qstock_core.runtime.fallback import (
    DEFAULT_MAX_RETRIES,
    AllSourcesFailed,
    with_retry_fallback as _with_fallback,
)


def fetch_snapshot_with_fallback(
    adapters: Sequence[SnapshotAdapter],
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> dict:
    """单次全市场快照，成功返回 {trade_date, rows, source, attempted_sources}。"""
    r = _with_fallback(adapters, lambda a: a.fetch_market_snapshot(), max_retries)
    return {
        "trade_date": r["result"]["trade_date"],
        "rows": r["result"]["rows"],
        "source": r["source"],
        "attempted_sources": r["attempted_sources"],
    }


def fetch_section_with_fallback(
    adapters: Sequence[Any],
    section: str,
    trade_date: str,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> dict:
    """单 section 盘面抓取（issue #5），成功返回 {data, source, attempted_sources}。

    section 取值与 BoardAdapter 方法同名：indices/boards/zt_pool/strong_stocks/lhb。
    data 为行列表（lhb 为 {表名: 行列表}）；空结果视为成功，不触发 fallback。
    重试策略与日线共用 DEFAULT_MAX_RETRIES：每源最多重试 2 次（最多 3 次
    尝试）——issue #5 的"最多 3 次"按尝试次数理解（与 issue #13 措辞口径一致）。
    """
    r = _with_fallback(
        adapters,
        lambda a: getattr(a, f"fetch_{section}")(trade_date),
        max_retries,
    )
    return {
        "data": r["result"],
        "source": r["source"],
        "attempted_sources": r["attempted_sources"],
    }


def fetch_index_spot_with_fallback(
    adapters: Sequence[IndexSpotAdapter],
    index_code: str,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> dict:
    """单 code 指数行情补抓（issue #49 白名单定点补漏），成功返回
    {rows, source, attempted_sources}。

    与 fetch_section_with_fallback 不同：空结果（源口径不含该指数）不视为
    成功，立即转下一源并记 failure_kind "empty"（口径性缺失，重试无意义）；
    异常仍按每源最多重试 2 次。全源无果抛 AllSourcesFailed，error_kind 由
    aggregate_patch_error_kind 判定。
    """
    from qstock_core.domain.errors import fetch_failure_kind

    attempted: list[dict] = []
    for adapter in adapters:
        error = None
        kind = None
        attempts = 0
        for _ in range(max_retries + 1):
            attempts += 1
            try:
                rows = adapter.fetch_index_spot(index_code)
                if rows:
                    return {
                        "rows": rows,
                        "source": adapter.name,
                        "attempted_sources": attempted,
                    }
                error = "源口径不含该指数"
                kind = "empty"
                break
            except Exception as e:  # noqa: BLE001 - 适配器任何失败都收敛为"该源失败"
                error = str(e)
                kind = fetch_failure_kind(e)
        attempted.append(
            {
                "source": adapter.name,
                "attempts": attempts,
                "error": error,
                "failure_kind": kind,
            }
        )
    raise AllSourcesFailed(attempted)


def legacy_stock_list_note(source: str, primary: str) -> str:
    """落到旧源时的不静默披露（issue #311 Q1）：本次清单来自旧源、北交所覆盖口径不同。

    `source` 仍如实记具体旧源名（akshare/baostock），本 note 只作披露与归因
    （写进命令响应 `note` 与 `collection_log.detail`）。
    """
    return (
        f"本次清单来自旧源 {source}（非主源 {primary}，主源不可用已回退）："
        "北交所覆盖口径不同（baostock 不含 920xxx；akshare 交易所官网源含 bse.cn "
        "北交所腿但可能被 WAF 拦截致整函数失败），清单集合与主源不可比"
    )


def _stock_list_payload(adapter: ListAdapter) -> dict:
    """适配器清单抓取的统一载荷：fuyao 带采集元信息（跳过计数/快照时点/页数），
    其余旧源只给 `rows`（`adapters.base.ListAdapter` 协议的最小形状）。
    """
    result_fn = getattr(adapter, "fetch_stock_list_result", None)
    if callable(result_fn):
        result = result_fn()
        if isinstance(result, dict) and isinstance(result.get("rows"), list):
            return result
    return {"rows": adapter.fetch_stock_list()}


def fetch_stock_list_with_fallback(
    adapters: Sequence[ListAdapter],
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> dict:
    """股票清单抓取（issue #8），成功返回
    `{rows, source, attempted_sources, meta, note}`。

    - `meta`：适配器附带的采集元信息（fuyao: `skipped`/`reasons`/`snapshot_ts`/
      `pages`；旧源为空 dict），供响应与台账披露；
    - `note`：落到**非链首源**（旧源显式 fallback）时披露「本次清单来自旧源、
      北交所覆盖口径不同」（#311 Q1），主源成功时为 None；
    - `source`：始终如实记实际承载源名。
    """
    r = _with_fallback(adapters, _stock_list_payload, max_retries)
    payload = r["result"]
    meta = {k: v for k, v in payload.items() if k != "rows"}
    primary = getattr(adapters[0], "name", None) if adapters else None
    note = None
    if primary is not None and r["source"] != primary:
        note = legacy_stock_list_note(r["source"], primary)
    return {
        "rows": payload["rows"],
        "source": r["source"],
        "attempted_sources": r["attempted_sources"],
        "meta": meta,
        "note": note,
    }


def fetch_index_daily_with_fallback(
    adapters: Sequence[IndexDailyAdapter],
    index_code: str,
    start: str,
    end: str,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> dict:
    """指数日线抓取（issue #8），成功返回 {rows, source, attempted_sources}。"""
    r = _with_fallback(
        adapters,
        lambda a: a.fetch_index_daily(index_code, start, end),
        max_retries,
    )
    return {
        "rows": r["result"],
        "source": r["source"],
        "attempted_sources": r["attempted_sources"],
    }


def fetch_sw_board_list_with_fallback(
    adapters: Sequence,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> dict:
    """申万双级板块清单抓取（issue #118），成功返回 {boards, source, attempted}。"""
    r = _with_fallback(
        adapters, lambda a: a.fetch_sw_board_list(), max_retries
    )
    return {
        "boards": r["result"],
        "source": r["source"],
        "attempted_sources": r["attempted_sources"],
    }


def fetch_sw_board_history_with_fallback(
    adapters: Sequence,
    board: dict,
    start: str,
    end: str,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> dict:
    """申万指数历史 K 线抓取（issue #118 回补），成功返回
    {rows, source, attempted_sources}。board 为 board_code/board_name/level
    的 dict（trend 接口按指数代码取数）；空区间返回 [] 视为成功。"""
    r = _with_fallback(
        adapters,
        lambda a: a.fetch_sw_board_history(board, start, end),
        max_retries,
    )
    return {
        "rows": r["result"],
        "source": r["source"],
        "attempted_sources": r["attempted_sources"],
    }
