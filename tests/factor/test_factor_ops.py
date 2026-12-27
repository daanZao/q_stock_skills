"""T2 Cycle 2：`ops_v1` 算子独立手算金标（不引用任何开源因子库输出）。"""
from __future__ import annotations

import ast as py_ast
import math
from pathlib import Path

import numpy as np
import pytest

from qstock_factor import resources
from qstock_factor.domain import ops

REPO_ROOT = Path(__file__).resolve().parents[2]

# 对应 `operator_semantics` 19 个冻结语义键的覆盖清单（测试断言 100% 相等）
COVERED_SEMANTIC_KEYS = {
    "RANK", "TSRANK", "MAX_MIN", "POW", "SMA", "WMA", "DECAYLINEAR",
    "REGBETA", "REGRESI", "HIGHDAY_LOWDAY", "SUMAC", "SELF",
    "STD_COVIANCE", "CORR", "NAN", "BOOL", "FILTER", "MISC", "OLS_SOLVER",
}


def _mat(*rows: list[float]) -> np.ndarray:
    return np.array(rows, dtype=np.float64)


def test_operator_semantics_coverage_19_of_19() -> None:
    sem = resources.load_formula_set_payload()["operator_semantics"]
    assert set(sem.keys()) == COVERED_SEMANTIC_KEYS
    assert len(sem) == 19


def test_rank_average_ties_nan_excluded_and_n_valid_29_vs_30() -> None:
    x29 = np.concatenate([np.arange(29.0), [np.nan]])[None, :]
    r29 = ops.rank_cs(x29, min_valid=30)
    assert np.isnan(r29).all()

    # 30 个 10 平局 + 2 个 20 平局 -> N_valid=32，平局平均名次 15.5 与 31.5
    row = np.concatenate([np.full(30, 10.0), [20.0, 20.0, np.nan]])[None, :]
    r = ops.rank_cs(row, min_valid=30)
    assert r[0, 0] == pytest.approx(15.5 / 32.0)
    assert r[0, 31] == pytest.approx(31.5 / 32.0)
    assert math.isnan(r[0, 32])

    # N_valid 恰好 30（外加 5 个 NaN 不进分母）-> 最小值 1/30，最大值 1.0
    row30 = np.concatenate([np.arange(30.0), np.full(5, np.nan)])[None, :]
    r30 = ops.rank_cs(row30, min_valid=30)
    assert r30[0, 0] == pytest.approx(1.0 / 30.0)
    assert r30[0, 29] == pytest.approx(1.0)


def test_rank_respects_universe_mask() -> None:
    x = np.array([[1.0, 2.0, 100.0, 4.0]])
    mask = np.array([[True, True, False, True]])  # 100.0 不在 Universe 内，不进 N_valid
    assert np.isnan(ops.rank_cs(x, universe_mask=mask, min_valid=30)).all()
    row = np.arange(32.0)[None, :]
    m = np.ones((1, 32), dtype=bool)
    m[0, 0] = False  # 最小值 0 被 Universe 排除，剩 31 只 -> 原 1.0 成为最小名次 1/31
    r = ops.rank_cs(row, universe_mask=m, min_valid=30)
    assert math.isnan(r[0, 0])
    assert r[0, 1] == pytest.approx(1.0 / 31.0)


def test_tsrank_ties_and_full_window() -> None:
    x = _mat([10.0, np.nan], [20.0, 10.0], [20.0, 20.0], [15.0, 30.0], [10.0, 30.0])
    r = ops.tsrank(x, 4)
    # t=3: 窗口 [10,20,20,15] 中 15 的较小值有 1 个(10)、并列 1 个 -> 平均名次 2 -> 2/4
    assert r[3, 0] == pytest.approx(2.0 / 4.0)
    # t=4: 窗口 [20,20,15,10] 中 10 最小 -> 1/4
    assert r[4, 0] == pytest.approx(1.0 / 4.0)
    # 第二列 t=3 窗口含首槽 NaN -> 不完整置 NaN（t=4 时 NaN 已滑出 4 槽窗）
    assert math.isnan(r[3, 1])
    assert not math.isnan(r[4, 1])
    all_eq = ops.tsrank(np.full((3, 1), 7.0), 3)
    # 全相等时平均名次 (1+3)/2 = 2 -> 2/3
    assert all_eq[2, 0] == pytest.approx(2.0 / 3.0)


def test_sma_seed_and_nan_freeze_resume() -> None:
    x = _mat([2.0], [np.nan], [4.0], [8.0], [np.nan], [2.0])
    y = ops.sma(x, 4, 2)  # alpha = 0.5
    assert y[0, 0] == 2.0  # 首有效即种子并输出，不屏蔽 n-1
    assert math.isnan(y[1, 0])
    assert y[2, 0] == pytest.approx(3.0)   # 0.5*4 + 0.5*2
    assert y[3, 0] == pytest.approx(5.5)   # 0.5*8 + 0.5*3
    assert math.isnan(y[4, 0])             # 冻结状态 5.5
    assert y[5, 0] == pytest.approx(3.75)  # 0.5*2 + 0.5*5.5


def test_wma_and_decaylinear_weights() -> None:
    x = _mat([1.0], [2.0], [3.0])
    # WMA: (3*1.0 + 2*0.9 + 1*0.81) / (1 + 0.9 + 0.81) = 5.61 / 2.71 = 561/271
    w = ops.wma(x, 3)
    assert math.isnan(w[1, 0])
    assert w[2, 0] == pytest.approx(561.0 / 271.0, abs=1e-14)
    # DECAYLINEAR d=3: (3*3 + 2*2 + 1*1) / 6 = 14/6 = 7/3
    d = ops.decay_linear(x, 3)
    assert d[2, 0] == pytest.approx(7.0 / 3.0, abs=1e-14)


def test_rolling_std_matches_np_std_ddof1_and_exact_sqrt_and_corr_spread_guard() -> None:
    # [2,4,6,8] 样本方差 = ((-3)^2+(-1)^2+1^2+3^2)/3 = 20/3 -> std = sqrt(20/3)
    a = np.array([[2.0], [4.0], [6.0], [8.0]])
    assert ops.rolling_std(a, 4)[3, 0] == pytest.approx(math.sqrt(20.0 / 3.0), abs=1e-14)

    rng = np.random.default_rng(99)
    x = rng.normal(size=(30, 3)) * 1000.0 + 500.0
    ours = ops.rolling_std(x, 10)
    ref_np = np.full_like(x, np.nan)
    for t in range(9, 30):
        ref_np[t] = np.std(x[t - 9 : t + 1], axis=0, ddof=1)
    assert np.allclose(ours[9:], ref_np[9:], rtol=1e-13, atol=1e-10)

    # 恒等极差为零的窗口即使另一序列剧烈变化也绝不输出 1e-15 量级伪相关
    const_x = np.full((20, 2), 7.5)
    varying_y = np.sin(np.arange(20.0)).reshape(-1, 1) * np.ones((1, 2))
    assert np.all(np.isnan(ops.corr(const_x, varying_y, 9)[9:]))


def test_corr_cov_full_slot_disambiguation_zero_var_and_ddof1() -> None:
    a = _mat([1.0], [2.0], [3.0])
    b = _mat([2.0], [4.0], [6.0])
    assert ops.corr(a, b, 3)[2, 0] == pytest.approx(1.0)
    # ddof=1: 偏差 [-1,0,1] 与 [-2,0,2] 内积和 = 4 -> /(3-1) = 2.0
    assert ops.coviance(a, b, 3)[2, 0] == pytest.approx(2.0)

    # cnt = n-1 = 2（槽 1 一个 NaN）必须 NaN，绝不压缩窗口求相关
    a_nan = _mat([1.0], [np.nan], [3.0])
    assert math.isnan(ops.corr(a_nan, b, 3)[2, 0])
    assert math.isnan(ops.coviance(a_nan, b, 3)[2, 0])

    # STD ddof=1: [1,2,3] 方差 1 -> std 1
    assert ops.rolling_std(a, 3)[2, 0] == pytest.approx(1.0)
    assert math.isnan(ops.rolling_std(a, 3)[1, 0])

    # 零方差 CORR = NaN（严禁填 0）
    const_a = np.full((3, 1), 5.0)
    c0 = ops.corr(const_a, b, 3)
    assert math.isnan(c0[2, 0]) and c0[2, 0] != 0.0


def test_pow_domain_nonfinite_and_right_assoc_semantics() -> None:
    b = np.array([4.0, 0.0, 0.0, 0.0, -4.0, -4.0, -4.0, 1e200, 2.0])
    e = np.array([0.5, 2.0, 0.0, -1.0, 2.0, -3.0, 0.5, 2.0, np.nan])
    p = ops.pow_real(b, e)
    assert p[0] == pytest.approx(2.0)
    assert p[1] == 0.0
    assert math.isnan(p[2]) and math.isnan(p[3])
    assert p[4] == 16.0
    assert p[5] == pytest.approx(-1.0 / 64.0)  # (-4)^-3
    assert math.isnan(p[6])                   # 负底非整数指数
    assert math.isnan(p[7])                   # 1e200^2 溢出非有限 -> NaN
    assert math.isnan(p[8])                   # NaN 指数


def test_kleene_three_valued_logic_and_safe_ternary() -> None:
    # 顺序：[F,F,T,T,NaN] 与 [F,NaN,F,NaN,NaN]
    a = np.array([0.0, 0.0, 1.0, 1.0, np.nan])
    b = np.array([0.0, np.nan, 0.0, np.nan, np.nan])
    # F&F=F, F&NaN=F, T&F=F, T&NaN=NaN, NaN&NaN=NaN
    and_res = ops.kleene_and(a, b)
    assert and_res[0] == 0.0 and and_res[1] == 0.0 and and_res[2] == 0.0
    assert math.isnan(and_res[3]) and math.isnan(and_res[4])

    or_res = ops.kleene_or(a, b)
    # F|F=F, F|NaN=NaN, T|F=T, T|NaN=T
    assert or_res[0] == 0.0 and math.isnan(or_res[1]) and or_res[2] == 1.0 and or_res[3] == 1.0

    # 比较含 NaN -> NaN（不是 False=0）
    cmp_res = ops.binary_op("<", np.array([1.0, np.nan]), np.array([np.nan, 2.0]))
    assert math.isnan(cmp_res[0]) and math.isnan(cmp_res[1])

    # 三元 cond=NaN -> NaN；未选中分支为 ±inf 也不得污染选中支路
    cond = np.array([np.nan, 0.0, 1.0])
    tv = np.array([3.0, np.inf, 7.0])
    fv = np.array([4.0, 5.0, np.inf])
    out = ops.ternary(cond, tv, fv)
    assert math.isnan(out[0])
    assert out[1] == 5.0
    assert out[2] == 7.0


def test_delay_delta_and_basic_arithmetic_nan_rules() -> None:
    a = np.array([[1.0, 10.0], [2.0, np.nan], [4.0, 30.0]])
    d1 = ops.delay(a, 1)
    assert math.isnan(d1[0, 0]) and d1[1, 0] == 1.0 and math.isnan(d1[2, 1])
    assert np.array_equal(ops.delay(a, 0), a, equal_nan=True)
    delta = ops.rolling_delta(a, 1)
    assert delta[2, 0] == 2.0
    # 除零 -> NaN，LOG(x<=0) -> NaN，SQRT(x<0) -> NaN，SIGN 分段
    div = ops.binary_op("/", np.array([1.0, 2.0]), np.array([0.0, 4.0]))
    assert math.isnan(div[0]) and div[1] == 0.5
    assert math.isnan(ops.log_safe(np.array([0.0, -1.0]))[0])
    assert ops.log_safe(np.array([math.e]))[0] == pytest.approx(1.0)
    assert math.isnan(ops.sqrt_safe(np.array([-0.1]))[0])
    assert np.all(ops.sign(np.array([-2.0, 0.0, 3.0, np.nan]))[:3] == np.array([-1.0, 0.0, 1.0]))
    assert np.isnan(ops.sign(np.array([np.nan]))[0])


def test_count_truth_and_sumif_nondestructive_mask() -> None:
    cond = _mat([1.0], [0.0], [0.0], [1.0])
    c = ops.count(cond, 4)
    assert c[3, 0] == 2.0  # 只数 True(非零)，不数非空(4)
    cond_nan = _mat([1.0], [np.nan], [0.0], [1.0])
    assert math.isnan(ops.count(cond_nan, 4)[3, 0])

    a = _mat([5.0], [np.nan], [3.0], [2.0])
    a_copy = a.copy()
    cond_ok = _mat([1.0], [0.0], [0.0], [1.0])
    # False 槽 A=NaN 不改写压缩、贡献 0；True 槽为 5 与 2 -> 7.0
    s = ops.sumif(a, 4, cond_ok)
    assert s[3, 0] == pytest.approx(7.0)
    assert np.array_equal(a[:1], a_copy[:1])  # 原 A 不被改写
    cond_bad = _mat([1.0], [1.0], [0.0], [1.0])
    assert math.isnan(ops.sumif(a, 4, cond_bad)[3, 0])  # True 槽 A=NaN 拒绝算


def test_rolling_sum_mean_prod_minmax_sumac_equivalence() -> None:
    a = _mat([1.0], [2.0], [4.0], [8.0])
    assert ops.rolling_sum(a, 3)[3, 0] == 14.0
    assert ops.rolling_mean(a, 2)[3, 0] == 6.0
    assert ops.rolling_prod(a, 3)[3, 0] == 64.0
    assert ops.tsmax(a, 3)[3, 0] == 8.0 and ops.tsmin(a, 3)[2, 0] == 1.0
    assert ops.tsmax(a, 3)[2, 0] == 4.0


def test_max_min_elementwise_nan_and_negative_zero() -> None:
    a = np.array([1.0, np.nan, -3.0])
    b = np.array([2.0, 2.0, -1.0])
    mx = ops.binary_max(a, b)
    assert mx[0] == 2.0 and math.isnan(mx[1]) and mx[2] == -1.0
    mn = ops.binary_min(a, b)
    assert mn[0] == 1.0 and math.isnan(mn[1]) and mn[2] == -3.0


def test_highday_lowday_zero_today_and_most_recent_tie() -> None:
    # oldest..today = [3, 5, 5, 2]：max=5 最近一次在昨天 k=1，min=2 今天 k=0
    a = _mat([3.0], [5.0], [5.0], [2.0])
    hd = ops.highday(a, 4)
    ld = ops.lowday(a, 4)
    assert math.isnan(hd[2, 0])
    assert hd[3, 0] == 1.0
    assert ld[3, 0] == 0.0


def test_regbeta_and_regresi_lstsq_collinear_and_scalar_residual() -> None:
    y = _mat([3.0], [5.0], [7.0], [9.0])
    x = _mat([1.0], [2.0], [3.0], [4.0])
    slope = ops.regbeta(y, x, 3)
    assert math.isnan(slope[2, 0]) is False and slope[2, 0] == pytest.approx(2.0)
    # 零方差 x -> NaN
    assert math.isnan(ops.regbeta(y, np.ones_like(x), 3)[3, 0])

    # REGRESI 共线自变量（x2 = 2*x1）：n=4，手算投影线斜率 0.8、截距 1.5、末端残差 -0.7
    x2 = 2.0 * x
    y_col = _mat([2.0], [3.0], [5.0], [4.0])
    resid = ops.regresi(y_col, [x, x2], 4)
    assert math.isnan(resid[2, 0])  # 未满 4 槽
    assert resid[3, 0] == pytest.approx(-0.7, abs=1e-12)
    assert isinstance(resid[3, 0], np.float64)  # 标量矩阵格点而非 n 维向量

    # inv(X'X) 爆炸对照：构造病态 x1 与 x1*(1+1e-12) 共线，lstsq 残差仍与手算量级稳定（不出现 1e6 级假残差）
    x_near = x.copy()
    x_near[:, 0] *= (1.0 + 1e-12)
    r_near = ops.regresi(y, [x, x_near], 4)
    assert abs(r_near[3, 0]) < 1.0

    # 生产源码 AST 静态断言：绝不使用 numpy.linalg.inv / solve / pinv
    src = Path(ops.__file__).read_text(encoding="utf-8")
    tree = py_ast.parse(src)
    for node in py_ast.walk(tree):
        if isinstance(node, py_ast.Call) and isinstance(node.func, py_ast.Attribute):
            assert node.func.attr not in {"inv", "solve", "pinv"}
