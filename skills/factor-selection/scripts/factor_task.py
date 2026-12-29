#!/usr/bin/env python3
"""factor-selection 方法论 skill 的薄任务包装（纯 stdlib）。

只做三件事：
1. 参数校验（对照 docs/contracts/qstock-factor-contract.json 校验旗标/必填/choices/互斥，
   显式清单与 Holdout unseal 安全护栏）；
2. 子进程调用 qstock-factor <subcommand> ...（超时整进程组终止）；
3. 原样透传 stdout JSON、exit code 与输出路径，并核对 recompute_check 与主验收字段。

禁止职责：不写因子公式/IC/LP 计算，不访问 DB/HTTP/MCP，不签发 Holdout 授权，
不修改默认指针或执行审批迁移，不自动重试或改参数重跑。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_CONTRACT = _REPO_ROOT / "docs" / "contracts" / "qstock-factor-contract.json"
_SCHEMA = "factor_task_wrapper/v1"
_WRAPPER_EXIT_RECOMPUTE_FAILED = 3
_WRAPPER_EXIT_TIMEOUT = 124


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    sys.stdout.flush()


def _reject(reason: str, detail: str) -> int:
    _emit({
        "schema_version": _SCHEMA,
        "wrapper_status": "invalid_arguments",
        "exit_code": 2,
        "error_kind": "wrapper_invalid_arguments",
        "reason": reason,
        "message": detail,
        "child_invoked": False,
        "stop_rule": "stop_on_nonzero_exit_no_retry_no_param_change",
    })
    return 2


def _load_contract(path: Path) -> dict[str, dict[str, Any]]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    cmds = doc["cli"]["commands"]
    return {c["name"]: c for c in cmds}


def parse_forwarded_flags(
    subcommand: str,
    tokens: list[str],
    cmd_spec: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    """按契约解析转发旗标；返回 (seen, error_detail)。纯函数、不调用子进程。"""
    params = {p["flag"]: p for p in cmd_spec.get("parameters", [])}
    seen: dict[str, Any] = {}
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if not tok.startswith("--"):
            return None, f"非旗标位置参数 {tok!r}（qstock-factor 不接受位置参数）"
        if "=" in tok:
            flag, val = tok.split("=", 1)
            attached = True
        else:
            flag, val, attached = tok, None, False
        p = params.get(flag)
        if p is None:
            return None, f"未知旗标 {flag!r}（不在 {subcommand} 契约旗标集合内）"
        is_bool = p.get("type") == "bool"
        if is_bool:
            if attached:
                return None, f"布尔旗标 {flag} 不接受 =value 形式"
            seen[flag] = True
            i += 1
            continue
        if flag == "--emit-candidate-manifest":
            # 引擎 argparse nargs='?' const=True：可不带值（默认路径）或带路径值
            if attached:
                if not val:
                    return None, f"{flag}=value 的值不能为空"
                seen[flag] = val
            elif i + 1 < n and not tokens[i + 1].startswith("--"):
                seen[flag] = tokens[i + 1]
                i += 2
                continue
            else:
                seen[flag] = True
            i += 1
            continue
        if attached:
            if not val:
                return None, f"{flag} 的值不能为空"
            seen[flag] = val
            i += 1
            continue
        if i + 1 >= n or tokens[i + 1].startswith("--"):
            return None, f"旗标 {flag} 缺少值"
        seen[flag] = tokens[i + 1]
        i += 2

    for p in cmd_spec.get("parameters", []):
        if p.get("required") and p["flag"] not in seen:
            return None, f"缺少契约必填旗标 {p['flag']}"
        if p.get("choices") and p["flag"] in seen:
            v = seen[p["flag"]]
            if v not in p["choices"]:
                return None, f"旗标 {p['flag']} 取值 {v!r} 不在 choices {p['choices']} 内"
    return seen, None


def validate_semantics(subcommand: str, seen: dict[str, Any], allow_approved_default: bool, allow_holdout_unseal: bool) -> tuple[str, str] | None:
    """跨参数护栏：显式清单声明、Holdout unseal 防误触、模式/互斥检查。"""
    if subcommand != "inspect" and "--factor-set-manifest" not in seen and not allow_approved_default:
        return (
            "explicit_factor_set_manifest_required",
            f"{subcommand} 必须显式传 --factor-set-manifest；只有明确使用当前 approved_default 指针时才可加包装层 --allow-approved-default 并声明审批快照。",
        )
    if "--unseal-id" in seen and not allow_holdout_unseal:
        return (
            "holdout_unseal_requires_explicit_opt_in",
            "检测到 --unseal-id：包装层拒绝代跑任何 Holdout 解封，除非人类已用 qstock_holdout_admin.py grant 授权并显式加 --allow-holdout-unseal。",
        )
    if subcommand == "research":
        if "--all-factors" in seen and "--quantile-factors" in seen:
            return "mutually_exclusive_quantile_flags", "--all-factors 与 --quantile-factors 互斥"
        if "--emit-candidate-manifest" in seen and "--run-selection-rule" not in seen:
            return "candidate_manifest_requires_rule", "--emit-candidate-manifest 必须配 --run-selection-rule"
        if "--run-selection-rule" in seen and seen["--run-selection-rule"] != "local_screen_abs_ir_v1":
            return "unsupported_selection_rule", "本地硬筛选规则仅支持 local_screen_abs_ir_v1"
    if subcommand == "apply":
        mode = seen.get("--mode")
        if mode == "backtest" and ("--start" not in seen or "--end" not in seen):
            return "backtest_requires_start_end", "apply --mode backtest 必须显式传 --start 与 --end"
        if mode == "signal" and ("--start" in seen or "--end" in seen):
            return "signal_forbids_start_end", "apply --mode signal 禁用 --start/--end（信号日请用 --as-of-date）"
        if ("--as-of-open" in seen) != ("--open-input-snapshot" in seen):
            return "as_of_open_pair_required", "--as-of-open 与 --open-input-snapshot 必须成对出现"
        if "--tc" in seen and seen.get("--simulation-mode") != "report_sim":
            return "tc_requires_report_sim", "--tc 仅允许在 --simulation-mode report_sim 下使用"
        if "--scenario-matrix" in seen and "--unseal-id" in seen:
            return "matrix_unseal_mutually_exclusive", "--scenario-matrix 与 --unseal-id 互斥（17 臂不能共享一次性授权）"
        if "--scenario-matrix" in seen and seen["--scenario-matrix"] != "default17":
            return "unsupported_scenario_matrix", "--scenario-matrix 仅支持 default17"
    return None


def _extract_paths(child: dict[str, Any], summary: dict[str, Any] | None) -> dict[str, str]:
    keys = (
        "output_dir", "report_dir", "report_path", "metrics_path", "artifact_dir", "application_dir",
        "summary_path", "snapshot_dir", "manifest_path", "run_manifest_path", "receipt_path",
        "candidate_manifest", "manifest_file_path",
    )
    out: dict[str, str] = {}
    for src in (child, summary or {}):
        if not isinstance(src, dict):
            continue
        for k in keys:
            v = src.get(k)
            if isinstance(v, str) and v and k not in out:
                out[k] = v
        if isinstance(src.get("candidate_manifest"), dict):
            cm = src["candidate_manifest"]
            for k in ("manifest_path", "path"):
                if isinstance(cm.get(k), str):
                    out.setdefault("candidate_manifest", cm[k])
    return out


def _read_summary_if_available(child: dict[str, Any]) -> dict[str, Any] | None:
    candidates: list[Path] = []
    if isinstance(child.get("summary_path"), str):
        candidates.append(Path(child["summary_path"]))
    for dkey in ("artifact_dir", "application_dir", "output_dir", "report_dir"):
        v = child.get(dkey)
        if isinstance(v, str) and v:
            candidates.append(Path(v) / "summary.json")
    for p in candidates:
        try:
            if p.is_file():
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except (OSError, ValueError):
            continue
    return None


def _first_present(sources: list[dict[str, Any]], key: str, default: Any = None) -> Any:
    for src in sources:
        if isinstance(src, dict) and key in src and src[key] is not None:
            return src[key]
    return default


def _build_envelope(subcommand: str, argv: list[str], rc: int, child: dict[str, Any] | None, raw_stdout: str) -> dict[str, Any]:
    summary = _read_summary_if_available(child) if isinstance(child, dict) else None
    sources = [s for s in (child, summary) if isinstance(s, dict)]
    rc_applicable = False
    rc_passed: bool | None = None
    for s in sources:
        if "recompute_check_passed" in s:
            rc_applicable = True
            rc_passed = s["recompute_check_passed"] is True
            break
        if isinstance(s.get("recompute_check"), dict):
            rc_applicable = True
            rc_passed = s["recompute_check"].get("passed") is True
            break
    main_acc = _first_present(sources, "main_acceptance_passed", None)
    block_reasons = _first_present(sources, "acceptance_block_reasons", []) or []
    severe = _first_present(sources, "severe_warnings", []) or []
    env: dict[str, Any] = {
        "schema_version": _SCHEMA,
        "subcommand": subcommand,
        "command_argv": argv,
        "exit_code": rc,
        "child_exit_code": rc,
        "child": child,
        "recompute_check_applicable": rc_applicable,
        "recompute_check_passed": rc_passed,
        "main_acceptance_passed": main_acc,
        "acceptance_block_reasons": list(block_reasons) if isinstance(block_reasons, list) else [str(block_reasons)],
        "severe_warnings": list(severe) if isinstance(severe, list) else [str(severe)],
        "paths": _extract_paths(child or {}, summary),
        "stop_rule": "stop_on_nonzero_exit_no_retry_no_param_change",
    }
    if rc != 0:
        env["wrapper_status"] = "child_error"
        env["error_kind"] = child.get("error_kind") if isinstance(child, dict) else None
        env["message"] = child.get("message") if isinstance(child, dict) else None
        if child is None:
            env["stdout_tail"] = raw_stdout[-2000:]
        return env
    if rc_applicable and rc_passed is False:
        env["wrapper_status"] = "recompute_check_failed"
        return env
    env["wrapper_status"] = "ok"
    return env


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="factor-selection 薄任务包装（参数校验 + 子进程透传）")
    parser.add_argument("--subcommand", required=True, help="qstock-factor 子命令：inspect/materialize/research/apply")
    parser.add_argument("--qstock-factor", default="qstock-factor", help="qstock-factor 可执行文件路径（默认 PATH 中的 qstock-factor）")
    parser.add_argument("--timeout-seconds", type=float, default=3600.0, help="子进程超时秒数（须 >0，超时整进程组终止）")
    parser.add_argument("--contract-path", default=str(_DEFAULT_CONTRACT), help="qstock-factor 契约 JSON 路径")
    parser.add_argument("--allow-approved-default", action="store_true", help="显式声明允许省略 --factor-set-manifest 使用当前 approved_default 指针")
    parser.add_argument("--allow-holdout-unseal", action="store_true", help="显式声明已有合法 Holdout grant，允许透传 --unseal-id（不签发授权）")
    args, unknown = parser.parse_known_args(argv)

    forwarded = list(unknown)
    if forwarded and forwarded[0] == "--":
        forwarded = forwarded[1:]

    try:
        timeout_s = float(args.timeout_seconds)
    except (TypeError, ValueError):
        timeout_s = float("nan")
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        return _reject("invalid_timeout", f"--timeout-seconds 须为有限正数，收到 {args.timeout_seconds!r}")

    try:
        cmds = _load_contract(Path(args.contract_path))
    except (OSError, ValueError, KeyError) as exc:
        return _reject("contract_unreadable", f"契约文件不可读: {exc}")

    subcommand = args.subcommand
    if subcommand not in cmds or subcommand not in ("inspect", "materialize", "research", "apply"):
        return _reject("unsupported_subcommand", f"不支持的子命令 {subcommand!r}（仅允许 inspect/materialize/research/apply）")

    seen, ferr = parse_forwarded_flags(subcommand, forwarded, cmds[subcommand])
    if ferr is not None or seen is None:
        return _reject("flag_validation_failed", ferr or "旗标解析失败")
    sem_err = validate_semantics(subcommand, seen, args.allow_approved_default, args.allow_holdout_unseal)
    if sem_err is not None:
        return _reject(sem_err[0], sem_err[1])

    cmd_argv = [str(args.qstock_factor), subcommand, *forwarded]
    proc = subprocess.Popen(
        cmd_argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        out, err = proc.communicate()
        _emit({
            "schema_version": _SCHEMA,
            "wrapper_status": "timeout",
            "subcommand": subcommand,
            "error_kind": "wrapper_subprocess_timeout",
            "timeout_seconds": timeout_s,
            "exit_code": _WRAPPER_EXIT_TIMEOUT,
            "child_exit_code": proc.returncode,
            "stdout_tail": (out or "")[-2000:],
            "stderr_tail": (err or "")[-1000:],
            "stop_rule": "stop_on_timeout_process_group_killed_no_retry",
        })
        return _WRAPPER_EXIT_TIMEOUT

    rc = int(proc.returncode or 0)
    raw_out = out or ""
    child: dict[str, Any] | None = None
    try:
        parsed = json.loads(raw_out.strip())
        if isinstance(parsed, dict):
            child = parsed
    except ValueError:
        lines = [ln for ln in raw_out.splitlines() if ln.strip()]
        for ln in reversed(lines):
            try:
                parsed = json.loads(ln)
                if isinstance(parsed, dict):
                    child = parsed
                    break
            except ValueError:
                continue

    env = _build_envelope(subcommand, cmd_argv, rc, child, raw_out)
    env["child_invoked"] = True
    _emit(env)
    if rc != 0:
        return rc if rc in (1, 2) else 1
    if env["wrapper_status"] == "recompute_check_failed":
        return _WRAPPER_EXIT_RECOMPUTE_FAILED
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
