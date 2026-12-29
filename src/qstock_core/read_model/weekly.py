"""共享只读查询：`query_weekly_qfq`（个股周线行 + `aggregate="breadth"` 服务端聚合）。

issue #434（ADR 0035 §5/§7）：只读 `stock_weekly_qfq`，不触发上游、不写库、不执行
任何 DDL。两种互斥模式：

- 逐股行模式（传 `stock_code`）：按日期闭区间返回该股周线行（升序、最近 `limit`
  行，价格 10 位小数字符串）；缺周不插值、不生成占位行。
- `aggregate="breadth"` 服务端聚合模式：按**规范周末日**（ISO 周分组、当周行数
  ≥ 1000 的最后一个交易日）过滤后，在数据库侧聚合全市场周线广度（涨/跌/平/
  change_percent 缺失家数、`up_ratio`、等权平均周涨跌幅）与全历史分位
  （`percent_rank` 在全部规范周上计算），返回样本数、覆盖与排除周信息；**禁止
  拉取全市场约 275 万行原始行**（响应不含原始行）。缺周不插值。
"""

from typing import cast

from qstock_core.domain.errors import FetchError
from qstock_core.domain.output import error as _error
from qstock_core.read_model.repository import (
    WEEKLY_CANONICAL_MIN_ROWS,
    select_weekly_breadth,
    select_weekly_qfq_rows,
)
from qstock_core.runtime.db import connect
from qstock_core.runtime.fundamentals import to_thscode
from qstock_core.utils.dates import normalize_date

DEFAULT_WEEKLY_LIMIT = 260
MAX_WEEKLY_LIMIT = 1000
# 规范周末日当周最小行数（ADR 0035 §5）：ISO 周内行数 ≥ 1000 的最后一个交易日
WEEKLY_MIN_CANONICAL_ROWS = WEEKLY_CANONICAL_MIN_ROWS
AGGREGATE_CHOICES = ("breadth",)
# 库内金额（amount）统一万元（ADR 0006）
AMOUNT_UNIT = "万元"

_ROWS_NOTE = (
    "按 trade_date 升序返回最近 limit 行；缺周不插值、不生成占位行"
    "（缺周即无行）；价格列为 10 位小数字符串，amount 为万元（ADR 0006）"
)
_AGGREGATE_BASIS = {
    "min_rows": WEEKLY_MIN_CANONICAL_ROWS,
    "rule": (
        "按 ISO 周分组，取当周 stock_weekly_qfq 行数 ≥ "
        f"{WEEKLY_MIN_CANONICAL_ROWS} 的最后一个交易日作为规范周末日；"
        "仅该交易日的行参与广度聚合"
    ),
    "missing_week_policy": "缺周不插值、不生成占位行（当周行数不足的伪周/未收全周列入 excluded_weeks）",
    "percentile_basis": (
        "percent_rank 在全部规范周上计算（0=最低、1=最高），"
        "不受 start/end/limit 截断影响"
    ),
    "breadth_rule": (
        "up/down/flat 按 change_percent >0 / <0 / =0 计数，NULL 计入 "
        "no_change_percent；up_ratio = up/(up+down+flat)（NULL 不计入分母）；"
        "equal_weight_change_percent = 非 NULL change_percent 等权平均（百分点）"
    ),
}


def _round_or_none(value, digits: int):
    if value is None:
        return None
    return round(float(value), digits)


def query_weekly_qfq(
    stock_code: str | None = None,
    start: str | None = None,
    end: str | None = None,
    limit: int = DEFAULT_WEEKLY_LIMIT,
    aggregate: str | None = None,
) -> dict:
    """周线只读查询：逐股周线行，或 `aggregate="breadth"` 全市场周线广度聚合。"""
    tool = "query_weekly_qfq"
    params = {
        "stock_code": stock_code,
        "start": start,
        "end": end,
        "limit": limit,
        "aggregate": aggregate,
    }
    if aggregate is not None and aggregate not in AGGREGATE_CHOICES:
        return _error(
            tool,
            params,
            f"未知 aggregate: {aggregate!r}（可选: {', '.join(AGGREGATE_CHOICES)}）",
        )
    if aggregate is None and stock_code is None:
        return _error(
            tool,
            params,
            "须指定 stock_code（逐股周线行）或 aggregate='breadth'（全市场周线广度聚合）",
        )
    if aggregate is not None and stock_code is not None:
        return _error(
            tool,
            params,
            "stock_code 与 aggregate='breadth' 互斥：逐股模式不传 aggregate，"
            "全市场聚合模式不传 stock_code",
        )
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        return _error(tool, params, f"limit 必须为正整数: {limit!r}")
    if limit > MAX_WEEKLY_LIMIT:
        return _error(
            tool, params, f"limit 超过上限 {MAX_WEEKLY_LIMIT}: {limit}"
        )
    normalized_start: str | None = None
    normalized_end: str | None = None
    if start is not None:
        try:
            normalized_start = normalize_date(start)
        except ValueError as exc:
            return _error(tool, params, str(exc))
    if end is not None:
        try:
            normalized_end = normalize_date(end)
        except ValueError as exc:
            return _error(tool, params, str(exc))
    if (
        normalized_start is not None
        and normalized_end is not None
        and normalized_start > normalized_end
    ):
        return _error(
            tool, params, f"start({normalized_start}) 晚于 end({normalized_end})"
        )

    normalized_code: str | None = None
    if stock_code is not None:
        try:
            normalized_code = to_thscode(stock_code).split(".", 1)[0]
        except (FetchError, ValueError, AttributeError) as exc:
            return _error(tool, params, str(exc))

    conn, err = connect()
    if err:
        return _error(tool, params, err)
    try:
        if aggregate == "breadth":
            result = select_weekly_breadth(
                conn, normalized_start, normalized_end
            )
        else:
            rows = select_weekly_qfq_rows(
                conn, cast(str, normalized_code), normalized_start, normalized_end, limit
            )
    except Exception as exc:  # noqa: BLE001 - 工具层收敛为自描述错误
        return _error(tool, params, f"周线查询失败：{exc}", error_kind="query_failed")
    finally:
        conn.close()

    if aggregate == "breadth":
        all_weeks = result["weeks"]
        excluded_raw = result["excluded_weeks"]
        selected = all_weeks[-limit:]
        weeks = [
            {
                "trade_date": row["last_trade_date"],
                "iso_year": int(row["iso_year"]),
                "iso_week": int(row["iso_week"]),
                "sample_count": int(row["sample_count"]),
                "up": int(row["up"]),
                "down": int(row["down"]),
                "flat": int(row["flat"]),
                "no_change_percent": int(row["no_change_percent"]),
                "up_ratio": _round_or_none(row["up_ratio"], 4),
                "equal_weight_change_percent": _round_or_none(
                    row["equal_weight_change_percent"], 6
                ),
                "up_ratio_pct_rank": _round_or_none(
                    row["up_ratio_pct_rank"], 4
                ),
                "equal_weight_change_pct_rank": _round_or_none(
                    row["equal_weight_change_pct_rank"], 4
                ),
            }
            for row in selected
        ]
        excluded = [
            {
                "iso_year": int(row["iso_year"]),
                "iso_week": int(row["iso_week"]),
                "last_trade_date": row["last_trade_date"],
                "week_rows": int(row["week_rows"]),
                "reason": "week_rows_below_min",
            }
            for row in excluded_raw
        ]
        gaps: list[dict] = []
        if excluded:
            gaps.append(
                {
                    "kind": "excluded_weeks",
                    "count": len(excluded),
                    "note": (
                        f"当周行数不足 {WEEKLY_MIN_CANONICAL_ROWS} 的伪周/未收全周"
                        "不参与广度聚合且不插值"
                    ),
                }
            )
        if not weeks:
            gaps.append(
                {
                    "kind": "no_canonical_weeks",
                    "note": "所选范围内没有规范周末日；缺周不插值、不生成占位行",
                }
            )
        return {
            "status": "ok",
            "tool": tool,
            "params": params,
            "mode": "aggregate",
            "aggregate": "breadth",
            "amount_unit": AMOUNT_UNIT,
            "canonical_week_basis": dict(_AGGREGATE_BASIS),
            "range": {"start": normalized_start, "end": normalized_end},
            "count": len(weeks),
            "canonical_week_count": len(all_weeks),
            "sample_rows": sum(w["sample_count"] for w in weeks),
            "weeks": weeks,
            "coverage": {
                "start": normalized_start,
                "end": normalized_end,
                "canonical_weeks_in_range": len(all_weeks),
                "returned_weeks": len(weeks),
                "excluded_weeks_in_range": len(excluded),
                "first_trade_date": weeks[0]["trade_date"] if weeks else None,
                "last_trade_date": weeks[-1]["trade_date"] if weeks else None,
            },
            "excluded_weeks": excluded,
            "data_gaps": gaps,
        }

    return {
        "status": "ok",
        "tool": tool,
        "params": params,
        "mode": "rows",
        "stock_code": normalized_code,
        "amount_unit": AMOUNT_UNIT,
        "range": {"start": normalized_start, "end": normalized_end},
        "count": len(rows),
        "rows": rows,
        "note": _ROWS_NOTE,
    }
