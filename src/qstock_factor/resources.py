"""经 `importlib.resources` 读取 `qstock_factor/data/*.json` 包数据（不依赖工作区路径）。"""
from __future__ import annotations

import json
from importlib import resources as importlib_resources
from importlib.resources.abc import Traversable
from typing import Any

from .constants import SCHEMA_FILES


def data_dir_traversable() -> Traversable:
    return importlib_resources.files("qstock_factor").joinpath("data")


def data_dir_files() -> list[Traversable]:
    return sorted(data_dir_traversable().iterdir(), key=lambda entry: entry.name)


def load_data_json(filename: str) -> dict[str, Any]:
    """按纯文件名读取 `data/` 下 JSON 对象；拒绝带目录分隔符或越界路径。"""
    if not filename.endswith(".json") or "/" in filename or "\\" in filename:
        raise ValueError(f"非法包数据文件名: {filename!r}")
    target = data_dir_traversable().joinpath(filename)
    with target.open("r", encoding="utf-8") as fh:
        obj = json.load(fh)
    if not isinstance(obj, dict):
        raise TypeError(f"包数据 JSON 顶层必须是对象: {filename}")
    return obj


def load_schema(kind: str) -> dict[str, Any]:
    try:
        filename = SCHEMA_FILES[kind]
    except KeyError as exc:
        raise KeyError(f"未知 Schema 类型: {kind!r}（可选 {sorted(SCHEMA_FILES)}）") from exc
    return load_data_json(filename)


def load_frozen_config() -> dict[str, Any]:
    return load_data_json("gtja191_v1_frozen_config.json")


def load_formula_set_payload() -> dict[str, Any]:
    return load_data_json("gtja191_v1_formula_set_payload.json")


def load_canonical_formulas() -> dict[str, Any]:
    return load_data_json("gtja191_v1_canonical_formulas.json")
