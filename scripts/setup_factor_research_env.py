#!/usr/bin/env python3
"""构建并自检 AlphaPurify 隔离 venv（Spec #459 T4 / #466 / ADR 0045）。

纪律：
- 默认 venv 为 ``~/.venvs/qstock-factor-research``（仓库外、Python 3.11），绝不写主仓 ``.venv``；
- 两步安装：先按 ``requirements/factor-research.lock`` 安装锁定依赖（polars==1.35.2 等），
  再用 ``--no-deps`` 非 editable 安装 ``git+...@<40位commit_sha>``，避免上游 unpinned polars 覆盖锁版本；
- 安装后自检在目标 venv 解释器子进程中执行（检查 Python 版本、`direct_url.json` commit 与非 editable、
  18 项锁定版本逐一一致、零 PG 驱动包、E1/E2 能力存在、requirements lock sha256）；
- 本脚本仅用标准库，可在任意系统 Python 下运行；stdout 单 JSON。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_VENV = Path.home() / ".venvs" / "qstock-factor-research"
LOCK_PATH = REPO_ROOT / "requirements" / "alphapurify.lock.json"
REQ_LOCK_PATH = REPO_ROOT / "requirements" / "factor-research.lock"

SELF_CHECK_TEMPLATE = r'''
import importlib.metadata as md
import json
import pathlib
import platform
import sys

lock = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
req_lock = pathlib.Path(sys.argv[2])
errors = []

expected_py = tuple(int(x) for x in lock["python_version"].split(".")[:2])
if sys.version_info[:2] != expected_py:
    errors.append(f"python_version {platform.python_version()} != {lock['python_version']}")

import hashlib
actual_req_sha = hashlib.sha256(req_lock.read_bytes()).hexdigest()
if actual_req_sha != lock["requirements_lock_sha256"]:
    errors.append("requirements_lock_sha256 mismatch")

try:
    dist = md.distribution("alphapurify")
except Exception as exc:
    print(json.dumps({"ok": False, "errors": [f"alphapurify dist missing: {exc}"]}))
    sys.exit(1)

raw_direct = dist.read_text("direct_url.json")
direct = json.loads(raw_direct) if raw_direct else {}
commit_id = (direct.get("vcs_info") or {}).get("commit_id")
if commit_id != lock["commit_sha"]:
    errors.append(f"direct_url commit {commit_id} != {lock['commit_sha']}")
if (direct.get("dir_info") or {}).get("editable"):
    errors.append("alphapurify installed editable=True (must be non-editable)")

pins = {}
for line in req_lock.read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if line and not line.startswith("#") and "==" in line:
        k, v = line.split("==", 1)
        pins[k.strip()] = v.strip()
for pkg, ver in pins.items():
    try:
        got = md.version(pkg)
    except Exception:
        got = None
    if got != ver:
        errors.append(f"{pkg}=={got} != locked {ver}")

for forbidden in ("psycopg2", "psycopg2-binary", "psycopg", "asyncpg", "pg8000"):
    try:
        md.version(forbidden)
    except Exception:
        continue
    errors.append(f"PG driver {forbidden} must not exist in AP venv")

from alphapurify import FactorAnalyzer
import inspect

caps = lock.get("capabilities") or {}
e2_flag = bool(caps.get("E2")) if isinstance(caps, dict) else ("E2" in caps)
has_e2 = hasattr(FactorAnalyzer, "calc_stats_for_horizons")
if has_e2 != e2_flag:
    errors.append(f"E2 capability mismatch: {has_e2} vs {e2_flag}")
if caps.get("E1") if isinstance(caps, dict) else "E1" in caps:
    if "fill_nan" not in inspect.getsource(FactorAnalyzer.calc_stats_for_horizon):
        errors.append("E1 fill_nan marker missing in calc_stats_for_horizon")

print(json.dumps({"ok": not errors, "errors": errors, "commit_id": commit_id}))
sys.exit(0 if not errors else 1)
'''


def _find_uv(explicit: str | None) -> str | None:
    if explicit:
        p = Path(explicit).expanduser()
        return str(p) if p.is_file() and os.access(p, os.X_OK) else None
    found = shutil.which("uv")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "uv"
    if fallback.is_file() and os.access(fallback, os.X_OK):
        return str(fallback)
    return None


def _validate_venv_target(venv: Path) -> str | None:
    rv = venv.resolve()
    if rv == REPO_ROOT.resolve() or REPO_ROOT.resolve() in rv.parents:
        return f"AP venv 必须在主仓仓库之外（禁止仓库内路径）: {rv}"
    sys_prefix = Path(sys.prefix).resolve()
    base_prefix = Path(sys.base_prefix).resolve()
    if rv == sys_prefix or rv == base_prefix or rv in sys_prefix.parents:
        return f"AP venv 不得覆盖当前运行解释器或主仓 .venv: {rv}"
    if rv.name == ".venv":
        return f"拒绝覆盖名为 .venv 的现有环境（默认应为 qstock-factor-research）: {rv}"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--venv", default=None, help="隔离 venv 目录（默认 $HOME/.venvs/qstock-factor-research）")
    parser.add_argument("--uv", default=None, help="uv 可执行文件路径（默认 PATH / ~/.local/bin/uv）")
    parser.add_argument("--recreate", action="store_true", help="已存在 venv 时用 uv venv --clear 重建")
    parser.add_argument("--dry-run", action="store_true", help="只输出计划命令，不执行任何安装")
    args = parser.parse_args(argv)

    venv = Path(args.venv).expanduser() if args.venv else Path.home() / ".venvs" / "qstock-factor-research"
    err = _validate_venv_target(venv)
    if err:
        print(json.dumps({"ok": False, "error": err}, ensure_ascii=False))
        return 2

    try:
        lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": f"读取 lock JSON 失败: {exc}"}, ensure_ascii=False))
        return 2

    actual_sha = hashlib.sha256(REQ_LOCK_PATH.read_bytes()).hexdigest()
    if actual_sha != lock.get("requirements_lock_sha256"):
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": f"requirements lock sha256 不一致: {actual_sha} != {lock.get('requirements_lock_sha256')}",
                },
                ensure_ascii=False,
            )
        )
        return 2

    uv = _find_uv(args.uv)
    if not uv:
        print(json.dumps({"ok": False, "error": "找不到 uv 可执行文件"}, ensure_ascii=False))
        return 2

    py_bin = venv / "bin" / "python"
    venv_cmd = [
        uv,
        "venv",
        "--python",
        str(lock["python_version"]),
        "--python-preference",
        "only-managed",
    ]
    if args.recreate:
        venv_cmd.append("--clear")
    venv_cmd.append(str(venv))

    req_url = f"git+{lock['repo_url']}" if not lock["repo_url"].startswith("git+") else lock["repo_url"]
    install_ref = f"{req_url}@{lock['commit_sha']}"

    cmd_deps = [uv, "pip", "install", "--python", str(py_bin), "-r", str(REQ_LOCK_PATH)]
    cmd_ap = [uv, "pip", "install", "--python", str(py_bin), "--no-deps", install_ref]
    steps = [venv_cmd, cmd_deps, cmd_ap]

    plan: dict[str, Any] = {
        "ok": True,
        "dry_run": bool(args.dry_run),
        "venv": str(venv),
        "python": str(py_bin),
        "commit_sha": lock["commit_sha"],
        "requirements_lock_sha256": actual_sha,
        "install_ref": install_ref,
        "steps": steps,
        "build_record_path": str(venv / "ap_env_build_record.json"),
    }
    if args.dry_run:
        print(json.dumps(plan, ensure_ascii=False, sort_keys=True))
        return 0

    logs: list[dict[str, Any]] = []
    for i, cmd in enumerate(steps):
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=1800)
        logs.append(
            {
                "step": i,
                "returncode": proc.returncode,
                "stdout_tail": proc.stdout[-2000:],
                "stderr_tail": proc.stderr[-2000:],
            }
        )
        if proc.returncode != 0:
            print(
                json.dumps(
                    {"ok": False, "venv": str(venv), "failed_step": i, "logs": logs},
                    ensure_ascii=False,
                )
            )
            return 1

    with tempfile.TemporaryDirectory(prefix="ap_self_check_") as td:
        sc_path = Path(td) / "self_check.py"
        sc_path.write_text(SELF_CHECK_TEMPLATE, encoding="utf-8")
        sc = subprocess.run(
            [str(py_bin), "-B", str(sc_path), str(LOCK_PATH), str(REQ_LOCK_PATH)],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    try:
        sc_json = json.loads(sc.stdout.strip().splitlines()[-1]) if sc.stdout.strip() else {}
    except ValueError:
        sc_json = {"ok": False, "raw_stdout_tail": sc.stdout[-1000:]}
    ok = sc.returncode == 0 and bool(sc_json.get("ok"))
    record_path = venv / "ap_env_build_record.json"
    build_record = {
        "venv": str(venv),
        "commit_sha": lock["commit_sha"],
        "base_commit_sha": lock.get("base_commit_sha"),
        "patch_ids": lock.get("patch_ids"),
        "python_version": lock.get("python_version"),
        "requirements_lock_sha256": actual_sha,
        "install_ref": install_ref,
        "self_check_ok": ok,
        "self_check": sc_json,
        "uv_steps": steps,
    }
    record_tmp = record_path.with_name(f".{record_path.name}.{os.getpid()}.tmp")
    record_tmp.write_text(json.dumps(build_record, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    os.replace(record_tmp, record_path)
    print(
        json.dumps(
            {
                "ok": ok,
                "venv": str(venv),
                "python": str(py_bin),
                "commit_sha": lock["commit_sha"],
                "requirements_lock_sha256": actual_sha,
                "build_record_path": str(record_path),
                "self_check": sc_json,
                "self_check_stderr_tail": sc.stderr[-1500:],
                "logs": logs,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
