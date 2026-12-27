# 主 Spec 蓝本（全文附件）00：总览、跨票收敛与领域模型

> 对应 GitHub 主 Spec 标题：`Spec（待核实）：基于短周期价量特征的多因子选股体系（因子库 / 因子研究 / 因子应用）`。本文件与同目录 01–06 合起来是主 Spec issue 的完整详细附件（含全字段表、数学公式与票级拆分正文）。


- **Label**：`needs-triage`（本 Spec 终审前保持「待核实」）
- **地图 / 汇总任务**：Map [#394](https://github.com/daanZao/q_stock_skills/issues/394) · 汇总蓝本票 [#409](https://github.com/daanZao/q_stock_skills/issues/409)（本 Spec 即 #409 输出产物 1）
- **状态**：`Spec（待核实）— 待用户终审`。按 #394 地图基线 Q1=A 与 #409 非目标，本蓝本**只做规划契约，不含正式产品实现合 main、不建 PG 表、不做生产回填**。**经用户在评论或会话中明确确认本 Spec 可交付实施后**，方可按 §10 拆建实施票（`<specId>` 实施后确定）、切 `spec/<specId>-factor-system` 分支；#409 与 #394 在用户确认前不关闭。
- **配套蓝本文件（与本文同提交冻结于草案分支）**：
  - JSON Schema（Draft 2020-12，全部通过 `check_schema` 与正反例测试）：
    - [`factor-set-manifest-v1.schema.json`](../schemas/factor-set-manifest-v1.schema.json)
    - [`factor-research-report-v2.schema.json`](../schemas/factor-research-report-v2.schema.json)（`metrics.json`）
    - [`strategy-params-v1.schema.json`](../schemas/strategy-params-v1.schema.json)
    - [`local-screen-abs-ir-gate-snapshot-v1.schema.json`](../schemas/local-screen-abs-ir-gate-snapshot-v1.schema.json)
  - 冻结定义自足副本：[`gtja191_v1_formula_set_payload.json`](../gtja191_v1_formula_set_payload.json)（重算 SHA256 精确等于 `formula_set_hash`）与 [`gtja191_v1_canonical_formulas.json`](../gtja191_v1_canonical_formulas.json)（191 条 `canonical_string` 与 `definition_hash` 逐一核验）；#402 冻结算子/递推配置快照 [`gtja191_v1_frozen_config.json`](../gtja191_v1_frozen_config.json)。
  - 离线校验器与审计报告：`../409-factor-spec-drafts/validate_blueprint.py`、`test_validate_blueprint.py`（10 项全绿）、`validation_report.json`（含 #456 预览工件迁移实测前后哈希）。
  - 同步草案：[`../409-factor-spec-drafts/context-md-draft.patch`](../../409-factor-spec-drafts/context-md-draft.patch)（已 `git apply --check`）、[`context-terms-preview.md`](../../409-factor-spec-drafts/context-terms-preview.md)、[`adr-index.md`](../../409-factor-spec-drafts/adr-index.md) 与 ADR 0040–0047（`../409-factor-spec-drafts/adr-drafts/`）、[`knowledge-graph-updates.md`](../../409-factor-spec-drafts/knowledge-graph-updates.md)。
  - 详细拆票手册：[`../409-factor-spec-drafts/implementation-ticket-plan.md`](../../409-factor-spec-drafts/implementation-ticket-plan.md)。

---

## 0. 用户终审重点：跨票差异收敛与后序覆盖说明（#409 必须显式统一项）

以下 9 点是把已关闭票拼成一套可实施契约时必须统一的地方。每点给出本蓝本采用的**唯一有效口径**及依据；用户终审确认本 Spec 即视为确认这些收敛规则。

| # | 差异 / 历史冲突 | 本蓝本唯一有效口径 | 依据与理由 |
|---|---|---|---|
| C1 | **Step1/Step2 投影矩阵 39 vs 48 列**：#405 文字写 `Z=[X_industry(39), X_style(9)]` 48 列；#413 用户拍板残差矩阵用 `X_industry` 39 列，#455/#456 `local_screen_abs_ir_v1` 均按 39 列执行 | **v1 主链 Step1 正交、单因子 Step2 `f_k`、联合 `f^{(J)}` 的 `u` 投影与 Alpha Model IC 事后残差 `ε_actual` 统一只用 `X_industry` 39 列（无截距）**，`metrics.json.time_and_sample_contract.step1_neutralization_matrix` 固定 `"X_industry_39"`，无运行时切换开关。`X_style` 9 列用于 **LP 风格暴露约束**与 `preprocess_sensitivity` 辅助 `multiOLS` 子块 | 后序用户拍板（#413）+ #456 候选名单筛选一致性：候选的筛选 `f_k` 与运行时 `E(ε)` 必须用同一组 `u_k`。因 `u_k ⊥ X_industry`，`α̂` 与 `ε_actual` 同在 `col(X_industry)⊥` 内，FWL 自洽；组合风格中性由 LP `X_style'w ≈ X_style'b ± 0.1` 保证。报告披露「u_k 为行业正交残差，未在 Step1 二次风格正交」。详见 ADR 0043 |
| C2 | **`X_style` 未物化能否跑、以及 Step1/Step2 是否需 `X_style` Parquet** | `materialize` 与 `research` 主裁决口径（`f_k`/IR/IC/Top-N/相关/`local_screen` 筛选）**不需要 `X_style` Parquet**（`X_industry` 39 列恒有归属）；`apply` 解 LP **必须有已物化 `X_style`**，否则 fail closed `exit 1` / `error_kind="style_snapshot_not_materialized"`；`auxiliary.preprocess_sensitivity` 中需风格载荷的 `multiOLS` 子块缺 `X_style` 时输出 `null` + `skipped_reason="x_style_not_materialized"` | 使 191 主研究与本地筛选不被财报大回补卡死；同时不允许 LP 静默退化为无风格约束 |
| C3 | **`style_snapshot_ref` 在 `candidate` 与 `approved_default` 的含义不同** | 外壳恒为 `{uri, sha256}`（Manifest 字段不加键）。被引 JSON 两种 `schema`：① `x_style_snapshot_spec_reference/v1`（规格绑定占位，如 #456 `x_style_snapshot_spec_ref.json`）只许 `draft`/`candidate` 持有；② `x_style_payload_index/v1`（已物化载荷索引，含 `segments[{path, sha256, start_date, end_date, rows}]`）用于 `approved_default` 晋升和一切 `apply` LP 调用，并逐段核文件 SHA256 | 满足 #456 §4 诚实披露（不伪造未存在面板哈希）与 §4.1 `approved_default` 门禁；替换占位为物化索引会改变 `manifest_hash`（属预期配方变更）。见 ADR 0043 |
| C4 | **Factor Set Manifest v1 字段集被 #408 增补、`selection` 默认键省略二义、`metrics.json` 版本** | `factor_set_manifest/v1` 加入顶层 **`warmup_max_missing_slots`**（integer, minimum 0, 默认 20, 计入 `research_config_hash`）。为消除「省略 vs null」哈希二义，Schema 顶层 34 键、`selection` 全 5 键、`approval` 全 4 键全部 `required`（无值写 `null`），全对象层 `additionalProperties: false`。`research_config_hash` 恰 12 键（含 `warmup_max_missing_slots`，`winsorize_mean_3sd` 按模式派生）。研究报告 `metrics.json` 首版实现直接用 **`factor_research_report/v2`**（v1 无实现产物；= #405 v1 全集 + `warmup_max_missing_slots`/`window_calendar_span`/`valid_factor_return_days` + `step1_neutralization_matrix` + `auxiliary.preprocess_sensitivity` + 全量 `ap_ic_only`） | #408 §四.1 已生效修订、#406 Q13、#456 对 `selection` 5 键闭包的保护。Schema 文件即实现基线 |
| C5 | **#456 预览工件通不过正式 v1 Schema** | #456 预览（commit `14f52d9`）是**研究预览不是正式封板品**：① Manifest 缺 `warmup_max_missing_slots`；② gate 快照 191 行 `dev` 全缺 `bh_qvalue_global`/`m_test_global`/`m_test_within_d`（573 个 Schema 缺键错误）。正式注册时须：补 `warmup_max_missing_slots=20` → 从 #455 `f_k` 序列独立重算补齐 gate 快照三列/族大小并核快照字节 SHA256 → 更新 `gate_metrics_snapshot_ref.sha256` → 重算 `research_config_hash` 与 `manifest_hash`。本蓝本校验器已实测：仅加 `warmup_max_missing_slots=20` 后 Manifest 通过全部 v1 Schema/不变量，哈希迁移为 `manifest_hash = sha256:cf4c3fb245013381c5b363d734c254b63a81a2ab2a2be0b4c4d30a418a46fa7b`（仅中间态演示值；补齐 gate 快照后还会再变） | 本票 `validation_report.json` 实测（原始 `manifest_hash = sha256:5f3eb89d…` 在旧载荷下重算匹配）。禁止手改旧文件仍沿用旧哈希。见 §4.12 |
| C6 | **价格尺度：`P_common` 固定公共锚 vs #400 §5.1 `DELTA` as-of-t qfq** | 正式物化价格策略 = 冻结 `builtin_series` 中的 **`input_base_400_v1`**（`formula_set_hash` 已含）：164 个不含 `DELTA` 算子的因子用**固定公共锚 qfq** `P_qfq(u)=raw(u)·m(u)`（消除 PG 逐股异锚 `K_i`）；27 个 AST 精确含 `DELTA(` 的因子（编号 `1,2,6,7,8,17,25,35,38,39,41,44,45,61,85,87,92,98,104,125,131,136,138,142,156,157,180`，与 `SELF` 143/`FILTER` 149 零交集）在每个信号日 `t` 对该因子**整条价格序列所有价格叶子**用 as-of-t qfq `P_asof(u;t)=raw(u)·m(u)/m(t)` 完整求值 AST（`lag=0` 回到 raw，`VOLUME`/`AMOUNT` 不变）。**披露**：#413 主面板/#455/#456 的 IR 与 32 只候选名单是在全 191 固定公共锚 `P_common` 上算的（相对 as-of-t 月末反转残留 `1.5926%`）。正式 Store 注册该候选集前须在正式 `input_base_400_v1` 快照上**重跑同一冻结规则 `local_screen_abs_ir_v1`（不改阈值）**：若 32 只集合不变，沿用 `factor_set_id="local_screened_absir1p2_xi0p5"` 更新引用快照哈希；若集合变化，同 `factor_set_id`、`factor_set_version` 升 `"1.1.0"` 并在审批记录披露差异、经用户批准，绝不静默改名单 | #400 §5.1 为用户 HITL 拍板；#413 第 4 组精确公式 `Q_common(s)/m_common(t)` 自检 `lag0=raw_close`（误差 `2.22e-16`）。固定公共锚仅作研究对照轨标签，不冒充 #400 §5.1 |
| C7 | **仓库 `origin/main` 基线已前进（39/21、ADR 0039）** | 执行基线以实施分支切出时 `origin/main` 为准（本蓝本核对基线 `origin/main@a42eacf`）：`qstock-external-contract.json` 当前为 **39 CLI 命令 / 21 MCP 工具**（早期评论 35/14 是时点快照）；**保持该快照零改动**，另建 `docs/contracts/qstock-factor-contract.json`。ADR 从 **0040–0047** 起草；新增第七测试套件 `tests/factor` 并同步 `test_test_suites.py` 的 `SUITES` | 实地读取 `origin/main` 契约文件与 `docs/adr/`。避免误改现役外部契约或撞 ADR 编号 |
| C8 | **#450 实测推翻「默认接口直接给全多版本且不截断」假设 + 银行 `LD` 缺失留白** | ① 财报 staging 按公告日窄窗分段（默认 ≤4 年），每段硬断言 `len(rows) < 100`，超限二分细分；同 `(ts_code, end_date, report_type, f_ann_date)` 重复行按全字段 canonical SHA 确定性去重；`report_type='1'` 优先，显式版本探针结果写 `report_type_priority`；未观测多 `f_ann_date` 时 manifest 写 `version_observation_mode="single_f_ann_date_observed_only"` 与 `restatement_bias="possible_unobserved_in_place_revision"`；若观测到多版本则写 `version_observation_mode="multi_version_f_ann_date"`、`restatement_bias="multi_version_pit_filtered"`（枚举在全部派生 manifest 与 `input_data_version` 载荷一致），不宣称无重述偏差。② 银行 `LD` 保持 `total_ncl` 原值（NULL 不换 `total_liab`）→ `MLEV`/`BLEV` 为 NaN → 按 #401 §五非缺失小类重归一由 `DTOA` 承载该股 `Leverage` 并置掩码、`ld_total_ncl_null_share` 披露；未来改银行专用公式须升 `risk_model_version` | #450 Resolution §2/§5 实测 + #401 §五既定缺失规则直接适用，消除原「待决策」留白且不偷换科目。见 ADR 0044 |
| C9 | **AP 子项目演进 vs 固定 F1–F4、NaN 进桥与归因准入** | AP 为**上游优先长期维护子项目**（merge 不 force-push pin 过的 SHA、默认兼容、测试门禁）；首批 fork = **F1–F4 + E1（`ic_only` NaN 过滤）+ E2（公开批量 IC 入口）+ E3（可选行集行序对齐模式，默认关闭）**；外部桥与 worker **双端强制 `fill_nan(None)`**。`ic_only` 为 191 全量标配辅助，`preprocess_sensitivity` 白名单按 #406，`quantile_html` 分级；`PureExposures`/`PortfolioExposures` **准入白名单为空集 `[]`**，`metrics.json` **禁止且不预留** `auxiliary.exposure_attribution`（Schema 用 `false` 子模式拒绝该键）；AP `corr_matrix` 严禁作 `ξ` 输入 | #406 后序修订 #403、#454 实测 RankIC `0.3608`→`0.0438`、#453 手算对拍证伪归因源码公式。见 ADR 0045 |

**术语与统计硬纠偏（全局有效，任何模块/文档不得回退）**：
- `IR_report(d) = √252 · mean_s(f_{k,s}/d) / std_s(f_{k,s}/d)`，**根号只罩 `252`**（#396 §3.1 Form XObject 矢量坐标铁证：`433.49 < 435.93 < 437.30`）。「无根号 252」旧命题已推翻作废，禁止引用。`IR_std(d) = √(252/d)·mean/σ = IR_report/√d`，即 **`IR_report = √d · IR_std`**；固定同一 `d` 排序等价，跨周期比较必须用 `IR_std` 或标明尺度。`TStat = mean(IC)/(std(IC, ddof=1)/√T_obs)`（分母含 `√T`）。
- 所有截面 OLS 一律 `numpy.linalg.lstsq`（SVD，`rcond=None` 固定写入配置）；**严禁 `inv(X'X)`、`solve`、正规方程求逆与 `pinv(X'X)`**（#396 实测 `inv` 共线残差误差 `2.3782`、`solve` `0.7491`）。单测放共线哑变量 + 病态矩阵反例，生产源码 AST 静态扫描 `np.linalg.inv` / `np.linalg.solve` 调用为 0。
- 禁把含糊 `"T+2"` 用作字段名：主时钟用 **`execution_lag_open_bars = 1`**（信号 `t` 收盘 → `t+1` open 成交）与 **`holding_bars = 2`**（持有到 `open[t+3]`）。`price_col="open"` 配 `fac_shift in (0, None)` 一律拒绝。

---

## 1. 范围、非目标与总体架构

### 1.1 三层闭环与目标

按地图已拍板基线（Q1–Q5、R2-Q1–Q7）与后序拍板：

- **因子层（因子库）**：191 个日频价量因子经勘误终裁后形成统一版本化 `gtja191_v1` 因子定义库与可执行 AST 引擎；因子值落**仓库外本地不可变 Parquet 因子值快照库**（不建 PG 数十亿行因子大表）。
- **因子研究层**：报告主口径（行业正交残差 Pearson Alpha Model IC/T、单因子 Factor Return / `IR_report`（d=1..5）、Top-N 联合模型 IC、因子收益序列相关分布）为主裁决；独立稳健推断（NW HAC 双带宽、非重叠相位、BH-FDR）并列非硬门禁；自研现代辅助指标与 AP 隔离辅助层交叉核验；版本化 **Factor Set Manifest** 治理，`report191` 初始默认永不自动切换。
- **因子应用层**：选定清单 `J` 按 `d_main=2`、`T=250`（允许最多 `K_max=20` 缺失槽扫描）联合因子收益均值合成 `E(ε)`，经含成本罚函数的 HiGHS LP 与行业/风格约束生成「**阿尔法打分 `alpha_scores` → 排序候选名单 `ranked_candidates` → 目标权重 `target_weights` 与调仓清单 `rebalance_orders`**」三层产物，在 `tradable_sim`（实盘有效性唯一主验收口径）与 `report_sim`（报告近似对拍参照）下回测、评估绩效与容量。
- **默认 Universe / 基准**：Universe = **沪深 A 非 ST（排除北交所并披露）**，`universe_rule_version = "hs_a_non_st_bj_excl_pit_sw_v1"`；默认业绩与 LP 比较基准 = **中证500 `000905`**（`000300` 仅作风险模型 `BETA` 市场腿参数 `beta_market_index_code`；沪深300/中证1000 业绩对比仅作可选诊断读数）。
- **忠实度原则**：忠于报告方法论 + 本地样本外延展检验；**不承诺复刻报告 50.2% 超额**、不做过拟合调参；业绩指标（年化超额、IR、回撤、换手、持仓数偏离 52 只）**不设硬编码及格线**。

### 1.2 代码宿主、包边界与运行纪律（ADR 0040）

- **第四顶层包**：`src/qstock_factor` + console script `qstock-factor`（`qstock_factor.cli:main`）+ `pyproject.toml` 独立 `factor` optional-dependencies extra（含 numpy、scipy、polars、pyarrow、jsonschema 等运行时依赖，版本在 T1 锁定；**不进默认 MCP/CLI 安装**）。不进 `qstock-scheduler` 子命令树、不加 MCP 工具。
- **import 与运行隔离**：`qstock_factor` 不 import `qstock_cli` / `qstock_mcp`，产品代码不连接 PostgreSQL（不 import `psycopg2` / `qstock_core.runtime.db` / `qstock_core.read_model`），运行期**零上游证券请求、零 PG 连接、零 MCP 调用**。`qstock_cli` / `qstock_mcp` 不 import `qstock_factor`。
- **存储主权**：因子工件库根 `<store_root>` 在 git 工作区外（优先级 `--store-dir` > `QSTOCK_FACTOR_STORE_DIR` > `~/.local/share/qstock/factor_store/`）。**首版 PG 业务表零 DDL、零写入，`conclusions` 与 `collection_log` 零写入**。
- **外部数据获取侧与因子域的分界面**：所有需要访问上游或业务库 PG 的动作（baostock raw、Tushare `daily_basic`/`adj_factor`/`index_weight`/三表、`bond_china_yield`、`stock_zh_a_gbjg_em` 股本兜底、`query_zz500_stocks`、PG `index_daily`/`sw_industry_class`/行业字典只读导出、旧库 `qstock` raw 只读冻结）统一由**外部数据获取侧固定入口**（`src/qstock_cli/factor_staging_cli.py`，经 `python -m qstock_cli.factor_staging_cli` 调用；不新增 console script、不进 `qstock-scheduler` 树，因而不改 `qstock-external-contract.json`）采集并封成带 manifest + SHA256 的**不可变 Parquet 因子输入快照**。因子域只消费冻结快照，连「东财股本兜底」「baostock 500 成分兜底」都只吃快照内已采分片，绝不在线补抓。
- **派生输入归属**：`X_style`、`X_industry`（随运行确定性生成，也可落派生缓存快照）、FF3 `MKT/SMB/HML`、中证500 权重向量 `b` 由 `qstock_factor.risk` 从冻结原始输入快照纯函数预计算并物化为 `derived_inputs/` 不可变快照；外部取数侧不写模型公式。
- **外部契约**：`docs/contracts/qstock-external-contract.json` **零改动**；为 `qstock-factor` 建独立 `docs/contracts/qstock-factor-contract.json` 与 `scripts/qstock_factor_contract.py`（`capture`/`verify`）。`pyproject.toml` 在 T3 首次注册 `qstock-factor` script 时同步改 `test_console_scripts_and_package_data_follow_the_three_packages`（更名 four_packages 语义）断言 scripts 恰为 3 个入口，同时 `tests/infra/test_test_suites.py` 在 T1 将 `SUITES` 扩为含 `"factor"` 的 7 套件（`factor` 属禁墙钟套件且禁 import `qstock_cli`/`qstock_mcp`/PG 驱动）。
- **触发与因果防线**：首版仅用户手动触发（直接 CLI 或方法论 skill 手动调起），不接 `close` 自动批、不安装 launchd/cron。两条因果防线替代「历史禁写/盘中禁写」：① 信号日 `t` 只用 `t` 收盘已可得数据与已实现收益（`realized_end_trade_date <= t`）；② `apply --mode signal` 默认要求目标日 `t` 是输入快照交易日历上的最近已收盘交易日（按快照内交易日历与收盘完成标志/快照 `as_of_trade_date` 判定，**不查 PG**），盘中或未收盘请求拒绝（`exit 1`、`error_kind="signal_target_not_closed"`），历史日期须显式 `--start/--end` 回测或显式 `--as-of-date` 研究/as-of 参数。

### 1.3 非目标（Out of Scope）

1. 本地图内的正式产品代码进 main、PG DDL/回填/生产导入、`close` 接线与调度安装（全部属下游实施或另行授权的生产任务）。
2. 实盘下单对接、资金账户执行、融券/做空对冲组合构建（报告基准为 `w >= 0` 纯多头相对中证500；AP 多空分层只作研究诊断）。换股吸收合并现金/换股对价的精确建模（首版保守按摘牌残值核销规则并披露）。
3. 分钟级/日内高频 Alpha191 因子挖掘（库内 60m 建设属另一 Spec 线）、机器学习/非线性合成（LightGBM/NN/遗传规划挖新因子）与基本面/情绪 Alpha 因子扩展。
4. 改变默认 Universe（沪深 A 非 ST）或默认业绩基准（中证500）的地图基线。
5. 购买/开通 `report_rc` 正式权限、Tushare 因子库、盘前股本、BigQuant Pro；用东财滚动错位预测列或当前截面预期回填历史。
6. 首版接入 `exposure_attribution` / `PureExposures` / `PortfolioExposures` / `Exposures`、AP `DataBase`、`trace()`、`syn_price`、AP `multiOLS` 以外的 `neutralize` 方法、非线性/惩罚回归中性化。
7. 自动修改 `registry/approved_default.json`、自动按样本外结果重筛候选、自动 `prune` 清理已封板快照、自动解封 Holdout。
8. 把 `m_t` 未折算的 raw VWAP 混 qfq 价、把原式 `VWAP` 比值化改 AST 后仍称 `gtja191_v1`、给 190 因子子集取名 `report191`、在 Manifest 存 `sign`/`direction` 翻转字段。

---

## 2. 领域模型（AGENTS 任务流第 1 步）

### 2.1 与 `CONTEXT.md` 既有词严格对齐

| `CONTEXT.md` 既有词 | 在本体系中的精确指代与边界 |
|---|---|
| **原始事实** | 外部证券/披露/参考体系产生并由冻结输入快照保存的事实：raw OHLC/preclose、成交量（股）、成交额、上游 `isST`/`tradestatus`、复权因子/乘数来源序列、`sw_industry_class` 生效归属与 `sw_industry_meta` 字典、Tushare 三表披露值与 `f_ann_date`、中债收益率、`index_weight` 原始权重、指数 open/close 点位、股本与 `ipoDate`/`outDate`/`delist_date`。含上游发布口径字段，不冒充本地派生。 |
| **派生结果** | 由原始事实按确定规则本地计算的结果。含：**原始因子值**（规范 AST 直接输出值——「原始」是相对下游残差而言，**相对输入事实它是本地派生结果**）、`X_style`/`X_industry`/FF3/`b` 等派生输入、行业正交残差 `u_k` 与缩尾/z 残差、单因子斜率 `f_k` 与联合 `f^{(J)}`、收益均值 `μ̂f_k` 与合成预测 `E(ε)`/`α̂`、LP 目标权重 `w_target`、回测实际持仓股数 `q`/成交腿/净值 `NAV` 与权重序列。可重算性以输入完整、规则版本绑定和截面掩码确定成立为前提。 |
| **业务产物** | 研究报告（`report.md`/`metrics.json`/`series/*.parquet`/`html/`）、本地筛选候选集提案（经规则产出、待人审批）、门禁评估快照 JSON、三层应用业务表（打分、候选名单、目标权重与调仓清单）与回测报告/摘要。不可从证券上游直接重取，由不可变文件哈希与 `run_id` 定位。 |
| **系统记录** | 描述本地运行、配方寻址与控制状态的信息：Factor Set Manifest（兼具配方契约与审批记录属性，按 #405 归「配方与审批控制工件」，此处与 Run/快照 manifest 一并列清物理载体）、Run Manifest、快照 `manifest.json` 与 `receipt.json`、`materialization_key`、`input_data_version`、`manifest_hash`、`research_config_hash`、`strategy_params_hash`、`registry/approved_default.json`、`approval_audit.jsonl`、`holdout_ledger.jsonl`、`output_index.jsonl`。 |
| **统计前置 staging** | 正式因子/研究窗口起点之前只参与滚动窗口与递推预热、不产出该窗正式截面信号的业务输入段。Alpha 因子窗前段为 `2010-12-22`–`2012-01-03`（252 个前序交易日）；风险模型 RSTR 所需行情窗前段前移到 `2009-11-01`（仅风险模型窗口，不改 Alpha 窗）。直落本地 Parquet staging，不写生产业务表。 |
| **前复权读模型** | `stock_daily_qfq` 是以当前最新除权事实为锚、随事件重锚变化的**非 PIT 可变视图**。因子域**不在运行时直连它**；外部侧只读导出后也必须折成固定公共锚或按 `input_base_400_v1` 计算的 qfq 序列并记录锚水位与 `input_data_version`，严禁每股各自 `K_i` 异锚直接进截面 `DELTA`。 |
| **CLI 写库 / MCP 消费** | 适用于证券上游数据入 PG 与在线查询边界；因子域是该边界之外的独立本地派生域：数据获取侧写 PG/导出快照，因子域只写自有 Parquet 工件库、零 PG 写、零 MCP 工具，不让 MCP 承担因子保存真源。 |

### 2.2 四类对象成立所需的完整性条件

| 类别 | 具体产物 | 成立（可用/可引用）必须同时满足的完整性条件 | 条件不满足时的唯一行为 |
|---|---|---|---|
| 原始事实（输入快照） | 因子输入快照包（行情 raw/复权因子、行业、财报、市值、指数、权重、利率、成分/名单辅助分片） | ① 不可变目录已封板，`manifest.json` 列出每个文件的相对路径、行数、窗口与字节 SHA256 且加载全部复核相等；② `input_data_version` 重算匹配；③ 覆盖窗口与声明交易日历对账，缺日/缺口区间在 manifest 显式列出；④ 时间字段/公告日来源记录完整（如 `f_ann_date`），无 Holdout 越界混入未授权非 Holdout 快照 | 拒绝加载或标 `input_snapshot_not_ready`（`exit 1`）；严禁回查活库「补几行」或在线抓上游补齐 |
| 派生结果 | 原始因子值快照 `X_k` | ① 单一 `snapshot_id` 对应唯一 `materialization_key`（9 键完整重算匹配）；② 全部封板文件 SHA256 通过；③ 行按 `(trade_date, stock_code)` 唯一有序、因子列只含本快照 `factor_ids`；④ 含 `SELF` 的因子从 `2010-12-22` 锚（或 SHA 校验通过同锚检查点）按交易日顺序递推，A149 从 `filter_history_start` 顺序累计；⑤ 外源缺失为 `NaN` 非 0 | 不复用、不发布；`snapshot_integrity_mismatch` 或 `recursion_anchor_violation`；**禁止跨多个 `snapshot_id` 拼接列** |
| 派生结果 | `u_k` 正交残差与截面 `S_{k,t}` | 在截面日 `t`：① 输入来自单一因子快照同一 `input_data_version`；② `U_t` Universe 与行业 `X_industry` 0/1 完备；③ 单因子截面样本 `|S_{k,t}(d)| >= min_cross_section_n`（默认 250）；④ 截面投影矩阵 `X_industry` 用 SVD `lstsq` 且残差非退化（`zresid` 模式 `std_cs(u) >= 1e-12`） | 该 `(t, k, d)` 输出 `NaN` / `f_k=null`，`skip_reason` 记具体码（`insufficient_cross_section` 等），不放宽、不填 0 |
| 派生结果 | 联合 `f^{(J)}_s`、`μ̂f` 与 `E(ε)`/`α̂` | 对暴露槽 `s` 的联合 `f^{(J)}_s`：共同截面 `S_{s,J}`（J 全部因子/残差非 NaN、收益 `R` 非 NaN 子集内重投影）满足 `n_joint_obs >= min_cross_section_n` **且** `joint_residual_df = n_joint_obs - rank_z - m_j >= min_joint_residual_df`（默认 100）。对信号日 `t0` 的 `E(ε)`：从右端槽向前最多扫 `T+K_max` 槽收满 `T=250` 个非 NaN `f^{(J)}`（`warmup_status="ready"`），且 `t0` 当期共同截面股票数 `>= min_cross_section_n`；个股 `i` 的 `E(ε)_i` 仅在 `i` 属于 `t0` 当期共同截面（J 个 `u_{k,i,t0}` 全非 NaN）时计算 | 单日联合 `f` 不足则该槽 `f^{(J)}=NaN` 计入缺失槽；`t0` 信号不可用则输出 `E(ε)` 全不可用/`NaN` 并标 `warmup_incomplete`（或当期截面不足），**禁半窗均值、禁缩 T、禁剔除未熟因子重估、禁个股缺失因子权重重归一** |
| 派生结果 | LP 目标权重 `w_target` | 信号 `E(ε)` 可用、基准 `b` 为 L1–L3（或 `--mode backtest` 按规则走 L4 保持原仓、signal 模式 L4 fail closed）、`X_style` 物化索引与 SHA 核验通过；HiGHS 返回 `status=0` 且解后预算/非负/交易锁 bounds 违约 `<1e-9`（`optimal` 时行业 38 行/风格 9 行带违约 `<1e-9`；`optimal_relaxed` 时松弛量如实落 `constraint_relaxations`）。解后**只核验不修改** | 对应保持原仓状态（`solver_error_hold_prev` / `hard_infeasible_hold_prev` 等），`skip_reason` 非空，零新成交调仓 |
| 业务产物 | 研究报告（`report.md` + `metrics.json` v2 + Parquet） | 全部文件先写同文件系统 `.tmp-<run_id>/`；`metrics.json` 通过 v2 Schema 与跨字段检查、JSON 无 NaN/Infinity；`provenance_and_audit.recompute_check.passed == true`（独立重算容差 `1e-10`）；`holdout` 块由账本纯函数重算一致；`universe_disclosure` 与固定「Universe 与幸存者偏差披露」页脚齐全 | `recompute_check.passed=false` → **不原子 rename 发布**，CLI `exit 1`（研究层返回非零，报告不得作 `gate_metrics_snapshot_ref` 证据） |
| 业务产物 | 三层应用产物与回测目录（`applications/<run_id>/`） | 原子发布条件：`recompute_check.passed == true`（净值/持仓/成交独立重算 `<1e-10`、抽样账本残差 `<1e-8` 元、`optimal` 期约束违约 `<1e-9`、manifest 文件 SHA 与 Run Manifest 一致）。注意 **`main_acceptance_passed` 不是普通发布门禁**：未传 `--require-main-acceptance` 且 `recompute_check` 通过时，即使 `main_acceptance_passed=false`（如对照臂）也正常发布并 `exit 0` | `recompute_check` 失败恒不 rename 发布 `exit 1`。`main_acceptance_passed=false` 时：未传 `--require-main-acceptance` → 正常 rename 发布并 `exit 0`（对照预期）；传了 `--require-main-acceptance` → 因工件已通过完整性校验可先正常 rename 落盘供审计，但 CLI 最终输出错误 JSON（`status="error"`, `error_kind="main_acceptance_not_met"`，附 `run_id`/`artifact_dir`）并 **`exit 1`**，runbook 以 exit 0 为准 |
| 系统记录 | Factor Set Manifest、注册表与 `approved_default.json` | 通过 Draft 2020-12 Schema（`additionalProperties:false`）+ 全部跨字段不变量；`manifest_hash` 与 `research_config_hash` 重算相等；无禁用 `sign` 键；写入经临时文件 + 原子替换与审计日志追加；`approved_default.json` 在排他文件锁内二次门禁后原子替换 | fail fast 不写目标文件、不改旧指针；哈希不一致或 Schema 不过拒绝加载 |
| 系统记录 | `holdout_ledger.jsonl` 与状态推导 | 文件只增不改、`event_seq` 从 1 连续、`fsync`、单写者排他锁；`unseal_completed` 与授权哈希一致；状态由纯函数对全部 overlap 事件及 `output_index.jsonl` 对账实时推导 | 账本行损坏/序号断档/手工改状态字符串 → 拒绝运行；`broken` 时常规报告与回测禁出 Holdout 指标 |

---

