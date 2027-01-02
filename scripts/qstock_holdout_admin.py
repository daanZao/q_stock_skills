#!/usr/bin/env python3
"""Holdout 授权运维脚本（Spec #459 §4.13 / T5 #467；不进 `qstock-factor` 四命令契约）。

子命令：
- `grant`：用户显式批准后签发一次 `unseal_granted`（排他锁内先跑纯函数预检）。
- `status`：只读打印当前 Holdout 账本状态（绝不创建目录或修改文件）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

# 允许直接 `python scripts/qstock_holdout_admin.py`（未安装 editable 时回退仓库 src）
_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from qstock_factor.errors import FactorCliError
from qstock_factor.store import holdout
from qstock_factor.store.runs import resolve_store_root, sha256_file


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qstock_holdout_admin.py", description=__doc__)
    sub = parser.add_subparsers(dest="subcommand", required=True)

    pg = sub.add_parser("grant", help="签发一次 Holdout 解封授权（需用户本人显式批准）")
    pg.add_argument("--store-dir", default=None)
    pg.add_argument("--approved-by", required=True)
    pg.add_argument("--approval-issue", default=None)
    pg.add_argument("--factor-set-manifest", required=True)
    pg.add_argument("--start", default=None)
    pg.add_argument("--end", default=None)

    ps = sub.add_parser("status", help="只读查看 Holdout 账本与派生状态")
    ps.add_argument("--store-dir", default=None)
    ps.add_argument("--manifest-hash", default=None)
    ps.add_argument("--research-config-hash", default=None)
    ps.add_argument("--unseal-id", default=None)
    ps.add_argument("--target-start", default=None)
    ps.add_argument("--target-end", default=None)
    return parser


def _emit(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.subcommand == "grant":
            ev = holdout.grant_unseal(
                args.store_dir,
                approved_by=args.approved_by,
                factor_set_manifest=args.factor_set_manifest,
                start=args.start,
                end=args.end,
                approval_issue=args.approval_issue,
            )
            root = resolve_store_root(args.store_dir, for_write=False)
            events = holdout.read_holdout_ledger(root)
            _emit({
                "status": "ok",
                "command": "grant",
                "event": ev,
                "event_count": len(events),
                "holdout_ledger_sha256": sha256_file(holdout.ledger_path(root)),
                "warning_notes": [holdout.WARNING_NOTE],
            })
            return 0

        root = resolve_store_root(args.store_dir, for_write=False)
        events = holdout.read_holdout_ledger(root)
        tw = None
        if args.target_start and args.target_end:
            tw = {"start": args.target_start, "end": args.target_end}
        decision = holdout.derive_store_holdout_state(
            root,
            manifest_hash=args.manifest_hash,
            research_config_hash=args.research_config_hash,
            requested_unseal_id=args.unseal_id,
            wants_holdout_metrics=False,
            target_window=tw,
        )
        _emit({
            "status": "ok",
            "command": "status",
            "store_root": str(root),
            **decision,
            "event_count": len(events),
            "holdout_ledger_sha256": holdout.holdout_ledger_sha256(root),
            "warning_notes": [holdout.WARNING_NOTE],
        })
        return 0
    except FactorCliError as exc:
        _emit({
            "status": "error",
            "error_kind": exc.error_kind,
            "message": exc.message,
        })
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
