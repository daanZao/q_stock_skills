"""测试套件布局与 import 边界门禁（#243）。

分套后的硬约束，全部静态可得，不触库不触网：

- `tests/` 顶层只剩 `conftest.py`、`support/` 与六个套件目录，测试文件都在套件内；
- 套件目录与 `tests/` 都带 `__init__.py`，模块名固定为 `tests.<suite>.<module>`；
- `tests/support` 不被收集（无 `test_*.py`），且只提供中立数据/环境工具；
- 测试文件不 import 另一个测试文件，也不再用 `from fakes import` / `from conftest
  import` 这类隐式 `sys.path` 依赖（一律 `tests.support.*` 绝对导入）；
- `tests/cli` 不 import `qstock_mcp`、`tests/mcp` 不 import `qstock_cli`；跨入口 import
  只出现在 `tests/integration`；
- `tests/adapters` 只打适配器与共享核心（不触 PG）；`tests/core` 只允许
  `qstock_cli.repository` / `qstock_cli.adapters` 作写侧种子；
- 套件夹具的 DSN 注入各自单一：CLI 只注入 `PG_DSN`，MCP 只注入 `MCP_PG_DSN`；
- `core`/`adapters`/`mcp`/`infra` 不直接读墙钟（`date.today()` / `datetime.now()`）：
  确定性由固定日期常量或注入时钟给出；`cli`/`integration` 例外——实时语义 section
  的用例必须用真实的今天，静态判不了，靠评审。

默认路径（产品代码无参读时钟，如 `today_str()` / `is_trading_time()`）是允许的：那
就是"以跑的时候为准"的正式语义；门禁只约束测试不许把墙钟当交易日。
"""

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTS = REPO_ROOT / "tests"
SUITES = ("cli", "mcp", "core", "adapters", "integration", "infra")
SUPPORT = TESTS / "support"

# 套件 → 允许出现的 qstock_cli 模块前缀（其余入口 import 一律禁止）
CLI_PREFIXES_HOSTING_ENTRY = {
    "cli": ("qstock_cli",),
    "integration": ("qstock_cli",),
    "infra": ("qstock_cli",),
    "core": ("qstock_cli.repository", "qstock_cli.adapters"),
    "adapters": ("qstock_cli.adapters",),
    "mcp": (),
}
MCP_PREFIXES_HOSTING_ENTRY = {
    "mcp": ("qstock_mcp",),
    "integration": ("qstock_mcp",),
    "infra": ("qstock_mcp",),
    "cli": (),
    "core": (),
    "adapters": (),
}
# 不读墙钟的套件（确定性由常量/注入给出）
WALL_CLOCK_FORBIDDEN = ("core", "adapters", "mcp", "infra")


def _test_files(suite: str) -> list[Path]:
    return sorted((TESTS / suite).glob("test_*.py"))


def _all_test_files() -> list[Path]:
    return [path for suite in SUITES for path in _test_files(suite)]


def _imported_modules(path: Path) -> set[str]:
    """模块顶层与函数体内出现的绝对 import 名（含 `module.name` 形式）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                # 只取别名限定名：`from qstock_cli import adapters` 必须按
                # `qstock_cli.adapters` 判定，退化成裸包名会误报
                names.update(
                    f"{node.module}.{alias.name}" for alias in node.names
                )
                if not node.names:
                    names.add(node.module)
            else:  # 相对 import 或裸 `from X import`
                names.update(alias.name for alias in node.names)
    return names


def _touches(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def _offenders(suite: str, allowed_prefixes: tuple[str, ...], target: str) -> list[str]:
    offenders = []
    for path in _test_files(suite):
        for name in _imported_modules(path):
            if not _touches(name, target):
                continue
            if any(_touches(name, prefix) for prefix in allowed_prefixes):
                continue
            offenders.append(f"{path.relative_to(REPO_ROOT)} → {name}")
    return offenders


def test_suites_exist_and_hold_every_test_file() -> None:
    assert (TESTS / "__init__.py").is_file(), "tests 必须是包（模块名固定）"
    for suite in SUITES:
        assert (TESTS / suite / "__init__.py").is_file(), f"{suite} 缺 __init__.py"
    assert (SUPPORT / "__init__.py").is_file(), "support 必须是包"

    loose = sorted(p.name for p in TESTS.glob("test_*.py"))
    assert not loose, f"测试文件必须归套件目录，tests/ 顶层不得散放：{loose}"
    for suite in SUITES:
        assert _test_files(suite), f"{suite} 套件为空（套件清单与目录脱节）"


def test_support_is_not_collected_as_tests() -> None:
    collected = sorted(p.name for p in SUPPORT.rglob("test_*.py"))
    assert not collected, f"tests/support 只放设施，不得内含测试：{collected}"


def test_no_test_module_imports_another_test_module() -> None:
    offenders = []
    for path in _all_test_files():
        for name in _imported_modules(path):
            parts = name.split(".")
            if len(parts) >= 2 and parts[0] == "tests" and parts[1] in SUITES:
                if parts[-1].startswith("test_") or any(
                    part.startswith("test_") for part in parts[2:]
                ):
                    offenders.append(f"{path.relative_to(REPO_ROOT)} → {name}")
            elif parts[0].startswith("test_") and len(parts) >= 2 and parts[1] in SUITES:
                offenders.append(f"{path.relative_to(REPO_ROOT)} → {name}")
            elif parts[0].startswith("test_"):
                offenders.append(f"{path.relative_to(REPO_ROOT)} → {name}")

    assert not offenders, f"测试文件不得互相 import（共享工件放 tests/support）：{offenders}"


def test_no_implicit_sys_path_imports() -> None:
    """`from fakes import` / `from conftest import` 依赖 pytest 的隐式 sys.path。"""
    offenders = []
    for path in _all_test_files() + sorted(SUPPORT.glob("*.py")):
        for name in _imported_modules(path):
            if name in {"fakes", "conftest"} or name.split(".")[0] in {"fakes", "conftest"}:
                offenders.append(f"{path.relative_to(REPO_ROOT)} → {name}")
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "path":
                if isinstance(node.value, ast.Name) and node.value.id == "sys":
                    offenders.append(f"{path.relative_to(REPO_ROOT)} 修改 sys.path")

    assert not offenders, f"禁止隐式 sys.path 依赖，统一 tests.support.*：{offenders}"


def test_cli_suite_never_imports_mcp() -> None:
    offenders = _offenders("cli", (), "qstock_mcp")
    assert not offenders, f"CLI 套件不得 import MCP（跨入口只放 integration）：{offenders}"


def test_mcp_suite_never_imports_cli() -> None:
    offenders = _offenders("mcp", (), "qstock_cli")
    assert not offenders, f"MCP 套件不得 import CLI（跨入口只放 integration）：{offenders}"


def test_cross_entry_imports_live_only_in_integration() -> None:
    for suite in SUITES:
        if suite == "integration":
            continue
        both = []
        for path in _test_files(suite):
            names = _imported_modules(path)
            has_cli = any(_touches(n, "qstock_cli") for n in names)
            has_mcp = any(_touches(n, "qstock_mcp") for n in names)
            if has_cli and has_mcp:
                both.append(str(path.relative_to(REPO_ROOT)))
        assert not both, f"{suite} 套件出现跨入口 import，应移入 integration：{both}"


def test_suite_entry_import_matrix() -> None:
    for suite, prefixes in CLI_PREFIXES_HOSTING_ENTRY.items():
        offenders = _offenders(suite, prefixes, "qstock_cli")
        assert not offenders, f"{suite} 越界 import qstock_cli：{offenders}"
    for suite, prefixes in MCP_PREFIXES_HOSTING_ENTRY.items():
        offenders = _offenders(suite, prefixes, "qstock_mcp")
        assert not offenders, f"{suite} 越界 import qstock_mcp：{offenders}"


PG_FIXTURES = {"pg_test", "pg_test_dsn", "_prepared_test_db"}


def test_adapters_suite_does_not_touch_postgres() -> None:
    """适配器套件是纯解析：不用 PG 夹具，也不真连库。

    `import psycopg2` + `monkeypatch.setattr(psycopg2, "connect", ...)` 是允许的——
    那是断言"零连接"的手段（`test_fundamentals`）；禁止的是 `psycopg2.connect(...)`
    真实调用与 `pg_test` 系列夹具。
    """
    offenders = []
    for path in _test_files("adapters"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                used = {
                    arg.arg for arg in node.args.args + node.args.kwonlyargs
                } & PG_FIXTURES
                if used:
                    offenders.append(
                        f"{path.relative_to(REPO_ROOT)}:{node.lineno} 使用夹具 {sorted(used)}"
                    )
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "connect"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "psycopg2"
            ):
                offenders.append(
                    f"{path.relative_to(REPO_ROOT)}:{node.lineno} 调用 psycopg2.connect()"
                )
    assert not offenders, f"适配器套件是纯解析（不触 PG）：{offenders}"


def test_wall_clock_free_suites_do_not_read_time() -> None:
    offenders = []
    for suite in WALL_CLOCK_FORBIDDEN:
        for path in _test_files(suite):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                dotted = (
                    f"{getattr(func.value, 'id', '')}.{func.attr}"
                    if isinstance(func, ast.Attribute)
                    else getattr(func, "id", "")
                )
                if dotted in {"date.today", "datetime.today", "datetime.now", "datetime.utcnow"}:
                    offenders.append(
                        f"{path.relative_to(REPO_ROOT)}:{node.lineno} → {dotted}()"
                    )
    assert not offenders, (
        "这些套件的用例不得读墙钟（固定日期常量或注入时钟）："
        f"{offenders}"
    )


def _dsn_env_calls(conftest: Path) -> tuple[set[str], set[str]]:
    """conftest 里 monkeypatch.setenv / delenv 的字面量环境变量名。"""
    tree = ast.parse(conftest.read_text(encoding="utf-8"), filename=str(conftest))
    set_env: set[str] = set()
    del_env: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr not in {"setenv", "delenv"} or not node.args:
            continue
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            (set_env if node.func.attr == "setenv" else del_env).add(first.value)
    return set_env, del_env


def test_suites_inject_only_their_own_dsn() -> None:
    cli_set, cli_del = _dsn_env_calls(TESTS / "cli" / "conftest.py")
    mcp_set, mcp_del = _dsn_env_calls(TESTS / "mcp" / "conftest.py")

    assert "PG_DSN" in cli_set, "CLI 套件必须注入 PG_DSN"
    assert "MCP_PG_DSN" not in cli_set and "MCP_PG_DSN" in cli_del, (
        "CLI 套件不得注入 MCP_PG_DSN，应显式删除"
    )
    assert "MCP_PG_DSN" in mcp_set, "MCP 套件必须注入 MCP_PG_DSN"
    assert "PG_DSN" not in mcp_set and "PG_DSN" in mcp_del, (
        "MCP 套件不得注入 PG_DSN，应显式删除"
    )
