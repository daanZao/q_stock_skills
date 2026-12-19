# ADR 0022：CLI/MCP 职责、RC 基线与结构边界

Status: Accepted
Baseline: 0.1.0rc1

## Context

CLI 与 MCP 曾同时承担 PostgreSQL 写入，且入口、核心、DDL、适配器和测试设施位于同一包，导致市场数据生产与消费缺少稳定的代码和权限边界。结构重构前还需要一个不可变、可构建、可安装和可复验的行为基线，防止包移动和测试拆分改变外部契约。

## Decision

### 1. 数据写方

- 市场数据只由 CLI 写入：个股、板块和指数日线、市场快照、涨跌停、强势股、龙虎榜、股票清单、行业参考与估值、派生结果及采集台账。
- MCP 对市场数据只有查询和内存计算能力，不执行 INSERT、UPDATE、DELETE 或 DDL。
- `mx_search` 可以写 `news_items`，`save_conclusion` 可以写 `conclusions`，两者均可查询。
- `get_fundamentals`、`mx_query`、`baostock_lock` 保持无 PostgreSQL 写入语义；本地租约和配额文件不属于数据库写入。
- skill 的数据补采通过 CLI 完成，再通过 MCP 读取；历史禁采集和盘中禁写规则保持。

### 2. MCP 工具面

MCP 固定为 13 个工具：

- 市场查询：`query_daily_qfq`、`query_index_daily`、`query_sw_board_daily`、`query_snapshot`、`query_board_data`、`query_collection_log`。
- 资讯与业务产物：`mx_search`、`query_news`、`save_conclusion`、`query_conclusions`。
- 无 PostgreSQL 写入：`get_fundamentals`、`mx_query`、`baostock_lock`。

`init_database`、`import_board_classification`、`import_sw_industry_meta`、`fetch_market_snapshot`、`fetch_board_snapshot` 不属于 MCP 工具面。相应核心能力由固定 CLI 入口承接。

### 3. 数据库权限

- CLI 使用写账号 `PG_DSN`；MCP 的 10 个数据库工具只使用受限 `MCP_PG_DSN`，不回退到 `PG_DSN`。
- 缺失 MCP DSN 时，需要数据库的工具返回统一配置错误；stdio server 启动不依赖数据库可达。
- 受限角色可以读取必要表，仅允许对 news_items、conclusions 执行 SELECT/INSERT/UPDATE，禁止 DDL、DELETE 和其他表写入。
- 角色创建、授权和回滚使用可重复 SQL 工件及操作手册；生产授权由操作者独立执行，测试库结果不代表生产已授权。

### 4. Schema 初始化与迁移

- 空库 schema SQL 是现役 DDL 的生成型安装快照，只在已创建的空数据库中执行一次，创建现役表、序列、约束和索引。
- 快照为纯 SQL，不包含业务数据、角色、权限、owner 或本机环境参数，不支持旧库升级。
- `qstock-scheduler init` 继续提供幂等建表和轻量数据初始化；其他现役 CLI 写入口保留自身幂等 schema 保障。
- 存量库迁移只经 CLI；MCP 不提供初始化工具，也不隐式执行 `ensure_schema`。
- 包内迁移 DDL 是唯一迁移真源，空库快照不是第二套手工维护的 DDL。
- 快照与 `ensure_schema` 分别在一次性空库执行，并按 catalog 比较 22 张现役表的列、默认值、约束、索引和序列归属。DDL 变化时必须重新生成并复验。

### 5. RC 后代码结构

RC 后在同仓建立 `qstock_cli`、`qstock_core`、`qstock_mcp` 三个顶层包：

```text
qstock_cli ──┐
             ├──> qstock_core
qstock_mcp ──┘
```

- CLI 与 MCP 不互相 import，core 不依赖任一入口包。
- `core.domain` 承载业务概念、字段契约和纯业务规则；`core.read_model` 承载共享 SELECT 和只读聚合；`core.runtime` 承载租约、上游会话和连接等有状态能力；`core.utils` 只承载确定性、无副作用的技术函数。
- 不把全部共享能力统一视为无状态或幂等。
- CLI 拥有迁移 DDL、市场 upsert 和台账写入；MCP 拥有 news/conclusions 专用写入；共享读模型供双方使用。
- 基本面透传是 MCP 唯一向上游取数的能力面，其协议、承载源实现与默认链在 `core.runtime`：它不落库，但两个承载源与 CLI 采集共用可选依赖接缝，放进入口包会让一个入口连带另一入口的代码。可选依赖懒加载入口与全局 socket 超时守卫同处 core。
- 采集台账的状态词表与只读查询同处 `core.read_model.ledger`；写入在 CLI，MCP 只用同一词表校验过滤参数。
- 连接工厂 `connect(env_var=...)`/`get_dsn(env_var=...)` 的变量名由入口显式传给调用边界；MCP 在工具调用边界打开 `MCP_PG_DSN` 作用域，读模型函数内部按当前作用域取变量名，不把变量名逐层透传成参数。
- 入口包不自持契约再导出：字段元组、错误类型、代码规则、JSON 安全化等契约由消费方直接从 `core` 取，避免适配层基类长期充当第二来源。
- `qstock-mcp`、`qstock-scheduler` 和 MCP 工具契约保持外部兼容；旧 Python 内部 import 路径直接迁移，不保留转发 shim。
- schema 是空库 SQL、CLI 迁移和 MCP 读取的共同契约，变更必须同步安装快照、读模型和集成验收。

### 6. RC 后测试结构

- CLI、MCP、core、adapter 测试可以分别收集和执行，入口测试工具互不 import。
- `tests/support` 只保存中立 fake、录制响应、行构造器和 PostgreSQL 生命周期工具。
- CLI 测试只注入 `PG_DSN`，MCP 测试只注入 `MCP_PG_DSN`；MCP 查询输入由 SQL 或中立 seed 构造。
- 少量 integration 只覆盖 CLI→DB→MCP、租约互操作和 schema 共同契约。
- 使用静态 import 检查固定运行时代码与测试目录边界。
- 结构调整顺序为共享核心与混合模块拆分、顶层包迁移、测试分套、RC 锚点对照。

### 7. RC1 发布基线

- 候选版本 `0.1.0rc1` 固定候选 commit、完整依赖快照、changelog、wheel/sdist SHA256 和可追踪验收证据；该候选在 `main` 上以发布标签 `v0.1.0-alpha` 发布。
- 正式验收核心是 CLI + MCP。四个 skill 是 MCP 的集成消费与验证工具，不作为四个独立完备产品，不新增 SEPA 或 limit-up-analysis 测试套件。
- changelog 只描述当前能力和边界，不回顾开发历史。
- 带 tag 的源码树包含完整项目、skill、文档和脚本；wheel/sdist 只承担 Python CLI/MCP 安装。
- 候选提交 C 包含代码、版本、changelog 和锚点定义，在 C 上构建、验收并创建本地 annotated tag；交付记录提交 R 收录实际证据并引用 C。
- wheel 和 sdist 分别在干净环境安装，验证 console script、包资源、真实 stdio MCP 和现役 CLI。只声明实际验证的参考环境。
- 完整核心测试零失败、零 deselect；关键 PG、权限和 stdio 用例实际执行，不以 skip/xfail 代替通过。
- 三个顶层包全包 `mypy src/qstock_cli src/qstock_core src/qstock_mcp` 和 `git diff --check` 是硬门禁。
- 非重大缺陷必须显式登记 issue、影响范围和后续归属。
- 既有生产备份/隔离恢复证据可以在实现、输入工件和哈希均无漂移时复用；候选提交仍执行恢复自动化测试。
- 推送 tag、创建 GitHub Release、生产授权、生产重建和外部 client 切换均需独立确认。
- 候选验收失败后递增 RC 编号，不覆盖旧候选工件。

### 8. RC1 ADR 文档门禁

- 本门禁只适用于 `docs/adr/`。
- 现役 ADR 使用 `Status: Accepted` 和 `Baseline: 0.1.0rc1`，并直接陈述当前有效决策。
- 现役 ADR 不保留修订 ledger、编年补记、时点补丁、issue 交付流水、测试数量、提交哈希或执行证据。
- 现役 ADR 保留必要的 Context、Decision、Consequences 和值得记录的 Considered Options，以说明决策理由和取舍。
- 被整体取代的 ADR 使用 `Status: Superseded by ADR NNNN`，保留历史原文，不标 RC1 Baseline，不参与现役内容净化。
- 被局部取代的 ADR 仍为 Accepted，正文只保留当前有效部分，并指向相关现役 ADR。
- RC1 结构检查验证文件状态、Baseline、必要章节和禁止的编年栏目；人工复核验证有效决策与理由没有随清理丢失。
- ADR 修订历史由 Git 保存，不在现役正文叠加修订说明。

### 9. 跨结构回归锚点

- 锚点不依赖内部模块路径或测试节点名称。
- 固定 13 个 MCP 工具及 input schema、27 个 CLI 命令和现役表定义。
- 恢复前后比较现役表列、类型、约束和索引。
- 每张有数据且被使用的表按固定种子抽取 10–20 行，以业务键和整行哈希复核；不足 10 行全取，空表记录为空。
- 最终保留的数据库查询接口各完成一次典型调用，契约允许的空结果为正常响应。
- 备份、恢复和抽样核验上游请求数为 0。
- 空库 schema SQL 与 `ensure_schema` 的 catalog 等价结果属于 schema 锚点。

## Considered Options

- **MCP 保留市场写工具**：拒绝，公共采集与 schema 写入会削弱职责和权限边界。
- **MCP 与 CLI 共用写账号**：拒绝，运行时无法强制市场只读和指定写例外。
- **空库 SQL 同时承担旧库迁移**：拒绝，会形成第二套迁移系统；快照只负责空库 bootstrap。
- **保留旧内部 import 转发 shim**：拒绝，会隐藏包依赖并使旧路径长期存续。
- **RC 后才开始记录外部锚点**：拒绝，结构重构前必须已有可比较基线。
- **skill 作为四个独立成熟产品纳入 RC1**：不采用，RC1 正式核心为 CLI + MCP，skill 只提供集成消费证据。
- **删除全部 ADR 历史文件**：拒绝，被整体取代的 ADR 保留原文和 superseded 状态。
- **在 ADR 正文持续追加修订记录**：拒绝，现役正文只保留有效决策，历史由 Git 保存。

## Consequences

- 市场数据生产路径统一为 CLI→PostgreSQL，MCP 消费路径统一为 PostgreSQL→MCP。
- news_items 和 conclusions 是 MCP 仅有的可写业务表，新增写例外需要新的明确决策。
- 共享核心不能退化为无边界 common 包，共享契约变化必须同时验证受影响入口。
- RC 前不启动核心抽取、包移动或测试目录迁移。
- 测试库和 RC 验收通过不代表生产授权、生产重建或正式发布已经执行。
- ADR 0001、0004、0019 和 0021 继续定义各自业务语义，实现位置随结构迁移改变时决策不变。
