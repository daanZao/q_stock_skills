# `qstock-factor` 命令行、HITL 审批、Holdout 解封与安全清理手册

> **适用范围与诚实边界（先读）**
> - 本手册覆盖 Spec #459 独立因子域第四包 `qstock_factor` 的命令行批引擎（`materialize` / `research` / `apply` / `inspect`）、HITL 清单注册与默认指针审批、Holdout 一次性解封授权、安全清理与可选外部调度前置条件。
> - **当前交付状态**：CLI 四子命令、契约快照 `docs/contracts/qstock-factor-contract.json`（`command_count=4`、`ERROR_KIND_TO_EXIT_CODE` 32 键）、D0 外部 staging 工具与方法论 skill `skills/factor-selection` 已交付；**生产外部 staging 采集（#473–#475）、生产物化与正式 17 情景回测验收（#477/#478）、印花税/限价官方文号与 Tushare 探针核验（#460/#461）与 Spec 全量收口（#476 T11）尚未交付**。本手册中的路径、窗口与数字均为命令格式与参数契约示例，**不代表已在生产库或生产存储根执行过物化或正式主验收**。
> - **与既有入口的隔离**：`qstock-factor` 是独立 console script，不进入 `qstock-scheduler` 子命令树，不注册任何 MCP 工具，不修改 `docs/contracts/qstock-external-contract.json`，不直连 PostgreSQL。依赖方向只有 `qstock_factor` 独立运行；`qstock_cli` 的 D0 staging 工具只产文件系统 Parquet staging 与封板输入快照，也不 import `qstock_factor`。
> - **因子研究辅助输出非 LP 净值**：AP `quantile_html` 分层 HTML/收益仅为分层单调性诊断（带 `research_diagnostic_only_not_lp_nav` 水印），不是 LP 组合净值，不作主验收依据。
> - **非投资建议**：本手册与所有引擎输出均为方法论研究与模型验证记录，非投资建议，不构成买卖要约或收益承诺。

---

## 1. 环境安装与依赖隔离

### 1.1 主 `.venv` 安装 `factor` extra

`qstock_factor` 的运行依赖声明在 `pyproject.toml` 的 `factor` extra（`numpy>=2.2,<3`、`scipy>=1.15,<2`、`polars>=1.35.2,<2`、`pyarrow>=20,<29`、`jsonschema>=4.23,<5`、`openpyxl>=3.1,<4`）中：

```bash
cd /path/to/q_stock_skills
.venv/bin/python -m pip install -e ".[factor]"
export PATH="$PWD/.venv/bin:$PATH"
qstock-factor --help
qstock-factor inspect --store-dir /tmp/qstock_factor_readonly_probe
```

`pyproject.toml` 只注册 3 个 console scripts（`qstock-mcp`、`qstock-scheduler`、`qstock-factor`）；D0 staging 工具使用 `python -m qstock_cli.factor_staging_cli`（见下节），不额外注册第 4 个 script。

### 1.2 独立 AlphaPurify 研究隔离 venv（严禁污染主 `.venv`）

AP `ic_only` 辅助一致性比对、6 方法预处理敏感性中的受限 `multiOLS` 与 `quantile_html` 分层诊断运行在独立 Python 3.11 虚拟环境中（默认 `~/.venvs/qstock-factor-research`），主进程**从不 import `alphapurify`**，只通过 `src/qstock_factor/research/ap_bridge.py` 起隔离子进程并做超时整组 kill（`Popen(start_new_session=True)` + `os.killpg`）。

版本钉住与安装纪律（详见 `requirements/alphapurify.lock.json` 与 `scripts/setup_factor_research_env.py`）：
- AlphaPurify 固定 Git commit pin **`200da84fa3442ee8a839d0394e5d07d2ce984440`**（`base_commit_sha` 为上游基线 `ca5aa85553f343f66b864b5ea0387ecaeff2b6c5`；详见 T4 证据 `docs/research/2026-12-29-t4-alphapurify-bridge-verification.md`）。
- 隔离 venv 使用 `requirements/factor-research.lock` 钉住依赖版本与 `requirements_lock_sha256`（`polars==1.35.2` 等；lock sha256 写入证据与报告 `ap_lock_sha256`），AP 本体采用 git archive/clone 检出该 pin 后 **`pip install --no-deps` 两步安装（非 editable，禁止 `-e`）**，避免 editable 路径漂移与依赖解析器改动 lock 版本。
- 安装脚本为纯 stdlib，拒绝把目标 venv 建在仓库目录或主 `.venv` 内，也不会向主 `.venv` 写入任何 AP 包：

```bash
# 先预演查看计划（不执行安装）
.venv/bin/python scripts/setup_factor_research_env.py --dry-run

# 正式构建默认隔离 venv（~/.venvs/qstock-factor-research，需本机有 Python 3.11 与 uv）
.venv/bin/python scripts/setup_factor_research_env.py --venv "$HOME/.venvs/qstock-factor-research"

# 需要彻底重建时显式 --recreate（只作用于指定的隔离 venv 路径）
.venv/bin/python scripts/setup_factor_research_env.py --venv "$HOME/.venvs/qstock-factor-research" --recreate
```

- 运行 `research` 时通过 `--ap-venv ~/.venvs/qstock-factor-research` 指定该环境，`--ap-total-timeout-seconds`（默认 `3600.0`）控制总超时，`--no-ap` 可显式关闭 AP 辅助（主报告自研口径照常产出，AP 位写降级 `ap_ic_only_unavailable` / `skipped_reason`）。
- 若环境不可用或 lock/commit pin 不符：环境缺失走降级 `ap_ic_only_unavailable`（exit 0，不阻塞主报告）；pin/lock 哈希不匹配抛 `ap_commit_mismatch` / `ap_lock_invalid`（exit 1）。AP `quantile_html` 超预算或部分超时降级 `ap_quantile_html_partial_timeout`（属于 4 个 `DEGRADATION_KINDS` 之一，不新增错误码）。

---

## 2. 外部数据 staging 与输入快照封板（前置数据步，指向 D0 手册）

生产因子物化前必须先有封板的**输入快照**（`factor_input_snapshot_manifest/v1`）。上游采集、PG 只读导出、Tushare/baostock staging 与封板命令全部见 **D0 操作手册 `docs/factor-input-staging-cli.md`**（代码在 `src/qstock_cli/factor_staging_cli.py`）。调用要点：

1. **子命令**：`python -m qstock_cli.factor_staging_cli` 下四命令：`export-pg-snapshot`（只读 repeatable-read 事务导出 PG 基表，拒绝 INSERT/DDL，退役源 DSN 须显式 `--approve-raw-source` 类确认旗标——具体参数以该手册为准）、`fetch-tushare-staging`、`fetch-baostock-raw-staging`、`freeze-input-snapshot`。
2. **Tushare staging 限流与截断纪律**：窄窗默认 ≤4 年、自 `20050101` 起，按 `len(rows) < 100` 硬上限二分细分；默认请求间隔 0.5s，`<0.4s` 间隔拒绝；receipt 状态为 `succeeded`/`bisected`/`transport_failed`/`content_validation_failed`，内容校验失败（`content_validation_failed`）拒绝 resume 混写。Token 只从环境变量 `TUSHARE_TOKEN` 读取，日志脱敏。
3. **baostock staging 租约与日预算（ADR 0019，强制）**：
   - **无锁先询问用户**：agent 不得擅自 acquire；用户确认后显式 `--approve-lease`（或显式租约参数，以手册与 CLI help 为准）执行；返回 `baostock_locked` 时**不重试、不静默换源**，持有实例显式 release；确认持有进程终止后才可 `release --force`。
   - 单会话复用、协议节流默认随机 50–888ms（日自然日协议动作预算 45,000 警告、50,000 停止）；大回填不得与 morning/close/daily 并发。
   - 保留 `status='0'` 退市股行，14 原始列与 5 复权因子列原样入 staging。
4. **封板与纯只读校验**：`freeze-input-snapshot` 产出 `factor_input_snapshot_manifest/v1`（22 键 `input_data_version`、硬链接文件与 SHA/行数清单）；加 `--verify` 为纯只读复验，不写文件。
5. **外部封板输入快照传给引擎的路径形式**：`--input-snapshot` 既可传封板快照目录（内含 `manifest.json`），也可直接传该 `manifest.json` 路径；引擎加载时校验 `schema_version == "factor_input_snapshot_manifest/v1"`、逐文件 SHA256/行数与 `input_data_version`、分区唯一性，并拒绝 `partial_test_mode=true`（`partial_snapshot_forbidden`）。输入快照未就绪/文件缺失报 `input_snapshot_not_ready`（exit 1）。

---

## 3. 存储布局、清单解析优先级与统一错误契约

### 3.1 Store Root 目录布局（`--store-dir`）

`--store-dir` 默认解析顺序（`store/runs.py` `resolve_store_root`）：显式 `--store-dir` → 环境变量 **`QSTOCK_FACTOR_STORE_DIR`** → 默认家目录 **`$HOME/.local/share/qstock/factor_store`**。**store_root 不得位于任何 git 工作区内**（解析后会向上逐层检查父目录是否存在 `.git`，发现即抛 `store_root_invalid`（exit 1）；写模式下目标不可创建或不可写同样报 `store_root_invalid`）。`inspect` 为纯只读视图，绝不创建目录或加写锁。规范子目录如下（Spec #459 §6.1 与代码实装）：

| 相对路径 | 性质与生命周期 |
|---|---|
| `factor_values/snapshots/<snapshot_id>/` | 封板因子值快照（不可变、内容寻址/幂等复用，含 `manifest.json` 与分区 Parquet）；已发布快照不原地覆盖 |
| `derived_inputs/<kind>/<derived_input_id>/` | 派生输入不可变目录，已实装三类子路径：`derived_inputs/x_style/`、`derived_inputs/benchmark_weights/`、`derived_inputs/ff3/`（按 `derived_input_id` 分子目录） |
| `factor_sets/<factor_set_id>/<factor_set_version>.json` | 不可变配方清单（recipe 内容寻址 `manifest_hash`，排除 `approval` 与 `manifest_hash` 两键计算） |
| `registry/approved_default.json` | **全局唯一默认指针**（原子写入；仅由人类 HITL 显式 `set_approved_default` 更新） |
| `registry/approval_audit.jsonl` | 审批与指针迁移审计日志（append-only，**永久保留、永不删除**） |
| `ledgers/holdout_ledger.jsonl` | Holdout 封存/授权/破封账本（append-only，**永久保留、永不删除**；状态只由账本事件推导） |
| `manifests/` | `--emit-candidate-manifest` 候选草稿默认落盘处（与 `<stem>_gate_snapshot.json` 同目录） |
| `reports/<run_id>/`（研究） | 研究报告目录（先写 `reports/.tmp-<run_id>/`，通过 `recompute_check` 后原子 rename 发布） |
| `applications/<run_id>/`（应用） | LP 信号或回测产物（含 `summary.json`、`manifest.json`、`receipt.json`；`report.md` 等） |
| `runs/<run_id>/` | 每次运行的 `run_manifest.json`（输入/因子快照/清单哈希与代码版本血缘） |

### 3.2 `--factor-set-manifest` 解析规则（防隐式切默认）

- **显式传入路径**：直接加载该 JSON 清单并校验（`approval.status` 须为 `draft`/`candidate`/`approved_default` 之一）。跑候选集或非默认清单时**必须显式传路径**，报告头部会写 `approval_status_snapshot != "approved_default"` 并标非默认提示。
- **省略 `--factor-set-manifest`**：调用 `resolve_approved_default_manifest` 解析 `<store-dir>/registry/approved_default.json`。若指针不存在报 `no_approved_default`（exit 1）；指针记录的 `factor_set_manifest_hash` 与目标文件不符报 `manifest_hash_mismatch` / `approved_default_gate_failed`。
- **本引擎没有 `approve` 子命令**：`qstock-factor` 只有 `materialize`、`research`、`apply`、`inspect` 四个子命令。任何审批、默认指针变更和 Holdout 解封签发都必须由人类按第 6、7 节执行。

### 3.3 JSON 输出、退出码与重算容差

- stdout 输出单行 JSON（UTF-8，人类可读摘要或 `summary_path` 落盘路径在其中），运行日志写 stderr。`inspect` 额外可能含 `warning_notes`（如「本地文件账本只防并发/误改，不防有磁盘权限者恶意篡改」）。
- `exit 0` 成功；`exit 2` 参数/契约类错误（`invalid_arguments`、跨参数互斥、`research_config_mismatch`、`--scenario-matrix` 与 `--unseal-id` 互斥、`--as-of-open` 与 `--open-input-snapshot` 成对约束违反等）；其余业务/门禁/计算失败多为 `exit 1`（32 个 `ERROR_KIND_TO_EXIT_CODE` 键的唯一映射见 `src/qstock_factor/errors.py` 与契约快照）。
- 常见需原样汇报、**禁止重试改参洗白**的 `error_kind`：
  - `holdout_sealed`（未授权请求触及 `2022-01-04` 起 Holdout）、`holdout_already_unsealed`（一次性解封已消费）、`holdout_ledger_broken`（账本哈希链断裂/非法篡改）、`holdout_unseal_denied`；
  - `recompute_check_failed`（独立重算 `<1e-10` 未过或未完成，临时目录不原子发布）；
  - `style_snapshot_not_materialized`（LP 风格快照未物化，`signal` L4 前即 fail-closed）与 `benchmark_constraints_unavailable`（基准 b 缺失/权重不可用，禁止静默平摊 1.0 回退）；
  - `main_acceptance_not_met`（显式加 `--require-main-acceptance` 但 #408 主验收未过；stdout 同时带 `application_dir`、`summary_path`、`main_acceptance_passed: false`、`acceptance_block_reasons`、`recompute_check_passed` 与 `severe_warnings` 明细）；
  - `research_config_mismatch`（5 个 `research_lock_keys` 与清单冻结研究锁不一致）、`factor_set_version_conflict`（同 `factor_set_id`+`version` 不同 recipe，或候选 sidecar 已存在）、`factor_snapshot_not_found` / `input_snapshot_not_ready`。
- **重算纪律**：`research` 与 `apply` 报告/结果发布前必须用独立代码路径从刚写出的 Parquet 重算关键指标（容差 `1e-10`）；`research`/`apply` stdout 含 `recompute_check_passed`，`materialize` stdout 顶层不含该键（其产物为因子值快照 manifest，自带 SHA/行数与快照门禁）。解读时检查落盘 `metrics.json`/`summary.json` 的 `recompute_check.passed`。

---

## 4. 四子命令参数全集与示例（已对照契约快照校验）

以下示例中的 `qstock-factor` 旗标全部来自 `docs/contracts/qstock-factor-contract.json`，可用本仓库的离线脚本复核：

```bash
.venv/bin/python skills/factor-selection/scripts/check_doc_examples.py --doc docs/factor-cli.md --contract docs/contracts/qstock-factor-contract.json
```

示例中路径用 `<...>` 或 `/path/to/...` 占位；实际执行时替换为真实绝对路径。除非明确使用当前 `approved_default` 清单，均显式写出 `--factor-set-manifest`。

### 4.1 `qstock-factor inspect`（纯只读，零写、不建目录、不加排他写锁）

参数全集（全部可选）：`--store-dir`、`--snapshot-id`、`--factor-set-id`、`--factor-set-version`、`--run-id`。

返回要点：`approved_default`（含 `factor_set_id`、`factor_set_version`、`factor_set_manifest_hash` 或 `null`）、`factor_sets`（`factor_id` 列表摘要、`approval_status`、`ref_count` 等）、`factor_snapshots`（`snapshot_id`、`date_start`、`date_end`、`row_count`、`manifest_sha256` 等）、`derived_inputs`、`runs_summary`（`total/succeeded/failed`）、`disk_usage_bytes`、`references`、`holdout`（`holdout_state`、`holdout_access_mode`、`reason_code`、`holdout_ledger_sha256`、`event_count`）。

```bash
qstock-factor inspect --store-dir /path/to/factor_store
qstock-factor inspect --store-dir /path/to/factor_store --snapshot-id <factor_snapshot_id>
qstock-factor inspect --store-dir /path/to/factor_store --factor-set-id gtja191_local --factor-set-version 1
qstock-factor inspect --store-dir /path/to/factor_store --run-id <run_id>
```

### 4.2 `qstock-factor materialize`（因子值不可变物化）

参数全集：
- 必填：`--input-snapshot`（封板输入快照目录或 `manifest.json`）。
- 可选：`--factor-set-manifest`（缺省解析 `approved_default.json`，不存在时报 `no_approved_default`）、`--store-dir`、`--start`（默认 `2012-01-04`）、`--end`（默认输入快照非 Holdout 最大交易日）、`--max-runtime-seconds`（默认 `3600`，超时中断不报成功）、`--unseal-id`（仅持有效一次性授权时由人类显式传入，agent 不得自行使用）。
- 行为与输出：`Holdout` 门禁先于数据切片；默认硬截断 `< 2022-01-04`；同 `input_data_version` + 因子集内容/代码指纹命中已有封板快照时幂等复用（`reused: true`），已发布快照目录不覆盖。stdout JSON 关键键：`status`、`command`、`run_id`、`snapshot_id`、`materialization_key`、`input_data_version`、`reused`、`factor_count`、`row_count`、`date_start`、`date_end`、`snapshot_dir`、`manifest_path`、`manifest_sha256`。

```bash
qstock-factor materialize \
  --store-dir /path/to/factor_store \
  --input-snapshot /path/to/input_snapshot_dir \
  --factor-set-manifest /path/to/factor_sets/gtja191_all.json \
  --start 2012-01-04 --end 2021-12-31 --max-runtime-seconds 3600

qstock-factor materialize \
  --store-dir /path/to/factor_store \
  --input-snapshot /path/to/input_snapshot_dir/manifest.json \
  --factor-set-manifest /path/to/candidate_manifest.json \
  --start 2012-01-04 --end 2017-04-28 --max-runtime-seconds 1800
```

### 4.3 `qstock-factor research`（因子研究、RankIC/IC/分层辅助与本地候选生成）

参数全集：
- 必填：`--input-snapshot`、`--factor-snapshot`（`materialize` 产出的封板因子快照目录或 manifest 路径）。
- 可选：`--factor-set-manifest`、`--store-dir`、`--start`、`--end`、`--residual-scale-mode`（如 `spec_recommended_zresid` 或 `report_literal_raw_resid`，须与 `research_config` 一致）、`--run-selection-rule`（当前唯一支持值 `local_screen_abs_ir_v1`）、`--emit-candidate-manifest`（可选路径值，须与 `--run-selection-rule` 同用；不带值时默认写 `<store>/manifests/candidate_draft_<run_id>.json`）、`--no-ap`（布尔）、`--all-factors`（布尔，与 `--quantile-factors` 互斥）、`--quantile-factors`（逗号分隔因子 ID）、`--ap-venv`、`--ap-total-timeout-seconds`（默认 `3600.0`）、`--unseal-id`。
- 默认非解封加载层硬截断 `< 2022-01-04`（stdout/`metrics.json` 记录 `input_max_date_loaded < 2022-01-04`）。报告目录 `reports/<run_id>/` 含 `report.md`、`metrics.json`、`series/*.parquet`、`manifest.json`、`receipt.json` 与 `output_index.jsonl` 登记。

```bash
# 全因子/默认清单对照研究（显式给定清单路径；不加 --run-selection-rule 则跑完整报告主口径）
qstock-factor research \
  --store-dir /path/to/factor_store \
  --input-snapshot /path/to/input_snapshot_dir \
  --factor-snapshot /path/to/factor_snapshot_dir \
  --factor-set-manifest /path/to/factor_sets/gtja191_all.json \
  --start 2012-01-04 --end 2017-04-28 --ap-venv /Users/you/.venvs/qstock-factor-research

# 跳过 AP 辅助 + 仅对指定因子跑分层诊断（--quantile-factors 与 --all-factors 互斥）
qstock-factor research \
  --store-dir /path/to/factor_store \
  --input-snapshot /path/to/input_snapshot_dir \
  --factor-snapshot /path/to/factor_snapshot_dir \
  --factor-set-manifest /path/to/candidate_manifest.json \
  --start 2017-05-02 --end 2021-12-31 --no-ap --quantile-factors 1,2,6,18

# 用 local_screen_abs_ir_v1 规则生成候选草稿清单（draft，绝不改 approved_default.json）
qstock-factor research \
  --store-dir /path/to/factor_store \
  --input-snapshot /path/to/input_snapshot_dir \
  --factor-snapshot /path/to/factor_snapshot_dir \
  --factor-set-manifest /path/to/factor_sets/gtja191_all.json \
  --start 2012-01-04 --end 2017-04-28 --run-selection-rule local_screen_abs_ir_v1 \
  --emit-candidate-manifest /path/to/candidates/cand_20261229.json

# 同上，省略 --emit-candidate-manifest 的值，使用默认路径 <store>/manifests/candidate_draft_<run_id>.json
qstock-factor research \
  --store-dir /path/to/factor_store \
  --input-snapshot /path/to/input_snapshot_dir \
  --factor-snapshot /path/to/factor_snapshot_dir \
  --factor-set-manifest /path/to/factor_sets/gtja191_all.json \
  --run-selection-rule local_screen_abs_ir_v1 --emit-candidate-manifest --no-ap
```

#### `local_screen_abs_ir_v1` 规则冻结口径（不可调参改口径冒充同一规则）

| 参数 | 冻结值 |
|---|---|
| `screening_window`（`dev_repro` 段） | `2012-01-04` – `2017-04-28`（硬过滤在窗内，且受非 Holdout 前瞻收益末端剔除约束） |
| 主 horizon `horizon_d` | `2`（`d_main=2`，收益口径 `next_open_to_next_open`） |
| 入选硬门禁 `ir_threshold_abs` | `abs(factor_ir_report(d=2)) >= 1.2`（报告对齐 `IR_report`，非无根号年化/IR_std） |
| 贪心去重阈值 `xi` 与最小重叠天数 `min_pair_overlap_days` | `xi = 0.5`（保留条件为与所有已入选因子的因子收益 `abs(corr) < xi` 严格小于）；pairwise 有效重叠天数 `< 120` 时不触发该剔除对（重叠不足不据此剔除，也不宣称相关为零） |
| 优先级与 tie-break | `abs(IR_report(d=2))` 降序；相等时按因子数值编号升序确定性排序 |
| 残差尺度与收益基准 | `residual_scale_mode="spec_recommended_zresid"`（39 列 `X_industry` 行业正交残差 z 化）、`return_price_basis="next_open_to_next_open"` |

- 样本切分纪律：`dev_repro`（`2012-01-04`–`2017-04-28`）用于候选筛选与报告表对拍；`selection`（`2017-05-02`–`2021-12-31`）仅展示冻结候选的后续分布，**不得据 `selection` 段表现回头改阈值重筛冒充同一规则**；`holdout`（`2022-01-04` 起）默认封存。
- 运行结果：stdout JSON 额外含 `candidate_manifest = {"path", "manifest_hash", "factor_ids", "approval_status": "draft"}`（候选为空子集时按引擎校验规则如实处理或报 `manifest_schema_invalid` 等错误，不伪造非空集）。落盘候选清单：
  - `approval.status = "draft"`，`selection.selection_source = "local_screened"`，`selection.selection_rule_version = "local_screen_abs_ir_v1"`，`factor_ids` 为入选子集；
  - `gate_metrics_snapshot_ref` 指向同目录 `<stem>_gate_snapshot.json`（含评估窗口与 `excluded_holdout: true` 及 SHA256），`style_snapshot_ref.uri` 转为绝对路径，写出前已按 `check_files=True` 自验；
  - sidecar 或目标路径若已存在报 `factor_set_version_conflict`（不覆盖），**绝不触碰 `registry/approved_default.json`**。
- 报告解读必须遵守 `skills/factor-selection/SKILL.md` 与 `skills/factor-selection/templates/report_outline.md`：5 行 #406 口径分层表、两套 `universe_includes_delisted` 幸存者句、分析师 3 小类裁剪与银行 `DTOA` 披露、`d_main=2`/`d=1` 对拍与「非投资建议」。`dev_repro` 与报告表 7/8/9/10 属**同方法论对拍，不承诺复刻**逐点同区间值（原报告研究窗 2010-01 起而本地固定 `2012-01-04` 起，且 `T=250` 预热使联合起点顺延）。

### 4.4 `qstock-factor apply`（LP 信号构建与 `tradable_sim` / `report_sim` 回测）

参数全集（契约 `apply` 段）：
- 恒必填：`--mode`（`signal` | `backtest`）、`--input-snapshot`、`--factor-snapshot`。
- 清单与存储：`--factor-set-manifest`、`--store-dir`、`--risk-model`（LP 主验收绑 `cne5_avail_report14_v1` 9 风格，不用 `NLSIZE`）。
- 模式专属窗口/日期：`--mode backtest` **必须显式给 `--start` 与 `--end`**（且非解封窗口不得触及 `2022-01-04` 起区间）；`--mode signal` **禁止传 `--start`/`--end`**，改用 `--as-of-date`（信号日收盘后规划），需要开盘确认时 `--as-of-open` 与 `--open-input-snapshot` **必须成对出现**。
- 基准与组合状态：`--benchmark-weights`（基准 `b` 快照目录或 `manifest.json` 路径；省略时按 store 内 `derived_inputs/benchmark_weights` 查找，找不到即 fail-closed `benchmark_constraints_unavailable`，绝不静默用平摊权重冒充基准）、`--portfolio-state`（持仓状态 JSON 路径；回测首日起始现金与空仓由 `--initial-capital` 控制）。
- 参数来源与优先级：`--strategy-params-file` < 显式 CLI 参数（`--lambda-opt`、`--delta-ind`、`--delta-style`、`--slippage-buy`、`--slippage-sell`、`--tc`、`--simulation-mode`、`--limit-detection-mode`、`--held-missing-alpha-policy`） < 可重复 `--param KEY=VALUE`。
  - `--simulation-mode`：`tradable_sim`（可交易主验收模式）或 `report_sim`（报告对齐参照）。`--tc` **仅允许 `report_sim`**（`tradable_sim` 传 `--tc` 报 `invalid_arguments`）。`bound_tc` 时 `lambda_opt=TC`，参数记录腿罚 `TC/2` 而 LP 实际腿罚系数为 `TC/3`（买）与 `2TC/3`（卖）的映射以 `params.lp_leg_penalties` 为准（见 `src/qstock_factor/apply/params.py`）。
  - `--limit-detection-mode`：`exact_raw_limit_price`（默认主验收要求：未复权精确涨停价/跌停价与复权参考价换算，只允许 `tradable_sim` 精确模式进入主验收候选条件）或 `ratio_approx_degraded`（比率近似降级，主验收阻断）。
  - `--held-missing-alpha-policy`：`zero_neutral_alpha` / `lock_sell` / `force_sell`（主验收要求默认参数策略，不在对照修改臂）。参数优先级文件 `<defaults < strategy-params-file < CLI < --param>`。
  - `--initial-capital`（默认 `1.0`，内部以无量纲 qfq 资本尺度记账，净值相对评估基期归一）。
- 矩阵与验收/Holdout 旗标：
  - `--scenario-matrix`（当前支持 `default17`，仅 `--mode backtest` 可用；**与 `--unseal-id` 互斥**，同传报 exit 2）；
  - `--require-main-acceptance`（布尔：要求主验收通过，否则以 `main_acceptance_not_met` exit 1 并带完整 stdout 明细，产物仍落盘供审计）；
  - `--unseal-id`（一次性 Holdout 授权 ID，只能由人类在持有效 `grant` 后显式传入一次）。

信号与回测示例：

```bash
# 1) 单期 LP 信号（signal 模式禁传 --start/--end；默认 tradable_sim 非回测参数不适用）
qstock-factor apply \
  --mode signal \
  --store-dir /path/to/factor_store \
  --input-snapshot /path/to/input_snapshot_dir \
  --factor-snapshot /path/to/factor_snapshot_dir \
  --factor-set-manifest /path/to/approved_manifest.json \
  --benchmark-weights /path/to/benchmark_weights_dir/manifest.json \
  --risk-model cne5_avail_report14_v1 \
  --as-of-date 2021-12-31 --limit-detection-mode exact_raw_limit_price

# 2) 开盘可执行确认信号（--as-of-open 与 --open-input-snapshot 必须成对）
qstock-factor apply \
  --mode signal \
  --store-dir /path/to/factor_store \
  --input-snapshot /path/to/input_snapshot_dir \
  --factor-snapshot /path/to/factor_snapshot_dir \
  --factor-set-manifest /path/to/approved_manifest.json \
  --benchmark-weights /path/to/benchmark_weights_dir \
  --as-of-date 2021-12-31 --as-of-open --open-input-snapshot /path/to/open_input_snapshot_dir

# 3) 单臂可交易主模式回测 tradable_sim（非默认窗口必须严格 < 2022-01-04）
qstock-factor apply \
  --mode backtest --simulation-mode tradable_sim \
  --store-dir /path/to/factor_store \
  --input-snapshot /path/to/input_snapshot_dir \
  --factor-snapshot /path/to/factor_snapshot_dir \
  --factor-set-manifest /path/to/approved_manifest.json \
  --benchmark-weights /path/to/benchmark_weights_dir/manifest.json \
  --start 2017-05-02 --end 2021-12-31 \
  --limit-detection-mode exact_raw_limit_price --initial-capital 1.0

# 4) 单臂报告对齐参照回测 report_sim（--tc 只允许在 report_sim 下使用；不可作可交易主验收）
qstock-factor apply \
  --mode backtest --simulation-mode report_sim --tc 0.005 \
  --store-dir /path/to/factor_store \
  --input-snapshot /path/to/input_snapshot_dir \
  --factor-snapshot /path/to/factor_snapshot_dir \
  --factor-set-manifest /path/to/approved_manifest.json \
  --benchmark-weights /path/to/benchmark_weights_dir/manifest.json \
  --start 2017-05-02 --end 2021-12-31 \
  --limit-detection-mode ratio_approx_degraded

# 5) 默认 17 情景矩阵（1 个非对照主臂 tradable_main + 8 个 tradable_sim 对照臂 + 8 个 report_sim 对照臂；不可与 --unseal-id 同传）
qstock-factor apply \
  --mode backtest --scenario-matrix default17 \
  --store-dir /path/to/factor_store \
  --input-snapshot /path/to/input_snapshot_dir \
  --factor-snapshot /path/to/factor_snapshot_dir \
  --factor-set-manifest /path/to/approved_manifest.json \
  --benchmark-weights /path/to/benchmark_weights_dir/manifest.json \
  --start 2017-05-02 --end 2021-12-31 --require-main-acceptance
```

17 情景精确构成（由 `backtest.derive_default17_scenarios()` 生成，`len(scenarios) == 17`，`scenario_hash` 与 `scenario_id` 各 17 个互异，且只有 `scenario_id == "tradable_main"` 的 `comparison_arm` 为 `False`，其余 16 臂均为对照臂）：1 个非对照主臂 `tradable_main` + 8 个 `tradable_sim` 对照臂（`tradable_lambda_0p002`、`tradable_lambda_0p005`、`tradable_slippage_0`、`tradable_slippage_0p0005`、`tradable_slippage_0p002`、`tradable_strict_comparison`、`tradable_ladder_A`、`tradable_hold_prev_C`）+ 8 个 `report_sim` 对照臂（`report_sim_tc_0p003` 至 `report_sim_tc_0p010`，TC 步长 `0.001`）。矩阵 stdout JSON 额外返回 `scenario_matrix_dir`（矩阵组目录绝对路径）；该目录下写各情景产物与 `scenario_matrix_summary.json`（`schema_version="scenario_matrix_summary/v1"`，含 `scenario_count`、`main_scenario_id="tradable_main"`、组级 `recompute_check_passed` 与 `scenarios` 列表，每项含 `scenario_id`、`simulation_mode`、`comparison_arm`、`main_acceptance_passed`、`acceptance_block_reasons`、`severe_warnings`、`recompute_check_passed`、IR/换手/回撤等）及同名 Markdown 汇总报告。

`apply` 输出与核对：
- `--mode signal` 在 L4 前检查 `X_style`（未物化报 `style_snapshot_not_materialized`）、基准约束可用性（缺失报 `benchmark_constraints_unavailable` 且不产 `target_weights` 文件）；产出信号 Parquet 与 `summary.json`，区分 `weight_stage`（`planned_at_signal_close` vs `executable_at_open`）以及涨跌停买禁/卖禁与缺失 `preclose` 保守锁定。
- `--mode backtest` 产出 `daily_nav.parquet`、`trades_daily.parquet`、`rebalance_events.parquet`、`rebalance_target_weights.parquet`、`positions_daily.parquet`、`delisted_writeoff_events.parquet`、`summary.json`、`manifest.json`、`receipt.json`以及 `report.md`（以 stdout 的 `summary_path` / `artifact_dir` 为准），并生成 Decimal 账本与 Fraction 定点撮合对账（容差 `1e-12` / Decimal 日结 `<1e-8`）。
- **#408 `tradable_sim` 主验收 7 条件组**（`summary.json` 的 `main_acceptance_passed` 与 `acceptance_block_reasons`，印花税/限价官方文号核验布尔 `STAMP_TAX_OFFICIAL_TEXT_VERIFIED` / `LIMIT_RULE_OFFICIAL_DOC_VERIFIED` **不**纳入硬门禁，但在报告首屏披露当前为 `False` 未核验）。按 `backtest.evaluate_main_acceptance` 实装，所有阻断原因码为：`recompute_check_failed`（独立重算未过）、`simulation_mode_not_tradable_sim`（仿真模式非 `tradable_sim`）、`universe_missing_delisted_inputs`（`universe_includes_delisted=false` 或退市输入不完整或 `preclose_missing_count > 0`）、`limit_detection_degraded`（限价检测非 `exact_raw_limit_price`）、`benchmark_constraints_unavailable_period`（基准模式不可用或不可用调仓计数 > 0）、`factor_set_not_approved_default`（`approval_status != "approved_default"` 或 `factor_set_id != "report191"` / 因子数 != 191）、`external_input_not_ready`（`external_input_status != "ready"`）、`non_default_strategy_params`（非默认参数）、`comparison_arm_true`（对照臂）、`holdout_unseal_invalid_or_broken`（Holdout 状态 `broken` 或未持有效解封触及 Holdout）。`acceptance_block_reasons` 去重保序；为空列表且 `main_acceptance_passed == true` 才算主验收通过。
- **`severe_warnings`（非空首屏展示）**：`signal_available_ratio_low`（`<0.95`）、`signal_unavailable_streak_gt_20`（`>20`）、`optimal_relaxed_ratio_gt_0_10`（`>0.10`）、`industry_band_excess_gt_0_10`（`>0.10`）、`style_band_excess_gt_0_20`（`>0.20`）。
- **主验收与 Holdout 边界**：触及 `2022-01-04` 起窗口须先有第 7 节合法一次性 `grant` 并在命令显式传 `--unseal-id`，且只能单臂解封（与 `--scenario-matrix` 互斥）。`tradable_sim` 与 `report_sim` 结果永远分开汇报。

---

## 5. `factor-selection` 方法论 skill 薄包装（agent 调批引擎的安全边界）

外部 agent 按 `skills/factor-selection/SKILL.md` 固定五步流程执行时，可直接调 `qstock-factor`，也可调纯 stdlib 薄包装 `skills/factor-selection/scripts/factor_task.py`：

```bash
python3 skills/factor-selection/scripts/factor_task.py \
  --subcommand research --qstock-factor .venv/bin/qstock-factor --timeout-seconds 3600 \
  -- --store-dir /path/to/factor_store \
  --input-snapshot /path/to/input_snapshot_dir \
  --factor-snapshot /path/to/factor_snapshot_dir \
  --factor-set-manifest /path/to/candidate_manifest.json \
  --start 2012-01-04 --end 2017-04-28
```

薄包装只做参数校验、子进程执行（超时整组 kill）与 JSON/路径摘要透传，不做公式/IC/LP 计算，不连数据库或 HTTP：
- 旗标白名单与必填/互斥直接读取 `docs/contracts/qstock-factor-contract.json`（可用 `--contract-path` 指定）；
- 参数护栏：非 `inspect` 子命令默认要求显式 `--factor-set-manifest`，确需用默认指针须显式加包装开关 `--allow-approved-default`；转发参数含 `--unseal-id` 时须显式加 `--allow-holdout-unseal`（包装层本身绝不签发授权，只在人类已提供 ID 且明确放行时透传）。
- 退出码语义：子进程 exit `0` 且适用时 `recompute_check_passed != False` → 包装 exit `0`；子进程 exit `1`/`2` → 原样透传 stdout JSON 并以相同 `1`/`2` 退出，绝不重试或改参；包装参数拒绝 → exit `2` 且 `child_invoked=false`；子进程 exit `0` 但 `recompute_check_passed == false` → exit `3`（`wrapper_status="recompute_check_failed"`）；子进程超时被整组终止 → exit `124`（`wrapper_status="subprocess_timeout"`）。薄包装输出还汇总 `main_acceptance_passed`、`acceptance_block_reasons`、`severe_warnings` 与 `paths` 供步骤 4/5 核对，并写死纪律标记 `stop_on_nonzero_exit_no_retry_no_param_change`。

---

## 6. HITL 清单注册、人工审批与设置全局默认指针（只能人类执行）

**`qstock-factor` 没有审批子命令，也没有自动晋升命令。** `qstock_factor` 的领域纪律是：
- 因子集配方（`factor_ids`、风格、窗口与规则等）由内容哈希 `manifest_hash` 标识，**不可变**；`approval` 字段（`status`、`approved_by`、`approval_note` 等）与 `manifest_hash` 分离，审批迁移只原地原子更新清单文件中的 `approval` 子对象并追加审计事件，**不修改 `manifest_hash`**。
- `transition_approval` **不自动修改** `registry/approved_default.json`（`approved_default.json` 是全局唯一指针，独立文件）；`register_factor_set` 也只写 `factor_sets/<id>/<ver>.json`，不自动设默认、不自动复制外部 sidecar 文件。
- 只有人类可以在仓库根用 `.venv/bin/python` 调用下述真实 API（严禁写不存在的新脚本或杜撰子命令）。

### 6.1 前置：把候选草稿及其引用 sidecar 准备到注册位置

`research --emit-candidate-manifest` 写出的候选在 `<store>/manifests/` 下，`gate_metrics_snapshot_ref.uri` 常为相对文件名 `<stem>_gate_snapshot.json`（相对清单所在目录解析）。注册进 `factor_sets/<factor_set_id>/<factor_set_version>.json` 后，`ref_base_dir` 变为 `factor_sets/<factor_set_id>/`，因此注册前必须把相对引用文件复制到目标目录（或保证引用文件使用可访问的绝对 `uri`），复制文件不改清单 JSON 内容，因而不改变 `manifest_hash`：

```bash
.venv/bin/python - /path/to/candidates/cand_20261229.json /path/to/factor_store <<'PY'
import json
import shutil
import sys
from pathlib import Path

src = Path(sys.argv[1]).resolve()
store = Path(sys.argv[2]).resolve()
m = json.loads(src.read_text(encoding="utf-8"))
fid = m["factor_set_id"]
ver = m["factor_set_version"]
dest_dir = store / "factor_sets" / fid
dest_dir.mkdir(parents=True, exist_ok=True)
dest = dest_dir / f"{ver}.json"

# 先复制所有相对 uri 的引用文件（style_snapshot_ref / gate_metrics_snapshot_ref / delisted_staging_ref）
for key in ("style_snapshot_ref", "gate_metrics_snapshot_ref", "delisted_staging_ref"):
    ref = m.get(key)
    if isinstance(ref, dict) and isinstance(ref.get("uri"), str) and ref["uri"]:
        u = Path(ref["uri"])
        if not u.is_absolute():
            src_file = (src.parent / u).resolve()
            if not src_file.is_file():
                raise SystemExit(f"缺少相对引用文件: {src_file}")
            shutil.copy2(src_file, dest_dir / u.name)

if dest.exists():
    existing = json.loads(dest.read_text(encoding="utf-8"))
    if existing.get("manifest_hash") != m.get("manifest_hash"):
        raise SystemExit("factor_set_version_conflict: 目标版本已存在且 recipe 不同")
else:
    shutil.copy2(src, dest)
print(json.dumps({"registered_target": str(dest), "manifest_hash": m["manifest_hash"]}, ensure_ascii=False))
PY
```

### 6.2 步骤 A：注册配方到 Store（`register_factor_set`）

`register_factor_set(store_root, manifest, *, check_files=False, timestamp=None)` 返回规范化信息（同 recipe 幂等复用，不改写已有文件；同 `factor_set_id`+`version` 不同 `manifest_hash` 报 `factor_set_version_conflict`）。注册本身不产生审批效力：

```bash
.venv/bin/python - <<'PY'
from qstock_factor.store import registry

info = registry.register_factor_set(
    "/path/to/factor_store",
    "/path/to/factor_store/factor_sets/gtja191_local_cand/1.json",
    check_files=True,
)
print(info)
PY
```

### 6.3 步骤 B：人工审批状态迁移（`transition_approval`）

`transition_approval(store_root, factor_set_id, factor_set_version, new_status, *, approved_by, approval_note=None, reason=None, issue_ref=None, timestamp=None, check_files=True)`：
- `new_status` 只能是 `"draft"`、`"candidate"` 或 `"approved_default"`；`approved_by` 非空必填（写真实审批人身份，禁止伪造他人姓名）；每次调用在排他锁内原子改写目标清单 `approval` 并追加 `approval_status_changed` 事件到 `<store>/registry/approval_audit.jsonl`。
- 若 `new_status="approved_default"`，内部执行全门禁 `_validate_for_approved_default` / `validate_factor_set_manifest(..., check_files=True, require_status="approved_default")`：需要真实 `gate_metrics_snapshot_ref` 门禁快照证据与有效 `style_snapshot_ref`、排除清单与 Universe/Holdout 门禁通过，失败抛 `approved_default_gate_failed`；全局 Holdout `broken` 禁止设为默认；全局 `unsealed_once` 状态下还要求 `approval_note` 说明未读取破封指标或附决策引用。
- **此函数只迁移目标清单自身 `approval.status`，不修改 `registry/approved_default.json`**。因此仅在 6.3 把某清单标为 `approved_default` 不会让 `qstock-factor` 默认采用它——必须继续执行 6.4。

```bash
# 先审批为 candidate（候选观察态），经人类复核后再决定是否晋升
.venv/bin/python - <<'PY'
from qstock_factor.store import registry

res = registry.transition_approval(
    "/path/to/factor_store",
    "gtja191_local_cand",
    "1",
    "candidate",
    approved_by="human:zhangsan",
    approval_note="候选复核通过，进入 selection 段只读观察；不自动切换默认指针",
    issue_ref="https://github.com/daanZao/q_stock_skills/issues/<issue_id>",
)
print(res)
PY
```

### 6.4 步骤 C：设置全局唯一默认指针（`set_approved_default`，显式切换）

`set_approved_default(store_root, manifest_path=None, *, factor_set_id=None, factor_set_version=None, approved_by, approval_note=None, reason=None, issue_ref=None, timestamp=None)`：
- 参数二选一：传 `manifest_path`（清单路径）或传 `factor_set_id` + `factor_set_version`；`approved_by` 必填。
- 在排他锁内调用 `_validate_for_approved_default` 做全门禁复核（`check_files=True`）：若目标清单 `approval.status` 尚不是 `approved_default`，先在锁内原子迁移其 `approval`（写 `approval_status_changed` 审计），随后原子替换 `registry/approved_default.json`（记录 `manifest_path`、`uri`、`factor_set_id`、`factor_set_version`、`factor_set_manifest_hash`、`approved_by`、`approval_note`）并追加 `default_pointer_updated` 审计到 `registry/approval_audit.jsonl`。
- 若 `manifest_path` 不在 `<store>/factor_sets/` 下，函数会先通过 `register_factor_set` 自动注册到 `factor_sets/` 再设指针；相对引用文件同样须按 6.1 先放好（或先显式 `register_factor_set`）。
- **回滚/切换默认**：默认指针回滚只能用本函数指向一个**仍然完整存在、通过全门禁**的历史已注册清单版本（写新的 `default_pointer_updated` 审计事件，绝不改写历史审计行）。旧 `reports/`、`applications/` 内的 `approval_status_snapshot` 保留各自运行时刻快照，不回溯改写。

```bash
.venv/bin/python - <<'PY'
from qstock_factor.store import registry

res = registry.set_approved_default(
    "/path/to/factor_store",
    factor_set_id="gtja191_local_cand",
    factor_set_version="1",
    approved_by="human:zhangsan",
    approval_note="HITL 人工确认切换 approved_default（附 MR/issue 评审记录）",
    issue_ref="https://github.com/daanZao/q_stock_skills/issues/<issue_id>",
)
print(res)
PY
```

设置后用只读命令确认指针与审批状态（agent 只读验证允许执行）：

```bash
qstock-factor inspect --store-dir /path/to/factor_store
```

---

## 7. Holdout 一次性解封授权 Runbook（`scripts/qstock_holdout_admin.py`，不可逆警示）

### 7.1 模型与三条铁律

- Holdout 区间为 **`2022-01-04` 起**（含边界前瞻收益按 `d` 末端截断剔除，不向 Holdout 借标签）。`research`/`apply`/`materialize` 在数据切片前执行 Holdout 门禁，非解封运行把加载的最大日期硬截断 `< 2022-01-04`。
- 状态由 `<store>/ledgers/holdout_ledger.jsonl`（append-only 事件哈希链）推导：`sealed` → 合法 `unseal_completed` 后 `unsealed_once`；若检测到未授权消费、账本哈希链断裂、越界读取或伪造文件，进入/判定 `broken`（已破封）。本地文件账本只防并发与误改，**不防拥有磁盘写权限者的恶意篡改**（`warning_notes` 明示）。
- **三条铁律**：
  1. **签发权只在人类**：agent（含 `factor-selection` skill 与 `factor_task.py`）**绝不**自动运行 `grant`；用户未明确批准并指定窗口、清单与审批 Issue 前，任何 agent 不得调用 `grant_unseal`。
  2. **一次性授权消费不可逆**：`unseal_id` 与 `factor_set_manifest_hash` + `research_config_hash` + 目标窗口绑定。一旦某次 `materialize`/`research`/`apply` 携带该 `--unseal-id` 合法通过门禁并落盘完成（写 `unseal_completed` 事件），该 `unseal_id` **即被消费**，第二次使用抛 `holdout_already_unsealed`（或 `holdout_unseal_denied`）。**已经看过 Holdout 指标后，没有任何 API 能把状态重置回 `sealed`**——重开一个新 store 目录复制数据或删账本都是伪造未触碰证据。
  3. **账本永不删除、永不截断**：`ledgers/holdout_ledger.jsonl` 必须永久保留；任何试图删除账本“恢复封存”的行为都是严重的研究诚信违规。解封后产生的 Holdout 指标文件会被 `output_index.jsonl` 标记（`contains_holdout_metrics` / `holdout_metrics_included`），其他未获授权清单在 `unsealed_once` 全局态下也只能产出 `holdout_metrics_included=false` 封存占位并写 `global_holdout_state_note`。

### 7.2 解封前只读状态核查（`status`，纯只读、不建目录）

`python scripts/qstock_holdout_admin.py status` 参数（全部可选）：`--store-dir`、`--manifest-hash`、`--research-config-hash`、`--unseal-id`、`--target-start` 与 `--target-end`（两个 target 须一起给才组成 `target_window` 参与推导）。stdout JSON 返回 `status`、`command`、`store_root`、`holdout_state`、`holdout_access_mode`、`reason_code`、`allowed_action` 及 `event_count`、`holdout_ledger_sha256`、`warning_notes`（`derive_store_holdout_state` 返回的完整决策字段）。

```bash
.venv/bin/python scripts/qstock_holdout_admin.py status \
  --store-dir /path/to/factor_store \
  --manifest-hash <factor_set_manifest_hash> \
  --research-config-hash <research_config_hash> \
  --target-start 2022-01-04 --target-end 2024-12-31

.venv/bin/python scripts/qstock_holdout_admin.py status --store-dir /path/to/factor_store
```

### 7.3 人类签发一次性授权（`grant`）

`grant` 参数：`--store-dir`、`--approved-by`（**必填**，真实审批人）、`--approval-issue`（审批依据 Issue/PR 链接）、`--factor-set-manifest`（**必填**，目标清单路径或哈希对应清单）、`--start` 与 `--end`（授权覆盖的 Holdout 子窗口，须在 `2022-01-04` 起范围内且不得超出输入快照可用边界——若越界或非法报 `invalid_arguments`/`holdout_unseal_denied` 等 exit 非零 JSON）。

**注意**：`grant` 本身即写入一条 `holdout_unseal_granted` 账本事件（消费不可撤回）；**签发后不等于解封已执行**，只有后续真正运行带 `--unseal-id` 的任务并成功完成（或触发破封规则）才会写 `unseal_completed`/`broken` 并改变可用状态。用 `--unseal-id` 的任务运行期间，必须先确保：
1. 该清单在研究/应用锁键上与 `grant` 时完全一致（否则 `research_config_mismatch` 或授权哈希不匹配被拒，**且按 T5 规则哈希/参数不符的越界尝试可能被判破封或拒绝**，因此在提交解封任务前先用 `status` 核对参数哈希与目标窗口）；
2. 解封回测不与 `--scenario-matrix` 同传（互斥）；
3. 解封命令由人类亲自执行或人类在旁确认单条命令执行，且失败/异常中断后不盲目重跑（先查 `status` 与账本事件确认 `unseal_id` 是否已被消费或账本是否已 `broken`）。

```bash
# 仅人类确认后执行：为特定清单签发一次性 Holdout 窗口授权
.venv/bin/python scripts/qstock_holdout_admin.py grant \
  --store-dir /path/to/factor_store \
  --approved-by "human:zhangsan" \
  --approval-issue "https://github.com/daanZao/q_stock_skills/issues/<approval_issue_id>" \
  --factor-set-manifest /path/to/factor_store/factor_sets/gtja191_local_cand/1.json \
  --start 2022-01-04 --end 2023-12-31
```

`grant` 成功输出：`status: "ok"`、`command: "grant"`、`event`（含生成的 `unseal_id`、`event_seq` 等）、`event_count`、`holdout_ledger_sha256` 与 `warning_notes`。人类把返回的 `unseal_id` 记录下来，交给一次性单臂任务显式使用。

人类在确认 `status` 显示 `allowed_action == "run_holdout_unseal_once"`（`--unseal-id` 与哈希、窗口匹配时）后，亲自执行一次性研究解封示例（回测解封同理换 `apply --mode backtest` 且不带 `--scenario-matrix`）：

```bash
qstock-factor research \
  --store-dir /path/to/factor_store \
  --input-snapshot /path/to/input_snapshot_dir \
  --factor-snapshot /path/to/factor_snapshot_dir \
  --factor-set-manifest /path/to/factor_store/factor_sets/gtja191_local_cand/1.json \
  --start 2022-01-04 --end 2023-12-31 \
  --unseal-id <unseal_id_from_grant> --no-ap
```

若出现 `holdout_state == "broken"`，所有报告必须在首屏加粗披露「**Holdout 已破封，不再构成未触碰样本外证据**」，且全局禁止再设置/保持新的 `approved_default`（门禁会拒绝）。

---

## 8. 安全清理手册（默认全保留、不自动 prune；账本与审计永不删）

### 8.1 清理原则（先读后删，先 dry-run）

1. **默认全保留，引擎与 CLI 没有任何自动 prune**：`materialize` / `research` / `apply` / `inspect` 都不会自动清理历史快照或报告；存储根也不提供一键清理子命令。任何清理都由人类在停掉并发运行任务（无正在写 `.tmp` 的进程）后手动发起，先 dry-run 后执行。
2. **推荐清理顺序**：
   - 第一步：清理**确认无 `receipt.json` 的废弃 `.tmp-*` 临时目录**（例如进程被 kill -9、断电或重算失败留下的 `reports/.tmp-*`、`applications/.tmp-*`）。注意正常失败时引擎会清理自己的临时目录，留下的 `.tmp` 需先核对 mtime 与无活动进程；带 `receipt.json` 的目录视为已发布/已落凭据，不删。
   - 第二步：清理**废弃 staging 目录**（仓库外/数据盘上的 D0 staging 工作目录，确认封板输入快照已硬链接或复制所需文件、无 `--verify` 依赖——注意 D0 封板默认用硬链接，删 staging 源目录若与封板目录同卷只是减少链接数，不破坏封板目录数据，但跨卷复制场景须确认封板目录自包含并通过 `freeze-input-snapshot --verify` 验证）。PG 业务库与 `qstock_test_qfq` 等基准库**绝不**在本节清理范围内。
   - 第三步（极保守、默认不做）：清理**完全无引用的孤儿因子值封板快照**。删封板快照前必须先运行只读 `qstock-factor inspect --store-dir ... --snapshot-id <id>` 查看 `references` 与 `factor_snapshots` 信息，并额外核对 `factor_sets/**/*.json`、`registry/approved_default.json`、`runs/*/run_manifest.json`、`reports/*/manifest.json`、`applications/*/manifest.json`、`manifests/*.json` 以及 `output_index.jsonl` 中是否引用该快照的 `snapshot_id` 或 `materialization_key`（因为下游配方引用的是 `materialization_key` / `factor_snapshot_id` 而非只看 `references` 单一字段）。被默认指针指向的清单、或任一 `factor_sets` / `runs` / 报告引用链能触达的快照**绝不删**。
   - **永不删除清单（硬红线，任何参数与手动脚本均不得触碰）**：
     - `ledgers/holdout_ledger.jsonl`（Holdout 账本）；
     - `registry/approval_audit.jsonl`（审批审计日志）；
     - `registry/approved_default.json`（当前默认指针，切换只能用 `set_approved_default`）；
     - `factor_sets/` 下已注册的不可变清单文件、`runs/` 血缘目录与 `output_index.jsonl`（删除会让审计链与默认指针断链）；
     - 任何含 `receipt.json` 的正式产物目录。删已注册清单或断链引用都会使 `check_files=True` 的审批/默认门禁失效并破坏可复验性。
3. **测试库清理不在本节**：`qstock_test_459_*` / `qstock_maint_459_*` 专用 PostgreSQL 测试库由 T11（#476）按 AGENTS.md「数据库纪律」统一收口删除，与文件 store 清理分开执行。

### 8.2 只读引用核查命令

```bash
qstock-factor inspect --store-dir /path/to/factor_store
qstock-factor inspect --store-dir /path/to/factor_store --snapshot-id <snapshot_id>
qstock-factor inspect --store-dir /path/to/factor_store --factor-set-id <factor_set_id> --factor-set-version <version>
```

### 8.3 安全清理脚本片段（默认 dry-run 零删除；`--execute` 仍需逐项显式点名快照）

将下面代码块**原样保存**为 `/tmp/factor_store_cleanup.py`（纯 stdlib，不 import 引擎或第三方库）。它只输出 JSON 摘要，默认 `dry-run` 不删除任何文件；即便加 `--execute`，也只删除无 `receipt.json` 的 `.tmp-*` 目录，并且仅对通过 `--allow-remove-snapshot <snapshot_id>` 显式点名且经全文元数据扫描确认零引用的封板快照执行删除；被引用快照即使被点名也返回 `"refused": true` 并保留。

<!-- cleanup-snippet:start -->
```python
#!/usr/bin/env python3
"""保守文件 Store 清理脚本（默认 dry-run 零删除）。

用法：
  python3 factor_store_cleanup.py <store_root> [--execute] [--allow-remove-snapshot SID ...]

硬保护：
  - 永不触碰 registry/、ledgers/、runs/、factor_sets/ 目录与任何 *.jsonl、receipt.json；
  - 带 receipt.json 的目录永不视为废弃临时目录；
  - 未在 --allow-remove-snapshot 中点名的封板快照一律 keep；
  - 点名快照若在 store 内任何其他 JSON/JSONL 元数据中仍被 snapshot_id 或 materialization_key 引用，拒绝删除。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path


def _load_json(path: Path) -> dict:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _metadata_texts(root: Path) -> list[tuple[Path, str]]:
    skip_dirs = {"factor_values", ".git"}
    out: list[tuple[Path, str]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if d not in skip_dirs and not d.startswith(".tmp")
        ]
        for fn in filenames:
            if fn.endswith((".json", ".jsonl")):
                p = Path(dirpath) / fn
                try:
                    out.append((p, p.read_text(encoding="utf-8", errors="ignore")))
                except Exception:
                    continue
    return out


def main() -> int:
    argv = sys.argv[1:]
    if not argv:
        raise SystemExit("usage: cleanup.py <store_root> [--execute] [--allow-remove-snapshot SID ...]")
    root = Path(argv[0]).resolve()
    execute = "--execute" in argv[1:]
    allow_sids: set[str] = set()
    i = 1
    while i < len(argv):
        if argv[i] == "--allow-remove-snapshot" and i + 1 < len(argv):
            allow_sids.add(argv[i + 1])
            i += 2
        elif argv[i] == "--execute":
            i += 1
        else:
            i += 1

    texts = _metadata_texts(root)
    actions: list[dict] = []

    # 1) .tmp-* 废弃临时目录（只扫描已知输出父目录的第一层子项）
    tmp_parents = [root, root / "reports", root / "applications", root / "factor_values", root / "derived_inputs"]
    seen_tmp: set[Path] = set()
    for parent in tmp_parents:
        if not parent.is_dir():
            continue
        for child in sorted(parent.iterdir()):
            if not child.is_dir() or not child.name.startswith(".tmp"):
                continue
            c_res = child.resolve()
            if c_res in seen_tmp or not str(c_res).startswith(str(root) + "/"):
                continue
            seen_tmp.add(c_res)
            if (c_res / "receipt.json").exists():
                actions.append({"path": str(c_res), "kind": "tmp_dir", "action": "keep", "refused": False, "reasons": ["has_receipt_not_stale"]})
            elif execute:
                shutil.rmtree(c_res)
                actions.append({"path": str(c_res), "kind": "tmp_dir", "action": "remove", "refused": False, "reasons": ["stale_tmp_without_receipt"]})
            else:
                actions.append({"path": str(c_res), "kind": "tmp_dir", "action": "would_remove", "refused": False, "reasons": ["stale_tmp_without_receipt"]})

    # 2) 封板因子值快照（默认全保留，仅显式点名且零外部引用才删）
    snaps_root = root / "factor_values" / "snapshots"
    if snaps_root.is_dir():
        for snap_dir in sorted(snaps_root.iterdir()):
            if not snap_dir.is_dir() or snap_dir.name.startswith("."):
                continue
            s_res = snap_dir.resolve()
            if not str(s_res).startswith(str(snaps_root.resolve()) + "/"):
                continue
            sid = snap_dir.name
            manifest = _load_json(snap_dir / "manifest.json")
            mk = manifest.get("materialization_key")
            if sid not in allow_sids:
                actions.append({"path": str(s_res), "kind": "sealed_snapshot", "action": "keep", "refused": False, "reasons": ["sealed_snapshot_default_keep"]})
                continue
            # 只允许在 store 根下的元数据文件被扫描，永不考虑删除 registry/ledgers 自身
            refs: list[str] = []
            for mp, text in texts:
                mp_res = mp.resolve()
                if str(mp_res).startswith(str(s_res) + "/"):
                    continue  # 快照自身 manifest 不算外部引用
                rel = mp_res.relative_to(root)
                # 明确保护账本/审计文件（它们只作为引用来源读取，绝不作为删除目标）
                pat_sid = r"(?<![A-Za-z0-9_.-])" + re.escape(sid) + r"(?![A-Za-z0-9_.-])"
                if re.search(pat_sid, text):
                    refs.append(str(rel))
                    continue
                if isinstance(mk, str) and mk and mk in text:
                    refs.append(str(rel))
            # 快照目录内若已有 receipt.json 且带不可变声明，仍需满足零外部引用条件
            if refs:
                actions.append({"path": str(s_res), "kind": "sealed_snapshot", "action": "keep", "refused": True, "reasons": ["still_referenced:" + ",".join(sorted(set(refs))[:5])]})
            elif execute:
                shutil.rmtree(s_res)
                actions.append({"path": str(s_res), "kind": "sealed_snapshot", "action": "remove", "refused": False, "reasons": ["explicit_allow_and_zero_refs"]})
            else:
                actions.append({"path": str(s_res), "kind": "sealed_snapshot", "action": "keep", "refused": False, "reasons": ["dry_run_zero_refs_candidate"]})

    print(json.dumps({"mode": "execute" if execute else "dry-run", "actions": actions}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```
<!-- cleanup-snippet:end -->

使用方式（bash 示例）：

```bash
# 保存片段后：第一步永远先 dry-run（mode="dry-run"，不删除任何文件）
python3 /tmp/factor_store_cleanup.py /path/to/factor_store

# 只清理无 receipt.json 的废弃 .tmp-* 目录（仍不删任何未点名封板快照、不碰账本与审计）
python3 /tmp/factor_store_cleanup.py /path/to/factor_store --execute

# 确认某孤儿快照零引用且要清理时，再逐个显式 --allow-remove-snapshot 点名（被引用者仍 refused=true 保留）
python3 /tmp/factor_store_cleanup.py /path/to/factor_store --execute --allow-remove-snapshot <orphan_snapshot_id>
```

即使误把 `holdout_ledger.jsonl`、`approved_default.json` 或被引用快照 ID 传进 `--allow-remove-snapshot`，脚本也只会遍历快照目录和 `.tmp-*` 目录，且账本/审计/注册表文件根本不在候选集合中，因此永远不会被删除。清理前后都应跑一次只读 `qstock-factor inspect --store-dir /path/to/factor_store` 核对 `approved_default` 与 `holdout.holdout_state` 未变。

---

## 9. 可选外部调度示例（首版不接 `qstock-scheduler close`，不自动安装 launchd/cron）

首版**不**把 `qstock-factor` 挂进 `qstock-scheduler close`（`close` 子命令树与 MCP 工具面保持不变），也**不自动安装**任何 `launchd` plist 或 `cron` 条目。如果人类运维人员希望用外部调度器周期性生成 LP 信号，必须自己先满足以下前置条件，再自行复制示例配置：

1. **输入快照已封板且 `ready`**：当日的 D0 输入快照已通过 `freeze-input-snapshot` 封板并 `--verify` 通过，`manifest.json` 的 `date_end`（或实际覆盖最大交易日）达到目标信号日 `T`，`partial_test_mode` 不为 `true`。
2. **目标交易日已收盘且数据入库完成**：必须晚于目标交易日收盘与行情入库完成时间（并确认上游日线与复权因子、预收价、涨跌停价、行业映射当日分区齐备）。严禁盘中用未收盘行情生成 `planned_at_signal_close` 信号。
3. **显式固定清单与基准**：调度脚本写死 `--factor-set-manifest` 的具体文件路径与预期 `manifest_hash`（先核对 SHA），显式传 `--benchmark-weights` 与 `--store-dir`，避免调度中途有人切换 `approved_default` 导致行为漂移；若确需跟随默认指针，须在脚本内先 `inspect` 记录所用指针哈希并落审计日志。
4. **信号模式日期约束**：`apply --mode signal` 只能传 `--as-of-date YYYY-MM-DD`，**不能传 `--start`/`--end`**；首次上线前先在非生产 store 根演练并人工核对 `weight_stage`、`skipped`/`hold_prev` 计数与 LP 状态分布。
5. **不自动联网抓数、不自动审批/解封**：外部调度脚本只消费已就绪的本地输入快照，不自行抓 baostock（避免租约冲突和日预算耗尽），不传 `--unseal-id`，不改默认指针。

以下为人类可手动采纳的 `cron` 参考行示例（**仅示例，仓库不会自动安装**；例如在每个交易日 18:30 本机时间触发外部包装脚本 `/opt/qstock/bin/run_daily_lp_signal.sh 20261228`，实际调度应传入动态交易日并自行加锁防并发重叠）：

```cron
# 示例仅供参考，不自动安装到系统 crontab；包装脚本内部先核对输入快照 manifest.json 的 date_end >= 目标日
30 18 * * 1-5 /opt/qstock/bin/run_daily_lp_signal.sh >> /var/log/qstock/factor_signal.log 2>&1
```

包装脚本内部的核心调用（仅示例，运行前确认输入快照当日已封板就绪）：

```bash
qstock-factor apply \
  --mode signal \
  --store-dir /path/to/factor_store \
  --input-snapshot /path/to/input_snapshots/20261228 \
  --factor-snapshot /path/to/factor_snapshots/snap_20261228 \
  --factor-set-manifest /path/to/factor_store/factor_sets/gtja191_approved/1.json \
  --benchmark-weights /path/to/benchmark_weights/20261228/manifest.json \
  --risk-model cne5_avail_report14_v1 \
  --as-of-date 2026-12-28 --limit-detection-mode exact_raw_limit_price
```

同理，`launchd` 的 `StartCalendarInterval` 方案也只作为人工部署参考；调度失败应告警并保留失败 JSON 与 `run_id`，不自动重试 `--unseal-id` 或修改参数。

---

## 10. 故障排查速查表

| 现象 / `error_kind` | 退出码 | 含义与正确处理（禁止绕过） |
|---|---|---|
| `store_root_invalid` | 1 | `--store-dir` 位于 git 工作树内（含任一父目录有 `.git`）或路径不可创建/不可写；改用仓库外的独立目录（默认 `~/.local/share/qstock/factor_store`） |
| `no_approved_default` | 1 | 未传 `--factor-set-manifest` 且 store 尚无 `approved_default.json`；显式传清单路径或由人类完成第 6 节审批设默认 |
| `manifest_hash_mismatch` / `manifest_schema_invalid` | 1 / 1 | 清单文件内容或引用被改坏/哈希不符；从原始生成处恢复清单或重新注册新版本，不手改哈希字段 |
| `factor_set_version_conflict` | 1 | 同 `factor_set_id`+`version` 已存在不同 recipe，或 `--emit-candidate-manifest` 目标/sidecar 已存在；递增版本号或换新输出路径 |
| `research_config_mismatch` | 2 | 5 个研究锁键与清单冻结锁不一致；改用匹配清单或重新物化，不能靠改残差模式硬跑默认清单 |
| `input_snapshot_not_ready` / `partial_snapshot_forbidden` | 1 | 输入快照不存在、manifest 非 v1、SHA/行数不符或为 `partial_test_mode=true`；回到 D0 手册重新封板完整输入快照 |
| `holdout_sealed` | 1 | 请求窗口触及 `2022-01-04` 起且未持有效授权；缩回非 Holdout 窗口，或停止并由人类走第 7 节一次性授权 Runbook |
| `holdout_already_unsealed` / `holdout_unseal_denied` | 1 | 一次性授权已消费或不匹配；不得重试，更不得删账本；若要新窗口只能另起独立评估决策并经全新 HITL 流程（且全局已进入 `unsealed_once`） |
| `holdout_ledger_broken` / `holdout_state=broken` | 1 | 账本哈希链异常或 Holdout 已破封；停止一切解封与默认审批，首屏披露破封事实并审计文件系统操作记录 |
| `style_snapshot_not_materialized` | 1 | LP 需要的 9 风格暴露快照未物化；先确认输入快照派生输入与风险模型物化产物齐备，不用 0 填充伪造风格 |
| `benchmark_constraints_unavailable` | 1 | 基准 `b` 缺失或权重覆盖不可用；提供 `--benchmark-weights` 有效快照，禁止平摊 1.0 回退 |
| `recompute_check_failed` | 1 | 独立重算 `<1e-10` 未通过；临时目录不发布，本次结果无效，排查数据/非确定性来源 |
| `main_acceptance_not_met` | 1 | 加了 `--require-main-acceptance` 但 #408 主验收未过；读 stdout `acceptance_block_reasons` 与落盘 `summary.json` 如实汇报，不删 `main_acceptance` 标志冒充通过 |
| `ap_commit_mismatch` / `ap_lock_invalid` | 1 | 隔离 AP 环境的 git commit 或 lock sha256 与 pin 不符；用 `scripts/setup_factor_research_env.py` 重建隔离环境，不改 pin 常量 |
| `ap_ic_only_unavailable`（降级码，非退出码） | 0（主报告仍出） | AP 隔离 venv 不可用或 `ic_only` 桥超时降级；记录降级原因，主报告自研口径照常有效 |

---

**再次声明**：本手册所有命令与流程仅用于因子模型研究、对拍与组合验证；所有产出**非投资建议**。生产 staging 采集（#473–#475）与正式生产物化/17 情景主验收（#477/#478）在本手册交付时点尚未执行。


## 离线端到端冒烟脚本（代码验收辅助，非生产运行入口）

T11（#476）交付两个离线验收脚本，用于在全新临时 `<store_root>` 中证明代码管线闭环与门禁，**不连接 PG、不发起外部网络请求、不解封 Holdout**：

- `scripts/factor_offline_smoke_459.py`：构造合成输入快照与手工金标 `X_style`/`b`，通过因果价格反馈让真实 `materialize` 出的 GTJA 因子自然满足 `local_screen_abs_ir_v1`（`approval.status=draft`、`selection_source=local_screened`），随后跑 `research` → `apply --mode signal`（显式候选草稿）→ `apply --mode backtest`（`report_sim` + `--tc` 非默认对照臂）→ `inspect`，并做 Holdout sealed、`research_config_mismatch` 负控。
- `scripts/factor_413_real_panel_smoke_459.py`：只读消费 #413 持久工件 `stock_daily_qfq_nonholdout_20101222_20211231.parquet`（固定 sha256 校验、截取高覆盖非退市股票子集，日期严格 `<=2021-12-31`），跑同一管线闭环，并如实记录真实行情上 `local_screen_abs_ir_v1` 的自然筛选结果（若空集不放宽阈值，回退到显式非默认 draft 对照子集驱动 apply 冒烟并披露）。

运行方式（在非仓库目录建全新 `--work-dir`）：

```text
PYTHONPATH=src:. .venv/bin/python scripts/factor_offline_smoke_459.py --work-dir /tmp/t11-smoke-a
PYTHONPATH=src:. .venv/bin/python scripts/factor_413_real_panel_smoke_459.py --work-dir /tmp/t11-smoke-b
```

两脚本在子进程内拦截 `psycopg2.connect`/`psycopg.connect` 与 `socket` 连接并在退出时写出计数文件，证据 JSON 记录每步真实退出码、`recompute_check` 与上述计数。**冒烟通过只证明代码管线闭环与 Holdout 隔离，不代表 `main_acceptance_passed=true`、正式生产物化或外部生产采集已完成。**
