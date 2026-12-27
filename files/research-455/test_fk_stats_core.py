"""Deterministic unit tests (stdlib unittest) for #455 fk_stats_core.

Run with research venv (no pytest required):
  python -m unittest discover -s files/research-455 -p 'test_*.py' -v
"""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fk_stats_core import (
    SKIP_BOUNDARY_FORWARD_RETURN,
    SKIP_DEGENERATE_RESIDUAL_STD,
    SKIP_INSUFFICIENT_CROSS_SECTION,
    SKIP_OK,
    bh_adjusted_qvalues,
    connected_components_stats,
    corr_distribution_summary,
    forward_return_matrix,
    greedy_dedup_selection,
    industry_fwl_factor_return,
    lstsq_reference_fk,
    pairwise_corr_matrices,
    single_factor_metrics,
)


class TestIndustryFWL(unittest.TestCase):
    def test_matches_lstsq_and_rank_deficient_z(self):
        rng = np.random.default_rng(45501)
        # Structured comparison including rank-deficient Z (absent group column) & singleton group
        for mode in ("spec_recommended_zresid", "report_literal_raw_resid"):
            T2, N2 = 8, 360
            g2 = np.tile(rng.integers(0, 37, size=N2), (T2, 1))
            u2 = rng.random((T2, N2)) > 0.03
            time_ok = np.ones(T2, dtype=bool)
            x_mat = np.empty((T2, N2))
            r_mat = np.empty((T2, N2))
            for t in range(T2):
                g2[t][0] = 38  # singleton group
                if t % 2 == 1:
                    g2[t][g2[t] == 30] = 5  # group 30 absent on odd t -> rank_z < 39
                x_mat[t] = 1e5 + rng.exponential(2.0, size=N2) + rng.normal(0, 0.5, size=N2)
                x_mat[t][7] = 1e5 + 5e4  # heavy outlier for winsor
                x_mat[t][rng.random(N2) < 0.1] = np.nan
                r_mat[t] = 0.002 * np.sin(x_mat[t] * 0.001) + rng.normal(0, 0.01, N2)
                r_mat[t][rng.random(N2) < 0.07] = np.nan
            out = industry_fwl_factor_return(x_mat, r_mat, g2, u2, time_ok, scale_mode=mode)
            n_compared = 0
            for t in range(T2):
                S = u2[t] & np.isfinite(x_mat[t]) & np.isfinite(r_mat[t])
                self.assertEqual(out["n_cross_section"][t], int(S.sum()))
                Z = np.zeros((int(S.sum()), 39))
                Z[np.arange(int(S.sum())), g2[t][S]] = 1.0
                rk = int(np.linalg.matrix_rank(Z))
                self.assertEqual(int(out["rank_z"][t]), rk)
                ref = lstsq_reference_fk(x_mat[t][S], r_mat[t][S], g2[t][S], scale_mode=mode)
                self.assertEqual(out["skip_reason"][t], SKIP_OK)
                self.assertIsNotNone(ref["f_k"])
                self.assertAlmostEqual(out["f_k"][t], ref["f_fwl"], delta=1e-8)
                # zresid scale changes coefficient unless std_u==1; FWL reference matches exact slope
                if mode == "report_literal_raw_resid":
                    self.assertAlmostEqual(out["f_k"][t], ref["f_k"], delta=1e-8)
                else:
                    # ref['f_fwl'] computed on u/std_u -> same as f_k on u_z in [Z, u_z]
                    self.assertAlmostEqual(ref["f_k"], ref["f_fwl"], delta=1e-9)
                    self.assertAlmostEqual(out["f_k"][t], ref["f_k"], delta=1e-9)
                n_compared += 1
            self.assertEqual(n_compared, T2)

    def test_lstsq_survives_collinearity_where_inv_fails(self):
        # Negative control (test-only demonstration of #396 rule): X'X singular -> inv fails / wrong.
        rng = np.random.default_rng(7)
        n = 300
        g = rng.integers(0, 3, size=n)
        Z3 = np.zeros((n, 3))
        Z3[np.arange(n), g] = 1.0
        Zbad = np.column_stack([Z3, Z3[:, 0] + Z3[:, 1] - Z3[:, 2], np.zeros(n)])  # exact collinearity + zero col
        y = Zbad @ np.array([0.1, -0.2, 0.3, 0.5, 0.0])  # exact fit -> true residual == 0
        beta_ls = np.linalg.lstsq(Zbad, y, rcond=None)[0]
        resid_ls = float(np.max(np.abs(y - Zbad @ beta_ls)))
        self.assertLess(resid_ls, 1e-10)
        with self.assertRaises(np.linalg.LinAlgError):
            np.linalg.inv(Zbad.T @ Zbad)  # test-only negative control

    def test_scale_invariance_and_extreme_1e200_overflow_safety(self):
        rng = np.random.default_rng(2027)
        T, N = 5, 400
        gids = np.tile(rng.integers(0, 39, size=N), (T, 1))
        univ = rng.random((T, N)) > 0.05
        time_ok = np.ones(T, dtype=bool)
        x_base = rng.normal(0.0, 1.0, size=(T, N))
        x_base[rng.random((T, N)) < 0.05] = np.nan
        x_huge = x_base * 1e200  # squares would overflow float64 (1e400 -> inf) without scaling
        x_tiny = x_base * 1e-8
        r = rng.normal(0.0, 0.02, size=(T, N))
        a = industry_fwl_factor_return(x_base, r, gids, univ, time_ok, scale_mode="spec_recommended_zresid")
        b = industry_fwl_factor_return(x_huge, r, gids, univ, time_ok, scale_mode="spec_recommended_zresid")
        c = industry_fwl_factor_return(x_tiny, r, gids, univ, time_ok, scale_mode="spec_recommended_zresid")
        self.assertTrue(np.all(np.isfinite(b["f_k"])))
        self.assertTrue(np.all(np.isfinite(c["f_k"])))
        np.testing.assert_allclose(a["f_k"], b["f_k"], rtol=1e-11, atol=1e-13, equal_nan=True)
        np.testing.assert_allclose(a["f_k"], c["f_k"], rtol=1e-11, atol=1e-13, equal_nan=True)
        # Raw residual slope on x*1e200 should equal slope on x divided by 1e200 (no overflow to NaN)
        ar = industry_fwl_factor_return(x_base, r, gids, univ, time_ok, scale_mode="report_literal_raw_resid")
        br = industry_fwl_factor_return(x_huge, r, gids, univ, time_ok, scale_mode="report_literal_raw_resid")
        self.assertTrue(np.all(np.isfinite(br["f_k"])))
        np.testing.assert_allclose(ar["f_k"] * 1e-200, br["f_k"], rtol=1e-10, atol=1e-25, equal_nan=True)
        # Brute-force lstsq reference also scale-safe and matching production f_k at 1e200 scale
        for mode, prod in (("spec_recommended_zresid", b["f_k"]), ("report_literal_raw_resid", br["f_k"])):
            for t in range(T):
                S = univ[t] & np.isfinite(x_huge[t]) & np.isfinite(r[t])
                ref = lstsq_reference_fk(x_huge[t][S], r[t][S], gids[t][S], scale_mode=mode)
                self.assertIsNotNone(ref["f_k"])
                self.assertAlmostEqual(prod[t], ref["f_k"], delta=1e-12 if mode.startswith("spec") else 1e-12 * max(1.0, abs(prod[t])))

    def test_skip_reasons(self):
        T, N = 3, 300
        g = np.arange(N) % 10
        gids = np.tile(g, (T, 1))
        univ = np.ones((T, N), dtype=bool)
        r = np.tile(np.linspace(-0.02, 0.02, N), (T, 1))
        time_ok = np.array([True, True, False])
        x = np.zeros((T, N))
        x[0] = np.arange(N, dtype=float)  # row 0 valid
        x[1] = 5.0  # constant -> degenerate residual std
        x[2] = np.arange(N, dtype=float)  # time_ok False -> boundary
        out = industry_fwl_factor_return(x, r, gids, univ, time_ok, min_n=250)
        self.assertEqual(out["skip_reason"][0], SKIP_OK)
        self.assertTrue(np.isfinite(out["f_k"][0]))
        self.assertEqual(out["skip_reason"][1], SKIP_DEGENERATE_RESIDUAL_STD)
        self.assertEqual(out["skip_reason"][2], SKIP_BOUNDARY_FORWARD_RETURN)
        # n < min_n
        out2 = industry_fwl_factor_return(x[:1, :249], r[:1, :249], gids[:1, :249], univ[:1, :249], np.array([True]), min_n=250)
        self.assertEqual(out2["skip_reason"][0], SKIP_INSUFFICIENT_CROSS_SECTION)


class TestForwardReturnAndStats(unittest.TestCase):
    def test_forward_return_formula_and_boundary(self):
        T = 10
        # Synthetic dates with 20220104 at index 6; d=2 next_open end_idx=t+3
        ymd_h = ["20211227", "20211228", "20211229", "20211230", "20211231",
                 "20220103", "20220104", "20220105", "20220106", "20220107"]
        o = np.tile(np.arange(1, 11, dtype=float)[:, None], (1, 2))
        c = o * 2.0
        R, b_ok, end_idx, _start_idx = forward_return_matrix(o, c, 2, "next_open_to_next_open", ymd_h, "20220104")
        self.assertTrue(b_ok[0])  # t=0 -> end_idx=3 -> '20211230' < '20220104'
        self.assertAlmostEqual(R[0, 0], o[3, 0] / o[1, 0] - 1.0, places=15)
        self.assertEqual(end_idx[0], 3)
        for t in range(T):
            if b_ok[t]:
                self.assertLess(ymd_h[end_idx[t]], "20220104")
                self.assertLess(end_idx[t], T)
            else:
                self.assertTrue(np.isnan(R[t]).all())
        exp_b = np.array([(t + 3 < T and ymd_h[t + 3] < "20220104") for t in range(T)])
        np.testing.assert_array_equal(b_ok, exp_b)
        self.assertEqual(int(np.sum(b_ok)), 3)  # t=0,1,2 pass; t>=3 hit Holdout endpoint cutoff
        # Pure panel-end boundary check (all dates pre-Holdout): last d+1 slots excluded
        ymd_pre = [f"202112{d:02d}" for d in range(1, 21)]
        _, b_ok2, _, _ = forward_return_matrix(o, c, 3, "next_open_to_next_open", ymd_pre, "20220104")
        self.assertEqual(int(np.sum(~b_ok2)), 4)  # end_idx=t+4 >= T=10 for t=6..9 (4 days)

    def test_ir_identities_and_hac_golden(self):
        rng = np.random.default_rng(99)
        T = 500
        f = rng.normal(0.012, 0.02, size=T)
        g_idx = np.arange(T) + 100
        for d in (1, 2, 3, 5):
            m = single_factor_metrics(f, g_idx, d)
            ir_r = m["factor_ir_report"]
            ir_s = m["factor_ir_std_scale"]
            self.assertAlmostEqual(ir_r, math.sqrt(252.0) * np.mean(f) / np.std(f, ddof=1), places=12)
            self.assertAlmostEqual(ir_s, math.sqrt(252.0 / d) * np.mean(f) / np.std(f, ddof=1), places=12)
            self.assertAlmostEqual(ir_r / ir_s, math.sqrt(d), places=12)
            # naive t on f equals naive t on f/d
            self.assertAlmostEqual(m["factor_ir_tstat_naive_report"], np.mean(f) / (np.std(f, ddof=1) / math.sqrt(T)), places=10)
            # Independent pure-Python HAC loop
            L = m["hac_bandwidth_used"]
            self.assertEqual(L, max(d - 1, math.floor(4.0 * (T / 100.0) ** (2.0 / 9.0))))
            mu = sum(float(x) for x in f) / T  # g mean = mu_f / d
            mu_g = mu / d
            g_list = [float(x) / d for x in f]
            gamma0 = sum((v - mu_g) ** 2 for v in g_list) / T
            omega = gamma0
            for j in range(1, L + 1):
                gj = sum((g_list[k] - mu_g) * (g_list[k - j] - mu_g) for k in range(j, T)) / T
                omega += 2.0 * (1.0 - j / (L + 1)) * gj
            t_expected = mu_g / math.sqrt(max(omega, 1e-30) / T)
            self.assertAlmostEqual(m["t_hac_nw"], t_expected, places=11)
            if d == 1:
                self.assertAlmostEqual(m["nonoverlap_t_median"], m["factor_ir_tstat_naive_report"], places=12)
        # non-overlap manual median/min/max for d=3
        d = 3
        m3 = single_factor_metrics(f, g_idx, d)
        ts = []
        for ph in range(d):
            sel = f[(g_idx % d) == ph] / d
            ts.append(float(np.mean(sel) / (np.std(sel, ddof=1) / math.sqrt(len(sel)))))
        self.assertAlmostEqual(m3["nonoverlap_t_median"], float(np.median(ts)), places=12)
        self.assertAlmostEqual(m3["nonoverlap_t_min"], min(ts), places=12)
        self.assertAlmostEqual(m3["nonoverlap_t_max"], max(ts), places=12)
        self.assertEqual(m3["n_phases_valid"], 3)

    def test_bh_golden(self):
        p = [0.01, 0.04, 0.03, 0.002, 0.5]
        q, m = bh_adjusted_qvalues(p)
        self.assertEqual(m, 5)
        expected = [0.025, 0.05, 0.05, 0.01, 0.5]
        for a, b in zip(q, expected):
            self.assertAlmostEqual(a, b, places=15)
        q2, m2 = bh_adjusted_qvalues([0.01, None, 0.04, float("nan")])
        self.assertEqual(m2, 2)
        self.assertAlmostEqual(q2[0], 0.02, places=15)
        self.assertIsNone(q2[1])
        self.assertAlmostEqual(q2[2], 0.04, places=15)
        self.assertIsNone(q2[3])


class TestCorrAndGreedy(unittest.TestCase):
    def test_pairwise_and_graph(self):
        rng = np.random.default_rng(123)
        n = 400
        x = rng.normal(0, 1, n)
        y = 2 * x + rng.normal(0, 0.1, n)  # corr ~ +0.997 with x
        z = -x + rng.normal(0, 0.1, n)     # corr ~ -0.997 with x
        w = rng.normal(0, 1, n)            # near 0 corr
        F = np.column_stack([x, y, z, w])
        F[:100, 0] = np.nan  # first 100 rows of col0 missing; common (0,1) = 300 >= 120
        F[:285, 3] = np.nan  # col3 with col0 overlap: rows 285..399 = 115 < 120 -> invalid pair (0,3)
        pm = pairwise_corr_matrices(F, min_overlap=120, method="pearson")
        self.assertEqual(pm["n_overlap"][0, 3], 115)
        self.assertFalse(pm["valid"][0, 3])
        self.assertTrue(pm["valid"][0, 1])
        self.assertGreater(pm["corr"][0, 1], 0.99)
        self.assertLess(pm["corr"][0, 2], -0.99)
        summ = corr_distribution_summary(pm)
        self.assertEqual(summ["pairwise_pairs_total"], 6)
        self.assertLessEqual(summ["pairwise_pairs_valid"], 5)

        # Components at xi=0.9 abs mode: {0,1,2} connected via abs corr (x~2y, x~-z), {3} singleton if valid
        cc_abs = connected_components_stats(pm["corr"], pm["valid"], 0.9, abs_mode=True)
        self.assertEqual(cc_abs["n_nodes_total"], 4)
        # Signed mode at xi=0.9: negative corr x~z does NOT link z to x (only y~x links {0,1})
        cc_pos = connected_components_stats(pm["corr"], pm["valid"], 0.9, abs_mode=False)
        self.assertGreaterEqual(cc_pos["n_components"], cc_abs["n_components"])

        # Greedy: col0 highest IR -> in abs mode excludes both col1 and col2, keeps col3 (if non-adjacent)
        irs = [2.0, 1.5, 1.0, 0.5]
        g_abs = greedy_dedup_selection(pm["corr"], pm["valid"], irs, [1, 2, 3, 4], 0.9, abs_mode=True, order_mode="signed_ir_desc")
        g_pos = greedy_dedup_selection(pm["corr"], pm["valid"], irs, [1, 2, 3, 4], 0.9, abs_mode=False, order_mode="signed_ir_desc")
        self.assertIn(1, g_abs["selected_factor_nums"])
        self.assertNotIn(2, g_abs["selected_factor_nums"])
        self.assertNotIn(3, g_abs["selected_factor_nums"])
        # Signed mode keeps col3 (factor 3, negatively correlated) alongside factor 1
        self.assertIn(3, g_pos["selected_factor_nums"])


if __name__ == "__main__":
    unittest.main()
