# ADR 0041：因子值不可变 `materialization_key` 快照、固定分片布局与三类清单分层

> 草案文件（#409 同步工件草案）。终审通过后目标路径 `docs/adr/0041-immutable-factor-value-snapshots-and-run-manifests.md`。

Status: Proposed
Baseline: 0.1.0rc1
Map: #394
Draft-task: #409
Sources: #402 §5、#405 §1/§4.2、#406 Resolution §二/§四.3、#454/#455/#413 实证

## Context

`formula_version = "gtja191_v1"` 只标识公式定义与算子语义，不足以唯一确定一份因子值面板：同一份 AST 在不同行情快照水位、复权乘数 `m_t` 来源、非 PIT 锚水位、Universe 规则、FF/基准外源绑定、`SELF` 递推锚点与引擎版本下会产生不同数值。`stock_daily_qfq` 又是随新除权事件重锚的非 PIT 可变视图（ADR 0021），若用公式版本直接做目录名，重抓或重锚后原地覆盖会让历史报告失去可复算输入；若每次除权都递增 `formula_version` 又会使公式身份失去意义。

同时「配方审批」「单次运行输入水位」「AP 桥批次自检」是三种不同生命周期对象；#402 交接时曾把 `input_data_version` 列入 manifest 交接项，#405 已明确它只进 Run Manifest 而不进 Factor Set Manifest。

## Decision

1. **三类清单严格分层，不得互代**：
   - **Factor Set Manifest（`factor_set_manifest/v1`）**：配方与审批契约。绑定 `formula_version`/`formula_set_hash`、`operator_config`、`recursion`、`filter_history_start`、`external_input_binding`、`industry_columns`/`style_columns`、研究配置与哈希、`universe_rule_version`、外源引用与 `approval`。**不含**每日变化的 `input_data_version`。
   - **Run Manifest（`runs/<run_id>/run_manifest.json`，启动写入后不可修改）**：运行与执行上下文。记录 `run_id`、`run_kind`（materialize/research/apply_signal/apply_backtest）、`factor_set_manifest_hash`（路径 + SHA256）、`input_data_version`（输入快照 manifest 内容字段——文件 SHA256、行数、窗口、Universe 规则、qfq/`m_t` 锚水位——剔除时间戳后的 canonical JSON SHA256）、实际消费的 FF 各分段文件 SHA256 列表与 `style_snapshot_ref` 各分段 SHA256 列表、实际 `recursion` 起点/检查点哈希、`materialization_key`、完整解析参数快照与覆盖差异（`strategy_params_hash`、`override_diff`）、代码版本（git commit SHA / `engine_version`）、命令行参数摘要与 `created_at` 起止边界。完成状态与输出文件 SHA256 写 `runs/<run_id>/receipt.json` 和快照目录内的 `manifest.json`。
   - **AP 桥批次任务清单与导出 manifest**：只服务导出/桥自检（行数、列哈希、`fill_nan` 断言、批次状态），不充当上述两者。
2. **`materialization_key` 精确定义**：
   对以下 **9 个键**组成的 canonical JSON 对象计算 `"sha256:" + sha256_hex`（与 #406 Resolution §二的键集一致，`external_input_binding 相关槽位` 具体化为下述 `external_factor_binding` 4 键）：
   - `factor_ids`（按数字编号升序的字符串数组，如 `["Alpha1", ...]`）
   - `formula_set_hash`
   - `op_semantics_version`
   - `input_data_version`
   - `universe_rule_version`
   - `external_factor_binding`：`external_input_binding` 中影响原始因子值的槽位子集 `{bench_index_code, ff_spec_version, ff_params_hash, ff_parquet_sha256}`（`beta_market_index_code` 只服务风险模型 BETA，不进原始因子值键）
   - `recursion`（冻结递归快照）
   - `filter_history_start`
   - `engine_version`（因子计算引擎语义版本字符串，绑定主 Spec §价格尺度规则版本与 DSL 求值器版本；任何改变原始因子输出的引擎行为修正（含价格尺度策略变化）均须递增它，防止同 key 不同输出）
3. **物理布局与 `snapshot_id`**：
   - 路径 `<store_root>/factor_values/snapshots/<snapshot_id>/`，`snapshot_id` 取 `materialization_key` 去掉 `sha256:` 前缀后的**前 16 位小写 hex**；快照 `manifest.json` 保存完整 `materialization_key`，加载时强制核对完整键与 `factor_ids`（16 位目录碰撞但完整键不同则拒绝写入并报错，不覆盖）。
   - 宽表分区：`values/shard=Alpha001_032/year=YYYY.parquet` 形式固定 6 分片，分片范围固定为 `001–032`、`033–064`、`065–096`、`097–128`、`129–160`、`161–191`（每片 ≤32 个因子列）。宽表列 = `trade_date`（`date32`）+ `stock_code`（`string`）+ 本分片属于本快照 `factor_ids` 的因子列（按编号升序，`float64`）；空分片（本次快照在该区间无因子）不产生 Parquet 文件并在 `manifest.json.files` 中不列出。行按 `(trade_date, stock_code)` 排序。
   - 快照 `manifest.json` 记录：`snapshot_id`、`materialization_key`、`materialization_key_payload`（完整参与哈希对象）、`factor_ids`、各分片文件相对路径/行数/最小最大日期/SHA256、Parquet schema 哈希、`run_id`、`sealed_at` 与 `partial_test_mode: false`（正式快照恒 false）。**首版禁止跨快照拼接因子列**：一次研究/应用运行只能消费单一 `snapshot_id` 的因子列（若需跨版本对比须分两次运行分别读取再在外层比较）。
   - 读取主路径为截面列投影（`columns=[trade_date, stock_code, *factor_ids]`）；单票时序用 Polars lazy `scan_parquet` 谓词下推，不建逐票文件副本。首版以 Polars 读写为主，DuckDB 非强制依赖。
4. **幂等、续跑与递推恢复**：
   - 已封板快照禁止原地覆盖。同 `materialization_key` 快照已存在且全部文件 SHA256 复核通过 → 幂等命中直接复用（`reused=true`），不重写文件；若目录存在但未封板或哈希不符 → 拒绝复用并报 `snapshot_integrity_mismatch`（不静默覆盖）。
   - 未完成物化只在 `runs/<run_id>/staging/` 内按同一 `materialization_key` 续跑（分段/分批临时产物须带键前缀与哈希校验），输入漂移即拒绝混写；封板通过临时目录 + 原子 rename 落位。研究/应用报告同样先写 `<store_root>/reports/.tmp-<run_id>/` 或 `<store_root>/applications/.tmp-<run_id>/`，`recompute_check.passed=true` 后才原子 rename 为正式 `<run_id>` 目录。
   - `SELF`（Alpha143）即使 `--start` 晚于 `2010-12-22`，也必须从固定锚点 `2010-12-22`（`init_value=1.0`、`schedule="sequential_daily"`）或经 SHA256 校验且记录完整锚点前缀哈希的状态检查点顺序恢复；停牌延续上一有效状态、晚于锚点上市的股票在各自首个有效计算日以 `1.0` 初始化（#402 契约）。禁止把单次 `--start` 当新初值日、禁止乱序跳算。Alpha149 `FILTER` 绑定 `filter_history_start='2010-12-22'` 与 compact 参数。
5. **推进输入的分段一致性（#406 对 `ff_parquet_sha256`/`style_snapshot_ref` 的解释）**：Factor Set Manifest 中的 `ff_parquet_sha256` 绑定**不可变基线前缀分段**文件哈希（首次物化前冻结）；后续交易日新增 FF 数据写入新不可变分段文件并在 Run Manifest 记录本次实际消费的**全部分段哈希列表**（不回头改前缀文件哈希，故日常追加不冲掉配方哈希）。修改 FF 构建规格或已冻结基准标的身份仍按 #402 递增 `formula_version`。

## Considered Options

- **PG 因子大表（`stock_factor_value` 按股×日×因子）**：便于 SQL 查询，但 191 因子 × 数千日 × 数千股达数十亿行，写放大与除权锚重算成本巨大，且违背 ADR 0021 非 PIT 视图不可当稳定输入的事实；用户基线 R2-Q2 已拍 Parquet。
- **以 `(formula_version, trade_date)` 原地更新宽表**：实现简单，但重抓/除权后历史报告无法重算，直接破坏 #405 Run Manifest 与 `recompute_check`。
- **允许跨快照拼接各因子最新列组成 `report191`**：看似省磁盘，但 191 列来自不同行情水位/除权锚，`RANK` 分母与联合截面失去一致性，#406 明令禁止。

## Consequences

- 任一报告或信号都可凭 `factor_set_manifest_hash + materialization_key + input_data_version + 文件 SHA256` 精确重放；日常行情追加只产生新快照与 Run Manifest，不触发 `report191` 重新审批。
- `snapshot_id` 只用 16 hex 前缀要求加载器每次核对 manifest 内完整 64 hex `materialization_key` 和文件哈希（本 ADR 已强制），实现者不得把目录名本身当完整哈希。
- 已封板快照默认全保留不自动清理，长期磁盘占用随行情水位重跑次数线性增长；靠 `inspect` 磁盘/引用视图与人工手册清理控制（首版无自动 `prune` 命令）。
