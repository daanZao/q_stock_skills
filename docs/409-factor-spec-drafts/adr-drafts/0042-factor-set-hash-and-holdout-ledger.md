# ADR 0042：Factor Set Manifest 不可变内容哈希边界与 Holdout 解封账本契约

> 草案文件（#409 同步工件草案）。终审通过后目标路径 `docs/adr/0042-factor-set-hash-and-holdout-ledger.md`。

Status: Proposed
Baseline: 0.1.0rc1
Map: #394
Draft-task: #409
Sources: #405 Resolution §4/§5/A.3、#406 §三.2/§三.3、#408 §一.1/§四.1（对 #405 的已生效修订）

## Context

Factor Set Manifest 同时被研究命令、应用命令、人工审批与回测审计引用。若把 `approval`（状态/批准时间）或每日行情哈希放进内容哈希，会出现「审批一次哈希变一次（自指失效）」或「每天行情更新都要重批 report191」的悖论。反之若哈希载荷字段可写可不写（如 `exclusion_reason` 省略或写 `null`），同一逻辑配置会产生两个不同哈希。

地图 R2-Q6/Q7 要求 Holdout（2022-01-04 起）只解封验收一次，且不能靠失败重试或换参数洗白。#405 给出了纯函数状态机，#408 又把窗口规则修订为 `T + K_max` 扫描（新增 `warmup_max_missing_slots`）并要求 `apply --mode backtest` 共用同一账本（防应用层绕过封存）。

## Decision

1. **内容哈希精确载荷**：
   - `research_config_hash` = canonical JSON SHA256，载荷恰为 12 个键：`{residual_scale_mode, winsorize_mean_3sd, min_cross_section_n, min_joint_residual_df, factor_return_lookback_T, warmup_max_missing_slots, execution_lag_open_bars, holding_bars, rebalance_phase_anchor_date, industry_columns, risk_model_version, style_columns}`，其中 `winsorize_mean_3sd` 恒按 `residual_scale_mode == "spec_recommended_zresid"` 派生（不要求 Manifest 顶层另存该布尔字段）。
   - `manifest_hash`：从完整清单对象剔除顶层 `approval` 与 `manifest_hash` 后深拷贝，`factor_ids` 强制按数字编号升序规范化，按 `json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)` 编码 UTF-8 计算 `"sha256:" + hex`。
   - **显式默认值不省略（消除哈希二义）**：`factor_set_manifest/v1` Schema 顶层 34 个字段、`selection` 全部 5 个子键、`approval` 全部 4 个子键均列入 `required`（无值写 `null`、空列表写 `[]`），`additionalProperties: false` 全对象层闭合。加载器先按 Schema 校验再重算 `research_config_hash` 与 `manifest_hash`，任一不等即 fail fast。
2. **禁方向乘子与身份不变量**：Manifest 顶层与嵌套一律禁止 `sign`、`direction`、`direction_multiplier`、`direction_overrides` 等符号乘子字段（由全层 `additionalProperties:false` + 递归键扫描双保险）。方向由冻结公式 AST 与 `mean(f_k)` 原值符号表达。`factor_set_id == "report191"` 当且仅当全集语义：`factor_ids` 恰为按数字升序的全部 191 ID、`excluded_factors=[]`、`exclusion_reason=null`、`selection_source="report191"`、`screening_window=null`；不另存 `approved_default` 布尔字段（只用 `approval.status` 三态）。
3. **注册表与审批原子迁移**（落点按 #406）：`<store_root>/factor_sets/<factor_set_id>/<factor_set_version>.json` 配方字段不可变（同路径已存在时若内容哈希不同拒绝覆盖，须递增 `factor_set_version`）；`approval` 迁移原子更新 JSON 文件并追加 `<store_root>/registry/approval_audit.jsonl`（before/after/批准人/时间/原因），审计日志不改 `manifest_hash`。
   - 全局唯一默认指针 `<store_root>/registry/approved_default.json`：在排他文件锁内先执行全量门禁校验，再写临时文件 + `os.replace` 原子替换。`approved_default.json` 指向的文件 `approval.status` 必须为 `"approved_default"`；任一时刻全局最多一个生效默认指针。
   - `approved_default` 必要门禁（全部机检通过）：`external_input_status == "ready"`（运行入口每次仍实时复核 staging）；`gate_metrics_snapshot_ref` 非空且 `excluded_holdout=true`、`evaluated_window.end <= "2021-12-31"`；`style_snapshot_ref` 指向已物化 `X_style` 载荷索引（见 ADR 0043）；`excluded_factors` 非空时 `exclusion_reason` 不得为临时外源不可用原因；目标 Holdout 状态 `!= "broken"`（若已 `unsealed_once`，须在 `approval_note` 显式说明未读取破封指标或引用专门默认切换决策链接）。候选集切默认还必须另有用户显式拍板记录。
   - `draft`/`candidate` 只能经显式 `--factor-set-manifest <path>` 传入（仅 `apply` 等非默认运行，产物打非默认标识）；只有 `--factor-set-manifest` 一个参数允许省略并回退解析 `approved_default.json`（其他输入/因子值快照引用禁止隐式取「目录里最新」）。
4. **Holdout 账本物理契约**：`<store_root>/ledgers/holdout_ledger.jsonl`——append-only、单写者排他锁、每次追加写后 `fsync`、历史行禁止修改或删除；`event_seq` 从 1 严格连续递增；每次操作后重算全文件 SHA256 记入报告 `holdout_ledger_sha256`。账本文件与 `approval_audit.jsonl` 永久保留、绝不清理。
   - 每条事件公共必填字段：`event_seq`（int）、`event_type`、`unseal_id`、`holdout_window: {start, end}`（ISO 日期）、`factor_set_manifest_hash`、`research_config_hash`、`created_at`、`run_id`。附加字段按 `event_type`：
     - `unseal_granted`：`approved_by`、`approved_at`、`approval_issue`（string|null）；一个 Holdout 域最多 1 条。
     - `unseal_completed`：`metrics_artifact_path`、`metrics_artifact_sha256`、`metrics_file_sha256_list`、`completed_at`；同一 `unseal_id` 最多 1 条，且两个哈希必须与对应 `unseal_granted` 完全一致。
     - `unseal_failed`：`failed_at`、`failure_reason`、`partial_metrics_written`（bool，由运行器如实记录是否已写出任何含 Holdout 指标的文件，含 `.tmp` 半成品文件）；禁止篡改。
   - 窗口判定按**区间交集（overlap）**：凡事件 `holdout_window` 与目标 `holdout` 窗口相交即视为触碰同一 Holdout 域，防止把窗口起点后移一天洗白状态。账本外产物对账索引 `<store_root>/registry/output_index.jsonl`（每次发布报告/回测产物追加一行 `{path, manifest_hash, research_config_hash, contains_holdout_metrics, holdout_window, created_at}`），供纯函数第 ⑤ 条核对「无合法 `unseal_id` 链但目录中存在含 Holdout 指标产物」。
5. **状态推导纯函数（自上而下取第一条命中）**（完整条件表在主 Spec §Holdout 账本，逐字实现 #405 §5.3）：
   - 优先级 1 → `broken`：① 相交 `unseal_granted >= 2`；② 同 `unseal_id` 下出现哈希与授权不一致事件或 `unseal_completed >= 2`；③ `partial_metrics_written=true` 的失败后同 `unseal_id` 又出现 `unseal_completed`；④ 无对应 `unseal_granted` 的 `unseal_completed`；⑤ 对账发现账本外含 Holdout 指标产物。
   - 优先级 2 → `sealed`：未命中 1 且 `unseal_granted == 0`（`sealed_blocked`，禁止读取 `>= holdout.start` 收益标签，holdout 指标全 null，`holdout_metrics_included=false`）。
   - 优先级 3 → `unsealed_once`：恰 1 个 `unseal_granted` 且已有对应 `unseal_completed`：账本原授权已消费，**任何运行不得重新计算 Holdout 指标**（同 hash 也不重跑）；只有原封引用产物 A（读取账本登记路径并核 SHA256 一致，且当前清单/研究哈希与授权一致）才可在展示副本中填 `holdout` 数值并置 `holdout_metrics_included=true`、`unseal_run_id` 写原 run_id；其他清单报告 holdout 全 null 并写 `global_holdout_state_note`。
   - 优先级 4 → `sealed`（授权未消费）：恰 1 个 `unseal_granted`、无 `unseal_completed`、无 `partial_metrics_written=true` 失败：仅显式携带 `unseal_id=U` 且自身两个哈希与授权完全一致时以 `unseal_once_granted` 执行这一次验收并追加 `unseal_completed`；失败重试前必须先追加 `unseal_failed(partial_metrics_written=false)` 并沿用同一 `U`；未带 `U` 的普通请求按 `sealed` 阻断。
   - 优先级 5 → `broken`：恰 1 个 `unseal_granted`、无 completed，但存在 `partial_metrics_written=true` 失败（同优先级 1 规则）。
   - 报告 `metrics.json.holdout` 12 个字段由加载器/写出器重算推导，禁手填；`broken` 时常规报告禁止输出 Holdout 指标，仅 `report_kind="broken_audit"` 可汇总账本索引且头部红字披露。
6. **研究与回测共用同一账本**（#408 修订）：`qstock-factor apply --mode backtest` 若请求区间与 `holdout` 相交，未带合法 `unseal_id` 时 fail closed：`exit 1`、`error_kind="holdout_sealed"`，不静默输出 Holdout 段指标、不原子发布结果目录。
7. **诚实安全边界声明**：本地文件排他锁、append-only 与 SHA256 只能防并发冲突、意外误改和无组织绕过，**不能抵御拥有磁盘写权限者的恶意篡改**（恶意改账本是运维审计与人员纪律问题，不宣称密码学防篡改）。所有引用跨文件哈希统一写 `"sha256:<64hex>"`。

## Considered Options

- **全部字段（含 `approval` 与行情 `input_data_version`）进 `manifest_hash`**：看似严格，实际审批写入造成自指哈希变化、每日除权追加使 `report191` 天天需要重批；否决。
- **哈希字段允许省略**：`exclusion_reason` 省略与写 `null` 产生不同哈希，跨语言实现易踩坑；本 ADR 用全量 `required` 显式 null 消除该二义。
- **按「成功完成次数 ≥1」判破封，允许失败后直接重跑**：无法区分「尚未写出任何文件」与「已看过部分结果再重跑」，留下挑好看样本外的漏洞；故引入 `partial_metrics_written` 与账本外产物索引对账，一旦泄漏即判 `broken`。

## Consequences

- 配方哈希稳定可寻址，审批状态迁移与配方不可变性解耦；`#456` 预览中实测改 `approved_at` 两次运行 `manifest_hash` 不变已验证该性质。
- 实现与运维成本增加：写 Holdout 产物必须区分临时文件是否已落盘（`partial_metrics_written`），并维护输出目录全量索引对账；任何异常退出都必须谨慎按「可能已落盘」原则处理（若无法证明未落盘，记 `partial_metrics_written=true` 保守判破封，不冒险洗白）。
- `warmup_max_missing_slots` 进入 `research_config_hash` 意味着修改窗口容错参数即改变研究配方哈希，旧授权 `unseal_id` 自动失效（防换窗口规则重跑洗白 Holdout）。
