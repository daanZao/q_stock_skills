#!/usr/bin/env python3
"""Issue #495 follow-up: attribute S1/S2 divergences between VT GTJA191 and qstock_factor.

Synthetic data only; zero upstream/network/PG access; no bytecode writes to read-only trees.
Depends on compare_gtja191.py helpers (same directory).

Usage:
  PYTHONDONTWRITEBYTECODE=1 /tmp/venv-495/bin/python verify_divergence_causes.py \
      --vt-root /tmp/vt-src-495/agent \
      --our-src /tmp/read-487-b/src \
      --prior-results /tmp/wt-495/files/research-495/gtja191_comparison_results.json \
      --out /tmp/wt-495/files/research-495/divergence_attribution.json
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import importlib
import json
from pathlib import Path

import numpy as np
import pandas as pd


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vt-root", default="/tmp/vt-src-495/agent")
    ap.add_argument("--our-src", default="/tmp/read-487-b/src")
    ap.add_argument("--prior-results", default="/tmp/wt-495/files/research-495/gtja191_comparison_results.json")
    ap.add_argument("--out", default="/tmp/wt-495/files/research-495/divergence_attribution.json")
    args = ap.parse_args()

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import compare_gtja191 as cg

    cg.install_vt_config_stub()
    sys.path.insert(0, args.vt_root)
    sys.path.insert(0, args.our_src)

    from qstock_factor.domain import ops as our_ops
    from qstock_factor.domain.ast_parser import lookback_slots, parse_formula
    from qstock_factor.domain.engine import FactorInputArrays, compute_factors
    from qstock_factor.domain.formula_registry import default_formula_registry
    from qstock_factor.domain.price_scale import build_common_price_base, compute_vwap_raw
    from src.factors import base as vt_base
    from src.factors import registry as vt_registry

    prior = json.loads(Path(args.prior_results).read_text())
    our_reg = default_formula_registry()
    vt_reg = vt_registry.Registry(zoo_root=Path(args.vt_root) / "src/factors/zoo")
    def meta_of(aid: str) -> dict:
        m = vt_reg.get(aid).meta
        return m if isinstance(m, dict) else m.model_dump()
    canon_by_num: dict[int, str] = {}
    adj_group_by_num: dict[int, str] = {}
    sample_map = {r["num"]: r for r in prior["S1_clean"]["non_near_exact_factors"]}
    for num in range(1, 192):
        r = sample_map.get(num)
        if r is not None and "canonical_string" in r:
            canon_by_num[num] = r["canonical_string"]
    # Read canonical JSON directly for exact strings.
    data_dir = Path(args.our_src) / "qstock_factor/data"
    canon_json = json.loads((data_dir / "gtja191_v1_canonical_formulas.json").read_text())
    f_list = canon_json["factors"] if isinstance(canon_json, dict) and "factors" in canon_json else canon_json
    for row in f_list:
        canon_by_num[int(row["num"])] = row["canonical_string"]
        adj_group_by_num[int(row["num"])] = row.get("adjudication_group", "")

    out: dict = {}

    # 1. Warmup +1 eight nums and lookback semantics.
    warm_diff_8 = []
    for num in range(1, 192):
        aid = f"gtja191_{num:03d}"
        meta = meta_of(aid)
        lb = max(lookback_slots(parse_formula(canon_by_num[num])), 0)
        if meta["min_warmup_bars"] != lb + 1:
            warm_diff_8.append({
                "num": num,
                "vt_min_warmup_bars": meta["min_warmup_bars"],
                "our_lookback_plus_1": lb + 1,
                "canonical": canon_by_num[num],
                "vt_formula_latex": meta["formula_latex"],
                "vt_notes": meta.get("notes", "")[:400],
            })
    out["warmup_plus1_8_factors"] = warm_diff_8

    # Raw first-finite vs meta min_warmup summary.
    raw_ff = prior.get("vt_raw_first_finite_vs_meta_min_warmup", {})
    out["vt_raw_first_finite_summary"] = {
        k: v for k, v in raw_ff.items() if k not in ("rows", "details", "items")
    } if isinstance(raw_ff, dict) else {"type": str(type(raw_ff))}

    # operator_semantics authoritative text for key operators.
    payload = json.loads((data_dir / "gtja191_v1_formula_set_payload.json").read_text())
    op_sem = payload.get("operator_semantics", {})
    out["our_operator_semantics_excerpt"] = {k: op_sem.get(k) for k in ("RANK", "FILTER", "HIGHDAY_LOWDAY", "POW", "SMA", "CORR", "NAN", "BOOL", "MISC") if k in op_sem}

    # 2. Build S1 and S2 panels (exact same construction as compare_gtja191.py).
    T, N = 680, 40
    base_syn = cg.make_synthetic_base(T, N)
    all_ids = [f"Alpha{i}" for i in range(1, 192)]

    def build_variant(mode: str):
        b = base_syn
        raw_open = b["raw_open"].copy()
        raw_high = b["raw_high"].copy()
        raw_low = b["raw_low"].copy()
        raw_close = b["raw_close"].copy()
        volume = b["volume"].copy()
        amount_wan = b["amount_wan"].copy()
        m_common = np.ones((T, N), dtype=np.float64)
        tradestatus = np.ones((T, N), dtype=np.float64)
        universe_mask = np.ones((T, N), dtype=bool)
        if mode in ("S2", "S2a_susp_only", "S2b_jump_only"):
            rng = np.random.default_rng(995)
            for col in range(N):
                t = 260
                while t < T:
                    if rng.random() < 0.035:
                        run = int(rng.integers(1, 6))
                        tradestatus[t : t + run, col] = 0.0
                        volume[t : t + run, col] = 0.0
                        amount_wan[t : t + run, col] = 0.0
                        if rng.random() < 0.5:
                            for arr in (raw_open, raw_high, raw_low, raw_close):
                                arr[t : t + run, col] = arr[t - 1, col]
                        else:
                            for arr in (raw_open, raw_high, raw_low, raw_close):
                                arr[t : t + run, col] = np.nan
                        t += run
                    t += 1
            for col in range(N):
                for _ in range(3):
                    t_jump = int(rng.integers(260, T - 5))
                    factor_drop = float(rng.uniform(0.55, 0.95))
                    m_common[:t_jump, col] *= factor_drop
            universe_mask = tradestatus != 0.0

        if mode == "S2a_susp_only":
            m_common = np.ones((T, N), dtype=np.float64)
        elif mode == "S2b_jump_only":
            raw_open = b["raw_open"].copy()
            raw_high = b["raw_high"].copy()
            raw_low = b["raw_low"].copy()
            raw_close = b["raw_close"].copy()
            volume = b["volume"].copy()
            amount_wan = b["amount_wan"].copy()
            tradestatus = np.ones((T, N), dtype=np.float64)
            universe_mask = np.ones((T, N), dtype=bool)

        vwap_raw = compute_vwap_raw(amount_wan, volume, amount_unit="wan_yuan", tradestatus=tradestatus)
        preclose = np.vstack([raw_close[:1], raw_close[:-1]])
        preclose[0] = np.nan
        inp = FactorInputArrays(
            raw_open=raw_open, raw_high=raw_high, raw_low=raw_low, raw_close=raw_close,
            m_common=m_common, volume=volume, amount_wan=amount_wan,
            preclose_raw=preclose, tradestatus=tradestatus, universe_mask=universe_mask,
            bench_close=b["bench_close"], bench_open=b["bench_open"],
            mkt=b["mkt"], smb=b["smb"], hml=b["hml"],
            stock_codes=[f"600{i:03d}.SH" for i in range(N)], trade_dates=b["trade_dates"],
        )
        common = build_common_price_base(
            raw_open=raw_open, raw_high=raw_high, raw_low=raw_low, raw_close=raw_close,
            vwap_raw=vwap_raw, m_common=m_common, volume=volume, amount_wan=amount_wan, tradestatus=tradestatus,
        )
        idx, cols = b["index"], b["cols"]
        u_mask = np.asarray(universe_mask, dtype=bool)
        def df(a):
            return pd.DataFrame(np.asarray(a, dtype=np.float64), index=idx, columns=cols).where(u_mask)
        vt_panel = {
            "open": df(common["OPEN"]), "high": df(common["HIGH"]),
            "low": df(common["LOW"]), "close": df(common["CLOSE"]),
            "vwap": df(common["VWAP"]), "volume": df(volume), "amount": df(amount_wan),
            "benchmark_close": df(np.broadcast_to(b["bench_close"][:, None], (T, N))),
            "sector": pd.DataFrame(b["sector"], index=idx, columns=cols).where(u_mask),
            "mkt_ret": df(np.broadcast_to(b["mkt"][:, None], (T, N))),
            "mkt": df(np.broadcast_to(b["mkt"][:, None], (T, N))),
            "smb": df(np.broadcast_to(b["smb"][:, None], (T, N))),
            "hml": df(np.broadcast_to(b["hml"][:, None], (T, N))),
        }
        return inp, vt_panel

    def summarize_pair(ours_by_num: dict[int, np.ndarray], vt_by_num: dict[int, np.ndarray]) -> dict:
        cats = {"near_exact_numeric": [], "xs_sp_ge_0.995_mask_ge_0.98": [], "xs_sp_ge_0.90": [], "low_or_sign": []}
        details = {}
        for num, o in sorted(ours_by_num.items()):
            v = vt_by_num[num]
            m = cg.pairwise_metrics(o, v, t_start=300)["tail"]
            rel = m.get("rel_err_p99")
            ma = m["mask_agree_frac"]
            xs = m.get("xs_spearman_mean_sampled") or 0.0
            if rel is not None and rel < 1e-7 and ma >= 0.9999:
                c = "near_exact_numeric"
            elif abs(xs) >= 0.995 and ma >= 0.98:
                c = "xs_sp_ge_0.995_mask_ge_0.98"
            elif abs(xs) >= 0.90:
                c = "xs_sp_ge_0.90"
            else:
                c = "low_or_sign"
            cats[c].append(num)
            details[num] = {"cls": c, "mask_agree": round(ma, 4), "rel_p99": rel, "xs_sp": None if m.get("xs_spearman_mean_sampled") is None else round(xs, 4), "ours_only": m["ours_only_finite"], "vt_only": m["vt_only_finite"]}
        return {"counts": {k: len(v) for k, v in cats.items()}, "nums": cats, "per_num": details}

    def run_vt_raw(nums: list[int], vt_panel: dict, u_mask: np.ndarray) -> dict[int, np.ndarray]:
        res = {}
        for num in nums:
            mod = importlib.import_module(f"src.factors.zoo.gtja191.alpha_{num:03d}")
            arr = mod.compute(vt_panel).to_numpy(dtype=np.float64)
            res[num] = np.where(u_mask, arr, np.nan)
        return res

    s1_inp, s1_vt_panel = build_variant("S1")
    s1_nums_31 = [r["num"] for r in prior["S1_clean"]["non_near_exact_factors"]]
    s1_ours_default = compute_factors(s1_inp, [f"Alpha{num}" for num in s1_nums_31], 0, T, registry=our_reg).values
    s1_ours_default = {num: s1_ours_default[f"Alpha{num}"] for num in s1_nums_31}
    s1_vt = run_vt_raw(s1_nums_31, s1_vt_panel, np.ones((T, N), dtype=bool))

    orig_rank_cs = our_ops.rank_cs
    def rank_cs_min1(x, min_valid=30, universe_mask=None):
        return orig_rank_cs(x, min_valid=1, universe_mask=universe_mask)

    our_ops.rank_cs = rank_cs_min1
    try:
        r_m1 = compute_factors(s1_inp, [f"Alpha{num}" for num in s1_nums_31], 0, T, registry=our_reg).values
        s1_ours_min1 = {num: r_m1[f"Alpha{num}"] for num in s1_nums_31}
    finally:
        our_ops.rank_cs = orig_rank_cs

    out["S1_min_valid_rank_floor_test"] = {
        "default_min30_on_31": summarize_pair(s1_ours_default, s1_vt)["counts"],
        "patched_min1_on_31_counts": summarize_pair(s1_ours_min1, s1_vt)["counts"],
        "patched_min1_per_num": summarize_pair(s1_ours_min1, s1_vt)["per_num"],
        "note": "Only changes cross-sectional RANK min_valid floor (30->1); no other operator touched. Remaining non-near-exact here are NOT caused by min_valid=30.",
    }

    s2_inp, s2_vt_panel = build_variant("S2")
    s2a_inp, s2a_vt_panel = build_variant("S2a_susp_only")
    s2b_inp, s2b_vt_panel = build_variant("S2b_jump_only")

    near_s1_nums = set(range(1, 192)) - set(s1_nums_31)
    new_diverged_s2 = [r["num"] for r in prior["S2_frictions"]["non_near_exact_factors"] if r["num"] in near_s1_nums]
    out["s2_newly_diverged_from_s1_near_exact_nums"] = new_diverged_s2

    scen_summary = {}
    for name, inp_v, vp_v in [
        ("S2_full_frictions", s2_inp, s2_vt_panel),
        ("S2a_suspension_only_m1", s2a_inp, s2a_vt_panel),
        ("S2b_corporate_action_jump_only", s2b_inp, s2b_vt_panel),
    ]:
        u_mask = np.asarray(inp_v.universe_mask, dtype=bool)
        vt_vals = run_vt_raw(new_diverged_s2, vp_v, u_mask)
        ids_sub = [f"Alpha{n}" for n in new_diverged_s2]
        r_def = compute_factors(inp_v, ids_sub, 0, T, registry=our_reg).values
        ours_def = {n: r_def[f"Alpha{n}"] for n in new_diverged_s2}
        s_def = summarize_pair(ours_def, vt_vals)
        our_ops.rank_cs = rank_cs_min1
        try:
            r_m1 = compute_factors(inp_v, ids_sub, 0, T, registry=our_reg).values
            ours_m1 = {n: r_m1[f"Alpha{n}"] for n in new_diverged_s2}
        finally:
            our_ops.rank_cs = orig_rank_cs
        s_m1 = summarize_pair(ours_m1, vt_vals)
        scen_summary[name] = {
            "subset_size": len(new_diverged_s2),
            "subset_is": "87 factors near-exact in S1 (reproducible baseline); other 104 baseline factors kept fixed.",
            "default_min30_counts": s_def["counts"],
            "patched_min1_counts": s_m1["counts"],
            "per_num_default": s_def["per_num"],
            "per_num_min1": s_m1["per_num"],
        }

    # Also check: how many of ALL 191 are near-exact in S2a / S2b / S2 with min1 (full run once per variant for completeness on S2a and S2b)?
    full_scen = {}
    for name, inp_v, vp_v in [
        ("S2a_susp_only_all191", s2a_inp, s2a_vt_panel),
        ("S2b_jump_only_all191", s2b_inp, s2b_vt_panel),
    ]:
        u_mask = np.asarray(inp_v.universe_mask, dtype=bool)
        our_res = compute_factors(inp_v, all_ids, 0, T, registry=our_reg)
        ours_map = {i: our_res.values[f"Alpha{i}"] for i in range(1, 192)}
        vt_map = run_vt_raw(list(range(1, 192)), vp_v, u_mask)
        full_scen[name] = summarize_pair(ours_map, vt_map)
        # Del lists huge per_num trimmed below
    for k in full_scen:
        out[k] = {"counts": full_scen[k]["counts"], "non_near_exact_nums": [n for n in range(1, 192) if full_scen[k]["per_num"][n]["cls"] != "near_exact_numeric"]}
    out["s2_subset_decomposition"] = scen_summary

    # 3. Specific algebraic/structural identities.
    ident = {}
    # Alpha8: affine shift per row?
    o8 = compute_factors(s1_inp, ["Alpha8"], 0, T, registry=our_reg).values["Alpha8"][300:]
    v8 = run_vt_raw([8], s1_vt_panel, np.ones((T, N), dtype=bool))[8][300:]
    diff8 = o8 - v8
    both8 = np.isfinite(o8) & np.isfinite(v8)
    row_spread8 = np.nanmax(diff8[both8.reshape(o8.shape)] if False else np.where(both8, diff8, np.nan), axis=1)
    ident["alpha8_affine_shift"] = {
        "ours_minus_vt_row_std_max": float(np.nanmax(np.nanstd(np.where(both8, diff8, np.nan), axis=1))),
        "ours_minus_vt_overall_min_max_mean": [float(np.nanmin(diff8)), float(np.nanmax(diff8)), float(np.nanmean(diff8))],
        "mean_shift_expected_N_or_N+1": [N, N + 1],
    }
    # Alpha154 unique values
    o154 = compute_factors(s1_inp, ["Alpha154"], 0, T, registry=our_reg).values["Alpha154"][300:]
    v154 = run_vt_raw([154], s1_vt_panel, np.ones((T, N), dtype=bool))[154][300:]
    b154 = np.isfinite(o154) & np.isfinite(v154)
    ident["alpha154_values"] = {
        "ours_unique_tail": np.unique(o154[np.isfinite(o154)]).tolist(),
        "vt_unique_tail": np.unique(v154[np.isfinite(v154)]).tolist(),
        "ours_equals_neg_vt_on_both_finite_frac": float(np.mean(np.isclose(o154[b154], -v154[b154]))) if b154.any() else None,
    }
    # Alpha113 CORR(...,2) degeneracy
    cl = s1_inp.raw_close
    vv = s1_inp.volume
    m2_ours = our_ops.corr(cl, vv, 2)[300:]
    m2_vt = vt_base.ts_corr(pd.DataFrame(cl), pd.DataFrame(vv), 2).to_numpy()[300:]
    pos2 = m2_ours[m2_ours > 0]
    neg2 = m2_ours[m2_ours < 0]
    ident["alpha113_two_point_corr"] = {
        "pos_cluster_min_max": [float(pos2.min()), float(pos2.max())] if pos2.size else None,
        "neg_cluster_min_max": [float(neg2.min()), float(neg2.max())] if neg2.size else None,
        "distinct_values_if_rounded_to_6_decimals": int(np.unique(np.round(m2_ours, 6)).size),
        "ours_vs_vt_corr2_max_abs_diff": float(np.nanmax(np.abs(m2_ours - m2_vt))),
        "corr2_value_signs_agree_frac": float(np.mean(np.sign(m2_ours[np.isfinite(m2_ours) & np.isfinite(m2_vt)]) == np.sign(m2_vt[np.isfinite(m2_ours) & np.isfinite(m2_vt)]))),
    }
    # Alpha75 VT ignores benchmark_close in panel
    import src.factors.zoo.gtja191.alpha_075 as a75
    m_vt_base = vt_base.benchmark_close(s1_vt_panel)
    p_a = dict(s1_vt_panel)
    p_b = dict(s1_vt_panel)
    p_b["benchmark_close"] = pd.DataFrame(np.random.default_rng(7).normal(100, 50, (T, N)), index=m_vt_base.index, columns=m_vt_base.columns)
    v_a = a75.compute(p_a).to_numpy()
    v_b = a75.compute(p_b).to_numpy()
    ident["alpha75_vt_benchmark_source"] = {
        "vt_alpha75_identical_under_completely_different_benchmark_close": bool(np.allclose(v_a, v_b, equal_nan=True)),
        "ours_canonical_uses_bench_open_and_bench_close": canon_by_num[75],
        "vt_formula_latex": meta_of("gtja191_075")["formula_latex"],
    }

    out["algebraic_identities"] = ident
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    print("Wrote", args.out)
    print("S1 patched min1 counts on 31:", out["S1_min_valid_rank_floor_test"]["patched_min1_on_31_counts"])
    for k, v in out["s2_subset_decomposition"].items():
        print(k, "min30:", v["default_min30_counts"], "min1:", v["patched_min1_counts"])
    for k in ("S2a_susp_only_all191", "S2b_jump_only_all191"):
        print(k, out[k]["counts"])
    print("warmup 8 nums:", [r["num"] for r in out["warmup_plus1_8_factors"]])
    print("identities:", json.dumps(ident, ensure_ascii=False, indent=2)[:3000])


if __name__ == "__main__":
    main()
