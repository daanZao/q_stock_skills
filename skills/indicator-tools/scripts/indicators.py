"""indicator-tools（管道版）：stdin 吃 query_daily_qfq 输出 JSON，stdout 吐指标 JSON。

口径基线继承旧契约（旧系统 data_provider/base.py calculate_indicators）：
min_periods=窗口、MACD EMA(12/26,9) adjust=False、RSI Wilder 平滑、BOLL(20,2) ddof=0。
纯标准库实现，不直接访问数据库，指标现算现用、不物化（边界见 docs/adr/0001）。

用法：
    <query_daily_qfq JSON> | python indicators.py --indicator macd [--tail 60]
    <query_daily_qfq JSON> | python indicators.py --indicator ma --periods 5,10,20,60
    <query_daily_qfq JSON> | python indicators.py --indicator diff1 --on close
    <corr JSON>      | python indicators.py --indicator corr [--on change_percent]
    <promote JSON>   | python indicators.py --indicator promote
    <query_daily_qfq JSON> | python indicators.py --indicator window_median --window 250
    <query_daily_qfq JSON> | python indicators.py --indicator pct_rank --window 250
    <query_daily_qfq JSON> | python indicators.py --indicator slope --window 20

corr 输入为多标的：{"status":"ok","series":{代码: query_daily_qfq 输出}}；
--on 可用 change_percent（涨跌幅序列，仅 corr 支持，null 点从对齐交集中剔除）。
promote 输入为昨日/今日连板数据：{"status":"ok","yesterday":{...},"today":{...}}，
其中 yesterday.boards 应只含昨日连板股（limit_count >= 2），today.boards 为
今日全部涨停股。
deviation 输入为个股/基准双腿：{"status":"ok","stock":<query_daily_qfq 输出>,
"benchmark":<query_daily_qfq/query_index_daily 输出>}，按 trade_date 交集对齐、
剔除任一侧 change_percent 为 null 的交易日，逐日偏离值 = 个股涨跌幅 − 基准
涨跌幅，按 --windows（默认 10,30）滚动累计；--skip-leading N 剔除个股序列
前 N 个交易日（新股上市无涨跌幅限制期不计入，调用方负责让序列从上市首日起）。

停牌占位行（query_daily_qfq 输出的 suspended=true / tradestatus=0 行，或无标注的
OHLC 全等且 volume/change_percent 为 null 的行）在 parse_cols 入口按
"无该交易日数据"剔除，不填充不伪造；剔除后必需列校验继续严格。剔除数量
以 excluded_suspended 字段记入响应（count + dates；无剔除时字段不出现）。

退出码：0 = ok / insufficient_data（数据不足非错误）；1 = 输入/运行时错误；
2 = 参数错误（argparse 或 --on 等取值非法）。
"""

import argparse
import json
import sys
from typing import Callable, Optional

Series = list[Optional[float]]


# ---------------------------------------------------------------- 最小长度

def required_length(indicator: str, params: dict) -> int:
    """各指标在默认/给定参数下需要的最小日线长度（与旧契约一致）。"""
    if indicator == "ma":
        return max(params["periods"])
    if indicator == "macd":
        return params["slow"] + params["signal"]  # DIF 需 slow，DEA 再需 signal 个有效 DIF
    if indicator == "boll":
        return params["period"]
    if indicator == "rsi":
        return max(params["periods"]) + 1  # 需先有一阶差分
    if indicator in ("diff1", "diff2"):
        return int(indicator[-1]) + 1
    if indicator in ("rolling_max", "rolling_min", "maxdd",
                     "window_median", "pct_rank", "slope"):
        return params["window"]
    if indicator == "chg":
        return params["window"] + 1
    if indicator == "vol_price":
        return 2  # 需前一日环比
    raise ValueError(f"未知指标: {indicator}")


# ---------------------------------------------------------------- 序列原语（min_periods=窗口，头部 null）

def sma(xs: Series, window: int) -> Series:
    out: Series = [None] * len(xs)
    acc = 0.0
    for i, x in enumerate(xs):
        acc += x  # type: ignore[operator]
        if i >= window:
            acc -= xs[i - window]  # type: ignore[operator]
        if i >= window - 1:
            out[i] = acc / window
    return out


def ema(xs: Series, span: int, min_periods: int) -> Series:
    """ewm(span, adjust=False, min_periods)：跳过头部 None 从首个有效值起递归。"""
    alpha = 2.0 / (span + 1)
    out: Series = [None] * len(xs)
    prev: Optional[float] = None
    valid = 0
    for i, x in enumerate(xs):
        if x is None:
            continue
        valid += 1
        prev = x if prev is None else alpha * x + (1 - alpha) * prev
        if valid >= min_periods:
            out[i] = prev
    return out


def _rolling(xs: Series, window: int, fn: Callable[[list], float],
             min_periods: int) -> Series:
    out: Series = [None] * len(xs)
    for i in range(len(xs)):
        chunk = [x for x in xs[max(0, i - window + 1): i + 1] if x is not None]
        if len(chunk) >= min_periods:
            out[i] = fn(chunk)
    return out


def rolling_std(xs: Series, window: int) -> Series:
    """rolling(window, min_periods=window).std(ddof=0)。"""
    def std(chunk: list) -> float:
        mean = sum(chunk) / len(chunk)
        return (sum((x - mean) ** 2 for x in chunk) / len(chunk)) ** 0.5
    return _rolling(xs, window, std, window)


def rolling_extreme(xs: Series, window: int, fn: Callable[[list], float]) -> Series:
    return _rolling(xs, window, fn, window)


def _median(chunk: list) -> float:
    """中位数：奇数个取中位值，偶数个取中间两值均值（同 statistics.median）。"""
    ordered = sorted(chunk)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2


def rolling_median(xs: Series, window: int) -> Series:
    """滚动中位数（min_periods=窗口，头部 窗口-1 点为 null，issue #294 M2）。"""
    return _rolling(xs, window, _median, window)


def rolling_pct_rank(xs: Series, window: int) -> Series:
    """滚动排名百分位（issue #294 M3）：窗口（最近 window 个可用点，含当日）内
    `<= 当日值` 的点数 ÷ 窗口内可用点数 × 100（最高值 = 100，并列按 <= 计入），
    min_periods=窗口，头部 窗口-1 点为 null。"""
    out: Series = [None] * len(xs)
    for i, cur in enumerate(xs):
        if cur is None:
            continue
        chunk = [x for x in xs[max(0, i - window + 1): i + 1] if x is not None]
        if len(chunk) < window:
            continue
        out[i] = sum(1 for x in chunk if x <= cur) / len(chunk) * 100
    return out


def _ols_slope(chunk: list) -> float:
    """一元最小二乘线性斜率（x=0..w-1，y=窗口值）：Σ(x-x̄)(y-ȳ) / Σ(x-x̄)²。"""
    n = len(chunk)
    mx = (n - 1) / 2
    my = sum(chunk) / n
    num = sum((i - mx) * (y - my) for i, y in enumerate(chunk))
    den = sum((i - mx) ** 2 for i in range(n))
    return num / den


def rolling_slope(xs: Series, window: int) -> Series:
    """滚动最小二乘斜率（单位 = 序列单位/交易日，issue #317 V8），
    min_periods=窗口，头部 窗口-1 点为 null；window 须 >= 2。"""
    if window < 2:
        raise ValueError(f"slope 的 --window 须 >= 2，got {window}")
    return _rolling(xs, window, _ols_slope, window)


def derivative(xs: Series, order: int) -> Series:
    """一阶/二阶导数（离散差分）。边界：diff1 首位 null，diff2 首两位 null。"""
    if order not in (1, 2):
        raise ValueError(f"仅支持一阶/二阶导数，got order={order}")
    out: Series = list(xs)
    for _ in range(order):
        nxt: Series = [None]
        nxt += [None if a is None or b is None else b - a
                for a, b in zip(out, out[1:])]
        out = nxt
    return out


# ---------------------------------------------------------------- 指标计算（与旧契约同口径）

def _map2(fn: Callable[[float, float], float], xs: Series, ys: Series) -> Series:
    """逐点二元运算，任一侧为 None 则该点为 None。"""
    return [None if a is None or b is None else fn(a, b) for a, b in zip(xs, ys)]


def calc_ma(base: Series, periods: list) -> dict:
    return {f"ma{p}": sma(base, p) for p in periods}


def calc_macd(close: Series, fast: int = 12, slow: int = 26, signal: int = 9) -> dict:
    ema_fast = ema(close, fast, fast)
    ema_slow = ema(close, slow, slow)
    dif = _map2(lambda f, s: f - s, ema_fast, ema_slow)
    dea = ema(dif, signal, signal)
    bar = _map2(lambda d, e: (d - e) * 2, dif, dea)
    return {"dif": dif, "dea": dea, "bar": bar}


def calc_boll(close: Series, period: int = 20, k: float = 2.0) -> dict:
    mid = sma(close, period)
    std = rolling_std(close, period)
    return {"mid": mid,
            "upper": _map2(lambda m, s: m + k * s, mid, std),
            "lower": _map2(lambda m, s: m - k * s, mid, std)}


def calc_rsi(close: Series, periods: list) -> dict:
    """Wilder 平滑：ewm(alpha=1/p, adjust=False, min_periods=p)；avg_loss=0 按 1e-10 兜底。"""
    gain = [0.0] + [max(b - a, 0.0) for a, b in zip(close, close[1:])]  # type: ignore[operator]
    loss = [0.0] + [max(a - b, 0.0) for a, b in zip(close, close[1:])]  # type: ignore[operator]
    out = {}
    for p in periods:
        avg_gain = _wilder(gain, p)
        avg_loss = _wilder(loss, p)
        rsi: Series = []
        for g, lo in zip(avg_gain, avg_loss):
            if g is None or lo is None:
                rsi.append(None)
            else:
                rs = g / (lo if lo != 0 else 1e-10)
                rsi.append(100 - 100 / (1 + rs))
        out[f"rsi_{p}"] = rsi
    return out


def _wilder(xs: list, period: int) -> Series:
    """ewm(alpha=1/period, adjust=False, min_periods=period)。"""
    alpha = 1.0 / period
    out: Series = [None] * len(xs)
    prev = xs[0]
    for i in range(1, len(xs)):
        prev = alpha * xs[i] + (1 - alpha) * prev
        if i >= period - 1:
            out[i] = prev
    if period == 1 and xs:
        out[0] = xs[0]
    return out


# ---------------------------------------------------------------- 量价判定 / 相关性

def _volume_label(amount_chg: float, threshold_pct: float) -> str:
    """成交额环比（%）分量档：>= θ 放量；<= -θ 缩量；其间平量。"""
    if amount_chg >= threshold_pct:
        return "放量"
    if amount_chg <= -threshold_pct:
        return "缩量"
    return "平量"


def calc_vol_price(close: Series, amount: Series, threshold: float) -> dict:
    """量价形态判定：逐日价格/成交额环比（%），按 threshold（小数，如 0.2=20%）分档。

    量档：amount_chg >= θ*100 放量；<= -θ*100 缩量；否则平量。
    形态：放量上涨/缩量上涨/平量上涨/放量下跌/缩量下跌/平量下跌/平盘。
    divergence=True 仅当缩量上涨（价升量减，经典量价背离）。
    """
    n = len(close)
    t = threshold * 100
    price_chg: list = [None] * n
    amount_chg: list = [None] * n
    pattern: list = [None] * n
    divergence: list = [None] * n
    for i in range(1, n):
        a, b = close[i - 1], close[i]
        va, vb = amount[i - 1], amount[i]
        if a in (None, 0) or b is None or va in (None, 0) or vb is None:
            continue
        pc = (b / a - 1) * 100
        ac = (vb / va - 1) * 100
        price_chg[i] = pc
        amount_chg[i] = ac
        if pc > 0:
            pattern[i] = f"{_volume_label(ac, t)}上涨"
        elif pc < 0:
            pattern[i] = f"{_volume_label(ac, t)}下跌"
        else:
            pattern[i] = "平盘"
        divergence[i] = pattern[i] == "缩量上涨"
    return {"price_chg": price_chg, "amount_chg": amount_chg,
            "vol_price": pattern, "divergence": divergence}


def pearson(xs: list, ys: list) -> Optional[float]:
    """Pearson 相关系数；任一侧方差为 0 时无定义，返回 None。"""
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx == 0 or vy == 0:
        return None
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return cov / (vx * vy) ** 0.5


# ---------------------------------------------------------------- 序列组装

BASE_COLUMNS = ("open", "high", "low", "close", "volume", "amount")

# corr 专用 --on 列：涨跌幅序列（query_daily_qfq/query_index_daily 的 rows 均含此列，
# 可为 null）；其余指标的 --on 不支持（None 无法参与窗口/差分计算）
CORR_EXTRA_COLUMNS = ("change_percent",)


def resolve_base_series(cols: dict, on: str) -> Series:
    """--on 基础序列解析：日线列（open/high/low/close/volume/amount）、maN，
    或 corr 专用的 change_percent（涨跌幅序列）。"""
    if on in cols:
        return cols[on]
    if on.startswith("ma") and on[2:].isdigit():
        return sma(cols["close"], int(on[2:]))
    raise ValueError(f"不支持的 --on 序列: {on}（可用 {'/'.join(BASE_COLUMNS)}/maN）")


def build_series(cols: dict, indicator: str, params: dict) -> dict:
    """返回 {列名: 序列}。cols 为 {列名: [数值]}（升序）。"""
    close = cols["close"]
    if indicator == "ma":
        base = resolve_base_series(cols, params["on"])
        series = calc_ma(base, params["periods"])
        if params["on"] != "close":
            series = {f"{k}_{params['on']}": v for k, v in series.items()}
        return series
    if indicator == "macd":
        return calc_macd(close, params["fast"], params["slow"], params["signal"])
    if indicator == "boll":
        return calc_boll(close, params["period"], params["k"])
    if indicator == "rsi":
        return calc_rsi(close, params["periods"])
    if indicator in ("diff1", "diff2"):
        base = resolve_base_series(cols, params["on"])
        return {f"{indicator}_{params['on']}": derivative(base, int(indicator[-1]))}
    if indicator in ("rolling_max", "rolling_min"):
        base = resolve_base_series(cols, params["on"])
        w = params["window"]
        fn = max if indicator == "rolling_max" else min
        return {f"{indicator}{w}_{params['on']}": rolling_extreme(base, w, fn)}
    if indicator == "maxdd":
        # 窗口内最大回撤：x / 窗口最高 - 1 的最小值（百分比，负值）
        base = resolve_base_series(cols, params["on"])
        w = params["window"]
        peak = rolling_extreme(base, w, max)
        dd = _map2(lambda x, p: (x / p - 1) * 100, base, peak)
        return {f"maxdd{w}_{params['on']}": _rolling(dd, w, min, 1)}
    if indicator == "chg":
        # N 日前到最新一根的涨跌幅（百分比），仅在序列末尾有判断意义
        base = resolve_base_series(cols, params["on"])
        w = params["window"]
        return {f"chg{w}_{params['on']}": [None] * w + [
            None if b is None or a in (None, 0) else (b / a - 1) * 100
            for a, b in zip(base, base[w:])
        ]}
    if indicator in ("window_median", "pct_rank", "slope"):
        # 窗口统计量（#294 M2/M3、#317 V8）：--on 任意白名单列，key 带窗口与列后缀
        base = resolve_base_series(cols, params["on"])
        w = params["window"]
        fn = {"window_median": rolling_median, "pct_rank": rolling_pct_rank,
              "slope": rolling_slope}[indicator]
        return {f"{indicator}{w}_{params['on']}": fn(base, w)}
    if indicator == "vol_price":
        return calc_vol_price(cols["close"], cols["amount"], params["threshold"])
    raise ValueError(f"未知指标: {indicator}")


# ---------------------------------------------------------------- CLI

def boundary_rule(indicator: str, params: dict) -> str:
    """输出回显用的边界规则说明（null 头部与旧契约一致）。"""
    if indicator.startswith("diff"):
        return "diff1 首元素 null；diff2 首两元素 null"
    if indicator == "macd":
        return (f"DIF 前 {params['slow'] - 1} 点 null；"
                f"DEA/BAR 前 {params['slow'] + params['signal'] - 2} 点 null")
    if indicator == "rsi":
        return "min_periods=N（周期），各 RSI 序列前 N-1 点为 null"
    if indicator == "chg":
        return f"前 {params['window']} 点为 null"
    if indicator == "vol_price":
        return "首点 null（环比需前一交易日）"
    return "min_periods=窗口，序列前 窗口-1 点为 null"


def emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False))


class PayloadError(ValueError):
    def __init__(self, message: str, error_kind: str | None = None):
        super().__init__(message)
        self.error_kind = error_kind


def _input_error(exc: Exception) -> dict:
    out = {"status": "error", "error": str(exc)}
    if isinstance(exc, PayloadError) and exc.error_kind:
        out["error_kind"] = exc.error_kind
    return out


def _read_payload() -> dict:
    """读取 stdin JSON 并做公共校验（合法 JSON、dict、status=ok）；失败抛 ValueError。"""
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ValueError(f"stdin 不是合法 JSON: {e}")
    if not isinstance(payload, dict):
        raise ValueError("stdin 须为 JSON 对象")
    if payload.get("status") != "ok":
        raise PayloadError(
            f"上游 status={payload.get('status')!r}（{payload.get('error', '无 error 字段')}），"
            "请传入 status=ok 的输入",
            payload.get("error_kind"),
        )
    return payload


def load_stdin() -> dict:
    """读取 stdin 的 query_daily_qfq 输出 JSON；失败抛 ValueError。"""
    payload = _read_payload()
    rows = payload.get("rows")
    if not isinstance(rows, list):
        raise ValueError("输入缺少 rows 数组")
    return payload


def is_suspended_row(row: dict) -> bool:
    """停牌占位行判定：有标注以标注为准（suspended=true 或 tradestatus=0）；
    无标注时兜底启发式——OHLC 全等且 volume/change_percent 为 null。"""
    if "suspended" in row:
        return row["suspended"] is True
    if "tradestatus" in row:
        return row["tradestatus"] == 0
    o, h, l, c = (row.get(k) for k in ("open", "high", "low", "close"))
    return (o is not None and o == h == l == c
            and row.get("volume") is None
            and row.get("change_percent") is None)


def parse_cols(rows: list) -> tuple[list, dict, list]:
    """rows → (trade_dates, {列: [float]}, 剔除的停牌日期列表)。

    停牌占位行（is_suspended_row）按"无该交易日数据"剔除，不填充不伪造；
    剔除后 OHLCV/amount 缺失/非法仍抛 ValueError，change_percent 允许 null
    （如区间首日无前收），其余非数值抛 ValueError。"""
    dates = []
    excluded = []
    cols: dict[str, list] = {c: [] for c in BASE_COLUMNS + CORR_EXTRA_COLUMNS}
    for i, row in enumerate(rows):
        if isinstance(row, dict) and is_suspended_row(row):
            excluded.append(row.get("trade_date"))
            continue
        dates.append(row.get("trade_date"))
        for c in BASE_COLUMNS:
            v = row.get(c)
            if v is None or isinstance(v, bool):
                raise ValueError(f"第 {i} 行 {c} 缺失或非数值: {v!r}")
            cols[c].append(float(v))
        cp = row.get("change_percent")
        if cp is None:
            cols["change_percent"].append(None)
        elif isinstance(cp, bool) or not isinstance(cp, (int, float)):
            raise ValueError(f"第 {i} 行 change_percent 非数值: {cp!r}")
        else:
            cols["change_percent"].append(float(cp))
    return dates, cols, excluded


def _excluded_field(excluded: list) -> dict:
    """剔除日期的响应字段形态。"""
    return {"count": len(excluded), "dates": excluded}


def _qfq_disclosure(payload: dict) -> dict:
    out = {
        key: payload[key]
        for key in (
            "price_basis", "adjustment_pending", "pending_event_dates", "note",
            "empty_kind", "universe",
        )
        if key in payload
    }
    price_metadata = {}
    for row in payload.get("rows", []):
        if not isinstance(row, dict) or not row.get("trade_date"):
            continue
        metadata = {
            key: row[key]
            for key in ("value_origin", "qfq_anchor_date")
            if key in row
        }
        if metadata:
            price_metadata[row["trade_date"]] = metadata
    if price_metadata:
        out["price_metadata"] = price_metadata
    return out


def _attach_qfq_disclosure(out: dict, payload: dict) -> None:
    out.update(_qfq_disclosure(payload))


def run_corr(args, params) -> int:
    """corr：多标的相关性矩阵。输入 {"series": {代码: query_daily_qfq 输出}}，
    按 trade_date 交集对齐后两两计算 Pearson。"""
    try:
        payload = _read_payload()
        raw = payload.get("series")
        if not isinstance(raw, dict) or len(raw) < 2:
            raise ValueError(
                "corr 输入须含 series 对象（至少 2 个标的："
                '{"status":"ok","series":{代码: query_daily_qfq 输出}}）')
        per: dict[str, tuple[list, Series]] = {}
        excluded: dict[str, list] = {}
        disclosures = {}
        for code, sub in raw.items():
            rows = sub.get("rows") if isinstance(sub, dict) else None
            if not isinstance(rows, list):
                raise ValueError(f"series[{code!r}] 缺少 rows 数组")
            if sub.get("status") not in (None, "ok"):
                raise PayloadError(
                    f"series[{code!r}] 上游错误（{sub.get('error', '无 error 字段')}）",
                    sub.get("error_kind"),
                )
            disclosures[code] = _qfq_disclosure(sub)
            dates, cols, excl = parse_cols(rows)
            per[code] = (dates, resolve_base_series(cols, args.on))
            if excl:
                excluded[code] = excl
    except (ValueError, TypeError, AttributeError) as e:
        emit(_input_error(e))
        return 1

    common: Optional[set] = None
    for dates, _ in per.values():
        common = set(dates) if common is None else common & set(dates)
    first_dates = next(iter(per.values()))[0]
    by_date = {code: dict(zip(dates, series)) for code, (dates, series) in per.items()}
    # 交集对齐后再剔除任一侧取值为 null 的交易日（如 change_percent 区间首日）
    aligned = [d for d in first_dates if d in (common or set())
               and all(by_date[c][d] is not None for c in by_date)]
    excluded_field = {c: _excluded_field(dates) for c, dates in excluded.items()}
    if len(aligned) < 2:
        payload = {"status": "insufficient_data", "indicator": "corr",
                   "params": {"on": args.on},
                   "required_length": 2, "available_length": len(aligned),
                   "message": f"corr 至少需要 2 个对齐交易日，当前交集仅 {len(aligned)} 个"}
        if excluded_field:
            payload["excluded_suspended"] = excluded_field
        if any(disclosures.values()):
            payload["series_disclosures"] = disclosures
        emit(payload)
        return 0

    symbols = sorted(per)
    aligned_series = {code: [by_date[code][d] for d in aligned] for code in per}
    matrix = {}
    for a in symbols:
        row = {}
        for b in symbols:
            r = pearson(aligned_series[a], aligned_series[b])
            row[b] = None if r is None else round(r, 4)
        matrix[a] = row

    out = {"status": "ok", "indicator": "corr", "params": {"on": args.on},
           "symbols": symbols,
           "aligned_length": len(aligned),
           "required_length": 2,
           "data_range": {"start": aligned[0], "end": aligned[-1]},
           "boundary_rule": "按 trade_date 交集对齐（任一侧取值为 null 的交易日剔除）；方差为 0 的标的对应矩阵位置为 null",
           "matrix": matrix}
    if excluded_field:
        out["excluded_suspended"] = excluded_field
    if any(disclosures.values()):
        out["series_disclosures"] = disclosures
    emit(out)
    return 0


def run_deviation(args, windows: list) -> int:
    """deviation：个股对基准指数的偏离值窗口累计（严重异动监控口径）。

    输入 {"stock": <query_daily_qfq 输出>, "benchmark": <query_daily_qfq/query_index_daily 输出>}；
    按 trade_date 交集对齐、剔除任一侧 change_percent 为 null 的交易日与
    --skip-leading 指定的个股前 N 个交易日，逐日偏离值 = 个股涨跌幅 − 基准涨跌幅，
    各窗口滚动累计（min_periods=窗口，头部 null）。aligned < min(windows) 报
    insufficient_data。"""
    try:
        payload = _read_payload()
        legs = {}
        leg_excluded: dict[str, list] = {}
        disclosures = {}
        for key in ("stock", "benchmark"):
            leg = payload.get(key)
            if not isinstance(leg, dict) or not isinstance(leg.get("rows"), list):
                raise ValueError(f"输入缺少 {key}.rows 数组")
            if leg.get("status") not in (None, "ok"):
                raise PayloadError(
                    f"{key} 上游错误（{leg.get('error', '无 error 字段')}）",
                    leg.get("error_kind"),
                )
            disclosures[key] = _qfq_disclosure(leg)
            dates, cols, excl = parse_cols(leg["rows"])
            leg_params = leg.get("params") or {}
            code = leg_params.get("stock_code") or leg_params.get("index_code")
            legs[key] = {"dates": dates, "cp": cols["change_percent"],
                         "code": code}
            if excl:
                leg_excluded[key] = excl
    except (ValueError, TypeError, AttributeError) as e:
        emit(_input_error(e))
        return 1

    stock, bench = legs["stock"], legs["benchmark"]
    excluded = stock["dates"][: args.skip_leading]
    excluded_suspended = {k: _excluded_field(v) for k, v in leg_excluded.items()}
    bench_by_date = dict(zip(bench["dates"], bench["cp"]))
    stock_by_date = dict(zip(stock["dates"], stock["cp"]))
    aligned = [d for d in stock["dates"]
               if d not in excluded and d in bench_by_date
               and stock_by_date[d] is not None and bench_by_date[d] is not None]

    need = min(windows)
    if len(aligned) < need:
        payload = {"status": "insufficient_data", "indicator": "deviation",
                   "params": {"windows": windows,
                              "skip_leading": args.skip_leading},
                   "stock_code": stock["code"], "benchmark_code": bench["code"],
                   "required_length": need, "available_length": len(aligned),
                   "excluded_leading_days": excluded,
                   "message": f"deviation 至少需要 {need} 个对齐交易日，"
                              f"当前交集仅 {len(aligned)} 个"}
        if excluded_suspended:
            payload["excluded_suspended"] = excluded_suspended
        if any(disclosures.values()):
            payload["leg_disclosures"] = disclosures
        emit(payload)
        return 0

    devs = [stock_by_date[d] - bench_by_date[d] for d in aligned]
    series = {f"dev{w}": _rolling(devs, w, sum, w) for w in windows}

    tail = args.tail if args.tail > 0 else len(aligned)
    points = []
    for i in range(max(0, len(aligned) - tail), len(aligned)):
        point = {"trade_date": aligned[i]}
        for name, s in series.items():
            v = s[i]
            point[name] = None if v is None else round(v, 4)
        points.append(point)

    out = {"status": "ok", "indicator": "deviation",
           "params": {"windows": windows, "skip_leading": args.skip_leading},
           "stock_code": stock["code"], "benchmark_code": bench["code"],
           "aligned_length": len(aligned),
           "required_length": need,
           "data_range": {"start": aligned[0], "end": aligned[-1]},
           "excluded_leading_days": excluded,
           "boundary_rule": "按 trade_date 交集对齐（任一侧涨跌幅为 null 的交易日剔除）；"
                            "min_periods=窗口，各窗口序列前 窗口-1 点为 null",
           "series": points}
    if excluded_suspended:
        out["excluded_suspended"] = excluded_suspended
    if any(disclosures.values()):
        out["leg_disclosures"] = disclosures
    emit(out)
    return 0


def run_promote(args, params) -> int:
    """promote：晋级率与连板梯队。输入昨日/今日连板数据
    {"yesterday": {"trade_date", "boards": [{stock_code, limit_count}]}, "today": {...}}。

    口径：yesterday.boards 应只含昨日连板股（limit_count >= 2，由调用方筛选），
    today.boards 为今日全部涨停股（首板不影响晋级判定）。

    昨日无连板股（含昨日 zt_pool 缺失）时只降级晋级率维度：promote_rate /
    promoted / failed 为 null 并标 missing_yesterday，status=insufficient_data
    （exit 0，晋级率无意义非错误）；ladder / ladder_detail 仍按 today.boards
    正常产出（今日无涨停时为空对象），今日梯队链不受昨日缺失影响（issue #257）。"""
    try:
        payload = _read_payload()
        days = {}
        for key in ("yesterday", "today"):
            day = payload.get(key)
            boards_raw = day.get("boards") if isinstance(day, dict) else None
            if not isinstance(boards_raw, list):
                raise ValueError(f"输入缺少 {key}.boards 数组")
            boards = []
            for i, b in enumerate(boards_raw):
                code = b.get("stock_code") if isinstance(b, dict) else None
                lc = b.get("limit_count") if isinstance(b, dict) else None
                if not isinstance(code, str) or not code:
                    raise ValueError(
                        f"{key}.boards[{i}] stock_code 缺失或非法: {code!r}")
                if not isinstance(lc, int) or isinstance(lc, bool) or lc < 1:
                    raise ValueError(
                        f"{key}.boards[{i}] limit_count 须为正整数: {lc!r}")
                boards.append((code, lc))
            days[key] = {"trade_date": day.get("trade_date"), "boards": boards}
    except (ValueError, TypeError, AttributeError) as e:
        emit({"status": "error", "error": str(e)})
        return 1

    yesterday, today = days["yesterday"], days["today"]
    ladder: dict[str, int] = {}
    ladder_detail: dict[str, list] = {}
    for c, lc in sorted(today["boards"], key=lambda x: x[1]):
        k = str(lc)
        ladder[k] = ladder.get(k, 0) + 1
        ladder_detail.setdefault(k, []).append(c)

    if not yesterday["boards"]:
        emit({"status": "insufficient_data", "indicator": "promote",
              "params": {},
              "required_length": 1, "available_length": 0,
              "missing_yesterday": True,
              "message": "昨日无连板股，晋级率无意义；ladder 仍按今日涨停池输出",
              "yesterday": {"trade_date": yesterday["trade_date"], "count": 0},
              "today": {"trade_date": today["trade_date"],
                        "count": len(today["boards"])},
              "promote_rate": None, "promoted": None, "failed": None,
              "ladder": ladder, "ladder_detail": ladder_detail})
        return 0

    today_codes = {c for c, _ in today["boards"]}
    promoted = [c for c, _ in yesterday["boards"] if c in today_codes]
    failed = [c for c, _ in yesterday["boards"] if c not in today_codes]

    emit({"status": "ok", "indicator": "promote", "params": {},
          "yesterday": {"trade_date": yesterday["trade_date"],
                        "count": len(yesterday["boards"])},
          "today": {"trade_date": today["trade_date"],
                    "count": len(today["boards"])},
          "promote_rate": round(len(promoted) / len(yesterday["boards"]) * 100, 4),
          "promoted": promoted, "failed": failed,
          "ladder": ladder, "ladder_detail": ladder_detail})
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description="指标计算（stdin 吃 query_daily_qfq JSON，stdout 吐指标 JSON）")
    ap.add_argument("--indicator", required=True,
                    choices=["ma", "macd", "boll", "rsi", "diff1", "diff2",
                             "rolling_max", "rolling_min", "maxdd", "chg",
                             "window_median", "pct_rank", "slope",
                             "corr", "vol_price", "promote", "deviation"])
    ap.add_argument("--periods", default=None, help="ma/rsi 周期列表，逗号分隔")
    ap.add_argument("--period", type=int, default=20, help="boll 周期")
    ap.add_argument("--k", type=float, default=2.0, help="boll 标准差倍数")
    ap.add_argument("--fast", type=int, default=12)
    ap.add_argument("--slow", type=int, default=26)
    ap.add_argument("--signal", type=int, default=9)
    ap.add_argument("--window", type=int, default=250,
                    help="rolling_max/rolling_min/maxdd/chg/window_median/"
                         "pct_rank/slope 窗口（默认 250≈52 周）")
    ap.add_argument("--on", default="close",
                    help="基础序列：open/high/low/close/volume/amount/maN"
                         "（ma/diff*/rolling_*/maxdd/chg/window_median/"
                         "pct_rank/slope/corr 可用）；"
                         "corr 另支持 change_percent（涨跌幅序列）")
    ap.add_argument("--threshold", type=float, default=0.2,
                    help="vol_price 放量/缩量阈值（小数，默认 0.2=20%）")
    ap.add_argument("--windows", default="10,30",
                    help="deviation 累计窗口列表，逗号分隔（默认 10,30）")
    ap.add_argument("--skip-leading", type=int, default=0,
                    help="deviation 剔除个股序列前 N 个交易日（新股无涨跌幅限制期）")
    ap.add_argument("--tail", type=int, default=60, help="输出末尾 N 个点；0=全部")
    args = ap.parse_args()  # 参数错误由 argparse 以退出码 2 终止

    default_periods = {"ma": [5, 10, 20, 60], "rsi": [6, 12, 24]}
    try:
        params = {
            "periods": ([int(p) for p in args.periods.split(",")] if args.periods
                        else default_periods.get(args.indicator, [])),
            "period": args.period, "k": args.k,
            "fast": args.fast, "slow": args.slow, "signal": args.signal,
            "on": args.on, "window": args.window,
            "threshold": args.threshold,
        }
    except ValueError:
        emit({"status": "error", "error": f"--periods 格式非法: {args.periods!r}"})
        return 2

    # 参数校验先于数据检查：参数错误不被 insufficient_data 遮蔽
    on_columns = BASE_COLUMNS + (
        CORR_EXTRA_COLUMNS if args.indicator == "corr" else ())
    if args.on not in on_columns and not (
            args.on.startswith("ma") and args.on[2:].isdigit()):
        emit({"status": "error",
              "error": f"不支持的 --on 序列: {args.on}"
                       f"（可用 {'/'.join(on_columns)}/maN）"})
        return 2
    if args.indicator == "vol_price" and not 0 <= args.threshold < 10:
        emit({"status": "error",
              "error": f"--threshold 须在 [0, 10) 区间: {args.threshold!r}"})
        return 2
    if args.indicator in ("window_median", "pct_rank") and args.window < 1:
        emit({"status": "error",
              "error": f"--window 须为正整数: {args.window!r}"})
        return 2
    if args.indicator == "slope" and args.window < 2:
        # OLS 斜率分母 Σ(x-x̄)² 在 window<2 时为 0，无定义
        emit({"status": "error",
              "error": f"slope 的 --window 须 >= 2: {args.window!r}"})
        return 2
    if args.indicator == "deviation":
        try:
            windows = [int(w) for w in args.windows.split(",")]
            if not windows or any(w < 1 for w in windows):
                raise ValueError
        except ValueError:
            emit({"status": "error",
                  "error": f"--windows 格式非法（须为正整数逗号列表）: {args.windows!r}"})
            return 2
        if args.skip_leading < 0:
            emit({"status": "error",
                  "error": f"--skip-leading 须 >= 0: {args.skip_leading!r}"})
            return 2
        return run_deviation(args, windows)

    if args.indicator == "corr":
        return run_corr(args, params)
    if args.indicator == "promote":
        return run_promote(args, params)

    try:
        payload = load_stdin()
        dates, cols, excl = parse_cols(payload["rows"])
    except (ValueError, TypeError, AttributeError) as e:
        emit(_input_error(e))
        return 1

    stock_code = (payload.get("params") or {}).get("stock_code")
    have = len(dates)
    need = required_length(args.indicator, params)
    if have < need:
        out = {"status": "insufficient_data", "stock_code": stock_code,
               "indicator": args.indicator, "params": params,
               "required_length": need, "available_length": have,
               "message": f"计算 {args.indicator} 至少需要 {need} 根日线，输入仅 {have} 根"}
        if excl:
            out["excluded_suspended"] = _excluded_field(excl)
        _attach_qfq_disclosure(out, payload)
        emit(out)
        return 0

    try:
        series = build_series(cols, args.indicator, params)
    except ValueError as e:
        emit({"status": "error", "error": str(e)})
        return 2

    tail = args.tail if args.tail > 0 else have
    points = []
    for i in range(max(0, have - tail), have):
        point = {"trade_date": dates[i]}
        for name, s in series.items():
            v = s[i]
            if v is None or isinstance(v, (str, bool)):
                point[name] = v  # vol_price 的判定标签/布尔标志原样输出
            else:
                point[name] = round(v, 4)
        points.append(point)

    out = {
        "status": "ok",
        "stock_code": stock_code,
        "indicator": args.indicator,
        "params": params,
        "data_range": {"start": dates[0], "end": dates[-1]},
        "required_length": need,
        "available_length": have,
        "boundary_rule": boundary_rule(args.indicator, params),
        "series": points,
    }
    if excl:
        out["excluded_suspended"] = _excluded_field(excl)
    _attach_qfq_disclosure(out, payload)
    emit(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
