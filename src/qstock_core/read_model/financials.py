"""共享只读查询：`query_financials`（三大报表只读 + 单季差分 + 保守 PIT 过滤）。

issue #434（ADR 0035 §7–8）：只读 `income_statement` / `balance_sheet` /
`cash_flow_statement`，不触发上游、不写库、不执行任何 DDL。

口径（ADR 0035 §8）：
- `quarterly` 是**年累计**：单季必须差分（Q1 取原值、Q2 = H1 − Q1、
  Q3 = Q3累计 − H1）；固定取 Q1–Q3，Q4 单季不派生（FY 见 `annual`）。
  资产负债表是**时点值**，不做差分。
- `annual` 取 FY 并去重：同一 `report_period` 的 `annual` 与 `quarterly`
  两类型同值并存（如 20251231）时只保留一行，优先 `annual` 行；
  仅存在 `quarterly` Q4（1231）时回退为 FY 并标注 `quarterly_q4_fy`。
- `as_of_date` 下按**法定披露截止日**保守 PIT 过滤：Q1(0331)→当年 0430、
  H1(0630)→当年 0831、Q3(0930)→当年 1031、FY(1231)→次年 0430；
  `report_date_ms` 是上游披露日毫秒戳原值，**不可信**、不作为时点判据，
  响应显式声明（`pit_basis.report_date_ms_trusted=false`）。
- 金额列库内已是**万元**（ADR 0006，换算在适配器映射层完成），`basic_eps`
  是元/股不是金额、不套万元；上游 `null`（如银行 `operating_costs`/研发）
  保持 `null` 不补零。
- 缺行/缺季：字段留 `null` 并写入 `data_gaps` 披露，不伪造、不补零。
"""

from decimal import Decimal

from qstock_core.domain.errors import FetchError
from qstock_core.domain.fields import FINANCIAL_STATEMENTS
from qstock_core.domain.output import error as _error
from qstock_core.read_model.repository import select_financial_statement_rows
from qstock_core.runtime.db import connect
from qstock_core.runtime.fundamentals import to_thscode
from qstock_core.utils.dates import normalize_date

# 缺省返回最近 8 期（annual 8 个年度 / quarterly 8 个季度）；上限 40 期
DEFAULT_FINANCIALS_LIMIT = 8
MAX_FINANCIALS_LIMIT = 40
# 库内金额列统一万元（ADR 0006），响应回显单位避免与元混淆
AMOUNT_UNIT = "万元"

STATEMENT_KEYS = ("income", "balance", "cash_flow")
STATEMENT_CHOICES = STATEMENT_KEYS + ("all",)

# 非业务值列（报表元信息 + 来源），差分/取值时只处理业务科目值列
_META_FIELDS = frozenset(
    {
        "thscode",
        "report_period",
        "report_type",
        "fiscal_year",
        "fiscal_period",
        "period_end_ms",
        "report_date_ms",
        "currency",
        "source",
    }
)

_FISCAL_QUARTERS = {"0331": "Q1", "0630": "Q2", "0930": "Q3"}

# 法定披露截止日保守近似：报告期末后缀 → (截止月日, 年份偏移)
# Q1/三季报 4/30、10/31；半年报 8/31；年报次年 4/30。
_DEADLINE_RULES = {
    "0331": ("0430", 0),
    "0630": ("0831", 0),
    "0930": ("1031", 0),
    "1231": ("0430", 1),
}

PIT_RULE_TEXT = (
    "历史时点过滤只用法定披露截止日保守近似："
    "Q1(0331)→当年0430、H1(0630)→当年0831、Q3(0930)→当年1031、"
    "FY(1231)→次年0430；仅截止日 ≤ as_of_date 的行可见"
)
PIT_DECLARATION = (
    "report_date_ms 为上游披露日毫秒戳原值，不可信、不作时点判据；"
    "过滤仅按法定披露截止日保守近似，不等于真实披露时刻"
)
UNITS_NOTE = (
    "金额列为万元（ADR 0006；上游原币元 ÷10000 在适配器映射层换算）；"
    "basic_eps 为元/股不套万元；上游 null 保持 null 不补零（银行等缺失科目不补零）"
)
BASIS_TEXT = {
    "quarterly": (
        "quarterly 是年累计，单季必须差分：Q1 取原值、Q2=H1−Q1、"
        "Q3=Q3累计−H1；固定取 Q1–Q3，Q4 单季不派生（FY 见 annual）；"
        "资产负债表为时点值不做差分"
    ),
    "annual": (
        "annual 取 FY 并去重：同一 report_period 的 annual/quarterly 两类型"
        "同值并存时保留 annual 行；仅 quarterly Q4(1231) 存在时回退 FY 并标 "
        "quarterly_q4_fy"
    ),
    "order": "各序列按 report_period 升序返回最近 limit 期；缺季基期缺失时字段留 null 不伪造",
}


def _value_fields(statement: str) -> tuple[str, ...]:
    """该报表的业务科目值列（去掉元信息与来源列）。"""
    _, fields = FINANCIAL_STATEMENTS[statement]
    return tuple(field for field in fields if field not in _META_FIELDS)


def _disclosure_cutoff(report_period: str) -> str | None:
    """报告期末日 → 法定披露截止日保守近似（yyyymmdd）；非标准期末返回 None。"""
    if not isinstance(report_period, str) or len(report_period) != 8:
        return None
    if not report_period.isdigit():
        return None
    rule = _DEADLINE_RULES.get(report_period[4:])
    if rule is None:
        return None
    month_day, year_offset = rule
    return f"{int(report_period[:4]) + year_offset:04d}{month_day}"


def _diff(current, prior):
    """单季差分：任一侧 null 即 null（缺失不当 0）， Decimal 减法避免浮点噪声。"""
    if current is None or prior is None:
        return None
    return float(Decimal(str(current)) - Decimal(str(prior)))


def _metadata(row: dict) -> dict:
    return {
        "report_period": row["report_period"],
        "report_type": row["report_type"],
        "fiscal_year": row.get("fiscal_year"),
        "fiscal_period": row.get("fiscal_period"),
        "period_end_ms": row.get("period_end_ms"),
        "report_date_ms": row.get("report_date_ms"),
        "currency": row.get("currency"),
        "source": row.get("source"),
    }


def _annual_rows(rows: list[dict], value_fields: tuple[str, ...]):
    """annual 视图：取 FY 并去重（annual 优先；quarterly 1231 回退）。"""
    prepared: dict[str, dict] = {}
    deduped: list[str] = []
    for row in rows:
        if row["report_type"] != "annual":
            continue
        period = row["report_period"]
        out = _metadata(row)
        out["basis"] = "annual_fy"
        out.update({field: row.get(field) for field in value_fields})
        prepared[period] = out
    for row in rows:
        if row["report_type"] != "quarterly":
            continue
        period = row["report_period"]
        if not period.endswith("1231"):
            continue
        if period in prepared:
            if period not in deduped:
                deduped.append(period)
            continue
        out = _metadata(row)
        out["basis"] = "quarterly_q4_fy"
        out.update({field: row.get(field) for field in value_fields})
        prepared[period] = out
    ordered = [prepared[period] for period in sorted(prepared)]
    return ordered, sorted(deduped)


def _quarterly_rows(
    statement: str, rows: list[dict], value_fields: tuple[str, ...]
):
    """quarterly 视图：资产负债表时点值；利润表/现金流量表单季差分 Q1–Q3。"""
    indexed: dict[str, dict] = {}
    for row in rows:
        if row["report_type"] != "quarterly":
            continue
        suffix = row["report_period"][4:]
        if suffix not in _FISCAL_QUARTERS:
            continue
        indexed[row["report_period"]] = row

    ordered_periods = sorted(indexed)
    out_rows: list[dict] = []
    for period in ordered_periods:
        current = indexed[period]
        suffix = period[4:]
        year = period[:4]
        row = _metadata(current)
        row["fiscal_quarter"] = _FISCAL_QUARTERS[suffix]
        if statement == "balance":
            row["basis"] = "point_in_time"
            row.update({field: current.get(field) for field in value_fields})
            out_rows.append(row)
            continue
        if suffix == "0331":
            row["basis"] = "q1_as_reported"
            row.update({field: current.get(field) for field in value_fields})
            out_rows.append(row)
            continue
        prior_period = f"{year}0331" if suffix == "0630" else f"{year}0630"
        prior = indexed.get(prior_period)
        if prior is None:
            row["basis"] = "missing_prior_cumulative"
            row["missing_report_periods"] = [prior_period]
            row.update({field: None for field in value_fields})
            out_rows.append(row)
            continue
        row["basis"] = "single_quarter_diff"
        row.update(
            {
                field: _diff(current.get(field), prior.get(field))
                for field in value_fields
            }
        )
        out_rows.append(row)
    return out_rows


def _build_statement(
    statement: str,
    rows: list[dict],
    excluded_periods: list[str],
    limit: int,
) -> dict:
    value_fields = _value_fields(statement)
    annual, deduped = _annual_rows(rows, value_fields)
    quarterly = _quarterly_rows(statement, rows, value_fields)

    annual_selected = annual[-limit:]
    quarterly_selected = quarterly[-limit:]

    gaps: list[dict] = []
    for period in excluded_periods:
        gaps.append(
            {
                "kind": "unknown_report_period_excluded",
                "report_period": period,
                "reason": "报告期末不在法定披露截止日规则内，保守排除",
            }
        )
    for row in quarterly_selected:
        if row.get("basis") == "missing_prior_cumulative":
            gaps.append(
                {
                    "kind": "missing_prior_cumulative",
                    "report_period": row["report_period"],
                    "fiscal_quarter": row["fiscal_quarter"],
                    "missing_report_periods": row["missing_report_periods"],
                    "note": "单季差分基期缺失，字段留 null 不伪造",
                }
            )
    if not annual_selected:
        gaps.append(
            {
                "kind": "no_rows",
                "series": "annual",
                "note": "无可用年度（FY）行；不伪造",
            }
        )
    if not quarterly_selected:
        gaps.append(
            {
                "kind": "no_rows",
                "series": "quarterly",
                "note": "无可用季度行；不伪造",
            }
        )
    return {
        "table": FINANCIAL_STATEMENTS[statement][0],
        "annual": {
            "count": len(annual_selected),
            "rows": annual_selected,
            "deduped_report_periods": deduped,
        },
        "quarterly": {"count": len(quarterly_selected), "rows": quarterly_selected},
        "data_gaps": gaps,
    }


def query_financials(
    stock_code: str,
    statement: str = "all",
    as_of_date: str | None = None,
    limit: int = DEFAULT_FINANCIALS_LIMIT,
) -> dict:
    """三大报表明细只读查询（纯读，不触发上游、不需要 baostock 租约）。

    `stock_code` 为 6 位 A 股代码（映射同花顺 `thscode`，如 600519→600519.SH）；
    `statement` 取 income / balance / cash_flow / all（缺省 all）；
    `as_of_date` 为可选历史时点（yyyymmdd 或 yyyy-mm-dd），按法定披露截止日
    保守 PIT 过滤；`limit` 为每个序列返回的最近期数（缺省 8、上限 40）。
    空结果返回各序列 count:0 并在 data_gaps 披露，不伪造。
    """
    tool = "query_financials"
    params = {
        "stock_code": stock_code,
        "statement": statement,
        "as_of_date": as_of_date,
        "limit": limit,
    }
    if statement not in STATEMENT_CHOICES:
        return _error(
            tool,
            params,
            f"未知 statement: {statement!r}（可选: {', '.join(STATEMENT_CHOICES)}）",
        )
    try:
        thscode = to_thscode(stock_code)
        normalized_code = thscode.split(".", 1)[0]
    except (FetchError, ValueError, AttributeError) as exc:
        return _error(tool, params, str(exc))
    normalized_as_of: str | None = None
    if as_of_date is not None:
        try:
            normalized_as_of = normalize_date(as_of_date)
        except ValueError as exc:
            return _error(tool, params, str(exc))
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        return _error(tool, params, f"limit 必须为正整数: {limit!r}")
    if limit > MAX_FINANCIALS_LIMIT:
        return _error(
            tool, params, f"limit 超过上限 {MAX_FINANCIALS_LIMIT}: {limit}"
        )

    selected = list(STATEMENT_KEYS) if statement == "all" else [statement]
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    statements: dict[str, dict] = {}
    try:
        for name in selected:
            all_rows = select_financial_statement_rows(conn, name, thscode)
            visible: list[dict] = []
            excluded: list[str] = []
            for row in all_rows:
                if normalized_as_of is None:
                    visible.append(row)
                    continue
                cutoff = _disclosure_cutoff(row["report_period"])
                if cutoff is None:
                    if row["report_period"] not in excluded:
                        excluded.append(row["report_period"])
                    continue
                if cutoff <= normalized_as_of:
                    visible.append(row)
            statements[name] = _build_statement(
                name, visible, excluded, limit
            )
    except Exception as exc:  # noqa: BLE001 - 工具层收敛为自描述错误
        return _error(tool, params, f"财报查询失败：{exc}", error_kind="query_failed")
    finally:
        conn.close()

    return {
        "status": "ok",
        "tool": tool,
        "params": params,
        "stock_code": normalized_code,
        "thscode": thscode,
        "amount_unit": AMOUNT_UNIT,
        "units": {
            "money": AMOUNT_UNIT,
            "basic_eps": "元/股",
            "note": UNITS_NOTE,
        },
        "basis": BASIS_TEXT,
        "as_of_date": normalized_as_of,
        "pit_basis": {
            "applied": normalized_as_of is not None,
            "as_of_date": normalized_as_of,
            "rule": PIT_RULE_TEXT,
            "report_date_ms_trusted": False,
            "report_date_ms_used": False,
            "declaration": PIT_DECLARATION,
        },
        "statements": statements,
    }
