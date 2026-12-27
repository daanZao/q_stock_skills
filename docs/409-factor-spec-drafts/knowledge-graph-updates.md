# `docs/knowledge-graph.md` 与 `docs/database-dictionary.md` 同步草案清单（#409）

**重要边界**：本文件是**同步草案清单**，不在本票直接修改 `docs/knowledge-graph.md` / `docs/database-dictionary.md`（地图非目标：不把正式实现写进 main；当前实现尚未落地）。下列条目应在下游对应实施票完成时**与实际代码同 PR 同步落盘**，未完成的入口不得在知识图谱提前写成「已交付」。基线对照 `origin/main@a42eacf`（当前 39 CLI 命令 / 21 MCP 工具、39 篇 ADR 上限）。

## 1. `docs/knowledge-graph.md` 更新点

### A. 顶部提示块（`#` 标题下方的 `>` 摘要区）

新增一条独立提示（实施包骨架 + 契约快照票落地时写入骨架版，各层票落地后更新状态）：

> 因子域边界（Spec `<主 Spec issue 号>`，ADR 0040–0047）：多因子体系（因子库 → 因子研究 → 因子应用）组织为独立第四顶层包 `src/qstock_factor` 与独立入口 `qstock-factor`（四子命令 `materialize`/`research`/`apply`/`inspect`），不进 `qstock-scheduler`、不加 MCP 工具、不写 PG 业务表/`collection_log`/`conclusions`。因子域只消费外部数据获取侧冻结的不可变 Parquet「因子输入快照」，全程零上游、零 PG 连接。`docs/contracts/qstock-external-contract.json`（39 命令 / 21 工具基线）保持不变；`qstock-factor` 契约另存 `docs/contracts/qstock-factor-contract.json`。AlphaPurify 仅经隔离 venv + Parquet 批处理子进程桥作辅助研究（上游优先子项目，禁用 `DataBase`/`Exposures`/`syn_price`），报告主裁决、LP 与 `report_sim`/`tradable_sim` 全部自研。

### B. `## 总览图` Mermaid 图

- 在 `mcp` subgraph 旁并列新增 `subgraph factor["独立因子域（不连 PG / 不发上游）"]`：
  - `QFC["qstock-factor CLI<br/>materialize / research / apply / inspect"]`
  - `FDEF["qstock_factor.domain<br/>gtja191_v1 AST / ops_v1 算子 / 价格尺度"]`
  - `FRES["qstock_factor.research<br/>自研 lstsq f_k / IR / IC / Top-N / ξ 筛选<br/>+ AP 隔离桥客户端"]`
  - `FAPP["qstock_factor.apply<br/>E(ε) 合成 / HiGHS LP / B_lex /<br/>tradable_sim & report_sim"]`
  - `FSTORE["因子工件库 <store_root>（仓库外）<br/>inputs/ derived_inputs/ factor_values/<br/>factor_sets/ runs/ reports/ applications/<br/>registry/ ledgers/"]`
- 连接边：
  - `EXTIN["外部数据获取侧（qstock-scheduler / 只读 PG 导出脚本）"] -->|"不可变 Parquet 因子输入快照 + manifest/SHA256"| FSTORE`
  - `QFC --> FDEF & FRES & FAPP`
  - `FDEF & FRES & FAPP --> FSTORE`
  - `FRES -->|"隔离 venv 批处理子进程 Parquet/JSON（非 import 进主进程）"| APENV["AP 隔离 venv（~/.venvs/qstock-factor-research，polars 1.35.2 + pin SHA）"]`
  - 注明：不画 `FSTORE --> DB` 或 `FSTORE --> SRV` 边（首版零 PG 表、零 MCP 工具）；`skills` subgraph 增加 `FSKILL["factor-selection<br/>方法论 skill"]`，`FSKILL -->|"手动触发 CLI / inspect / 读报告"| QFC`（连线标「不直连 PG、不调 MCP 拼截面」）。
- 现有 `PG` subgraph 与 `T1C stock_daily_qfq` 只在 `EXTIN`（只读导出侧）上标一条虚线注明「只读 repeatable read 事务导出快照，因子域运行时不连库」，不要画成因子域直接读 PG。

### C. `## 实体清单` 新增小节

在 `### MCP server 入口与公共层` 后新增 `### 独立因子域（src/qstock_factor，Spec <号> / ADR 0040–0047）`，列出：

- **包与入口边界**：`qstock_factor` 不 import `qstock_cli`/`qstock_mcp`，不连 PG/不发证券上游请求；依赖方向静态门禁在 `tests/infra/test_core_import_boundaries.py`（四包、三 script 断言）与 `tests/infra/test_test_suites.py`（`SUITES` 含第七套 `factor`）。
- **模块落点建议与实际交付索引**（按实施票实际文件回填行号）：
  - `domain/`：冻结 AST/规范公式注册表与 `formula_set_hash` 校验（`gtja191_v1`）、`ops_v1` 算子求值器、Universe 与价格尺度层、`local_screen_abs_ir_v1` 规则常量表（`selection_rules.py`）。
  - `store/`：`materialization_key` 与 6 分片宽表快照、Run Manifest / `receipt.json`、Factor Set 注册表与 `approved_default.json` 原子锁、Holdout append-only 账本纯函数状态机与 `output_index.jsonl`。
  - `risk/`：参数化 CNE5 描述符引擎与 `cne5_avail_report14_v1` / `cne5_full_official_v1` 两预设、39 列 `X_industry` 生成器、FF3 `ff3_classic_bm_v1` 与 CH-3 门禁、中证500 `b` L1–L4 降级与漂移诊断。
  - `research/`：自研 `lstsq` Step1/Step2（行业 39 列矩阵，ADR 0043）、`T+K_max` 窗口函数（`research` 与 `apply` 共用）、IR_report/IR_std/HAC/非重叠/BH、Top-N、自研 RankIC/自相关/行业 IC、报告 `factor_research_report/v2` 与 `recompute_check`、AP 隔离子进程桥客户端与 `preprocess_sensitivity`/`quantile_html` 编排。
  - `apply/`：联合收益均值合成 `E(ε)`、LP 建模与 HiGHS `1e-9` 求解、bounds 与 `B_lex` 两阶段回退、`exact_raw_limit_price` 限价分段表、固定点滑点账本、摘牌核销、`report_sim`/`tradable_sim` 回测、`recompute_check`/`main_acceptance_passed`/`severe_warnings` 与 17 情景矩阵。
  - `cli.py`：`qstock-factor` 四子命令薄包装、stdout 结构化 JSON / stderr 进度日志、`error_kind` 与退出码 0/1/2；独立契约 `docs/contracts/qstock-factor-contract.json`。
- **契约 Schema 真源**：`docs/contracts/schemas/factor-set-manifest-v1.schema.json`（或实施票落盘路径，须与本蓝本 `docs/specs/schemas/` 终审版一致并跑 `Draft202012Validator.check_schema`）。

### D. `## 入口指引（想改 X 先看哪里）` 新增条目

新增 5 条分支指引：

1. **改 Alpha191 公式/算子/勘误或价格尺度**：先读 ADR 0021（qfq 尺度）、`gtja191_v1`/`ops_v1` 冻结说明与 ADR 0041/0043；改规范式、算子配置、递推锚或首次物化后的 FF/基准规格必须递增 `formula_version`（并更新 `formula_set_hash` 注册与金标测试）。含 VWAP 公式严禁 raw VWAP 混 qfq 价；`DELTA` 绝对价差因子按 Spec 价格尺度契约用 as-of-t qfq。测试在 `tests/factor/`。
2. **改因子值快照布局/物化幂等**：看 `qstock_factor/store/` 与 ADR 0041；改 `materialization_key` 键集须升引擎/契约版本，禁跨快照拼列、禁原地覆盖封板快照。
3. **改 Factor Set Manifest / 默认指针 / Holdout 账本**：Schema 文件 + `qstock_factor` 注册表/账本模块 + ADR 0042/0047；改 `research_config_hash` 键集或哈希排除规则属破坏性契约变更，必须显式升版并核对 Holdout 状态机测试矩阵。
4. **改 `qstock-factor` 子命令/参数/错误码**：只动 `qstock_factor/cli.py` 与核心层（薄包装），同步 `docs/contracts/qstock-factor-contract.json` 与黑盒契约测试；**不要**改 `docs/contracts/qstock-external-contract.json`（除非另行拍板动现役 `qstock-scheduler`/MCP）。
5. **改风险载荷（CNE5）/ FF3 / 基准 `b` 或 LP 参数**：风险模型改公式/权重/代理升 `risk_model_version`（`src/qstock_factor/risk/`）；LP 默认参数改 `strategy_params_v1` 版本常量与 `strategy-params-v1.schema.json`（先看 ADR 0046），任何非默认覆盖必须进 Run Manifest `override_diff` 与 `strategy_params_hash`，`main_acceptance_passed` 恒 false。

## 2. `docs/database-dictionary.md` 同步点

- **表数量与 DDL 零变更**：因子域首版**不新增、不修改任何 PostgreSQL 表或 DDL**（35+ 张现役表 catalog、`scripts/qstock_schema.sql` 与 `tests/cli/test_schema_script.py` 断言保持原样——具体现役表数以实施时点 `qstock-external-contract`/schema 脚本为准，因子实施票不改它们）。
- **在字典引言/边界说明补一段**（随 T1 骨架票合入）：「因子域（`qstock_factor` / `qstock-factor`）的因子值、风格载荷快照、因子集清单、研究报告与组合回测明细全部落仓库外本地 Parquet/JSON 工件库（`<store_root>`），不写入 PG 业务表、`conclusions` 或 `collection_log`；上游 raw/财报/市值/指数权重经外部数据获取侧只读导出为冻结 Parquet 因子输入快照供因子域消费。因此本字典不收录因子值大表。」

## 3. `CONTEXT.md` 同步方式

- 已在 `context-md-draft.patch` 提供可直接 `git apply` 的统一 diff（54 个新词 + 原位修订「方法论 skill」），经 `git apply --check` 验证对 `origin/main` 干净可套用，且应用后 `CONTEXT.md` 全文件 `**词**:` 标题无重名。
- 建议落盘节奏：`CONTEXT.md` 词条可在 T1（领域骨架与词汇票）一次性合入，或在主 Spec 终审后由单独的 `docs` 票合入；词条里引用的 ADR 编号若实施前顺延须一并替换。词条本身只描述领域语言，具体默认数值以 `strategy_params_v1`、规则常量表与主 Spec 为准。
