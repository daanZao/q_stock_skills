"""最小 `.env` 加载器（ADR 0024 §7）：只用标准库 `os`/`pathlib`，不引新依赖。

用途：本地凭据（如 `HITHINK_FINANCE_API_KEY`）放仓库根 `.env`，进程启动时不会
自动注入环境变量；本模块提供可重复执行的最小补充加载。

定位顺序（`find_env_file`）：

1. `QSTOCK_ENV_FILE` 显式指定文件（覆盖默认定位；文件不存在不算错，返回 None）；
2. 否则从当前工作目录向上找第一个含 `pyproject.toml` 的目录，读该目录下 `.env`。

优先级：**进程环境变量永远优先**——只补尚未设置的键（键已存在于 `environ` 即
不覆盖，含空串：是否算"配好了"由调用方判定）。缺文件不算错（返回空结果）。
解析规则（`parse_env_text`）：忽略空行与整行 `#` 注释；行首可选 `export `；
必须含 `=`（无 `=` 的行跳过）；值两端成对的单/双引号剥掉一对，其余原样保留
（不做转义、不剥行内 `#`——整行注释才是注释）。
"""

from __future__ import annotations

import os
from collections.abc import MutableMapping
from pathlib import Path
from typing import cast

ENV_FILE_NAME = ".env"
# 仓库根标记：向上找第一个含该文件的目录即仓库根
ROOT_MARKER = "pyproject.toml"
# 显式覆盖 .env 文件路径的环境变量名
ENV_FILE_OVERRIDE = "QSTOCK_ENV_FILE"


def parse_env_text(text: str) -> dict[str, str]:
    """`.env` 文本 → {键: 值}（纯函数，不碰环境）。规则见模块头注。"""
    out: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        out[key] = value
    return out


def find_env_file(
    *,
    start: str | Path | None = None,
    override: str | None = None,
) -> Path | None:
    """定位 `.env` 文件；找不到或显式指定文件不存在 → None（缺文件不算错）。

    `override` 缺省读 `QSTOCK_ENV_FILE`；`start` 缺省当前工作目录（测试可注入）。
    """
    explicit = override if override is not None else os.environ.get(ENV_FILE_OVERRIDE)
    if explicit:
        path = Path(explicit).expanduser()
        return path if path.is_file() else None
    cur = Path(start if start is not None else Path.cwd()).resolve()
    for directory in (cur, *cur.parents):
        if (directory / ROOT_MARKER).is_file():
            candidate = directory / ENV_FILE_NAME
            return candidate if candidate.is_file() else None
    return None


def load_env_file(
    path: str | Path | None = None,
    *,
    start: str | Path | None = None,
    override: str | None = None,
    environ: MutableMapping[str, str] | None = None,
) -> dict[str, str]:
    """把 `.env` 加载进环境：**只补未设置的键**，返回本次实际写入的键值。

    幂等：第二次调用时键已在环境里，不再写入也不再覆盖。`path` 显式给出文件时
    只用该文件；否则按 `find_env_file(start=..., override=...)` 定位。缺文件返回
    `{}` 不算错。`environ` 缺省 `os.environ`（测试可注入普通 dict，不污染进程）。
    """
    env = os.environ if environ is None else environ
    if path is not None:
        env_path: Path | None = Path(path)
        if not cast(Path, env_path).is_file():
            env_path = None
    else:
        env_path = find_env_file(start=start, override=override)
    if env_path is None:
        return {}
    applied: dict[str, str] = {}
    for key, value in parse_env_text(env_path.read_text(encoding="utf-8")).items():
        if key in env:
            continue
        env[key] = value
        applied[key] = value
    return applied
