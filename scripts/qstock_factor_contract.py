#!/usr/bin/env python3
"""`qstock-factor` 独立契约快照 capture/verify（Spec #459 §6.3）。

参数元数据直接从 `qstock_factor.cli.build_parser()` 反射生成，避免手写文档与 parser 漂移；
`error_kinds`/`degradation_kinds`/`exit_codes`/`artifact_schema_versions` 从包内常量原样读出。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = str(REPO_ROOT / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)


SCHEMA_VERSION = "qstock-factor-contract/v1"
DEFAULT_BASELINE = REPO_ROOT / "docs" / "contracts" / "qstock-factor-contract.json"


def _meta() -> dict[str, Any]:
    from qstock_factor.errors import (
        ARTIFACT_SCHEMA_VERSIONS,
        DEGRADATION_KINDS,
        ERROR_KIND_TO_EXIT_CODE,
        EXIT_CODES,
    )

    return {
        "error_kinds": dict(sorted(ERROR_KIND_TO_EXIT_CODE.items())),
        "degradation_kinds": list(DEGRADATION_KINDS),
        "exit_codes": dict(EXIT_CODES),
        "artifact_schema_versions": dict(ARTIFACT_SCHEMA_VERSIONS),
    }


def capture_contract() -> dict[str, Any]:
    from qstock_factor.cli import build_parser

    parser = build_parser()
    sub_action = next(
        a for a in parser._actions if isinstance(a, argparse._SubParsersAction)  
    )
    commands: list[dict[str, Any]] = []
    for name in sorted(sub_action.choices):
        subp = sub_action.choices[name]
        params: list[dict[str, Any]] = []
        for action in subp._actions:  
            if isinstance(action, argparse._HelpAction) or not action.option_strings:  
                continue
            long_flags = [f for f in action.option_strings if f.startswith("--")]
            flag = max(long_flags or action.option_strings, key=len)
            arg_type = (
                "bool" if action.nargs == 0 and action.type is None
                else (getattr(action.type, "__name__", None) or "str")
            )
            params.append({
                "flag": flag,
                "dest": action.dest,
                "type": arg_type,
                "required": bool(action.required),
                "default": action.default if isinstance(action.default, (str, int, float, bool, type(None))) else str(action.default),
                "choices": list(action.choices) if action.choices is not None else None,
                "help": action.help or "",
            })
        commands.append({
            "name": name,
            "parameters": sorted(params, key=lambda p: p["flag"]),
        })

    return {
        "schema_version": SCHEMA_VERSION,
        "issue": 465,
        "cli": {
            "entry_point": "qstock-factor",
            "command_count": len(commands),
            "commands": commands,
        },
        **_meta(),
    }


def serialize_contract(contract: dict[str, Any]) -> bytes:
    return (json.dumps(contract, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="qstock-factor 独立契约快照工具")
    sub = ap.add_subparsers(dest="action", required=True)
    c_ap = sub.add_parser("capture", help="反射真实 parser 写出契约快照 JSON")
    c_ap.add_argument("--output", default=str(DEFAULT_BASELINE), help="输出 JSON 路径")
    v_ap = sub.add_parser("verify", help="比对当前 parser 与基线快照是否一致")
    v_ap.add_argument("--baseline", default=str(DEFAULT_BASELINE), help="基线快照 JSON 路径")
    args = ap.parse_args(argv)

    current = capture_contract()
    if args.action == "capture":
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(serialize_contract(current))
        print(json.dumps({"ok": True, "output": str(out), "command_count": current["cli"]["command_count"]}, ensure_ascii=False))
        return 0

    base_path = Path(args.baseline)
    if not base_path.is_file():
        print(json.dumps({"ok": False, "error": f"基线不存在: {base_path}"}, ensure_ascii=False))
        return 1
    baseline_bytes = base_path.read_bytes()
    current_bytes = serialize_contract(current)
    ok = baseline_bytes == current_bytes
    print(json.dumps({
        "ok": ok,
        "baseline": str(base_path),
        "command_count": current["cli"]["command_count"],
        "error_kind_count": len(current["error_kinds"]),
    }, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
