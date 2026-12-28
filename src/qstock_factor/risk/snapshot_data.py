"""从已校验的冻结输入快照（`factor_input_snapshot_manifest/v1`）组装 T6 计算容器 `RiskMarketData`。

- 先调用 `store.input_snapshot.load_input_snapshot` 完整核对 manifest 身份载荷 `input_data_version`、
  所有 `files[]` 分片 SHA256、行数与价格面板一致性；`partial_test_mode=true` 默认拒绝加载。
- 额外业务分片按 `files[].kind` 读取本地 Parquet（不联网、零 PG），兼容 Tushare 常见列名别名。
- 面板 `m_common` 保持为**复权乘数浮点阵**（`close_qfq = close_raw * m_common`），绝不当作截面掩码；
  风险截面 `U_t` 由 `RiskMarketData.universe_mask` 按「已上市未摘牌沪深 A（非北交所、含 ST）」或显式 `u_mask` 给出。
"""
from __future__ import annotations

import bisect
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from qstock_factor.domain.universe import IndustryRecord, bare_stock_code
from qstock_factor.risk.data import RiskMarketData, norm_index_code
from qstock_factor.risk.financials import FinancialStatementIndex, to_iso_date
from qstock_factor.store.input_snapshot import load_input_snapshot


def _pick_col(df: pl.DataFrame, candidates: Sequence[str]) -> str | None:
    for c in candidates:
        if c in df.columns:
            return c
    return None


def _float_series(df: pl.DataFrame, col: str | None) -> list[float]:
    if col is None or col not in df.columns:
        return [np.nan] * df.height
    return [float(v) if v is not None else np.nan for v in df[col].to_list()]


def _matrix_from_long(
    frames: Sequence[pl.DataFrame],
    *,
    value_cols: Sequence[str],
    date_cols: Sequence[str] = ("trade_date",),
    trade_dates: Sequence[str],
    stock_codes: Sequence[str],
) -> tuple[np.ndarray, np.ndarray]:
    """将长表按 (日期, 股票) 映射到 `(T,N)` 数值矩阵与存在掩码（重复键取后出现的非 NaN 值）。"""
    T, N = len(trade_dates), len(stock_codes)
    mat = np.full((T, N), np.nan, dtype=np.float64)
    present = np.zeros((T, N), dtype=bool)
    d_map = {d: i for i, d in enumerate(trade_dates)}
    c_map = {c: i for i, c in enumerate(stock_codes)}
    for df in frames:
        if df.height == 0:
            continue
        dcol = _pick_col(df, date_cols)
        ccol = _pick_col(df, ("stock_code", "con_code", "ts_code"))
        vcol = _pick_col(df, value_cols)
        if dcol is None or ccol is None or vcol is None:
            continue
        vals = _float_series(df, vcol)
        for d_raw, c_raw, val in zip(df[dcol].to_list(), df[ccol].to_list(), vals):
            if d_raw is None or c_raw is None:
                continue
            d_iso = to_iso_date(d_raw)
            try:
                c6 = bare_stock_code(str(c_raw))
            except ValueError:
                continue
            if d_iso not in d_map or c6 not in c_map:
                continue
            ti, ci = d_map[d_iso], c_map[c6]
            present[ti, ci] = True
            if np.isfinite(val):
                mat[ti, ci] = val
    return mat, present


def load_risk_market_data(
    snapshot_path: str | Path, *, allow_partial: bool = False
) -> RiskMarketData:
    """校验并读取冻结输入快照，组装 `RiskMarketData`（同时把 1 年国债收益率百分数原值挂到 `source_refs`）。"""
    loaded = load_input_snapshot(snapshot_path, allow_partial=allow_partial)
    base_dir = loaded.manifest_path.resolve().parent
    manifest = loaded.manifest
    dates = loaded.trade_dates
    codes = loaded.stock_codes
    T = len(dates)
    arrs = loaded.arrays

    by_kind: dict[str, list[Path]] = {}
    for entry in manifest["files"]:
        kind = str(entry.get("kind", ""))
        p = (base_dir / str(entry["path"])).resolve()
        if p.suffix.lower() == ".parquet":
            by_kind.setdefault(kind, []).append(p)
    for v in by_kind.values():
        v.sort()

    def read_kinds(kinds: Sequence[str]) -> list[pl.DataFrame]:
        out: list[pl.DataFrame] = []
        for k in kinds:
            for p in by_kind.get(k, []):
                out.append(pl.read_parquet(str(p)))
        return out

    def concat_kinds(kinds: Sequence[str]) -> pl.DataFrame:
        frames = read_kinds(kinds)
        if not frames:
            return pl.DataFrame()
        return pl.concat(frames, how="diagonal_relaxed")

    rtp_raw = manifest.get("report_type_priority") or ["1"]
    report_type_priority = tuple(str(x) for x in rtp_raw)
    income_df = concat_kinds(("income",))
    bs_df = concat_kinds(("balancesheet", "balance_sheet"))
    cf_df = concat_kinds(("cashflow", "cash_flow"))

    # daily_basic：turn 为百分数（如 2.0 表示 2%）；close_price 避免与面板 raw_close/close 列冲突
    db_frames = read_kinds(("daily_basic",))
    total_mv_wan, _ = _matrix_from_long(db_frames, value_cols=("total_mv", "total_mv_wan"), trade_dates=dates, stock_codes=codes)
    circ_mv_wan, _ = _matrix_from_long(db_frames, value_cols=("circ_mv", "circ_mv_wan"), trade_dates=dates, stock_codes=codes)
    total_share_wan, _ = _matrix_from_long(db_frames, value_cols=("total_share", "total_share_wan"), trade_dates=dates, stock_codes=codes)
    close_db, _ = _matrix_from_long(
        db_frames, value_cols=("close_price", "close_px", "close_db"), trade_dates=dates, stock_codes=codes
    )
    turn_pct, _ = _matrix_from_long(db_frames, value_cols=("turn", "turnover_rate"), trade_dates=dates, stock_codes=codes)
    _, daily_basic_present = _matrix_from_long(
        db_frames, value_cols=("total_mv", "total_mv_wan", "turn"), trade_dates=dates, stock_codes=codes
    )

    # 面板列非空也可佐证 daily_basic 行存在（total_mv 本身即来自 daily_basic）
    db_present = daily_basic_present | np.isfinite(total_mv_wan)
    turn_pct = np.where(np.isfinite(turn_pct) & (np.asarray(arrs.tradestatus) == 0.0), 0.0, turn_pct)

    # 复权因子分片（优先 adj_factor 列；面板 m_common 为公共锚复权乘数，语义不同单独保留）
    adj_frames = read_kinds(("adj_factor",))
    adj_factor, adj_present = _matrix_from_long(
        adj_frames, value_cols=("adj_factor", "factor", "hfq_factor"), trade_dates=dates, stock_codes=codes
    )
    adj_mat: np.ndarray | None = adj_factor if adj_present.any() else None

    # 股本变更（股）：total_shares 原样视为股；total_share_wan 显式标注万股才换算
    share_events: list[dict[str, Any]] = []
    for s_df in read_kinds(("share_capital", "shares_change", "share_changes")):
        ccol = _pick_col(s_df, ("stock_code", "ts_code"))
        dcol = _pick_col(s_df, ("change_date", "effective_date", "end_date", "trade_date"))
        sh_col = _pick_col(s_df, ("total_shares",))
        unit_mult = 1.0
        if sh_col is None:
            sh_col = _pick_col(s_df, ("total_share_wan",))
            unit_mult = 10000.0
        if ccol and dcol and sh_col:
            for c_raw, d_raw, sh in zip(s_df[ccol].to_list(), s_df[dcol].to_list(), s_df[sh_col].to_list()):
                if c_raw is None or d_raw is None or sh is None:
                    continue
                share_events.append({
                    "stock_code": bare_stock_code(str(c_raw)),
                    "change_date": to_iso_date(d_raw),
                    "total_shares": float(sh) * unit_mult,
                })

    # 指数日行情：按 6 位指数代码分组，在交易日历上 ffill 收盘价后求日收益
    index_ret: dict[str, np.ndarray] = {}
    idx_frames = read_kinds(("index_daily",))
    if idx_frames:
        idf = pl.concat(idx_frames, how="diagonal_relaxed")
        icol = _pick_col(idf, ("index_code", "ts_code", "code"))
        ccol = _pick_col(idf, ("close", "index_close", "close_price"))
        dcol = _pick_col(idf, ("trade_date",))
        if icol and ccol and dcol:
            norm_rows = [
                (norm_index_code(ic), to_iso_date(d), float(c) if c is not None else np.nan)
                for ic, d, c in zip(idf[icol].to_list(), idf[dcol].to_list(), idf[ccol].to_list())
                if ic is not None and d is not None
            ]
            codes_idx = sorted({r[0] for r in norm_rows})
            for idx_code in codes_idx:
                sub = sorted([r for r in norm_rows if r[0] == idx_code and np.isfinite(r[2])], key=lambda r: r[1])
                obs_d = [r[1] for r in sub]
                obs_c = [r[2] for r in sub]
                close_ff = np.full(T, np.nan, dtype=np.float64)
                for ti, dt_iso in enumerate(dates):
                    pos = bisect.bisect_right(obs_d, dt_iso) - 1
                    if pos >= 0:
                        close_ff[ti] = obs_c[pos]
                ret_arr = np.full(T, np.nan, dtype=np.float64)
                for ti in range(1, T):
                    if np.isfinite(close_ff[ti]) and np.isfinite(close_ff[ti - 1]) and close_ff[ti - 1] > 0:
                        ret_arr[ti] = close_ff[ti] / close_ff[ti - 1] - 1.0
                index_ret[idx_code] = ret_arr

    # 指数权重：Tushare index_weight（con_code 为成分股、weight 为百分数）
    iw_frames = read_kinds(("index_weight",))
    iw_df: pl.DataFrame | None = None
    if iw_frames:
        raw_iw = pl.concat(iw_frames, how="diagonal_relaxed")
        icol = _pick_col(raw_iw, ("index_code",))
        ccol = _pick_col(raw_iw, ("con_code", "stock_code", "ts_code"))
        dcol = _pick_col(raw_iw, ("trade_date",))
        wcol = _pick_col(raw_iw, ("weight",))
        if icol and ccol and dcol and wcol:
            iw_df = raw_iw.select([
                pl.col(icol).map_elements(norm_index_code, return_dtype=pl.String).alias("index_code"),
                pl.col(ccol).map_elements(lambda v: bare_stock_code(str(v)), return_dtype=pl.String).alias("stock_code"),
                pl.col(dcol).map_elements(to_iso_date, return_dtype=pl.String).alias("trade_date"),
                pl.col(wcol).cast(pl.Float64, strict=False).alias("weight"),
            ])

    # PIT 成分股快照分片
    csnaps: list[tuple[str, list[str]]] = []
    cs_frames = read_kinds(("constituents", "index_constituents", "zz500_constituents"))
    if cs_frames:
        cdf = pl.concat(cs_frames, how="diagonal_relaxed")
        ccol = _pick_col(cdf, ("stock_code", "con_code", "ts_code"))
        dcol = _pick_col(cdf, ("snapshot_date", "trade_date", "date", "update_date"))
        if ccol and dcol:
            grouped: dict[str, set[str]] = {}
            for d_raw, c_raw in zip(cdf[dcol].to_list(), cdf[ccol].to_list()):
                if d_raw is None or c_raw is None:
                    continue
                grouped.setdefault(to_iso_date(d_raw), set()).add(bare_stock_code(str(c_raw)))
            csnaps = sorted((d, sorted(sc)) for d, sc in grouped.items())

    # stock_basic 上市/摘牌日期
    list_dates: dict[str, str] = {}
    delist_dates: dict[str, str] = {}
    sb_df = concat_kinds(("stock_basic",))
    if sb_df.height and "stock_code" in sb_df.columns:
        ccol = _pick_col(sb_df, ("stock_code", "ts_code"))
        lcol = _pick_col(sb_df, ("list_date",))
        dcol = _pick_col(sb_df, ("delist_date",))
        assert ccol is not None
        for r in sb_df.to_dicts():
            c6 = bare_stock_code(str(r[ccol]))
            if lcol and r.get(lcol):
                list_dates[c6] = to_iso_date(r[lcol])
            if dcol and r.get(dcol):
                delist_dates[c6] = to_iso_date(r[dcol])

    # 申万行业分类
    industry_records: list[IndustryRecord] = []
    sw_df = concat_kinds(("sw_industry_class", "industry_class", "sw_industry"))
    if sw_df.height:
        ccol = _pick_col(sw_df, ("stock_code", "ts_code"))
        bcol = _pick_col(sw_df, ("board_code", "sw_l1_code", "industry_code"))
        dcol = _pick_col(sw_df, ("in_date", "effective_date", "start_date"))
        if ccol and bcol and dcol:
            for r in sw_df.to_dicts():
                if r.get(bcol) is None or r.get(dcol) is None or r.get(ccol) is None:
                    continue
                industry_records.append(IndustryRecord(
                    stock_code=bare_stock_code(str(r[ccol])),
                    board_code=str(r[bcol]).split(".")[0],
                    effective_date=to_iso_date(r[dcol]),
                    source_system="sw",
                ))

    # 中债 1 年国债收益率（百分数原值 -> CNE5 full 日利率小数 /100/365，缺失交易日兜底 0 并标 rf_fallback_zero）
    y_1y_map: dict[str, float] = {}
    rf_df = concat_kinds(("bond_china_yield", "rf", "chinabond_yield"))
    if rf_df.height:
        dcol = _pick_col(rf_df, ("trade_date", "date", "curve_date", "solarday"))
        ycol = _pick_col(rf_df, ("y_1y", "yield_1y", "ytm_1y", "yield", "1y"))
        if dcol and ycol:
            for d_raw, y_raw in zip(rf_df[dcol].to_list(), rf_df[ycol].to_list()):
                if d_raw is None or y_raw is None:
                    continue
                try:
                    yf = float(y_raw)
                except (TypeError, ValueError):
                    continue
                if np.isfinite(yf):
                    y_1y_map[to_iso_date(d_raw)] = yf

    from qstock_factor.risk.ff3 import compute_rf_series

    rf_daily, rf_fb, _ = compute_rf_series(dates, y_1y_map)

    vmode = manifest.get("version_observation_mode", "multi_version_f_ann_date")
    from qstock_factor.risk.financials import RESTATEMENT_BIAS_BY_MODE

    rbias = manifest.get("restatement_bias") or RESTATEMENT_BIAS_BY_MODE.get(
        vmode, "possible_unobserved_in_place_revision"
    )
    version_obs = vmode
    restatement_bias = rbias

    inc_idx = FinancialStatementIndex(income_df, report_type_priority=report_type_priority)
    bs_idx = FinancialStatementIndex(bs_df, report_type_priority=report_type_priority)
    cf_idx = FinancialStatementIndex(cf_df, report_type_priority=report_type_priority)
    if any(ix.using_first_disclosure_fallback for ix in (inc_idx, bs_idx, cf_idx)):
        # 实际数据无 f_ann_date 降级到 first_disclosure_date 时按 spec03:73 强制标单观测模式
        version_obs = "single_f_ann_date_observed_only"
        restatement_bias = RESTATEMENT_BIAS_BY_MODE[version_obs]

    close_raw = np.asarray(arrs.raw_close, dtype=np.float64)
    preclose_raw = np.asarray(arrs.preclose_raw, dtype=np.float64)
    tradestatus = np.asarray(arrs.tradestatus, dtype=np.float64)
    is_st = np.asarray(arrs.is_st, dtype=np.float64)
    m_common = np.asarray(arrs.m_common, dtype=np.float64) if arrs.m_common is not None else None

    data = RiskMarketData(
        trade_dates=dates,
        stock_codes=codes,
        income=inc_idx,
        balancesheet=bs_idx,
        cashflow=cf_idx,
        close_raw=close_raw,
        preclose_raw=preclose_raw,
        tradestatus=tradestatus,
        total_mv_wan=total_mv_wan,
        daily_basic_present=db_present,
        close_db=close_db if np.isfinite(close_db).any() else None,
        total_share_wan=total_share_wan,
        circ_mv_wan=circ_mv_wan,
        turn_pct=turn_pct,
        turn_source=str(manifest.get("turn_source", "input_snapshot_turn_pct")),
        m_common=m_common,
        is_st=is_st,
        list_date_by_code=list_dates or None,
        delist_date_by_code=delist_dates,
        rf_daily=rf_daily,
        rf_fallback_zero_by_day=rf_fb,
        rf_unit_assertion="chinabond_y_1y_percent_divided_by_100_then_365_annual_decimal_to_daily",
        index_ret=index_ret,
        adj_factor=adj_mat,
        shares_change_events=share_events,
        industry_records=industry_records,
        index_weights=iw_df,
        constituent_snapshots=csnaps,
        version_observation_mode=version_obs,
        restatement_bias=restatement_bias,
        report_type_priority=report_type_priority,
        input_data_version=loaded.input_data_version,
        source_refs={
            "input_snapshot_manifest_path": str(loaded.manifest_path),
            "input_snapshot_manifest_sha256": loaded.manifest_sha256,
            "y_1y_percent_by_date": y_1y_map,
        },
    )
    return data
