"""本地筛选规则注册表与 `local_screen_abs_ir_v1` 纯函数贪心筛选（Spec #459 §4.12 / T5 #467）。

零 IO、零墙钟、零 PG/网络：只依赖注入的 `f_k` 序列与可选的相关/重叠矩阵。
规则参数冻结于 `SELECTION_RULES`，禁止调用方覆盖同名版本阈值。
"""
from __future__ import annotations

import copy
import math
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any

import numpy as np

from .. import constants
from . import contracts

_LOCAL_RULE_PARAMS: dict[str, Any] = contracts.default_local_screen_rule_parameters()

_LOCAL_RULE = MappingProxyType(copy.deepcopy(_LOCAL_RULE_PARAMS))
_EXTERNAL_EXCLUSION_RULE = MappingProxyType(
    {
        "selection_rule_version": "external_input_exclusion_v1",
        "excluded_factor_ids": ("Alpha30",),
        "applies_ir_threshold": False,
        "applies_corr_dedup": False,
        "exclusion_scope": "external_input_readiness_only_alpha30_no_ir_or_xi_filter",
        "manifest_requirements": MappingProxyType(
            {
                "factor_set_id": "report190_no_a30_dev",
                "selection_source": "local_screened",
                "excluded_factors": ("Alpha30",),
                "approval_status_allowed": ("draft", "candidate"),
                "note": "仅因外源输入（FF 构建/闭式 staging）不可用剔除 Alpha30；不做 IR 或相关系数筛选",
            }
        ),
    }
)

SELECTION_RULES: Mapping[str, Mapping[str, Any]] = MappingProxyType(
    {
        "local_screen_abs_ir_v1": _LOCAL_RULE,
        "external_input_exclusion_v1": _EXTERNAL_EXCLUSION_RULE,
    }
)

_FROZEN_OVERRIDABLE_CHECK_KEYS = (
    "ir_threshold_abs",
    "xi",
    "min_pair_overlap_days",
    "horizon_d",
    "return_price_basis",
    "correlation_method",
    "redundancy_rule",
)


def _horizon_entry(f_matrices_by_d: Mapping[Any, Any], d: int) -> Any:
    for key in (d, str(d), f"d{d}"):
        if key in f_matrices_by_d:
            return f_matrices_by_d[key]
    return None


def _factor_num_safe(fid: str, fallback: int) -> int:
    s = str(fid)
    if s.startswith("Alpha") and s[5:].isdigit():
        return int(s[5:])
    return fallback


def _as_2d_for_ids(raw: Any, factor_ids: list[str] | None) -> tuple[np.ndarray, list[str]]:
    """把单 horizon 输入统一为 (T, K) float 矩阵并按 factor_ids 排序对齐。"""
    if isinstance(raw, Mapping):
        ids = list(factor_ids) if factor_ids is not None else sorted(
            (str(k) for k in raw), key=lambda s: _factor_num_safe(s, 10_000)
        )
        cols = []
        for fid in ids:
            if fid not in raw:
                cols.append(np.full(0, np.nan, dtype=float))
            else:
                cols.append(np.asarray(raw[fid], dtype=float).ravel())
        t_len = max((len(c) for c in cols), default=0)
        mat = np.full((t_len, len(ids)), np.nan, dtype=float)
        for j, col in enumerate(cols):
            if len(col):
                mat[: min(len(col), t_len), j] = col[: min(len(col), t_len)]
        return mat, ids

    arr = np.asarray(raw, dtype=float)
    if arr.ndim == 1:
        arr = arr.reshape(-1, 1)
    if arr.ndim != 2:
        raise ValueError("f_matrices_by_d 每个 horizon 必须是二维矩阵或 {factor_id: 序列} 映射")
    if factor_ids is not None:
        k = len(factor_ids)
        if arr.shape[1] == k:
            pass
        elif arr.shape[0] == k and arr.shape[1] != k:
            arr = arr.T
        else:
            raise ValueError(f"f_k 矩阵列数/行数与 factor_ids 长度 {k} 不符: shape={arr.shape}")
        ids = list(factor_ids)
    else:
        if arr.shape[0] < arr.shape[1]:
            arr = arr.T
        ids = [f"Alpha{i + 1}" for i in range(arr.shape[1])]
    return arr.astype(float, copy=False), ids


def _hac_family_one(x: np.ndarray, L: int) -> tuple[float | None, float | None]:
    n = len(x)
    if n < 2:
        return None, None
    mu = float(np.mean(x))
    xc = x - mu
    gamma0 = float(np.dot(xc, xc)) / n
    omega = gamma0
    for j in range(1, L + 1):
        cj = float(np.dot(xc[j:], xc[:-j])) / n
        omega += 2.0 * (1.0 - j / (L + 1)) * cj
    se = math.sqrt(max(omega, 1e-30) / n)
    tval = mu / se
    pval = float(math.erfc(abs(tval) / math.sqrt(2.0)))
    return float(tval), float(min(1.0, max(0.0, pval)))


def _single_factor_stats(f_series: np.ndarray, d: int, slots: np.ndarray) -> dict[str, Any]:
    v = f_series[np.isfinite(f_series)]
    n = len(v)
    dev: dict[str, Any] = {
        "n_eff": n,
        "ir_report": None,
        "ir_std_scale": None,
        "mean_f": None,
        "l_nw": None,
        "t_hac_nw": None,
        "p_hac_nw": None,
        "t_hac_lag_dminus1": None,
        "p_hac_lag_dminus1": None,
        "bh_qvalue_within_d": None,
        "m_test_within_d": 0,
        "bh_qvalue_global": None,
        "m_test_global": 0,
    }
    nonoverlap: dict[str, Any] = {
        "nonoverlap_t_median": None,
        "nonoverlap_t_min": None,
        "nonoverlap_t_max": None,
        "n_phases_valid": 0,
    }
    if n < 2:
        return {"dev": dev, "nonoverlap_dev": nonoverlap, "_p_nw": None}
    mean = float(np.mean(v))
    sd = float(np.std(v, ddof=1))
    if sd <= 1e-15 or not math.isfinite(sd):
        return {"dev": dev, "nonoverlap_dev": nonoverlap, "_p_nw": None}

    g = v / float(d)
    mu_g = float(np.mean(g))
    sd_g = float(np.std(g, ddof=1))
    l_nw = max(d - 1, math.floor(4.0 * (n / 100.0) ** (2.0 / 9.0)))
    t_nw, p_nw = _hac_family_one(g, l_nw)
    t_lag, p_lag = _hac_family_one(g, d - 1)
    ir_report = float(math.sqrt(252.0) * mu_g / sd_g) if sd_g > 1e-15 else None
    dev.update(
        {
            "ir_report": ir_report,
            "ir_std_scale": float(math.sqrt(252.0 / d) * mean / sd),
            "mean_f": mean,
            "l_nw": l_nw,
            "t_hac_nw": t_nw,
            "p_hac_nw": p_nw,
            "t_hac_lag_dminus1": t_lag,
            "p_hac_lag_dminus1": p_lag,
        }
    )

    ts: list[float] = []
    for phase in range(d):
        vals = f_series[slots % d == phase]
        vals = vals[np.isfinite(vals)]
        if len(vals) >= 30:
            s = float(np.std(vals, ddof=1))
            if s > 1e-15:
                ts.append(float(np.mean(vals) / (s / math.sqrt(len(vals)))))
    if ts:
        nonoverlap = {
            "nonoverlap_t_median": float(np.median(ts)),
            "nonoverlap_t_min": float(min(ts)),
            "nonoverlap_t_max": float(max(ts)),
            "n_phases_valid": len(ts),
        }
    return {"dev": dev, "nonoverlap_dev": nonoverlap, "_p_nw": p_nw}


def _bh_qvalues(pairs: Sequence[tuple[int, float | None]], positions: Sequence[int]) -> dict[int, float | None]:
    """对给定位置子集内的非空 p 值做 BH step-up；返回 原始索引 -> q 值。"""
    sub: list[tuple[int, float]] = []
    for i in positions:
        pv = pairs[i][1]
        if pv is not None and math.isfinite(pv):
            sub.append((i, float(pv)))
    out: dict[int, float | None] = {i: None for i in positions}
    m = len(sub)
    if m == 0:
        return out
    sub.sort(key=lambda t: t[1])
    qs = [min(1.0, p * m / (r + 1)) for r, (_, p) in enumerate(sub)]
    for r in range(m - 2, -1, -1):
        qs[r] = min(qs[r], qs[r + 1])
    for r, (idx, _) in enumerate(sub):
        out[idx] = float(qs[r])
    return out


def _unwrap_matrix(obj: Any) -> Any:
    if isinstance(obj, Mapping) and (2 in obj or "2" in obj):
        cand = obj[2] if 2 in obj else obj["2"]
        if isinstance(cand, (Sequence, Mapping, np.ndarray)):
            return cand
    return obj


def _pair_lookup(mat_or_map: Any, i: int, j: int, fi: str, fj: str) -> Any:
    if mat_or_map is None:
        return None
    obj = _unwrap_matrix(mat_or_map)
    if isinstance(obj, np.ndarray):
        return obj[i, j].item()
    if isinstance(obj, Sequence) and not isinstance(obj, (str, bytes)):
        return obj[i][j]
    if isinstance(obj, Mapping):
        for key in (
            (fi, fj), (fj, fi), (i, j), (j, i),
            f"{fi},{fj}", f"{fj},{fi}", f"{i},{j}",
        ):
            if key in obj:
                return obj[key]
    return None


def _compute_pair_stats_from_f2(f2: np.ndarray, slots: np.ndarray) -> tuple[list[list[float | None]], list[list[int]]]:
    n = f2.shape[1]
    t_len = f2.shape[0]
    corr: list[list[float | None]] = [[None] * n for _ in range(n)]
    overlap: list[list[int]] = [[0] * n for _ in range(n)]
    finite_cols = [np.isfinite(f2[:, j]) for j in range(n)]
    all_finite = all(int(m.sum()) == t_len for m in finite_cols)
    if all_finite and n > 1:
        with np.errstate(invalid="ignore", divide="ignore"):
            cm = np.corrcoef(f2, rowvar=False)
        for i in range(n):
            corr[i][i] = 1.0
            overlap[i][i] = t_len
            for j in range(i + 1, n):
                val = float(cm[i, j])
                cval_fast: float | None = val if math.isfinite(val) else None
                corr[i][j] = corr[j][i] = cval_fast
                overlap[i][j] = overlap[j][i] = t_len
        return corr, overlap

    for i in range(n):
        corr[i][i] = 1.0
        overlap[i][i] = int(finite_cols[i].sum())
        for j in range(i + 1, n):
            mask = finite_cols[i] & finite_cols[j]
            nov = int(mask.sum())
            overlap[i][j] = overlap[j][i] = nov
            c_slow: float | None = None
            if nov >= 2:
                a = f2[mask, i]
                b = f2[mask, j]
                sa = float(np.std(a))
                sb = float(np.std(b))
                if sa > 1e-15 and sb > 1e-15:
                    v = float(np.corrcoef(a, b)[0, 1])
                    c_slow = v if math.isfinite(v) else None
            corr[i][j] = corr[j][i] = c_slow
    return corr, overlap


def run_local_screen(
    f_matrices_by_d: Mapping[Any, Any],
    corr_matrices: Any = None,
    overlap_counts: Any = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """按 `local_screen_abs_ir_v1` 执行筛选并返回完整 gate snapshot 字典。

    - `f_matrices_by_d`：`{1: 矩阵, ..., 5: 矩阵}`（矩阵形状 `(T, K)` 或 `{factor_id: 序列}`），
      用于内部独立计算 IR、HAC/Newey-West t/p 与 BH 两族 q 值。
    - `corr_matrices` / `overlap_counts`：可选的显式 Pearson 相关矩阵与重叠天数矩阵（便于确定性
      手算金标注入精确边界如 0.5/0.4999）；为 `None` 时由 `d=2` 的 `f_k` 内部独立计算。
    - `config`：窗口/来源/守卫元数据；禁止传入覆盖冻结阈值的参数。
    """
    cfg: Mapping[str, Any] = config or {}
    rp = contracts.default_local_screen_rule_parameters()
    rule_version = cfg.get("selection_rule_version", rp["selection_rule_version"])
    if rule_version != "local_screen_abs_ir_v1":
        raise ValueError(f"run_local_screen 仅支持 local_screen_abs_ir_v1，收到: {rule_version!r}")
    for key in _FROZEN_OVERRIDABLE_CHECK_KEYS:
        if key in cfg and cfg[key] != rp[key]:
            raise ValueError(f"禁止覆盖 local_screen_abs_ir_v1 冻结参数 {key}={cfg[key]!r}（须 {rp[key]!r}）")
    if "rule_parameters" in cfg and dict(cfg["rule_parameters"]) != rp:
        raise ValueError("禁止用自定义 rule_parameters 覆盖 local_screen_abs_ir_v1 冻结参数")
    if "screening_window" in cfg and cfg["screening_window"] != rp["screening_window"]:
        raise ValueError("local_screen_abs_ir_v1 的筛选窗口固定为 2012-01-04..2017-04-28")

    f2_raw = _horizon_entry(f_matrices_by_d, 2)
    if f2_raw is None:
        raise ValueError("f_matrices_by_d 必须提供 horizon d=2 的 f_k 序列")
    hint_ids = list(cfg["factor_ids"]) if cfg.get("factor_ids") is not None else None
    f2, factor_ids = _as_2d_for_ids(f2_raw, hint_ids)
    k = len(factor_ids)
    if k == 0:
        raise ValueError("factor_ids 不能为空")

    t_len = f2.shape[0]
    slots_raw = cfg.get("grid_slot_indices")
    slots = (
        np.asarray(slots_raw, dtype=int)
        if slots_raw is not None and len(slots_raw) == t_len
        else np.arange(t_len, dtype=int)
    )

    # 逐 horizon 统计 d=2 明细与 d=1..5 的 p_hac_nw（用于族内/全局 BH）
    per_d_stats: dict[int, list[dict[str, Any]]] = {}
    p_within_by_row: list[float | None] = []
    for d in range(1, 6):
        raw_d = _horizon_entry(f_matrices_by_d, d)
        if raw_d is None:
            if d == 2:
                raise ValueError("缺少 d=2 f_k")
            continue
        fd, _ = _as_2d_for_ids(raw_d, factor_ids)
        if fd.shape[1] != k:
            raise ValueError(f"d={d} 的因子列数 {fd.shape[1]} 与 d=2 的 {k} 不一致")
        stats_d: list[dict[str, Any]] = []
        for j in range(k):
            st = _single_factor_stats(fd[:, j], d, slots)
            stats_d.append(st)
        per_d_stats[d] = stats_d
        if d == 2:
            p_within_by_row = [s["_p_nw"] for s in stats_d]

    m_within = sum(1 for p in p_within_by_row if p is not None and math.isfinite(p))
    # 全局 BH 族：把 5 个 horizon 的所有非空 p_hac_nw 放入同一族 (最多 955 个检验)
    flat_p: list[float | None] = []
    flat_owner: list[tuple[int, int]] = []
    for d, stats_d in sorted(per_d_stats.items()):
        for j, st in enumerate(stats_d):
            flat_p.append(st["_p_nw"])
            flat_owner.append((d, j))
    flat_q = _bh_qvalues([(idx, p) for idx, p in enumerate(flat_p)], list(range(len(flat_p))))
    m_global = sum(1 for p in flat_p if p is not None and math.isfinite(p))
    q_global_by_cell: dict[tuple[int, int], float | None] = {}
    for flat_idx, cell in enumerate(flat_owner):
        q_global_by_cell[cell] = flat_q[flat_idx]
    q_within_d2 = _bh_qvalues(
        [(j, p) for j, p in enumerate(p_within_by_row)], list(range(k))
    )

    # 相关矩阵与重叠天数：优先显式给定，否则从 d=2 f_k 独立计算
    if corr_matrices is None and overlap_counts is None:
        corr, overlap = _compute_pair_stats_from_f2(f2, slots)
    else:
        corr_auto, overlap_auto = _compute_pair_stats_from_f2(f2, slots)
        corr = corr_auto
        overlap = overlap_auto
        if corr_matrices is not None:
            for i in range(k):
                for j in range(i, k):
                    v = _pair_lookup(corr_matrices, i, j, factor_ids[i], factor_ids[j])
                    cval: float | None = None
                    if v is not None:
                        fv = float(v)
                        cval = fv if math.isfinite(fv) else None
                    corr[i][j] = corr[j][i] = cval
        if overlap_counts is not None:
            for i in range(k):
                for j in range(i, k):
                    v = _pair_lookup(overlap_counts, i, j, factor_ids[i], factor_ids[j])
                    nov = int(v) if v is not None else overlap_auto[i][j]
                    overlap[i][j] = overlap[j][i] = nov

    min_overlap = int(rp["min_pair_overlap_days"])
    ir_thr = float(rp["ir_threshold_abs"])
    xi = float(rp["xi"])

    def _abs_ir(v: Any) -> float:
        return abs(float(v)) if v is not None else 0.0

    ir_values: list[Any] = [per_d_stats[2][j]["dev"]["ir_report"] for j in range(k)]
    c0_indices = [j for j in range(k) if ir_values[j] is not None and _abs_ir(ir_values[j]) >= ir_thr]
    priority_c0 = sorted(
        c0_indices,
        key=lambda j: (-_abs_ir(ir_values[j]), _factor_num_safe(factor_ids[j], j + 1)),
    )

    selected_idx: list[int] = []
    blockers_by_idx: dict[int, list[str]] = {}
    corr_excluded: set[int] = set()
    for j in priority_c0:
        blocker_idx: list[int] = []
        for s in selected_idx:
            cv = corr[j][s]
            if overlap[j][s] >= min_overlap and cv is not None and abs(cv) >= xi:
                blocker_idx.append(s)
        if blocker_idx:
            corr_excluded.add(j)
            blockers_by_idx[j] = [factor_ids[s] for s in blocker_idx]
        else:
            selected_idx.append(j)

    selected_set = set(selected_idx)
    selected_prio_ids: list[str] = [str(factor_ids[j]) for j in selected_idx]
    selected_canon_ids = sorted(selected_prio_ids, key=lambda s: _factor_num_safe(s, 0))
    prio_rank: dict[str, int] = {fid_s: idx for idx, fid_s in enumerate(selected_prio_ids)}

    max_corr_final: list[float | None] = []
    for i in range(k):
        vals: list[float] = []
        for s in selected_idx:
            cv = corr[i][s]
            if s != i and overlap[i][s] >= min_overlap and cv is not None:
                vals.append(abs(cv))
        max_corr_final.append(float(max(vals)) if vals else None)

    # 初筛通过集 C0 内重叠不足或相关不可定义的无序对计数
    below_overlap_pairs = 0
    for pos_a, i in enumerate(priority_c0):
        for j in priority_c0[pos_a + 1 :]:
            if overlap[i][j] < min_overlap or corr[i][j] is None:
                below_overlap_pairs += 1

    details: list[dict[str, Any]] = []
    for i in range(k):
        st2 = per_d_stats[2][i]
        dev = copy.deepcopy(st2["dev"])
        dev["m_test_within_d"] = m_within
        dev["bh_qvalue_within_d"] = q_within_d2[i]
        dev["m_test_global"] = m_global
        dev["bh_qvalue_global"] = q_global_by_cell.get((2, i))
        if i in selected_set:
            selected = True
            stage = None
            blockers = []
        elif i in corr_excluded:
            selected = False
            stage = "abs_corr_greedy_dedup"
            # 按已选优先级顺序输出阻塞因子（selected_idx 本身即优先级顺序）
            blockers = sorted(blockers_by_idx[i], key=lambda fid_s: prio_rank.get(fid_s, 0))
        else:
            selected = False
            stage = "ir_abs_threshold"
            blockers = []
        details.append(
            {
                "factor_id": factor_ids[i],
                "factor_num": _factor_num_safe(factor_ids[i], i + 1),
                "dev": dev,
                "nonoverlap_dev": copy.deepcopy(st2["nonoverlap_dev"]),
                "selected": selected,
                "exclusion_stage": stage,
                "blocking_factor_ids": blockers,
                "max_abs_corr_with_final_selected": max_corr_final[i],
            }
        )

    guard_raw = cfg.get("holdout_boundary_guard")
    guard_in: Mapping[str, Any] = guard_raw if isinstance(guard_raw, Mapping) else {}
    max_exp = str(guard_in.get("max_exposure_date") or rp["screening_window"]["end"])
    max_realized = str(guard_in.get("max_realized_end_trade_date_used") or max_exp)
    default_source = {
        "panel_full_npz_sha256": "sha256:" + "0" * 64,
        "input_data_version": "sha256:" + "0" * 64,
        "formula_version": constants.FORMULA_VERSION,
        "formula_set_hash": constants.GTJA191_FORMULA_SET_HASH,
        "op_semantics_version": constants.OP_SEMANTICS_VERSION,
        "universe_rule_version": constants.UNIVERSE_RULE_VERSION,
    }
    source_in = cfg.get("source_identity")
    if isinstance(source_in, Mapping):
        for sk in default_source:
            if source_in.get(sk) is not None:
                default_source[sk] = source_in[sk]

    osv_in = cfg.get("selection_out_of_sample_validation")
    osv: dict[str, Any] = {
        "window": copy.deepcopy(constants.SELECTION_WINDOW),
        "n_selected_factors": len(selected_idx),
    }
    if isinstance(osv_in, Mapping):
        osv.update(copy.deepcopy(dict(osv_in)))
    osv["window"] = dict(osv["window"])
    osv["n_selected_factors"] = len(selected_idx)

    return {
        "schema_version": "local_screen_abs_ir_gate_snapshot/v1",
        "rule_parameters": rp,
        "source_identity": default_source,
        "screening_window": dict(rp["screening_window"]),
        "evaluated_window": dict(rp["screening_window"]),
        "excluded_holdout": True,
        "holdout_boundary_guard": {
            "holdout_start": constants.HOLDOUT_START,
            "max_exposure_date": max_exp,
            "max_realized_end_trade_date_used": max_realized,
        },
        "counts": {
            "total_factors": k,
            "pre_filter_ir_pass": len(c0_indices),
            "excluded_by_ir_threshold": k - len(c0_indices),
            "excluded_by_corr_dedup": len(corr_excluded),
            "selected": len(selected_idx),
            "pairs_below_min_overlap_120": below_overlap_pairs,
        },
        "selected_factor_ids_by_ir_priority": selected_prio_ids,
        "selected_factor_ids_canonical": selected_canon_ids,
        "selection_out_of_sample_validation": osv,
        "per_factor_detail": details,
    }


def build_selection_manifest_fields(
    gate_snapshot: Mapping[str, Any],
    *,
    exclusion_reason: str,
    evaluated_metrics_note: str | None = None,
) -> dict[str, Any]:
    """由 gate snapshot 生成 Manifest `factor_ids` / `excluded_factors` / `selection` 字段（不触碰默认指针）。"""
    selected = sorted(gate_snapshot["selected_factor_ids_canonical"], key=lambda s: int(s[5:]))
    excluded = sorted(
        [r["factor_id"] for r in gate_snapshot["per_factor_detail"] if not r["selected"]],
        key=lambda s: int(s[5:]),
    )
    return {
        "factor_ids": selected,
        "excluded_factors": excluded,
        "exclusion_reason": exclusion_reason if excluded else None,
        "selection": {
            "selection_source": "local_screened",
            "screening_window": dict(gate_snapshot["screening_window"]),
            "random_seed": None,
            "selection_rule_version": "local_screen_abs_ir_v1",
            "evaluated_metrics_note": evaluated_metrics_note
            or f"local_screen_abs_ir_v1 初筛+贪心去重入选 {len(selected)} 只，剔除 {len(excluded)} 只；详见 gate snapshot",
        },
    }
