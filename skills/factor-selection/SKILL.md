---
name: factor-selection
description: 因子筛选与 CNE5/LP 组合验证方法论 skill（GTJA191 191 因子、local_screen_abs_ir_v1 候选、qstock-factor materialize/research/apply 批引擎）。仅用户显式请求做因子筛选、因子研究解读、CNE5/LP 信号或 tradable_sim/report_sim 回测验收时手动触发；按固定五步（inspect 只读核查 → 显式参数 → qstock-factor 子进程 → recompute_check 与主验收核对 → 报告解读与强制披露）执行，不自动改默认指针、不自动审批、不自动签发 Holdout 解封、不直连数据库、不写 conclusions。
---

# factor-selection（因子筛选与组合验证方法论）

本 skill 属于**方法论 skill**（与 `sepa` 同层），不是工具函数 skill，也不是编排 skill。

- **与既有 skill 的关系**：本 skill **不修改、不替代** `daily-review`（每日收盘复盘编排 skill）、`sepa`（个股趋势/基本面方法论 skill）、`limit-up-analysis`（涨停/连板编排 skill）与 `indicator-tools`（序列指标工具 skill）。它与上述四者不串联自动管道，不消费 `query_daily_qfq`，也不向任何 MCP 写工具落库。
- **触发边界**：**仅用户手动触发**（用户明确要求筛选因子、解读 `qstock-factor` 研究/回测结果、生成 LP 信号或跑回测验收时）。不挂定时任务、不自动接入 `daily-review`、不在会话中未经用户请求主动运行物化/回测/解封。
- **四个绝不**：
  1. 绝不自动修改 `approved_default.json`、绝不代替人类执行 `transition_approval` 或 `set_approved_default`（HITL 审批只能由人类按 `docs/factor-cli.md` 显式执行）；
  2. 绝不自动运行 `scripts/qstock_holdout_admin.py grant` 签发 `unseal_id`，绝不把 `--unseal-id` 当普通参数透传绕过 Holdout 封存（`holdout_sealed` 即停止）；
  3. 绝不删除快照、`runs/`、Holdout 账本（`ledgers/holdout_ledger.jsonl`）或审批审计日志（`registry/approval_audit.jsonl`），也不通过删快照重跑“洗白”失败或破封；
  4. 绝不直连 PostgreSQL、绝不发 HTTP/网络请求抓上游、绝不调用 MCP 补数、绝不在主进程 import `alphapurify`，绝不重写因子公式、RankIC、IC 或 LP 求解器（计算全部由固定 `qstock-factor` CLI 引擎完成）。
- **产物与落库边界**：本 skill 只读 `qstock-factor` 落盘的报告/Manifest/`summary.json` 并生成对话内解读与 Markdown 解读稿；**不写** `conclusions` 表、**不写** `collection_log` 表（不调用 `save_conclusion` / `record_collection` 等 MCP 写工具）。
- **诚实边界**：当前仓库代码与 CLI 契约（四子命令）已交付，但生产 staging 采集（#473–#475）、生产物化与正式 17 情景回测（#477/#478）与官方文号核验（#460/#461）尚未完成验收；本 skill 的解读与示例**不得声称生产数据或正式主验收已执行**。印花税与限价官方文号核验标志在代码中仍为 `False`。

## 前置条件与安装指针

- 主环境需安装 `factor` extra（`.venv/bin/python -m pip install -e ".[factor]"`），并可把 `.venv/bin` 放入 `PATH` 使 `qstock-factor` 直接可调用；AP `ic_only` / `quantile_html` 辅助桥使用独立隔离 venv（`scripts/setup_factor_research_env.py`，默认 `~/.venvs/qstock-factor-research`），严禁把 AlphaPurify 装进主 `.venv`。
- 外部数据 staging、PG 只读导出与输入快照封板一律先读 D0 手册 `docs/factor-input-staging-cli.md`（`python -m qstock_cli.factor_staging_cli` 四个子命令；baostock 租约遵循 ADR 0019：无锁先询问用户、确认后 acquire、无租约返回 `baostock_locked`、持有实例显式 release，日预算 45,000 警告 / 50,000 停止）。
- 完整 CLI 与审批/Holdout/清理手册见仓库 **`docs/factor-cli.md`**；参数名与退出码唯一真源为 **`docs/contracts/qstock-factor-contract.json`**。

## 固定五步流程（Spec #459 §6.4，不可跳步）

严格按以下顺序执行；任何一步失败即按该步停止规则终止并如实汇报，禁止跳步或隐式改参重跑。

### 步骤 1：只读 `inspect` 核查快照、清单、审批与 Holdout 状态

先用纯只读 `qstock-factor inspect`（或薄包装 `factor_task.py --subcommand inspect`）确认存储根状态；`inspect` 零写、不建目录、不加排他写锁。

```bash
qstock-factor inspect --store-dir /path/to/factor_store
qstock-factor inspect --store-dir /path/to/factor_store --snapshot-id <snapshot_id>
```

记录并在后续报告中引用：`approved_default`（当前默认指针指向的 `factor_set_id`/`factor_set_version`/`factor_set_manifest_hash`）、`factor_sets` 中目标清单的 `approval_status`（`draft`/`candidate`/`approved_default`）、`factor_snapshots` 封板状态与 `date_start`/`date_end`、`holdout.holdout_state`（`sealed`/`unsealed_once`/`broken`）、`references` 引用计数与 `warning_notes`（本地文件账本只防并发/误改，不防有磁盘权限者恶意篡改）。

### 步骤 2：确定显式参数（候选集必须显式声明非默认）

- **候选集 / 非默认清单**：必须显式传 `--factor-set-manifest <候选或指定清单路径>`，并在输出首屏大字声明**非默认清单 / `approval_status_snapshot != approved_default`**。禁止隐式依赖全局默认指针去跑候选集，禁止为了让候选“看起来像默认”去改 `approved_default.json`。
- **只有用户明确要求使用当前默认清单**时，才允许省略 `--factor-set-manifest`；此时必须在解读中写明 `inspect` 查到的 `approved_default` 的 `factor_set_id@factor_set_version` 与 `manifest_hash`，并注明引用的是 `approval_status_snapshot`。若经 `factor_task.py` 调用，须显式加包装层开关 `--allow-approved-default` 才会放行。
- **其余路径与窗口显式化**：显式传 `--store-dir`、`--input-snapshot`、`--factor-snapshot`（`materialize` 只需输入快照与清单）、`--benchmark-weights`（`apply` 时）、`--start`/`--end`（`apply --mode backtest` 必填，且默认非解封运行窗口不得与 Holdout `2022-01-04` 起区间相交）；`apply --mode signal` 用 `--as-of-date`（禁用 `--start`/`--end`）。
- **参数一致性锁**：研究锁键（5 个 `research_lock_keys`）或 `--residual-scale-mode` 与清单不一致会触发 `research_config_mismatch`（exit 2）或 `invalid_arguments`，不得通过覆盖参数硬闯。

### 步骤 3：调用 `qstock-factor` CLI，原样收集 JSON 与 exit code

可直接调用 `qstock-factor <sub>`，或使用薄包装脚本 `scripts/factor_task.py`（纯 stdlib：只做参数校验、子进程超时整组终止与 JSON/路径透传，不做公式/IC/LP 计算）：

```bash
# 直接调用（stdout 恰好一行 JSON，日志在 stderr）
qstock-factor research --store-dir /path/to/store --input-snapshot /path/to/input_snap \
  --factor-snapshot /path/to/fs_snap --factor-set-manifest /path/to/candidate.json \
  --start 2012-01-04 --end 2017-04-28

# 经薄包装调用（-- 之后为 qstock-factor 原生参数；-- 之前的 --subcommand/--timeout-seconds 等为包装层参数）
python skills/factor-selection/scripts/factor_task.py \
  --subcommand research --qstock-factor .venv/bin/qstock-factor --timeout-seconds 3600 \
  -- --store-dir /path/to/store --input-snapshot /path/to/input_snap \
  --factor-snapshot /path/to/fs_snap --factor-set-manifest /path/to/candidate.json \
  --start 2012-01-04 --end 2017-04-28
```

- 子进程超时设置合理上限（默认 3600s），**只解析 stdout 单行 JSON 与 exit code，绝不解析 stderr 文本猜运行结果**。
- **exit code 纪律**：
  - `exit 0`：进入步骤 4；
  - `exit 1` 或 `exit 2`：**立即停止推进**，如实报告 `error_kind`、`message`（包装层 `details` 中的 `acceptance_block_reasons` 等也一并展示）。特别是 `holdout_sealed`、`recompute_check_failed`、`style_snapshot_not_materialized`、`main_acceptance_not_met`、`manifest_hash_mismatch`、`holdout_already_unsealed`、`holdout_ledger_broken`、`invalid_arguments`：绝不改参数绕过 Holdout 门禁、绝不删除快照或账本后重跑、绝不伪造指标或把失败写成通过；
  - 薄包装层额外退出码：包装参数拒绝 = `2`（`child_invoked=false`，子进程未启动）、子进程超时整组 kill = `124`、子进程 exit 0 但 `recompute_check` 未过 = `3`；子进程本身 exit 1/2 时包装层原样以 1/2 退出。

### 步骤 4：核对 `recompute_check`、`main_acceptance_passed` 与严重告警

- **独立重算校验（硬前置）**：研究与应用发布前均须通过独立重算（绝对容差 `<1e-10`）。核对 stdout 的 `recompute_check_passed == true`（或落盘 `metrics.json`/`summary.json` 的 `recompute_check.passed == true`）；若为 `false` 或缺失，本次报告判无效，拒绝作为 `gate_metrics_snapshot_ref` 证据或验收结论。
- **主验收与阻断原因**：读取 `summary.json`（或 stdout 透传）的 `main_acceptance_passed` 与 `acceptance_block_reasons`。`main_acceptance_passed == false` 时**逐条列出** `acceptance_block_reasons` 代码与含义：`recompute_check_failed`（独立重算未过）、`simulation_mode_not_tradable_sim`、`universe_missing_delisted_inputs`（含未并入退市或 `preclose_missing_count>0` 或退市输入不全）、`limit_detection_degraded`、`benchmark_constraints_unavailable_period`、`factor_set_not_approved_default`（非默认审批或 `factor_set_id != "report191"`/因子数 != 191）、`external_input_not_ready`、`non_default_strategy_params`、`comparison_arm_true`、`holdout_unseal_invalid_or_broken`。只有 7 组严格条件全满足且未加非默认参数、非对照臂的 `tradable_sim` `report191` 主臂才可能为 `true`（印花税/限价官方文号核验布尔**不**加进主验收硬门禁，但首屏须披露未核验状态）。
- **store 根合规**：`--store-dir`（或 `QSTOCK_FACTOR_STORE_DIR`）不得位于 git 工作树内（`store_root_invalid`，exit 1），默认位置为 `$HOME/.local/share/qstock/factor_store`。
- **严重告警（`severe_warnings` 非空首屏展示）**：
  - `signal_available_ratio_low`：信号可用率 `< 0.95`；
  - `signal_unavailable_streak_gt_20`：连续信号不可用天数 `> 20`；
  - `optimal_relaxed_ratio_gt_0_10`：`optimal_relaxed` 占调仓日比例 `> 0.10`；
  - `industry_band_excess_gt_0_10`：最大行业带超限 `> 0.10`；
  - `style_band_excess_gt_0_20`：最大风格带超限 `> 0.20`。
- 同时核对落盘 `manifest.json` / `receipt.json` 的文件 SHA256 清单与原子发布目录（不得把 `reports/.tmp-*` 临时目录当正式发布物）。

### 步骤 5：按模板读落盘报告做方法层解读（含全部强制披露）

读取落盘的 `report.md` / `metrics.json`（研究）或 `summary.json` / `report.md`（应用），按本 skill 的 **`templates/report_outline.md`** 结构与第 6 章对应口径输出解读，**不得省略以下强制小节标题与披露要素**（模板含完整 5 行口径分层表与两套动态幸存者句全文）：

- 强制小节标题（与引擎 `report.md` 对齐）：
  1. `## 头部披露块`（含 `factor_set_id`/`factor_set_version`/`factor_set_manifest_hash`（即清单 `manifest_hash`）/`formula_version`/`formula_set_hash`/`risk_model_version`/`input_data_version`/`research_config_hash`/`approval_status` 快照；非默认清单或 `local_screened` 首屏大字标非默认候选；代理与全截面裁剪清单、银行 `LD` DTOA 承载、价格口径与 `execution_lag_open_bars=1`/`holding_bars=2`、非 PIT 局限、Holdout 状态、「非投资建议」声明）；
  2. `## 报告对齐主口径`（单因子 Factor Return/IR `d=1..5` 含 `IR_report` 与 `IR_std`、表 7/8 对拍与「同方法论对拍，不承诺复刻」、Alpha Model IC 主 `d_main=2` 与 `d=1` 对拍、`report_insample_topn` 与 `rolling_topn` 分列、两两相关分布）；
  3. `## 独立稳健推断并列`（HAC NW 双带宽 t/p、全相位非重叠 t、BH 双族 q；主复现与排序用报告对齐值，稳健推断并列参考不作单一硬门禁）；
  4. `## 口径分层表（#406 五层）`（5 行口径分层表全文见下；`ap_consistency_status` 与 `discrepancy_reason != "none"` 逐条解释；`preprocess_sensitivity` 披露 `mad` 未乘 `1.4826`；`quantile_html` 带 `research_diagnostic_only_not_lp_nav` 水印，即诊断分层不是 LP 净值）；
  5. `## 分年度结果`（`by_sample_split` 中 `dev_repro`=`2012-01-04`–`2017-04-28` 为筛选/对拍固定窗，`selection`=`2017-05-02`–`2021-12-31` 仅作验证展示不反向调参；非 Holdout 年份分年表，解封报告 Holdout 年单列标 `unsealed_once`）；
  6. `## Universe 与幸存者偏差披露`（Universe 规则 `hs_a_non_st_bj_excl_pit_sw_v1`、排除 ST/BJ/上市未满期等口径按实际落盘、两套 `universe_includes_delisted` 动态幸存者文案二选一原样引用、工件索引相对路径/行数/SHA256、独立重算校验结论）。
- **应用模式额外纪律**：`tradable_sim`（可交易主验收模式）与 `report_sim`（报告对齐参照模式，`bound_tc` 时 `lambda_opt=TC`，两腿罚系数按 `TC/3`、`2TC/3`）**严格分开表述**，绝不拿 `report_sim` 净值充当可交易主验收；附 `forced_hold_ratio`（被迫持有/锁定比例与最长连续锁定）与主动换手说明（`turnover_oneway` 与年化 `turnover_oneway_ann`、买卖两腿合计口径区分）。
- **`approved_default` 对照**：如果本次运行的清单 `approval_status_snapshot != "approved_default"` 或来自 `--run-selection-rule local_screen_abs_ir_v1`，解读开头必须明确写「非默认候选清单（draft/candidate，未替换默认指针）」。

#### 口径分层表（#406 五层，与 `report.py` 逐字一致）

## 口径分层表（#406 五层）

| 层级 | 口径 | 截面处理与说明 | 主/辅定位 | 结论纪律 |
|---|---|---|---|---|
| ① 报告主裁决 | 自研行业正交 Pearson / f_k / IR_report（39 列 X_industry 无截距投影） | 行业正交残差未在 Step1 二次风格正交；IR_report=√d·IR_std | 主裁决唯一来源 | 不以辅助指标翻案 |
| ② 自研对照 | RankIC/RankICIR、平均秩自相关、raw_resid（report_literal_raw_resid）、R_cc close 对照 | 同为自研公式复算 | 自研口径对照 | 解释口径差异，不替代主裁决 |
| ③ AP ic_only | AlphaPurify ic_only（open, fac_shift=1）隔离子进程 IC 辅助 | 与自研 RankIC 在共同非 NaN 标签日比对 | 外部实现对照 | 超时/不可用降级，不阻塞主报告 |
| ④ AP preprocess_sensitivity | 白名单预处理敏感性（mean_std/iqr/mad/zscore/robust_zscore/rank）与受限 multiOLS | mad 未乘 1.4826；multiOLS 需 X_style 已物化 | 辅助敏感性 | 缺 X_style 输出 null + skipped_reason |
| ⑤ AP quantile_html | AP 完整 run() 分层 HTML（4 子 sheet）与收益统计 | cost_assumptions 显式声明；research_diagnostic_only_not_lp_nav | 辅助诊断 | 不是 LP 净值，不作主验收 |

#### 代理与全截面裁剪清单、银行 LD 承载与价格/非 PIT 硬披露

以下条目在每次解读中必须出现（数值与状态按本次落盘 `metrics.json`/`summary.json` 核对）：

1. **代理与全截面裁剪清单（分析师 3 小类缺失权重，CNE5 双层风格）**：
   - 默认 `CNE5-avail`（`cne5_avail_report14_v1`）9 列风格（LP 主验收绑定此预设）与 `CNE5-full`（`cne5_full_official_v1`）10 列（加 `NLSIZE`）均为**自研风格集，非 MSCI 授权/官方复刻**；行业分类用申万 39 行业（Step1 矩阵为 `X_industry_39` 39 列行业正交，**不是风格正交**），与 MSCI Barra 行业口径存在差异。
   - **分析师 3 小类两预设全截面统一裁剪**（首版不计算、不填常数、不进合成，未来接 PIT 一致预期源解锁须升 `risk_model_version`）：
     - `EPIBS`：官方 Earnings_Yield 权重 `0.68`（目标态原式 `est_eps / P`）——`EPIBS` 0.68 omitted；当前生效 `Earnings_Yield = ETOP 0.34375 + CETOP 0.65625`（两权重归一化后），缺失官方 0.68 权重前瞻预期维度；
     - `EGIB`（官方 `EGIBS`，权重 0.18）与 `EGIB_S`（权重 0.11）：Growth 预期维度合计 `0.29` omitted（目标文字定义「未来 3 年一致预期净利润增长率」）——当前生效 `Growth = SGRO 0.47/0.71 + EGRO 0.24/0.71`（两权重归一化后）。
   - 平台惯例/代理参数披露（标为平台惯例/代理而非 MSCI Handbook 原文，残余暴露见待验证清单）：`3σ` 缩尾（winsorize mean±3σ）、市值 `√ME` 权重（如适用处）、`CETOP`/`CMRA` 代理定义；LP 内 9 风格暴露 `X_style` 与 Step1 39 行业正交 `X_industry` 不可混称。
2. **银行 `LD` 缺失与 `DTOA` 承载披露**：银行 `LD` 保持上游 `total_ncl` 原值（`total_ncl` 上游 NULL 未填非流动负债，**NULL 绝不替换为 `total_liab`**）→ 银行股 `MLEV`（`LD`/市值口径）与 `BLEV`（`BE<=0` 或 `LD` 缺失）为 NaN → 按 #401 非缺失小类重归一规则，银行股 `Leverage` 在 v1 **主要由 `DTOA`（`total_liab/total_assets`）承载**并置掩码，须披露 `ld_total_ncl_null_share`；未来若改银行专用公式须升 `risk_model_version`。非银 `Leverage = MLEV 0.38 + DTOA 0.35 + BLEV 0.27`。
3. **价格口径与滞后/持有期（明确写 1 与 2，不只写 T+2）**：主口径收益为 `next_open_to_next_open`（信号日收盘算因子 → 下一交易日开盘执行），**`execution_lag_open_bars=1`**、主 **`holding_bars=2`**（主 `d_main=2`，同时报告 `d=1` 对拍与单因子 `d=1..5`）；因子收益回看窗 `factor_return_lookback_T=250`、预热最大缺失槽位 `warmup_max_missing_slots=20`、`min_cross_section_n=250`、`min_joint_residual_df=100`、残差尺度模式与 `winsorize_mean_3sd`、调仓相位锚 `rebalance_phase_anchor_date`（递推语境写 `recursion.anchor_date`）按报告头部原样引用。含 VWAP 公式严禁 raw VWAP 混 qfq 价；`DELTA` 绝对价差因子用 as-of-t qfq 视图并披露 27 DELTA as-of-t 口径；应用回测另披露成交价规则（开盘参考价±滑点后钳制在涨跌停价内）与 `slippage_buy`/`slippage_sell`/佣金/印花税参数。
4. **非 PIT 局限（逐项披露，不宣称双时态无偏）**：
   - 申万行业为当前分类回填的历史 vintage（非双时态 PIT 行业归属历史）；
   - 非 PIT qfq 锚水位（前复权锚与水位随除权事件变化）与价格尺度政策、`is_st` 名称 LOCF 近似占比；
   - 财报重述观测状态：按 staging manifest 原样披露 `version_observation_mode`（`single_f_ann_date_observed_only` 或 `multi_version_f_ann_date`）与 `restatement_bias`（`possible_unobserved_in_place_revision` 或 `multi_version_pit_filtered`），未观测多 `f_ann_date` 时**不得宣称无重述偏差**；Tushare 财报 staging 按公告日窄窗（默认 ≤4 年）分段且每段行数 `<100` 二分去重、`report_type='1'` 优先的边界一并说明；
   - 若跑在 `P_common` 研究对照轨（非 `input_base_400_v1` 正式物化口径），首屏大字标明非正式物化口径。

#### Universe 与幸存者偏差披露（动态两套文案，按 `universe_includes_delisted` 二选一原样引用）

Universe 规则版本默认 `hs_a_non_st_bj_excl_pit_sw_v1`（A 股非 ST、剔除北交所与上市未满窗口期标的、按 39 行业过滤有效截面等以 `universe_disclosure` 落盘字段为准），须列出实际排除条数/比例与 `universe_includes_delisted` 实测布尔（由输入快照实测成分判定，不只抄目标声明；若与清单目标声明不符，头部加警告）。

- **当 `universe_includes_delisted == false`**（未并入退市股）：必须原样引用以下固定三句，并附中证500 点位说明：

「剔除已退市股使纯多头反转类结论偏乐观（2012–2015 截面缺失约 7%–9.2%）」。
「当前存活 Universe 近似回测」：对短周期反转/超跌多头 Top-N 的超额收益、IC/IR 与回撤指标方向性偏乐观，对动量类多空 `Top−Bottom` 价差方向偏压缩。
本结果**不得表述为无幸存者偏差的全 A 历史检验**。

（中证500 `000905` 点位序列本身无缺口，但基准成分/权重代理与滞后漂移局限另行披露。）

- **当 `universe_includes_delisted == true`**（已并入退市 staging）：必须按以下模板原样输出（把 `<delisted_staging_ref.sha256>` 替换为 `universe_disclosure.delisted_staging_ref.sha256` 实际值，若为 null 原样写 `null（未提供 SHA）`；若 `delisted_missing_ratio_by_year` 有非零值，追加一行「残余最大年度缺失率：`<year>` 年 `<ratio>`（明细见 `universe_disclosure.delisted_missing_ratio_by_year`）。」，比例用百分数保留 4 位小数格式 `r:.4%`）：

「本结果已并入退市 staging 快照 `<delisted_staging_ref.sha256>` 覆盖的在市历史退市股；按当前可核对名单估计的残余年度缺失比例与缺失 stock-days 见 `universe_disclosure`。本结果在 Universe 层面较纯存活样本更接近历史在市 A 股池，但仍非严格双时态 PIT（行业 vintage、非 PIT qfq 锚、外部财务重述与摘牌残值假设限制见下），不得表述为完全无偏的 PIT 全 A 历史检验。」

无论哪一套，基准成分/权重代理（中证500 `b` 代理与滞后漂移）与 `000905` 点位序列说明均须披露；`tradable_sim` 主验收条件之一为 `universe_includes_delisted=true` 且退市输入完整、`preclose_missing_count=0`，否则 `acceptance_block_reasons` 含 `universe_missing_delisted_inputs`。

#### Holdout 状态与不可逆警示

- 按账本推导结果写明 `holdout_state`（`sealed` / `unsealed_once` / `broken`）与 `holdout_metrics_included`（`false` 时为封存占位，`metrics_included=false`）：
  - `sealed`：默认封存，`research`/`apply` 加载层硬截断 `< 2022-01-04` 并落 `input_max_date_loaded < 2022-01-04`；请求窗口与 `2022-01-04` 起 Holdout 相交即 `holdout_sealed`（exit 1），skill **不得**尝试自行解封；
  - `unsealed_once`：一次性 `unseal_id` 已合法消费，须引用 `grant` 审批人、`issue_ref`、窗口与 `run_id` 血缘，并写明该一次性机会已消费、不可复用重跑同一授权；
  - `broken`：加粗警示「**Holdout 已破封，不再构成未触碰样本外证据**」，后续任何报告均不得把 2022-01-04 起样本称作未触碰样本外。
- 解封产物带 `contains_holdout_metrics=true` 并登记在 `output_index.jsonl`；**严禁删除或截断 `ledgers/holdout_ledger.jsonl` 来恢复封存状态**。

## 与 `factor_task.py` 薄包装配合的边界

- 脚本位置：`skills/factor-selection/scripts/factor_task.py`；离线测试：`skills/factor-selection/tests/`（fake `qstock-factor` 验证 exit 0/1/2、超时 killpg、参数显式护栏、静态无 `psycopg2`/HTTP/公式函数）。
- 包装层只校验旗标是否属于 `docs/contracts/qstock-factor-contract.json` 对应子命令、`required` 与 `choices`、跨参数互斥，以及显式 `--factor-set-manifest`（或显式 `--allow-approved-default`）与 Holdout `--unseal-id` 双确认（`--allow-holdout-unseal`）护栏。
- 包装层**绝不**调用 `qstock_holdout_admin.py grant`、**绝不**调用 `registry.transition_approval` / `set_approved_default`、**绝不**删除任何目录或快照。HITL 审批与 Holdout 管理只能由人类按 `docs/factor-cli.md` 操作。

---

**非投资建议**：本 skill 输出的一切因子筛选、IC/IR、分层诊断、LP 权重、回测净值与归因结果均为方法论研究与模型对拍结果，不构成任何证券投资建议、收益承诺或买卖要约；模型存在行业分类 vintage、非 PIT 财务重述观测、qfq 锚水位、分析师预期小类裁剪、涨跌停/停牌撮合近似与交易成本假设等局限。
