"""query_sw_board_daily 申万查询时自算（issue #75/#215，ADR 0020/0021）。

当日使用 point-in-time 成分字典 × stock_daily_qfq 的有效非价格字段，复用 #224
核心做成交额加权，仅供研究/诊断；sw_amount_weighted 与官网指数未证明对齐，
不作为 current 缺失降级或正式报告数据源。历史只读 market_boards 的官网 trend
覆盖并披露缺口，不生成或拼接本地自算历史序列。
"""

import logging

from qstock_core.utils.dates import normalize_date, today_str
from qstock_core.runtime.db import connect
from qstock_core.read_model.derived import check_sw_window, compute_sw_fallback_rows
from qstock_core.domain.output import error as _error
from qstock_core.read_model.repository import select_sw_dict_as_of

log = logging.getLogger(__name__)


def _normalize_industry_filter(code: str) -> str:
    """行业码过滤 → 2/4 位前缀或完整三级码；非法值抛 ValueError。"""
    c = code.strip()
    if c.isdigit() and len(c) in (2, 4):
        return c
    if c.isdigit() and len(c) == 6:
        if c.endswith("0000"):
            return c[:2]
        if c.endswith("00"):
            return c[:4]
        return c
    raise ValueError(
        f"无法识别的 industry_code: {code!r}（支持 2/4 位前缀或 6 位完整行业码）"
    )


def query_sw_board_daily(
    trade_date: str | None = None,
    level: int = 1,
    industry_code: str | None = None,
) -> dict:
    """纯读申万当日自算或历史 trend 覆盖；不触发抓取、落库或历史自算。"""
    tool = "query_sw_board_daily"
    params = {"trade_date": trade_date, "level": level, "industry_code": industry_code}
    if level not in (1, 2):
        return _error(tool, params, f"非法 level: {level!r}（仅支持 1=一级 / 2=二级）")
    prefix = None
    if industry_code is not None:
        try:
            prefix = _normalize_industry_filter(industry_code)
        except ValueError as exc:
            return _error(tool, params, str(exc))
    if trade_date is not None:
        try:
            trade_date = normalize_date(trade_date)
        except ValueError as exc:
            return _error(tool, params, str(exc))
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    try:
        try:
            if trade_date is None:
                with conn.cursor() as cur:
                    cur.execute("SELECT max(trade_date) FROM stock_daily_qfq")
                    trade_date = cur.fetchone()[0]
            dict_as_of = select_sw_dict_as_of(conn)
            if trade_date is None:
                return {
                    "status": "ok", "tool": tool, "params": params,
                    "trade_date": None, "adj": "qfq", "dict_as_of": dict_as_of,
                    "mode": "no_data", "count": 0, "rows": [],
                }
            coverage = check_sw_window(conn, trade_date, trade_date)
            source_day = coverage["days"][0] if coverage["days"] else {
                "trade_date": trade_date, "basis": None,
                "current_rows": 0, "trend_rows": 0, "covered": False,
            }
            if trade_date != today_str():
                missing = coverage["missing_days"]
                note = (
                    "历史 trend 缺失，只披露缺口，不转自算"
                    if missing else
                    "历史行情只读 market_boards 官网 trend；本入口不生成自算历史序列"
                )
                return {
                    "status": "ok", "tool": tool, "params": params,
                    "trade_date": trade_date, "adj": "qfq", "dict_as_of": dict_as_of,
                    "mode": "trend_readonly", "basis": None,
                    "source_coverage": source_day, "missing_days": missing,
                    "note": note, "count": 0, "rows": [],
                }
            computed = compute_sw_fallback_rows(
                conn, trade_date, today=trade_date, level=level, prefix=prefix,
            )
        except Exception as exc:  # noqa: BLE001 - 工具层收敛为自描述错误
            log.exception("申万板块行情查询失败")
            return _error(tool, params, f"申万板块行情查询失败: {exc}")
    finally:
        conn.close()

    rows = [
        {**row, "adj": "qfq", "basis": "sw_amount_weighted"}
        for row in computed["rows"]
    ]
    mode = "current_fallback" if not source_day["current_rows"] else "cross_validation"
    return {
        "status": "ok",
        "tool": tool,
        "params": params,
        "trade_date": trade_date,
        "adj": "qfq",
        "dict_as_of": dict_as_of,
        "mode": mode,
        "source_coverage": source_day,
        "pending_disclosure": computed["pending_disclosure"],
        "quarantined_codes": computed["quarantined_codes"],
        "upstream_requests": 0,
        "count": len(rows),
        "rows": rows,
    }
