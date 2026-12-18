"""CLI 与 MCP 共享核心（issue #241）。

按 `CONTEXT.md` 的四类划分，各类别分别约束副作用、状态生命周期与确定性，
不统一视为无状态或幂等：

- `domain`：业务契约与领域规则，常量与纯函数，无 IO、无连接。
- `read_model`：共享只读数据访问，只发 SELECT，无写入、无 DDL。
- `runtime`：有状态运行时（连接、租约、配额、节流），生命周期显式。
- `utils`：确定性技术函数，给定输入必得同一结果，不写环境。

依赖方向固定：入口侧 `qstock_mcp`（CLI / MCP）可 import `qstock_core`；
`qstock_core` 不得 import `qstock_mcp`。门禁见
`tests/test_core_import_boundaries.py`。
"""
