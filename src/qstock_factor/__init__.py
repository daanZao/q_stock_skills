"""独立因子域包（Spec #459，ADR 0040）。

运行期零上游、零 PostgreSQL、零 MCP，不 import `qstock_cli` / `qstock_mcp`。
T1 仅交付包骨架、纯常量/类型、包数据资源加载与纯契约校验；计算与 CLI 由后续任务票交付。
"""

from . import constants, resources, types

__all__ = ["constants", "resources", "types"]
