"""PostgreSQL 外部工具定位与备份校验（issue #241 从 utils 迁入）。

依赖 PATH 与外部进程（`pg_restore --list`），属有外部交互的运行时能力，
不是确定性纯函数。
"""

import shutil
import subprocess
from pathlib import Path


def pg_tool(name: str) -> str:
    path = shutil.which(name)
    if path:
        return path
    candidate = Path("/Applications/Postgres.app/Contents/Versions/18/bin") / name
    if candidate.exists():
        return str(candidate)
    raise RuntimeError(f"找不到 {name}")


def validate_backup(path: str) -> None:
    subprocess.run(
        [pg_tool("pg_restore"), "--list", path],
        check=True, capture_output=True, text=True,
    )
