"""共享只读查询：`query_consensus_forecast` / `query_stock_fund_flow`（妙想窄池只读面）。

issue #443（Spec #431 T9，ADR 0037）：只读 `consensus_forecast` 与
`stock_fund_flow`，数据库连接只经 MCP 的 `MCP_PG_DSN` 作用域（缺失返回统一
配置错误、不回退 `PG_DSN`），不触发 mx/上游、不写库、不执行任何 DDL、不提供
写入口。

- `query_consensus_forecast(stock_code=None, as_of_date=None,
  target_fiscal_year=None, limit=200)`：缺省每只股票返回库内最新
  `as_of_date` 的行（同一 as_of 的各 `target_fiscal_year` 行）；传 `as_of_date`
  按该日过滤；行序 `stock_code, as_of_date, target_fiscal_year` 升序、`limit`
  截断。金额 `net_profit_forecast_wan` 万元（ADR 0006），`yoy_pct` 百分数值
  原值（不除以 100）；空结果 `count:0` 非错误。历史 as-of 序列不当 PIT、
  不宣称回填。
- `query_stock_fund_flow(trade_date=None, stock_code=None, limit=200)`：
  `trade_date` 缺省取库内最新交易日截面；行含 `main_net_inflow_wan`/
  `super_large_net_inflow_wan`（万元）/`as_of_ts`/`reason`/`fetched_at`；
  缺日/空结果 `count:0` 非错误。
"""

from datetime import datetime, timezone

from qstock_core.domain.errors import FetchError
from qstock_core.domain.output import error as _error
from qstock_core.read_model.repository import (
    select_consensus_forecast_rows,
    select_latest_stock_fund_flow_date,
    select_stock_fund_flow_rows,
)
from qstock_core.runtime.db import connect
from qstock_core.runtime.fundamentals import to_thscode
from qstock_core.utils.dates import normalize_date

# 缺省 200、上限 1000（与 query_overseas_daily 同族读面窗口；防止一次拉过量行）
DEFAULT_MX_SLOT_LIMIT = 200
MAX_MX_SLOT_LIMIT = 1000
# 库内金额列统一万元（ADR 0006），响应回显单位避免与元混淆
AMOUNT_UNIT = "万元"
YOY_UNIT = "百分数值（不除以 100）"
# `stock_fund_flow.reason` 固定顺序触发规则词表（ADR 0037）
REASON_VOCABULARY = (
    "new_in",
    "new_in_streak",
    "vol_surge",
    "gain_top5",
    "loss_top5",
)
NON_PIT_NOTE = (
    "历史 as-of 序列仅上线后逐日积累，不是 PIT、不宣称历史回填；"
    "一致预期与主力资金流均非预测因子/非核心槽位，缺失只披露不阻断收盘复盘就绪"
)

_CONSENSUS_FLOAT_FIELDS = ("net_profit_forecast_wan", "yoy_pct")
_FUND_FLOW_FLOAT_FIELDS = (
    "main_net_inflow_wan",
    "super_large_net_inflow_wan",
)
_DATETIME_FIELDS = ("fetched_at", "as_of_ts")


def _normalize_optional_code(stock_code: str | None) -> str | None:
    """可选 6 位 A 股代码：规范化/校验风格与 query_financials 一致。"""
    if stock_code is None:
        return None
    return to_thscode(stock_code).split(".", 1)[0]


def _serialize_row(row: dict, float_fields: tuple[str, ...]) -> dict:
    out = dict(row)
    for field in float_fields:
        value = out.get(field)
        out[field] = float(value) if value is not None else None
    for field in _DATETIME_FIELDS:
        value = out.get(field)
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            out[field] = value.astimezone(timezone.utc).isoformat()
        elif value is not None:
            out[field] = str(value)
    if out.get("target_fiscal_year") is not None:
        out["target_fiscal_year"] = int(out["target_fiscal_year"])
    return out


def _validate_limit(tool: str, params: dict, limit) -> dict | None:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        return _error(tool, params, f"limit 必须为正整数: {limit!r}")
    if limit > MAX_MX_SLOT_LIMIT:
        return _error(
            tool,
            params,
            f"limit 超过上限 {MAX_MX_SLOT_LIMIT}: {limit}",
        )
    return None


def _normalize_date_or_error(tool: str, params: dict, value):
    if value is None:
        return None, None
    try:
        return normalize_date(value), None
    except ValueError as exc:
        return None, _error(tool, params, str(exc))


def query_consensus_forecast(
    stock_code: str | None = None,
    as_of_date: str | None = None,
    target_fiscal_year: int | None = None,
    limit: int = DEFAULT_MX_SLOT_LIMIT,
) -> dict:
    """只读 `consensus_forecast`：缺省每只股票最新 as_of 行（纯读、零上游、零写）。"""
    tool = "query_consensus_forecast"
    params = {
        "stock_code": stock_code,
        "as_of_date": as_of_date,
        "target_fiscal_year": target_fiscal_year,
        "limit": limit,
    }
    try:
        normalized_code = _normalize_optional_code(stock_code)
    except (FetchError, ValueError, AttributeError) as exc:
        return _error(tool, params, str(exc))
    normalized_as_of, date_err = _normalize_date_or_error(
        tool, params, as_of_date
    )
    if date_err:
        return date_err
    if target_fiscal_year is not None and (
        isinstance(target_fiscal_year, bool)
        or not isinstance(target_fiscal_year, int)
        or target_fiscal_year <= 0
    ):
        return _error(
            tool,
            params,
            f"target_fiscal_year 必须为正整数: {target_fiscal_year!r}",
        )
    limit_err = _validate_limit(tool, params, limit)
    if limit_err:
        return limit_err

    conn, err = connect()
    if err:
        return _error(tool, params, err)
    try:
        raw_rows = select_consensus_forecast_rows(
            conn,
            normalized_code,
            as_of_date=normalized_as_of,
            target_fiscal_year=target_fiscal_year,
            limit=limit,
        )
    except Exception as exc:  # noqa: BLE001 - 工具层收敛为自描述错误
        return _error(
            tool,
            params,
            f"一致预期查询失败：{exc}",
            error_kind="query_failed",
        )
    finally:
        conn.close()

    rows = [
        _serialize_row(row, _CONSENSUS_FLOAT_FIELDS) for row in raw_rows
    ]
    return {
        "status": "ok",
        "tool": tool,
        "params": params,
        "stock_code": normalized_code,
        "as_of_date": normalized_as_of,
        "target_fiscal_year": target_fiscal_year,
        "amount_unit": AMOUNT_UNIT,
        "yoy_unit": YOY_UNIT,
        "selection": (
            "exact_as_of_date"
            if normalized_as_of is not None
            else "latest_as_of_per_stock"
        ),
        "note": NON_PIT_NOTE,
        "count": len(rows),
        "rows": rows,
    }


def query_stock_fund_flow(
    trade_date: str | None = None,
    stock_code: str | None = None,
    limit: int = DEFAULT_MX_SLOT_LIMIT,
) -> dict:
    """只读 `stock_fund_flow`：当日截面（纯读、零上游、零写）。"""
    tool = "query_stock_fund_flow"
    params = {
        "trade_date": trade_date,
        "stock_code": stock_code,
        "limit": limit,
    }
    try:
        normalized_code = _normalize_optional_code(stock_code)
    except (FetchError, ValueError, AttributeError) as exc:
        return _error(tool, params, str(exc))
    normalized_date, date_err = _normalize_date_or_error(
        tool, params, trade_date
    )
    if date_err:
        return date_err
    limit_err = _validate_limit(tool, params, limit)
    if limit_err:
        return limit_err

    conn, err = connect()
    if err:
        return _error(tool, params, err)
    try:
        resolved_date = normalized_date
        if resolved_date is None:
            resolved_date = select_latest_stock_fund_flow_date(conn)
        if resolved_date is None:
            raw_rows = []
        else:
            raw_rows = select_stock_fund_flow_rows(
                conn,
                resolved_date,
                stock_code=normalized_code,
                limit=limit,
            )
    except Exception as exc:  # noqa: BLE001 - 工具层收敛为自描述错误
        return _error(
            tool,
            params,
            f"主力资金流查询失败：{exc}",
            error_kind="query_failed",
        )
    finally:
        conn.close()

    rows = [_serialize_row(row, _FUND_FLOW_FLOAT_FIELDS) for row in raw_rows]
    return {
        "status": "ok",
        "tool": tool,
        "params": params,
        "trade_date": resolved_date,
        "stock_code": normalized_code,
        "amount_unit": AMOUNT_UNIT,
        "reason_vocabulary": list(REASON_VOCABULARY),
        "note": NON_PIT_NOTE,
        "count": len(rows),
        "rows": rows,
    }
