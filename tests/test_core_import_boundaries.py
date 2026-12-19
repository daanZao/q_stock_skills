"""共享核心（`qstock_core`）的静态依赖门禁（issue #241）。

四类各有硬边界，不靠人记：

- 依赖方向：`qstock_core` 任何模块都不得 import `qstock_mcp`（入口侧只能被依赖，不能反向依赖）。
- `domain` / `utils`：无数据库、无 MCP 依赖，也不得 import `read_model` / `runtime`。
- `read_model`：只读——源码里不得出现写语句、DDL 或事务提交。
- 不留旧 import 转发 shim：迁出的旧模块路径不得再存在。

`runtime` 只受方向约束：它本来就要建连接、持有租约等状态。
"""

import ast
import re
from pathlib import Path


SRC = Path(__file__).resolve().parents[1] / "src"
CORE = SRC / "qstock_core"
ENTRY = SRC / "qstock_mcp"
SHIMMED_OUT = (
    "dates.py",
    "output.py",
    "deprecations.py",
    "pg_tools.py",
    "db.py",
    "baostock_api.py",
    "baostock_lease.py",
    "baostock_throttle.py",
    "baostock_breaker.py",
    "baostock_errors.py",
    "runtime_policy.py",
    "mx_quota.py",
    "mx_client.py",
    "tools_baostock.py",
    "adapters/_bse_codes.py",
    "tools_sw_board.py",
)
PURE_SUBPACKAGES = ("domain", "utils")
FORBIDDEN_FOR_PURE = ("psycopg2", "qstock_core.read_model", "qstock_core.runtime", "mcp")
WRITE_SQL = re.compile(
    r"\b(?:INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|CREATE\s+(?:TABLE|INDEX|VIEW|SEQUENCE)"
    r"|ALTER\s+TABLE|DROP\s+(?:TABLE|INDEX|VIEW|SEQUENCE)|TRUNCATE|DO\s+UPDATE)\b",
    re.IGNORECASE,
)
EXECUTE_VALUES_CALL = re.compile(r"\bexecute_values\s*\(")
COMMIT_CALL = re.compile(r"\.commit\(\)")


def _core_modules() -> list[Path]:
    paths = sorted(p for p in CORE.rglob("*.py") if "__pycache__" not in p.parts)
    assert paths, "qstock_core 包不存在或为空"
    return paths


def _imported_names(path: Path) -> set[str]:
    """模块的绝对 import 名集合；相对 import 按包路径还原。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package_parts = path.relative_to(SRC).with_suffix("").parts[:-1]
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = list(package_parts[: len(package_parts) - (node.level - 1)])
                module = ".".join([*base, *(node.module.split(".") if node.module else [])])
            else:
                module = node.module or ""
            if module:
                names.add(module)
            names.update(
                f"{module}.{alias.name}" if module else alias.name for alias in node.names
            )
    return {name for name in names if name}


def _touches(namespace: str, prefix: str) -> bool:
    return namespace == prefix or namespace.startswith(prefix + ".")


def test_core_never_imports_entry_sides() -> None:
    offenders = []
    for path in _core_modules():
        for name in _imported_names(path):
            if _touches(name, "qstock_mcp"):
                offenders.append(f"{path.relative_to(SRC)} → {name}")

    assert not offenders, f"qstock_core 不得 import qstock_mcp：{offenders}"


def test_domain_and_utils_have_no_db_or_stateful_dependency() -> None:
    offenders = []
    for path in _core_modules():
        parts = path.relative_to(CORE).parts
        if not parts or parts[0] not in PURE_SUBPACKAGES:
            continue
        for name in _imported_names(path):
            if any(_touches(name, forbidden) for forbidden in FORBIDDEN_FOR_PURE):
                offenders.append(f"{path.relative_to(SRC)} → {name}")

    assert not offenders, f"domain/utils 只放纯契约与确定性函数：{offenders}"


def test_read_model_contains_no_writes_or_ddl() -> None:
    offenders = []
    for path in _core_modules():
        parts = path.relative_to(CORE).parts
        if not parts or parts[0] != "read_model":
            continue
        text = path.read_text(encoding="utf-8")
        if WRITE_SQL.search(text):
            offenders.append(f"{path.relative_to(SRC)} 出现写语句/DDL")
        if COMMIT_CALL.search(text):
            offenders.append(f"{path.relative_to(SRC)} 出现事务提交")
        if EXECUTE_VALUES_CALL.search(text):
            offenders.append(f"{path.relative_to(SRC)} 出现 execute_values 批量写")

    assert not offenders, f"read_model 只读：{offenders}"


def test_moved_modules_leave_no_import_shim_behind() -> None:
    leftovers = [name for name in SHIMMED_OUT if (ENTRY / name).exists()]

    assert not leftovers, f"旧模块路径不得保留转发 shim：{leftovers}"


def test_schema_ddl_stays_on_cli_side() -> None:
    offenders = [
        str(path.relative_to(SRC))
        for path in _core_modules()
        if "def ensure_schema" in path.read_text(encoding="utf-8")
    ]

    assert not offenders, f"ensure_schema 只归 CLI，不进共享核心：{offenders}"
    assert (ENTRY / "ddl.py").exists(), "CLI 侧应保有 ensure_schema 的落点"


def test_write_repository_has_no_select_functions() -> None:
    tree = ast.parse((ENTRY / "repository.py").read_text(encoding="utf-8"))
    offenders = [
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name.startswith("select_")
    ]

    assert not offenders, f"共享 SELECT 只在 qstock_core.read_model.repository：{offenders}"
