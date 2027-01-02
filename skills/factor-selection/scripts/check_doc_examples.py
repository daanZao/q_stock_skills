#!/usr/bin/env python3
"""手册示例旗标与 qstock-factor 契约 / Holdout 管理脚本参数逐一比对脚本（纯 stdlib）。"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from factor_task import parse_forwarded_flags

_REPO_ROOT = Path(__file__).resolve().parents[3]
_QSTOCK_FACTOR_RE = re.compile(r"(?:^|[\s=/])qstock-factor\s+(inspect|materialize|research|apply)(?=\s|$)([^\n|&>]*)")
_HOLDOUT_ADMIN_RE = re.compile(r"scripts/qstock_holdout_admin\.py\s+(grant|status)([^\n|&]*)")

_HOLDOUT_FLAGS = {
    "grant": (
        {"--store-dir", "--approved-by", "--approval-issue", "--factor-set-manifest", "--start", "--end"},
        {"--approved-by", "--factor-set-manifest"},
    ),
    "status": (
        {"--store-dir", "--manifest-hash", "--research-config-hash", "--unseal-id", "--target-start", "--target-end"},
        set(),
    ),
}


def _iter_bash_lines(text: str) -> list[tuple[int, str]]:
    lines = text.splitlines()
    out: list[tuple[int, str]] = []
    in_bash = False
    fence_start = 0
    buf: list[str] = []
    heredoc_end: str | None = None
    for idx, raw in enumerate(lines, start=1):
        if raw.strip().startswith("```"):
            fence = raw.strip()[3:].strip().lower()
            if not in_bash:
                if fence in ("bash", "sh"):
                    in_bash = True
                    fence_start = idx
                    buf = []
                    heredoc_end = None
            else:
                joined = "\n".join(buf)
                # 拆分多行注释外的逻辑行（处理行尾反斜杠续行）
                logical = joined.replace("\\\n", " ")
                for off, ln in enumerate(logical.splitlines()):
                    s = ln.strip()
                    if not s or s.startswith("#"):
                        continue
                    for seg in re.split(r"\s+(?:&&|\|\||\|)\s+", s):
                        out.append((fence_start + 1 + off, seg.strip()))
                in_bash = False
            continue
        if in_bash:
            s = raw.strip()
            if heredoc_end is not None:
                if s == heredoc_end:
                    heredoc_end = None
                continue
            m_hd = re.search(r"<<\s*'?([A-Za-z_]+)'?", raw)
            if m_hd:
                heredoc_end = m_hd.group(1)
                # heredoc 启动行本身（如 python - <<'PY'）保留以便检查 python 调用
            buf.append(raw)
    return out


def _flags_of(tokens: list[str], bool_flags: set[str]) -> dict[str, str | bool]:
    seen: dict[str, str | bool] = {}
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if not t.startswith("--"):
            i += 1
            continue
        if "=" in t:
            f, v = t.split("=", 1)
            seen[f] = v
        elif t in bool_flags:
            seen[t] = True
        elif i + 1 < len(tokens) and not tokens[i + 1].startswith("--"):
            seen[t] = tokens[i + 1]
            i += 2
            continue
        else:
            seen[t] = True
        i += 1
    return seen


def verify_doc_examples(doc_path: Path, contract_path: Path) -> dict:
    text = doc_path.read_text(encoding="utf-8")
    doc = json.loads(contract_path.read_text(encoding="utf-8"))
    cmds = {c["name"]: c for c in doc["cli"]["commands"]}
    errors: list[str] = []
    stats = {"inspect": 0, "materialize": 0, "research": 0, "apply": 0}
    checked_holdout = 0
    lines = _iter_bash_lines(text)

    for lineno, seg in lines:
        # 去掉行内注释（仅简单无引号井号场景；手册示例避免行内注释）
        for m in _QSTOCK_FACTOR_RE.finditer(seg):
            sub, rest = m.group(1), m.group(2).strip()
            try:
                tokens = shlex.split(rest)
            except ValueError as exc:
                errors.append(f"line {lineno}: qstock-factor {sub} shlex 解析失败: {exc}")
                continue
            seen, ferr = parse_forwarded_flags(sub, tokens, cmds[sub])
            if ferr is not None or seen is None:
                errors.append(f"line {lineno}: qstock-factor {sub} {ferr}")
                continue
            stats[sub] += 1
            if sub == "apply":
                mode = seen.get("--mode")
                if mode == "backtest" and ("--start" not in seen or "--end" not in seen):
                    errors.append(f"line {lineno}: apply --mode backtest 示例缺 --start/--end")
                if mode == "signal" and ("--start" in seen or "--end" in seen):
                    errors.append(f"line {lineno}: apply --mode signal 示例禁带 --start/--end")

        for m in _HOLDOUT_ADMIN_RE.finditer(seg):
            sub, rest = m.group(1), m.group(2).strip()
            try:
                tokens = shlex.split(rest)
            except ValueError as exc:
                errors.append(f"line {lineno}: holdout_admin {sub} shlex 解析失败: {exc}")
                continue
            allowed, required = _HOLDOUT_FLAGS[sub]
            seen = _flags_of(tokens, bool_flags=set())
            bad = set(seen) - allowed
            missing = required - set(seen)
            if bad:
                errors.append(f"line {lineno}: holdout_admin {sub} 未知参数 {sorted(bad)}")
            if missing:
                errors.append(f"line {lineno}: holdout_admin {sub} 缺必填参数 {sorted(missing)}")
            checked_holdout += 1

    for sub, cnt in stats.items():
        if cnt == 0:
            errors.append(f"手册缺少子命令 {sub} 的可执行示例")
    return {
        "ok": not errors,
        "doc": str(doc_path),
        "checked_qstock_factor_commands": sum(stats.values()),
        "subcommand_counts": stats,
        "checked_holdout_admin_commands": checked_holdout,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="校验手册 qstock-factor / holdout_admin 示例参数与契约一致")
    p.add_argument("--doc", default=str(_REPO_ROOT / "docs" / "factor-cli.md"))
    p.add_argument("--contract", default=str(_REPO_ROOT / "docs" / "contracts" / "qstock-factor-contract.json"))
    args = p.parse_args(argv)
    res = verify_doc_examples(Path(args.doc), Path(args.contract))
    sys.stdout.write(json.dumps(res, ensure_ascii=False, sort_keys=True) + "\n")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
