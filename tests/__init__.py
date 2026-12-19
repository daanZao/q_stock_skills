"""测试套件包（#243）：`tests/{cli,mcp,core,adapters,integration,infra}` + `support`。

带 `__init__.py` 让模块名固定为 `tests.<suite>.<module>`，配合 `pyproject.toml` 的
`pythonpath = ["."]` 显式给出仓库根，不再依赖 pytest 把测试目录塞进 `sys.path`
（`from fakes import ...` / `from conftest import ...` 已全部改为 `tests.support.*`）。
"""
