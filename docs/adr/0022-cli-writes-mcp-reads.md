# ADR 0022：CLI 负责市场数据写库，MCP 负责消费与专用业务写入

2026-12-14，架构重构主 issue #236；子票 #237/#238/#239。取代 ADR 0001 中 MCP 承担 init 与市场数据 fetch/ingest 写入的边界，保留其 skill 侧指标计算决策。

## Context

原架构同时允许 CLI 与 MCP 写 PostgreSQL。MCP 可以初始化 schema、采集市场数据、导入行业字典、保存资讯和结论，导致市场数据生产与消费没有稳定的写方边界。用户在 #233 验收中先明确个股 raw 不得进入 MCP，随后确认整个项目的职责划分：

1. CLI 从远端数据源采集并写入数据库。
2. MCP 从数据库读取并供 agent 消费。
3. 妙想资讯与 agent 业务产物是独立的专用例外。

#233 已完成日常 raw/qfq 管线迁移，并将轻量初始化从 MCP `init_database` 迁至 `qstock-scheduler init`（提交 `51d491c`）。

## Decision

### 1. 写方按数据类别划分

- **市场数据只由 CLI 写入**：个股、板块和指数日线、市场快照、涨跌停、强势股、龙虎榜、股票清单、行业参考与估值、相关派生结果及采集台账。MCP 对这些数据只有查询和内存计算能力，不执行 INSERT、UPDATE、DELETE 或 DDL。
- **schema 只由 CLI 初始化与迁移**：固定入口为 `qstock-scheduler init`；MCP 不提供初始化工具，也不隐式执行 `ensure_schema`。
- **资讯与业务产物允许 MCP 读写**：`mx_search` 可写 `news_items`，`save_conclusion` 可写 `conclusions`；两者均可查询。
- **无 PostgreSQL 写入的透传保持现状**：`get_fundamentals`、`mx_query`、`baostock_lock` 不因本决策改变。本地租约和配额文件不属于 PostgreSQL 写入。
- 技能的当前数据补采通过 CLI 完成，再通过 MCP 读取；历史模式禁 fetch、盘中禁写等现有规则保持。

### 2. MCP 最终工具面

目标共 13 个工具：

- 市场查询：`query_daily_qfq`、`query_index_daily`、`query_sw_board_daily`、`query_snapshot`、`query_board_data`、`query_collection_log`。
- 资讯与业务产物：`mx_search`、`query_news`、`save_conclusion`、`query_conclusions`。
- 无 PostgreSQL 写入：`get_fundamentals`、`mx_query`、`baostock_lock`。

`init_database`、`import_board_classification`、`import_sw_industry_meta`、`fetch_market_snapshot`、`fetch_board_snapshot` 退出 MCP，既有写入能力由固定 CLI 入口承接。

### 3. 代码与数据库权限双重约束

- CLI 使用写账号 `PG_DSN`；MCP 必须显式配置受限账号 `MCP_PG_DSN`，不回退到 `PG_DSN`。缺失时，需要数据库的 MCP 工具返回明确配置错误；stdio server 启动本身不依赖数据库可达。
- 受限角色允许读取所需表，仅允许对 `news_items`、`conclusions` 执行 `SELECT/INSERT/UPDATE`，禁止 DDL、DELETE 和其他表写入。
- 角色创建、授权与回滚使用可重复 SQL 工件和操作手册，由用户在生产执行；实现 agent 只在隔离测试库验证。

### 4. 实施顺序

1. #237：领域模型、ADR、CLI 初始化与权限工件。
2. #238：退出剩余 MCP 市场写入口并迁移技能到 CLI。
3. #239：受限账号接入与端到端验收。

日期窗口完备度门禁只是候选构思，不在本决策及其子票范围内。

## Consequences

- 市场数据的生产路径统一为 CLI → PostgreSQL，MCP 消费路径统一为 PostgreSQL → MCP；新数据源、派生结果和写方文档都必须遵守该方向。
- `news_items` 与 `conclusions` 是 MCP 仅有的可写业务表，新增可写表需要新的明确决策。
- ADR 0003 的通用结论表与 ADR 0005 的妙想资讯落库继续有效；ADR 0004 的轻量初始化改由 CLI 承担；ADR 0019 的 MCP 租约只适用于仍需上游会话的透传工具。
- 移除 MCP 市场写工具是显式契约变更，调用方必须迁移到 CLI；不保留隐藏转发或写库兼容入口。
- 现有生产角色不会在代码交付时自动改变。权限创建、授权、回滚和生产验收分别记录，测试库通过不代表生产已执行。

## Evidence

- 用户在 2026-12-14 的 Q1–Q9 架构确认：市场数据只读、资讯/结论可写、禁止 DDL、CLI 初始化、独立受限账号及顺序拆分。
- #233 / #205 已关闭；提交 `51d491c`。
- #233 验证：受影响回归 141 项、完整核心套件 1098 项、indicator-tools 97 项、daily-review 16 项通过；真实 stdio MCP 为 17 个工具且不存在 `init_database` 或 raw/hfq/legacy 日线入口。
