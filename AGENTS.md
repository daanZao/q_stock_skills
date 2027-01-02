# q_stock_skills

证券数据 MCP 服务 + agent skill 家族。代码现有四个顶层包：`src/qstock_mcp` 是 stdio MCP server（`server.py` 只做薄包装，逻辑在 `tools_*` 核心层与共享只读模型；MCP 实例显式租约入口 `baostock_lock` 见 ADR 0019），`src/qstock_cli` 是市场数据与 schema 的全部写入侧（console script `qstock-scheduler`），`src/qstock_core` 是 CLI/MCP 共享的 domain/read_model/runtime/utils；`src/qstock_factor` 是独立因子域第四包（Spec #459，零 PG/零上游/不 import 入口包；T1 骨架/契约、T2 因子计算核心与 T3 不可变因子值库已落地，`qstock-factor` script 已注册（当前仅 `materialize` 与基础 `inspect`，`research`/`apply` 由后续 task 交付））。依赖方向只有 CLI→core、MCP→core；`qstock_factor` 与入口互不依赖；四包静态门禁见 `tests/infra/test_core_import_boundaries.py`。数据落 PostgreSQL 独立库，`skills/` 下是交付给外部 agent 的 skill（indicator-tools / sepa / daily-review / limit-up-analysis）。

## Commands

- 全量测试：`.venv/bin/pytest tests/`（fake 适配器 + 真实 PG 测试库，PG 不可达自动 skip）
- 单套件：`.venv/bin/pytest tests/{cli,mcp,core,adapters,integration,infra}`（#243：`tests/cli` 只注入 `PG_DSN`，`tests/mcp` 只注入 `MCP_PG_DSN`；`tests/support` 放共享 fake/行构造器/录制响应/PG 生命周期且不被收集；跨入口 import 只许在 `tests/integration`；门禁 `tests/infra/test_test_suites.py`）
- 外部契约校验：`.venv/bin/pytest tests/integration/test_external_contract.py`（快照 `docs/contracts/qstock-external-contract.json`；脚本 `scripts/qstock_external_contract.py capture/verify`）
- indicator-tools 脚本测试：`.venv/bin/pytest skills/indicator-tools/tests/`

## 数据源与性能纪律

- 方案设计必须评估数据源的可用性与持续服务能力，明确请求节奏、最短请求间隔、上游可承载 TPS、并发支持及上限。已有实测的指标用实测值；缺失项标为“待验证”，默认先采用串行、低频的保守参数，经限定样本验证后再放量。用户明确接受未验证参数并决定直接启用时，可以跳过分级放量，但必须在 issue/ADR 记录该决策，保持串行、连续失败熔断和最小真实探针，且不得写成已验证结论。
- 实测记录须注明日期、接口、样本范围、请求条件与成败。单次或单轮结果只代表当次样本，不据此推断长期可用性或全市场性能。
- 开发时在对应数据源客户端或限流参数旁，以注释记录已验证的请求节奏、最短间隔、TPS/并发上限及验证日期、条件；实现参数须与实测结论或明确记录的用户决策一致，未验证指标不得写成已验证结论。
- **baostock 实例租约**：CLI 数据命令首次实际抓取时自动 acquire，整个命令复用并 finally release；MCP 由 agent 获得用户确认后显式 acquire、持有实例显式 release。锁归属 `entry + PID + instance_id`，同入口其他进程也不能共享；锁冲突返回 `baostock_locked`，不重试、不静默换源。正常 release 只允许持有实例；确认持有进程终止后才可 `release --force`，不自动判定 stale。一个租约内复用单会话，禁止每请求 login/logout；单请求 60s 超时；`10001001` 重登一次重试同一请求；`10001011` 致命零重试。
- **baostock 日预算**：按协议动作（login/logout/query/page）计入本地自然日额度，45,000 警告、50,000 停止；大回填不得与 morning/close/daily 并发；官方 5 万/日 + 禁止并发规则见 ADR 0019 与研究文档，登录/登出是否计入额度是保守假设（待官方确认）。
- **baostock 协议节流与熔断（#225）**：正常 login/query/page/logout 由 `BaostockApi` 统一执行 `ThrottlePolicy`，默认随机 50–888ms，`min_ms=max_ms=1500` 表示旧固定策略；异常重试仍固定 1.5 秒。连续 3 个逻辑查询连接失败即停止本轮，收到响应重置，人工 resume 重置。新默认值长期安全性保持“待验证”；当前 #211 resume 必须显式 `--migrate-throttle`。
- **MCP 描述必须声明租约机制**：`baostock_lock` 与所有 baostock 数据工具的 description、server instructions、相关 skill 文档必须写明“无锁先询问用户、确认后 acquire、无实例租约返回 `baostock_locked`、持有实例显式 release”；实现与描述在同一提交更新，不得先声明不存在的工具。

## 数据契约

- 库内金额列统一为万元，成交量统一为股；baostock amount 在适配层由元除以 10000。新前复权模型只以 `foreAdjustFactor` 为段乘数，`backAdjustFactor` / `adjustFacto(r)` 不参与前复权派生或 pending 门禁（ADR 0021）。

## 数据库纪律

本项目必然涉及存量数据处理与历史回补。所有对 PG 业务库的写入都走**可重复、可还原的工件**，不徒手改库：

- **小变更** → 交付数据库变更脚本 + 操作手册（适用场景、执行命令、回滚方法）
- **大变更 / 批量回补** → 交付固定 CLI 入口 + 操作手册（同上）
- **测试触库** → 单次处理不超过 100 行；动手前先备好数据还原脚本，结束即还原，不留永久改动

**数据库角色与生命周期**：

- **`qstock_prod` = 生产库**：业务数据只经上述可重复、可还原的工件写入；测试与专用验收库不得冒充生产验收。
- **`qstock_test` = 通用测试库**：pytest 经维护库 `postgres` 自动创建，每个测试前清空表数据并保留预建 schema（夹具 `tests/conftest.py`、生命周期与 DSN 在 `tests/support/pg.py`，可用 `QSTOCK_TEST_PG_DSN` / `QSTOCK_TEST_MAINT_DSN` 覆盖）；CLI 工具与脚本的手工验证也使用它。
- **`qstock_test_qfq` = qfq 测试基准库**：qfq 初始化基准窗口为 `20120101`–`20261201`，可用于测试及测试数据产生；2026-12-16 实测库内行范围为 `20120104`–`20261204`，变更仍走固定 CLI 和可复验工件，不随专用测试库销毁。
- **其他 `qstock_test_*` = 专用测试库**：服务单次或单项验收，使用后可以销毁，不作为共享测试基准。
- **spec 开发期的测试库（`qstock_test_{specId}` / `qstock_test_{specId}_{taskId}`）**：整张 spec 走两级——task 级隔离、spec 级收口；`{specId}` / `{taskId}` 取对应 GitHub issue 号（先例 `qstock_test_309`、`qstock_test_309_330`）。
  - **task 级**：每张 task 票的测试用自己专属的 `qstock_test_{specId}_{taskId}`（`QSTOCK_TEST_PG_DSN` 指向它，pytest 经维护库按需建库）。并行实现时为每张票另建维护库 `qstock_maint_{specId}_{taskId}` 并交给 `QSTOCK_TEST_MAINT_DSN`——runner 的咨询锁按维护库独占，共用一个维护库的并发 pytest 会互相阻塞。这两个库与 `qstock_test` 同级，同享上面的豁免。
  - **spec 级**：spec 分支的全部 task 合并完后，最终集成测试在 `qstock_test_{specId}` 上跑（`QSTOCK_TEST_PG_DSN=postgresql://localhost/qstock_test_{specId}`，维护库用默认 `postgres`）；全绿即该 spec 的验收证据，验收数据统一留在 `qstock_test_{specId}` 供查看与复验。
  - **收口**：最终集成测试通过后，删除全部 `qstock_test_{specId}_{taskId}` 与配套 `qstock_maint_{specId}_{taskId}`；完成判据 = `SELECT datname FROM pg_database WHERE datname LIKE 'qstock%_{specId}_%'` 返回空。`qstock_test_{specId}` 保留，不需要时经用户确认后一并删除。

```bash
PG_DSN=postgresql://localhost/qstock_test qstock-scheduler daily --codes 600519 --date 20261020
```

对 `qstock_test` 的操作豁免上面的 ≤100 行/还原纪律——该库与业务库隔离，可随时 drop 重建（pytest 会重新供给）。业务库与 `qstock_test_qfq` 纪律不变。

## 文档分工

- **结构与入口：`docs/knowledge-graph.md`** — 项目全图；"想改 X 先看哪里"覆盖改 schema / 加数据源 / 加指标 / 加 MCP 工具 / 改 fallback 等分支。改代码前先读。
- **数据表语义：`docs/database-dictionary.md`** — 表含义、业务键与日期轴、真实来源/写方/读方、字段原子性、获取与重算边界；改表或新增消费路径时同步。
- **词汇：`CONTEXT.md`** — 领域术语的唯一权威（CLI 写库 / MCP 消费、轻量初始化/全量回溯、skill 家族等）。命名时用这里的词，不用 `_Avoid_` 列出的同义词。
- **决策原因：`docs/adr/0001-0022`** — "为什么"只在 ADR；输出与 ADR 冲突时显式指出。

## 协作

### 任务流

按 **领域模型 → 任务拆分 → 前序关闭重检 → 实施启动 → 生产执行** 推进；当前一步未完成时，不进入下一步。

1. **领域模型**：先区分原始事实、派生结果及其输入，标明每个分类在何种完整性条件下才可证明；涉及术语时同步 `CONTEXT.md`，关键边界写入 spec/ADR。分类依赖完整集合才能成立时，把它放在完整集合建立之后处理。
2. **任务拆分**：按事实产物与变换阶段拆票，每票写明输入产物、输出产物、非目标、阻塞关系和完成证据。两个任务若输入、上游调用和输出相同，仅按管线内部的派生标签区分，应合并或重新拆分；blocking 边必须反映实际的信息可得性。
3. **前序关闭重检**：关闭任务时记录实际交付与原范围的差异，并逐个决定受影响下游票的归属：保留、收窄、合并或关闭；同步正文、阻塞关系和验收条件。结论被一手证据推翻时走下面的「Spec 纠偏」。
4. **实施启动**：动手前写清前序实际交付、本票唯一增量、复用产物、非目标和验收证据。唯一增量为空，或 issue 与 spec/前序交付不一致时，先调整任务，不进入实现；Spec 评审同时检查任务是否仍然有效。
5. **生产执行**：代码完成不等于可以执行生产迁移。运行前记录目标库、窗口、当前最大日期、预计断点命中数、上游请求数、写入表、耗时上限及备份/恢复方式；预检不符时停止。纯本地审计的上游请求数必须为 0，断点不全时不得转为重新采集。代码完成、数据处理完成、硬验收通过与切读分别验收和记录。

### 评审与验证

- **自上而下**：按 spec → task → 验收条件映射代码与测试；沿调用链检查入口、共享模块、错误契约和文档，确认遗漏、影响面与范围。
- **自下而上**：从 diff 的关键函数及状态、异常、重试、资源生命周期向上验证 task/spec；主动寻找反例，测试通过不替代代码审查。
- **测试按内容复用**：同一内容已通过的回归直接引用，提交或评审本身不触发重跑；改动后先跑受影响测试，仅共享面或高风险改动需要全量。超时/中断不算通过。

### Spec 纠偏（结论被一手证据推翻）

按以下顺序处理；完成标准是所有受影响内容都有新归属或可见阻断，而不是只改主 spec：

1. **止损与定界**：暂停受影响实施；写清被推翻的命题、直接证据和样本边界，区分“已证实 / 已推翻 / 待验证”。旧实测数据不因解释错误而自动失效。
2. **建影响图**：从主 spec 追溯 map、研究、决策、下游 task，以及代码、DDL、迁移、验收和回滚。独立 bug 与不依赖旧结论的现役任务保留，不随父 map 一并废弃。
3. **隔离旧结论**：整体失效的报告在标题和正文标 `【已作废】`，issue 标 `【废弃的】` 并链接新入口；保留原文、评论和原始响应/缓存供审计，只禁止继续引用其结论。
4. **重做一手研究**：沿用旧研究的问题和证据定位，重新依据官方文档、当前源码和原始响应推导；新报告注明证据条件与待验证项，不继承旧报告结论。
5. **重锚 spec**：已有主 spec 直接修订；独立能力域新建 `Spec（待核实）`。每份研究关联一个主 spec；事实由 agent 查证，未拍板的选择写成实施阻断项，不静默选边。
6. **同步下游**：更新受影响 task 的公式、字段、迁移与验收；未决 spec 保持 `needs-triage`，并给下游加 `Blocked by`。涉及术语、决策原因或项目入口时同步 `CONTEXT.md`、ADR、`docs/knowledge-graph.md`。
7. **核验闭环**：全库搜索旧公式、字段映射、迁移口径和 issue 链接；逐字核对线上 issue 正文并检查本地 diff/status。代码受影响时跑覆盖该行为的测试；交付说明列出已纠正内容与剩余阻断。

### Issue tracker

智能体必须先关联一个 GitHub Issue 任务，再修改代码；没有任务时先创建 Issue，再进入实现。Issues are tracked in GitHub Issues for this repo (via the `gh` CLI). See `docs/agents/issue-tracker.md`.

- **分支：spec → task 两级**（独立 issue 走一级）：
  - 独立 issue 从最新 `main` 切 `<type>/<issue-id>-<slug>`，完成后 PR 回 `main`。
  - spec 与其 task 先从 `main` 切 **spec 分支** `spec/<spec-issue-id>-<slug>`；每张 task 从该 spec 分支切 `<type>/<task-issue-id>-<slug>`。
  - task 完成后直接把 task 分支 merge 回 spec 分支（`main` 只接 spec 完成的 PR）。
  - spec 的全部 task 关闭后，spec 分支一次 PR 回 `main`，正文列已关闭 task 与验收证据；spec 分支存活期间把 `main` 合回它。
  - 测试库：每张 task 用自己的 `qstock_test_{specId}_{taskId}` 隔离，PR 前在 `qstock_test_{specId}` 跑最终集成测试、通过后删 task 级库（规则见「数据库纪律」）。
  - `<type>` 取 `feat` / `fix` / `docs` / `refactor` / `test` / `chore`（先例 `feat/241-core-split`、`spec/158_new-price-adj`、`docs/release-tags`）。
- **派发 agent/bot**：以 GitHub Issue 为唯一规格指南（接收方自行 `gh issue view` 读本票及其父/同级票与评论）；交接文案只写目标 issue ID/链接和 git commit SHA（基线或蓝本），仅补充 issue 未记录的现场事实（如共享工作区当前分支/占用），本票、父票与同级票已写明的需求、验收与规则由接收方到 issue 自取，不在文案中复述。
- **完成评论**：Issue 开发提交代码后、关闭或交付前，必须在该 Issue 发布完成摘要，列明提交哈希、实际交付与范围差异、验证命令及结果、未执行项与剩余阻断，并链接证据；评论发布后才算完成交付。

### Triage labels

Default label vocabulary: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `CONTEXT.md` at the repo root plus `docs/adr/`; project map for fast onboarding at `docs/knowledge-graph.md`. See `docs/agents/domain.md`.
