"""中证500 基准权重向量 `b`（L1–L4 降级链）、`b_ind`/`d_S` 聚合、跟踪偏离诊断与不可变物化。

口径权威：Spec 03 §5.2.1–5.2.2 与 #468 验收。
- 主源 Tushare `index_weight` `000905.SH`（仅当该代码全表无数据/报错时回退 `399905.SZ` 并记录，不混用），
  `weight` 为百分数（`%`），归一后 `Σ b = 1`；严格 `m < t`（月末文件当日晚间发布不确定性规避）。
- 合格月末锚：在 A 股交易日历上是当月最后交易日、成分行数 `>= 475`、`|sum_w_pct - 100| <= 0.5`；
  非月末异常日期行不自动认作月末锚并记审计告警。
- L1 `index_weight_drift` → L2 `stale_anchor_drift`（当期预期月末锚缺失/异常时沿用旧合格锚，自然日差 `<=45` 允许，`>45` 即 46 天起进 L3）
  → L3 `constituent_proxy_weight`（PIT 成分快照 `<=t`，`circ_mv` 缺失 `<=5%` 剔缺失归一，`>5%` 退 `total_mv`，再缺退 PIT 成分内等权；
  缺失占比超 5% 且 `total_mv` 有效覆盖 `<0.5` 视为完全失真进 L4）
  → L4 `benchmark_constraints_unavailable`（fail closed：不产 NaN 向量，绝不拿当前成分回填或用全 Universe 等权/市值权冒充）。
- `b` 定义在完整中证500 成分向量上（含 ST 与停牌股），绝不重归一到非 ST 候选 `U_t`；
  LP 行业约束带只用前 38 个经济行业列（`UNKNOWN` 不进带，仅出 `benchmark_unknown_weight` / `portfolio_unknown_weight` 诊断）。
- 业绩超额与 IR 的基准收益始终取 `000905` 指数点位收益（价格指数披露），不用近似 `b` 组合收益替代。
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from qstock_factor import constants as C
from qstock_factor.domain.universe import bare_stock_code
from qstock_factor.errors import FactorCliError
from qstock_factor.risk.data import RiskMarketData, norm_index_code
from qstock_factor.risk.financials import to_iso_date
from qstock_factor.store.runs import resolve_store_root, sha256_file, write_json_atomic

MODE_L1 = "index_weight_drift"
MODE_L2 = "stale_anchor_drift"
MODE_L3 = "constituent_proxy_weight"
MODE_L4 = "benchmark_constraints_unavailable"
BENCHMARK_MODES: tuple[str, ...] = (MODE_L1, MODE_L2, MODE_L3, MODE_L4)
PROXY_WEIGHT_DISCLOSURE = "代理权重 ≠ 中证自由流通调整市值权重"
BENCH_WEIGHTS_SCHEMA = "benchmark_weights_manifest/v1"

ANCHOR_PARAMS_DEFAULTS: dict[str, Any] = {
    "primary_index_code": "000905.SH",
    "fallback_index_code": "399905.SZ",
    "min_anchor_rows": 475,
    "weight_sum_tolerance_pp": 0.5,
    "stale_max_natural_days": 45,
    "circ_mv_max_missing_share": 0.05,
    "min_effective_coverage": 0.5,
    "expected_constituents": 500,
    "min_constituent_list_share": 0.5,
    "rf_unit": "weight_percent_of_index_weights_divided_by_100",
}

B_A_DISCLOSURE = (
    "B-a 月内调样方案：不解析中证调样公告 PDF 改月内成分，6月/12月定期调样生效后至下一月末锚日期之间"
    "接受最长约 1 个月成分名单近似滞后"
)


def _safe_iso(v: Any) -> str | None:
    try:
        return to_iso_date(v)
    except (ValueError, TypeError):
        return None


def _safe_bare(v: Any) -> str | None:
    try:
        return bare_stock_code(str(v))
    except (ValueError, TypeError):
        return None


def lp_industry_band_keys() -> list[str]:
    """LP 行业约束带的 38 个经济行业键（`UNKNOWN` 不进 LP 带，仅作回归完整组与诊断）。"""
    codes = list(C.INDUSTRY_39)
    return [c for c in codes if c != "UNKNOWN"]


def compute_b_ind(
    b: np.ndarray, x_industry: np.ndarray
) -> tuple[np.ndarray, float]:
    """`b_ind = X_ind' b`（`b` 与 `x_industry` 在同一完整成分定义域对齐，含 ST/停牌，绝不缩到 U_t）。

    返回 `(b_ind (39,) 按 C.INDUSTRY_39 顺序, benchmark_unknown_weight)`。
    """
    xi = np.asarray(x_industry, dtype=np.float64)
    bv = np.asarray(b, dtype=np.float64)
    if xi.ndim != 2 or xi.shape[1] != len(C.INDUSTRY_39) or xi.shape[0] != bv.shape[0]:
        raise FactorCliError(
            "invalid_arguments",
            f"b_ind 维度不匹配: b={bv.shape}, X_ind={xi.shape}（期望 (N,) 与 (N,39)）",
        )
    b_ind = xi.T @ bv
    unk_idx = list(C.INDUSTRY_39).index("UNKNOWN")
    return b_ind, float(b_ind[unk_idx])


def compute_portfolio_industry_diagnostics(
    portfolio_w: np.ndarray, x_industry: np.ndarray
) -> dict[str, float]:
    """组合行业权重诊断：含 `portfolio_unknown_weight`（LP 变量不含 UNKNOWN 列，诊断单列计算）。"""
    xi = np.asarray(x_industry, dtype=np.float64)
    w = np.asarray(portfolio_w, dtype=np.float64)
    wi = xi.T @ w
    unk_idx = list(C.INDUSTRY_39).index("UNKNOWN")
    return {
        "portfolio_unknown_weight": float(wi[unk_idx]),
        "portfolio_lp_band_weight_sum": float(np.sum(np.delete(wi, unk_idx))),
    }


def compute_d_s(b: np.ndarray, x_style: np.ndarray) -> np.ndarray:
    """基准风格暴露 `d_S = X_style' b`（在完整成分定义域上计算，调用方传入未填 0 掩码已处理的 X_style）。"""
    xs = np.asarray(x_style, dtype=np.float64)
    bv = np.asarray(b, dtype=np.float64)
    if xs.ndim != 2 or xs.shape[0] != bv.shape[0]:
        raise FactorCliError("invalid_arguments", f"d_S 维度不匹配: b={bv.shape}, X_style={xs.shape}")
    return xs.T @ bv


def resolve_unavailable_benchmark_action(
    run_mode: str, prev_weights: Sequence[float] | np.ndarray | None = None
) -> dict[str, Any]:
    """#408 应用层 L4 行为契约：signal 模式抛 `FactorCliError`（CLI 映射 exit 1），backtest 保持原仓。"""
    if run_mode == "signal":
        raise FactorCliError("benchmark_constraints_unavailable", "L4：无可用中证500 PIT 成分或有效成分覆盖失真，禁止伪权重")
    if run_mode == "backtest":
        return {
            "action": "benchmark_unavailable_hold_prev",
            "benchmark_weight_mode": MODE_L4,
            "benchmark_return_source": "index_daily_000905_close_return",
            "weights": list(prev_weights) if prev_weights is not None else None,
        }
    raise FactorCliError("invalid_arguments", f"未知 run_mode: {run_mode!r}")


# ---------------------------------------------------------------------------
# 内部数据准备
# ---------------------------------------------------------------------------


def _prepare_index_weight_rows(
    raw: Any,
) -> tuple[dict[tuple[str, str], dict[str, float]], list[str]]:
    """规范化 `index_weight` → `{(idx6, iso_date): {code: weight_pct}}`。"""
    if raw is None:
        return {}, []
    if isinstance(raw, pl.DataFrame):
        rows = raw.to_dicts()
    elif hasattr(raw, "to_dict"):
        rows = raw.to_dict("records")
    else:
        rows = list(raw)
    out: dict[tuple[str, str], dict[str, float]] = {}
    bad_dates: list[str] = []
    for r in rows:
        if not isinstance(r, Mapping):
            continue
        ic_raw = r.get("index_code", r.get("ts_code"))
        d_raw = r.get("trade_date", r.get("date"))
        sc_raw = r.get("stock_code", r.get("con_code", r.get("code")))
        w_raw = r.get("weight")
        if ic_raw is None or d_raw is None or sc_raw is None:
            continue
        d_iso = _safe_iso(d_raw)
        if d_iso is None:
            bad_dates.append(str(d_raw))
            continue
        ic = norm_index_code(str(ic_raw))
        sc = _safe_bare(sc_raw)
        if sc is None:
            continue
        try:
            w = float(w_raw) if w_raw is not None else math.nan
        except (TypeError, ValueError):
            w = math.nan
        slot = out.setdefault((ic, d_iso), {})
        prev = slot.get(sc, 0.0)
        slot[sc] = (prev if math.isfinite(prev) else 0.0) + (w if math.isfinite(w) else 0.0)
    return out, bad_dates


def _prepare_constituent_snapshots(
    raw: Any, *, default_source_label: str
) -> list[tuple[str, tuple[str, ...], str, str]]:
    """规范化 PIT 成分快照 → 按日期升序 `[(date_iso, sorted_codes, source_label, granularity_note)]`。"""
    if raw is None:
        return []
    entries: list[tuple[str, tuple[str, ...], str, str]] = []
    if isinstance(raw, pl.DataFrame) or hasattr(raw, "to_dict") and not isinstance(raw, Sequence):
        rows = raw.to_dicts() if isinstance(raw, pl.DataFrame) else raw.to_dict("records")
        by_d: dict[str, set[str]] = {}
        for r in rows:
            if not isinstance(r, Mapping):
                continue
            d_raw = r.get("trade_date", r.get("date", r.get("snapshot_date")))
            c_raw = r.get("stock_code", r.get("con_code", r.get("code")))
            if d_raw is None or c_raw is None:
                continue
            d_ok = _safe_iso(d_raw)
            c_ok = _safe_bare(c_raw)
            if d_ok is not None and c_ok is not None:
                by_d.setdefault(d_ok, set()).add(c_ok)
        src = str(raw.attrs.get("source_label", default_source_label)) if hasattr(raw, "attrs") else default_source_label
        for d_iso in sorted(by_d):
            entries.append((d_iso, tuple(sorted(by_d[d_iso])), src, _granularity_note(src)))
        return entries

    for item in raw:
        if isinstance(item, Mapping):
            d_raw = item.get("trade_date", item.get("date", item.get("snapshot_date")))
            codes_raw = item.get("stock_codes", item.get("codes", item.get("constituents", [])))
            label = str(item.get("source_label", item.get("source", default_source_label)))
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            d_raw, codes_raw = item[0], item[1]
            label = str(item[2]) if len(item) >= 3 else default_source_label
        else:
            continue
        d_iso_norm = _safe_iso(d_raw)
        if d_iso_norm is None:
            continue
        codes_set: set[str] = set()
        if isinstance(codes_raw, str):
            codes_raw = [codes_raw]
        for c in codes_raw:
            cb = _safe_bare(c)
            if cb is not None:
                codes_set.add(cb)
        entries.append((d_iso_norm, tuple(sorted(codes_set)), label, _granularity_note(label)))
    entries.sort(key=lambda x: x[0])
    return entries


def _granularity_note(source_label: str) -> str:
    if "baostock" in source_label or "weekly" in source_label:
        return "baostock query_zz500_stocks 周度快照粒度误差（取最近 <=t 官方周一快照近似当日成分）"
    if "csi" in source_label or "中证" in source_label:
        return "中证官网调样公告重建 PIT 成分快照（取 <=t 最近生效名单）"
    return "输入快照预采 PIT 成分名单（取最近 <=t 快照）"


# ---------------------------------------------------------------------------
# 结果与主计算
# ---------------------------------------------------------------------------


@dataclass
class BenchmarkWeightsResult:
    trade_dates: tuple[str, ...]
    stock_codes: tuple[str, ...]
    weights: np.ndarray  # (T_out, N)，L4 日全 0 且 available=False（绝不 NaN）
    available: np.ndarray  # (T_out,) bool
    benchmark_weight_mode: list[str]
    audit_rows: list[dict[str, Any]]
    mode_shares: dict[str, float]
    tracking_diagnostics: dict[str, Any]
    anchor_params: dict[str, Any]
    index_code_used: str
    fallback_index_code_used: bool
    anchor_audit: dict[str, Any]
    disclosures: dict[str, Any]
    input_data_version: str = ""

    @property
    def window_start(self) -> str | None:
        return self.trade_dates[0] if self.trade_dates else None

    @property
    def window_end(self) -> str | None:
        return self.trade_dates[-1] if self.trade_dates else None


def _is_drift_anchor_qualified(
    date_iso: str,
    rows_by_date: Mapping[Any, float],
    month_end_set: set[str],
    min_rows: int,
    tol_pp: float,
) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if date_iso not in month_end_set:
        reasons.append("non_month_end_date_not_month_end_anchor")
    n_codes = len(rows_by_date)
    if n_codes < min_rows:
        reasons.append(f"constituent_rows_{n_codes}_lt_{min_rows}")
    vals = [v for v in rows_by_date.values() if math.isfinite(v)]
    if len(vals) != n_codes or not vals:
        reasons.append("non_finite_weight_present")
        return False, reasons
    sum_pct = math.fsum(vals)
    if abs(sum_pct - 100.0) > tol_pp + 1e-12:
        reasons.append(f"weight_sum_pct_{sum_pct:.4f}_outside_100pm_{tol_pp}")
    if any(v < 0.0 for v in vals):
        reasons.append("negative_weight_present")
    return (not reasons), reasons


def compute_benchmark_weights(
    data: RiskMarketData,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    primary_index_code: str = "000905.SH",
    fallback_index_code: str = "399905.SZ",
    min_anchor_rows: int = 475,
    weight_sum_tolerance_pp: float = 0.5,
    stale_max_natural_days: int = 45,
    circ_mv_max_missing_share: float = 0.05,
    min_effective_coverage: float = 0.5,
    expected_constituents: int = 500,
    min_constituent_list_share: float = 0.5,
    constituent_snapshots: Any = None,
    constituent_source_label: str = "baostock_weekly_query_zz500_stocks",
    index_ret: Sequence[float] | None = None,
) -> BenchmarkWeightsResult:
    t_all = list(data.trade_dates)
    T, N = data.T, data.N
    codes = list(data.stock_codes)
    code_pos = {c: i for i, c in enumerate(codes)}
    month_last: dict[str, str] = {}
    for t in t_all:
        month_last[t[:7]] = t  # t_all 已升序，最后覆盖即为当月最后交易日
    month_end_set = set(month_last.values())
    month_ends_sorted = sorted(month_end_set)

    # 1) 主源与备用源选择（不混用）
    iw_map, bad_dates = _prepare_index_weight_rows(data.index_weights)
    p_idx = norm_index_code(primary_index_code)
    f_idx = norm_index_code(fallback_index_code)
    p_dates = sorted(d for (ic, d) in iw_map if ic == p_idx)
    f_dates = sorted(d for (ic, d) in iw_map if ic == f_idx)
    if p_dates:
        idx_used = p_idx
        used_dates = p_dates
        fb_used = False
    elif f_dates:
        idx_used = f_idx
        used_dates = f_dates
        fb_used = True
    else:
        idx_used = p_idx
        used_dates = []
        fb_used = False

    qualified_anchors: dict[str, np.ndarray] = {}  # date_iso -> b_m 对齐 N（Σ=1）
    anchor_audit_details: list[dict[str, Any]] = []
    non_month_end_warnings: list[dict[str, Any]] = []

    for d_iso in sorted(used_dates):
        raw_map = iw_map[(idx_used, d_iso)]
        pos_map: dict[int, float] = {}
        unknown_codes: list[str] = []
        for sc, w in raw_map.items():
            pos = code_pos.get(sc)
            if pos is None:
                unknown_codes.append(sc)
            else:
                pos_map[pos] = pos_map.get(pos, 0.0) + w
        ok, reasons = _is_drift_anchor_qualified(d_iso, pos_map, month_end_set, min_anchor_rows, weight_sum_tolerance_pp)
        if unknown_codes:
            reasons_extra = f"{len(unknown_codes)}_codes_outside_stock_codes_panel"
            anchor_audit_details.append({"date": d_iso, "warning": reasons_extra})
        if d_iso not in month_end_set:
            non_month_end_warnings.append({"date": d_iso, "reason": reasons[0] if reasons else "non_month_end"})
        if ok:
            arr = np.zeros(N, dtype=np.float64)
            for pos, w_sum in pos_map.items():
                arr[pos] = float(w_sum) / 100.0
            tot = float(arr.sum())
            arr = arr / tot
            qualified_anchors[d_iso] = arr
            anchor_audit_details.append({
                "date": d_iso, "qualified": True, "rows": len(pos_map),
                "sum_weight_pct": float(math.fsum(pos_map.values())), "normalized_sum": 1.0,
            })
        else:
            anchor_audit_details.append({
                "date": d_iso, "qualified": False, "reasons": reasons,
                "rows": len(pos_map),
                "sum_weight_pct": float(math.fsum(pos_map.values())) if pos_map else None,
            })

    q_dates_sorted = sorted(qualified_anchors)

    # 2) PIT 成分快照
    csnaps = _prepare_constituent_snapshots(
        constituent_snapshots if constituent_snapshots is not None else data.constituent_snapshots,
        default_source_label=constituent_source_label,
    )
    cs_dates = [c[0] for c in csnaps]

    # 3) 漂移收益矩阵（同源 raw close/preclose；停牌或无成交行 r=0；非停牌缺 preclose 保守 0 并计数）
    close = data.close_raw
    pre = data.preclose_raw
    ts = data.tradestatus
    listed_ok = np.isfinite(close) & np.isfinite(pre) & (close > 0.0) & (pre > 0.0)
    susp_mask = ts == 0.0
    r_drift = np.zeros((T, N), dtype=np.float64)
    ok_mask = listed_ok & ~susp_mask
    r_drift[ok_mask] = close[ok_mask] / pre[ok_mask] - 1.0
    r_drift = np.where(np.isfinite(r_drift), r_drift, 0.0)
    missing_preclose_fallback = (~susp_mask) & (~listed_ok)

    delist_ord: dict[int, int] = {}
    t_ord_arr = np.array([int(dt.date.fromisoformat(t).toordinal()) for t in t_all], dtype=np.int64)
    for pos, c in enumerate(codes):
        dd = data.delist_date_by_code.get(c)
        if dd:
            delist_ord[pos] = dt.date.fromisoformat(to_iso_date(dd)).toordinal()

    # 指数点位日收益（用于跟踪差诊断）
    idx_ret_arr: np.ndarray | None = None
    if index_ret is not None:
        idx_ret_arr = np.asarray(index_ret, dtype=np.float64)
    elif "000905" in data.index_ret:
        idx_ret_arr = np.asarray(data.index_ret["000905"], dtype=np.float64)
    elif idx_used in data.index_ret:
        idx_ret_arr = np.asarray(data.index_ret[idx_used], dtype=np.float64)

    # 窗口切片（含前一交易日以计算首个窗口日的 b_{s-1}*r_s 跟踪收益）
    win_start = to_iso_date(start_date) if start_date else t_all[0]
    win_end = to_iso_date(end_date) if end_date else t_all[-1]
    win_indices = [s for s, t in enumerate(t_all) if win_start <= t <= win_end]

    # 逐日顺序计算 b（从窗口首日的前一个交易日或 0 起，保证 b_{s-1} 可用）
    sim_start = max(0, (win_indices[0] - 1) if win_indices else 0)
    sim_end = (win_indices[-1] + 1) if win_indices else 0

    anchor_params = {
        **ANCHOR_PARAMS_DEFAULTS,
        "primary_index_code": primary_index_code,
        "fallback_index_code": fallback_index_code,
        "min_anchor_rows": min_anchor_rows,
        "weight_sum_tolerance_pp": weight_sum_tolerance_pp,
        "stale_max_natural_days": stale_max_natural_days,
        "circ_mv_max_missing_share": circ_mv_max_missing_share,
        "min_effective_coverage": min_effective_coverage,
        "expected_constituents": expected_constituents,
        "min_constituent_list_share": min_constituent_list_share,
    }

    # 状态：当前漂移向量（含完整 N 分量）对应收盘日下标
    cur_vec: np.ndarray | None = None
    cur_vec_day_idx: int | None = None
    cur_anchor: str | None = None

    computed_b: dict[int, tuple[np.ndarray, str, bool, dict[str, Any]]] = {}
    audit_by_day: dict[int, dict[str, Any]] = {}
    preclose_fb_by_day: dict[int, int] = {}

    import bisect

    for s in range(sim_start, sim_end):
        t = t_all[s]
        t_d_ord = dt.date.fromisoformat(t)

        # 预期当期上一月末锚（严格 m < t 中最大的日历月末交易日）
        ei = bisect.bisect_left(month_ends_sorted, t) - 1
        m_expected_prev = month_ends_sorted[ei] if ei >= 0 else None

        # 严格 m < t 的最大合格锚
        qi = bisect.bisect_left(q_dates_sorted, t) - 1
        m_q = q_dates_sorted[qi] if qi >= 0 else None

        n_preclose_fb = int(np.count_nonzero(missing_preclose_fallback[s]))
        preclose_fb_by_day[s] = n_preclose_fb

        mode = MODE_L4
        b_vec = np.zeros(N, dtype=np.float64)
        avail = False
        reason = ""
        anchor_used: str | None = None
        stale_days = 0
        cs_date_used: str | None = None
        proxy_field: str | None = None
        cov_val: float | None = None
        cs_source_used: str | None = None
        granularity_used: str | None = None
        used_drift_step = False

        def _apply_drift_to(target_s: int, base_vec: np.ndarray, base_day: int) -> np.ndarray | None:
            v = np.array(base_vec, dtype=np.float64, copy=True)
            for sp in range(base_day + 1, target_s + 1):
                v = v * (1.0 + r_drift[sp])
                for pos_i, d_ord in delist_ord.items():
                    if d_ord <= int(t_ord_arr[sp]):
                        v[pos_i] = 0.0
                v = np.where(np.isfinite(v) & (v > 0.0), v, 0.0)
            tot = float(v.sum())
            if not math.isfinite(tot) or tot <= 0.0:
                return None
            return v / tot

        if m_q is not None:
            # 判定 L1 vs L2：最新合格锚是否等于当期预期上一月末锚
            if m_expected_prev is not None and m_q >= m_expected_prev:
                cand_mode = MODE_L1
            else:
                stale_days_cand = (t_d_ord - dt.date.fromisoformat(m_q)).days
                if stale_days_cand <= stale_max_natural_days:
                    cand_mode = MODE_L2
                else:
                    cand_mode = MODE_L3

            if cand_mode in (MODE_L1, MODE_L2):
                anchor_used = m_q
                stale_days = (t_d_ord - dt.date.fromisoformat(m_q)).days if cand_mode == MODE_L2 else 0
                b_m = qualified_anchors[m_q]
                # 从锚日或既有状态漂移推进至 s
                if cur_anchor == m_q and cur_vec is not None and cur_vec_day_idx is not None and cur_vec_day_idx <= s:
                    drifted = _apply_drift_to(s, cur_vec, cur_vec_day_idx)
                else:
                    anchor_s_idx = bisect.bisect_left(t_all, m_q)
                    drifted = _apply_drift_to(s, b_m, anchor_s_idx)
                if drifted is not None:
                    b_vec = drifted
                    mode = cand_mode
                    avail = True
                    cur_vec = b_vec
                    cur_vec_day_idx = s
                    cur_anchor = m_q
                    used_drift_step = True
                else:
                    reason = f"drift_denominator_non_positive_from_anchor_{m_q}_fallback_next_level"
            else:
                reason = f"anchor_stale_{stale_days}_days_gt_{stale_max_natural_days}"
        else:
            reason = "no_qualified_index_weight_anchor_before_t"

        # L3 / L4
        if not avail:
            csi = bisect.bisect_right(cs_dates, t) - 1
            if csi < 0:
                mode = MODE_L4
                avail = False
                b_vec = np.zeros(N, dtype=np.float64)
                reason = (reason + ";" if reason else "") + "no_pit_constituent_snapshot_lte_t"
            else:
                cs_d, cs_codes, cs_label, cs_gran = csnaps[csi]
                cs_date_used = cs_d
                cs_source_used = cs_label
                granularity_used = cs_gran
                # 成分股票在面板中的位置与存在率
                member_pos = [code_pos[c] for c in cs_codes if c in code_pos]
                n_cs = len(cs_codes)
                list_share = n_cs / expected_constituents if expected_constituents > 0 else 1.0
                panel_share = len(member_pos) / n_cs if n_cs > 0 else 0.0
                list_distorted = (list_share < min_constituent_list_share - 1e-12) or (panel_share < min_constituent_list_share - 1e-12)

                circ = data.circ_mv_wan
                tmv = data.total_mv_wan
                n_valid_circ = 0
                circ_vec = np.zeros(N, dtype=np.float64)
                tmv_vec = np.zeros(N, dtype=np.float64)
                n_valid_tmv = 0
                if circ is not None and member_pos:
                    c_vals = circ[s, member_pos]
                    valid_c = np.isfinite(c_vals) & (c_vals > 0.0)
                    n_valid_circ = int(np.count_nonzero(valid_c))
                    for k_pos, gi in enumerate(member_pos):
                        if valid_c[k_pos]:
                            circ_vec[gi] = float(c_vals[k_pos])
                if member_pos:
                    t_vals = tmv[s, member_pos]
                    valid_t = np.isfinite(t_vals) & (t_vals > 0.0)
                    n_valid_tmv = int(np.count_nonzero(valid_t))
                    for k_pos, gi in enumerate(member_pos):
                        if valid_t[k_pos]:
                            tmv_vec[gi] = float(t_vals[k_pos])

                circ_missing_share = 1.0 - (n_valid_circ / n_cs) if n_cs > 0 else 1.0
                tmv_missing_share = 1.0 - (n_valid_tmv / n_cs) if n_cs > 0 else 1.0

                if n_cs == 0 or list_distorted:
                    mode = MODE_L4
                    avail = False
                    b_vec = np.zeros(N, dtype=np.float64)
                    cov_val = min(list_share, panel_share)
                    reason = (reason + ";" if reason else "") + f"pit_constituent_coverage_distorted_list_share_{list_share:.4f}_panel_share_{panel_share:.4f}"
                else:
                    l3_vec: np.ndarray | None = None
                    if circ_missing_share <= circ_mv_max_missing_share + 1e-12:
                        proxy_field = "circ_mv"
                        l3_vec = circ_vec
                        cov_val = n_valid_circ / n_cs
                    elif tmv_missing_share <= circ_mv_max_missing_share + 1e-12:
                        proxy_field = "total_mv"
                        l3_vec = tmv_vec
                        cov_val = n_valid_tmv / n_cs
                    else:
                        # 两者缺失率均 > 5%（再缺）→ 当期 PIT 成分内等权；L4 仅留给 PIT 名单缺失/完全失真
                        proxy_field = "equal_weight_within_pit_constituents"
                        eq_vec = np.zeros(N, dtype=np.float64)
                        eq_vec[member_pos] = 1.0 / len(member_pos)
                        l3_vec = eq_vec
                        cov_val = 1.0

                    if l3_vec is not None:
                        # 剔除非在市/面板外缺失后归一，但保留 ST 与停牌成分股权重（绝不缩到 U_t）
                        tot = float(l3_vec.sum())
                        if tot > 0.0 and math.isfinite(tot):
                            b_vec = l3_vec / tot
                            mode = MODE_L3
                            avail = True
                        else:
                            mode = MODE_L4
                            avail = False
                            b_vec = np.zeros(N, dtype=np.float64)
                            reason = (reason + ";" if reason else "") + "proxy_weight_sum_non_positive"
                    else:
                        mode = MODE_L4
                        avail = False
                        b_vec = np.zeros(N, dtype=np.float64)

        # 模式切换时重置漂移缓存，避免下一日误沿用过期向量
        if not used_drift_step:
            cur_vec = b_vec if avail else None
            cur_vec_day_idx = s
            cur_anchor = None

        day_audit = {
            "trade_date": t,
            "benchmark_weight_mode": mode,
            "available": avail,
            "anchor_date": anchor_used if mode in (MODE_L1, MODE_L2) else None,
            "latest_qualified_anchor_before_t": m_q,
            "expected_prev_month_end": m_expected_prev,
            "stale_anchor_days": int(stale_days) if mode == MODE_L2 else 0,
            "constituent_snapshot_date": cs_date_used if mode == MODE_L3 else None,
            "constituent_source": cs_source_used if mode == MODE_L3 else None,
            "constituent_snapshot_granularity_note": granularity_used if mode == MODE_L3 else None,
            "proxy_weight_field": proxy_field if mode == MODE_L3 else None,
            "benchmark_weight_coverage": cov_val,
            "n_nonzero_b": int(np.count_nonzero(b_vec > 0.0)),
            "sum_b": float(b_vec.sum()),
            "n_preclose_missing_fallback_zero": n_preclose_fb,
            "reason": reason if not avail or mode != MODE_L1 else "",
        }
        computed_b[s] = (b_vec, mode, avail, day_audit)
        audit_by_day[s] = day_audit

    # 4) 汇总窗口输出与跟踪偏离诊断
    out_dates: list[str] = []
    out_w: list[np.ndarray] = []
    out_avail: list[bool] = []
    out_modes: list[str] = []
    audit_rows: list[dict[str, Any]] = []

    port_ret_list: list[float] = []
    idx_ret_list: list[float] = []
    diff_list: list[float] = []

    for s in win_indices:
        b_vec, mode, avail, audit = computed_b[s]
        out_dates.append(t_all[s])
        out_w.append(b_vec)
        out_avail.append(avail)
        out_modes.append(mode)
        # 当日 b 的 UNKNOWN 行业诊断由调用方结合 X_ind 算；这里给 sum_b 与覆盖
        audit_rows.append(dict(audit))

        # b 组合日收益 R_{b,s} = Σ_i b_{i,s-1} r_{i,s}
        if s >= 1 and (s - 1) in computed_b:
            b_prev = computed_b[s - 1][0]
            r_b = float(np.dot(b_prev, r_drift[s]))
            r_idx_val: float | None = None
            if idx_ret_arr is not None and s < len(idx_ret_arr):
                cand_r = float(idx_ret_arr[s])
                if math.isfinite(cand_r):
                    r_idx_val = cand_r
            if r_idx_val is not None and math.isfinite(r_b):
                port_ret_list.append(r_b)
                idx_ret_list.append(r_idx_val)
                diff_list.append(r_b - r_idx_val)

    n_days = len(out_dates)
    mode_shares = {m: (out_modes.count(m) / n_days if n_days else 0.0) for m in BENCHMARK_MODES}
    if diff_list:
        d_arr = np.asarray(diff_list, dtype=np.float64)
        mean_d = float(d_arr.mean())
        te = float(d_arr.std(ddof=1) * math.sqrt(252.0)) if d_arr.shape[0] > 1 else 0.0
        tracking_diag: dict[str, Any] = {
            "evaluated_days": int(d_arr.shape[0]),
            "mean_daily_diff": mean_d,
            "annualized_diff_x252": mean_d * 252.0,
            "tracking_error_annualized": te,
            "max_abs_daily_diff": float(np.max(np.abs(d_arr))),
            "b_portfolio_mean_daily_return": float(np.asarray(port_ret_list).mean()),
            "index_000905_mean_daily_return": float(np.asarray(idx_ret_list).mean()),
            "drift_ret_caliber_note": "b 漂移收益用 close/preclose（含分红除权调整），000905 点位收益为价格指数不含分红全收益，存在轻微口径差",
        }
    else:
        tracking_diag = {
            "evaluated_days": 0,
            "mean_daily_diff": None,
            "annualized_diff_x252": None,
            "tracking_error_annualized": None,
            "max_abs_daily_diff": None,
        }

    tracking_diag["benchmark_weight_mode_shares"] = dict(mode_shares)
    tracking_diag["performance_benchmark_return_binding"] = "index_daily['000905'] close/prev_close - 1（价格指数收益，非 b 组合近似收益）"
    tracking_diag["benchmark_weight_mode_note"] = (
        "跟踪差诊断使用漂移 b 组合收益 Σ_i b_{i,s-1} r_{i,s}；业绩超额与 IR 永远使用 000905 指数收益"
    )

    preclose_total_fb = int(sum(a["n_preclose_missing_fallback_zero"] for a in audit_rows))

    disclosures = {
        "monthly_rebalance_scheme_b_a": B_A_DISCLOSURE,
        "unknown_industry_rule": "UNKNOWN 不进 LP 行业约束带（仅前 38 个经济行业列），计入 b_ind,UNKNOWN / portfolio_unknown_weight 诊断",
        "full_constituent_domain": "b、b_ind、 d_S 在完整中证500 成分向量上计算（含 ST 与停牌股），绝不重归一到非 ST U_t",
        "l3_proxy_weight_disclosure": PROXY_WEIGHT_DISCLOSURE,
        "l4_fail_closed": "L4 不产 NaN 向量、绝不用当前成分回填或全 Universe 等权/市值权重；signal exit 1 benchmark_constraints_unavailable，backtest benchmark_unavailable_hold_prev",
        "price_index_note": "000905 为价格指数（非全收益指数），分红差异与 close/preclose 漂移口径差已披露",
        "preclose_missing_fallback_zero_total": preclose_total_fb,
        "l2_stale_anchor_threshold_natural_days": stale_max_natural_days,
    }

    return BenchmarkWeightsResult(
        trade_dates=tuple(out_dates),
        stock_codes=tuple(codes),
        weights=np.vstack(out_w) if out_w else np.zeros((0, N), dtype=np.float64),
        available=np.asarray(out_avail, dtype=bool),
        benchmark_weight_mode=out_modes,
        audit_rows=audit_rows,
        mode_shares=mode_shares,
        tracking_diagnostics=tracking_diag,
        anchor_params=anchor_params,
        index_code_used=idx_used,
        fallback_index_code_used=fb_used,
        anchor_audit={
            "anchors_detail": anchor_audit_details,
            "qualified_anchor_dates": q_dates_sorted,
            "non_month_end_audit_warnings": non_month_end_warnings,
            "malformed_date_strings": bad_dates,
        },
        disclosures=disclosures,
        input_data_version=data.input_data_version,
    )


# ---------------------------------------------------------------------------
# 不可变物化与加载 `derived_inputs/benchmark_weights/<derived_input_id>/`
# ---------------------------------------------------------------------------

BENCH_MANIFEST_FILENAME = "manifest.json"


@dataclass
class BenchmarkWeightsMaterialization:
    derived_input_id: str
    directory: Path
    manifest_path: Path
    manifest: dict[str, Any]
    manifest_sha256: str
    reused: bool


def write_benchmark_weights_artifact(
    res: BenchmarkWeightsResult, *, store_dir: str | Path | None = None
) -> BenchmarkWeightsMaterialization:
    """把内存 `b` 序列确定性物化为不可变快照，供多次回测复用并写 Run Manifest 引用哈希。"""
    store_root = resolve_store_root(store_dir, for_write=True)
    base_dir = store_root / "derived_inputs" / "benchmark_weights"
    base_dir.mkdir(parents=True, exist_ok=True)

    # 内容指纹保证同输入产物幂等复用、不同输入分目录
    import hashlib

    h = hashlib.sha256()
    h.update(np.ascontiguousarray(res.weights).tobytes())
    h.update(np.asarray(res.benchmark_weight_mode).tobytes())
    h.update(json.dumps(res.audit_rows, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8"))
    h.update(json.dumps(
        {"mode_shares": res.mode_shares, "tracking": res.tracking_diagnostics, "anchor_audit": res.anchor_audit},
        sort_keys=True, ensure_ascii=False, default=str,
    ).encode("utf-8"))
    key_payload = {
        "kind": "benchmark_weights_v1",
        "params": res.anchor_params,
        "start": res.window_start,
        "end": res.window_end,
        "content_sha256_hex": h.hexdigest(),
        "input_data_version": res.input_data_version,
    }
    mkey = C.canonical_sha256(key_payload)
    did = mkey.split(":", 1)[1][:16]
    final_dir = base_dir / did
    manifest_path = final_dir / BENCH_MANIFEST_FILENAME

    if final_dir.exists():
        if not manifest_path.exists():
            raise FactorCliError("snapshot_integrity_mismatch", f"b 派生目录不完整: {final_dir}")
        m_old = json.loads(manifest_path.read_text(encoding="utf-8"))
        if m_old.get("materialization_key") != mkey:
            raise FactorCliError("snapshot_integrity_mismatch", f"b 同 ID 键冲突: {final_dir}")
        for seg in m_old["segments"]:
            if sha256_file(final_dir / seg["path"]) != seg["sha256"]:
                raise FactorCliError("snapshot_integrity_mismatch", f"b 段 SHA 损坏: {seg['path']}")
        rel_audit_old = str(m_old.get("daily_mode_path", "daily_mode.parquet"))
        dm_path = final_dir / rel_audit_old
        if not dm_path.is_file() or sha256_file(dm_path) != m_old.get("daily_mode_sha256"):
            raise FactorCliError("snapshot_integrity_mismatch", f"b daily_mode SHA 损坏: {rel_audit_old}")
        return BenchmarkWeightsMaterialization(
            derived_input_id=did,
            directory=final_dir,
            manifest_path=manifest_path,
            manifest=m_old,
            manifest_sha256=sha256_file(manifest_path),
            reused=True,
        )

    tmp_dir = Path(tempfile.mkdtemp(prefix=f".tmp-{did}-", dir=base_dir))
    try:
        (tmp_dir / "segments").mkdir(parents=True)

        seg_entries: list[dict[str, Any]] = []
        days_per_seg = 250
        for seg_i, start in enumerate(range(0, len(res.trade_dates), days_per_seg)):
            end = min(len(res.trade_dates), start + days_per_seg)
            # 长表仅存 weight>0 的非零项（L4 日不产行，由 day_index 审计与 manifest 覆盖确认不可用）
            sub_t_dates: list[str] = []
            sub_codes: list[str] = []
            sub_w: list[float] = []
            sub_mode: list[str] = []
            for s in range(start, end):
                nz = np.flatnonzero(res.weights[s] > 0.0)
                t_s = res.trade_dates[s]
                m_s = res.benchmark_weight_mode[s]
                for i in nz:
                    sub_t_dates.append(t_s)
                    sub_codes.append(res.stock_codes[int(i)])
                    sub_w.append(float(res.weights[s, i]))
                    sub_mode.append(m_s)
            df_seg = pl.DataFrame({
                "trade_date": pl.Series(sub_t_dates, dtype=pl.String),
                "stock_code": pl.Series(sub_codes, dtype=pl.String),
                "weight": pl.Series(sub_w, dtype=pl.Float64),
                "benchmark_weight_mode": pl.Series(sub_mode, dtype=pl.String),
            })
            rel = f"segments/bench_seg_{seg_i:05d}.parquet"
            sp = tmp_dir / rel
            pq.write_table(df_seg.to_arrow(), sp, compression="zstd")
            seg_entries.append({
                "path": rel,
                "sha256": sha256_file(sp),
                "start_date": res.trade_dates[start],
                "end_date": res.trade_dates[end - 1],
                "rows": int(df_seg.height),
                "days": int(end - start),
            })

        # 逐日审计表也落一份 parquet（包含 L4 不可用日标记与 stale_anchor_days）
        audit_df = pl.DataFrame([{
            "trade_date": r["trade_date"],
            "benchmark_weight_mode": r["benchmark_weight_mode"],
            "available": bool(r["available"]),
            "anchor_date": r["anchor_date"],
            "stale_anchor_days": int(r["stale_anchor_days"]),
            "benchmark_weight_coverage": (float(r["benchmark_weight_coverage"]) if r["benchmark_weight_coverage"] is not None else None),
            "sum_b": float(r["sum_b"]),
        } for r in res.audit_rows], schema_overrides={
            "benchmark_weight_coverage": pl.Float64,
        }) if res.audit_rows else pl.DataFrame(schema={
            "trade_date": pl.String, "benchmark_weight_mode": pl.String, "available": pl.Boolean,
            "anchor_date": pl.String, "stale_anchor_days": pl.Int64,
            "benchmark_weight_coverage": pl.Float64, "sum_b": pl.Float64,
        })
        rel_audit = "daily_mode.parquet"
        pq.write_table(audit_df.to_arrow(), tmp_dir / rel_audit, compression="zstd")

        manifest: dict[str, Any] = {
            "schema": BENCH_WEIGHTS_SCHEMA,
            "derived_input_id": did,
            "materialization_key": mkey,
            "index_code": "000905",
            "index_code_used": res.index_code_used,
            "fallback_index_code_used": res.fallback_index_code_used,
            "start_date": res.window_start,
            "end_date": res.window_end,
            "n_days": len(res.trade_dates),
            "stock_codes_count": len(res.stock_codes),
            "stock_codes": list(res.stock_codes),
            "anchor_params": res.anchor_params,
            "segments": seg_entries,
            "daily_mode_path": rel_audit,
            "daily_mode_sha256": sha256_file(tmp_dir / rel_audit),
            "mode_shares": res.mode_shares,
            "tracking_diagnostics": res.tracking_diagnostics,
            "anchor_audit": res.anchor_audit,
            "disclosures": res.disclosures,
            "input_data_version": res.input_data_version,
            "all_days_available": bool(np.all(res.available)) if res.available.size else False,
        }
        write_json_atomic(tmp_dir / BENCH_MANIFEST_FILENAME, manifest)
    
        os.rename(tmp_dir, final_dir)
    except BaseException:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    return BenchmarkWeightsMaterialization(
        derived_input_id=did,
        directory=final_dir,
        manifest_path=manifest_path,
        manifest=manifest,
        manifest_sha256=sha256_file(manifest_path),
        reused=False,
    )


def materialize_benchmark_weights(
    data: RiskMarketData, *, store_dir: str | Path | None = None, **kwargs: Any
) -> BenchmarkWeightsMaterialization:
    res = compute_benchmark_weights(data, **kwargs)
    return write_benchmark_weights_artifact(res, store_dir=store_dir)


@dataclass
class LoadedBenchmarkWeights:
    manifest: dict[str, Any]
    manifest_path: Path
    manifest_sha256: str
    trade_dates: tuple[str, ...]
    stock_codes: tuple[str, ...]
    weights: np.ndarray
    available: np.ndarray
    benchmark_weight_mode: list[str]

    def require_available_on(self, date_iso: str) -> np.ndarray:
        """供 signal/backtest 消费：指定日期 L4 不可用时 fail closed 抛 `benchmark_constraints_unavailable`。"""
        d = to_iso_date(date_iso)
        try:
            idx = self.trade_dates.index(d)
        except ValueError as exc:
            raise FactorCliError("benchmark_constraints_unavailable", f"b 快照未覆盖日期 {d}") from exc
        if not bool(self.available[idx]):
            raise FactorCliError("benchmark_constraints_unavailable", f"{d} 为 benchmark_constraints_unavailable，禁止伪 b")
        return self.weights[idx]


def load_benchmark_weights(
    ref: Mapping[str, Any] | str | Path, *, ref_base_dir: str | Path | None = None
) -> LoadedBenchmarkWeights:
    """按 `{uri, sha256}` 引用（或 manifest 路径字符串）读取并逐段核 SHA 的 `b` 加载器。"""
    if isinstance(ref, Mapping):
        uri = str(ref.get("uri", ""))
        expected_sha = ref.get("sha256")
        base = Path(ref_base_dir) if ref_base_dir is not None else Path.cwd()
        p = Path(uri)
        if not p.is_absolute():
            p = (base / p).resolve()
        mp = p if p.is_dir() else p.parent if p.name == BENCH_MANIFEST_FILENAME else p
        if mp.is_dir():
            mp = mp / BENCH_MANIFEST_FILENAME
    else:
        mp = Path(ref)
        if not mp.is_absolute() and ref_base_dir is not None:
            mp = Path(ref_base_dir) / mp
        mp = mp.resolve()
        if mp.is_dir():
            mp = mp / BENCH_MANIFEST_FILENAME
        expected_sha = None

    if not mp.is_file():
        raise FactorCliError("benchmark_constraints_unavailable", f"b manifest 不存在: {mp}")
    actual_sha = sha256_file(mp)
    if expected_sha is not None and actual_sha != expected_sha:
        raise FactorCliError("snapshot_integrity_mismatch", f"b manifest SHA 不匹配: {mp}")

    manifest = json.loads(mp.read_text(encoding="utf-8"))
    if manifest.get("schema") != BENCH_WEIGHTS_SCHEMA:
        raise FactorCliError("snapshot_integrity_mismatch", f"未知 b manifest schema: {manifest.get('schema')}")
    for seg in manifest["segments"]:
        sp = (mp.parent / seg["path"]).resolve()
        if mp.parent.resolve() not in sp.parents:
            raise FactorCliError("snapshot_integrity_mismatch", f"b 段路径越界: {seg['path']}")
        if not sp.is_file() or sha256_file(sp) != seg["sha256"]:
            raise FactorCliError("snapshot_integrity_mismatch", f"b 段缺失或 SHA 不符: {seg['path']}")
    mode_p = (mp.parent / manifest["daily_mode_path"]).resolve()
    if not mode_p.is_file() or sha256_file(mode_p) != manifest["daily_mode_sha256"]:
        raise FactorCliError("snapshot_integrity_mismatch", "b daily_mode 文件 SHA 不符")

    mode_df = pl.read_parquet(mode_p).sort("trade_date")
    t_dates = tuple(mode_df["trade_date"].to_list())
    n_days = len(t_dates)
    modes = mode_df["benchmark_weight_mode"].to_list()
    avail = mode_df["available"].to_numpy().astype(bool)

    codes_full: tuple[str, ...] = tuple(manifest["stock_codes"])
    c_idx = {c: i for i, c in enumerate(codes_full)}
    t_idx = {t: i for i, t in enumerate(t_dates)}
    mat = np.zeros((n_days, len(codes_full)), dtype=np.float64)
    for seg in manifest["segments"]:
        fdf = pl.read_parquet(mp.parent / seg["path"])
        for row in fdf.iter_rows(named=True):
            mat[t_idx[row["trade_date"]], c_idx[row["stock_code"]]] = float(row["weight"])

    return LoadedBenchmarkWeights(
        manifest=manifest,
        manifest_path=mp,
        manifest_sha256=actual_sha,
        trade_dates=t_dates,
        stock_codes=codes_full,
        weights=mat,
        available=avail,
        benchmark_weight_mode=modes,
    )
