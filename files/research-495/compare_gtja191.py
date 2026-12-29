#!/usr/bin/env python3
"""Issue #495: Vibe-Trading GTJA191 vs qstock_factor (origin/spec/459-factor-system) comparison.

Synthetic data only; zero network/upstream calls; zero PostgreSQL access.
Both source trees are read-only: sys.dont_write_bytecode = True (also run with PYTHONDONTWRITEBYTECODE=1).

Usage:
  PYTHONDONTWRITEBYTECODE=1 /tmp/venv-495/bin/python compare_gtja191.py \
      --vt-root /tmp/vt-src-495/agent \
      --our-src /tmp/read-487-b/src \
      --out /tmp/wt-495/files/research-495/gtja191_comparison_results.json
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import ast
import hashlib
import importlib
import json
import math
import time
import types
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd


def install_vt_config_stub() -> None:
    """Stub VT's env config accessor so src.factors._backend can be imported without VT's app config."""
    if "src.config" in sys.modules and "src.config.accessor" in sys.modules:
        return
    cfg = types.ModuleType("src.config")
    acc = types.ModuleType("src.config.accessor")
    acc.get_env_config = lambda: SimpleNamespace(
        agent_tuning=SimpleNamespace(vibe_trading_disable_bottleneck=False)
    )
    cfg.accessor = acc
    sys.modules["src.config"] = cfg
    sys.modules["src.config.accessor"] = acc


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def ast_source_hash(text: str) -> str:
    tree = ast.parse(text)
    # include_attributes=False drops line/col positions; comments never enter AST anyway.
    return sha256_bytes(ast.dump(tree, include_attributes=False).encode())


def collect_panel_refs(py_path: Path) -> dict:
    """AST inspection of a VT alpha module (no import needed for static fields)."""
    text = py_path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    subscript_keys: set[str] = set()
    called_names: set[str] = set()
    import_modules: list[str] = []
    negative_shifts: list[dict] = []
    nonliteral_shifts: list[str] = []
    ewm_count = 0
    np_where_count = 0
    pandas_where_count = 0
    module_level_statements: list[str] = []

    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.ImportFrom) and node.module:
                import_modules.append(node.module)
            module_level_statements.append(type(node).__name__)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            module_level_statements.append(type(node).__name__)
        elif isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if targets in (["__alpha_meta__"], ["ALPHA_ID"]) or set(targets) <= {"__alpha_meta__", "ALPHA_ID"}:
                module_level_statements.append("Assign(meta)")
            else:
                module_level_statements.append(f"Assign({targets})")
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            module_level_statements.append("docstring")
        else:
            module_level_statements.append(type(node).__name__)

    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "panel":
            sl = node.slice
            if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
                subscript_keys.add(sl.value)
        if isinstance(node, ast.Call):
            fname = None
            if isinstance(node.func, ast.Name):
                fname = node.func.id
            elif isinstance(node.func, ast.Attribute):
                fname = node.func.attr
            if fname:
                called_names.add(fname)
            if fname == "shift":
                arg = None
                if node.args:
                    arg = node.args[0]
                else:
                    for kw in node.keywords:
                        if kw.arg == "periods":
                            arg = kw.value
                if isinstance(arg, ast.UnaryOp) and isinstance(arg.op, ast.USub) and isinstance(arg.operand, ast.Constant):
                    negative_shifts.append({"line": node.lineno, "n": -int(arg.operand.value)})
                elif isinstance(arg, ast.Constant) and isinstance(arg.value, (int, float)):
                    if arg.value < 0:
                        negative_shifts.append({"line": node.lineno, "n": arg.value})
                elif arg is None:
                    negative_shifts.append({"line": node.lineno, "n": 1, "note": "default shift(1)"})
                else:
                    nonliteral_shifts.append(f"line {node.lineno}")
            if fname == "delay" and node.args:
                a0 = node.args[1] if len(node.args) > 1 else None
                if isinstance(a0, ast.Constant) and isinstance(a0.value, (int, float)) and a0.value <= 0:
                    negative_shifts.append({"line": node.lineno, "delay_n": a0.value})
            if fname == "ewm":
                ewm_count += 1
            if fname == "where" and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "np":
                np_where_count += 1
            if fname == "where" and not (isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "np"):
                pandas_where_count += 1
    return {
        "sha256_raw": sha256_bytes(text.encode()),
        "sha256_ast_dump": ast_source_hash(text),
        "subscript_keys": sorted(subscript_keys),
        "called_names": sorted(called_names),
        "import_modules": sorted(set(import_modules)),
        "negative_shifts": negative_shifts,
        "nonliteral_shifts": nonliteral_shifts,
        "ewm_calls": ewm_count,
        "np_where_calls": np_where_count,
        "pandas_where_calls": pandas_where_count,
        "module_level_kinds": module_level_statements,
    }


def pairwise_metrics(ours: np.ndarray, vt: np.ndarray, t_start: int = 300) -> dict:
    a_full = np.asarray(ours, dtype=np.float64)
    b_full = np.asarray(vt, dtype=np.float64)
    if a_full.shape != b_full.shape:
        return {"shape_mismatch": [list(a_full.shape), list(b_full.shape)]}

    def _slice_stats(a: np.ndarray, b: np.ndarray) -> dict:
        fa, fb = np.isfinite(a), np.isfinite(b)
        both = fa & fb
        n_a = int(fa.sum())
        n_b = int(fb.sum())
        n_cells = int(a.size)
        n_both = int(both.sum())
        out = {
            "ours_finite_frac": round(n_a / n_cells, 6),
            "vt_finite_frac": round(n_b / n_cells, 6),
            "mask_agree_frac": round(float((fa == fb).mean()), 6),
            "both_finite": n_both,
            "ours_only_finite": int((fa & ~fb).sum()),
            "vt_only_finite": int((fb & ~fa).sum()),
        }
        if n_both >= 10:
            x, y = a[both], b[both]
            diff = np.abs(x - y)
            denom = np.maximum(np.maximum(np.abs(x), np.abs(y)), 1e-12)
            rel = diff / denom
            out["abs_diff_max"] = float(diff.max())
            out["rel_err_p50"] = float(np.percentile(rel, 50))
            out["rel_err_p99"] = float(np.percentile(rel, 99))
            out["rel_err_max"] = float(rel.max())
            sx, sy = x.std(), y.std()
            out["pearson"] = float(np.corrcoef(x, y)[0, 1]) if sx > 0 and sy > 0 else None
        # Mean cross-sectional Spearman rank correlation over sampled tail dates.
        rank_corrs = []
        for t in range(0, a.shape[0], 7):
            ra, rb = a[t], b[t]
            ok = np.isfinite(ra) & np.isfinite(rb)
            if ok.sum() >= 10:
                ser_a = pd.Series(ra[ok]).rank(method="average").to_numpy()
                ser_b = pd.Series(rb[ok]).rank(method="average").to_numpy()
                if ser_a.std() > 0 and ser_b.std() > 0:
                    rank_corrs.append(float(np.corrcoef(ser_a, ser_b)[0, 1]))
        out["xs_spearman_mean_sampled"] = float(np.mean(rank_corrs)) if rank_corrs else None
        return out

    return {
        "tail": _slice_stats(a_full[t_start:], b_full[t_start:]),
        "full": _slice_stats(a_full, b_full),
    }


def make_synthetic_base(T: int, N: int, seed: int = 459495) -> dict:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2010-12-22", periods=T)
    cols = [f"S{i:03d}" for i in range(N)]
    # Cross-sectionally dispersed random walks so RANK / CORR never degenerate.
    drift = rng.normal(0.0004, 0.0004, N)
    shocks = rng.normal(0, 0.018, (T, N)) + drift
    raw_close = 40.0 * np.exp(np.cumsum(shocks, axis=0)) * np.exp(rng.normal(0, 0.4, N))
    prev_c = np.vstack([raw_close[:1], raw_close[:-1]])
    raw_open = prev_c * np.exp(rng.normal(0, 0.004, (T, N)))
    hi_pad = np.abs(rng.normal(0, 0.012, (T, N))) + 0.002
    lo_pad = np.abs(rng.normal(0, 0.012, (T, N))) + 0.002
    raw_high = np.maximum(raw_open, raw_close) * (1 + hi_pad)
    raw_low = np.minimum(raw_open, raw_close) * (1 - lo_pad)
    volume = rng.uniform(2e6, 2e7, (T, N))
    vwap_raw = raw_low + (raw_high - raw_low) * rng.uniform(0.25, 0.75, (T, N))
    amount_wan = vwap_raw * volume / 10000.0
    bench_close = 3000.0 * np.exp(np.cumsum(rng.normal(0.0003, 0.011, T)))
    bench_open = np.concatenate([[bench_close[0]], bench_close[:-1]]) * np.exp(rng.normal(0, 0.002, T))
    mkt = bench_close / np.concatenate([[bench_close[0]], bench_close[:-1]]) - 1.0
    smb = rng.normal(0, 0.006, T)
    hml = rng.normal(0, 0.006, T)
    sector = np.tile(np.arange(N) % 5, (T, 1))
    return {
        "index": idx,
        "cols": cols,
        "trade_dates": [d.strftime("%Y%m%d") for d in idx],
        "raw_open": raw_open,
        "raw_high": raw_high,
        "raw_low": raw_low,
        "raw_close": raw_close,
        "volume": volume,
        "amount_wan": amount_wan,
        "bench_close": bench_close,
        "bench_open": bench_open,
        "mkt": mkt,
        "smb": smb,
        "hml": hml,
        "sector": sector,
    }


def run_comparison(vt_root: Path, our_src: Path, out_path: Path) -> dict:
    sys.path.insert(0, str(vt_root))
    sys.path.insert(0, str(our_src))
    install_vt_config_stub()

    from src.factors import audit, base, registry as vt_registry  # noqa: E402
    from qstock_factor.domain import ops as our_ops  # noqa: E402
    from qstock_factor.domain.ast_parser import iter_nodes  # noqa: E402
    from qstock_factor.domain.engine import FactorInputArrays, compute_factors  # noqa: E402
    from qstock_factor.domain.formula_registry import default_formula_registry  # noqa: E402
    from qstock_factor import constants as our_constants  # noqa: E402

    t0 = time.time()
    results: dict = {
        "meta": {
            "vt_head": "30accc2bdba99a27b91a76a8223b1df18f91ae41",
            "our_spec_branch_commit": "a95587a1d9e8479fe98cc8720227f90251f5ce4c",
            "versions": {
                "numpy": np.__version__,
                "pandas": pd.__version__,
                "bottleneck_available_in_vt": bool(base.HAS_BOTTLENECK),
            },
            "our_constants": {
                "FORMULA_VERSION": our_constants.FORMULA_VERSION,
                "OP_SEMANTICS_VERSION": our_constants.OP_SEMANTICS_VERSION,
                "ENGINE_VERSION": our_constants.ENGINE_VERSION,
                "PRICE_SCALE_POLICY_VERSION": our_constants.PRICE_SCALE_POLICY_VERSION,
            },
            "alpha_meta_field_count": len(vt_registry.AlphaMeta.model_fields),
            "alpha_meta_fields": list(vt_registry.AlphaMeta.model_fields),
        }
    }

    our_reg = default_formula_registry()
    our_defs = {d.num: d for d in our_reg}
    all_our_ids = [d.factor_id for d in sorted(our_reg, key=lambda d: d.num)]
    canon_doc = json.loads((Path(our_src) / "qstock_factor/data/gtja191_v1_canonical_formulas.json").read_text())
    adjud_group_by_num = {row["num"]: row.get("adjudication_group") for row in canon_doc["factors"]}

    vt_zoo_root = Path(base.__file__).parent / "zoo"
    gtja_dir = vt_zoo_root / "gtja191"
    py_files = sorted(gtja_dir.glob("alpha_*.py"))
    assert len(py_files) == 191, f"expected 191 VT GTJA files, got {len(py_files)}"

    vt_reg = vt_registry.Registry()  # default root resolves to exported /tmp/vt-src-495
    results["vt_zoo_summary"] = {
        "total_registered": len(vt_reg.list()),
        "zoos": {},
        "health": vt_reg.health(),
    }
    for aid in vt_reg.list():
        zoo = aid.split("_")[0]
        results["vt_zoo_summary"]["zoos"][zoo] = results["vt_zoo_summary"]["zoos"].get(zoo, 0) + 1

    # ---------------- 1. Static audit over all 191 VT GTJA files ----------------
    warmup_doc = json.loads(Path(base.__file__).with_name("warmup_contracts.json").read_text())
    warmup_contracts = warmup_doc["contracts"]
    base_sha = sha256_bytes(Path(base.__file__).read_bytes())
    results["warmup_contracts_static"] = {
        "operators_sha256": warmup_doc.get("operators_sha256"),
        "actual_base_py_sha256": base_sha,
        "operators_sha_matches_current_base_py": warmup_doc.get("operators_sha256") == base_sha,
        "total_contract_entries": len(warmup_contracts),
        "gtja191_entries": sum(1 for k in warmup_contracts if k.startswith("gtja191_")),
        "fields_in_contract_entry": sorted(next(iter(warmup_contracts.values())).keys()),
    }

    static_rows = []
    used_call_names_global: set[str] = set()
    non_base_imports = []
    purity_forbidden_hits = []
    # Mirror VT's own test_alpha_purity.py policy.
    allowed_import_roots = {"pandas", "numpy", "scipy", "src", "__future__", "typing", "math", "dataclasses"}
    forbidden_names = {
        "os", "sys", "subprocess", "socket", "urllib", "requests", "httpx", "aiohttp",
        "pathlib", "Path", "open", "eval", "exec", "compile", "__import__", "globals",
        "locals", "getattr", "setattr", "delattr", "vars", "dir", "breakpoint",
    }

    for num in range(1, 192):
        path = gtja_dir / f"alpha_{num:03d}.py"
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        refs = collect_panel_refs(path)
        meta = vt_registry.load_alpha_meta_from_py(path)
        meta_dict = meta.model_dump()
        used_call_names_global.update(refs["called_names"])

        # Check which base helpers are actually called (not merely bulk-imported).
        base_helpers_called = sorted(
            n for n in refs["called_names"]
            if hasattr(base, n) and callable(getattr(base, n)) and n not in ("compute",)
        )
        # Panel keys implicitly required by helpers even if not via panel["x"] subscript.
        implicit_keys = set()
        if "vwap" in base_helpers_called:
            # vwap(panel, market): uses panel['vwap'] if present else amount+volume.
            implicit_keys.add("vwap_or_amount_volume")
        if "benchmark_close" in base_helpers_called:
            implicit_keys.add("benchmark_close")

        declared_cols = set(meta_dict["columns_required"]) | set(meta_dict["extras_required"])
        subscript_used = set(refs["subscript_keys"])
        undeclared_subscript = sorted(subscript_used - declared_cols - {"sector"})
        # close is often declared only to satisfy shape/precheck/post-mask; detect unused subscript.
        unused_declared = sorted(c for c in declared_cols if c not in subscript_used and c != "sector")

        # Cross-zoo / non-base imports and purity check.
        for mod in refs["import_modules"]:
            root = mod.split(".")[0]
            if root not in allowed_import_roots:
                non_base_imports.append((f"alpha_{num:03d}", mod))
            if mod.startswith("src.") and mod != "src.factors.base":
                non_base_imports.append((f"alpha_{num:03d}", mod))
        names_in_tree = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        bad = sorted(names_in_tree & forbidden_names)
        if bad:
            purity_forbidden_hits.append((f"alpha_{num:03d}", bad))

        # Check comment-sensitivity of source_sha256 vs AST hash.
        mutated_text = text + "\n# trailing formatting-only comment for hash sensitivity probe\n"
        ast_hash_unchanged = ast_source_hash(mutated_text) == refs["sha256_ast_dump"]
        sha_changed = sha256_bytes(mutated_text.encode()) != refs["sha256_raw"]

        contract = warmup_contracts.get(meta_dict["id"], {})
        our_d = our_defs[num]
        static_rows.append({
            "num": num,
            "our_factor_id": our_d.factor_id,
            "vt_alpha_id": meta_dict["id"],
            "py_filename_matches_id_suffix": path.stem == f"alpha_{num:03d}",
            "formula_latex_eq_our_canonical_norm": "".join(meta_dict["formula_latex"].split()) == "".join(our_d.canonical_string.split()),
            "formula_latex": meta_dict["formula_latex"],
            "our_canonical": our_d.canonical_string,
            "our_adjudication_group": adjud_group_by_num.get(num),
            "min_warmup_bars": meta_dict["min_warmup_bars"],
            "our_lookback_slots": our_d.lookback,
            "min_warmup_minus_our_lookback_minus_1": meta_dict["min_warmup_bars"] - (our_d.lookback + 1),
            "decay_horizon": meta_dict["decay_horizon"],
            "theme": meta_dict["theme"],
            "columns_required": meta_dict["columns_required"],
            "extras_required": meta_dict["extras_required"],
            "subscript_used": sorted(subscript_used),
            "undeclared_subscript_keys": undeclared_subscript,
            "unused_declared_columns": unused_declared,
            "base_helpers_called": base_helpers_called,
            "implicit_panel_keys": sorted(implicit_keys),
            "ewm_calls": refs["ewm_calls"],
            "np_where_calls": refs["np_where_calls"],
            "pandas_where_calls": refs["pandas_where_calls"],
            "negative_shifts": refs["negative_shifts"],
            "nonliteral_shifts": refs["nonliteral_shifts"],
            "module_level_non_pure": [k for k in refs["module_level_kinds"] if k not in ("Import", "ImportFrom", "FunctionDef", "Assign(meta)", "docstring")],
            "source_sha256_matches_warmup_contract": sha256_bytes(text.encode()) == contract.get("source_sha256"),
            "contract_minimum_bars": contract.get("minimum_bars"),
            "comment_changes_source_sha_but_not_ast_sha": bool(sha_changed and ast_hash_unchanged),
            "py_file_bytes": len(text.encode()),
        })

    n = len(static_rows)
    results["static_summary"] = {
        "count": n,
        "alpha_meta_fields_count": len(vt_registry.AlphaMeta.model_fields),
        "formula_latex_textually_equal_to_our_canonical": sum(r["formula_latex_eq_our_canonical_norm"] for r in static_rows),
        "min_warmup_bars_eq_our_lookback_plus_1": sum(r["min_warmup_minus_our_lookback_minus_1"] == 0 for r in static_rows),
        "min_warmup_diff_distribution": {
            str(k): sum(1 for r in static_rows if r["min_warmup_minus_our_lookback_minus_1"] == k)
            for k in sorted({r["min_warmup_minus_our_lookback_minus_1"] for r in static_rows})
        },
        "alphas_with_undeclared_subscript_keys": [
            (r["vt_alpha_id"], r["undeclared_subscript_keys"]) for r in static_rows if r["undeclared_subscript_keys"]
        ],
        "alphas_with_unused_declared_columns_count": sum(1 for r in static_rows if r["unused_declared_columns"]),
        "alphas_declaring_close_but_not_using_close_subscript_count": sum(
            1 for r in static_rows if "close" in r["columns_required"] and "close" not in r["subscript_used"]
        ),
        "alphas_calling_vwap_helper": sum(1 for r in static_rows if "vwap" in r["base_helpers_called"]),
        "alphas_calling_vwap_helper_without_vwap_in_columns_required": sum(
            1 for r in static_rows if "vwap" in r["base_helpers_called"] and "vwap" not in r["columns_required"]
        ),
        "alphas_calling_benchmark_close_helper": [r["vt_alpha_id"] for r in static_rows if "benchmark_close" in r["base_helpers_called"]],
        "alphas_calling_benchmark_close_without_benchmark_close_in_columns_required": [
            r["vt_alpha_id"] for r in static_rows
            if "benchmark_close" in r["base_helpers_called"] and "benchmark_close" not in r["columns_required"]
        ],
        "alphas_with_ewm_calls_count": sum(1 for r in static_rows if r["ewm_calls"] > 0),
        "alphas_with_np_where_count": sum(1 for r in static_rows if r["np_where_calls"] > 0),
        "alphas_with_pandas_where_count": sum(1 for r in static_rows if r["pandas_where_calls"] > 0),
        "alphas_with_negative_shift": [(r["vt_alpha_id"], r["negative_shifts"]) for r in static_rows if r["negative_shifts"]],
        "alphas_with_nonliteral_shift": [(r["vt_alpha_id"], r["nonliteral_shifts"]) for r in static_rows if r["nonliteral_shifts"]],
        "alphas_with_non_pure_module_level_statements": [
            (r["vt_alpha_id"], r["module_level_non_pure"]) for r in static_rows if r["module_level_non_pure"]
        ],
        "non_base_or_cross_zoo_imports": non_base_imports,
        "purity_forbidden_name_hits": purity_forbidden_hits,
        "source_sha256_matches_warmup_contract_count": sum(r["source_sha256_matches_warmup_contract"] for r in static_rows),
        "comment_changes_source_sha_but_not_ast_sha_all_191": all(r["comment_changes_source_sha_but_not_ast_sha"] for r in static_rows),
        "called_base_helpers_frequency": {
            h: sum(1 for r in static_rows if h in r["base_helpers_called"])
            for h in sorted(used_call_names_global & {name for name in dir(base) if callable(getattr(base, name))})
        },
    }

    # All 478 warmup source pins check (hash only, no compute).
    all_zoo_hashes_match = 0
    all_zoo_hash_total = 0
    for py in sorted(vt_zoo_root.glob("*/*.py")):
        if py.name.startswith("_"):
            continue
        m = vt_registry.load_alpha_meta_from_py(py)
        c = warmup_contracts.get(m.id)
        if c is not None:
            all_zoo_hash_total += 1
            if sha256_bytes(py.read_text().encode()) == c.get("source_sha256"):
                all_zoo_hashes_match += 1
    results["warmup_contracts_static"]["all_478_source_sha256_match_count"] = all_zoo_hashes_match
    results["warmup_contracts_static"]["all_zoo_files_with_contract_count"] = all_zoo_hash_total

    # Our DSL lookahead / delay guard static check.
    our_delay_bad = []
    for d in our_reg:
        for node in iter_nodes(d.expanded_ast):
            if node[0] == "call" and node[1] in ("DELAY", "DELTA"):
                win = node[2][1]
                if win[0] != "num" or int(float(win[1])) <= 0:
                    our_delay_bad.append((d.factor_id, node))
    results["our_static_guards"] = {
        "delay_or_delta_nonpositive_literal_calls": our_delay_bad,
        "formula_set_hash": our_reg.formula_set_hash,
        "delta_factor_nums": sorted(our_reg.delta_factor_nums),
        "self_factor_nums": sorted(our_reg.self_factor_nums),
        "filter_factor_nums": sorted(our_reg.filter_factor_nums),
        "formula_version": our_reg.formula_version,
        "op_semantics_version": our_reg.op_semantics_version,
    }

    # Run VT's own audit_factors on all 191 GTJA ids (synthetic reference panel, no network).
    t_audit = time.time()
    gtja_ids = [r["vt_alpha_id"] for r in static_rows]
    audit_res = audit.audit_factors(alpha_ids=gtja_ids)
    audit_rows = audit_res["rows"]
    results["vt_audit_factors_on_191_gtja"] = {
        "elapsed_sec": round(time.time() - t_audit, 2),
        "count": audit_res["count"],
        "finding_count": audit_res["finding_count"],
        "invalid_rows": [
            {"id": r["id"], "minimum_bars": r["minimum_bars"], "first_observed_bar": r["first_observed_bar"], "findings": r["findings"]}
            for r in audit_rows if not r["valid"]
        ],
        "first_observed_bar_gt_minimum_bars_count": sum(
            1 for r in audit_rows if r["first_observed_bar"] is not None and r["first_observed_bar"] > r["minimum_bars"]
        ),
        "first_observed_bar_eq_minimum_bars_count": sum(
            1 for r in audit_rows if r["first_observed_bar"] == r["minimum_bars"]
        ),
        "first_observed_bar_none_count": sum(1 for r in audit_rows if r["first_observed_bar"] is None),
        "first_observed_minus_minimum_bars_top": sorted(
            [
                (r["id"], r["minimum_bars"], r["first_observed_bar"], (r["first_observed_bar"] - r["minimum_bars"]) if r["first_observed_bar"] else None)
                for r in audit_rows
            ],
            key=lambda x: -(x[3] if x[3] is not None else 99999),
        )[:15],
        "scope": audit_res["scope"],
    }

    # Demonstrate vacuity of Registry post-truncation vs audit check:
    # compute raw alpha output without post-truncation and find true first finite row.
    ref_panel = audit.reference_panel(bars=1200, symbols=24)
    raw_early_finite = []
    for num in range(1, 192):
        aid = f"gtja191_{num:03d}"
        mod = importlib.import_module(f"src.factors.zoo.gtja191.alpha_{num:03d}")
        raw_out = mod.compute(ref_panel)
        fin = np.isfinite(raw_out.to_numpy(dtype=float)).any(axis=1)
        first = int(np.flatnonzero(fin)[0] + 1) if fin.any() else None
        mb = our_vt_mb = vt_reg.get(aid).meta["min_warmup_bars"]
        if first is None or first > mb:
            raw_early_finite.append({"id": aid, "meta_min_warmup_bars": mb, "raw_first_observed_bar": first})
    results["vt_raw_first_finite_vs_meta_min_warmup"] = {
        "count_where_raw_first_finite_not_equal_meta_min_warmup_bars": len(raw_early_finite),
        "note": "Registry.compute truncates rows < min_warmup_bars-1 AFTER compute(), masking over-declared warmup; audit checks post-truncation output so it can never detect early raw output.",
        "examples": raw_early_finite[:30],
        "all_understated_examples_first20": [x for x in raw_early_finite if x["raw_first_observed_bar"] is None or x["raw_first_observed_bar"] > x["meta_min_warmup_bars"]][:20],
    }

    # ---------------- 2. Operator micro-tests ----------------
    micro: dict = {}
    # (a) ts_argmax vs highday & tie-breaking across backends
    arr_tie = np.array([
        [10.0], [30.0], [20.0], [30.0], [5.0], [30.0], [1.0], [2.0], [3.0], [4.0]
    ])
    df_tie = pd.DataFrame(arr_tie)
    hd_ours = our_ops.highday(arr_tie, 5)
    micro["highday_vs_ts_argmax_window5"] = []
    for bn_flag in (True, False):
        prev_flag = base.HAS_BOTTLENECK
        base.HAS_BOTTLENECK = bn_flag and base.HAS_BOTTLENECK
        try:
            vt_am = base.ts_argmax(df_tie, 5).to_numpy()
            # If bottleneck unavailable, bn_flag True row falls back to pandas.
            micro["highday_vs_ts_argmax_window5"].append({
                "requested_bottleneck": bn_flag,
                "effective_bottleneck": bool(base.HAS_BOTTLENECK),
                "vt_ts_argmax_last6": [None if not np.isfinite(v) else v for v in vt_am[-6:, 0].tolist()],
                "our_highday_last6": [None if not np.isfinite(v) else v for v in hd_ours[-6:, 0].tolist()],
                "relation_ours_eq_n_minus_1_minus_vt_all_finite": bool(
                    np.allclose(
                        hd_ours[4:][np.isfinite(vt_am[4:])],
                        (5 - 1) - vt_am[4:][np.isfinite(vt_am[4:])],
                    )
                ),
            })
        finally:
            base.HAS_BOTTLENECK = prev_flag

    # (b) decay_linear
    rng = np.random.default_rng(7)
    arr_dl = rng.normal(0, 1, (40, 4))
    dl_ours = our_ops.decay_linear(arr_dl, 5)
    dl_vt = base.decay_linear(pd.DataFrame(arr_dl), 5).to_numpy()
    arr_dl_inf = arr_dl.copy()
    arr_dl_inf[20, 0] = np.inf
    dl_inf_ours = our_ops.decay_linear(arr_dl_inf, 5)
    dl_inf_vt = base.decay_linear(pd.DataFrame(arr_dl_inf), 5).to_numpy()
    micro["decay_linear"] = {
        "finite_window_max_abs_diff": float(np.nanmax(np.abs(dl_ours - dl_vt))),
        "with_plus_inf_in_window_ours_is_nan": bool(np.isnan(dl_inf_ours[20:25, 0]).all()),
        "with_plus_inf_in_window_vt_values_20_22": [None if not np.isfinite(v) else v for v in dl_inf_vt[20:23, 0].tolist()],
        "with_plus_inf_in_window_vt_all_inf_or_nan": bool(np.all(np.isinf(dl_inf_vt[20:25, 0]) | np.isnan(dl_inf_vt[20:25, 0]))),
    }

    # (c) tsrank ties
    arr_tr = np.array([[1.0, 2.0], [2.0, 3.0], [2.0, 3.0], [4.0, 5.0], [3.0, 1.0], [3.0, 1.0], [2.0, 2.0], [5.0, 4.0]])
    micro["tsrank_with_ties_max_abs_diff"] = float(np.nanmax(np.abs(our_ops.tsrank(arr_tr, 4) - base.ts_rank(pd.DataFrame(arr_tr), 4).to_numpy())))

    # (d) signed_power vs pow_real
    bases = np.array([[-4.0], [0.0], [4.0], [-4.0]])
    exps = np.array([[0.5], [0.0], [0.0], [2.0]])
    micro["pow_semantics"] = {
        "cases": ["(-4)^0.5", "0^0", "4^0", "(-4)^2"],
        "our_pow_real": our_ops.pow_real(bases, exps).ravel().tolist(),
        "vt_signed_power": base.signed_power(pd.DataFrame(bases), pd.DataFrame(exps)).to_numpy().ravel().tolist(),
        "vt_operator_name_used_in_zoo": "signed_power",
    }

    # (e) safe_div tiny denominator
    b_small = np.array([[1e-13], [-1e-13], [0.0]])
    a_num = np.array([[1.0], [1.0], [1.0]])
    sd_vt = base.safe_div(pd.DataFrame(a_num), pd.DataFrame(b_small)).to_numpy().ravel().tolist()
    sd_ours = our_ops.binary_op("/", a_num, b_small).ravel().tolist()
    micro["safe_div_vs_exact_div"] = {"b": [1e-13, -1e-13, 0.0], "vt_safe_div": sd_vt, "our_div": sd_ours}

    # (f) SMA on NaN gap
    arr_sma = np.array([[1.0], [2.0], [np.nan], [4.0], [8.0]])
    micro["sma_on_nan_gap_n4_m1"] = {
        "input": arr_sma.ravel().tolist(),
        "our_sma": our_ops.sma(arr_sma, 4, 1).ravel().tolist(),
        "vt_pandas_ewm_mean": pd.DataFrame(arr_sma).ewm(alpha=1 / 4, adjust=False).mean().to_numpy().ravel().tolist(),
    }

    # (g) ternary / boolean NaN condition
    cond_nan = np.array([[np.nan], [1.0], [0.0]])
    t_n = np.array([[10.0], [10.0], [10.0]])
    f_n = np.array([[20.0], [20.0], [20.0]])
    df_c = pd.DataFrame([[np.nan], [1.0], [0.0]])
    # Typical VT patterns: cond_df.where / np.where / base.where_ternary
    micro["ternary_nan_condition"] = {
        "our_ternary_nan_cond": our_ops.ternary(cond_nan, t_n, f_n).ravel().tolist(),
        "vt_where_ternary": base.where_ternary(df_c, pd.DataFrame(t_n), pd.DataFrame(f_n)).to_numpy().ravel().tolist(),
        "np_where_float_cond": np.where(cond_nan, t_n, f_n).ravel().tolist(),
        "pandas_comparison_gt_with_nan_then_where": pd.DataFrame([1.0, 2.0, np.nan]) > 1.5,
    }

    # (h) REGBETA/sequence slope & REGRESI collinearity vs factor_residuals
    n_w = 10
    y_seq = (np.arange(1, n_w + 1) * 2.0 + 3.0)[:, None]
    xs_base = np.tile(np.arange(1, n_w + 1, dtype=float)[:, None], (1, 1))
    micro["regbeta_vs_ts_slope_max_abs_diff"] = float(
        np.nanmax(np.abs(our_ops.regbeta_sequence(y_seq, n_w) - base.ts_slope(pd.DataFrame(y_seq), n_w).to_numpy()))
    )
    # Collinear factors for factor_residuals vs our regresi
    ret_df = pd.DataFrame(rng.normal(0, 0.02, (80, 3)))
    f1 = pd.DataFrame(np.arange(80, dtype=float)[:, None] * np.ones((1, 3)), index=ret_df.index)
    f2 = f1 * 2.0  # exact collinearity
    vt_col_resid = base.factor_residuals(ret_df, [f1, f2], window=20).iloc[-1].to_numpy()
    # Our regresi per column over last 20 rows with two collinear regressors + SEQUENCE? Our regresi takes Y, X1..Xk, n
    y_win = ret_df.to_numpy()
    x1_win = f1.to_numpy()
    x2_win = f2.to_numpy()
    our_col_resid = our_ops.regresi(y_win, [x1_win, x2_win], 20)[-1]
    micro["regresi_collinear_x_behavior"] = {
        "vt_factor_residuals_last_row_all_nan": bool(np.isnan(vt_col_resid).all()),
        "our_regresi_last_row_all_finite": bool(np.isfinite(our_col_resid).all()),
        "our_regresi_last_row_values": our_col_resid.tolist(),
    }

    # (i) vwap unit & denominator trap
    amt_wan = np.array([[100.0]])  # 100 万元 = 1,000,000 元
    vol_sh = np.array([[50000.0]])  # 50,000 股 -> true vwap = 20 元/股
    vw_ours = our_ops.binary_op("/", amt_wan * 10000.0, vol_sh)
    vt_panel_our_units = {
        "amount": pd.DataFrame(amt_wan),  # if user feeds our 万元 column directly
        "volume": pd.DataFrame(vol_sh),  # and our 股 column directly
    }
    vt_panel_tushare_units = {
        "amount": pd.DataFrame(amt_wan * 10.0),  # 千元 = 万元 * 10
        "volume": pd.DataFrame(vol_sh / 100.0),  # 手 = 股 / 100
    }
    micro["vwap_units_and_denominator"] = {
        "true_vwap": 20.0,
        "our_vwap_from_wan_and_shares": float(vw_ours[0, 0]),
        "vt_vwap_if_given_our_units_wan_and_shares": float(base.vwap(vt_panel_our_units, "equity_cn").iloc[0, 0]),
        "vt_vwap_if_given_tushare_units_kyuan_and_lots": float(base.vwap(vt_panel_tushare_units, "equity_cn").iloc[0, 0]),
        "vt_vwap_non_cn_fallback": float(base.vwap({"open": pd.DataFrame([[10.0]]), "high": pd.DataFrame([[12.0]]), "low": pd.DataFrame([[8.0]]), "close": pd.DataFrame([[11.0]])}, "equity_us").iloc[0, 0]),
    }
    results["operator_micro_tests"] = micro

    # ---------------- 3. Full 191 numerical comparison: S1 clean & S2 real-world frictions ----------------
    T, N = 680, 40
    base_syn = make_synthetic_base(T, N)

    def build_inputs(mode: str) -> tuple[FactorInputArrays, dict[str, pd.DataFrame]]:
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
        if mode == "S2_frictions":
            rng = np.random.default_rng(995)
            # Random suspensions in runs of 1..5 days (~5% of stock-days).
            for col in range(N):
                t = 260
                while t < T:
                    if rng.random() < 0.035:
                        run = int(rng.integers(1, 6))
                        tradestatus[t : t + run, col] = 0.0
                        volume[t : t + run, col] = 0.0
                        amount_wan[t : t + run, col] = 0.0
                        # Half suspended bars keep last close (flat bar), half NaN.
                        if rng.random() < 0.5:
                            for arr in (raw_open, raw_high, raw_low, raw_close):
                                arr[t : t + run, col] = arr[t - 1, col]
                        else:
                            for arr in (raw_open, raw_high, raw_low, raw_close):
                                arr[t : t + run, col] = np.nan
                        t += run
                    t += 1
            # Corporate actions: foreAdjustFactor step changes (price scale drift across history).
            for col in range(N):
                for _ in range(3):
                    t_jump = int(rng.integers(260, T - 5))
                    factor_drop = float(rng.uniform(0.55, 0.95))
                    m_common[:t_jump, col] *= factor_drop
            universe_mask = tradestatus != 0.0

        from qstock_factor.domain.price_scale import compute_vwap_raw, build_common_price_base
        vwap_raw = compute_vwap_raw(amount_wan, volume, amount_unit="wan_yuan", tradestatus=tradestatus)
        preclose = np.vstack([raw_close[:1], raw_close[:-1]])
        preclose[0] = np.nan
        inp = FactorInputArrays(
            raw_open=raw_open,
            raw_high=raw_high,
            raw_low=raw_low,
            raw_close=raw_close,
            m_common=m_common,
            volume=volume,
            amount_wan=amount_wan,
            preclose_raw=preclose,
            tradestatus=tradestatus,
            universe_mask=universe_mask,
            bench_close=b["bench_close"],
            bench_open=b["bench_open"],
            mkt=b["mkt"],
            smb=b["smb"],
            hml=b["hml"],
            stock_codes=[f"600{ i:03d}.SH" for i in range(N)],
            trade_dates=b["trade_dates"],
        )
        # VT panel: explicit vwap and benchmark_close so clean comparison isolates formulas,
        # plus variant without vwap/benchmark_close to expose silent fallbacks.
        common = build_common_price_base(
            raw_open=raw_open, raw_high=raw_high, raw_low=raw_low, raw_close=raw_close,
            vwap_raw=vwap_raw, m_common=m_common, volume=volume, amount_wan=amount_wan, tradestatus=tradestatus,
        )
        idx, cols = b["index"], b["cols"]
        def df(a):
            return pd.DataFrame(np.asarray(a, dtype=np.float64), index=idx, columns=cols)
        # For clean comparison feed VT the exact same price/vwap series our engine uses;
        # for volume/amount feed raw values (same in both engines).
        # Note: on S2 non-universe cells (suspensions) our engine also NaNs prices; VT volume
        # still finite unless masked -> provide both unmasked and universe-masked VT panel.
        vt_panel_full = {
            "open": df(common["OPEN"]),
            "high": df(common["HIGH"]),
            "low": df(common["LOW"]),
            "close": df(common["CLOSE"]),
            "vwap": df(common["VWAP"]),
            "volume": df(volume),
            "amount": df(amount_wan),
            "benchmark_close": df(np.broadcast_to(b["bench_close"][:, None], (T, N))),
            "sector": pd.DataFrame(b["sector"], index=idx, columns=cols),
            "mkt_ret": df(np.broadcast_to(b["mkt"][:, None], (T, N))),
            "mkt": df(np.broadcast_to(b["mkt"][:, None], (T, N))),
            "smb": df(np.broadcast_to(b["smb"][:, None], (T, N))),
            "hml": df(np.broadcast_to(b["hml"][:, None], (T, N))),
        }
        # Populate any other declared extras_required deterministically.
        extra_keys = set()
        for r in static_rows:
            extra_keys.update(r["extras_required"])
        rng_extra = np.random.default_rng(4242)
        for k in sorted(extra_keys - set(vt_panel_full.keys())):
            vt_panel_full[k] = pd.DataFrame(rng_extra.normal(0, 1, (T, N)), index=idx, columns=cols)
        return inp, vt_panel_full

    for mode in ("S1_clean", "S2_frictions"):
        t_mode = time.time()
        inp, vt_panel = build_inputs(mode)
        u_mask = np.asarray(inp.universe_mask, dtype=bool)
        # VT panel masked to same universe (removes suspended stocks from cross-sectional rank too).
        vt_panel_um = {k: (v.where(u_mask) if isinstance(v, pd.DataFrame) else v) for k, v in vt_panel.items()}

        our_res = compute_factors(inp, all_our_ids, start_idx=0, end_idx=T, registry=our_reg)

        raw_rows = []
        reg_rows = []
        reg_stats = {"ok": 0, "RegistryError": 0, "SkipAlpha": 0, "other_error": 0}
        reg_errors_sample = []
        for num in range(1, 192):
            fid = f"Alpha{num}"
            aid = f"gtja191_{num:03d}"
            ours = our_res.values[fid]
            mod = importlib.import_module(f"src.factors.zoo.gtja191.alpha_{num:03d}")
            raw_compute_error = None
            try:
                vt_raw = mod.compute(vt_panel_um).to_numpy(dtype=np.float64)
                vt_raw = np.where(u_mask, vt_raw, np.nan)
            except Exception as exc:  # noqa: BLE001
                raw_compute_error = f"{type(exc).__name__}: {exc}"
                vt_raw = np.full((T, N), np.nan)

            try:
                vt_reg_out = vt_reg.compute(aid, vt_panel_um).to_numpy(dtype=np.float64)
                reg_stats["ok"] += 1
            except vt_registry.SkipAlpha as exc:
                reg_stats["SkipAlpha"] += 1
                reg_errors_sample.append({"id": aid, "kind": "SkipAlpha", "error": str(exc)})
                vt_reg_out = np.full((T, N), np.nan)
            except Exception as exc:  # noqa: BLE001
                # RegistryError subclasses Exception; keep exact type name.
                key = "RegistryError" if isinstance(exc, vt_registry.RegistryError) else "other_error"
                reg_stats[key] += 1
                if len(reg_errors_sample) < 40:
                    reg_errors_sample.append({"id": aid, "kind": type(exc).__name__, "error": str(exc)})
                vt_reg_out = np.full((T, N), np.nan)

            m_raw = pairwise_metrics(ours, vt_raw, t_start=300)
            m_reg = pairwise_metrics(ours, vt_reg_out, t_start=300)
            # Also check VT raw vs VT Registry-wrapped divergence (pure wrapper effect).
            w_diff = pairwise_metrics(vt_raw, vt_reg_out, t_start=300)["tail"]

            tail = m_raw["tail"]
            rel = tail.get("rel_err_p99")
            mask_ag = tail["mask_agree_frac"]
            xs_sp = tail.get("xs_spearman_mean_sampled") or 0.0
            if rel is not None and rel < 1e-7 and mask_ag >= 0.9999:
                cls = "near_exact_numeric"
            elif abs(xs_sp) >= 0.995 and mask_ag >= 0.98:
                cls = "high_rank_corr_scale_or_edge_diff"
            elif abs(xs_sp) >= 0.90:
                cls = "moderate_rank_divergence"
            else:
                cls = "low_rank_or_sign_divergence"

            raw_rows.append({
                "num": num,
                "factor_id": fid,
                "vt_id": aid,
                "adjudication_group": adjud_group_by_num.get(num),
                "has_delta": num in our_reg.delta_factor_nums,
                "has_self": num in our_reg.self_factor_nums,
                "has_filter": num in our_reg.filter_factor_nums,
                "raw_compute_error": raw_compute_error,
                "classification": cls,
                "tail_mask_agree_frac": mask_ag,
                "tail_rel_err_p50": tail.get("rel_err_p50"),
                "tail_rel_err_p99": rel,
                "tail_rel_err_max": tail.get("rel_err_max"),
                "tail_pearson": tail.get("pearson"),
                "tail_xs_spearman_mean_sampled": tail.get("xs_spearman_mean_sampled"),
                "ours_only_finite_tail": tail["ours_only_finite"],
                "vt_only_finite_tail": tail["vt_only_finite"],
                "wrapper_only_tail_mask_diff_frac": round(1.0 - w_diff["mask_agree_frac"], 6),
                "full_tail_metrics": m_raw["full"],
            })
            reg_rows.append({
                "vt_id": aid,
                "mask_agree_frac": m_reg["tail"]["mask_agree_frac"],
                "xs_spearman_mean": m_reg["tail"]["xs_spearman_mean_sampled"],
            })

        from collections import Counter
        cls_counts = Counter(r["classification"] for r in raw_rows)
        results[mode] = {
            "elapsed_sec": round(time.time() - t_mode, 2),
            "shape": [T, N],
            "vt_registry_compute_stats": {**reg_stats, "errors_sample": reg_errors_sample},
            "classification_counts": dict(cls_counts),
            "max_asof_lag0_close_rel_err_ours": our_res.max_asof_lag0_close_rel_err,
            "non_near_exact_factors": [
                r for r in raw_rows if r["classification"] != "near_exact_numeric"
            ],
            "near_exact_count": cls_counts.get("near_exact_numeric", 0),
            "all_rows_compact": [
                {
                    k: r[k]
                    for k in (
                        "num", "factor_id", "raw_compute_error", "classification", "tail_mask_agree_frac",
                        "tail_rel_err_p99", "tail_xs_spearman_mean_sampled", "wrapper_only_tail_mask_diff_frac",
                        "ours_only_finite_tail", "vt_only_finite_tail",
                    )
                }
                for r in raw_rows
            ],
        }

    # ---------------- 4. Test VT wrapper edge cases on clean vs narrow/sparse panels ----------------
    edge: dict = {}
    # (a) benchmark_close omitted: alpha_149 silently uses cross-sectional mean close instead of benchmark index.
    inp_s1, vt_panel_s1 = build_inputs("S1_clean")
    p_nobench = {k: v for k, v in vt_panel_s1.items() if k != "benchmark_close"}
    out149_with_bench = vt_reg.compute("gtja191_149", vt_panel_s1)
    out149_no_bench = vt_reg.compute("gtja191_149", p_nobench)
    common_b = out149_with_bench.notna() & out149_no_bench.notna()
    edge["benchmark_close_fallback_alpha149"] = {
        "finite_with_benchmark": int(out149_with_bench.notna().sum().sum()),
        "finite_without_benchmark_silent_fallback": int(out149_no_bench.notna().sum().sum()),
        "identical_on_common_finite": bool(np.allclose(out149_with_bench[common_b].to_numpy(), out149_no_bench[common_b].to_numpy(), rtol=1e-8)),
        "first_finite_row_without_bench_1based": int(np.flatnonzero(np.isfinite(out149_no_bench.to_numpy()).any(axis=1))[0] + 1) if out149_no_bench.notna().any().any() else None,
    }

    # (b) VT vwap fallback with Tushare-unit amount on clean panel (drop explicit vwap).
    p_no_vwap_col = {k: v for k, v in vt_panel_s1.items() if k != "vwap"}
    # Convert amount into Tushare 千元 and volume into 手 so vwap helper computes price:
    p_tushare_amt = dict(p_no_vwap_col)
    # Tushare units: amount(千元) = amount_wan * 10; volume(手) = shares / 100.
    p_tushare_amt["amount"] = vt_panel_s1["amount"] * 10.0
    p_tushare_amt["volume"] = vt_panel_s1["volume"] / 100.0
    v_tush = base.vwap(p_tushare_amt, "equity_cn")
    v_true = vt_panel_s1["vwap"]
    edge["vwap_fallback_numeric_ratio_to_true_vwap"] = float(np.nanmedian((v_tush / v_true).to_numpy()))

    # (c) min_warmup_bars > actual data length or high NaN ratio _validate_output rejection.
    # Construct panel where close has huge leading NaNs -> columns_required mask post-mask creates NaN ratio > 0.95.
    short_panel = {k: v.iloc[:30].copy() for k, v in vt_panel_s1.items()}
    try:
        vt_reg.compute("gtja191_001", short_panel)
        edge["short_30bar_panel_alpha001"] = "returned_without_error (all NaN?)"
    except Exception as exc:  # noqa: BLE001
        edge["short_30bar_panel_alpha001"] = f"{type(exc).__name__}: {exc}"

    # (d) Missing column precheck SkipAlpha example.
    p_missing_low = {k: v for k, v in vt_panel_s1.items() if k != "low"}
    try:
        vt_reg.compute("gtja191_005", p_missing_low)
        edge["missing_required_low_skip_alpha"] = "no error (alpha_005 may not require low)"
    except Exception as exc:  # noqa: BLE001
        edge["missing_required_low_skip_alpha"] = f"{type(exc).__name__}: {exc}"

    # (e) Filename vs __alpha_meta__.id mismatch in custom zoo root (Registry._try_register behavior).
    import tempfile
    with tempfile.TemporaryDirectory(dir="/tmp") as tmpd:
        zroot = Path(tmpd) / "zoo"
        (zroot / "custom").mkdir(parents=True)
        src_txt = (gtja_dir / "alpha_001.py").read_text().replace('"gtja191_001"', '"custom_wrongname"', 1).replace("'gtja191_001'", "'custom_wrongname'", 1)
        # alpha_001 meta uses 'id': 'gtja191_001' or "id": ... -> handle both
        import re
        src_txt = re.sub(r"(['\"])id\1:\s*(['\"])gtja191_001\2", r"\1id\1: \2custom_wrongname\2", (gtja_dir / "alpha_001.py").read_text())
        # Use valid pattern lowercase letters/digits/underscore: id pattern ^[a-z][a-z0-9]+_[a-z0-9_]+$
        src_txt = re.sub(r"id(['\"]?\s*:\s*['\"])gtja191_001", "id\\1custom_mismatch", (gtja_dir / "alpha_001.py").read_text())
        (zroot / "custom" / "alpha_999.py").write_text(src_txt)
        try:
            r_custom = vt_registry.Registry(zoo_root=zroot)
            ids_found = r_custom.list(zoo="custom")
            edge["custom_zoo_filename_vs_id_mismatch"] = {"registered_ids_for_alpha_999_py": ids_found}
        except Exception as exc:  # noqa: BLE001
            edge["custom_zoo_filename_vs_id_mismatch"] = f"{type(exc).__name__}: {exc}"

    results["registry_wrapper_edge_cases"] = edge
    results["meta"]["total_elapsed_sec"] = round(time.time() - t0, 2)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2, default=str))
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--vt-root", default="/tmp/vt-src-495/agent")
    parser.add_argument("--our-src", default="/tmp/read-487-b/src")
    parser.add_argument("--out", default="/tmp/wt-495/files/research-495/gtja191_comparison_results.json")
    args = parser.parse_args()
    res = run_comparison(Path(args.vt_root), Path(args.our_src), Path(args.out))
    print("STATIC SUMMARY:")
    print(json.dumps({k: v for k, v in res["static_summary"].items() if not isinstance(v, list) or len(v) < 12}, ensure_ascii=False, indent=2))
    print("AUDIT:", json.dumps({k: v for k, v in res["vt_audit_factors_on_191_gtja"].items() if k != "invalid_rows"}, ensure_ascii=False, indent=2))
    for m in ("S1_clean", "S2_frictions"):
        print(m, res[m]["classification_counts"], "registry:", {k: v for k, v in res[m]["vt_registry_compute_stats"].items() if k != "errors_sample"})
    print("TOTAL ELAPSED:", res["meta"]["total_elapsed_sec"])
