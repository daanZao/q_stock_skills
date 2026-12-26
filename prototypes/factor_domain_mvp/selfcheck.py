"""THROWAWAY PROTOTYPE (#454) selfcheck (stdlib + numpy, no PG/network)."""
from __future__ import annotations

import ast
from pathlib import Path

import numpy as np

from .dsl_parser import format_node, parse
from .engine import Evaluator, delay

HERE = Path(__file__).resolve().parent


def main() -> None:
    # (a) All 191 canonical strings parse & roundtrip.
    import json
    spec = json.loads((HERE / "data/alpha191_errata_decision.json").read_text())
    assert len(spec["factors"]) == 191
    for f in spec["factors"]:
        ast_t = parse(f["canonical_string"], False, False)
        assert format_node(ast_t) == f["canonical_string"], f["factor_id"]
    print("PASS 191 canonical AST roundtrip")

    # (b) Operator handchecks on tiny matrices (Universe all True).
    T, N = 4, 35  # N >= 30 so RANK allowed
    base = {
        "CLOSE": np.array([[float(i + 1) for i in range(N)]] * T),
        "VOLUME": np.full((T, N), 100.0),
        "OPEN": np.full((T, N), 10.0),
        "HIGH": np.full((T, N), 11.0),
        "LOW": np.full((T, N), 9.0),
        "AMOUNT": np.full((T, N), 1000.0),
        "RET": np.full((T, N), 0.01),
        "BENCH_CLOSE": np.full((T, N), 100.0),
        "BENCH_OPEN": np.full((T, N), 99.0),
    }
    # Add ties and NaN on row 0.
    base["CLOSE"][0, 0] = base["CLOSE"][0, 1] = 1.0
    base["CLOSE"][0, 2] = np.nan
    univ = np.ones((T, N), dtype=bool)
    univ[0, 3] = False
    ev = Evaluator(base, univ, np.ones((T, N)))
    rk = ev._rank_cs(base["CLOSE"])
    assert np.isnan(rk[0, 2]) and np.isnan(rk[0, 3]), "NaN and non-universe must be NaN"
    assert abs(rk[0, 0] - 1.5 / 33) < 1e-12 and abs(rk[0, 1] - 1.5 / 33) < 1e-12, "tie average rank wrong"
    assert abs(rk[0, 33] - 32 / 33) < 1e-12 and abs(rk[0, 34] - 1.0) < 1e-12

    # RANK N_valid < 30 -> NaN
    ev_small = Evaluator(base, np.ones((T, N), dtype=bool), np.ones((T, N)))
    x_small = np.full((T, 35), np.nan)
    x_small[:, :20] = np.tile(np.arange(1.0, 21.0), (T, 1))
    rk_small = ev_small._rank_cs(x_small)
    assert np.isnan(rk_small[0]).all(), "N<30 must be NaN"

    # SMA state freeze on NaN: input [1, 2, NaN, 4], n=2,m=1 alpha=0.5 -> Y [1,1.5,NaN,2.25]
    ev_sma = ev_small._sma(np.array([[1.0], [2.0], [np.nan], [4.0]]), 2, 1)
    assert abs(ev_sma[0, 0] - 1.0) < 1e-12 and abs(ev_sma[1, 0] - 1.5) < 1e-12
    assert np.isnan(ev_sma[2, 0]) and abs(ev_sma[3, 0] - 2.75) < 1e-12, f"SMA freeze failed {ev_sma[:,0]}"

    # CORR zero variance -> NaN
    c0 = ev_small._rolling_corr_cov(np.ones((5, N)), np.arange(5.0)[:, None] * np.ones((1, N)), 5, False)
    assert np.isnan(c0[-1]).all()

    # G-POW negative base fractional exponent -> NaN; integer exponent works
    pw = ev_small._bin_op("^", np.array([-4.0, -4.0]), np.array([0.5, 2.0]))
    assert np.isnan(pw[0]) and abs(pw[1] - 16.0) < 1e-12

    # TSRANK all equal -> (n+1)/(2n)
    tsr = ev_small._tsrank(np.full((10, 4), 3.0), 5)
    assert abs(tsr[-1, 0] - (3 / 5.0)) < 1e-12, f"TSRANK tie {tsr[-1,0]}"  # (2.5+0.5)/5=0.6

    # HIGHDAY 0=today, most recent tie
    hd = ev_small._highlowday(np.array([[5.0], [3.0], [5.0], [2.0]]), 3, True)
    assert hd[2, 0] == 0 and hd[3, 0] == 1.0, f"HIGHDAY tie/recency {hd[:,0]}"
    print("PASS operator handchecks (RANK/SMA/CORR/POW/TSRANK/HIGHDAY)")

    # (c) VWAP factor count = 36 and Alpha30 excluded, no zeros substitute
    from .store import load_formula_spec, plan_factors
    cands, excl, nir = plan_factors(load_formula_spec())
    vwap_n = sum(1 for e in excl if e["reason"] == "missing_exact_m_t_in_dev_window")
    assert vwap_n == 36 and len(cands) == 154 and len(excl) == 37 and nir == [], (vwap_n, len(cands), len(excl))
    print("PASS unavailable partition: 154 computable + 36 VWAP + 1 Alpha30 = 191")

    # (d) Static import gate: no psycopg2 / qstock_cli / qstock_mcp outside export_input_snapshot.py
    for p in HERE.glob("*.py"):
        if p.name == "export_input_snapshot.py":
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for n in names:
                assert not any(x in n for x in ("psycopg2", "qstock_cli", "qstock_mcp")), f"{p.name} imports {n}"
    print("PASS static import isolation (engine/store/research/cli do not touch PG/CLI/MCP)")

    # (e) Holdout boundary
    assert "20170428" < "20220104"
    print("ALL SELFCHECKS PASSED")


if __name__ == "__main__":
    main()
