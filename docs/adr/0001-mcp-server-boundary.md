# ADR 0001：MCP 数据服务边界与 skill 侧指标计算

Status: Accepted
Baseline: 0.1.0rc1

## Context

项目需要稳定的数据服务边界，同时允许指标和分析方法独立演进。市场数据生产、库内查询、上游透传、结论持久化和指标计算具有不同的副作用与变化频率，不应全部集中在 MCP server。

## Decision

- 项目沿用五个逻辑能力面：init、fetch/ingest、proxy、query、conclusions。
- init 与市场数据 fetch/ingest 由 CLI 承担；MCP 保留市场 query、proxy、conclusions 及指定的资讯读写。具体工具与权限边界由 ADR 0022 规定。
- 对外个股日线只提供 `stock_daily_qfq` 的纯读查询；`stock_daily_raw` 仅作内部事实，不形成 MCP 或 skill 消费契约。
- MA、MACD、BOLL、RSI 等指标计算留在 agent skill 侧。skill 内嵌 Python 脚本通过 stdin/stdout 管道消费 `query_daily_qfq` 等查询工具的 JSON，现算现用，不物化、不写回数据库。
- 指标是库内日线数据的纯函数；保持指标在 skill 侧可以避免指标清单变化牵动 MCP 发版，并使 skill 不直接依赖数据库连接。
- 查询不触发补抓。调用方负责提供满足指标收敛要求的历史长度，并处理数据不足、pending 和混合隔离披露。

## Consequences

- 新增或修改指标不需要改变 MCP 工具面。
- `query_daily_qfq` 的输出结构是跨仓库稳定契约；高精度价格字符串、来源、锚日期、pending 和混合隔离均属于该契约。
- raw 只供内部 qfq 追加、事件重锚、覆盖核验和生产追赶使用，不经公共 MCP 或 skill 暴露。
- skill 的集成消费不改变 CLI 写库 / MCP 消费边界。
