# Spec #459 T11 代码级全量集成验收报告（#476）

日期：2026-12-29  
性质：**代码级全量集成验收**。本报告证明四包代码、契约、离线冒烟与测试基线在仓库内闭环通过，**不等于生产数据已采集、生产因子已物化或正式主验收通过**。  
任务分支：`test/476-factor-spec-integration` → `--no-ff` 合回 `spec/459-factor-system`（按本票约定**不自动合入 `main`**）。  
机器可读证据总索引：[459-t11-integration-evidence.json](artifacts/459-t11-integration-evidence.json)

## 1. 验收结论摘要

| 验收维度 | 结果 | 证据位置 / 命令 |
|---|---|---|
| Spec 级全量 pytest（指定 `qstock_test_459`） | **2655 passed, 0 failed, 0 skipped**（430.50s，exit 0） | §2.1 |
| `factor-selection` skill 离线测试 | **36 passed**（3.66s，exit 0） | §2.1 |
| `mypy`（全新 cache）核心三包 + `qstock_factor` | **0 errors**（核心 145 文件、因子 52 文件，exit 0） | §2.2 |
| 外部契约 `39 CLI / 21 MCP` | `ok: true`；基线文件 git diff 为空 | §2.3 |
| `qstock-factor` 契约与 4 子命令黑盒测试 | `ok: true`（`command_count=4`、`error_kind_count=32`）；黑盒 5 passed | §2.3 |
| 离线端到端冒烟（零上游、零 PG、零越权 Holdout） | 合成因果面板 + #413 真实非 Holdout 面板两套全通过 | §3 |
| 生产库与 `qstock_test_qfq` 保护 | 表清单与逐表精确行数前后完全一致；DML 与回滚增量均为 0 | §4.1 |
| Spec 任务测试库清理 | 8 个任务/临时库全部 DROP；`LIKE 'qstock%_459_%'` 返回 0 行；保留 `qstock_test_459` | §4.2 |
| 合入 `main` 与生产执行 | 未执行（按约定留待用户审核与后续 HITL） | §5 |

## 2. 全量测试、类型检查与契约复核

### 2.1 全量 pytest

在独立因子域代码提交 `f3e6d031bc466a59bf9183a46bf706c7897ed896` 上，从主检出目录（含 `.venv`）执行：

```bash
QSTOCK_TEST_PG_DSN=postgresql://localhost/qstock_test_459 \
QSTOCK_TEST_MAINT_DSN=postgresql://localhost/postgres \
.venv/bin/pytest tests/ -q
```

输出末行：

```text
2655 passed in 430.50s (0:07:10)
```

- 无超时、无中断、无 skip、无失败（含 `tests/cli` 与 `tests/mcp` 注入 `PG_DSN`/`MCP_PG_DSN` 的真实 PG 测试）。
- 本票新增的 2 条回归测试包含在这 2655 项中。
- `factor-selection` skill 测试：`.venv/bin/pytest skills/factor-selection/tests/ -q` → **36 passed in 3.66s**。

### 2.2 mypy 清零（109 → 0）

接手时实测基线：`mypy src/qstock_cli src/qstock_core src/qstock_mcp` 有 65 errors（13 文件），`mypy src/qstock_factor` 有 44 errors（13 文件），合计 **109 errors**。T11 采用**纯类型层修正**（类型标注补齐、`cast`、局部变量名避循环/内建冲突、`map(int, np.flatnonzero(...))` 化、第三方存根缺失处 `# type: ignore[import-untyped]`），不改运行时逻辑、不改 `data/` 资源、不改 `pyproject.toml` 或契约文件（提交 `a7b7e30935fc2030019230b7d63f02f77070ee89`，26 个文件）。

在干净代码检出上用全新临时 `MYPY_CACHE_DIR` 复跑：

| 命令 | 结果 |
|---|---|
| `.venv/bin/mypy src/qstock_cli src/qstock_core src/qstock_mcp` | `Success: no issues found in 145 source files`（exit 0） |
| `.venv/bin/mypy src/qstock_factor` | `Success: no issues found in 52 source files`（exit 0） |

补充：`.venv/bin/ruff check src/qstock_factor scripts/factor_offline_smoke_459.py scripts/factor_413_real_panel_smoke_459.py` → `All checks passed!`。`qstock_cli`/`qstock_core` 既有 8 个未改运行行文件上存在历史 ruff 告警，按最小改动纪律未顺手格式化无关代码（mypy 不受影响）。

### 2.3 外部契约与因子契约

- 外部契约：`.venv/bin/python scripts/qstock_external_contract.py verify --baseline docs/contracts/qstock-external-contract.json` → `"ok": true`，`cli_commands` 与 `mcp_tools` 的 `missing`/`unexpected`/`schema_changed` 均为空；`git diff origin/main -- docs/contracts/qstock-external-contract.json` 为空（39 条 CLI 命令、21 个 MCP 工具保持与 `origin/main` 完全一致）。`pyproject.toml`、两份契约 JSON 与 `src/qstock_factor/data/` 相对本票开工前的 spec 基线 `8e6685d` 均为零 diff。
- 因子契约：`.venv/bin/python scripts/qstock_factor_contract.py verify` → `{"ok": true, ..., "command_count": 4, "error_kind_count": 32}`。4 子命令黑盒测试 `tests/factor/test_factor_cli_contract.py` → **5 passed**。本票未新增子命令或 `error_kind`。
- 环境注意（记录事实，未改 `pyproject.toml`）：本机 `.venv` 原先装有 `mcp==2.0.0`，其生成的 MCP 工具 inputSchema 会额外带 `"title"` 字段，导致外部契约 verify 误报差异。用户已将本机 `.venv` 升级到 `mcp==2.4.1` 后 `ok: true`。`pyproject.toml` 仍为未设下限的 `"mcp>=2"`，其它环境若解析到旧版 `mcp 2.0.0` 仍会复现 schema 字段差异——是否在后续独立票收紧 `pyproject.toml` 的 `mcp` 版本下限交由用户决定（T11 不改依赖声明）。

### 2.4 基线债务的前置清理（独立 issue / PR 回 `main`，再回合 spec）

`spec/459-factor-system` 起点上的两处存量红灯均来自 `main`（实测 `HEAD..origin/main` 起点为 0，纯 `main` 既有债务）。为避免污染 #476 变更面，按仓库规则单独建票、切 `main` 分支、PR 合入 `main`，再把 `main` 合回 `spec/459-factor-system`：

1. **#483 / PR #484（ADR rc1 基线门禁 5 项失败）**：
   - 提交 `517fb779722ba7906313a65350f3d4c5e1c378f6` 合入 `main`（merge `36c6990c9a6338bb52b2f88e7d19603da47108f9`），回合 spec 提交 `0db1e7b1e4ef63846838581e4b793b3e61d43ad6`。
   - 按用户逐篇拍板归并 ADR 0005、0024、0030、0034、0036 当前有效事实正文，被推翻旧口径移入 `Considered Options`，#416/#445 的 prod 备份还原 zt_pool 检查 tip 落入数据字典与 `docs/zt-pool-repair-cli.md`。未修改测试正则。
   - 结果：`tests/infra/test_adr_baseline.py` 由 `5 failed, 34 passed` 恢复全绿；`tests/infra tests/factor` 402 passed。
2. **#485 / PR #486（全量 `pytest tests/` 的 3 个 `main` 既有测试失败）**：
   - 在 `origin/main`（`36c6990`）干净 worktree 上逐一复现了 3 个失败，证明非 #459 引入：
     - `test_cli_close_default_sections_unchanged`：期望 `CLOSE_SECTIONS` 元组未跟上 `main` 已加的 `"index_minute60"`；
     - `test_upstream_response_resets_connection_failure_count`：测试仍用 `adjustflag="3"` 当非法内容，而 `main` #451 已合法化 `{2,3}`（改为 `"9"`，仍测同一熔断计数重置语义）；
     - `test_close_batch_treats_planned_absent_as_success`：非目标节 `index_minute60` 未 stub 触发真实外网抓取失败，且 `zt_pool` `planned_absent` 后空池导致 `auction_snapshot` 报错（补齐对应 stub 与非目标池夹具，不改 scheduler 行为）。
   - 提交 `0a9aaacc5119e6cd4e638bc8a734f5e9ff5f1c61` 经 PR #486 合入 `main`（merge `5edc030e66b7fdf4b7aa33d93e4e19d80a4cb85e`），回合 spec 提交 `8e6685da1b5a850be274055b85a9c74127b47da1`（#476 任务分支 merge `55081911ab952e3625aa7320a1cd2d4489e5599b` 一并合入）。

## 3. 离线端到端冒烟（可复现脚本已入库）

可复现入口脚本（纯离线，子进程内拦截 `psycopg2.connect`/`psycopg.connect` 与 `socket` 连接并落盘计数，退出前汇总 JSON）：

- `scripts/factor_offline_smoke_459.py`：合成面板 + 因果价格反馈闭环；
- `scripts/factor_413_real_panel_smoke_459.py`：#413 落盘非 Holdout 真实日线前复权切片 + 000905 真实指数点位。

两套冒烟均走**真实 `materialize` CLI 计算因子值**（非手工伪造因子列），随后走 `research --run-selection-rule local_screen_abs_ir_v1 --emit-candidate-manifest` 产出候选草稿清单、显式传 `--factor-set-manifest` 调 `apply --mode signal` 与 `apply --mode backtest`，最后调 `inspect`。证据文件原样入库：

- 合成冒烟证据：[459-t11-offline-smoke-a-evidence.json](artifacts/459-t11-offline-smoke-a-evidence.json)
- 真实面板冒烟证据：[459-t11-offline-smoke-b-evidence.json](artifacts/459-t11-offline-smoke-b-evidence.json)

### 3.1 关键指标核对

| 核对项 | 冒烟 A（合成因果面板） | 冒烟 B（#413 真实面板切片） |
|---|---|---|
| 面板规模 | 60 股，2010-12-01–2022-01-14（含 Holdout 行用于截断测试） | 150 股 × 2431 交易日 = 364,650 行，`2012-01-04`–`2021-12-31`（**0 行 Holdout**） |
| 输入来源 | 本地合成 parquet + 22 键哈希封板 `input_data_version` | 本地落盘 #413 parquet（sha256 `39ddb98f…b25d7ca`）+ #413 `000905` 指数 parquet，零上游请求 |
| `materialize` | exit 0，receipt `recompute_check.passed=true`（stdout 顶层无 `recompute_check_passed` 字段，按 receipt 核验） | exit 0（140.05s），receipt `recompute_check.passed=true` |
| `local_screen_abs_ir_v1` 候选生成 | 首轮未选出（exit 2 `invalid_arguments`，与规则定义一致）；因果反馈第 2 轮选出 `Alpha2, Alpha6, Alpha54` | **无需任何反馈自然选出** `Alpha1, Alpha61, Alpha83, Alpha114, Alpha163` |
| 候选清单审批状态与标记 | `approval.status="draft"`、`selection.selection_source="local_screened"`，未动 `approved_default.json` | `approval.status="draft"`、`selection_source="local_screened"`，manifest sha256 `65280202…d6f4` |
| `research` 重算与截断 | exit 0，`recompute_check_passed=true`，加载最大交易日 `< 2022-01-04` | exit 0（24.93s），`recompute_check_passed=true`，加载最大交易日 `< 2022-01-04` |
| 参数锁门禁（非默认参数注入） | 非默认 `RESEARCH_LOCK_KEYS` 触发 `research_config_mismatch`（exit 2） | 同左（exit 2） |
| `apply --mode signal`（显式 draft manifest） | exit 0，`recompute_check_passed=true` | exit 0（2.01s），`recompute_check_passed=true` |
| `apply --mode backtest`（显式非默认对照臂 `report_sim --tc 0.003`） | exit 0，`recompute_check.passed=true` / `recompute_check_passed=true`；`comparison_arm=true`，`main_acceptance_passed=false`（非默认对照臂与未批默认 manifest 导致，符合预期） | exit 0（2.79s），同左，`holdout_metrics_included=false` |
| Holdout 负面控制 | 越界窗口 / `as-of-date` 请求全部 exit 1 `holdout_sealed` | `materialize` 越界 exit 1、`signal --as-of-date` 越界 exit 1 `holdout_sealed` |
| Holdout 账本与默认指针 | 事件数 `0`、账本文件未生成、`approved_default.json` 未生成、`holdout_state="sealed"` | 同左 |
| 上游请求 / PG 连接 / PG 写入 | **0 / 0 / 0**（11 个 counter 文件复核总和 0/0） | **0 / 0 / 0**（8 个 counter 文件复核总和 0/0） |

注：冒烟中的 `main_acceptance_passed` 均为 `false`，这是冒烟使用非默认候选/对照臂的预期结果；本票不宣称正式 `main_acceptance_passed=true`。完整生产验收仍需批准的默认清单、官方文号核验及 Holdout 一次性授权解封流程（#477/#478）。

### 3.2 冒烟发现并修复的 2 个真实研究层缺陷

此前研究测试直接用已知收益构造因子值，未触发以下两条路径；T11 用真实 `materialize` 因子跑通管线时暴露并已修复（均在 `src/qstock_factor/research/engine.py`，契约零变化）：

1. **`N=m` 的 insample Top-N IC 自洽断言误报（>80 个就绪 t0 且 IC 非常数时崩溃 `AssertionError`）**
   - 根因：`topn_grid_for(m)` 恒包含 `n_sel == m_cnt`；`report_insample_topn` 在 `len(w_t0_ready) > 80` 时按 `holding_bars` 对 `t0_eval` 抽样，导致 `n_sel == m_cnt` 的分组均值与 Alpha Model 全量就绪 t0 的 `model_ic_mean` 不一致，硬断言 `abs(diff) < 1e-12` 失败退出。
   - 修复：`ck == "report_insample_topn" and n_sel == m_cnt` 时使用完整 `w_t0_ready` 并直接引用 `t0_info` 中的全截面 IC/样本数生成 `tn_rows` 与 summary，保证磁盘 parquet、summary 和独立 `recompute_check` 三者一致。
   - 回归测试（先 RED 后 GREEN）：`tests/factor/test_research_engine_cli.py::test_research_topn_nm_consistency_long_selection_nonconstant_ic`。
2. **窄窗口缺少 `selection` 样本时误报 `recompute_check_failed`**
   - 根因：当 `--start/--end` 只覆盖 `dev_repro`（如 `2012-01-04`–`2017-04-28`）时，`selection` 区间无数据，`topn_ic_daily.parquet` 不写入 `selection` 行，但 `topn_summary` 仍追加了 `t_obs=0` 的空组，导致报告独立重算判定 summary 与 parquet 不一致并以 `recompute_check_failed` 退出（虽然所有 `max_abs_diff` 都是 0）。
   - 修复：`if not t0_iter: continue` 跳过空区间分组，与 `single_factor` 无数据跳过模式一致。
   - 回归测试（先 RED 后 GREEN）：`tests/factor/test_research_engine_cli.py::test_research_narrow_window_empty_selection_split_recompute_check_ok`。

## 4. 生产数据保护与测试库清理

### 4.1 `qstock_prod` 与 `qstock_test_qfq` 保护核验

在只读事务（`default_transaction_read_only=on`）下比对全量 pytest 前后的精确快照：

| 数据库 | 表数（前/后） | 表集合一致 | 逐表精确行数合计（前/后） | `tup_inserted` / `tup_updated` / `tup_deleted` / `xact_rollback` 增量 |
|---|---|---|---|---|
| `qstock_prod` | 41 / 41 | 是 | 17,675,843 / 17,675,843（每表精确一致） | 0 / 0 / 0 / 0 |
| `qstock_test_qfq` | 27 / 27 | 是 | 13,713,230 / 13,713,230（每表精确一致） | 0 / 0 / 0 / 0 |

两库前后仅有的 `pg_stat_database` 活动增量是只读查询（`xact_commit` 各 +34，`tup_returned`/`tup_fetched` 只读扫描量），没有任何写行或回滚事务。共享 `qstock_test` 与其它 spec 的历史测试库未做任何改动。

### 4.2 任务测试库清理与保留项

已执行 DROP（含 `WITH (FORCE)`）的 8 个数据库：

- 既有任务库：`qstock_test_459_462`、`qstock_maint_459_462`
- 本票任务库与辅助库：`qstock_test_459_476`、`qstock_maint_459_476`、`qstock_test_459_476w`、`qstock_maint_459_476w`
- 本票为复现 `main` 基线临时建的库：`qstock_test_main_base`、`qstock_maint_main_base`

清理后实测 SQL：

```sql
SELECT datname FROM pg_database WHERE datname LIKE 'qstock%_459_%';
-- 结果：0 行

SELECT datname FROM pg_database WHERE datname = 'qstock_test_459';
-- 结果：1 行（qstock_test_459 保留，含 Spec 级验收 schema/数据）
```

## 5. 提交、分支合并状态与未执行项

### 5.1 提交链

| 内容 | Commit / Merge SHA |
|---|---|
| ADR 基线修复（#483 → PR #484 → `main`） | `517fb779722ba7906313a65350f3d4c5e1c378f6` → merge `36c6990c9a6338bb52b2f88e7d19603da47108f9`（回合 spec `0db1e7b1e4ef63846838581e4b793b3e61d43ad6`） |
| 3 个存量测试修复（#485 → PR #486 → `main`） | `0a9aaacc5119e6cd4e638bc8a734f5e9ff5f1c61` → merge `5edc030e66b7fdf4b7aa33d93e4e19d80a4cb85e`（回合 spec `8e6685da1b5a850be274055b85a9c74127b47da1`） |
| T11 mypy 纯类型清理（26 文件） | `a7b7e30935fc2030019230b7d63f02f77070ee89` |
| T11 任务分支合入最新 spec 分支 | `55081911ab952e3625aa7320a1cd2d4489e5599b` |
| T11 研究缺陷修复、回归测试、冒烟脚本与文档 | `f3e6d031bc466a59bf9183a46bf706c7897ed896` |
| T11 验收报告与机器证据入库（本文件与 artifacts） | 提交后见 #476 / #459 完成评论中的最终 HEAD 与 merge SHA |

### 5.2 非目标与未执行项（保持 HITL 边界）

以下事项本票明确**未执行**（代码完成 ≠ 生产执行）：

1. D1-b 财报大回补及外部生产 staging 采集（#473、#474、#475 仍待探针/HITL 条件）。
2. P1 生产默认因子快照物化与默认指针审批（#477）。
3. 正式 17 情景生产主验收（`main_acceptance_passed=true`）及 Holdout 一次性授权解封（#478）；本轮未调用 `holdout_admin grant` 或消费任何授权。
4. 印花税/ST 与涨跌停规则官方文号人工核验（#460、#461 仍为 `ready-for-human`）；`STAMP_TAX_OFFICIAL_TEXT_VERIFIED` 与 `LIMIT_RULE_OFFICIAL_DOC_VERIFIED` 仍为 `False`。
5. 未修改 `pyproject.toml` 的 `mcp>=2` 版本约束（本机 `mcp` 已升 `2.4.1`；旧 `mcp==2.0.0` 下的外部契约 `title` 差异现象已记录于 §2.3）。
6. 未自动把 `spec/459-factor-system` 合入 `main`。Spec 分支回 `main` 的 PR 由用户按仓库流程审核合并；合并前 #459 主票保持开放。
