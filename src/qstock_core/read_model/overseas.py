"""共享只读查询：`query_overseas_daily`（海外收盘锚点 `overseas_daily` 只读面）。

issue #440（Spec #431 T6，ADR 0038）：只读 `overseas_daily`，不触发上游、不写库、
不执行任何 DDL、不需要 baostock 实例租约。数据库连接只经 MCP 的 `MCP_PG_DSN`
作用域（缺失返回统一配置错误、不回退 `PG_DSN`）。

契约：
- `codes`：缺省全部 23 只固定白名单（`qstock_core.domain.overseas`）；传入非白名单
  代码或空列表是参数错误（不静默过滤）；规范大写（输入大小写不敏感、去重）。
- `start_date`/`end_date`：闭区间，`yyyymmdd` 或 `yyyy-mm-dd` 规范化为 `yyyymmdd`；
  可单独给出，同时给出须 `start_date <= end_date`。
- `limit`：缺省 200、上限 1000；选最近 `limit` 行后按 `instrument_code, trade_date`
  升序返回（行序契约固定升序）。空结果 `count:0` 非错误。
- 返回原始行字段：`instrument_code`、`asset_type`、`trade_date`、`open`/`high`/
  `low`/`close`、`pre_close`、`change_percent`、`volume`（股）、`amount`（万美元，
  上游美元成交额 ÷10000；ADR 0006 万元单位、币种 USD、不换算人民币）、
  `quote_time`（UTC ISO 字符串；日 K 回补行为 null）、`source`、`fetch_method`、
  `fetched_at`（UTC ISO 字符串）。价格保留原始不复权价（股票/ETF 美元、指数点位）。
- 日期元信息（保守披露，不得把库内旧行说成昨夜新收盘）：
  - `latest_trade_date`：本次查询范围内（所选白名单代码 + 日期区间）的库内最新
    美股交易日 `yyyymmdd`；无行时 `null`。
  - `is_latest_expected`：三态 `true`/`false`/`null`。官方美股节假日与提前收盘
    日历**未完整接入**（未验证），只有以下情形给确定值：
    * `true`：当前美东周末（周六/周日）且最新为周五，或当前美东工作日已过常规
      收盘 16:00 ET 且最新为当日；库内有该日行即上游自证为交易日；
    * `false`：库内存在比本次最新更晚的交易日行（所选代码/区间滞后于库内其他
      白名单数据，有正证据表明不是最新）；
    * `null`：无法确认（空结果、最新早于当前可能已收盘工作日——可能是美股节假日
      休市也可能是采集滞后、美东工作日 16:00 前（含提前收盘边界）、或最新日期晚于
      当前美东日期等）。`null` 一律不视为已确认的「昨夜新收盘」。
  - `lag_note`：固定说明时点/滞后/是否可能与休市或提前收盘有关，并声明节假日/
    提前收盘日历未接入的保守口径。`date_basis` 回显判定所用美东时点与依据。
"""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from qstock_core.domain.output import error as _error
from qstock_core.domain.overseas import OVERSEAS_ASSET_TYPES, OVERSEAS_CODES
from qstock_core.read_model.repository import (
    select_overseas_daily_rows,
    select_overseas_latest_trade_date,
)
from qstock_core.runtime.db import connect
from qstock_core.utils.dates import normalize_date

# 缺省 200（23 只白名单约覆盖最近 8 个交易日）；上限 1000 防止一次拉取过量历史。
DEFAULT_OVERSEAS_LIMIT = 200
MAX_OVERSEAS_LIMIT = 1000
AMOUNT_UNIT = "万美元"
VOLUME_UNIT = "股"
PRICE_BASIS = (
    "未复权原始价：股票/ETF 为美元原价、指数为点位，不换算人民币"
)
UNITS_NOTE = (
    "价格保留上游原币原值（不复权、不换算人民币）；volume 为股（ADR 0008）；"
    "amount 为万美元（上游美元成交额 ÷10000，遵循 ADR 0006 万元单位、币种 USD、"
    "不换算人民币）；指数行 volume/amount 恒 NULL；daily_k 回补行 "
    "pre_close/change_percent/quote_time 恒 NULL（不以相邻不复权收盘硬算）"
)

US_EASTERN = ZoneInfo("America/New_York")
REGULAR_CLOSE_ET = time(16, 0)

# 日期元信息口径声明（响应回显，避免消费方把 null 当已确认）
DATE_BASIS_NOTE = (
    "官方美股节假日日历与提前收盘日历未完整接入（待验证）；is_latest_expected "
    "为三态：true 仅按工作日+常规收盘 16:00 ET（周末跳过）或库内有当日行确认；"
    "false 仅当库内存在更晚交易日行的正证据；null 为待确认（可能休市/提前收盘/"
    "采集滞后等），一律不视为已确认的昨夜新收盘。不硬编码猜测美股节假日日期。"
)

_FLOAT_FIELDS = ("open", "high", "low", "close", "pre_close", "change_percent", "amount")
_DATETIME_FIELDS = ("quote_time", "fetched_at")


def _normalize_codes(codes) -> list[str]:
    """规范大写并校验固定 23 只白名单；非白名单/空列表抛 ValueError。"""
    if codes is None:
        return list(OVERSEAS_CODES)
    if isinstance(codes, str):
        raw = codes.split(",")
    elif isinstance(codes, (list, tuple)):
        raw = list(codes)
    else:
        raise ValueError(
            f"codes 须为字符串列表（缺省全部 {len(OVERSEAS_CODES)} 只白名单）: {codes!r}"
        )
    seen: set[str] = set()
    out: list[str] = []
    unknown: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValueError(f"codes 元素须为字符串: {item!r}")
        code = item.strip().upper()
        if not code:
            continue
        if code not in OVERSEAS_ASSET_TYPES:
            unknown.append(code)
            continue
        if code not in seen:
            seen.add(code)
            out.append(code)
    if unknown:
        raise ValueError(
            f"非海外白名单代码: {', '.join(sorted(set(unknown)))}"
            f"（固定白名单 {len(OVERSEAS_CODES)} 只: {', '.join(OVERSEAS_CODES)}）"
        )
    if not out:
        raise ValueError(
            f"海外代码列表为空（需要白名单子集；缺省为全部 {len(OVERSEAS_CODES)} 只）"
        )
    return out


def _serialize_row(row: dict) -> dict:
    out = dict(row)
    for field in _FLOAT_FIELDS:
        value = out.get(field)
        out[field] = float(value) if value is not None else None
    if out.get("volume") is not None:
        out["volume"] = int(out["volume"])
    for field in _DATETIME_FIELDS:
        value = out.get(field)
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            out[field] = value.astimezone(timezone.utc).isoformat()
        elif value is not None:
            out[field] = str(value)
    return out


def _prev_weekday(day: date) -> date:
    day = day - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _date_metadata(
    *,
    latest: str | None,
    global_latest: str | None,
    now: datetime,
) -> tuple[str | None, bool | None, str, dict]:
    if now.tzinfo is None:
        utc_now = now.replace(tzinfo=timezone.utc)
    else:
        utc_now = now.astimezone(timezone.utc)
    ny_now = utc_now.astimezone(US_EASTERN)
    today = ny_now.date()
    today_s = today.strftime("%Y%m%d")
    ny_time = ny_now.strftime("%H:%M")
    checked_at = utc_now.isoformat()
    basis = {
        "checked_at_utc": checked_at,
        "ny_date": today_s,
        "ny_time": ny_time,
        "regular_close_et": "16:00",
        "holiday_calendar_integrated": False,
        "early_close_calendar_integrated": False,
        "calendar_verified": False,
        "latest_trade_date_scope": (
            "所选白名单代码 + start_date/end_date 范围内的库内最新美股交易日"
            "（不受 limit 截断）"
        ),
        "global_latest_trade_date": global_latest,
        "conservative_note": DATE_BASIS_NOTE,
    }
    if latest is None:
        return (
            None,
            None,
            "所选白名单代码/日期范围内无 overseas_daily 行（不猜测最近交易日；"
            "不把任何旧行当昨夜新收盘；是否尚未采集待确认）。",
            basis,
        )

    if global_latest is not None and latest < global_latest:
        return (
            latest,
            False,
            f"本次最新美股交易日为 {latest}，早于库内白名单最新 {global_latest}"
            "（库内已有更晚交易日数据）；该结果不是最新美股收盘，存在滞后/未覆盖。"
            "官方美股节假日/提前收盘日历未完整接入，仅回显库内正证据，不宣称"
            "其他日期为已确认昨夜新收盘。",
            basis,
        )

    if latest > today_s:
        return (
            latest,
            None,
            f"库内最新 {latest} 晚于当前美东日期 {today_s} {ny_time}；"
            "日期/时钟待确认，不判定为最近已收盘美股交易日，也不视为昨夜新收盘。",
            basis,
        )

    if today.weekday() >= 5:
        friday = _prev_weekday(today).strftime("%Y%m%d")
        if latest == friday:
            return (
                latest,
                True,
                f"当前美东 {today_s} {ny_time} 为周末（周六/周日）美股休市；"
                f"库内最新 {latest} 为休市前最后一个工作日（周五）收盘，"
                f"视为最近已收盘美股交易日（非昨夜新收盘：周末休市）。"
                "官方节假日/提前收盘日历未完整接入，仅按周末休市规则保守确认。",
                basis,
            )
        return (
            latest,
            None,
            f"库内最新 {latest} 早于当前美东周末前周五 {friday}；"
            "可能周五为美股节假日休市或采集滞后，官方节假日与提前收盘日历未完整"
            f"接入，待确认；不将 {latest} 视为已确认的昨夜新收盘。",
            basis,
        )

    prev_weekday = _prev_weekday(today).strftime("%Y%m%d")
    if ny_now.time() >= REGULAR_CLOSE_ET:
        if latest == today_s:
            return (
                latest,
                True,
                f"当前美东 {today_s} {ny_time} 已过常规收盘 16:00 ET；"
                f"库内最新 {latest} 为当日正式收盘，视为最近已收盘美股交易日。"
                "提前收盘日实际收盘时刻以行内 quote_time 为准（照实存储）；"
                "官方节假日日历未完整接入，此判定按工作日+常规收盘时点保守给出。",
                basis,
            )
        if latest == prev_weekday:
            return (
                latest,
                None,
                f"当前美东 {today_s} {ny_time} 已过常规收盘 16:00 ET，但库内最新为"
                f"前一工作日 {latest}（当日 {today_s} 无行）；可能当日为美股节假日"
                f"休市（官方日历未接入）或采集滞后，待确认；不将 {latest} 视为"
                "已确认的昨夜新收盘。",
                basis,
            )
        return (
            latest,
            None,
            f"库内最新 {latest} 早于当前美东日期 {today_s} 的前一工作日"
            f" {prev_weekday}；可能美股节假日休市、提前收盘边界或采集滞后，"
            "官方节假日与提前收盘日历未完整接入，待确认；"
            f"不将 {latest} 视为已确认的昨夜新收盘。",
            basis,
        )

    # 美东工作日、16:00 ET 前：存在提前收盘日（如 13:00 ET）边界与节假日不确定性
    if latest == today_s:
        return (
            latest,
            None,
            f"当前美东 {today_s} {ny_time} 尚未到常规收盘 16:00 ET；"
            f"库内已有美东当日行 {latest}（可能为提前收盘日，实际以行内 quote_time "
            "为准；或未收盘/异常数据待核对）；官方节假日与提前收盘日历未完整接入，"
            "保守不判定为已确认的昨夜新收盘。",
            basis,
        )
    if latest == prev_weekday:
        return (
            latest,
            None,
            f"当前美东 {today_s} {ny_time} 尚未到常规收盘 16:00 ET；"
            f"库内最新为前一工作日 {latest}。若当日为提前收盘日（如 13:00 ET，"
            "官方日历未一手核验）可能已有更新收盘，或当日休市；官方日历未接入，"
            f"保守待确认，不将 {latest} 称为昨夜新收盘。",
            basis,
        )
    return (
        latest,
        None,
        f"库内最新 {latest} 早于当前美东日期 {today_s} 的前一工作日 {prev_weekday}；"
        "可能美股节假日休市、提前收盘边界或采集滞后，官方节假日与提前收盘日历"
        "未完整接入，待确认；"
        f"不将 {latest} 视为已确认的昨夜新收盘。",
        basis,
    )


def query_overseas_daily(
    codes=None,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = DEFAULT_OVERSEAS_LIMIT,
    *,
    now: datetime | None = None,
) -> dict:
    """只读 `overseas_daily` 原始行与保守日期元信息（纯读、零上游、零写）。"""
    tool = "query_overseas_daily"
    params = {
        "codes": codes,
        "start_date": start_date,
        "end_date": end_date,
        "limit": limit,
    }
    try:
        selected = _normalize_codes(codes)
    except ValueError as exc:
        return _error(tool, params, str(exc), error_kind="invalid_args")
    normalized_start: str | None = None
    normalized_end: str | None = None
    if start_date is not None:
        try:
            normalized_start = normalize_date(start_date)
        except ValueError as exc:
            return _error(tool, params, str(exc), error_kind="invalid_args")
    if end_date is not None:
        try:
            normalized_end = normalize_date(end_date)
        except ValueError as exc:
            return _error(tool, params, str(exc), error_kind="invalid_args")
    if (
        normalized_start is not None
        and normalized_end is not None
        and normalized_start > normalized_end
    ):
        return _error(
            tool,
            params,
            f"start_date({normalized_start}) 晚于 end_date({normalized_end})",
            error_kind="invalid_args",
        )
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        return _error(
            tool, params, f"limit 必须为正整数: {limit!r}", error_kind="invalid_args"
        )
    if limit > MAX_OVERSEAS_LIMIT:
        return _error(
            tool,
            params,
            f"limit 超过上限 {MAX_OVERSEAS_LIMIT}: {limit}",
            error_kind="invalid_args",
        )

    conn, err = connect()
    if err:
        return _error(tool, params, err)
    try:
        raw_rows = select_overseas_daily_rows(
            conn,
            selected,
            start=normalized_start,
            end=normalized_end,
            limit=limit,
        )
        latest = select_overseas_latest_trade_date(
            conn,
            selected,
            start=normalized_start,
            end=normalized_end,
        )
        global_latest = select_overseas_latest_trade_date(conn)
    except Exception as exc:  # noqa: BLE001 - 工具层收敛为自描述错误
        return _error(
            tool, params, f"海外收盘查询失败：{exc}", error_kind="query_failed"
        )
    finally:
        conn.close()

    rows = [_serialize_row(row) for row in raw_rows]
    checked_now = now if now is not None else datetime.now(timezone.utc)
    latest_trade_date, is_latest_expected, lag_note, date_basis = _date_metadata(
        latest=latest,
        global_latest=global_latest,
        now=checked_now,
    )
    return {
        "status": "ok",
        "tool": tool,
        "params": params,
        "codes": selected,
        "range": {"start": normalized_start, "end": normalized_end},
        "limit": limit,
        "amount_unit": AMOUNT_UNIT,
        "volume_unit": VOLUME_UNIT,
        "price_basis": PRICE_BASIS,
        "units_note": UNITS_NOTE,
        "count": len(rows),
        "rows": rows,
        "latest_trade_date": latest_trade_date,
        "is_latest_expected": is_latest_expected,
        "lag_note": lag_note,
        "date_basis": date_basis,
    }
