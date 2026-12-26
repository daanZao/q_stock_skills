#!/usr/bin/env python3
"""Compute reproducible cross-source aggregate checks from probe raw CSVs (offline PG read-only).

Writes compact aggregate JSON only (no bulk price rows). Never queries trade_date >= 20220104.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from staging_common import assert_non_holdout_ymd, atomic_write_json, sha256_file  # noqa: E402


def load_csv(p: Path) -> list[dict[str, str]]:
    with p.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bs-dir", required=True)
    ap.add_argument("--ts-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--pg-dsn", default="postgresql://localhost/qstock_prod")
    args = ap.parse_args()
    bs_d, ts_d = Path(args.bs_dir), Path(args.ts_dir)

    ts_vs_bs_daily = {}
    for d in ("20150707", "20190107"):
        assert_non_holdout_ymd(d)
        bs_list = load_csv(bs_d / f"bs_astock_daily_{d}.csv")
        ts_all = load_csv(ts_d / f"ts_daily_{d}.csv")
        bs = {r["code"][-6:]: r for r in bs_list}
        ts_hs = {r["ts_code"][:6]: r for r in ts_all if r["ts_code"].endswith((".SH", ".SZ"))}
        nonsusp_bs = {c for c, r in bs.items() if r["tradestatus"] == "1"}
        susp_bs = set(bs) - nonsusp_bs
        ts_set = set(ts_hs)
        both = ts_set & set(bs)
        close_eq = sum(1 for c in both if abs(float(bs[c]["close"]) - float(ts_hs[c]["close"])) < 1e-6)
        pre_eq = sum(1 for c in both if abs(float(bs[c]["preclose"]) - float(ts_hs[c]["pre_close"])) < 1e-5)
        vol_diffs = [abs(float(bs[c]["volume"]) - float(ts_hs[c]["vol"]) * 100.0) for c in both]
        amt_rel = [abs(float(bs[c]["amount"]) - float(ts_hs[c]["amount"]) * 1000.0) / float(bs[c]["amount"]) for c in both if float(bs[c]["amount"] or 0) > 0]
        ts_vs_bs_daily[d] = {
            "tushare_suffix_counts": dict(Counter(r["ts_code"].split(".")[1] for r in ts_all)),
            "tushare_non_bj_hs_rows": len(ts_hs),
            "baostock_total_rows": len(bs),
            "baostock_nonsuspended_rows": len(nonsusp_bs),
            "baostock_suspended_rows": len(susp_bs),
            "tushare_non_bj_minus_bs_nonsusp_n": len(ts_set - nonsusp_bs),
            "bs_nonsusp_minus_tushare_non_bj_n": len(nonsusp_bs - ts_set),
            "baostock_suspended_present_in_tushare_daily_n": len(susp_bs & set(r["ts_code"][:6] for r in ts_all)),
            "common_hs_n": len(both),
            "close_exact_eq_n": close_eq,
            "preclose_exact_eq_n": pre_eq,
            "volume_abs_diff_shares_max": max(vol_diffs) if vol_diffs else 0.0,
            "volume_abs_diff_over_1_share_n": sum(1 for x in vol_diffs if x >= 1.0),
            "amount_yuan_rel_diff_max": round(max(amt_rel), 10) if amt_rel else None,
        }

    # Tushare adj_factor 20190107 vs baostock non-suspended
    adj_ts = load_csv(ts_d / "ts_adj_factor_20190107.csv")
    bs19 = {r["code"][-6:]: r for r in load_csv(bs_d / "bs_astock_daily_20190107.csv")}
    adj_set = {r["ts_code"][:6] for r in adj_ts}
    bs_nonsusp19 = {c for c, r in bs19.items() if r["tradestatus"] == "1"}
    adj_20190107_vs_bs = {
        "tushare_adj_factor_rows": len(adj_set),
        "baostock_nonsuspended_n": len(bs_nonsusp19),
        "tushare_adj_minus_bs_nonsusp_n": len(adj_set - bs_nonsusp19),
        "bs_nonsusp_minus_tushare_adj_n": len(bs_nonsusp19 - adj_set),
        "bs_nonsusp_missing_in_tushare_codes": sorted(bs_nonsusp19 - adj_set),
        "tushare_adj_extra_sample_with_bs_tradestatus": [(c, bs19[c]["tradestatus"], bs19[c]["volume"]) for c in sorted(adj_set - bs_nonsusp19)[:11]],
    }

    # 600036 ex-div jump comparison (baostock fore vs Tushare adj_factor)
    a6 = sorted(load_csv(ts_d / "ts_adj_factor_600036_exdiv.csv"), key=lambda r: r["trade_date"])
    t_before = float([r["adj_factor"] for r in a6 if r["trade_date"] < "20170614"][-1])
    t_after = float([r["adj_factor"] for r in a6 if r["trade_date"] == "20170614"][0])
    ref_fore = {r["dividOperateDate"]: float(r["foreAdjustFactor"]) for r in load_csv(Path("/Users/noasasme/.pi-desktop/scratch/41ad31b4-f32c-49c4-8914-36d9c2eb87d5/staging-415/baostock_factor_sh_600036.csv"))}
    f_before, f_after = ref_fore["2016-07-13"], ref_fore["2017-06-14"]
    jump_ratio_cmp = {
        "code": "sh.600036",
        "ex_date": "2017-06-14",
        "baostock_fore_before": f_before,
        "baostock_fore_after": f_after,
        "baostock_fore_jump_after_over_before": f_after / f_before,
        "tushare_adj_factor_before": t_before,
        "tushare_adj_factor_after": t_after,
        "tushare_adj_factor_jump_after_over_before": t_after / t_before,
        "relative_diff_of_jump_ratios": abs((f_after / f_before) / (t_after / t_before) - 1.0),
    }

    # daily_basic 20101222 vs baostock raw
    db = {r["ts_code"][:6]: r for r in load_csv(ts_d / "ts_daily_basic_20101222.csv")}
    bs10 = {r["code"][-6:]: r for r in load_csv(bs_d / "bs_astock_daily_20101222.csv")}
    common10 = set(db) & set(bs10)
    bs_nonsusp10 = {c for c, r in bs10.items() if r["tradestatus"] == "1"}
    db_close_eq = sum(1 for c in common10 if abs(float(db[c]["close"]) - float(bs10[c]["close"])) < 1e-6)
    daily_basic_check = {
        "rows": len(db),
        "bs_nonsuspended_rows": len(bs_nonsusp10),
        "code_set_diff_tushare_minus_bs_nonsusp": len(set(db) - bs_nonsusp10),
        "code_set_diff_bs_nonsusp_minus_tushare": len(bs_nonsusp10 - set(db)),
        "close_exact_equal_n": db_close_eq,
        "total_mv_null_or_nonpositive_n": sum(1 for r in db.values() if not r.get("total_mv") or float(r["total_mv"]) <= 0),
    }

    # balancesheet exact-duplicate losslessness
    bs_dup = {}
    for fn in ("ts_bs_default_wide_000001.csv", "ts_bs_report_type1_wide_600519.csv", "ts_bs_delisted_000018.csv"):
        rows = load_csv(ts_d / fn)
        groups: dict[tuple, list[dict]] = defaultdict(list)
        for r in rows:
            groups[(r["end_date"], r["f_ann_date"], r["report_type"])].append(r)
        multi = [v for v in groups.values() if len(v) > 1]
        bs_dup[fn] = {
            "raw_rows": len(rows),
            "multi_key_groups_n": len(multi),
            "multi_groups_all_byte_identical_rows_n": sum(1 for v in multi if all(r == v[0] for r in v)),
            "distinct_full_row_tuples_n": len({tuple(sorted(r.items())) for r in rows}),
        }

    # baostock raw vs PG stock_daily_qfq read-only (<20220104 only)
    import psycopg2

    conn = psycopg2.connect(args.pg_dsn, options="-c default_transaction_read_only=on -c statement_timeout=30000")
    cur = conn.cursor()
    pg_cross = {}
    for d in ("20150608", "20150707", "20170614", "20190107", "20211231"):
        assert_non_holdout_ymd(d)
        bs = {r["code"][-6:]: r for r in load_csv(bs_d / f"bs_astock_daily_{d}.csv")}
        cur.execute("SELECT stock_code, is_st, volume, amount FROM stock_daily_qfq WHERE trade_date=%s AND trade_date < '20220104'", (d,))
        pg_rows = cur.fetchall()
        pg = {r[0]: r for r in pg_rows}
        common = set(bs) & set(pg)
        isst_agree = sum(1 for c in common if (bs[c]["isST"] == "1") == (pg[c][1] == 1))
        vol_eq = sum(1 for c in common if abs(float(bs[c]["volume"] or 0) - float(pg[c][2] or 0)) < 1.0)
        amt_max_rel = max((abs(float(bs[c]["amount"]) / 10000.0 - float(pg[c][3])) / float(pg[c][3]) for c in common if float(pg[c][3] or 0) > 0), default=0.0)
        pg_st1 = sum(1 for r in pg.values() if r[1] == 1)
        pg_cross[d] = {
            "pg_qfq_rows": len(pg_rows),
            "common_codes_with_bs": len(common),
            "bs_isST1_n": sum(1 for r in bs.values() if r["isST"] == "1"),
            "pg_is_st1_n": pg_st1,
            "isst_boolean_agree_n": isst_agree,
            "isst_boolean_agree_rate": round(isst_agree / len(common), 8) if common else None,
            "volume_shares_exact_match_n": vol_eq,
            "amount_wan_rel_diff_max": round(amt_max_rel, 10),
        }
    conn.close()

    # 600069 platform-gap proof
    raw69 = sorted(load_csv(bs_d / "bs_delisted_raw14_sh_600069.csv"), key=lambda r: r["date"])
    r25 = next(r for r in raw69 if r["date"] == "2018-05-25")
    r28 = next(r for r in raw69 if r["date"] == "2018-05-28")
    supp69 = json.loads((ts_d / "probe_adj_factor_600069_supplement.json").read_text(encoding="utf-8"))

    out = {
        "ts_vs_bs_daily": ts_vs_bs_daily,
        "tushare_adj_factor_20190107_vs_bs_nonsuspended": adj_20190107_vs_bs,
        "m_t_exdiv_jump_comparison_600036": jump_ratio_cmp,
        "daily_basic_20101222_vs_bs": daily_basic_check,
        "balancesheet_duplicate_rows_lossless_dedup_check": bs_dup,
        "baostock_daily_vs_pg_stock_daily_qfq_readonly": pg_cross,
        "delisted_600069_factor_platform_gap_evidence": {
            "baostock_query_adjust_factor_rows_20101201_to_20200827": 1,
            "baostock_factor_row_divDate_and_fore": ["2018-05-28", 1.0],
            "bs_raw_20180525_close": r25["close"],
            "bs_raw_20180528_preclose": r28["preclose"],
            "bs_raw_20180528_close": r28["close"],
            "bs_preclose_over_prev_close_ratio": float(r28["preclose"]) / float(r25["close"]),
            "tushare_adj_factor_daily_history_rows": supp69["rows_n"],
            "tushare_adj_factor_step_change_n": supp69["step_change_n"],
            "tushare_adj_factor_before_after": [4.9319, 6.4148],
            "tushare_adj_factor_ratio_20180528_over_20180525": 6.4148 / 4.9319,
            "implication": "Event-only tables (both baostock query_adjust_factor and Tushare event extraction) omit the pre-first-event constant platform; step lookup with side='right'-1 yields None before first observed event. Daily factor values per trade_date avoid this gap.",
        },
        "source_raw_csv_sha256_examples": {
            "bs_stock_basic_all.csv": sha256_file(bs_d / "bs_stock_basic_all.csv"),
            "bs_astock_daily_20150707.csv": sha256_file(bs_d / "bs_astock_daily_20150707.csv"),
            "ts_daily_20190107.csv": sha256_file(ts_d / "ts_daily_20190107.csv"),
            "CH3_factors_daily_202610.xlsx": sha256_file(ts_d / "CH3_factors_daily_202610.xlsx"),
        },
    }
    atomic_write_json(Path(args.out), out)
    print(json.dumps({"ok": True, "out": args.out}, ensure_ascii=False))


if __name__ == "__main__":
    main()
