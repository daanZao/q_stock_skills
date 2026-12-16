# MCP server 的能力边界：五个数据能力面，指标计算留在 skill 侧

2026-12-14 修订：ADR 0022 取代本文中 MCP 承担 init 与市场数据 fetch/ingest 写入的边界；市场数据写方统一为 CLI，MCP 仅保留市场查询、资讯/业务产物指定写入和无 PG 写入的透传能力。
2026-12-15 修订：ADR 0022 进一步确定 RC 后的 CLI/core/MCP 三包与独立测试边界；本文保留能力面和 skill 指标管道语义，不把旧单包实现当作目标结构。
2026-12-16 时点说明（#238/#239）：当前运行态 MCP 为 13 工具，已退出四个市场写工具，市场采集与派生只经 CLI（27 命令，含 `sw-dict --file PATH`/在线 `sw-dict` 与 `sw-meta`，导入写路径显式 `ensure_schema`）；MCP 的 10 个 DB 工具只读受限 `MCP_PG_DSN`（缺失返回统一配置错误，不回退 `PG_DSN`），CLI/核心默认 `PG_DSN`，stdio 启动不依赖 PG；生产角色授权未执行。

2026-12-10 修订：用户确认对外日线只提供 `stock_daily_qfq` 的纯读查询；`stock_daily_raw` 仅作内部事实，不形成 MCP 或 skill 消费契约。#220 已删除旧 `query_daily`、公共 `query_daily_raw` 和 `fetch_daily`，并退役依赖 legacy 自愈的 `live-sample`；生产导入与切读仍分别由 #218/#219 验收。

本项目沿用五个逻辑能力面词汇：init（建库初始化）、fetch/ingest（抓取并规格化落库）、proxy（基本面数据透传封装，不落库）、query（库内数据统一查询；对外日线为固定 qfq 纯读，不含缺数据自动补抓）、conclusions（分析结论读写）。init 与市场数据 fetch/ingest 由 CLI 承担；MCP 保留市场 query、proxy、conclusions 及指定的资讯读写。日线采集、追赶和修复走内部 CLI/运维入口，不经公共 MCP 日线工具。

**指标计算（MA/MACD/BOLL/RSI 等）不在 MCP 边界内**，而是留在 agent skill 侧：skill 内嵌 Python 脚本经管道组合消费 `query_daily_qfq` 等 query 工具吐出的 JSON（stdin 进 stdout 出），现算现用，结果不物化、不写回数据库。

理由：指标是库内日线数据的纯函数，物化只会引入一致性问题；数据接口的变化频率远低于指标清单，把指标放在 skill 侧让 MCP server 保持稳定，指标演进不拖累 server 发版；管道组合让 skill 不直接依赖数据库连接，任何能跑 Python 的通用 agent 环境都可用。对外只保留 qfq 还避免 raw、none、hfq 等多套价格口径经 `adj` 或隐藏转发重新进入分析链。

## Consequences

- 新增指标不需要改 MCP server，只需要改/新增 skill。
- skill 脚本的日线输入契约是纯读 `query_daily_qfq` 的输出 JSON 结构，该输出结构因此成为跨仓库的稳定契约，变更需谨慎；高精度价格字符串、来源、锚日期、pending 和混合隔离均是契约的一部分。
- `stock_daily_raw` 只供内部 qfq 追加、事件重锚、覆盖核验和生产追赶使用，不得经 skill 或公共 MCP 查询暴露。
- 调用方需保证查询的日线长度满足指标收敛要求（如 MACD 建议 ≥200 根）；查询不触发补抓，数据不足或隔离必须显式披露。
