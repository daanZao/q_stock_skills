# 主 Spec 蓝本（全文附件）04：输出落点、`qstock-factor` CLI 契约、外部契约与 agent skill


---

## 6. 输出落点汇总、`qstock-factor` CLI 契约、外部契约与 agent skill

### 6.1 三层产物与系统记录落点汇总表（对齐 #405/#406/#408，PG 零写）

| 产物类别 | 物理落点（相对 `<store_root>`） | 格式与 Schema / 主契约 | 写入原子性与可变规则 |
|---|---|---|---|
| 因子值快照 | `factor_values/snapshots/<snapshot_id>/values/shard=<6 分片>/year=YYYY.parquet` + `manifest.json` | 原始因子值宽表（`trade_date, stock_code, Alpha...`）；`materialization_key` 9 键寻址（§3.6） | 先 staging 写临时再原子 rename 封板；**封板后不可变不覆盖**；默认全保留 |
| 派生输入快照（`X_style`、FF3、`b`） | `derived_inputs/x_style|ff3|benchmark_weights/<derived_input_id>/` | Parquet 分段 + 索引/manifest JSON（`x_style_payload_index/v1` 等）；不可变 | 同派生键幂等复用，封板不改；`style_snapshot_ref` 指向 `x_style` 索引文件及其字节 SHA |
| Factor Set Manifest | `factor_sets/<factor_set_id>/<factor_set_version>.json` | `factor_set_manifest/v1`（`factor-set-manifest-v1.schema.json`） | 配方字段不可变；`approval` 在注册表锁内原子更新并记审计；**哈希排除 `approval`** |
| 默认指针 | `registry/approved_default.json` | 闭包指针 JSON（§4.11.2） | 排他文件锁内全门禁校验 + 临时文件 `os.replace` 原子替换；全局最多一个默认；`local_screen` 不改它 |
| 审批审计日志 | `registry/approval_audit.jsonl` | append-only JSONL | 锁内追加 + fsync；永久保留 |
| 输出产物索引（账本外对账） | `registry/output_index.jsonl` | append-only JSONL | 原子发布后立即追加 + fsync；用于 Holdout 状态纯函数第 ⑤ 条对账 |
| Run Manifest / 回执 | `runs/<run_id>/run_manifest.json` 与 `receipt.json` | `factor_run_manifest/v1`（§3.6.4）与 `receipt` 字段表 | Run Manifest **启动即冻结写后不改**；receipt 结束时写一次 |
| 研究报告 | `reports/<run_id>/`（`report.md`、`metrics.json`、`series/*.parquet`、`html/`、`run_manifest_ref.json`） | `metrics.json` 用 `factor_research_report/v2`（`factor-research-report-v2.schema.json`）；Parquet 列契约 §4.10 | 先写 `reports/.tmp-<run_id>/`，`recompute_check.passed=true` 后原子 rename；默认保留不自动清理 |
| 门禁评估快照 | 作为引用文件落 `factor_sets/<factor_set_id>/snapshots/<gate_snapshot_sha>.json`（或 `runs/<run_id>/gate_snapshot.json`），由 `gate_metrics_snapshot_ref.uri` 显式引用 | `local_screen_abs_ir_gate_snapshot/v1`（`local-screen-abs-ir-gate-snapshot-v1.schema.json`） | 不可变，算文件字节 SHA256 写进 Manifest `gate_metrics_snapshot_ref.sha256` |
| 应用信号产物 | `applications/<run_id>/`（signal 模式） | `alpha_scores.parquet`、`ranked_candidates.parquet`、`target_weights.parquet`、`rebalance_plan.parquet`、`summary.json`、`report.md`、manifest/SHA256 | `.tmp-<run_id>` 写全后原子 rename；`weight_stage` 一致；非默认候选头部大字披露 |
| 应用回测产物 | `applications/<run_id>/`（单情景 backtest）或 `applications/<group_run_id>/scenarios/<scenario_id>/` + 顶层 `scenario_matrix_summary.json`（`--scenario-matrix default17`） | §5.8.4 文件与列契约；`recompute_check`、`main_acceptance_passed` | `recompute_check.passed=true` 才 rename 发布；`main_acceptance_passed=false` 在未传 `--require-main-acceptance` 时正常发布 exit 0 |
| Holdout 账本 | `ledgers/holdout_ledger.jsonl`（锁文件同目录 `.holdout_ledger.lock`） | append-only 事件流（§4.13 三种 `event_type`） | 单写者排他锁、只追加、`event_seq` 连续、写后 fsync；状态纯函数推导；永久保留 |
| PG 表 / `conclusions` / `collection_log` / MCP | **无** | **首版完全不建 PG 表、不写任何 PG 行、不注册 MCP 工具** | 外部数据获取侧对 PG 只做只读导出（`default_transaction_read_only=on`），也不写业务表 |

外部消费方式：`qstock-factor inspect`（结构化摘要）、直接读 manifest JSON / `metrics.json` / `summary.json` 与 Parquet 文件（遵循各自 `schema_version` 与哈希校验）。未来若需跨域 MCP 只读消费，另行立项只读桥，不在首版预留 MCP 工具。

### 6.2 `qstock-factor` 四个扁平子命令完整契约

**共同规则**：
- console script `qstock-factor = "qstock_factor.cli:main"`；四子命令扁平：`materialize`、`research`、`apply`、`inspect`（`apply` 通过 `--mode signal|backtest` 区分，不设五级嵌套子命令）。
- 共同运行纪律：**任何子命令零上游请求、零 PG 连接与写库**（测试用静态 AST + 运行时 socket/PG 连接禁用守卫验证）。stdout 输出**唯一最终结构化 JSON**（日志/进度只写 stderr，便于外部脚本 `json.loads(stdout)`）；错误时 stdout 输出统一错误 JSON：
  ```json
  {"status": "error", "command": "<materialize|research|apply|inspect>", "error_kind": "<snake_case 枚举>", "message": "<人类可读原因>", "params_echo": {"<非敏感参数键值>": "..."}, "run_id": "<有则给，否则 null>"}
  ```
  `params_echo` 回显命令/路径参数但绝不回显环境 token（因子命令无 `TUSHARE_TOKEN`，但仍统一过滤含 `TOKEN`/`KEY`/`SECRET` 的键）。
- 退出码规范：**`exit 0`** = 成功（含 `apply` 未传 `--require-main-acceptance` 时 `main_acceptance_passed=false` 的正常对照运行）；**`exit 1`** = 业务或门禁失败（`error_kind` 给具体原因，如 `holdout_sealed`、`recompute_check_failed`、`main_acceptance_not_met`）；**`exit 2`** = 参数错误（argparse 未知参数/缺必填、参数类型非法、`tradable_sim` 传 `--tc`、`open` 配 `lag=0` 组合、参数文件 Schema 不过、研究口径键覆盖与清单冲突等；argparse 默认 stderr 用法文本须捕获改由统一 JSON 错误输出到 stdout 并以 `error_kind="invalid_arguments"` 退出 2，保证机器调用方 stdout 恒为可解析 JSON）。
- 非交互可复现：不隐式取「目录里最新输入/因子值快照」；只有 `--factor-set-manifest` 允许省略并走全局唯一 `approved_default.json`（指针本身缺失时报 `exit 1` `no_approved_default`）。
- `risk_model_version` 与 `style_snapshot_ref` 由 Factor Set Manifest 绑定：`apply` 的 `--risk-model` 若传**仅作「必须与清单一致」的断言参数**，不等报 `exit 1` `risk_model_mismatch`，不允许绕过清单换风险模型（换模型对比须显式传另一份 Manifest）。`strategy_params` 应用运行参数记入应用 Run Manifest 与 `strategy_params_hash`，**不改 Factor Set Manifest 哈希**。

#### 6.2.1 子命令参数表

**（1）`qstock-factor materialize`** — 物化原始因子值不可变快照（因子层）

| 参数 | 必填 / 默认 | 语义与约束 |
|---|---|---|
| `--store-dir <path>` | 可选，默认按 §3.6.1 优先级 | 因子工件库根（仓库外） |
| `--input-snapshot <path>` | **必填** | 外部冻结因子输入快照目录或 `manifest.json` 路径；加载核全部文件 SHA256 与 `input_data_version`；拒绝包含未满足完整性条件的 staging |
| `--factor-set-manifest <path>` | 可选，默认 `approved_default.json` | 其 `factor_ids` 决定本次物化哪些因子；若显式给 `draft`/`candidate` 须显式传路径（允许） |
| `--start <YYYY-MM-DD>` / `--end <YYYY-MM-DD>` | 可选；默认 `--start = 2012-01-04`（`t0`）、`--end = 输入快照非 Holdout 允许最大日期` | 输出因子值覆盖日期范围（窗前行仍只读预热不落正式行）；`--end` 若 `>= holdout.start`：未带合法 `--unseal-id` 拒绝 `holdout_sealed`（原始因子值本身虽非收益标签，为防止用未来行情截面 `RANK` 泄漏与简化门禁，首版因子快照非授权范围也限制在已授权输入窗口内；显式 `--unseal-id` 按授权范围限制） |
| `--unseal-id <U>` | 可选，默认 null | 仅当 `materialize` 被授权在特定解封验收上下文物化 Holdout 段因子值时使用，且核对授权清单哈希 |
| `--max-runtime-seconds <int>` | 可选，默认 `3600` | 运行墙钟上限预算（到时在未封板批次边界安全停止写失败 receipt，已核验批次可在同 `materialization_key` 下续跑） |
| 输出 stdout（成功 exit 0） | — | `{"status":"ok","command":"materialize","run_id","snapshot_id","materialization_key","input_data_version","reused":bool,"factor_count":int,"row_count":int,"date_start","date_end","snapshot_dir","manifest_path","manifest_sha256"}` |

**（2）`qstock-factor research`** — 因子研究双口径报告与可选本地筛选门禁快照（研究层）

| 参数 | 必填 / 默认 | 语义与约束 |
|---|---|---|
| `--store-dir <path>` | 可选（同优先级） | 工件库根 |
| `--input-snapshot <path>` | **必填** | 冻结因子输入快照引用（提供交易日历、价格/收益标签、Universe 与行业输入） |
| `--factor-snapshot <snapshot_id 或路径>` | **必填** | 显式指定消费的**单一**因子值快照（禁止隐式最新、禁止跨快照拼列）；其 `input_data_version` 与 `--input-snapshot` 必须相等（不等 `exit 1` `input_data_version_mismatch`）；`factor_ids ⊆ snapshot.factor_ids` 否则报 `factor_not_in_snapshot` |
| `--factor-set-manifest <path>` | 可选，默认 `approved_default.json` | 研究目标清单（决定 `factor_ids` 评估集合、`formula_version`/`residual_scale_mode`/`warmup_max_missing_slots` 等）；`draft`/`candidate` 报告头部非默认披露 |
| `--start <YYYY-MM-DD>` / `--end <YYYY-MM-DD>` | 可选，默认 `dev_repro`+`selection` 允许非 Holdout 范围（按 `sample_windows` 分段汇总；默认评估覆盖 `2012-01-04`–`2021-12-31` 非 Holdout 暴露日并按实际收益终点剔除 Holdout 跨界标签） | 请求评估区间；未授权触及 `holdout.start` 且要求输出 Holdout 段指标时报 `holdout_sealed`（§4.13 规则 2） |
| `--residual-scale-mode` | 可选，枚举两值，默认取清单值 | 断言/选择：`report_literal_comparison` 对照块恒在 `dev_repro` 附带计算；主列尺度与清单不一致时须清单本身指定（为防主口径静默漂移：**主列始终用清单 `residual_scale_mode`**，CLI 若传不同值只作断言报错 `exit 2`，主研究尺度切换须改清单） |
| `--unseal-id <U>` | 可选，默认 null | Holdout 唯一验收授权或规则 3 原封引用展示上下文（§4.13） |
| `--quantile-factors <A1,A2,...>` | 可选，默认 null（按 §4.8.6 默认分级规则） | 指定跑 AP `quantile_html` 分层的因子子集（必须在 `factor_ids` 内） |
| `--all-factors` | bool flag，默认 false | **显式**开启对全部评估因子分批 `quantile_html` 模式（批 manifest、断点与 `--ap-total-timeout-seconds` 总超时预算；与 `--quantile-factors` 互斥，同传 `exit 2`） |
| `--ap-total-timeout-seconds <int>` | 可选，默认 `3600`（全量 191 建议手册显式给如 `10800` 并按实测预算调整） | AP 全量/批次总墙钟预算上限；超时停止后续批次并在产物标 `ap_partial_timeout`（主报告自研部分完整，`recompute_check` 仍须通过才发布主报告；AP 未完成块标 `skipped_reason="ap_total_timeout"`，`quantile_html` 部分明确不完整） |
| `--no-ap` | bool flag，默认 false | 显式跳过 AP `ic_only` 与 `quantile_html`（`ap_consistency_status="not_run"`、`provenance_and_audit.alphapurify_lock=null`、AP 序列字段标跳过原因；仅供无隔离 venv 环境快速调试，正式门禁报告默认 `false` 全量跑 `ic_only`） |
| `--ap-venv <path>` | 可选，默认 `~/.venvs/qstock-factor-research` | AP 隔离 venv Python 所在环境目录（启动核 `alphapurify.lock.json` commit 与 lock 依赖哈希） |
| `--run-selection-rule <rule_version>` | 可选，默认 null；首版唯一合法值 `"local_screen_abs_ir_v1"`（其他值 `exit 2`） | 在本次研究快照的非 Holdout `dev_repro` 上按 §4.12 跑本地筛选，额外产出 `local_screen_abs_ir_gate_snapshot/v1` JSON 文件并在 stdout 与报告给出路径/SHA256 与入选名单（**只产快照文件供构建候选 Manifest 引用，绝不自动改写 `approved_default.json`、也不自动在注册表替用户审批**；若同次请求要求生成候选草稿 Manifest 可用 `--emit-candidate-manifest <path>` 写到指定新路径（若已存在拒绝覆盖），其中 `approval.status="draft"`、`approved_by=null`、`approved_at=null`） |
| `--emit-candidate-manifest <new_path>` | 可选，默认 null（须与 `--run-selection-rule` 同用） | 生成 `approval.status="draft"` 候选清单草稿（含 `warmup_max_missing_slots`、计算好的两个哈希与真实引用 SHA256），写新文件不覆盖，不改默认指针 |
| 输出 stdout（成功 exit 0） | — | `{"status":"ok","command":"research","run_id","report_dir","metrics_path","metrics_sha256","schema_version":"factor_research_report/v2","factor_count":int,"recompute_check_passed":true,"holdout_state","ap_consistency_status","gate_snapshot_path":str|null,"gate_snapshot_sha256":str|null,"candidate_manifest_path":str|null}`；若 `recompute_check` 失败 → 不发布，`exit 1` `recompute_check_failed` |

**（3）`qstock-factor apply --mode signal|backtest`** — 因子应用信号与双口径回测（应用层）

| 参数 | 必填 / 默认 | 语义与约束 |
|---|---|---|
| `--mode <signal\|backtest>` | **必填** | `signal` 产三层信号产物；`backtest` 产回测明细/净值/绩效/容量与主验收字段 |
| `--store-dir <path>` | 可选（同优先级） | 工件库根 |
| `--input-snapshot <path>` | **必填** | 冻结输入快照引用（显式，禁隐式最新） |
| `--factor-snapshot <snapshot_id 或路径>` | **必填** | 单一因子值快照；其 `input_data_version` 与 `--input-snapshot` 一致断言（不一致 `exit 1`）；清单 `factor_ids ⊆ snapshot.factor_ids` |
| `--factor-set-manifest <path>` | 可选，默认 `approved_default.json` | 配方清单；`draft`/`candidate` 必须显式传路径且产物标非默认候选；`main_acceptance_passed` 第 ⑤ 条核 `approved_default` |
| `--risk-model <risk_model_version>` | 可选，默认 null | **断言参数**：传了必须与清单 `risk_model_version` 一致，不等 `exit 1` `risk_model_mismatch` |
| `--strategy-params-file <path>` | 可选，默认 null | `strategy_params_v1` 参数覆盖 JSON（只含顶层键或完整子对象；加载校验与内置默认合并后的完整对象过 `strategy-params-v1.schema.json`） |
| `--start <YYYY-MM-DD>` / `--end <YYYY-MM-DD>` | `backtest` 必填（`signal` 不用 `--start`，用 `--as-of-date`） | 回测请求区间；默认性能评估起点仍按 `first_predictable_trade_date` 后首个可执行调仓日起算；触及 Holdout 未授权报 `holdout_sealed`（exit 1） |
| `--as-of-date <YYYY-MM-DD>` | `signal` 可选（默认输入快照最近已收盘共同交易日 `as_of_trade_date`） | 信号目标日期；默认要求为输入快照交易日历上最近已收盘交易日（§1.2 防线②），盘中/未收盘请求 `exit 1` `signal_target_not_closed`；历史 `--as-of-date` 属显式历史信号，产物打 `historical_signal_as_of=true` 与 `weight_stage` 规则标签 |
| `--as-of-open` | bool flag，默认 false | 仅 `--mode signal` 合法（用于 backtest `exit 2`）。开启后要求同传 `--open-input-snapshot`（缺则 `exit 2`），产出 `weight_stage="executable_at_open"` |
| `--open-input-snapshot <path>` | `--as-of-open` 时**必填**，其他时候默认 null | 开盘竞价后冻结输入快照引用（含当日开盘价与开盘掩码及 manifest SHA256；禁上游抓取；日期须等于信号 `t` 的下一交易日或显式开盘执行日） |
| `--portfolio-state <path>` | `signal` 可选，默认 null（null 时按全现金初始组合假设并披露） | 当前持仓与现金 JSON（`as_of_trade_date`, `cash`, `holdings:[{stock_code, qty_qfq_units}]`，闭合校验）；`backtest` 传则作初始持仓种子（非默认起点披露） |
| `--initial-capital <number>` | 可选，默认 `1.0` | 回测初始组合净值基数（固定快照记账尺度单位；收益/权重/换手与基数无关） |
| `--strategy-params-file` / `--delta-ind` / `--delta-style` / `--lambda-opt` / `--slippage-buy` / `--slippage-sell` / `--limit-detection-mode` / `--held-missing-alpha-policy` 等显式覆盖参数 | 可选，默认 null（null 用上一层值） | 显式 CLI 覆盖优先级最高（仅开放常用标量参数 + `--param KEY=VALUE` 通用点路径覆盖受 Schema 校验；实现若支持 `--param` 则其键必须在 Schema `properties` 白名单内，未知键 `exit 2`）；覆盖结果进 `override_diff` 与 `strategy_params_hash` |
| `--tc <float>` | 可选，默认 null | **仅对 `report_sim` 绑定模式合法**：传 `--tc x` 时要求 `--simulation-mode report_sim`（或参数解析结果为 report_sim），绑定 `λ_opt=TC, c_buy=TC/3, c_sell=2TC/3`（滑点 0）；**对 `tradable_sim` 传 `--tc` 一律 `exit 2` 参数错误**（`invalid_arguments`，保护 `λ_opt`/`c_exec` 解耦） |
| `--simulation-mode <tradable_sim\|report_sim>` | 可选，默认取策略参数 `simulation_mode_primary`（`"tradable_sim"`） | 设置 `simulation_mode_primary` 与 `cost_binding_mode` 一致性（若显式 `--simulation-mode report_sim` 未传 `--tc`，用参数 `report_tc_grid` 或当前 `lambda_opt` 对应 TC 作绑定基准并在 Run Manifest 记绑定参数） |
| `--scenario-matrix <default17>` | 可选，默认 null（单情景运行） | 仅 `--mode backtest` 允许；`default17` 一次运行 §5.8.2 全部 17 个标准情景（忽略单情景 `--lambda-opt` 等单情景覆盖或要求显式互斥，**定稿：`--scenario-matrix default17` 与单情景参数覆盖互斥，同传 `exit 2`**，矩阵参数完全按预注册表） |
| `--unseal-id <U>` | 可选，默认 null | backtest 触及 Holdout 时的合法解封授权 ID（§4.13/§4.13.3） |
| `--require-main-acceptance` | bool flag，默认 false | true 时若 `main_acceptance_passed=false` → `exit 1`、`error_kind="main_acceptance_not_met"`；false 时 `main_acceptance_passed=false` 正常发布并 `exit 0` |
| 输出 stdout（成功 exit 0） | — | signal：`{"status":"ok","command":"apply","mode":"signal","run_id","application_dir","summary_path","weight_stage","solver_status","skip_reason","non_default_factor_set":bool,"main_acceptance_passed":bool,"acceptance_block_reasons":[...],"recompute_check_passed":bool}`；backtest 增加 `"annual_excess_arithmetic"`, `"ir"`, `"max_drawdown_excess"`, `"forced_hold_ratio"`, `"main_acceptance_passed"`, `"acceptance_block_reasons"`, `"severe_warnings"`, `"scenario_matrix_dir": str|null` |

#### 6.2.2 `inspect` 子命令（纯读，零写、零锁写状态——只读共享锁或不加写锁但读一致快照）

| 参数 | 必填 / 默认 | 语义与输出（stdout 一个 JSON） |
|---|---|---|
| `--store-dir <path>` | 可选（同优先级） | 工件库根；不存在或为空库时返回合法空结构 `status:"ok"` 与各集合 `[]`（不自动建目录写文件） |
| `--snapshot-id <id>` | 可选 | 查看单个因子值快照详情（`materialization_key`、重算核验结果 `integrity_ok`、文件 SHA 复核布尔、行数/日期/因子覆盖率、`factor_ids`） |
| `--factor-set-id <id>` / `--factor-set-version <v>` | 可选 | 查看指定清单（不指定 version 时列出该 id 全部版本）或默认列出注册表全部清单摘要 |
| `--run-id <run_id>` | 可选 | 查指定研究/应用/物化运行的 Run Manifest、`receipt.json` 状态与文件 SHA 复核摘要 |
| 默认（无任何过滤参数） | — | 一次返回全库视图：`{"status":"ok","store_root","approved_default":<指针内容与解析核验>|null,"factor_sets":[{factor_set_id, factor_set_version, approval_status, manifest_hash, external_input_status, factor_count}] ,"factor_snapshots":[{snapshot_id, factor_count, row_count, date_start, date_end, size_bytes, materialization_key}],"derived_inputs":[...],"runs_summary":{"total", "succeeded", "failed"}, "disk_usage_bytes":{"factor_values":...,"derived_inputs":...,"reports":...,"applications":...,"runs":...,"total":...},"references":{"<snapshot_id 或文件引用>":{"referenced_by":[...],"ref_count":int}},"holdout":{"holdout_state","holdout_ledger_sha256","event_count"},"warning_notes":["本地文件账本只防并发/误改，不防有磁盘权限者恶意篡改"]}` |

`inspect` 只读：不写 `run_manifest`、不写 receipt、不改账本、不加排他写锁（可用只读共享锁避免读到正在原子替换的瞬间，但所有正式文件都是原子 rename 替换，直接读也是完整文件）。

#### 6.2.3 `error_kind` 完整词表与退出码映射（进 `qstock-factor-contract.json`）

| 退出码 | `error_kind`（stdout 错误 JSON 固定字段值） | 触发场景 |
|---|---|---|
| 2 | `invalid_arguments` | argparse 缺必填/未知参数/类型错；`tradable_sim` 传 `--tc`；`--open-input-snapshot` 缺失于 `--as-of-open`；`--all-factors` 与 `--quantile-factors` 互斥同传；`--scenario-matrix` 与单情景覆盖互斥；`--param` 未知键 |
| 2 | `strategy_params_invalid` | `--strategy-params-file` 或合并结果不通过 `strategy-params-v1.schema.json` / λ 腿不相容 / 非有限值（非 `--tc` 解耦冲突外） |
| 2 | `research_config_mismatch` | `apply` 覆盖 `T`/`K_max`/`min_cross_section_n`/`min_joint_residual_df`/`rebalance_phase_anchor_date` 与清单不一致 |
| 2 | `future_function_time_config` | 请求 `open` 价格配 `fac_shift`/`execution_lag_open_bars=0`、时间窗区间倒置 |
| 1 | `manifest_schema_invalid` | Factor Set Manifest 不通过 JSON Schema 或跨字段不变量（含禁 sign 键、report191 身份破坏） |
| 1 | `manifest_hash_mismatch` | `manifest_hash` 或 `research_config_hash` 重算不符（含旧预览未迁移文件） |
| 1 | `factor_set_version_conflict` | 同 `(factor_set_id, factor_set_version)` 配方已存在且内容不同 |
| 1 | `no_approved_default` | 缺省 `--factor-set-manifest` 时默认指针不存在或指向文件无效 |
| 1 | `approved_default_gate_failed` | 审批/设默认门禁失败（非 ready、缺 gate 快照、`X_style` 未物化、Holdout broken 等） |
| 1 | `input_snapshot_not_ready` | 输入快照 manifest 缺失、未封板、窗口不完整、必需外源段未 ready |
| 1 | `input_snapshot_integrity_error` | 输入快照文件缺失或 SHA256 与 manifest 不符 |
| 1 | `external_input_blocked` | 运行实时复核发现 A30 FF3/基准等必需外源 staging 当前 `blocked_on_external_input` 或 Alpha30 目标要求外源不可用（`report191` 默认门禁） |
| 1 | `partial_snapshot_forbidden` | 正式 `research`/`apply`/`approved_default` 审批尝试使用 `partial_test_mode=true` 快照 |
| 1 | `snapshot_not_found` | `--factor-snapshot` 指定 ID 不存在 |
| 1 | `snapshot_integrity_mismatch` | 因子值快照文件 SHA256/`materialization_key` 不符、未封板损坏或目录前缀碰撞完整键不同 |
| 1 | `factor_not_in_snapshot` | 清单 `factor_ids` 包含因子快照 `factor_ids` 之外的因子 |
| 1 | `input_data_version_mismatch` | 因子值快照与输入快照 `input_data_version` 不一致，或 `X_style`/`FF3` 水位与要求不满足 |
| 1 | `recursion_anchor_violation` | `SELF` 递推未按 `2010-12-22` 锚顺序恢复或检查点哈希不符 |
| 1 | `risk_model_mismatch` | `--risk-model` 与清单 `risk_model_version` 不一致，或 `style_columns` 与预设不符 |
| 1 | `style_snapshot_not_materialized` | `apply` LP 所需 `style_snapshot_ref` 只指向规格占位索引或 `X_style` 段文件缺失/SHA 不符（`approved_default` 审批场景返回 `approved_default_gate_failed` 或本码，统一审批返回 `approved_default_gate_failed` 并在 message 写明本原因） |
| 1 | `benchmark_constraints_unavailable` | `apply --mode signal` 基准 `b` 达 L4 不可用（fail closed 不产权重文件） |
| 1 | `signal_target_not_closed` | `apply --mode signal` 未显式历史日期且目标日未收盘/非最近已收盘交易日 |
| 1 | `ap_commit_mismatch` | AP venv 内安装 commit 与 `alphapurify.lock.json` 不一致（无 `ap_source_override` 正式运行时） |
| 1 | `ap_lock_invalid` | `alphapurify.lock.json` 字段非法或 `requirements_lock_sha256` 与实际 lock 文件不符 |
| （辅助降级，不退出非零） | `degradation_kind` 枚举值：`ap_ic_only_unavailable`、`ap_ic_only_timeout`、`ap_quantile_html_partial_timeout`、`preprocess_x_style_missing` | AP `ic_only` 或 `quantile_html` 非零退出/超时：主报告自研口径照常完成，`recompute_check` 通过则正常发布 `exit 0`；对应辅助字段为 `null` 并写 `skipped_reason`、`metrics.json` 记 `ap_consistency_status="not_run"`（若部分因子 IC 完成则其余记 null 并在头部显著警告 `ap_ic_only_partial`），同时在 `summary.json`/warnings 列表写上述 `degradation_kind` 与失败 stderr 摘要。`pin` 自检失败（上一条 `ap_commit_mismatch`/`ap_lock_invalid`）不允许降级，恒 `exit 1` |
| 1 | `holdout_sealed` | 未授权回测/研究请求触及 Holdout 指标区间，或 `materialize` 未授权请求 Holdout 窗 |
| 1 | `holdout_broken` | 目标 Holdout 状态 `broken` 下请求 Holdout 指标 |
| 1 | `holdout_already_unsealed` | `unsealed_once` 后请求重算 Holdout 指标（而非合法原封引用） |
| 1 | `unseal_grant_invalid` | 带 `--unseal-id` 但 ID 不存在、哈希与清单/`research_config` 不一致或不属于当前状态允许执行的授权 |
| 1 | `ledger_integrity_error` | `holdout_ledger.jsonl` 损坏、`event_seq` 断号/重复或排他锁超时失败 |
| 1 | `recompute_check_failed` | 研究或回测独立重算未通过（恒不原子发布，`exit 1`） |
| 1 | `main_acceptance_not_met` | 传了 `--require-main-acceptance` 且 `main_acceptance_passed=false`（完整性过可发布供审计但 exit 1） |
| 1 | `store_root_invalid` | `<store_root>` 解析在 git 工作区内、权限不可写（写命令）或跨文件系统无法原子 rename |

> 契约纪律：代码中维护单一常量映射 `ERROR_KIND_TO_EXIT_CODE: dict[str, int]`（只收 exit 1 与 exit 2 的 `error_kind` 行），辅助降级码单独放 `DEGRADATION_KINDS` 常量（不属 `error_kind`，不影响 exit 0）。两者连同 `exit_codes` 一起原样写入 `docs/contracts/qstock-factor-contract.json` 并做单测断言「每个 `error_kind` 恰好映射一个退出码、不在表中出现的字符串禁止作为 `error_kind` 输出」。argparse 错误统一捕获转 `invalid_arguments` + `exit 2` 输出 JSON。

### 6.3 独立外部契约快照 `docs/contracts/qstock-factor-contract.json`（不改现役 39/21 快照）

- 新文件 `docs/contracts/qstock-factor-contract.json`，结构与现役 `qstock-external-contract.json` 风格保持一致（顶层如 `{"schema_version": "qstock-factor-contract/v1", "issue": <实施票号>, "cli": {"entry_point": "qstock-factor", "command_count": 4, "commands": [...]}, "error_kinds": {...}, "exit_codes": {"ok":0,"gate_or_business_error":1,"invalid_arguments":2}, "artifact_schema_versions": {...}}`），其中 `commands` 每项含 `name`、`mode` 枚举（若 `apply`）、参数列表（`flag`、`type`、`required`、`default`、`choices`/`help` 摘要）、`outputs_schema` 标识。参数细节由 `qstock_factor.cli` 的真实 parser 元数据反射生成（避免手写文档与 parser 漂移）。
- 新脚本 `scripts/qstock_factor_contract.py` 提供 `capture`（从真实 parser 生成快照）与 `verify`（比对当前 parser 与快照一致，不一致非零退出）两种模式（与 `scripts/qstock_external_contract.py` 同模式）。黑盒测试放 `tests/factor/test_qstock_factor_contract.py`（或跨进程契约测试放 `tests/integration` 但不 import `qstock_cli` 写侧）用真实 `subprocess` 调 `qstock-factor --help` / 各子命令 `--help` 与几个负例参数（如 `tradable_sim --tc` exit 2 且 stdout 是合法 JSON）校验契约快照与退出码。
- **绝对边界**：不修改 `docs/contracts/qstock-external-contract.json`（保持执行时 main 的 39 CLI / 21 MCP 快照原样通过其原有 `scripts/qstock_external_contract.py verify` 与 `tests/integration/test_external_contract.py`）；不给 MCP 加任何工具（`tests/mcp` 工具数断言零改动）；不向 `qstock-scheduler` 加子命令（`scheduler.py` 子命令集合零改动）。
- `pyproject.toml` 中 `package-data` 增加 `"qstock_factor" = ["data/*.json"]`（3 份 `gtja191_v1` 冻结 JSON 与 4 份 JSON Schema **全部平铺放在 `src/qstock_factor/data/`**，代码统一经 `importlib.resources.files("qstock_factor").joinpath("data", name)` 加载，不另建 `schemas/` 目录以免漏进 wheel），`test_console_scripts_and_package_data_follow_the_three_packages` 相应更新为四包断言（保留原函数名或改名同步引用——函数名可直接改为 `test_console_scripts_and_package_data_follow_the_packages` 因无外部 import 依赖，搜索确认后干净改名）。

### 6.4 新 agent skill：`skills/factor-selection`（方法论 skill，#406 §五）

- **分类与触发**：扩展定义后的**方法论 skill**（`CONTEXT.md`「方法论 skill」已更新计算后端可为领域固定批引擎；「工具函数 skill」「编排 skill」原定义不动）。**触发方式：首版仅用户手动触发**——用户明确要求「跑 Alpha191 因子研究 / 本地因子筛选 / 生成因子选股信号或调仓方案 / 跑因子回测」时，agent 加载 `skills/factor-selection` 执行；`daily-review`、`sepa`、`limit-up-analysis` 三个编排 skill **不修改**、不自动调起它。
- **目录结构**：`skills/factor-selection/`：
  - `SKILL.md`：方法论框架、输入/门禁清单、触发条件、标准工作流、三层产物解读规则、强制披露模板与「非投资建议」边界。
  - `scripts/factor_task.py`：**只做参数校验、调用 `qstock-factor` 子进程（或调外部快照准备说明检查）与结果文件路径汇总排版**。严禁在 skill 脚本里重实现因子公式、IC、回归、LP，严禁 `psycopg2`/数据库连接、严禁证券 HTTP 抓取、严禁调 MCP 行情工具拼截面（skill 脚本本身不跑 MCP client）。
  - `templates/report_outline.md`：解读模板（含 #405 §3.2 全部强制披露与 #406 口径分层表）。
  - `tests/` 或仓库 `tests/factor` 中的 skill 离线测试（用 fake `qstock-factor` 可执行脚本测参数透传、非零 exit code 处理与输出汇总，不触网不触 PG；若放 `skills/factor-selection/tests/` 按 indicator-tools 先例单独跑 `.venv/bin/pytest skills/factor-selection/tests/`，不污染 `tests/` 六/七套件门禁）。
- **标准 5 步流程（写进 `SKILL.md`）**：
  1. **检查现状（只读）**：先跑 `qstock-factor inspect --store-dir <dir>`（与 `inspect --snapshot-id` / `--factor-set-id`）核对：所需因子输入快照是否显式可用且 ready、`factor_ids` 是否被因子值快照覆盖、Factor Set 的 `approval.status` 与外源 `external_input_status`、A30 FF 就绪、`X_style` 是否已物化（若准备跑 `apply`）、Holdout `holdout_state` 与近期账本事件。缺输入快照时给出**外部数据准备入口说明**（D0 外部采集/导出工具与授权要求），**绝不自行抓数、不直连 PG、不用 MCP 行情工具拼截面**。
  2. **确定显式参数**：与用户确认或按用户已给参数确定 `--store-dir`、显式 `--input-snapshot`、显式 `--factor-snapshot`；`--factor-set-manifest` 只有用户明确要跑默认集时才可省略走 `approved_default.json`（若要跑候选必须显式给路径并在解读首屏声明非默认候选）。若用户请求本地筛选，带 `--run-selection-rule local_screen_abs_ir_v1`（必要时 `--emit-candidate-manifest` 到用户指定的新路径）并明确说明产出只是候选 `draft`/`candidate`、**不会切换默认**。
  3. **调起固定 CLI**：用子进程调用 `qstock-factor materialize | research | apply ...`，必须显式传 `--store-dir` 与全部显式快照/manifest 路径；设置合理子进程超时并原样收集 stdout JSON 与 exit code，不解析 stderr 文本猜结果。
  4. **核验机器门禁**：非零 exit code 必须如实报告 `error_kind` 与 `message` 并停止后续自动步骤（特别是 `holdout_sealed`、`recompute_check_failed`、`style_snapshot_not_materialized`、`main_acceptance_not_met`），绝不通过改参数绕过 Holdout 或删快照重试洗白。exit 0 时检查 `recompute_check_passed == true`，若 `main_acceptance_passed == false` 必须逐条展示 `acceptance_block_reasons` 而非只说「回测完成」。
  5. **方法解读与披露**：读落盘 `report.md`/`metrics.json`（研究）或 `summary.json`/`report.md`（应用）做方法层解读。模板必须包含：因子集/公式/风险模型版本与哈希、代理与全截面裁剪清单（分析师 3 小类缺失权重、银行 `LD` DTOA 承载披露）、价格口径与 `execution_lag_open_bars`/`holding_bars`（明确写 1 与 2 而非只写 T+2）、Universe 排除与退市幸存者动态页脚（`universe_includes_delisted` 两套文案之一）、非 PIT 局限（行业 vintage/qfq 锚/财报重述观测状态）、Holdout 状态与「非投资建议」、以及 #406 **口径分层表**（「报告主裁决 / 自研对照 / AP `ic_only` / AP `preprocess_sensitivity` / AP `quantile_html`」）。对 `tradable_sim` 主验收与 `report_sim` 参照严格分开表述，附 `forced_hold_ratio` 与主动换手说明；若 `severe_warnings` 非空首屏展示。
- **`conclusions` 持久化口径**：**首版完全不写 `conclusions`（含 skill），也不写 `collection_log`**。因子域产物持久化真源就是 `<store_root>` 内 Parquet/JSON/Markdown + manifest/SHA256。未来若有跨域 agent 摘要沉淀刚需，须另立决策票评估只读桥或显式结论写入，不在首版借 MCP `save_conclusion` 绕过。
