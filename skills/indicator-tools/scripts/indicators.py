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
    <query_daily_qfq JSON> | python indicators.py --indicator price_action [--tail 10]
    <query_daily_qfq JSON> | python indicators.py --indicator volatility_state [--tail 10]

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

price_action / volatility_state 为 #338 新增的两个组合管道（规则版本 proposal.1，
输入同为 query_daily_qfq 单标的 rows）：窗口与阈值全部固定（price_action 至少 10 根、
volatility_state 至少 39 根），不接受改变窗口/阈值的 CLI 参数（--on/--window/
--threshold/--period/--k/--fast/--slow/--signal/--periods 传非默认值即 exit 2）；
只输出确定性状态、阈值与基准数值，不输出买卖建议、概率或胜率。--tail 默认 10
（最近 10 根观察序列），`--tail 0` 输出全部。口径与研究背景见
docs/research/2026-12-21-daily-review-candle-boll-atr-macd.md。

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
    if indicator == "price_action":
        return 10  # 至少 10 根有效 K 线
    if indicator == "volatility_state":
        return 39  # BOLL 20 + 带宽 20 点分位基线（前 38 根为暖机）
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


# ---------------------------------------------------------------- 组合指标（#338，proposal.1）
#
# 两个组合管道 price_action / volatility_state 属 proposal.1 待验证方案：阈值与窗口
# 全部固定、可复现，输出确定性标签与基准数值，不输出胜率、概率或买卖建议。
# 突破/成交额/ATR 基准一律不含当日（防自参照），当根只参与自身指标计算。

RULE_VERSION = "proposal.1"

# K 线几何阈值（占单根全幅 = high - low 的百分比）
PRICE_ACTION_THRESHOLDS = {
    "doji_body_pct_max": 10.0,        # 十字星：|body| / 全幅 <= 10%
    "long_shadow_pct_min": 40.0,      # 长影线：影线 / 全幅 >= 40%
    "long_shadow_to_body_min": 2.0,   # 长影线：影线 >= 2 × |body|
    "large_body_pct_min": 60.0,       # 大实体：|body| / 全幅 >= 60%
    "consecutive_min": 3,             # 连阳/连阴：连续 >= 3 根
}

PRICE_ACTION_WINDOWS = {
    "structure_bars": 10,        # 前 10 日高低点结构（区间含当日）
    "breakout_basis_bars": 10,   # 区间位置/突破基准 = 前 10 根（不含当日）
    "amount_avg_short": 5,
    "amount_avg_long": 20,
    "direction_bars": 10,        # 成交额 10 根方向（OLS 斜率符号，复用 slope 口径）
    "series_tail": 10,
}

VOLATILITY_WINDOWS = {
    "boll": {"period": 20, "k": 2.0},
    "macd": {"fast": 12, "slow": 26, "signal": 9},
    "atr_period": 14,
    "pct_rank_window": 20,           # BandWidth / ATR% 压缩分位的 20 点基线
    "trigger_price_basis_bars": 10,  # T-1 可见前 10 日高低点（不含当日）
    "amount_avg_short": 5,
    "amount_avg_long": 20,
    "compression_lookback_bars": 5,  # T-5..T-1 出现过 compressed
    "direction_bars": 10,
    "series_tail": 10,
}

VOLATILITY_THRESHOLDS = {
    "pct_rank_compressed_max": 20.0,   # 分位 <= 20 压缩
    "pct_rank_expanded_min": 80.0,     # 分位 >= 80 扩张
    "amount_contracted_ratio_max": 0.8,  # 5 日均额 / 20 日均额 <= 0.8 额缩
    "trigger_body_atr_multiple": 1.0,    # 当根实体 >= T-1 ATR × 1
    "trigger_amount_multiple": 1.5,      # 当根成交额 >= 此前 20 日均额 × 1.5
    "macd_cross_lookback_bars": 3,       # 最近 3 根内相邻两点交叉
}


def _round_deep(obj):
    """递归保留 4 位小数（布尔/字符串/None/整数原样）。"""
    if isinstance(obj, dict):
        return {k: _round_deep(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round_deep(v) for v in obj]
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        return round(obj, 4)
    return obj


def _pct(numerator: Optional[float], denominator: Optional[float]) -> Optional[float]:
    """numerator / denominator * 100；分子/分母为 None 或分母为 0 时 None（零分母安全）。"""
    if numerator is None or denominator is None or denominator == 0:
        return None
    return numerator / denominator * 100


def _trend_direction(xs: Series, i: int, window: int) -> tuple[Optional[str], Optional[float]]:
    """最近 window 个有效点（含 i）的 OLS 斜率符号 → (方向标签, 斜率)。
    有效点不足 window 时 (None, None)；斜率复用 slope 指标的 _ols_slope 口径。"""
    chunk = [x for x in xs[max(0, i - window + 1): i + 1] if x is not None]
    if len(chunk) < window:
        return None, None
    slope = _ols_slope(chunk)
    if slope > 0:
        return "上升", slope
    if slope < 0:
        return "下降", slope
    return "持平", slope


# ---------------------------------------------------------------- price_action 纯函数

def candle_geometry(o: float, h: float, l: float, c: float) -> dict:
    """单根 K 线几何 + 单根标签（proposal.1 固定阈值，允许多标签）。

    占比分母为全幅 = high - low；全幅 <= 0（一字/无波幅）时占比全部 null 且不出
    几何标签，避免除零。阳线/阴线按 close / open 严格比较。
    """
    full = h - l
    body = c - o
    upper = h - max(o, c)
    lower = min(o, c) - l
    if c > o:
        direction = "bull"
    elif c < o:
        direction = "bear"
    else:
        direction = "flat"
    if full <= 0:
        return {"body": body, "body_pct_of_range": None,
                "upper_shadow": upper, "lower_shadow": lower,
                "upper_shadow_pct_of_range": None,
                "lower_shadow_pct_of_range": None,
                "direction": direction, "tags": []}
    body_pct = abs(body) / full * 100
    up_pct = upper / full * 100
    lo_pct = lower / full * 100
    t = PRICE_ACTION_THRESHOLDS
    eps = 1e-9
    tags = []
    if direction == "bull":
        tags.append("阳线")
    elif direction == "bear":
        tags.append("阴线")
    if body_pct <= t["doji_body_pct_max"] + eps:
        tags.append("十字星")
    if body_pct + eps >= t["large_body_pct_min"]:
        tags.append("大实体")
    if up_pct + eps >= t["long_shadow_pct_min"] and upper + eps >= t["long_shadow_to_body_min"] * abs(body):
        tags.append("长上影")
    if lo_pct + eps >= t["long_shadow_pct_min"] and lower + eps >= t["long_shadow_to_body_min"] * abs(body):
        tags.append("长下影")
    return {"body": body, "body_pct_of_range": body_pct,
            "upper_shadow": upper, "lower_shadow": lower,
            "upper_shadow_pct_of_range": up_pct,
            "lower_shadow_pct_of_range": lo_pct,
            "direction": direction, "tags": tags}


def _engulfing(prev_o: float, prev_c: float, cur_o: float, cur_c: float) -> Optional[str]:
    """相邻两根严格吞没：颜色相反、当日实体完全覆盖前日实体、且实体严格更大。"""
    p_body = abs(prev_c - prev_o)
    c_body = abs(cur_c - cur_o)
    if p_body <= 0 or c_body <= p_body:
        return None
    if prev_c < prev_o and cur_c > cur_o and cur_o <= prev_c and cur_c >= prev_o:
        return "看涨吞没"
    if prev_c > prev_o and cur_c < cur_o and cur_o >= prev_c and cur_c <= prev_o:
        return "看跌吞没"
    return None


def build_price_action(dates: list, cols: dict, tail: int = 10) -> dict:
    """price_action 输出体（不含 status/stock_code/披露）：单根几何 + 多根形态 +
    前 10 日高低点结构/前 10 根突破基准 + 成交额元数据。"""
    o_, h_, l_, c_, amt = (cols[k] for k in ("open", "high", "low", "close", "amount"))
    n = len(dates)
    w = PRICE_ACTION_WINDOWS
    t = PRICE_ACTION_THRESHOLDS
    avg5 = sma(amt, w["amount_avg_short"])
    avg20 = sma(amt, w["amount_avg_long"])

    # 连阳/连阴（close>open / close<open 严格比较，平盘断开）
    streak_dir: list = [None] * n
    streak_n = [0] * n
    for i in range(n):
        d = "up" if c_[i] > o_[i] else ("down" if c_[i] < o_[i] else None)
        if d is None:
            streak_dir[i], streak_n[i] = None, 0
        elif i >= 1 and streak_dir[i - 1] == d:
            streak_dir[i], streak_n[i] = d, streak_n[i - 1] + 1
        else:
            streak_dir[i], streak_n[i] = d, 1

    points = []
    for i in range(n):
        geo = candle_geometry(o_[i], h_[i], l_[i], c_[i])
        tags = list(geo["tags"])
        engulfing = _engulfing(o_[i - 1], c_[i - 1], o_[i], c_[i]) if i >= 1 else None
        if engulfing:
            tags.append(engulfing)
        if streak_n[i] >= t["consecutive_min"] and streak_dir[i] is not None:
            tags.append("连阳" if streak_dir[i] == "up" else "连阴")

        # 前 10 根（不含当日）区间位置与突破；基准不足 10 根时不出突破标签。
        prior_high = prior_low = prior_pos = breakout = None
        basis_used = 0
        if i >= 1:
            basis_start = max(0, i - w["breakout_basis_bars"])
            basis_used = i - basis_start
            prior_high = max(h_[basis_start:i])
            prior_low = min(l_[basis_start:i])
            prior_pos = _pct(c_[i] - prior_low, prior_high - prior_low)
            if basis_used >= w["breakout_basis_bars"]:
                if c_[i] > prior_high:
                    breakout = "up"
                elif c_[i] < prior_low:
                    breakout = "down"
            if breakout == "up":
                tags.append("前10日区间上破")
            elif breakout == "down":
                tags.append("前10日区间下破")

        # 前 10 日高低点结构（区间含当日）
        r_start = max(0, i - (w["structure_bars"] - 1))
        r_high = max(h_[r_start:i + 1])
        r_low = min(l_[r_start:i + 1])

        amt_chg = None if i < 1 else _pct(amt[i] - amt[i - 1], amt[i - 1])
        ratio_5_20 = None
        if avg5[i] is not None and avg20[i] not in (None, 0):
            ratio_5_20 = avg5[i] / avg20[i]

        points.append({
            "trade_date": dates[i],
            "open": o_[i], "high": h_[i], "low": l_[i], "close": c_[i],
            "amount": amt[i],
            "body": geo["body"],
            "body_pct_of_range": geo["body_pct_of_range"],
            "upper_shadow_pct_of_range": geo["upper_shadow_pct_of_range"],
            "lower_shadow_pct_of_range": geo["lower_shadow_pct_of_range"],
            "direction": geo["direction"],
            "tags": tags,
            "engulfing": engulfing,
            "consecutive": {"direction": streak_dir[i], "count": streak_n[i]},
            "breakout": breakout,
            "breakout_basis": {"bars": basis_used, "high": prior_high, "low": prior_low},
            "prior_range_position_pct": prior_pos,
            "range10": {"bars": i - r_start + 1, "high": r_high, "low": r_low,
                        "position_pct": _pct(c_[i] - r_low, r_high - r_low)},
            "amount_chg_pct": amt_chg,
            "amount_avg5": avg5[i],
            "amount_avg20": avg20[i],
            "amount_ratio_5_20": ratio_5_20,
        })

    start = max(0, n - tail) if tail > 0 else 0
    amount_rows = [{
        "trade_date": p["trade_date"],
        "amount": p["amount"],
        "amount_chg_pct": p["amount_chg_pct"],
        "amount_avg5": p["amount_avg5"],
        "amount_avg20": p["amount_avg20"],
        "amount_ratio_5_20": p["amount_ratio_5_20"],
    } for p in points[start:]]
    amt_dir, amt_slope = _trend_direction(amt, n - 1, w["direction_bars"])
    last = points[-1]
    degraded = []
    if n < w["amount_avg_long"]:
        degraded.append(
            f"amount_avg20/amount_ratio_5_20 为 null：输入仅 {n} 根，"
            f"未满足 {w['amount_avg_long']} 日均额窗口（min_periods="
            f"{w['amount_avg_long']}）；K 线形态与前 {w['breakout_basis_bars']} 根基准不受影响")
    return {
        "rule_version": RULE_VERSION,
        "windows": w,
        "thresholds": t,
        "boundary_rule": (
            "单根占比分母为全幅=high-low，全幅<=0 时占比为 null 且不出几何标签；"
            f"成交额均额 min_periods=窗口（avg{w['amount_avg_long']} 前 "
            f"{w['amount_avg_long'] - 1} 根 null）；区间位置/突破基准为前 "
            f"{w['breakout_basis_bars']} 根（不含当日），前 {w['structure_bars']} 日"
            "高低点结构含当日；首根无基准；series 默认输出最近 10 根"),
        "series": points[start:],
        "latest": dict(last),
        "multi_pattern": {
            "trade_date": last["trade_date"],
            "engulfing": last["engulfing"],
            "consecutive": last["consecutive"],
            "is_consecutive": (last["consecutive"]["direction"] is not None
                               and last["consecutive"]["count"] >= t["consecutive_min"]),
            "breakout": last["breakout"],
            "breakout_basis": last["breakout_basis"],
            "prior_range_position_pct": last["prior_range_position_pct"],
            "range10": last["range10"],
        },
        "amount": {
            "windows": {"avg_short": w["amount_avg_short"],
                        "avg_long": w["amount_avg_long"],
                        "direction_bars": w["direction_bars"]},
            "series": amount_rows,
            "latest": amount_rows[-1],
            "direction_10": amt_dir,
            "slope10": amt_slope,
        },
        "disclosures": {"degraded": degraded},
    }


# ---------------------------------------------------------------- volatility_state 纯函数

def wilder_atr(high: Series, low: Series, close: Series, period: int = 14) -> Series:
    """Wilder ATR（proposal.1 本地契约，非原书引证）。

    TR[i] = max(high-low, |high - prev_close|, |low - prev_close|)，i >= 1；
    首根无 prev close 的 TR 不入样。首个 ATR = TR[1..period] 简单均值（位于 index
    period），之后 RMA：alpha = 1/period。暖机期一律 null，不补 0。
    """
    n = len(close)
    out: Series = [None] * n
    tr: Series = [None] * n
    for i in range(1, n):
        tr[i] = max(high[i] - low[i],
                    abs(high[i] - close[i - 1]),
                    abs(low[i] - close[i - 1]))
    if n <= period:
        return out
    prev = sum(tr[1:period + 1]) / period  # type: ignore[arg-type]
    out[period] = prev
    alpha = 1.0 / period
    for i in range(period + 1, n):
        prev = alpha * tr[i] + (1 - alpha) * prev  # type: ignore[operator]
        out[i] = prev
    return out


def percent_b_and_bandwidth(close: Series, mid: Series, upper: Series,
                            lower: Series) -> tuple[Series, Series]:
    """%b = (close-lower)/(upper-lower)；BandWidth = (upper-lower)/mid。
    两者均为标准比值（不乘 100）；任一输入 None 或分母为 0 时该点 null。"""
    n = len(close)
    pct_b: Series = [None] * n
    bandwidth: Series = [None] * n
    for i in range(n):
        m, u, lo, c = mid[i], upper[i], lower[i], close[i]
        if m is None or u is None or lo is None or c is None:
            continue
        pct_b[i] = None if u - lo == 0 else (c - lo) / (u - lo)
        bandwidth[i] = None if m == 0 else (u - lo) / m
    return pct_b, bandwidth


def pct_rank_state(rank: Optional[float], constant_window: bool = False) -> Optional[str]:
    """20 点分位 → 压缩/中性/扩张；恒定窗口不解读为扩张，统一标中性。"""
    if rank is None:
        return None
    if constant_window:
        return "neutral"
    if rank <= VOLATILITY_THRESHOLDS["pct_rank_compressed_max"]:
        return "compressed"
    if rank >= VOLATILITY_THRESHOLDS["pct_rank_expanded_min"]:
        return "expanded"
    return "neutral"


def constant_pct_rank_window(values: Series, i: int, window: int = 20) -> bool:
    """当前分位窗是否有完整 window 个有效点且全部相等。"""
    chunk = [x for x in values[max(0, i - window + 1):i + 1] if x is not None]
    return len(chunk) == window and max(chunk) == min(chunk)


def background_state(bw_state: Optional[str], atr_state: Optional[str],
                     amount_contracted: Optional[bool], bw_direction: Optional[str] = None,
                     atr_direction: Optional[str] = None) -> Optional[str]:
    """压缩需三轴同低；扩张需带宽+ATR 高分位且 10 根方向均上升。"""
    if bw_state is None or atr_state is None or amount_contracted is None:
        return None
    if bw_state == "compressed" and atr_state == "compressed" and amount_contracted:
        return "compressed"
    if (bw_state == "expanded" and atr_state == "expanded"
            and bw_direction == "上升" and atr_direction == "上升"):
        return "expanding"
    return "neutral"


def _zero_axis(dif_value: Optional[float]) -> Optional[str]:
    if dif_value is None:
        return None
    if dif_value > 0:
        return "above"
    if dif_value < 0:
        return "below"
    return "at"


def macd_state(dif: Series, dea: Series, bar: Series, lookback: int = 3) -> list:
    """逐点 MACD 状态（proposal.1 本地四象限口径，非官方定律）。

    交叉 = 相邻两点严格穿越（dif 由 <= 转 > 为金叉，由 >= 转 < 为死叉），只取最近
    lookback 根内（含当根）最新一次；零轴用当根 DIF 符号。bias：轴上金叉 =
    bull_continuation、轴下金叉 = rebound、轴上死叉 = pullback、轴下死叉 =
    bear_continuation；无新交叉（或 DIF 恰为 0）恒为 neutral，只给排列/零轴状态。
    DIF 绝对值为价格量纲，不跨标的比较。
    """
    n = len(dif)
    out = []
    for i in range(n):
        cross_type = None
        cross_j = None
        for j in range(i, max(0, i - lookback), -1):
            if j < 1:
                continue
            d0, e0, d1, e1 = dif[j - 1], dea[j - 1], dif[j], dea[j]
            if d0 is None or e0 is None or d1 is None or e1 is None:
                continue
            if d0 <= e0 and d1 > e1:
                cross_type, cross_j = "golden", j
                break
            if d0 >= e0 and d1 < e1:
                cross_type, cross_j = "death", j
                break
        cur_dif, cur_dea = dif[i], dea[i]
        zero_axis = _zero_axis(cur_dif)
        if cur_dif is None or cur_dea is None:
            arrangement = None
        elif cur_dif > cur_dea:
            arrangement = "dif_above_dea"
        elif cur_dif < cur_dea:
            arrangement = "dif_below_dea"
        else:
            arrangement = "equal"
        bias = "neutral"
        if cross_type is not None and zero_axis in ("above", "below"):
            if cross_type == "golden":
                bias = "bull_continuation" if zero_axis == "above" else "rebound"
            else:
                bias = "pullback" if zero_axis == "above" else "bear_continuation"
        out.append({
            "dif": cur_dif, "dea": cur_dea, "bar": bar[i],
            "arrangement": arrangement,
            "zero_axis": zero_axis,
            "cross_type": cross_type,
            "cross_bars_since": None if cross_j is None else i - cross_j,
            "cross_zero_axis": None if cross_j is None else _zero_axis(dif[cross_j]),
            "bias": bias,
        })
    return out


# 触发评估最小下标：前 10 日高低点基准（10）与此前 20 日均额（20）取大者
TRIGGER_MIN_INDEX = max(VOLATILITY_WINDOWS["trigger_price_basis_bars"],
                        VOLATILITY_WINDOWS["amount_avg_long"])


def trigger_eval(i: int, cols: dict, upper: Series, lower: Series,
                 bandwidth: Series, atr: Series) -> Optional[dict]:
    """第 i 根的多/空触发候选（proposal.1）。全部基准不含当日：
    前 10 日高低点 = high/low[i-10:i]；布林轨 = upper/lower[i-1]；ATR = atr[i-1]；
    成交额基准 = mean(amount[i-20:i])。基准不足（历史不够或前日指标为 null）返回 None。
    """
    if i < TRIGGER_MIN_INDEX:
        return None
    basis_bars = VOLATILITY_WINDOWS["trigger_price_basis_bars"]
    avg_bars = VOLATILITY_WINDOWS["amount_avg_long"]
    t = VOLATILITY_THRESHOLDS
    o, c, a = cols["open"][i], cols["close"][i], cols["amount"][i]
    prior_high = max(cols["high"][i - basis_bars:i])
    prior_low = min(cols["low"][i - basis_bars:i])
    prev_upper, prev_lower = upper[i - 1], lower[i - 1]
    prev_atr = atr[i - 1]
    prev_bw = bandwidth[i - 1]
    cur_bw, cur_atr = bandwidth[i], atr[i]
    if prev_upper is None or prev_lower is None or prev_atr is None:
        return None
    if prev_bw is None or cur_bw is None or cur_atr is None:
        return None
    if prev_atr <= 0:
        return None
    prev_avg = sum(cols["amount"][i - avg_bars:i]) / avg_bars
    if prev_avg <= 0:
        return None

    body = c - o
    above_high, above_upper = c > prior_high, c > prev_upper
    below_low, below_lower = c < prior_low, c < prev_lower
    amount_ok = a >= prev_avg * t["trigger_amount_multiple"]
    bw_rising = cur_bw > prev_bw
    atr_rising = cur_atr > prev_atr
    bull_body = body >= t["trigger_body_atr_multiple"] * prev_atr
    bear_body = -body >= t["trigger_body_atr_multiple"] * prev_atr
    upside = (above_high or above_upper) and bull_body and amount_ok and bw_rising and atr_rising
    downside = (below_low or below_lower) and bear_body and amount_ok \
        and bw_rising and atr_rising
    direction = "upside" if upside else ("downside" if downside else None)
    breakout_level = None
    if direction == "upside":
        breakout_level = max(x for x, hit in ((prior_high, above_high),
                                              (prev_upper, above_upper)) if hit)
    elif direction == "downside":
        breakout_level = min(x for x, hit in ((prior_low, below_low),
                                              (prev_lower, below_lower)) if hit)
    return {
        "evaluable": True,
        "direction": direction,
        "breakout_level": breakout_level,
        "conditions": {
            "close_above_prior_10d_high": above_high,
            "close_above_prev_upper": above_upper,
            "close_below_prior_10d_low": below_low,
            "close_below_prev_lower": below_lower,
            "price_break_up": above_high or above_upper,
            "price_break_down": below_low or below_lower,
            "bull_body_gte_prev_atr": bull_body,
            "bear_body_gte_prev_atr": bear_body,
            "amount_gte_prev_avg20_x_multiple": amount_ok,
            "bandwidth_rising": bw_rising,
            "atr_rising": atr_rising,
            "upside_all": upside,
            "downside_all": downside,
        },
        "basis": {
            "prior_10d_high": prior_high,
            "prior_10d_low": prior_low,
            "prev_upper": prev_upper,
            "prev_lower": prev_lower,
            "prev_atr14": prev_atr,
            "prev_avg_amount20": prev_avg,
            "amount_threshold": prev_avg * t["trigger_amount_multiple"],
            "prev_bandwidth": prev_bw,
            "bandwidth": cur_bw,
            "atr14": cur_atr,
            "body": body,
            "close": c,
            "amount": a,
        },
    }


def trigger_unavailable_reason(
    i: int, cols: dict, upper: Series, lower: Series, bandwidth: Series, atr: Series
) -> str:
    """区分历史长度不足与零/缺失指标，避免把零 ATR 错报成历史不足。"""
    if i < TRIGGER_MIN_INDEX:
        return (
            f"历史长度不足：触发至少需要 {TRIGGER_MIN_INDEX} 根历史"
            "（前 10 日高低点与此前 20 日均额，均不含当日）"
        )
    prev_atr = atr[i - 1]
    if prev_atr is not None and prev_atr <= 0:
        return "前一日 ATR 为非正值，无法评估实体/ATR 触发条件"
    prev_avg = sum(cols["amount"][i - 20:i]) / 20
    if prev_avg <= 0:
        return "此前 20 日均额为 0，无法评估成交额放大触发条件"
    if (
        upper[i - 1] is None or lower[i - 1] is None or prev_atr is None
        or bandwidth[i - 1] is None or bandwidth[i] is None or atr[i] is None
    ):
        return "前一日布林轨/ATR 或当根带宽、ATR 缺失，无法评估触发条件"
    return "触发基准不可用"


def compressed_lookback(backgrounds: list, i: int,
                        lookback: int = 5) -> bool:
    """T-lookback..T-1（不含当根 i）是否出现过 compressed 背景。"""
    return any(backgrounds[j] == "compressed"
               for j in range(max(0, i - lookback), i))


def confirmation_eval(dates: list, cols: dict, upper: Series, lower: Series,
                      bandwidth: Series, atr: Series) -> dict:
    """评估前一根（T-1）触发在本根（T）的确认/失效（proposal.1 观察规则，非收益结论）：
    收盘仍在被突破的最紧基准外 = confirmed，收回 = failed；前一根未触发或基准
    不足时 result 为 null 并给 reason，不伪造。"""
    i = len(dates) - 1
    base = {
        "prior_trade_date": dates[i - 1] if i >= 1 else None,
        "prior_trigger_direction": None,
        "breakout_level": None,
        "close": cols["close"][i],
        "result": None,
        "reason": None,
        "basis": ("breakout_level 为前一根触发中被突破的最紧价位（多头取两者最高、"
                  "空头取两者最低），不含当日；收盘仍在区间外=confirmed，收回=failed"),
    }
    if i < 1:
        base["reason"] = "无前一根交易日，不评估确认/失效"
        return base
    prev = trigger_eval(i - 1, cols, upper, lower, bandwidth, atr)
    if prev is None:
        base["reason"] = "前一根" + trigger_unavailable_reason(
            i - 1, cols, upper, lower, bandwidth, atr
        ) + "，不评估确认/失效"
        return base
    base["prior_trigger_direction"] = prev["direction"]
    base["breakout_level"] = prev["breakout_level"]
    if prev["direction"] is None:
        base["reason"] = "前一根未满足全部触发条件，无突破基准可确认"
        return base
    close = cols["close"][i]
    level = prev["breakout_level"]
    ok = close > level if prev["direction"] == "upside" else close < level
    base["result"] = "confirmed" if ok else "failed"
    return base


def build_volatility_state(dates: list, cols: dict, tail: int = 10) -> dict:
    """volatility_state 输出体：BOLL(20,2)/MACD(12,26,9) 复用既有口径 + Wilder
    ATR(14) + 20 点分位三轴背景 + MACD 四象限 + 触发/确认（proposal.1）。"""
    n = len(dates)
    close = cols["close"]
    w = VOLATILITY_WINDOWS
    t = VOLATILITY_THRESHOLDS
    boll = calc_boll(close, w["boll"]["period"], w["boll"]["k"])
    mid, upper, lower = boll["mid"], boll["upper"], boll["lower"]
    pct_b, bw = percent_b_and_bandwidth(close, mid, upper, lower)
    macd = calc_macd(close, w["macd"]["fast"], w["macd"]["slow"], w["macd"]["signal"])
    atr = wilder_atr(cols["high"], cols["low"], close, w["atr_period"])
    atr_pct: Series = [_pct(atr[i], close[i]) for i in range(n)]
    bw_rank = rolling_pct_rank(bw, w["pct_rank_window"])
    atr_rank = rolling_pct_rank(atr_pct, w["pct_rank_window"])
    avg5 = sma(cols["amount"], w["amount_avg_short"])
    avg20 = sma(cols["amount"], w["amount_avg_long"])
    ratio: Series = [None] * n
    for i in range(n):
        if avg5[i] is not None and avg20[i] not in (None, 0):
            ratio[i] = avg5[i] / avg20[i]
    amount_contracted: list = [
        None if ratio[i] is None
        else ratio[i] <= t["amount_contracted_ratio_max"] for i in range(n)]
    bw_dir = [_trend_direction(bw, i, w["direction_bars"])[0] for i in range(n)]
    atr_dir = [_trend_direction(atr_pct, i, w["direction_bars"])[0] for i in range(n)]
    amt_dir = [_trend_direction(cols["amount"], i, w["direction_bars"])[0]
               for i in range(n)]
    bw_state = [
        pct_rank_state(
            bw_rank[i], constant_pct_rank_window(bw, i, w["pct_rank_window"])
        )
        for i in range(n)
    ]
    atr_state = [
        pct_rank_state(
            atr_rank[i], constant_pct_rank_window(atr_pct, i, w["pct_rank_window"])
        )
        for i in range(n)
    ]
    backgrounds = [
        background_state(
            bw_state[i], atr_state[i], amount_contracted[i], bw_dir[i], atr_dir[i]
        )
        for i in range(n)
    ]
    macd_states = macd_state(macd["dif"], macd["dea"], macd["bar"],
                             t["macd_cross_lookback_bars"])
    compress_prior = [
        compressed_lookback(backgrounds, i, w["compression_lookback_bars"])
        for i in range(n)]
    triggers = [trigger_eval(i, cols, upper, lower, bw, atr) for i in range(n)]

    last = n - 1
    start = max(0, n - tail) if tail > 0 else 0
    points = []
    for i in range(start, n):
        points.append({
            "trade_date": dates[i],
            "close": close[i],
            "boll_mid": mid[i], "boll_upper": upper[i], "boll_lower": lower[i],
            "percent_b": pct_b[i],
            "bandwidth": bw[i],
            "bandwidth_pct_rank": bw_rank[i],
            "bandwidth_state": bw_state[i],
            "bandwidth_direction_10": bw_dir[i],
            "atr14": atr[i],
            "atr_pct": atr_pct[i],
            "atr_pct_rank": atr_rank[i],
            "atr_pct_state": atr_state[i],
            "atr_pct_direction_10": atr_dir[i],
            "amount_avg5": avg5[i],
            "amount_avg20": avg20[i],
            "amount_ratio_5_20": ratio[i],
            "amount_contracted": amount_contracted[i],
            "amount_direction_10": amt_dir[i],
            "background": backgrounds[i],
            "dif": macd["dif"][i], "dea": macd["dea"][i], "bar": macd["bar"][i],
            "macd_bias": macd_states[i]["bias"],
            "macd_cross_type": macd_states[i]["cross_type"],
            "macd_cross_bars_since": macd_states[i]["cross_bars_since"],
            "trigger_direction": None if triggers[i] is None else triggers[i]["direction"],
            "compressed_prior5": compress_prior[i],
        })

    trig = triggers[last]
    if trig is None:
        trigger_latest = {
            "evaluable": False,
            "direction": None,
            "breakout_level": None,
            "compressed_prior5": compress_prior[last],
            "compressed_trigger": False,
            "conditions": None,
            "basis": None,
            "reason": trigger_unavailable_reason(
                last, cols, upper, lower, bw, atr
            ),
        }
    else:
        trigger_latest = dict(trig)
        trigger_latest["compressed_prior5"] = compress_prior[last]
        trigger_latest["compressed_trigger"] = (
            trig["direction"] is not None and compress_prior[last])

    three_way = (bw_state[last] == "compressed" and atr_state[last] == "compressed"
                 and amount_contracted[last] is True)
    both_expanding = (
        bw_state[last] == "expanded" and atr_state[last] == "expanded"
        and bw_dir[last] == "上升" and atr_dir[last] == "上升"
    )
    degraded = []
    if bandwidth_pct_rank_null_tail(bw_rank, n):
        degraded.append(
            f"偶发缺失：最近一根 bandwidth_pct_rank 为 null（BOLL({w['boll']['period']},"
            f"{w['boll']['k']}) 后需 {w['pct_rank_window']} 个有效带宽点）")
    return {
        "rule_version": RULE_VERSION,
        "windows": w,
        "thresholds": t,
        "boundary_rule": (
            f"BOLL({w['boll']['period']},{w['boll']['k']}) 前 "
            f"{w['boll']['period'] - 1} 点 null；ATR({w['atr_period']}) 首值在 index "
            f"{w['atr_period']}（TR[1..{w['atr_period']}] 均值，首根无前收的 TR 不入样），"
            "之后 RMA alpha=1/period；%b 与 BandWidth 零分母为 null；pct_rank 窗口 "
            f"{w['pct_rank_window']} 需 {w['pct_rank_window']} 个有效点（bandwidth_pct_rank "
            "自 index 38、atr_pct_rank 自 index 33 起非 null）；触发基准（前 10 日高低点、"
            "前一日布林轨、T-1 ATR、此前 20 日均额）全部不含当日；"
            "series 默认输出最近 10 根"),
        "series": points,
        "latest": {
            "trade_date": dates[last],
            "close": close[last],
            "boll": {
                "mid": mid[last], "upper": upper[last], "lower": lower[last],
                "percent_b": pct_b[last],
                "bandwidth": bw[last],
                "bandwidth_pct_rank": bw_rank[last],
                "bandwidth_state": bw_state[last],
                "bandwidth_direction_10": bw_dir[last],
            },
            "atr": {
                "atr14": atr[last], "atr_pct": atr_pct[last],
                "atr_pct_rank": atr_rank[last], "atr_pct_state": atr_state[last],
                "atr_pct_direction_10": atr_dir[last],
            },
            "background": {
                "state": backgrounds[last],
                "bandwidth_pct_rank": bw_rank[last],
                "bandwidth_state": bw_state[last],
                "atr_pct_rank": atr_rank[last],
                "atr_pct_state": atr_state[last],
                "amount_ratio_5_20": ratio[last],
                "amount_contracted": amount_contracted[last],
                "bandwidth_direction_10": bw_dir[last],
                "atr_pct_direction_10": atr_dir[last],
                "amount_direction_10": amt_dir[last],
                "three_way_squeeze": three_way,
                "bandwidth_and_atr_expanding": both_expanding,
                "note": ("压缩只描述波动收缩，方向未知；带宽/ATR/成交额同向收缩是共振"
                         "状态，不是三份独立证据"),
            },
            "macd": {
                "dif": macd["dif"][last],
                "dea": macd["dea"][last],
                "bar": macd["bar"][last],
                "arrangement": macd_states[last]["arrangement"],
                "zero_axis": macd_states[last]["zero_axis"],
                "cross_type": macd_states[last]["cross_type"],
                "cross_bars_since": macd_states[last]["cross_bars_since"],
                "cross_zero_axis": macd_states[last]["cross_zero_axis"],
                "bias": macd_states[last]["bias"],
            },
            "trigger": trigger_latest,
            "confirmation": confirmation_eval(dates, cols, upper, lower, bw, atr),
        },
        "disclosures": {"degraded": degraded},
    }


def bandwidth_pct_rank_null_tail(ranks: Series, n: int) -> bool:
    """最近一根的 bandwidth_pct_rank 是否缺失（暖机/异常时降级披露）。"""
    return n >= 1 and ranks[n - 1] is None


COMPOSITE_FIXED_CLI = {"period": 20, "k": 2.0, "fast": 12, "slow": 26, "signal": 9,
                       "window": 250, "threshold": 0.2, "on": "close"}


def resolve_tail(args, default: int, total: int) -> int:
    """--tail 解析：未给用指标默认值；<=0 表示输出全部（沿用既有 --tail 0 语义）。"""
    raw = args.tail if args.tail is not None else default
    return raw if raw > 0 else total


def _composite_param_error(args, params: dict) -> Optional[str]:
    """两个组合指标固定 proposal.1 口径：改变窗口/阈值的 CLI 参数即 exit 2。"""
    bad = [k for k, want in COMPOSITE_FIXED_CLI.items() if getattr(args, k) != want]
    if params.get("periods"):
        bad.append("periods")
    if not bad:
        return None
    return (f"{args.indicator} 固定 {RULE_VERSION} 口径，不接受改变窗口/阈值的参数: "
            + ", ".join(f"--{b}" for b in bad))


def run_composite(args, params: dict) -> int:
    """price_action / volatility_state 入口：复用 stdin 校验、停牌行剔除、
    披露透传、insufficient_data（exit 0）与 0/1/2 退出码语义。"""
    indicator = args.indicator
    try:
        payload = load_stdin()
        dates, cols, excl = parse_cols(payload["rows"])
    except (ValueError, TypeError, AttributeError) as e:
        emit(_input_error(e))
        return 1
    stock_code = (payload.get("params") or {}).get("stock_code")
    have = len(dates)
    need = required_length(indicator, params)
    if have < need:
        out = {"status": "insufficient_data", "stock_code": stock_code,
               "indicator": indicator,
               "params": {"rule_version": RULE_VERSION},
               "required_length": need, "available_length": have,
               "message": f"计算 {indicator} 至少需要 {need} 根日线，输入仅 {have} 根"}
        if excl:
            out["excluded_suspended"] = _excluded_field(excl)
        _attach_qfq_disclosure(out, payload)
        emit(out)
        return 0
    tail = args.tail if args.tail is not None else 10
    try:
        body = (build_price_action(dates, cols, tail) if indicator == "price_action"
                else build_volatility_state(dates, cols, tail))
    except ValueError as e:
        emit({"status": "error", "error": str(e)})
        return 2
    out = {
        "status": "ok",
        "stock_code": stock_code,
        "indicator": indicator,
        "params": {"rule_version": RULE_VERSION, "tail": tail},
        "required_length": need,
        "available_length": have,
        "data_range": {"start": dates[0], "end": dates[-1]},
    }
    out.update(_round_deep(body))
    out["disclosures"] = {**_qfq_disclosure(payload), **(out.get("disclosures") or {})}
    if excl:
        out["excluded_suspended"] = _excluded_field(excl)
    _attach_qfq_disclosure(out, payload)
    emit(out)
    return 0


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

    tail = resolve_tail(args, 60, len(aligned))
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
                             "corr", "vol_price", "promote", "deviation",
                             "price_action", "volatility_state"])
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
    ap.add_argument("--tail", type=int, default=None,
                    help="输出末尾 N 个点；0=全部（price_action/volatility_state "
                         "默认 10，其余默认 60）")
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
    if args.indicator in ("price_action", "volatility_state"):
        # 组合指标固定 proposal.1 口径：改变窗口/阈值的参数为参数错误（exit 2）
        err = _composite_param_error(args, params)
        if err:
            emit({"status": "error", "error": err})
            return 2
        return run_composite(args, params)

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

    tail = resolve_tail(args, 60, have)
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
