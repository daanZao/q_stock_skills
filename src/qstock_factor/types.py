"""因子域纯值对象类型（不可变、无 IO、无第三方依赖）。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import NewType

Sha256Digest = NewType("Sha256Digest", str)


@dataclass(frozen=True, slots=True)
class DateWindow:
    """闭区间交易日窗口，日期格式 `YYYY-MM-DD`。"""

    start: str
    end: str


@dataclass(frozen=True, slots=True)
class FileShaRef:
    """指向外部/派生文件的相对路径引用与字节 SHA256。"""

    uri: str
    sha256: str
