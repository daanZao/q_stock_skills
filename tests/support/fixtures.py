"""录制响应与仓库根定位：测试文件不再自己按 `__file__` 数层级（#243）。

测试文件分散在 `tests/<suite>/` 后层级各不相同，路径统一从这里取。
"""

from pathlib import Path

# tests/support/fixtures.py → parents[2] = 仓库根
REPO_ROOT = Path(__file__).resolve().parents[2]
TESTS_DIR = REPO_ROOT / "tests"
FIXTURES = TESTS_DIR / "fixtures"


def fixtures(*parts: str) -> Path:
    """`tests/fixtures/` 下的路径，例如 `fixtures("tencent")`。"""
    return FIXTURES.joinpath(*parts)


# 成分字典真实 xls（12,929 行基准）：多个套件用例共用，路径只在这里出现一次
CLASSIFY_XLS = fixtures("StockClassifyUse_stock.xls")
