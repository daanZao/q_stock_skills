#!/usr/bin/env python3
"""可追踪外部契约锚点（issue #238）。

纯 stdlib 黑盒工具，不 import qstock_mcp 内部模块：

- capture：通过真实 stdio JSON-RPC（initialize + notifications/initialized +
  tools/list）捕获 MCP 工具名与完整 wire inputSchema，并通过真实
  `qstock-scheduler --help` 捕获 CLI 子命令清单，写出确定性快照 JSON。
- verify：以基线快照为准，严格比较工具名、每工具 inputSchema 与 CLI 命令集，
  输出结构化 JSON diff；一致退出 0，有差异退出 1。
"""

import argparse
import json
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

SCHEMA_VERSION = 1
ISSUE = 238
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MCP_SERVER = str(REPO_ROOT / ".venv" / "bin" / "qstock-mcp")
DEFAULT_CLI = str(REPO_ROOT / ".venv" / "bin" / "qstock-scheduler")
EXCLUDED_TOOLS = sorted(
    [
        "import_board_classification",
        "import_sw_industry_meta",
        "fetch_market_snapshot",
        "fetch_board_snapshot",
    ]
)
PROTOCOL_VERSION = "2025-06-18"
REQUEST_TIMEOUT = 30.0


class ContractError(RuntimeError):
    """真实入口采集或基线读取失败。"""


def _stderr_drain(stream, chunks):
    try:
        for line in iter(stream.readline, ""):
            chunks.append(line)
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def _stdout_reader(stream, inbox):
    try:
        for line in iter(stream.readline, ""):
            text = line.strip()
            if text:
                inbox.put(text)
    except Exception as exc:
        inbox.put(exc)
    finally:
        inbox.put(None)


def _send_message(proc, message):
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
    proc.stdin.flush()


def _next_response(inbox, request_id, stderr_chunks, deadline):
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ContractError(
                f"MCP tools/list 超时等待响应 id={request_id}"
            )
        try:
            item = inbox.get(timeout=remaining)
        except queue.Empty:
            continue
        if item is None:
            detail = "".join(stderr_chunks)[-2000:]
            raise ContractError(
                f"MCP server 在响应 id={request_id} 前退出；stderr: {detail}"
            )
        if isinstance(item, Exception):
            raise ContractError(f"读取 MCP stdout 失败: {item}")
        try:
            payload = json.loads(item)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("id") != request_id:
            continue
        if "error" in payload:
            raise ContractError(
                f"MCP JSON-RPC 错误 id={request_id}: "
                f"{json.dumps(payload['error'], ensure_ascii=False)}"
            )
        if "result" in payload:
            return payload["result"]


def _request(proc, inbox, stderr_chunks, request_id, method, params):
    _send_message(
        proc,
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params,
        },
    )
    return _next_response(
        inbox, request_id, stderr_chunks, time.monotonic() + REQUEST_TIMEOUT
    )


def _terminate_process(proc):
    if proc.stdin is not None:
        try:
            proc.stdin.close()
        except Exception:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def capture_mcp_tools(mcp_server):
    try:
        proc = subprocess.Popen(
            [mcp_server],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
    except OSError as exc:
        raise ContractError(f"无法启动 MCP server {mcp_server!r}: {exc}") from exc

    inbox = queue.Queue()
    stderr_chunks = []
    stdout_thread = threading.Thread(
        target=_stdout_reader, args=(proc.stdout, inbox), daemon=True
    )
    stderr_thread = threading.Thread(
        target=_stderr_drain, args=(proc.stderr, stderr_chunks), daemon=True
    )
    stdout_thread.start()
    stderr_thread.start()
    try:
        init_result = _request(
            proc,
            inbox,
            stderr_chunks,
            1,
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "qstock-external-contract", "version": "1.0.0"},
            },
        )
        if not isinstance(init_result, dict):
            raise ContractError("MCP initialize 响应 result 非对象")
        _send_message(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

        raw_tools = []
        cursor = None
        request_id = 2
        while True:
            params = {} if cursor is None else {"cursor": cursor}
            result = _request(proc, inbox, stderr_chunks, request_id, "tools/list", params)
            request_id += 1
            if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
                raise ContractError("MCP tools/list 响应缺少 result.tools 列表")
            raw_tools.extend(result["tools"])
            cursor = result.get("nextCursor")
            if not cursor:
                break
    finally:
        _terminate_process(proc)
        stdout_thread.join(timeout=2)
        stderr_thread.join(timeout=2)

    tools_by_name = {}
    for tool in raw_tools:
        if not isinstance(tool, dict):
            raise ContractError("MCP tools/list 返回了非对象工具项")
        name = tool.get("name")
        schema = tool.get("inputSchema")
        if not isinstance(name, str) or not name:
            raise ContractError(f"MCP 工具缺少有效 name: {tool!r}")
        if not isinstance(schema, dict):
            raise ContractError(f"MCP 工具 {name} 缺少对象 inputSchema")
        if name in tools_by_name:
            raise ContractError(f"MCP 工具名重复: {name}")
        tools_by_name[name] = schema

    return [
        {"name": name, "inputSchema": tools_by_name[name]}
        for name in sorted(tools_by_name)
    ]


def capture_cli_commands(cli):
    try:
        proc = subprocess.run(
            [cli, "--help"],
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=REQUEST_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ContractError(f"运行 CLI --help 失败 {cli!r}: {exc}") from exc
    if proc.returncode != 0:
        raise ContractError(
            f"CLI --help 退出码 {proc.returncode}; stderr: {proc.stderr[-2000:]}"
        )
    match = re.search(r"\{([^{}]+)\}", proc.stdout)
    if not match:
        raise ContractError("无法从 CLI --help 解析子命令清单")
    commands = [
        token.strip() for token in match.group(1).split(",") if token.strip()
    ]
    if not commands:
        raise ContractError("CLI --help 子命令清单为空")
    if len(commands) != len(set(commands)):
        raise ContractError("CLI --help 子命令清单包含重复项")
    return sorted(commands)


def capture_contract(mcp_server, cli):
    tools = capture_mcp_tools(mcp_server)
    commands = capture_cli_commands(cli)
    return {
        "schema_version": SCHEMA_VERSION,
        "issue": ISSUE,
        "mcp": {"tool_count": len(tools), "tools": tools},
        "cli": {"command_count": len(commands), "commands": commands},
        "excluded_tools": list(EXCLUDED_TOOLS),
    }


def serialize_contract(contract):
    return json.dumps(contract, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _load_baseline(path):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ContractError(f"无法读取基线 {path!r}: {exc}") from exc
    try:
        contract = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ContractError(f"基线不是有效 JSON {path!r}: {exc}") from exc
    if not isinstance(contract, dict):
        raise ContractError("基线顶层必须是 JSON 对象")
    if contract.get("schema_version") != SCHEMA_VERSION:
        raise ContractError(
            f"基线 schema_version 必须为 {SCHEMA_VERSION}，"
            f"实际 {contract.get('schema_version')!r}"
        )
    if contract.get("issue") != ISSUE:
        raise ContractError(
            f"基线 issue 必须为 {ISSUE}，实际 {contract.get('issue')!r}"
        )
    mcp_section = contract.get("mcp")
    cli_section = contract.get("cli")
    if not isinstance(mcp_section, dict) or not isinstance(
        mcp_section.get("tools"), list
    ):
        raise ContractError("基线缺少 mcp.tools 列表")
    if not isinstance(cli_section, dict) or not isinstance(
        cli_section.get("commands"), list
    ):
        raise ContractError("基线缺少 cli.commands 列表")
    for tool in mcp_section["tools"]:
        if (
            not isinstance(tool, dict)
            or not isinstance(tool.get("name"), str)
            or not isinstance(tool.get("inputSchema"), dict)
        ):
            raise ContractError("基线 mcp.tools 项必须含 name 与对象 inputSchema")
    if not all(isinstance(cmd, str) for cmd in cli_section["commands"]):
        raise ContractError("基线 cli.commands 必须全部为字符串")
    return contract


def _tools_map(contract):
    return {
        tool["name"]: tool["inputSchema"] for tool in contract["mcp"]["tools"]
    }


def diff_contracts(baseline, actual):
    baseline_tools = _tools_map(baseline)
    actual_tools = _tools_map(actual)
    missing_tools = sorted(set(baseline_tools) - set(actual_tools))
    unexpected_tools = sorted(set(actual_tools) - set(baseline_tools))
    schema_changed = []
    for name in sorted(set(baseline_tools) & set(actual_tools)):
        if baseline_tools[name] != actual_tools[name]:
            schema_changed.append(
                {
                    "name": name,
                    "baseline": baseline_tools[name],
                    "actual": actual_tools[name],
                }
            )

    baseline_commands = set(baseline["cli"]["commands"])
    actual_commands = set(actual["cli"]["commands"])
    cli_missing = sorted(baseline_commands - actual_commands)
    cli_unexpected = sorted(actual_commands - baseline_commands)

    differences = {
        "mcp_tools": {
            "missing": missing_tools,
            "unexpected": unexpected_tools,
            "schema_changed": schema_changed,
        },
        "cli_commands": {
            "missing": cli_missing,
            "unexpected": cli_unexpected,
        },
    }
    ok = not (
        missing_tools
        or unexpected_tools
        or schema_changed
        or cli_missing
        or cli_unexpected
    )
    return ok, differences


def _emit(payload):
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def _build_parser():
    parser = argparse.ArgumentParser(
        description="捕获并校验 qstock 外部契约锚点（MCP 14 工具与 CLI 子命令）"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    capture = subparsers.add_parser("capture", help="捕获真实外部契约并写快照 JSON")
    capture.add_argument("--output", required=True, help="快照输出路径")
    capture.add_argument(
        "--mcp-server", default=DEFAULT_MCP_SERVER, help="qstock-mcp 可执行路径"
    )
    capture.add_argument("--cli", default=DEFAULT_CLI, help="qstock-scheduler 可执行路径")

    verify = subparsers.add_parser("verify", help="以基线快照严格校验当前外部契约")
    verify.add_argument("--baseline", required=True, help="基线快照路径")
    verify.add_argument(
        "--mcp-server", default=DEFAULT_MCP_SERVER, help="qstock-mcp 可执行路径"
    )
    verify.add_argument("--cli", default=DEFAULT_CLI, help="qstock-scheduler 可执行路径")
    return parser


def main(argv=None):
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "capture":
            contract = capture_contract(args.mcp_server, args.cli)
            output = Path(args.output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(serialize_contract(contract).encode("utf-8"))
            _emit(
                {
                    "ok": True,
                    "output": str(output),
                    "schema_version": contract["schema_version"],
                    "issue": contract["issue"],
                    "tool_count": contract["mcp"]["tool_count"],
                    "command_count": contract["cli"]["command_count"],
                }
            )
            return 0

        baseline = _load_baseline(args.baseline)
        actual = capture_contract(args.mcp_server, args.cli)
        ok, differences = diff_contracts(baseline, actual)
        _emit(
            {
                "ok": ok,
                "baseline": args.baseline,
                "schema_version": SCHEMA_VERSION,
                "issue": ISSUE,
                "differences": differences,
            }
        )
        return 0 if ok else 1
    except ContractError as exc:
        payload = {"ok": False, "error": str(exc)}
        if getattr(args, "baseline", None):
            payload["baseline"] = args.baseline
        _emit(payload)
        return 1


if __name__ == "__main__":
    sys.exit(main())
