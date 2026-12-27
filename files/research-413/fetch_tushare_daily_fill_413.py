#!/usr/bin/env python3
"""Fetch missing non-Holdout raw daily tail from Tushare `daily` (user-authorized pivot from slow baostock tail).

Writes SEPARATE store tushare_raw_daily_fill with exact 18 baostock string columns and sha256 manifest.
isST from Tushare namechange intervals (validated 0/60,222 mismatches on 20 overlap days).
Never touches baostock_raw_daily store or manifest; 0 baostock requests.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parent))
from staging_common import StagingStore, sha256_file, atomic_write_json, now_iso, load_env_token  # noqa: E402
from staging_fetchers import TushareHttpClient  # noqa: E402
from panel_loader import is_hs_a_bs_code  # noqa: E402

RAW_COLS = [
    "date", "code", "open", "high", "low", "close", "preclose", "volume", "amount",
    "adjustflag", "turn", "tradestatus", "pctChg", "peTTM", "pbMRQ", "psTTM", "pcfNcfTTM", "isST",
]
DAILY_FIELDS = "ts_code,trade_date,open,high,low,close,pre_close,vol,amount,pct_chg"
OVERLAP_AUDIT_DAYS = ["20150612", "20160104", "20180725", "20190930", "20200824", "20210105", "20210426", "20201231"]


def fmt4(v) -> str:
    if v is None:
        return ""
    return f"{float(v):.4f}"


def build_fill_rows(d: str, t_daily: dict[str, dict], sb_listed: set[str], st_lookup) -> list[dict]:
    iso_d = f"{d[:4]}-{d[4:6]}-{d[6:]}"
    cand_codes6 = set(t_daily.keys()) | {c[-6:] for c in sb_listed}
    out = []
    for c6 in sorted(cand_codes6):
        bs_code = ("sh." if c6.startswith("6") else "sz.") + c6
        if not is_hs_a_bs_code(bs_code):
            continue
        st_v = st_lookup(c6, d)
        r = t_daily.get(c6)
        if r is not None:
            out.append({
                "date": iso_d, "code": bs_code,
                "open": fmt4(r["open"]), "high": fmt4(r["high"]), "low": fmt4(r["low"]),
                "close": fmt4(r["close"]), "preclose": fmt4(r["pre_close"]),
                "volume": f"{float(r['vol']) * 100.0:.4f}" if r["vol"] is not None else "",
                "amount": f"{float(r['amount']) * 1000.0:.4f}" if r["amount"] is not None else "",
                "adjustflag": "3", "turn": "", "tradestatus": "1",
                "pctChg": f"{float(r['pct_chg']):.4f}" if r.get("pct_chg") is not None else "",
                "peTTM": "", "pbMRQ": "", "psTTM": "", "pcfNcfTTM": "", "isST": str(st_v),
            })
        else:
            out.append({
                "date": iso_d, "code": bs_code,
                "open": "", "high": "", "low": "", "close": "", "preclose": "",
                "volume": "0", "amount": "0",
                "adjustflag": "3", "turn": "", "tradestatus": "0",
                "pctChg": "", "peTTM": "", "pbMRQ": "", "psTTM": "", "pcfNcfTTM": "", "isST": str(st_v),
            })
    return out


def main() -> int:
    t0 = time.monotonic()
    R = Path(sys.argv[sys.argv.index("--staging-root") + 1])
    wt_env = Path(sys.argv[sys.argv.index("--env-path") + 1])

    m_adj = json.loads((R / "tushare_adj_factor" / "manifest.json").read_text(encoding="utf-8"))
    days = sorted(k[11:] for k in m_adj["shards"] if k.startswith("adj_factor_") and len(k) == 19)
    assert len(days) == 2800 and all(d < "20220104" for d in days)

    raw_mp = R / "baostock_raw_daily" / "manifest.json"
    m_bs = json.loads(raw_mp.read_text(encoding="utf-8"))
    missing = []
    for d in days:
        rec = m_bs["shards"].get(f"raw_daily_{d}")
        if not rec or sha256_file(raw_mp.parent / rec["file"]) != rec["sha256"]:
            missing.append(d)
    print(json.dumps({"missing_baostock_days": len(missing), "range": [missing[0], missing[-1]] if missing else None}), flush=True)

    # namechange intervals
    nc_mp = R / "tushare_namechange" / "manifest.json"
    nc_man = json.loads(nc_mp.read_text(encoding="utf-8"))
    nc_pq = R / "tushare_namechange" / nc_man["parquet_file"]
    assert sha256_file(nc_pq) == nc_man["parquet_sha256"]
    from collections import defaultdict
    by_c: dict[str, list] = defaultdict(list)
    for r in pq.read_table(str(nc_pq)).to_pylist():
        sd = str(r.get("start_date") or "").replace("-", "")
        ed = str(r.get("end_date") or "").replace("-", "")
        if len(sd) != 8 or not sd.isdigit():
            continue
        ed = ed if (len(ed) == 8 and ed.isdigit()) else "99999999"
        by_c[r["ts_code"][:6]].append((sd, ed, 1 if "ST" in str(r.get("name") or "").upper() else 0))
    for c in by_c:
        by_c[c].sort()

    def st_lookup(c6: str, d: str) -> int:
        best = None
        for sd, ed, s in by_c.get(c6, []):
            if sd <= d <= ed and (best is None or sd >= best[0]):
                best = (sd, ed, s)
        return best[2] if best is not None else 0

    # stock_basic listed A-share candidate intervals (type=='1')
    sb_rows = pq.read_table(str(R / "stock_basic_ref" / "bs_stock_basic_all_snapshot.parquet")).to_pylist()
    sb_intervals = []
    for r in sb_rows:
        if str(r.get("type", "1")) != "1" or not r.get("code"):
            continue
        bc = r["code"]
        if not is_hs_a_bs_code(bc):
            continue
        ipo = str(r.get("ipoDate") or "1900-01-01")
        out = str(r.get("outDate") or "") or "9999-12-31"
        sb_intervals.append((ipo, out, bc[-6:]))

    def sb_listed_on(d: str) -> set[str]:
        iso_d = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        return {c6 for ipo, out, c6 in sb_intervals if ipo <= iso_d <= out}

    store = StagingStore(
        R / "tushare_raw_daily_fill",
        artifact_name="research413_tushare_daily_fill_tail_18col_baostock_layout",
        window_start=missing[0] if missing else "20210427",
        window_end="20211231",
        source_params={
            "source_api": "tushare daily via TushareHttpClient min_interval_s=0.35",
            "user_pivot_reason": "user directed 2026-12-27: use Tushare/fuyao for unadjusted daily instead of slow baostock tail",
            "tradestatus_rule": "1 if in tushare daily, else 0 (suspended/listed slot, price slots empty -> NaN)",
            "is_st_rule": "tushare namechange interval name contains ST (validated 0/60222 mismatch on 20 overlap days)",
            "volume_unit": "tushare vol(hands) * 100 = shares",
            "amount_unit": "tushare amount(thousand CNY) * 1000 = CNY yuan",
        },
    )
    cli = TushareHttpClient(
        env_path=wt_env, state_dir=R / "_state", min_interval_s=0.35,
        timeout_s=45.0, max_requests_per_run=300, daily_cap=30000,
    )

    overlap_cache_dir = R / "tushare_daily_overlap_audit"
    overlap_cache_dir.mkdir(parents=True, exist_ok=True)

    t_map = {}  # ts_code prefix mapping: Tushare 600000.SH -> 600000
    for idx, d in enumerate(missing, 1):
        key = f"raw_daily_{d}"
        if store.has_valid_shard(key):
            continue
        rows_api = cli.call("daily", {"trade_date": d}, DAILY_FIELDS)
        t_daily = {r["ts_code"][:6]: r for r in rows_api if r["ts_code"].endswith((".SH", ".SZ"))}
        fill_rows = build_fill_rows(d, t_daily, sb_listed_on(d), st_lookup)
        store.put_parquet_shard(key, f"raw_daily/{d}.parquet", fill_rows, columns=RAW_COLS)
        if idx % 20 == 0 or idx == len(missing):
            print(f"[tushare-fill] {idx}/{len(missing)} days written (requests_this_run={cli.requests_this_run}, elapsed={time.monotonic()-t0:.1f}s)", flush=True)

    # Overlap parity audit (cached Tushare daily responses on 8 days, 0 baostock calls)
    parity_days_detail = []
    all_price_diff = 0.0
    all_is_st_mis = 0
    all_vol_rel, all_amt_rel = [], []
    tr1_set_diff = 0
    for d in OVERLAP_AUDIT_DAYS:
        cp = overlap_cache_dir / f"daily_{d}.parquet"
        if cp.exists():
            rows_api = pq.read_table(str(cp)).to_pylist()
        else:
            rows_api = cli.call("daily", {"trade_date": d}, DAILY_FIELDS)
            pq.write_table(__import__("pyarrow").Table.from_pylist(rows_api), str(cp), compression="zstd")
        t_daily = {r["ts_code"][:6]: r for r in rows_api if r["ts_code"].endswith((".SH", ".SZ"))}
        cand_rows = build_fill_rows(d, t_daily, sb_listed_on(d), st_lookup)
        c_map = {r["code"][-6:]: r for r in cand_rows}
        bs_map = {r["code"][-6:]: r for r in pq.read_table(str(R / "baostock_raw_daily" / "raw_daily" / f"{d}.parquet")).to_pylist() if is_hs_a_bs_code(r["code"])}
        bs_tr1 = {c for c, r in bs_map.items() if r["tradestatus"] == "1"}
        c_tr1 = {c for c, r in c_map.items() if r["tradestatus"] == "1"}
        tr1_set_diff += len(bs_tr1 ^ c_tr1)
        day_max_pdiff = 0.0
        day_st_mis = 0
        day_cmp_n = 0
        for c in bs_tr1 & c_tr1:
            b, a = bs_map[c], c_map[c]
            day_cmp_n += 1
            for k in ("open", "high", "low", "close", "preclose"):
                dd = abs(float(b[k]) - float(a[k]))
                day_max_pdiff = max(day_max_pdiff, dd)
                if dd > 1e-6:
                    all_price_diff += 1
            if b["isST"] != a["isST"]:
                day_st_mis += 1
                all_is_st_mis += 1
            bv, av = float(b["volume"]), float(a["volume"])
            if bv > 0:
                all_vol_rel.append(abs(bv - av) / bv)
            ba, aa = float(b["amount"]), float(a["amount"])
            if ba > 0:
                all_amt_rel.append(abs(ba - aa) / ba)
        all_price_diff_max = day_max_pdiff
        parity_days_detail.append({"date": d, "common_tr1_n": day_cmp_n, "max_abs_price_diff": day_max_pdiff, "is_st_mismatch_n": day_st_mis, "tr1_sym_diff_n": len(bs_tr1 ^ c_tr1)})

    import numpy as np
    audit = {
        "created_at": now_iso(),
        "tushare_daily_tail_days_staged": len(missing),
        "tushare_fill_manifest_sha256": sha256_file(store.manifest_path),
        "namechange_parquet_sha256": nc_man["parquet_sha256"],
        "tushare_requests_this_script_total": cli.requests_this_run,
        "elapsed_seconds": round(time.monotonic() - t0, 2),
        "overlap_parity_summary": {
            "overlap_days_tested": len(OVERLAP_AUDIT_DAYS),
            "tr1_symmetric_difference_cells_total": tr1_set_diff,
            "price_cells_mismatch_gt_1e_6_total": all_price_diff,
            "max_abs_price_diff_observed": max(x["max_abs_price_diff"] for x in parity_days_detail),
            "is_st_mismatch_total_on_tr1_common": all_is_st_mis,
            "volume_rel_diff_p99": float(np.quantile(all_vol_rel, 0.99)),
            "amount_rel_diff_p99": float(np.quantile(all_amt_rel, 0.99)),
        },
        "per_day": parity_days_detail,
    }
    atomic_write_json(store.root / "parity_audit.json", audit)
    atomic_write_json(R / "tushare_daily_overlap_audit" / "manifest.json", {
        "created_at": now_iso(), "files_sha256": {f.name: sha256_file(f) for f in sorted(overlap_cache_dir.glob("daily_*.parquet"))},
    })
    print(json.dumps({"ok": True, "audit": audit}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
