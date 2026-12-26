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
) -> dict[str, Any]:
    """Read immutable staging Parquet files and write consolidated .npz for fast analysis.

    Hard requirement (unless explicit test flag): every target trading day has a valid SHA256
    shard in baostock raw manifest, Tushare adj_factor manifest and daily_basic manifest.
    """
    import json
    from staging_common import sha256_file

    staging_root = Path(staging_root)
    sub_specs = {
        "raw": (staging_root / "baostock_raw_daily" / "manifest.json", "raw_daily/"),
        "adj": (staging_root / "tushare_adj_factor" / "manifest.json", "adj_factor/"),
        "db": (staging_root / "tushare_daily_basic" / "manifest.json", "daily_basic/"),
    }
    mans = {}
    for key, (mp, _) in sub_specs.items():
        m = json.loads(mp.read_text(encoding="utf-8"))
        mans[key] = m

    missing_days = {"raw": [], "adj": [], "db": []}
    for d in trading_days:
        for key in ("raw", "adj", "db"):
            m = mans[key]
            k = (f"raw_daily_{d}" if key == "raw" else f"{key}_{d}")
            rec = m["shards"].get(k)
            if not rec:
                missing_days[key].append(d)
            else:
                p = staging_root / (sub_specs[key][0].parent / rec["file"])
                if not p.exists() or sha256_file(p) != rec["sha256"]:
                    raise RuntimeError(f"staging shard hash verification failed: {key} {d} ({p})")
    if not allow_partial_for_test and any(missing_days.values()):
        raise RuntimeError(f"staging incomplete for full run: missing counts { {k: len(v) for k, v in missing_days.items()} }")

    days_present = [d for d in trading_days if not (d in missing_days["raw"])] if allow_partial_for_test else list(trading_days)
    raw_by_day: dict[str, list[dict[str, str]]] = {}
    adj_by_day: dict[str, dict[str, float]] = {}
    ts_basic_by_day: dict[str, dict[str, tuple[float | None, float | None]]] = {}

    for d in trading_days:
        rdir = sub_specs["raw"][0].parent / mans["raw"]["shards"][f"raw_daily_{d}"]["file"] if f"raw_daily_{d}" in mans["raw"]["shards"] else None
        if rdir is not None and Path(rdir).exists() and (d in days_present or not allow_partial_for_test):
            tbl = pq.read_table(str(rdir)).to_pylist()
            raw_by_day[d] = tbl
        adir = sub_specs["adj"][0].parent / mans["adj"]["shards"][f"adj_factor_{d}"]["file"] if f"adj_factor_{d}" in mans["adj"]["shards"] else None
        if adir is not None and Path(adir).exists():
            t = pq.read_table(str(adir)).to_pylist()
            amap = {r["ts_code"]: float(r["adj_factor"]) for r in t if r.get("adj_factor") is not None}
            adj_by_day[d] = amap
        ddir = sub_specs["db"][0].parent / mans["db"]["shards"][f"daily_basic_{d}"]["file"] if f"daily_basic_{d}" in mans["db"]["shards"] else None
        if ddir is not None and Path(ddir).exists():
            t = pq.read_table(str(ddir), columns=["ts_code", "close", "total_mv"]).to_pylist()
            ts_basic_by_day[d] = {r["ts_code"]: (float(r["close"]) if r["close"] is not None else None, float(r["total_mv"]) if r["total_mv"] is not None else None) for r in t}

    # Local PG index_000905 and SW and stock_basic from staging
    idx_pq = staging_root / "local_pg" / "local_pg" / "index_daily_nonholdout.parquet"
    sw_pq = staging_root / "local_pg" / "local_pg" / "sw_industry_class_nonholdout.parquet"
    sb_pq = staging_root / "stock_basic_ref" / "bs_stock_basic_all_snapshot.parquet"
    idx_rows = pq.read_table(str(idx_pq)).to_pylist()
    index_000905_by_day = {r["trade_date"]: (float(r["open"]), float(r["close"])) for r in idx_rows if r["index_code"] == "000905"}
    sw_rows = pq.read_table(str(sw_pq)).to_pylist()
    sb_rows = pq.read_table(str(sb_pq)).to_pylist()

    out = assemble_from_day_maps(
        trading_days=trading_days,
        factor_stage_start="20101222",
        raw_by_day=raw_by_day,
        adj_by_day=adj_by_day,
        ts_basic_by_day=ts_basic_by_day,
        index_000905_by_day=index_000905_by_day,
        sw_rows=sw_rows,
        stock_basic_rows=sb_rows,
        price_common_anchor_date=price_common_anchor_date,
    )
    meta = {
        "adj_alias_filled_cells": int(out.pop("_meta_adj_alias_filled_cells")),
        "adj_locf_cells": int(out.pop("_meta_adj_locf_cells")),
        "missing_days_counts_if_test": {k: len(v) for k, v in missing_days.items()},
        "price_common_anchor_date": price_common_anchor_date,
        "partial_test_mode": bool(allow_partial_for_test),
        "code_change_disclosure": CODE_CHANGE_DISCLOSURE,
    }
    out["panel_meta_json"] = np.array(json.dumps(meta, ensure_ascii=False))
    Path(out_npz_path).parent.mkdir(parents=True, exist_ok=True)
    np.savez(str(out_npz_path), **out)
    meta["npz_sha256"] = sha256_file(Path(out_npz_path))
    meta["npz_path"] = str(out_npz_path)
    return meta
