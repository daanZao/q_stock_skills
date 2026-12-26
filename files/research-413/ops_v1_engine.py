"""#413 research evaluator for frozen gtja191_v1 / ops_v1 (#402), pure offline numpy.

Single recursive _ev(node) -> (value, reason) with invariant: finite(value) => reason == 0.
All evaluation on (T, N) float64 matrices; macro DTM/DBM/TR/HD/LD expanded from frozen
macro_definitions; RET is supplied as a base input matrix per #402 builtin_series.

Sensitivity switches (explicit Run Manifest fields, never mutate frozen registry):
- rank_scale: 'percentile_0_1' (frozen RANK r/N, TSRANK r/n) or 'int_1_N' (#396 int comparison).
- filter_variant: 'c1_pairwise_compact' (frozen #402 C1 per-stock valid pair compact) or
  'market_condition_last252' (market condition date last 252 + stock pairwise cnt>=126 variant).
- self_init_value: recursion_config init_value (default 1.0), parameterized for item 3.

Reason codes: see REASON_NAMES below.
"""
from __future__ import annotations

from typing import Any

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from dsl_parser import parse

NAN = np.nan
R_SUSP = 1
R_NONUNIV = 2
R_WINDOW = 3
R_CORR0 = 4
R_REGVAR0 = 5
R_DIV0 = 6
R_LOG = 7
R_POW = 8
R_FILTER_N = 9
R_FF_MISSING = 10
R_CHILD = 11

REASON_NAMES = {
    0: "valid_finite",
    1: "excluded_suspended",
    2: "excluded_outside_universe_non_st",
    3: "window_or_history_slots_shortage",
    4: "corr_or_cov_zero_variance",
    5: "reg_zero_variance_or_degenerate",
    6: "division_by_zero",
    7: "log_nonpositive_input",
    8: "pow_domain_or_nonfinite",
    9: "filter_min_valid_pairs_shortage",
    10: "external_ff_input_missing",
    11: "input_or_propagated_nan",
}


def clean(a: np.ndarray) -> np.ndarray:
    a = np.asarray(a, dtype=np.float64)
    return np.where(np.isfinite(a), a, NAN) if np.isinf(a).any() else a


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
    if n < a.shape[0]:
        out[n:] = a[:-n]
    return out


def wsum(arr: np.ndarray, n: int) -> np.ndarray:
    """Exact sum of last n rows [t-n+1..t] treating NaN as 0; shape always (T, N)."""
    z = np.where(np.isfinite(arr), arr, 0.0)
    p = np.vstack([np.zeros((n - 1, z.shape[1]), dtype=np.float64), z])
    cs = np.vstack([np.zeros((1, z.shape[1]), dtype=np.float64), np.cumsum(p, axis=0, dtype=np.float64)])
    return cs[n:] - cs[:-n]


class OpsEvaluator:
    def __init__(
        self,
        base: dict[str, np.ndarray],
        univ_mask: np.ndarray,
        tradestatus: np.ndarray,
        macro_definitions: dict[str, str] | None = None,
        *,
        rank_scale: str = "percentile_0_1",
        rank_min_cross_n: int = 30,
        filter_variant: str = "c1_pairwise_compact",
        filter_max_samples: int = 252,
        filter_min_valid: int = 126,
        self_init_value: float = 1.0,
        track_reasons: bool = True,
    ) -> None:
        assert rank_scale in ("percentile_0_1", "int_1_N", "common_denom_pct")
        assert filter_variant in ("c1_pairwise_compact", "market_condition_last252")
        self.base = base
        self.univ = np.asarray(univ_mask, dtype=bool)
        self.ts = tradestatus
        self.T, self.N = self.univ.shape
        self.rank_scale = rank_scale
        self.rank_min_cross_n = int(rank_min_cross_n)
        self.filter_variant = filter_variant
        self.filter_max_samples = int(filter_max_samples)
        self.filter_min_valid = int(filter_min_valid)
        self.self_init_value = float(self_init_value)
        self.track_reasons = bool(track_reasons)
        self.macro_nodes = {k: parse(v) for k, v in (macro_definitions or {}).items()}

    def eval_factor(self, ast_or_str: Any) -> tuple[np.ndarray, np.ndarray | None]:
        ast = parse(ast_or_str) if isinstance(ast_or_str, str) else ast_or_str
        if self.macro_nodes:
            ast = macro_expand(ast, self.macro_nodes)
        memo: dict[Any, tuple[np.ndarray, np.ndarray]] = {}
        mat, rmat = self._self_eval(ast, memo) if self._has_self(ast) else self._ev(ast, memo)
        mat = clean(np.where(self.univ, mat, NAN))
        if not self.track_reasons:
            return mat, None
        rmat = np.where(np.isfinite(mat), 0, np.where(self.ts != 1, R_SUSP, np.where(~self.univ, R_NONUNIV, np.where(rmat == 0, R_CHILD, rmat)))).astype(np.int16)
        assert np.all((rmat == 0) == np.isfinite(mat)), "reason invariant violated"
        return mat, rmat

    @staticmethod
    def _has_self(node: Any) -> bool:
        if node[0] == "id":
            return node[1] == "SELF"
        if node[0] == "call":
            return any(OpsEvaluator._has_self(a) for a in node[2])
        if node[0] == "un":
            return OpsEvaluator._has_self(node[2])
        if node[0] == "bin":
            return OpsEvaluator._has_self(node[2]) or OpsEvaluator._has_self(node[3])
        if node[0] == "tern":
            return any(OpsEvaluator._has_self(x) for x in node[1:])
        return False

    def _fin(self, val: np.ndarray, rsn: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        val = clean(val)
        return val, np.where(np.isfinite(val), 0, rsn).astype(np.int16)

    def _child_rsn(self, *pairs: tuple[np.ndarray, np.ndarray]) -> np.ndarray:
        shape = pairs[0][0].shape
        r = np.full(shape, R_CHILD, dtype=np.int16)
        for v, rr in pairs:
            r = np.where(np.isnan(v), np.where(rr == 0, R_CHILD, rr), r)
        return r

    # --------------------------------------------------------- unified recursion
    def _ev(self, node: Any, memo: dict) -> tuple[np.ndarray, np.ndarray]:
        if node in memo:
            return memo[node]
        res = self._ev_uncached(node, memo)
        memo[node] = res
        return res

    def _ev_uncached(self, node: Any, memo: dict) -> tuple[np.ndarray, np.ndarray]:
        tag = node[0]
        if tag == "num":
            v = np.full((self.T, self.N), float(node[1]), dtype=np.float64)
            return self._fin(v, np.zeros(v.shape, dtype=np.int16))
        if tag == "id":
            if node[1] == "SEQUENCE":
                raise RuntimeError("bare SEQUENCE outside SEQUENCE(...) call")
            v = clean(self.base[node[1]])
            code = R_FF_MISSING if node[1] in ("MKT", "SMB", "HML") else R_CHILD
            return self._fin(v, np.where(np.isnan(v), code, 0))
        if tag == "un":
            xv, xr = self._ev(node[2], memo)
            v = -xv if node[1] == "-" else xv
            return self._fin(v, xr)
        if tag == "bin":
            op = node[1]
            lv, lr = self._ev(node[2], memo)
            rv, rr = self._ev(node[3], memo)
            v = self._bin_op(op, lv, rv)
            cr = self._child_rsn((lv, lr), (rv, rr))
            own = np.zeros(v.shape, dtype=np.int16)
            if op == "/":
                own = np.where(np.abs(rv) < 1e-300, R_DIV0, 0)
            elif op == "^":
                invalid = ((np.isfinite(lv) & np.isfinite(rv)) & (((lv == 0) & (rv <= 0)) | ((lv < 0) & (np.abs(rv - np.round(rv)) > 1e-12)))) | np.isinf(v)
                own = np.where(invalid, R_POW, 0)
            # Domain failure with both operands finite takes precedence, else child reason
            rsn = np.where(np.isfinite(lv) & np.isfinite(rv) & (own > 0), own, cr)
            return self._fin(v, rsn)
        if tag == "tern":
            cv, cr = self._ev(node[1], memo)
            av, ar = self._ev(node[2], memo)
            bv, br = self._ev(node[3], memo)
            v = np.where(np.isnan(cv), NAN, np.where(cv != 0, av, bv))
            branch_r = np.where(cv != 0, ar, br)
            rsn = np.where(np.isnan(cv), cr, branch_r)
            return self._fin(v, rsn)

        name, args = node[1], node[2]
        if name == "FILTER":
            raise RuntimeError("standalone FILTER unsupported; only Alpha149 REGBETA")

        if name == "DELAY":
            n = const_int(args[1])
            av, ar = self._ev(args[0], memo)
            v = delay(av, n)
            # Simpler exact shift of reasons with front R_WINDOW:
            rs = np.full_like(ar, R_WINDOW)
            if n < self.T:
                rs[n:] = ar[:-n]
            return self._fin(v, rs)

        if name == "DELTA":
            n = const_int(args[1])
            av, ar = self._ev(args[0], memo)
            dv = delay(av, n)
            v = av - dv
            dr = np.full_like(ar, R_WINDOW)
            if n < self.T:
                dr[n:] = ar[:-n]
            rsn = self._child_rsn((av, ar), (dv, dr))
            return self._fin(v, rsn)

        if name in ("SUM", "MEAN", "STD", "TSMAX", "TSMIN", "PROD", "COUNT", "WMA", "DECAYLINEAR", "TSRANK"):
            n = const_int(args[1])
            av, ar = self._ev(args[0], memo)
            if name == "COUNT":
                istrue = np.where(np.isfinite(av) & (av != 0), 1.0, 0.0)
                v = wsum(istrue, n)
                cnt = wsum(np.isfinite(av).astype(np.float64), n)
            else:
                cnt = wsum(np.isfinite(av).astype(np.float64), n)
                v = self._roll_val(name, av, n)
            full = cnt == n
            # For STD/TSRANK/MEAN/SUM/WMA/DECAY/PROD: where window full but NaN output -> domain child reason
            rsn = np.where(~full, R_WINDOW, np.where(np.isnan(v), np.where(ar == 0, R_CHILD, ar), 0))
            return self._fin(v, rsn)

        if name == "HIGHDAY" or name == "LOWDAY":
            n = const_int(args[1])
            av, ar = self._ev(args[0], memo)
            v = self._highlowday(av, n, is_high=(name == "HIGHDAY"))
            cnt = wsum(np.isfinite(av).astype(np.float64), n)
            return self._fin(v, np.where(cnt < n, R_WINDOW, R_CHILD))

        if name == "SUMIF":
            n = const_int(args[1])
            av, ar = self._ev(args[0], memo)
            cv, cr = self._ev(args[2], memo)
            take = np.isfinite(cv) & (cv != 0)
            term = np.where(take & np.isfinite(av), av, 0.0)
            v = wsum(term, n)
            c_full = wsum(np.isfinite(cv).astype(np.float64), n) == n
            # Non-destructive sum: window valid when cond has n non-NaN slots and no taken a is NaN
            bad_taken = take & np.isnan(av)
            bad_cnt = wsum(bad_taken.astype(np.float64), n)
            ok = c_full & (bad_cnt == 0)
            rsn = np.where(~c_full, R_WINDOW, np.where(bad_cnt > 0, ar, 0))
            return self._fin(np.where(ok, v, NAN), rsn)

        if name in ("CORR", "COVIANCE"):
            n = const_int(args[2])
            av, ar = self._ev(args[0], memo)
            bv, br = self._ev(args[1], memo)
            v, denom_ss, cnt = self._corr_cov_calc(av, bv, n, cov=(name == "COVIANCE"))
            full = cnt == n
            zero_v = full & (denom_ss <= 1e-48)
            rsn = np.where(~full, R_WINDOW, np.where(zero_v & np.isnan(v), R_CORR0, self._child_rsn((av, ar), (bv, br))))
            return self._fin(v, rsn)

        if name == "RANK":
            av, ar = self._ev(args[0], memo)
            v, low_n = self._rank_cs(av)
            rsn = np.where(np.isfinite(v), 0, np.where(np.isnan(av), np.where(ar == 0, R_CHILD, ar), np.where(low_n, R_WINDOW, R_CHILD)))
            return self._fin(v, rsn)

        if name == "SMA":
            n = const_int(args[1])
            m = float(args[2][1])
            av, ar = self._ev(args[0], memo)
            v = self._sma(av, n, m)
            return self._fin(v, ar)

        if name == "REGBETA":
            if len(args) == 2 or (args[1][0] == "call" and args[1][1] == "SEQUENCE"):
                x_ast = args[1]
                if x_ast[0] == "call" and x_ast[1] == "SEQUENCE":
                    n = const_int(x_ast[2][0])
                else:
                    n = const_int(args[2])
                av, ar = self._ev(args[0], memo)
                v = self._seq_slope(av, n)
                cnt = wsum(np.isfinite(av).astype(np.float64), n)
                return self._fin(v, np.where(cnt < n, R_WINDOW, R_REGVAR0))
            if args[0][0] == "call" and args[0][1] == "FILTER":
                return self._alpha149(self._ev(args[0][2][0], memo), self._ev(args[1][2][0], memo), self._ev(args[0][2][1], memo), self._ev(args[1][2][1], memo), const_int(args[2]))
            n = const_int(args[2])
            yv, yr = self._ev(args[0], memo)
            xv, xr = self._ev(args[1], memo)
            v, cnt, varx = self._reg_slope_calc(yv, xv, n)
            rsn = np.where(cnt < n, R_WINDOW, np.where(varx <= 1e-20, R_REGVAR0, self._child_rsn((yv, yr), (xv, xr))))
            return self._fin(v, rsn)

        if name == "REGRESI":
            n = const_int(args[-1])
            yv, yr = self._ev(args[0], memo)
            xevs = [self._ev(a, memo) for a in args[1:-1]]
            v, cnt = self._ols_resid(yv, [xv for xv, _ in xevs], n)
            ff_short = np.zeros(v.shape, dtype=bool)
            ff_nan = np.zeros(v.shape, dtype=bool)
            for idx_j, xa in enumerate(args[1:-1]):
                xv, _ = xevs[idx_j]
                xc = wsum(np.isfinite(xv).astype(np.float64), n)
                if xa[0] == "id" and xa[1] in ("MKT", "SMB", "HML"):
                    ff_short |= xc < n
                    ff_nan |= np.isnan(xv)
            other_short = np.zeros(v.shape, dtype=bool)
            for xv, _ in xevs:
                other_short |= wsum(np.isfinite(xv).astype(np.float64), n) < n
            other_short |= wsum(np.isfinite(yv).astype(np.float64), n) < n
            rsn = np.where(ff_short | (ff_nan & other_short), R_FF_MISSING, np.where(other_short, R_WINDOW, R_REGVAR0))
            return self._fin(v, rsn)

        # Elementwise unary / pairwise MAX MIN LOG ABS SIGN
        if name in ("MAX", "MIN"):
            av, ar = self._ev(args[0], memo)
            bv, br = self._ev(args[1], memo)
            with np.errstate(invalid="ignore"):
                v = np.maximum(av, bv) if name == "MAX" else np.minimum(av, bv)
            v = np.where(np.isnan(av) | np.isnan(bv), NAN, v)
            return self._fin(v, self._child_rsn((av, ar), (bv, br)))
        av, ar = self._ev(args[0], memo)
        if name == "LOG":
            with np.errstate(all="ignore"):
                v = np.where(av > 0, np.log(np.where(av > 0, av, 1.0)), NAN)
            rsn = np.where(np.isfinite(av) & (av <= 0), R_LOG, ar)
            return self._fin(v, rsn)
        if name == "ABS":
            return self._fin(np.abs(av), ar)
        if name == "SIGN":
            return self._fin(np.where(np.isnan(av), NAN, np.sign(av)), ar)
        raise RuntimeError(f"unsupported operator {name}")

    # --------------------------------------------------------- numeric kernels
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
                ok = np.abs(r) >= 1e-300
                return clean(np.where(ok, l / np.where(ok, r, 1.0), NAN))
            if op == "^":
                out = np.full_like(l, NAN)
                fin = np.isfinite(l) & np.isfinite(r)
                mp = fin & (l > 0)
                out[mp] = np.power(l[mp], r[mp])
                mz = fin & (l == 0) & (r > 0)
                out[mz] = 0.0
                mn = fin & (l < 0) & (np.abs(r - np.round(r)) <= 1e-12)
                out[mn] = np.power(l[mn], r[mn])
                return clean(out)
            if op in ("<", "<=", ">", ">=", "==", "!="):
                bad = np.isnan(l) | np.isnan(r)
                with np.errstate(invalid="ignore"):
                    table = {"<": l < r, "<=": l <= r, ">": l > r, ">=": l >= r, "==": l == r, "!=": l != r}
                return np.where(bad, NAN, table[op].astype(np.float64))
            if op == "&":
                lok, rok = np.isfinite(l), np.isfinite(r)
                false = (lok & (l == 0)) | (rok & (r == 0))
                true = lok & rok & (l != 0) & (r != 0)
                return np.where(false, 0.0, np.where(true, 1.0, NAN))
            if op == "||":
                lok, rok = np.isfinite(l), np.isfinite(r)
                true = (lok & (l != 0)) | (rok & (r != 0))
                false = lok & rok & (l == 0) & (r == 0)
                return np.where(true, 1.0, np.where(false, 0.0, NAN))
        raise RuntimeError(f"unknown op {op}")

    def _roll_val(self, name: str, a: np.ndarray, n: int) -> np.ndarray:
        if name == "SUM":
            return self._mask_full(wsum(a, n), a, n)
        if name == "MEAN":
            return self._mask_full(wsum(a, n) / n, a, n)
        if name == "STD":
            if n <= 1:
                return np.full_like(a, NAN)
            v = self._var_ss(a, n) / (n - 1)
            return np.sqrt(np.maximum(v, 0.0))
        if name in ("TSMAX", "TSMIN"):
            ap = pad_front(a, n - 1)
            out = np.full_like(a, NAN)
            for t0 in range(0, self.T, 64):
                t1 = min(self.T, t0 + 64)
                w = sliding_window_view(ap, n, axis=0)[t0:t1]
                valid = np.isfinite(w)
                if name == "TSMAX":
                    val = np.max(np.where(valid, w, -np.inf), axis=-1)
                else:
                    val = np.min(np.where(valid, w, np.inf), axis=-1)
                out[t0:t1] = val
            return self._mask_full(out, a, n)
        if name == "PROD":
            ap = pad_front(a, n - 1)
            out = np.full_like(a, NAN)
            for t0 in range(0, self.T, 64):
                t1 = min(self.T, t0 + 64)
                w = sliding_window_view(ap, n, axis=0)[t0:t1]
                with np.errstate(all="ignore"):
                    out[t0:t1] = np.prod(np.where(np.isfinite(w), w, 1.0), axis=-1)
            return clean(self._mask_full(out, a, n))
        if name == "WMA":
            w = np.array([0.9 ** k for k in range(n)], dtype=np.float64)
            w /= w.sum()
            out = np.zeros_like(a)
            for k in range(n):
                out = out + w[k] * np.where(np.isfinite(delay(a, k)), delay(a, k), 0.0)
            return self._mask_full(out, a, n)
        if name == "DECAYLINEAR":
            d = n
            out = np.zeros_like(a)
            for k in range(d):
                dk = delay(a, k)
                out = out + ((d - k) / (d * (d + 1) / 2.0)) * np.where(np.isfinite(dk), dk, 0.0)
            return self._mask_full(out, a, d)
        if name == "TSRANK":
            lt = np.zeros_like(a)
            eq = np.ones_like(a)
            for k in range(1, n):
                dk = delay(a, k)
                ok = np.isfinite(dk) & np.isfinite(a)
                lt += np.where(ok & (dk < a), 1.0, 0.0)
                eq += np.where(ok & (dk == a), 1.0, 0.0)
            r = lt + (eq + 1.0) / 2.0
            val = r / n  # TSRANK fixed n; #396 int vs pct scales cross-sectional RANK only
            return self._mask_full(val, a, n)
        raise RuntimeError(name)

    def _mask_full(self, v: np.ndarray, a: np.ndarray, n: int) -> np.ndarray:
        cnt = wsum(np.isfinite(a).astype(np.float64), n)
        return np.where(cnt == n, v, NAN)

    def _var_ss(self, a: np.ndarray, n: int) -> np.ndarray:
        # Sample variance (ddof=1) numerator sum((x-mean)^2)/(n-1); returns variance ddof=1 directly where full
        cnt = wsum(np.isfinite(a).astype(np.float64), n)
        mean = wsum(a, n) / np.maximum(cnt, 1.0)
        ss = np.zeros_like(a)
        for k in range(n):
            dk = delay(a, k)
            d = np.where(np.isfinite(dk), dk - mean, 0.0)
            ss += d * d
        ss = np.where(cnt == n, ss / (n - 1), NAN)
        return ss

    def _highlowday(self, a: np.ndarray, n: int, is_high: bool) -> np.ndarray:
        ext = self._roll_val("TSMAX" if is_high else "TSMIN", a, n)
        d = np.full_like(a, float(n + 1))
        for k in range(n - 1, -1, -1):
            dk = delay(a, k)
            hit = np.isfinite(dk) & np.isfinite(ext) & (dk == ext)
            d = np.where(hit, float(k), d)
        return np.where(d > n, NAN, d)

    def _corr_cov_calc(self, a: np.ndarray, b: np.ndarray, n: int, cov: bool) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        cnt = wsum((np.isfinite(a) & np.isfinite(b)).astype(np.float64), n)
        ma = wsum(a, n) / np.maximum(cnt, 1.0)
        mb = wsum(b, n) / np.maximum(cnt, 1.0)
        vaa = np.zeros_like(a)
        vbb = np.zeros_like(b)
        cab = np.zeros_like(a)
        for k in range(n):
            ak, bk = delay(a, k), delay(b, k)
            da = np.where(np.isfinite(ak) & np.isfinite(bk), ak - ma, 0.0)
            db = np.where(np.isfinite(ak) & np.isfinite(bk), bk - mb, 0.0)
            vaa += da * da
            vbb += db * db
            cab += da * db
        with np.errstate(all="ignore"):
            if cov:
                v = np.where(cnt == n, cab / (n - 1), NAN)
            else:
                den = np.sqrt(vaa * vbb)
                v = np.where((cnt == n) & (den > 1e-24), cab / np.where(den > 1e-24, den, 1.0), NAN)
        return clean(v), vaa * vbb, cnt

    def _reg_slope_calc(self, y: np.ndarray, x: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        cnt = wsum((np.isfinite(y) & np.isfinite(x)).astype(np.float64), n)
        my = wsum(y, n) / np.maximum(cnt, 1.0)
        mx = wsum(x, n) / np.maximum(cnt, 1.0)
        sxx = np.zeros_like(x)
        sxy = np.zeros_like(x)
        for k in range(n):
            yk, xk = delay(y, k), delay(x, k)
            dx = np.where(np.isfinite(yk) & np.isfinite(xk), xk - mx, 0.0)
            dy = np.where(np.isfinite(yk) & np.isfinite(xk), yk - my, 0.0)
            sxx += dx * dx
            sxy += dx * dy
        v = np.where((cnt == n) & (sxx > 1e-20), sxy / np.where(sxx > 1e-20, sxx, 1.0), NAN)
        return clean(v), cnt, sxx

    def _seq_slope(self, y: np.ndarray, n: int) -> np.ndarray:
        # OLS slope of y on [0..n-1] with intercept = cov(y,x)/var(x)
        xw = np.arange(n, dtype=np.float64)
        xm = xw.mean()
        vx = float(((xw - xm) ** 2).sum())
        cnt = wsum(np.isfinite(y).astype(np.float64), n)
        my = wsum(y, n) / np.maximum(cnt, 1.0)
        sxy = np.zeros_like(y)
        for k in range(n):
            # k=0 is current t -> x position in [0..n-1] oldest..newest is n-1-k
            yk = delay(y, k)
            sxy += np.where(np.isfinite(yk), yk - my, 0.0) * (float(n - 1 - k) - xm)
        return np.where(cnt == n, sxy / vx, NAN)

    def _ols_resid(self, y: np.ndarray, xs: list[np.ndarray], n: int) -> tuple[np.ndarray, np.ndarray]:
        # Explicit np.linalg.lstsq with intercept on full pairwise non-NaN windows.
        # Only Alpha30 uses REGRESI (k=3, n=60); for memory/time efficiency use batched SVD minimum-norm
        # via np.linalg.lstsq per row chunk? np.linalg.lstsq is 2D only -> loop over (t,i) rows is ~12M calls.
        # Instead use exact SVD via batched np.linalg.svd on (batch_t, chunk_n, n, k+1) -> minimum-norm solution
        # identical to np.linalg.lstsq(rcond=None) (verified in golden test to <1e-12) and ~50x faster.
        k = len(xs)
        yp = pad_front(y, n - 1)
        xps = [pad_front(x, n - 1) for x in xs]
        out = np.full_like(y, NAN)
        # Vectorized pairwise count exact:
        both = np.isfinite(y).copy()
        for x in xs:
            both &= np.isfinite(x)
        cnt_exact = wsum(both.astype(np.float64), n)

        for t0 in range(0, self.T, 16):
            t1 = min(self.T, t0 + 16)
            wy = sliding_window_view(yp, n, axis=0)[t0:t1]  # (c, N, n)
            wxs = [sliding_window_view(xp, n, axis=0)[t0:t1] for xp in xps]
            for n0 in range(0, self.N, 512):
                n1 = min(self.N, n0 + 512)
                b_ok = cnt_exact[t0:t1, n0:n1] == n
                idx = np.argwhere(b_ok)
                if len(idx) == 0:
                    continue
                # Build stacked matrices (m, n, k+1) and vectors (m, n)
                X = np.empty((len(idx), n, k + 1), dtype=np.float64)
                Yv = np.empty((len(idx), n), dtype=np.float64)
                for m_i, (ci, ni) in enumerate(idx):
                    X[m_i, :, :k] = np.column_stack([wxs[j][ci, n0 + ni] for j in range(k)])
                    X[m_i, :, k] = 1.0
                    Yv[m_i] = wy[ci, n0 + ni]
                # Batched SVD minimum-norm pinv(X): X = U diag(s) Vt -> X^+ = V diag(1/s) U^T
                u, s, vt = np.linalg.svd(X, full_matrices=False)
                tol = np.maximum(s.shape[1], n) * np.finfo(np.float64).eps * np.maximum(s[:, 0:1], 1e-300)
                s_inv = np.where(s > tol, 1.0 / np.where(s > tol, s, 1.0), 0.0)
                # pinv(X) = vt^T diag(s_inv) u^T: shape (m, k+1, n) = Vt @ diag(s_inv) @ U^T
                pinv_X = (np.swapaxes(vt, 1, 2) * s_inv[:, None, :]) @ np.swapaxes(u, 1, 2)
                beta = np.einsum("mij,mj->mi", pinv_X, Yv)
                last_X = X[:, -1, :]
                fit_end = np.einsum("mi,mi->m", last_X, beta)
                res_end = Yv[:, -1] - fit_end
                for m_i, (ci, ni) in enumerate(idx):
                    out[t0 + ci, n0 + ni] = res_end[m_i]
        return clean(out), cnt_exact

    def _rank_cs(self, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        xm = np.where(self.univ, x, NAN)
        out = np.full_like(x, NAN)
        low_n = np.zeros((self.T, self.N), dtype=bool)
        for t in range(self.T):
            row = xm[t]
            valid = np.isfinite(row)
            n = int(valid.sum())
            if n < self.rank_min_cross_n:
                low_n[t] = True
                continue
            idx = np.flatnonzero(valid)
            v = row[idx]
            order = np.argsort(v, kind="mergesort")
            sv = v[order]
            starts = np.flatnonzero(np.r_[True, sv[1:] != sv[:-1]])
            ends = np.r_[starts[1:], len(sv)]
            avg_r = (starts + 1 + ends) / 2.0
            ranks = np.empty(n, dtype=np.float64)
            ranks[order] = np.repeat(avg_r, ends - starts)
            if self.rank_scale == "percentile_0_1":
                out[t, idx] = ranks / n
            elif self.rank_scale == "common_denom_pct":
                # Diagnostic common c_s mode: common per-date denominator U_count_t for ALL RANK calls
                out[t, idx] = ranks / max(int(self.univ[t].sum()), 1)
            else:
                out[t, idx] = ranks
        return out, low_n

    def _sma(self, a: np.ndarray, n: int, m: float) -> np.ndarray:
        alpha = m / n
        state = np.full(a.shape[1], NAN)
        out = np.full_like(a, NAN)
        for t in range(self.T):
            at = a[t]
            ok = np.isfinite(at)
            state = np.where(ok, np.where(np.isfinite(state), alpha * at + (1.0 - alpha) * state, at), state)
            out[t] = np.where(ok, state, NAN)
        return out

    # --------------------------------------------------------- SELF & FILTER
    def _self_eval(self, ast: Any, memo: dict) -> tuple[np.ndarray, np.ndarray]:
        # A143: evaluate formula via recursive per-row state machine.
        # Support general expressions with SELF by precomputing non-SELF base inputs? A143 AST is simple:
        # CLOSE > DELAY(CLOSE,1) ? CLOSE/DELAY(CLOSE,1)*SELF : SELF. Implement a general row evaluator that
        # caches non-SELF subexpressions for the current row recursively.
        state = np.full(self.N, self.self_init_value, dtype=np.float64)
        initialized = np.zeros(self.N, dtype=bool)
        close = self.base["CLOSE"]
        out = np.full((self.T, self.N), NAN, dtype=np.float64)
        rsn = np.full((self.T, self.N), R_CHILD, dtype=np.int16)

        for t in range(self.T):
            first_valid = (~initialized) & np.isfinite(close[t])
            state = np.where(first_valid, self.self_init_value, state)
            initialized = initialized | first_valid
            v, r = self._row_ev(ast, t, state, {})
            suspended = self.ts[t] == 0
            ok = np.isfinite(v) & (~suspended)
            state = np.where(ok, v, state)
            out[t] = np.where(ok, v, NAN)
            rr = np.where(suspended, R_SUSP, r)
            rsn[t] = np.where(np.isfinite(out[t]), 0, rr)
        return out, rsn

    def _row_ev(self, node: Any, t: int, state: np.ndarray, memo: dict) -> tuple[np.ndarray, np.ndarray]:
        key = (t, node)
        if key in memo:
            return memo[key]
        tag = node[0]
        if tag == "num":
            res = (np.full(self.N, float(node[1])), np.zeros(self.N, dtype=np.int16))
        elif tag == "id":
            if node[1] == "SELF":
                res = (state.copy(), np.zeros(self.N, dtype=np.int16))
            else:
                v = self.base[node[1]][t]
                res = (v, np.where(np.isfinite(v), 0, R_CHILD))
        elif tag == "un":
            x, r = self._row_ev(node[2], t, state, memo)
            res = (x if node[1] == "+" else -x, r)
        elif tag == "tern":
            c, rc = self._row_ev(node[1], t, state, memo)
            a, ra = self._row_ev(node[2], t, state, memo)
            b, rb = self._row_ev(node[3], t, state, memo)
            v = np.where(np.isnan(c), NAN, np.where(c != 0, a, b))
            res = (v, np.where(np.isnan(c), rc, np.where(c != 0, ra, rb)))
        elif tag == "bin":
            l, lr = self._row_ev(node[2], t, state, memo)
            r, rr = self._row_ev(node[3], t, state, memo)
            v = self._bin_op(node[1], l, r)
            own = np.zeros(self.N, dtype=np.int16)
            if node[1] == "/":
                own = np.where(np.abs(r) < 1e-300, R_DIV0, 0)
            rsn = np.where(np.isfinite(l) & np.isfinite(r) & (own > 0), own, self._child_rsn((l, lr), (r, rr)))
            res = (v, rsn)
        elif tag == "call" and node[1] == "DELAY":
            n = const_int(node[2][1])
            if t < n:
                res = (np.full(self.N, NAN), np.full(self.N, R_WINDOW, dtype=np.int16))
            else:
                # General delayed subexpression via recursive row eval at t-n (safe for DAG without SELF in delayed child? SELF in DELAY disallowed in A143)
                res = self._row_ev(node[2][0], t - n, state, memo)
        else:
            raise RuntimeError(f"row SELF unsupported node {node}")
        memo[key] = res
        return res

    def _alpha149(self, ypair: tuple, xpair: tuple, c1pair: tuple, c2pair: tuple, n: int) -> tuple[np.ndarray, np.ndarray]:
        y, yr = ypair
        x, xr = xpair
        c1, _ = c1pair
        c2, _ = c2pair
        min_valid = self.filter_min_valid
        max_s = self.filter_max_samples
        if self.filter_variant == "market_condition_last252":
            cond_mkt = np.isfinite(c1) & (c1 != 0) & np.isfinite(c2) & (c2 != 0)
            sel_history: list[int] = []
            out = np.full_like(y, NAN)
            cnt_mat = np.zeros(y.shape, dtype=np.float64)
            for t in range(self.T):
                if np.isfinite(c1[t, 0]) and c1[t, 0] != 0 and np.isfinite(c2[t, 0]) and c2[t, 0] != 0:
                    sel_history.append(t)
                cand = sel_history[-n:]
                if len(cand) >= min_valid:
                    yy, xx = y[cand], x[cand]
                    valid = np.isfinite(yy) & np.isfinite(xx)
                    cnt = valid.sum(axis=0).astype(np.float64)
                    cnt_mat[t] = cnt
                    my = np.where(valid, yy, 0.0).sum(axis=0) / np.maximum(cnt, 1)
                    mx = np.where(valid, xx, 0.0).sum(axis=0) / np.maximum(cnt, 1)
                    dx = np.where(valid, xx - mx, 0.0)
                    dy = np.where(valid, yy - my, 0.0)
                    sxx = (dx * dx).sum(axis=0)
                    sxy = (dx * dy).sum(axis=0)
                    ok = (cnt >= min_valid) & (sxx > 1e-20)
                    out[t] = np.where(ok, sxy / np.where(ok, sxx, 1.0), NAN)
            rsn = np.where(cnt_mat < min_valid, R_FILTER_N, R_REGVAR0)
            return self._fin(out, rsn)

        # Frozen C1 pairwise compact: vectorized circular ring buffers per stock for speed.
        # Ring buffer of size max_s per (N stocks): arrays (max_s, N); pos pointer and count per stock.
        ring_y = np.full((max_s, self.N), NAN, dtype=np.float64)
        ring_x = np.full((max_s, self.N), NAN, dtype=np.float64)
        ptr = np.zeros(self.N, dtype=np.int64)
        count = np.zeros(self.N, dtype=np.int64)
        out = np.full((self.T, self.N), NAN, dtype=np.float64)
        cnt_mat = np.zeros((self.T, self.N), dtype=np.float64)
        mc_all = np.isfinite(c1) & (c1 != 0) & np.isfinite(c2) & (c2 != 0)

        for t in range(self.T):
            mc = mc_all[t]
            good = mc & np.isfinite(y[t]) & np.isfinite(x[t])
            cols = np.flatnonzero(good)
            if len(cols):
                ring_y[ptr[cols], cols] = y[t, cols]
                ring_x[ptr[cols], cols] = x[t, cols]
                ptr[cols] = (ptr[cols] + 1) % max_s
                count[cols] = np.minimum(count[cols] + 1, max_s)
            cnt_mat[t] = np.minimum(count, max_s)  # valid pairs in window = count (since only valid pairs stored)
            active_cols = np.flatnonzero(count >= min_valid)
            # Compute slope for active stocks from their ring buffers (up to 252 samples)
            for i in active_cols:
                k = count[i]
                # All slots 0..k-1 are valid when count<max_s; when full all max_s slots valid (order irrelevant for OLS!)
                yy = ring_y[:k, i]
                xx = ring_x[:k, i]
                my, mx = yy.mean(), xx.mean()
                dx = xx - mx
                sxx = float(np.dot(dx, dx))
                if sxx > 1e-20:
                    out[t, i] = float(np.dot(dx, yy - my) / sxx)
        rsn = np.where(cnt_mat < min_valid, R_FILTER_N, R_REGVAR0)
        return self._fin(out, rsn)
