"""THROWAWAY PROTOTYPE (#454) numpy (T, N) matrix DSL evaluator.

Only consumes in-memory arrays built from frozen Parquet input snapshots.
No psycopg2, no network, no qstock_cli / qstock_mcp imports.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .dsl_parser import parse

NAN = np.nan


def clean(a: np.ndarray) -> np.ndarray:
    a = np.asarray(a, dtype=np.float64)
    if np.isinf(a).any():
        a = np.where(np.isinf(a), NAN, a)
    return a


def contains_id(node: Any, name: str) -> bool:
    tag = node[0]
    if tag == "id":
        return node[1] == name
    if tag == "call":
        return any(contains_id(a, name) for a in node[2])
    if tag in ("un",):
        return contains_id(node[2], name)
    if tag == "bin":
        return contains_id(node[2], name) or contains_id(node[3], name)
    if tag == "tern":
        return any(contains_id(x, name) for x in node[1:])
    return False


def macro_expand(node: Any, macro_nodes: dict[str, Any]) -> Any:
    tag = node[0]
    if tag == "id" and node[1] in macro_nodes:
        return macro_nodes[node[1]]
    if tag == "call":
        return ("call", node[1], tuple(macro_expand(a, macro_nodes) for a in node[2]))
    if tag == "un":
        return ("un", node[1], macro_expand(node[2], macro_nodes))
    if tag == "bin":
        return ("bin", node[1], macro_expand(node[2], macro_nodes), macro_expand(node[3], macro_nodes))
    if tag == "tern":
        return ("tern", macro_expand(node[1], macro_nodes), macro_expand(node[2], macro_nodes), macro_expand(node[3], macro_nodes))
    return node


def const_int(node: Any) -> int:
    assert node[0] == "num", f"window arg must be numeric literal, got {node}"
    return int(float(node[1]))


def pad_front(a: np.ndarray, k: int) -> np.ndarray:
    if k <= 0:
        return a
    return np.vstack([np.full((k, a.shape[1]), NAN, dtype=np.float64), a])


def delay(a: np.ndarray, n: int) -> np.ndarray:
    if n == 0:
        return a.copy()
    out = np.full_like(a, NAN)
    out[n:] = a[:-n]
    return out


def roll_sum_cnt(a: np.ndarray, n: int, full: bool = True) -> tuple[np.ndarray, np.ndarray]:
    ap = pad_front(a, n - 1)
    out_s = np.full_like(a, NAN)
    out_c = np.full_like(a, 0.0)
    cs, nc = a.shape
    step = 16
    for t0 in range(0, cs, step):
        t1 = min(cs, t0 + step)
        w = sliding_window_view(ap, n, axis=0)[t0:t1]  # (c, N, n)
        valid = np.isfinite(w)
        cnt = valid.sum(axis=-1).astype(np.float64)
        s = np.where(valid, w, 0.0).sum(axis=-1)
        ok = cnt == n if full else cnt > 0
        out_s[t0:t1] = np.where(ok, s, NAN)
        out_c[t0:t1] = cnt
    return out_s, out_c


class Evaluator:
    def __init__(self, base: dict[str, np.ndarray], univ_mask: np.ndarray, tradestatus: np.ndarray):
        self.base = base
        self.univ = univ_mask
        self.ts = tradestatus
        self.T, self.N = univ_mask.shape

    def eval_factor(self, ast: Any) -> tuple[np.ndarray, dict]:
        memo: dict[Any, np.ndarray] = {}
        meta: dict = {}
        if contains_id(ast, "SELF"):
            mat = self._eval_self(ast)
        else:
            mat = self._eval(ast, memo)
        mat = clean(np.where(self.univ, mat, NAN))
        return mat, meta

    def _eval_self(self, ast: Any) -> np.ndarray:
        # Sequential daily recurrence (Alpha143 only): SELF resolves to previous valid factor state.
        state = np.ones(self.N, dtype=np.float64)
        initialized = np.zeros(self.N, dtype=bool)
        close = self.base["CLOSE"]
        out = np.full((self.T, self.N), NAN, dtype=np.float64)
        for t in range(self.T):
            first_valid = (~initialized) & np.isfinite(close[t])
            state = np.where(first_valid, 1.0, state)
            initialized = initialized | first_valid
            val = self._eval_row(ast, t, state, {})
            valid_row = np.isfinite(val) & (self.ts[t] != 0)
            state = np.where(valid_row, val, state)
            out[t] = np.where(valid_row, val, NAN)
        return out

    def _eval_row(self, node: Any, t: int, self_state: np.ndarray, memo: dict) -> np.ndarray:
        tag = node[0]
        if tag == "num":
            return np.full(self.N, float(node[1]))
        if tag == "id":
            if node[1] == "SELF":
                return self_state.copy()
            v = self.base[node[1]][t]
            return np.where(np.isfinite(v), v, NAN)
        if tag == "un":
            x = self._eval_row(node[2], t, self_state, memo)
            return -x if node[1] == "-" else x
        if tag == "tern":
            c = self._eval_row(node[1], t, self_state, memo)
            a = self._eval_row(node[2], t, self_state, memo)
            b = self._eval_row(node[3], t, self_state, memo)
            return clean(np.where(np.isnan(c), NAN, np.where(c != 0, a, b)))
        if tag == "bin":
            op = node[1]
            l = self._eval_row(node[2], t, self_state, memo)
            r = self._eval_row(node[3], t, self_state, memo)
            return self._bin_op(op, l, r)
        if tag == "call" and node[1] == "DELAY":
            n = const_int(node[2][1])
            if t < n:
                return np.full(self.N, NAN)
            arr_name = node[2][0][1]
            return self.base[arr_name][t - n].copy()
        raise RuntimeError(f"SELF row evaluator unsupported node {node}")

    @staticmethod
    def _bin_op(op: str, l: np.ndarray, r: np.ndarray) -> np.ndarray:
        with np.errstate(all="ignore"):
            if op == "+":
                return clean(l + r)
            if op == "-":
                return clean(l - r)
            if op == "*":
                return clean(l * r)
            if op == "/":
                return clean(np.where(np.abs(r) > 1e-300, l / np.where(np.abs(r) > 1e-300, r, 1.0), NAN))
            if op == "^":
                out = np.full_like(l, NAN)
                m_pos = np.isfinite(l) & np.isfinite(r) & (l > 0)
                out[m_pos] = np.power(l[m_pos], r[m_pos])
                m_z = np.isfinite(l) & np.isfinite(r) & (l == 0) & (r > 0)
                out[m_z] = 0.0
                m_neg = np.isfinite(l) & np.isfinite(r) & (l < 0) & np.isfinite(r) & (np.abs(r - np.round(r)) < 1e-12)
                out[m_neg] = np.power(l[m_neg], r[m_neg])
                return clean(out)
            if op in ("<", "<=", ">", ">=", "==", "!="):
                bad = np.isnan(l) | np.isnan(r)
                with np.errstate(invalid="ignore"):
                    if op == "<":
                        b = l < r
                    elif op == "<=":
                        b = l <= r
                    elif op == ">":
                        b = l > r
                    elif op == ">=":
                        b = l >= r
                    elif op == "==":
                        b = l == r
                    else:
                        b = l != r
                return np.where(bad, NAN, b.astype(np.float64))
            if op == "&":
                l_ok, r_ok = np.isfinite(l), np.isfinite(r)
                false = (l_ok & (l == 0)) | (r_ok & (r == 0))
                true = l_ok & r_ok & (l != 0) & (r != 0)
                return np.where(false, 0.0, np.where(true, 1.0, NAN))
            if op == "||":
                l_ok, r_ok = np.isfinite(l), np.isfinite(r)
                true = (l_ok & (l != 0)) | (r_ok & (r != 0))
                false = l_ok & r_ok & (l == 0) & (r == 0)
                return np.where(true, 1.0, np.where(false, 0.0, NAN))
        raise RuntimeError(f"unknown binary op {op}")

    def _eval(self, node: Any, memo: dict) -> np.ndarray:
        if node in memo:
            return memo[node]
        out = self._eval_uncached(node, memo)
        memo[node] = out
        return out

    def _eval_uncached(self, node: Any, memo: dict) -> np.ndarray:
        tag = node[0]
        if tag == "num":
            return np.full((self.T, self.N), float(node[1]), dtype=np.float64)
        if tag == "id":
            if node[1] == "SEQUENCE":
                raise RuntimeError("bare SEQUENCE outside REGBETA unsupported")
            return clean(self.base[node[1]])
        if tag == "un":
            x = self._eval(node[2], memo)
            return -x if node[1] == "-" else x
        if tag == "bin":
            return self._bin_op(node[1], self._eval(node[2], memo), self._eval(node[3], memo))
        if tag == "tern":
            c = self._eval(node[1], memo)
            a = self._eval(node[2], memo)
            b = self._eval(node[3], memo)
            return clean(np.where(np.isnan(c), NAN, np.where(c != 0, a, b)))
        if tag != "call":
            raise RuntimeError(f"bad AST node {node}")

        name, args = node[1], node[2]
        # FILTER special-case: only Alpha149 uses FILTER, paired inside REGBETA.
        if name == "FILTER":
            raise RuntimeError("standalone FILTER eval unsupported; handled in FILTER(...) REGBETA pair")

        if name == "REGBETA":
            y_ast, x_ast, n_node = args
            if x_ast[0] == "call" and x_ast[1] == "SEQUENCE":
                y = self._eval(y_ast, memo)
                n = const_int(n_node)
                return self._rolling_seq_slope(y, n)
            # Alpha149 compact FILTER pair
            if y_ast[0] == "call" and y_ast[1] == "FILTER":
                return self._eval_alpha149(y_ast, x_ast, const_int(n_node), memo)
            y = self._eval(y_ast, memo)
            x = self._eval(x_ast, memo)
            n = const_int(n_node)
            return self._rolling_slope(y, x, n)

        if name in ("CORR", "COVIANCE"):
            n = const_int(args[2])
        elif len(args) >= 2 and args[1][0] == "num" and name not in ("MAX", "MIN"):
            n = const_int(args[1])
        else:
            n = None
        if name == "DELAY":
            return delay(self._eval(args[0], memo), n)
        if name == "DELTA":
            a = self._eval(args[0], memo)
            return clean(a - delay(a, n))
        if name == "SUM":
            s, _ = roll_sum_cnt(self._eval(args[0], memo), n, full=True)
            return s
        if name == "MEAN":
            s, _ = roll_sum_cnt(self._eval(args[0], memo), n, full=True)
            return s / n
        if name == "STD":
            a = self._eval(args[0], memo)
            return self._rolling_std(a, n)
        if name in ("TSMAX", "TSMIN"):
            return self._rolling_minmax(self._eval(args[0], memo), n, is_max=(name == "TSMAX"))
        if name in ("MAX", "MIN"):
            a = self._eval(args[0], memo)
            b = self._eval(args[1], memo)
            with np.errstate(invalid="ignore"):
                bad = np.isnan(a) | np.isnan(b)
                v = np.maximum(a, b) if name == "MAX" else np.minimum(a, b)
            return np.where(bad, NAN, v)
        if name == "PROD":
            return self._rolling_prod(self._eval(args[0], memo), n)
        if name == "CORR" or name == "COVIANCE":
            a, b = self._eval(args[0], memo), self._eval(args[1], memo)
            return self._rolling_corr_cov(a, b, n, cov=(name == "COVIANCE"))
        if name == "RANK":
            return self._rank_cs(self._eval(args[0], memo))
        if name == "TSRANK":
            return self._tsrank(self._eval(args[0], memo), n)
        if name == "SMA":
            return self._sma(self._eval(args[0], memo), n, float(args[2][1]))
        if name == "WMA":
            return self._wma(self._eval(args[0], memo), n)
        if name == "DECAYLINEAR":
            return self._decay(self._eval(args[0], memo), n)
        if name in ("HIGHDAY", "LOWDAY"):
            return self._highlowday(self._eval(args[0], memo), n, is_high=(name == "HIGHDAY"))
        if name == "COUNT":
            return self._count(self._eval(args[0], memo), n)
        if name == "SUMIF":
            return self._sumif(self._eval(args[0], memo), n, self._eval(args[2], memo))
        if name == "LOG":
            a = self._eval(args[0], memo)
            with np.errstate(all="ignore"):
                return np.where(a > 0, np.log(np.where(a > 0, a, 1.0)), NAN)
        if name == "ABS":
            return np.abs(self._eval(args[0], memo))
        if name == "SIGN":
            a = self._eval(args[0], memo)
            return np.where(np.isnan(a), NAN, np.sign(a))
        raise RuntimeError(f"unsupported operator {name}")

    def _rolling_std(self, a: np.ndarray, n: int) -> np.ndarray:
        if n <= 1:
            return np.full_like(a, NAN)
        ap = pad_front(a, n - 1)
        out = np.full_like(a, NAN)
        for t0 in range(0, self.T, 16):
            t1 = min(self.T, t0 + 16)
            w = sliding_window_view(ap, n, axis=0)[t0:t1]
            valid = np.isfinite(w)
            cnt = valid.sum(axis=-1)
            s1 = np.where(valid, w, 0.0).sum(axis=-1)
            mean = s1 / np.maximum(cnt, 1)
            dev = np.where(valid, w - mean[..., None], 0.0)
            ss = (dev * dev).sum(axis=-1)
            out[t0:t1] = np.where(cnt == n, np.sqrt(np.maximum(ss / (n - 1), 0.0)), NAN)
        return out

    def _rolling_minmax(self, a: np.ndarray, n: int, is_max: bool) -> np.ndarray:
        ap = pad_front(a, n - 1)
        out = np.full_like(a, NAN)
        sentinel = -np.inf if is_max else np.inf
        for t0 in range(0, self.T, 16):
            t1 = min(self.T, t0 + 16)
            w = sliding_window_view(ap, n, axis=0)[t0:t1]
            valid = np.isfinite(w)
            cnt = valid.sum(axis=-1)
            v = np.max(np.where(valid, w, sentinel), axis=-1) if is_max else np.min(np.where(valid, w, sentinel), axis=-1)
            out[t0:t1] = np.where(cnt == n, v, NAN)
        return out

    def _rolling_prod(self, a: np.ndarray, n: int) -> np.ndarray:
        ap = pad_front(a, n - 1)
        out = np.full_like(a, NAN)
        for t0 in range(0, self.T, 16):
            t1 = min(self.T, t0 + 16)
            w = sliding_window_view(ap, n, axis=0)[t0:t1]
            valid = np.isfinite(w)
            cnt = valid.sum(axis=-1)
            p = np.prod(np.where(valid, w, 1.0), axis=-1)
            out[t0:t1] = np.where(cnt == n, p, NAN)
        return clean(out)

    def _rolling_corr_cov(self, a: np.ndarray, b: np.ndarray, n: int, cov: bool) -> np.ndarray:
        ap, bp = pad_front(a, n - 1), pad_front(b, n - 1)
        out = np.full_like(a, NAN)
        for t0 in range(0, self.T, 8):
            t1 = min(self.T, t0 + 8)
            wa = sliding_window_view(ap, n, axis=0)[t0:t1]
            wb = sliding_window_view(bp, n, axis=0)[t0:t1]
            valid = np.isfinite(wa) & np.isfinite(wb)
            cnt = valid.sum(axis=-1)
            sa = np.where(valid, wa, 0.0).sum(axis=-1)
            sb = np.where(valid, wb, 0.0).sum(axis=-1)
            ma = sa / np.maximum(cnt, 1)
            mb = sb / np.maximum(cnt, 1)
            da = np.where(valid, wa - ma[..., None], 0.0)
            db = np.where(valid, wb - mb[..., None], 0.0)
            vaa = (da * da).sum(axis=-1)
            vbb = (db * db).sum(axis=-1)
            cab = (da * db).sum(axis=-1)
            denom = np.sqrt(vaa * vbb)
            val = cab / (n - 1) if cov else np.where(denom > 1e-24, cab / np.where(denom > 1e-24, denom, 1.0), NAN)
            out[t0:t1] = np.where((cnt == n) & (n > 1), val, NAN)
        return clean(out)

    def _rolling_slope(self, y: np.ndarray, x: np.ndarray, n: int) -> np.ndarray:
        yp, xp = pad_front(y, n - 1), pad_front(x, n - 1)
        out = np.full_like(y, NAN)
        for t0 in range(0, self.T, 8):
            t1 = min(self.T, t0 + 8)
            wy = sliding_window_view(yp, n, axis=0)[t0:t1]
            wx = sliding_window_view(xp, n, axis=0)[t0:t1]
            valid = np.isfinite(wy) & np.isfinite(wx)
            cnt = valid.sum(axis=-1)
            my = np.where(valid, wy, 0.0).sum(axis=-1) / np.maximum(cnt, 1)
            mx = np.where(valid, wx, 0.0).sum(axis=-1) / np.maximum(cnt, 1)
            dy = np.where(valid, wy - my[..., None], 0.0)
            dx = np.where(valid, wx - mx[..., None], 0.0)
            varx = (dx * dx).sum(axis=-1)
            cov = (dx * dy).sum(axis=-1)
            ok = (cnt == n) & (varx > 1e-20)
            out[t0:t1] = np.where(ok, cov / np.where(ok, varx, 1.0), NAN)
        return clean(out)

    def _rolling_seq_slope(self, y: np.ndarray, n: int) -> np.ndarray:
        # X window constant [0..n-1]; slope invariant to x shift.
        xw = np.arange(n, dtype=np.float64)
        xm = xw.mean()
        vx = ((xw - xm) ** 2).sum()
        yp = pad_front(y, n - 1)
        out = np.full_like(y, NAN)
        for t0 in range(0, self.T, 16):
            t1 = min(self.T, t0 + 16)
            wy = sliding_window_view(yp, n, axis=0)[t0:t1]
            valid = np.isfinite(wy)
            cnt = valid.sum(axis=-1)
            my = np.where(valid, wy, 0.0).sum(axis=-1) / np.maximum(cnt, 1)
            dy = np.where(valid, wy - my[..., None], 0.0)
            cov = (dy * (xw - xm)).sum(axis=-1)
            ok = (cnt == n) & (vx > 0)
            out[t0:t1] = np.where(ok, cov / vx, NAN)
        return out

    def _eval_alpha149(self, y_ast: Any, x_ast: Any, n: int, memo: dict) -> np.ndarray:
        # REGBETA(FILTER(Y,c1), FILTER(X,c2), 252): market-scalar compact date selection.
        assert y_ast[1] == "FILTER" and x_ast[1] == "FILTER"
        y = self._eval(y_ast[2][0], memo)
        x = self._eval(x_ast[2][0], memo)
        c1 = self._eval(y_ast[2][1], memo)
        c2 = self._eval(x_ast[2][1], memo)
        # c1, c2 are market-wide series broadcast across stocks; take col 0 for date condition.
        cond_dates = (np.isfinite(c1[:, 0])) & (c1[:, 0] != 0) & np.isfinite(c2[:, 0]) & (c2[:, 0] != 0)
        out = np.full_like(y, NAN)
        sel_history: list[int] = []
        for t in range(self.T):
            if cond_dates[t]:
                sel_history.append(t)
            # Most recent up to max_samples=252 candidate dates; pairwise non-NaN per stock handled by mask on those dates.
            cand = sel_history[-n:]
            if len(cand) < 126:
                continue
            idx = np.asarray(cand, dtype=int)
            yy, xx = y[idx], x[idx]  # (k, N)
            valid = np.isfinite(yy) & np.isfinite(xx)
            cnt = valid.sum(axis=0).astype(np.float64)
            sy = np.where(valid, yy, 0.0).sum(axis=0)
            sx = np.where(valid, xx, 0.0).sum(axis=0)
            my = sy / np.maximum(cnt, 1)
            mx = sx / np.maximum(cnt, 1)
            dy = np.where(valid, yy - my, 0.0)
            dx = np.where(valid, xx - mx, 0.0)
            varx = (dx * dx).sum(axis=0)
            cov = (dx * dy).sum(axis=0)
            ok = (cnt >= 126) & (varx > 1e-20)
            out[t] = np.where(ok, cov / np.where(ok, varx, 1.0), NAN)
        return out

    def _rank_cs(self, x: np.ndarray) -> np.ndarray:
        xm = np.where(self.univ, x, NAN)
        out = np.full_like(x, NAN)
        for t in range(self.T):
            row = xm[t]
            valid = np.isfinite(row)
            n = int(valid.sum())
            if n < 30:
                continue
            idx = np.flatnonzero(valid)
            v = row[idx]
            order = np.argsort(v, kind="mergesort")
            sv = v[order]
            starts = np.flatnonzero(np.r_[True, sv[1:] != sv[:-1]])
            ends = np.r_[starts[1:], len(sv)]
            avg_r = (starts + 1 + ends) / 2.0
            r_sorted = np.repeat(avg_r, ends - starts)
            ranks = np.empty(n, dtype=np.float64)
            ranks[order] = r_sorted
            out[t, idx] = ranks / n
        return out

    def _tsrank(self, a: np.ndarray, n: int) -> np.ndarray:
        lt = np.zeros_like(a)
        eq = np.ones_like(a)
        full_ok = np.isfinite(a)
        for k in range(1, n):
            dk = delay(a, k)
            ok = np.isfinite(dk) & np.isfinite(a)
            with np.errstate(invalid="ignore"):
                lt = lt + np.where(ok & (dk < a), 1.0, 0.0)
                eq = eq + np.where(ok & (dk == a), 1.0, 0.0)
            full_ok = full_ok & np.isfinite(dk)
        r = lt + (eq + 1.0) / 2.0
        return np.where(full_ok, r / n, NAN)

    def _sma(self, a: np.ndarray, n: int, m: int) -> np.ndarray:
        alpha = m / n
        state = np.full(a.shape[1], NAN)
        out = np.full_like(a, NAN)
        for t in range(self.T):
            at = a[t]
            v = np.isfinite(at)
            state = np.where(v, np.where(np.isfinite(state), alpha * at + (1.0 - alpha) * state, at), state)
            out[t] = np.where(v, state, NAN)
        return out

    def _wma(self, a: np.ndarray, n: int) -> np.ndarray:
        raw_w = np.array([0.9 ** k for k in range(n)], dtype=np.float64)
        w = raw_w / raw_w.sum()
        acc = np.zeros_like(a)
        full_ok = np.ones_like(a, dtype=bool)
        for k in range(n):
            dk = delay(a, k)
            acc = acc + w[k] * np.where(np.isfinite(dk), dk, 0.0)
            full_ok = full_ok & np.isfinite(dk)
        return np.where(full_ok, acc, NAN)

    def _decay(self, a: np.ndarray, d: int) -> np.ndarray:
        wsum = d * (d + 1) / 2.0
        acc = np.zeros_like(a)
        full_ok = np.ones_like(a, dtype=bool)
        for k in range(d):
            wt = (d - k) / wsum
            dk = delay(a, k)
            acc = acc + wt * np.where(np.isfinite(dk), dk, 0.0)
            full_ok = full_ok & np.isfinite(dk)
        return np.where(full_ok, acc, NAN)

    def _highlowday(self, a: np.ndarray, n: int, is_high: bool) -> np.ndarray:
        out = np.full_like(a, NAN)
        ap = pad_front(a, n - 1)
        for t0 in range(0, self.T, 16):
            t1 = min(self.T, t0 + 16)
            w = sliding_window_view(ap, n, axis=0)[t0:t1]  # j=0 oldest, j=n-1 today
            valid = np.isfinite(w)
            cnt = valid.sum(axis=-1)
            b = np.full((t1 - t0, w.shape[1]), -np.inf if is_high else np.inf)
            d = np.full((t1 - t0, w.shape[1]), float(n + 1))
            for j in range(n):
                col = w[:, :, j]
                ok = np.isfinite(col)
                better = (col >= b) if is_high else (col <= b)
                upd = ok & better
                b = np.where(upd, col, b)
                d = np.where(upd, float((n - 1) - j), d)
            out[t0:t1] = np.where(cnt == n, d, NAN)
        return out

    def _count(self, cond: np.ndarray, n: int) -> np.ndarray:
        istrue = (np.isfinite(cond)) & (cond != 0)
        s = np.zeros_like(cond)
        full_ok = np.isfinite(cond)
        for k in range(n):
            dk = delay(istrue.astype(np.float64), k)
            dc = delay(cond, k)
            s = s + np.where(np.isfinite(dk), dk, 0.0)
            full_ok = full_ok & np.isfinite(dc)
        return np.where(full_ok, s, NAN)

    def _sumif(self, a: np.ndarray, n: int, cond: np.ndarray) -> np.ndarray:
        s = np.zeros_like(a)
        full_ok = np.isfinite(cond)
        for k in range(n):
            ak, ck = delay(a, k), delay(cond, k)
            term = np.where(np.isfinite(ak) & np.isfinite(ck) & (ck != 0), ak, 0.0)
            s = s + term
            full_ok = full_ok & np.isfinite(ck)
        return np.where(full_ok, s, NAN)
