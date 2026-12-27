# ADR 0040：因子域独立第四包 `qstock_factor`、独立入口 `qstock-factor` 与 PG/MCP 零写边界

> 草案文件（#409 同步工件草案）。终审通过后目标路径 `docs/adr/0040-factor-domain-fourth-package-and-boundary.md`，并随实施票更新本状态。

Status: Proposed
Baseline: 0.1.0rc1
Map: #394
Draft-task: #409
Sources: #406 Resolution §一、§三、§七；ADR 0022；#454 原型实证

## Context

ADR 0022 确立了「CLI 写市场数据 / MCP 消费市场数据」的边界，但多因子体系的三层负载与该边界中的两类职责都不同：它是以本地冻结 Parquet 输入快照为唯一输入、计算密集、产物为大体积 Parquet/报告/账本文件的派生工作流，既不是从证券上游采集并写入 PostgreSQL，也不是供 agent 在线查询的轻量 MCP 工具。

若在 `qstock-scheduler` 下挂四个新子命令，会把重型研究依赖（numpy/polars/pyarrow/scipy/plotly）与 45k 日预算/租约/DDL 纪律耦合进采集 CLI；若经 MCP 或 `conclusions` 交换因子与组合结果，则会把大矩阵计算引入受限只读进程。`#406` 用户已拍板因子体系作为独立「因子域」组织，#454 早期原型实测验证了「不可变输入快照 → 本地 Parquet 因子值库 → 研究/信号」闭环在零上游、零 PG 写下可运行（154 因子 × 5 年物化 53.2s，幂等命中秒回）。

此外，仓库 `origin/main`（`a42eacf` 时点）的 `docs/contracts/qstock-external-contract.json` 现役基线已为 **39 个 CLI 命令 / 21 个 MCP 工具**（#406 评论中写的 35/14 是 2026-12-26 时点快照，不是当前 main 数字）。

## Decision

1. **第四顶层包与独立入口**：代码宿主仍在 `q_stock_skills`，新增 `src/qstock_factor` 顶层包、console script `qstock-factor`（`qstock_factor.cli:main`）与 `pyproject.toml` `[project.optional-dependencies]` 独立 extra（如 `factor = ["numpy", "polars", "pyarrow", "scipy"]` 等，版本在实施票锁定；不污染默认 MCP/CLI 安装，numpy/scipy 正式声明只作用于因子包 extra）。CLI 暴露四个扁平子命令：`materialize`、`research`、`apply --mode signal|backtest`、`inspect`。不进 `qstock-scheduler` 子命令树，不新增 MCP 工具。
2. **依赖方向与静态门禁**：
   - `qstock_factor` **不 import `qstock_cli` 或 `qstock_mcp`**，产品代码不连接 PostgreSQL、不 import `psycopg2`、不 import `qstock_core.runtime.db` / `qstock_core.read_model`（运行期零 PG 连接、零上游请求、零 MCP 调用）。
   - `qstock_cli` 与 `qstock_mcp` 不反向依赖 `qstock_factor`；共享纯确定性工具若确需复用 `qstock_core` 只允许无副作用纯函数且经评审显式白名单（默认不依赖 `qstock_core`）。
   - `tests/infra/test_core_import_boundaries.py` 扩展为四包边界：新增 `qstock-factor` 脚本断言（scripts 恰为 `qstock-mcp`/`qstock-scheduler`/`qstock-factor` 三项）、`qstock_factor` 包数据与零 CLI/MCP import 断言，并保留现有全部 CLI/MCP 边界断言。
   - 新增第七测试套件 `tests/factor`（目录、`__init__.py`、不注入 PG DSN、禁网禁 PG 检查），同步把 `tests/infra/test_test_suites.py` 的 `SUITES` 元组由 6 套改为 7 套并把 `factor` 纳入禁墙钟与禁 PG/CLI/MCP import 规则。
3. **存储主权与 PG 零写**：所有因子工件写入仓库工作区外的 `<store_root>`（优先级 `--store-dir` > 环境变量 `QSTOCK_FACTOR_STORE_DIR` > `~/.local/share/qstock/factor_store/`）。首版**零 PG 业务表、零 DDL、零 `collection_log` 写入、零 `conclusions` 写入**（含 `skills/factor-selection`）。`docs/database-dictionary.md` 无需新增表条目，但补一段边界说明「因子域派生工件存于 PG 之外的因子工件库」。
4. **与外部数据获取侧的分工**：上游采集（baostock/Tushare/中债等）与从 PG 只读导出归外部数据获取侧工件（数据获取 CLI 或独立导出脚本，只读事务 `default_transaction_read_only=on` + `statement_timeout`，遵守 ADR 0019 租约/预算纪律），产物为带 manifest + 逐文件 SHA256 的不可变「因子输入快照」。派生输入（CNE5 `X_style`、FF3、基准权重 `b`）由 `qstock_factor` 内部预计算模块从冻结原始输入纯函数物化为 `derived_inputs/`；外部取数侧不内嵌模型公式。
5. **外部契约快照**：保持 `docs/contracts/qstock-external-contract.json` 现役内容（执行时点的命令/工具集合）**零改动**；为 `qstock-factor` 新建独立契约快照 `docs/contracts/qstock-factor-contract.json` 与 capture/verify 校验脚本/测试（记录四子命令、参数、`error_kind`、退出码与输出 schema 版本）。ADR 0022 的「CLI 写市场数据、MCP 只读市场数据、MCP 不做 DDL」原则不变；本 ADR 在入口拓扑上补充「第四因子域入口只写自有本地工件库」这一独立边界（不把 ADR 0022 正文的 13 工具历史基线改写成新数字）。
6. **触发与持久化**：首版仅用户手动触发（直接 CLI 或 `skills/factor-selection` 手动调起），不接 `close` 自动批、不安装 launchd/cron。因果防线为：① 任一信号日 `t` 只用 `t` 收盘已可得数据；② `apply --mode signal` 默认目标日须为输入快照交易日历上的最近已收盘交易日（不查 PG），盘中/未收盘拒绝，历史日期须显式 as-of/回测参数。
7. **新 skill**：新增方法论 skill `skills/factor-selection`，同步扩展 `CONTEXT.md`「方法论 skill」词条（见 `../context-md-draft.patch`）。skill 脚本只做参数校验、子进程调用与排版，不重实现因子/IC/回归/LP，不直连 PG、不自行抓数。

## Considered Options

- **挂 `qstock-scheduler` 顶层子命令（#406 原票面假设）**：可复用 CLI 打包与输出类，但迫使默认 CLI 环境承担研究依赖或懒加载分叉，并让非 PG 批派生混入写库命令树与 39 命令外部契约；用户后序拍板否决，以独立第四包取代。
- **经 MCP 暴露因子计算/查询并写 `conclusions`**：便于现有 agent 调用，但把全市场×全历史重计算放进 MCP 会话、污染通用结论表与 21 工具契约；首版明确不做，未来若确有跨域只读消费刚需再单独立项只读桥。
- **vendor 或 git submodule 引入 AlphaPurify 进 `src/qstock_factor`**：部署看似自包含，但破坏上游同步与独立许可/测试边界；见 ADR 0045，维持独立 fork 仓 + 隔离 venv。

## Consequences

- 因子域演进、Schema 版本与依赖升级不再冲击 `qstock-external-contract.json` 与默认 MCP/CLI 安装；PG 容量与角色授权面零扩张。
- 实施与审查成本增加：需同时维护四包静态门禁、第七测试套件布局门禁、三 console script 断言和两份独立外部契约快照。
- 外部 agent 消费因子结果必须显式给 `--store-dir` / 工件路径（`qstock-factor inspect` 或 Parquet/Markdown），不能像查 `query_daily_qfq` 那样走默认 MCP 会话；跨 worktree/机器迁移因子结果必须连同 `<store_root>` 内的引用与账本一起迁移，不能只拷贝单个报告目录。
