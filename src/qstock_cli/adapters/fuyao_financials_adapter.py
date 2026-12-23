"""同花顺官方 fuyao 三大报表**落库**适配器（issue #331，Spec #309 D8 拍板「需要落库」）。

本模块只做「把上游报表记录映射成自有事实表行」这一件事：端点、请求形状、字段映射与
单位换算。传输内核（`BASE_URL` / `resolve_api_key` / 串行节流 / 限流与网络两份有界
退避预算 / 错误码分派）继承 `qstock_core.runtime.fuyao.FuyaoRestClient`，不另写请求
层（#312 下沉 core，本模块只 import 复用）。

**与 #312 透传面是两条路径、互不改契约**：`qstock_core.runtime.fundamentals`
（`get_fundamentals` 的 `ths_income_statement` / `ths_balance_sheet` /
`ths_cash_flow_statement` 透传 section）按「查询」发起、**不落库、不换算**；本模块按
「落库」发起、写 `income_statement` / `balance_sheet` / `cash_flow_statement` 三张事实
表。两者共用同一批端点路径（从 core 的 `FUYAO_STATEMENT_PATHS` import，避免两处定义
漂移），但请求参数与映射方向各管各的。

端点与请求形状（2026-12-20 一手探针 4 次请求核对，串行、相邻请求由内核守 ≥0.5 秒最短
间隔，样本条件见 `docs/financial-statements-cli.md`）：

- 只用三个 `-batch` 端点：`GET /api/a-share/financials/{income-statements,balance-sheets,
  cash-flow-statements}-batch?thscodes=A,B,C&period=annual|quarterly&limit=1..20`。
  **本模块不按「单只 vs 批量」分两条路径**：`thscodes` 传 1 个代码同一条路径（2026-12-20
  探针：`thscodes=600519.SH` 与 `thscodes=600519.SH,000001.SZ` 都是同一信封形状），
  少一条未走真实流量的分支。单只端点（`thscode=`）仍是 #312 透传面用的形态。
- `thscodes` 逗号分隔、**≤10 个代码**（官方上限；重复代码占额度 → 调用方先去重分批，
  本模块再自检一次）；代码必须带交易所后缀（`600519.SH`，用
  `qstock_core.runtime.fundamentals.to_thscode` 由 6 位 A 股代码映射，不另立前缀表）。
- `period` ∈ `{annual, quarterly}`：`annual` 只有 Q4/FY 的**年度累计**值，`quarterly`
  是**年累计到该季**的值 → 同一 `report_period` 的两个 `report_type` 是不同口径的两行，
  故 `report_type` 是业务键成员。
- 取数窗口**两种互斥模式**（官方「`limit` 与 `start`/`end` 混用/半开 → `code=1004`」）：
  1. `limit`（1..20，官方默认 4）：单次请求返回该代码最近 `limit` 期（按 `period_end` 降序）；
  2. **`start`/`end` 区间**（issue #342，2026-12-21 探针核实）：**正确格式 = 毫秒戳（东八区）、
     闭区间、跨度 ≤10 自然年**——连字符 `2025-01-01` → `code=1002 Invalid parameter format:
     start`（显式报错）；8 位 `20250101` → `code=0` + **静默空 item**（不是「区间无数据」）；
     毫秒戳 `1735660800000`..`1767196799000`（2025-01-01 00:00 → 2025-12-31 23:59:59 CST）
     → `code=0` 4 行（2025 Q1–Q4）。10 年实测（600519.SH）：`quarterly` 2016-01-01→2025-12-31
     → **40 行**（2016-03-31…2025-12-31，Q1–Q4 全覆盖）；`annual` 同窗口 → **10 行**（FY）；
     **区间模式不受 `limit ≤20` 约束**。`-batch` 端点同样接受毫秒戳（`thscodes=600519.SH,
     000001.SZ&period=quarterly` + 2025 窗口 → 2 块各 4 行）。上游行内**没有 `report_period`**
     （只有 `period_end_ms`/`report_date_ms`/`fiscal_period`），`report_period` 仍由 CLI 侧按
     东八区从 `period_end_ms` 折算。
- 响应信封 `{code, message, request_id, data}`（成功 = HTTP 200 且 `code == 0`）；
  `-batch` 的 `data = {item: [{thscode, timestamp, item: [报表记录, ...]}, ...]}`——
  每个代码一块，块内 `item[]` 是该代码的记录（按 `period_end` 降序）；块内元素块级
  `timestamp` 实测 = 该代码最新一期的 `period_end_ms`（**不是**响应时刻），本模块不落库
  （逐行已有 `period_end_ms` 原值）。某代码无数据时块内 `item: []`（正常语义，不是错误）。
- 失败分派全在 `FuyaoRestClient._request`：缺 `HITHINK_FINANCE_API_KEY` / 上游 `2003`
  → `FuyaoConfigError`（配置错误，不发后续请求）；`4001` 的 `rate_limited` 与缺失/未知
  `message` → 限流预算内有界退避；`daily_limited` → `FuyaoDailyLimitError` 立即致命
  （今日额度已上限，调用方据此停本轮）；网络错误与 `5xxx` → 网络预算内有界退避；其余
  `1xxx`/`2xxx` 不重试。节流与退避参数是 ADR 0024 的**未验证缺省**（待验证，见
  `qstock_core.runtime.fuyao` 模块头注）。

字段口径（**逐字照上游科目名落列，不重命名、不聚合、不换算口径**）：

- 业务列名 = 上游记录字段名原样（利润表 13 / 资产负债表 7 / 现金流量表 6，见
  `qstock_core.domain.fields` 的三个 `*_FIELDS` 元组）；
- **金额列上游给的是原币元**（`currency` 实测恒 `CNY`）→ 本映射层按 ADR 0006 统一
  `÷10000` 落**万元**（换算只发生在这里，工具层与 repository 不重复换算）；
- `basic_eps` 是**元/股**、不是金额 → **不套万元**，原值落库；
- `null` = 该期未披露 → 保持 NULL 不补零（实测银行股 `total_current_assets` 等为 null）；
- 元信息原值保留：`report_date_ms`（披露日）/ `period_end_ms`（报告期末）是毫秒戳、
  `currency`、`fiscal_year`、`fiscal_period`（`FY`/`Q1`–`Q4`）；
- `report_period` = `period_end_ms` 按东八区折算的 `yyyymmdd`（报告期末日，业务键成员）；
- `report_type` 落库一律取**入参**（本次请求的 `period`），不采信行内值；
- `ticker`、`period` 不另落列（`ticker` 可由 `thscode` 回推，`period` 即 `report_type`）；
- `source` 恒 `'fuyao'`（同花顺原始报表，没有第二个承载源）。
"""

import logging
import urllib.parse
from datetime import datetime, timedelta, timezone

from qstock_core.domain.errors import FetchError
from qstock_core.domain.fields import (
    BALANCE_SHEET_FIELDS,
    CASH_FLOW_STATEMENT_FIELDS,
    FINANCIAL_STATEMENTS,
    INCOME_STATEMENT_FIELDS,
)
from qstock_core.runtime.fuyao import BASE_URL, FuyaoRestClient, resolve_api_key
from qstock_core.runtime.fundamentals import FUYAO_STATEMENT_PATHS

from ._num import _int, _num, _wan
from .fuyao_adapter import _date_from_ms  # 同一个「毫秒戳 → 东八区 yyyymmdd」折算

log = logging.getLogger(__name__)

# 报表标识（顺序固定 = 一次执行里三个报表的请求顺序）：与 core 的
# `FUYAO_STATEMENT_PATHS` / `THS_STATEMENT_SECTIONS` 同名，一个端点 ↔ 一张事实表。
STATEMENTS = ("income", "balance", "cash_flow")
REPORT_TYPES = ("annual", "quarterly")

# 三个 `-batch` 端点：落库路径只用批量形态（`thscodes` 传 1 个代码同路径）。
STATEMENT_BATCH_PATHS = {
    key: f"{path}-batch" for key, path in FUYAO_STATEMENT_PATHS.items()
}

# 官方参数级上限（2026-12-20 一手探针核对，非实测结论）：批量 `thscodes` ≤10 个代码、
# `limit` 1..20（默认 4）。
# 区间模式（issue #342，2026-12-21 探针）：`start`/`end` = **毫秒戳（东八区）闭区间**，
# 跨度 ≤10 自然年（超限官方 `1003`，本模块在发请求前本地拒绝，不试探上游）；
# 与 `limit` **互斥**。
MAX_BATCH_CODES = 10
MAX_LIMIT = 20
DEFAULT_LIMIT = 4
MAX_WINDOW_YEARS = 10

SOURCE = "fuyao"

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
# 非金额列：每股收益是元/股，不套 ADR 0006 的万元换算；其余业务列全是金额。
_UNSCALED_FIELDS = frozenset({"basic_eps"})

_FIELDS_BY_STATEMENT = {
    "income": INCOME_STATEMENT_FIELDS,
    "balance": BALANCE_SHEET_FIELDS,
    "cash_flow": CASH_FLOW_STATEMENT_FIELDS,
}
# 报表 → 金额列元组（元 ÷10000 → 万元），由字段元组派生，避免两处维护。
AMOUNT_FIELDS = {
    statement: tuple(
        field
        for field in fields
        if field not in _META_FIELDS and field not in _UNSCALED_FIELDS
    )
    for statement, fields in _FIELDS_BY_STATEMENT.items()
}


def map_statement_items(
    items: list, statement: str, report_type: str
) -> dict:
    """上游报表记录 → 自有事实表行（`{"rows", "skipped", "reasons"}`）。

    - 业务键不成立的行**跳过并计数**（不伪造键）：缺 `thscode` 或 `period_end_ms`
      折算不出 `report_period`；
    - 金额列 `÷10000` 元→万元（ADR 0006），`basic_eps` 原值不换算，`null` 保持 None；
    - `report_type` 取入参（本次请求的 `period`），不采信行内值；
    - `source` 恒 `'fuyao'`。返回行 dict 的键集 = `FINANCIAL_STATEMENTS[statement][1]`。
    """
    if statement not in FINANCIAL_STATEMENTS:
        raise FetchError(
            f"fuyao 未知报表标识：{statement!r}（可选: {', '.join(STATEMENTS)}）"
        )
    _, fields = FINANCIAL_STATEMENTS[statement]
    amounts = AMOUNT_FIELDS[statement]
    rows: list[dict] = []
    reasons: dict[str, int] = {}

    def _skip(reason: str) -> None:
        reasons[reason] = reasons.get(reason, 0) + 1

    for item in items:
        if not isinstance(item, dict):
            _skip("not_object")
            continue
        thscode = str(item.get("thscode") or "").strip()
        if not thscode:
            _skip("missing_thscode")
            continue
        period_end_ms = _int(item.get("period_end_ms"))
        report_period = _date_from_ms(period_end_ms)
        if report_period is None:
            _skip("missing_period_end_ms")
            continue
        row: dict = {
            "thscode": thscode,
            "report_period": report_period,
            "report_type": report_type,
            "fiscal_year": _int(item.get("fiscal_year")),
            "fiscal_period": (
                str(item["fiscal_period"]).strip()
                if item.get("fiscal_period") is not None
                else None
            )
            or None,
            "period_end_ms": period_end_ms,
            "report_date_ms": _int(item.get("report_date_ms")),
            "currency": (
                str(item["currency"]).strip() if item.get("currency") is not None else None
            )
            or None,
            "source": SOURCE,
        }
        for field in fields:
            if field in _META_FIELDS:
                continue
            row[field] = _wan(item.get(field)) if field in amounts else _num(item.get(field))
        rows.append(row)
    return {"rows": rows, "skipped": sum(reasons.values()), "reasons": reasons}


def _batch_blocks(data: dict) -> list[dict] | None:
    """`-batch` 响应 `data` → 逐代码块列表；结构不符返回 None（不静默当空）。"""
    raw = data.get("item")
    if not isinstance(raw, list):
        return None
    return [block for block in raw if isinstance(block, dict)]


def _records_of(blocks: list[dict]) -> list[dict]:
    """逐代码块 → 扁平记录列表（块内 `item[]`；无内层 `item` 的块跳过）。

    内层结构不符（`item` 存在但不是列表）时记 log 并不收该块记录——它按「该代码无
    数据」处理会掩盖契约变形，故非空但非列表直接当形状不符由调用方按缺 `data.item`
    同一路径报错。
    """
    records: list[dict] = []
    for block in blocks:
        inner = block.get("item")
        if inner is None:
            continue
        if not isinstance(inner, list):
            raise FetchError(
                f"fuyao 报表 -batch 响应 data.item[] 的内层 item 不是列表"
                f"（thscode={block.get('thscode')!r}）：形状与契约不符，不静默当空"
            )
        records.extend(r for r in inner if isinstance(r, dict))
    return records


_CST = timezone(timedelta(hours=8))


def window_bounds_ms(start_date: str, end_date: str) -> tuple[int, int]:
    """`yyyymmdd` 闭区间 → 东八区 00:00:00 / 23:59:59 毫秒戳（区间模式入参）。

    对齐 2026-12-21 探针口径（`2025-01-01 00:00` → `1735660800000`、
    `2025-12-31 23:59:59` → `1767196799000`）。
    """
    start = datetime.strptime(start_date, "%Y%m%d").replace(tzinfo=_CST)
    end = datetime.strptime(end_date, "%Y%m%d").replace(
        hour=23, minute=59, second=59, tzinfo=_CST
    )
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)


def window_years(start_ms: int, end_ms: int) -> int:
    """闭区间毫秒戳覆盖的自然年数（按东八区折算 `yyyymmdd` 后取年份差 + 1）。"""
    start = _date_from_ms(start_ms)
    end = _date_from_ms(end_ms)
    if start is None or end is None:
        raise FetchError(
            f"fuyao 报表区间起点/终点毫秒戳非法：start={start_ms!r} end={end_ms!r}"
        )
    return int(end[:4]) - int(start[:4]) + 1


def validate_window_ms(start_ms, end_ms) -> tuple[int, int]:
    """区间参数校验 → `(start_ms, end_ms)`；越界在发请求之前以 `FetchError` 拒绝。

    规则：两端都必须是正整数毫秒戳；`end >= start`；覆盖自然年数 ≤ `MAX_WINDOW_YEARS`
    （官方上限 10 自然年，超限官方 `1003` —— 本模块本地拒绝，**不试探上游**）。
    """
    for name, value in (("start", start_ms), ("end", end_ms)):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise FetchError(
                f"fuyao 报表区间 {name} 必须是毫秒戳正整数（收到 {value!r}）："
                "8 位 yyyymmdd / 连字符日期都会被上游静默当空或报 1002，不猜格式"
            )
    if end_ms < start_ms:
        raise FetchError(
            f"fuyao 报表区间 end 早于 start（start={start_ms} end={end_ms}）"
        )
    years = window_years(start_ms, end_ms)
    if years > MAX_WINDOW_YEARS:
        raise FetchError(
            f"fuyao 报表区间跨度 {years} 自然年超过上限 {MAX_WINDOW_YEARS} 年"
            f"（start={start_ms} end={end_ms}）：发请求前拒绝，不试探上游 1003"
        )
    return start_ms, end_ms


class FuyaoFinancialsAdapter(FuyaoRestClient):
    """fuyao 三大报表落库源（`name="fuyao"`，issue #331 / Spec #309 D8）。

    只有 `fetch_batch` 一个业务方法：一次 `-batch` 请求（1..10 个 `thscodes`、单个
    `period`、`limit` 1..20）→ `{"rows", "skipped", "reasons", "request_id"}`。报表
    标识 × 报告类型 × 分批的循环在工具层（`tools_financials`），本类只负责一次请求与
    映射。缺 Key 在发任何请求之前解析（配置错误 `FuyaoConfigError`）。
    """

    name = SOURCE

    def fetch_batch(
        self,
        statement: str,
        report_type: str,
        codes,
        *,
        limit: int | None = None,
        start_ms: int | None = None,
        end_ms: int | None = None,
    ) -> dict:
        """一次 `-batch` 请求 → 落库行与采集元信息（语义见模块头注与类注释）。

        `codes` 是已带交易所后缀的 `thscode` 序列（1..10 个，不重复）。取数窗口两种互斥
        模式：`limit`（1..20，缺省 4）或 `start_ms`/`end_ms`（毫秒戳东八区闭区间，须成对、
        跨度 ≤10 自然年，**与 limit 互斥**）。参数越界/混用在发请求之前以 `FetchError`
        拒绝（不猜上游行为、不试探 `1003`/`1004`）。响应缺 `data` / `data.item` →
        `FetchError`（不静默当空）；块内 `item: []` 是该代码无数据（正常）。
        """
        if statement not in STATEMENTS:
            raise FetchError(
                f"fuyao 未知报表标识：{statement!r}（可选: {', '.join(STATEMENTS)}）"
            )
        if report_type not in REPORT_TYPES:
            raise FetchError(
                f"fuyao 未知报告类型：{report_type!r}（可选: {', '.join(REPORT_TYPES)}）"
            )
        code_list = [str(code).strip() for code in codes]
        if not code_list or any(not code for code in code_list):
            raise FetchError("fuyao 报表请求缺少 thscodes（至少 1 个代码）")
        if len(set(code_list)) != len(code_list):
            raise FetchError(
                f"fuyao 报表请求 thscodes 有重复代码（{len(code_list)} 个）："
                "重复代码占额度，调用方先去重再分批"
            )
        if len(code_list) > MAX_BATCH_CODES:
            raise FetchError(
                f"fuyao 报表请求 thscodes={len(code_list)} 超过官方上限 {MAX_BATCH_CODES}"
                "：调用方先分批"
            )
        window = start_ms is not None or end_ms is not None
        if window:
            if start_ms is None or end_ms is None:
                raise FetchError(
                    "fuyao 报表区间 start/end 必须成对（半开区间官方 1004，不接受）"
                )
            if limit is not None:
                raise FetchError(
                    "fuyao 报表 limit 与 start/end 互斥（混用官方 1004）：一次请求只能选一种窗口"
                )
            start_ms, end_ms = validate_window_ms(start_ms, end_ms)
        else:
            if limit is None:
                limit = DEFAULT_LIMIT
            if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
                raise FetchError(
                    f"fuyao 报表请求 limit={limit!r} 越界（官方 1..{MAX_LIMIT}）"
                )
        api_key = resolve_api_key(self._api_key)  # 配置错误：发任何请求之前就抛
        query: dict = {"thscodes": ",".join(code_list), "period": report_type}
        if window:
            query["start"] = start_ms
            query["end"] = end_ms
            window_context = f" window={start_ms}..{end_ms}"
        else:
            query["limit"] = limit
            window_context = f" limit={limit}"
        params = urllib.parse.urlencode(query)
        url = f"{BASE_URL}{STATEMENT_BATCH_PATHS[statement]}?{params}"
        payload = self._request(
            api_key,
            url,
            context=(
                f"statement={statement} period={report_type} codes={len(code_list)}"
                f"{window_context}"
            ),
        )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise FetchError(
                f"fuyao 报表响应缺 data（statement={statement} period={report_type}）："
                "无法确认报表内容，不静默当空"
            )
        blocks = _batch_blocks(data)
        if blocks is None:
            raise FetchError(
                f"fuyao 报表响应缺 data.item（statement={statement} "
                f"period={report_type}）：无法确认报表内容，不静默当空"
            )
        mapped = map_statement_items(_records_of(blocks), statement, report_type)
        if mapped["skipped"]:
            log.warning(
                "fuyao 报表（%s/%s）跳过 %d 行业务键不成立记录：%s",
                statement, report_type, mapped["skipped"], mapped["reasons"],
            )
        request_id = payload.get("request_id")
        return {
            "rows": mapped["rows"],
            "skipped": mapped["skipped"],
            "reasons": mapped["reasons"],
            "request_id": str(request_id) if request_id else None,
        }


__all__ = [
    "STATEMENTS",
    "REPORT_TYPES",
    "STATEMENT_BATCH_PATHS",
    "MAX_BATCH_CODES",
    "MAX_LIMIT",
    "DEFAULT_LIMIT",
    "MAX_WINDOW_YEARS",
    "window_bounds_ms",
    "window_years",
    "validate_window_ms",
    "SOURCE",
    "AMOUNT_FIELDS",
    "FuyaoFinancialsAdapter",
    "map_statement_items",
]
