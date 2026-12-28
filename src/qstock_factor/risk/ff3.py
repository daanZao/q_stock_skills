"""经典 BM 口径 FF3（`ff3_classic_bm_v1`）计算、CH-3 门禁与不可变 `derived_inputs/ff3/` 物化。

口径权威：Spec 03 §5.2.4、ADR（若冲突以 Spec 03 表与 #468 验收为准）。
- 沪深 A 股排除北交所；年度 6 月最后交易日 `F_y` 形成，权重在 `(F_y, F_{y+1}]` 区间生效
  （`F_y` 当日收益仍归旧组合，`F_{y+1}` 当日收益用 `F_y` 组合漂移权重计算）。
- 6 组合入池：`isST=0`、`tradestatus=1`、`ME=total_mv>0`、`BE_common` 上一财年年报按 `f_ann_date<=F_y` 可见且存在；
  市值中位数二分（`<=median` S），BM 用 `np.quantile(..., [0.3, 0.7], method="linear")` 三分位（`<=p30` L，`<=p70` M，`>p70` H）。
- 组内 `ME` 初始权重自然漂移，摘牌股权重清零并组内归一（残余权重按比例再投本组其余股票）。
- `R_mkt`：当日在市 AllA（含 ST 与 BE<=0）前一日 `ME_{i,t-1}>0` 加权；`RF_t = y_1y/100/365` 只用 `<=t-1` 曲线值，
  缺失 LOCF 最多 5 个交易日（第 6 个缺失交易日回退 `0` 并标 `rf_fallback_zero`）。
- 模块绝不联网；CH-3 下载归 D0/外部手册步骤，本模块只读本地文件或内存表。
"""
from __future__ import annotations

import hashlib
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
from qstock_factor.domain.universe import is_hs_a_share_code
from qstock_factor.errors import FactorCliError
from qstock_factor.risk.data import RiskMarketData
from qstock_factor.risk.financials import to_iso_date
from qstock_factor.store.runs import resolve_store_root, sha256_file, write_json_atomic

FF_SPEC_VERSION = "ff3_classic_bm_v1"
DEFAULT_FF_START_DATE = "2010-07-01"
PORTFOLIO_KEYS: tuple[str, ...] = ("S_L", "S_M", "S_H", "B_L", "B_M", "B_H")
FF3_MANIFEST_SCHEMA = "ff3_derived_input_manifest/v1"

FF_PARAMS: dict[str, Any] = {
    "ff_spec_version": FF_SPEC_VERSION,
    "universe_rule": "hs_a_share_excl_bse_listed_on_formation_date",
    "formation_rule": "last_trading_day_of_june_yearly",
    "effective_interval_rule": "(F_y, F_{y+1}] i.e. first_trading_day_after_Fy through next_Fy inclusive",
    "pool_filters": {"is_st": 0, "tradestatus": 1, "total_mv_wan_gt": 0, "be_common_annual_row_required": True},
    "be_common_formula": "total_hldr_eqy_exc_min_int - COALESCE(oth_eqt_tools, 0) (yuan / 10000 -> wan)",
    "bm_formula": "BE_common_wan(FY y-1) / ME_wan(F_y); negative BE allowed in pool",
    "size_split": "median in 6-portfolio pool: ME <= median -> S else B",
    "bm_quantiles": [0.3, 0.7],
    "bm_quantile_method": "linear",
    "bm_bins": "BM <= p30 -> L; p30 < BM <= p70 -> M; BM > p70 -> H",
    "portfolio_keys": list(PORTFOLIO_KEYS),
    "weighting_rule": "formation total_mv weighted then daily natural drift; delisted zeroed and residual pro-rata reinvested within group",
    "delisted_rule": "delist_date <= t removes stock from group denominator",
    "smb_formula": "(R_S_L + R_S_M + R_S_H)/3 - (R_B_L + R_B_M + R_B_H)/3",
    "hml_formula": "(R_S_H + R_B_H)/2 - (R_S_L + R_B_L)/2",
    "r_mkt_rule": "AllA_t (incl ST and BE<=0, excl BJ) weighted by prev day ME_{t-1}>0 over definable r",
    "rf_rule": "y_1y / 100 / 365 with y_1y in percent (e.g. 2.3)",
    "rf_pit_gate": "only curve observations with obs_date < t (<= t-1 trading day)",
    "rf_locf_max_trading_days": 5,
    "rf_fallback_after_missing_trading_days": 6,
    "rf_locf_flag_definition": (
        "true when curve is missing on k>=1 trading days <= t-1 after last observation (k in 1..5 carried forward via LOCF); "
        "k>=6 falls back to RF=0 with rf_fallback_zero=true; k=0 (observation on t-1 itself) is normal PIT value with rf_locf_flag=false"
    ),
    "beta_market_index_code": "000300",
    "default_start_date": DEFAULT_FF_START_DATE,
    "start_deferral_rule": "shift to first trading day covered by a complete formation (all 6 groups non-empty) and record shift",
    "ch3_corr_threshold": 0.5,
    "ch3_gate_rule": "corr(MKT, mktrf) >= 0.5 and corr(SMB, SMB) >= 0.5; never auto-tune params; VMG reference only never HML",
    "unit_contract": "MKT/SMB/HML/R_mkt/RF are daily decimal returns (0.01 = 1%)",
}


def compute_ff_params_hash(params: Mapping[str, Any] | None = None) -> str:
    return C.canonical_sha256(dict(params if params is not None else FF_PARAMS))


def _num(v: Any) -> float:
    if v is None:
        return math.nan
    try:
        f = float(v)
    except (TypeError, ValueError):
        return math.nan
    return f if math.isfinite(f) else math.nan


def _extract_y1y_map(y_1y: Any) -> dict[str, float]:
    """把 dict / 行序列 / polars / pandas 表统一成 `{iso_date: y_1y_percent}`。"""
    out: dict[str, float] = {}
    if y_1y is None:
        return out
    if isinstance(y_1y, Mapping):
        for k, v in y_1y.items():
            fv = _num(v)
            if math.isfinite(fv):
                out[to_iso_date(k)] = fv
        return out
    if isinstance(y_1y, pl.DataFrame):
        rows = y_1y.to_dicts()
    elif hasattr(y_1y, "to_dict"):
        rows = y_1y.to_dict("records")
    else:
        rows = list(y_1y)
    date_keys = ("trade_date", "date", "dt", "日期", "curve_date")
    val_keys = ("y_1y", "yield_1y", "yield", "ytm", "1y", "收益率", "close")
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        d_raw = next((row[k] for k in date_keys if k in row and row[k] is not None), None)
        v_raw = next((row[k] for k in val_keys if k in row and row[k] is not None), None)
        if d_raw is None or v_raw is None:
            continue
        fv = _num(v_raw)
        if math.isfinite(fv):
            out[to_iso_date(d_raw)] = fv
    return out


def compute_rf_series(
    trade_dates: Sequence[str], y_1y: Any
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """返回 `(rf_decimal, rf_fallback_zero, rf_locf_flag)`，严格 `obs_date < t` PIT 门控与 LOCF<=5 交易日。"""
    t_iso = [to_iso_date(d) for d in trade_dates]
    T = len(t_iso)
    rf = np.zeros(T, dtype=np.float64)
    fb = np.zeros(T, dtype=bool)
    locf = np.zeros(T, dtype=bool)
    ymap = _extract_y1y_map(y_1y)
    obs_dates = sorted(ymap.keys())
    if not obs_dates:
        fb[:] = True
        return rf, fb, locf
    import bisect

    for s, t in enumerate(t_iso):
        # PIT 门控：只取严格早于 t 的最新曲线观测（obs_date <= t-1）
        j = bisect.bisect_left(obs_dates, t) - 1
        if j < 0:
            fb[s] = True
            continue
        obs_d = obs_dates[j]
        cutoff = t_iso[s - 1] if s > 0 else obs_d
        if obs_d >= cutoff:
            # 最新曲线恰在 t-1（正常日更前值，非 LOCF 顺延）
            rf[s] = ymap[obs_d] / 100.0 / 365.0
            continue
        # 曲线在最近 k 个已过去交易日未发布（k = t-1 交易日序号 - 最近曲线观测交易日序号）
        s_ref = bisect.bisect_right(t_iso, obs_d) - 1
        s_cut = bisect.bisect_right(t_iso, cutoff) - 1
        k = s_cut - s_ref
        if k <= 5:
            rf[s] = ymap[obs_d] / 100.0 / 365.0
            locf[s] = k >= 1
        else:
            rf[s] = 0.0
            fb[s] = True
    return rf, fb, locf


def be_common_wan_from_row(row: Mapping[str, Any] | None) -> float:
    if row is None:
        return math.nan
    eq = _num(row.get("total_hldr_eqy_exc_min_int"))
    if not math.isfinite(eq):
        return math.nan
    oth = _num(row.get("oth_eqt_tools"))
    oth_val = 0.0 if not math.isfinite(oth) else oth
    return (eq - oth_val) / 10000.0


@dataclass
class FormationPortfolio:
    formation_year: int
    formation_date: str
    effective_end: str  # 下一形成日 F_{y+1}（含当日）；无下一年时为最后日期
    members: dict[str, list[int]]  # key -> 股票下标
    init_weights: dict[str, np.ndarray]  # key -> 与 members[key] 对齐的初始组内权重
    median_me: float
    p30: float
    p70: float
    pool_size: int
    hs_universe_count: int
    bm_excluded_share: float
    complete: bool


def form_six_portfolios(
    data: RiskMarketData,
    y: int,
    f_idx: int,
    effective_end_date: str,
) -> FormationPortfolio:
    f_date = data.trade_dates[f_idx]
    codes = list(data.stock_codes)
    fy_end = f"{y - 1}-12-31"
    hs_indices: list[int] = []
    for i, c in enumerate(codes):
        if not is_hs_a_share_code(c):
            continue
        if data.list_date_by_code is not None:
            ld = data.list_date_by_code.get(c)
            if ld and to_iso_date(ld) > f_date:
                continue
        dd = data.delist_date_by_code.get(c)
        if dd and to_iso_date(dd) <= f_date:
            continue
        hs_indices.append(i)

    pool_idx: list[int] = []
    be_vals: list[float] = []
    me_vals: list[float] = []
    for i in hs_indices:
        if data.is_st is not None and float(data.is_st[f_idx, i]) != 0.0:
            continue
        if float(data.tradestatus[f_idx, i]) != 1.0:
            continue
        me = float(data.total_mv_wan[f_idx, i])
        if not math.isfinite(me) or me <= 0.0:
            continue
        be = be_common_wan_from_row(data.balancesheet.row_at(codes[i], fy_end, f_date))
        if not math.isfinite(be):
            continue
        pool_idx.append(i)
        me_vals.append(me)
        be_vals.append(be)

    members: dict[str, list[int]] = {k: [] for k in PORTFOLIO_KEYS}
    init_w: dict[str, np.ndarray] = {}
    median_me = math.nan
    p30 = math.nan
    p70 = math.nan

    if pool_idx:
        me_arr = np.asarray(me_vals, dtype=np.float64)
        bm_arr = np.asarray(be_vals, dtype=np.float64) / me_arr
        median_me = float(np.median(me_arr))
        p30, p70 = (float(x) for x in np.quantile(bm_arr, [0.3, 0.7], method="linear"))
        for j, gi in enumerate(pool_idx):
            s_tag = "S" if me_vals[j] <= median_me else "B"
            b_tag = "L" if bm_arr[j] <= p30 else ("M" if bm_arr[j] <= p70 else "H")
            members[f"{s_tag}_{b_tag}"].append(gi)
        for key in PORTFOLIO_KEYS:
            mlist = members[key]
            if mlist:
                w = np.array([float(data.total_mv_wan[f_idx, gi]) for gi in mlist], dtype=np.float64)
                w = w / w.sum()
                init_w[key] = w
            else:
                init_w[key] = np.zeros(0, dtype=np.float64)

    hs_cnt = len(hs_indices)
    pool_cnt = len(pool_idx)
    bm_excl = (1.0 - pool_cnt / hs_cnt) if hs_cnt > 0 else 1.0
    complete = bool(pool_cnt > 0 and all(len(members[k]) > 0 for k in PORTFOLIO_KEYS))
    return FormationPortfolio(
        formation_year=y,
        formation_date=f_date,
        effective_end=effective_end_date,
        members=members,
        init_weights=init_w,
        median_me=median_me,
        p30=p30,
        p70=p70,
        pool_size=pool_cnt,
        hs_universe_count=hs_cnt,
        bm_excluded_share=bm_excl,
        complete=complete,
    )


@dataclass
class FF3Computation:
    trade_dates: tuple[str, ...]
    df: pl.DataFrame
    ff_params: dict[str, Any]
    ff_params_hash: str
    formation_audit: list[dict[str, Any]]
    requested_start_date: str
    actual_start_date: str | None
    start_shifted: bool
    shift_reason: str | None
    t0_offset_trading_days: int


def compute_ff3(
    data: RiskMarketData,
    *,
    y_1y: Any = None,
    start_date: str = DEFAULT_FF_START_DATE,
    end_date: str | None = None,
) -> FF3Computation:
    t_all = list(data.trade_dates)
    T = data.T
    req_start = to_iso_date(start_date)
    end_iso = to_iso_date(end_date) if end_date is not None else t_all[-1]

    # 1) 所有 6 月形成日 F_y = 当年 6 月最后一个交易日
    june_days: dict[int, int] = {}
    for i, t in enumerate(t_all):
        y = int(t[:4])
        if t[5:7] == "06" and (i + 1 == len(t_all) or t_all[i + 1][:7] != f"{y}-06"):
            june_days[y] = i

    years_sorted = sorted(june_days.keys())
    formations: list[FormationPortfolio] = []
    for pos, y in enumerate(years_sorted):
        f_idx = june_days[y]
        eff_end = t_all[june_days[years_sorted[pos + 1]]] if pos + 1 < len(years_sorted) else t_all[-1]
        formations.append(form_six_portfolios(data, y, f_idx, eff_end))

    rf_all, fb_all, locf_all = compute_rf_series(t_all, y_1y)
    r_mat = data.returns_matrix()
    # 脏数据收益率（如 1+r<=0 置 NaN 后）在组合收益中按 0 处理并记录
    r_clean = np.where(np.isfinite(r_mat), r_mat, 0.0)

    # 市场组合当日在市掩码（含 ST 与 BE<=0，排 BJ）
    hs_arr = np.array([is_hs_a_share_code(c) for c in data.stock_codes], dtype=bool)
    delist_iso = {c: to_iso_date(v) for c, v in data.delist_date_by_code.items() if v}

    # 从 req_start 起寻找首个被完整形成区间覆盖的交易日
    first_req_idx = int(np.searchsorted(t_all, req_start, side="left"))
    last_end_idx = int(np.searchsorted(t_all, end_iso, side="right")) - 1

    def _formation_covering(idx_s: int) -> FormationPortfolio | None:
        if idx_s < 0 or idx_s >= T:
            return None
        t = t_all[idx_s]
        for f in formations:
            if f.formation_date < t <= f.effective_end:
                return f
        return None

    s_actual = max(0, first_req_idx)
    while s_actual <= last_end_idx:
        f_cov = _formation_covering(s_actual)
        if f_cov is not None and f_cov.complete:
            break
        s_actual += 1

    actual_start: str | None = t_all[s_actual] if s_actual <= last_end_idx else None
    shifted = (actual_start is not None and actual_start != t_all[first_req_idx]) if first_req_idx < T else False
    shift_reason: str | None = None
    if shifted:
        shift_reason = "deferred_to_first_complete_formation_window"
    t0_offset = (s_actual - first_req_idx) if first_req_idx < T else 0

    # 2) 逐日模拟（从首个有效形成区间起点或 start_idx 前一交易日权重漂移起，保证区间内漂移精确）
    sim_start = s_actual
    if sim_start <= last_end_idx and actual_start is not None:
        f0 = _formation_covering(sim_start)
        # 为严格满足“漂移权重从 F_y 收盘初始化逐日演化”（含 start_date 切在年中情形），
        # 若 sim_start 之前还存在同一形成区间的交易日，则从区间首日起模拟并只截取 [sim_start, last_end]。
        interval_days = [i for i in range(T) if f0 is not None and f0.formation_date < t_all[i] <= f0.effective_end]
        if interval_days and interval_days[0] < sim_start:
            sim_start = interval_days[0]

    # 权重状态按当前生效组合维护
    active_formation: FormationPortfolio | None = None
    cur_w: dict[str, np.ndarray] = {}
    cur_members: dict[str, list[int]] = {}

    out_rows: list[dict[str, Any]] = []
    rf_map = {i: (float(rf_all[i]), bool(fb_all[i]), bool(locf_all[i])) for i in range(T)}

    for s in range(max(0, sim_start), min(T, last_end_idx + 1)):
        t = t_all[s]
        f_cov = _formation_covering(s)
        if f_cov is None:
            continue
        if active_formation is None or f_cov.formation_date != active_formation.formation_date:
            # 进入新形成区间（s > F_new）：切换到 F_new 收盘 ME 权重
            active_formation = f_cov
            cur_members = {k: list(f_cov.members[k]) for k in PORTFOLIO_KEYS}
            cur_w = {k: np.array(f_cov.init_weights[k], dtype=np.float64, copy=True) for k in PORTFOLIO_KEYS}

        r_today = r_clean[s, :]
        r_raw_today = r_mat[s, :]  # 保留不可定义收益的 NaN 供 R_mkt 分子分母同步剔除
        r_s = {k: 0.0 for k in PORTFOLIO_KEYS}
        for k in PORTFOLIO_KEYS:
            mlist = cur_members[k]
            if mlist:
                w = cur_w[k]
                r_s[k] = float(np.dot(w, r_today[mlist]))

        smb = (r_s["S_L"] + r_s["S_M"] + r_s["S_H"]) / 3.0 - (r_s["B_L"] + r_s["B_M"] + r_s["B_H"]) / 3.0
        hml = (r_s["S_H"] + r_s["B_H"]) / 2.0 - (r_s["S_L"] + r_s["B_L"]) / 2.0

        # R_mkt：AllA_t（在市，含 ST/BE<=0）× 前一日 ME_{s-1}>0
        r_mkt = 0.0
        if s >= 1:
            me_prev = data.total_mv_wan[s - 1]
            r_mkt_mask = hs_arr & np.isfinite(me_prev) & (me_prev > 0.0)
            for i, c in enumerate(data.stock_codes):
                if not r_mkt_mask[i]:
                    continue
                dd = delist_iso.get(c)
                if dd and dd <= t:
                    r_mkt_mask[i] = False
                    continue
                if data.list_date_by_code is not None:
                    ld = data.list_date_by_code.get(c)
                    if ld and to_iso_date(ld) > t:
                        r_mkt_mask[i] = False
                        continue
            r_mkt_mask &= np.isfinite(r_raw_today)
            den = float(np.sum(me_prev[r_mkt_mask]))
            if den > 0.0:
                r_mkt = float(np.sum(me_prev[r_mkt_mask] * r_raw_today[r_mkt_mask]) / den)

        rf_t, fb_t, locf_t = rf_map[s]
        mkt = r_mkt - rf_t

        if s >= s_actual:
            row: dict[str, Any] = {
                "trade_date": t,
                "MKT": float(mkt),
                "SMB": float(smb),
                "HML": float(hml),
                "R_mkt": float(r_mkt),
                "RF": float(rf_t),
                "rf_fallback_zero": bool(fb_t),
                "rf_locf_flag": bool(locf_t),
                "formation_date": f_cov.formation_date,
                "pool_count": int(f_cov.pool_size),
                "bm_excluded_share": float(f_cov.bm_excluded_share),
            }
            for k in PORTFOLIO_KEYS:
                row[f"n_{k}"] = len(cur_members[k])
            out_rows.append(row)

        # 收盘后漂移权重：摘牌清零（delist_date <= t），组内归一（残余按比例再投本组其余股票）
        for k in PORTFOLIO_KEYS:
            mlist = cur_members[k]
            if not mlist:
                continue
            w_new = cur_w[k] * (1.0 + r_today[mlist])
            for pos_i, gi in enumerate(mlist):
                code_i = data.stock_codes[gi]
                dd = delist_iso.get(code_i)
                if dd and dd <= t:
                    w_new[pos_i] = 0.0
                if not math.isfinite(float(w_new[pos_i])) or w_new[pos_i] < 0.0:
                    w_new[pos_i] = 0.0
            tot = float(w_new.sum())
            cur_w[k] = w_new / tot if tot > 0.0 else w_new

    cols_order = [
        "trade_date", "MKT", "SMB", "HML", "R_mkt", "RF", "rf_fallback_zero", "rf_locf_flag",
        "formation_date", "pool_count", "bm_excluded_share",
    ] + [f"n_{k}" for k in PORTFOLIO_KEYS]
    if out_rows:
        df = pl.DataFrame(out_rows).select(cols_order)
    else:
        schema: dict[str, Any] = {
            "trade_date": pl.String, "formation_date": pl.String,
            "MKT": pl.Float64, "SMB": pl.Float64, "HML": pl.Float64, "R_mkt": pl.Float64, "RF": pl.Float64,
            "rf_fallback_zero": pl.Boolean, "rf_locf_flag": pl.Boolean,
            "pool_count": pl.Int64, "bm_excluded_share": pl.Float64,
        }
        for k in PORTFOLIO_KEYS:
            schema[f"n_{k}"] = pl.Int64
        df = pl.DataFrame([], schema=schema).select(cols_order)

    formation_audit = [
        {
            "formation_year": f.formation_year,
            "formation_date": f.formation_date,
            "effective_end": f.effective_end,
            "pool_size": f.pool_size,
            "hs_universe_count": f.hs_universe_count,
            "median_me_wan": f.median_me if math.isfinite(f.median_me) else None,
            "p30_bm": f.p30 if math.isfinite(f.p30) else None,
            "p70_bm": f.p70 if math.isfinite(f.p70) else None,
            "counts": {k: len(f.members[k]) for k in PORTFOLIO_KEYS},
            "bm_excluded_share": f.bm_excluded_share,
            "complete": f.complete,
        }
        for f in formations
    ]

    return FF3Computation(
        trade_dates=tuple(df["trade_date"].to_list()) if df.height else (),
        df=df,
        ff_params=dict(FF_PARAMS),
        ff_params_hash=compute_ff_params_hash(),
        formation_audit=formation_audit,
        requested_start_date=req_start,
        actual_start_date=actual_start,
        start_shifted=bool(shifted),
        shift_reason=shift_reason,
        t0_offset_trading_days=int(t0_offset),
    )


# ---------------------------------------------------------------------------
# CH-3 对照诊断门禁（纯本地函数，绝不下载）
# ---------------------------------------------------------------------------


def _read_table_any(source: Any, *, allow_xlsx: bool = True) -> tuple[pl.DataFrame, str | None, str | None]:
    """读取 CH-3 表或本地文件 → `(polars_df, resolved_path_or_None, sha256_or_None)`。"""
    if isinstance(source, str) and source.startswith(("http://", "https://")):
        raise FactorCliError("invalid_arguments", "T6 禁止联网下载 CH-3；请由 D0/外部预检提供本地文件或内存表")
    if isinstance(source, pl.DataFrame):
        return source, None, None
    if isinstance(source, (str, Path)):
        p = Path(source).resolve()
        if not p.is_file():
            raise FactorCliError("snapshot_not_found", f"CH-3 文件不存在: {p}")
        suffix = p.suffix.lower()
        fsha = sha256_file(p)
        if suffix in (".xlsx", ".xlsm"):
            if not allow_xlsx:
                raise FactorCliError("invalid_arguments", f"不支持读取的表类型: {p}")
            import openpyxl  # type: ignore[import-untyped]

            wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
            try:
                ws = wb.worksheets[0]
                rows_iter = ws.iter_rows(values_only=True)
                header = None
                records: list[dict[str, Any]] = []
                for row_vals in rows_iter:
                    if header is None:
                        if any(v is not None for v in row_vals):
                            header = [str(h).strip() if h is not None else f"col_{j}" for j, h in enumerate(row_vals)]
                        continue
                    if not any(v is not None for v in row_vals):
                        continue
                    records.append({header[j]: v for j, v in enumerate(row_vals) if j < len(header)})
            finally:
                wb.close()
            df_x = pl.from_dicts(records) if records else pl.DataFrame()
            return df_x, str(p), fsha
        if suffix == ".parquet":
            return pl.read_parquet(p), str(p), fsha
        if suffix == ".csv":
            return pl.read_csv(p), str(p), fsha
        raise FactorCliError("invalid_arguments", f"不支持的 CH-3 文件格式: {p}")
    if isinstance(source, pl.Series):
        raise FactorCliError("invalid_arguments", "CH-3 输入需为 DataFrame 或本地文件路径")
    if hasattr(source, "to_dict") and hasattr(source, "columns"):  # 可选外部 pandas DataFrame 对象（本包不依赖 pandas）
        return pl.from_dicts(list(source.to_dict(orient="records"))), None, None
    if isinstance(source, Sequence):
        return pl.from_dicts(list(source)), None, None
    raise FactorCliError("invalid_arguments", f"不支持的 CH-3 输入类型: {type(source)!r}")


def _norm_col_lookup(cols: Sequence[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for c in cols:
        out[str(c).strip().lower()] = c
    return out


def _date_str_from_val(v: Any) -> str:
    import datetime as _dt

    if isinstance(v, _dt.datetime):
        return v.date().isoformat()
    if isinstance(v, _dt.date):
        return v.isoformat()
    s = str(v).strip()
    if s.endswith(" 00:00:00"):
        s = s[:10]
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return to_iso_date(s)


def check_ff3_against_ch3(
    local_ff: Any,
    ch3_source: Any,
    *,
    threshold: float = 0.5,
    ch3_url: str | None = None,
    ch3_data_cutoff: str | None = None,
) -> dict[str, Any]:
    """对齐重叠交易日计算 Pearson 相关与均值/std 比。

    通过条件：`corr(MKT_local, mktrf_CH3) >= threshold` 且 `corr(SMB_local, SMB_CH3) >= threshold`
    （任一 `< threshold` 或重叠样本不足 → `approved=false`，绝不自动调参）。
    `VMG` 仅作参考列打印，`HML` 相关只作诊断记录、不替代 `SMB` 门禁也不混入 `VMG`。
    """
    ldf, lpath, lsha = _read_table_any(local_ff)
    cdf, cpath, csha = _read_table_any(ch3_source)

    lcols = _norm_col_lookup(ldf.columns)
    ccols = _norm_col_lookup(cdf.columns)

    def _pick(lookup: dict[str, str], names: Sequence[str]) -> str | None:
        for n in names:
            if n.lower() in lookup:
                return lookup[n.lower()]
        return None

    ld_col = _pick(lcols, ("trade_date", "date"))
    cd_col = _pick(ccols, ("date", "trade_date"))
    mkt_col = _pick(lcols, ("mkt", "mktrf"))
    smb_col = _pick(lcols, ("smb",))
    ch_mkt_col = _pick(ccols, ("mktrf", "mkt"))
    ch_smb_col = _pick(ccols, ("smb",))
    ch_hml_col = _pick(ccols, ("hml",))
    l_hml_col = _pick(lcols, ("hml",))
    ch_vmg_col = _pick(ccols, ("vmg",))

    missing_cols = [
        name for name, col in (
            ("local.trade_date", ld_col), ("local.MKT", mkt_col), ("local.SMB", smb_col),
            ("ch3.date", cd_col), ("ch3.mktrf", ch_mkt_col), ("ch3.SMB", ch_smb_col),
        ) if col is None
    ]
    if missing_cols:
        raise FactorCliError("invalid_arguments", f"CH-3 门禁缺少必要列: {missing_cols}")

    ld_s, cd_s = str(ld_col), str(cd_col)
    mkt_s, smb_s = str(mkt_col), str(smb_col)
    ch_mkt_s, ch_smb_s = str(ch_mkt_col), str(ch_smb_col)

    lsub = ldf.select([
        pl.col(ld_s).map_elements(_date_str_from_val, return_dtype=pl.String).alias("date"),
        pl.col(mkt_s).cast(pl.Float64).alias("MKT_local"),
        pl.col(smb_s).cast(pl.Float64).alias("SMB_local"),
        *([pl.col(str(l_hml_col)).cast(pl.Float64).alias("HML_local")] if l_hml_col else []),
    ]).unique(subset=["date"], keep="first")

    ch_select = [
        pl.col(cd_s).map_elements(_date_str_from_val, return_dtype=pl.String).alias("date"),
        pl.col(ch_mkt_s).cast(pl.Float64).alias("mktrf_CH3"),
        pl.col(ch_smb_s).cast(pl.Float64).alias("SMB_CH3"),
    ]
    if ch_hml_col:
        ch_select.append(pl.col(ch_hml_col).cast(pl.Float64).alias("HML_CH3"))
    if ch_vmg_col:
        ch_select.append(pl.col(ch_vmg_col).cast(pl.Float64).alias("VMG_CH3"))
    csub = cdf.select(ch_select).unique(subset=["date"], keep="first")

    joined = lsub.join(csub, on="date", how="inner").sort("date")
    joined = joined.filter(pl.col("MKT_local").is_finite() & pl.col("mktrf_CH3").is_finite() & pl.col("SMB_local").is_finite() & pl.col("SMB_CH3").is_finite())

    n_overlap = int(joined.height)
    corr_mkt: float | None = None
    corr_smb: float | None = None
    corr_hml_diag: float | None = None
    corr_mkt_vmg_ref: float | None = None

    def _corr(a: np.ndarray, b: np.ndarray) -> float | None:
        if a.shape[0] < 2 or float(np.std(a)) < 1e-15 or float(np.std(b)) < 1e-15:
            return None
        val = float(np.corrcoef(a, b)[0, 1])
        return val if math.isfinite(val) else None

    if n_overlap >= 2:
        arr_ml = joined["MKT_local"].to_numpy()
        arr_cl = joined["mktrf_CH3"].to_numpy()
        arr_ms = joined["SMB_local"].to_numpy()
        arr_cs = joined["SMB_CH3"].to_numpy()
        corr_mkt = _corr(arr_ml, arr_cl)
        corr_smb = _corr(arr_ms, arr_cs)
        if "HML_local" in joined.columns and "HML_CH3" in joined.columns:
            sub_h = joined.filter(pl.col("HML_local").is_finite() & pl.col("HML_CH3").is_finite())
            if sub_h.height >= 2:
                corr_hml_diag = _corr(sub_h["HML_local"].to_numpy(), sub_h["HML_CH3"].to_numpy())
        if "VMG_CH3" in joined.columns:
            sub_v = joined.filter(pl.col("MKT_local").is_finite() & pl.col("VMG_CH3").is_finite())
            if sub_v.height >= 2:
                corr_mkt_vmg_ref = _corr(sub_v["MKT_local"].to_numpy(), sub_v["VMG_CH3"].to_numpy())
        mean_ml, mean_cl = float(arr_ml.mean()), float(arr_cl.mean())
        mean_ms, mean_cs = float(arr_ms.mean()), float(arr_cs.mean())
        std_ml, std_cl = float(arr_ml.std(ddof=1)), float(arr_cl.std(ddof=1))
        std_ms, std_cs = float(arr_ms.std(ddof=1)), float(arr_cs.std(ddof=1))
    else:
        mean_ml = mean_cl = mean_ms = mean_cs = math.nan
        std_ml = std_cl = std_ms = std_cs = math.nan

    # 精确数学 0.5 容许 1e-12 浮点舍入；0.49 等明确低于阈值一律拒绝
    eff_threshold = threshold - 1e-12
    approved = (
        n_overlap >= 2
        and corr_mkt is not None
        and corr_smb is not None
        and corr_mkt >= eff_threshold
        and corr_smb >= eff_threshold
    )

    def _f(x: float) -> float | None:
        return float(x) if math.isfinite(x) else None

    return {
        "approved": bool(approved),
        "threshold": threshold,
        "corr_mkt": corr_mkt,
        "corr_smb": corr_smb,
        "corr_hml_diagnostic_only": corr_hml_diag,
        "mean_local_mkt": _f(mean_ml),
        "mean_ch3_mktrf": _f(mean_cl),
        "mean_local_smb": _f(mean_ms),
        "mean_ch3_smb": _f(mean_cs),
        "std_ratio_mkt_local_over_ch3": _f(std_ml / std_cl) if std_cl and math.isfinite(std_cl) and abs(std_cl) > 1e-15 else None,
        "std_ratio_smb_local_over_ch3": _f(std_ms / std_cs) if std_cs and math.isfinite(std_cs) and abs(std_cs) > 1e-15 else None,
        "overlap_rows": n_overlap,
        "ch3_source_path": cpath,
        "ch3_source_sha256": csha,
        "ch3_url": ch3_url,
        "ch3_data_cutoff": ch3_data_cutoff,
        "local_ff_path": lpath,
        "local_ff_sha256": lsha,
        "vmg_reference_only": {
            "corr_mkt_local_with_vmg_reference": corr_mkt_vmg_ref,
            "note": "CH-3 VMG 只作额外参考，绝不混入或替代 HML",
        },
        "no_auto_tuning_notice": "任一相关系数 <0.5 判 approved=false 触发人工复核；严禁自动调参凑相关",
    }


# ---------------------------------------------------------------------------
# 不可变分段物化 `derived_inputs/ff3/<derived_input_id>/`
# ---------------------------------------------------------------------------

FF3_MANIFEST_FILENAME = "manifest.json"


@dataclass
class FF3Materialization:
    derived_input_id: str
    directory: Path
    manifest_path: Path
    manifest: dict[str, Any]
    ff_parquet_sha256: str
    ff_params_hash: str
    ch3_gate: dict[str, Any] | None
    external_input_binding: dict[str, Any]
    reused: bool


def materialize_ff3(
    data: RiskMarketData,
    *,
    store_dir: str | Path | None = None,
    y_1y: Any = None,
    start_date: str = DEFAULT_FF_START_DATE,
    end_date: str | None = None,
    ch3_source: Any = None,
    ch3_url: str | None = None,
    ch3_data_cutoff: str | None = None,
    input_snapshot_ref: Mapping[str, Any] | None = None,
) -> FF3Materialization:
    """计算 `ff3_classic_bm_v1` 并落不可变目录；可选对本地外部 CH-3 文件跑门禁并写入 manifest。

    `ch3_source` 未提供时 `ch3_gate` 记 `status="not_evaluated_external_not_staged"`，`approved=None`
    （T5 `approved_default` 由后续 T11 流程在门禁 `approved=true` 后才允许；本层不擅自放行）。
    """
    store_root = resolve_store_root(store_dir, for_write=True)
    base_dir = store_root / "derived_inputs" / "ff3"
    base_dir.mkdir(parents=True, exist_ok=True)

    comp = compute_ff3(data, y_1y=y_1y, start_date=start_date, end_date=end_date)
    ch3_gate: dict[str, Any] | None = None
    if ch3_source is not None:
        ch3_gate = check_ff3_against_ch3(
            comp.df, ch3_source, ch3_url=ch3_url, ch3_data_cutoff=ch3_data_cutoff
        )

    ff_params_hash = comp.ff_params_hash
    key_payload = {
        "kind": "ff3_materialization_v1",
        "ff_params_hash": ff_params_hash,
        "requested_start_date": comp.requested_start_date,
        "end_date": end_date,
        "input_data_version": data.input_data_version,
        "input_snapshot_ref": dict(input_snapshot_ref) if input_snapshot_ref else None,
        "ch3_gate": ch3_gate,
        "df_sha256": hashlib.sha256(comp.df.write_csv().encode("utf-8")).hexdigest(),
    }
    materialization_key = C.canonical_sha256(key_payload)
    derived_input_id = materialization_key.split(":", 1)[1][:16]
    final_dir = base_dir / derived_input_id
    manifest_path = final_dir / FF3_MANIFEST_FILENAME

    if final_dir.exists():
        if not manifest_path.exists():
            raise FactorCliError("snapshot_integrity_mismatch", f"FF3 派生目录不完整: {final_dir}")
        m_old = json.loads(manifest_path.read_text(encoding="utf-8"))
        if m_old.get("materialization_key") != materialization_key:
            raise FactorCliError("snapshot_integrity_mismatch", f"FF3 同 ID 键冲突: {final_dir}")
        segs = m_old["segments"]
        for s in segs:
            if sha256_file(final_dir / s["path"]) != s["sha256"]:
                raise FactorCliError("snapshot_integrity_mismatch", f"FF3 已物化段 SHA 损坏: {s['path']}")
        return FF3Materialization(
            derived_input_id=derived_input_id,
            directory=final_dir,
            manifest_path=manifest_path,
            manifest=m_old,
            ff_parquet_sha256=m_old["ff_parquet_sha256"],
            ff_params_hash=ff_params_hash,
            ch3_gate=m_old.get("ch3_gate"),
            external_input_binding={
                "bench_index_code": "000905",
                "beta_market_index_code": "000300",
                "ff_spec_version": FF_SPEC_VERSION,
                "ff_params_hash": ff_params_hash,
                "ff_parquet_sha256": m_old["ff_parquet_sha256"],
            },
            reused=True,
        )

    tmp_dir = Path(tempfile.mkdtemp(prefix=f".tmp-{derived_input_id}-", dir=base_dir))
    try:
        (tmp_dir / "segments").mkdir(parents=True)

        df = comp.df
        # 不可变分段（每段 <= 500 个交易日；首段即基线前缀文件，其 SHA256 = ff_parquet_sha256）
        seg_entries: list[dict[str, Any]] = []
        seg_days = 500
        for seg_i, start in enumerate(range(0, df.height, seg_days)):
            sub = df.slice(start, seg_days)
            rel = f"segments/ff3_seg_{seg_i:05d}.parquet"
            sp = tmp_dir / rel
            pq.write_table(sub.to_arrow(), sp, compression="zstd")
            seg_entries.append({
                "path": rel,
                "sha256": sha256_file(sp),
                "start_date": sub["trade_date"][0],
                "end_date": sub["trade_date"][-1],
                "rows": sub.height,
            })
        if not seg_entries:
            # 空结果也落一个 schema 完整的空基线段，避免不存在的 ff_parquet_sha256
            rel = "segments/ff3_seg_00000.parquet"
            sp = tmp_dir / rel
            pq.write_table(df.to_arrow(), sp, compression="zstd")
            seg_entries.append({
                "path": rel, "sha256": sha256_file(sp), "start_date": None, "end_date": None, "rows": 0,
            })

        ff_parquet_sha = seg_entries[0]["sha256"]
        gate_summary: dict[str, Any]
        if ch3_gate is not None:
            gate_summary = {**ch3_gate, "status": "evaluated"}
        else:
            gate_summary = {
                "status": "not_evaluated_external_not_staged",
                "approved": None,
                "ch3_url": ch3_url,
                "ch3_data_cutoff": ch3_data_cutoff,
            }

        manifest: dict[str, Any] = {
            "schema": FF3_MANIFEST_SCHEMA,
            "ff_spec_version": FF_SPEC_VERSION,
            "derived_input_id": derived_input_id,
            "materialization_key": materialization_key,
            "ff_params": comp.ff_params,
            "ff_params_hash": ff_params_hash,
            "beta_market_index_code": "000300",
            "ff_parquet_sha256": ff_parquet_sha,
            "baseline_prefix_segment": seg_entries[0]["path"],
            "segments": seg_entries,
            "columns": list(df.columns),
            "units": "daily_decimal_return",
            "requested_start_date": comp.requested_start_date,
            "actual_start_date": comp.actual_start_date,
            "start_shifted": comp.start_shifted,
            "shift_reason": comp.shift_reason,
            "t0_offset_trading_days": comp.t0_offset_trading_days,
            "start_date": df["trade_date"][0] if df.height else None,
            "end_date": df["trade_date"][-1] if df.height else None,
            "formation_audit": comp.formation_audit,
            "ch3_gate": gate_summary,
            "ch3_approved": gate_summary.get("approved"),
            "input_data_version": data.input_data_version,
            "input_snapshot_ref": dict(input_snapshot_ref) if input_snapshot_ref else None,
            "delisted_residual_rule_disclosure": "退市残值按比例再投资本组其余股票",
        }
        write_json_atomic(tmp_dir / FF3_MANIFEST_FILENAME, manifest)
    
        os.rename(tmp_dir, final_dir)
    except BaseException:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    return FF3Materialization(
        derived_input_id=derived_input_id,
        directory=final_dir,
        manifest_path=manifest_path,
        manifest=manifest,
        ff_parquet_sha256=ff_parquet_sha,
        ff_params_hash=ff_params_hash,
        ch3_gate=gate_summary,
        external_input_binding={
            "bench_index_code": "000905",
            "beta_market_index_code": "000300",
            "ff_spec_version": FF_SPEC_VERSION,
            "ff_params_hash": ff_params_hash,
            "ff_parquet_sha256": ff_parquet_sha,
        },
        reused=False,
    )
