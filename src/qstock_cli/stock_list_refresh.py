"""股票清单刷新编排（issue #311，Spec #300 D2）：主源换 fuyao `meta/tickers/list`。

链序：fuyao → akshare → baostock（`adapters.default_adapters`）。旧两源保留作
**显式 fallback**（issue #311 Q1），但**不静默**：落到旧源时响应 `note` 与台账
`collection_log.detail` 都披露「本次清单来自旧源、北交所覆盖口径不同」；
`source` 仍如实记实际承载源名（akshare/baostock/fuyao）。

写入语义（#311 Q2/Q3 + #302 硬约束）：
- **幂等 upsert、不删缺席行**：按 `stock_code` upsert，同日重跑幂等；库内已有而
  本次响应没有的代码保留旧行，只在响应 `disclosure` / `note` 与台账 detail 披露
  计数与样本（#302 双向差集事实：仅同花顺 7、仅库内 3，三只全 `*ST`——单次
  快照事实，不删除也不据此裁决）。
- **`stock_name` 不覆盖**：同花顺 `name` 是随交易日变化的展示名（`XD`/`N` 前缀、
  `-U/-W/-UW` 后缀、截断、全半角，单次快照 77/5,580 与库内不同），因此 upsert
  保留库内既有名称（`repository._UPSERT_STOCK_LIST_SQL` 的
  `COALESCE(NULLIF(旧名, ''), 新名)`），只对库内空名/新代码写入本次名称；名称
  差异计数进 `disclosure.name_diff_count` 与 `note`。
- **`list_date`/`end_date`/`last_trade_date` 不落列**（#311 Q2：schema 不改）。

本模块把 fetch → 差集/名称差异披露 → upsert → 台账 收敛为一条路径，
`tools_init._init_stock_list`（`qstock-scheduler init` 清单 part）与
`scheduler.cmd_stock_list`（`qstock-scheduler stock-list`）共用，保证两个入口的
披露与台账语义一致。
"""

from datetime import datetime, timezone
from typing import Sequence

from qstock_core.runtime.fallback import AllSourcesFailed, aggregate_error_kind
from qstock_core.utils.dates import today_str

from .adapters import ListAdapter
from .fetch_chain import fetch_stock_list_with_fallback
from .ledger import record_collection, summarize_attempted
from qstock_cli.repository import upsert_stock_list

DISCLOSURE_SAMPLE_LIMIT = 20  # 样本上限（全市场差集可能上千，样本供人工核读）
_BSE_PREFIXES = ("4", "8", "9")


def _existing_stock_names(conn) -> dict[str, str | None]:
    """读取库内现有清单（stock_code → stock_name），供差集与名称差异披露。"""
    with conn.cursor() as cur:
        cur.execute("SELECT stock_code, stock_name FROM stock_list")
        return {str(code): name for code, name in cur.fetchall()}


def _compose_note(
    *,
    legacy_note: str | None,
    skipped: int,
    absent_codes: list[str],
    name_diffs: list[str],
) -> str | None:
    """拼装不静默披露文本（同时进响应 `note` 与台账 detail 的首段）。"""
    parts: list[str] = []
    if legacy_note:
        parts.append(legacy_note)
    if skipped:
        parts.append(f"本次响应有 {skipped} 行缺 ticker/名称或非法，已跳过未伪造")
    if absent_codes:
        sample = ",".join(absent_codes[:DISCLOSURE_SAMPLE_LIMIT])
        parts.append(
            f"库内 {len(absent_codes)} 只代码不在本次清单中（保留旧行不删除）：{sample}"
        )
    if name_diffs:
        sample = ",".join(name_diffs[:DISCLOSURE_SAMPLE_LIMIT])
        parts.append(
            f"{len(name_diffs)} 只名称与库内不同（保留库内既有名称，未覆盖）：{sample}"
        )
    return "；".join(parts) or None


def _ledger_detail(note: str | None, attempted: list[dict] | None) -> str | None:
    """台账 detail：披露文本在前（最重要、防 500 字截断吃掉），逐源明细在后。"""
    parts = [p for p in (note, summarize_attempted(attempted)) if p]
    return "; ".join(parts) or None


def run_stock_list_refresh(
    conn,
    adapters: Sequence[ListAdapter],
    *,
    today: str | None = None,
    started: datetime | None = None,
) -> dict:
    """执行一次股票清单刷新（抓取 → 披露 → 幂等 upsert → 台账）并返回结果 dict。

    成功（`status` = `"ok"`/`"empty"`，empty 为上游确认无数据的正常语义）：
    `{status, rows_upserted, bse_rows, source, attempted_sources, note, disclosure}`，
    其中 `disclosure` 含 `primary_source` / `fallback_from_primary` /
    `skipped_rows` / `skipped_reasons` / `snapshot_ts` / `pages` / `new_rows` /
    `new_codes_sample` / `absent_from_source_count` / `absent_from_source_sample` /
    `name_diff_count` / `name_diff_sample`；
    全链失败：`{status: "error", error, error_kind, attempted_sources}`（台账记
    error）。`BaostockError`（租约/会话故障）不吞，沿调用链上抛由入口转结构化
    错误。
    """
    today = today or today_str()
    started = started or datetime.now(timezone.utc)
    try:
        r = fetch_stock_list_with_fallback(adapters)
    except AllSourcesFailed as e:
        kind = aggregate_error_kind(e.attempted)
        record_collection(
            conn, trade_date=today, section="stock_list", status="error",
            error_kind=kind, detail=summarize_attempted(e.attempted),
            started_at=started,
        )
        return {
            "status": "error",
            "error": str(e),
            "error_kind": kind,
            "attempted_sources": e.attempted,
        }
    rows = r["rows"]
    meta = r.get("meta") or {}
    primary = getattr(adapters[0], "name", None) if adapters else None
    fallback = primary is not None and r["source"] != primary

    existing = _existing_stock_names(conn)
    fetched: dict[str, str] = {}
    for row in rows:
        code = str(row.get("stock_code") or "")
        name = row.get("stock_name")
        if code and name:
            fetched[code] = name
    new_codes = sorted(code for code in fetched if code not in existing)
    absent_codes = sorted(code for code in existing if code not in fetched)
    # 只统计库内**非空**名称与本次不同的（库内空名 → 本次补上，属补名不是差异）
    name_diffs = sorted(
        code for code, name in fetched.items()
        if existing.get(code) and existing[code] != name
    )
    bse_rows = sum(1 for code in fetched if code[:1] in _BSE_PREFIXES)

    skipped = int(meta.get("skipped") or 0)
    reasons = meta.get("reasons")
    note = _compose_note(
        legacy_note=r.get("note"),
        skipped=skipped,
        absent_codes=absent_codes,
        name_diffs=name_diffs,
    )

    n = upsert_stock_list(conn, rows, r["source"])
    status = "ok" if n > 0 else "empty"
    record_collection(
        conn, trade_date=today, section="stock_list", status=status,
        source=r["source"], rows=n,
        error_kind=None if n > 0 else "no_data_for_date",
        detail=_ledger_detail(note, r["attempted_sources"]),
        started_at=started,
    )
    disclosure = {
        "primary_source": primary,
        "fallback_from_primary": fallback,
        "skipped_rows": skipped,
        "skipped_reasons": reasons if isinstance(reasons, dict) else None,
        "snapshot_ts": meta.get("snapshot_ts"),
        "pages": meta.get("pages"),
        "new_rows": len(new_codes),
        "new_codes_sample": new_codes[:DISCLOSURE_SAMPLE_LIMIT],
        "absent_from_source_count": len(absent_codes),
        "absent_from_source_sample": absent_codes[:DISCLOSURE_SAMPLE_LIMIT],
        "name_diff_count": len(name_diffs),
        "name_diff_sample": name_diffs[:DISCLOSURE_SAMPLE_LIMIT],
    }
    return {
        "status": status,
        "rows_upserted": n,
        "bse_rows": bse_rows,
        "source": r["source"],
        "attempted_sources": r["attempted_sources"],
        "note": note,
        "disclosure": disclosure,
    }
