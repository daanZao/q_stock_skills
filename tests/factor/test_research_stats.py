"""T7 (#469) stats.py 纯函数 TDD 测试（IR / IC / HAC / BH / Top-N / 相关分布）。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from qstock_factor.research.stats import (
    TOPN_GRID,
    alpha_model_ic_summary,
    attach_bh_fdr,
    bh_qvalues,
    correlation_distribution,
    inference_robust,
    ir_metrics,
    pearson_corr,
    rank_factor_order,
    select_rolling_topn_at_t0,
    summarize_topn_points,
    topn_grid_for,
)


def test_ir_report_and_ir_std_identity_and_degenerate_guard() -> None:
    rng = np.random.default_rng(42)
    f = rng.normal(0.0005, 0.003, 300)
    d = 5
    out = ir_metrics(f, d)
    g = f / d
    expected_ir_report = math.sqrt(252.0) * float(np.mean(g)) / float(np.std(g, ddof=1))
    expected_ir_std = math.sqrt(252.0 / d) * float(np.mean(f)) / float(np.std(f, ddof=1))
    assert math.isclose(out["factor_ir_report"], expected_ir_report, rel_tol=1e-12)
    assert math.isclose(out["factor_ir_std_scale"], expected_ir_std, rel_tol=1e-12)
    assert math.isclose(out["factor_ir_report"], math.sqrt(d) * out["factor_ir_std_scale"], rel_tol=1e-12)
    assert math.isclose(out["factor_return_mean_daily"], float(np.mean(f)), rel_tol=1e-12)
    assert math.isclose(out["factor_return_ann_report"], 252.0 * float(np.mean(g)), rel_tol=1e-12)
    assert math.isclose(
        out["factor_ir_tstat_naive_report"],
        float(np.mean(g)) / (float(np.std(g, ddof=1)) / math.sqrt(len(g))),
        rel_tol=1e-12,
    )
    assert out["degenerate_zero_variance"] is False
    assert out["n_eff"] == 300

    const = ir_metrics(np.full(50, 0.001), 2)
    assert const["factor_ir_report"] is None and const["factor_ir_std_scale"] is None
    assert const["degenerate_zero_variance"] is True


def test_alpha_model_ic_summary_strict_win_rate_and_t() -> None:
    vals = [0.1, -0.2, 0.0, 0.3, np.nan]
    s = alpha_model_ic_summary(vals)
    clean = np.array([0.1, -0.2, 0.0, 0.3])
    assert s["t_obs"] == 4
    assert math.isclose(s["model_ic_mean"], float(np.mean(clean)), rel_tol=1e-12)
    assert math.isclose(s["model_ic_std"], float(np.std(clean, ddof=1)), rel_tol=1e-12)
    assert s["model_ic_win_rate"] == pytest.approx(0.5)  # 严格 >0：0.0 不算赢
    assert math.isclose(
        s["model_ic_tstat_report"],
        float(np.mean(clean)) / (float(np.std(clean, ddof=1)) / 2.0),
        rel_tol=1e-12,
    )

    degen = alpha_model_ic_summary([0.05] * 10)
    assert degen["model_ic_tstat_report"] is None and degen["degenerate_zero_variance"] is True


def test_inference_robust_hac_two_bandwidths_and_nonoverlap_phases() -> None:
    rng = np.random.default_rng(7)
    # 强正自相关序列：NW 标准误应大于朴素标准误（|t_hac| < |t_naive|）
    e = rng.normal(0, 1, 400)
    x = np.zeros(400)
    for i in range(1, 400):
        x[i] = 0.8 * x[i - 1] + e[i]
    f = x * 0.001 + 0.002
    d = 3
    out = inference_robust(f, d)
    n = len(f)
    expected_l = max(d - 1, math.floor(4.0 * (n / 100.0) ** (2.0 / 9.0)))
    assert out["l_nw"] == expected_l
    assert out["p_dist"] == "normal_asymptotic"
    ir = ir_metrics(f, d)
    assert abs(out["t_hac_nw"]) < abs(ir["factor_ir_tstat_naive_report"])
    assert 0.0 <= out["p_hac_nw"] <= 1.0 and 0.0 <= out["p_hac_lag_dminus1"] <= 1.0

    # 非重叠 t：n_phases_valid 按 phase 内 >=30 且 std>1e-15 计数
    slots = np.arange(len(f))
    out2 = inference_robust(f[:100], 2, slots=slots[:100])
    assert out2["n_phases_valid"] == 2
    assert out2["nonoverlap_t_median"] is not None
    out_small = inference_robust(f[:50], 2, slots=slots[:50])
    assert out_small["n_phases_valid"] == 0
    assert out_small["nonoverlap_t_median"] is None and out_small["nonoverlap_t_min"] is None


def test_bh_step_up_and_dual_family_columns() -> None:
    qs = bh_qvalues([0.01, 0.04, 0.03, None])
    assert qs[0] == pytest.approx(0.03)
    assert qs[1] == pytest.approx(0.04)
    assert qs[2] == pytest.approx(0.04)
    assert qs[3] is None

    rows = [
        {"horizon_d": 1, "p_hac_nw": 0.01},
        {"horizon_d": 1, "p_hac_nw": 0.04},
        {"horizon_d": 2, "p_hac_nw": 0.002},
        {"horizon_d": 2, "p_hac_nw": None},
    ]
    attach_bh_fdr(rows, d_key="horizon_d", p_key="p_hac_nw")
    assert rows[0]["m_test_within_d"] == 2 and rows[0]["m_test_global"] == 3
    assert rows[2]["m_test_within_d"] == 1 and rows[2]["m_test_global"] == 3
    assert rows[0]["bh_qvalue_within_d"] == pytest.approx(0.02)
    assert rows[2]["bh_qvalue_within_d"] == pytest.approx(0.002)
    assert rows[2]["bh_q_within_d_lt_0_05"] is True and rows[2]["bh_q_within_d_lt_0_10"] is True
    assert rows[3]["bh_qvalue_within_d"] is None and rows[3]["bh_qvalue_global"] is None


def test_pearson_corr_and_zero_variance() -> None:
    assert pearson_corr([1, 2, 3, 4], [2, 4, 6, 8]) == pytest.approx(1.0)
    assert pearson_corr([1, 1, 1], [1, 2, 3]) is None
    assert pearson_corr([1, 2], [1, 2]) is not None


def test_topn_grid_and_insample_self_consistency_and_subset_reestimation() -> None:
    assert topn_grid_for(191) == [20, 40, 60, 80, 100, 120, 140, 160, 180, 191]
    assert topn_grid_for(30) == [20, 30]
    assert topn_grid_for(5) == [5]
    assert TOPN_GRID[-1] == 191

    # Top-N 汇总：传入每个 t0 的 alpha 预测与已实现残差序列，用注入的“子集重估”回调验证非列切片
    factor_ids = [f"Alpha{i}" for i in range(1, 6)]
    m = len(factor_ids)
    # 全样本 f_k 序列（用于全样本排名）
    t_days = 40
    rng = np.random.default_rng(12)
    f_k_by_d = {d: rng.normal(0, 1, (t_days, m)) for d in (1, 2)}
    # 让 Alpha1 的 IR 显著最高，Alpha5 最低
    f_k_by_d[1][:, 0] += 5.0
    f_k_by_d[1][:, 4] -= 5.0

    calls: list[tuple[int, ...]] = []

    def estimate_subset(selected_ids: tuple[str, ...], t0_index: int) -> dict[str, object]:
        # 非线性子集重估：预测依赖子集内部截面的归一化，不等于直接切列
        calls.append(tuple(int(s[5:]) for s in selected_ids))
        ic_val = 0.01 * len(selected_ids) + 0.001 * sum(int(s[5:]) for s in selected_ids) + 0.001 * t0_index
        return {"ic": ic_val, "n_joint_cross_section": 300 + len(selected_ids)}

    t0_indices = list(range(20, 30))
    points, summary = summarize_topn_points(
        factor_ids=factor_ids,
        f_window=f_k_by_d[1],
        d=1,
        t0_indices=t0_indices,
        n_select=3,
        curve_kind="report_insample_topn",
        estimate_subset=estimate_subset,
        sort_key="factor_ir_report",
    )
    assert calls  # 回调确实按子集重估被调用
    # 每个 t0 的子集 = 全窗口 IR 排名前 3
    order = rank_factor_order(f_k_by_d[1], factor_ids, d=1, sort_key="factor_ir_report")
    expected_top3 = tuple(sorted(int(s[5:]) for s in order[:3]))
    assert all(c == expected_top3 for c in calls)
    assert len(points) == len(t0_indices)
    assert summary["factor_count"] == 3 and summary["t_obs"] == len(t0_indices)
    assert summary["model_ic_mean"] == pytest.approx(np.mean([p["ic"] for p in points]), rel=1e-12)
    assert summary["mean_n_joint_cross_section"] > 0 and summary["min_n_joint_cross_section"] >= 300

    # N == m 自洽：当估计器就是全模型估计器时，Top-m 汇总与全模型 IC 汇总 <1e-12
    full_ics = [0.02 + 0.01 * (i % 3) for i in t0_indices]

    def full_model_est(selected_ids: tuple[str, ...], t0_index: int) -> dict[str, object]:
        assert len(selected_ids) == m  # N=m 时子集即全集
        return {"ic": full_ics[t0_index - 20], "n_joint_cross_section": 400}

    _, top_full_sum = summarize_topn_points(
        factor_ids=factor_ids,
        f_window=f_k_by_d[1],
        d=1,
        t0_indices=t0_indices,
        n_select=m,
        curve_kind="report_insample_topn",
        estimate_subset=full_model_est,
        sort_key="factor_ir_report",
    )
    full_sum = alpha_model_ic_summary(full_ics)
    for k in ("model_ic_mean", "model_ic_std", "model_ic_win_rate"):
        assert abs(top_full_sum[k] - full_sum[k]) < 1e-12
    assert abs(top_full_sum["model_ic_tstat_report"] - full_sum["model_ic_tstat_report"]) < 1e-12


def test_rolling_topn_no_lookahead_and_min_rankable() -> None:
    factor_ids = [f"Alpha{i}" for i in range(1, 7)]
    t_len = 400
    rng = np.random.default_rng(99)
    f_by_id = {fid: rng.normal(0, 1, t_len) + (6 - i) * 0.02 for i, fid in enumerate(factor_ids, 1)}
    # Alpha1 只有 199 个有效值在滚动 250 槽内 → 不可排名
    s_hi = 350 - (1 + 1)
    f_by_id["Alpha1"][:s_hi - 250] = np.nan  # 窗外无所谓
    win_start = s_hi - 249
    f_by_id["Alpha1"][win_start : win_start + 60] = np.nan  # 250 - 60 = 190 < 200

    sel1 = select_rolling_topn_at_t0(
        f_by_id, t0_index=350, h=1, execution_lag_open_bars=1, lookback_days=250, min_valid_days=200, n_select=3, d=1
    )
    assert sel1["n_rankable_factors"] == 5
    assert "Alpha1" not in sel1["selected_factor_ids"]
    assert len(sel1["selected_factor_ids"]) == 3 and sel1["skip_reason"] is None

    # 前视检查：篡改 t0 之后的 f 值不得改变 t0 的选择结果
    f_mut = {k: v.copy() for k, v in f_by_id.items()}
    for v in f_mut.values():
        v[s_hi + 1 :] = 1e9
    sel2 = select_rolling_topn_at_t0(
        f_mut, t0_index=350, h=1, execution_lag_open_bars=1, lookback_days=250, min_valid_days=200, n_select=3, d=1
    )
    assert sel2["selected_factor_ids"] == sel1["selected_factor_ids"]
    # 但篡改因果右端之前的值确实会改变排名（对照证明上面不是巧合）
    f_mut2 = {k: v.copy() for k, v in f_by_id.items()}
    f_mut2["Alpha6"][s_hi - 200 : s_hi] = 100.0
    sel3 = select_rolling_topn_at_t0(
        f_mut2, t0_index=350, h=1, execution_lag_open_bars=1, lookback_days=250, min_valid_days=200, n_select=3, d=1
    )
    assert "Alpha6" in sel3["selected_factor_ids"]

    # 可排名因子数 < N → skip_reason
    sel_few = select_rolling_topn_at_t0(
        f_by_id, t0_index=350, h=1, execution_lag_open_bars=1, lookback_days=250, min_valid_days=200, n_select=10, d=1
    )
    assert sel_few["selected_factor_ids"] == [] and sel_few["skip_reason"] == "insufficient_rankable_factors"


def test_correlation_distribution_40_bins_and_boundary_1_and_overlap_exclusion() -> None:
    # 构造 4 个因子序列：c0 与 c1 完全相关 (corr=1.0)，c2 正交 (corr=0)，c3 与 c0 重叠不足
    t = 300
    c0 = np.sin(np.arange(t) * 0.13)
    c1 = c0.copy()  # corr = 1.0 恰在右闭端点 1.0
    c2 = np.cos(np.arange(t) * 0.13)
    # 正交化 c2 使 corr 恰为 0
    c2 = c2 - np.dot(c2, c0) / np.dot(c0, c0) * c0
    c2 = c2 - c2.mean()
    c2 = c2 - np.dot(c2, c0) / np.dot(c0, c0) * c0
    c3 = c0.copy()
    # c3 只在前 50 个位置与 c0 重叠（n_overlap=50 < min_pair_overlap_days=120）
    mask_overlap = np.zeros(t, dtype=bool)
    # 令 c3 在后 200 个位置为 NaN，前 100 个位置有限 → 与 c0 (全非NaN) 重叠 100 < 120
    c3[100:] = np.nan
    mat = np.column_stack([c0, c1, c2, c3])
    ids = ["Alpha1", "Alpha2", "Alpha3", "Alpha4"]

    summary, rows = correlation_distribution(mat, ids, min_pair_overlap_days=120)
    # 无序对共 C(4,2)=6：有效对 = (c0,c1)=1.0 与 (c0,c2)=0 与 (c1,c2)=0 → 3 对；其余 3 对 overlap=100 被排除
    assert summary["pairwise_pairs_total"] == 6
    assert summary["pairwise_pairs_valid"] == 3
    assert summary["pairwise_pairs_excluded_overlap"] == 3
    assert summary["abs_corr_lt_0_1_ratio"] == pytest.approx(2.0 / 3.0)
    assert summary["mean_pairwise_corr"] == pytest.approx(1.0 / 3.0, abs=1e-4)

    hist = summary["histogram"]
    assert hist["bin_count"] == 40 and hist["bin_width"] == pytest.approx(0.05)
    assert hist["bin_start"] == pytest.approx(-1.0) and hist["bin_end"] == pytest.approx(1.0)
    assert len(hist["edges"]) == 41 and len(hist["counts"]) == 40
    assert sum(hist["counts"]) == summary["pairwise_pairs_valid"] == 3
    assert hist["counts"][39] == 1  # corr=1.0 落在最后一箱 [-0.95, 1.0]（右闭）

    assert len(rows) == 16  # m*m 全有序对（含对角）
    diag = [r for r in rows if r["factor_k"] == r["factor_k_prime"]]
    assert len(diag) == 4 and all(r["corr"] == pytest.approx(1.0) for r in diag)
    by_pair = {(r["factor_k"], r["factor_k_prime"]): r for r in rows}
    assert by_pair[("Alpha1", "Alpha4")]["valid"] is False
    assert by_pair[("Alpha1", "Alpha4")]["n_overlap"] == 100
    _ = mask_overlap
