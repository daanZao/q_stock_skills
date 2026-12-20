"""`stock_qfq_event` 事后旁证（issue #314，ADR 0026 §5.2 / #300 Q5）——**只读**。

拿 fuyao 的复权事件流（`corporate-actions/adjustment-factors`：
`dividend_per_share`/`per_share_bonus`）与库内 `stock_qfq_event.ex_date` 比
「同期该股有没有事件」，**唯一目的是抓漏登记**：库内没有、fuyao 有的事件报出来
让人去看。

**硬边界（写死在代码与测试里）**：

- **不写 `stock_qfq_event` 行**：该表行的语义是「已与历史重锚或已核验」，写进去
  会污染重锚幂等判据（ADR 0021：每个事件至多应用一次）；
- **不参与重锚**、不碰 `stock_daily_qfq`、不改任何表（本模块只 SELECT，
  连 `collection_log` 都不写——它是纯审计输出，不是采集动作）；
- **只做比对**：不推断 `event_type`/`record_date`/`adjust_factor`（上游不返回，
  见 `docs/research/2026-12-18-fuyao-hithink-finance-api.md` §2），也不据
  `dividend_per_share` 反推因子（差额法 ≠ 乘数法，ADR 0021）。

口径披露（进响应）：两侧**不是同一事实**——库内 `stock_qfq_event` 由 baostock
`foreAdjustFactor` 派生（乘数法、只从新模型启用后开始记），fuyao 是同花顺
分红/送转事件（除权日 + 每股金额）。因此：

- `missing_in_db`（fuyao 有、库内无同日事件）＝**疑似漏登记**，需人工核对；
- `only_in_db`（库内有、fuyao 无）可能是上游窗口/口径差异或重锚行无事件账依据，
  同样只报不改。
"""

import logging
from datetime import datetime, timezone

from qstock_core.runtime.db import connect
from qstock_core.utils.dates import add_days, normalize_date, today_str

log = logging.getLogger(__name__)

#: 缺省比对窗口：区间终点（缺省当日）向前 30 个自然日。事件稀疏，窗口太窄会漏。
DEFAULT_WINDOW_DAYS = 30


def _parse_codes(codes) -> list[str]:
    raw = codes.split(",") if isinstance(codes, str) else list(codes or [])
    seen: set[str] = set()
    out: list[str] = []
    for code in raw:
        text = str(code).strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _select_db_event_dates(conn, stock_code: str, start: str, end: str) -> list[str]:
    """库内该股 `[start, end]` 的事件日（纯读，只取 `ex_date`）。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT ex_date FROM stock_qfq_event"
            " WHERE stock_code = %s AND ex_date BETWEEN %s AND %s"
            " ORDER BY ex_date",
            (stock_code, start, end),
        )
        return [row[0] for row in cur.fetchall()]


def witness_qfq_events(
    codes,
    start: str | None = None,
    end: str | None = None,
    *,
    adapter=None,
    now: datetime | None = None,
) -> dict:
    """只读比对：逐 code 拿 fuyao 事件日 vs 库内 `stock_qfq_event.ex_date`。

    返回 `{status, params, range, codes: [...], summary}`；`status` ∈
    ok / partial_error / error（逐 code 独立成败）。**不写任何表**。
    """
    tool = "qfq_event_witness"
    params = {"codes": codes, "start": start, "end": end}
    today = today_str(now)
    try:
        end_n = normalize_date(end) if end else today
        start_n = normalize_date(start) if start else add_days(end_n, -DEFAULT_WINDOW_DAYS)
    except ValueError as e:
        return {"status": "error", "tool": tool, "params": params, "error": str(e)}
    if start_n > end_n:
        return {
            "status": "error",
            "tool": tool,
            "params": params,
            "error": f"start({start_n}) 晚于 end({end_n})",
        }
    selected = _parse_codes(codes)
    if not selected:
        return {
            "status": "error",
            "tool": tool,
            "params": params,
            "error": "无股票代码（--codes 必填：旁证按显式清单逐只比对，不扫全市场）",
        }
    if adapter is None:
        from .adapters.fuyao_adapter import FuyaoAdapter

        adapter = FuyaoAdapter()
    conn, err = connect()
    if err:
        return {"status": "error", "tool": tool, "params": params, "error": err}
    entries: list[dict] = []
    try:
        for code in selected:
            started = datetime.now(timezone.utc)
            entry: dict = {"stock_code": code, "status": "ok"}
            try:
                db_dates = _select_db_event_dates(conn, code, start_n, end_n)
            except Exception as exc:  # noqa: BLE001 - 读库失败按该股错误上报
                entry.update({
                    "status": "error",
                    "error": f"读 stock_qfq_event 失败: {exc}",
                })
                entries.append(entry)
                continue
            try:
                events = adapter.fetch_adjustment_events(code, start_n, end_n)
            except Exception as exc:  # noqa: BLE001 - 单只失败不拖垮其他
                entry.update({
                    "status": "error",
                    "error": f"fuyao 复权事件抓取失败: {exc}",
                    "db_event_dates": db_dates,
                })
                entries.append(entry)
                log.warning("qfq 事件旁证 %s 失败: %s", code, exc)
                continue
            fuyao_dates = sorted({e["ex_date"] for e in events})
            db_set, fuyao_set = set(db_dates), set(fuyao_dates)
            entry.update({
                "db_event_dates": sorted(db_set),
                "fuyao_event_dates": fuyao_dates,
                "fuyao_events": events,
                "matched_dates": sorted(db_set & fuyao_set),
                # 疑似漏登记：fuyao 有、库内无同日事件 → 报出来让人去看
                "missing_in_db": sorted(fuyao_set - db_set),
                # 库内有、fuyao 无：可能是口径/窗口差异或重锚行无事件账依据
                "only_in_db": sorted(db_set - fuyao_set),
                "checked_at": started.isoformat(),
            })
            entries.append(entry)
    finally:
        conn.close()
    failed = [e for e in entries if e["status"] == "error"]
    if not failed:
        status = "ok"
    elif len(failed) == len(entries):
        status = "error"
    else:
        status = "partial_error"
    return {
        "status": status,
        "tool": tool,
        "params": params,
        "range": {"start": start_n, "end": end_n},
        "codes": entries,
        "summary": {
            "codes": len(entries),
            "failed": len(failed),
            "missing_in_db_dates": sum(len(e.get("missing_in_db") or []) for e in entries),
            "only_in_db_dates": sum(len(e.get("only_in_db") or []) for e in entries),
            "matched_dates": sum(len(e.get("matched_dates") or []) for e in entries),
        },
        "note": (
            "事后旁证（只读）：只比对同期有无分红/送转事件以检测漏登记；"
            "不写 stock_qfq_event、不参与重锚。库内为 baostock foreAdjustFactor 乘数法派生，"
            "fuyao 为同花顺分红/送转事件（仅 ex_date + 每股金额）——两侧不是同一事实，"
            "missing_in_db 疑似漏登记需人工核对"
        ),
    }
