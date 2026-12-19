"""跨入口集成套件（#243）：CLI↔MCP、真实 console script 与真实 stdio 进程。

- 唯一允许同时 import `qstock_cli` 与 `qstock_mcp` 的套件；
- 真实 `qstock-mcp` stdio、`qstock-scheduler` 入口、备份恢复与跨入口契约锚点；
- 本可独立测试的单入口用例不得放这里（各自归 `cli`/`mcp`）。
"""
