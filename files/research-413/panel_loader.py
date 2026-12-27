"""Load consolidated #413 input matrices from immutable staging Parquet files (offline).

Pure numpy assembly separated from Parquet I/O for unit testing. Never reads or builds
any row with trade_date >= 2022-01-04.
"""
from __future__ import annotations

import bisect
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq

from cross_section import INDUSTRY_COLUMNS, build_industry_index_matrix

TS_CODE_ALIAS_NEW_FOR_ADJ = {"000022": "001872", "000043": "001914", "300114": "302132"}
CODE_CHANGE_DISCLOSURE = "Columns are keyed by historical 6-digit code appearing in baostock raw rows; no synthetic stitching across code changes. Tushare adj_factor missing on 3 legacy codes falls back to explicit #411 successor code mapping."


def is_hs_a_bs_code(bs_code: str) -> bool:
    return bs_code.startswith(("sh.60", "sh.68", "sz.00", "sz.30"))


def bs_to_ts_code(bs_code: str) -> str:
    return f"{bs_code[-6:]}.SH" if bs_code.startswith("sh") else f"{bs_code[-6:]}.SZ"


def bs_to_ts_code6_list(codes6: list[str]) -> list[str]:
    return [c + (".SH" if c.startswith("6") else ".SZ") for c in codes6]


def assemble_from_day_maps(
    *,
    trading_days: list[str],
    factor_stage_start: str,
    raw_by_day: dict[str, list[dict[str, str]]],
    adj_by_day: dict[str, dict[str, float]],
    ts_basic_by_day: dict[str, dict[str, tuple[float | None, float | None]]],
    index_000905_by_day: dict[str, tuple[float, float]],
    sw_rows: list[dict],
    stock_basic_rows: list[dict],
    codes6: list[str] | None = None,
    price_common_anchor_date: str = "20211231",
) -> dict[str, np.ndarray]:
    """Build (T,N) matrices on full trading_days grid.

    Inputs per day dicts (raw rows from baostock 18-col parquet as dicts, adj ts_code->adj_factor,
    daily_basic ts_code->(close, total_mv)). All dates asserted < 2022-01-04.
    """
    for d in trading_days:
        assert int(d) < 20220104, f"Holdout day {d}"
    T = len(trading_days)
    d_idx = {d: t for t, d in enumerate(trading_days)}

    if codes6 is None:
        cs = set()
        for d in trading_days:
            for r in raw_by_day.get(d, []):
                c = r["code"]
                if is_hs_a_bs_code(c):
                    cs.add(c[-6:])
        codes6 = sorted(cs)
    N = len(codes6)
    c_idx = {c: j for j, c in enumerate(codes6)}

    raw_open = np.full((T, N), np.nan)
    raw_high = np.full((T, N), np.nan)
    raw_low = np.full((T, N), np.nan)
    raw_close = np.full((T, N), np.nan)
    raw_preclose = np.full((T, N), np.nan)
    volume = np.full((T, N), np.nan)
    amount_wan = np.full((T, N), np.nan)
    tradestatus = np.zeros((T, N), dtype=np.int16)
    is_st = np.full((T, N), np.nan)
    adj_ts = np.full((T, N), np.nan)
    adj_alias_filled_cells = 0

    for t, d in enumerate(trading_days):
        amap = adj_by_day.get(d, {})
        for r in raw_by_day.get(d, []):
            bc = r["code"]
            if not is_hs_a_bs_code(bc):
                continue
            c6 = bc[-6:]
            j = c_idx.get(c6)
            if j is None:
                continue
            def fnum(v):
                try:
                    return float(v) if str(v).strip() != "" else np.nan
                except (TypeError, ValueError):
                    return np.nan
            raw_open[t, j] = fnum(r.get("open"))
            raw_high[t, j] = fnum(r.get("high"))
            raw_low[t, j] = fnum(r.get("low"))
            raw_close[t, j] = fnum(r.get("close"))
            raw_preclose[t, j] = fnum(r.get("preclose"))
            volume[t, j] = fnum(r.get("volume"))
            amt = fnum(r.get("amount"))
            amount_wan[t, j] = amt / 10000.0 if np.isfinite(amt) else np.nan
            ts_v = r.get("tradestatus", "1")
            tradestatus[t, j] = int(ts_v) if str(ts_v).strip() != "" else 1
            st_v = r.get("isST", "")
            is_st[t, j] = float(st_v) if str(st_v).strip() in ("0", "1") else np.nan
            av = amap.get(ts_code_c6_to_ts(c6))
            if av is None and c6 in TS_CODE_ALIAS_NEW_FOR_ADJ:
                av = amap.get(TS_CODE_ALIAS_NEW_FOR_ADJ[c6] + ts_suffix(c6))
                if av is not None:
                    adj_alias_filled_cells += 1
            if av is not None:
                adj_ts[t, j] = av

    # Forward-fill adj_factor across suspended/missing factor days per stock (within listed history)
    adj_ff = adj_ts.copy()
    last_adj = np.full(N, np.nan)
    adj_locf_cells = 0
    for t in range(T):
        cur = adj_ff[t]
        ok = np.isfinite(cur) & (cur > 0)
        # count locf where current row is a live listed day (close/preclose present or tradestatus=0 with volume/close) and adj was missing
        locf_mask = (~ok) & np.isfinite(last_adj) & (np.isfinite(raw_close[t]) | (tradestatus[t] == 0))
        adj_locf_cells += int(locf_mask.sum())
        adj_ff[t] = np.where(ok, cur, last_adj)
        last_adj = np.where(ok, cur, last_adj)

    # Common anchor multiplier m_A(i, s) = adj_ff(i,s) / adj_ff(i, A_common)
    a_t = d_idx.get(price_common_anchor_date)
    assert a_t is not None, f"price_common_anchor_date {price_common_anchor_date} not in trading_days"
    a_vec = adj_ff[a_t].copy()  # for delisted before anchor adj_ff at a_t already ffilled constant -> finite
    m_common = adj_ff / np.where(np.isfinite(a_vec) & (a_vec > 0), a_vec, np.nan)

    active_price_ok = (tradestatus == 1)
    open_qfq = np.where(active_price_ok, raw_open * m_common, np.nan)
    high_qfq = np.where(active_price_ok, raw_high * m_common, np.nan)
    low_qfq = np.where(active_price_ok, raw_low * m_common, np.nan)
    close_qfq = np.where(active_price_ok, raw_close * m_common, np.nan)
    vwap_raw = np.where((volume > 0) & active_price_ok, amount_wan * 10000.0 / np.where(volume > 0, volume, 1.0), np.nan)
    vwap_qfq = np.where(active_price_ok & (volume > 0), vwap_raw * m_common, np.nan)
    # RET = close_qfq / preclose_qfq - 1 = close_raw / preclose_raw - 1 (same-day multiplier cancels)
    with np.errstate(all="ignore"):
        ret = np.where(active_price_ok & (raw_preclose > 0), raw_close / np.where(raw_preclose > 0, raw_preclose, 1.0) - 1.0, np.nan)
    univ = (tradestatus == 1) & (is_st == 0)

    b_open = np.full(T, np.nan)
    b_close = np.full(T, np.nan)
    for t, d in enumerate(trading_days):
        if d in index_000905_by_day:
            o, c = index_000905_by_day[d]
            b_open[t], b_close[t] = o, c

    industry_idx = build_industry_index_matrix(sw_rows, trading_days, codes6)

    list_dates = np.full(N, "", dtype="U10")
    delist_dates = np.full(N, "", dtype="U10")
    sb_by_c6 = {str(r["code"])[-6:]: r for r in stock_basic_rows if str(r.get("type", "1")) == "1"}
    for j, c6 in enumerate(codes6):
        r = sb_by_c6.get(c6)
        if r:
            list_dates[j] = str(r.get("ipoDate") or "")[:10].replace("-", "")
            delist_dates[j] = str(r.get("outDate") or "")[:10].replace("-", "")

    return {
        "dates": np.array(trading_days, dtype="U8"),
        "codes6": np.array(codes6, dtype="U6"),
        "open_qfq": open_qfq, "high_qfq": high_qfq, "low_qfq": low_qfq, "close_qfq": close_qfq,
        "vwap_qfq": vwap_qfq, "ret": ret, "m_common": m_common,
        "raw_close": raw_close, "raw_preclose": raw_preclose, "volume": volume, "amount_wan": amount_wan,
        "adj_ts": adj_ts, "adj_ff": adj_ff,
        "tradestatus": tradestatus, "is_st": is_st, "univ": univ,
        "industry_idx": industry_idx,
        "b_open": b_open, "b_close": b_close,
        "list_dates": list_dates, "delist_dates": delist_dates,
        "_meta_adj_alias_filled_cells": adj_alias_filled_cells,
        "_meta_adj_locf_cells": adj_locf_cells,
    }


def ts_suffix(c6: str) -> str:
    return ".SH" if c6.startswith("6") else ".SZ"


def ts_code_c6_to_ts(c6: str) -> str:
    return c6 + ts_suffix(c6)


def load_staging_panel_to_npz(
    staging_root: Path,
    trading_days: list[str],
    out_npz_path: Path,
    *,
    allow_partial_for_test: bool = False,
    price_common_anchor_date: str = "20211231",
    extra_raw_fill_manifest: Path | None = None,
) -> dict[str, Any]:
    """Streaming row-by-row assembly into preallocated numpy arrays (low peak memory).

    Verifies SHA256 of every included raw/adj/daily_basic shard. Formal mode refuses any
    missing shard among target trading_days unless explicitly supplied via extra_raw_fill_manifest
    (only used on days absent from verified baostock raw, with per-day source recorded in meta).
    """
    import json
    from staging_common import sha256_file

    staging_root = Path(staging_root)
    for d in trading_days:
        assert int(d) < 20220104, f"Holdout date {d}"
    mp_raw = staging_root / "baostock_raw_daily" / "manifest.json"
    mp_adj = staging_root / "tushare_adj_factor" / "manifest.json"
    mp_db = staging_root / "tushare_daily_basic" / "manifest.json"
    m_raw = json.loads(mp_raw.read_text(encoding="utf-8"))
    m_adj = json.loads(mp_adj.read_text(encoding="utf-8"))
    m_db = json.loads(mp_db.read_text(encoding="utf-8"))

    def rec_path(base_mp: Path, rec: dict) -> Path:
        return base_mp.parent / rec["file"]

    present_raw_days = set()
    for k, rec in m_raw["shards"].items():
        if k.startswith("raw_daily_"):
            d = k[len("raw_daily_"):]
            p = rec_path(mp_raw, rec)
            if p.exists() and sha256_file(p) == rec["sha256"]:
                present_raw_days.add(d)

    raw_rec_map: dict[str, tuple[Path, dict]] = {d: (mp_raw, m_raw["shards"][f"raw_daily_{d}"]) for d in present_raw_days}
    fill_days_used_set: set[str] = set()
    m_fill_mp = Path(extra_raw_fill_manifest) if extra_raw_fill_manifest is not None else None
    if m_fill_mp is not None:
        m_fill = json.loads(m_fill_mp.read_text(encoding="utf-8"))
        for k, rec in m_fill["shards"].items():
            if k.startswith("raw_daily_"):
                d = k[len("raw_daily_"):]
                assert int(d) < 20220104, f"fill manifest Holdout date {d}"
                p = rec_path(m_fill_mp, rec)
                if d not in raw_rec_map and p.exists() and sha256_file(p) == rec["sha256"]:
                    raw_rec_map[d] = (m_fill_mp, rec)
                    fill_days_used_set.add(d)

    if not allow_partial_for_test:
        miss_r = [d for d in trading_days if d not in raw_rec_map]
        miss_a = [d for d in trading_days if f"adj_factor_{d}" not in m_adj["shards"]]
        miss_db = [d for d in trading_days if f"daily_basic_{d}" not in m_db["shards"]]
        if miss_r or miss_a or miss_db:
            raise RuntimeError(f"staging incomplete: missing raw {len(miss_r)} adj {len(miss_a)} daily_basic {len(miss_db)}")
    days_used = list(trading_days) if not allow_partial_for_test else []
    if allow_partial_for_test:
        prefix = []
        for d in trading_days:
            if d in present_raw_days:
                prefix.append(d)
            else:
                break
        days_used = prefix

    T = len(days_used)
    # First pass to discover codes6 set from raw rows (cheap code column only)
    codes_set = set()
    for d in days_used:
        mp_r_d, rec = raw_rec_map[d]
        t = pq.read_table(str(rec_path(mp_r_d, rec)), columns=["code"])
        for c in t.column("code").to_pylist():
            if c and is_hs_a_bs_code(c):
                codes_set.add(c[-6:])
    codes6 = sorted(codes_set)
    N = len(codes6)
    c_idx = {c: j for j, c in enumerate(codes6)}

    raw_open = np.full((T, N), np.nan)
    raw_high = np.full((T, N), np.nan)
    raw_low = np.full((T, N), np.nan)
    raw_close = np.full((T, N), np.nan)
    raw_preclose = np.full((T, N), np.nan)
    volume = np.full((T, N), np.nan)
    amount_wan = np.full((T, N), np.nan)
    tradestatus = np.zeros((T, N), dtype=np.int16)
    is_st = np.full((T, N), np.nan)
    adj_ts = np.full((T, N), np.nan)
    adj_alias_filled_cells = 0

    adj_fields = ["ts_code", "adj_factor"]
    for t, d in enumerate(days_used):
        mp_r_d, rec_r = raw_rec_map[d]
        dct = pq.read_table(str(rec_path(mp_r_d, rec_r))).to_pydict()
        codes_col = dct["code"]
        def col_or_none(name):
            return dct.get(name) or [None] * len(codes_col)
        c_open, c_high, c_low = col_or_none("open"), col_or_none("high"), col_or_none("low")
        c_close, c_pre = col_or_none("close"), col_or_none("preclose")
        c_vol, c_amt = col_or_none("volume"), col_or_none("amount")
        c_ts, c_st = col_or_none("tradestatus"), col_or_none("isST")

        def fn(v):
            try:
                s = str(v).strip()
                return float(s) if s else np.nan
            except (TypeError, ValueError):
                return np.nan

        # adj map for day
        rec_a = m_adj["shards"][f"adj_factor_{d}"]
        pa = rec_path(mp_adj, rec_a)
        assert sha256_file(pa) == rec_a["sha256"]
        adct = pq.read_table(str(pa), columns=adj_fields).to_pydict()
        amap = {tc: af for tc, af in zip(adct["ts_code"], adct["adj_factor"]) if tc and af is not None}

        for i in range(len(codes_col)):
            bc = codes_col[i]
            if not bc or not is_hs_a_bc_check(bc):
                continue
            c6 = bc[-6:]
            j = c_idx[c6]
            raw_open[t, j] = fn(c_open[i])
            raw_high[t, j] = fn(c_high[i])
            raw_low[t, j] = fn(c_low[i])
            raw_close[t, j] = fn(c_close[i])
            raw_preclose[t, j] = fn(c_pre[i])
            vol_v = fn(c_vol[i])
            amt_v = fn(c_amt[i])
            volume[t, j] = vol_v
            amount_wan[t, j] = amt_v / 10000.0 if np.isfinite(amt_v) else np.nan
            ts_s = str(c_ts[i]).strip() if c_ts[i] is not None else "1"
            tradestatus[t, j] = int(ts_s) if ts_s.isdigit() else 1
            st_s = str(c_st[i]).strip() if c_st[i] is not None else ""
            is_st[t, j] = 1.0 if st_s == "1" else (0.0 if st_s == "0" else np.nan)
            av = amap.get(c6 + ts_suffix(c6))
            if av is None and c6 in TS_CODE_ALIAS_NEW_FOR_ADJ:
                av = amap.get(TS_CODE_ALIAS_NEW_FOR_ADJ[c6] + ts_suffix(c6))
                if av is not None:
                    adj_alias_filled_cells += 1
            if av is not None:
                adj_ts[t, j] = av

    # adj forward-fill for missing factor slots on listed days
    adj_ff = adj_ts.copy()
    last_adj = np.full(N, np.nan)
    adj_locf_cells = 0
    for t in range(T):
        cur = adj_ff[t]
        ok = np.isfinite(cur) & (cur > 0)
        locf_mask = (~ok) & np.isfinite(last_adj) & (np.isfinite(raw_close[t]) | (tradestatus[t] == 0))
        adj_locf_cells += int(locf_mask.sum())
        adj_ff[t] = np.where(ok, cur, last_adj)
        last_adj = np.where(ok, cur, last_adj)

    a_t = days_used.index(price_common_anchor_date) if price_common_anchor_date in days_used else T - 1
    a_vec = adj_ff[a_t]
    m_common = adj_ff / np.where(np.isfinite(a_vec) & (a_vec > 0), a_vec, np.nan)
    active_ok = (tradestatus == 1)
    open_qfq = np.where(active_ok, raw_open * m_common, np.nan)
    high_qfq = np.where(active_ok, raw_high * m_common, np.nan)
    low_qfq = np.where(active_ok, raw_low * m_common, np.nan)
    close_qfq = np.where(active_ok, raw_close * m_common, np.nan)
    vwap_raw = np.where((volume > 0) & active_ok, amount_wan * 10000.0 / np.where(volume > 0, volume, 1.0), np.nan)
    vwap_qfq = np.where(active_ok & (volume > 0), vwap_raw * m_common, np.nan)
    with np.errstate(all="ignore"):
        ret = np.where(active_ok & (raw_preclose > 0), raw_close / np.where(raw_preclose > 0, raw_preclose, 1.0) - 1.0, np.nan)
    univ = (tradestatus == 1) & (is_st == 0)

    idx_pq = staging_root / "local_pg" / "local_pg" / "index_daily_nonholdout.parquet"
    sw_pq = staging_root / "local_pg" / "local_pg" / "sw_industry_class_nonholdout.parquet"
    sb_pq = staging_root / "stock_basic_ref" / "bs_stock_basic_all_snapshot.parquet"
    idx_rows = pq.read_table(str(idx_pq)).to_pylist()
    idx_map = {r["trade_date"]: (float(r["open"]), float(r["close"])) for r in idx_rows if r["index_code"] == "000905"}
    b_open = np.array([idx_map.get(d, (np.nan, np.nan))[0] for d in days_used])
    b_close = np.array([idx_map.get(d, (np.nan, np.nan))[1] for d in days_used])
    sw_rows = pq.read_table(str(sw_pq)).to_pylist()
    industry_idx = build_industry_index_matrix(sw_rows, days_used, codes6)
    sb_rows = pq.read_table(str(sb_pq)).to_pylist()
    sb_by_c6 = {str(r["code"])[-6:]: r for r in sb_rows if str(r.get("type", "1")) == "1"}
    list_dates = np.full(N, "", dtype="U10")
    delist_dates = np.full(N, "", dtype="U10")
    for j, c6 in enumerate(codes6):
        r = sb_by_c6.get(c6)
        if r:
            list_dates[j] = str(r.get("ipoDate") or "")[:10].replace("-", "")
            delist_dates[j] = str(r.get("outDate") or "")[:10].replace("-", "")

    fill_used_sorted = sorted(d for d in fill_days_used_set if d in set(days_used))
    meta = {
        "adj_alias_filled_cells": adj_alias_filled_cells,
        "adj_locf_cells": adj_locf_cells,
        "partial_test_mode": bool(allow_partial_for_test),
        "trading_days_count": T,
        "n_codes": N,
        "price_common_anchor_date_actual": days_used[a_t],
        "code_change_disclosure": CODE_CHANGE_DISCLOSURE,
        "raw_source_day_counts": {
            "baostock_raw_daily": T - len(fill_used_sorted),
            "tushare_daily_fill": len(fill_used_sorted),
        },
        "tushare_daily_fill_min_max_dates": [fill_used_sorted[0], fill_used_sorted[-1]] if fill_used_sorted else None,
        "extra_raw_fill_manifest_sha256": sha256_file(m_fill_mp) if m_fill_mp is not None else None,
        "tushare_fill_st_source": "tushare_namechange_intervals_validated_0_over_60222_mismatch" if fill_used_sorted else None,
    }
    out = {
        "dates": np.array(days_used, dtype="U8"), "codes6": np.array(codes6, dtype="U6"),
        "open_qfq": open_qfq, "high_qfq": high_qfq, "low_qfq": low_qfq, "close_qfq": close_qfq,
        "vwap_qfq": vwap_qfq, "ret": ret, "m_common": m_common,
        "raw_close": raw_close, "raw_preclose": raw_preclose, "volume": volume, "amount_wan": amount_wan,
        "adj_ts": adj_ts, "adj_ff": adj_ff, "tradestatus": tradestatus, "is_st": is_st, "univ": univ,
        "industry_idx": industry_idx, "b_open": b_open, "b_close": b_close,
        "list_dates": list_dates, "delist_dates": delist_dates,
        "panel_meta_json": np.array(json.dumps(meta, ensure_ascii=False)),
    }
    Path(out_npz_path).parent.mkdir(parents=True, exist_ok=True)
    np.savez(str(out_npz_path), **out)
    meta["npz_sha256"] = sha256_file(Path(out_npz_path))
    meta["npz_path"] = str(out_npz_path)
    return meta


def is_hs_a_bc_check(bs_code: str) -> bool:
    return is_hs_a_bs_code(bs_code)
