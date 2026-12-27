"""`ops_v1` 纯 numpy 算子内核（Spec #459 §3.2 / ADR 0040、0043）。

约定：矩阵算子作用于 `(T, N)`（时间槽 `T` × 股票 `N`）`float64` 数组，逐元素算子对任意广播形状成立。
- 所有 `±inf` 统一经 `_clean` 映射为 `NaN`；缺失/域错误不填 0。
- 滚动窗口按交易日历固定 `n` 个连续槽位；除 `SMA` 状态规则与 A149 `FILTER` compact 外要求窗口满 `n` 非 NaN。
- 所有 OLS 只调用 `numpy.linalg.lstsq(..., rcond=None)`（SVD），严禁 `inv`/`solve`/正规方程求逆。
"""
from __future__ import annotations

from collections.abc import Sequence

import numpy as np

NAN = np.nan


def _clean(a: np.ndarray) -> np.ndarray:
    arr = np.asarray(a, dtype=np.float64)
    if np.isinf(arr).any():
        return np.where(np.isinf(arr), NAN, arr)
    return arr


def _full_window_mask(valid_bool: np.ndarray, n: int) -> np.ndarray:
    cnt = rolling_non_nan_count(valid_bool, n)
    return cnt == n


def rolling_non_nan_count(a: np.ndarray, n: int) -> np.ndarray:
    arr = np.asarray(a, dtype=bool)
    out = np.zeros(arr.shape, dtype=np.float64)
    for k in range(n):
        out += delay(arr.astype(np.float64), k)
    return out


def delay(a: np.ndarray, n: int) -> np.ndarray:
    arr = np.asarray(a, dtype=np.float64)
    n = int(n)
    if n < 0:
        raise ValueError(f"DELAY n 必须 >= 0，实得 {n}")
    if n == 0:
        return arr.copy()
    out = np.full_like(arr, NAN)
    if n < arr.shape[0]:
        out[n:] = arr[:-n]
    return out


def rolling_delta(a: np.ndarray, n: int) -> np.ndarray:
    arr = np.asarray(a, dtype=np.float64)
    return _clean(arr - delay(arr, int(n)))


def pow_real(base: np.ndarray, exp: np.ndarray) -> np.ndarray:
    b = np.asarray(base, dtype=np.float64)
    e = np.asarray(exp, dtype=np.float64)
    b, e = np.broadcast_arrays(b, e)
    out = np.full(b.shape, NAN, dtype=np.float64)
    fin = np.isfinite(b) & np.isfinite(e)
    pos = fin & (b > 0.0)
    with np.errstate(all="ignore"):
        out[pos] = np.power(b[pos], e[pos])
    zero_base = fin & (b == 0.0) & (e > 0.0)
    out[zero_base] = 0.0
    neg_int_exp = fin & (b < 0.0) & (e == np.round(e))
    with np.errstate(all="ignore"):
        out[neg_int_exp] = np.power(b[neg_int_exp], e[neg_int_exp])
    return _clean(out)


def kleene_and(l: np.ndarray, r: np.ndarray) -> np.ndarray:
    a = np.asarray(l, dtype=np.float64)
    b = np.asarray(r, dtype=np.float64)
    lok, rok = np.isfinite(a), np.isfinite(b)
    false = (lok & (a == 0.0)) | (rok & (b == 0.0))
    true = lok & rok & (a != 0.0) & (b != 0.0)
    return np.where(false, 0.0, np.where(true, 1.0, NAN))


def kleene_or(l: np.ndarray, r: np.ndarray) -> np.ndarray:
    a = np.asarray(l, dtype=np.float64)
    b = np.asarray(r, dtype=np.float64)
    lok, rok = np.isfinite(a), np.isfinite(b)
    true = (lok & (a != 0.0)) | (rok & (b != 0.0))
    false = lok & rok & (a == 0.0) & (b == 0.0)
    return np.where(true, 1.0, np.where(false, 0.0, NAN))


def ternary(cond: np.ndarray, true_val: np.ndarray, false_val: np.ndarray) -> np.ndarray:
    """Kleene 安全三元：cond NaN -> NaN，先选择分支再清洗，避免未选支 inf/NaN 算术污染。"""
    c = np.asarray(cond, dtype=np.float64)
    t = np.asarray(true_val, dtype=np.float64)
    f = np.asarray(false_val, dtype=np.float64)
    c, t, f = np.broadcast_arrays(c, t, f)
    chosen = np.where(np.isnan(c), NAN, np.where(c != 0.0, t, f))
    return _clean(chosen)


def binary_op(op: str, l: np.ndarray, r: np.ndarray) -> np.ndarray:
    a = np.asarray(l, dtype=np.float64)
    b = np.asarray(r, dtype=np.float64)
    with np.errstate(all="ignore"):
        if op == "+":
            return _clean(a + b)
        if op == "-":
            return _clean(a - b)
        if op == "*":
            return _clean(a * b)
        if op == "/":
            ok = np.isfinite(b) & (b != 0.0)
            out = np.full(np.broadcast(a, b).shape, NAN, dtype=np.float64)
            out = np.where(ok, a / np.where(ok, b, 1.0), NAN)
            return _clean(out)
        if op == "^":
            return pow_real(a, b)
        if op in ("<", "<=", ">", ">=", "==", "!="):
            bad = np.isnan(a) | np.isnan(b)
            if op == "<":
                raw = a < b
            elif op == "<=":
                raw = a <= b
            elif op == ">":
                raw = a > b
            elif op == ">=":
                raw = a >= b
            elif op == "==":
                raw = a == b
            else:
                raw = a != b
            return np.where(bad, NAN, raw.astype(np.float64))
        if op == "&":
            return kleene_and(a, b)
        if op == "||":
            return kleene_or(a, b)
    raise ValueError(f"未知二元算子 {op!r}")


def binary_max(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    x, y = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
    return np.where(np.isnan(x) | np.isnan(y), NAN, np.maximum(x, y))


def binary_min(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    x, y = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
    return np.where(np.isnan(x) | np.isnan(y), NAN, np.minimum(x, y))


def log_safe(a: np.ndarray) -> np.ndarray:
    x = np.asarray(a, dtype=np.float64)
    with np.errstate(all="ignore"):
        out = np.where(x > 0.0, np.log(np.where(x > 0.0, x, 1.0)), NAN)
    return _clean(out)


def sqrt_safe(a: np.ndarray) -> np.ndarray:
    x = np.asarray(a, dtype=np.float64)
    with np.errstate(all="ignore"):
        out = np.where(x >= 0.0, np.sqrt(np.where(x >= 0.0, x, 0.0)), NAN)
    return _clean(out)


def sign(a: np.ndarray) -> np.ndarray:
    x = np.asarray(a, dtype=np.float64)
    out = np.zeros(x.shape, dtype=np.float64)
    out[x > 0.0] = 1.0
    out[x < 0.0] = -1.0
    out[~np.isfinite(x)] = NAN
    return out


def rolling_sum(a: np.ndarray, n: int) -> np.ndarray:
    x = np.asarray(a, dtype=np.float64)
    full = _full_window_mask(np.isfinite(x), n)
    total = np.zeros(x.shape, dtype=np.float64)
    for k in range(n):
        dk = delay(x, k)
        total += np.where(np.isfinite(dk), dk, 0.0)
    return np.where(full, _clean(total), NAN)


def rolling_mean(a: np.ndarray, n: int) -> np.ndarray:
    return rolling_sum(a, n) / float(n)


def rolling_prod(a: np.ndarray, n: int) -> np.ndarray:
    x = np.asarray(a, dtype=np.float64)
    full = _full_window_mask(np.isfinite(x), n)
    prod = np.ones(x.shape, dtype=np.float64)
    with np.errstate(all="ignore"):
        for k in range(n):
            dk = delay(x, k)
            prod *= np.where(np.isfinite(dk), dk, 1.0)
    return np.where(full, _clean(prod), NAN)


def rolling_std(a: np.ndarray, n: int) -> np.ndarray:
    if n < 2:
        return np.full_like(np.asarray(a, dtype=np.float64), NAN)
    x = np.asarray(a, dtype=np.float64)
    mean = rolling_mean(x, n)
    ss = np.zeros(x.shape, dtype=np.float64)
    for k in range(n):
        dk = delay(x, k)
        dev = np.where(np.isfinite(dk) & np.isfinite(mean), dk - mean, 0.0)
        ss += dev * dev
    full = _full_window_mask(np.isfinite(x), n)
    return np.where(full, np.sqrt(np.maximum(ss / float(n - 1), 0.0)), NAN)


def tsmax(a: np.ndarray, n: int) -> np.ndarray:
    x = np.asarray(a, dtype=np.float64)
    full = _full_window_mask(np.isfinite(x), n)
    out = np.full(x.shape, -np.inf, dtype=np.float64)
    for k in range(n):
        dk = delay(x, k)
        out = np.where(np.isfinite(dk), np.maximum(out, dk), out)
    return np.where(full, out, NAN)


def tsmin(a: np.ndarray, n: int) -> np.ndarray:
    x = np.asarray(a, dtype=np.float64)
    full = _full_window_mask(np.isfinite(x), n)
    out = np.full(x.shape, np.inf, dtype=np.float64)
    for k in range(n):
        dk = delay(x, k)
        out = np.where(np.isfinite(dk), np.minimum(out, dk), out)
    return np.where(full, out, NAN)


def wma(a: np.ndarray, n: int) -> np.ndarray:
    x = np.asarray(a, dtype=np.float64)
    weights = np.array([0.9 ** k for k in range(n)], dtype=np.float64)
    weights = weights / weights.sum()
    acc = np.zeros(x.shape, dtype=np.float64)
    for k in range(n):
        dk = delay(x, k)
        acc += weights[k] * np.where(np.isfinite(dk), dk, 0.0)
    return np.where(_full_window_mask(np.isfinite(x), n), _clean(acc), NAN)


def decay_linear(a: np.ndarray, d: int) -> np.ndarray:
    x = np.asarray(a, dtype=np.float64)
    denom = float(d * (d + 1)) / 2.0
    acc = np.zeros(x.shape, dtype=np.float64)
    for k in range(d):
        dk = delay(x, k)
        acc += ((d - k) / denom) * np.where(np.isfinite(dk), dk, 0.0)
    return np.where(_full_window_mask(np.isfinite(x), d), _clean(acc), NAN)


def count(cond: np.ndarray, n: int) -> np.ndarray:
    c = np.asarray(cond, dtype=np.float64)
    fin = np.isfinite(c)
    return np.where(_full_window_mask(fin, n), rolling_non_nan_count(fin & (c != 0.0), n), NAN)


def sumif(a: np.ndarray, n: int, cond: np.ndarray) -> np.ndarray:
    x = np.asarray(a, dtype=np.float64)
    c = np.asarray(cond, dtype=np.float64)
    cond_fin = np.isfinite(c)
    take = cond_fin & (c != 0.0)
    term = np.where(take & np.isfinite(x), x, 0.0)
    total = np.zeros(x.shape, dtype=np.float64)
    for k in range(n):
        total += delay(term, k)
    cond_full = _full_window_mask(cond_fin, n)
    # 非破坏掩码：cond False 槽即便 A 为 NaN 也贡献 0；但 cond True 槽的 A 必须非 NaN
    taken_bad = take & ~np.isfinite(x)
    bad_cnt = np.zeros(x.shape, dtype=np.float64)
    for k in range(n):
        bad_cnt += delay(taken_bad.astype(np.float64), k)
    return np.where(cond_full & (bad_cnt == 0.0), _clean(total), NAN)


def tsrank(a: np.ndarray, n: int) -> np.ndarray:
    x = np.asarray(a, dtype=np.float64)
    lt = np.zeros(x.shape, dtype=np.float64)
    eq = np.ones(x.shape, dtype=np.float64)
    cur_ok = np.isfinite(x)
    for k in range(1, n):
        dk = delay(x, k)
        ok = np.isfinite(dk) & cur_ok
        lt += np.where(ok & (dk < x), 1.0, 0.0)
        eq += np.where(ok & (dk == x), 1.0, 0.0)
    r = (lt + (eq + 1.0) / 2.0) / float(n)
    return np.where(_full_window_mask(cur_ok, n), r, NAN)


def highday(a: np.ndarray, n: int) -> np.ndarray:
    return _highlowday(a, n, is_high=True)


def lowday(a: np.ndarray, n: int) -> np.ndarray:
    return _highlowday(a, n, is_high=False)


def _highlowday(a: np.ndarray, n: int, *, is_high: bool) -> np.ndarray:
    x = np.asarray(a, dtype=np.float64)
    ext = tsmax(x, n) if is_high else tsmin(x, n)
    d = np.full(x.shape, NAN, dtype=np.float64)
    # 从老到新 k=n-1..0 依次覆盖 -> 保留最小 lag（最近并列极值）
    for k in range(n - 1, -1, -1):
        dk = delay(x, k)
        hit = np.isfinite(dk) & np.isfinite(ext) & (dk == ext)
        d = np.where(hit, float(k), d)
    return d


def corr(a: np.ndarray, b: np.ndarray, n: int) -> np.ndarray:
    x, y = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
    both = np.isfinite(x) & np.isfinite(y)
    cnt = rolling_non_nan_count(both.astype(np.float64), n)
    full = cnt == n
    # 只累加共同非 NaN 槽（G-CORR 固定 n 日历槽 cnt==n 消歧）
    sx = np.zeros(x.shape, dtype=np.float64)
    sy = np.zeros(x.shape, dtype=np.float64)
    for k in range(n):
        xk, yk = delay(x, k), delay(y, k)
        bk = np.isfinite(xk) & np.isfinite(yk)
        sx += np.where(bk, xk, 0.0)
        sy += np.where(bk, yk, 0.0)
    mx = sx / np.maximum(cnt, 1.0)
    my = sy / np.maximum(cnt, 1.0)
    vxx = np.zeros(x.shape, dtype=np.float64)
    vyy = np.zeros(y.shape, dtype=np.float64)
    vxy = np.zeros(x.shape, dtype=np.float64)
    for k in range(n):
        xk, yk = delay(x, k), delay(y, k)
        bk = np.isfinite(xk) & np.isfinite(yk)
        dx = np.where(bk, xk - mx, 0.0)
        dy = np.where(bk, yk - my, 0.0)
        vxx += dx * dx
        vyy += dy * dy
        vxy += dx * dy
    # 精确窗口极差守卫：常数序列（max==min）直接判零方差 NaN，不受浮点均值舍入残差干扰。
    nonzero_spread = (tsmax(x, n) > tsmin(x, n)) & (tsmax(y, n) > tsmin(y, n))
    den = np.sqrt(vxx * vyy)
    return np.where(full & nonzero_spread & (den > 1e-24), _clean(vxy / np.where(den > 1e-24, den, 1.0)), NAN)


def coviance(a: np.ndarray, b: np.ndarray, n: int) -> np.ndarray:
    if n < 2:
        return np.full_like(np.asarray(a, dtype=np.float64), NAN)
    x, y = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
    both = np.isfinite(x) & np.isfinite(y)
    cnt = rolling_non_nan_count(both.astype(np.float64), n)
    sx = np.zeros(x.shape, dtype=np.float64)
    sy = np.zeros(x.shape, dtype=np.float64)
    for k in range(n):
        xk, yk = delay(x, k), delay(y, k)
        bk = np.isfinite(xk) & np.isfinite(yk)
        sx += np.where(bk, xk, 0.0)
        sy += np.where(bk, yk, 0.0)
    mx = sx / np.maximum(cnt, 1.0)
    my = sy / np.maximum(cnt, 1.0)
    vxy = np.zeros(x.shape, dtype=np.float64)
    for k in range(n):
        xk, yk = delay(x, k), delay(y, k)
        bk = np.isfinite(xk) & np.isfinite(yk)
        vxy += np.where(bk, (xk - mx) * (yk - my), 0.0)
    return np.where(cnt == n, _clean(vxy / float(n - 1)), NAN)


def rank_cs(
    x: np.ndarray,
    *,
    min_valid: int = 30,
    universe_mask: np.ndarray | None = None,
) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    if universe_mask is not None:
        arr = np.where(universe_mask, arr, NAN)
    out = np.full(arr.shape, NAN, dtype=np.float64)
    for t in range(arr.shape[0]):
        row = arr[t]
        valid = np.isfinite(row)
        n_valid = int(valid.sum())
        if n_valid < min_valid:
            continue
        cols = np.flatnonzero(valid)
        vals = row[cols]
        order = np.argsort(vals, kind="mergesort")
        sorted_vals = vals[order]
        starts = np.flatnonzero(np.r_[True, sorted_vals[1:] != sorted_vals[:-1]])
        ends = np.r_[starts[1:], n_valid]
        avg_ranks = (starts + 1.0 + ends) / 2.0
        ranks = np.empty(n_valid, dtype=np.float64)
        ranks[order] = np.repeat(avg_ranks, ends - starts)
        out[t, cols] = ranks / float(n_valid)
    return out


def sma(a: np.ndarray, n: int, m: float) -> np.ndarray:
    x = np.asarray(a, dtype=np.float64)
    alpha = float(m) / float(n)
    state = np.full(x.shape[1], NAN, dtype=np.float64)
    out = np.full(x.shape, NAN, dtype=np.float64)
    for t in range(x.shape[0]):
        at = x[t]
        ok = np.isfinite(at)
        prev_ok = np.isfinite(state)
        nxt = np.where(prev_ok, alpha * at + (1.0 - alpha) * state, at)
        state = np.where(ok, nxt, state)
        out[t] = np.where(ok, state, NAN)
    return out


def _ols_slope_window(ys: np.ndarray, xs: np.ndarray) -> float:
    n = len(ys)
    xm = float(np.mean(xs))
    sxx = float(np.sum((xs - xm) ** 2))
    if sxx <= 1e-20:
        return NAN
    X = np.column_stack([xs, np.ones(n, dtype=np.float64)])
    beta = np.linalg.lstsq(X, ys, rcond=None)[0]
    return float(beta[0])


def regbeta(y: np.ndarray, x: np.ndarray, n: int) -> np.ndarray:
    ym, xm = np.asarray(y, dtype=np.float64), np.asarray(x, dtype=np.float64)
    both = np.isfinite(ym) & np.isfinite(xm)
    full = rolling_non_nan_count(both.astype(np.float64), n) == n
    out = np.full(ym.shape, NAN, dtype=np.float64)
    for t in range(n - 1, ym.shape[0]):
        cols = np.flatnonzero(full[t])
        for i in cols:
            ys = ym[t - n + 1 : t + 1, i]
            xs = xm[t - n + 1 : t + 1, i]
            out[t, i] = _ols_slope_window(ys, xs)
    return out


def regbeta_sequence(y: np.ndarray, n: int) -> np.ndarray:
    ym = np.asarray(y, dtype=np.float64)
    full = _full_window_mask(np.isfinite(ym), n)
    out = np.full(ym.shape, NAN, dtype=np.float64)
    xs = np.arange(1, n + 1, dtype=np.float64)
    X = np.column_stack([xs, np.ones(n, dtype=np.float64)])
    for t in range(n - 1, ym.shape[0]):
        cols = np.flatnonzero(full[t])
        for i in cols:
            ys = ym[t - n + 1 : t + 1, i]
            beta = np.linalg.lstsq(X, ys, rcond=None)[0]
            out[t, i] = float(beta[0])
    return out


def regresi(y: np.ndarray, xs: Sequence[np.ndarray], n: int) -> np.ndarray:
    ym = np.asarray(y, dtype=np.float64)
    xms = [np.asarray(x, dtype=np.float64) for x in xs]
    pair_ok = np.isfinite(ym).copy()
    for x in xms:
        pair_ok &= np.isfinite(x)
    full = rolling_non_nan_count(pair_ok.astype(np.float64), n) == n
    out = np.full(ym.shape, NAN, dtype=np.float64)
    k = len(xms)
    for t in range(n - 1, ym.shape[0]):
        cols = np.flatnonzero(full[t])
        for i in cols:
            Xmat = np.empty((n, k + 1), dtype=np.float64)
            for j, x in enumerate(xms):
                Xmat[:, j] = x[t - n + 1 : t + 1, i]
            Xmat[:, k] = 1.0
            yv = ym[t - n + 1 : t + 1, i]
            beta = np.linalg.lstsq(Xmat, yv, rcond=None)[0]
            res = float(yv[-1] - np.dot(Xmat[-1], beta))
            if np.isfinite(res):
                out[t, i] = res
    return out
