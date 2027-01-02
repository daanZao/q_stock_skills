"""T9 `backtest` 运行器：共享输入上下文、逐日开盘账本、17 情景矩阵、报告与 Holdout 唯一验收发布。"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import numpy as np
import polars as pl

from qstock_factor import constants
from qstock_factor.apply import backtest as bt_pure
from qstock_factor.apply import fraction_ledger as fl
from qstock_factor.apply import limits as lim_mod
from qstock_factor.apply import lp as lp_mod
from qstock_factor.apply import params as pm
from qstock_factor.domain import contracts as domain_contracts
from qstock_factor.domain import universe as uni_mod
from qstock_factor.errors import FactorCliError
from qstock_factor.research import cross_section as cs_mod
from qstock_factor.research import windows as win_mod
from qstock_factor.risk.benchmark import load_benchmark_weights
from qstock_factor.risk.x_style_store import load_x_style_from_manifest
from qstock_factor.store import input_snapshot as ins
from qstock_factor.store import runs as runs_mod
from qstock_factor.store.snapshots import load_factor_snapshot

from .engine import (
    _align_vector_by_code,
    _bare,
    _check_x_style_ref_materialized,
    _iso,
    _load_kind_rows,
    _trade_calendar_dates,
    in_delist_period_mask,
)

HOLDOUT_START = constants.HOLDOUT_START
L1_L2_L3_MODES = ("index_weight_drift", "stale_anchor_drift", "constituent_proxy_weight")
EMPTY_LEDGER_SHA = "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
REPORT_SIM_FOOTER = (
    "> **report_sim 固定乐观偏差页脚（不作主验收）**：`report_sim` 在开盘以理想化剔除（理想化卖出开盘不可交易持仓、"
    "剔除开盘涨跌停买入）消除可成交性摩擦，产生系统性乐观偏差；历史上尤其在 2015 极端行情中曾把持仓压缩至最小 12 只，"
    "其收益不代表真实可执行净值，不作主验收、非投资建议。"
)


def _to_float_or_none(v: Any) -> float | None:
    if v is None:
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _polars_rows(df_rows: list[dict[str, Any]], schema: dict[str, Any]) -> pl.DataFrame:
    if not df_rows:
        return pl.DataFrame([], schema=schema)
    # 统一补齐缺失键为 None，避免 polars 推断列错位
    keys = list(schema.keys())
    return pl.DataFrame([{k: r.get(k) for k in keys} for r in df_rows], schema=schema)


class BacktestMarketContext:
    """在单次 backtest / 17 情景矩阵内共享一次的冻结输入、E(ε) 与载荷上下文（零上游、零 PG）。"""

    def __init__(
        self,
        *,
        root: Path,
        input_snapshot: str | Path,
        factor_snapshot: str | Path,
        manifest: dict[str, Any],
        manifest_path: Path,
        start: str,
        end: str,
        unseal_granted: bool,
        benchmark_weights_ref: str | Path | None,
    ) -> None:
        from qstock_factor.research import engine as reng


        loaded_in = ins.load_input_snapshot(str(input_snapshot), allow_partial=False)
        input_dir = Path(loaded_in.manifest_path).resolve().parent
        input_manifest = dict(loaded_in.manifest)
        in_idv = str(loaded_in.input_data_version)
        self.root = root
        self.input_dir = input_dir
        self.input_manifest = input_manifest
        self.input_idv = in_idv
        self.input_manifest_path = str(Path(loaded_in.manifest_path).resolve())
        self.input_manifest_sha = loaded_in.manifest_sha256

        fs_manifest = load_factor_snapshot(root, factor_snapshot)
        if fs_manifest.get("partial_test_mode"):
            raise FactorCliError("partial_snapshot_forbidden", "因子快照 partial_test_mode=true，禁止正式回测")
        fs_idv = fs_manifest.get("input_data_version")
        if fs_idv is not None and str(fs_idv) != in_idv:
            raise FactorCliError("input_data_version_mismatch", f"因子快照 input_data_version={fs_idv} 与输入快照 {in_idv} 不一致")
        self.factor_snapshot_id = fs_manifest.get("snapshot_id") or str(fs_manifest.get("snapshot_path") or "")
        self.materialization_key = fs_manifest.get("materialization_key")
        avail_cols = {c for e in fs_manifest.get("files") or [] for c in (e.get("columns") or []) if isinstance(c, str)}
        missing_f = [f for f in manifest["factor_ids"] if f not in avail_cols]
        if missing_f:
            raise FactorCliError("factor_not_in_snapshot", f"因子值快照缺少列: {missing_f}")

        _check_x_style_ref_materialized(manifest, ref_base_dir=manifest_path.parent)
        loaded_x = load_x_style_from_manifest(manifest, ref_base_dir=manifest_path.parent)
        self.x_style_sha = loaded_x.manifest_sha256 if hasattr(loaded_x, "manifest_sha256") else None
        self.loaded_x = loaded_x

        dates_all = [_iso(d) for d in loaded_in.trade_dates]
        cutoff = None if unseal_granted else HOLDOUT_START
        keep_all = [i for i, d in enumerate(dates_all) if cutoff is None or d < cutoff]
        if not keep_all:
            raise FactorCliError("input_snapshot_not_ready", "截断后输入交易日为空")
        dates = [dates_all[i] for i in keep_all]
        self.dates = dates
        self.max_loaded_trade_date = max(dates)
        if not unseal_granted:
            assert self.max_loaded_trade_date < HOLDOUT_START, "sealed backtest 加载硬截断失守"
        codes = [_bare(c) for c in loaded_in.stock_codes]
        self.codes = codes
        self.N = len(codes)
        T = len(dates)

        arr = loaded_in.arrays

        def _sl(name: str) -> np.ndarray | None:
            v = getattr(arr, name, None)
            return None if v is None else np.asarray(v)[keep_all]

        raw_open = _sl("raw_open")
        raw_close = _sl("raw_close")
        m_common = _sl("m_common")
        if raw_open is None or raw_close is None or m_common is None:
            raise FactorCliError("input_snapshot_not_ready", "输入快照缺少 raw_open/raw_close/m_common")
        self.o_qfq = np.asarray(raw_open, dtype=float) * np.asarray(m_common, dtype=float)
        self.c_qfq = np.asarray(raw_close, dtype=float) * np.asarray(m_common, dtype=float)
        self.raw_open = np.asarray(raw_open, dtype=float)
        self.preclose = _sl("preclose_raw")
        self.m_common = np.asarray(m_common, dtype=float)
        self.tradestatus = _sl("tradestatus")
        self.volume = _sl("volume")
        self.is_st = _sl("is_st")
        self.amount_wan = _sl("amount_wan")
        if self.amount_wan is None:
            self.amount_wan = np.full((T, self.N), np.nan, dtype=float)
        u_res = uni_mod.compute_universe_mask(codes, is_st=self.is_st, tradestatus=self.tradestatus, volume=self.volume)
        u_arr = _sl("universe_mask")
        self.u_mask = np.asarray(u_arr, dtype=bool) if u_arr is not None and u_arr.shape == (T, self.N) else np.asarray(u_res.mask, dtype=bool)
        self.bj_excluded_count = int(getattr(u_res, "bj_excluded_count", 0) or 0)

        # 基准指数收盘序列（优先 kind=index_daily 且 index_code='000905'，缺失退回 b 或 1）
        bench_close_rows = [r for r in _load_kind_rows(input_dir, input_manifest, "index_daily") if str(r.get("index_code")) in ("000905", "000905.SH", "sh.000905")]
        bench_map = {_iso(r.get("trade_date")): float(r["close"]) for r in bench_close_rows if r.get("close") is not None}
        self.bench_index_close = np.array([bench_map.get(d, np.nan) for d in dates], dtype=float)
        # 若 index_daily 未提供完整序列，使用基准权重 b 的持仓收益或常数列（测试合成数据常无 index_daily）
        self.has_bench_index = bool(np.sum(np.isfinite(self.bench_index_close)) >= 2)

        # 基准权重 b（可选由目录解析）
        b_ref = benchmark_weights_ref
        b_dir = root / "derived_inputs" / "benchmark_weights"
        if b_ref is None and b_dir.is_dir():
            candidates = sorted(p for p in b_dir.iterdir() if (p / "manifest.json").is_file() or p.is_file())
            if len(candidates) == 1:
                b_ref = candidates[0]
        if b_ref is not None and Path(b_ref).is_file():
            b_ref = str(Path(b_ref).resolve().parent)
        self.loaded_b = load_benchmark_weights(b_ref) if b_ref is not None else None

        # X_style 对齐到 (T, N, 9) 与缺失掩码
        xs_codes = [_bare(c) for c in loaded_x.stock_codes]
        xs_pos = {c: j for j, c in enumerate(xs_codes)}
        xs_tpos = {d: i for i, d in enumerate(loaded_x.trade_dates)}
        self.x_style_3d = np.zeros((T, self.N, 9), dtype=np.float64)
        self.x_style_miss_2d = np.ones((T, self.N), dtype=bool)
        for i, d in enumerate(dates):
            xi = xs_tpos.get(d)
            if xi is None:
                continue
            arr_x = loaded_x.x_style[xi]
            for j, c in enumerate(codes):
                k = xs_pos.get(c)
                if k is not None:
                    self.x_style_3d[i, j, :] = arr_x[k, :]
                    self.x_style_miss_2d[i, j] = bool(not np.all(np.isfinite(arr_x[k, :])))
        self.x_style_dates_set = set(loaded_x.trade_dates)

        self.Z = np.asarray(uni_mod.compute_x_industry(dates, codes, reng._load_industry_records(input_dir, input_manifest)).x_industry, dtype=np.float64)
        self.factor_ids = list(manifest["factor_ids"])
        self.X = reng._build_factor_tensor(root, factor_snapshot, self.factor_ids, dates, codes, cutoff=cutoff)
        self.mode_resid = str(manifest.get("residual_scale_mode") or "spec_recommended_zresid")
        self.min_cs = int(manifest.get("min_cross_section_n") or 250)
        self.min_df = int(manifest.get("min_joint_residual_df") or 100)
        self.lookback_T = int(manifest.get("factor_return_lookback_T") or 250)
        self.max_miss = int(manifest.get("warmup_max_missing_slots") or 20)
        self.lag = int(manifest.get("execution_lag_open_bars") or 1)

        r2_mat, _ = win_mod.compute_open_returns(self.o_qfq, d=2, lag=self.lag, trade_dates=dates, holdout_start=(None if unseal_granted else HOLDOUT_START))
        m_factors = len(self.factor_ids)
        f_joint = np.full((T, m_factors), np.nan, dtype=np.float64)
        for s in range(T):
            rj = cs_mod.joint_slopes(
                r2_mat[s], self.X[s], self.Z[s], mask=self.u_mask[s], mode=self.mode_resid,
                min_cross_section_n=self.min_cs, min_joint_residual_df=self.min_df,
            )
            if rj.get("skip_reason") is None:
                f_joint[s] = np.asarray(rj["f"], dtype=np.float64)
        self.f_joint = f_joint

        # 名称变更 PIT 行（退市整理期）与 stock_basic delist_date
        self.namechange_rows = _load_kind_rows(input_dir, input_manifest, "namechange")
        self.delist_date_by_code: dict[str, str] = {}
        for r in _load_kind_rows(input_dir, input_manifest, "stock_basic"):
            dd = r.get("delist_date") or r.get("outDate")
            code_raw = r.get("stock_code") or r.get("ts_code") or r.get("code")
            if dd and code_raw:
                iso_dd = _iso(dd)
                if iso_dd and len(iso_dd) == 10:
                    self.delist_date_by_code[_bare(code_raw)] = iso_dd

        self.cal_dates = _trade_calendar_dates(input_dir, input_manifest, dates)
        self.cal_pos = {d: i for i, d in enumerate(self.cal_dates)}

        # 预计算所有相位信号日的 E(ε)（仅在请求区间内的信号日执行 LP）
        self.signal_cache: dict[str, dict[str, Any]] = {}
        self.anchor_date = "2012-01-04"
        self.first_predictable_trade_date: str | None = None

    def signal_at(self, s: str, holding_bars: int, anchor_date: str) -> dict[str, Any]:
        key = f"{s}|{holding_bars}|{anchor_date}"
        if key in self.signal_cache:
            return self.signal_cache[key]
        dates = self.dates
        i_s = dates.index(s)
        sel = win_mod.select_factor_return_window(
            self.f_joint, dates, t0=i_s, h=2, execution_lag_open_bars=self.lag,
            lookback_T=self.lookback_T, max_missing_slots=self.max_miss,
        )
        sig_m = self.u_mask[i_s] & np.all(np.isfinite(self.X[i_s]), axis=1)
        u_sig = cs_mod.project_residuals(self.X[i_s], self.Z[i_s], sig_m, mode=self.mode_resid, min_cross_section_n=self.min_cs)["residuals"]
        alpha = cs_mod.alpha_exposure_from_residuals(np.asarray(u_sig, dtype=float), sel.mu_hat_f)
        n_cs = int(np.sum(np.isfinite(alpha)))
        sig_ok = bool(sel.warmup_status == "ready" and n_cs >= max(250, self.min_cs))
        # 零未来函数自检：所有用于 μ̂ 的暴露槽实现收益右端槽位 <= 信号日索引
        if sel.selected_exposure_indices:
            realized_end_max_idx = max(sel.selected_exposure_indices) + self.lag + 2
            assert realized_end_max_idx <= i_s, f"信号 {s} 使用未来标签：realized_end_idx {realized_end_max_idx} > {i_s}"
        out = {
            "signal_date": s, "alpha": alpha, "warmup_status": sel.warmup_status, "n_cs_t0": n_cs,
            "signal_available": sig_ok, "selected_exposure_indices": list(sel.selected_exposure_indices),
            "window_earliest_exposure_date": sel.window_earliest_exposure_date,
        }
        self.signal_cache[key] = out
        return out

    def compute_first_predictable(self, holding_bars: int, anchor_date: str, cutoff_end: str) -> str | None:
        cal_pos = self.cal_pos
        a_idx = cal_pos.get(anchor_date)
        if a_idx is None:
            import bisect
            a_idx = bisect.bisect_left(self.cal_dates, anchor_date)
        cand = [d for d in self.dates if d <= cutoff_end and (cal_pos.get(d, 10**9) - a_idx) % holding_bars == 0]
        if not hasattr(self, "_first_pred_cache"):
            self._first_pred_cache: dict[tuple[int, str, str], str | None] = {}
        ck = (holding_bars, anchor_date, cutoff_end)
        if ck in self._first_pred_cache:
            return self._first_pred_cache[ck]
        for d in cand:
            info = self.signal_at(d, holding_bars, anchor_date)
            if info["warmup_status"] == "ready" and int(info["n_cs_t0"]) >= self.min_cs:
                self._first_pred_cache[ck] = d
                return d
        self._first_pred_cache[ck] = None
        return None


def _lp_lock_masks(
    params: Mapping[str, Any],
    alpha: np.ndarray,
    u_buy: np.ndarray,
    susp: np.ndarray,
    lu: np.ndarray,
    ld: np.ndarray,
    pre_miss: np.ndarray,
    delist_p: np.ndarray,
    pclose_lu: np.ndarray,
    w_prev: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """与 lp.py 的 fb/fs 逐项一致（保证审计 b_leg/s_leg 在锁定方向恒为 0）。"""
    n = alpha.shape[0]
    policy = params.get("held_missing_alpha_policy", "zero_neutral_alpha")
    is_held = w_prev > 1e-15
    can_buy = np.ones(n, dtype=bool)
    can_sell = np.ones(n, dtype=bool)
    ex_prev_lu = bool(params.get("exclude_prev_close_limit_up", False))
    for i in range(n):
        no_trade_both = bool(susp[i] or pre_miss[i])
        fb = no_trade_both or bool(lu[i] or not u_buy[i] or delist_p[i]) or (ex_prev_lu and bool(pclose_lu[i]))
        fs = no_trade_both or bool(ld[i])
        if is_held[i] and not bool(np.isfinite(alpha[i])):
            if policy == "lock_sell":
                fs = True
            elif policy == "force_sell":
                fb = True
        can_buy[i] = not fb
        can_sell[i] = not fs
    return can_buy, can_sell


def _limit_masks(
    codes: list[str],
    pre_t: np.ndarray,
    open_t: np.ndarray,
    is_st_t: np.ndarray,
    trade_date: str,
    mode: str,
) -> tuple[dict[str, Any], np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    info = lim_mod.limit_detection_for_day(
        codes,
        cast("Sequence[float | None]", pre_t),
        cast("Sequence[float | None]", open_t),
        cast("Sequence[Any]", is_st_t),
        trade_date=trade_date,
        mode=mode,
    )
    n = len(codes)
    lu = np.zeros(n, dtype=bool)
    ld = np.zeros(n, dtype=bool)
    ratios = info.get("open_over_preclose_ratio") or [None] * n
    ths = info.get("ratio_approx_threshold") or [None] * n
    for j in range(n):
        o_v = open_t[j]
        if not np.isfinite(o_v):
            continue
        if mode == "ratio_approx_degraded":
            rj, tj = ratios[j] if j < len(ratios) else None, ths[j] if j < len(ths) else None
            if rj is not None and tj is not None:
                lu[j] = float(rj) >= 1.0 + float(tj)
                ld[j] = float(rj) <= 1.0 - float(tj)
        else:
            lup, ldn = info["limit_up"][j], info["limit_down"][j]
            if lup is not None and math.isfinite(float(lup)):
                lu[j] = o_v >= float(lup) - 1e-9
            if ldn is not None and math.isfinite(float(ldn)):
                ld[j] = o_v <= float(ldn) + 1e-9
    pre_miss = np.array([not np.isfinite(v) or v <= 0 for v in pre_t], dtype=bool)
    return info, lu, ld, pre_miss, np.asarray(info.get("open_over_preclose_ratio") or [np.nan] * n, dtype=float)


def run_single_backtest_scenario(
    ctx: BacktestMarketContext,
    *,
    root: Path,
    run_id: str,
    params: dict[str, Any],
    start: str,
    end: str,
    manifest: dict[str, Any],
    rhash: str,
    initial_capital: float = 1.0,
    portfolio_state: str | Path | None = None,
    unseal_granted: bool = False,
    unseal_id: str | None = None,
    touches_holdout: bool = False,
    holdout_ledger_sha: str | None = None,
    ledger_holdout_state: str = "sealed",
    external_input_status: str = "ready",
    comparison_arm: bool = False,
    comparison_arm_kind: str | None = None,
    scenario_id: str = "single",
    write_files: bool = True,
) -> dict[str, Any]:
    dates_all = ctx.dates
    codes = ctx.codes
    N = ctx.N
    sim_indices = [i for i, d in enumerate(dates_all) if start <= d <= end]
    if len(sim_indices) < 2:
        raise FactorCliError("invalid_arguments", f"回测窗口 [{start}, {end}] 内交易日不足 2 天")

    p = dict(params)
    simulation_mode = str(p.get("simulation_mode_primary") or "tradable_sim")
    is_report_sim = simulation_mode == "report_sim"
    holding_bars = int(p.get("holding_bars") or 2)
    anchor = str(p.get("rebalance_phase_anchor_date") or ctx.anchor_date)
    cal_pos = ctx.cal_pos
    a_idx = cal_pos.get(anchor)
    if a_idx is None:
        import bisect
        a_idx = bisect.bisect_left(ctx.cal_dates, anchor)

    first_pred = ctx.compute_first_predictable(holding_bars, anchor, end)
    # 信号日 s → 执行日 d_exec（信号日在 [start, end] 内且相位对齐；执行日必须也在 [start, end] 内）
    exec_to_signal: dict[str, str] = {}
    for i in sim_indices:
        s = dates_all[i]
        cp = cal_pos.get(s, a_idx)
        if (cp - a_idx) % holding_bars != 0:
            continue
        if i + 1 >= len(dates_all):
            continue
        t_exec = dates_all[i + 1]
        if start <= t_exec <= end:
            exec_to_signal[t_exec] = s

    # 初始现金与持仓（默认全现金）
    cash = float(initial_capital)
    qty = np.zeros(N, dtype=np.float64)
    if portfolio_state is not None:
        # 种子权重按回测首日开盘价折算份额
        w_seed = np.zeros(N, dtype=np.float64)
        from .engine import _load_portfolio_state_weights
        w_seed = _load_portfolio_state_weights(portfolio_state, codes)
        i_first = sim_indices[0]
        p_ref0 = ctx.o_qfq[i_first]
        for j in range(N):
            if w_seed[j] > 0 and np.isfinite(p_ref0[j]) and p_ref0[j] > 0:
                qty[j] = (w_seed[j] * initial_capital) / p_ref0[j]
        cash = initial_capital - float(np.sum(qty * p_ref0))
        cash = max(0.0, cash)

    s_buy = float(p.get("slippage_buy") or 0.0)
    s_sell = float(p.get("slippage_sell") or 0.0)
    cb_rate_base = float(p.get("commission_rate_buy") or 0.0)
    cs_rate_base = float(p.get("commission_rate_sell") or 0.0)
    delist_rec_rate = float(p.get("delisted_residual_recovery_rate") or 0.0)
    delist_date_map = ctx.delist_date_by_code

    last_close_mark = np.array([float(v) if np.isfinite(v) else np.nan for v in ctx.c_qfq[sim_indices[0]]], dtype=float)
    daily_rows: list[dict[str, Any]] = []
    trade_rows: list[dict[str, Any]] = []
    pos_rows: list[dict[str, Any]] = []
    order_rows: list[dict[str, Any]] = []
    reb_ev_rows: list[dict[str, Any]] = []
    tw_rows: list[dict[str, Any]] = []
    wo_rows: list[dict[str, Any]] = []
    daily_cap_list: list[dict[str, Any]] = []
    ex_post_cap_list: list[dict[str, Any]] = []

    cum_wo_loss = 0.0
    max_susp_locked_weight = 0.0
    preclose_missing_max = 0
    bench_unavail_count = 0
    bench_modes_seen: list[str] = []
    solver_status_counts: dict[str, int] = {}
    skip_reason_counts: dict[str, int] = {}
    base_infeasible_total = 0
    ind_excess_max_all = 0.0
    sty_excess_max_all = 0.0
    relaxed_ind_set: set[str] = set()
    relaxed_sty_set: set[str] = set()

    # 基准指数日收盘序列（若无 index_daily，则用基准权重组合的日收益近似或常数 1）
    bench_close_series = ctx.bench_index_close

    for i_loc, i_glob in enumerate(sim_indices):
        dt = dates_all[i_glob]
        m_c = ctx.m_common[i_glob]

        # 步骤 A：盘前摘牌核销（非调仓日同样执行，先于估值）
        wo_today = np.zeros(N, dtype=bool)
        for j in range(N):
            if qty[j] <= 0:
                continue
            dd = delist_date_map.get(codes[j])
            if not dd or dt < dd:
                continue
            wo_today[j] = True
        wo_loss_today = 0.0
        for j in map(int, np.flatnonzero(wo_today)):
            q_before = float(qty[j])
            v_last = float(q_before * last_close_mark[j]) if np.isfinite(last_close_mark[j]) else 0.0
            c_rec = float(delist_rec_rate) * v_last
            loss = v_last - c_rec
            cash += c_rec
            wo_loss_today += loss
            qty[j] = 0.0
            wo_rows.append({
                "stock_code": codes[j], "delist_date": delist_date_map[codes[j]], "event_date": dt,
                "qty_before": q_before, "v_last": v_last, "recovery_rate": delist_rec_rate,
                "cash_recovered": c_rec, "delisted_writeoff_loss": loss,
            })
        cum_wo_loss += wo_loss_today

        cash_pre_open = float(cash)

        # 收盘标记价（停牌或缺失用最近有效收盘价）
        c_raw_today = ctx.c_qfq[i_glob]
        close_mark_today = np.array([
            float(c_raw_today[j]) if np.isfinite(c_raw_today[j]) and c_raw_today[j] > 0 else float(last_close_mark[j])
            for j in range(N)
        ], dtype=float)

        is_exec = dt in exec_to_signal
        sig_date = exec_to_signal.get(dt)
        fee_day_total = 0.0
        slip_day_total = 0.0
        turnover_1w = 0.0
        n_idealized_sold = 0

        if is_exec and sig_date is not None:
            assert sig_date < dt, f"开盘成交信号日必须早于执行日: {sig_date} >= {dt}"
            i_sig = dates_all.index(sig_date)
            sig_info = ctx.signal_at(sig_date, holding_bars, anchor)
            alpha = np.asarray(sig_info["alpha"], dtype=np.float64)

            # 执行日开盘价格与交易锁掩码
            o_raw_t = ctx.raw_open[i_glob]
            m_c_arr = m_c
            open_qfq_t = o_raw_t * m_c_arr
            p_open_eff = np.array([
                float(open_qfq_t[j]) if np.isfinite(open_qfq_t[j]) and open_qfq_t[j] > 0 else float(last_close_mark[j])
                for j in range(N)
            ], dtype=float)
            pre_t = ctx.preclose[i_glob] if ctx.preclose is not None else np.full(N, np.nan)
            ts_t = ctx.tradestatus[i_glob] if ctx.tradestatus is not None else np.ones(N)
            vol_t = ctx.volume[i_glob] if ctx.volume is not None else np.ones(N)
            is_st_t = ctx.is_st[i_glob].astype(bool) if ctx.is_st is not None else np.zeros(N, dtype=bool)
            susp = (ts_t == 0) | (vol_t == 0) | ~np.isfinite(o_raw_t) | (o_raw_t <= 0)
            lim_info, lu, ld, pre_miss, _ = _limit_masks(codes, pre_t, o_raw_t, is_st_t, dt, str(p["limit_detection_mode"]))
            preclose_missing_max = max(preclose_missing_max, int(np.sum(pre_miss)))
            in_dp = in_delist_period_mask(ctx.namechange_rows, codes, dt)

            # report_sim 理想化剔除：执行日开盘把不可交易旧仓按开盘价理想卖出（信号不可用时不理想出清）
            if is_report_sim and bool(sig_info["signal_available"]):
                untradable_old = susp | lu | ld
                for j in map(int, np.flatnonzero((qty > 0) & untradable_old)):
                    q_sell = float(qty[j])
                    p_ref_j = p_open_eff[j]
                    if p_ref_j <= 0 or not np.isfinite(p_ref_j):
                        continue
                    c_s = lp_mod.lp_leg_penalties(p)[1]
                    fee_d = Decimal(str(q_sell)) * Decimal(str(p_ref_j)) * Decimal(str(c_s))
                    q_dec = Decimal(str(q_sell))
                    pr_dec = Decimal(str(p_ref_j))
                    gross = q_dec * pr_dec
                    flow = gross - fee_d
                    cash = float(Decimal(str(cash)) + flow)
                    fee_day_total += float(fee_d)
                    qty[j] = 0.0
                    trade_rows.append({
                        "trade_date": dt, "signal_date": sig_date, "stock_code": codes[j], "side": "sell",
                        "qty_qfq_units": q_sell, "price_open_ref": p_ref_j, "price_exec": p_ref_j,
                        "limit_up_qfq": p_ref_j, "limit_down_qfq": p_ref_j,
                        "commission": float(fee_d), "stamp_tax": 0.0, "fee_total": float(fee_d),
                        "slippage_cost": 0.0, "notional_open_ref": q_sell * p_ref_j,
                    })
                    n_idealized_sold += 1

            v_open_pre = qty * p_open_eff
            V_pre = float(cash + float(np.sum(v_open_pre)))
            w_prev_drift = v_open_pre / V_pre if V_pre > 0 else np.zeros(N, dtype=float)

            # 基准 b 在信号日 s 的可用性（严格月末锚在 b 物化内保证 m < s）
            bench_avail = True
            b_aligned = np.zeros(N, dtype=float)
            b_mode = "unavailable"
            if ctx.loaded_b is not None:
                try:
                    b_row = ctx.loaded_b.require_available_on(sig_date)
                    t_b_idx = list(ctx.loaded_b.trade_dates).index(sig_date)
                    b_mode = str(ctx.loaded_b.benchmark_weight_mode[t_b_idx])
                    b_aligned = _align_vector_by_code(b_row, list(ctx.loaded_b.stock_codes), codes, fill=0.0)
                    bsum = float(np.sum(b_aligned))
                    if bsum > 0:
                        b_aligned = b_aligned / bsum
                except FactorCliError as exc:
                    if exc.error_kind != "benchmark_constraints_unavailable":
                        raise
                    bench_avail = False
                    b_mode = "L4_unavailable"
            else:
                bench_avail = False
                b_mode = "L4_unavailable"

            x_sty_s = ctx.x_style_3d[i_sig]
            x_sty_miss_s = ctx.x_style_miss_2d[i_sig]
            if sig_date not in ctx.x_style_dates_set:
                x_sty_s = np.zeros((N, 9), dtype=np.float64)
                x_sty_miss_s = np.ones(N, dtype=bool)

            u_buy = ctx.u_mask[i_sig] & np.isfinite(alpha)
            if is_report_sim:
                u_buy = u_buy & ~susp & ~lu & ~ld

            lp_res = lp_mod.solve_lp_step(
                alpha=alpha, x_industry=ctx.Z[i_sig], x_style=x_sty_s, b_benchmark=b_aligned,
                w_prev_drift=w_prev_drift, params=p, u_buy_mask=u_buy, suspended_mask=susp,
                limit_up_open_mask=lu, limit_down_open_mask=ld, preclose_missing_mask=pre_miss,
                in_delist_period_mask=in_dp, x_style_missing_mask=x_sty_miss_s,
                signal_available=bool(sig_info["signal_available"]), warmup_status=str(sig_info["warmup_status"]),
                n_cs_t0=int(sig_info["n_cs_t0"]), benchmark_available=bench_avail, command_mode="backtest",
            )

            solver_status = str(lp_res["solver_status"])
            skip_reason = lp_res["skip_reason"]
            base_inf_flag = bool(lp_res["base_infeasible_flag"])
            base_infeasible_total += int(lp_res["base_infeasible_count"])
            solver_status_counts[solver_status] = solver_status_counts.get(solver_status, 0) + 1
            if skip_reason is not None:
                skip_reason_counts[str(skip_reason)] = skip_reason_counts.get(str(skip_reason), 0) + 1

            cr = lp_res.get("constraint_relaxations")
            if isinstance(cr, dict):
                ind_excess_max_all = max(ind_excess_max_all, float(cr.get("active_ind_band_excess_max") or 0.0))
                sty_excess_max_all = max(sty_excess_max_all, float(cr.get("active_style_band_excess_max") or 0.0))
                for code_s in cr.get("relaxed_industries") or []:
                    relaxed_ind_set.add(str(code_s))
                for sty_s in cr.get("relaxed_styles") or []:
                    relaxed_sty_set.add(str(sty_s))

            can_buy, can_sell = _lp_lock_masks(p, alpha, u_buy, susp, lu, ld, pre_miss, in_dp, np.zeros(N, dtype=bool), w_prev_drift)

            n_held_sell_locked = int(np.sum((qty > 0) & ~can_sell))
            n_force_exit_planned = int(np.sum((qty > 0) & in_dp & can_sell))

            # 构造限价 qfq 价（与审计公式完全一致的数值）
            limit_up_qfq = np.zeros(N, dtype=float)
            limit_down_qfq = np.zeros(N, dtype=float)
            for j in range(N):
                lup_r, ldn_r = lim_info["limit_up"][j], lim_info["limit_down"][j]
                p_ref_j = float(p_open_eff[j])
                s_b_j, s_s_j = (0.0, 0.0) if is_report_sim else (s_buy, s_sell)
                limit_up_qfq[j] = float(lup_r) * float(m_c_arr[j]) if lup_r is not None and np.isfinite(float(lup_r)) else p_ref_j * (1.0 + s_b_j)
                limit_down_qfq[j] = float(ldn_r) * float(m_c_arr[j]) if ldn_r is not None and np.isfinite(float(ldn_r)) else p_ref_j * (1.0 - s_s_j)
                # 保证未触板时 bounds 不会意外卡死成交价公式
                if is_report_sim:
                    limit_up_qfq[j] = max(limit_up_qfq[j], p_ref_j)
                    limit_down_qfq[j] = min(limit_down_qfq[j], p_ref_j)

            cb_rate, cs_rate, st_rate = cb_rate_base, cs_rate_base, pm.stamp_tax_rate(p, dt)
            s_b_eff, s_s_eff = s_buy, s_sell
            if is_report_sim:
                cb_rate, cs_rate = lp_mod.lp_leg_penalties(p)
                st_rate = 0.0
                s_b_eff, s_s_eff = 0.0, 0.0

            exec_solver_status = solver_status
            exec_skip_reason = skip_reason
            forced_exit_deferred = bool(lp_res.get("forced_exit_deferred"))

            if solver_status in ("optimal", "optimal_relaxed"):
                pool_idx = [int(x) for x in lp_res["pool_indices"]]
                pool_set = set(pool_idx)
                fixed_idx = [j for j in range(N) if j not in pool_set and qty[j] > 1e-18]
                vf_val = sum(float(qty[j] * p_open_eff[j]) for j in fixed_idx)
                target_w_pool = {codes[j]: float(lp_res["w_lp_var"][j]) for j in pool_idx}
                pos_pre_qfq_map = {codes[j]: float(qty[j]) for j in pool_idx}
                p_ref_map = {codes[j]: float(p_open_eff[j]) for j in pool_idx}
                p_buy_map = {codes[j]: float(min(p_open_eff[j] * (1.0 + s_b_eff), limit_up_qfq[j])) for j in pool_idx}
                p_sell_map = {codes[j]: float(max(p_open_eff[j] * (1.0 - s_s_eff), limit_down_qfq[j])) for j in pool_idx}
                f_res = fl.compute_fixed_point_fill(
                    cash_prev=Fraction(str(cash)),
                    v_fixed_val=Fraction(str(vf_val)),
                    target_weights_pool={k: Fraction(str(v)) for k, v in target_w_pool.items()},
                    pos_pre_qfq={k: Fraction(str(v)) for k, v in pos_pre_qfq_map.items()},
                    p_open_ref_qfq={k: Fraction(str(v)) for k, v in p_ref_map.items()},
                    p_buy_qfq={k: Fraction(str(v)) for k, v in p_buy_map.items()},
                    p_sell_qfq={k: Fraction(str(v)) for k, v in p_sell_map.items()},
                    f_buy=Fraction(str(cb_rate)),
                    f_sell=Fraction(str(cs_rate + st_rate)),
                    tol=Fraction(1, 10**12),
                    max_iter=20,
                )
                if not f_res["converged"]:
                    exec_solver_status = "solver_error_hold_prev"
                    exec_skip_reason = "solver_error"
                    solver_status_counts[solver_status] -= 1
                    solver_status_counts["solver_error_hold_prev"] = solver_status_counts.get("solver_error_hold_prev", 0) + 1
                    skip_reason_counts["solver_error"] = skip_reason_counts.get("solver_error", 0) + 1
                    if skip_reason is not None:
                        skip_reason_counts[str(skip_reason)] = max(0, skip_reason_counts.get(str(skip_reason), 1) - 1)
                else:
                    new_qty = qty.copy()
                    day_fee_sum = Decimal(0)
                    day_slip_sum = Decimal(0)
                    day_dv_open_abs_sum = Decimal(0)
                    for j in range(N):
                        c = codes[j]
                        if j in pool_set:
                            dq = float(f_res["q_new"][c]) - float(qty[j])
                            if dq > 0 and not can_buy[j] or dq < 0 and not can_sell[j]:
                                dq = 0.0
                        else:
                            dq = 0.0
                        if abs(dq) * p_open_eff[j] < 1e-14:
                            continue
                        q_abs = abs(dq)
                        q_d = Decimal(str(q_abs))
                        pr_d = Decimal(str(float(p_open_eff[j])))
                        px_d = (min(pr_d * (Decimal(1) + Decimal(str(s_b_eff))), Decimal(str(limit_up_qfq[j]))) if dq > 0
                                else max(pr_d * (Decimal(1) - Decimal(str(s_s_eff))), Decimal(str(limit_down_qfq[j]))))
                        px_f = float(px_d)
                        p_ref_f = float(pr_d)
                        comm_d = q_d * Decimal(str(px_f)) * Decimal(str(cb_rate if dq > 0 else cs_rate))
                        tax_d = q_d * Decimal(str(px_f)) * Decimal(str(st_rate)) if dq < 0 else Decimal(0)
                        fee_d = comm_d + tax_d
                        slip_d = q_d * abs(Decimal(str(px_f)) - pr_d)
                        flow = (-(q_d * Decimal(str(px_f))) - fee_d) if dq > 0 else ((q_d * Decimal(str(px_f))) - fee_d)
                        cash = float(Decimal(str(cash)) + flow)
                        new_qty[j] = qty[j] + (q_abs if dq > 0 else -q_abs)
                        day_fee_sum += fee_d
                        day_slip_sum += slip_d
                        day_dv_open_abs_sum += q_d * pr_d
                        trade_rows.append({
                            "trade_date": dt, "signal_date": sig_date, "stock_code": c,
                            "side": ("buy" if dq > 0 else "sell"),
                            "qty_qfq_units": q_abs, "price_open_ref": p_ref_f, "price_exec": px_f,
                            "limit_up_qfq": float(limit_up_qfq[j]), "limit_down_qfq": float(limit_down_qfq[j]),
                            "commission": float(comm_d), "stamp_tax": float(tax_d), "fee_total": float(fee_d),
                            "slippage_cost": float(slip_d), "notional_open_ref": q_abs * p_ref_f,
                        })
                    # 更新非交易旧仓份额（理想化剔除已改 qty 的部分使用 new_qty 基数一致性：上面 new_qty 初始为改前 qty 副本）
                    qty = new_qty
                    fee_day_total += float(day_fee_sum)
                    slip_day_total += float(day_slip_sum)
                    turnover_1w = float(day_dv_open_abs_sum) / (2.0 * V_pre) if V_pre > 0 else 0.0
                    # 计划调仓单（LP b_leg/s_leg）对照实际成交记录到 rebalance_orders
                    exec_by_code: dict[str, tuple[float, float]] = {}
                    for trow in [r for r in trade_rows if r["trade_date"] == dt]:
                        prev_q, prev_val = exec_by_code.get(trow["stock_code"], (0.0, 0.0))
                        sign = 1.0 if trow["side"] == "buy" else -1.0
                        exec_by_code[trow["stock_code"]] = (prev_q + trow["qty_qfq_units"], prev_val + sign * trow["qty_qfq_units"] * trow["price_open_ref"])
                    for j in range(N):
                        b_wj = float(lp_res["b_leg_weight"][j])
                        s_wj = float(lp_res["s_leg_weight"][j])
                        if b_wj <= 1e-12 and s_wj <= 1e-12:
                            continue
                        c = codes[j]
                        eq_v, ex_v = exec_by_code.get(c, (0.0, 0.0))
                        side_o = "buy" if b_wj >= s_wj else "sell"
                        planned_wc = b_wj if side_o == "buy" else -s_wj
                        order_rows.append({
                            "signal_date": sig_date, "trade_date": dt, "stock_code": c,
                            "side": side_o, "planned_weight_change": float(planned_wc),
                            "executed_weight_change": float(ex_v / V_pre) if V_pre > 0 else 0.0,
                            "qty_qfq_units": float(eq_v), "turnover_value_qfq_scale": float(eq_v * p_open_eff[j]),
                        })

            # 若因未收敛转保守 hold_prev，理想化卖出的部分已成交保留（report_sim），tradable_sim 无成交
            bench_modes_seen.append(b_mode)
            if exec_solver_status == "benchmark_unavailable_hold_prev":
                bench_unavail_count += 1
            reb_ev_rows.append({
                "trade_date": dt, "signal_date": sig_date, "solver_status": exec_solver_status,
                "skip_reason": exec_skip_reason, "base_infeasible_flag": bool(base_inf_flag),
                "turnover_oneway": float(turnover_1w), "turnover_twoleg_sum": float(2.0 * turnover_1w),
                "fee_total": float(fee_day_total), "slippage_cost_total": float(slip_day_total),
                "v_pre_open": float(V_pre), "cash_pre_open": float(cash_pre_open),
                "n_held_sell_locked": n_held_sell_locked, "n_force_exit_planned": n_force_exit_planned,
                "forced_exit_deferred": forced_exit_deferred, "n_idealized_sold_holdings": n_idealized_sold,
                "slippage_buy_rate": float(s_b_eff), "slippage_sell_rate": float(s_s_eff),
                "commission_buy_rate": float(cb_rate), "commission_sell_rate": float(cs_rate),
                "stamp_tax_sell_rate": float(st_rate), "benchmark_weight_mode": b_mode,
                "benchmark_unavailable_flag": bool(not bench_avail),
                "signal_unavailable_flag": exec_solver_status == "signal_unavailable_hold_prev",
            })
            # target_weights 宽表（全 N 股票行，供独立约束审计重算）
            w_full_lp = np.asarray(lp_res["w_target_full"], dtype=np.float64)
            b_full_leg = np.asarray(lp_res["b_leg_weight"], dtype=np.float64)
            s_full_leg = np.asarray(lp_res["s_leg_weight"], dtype=np.float64)
            if exec_solver_status != solver_status:
                # 未收敛回退到原仓，不写 LP 目标作 optimal（且 exec_solver_status 已非 optimal，审计只核 optimal）
                w_full_lp = w_prev_drift.copy()
            ind_labels = [str(constants.INDUSTRY_39[j]) for j in range(38)] + ["UNKNOWN"]
            ind_code_per_stock = []
            for j in range(N):
                nz = np.flatnonzero(ctx.Z[i_sig][j] > 0.5)
                k_ind = int(nz[0]) if len(nz) else 38
                ind_code_per_stock.append(ind_labels[k_ind] if k_ind < len(ind_labels) else "UNKNOWN")
            for j in range(N):
                row_tw = {
                    "trade_date": dt, "signal_date": sig_date, "stock_code": codes[j],
                    "industry_code": ind_code_per_stock[j],
                    "w_target_full": float(w_full_lp[j]), "w_lp_var": float(lp_res["w_lp_var"][j]),
                    "w_fixed": float(lp_res["w_fixed"][j]), "w_prev_drift_open": float(w_prev_drift[j]),
                    "b_leg_weight": float(b_full_leg[j]) if exec_solver_status == solver_status else 0.0,
                    "s_leg_weight": float(s_full_leg[j]) if exec_solver_status == solver_status else 0.0,
                    "b_weight": float(b_aligned[j]), "delta_ind": float(p.get("delta_ind", 0.05)),
                    "delta_style": float(p.get("delta_style", 0.1)), "can_buy": bool(can_buy[j]), "can_sell": bool(can_sell[j]),
                    "limit_up_qfq": float(limit_up_qfq[j]), "limit_down_qfq": float(limit_down_qfq[j]),
                }
                for k in range(9):
                    row_tw[f"x_style_{k}"] = float(x_sty_s[j, k])
                tw_rows.append(row_tw)
            # 每日容量（仅最优调仓目标 w>0，用信号日成交额）
            w_map_cap = {codes[j]: float(w_full_lp[j]) for j in range(N)} if exec_solver_status in ("optimal", "optimal_relaxed") else {}
            amount_wan = ctx.amount_wan
            assert amount_wan is not None
            amt_sig = {codes[j]: float(amount_wan[i_sig][j]) for j in range(N) if np.isfinite(amount_wan[i_sig][j])}
            daily_cap_list.append(bt_pure.compute_daily_capacity(amt_sig, w_map_cap))
            amt_exec_next = {codes[j]: float(amount_wan[i_glob][j]) for j in range(N) if np.isfinite(amount_wan[i_glob][j])}
            ex_post_cap_list.append(bt_pure.compute_daily_capacity(amt_exec_next, w_map_cap))


        # 收盘估值与净值记录
        pos_val_close = qty * close_mark_today
        v_close = float(cash + float(np.sum(pos_val_close)))
        close_mark_today = np.where(np.isfinite(close_mark_today) & (close_mark_today > 0), close_mark_today, 0.0)
        last_close_mark = np.where(close_mark_today > 0, close_mark_today, last_close_mark)
        n_positions = int(np.sum(qty > 1e-9))
        susp_w = float(np.sum((qty * close_mark_today)[susp_global(ctx, i_glob)])) / v_close if v_close > 0 else 0.0
        max_susp_locked_weight = max(max_susp_locked_weight, susp_w)

        daily_rows.append({
            "trade_date": dt,
            "portfolio_value_qfq_scale": v_close,
            "cash_qfq_scale": float(cash),
            "cash_pre_open_qfq_scale": float(cash_pre_open),
            "position_market_value_close_qfq_scale": float(np.sum(pos_val_close)),
            "position_count": n_positions,
            "_cum_wo_loss": cum_wo_loss,
            "_initial_cash": float(initial_capital),
        })
        for j in range(N):
            if qty[j] > 1e-9:
                pos_rows.append({
                    "trade_date": dt, "stock_code": codes[j], "qty_qfq_units": float(qty[j]),
                    "close_price_qfq": float(close_mark_today[j]),
                    "market_value_close_qfq": float(qty[j] * close_mark_today[j]),
                    "weight_close": float((qty[j] * close_mark_today[j]) / v_close) if v_close > 0 else 0.0,
                })

    # 基期行与基准净值序列
    first_exec_opt_idx: int | None = None
    for r in reb_ev_rows:
        if (
            r["solver_status"] in ("optimal", "optimal_relaxed") and r["skip_reason"] is None
            and (first_pred is None or str(r["signal_date"]) >= first_pred)
        ):
            first_exec_opt_idx = next(i for i, drow in enumerate(daily_rows) if drow["trade_date"] == r["trade_date"])
            break
    base_idx = (first_exec_opt_idx - 1) if (first_exec_opt_idx is not None and first_exec_opt_idx >= 1) else 0
    base_pv = daily_rows[base_idx]["portfolio_value_qfq_scale"]
    base_pv_nw = base_pv + daily_rows[base_idx]["_cum_wo_loss"]
    base_bench_val = _bench_val(ctx, bench_close_series, sim_indices[base_idx])
    for idx, drow in enumerate(daily_rows):
        drow["nav_portfolio"] = drow["portfolio_value_qfq_scale"] / base_pv
        drow["nav_portfolio_no_writeoff_sensitivity"] = (drow["portfolio_value_qfq_scale"] + drow["_cum_wo_loss"]) / base_pv_nw if base_pv_nw > 0 else 1.0
        bval = _bench_val(ctx, bench_close_series, sim_indices[idx])
        drow["nav_benchmark"] = bval / base_bench_val if base_bench_val > 0 else 1.0
        drow["excess_return_daily"] = (drow["nav_portfolio"] / daily_rows[idx - 1]["nav_portfolio"] - 1.0) - (drow["nav_benchmark"] / daily_rows[idx - 1]["nav_benchmark"] - 1.0) if idx >= 1 and daily_rows[idx - 1]["nav_portfolio"] > 0 and daily_rows[idx - 1]["nav_benchmark"] > 0 else None
        drow["is_evaluation_base_row"] = (idx == base_idx)
        for pop_key in ("_cum_wo_loss", "_initial_cash"):
            drow.pop(pop_key, None)

    eval_nav_rows = daily_rows[base_idx:]
    perf = bt_pure.compute_performance(eval_nav_rows)
    perf_nw_rows = [{**r, "nav_portfolio": r["nav_portfolio_no_writeoff_sensitivity"]} for r in eval_nav_rows]
    perf["no_writeoff_sensitivity"] = {
        "annual_excess_arithmetic": bt_pure.compute_performance(perf_nw_rows)["annual_excess_arithmetic"],
        "ir": bt_pure.compute_performance(perf_nw_rows)["ir"],
        "max_drawdown_excess": bt_pure.compute_performance(perf_nw_rows)["max_drawdown_excess"],
    }

    base_date = daily_rows[base_idx]["trade_date"]
    eval_reb_rows = [r for r in reb_ev_rows if r["trade_date"] > base_date]
    turnover_stats = bt_pure.compute_turnover_and_forced_hold(eval_reb_rows, n_evaluation_days=perf["n_return_days"])

    # 非预热段信号覆盖率与连续信号断档
    nw_reb = [r for r in eval_reb_rows if first_pred is None or str(r["signal_date"]) >= first_pred]
    n_sig_unavail_nw = sum(1 for r in nw_reb if r["solver_status"] == "signal_unavailable_hold_prev")
    signal_available_ratio = (1.0 - n_sig_unavail_nw / len(nw_reb)) if nw_reb else None
    # 连续断档按交易日跨度计
    max_streak_td = 0
    run_start_cal: int | None = None
    for r in sorted(nw_reb, key=lambda x: x["trade_date"]):
        c_idx = cal_pos.get(r["trade_date"], 0)
        if r["solver_status"] == "signal_unavailable_hold_prev":
            if run_start_cal is None:
                run_start_cal = c_idx
            max_streak_td = max(max_streak_td, c_idx - run_start_cal + 1)
        else:
            run_start_cal = None

    severe = bt_pure.compute_severe_warnings(
        signal_available_ratio=signal_available_ratio,
        signal_unavailable_streak_max=max_streak_td,
        n_rebalance_days_total=len(eval_reb_rows),
        n_optimal_relaxed=sum(1 for r in eval_reb_rows if r["solver_status"] == "optimal_relaxed"),
        max_ind_band_excess=ind_excess_max_all,
        max_style_band_excess=sty_excess_max_all,
    )
    cap_summary = dict(bt_pure.summarize_capacity(list(daily_cap_list)))
    p05_vals = [float(d["p05"]) for d in daily_cap_list if d.get("p05") is not None]
    hold_n = [float(d.get("n_holdings") or 0) for d in daily_cap_list]
    cap_summary["p05_time_series_mean_yuan"] = float(np.mean(p05_vals)) if p05_vals else None
    cap_summary["p05_time_series_p10_yuan"] = float(np.quantile(p05_vals, 0.10)) if p05_vals else None
    cap_summary["p05_time_series_p50_yuan"] = float(np.median(p05_vals)) if p05_vals else None
    cap_summary["capacity_n_holdings_mean"] = float(np.mean(hold_n)) if hold_n else None
    cap_summary["ex_post_t1_amount"] = {
        **bt_pure.summarize_capacity(ex_post_cap_list),
        "is_ex_post": True,
        "note": "事后执行日（t+1）成交额容量对照，is_ex_post=True 事后指标不参与决策",
    }

    in_universe_delisted = bool(ctx.input_manifest.get("universe_includes_delisted") and manifest.get("universe_includes_delisted", True))
    ledger_sha_val = holdout_ledger_sha or EMPTY_LEDGER_SHA

    non_default_flag = bool(pm.non_default_strategy_params(p))
    weight_stage = "executable_at_open"
    holdout_state_final = "unsealed_once" if (touches_holdout and unseal_granted) else ledger_holdout_state
    summary: dict[str, Any] = {
        "schema_version": "factor_application_summary/v1",
        "run_id": run_id,
        "command_mode": "backtest",
        "mode": "backtest",
        "weight_stage": weight_stage,
        "created_at": runs_mod.utc_now_iso(),
        "scenario_id": scenario_id,
        "simulation_mode": simulation_mode,
        "window_start": start,
        "window_end": end,
        "as_of_trade_date": end,
        "factor_set_manifest_hash": manifest.get("manifest_hash"),
        "research_config_hash": rhash,
        "input_data_version": ctx.input_idv,
        "materialization_key": ctx.materialization_key,
        "factor_snapshot_id": ctx.factor_snapshot_id,
        "style_snapshot_sha256_used": ctx.x_style_sha,
        "strategy_params": p,
        "strategy_params_hash": domain_contracts.strategy_params_hash(p),
        "non_default_strategy_params": non_default_flag,
        "comparison_arm": bool(comparison_arm),
        "comparison_arm_kind": comparison_arm_kind,
        "report_sim_idealized_exclusion": bool(is_report_sim),
        "initial_capital": float(initial_capital),
        "holdout": {
            "holdout_state": holdout_state_final,
            "holdout_metrics_included": bool(touches_holdout and unseal_granted),
            "metrics_included": bool(touches_holdout and unseal_granted),
            "unseal_id": unseal_id if (touches_holdout and unseal_granted) else None,
            "holdout_ledger_sha256": ledger_sha_val,
            "window_start": HOLDOUT_START,
            "window_end": str(ctx.input_manifest.get("date_end") or end),
        },
        "signal_diagnostics": {
            "first_predictable_trade_date": first_pred,
            "evaluation_base_date": base_date,
            "signal_available_ratio": signal_available_ratio,
            "signal_unavailable_streak_max_trade_days": max_streak_td,
            "max_loaded_trade_date": ctx.max_loaded_trade_date,
        },
        "performance": perf,
        "turnover": turnover_stats,
        "forced_hold": {
            "forced_hold_days_total": turnover_stats["forced_hold_days_total"],
            "forced_hold_ratio": turnover_stats["forced_hold_ratio"],
        },
        "solver_status_counts": solver_status_counts,
        "skip_reason_counts": skip_reason_counts,
        "base_infeasible_count": base_infeasible_total,
        "constraint_relaxations_summary": {
            "optimal_relaxed_count": solver_status_counts.get("optimal_relaxed", 0),
            "relaxed_industries": sorted(relaxed_ind_set),
            "relaxed_styles": sorted(relaxed_sty_set),
            "max_ind_band_excess": ind_excess_max_all,
            "max_style_band_excess": sty_excess_max_all,
        },
        "preclose_missing_count": int(preclose_missing_max),
        "benchmark_diagnostics": {
            "benchmark_modes_observed": sorted(set(bench_modes_seen)),
            "benchmark_unavailable_count": int(bench_unavail_count),
            "benchmark_l1_l2_l3_all": bool(bench_modes_seen) and all(m in L1_L2_L3_MODES for m in bench_modes_seen),
        },
        "capacity": cap_summary,
        "delisted_writeoff_summary": {
            "n_delisted_writeoff_events": len(wo_rows),
            "total_writeoff_loss": sum(float(w["delisted_writeoff_loss"]) for w in wo_rows),
            "total_cash_recovered": sum(float(w["cash_recovered"]) for w in wo_rows),
            "recovery_rate": delist_rec_rate,
            "suspended_locked_weight_peak": max_susp_locked_weight,
        },
        "severe_warnings": severe,
        "main_acceptance_passed": False,
        "acceptance_block_reasons": [],
        "recompute_check": {"performed": True, "passed": False},
        "files": {},
        "official_verification": pm.official_verification_disclosure(),
        "max_loaded_trade_date": ctx.max_loaded_trade_date,
        "universe_disclosure": {
            "universe_includes_delisted": in_universe_delisted,
            "bj_excluded_count": ctx.bj_excluded_count,
            "non_pit_disclosure": [
                "stock_basic 上市/退市日期与行业分类非严格逐日 PIT 成分全集，存在残余前视风险" if not ctx.namechange_rows else "namechange 退市整理期使用 PIT ann_date<=信号日过滤",
                "信号/成交时序为信号日 s 收盘 E(ε) → 下一交易日 d_exec=s+1 开盘成交",
            ],
        },
    }

    if not write_files:
        return summary

    # 返回落盘所需中间结构与 summary（由发布包装统一处理 audit/原子改名/Holdout）
    return {
        "summary": summary,
        "frames": {
            "daily_nav.parquet": _polars_rows(daily_rows, {
                "trade_date": pl.String, "nav_portfolio": pl.Float64, "nav_benchmark": pl.Float64,
                "nav_portfolio_no_writeoff_sensitivity": pl.Float64, "portfolio_value_qfq_scale": pl.Float64,
                "cash_qfq_scale": pl.Float64, "cash_pre_open_qfq_scale": pl.Float64,
                "position_market_value_close_qfq_scale": pl.Float64, "position_count": pl.Int64,
                "excess_return_daily": pl.Float64, "is_evaluation_base_row": pl.Boolean,
            }),
            "trades_daily.parquet": _polars_rows(trade_rows, {
                "trade_date": pl.String, "signal_date": pl.String, "stock_code": pl.String, "side": pl.String,
                "qty_qfq_units": pl.Float64, "price_open_ref": pl.Float64, "price_exec": pl.Float64,
                "limit_up_qfq": pl.Float64, "limit_down_qfq": pl.Float64, "commission": pl.Float64,
                "stamp_tax": pl.Float64, "fee_total": pl.Float64, "slippage_cost": pl.Float64,
                "notional_open_ref": pl.Float64,
            }),
            "positions_daily.parquet": _polars_rows(pos_rows, {
                "trade_date": pl.String, "stock_code": pl.String, "qty_qfq_units": pl.Float64,
                "close_price_qfq": pl.Float64, "market_value_close_qfq": pl.Float64, "weight_close": pl.Float64,
            }),
            "rebalance_orders.parquet": _polars_rows(order_rows, {
                "signal_date": pl.String, "trade_date": pl.String, "stock_code": pl.String, "side": pl.String,
                "planned_weight_change": pl.Float64, "executed_weight_change": pl.Float64,
                "qty_qfq_units": pl.Float64, "turnover_value_qfq_scale": pl.Float64,
            }),
            "rebalance_events.parquet": _polars_rows(reb_ev_rows, {
                "trade_date": pl.String, "signal_date": pl.String, "solver_status": pl.String, "skip_reason": pl.String,
                "base_infeasible_flag": pl.Boolean, "turnover_oneway": pl.Float64, "turnover_twoleg_sum": pl.Float64,
                "fee_total": pl.Float64, "slippage_cost_total": pl.Float64, "v_pre_open": pl.Float64,
                "cash_pre_open": pl.Float64, "n_held_sell_locked": pl.Int64, "n_force_exit_planned": pl.Int64,
                "forced_exit_deferred": pl.Boolean, "n_idealized_sold_holdings": pl.Int64,
                "slippage_buy_rate": pl.Float64, "slippage_sell_rate": pl.Float64, "commission_buy_rate": pl.Float64,
                "commission_sell_rate": pl.Float64, "stamp_tax_sell_rate": pl.Float64, "benchmark_weight_mode": pl.String,
                "benchmark_unavailable_flag": pl.Boolean, "signal_unavailable_flag": pl.Boolean,
            }),
            "rebalance_target_weights.parquet": _polars_rows(tw_rows, {
                "trade_date": pl.String, "signal_date": pl.String, "stock_code": pl.String, "industry_code": pl.String,
                "w_target_full": pl.Float64, "w_lp_var": pl.Float64, "w_fixed": pl.Float64, "w_prev_drift_open": pl.Float64,
                "b_leg_weight": pl.Float64, "s_leg_weight": pl.Float64, "b_weight": pl.Float64,
                "delta_ind": pl.Float64, "delta_style": pl.Float64, "can_buy": pl.Boolean, "can_sell": pl.Boolean,
                "limit_up_qfq": pl.Float64, "limit_down_qfq": pl.Float64,
                **{f"x_style_{k}": pl.Float64 for k in range(9)},
            }),
            "delisted_writeoff_events.parquet": _polars_rows(wo_rows, {
                "stock_code": pl.String, "delist_date": pl.String, "event_date": pl.String, "qty_before": pl.Float64,
                "v_last": pl.Float64, "recovery_rate": pl.Float64, "cash_recovered": pl.Float64,
                "delisted_writeoff_loss": pl.Float64,
            }),
        },
    }


def susp_global(ctx: BacktestMarketContext, i_glob: int) -> np.ndarray:
    ts_t = ctx.tradestatus[i_glob] if ctx.tradestatus is not None else np.ones(ctx.N)
    vol_t = ctx.volume[i_glob] if ctx.volume is not None else np.ones(ctx.N)
    o_t = ctx.raw_open[i_glob]
    return (ts_t == 0) | (vol_t == 0) | ~np.isfinite(o_t) | (o_t <= 0)


def _bench_val(ctx: BacktestMarketContext, series: np.ndarray, i_glob: int) -> float:
    v = float(series[i_glob])
    if np.isfinite(v) and v > 0:
        return v
    # 回退：用信号池之外可得的最后有效基准点位或常数 1.0（无基准指数序列时避免 NaN 污染）
    finite_prev = series[: i_glob + 1]
    ok = finite_prev[np.isfinite(finite_prev) & (finite_prev > 0)]
    return float(ok[-1]) if ok.size else 1.0
