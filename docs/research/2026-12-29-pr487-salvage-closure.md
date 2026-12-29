# PR #487 打捞闭包盘点（Spec #459 → Map #488）

- **Issue**: [#490](https://github.com/daanZao/q_stock_skills/issues/490)（父地图 [#488](https://github.com/daanZao/q_stock_skills/issues/488)）
- **执行日期**: 2026-12-29
- **只读分析基线**:
  - 旧分支 HEAD（PR #487 head，`origin/spec/459-factor-system`）= `a95587a1d9e8479fe98cc8720227f90251f5ce4c`（下文简称 `a95587a`，所有行号均指此提交）
  - 目标基线 `origin/main` = `5edc030e66b7fdf4b7aa33d93e4e19d80a4cb85e`
  - 对比规模：`origin/main...a95587a` 共 151 个文件变更（+46,870 / −76），含 31 个混杂提交（源码、D0 staging、CNE5/LP、research、approval/Holdout、skill、测试与文档混在同一分支演进）。
- **方法与红线执行声明**: 全程纯本地静态阅读（`git show` / `git grep` / AST 扫描 / `nl` 行号核对），在独立 worktree `/tmp/wt-490` 写本报告，以只读 detach worktree `/tmp/read-487` 读取旧代码。**未发起任何上游请求（baostock/Tushare/fuyao/HTTP），未连接或写入任何 PostgreSQL，未运行 pytest，未修改任何分支的 `src/` 或测试文件，未触碰主工作区与用户 AP checkout，未派嵌套子代理。** 本文件是研究盘点，不替 #493 拍板；凡需产品/口径取舍处明确标为「#493 待拍板」。

## Map #488 已拍板基线（本报告判据来源）

- **保留**: 自有因子库与算子库（GTJA191 DSL/AST/ops/engine）、数据落盘与研究前置暂存（D0 staging）、不可变输入与因子值 Parquet 快照 + `materialize`。
- **研究/回测/统计/报告/分层**: 由外部 AlphaPurify 承担——git submodule `vendor/AlphaPurify` 锁定 `qmain` 提交（带 F1–F4/E1/E2），隔离 venv `--no-deps` 安装（`polars==1.35.2`），主进程经**子进程桥**调用；薄桥**绝不重算 IC、分层收益、换手率或绩效**，报告用 `fig.write_html()`；主进程绝不 import `alphapurify`。
- **裁掉**: `risk/`（CNE5）、LP/`apply/` 回测、`research/` 自建引擎/统计/横截面/报告/辅助模块（`engine.py`/`stats.py`/`cross_section.py`/`report.py`/`auxiliary.py` 等）、`domain/selection_rules.py`（`local_screen_abs_ir_v1`）、Holdout 账本（`store/holdout.py` 与门禁）、`report191` 默认审批与切换门禁（`store/registry.py`/`manifests.py` 的 `approved_default` 体系）。
- **下游票口径**: 关闭 #478/#473/#474/#461；#477 收窄为仅 191 原始因子物化；#475（267 只退市股原始行情+复权因子补采）保留但剥离死 DAG 引用；#460 保留但降级为 AP `tax_rate`/交易规则的证据输入（不再产出本地 LP 参数门禁）。
- **包边界**: 第四包 `qstock_factor` 是否保留及命名由 #493 决定；不变约束是零 PG、零上游、不 import 入口包（`qstock_cli`/`qstock_mcp`）、主进程不 import `alphapurify`。`origin/main` 与 `a95587a` 当前均**没有** `.gitmodules` 或 `vendor/` 目录，`vendor/AlphaPurify` submodule 是 #488/#493 的**新建项**。

---

## 1. `domain/` 与因子计算闭包

### 1.1 `domain/` 依赖图（纯最小闭包 vs 裁剪枝）

`a95587a` 的 `domain/` 共 9 个 `.py`（含 `__init__.py`，合计 3,343 行；行数按 `splitlines()` 计，下同）：

```text
constants.py (70L, 纯 stdlib json/hashlib)
  ├─> resources.py (49L, importlib.resources 读 data/*.json)
  ├─> domain/ops.py (470L, 仅 import numpy)                          [纯保留]
  ├─> domain/ast_parser.py (495L, 仅 stdlib unicodedata/typing)      [纯保留]
  │      └─> domain/formula_registry.py (194L, constants+resources+ast_parser) [纯保留]
  ├─> domain/price_scale.py (173L, 仅 numpy)                         [纯保留]
  │      └─> domain/engine.py (692L, 仅 constants/resources/ops/price_scale/universe/ast_parser/formula_registry)
  │                                                                  [纯保留，零 risk/selection/apply/Holdout import]
  ├─> domain/universe.py (169L, stdlib bisect + constants.INDUSTRY_39)
  │      ├─ 保留: bare_stock_code / is_hs_a_share_code / compute_universe_mask（约 65 行）
  │      └─ 裁剪: IndustryRecord / IndustryAssignment / compute_x_industry（L30-40, L116-169，CNE5 X_industry 虚拟变量）
  └─> domain/contracts.py (597L, jsonschema + constants + resources)
         ├─ 保留: file_sha256 / frozen_*_config / INPUT_DATA_VERSION_PAYLOAD_KEYS + compute_input_data_version（约 120 行）
         └─ 裁剪: manifest 审批/hash 校验、local_screen gate、strategy_params、research metrics 校验（约 475 行）

domain/selection_rules.py (552L, numpy + constants + contracts)
  └─ [整文件裁掉] 仅被 store/manifests.py:16 与 tests 引用；engine/snapshots/ops/ast_parser 均不 import 它
```

**关键事实（纠正一个容易误判的直觉）**：
1. `domain/engine.py`、`ops.py`、`ast_parser.py`、`price_scale.py`、`formula_registry.py` **没有任何一行 import `risk/`、`selection_rules`、`apply/`、`research/`、`store/holdout.py` 或 `registry.py`**。`engine.py` 的全部内部 import 为：`..constants`、`..resources`、`.ops`、`.price_scale`、`.universe as universe_mod`、`.ast_parser`、`.formula_registry`。
2. `engine.py` 与裁剪域的耦合是**间接、边缘且很容易切除的**：
   - `universe.py` 为 `INDUSTRY_39` 引了 `constants`，并把 `compute_x_industry` 放在同一文件——裁掉 `compute_x_industry` 后 `universe.py` 对 `constants` 的 import 也可去掉。
   - `store/snapshots.py` 顶层 `from qstock_factor.domain import contracts` 只调了 `contracts.validate_manifest`（`_load_factor_set_manifest` L93）；`store/input_snapshot.py` 只调 `contracts.compute_input_data_version`——`contracts.py` 庞大的校验面完全是被 `snapshots.py` 的 manifest 加载拉进来的，而不是因子计算需要。
   - `selection_rules.py` 只挂在 `store/manifests.py` 上，与引擎链完全无关。

### 1.2 纯最小闭包清单（计算 191 个 GTJA191 原始因子并落 Parquet 的最小集合）

| 模块 / 资产 | 文件与关键符号 | 在闭包中的作用 | 裁剪需求 |
| --- | --- | --- | --- |
| 基础常量与哈希 | `constants.py`：`GTJA191_FORMULA_SET_HASH` L19、`FROZEN_*_SHA256` L20-21、`FORMULA_VERSION` L23、`OP_SEMANTICS_VERSION` L24、`PRICE_SCALE_POLICY_VERSION` L25、`UNIVERSE_RULE_VERSION` L28、`DELTA_FACTOR_NUMS` L36、`MAX_LOOKBACK_L` L43、`canonical_bytes`/`canonical_sha256` L52-68、`ENGINE_VERSION` L70 | 公式集哈希校验、引擎/版本标识、`materialization_key` | 裁 `INDUSTRY_39` L8、`STYLE_9` L15、`RISK_MODEL_*` L26-27、`DEV_REPRO_WINDOW`/`SELECTION_WINDOW`/`HOLDOUT_*` L30-33、`SCHEMA_FILES` L45（连带精简 `resources.load_schema` 或整删 `load_schema`） |
| JSON 资源加载 | `resources.py`：`load_frozen_config` L16、`load_formula_set_payload` L23、`load_canonical_formulas` L30（L32-37 `load_schema` 依赖 `SCHEMA_FILES`） | 读取冻结算子配置、公式集 payload、191 条 canonical 公式 | 仅删 `load_schema`（或保留空表），保留 3 个 GTJA JSON 加载 |
| 数据文件（`src/qstock_factor/data/`） | `gtja191_v1_canonical_formulas.json`（1,346 行 JSON）、`gtja191_v1_formula_set_payload.json`（944 行，含 `anchor_date='2010-12-22'` 与 SELF 递推参数）、`gtja191_v1_frozen_config.json`（57 行） | 191 条公式定义与算子/递推冻结参数 | **直接整文件拷贝**；其余 4 个 `.schema.json`（manifest 582L、strategy_params 139L、gate_snapshot 223L、metrics 652L）全部裁掉 |
| 算子库 | `domain/ops.py`（470L）：`ts_*`、`cs_*`、`rank_cs`、`ts_regbeta` 等纯 numpy 实现 | GTJA191 全部算子 | **直接整文件拷贝**（0 处耦合） |
| DSL 解析器 | `domain/ast_parser.py`（495L）：`parse_expression`、AST 节点、`ALLOWED_IDS` L34、`ALIAS_FUNC`/`ALIAS_ID`、规范化表达式 | 解析/校验 191 条 canonical 公式、识别 `DELTA` 精确函数节点 | **直接整文件拷贝**（0 处耦合） |
| 公式注册表 | `domain/formula_registry.py`（194L）：`FormulaRegistry`（校验 `formula_set_hash`、191 条 SHA256、`L_max==252`、round-trip canonical）、`default_formula_registry()`、`delta_factor_nums`、`self_factor_nums` | 因子定义唯一来源与版本哈希绑定 | **直接整文件拷贝**（0 处 risk/apply 耦合） |
| 价格尺度 | `domain/price_scale.py`（173L，详见 1.4） | `input_base_400_v1` 公共锚定 qfq 基、as-of 价格、VWAP、RET | **直接整文件拷贝**（0 处耦合） |
| Universe 掩码 | `domain/universe.py`：`bare_stock_code` L43、`is_hs_a_share_code` L59、`compute_universe_mask` L66（返回 `UniverseResult(mask, bj_excluded_count, excluded_suspended_stock_days, is_st_excluded_stock_days)`） | 非北交所/非 B 股/非 ST/非停牌过滤 | **裁剪拷贝**：删 L8-10 `INDUSTRY_39` import、L30-40 `IndustryRecord`/`IndustryAssignment`、L116-169 `compute_x_industry`，保留其余约 110 行；`listed_days` 与 pending 排除需在掩码或输入层补齐（见 1.5） |
| 计算引擎 | `domain/engine.py`（692L）：`FactorEngine` L164、`FactorInputArrays` L490、`RecursionCheckpoint`、`compute_factors` L552、`FactorPanelResult`、`CheckpointIntegrityError` | 非 DELTA 用公共 qfq 基一次算全窗；27 个 DELTA 逐日 `L_max=252` 窗口 as-of 重锚；`SELF` 递推 + checkpoint 校验（经核对 191 条 `canonical_string`，GTJA191 中**只有 Alpha143（num=143）一条公式含 `SELF` 标识**）；`_regbeta_filter`（A149 滚动窗口 126–252） | **直接整文件拷贝**（可选把 `inputs.universe_mask` 外部传入用于 pending/listed-days 过滤）；无需改引擎主逻辑 |
| 输入读取 | `store/input_snapshot.py`：`load_input_snapshot` L47-169（`LoadedInputSnapshot` dataclass） | 校验输入快照 manifest + 文件 SHA + 行数 + IDV，拼 `panel/daily.parquet` 为 `(T,N)` numpy 数组 | **裁剪拷贝**（去 `FactorCliError` 中多余 kind 或保留；确认 IDV 22 键口径不变，见 §2） |
| 因子值存储 | `store/runs.py`（130L）+ `store/snapshots.py`（524L） | `materialization_key`、原子写、幂等复用、分片 Parquet 读写与校验 | **裁剪拷贝**（详见 §2，必删 Holdout 门禁与 `approved_default` 指针回退） |
| 错误契约 | `errors.py`（75L）：`FactorCliError`（构造时断言 `error_kind in ERROR_KIND_TO_EXIT_CODE`）、`EXIT_CODES`/`ERROR_KIND_TO_EXIT_CODE`/`DEGRADATION_KINDS`/`ARTIFACT_SCHEMA_VERSIONS` | CLI 与 store 统一错误码 | **裁剪拷贝**：删 apply/risk/holdout/gate 专属 kind（`apply_*`/`risk_*`/`lp_*`/`unseal_*`/`holdout_*`/`no_approved_default` 等），同步重算 `tests/factor/test_factor_store.py` 的 `error_kind_table_closed_32` 断言与 `docs/contracts/qstock-factor-contract.json` |

### 1.3 `ops.py` / `ast_parser.py` / `engine.py` / `contracts.py` / `universe.py` 的精确耦合点

| 文件 | 对 risk / selection_rules / apply / 审批 / Holdout 的耦合位置与性质 | 处置 |
| --- | --- | --- |
| `domain/ops.py` | **0 处**。全文只 import `collections.abc.Sequence` 与 `numpy`；无 Universe、风险模型、门禁引用 | 整文件直接拷贝 |
| `domain/ast_parser.py` | **0 处代码耦合**。唯一需知悉的是 `ALLOWED_IDS`（L34）包含 `BENCH_CLOSE, BENCH_OPEN, MKT, SMB, HML`（以及 `DTM,DBM,TR,HD,LD`）：这是 GTJA191 公式内部引用的外部序列标识（Alpha75/149/181/182 用 `BENCH_CLOSE`/`BENCH_OPEN`，Alpha30 用 `MKT`/`SMB`/`HML`），**不是 CNE5/LP 耦合，不能删**，否则 6 条公式解析失败 | 整文件直接拷贝 |
| `domain/engine.py` | **无直接 import 耦合**。需注意三处边缘语义：<br>① L31 `_OPTIONAL_MISSING_IDS = {"BENCH_CLOSE","BENCH_OPEN","MKT","SMB","HML","RET"}`：外部序列未提供时填全 NaN 面板，对应因子结果为全 NaN 而不报错；<br>② `FactorInputArrays` L490 可选字段 `bench_close, bench_open, mkt, smb, hml` 及 L503 `universe_mask` 覆盖入口；<br>③ `_universe_mask_for` L526-540：未传 `inputs.universe_mask` 时调用 `compute_universe_mask(..., listed_mask=np.isfinite(inputs.raw_close))`，**上市掩码仅等价于 `raw_close` 非 NaN** | 整文件拷贝；外部序列（benchmark / MKT/SMB/HML）的接法见下方「价格与外部序列」和 §3 |
| `domain/contracts.py` | **约 53%（≈315/597 行）直接绑定被裁体系**：<br>• `RESEARCH_CONFIG_KEYS` / `compute_research_config_hash`（含 `risk_model_version`、`style_columns`、`industry_columns`、`residual_scale_mode`）——研究配置耦合<br>• `compute_manifest_hash` / `refresh_hashes` / `migrate_manifest_add_warmup`——Factor Set 审批配方哈希<br>• `validate_manifest` L190-339：含 `report191` 规则、`SELECTION_WINDOW` 与 `HOLDOUT_START` 禁选窗口、`gate_metrics_snapshot_ref`、`approval.status=="approved_default"` 时强制 `external_input_status=="ready"` 及 `style_snapshot_ref` 的 `x_style_payload_index/v1` 段 SHA 校验、`warmup_max_missing_slots`（默认 20）——**report191 + Holdout + 审批门禁 + X_style 四重耦合**<br>• `default_local_screen_rule_parameters` L342-372、`validate_gate_snapshot` L375-473——`local_screen_abs_ir_v1` + Holdout guard<br>• `default_strategy_params`/`strategy_params_hash`/`validate_strategy_params` L475-531——LP `strategy_params_v1`<br>• `validate_metrics` L534-597——研究 `report v2` + Holdout 指标<br>**纯可保留部分**：`file_sha256`（L~25）、`factor_num`、`frozen_operator_config`/`frozen_recursion_config`/`_frozen_config_cached` L107-121（`formula_registry`/`engine` 不依赖它们，但冻结配置校验有用）、`INPUT_DATA_VERSION_PAYLOAD_KEYS`（22 键，L123 附近）与 `compute_input_data_version` L132-158 | 只裁剪拷贝 `file_sha256` + `compute_input_data_version` 及其 22 键常量（约 90–120 行，去 `jsonschema` 依赖，改用一个普通 `ValueError`/`FactorCliError`）；或者把这 60 行 IDV 函数直接内联到 `store/input_snapshot.py`，从而**完全不保留 `contracts.py` 文件**（推荐后者，`jsonschema` 依赖随之可删） |
| `domain/universe.py` | 仅 `INDUSTRY_39` import（L8-10）、`IndustryRecord` L30 / `IndustryAssignment` L38 两个 dataclass、`compute_x_industry` L116-169（构造 `(T,N,39)` 申万行业哑变量，供 CNE5/LP 行业中性化；GTJA191 191 条 canonical 公式中**没有任何行业哑变量 ID**，`ALLOWED_IDS` 无行业项） | 裁剪掉上述 ~58 行后整文件保留核心 110 行 |
| `constants.py` / `resources.py` / `errors.py` | 分别含 `STYLE_9`/`RISK_MODEL_*`/`HOLDOUT_*`/`SELECTION_WINDOW`/`SCHEMA_FILES`、4 个 `.schema.json` 索引、32 种错误码中的策略/risk/LP/Holdout 分支 | 按上表裁剪；注意 `FactorCliError` 拒绝未登记 `error_kind`，删码必须同步删调用点 |

### 1.4 `input_base_400_v1`、Universe、价格尺度（qfq/VWAP 同尺度）与预热位置

1. **价格尺度（`domain/price_scale.py` + `constants.py:25`）**：
   - 策略标识 `PRICE_SCALE_POLICY_VERSION = "input_base_400_v1"`（`constants.py:25`；注意名字里的 `400` 来自 ticket #400 而非股票数——#493 Q2 正文也已指出这一命名歧义）。
   - **公共锚定基（公共复权锚）**：`build_common_price_base`（`price_scale.py:87`）用固定 `m_common(t)`（`FORE` 复权因子序列）把 OHLC 与 VWAP **统一乘同一个标量序列** `m_common`：`P_qfq(u) = P_raw(u) * m_common(u)`。VWAP 原始值由 `compute_vwap_raw`（L61，`amount_unit="wan_yuan"` 时 `amount_wan*10000/volume`，`"yuan"` 时 `amount_yuan/volume`，停牌 `tradestatus==0` 或量为 0 置 NaN）得出；`engine.py:585-588` 固定以 `input_arrays.amount_wan` + `amount_unit="wan_yuan"` 调用，再经 `build_common_price_base`（`price_scale.py:87`）内部 `scale_vwap_to_qfq`（L80）乘 `m_common`。因此 `OPEN/HIGH/LOW/CLOSE/VWAP` 五个叶子节点全部处于同一 qfq 尺度；`VOLUME` 保持原始股数，`AMOUNT` 为万元。产出键名以 `PRICE_LEAF_NAMES = ("OPEN","HIGH","LOW","CLOSE","VWAP")`（L14）给出。
   - **as-of 时点基（DELTA 因子专用）**：`build_asof_base_inputs(common_base, m_common, t)`（L124-137）在时点 `t` 把 5 个价格叶子**统一除以同一个标量** `m_common(t)`：`P_asof(u;t) = P_qfq(u) / m_common(t)`，消除 t 之后分红送转对当日回溯窗口的相对扭曲（这正是 `engine.py:631-643` 对 27 个含 `DELTA` 节点的因子逐日重锚的原因）。
   - **RET 收益率**：`compute_ret`（L139）用**未复权** `raw_close / raw_preclose - 1`（L158 `scale_price_leaves_for_expression` 把 `RET` 暴露给表达式求值器）；`engine.py:600-604` 实际总会用 `raw_close` 和 `preclose_raw`（若 `preclose_raw` 为 None 则回退 `delay(raw_close,1)`，`engine.py:600`）计算并覆盖 `base_common["RET"]`，所以 `RET` 正常不依赖外部文件；只有 `BENCH_CLOSE`/`BENCH_OPEN`/`MKT`/`SMB`/`HML` 是通过 `FactorInputArrays` 同名字段经 `_broadcast_to_panel`（`engine.py:613-616`）注入的外部序列。若外部不喂 `bench_*`/`mkt/smb/hml`，仅 Alpha75、Alpha149、Alpha181、Alpha182（依赖 `BENCH_CLOSE`/`BENCH_OPEN`）和 Alpha30（依赖 `MKT`/`SMB`/`HML`）受影响（合计 5 个因子；其中 Alpha30 在旧 `external_input_exclusion_v1` 规则里也被剔除）。
2. **Universe 计算位置**：不在 `contracts.py`，而在 `domain/universe.py:66` `compute_universe_mask`（由 `engine.py:526-540` 调用，结果在 `engine.py:250` 以 `np.where(u_sub, mat, NaN)` 作用到输出面板），并在 `ops.py` 的 `RANK` 等截面算子中通过 `universe_mask` 参与截面排序（如 `engine.py:336` `rank_cs(..., min_valid=30, universe_mask=self.u)`）。版本串为 `UNIVERSE_RULE_VERSION = "hs_a_non_st_bj_excl_pit_sw_v1"`（`constants.py:28`）。
3. **预热（warmup）位置——区分两套不同机制，避免把被裁模块误当计算依赖**：
   - **GTJA191 因子计算自身的预热/回溯**（保留域内）：
     - 全局最大回溯 `MAX_LOOKBACK_L = 252`（`constants.py:43`，含当日共 253 根 bar）+ 递推锚点 `anchor_date = "2010-12-22"`（来自 `gtja191_v1_formula_set_payload.json`）。因此若目标是物化从 `D_start` 开始的因子值，输入面板必须至少包含 `D_start` 之前 ≥253 个交易日，且 `SELF`（Alpha143）从面板第 0 行顺序递推到 `end_idx`（冻结 `anchor_date='2010-12-22'` 来自 `gtja191_v1_formula_set_payload.json` 的 `recursion_config.anchor_date`），若传入已有 `RecursionCheckpoint` 则 `ck.verify` 校验 `anchor_date`、前缀 `raw_close` 与 `formula_set_hash` 一致，保证跨段续算与全量逐位一致（`engine.py:620,655-679`）。
     - 非 DELTA 因子在 `compute_factors` 中对 `v[:end_idx]`（从面板第 0 行到输出末行）一次计算再切 `[start_idx:end_idx]`（`engine.py:552` 起），天然带全历史预热；27 个 DELTA 因子在 `w0 = max(0, t - MAX_LOOKBACK_L)`（L633 附近）窗口内计算；Alpha149 的 `_regbeta_filter` 环形缓冲用 `min_valid=126 / max_samples=252`。
   - **被裁 `research/windows.py`（162L）里的 `T + K_max`（label 前瞻窗口）**：`T + K_max` 是**研究评估的标签窗口**（`warmup_status` ready/`warmup_incomplete`，`warmup_max_missing_slots` 默认 20，从 manifest 读取），被 `research/engine.py:251`、`apply/engine.py:440`、`apply/backtest_runner.py:199` 使用，**因子计算完全不依赖它**。裁掉 `research/` 与 LP 后 `T + K_max` 不需要保留（除非 #493 决定让 `inspect` 报告标签完整度——默认不需要）。保留 `manifest` 的 warmup 校验（`contracts.py` 的 `migrate_manifest_add_warmup`）也随之失效。

### 1.5 去掉 CNE5 后 Universe 真正需要的部分，以及上市天数与 pending/mixed 排除

- **保留非 ST、非北交所/B 股、非停牌**：`bare_stock_code`、`is_hs_a_share_code`（排除北交所 `4/8/920` 与 B 股 `200/900`，保留沪深 A 股 `60/00/30`）、`compute_universe_mask`（`is_st`、`tradestatus==0` 或 `volume<=0` 停牌、`listed_mask`）直接满足。
- **上市天数（listed days）——当前最小闭包的缺口**：`compute_universe_mask` **没有 `listed_days` 参数**，只接受布尔 `listed_mask`，且 `engine.py:535` 默认把 `listed_mask` 传成 `np.isfinite(inputs.raw_close)`（即「当天有有效未复权收盘价」）。旧代码里显式的 `listed_days` 计算只存在于被裁的 CNE5 模块 `risk/data.py:182 listed_days_vector` 与 `risk/engine.py:363-443`。新股上市初期一字板/次新股过滤（如上市满 N 天）若要保留，必须在 **D0 面板装配层**或**输入快照层**根据 `stock_basic` 的 `ipoDate`（上市日）与交易日历算出 `listed_mask` / 直接通过 `FactorInputArrays.universe_mask`（`engine.py:503,528` 原生支持外部传入总掩码）传入，或在 `universe.py` 增加 ~10 行 `listed_days` 参数。**建议放在输入快照构建期生成掩码列或经 `inputs.universe_mask` 传入**，引擎零改动。
- **排除 pending / mixed-isolated（复权未完成或混合窗口隔离）——当前 domain 内完全没有**：`qstock_factor` 不读 PG，对 `qstock_core` 的 `stock_qfq_event`（pending 复权事件）、`adjustment_status` 列和 `qfq_backfill_commit` 混合窗口一无所知。这些逻辑在主库 `qstock_core` 读模型中：`origin/main` 的 `qstock_core/read_model/daily.py`（`query_daily_qfq`、`_mark_suspension`、`_qfq_universe_exclusion`）及 repository 的 `select_qfq_mixed_window`（检测 `stock_daily_qfq` 与 `qfq_backfill_commit` 的 `adjustflag=3` 窗口重叠，发现 mixed 即整窗拒绝返回 `mixed_adjustflag`）、`select_qfq_pending_rows` / `select_all_qfq_pending`（`adjustment_status IS NOT NULL`）。
  - **落地结论**：pending / mixed-isolated 排除**必须在 D0 导出/装配 Parquet 输入面板时完成**（查询 `stock_daily_qfq` 与 `stock_qfq_event`/`qfq_backfill_commit` 状态：对 pending 行或 mixed 窗口内的股票-日期把 `listed_mask`/ Universe 掩码置 False，或在输入面板行级剔除并在 manifest `coverage_gaps`/`row_counts` 中如实记录），**不要把 PG 查询带进 `qstock_factor`**（否则违反零 PG 包边界门禁）。用 `input_base_400_v1` 公共锚 `m_common` 时还必须确认窗口内 `foreAdjustFactor` 段乘数来自同一锚定策略（#493 Q2 的 `m_t_source` 口径）。

---

## 2. `store/` 拆解、不可变 Parquet 快照与 `materialization_key`

### 2.1 `store/` 模块逐一定性与处置（7 个业务模块 + `__init__.py`）

`store/` 在 `a95587a` 共 8 个 `.py`（7 个业务模块合计 2,652 行 + 1 行 docstring 的 `__init__.py`）。裁剪后**只需保留 `runs.py`（近乎全留）、`input_snapshot.py`（小改保留）、`snapshots.py`（去 Holdout/审批门后保留）、`inspection.py`（去 registry/holdout 分支后保留）四个模块**，`holdout.py`/`manifests.py`/`registry.py` 三个模块整体丢弃（合计 1,620 行）。

| 文件（行数） | 职责与关键符号 | 与被裁体系的耦合点（精确位置） | 打捞档位与操作 |
| --- | --- | --- | --- |
| `store/runs.py`（130L） | `resolve_store_root` L26、`sha256_file` L48、`write_json_atomic` L59（tmp+fsync+`os.replace` 返回 `"sha256:..."`）、`write_run_manifest` L80（`runs/<id>/run_manifest.json` exclusive）、`write_receipt` L86、`compute_materialization_key` L92、`snapshot_id_from_key` L125 | 仅 `compute_materialization_key` 的 9 键 payload 中含 FF3 外部槽位（见 2.2）；其余零耦合。注意 `resolve_store_root` 拒绝任何祖先含 `.git`（文件或目录）的路径，默认根 `~/.local/share/qstock/factor_store` 或环境变量 `QSTOCK_FACTOR_STORE_DIR` | **档 1 直接整文件拷贝**（若改 `materialization_key` 槽位则降为档 2 改 `compute_materialization_key` 一处，见 2.2） |
| `store/input_snapshot.py`（169L） | `load_input_snapshot(input_snapshot, allow_partial=False)` L47、`LoadedInputSnapshot`：校验 `factor_input_snapshot_manifest/v1` L61、`partial_test_mode` 门 L64、逐文件路径越界检查+SHA+行数、`input_data_version` 重算核对 L97-101、panel 列拼接与 `(trade_date, bare_stock_code)` 去重 L110、构建 `(T,N)` 数组（`raw_close/open/high/low`、`volume`、`amount_wan` 或 `amount/10000`、`m_common`/`m_t`、`preclose_raw`、`tradestatus` 缺省回退 `isfinite(raw_close)`、`is_st`） | ① L18 import `domain.contracts.compute_input_data_version`（把被裁 80% 的 `contracts.py` 拉进闭包）；② **panel 自动识别规则**（L88 附近）：凡 `manifest["files"]` 中的 Parquet 同时具备 `trade_date`、`stock_code` 和 `raw_close`（或 `close`）都会被当成面板拼进来——若输入快照目录里混放带这三列的其他宽表会被误拼；③ 只认 `is_st` 列，不认 baostock 原始列名 `isST`；④ 必需 `m_common`（或 `m_t`）列（L146-148），否则报错 | **档 2 裁剪拷贝**：把 `compute_input_data_version`（60 行纯哈希）内联到本文件或抽到 `store/_idv.py`，斩断对 `contracts.py` 与 `jsonschema` 的依赖；在文档/装配约定中固定唯一 panel 文件（如 `panel/daily.parquet`）或只按 `kind=="daily_panel"`/`"panel"` 选文件（`m["files"]` 条目有 `kind` 字段时更稳）；D0 侧把 `isST` 映射为 `is_st`、`amount` 统一标清 `amount_unit` 或预转 `amount_wan` |
| `store/snapshots.py`（525L） | `SHARD_SPECS` L39-46（6 固定分片 `Alpha001_032`…`Alpha161_191`）、`load_factor_snapshot` L141、`_verify_snapshot_dir` L105、`materialize_snapshot` L178、`scan_snapshot_columns` L467、`read_factor_snapshot_frame` L513 | ① `_load_factor_set_manifest` L68-103：`factor_set_manifest=None` 时读 `<store_root>/registry/approved_default.json`（L75 默认审批指针）并调 `contracts.validate_manifest`（L93）；② **Holdout 硬阻断 L200-205 与 L212-215**：`end >= "2022-01-04"` 且无 `--unseal-id` 报 `holdout_sealed`；**即使传了 `--unseal-id` 也直接报 `unseal_grant_invalid`**（账本未接入的安全拒绝桩）；且 L212 `eff_end_date = end_req or min(str(loaded.manifest["date_end"]), "2021-12-31")` 默认把结束日压到 2021-12-31；③ Run Manifest 写入大量策略/比较字段（值多为 `None`）与 `consumed_ff_segment_sha256: []` | **档 2 裁剪拷贝（重点）**：删 `contracts` import 与 `approved_default.json` 回退（改为要求显式 `--factor-set-manifest` 或新设计的轻量配方文件）；**必须删掉 L200-205、L212-215 三处 Holdout 拦截并把 `eff_end_date` 默认改为输入面板 `date_end`**（否则 #477 无法物化 2022 年以后的日期，只能永远停在 2021-12-31）；清理 `m_out` 的 `external_factor_coverage`（或保留 `{}` 兼容） |
| `store/inspection.py`（208L） | `inspect_store`：支持 `--snapshot-id`、`--run-id`、以及默认总览 | **L11-12 顶层 import `store.holdout as holdout_mod` 和 `store.registry as registry_mod`**（虽然取 `snapshot_id` 分支 L69-86 只用 `load_factor_snapshot` + `_dir_size_bytes`，但顶层 import 仍会拉起 `holdout.py`→`manifests.py`→`selection_rules.py` 整条死链！）；总览分支 L156-175 调 `registry_mod.verify_default_pointer` / `compute_reference_index`，L199-206 读 `ledgers/holdout_ledger.jsonl` 调 `holdout_mod.derive_store_holdout_state` | **档 2 裁剪拷贝**：删掉 L11-12 两个顶层 import，删掉总览里的 registry/approval/Holdout 分支（或改成列出 `factor_values/snapshots/` 目录摘要），保留 `snapshot_id` 与 `run_id` 两个纯查询分支 |
| `store/manifests.py`（277L） | Factor Set Manifest 加载、`SELECTION_RULES` 闭包、`draft`/`candidate`/`approved_default` 审批态迁移规则、`resolve_approved_default_manifest` | 与 `selection_rules.py` 直接耦合：`store/manifests.py:16` `from qstock_factor.domain.selection_rules import SELECTION_RULES`，含 `external_input_exclusion_v1`（排除 Alpha30）与 `approved_default` 下的 Holdout broken/unsealed_once 状态检查 | **档 3 整文件丢弃**（`snapshots.py` 并不 import 本文件，删掉只需改 `snapshots.py` 的 `_load_factor_set_manifest` 和 CLI） |
| `store/registry.py`（537L） | `factor_sets/` 不可变配方登记、`approval_audit.jsonl`、`transition_approval`、`set_approved_default`（校验 X_style 分段 SHA 与 Holdout）、`verify_default_pointer`、`compute_reference_index` | 100% 是 `report191` 审批/切换门禁 + X_style 分段校验 + Holdout 校验，import `fcntl`、`store.holdout`、`store.manifests` | **档 3 整文件丢弃** |
| `store/holdout.py`（806L） | `ledgers/holdout_ledger.jsonl`、`registry/output_index.jsonl`、解封授权与消费记录 | 100% Holdout 账本，import `fcntl`、`store.manifests` | **档 3 整文件丢弃**；`scripts/qstock_holdout_admin.py`（109L）随之丢弃 |

> **隐藏耦合陷阱（直接影响搬移顺序）**：`cli.py:15` 顶层 `from .store.inspection import inspect_store`，`inspection.py:11-12` 又顶层 import `holdout` 和 `registry`。如果只删 `risk/`、`apply/`、`research/`，却忘了裁剪 `inspection.py` 或 `snapshots.py` 的 `_load_factor_set_manifest`，保留的 `materialize`/`inspect` 会在 **import 阶段立刻 `ModuleNotFoundError`**。

### 2.2 `materialization_key` 位置、内容与裁剪影响

- **位置与公式**：`store/runs.py:92-123` `compute_materialization_key`（`snapshot_id_from_key` L125 取 `sha256` 前 16 hex 作为 `snapshot_id`）。9 个顶层键：
  1. `factor_ids`（按因子号排序的 `AlphaNNN` 列表）
  2. `formula_set_hash`
  3. `op_semantics_version`
  4. `input_data_version`（来自输入快照 manifest 的 22 键 canonical SHA256）
  5. `universe_rule_version`（当前为 `"hs_a_non_st_bj_excl_pit_sw_v1"`）
  6. `external_factor_binding`（`runs.py:109-113` 硬编码 4 个 FF3 外部槽位：`bench_index_code`、`ff_spec_version`、`ff_params_hash`、`ff_parquet_sha256`；调用方不传时这 4 个值为 `None`）
  7. `recursion`（递推配置哈希/参数）
  8. `filter_history_start`（滤波历史起点）
  9. `engine_version`（`constants.ENGINE_VERSION`）
- **裁剪建议（供 #493 Q3 决策）**：
  - **选项 A（最稳，推荐）**：保留 9 键结构不动，让 `external_factor_binding` 只承载基准指数绑定（或这 4 槽位保持 `None`），对新生成的快照 `materialization_key` 逻辑零变更。若以后给 Alpha75/149/181/182 喂入真实 `bench_close`/`bench_open`，必须把基准序列 Parquet 的 sha256 写进 `input_data_version`（22 键中的 `files` 或 `source_manifest_sha256s` 已覆盖输入快照文件哈希）或 `external_factor_binding`，否则「同 key 不同结果」。
  - **若 #493 决定删掉 `external_factor_binding` 中 FF 键、精简 manifest**：不影响读取旧快照——因为 `_verify_snapshot_dir`（`snapshots.py:105-138`）校验的是 `manifest.json` **里存下来的** `materialization_key_payload` 的 `canonical_sha256` 是否等于 `m["materialization_key"]`（自洽校验），**不会拿新代码的 `compute_materialization_key()` 去重算旧快照**！而幂等复用判断 `existing_m.get("materialization_key") == mk` 在新 key 不同则视为新 `snapshot_id` 写入新目录（`snapshot_id` 也是 key 的前 16 hex），不会覆盖旧目录。

### 2.3 因子值 Parquet 是否含 CNE5 列/路径假设？旧本地快照能否直接读？

**结论 1：因子值快照完全没有 CNE5 列或 CNE5 路径假设。**
- 目录结构：`<store_root>/factor_values/snapshots/<snapshot_id>/`，内部固定 `values/shard=<6 个 Alpha 分片名>/year=<YYYY>.parquet`（`SHARD_SPECS` `snapshots.py:39-46`），外加 `manifest.json` 和 `runs/<run_id>/{run_manifest.json, receipt.json}`。没有任何 `cne5` / `style` / `risk` 目录或文件名。
- Parquet 列（`_build_year_table` L159-186）：只有三列——`trade_date`（`pa.date32()`）、`stock_code`（`pa.string()`，bare 6 位代码）、以及该分片的 `Alpha*` 列（`pa.float64()`，缺失/非 Universe 位置为 `NaN`，`null_semantics="float_nan_for_uncomputed"`）。zstd 压缩，按 `(trade_date, stock_code)` 排序。Arrow schema metadata 记录 6 个哈希/版本键（`factor_set_manifest_hash`、`formula_version`、`formula_set_hash`、`materialization_key`、`input_data_version`、`null_semantics`）。
- `manifest.json`（`m_out` L375-396）里有 `external_factor_coverage: {}` 字段，但它只是空字典占位，不是 CNE5 列。CNE5 的 `X_style` 分片 Parquet 只存在于 **Factor Set `style_snapshot_ref` / 输入快照外部风险快照**中，由被裁的 `risk/x_style_store.py` 管，与因子值库物理分离。

**结论 2：旧本地快照（仅含原始 `Alpha*` 因子列）能否被裁剪后的代码直接读取？——可以，前提是旧 `manifest.json` 自洽且原封不动，且只要求 3 个最小契约字段。** 具体核验逻辑（`load_factor_snapshot` L141-148、`_verify_snapshot_dir` L105-138、`scan_snapshot_columns` L467-510）：
1. `manifest.json` 顶层 `schema_version == "factor_value_snapshot_manifest/v1"`；
2. `manifest_content_sha256` 自哈希正确（`verify_snapshot_manifest_self_hash` L54，即**不能在本地手工改旧 manifest 字段**，改一个字节就校验失败；要么原样读，要么重新物化出新目录）；
3. `canonical_sha256(m["materialization_key_payload"]) == m["materialization_key"]`，且目录名 == `m["snapshot_id"]` == key 前 16 hex（`load_factor_snapshot` 若传入已存在的目录 `Path` 会直接用它；`scan_snapshot_columns` L481-485 对 `Path` 或字符串目录也会解析到该目录，**推荐 CLI 支持传目录路径并优先传 `Path`**）；
4. `files[]` 中每个文件的 `sha256` 与磁盘一致；`files[]` 条目需带 `path`、非空 `columns`（含 `Alpha` 前缀因子名，`scan_snapshot_columns` L491 用它判断分片归属）以及 `shard`（缺省时回退取 `Path(path).parent.name`，恰好就是 `shard=Alpha001_032`）；
5. `m["factor_ids"]` 包含要读的列名（`scan_snapshot_columns` L477 白名单校验）。

**四个使用层面的注意点（写进迁移手册）**：
- **跨分片 `inner` join**：`scan_snapshot_columns` 对多个分片按 `(trade_date, stock_code)` 做 `how="inner"`（L509）。对同一完整面板一次性物化的 6 分片没有问题；但若未来两次不同窗口物化出的分片被人为拷进同一 `snapshot_id` 目录（正常流程不会发生，因同 `snapshot_id` 目录有不可变校验），`inner` 会静默收缩交集。
- **旧快照的数据质量污点（最重要）**：在 `a95587a` 的 `materialize` 实现里调用 `compute_factors(loaded.arrays, ...)` **没有传 `bench_close`/`bench_open`/`mkt`/`smb`/`hml`**，且 Alpha143（唯一含 `SELF` 的因子）若输入面板起点不是 `2010-12-22`，会**从面板第 0 行以 `init_value=1.0` 重新初始化递推但仍把 checkpoint 标为 `anchor_date='2010-12-22'`**（`engine.py:238`、L620-680 只在有 checkpoint 时校验 `anchor_date`，不校验 `trade_dates[0]`），造成递推口径漂移；Alpha30（`MKT/SMB/HML`）与 Alpha75/149/181/182（`BENCH_*`）在旧快照里大概率是**整列 NaN**（旧 manifest 的 `factor_non_nan_coverage` 字段可直接查证）。所以旧快照**文件格式可以直接读**，但不代表 191 列全部有有效值——#477 正式物化前应检查该覆盖率字段，缺基准序列的 5 个因子要么补基准输入重跑，要么在 manifest 中显式声明。
- **输入快照的 `idv` 耦合**：`load_input_snapshot` 用 `contracts.compute_input_data_version` 重算 22 键哈希。只要裁剪时**原样保留这 22 个键名与 canonical JSON 序列化规则**，`origin/main` 分支或本仓库已有的旧输入快照 `manifest.json` 可以直接被裁剪后代码读取（无需重新冻结输入）；若 #493 改动 IDV 键集合，则旧输入快照 IDV 校验会失败（需一次性离线迁移重算 manifest，或保留 22 键兼容读取）。
- **幂等与原子写能力（保留域核心价值）**：`materialize_snapshot` 已具备 tmp 目录构建（`.tmp-<run_id>`）+ `os.rename` 原子发布（L403）+ 写后全量 SHA 复核 + 已存在目录同 key 直接返回 `reused=True`（不写文件）+ key 冲突/损坏写失败 receipt 的完整逻辑，全部保留。

---

## 3. D0 数据落盘暂存（`qstock_cli/factor_staging*`）拆解与数据需求矩阵

D0 staging 全部位于入口包 `src/qstock_cli/`（而非 `qstock_factor`），通过 `python -m qstock_cli.factor_staging_cli` 调用（`pyproject.toml` 没有为它注册独立 console script），**不 import `qstock_factor`**（IDV 的 22 键在 `common.py` 中刻意复制了一份，就是为了避免 CLI→factor 反向依赖）。因此它的去留不受 #493「`qstock_factor` 是否独立成包」的约束，但会受 #475/#477 的输入契约约束。

### 3.1 D0 模块拆解与 `qstock_core` 引用

| 文件（行数） | 职责与能力 | 引用的 `qstock_core` / 上游依赖 | 裁剪/保留建议 |
| --- | --- | --- | --- |
| `factor_staging_cli.py`（244L） | 4 个子命令：`export-pg-snapshot`、`fetch-tushare-staging`、`fetch-baostock-raw-staging`、`freeze-input-snapshot`（含 `--verify`）。顶层只 import `.factor_staging.common`，子模块在 `_run_command` 内懒加载（L130/144/160/173） | 懒加载 `qstock_core.runtime.baostock_errors.BaostockError`（L232）；`--dsn`/`PG_DSN` | **档 2 裁剪拷贝**：删 Tushare fin3/`index_weight`/`daily_basic` 等不需要的 API 默认枚举（或保留参数透传但默认列表收窄），给 `fetch-baostock-raw-staging` **增加 `--codes-file`**（当前只有 `--codes` 逗号串，`common` 里的辅助函数没接上 CLI；267 只退市股代码列表用文件传入更稳） |
| `factor_staging/__init__.py`（52L） | 重导出 common，且顶层 eager import `.baostock_staging.map_baostock_stock_basic` | 间接拉起 `baostock_staging` → `baostock_api` | **档 2 小改**：去掉顶层 eager `baostock_staging` import，避免导入 `common` 时连带 baostock 会话依赖 |
| `factor_staging/common.py`（329L） | 原子写 `atomic_write_bytes` L122 / `atomic_write_json` L137（tmp+fsync+`os.replace`）、`write_parquet_rows` L289（pyarrow 写 snappy Parquet + 文件名级 `.tmp.<pid>` + `os.replace` 原子替换，空 rows 时全列 string schema，非空时 pyarrow 自动推断类型）、`parquet_info` L310（行数/列名/SHA）、`compute_input_data_version` L115 + 22 键 `INPUT_DATA_VERSION_PAYLOAD_KEYS`、`to_iso_date`/`to_ymd`/`bare_stock_code`/`safe_relative_path`/`mask_secret`、`validate_throttle_interval` L280（硬下限 0.4s，默认 0.5s）、`dedup_financial_rows`/`canonical_business_json`（财报专用） | 顶层纯 stdlib；pyarrow 仅在函数内懒加载。注意 `INPUT_DATA_VERSION_PAYLOAD_KEYS`（22 键）必须与 `qstock_factor` 侧保持一致 | **档 2 裁剪拷贝**：去掉 `FINANCIAL_APIS`、财报 dedup 函数，若同时支持 Tushare 残余项则保留 `TUSHARE_APIS` 子集；若收窄到 baostock + PG，则只留 baostock/通用部分。`INPUT_DATA_VERSION_PAYLOAD_KEYS` 必须与 factor 侧锁死同一份常量 |
| `factor_staging/baostock_staging.py`（394L） | `map_baostock_stock_basic`（输出 `code, code_name, ipoDate, outDate, type, status` + 派生 `stock_code`（bare 6 位）、`list_date`（ISO ipoDate）、`delist_date`（ISO outDate）——**直接提供 AP 面板需要的 `listDate`/`outDate` 与 #475 退市股状态**）；`run_baostock_raw_staging` 三类任务 `stock_basic` / `raw_daily`（14 字段 `RAW_14_FIELDS`，`adjustflag="3"`）/ `adjust_factor`（`fetch_qfq_factor_history` 显式起止日，避免上游默认 2015-01-01 截断，5 字段含 `foreAdjustFactor`）；`receipts.json` 按股票/任务原子断点续传（成功且 SHA 匹配跳过，`transport_failed` 重试，`content_validation_failed` 阻断）；`api.budget` 预算检查；日额度/租约 finally 释放 | `qstock_core.runtime.baostock_errors`（`BaostockLocked`, `BaostockBudgetExhausted`, `BaostockBlacklisted`, `BaostockLoginLimit` 组成文件内 L55 `FATAL_BAOSTOCK_ERRORS`，`BaostockError`）、`qstock_core.runtime.baostock_lease`（`BaostockLease`, `LeaseContext`, `use_lease_context`）、`qstock_core.runtime.baostock_api.BaostockApi`。**这三个 `qstock_core` 模块在 `origin/main` 上已存在且与 `a95587a` 无差异，零 cherry-pick 成本**。保留 ADR 0019 租约/节流纪律（`--approve-lease`、安静时段 07:00–09:30 / 14:45–17:00 检查） | **档 1 基本直接整文件保留**（属于 CLI 侧，不入 `qstock_factor`）。两点注意：① L163 有 `end_date >= 20220104` 且未 `--allow-holdout` 的拦截，若 #475 或后续补采延伸到 2022 年后需显式 `--allow-holdout`（Holdout 账本废弃后该开关只是日期护栏，不是账本门禁）；② 若只需三类任务，`tushare.py` 与 `bisect.py` 可不搬 |
| `factor_staging/pg_export.py`（216L） | 只读 PG 导出（`connect_readonly` L33-54：`default_transaction_read_only=on`、`REPEATABLE READ`、校验 `SHOW transaction_read_only`、statement_timeout 限制在 1s–3600s）；导出 `index_daily`（`public.index_daily`）、`trade_calendar`（`SELECT DISTINCT trade_date FROM public.index_daily`）、`sw_industry_class`（`source_system='sw'`）、`sw_industry_meta`；可选 `--raw-source-dsn` 导出旧 `public.stock_daily_raw` | `psycopg2`（只读事务硬保护） | **档 2 裁剪拷贝**：#477 若要算 `BENCH_CLOSE`/`BENCH_OPEN` 或日历则保留 `index_daily`/`trade_calendar`；`sw_industry_*` 仅 AP 行业面板需要时保留（纯 GTJA191 因子值不需要）；`stock_daily_raw` 与 `--raw-source-dsn` 可删（#475 用 baostock 补退市股）。**注意它不导出 `stock_daily_qfq` 或 `m_common`**（见 3.3 缺口） |
| `factor_staging/freeze.py`（405L） | `freeze_input_snapshot`：拒绝覆盖已存在 `out_dir`，在兄弟临时目录 `.{name}.build-{pid}` 构建后 `os.rename` 原子发布（L340）；`_link_or_copy`（硬链接/复制）并从 `--staging-dir` 的 staging manifest 核验源文件 SHA；计算各文件 sha/rows/cols/日期边界、`trade_calendar` 与面板 `m_common` 哈希、`coverage_gaps`（日历中缺面板日期）、22 键 IDV 与 `input_data_version`、写 `factor_input_snapshot_manifest/v1` `manifest.json`；`delisted_staging_ref`（拷到 `delisted/delisted_staging<ext>` 并记录 SHA 与 `as_of_date`）；`verify_input_snapshot`（`--verify`） | 纯本地文件 + pyarrow + `.common`；L252 `de_iso >= "2022-01-04"` 默认拒绝（`--allow-holdout-window` 放行） | **档 2 裁剪拷贝**：删 `--panel-npz` 专用分支或泛化成「从 Parquet 面板装配」（当前 `--panel-npz` 只认 #413 `panel_full.npz` 键名，且跳过了 `raw_close` 非有限的行）；把 `universe_includes_delisted` 从「手传布尔值」升级为**实测值**（见 3.3）；去掉或保留显式窗口日期参数替代 Holdout 术语 |
| `factor_staging/tushare.py`（529L）+ `bisect.py`（46L） | stdlib `urllib` Tushare HTTP、行数二分窗口、`daily_basic`/`adj_factor`/`index_weight`/`namechange`/财报 API、receipts 续传 | `qstock_core.runtime.env_file.load_env_file`（`origin/main` 已有，无差异）；`bisect.py` 纯 stdlib | **档 3（若 staging 只留 baostock+PG）或按需最小保留 `adj_factor`/`namechange`**：fin3、`index_weight`、`daily_basic` 仅服务 CNE5/LP；`namechange` 在 `src/qstock_factor` **零引用**（全仓 grep 仅 `common.py`/`tushare.py` 自身出现） |

### 3.2 各数据集需求矩阵（#475 / #477 / AP 面板 vs CNE5/LP-only）

| 数据集 / 字段（来源与 staging kind） | #475（267 退市股 raw+adj 补采） | #477（191 原始因子物化） | AP 面板（薄桥输入） | CNE5 / LP-only？与证据 |
| --- | --- | --- | --- | --- |
| **baostock `stock_basic`**（`ipoDate, outDate, type, status`；staging `stock_basic`） | **必需**：确定 267 只代码全集（含 `status='0'` 退市股，受 `--no-delisted-codes` 反向控制）、上市/退市日期 | **需要**（提供 Universe 上市天数 `ipoDate`、退市截断 `outDate`） | **需要**：`listDate`/`outDate`（退市时点样本对齐，避免幸存者偏差）与 ST/退市状态辅助 | 否（AP 股票池元数据核心输入） |
| **baostock `raw_daily` 14 字段**（`open, high, low, close, preclose, volume, amount, adjustflag=3, turn, tradestatus, pctChg, isST`） | **必需**（原始不复权行情 + 复权因子派生的 `m_common` 基础） | **必需**（`raw_close`/`preclose_raw`/`volume`/`amount`/`tradestatus`/`isST` → 引擎数组） | **必需**：`open`/`close`（及 `high/low/volume/amount`）、`is_st`（由 `isST` 转 0/1）、停牌 `tradestatus`/volume=0 | 否 |
| **baostock `adjust_factor`**（`foreAdjustFactor` 5 原始字段） | **必需**（`foreAdjustFactor` 从 `20090105` 显式起点抓取） | **必需**：派生 `m_common`（ADR 0021：只用 `foreAdjustFactor` 作段乘数，`backAdjustFactor`/`adjustFacto` 绝不参与） | **需要**：复权因子（AP 面板若以原始价+复权因子或前复权价喂入，按 #493 Q2 定口径） | 否 |
| **PG `index_daily`**（基准指数日线 OHLC） | 不需要（可作交易日历参考） | **视 Alpha75/149/181/182 口径**：若要求这 4 个因子非 NaN，需要指数 `close`/`open` 作为 `BENCH_CLOSE`/`BENCH_OPEN` 传入 `FactorInputArrays`（`index_daily` 当前写进输入快照的 Parquet 不会被 `input_snapshot.py` 自动读成 `bench_close`——**引擎输入数组装配处需要显式接线**，见 §3.3） | **需要**（AP 基准收益基准序列，如沪深 300/中证 500） | 非 CNE5 专属（CNE5 也用，但薄桥同样用） |
| **PG `trade_calendar`**（交易日历） | 辅助（缺失交易日核对） | **需要**（对齐交易日轴与预热窗口） | **需要**（AP 交易日对齐） | 否 |
| **PG `sw_industry_class` / `sw_industry_meta`** | 不需要 | **不需要**（191 条 GTJA191 canonical 公式无行业 ID；`domain/universe.py` 的行业部分只生成 CNE5/LP 的 `X_industry`） | **需要**（行业分组/分层报告、AP 行业中性化若开启） | 对本地 `qstock_factor` 是 CNE5/LP-only；对 AP 面板是可选增强 |
| **Tushare `daily_basic`**（市值、换手率等） | 不需要 | **不需要**（GTJA191 因子不用外部市值/估值字段） | 可选（AP 市值加权分组或 Size 风格若要） | 主要为 CNE5 `Size` 因子（ME）与换手口径服务；薄桥最小集可裁 |
| **Tushare `income` / `balancesheet` / `cashflow`**（fin3 三大报表） | 不需要 | **不需要** | 不需要（AP 用行情/量价面板即可跑因子回测；基本面因子若以后加再说） | **CNE5-only**（`risk/snapshot_data.py:114-116` 消费，供 `Earnings_Yield`/`Value`/`Growth`/`Leverage`/`Profitability` 类 CNE5 描述子）→ **可整链丢弃**（`tushare.py` 近半篇幅、`bisect.py` 财报切窗、`common.dedup_financial_rows`） |
| **Tushare `index_weight`** | 不需要 | **不需要** | 不需要（AP 若做指数内选股再议，当前 map #488 未要求） | **CNE5/LP-only**（`risk/snapshot_data.py:193` 基准权重用于 LP 跟踪误差/基准约束）→ 丢弃 |
| **Tushare `adj_factor`** | 不需要（#475 用 baostock `foreAdjustFactor`） | 不需要（重复源） | 不需要 | 旧用于 CNE5 外部复权与 LP 执行对齐交叉核对；D0 最小集可裁 |
| **Tushare `namechange`**（ST 历史更名） | 不需要 | 不需要（baostock `isST` 已是 PIT 当日 ST 标志） | 不需要（用 `isST` 而非历史名称推断 ST） | **死代码**（全 `src/qstock_factor` 零消费，grep 证实）→ 直接丢弃 |
| **ChinaBond 收益率（中债国债收益率，作无风险利率 rf）** | 不需要 | 不需要 | 不需要（除非 AP 无风险利率参数显式启用） | **CNE5-only**：只用于 CNE5 `Momentum` 描述子里的 `RSTR`（`risk/descriptors.py:40-74,229` 与 `risk/engine.py:408-422` 消费 `bond_china_yield`）。且注意：**`factor_staging` 里根本没有 ChinaBond 抓取器**，只有被裁的 `risk/snapshot_data.py:260` 期望外部目录已有该文件 → 本就不属于 D0 代码 |
| **分析师预期数据（analyst estimates）** | 不需要 | 不需要 | 不需要 | **澄清事实**：仓库里**不存在**分析师预期 staging 数据集！`risk/descriptors.py:96 analyst_subfactors_status` 只是记录 EPIBS/EGIBS 等分析师子因子因数据缺失而「剔除权重并披露」的元信息字段。因此没有可打捞的分析师预期 D0 代码 |

### 3.3 D0 的 Parquet 写能力（#475 真正需要什么、#460 需要什么）与现存缺口

**#460 对 D0 Parquet 写能力的需求 = 0（纠正票面措辞的隐含预设）。** 读 #460 原正文：它是纯官方网页 GET 证据任务（印花税 2023 年第 39 号公告、ST 10% 涨跌幅规则、baostock `outDate` 文档语义），非目标明确写着「不写 PG、不消耗 baostock/Tushare 配额、不改产品代码」，验收物是带 URL/访问日期/SHA256 的官方文本证据，提交到 issue 评论或 `docs/`。`stamp_tax_official_text_verified` / `limit_rule_official_doc_verified` 这两个布尔标志属于被裁的 `apply` 交易规则参数体系；map #488 把 #460 降级为 AP `tax_rate`/交易规则的证据输入后，#460 **完全不依赖 staging Parquet 写能力**。它与 D0 唯一的连接点是：`outDate` 语义证据可以佐证 `baostock_staging.map_baostock_stock_basic` 中 `delist_date`（`outDate` 当日/次日可交易性）在面板截断时的解释。

**#475 与 #477 需要的 D0 Parquet 写与落盘能力（全部已在 `factor_staging/common.py` + `freeze.py` 现成存在，直接保留即可）**：
1. **逐文件原子 Parquet 写**：`write_parquet_rows`（`common.py:289`）→ 写 `.{name}.tmp.{pid}` 后 `os.replace`，失败不留半个 Parquet；`parquet_info` 计算 SHA256/行数/列名。
2. **JSON 原子写与 staging 目录清单**：`atomic_write_json` / `atomic_write_bytes`（tmp+fsync+`os.replace`）→ 写 `factor_staging_output/v1` 的 `manifest.json` 与 `receipts.json`（#475 每股断点续传的关键）。
3. **输入快照冻结与原子发布**：`freeze.py` 在兄弟临时目录 `.build-<pid>` 组装（硬链接或复制 staging Parquet + 面板 Parquet + `delisted/` 目录），核验源 staging SHA256，最后 `os.rename` 一次性发布到目标 `out_dir`（目录非空即拒绝，天然不可变）；`--verify` 只读复核。
4. **退市清单旁路附件**：`delisted_staging_ref`（`freeze.py:298-301`）把 `stock_basic` 退市表复制进快照 `delisted/` 并写 SHA。

**但直接搬现有 D0 代码还不能闭环 #475 / #477，存在 5 个必须补的小缺口（已逐一核对源码）**：

1. **缺「baostock raw + adjust_factor → 日频面板 Parquet」装配器**：`baostock_staging.py` 产出的是按股票/按批次切分的 `raw_daily`（含 `amount` 单位需核实：baostock `amount` 单位是**元**，而 `price_scale` 的 `wan_yuan` 分支期望万元，`input_snapshot.py:143` 仅在 `manifest["amount_unit"] == "yuan"` 时才把 `amount` 除以 10000，否则找 `amount_wan` 列！）和 `adjust_factor` Parquet。`freeze.py` 只能冻现成面板文件或读 #413 的 `--panel-npz`，**没有把每股 raw_daily 与 `foreAdjustFactor` 按 `(trade_date, stock_code)` join 起来生成 `m_common`（固定锚定日，例如 `2021-12-31` 或全样本末端的 `P_raw(u)*m_common(u)` 公共锚）并落 `panel/daily.parquet` 的代码**。这是 #475 → #477 链路中**最大的一块新写代码**（估算 200–350 行装配逻辑，含复权因子前向填充/缺失对齐、停牌行处理、VWAP `amount` 单位统一）。必须在装配时确认 `m_common` 与 `input_base_400_v1` 口径一致，并在 manifest 显式写对 `amount_unit`（或统一物化成 `amount_wan`）。
2. **缺基准序列 / MKT,SMB,HML 到 `FactorInputArrays` 的接线**：`store/input_snapshot.py` 只把 panel 文件读成行情数组（`raw_close` 等），**不读取** `index_daily` 文件到 `bench_close`/`bench_open`，也没有 `mkt/smb/hml` 输入。`snapshots.py:materialize_snapshot` 调 `compute_factors` 时不传这几个字段 → Alpha30、Alpha75、Alpha149、Alpha181、Alpha182 共 5 个因子默认全 NaN。#477 若要求「191 个原始因子尽量非 NaN」：
   - `bench_close`/`bench_open` 容易接（`index_daily` 已在 PG 导出/可读 staging，装配期对齐交易日历成 `(T,)` 数组并在 `input_snapshot.py` 加 ~15 行读取或 `FactorInputArrays` 装配传入即可，注意上游是 `input_snapshot` 扩字段还是 manifest 约定基准列）；
   - **`MKT`/`SMB`/`HML`（Alpha30）没有现成来源**：它需要按规模/账面市值比分组组合的日收益（原 `risk/ff3.py` 903 行干这事，但依赖 CNE5 财务数据 `book_to_price` 和 `index_weight`/`daily_basic`）。在 `risk/` 与 fin3 全裁的前提下，Alpha30 的最小出路是 **三选一（交 #493 拍板）**：① 接受 Alpha30 保持 NaN 并在快照 manifest/`inspect` 明示（最低成本，但 191 个里 1 个空缺）；② 用 baostock 指数或极小规模+市净率分组在 staging 侧离线算一条外部 `mkt/smb/hml` Parquet 喂入（属于新口径，非旧代码打捞）；③ 查看 AlphaPurify 是否提供可导出的因子收益序列作外部输入（需 #495/#493 核实 AP API，不可臆测）。
3. **`universe_includes_delisted` 不是实测值，只是透传布尔 flag**：`freeze.py:73,98-99,322` 只是把 `--universe-includes-delisted` 写进 manifest（校验非空时需配 `--delisted-staging-file`），**并没有统计面板里实际包含了多少只 `delisted_staging` 中的退市股票、覆盖多少交易日、缺失率多少**。而 #475 验收明确要求 `universe_includes_delisted` **实测为 true** 及剩余缺失率统计——这块「面板 × delisted_staging 交集/缺失率实测」逻辑必须新写（约 40–70 行），不能假装 `freeze.py` 已有。
4. **`freeze.py` / `baostock_staging.py` 的 2022 边界护栏与 SELF 锚点**：`freeze.py:252` 默认 `date_end >= "2022-01-04"` 抛错（需 `--allow-holdout-window`）。另外 `engine.py` 的 `SELF`（Alpha143）递推在 `recursion_state=None` 时直接以 `init_value=1.0` 从**输入面板第 0 行**开始递推，且把新 checkpoint 的 `anchor_date` 写成 payload 固定的 `'2010-12-22'`（`engine.py:238,620,675`）——它**不会检查** `trade_dates[0]` 是否真等于 `'2010-12-22'`；若面板从 2012-01-04 才开始，Alpha143 的递推初值起点就被悄悄后移了约一年。**现有 `freeze.py` 既不校验面板起点是否等于 SELF `anchor_date`、也不检查输出窗口前缀长度是否 ≥ `MAX_LOOKBACK_L`**。装配器/冻结器应加面板起点与 2010-12-22 锚点关系的前置检查，避免物化完才发现 SELF/长回溯因子头部失真。
5. **类型推断细节**：`common.write_parquet_rows` 未显式指定 Arrow schema（非空时靠 pyarrow 推断），日期字符串落成 `string`（`input_snapshot` 的日期归一化能兼容），`isST` 是 `'0'/'1'` 字符串而 `input_snapshot.py:153-154` 读取 `is_st` 列转 float——所以装配面板时必须显式输出数值型 `is_st`（0/1）列、万元或元口径一致的 `amount`/`amount_wan` 列、`m_common` float64 列，确保 `(T,N)` 矩阵干净。

---

## 4. CLI、`pyproject.toml`、测试、infra 门禁与外围资产

### 4.1 `src/qstock_factor/cli.py`（298L）裁剪点

- **顶层 import**（L11-19）：stdlib `argparse/json/sys/time/traceback/pathlib/dataclasses/typing` + `from .domain.engine import CheckpointIntegrityError` + `from .domain.formula_registry import RegistryValidationError` + `.errors`（`ERROR_KIND_TO_EXIT_CODE`, `FactorCliError`）+ `.store.snapshots` + `.store.inspection.inspect_store`。
  - 注意：`cli.py` **没有**顶层 import `risk/`/`apply/`/`research/`！但 `from .store.snapshots` 会经 `snapshots.py` 拉起 `domain.contracts`，`from .store.inspection` 会拉起 `holdout` 与 `registry`（见 §2 陷阱）。
- **延迟 import 的死代码分支**：`research` 分支 L193-212 `from .research.engine import run_factor_research`；`apply` 分支 L213-245 `from .apply.engine import run_factor_apply`。**裁法**：删 parser 中的 `research`（L57-72）与 `apply`（L74-102）子解析器及 `main` 中 L193-245 两个分支。
- **`materialize` 与 `inspect` 参数裁剪**：
  - `materialize` 当前参数（L41-48）：`--store-dir`、`--input-snapshot`、`--factor-set-manifest`（默认 `None` → 触发 `approved_default.json` 回退，**应改为必填**或改为 `--factor-config` 轻量配方）、`--start`、`--end`、`--unseal-id`（**删**，随 Holdout 去掉）、`--max-runtime-seconds`。`main` 调用 `materialize_snapshot(...)`（L184-192）删掉 `unseal_id` 实参，去掉 `factor_set_id`/`factor_set_version` 的互斥处理。
  - `inspect` 当前参数（L50-55）：`--store-dir`、`--snapshot-id`、`--factor-set-id`、`--factor-set-version`、`--run-id`。**删** `--factor-set-id` / `--factor-set-version`（属 Factor Set registry），保留 `--snapshot-id` / `--run-id`（或加 `--snapshot-path` 直接读目录）；同步删 `main` L247 起 `inspect_store` 调用中的对应参数。
  - **保留**：`_JsonArgumentParser`（报错也输出 JSON 到 stderr/stdout 契约）、`_emit`、`_params_echo_from_namespace`、统一异常映射（`CheckpointIntegrityError`/`RegistryValidationError`/`FactorCliError`/超时/未知异常 → `error_kind` 与退出码，L254-298）与退出码 `EXIT_CODES` 机制。裁剪后约剩 **~170–200 行**。
  - 若 #493 Q1 决定新增 `analyze` 命令调 AP 薄桥：应**新建独立子命令分支 + `bridge/` 模块**（与 `materialize`/`inspect` 并列，走子进程 + 独立 venv），不要把旧 `research`/`apply` 的参数面搬回来。

### 4.2 `pyproject.toml` 最小 `factor` extra 依赖

`a95587a` 对 `pyproject.toml` 的 diff 只有 3 处（净增 15 行，包名仍是 `qstock-mcp`，核心依赖 `mcp>=2`、`psycopg2-binary` 未动）：
- `[project.optional-dependencies]` 新增：
  ```toml
  factor = [
      "numpy>=2.2,<3", "scipy>=1.15,<2", "polars>=1.35.2,<2",
      "pyarrow>=20,<29", "jsonschema>=4.23,<5", "openpyxl>=3.1,<4",
  ]
  ```
- `[project.scripts]` 新增 `qstock-factor = "qstock_factor.cli:main"`（**直接保留**）。
- `[tool.setuptools.package-data]` 新增 `qstock_factor = ["data/*.json"]`（**直接保留**；裁掉 4 个 `.schema.json` 后 `data/` 只剩 3 个 GTJA JSON，通配符 `data/*.json` 无需改）。

用 AST 全量扫描 `src/qstock_factor` 第三方 import 的实际归属（已逐一验证）：

| 依赖 | `a95587a` 中唯一/主要使用者 | 裁剪后是否需要进 `factor` extra |
| --- | --- | --- |
| `numpy>=2.2,<3` | `ops.py`、`price_scale.py`、`engine.py`、`universe.py`、`store/` | **保留（必需）** |
| `polars>=1.35.2,<2` | `store/snapshots.py`、`store/input_snapshot.py`（及被裁 research/risk/apply） | **保留（必需）**（`polars>=1.35.2,<2` 同时与 #488 隔离 venv 的 `polars==1.35.2` 兼容，主 venv 与桥 venv 分离） |
| `pyarrow>=20,<29` | `store/snapshots.py`（写 Parquet + Arrow metadata） | **保留（必需）**（主进程读/写 Parquet 需要；D0 在 `qstock_cli` 侧若也要跑，`qstock_cli` 环境需 pyarrow——原分支就是靠 `factor` extra 提供，CLI staging 文档应注明安装 `.[factor]` 或另加 pyarrow 到合适 extra，交 #493 定） |
| `jsonschema>=4.23,<5` | **仅** `domain/contracts.py`（以及 `research/ap_bridge.py:292` 懒加载校验 AP 输出 schema） | **可删**：若按 §1/§2 把 `compute_input_data_version` 移出 `contracts.py` 且不保留 `validate_manifest`，`qstock_factor` 内 `jsonschema` import 归零 → 从 `factor` extra 删除 |
| `scipy>=1.15,<2` | **仅** `apply/lp.py`（线性规划求解器） | **删除**（随 `apply/` 一起消失） |
| `openpyxl>=3.1,<4` | **仅** `risk/ff3.py`（读 FF3 输入 xlsx） | **删除**（随 `risk/` 一起消失） |

结论：最小 `factor` extra = **`numpy>=2.2,<3`、`polars>=1.35.2,<2`、`pyarrow>=20,<29`** 三项（若薄桥客户端工具在 `qstock_factor/bridge/` 中需要生成子进程脚本而不 import polars 以外东西，这三项仍够；子进程 AP 环境的依赖由 `requirements/alphapurify.lock.json` + `vendor/AlphaPurify` 自己的依赖闭包管，**不进**主包 `factor` extra）。

### 4.3 `tests/factor/`（35 个测试文件 + `conftest.py` + fixtures）逐一处置

目录总计（不含 fixtures JSON）约 **11,800 行**测试代码。离线护栏 `tests/factor/conftest.py`（41L）**整文件直接保留**：它 monkeypatch 禁掉 PG 连接与 socket 外连，并覆盖 `_single_test_runner` session fixture 跳过 PG advisory lock，使 `tests/factor` 成为纯离线套件。

| 处置档位 | 文件（行数） | 说明与裁剪点 |
| --- | --- | --- |
| **整文件直接拷贝（4 个，合计 1,021 行）** | `test_factor_ops.py`（274）、`test_factor_engine.py`（373）、`test_factor_ast_and_registry.py`（175）、`test_factor_price_universe.py` 除外（见下行） | 前三个已核实只测 `ops` / `engine` / `ast_parser` + `formula_registry`，零 risk/apply/holdout 依赖（注意 `test_factor_engine.py` 若引用 `contracts` 少量 fixture 需看一眼——已按 AST import 表核对无 `contracts` import，纯引擎输入构造） |
| **小裁剪后拷贝（4 个文件 + conftest + 2 个 helper 片段）** | `tests/factor/conftest.py`（41） | 原样保留 |
| | `test_factor_price_universe.py`（159L，5 个测试） | 4 个 Universe 测试保留；**删 `x_industry_39` 那个测试函数**（测 `compute_x_industry`） |
| | `test_factor_store.py`（332L，8 个测试） | 测 `store.{runs,snapshots,input_snapshot}` 的不可变/哈希/物化幂等/输入快照加载。保留 6 个测试；`materialization_key_exact_9_keys` 若改 key 结构需改断言（若选 §2.2 选项 A 则原样保留！）；`error_kind_table_closed_32` 若精简 `ERROR_KIND_TO_EXIT_CODE` 需同步改数字/键集合；**测试物化的日期窗口若在 `>=2022-01-04` 原先是测 `holdout_sealed` 拒绝的，删该用例并补一个 `end>2021-12-31` 能成功物化的正例**（新逻辑解锁 2022 后日期） |
| | `test_factor_cli_contract.py`（253L） | 测 `errors` 字典契约、`materialize`/`inspect` CLI 黑盒、业务门禁与 `scripts/qstock_factor_contract.py` verify。保留 CLI parser/黑盒物化与 inspect 用例；删 `research`/`apply`/`unseal`/`approved_default`/`report191` 门禁相关用例（约裁掉 80–110 行，剩 ~150 行） |
| | `test_factor_skeleton.py`（199L） | 原文件断言包内**恰好有 4 个 `.schema.json`**、pyproject script/extra、`CONTEXT.md` 术语、ADR 0040–0047 存在、知识图谱/数据字典文档段落。大裁：删 4-schema 断言、ADR 0040–0047 与旧 research/apply 文档断言、旧 extra 含 scipy/openpyxl 断言（若改），保留包数据文件（3 个 GTJA JSON）可加载与 console script 注册检查 → 剩 ~60–80 行 |
| | `tests/support/factor_store_fixtures.py`（179L）中的 `build_input_snapshot_fixture`（L61-157，~96 行） | 纯本地构造 Parquet 面板 + 22 键 IDV manifest 的 fixture，**很有用直接捞**；`write_factor_set_manifest_for`（L158-179）import 了 `make_valid_manifest`，若删 `tests/support/factor_fixtures.py` 则需在本文件内写一个最小配方 dict（~15 行）替代。`EXPECTED_INPUT_HASH_KEYS`（L19-41 的 22 键字面量列表）保留 |
| **整文件丢弃（27 个测试文件 + 2 个 fixture 资产的大部分，合计约 9,200 行）** | `test_ap_bridge.py`（1,002，**注：见下方薄桥说明**） | 现文件测的是旧 `research/ap_bridge.py` 的 IC-only + **自算 IC 对账（`compare_self_rank_ic`）**、`summarize_rank_ic_series` 自算 mean/std/IR 摘要、local_screen gate 联动。薄桥若在 #493 重建为独立 `bridge/` 模块（只透传 AP 结果、不重算 IC），旧 `test_ap_bridge.py` 不可整体照搬，但**其中「主进程不 import alphapurify」「子进程组超时 killpg」「`direct_url.json` 非 editable 校验」「lock sha 不匹配拒绝」「Parquet 原子交换」这 5 组测试思路（约 200–300 行用例骨架）值得抄进新的 `tests/factor/test_bridge.py`**。因此单列说明：若 #490 要求归入 3 档表，归入「档 2 抽取部分用例/思路重写」（不整文件拷入），行数不计入保留 LOC 或单列 200 行预算 |
| | `test_apply_*.py`（`limits` 98、`lp` 343、`params` 136、`signal_cli` 722）与 `test_backtest_*.py`（`engine_cli` 765、`pure` 209）与 `test_audit.py`（284） | 全部 LP/`apply`/回测引擎测试，丢弃 |
| | `test_benchmark.py`（404）、`test_cne5_descriptors.py`（285）、`test_cne5_engine.py`（536）、`test_ff3.py`（409）、`test_risk_financials.py`（141）、`test_x_style_store.py`（178）、`test_snapshot_data_integration.py`（213） | 全部 `risk/` CNE5/FF3/X_style 测试，丢弃 |
| | `test_auxiliary_and_quantile.py`（344）、`test_cross_section_and_windows.py`（267）、`test_research_engine_cli.py`（460）、`test_research_report.py`（455）、`test_research_stats.py`（275） | 被裁 `research/` 自建引擎/统计/横截面/report/`ap_quantile` 测试，丢弃。其中 `ap_quantile` 的分位数 HTML 若以后保留薄桥调 `fa.run()` + `write_html`（见 §4.4），测试需另写薄子进程冒烟，不搬 `run_multiols_bridge` 部分 |
| | `test_factor_holdout.py`（530）、`test_factor_registry.py`（347）、`test_factor_manifests_store.py`（168）、`test_factor_selection_rules.py`（230） | Holdout 账本、Factor Set registry 审批、manifest approval、`local_screen_abs_ir_v1` 测试，全部丢弃 |
| | `test_factor_schemas.py`（285） | 测 4 个被裁 `.schema.json`（manifest/strategy/gate/metrics），全部丢弃（不保留 4 schema 文件的话无需保留） |
| | `fixtures/manifest_candidate_456_preview_pre_amendment.json`（362 行 JSON）与 `tests/support/factor_fixtures.py`（386L） | 前者是旧 candidate manifest 预览快照，丢弃；后者 `make_valid_manifest` L70+ / `make_valid_gate_snapshot` L166+ / metrics L250+ 全部服务 manifest 审批与门禁 fixture，**丢弃**（所需最小配方 dict 在 `factor_store_fixtures.py` 内自带） |

**估算保留的 `tests/factor/` LOC**：整拷 1,021 + `conftest` 41 + 小裁 4 个文件（159−15 + 332−45 + 253−100 + 199−125 ≈ **658**）≈ **1,720 行**；若计入新薄桥测试（抽取旧 `test_ap_bridge.py` 中不含自算 IC 的子进程/环境校验用例重写）预留 **~250–350 行**，则测试侧合计 **~1,970–2,070 行**（含 96 行输入 fixture 已在 `factor_store_fixtures` 内，加上其余 fixture 裁剪约 +40 行 → **约 2,000–2,100 行**）。

### 4.4 `tests/infra/`、`scripts/` 与外部契约快照裁剪

**外部契约快照（MCP 契约）不受影响（澄清票面括号提醒）**：
- `docs/contracts/qstock-external-contract.json` 与 `scripts/qstock_external_contract.py` 在 `origin/main...a95587a` 的 diff 中**完全没被改动**（`git diff --stat` 与文件核对均为 0 改动）。那是 MCP 外部契约，不含 `qstock_factor`（`qstock_factor` 是独立 CLI）。
- 分支新增的是另一份**因子 CLI 契约快照** `docs/contracts/qstock-factor-contract.json`（593 行）和生成/校验脚本 `scripts/qstock_factor_contract.py`（125 行）：它反射 `qstock_factor.cli.build_parser()` 的子命令/参数以及 `errors.py` 的 `ERROR_KIND_TO_EXIT_CODE`/`DEGRADATION_KINDS`/`EXIT_CODES`/`ARTIFACT_SCHEMA_VERSIONS`。
- **处置**：`scripts/qstock_factor_contract.py` **档 2 小改保留**（把硬编码 `"issue": 465` 改成新任务或元数据字段，保留 `capture`/`verify`），在 CLI 裁剪后运行 `capture` 重新生成 `docs/contracts/qstock-factor-contract.json`（预计从 593 行缩到 ~150–200 行，只含 `materialize`/`inspect` 及未来 `analyze`）。**不要**动 MCP 的 `qstock-external-contract.json`。

**`tests/infra/test_core_import_boundaries.py`（diff +80 行）**：
- **保留**：`FACTOR_FORBIDDEN_IMPORTS`（禁 `qstock_cli`、`qstock_mcp`、`psycopg2`、`mcp`、`qstock_core.runtime`、`qstock_core.read_model`、`requests`、`httpx`、`urllib.request`、`socket`、`baostock`、`alphapurify`）与 `qstock_factor` 内 SQL/DDL/commit 文本正则扫描、`test_factor_import_graph_excludes_entries_pg_and_alphapurify`（AST import 图门禁）。这些恰好就是 map #488 要的「第四包零 PG/零上游/不 import 入口包、主进程不 import alphapurify」静态护栏！（注意薄桥若放在 `qstock_factor/bridge/` 里，需保证薄桥客户端用 `subprocess` + `pathlib` 检查路径而不在 `qstock_factor` 内直接 `import socket/urllib`——子进程 worker 是临时写盘 `.py` 字符串，AST 门禁只扫包内 `.py` 文件，别把 worker 写成独立 `.py` 文件放在包里还 import `socket`，确认 worker 若 import `socket` 仅是超时/网络禁用就不需要）。另外 `FACTOR_FORBIDDEN_IMPORTS` 里是否保留 `qstock_core` 根模块需与新包定位一致（当前禁的是 `qstock_core.runtime`/`read_model` 与入口包，未禁 `qstock_core` 顶层纯 domain——为稳妥建议连 `qstock_core` 全族也禁掉或维持原表，原表已通过旧测试）。
- **必须改（硬编码死目录与 schema 列表）**：`test_factor_package_subpackages_and_data_layout_exist` 硬编码 `FACTOR_SUBPACKAGES=("domain","store","risk","research","apply")` 和**恰好 4 个 `.schema.json`** 文件名 + 3 个 GTJA JSON。裁剪后改成实际保留的子包元组（如 `("domain","store")` 加 #493 定的 `"bridge"`）和 3 个 GTJA JSON（去掉 4 个 `.schema.json` 精确断言，或断言只有这 3 个 JSON）。
- **保留**：pyproject `qstock-factor` script 与 `package-data` 检查（若 `factor` extra 依赖列表也有断言，同步改为 3 项依赖）。

**`tests/infra/test_test_suites.py`（diff +62 行）**：
- 把 `"factor"` 加进 `SUITES`（+ AGENTS.md 命令列表若保留该套件需同步加 `tests/factor`）；
- `CLI_PREFIXES_HOSTING_ENTRY` / `MCP_PREFIXES_HOSTING_ENTRY` 对 factor 映射 `()`（保持空元组，表示不在 `tests/cli` 或 `tests/mcp` 放跨入口测试）；
- 保留 `test_factor_suite_is_pure_offline_without_pg_or_dsn_injection`（扫描 `tests/factor` 源码禁 `psycopg2`/`socket`/`urllib`/`requests` import、禁 PG fixture、禁 `.connect()`、conftest 禁 set/del DSN 环境变量）——**注意**：如果薄桥测试用 monkeypatch 检查子进程，不要 `import socket`（包括测试文件里 `import socket` 也会触发该 AST 文本门禁！），改用 `monkeypatch` 桩 `subprocess.Popen` 即可。

**`AGENTS.md` / `CONTEXT.md` / `docs/knowledge-graph.md` / ADR / 其他 docs**：
- `AGENTS.md` 旧 diff（+3/−1）把四包描述写成「`research`/`apply` 由后续 task 交付」，**这句话现在失效**（map #488 裁掉它们），合入时改成新包职责描述；`tests/factor` 命令说明与 `test_test_suites` 一致。**注意旧 AGENTS.md diff 里还有一条夹带的 `派发 agent/bot` 规则改动**（纯流程文字微调），按需剥离，不盲搬。
- `CONTEXT.md`（+222 行新术语）混入了 `local_screen_abs_ir_v1`、Holdout 账本、`report191` 审批态、`approved_default`、CNE5 风险模型、LP 回测等大量被裁术语——**只保留** GTJA191 因子计算、公共价格尺度 `input_base_400_v1`、Universe 非 ST/非停牌（若改规则版本号同步改术语）、不可变输入/因子值快照、`materialization_key` 等保留域术语（估算保留 50–70 行，删掉 ~150 行）。“因子值库只存因子原值”这条是否原样保留在 `CONTEXT.md` 是 #493 Q3 明确列出的待拍板项（本报告建议保留该原则，因为它是薄桥不往因子库塞 IC/收益的前提）。
- ADR 0040–0047 共 8 篇新 ADR：多数围绕 CNE5/LP/Holdout/report191 门禁。**不建议整批拷贝进新分支**；若需要记录「为什么保留 `input_base_400_v1` 公共锚 + 27 DELTA as-of 重锚」和「为什么因子值库只存原值、研究与回测交给 AP」，可从中抽取 1–2 篇决策原因改写成新 ADR（或直接在新 ADR/Spec #493 里写清），把被推翻的 report191/LP/Holdout ADR 留在 `origin/spec/459-factor-system` 分支作只读历史，不混入 `main` 的现役 ADR 序列（具体编号与去留交 #493，避免旧 ADR 编号与 main 后续 ADR 冲突——`origin/main` 当前 ADR 最大编号是 0022 之后的序列，分支 0040–0047 跳号大）。
- `docs/factor-cli.md`（759L）与 `docs/factor-input-snapshot-contract.md`（79L）与 `docs/factor-input-staging-cli.md`（140L）：前两篇里 `factor-cli.md` 90% 是 `research`/`apply`/门禁文档，不整拷；只把 `materialize`/`inspect` 新用法（约 60–80 行）写进精简版文档或 README；`factor-input-staging-cli.md`（140L）按保留的 baostock + PG + freeze 子集裁剪保留（约 80–100 行）+ 新的面板装配命令说明。
- 两份研究文档 + 3 个 evidence JSON（在 `docs/research/`）及 `scripts/factor_offline_smoke_459.py`（601L）、`scripts/factor_413_real_panel_smoke_459.py`（422L）、`scripts/qstock_holdout_admin.py`（109L）：
  - 两个 smoke 脚本主体是跑 `research → local_screen → apply` 的 5 步流水线，**丢弃**（`factor_offline_smoke_459.py` 里用 `sitecustomize.py` 在子进程内拦截 socket/psycopg2 的思路可借鉴，但不必搬 1,023 行脚本）。
  - `qstock_holdout_admin.py` 随 Holdout 丢弃。
  - 两份 #459 研究文档记录的是旧 CNE5/report191 研究口径，不搬入新分支（旧分支保留只读供查）。

### 4.5 `skills/factor-selection/`、`scripts/setup_factor_research_env.py` 与 `requirements/` 两个 lock

- **`skills/factor-selection/`（共 1,328 行：SKILL.md 163、scripts/factor_task.py 347、scripts/check_doc_examples.py 170、templates/report_outline.md 119、tests/test_factor_selection.py 529）**：
  - `SKILL.md`（163L）与 `templates/report_outline.md`（119L）：**100% 围绕被裁的 5 步自研流水线**（`report191` → `local_screen_abs_ir_v1` → LP `tradable_sim` → Holdout 解封申请 → 5 层 CNE5 自研报告）写的，按 map #488 **整篇内容作废，不可照搬**。
  - `scripts/factor_task.py`（347L，纯 stdlib 子进程包装器）：质量不错的机械层——按 `docs/contracts/qstock-factor-contract.json` 校验转发参数白名单、用 `Popen`+`start_new_session` 超时时 `os.killpg`（退出码 124）、透传 JSON 输出；但内含 `recompute_check` / 主验收检查 / `--allow-approved-default` / `--unseal-id` 业务护栏。
  - `scripts/check_doc_examples.py`（170L）：机械校验 SKILL.md 里的命令示例是否都在 contract JSON 中出现（纯结构校验，无死域逻辑，只耦合 contract JSON 格式）。
  - **处置建议（交 #493 Q5 拍板「重写还是废弃」）**：
    - 若 #493 Q5 选**废弃 skill**（或并入现有 research skill）：整个 `skills/factor-selection/` 1,328 行 + `tests` **档 3 全丢**（最省事、最符合「因子筛选方法论已由 AP 回测报告替代」的方向，本报告默认估算按此计，保留 LOC 计 0）。
    - 若选**保留并改写为 AP 薄桥 skill**：只把 `scripts/factor_task.py` 抽成纯子进程执行器（删 `recompute_check`/主验收/`--allow-approved-default`/`--unseal-id`，剩 ~150 行）和 `check_doc_examples.py`（原样 170L）作**模式复用**，`SKILL.md`、`report_outline.md` 与 `test_factor_selection.py`（删 `--unseal-id`/`approved_default`/local_screen 用例后剩约一半 ~250 行需重写）全部重写，**不把旧 1,328 行当可整拷资产**。
- **`scripts/setup_factor_research_env.py`（274L，纯 stdlib）**：**档 2 裁剪/小改保留，但对 #488 的 submodule 方案必须改两处关键点（重点陷阱）**：
  - 已有好机制：在仓库外建 venv（默认 `~/.venvs/qstock-factor-research`，拒绝仓库内路径或以 `.venv` 结尾的路径，L116-126）；用 `uv`（`--python 3.11 --python-preference only-managed`）；校验 `requirements_lock_sha256`；三步安装；跑 `SELF_CHECK_TEMPLATE` 检查 Python 版本、lock sha、**`direct_url.json` 里 `vcs_info.commit_id == lock["commit_sha"]` 且非 editable**（L57-63）、18 个 `==` pin 全部匹配、零 PG 驱动（`psycopg2`/`psycopg2-binary`/`psycopg`/`asyncpg`/`pg8000` 均不在环境中）、F1–F4/E1/E2 capabilities，原子写 `ap_env_build_record.json`。
  - **陷阱 1（本地 submodule 安装必踩）**：当前 L180-185 用 `uv pip install --no-deps git+{repo_url}@{commit_sha}`（从 GitHub URL 装 git ref），所以 `direct_url.json` 带 `vcs_info.commit_id` 且不带 `dir_info` 的本地路径。而 #488 拍板的是 `vendor/AlphaPurify` submodule（本地路径），#493 Q1 计划改成 `./vendor/AlphaPurify` `--no-deps` 安装——**对本地目录安装，`pip`/`uv` 写出的 `direct_url.json` 只有 `{"url": "file:///.../vendor/AlphaPurify", "dir_info": {}}`，没有 `vcs_info.commit_id`**！原脚本 L57-63 和 `research/ap_bridge.py` preflight（`preflight_ap_environment` L797 起，同样校验 `direct_url.json` 的 commit）会**直接把本地 submodule 安装判为不合规而拒绝运行**。
    - **改法**：在脚本和薄桥 preflight 中，对 `dir_info` 类型安装改为在构建时读取 `vendor/AlphaPurify` 的 `git rev-parse HEAD`（及检查 `git submodule status` 锁定的 SHA == lock 中 `commit_sha`）并写入 `ap_env_build_record.json`，运行期 preflight 校验「`ap_env_build_record.json` 记录的 commit == lock commit + `direct_url.json` 指向的 resolved 路径等于当前仓库 `vendor/AlphaPurify` 路径 + 当前 `vendor/AlphaPurify` HEAD（可选）一致」；或者改用 `git+file://...` 安装但需确认 submodule 干净提交。推荐前者（记录构建时 SHA + 校验 `direct_url` file URL 归一化路径），并加防呆断言安装目录不在主仓库 `.venv` 内。
  - **陷阱 2（lock 哈希与 repo URL/commit 锁定）**：`requirements/alphapurify.lock.json` 里 `commit_sha="200da84fa3442ee8a839d0394e5d07d2ce984440"`、`base_commit_sha="ca5aa85553f343f66b864b5ea0387ecaeff2b6c5"`、`repo_url="https://github.com/daanZao/AlphaPurify.git"`。新 submodule 分支锁定 `qmain` 的某个 commit——**必须核对 submodule 检出的 commit 是否就是 `200da84...`（或更新 lock 文件）**，同时更新 `.gitmodules` 的 `branch = qmain`。改 lock 里任何字段都会改变文件 SHA256，`setup_factor_research_env.py` 和 `ap_bridge` preflight 里硬编码或缓存的 `requirements_lock_sha256` 期望值要同步（脚本 L~140 有对 lock 内自描述 sha 或参数传入的核对——具体核对是 `sha256(lock_file)` 与记录值比对，build record 写入实际值，因此改 lock 内容本身可重跑 build，但 `ap_bridge.py` 里若硬编码期望 lock sha 需同步改：`ap_bridge.py` 每次现算 `requirements_lock_sha256` 再传给 worker 核对 `direct_url` 与 build record，口径要一并复查）。
- **`requirements/` 两个 lock 文件**：
  - `requirements/alphapurify.lock.json`（31 行 JSON）：**保留并校准**——它是 AP fork 能力契约（`commit_sha`/`base_commit_sha`、`patch_ids=["F1","F2","F3","F4","E1","E2"]`、各 capability 布尔值、`python_version="3.11"`、`requirements_lock_sha256`、`batch_ic_method="calc_stats_for_horizons"`、`E3=false`），与 map #488「锁定带 F1–F4/E1/E2 的 qmain commit」直接对应。
  - `requirements/factor-research.lock`（18 行 pin）：**裁剪保留**——它是**隔离 venv** 的第三方依赖 pin（`polars==1.35.2`、`numpy==1.26.4`、`pyarrow==17.0.0`、`pandas==2.2.3`、`plotly==5.24.1`、`scipy==1.14.1` 等，刻意与主包 `qstock_factor` 的 `numpy>=2.2`/`pyarrow>=20` 分离）。因为 AP 自身的 HTML 报告依赖 `plotly`（`ap_quantile` worker `import plotly.io` 后 `fig.write_html`）、pandas 与 polars，**这些 pin 属于隔离 AP venv，仍需保留**（切勿因为主包删掉 scipy/plotly 就把它们从隔离 venv 的 lock 里删掉——`plotly`/`pandas` 是 AP `FactorAnalyzer` 出 HTML 的直接依赖！只需确认移除/保留的 pin 与 `vendor/AlphaPurify` 实际 import 一致即可，保守做法先原样保留这 18 个 pin）。文件改名是否保留 `factor-research.lock` 名字可由 #493 定，建议保留文件名减少脚本变动。

---

### 4.6 补充：`research/ap_bridge.py` 与 `ap_quantile.py` 能否按 #488 薄桥口径打捞？

虽然 map #488 整体裁掉 `research/` 目录，但**薄桥本身需要一个落点**（#493 Q1 建议放在 `qstock_factor/bridge/`，新增 `analyze` 命令）。旧分支里已有两段经过测试的子进程调 AP 代码，可以作为**原料**拆解复用（不建议原目录、原接口整搬）：

| 来源 | 可直接复用的部件（与 #488 薄桥口径一致） | 必须切除的部件（违反「薄桥绝不重算 IC/收益」或耦合被裁模块） |
| --- | --- | --- |
| `research/ap_bridge.py`（1,700L）——旧版只做 `ic_only` 因子 IC 分析 | • `REPO_ROOT`/`DEFAULT_LOCK_PATH`/`DEFAULT_AP_VENV` 常量结构（**注意 L37 `Path(__file__).resolve().parents[3]`**：若文件从 `research/ap_bridge.py` 挪到 `qstock_factor/bridge/ap_client.py`，深度不变则 `parents[3]` 恰好还是仓库根；若挪到 `src/qstock_factor/bridge.py` 层级变浅，`parents[3]` 会指到仓库外！必须用相对 `__file__` 重算或显式参数传入 `repo_root`）<br>• `requirements_lock_sha256` L222、`load_ap_lock` L226、`_cap_enabled` L212（F1–F4/E1/E2 能力开关校验）<br>• `map_stock_code_for_ap` L309（6 位代码 ↔ AP 代码格式转换）、`build_complete_grid_panel` L352 / `assert_unique_grid` L484（把长表面板补齐为 `(date, symbol)` 完整网格）、`map_ap_label_to_signal_date` L492（处理 AP `fac_shift`/前瞻对齐的标签日期映射）<br>• `_atomic_write_json` L191、`_atomic_write_parquet` L201、`_run_subprocess_group` L720（`Popen` + 进程组超时 `killpg`）<br>• `preflight_ap_environment` L797（隔离 venv、非 editable、`direct_url` commit/lock sha 校验——**按 §4.5 改成本地 submodule 的 dir_info 校验**）<br>• 子进程 worker 模板字符串中 `FactorAnalyzer.calc_stats_for_horizons`（E2，`batch_ic_method` 命中）/`calc_stats_for_horizon` 的调用骨架：它只取 AP 算好的 IC 输出，不调 `run()`、不产 HTML | • `_average_ranks` L513、`compute_self_rank_ic` L521、`summarize_rank_ic_series` L594（在裁剪后的 IC 序列上自己算 mean/std/t-stat/IR 摘要——若 map #488 的「绝不重算绩效/IC 统计」严格执行，IC 均值/ICIR/t 值应直接读 AP `calc_stats_for_horizons` 返回的 stats 表，而不是自己拿 numpy 算；**若 #493 认为对 AP 已返回的 IC 序列做区间裁剪后的 mean 属于统计汇总而非重算 IC，也要显式写进薄桥规格**，默认建议直接用 AP 返回的 stats）、`compare_rank_ic_series` L659、`_normalize_ic_map` L639 以及 worker 内的 `_get_self_ic`/`compare_self_rank_ic` 自算 IC 对账块（合计约 250–300 行）——**直接违反 #488「薄桥绝不重算 IC」**<br>• `validate_bridge_task_manifest` L262 中绑死旧研究 manifest/local_screen/`ap_total_timeout` 业务字段的部分（换成薄桥自身的任务参数 schema） |
| `research/ap_quantile.py`（710L）——分层收益 HTML | worker 中 `from alphapurify.FactorAnalyzer import FactorAnalyzer, ResearchConfig, AnalysisConfig`（L504）、`fa.run()`（L618）+ AP 自带 sheet 方法（`create_long_return_sheet`、`create_long_short_return_sheet`、`create_single_fac_ic_sheet`、`create_short_return_sheet`，L627-630）+ `fig.write_html(str(html_path), include_plotlyjs=True)`（L634）——**完全符合 #488「分层与报告交给 AP、`fig.write_html()`」的要求**，可作为 `analyze` 输出 HTML 报告的 worker 模板核心 | • 顶层 L28 `from qstock_factor.research.auxiliary import apply_multiols_left_join` 和 `run_multiols_bridge`（L410-485，调 `APr_utils.multiOLS_neutralize` 并用 `auxiliary` 校验）——`auxiliary.py` 在 map #488 明确裁掉，且 multiOLS 属额外多因子中性化扩展（E3 在 lock 里本来就是 false），**连同 `run_multiols_bridge` 整块删掉**<br>• `_extract_stats`（L556）若是自己汇总收益/换手指标需检查——只透传 AP `fa` 已产出的表，不自行推导年化/换手公式 |

> **给 #493 的桥接边界结论**：把上面两列「可复用部件」合并抽成独立的 `qstock_factor/bridge/`（约 350–550 行新代码，主要由搬移旧函数体构成），主进程绝不 `import alphapurify`，子进程落盘临时目录后用隔离 venv 的 python 执行磁盘上的 `.py` worker（**不要 `python -c` 或 stdin 传脚本**，旧代码已踩过 macOS/进程组信号问题并专门规避），输出直接消费 AP 的 stats/IC parquet 与 `write_html` 文件；测试只验证「调用了正确的 AP 公开入口 + 超时 killpg + 环境 pin/lock 校验 + 原样透传输出」，**删掉一切用 numpy 重算 IC 去对账 AP 的断言**。

---

## 5. 三档打捞结论总表、保留 LOC 估算与 cherry-pick 陷阱 Top 5

### 5.1 三档打捞总表（以文件为最小粒度；档 2 列出要删/改的符号）

> 「档 1」= 整文件原样拷贝；「档 2」= 指定删除/改写列出的符号或行段后拷贝（或按思路抽取函数体重写）；「档 3」= 丢弃（保留在只读分支 `origin/spec/459-factor-system` 供审计，不进新分支）。

| 档位 | 目标区域 | 具体文件 | 说明 / 必须处理的裁剪点 |
| --- | --- | --- | --- |
| **档 1：直接整文件拷贝** | `qstock_factor` 因子计算纯闭包 | `src/qstock_factor/domain/ops.py`、`ast_parser.py`、`price_scale.py`、`formula_registry.py`、`engine.py`、`domain/__init__.py`、`src/qstock_factor/store/__init__.py`（1 行 docstring） | 零 risk/apply/research/Holdout/selection_rules 耦合。`engine.py` 虽可用 `inputs.universe_mask` 覆盖掩码，但本体代码无需改 |
| | `qstock_factor` 数据资产 | `src/qstock_factor/data/gtja191_v1_canonical_formulas.json`、`gtja191_v1_formula_set_payload.json`、`gtja191_v1_frozen_config.json` | 3 个 GTJA JSON 原样拷贝（sha 与 `constants.py` 里的 `GTJA191_FORMULA_SET_HASH` / frozen config hash 绑定，**不能重排格式或改字节**，否则哈希校验失败） |
| | `qstock_factor` 通用小模块 | `src/qstock_factor/types.py`（23L，可选） | 纯类型别名，无耦合；若裁剪后没人 import 也可不拷 |
| | 因子测试纯核心 | `tests/factor/test_factor_ops.py`、`test_factor_engine.py`、`test_factor_ast_and_registry.py`、`tests/factor/conftest.py` | 连同离线禁 PG/socket 的 conftest 一起搬 |
| | D0 baostock 补采核心（CLI 侧） | `src/qstock_cli/factor_staging/baostock_staging.py` | 依赖的 `qstock_core.runtime.baostock_{api,lease,errors}` 在 `origin/main` 原样存在；Holdout 护栏 `end_date>=20220104` 可用现有 `--allow-holdout` 放行（或顺手删护栏降为档 2，推荐档 1 原样保留租约/节流纪律） |
| **档 2：裁剪/小改后拷贝（含原料抽取）** | 常量与资源 | `src/qstock_factor/constants.py`（→~48 行）、`src/qstock_factor/resources.py`（→~40 行） | `constants.py` 删 `INDUSTRY_39`、`STYLE_9`、`RISK_MODEL_*`、`DEV_REPRO_WINDOW`/`SELECTION_WINDOW`、`HOLDOUT_*`、`SCHEMA_FILES`；`resources.py` 删 `load_schema`（或去 `SCHEMA_FILES` 依赖） |
| | Universe | `src/qstock_factor/domain/universe.py`（169→~110 行） | 删 `compute_x_industry`（L116-169）、`IndustryRecord`/`IndustryAssignment`（L30-40）与 `INDUSTRY_39` import；保留 `bare_stock_code`/`is_hs_a_share_code`/`compute_universe_mask`。上市天数/pending 排除在面板装配或 `inputs.universe_mask` 传入处补齐 |
| | IDV 与错误契约 | `src/qstock_factor/errors.py`（→~50 行）；`domain/contracts.py` 仅抽 `file_sha256` + `INPUT_DATA_VERSION_PAYLOAD_KEYS` + `compute_input_data_version`（~90 行） | 建议把这 ~90 行 IDV 纯哈希代码放进 `store/_idv.py`（或内联进 `input_snapshot.py`），从而**整删 `domain/contracts.py` 文件**与 `jsonschema` 依赖；`errors.py` 同步删掉未保留模块的错误码与对应 4 个 `ARTIFACT_SCHEMA_VERSIONS` 键 |
| | 存储三件套 + inspect | `src/qstock_factor/store/runs.py`（130L，若不删 `external_factor_binding` 4 槽位则实际等同档 1）、`store/input_snapshot.py`（→~175 行）、`store/snapshots.py`（→~410–430 行）、`store/inspection.py`（→~110 行） | `input_snapshot.py`：去 `contracts` import、明确 panel 文件筛选防误拼、确认 `is_st` 列与 `amount_unit`。<br>`snapshots.py`：删 `_load_factor_set_manifest` 中 `approved_default.json` 回退与 `contracts.validate_manifest` 调用（改为轻量配方 JSON 校验 `factor_ids`/`formula_set_hash`/`op_semantics_version`/`universe_rule_version`/`recursion` 等必需键）；**删 L200-205 与 L212-215 Holdout 门禁与 2021-12-31 默认截断**；清理 Run Manifest 中 LP/策略占位字段。<br>`inspection.py`：删 L11-12 `holdout`/`registry` 顶层 import 及总览里 `verify_default_pointer`/`compute_reference_index`/`derive_store_holdout_state` 分支 |
| | CLI | `src/qstock_factor/cli.py`（298→~180 行） | 删 `research`/`apply` parser（L57-102）与 dispatch（L193-245）；删 `--unseal-id`、`--factor-set-id`、`--factor-set-version`；`--factor-set-manifest` 改必填（或改名 `--factor-recipe`） |
| | 包声明 | `pyproject.toml` 的 `factor` extra、`qstock-factor` script、`package-data` 三处 | `factor` extra 精简为 `numpy>=2.2,<3`、`polars>=1.35.2,<2`、`pyarrow>=20,<29`；其余两处原样保留 |
| | 因子测试（小裁） | `tests/factor/test_factor_price_universe.py`、`test_factor_store.py`、`test_factor_cli_contract.py`、`test_factor_skeleton.py`；`tests/support/factor_store_fixtures.py` 中的 `build_input_snapshot_fixture` + `EXPECTED_INPUT_HASH_KEYS` | 删 `x_industry_39` 测试；删 Holdout/approval/`local_screen`/gate/32-kind 固定数断言或同步改新错误码；`test_factor_skeleton.py` 删 4-schema、ADR 0040–0047 与被裁文档断言；fixture 文件删 `write_factor_set_manifest_for` 对 `factor_fixtures.make_valid_manifest` 的依赖（本地写最小配方） |
| | infra 门禁与因子 CLI 契约 | `tests/infra/test_core_import_boundaries.py` 与 `test_test_suites.py` 中的 factor 段落、`scripts/qstock_factor_contract.py`、新生成的 `docs/contracts/qstock-factor-contract.json` | 保留禁 PG/上游/入口包/`alphapurify` 的 AST 与文本门禁；把 `FACTOR_SUBPACKAGES` 与 schema 文件硬编码列表改为新布局；`qstock_factor_contract.py` 改 `"issue"` 元数据后在裁剪完重新 `capture` |
| | D0 其余模块（CLI 侧） | `factor_staging_cli.py`、`factor_staging/{__init__,common,pg_export,freeze}.py` | `__init__.py` 去 eager baostock import；CLI 加 `--codes-file`、收窄默认 `--apis`；`common.py` 删 fin3 dedup 与未用 Tushare API（若 Tushare 全裁）；`pg_export.py` 保留 `index_daily`/`trade_calendar`（和 AP 需要的 `sw_industry_*`），删 `stock_daily_raw`；`freeze.py` 删/泛化 `--panel-npz` 分支、把 `universe_includes_delisted` 改为实测统计、保留 tmp 目录 + `os.rename` 原子发布与 `--verify`。**另需新写 baostock raw+adj → 面板 Parquet 装配器（~250–350 行，非现有代码）** |
| | AP 环境与薄桥原料 | `scripts/setup_factor_research_env.py`（274L→~260 行）、`requirements/alphapurify.lock.json`、`requirements/factor-research.lock`；以及 `research/ap_bridge.py` 与 `research/ap_quantile.py` 中的指定函数/worker 片段 | `setup_factor_research_env.py`：**把 git URL 安装改为 `./vendor/AlphaPurify` `--no-deps` 安装，并把 `direct_url.json` 的 `vcs_info.commit_id` 校验改为本地 `dir_info` + build record 中记录的 submodule HEAD 校验**；两个 lock 原样保留（`alphapurify.lock.json` 核对 `commit_sha` 是否等于 submodule 锁定 commit）。薄桥从 `ap_bridge.py` 抽 preflight/lock/原子写/`_run_subprocess_group`/`map_stock_code_for_ap`/`build_complete_grid_panel`（~250 行，**改 `REPO_ROOT` 解析与 submodule preflight**），从 `ap_quantile.py` 抽 `FactorAnalyzer` + sheet 方法 + `fig.write_html` worker（~120 行），组装到新 `qstock_factor/bridge/`（总计 ~350–550 行） |
| | 文档与术语（极少量） | `AGENTS.md`、`CONTEXT.md`、`docs/knowledge-graph.md`、`docs/factor-input-staging-cli.md` 相关段落 | 只保留因子计算/价格尺度/输入与因子值快照/D0 staging 术语；`AGENTS.md` 四包描述删「`research`/`apply` 由后续 task 交付」并同步新命令 |
| **档 3：丢弃（整文件/整目录不进新分支）** | CNE5 与风险模型 | `src/qstock_factor/risk/` 全目录（10 个 `.py`，共 4,616 行，含 54 行 `__init__.py`） | 含 `ff3.py`/`benchmark.py`/`x_style_store.py`/`descriptors.py`/`engine.py` 等。唯一需要的外部序列 `BENCH_CLOSE`/`BENCH_OPEN` 直接从 `index_daily` 取，**不要**为接基准序列去搬 `risk/` |
| | LP / 回测 / 交易模拟 | `src/qstock_factor/apply/` 全目录（10 个 `.py`，共 4,571 行） | LP 优化、fraction ledger、limits、backtest、audit 全裁；交易规则参数由 AP 侧负责（#460 仅提供证据文本） |
| | 自研研究引擎/统计/报告/辅助 | `src/qstock_factor/research/` 下的 `engine.py`（1,435）、`stats.py`（486）、`cross_section.py`（279）、`report.py`（578）、`auxiliary.py`（296）、`windows.py`（162），以及裁完薄桥原料后的 `ap_bridge.py`/`ap_quantile.py` 原文件 | 薄桥落新 `bridge/` 目录后，`research/` 目录整体消失 |
| | 选股规则与 Factor Set 审批 / Holdout / manifest 重校验 | `src/qstock_factor/domain/selection_rules.py`（552）、`src/qstock_factor/domain/contracts.py`（抽走 IDV 后的剩余 ~510 行）、`src/qstock_factor/store/manifests.py`（277）、`store/registry.py`（537）、`store/holdout.py`（806） | 前三件（selection/manifests/registry/holdout）共 2,172 行，加 `contracts.py` 裁后剩余约 510 行，合计约 2,680 行直接丢 |
| | CNE5/manifest/strategy/gate JSON Schema | `src/qstock_factor/data/` 下 4 个 `.schema.json`（`factor-set-manifest-v1`、`strategy-params-v1`、`local-screen-abs-ir-gate-snapshot-v1`、`factor-research-report-v2`，共 1,596 行） | 全删；连 `tests/factor/test_factor_schemas.py` 一起丢 |
| | 测试大头（约 26–27 个文件） | `test_ap_bridge.py`（不整拷，只把子进程/preflight 测试思路搬进新薄桥测试）、`test_apply_*`（4 个）、`test_backtest_*`（2 个）、`test_audit.py`、`test_benchmark.py`、`test_cne5_*`（2 个）、`test_ff3.py`、`test_risk_financials.py`、`test_x_style_store.py`、`test_snapshot_data_integration.py`、`test_auxiliary_and_quantile.py`、`test_cross_section_and_windows.py`、`test_research_*`（3 个）、`test_factor_holdout.py`、`test_factor_registry.py`、`test_factor_manifests_store.py`、`test_factor_selection_rules.py`、`test_factor_schemas.py`、`fixtures/manifest_candidate_456_preview_pre_amendment.json`、`tests/support/factor_fixtures.py` | 合计约 9,600+ 行测试/fixture 丢弃（其中 `test_ap_bridge.py` 若按 §4.3 计入新薄桥测试素材，新写预算已单列在薄桥测试 ~300 行中） |
| | 死脚本、旧 smoke 与旧审批 CLI 契约文件直接 copy | `scripts/qstock_holdout_admin.py`、`scripts/factor_offline_smoke_459.py`、`scripts/factor_413_real_panel_smoke_459.py`；旧 `docs/factor-cli.md`（不整拷）、ADR 0040–0047（不整批搬）、两份旧 `docs/research` 报告与 3 个旧 evidence JSON | 旧分支保留只读即可，新分支不背历史包袱 |
| | `skills/factor-selection/` | 默认全目录 1,328 行（含 `SKILL.md`、`report_outline.md`、`factor_task.py`、`check_doc_examples.py`、`test_factor_selection.py`）丢弃 | 若 #493 Q5 拍板保留 skill，则按 §4.5 只复用 `factor_task.py` 的子进程包装模式与 `check_doc_examples.py`（合计 ~320 行原料）重写 |
| | 无关 mypy 噪音改动 | `src/qstock_cli/adapters/lhb_fuyao_adapter.py`、`qfq_backfill.py`、`tools_board.py`、`tools_index.py`、`src/qstock_core/domain/index_minute60.py`、`read_model/minute60.py`、`read_model/weekly.py`、`runtime/env_file.py` | 已逐一核对完整 diff：100% 是 `typing.cast`、变量重命名与 `Path` 类型标注噪音，与因子无关，**全部不捞**（避免给 `origin/main` 带来无谓 churn） |

### 5.2 预计保留的 LOC 估算

以下只统计 `src/qstock_factor` 与其对应测试（不含 `data/*.json` 数据文件与 `docs`），并区分「不含薄桥」与「含 #488 薄桥」两种口径：

| 组成部分 | 旧代码行数（`a95587a`） | 预计保留 LOC | 计算依据 |
| --- | --- | --- | --- |
| `src/qstock_factor/`（`domain` + `store` + `cli` + `constants`/`resources`/`errors`/`types`/`__init__`） | 6,520 行（root 524 + domain 3,343 + store 2,653，含 types 23 行） | **~3,250–3,400 行**（占保留域旧源码约 50%） | `ops` 470 + `ast_parser` 495 + `formula_registry` 194 + `price_scale` 173 + `engine` 692 + `universe` ~110 + `constants` ~48 + `resources` ~40 + `errors` ~50 + `__init__`×3 ~11 + `runs` 130 + `input_snapshot` ~175 + `snapshots` ~420 + `inspection` ~110 + `cli` ~180 ≈ **3,293 行**（IDV ~90 行已含在 `input_snapshot` 增行或单列 `store/_idv.py` 内，不重复计） |
| 新增/重组薄桥 `qstock_factor/bridge/`（若 #493 Q1 采纳） | 原料散在 `ap_bridge.py`/`ap_quantile.py`（2,410 行） | **~350–550 行** | 抽取 preflight/lock/子进程组/网格映射 ~250 行 + `write_html` worker 与薄入口 ~150–250 行；删除全部自算 IC 与 multiOLS |
| **小计：`src/qstock_factor` Python 代码** | 全包 `.py` **21,354 行**（另有 JSON 资源 3,943 行，总计 25,297 行） | **纯旧代码搬运 ~3,250–3,400 行（约为原包 `.py` 总量的 15%）；含薄桥合计 ~3,600–3,950 行** | 另需整拷 3 个 GTJA JSON 数据文件（约 2,347 行 JSON，不计入 Python LOC，原样保留保证公式哈希不变） |
| `tests/factor/`（含 `conftest.py`） | 11,029 行（35 个测试文件 + conftest） | **~1,700–1,800 行**（不含新薄桥测试）；若含新薄桥测试（~250–350 行）则 **~1,950–2,150 行** | 整拷 4 文件 1,021 行 + conftest 41 + `price_universe` ~144 + `store` ~285 + `cli_contract` ~150 + `skeleton` ~65 + fixture 本地内联增量 ≈ **~1,706–1,760 行** |
| `tests/support/` 因子 fixture（附列，避免与上面重复） | 565 行（386 + 179） | **~120 行**（`factor_store_fixtures.py` 的输入快照构造部分；若已按上表计入 `tests/factor` 估算则不重复加） | `build_input_snapshot_fixture` L61-157 ~96 行 + `EXPECTED_INPUT_HASH_KEYS` ~23 行 |

> 附带（不在票面「`qstock_factor` 代码与测试」口径内，供 #493 估算整体工作量参考）：
> - D0 staging（`src/qstock_cli/factor_staging*`）：保留 `common` ~220 + `baostock_staging` 394 + `pg_export` ~170 + `freeze` ~350 + `cli` ~180 ≈ **~1,310 行**（另需新写面板装配器 ~250–350 行），对应 `tests/cli/test_factor_staging_cli.py` 裁剪后约 **~350–450 行**。

### 5.3 Cherry-pick / 选择性拷入时最容易踩中的死依赖与坑（Top 5 + 补充 3 条数据坑）

按「一旦踩中就会让最小闭包起不来、或悄悄产出错误结果」的严重度排序：

1. **Top 1：`store/inspection.py` 与 `store/snapshots.py` 顶层的「间接审批/Holdout 拉链」导致 import 即炸。**
   - 现象：明明只保留了 `materialize`/`inspect`，`import qstock_factor.cli` 或跑 `materialize` 时报 `ModuleNotFoundError: No module named 'qstock_factor.domain.selection_rules'`（或 `contracts.validate_manifest` 校验失败 / `holdout` 相关报错）。
   - 链条：`cli.py` 顶层 import `store.inspection` → `inspection.py:11-12` 顶层 import `store.holdout` 与 `store.registry` → 两者 import `store.manifests` → `manifests.py:16` import `domain.selection_rules` → `selection_rules.py` import `domain.contracts`（`jsonschema`）并要求整套 schema 文件存在；同时 `snapshots.py` 顶层 import `domain.contracts` 且默认去读 `registry/approved_default.json`。
   - 解法：裁剪 `inspection.py` 顶层 import、改 `snapshots.py` 为显式轻量配方参数、把 `compute_input_data_version` 从 `contracts.py` 剥离，才能彻底斩断这条链（静态 AST 测试加一个「仅 import `qstock_factor.cli` 并跑通 help/materialize」即可验证）。

2. **Top 2：直接对 `origin/spec/459-factor-system` 做 git cherry-pick 会把 31 个混杂提交的死代码全部带回（或产生大面积语义冲突）。**
   - `a95587a` 的 31 个提交把 D0 staging、CNE5/LP、Holdout、`research/ap_bridge` 的自算 IC、skill 文档、ADR 0040–0047 与 factor 核心交织推进（后面提交还会回头改前面核心文件的 manifest/IDV 字段），**不存在按单票干净 cherry-pick 的切法**（连 `tests/support`、`errors.py` 错误码表、schema 文件都是跨提交演进）。
   - 解法（与 #493 Q6 建议一致）：从最新 `origin/main`（或 spec 分支新基点）切新分支，**按本报告 §5.1 的文件清单做 `git checkout a95587a -- <具体保留路径>` 或对保留文件 `git show a95587a:<path> > <path>` 选择性拷入再手工删段**，绝不 cherry-pick 提交区间。特别小心 `tests/infra/`、`AGENTS.md`、`CONTEXT.md` 不能用 `git checkout` 整文件覆盖 `origin/main` 版本（它们在分支上只改了局部段落，覆盖会回退 `main` 上其他 PR 的更新），必须用段落级 patch/手工合并。

3. **Top 3：Holdout 三道隐藏闸门 + 旧快照校验自哈希，导致「代码裁干净了却永远物化不出 2022 年后的数据 / 手改 manifest 读不出」。**
   - 闸门 1–3（全在 `store/snapshots.py`）：L200-205 无 `--unseal-id` 拒绝 `>=2022-01-04`；传了 `--unseal-id` 仍硬拒绝 `unseal_grant_invalid`；L212 `end_req or min(date_end, "2021-12-31")` 静默截断默认结束日到 `2021-12-31`。只删第一处不删后两处，#477 物化「最新全量因子」时不会报错，却**悄悄只物化到 2021-12-31**（静默数据截断，比报错更危险）。
   - 旧快照/旧输入快照自哈希：`manifest.json` 有 `manifest_content_sha256` 自哈希与 `materialization_key_payload` 哈希校验；想「顺手把旧快照 manifest 里的 `external_factor_binding` 字段删掉让它变干净」会立即破坏自哈希导致读取拒绝。要么原样读旧 manifest（裁剪代码保持读取兼容），要么走新 `materialize` 产出新快照。

4. **Top 4：Alpha30 / Alpha75 / Alpha149 / Alpha181 / Alpha182 外部序列未接线 → 静默产出整列 NaN，而 `materialize` 照样报成功。**
   - `engine.py` 把缺失的 `BENCH_CLOSE`/`BENCH_OPEN`/`MKT`/`SMB`/`HML` 填全 NaN（`_OPTIONAL_MISSING_IDS`），不会抛错；`input_snapshot.py` 根本不会去加载 `index_daily` 给 `bench_close`，`materialize_snapshot` 调 `compute_factors` 也没传这些参数。旧分支留下的本地快照很可能这 5 列全 NaN。
   - 解法：#477 跑完后必须检查 `manifest.json` 的 `factor_non_nan_coverage`（或抽样 scan），并在流水线里把基准指数 `close`/`open` 显式接入 `FactorInputArrays.bench_close/bench_open`；Alpha30 的 `MKT/SMB/HML` 在 CNE5/FF3 裁掉后需 #493 明确口径（见 §3.3）。同时**不要删** `ast_parser.py` 里的 `BENCH_CLOSE`/`MKT` 等 `ALLOWED_IDS`——删了会让 191 条公式注册表哈希/解析直接失败。

5. **Top 5：把隔离 venv 的 lock / preflight 和主包 extra 混为一谈，或按 git URL 的 `vcs_info` 校验本地 `vendor/AlphaPurify` submodule。**
   - 两个方向都会炸：① 若为了精简把 `scipy` 或 `plotly` 从隔离 AP venv 的 `requirements/factor-research.lock` 删掉，AP `FactorAnalyzer`（scipy 统计 / plotly `fig.write_html`）会在隔离 venv 运行期 ImportError；而主包 `factor` extra 里确实只留 `numpy/polars/pyarrow` 即可。② 把 `setup_factor_research_env.py` 和 `ap_bridge.py` preflight 原样搬来却按 #488 改成 `pip install --no-deps ./vendor/AlphaPurify`，`direct_url.json` 没有 `vcs_info.commit_id`，preflight 100% 报环境不匹配。另外挪 `ap_bridge.py` 文件位置时若忘了检查 `Path(__file__).resolve().parents[3]`，会把仓库根目录算错，导致找不到 `requirements/alphapurify.lock.json`。
   - 解法：按 §4.5 同步修改环境安装方式与 preflight 校验逻辑；两个环境（主进程 vs 隔离 AP venv）依赖严格分离、互不污染。

**补充 3 条数据层隐蔽坑（不进代码 Top 5，但写进实施任务验收）**：
- **D0 `amount` 单位**：baostock `raw_daily` 的 `amount` 字段是**元**；`price_scale.vwap_raw_wan_yuan` 期望万元，`input_snapshot.py` 只有 `manifest["amount_unit"]=="yuan"` 时才除 10000。装配面板时若直接把元当万元写进 `amount_wan` 或忘了写 `amount_unit`，VWAP 会放大 10,000 倍（191 个用 VWAP 的因子全废且不报错）。装配器统一输出 `amount_wan = amount_yuan / 10000` 并在 manifest 固定单位语义最稳妥。
- **输入面板 Parquet 误识别**：`input_snapshot.py` 按「有 `trade_date`+`stock_code`+`raw_close`/`close`」自动挑选 panel 文件；若把含 `close` 列的指数日线 Parquet（`index_daily` 导出通常带 `close` 和 `trade_date`，若列名是 `stock_code` 或 `code` 需警惕映射）也放进 `files[]`，可能被当成股票面板对角拼接导致重复键报错或污染价格。D0 `index_daily` 用 `index_code`/`code` 列名（不带 `stock_code`）或限制 panel 文件路径 `panel/` 前缀可防呆。
- **`universe_includes_delisted` 与上市/pending 掩码**：`freeze.py` 目前只透传布尔参数（不实测），而 `compute_universe_mask` 默认 `listed_mask=isfinite(raw_close)`（无上市天数门槛、无 pending/mixed 过滤）。这三项都需要在 D0 面板装配阶段显式落进数据/掩码，并加测试断言实测值——否则 #475/#493 Q2 的验收「非 ST + 上市天数 + 排除 pending/mixed + `universe_includes_delisted` 实测 true」没有代码承载点。

---

## 附：交给 #493 决策的待拍板问题汇总（本报告不代拍板）

1. **包名与目录布局**：是否保留第四包名 `qstock_factor`（含 `domain/`、`store/`、`bridge/` + 薄 `cli.py`），还是另起包名；D0 面板装配器放在 `qstock_cli/factor_staging/` 新模块还是 `factor_staging/panel_assembly.py`（本报告建议后者，CLI 侧）。
2. **`materialization_key` 是否删 FF3 的 `external_factor_binding` 槽位**：建议保留 key 形状（4 槽位为 `None` 或改放基准指数 sha）以复用旧快照兼容逻辑；因子值快照 manifest 是否继续要求自哈希（本报告建议保留，它正是防篡改与不可变的保障）。
3. **Alpha30 的 `MKT`/`SMB`/`HML` 来源**：接受该因子暂为 NaN 并显式披露，还是在 D0 侧新增独立的外部因子收益小数据集喂入（与 CNE5/FF3 重引擎彻底切割）。
4. **IC 统计口径**：`analyze` 是原样透传 AP `calc_stats_for_horizons` 产出的 IC 与统计表（最严格符合 #488），还是允许在裁剪后的子区间上重新汇总均值/IR（需明确写进 #493 规格，本报告默认前者）。
5. **`skills/factor-selection/` 去留**：默认丢弃；若保留则重写为面向 AP 薄桥的技能（复用子进程包装器模式）。
6. **薄桥环境 pin 与 submodule commit 一致性**：确认 `vendor/AlphaPurify` 的 submodule commit 与 `requirements/alphapurify.lock.json` 的 `commit_sha=200da84fa3442ee8a839d0394e5d07d2ce984440`（或更新后的锁定值）一致，并同步 `requirements_lock_sha256` 与本地路径安装的 preflight 校验。
