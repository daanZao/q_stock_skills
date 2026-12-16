# ADR 0022：CLI/MCP 职责、代码边界与 RC 后结构重构

2026-12-14，架构重构主 issue #236；取代 ADR 0001 中 MCP 承担 init 与市场数据 fetch/ingest 写入的边界，保留其 skill 侧指标计算决策。
2026-12-15 修订：经 #236 Q1–Q19 确认，增加 CLI/MCP 命名空间、共享核心、独立测试与发布候选基线；结构重构必须在 `0.1.0rc1` 验收后启动。
2026-12-15 二次修订：#235 确认退役三个一次性 qfq 顶层命令，并将 qfq `direct-export` 收窄为历史冻结链兼容；通用备份恢复后的有界追赶拆为 #250，实施顺序调整为 #235 → #250 → #221。#235 的代码删除与模块迁移随该票交付；#250 的通用恢复能力仍需独立实施。
2026-12-16 三次修订：#250 经 Q1–Q17 确认恢复后追赶契约及与 #221 的边界。#221 负责实际备份、恢复、三级恢复保真检查和生产全链路验收；#250 负责恢复成功后的轻量基线、通用有界追赶和安全 resume，其测试不执行来源备份恢复。实施顺序保持 #235 → #250 → #221。
2026-12-16 四次修订：#250 已实现通用恢复基线与有界追赶，真实 `qstock_test` 和 fake 上游覆盖完整恢复后追赶链，未执行来源备份恢复或生产操作。核心全量 958 项及新增事件幂等 CLI 1 项、indicator-tools 97 项、daily-review 16 项通过；#221 保持后续生产备份恢复与全链路验收职责。
2026-12-16 五次修订：#221 已交付 `restore-backup` / `restore-verify` 固定入口，并在生产 `qstock_prod` 到独立空库的实际备份恢复中通过 22 表定义、360 个抽样哈希和 8 个 MCP 查询，生产源库验收完成。恢复库的 #250 基线因 `688121` / `688496` 既有 partial 水位被拒绝，未放宽门禁或执行追赶；该门禁不改变恢复保真结论。最终核心全量 963 项、indicator-tools 97 项、daily-review 16 项通过；完整命令与耗时见 `docs/research/2026-12-16-restore-acceptance-221.md`。
2026-12-16 六次修订：用户明确 `qstock_prod` 为生产库，并确认 `qstock_test` 为通用测试库、`qstock_test_qfq` 为可用于测试及测试数据产生的 qfq 测试基准库（qfq 初始化基准窗口 `20120101`–`20261201`；2026-12-16 实测库内行范围 `20120104`–`20261204`）、其他 `qstock_test_*` 为可销毁专用测试库。此前其他生产库名的记录作废，根 `AGENTS.md`、`CONTEXT.md`、知识图与 #221 证据已同步。
2026-12-16 七次修订：#237 已移除 MCP 剩余两个导入工具（`import_board_classification`、`import_sw_industry_meta`）的隐式 `ensure_schema`，schema 初始化与迁移只经 CLI（轻量初始化 `qstock-scheduler init`，其他现役 CLI 固定入口保留自身幂等 schema 保障）；交付 `scripts/mcp_pg_role.sql`、`scripts/mcp_pg_role_rollback.sql`、`docs/mcp-pg-role.md` 及隔离测试。该时点运行态 MCP 仍读 `PG_DSN`、仍为 17 工具（四个市场写工具其后由 #238 退出，目标 13 工具），`MCP_PG_DSN` 随后由 #239 接入；生产角色授权未执行。
2026-12-16 八次修订：#238 已落地 #236 外部行为收口——当前 MCP 恰好 13 工具，删除 `import_board_classification`、`import_sw_industry_meta`、`fetch_market_snapshot`、`fetch_board_snapshot` 四个 MCP 包装，核心 `tools_*` 保留；CLI 共 27 个命令，新增 `sw-dict --file PATH`（与 `--url` 互斥，固定 `sw`）和 `sw-meta`，这两个 CLI 写路径及在线 `sw-dict` 均显式执行 `ensure_schema`；市场采集与派生只经 CLI，`mx_search`/`save_conclusion` 保留。三个 skill 已迁到 CLI 补采 + MCP 查询，历史模式禁采集/写 CLI、盘中禁写保持。契约快照为 `docs/contracts/qstock-external-contract.json`，生成/校验脚本为 `scripts/qstock_external_contract.py`（capture/verify），黑盒测试为 `tests/test_external_contract.py`；`tests/test_mcp_schema_boundary.py` 已改为 13 工具/schema 边界。`MCP_PG_DSN` 运行态接入归 #239（随后已实现，见九次修订），生产角色授权未执行。
2026-12-16 九次修订：#239 已实现 MCP 运行时受限配置接入——MCP 的 10 个 DB 工具只读 `MCP_PG_DSN`，缺失返回统一配置错误且不回退 `PG_DSN`，`mx_search` 在 MX 上游前预检；CLI/核心默认 `PG_DSN`，stdio 启动不依赖 PG；`restore-verify` 不自动派生 DSN，操作者分别显式提供 `PG_DSN`（CLI）与 `MCP_PG_DSN`（子 stdio MCP）。生产角色授权未执行。测试入口见 Evidence。

## Context

原架构同时允许 CLI 与 MCP 写 PostgreSQL，且两个入口及全部核心代码都位于单一 `qstock_mcp` 包。读写函数、repository、DDL、采集适配器和测试设施混排，导致市场数据生产与消费没有稳定的写方或代码边界。用户先确认 CLI 负责全部市场数据与 schema 写入，随后明确三项结构要求：

1. CLI 与 MCP 使用不同代码命名空间。
2. 项目目录和依赖方向保证入口专属修改不进入另一入口的 import 面。
3. CLI 与 MCP 测试用例及入口测试工具独立，降低测试复杂度。

用户同时要求结构重构前先完成 #206 剩余现役功能和 #236 行为收口，形成一个可用、无发布阻塞缺陷、可构建验证的 RC，作为后续回归锚点。#149 是新的 skill 侧需求，不属于当前版本承诺，不纳入本 RC。

## Decision

### 1. 写方按数据类别划分

- **市场数据只由 CLI 写入**：个股、板块和指数日线、市场快照、涨跌停、强势股、龙虎榜、股票清单、行业参考与估值、相关派生结果及采集台账。MCP 对这些数据只有查询和内存计算能力，不执行 INSERT、UPDATE、DELETE 或 DDL。
- **schema 只由 CLI 初始化与迁移**：轻量初始化固定入口为 `qstock-scheduler init`；其他现役 CLI 固定入口保留自身幂等 schema 保障；MCP 不提供初始化工具，也不隐式执行 `ensure_schema`。
- **资讯与业务产物允许 MCP 读写**：`mx_search` 可写 `news_items`，`save_conclusion` 可写 `conclusions`；两者均可查询。
- **无 PostgreSQL 写入的透传保持现状**：`get_fundamentals`、`mx_query`、`baostock_lock` 不因本决策改变。本地租约和配额文件不属于 PostgreSQL 写入。
- 技能的数据补采通过 CLI 完成，再通过 MCP 读取；历史模式禁 fetch、盘中禁写等现有规则保持。

### 2. MCP 最终工具面

目标共 13 个工具：

- 市场查询：`query_daily_qfq`、`query_index_daily`、`query_sw_board_daily`、`query_snapshot`、`query_board_data`、`query_collection_log`。
- 资讯与业务产物：`mx_search`、`query_news`、`save_conclusion`、`query_conclusions`。
- 无 PostgreSQL 写入：`get_fundamentals`、`mx_query`、`baostock_lock`。

`init_database` 已退出；`import_board_classification`、`import_sw_industry_meta`、`fetch_market_snapshot`、`fetch_board_snapshot` 已由 #238 退出 MCP，核心 `tools_*` 保留并由固定 CLI 入口承接。

当前事实（2026-12-16 #238）：MCP 恰好 13 工具，上列四个市场写工具已从 MCP 工具面删除。`import_board_classification` 经 CLI `sw-dict --file PATH` 承接（与 `--url` 互斥，固定 `sw`），`import_sw_industry_meta` 经 CLI `sw-meta` 承接，`fetch_market_snapshot`/`fetch_board_snapshot` 经 CLI `snapshot`/`close`/`limitpool`/`sw-boards` 承接。CLI 当前共 27 个命令；`sw-dict`（本地文件或在线）与 `sw-meta` 写路径显式执行 `ensure_schema`。市场采集与派生只经 CLI；三个 skill 已迁到 CLI 补采 + MCP 查询，历史禁采集/写 CLI、盘中禁写保持。

### 3. 代码与数据库权限双重约束

- CLI 使用写账号 `PG_DSN`；MCP 必须显式配置受限账号 `MCP_PG_DSN`，不回退到 `PG_DSN`。缺失时，需要数据库的 MCP 工具返回明确配置错误；stdio server 启动本身不依赖数据库可达。
- 受限角色允许读取所需表，仅允许对 `news_items`、`conclusions` 执行 `SELECT/INSERT/UPDATE`，禁止 DDL、DELETE 和其他表写入。
- 角色创建、授权与回滚使用可重复 SQL 工件和操作手册，由用户在生产执行；实现 agent 只在隔离测试库验证。

当前状态（2026-12-16 #239）：`scripts/mcp_pg_role.sql`、回滚工件、`docs/mcp-pg-role.md` 与隔离库权限测试已交付；运行时代码已按本决策接入：MCP 10 个 DB 工具只读 `MCP_PG_DSN`（缺失统一配置错误、不回退 `PG_DSN`），CLI/核心默认 `PG_DSN`。生产角色创建、授权、密码设置与生产 `MCP_PG_DSN` 切换未执行，测试库结果不代表生产已授权。

### 4. 同仓三包与共享核心分层

RC 后建立 `qstock_cli`、`qstock_core`、`qstock_mcp` 三个顶层包，保持同仓和同一发行体系，不拆独立仓库。

```text
qstock_cli ──┐
             ├──> qstock_core
qstock_mcp ──┘
```

- CLI 与 MCP 不互相 import，core 不依赖任一入口包。入口专属修改不得进入另一入口的 import 面。
- `core.domain` 承载业务概念、字段契约和纯业务规则；`core.read_model` 承载双方共享的 SELECT 与只读聚合；`core.runtime` 承载租约、上游会话和连接等有状态能力；`core.utils` 只承载确定性、无副作用的技术函数。
- 不将“无状态、幂等”统一套用到全部共享核心。只读查询要求无写入副作用，runtime 要求状态与生命周期显式，utils 要求确定性。
- CLI 拥有 DDL、schema 迁移、市场 upsert 和台账写入；MCP 拥有 news/conclusions 专用写入。共享读模型供 MCP 查询及 CLI 验收、对拍使用。
- baostock 租约/会话和基本面专用上游能力归 runtime；CLI 市场行情适配器归 CLI，MCP 只保留协议薄包装。
- `qstock-mcp`、`qstock-scheduler` 命令和 MCP 工具契约在 RC 基线（#238 收敛后的 13 工具与 CLI 27 命令快照）上保持外部兼容；旧 Python 内部 import 路径直接迁移，不保留转发 shim。
- schema 是 CLI 写、MCP 读的共同契约。表结构变更必须同步 core 读模型和跨入口集成验收，不能当作 CLI 私有修改。

### 5. 测试独立与少量跨入口集成

- CLI、MCP、core、adapter 测试分目录并可分别收集和执行；入口 runner、fixture 和断言工具互不 import。
- `tests/support` 只保留中立 fake 适配器、录制响应、行构造器和 PostgreSQL 生命周期工具；消除测试文件互相 import 与隐式 `sys.path` 依赖。
- CLI 测试只注入 `PG_DSN`，MCP 测试只注入 `MCP_PG_DSN`。MCP 查询输入由 SQL 或中立 seed 构造，不调用 CLI 采集；CLI 测试不启动 MCP 验证自身。
- 少量 `tests/integration` 只覆盖 CLI→DB→MCP、租约互操作和 schema 共同契约，不进入任一入口的独立套件。
- 用静态 import 检查固定运行时代码与测试目录边界。

当前状态（2026-12-16 #239）：MCP 运行态已由 `MCP_PG_DSN` 作用域接入受限账号配置，并新增 `tests/test_mcp_dsn.py` 覆盖 MCP 侧 DSN 解析与不回退；项目既有核心测试仍通过 `PG_DSN` 测试库 fixture 连接，上述 CLI/MCP 测试独立注入与三包目录拆分仍属 RC 后重构范围。

### 6. RC 是结构重构的硬前置

`0.1.0rc1` 是发布候选基线，不等同于正式发布或生产操作。它固定 commit、依赖清单、发布说明、wheel/sdist SHA256 和可追踪测试证据。门禁全部通过后可创建本地 annotated tag；推送 tag、GitHub Release 和生产执行另行确认。候选验收失败后递增 RC 编号，不覆盖旧候选工件。

RC 前必须完成：

1. #232 的缺陷、派生溯源和验收记录收口。
2. #234 旧 B0/hfq/state 实现与 active schema 退出。
3. #235 一次性 qfq 迁移工具退出。
4. #250 通用备份恢复后的有界追赶与基线门禁。
5. #221 简化的备份/恢复一致性工件。
6. #237 模型、ADR 和权限工件（2026-12-16 已交付），#238 的 13 工具与技能迁移（2026-12-16 已交付），#239 的受限账号运行态接入与隔离库行为验收（2026-12-16 已交付；生产授权与生产切换未执行）。
7. #240 的 RC 构建、完整测试与锚点固化。

完整核心测试零失败、零 deselect；关键 PG、权限和 stdio 用例实际执行，不以 skip/xfail 代替通过。非重大缺陷必须显式登记 issue、影响范围和后续归属。

### 7. 回归锚点保持简单且跨结构稳定

RC 锚点不依赖旧内部模块路径或测试节点名称，由工具/命令清单和以下机械核验组成：

- 备份/恢复命令正常完成，数据库不报错。
- 恢复前后现役表的列、类型、约束和索引定义一致。
- 每张有数据且被使用的表按固定种子抽取 10–20 行，备份前记录业务键与整行哈希，恢复后按相同业务键复核；不足 10 行全取，空表记录为空。
- 最终保留的数据库查询接口各完成一次典型调用，不返回错误；符合契约的空结果属于正常响应。
- 数据库备份/恢复与抽样核验上游请求数为 0。

后续生产重建以既有备份/恢复为输入，不重新全量抓取。`qstock_prod` 是生产库，既有工件继续按执行时点作为证据；实际生产重建、旧库退役和外部 client 切换仍独立批准。

#250 与 #221 共用恢复后的交接工件，但职责不同：#250 提供轻量恢复基线格式、只读生成与复验、有界追赶和 resume；#221 在实际备份恢复后提供三级恢复保真检查报告，并调用同一基线能力完成生产全链路验收。#250 的自动化验收在 `qstock_test` 直接构造恢复后状态，不执行来源备份恢复，也不以 fake 结果替代 #221 的实际恢复证据。

### 8. 实施顺序

1. #232 → #234 → #235 → #250 → #221：完成 #206 剩余现役范围与通用恢复追赶；#149 不纳入。
2. #237 → #238 → #239：完成 #236 外部行为与权限收口。
3. #240：建立并验收 `0.1.0rc1`，阻塞全部结构重构。
4. #241：拆共享核心与混合模块。
5. #242：完成三个顶层包物理迁移。
6. #243：拆独立测试与测试工具。
7. #244：对照 RC 锚点并完成全量验收。

日期窗口完备度门禁、#149、#168、#228 和独立发行版拆分不在本决策范围内。

## Consequences

- 市场数据生产路径统一为 CLI→PostgreSQL，MCP 消费路径统一为 PostgreSQL→MCP；代码依赖方向和数据库权限共同约束该边界。
- 共享核心允许稳定复用，但不能成为新的混合 `common` 包；共享契约变化必须同时运行受影响方与 integration 验收。
- `news_items` 与 `conclusions` 是 MCP 仅有的可写业务表，新增可写表需要新的明确决策。
- RC 之前只做现役行为、缺陷和权限收口；核心抽取、包移动和测试目录迁移不得提前启动。
- 现有生产角色不会因代码交付自动改变；测试库和 RC 通过不代表生产授权、重建或正式发布已执行。
- ADR 0003 的通用结论表、ADR 0004 的轻量初始化、ADR 0005 的妙想接入和 ADR 0019 的租约语义继续有效；实现位置随三包迁移，业务语义不变。

## Evidence

- 用户在 2026-12-14 的 Q1–Q9 确认数据写方、13 工具和独立受限账号。
- 用户在 2026-12-15 的 #236 Q1–Q19 确认同仓三包、共享核心分层、旧 import 退出、独立测试、RC 范围与简化回归锚点。
- #233 / #205 已关闭；提交 `51d491c` 完成日常 raw/qfq 管线迁移及 MCP init 退出。
- 2026-12-15 #235 讨论确认三个一次性顶层命令退出及历史交付兼容边界；[#250](https://github.com/daanZao/q_stock_skills/issues/250) 承接通用备份恢复后追赶并阻塞 #221。
- 2026-12-16 #250 Q1–Q17 讨论确认：#221 负责实际备份、恢复、三级恢复保真检查和生产全链路；#250 负责恢复成功后的轻量基线、通用有界追赶与 resume，测试直接构造恢复后状态，不执行来源备份恢复。
- 2026-12-16 #250 实现复核：双轴评审发现的窗口、resume、来源哈希、文档与 CLI 覆盖问题均修复并复核关闭。核心全量 958 passed，事件幂等新增 CLI 1 passed，indicator-tools 97 passed，daily-review 16 passed；实际生产操作未执行。
- 2026-12-16 #221 恢复保真实测：`restore-backup` / `restore-verify` 对生产 `qstock_prod` 完成真实备份、空库恢复、22 表结构与 360 行抽样对账及 8 个 MCP 查询，证据哈希见 `docs/research/2026-12-16-restore-acceptance-221.md`。
- 2026-12-16 #237 交付：`tools_init.py` 两个 MCP 导入工具移除隐式 `ensure_schema`，CLI `init_database` 保留；新增 `scripts/mcp_pg_role.sql`、`scripts/mcp_pg_role_rollback.sql`、`docs/mcp-pg-role.md`、隔离库权限测试 `tests/test_mcp_pg_role.py` 与 schema 边界测试 `tests/test_mcp_schema_boundary.py`；该时点仍为 17 工具，生产授权未执行。
- 2026-12-16 #238 交付：MCP 工具面收敛为 13 工具（四个市场写包装删除，核心 `tools_*` 保留），CLI 为 27 个命令，新增 `sw-dict --file PATH` 与 `sw-meta` 及其写路径显式 `ensure_schema`。真实 stdio 与 CLI `--help` 契约快照入库 `docs/contracts/qstock-external-contract.json`；`scripts/qstock_external_contract.py capture/verify` 提供确定性捕获与严格 diff；黑盒测试 `tests/test_external_contract.py` 校验快照自洽、捕获字节一致及 MCP 工具名/`inputSchema`/CLI 命令漂移；`tests/test_mcp_schema_boundary.py` 改为 13 工具面与 schema 边界，`tests/test_sw_import_cli.py` 覆盖 CLI 导入切片。最终核心全量 1004 项、indicator-tools 与 daily-review 共 113 项通过，无 skip；真实 `qstock_test` 上 `sw-dict --file` / `sw-meta` 分别写入 12,929 / 796 行，真实 stdio 复核 13 工具并经 `query_collection_log` 读回两路 ok 台账，上游请求 0。未执行生产操作；该时点 `MCP_PG_DSN` 运行态接入归 #239（其后已实现）。
- 2026-12-16 #239 实现：MCP 侧 `server.py` 通过 `_run_db_tool` 在 `MCP_PG_DSN` 作用域预检 DSN，覆盖 10 个 DB 工具；缺失时返回统一配置错误（`status:"error"` + tool/params/error），不回退 `PG_DSN`；`mx_search` 在 MX 上游前预检；`db.py` 以 ContextVar 决定环境变量名，CLI/核心默认仍为 `PG_DSN`，stdio 启动不依赖 PG；`restore-verify` 不自动派生连接串，操作者须分别显式提供 `PG_DSN`（CLI）与 `MCP_PG_DSN`（子 stdio MCP）。随机隔离库真实受限角色完成 CLI→DB→MCP 与 13 工具真实 stdio 调用，权限与反向越权矩阵通过；核心全量 1026 项、indicator-tools 97 项、daily-review 16 项通过且无 skip，相关模块 mypy 与 `git diff --check` 通过。完整命令、成功/预期错误路径边界见 `docs/research/2026-12-16-mcp-restricted-account-239.md`；生产角色授权与生产 `MCP_PG_DSN` 切换未执行。
- 2026-12-15 时点代码耦合事实：`pyproject.toml` 的两个入口同属 `qstock_mcp`；MCP 入口静态可达约 51 个模块，其中约 45 个同时被 CLI 使用，读写混合模块需要拆分而非只移动入口。
- 2026-12-15 时点测试事实：85 个测试文件平铺，存在测试文件互相 import 和入口混合用例；2026-12-15 本地核心运行收集 1100 项，413 passed、687 skipped，跳过原因是 PostgreSQL 不可达，不能作为 RC 完整证据。
