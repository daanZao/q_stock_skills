"""T7 (#469) Step1 截面清洗与行业正交残差投影（Spec #459 §1.1 / §4.5）。

固定口径：
- `step1_neutralization_matrix` 恒为 `"X_industry_39"`（无截距 39 列行业哑变量）；
- `X` 的 `±inf` 先转 `NaN`；截面 `S` 上按模式 winsorize 后投影到 `Z`（`numpy.linalg.lstsq`），
  残差标准差 `< 1e-12` 判退化；
- 全模块禁止使用 `inv` / `solve` / `pinv`（线性代数只走 SVD `lstsq`）。
"""

from __future__ import annotations

from typing import Any

import numpy as np

RESIDUAL_SCALE_MODES: tuple[str, str] = ("spec_recommended_zresid", "report_literal_raw_resid")
STEP1_NEUTRALIZATION_MATRIX = "X_industry_39"
DEGENERATE_STD_EPS = 1e-12


def _check_mode(mode: str) -> None:
    if mode not in RESIDUAL_SCALE_MODES:
        raise ValueError(f"非法 residual_scale_mode: {mode!r}，允许 {RESIDUAL_SCALE_MODES}")


def winsorize_cs(x: np.ndarray, *, mode: str, mean_k: float = 3.0) -> np.ndarray:
    """单截面 1D 清洗：±inf→NaN；`spec_recommended_zresid` 额外按均值 ±3σ（ddof=1）截断。"""
    _check_mode(mode)
    arr = np.asarray(x, dtype=np.float64).copy()
    arr[~np.isfinite(arr)] = np.nan
    if mode == "report_literal_raw_resid":
        return arr
    fin = np.isfinite(arr)
    n = int(fin.sum())
    if n < 2:
        return arr
    vals = arr[fin]
    mu = float(np.mean(vals))
    sd = float(np.std(vals, ddof=1))
    if np.isfinite(sd) and sd > 0.0:
        arr[fin] = np.clip(vals, mu - mean_k * sd, mu + mean_k * sd)
    return arr


def _rank_of(mat: np.ndarray) -> int:
    if mat.size == 0:
        return 0
    s = np.linalg.svd(mat, compute_uv=False)
    if s.size == 0 or s[0] == 0.0:
        return 0
    tol = float(s[0]) * max(mat.shape) * np.finfo(np.float64).eps
    return int(np.sum(s > tol))


def project_residuals(
    X: np.ndarray,
    Z: np.ndarray,
    mask: np.ndarray,
    *,
    mode: str = "spec_recommended_zresid",
    min_cross_section_n: int = 250,
    mean_k: float = 3.0,
) -> dict[str, Any]:
    """在给定截面掩码 `mask` 上把 `X` 投影到 `Z`（行业哑变量，无截距）。

    返回的 `residuals` 与传入 `X` 同形 `(N, m)`（掩码外为 NaN）；zresid 模式按截面残差
    标准差（ddof=1）缩放为 1σ 单位，raw 模式保留原始残差单位。截面不足或任一列残差退化时
    返回全 NaN `residuals` 与非空 `skip_reason`。
    """
    _check_mode(mode)
    x2 = np.asarray(X, dtype=np.float64)
    single_col = x2.ndim == 1
    if single_col:
        x2 = x2[:, None]
    z2 = np.asarray(Z, dtype=np.float64)
    x_clean = np.where(np.isfinite(x2), x2, np.nan)
    m = x2.shape[1]

    base_mask = np.asarray(mask, dtype=bool) & np.all(np.isfinite(x_clean), axis=1) & np.all(np.isfinite(z2), axis=1)
    n_cs = int(base_mask.sum())
    out_shape = x2.shape
    residuals = np.full(out_shape, np.nan, dtype=np.float64)
    raw_residuals = np.full(out_shape, np.nan, dtype=np.float64)
    stds = np.full(m, np.nan, dtype=np.float64)

    z_sub = z2[base_mask]
    rank_z = _rank_of(z_sub)
    if n_cs < min_cross_section_n:
        return {
            "residuals": residuals.reshape(()) if False else (residuals[:, 0] if single_col else residuals),
            "residuals_raw": raw_residuals[:, 0] if single_col else raw_residuals,
            "n_cross_section": n_cs,
            "rank_z": rank_z,
            "std_before_scale": stds,
            "skip_reason": "insufficient_cross_section",
        }

    zt_z_res: list[np.ndarray] = []
    raw_list: list[np.ndarray] = []
    u_list: list[np.ndarray] = []
    for j in range(m):
        xw = winsorize_cs(x_clean[base_mask, j], mode=mode, mean_k=mean_k)
        bz = np.linalg.lstsq(z_sub, xw, rcond=None)[0]
        u_raw = xw - z_sub @ bz
        sd = float(np.std(u_raw, ddof=1)) if n_cs >= 2 else 0.0
        stds[j] = sd
        if not np.isfinite(sd) or sd < DEGENERATE_STD_EPS:
            return {
                "residuals": residuals[:, 0] if single_col else residuals,
                "residuals_raw": raw_residuals[:, 0] if single_col else raw_residuals,
                "n_cross_section": n_cs,
                "rank_z": rank_z,
                "std_before_scale": stds,
                "skip_reason": "degenerate_residual_std",
            }
        raw_list.append(u_raw)
        u_list.append(u_raw / sd if mode == "spec_recommended_zresid" else u_raw)
        zt_z_res.append(u_raw)
    _ = zt_z_res

    u_mat = np.column_stack(u_list)
    raw_mat = np.column_stack(raw_list)
    residuals[base_mask, :] = u_mat
    raw_residuals[base_mask, :] = raw_mat
    return {
        "residuals": residuals[:, 0] if single_col else residuals,
        "residuals_raw": raw_residuals[:, 0] if single_col else raw_residuals,
        "n_cross_section": n_cs,
        "rank_z": rank_z,
        "std_before_scale": stds,
        "skip_reason": None,
    }


def single_factor_slopes(
    R: np.ndarray,
    X: np.ndarray,
    Z: np.ndarray,
    *,
    mask: np.ndarray,
    mode: str = "spec_recommended_zresid",
    min_cross_section_n: int = 250,
) -> dict[str, Any]:
    """单因子 `f_k`：在每个因子各自的截面 `S_{k,t}(d)` 上做 Step1 残差，再回归 `R ~ Z_1 + u_k`。"""
    r1 = np.asarray(R, dtype=np.float64)
    x2 = np.asarray(X, dtype=np.float64)
    z2 = np.asarray(Z, dtype=np.float64)
    m = x2.shape[1]
    f = np.full(m, np.nan, dtype=np.float64)
    u_all = np.full(x2.shape, np.nan, dtype=np.float64)
    n_list = np.zeros(m, dtype=int)
    df_list = np.zeros(m, dtype=int)
    reasons: list[str | None] = [None] * m

    for k in range(m):
        s_mask = np.asarray(mask, dtype=bool) & np.isfinite(r1) & np.isfinite(x2[:, k])
        proj = project_residuals(
            x2[:, k], z2, s_mask, mode=mode, min_cross_section_n=min_cross_section_n
        )
        u = np.asarray(proj["residuals"], dtype=np.float64)
        u_all[:, k] = u
        s_eff = s_mask & np.isfinite(u)
        n_eff = int(s_eff.sum())
        n_list[k] = n_eff
        rank_z = int(proj["rank_z"])
        df = n_eff - rank_z - 1
        df_list[k] = df
        if proj["skip_reason"] is not None:
            reasons[k] = str(proj["skip_reason"])
            continue
        if df <= 0:
            reasons[k] = "insufficient_joint_df"
            continue
        design = np.column_stack([z2[s_eff], u[s_eff]])
        coef = np.linalg.lstsq(design, r1[s_eff], rcond=None)[0]
        f[k] = float(coef[-1])

    overall: str | None = None
    for r in reasons:
        if r is not None:
            overall = r
            break
    return {
        "f": f,
        "U": u_all,
        "n_cross_section": n_list,
        "joint_residual_df": df_list,
        "per_factor_skip_reasons": reasons,
        "skip_reason": overall,
    }


def joint_slopes(
    R: np.ndarray,
    X: np.ndarray,
    Z: np.ndarray,
    *,
    mask: np.ndarray,
    mode: str = "spec_recommended_zresid",
    min_cross_section_n: int = 250,
    min_joint_residual_df: int = 100,
) -> dict[str, Any]:
    """联合 OLS `R ~ Z_1 + U_J`：取 `Z` 之后的系数为 `f^{(J)}`。

    截面定义为 `S^f_{s,J} = mask ∩ finite(R) ∩ ∩_{k∈J} finite(X_k)`；截面掩码与残差在同一
    集合上重算（FWL 一致），`n - rank_z - m` 为联合残差自由度（m=1 要求 >0，m≥2 要求 ≥阈值）。
    """
    r1 = np.asarray(R, dtype=np.float64)
    x2 = np.asarray(X, dtype=np.float64)
    z2 = np.asarray(Z, dtype=np.float64)
    m = int(x2.shape[1])
    s_mask = (
        np.asarray(mask, dtype=bool)
        & np.isfinite(r1)
        & np.all(np.isfinite(np.where(np.isfinite(x2), x2, np.nan)), axis=1)
    )
    n_obs = int(s_mask.sum())
    rank_z = _rank_of(z2[s_mask])
    df = n_obs - rank_z - m

    f_nan = np.full(m, np.nan, dtype=np.float64)
    u_nan = np.full(x2.shape, np.nan, dtype=np.float64)
    if n_obs < min_cross_section_n:
        return {
            "f": f_nan,
            "U": u_nan,
            "n_joint_obs": n_obs,
            "rank_z": rank_z,
            "m_j": m,
            "joint_residual_df": df,
            "skip_reason": "insufficient_cross_section",
        }
    df_ok = (df > 0) if m == 1 else (df >= min_joint_residual_df)
    if not df_ok:
        return {
            "f": f_nan,
            "U": u_nan,
            "n_joint_obs": n_obs,
            "rank_z": rank_z,
            "m_j": m,
            "joint_residual_df": df,
            "skip_reason": "insufficient_joint_df",
        }

    proj = project_residuals(x2, z2, s_mask, mode=mode, min_cross_section_n=min_cross_section_n)
    if proj["skip_reason"] is not None:
        return {
            "f": f_nan,
            "U": u_nan,
            "n_joint_obs": n_obs,
            "rank_z": rank_z,
            "m_j": m,
            "joint_residual_df": df,
            "skip_reason": proj["skip_reason"],
        }
    u = np.asarray(proj["residuals"], dtype=np.float64)
    design = np.column_stack([z2[s_mask], u[s_mask]])
    coef = np.linalg.lstsq(design, r1[s_mask], rcond=None)[0]
    f = np.asarray(coef[z2.shape[1] :], dtype=np.float64)
    return {
        "f": f,
        "U": u,
        "n_joint_obs": n_obs,
        "rank_z": rank_z,
        "m_j": m,
        "joint_residual_df": df,
        "skip_reason": None,
    }


def alpha_exposure_from_residuals(U_signal: np.ndarray, mu_hat_f: np.ndarray) -> np.ndarray:
    """`α̂ = Σ_k μ̂f_k · u_{k,t0}`；仅在所有成分 `u` 与 `μ̂` 有限的标的上有限。"""
    u = np.asarray(U_signal, dtype=np.float64)
    mu = np.asarray(mu_hat_f, dtype=np.float64)
    out = np.full(u.shape[0], np.nan, dtype=np.float64)
    ok = np.isfinite(mu).all() and np.all(np.isfinite(u), axis=1)
    if ok.any():
        out[ok] = u[ok] @ mu
    return out
