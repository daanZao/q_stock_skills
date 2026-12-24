"""新浪海外收盘适配器（issue #436，Spec #431 T5，ADR 0038）。

唯一自动源 = 新浪（纯公开、零配额/无密钥、不占 baostock 租约/额度与妙想配额）：

- 报价：`hq.sinajs.cn/list=gb_...` 批量报价（**必须带
  `Referer: https://finance.sina.com.cn`**，缺省 403）；1 次请求覆盖所选白名单。
  字段位（2026-12-24 15:28–15:35 CST 单轮探针，23 只）：`f1` 收盘、`f2` 官方
  涨跌幅（百分点）、`f3` 北京时间刷新戳（**只作 f25 年份参照，不作交易日依据**）、
  `f5/f6/f7` 开/高/低（4 位小数）、`f10` 成交量（股）、`f25` 常规收盘美东时间
  （如 `Dec 23 04:00PM EST`）、`f26` 官方昨收。报价响应不含成交额字段 → `amount`
  置 None（不伪造）。
- 日 K：`US_MinKService.getDailyK?symbol=<...>`（单票一次返回全历史；`num/count`
  截断参数实测无效，不传）；行字段 `d`（交易日）/`o`/`h`/`l`/`c`/`v`/`a`（不复权
  原始价/成交量/美元成交额）。指数符号点前缀：`.sox`/`.ixic`/`.inx`/`.hxc`，
  个股/ETF 为规范代码小写裸码（`nvda`/`iwm`）。
- 坑位：`gb_hxc` 是另一只证券（金龙必须 `gb_$hxc`）、`gb_spx` 为空（标普用
  `gb_inx`）；映射只在本模块，绝不入业务键。

单位口径（换算只在映射层，ADR 0006/0008）：
- 价格为美元/点位原值（不复权、不换算人民币）；`volume` 为股（0/缺失→NULL）；
- `amount` 为上游美元成交额 ÷10000 → **万美元**（币种仍为 USD、不换算人民币）；
  0/缺失→NULL；
- **指数行 `volume`/`amount` 恒 NULL**（上游 `.sox`/`.hxc` 恒 0 或与快照不一致，
  不落 0 冒充成交）；
- 日 K 回补行 `pre_close`/`change_percent`/`quote_time` 恒 NULL（上游日 K 无官方
  昨收/涨跌幅/时刻列；**禁止用相邻不复权收盘硬算**——拆股日会产生 −90% 假跌幅）；
- 报价行 `quote_time` 由 `f25` 正则解析（12 小时制 + 月日）后挂
  `ZoneInfo("America/New_York")` 再转 UTC；**禁止 `strptime("%Z")` 固定 UTC−5**
  （夏令时会错 1 小时）；提前收盘日照实存（如 13:00 ET → 18:00 UTC）；
- `trade_date` 取 `f25` 美东日期的 `yyyymmdd`（报价行）或日 K `d`（回补行），
  **禁止用 A 股交易日或「A 股日 −1 自然日」推算**。

数据源纪律（旁注；AGENTS.md / Spec §4.5）：
- 实测记录：2026-12-24 15:28–15:35 / 15:55 CST 单轮探针（`docs/research/
  2026-12-24-overseas-close-source-probe.md` 分支 `research/overseas-close-source`）：
  `hq.sinajs.cn` 1 次批量报价 0.33s 取全 19 码；23 只串行日 K（相邻 ≥1s）全部
  成功、末日均为 `2026-12-23`。**单轮样本不外推长期可用性/限流/TPS**。
- 本适配器缺省参数（保守、**待验证**）：串行、单线程、相邻请求最短间隔
  `SINA_OVERSEAS_MIN_INTERVAL_S = 1.0` 秒（用户/任务要求的保守缺省，不是官方值；
  长期限流、日额度、并发上限均未验证）；**不做单请求重试**（失败由核心层逐标的
  记 `partial_error`，连续 3 个连接级失败由核心层熔断停轮）。
"""

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from qstock_core.domain.errors import FetchError
from qstock_core.domain.overseas import OVERSEAS_ASSET_TYPES, OVERSEAS_CODES
from ._num import _num

NEW_YORK = ZoneInfo("America/New_York")

SINA_QUOTE_URL = "https://hq.sinajs.cn/list="
SINA_DAILY_K_URL = (
    "https://stock.finance.sina.com.cn/usstock/api/json_v2.php/"
    "US_MinKService.getDailyK"
)
SINA_OVERSEAS_TIMEOUT_S = 20
# 上游校验 Referer，缺失实测 403（#419 探针）
SINA_OVERSEAS_QUOTE_HEADERS = {
    "Referer": "https://finance.sina.com.cn",
    "User-Agent": "Mozilla/5.0",
}
SINA_OVERSEAS_DAILY_K_HEADERS = {"User-Agent": "Mozilla/5.0"}

# 缺省串行间隔：2026-12-24 单轮 23 只日 K 探针用 ≥1s；长期限流/TPS **待验证**。
SINA_OVERSEAS_MIN_INTERVAL_S = 1.0

# 报价上游符号（`gb_` 前缀）：指数/标普/金龙特例按 #419 实测；
# 个股/ETF 用 `gb_` + 规范代码小写。`gb_hxc`/`gb_spx` 不在映射内。
OVERSEAS_QUOTE_SYMBOLS = {
    code: f"gb_{code.lower()}" for code in OVERSEAS_CODES
}
OVERSEAS_QUOTE_SYMBOLS.update(
    {"SOX": "gb_sox", "IXIC": "gb_ixic", "SPX": "gb_inx", "HXC": "gb_$hxc"}
)

# 日 K 上游符号：指数点前缀（`.sox`/`.ixic`/`.inx`/`.hxc`），个股/ETF 小写裸码。
OVERSEAS_KLINE_SYMBOLS = {
    code: code.lower() for code in OVERSEAS_CODES
}
OVERSEAS_KLINE_SYMBOLS.update(
    {"SOX": ".sox", "IXIC": ".ixic", "SPX": ".inx", "HXC": ".hxc"}
)

_QUOTE_SYMBOL_TO_CODE = {v: k for k, v in OVERSEAS_QUOTE_SYMBOLS.items()}
_F25_RE = re.compile(
    r"^\s*([A-Z][a-z]{2})\s+(\d{1,2})\s+(\d{1,2}):(\d{2})\s*([AaPp][Mm])\s+"
    r"(EST|EDT|ET)\s*$"
)
_MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}


def _reference_date(reference) -> date:
    """把参照值（yyyymmdd / yyyy-mm-dd / date / datetime）转成 date。"""
    if reference is None:
        return datetime.now(timezone.utc).astimezone(NEW_YORK).date()
    if isinstance(reference, datetime):
        return reference.astimezone(NEW_YORK).date() if reference.tzinfo else reference.date()
    if isinstance(reference, date):
        return reference
    s = str(reference).strip()
    if "-" in s:
        digits = s.replace("-", "")[:8]
    else:
        digits = s[:8]
    try:
        return datetime.strptime(digits, "%Y%m%d").date()
    except ValueError as e:
        raise ValueError(f"无法识别的参照日期: {reference!r}") from e


def parse_quote_time(f25: str, reference=None) -> datetime:
    """解析新浪报价 `f25`（如 `Dec 23 04:00PM EST`）→ UTC aware datetime。

    12 小时制 + 月日解析后挂 `ZoneInfo("America/New_York")`（按日期自动处理
    EST/EDT），禁止固定 UTC−5；年份由 `reference`（报价行取 `f3` 北京刷新日，
    仅作年份锚点、不作交易日依据）确定，若候选日期晚于参照日超过 1 天（跨年
    边界如北京 1/1 取到美东 12/31）回退一年。上游尾缀 EST/EDT 仅作格式校验，
    偏移一律由 ZoneInfo 决定。
    """
    m = _F25_RE.match(str(f25 or ""))
    if not m:
        raise ValueError(f"无法解析的 f25 报价时间: {f25!r}")
    month_name, day_s, hour_s, minute_s, ampm, _tz_name = m.groups()
    month = _MONTHS.get(month_name)
    if month is None:
        raise ValueError(f"无法解析的 f25 月份: {f25!r}")
    day = int(day_s)
    hour = int(hour_s)
    minute = int(minute_s)
    if hour < 1 or hour > 12 or minute < 0 or minute > 59:
        raise ValueError(f"非法的 f25 时间: {f25!r}")
    ampm_u = ampm.upper()
    hour24 = hour % 12 + (12 if ampm_u == "PM" else 0)
    ref = _reference_date(reference)
    try:
        candidate = datetime(ref.year, month, day, hour24, minute, tzinfo=NEW_YORK)
    except ValueError as e:
        raise ValueError(f"非法的 f25 日期: {f25!r}") from e
    if candidate.date() > date.fromordinal(ref.toordinal() + 1):
        try:
            candidate = datetime(
                ref.year - 1, month, day, hour24, minute, tzinfo=NEW_YORK
            )
        except ValueError as e:
            raise ValueError(f"非法的 f25 日期: {f25!r}") from e
    return candidate.astimezone(timezone.utc)


def _parse_f3_reference(f3: str | None) -> date | None:
    """`f3` 北京时间刷新戳仅取年份参照（不用于交易日/业务日期）。"""
    s = str(f3 or "").strip()
    if len(s) < 8 or not s[:4].isdigit():
        return None
    try:
        digits = s[:10].replace("-", "")
        return datetime.strptime(digits[:8], "%Y%m%d").date()
    except ValueError:
        return None


def _normalize_volume(value, asset_type: str) -> int | None:
    if asset_type == "index":
        return None
    n = _num(value)
    if n is None or n <= 0:
        return None
    return int(n)


def _normalize_amount(value, asset_type: str) -> float | None:
    if asset_type == "index":
        return None
    n = _num(value)
    if n is None or n <= 0:
        return None
    return n


def _map_quote_row(code: str, fields: list[str]) -> dict:
    asset_type = OVERSEAS_ASSET_TYPES[code]
    if len(fields) < 27:
        raise ValueError(f"报价字段数不足（{len(fields)} < 27）")
    close = _num(fields[1])
    open_ = _num(fields[5])
    high = _num(fields[6])
    low = _num(fields[7])
    if any(v is None or v <= 0 for v in (open_, high, low, close)):
        raise ValueError("报价 OHLC 缺失或非正数")
    quote_time = parse_quote_time(
        fields[25], reference=_parse_f3_reference(fields[3])
    )
    trade_date = quote_time.astimezone(NEW_YORK).strftime("%Y%m%d")
    pre_close = _num(fields[26])
    if pre_close is not None and pre_close <= 0:
        pre_close = None
    return {
        "instrument_code": code,
        "asset_type": asset_type,
        "trade_date": trade_date,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "pre_close": pre_close,
        "change_percent": _num(fields[2]),
        "volume": _normalize_volume(fields[10], asset_type),
        "amount": None,  # 报价响应无成交额字段，不伪造
        "quote_time": quote_time,
        "source": "sina",
        "fetch_method": "quote",
    }


def parse_sina_overseas_quotes(text: str, reference=None) -> dict:
    """新浪海外批量报价响应 → `{"rows": [...], "errors": {code: reason}}`（纯函数）。

    空报价行/未知符号（含坑位 `gb_hxc`/`gb_spx`）忽略（缺失由调用方按未返回处理）；
    已知符号但字段数不足/OHLC 非正数/f25 不可解析 → 该 code 进 `errors`，不臆造行。
    """
    rows: list[dict] = []
    errors: dict[str, str] = {}
    for stmt in str(text or "").split(";"):
        stmt = stmt.strip()
        if not stmt or "=" not in stmt:
            continue
        head, _, rest = stmt.partition("=")
        head = head.strip()
        if not head.startswith("var hq_str_"):
            continue
        symbol = head[len("var hq_str_"):].strip()
        code = _QUOTE_SYMBOL_TO_CODE.get(symbol)
        if code is None:
            continue  # 未请求/坑位符号不落库
        payload = rest.strip()
        if payload.endswith('"'):
            payload = payload[:-1]
        payload = payload.strip('"').strip()
        if not payload:
            continue  # 空报价（无数据）不是错误，也不伪造行
        fields = payload.split(",")
        try:
            row = _map_quote_row(code, fields)
        except ValueError as exc:
            errors[code] = str(exc)
            continue
        if reference is not None:
            # 测试可显式固定年份参照（缺省按 f3）
            try:
                qt = parse_quote_time(fields[25], reference=reference)
                row["quote_time"] = qt
                row["trade_date"] = qt.astimezone(NEW_YORK).strftime("%Y%m%d")
            except ValueError as exc:
                errors[code] = str(exc)
                continue
        rows.append(row)
    return {"rows": rows, "errors": errors}


def _extract_json_array(text: str):
    """去掉 JS 变量/JSONP 包装，提取数组 JSON。"""
    s = str(text or "").strip()
    start = s.find("[")
    end = s.rfind("]")
    if start < 0 or end < start:
        raise FetchError("新浪海外日K响应不是数组形态")
    try:
        return json.loads(s[start : end + 1])
    except json.JSONDecodeError as e:
        raise FetchError(f"新浪海外日K返回非法 JSON: {e}") from e


def parse_sina_overseas_daily_k(text: str, instrument_code: str) -> dict:
    """新浪海外日 K 响应 → `{"rows", "invalid_rows", "raw_rows"}`（纯函数）。

    行键 `d/o/h/l/c/v/a`；只保留有效行（日期可解析、OHLC 均 > 0），无效行计数
    `invalid_rows` 不落库；同日期重复行 last-wins 去重；价格不复权原值，`a` 美元
    ÷10000 → 万美元；指数行 `volume`/`amount` 恒 NULL；`v`/`a` 为 0/缺失 → NULL；
    `pre_close`/`change_percent`/`quote_time` 恒 NULL（日 K 无官方昨收/涨跌幅/时刻）。
    """
    code = str(instrument_code or "").strip().upper()
    asset_type = OVERSEAS_ASSET_TYPES.get(code)
    if asset_type is None:
        raise ValueError(f"未知海外代码: {instrument_code!r}")
    payload = _extract_json_array(text)
    if not isinstance(payload, list):
        raise FetchError("新浪海外日K返回非数组")
    valid: dict[str, dict] = {}
    invalid = 0
    for item in payload:
        if not isinstance(item, dict):
            invalid += 1
            continue
        raw_date = item.get("d")
        try:
            day = str(raw_date).strip().replace("-", "")
            if len(day) != 8 or not day.isdigit():
                raise ValueError
            trade_date = datetime.strptime(day, "%Y%m%d").strftime("%Y%m%d")
        except (TypeError, ValueError):
            invalid += 1
            continue
        open_ = _num(item.get("o"))
        high = _num(item.get("h"))
        low = _num(item.get("l"))
        close = _num(item.get("c"))
        if any(v is None or v <= 0 for v in (open_, high, low, close)):
            invalid += 1
            continue
        volume = _normalize_volume(item.get("v"), asset_type)
        raw_amount = _num(item.get("a"))
        amount = (
            None
            if asset_type == "index" or raw_amount is None or raw_amount <= 0
            else raw_amount / 1e4
        )
        valid[trade_date] = {
            "instrument_code": code,
            "asset_type": asset_type,
            "trade_date": trade_date,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "pre_close": None,
            "change_percent": None,
            "volume": volume,
            "amount": amount,
            "quote_time": None,
            "source": "sina",
            "fetch_method": "daily_k",
        }
    rows = [valid[d] for d in sorted(valid)]
    return {"rows": rows, "invalid_rows": invalid, "raw_rows": len(payload)}


def _http_get_text(url: str, headers: dict) -> str:
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=SINA_OVERSEAS_TIMEOUT_S) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raise FetchError(f"新浪海外接口 HTTP 错误：status={e.code}") from e
    except Exception as e:  # noqa: BLE001 - URLError/超时/TLS 断连等传输错误
        raise FetchError(f"新浪海外接口传输错误：{e}") from e
    return raw.decode("gbk", errors="replace")


class SinaOverseasAdapter:
    """新浪海外收盘唯一适配器（报价 + 日 K；串行节流、无重试）。"""

    name = "sina"

    def __init__(self, sleep=None, min_interval_s: float = SINA_OVERSEAS_MIN_INTERVAL_S):
        self._sleep = sleep if sleep is not None else time.sleep
        self._min_interval_s = min_interval_s
        self.requests = 0

    def _pace(self) -> None:
        # 上一请求完成后至少间隔 min_interval_s 再发下一请求（保守可测）
        if self.requests:
            self._sleep(self._min_interval_s)
        self.requests += 1

    def fetch_overseas_quotes(self, codes) -> dict:
        """1 次批量报价；`codes` 为白名单规范代码序列。"""
        symbols = []
        for code in codes:
            code = str(code).strip().upper()
            if code not in OVERSEAS_QUOTE_SYMBOLS:
                raise ValueError(f"未知海外代码: {code!r}")
            symbols.append(OVERSEAS_QUOTE_SYMBOLS[code])
        url = SINA_QUOTE_URL + ",".join(symbols)
        self._pace()
        text = _http_get_text(url, SINA_OVERSEAS_QUOTE_HEADERS)
        return parse_sina_overseas_quotes(text)

    def fetch_overseas_daily_k(self, instrument_code: str) -> dict:
        """逐标的日 K（一次返回全历史）；`instrument_code` 为白名单规范代码。"""
        code = str(instrument_code).strip().upper()
        symbol = OVERSEAS_KLINE_SYMBOLS.get(code)
        if symbol is None:
            raise ValueError(f"未知海外代码: {instrument_code!r}")
        params = urllib.parse.urlencode({"symbol": symbol})
        url = f"{SINA_DAILY_K_URL}?{params}"
        self._pace()
        text = _http_get_text(url, SINA_OVERSEAS_DAILY_K_HEADERS)
        return parse_sina_overseas_daily_k(text, code)
