"""外部契约锚点黑盒测试（issue #238）。

通过真实 stdio JSON-RPC 与真实 `qstock-scheduler --help` 校验
scripts/qstock_external_contract.py 的 capture / verify 行为，以及入库基线
docs/contracts/qstock-external-contract.json 的固定结构。
"""

import ast
import copy
import json
import os
import subprocess
import sys

from pathlib import Path

import pytest

from tests.support.fixtures import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "qstock_external_contract.py"
BASELINE = REPO_ROOT / "docs" / "contracts" / "qstock-external-contract.json"
MCP_SERVER = str(REPO_ROOT / ".venv" / "bin" / "qstock-mcp")
CLI = str(REPO_ROOT / ".venv" / "bin" / "qstock-scheduler")

EXPECTED_TOOL_NAMES = sorted(
    [
        "query_amount_rank",
        "query_daily_qfq",
        "query_financials",
        "query_weekly_qfq",
        "query_overseas_daily",
        "query_consensus_forecast",
        "query_stock_fund_flow",
        "query_index_daily",
        "query_index_minute60",
        "query_minute60_qfq",
        "query_sw_board_daily",
        "query_snapshot",
        "query_board_data",
        "query_collection_log",
        "mx_search",
        "query_news",
        "save_conclusion",
        "query_conclusions",
        "get_fundamentals",
        "mx_query",
        "baostock_lock",
    ]
)
EXCLUDED_TOOLS = sorted(
    [
        "import_board_classification",
        "import_sw_industry_meta",
        "fetch_market_snapshot",
        "fetch_board_snapshot",
    ]
)
EXPECTED_CLI_COMMANDS = sorted(
    [
        "abnormal-monitor",
        "auction-opportunity",
        "init",
        "auction-snapshot",
        "close",
        "morning",
        "global-close",
        "backfill",
        "qfq-backfill",
        "restore-backup",
        "restore-verify",
        "qfq-restore-baseline",
        "qfq-catchup",
        "qfq-event-witness",
        "qfq-refresh",
        "qfq-restore",
        "direct-export",
        "derived-replay",
        "direct-restore",
        "sw-boards",
        "sw-dict",
        "sw-meta",
        "daily",
        "fundamentals",
        "snapshot",
        "index",
        "coverage",
        "lhb",
        "limitpool",
        "hotpool",
        "ipo-calendar",
        "parity",
        "stock-list",
        "stock-notice",
        "baostock-lock",
        "financials-store",
        "zt-pool-repair",
        "mx-consensus",
        "mx-flow",
    ]
)


def _load_baseline() -> dict:
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def _no_db_env() -> dict:
    env = dict(os.environ)
    for key in ("PG_DSN", "MCP_PG_DSN", "QSTOCK_TEST_PG_DSN", "MX_APIKEY"):
        env.pop(key, None)
    env["PG_DSN"] = "postgresql://127.0.0.1:1/qstock_contract_no_pg"
    env["MCP_PG_DSN"] = "postgresql://127.0.0.1:1/qstock_contract_no_pg"
    return env


def _run_script(args: list[str], timeout: int = 90) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(REPO_ROOT),
        env=_no_db_env(),
        text=True,
        capture_output=True,
        timeout=timeout,
    )


def _run_verify(baseline: Path) -> tuple[subprocess.CompletedProcess, dict]:
    proc = _run_script(
        [
            "verify",
            "--baseline",
            str(baseline),
            "--mcp-server",
            MCP_SERVER,
            "--cli",
            CLI,
        ]
    )
    return proc, json.loads(proc.stdout)


def _write_mutated_baseline(tmp_path: Path, mutate) -> Path:
    contract = copy.deepcopy(_load_baseline())
    mutate(contract)
    path = tmp_path / "baseline.json"
    path.write_text(
        json.dumps(contract, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return path


def test_baseline_snapshot_is_self_consistent_and_canonical():
    raw = BASELINE.read_text(encoding="utf-8")
    contract = _load_baseline()

    assert set(contract) == {"schema_version", "issue", "mcp", "cli", "excluded_tools"}
    assert contract["schema_version"] == 1
    assert contract["issue"] == 238

    mcp = contract["mcp"]
    assert set(mcp) == {"tool_count", "tools"}
    assert mcp["tool_count"] == len(mcp["tools"]) == 21
    names = [tool["name"] for tool in mcp["tools"]]
    assert names == EXPECTED_TOOL_NAMES
    assert names == sorted(set(names))
    assert mcp["tool_count"] == 21
    for tool in mcp["tools"]:
        assert set(tool) == {"name", "inputSchema"}
        assert isinstance(tool["inputSchema"], dict)
        assert tool["inputSchema"]["type"] == "object"
        assert isinstance(tool["inputSchema"]["properties"], dict)

    cli = contract["cli"]
    assert set(cli) == {"command_count", "commands"}
    assert cli["command_count"] == len(cli["commands"]) == 39
    assert cli["commands"] == EXPECTED_CLI_COMMANDS
    assert cli["commands"] == sorted(set(cli["commands"]))
    assert "sw-meta" in cli["commands"]
    assert "sw-dict" in cli["commands"]

    assert contract["excluded_tools"] == EXCLUDED_TOOLS
    assert len(contract["excluded_tools"]) == 4
    assert set(contract["excluded_tools"]).isdisjoint(names)

    assert raw.endswith("\n")
    assert not raw.endswith("\n\n")
    assert raw == json.dumps(contract, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    assert "generated_at" not in raw
    assert "timestamp" not in raw


def test_script_is_pure_stdlib_and_does_not_import_qstock_mcp():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported.add(node.module.split(".")[0])
    assert "qstock_mcp" not in imported
    assert imported <= set(sys.stdlib_module_names), imported - set(sys.stdlib_module_names)


def test_verify_matches_committed_baseline_with_real_executables():
    proc, result = _run_verify(BASELINE)

    assert proc.returncode == 0, proc.stderr
    assert result == {
        "ok": True,
        "baseline": str(BASELINE),
        "schema_version": 1,
        "issue": 238,
        "differences": {
            "mcp_tools": {
                "missing": [],
                "unexpected": [],
                "schema_changed": [],
            },
            "cli_commands": {"missing": [], "unexpected": []},
        },
    }


def test_capture_reproduces_committed_baseline_byte_for_byte(tmp_path):
    output = tmp_path / "captured.json"
    proc = _run_script(
        [
            "capture",
            "--output",
            str(output),
            "--mcp-server",
            MCP_SERVER,
            "--cli",
            CLI,
        ]
    )

    assert proc.returncode == 0, proc.stderr
    assert output.exists()
    assert output.read_bytes() == BASELINE.read_bytes()


def test_verify_detects_tool_input_schema_drift(tmp_path):
    def mutate(contract):
        for tool in contract["mcp"]["tools"]:
            if tool["name"] == "mx_search":
                tool["inputSchema"]["properties"]["query"]["type"] = "integer"
                tool["inputSchema"]["required"] = ["query", "query"]

    baseline = _write_mutated_baseline(tmp_path, mutate)
    proc, result = _run_verify(baseline)

    assert proc.returncode == 1
    assert result["ok"] is False
    assert result["baseline"] == str(baseline)
    mcp_diff = result["differences"]["mcp_tools"]
    assert mcp_diff["missing"] == []
    assert mcp_diff["unexpected"] == []
    assert [item["name"] for item in mcp_diff["schema_changed"]] == ["mx_search"]
    changed = mcp_diff["schema_changed"][0]
    assert changed["baseline"]["properties"]["query"]["type"] == "integer"
    assert changed["actual"]["properties"]["query"]["type"] == "string"
    assert result["differences"]["cli_commands"] == {
        "missing": [],
        "unexpected": [],
    }


@pytest.mark.parametrize(
    ("mutate", "expected_missing", "expected_unexpected"),
    [
        (
            lambda c: (
                c["mcp"]["tools"].append(
                    {"name": "ghost_tool", "inputSchema": {"type": "object"}}
                ),
                c["mcp"].__setitem__("tool_count", 21),
            ),
            ["ghost_tool"],
            [],
        ),
        (
            lambda c: (
                c["mcp"]["tools"].__setitem__(
                    slice(None),
                    [t for t in c["mcp"]["tools"] if t["name"] != "query_news"],
                ),
                c["mcp"].__setitem__("tool_count", 20),
            ),
            [],
            ["query_news"],
        ),
    ],
)
def test_verify_detects_mcp_tool_name_drift(
    tmp_path, mutate, expected_missing, expected_unexpected
):
    baseline = _write_mutated_baseline(tmp_path, mutate)
    proc, result = _run_verify(baseline)

    assert proc.returncode == 1
    assert result["ok"] is False
    mcp_diff = result["differences"]["mcp_tools"]
    assert mcp_diff["missing"] == expected_missing
    assert mcp_diff["unexpected"] == expected_unexpected
    assert mcp_diff["schema_changed"] == []
    assert result["differences"]["cli_commands"] == {
        "missing": [],
        "unexpected": [],
    }


@pytest.mark.parametrize(
    ("mutate", "expected_missing", "expected_unexpected"),
    [
        (
            lambda c: (
                c["cli"]["commands"].append("ghost-command"),
                c["cli"].__setitem__("command_count", 28),
            ),
            ["ghost-command"],
            [],
        ),
        (
            lambda c: (
                c["cli"].__setitem__(
                    "commands", [cmd for cmd in c["cli"]["commands"] if cmd != "sw-meta"]
                ),
                c["cli"].__setitem__("command_count", 26),
            ),
            [],
            ["sw-meta"],
        ),
    ],
)
def test_verify_detects_cli_command_set_drift(
    tmp_path, mutate, expected_missing, expected_unexpected
):
    baseline = _write_mutated_baseline(tmp_path, mutate)
    proc, result = _run_verify(baseline)

    assert proc.returncode == 1
    assert result["ok"] is False
    assert result["differences"]["mcp_tools"] == {
        "missing": [],
        "unexpected": [],
        "schema_changed": [],
    }
    assert result["differences"]["cli_commands"] == {
        "missing": expected_missing,
        "unexpected": expected_unexpected,
    }
