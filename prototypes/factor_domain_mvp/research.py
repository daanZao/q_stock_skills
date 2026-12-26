"""THROWAWAY PROTOTYPE (#454) research layer (dev_repro only, partial local 4 styles).

No psycopg2 / network / qstock imports. Never touches Holdout (>= 2022-01-04).
"""
from __future__ import annotations

import json
import math
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import polars as pl

from .panel import FIXED_39, InputPanel
from .store import canonical_hash, load_snapshot_matrices, sha256_file

EVAL_START = "20140602"
SIGNAL_END = "20170414"  # all d<=5 returns realize before 2017-04-28 (dev_repro end)
RISK_MODEL_VERSION = "prototype_local_4style_v1"


def cs_zscore_eq(v: np.ndarray) -> np.ndarray:
    m = np.isfinite(v)
    out = np.full_like(v, np.nan)
    n = int(m.sum())
    if n < 30:
        return out
    x = v[m]
    mu = float(x.mean())
    sd = float(x.std(ddof=1))
    if sd < 1e-12:
        return out
    out[m] = (x - mu) / sd
    return out


def build_local_4styles(panel: InputPanel) -> tuple[dict[str, np.ndarray], dict]:
    T, N = panel.T, panel.N
    r_i = panel.ret.copy()
    # Market returns for 000300 aligned on trading calendar.
    c300 = panel.close_300
    prev_c300 = np.r_[np.nan, c300[:-1]]
    r_m = np.where(np.isfinite(c300) & np.isfinite(prev_c300) & (prev_c300 > 0), c300 / prev_c300 - 1.0, np.nan)

    # Beta: rolling OLS slope with intercept, window 250, min_pairs 120 (prototype override).
    beta = np.full((T, N), np.nan)
    win = 250
    minp = 120
    for t in range(minp, T):
        s0 = max(0, t - win + 1)
        rm = r_m[s0:t + 1]
        ry = r_i[s0:t + 1]
        valid_m = np.isfinite(rm)
        ok = valid_m[:, None] & np.isfinite(ry)
        cnt = ok.sum(axis=0).astype(np.float64)
        rm0 = np.where(valid_m, rm, 0.0)[:, None]
        rmy = np.where(ok, ry, 0.0)
        mx = rm0.sum(axis=0) / np.maximum(cnt, 1)
        my = rmy.sum(axis=0) / np.maximum(cnt, 1)
        dx = np.where(ok, rm0 - mx, 0.0)
        dy = np.where(ok, ry - my, 0.0)
        vx = (dx * dx).sum(axis=0)
        cv = (dx * dy).sum(axis=0)
        okf = (cnt >= minp) & (vx > 1e-14)
        beta[t] = np.where(okf, cv / np.where(okf, vx, 1.0), np.nan)

    # Momentum: skip recent 21 trading days, sum log returns over preceding up to 250 days (min 120).
    mom = np.full((T, N), np.nan)
    log_r = np.log(np.where(1.0 + r_i > 0, 1.0 + r_i, np.nan))
    for t in range(0, T):
        end = t - 21  # inclusive index of last non-skipped day: t-21
        start = max(0, end - 250 + 1)
        if end < start:
            continue
        seg = log_r[start:end + 1]
        ok = np.isfinite(seg)
        cnt = ok.sum(axis=0)
        mom[t] = np.where(cnt >= minp, np.where(ok, seg, 0.0).sum(axis=0), np.nan)

    # Volatility: 250d std of daily returns (min 120 valid).
    vol = np.full((T, N), np.nan)
    for t in range(minp, T):
        s0 = max(0, t - win + 1)
        seg = r_i[s0:t + 1]
        ok = np.isfinite(seg)
        cnt = ok.sum(axis=0)
        mu = np.where(ok, seg, 0.0).sum(axis=0) / np.maximum(cnt, 1)
        var = (np.where(ok, seg - mu, 0.0) ** 2).sum(axis=0) / np.maximum(cnt - 1, 1)
        vol[t] = np.where(cnt >= minp, np.sqrt(var), np.nan)

    # Liquidity: STOM = ln(sum(turn/100 over 21 trading days)), suspended turn->0 on fixed grid.
    # Reload turnover_rate column from frozen daily parquet:
    daily_turn = pl.read_parquet(Path(panel.dir) / "daily.parquet", columns=["trade_date", "stock_code", "turnover_rate", "tradestatus"])
    turn_mat = np.full(T * N, np.nan)
    didx = {d: i for i, d in enumerate(panel.dates)}
    sidx = {c: i for i, c in enumerate(panel.codes)}
    fl = np.array([didx[d] * N + sidx[c] for d, c in zip(daily_turn["trade_date"].to_list(), daily_turn["stock_code"].to_list())], dtype=np.int64)
    tv = np.array([np.nan if v is None else float(v) / 100.0 for v in daily_turn["turnover_rate"].to_list()], dtype=np.float64)
    turn_mat[fl] = np.where(daily_turn["tradestatus"].to_numpy() == 0, 0.0, tv)
    turn_mat = turn_mat.reshape(T, N)
    stom = np.full((T, N), np.nan)
    for t in range(20, T):
        seg = turn_mat[t - 20:t + 1]
        ssum = np.where(np.isfinite(seg), seg, 0.0).sum(axis=0)
        stom[t] = np.where(ssum > 0, np.log(np.maximum(ssum, 1e-12)), np.nan)

    raw = {"Beta": beta, "Momentum": mom, "Volatility": vol, "Liquidity": stom}
    # Equal-weight cross-sectional z-score (no total_mv locally):
    zscored = {}
    for k, v in raw.items():
        zv = np.full_like(v, np.nan)
        for t in range(0, T, 50):
            for tt in range(t, min(T, t + 50)):
                zv[tt] = cs_zscore_eq(np.where(panel.univ[tt], v[tt], np.nan))
        zscored[k] = zv

    meta = {
        "risk_model_version": RISK_MODEL_VERSION,
        "styles_included": ["Beta", "Momentum", "Volatility", "Liquidity"],
        "styles_missing_vs_cne5_avail": ["Size", "Earnings_Yield", "Growth", "Value", "Leverage"],
        "missing_reason": "本地冻结输入无历史总市值与 Tushare PIT 财报 staging，不用伪代理冒充 CNE5-avail",
        "zscore_mean": "equal_weight_no_total_mv",
        "window_simplifications": {
            "Beta": "W250 min_pairs=120 on 000300 returns (equal OLS slope)",
            "Momentum": "skip 21 days, lookback <=250d min_valid=120 log return sum (not #401 RSTR 500d half-life)",
            "Volatility": "250d daily return std min_valid=120 (DASTD core only)",
            "Liquidity": "STOM 21d ln(sum(turn/100)) full 21d",
        },
        "style_nan_stock_handling": "style z 为 NaN 的行不进入共同截面 Z 掩码（原型显式口径）",
    }
    # Materialize style snapshot manifest for traceability.
    style_dir = panel.dir.parent.parent / "derived_inputs"
    style_dir.mkdir(parents=True, exist_ok=True)
    out_npz = style_dir / f"prototype_local_4style_{panel.manifest['input_snapshot_id']}.npz"
    np.savez_compressed(out_npz, **{k: zscored[k] for k in zscored})
    style_manifest = {
        "risk_model_version": RISK_MODEL_VERSION,
        "input_data_version": panel.manifest["input_data_version"],
        "file": str(out_npz),
        "sha256": sha256_file(out_npz),
        "meta": meta,
    }
    (out_npz.parent / (out_npz.stem + ".manifest.json")).write_text(json.dumps(style_manifest, ensure_ascii=False, indent=2) + "\n")
    meta["style_snapshot_file"] = str(out_npz)
    meta["style_snapshot_sha256"] = style_manifest["sha256"]
    return zscored, meta


def fwd_ret_open(open_m: np.ndarray, t: int, d: int) -> np.ndarray:
    T, N = open_m.shape
    if t + 1 + d >= T:
        return np.full(N, np.nan)
    o1, o2 = open_m[t + 1], open_m[t + 1 + d]
    ok = np.isfinite(o1) & np.isfinite(o2) & (o1 > 0)
    out = np.full(N, np.nan)
    out[ok] = o2[ok] / o1[ok] - 1.0
    return out


def resid_and_z(x_row: np.ndarray, Z: np.ndarray) -> np.ndarray:
    # 3-sigma mean clipping then lstsq OLS residual z-score on given cross-section rows.
    ok = np.isfinite(x_row)
    if ok.sum() < 250:
        return np.full(len(x_row), np.nan)
    x = x_row.copy()
    xv = x[ok]
    mu, sd = xv.mean(), xv.std(ddof=1)
    if sd < 1e-12:
        return np.full(len(x_row), np.nan)
    lo, hi = mu - 3 * sd, mu + 3 * sd
    x[ok] = np.clip(xv, lo, hi)
    beta = np.linalg.lstsq(Z[ok], x[ok], rcond=None)[0]
    u = x[ok] - Z[ok] @ beta
    usd = u.std(ddof=1)
    out = np.full(len(x_row), np.nan)
    if usd < 1e-12:
        return out
    out[ok] = u / usd
    return out


def ols_last_coef(Z: np.ndarray, u: np.ndarray, r: np.ndarray) -> float:
    M = np.column_stack([Z, u])
    coef = np.linalg.lstsq(M, r, rcond=None)[0]
    return float(coef[-1])


def pearson(a: np.ndarray, b: np.ndarray) -> float:
    m = np.isfinite(a) & np.isfinite(b)
    if m.sum() < 10:
        return np.nan
    x, y = a[m], b[m]
    sx, sy = x.std(ddof=1), y.std(ddof=1)
    if sx < 1e-12 or sy < 1e-12:
        return np.nan
    return float(np.corrcoef(x, y)[0, 1])


def rankdata_avg(v: np.ndarray) -> np.ndarray:
    order = np.argsort(v, kind="mergesort")
    sv = v[order]
    starts = np.flatnonzero(np.r_[True, sv[1:] != sv[:-1]])
    ends = np.r_[starts[1:], len(sv)]
    avg_r = (starts + 1 + ends) / 2.0
    rs = np.repeat(avg_r, ends - starts)
    out = np.empty(len(v), dtype=np.float64)
    out[order] = rs
    return out


def spearman(a: np.ndarray, b: np.ndarray) -> float:
    m = np.isfinite(a) & np.isfinite(b)
    if m.sum() < 30:
        return np.nan
    return pearson(rankdata_avg(a[m]), rankdata_avg(b[m]))


def chk_d2_from_df(fk_df):
    out = []
    for fid in fk_df["factor_id"].unique().to_list():
        arr = fk_df.filter(pl.col("factor_id") == fid).filter(pl.col("horizon_d") == 2)["f_over_d"].to_numpy()
        arr = arr[np.isfinite(arr)]
        if len(arr) >= 10:
            sd = arr.std(ddof=1)
            out.append({"factor_id": fid, "ir": math.sqrt(252) * arr.mean() / sd if sd > 1e-15 else None})
    return out


def run_research(store_dir: str | Path, input_dir: str | Path, snapshot: str, signal_stride: int = 5, run_ap: bool = False, ap_python: str | None = None) -> dict:
    from . import report_html

    t_all0 = time.perf_counter()
    store = Path(store_dir)
    from .store import resolve_snapshot_dir
    snap_dir = resolve_snapshot_dir(store, snapshot)
    sman = json.loads((snap_dir / "manifest.json").read_text(encoding="utf-8"))
    run_man = json.loads(Path(sman["run_manifest_ref"]).read_text(encoding="utf-8"))
    assert sman["materialization_spec"]["input_data_version"] == json.loads((Path(input_dir) / "input_manifest.json").read_text())["input_data_version"], "input snapshot mismatch between materialize and research"

    factor_ids = sman["factor_ids"]
    panel = InputPanel(input_dir)
    assert panel.dates == sorted(panel.dates) and panel.dates[-1] < "20220104"
    T, N = panel.T, panel.N

    styles_z, style_meta = build_local_4styles(panel)
    style_names = ["Beta", "Momentum", "Volatility", "Liquidity"]
    # Precompute Z matrix per date on Universe rows for all grid dates.
    grid_idx = list(range(0, T - 8, signal_stride))
    grid_idx = [t for t in grid_idx if panel.dates[t] <= SIGNAL_END]
    Z_by_t: dict[int, np.ndarray] = {}
    base_idx_by_t: dict[int, np.ndarray] = {}
    for t in grid_idx:
        u_idx = np.flatnonzero(panel.univ[t])
        st_cols = np.column_stack([styles_z[k][t, u_idx] for k in style_names])
        z_ok = np.isfinite(st_cols).all(axis=1)
        keep = u_idx[z_ok]
        Zm = np.column_stack([panel.industry_onehot(t, keep), st_cols[z_ok]])
        Z_by_t[t] = Zm
        base_idx_by_t[t] = keep

    # Precompute forward returns for grid dates and horizons.
    horizons = [1, 2, 3, 4, 5]
    R_by_td: dict[tuple[int, int], np.ndarray] = {}
    for t in grid_idx:
        if panel.dates[t] >= EVAL_START:
            for d in horizons:
                # Hard causal guard: realized end index must be <= last dev_repro index and < 2022.
                assert panel.dates[t + 1 + d] <= "20170428" and panel.dates[t + 1 + d] < "20220104"
                R_by_td[(t, d)] = fwd_ret_open(panel.base["OPEN"], t, d)

    # Pass 1: single-factor stats in shard batches (bounds RAM).
    single_rows = []
    fk_series_rows = []
    canon_map = {}
    spec_all = {f["factor_id"]: f for f in json.loads(Path(__file__).resolve().parent.joinpath("data/alpha191_errata_decision.json").read_text())["factors"]}

    shard_col_map: dict[str, list[str]] = {}
    for c in factor_ids:
        num = int(c[5:])
        shard_key = f"Alpha{(num-1)//32+1:03d}"  # group key by index
    shard_groups: dict[int, list[str]] = {}
    for c in factor_ids:
        shard_groups.setdefault((int(c[5:]) - 1) // 32, []).append(c)
    for _, cols in sorted(shard_groups.items()):
        mats, _, _ = load_snapshot_matrices(store, snap_dir, cols)
        for fid in cols:
            X = mats[fid]
            canon_map[fid] = spec_all[fid]["canonical_string"]
            f_by_d = {d: [] for d in horizons}
            ric_list = []
            n_cs_list = []
            dates_eval = []
            for t in grid_idx:
                if panel.dates[t] < EVAL_START:
                    continue
                b_idx = base_idx_by_t[t]
                x_row = X[t, b_idx]
                Zm = Z_by_t[t]
                uz = resid_and_z(x_row, Zm)
                ok_u = np.isfinite(uz)
                if int(ok_u.sum()) < 250:
                    continue
                # Raw Spearman RankIC on S_{k,t} with R(d=2)
                r2 = R_by_td[(t, 2)][b_idx]
                m_ric = ok_u & np.isfinite(r2)
                if int(m_ric.sum()) >= 250:
                    ric = spearman(x_row[m_ric], r2[m_ric])
                    if np.isfinite(ric):
                        ric_list.append(ric)
                dates_eval.append(panel.dates[t])
                n_cs_list.append(int(ok_u.sum()))
                for d in horizons:
                    r_d = R_by_td[(t, d)][b_idx]
                    m_d = ok_u & np.isfinite(r_d)
                    if int(m_d.sum()) < 250 or int(m_d.sum()) - 43 < 20:
                        f_by_d[d].append(np.nan)
                        continue
                    # Re-project on the exact S_{k,t} subset for FWL consistency.
                    u_sub_full = resid_and_z(x_row[m_d], Zm[m_d])
                    r_sub = r_d[m_d]
                    ok2 = np.isfinite(u_sub_full) & np.isfinite(r_sub)
                    if int(ok2.sum()) < 250:
                        f_by_d[d].append(np.nan)
                        continue
                    fk = ols_last_coef(Zm[m_d][ok2], u_sub_full[ok2], r_sub[ok2])
                    f_by_d[d].append(fk)
                    fk_series_rows.append({
                        "trade_date": panel.dates[t], "factor_id": fid, "horizon_d": d,
                        "f_k": fk, "f_over_d": fk / d,
                        "realized_end_trade_date": panel.dates[t + 1 + d],
                    })
            for d in horizons:
                arr = np.array(f_by_d[d], dtype=np.float64)
                arr = arr[np.isfinite(arr)]
                if len(arr) >= 10:
                    f_k = arr / d
                    mean_f = float(f_k.mean())
                    sd_f = float(f_k.std(ddof=1))
                    ir_rep = float(math.sqrt(252) * mean_f / sd_f) if sd_f > 1e-15 else None
                    ir_std = float(math.sqrt(252 / d) * mean_f / sd_f) if sd_f > 1e-15 else None
                else:
                    mean_f = sd_f = ir_rep = ir_std = None
                single_rows.append({
                    "factor_id": fid,
                    "horizon_d": d,
                    "factor_ir_report": ir_rep,
                    "factor_ir_std_scale": ir_std,
                    "factor_return_mean_daily": mean_f,
                    "n_obs": int(len(arr)),
                })
            rk_arr = np.array(ric_list, dtype=np.float64)
            rk_mean = float(rk_arr.mean()) if len(rk_arr) else None
            rk_sd = float(rk_arr.std(ddof=1)) if len(rk_arr) > 1 else None
            ricir = float(rk_mean / rk_sd) if rk_mean is not None and rk_sd and rk_sd > 1e-15 else None
            for row in single_rows[-len(horizons):]:
                row["rank_ic_mean_d2_aux"] = rk_mean
                row["rank_icir_unannualized_aux"] = ricir
                row["mean_cross_section_n"] = float(np.mean(n_cs_list)) if n_cs_list else None
        del mats

    # Main ranking by signed factor_ir_report at d_main=2 (ties by numeric factor id).
    main_rows = {r["factor_id"]: r for r in single_rows if r["horizon_d"] == 2 and r["factor_ir_report"] is not None}
    ranked_ids = sorted(main_rows.keys(), key=lambda fid: (-main_rows[fid]["factor_ir_report"], int(fid[5:])))
    top20_ids = ranked_ids[:20]

    # Pass 2: joint f^{(J)} for Top-20 (explicit in-sample selection diagnostic) on all grid dates for causal lookback.
    J = len(top20_ids)
    mats_top, _, _ = load_snapshot_matrices(store, snap_dir, top20_ids)
    joint_f_by_t: dict[int, np.ndarray] = {}
    joint_f_rows = []
    joint_meta_rows = []
    for t in grid_idx:
        b_idx = base_idx_by_t[t]
        Zm = Z_by_t[t]
        U = np.column_stack([mats_top[fid][t, b_idx] for fid in top20_ids])
        # Residualize each factor on Z on common cross-section where all U finite.
        common = np.isfinite(U).all(axis=1)
        R = R_by_td.get((t, 2))
        if R is None:
            R = fwd_ret_open(panel.base["OPEN"], t, 2)[b_idx]
        else:
            R = R[b_idx]
            assert panel.dates[t + 3] < "20220104"
        common_r = common & np.isfinite(R)
        n_obs = int(common_r.sum())
        rank_z_est = min(43, n_obs)
        df_resid = n_obs - rank_z_est - J
        if n_obs < 250 or df_resid < 100:
            joint_f_by_t[t] = np.full(J, np.nan)
            joint_meta_rows.append({"trade_date": panel.dates[t], "n_joint_obs": n_obs, "joint_residual_df": df_resid, "valid": False})
            continue
        Zc = Zm[common_r]
        Uc = U[common_r]
        Rc = R[common_r]
        # FWL via lstsq: project R and each U column on Zc using lstsq (no normal eq inversion).
        beta_r = np.linalg.lstsq(Zc, Rc, rcond=None)[0]
        R_res = Rc - Zc @ beta_r
        beta_u = np.linalg.lstsq(Zc, Uc, rcond=None)[0]
        U_res = Uc - Zc @ beta_u
        f_vec = np.linalg.lstsq(U_res, R_res, rcond=None)[0]
        joint_f_by_t[t] = f_vec
        joint_meta_rows.append({"trade_date": panel.dates[t], "n_joint_obs": n_obs, "joint_residual_df": int(df_resid), "valid": True})
        for k, fid in enumerate(top20_ids):
            joint_f_rows.append({"trade_date": panel.dates[t], "factor_id": fid, "horizon_d": 2, "f_k": float(f_vec[k])})

    # Model IC at each evaluation signal date with strict causal realized_end <= signal index rule.
    T_lookback_slots = 48  # 48 slots on 5-day stride ~ 240 trading days (prototype parameter)
    model_ic_rows = []
    for pos, t in enumerate(grid_idx):
        if panel.dates[t] < EVAL_START:
            continue
        ic_val = None
        warmup_status = "warmup_incomplete"
        if pos >= T_lookback_slots:
            last48 = grid_idx[pos - T_lookback_slots:pos]  # immediately preceding 48 grid slots
            causal_ok = all(s + 3 <= t for s in last48)
            mat_f = np.array([joint_f_by_t[s] for s in last48])
            if causal_ok and np.isfinite(mat_f).all():
                mu_vec = mat_f.mean(axis=0)
                b_idx = base_idx_by_t[t]
                Zm = Z_by_t[t]
                U = np.column_stack([mats_top[fid][t, b_idx] for fid in top20_ids])
                R = R_by_td[(t, 2)][b_idx]
                m_ic = np.isfinite(U).all(axis=1) & np.isfinite(R)
                if int(m_ic.sum()) >= 250:
                    Uz = np.column_stack([resid_and_z(U[m_ic, j], Zm[m_ic]) for j in range(J)])
                    ok_u = np.isfinite(Uz).all(axis=1)
                    if int(ok_u.sum()) >= 250:
                        alpha_hat = Uz[ok_u] @ mu_vec
                        Zic = Zm[m_ic][ok_u]
                        Ric = R[m_ic][ok_u]
                        eps_real = Ric - Zic @ np.linalg.lstsq(Zic, Ric, rcond=None)[0]
                        ic_val = pearson(alpha_hat, eps_real)
                        if ic_val is not None and np.isfinite(ic_val):
                            warmup_status = "ok"
        model_ic_rows.append({"trade_date": panel.dates[t], "ic_pearson": ic_val, "warmup_status": warmup_status})

    model_ics = np.array([r["ic_pearson"] for r in model_ic_rows if r["ic_pearson"] is not None], dtype=np.float64)
    model_summary = {
        "mode": "prototype_insample_top20_partial_style_ic",
        "in_sample_selection": True,
        "top20_factor_ids": top20_ids,
        "ic_mean": float(model_ics.mean()) if len(model_ics) else None,
        "ic_std": float(model_ics.std(ddof=1)) if len(model_ics) > 1 else None,
        "ic_tstat": float(model_ics.mean() / (model_ics.std(ddof=1) / math.sqrt(len(model_ics)))) if len(model_ics) > 1 and model_ics.std(ddof=1) > 1e-15 else None,
        "ic_win_rate": float((model_ics > 0).mean()) if len(model_ics) else None,
        "t_obs": int(len(model_ics)),
        "n_signal_dates_evaluated": len(model_ic_rows),
        "prototype_T_lookback_slots": T_lookback_slots,
        "signal_stride_trading_days": signal_stride,
        "d_main": 2,
        "execution_lag_open_bars": 1,
        "holding_bars": 2,
        "return_price_basis": "next_open_to_next_open",
    }

    # Save series files to report directory under reports/<run_id>/.
    run_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-res-{uuid.uuid4().hex[:6]}"
    report_dir = store / "reports" / run_id
    report_dir.parent.mkdir(parents=True, exist_ok=True)
    tmp_report = report_dir.parent / f".tmp-{run_id}"
    (tmp_report / "series").mkdir(parents=True, exist_ok=False)

    series_files = []
    def write_series(name: str, rows: list[dict]) -> None:
        if not rows:
            return
        p = tmp_report / "series" / name
        pl.DataFrame(rows).write_parquet(p, compression="zstd")
        series_files.append({"path": str(Path("series") / name), "sha256": sha256_file(p), "rows": len(rows)})

    write_series("single_factor_fk_daily.parquet", fk_series_rows)
    write_series("single_factor_metrics.parquet", single_rows)
    write_series("joint_factor_returns_daily.parquet", joint_f_rows)
    write_series("joint_ic_daily.parquet", model_ic_rows)
    write_series("joint_meta_daily.parquet", joint_meta_rows)

    # Save mu_vec and last residual matrix info for apply signal (using last eval date residuals).
    # Compute residuals on the last grid date for Top-20 so apply can reuse alpha_hat on that date.
    t_last = grid_idx[-1]
    b_idx = base_idx_by_t[t_last]
    Zm = Z_by_t[t_last]
    U = np.column_stack([mats_top[fid][t_last, b_idx] for fid in top20_ids])
    m_last = np.isfinite(U).all(axis=1)
    Uz = np.column_stack([resid_and_z(U[m_last, j], Zm[m_last]) for j in range(J)])
    mu_for_last, mu_mode = None, "last_48_valid_slots"
    prior_grid = [s for s in grid_idx if s < t_last and s + 3 <= t_last]
    last48 = prior_grid[-T_lookback_slots:]
    if len(last48) == T_lookback_slots and np.isfinite(np.array([joint_f_by_t[s] for s in last48])).all():
        mu_for_last = np.array([joint_f_by_t[s] for s in last48]).mean(axis=0)
    else:
        mu_mode = "warmup_incomplete_fallback_equal_weight_mean_abs_ir_signed"
        # Disclosed fallback so signal page can still demonstrate output format.
        mu_for_last = np.array([main_rows[fid]["factor_ir_report"] / math.sqrt(252) for fid in top20_ids])
        mu_for_last = mu_for_last / np.sum(np.abs(mu_for_last))

    np.savez_compressed(
        tmp_report / "latest_scores_state.npz",
        date=np.array([panel.dates[t_last]]),
        stock_idx=b_idx[m_last],
        scores=(Uz @ mu_for_last),
        mu=mu_for_last,
        top20_ids=np.array(top20_ids),
        mu_mode=np.array([mu_mode]),
    )

    # Recompute check from written series parquet files (independent readback).
    # Independent recompute of IR_report from raw written f_over_d series.
    fk_df = pl.read_parquet(tmp_report / "series" / "single_factor_fk_daily.parquet")
    assert str(fk_df["trade_date"].max()) <= "20170428" and str(fk_df["realized_end_trade_date"].max()) <= "20170428"
    max_ir_diff = 0.0
    for row in chk_d2_from_df(fk_df):
        ref = main_rows.get(row["factor_id"])
        if ref is not None:
            if row["ir"] is not None:
                max_ir_diff = max(max_ir_diff, abs(row["ir"] - ref["factor_ir_report"]))
    chk_ic = pl.read_parquet(tmp_report / "series" / "joint_ic_daily.parquet")["ic_pearson"].drop_nulls().drop_nans().to_numpy()
    ic_mean_read = float(chk_ic.mean()) if len(chk_ic) else None
    ic_diff = abs(ic_mean_read - model_summary["ic_mean"]) if ic_mean_read is not None and model_summary["ic_mean"] is not None else 0.0
    recompute_check = {
        "performed": True,
        "max_abs_diff_factor_ir_report": max_ir_diff,
        "max_abs_diff_model_ic_mean": ic_diff,
        "tolerance": 1e-10,
        "passed": bool(max_ir_diff < 1e-10 and ic_diff < 1e-10),
    }

    elapsed = time.perf_counter() - t_all0
    metrics = {
        "schema_version": "factor_research_report/prototype_454",
        "prototype": True,
        "report_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "identity": {
            "factor_set_id": "prototype_local_available_v1",
            "approval_status": "draft",
            "factor_set_manifest_ref": str(Path(sman["run_manifest_ref"]).parent.parent.parent / "factor_sets" / "prototype_local_available_v1" / "1.0.0.json"),
            "formula_version": sman["formula_version"],
            "formula_set_hash": sman["formula_set_hash"],
            "input_data_version": sman["input_data_version"],
            "snapshot_id": sman["snapshot_id"],
            "risk_model_version": RISK_MODEL_VERSION,
            "residual_mode": "prototype_partial_style_residual",
        },
        "time_and_sample_contract": {
            "sample_window": "dev_repro_only",
            "signal_eval_start": EVAL_START,
            "signal_eval_end": SIGNAL_END,
            "holdout_state": "sealed_untouched_not_read",
            "max_input_date": panel.dates[-1],
            "d_main": 2,
            "single_factor_horizons": horizons,
            "min_cross_section_n": 250,
            "signal_stride_trading_days": signal_stride,
        },
        "style_meta": style_meta,
        "single_factor_table": sorted([r for r in single_rows if r["horizon_d"] == 2], key=lambda r: (-(r["factor_ir_report"] if r["factor_ir_report"] is not None else -999), r["factor_id"])),
        "single_factor_by_horizon": single_rows,
        "model_ic_summary": model_summary,
        "universe_disclosure": {**panel.universe_stats, "non_pit_disclosure": panel.manifest.get("non_pit_disclosure", [])},
        "survivorship_disclosure": "当前存活/库内 Universe 近似回测：未并入完整历史退市补采池。剔除已退市股使纯多头反转类结论偏乐观（2012–2015 截面缺失约 7%–9.2%）（引自 #411 基线估计，非本次实测）",
        "series_files": series_files,
        "recompute_check": recompute_check,
        "elapsed_seconds": round(elapsed, 3),
        "holdout_metrics_included": False,
        "non_investment_advice": True,
    }

    # Optional AP bridge on Top-8 + quantile_html Top-3.
    if run_ap:
        from . import ap_bridge
        try:
            ap_res = ap_bridge.run_ap_auxiliary(
                report_dir=tmp_report,
                input_dir=input_dir,
                snapshot_matrices_top={fid: mats_top[fid] for fid in top20_ids[:8]},
                ap_python=ap_python,
            )
            metrics["ap_auxiliary"] = ap_res
        except Exception as e:
            metrics["ap_auxiliary"] = {"status": "error", "error": f"{type(e).__name__}: {e}"}
    else:
        metrics["ap_auxiliary"] = {"status": "not_run", "reason": "run_ap not enabled in this invocation"}

    (tmp_report / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    report_html.write_report_html(tmp_report, metrics)
    report_html.write_markdown_summary(tmp_report, metrics)
    tmp_report.rename(report_dir)
    metrics["report_dir"] = str(report_dir)
    metrics["html_path"] = str(report_dir / "report.html")
    # Patch report_dir into saved metrics.json (content hash recorded in run index).
    metrics["series_files_note"] = "series sha256 in metrics refer to immutable series files"
    (report_dir / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")

    r_dir = store / "runs" / run_id
    r_dir.mkdir(parents=True, exist_ok=False)
    (r_dir / "run_manifest.json").write_text(json.dumps({
        "prototype": True, "run_id": run_id, "kind": "research", "input_data_version": sman["input_data_version"],
        "factor_set_manifest_hash": json.loads(Path(store / "factor_sets" / "prototype_local_available_v1" / "1.0.0.json").read_text())["manifest_hash"],
        "snapshot_id": sman["snapshot_id"], "signal_stride": signal_stride, "created_at": datetime.now(timezone.utc).isoformat(),
    }, ensure_ascii=False, indent=2) + "\n")
    (r_dir / "receipt.json").write_text(json.dumps({"status": "ok", "report_dir": str(report_dir), "html_path": str(report_dir / "report.html"), "recompute_check": recompute_check}, ensure_ascii=False, indent=2) + "\n")
    idx_p = store / "runs" / "index.json"
    idx = json.loads(idx_p.read_text()) if idx_p.exists() else {"runs": {}}
    idx["runs"][run_id] = {"kind": "research", "status": "ok", "report_dir": str(report_dir), "html_path": str(report_dir / "report.html")}
    idx_p.write_text(json.dumps(idx, ensure_ascii=False, indent=2) + "\n")

    return {
        "status": "ok",
        "run_id": run_id,
        "report_dir": str(report_dir),
        "html_path": str(report_dir / "report.html"),
        "elapsed_seconds": metrics["elapsed_seconds"],
        "computed_factors_evaluated": len(main_rows),
        "model_ic_summary": model_summary,
        "top10_factors_d2": metrics["single_factor_table"][:10],
        "recompute_check": recompute_check,
        "ap_auxiliary_status": metrics["ap_auxiliary"].get("status"),
    }


def run_apply_signal(store_dir: str | Path, report_run_id: str, date_str: str | None = None, top_n: int = 30) -> dict:
    store = Path(store_dir)
    report_dir = store / "reports" / report_run_id
    if not report_dir.exists():
        matches = sorted((store / "reports").glob(f"*-{report_run_id}"))
        assert matches, f"report run not found: {report_run_id}"
        report_dir = matches[-1]
    st = np.load(report_dir / "latest_scores_state.npz", allow_pickle=False)
    snap_date = str(st["date"][0])
    if date_str and date_str != snap_date:
        raise ValueError(f"prototype signal 仅预计算了快照内最后研究网格信号日 {snap_date}，收到 {date_str}；请用该日期或不传 --date（原型回放历史已收盘日，非实时盘中）")
    # Verify as-of signal date is not future and is a historical trading day in dev window.
    assert snap_date <= "20170428" and snap_date < "20220104"
    mu_mode = str(st["mu_mode"][0])
    inputs_idx = json.loads((store / "inputs" / "index.json").read_text())
    daily_codes = pl.read_parquet(Path(inputs_idx["path"]) / "daily.parquet", columns=["stock_code"])["stock_code"].unique().sort().to_list()
    stock_idx = st["stock_idx"]
    scores = st["scores"]
    top20_ids = [str(x) for x in st["top20_ids"]]
    order = np.argsort(-scores, kind="mergesort")[:top_n]
    cands = [{"rank": i + 1, "stock_code": daily_codes[int(stock_idx[j])], "score": float(scores[j])} for i, j in enumerate(order)]
    out_dir = store / "applications" / f"{report_run_id}-signal-{snap_date}"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = {
        "status": "ok",
        "prototype": True,
        "mode": "signal",
        "signal_date_as_of": snap_date,
        "signal_date_basis": "历史回放已收盘交易日（dev_repro 窗口内，非盘中）",
        "factor_set_id": "prototype_local_available_v1",
        "approval_status": "draft",
        "risk_model_version": RISK_MODEL_VERSION,
        "mu_mode": mu_mode,
        "score_formula": "prototype_partial_style_residual u_z(Top20) @ mu_hat；mu_hat 优先取因果最近48抽样槽联合f均值（若warmup不足则显式回退为有符号IR归一权重，见 mu_mode）",
        "top_candidates": cands,
        "not_investment_advice": True,
        "disclaimer": "原型部分风格、非LP组合权重、未含交易成本与不可成交规则；非投资建议",
    }
    (out_dir / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = [f"# PROTOTYPE 因子应用信号（历史回放 {snap_date}）", "", "> 原型草稿口径：部分风格残差，非 LP 权重，非投资建议。", "", "| 排名 | 股票代码 | 合成打分 |", "|---|---|---|"]
    lines += [f"| {c['rank']} | {c['stock_code']} | {c['score']:.4f} |" for c in cands]
    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {**out, "output_dir": str(out_dir)}
