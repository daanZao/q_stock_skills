"""因子求值引擎、`SELF` 递推检查点与纯函数 `compute_factors`（Spec #459 §3.2–3.5）。

纯离线 numpy：零 Parquet/文件写入（IO 归 T3）、零 PG、零网络、不读墙钟、无 `eval`/`exec`。
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .. import constants, resources
from . import ops, price_scale
from . import universe as universe_mod
from .ast_parser import (
    AstNode,
    contains_function_call,
    expand_macros,
    has_identifier,
    parse_formula,
)
from .formula_registry import (
    FormulaDefinition,
    FormulaRegistry,
    default_formula_registry,
)

NAN = np.nan
_OPTIONAL_MISSING_IDS = frozenset({"BENCH_CLOSE", "BENCH_OPEN", "MKT", "SMB", "HML", "RET"})


class CheckpointIntegrityError(ValueError):
    """SELF 检查点哈希、锚绑定或前缀行情摘要校验失败，拒绝恢复。"""


def _clean(arr: np.ndarray) -> np.ndarray:
    a = np.asarray(arr, dtype=np.float64)
    if np.isinf(a).any():
        return np.where(np.isinf(a), NAN, a)
    return a


def _int_literal(node: AstNode) -> int:
    if node[0] != "num":
        raise ValueError(f"窗口参数必须为整数字面量: {node!r}")
    return int(float(node[1]))


def _float_literal(node: AstNode) -> float:
    if node[0] != "num":
        raise ValueError(f"数值参数必须为数字字面量: {node!r}")
    return float(node[1])


def _broadcast_to_panel(value: np.ndarray, T: int, N: int) -> np.ndarray:
    arr = np.asarray(value, dtype=np.float64)
    if arr.ndim == 0:
        arr = np.full((T, N), float(arr), dtype=np.float64)
    elif arr.ndim == 1:
        if arr.shape[0] != T:
            raise ValueError(f"一维序列长度 {arr.shape[0]} 与交易日数 T={T} 不一致")
        arr = np.broadcast_to(arr[:, None], (T, N)).copy()
    elif arr.ndim == 2:
        if arr.shape != (T, N):
            raise ValueError(f"二维序列形状 {arr.shape} 与面板 {(T, N)} 不一致")
        arr = arr.copy()
    else:
        raise ValueError(f"面板序列维度须为 0/1/2，实得 {arr.ndim}")
    return _clean(arr)


def _state_hex(state: np.ndarray) -> str:
    return np.ascontiguousarray(state, dtype="<f8").tobytes().hex()


def _prefix_sha256(close_prefix: np.ndarray) -> str:
    a = np.ascontiguousarray(close_prefix, dtype="<f8")
    payload = f"{a.shape[0]},{a.shape[1]}:".encode("ascii") + a.tobytes()
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _checkpoint_digest(fields: Mapping[str, Any], state: np.ndarray) -> str:
    payload = dict(fields)
    payload["state_le_hex"] = _state_hex(state)
    return constants.canonical_sha256(payload)


@dataclass
class RecursionCheckpoint:
    """可跨进程序列化的 `SELF` 状态检查点（含锚绑定、前缀摘要与自校验哈希）。"""

    factor_id: str
    formula_set_hash: str
    anchor_date: str
    next_index: int
    last_trade_date: str | None
    state: np.ndarray
    anchor_prefix_sha256: str
    checkpoint_sha256: str

    def _core_fields(self) -> dict[str, Any]:
        return {
            "factor_id": self.factor_id,
            "formula_set_hash": self.formula_set_hash,
            "anchor_date": self.anchor_date,
            "next_index": self.next_index,
            "last_trade_date": self.last_trade_date,
            "anchor_prefix_sha256": self.anchor_prefix_sha256,
        }

    def verify(
        self,
        close_prefix: np.ndarray,
        *,
        expected_factor_id: str,
        expected_formula_set_hash: str,
        expected_anchor_date: str,
    ) -> None:
        if self.factor_id != expected_factor_id or self.formula_set_hash != expected_formula_set_hash:
            raise CheckpointIntegrityError("checkpoint factor_id / formula_set_hash 与当前配方不符")
        if self.anchor_date != expected_anchor_date:
            raise CheckpointIntegrityError(
                f"checkpoint 锚日 {self.anchor_date} != 冻结锚 {expected_anchor_date}"
            )
        digest = _checkpoint_digest(self._core_fields(), self.state)
        if digest != self.checkpoint_sha256:
            raise CheckpointIntegrityError("checkpoint_sha256 自校验失败（状态或字段被篡改）")
        cp = np.asarray(close_prefix, dtype=np.float64)
        if cp.shape[0] != self.next_index or _prefix_sha256(cp) != self.anchor_prefix_sha256:
            raise CheckpointIntegrityError("锚点前缀行情摘要 anchor_prefix_sha256 与输入前缀不符")
        if self.state.shape != cp.shape[1:]:
            raise CheckpointIntegrityError(f"checkpoint state 维度 {self.state.shape} 与股票数不符")


def make_self_checkpoint(
    *,
    factor_id: str,
    formula_set_hash: str,
    anchor_date: str,
    state: np.ndarray,
    next_index: int,
    close_prefix: np.ndarray,
    trade_dates: Sequence[str] | None = None,
) -> RecursionCheckpoint:
    last_date = None
    if trade_dates is not None and next_index > 0:
        last_date = str(trade_dates[next_index - 1])
    ck = RecursionCheckpoint(
        factor_id=factor_id,
        formula_set_hash=formula_set_hash,
        anchor_date=anchor_date,
        next_index=int(next_index),
        last_trade_date=last_date,
        state=np.asarray(state, dtype=np.float64).copy(),
        anchor_prefix_sha256=_prefix_sha256(close_prefix),
        checkpoint_sha256="",
    )
    ck.checkpoint_sha256 = _checkpoint_digest(ck._core_fields(), ck.state)
    return ck


class FactorEngine:
    """在内存 `(T, N)` 基础序列字典上求值 AST 的纯离线引擎。

    - `RANK` 在 `universe_mask` 内计算 `average_rank / N_valid`（分母不含 Universe 外股票）。
    - 返回矩阵统一用 `universe_mask` 掩码（截面外股票为 `NaN`）。
    - 外源槽位缺失或未传入时对应标识符为全 `NaN`，经 G-NAN 传播使依赖因子输出 `NaN`（绝不填 0）。
    """

    def __init__(
        self,
        base_inputs: Mapping[str, np.ndarray],
        *,
        universe_mask: np.ndarray | None = None,
        tradestatus: np.ndarray | None = None,
        external_inputs: Mapping[str, np.ndarray] | None = None,
        macro_definitions: Mapping[str, str] | None = None,
        filter_config: Mapping[str, Any] | None = None,
        recursion_config: Mapping[str, Any] | None = None,
    ) -> None:
        merged: dict[str, Any] = dict(base_inputs)
        if external_inputs:
            merged.update(external_inputs)
        shape_src = next((np.asarray(v) for v in merged.values() if v is not None and np.asarray(v).ndim == 2), None)
        if shape_src is not None:
            T, N = shape_src.shape
        else:
            first_1d = next((np.asarray(v) for v in merged.values() if v is not None), None)
            if first_1d is None:
                raise ValueError("FactorEngine 至少需要一组非空输入序列")
            T = first_1d.shape[0]
            N = np.asarray(universe_mask).shape[1] if universe_mask is not None else 1
        self.T, self.N = int(T), int(N)

        self.base: dict[str, np.ndarray] = {}
        for k, v in merged.items():
            if v is not None and k != "SELF":
                self.base[k] = _broadcast_to_panel(v, self.T, self.N)

        self.u = np.ones((self.T, self.N), dtype=bool) if universe_mask is None else np.asarray(universe_mask, dtype=bool).copy()
        if self.u.shape != (self.T, self.N):
            raise ValueError(f"universe_mask 形状 {self.u.shape} 与 {(self.T, self.N)} 不符")
        self.ts = np.ones((self.T, self.N), dtype=np.float64) if tradestatus is None else np.asarray(tradestatus, dtype=np.float64)
        self.last_self_state: np.ndarray | None = None

        p: dict[str, Any] = (
            resources.load_formula_set_payload()
            if (macro_definitions is None or filter_config is None or recursion_config is None)
            else {}
        )
        self.macro_definitions = dict(macro_definitions) if macro_definitions is not None else dict(p["macro_definitions"])
        self.filter_config = dict(filter_config) if filter_config is not None else dict(p["operator_config"]["FILTER"])
        self.recursion_config = dict(recursion_config) if recursion_config is not None else dict(p["recursion_config"])

    def evaluate_expression(
        self,
        ast_or_expr: str | AstNode,
        *,
        row_end: int | None = None,
        self_checkpoint: RecursionCheckpoint | None = None,
        apply_universe: bool = True,
    ) -> np.ndarray:
        self.last_self_state = None
        end_row = self.T if row_end is None else int(row_end)
        if not (0 <= end_row <= self.T):
            raise ValueError(f"row_end {end_row} 越界（T={self.T}）")
        ast = parse_formula(ast_or_expr) if isinstance(ast_or_expr, str) else ast_or_expr
        expanded = expand_macros(ast, self.macro_definitions)

        b_sub = {k: v[:end_row] for k, v in self.base.items()}
        u_sub = self.u[:end_row]
        ts_sub = self.ts[:end_row]
        ev = _MatrixEvaluator(b_sub, u_sub, ts_sub, self.filter_config)

        if has_identifier(expanded, "SELF"):
            state = np.full(self.N, float(self.recursion_config.get("init_value", 1.0)), dtype=np.float64)
            start_idx = 0
            if self_checkpoint is not None:
                start_idx = self_checkpoint.next_index
                state = np.asarray(self_checkpoint.state, dtype=np.float64).copy()
            mat, final_state = ev.run_self(expanded, state, start_idx)
            self.last_self_state = final_state
        else:
            if self_checkpoint is not None:
                raise ValueError("非 SELF 公式不接受 self_checkpoint")
            mat = ev.run_matrix(expanded)
        if apply_universe:
            mat = np.where(u_sub, mat, NAN)
        return mat


class _MatrixEvaluator:
    def __init__(
        self,
        base: dict[str, np.ndarray],
        u: np.ndarray,
        ts: np.ndarray,
        filter_config: Mapping[str, Any],
    ) -> None:
        self.b = base
        self.u = u
        self.ts = ts
        self.filter_config = dict(filter_config)
        self.T, self.N = u.shape

    def run_matrix(self, ast: AstNode) -> np.ndarray:
        return self._ev(ast, {})

    def _base_series(self, name: str) -> np.ndarray:
        if name in self.b:
            return self.b[name]
        if name in _OPTIONAL_MISSING_IDS:
            return np.full((self.T, self.N), NAN, dtype=np.float64)
        raise ValueError(f"表达式引用的基础序列 {name!r} 未在输入中提供")

    def _ev(self, node: AstNode, memo: dict[AstNode, np.ndarray]) -> np.ndarray:
        if node in memo:
            return memo[node]
        out = self._ev_uncached(node, memo)
        memo[node] = out
        return out

    def _ev_uncached(self, node: AstNode, memo: dict[AstNode, np.ndarray]) -> np.ndarray:
        tag = node[0]
        if tag == "num":
            return np.full((self.T, self.N), float(node[1]), dtype=np.float64)
        if tag == "id":
            if node[1] == "SELF":
                raise ValueError("SELF 只能在顺序递归求值路径中使用")
            return self._base_series(node[1]).copy()
        if tag == "un":
            xv = self._ev(node[2], memo)
            return _clean(xv if node[1] == "+" else -xv)
        if tag == "bin":
            return ops.binary_op(node[1], self._ev(node[2], memo), self._ev(node[3], memo))
        if tag == "tern":
            return ops.ternary(self._ev(node[1], memo), self._ev(node[2], memo), self._ev(node[3], memo))
        if tag != "call":
            raise ValueError(f"非法 AST 节点 {node!r}")

        name, args = node[1], node[2]
        if name == "DELAY":
            return ops.delay(self._ev(args[0], memo), _int_literal(args[1]))
        if name == "DELTA":
            return ops.rolling_delta(self._ev(args[0], memo), _int_literal(args[1]))
        if name == "SUMAC":
            return ops.rolling_sum(self._ev(args[0], memo), _int_literal(args[1]))
        if name == "SUM":
            return ops.rolling_sum(self._ev(args[0], memo), _int_literal(args[1]))
        if name == "MEAN":
            return ops.rolling_mean(self._ev(args[0], memo), _int_literal(args[1]))
        if name == "STD":
            return ops.rolling_std(self._ev(args[0], memo), _int_literal(args[1]))
        if name == "TSMAX":
            return ops.tsmax(self._ev(args[0], memo), _int_literal(args[1]))
        if name == "TSMIN":
            return ops.tsmin(self._ev(args[0], memo), _int_literal(args[1]))
        if name == "PROD":
            return ops.rolling_prod(self._ev(args[0], memo), _int_literal(args[1]))
        if name == "WMA":
            return ops.wma(self._ev(args[0], memo), _int_literal(args[1]))
        if name == "DECAYLINEAR":
            return ops.decay_linear(self._ev(args[0], memo), _int_literal(args[1]))
        if name == "COUNT":
            return ops.count(self._ev(args[0], memo), _int_literal(args[1]))
        if name == "SUMIF":
            n = _int_literal(args[1])
            return ops.sumif(self._ev(args[0], memo), n, self._ev(args[2], memo))
        if name == "CORR":
            return ops.corr(self._ev(args[0], memo), self._ev(args[1], memo), _int_literal(args[2]))
        if name == "COVIANCE":
            return ops.coviance(self._ev(args[0], memo), self._ev(args[1], memo), _int_literal(args[2]))
        if name == "RANK":
            return ops.rank_cs(self._ev(args[0], memo), min_valid=30, universe_mask=self.u)
        if name == "TSRANK":
            return ops.tsrank(self._ev(args[0], memo), _int_literal(args[1]))
        if name == "SMA":
            return ops.sma(self._ev(args[0], memo), _int_literal(args[1]), _float_literal(args[2]))
        if name == "HIGHDAY":
            return ops.highday(self._ev(args[0], memo), _int_literal(args[1]))
        if name == "LOWDAY":
            return ops.lowday(self._ev(args[0], memo), _int_literal(args[1]))
        if name == "MAX":
            return ops.binary_max(self._ev(args[0], memo), self._ev(args[1], memo))
        if name == "MIN":
            return ops.binary_min(self._ev(args[0], memo), self._ev(args[1], memo))
        if name == "ABS":
            return _clean(np.abs(self._ev(args[0], memo)))
        if name == "LOG":
            return ops.log_safe(self._ev(args[0], memo))
        if name == "SIGN":
            return ops.sign(self._ev(args[0], memo))
        if name == "REGBETA":
            if contains_function_call(args[0], "FILTER"):
                return self._regbeta_filter(args)
            n = _int_literal(args[2])
            if args[1][0] == "call" and args[1][1] == "SEQUENCE":
                return ops.regbeta_sequence(self._ev(args[0], memo), n)
            return ops.regbeta(self._ev(args[0], memo), self._ev(args[1], memo), n)
        if name == "REGRESI":
            n = _int_literal(args[-1])
            yv = self._ev(args[0], memo)
            xvs = [self._ev(a, memo) for a in args[1:-1]]
            return ops.regresi(yv, xvs, n)
        if name in ("FILTER", "SEQUENCE"):
            raise ValueError(f"{name} 不能脱离其宿主算子（REGBETA）单独求值")
        raise ValueError(f"未实现的函数算子 {name!r}")

    def _regbeta_filter(self, args: tuple[AstNode, ...]) -> np.ndarray:
        """A149 `REGBETA(FILTER(y, cond_y), FILTER(x, cond_x), n)` compact 样本对回归。

        只把 `cond` 为真且 `y,x` 均非 NaN 的样本对加入环形缓冲（不填 `(0,0)` 伪样本），
        样本计数 `min(count+1, max_samples)` 单调不减，达到 `min_valid=126` 后绝不回落至 NaN。
        """
        yf, xf = args[0], args[1]
        if yf[0] != "call" or yf[1] != "FILTER" or xf[0] != "call" or xf[1] != "FILTER":
            raise ValueError("REGBETA 的 FILTER 形式要求 y 与 x 均为 FILTER 包装")
        yv = self._ev(yf[2][0], {})
        ycond = self._ev(yf[2][1], {})
        xv = self._ev(xf[2][0], {})
        xcond = self._ev(xf[2][1], {})

        max_samples = int(self.filter_config.get("max_samples", 252))
        min_valid = int(self.filter_config.get("min_valid", 126))
        ring_y = np.full((max_samples, self.N), NAN, dtype=np.float64)
        ring_x = np.full((max_samples, self.N), NAN, dtype=np.float64)
        ptr = np.zeros(self.N, dtype=np.int64)
        count = np.zeros(self.N, dtype=np.int64)
        out = np.full((self.T, self.N), NAN, dtype=np.float64)

        for t in range(self.T):
            mc = (
                np.isfinite(ycond[t]) & (ycond[t] != 0.0)
                & np.isfinite(xcond[t]) & (xcond[t] != 0.0)
            )
            good = mc & np.isfinite(yv[t]) & np.isfinite(xv[t])
            cols = np.flatnonzero(good)
            if cols.size:
                ring_y[ptr[cols], cols] = yv[t, cols]
                ring_x[ptr[cols], cols] = xv[t, cols]
                ptr[cols] = (ptr[cols] + 1) % max_samples
                count[cols] = np.minimum(count[cols] + 1, max_samples)

            active = np.flatnonzero(count >= min_valid)
            for i in active:
                k = int(count[i])
                xs = ring_x[:k, i]
                ys = ring_y[:k, i]
                xm = float(np.mean(xs))
                if float(np.sum((xs - xm) ** 2)) <= 1e-20:
                    continue
                X = np.column_stack([xs, np.ones(k, dtype=np.float64)])
                beta = np.linalg.lstsq(X, ys, rcond=None)[0]
                slope = float(beta[0])
                if np.isfinite(slope):
                    out[t, i] = slope
        return out

    # ---------------- SELF 顺序状态机 ----------------
    def run_self(
        self,
        ast: AstNode,
        initial_state: np.ndarray,
        start_index: int,
    ) -> tuple[np.ndarray, np.ndarray]:
        state = np.asarray(initial_state, dtype=np.float64).copy()
        out = np.full((self.T, self.N), NAN, dtype=np.float64)
        memo: dict[Any, np.ndarray] = {}
        for t in range(start_index, self.T):
            v = self._row_ev(ast, t, state, memo)
            valid = np.isfinite(v) & np.isfinite(self.ts[t]) & (self.ts[t] != 0.0)
            state = np.where(valid, v, state)
            out[t] = np.where(valid, v, NAN)
        return out, state

    def _row_ev(self, node: AstNode, t: int, state: np.ndarray, memo: dict[Any, np.ndarray]) -> np.ndarray:
        key = (t, node)
        if key in memo:
            return memo[key]
        tag = node[0]
        if tag == "num":
            res = np.full(self.N, float(node[1]), dtype=np.float64)
        elif tag == "id":
            if node[1] == "SELF":
                res = state.copy()
            else:
                if node[1] not in self.b and node[1] not in _OPTIONAL_MISSING_IDS:
                    raise ValueError(f"SELF 表达式基础序列 {node[1]!r} 未提供")
                arr = self.b[node[1]][t] if node[1] in self.b else NAN
                res = _clean(np.full(self.N, arr, dtype=np.float64) if np.ndim(arr) == 0 else np.asarray(arr, dtype=np.float64).copy())
        elif tag == "un":
            x = self._row_ev(node[2], t, state, memo)
            res = _clean(x if node[1] == "+" else -x)
        elif tag == "bin":
            res = ops.binary_op(node[1], self._row_ev(node[2], t, state, memo), self._row_ev(node[3], t, state, memo))
        elif tag == "tern":
            res = ops.ternary(
                self._row_ev(node[1], t, state, memo),
                self._row_ev(node[2], t, state, memo),
                self._row_ev(node[3], t, state, memo),
            )
        elif tag == "call" and node[1] == "DELAY":
            n = _int_literal(node[2][1])
            res = np.full(self.N, NAN, dtype=np.float64) if t < n else self._row_ev(node[2][0], t - n, state, memo)
        elif tag == "call" and node[1] == "DELTA":
            n = _int_literal(node[2][1])
            cur = self._row_ev(node[2][0], t, state, memo)
            lag = np.full(self.N, NAN, dtype=np.float64) if t < n else self._row_ev(node[2][0], t - n, state, memo)
            res = _clean(cur - lag)
        elif tag == "call" and node[1] in ("MAX", "MIN", "ABS", "LOG", "SIGN"):
            if node[1] == "MAX":
                res = ops.binary_max(self._row_ev(node[2][0], t, state, memo), self._row_ev(node[2][1], t, state, memo))
            elif node[1] == "MIN":
                res = ops.binary_min(self._row_ev(node[2][0], t, state, memo), self._row_ev(node[2][1], t, state, memo))
            elif node[1] == "ABS":
                res = np.abs(self._row_ev(node[2][0], t, state, memo))
            elif node[1] == "LOG":
                res = ops.log_safe(self._row_ev(node[2][0], t, state, memo))
            else:
                res = ops.sign(self._row_ev(node[2][0], t, state, memo))
        else:
            raise ValueError(f"SELF 行级递推暂不支持嵌套节点 {node!r}")
        memo[key] = res
        return res


@dataclass(frozen=True)
class FactorInputArrays:
    """`compute_factors` 的纯内存输入数组（输入快照数据已加载为 numpy，由外部提供）。"""

    raw_open: np.ndarray
    raw_high: np.ndarray
    raw_low: np.ndarray
    raw_close: np.ndarray
    m_common: np.ndarray
    volume: np.ndarray
    amount_wan: np.ndarray
    preclose_raw: np.ndarray | None = None
    tradestatus: np.ndarray | None = None
    is_st: np.ndarray | None = None
    universe_mask: np.ndarray | None = None
    bench_close: np.ndarray | None = None
    bench_open: np.ndarray | None = None
    mkt: np.ndarray | None = None
    smb: np.ndarray | None = None
    hml: np.ndarray | None = None
    stock_codes: Sequence[str] | None = None
    trade_dates: Sequence[str] | None = None

    def shape(self) -> tuple[int, int]:
        return np.asarray(self.raw_close).shape


@dataclass
class FactorPanelResult:
    factor_ids: tuple[str, ...]
    values: dict[str, np.ndarray]
    start_idx: int
    end_idx: int
    checkpoints: dict[str, RecursionCheckpoint] = field(default_factory=dict)
    max_asof_lag0_close_rel_err: float | None = None


def _universe_mask_for(inputs: FactorInputArrays) -> np.ndarray:
    T = inputs.shape()[0]
    if inputs.universe_mask is not None:
        return np.asarray(inputs.universe_mask, dtype=bool)
    if inputs.stock_codes is None:
        raise ValueError("未显式提供 universe_mask 时必须提供 stock_codes 以计算 Universe")
    return universe_mod.compute_universe_mask(
        inputs.stock_codes,
        is_st=inputs.is_st,
        tradestatus=inputs.tradestatus,
        volume=inputs.volume,
        listed_mask=np.isfinite(inputs.raw_close),
        n_rows=T,
    ).mask


def _checkpoint_lookup(state: Any, factor_id: str) -> RecursionCheckpoint | None:
    if state is None:
        return None
    if isinstance(state, RecursionCheckpoint):
        if state.factor_id != factor_id:
            raise CheckpointIntegrityError(f"recursion_state 属于 {state.factor_id}，不能用于 {factor_id}")
        return state
    if isinstance(state, Mapping):
        return state.get(factor_id)
    raise ValueError(f"非法 recursion_state 类型: {type(state)!r}")


def compute_factors(
    input_arrays: FactorInputArrays,
    factor_ids: Sequence[str],
    start_idx: int,
    end_idx: int,
    recursion_state: RecursionCheckpoint | Mapping[str, RecursionCheckpoint] | None = None,
    *,
    registry: FormulaRegistry | None = None,
) -> FactorPanelResult:
    """纯函数批量计算区间 `[start_idx, end_idx)` 因子矩阵（行对应交易日槽，列对应股票）。

    - 非 `DELTA` 因子在固定公共锚 `P_qfq` 上一次性求值后切 `[start_idx, end_idx)`，回看窗自然取到窗前预热行。
    - 27 个含 `DELTA(` 因子在每个信号日 `t` 取 `[t-252, t]` 窗口并令价格叶子统一除以 `m_common(t)`，
      求值 AST 后取最后一行（与 #400 §5.1 / #413 `Q_common(s)/m_common(t)` 精确规则一致）。
    - `SELF` 因子按交易日顺序从锚（或校验通过的 checkpoint）递推到 `end_idx`，保证跨段续算与全量逐位一致。
    - 输出列顺序固定按因子数字编号升序，`values[fid]` 形状为 `(end_idx - start_idx, N)`。
    """
    T, N = input_arrays.shape()
    if not (0 <= start_idx < end_idx <= T):
        raise ValueError(f"非法区间 [{start_idx}, {end_idx})，T={T}")
    if not factor_ids:
        raise ValueError("factor_ids 不得为空")

    reg = registry if registry is not None else default_formula_registry()
    by_id: dict[str, FormulaDefinition] = {}
    for raw_id in factor_ids:
        d = reg.resolve(raw_id)
        by_id[d.factor_id] = d
    ordered_defs = sorted(by_id.values(), key=lambda d: d.num)
    out_factor_ids = tuple(d.factor_id for d in ordered_defs)

    ts = np.ones((T, N), dtype=np.float64) if input_arrays.tradestatus is None else np.asarray(input_arrays.tradestatus, dtype=np.float64)
    u_mask = _universe_mask_for(input_arrays)
    vwap_raw = price_scale.compute_vwap_raw(
        input_arrays.amount_wan, input_arrays.volume, amount_unit="wan_yuan", tradestatus=ts
    )
    common_price = price_scale.build_common_price_base(
        raw_open=input_arrays.raw_open,
        raw_high=input_arrays.raw_high,
        raw_low=input_arrays.raw_low,
        raw_close=input_arrays.raw_close,
        vwap_raw=vwap_raw,
        m_common=input_arrays.m_common,
        volume=input_arrays.volume,
        amount_wan=input_arrays.amount_wan,
        tradestatus=ts,
    )
    preclose = input_arrays.preclose_raw if input_arrays.preclose_raw is not None else ops.delay(np.asarray(input_arrays.raw_close, dtype=np.float64), 1)
    ret = price_scale.compute_ret(
        raw_close=np.asarray(input_arrays.raw_close, dtype=np.float64),
        preclose_raw=preclose,
        m_common=input_arrays.m_common,
        tradestatus=ts,
    )
    base_common: dict[str, np.ndarray] = dict(common_price)
    base_common["RET"] = ret
    for field_name, series_key in (
        ("bench_close", "BENCH_CLOSE"),
        ("bench_open", "BENCH_OPEN"),
        ("mkt", "MKT"),
        ("smb", "SMB"),
        ("hml", "HML"),
    ):
        val = getattr(input_arrays, field_name)
        if val is not None:
            base_common[series_key] = _broadcast_to_panel(val, T, N)

    payload = resources.load_formula_set_payload()
    anchor_date = str(payload["recursion_config"]["anchor_date"])
    values: dict[str, np.ndarray] = {}
    checkpoints: dict[str, RecursionCheckpoint] = {}
    max_lag0_err: float | None = None

    for defn in ordered_defs:
        fid = defn.factor_id
        ast = defn.expanded_ast
        ck = _checkpoint_lookup(recursion_state, fid)

        if defn.num in reg.delta_factor_nums or contains_function_call(ast, "DELTA"):
            mat = np.full((end_idx - start_idx, N), NAN, dtype=np.float64)
            for t in range(start_idx, end_idx):
                w0 = max(0, t - constants.MAX_LOOKBACK_L)
                win_base = {k: v[w0 : t + 1] for k, v in base_common.items()}
                asof_base = price_scale.build_asof_base_inputs(win_base, np.asarray(input_arrays.m_common), t)
                eng_t = FactorEngine(asof_base, universe_mask=u_mask[w0 : t + 1], tradestatus=ts[w0 : t + 1])
                row_val = eng_t.evaluate_expression(ast)[-1]
                mat[t - start_idx] = row_val

                lag0_close = asof_base["CLOSE"][-1]
                raw_c_t = np.asarray(input_arrays.raw_close, dtype=np.float64)[t]
                chk = np.isfinite(lag0_close) & np.isfinite(raw_c_t) & (raw_c_t != 0.0)
                if chk.any():
                    rel = np.max(np.abs(lag0_close[chk] / raw_c_t[chk] - 1.0))
                    max_lag0_err = float(rel) if max_lag0_err is None else max(max_lag0_err, float(rel))
            values[fid] = mat
            continue

        b_sub = {k: v[:end_idx] for k, v in base_common.items()}
        eng = FactorEngine(
            b_sub,
            universe_mask=u_mask[:end_idx],
            tradestatus=ts[:end_idx],
        )
        if has_identifier(ast, "SELF"):
            if ck is not None:
                if ck.next_index > start_idx:
                    raise CheckpointIntegrityError(
                        f"checkpoint next_index={ck.next_index} 晚于请求 start_idx={start_idx}，无法回填该段"
                    )
                ck.verify(
                    np.asarray(input_arrays.raw_close, dtype=np.float64)[: ck.next_index],
                    expected_factor_id=fid,
                    expected_formula_set_hash=reg.formula_set_hash,
                    expected_anchor_date=anchor_date,
                )
            mat_full = eng.evaluate_expression(ast, row_end=end_idx, self_checkpoint=ck)
            final_state = eng.last_self_state
            if final_state is None:
                raise RuntimeError(f"{fid} SELF 求值未返回最终状态")
            values[fid] = mat_full[start_idx:end_idx]
            checkpoints[fid] = make_self_checkpoint(
                factor_id=fid,
                formula_set_hash=reg.formula_set_hash,
                anchor_date=anchor_date,
                state=final_state,
                next_index=end_idx,
                close_prefix=np.asarray(input_arrays.raw_close, dtype=np.float64)[:end_idx],
                trade_dates=input_arrays.trade_dates,
            )
        else:
            mat_full = eng.evaluate_expression(ast, row_end=end_idx)
            values[fid] = mat_full[start_idx:end_idx]

    return FactorPanelResult(
        factor_ids=out_factor_ids,
        values=values,
        start_idx=start_idx,
        end_idx=end_idx,
        checkpoints=checkpoints,
        max_asof_lag0_close_rel_err=max_lag0_err,
    )
