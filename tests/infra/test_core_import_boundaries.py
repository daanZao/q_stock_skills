"""四包（CLI / 共享核心 / MCP / 因子域）的静态依赖门禁（issue #241/#242、Spec #459 T1）。

- 因子域 `qstock_factor` 独立于入口与 PG：不 import `qstock_cli`/`qstock_mcp`、
  `psycopg2`、DB 运行时/读写模型、网络库或 AlphaPurify 主包，不写 SQL/DDL；
  `qstock_cli` 与 `qstock_mcp` 也不反向 import `qstock_factor`。
- 依赖方向只有 CLI→core 与 MCP→core：`qstock_core` 不 import 任一入口，
  `qstock_cli` 与 `qstock_mcp` 互不 import（核心不反向依赖入口）。
- `domain` / `utils`：无数据库、无 MCP 依赖，也不得 import `read_model` / `runtime`。
- `read_model`：只读——源码里不得出现写语句、DDL 或事务提交。
- 不留旧 import 转发 shim：旧 `qstock_mcp.<模块>` 路径不得存在，MCP 包只留入口
  专属模块（server / MCP 工具核心 / MCP 写例外）。
- DDL 与种子数据只归 CLI 包；MCP 源码只允许写 `conclusions` / `news_items`。
- MCP 的 import 图不加载任何 `qstock_cli` 模块（不连带 CLI 采集、回填或测试支持）。

`runtime` 只受方向约束：它本来就要建连接、持有租约等状态。
"""

import ast
import re
import subprocess
import sys
import tomllib
from pathlib import Path

from tests.support.fixtures import REPO_ROOT


SRC = REPO_ROOT / "src"
CORE = SRC / "qstock_core"
CLI = SRC / "qstock_cli"
MCP = SRC / "qstock_mcp"
FACTOR = SRC / "qstock_factor"
FACTOR_SUBPACKAGES = ("domain", "store", "risk", "research", "apply")

# 因子域运行期零 PG / 零上游网络 / 不内嵌入口或归因依赖。
FACTOR_FORBIDDEN_IMPORTS = (
    "qstock_cli",
    "qstock_mcp",
    "psycopg2",
    "mcp",
    "qstock_core.runtime",
    "qstock_core.read_model",
    "requests",
    "httpx",
    "urllib.request",
    "socket",
    "baostock",
    "alphapurify",
)

# MCP 包允许存在的顶层模块（#242 收敛后）：薄包装 server + 4 个 MCP 工具核心
# + 指定写例外 news/conclusions 的落库实现。
MCP_TOP_LEVEL_MODULES = {
    "__init__.py",
    "server.py",
    "repository.py",
    "tools_conclusions.py",
    "tools_ledger.py",
    "tools_mx.py",
}

# 从 qstock_mcp 迁出、且不得在 qstock_mcp 留转发 shim 的模块名。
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
    "tools_sw_board.py",
    "adapters",
    "sql",
    "data",
    "_sw_classify.py",
    "cli_output.py",
    "daily_parity.py",
    "ddl.py",
    "derived_replay.py",
    "direct_delivery.py",
    "fetch_chain.py",
    "index_parity.py",
    "ledger.py",
    "migrate_volume.py",
    "parity_acceptance.py",
    "qfq_backfill.py",
    "qfq_backup.py",
    "qfq_catchup_gate.py",
    "qfq_incremental.py",
    "qfq_reconcile.py",
    "qfq_refresh.py",
    "qfq_restore_baseline.py",
    "restore_acceptance.py",
    "scheduler.py",
    "snapshot_parity.py",
    "stock_list_parity.py",
    "sw_board_parity.py",
    "testdb.py",
    "tools_backfill.py",
    "tools_board.py",
    "tools_coverage.py",
    "tools_daily.py",
    "tools_index.py",
    "tools_init.py",
    "tools_lhb.py",
    "tools_morning.py",
    "tools_snapshot.py",
    "tools_strong.py",
)

PURE_SUBPACKAGES = ("domain", "utils")
FORBIDDEN_FOR_PURE = ("psycopg2", "qstock_core.read_model", "qstock_core.runtime", "mcp")
WRITE_SQL = re.compile(
    r"\b(?:INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|CREATE\s+(?:TABLE|INDEX|VIEW|SEQUENCE)"
    r"|ALTER\s+TABLE|DROP\s+(?:TABLE|INDEX|VIEW|SEQUENCE)|TRUNCATE|DO\s+UPDATE)\b",
    re.IGNORECASE,
)
WRITE_TABLE = re.compile(
    r"\b(?:INSERT\s+INTO|DELETE\s+FROM)\s+(\w+)|\bUPDATE\s+(?!SET\b)(\w+)",
    re.IGNORECASE,
)
DDL_STATEMENT = re.compile(
    r"\b(?:CREATE\s+(?:TABLE|INDEX|VIEW|SEQUENCE)|ALTER\s+TABLE"
    r"|DROP\s+(?:TABLE|INDEX|VIEW|SEQUENCE)|TRUNCATE)\b",
    re.IGNORECASE,
)
EXECUTE_VALUES_CALL = re.compile(r"\bexecute_values\s*\(")
COMMIT_CALL = re.compile(r"\.commit\(\)")

# MCP 唯二的 PG 写例外（ADR 0022、#236 Q1–Q19）。
MCP_WRITE_EXCEPTION_TABLES = {"conclusions", "news_items"}


def _package_modules(package: Path) -> list[Path]:
    paths = sorted(p for p in package.rglob("*.py") if "__pycache__" not in p.parts)
    assert paths, f"{package.name} 包不存在或为空"
    return paths


def _core_modules() -> list[Path]:
    return _package_modules(CORE)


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
            if _touches(name, "qstock_mcp") or _touches(name, "qstock_cli"):
                offenders.append(f"{path.relative_to(SRC)} → {name}")

    assert not offenders, f"qstock_core 不得 import 入口包：{offenders}"


def test_cli_and_mcp_never_import_each_other() -> None:
    offenders = []
    for path in _package_modules(CLI):
        for name in _imported_names(path):
            if _touches(name, "qstock_mcp") or _touches(name, "qstock_factor"):
                offenders.append(f"{path.relative_to(SRC)} → {name}")
    for path in _package_modules(MCP):
        for name in _imported_names(path):
            if _touches(name, "qstock_cli") or _touches(name, "qstock_factor"):
                offenders.append(f"{path.relative_to(SRC)} → {name}")

    assert not offenders, f"CLI 与 MCP 不得互相 import，也不反向依赖 qstock_factor：{offenders}"


def test_factor_package_never_imports_entries_pg_or_network() -> None:
    offenders = []
    for path in _package_modules(FACTOR):
        for name in _imported_names(path):
            if any(_touches(name, prefix) for prefix in FACTOR_FORBIDDEN_IMPORTS):
                offenders.append(f"{path.relative_to(SRC)} → {name}")
        text = path.read_text(encoding="utf-8")
        if WRITE_SQL.search(text) or DDL_STATEMENT.search(text) or COMMIT_CALL.search(text):
            offenders.append(f"{path.relative_to(SRC)} 出现写 SQL/DDL/commit")

    assert not offenders, f"qstock_factor 必须保持零入口反向依赖、零 PG、零网络写：{offenders}"


def test_factor_package_subpackages_and_data_layout_exist() -> None:
    assert (FACTOR / "__init__.py").is_file(), "缺 src/qstock_factor/__init__.py"
    for sub in FACTOR_SUBPACKAGES:
        assert (FACTOR / sub / "__init__.py").is_file(), f"缺子包 {sub}/__init__.py"
    data_dir = FACTOR / "data"
    assert data_dir.is_dir(), "缺包数据目录 src/qstock_factor/data"
    assert not (data_dir / "__init__.py").exists(), "data 目录只放 JSON 包数据"
    schemas = sorted(p.name for p in data_dir.glob("*.schema.json"))
    assert schemas == sorted([
        "factor-set-manifest-v1.schema.json",
        "factor-research-report-v2.schema.json",
        "strategy-params-v1.schema.json",
        "local-screen-abs-ir-gate-snapshot-v1.schema.json",
    ])
    frozen = sorted(p.name for p in data_dir.glob("gtja191_v1_*.json"))
    assert frozen == sorted([
        "gtja191_v1_canonical_formulas.json",
        "gtja191_v1_formula_set_payload.json",
        "gtja191_v1_frozen_config.json",
    ])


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


def test_mcp_keeps_only_entry_specific_modules() -> None:
    """MCP 包只剩入口专属模块：多一个顶层模块就说明有东西没落到 CLI 或 core。"""
    top_level = {p.name for p in MCP.glob("*.py")}
    subpackages = sorted(p.name for p in MCP.iterdir() if p.is_dir() and (p / "__init__.py").exists())

    assert top_level == MCP_TOP_LEVEL_MODULES, (
        f"qstock_mcp 顶层模块超出入口专属清单：+{sorted(top_level - MCP_TOP_LEVEL_MODULES)} "
        f"-{sorted(MCP_TOP_LEVEL_MODULES - top_level)}"
    )
    assert not subpackages, f"qstock_mcp 不应再有子包：{subpackages}"


def test_moved_modules_leave_no_import_shim_behind() -> None:
    leftovers = [name for name in SHIMMED_OUT if (MCP / name).exists()]

    assert not leftovers, f"旧模块路径不得保留转发 shim：{leftovers}"
    assert (CLI / "scheduler.py").exists(), "CLI 侧应持有调度入口"
    assert (CLI / "ddl.py").exists(), "CLI 侧应持有 ensure_schema 落点"


def test_schema_ddl_and_seed_data_stay_on_cli_side() -> None:
    offenders = [
        str(path.relative_to(SRC))
        for path in _core_modules() + _package_modules(MCP)
        if "def ensure_schema" in path.read_text(encoding="utf-8")
    ]

    assert not offenders, f"ensure_schema 只归 CLI，不进共享核心或 MCP：{offenders}"
    assert (CLI / "ddl.py").exists(), "CLI 侧应保有 ensure_schema 的落点"
    assert (CLI / "sql").is_dir() and list((CLI / "sql").glob("*.sql")), "DDL SQL 归 CLI 包"
    assert (CLI / "data" / "sw_industry_meta.csv").exists(), "种子 CSV 归 CLI 包"
    assert not (MCP / "sql").exists(), "MCP 不携带 DDL"
    assert not (MCP / "data").exists(), "MCP 不携带种子数据"
    ddl_text = (CLI / "ddl.py").read_text(encoding="utf-8")
    assert 'resources.files("qstock_cli")' in ddl_text, "DDL 资源必须从 qstock_cli 包加载"


def test_console_scripts_and_package_data_follow_the_packages() -> None:
    """console script 是外部兼容边界（T3 起恰 3 项）；包数据随各包归属同步。"""
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    scripts = project["project"]["scripts"]
    package_data = project["tool"]["setuptools"]["package-data"]

    assert scripts == {
        "qstock-mcp": "qstock_mcp.server:main",
        "qstock-scheduler": "qstock_cli.scheduler:main",
        "qstock-factor": "qstock_factor.cli:main",
    }
    assert package_data.get("qstock_cli") == ["sql/*.sql", "data/*.csv"]
    assert package_data.get("qstock_core") == ["data/*.csv"]
    assert package_data.get("qstock_factor") == ["data/*.json"]
    assert "qstock_mcp" not in package_data, "MCP 不再携带 SQL/种子数据"


def test_write_repositories_have_no_select_functions() -> None:
    offenders = []
    for package in (CLI, MCP):
        tree = ast.parse((package / "repository.py").read_text(encoding="utf-8"))
        offenders += [
            f"{package.name}/repository.py:{node.name}"
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name.startswith("select_")
        ]

    assert not offenders, f"共享 SELECT 只在 qstock_core.read_model.repository：{offenders}"


def test_mcp_writes_only_declared_exception_tables() -> None:
    """MCP 市场数据只读（ADR 0022）：写语句目标只能是 news_items / conclusions。"""
    offenders = []
    for path in _package_modules(MCP):
        text = path.read_text(encoding="utf-8")
        if DDL_STATEMENT.search(text):
            offenders.append(f"{path.relative_to(SRC)} 出现 DDL")
        for insert_table, update_table in WRITE_TABLE.findall(text):
            table = insert_table or update_table
            if table.lower() not in MCP_WRITE_EXCEPTION_TABLES:
                offenders.append(f"{path.relative_to(SRC)} 写入未授权表 {table}")

    assert not offenders, f"MCP 只允许写 news_items / conclusions：{offenders}"


def _loaded_modules_after(import_target: str) -> set[str]:
    """干净子进程里 import 目标后加载的全部模块名。"""
    code = (
        f"import {import_target}\n"
        "import sys\n"
        "print('\\n'.join(sorted({m.split('.')[0] + '.' + m.split('.')[1]"
        " if '.' in m else m for m in sys.modules})))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


def test_mcp_import_graph_excludes_cli_modules() -> None:
    """MCP 入口不得连带 CLI 的采集、回填、调度或测试支持模块。"""
    loaded = _loaded_modules_after("qstock_mcp.server")

    cli_packages = {name for name in loaded if name.startswith("qstock_cli")}
    assert not cli_packages, f"import qstock_mcp.server 加载了 CLI 模块：{sorted(cli_packages)}"


def test_cli_import_graph_excludes_mcp_modules() -> None:
    loaded = _loaded_modules_after("qstock_cli.scheduler")

    mcp_packages = {name for name in loaded if name.startswith("qstock_mcp")}
    assert not mcp_packages, f"import qstock_cli.scheduler 加载了 MCP 模块：{sorted(mcp_packages)}"


def test_factor_import_graph_excludes_entries_pg_and_alphapurify() -> None:
    loaded = _loaded_modules_after("qstock_factor")
    forbidden = {
        name
        for name in loaded
        if name.split(".")[0] in {"qstock_cli", "qstock_mcp", "psycopg2", "mcp", "alphapurify"}
    }
    assert not forbidden, f"import qstock_factor 加载了入口/PG/AP 模块：{sorted(forbidden)}"
