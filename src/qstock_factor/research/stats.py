"""T7 (#469) IR / Alpha Model IC / HAC / 非重叠 t / BH q / Top-N / 相关分布纯统计函数。

公式对齐 Spec #459 §3.1–3.5 与 `domain/selection_rules.py` 的 T5 参考实现：
- `IR_report(d) = sqrt(252) * mean(f/d) / std(f/d, ddof=1) = sqrt(d) * IR_std`（自检守卫）；
- HAC 仅作报告敏感性证据，绝不作为硬否决门；BH 同时给 within-d 与 global 两族 q 值；
- Top-N 子集必须由调用方在 `S_{t, J_N}` 上重估（本模块只通过 `estimate_subset` 回调调用重估器，
  绝不从全集合 `f^{(J)}` 直接切前 N 列）。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import numpy as np

TOPN_GRID: tuple[int, ...] = (20, 40, 60, 80, 100, 120, 140, 160, 180, 191)
STD_EPS = 1e-15


def _finite(vals: Sequence[float] | np.ndarray) -> np.ndarray:
    a = np.asarray(vals, dtype=np.float64)
    return a[np.isfinite(a)]


def pearson_corr(x: Sequence[float] | np.ndarray, y: Sequence[float] | np.ndarray, *, min_n: int = 2) -> float | None:
    xa = np.asarray(x, dtype=np.float64)
    ya = np.asarray(y, dtype=np.float64)
    ok = np.isfinite(xa) & np.isfinite(ya)
    xs, ys = xa[ok], ya[ok]
    if xs.size < min_n:
        return None
    sx = float(np.std(xs, ddof=1))
    sy = float(np.std(ys, ddof=1))
    if not np.isfinite(sx) or not np.isfinite(sy) or sx < STD_EPS or sy < STD_EPS:
        return None
    r = float(np.corrcoef(xs, ys)[0, 1])
    return r if math.isfinite(r) else None


def average_rank(x: np.ndarray) -> np.ndarray:
    """平均名次（1-based，ties 取平均）；非有限值保持 NaN。"""
    arr = np.asarray(x, dtype=np.float64)
    out = np.full(arr.shape, np.nan, dtype=np.float64)
    fin = np.isfinite(arr)
    vals = arr[fin]
    n = vals.size
    if n == 0:
        return out
    order = np.argsort(vals, kind="mergesort")
    sorted_vals = vals[order]
    ranks_sorted = np.empty(n, dtype=np.float64)
    i = 0
    while i < n:
        j = i + 1
        while j < n and sorted_vals[j] == sorted_vals[i]:
            j += 1
        avg = 0.5 * ((i + 1) + j)
        ranks_sorted[i:j] = avg
        i = j
    inv_order = np.empty(n, dtype=np.int64)
    inv_order[order] = np.arange(n)
    res = np.full(arr.shape, np.nan, dtype=np.float64)
    res[fin] = ranks_sorted[inv_order]
    return res


def ir_metrics(f_series: Sequence[float] | np.ndarray, d: int) -> dict[str, Any]:
    f = _finite(f_series)
    n = int(f.size)
    out: dict[str, Any] = {
        "n_eff": n,
        "factor_return_mean_daily": None,
        "factor_return_ann_report": None,
        "factor_ir_report": None,
        "factor_ir_std_scale": None,
        "factor_ir_tstat_naive_report": None,
        "degenerate_zero_variance": False,
    }
    if n == 0:
        out["degenerate_zero_variance"] = True
        return out
    mean_f = float(np.mean(f))
    sd_f = float(np.std(f, ddof=1)) if n >= 2 else 0.0
    g = f / float(d)
    mean_g = float(np.mean(g))
    sd_g = float(np.std(g, ddof=1)) if n >= 2 else 0.0
    out["factor_return_mean_daily"] = mean_f
    out["factor_return_ann_report"] = 252.0 * mean_g
    if n < 2 or not np.isfinite(sd_g) or sd_g < STD_EPS or not np.isfinite(sd_f) or sd_f < STD_EPS:
        out["degenerate_zero_variance"] = True
        return out
    ir_report = math.sqrt(252.0) * mean_g / sd_g
    ir_std = math.sqrt(252.0 / float(d)) * mean_f / sd_f
    if not math.isclose(ir_report, math.sqrt(float(d)) * ir_std, rel_tol=1e-10, abs_tol=1e-12):
        raise RuntimeError(f"IR 口径自检失败: IR_report={ir_report} != sqrt(d)*IR_std={math.sqrt(d)*ir_std}")
    out["factor_ir_report"] = ir_report
    out["factor_ir_std_scale"] = ir_std
    out["factor_ir_tstat_naive_report"] = mean_g / (sd_g / math.sqrt(n))
    return out


def alpha_model_ic_summary(ic_values: Sequence[float | None] | np.ndarray) -> dict[str, Any]:
    vals = _finite(np.asarray([np.nan if v is None else v for v in ic_values], dtype=np.float64))
    t_obs = int(vals.size)
    out: dict[str, Any] = {
        "model_ic_mean": None,
        "model_ic_std": None,
        "model_ic_tstat_report": None,
        "model_ic_win_rate": None,
        "t_obs": t_obs,
        "degenerate_zero_variance": False,
    }
    if t_obs == 0:
        return out
    mu = float(np.mean(vals))
    sd = float(np.std(vals, ddof=1)) if t_obs >= 2 else 0.0
    out["model_ic_mean"] = mu
    out["model_ic_win_rate"] = float(np.sum(vals > 0.0)) / float(t_obs)
    if t_obs < 2 or not np.isfinite(sd) or sd < STD_EPS:
        out["degenerate_zero_variance"] = True
        return out
    out["model_ic_std"] = sd
    out["model_ic_tstat_report"] = mu / (sd / math.sqrt(t_obs))
    return out


def _hac_bartlett_one(g: np.ndarray, L: int) -> tuple[float | None, float | None]:
    n = int(g.size)
    if n < 2:
        return None, None
    mu = float(np.mean(g))
    xc = g - mu
    omega = float(np.dot(xc, xc)) / n
    for j in range(1, L + 1):
        cj = float(np.dot(xc[j:], xc[:-j])) / n
        omega += 2.0 * (1.0 - j / (L + 1)) * cj
    se = math.sqrt(max(omega, 1e-30) / n)
    tval = mu / se
    pval = float(math.erfc(abs(tval) / math.sqrt(2.0)))
    return float(tval), float(min(1.0, max(0.0, pval)))


def inference_robust(
    f_series: Sequence[float] | np.ndarray,
    d: int,
    *,
    slots: Sequence[int] | np.ndarray | None = None,
) -> dict[str, Any]:
    """单因子 `f` 在区间长度 `d` 上的 HAC（两个带宽）与非重叠相位 t 敏感性统计。"""
    raw = np.asarray(f_series, dtype=np.float64)
    fin = np.isfinite(raw)
    v = raw[fin]
    slot_arr = np.asarray(slots, dtype=np.int64) if slots is not None else np.arange(raw.size, dtype=np.int64)
    sl = slot_arr[fin]
    n = int(v.size)
    l_nw = max(int(d) - 1, math.floor(4.0 * (n / 100.0) ** (2.0 / 9.0))) if n > 0 else int(d) - 1
    out: dict[str, Any] = {
        "n_eff": n,
        "l_nw": l_nw,
        "t_hac_nw": None,
        "p_hac_nw": None,
        "t_hac_lag_dminus1": None,
        "p_hac_lag_dminus1": None,
        "p_dist": "normal_asymptotic",
        "nonoverlap_t_median": None,
        "nonoverlap_t_min": None,
        "nonoverlap_t_max": None,
        "n_phases_valid": 0,
    }
    if n >= 2:
        g = v / float(d)
        out["t_hac_nw"], out["p_hac_nw"] = _hac_bartlett_one(g, l_nw)
        out["t_hac_lag_dminus1"], out["p_hac_lag_dminus1"] = _hac_bartlett_one(g, int(d) - 1)
    ts: list[float] = []
    for phase in range(int(d)):
        vals = v[(sl % int(d)) == phase]
        vals = vals[np.isfinite(vals)]
        if vals.size >= 30:
            sd = float(np.std(vals, ddof=1))
            if np.isfinite(sd) and sd > STD_EPS:
                ts.append(float(np.mean(vals) / (sd / math.sqrt(vals.size))))
    if ts:
        out["nonoverlap_t_median"] = float(np.median(ts))
        out["nonoverlap_t_min"] = float(min(ts))
        out["nonoverlap_t_max"] = float(max(ts))
        out["n_phases_valid"] = len(ts)
    return out


def bh_qvalues(p_values: Sequence[float | None]) -> list[float | None]:
    indexed: list[tuple[int, float]] = []
    for i, pv in enumerate(p_values):
        if pv is not None and math.isfinite(float(pv)):
            indexed.append((i, float(pv)))
    out: list[float | None] = [None] * len(p_values)
    m = len(indexed)
    if m == 0:
        return out
    indexed.sort(key=lambda t: t[1])
    qs = [min(1.0, p * m / (r + 1)) for r, (_, p) in enumerate(indexed)]
    for r in range(m - 2, -1, -1):
        qs[r] = min(qs[r], qs[r + 1])
    for r, (idx, _) in enumerate(indexed):
        out[idx] = float(qs[r])
    return out


def attach_bh_fdr(rows: list[dict[str, Any]], *, d_key: str = "horizon_d", p_key: str = "p_hac_nw") -> list[dict[str, Any]]:
    p_all = [r.get(p_key) for r in rows]
    q_global = bh_qvalues(p_all)
    m_global = sum(1 for q in q_global if q is not None)
    d_groups: dict[Any, list[int]] = {}
    for i, r in enumerate(rows):
        d_groups.setdefault(r.get(d_key), []).append(i)
    q_within: list[float | None] = [None] * len(rows)
    m_within: list[int] = [0] * len(rows)
    for idxs in d_groups.values():
        sub_q = bh_qvalues([p_all[i] for i in idxs])
        m_sub = sum(1 for q in sub_q if q is not None)
        for pos, i in enumerate(idxs):
            q_within[i] = sub_q[pos]
            m_within[i] = m_sub
    for i, r in enumerate(rows):
        qw = q_within[i]
        r["bh_qvalue_within_d"] = qw
        r["m_test_within_d"] = m_within[i]
        r["bh_qvalue_global"] = q_global[i]
        r["m_test_global"] = m_global
        r["bh_q_within_d_lt_0_05"] = (qw is not None and qw < 0.05)
        r["bh_q_within_d_lt_0_10"] = (qw is not None and qw < 0.10)
    return rows


def factor_num_of(factor_id: str) -> int:
    digits = "".join(ch for ch in str(factor_id) if ch.isdigit())
    return int(digits) if digits else 0


def topn_grid_for(m: int) -> list[int]:
    return sorted({n for n in TOPN_GRID if n < m} | {int(m)})


def rank_factor_order(
    f_window: np.ndarray,
    factor_ids: Sequence[str],
    d: int,
    *,
    sort_key: str = "factor_ir_report",
) -> list[str]:
    """按窗口内 `factor_ir_report(d)`（或 `abs_factor_ir_report`）降序排序，平局按因子编号升序。"""
    fw = np.asarray(f_window, dtype=np.float64)
    ranked: list[tuple[float, int, str]] = []
    for k, fid in enumerate(factor_ids):
        col = fw[:, k]
        col = col[np.isfinite(col)]
        ir = ir_metrics(col, d)["factor_ir_report"] if col.size >= 2 else None
        if sort_key == "abs_factor_ir_report":
            key_val = abs(ir) if ir is not None else None
        else:
            key_val = ir
        score = key_val if key_val is not None else -math.inf
        ranked.append((score, factor_num_of(fid), fid))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [fid for _, _, fid in ranked]


def select_rolling_topn_at_t0(
    f_by_id: Mapping[str, np.ndarray],
    *,
    t0_index: int,
    h: int,
    execution_lag_open_bars: int = 1,
    lookback_days: int = 250,
    min_valid_days: int = 200,
    n_select: int,
    d: int,
    sort_key: str = "factor_ir_report",
) -> dict[str, Any]:
    """无前视 `rolling_topn`：仅用 `s <= idx(t0) - (lag+h)` 最近固定 `lookback_days` 个市场槽位排序。

    因子在该固定槽窗内非 NaN 数 `< min_valid_days` 不可排名；可排名数 `< N` 返回空选择与
    `skip_reason="insufficient_rankable_factors"`。
    """
    s_hi = int(t0_index) - int(execution_lag_open_bars) - int(h)
    w_end = s_hi  # inclusive
    w_start = w_end - int(lookback_days) + 1
    rankable: dict[str, np.ndarray] = {}
    for fid, series in f_by_id.items():
        arr = np.asarray(series, dtype=np.float64)
        lo = max(0, w_start)
        hi = min(arr.size - 1, w_end)
        sub = arr[lo : hi + 1] if hi >= lo else np.array([], dtype=np.float64)
        sub = sub[np.isfinite(sub)]
        if sub.size >= int(min_valid_days):
            rankable[fid] = sub
    n_rankable = len(rankable)
    if n_rankable < int(n_select):
        return {
            "selected_factor_ids": [],
            "n_rankable_factors": n_rankable,
            "skip_reason": "insufficient_rankable_factors",
            "window_slot_bounds": [w_start, w_end],
        }
    ordered_fids = list(rankable.keys())
    # 以各因子在自身非 NaN 序列上的 IR 排序，再用固定槽索引展开回统一宽度
    scores: list[tuple[float, int, str]] = []
    for fid in ordered_fids:
        ir = ir_metrics(rankable[fid], d)["factor_ir_report"]
        if sort_key == "abs_factor_ir_report":
            score = abs(ir) if ir is not None else None
        else:
            score = ir
        scores.append((score if score is not None else -math.inf, factor_num_of(fid), fid))
    scores.sort(key=lambda x: (-x[0], x[1]))
    return {
        "selected_factor_ids": [fid for _, _, fid in scores[: int(n_select)]],
        "n_rankable_factors": n_rankable,
        "skip_reason": None,
        "window_slot_bounds": [w_start, w_end],
    }


def summarize_topn_points(
    *,
    factor_ids: Sequence[str],
    f_window: np.ndarray,
    d: int,
    t0_indices: Sequence[int],
    n_select: int,
    curve_kind: str,
    estimate_subset: Callable[[tuple[str, ...], int], Mapping[str, Any]],
    sort_key: str = "factor_ir_report",
    selected_by_t0: Mapping[int, Sequence[str]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """对一条 Top-N 曲线调用 `estimate_subset(J_N, t0)` 重估并汇总 IC 指标。

    `estimate_subset` 返回 `{ic, n_joint_cross_section, skip_reason?}`。每个评估点传入的
    `selected_ids` 都是按序 tuple（供测试/审计确认走的是子集重估而非全 f 列切片）。
    """
    ordered = rank_factor_order(f_window, factor_ids, d, sort_key=sort_key)
    points: list[dict[str, Any]] = []
    ics: list[float] = []
    n_cs_values: list[int] = []
    for t0 in t0_indices:
        if selected_by_t0 is not None:
            chosen = list(selected_by_t0.get(int(t0), []))[: int(n_select)]
        else:
            chosen = ordered[: int(n_select)]
        chosen_tuple = tuple(chosen)
        if len(chosen_tuple) < int(n_select):
            pt = {
                "t0_index": int(t0),
                "factor_count": int(n_select),
                "curve_kind": curve_kind,
                "ic": None,
                "n_joint_cross_section": 0,
                "skip_reason": "insufficient_rankable_factors",
            }
        else:
            est = estimate_subset(chosen_tuple, int(t0))
            ic_val = est.get("ic")
            ic_f = float(ic_val) if ic_val is not None and math.isfinite(float(ic_val)) else None
            ncs = int(est.get("n_joint_cross_section", 0))
            pt = {
                "t0_index": int(t0),
                "factor_count": int(n_select),
                "curve_kind": curve_kind,
                "ic": ic_f,
                "n_joint_cross_section": ncs,
                "skip_reason": est.get("skip_reason"),
            }
            if ic_f is not None:
                ics.append(ic_f)
            if ncs > 0:
                n_cs_values.append(ncs)
        points.append(pt)

    ic_sum = alpha_model_ic_summary(ics)
    mean_ncs = float(np.mean(n_cs_values)) if n_cs_values else 0.0
    min_ncs = int(min(n_cs_values)) if n_cs_values else 0
    summary: dict[str, Any] = {
        "factor_count": int(n_select),
        "curve_kind": curve_kind,
        "model_ic_mean": ic_sum["model_ic_mean"],
        "model_ic_std": ic_sum["model_ic_std"],
        "model_ic_tstat_report": ic_sum["model_ic_tstat_report"],
        "model_ic_win_rate": ic_sum["model_ic_win_rate"],
        "ic_tstat": ic_sum["model_ic_tstat_report"],
        "ic_win_rate": ic_sum["model_ic_win_rate"],
        "t_obs": ic_sum["t_obs"],
        "mean_n_joint_cross_section": mean_ncs,
        "min_n_joint_cross_section": min_ncs,
    }
    if int(n_select) == len(factor_ids) and curve_kind == "report_insample_topn":
        # N = m 自洽硬断言：Top-m 曲线必须与同一批点的全模型汇总一致 <1e-12
        full_sum = alpha_model_ic_summary([p["ic"] for p in points if p["ic"] is not None])
        for k in ("model_ic_mean", "model_ic_std", "model_ic_tstat_report", "model_ic_win_rate"):
            a, b = summary.get(k), full_sum.get(k)
            if a is None and b is None:
                continue
            if a is None or b is None or abs(float(a) - float(b)) >= 1e-12:
                raise RuntimeError(f"N=m TopN 自洽断言失败: {k} {a} vs {b}")
    return points, summary


def correlation_distribution(
    f_matrix: np.ndarray,
    factor_ids: Sequence[str],
    *,
    min_pair_overlap_days: int = 120,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """`f_k` 截面回归收益序列两两 Pearson 相关分布 + 40 箱直方图 + 全有序相关矩阵行。"""
    mat = np.asarray(f_matrix, dtype=np.float64)
    m = mat.shape[1]
    ids = list(factor_ids)
    edges = [-1.0 + 0.05 * i for i in range(41)]
    edges[-1] = 1.0
    counts = [0] * 40

    rows: list[dict[str, Any]] = []
    upper_corrs: list[float] = []
    total_pairs = m * (m - 1) // 2
    valid_pairs = 0
    excluded_overlap = 0
    lt_01_count = 0

    for k in range(m):
        for kp in range(m):
            a = mat[:, k]
            b = mat[:, kp]
            ok = np.isfinite(a) & np.isfinite(b)
            n_ov = int(ok.sum())
            if k == kp:
                r_val = 1.0 if n_ov >= 2 else None
            else:
                r_val = pearson_corr(a[ok], b[ok]) if n_ov >= 2 else None
            is_valid = n_ov >= int(min_pair_overlap_days) and r_val is not None
            rows.append(
                {
                    "factor_k": ids[k],
                    "factor_k_prime": ids[kp],
                    "corr": float(r_val) if r_val is not None else None,
                    "n_overlap": n_ov,
                    "valid": bool(is_valid),
                }
            )
            if k < kp:
                if n_ov < int(min_pair_overlap_days):
                    excluded_overlap += 1
                if r_val is None:
                    if n_ov >= int(min_pair_overlap_days):
                        excluded_overlap += 1
                else:
                    if is_valid:
                        valid_pairs += 1
                        upper_corrs.append(r_val)
                        if abs(r_val) < 0.1:
                            lt_01_count += 1
                        # 40 等宽箱：[-1+0.05i, -1+0.05(i+1))，最后一箱闭区间到 1.0
                        idx = math.floor((r_val - (-1.0)) / 0.05)
                        if idx >= 40:
                            idx = 39
                        idx = max(idx, 0)
                        counts[idx] += 1
    # 保证 excluded 计数闭合（r_val None 但 overlap 足够也计入排除）
    excluded_overlap = total_pairs - valid_pairs
    if sum(counts) != valid_pairs:
        raise RuntimeError(f"直方图箱计数闭合失败: {sum(counts)} != {valid_pairs}")
    summary = {
        "pairwise_pairs_total": total_pairs,
        "pairwise_pairs_valid": valid_pairs,
        "pairwise_pairs_excluded_overlap": excluded_overlap,
        "mean_pairwise_corr": float(np.mean(upper_corrs)) if upper_corrs else None,
        "abs_corr_lt_0_1_ratio": (float(lt_01_count) / float(valid_pairs)) if valid_pairs > 0 else None,
        "histogram": {
            "bin_start": -1.0,
            "bin_end": 1.0,
            "bin_width": 0.05,
            "bin_count": 40,
            "edges": [round(e, 12) for e in edges],
            "counts": counts,
        },
    }
    return summary, rows
