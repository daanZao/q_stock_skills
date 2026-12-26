#!/usr/bin/env python3
"""Issue #415 offline computation of m_t / VWAP caliber / 36-factor comparisons.

PURE OFFLINE: never imports baostock, never connects to PG, never touches dates >= 2022-01-04.
Reads only:
- staging CSVs produced by fetch_baostock.py (1 authorized small lease) and read-only psql COPYs
- files/research-415/alpha191_errata_decision.json (#402 frozen formulas, gtja191_v1)
- files/research-415/engine/ (throwaway AST parser + ops_v1 matrix evaluator from #454)

Reproducibility:
- First run writes files/research-415/manifest.json (SHA256 of every input file).
- Subsequent / offline `--from-cache` runs verify SHA256 against manifest.json and regenerate
  byte-identical results.json (all timestamps in results come from the lease receipt, floats rounded).
"""
from __future__ import annotations

import argparse
import collections
import csv
import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np

EXPECTED_FORMULA_SET_HASH = "sha256:9c7ff72b8d09c61914092e32750ae2f732138dbcc35fbf0cd5519a8b9eae9682"
DECISION_COMMIT = "1e8eb25af7d09321bed2c12060ca9bcab53fad3e"
ENGINE_COMMIT = "d9d216a5e91dcac64840610935a28ad9f56017ef"
HOLDOUT_START_YMD = "20220104"
EVAL_START_YMD = "20141201"
EVAL_END_YMD = "20181231"
PANEL_START_YMD = "20130104"  # warmup only (>= 470 trading days before 2014-12-01; max window 230+5)
LOCAL_QFQ_ANCHOR = "20261201"  # stock_daily_qfq.qfq_anchor_date verified in DB

CLASS_THRESHOLDS = {
    "diagnostic_sufficiency_gate": "先过诊断充分性门槛：n_both_valid >= 1000（共同有效股日 >=1000）且 cs_days_n_ge_3 >= 200（>=3 只可共同比较股票的天数 >=200）；未过门槛者归入 small_sample_diagnostic_insufficient，不计入稳健或误杀比例（小截面内层 RANK 并列常数导致 CORR 方差为 0 / TSRANK 全窗 NaN 传播，会把样本筛掉并扭曲 new_nan）。",
    "severe_distortion": "过门槛且 (ts_spearman_mean < 0.80 或 cs_spearman_mean < 0.80 或 cs_exact_rank_day_rate < 0.30 或 sign_agree_mean < 0.80)",
    "moderate_distortion": "过门槛非严重且 (ts_spearman_mean < 0.95 或 ts_pearson_mean < 0.90 或 cs_spearman_mean < 0.95 或 cs_exact_rank_day_rate < 0.80 或 sign_agree_mean < 0.95)",
    "robust_invariant": "过门槛且其余（ts_spearman_mean >= 0.95 且 ts_pearson_mean >= 0.90 且 cs_spearman_mean >= 0.95 且 cs_exact_rank_day_rate >= 0.80 且 sign_agree_mean >= 0.95）",
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def r(x, nd: int = 12):
    if x is None:
        return None
    v = float(x)
    if not math.isfinite(v):
        return None
    return round(v, nd)


def stats1d(vals, nd: int = 12) -> dict:
    a = np.asarray([v for v in vals if v is not None and np.isfinite(v)], dtype=np.float64)
    if a.size == 0:
        return {"n": 0, "min": None, "median": None, "mean": None, "p95": None, "max": None, "std": None}
    return {
        "n": int(a.size),
        "min": r(np.min(a), nd),
        "median": r(np.median(a), nd),
        "mean": r(np.mean(a), nd),
        "p95": r(np.percentile(a, 95), nd),
        "max": r(np.max(a), nd),
        "std": r(np.std(a), nd),
    }


def read_csv_rows(path: Path) -> list[dict]:
    with path.open("r", newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    while rows and rows[0] and rows[0][0] == "SET":
        rows = rows[1:]
    hdr = rows[0]
    return [dict(zip(hdr, row)) for row in rows[1:] if row]


def rankdata_avg_1d(v: np.ndarray) -> np.ndarray:
    order = np.argsort(v, kind="mergesort")
    sv = v[order]
    starts = np.flatnonzero(np.r_[True, sv[1:] != sv[:-1]])
    ends = np.r_[starts[1:], len(sv)]
    avg_r = (starts + 1 + ends) / 2.0
    r_sorted = np.repeat(avg_r, ends - starts)
    out = np.empty(len(v), dtype=np.float64)
    out[order] = r_sorted
    return out


def pearson_1d(a: np.ndarray, b: np.ndarray):
    if len(a) < 3:
        return None
    sa, sb = np.std(a), np.std(b)
    if sa <= 1e-15 * max(1.0, abs(float(np.mean(a)))) and sa < 1e-300:
        return None
    if sa == 0 or sb == 0:
        return None
    c = np.corrcoef(a, b)[0, 1]
    return float(c) if np.isfinite(c) else None


def spearman_1d(a: np.ndarray, b: np.ndarray):
    if len(a) < 3:
        return None
    return pearson_1d(rankdata_avg_1d(a), rankdata_avg_1d(b))


def contains_id(node, name: str) -> bool:
    if node[0] == "id":
        return node[1] == name
    if node[0] == "call":
        return any(contains_id(a, name) for a in node[2])
    if node[0] == "un":
        return contains_id(node[2], name)
    if node[0] == "bin":
        return contains_id(node[2], name) or contains_id(node[3], name)
    if node[0] == "tern":
        return any(contains_id(x, name) for x in node[1:])
    return False


def count_id(node, name: str) -> int:
    if node[0] == "id":
        return 1 if node[1] == name else 0
    if node[0] == "call":
        return sum(count_id(a, name) for a in node[2])
    if node[0] == "un":
        return count_id(node[2], name)
    if node[0] == "bin":
        return count_id(node[2], name) + count_id(node[3], name)
    if node[0] == "tern":
        return sum(count_id(x, name) for x in node[1:])
    return 0


def count_call(node, name: str) -> int:
    c = (1 if node[0] == "call" and node[1] == name else 0)
    if node[0] == "call":
        return c + sum(count_call(a, name) for a in node[2])
    if node[0] == "un":
        return count_call(node[2], name)
    if node[0] == "bin":
        return count_call(node[2], name) + count_call(node[3], name)
    if node[0] == "tern":
        return sum(count_call(x, name) for x in node[1:])
    return 0


def has_pow_op(node) -> bool:
    if node[0] == "bin" and node[1] == "^":
        return True
    if node[0] == "call":
        return any(has_pow_op(a) for a in node[2])
    if node[0] == "un":
        return has_pow_op(node[2])
    if node[0] == "bin":
        return has_pow_op(node[2]) or has_pow_op(node[3])
    if node[0] == "tern":
        return any(has_pow_op(x) for x in node[1:])
    return False


PRICE_IDS = ("OPEN", "HIGH", "LOW", "CLOSE")


def subtree_has_price_no_vwap(node) -> bool:
    if contains_id(node, "VWAP"):
        return False
    return any(contains_id(node, p) for p in PRICE_IDS)


def find_price_mix_additive(node) -> bool:
    if node[0] == "bin":
        l, rnode = node[2], node[3]
        if node[1] in ("+", "-"):
            if (contains_id(l, "VWAP") and subtree_has_price_no_vwap(rnode)) or (contains_id(rnode, "VWAP") and subtree_has_price_no_vwap(l)):
                return True
        return find_price_mix_additive(l) or find_price_mix_additive(rnode)
    if node[0] == "call":
        return any(find_price_mix_additive(a) for a in node[2])
    if node[0] == "un":
        return find_price_mix_additive(node[2])
    if node[0] == "tern":
        return any(find_price_mix_additive(x) for x in node[1:])
    return False


def find_literal_vwap_close_diff(node) -> bool:
    if node[0] == "bin" and node[1] == "-":
        l, rr = node[2], node[3]
        if (l[0] == "id" and l[1] == "VWAP" and rr[0] == "id" and rr[1] == "CLOSE") or (l[0] == "id" and l[1] == "CLOSE" and rr[0] == "id" and rr[1] == "VWAP"):
            return True
    if node[0] == "call":
        return any(find_literal_vwap_close_diff(a) for a in node[2])
    if node[0] == "un":
        return find_literal_vwap_close_diff(node[2])
    if node[0] == "bin":
        return find_literal_vwap_close_diff(node[2]) or find_literal_vwap_close_diff(node[3])
    if node[0] == "tern":
        return any(find_literal_vwap_close_diff(x) for x in node[1:])
    return False


def transform_vwap_ratio_dev(node):
    """③ 原式仅 VWAP 改比值尺度: VWAP -> (VWAP - CLOSE)/CLOSE (raw 自洽 (VWAP_raw-CLOSE_raw)/CLOSE_raw)."""
    if node[0] == "id":
        if node[1] == "VWAP":
            return ("bin", "/", ("bin", "-", ("id", "VWAP"), ("id", "CLOSE")), ("id", "CLOSE"))
        return node
    if node[0] == "call":
        return ("call", node[1], tuple(transform_vwap_ratio_dev(a) for a in node[2]))
    if node[0] == "un":
        return ("un", node[1], transform_vwap_ratio_dev(node[2]))
    if node[0] == "bin":
        return ("bin", node[1], transform_vwap_ratio_dev(node[2]), transform_vwap_ratio_dev(node[3]))
    if node[0] == "tern":
        return ("tern", transform_vwap_ratio_dev(node[1]), transform_vwap_ratio_dev(node[2]), transform_vwap_ratio_dev(node[3]))
    return node


def transform_vwap_local_diff_ratio(node):
    """③-local 仅把原式中字面 VWAP-CLOSE / CLOSE-VWAP 差值项比值化为 /CLOSE，其余 VWAP 保持原样（喂①折算输入）。"""
    if node[0] == "id":
        return node
    if node[0] == "call":
        node = ("call", node[1], tuple(transform_vwap_local_diff_ratio(a) for a in node[2]))
    elif node[0] == "un":
        node = ("un", node[1], transform_vwap_local_diff_ratio(node[2]))
    elif node[0] == "bin":
        node = ("bin", node[1], transform_vwap_local_diff_ratio(node[2]), transform_vwap_local_diff_ratio(node[3]))
        if node[1] == "-" and node[2][0] == "id" and node[3][0] == "id":
            pair = (node[2][1], node[3][1])
            if pair in (("VWAP", "CLOSE"), ("CLOSE", "VWAP")):
                return ("bin", "/", node, ("id", "CLOSE"))
    elif node[0] == "tern":
        node = ("tern", transform_vwap_local_diff_ratio(node[1]), transform_vwap_local_diff_ratio(node[2]), transform_vwap_local_diff_ratio(node[3]))
    return node


def build_evaluator_class(base_eval_cls):
    class ResearchEvaluator(base_eval_cls):
        """Adds explicit research override for cross-sectional RANK min_valid (<30 protection)."""

        def __init__(self, *args, min_cross_n: int = 30, **kwargs):
            super().__init__(*args, **kwargs)
            self.min_cross_n = int(min_cross_n)

        def _rank_cs(self, x: np.ndarray) -> np.ndarray:
            xm = np.where(self.univ, x, np.nan)
            out = np.full_like(x, np.nan)
            for t in range(self.T):
                row = xm[t]
                valid = np.isfinite(row)
                n = int(valid.sum())
                if n < self.min_cross_n:
                    continue
                idx = np.flatnonzero(valid)
                v = row[idx]
                order = np.argsort(v, kind="mergesort")
                sv = v[order]
                starts = np.flatnonzero(np.r_[True, sv[1:] != sv[:-1]])
                ends = np.r_[starts[1:], len(sv)]
                avg_r = (starts + 1 + ends) / 2.0
                r_sorted = np.repeat(avg_r, ends - starts)
                ranks = np.empty(n, dtype=np.float64)
                ranks[order] = r_sorted
                out[t, idx] = ranks / n
            return out

    return ResearchEvaluator


def pair_metrics(a_full: np.ndarray, b_full: np.ndarray, t0: int, n_stocks: int) -> dict:
    a = a_full[t0:]
    b = b_full[t0:]
    n_cells = a.size
    fa = np.isfinite(a)
    fb = np.isfinite(b)
    common = fa & fb
    both_valid = int(common.sum())
    n_valid_a = int(fa.sum())
    n_valid_b = int(fb.sum())

    ts_p, ts_s, ts_sign = [], [], []
    per_stock = []
    pa_all, pb_all = [], []
    for j in range(n_stocks):
        m = common[:, j]
        nj = int(m.sum())
        aj, bj = a[m, j], b[m, j]
        p = pearson_1d(aj, bj) if nj >= 10 else None
        s = spearman_1d(aj, bj) if nj >= 10 else None
        sg = float(np.mean(np.sign(aj) == np.sign(bj))) if nj > 0 else None
        ts_p.append(p) if p is not None else None
        ts_s.append(s) if s is not None else None
        ts_sign.append(sg) if sg is not None else None
        if nj > 0:
            pa_all.append(aj)
            pb_all.append(bj)
        per_stock.append({
            "n_common": nj, "pearson": r(p), "spearman": r(s), "sign_agree": r(sg, 8),
        })
    pooled_p = pearson_1d(np.concatenate(pa_all), np.concatenate(pb_all)) if pa_all else None
    pooled_s = spearman_1d(np.concatenate(pa_all), np.concatenate(pb_all)) if pa_all else None

    # Cross-sectional diagnostic per date (meaningful for override RANK matrices and non-RANK alike)
    cs_sp = []
    cs_exact_val_day = 0
    cs_eval_days = 0
    cs_zero_var_days = 0
    cs_n_list = []
    exact_val_match_on_common = []
    for ti in range(a.shape[0]):
        m = common[ti]
        n = int(m.sum())
        if n >= 3:
            cs_n_list.append(n)
            av, bv = a[ti, m], b[ti, m]
            if np.allclose(av, bv, rtol=1e-10, atol=1e-12):
                cs_exact_val_day += 1
            sp = spearman_1d(av, bv)
            if sp is not None:
                cs_sp.append(sp)
            else:
                cs_zero_var_days += 1
            cs_eval_days += 1
    if np.any(common):
        exact_val_match_on_common.append(float(np.mean(np.isclose(a[common], b[common], rtol=1e-10, atol=1e-12))))
    cs_arr = np.asarray(cs_sp, dtype=np.float64)

    return {
        "n_cells_total": int(n_cells),
        "n_valid_a": n_valid_a,
        "n_valid_b": n_valid_b,
        "n_both_valid": both_valid,
        "valid_rate_a": r(n_valid_a / n_cells, 8),
        "valid_rate_b": r(n_valid_b / n_cells, 8),
        "a_valid_b_nan_share": r((n_valid_a - both_valid) / n_valid_a, 8) if n_valid_a > 0 else None,
        "cs_common_n_mean": r(np.mean(cs_n_list), 6) if cs_n_list else None,
        "cs_days_n_ge_3": int(cs_eval_days),
        "cs_zero_var_days_skipped": int(cs_zero_var_days),
        "cs_spearman_mean": r(np.mean(cs_arr), 8) if cs_arr.size else None,
        "cs_spearman_median": r(np.median(cs_arr), 8) if cs_arr.size else None,
        "cs_spearman_p10": r(np.percentile(cs_arr, 10), 8) if cs_arr.size else None,
        "cs_spearman_min": r(np.min(cs_arr), 8) if cs_arr.size else None,
        "cs_exact_rank_day_rate": r(np.mean(cs_arr >= 1 - 1e-12), 8) if cs_arr.size else None,
        "cs_spearman_lt08_rate": r(np.mean(cs_arr < 0.8), 8) if cs_arr.size else None,
        "cs_spearman_neg_rate": r(np.mean(cs_arr < 0), 8) if cs_arr.size else None,
        "cs_exact_value_day_rate": r(cs_exact_val_day / cs_eval_days, 8) if cs_eval_days else None,
        "value_close_match_rate_on_common": r(exact_val_match_on_common[0], 8) if exact_val_match_on_common else None,
        "ts_pearson_mean": r(np.mean(ts_p), 8) if ts_p else None,
        "ts_pearson_min": r(np.min(ts_p), 8) if ts_p else None,
        "ts_spearman_mean": r(np.mean(ts_s), 8) if ts_s else None,
        "ts_spearman_min": r(np.min(ts_s), 8) if ts_s else None,
        "pooled_ts_pearson": r(pooled_p, 8),
        "pooled_ts_spearman": r(pooled_s, 8),
        "sign_agree_mean": r(np.mean(ts_sign), 8) if ts_sign else None,
        "sign_agree_min": r(np.min(ts_sign), 8) if ts_sign else None,
        "per_stock": per_stock,
    }


def classify_factor(m: dict) -> tuple[str, list[str]]:
    flags = []
    new_nan = m["a_valid_b_nan_share"] or 0.0
    if new_nan > 0.01:
        flags.append("nan_shift_share_gt_1pct")
    if m["n_both_valid"] < 1000 or m["cs_days_n_ge_3"] < 200:
        flags.append("insufficient_overlap_or_cs_days")
        return "small_sample_diagnostic_insufficient", flags
    ts_s = m["ts_spearman_mean"]
    cs_s = m["cs_spearman_mean"]
    cs_ex = m["cs_exact_rank_day_rate"]
    sg = m["sign_agree_mean"]
    ts_p = m["ts_pearson_mean"]

    def lt(v, th):
        return v is None or v < th  # 过门槛后若仍缺关键指标，保守不判稳健

    if (lt(ts_s, 0.80) or lt(cs_s, 0.80) or lt(cs_ex, 0.30) or lt(sg, 0.80)):
        return "severe_distortion", flags
    if (ts_s is None or ts_s < 0.95) or (ts_p is None or ts_p < 0.90) or (cs_s is None or cs_s < 0.95) or (cs_ex is None or cs_ex < 0.80) or (sg is None or sg < 0.95):
        return "moderate_distortion", flags
    return "robust_invariant", flags


def summarize_classes(items: list[dict], key: str) -> dict:
    groups: dict[str, list[str]] = collections.defaultdict(list)
    for it in items:
        groups[it[key]].append(it["factor_id"])
    order = ["severe_distortion", "moderate_distortion", "robust_invariant", "small_sample_diagnostic_insufficient", "ast_unchanged_not_applicable"]
    return {k: {"count": len(groups.get(k, [])), "share": r(len(groups.get(k, [])) / len(items), 6), "factor_ids": sorted(groups.get(k, []), key=lambda x: int(x[5:]))} for k in order}


def main() -> int:
    ap = argparse.ArgumentParser()
    here = Path(__file__).resolve().parent
    ap.add_argument("--staging", required=True, help="Directory holding raw CSV snapshots + lease_receipt.json")
    ap.add_argument("--out-dir", default=str(here), help="Directory for results.json / CSV summaries / manifest.json")
    ap.add_argument("--from-cache", action="store_true", help="Verify SHA256 against committed manifest.json (pure offline)")
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    staging = Path(args.staging)
    sys.path.insert(0, str(here))
    from engine.dsl_parser import parse
    from engine.engine import Evaluator, macro_expand
    ResearchEvaluator = build_evaluator_class(Evaluator)

    decision_path = here / "alpha191_errata_decision.json"
    decision = json.loads(decision_path.read_text(encoding="utf-8"))
    assert decision["formula_set_hash"] == EXPECTED_FORMULA_SET_HASH, decision["formula_set_hash"]
    assert decision["op_semantics_version"] == "ops_v1"

    receipt_path = staging / "lease_receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["ok"] and receipt["lease_released"] and not receipt["post_lease_status"]["lock_present"]

    # Collect all input files for manifest
    input_paths: dict[str, Path] = {
        "decision_json": decision_path,
        "lease_receipt": receipt_path,
        "pg_qfq_sample5_from2013": staging / "pg_qfq_sample5_from2013.csv",
        "pg_fullmarket_containment_by_day": staging / "pg_fullmarket_vwap_raw_containment_by_day.csv",
        "pg_qfq_sample5_eval_window": staging / "pg_qfq_sample5.csv",
    }
    for p in sorted(here.glob("engine/*.py")):
        input_paths[f"engine/{p.name}"] = p

    sample_stocks = receipt["sample_stocks"]
    for s in sample_stocks:
        tag = s["bs_code"].replace(".", "_")
        input_paths[f"factor_{s['stock_code']}"] = staging / f"baostock_factor_{tag}.csv"
        input_paths[f"raw_daily_{s['stock_code']}"] = staging / f"baostock_raw_daily_{tag}.csv"

    file_hashes = {k: {"sha256": sha256_file(p), "bytes": p.stat().st_size, "staging_or_repo_path": str(p)} for k, p in input_paths.items()}

    manifest_path = out_dir / "manifest.json"
    if args.from_cache:
        assert manifest_path.exists(), "manifest.json missing for --from-cache verification"
        committed = json.loads(manifest_path.read_text(encoding="utf-8"))
        for k, info in file_hashes.items():
            exp = committed["files"][k]["sha256"]
            assert info["sha256"] == exp, f"input hash mismatch on {k}: {info['sha256']} != {exp}"
    else:
        manifest_obj = {
            "issue": 415,
            "purpose": "Input SHA256 manifest for offline --from-cache verification. Raw baostock/PG CSVs live in scratch staging (not committed to git); if scratch staging is cleaned, re-running fetch requires a NEW user-authorized baostock lease (fetch_baostock.py).",
            "staging_dir": str(staging),
            "formula_set_hash": EXPECTED_FORMULA_SET_HASH,
            "decision_commit": DECISION_COMMIT,
            "engine_commit": ENGINE_COMMIT,
            "lease_receipt_note": "lease_receipt.json contains protocol action counts, budget before/after and final released status.",
            "pg_extract_sql": {
                "pg_qfq_sample5_from2013": "COPY (SELECT stock_code, trade_date, open, high, low, close, preclose, volume, amount, tradestatus, is_st, qfq_anchor_date FROM stock_daily_qfq WHERE stock_code IN ('600519','600036','000001','000002','600276') AND trade_date BETWEEN '20130101' AND '20181231' ORDER BY stock_code, trade_date) TO STDOUT WITH CSV HEADER",
                "pg_qfq_sample5_eval_window": "same columns for trade_date BETWEEN '20141201' AND '20181231'",
                "pg_fullmarket_containment_by_day": "COPY (WITH v AS (SELECT trade_date, stock_code, low, high, volume, amount, tradestatus, CASE WHEN volume > 0 AND tradestatus = 1 THEN amount * 10000.0 / volume END AS vwap_raw FROM stock_daily_qfq WHERE trade_date BETWEEN '20141201' AND '20181231') SELECT trade_date, count(*) FILTER (WHERE vwap_raw IS NOT NULL) AS n_valid_vwap, count(*) FILTER (WHERE vwap_raw IS NOT NULL AND vwap_raw >= low AND vwap_raw <= high) AS n_in_qfq_range, count(*) FILTER (WHERE vwap_raw IS NOT NULL AND stock_code LIKE '6%') AS n_sh, count(*) FILTER (WHERE vwap_raw IS NOT NULL AND vwap_raw >= low AND vwap_raw <= high AND stock_code LIKE '6%') AS n_sh_in FROM v GROUP BY trade_date ORDER BY trade_date) TO STDOUT WITH CSV HEADER (all with psql -v default_transaction_read_only=on and SET statement_timeout)",
            },
            "files": file_hashes,
        }
        manifest_path.write_text(json.dumps(manifest_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Load PG sample qfq (warmup + eval)
    pg_rows = read_csv_rows(input_paths["pg_qfq_sample5_from2013"])
    codes = [s["stock_code"] for s in sample_stocks]
    names = {s["stock_code"]: s["name"] for s in sample_stocks}
    all_dates = sorted({r_["trade_date"] for r_ in pg_rows if PANEL_START_YMD <= r_["trade_date"] <= EVAL_END_YMD})
    assert all_dates and max(all_dates) <= EVAL_END_YMD and max(all_dates) < HOLDOUT_START_YMD
    assert min(all_dates) >= "20130104"
    didx = {d: i for i, d in enumerate(all_dates)}
    T, N = len(all_dates), len(codes)
    t0 = didx[EVAL_START_YMD]

    def mat() -> np.ndarray:
        return np.full((T, N), np.nan, dtype=np.float64)

    pg_o, pg_h, pg_l, pg_c, pg_v, pg_a, pg_pre = (mat() for _ in range(7))
    ts_arr = np.zeros((T, N), dtype=np.int64)
    st_arr = np.ones((T, N), dtype=np.int64)
    for r_ in pg_rows:
        d = r_["trade_date"]
        if d not in didx:
            continue
        t, j = didx[d], codes.index(r_["stock_code"])
        pg_o[t, j] = float(r_["open"])
        pg_h[t, j] = float(r_["high"])
        pg_l[t, j] = float(r_["low"])
        pg_c[t, j] = float(r_["close"])
        pg_v[t, j] = float(r_["volume"])
        pg_a[t, j] = float(r_["amount"])
        pg_pre[t, j] = float(r_["preclose"]) if r_["preclose"] else np.nan
        ts_arr[t, j] = int(r_["tradestatus"])
        st_arr[t, j] = int(r_["is_st"]) if r_["is_st"] != "" else 0

    # Active mask: tradestatus=1, volume>0, non-ST; suspended stock-days excluded from cross-section, VWAP=NaN no LOCF
    active = (ts_arr == 1) & (pg_v > 0)
    univ = active & (st_arr == 0)

    m_bs = mat()
    m_local = mat()
    vwap_raw_bs = mat()
    close_raw_bs = mat()
    low_raw_bs = mat()
    high_raw_bs = mat()
    with np.errstate(all="ignore"):
        vwap_raw_pg = np.where(pg_v > 0, pg_a * 10000.0 / pg_v, np.nan)  # PG amount 万元 * 10000 / volume 股 = 元/股

    per_stock_mt = {}
    exdate_events = []
    unit_checks = {}
    factor_csv_rows = []
    raw_vwap_by_stock_eval = {}
    vq_by_stock_eval = {}

    for j, s in enumerate(sample_stocks):
        sc = s["stock_code"]
        tag = s["bs_code"].replace(".", "_")
        fac_rows = read_csv_rows(input_paths[f"factor_{sc}"])
        # ONLY use foreAdjustFactor; never use backAdjustFactor/adjustFactor/preclose chain for m_t
        ex_dates = [x["dividOperateDate"] for x in fac_rows]
        ex_fore = [float(x["foreAdjustFactor"]) for x in fac_rows]
        assert ex_dates == sorted(ex_dates), f"factor rows not sorted for {sc}"
        date_iso = [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in all_dates]
        idxs = np.searchsorted(np.asarray(ex_dates), np.asarray(date_iso), side="right") - 1
        mb = np.array([ex_fore[k] if k >= 0 else np.nan for k in idxs], dtype=np.float64)
        assert not np.isnan(mb).any(), f"unresolved m_t before first factor row for {sc}"

        raw_rows = read_csv_rows(input_paths[f"raw_daily_{sc}"])
        raw_map = {r_["date"].replace("-", ""): r_ for r_ in raw_rows}
        cr = mat()[:, j]
        lwr = mat()[:, j]
        hgr = mat()[:, j]
        vr_bs = np.full(T, np.nan)
        for i, d in enumerate(all_dates):
            if EVAL_START_YMD <= d <= EVAL_END_YMD and d in raw_map:
                rr = raw_map[d]
                v = float(rr["volume"])
                amt = float(rr["amount"])
                # Unit assertion: baostock amount is in YUAN, volume in SHARES -> amt/volume = yuan/share.
                # No extra 10000 multiplication! Cross-checked with price [low, high] magnitude below.
                vr_bs[i] = amt / v if v > 0 else np.nan
                cr[i] = float(rr["close"])
                lwr[i] = float(rr["low"])
                hgr[i] = float(rr["high"])
        close_raw_bs[:, j] = cr
        low_raw_bs[:, j] = lwr
        high_raw_bs[:, j] = hgr
        vwap_raw_bs[:, j] = vr_bs
        m_bs[:, j] = mb

        # Overlap check: PG amount/volume vs baostock raw amount/volume (unit consistency proof)
        overlap_active = active[t0:, j]
        pg_vr_eval = vwap_raw_pg[t0:, j]
        rel_diff = np.abs(pg_vr_eval[overlap_active] / vr_bs[t0:][overlap_active] - 1.0)
        max_vr_rel_diff = float(np.max(rel_diff))

        # Raw VWAP must lie inside raw [low, high] -> verifies unit conversion magnitude
        raw_in_band = (vr_bs[t0:] >= lwr[t0:] - 1e-4) & (vr_bs[t0:] <= hgr[t0:] + 1e-4)
        raw_in_band_rate = float(np.mean(raw_in_band[overlap_active]))
        assert raw_in_band_rate > 0.999, f"raw VWAP unit sanity failed for {sc}: {raw_in_band_rate}"

        # Anchor alignment to local qfq (single constant K per stock; NEVER per-day ratio guessing)
        ratio = pg_c[t0:, j][overlap_active] / (cr[t0:][overlap_active] * mb[t0:][overlap_active])
        K = float(np.median(ratio))
        ml = mb * K
        m_local[:, j] = ml
        close_err = np.abs(cr[t0:][overlap_active] * ml[t0:][overlap_active] / pg_c[t0:, j][overlap_active] - 1.0)
        max_close_rel_err = float(np.max(close_err))
        assert max_close_rel_err < 1e-4, f"m_t anchor alignment failed for {sc}: {max_close_rel_err}"

        # Use unified vwap_raw (baostock on eval window; PG raw amount/volume on warmup where baostock not fetched)
        vwap_raw_full = vwap_raw_pg[:, j].copy()
        vwap_raw_full[t0:] = vr_bs[t0:]
        vwap_raw_full = np.where((pg_v[:, j] > 0) & (ts_arr[:, j] == 1), vwap_raw_full, np.nan)
        vwap_qfq_full = vwap_raw_full * ml
        raw_vwap_by_stock_eval[sc] = vwap_raw_full[t0:]
        vq_by_stock_eval[sc] = vwap_qfq_full[t0:]

        # Check m_t before window start regime row
        pre_window_rows = [x for x in fac_rows if x["dividOperateDate"] < "2014-12-01"]
        last_pre = ({k: pre_window_rows[-1][k] for k in ("code", "dividOperateDate", "foreAdjustFactor")} if pre_window_rows else None)

        # m_t deviation from 1 on eval active days (baostock anchor m_bs and local m_local are piecewise identical shape)
        m_ev = mb[t0:][overlap_active]
        m_dev_1 = m_ev - 1.0
        # Ex-date events inside eval window
        events = []
        all_d_list = all_dates
        for x in fac_rows:
            xd_iso = x["dividOperateDate"]
            xd = xd_iso.replace("-", "")
            if not (EVAL_START_YMD <= xd <= EVAL_END_YMD):
                continue
            ti = didx[xd]
            # prev trading day in calendar
            tprev = ti - 1
            m_before = float(mb[tprev])
            m_after = float(mb[ti])
            jump_pct = (m_after / m_before - 1.0) * 100.0
            vr_ex = float(vwap_raw_full[ti])
            vq_ex = float(vwap_qfq_full[ti])
            lq_ex = float(pg_l[ti, j])
            hq_ex = float(pg_h[ti, j])
            vr_prev = float(vwap_raw_full[tprev])
            vq_prev = float(vwap_qfq_full[tprev])
            vr_ret = vr_ex / vr_prev - 1.0 if vr_prev > 0 else None
            vq_ret = vq_ex / vq_prev - 1.0 if vq_prev > 0 else None
            in1_ex = bool(lq_ex - 1e-6 <= vq_ex <= hq_ex + 1e-6)
            in2_ex = bool(lq_ex <= vr_ex <= hq_ex)
            ev = {
                "stock_code": sc, "stock_name": names[sc], "ex_date": xd_iso,
                "prev_trade_date": f"{all_d_list[tprev][:4]}-{all_d_list[tprev][4:6]}-{all_d_list[tprev][6:]}",
                "m_before": r(m_before), "m_after": r(m_after), "m_jump_pct": r(jump_pct, 8),
                "m_dev_from_1_on_ex": r(m_after - 1.0),
                "close_raw_ex": r(cr[ti]), "close_qfq_pg_ex": r(pg_c[ti, j]),
                "close_qfq_from_m_ex": r(cr[ti] * ml[ti]),
                "vwap_raw_ex": r(vr_ex), "vwap_qfq_ex": r(vq_ex),
                "low_qfq_ex": r(lq_ex), "high_qfq_ex": r(hq_ex),
                "vwap1_in_qfq_range_ex": in1_ex, "vwap2_in_qfq_range_ex": in2_ex,
                "vwap_raw_ex_ret_pct": r(vr_ret * 100.0, 8) if vr_ret is not None else None,
                "vwap_qfq_ex_ret_pct": r(vq_ret * 100.0, 8) if vq_ret is not None else None,
            }
            exdate_events.append(ev)
            events.append(ev)

        # Yearly containment & VWAP error
        ev_dates = all_d_list[t0:]
        act_mask = active[t0:, j]
        vr_a = vr_bs[t0:][act_mask]
        vq_a = (vr_bs[t0:] * ml[t0:])[act_mask]
        lq_a = pg_l[t0:, j][act_mask]
        hq_a = pg_h[t0:, j][act_mask]
        cq_a = pg_c[t0:, j][act_mask]
        ml_a = ml[t0:][act_mask]
        rel_err_v2 = vr_a / vq_a - 1.0  # = 1/m_local - 1
        in1_a = (vq_a >= lq_a - 1e-6) & (vq_a <= hq_a + 1e-6)
        in1_a_tol_rel = (vq_a >= lq_a * (1 - 1e-5)) & (vq_a <= hq_a * (1 + 1e-5))
        in2_a = (vr_a >= lq_a) & (vr_a <= hq_a)
        in2_above = vr_a > hq_a
        in2_below = vr_a < lq_a

        # ③ ratio-space band: (low_qfq/close_qfq - 1, high_qfq/close_qfq - 1) vs (vwap_raw-close_raw)/close_raw
        vrel_a = (vr_a - cr[t0:][act_mask]) / cr[t0:][act_mask]
        rlo_a = lq_a / cq_a - 1.0
        rhi_a = hq_a / cq_a - 1.0
        in3_relband_a = (vrel_a >= rlo_a - 1e-5) & (vrel_a <= rhi_a + 1e-5)

        ev_years = np.array([d[:4] for d in ev_dates])
        by_year = {}
        for yr in sorted(set(ev_years.tolist())):
            ym = (ev_years == yr) & act_mask
            if ym.sum() == 0:
                continue
            by_year[yr] = {
                "n_active_days": int(ym.sum()),
                "vwap1_in_qfq_range_rate": r(float(np.mean(in1_a[ym[act_mask]])), 8),
                "vwap2_in_qfq_range_rate": r(float(np.mean(in2_a[ym[act_mask]])), 8),
                "vwap3_in_ratio_band_rate": r(float(np.mean(in3_relband_a[ym[act_mask]])), 8),
                "m_bs_min": r(float(np.min(m_ev[ym[act_mask]]))),
                "m_bs_max": r(float(np.max(m_ev[ym[act_mask]]))),
                "vwap2_rel_err_mean": r(float(np.mean((vr_a / vq_a - 1.0)[ym[act_mask]])), 8),
            }

        ex_rets_vr = [abs(e["vwap_raw_ex_ret_pct"]) for e in events if e["vwap_raw_ex_ret_pct"] is not None]
        ex_rets_vq = [abs(e["vwap_qfq_ex_ret_pct"]) for e in events if e["vwap_qfq_ex_ret_pct"] is not None]
        per_stock_mt[sc] = {
            "stock_name": names[sc],
            "bs_code": s["bs_code"],
            "anchor_K_to_local_qfq": r(K),
            "anchor_ratio_min": r(float(ratio.min())),
            "anchor_ratio_max": r(float(ratio.max())),
            "anchor_ratio_rel_std": r(float(np.std(ratio) / np.mean(ratio)), 12),
            "close_qfq_vs_raw_m_local_max_rel_err": r(max_close_rel_err),
            "pg_vs_bs_raw_vwap_max_rel_diff": r(max_vr_rel_diff),
            "raw_vwap_in_raw_band_rate": r(raw_in_band_rate, 8),
            "m_bs_min": r(float(np.min(m_ev))), "m_bs_max": r(float(np.max(m_ev))), "m_bs_mean": r(float(np.mean(m_ev))), "m_bs_median": r(float(np.median(m_ev))),
            "m_dev_from_1_min": r(float(np.min(m_dev_1))), "m_dev_from_1_max": r(float(np.max(m_dev_1))), "m_dev_from_1_mean": r(float(np.mean(m_dev_1))),
            "m_abs_dev_from_1_mean": r(float(np.mean(np.abs(m_dev_1)))),
            "share_days_m_bs_lt_0_9": r(float(np.mean(m_ev < 0.9)), 8),
            "share_days_m_bs_lt_0_5": r(float(np.mean(m_ev < 0.5)), 8),
            "vwap2_vs_vwap1_rel_err_min": r(float(np.min(rel_err_v2))),
            "vwap2_vs_vwap1_rel_err_median": r(float(np.median(rel_err_v2))),
            "vwap2_vs_vwap1_rel_err_mean": r(float(np.mean(rel_err_v2))),
            "vwap2_vs_vwap1_rel_err_p95": r(float(np.percentile(rel_err_v2, 95))),
            "vwap2_vs_vwap1_rel_err_max": r(float(np.max(rel_err_v2))),
            "n_active_eval_days": int(act_mask.sum()),
            "n_suspended_or_inactive_eval_days": int(len(ev_dates) - int(act_mask.sum())),
            "vwap1_in_qfq_range_rate": r(float(np.mean(in1_a)), 8),
            "vwap2_in_qfq_range_rate": r(float(np.mean(in2_a)), 8),
            "vwap1_in_qfq_range_rate_tol1e5_rel": r(float(np.mean(in1_a_tol_rel)), 8),
            "n_single_price_days_eval": int(np.sum(act_mask & (np.abs(pg_h[t0:, j] - pg_l[t0:, j]) < 1e-9))),
            "vwap2_above_qfq_high_rate": r(float(np.mean(in2_above)), 8),
            "vwap2_below_qfq_low_rate": r(float(np.mean(in2_below)), 8),
            "vwap3_in_ratio_band_rate": r(float(np.mean(in3_relband_a)), 8),
            "n_exdates_in_window": len(events),
            "m_jump_pct_min": r(min(e["m_jump_pct"] for e in events)) if events else None,
            "m_jump_pct_max": r(max(e["m_jump_pct"] for e in events)) if events else None,
            "m_jump_pct_mean": r(float(np.mean([e["m_jump_pct"] for e in events]))) if events else None,
            "exdate_abs_vwap_raw_ret_pct_median": r(float(np.median(ex_rets_vr)), 8) if ex_rets_vr else None,
            "exdate_abs_vwap_qfq_ret_pct_median": r(float(np.median(ex_rets_vq)), 8) if ex_rets_vq else None,
            "exdate_abs_vwap_raw_ret_pct_max": r(max(ex_rets_vr), 8) if ex_rets_vr else None,
            "exdate_abs_vwap_qfq_ret_pct_max": r(max(ex_rets_vq), 8) if ex_rets_vq else None,
            "pre_window_anchor_factor_row": last_pre,
            "by_year": by_year,
        }
        unit_checks[sc] = {
            "baostock_amount_unit": "yuan (元)",
            "pg_amount_unit": "wan_yuan (万元)",
            "baostock_vwap_formula": "amount_yuan / volume_shares (no extra *10000 or /10000)",
            "pg_vwap_formula": "amount_wan * 10000 / volume_shares",
            "pg_vs_bs_vwap_max_rel_diff": r(max_vr_rel_diff),
            "raw_vwap_in_raw_price_band_rate": r(raw_in_band_rate, 8),
        }

    # Pooled active eval stats across 5 stocks
    act_eval = active[t0:]
    vr_ev = vwap_raw_bs[t0:][act_eval]
    vq_ev = (vwap_raw_bs[t0:] * m_local[t0:])[act_eval]
    lq_ev = pg_l[t0:][act_eval]
    hq_ev = pg_h[t0:][act_eval]
    mb_ev = m_bs[t0:][act_eval]
    ml_ev = m_local[t0:][act_eval]
    pooled_mt = {
        "n_active_stock_days": int(act_eval.sum()),
        "m_bs_min": r(float(np.min(mb_ev))), "m_bs_max": r(float(np.max(mb_ev))), "m_bs_mean": r(float(np.mean(mb_ev))),
        "m_abs_dev_from_1_mean": r(float(np.mean(np.abs(mb_ev - 1.0)))),
        "vwap2_vs_vwap1_rel_err_min": r(float(np.min(vr_ev / vq_ev - 1))),
        "vwap2_vs_vwap1_rel_err_median": r(float(np.median(vr_ev / vq_ev - 1))),
        "vwap2_vs_vwap1_rel_err_mean": r(float(np.mean(vr_ev / vq_ev - 1))),
        "vwap2_vs_vwap1_rel_err_max": r(float(np.max(vr_ev / vq_ev - 1))),
        "vwap1_in_qfq_range_rate": r(float(np.mean((vq_ev >= lq_ev - 1e-6) & (vq_ev <= hq_ev + 1e-6))), 8),
        "vwap1_in_qfq_range_rate_tol1e5_rel": r(float(np.mean((vq_ev >= lq_ev * (1 - 1e-5)) & (vq_ev <= hq_ev * (1 + 1e-5)))), 8),
        "vwap2_in_qfq_range_rate": r(float(np.mean((vr_ev >= lq_ev) & (vr_ev <= hq_ev))), 8),
        "vwap2_above_qfq_high_rate": r(float(np.mean(vr_ev > hq_ev)), 8),
        "vwap2_below_qfq_low_rate": r(float(np.mean(vr_ev < lq_ev)), 8),
        "vwap3_in_ratio_band_rate": r(float(np.mean((((vr_ev - close_raw_bs[t0:][act_eval]) / close_raw_bs[t0:][act_eval]) >= (lq_ev / pg_c[t0:][act_eval] - 1.0) - 1e-5) & (((vr_ev - close_raw_bs[t0:][act_eval]) / close_raw_bs[t0:][act_eval]) <= (hq_ev / pg_c[t0:][act_eval] - 1.0) + 1e-5))), 8),
        "m_jump_pct_min": r(min(e["m_jump_pct"] for e in exdate_events)),
        "m_jump_pct_max": r(max(e["m_jump_pct"] for e in exdate_events)),
        "m_jump_pct_mean": r(float(np.mean([e["m_jump_pct"] for e in exdate_events]))),
        "m_jump_pct_median": r(float(np.median([e["m_jump_pct"] for e in exdate_events]))),
        "n_exdate_events": len(exdate_events),
    }

    # Full-market PG containment summary (no m_t needed for ② VWAP_raw!)
    fm_rows = read_csv_rows(input_paths["pg_fullmarket_containment_by_day"])
    assert len(fm_rows) == T - t0, (len(fm_rows), T - t0)
    fm_tot_valid = sum(int(x["n_valid_vwap"]) for x in fm_rows)
    fm_tot_in = sum(int(x["n_in_qfq_range"]) for x in fm_rows)
    by_year_fm = {}
    for yr in sorted({x["trade_date"][:4] for x in fm_rows}):
        sub = [x for x in fm_rows if x["trade_date"].startswith(yr)]
        nv = sum(int(x["n_valid_vwap"]) for x in sub)
        nin = sum(int(x["n_in_qfq_range"]) for x in sub)
        by_year_fm[yr] = {"n_days": len(sub), "n_valid": nv, "n_in_qfq_range": nin, "rate": r(nin / nv, 8)}
    # 24 month-end cross-sections: 12 in 2015 + 12 in 2018
    me_dates = []
    for ym in [f"2015{m:02d}" for m in range(1, 13)] + [f"2018{m:02d}" for m in range(1, 13)]:
        sub = [x for x in fm_rows if x["trade_date"].startswith(ym)]
        me_dates.append(max(x["trade_date"] for x in sub))
    me_rows = [next(x for x in fm_rows if x["trade_date"] == d) for d in me_dates]
    me_rates = [int(x["n_in_qfq_range"]) / int(x["n_valid_vwap"]) for x in me_rows]
    daily_rates = [int(x["n_in_qfq_range"]) / int(x["n_valid_vwap"]) for x in fm_rows]
    full_market_containment = {
        "scope": "qstock_test_qfq.stock_daily_qfq 全市场（沪深 A 股，含所有 dividend 历史的股票；② VWAP_raw 不需 m_t 即可精确计算）",
        "window": f"{EVAL_START_YMD}..{EVAL_END_YMD}",
        "n_trading_days": len(fm_rows),
        "total_active_vwap_days": fm_tot_valid,
        "total_in_qfq_low_high": fm_tot_in,
        "overall_in_qfq_range_rate": r(fm_tot_in / fm_tot_valid, 8),
        "daily_rate_min": r(min(daily_rates), 8),
        "daily_rate_median": r(float(np.median(daily_rates)), 8),
        "daily_rate_max": r(max(daily_rates), 8),
        "by_year": by_year_fm,
        "month_end_24_cross_sections": {
            "dates": me_dates,
            "mean_cross_section_rate": r(float(np.mean(me_rates)), 8),
            "min_cross_section_rate": r(min(me_rates), 8),
            "max_cross_section_rate": r(max(me_rates), 8),
            "per_date": [{"trade_date": d, "n_valid": int(x["n_valid_vwap"]), "rate": r(int(x["n_in_qfq_range"]) / int(x["n_valid_vwap"]), 8)} for d, x in zip(me_dates, me_rows)],
        },
    }

    # Build base matrices for 3 calibers (+ ③-local)
    ret_mat = np.where(pg_pre > 0, pg_c / pg_pre - 1.0, np.nan)
    base_common = {
        "OPEN": pg_o, "HIGH": pg_h, "LOW": pg_l, "CLOSE": pg_c,
        "VOLUME": pg_v, "AMOUNT": pg_a, "RET": ret_mat,
    }
    bases = {}
    # Explicit per-caliber VWAP matrices (warmup + eval continuous)
    vwap_1_full = mat()
    vwap_2_full = mat()
    for j in range(N):
        # warmup (< EVAL_START_YMD) raw VWAP from PG amount/volume (raw units); eval from baostock raw amount/volume
        vr_full_j = vwap_raw_pg[:, j].copy()
        vr_full_j[t0:] = vwap_raw_bs[t0:, j]
        vr_full_j = np.where((pg_v[:, j] > 0) & (ts_arr[:, j] == 1), vr_full_j, np.nan)
        vwap_2_full[:, j] = vr_full_j
        vwap_1_full[:, j] = vr_full_j * m_local[:, j]
    # On eval window vwap_2_full must equal baostock vwap_raw (within 0 where volume>0)
    for j in range(N):
        am = active[t0:, j]
        assert np.allclose(vwap_2_full[t0:][am, j], vwap_raw_bs[t0:][am, j], rtol=1e-12, atol=1e-9)

    b1 = dict(base_common, VWAP=vwap_1_full)
    b2 = dict(base_common, VWAP=vwap_2_full)
    b3 = dict(base_common, VWAP=vwap_1_full)  # AST replaced VWAP -> (VWAP-CLOSE)/CLOSE so uses (VWAP_qfq-CLOSE_qfq)/CLOSE_qfq == raw ratio
    bases = {"caliber1_qfq": b1, "caliber2_raw": b2, "caliber3_ratio": b3}

    # ③ numeric identity check on active eval days: (VWAP_qfq-CLOSE_qfq)/CLOSE_qfq vs (VWAP_raw-CLOSE_raw)/CLOSE_raw
    ratio_1 = (vwap_1_full - pg_c) / pg_c
    ratio_raw = (vwap_2_full - close_raw_bs) / close_raw_bs
    max_ratio_identity_diff = float(np.max(np.abs(ratio_1[t0:][act_eval] - ratio_raw[t0:][act_eval])))
    unit_checks["caliber3_ratio_m_invariance_max_abs_diff_qfq_vs_raw"] = r(max_ratio_identity_diff, 12)

    # Evaluate all 36 factors
    vwap_factors = [f for f in decision["factors"] if "VWAP" in f["canonical_string"]]
    assert len(vwap_factors) == 36
    asts = {}
    macro_nodes = {k: parse(v) for k, v in decision["macro_definitions"].items()}
    for f in vwap_factors:
        ast = macro_expand(parse(f["canonical_string"]), macro_nodes)
        asts[f["num"]] = ast
    total_ast_vwap_refs = sum(count_id(a, "VWAP") for a in asts.values())
    assert total_ast_vwap_refs == 48, total_ast_vwap_refs
    ast_vwap_factors = {f["num"] for f in vwap_factors if contains_id(asts[f["num"]], "VWAP")}
    assert len(ast_vwap_factors) == 36

    evaluators_official = {cal: ResearchEvaluator(base, univ, ts_arr, min_cross_n=30) for cal, base in bases.items()}
    evaluators_override = {cal: ResearchEvaluator(base, univ, ts_arr, min_cross_n=1) for cal, base in bases.items()}

    factor_results = []
    mats_1_off, mats_2_off, mats_3_off = {}, {}, {}
    mats_1_ov, mats_2_ov, mats_3_ov, mats_3l_ov = {}, {}, {}, {}
    ev_3l = ResearchEvaluator(b1, univ, ts_arr, min_cross_n=1)

    for f in vwap_factors:
        num = f["num"]
        ast = asts[num]
        has_rk = count_call(ast, "RANK") > 0
        m1o, _ = evaluators_official["caliber1_qfq"].eval_factor(ast)
        m2o, _ = evaluators_official["caliber2_raw"].eval_factor(ast)
        m3o, _ = evaluators_official["caliber3_ratio"].eval_factor(transform_vwap_ratio_dev(ast))
        m1v, _ = evaluators_override["caliber1_qfq"].eval_factor(ast)
        m2v, _ = evaluators_override["caliber2_raw"].eval_factor(ast)
        m3v, _ = evaluators_override["caliber3_ratio"].eval_factor(transform_vwap_ratio_dev(ast))
        m3lv, _ = ev_3l.eval_factor(transform_vwap_local_diff_ratio(ast))
        mats_1_off[num], mats_2_off[num], mats_3_off[num] = m1o, m2o, m3o
        mats_1_ov[num], mats_2_ov[num], mats_3_ov[num], mats_3l_ov[num] = m1v, m2v, m3v, m3lv

        off_eq_ov_for_1 = bool(np.allclose(m1o, m1v, rtol=1e-12, atol=1e-12, equal_nan=True))
        m_1_2 = pair_metrics(m1v, m2v, t0, N)
        m_1_3 = pair_metrics(m1v, m3v, t0, N)
        m_1_3l = pair_metrics(m1v, m3lv, t0, N)
        cls_2 = classify_factor(m_1_2)[0]
        cls_3 = classify_factor(m_1_3)[0]
        cls_3l = classify_factor(m_1_3l)[0] if find_literal_vwap_close_diff(ast) else "ast_unchanged_not_applicable"
        pow_bases_ok = pow_bases_domain_safe(ast)
        assert pow_bases_ok, f"unexpected domain-unsafe pow base in {f['factor_id']}"

        # Official non-RANK pair metrics for factors without RANK (valid gtja191_v1 ops on N=5)
        official_pair = None
        official_cls_2 = None
        official_cls_3 = None
        if not has_rk:
            op12 = pair_metrics(m1o, m2o, t0, N)
            op13 = pair_metrics(m1o, m3o, t0, N)
            official_pair = {"1_vs_2": op12, "1_vs_3": op13}
            official_cls_2 = classify_factor(op12)[0]
            official_cls_3 = classify_factor(op13)[0]
            assert off_eq_ov_for_1, f"non-RANK official should equal override: {f['factor_id']}"

        factor_results.append({
            "num": num,
            "factor_id": f["factor_id"],
            "definition_hash": f["definition_hash"],
            "canonical_string": f["canonical_string"],
            "category_395": f.get("category_395"),
            "ast": {
                "n_vwap_refs": count_id(ast, "VWAP"),
                "has_rank": has_rk,
                "n_rank_calls": count_call(ast, "RANK"),
                "n_tsrank_calls": count_call(ast, "TSRANK"),
                "n_corr_calls": count_call(ast, "CORR"),
                "has_rank_in_corr_or_reg": has_rank_in_corr(ast),
                "has_pow": has_pow_op(ast),
                "pow_base_domain_safe": pow_bases_ok,
                "n_log": count_call(ast, "LOG"),
                "has_self": contains_id(ast, "SELF"),
                "literal_vwap_close_diff": find_literal_vwap_close_diff(ast),
                "price_mix_additive": find_price_mix_additive(ast),
            },
            "official_min30_n5_valid_rate": {
                "caliber1": r(np.mean(np.isfinite(m1o[t0:])), 8),
                "caliber2": r(np.mean(np.isfinite(m2o[t0:])), 8),
                "caliber3": r(np.mean(np.isfinite(m3o[t0:])), 8),
                "official_eq_override_on_caliber1": off_eq_ov_for_1,
            },
            "pairs_override_diag": {
                "1_vs_2": m_1_2,
                "1_vs_3": m_1_3,
                "2_vs_3": pair_metrics(m2v, m3v, t0, N),
                "1_vs_3local": m_1_3l,
            },
            "official_nonrank_pairs": official_pair,
            "official_nonrank_class_2_vs_1": official_cls_2,
            "official_nonrank_class_3_vs_1": official_cls_3,
            "class_2_vs_1_override": cls_2,
            "class_3_vs_1_override": cls_3,
            "class_3local_vs_1_override": cls_3l,
        })

    # Global classification summaries
    cls_summary = {}
    for ck in ("class_2_vs_1_override", "class_3_vs_1_override", "class_3local_vs_1_override"):
        cls_summary[ck] = summarize_classes(factor_results, ck)
        # split by has_rank
        hr_items = [x for x in factor_results if x["ast"]["has_rank"]]
        nr_items = [x for x in factor_results if not x["ast"]["has_rank"]]
        cls_summary[ck + "__with_rank"] = summarize_classes(hr_items, ck)
        cls_summary[ck + "__no_rank"] = summarize_classes(nr_items, ck)

    # ③-local applicability count
    n_lit_diff = sum(1 for x in factor_results if x["ast"]["literal_vwap_close_diff"])
    n_price_mix = sum(1 for x in factor_results if x["ast"]["price_mix_additive"])
    n_has_pow = [x["factor_id"] for x in factor_results if x["ast"]["has_pow"]]

    # Sanity assertions for methodology claims
    for x in factor_results:
        if x["ast"]["has_rank"]:
            assert x["official_min30_n5_valid_rate"]["caliber1"] == 0.0, f"expected RANK all NaN on N=5 official: {x['factor_id']}"

    # CSV summaries
    with (out_dir / "factor_comparison_36.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            "factor_id", "num", "has_rank", "n_rank_calls", "n_vwap_refs", "price_mix_additive", "literal_vwap_close_diff", "has_pow",
            "off_min30_valid_rate_1",
            "ts_sp_1_2", "ts_pe_1_2", "sign_1_2", "cs_sp_1_2", "cs_exact_day_1_2", "new_nan_1_2", "class_1_2",
            "ts_sp_1_3", "cs_sp_1_3", "cs_exact_day_1_3", "sign_1_3", "class_1_3",
            "cs_sp_1_3local", "ts_sp_1_3local", "class_1_3local",
        ])
        for x in factor_results:
            p12 = x["pairs_override_diag"]["1_vs_2"]
            p13 = x["pairs_override_diag"]["1_vs_3"]
            p1l = x["pairs_override_diag"]["1_vs_3local"]
            w.writerow([
                x["factor_id"], x["num"], int(x["ast"]["has_rank"]), x["ast"]["n_rank_calls"], x["ast"]["n_vwap_refs"],
                int(x["ast"]["price_mix_additive"]), int(x["ast"]["literal_vwap_close_diff"]), int(x["ast"]["has_pow"]),
                x["official_min30_n5_valid_rate"]["caliber1"],
                p12["ts_spearman_mean"], p12["ts_pearson_mean"], p12["sign_agree_mean"], p12["cs_spearman_mean"], p12["cs_exact_rank_day_rate"], p12["a_valid_b_nan_share"], x["class_2_vs_1_override"],
                p13["ts_spearman_mean"], p13["cs_spearman_mean"], p13["cs_exact_rank_day_rate"], p13["sign_agree_mean"], x["class_3_vs_1_override"],
                p1l["cs_spearman_mean"], p1l["ts_spearman_mean"], x["class_3local_vs_1_override"],
            ])

    with (out_dir / "mt_exdate_events.csv").open("w", newline="", encoding="utf-8") as f:
        keys = list(exdate_events[0].keys())
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(exdate_events)

    with (out_dir / "mt_stock_summary.csv").open("w", newline="", encoding="utf-8") as f:
        keys = [k for k, v in next(iter(per_stock_mt.values())).items() if not isinstance(v, dict)]
        w = csv.DictWriter(f, fieldnames=["stock_code"] + keys)
        w.writeheader()
        for sc, d in per_stock_mt.items():
            row = {k: d[k] for k in keys}
            row["stock_code"] = sc
            w.writerow(row)

    results = {
        "schema_version": 1,
        "issue": 415,
        "parent_map": 394,
        "title": "#415 36 个含 VWAP 的 191 因子三口径尺度对拍（qfq 折算 / 朴素 raw / 比值化）小样本预演",
        "source_lease_window_utc8": {"started_at": receipt["started_at"], "ended_at": receipt["ended_at"]},
        "provenance": {
            "formula_version": decision["formula_version"],
            "op_semantics_version": decision["op_semantics_version"],
            "formula_set_hash": decision["formula_set_hash"],
            "decision_json_commit": DECISION_COMMIT,
            "decision_json_file_sha256": sha256_file(decision_path),
            "engine_source_prototype_branch": "prototype/454-factor-domain-mvp",
            "engine_source_commit": ENGINE_COMMIT,
            "engine_local_sha256": {p.name: sha256_file(p) for p in sorted((here / "engine").glob("*.py"))},
            "engine_note": "纯计算 throwaway 原型 engine/dsl_parser 原样复制自 #454（未 import 主仓 src 或连 PG 模块）。注：原型 _rolling_corr_cov 采用 cnt==n 全非 NaN 窗口（#402 文本 CORR 描述为 pairwise non-NaN observations）；三口径共用同一引擎路径，对尺度对拍为中性影响。",
        },
        "methodology_disclosure": {
            "holdout_policy": "严禁使用 trade_date >= 2022-01-04：本次 baostock 与 PG 读取窗口上限均为 2018-12-31（含 m_t 因子历史查询 2012-01-01..2018-12-31），代码断言 max(date) < 20220104。",
            "m_t_source": "m_t 严格直接取 baostock query_adjust_factor.foreAdjustFactor（只消费该列；不读 backAdjustFactor/adjustFactor，不用 preclose 链、不用 qfq/raw 比值逐日猜 m_t）。分段常数按 dividOperateDate <= trade_date 向后填充至下一除权日。",
            "m_t_anchor_alignment": "本地 stock_daily_qfq.qfq_anchor_date = 20261201。4/5 股票 baostock m_t 与该本地 qfq 锚完全同尺度（K=1.0 精确至机器精度 2.2e-16）；600519 存在单一全窗口常数比例 K=1.0172236（K_min..K_max 相对离散 <1ppm，源于 foreAdjustFactor 6 位小数舍入与本地段乘积累积差）。仅用单一常数 K=median(close_qfq_local/(close_raw*m_t_bs)) 对齐整体锚尺度，m_t_local = K*m_t_bs；对齐后 close_raw*m_t_local 与本地 close_qfq 最大相对误差 <= 1.48e-6。",
            "unit_rule": "baostock raw amount 单位为元、volume 为股，VWAP_raw = amount/volume（元/股，绝不再乘 10000）；库内 stock_daily_qfq amount 为万元，VWAP_raw_pg = amount*10000/volume（两源重叠区 VWAP 最大相对差 < 1e-15，且 VWAP_raw 落在 raw [low,high] 内比例 = 100%）。",
            "tradestatus_and_volume0_rule": "tradestatus=0 或 volume<=0（或 ST is_st=1）不进入截面 Universe（univ=False，因子输出 NaN）；volume=0 或停牌日 VWAP 置 NaN 不做 LOCF（滚动窗口按引擎 full window 传播 NaN）。",
            "cross_section_rank_limit": "#402 ops_v1 规定 RANK 截面 N_valid<30 整截面输出 NaN（min_valid_cross_section=30）。本票深样本仅 5 票：含 RANK 的 32/36 因子在官方 min_cross_n=30 下输出 100% NaN（已实测验证 official_min30_n5_valid_rate=0），不能拿该 NaN 当真实因子失真证据。因此主因子级数值在显式研究开关 research_override_min_cross_n=True（仅将 RANK 的 min_valid 从 30 改为 1，保留 (0,1] average-tie rank 与 univ 截面掩码）下计算诊断值，并单列无 RANK 的 4 个因子（Alpha13/26/44/154）的官方非 override 结果；绝不把 override 诊断值表述为正式 gtja191_v1 输出。",
            "caliber_definitions": {
                "caliber1_qfq": "VWAP_qfq = VWAP_raw(元/股) * m_t_local，OHLC 取本地 stock_daily_qfq 的 qfq OPEN/HIGH/LOW/CLOSE（与 m_t_local 同锚，最大相对偏差 <=1.5e-6）。",
                "caliber2_raw": "VWAP_raw = amount_yuan/volume_shares 直接混入 qfq OHLC（不折算 m_t）。AMOUNT（若出现）与 VOLUME 保持 #402 原始口径不变；经 AST 核实 36 个因子无一引用 AMOUNT。",
                "caliber3_ratio": "原式 AST 中所有 VWAP 叶子替换为 (VWAP-CLOSE)/CLOSE（代入同尺度价格即 (VWAP_raw-CLOSE_raw)/CLOSE_raw，m_t 严格约掉，零 m_t 依赖），其余价格节点仍为 qfq。这是 AST 改写后的新表达式，不是原公式折算。",
                "caliber3_local_extra": "补充变体：仅把原式字面 VWAP-CLOSE 或 CLOSE-VWAP 差值子项除以 CLOSE（(VWAP-CLOSE)/CLOSE），其余 VWAP 用①折算值——用于区分“局部差值比值化”与“全叶子比值化”。两者只要改动 AST 节点语义就不属于同一 formula_version 的无修改口径。",
            },
            "why_no_fullmarket_1_cross_section_spearman": "全市场①需要非样本股的精确 m_t，而本地 qstock_test_qfq 的 stock_adjust_factor 表为空、stock_daily_raw 仅覆盖 2026-12-02..2026-12-04（属 Holdout 日期段，本票未读取其数值），本票 baostock query_adjust_factor 预算 ≤10 次仅覆盖 5 票。按纪律绝不伪造非样本股 m_t、也不用 close_qfq/close_raw 反推 m_t，因此不做全市场①②截面 Spearman 伪精确对比；全市场层面只做不需 m_t 的② VWAP_raw 相对 qfq [LOW,HIGH] 落内率精确 SQL 统计（覆盖全部 998 个交易日、约 247 万活跃股日）。",
        },
        "lease_and_api": {
            "lease_started_at": receipt["started_at"],
            "lease_ended_at": receipt["ended_at"],
            "elapsed_s": receipt["elapsed_s"],
            "lease_identity": receipt["lease_identity"],
            "lease_acquired": receipt["lease_acquired"],
            "lease_released": receipt["lease_released"],
            "release_forced": receipt["release_result"]["forced"] if receipt.get("release_result") else None,
            "post_lease_status_lock_present": receipt["post_lease_status"]["lock_present"],
            "post_lease_status_leased": receipt["post_lease_status"]["leased"],
            "budget_before": receipt["budget_before"],
            "budget_after": receipt["budget_after"],
            "protocol_actions_delta": receipt["protocol_actions_delta"],
            "logical_queries": receipt["logical_queries"],
            "throttle_policy": receipt["throttle_policy"],
            "throttle_long_term_safety_note": receipt["throttle_long_term_safety_note"],
            "adjacent_action_gap_s": receipt["adjacent_action_gap_s"],
            "query_log": [{k: v for k, v in q.items() if k != "sha256"} | {"sha256": q.get("sha256")} for q in receipt["query_log"]],
            "staging_raw_files": {k: v for k, v in receipt["staging_files"].items()},
            "action_log": receipt["action_log"],
        },
        "formula_census": {
            "n_vwap_factors": 36,
            "vwap_string_ref_count": sum(f["canonical_string"].count("VWAP") for f in vwap_factors),
            "vwap_ast_id_ref_count": total_ast_vwap_refs,
            "factor_nums": [f["num"] for f in vwap_factors],
            "factor_ids": [f["factor_id"] for f in vwap_factors],
            "n_with_cross_section_rank": sum(1 for x in factor_results if x["ast"]["has_rank"]),
            "n_without_rank": sum(1 for x in factor_results if not x["ast"]["has_rank"]),
            "no_rank_factor_ids": [x["factor_id"] for x in factor_results if not x["ast"]["has_rank"]],
            "n_with_price_mix_additive_vwap_vs_ohlc": n_price_mix,
            "price_mix_additive_factor_ids": [x["factor_id"] for x in factor_results if x["ast"]["price_mix_additive"]],
            "n_with_literal_vwap_close_diff": n_lit_diff,
            "literal_vwap_close_diff_factor_ids": [x["factor_id"] for x in factor_results if x["ast"]["literal_vwap_close_diff"]],
            "has_pow_factor_ids": n_has_pow,
            "pow_domain_safe_all": all(x["ast"]["pow_base_domain_safe"] for x in factor_results),
            "n_with_rank_in_corr_or_reg": sum(1 for x in factor_results if x["ast"]["has_rank_in_corr_or_reg"]),
            "rank_in_corr_or_reg_factor_ids": [x["factor_id"] for x in factor_results if x["ast"]["has_rank_in_corr_or_reg"]],
            "n_with_log": sum(1 for x in factor_results if x["ast"]["n_log"] > 0),
            "n_with_self": sum(1 for x in factor_results if x["ast"]["has_self"]),
            "official_min30_n5_zero_valid_for_all_rank_factors": True,
        },
        "sample_and_windows": {
            "stocks": sample_stocks,
            "panel_calendar_start_warmup": all_dates[0],
            "eval_start": EVAL_START_YMD,
            "eval_end": EVAL_END_YMD,
            "total_panel_days": T,
            "eval_days": T - t0,
            "warmup_days_before_eval": t0,
            "local_qfq_anchor_date": LOCAL_QFQ_ANCHOR,
            "universe_rule": "present & tradestatus==1 & volume>0 & is_st==0",
            "univ_valid_cells_eval_per_stock": {sc: int(univ[t0:, j].sum()) for j, sc in enumerate(codes)},
            "unit_checks": unit_checks,
        },
        "mt_and_scale": {
            "per_stock": per_stock_mt,
            "pooled_5stocks_active_eval_days": pooled_mt,
            "exdate_events": exdate_events,
            "full_market_raw_vwap_containment_pg": full_market_containment,
        },
        "classification_rules": CLASS_THRESHOLDS,
        "classification_summary": cls_summary,
        "pair_summary_override_diag": compute_pair_summary(factor_results),
        "official_nonrank_summary": compute_official_nonrank_summary(factor_results),
        "factors": factor_results,
        "input_manifest": {
            "manifest_file": "manifest.json",
            "staging_dir": str(staging),
            "files": file_hashes,
        },
    }

    (out_dir / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "ok": True,
        "out_json": str(out_dir / "results.json"),
        "cls_2": {k: v["count"] for k, v in cls_summary["class_2_vs_1_override"].items()},
        "cls_3": {k: v["count"] for k, v in cls_summary["class_3_vs_1_override"].items()},
        "cls_3l": {k: v["count"] for k, v in cls_summary["class_3local_vs_1_override"].items()},
        "n_price_mix_additive": n_price_mix,
        "n_lit_diff": n_lit_diff,
        "pooled_mt": pooled_mt,
        "fm_overall_in_rate": full_market_containment["overall_in_qfq_range_rate"],
        "ratio_identity_max_abs_diff": max_ratio_identity_diff,
    }, ensure_ascii=False, indent=2))
    return 0



def has_rank_in_corr(node) -> bool:
    """CORR/COVIANCE/REGBETA 参数子树中含截面 RANK（小截面并列常数易使 CORR 方差为 0）。"""
    if node[0] == "call":
        if node[1] in ("CORR", "COVIANCE", "REGBETA") and any(count_call(a, "RANK") > 0 for a in node[2]):
            return True
        return any(has_rank_in_corr(a) for a in node[2])
    if node[0] == "un":
        return has_rank_in_corr(node[2])
    if node[0] == "bin":
        return has_rank_in_corr(node[2]) or has_rank_in_corr(node[3])
    if node[0] == "tern":
        return any(has_rank_in_corr(x) for x in node[1:])
    return False


def _ast_provably_positive(node) -> bool:
    if node[0] == "id":
        return node[1] in ("HIGH", "LOW", "OPEN", "CLOSE", "VWAP", "VOLUME")
    if node[0] == "num":
        return float(node[1]) > 0
    if node[0] == "call":
        if node[1] == "RANK":
            return True  # RANK 值域 (0,1]（截面有有效股票时严格 > 0）
        if node[1] in ("MEAN", "SUM", "TSMAX", "MAX", "ABS") and node[2]:
            return _ast_provably_positive(node[2][0])
        return False
    if node[0] == "bin" and node[1] in ("*", "/"):
        return _ast_provably_positive(node[2]) and _ast_provably_positive(node[3])
    if node[0] == "bin" and node[1] == "+":
        return _ast_provably_positive(node[2]) and _ast_provably_positive(node[3])
    return False


def pow_bases_domain_safe(node) -> bool:
    """检查所有 ^ 幂节点定义域安全：底数严格为正（RANK∈(0,1] 或 HIGH*LOW>0 等正价表达式），任意实数指数均安全。"""
    if node[0] == "bin" and node[1] == "^":
        if not _ast_provably_positive(node[2]):
            return False
    if node[0] == "call":
        return all(pow_bases_domain_safe(a) for a in node[2])
    if node[0] == "un":
        return pow_bases_domain_safe(node[2])
    if node[0] == "bin":
        return pow_bases_domain_safe(node[2]) and pow_bases_domain_safe(node[3])
    if node[0] == "tern":
        return all(pow_bases_domain_safe(x) for x in node[1:])
    return True


def _agg_vals(vals: list, key: str) -> dict:
    arr = np.asarray([v[key] for v in vals if v.get(key) is not None], dtype=np.float64)
    if arr.size == 0:
        return {"n": 0, "mean": None, "median": None, "min": None, "max": None}
    return {"n": int(arr.size), "mean": r(np.mean(arr), 8), "median": r(np.median(arr), 8), "min": r(np.min(arr), 8), "max": r(np.max(arr), 8)}


def compute_pair_summary(items: list[dict]) -> dict:
    out = {}
    for pk in ("1_vs_2", "1_vs_3", "2_vs_3", "1_vs_3local"):
        src_items = [x for x in items if (pk != "1_vs_3local" or x["ast"]["literal_vwap_close_diff"])]
        all_p = [x["pairs_override_diag"][pk] for x in src_items]
        suff_p = [p for p in all_p if (p["n_both_valid"] >= 1000 and p["cs_days_n_ge_3"] >= 200)]
        out[pk] = {
            "all36": {k: _agg_vals(all_p, k) for k in ("ts_spearman_mean", "ts_pearson_mean", "cs_spearman_mean", "cs_exact_rank_day_rate", "sign_agree_mean", "value_close_match_rate_on_common")},
            "sufficient_subset": {"n_factors": len(suff_p), **{k: _agg_vals(suff_p, k) for k in ("ts_spearman_mean", "cs_spearman_mean", "cs_exact_rank_day_rate", "sign_agree_mean")}},
        }
    return out


def compute_official_nonrank_summary(items: list[dict]) -> dict:
    nr = [x for x in items if not x["ast"]["has_rank"]]
    out = {}
    for pk in ("1_vs_2", "1_vs_3"):
        out[pk] = {x["factor_id"]: {
            "class": x["official_nonrank_class_2_vs_1"] if pk == "1_vs_2" else x["official_nonrank_class_3_vs_1"],
            "ts_spearman_mean": x["official_nonrank_pairs"][pk]["ts_spearman_mean"],
            "ts_pearson_mean": x["official_nonrank_pairs"][pk]["ts_pearson_mean"],
            "cs_spearman_mean": x["official_nonrank_pairs"][pk]["cs_spearman_mean"],
            "sign_agree_mean": x["official_nonrank_pairs"][pk]["sign_agree_mean"],
            "value_close_match_rate_on_common": x["official_nonrank_pairs"][pk]["value_close_match_rate_on_common"],
        } for x in nr}
    return out

if __name__ == "__main__":
    raise SystemExit(main())
