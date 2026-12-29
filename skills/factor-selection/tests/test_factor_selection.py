"""factor-selection skill 离线测试（零 PG / 零网络 / 不依赖真实数据）。"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SKILL_DIR = REPO / "skills" / "factor-selection"
SCRIPT = SKILL_DIR / "scripts" / "factor_task.py"
CHECK_SCRIPT = SKILL_DIR / "scripts" / "check_doc_examples.py"
SKILL_MD = SKILL_DIR / "SKILL.md"
TEMPLATE_MD = SKILL_DIR / "templates" / "report_outline.md"
MANUAL_MD = REPO / "docs" / "factor-cli.md"
CONTRACT_JSON = REPO / "docs" / "contracts" / "qstock-factor-contract.json"
REPORT_PY = REPO / "src" / "qstock_factor" / "research" / "report.py"
REGISTRY_PY = REPO / "src" / "qstock_factor" / "store" / "registry.py"

LAYER_HEADER = "| 层级 | 口径 | 截面处理与说明 | 主/辅定位 | 结论纪律 |"
MANDATORY_SECTIONS = [
    "## 头部披露块",
    "## 报告对齐主口径",
    "## 独立稳健推断并列",
    "## 口径分层表（#406 五层）",
    "## 分年度结果",
    "## Universe 与幸存者偏差披露",
]


def _ast_module_value(path: Path, name: str):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else ([node.target] if isinstance(node, ast.AnnAssign) else [])
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{path} 未找到常量 {name}")


def _run_wrapper(args: list[str], env: dict[str, str] | None = None) -> tuple[int, dict]:
    e = dict(os.environ)
    if env:
        e.update(env)
    p = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        check=False,
        capture_output=True,
        text=True,
        env=e,
        timeout=20,
    )
    lines = [ln for ln in p.stdout.splitlines() if ln.strip()]
    assert len(lines) == 1, f"stdout 应恰好一行 JSON: {p.stdout!r} stderr={p.stderr[-400:]!r}"
    return p.returncode, json.loads(lines[0])


@pytest.fixture()
def fake_qf(tmp_path: Path) -> tuple[Path, Path]:
    """生成可执行的假 qstock-factor 脚本；返回 (可执行路径, 调用记录日志路径)。"""
    log = tmp_path / "fake_invocations.jsonl"
    bin_path = tmp_path / "fake_qstock_factor.py"
    bin_path.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys, time\n"
        "from pathlib import Path\n"
        "log = Path(os.environ['FAKE_LOG'])\n"
        "with log.open('a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "mode = os.environ.get('FAKE_MODE', 'ok')\n"
        "if mode == 'sleep':\n"
        "    time.sleep(30)\n"
        "    sys.exit(0)\n"
        "if mode == 'nonjson_err':\n"
        "    sys.stderr.write('error_kind: holdout_sealed fake stderr hint\\n')\n"
        "    sys.stdout.write('not json\\n')\n"
        "    sys.exit(1)\n"
        "if mode == 'fail1':\n"
        "    print(json.dumps({'status': 'error', 'error_kind': 'holdout_sealed', 'message': 'Holdout 封存', 'run_id': 'r1'}))\n"
        "    sys.exit(1)\n"
        "if mode == 'fail2':\n"
        "    print(json.dumps({'status': 'error', 'error_kind': 'invalid_arguments', 'message': '参数错误'}))\n"
        "    sys.exit(2)\n"
        "if mode == 'bad_recompute':\n"
        "    print(json.dumps({'status': 'ok', 'command': sys.argv[1], 'recompute_check_passed': False, 'artifact_dir': '/tmp/x'}))\n"
        "    sys.exit(0)\n"
        "if mode == 'summary_warn':\n"
        "    d = Path(os.environ['FAKE_ARTIFACT_DIR'])\n"
        "    d.mkdir(parents=True, exist_ok=True)\n"
        "    (d / 'summary.json').write_text(json.dumps({\n"
        "        'main_acceptance_passed': False,\n"
        "        'acceptance_block_reasons': ['universe_missing_delisted_inputs'],\n"
        "        'severe_warnings': ['signal_available_ratio_low'],\n"
        "    }), encoding='utf-8')\n"
        "    print(json.dumps({'status': 'ok', 'command': 'apply', 'recompute_check_passed': True, 'artifact_dir': str(d)}))\n"
        "    sys.exit(0)\n"
        "payload = {\n"
        "    'status': 'ok', 'command': sys.argv[1],\n"
        "    'recompute_check_passed': True,\n"
        "    'main_acceptance_passed': False,\n"
        "    'acceptance_block_reasons': ['factor_set_not_approved_default'],\n"
        "    'severe_warnings': [],\n"
        "    'output_dir': '/tmp/fake_out',\n"
        "    'argv_seen': sys.argv[1:],\n"
        "}\n"
        "if sys.argv[1] == 'inspect':\n"
        "    payload.pop('recompute_check_passed')\n"
        "print(json.dumps(payload, ensure_ascii=False))\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    bin_path.chmod(0o755)
    return bin_path, log


def _log_lines(log: Path) -> list:
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


# ---------------------------------------------------------------------------
# 1. factor_task.py 静态边界：纯 stdlib、无 DB/HTTP/MCP/公式
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("script_path", [SCRIPT, CHECK_SCRIPT])
def test_scripts_pure_stdlib_and_no_forbidden_io(script_path: Path) -> None:
    src = script_path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    allowed_roots = {
        "__future__", "argparse", "json", "math", "os", "re", "shlex", "signal",
        "subprocess", "sys", "pathlib", "typing",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                assert a.name.split(".")[0] in allowed_roots, f"非白名单 import: {a.name}"
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            roots_ok = allowed_roots | ({"factor_task"} if script_path.name == "check_doc_examples.py" else set())
            assert (node.module or "").split(".")[0] in roots_ok, f"非白名单 from import: {node.module}"
    for bad in (
        "psycopg2", "socket", "urllib", "requests", "http.client", "httpx",
        "numpy", "polars", "scipy", "alphapurify",
        "conclusions", "collection_log", "save_conclusion",
        "linprog", "lstsq", "def rank_ic", "def compute_ic", "pearsonr",
    ):
        assert bad not in src, f"{script_path.name} 禁含 {bad!r}"


# ---------------------------------------------------------------------------
# 2. factor_task.py 子进程透传与护栏（fake qstock-factor）
# ---------------------------------------------------------------------------


def test_wrapper_success_passthrough_and_recompute(fake_qf) -> None:
    bin_path, log = fake_qf
    rc, out = _run_wrapper([
        "--subcommand", "research", "--qstock-factor", str(bin_path),
        "--", "--store-dir", "/tmp/store", "--input-snapshot", "/tmp/in",
        "--factor-snapshot", "/tmp/fs", "--factor-set-manifest", "/tmp/cand.json",
    ], {"FAKE_LOG": str(log)})
    assert rc == 0
    assert out["wrapper_status"] == "ok"
    assert out["recompute_check_passed"] is True
    assert out["recompute_check_applicable"] is True
    assert out["main_acceptance_passed"] is False
    assert out["acceptance_block_reasons"] == ["factor_set_not_approved_default"]
    assert out["child"]["argv_seen"][0] == "research"
    assert out["child"]["argv_seen"][-2:] == ["--factor-set-manifest", "/tmp/cand.json"]
    assert out["paths"]["output_dir"] == "/tmp/fake_out"
    assert len(_log_lines(log)) == 1


@pytest.mark.parametrize("mode,expected_rc,expected_kind", [
    ("fail1", 1, "holdout_sealed"),
    ("fail2", 2, "invalid_arguments"),
])
def test_wrapper_nonzero_exit_stops_without_retry(fake_qf, mode: str, expected_rc: int, expected_kind: str) -> None:
    bin_path, log = fake_qf
    rc, out = _run_wrapper([
        "--subcommand", "research", "--qstock-factor", str(bin_path),
        "--", "--input-snapshot", "/tmp/in", "--factor-snapshot", "/tmp/fs",
        "--factor-set-manifest", "/tmp/cand.json",
    ], {"FAKE_LOG": str(log), "FAKE_MODE": mode})
    assert rc == expected_rc
    assert out["wrapper_status"] == "child_error"
    assert out["error_kind"] == expected_kind
    assert out["stop_rule"] == "stop_on_nonzero_exit_no_retry_no_param_change"
    assert len(_log_lines(log)) == 1, "非零退出严禁自动重试"


def test_wrapper_never_parses_stderr_for_error_kind(fake_qf) -> None:
    bin_path, log = fake_qf
    rc, out = _run_wrapper([
        "--subcommand", "inspect", "--qstock-factor", str(bin_path),
        "--", "--store-dir", "/tmp/store",
    ], {"FAKE_LOG": str(log), "FAKE_MODE": "nonjson_err"})
    assert rc == 1
    assert out["wrapper_status"] == "child_error"
    assert out["error_kind"] is None  # stderr 里写了 holdout_sealed 也不得猜
    assert len(_log_lines(log)) == 1


def test_wrapper_bad_recompute_exit0_is_blocked(fake_qf) -> None:
    bin_path, log = fake_qf
    rc, out = _run_wrapper([
        "--subcommand", "apply", "--qstock-factor", str(bin_path),
        "--", "--mode", "signal", "--input-snapshot", "/tmp/in",
        "--factor-snapshot", "/tmp/fs", "--factor-set-manifest", "/tmp/c.json",
    ], {"FAKE_LOG": str(log), "FAKE_MODE": "bad_recompute"})
    assert rc == 3
    assert out["wrapper_status"] == "recompute_check_failed"
    assert out["recompute_check_passed"] is False


def test_wrapper_reads_summary_for_acceptance_and_severe_warnings(fake_qf, tmp_path: Path) -> None:
    bin_path, log = fake_qf
    art = tmp_path / "app_out"
    rc, out = _run_wrapper([
        "--subcommand", "apply", "--qstock-factor", str(bin_path),
        "--", "--mode", "backtest", "--input-snapshot", "/tmp/in",
        "--factor-snapshot", "/tmp/fs", "--factor-set-manifest", "/tmp/c.json",
        "--start", "2012-01-04", "--end", "2017-04-28",
    ], {"FAKE_LOG": str(log), "FAKE_MODE": "summary_warn", "FAKE_ARTIFACT_DIR": str(art)})
    assert rc == 0
    assert out["recompute_check_passed"] is True
    assert out["main_acceptance_passed"] is False
    assert out["acceptance_block_reasons"] == ["universe_missing_delisted_inputs"]
    assert out["severe_warnings"] == ["signal_available_ratio_low"]


def test_wrapper_timeout_kills_group_and_returns_124(fake_qf) -> None:
    bin_path, log = fake_qf
    rc, out = _run_wrapper([
        "--subcommand", "research", "--qstock-factor", str(bin_path), "--timeout-seconds", "0.6",
        "--", "--input-snapshot", "/tmp/in", "--factor-snapshot", "/tmp/fs",
        "--factor-set-manifest", "/tmp/c.json",
    ], {"FAKE_LOG": str(log), "FAKE_MODE": "sleep"})
    assert rc == 124
    assert out["wrapper_status"] == "timeout"
    assert out["error_kind"] == "wrapper_subprocess_timeout"
    assert len(_log_lines(log)) == 1


@pytest.mark.parametrize("forwarded,wrapper_extra,reason_part", [
    # 缺 --factor-set-manifest 且未声明 --allow-approved-default
    (["--input-snapshot", "/i", "--factor-snapshot", "/f"], [], "factor_set"),
    # 显式 unseal-id 但无 --allow-holdout-unseal
    (["--input-snapshot", "/i", "--factor-snapshot", "/f", "--factor-set-manifest", "/m", "--unseal-id", "u1"], [], "holdout"),
    # 未知旗标
    (["--input-snapshot", "/i", "--factor-snapshot", "/f", "--factor-set-manifest", "/m", "--bogus-flag", "x"], [], "未知旗标"),
    # 缺契约必填旗标
    (["--factor-snapshot", "/f", "--factor-set-manifest", "/m"], [], "必填"),
    # choices 不符
    (["--input-snapshot", "/i", "--factor-snapshot", "/f", "--factor-set-manifest", "/m", "--all-factors", "--quantile-factors", "1,2"], [], "互斥"),
])
def test_wrapper_rejects_before_child_invocation(fake_qf, forwarded: list[str], wrapper_extra: list[str], reason_part: str) -> None:
    bin_path, log = fake_qf
    args = ["--subcommand", "research", "--qstock-factor", str(bin_path), *wrapper_extra, "--", *forwarded]
    rc, out = _run_wrapper(args, {"FAKE_LOG": str(log)})
    assert rc == 2
    assert out["wrapper_status"] == "invalid_arguments"
    assert out["child_invoked"] is False
    assert len(_log_lines(log)) == 0


@pytest.mark.parametrize("sub,forwarded", [
    ("materialize", ["--input-snapshot", "/i"]),
    ("apply", ["--mode", "signal", "--input-snapshot", "/i", "--factor-snapshot", "/f"]),  # 缺显式 manifest
    ("apply", ["--mode", "backtest", "--input-snapshot", "/i", "--factor-snapshot", "/f", "--factor-set-manifest", "/m"]),  # 缺 start/end
    ("apply", ["--mode", "signal", "--input-snapshot", "/i", "--factor-snapshot", "/f", "--factor-set-manifest", "/m", "--start", "2021-01-04"]),
    ("apply", ["--mode", "backtest", "--input-snapshot", "/i", "--factor-snapshot", "/f", "--factor-set-manifest", "/m", "--start", "2012-01-04", "--end", "2017-01-01", "--tc", "0.003"]),
    ("apply", ["--mode", "backtest", "--input-snapshot", "/i", "--factor-snapshot", "/f", "--factor-set-manifest", "/m", "--start", "2012-01-04", "--end", "2017-01-01", "--scenario-matrix", "default17", "--unseal-id", "u1"]),
    ("apply", ["--mode", "signal", "--input-snapshot", "/i", "--factor-snapshot", "/f", "--factor-set-manifest", "/m", "--as-of-open"]),
    ("research", ["--input-snapshot", "/i", "--factor-snapshot", "/f", "--factor-set-manifest", "/m", "--all-factors", "--quantile-factors", "A001"]),
    ("research", ["--input-snapshot", "/i", "--factor-snapshot", "/f", "--factor-set-manifest", "/m", "--emit-candidate-manifest", "/c.json"]),
    ("research", ["--input-snapshot", "/i", "--factor-snapshot", "/f", "--factor-set-manifest", "/m", "--run-selection-rule", "other_rule"]),
])
def test_wrapper_cross_flag_guards_block_child(fake_qf, sub: str, forwarded: list[str]) -> None:
    bin_path, log = fake_qf
    wrapper_extra = ["--allow-holdout-unseal"] if "--unseal-id" in forwarded else []
    rc, out = _run_wrapper(
        ["--subcommand", sub, "--qstock-factor", str(bin_path), *wrapper_extra, "--", *forwarded],
        {"FAKE_LOG": str(log)},
    )
    assert rc == 2
    assert out["child_invoked"] is False
    assert len(_log_lines(log)) == 0


def test_wrapper_explicit_approved_default_and_unseal_opt_in_and_bare_emit(fake_qf) -> None:
    bin_path, log = fake_qf
    env = {"FAKE_LOG": str(log)}
    # inspect 不需要 manifest
    rc1, _ = _run_wrapper(["--subcommand", "inspect", "--qstock-factor", str(bin_path), "--", "--store-dir", "/s"], env)
    assert rc1 == 0
    # 显式 --allow-approved-default 后可省 --factor-set-manifest
    rc2, _ = _run_wrapper(["--subcommand", "materialize", "--qstock-factor", str(bin_path), "--allow-approved-default", "--", "--input-snapshot", "/i"], env)
    assert rc2 == 0
    # 显式 --allow-holdout-unseal + --unseal-id 透传
    rc3, out3 = _run_wrapper([
        "--subcommand", "research", "--qstock-factor", str(bin_path), "--allow-holdout-unseal",
        "--", "--input-snapshot", "/i", "--factor-snapshot", "/f", "--factor-set-manifest", "/m",
        "--unseal-id", "u1", "--run-selection-rule", "local_screen_abs_ir_v1", "--emit-candidate-manifest",
    ], env)
    assert rc3 == 0
    assert out3["child"]["argv_seen"][-4:] == ["--unseal-id", "u1"] or "--emit-candidate-manifest" in out3["child"]["argv_seen"]
    assert len(_log_lines(log)) == 3


@pytest.mark.parametrize("bad_timeout", ["0", "-1", "nan", "inf"])
def test_wrapper_rejects_bad_timeout(fake_qf, bad_timeout: str) -> None:
    bin_path, log = fake_qf
    rc, out = _run_wrapper([
        "--subcommand", "inspect", "--qstock-factor", str(bin_path), "--timeout-seconds", bad_timeout,
        "--", "--store-dir", "/s",
    ], {"FAKE_LOG": str(log)})
    assert rc == 2 and out["child_invoked"] is False


# ---------------------------------------------------------------------------
# 3. SKILL.md 与 report_outline.md 披露契约
# ---------------------------------------------------------------------------


def test_skill_frontmatter_and_classification_and_five_steps() -> None:
    text = SKILL_MD.read_text(encoding="utf-8")
    assert text.startswith("---")
    assert "name: factor-selection" in text.split("---", 2)[1]
    assert "方法论 skill" in text
    assert "手动触发" in text or "手动调用" in text
    assert "工具 skill" in text and "编排 skill" in text
    for i in range(1, 6):
        assert f"步骤 {i}" in text
    for token in ("inspect", "materialize", "research", "apply", "recompute_check_passed", "main_acceptance_passed", "acceptance_block_reasons", "severe_warnings"):
        assert token in text
    for bad_skill in ("daily-review", "sepa", "limit-up-analysis", "indicator-tools"):
        assert bad_skill in text  # 声明不修改/不替代这些 skill
    assert "conclusions" in text and "collection_log" in text  # 作为禁写声明出现
    assert "非投资建议" in text


def test_skill_and_template_disclosure_sections_layer_table_and_survivors() -> None:
    rows = _ast_module_value(REPORT_PY, "LAYER_TABLE_ROWS")
    assert len(rows) == 5
    survivor_without = _ast_module_value(REPORT_PY, "SURVIVOR_TEXT_WITHOUT_DELISTED")
    for p in (SKILL_MD, TEMPLATE_MD):
        raw = p.read_text(encoding="utf-8")
        norm = raw.replace("`", "")
        for title in MANDATORY_SECTIONS:
            assert title in raw, f"{p.name} 缺强制小节标题 {title}"
        assert LAYER_HEADER in raw
        for row in rows:
            assert "| " + " | ".join(row) + " |" in raw, f"{p.name} 5 行口径表缺行 {row[0]}"
        assert survivor_without in raw, f"{p.name} 未原样含无退市幸存者固定句"
        # 含退市 staging 动态幸存者句（占位 sha + 核心文案）
        assert "universe_includes_delisted" in raw
        assert "覆盖的在市历史退市股；按当前可核对名单估计的残余年度缺失比例与缺失 stock-days" in norm
        assert "不得表述为完全无偏的 PIT 全 A 历史检验。" in norm
        # 代理与全截面裁剪、银行 LD DTOA、lag=1/holding=2、非 PIT、tradable_sim vs report_sim
        for token in ("EPIBS", "EGIB", "EGIB_S", "0.68", "0.29", "DTOA", "total_ncl", "risk_model_version",
                      "execution_lag_open_bars=1", "holding_bars=2", "research_diagnostic_only_not_lp_nav",
                      "tradable_sim", "report_sim", "forced_hold_ratio", "turnover_oneway", "非投资建议"):
            assert token in norm, f"{p.name} 缺披露要素 {token}"
    # 模板 6 个强制小节标题按顺序出现
    t_raw = TEMPLATE_MD.read_text(encoding="utf-8")
    positions = [t_raw.index(title) for title in MANDATORY_SECTIONS]
    assert positions == sorted(positions)
    assert "`conclusions`" not in t_raw or "不写" in t_raw


# ---------------------------------------------------------------------------
# 4. docs/factor-cli.md 手册契约与内容
# ---------------------------------------------------------------------------


def test_manual_examples_match_factor_contract_via_script() -> None:
    p = subprocess.run(
        [sys.executable, str(CHECK_SCRIPT), "--doc", str(MANUAL_MD), "--contract", str(CONTRACT_JSON)],
        capture_output=True, text=True, timeout=20, check=False,
    )
    res = json.loads(p.stdout.strip())
    assert p.returncode == 0 and res["ok"] is True, f"手册示例参数校验失败: {res['errors']}"
    assert res["checked_qstock_factor_commands"] >= 12
    for sub in ("inspect", "materialize", "research", "apply"):
        assert res["subcommand_counts"][sub] >= 2
    assert res["checked_holdout_admin_commands"] >= 2


def test_manual_sections_and_real_registry_api_names() -> None:
    raw = MANUAL_MD.read_text(encoding="utf-8")
    for token in (
        "[factor]", "setup_factor_research_env.py", "200da84", "requirements/factor-research.lock",
        "非 editable", ".venv", "docs/factor-input-staging-cli.md", "local_screen_abs_ir_v1",
        "register_factor_set", "transition_approval", "set_approved_default",
        "registry/approval_audit.jsonl", "ledgers/holdout_ledger.jsonl", "qstock_holdout_admin.py",
        "不可逆", "不自动", "尚未交付", "非投资建议", "research_diagnostic_only_not_lp_nav",
    ):
        assert token in raw, f"docs/factor-cli.md 缺要素 {token}"
    # 明确声明不自动安装 launchd/cron 与不接 close
    assert "launchd" in raw and "cron" in raw and "close" in raw
    assert "qstock-scheduler close" in raw
    # 手册 bash 块里不得杜撰 `qstock-factor approve` 子命令
    assert "qstock-factor approve" not in raw

    tree = ast.parse(REGISTRY_PY.read_text(encoding="utf-8"))
    sigs = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in ("register_factor_set", "transition_approval", "set_approved_default"):
            sigs[node.name] = {a.arg for a in node.args.args + node.args.kwonlyargs}
    assert sigs["register_factor_set"] >= {"store_root", "manifest", "check_files"}
    assert sigs["transition_approval"] >= {"store_root", "factor_set_id", "factor_set_version", "new_status", "approved_by"}
    assert sigs["set_approved_default"] >= {"store_root", "approved_by"}


def test_contract_checker_catches_wrong_flag(tmp_path: Path) -> None:
    bad_doc = tmp_path / "bad.md"
    bad_doc.write_text("```bash\nqstock-factor inspect --not-a-real-flag x\n```\n", encoding="utf-8")
    p = subprocess.run(
        [sys.executable, str(CHECK_SCRIPT), "--doc", str(bad_doc), "--contract", str(CONTRACT_JSON)],
        capture_output=True, text=True, timeout=20, check=False,
    )
    res = json.loads(p.stdout.strip())
    assert p.returncode == 1 and res["ok"] is False
    assert any("未知旗标" in e for e in res["errors"])


# ---------------------------------------------------------------------------
# 5. 安全清理示例在 tmp_path 演练
# ---------------------------------------------------------------------------


def _extract_cleanup_snippet() -> str:
    raw = MANUAL_MD.read_text(encoding="utf-8")
    m = re.search(r"<!-- cleanup-snippet:start -->(.*?)<!-- cleanup-snippet:end -->", raw, re.DOTALL)
    assert m, "docs/factor-cli.md 缺少 cleanup-snippet 标记"
    block = re.search(r"```python\n(.*?)```", m.group(1), re.DOTALL)
    assert block, "cleanup-snippet 标记内缺少 ```python 代码块"
    return block.group(1)


def _run_cleanup(store: Path, *extra: str) -> dict:
    snippet = _extract_cleanup_snippet()
    p = subprocess.run(
        [sys.executable, "-c", snippet, str(store), *extra],
        capture_output=True, text=True, timeout=20, check=False, cwd=str(store.parent),
    )
    assert p.returncode == 0, f"清理示例执行失败: {p.stderr}\n{p.stdout}"
    return json.loads(p.stdout.strip())


def _build_fake_store(tmp_path: Path) -> tuple[Path, dict[str, Path]]:
    store = tmp_path / "store"
    (store / "registry").mkdir(parents=True)
    (store / "ledgers").mkdir(parents=True)
    (store / "factor_sets" / "fs_main").mkdir(parents=True)
    (store / "runs" / "run_1").mkdir(parents=True)
    (store / "factor_values" / "snapshots").mkdir(parents=True)

    (store / "registry" / "approved_default.json").write_text(json.dumps({
        "factor_set_id": "fs_main", "factor_set_version": "1",
        "manifest_path": "factor_sets/fs_main/1.json", "factor_set_manifest_hash": "mh_main",
    }), encoding="utf-8")
    (store / "factor_sets" / "fs_main" / "1.json").write_text(json.dumps({
        "manifest_hash": "mh_main", "materialization_key": "mk_main_0001",
    }), encoding="utf-8")
    (store / "runs" / "run_1" / "run_manifest.json").write_text(json.dumps({
        "run_id": "run_1", "factor_snapshot_id": "snap_run_used",
    }), encoding="utf-8")
    audit = store / "registry" / "approval_audit.jsonl"
    audit.write_text('{"event_type":"approval_status_changed","actor":"human"}\n', encoding="utf-8")
    ledger = store / "ledgers" / "holdout_ledger.jsonl"
    ledger.write_text('{"event_type":"holdout_unseal_granted","unseal_id":"u-1"}\n', encoding="utf-8")

    paths = {"audit": audit, "ledger": ledger, "ptr": store / "registry" / "approved_default.json"}

    for sid, mk in (("snap_main", "mk_main_0001"), ("snap_run_used", "mk_run_0002"), ("snap_orphan", "mk_orphan_9999")):
        d = store / "factor_values" / "snapshots" / sid
        d.mkdir(parents=True)
        (d / "manifest.json").write_text(json.dumps({"snapshot_id": sid, "materialization_key": mk}), encoding="utf-8")
        (d / "part-000.parquet").write_bytes(b"PAR1fake")
        paths[sid] = d

    tmp_stale = store / "reports" / ".tmp-failed-run"
    tmp_stale.mkdir(parents=True)
    (tmp_stale / "partial.json").write_text("{}", encoding="utf-8")
    paths["tmp_stale"] = tmp_stale

    tmp_done = store / "reports" / ".tmp-with-receipt"
    tmp_done.mkdir(parents=True)
    (tmp_done / "receipt.json").write_text('{"status":"ok"}', encoding="utf-8")
    paths["tmp_done"] = tmp_done
    return store, paths


def test_cleanup_dry_run_removes_nothing(tmp_path: Path) -> None:
    store, p = _build_fake_store(tmp_path)
    res = _run_cleanup(store)
    assert res["mode"] == "dry-run"
    for path in p.values():
        assert path.exists()
    by_path = {a["path"]: a for a in res["actions"]}
    assert by_path[str(p["snap_orphan"])]["action"] == "keep"
    assert by_path[str(p["tmp_stale"])]["action"] == "would_remove"


def test_cleanup_execute_protects_referenced_snapshots_and_ledgers(tmp_path: Path) -> None:
    store, p = _build_fake_store(tmp_path)
    # 即使恶意/误操作显式点名被引用快照，也必须拒绝删除
    res = _run_cleanup(
        store, "--execute",
        "--allow-remove-snapshot", "snap_main",
        "--allow-remove-snapshot", "snap_run_used",
        "--allow-remove-snapshot", "snap_orphan",
        "--allow-remove-snapshot", "holdout_ledger.jsonl",
    )
    assert res["mode"] == "execute"
    assert not p["tmp_stale"].exists()  # 无 receipt 的废弃 .tmp 被清理
    assert p["tmp_done"].exists()  # 带 receipt 的目录绝不删
    assert p["snap_main"].exists(), "默认指针关联的 materialization_key 快照不得删"
    assert p["snap_run_used"].exists(), "run_manifest 引用的快照不得删"
    assert not p["snap_orphan"].exists(), "显式点名且无引用的孤儿快照才被允许清理"
    assert p["audit"].exists() and p["ledger"].exists() and p["ptr"].exists()
    by_path = {a["path"]: a for a in res["actions"]}
    assert by_path[str(p["snap_main"])]["action"] == "keep" and by_path[str(p["snap_main"])]["refused"] is True
    assert by_path[str(p["snap_run_used"])]["refused"] is True
