# 主 Spec 蓝本（全文附件索引）：基于短周期价量特征的多因子选股体系

本目录是 GitHub 主 Spec issue（标题 `Spec（待核实）：基于短周期价量特征的多因子选股体系（因子库 / 因子研究 / 因子应用）`，label `needs-triage`）的**完整详细附件蓝本**。主 Spec issue 正文自包含全部核心契约与决策表，并链接本目录各篇；本目录保存全字段表、全部公式参数与逐票规格全文，供终审和下游实施票直接引用。

状态：`待用户终审`（`Map: #394` / 主 Spec issue：**#459** / 汇总任务 `Draft-task: #409`）。按地图 Q1=A 与 #409 非目标，本蓝本**不含正式产品实现合 main、不建 PG 表、不做生产回填**。经用户明确确认可交付实施后，方可按 `06-implementation-tickets.md` 拆建实施票、切 `spec/<specId>-factor-system` 分支；用户确认前不关闭 #409 或 #394。

## 分篇索引

| 文件 | 内容（原主 Spec 章节） |
|---|---|
| [`00-overview-domain-and-convergence.md`](./00-overview-domain-and-convergence.md) | §0 跨票收敛 C1–C9（含 39/48 列、style_snapshot_ref 阶段、warmup Schema 修订、预览迁移、价格尺度、39/21 基线、#450 硬化、AP 边界、统计硬纠偏）+ §1 范围/架构/非目标 + §2 领域模型与完整性条件 |
| [`01-factor-layer.md`](./01-factor-layer.md) | §3 因子层契约：冻结版本与自足 `formula_set_hash_payload`/`canonical_formulas`、`ops_v1` 算子全集、哈希与升版、价格尺度 `input_base_400_v1`/`m_t`/VWAP/Universe/39 行业、预热窗与 #413 实测、Parquet 值库布局/三类清单/幂等 |
| [`02-research-manifest-and-holdout.md`](./02-research-manifest-and-holdout.md) | §4 因子研究层：AP 隔离桥与双口径归属、39 列 Step1/Step2、收益时钟与 `T+K_max` 窗、主指标/稳健推断/Top-N/相关、AP 与自研辅助块、样本切分与幸存者页脚、报告目录/`metrics.json` v2/Parquet/`recompute_check`、Factor Set Manifest v1 全字段与注册表、`local_screen_abs_ir_v1` 与 32 候选、Holdout 账本纯函数状态机 |
| [`03-risk-and-application.md`](./03-risk-and-application.md) | §5 因子应用层：CNE5-full/avail 小类表与流水线/银行 LD/PIT 锚、行业矩阵与中证500 `b` L1–L4、BENCH 与 FF3/CH-3、`strategy_params_v1` 全参数、LP bounds/精确限价/退市、费率与固定点账本、B_lex 决策树、信号三层产物、绩效/容量/17 情景/`recompute_check`/`main_acceptance_passed` |
| [`04-cli-store-skill-contracts.md`](./04-cli-store-skill-contracts.md) | §6 落点汇总表、`qstock-factor` 四子命令参数/`error_kind`/退出码、独立 `qstock-factor-contract.json`（不改现役 39/21 快照）、`skills/factor-selection` 契约与零 `conclusions` 口径 |
| [`05-gaps-acceptance-and-production.md`](./05-gaps-acceptance-and-production.md) | §7 非目标、已证实/已推翻/待验证清单、本地 raw 与退市幸存者事实、P0 官方原文与接口探针核验清单；§8 验收证据标准（含 Fraction 独立模拟器与测试库纪律）；§9 生产前置、请求预算与 #413 可复用资产边界 |
| [`06-implementation-tickets.md`](./06-implementation-tickets.md) | §10 下游实施票拆分（X1 跨仓票、D0/D1-a/D1-b 外部取数与执行、T1–T11 代码与收口票、P1–P3 地图外生产执行任务，每票输入/输出/非目标/blocking/完成证据）与授权节点汇总；§11 全部前置 Resolution 与 commit 证据索引 |

## 机器可校验 Schema 与冻结数据（本分支自足）

- [`factor-set-manifest-v1.schema.json`](../schemas/factor-set-manifest-v1.schema.json) — `factor_set_manifest/v1`（含 `warmup_max_missing_slots` required、顶层 34 键与 `selection`/`approval` 全闭包显式字段）
- [`factor-research-report-v2.schema.json`](../schemas/factor-research-report-v2.schema.json) — `metrics.json` 首版实现目标 `factor_research_report/v2`
- [`strategy-params-v1.schema.json`](../schemas/strategy-params-v1.schema.json) — `strategy_params_v1` 解析后参数对象（35 键闭包）
- [`local-screen-abs-ir-gate-snapshot-v1.schema.json`](../schemas/local-screen-abs-ir-gate-snapshot-v1.schema.json) — `local_screen_abs_ir_v1` 门禁快照（补齐 `bh_qvalue_global`/`m_test_global`/`m_test_within_d`）
- [`gtja191_v1_formula_set_payload.json`](../gtja191_v1_formula_set_payload.json) — #402 `formula_set_hash_payload` 逐字副本，canonical SHA256 重算精确等于 `sha256:9c7ff72b8d09c61914092e32750ae2f732138dbcc35fbf0cd5519a8b9eae9682`
- [`gtja191_v1_canonical_formulas.json`](../gtja191_v1_canonical_formulas.json) — 191 条规范式 `canonical_string` 与 `definition_hash`（逐一哈希校验）
- [`gtja191_v1_frozen_config.json`](../gtja191_v1_frozen_config.json) — #402 冻结 `operator_config` 与 `recursion_config` 快照

## 同步工件草案（草案目录，不合 main）

位于 `docs/409-factor-spec-drafts/`（相对链接 `../../409-factor-spec-drafts/`）：

- `context-md-draft.patch`（真实 unified diff，已对 `origin/main` `git apply --check` 通过：54 个新词 + 原位修订「方法论 skill」，0 重名）与 `context-terms-preview.md`
- `adr-drafts/0040`–`0047` 共 8 篇 ADR 草案与 `adr-index.md`（含归并映射与三条件核对）
- `knowledge-graph-updates.md`（`docs/knowledge-graph.md` 与 `docs/database-dictionary.md` 同步点清单）
- `validate_blueprint.py`、`test_validate_blueprint.py`（10 项测试全绿）、`validation_report.json`（含对 #456 真实预览 Manifest/gate 快照的审计与迁移前后哈希实测）与 `fixtures/`（#456 原样预览 Manifest 测试夹具及 SHA256 出处说明）
- `implementation-ticket-plan.md`（建票操作清单：波次、分支 slug、标签、测试库命名与授权检查表）
