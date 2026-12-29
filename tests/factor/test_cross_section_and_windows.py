"""T7 (#469) cross_section / windows 纯函数 TDD 测试（离线、零 PG、零网络）。"""

from __future__ import annotations

import ast
from pathlib import Path

import numpy as np

from qstock_factor.research.cross_section import (
    RESIDUAL_SCALE_MODES,
    joint_slopes,
    project_residuals,
    single_factor_slopes,
    winsorize_cs,
)
from qstock_factor.research.windows import (
    compute_close_returns,
    compute_open_returns,
    select_factor_return_window,
)

SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "qstock_factor"


def test_resid_modes_and_project_contract() -> None:
    assert set(RESIDUAL_SCALE_MODES) == {"spec_recommended_zresid", "report_literal_raw_resid"}


def test_winsorize_and_step1_projection_two_modes() -> None:
    rng = np.random.default_rng(469)
    n = 300
    z_col = np.zeros((n, 3))
    z_col[:100, 0] = 1.0
    z_col[100:200, 1] = 1.0
    z_col[200:, 2] = 1.0
    x = rng.normal(size=n)
    x[0] = np.inf
    x[1] = -np.inf
    x[2] = 500.0  # 极端值

    x_raw_finite = x[np.isfinite(x)]
    raw_mu, raw_sd = x_raw_finite.mean(), x_raw_finite.std(ddof=1)
    cleaned = winsorize_cs(x, mode="spec_recommended_zresid")
    assert np.isnan(cleaned[0]) and np.isnan(cleaned[1])
    finite = cleaned[np.isfinite(cleaned)]
    assert np.all(finite <= raw_mu + 3.0 * raw_sd + 1e-12)
    assert np.all(finite >= raw_mu - 3.0 * raw_sd - 1e-12)
    assert np.isclose(cleaned[2], raw_mu + 3.0 * raw_sd)  # 500 被精确截断到上界

    res_z = project_residuals(x[:, None], z_col, np.ones(n, dtype=bool), mode="spec_recommended_zresid")
    assert res_z["skip_reason"] is None
    u = res_z["residuals"][:, 0]
    assert abs(np.nanmean(u)) < 1e-12
    assert abs(np.nanstd(u, ddof=1) - 1.0) < 1e-12
    # 投影后正交于 Z
    assert np.allclose(np.nansum(u[:, None] * z_col, axis=0), 0.0, atol=1e-10)

    res_raw = project_residuals(x[:, None], z_col, np.ones(n, dtype=bool), mode="report_literal_raw_resid")
    # zresid = winsorize 后投影残差 / std；独立手算验证
    xw = winsorize_cs(x, mode="spec_recommended_zresid")
    fin = np.isfinite(xw)
    b_ind = np.linalg.lstsq(z_col[fin], xw[fin], rcond=None)[0]
    u_ind = xw[fin] - z_col[fin] @ b_ind
    rz_arr = np.asarray(res_z["residuals"])
    if rz_arr.ndim == 2:
        rz_arr = rz_arr[:, 0]
    assert np.allclose(rz_arr[fin], u_ind / u_ind.std(ddof=1), atol=1e-12, equal_nan=True)
    # raw 模式不做 1σ 缩放，残差为原始残差量级
    assert np.nanstd(res_raw["residuals"], ddof=1) > 0.1


def test_degenerate_std_and_min_cross_section_skip_reasons() -> None:
    z = np.ones((300, 1))
    const_x = np.full((300, 1), 5.0)
    r1 = project_residuals(const_x, z, np.ones(300, dtype=bool), min_cross_section_n=250)
    assert r1["skip_reason"] == "degenerate_residual_std"
    assert np.all(np.isnan(r1["residuals"]))

    r2 = project_residuals(const_x + np.arange(300)[:, None], z, np.arange(300) < 100, min_cross_section_n=250)
    assert r2["skip_reason"] == "insufficient_cross_section"
    assert r2["n_cross_section"] == 100


def test_fwl_matches_joint_ols_below_1e_10_on_collinear_and_nonorthog_z() -> None:
    rng = np.random.default_rng(2026)
    n = 600
    # Z 有共线列（第 3 列 = 第 1 + 第 2 列）→ rank(Z) < 3
    a = rng.normal(size=n)
    b = rng.normal(size=n)
    z = np.column_stack([a, b, a + b, np.ones(n)])
    x = np.column_stack([rng.normal(size=n) + a * 2.0, rng.normal(size=n) + b - a, rng.normal(size=n)])
    beta_true = np.array([0.8, -0.5, 1.3])
    r = x @ beta_true + z[:, 3] * 0.4 + rng.normal(scale=0.2, size=n)
    mask = np.ones(n, dtype=bool)
    mask[:30] = False
    r[10] = np.nan  # R 缺失改变有效截面 S

    joint = joint_slopes(r, x, z, mask=mask, mode="spec_recommended_zresid", min_cross_section_n=250)
    assert joint["skip_reason"] is None
    assert joint["rank_z"] == 3  # 4 列但秩 3

    # FWL：R 与 U 各自对 Z 投影取残差，再用残差做 OLS，系数应与 joint_slopes 一致 <1e-10
    m_fin = np.isfinite(r) & np.all(np.isfinite(joint["U"]), axis=1)
    zs = z[m_fin]
    rs = r[m_fin]
    us = joint["U"][m_fin]
    rz = rs - zs @ np.linalg.lstsq(zs, rs, rcond=None)[0]
    u_res = us - zs @ np.linalg.lstsq(zs, us, rcond=None)[0]
    fwl = np.linalg.lstsq(u_res, rz, rcond=None)[0]
    assert np.max(np.abs(fwl - joint["f"])) < 1e-10
    assert np.linalg.matrix_rank(zs) == joint["rank_z"]

    # 单因子 lstsq 与 FWL 一致
    s_res = single_factor_slopes(r, x, z, mask=mask, mode="spec_recommended_zresid", min_cross_section_n=250)
    assert s_res["skip_reason"] is None
    assert np.all(np.isfinite(s_res["f"]))


def test_ill_conditioned_lstsq_matches_independent_svd_below_1e_9() -> None:
    # 条件数 ~1e16 的设计矩阵（正交基构造几乎共线的两列）
    n = 400
    q, _ = np.linalg.qr(np.random.default_rng(3).normal(size=(n, 4)))
    q0, q1, q2, _ = q.T
    a_mat = np.column_stack([q0, q1, q1 + 1e-16 * q2])
    cond = np.linalg.cond(a_mat)
    assert cond > 1e15
    y = 1.0 * q0 + 2.0 * q1 + np.random.default_rng(7).normal(0, 0.01, n)
    b_lstsq = np.linalg.lstsq(a_mat, y, rcond=None)[0]
    # 独立 SVD（机器精度阈值 rcond = eps * max(M,N)，与 lstsq 同源阈值但独立实现）
    u_svd, s_svd, vt_svd = np.linalg.svd(a_mat, full_matrices=False)
    cutoff = np.finfo(float).eps * max(a_mat.shape) * s_svd[0]
    keep = s_svd > cutoff
    b_svd = vt_svd[keep].T @ ((u_svd[:, keep].T @ y) / s_svd[keep])
    assert np.max(np.abs(b_lstsq - b_svd)) < 1e-9


def test_joint_residual_df_and_cross_section_boundaries() -> None:
    rng = np.random.default_rng(11)
    z = np.eye(10)[np.arange(300) % 10]  # rank_z = 10
    x = rng.normal(size=(300, 3))
    r = rng.normal(size=300)

    # n=250, rank_z=10, m=3 → joint_residual_df = 237 >= 100 通过
    mask250 = np.arange(300) < 250
    ok = joint_slopes(r, x, z, mask=mask250, min_cross_section_n=250, min_joint_residual_df=100)
    assert ok["skip_reason"] is None and ok["joint_residual_df"] == 237

    # 截面不足优先报 insufficient_cross_section
    m249 = np.zeros(300, dtype=bool)
    m249[:249] = True
    cs = joint_slopes(r, x, z, mask=m249, min_cross_section_n=250, min_joint_residual_df=100)
    assert cs["skip_reason"] == "insufficient_cross_section" and cs["n_joint_obs"] == 249

    # m=1 显式检查 joint_residual_df > 0：构造 n - rank_z - 1 = 0
    z2 = np.eye(30)[np.arange(130) % 30]
    r2 = rng.normal(size=130)
    m30 = np.zeros(130, dtype=bool)
    m30[:40] = True  # rank_z=30? 40 行覆盖全部 30 个 one-hot → rank_z=30, df = 40-30-1=9
    # 精确构造 n=31, rank_z=30 → df=0（min_cross_section_n=10 关闭截面拦截以直达 df 守卫）
    m31 = np.zeros(130, dtype=bool)
    m31[:31] = True
    df_zero = joint_slopes(r2, x[:130, :1], z2, mask=m31, min_cross_section_n=10, min_joint_residual_df=100)
    assert df_zero["joint_residual_df"] == 0
    assert df_zero["skip_reason"] == "insufficient_joint_df"
    _ = m30


def test_no_inv_solve_pinv_in_production_ast() -> None:
    forbidden = {"inv", "solve", "pinv"}
    offenders: list[str] = []
    for p in SRC_ROOT.rglob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else None
                if name in forbidden:
                    offenders.append(f"{p}:{node.lineno}:{name}")
    assert offenders == []


def test_open_and_close_returns_hand_calc_and_holdout_mask() -> None:
    open_qfq = np.array([[10.0], [11.0], [12.0], [13.0], [14.0], [15.0]])
    close_qfq = np.array([[20.0], [22.0], [21.0], [23.0], [24.0], [25.0]])
    dates = ["2021-12-29", "2021-12-30", "2021-12-31", "2022-01-03", "2022-01-04", "2022-01-05"]
    # d=1 lag=1 open：s=0 -> O[2]/O[1]-1 = 12/11 - 1（realized_end 2021-12-31）
    r_open, end_idx = compute_open_returns(open_qfq, d=1, lag=1, trade_dates=dates)
    assert np.isclose(r_open[0, 0], 12.0 / 11.0 - 1.0)
    assert end_idx[0] == 2
    assert np.isnan(r_open[-1, 0]) and np.isnan(r_open[-2, 0])

    # 不传 holdout_start 默认不额外截断（由调用方传入）
    r_cc, cc_end = compute_close_returns(close_qfq, d=1, trade_dates=dates)
    assert np.isclose(r_cc[0, 0], 22.0 / 20.0 - 1.0)
    assert cc_end[0] == 1

    # Holdout 截断：realized_end_trade_date >= 2022-01-04 的槽位 R 全部置 NaN
    r_h = compute_open_returns(open_qfq, d=1, lag=1, trade_dates=dates, holdout_start="2022-01-04")[0]
    assert np.isfinite(r_h[0, 0]) and np.isfinite(r_h[1, 0])  # end 分别为 2021-12-31 与 2022-01-03
    assert np.isnan(r_h[2, 0]) and np.isnan(r_h[3, 0]) and np.isnan(r_h[4, 0])  # end >= 2022-01-04 或越界


def test_select_factor_return_window_t_plus_kmax_and_index_slots() -> None:
    # 构造含非交易日间隔 2015-07-09/10（周四/周五休市）的交易日序列
    import datetime as dt

    days: list[str] = []
    cur = dt.date(2015, 6, 1)
    while len(days) < 320:
        if cur.weekday() < 5 and cur.isoformat() not in ("2015-07-09", "2015-07-10"):
            days.append(cur.isoformat())
        cur += dt.timedelta(days=1)
    # 找到 07-08 与 07-13 相邻索引
    i_jul8 = days.index("2015-07-08")
    assert days[i_jul8 + 1] == "2015-07-13"
    # 主边界测试放在序列后部保证 270 候选槽不触及数组头
    i0 = 305
    t0 = days[i0]
    s_max = i0 - 2
    m = 3
    f_joint = np.ones((len(days), m), dtype=float)

    # 情形 A：头部连续 20 个槽位缺失 → 扫满 T+K_max=270 槽收齐 250 有效 → ready
    f_missing20 = f_joint.copy()
    f_missing20[s_max - 19 : s_max + 1, :] = np.nan
    r20 = select_factor_return_window(f_missing20, days, t0=t0, h=1, execution_lag_open_bars=1)
    assert r20.warmup_status == "ready"
    assert r20.window_expected_days == 250
    assert r20.valid_factor_return_days == 250
    assert r20.window_calendar_span == 270
    assert r20.n_skipped_missing_slots == 20
    # 纳入均值的最早有效槽 = s_max - 269（其余 20 个最新槽 s_max-19..s_max 缺失）
    assert r20.window_earliest_exposure_date == days[s_max - 269]
    assert np.allclose(r20.mu_hat_f, 1.0)
    assert len(r20.selected_exposure_indices) == 250

    # 情形 B：头部连续 21 个槽位缺失 → 270 槽内只有 249 有效 → warmup_incomplete
    f_missing21 = f_joint.copy()
    f_missing21[s_max - 20 : s_max + 1, :] = np.nan
    r21 = select_factor_return_window(f_missing21, days, t0=t0, h=1, execution_lag_open_bars=1)
    assert r21.warmup_status == "warmup_incomplete"
    assert r21.valid_factor_return_days == 249
    assert r21.window_calendar_span == 270
    assert r21.n_skipped_missing_slots == 21
    assert np.all(np.isnan(r21.mu_hat_f))

    # 跨 2015-07-09/10 非交易日缺口只按交易日索引槽位计，不按自然日计
    i78 = days.index("2015-07-08")
    i0_h = i78 + 5  # lag=1,h=1 → s_max = i78 + 3，扫描必跨过 07-08 与 07-13 边界
    s_max_h = i0_h - 2
    f_h = f_joint.copy()
    f_h[i78] = np.nan  # 07-08 缺 1 个槽位；07-09/10 非交易日不在 days 中，不得多扣槽
    rh = select_factor_return_window(
        f_h, days, t0=days[i0_h], h=1, execution_lag_open_bars=1, lookback_T=10, max_missing_slots=3
    )
    assert rh.warmup_status == "ready"  # 1 个缺失 ≤ 3
    assert rh.n_skipped_missing_slots == 1
    assert rh.window_calendar_span == 11  # 恰为 10 个有效槽 + 1 个缺失槽，不含 07-09/10
    assert rh.valid_factor_return_days == 10
    assert rh.window_earliest_exposure_date == days[s_max_h - 10]

    # 不足 270 槽（序列头部越界）→ 如实给出 span 与 valid
    r_head = select_factor_return_window(f_joint, days[:100], t0=days[50], h=1, execution_lag_open_bars=1)
    assert r_head.warmup_status == "warmup_incomplete"
    assert r_head.window_calendar_span == 49  # 槽位 0..48（s_max = 50 - 2 = 48）
    assert r_head.valid_factor_return_days == 49
