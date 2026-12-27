# 下游实施建票操作清单（#409 同步工件 · 供用户终审通过后由协调 session 执行）

> **使用前提（硬门）**：本文件不自动建任何实施 issue。必须等用户在主 Spec issue 下（或会话中）**明确确认 Spec 可交付实施**后，才按本清单建票。每张三表格中的「正文全文」直接取 [`docs/specs/factor-system/06-implementation-tickets.md`](../specs/factor-system/06-implementation-tickets.md) §10.3 对应小节（已按输入产物/输出产物/非目标/Blocking/完成证据写好，可逐字粘贴为 issue body 开头，再按本表替换 `<specId>`、`<taskIssueId>` 占位与填入实际 issue 编号到 `blockedBy`）。

## 1. 标签、标题与分支规则（AGENTS.md）

- **实施主 Spec**：本蓝本对应的主 Spec issue（初始标题 `Spec（待核实）：…`、label `needs-triage`）。用户终审通过后按仓库 triage 流程处理 `needs-triage`（例如改 `ready-for-agent` 或按用户指定状态；可去掉标题中 `（待核实）` 或保留审计——若改标题，同步本清单与正文链接中的 issue 标题描述）。记其实际编号为 `S`（即 `<specId>`）。
- **spec 分支**：终审通过后从最新 `origin/main` 切 `spec/<S>-factor-system`（`git worktree` 独立工作区，不碰他人工作区未跟踪文件）。
- **主仓代码票**：`T1–T11`、`D0` 开在 `daanZao/q_stock_skills`，挂为 `S` 的原生子 issue（`gh api` sub-issues 或仓库现行方式），`<type>` 取 `feat`/`test`/`docs`（按下表建议值），分支从 **spec 分支**切 `<type>/<taskIssueId>-<slug>`，完成后 merge 回 `spec/<S>-factor-system`（不直接 PR 回 main）。
- **执行票（D1-a/D1-b/D1-r/P1/P2/P3）**：开在 `daanZao/q_stock_skills`，挂为 `S` 的子 issue（或独立链接任务，按用户意愿），标签用 `ready-for-human` 或 `needs-triage` 由用户定（它们是 HITL 授权执行任务，不让 agent 未经批准自行执行上游回补）。
- **跨仓票 X1**：开在 `daanZao/AlphaPurify` 仓（用户地图 Notes 已预授权地图外实施阶段在该仓单独建 issue/分支修小 bug）；主仓票用完整 URL 链接它，GitHub 跨仓原生 `blockedBy` 若 API 不支持跨仓 issue 关联则在正文与预检门禁明确声明「合并前必须 X1 CLOSED 且 `requirements/alphapurify.lock.json` pin 远端 commit SHA」。不合并进 `q_stock_skills` 子树编号。
- **已存在的关联普通缺陷票 #412**：保持原 issue 跟踪（`needs-triage`），**不重复建票**，与因子域非 Holdout 研究链无硬阻塞（Spec §10.4）。

## 2. 建票清单矩阵（建票时先建完全部票拿编号，再回填原生 `blockedBy` 与正文占位）

| 代号 | 建议类型 / 标题简称 | 分支 slug（建 task 得 `N` 后 `<type>/<N>-<slug>`） | 标签建议 | 直接原生 `blockedBy`（建议） | 执行性质 / 需用户另行确认 |
|---|---|---|---|---|---|
| X1 | （跨仓 AP 仓 issue）F1–F4 最小补丁 + 推荐 E1/E2/E3 | AP 仓专用分支（如 `fix/gtja191-bridge-patches`） | 该仓 bug/enhancement 惯例（不套本仓 wayfinder） | 无 | 跨仓代码票（预授权范围内；推送远端 fork） |
| D0 | `feat`：外部数据获取侧 Parquet staging 采集与只读导出工具 | `factor-staging-cli` | `ready-for-agent`（或实施流标签） | 无 | 主仓代码票；测试用独立 task 测试库 |
| D1-a | `task`：小额外部 staging 数据补齐执行（index_weight/RSTR 窗/中债） | 无代码分支（执行任务回填证据评论） | `ready-for-human` | D0 + 用户预算确认 | **HITL 数据执行**：Tushare/中债（及可选东财）预算确认 |
| D1-b | `task`：大额财报窄窗 staging 数据建设执行（income/cashflow 等） | 无代码分支 | `ready-for-human` | D0 + P0-b 探针结论 + 用户预算批准 | **HITL 大额数据执行**：数万至十万级请求、多轮耗时，单独批 |
| D1-r | `task`：含退市股 raw 日线定向补采执行（#400 A5 267 只退市股） | 无代码分支 | `ready-for-human` | D0 + 用户批 baostock 租约与预算（主验收第③条依赖） | **HITL baostock 数据执行**：默认定向约 ~820–870 协议动作（全市场路线 1.2万–2万须另拍） |
| T1 | `feat`：`qstock_factor` 骨架、Schema/冻结数据与四包七套件文档 | `factor-domain-skeleton` | `ready-for-agent` | 无（主 Spec 终审） | 代码票；零 PG |
| T2 | `feat`：`ops_v1` AST 引擎与 `input_base_400_v1` Universe 核心 | `alpha191-ops-engine` | `ready-for-agent` | T1 | 代码票；零 PG |
| T3 | `feat`：不可变 Parquet 因子值库与 `materialize` CLI 上线 | `factor-value-store` | `ready-for-agent` | T2 | 代码票；注册 `qstock-factor` script、三 script 断言更新 |
| T4 | `feat`：AP 隔离 venv 与批处理子进程桥客户端 | `alphapurify-bridge` | `ready-for-agent` | T1；合入验收前要求 X1 远端 SHA（可将 `blockedBy` 设 `T1` 并在 merge 门禁卡 X1，或按实际联调需要设 `T1, X1`） | 代码票；开发不在主 `.venv` 装包，测试用隔离 venv |
| T5 | `feat`：Manifest 注册表、默认指针锁、Holdout 账本与筛选规则 | `factor-governance-holdout` | `ready-for-agent` | T3 | 代码票；含运维脚本 `scripts/qstock_holdout_admin.py` |
| T6 | `feat`：CNE5 双预设、FF3 与基准 `b` 派生输入预计算 | `risk-and-derived-inputs` | `ready-for-agent` | T1 | 代码票；真实全量载荷物化验收归 P1 不卡代码合并 |
| T7 | `feat`：自研主口径研究、AP 辅助块与 `factor_research_report/v2` | `factor-research-engine` | `ready-for-agent` | T3, T4, T5（**不含 T6/D1-b**） | 代码票；主报告不被财报大回补卡死 |
| T8 | `feat`：`strategy_params_v1`、LP/bounds/B_lex 与 signal 三层产物 | `lp-signal-builder` | `ready-for-agent` | T6, T7 | 代码票 |
| T9 | `feat`：双口径回测账本、独立审计、17 情景与完整四命令契约 | `factor-backtest-engine` | `ready-for-agent` | T6, T8 | 代码票；完成证据含纯 Python `Fraction` 逐日独立模拟器对账 |
| T10 | `docs`/`feat`：`skills/factor-selection` 与 CLI/审批/清理手册 | `factor-selection-skill` | `ready-for-agent` | T9 | 代码/文档票；skill 测试放 `skills/factor-selection/tests/` |
| T11 | `test`：Spec 代码级集成验收、契约隔离与测试库收口 | `factor-spec-integration` | `ready-for-agent` | T1–T10 与 D0 全部关闭（建票时把编号逐个填全） | Spec 集成收口；在 `qstock_test_<S>` 跑验收 |
| P1 | `task`：全量派生输入物化与 `report191` 默认审批准备 | 无（纯本地物化 + 审批） | `ready-for-human` | D1-a, D1-b, D1-r, T3, T6, T7, T9 | **需用户显式批准 `report191` `approved_default` 与默认指针**；物化本身 0 上游 |
| P2 | `task`：正式非 Holdout 17 情景主验收（`--require-main-acceptance`） | 无（纯本地回测） | `ready-for-human` | P1 | 纯本地 0 上游执行验收；主臂未过不手改参数充绿 |
| P3 | `task`：（可选）一次性 Holdout 样本外验收 | 无 | `ready-for-human`（默认不建/不排期） | P2 + 用户单独签发 `unseal_granted` | **不可逆一次性 HITL 授权**；默认不执行 |

> 波次参考（并行度建议，实际按人力/review 带宽）：Wave 0 = T1、D0、X1（三包/跨仓独立并行）；Wave 1 = T2（T1 后）与 T5 前置准备；Wave 2 = T3（T2 后）、T6（T1 后可并行）；Wave 3 = T4（T1 后开发、X1 后联调合入）与 T5（T3 后）；Wave 4 = T7（T3+T4+T5）；Wave 5 = T8（T6+T7）与 D1-a 执行（D0 后用户批准即可独立执行）；Wave 6 = T9（T6+T8）；Wave 7 = T10（T9 后）与 D1-b（用户批预算后按自己排期跑，不卡 T7–T11）；Wave 8 = T11（全部代码票关闭后收口）；P1→P2 在地图外由用户批准后串行执行，P3 永不自动进入。

## 3. 测试库与静态门禁检查清单（每张开代码票时写进正文）

- 因子域 `tests/factor` 测试：**零 PG、零网络、禁墙钟**（`test_test_suites.py` `WALL_CLOCK_FORBIDDEN` 加 `"factor"`）；用 `tmp_path` Parquet/JSON 与手算矩阵。
- D0 触 PG 测试：`QSTOCK_TEST_PG_DSN=postgresql://localhost/qstock_test_<S>_<taskId>` 与独立维护库 `QSTOCK_TEST_MAINT_DSN=postgresql://localhost/qstock_maint_<S>_<taskId>`；**禁止**在开发会话对共享 `qstock_test` 跑清表 pytest；绝不触碰 `qstock_prod`/`qstock_test_qfq` 写。
- Spec 级收口：`QSTOCK_TEST_PG_DSN=postgresql://localhost/qstock_test_<S>`（维护库默认 `postgres`）全量验收全绿并留数据；随后删除所有 `qstock_test_<S>_<taskId>` 与 `qstock_maint_<S>_<taskId>`，核验 `SELECT datname FROM pg_database WHERE datname LIKE 'qstock%_<S>_%'` 返回空。
- 三波门禁勿漏：① `pyproject.toml` scripts 在 T3 首次注册 `qstock-factor` 时原子改为 3 项并更新 `test_core_import_boundaries.py` 对应断言（函数名若改为 `..._follow_the_packages` 检查全仓无旧名引用）；② `tests/infra/test_test_suites.py` 在 T1 同步改 `SUITES` 和文档注释中的「六个套件目录」字样；③ T1 落盘 ADR 0040–0047 后跑绿 `tests/infra/test_adr_baseline.py`（禁 40 位 SHA/修订类标题），测试迁移用包内绝对 import 禁 `sys.path`；④ `docs/contracts/qstock-external-contract.json` 全程 git diff 为空，`qstock-factor-contract.json` 每次 CLI 变动在**同一提交**内 capture 更新（不先实现后补契约）。
