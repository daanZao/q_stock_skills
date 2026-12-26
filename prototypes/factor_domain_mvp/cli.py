"""THROWAWAY PROTOTYPE (#454) CLI entry: materialize / research / apply / inspect."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .research import run_apply_signal, run_research
from .store import materialize


def resolve_store(args) -> str:
    return args.store_dir or os.environ.get("QSTOCK_FACTOR_STORE_DIR") or str(Path.home() / ".local/share/qstock/factor_store_prototype_454")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="factor-domain-prototype-454", description="PROTOTYPE #454 (throwaway, not qstock-scheduler)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_m = sub.add_parser("materialize")
    p_m.add_argument("--input-snapshot", required=True)
    p_m.add_argument("--store-dir")
    p_m.add_argument("--factors")
    p_m.add_argument("--limit-factors", type=int)

    p_r = sub.add_parser("research")
    p_r.add_argument("--store-dir")
    p_r.add_argument("--input-snapshot", required=True)
    p_r.add_argument("--snapshot", required=True)
    p_r.add_argument("--signal-stride", type=int, default=5)
    p_r.add_argument("--run-ap", action="store_true")
    p_r.add_argument("--ap-python", default=os.environ.get("AP_PYTHON"))

    p_a = sub.add_parser("apply")
    p_a.add_argument("--mode", choices=["signal"], default="signal")
    p_a.add_argument("--store-dir")
    p_a.add_argument("--report-run", required=True)
    p_a.add_argument("--date")
    p_a.add_argument("--top-n", type=int, default=30)

    p_i = sub.add_parser("inspect")
    p_i.add_argument("--store-dir")

    args = ap.parse_args(argv)
    store = Path(resolve_store(args))
    store.mkdir(parents=True, exist_ok=True)
    try:
        if args.cmd == "materialize":
            out = materialize(args.input_snapshot, store, factors_arg=args.factors, limit_factors=args.limit_factors)
        elif args.cmd == "research":
            out = run_research(store, args.input_snapshot, args.snapshot, signal_stride=args.signal_stride, run_ap=args.run_ap, ap_python=args.ap_python)
        elif args.cmd == "apply":
            out = run_apply_signal(store, args.report_run, date_str=args.date, top_n=args.top_n)
        else:
            runs = []
            idx_p = store / "runs" / "index.json"
            if idx_p.exists():
                runs = list(json.loads(idx_p.read_text()).get("runs", {}).values())
            inputs_idx = json.loads((store / "inputs" / "index.json").read_text()) if (store / "inputs" / "index.json").exists() else None
            size_mb = round(sum(f.stat().st_size for f in store.rglob("*") if f.is_file()) / 1024 / 1024, 2)
            out = {"status": "ok", "store_dir": str(store), "size_mb": size_mb, "inputs": inputs_idx, "runs": runs, "auto_prune": False}
        print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
        return 0 if out.get("status") == "ok" else 1
    except Exception as e:
        print(json.dumps({"status": "error", "tool": f"prototype_{args.cmd}", "error_kind": "prototype_error", "message": f"{type(e).__name__}: {e}"}, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
