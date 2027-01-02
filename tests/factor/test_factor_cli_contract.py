"""T3 Cycle 2：`qstock-factor` CLI 黑盒契约、闭包错误码与独立契约快照测试。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from qstock_factor.errors import (
    ARTIFACT_SCHEMA_VERSIONS,
    DEGRADATION_KINDS,
    ERROR_KIND_TO_EXIT_CODE,
    EXIT_CODES,
    FactorCliError,
)
from tests.support.factor_store_fixtures import (
    build_input_snapshot_fixture,
    write_factor_set_manifest_for,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = REPO_ROOT / "docs" / "contracts" / "qstock-factor-contract.json"
CONTRACT_SCRIPT = REPO_ROOT / "scripts" / "qstock_factor_contract.py"
CLI_SNIPPET = "import sys; from qstock_factor.cli import main; raise SystemExit(main(sys.argv[1:]))"


def _run_cli(args: list[str], *, cwd: Path | None = None) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    env = dict(os.environ)
    env.pop("QSTOCK_FACTOR_STORE_DIR", None)
    src = str(REPO_ROOT / "src")
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.run(
        [sys.executable, "-c", CLI_SNIPPET, *args],
        cwd=str(cwd) if cwd is not None else str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    out = json.loads(proc.stdout)  # stdout 必须恒为单一可解析 JSON
    assert isinstance(out, dict)
    assert "\n" not in proc.stdout.strip(), f"stdout 不是单行唯一 JSON: {proc.stdout!r}"
    return proc, out


def _store_signature(store_root: Path) -> dict[str, tuple[int, bytes]]:
    if not store_root.exists():
        return {}
    return {
        str(p.relative_to(store_root)): (p.stat().st_mtime_ns, p.read_bytes())
        for p in sorted(store_root.rglob("*"))
        if p.is_file()
    }


def test_error_kind_closure_exact_and_factor_cli_error_guard() -> None:
    assert len(ERROR_KIND_TO_EXIT_CODE) == 32
    assert sum(1 for v in ERROR_KIND_TO_EXIT_CODE.values() if v == 2) == 4
    assert sum(1 for v in ERROR_KIND_TO_EXIT_CODE.values() if v == 1) == 28
    assert len(DEGRADATION_KINDS) == 4
    assert not (set(DEGRADATION_KINDS) & set(ERROR_KIND_TO_EXIT_CODE))
    assert EXIT_CODES == {"ok": 0, "gate_or_business_error": 1, "invalid_arguments": 2}
    for kind in ERROR_KIND_TO_EXIT_CODE:
        e = FactorCliError(kind, "msg", run_id=None)
        assert e.exit_code == ERROR_KIND_TO_EXIT_CODE[kind]


def test_materialize_and_inspect_success_pure_read_blackbox(tmp_path: Path) -> None:
    fx = build_input_snapshot_fixture(tmp_path / "input")
    manifest_path, _ = write_factor_set_manifest_for(tmp_path, ["Alpha1", "Alpha2", "Alpha34"], tag="cli_m")
    store = tmp_path / "store"

    args = [
        "materialize", "--store-dir", str(store), "--input-snapshot", str(fx["dir"]),
        "--factor-set-manifest", str(manifest_path), "--start", "2012-01-04", "--end", "2012-04-27",
    ]
    p1, out1 = _run_cli(args, cwd=tmp_path)
    assert p1.returncode == 0, out1
    assert out1["status"] == "ok" and out1["command"] == "materialize" and out1["reused"] is False
    expected_keys = {
        "status", "command", "run_id", "snapshot_id", "materialization_key", "input_data_version",
        "reused", "factor_count", "row_count", "date_start", "date_end", "snapshot_dir", "manifest_path", "manifest_sha256",
    }
    assert expected_keys <= set(out1)
    assert out1["date_start"] == "2012-01-04" and out1["date_end"] <= "2012-04-27"

    p2, out2 = _run_cli(args, cwd=tmp_path)
    assert p2.returncode == 0 and out2["reused"] is True and out2["snapshot_id"] == out1["snapshot_id"]

    # 默认 inspect 纯读：不写文件、不改 mtime，返回 Spec 规定全库视图字段
    before = _store_signature(store)
    pi, view = _run_cli(["inspect", "--store-dir", str(store)], cwd=tmp_path)
    assert pi.returncode == 0 and view["status"] == "ok" and view["command"] == "inspect"
    for key in (
        "store_root", "approved_default", "factor_sets", "factor_snapshots", "derived_inputs",
        "runs_summary", "disk_usage_bytes", "references", "holdout", "warning_notes",
    ):
        assert key in view, f"inspect 输出缺字段 {key}"
    assert len(view["factor_snapshots"]) == 1
    assert _store_signature(store) == before, "inspect 修改了工件库文件或 mtime"

    nonexist = tmp_path / "nonexistent_store"
    pne, out_ne = _run_cli(["inspect", "--store-dir", str(nonexist)], cwd=tmp_path)
    assert pne.returncode == 0 and out_ne["status"] == "ok" and out_ne["factor_snapshots"] == []
    assert not nonexist.exists(), "inspect 不得为不存在的 store 自动建目录"

    pone, one = _run_cli(["inspect", "--store-dir", str(store), "--snapshot-id", out1["snapshot_id"]], cwd=tmp_path)
    assert pone.returncode == 0 and one["snapshot"]["integrity_ok"] is True
    assert one["snapshot"]["factor_ids"] == ["Alpha1", "Alpha2", "Alpha34"]


def test_cli_invalid_arguments_exit2_and_secret_redaction(tmp_path: Path) -> None:
    # 缺必填 --input-snapshot
    p, out = _run_cli(["materialize", "--store-dir", str(tmp_path / "s")], cwd=tmp_path)
    assert p.returncode == 2 and out["status"] == "error" and out["error_kind"] == "invalid_arguments"
    assert out["command"] == "materialize" and isinstance(out["params_echo"], dict) and out["run_id"] is None

    # 未挂载的桩命令 research / apply 不暴露：一律 exit 2 invalid_arguments JSON
    for sub in ("research", "apply"):  # 已挂载命令收到未知 flag 仍走 exit 2
        ps, outs = _run_cli([sub, "--help-ish"], cwd=tmp_path)
        assert ps.returncode == 2 and outs["error_kind"] == "invalid_arguments"

    # 敏感参数脱敏：TOKEN/KEY/SECRET 键与值都不出现在 stdout / params_echo
    secret_args = [
        "materialize", "--store-dir", str(tmp_path / "s"), "--token", "TOK_SECRET_123",
        "--api-key=API_KEY_SECRET_456", "--my-SECRET", "CUSTOM_SECRET_789",
    ]
    ps, outs = _run_cli(secret_args, cwd=tmp_path)
    assert ps.returncode == 2 and outs["error_kind"] == "invalid_arguments"
    for bad in ("TOK_SECRET_123", "API_KEY_SECRET_456", "CUSTOM_SECRET_789"):
        assert bad not in ps.stdout
    for k in outs["params_echo"]:
        assert not any(s in k.upper() for s in ("TOKEN", "KEY", "SECRET"))

    # 日期格式错误 / 区间倒置 future_function_time_config / 非正预算 exit 2
    p_date, o_date = _run_cli(["materialize", "--input-snapshot", "x", "--start", "2012/01/04"], cwd=tmp_path)
    assert p_date.returncode == 2 and o_date["error_kind"] == "invalid_arguments"
    p_inv, o_inv = _run_cli(
        ["materialize", "--input-snapshot", "x", "--start", "2012-05-01", "--end", "2012-04-01"], cwd=tmp_path
    )
    assert p_inv.returncode == 2 and o_inv["error_kind"] == "future_function_time_config"
    p_rt, o_rt = _run_cli(["materialize", "--input-snapshot", "x", "--max-runtime-seconds", "0"], cwd=tmp_path)
    assert p_rt.returncode == 2 and o_rt["error_kind"] == "invalid_arguments"

    # 错误 JSON 固定 6 字段齐
    assert {"status", "command", "error_kind", "message", "params_echo", "run_id"} <= set(o_inv)


def test_cli_business_gates_exit1_blackbox(tmp_path: Path) -> None:
    # partial_test_mode=true 正式拒 partial_snapshot_forbidden
    fx_p = build_input_snapshot_fixture(tmp_path / "in_partial", partial_test_mode=True)
    mpath, _ = write_factor_set_manifest_for(tmp_path, ["Alpha1"], tag="g")
    store = tmp_path / "store"

    def _mat_args(inp: str) -> list[str]:
        return ["materialize", "--store-dir", str(store), "--input-snapshot", inp, "--factor-set-manifest", str(mpath)]

    pp, op = _run_cli(_mat_args(str(fx_p["dir"])), cwd=tmp_path)
    assert pp.returncode == 1 and op["error_kind"] == "partial_snapshot_forbidden" and op["status"] == "error"
    assert op["error_kind"] in ERROR_KIND_TO_EXIT_CODE and ERROR_KIND_TO_EXIT_CODE[op["error_kind"]] == pp.returncode

    # 未授权 --end 触及 Holdout -> holdout_sealed 且不发布快照
    fx = build_input_snapshot_fixture(tmp_path / "in_ok")
    ph, oh = _run_cli(_mat_args(str(fx["dir"])) + ["--end", "2022-01-04"], cwd=tmp_path)
    assert ph.returncode == 1 and oh["error_kind"] == "holdout_sealed"
    assert not (store / "factor_values" / "snapshots").exists() or not list((store / "factor_values" / "snapshots").iterdir())

    # 缺省 manifest 且无 approved_default.json -> no_approved_default
    pnd, ond = _run_cli(
        ["materialize", "--store-dir", str(store), "--input-snapshot", str(fx["dir"])], cwd=tmp_path
    )
    assert pnd.returncode == 1 and ond["error_kind"] == "no_approved_default"

    # 输入分片改 1 字节 -> input_snapshot_integrity_error
    pq_path = fx["dir"] / "panel" / "daily.parquet"
    b = bytearray(pq_path.read_bytes())
    b[-15] ^= 0x11
    pq_path.write_bytes(bytes(b))
    pit, oit = _run_cli(_mat_args(str(fx["dir"])), cwd=tmp_path)
    assert pit.returncode == 1 and oit["error_kind"] == "input_snapshot_integrity_error"

    # store_root 在 git 工作树内 -> store_root_invalid
    git_dir = tmp_path / "fake_git"
    (git_dir / ".git").mkdir(parents=True)
    pg, og = _run_cli(
        ["materialize", "--store-dir", str(git_dir / "inside"), "--input-snapshot", str(fx["dir"]),
         "--factor-set-manifest", str(mpath)], cwd=tmp_path,
    )
    assert pg.returncode == 1 and og["error_kind"] == "store_root_invalid"


def test_contract_snapshot_script_verify_capture_and_three_scripts(tmp_path: Path) -> None:
    import tomllib

    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["scripts"] == {
        "qstock-mcp": "qstock_mcp.server:main",
        "qstock-scheduler": "qstock_cli.scheduler:main",
        "qstock-factor": "qstock_factor.cli:main",
    }

    # 真实 console script 在 editable 安装后可调用，且 --help 只列已交付子命令
    qf_bin = REPO_ROOT / ".venv" / "bin" / "qstock-factor"
    assert qf_bin.exists(), "qstock-factor console script 未安装（须先 editable 安装本分支）"
    hp = subprocess.run([str(qf_bin), "--help"], capture_output=True, text=True, check=False, timeout=30)
    assert hp.returncode == 0 and "materialize" in hp.stdout and "inspect" in hp.stdout and "research" in hp.stdout and "apply" in hp.stdout

    # 契约快照 verify 绿
    pv = subprocess.run(
        [sys.executable, str(CONTRACT_SCRIPT), "verify", "--baseline", str(CONTRACT_PATH)],
        cwd=str(REPO_ROOT), capture_output=True, text=True, check=False, timeout=30,
    )
    assert pv.returncode == 0, pv.stdout + pv.stderr
    assert json.loads(pv.stdout)["ok"] is True

    # capture 到临时路径字节级复现 committed 快照（确定性反射）
    out_cap = tmp_path / "captured.json"
    pc = subprocess.run(
        [sys.executable, str(CONTRACT_SCRIPT), "capture", "--output", str(out_cap)],
        cwd=str(REPO_ROOT), capture_output=True, text=True, check=False, timeout=30,
    )
    assert pc.returncode == 0, pc.stderr
    assert out_cap.read_bytes() == CONTRACT_PATH.read_bytes()

    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert contract["cli"]["entry_point"] == "qstock-factor"
    assert contract["cli"]["command_count"] == 4
    assert sorted(c["name"] for c in contract["cli"]["commands"]) == ["apply", "inspect", "materialize", "research"]
    assert contract["error_kinds"] == ERROR_KIND_TO_EXIT_CODE
    assert tuple(contract["degradation_kinds"]) == DEGRADATION_KINDS
    assert contract["exit_codes"] == EXIT_CODES
    assert contract["artifact_schema_versions"] == ARTIFACT_SCHEMA_VERSIONS

    # 篡改基线 verify 非零退出
    bad = tmp_path / "bad_baseline.json"
    mutated = dict(contract)
    mutated["cli"] = {**contract["cli"], "command_count": 99}
    bad.write_text(json.dumps(mutated), encoding="utf-8")
    pb = subprocess.run(
        [sys.executable, str(CONTRACT_SCRIPT), "verify", "--baseline", str(bad)],
        cwd=str(REPO_ROOT), capture_output=True, text=True, check=False, timeout=30,
    )
    assert pb.returncode == 1 and json.loads(pb.stdout)["ok"] is False

    # 原外部契约快照文件 git diff 为零（不依赖本机 mcp 版本的 title 差异）
    gd = subprocess.run(
        ["git", "diff", "--exit-code", "--", "docs/contracts/qstock-external-contract.json"],
        cwd=str(REPO_ROOT), capture_output=True, text=True, check=False, timeout=30,
    )
    assert gd.returncode == 0
