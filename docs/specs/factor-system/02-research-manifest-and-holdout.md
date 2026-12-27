# 主 Spec 蓝本（全文附件）02：因子研究层、Factor Set Manifest 与 Holdout 契约

## 4. 因子研究层契约

### 4.1 能力归属、AP 子项目与隔离批处理桥（ADR 0045）

| 能力 | 归属 | 约束 |
|---|---|---|
| 规范 AST 因子原值、`SELF`/`FILTER` | **自研**（`qstock_factor.domain`） | `gtja191_v1` / `ops_v1`；不进 AP |
| Step1 行业 39 列正交残差 `u_k`（及 zresid/raw 尺度）、单因子 Step2 `f_k`、联合 `f^{(J)}` | **自研** | `numpy.linalg.lstsq`（SVD），禁 `inv`/`solve`；AP `multiOLS` 只准用于 `preprocess_sensitivity` 辅助对照 |
| `IR_report`/`IR_std`/年化 Factor Return、Alpha Model Pearson IC/T/胜率、NW HAC/非重叠/BH-FDR、Top-N、`f_k` 相关矩阵与 `local_screen` 筛选 | **自研** | 报告主裁决唯一来源；AP `corr_matrix` 禁作 `ξ` 输入 |
| 自研 RankIC/RankICIR/自相关/行业 IC 描述表 | **自研** | 精确 average-rank 基准，与 AP `ic_only` 并列对照 |
| 原始收益 `ic_only`（191 全量标配辅助） | **AP（隔离桥）** | 走桥调公开批量 IC 入口（E2），`AnalysisConfig` 锁 `max_workers=1, agg_freq=None, group_by=None, rank_ic=True`；`rank_ic=True` 时是 Spearman RankIC，字段前缀如实写 `ap_rank_ic_*` |
| 白名单预处理敏感性 `preprocess_sensitivity`（含受限 `multiOLS` wrapper） | **AP 白名单 + 主仓 wrapper** | 标 `auxiliary: true`；白名单见 §4.8；其余 AP 方法禁用 |
| 候选子集（或显式 `--all-factors` 分批全量）分位分层与 Plotly 4 子 sheet HTML `quantile_html` | **AP（隔离桥）** | 只作 `research_diagnostic_only_not_lp_nav`；永不作策略净值或基准超额，默认不对 191 全集无预算地直接 `run()` |
| LP、HiGHS 优化、`E(ε)` 合成、`report_sim` / `tradable_sim`、容量/主验收 | **自研** | AP 分位回测在这些场景一律禁入 |

**隔离环境与 pin**：
- venv 默认 `~/.venvs/qstock-factor-research`（仓库外，可配置；Python `3.11`，实测 `3.11.15`），**绝不安装进 `q_stock_skills/.venv`**；隔离 venv **不装 PG 驱动、不持 PG DSN、不连数据库**。
- `requirements/factor-research.lock`：原样采用 #399 实测全绿组合（提交为仓库锁定文件，注明来源 #399 commit `541a465`，**不重新 `uv.lock` 求解**）：`polars==1.35.2, pandas==2.2.3, numpy==1.26.4, scipy==1.14.1, pyarrow==17.0.0, plotly==5.24.1, scikit-learn==1.5.2, joblib==1.4.2, duckdb==1.1.3, tqdm==4.67.1, python-dateutil==2.9.0.post0` 等（完整逐行以 #399 `files/research-399/requirements-lock-pl1.35.txt` 为准复制）。禁止 bare `pip install alphapurify`（PyPI 1.0.6 未打补丁）。
- AP 源码安装：独立 fork 仓（建议 `https://github.com/daanZao/AlphaPurify.git`），用 `uv pip install --python <venv>/bin/python "git+https://github.com/daanZao/AlphaPurify.git@<40位commit SHA>"`（**non-editable，不加 `-e`**，pin 不可变 40 位 SHA，不信分支名 `qclocal` 或包版本号）。首次安装用 `uv pip install --python <venv>/bin/python -r requirements/factor-research.lock` 锁依赖。
- **跨仓补丁与桥的自足关系（防假阻塞）**：主仓桥正确性**不依赖** fork 增强补丁 E1/E2/E3 必须合入：① `ic_only` NaN 安全由外部桥写盘与 worker 双端 `fill_nan(None)` 独立保证（#403 C2 实测 `fill_nan(None)` 后 Alpha1 RankIC 即恢复到 `0.043773`），worker 断言无 NaN 再跑；② `ic_only` 桥内既可调 E2 公开批量 IC 入口，也可按 #403 原批准直调 `calc_stats_for_horizon` 逐 `d` 循环（由 lock/运行时能力探测选路径并写 `bridge_ic_entry_mode: "public_batch_api"|"calc_stats_for_horizon_loop"`）；③ `multiOLS` 行对齐正确性由 wrapper 的 `_row_id` left-join 与行数/行序断言独立保证。因此跨仓 fork 票对主仓代码的**最小硬阻塞交付为 F1–F4 合入并给出远端 40 位 commit SHA**；E2 为推荐同批交付项（合入则主仓优先用公开入口），E1/E3 同为推荐非硬阻塞增强。
- `requirements/alphapurify.lock.json` 必填字段：`repo_url`、`commit_sha`（40 位完整 hex，远端可达）、`base_commit_sha`（首个上游基线 `ca5aa85553f343f66b864b5ea0387ecaeff2b6c5` 或升级维护票的合并后上游基线 SHA，如实记录演进）、`patch_ids`（如 `["F1","F2","F3","F4","E1","E2","E3"]`，与实际合入一致）、`python_version`、`requirements_lock_sha256`（另存 `feature_flags`/`upstream_base_sha` 可选扩展字段须 lock Schema 允许，核心 6 键必需）。启动通过 dist-info `direct_url.json`（或等价安装元数据）核对 venv 内实际 `alphapurify` git commit 等于 `commit_sha`，不等则拒绝正式运行（`exit 1`、`ap_commit_mismatch`）。仅显式调试允许 `PYTHONPATH` 指向本地 checkout，此时必须写 `metrics.json.provenance_and_audit.ap_source_override` 非空警告字符串并在报告头部打「非正式调试源」标记，不得作为默认批准/门禁证据。
- 上游同步纪律：跟踪 `eliasswu/AlphaPurify` 默认主干，由显式维护票定期 **merge** 上游（不自动跟 HEAD），**禁止 force-push 已被 lock pin 住的 commit**；新增能力走默认兼容上游的新增参数/方法/模块。本项目专属规则不进 AP 通用类。
- fork 白名单与首批开发：**F1–F4**（配置逗号/解包兼容、`PL`/`ann_ret` 除零保护、末行 `replace_strict` 真实下一交易日映射且行数不变、分位前因子 null+NaN 过滤）+ **E1**（`calc_stats_for_horizon`/`ic_only` 入口因子列统一 `is_not_null() & ~is_nan()` 过滤，防 Spearman 把 NaN 当极大名次）、**E2**（公开批量 IC 方法，封装多 horizon `calc_stats_for_horizon` 循环而不走空 `rebalance_periods` 的 `run()`）、**E3**（预处理/中性化可选参数保持输入行集行序对齐，默认关闭保持上游原行为）。不打 F5/F6；不修 `DataBase` 进首版。

**批处理子进程桥硬契约**：
1. 桥 Python 脚本以**文件落盘**（禁 `python -c`/`python -` stdin），主进程 `subprocess.run` 调 `<ap_venv>/bin/python` 执行，`start_new_session=True` 独立进程组；环境设 `PYTHONDONTWRITEBYTECODE="1"`，脚本内 `sys.dont_write_bytecode=True` 与 `plotly.io.show = lambda *a, **k: None`。**一批因子一个子进程**（批大小显式参数如 `--ap-batch-size`，默认按因子数/超时预算设定），进程内 import AP 一次；`pl.read_parquet` 后直接传 `pl.DataFrame`（Polars 原生支持，不转 pandas），每因子后 `gc.collect()`，进程退出回收 loky worker。
2. `AnalysisConfig` 固定 `{"max_workers": 1, "agg_freq": None, "group_by": None, "rank_ic": True}`（注意这四个键在 `AnalysisConfig`；`bins`/`return_horizons`/`fac_shift`/`rebalance_periods`/费率在 `ResearchConfig`）。`neutralize` 白名单仅受限 `multiOLS` wrapper。
3. 超时：批超时预算 `min(批预算上限, n_factors_in_batch * per_factor_timeout_seconds)`（`per_factor_timeout_seconds` 显式可配，默认规划值如 `ic_only` 30s/因子、`quantile_html` 120s/因子属工程预算非上游 SLA，实施预检实测校准），超时 `os.killpg(proc.pid, signal.SIGKILL)` 杀整个进程组并结构化返回 `ap_bridge_timeout`。
4. **输入面板 Schema 与完整交易日网格**：
   - 列：`trade_date`（Parquet `timestamp[ns]`，tz-naive，禁 tz-aware/字符串混传）、`stock_code`（`string` 非空：因子域内部若用 6 位码，桥适配层显式按沪深前缀转 `sh.600xxx`/`sz.000xxx` 并在元数据写 `symbol_format`，或全程保留统一 `sh./sz.` 原串；同一运行唯一且 `(trade_date, stock_code)` 唯一）、`open`/`close`（`float64` 同 qfq 尺度）、`factor`（`float64`）、`industry_code`（`string` 申万一级码或 `"UNKNOWN"`，**绝不传 None**）、`style_<snake_name>`（`float64` 全小写 snake_case，禁纯数字列名）。
   - **完整交易日网格**：补齐窗口内全部市场交易日 × 标的池；停牌/无成交日保留占位行（`factor=null`、无成交 `open`/`close=null`），窗口起点前额外预留 `execution_lag_open_bars`（`fac_shift`）滞后缓冲行并在输出读取时裁掉标签。严禁把 #400 剔除停牌后的稀疏截面表直接喂 AP 做行 `shift`。
   - **双端 `fill_nan(None)` 硬防线**（#454 实测 `NaN` 令 Alpha1 `ic_only` RankIC 从 `0.0438` 虚增到 `0.3608`）：写桥输入 Parquet 前必须 `pl.col("factor").fill_nan(None)`（价格列同步）并断言 `nan_count == 0`；AP worker 读 Parquet 后、构造 `FactorAnalyzer` 前再执行一次 `fill_nan(None)` 并断言无残留浮点 NaN。
   - 时间轴：`price_col="open"`、`fac_shift = execution_lag_open_bars`（主口径 `1`）、`rebalance_periods=(holding_bars,)`（主口径 `(2,)`）；**禁止 `price_col="open"` 配 `fac_shift in (0, None)`**（`exit 2` 参数/配置拒绝）。辅助 `close` 口径须元数据声明 `close_to_close` 标签语义。调仓相位：桥后校验所有 AP 调仓标签日相对相位锚 `rebalance_phase_anchor_date`（若 AP 内部取幸存首日为相位起点，桥任务须保证锚日为幸存首日并在任务 manifest 记录实际生效 `anchor_date`）的交易日序号差 `% holding_bars == 0`，不符报错。
   - **输出分开落盘与标签**：`ics_dict[d]` 滤除 null/NaN IC 行后独立 Parquet；`returns_dict` 与 `agg_dfs_dict` **分开 Parquet 落盘**，禁止未对齐按日期直接 inner join（合并视图须按收益实现 open 日显式对齐并保留两侧原日期）。AP 在 `price_col="open", fac_shift=1` 下 IC 序列标签 `t` 是**收益起点 open 日**（对应信号日 `t-1`），桥元数据必须写 `label_semantics` 并转换/映射出自研口径暴露日标签供比对，报告同时披露两种标签。`ic_stats_panel`/统计 JSON 强制写 `"t_stat_method": "ttest_1samp_no_nw"`、`"ir_definition": "mean/std_unannualized"`、`"std_ddof": 1` 与 AP lock 对象。`ic_only` 只产机器可读 Parquet/JSON 不产 HTML；`quantile_html` 产 4 个独立子 sheet HTML（各子 sheet `return_fig=True` 拿 Figure 后 `fig.write_html`，不产 `full_sheet`/`trace` 图）。

### 4.2 Step1 正交化、残差尺度与共同截面（ADR 0043：统一 `X_industry` 39 列）

- **设计矩阵**：v1 主链 Step1 矩阵 `Z_1 = X_industry`（39 列互斥完备哑变量，无截距列；`X_industry` 因 39 列之和为 1 已张成常数向量）。`rank_z` 为当日截面 `Z_1` 的 SVD 实测秩（`np.linalg.matrix_rank` 或 `lstsq` 内部秩，`rcond=None`），不硬编码常数。所有 OLS 用 `numpy.linalg.lstsq(A, y, rcond=None)`。
- **清洗与投影顺序**：原始因子 `±inf → NaN` → 定截面集合 `S`（按 Universe `U_t`、当期非停牌及因子/收益非 NaN 规则）→ 在截面 `S` 上对因子做 `mean ± 3σ` **截断赋值缩尾（不删行）**（`report_literal_raw_resid` 模式关闭缩尾）→ 对 `Z_1` 做 `lstsq` 投影 `X_k = Z_1 β_k + u_k` → 残差尺度步骤（`u_z = u / std_cs(u, ddof=1)`）。`X_industry` 本身 0/1 完备，不需要行业插补。
- **`residual_scale_mode` 两枚举**（Manifest 与 `metrics.json` 必填）：

  | 枚举值 | 缩尾 | 残差尺度 | 退化处理 | 定位与单位披露 |
  |---|---|---|---|---|
  | `spec_recommended_zresid`（默认，本地筛选/研究/应用主表） | `mean ± 3σ` 截断赋值（`winsorize_mean_3sd=true`） | `u_z = u / std_cs(u, ddof=1)` | `std_cs(u) < 1e-12`（含 0）该因子当日整截面输出 `NaN`、不填 0 | **本地研究/筛选与主表默认**。`f_k` 与 `μ̂f_k` 量纲为「每 1σ 行业正交残差暴露的区间收益」，报告必须带单位标签，不得当报告字面未标准化收益直接解读 |
  | `report_literal_raw_resid`（报告原窗附加对照块） | 关闭（`winsorize_mean_3sd=false`） | 原始残差 `u`（OLS 秩亏时 `lstsq` 最小范数解，残差唯一） | 按原值，退化检查同规则 | 仅 `report_literal_comparison` 对照块；不进 Top-N 主排序与 `report191` 主裁决 |

- **截面集合与 NaN 掩码（以本节为准替换 #405 原文中 48 列 Z 表述）**：
  - 可投资域 `U_t`：满足 `universe_rule_version` 的非 ST 沪深 A 股（停牌已剔除，`UNKNOWN` 行业股保留）。
  - **单因子截面 `S_{k,t}(d)`**：`{i ∈ U_t : X_{k,i,t} 非 NaN ∧ u_{k,i,t} 非 NaN ∧ R_{i,t}(d) 非 NaN}`（`u_k` 的投影与 Step2 斜率回归必须在**同一个 `S_{k,t}(d)`** 上完成以保证 FWL 正交：若按含 `R(d)` 非 NaN 的最终截面重投影，先在该集合上用因子原值做缩尾与 `Z_1` 投影得 `u_k`，再在 `[Z_1, u_k]` 上解 `R ~ Z_1 + u_k` 的 `u_k` 系数——所有步骤共享同一掩码 `S_{k,t}(d)`，与 `R(d) ~ Z_1 + X_k` 一次多元 `lstsq` 中 `X_k` 系数在数值上等价，作为单测恒等断言）。**主 Step2 斜率 `f_{k,s}(d)` 统一以该 FWL 系数定义**（单因子 Step2 `R ~ Z_1 + u_k` 在同一 `S_{k,s}(d)` 上执行，与 #405 §2.1 一致）。
  - **联合共同截面 `S_{t,J}`**（不含收益掩码的基础共同截面）：`{i ∈ U_t : X_industry 有效 ∧ ∀k∈J 原始因子 X_k 非 NaN ∧ 当期 Step1 残差 u_{k,i,t} 非 NaN}`；在 `S_{t,J}` 上对每个 `k∈J` 统一以 `S_{t,J}` 为截面做 Step1 投影/缩尾（保证联合截面内残差互相一致）——**注意 FWL 的联合残差口径**：联合回归 `R ~ Z_1 + U_J` 的边际贡献斜率向量 `f^{(J)}` 定义为：在计算 `f^{(J)}_s` 的截面 `S^{f}_{s,J} = {i ∈ S_{s,J} : R_{i,s}(d) 非 NaN}` 上（要求先满足 `|S^{f}_{s,J}|` 与自由度门禁），在该截面 `S^{f}_{s,J}` 上对 `X_{k∈J}` 重新统一缩尾并对 `Z_1` 投影得 `U^{⊥}_{J}`、对 `R` 投影 `Z_1` 得 `R^{⊥}`，再对 `y = R^{⊥}` 与 `U^{⊥}_J` 用 `lstsq` 解 `y ~ U^{⊥}_J`（或在同一截面直接对设计矩阵 `[Z_1, U_J]` 做 `lstsq` 取 `U_J` 系数块——两者数学等价，实现用后者直接 `lstsq([Z_1, U_J], R)` 更简洁且天然 FWL，配单测验证与分步投影法差 `<1e-10`）。此明确写法消除「残差是先在哪个集合上正交化」的歧义：**联合 `f^{(J)}_s` 与合成当期残差 `u_{k,t0}` 的截面口径规则如下**：当期信号 `α̂_{t0}` 用的 `u_{k,t0}` 在当期共同截面 `S_{t0,J}`（若 `α̂` 对全截面个股给值，则在 `S_{t0,J}` 内计算 `α̂_i`，不在截面内的个股 `α̂_i=NaN`）上由因子截面投影 `Z_1` 得到；历史联合斜率 `f^{(J)}_s` 在 `S^{f}_{s,J}` 上由 `[Z_1, X_J]` 联合 `lstsq` 系数块给出。
  - **模型 IC 评估截面**：`S^IC_{t,J} = {i ∈ S_{t,J} : α̂_{i,t} 非 NaN ∧ R_{i,t}(d) 非 NaN}`。`ε_actual` 在 `S^IC_{t,J}` 上取 `R(d)` 对 `Z_1` 的 `lstsq` 残差；`IC_t = PearsonCorr(α̂_t, ε_actual)` 的分子分母只在同一 `S^IC_{t,J}` 上计算。
  - **禁止行为**：个股缺失某入选因子时**禁止**对剩余因子权重重归一；不在 `S^IC_{t,J}` 的个股当期 `α̂_i = NaN`、不计入 IC，并落 `joint_universe_coverage = n_joint_obs / |U_t|` 与 `excluded_joint_nan_count`；禁止截面因子值填 0、禁止停牌 LOCF。
- **截面与自由度门禁（三处锁死）**：
  - `min_cross_section_n = 250`（整数，`>=30`，默认 250）：同时用于 Step1 残差化截面门禁、单因子 Step2 截面门禁、联合截面门禁以及 AP `multiOLS` wrapper 的 `min_obs_per_date`（直接透传同一整数 250，不另设第二参数）。满足算子级 `RANK N_valid>=30`（内部先行）、`5*rank_z`（`rank_z<=39` 时上界 195）与 `max(100, 2*p_Z)` 量级。截面有效数 `<250` 时输出 `NaN`，落 `n_cross_section` 与 `skip_reason="insufficient_cross_section"`。
  - `min_joint_residual_df = 100`（整数，`>=1`）：联合回归要求 `n_joint_obs >= min_cross_section_n` **且** `joint_residual_df = n_joint_obs - rank_z - m_j >= min_joint_residual_df`（`m_j = |J|` 当期联合因子数）。不满足时该期联合 `f^{(J)}` 及依赖它的合成预测/IC 输出 `NaN`，`skip_reason="insufficient_joint_df"`，并落 `n_joint_obs`、`rank_z`、`m_j`、`joint_residual_df`（注意 `joint_residual_df` 计算式为 `n_joint_obs - rank_z - m_j`，列空间参数总数为 `rank_z + m_j`）。单因子 `m=1` 由 `min_cross_section_n=250` 与 `rank_z<=39` 保证正残差自由度，仍显式检查 `joint_residual_df > 0`。

### 4.3 收益时钟与 `T + K_max` 因果历史窗（#408 已生效修订版，废止旧「250 连续槽全有效」）

- **收益序列定义**：
  - 主口径 `return_price_basis = "next_open_to_next_open"`：`R_open(s, d) = O[s+1+d] / O[s+1] - 1`，其中 `O` 为同快照同尺度 qfq 开盘价（相邻比值消除固定乘数锚），暴露日索引 `s` 为交易日下标，`lag = execution_lag_open_bars = 1`，`d` 为持有 open-to-open bar 数（主 `holding_bars = 2`；收益终点 `O[s+1+d]` 在 `s+1+d` 开盘已确定）。`realized_end_trade_date` = 索引 `idx(s) + lag + d` 对应交易日日期。
  - 对照口径 `close_to_close`：`R_cc(s, d) = C[s+d] / C[s] - 1`。`JSON/Parquet` 用 `return_price_basis` 区分，禁止混排主列。
  - 周期约定：单因子有效周期曲线固定 `d ∈ {1,2,3,4,5}`（各曲线 `holding_bars = d`）；Alpha Model IC 与 Top-N 主裁决周期 **`d_main = 2`**，并固定并列输出 **`d = 1`** 对拍列/曲线（用于对照报告 p20/表 9/表 10 的 T+1 检验语境；评估 horizon 为 1 时对拍曲线的收益标签与对应窗口右端同步用 `d=1`）。
- **`E(ε)` / `μ̂f` 窗口扫描精确算法（`research` Alpha Model IC/Top-N 与 `apply` 共用同一 Python 函数）**：
  - 参数：`T = factor_return_lookback_T`（默认 250）、`K_max = warmup_max_missing_slots`（默认 20，`minimum=0`）。
  - 对信号日 `t0` 与持有周期 `h`（策略 `h = holding_bars`；模型 `d_main` 曲线 `h = d_main`）：
    1. 右端暴露槽 `s_max = idx(t0) − (execution_lag_open_bars + h)`（默认 `lag=1, h=2` 即 `idx(t0)−3`），其收益终点为交易日 `idx(s_max) + lag + h = idx(t0)`（主 open 口径最新终点恰为 `O[t0]` 开盘价，在 `t0` 收盘信号计算时已完全确定；一般强制校验每个入选槽 `realized_end_trade_date <= t0`，且非授权下 `< holdout.start`）。
    2. 从 `s_max` 沿交易日历向前逐槽扫描，收集**联合 `f^{(J)}_s`（该 `d`/`h` 口径）全部 J 个分量非 NaN** 的槽 `f^{(J)}_s`；收满 `T = 250` 个有效槽立即停止。
    3. 若扫描满 `T + K_max = 270` 个候选日历槽后有效槽数仍 `< 250` → `warmup_status = "warmup_incomplete"`，当日 `μ̂f` 与 `α̂` 全 `NaN`（应用层触发 `signal_unavailable_hold_prev`）。若日历槽到输入快照最早日期边界提前耗尽且不足 `T` 个 → 同样 `warmup_incomplete`。
    4. 收满 250 个时 `warmup_status = "ready"`，`μ̂f_k(t0) = (1/250) Σ_{s ∈ 有效槽集} f_{k,s}`（严格平均恰好 250 个真实联合斜率），`α̂_{i,t0} = Σ_{k∈J} μ̂f_k(t0) · u_{k,i,t0}`（`u` 为信号日当期 Step1 残差，无 sign 乘子）。
  - **每期落盘/诊断字段**（研究报告/序列与应用 Run 摘要）：`warmup_status`（`"ready"`/`"warmup_incomplete"`）、`valid_factor_return_days`（ready 恒 250，incomplete 为实际有效数）、`window_expected_days`（`=T`）、`window_calendar_span`（实际扫描的交易日历槽数，范围 `T..T+K_max`）、`window_earliest_exposure_date`（实际用到的最早有效槽或扫描最早日期，契约统一指**被纳入均值的最早暴露日日期**）、`n_skipped_missing_slots`（`window_calendar_span − valid_factor_return_days` 中在扫描范围内因 f 无效跳过的槽数；ready 时若扫描恰收了 250 有效 + `span−250` 无效跳过槽，则等于 `window_calendar_span − 250`）。`report.md` 头部与 `metrics.json.time_and_sample_contract` 记 `warmup_max_missing_slots` 与代表性窗口诊断：`window_calendar_span` 与 `valid_factor_return_days` 定义为 **`integer | null`（与 Schema 一致），取评估窗口内最后一个信号日的对应值**（末信号日尚未进入评估区间或全段无信号时为 `null`），逐信号日真实值全部存 `series/` 序列或 Parquet 诊断列；全期分布摘要 `warmup_diagnostics_summary` 放 `alpha_model` 块内。
- **可用起点与相位**：
  - `full_joint_factor_return_start` = 全 `J` 共同截面可联合估计（满足截面 n≥250 与自由度≥100）且首个有效联合 `f^{(J)}` 非 NaN 的暴露日；`first_predictable_trade_date` = 按上述 `T+K_max` 规则首次能收满 `T=250` 个有效联合 `f` 且信号 `u` 截面可用的信号日（由程序实测计算落字段，**不得把 #400 估算「约 2014-01」硬编码**）。收益绩效评估起点取 `first_predictable_trade_date` 之后首个可执行调仓日起算，之前现金持有期不计入绩效分母（但预热净值轨迹可附诊断列）。
  - 调仓相位：`rebalance_phase_anchor_date = "2012-01-04"`（交易日），信号/调仓日 `t` 满足 `(idx(t) − idx("2012-01-04")) % holding_bars == 0`。**研究层日度 IC、单因子曲线与 `f_k` 序列按每个交易日滚动计算、不按相位抽样**；应用层 LP 只在相位日调仓（非调仓日规则见 §5.7）。`report191` 或 `J` 子集在当期的共同截面股票数 `<250` 时该日信号不可用（与历史窗不足分开记 `skip_reason`/`signal_unavailable_reason`）。

### 4.4 报告主口径指标表（用于复现对拍与排序主键）

记某因子 `k` 在周期 `d` 的单因子斜率序列为 `f_{k,s}(d)`，有效日期数 `N_eff`，均值 `mean`、样本标准差 `std` 均用 **`ddof=1`**，日均化序列 `g_{k,s}(d) = f_{k,s}(d)/d`（等价统计序列 `f/d` 用于均值/std/t/HAC，注意 HAC 作用于 `g` 或 `f` 的 t 值相同）。所有标量必须能从落盘日度 Parquet 独立重算。

| 字段名 | 数学定义 | 样本域 / 退化与边界规则 | 主辅角色 |
|---|---|---|---|
| `factor_return_mean_daily` | `mean_s(f_{k,s}(d))` | 单因子截面有效 `f_{k,s}` 序列（与所选收益基准 `return_price_basis` 对应） | 基础读数 |
| `factor_return_ann_report`（表 7） | `252 · mean_s(f_{k,s}(d) / d)` = `252/d · mean(f_k)` | 同时记录 `horizon_d`；`zresid` 模式单位「每 1σ 残差暴露日均化年化收益」 | 报告表 7 对拍主字段（参考值 `[0.0685, 0.0808, 0.0609, 0.0542, 0.0478]` 即 6.85%/8.08%/6.09%/5.42%/4.78%） |
| `factor_return_ann_close`（对照） | 同 `factor_return_ann_report` 公式作用于 `R_cc` 序列 | `return_price_basis="close_to_close"` | 收盘锚对照列，不混主列 |
| **`factor_ir_report`**（表 8） | **`√252 · mean_s(f_{k,s}/d) / std_s(f_{k,s}/d)` = `√252 · mean(f_k)/std(f_k)`**（根号仅罩 252） | `std` 用 `ddof=1`；`std < 1e-15` 记 `null` 并置 `degenerate_zero_variance=true` | **报告对齐主 IR、Top-N 排序主键、表 8 对拍**（参考 `[2.57, 2.11, 1.73, 1.26, 1.05]`） |
| `factor_ir_std_scale` | `factor_ir_report / √d` = `√(252/d)·mean(f_k)/std(f_k)` | 同上退化规则 | 跨周期可比尺度对照（`IR_report = √d · IR_std` 自检断言） |
| `factor_ir_tstat_naive_report` | `mean(f_k/d) / (std(f_k/d, ddof=1) / √N_eff)` | 已知重叠期高估显著性 | 仅辅助参考披露，**不作门禁** |
| **`model_ic_mean`**（表 9 行 1） | `mean_t(IC_t)`，`IC_t = PearsonCorr(α̂_t, ε_actual,t)` | 在 `S^IC_{t,J}` 上算；`α̂` 或 `ε_actual` 截面 `std < 1e-12` 导致相关系数无定义时当日 `IC_t = null`、不计入 `T_obs`，落 `n_skipped_degenerate_corr` 计数 | **主裁决模型 IC**（`d_main=2` 主列 + `d=1` 对拍列） |
| `model_ic_std` | `std_t(IC_t, ddof=1)` | 有效 IC 天数 `T_obs`（即 `t_obs`）落字段 | 表 9/序列重算基础 |
| **`model_ic_tstat_report`**（表 9 行 2 TStats） | `model_ic_mean / (model_ic_std / √T_obs)`（分母有 `√T`） | `model_ic_std < 1e-15` 或 `T_obs < 2` 记 `null` + `degenerate_zero_variance=true` | **主裁决报告 T 统计** |
| `model_ic_win_rate`（表 9 行 3） | `count_t(IC_t > 0) / T_obs`（**严格 `>0`**；`IC_t == 0` 计入分母不计入分子） | `T_obs` 为非 null `IC_t` 天数（落 `t_obs`） | 模型 IC 胜率；`α̂` 已含方向，不再乘方向因子（报告参考 `0.057 / 18.23 / 0.887`） |
| `single_factor_exposure_ic`（独立命名） | 单因子残差暴露 `u_{k,s}` 与 `S_{k,s}` 上未来残差收益截面的 Pearson corr | 仅在 `S_{k,s}` 计算 | 独立诊断字段，**与 Alpha Model IC 分离**，不得填入 `model_ic_mean` |

报告对齐 Pearson 主裁决由 R2-Q5 锁定；Spearman/RankIC 一律归 `auxiliary` 命名空间，不得进入主表排序键。

### 4.5 独立稳健推断块（`inference_robust`，并列展示、永不作单一硬门禁）

有效序列 `g_s = f_{k,s}/d`（或等价 `f` 序列，t 统计相同），有效长度 `N_eff`：

| 字段名 | 冻结定义 |
|---|---|
| `t_hac_nw` / `p_hac_nw` | 预注册主带宽 **`L_NW = max(d − 1, floor(4 * (N_eff / 100)**(2/9)))`**（落 `hac_bandwidth_used` 或快照 `l_nw` 字段 = `L_NW`）。自协方差 `γ̂_j = (1/N_eff) Σ_{s=j+1}^{N_eff} (g_s − ḡ)(g_{s−j} − ḡ)`（分母固定 `N_eff`）；Bartlett 长期方差 `Ω̂_L = γ̂_0 + 2 Σ_{j=1}^{L} (1 − j/(L+1))·γ̂_j`；`SE_NW = √(max(Ω̂_L, 1e-30) / N_eff)`（下限 `1e-30` 仅防非负核舍入负抖动），`t_hac_nw = mean(g)/SE_NW`；双侧 `p_hac_nw = 2*(1 − Φ(|t_hac_nw|))`（标准正态渐近，字段标 `"p_dist": "normal_asymptotic"`）。序列 `std < 1e-15`（常数序列）直接 `t_hac_nw=null, p_hac_nw=null, degenerate_zero_variance=true` |
| `t_hac_lag_dminus1` / `p_hac_lag_dminus1` | `L = d − 1` 固定带宽敏感性列（其余公式完全相同；`d=1` 时 `L=0` 退化为朴素标准误，如实标注 `hac_bandwidth_used=0`） |
| `nonoverlap_t_median` / `nonoverlap_t_min` / `nonoverlap_t_max`（及 `n_phases_valid`） | 对主周期 `d`（或对应曲线 `d`），以窗口内交易日网格槽位 `grid_slot = 0..N_slots−1` 按 **`phase = grid_slot % d`**（`phase = 0..d−1`；与 #405 `s ≡ phase (mod d)` 等价只差相位标签常数平移）构造全部 `d` 个非重叠子序列；每个子序列只取该因子 `f_{k,s}` 非 NaN 的观测点算普通 t（`mean/(std(ddof=1)/√n_phase)`），单相位非 NaN 有效点数 `< 30` 的相位不计入（该相位贡献 null 并在 `n_phases_valid` 中少计 1）。输出有效相位 t 值的中位数、最小、最大（无有效相位时三者均 `null`）。方向一致性读法：正 IR 看 `nonoverlap_t_min`、负 IR 看 `nonoverlap_t_max` 是否与均值同号（只作参照解释，不作硬否决） |
| `bh_qvalue_within_d` / `m_test_within_d` | Benjamini–Hochberg：族 = 同一窗口同一 `d` 下所有 `p_hac_nw` 非 NaN 的单因子检验，`m_test_within_d` = 该族大小；`p_hac_nw` 为 null 的因子不进排序族、其 q 为 `null` |
| `bh_qvalue_global` / `m_test_global` | 跨全部 5 个 horizon（`d=1..5`）的全局族对照：`m_test_global` = 全部非 NaN `p_hac_nw` 检验数（完整 191×5 非退化时 = 955），同 BH 步进公式 `q_(i) = min_{j>=i} (m * p_(j) / j)` 单调化并封顶 1.0 |
| `bh_q_within_d_lt_0_05` / `bh_q_within_d_lt_0_10` | 布尔参考标签（`q` 为 null 时输出 `null`），**仅作展示提示，不作任何本地筛选或日常运行硬门禁** |

依据 #396 20,000 次 Monte Carlo：重叠收益使朴素 i.i.d. t 误拒率升至 `5.00%–10.60%`（d=1..5），单一 NW `L=d-1` 有限样本误拒仍 `5.04%–11.02%`；故报告对齐值主复现与排序、稳健推断并列参考。本地筛选硬门禁终裁见 §4.12（`local_screen_abs_ir_v1` 只用 `|IR_report(2)|>=1.2` 与 `|corr|<0.5`）。每块指标同时输出 `n_eff`（或 `N_eff` 对应落盘 `n_eff` 字段）与 `n_skipped_dates_by_reason`（`insufficient_cross_section`、`insufficient_joint_df`、`degenerate_zero_exposure_variance`、`degenerate_residual_std`、截面 NaN/边界收益不足等分类计数）。

### 4.6 Top-N 曲线（表 9/表 10 对拍与滚动外推）

| 契约项 | 规则 |
|---|---|
| `topn_grid` | 固定 `[20, 40, 60, 80, 100, 120, 140, 160, 180, 191]`。非 `report191` 子集 `J` 规模 `m < 191` 时，实际网格 = `sorted({n for n in topn_grid if n < m} ∪ {m})` 并落 `topn_grid_used`（如 32 因子候选实际网格为 `[20, 32]`；不得把 32 子集标成含 191 的曲线）。若 `m=1` 则 `[1]` |
| 主排序键 | 单因子**有符号** `factor_ir_report(d)` 降序（并列按因子数字编号升序 tie-break），使用公式原值方向与当期选定的 `residual_scale_mode`/`return_price_basis`，不叠 `ξ` 去重、不乘额外方向符号。排序窗口固定报告/曲线对应周期（主 `d_main=2`，并列 `d=1` 时排序 IR 周期与模型 IC 周期一致并在元数据记录） |
| 对照排序曲线 | `abs_ir_ranking_curve`（按 `|factor_ir_report(d)|` 降序、编号升序 tie-break，`sort_key="abs_factor_ir_report"`）并列输出 |
| `report_insample_topn` | 在评估窗口（本地对拍段 `dev_repro`）内用该窗全窗单因子 IR 排序并在同一窗口评估，`in_sample_selection=true`、参数 `curve_kind="report_insample_topn"`：专门对拍报告表 10（报告同样存在窗内选择偏差，报告头部明确披露） |
| `rolling_topn` | 每个评估信号日 `t0` 只用严格因果实现的单因子 IR 排序：回看窗右端同 §4.3 因果规则（收益终点 `<= t0`），`rolling_ir_lookback_days = 250`（最多回看最近 250 个市场交易日暴露槽内已实现的单因子 `f_k`），窗内该因子有效 `f_k` 天数须 **`>= 200`** 才计算其排序 IR 并参与排序（不足 200 的因子当日不可被选入，不能用半窗 IR 充数）；标 `in_sample_selection=false`、`curve_kind="rolling_topn"`。排序可得因子数少于当前档位 `N` 时，该 `(t0, N)` 点输出 `null` 并记 `insufficient_rankable_factors` |
| 子集因子收益与预测估计（铁律） | 每个截面/评估期 `t` 与每个子集 `J_N`（规模 N）：在共同截面 `S_{t,J_N}`（收益回归子集 `S^f`）上**重新估计该 N 专属联合 OLS 因子收益向量 `f^{(J_N)}_t`**（`[Z_1, U_{J_N}]` `lstsq` 取 `U` 系数块）；**严禁把全 191 联合 `f` 直接截前 N 列**（#396 投影矩阵证明一般不等）。合成预测 `α̂^{(N)}_{t0} = Σ_{k∈J_N} μ̂^f_{k}(t0, J_N) · u_{k,t0}`，其中 `μ̂^f` 为该 N 专属联合 `f^{(J_N)}` 序列按 §4.3 `T+K_max` 规则计算的均值（不足标 `warmup_incomplete`，不用 191 窗的 `μ̂f` 替代），并在 `S^IC_{t,J_N}` 上算逐日 `IC_t^{(N)}` |
| 每 N 汇总字段 | `factor_count`（N）、`model_ic_mean`、`model_ic_std`、`ic_tstat`（`= model_ic_mean/(model_ic_std/√T_obs)`，即表 10「IC 显著性」）、`ic_win_rate`、`t_obs`、`mean_n_joint_cross_section`、`min_n_joint_cross_section`；逐日 `IC_t^{(N)}` 存 `topn_ic_daily.parquet` |
| 表 9 自洽断言 | `N=191`（仅全集时）且 `curve_kind="report_insample_topn"`、`sort_key="factor_ir_report"` 的汇总行必须在相同样本、掩码、窗口与尺度下与同窗口全因子 Alpha Model 汇总（§4.4）**数值相等**（作为管线自洽断言，不等判运行失败，容差 `<1e-12`）；与报告表 9 参考值 `0.057 / 18.23 / 0.887`、表 10 原值并排展示对拍差异（标「同方法论对拍，不承诺复刻」） |

### 4.7 因子收益两两相关分布（图 20）

- 对象固定：单因子 Step2 截面回归斜率时间序列 `f_k`（**不是**个股截面暴露相关，不是 AP `corr_matrix`）；参数固定记录 `horizon_d`（主块 `d_main`）、`return_price_basis`、`residual_scale_mode` 与窗口。
- 两两样本：对无序对 `k < k'`，在 `f_k` 与 `f_{k'}` 的**共同非 NaN 暴露日交集**上算 Pearson `corr`，要求 **`n_overlap >= min_pair_overlap_days`（默认 120）**；不足的对不进分布并计入 `pairwise_pairs_excluded_overlap`。
- 输出字段：`pairwise_series_basis`（描述字符串/对象）、`pairwise_pairs_total`（`|J|*(|J|-1)/2`）、`pairwise_pairs_valid`、`pairwise_pairs_excluded_overlap`、`mean_pairwise_corr`（有效相关系数算术均值，对拍报告 p20 `-0.0057`；`valid=0` 时 `null`）、`abs_corr_lt_0_1_ratio`（满足 `abs(corr) < 0.1` **严格小于**的对数 ÷ `pairwise_pairs_valid`，对拍 `0.94` 即 94%；`valid=0` 时 `null`）、`histogram`：固定分箱 `bin_start=-1.0, bin_end=1.0, bin_width=0.05, bin_count=40`（区间 `[−1+0.05i, −1+0.05(i+1))`，最后一桶右端闭含 `1.0`），JSON 落全部区间边界与 40 个计数数组并断言计数之和 `== pairwise_pairs_valid`。
- 完整矩阵文件 `series/factor_return_corr_matrix.parquet`：长表含全部 `k ≠ k'` **有序对**与 `k = k'` 对角行（对角行 `corr=1.0`、`n_overlap` 为该因子有效天数、`valid` 按该因子 `N_eff >= min_pair_overlap_days` 标记，分布统计只用 `k < k'` 无序对），主键 `(factor_id, peer_factor_id, horizon_d, residual_scale_mode)`。

### 4.8 辅助口径（全部置于 `metrics.json.by_sample_split.*.auxiliary` 或报告辅助章，标 `"auxiliary": true`）

1. **自研 RankIC / RankICIR（主辅助值，不依赖 AP `group_by`）**：原始因子值截面 `average` rank（平局平均名次，NaN 不参与；不做残差化）对未来收益 `R` 截面 `average` rank 的 **Spearman**（= 两组 average rank 的 Pearson），在因子自身截面 `S_{k,t}`（因子非 NaN、R 非 NaN、Universe 有效；样本数 `< min_cross_section_n` 当日 NaN）上计算 `rank_ic_t`。汇总 `rank_ic_mean`、`rank_ic_std`（`ddof=1`）、`rank_ic_tstat = mean/(std/√T_obs)`、`rank_ic_win_rate`；ICIR 拆两个字段：`rank_icir_unannualized = rank_ic_mean / rank_ic_std` 与 `rank_icir_ann = √252 · rank_ic_mean / rank_ic_std`（**严禁只写 `ICIR` 不带尺度**）。
2. **因子自相关（自研主值）**：`factor_rank_autocorr_lag1`（`lag_bars=1` 主列）与 `factor_rank_autocorr_lag_holding`（`lag_bars=holding_bars`）：在信号日 `t` 与 `t − lag_bars` 分别对因子原值取截面 average rank，在**两日共同非 NaN 股票交集**上算 Pearson corr（交集股票数 `< min_cross_section_n`（默认 250）当日 `NaN`）；输出均值 `mean`、有效天数 `n_valid` 及 `series/factor_autocorr_daily.parquet`。
3. **AP `ic_only` 全量标配对照（`auxiliary.ap_ic_only`）**：191 个评估因子正式研究默认全跑 AP `ic_only`（可 `--no-ap` 显式跳过并在元数据/头部标 `ap_consistency_status` 为 `"not_run"` 与跳过原因；非正式子集研究可默认跑或按同一开关）。按 horizon `d` 存 AP 输出序列文件引用与 `ic_mean`、`ic_std`、`ic_tstat_ap`、`ir_ap_unannualized`，并固定携带 `"t_stat_method": "ttest_1samp_no_nw"`、`"ir_definition": "mean/std_unannualized"`、`"std_ddof": 1` 与 AP lock 信息。当 `rank_ic=True` 时其列是 Spearman `rank_ic`，指标命名 `ap_rank_ic_*`（若显式 `rank_ic=False` 才命名 `ap_ic_*`），禁止笼统命名混比 Pearson/Spearman。AP 若返回 `autocorr` 序列原样存 `auxiliary.ap_ic_only.autocorr_dense_rank` 并附固定标注 `{"rank_method": "dense", "shift_basis": "row_within_complete_grid", "lag_equals_horizon_d": true}`，与自研 `average_rank` 自相关分字段隔离，桥未返回时填 `null` 与 `null_reason`。
4. **自研 vs AP 差异统计**：`common_dates`（双方共同非 NaN IC 日期数，且换算到同一信号暴露日标签对齐后比较）、`self_valid_dates`、`ap_valid_dates`、`mean_abs_rank_ic_diff`、`max_abs_rank_ic_diff`、`p95_abs_rank_ic_diff`、`mismatch_flag`（`max_abs_rank_ic_diff > 1e-6` 即 `true`）、`discrepancy_reason`（枚举：`"none"`、`"suspension_or_nan_drop_rule"`、`"rank_tie_method"`、`"universe_membership_diff"`、`"ap_price_grid_shift"`、`"unexplained"`）。差异统计只在双方共同非 NaN 日期交集上算并披露 `common_dates`，严禁 inner join 隐去缺失差异。当 `mismatch_flag=true` 且 `discrepancy_reason ∈ {"none", "unexplained"}`（或未填有效解释）时，`metrics.json.ap_consistency_status` 与报告头部标 **`"warning_unexplained"`** 并在摘要显著位置披露；**不改变主裁决指标**，只触发人工解释。
5. **`preprocess_sensitivity`（#406 新增辅助块，v2 Schema 已含）**：标 `auxiliary: true`。
   - 白名单仅限按截面分组的清洗方法：`mean_std`、`iqr`、`mad`（**显式披露 AP `mad_winsorize` 用未乘 1.4826 的原始 MAD**）、`zscore`、`robust_zscore`、`rank`，及受限 `multiOLS` wrapper。禁用 rolling/EWMA/BoxCox 等未核时序方法与 lasso/ridge/elasticnet/polynomial/kernelridge/huber/theilsen/randomforest/GBDT/ICA/PCA 等惩罚/ML 中性化。
   - 每个白名单清洗变体输出对清洗后暴露与 `R` 的自研 RankIC/描述统计摘要（注明变体参数快照），用于观察预处理选择对因子表现的影响，不进主排序。
   - `multiOLS` wrapper 五条铁律：① `scale_X=False`；② 前置清洗因子与连续 `neutralizer_cols` 的 null/NaN/±inf，行业 `None→"UNKNOWN"` 且为字符串（未匹配显式组）；③ 自带唯一 `_row_id` 调 `neutralize("multiOLS", ...)`（优先开启 fork E3 行对齐选项），用 `_row_id` left-join 回原面板并断言行数、行序、日期与标的一致，残差写新列 `factor_neut` 不覆盖原因子列；④ `min_obs_per_date` 直接传 `min_cross_section_n`（默认 `250`）；⑤ 输入载荷只用同一快照绑定的 `X_style`（若已物化）+ `industry_code`；若 `X_style` 未物化，`multiOLS` 子块输出 `null` + `"skipped_reason": "x_style_not_materialized"`（仅含行业列的对照若配置开启则如实写明载荷列清单），其余非载荷清洗变体不受影响。
6. **AP 分层指标与 `quantile_html`**（仅 `quantile_html` 模式对候选子集或显式全量产出）：多头（顶分位）、空头（底分位）与多空价差各自的年化收益、年化夏普、最大回撤、换手率；绑定费用参数组 `cost_assumptions: {"commission_rate": <num>, "slippage_rate": <num>, "stamp_tax_rate": <num>}`（数值在 Run Manifest 落参数快照，不自动等于 LP `c_exec`），强制写 `"diagnostic_scope": "research_diagnostic_only_not_lp_nav"`、`execution_lag_open_bars=1`、`holding_bars=2`。报告文字必须说明 AP 分层强制满仓无现金、`price_fut` null 按 0 收益稀释、缺失处理等局限，**严禁与 `report_sim`/`tradable_sim` 净值混称或直接比较**。开启规则（主 Spec 定稿）：用户传 `--quantile-factors Alpha1,Alpha5` 时对指定子集开启；未传该参数时，若当前非 `report191` 且 `len(factor_ids) <= 40` 则默认对该候选子集开启，否则默认关闭（191 全集 `report191` 默认关闭）。传 `--all-factors` 时显式开启全评估因子分批模式（每批 manifest、断点续跑与总超时预算 `--ap-total-timeout-seconds`，参考 #403 12.5M 合成行样本单因子 `run()` 约 `26s` 量级估算批次上限，真实全 A 面板耗时/内存标「待验证」）。未开启时字段为 `null` + `"skipped_reason": "quantile_html_not_enabled"`。
7. **行业 IC 描述表 `industry_ic_table`（自研）**：按固定 `industry_columns` 39 行顺序（38 申万一级 + `"UNKNOWN"`）输出 `[{"industry_code", "industry_rank_ic_mean", "t_obs", "mean_stock_share"}]`；组内截面 RankIC 在该行业当日可投资非 ST 股票子集内因子原值与 `R` 的 Spearman（组内股票数 `>= 10` 才计算，不足记 `null` 不计入均值）；`mean_stock_share` 为该行业日均占 `U_t` 的比例。**不做跨行业线性加总「贡献分解」**；不使用 AP `industry_contrib`（#405 源码核实 `group_by=None` 下恒空且公式非报告归因）。
8. **明确排除且无预留字段**：`auxiliary.exposure_attribution`（#453 证伪 `PortfolioExposures`/`PureExposures`：收益用 `shift(+N)` 算成过去窗口反向比值 `P[u−N]/P[u]−1`、`portfolio_ret = intercept + Σ expo·β` 漏残差且 intercept 等于截面等权均值使 Alpha 成等权均值复利、Pure 对含 null `fut_ret` 整日斜率 `fill_null(0)` 抹零且 NaN 因子拿 rank 1 挤多头、单日常数暴露或 NaN 令整 run `LinAlgError`、`pinv(X^T X)` 近共线偏差达数千、且其 `corr_matrix`/`corr_df` 替换全部价格后变化 `0.0` 与斜率时间相关反号）。首版 Schema 已用 `"exposure_attribution": false` 显式拒绝该键。未来若要引入，须在 AP fork 新建独立上游兼容模块（前向 `shift(-holding_bars)`、`lstsq`、归因恒等式对账、`UNKNOWN` 编码）并另开 HITL 决策票验收。

### 4.9 三段样本窗口、Universe/幸存者偏差披露与动态页脚

#### 4.9.1 三段窗口与 Holdout 硬隔离

| key | 中文名 | `start` | `end` | 允许用途 |
|---|---|---|---|---|
| `dev_repro` | 开发/复现窗（本地报告原窗对拍段） | `"2012-01-04"` | `"2017-04-28"` | 报告表 7/8/9/10/11/13 方法论对拍、算子/管线联调、`local_screen_abs_ir_v1` 固定筛选与去重窗口；非 Holdout |
| `selection` | 研究/筛选窗（非 Holdout 样本外验证段） | `"2017-05-02"` | `"2021-12-31"` | 分布展示、对已冻结候选的样本外验证展示（不反向调参）；#405 历史草案曾写「ξ 阈值迷雾票在此窗」，#456 已将 `local_screen_abs_ir_v1` 的筛选/去重窗口**终裁固定为 `dev_repro`**，`selection` 只作验证展示，以 #456 为准 |
| `holdout` | 封存样本外测试窗 | `"2022-01-04"` | 运行时 `as_of_trade_date`（解析为具体最近已收盘共同交易日并落固定字符串） | 默认封存，受 §4.13 账本纯函数状态机强约束 |

- 所有 JSON/Manifest/账本日期统一 ISO `YYYY-MM-DD`（交易日索引偏移 `idx()` 仅内部计算）。`by_sample_split` 按上述三 key 输出，另附 `by_year`（非 Holdout 年份每个自然年同构摘要；解封验收报告中 Holdout 年份单列并标 `unsealed_once`）。
- **标签实现日边界**：评估窗口按**暴露日 `s`** 划分时，前瞻收益实现终点 `realized_end_trade_date` 若越过 `holdout.start`（`>= "2022-01-04"`）或超出非 Holdout 输入快照最大日期，该行 `R` 必须置 `NaN` 并计边界剔除（#455 对 `selection` 各 `d` 分别剔除末端 2/3/4/5/6 个暴露日即此规则）。`dev_repro` 末端 `2017-04-28` 暴露日的收益实现落在 2017 年 5 月初非 Holdout 交易日（属允许非 Holdout 实现，报告同时可给 `realized_end <= window.end` 封顶对照）。非 Holdout 专用运行的请求区间、筛选区间或评估区间若与 `holdout` 相交，一律拒绝执行并报 `holdout_sealed`（非仅警告）。
- **输入面板物理含 Holdout 行情时的加载层硬截断**：外部 staging 可能物理包含 `>=2022-01-04` 的行情行。在 Holdout `sealed`（或无合法 `unseal_id`）模式下，`research` 与 `apply` 的数据加载器必须只把 `trade_date < "2022-01-04"` 的行加载进研究计算内存（行业/ Universe 标签截面计算同样禁对 `>=holdout.start` 截面做评估），并在加载完成后断言 `max_loaded_trade_date < "2022-01-04"`（运行回测持有期收益也不得用 `>=holdout.start` 收盘/open 估值，除非已合法解封授权）；报告与 receipt 落 `input_max_date_loaded` 证明未读取 Holdout 标签。
- **报告原窗对拍说明（头部固定披露）**：原报告研究窗 `2010-01`–`2017-04`、策略回测窗 `2012-01`–`2017-04`；本地因 #400 不追 `2010-01-04` 采用 `dev_repro = 2012-01-04`–`2017-04-28` 作报告原窗对拍段，且联合 `T=250` 合成 IC 实际起点受 `first_predictable_trade_date` 顺延，因此表 7/8/9/10/11/13 是**同方法论对拍而非逐点同区间复刻**。

#### 4.9.2 `universe_disclosure` 字段（`metrics.json.universe_disclosure` 与报告头部强制输出）

| 字段 | 类型 | 规则 |
|---|---|---|
| `universe_rule_version` | string | 首版 `"hs_a_non_st_bj_excl_pit_sw_v1"` |
| `universe_includes_delisted` | boolean | 本次输入面板是否实际并入在市历史退市股（由输入快照实测成分判定，不只抄目标声明；与 Manifest 目标声明不符时在头部警告披露） |
| `delisted_staging_ref` | object \| null | `{uri, sha256, as_of_date}`；未启用退市 staging 时为 `null` |
| `delisted_missing_ratio_by_year` | object | `{"YYYY": float}`：按官方退市名单 ∩ 当年在市区间应纳入而未出现在面板的退市股数 ÷ 当年应有在市股票基数（估计方法写 `missing_ratio_method`）；未启用退市 staging 时按 #411 冻结基线估计并标 `is_estimate_from_frozen_baseline: true` |
| `missing_stock_days_estimate` | integer \| null | 缺失在市 stock-days 估计（有逐日名单比对时填精确计数并标 `is_estimate=false`） |
| `missing_stock_days_basis` | string enum | `"exact_daily_listing_compare"` 或 `"frozen_baseline_estimate"` |
| `n_stocks_by_year` | object | `{"YYYY": avg_cross_section_n}`（当年截面股票数均值，值为数值；年末在市股票数放入 `by_year` 年度摘要块内，不改本字段数值类型） |
| `bj_excluded_count` | integer | 快照标的池内被排除的北交所代码数（`int`）；逐日北交所排除 stock-days 如需展示在报告说明段给出，不占本字段 |
| `suspended_excluded_stock_days` | integer | 停牌剔除 stock-days 计数 |
| `is_st_locf_share` | float | `is_st` 走 LOCF 降级的截面股票占比（无 LOCF 时 `0.0`） |
| `input_snapshot_as_of_date` | string | 输入披露快照对应的日期锚 `YYYY-MM-DD` |
| `non_pit_disclosure` | array[string] | 非 PIT 局限声明列表（至少含：qfq 锚/`m_t` 来源与是否 PIT、申万行业 `effective_date` 非文件 vintage 双时态、财报 `restatement_bias`/`version_observation_mode`、指数调样 B-a 滞后、是否使用固定公共锚研究对照） |

#### 4.9.3 报告固定小节与强制文案（`report.md`）

`report.md` 必须包含固定小节标题 **「Universe 与幸存者偏差披露」**，并在头部披露块出现、`metrics.json` 记 `survivorship_footer_present: true`（Schema 已 `const: true`）；机检断言正文含该标题与相应条件禁语句。

- 当 `universe_includes_delisted == false` 时，报告头部、Top-N 表下方与 IC/IR 结论段旁必须显式出现：
  > **「剔除已退市股使纯多头反转类结论偏乐观（2012–2015 截面缺失约 7%–9.2%）」**

  并附 #411 §5.5 标准页脚核心句（字面保留；快照数字绑定本次 `universe_disclosure`，若引 #411 基线数字注明「引自 #411 2026-12-23 冻结基线快照估计」）：
  - 「**当前存活 Universe 近似回测**」
  - 「对短周期反转/超跌多头 Top-N 的超额收益、IC/IR 与回撤指标方向性偏乐观，对动量类多空 `Top−Bottom` 价差方向偏压缩」
  - 「本结果**不得表述为无幸存者偏差的全 A 历史检验**」
  - 中证500 `000905` 点位序列本身无缺口但基准成分/权重代理与滞后漂移局限另行披露的说明。

- 当 `universe_includes_delisted == true` 时，首句替换为：
  > 「本结果已并入退市 staging 快照 `<delisted_staging_ref.sha256>` 覆盖的在市历史退市股；按当前可核对名单估计的残余年度缺失比例与缺失 stock-days 见 `universe_disclosure`。本结果在 Universe 层面较纯存活样本更接近历史在市 A 股池，但仍非严格双时态 PIT（行业 vintage、非 PIT qfq 锚、外部财务重述与摘牌残值假设限制见下），不得表述为完全无偏的 PIT 全 A 历史检验。」
  若任一残余 `delisted_missing_ratio_by_year` 非零，必须列出最大年度缺失率与对应年份，不得省略。

### 4.10 研究报告工件目录、`metrics.json` v2、Parquet 契约与独立重算

#### 4.10.1 目录内部结构（物理父路径 `<store_root>/reports/<run_id>/` 由 #406 定）

```text
<report_dir>/
├── report.md
├── metrics.json                        # schema_version = "factor_research_report/v2"
├── series/                             # Parquet 为唯一权威主契约（CSV 仅用户显式要求时导同名便捷副本，不作复核输入）
│   ├── factor_returns_daily.parquet
│   ├── alpha_ic_daily.parquet
│   ├── topn_ic_daily.parquet
│   ├── factor_autocorr_daily.parquet
│   ├── factor_return_corr_matrix.parquet
│   └── ap_aux_ic_daily.parquet         # 有 AP ic_only 对照时必存在；未运行 AP 时 metrics 记 null 且不产空文件
├── html/                               # 仅开启 quantile_html 时生成（AP 4 子 sheet HTML 与索引）；主口径复核不依赖 html/
└── run_manifest_ref.json               # {path, sha256} 指向 runs/<run_id>/run_manifest.json
```

- Parquet 主键与必需列契约（所有文件推荐 `trade_date` 用 `date32`、收益/IR/相关 `float64`、计数 `int64`；因子残差派生文件行级或 key-value metadata 必带 `factor_set_manifest_hash`、`formula_version`、`input_data_version`、`residual_scale_mode`）：

| 文件 | 主键（唯一约束） | 必需列（`*` 可空，其余非空） |
|---|---|---|
| `factor_returns_daily.parquet` | `(trade_date, factor_id, horizon_d, return_price_basis, residual_scale_mode)` | `trade_date`（暴露日 `s`）、`factor_id`、`horizon_d: int32`、`return_price_basis`、`residual_scale_mode`、`winsorize_mean_3sd: bool`、`f_k: double*`（Step2 单因子斜率）、`realized_end_trade_date: date`、`n_cross_section: int64`、`skip_reason: string*`（无效原因码）+ 自描述 4 元组列或 KV metadata |
| `alpha_ic_daily.parquet` | `(trade_date, model_kind, horizon_d, return_price_basis, residual_scale_mode)` | `trade_date`（评估暴露日 `t0`）、`model_kind`（`"full_set_joint"`）、`factor_set_manifest_hash`、`horizon_d: int32`、`return_price_basis`、`residual_scale_mode`、`ic_pearson: double*`、`ic_spearman_aux: double*`、`n_ic_cross_section: int64`、`realized_end_trade_date: date`（最新纳入收益槽实现终点或本次 IC 标签实现终点，契约明确：**IC 标签对应事后收益终点日期**，供审计检查标签实现日；另附 `window_earliest_exposure_date: date*`、`valid_factor_return_days: int64*`、`window_calendar_span: int64*`、`warmup_status: string`（`"ready"` 或 `"warmup_incomplete"`，研究序列历史行允许写 `"ok"` 作兼容别名但统一首版写 `"ready"`/`"warmup_incomplete"`；Schema 校验只查存在性） |
| `topn_ic_daily.parquet` | `(trade_date, curve_kind, sort_key, horizon_d, factor_count, factor_set_manifest_hash)` | `trade_date`、`curve_kind`（`report_insample_topn`/`rolling_topn`）、`sort_key`（`factor_ir_report`/`abs_factor_ir_report`）、`horizon_d: int32`、`factor_count: int32`、`return_price_basis`、`residual_scale_mode`、`ic_pearson: double*`、`n_ic_cross_section: int64`、`selected_factor_ids_json: string*`（当期入选 ID 有序 JSON 数组字符串） |
| `factor_autocorr_daily.parquet` | `(trade_date, factor_id, lag_bars, source)` | `trade_date`、`factor_id`、`lag_bars: int32`、`source`（`"self_research_average_rank"` 或 AP 对照 `"ap_dense_rank"`，分组统计禁混均值）、`rank_autocorr: double*`、`n_common_stocks: int64` |
| `factor_return_corr_matrix.parquet` | `(factor_id, peer_factor_id, horizon_d, residual_scale_mode)` | `factor_id`、`peer_factor_id`、`horizon_d: int32`、`residual_scale_mode`、`corr: double*`、`n_overlap: int64`、`valid: bool` |
| `ap_aux_ic_daily.parquet`（可选存在） | `(trade_date, factor_id, horizon_d, metric_kind, source)` | `trade_date`（标签日期原值保留）、`factor_id`、`horizon_d: int32`、`metric_kind`（`"rank_ic"`/`"ic"`/`"autocorr_dense_rank"`）、`value: double*`、`source`（`"alphapurify_ic_only"`/`"self_research"`）；另建议列 `signal_trade_date: date*` 记录换算后的信号暴露日供对齐审计（在 Schema 契约文档列明） |

> 上表 `alpha_ic_daily` 的 `warmup_status` 枚举统一固定为 `"ready"` / `"warmup_incomplete"`（与 #408 窗口函数返回值一致；#405 早期文字写 `"ok"`，#408 定稿写 `"ready"`，以后出值者为准并在单测固定）。

#### 4.10.2 `metrics.json` 顶层结构（`schema_version = "factor_research_report/v2"`）

**正式机器可校验基线 = 本蓝本 `factor-research-report-v2.schema.json`**（所有非有限浮点 NaN/±inf 一律序列化为 JSON `null` 并配原因字段，禁非标准 `NaN`/`Infinity` 字面量；日期 `YYYY-MM-DD`）：

```text
schema_version: "factor_research_report/v2"
report_id, created_at (ISO-8601)
report_kind: "single_factor" | "factor_set_research" | "holdout_acceptance" | "broken_audit"
identity: {factor_set_id, factor_set_version, factor_set_manifest_hash, approval_status_snapshot,
           formula_version, formula_set_hash, op_semantics_version, risk_model_version,
           universe_rule_version, input_data_version, research_config_hash, residual_scale_mode, winsorize_mean_3sd}
time_and_sample_contract: {return_price_basis_primary:"next_open_to_next_open", return_price_basis_secondary:"close_to_close",
           execution_lag_open_bars:1, holding_bars_primary:2, d_main:2, single_factor_horizons:[1,2,3,4,5],
           min_cross_section_n, min_joint_residual_df, factor_return_lookback_T, warmup_max_missing_slots,
           step1_neutralization_matrix:"X_industry_39", rebalance_phase_anchor_date,
           factor_ids_evaluated[], n_factors_evaluated, sample_windows{dev_repro, selection, holdout},
           as_of_trade_date, full_joint_factor_return_start, first_predictable_trade_date,
           window_calendar_span, valid_factor_return_days}   # 后两者为末信号日整数或 null（§4.3 定稿）
holdout: §4.13.4 全部 12 字段（禁 {}）
universe_disclosure: §4.9.2 全部 12 字段（禁 {}）
survivorship_footer_present: true
ap_consistency_status: "ok" | "warning_unexplained" | "not_run"
by_sample_split:
  dev_repro: SampleSplitBlock
  selection: SampleSplitBlock
  holdout: SampleSplitBlock（仅合法引用/授权解封时）或封存占位 {window_start, window_end, holdout_state:"sealed", metrics_included:false}
  # SampleSplitBlock 7 键闭包（additionalProperties:false）：
  # single_factor[], alpha_model{}, report_literal_comparison{}（dev_repro 必含对象）, inference_robust{},
  # topn[], corr_distribution{}, auxiliary{}（含 ap_ic_only / 可选 preprocess_sensitivity / quantile_html 字段与 skipped_reason；
  # 禁止 exposure_attribution 键；auxiliary 内 auxiliary:true 标记）
by_year: {"YYYY": 摘要}（非 Holdout 年；解封报告 Holdout 年单列标 unsealed_once）
single_factor_table_reference: {report_table7_ann, report_table8_ir, report_table9_ic, report_table9_tstat,
           report_table9_win_rate, report_table10（参考数组放本对象嵌套 table10_ref，Schema 对该对象开放 properties）,
           report_fig20_mean_corr:-0.0057, report_fig20_abs_corr_lt_0_1:0.94}
provenance_and_audit:
  {input_files:[{path,sha256,rows}], run_manifest_ref:{path,sha256}|null, alphapurify_lock|null,
   ap_source_override:string|null, cost_assumptions_ap_quantile|null,
   series_files:[{path,sha256,rows,primary_key:[]}], recompute_check:{performed:true, method,
   max_abs_diff_factor_ir_report, max_abs_diff_model_ic_mean, max_abs_diff_model_ic_tstat,
   max_abs_diff_win_rate, tolerance:1e-10, passed}}
```

占位一致性：`by_sample_split.holdout` 封存占位分支的 `holdout_state` 允许 `"sealed"`、`"unsealed_once"`、`"broken"`（如实填写账本推导出的全局状态）且 `metrics_included` 恒 `false`；校验器交叉规则强制 `holdout.holdout_metrics_included == false` 时必须使用该占位分支（`metrics_included=false`），从而 `unsealed_once` 下其他未获授权清单的报告以 `metrics_included=false` 占位并写 `global_holdout_state_note`，不会误放真实指标。

#### 4.10.3 `report.md` 强制章节顺序与 `recompute_check`

1. **头部披露块**（Markdown 表或 YAML front matter，键名与 `metrics.json` 对应）：标识与哈希（`schema_version`/`report_id`/`created_at`/`factor_set_id`/`factor_set_version`/`factor_set_manifest_hash`（跨文件引用统一称此名，注明即清单 `manifest_hash`）/`approval_status` 快照/`formula_version`/`formula_set_hash`/`risk_model_version`/`universe_rule_version`/`input_data_version`/`research_config_hash`）、口径参数快照（`return_price_basis`、`execution_lag_open_bars=1`、`holding_bars` 主 2、`d_main=2` 与 `d=1` 对拍、单因子 `d=1..5`、`residual_scale_mode` 与 `winsorize_mean_3sd`、`min_cross_section_n=250`、`min_joint_residual_df=100`、`factor_return_lookback_T=250`、`warmup_max_missing_slots`、**`step1_neutralization_matrix="X_industry_39"` 及行业正交非风格正交说明**、`rebalance_phase_anchor_date`、递推语境写 `recursion.anchor_date`）、样本窗与实际起点（`full_joint_factor_return_start`/`first_predictable_trade_date`/`as_of_trade_date`）、Holdout 块（§4.13 字段原样置顶，`broken` 时加粗红字式引用块披露「Holdout 已破封，不再构成未触碰样本外证据」）、Universe 与覆盖摘要、`ap_consistency_status`、非 PIT/qfq 锚水位/`is_st` LOCF 占比/价格尺度政策与 27 DELTA as-of-t 说明（若跑在 `P_common` 研究对照轨须大字标非 `input_base_400_v1` 正式物化口径）与「非投资建议」声明；若 `local_screened` 或非默认清单须首屏大字标非默认候选。
2. **报告对齐主口径章**：单因子 Factor Return/IR `d=1..5` 表（含 `IR_report` 与 `IR_std`、样本天数与跳过原因计数）；`dev_repro` 与报告表 7/8 参考值并排表（`report_literal_raw_resid` 对照块并置）与「不承诺复刻」声明；Alpha Model IC 表（`d_main=2` 主行 + `d=1` 对拍行 `IC 均值/标准差/TStat/胜率/T_obs`）；Top-N 表（表 10 格式 + `ic_win_rate` + `report_insample_topn` 与 `rolling_topn` 分开展示）；因子收益两两相关分布（均值、`|corr|<0.1` 占比、直方图与 `-0.0057 / 94%` 对拍）。
3. **独立稳健推断并列章**：HAC 双带宽 t/p、全相位非重叠 t 摘要、BH 双族 q 与参考标签，明确标「报告对齐值主复现与排序；稳健推断并列参考，不作单一硬门禁（本地候选硬门禁仅见 `local_screen_abs_ir_v1` 规则段）」。
4. **口径分层表 + 辅助研究章**：先给 #406 要求的五行口径分层表（① 报告主裁决（自研行业正交 Pearson/f_k/IR）② 自研对照（RankIC/自相关/raw_resid/close 对照）③ AP `ic_only` ④ AP `preprocess_sensitivity` ⑤ AP `quantile_html`），再依次列辅助表、`ap_consistency_status` 与差异解释（`discrepancy_reason != "none"` 逐条解释）、行业 IC 表、`preprocess_sensitivity`（`mad` 1.4826 披露）与候选分层 HTML 相对链接（带 `research_diagnostic_only_not_lp_nav` 水印声明）。非 PIT/退市对分层影响的说明引用 #411 方向矩阵。
5. **分年度结果章**：`by_year` 主口径与辅助摘要（非 Holdout 区间；解封报告 Holdout 年单列标 `unsealed_once`）。
6. **Universe 与幸存者偏差披露（固定小节与条件文案）+ 工件索引**（每个 Parquet 相对路径、行数、SHA256）+ **独立重算校验结论**。

**研究报告 `recompute_check`（每次正式报告必做）**：从刚写出的 `series/*.parquet` 重新读取序列，用**独立聚合代码路径**（不复用计算期内存聚合结果对象）重算 `factor_ir_report`、`model_ic_mean`、`model_ic_tstat_report`、`model_ic_win_rate` 与至少 Top-N 每 N 的 `ic_tstat`，与 `metrics.json` 写入标量逐项比对；默认绝对容差 `tolerance = 1e-10`（写入字段固定 `1e-10`）。全过写 `passed: true` 与各 `max_abs_diff_*`；任一超差或 `recompute_check` 未完成即 `passed: false`，本次报告判无效（不原子 rename 发布，CLI 非零退出，拒绝作 `gate_metrics_snapshot_ref` 证据）。CSV 可选副本不参与重算。


### 4.11 Factor Set Manifest Schema（`factor_set_manifest/v1`，含 #408 修订终稿）

**实现直接采用**本蓝本 [`factor-set-manifest-v1.schema.json`](../schemas/factor-set-manifest-v1.schema.json)（Draft 2020-12，`check_schema` 已过）。因 v1 无产品实现产物，#408 修订直接并入首版契约：顶层 **34 个键全部 `required`**、`additionalProperties: false`；`selection` 5 键、`approval` 4 键、`external_input_binding` 5 键、`style_snapshot_ref` 2 键全部 `required` 且子对象闭包。所有带默认值的字段显式写出（`null` 或 `[]`），**禁止省略字段**，消除「省略 vs null」哈希二义。

#### 4.11.1 完整字段表与哈希归属

| # | 字段路径 | JSON 类型 | 默认 / 约束 | 计入 `manifest_hash` |
|---|---|---|---|---|
| 1 | `schema_version` | string | const `"factor_set_manifest/v1"` | 是 |
| 1 | `factor_set_id` | string | 非空（如 `"report191"`、`"report190_no_a30_dev"`、`"local_screened_absir1p2_xi0p5"`） | 是 |
| 1 | `factor_set_version` | string | SemVer `^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$`（如 `"1.0.0"`） | 是 |
| 2 | `factor_ids` | array[string] | `minItems:1`、`uniqueItems:true`，元素 `^Alpha([1-9]|[1-9][0-9]|1[0-8][0-9]|19[01])$`；**按数字编号升序**（数组顺序不携带 IR 排名） | 是（排序规范化后） |
| 2 | `excluded_factors` | array[string] | 显式写出（默认 `[]`）；同元素规则、`uniqueItems:true`，与 `factor_ids` 不相交；`report191` 时 `maxItems:0` | 是 |
| 2 | `exclusion_reason` | string \| null | 显式写出（默认 `null`）；`excluded_factors` 非空时必须非空 string，空数组时强制为 `null`（加载器检查） | 是 |
| 2 | `selection` | object | 闭包 5 键全必填（下 5 行） | 是 |
| 2.1 | `selection.selection_source` | string enum | `"report191"` / `"local_ir_topn"` / `"local_screened"` | 是 |
| 2.2 | `selection.screening_window` | object \| null | 非 null 时闭包 `{start, end}`（ISO `YYYY-MM-DD`）；`report191` 必须 `null`；本地筛选必填且机检 `start >= "2012-01-04"`、`end <= "2021-12-31"` 且 `start <= end` | 是 |
| 2.3 | `selection.random_seed` | integer \| null | 默认 `null`；确定性规则填 `null` | 是 |
| 2.4 | `selection.selection_rule_version` | string \| null | 默认 `null`；`local_screened` 时必填非空；`report191` 为 `null` | 是 |
| 2.5 | `selection.evaluated_metrics_note` | string \| null | 默认 `null`；规则参数人类可读摘要（不得含未授权 Holdout 指标） | 是 |
| 3 | `formula_version` | string | 非空，首版 `"gtja191_v1"` | 是 |
| 3 | `formula_set_hash` | string | `^sha256:[0-9a-f]{64}$`，`gtja191_v1` 固定 `sha256:9c7ff72b8d09c61914092e32750ae2f732138dbcc35fbf0cd5519a8b9eae9682` | 是 |
| 3 | `op_semantics_version` | string | 首版 `"ops_v1"` | 是 |
| 3 | `operator_config` | object | 冻结 `operator_config` 完整快照；加载器与 `formula_version` 注册表快照深度相等校验 | 是 |
| 4 | `recursion` | object | 闭包 6 键全必填：`init_value, anchor_date, schedule, per_stock_first_valid_init, suspension_policy, materialization`；与 #402 `recursion_config` 一致 | 是 |
| 4 | `filter_history_start` | string | ISO `YYYY-MM-DD`，首版 `"2010-12-22"`，必须与 `operator_config.FILTER.history_start` 字符串完全相等 | 是 |
| 5 | `external_input_binding` | object | 闭包 5 键全必填（下 5 行） | 是 |
| 5.1 | `external_input_binding.bench_index_code` | string | 6 位数字串，固定 `"000905"`（Alpha `BENCH_*` 与业绩/LP 基准） | 是 |
| 5.2 | `external_input_binding.beta_market_index_code` | string | 6 位数字串，固定 `"000300"`（风险模型 BETA 市场腿） | 是 |
| 5.3 | `external_input_binding.ff_spec_version` | string | 首版 `"ff3_classic_bm_v1"` | 是 |
| 5.4 | `external_input_binding.ff_params_hash` | string | `"sha256:..."`，#404 FF 参数载荷 canonical JSON 哈希（首次物化前冻结） | 是 |
| 5.5 | `external_input_binding.ff_parquet_sha256` | string | `"sha256:..."`，FF **不可变基线前缀分段**文件 SHA256（首次物化前冻结；后续交易日新增 FF 写新不可变分段并在 Run Manifest 记录本次消费的全部段哈希，前缀文件哈希不改；改 FF 规格/基准身份升 `formula_version`） | 是 |
| 6 | `industry_columns` | array[string] | `const` 等于固定 39 列有序数组（38 申万一级升序 + `"UNKNOWN"`，完整数组见 §3.4/Schema） | 是 |
| 7 | `risk_model_version` | string | 默认 `"cne5_avail_report14_v1"` | 是 |
| 7 | `style_columns` | array[string] | `uniqueItems:true`；默认固定 9 元素有序 `["Beta","Momentum","Size","Earnings_Yield","Volatility","Growth","Value","Leverage","Liquidity"]`（与 `risk_model_version` 预设一致） | 是 |
| 7 | `style_snapshot_ref` | object | 闭包 `{uri: string(minLength 1), sha256: "sha256:..."}`；被引 JSON `schema` 与两阶段规则见 C3/ADR 0043 | 是 |
| 8 | `residual_scale_mode` | string enum | `"spec_recommended_zresid"`（默认）或 `"report_literal_raw_resid"` | 是 |
| 8 | `min_cross_section_n` | integer | `minimum:30`，默认 `250` | 是 |
| 8 | `min_joint_residual_df` | integer | `minimum:1`，默认 `100` | 是 |
| 8 | `factor_return_lookback_T` | integer | `minimum:1`，默认 `250` | 是 |
| 8 | **`warmup_max_missing_slots`** | integer | **`minimum:0`，默认 `20`（#408 新增 required 字段）**，记 `K_max` | 是 |
| 8 | `execution_lag_open_bars` | integer | `minimum:1`，主口径 `1`（Schema 拒绝 `0`） | 是 |
| 8 | `holding_bars` | integer | `minimum:1`，默认 `2` | 是 |
| 8 | `rebalance_phase_anchor_date` | string | ISO 交易日日期，默认 `"2012-01-04"`（替代含糊顶层 `anchor_date`） | 是 |
| 8 | `research_config_hash` | string | 必填计算值 `^sha256:[0-9a-f]{64}$`，加载器重算校验 | 是（字段本身也入外层哈希） |
| 9 | `universe_rule_version` | string | 首版 `"hs_a_non_st_bj_excl_pit_sw_v1"` | 是 |
| 9 | `universe_includes_delisted` | boolean | 必填目标声明；运行时实测核对报告 `universe_includes_delisted` 并在不符时警告披露 | 是 |
| 9 | `delisted_staging_ref` | object \| null | 默认 `null`；非 null 时闭包 `{uri, sha256, as_of_date}`（`as_of_date` 为 ISO 日期）；`universe_includes_delisted=true` 时必填非 null | 是 |
| 10 | `external_input_status` | string enum | `"ready"` 或 `"blocked_on_external_input"`（快照状态；运行入口每次实时复核 staging，不盲信缓存） | 是 |
| 10 | `gate_metrics_snapshot_ref` | object \| null | 默认 `null`；非 null 时闭包 `{uri, sha256, evaluated_window: {start, end}, excluded_holdout: true}`（`excluded_holdout` const `true`，机检 `evaluated_window.end <= "2021-12-31"`） | 是 |
| 11 | `approval` | object | 闭包 4 键全必填（下 4 行）；可变审批块 | **整块不计入** |
| 11.1 | `approval.status` | string enum | `"draft"`（默认）/ `"candidate"` / `"approved_default"` | 否 |
| 11.2 | `approval.approved_by` | string \| null | 默认 `null`；`status != "draft"` 时 Schema 要求 `type: string, minLength:1` | 否 |
| 11.3 | `approval.approved_at` | string \| null | 默认 `null`；`status != "draft"` 时必填非空 ISO-8601 时间戳 | 否 |
| 11.4 | `approval.approval_note` | string \| null | 默认 `null`；审批备注或 issue 链接 | 否 |
| 12 | `manifest_hash` | string | `^sha256:[0-9a-f]{64}$` | 自身排除 |

**补充不变量与哈希公式（加载器强制）**：

1. `manifest_hash`：`H = copy(D)` 去掉顶层 `approval` 与 `manifest_hash`，`H["factor_ids"]` 按数字编号升序，`json.dumps(H, ensure_ascii=False, sort_keys=True, separators=(',',':'), allow_nan=False)` UTF-8 SHA256，写 `"sha256:" + hex`。改 `approval` 任意字段不改 `manifest_hash`。
2. `research_config_hash`：对恰 12 键对象 `{residual_scale_mode, winsorize_mean_3sd, min_cross_section_n, min_joint_residual_df, factor_return_lookback_T, warmup_max_missing_slots, execution_lag_open_bars, holding_bars, rebalance_phase_anchor_date, industry_columns, risk_model_version, style_columns}` 做同规则 canonical SHA256，其中 `winsorize_mean_3sd = (residual_scale_mode == "spec_recommended_zresid")` 派生（顶层无需另存该布尔字段）。`warmup_max_missing_slots` 变化会传导至 `research_config_hash` → `manifest_hash` 与 Holdout 授权哈希一致性校验，防换窗口规则洗白。
3. **禁方向乘子**：全层 `additionalProperties:false` 加递归键扫描，禁止 `sign`、`direction`、`direction_multiplier`、`direction_overrides`。方向由冻结公式 AST 与合成 `μ̂f_k` 原值符号表达；某因子方向不符预期只能在筛选阶段不入选，不能在 Manifest 层翻转。
4. **`report191` 身份双向不变量**：`factor_set_id == "report191"` 时必须 `factor_ids` 恰为 1..191 全部规范 ID、`excluded_factors == []`、`exclusion_reason == null`、`selection_source == "report191"`、`screening_window == null`。190 子集须独立命名（如 `report190_no_a30_dev`）、`excluded_factors: ["Alpha30"]`、非空 `exclusion_reason` 且 `approval.status != "approved_default"`。`selection_source` 闭集三选一使过渡外源剔除子集统一落 `"local_screened"` + 版本化排除规则名（如 `selection_rule_version = "external_input_exclusion_v1"`，常量表注明不做 IR/ξ 筛选仅按外源就绪排除 Alpha30，`screening_window` 填对应非 Holdout 评估窗口并在 `evaluated_metrics_note` 说明），不虚构新枚举。
5. **不存冗余布尔 `approved_default`**：只用 `approval.status` 三态；「#404 的 `approved_default=true`」等价于 `approval.status == "approved_default"`。全局默认缺省入口由注册表 `approved_default.json` 保证最多一个。
6. **`approved_default` 必要门禁**（全部机检通过才准置位）：① `external_input_status == "ready"`（A30 FF staging 就绪，运行时仍实时复核）；② `report191` 身份成立（或未来非 `report191` 候选集过完整门禁并**经用户另行显式批准**切默认；`excluded_factors` 非空时 `exclusion_reason` 不得为 `ff_staging_not_ready`/`blocked_on_external_input` 等临时不可用原因）；③ `gate_metrics_snapshot_ref` 非空、`excluded_holdout == true`、`evaluated_window.end <= "2021-12-31"` 且引用文件 SHA256 核验通过；④ `style_snapshot_ref` 解析为 `x_style_payload_index/v1` 已物化索引且全部段文件 SHA256 核验通过（C3）；⑤ 目标 Holdout 账本推导 `holdout_state != "broken"`（若 `unsealed_once`，须在 `approval_note` 显式说明未读取破封指标或附专门默认切换决策链接）。注意：`universe_includes_delisted == true` 是 #408 `main_acceptance_passed=true` 的条件，不在 #405 Manifest 审批门禁里额外硬加。

#### 4.11.2 注册表、审计与默认指针（#406）

- **配方落盘**：`<store_root>/factor_sets/<factor_set_id>/<factor_set_version>.json`。同路径已存在时，若除 `approval` 外内容哈希不同 → 拒绝覆盖（报 `factor_set_version_conflict`，要求递增 `factor_set_version`）；若配方内容一致 → 只允许通过下述审批迁移流程更新 `approval` 块。
- **审批原子迁移与审计**：在注册表排他文件锁内：原子写临时文件 + `os.replace` 更新清单的 `approval` 块（`manifest_hash` 不变），并向 `<store_root>/registry/approval_audit.jsonl` 追加一行（append-only + fsync）：`{event_seq, event_type: "approval_status_changed"|"default_pointer_updated", timestamp, actor, factor_set_id, factor_set_version, factor_set_manifest_hash, before: {status, approved_by, approved_at, approval_note}, after: {...}, reason, issue_ref}`。审计 JSONL 永久保留不清理。
- **全局唯一默认指针** `<store_root>/registry/approved_default.json`：闭包 `{factor_set_id, factor_set_version, manifest_path (相对 store_root), factor_set_manifest_hash, updated_at, approved_by, approval_note}`。在排他文件锁内先读取并完整校验目标清单（含 `check_files` 文件哈希与 Holdout 状态），通过后写临时文件 + `fsync` + `os.replace` 原子替换，再追加审计行。保证单 `<store_root>` 全局最多一个默认缺省输入；任何命令都不自行把候选写入默认指针。
- **缺省参数白名单**：仅 `--factor-set-manifest` 可显式省略并解析到 `approved_default.json`；其他输入/因子值快照引用必须显式给出或由 Run Manifest/快照内已冻结引用确定解析（禁止隐式取「目录里最新输入/快照」）。`draft`/`candidate` 只能显式传路径，产物头部与 summary 标非默认候选。

### 4.12 本地筛选规则与因子集治理（`local_screen_abs_ir_v1` · #455/#456 终裁）

#### 4.12.1 版本化常量表（不为参数改 v1 Schema）

`selection_rule_version = "local_screen_abs_ir_v1"` 的数值参数固化在版本化代码常量表（实施位置 `src/qstock_factor/domain/selection_rules.py`：`SELECTION_RULES["local_screen_abs_ir_v1"]`，只读映射），**禁止调用方传参覆盖同名版本的阈值**；改任何阈值/规则须新建 `selection_rule_version`（如 `local_screen_abs_ir_v2`）。gate 快照 `rule_parameters` 为 Schema G 锁定的 **22 个 required 键闭包对象**（`additionalProperties: false`），本蓝本 Schema G 已对固定值用 `const` 精确锁定，完整写快照 `rule_parameters` 并在 `selection.evaluated_metrics_note` 写摘要。

**不写入 `rule_parameters` 的规则上下文参数**（避免违反 22 键闭包 Schema；分别落 Manifest `selection` 与快照 `source_identity`/筛选规则代码常量上下文）：候选清单 `factor_set_id`/`factor_set_version` = `"local_screened_absir1p2_xi0p5"` / `"1.0.0"`（若按 C6 在正式 `input_base_400_v1` 重跑后成员变化，则同 `factor_set_id`、`factor_set_version` 升 `"1.1.0"`）；`selection.selection_source` / 目标 `approval.status` = `"local_screened"` / `"candidate"`（不改 `registry/approved_default.json`）；`random_seed = null`（纯确定性）；`holding_bars` / `execution_lag_open_bars` = `2` / `1`；`factor_return_lookback_T` / `rebalance_phase_anchor_date` = `250` / `"2012-01-04"`（规则上下文登记，与 Manifest 同名键一致）；单因子中性化矩阵为 `X_industry` 39 列（ADR 0043）；`exclusion_reason` 非空概括剔除规则（见 §4.12.2）。

| 参数键 | 冻结值 |
|---|---|
| `selection_rule_version` | `"local_screen_abs_ir_v1"` |
| `screening_window` | `{"start": "2012-01-04", "end": "2017-04-28"}` |
| `horizon_d` | `2` |
| `return_price_basis` | `"next_open_to_next_open"` |
| `residual_scale_mode` | `"spec_recommended_zresid"` |
| `winsorize_mean_3sd` | `true` |
| `ir_field` | `"factor_ir_report"` |
| `ir_threshold_abs` | `1.2` |
| `ir_pre_filter_rule` | `"abs(factor_ir_report(d=2)) >= 1.2"` |
| `ir_sign_rule` | `"two_sided_abs_ir_no_sign_multiplier_in_manifest"` |
| `correlation_series` | `"single_factor_residual_slope_f_k"` |
| `correlation_method` | `"pearson"` |
| `correlation_window` | `"same_as_screening_window_dev_repro"` |
| `redundancy_rule` | `"abs_corr"` |
| `xi` | `0.5` |
| `dedup_keep_rule` | `"keep candidate iff max_abs_corr_with_all_already_selected < xi (strict <)"` |
| `priority_order` | `"abs(factor_ir_report(d=2)) descending, tie-break factor numeric id ascending"` |
| `min_cross_section_n` | `250` |
| `min_joint_residual_df` | `100` |
| `min_pair_overlap_days` | `120` |
| `insufficient_overlap_pair_rule` | `"pairs with n_overlap < min_pair_overlap_days or undefined corr never trigger redundancy exclusion (0 such pairs in dev_repro d=2)"` |
| `inference_reference_policy` | `{"hard_gates":"only ir_pre_filter_rule and dedup_keep_rule; no HAC bandwidth t or p threshold is ever a hard veto gate","hac_primary":"t_hac_nw / p_hac_nw with pre-registered L = max(d-1, floor(4*(N_eff/100)^(2/9)))","hac_secondary":"t_hac_lag_dminus1 / p_hac_lag_dminus1 (L = d-1) parallel sensitivity only","nonoverlap_columns":"nonoverlap_t_median / nonoverlap_t_min / nonoverlap_t_max; cross-phase direction consistency reads min for positive-IR factors and max for negative-IR factors","bh_fdr":"bh_qvalue_within_d primary reference and bh_qvalue_global secondary reference; reference markers only (not used by local_screen_abs_ir_v1 gate)"}` |

上表 22 行第二列均为精确 JSON 冻结值（与 Schema G `const` 逐字一致）；语义备注：`ir_field` 并列说明字段 `factor_ir_std_scale = IR_report/√2` 只进报告附表，`d=1,3,4,5` 不另设门槛；相关为 `f_k` 时间序列 Pearson（非截面暴露相关、非 AP `corr_matrix`，Spearman 只作并列对照）；冗余边为 `|corr| >= ξ`、保留要求严格 `< ξ`；`n_overlap < 120` 或不可定义对不触发排除；优先级为确定性贪心前向两两非冗余（不用单链连通分量）。

`gate_metrics_snapshot_ref` 快照 `schema_version` 固定 `"local_screen_abs_ir_gate_snapshot/v1"`，结构 = 本蓝本 `local-screen-abs-ir-gate-snapshot-v1.schema.json`（12 个顶层 required 键：`schema_version, rule_parameters, source_identity, screening_window, evaluated_window, excluded_holdout, holdout_boundary_guard, counts, selected_factor_ids_by_ir_priority, selected_factor_ids_canonical, selection_out_of_sample_validation, per_factor_detail`）。`rule_parameters` 与上表一一对应（字段名完全沿用 #456 预览 JSON 的 22 键结构：`selection_rule_version, screening_window, horizon_d, return_price_basis, residual_scale_mode, winsorize_mean_3sd, ir_field, ir_threshold_abs, ir_pre_filter_rule, ir_sign_rule, correlation_series, correlation_method, correlation_window, redundancy_rule, xi, dedup_keep_rule, priority_order, min_cross_section_n, min_joint_residual_df, min_pair_overlap_days, insufficient_overlap_pair_rule, inference_reference_policy{hard_gates, hac_primary, hac_secondary, nonoverlap_columns, bh_fdr}`）。`per_factor_detail` 恰 191 行（`factor_num` 覆盖 1..191），每行 `dev` 含 `n_eff, ir_report, ir_std_scale, mean_f, l_nw, t_hac_nw, p_hac_nw, t_hac_lag_dminus1, p_hac_lag_dminus1, bh_qvalue_within_d, m_test_within_d, bh_qvalue_global, m_test_global`（13 个 required），`nonoverlap_dev` 含 `nonoverlap_t_median, nonoverlap_t_min, nonoverlap_t_max, n_phases_valid`（`n_phases_valid <= 2`）。

**HAC / 非重叠 / BH 主辅权重（#456 终裁，消除 #405 未拍留白）**：
- 本地筛选硬门禁**只有**上述两条：`|IR_report(2)| >= 1.2` 初筛 + `|corr| < 0.5` 贪心去重。**任何单一 HAC 带宽 t/p 或 BH q 阈值永不作硬否决门禁**。
- 强制并列参照列（研究报告单因子表与门禁快照 JSON **必带**，字段 Schema 全部 required）：
  - HAC：预注册固定带宽 `L_NW = max(d-1, floor(4*(N_eff/100)^(2/9)))` 的 `t_hac_nw`/`p_hac_nw` 为主 HAC 参照，`L = d-1` 的 `t_hac_lag_dminus1`/`p_hac_lag_dminus1` 为并列敏感性参照；`L` 预注册固定落 `l_nw`，不许事后挑带宽。
  - 非重叠：`nonoverlap_t_median`/`nonoverlap_t_min`/`nonoverlap_t_max`（按 §4.5 `grid_slot % d` 相位、单相位 `>=30` 非 NaN 点计入、`std` `ddof=1`），并落 `n_phases_valid`。方向一致性读法：正 IR 看 `nonoverlap_t_min`、负 IR 看 `nonoverlap_t_max` 是否与均值同号（`d=2` 仅 2 相位，`min` 即较弱相位）。
  - BH-FDR：`bh_qvalue_within_d`（同一窗口同一 `d` 非 NaN `p_hac_nw` 族校正，族大小 `m_test_within_d`）为主参考 q，`bh_qvalue_global`（跨 `d=1..5` 全族非 NaN `p_hac_nw` 校正，族大小 `m_test_global`）为辅；仅作参考标记与布尔标签（`bh_q_within_d_lt_0_05`/`lt_0_10` 只在 metrics/报告作参考，不作门禁）。

#### 4.12.2 确定性贪心算法步骤（与 #456 逐字对应）

1. 计算 `dev_repro` 窗口内各暴露日 `s` 的单因子 Step2 `f_{k,s}(2)`（`next_open_to_next_open`、行业 39 列、`zresid`），落 `realized_end_trade_date`；按窗口归属（暴露日 `s` 在窗口内）且 `realized_end_trade_date` 不得触及/越过 Holdout 边界（`>= "2022-01-04"` 的预测实现一律不得用于非授权筛选；#455 对末端越界暴露日剔除计数，`dev_repro` 实测最大实现日 `2017-05-04` 不越界）。`holdout_boundary_guard` 记录 `max_exposure_date` 与实际使用 `max_realized_end_trade_date_used`。
2. 初筛：对每个 `k` 在有效 `f_{k,s}(2)` 序列上算 `ir_k = factor_ir_report(2)`；`|ir_k| >= 1.2` 者进入初筛通过集 `C0`（#455/#456 在 `P_common` 面板上 191 个中 156 通过、35 剔除）。`ir_k` 为 null（退化零方差）视为不通过初筛，计入 `excluded_by_ir_threshold` 并在明细标原因。
3. 预计算 `C0` 内 `f_k` 序列两两 Pearson `corr` 与 `n_overlap`：`n_overlap >= 120` 且 `corr` 有定义时记录冗余判定 `abs(corr) >= 0.5`；否则标该对为「非冗余（重叠不足/不可定义）」，不触发排除并计入 `pairs_below_min_overlap_120`（对不可定义的对单列计数或说明，不静默当负相关）。
4. 按 `(-|ir_k|, factor_num)` 排序遍历 `C0`：候选 `k` 加入结果集 `S` 当且仅当对当前 `S` 中每个已选 `j` 都不存在满足 `n_overlap >= 120` 且 `|corr(k,j)| >= 0.5` 的冗余边（即所有可判相关对均严格 `|corr| < 0.5`）；否则剔除并记录 `blocking_factor_ids` = 首次剔除该候选时已入选且与其满足冗余条件的已选因子列表（按优先级顺序）、`exclusion_stage = "abs_corr_greedy_dedup"`。初筛未过者 `exclusion_stage = "ir_abs_threshold"`。`counts` 满足恒等式：`pre_filter_ir_pass = selected + excluded_by_corr_dedup`、`pre_filter_ir_pass + excluded_by_ir_threshold = 191`。
5. 输出 Manifest 中：`factor_ids` 按数字编号升序，`excluded_factors` 按数字编号升序列出全部未入选因子且与 `factor_ids` 并集恰 191、交集为空，`exclusion_reason` 非空概括剔除规则与原因（明细在快照）。`selected_factor_ids_by_ir_priority` 按上述优先级排列，`selected_factor_ids_canonical` 按数字编号升序（两者集合相同，加载器交叉核对）。`selection_out_of_sample_validation` 记录 `selection` 窗验证展示（窗口 `end <= "2021-12-31"`，字段含 `window`, `n_selected_factors`, `validation_abs_ir_report_median` 等说明指标），**只展示不反向改 `factor_ids`**。

#### 4.12.3 入选 32 只名单、#455 关键分布与双集治理

- **#455 实测核心事实**（commit `5440b84` 及 CSV 修复提交说明，分支 `research/455-alpha191-ir-distribution`）：非 Holdout 2,431 暴露日（`dev_repro` 1,291 / `selection` 1,140）；`IR_report` 中位数 dev `d=1..5` 为 `-0.614 ~ -1.210`、sel 为 `-0.262 ~ -0.649`（`IR>0` 占比约 `41.9%–45.5%`）；固定 `r/N_valid` 下 191/191 在 10 个（窗口×d）组合全部 `N_eff > 0`，`Alpha108/115` 正常（U 内非 NaN 率 `95.16%/96.37%`）；`d=2` 两两相关 `mean corr = 0.0154`（dev）/`0.0179`（sel）、`|corr|<0.1` 占比仅 `25.19%`/`20.04%`（远低于报告图 20 的 `94%`，与固定 `P_common` 公共锚及本地残差口径有关，报告并列披露不强行凑报告值）；`Alpha50 ≡ -1 + 2*Alpha51`、`Alpha49 ≡ 1 - Alpha51` 精确镜像（`corr = ±1.0`）；单链 `abs` 簇 `ξ=0.3` 即 1 簇 191 只、`ξ=0.5` 最大簇 174，而贪心保留规模小得多。剔除 168 天 Tushare fill 后 `selection` IR 向量 Spearman `0.9958` 但均值 `|ΔIR| = 0.250`（7/191 变号），`ξ=0.5` 冗余边翻转 `1.42%`（257/18,145）——作为来源敏感性披露，不据此改参数。
- **#456 32 只候选名单**（在 `dev_repro` + `P_common` 筛选面板上按上述规则产出；总数 32 = 20 正 dev IR + 12 负 dev IR；剔除 159 = 35 初筛 + 124 去重）：
  - 正 IR 20 只：`Alpha1, Alpha5, Alpha7, Alpha15, Alpha38, Alpha42, Alpha85, Alpha98, Alpha99, Alpha101, Alpha113, Alpha114, Alpha130, Alpha154, Alpha165, Alpha170, Alpha180, Alpha183, Alpha184, Alpha190`
  - 负 IR 12 只（方向由 `mean(f_k)` 原值自带）：`Alpha11, Alpha13, Alpha52, Alpha76, Alpha80, Alpha109, Alpha143, Alpha146, Alpha150, Alpha152, Alpha173, Alpha182`
  - 验证窗 `selection` 展示（非调参结果）：32 只 `|IR_report(2)|` 中位数 `3.297`；`24/32` 在验证窗自身达 `BH q_within(d=2) < 0.05`；验证窗子集内两两最大 `|corr| = 0.730`（跨窗漂移，只披露不重筛）；仅用 dev 均值方向权重的 `f_k` 收益层简单合成对照（非 LP、未扣费、无组合约束）dev `IR_report ≈ 13.57`（共同日 1029）、验证窗 `≈ 8.00`（共同日 1137），**严禁当实盘净值夏普解读**（`IR_report(2)` 本身是截面因子收益斜率的年化信息比率，不是扣费后 LP 净值夏普）。
- **双集并存与默认不动**：`report191` 保持唯一 `approval.status = "approved_default"` 默认因子集，绝不自动切换；本地筛选集用独立 `factor_set_id`（首份 `"local_screened_absir1p2_xi0p5"`）与 `approval.status = "candidate"` 写 `<store_root>/factor_sets/local_screened_absir1p2_xi0p5/...` 并记 `approval_audit.jsonl`，**不改 `registry/approved_default.json`**。未来切默认须另行用户显式拍板并满足 §4.11 `approved_default` 全部门禁。
- **#456 预览工件的正式迁移规则（C5 的具体落地）**：预览分支 `research/455-alpha191-ir-distribution` commit `14f52d93dc55a8902018b4b47f5f05d84ad8cc72` 中：
  - 预览 Manifest `manifest_hash = sha256:5f3eb89da6e52344c7c55e96f764b4dc30a54799456068a643d449f827d6449f`（本蓝本复算确认与不含 `warmup_max_missing_slots` 的旧载荷一致）；补 `warmup_max_missing_slots=20` 并仅重算哈希的中间态 `manifest_hash` 为 `sha256:cf4c3fb245013381c5b363d734c254b63a81a2ab2a2be0b4c4d30a418a46fa7b`（`research_config_hash = sha256:c4324b40cf2822fb57f2d910067fd41dbbceedcf1d798aef31683cd6765be2e9`）。该中间态哈希仅供测试核对迁移函数，**正式注册时还会因补齐 gate 快照与 Store 内引用而改变**，实施票不得硬编码它当正式哈希。
  - 预览 gate 快照文件 SHA256 = `sha256:39365f93479cc885c7afdc58b6cf5996ac30ec599c21c4a940073fdf80ae565a`；其 191 行 `dev` 缺 `bh_qvalue_global`、`m_test_global`、`m_test_within_d`（本蓝本审计 573 个 Schema 缺键错误，跨字段仅剩 `m_test_within_d` 为 None 的连带报错）。
  - 正式注册步骤：① 从同一输入快照与正式价格尺度策略（§0 C6）在 `dev_repro` 重算 `f_k(d=2)` 与跨 `d=1..5` 的 `p_hac_nw` → 按 §4.12.2 重跑贪心筛选并生成正式 gate 快照（补齐三列且通过快照 Schema）；② 比较入选集合与上述 32 只是否完全一致：一致则沿用 `local_screened_absir1p2_xi0p5` / `"1.0.0"`，不一致按 C6 升 `factor_set_version` `"1.1.0"` 并在 `approval_note` 记录差异；③ 填 `warmup_max_missing_slots`、真实 `style_snapshot_ref` 文件 SHA256、真实 `gate_metrics_snapshot_ref` 文件 SHA256 与 `evaluated_window`、`delisted_staging_ref` 后重算两个哈希并通过全部跨字段校验。候选集 `style_snapshot_ref` 在仅研究筛选未物化 `X_style` 时可指规格绑定索引（`candidate` 合法）；申请 `approved_default` 前必须物化全量 `X_style` Parquet 并替换为 `x_style_payload_index/v1` 引用。

### 4.13 Holdout 封存账本与状态机（`sealed / unsealed_once / broken`）

#### 4.13.1 物理账本与事件类型（`ledgers/holdout_ledger.jsonl`）

- 物理路径 `<store_root>/ledgers/holdout_ledger.jsonl`，**append-only JSONL**：单写者排他文件锁（`fcntl.flock` LOCK_EX），只追加不改历史行，每次写后 `os.fsync`；`event_seq` 从 1 开始严格连续递增（加载时校验无断号、无重复 seq，不符即账本完整性错误 `ledger_integrity_error` 拒绝运行）。每次读取/追加后重算全文件字节 SHA256 供报告记录 `holdout_ledger_sha256`。账本与 `approval_audit.jsonl` **永久保留、绝不清理**。
- 每条事件带 `holdout_window: {"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}`（闭区间）。推导某目标窗口状态时，**凡事件窗口与目标窗口存在日期区间交集（overlap）即视为触碰同一 Holdout 域参与判定**（防把起点后移一天「重划 Holdout」洗白）。
- 公共必填字段（全部事件）：`event_seq`（int）、`event_type`（enum）、`unseal_id`（string，UUID/全局唯一）、`holdout_window`（`{start, end}`）、`factor_set_manifest_hash`（`"sha256:..."`）、`research_config_hash`（`"sha256:..."`）、`created_at`（ISO-8601）、`run_id`（string）。事件 JSON 也 `additionalProperties:false` 按 `event_type` 校验：

| `event_type` | 附加必填字段与约束 | 语义 |
|---|---|---|
| `unseal_granted` | `approved_by`（非空 string）、`approved_at`（ISO-8601 string）、`approval_issue`（string 或 null，审批来源链接） | 一次解封授权；生成唯一 `unseal_id`。一个 Holdout 域最多 1 条（重授权即 `broken`）。**授权只能由用户本人显式批准后经管理 CLI/专用入口写入**（见下节），`research`/`apply` 运行自身绝不自动写 `unseal_granted` |
| `unseal_completed` | `metrics_artifact_path`（string）、`metrics_artifact_sha256`（`"sha256:..."`）、`metrics_file_sha256_list`（array，本次落盘所有含 Holdout 数值文件哈希）、`completed_at`（ISO-8601） | 该 `unseal_id` 唯一一次验收完成登记：最多 1 条，且 `factor_set_manifest_hash`/`research_config_hash` 必须与对应 `unseal_granted` 完全一致 |
| `unseal_failed` | `failed_at`（ISO-8601）、`failure_reason`（string）、`partial_metrics_written`（bool） | 记录一次失败尝试；`partial_metrics_written` 如实记录「是否已写出任何包含 Holdout 指标的文件（含 `.tmp`/staging 目录半成品文件）」，禁止篡改 |

**授权写入入口（补齐四子命令之外的 HITL 动作落点）**：因为 #406 锁定 `qstock-factor` 只有四个扁平子命令、不能加第五个顶层命令，Holdout 授权的签发与审计查看提供两种合规方式（实施票择一主实现并写进手册，推荐 A）：A）在仓库运维脚本 `scripts/qstock_holdout_admin.py`（主仓运维工具，不进 `qstock-factor` 四命令契约）提供 `grant --approved-by <用户标识> --approval-issue <issue/审批链接> --factor-set-manifest <path> [--start --end]`（在排他锁内先跑纯函数检查当前域 `unseal_granted==0` 且状态允许，再生成 UUID 追加 `unseal_granted`）与 `status` 只读子命令；B）由用户手工触发底层 Python API（同样有排他锁与纯函数前置检查）。所有正式解封验收运行本身只通过 `research` / `apply --mode backtest` 的显式 `--unseal-id <U>` 参数触发（两命令参数表 §6.2 已含），运行器不会自行签发授权。管理脚本源码不放 `qstock_factor` 运行路径自动执行入口（放 `scripts/` 调用 `qstock_factor.store.holdout` 纯函数+受控追加接口）。

**保守落盘纪律（防「未看到结果却先写半成品」漏洞）**：运行器在开始写任何含 Holdout 指标的文件前，先在内存/非指标摘要缓冲中完成全部计算与自检；写 `.tmp` 目录时逐文件原子写并实时记录「已写出且含 Holdout 指标的文件集合」；只要已写出过 ≥1 个含 Holdout 指标文件（哪怕随后崩溃/自检失败）再失败收尾，`unseal_failed.partial_metrics_written` 必须写 `true`（宁可判 `broken` 也不洗白）。若失败发生在任何含 Holdout 指标文件写出之前（如输入门禁预检、LP 计算内存异常且未落盘），写 `false`。每次异常退出前在 `finally` 审计块检查临时目录实际文件内容/标记后落 `unseal_failed`。

**账本外产物对账索引**：`<store_root>/registry/output_index.jsonl`（append-only，每次任何报告或应用产物目录原子 rename 发布后立即持锁追加并 fsync，字段 `{path (相对 store_root), run_id, factor_set_manifest_hash, research_config_hash, contains_holdout_metrics: bool, holdout_metrics_included: bool, unseal_id: string|null, ledger_sha256: "sha256:..."|null, created_at}`；若 `.tmp` 目录含 Holdout 指标且未完成发布，也在巡检/下次启动对账时扫描 `<store_root>/reports/.tmp-*`、`applications/.tmp-*`、`runs/*/staging` 中可读 `metrics.json`/`summary.json` 并纳入对账）。本地文件机制只能防并发与意外误改，**不能抵御拥有磁盘写权限者的恶意篡改**（此句原文写入 `holdout` 报告页脚说明与操作手册）。

#### 4.13.2 状态推导纯函数（按优先级自上而下取第一条命中）

输入：与目标 Holdout 窗口 overlap 的全部事件（按 `event_seq` 升序）、`output_index.jsonl` 与临时目录对账出的「账本外含 Holdout 指标产物」列表、当前运行上下文 `{manifest_hash, research_config_hash, requested_unseal_id, wants_holdout_metrics}`。纯函数返回 `{holdout_state, allowed_action, holdout_access_mode, reference_artifact, reason_code}`。

| 优先级 | 判定条件 | `holdout_state` | 本次运行权限与输出约束 |
|---|---|---|---|
| 1 | ① 与目标窗口相交的 `unseal_granted` 数 `>= 2`；② 同一 `unseal_id` 下出现 `factor_set_manifest_hash` 或 `research_config_hash` 与授权不一致的事件，或同一 `unseal_id` 出现 `>= 2` 条 `unseal_completed`；③ 任一 `unseal_failed` 记 `partial_metrics_written == true` 之后，同一 `unseal_id` 又产生 `unseal_completed`（违规在见过部分结果后重跑产出）；④ 存在无对应 `unseal_granted` 的 `unseal_completed`；⑤ 对账发现账本外存在含 Holdout 指标的报告/回测产物（无合法 `unseal_id` 链） | **`broken`** | 常规研究报告与回测一律禁止读取/产出 Holdout 指标（`holdout` 指标全 null、`holdout_metrics_included=false`、`metrics_included=false`）；`wants_holdout_metrics` 或回测区间触及 Holdout 且请求含 Holdout 指标时 fail closed（`exit 1`、`error_kind="holdout_broken"`；若普通非 Holdout 研究/回测请求区间不触及 Holdout，可继续跑非 Holdout 段但 `holdout` 块如实标 `broken` 且指标全 null）；仅专用 `report_kind="broken_audit"` 报告可汇总历史账本索引，头部红字披露「Holdout 已破封，不再构成未触碰样本外证据」 |
| 2 | ①–⑤ 均未命中且 `unseal_granted` 数 `== 0` | **`sealed`** | `holdout_access_mode = "sealed_blocked"`。禁止运行器读取/评估 `>= holdout.start` 收益标签与截面指标；报告 `by_sample_split.holdout` 为封存占位 `metrics_included=false`、`holdout_metrics_included=false`。若 `apply --mode backtest` 请求区间触及 `holdout`（或 `research` 显式请求 Holdout 区间指标）→ fail closed `exit 1`、`error_kind="holdout_sealed"`（不静默只截断后当 Holdout 回测已跑，也不输出任何 Holdout 指标；非 Holdout 普通研究默认窗口本就在 `<holdout.start` 正常执行） |
| 3 | 未命中 1–2，恰 1 个 `unseal_granted`（`unseal_id = U`），且已存在对应 `unseal_completed`（其登记产物哈希 `A`、路径 `P`、原 `run_id`） | **`unsealed_once`** | 原授权已消费完毕。**任何运行不得重新计算/重跑该 Holdout 窗口指标（即使同 hash 也不重跑）**。仅当请求是「原封引用产物 `A` 的展示副本」且当前报告 `factor_set_manifest_hash == 授权 hash`、`research_config_hash == 授权 hash`，并直接读取 `P` 且校验文件 SHA256 `== A` 时，才可把该产物数值填入 `by_sample_split.holdout` 并置 `holdout_metrics_included=true`（`by_sample_split.holdout` 标来源引用与 `metrics_included=true`），`unseal_run_id` 写原验收 `run_id`、`unseal_id=U`、`holdout_access_mode="unseal_once_granted"`；其他一切 manifest/哈希的报告或请求重算 Holdout 指标：`holdout` 指标全 null（`metrics_included=false`、`holdout_metrics_included=false`），并写 `global_holdout_state_note: "全局 Holdout 已被其他清单破封一次/破封，本报告未获授权引用"`（若用户显式要求重算 Holdout 则 fail closed `exit 1`、`error_kind="holdout_already_unsealed"`） |
| 4 | 未命中 1–3，恰 1 个 `unseal_granted`（`U`）、无 `unseal_completed`，且无 `partial_metrics_written=true` 的 `unseal_failed` | **`sealed`**（授权尚未完成消费，样本指标仍封存未读） | `holdout_state` 输出仍为 `"sealed"`。仅当本次运行显式携带 `--unseal-id U`，且自身 `factor_set_manifest_hash`/`research_config_hash` 与授权完全一致时，允许以 `holdout_access_mode="unseal_once_granted"` 执行这一次验收：跑完全部计算与 `recompute_check` 后写正式结果并追加 `unseal_completed`（同一 `run_id`、授权两个哈希，成功发布后才追加 completed 并 fsync；若写文件中途失败按上方保守纪律追加 `unseal_failed`）。失败可重试但必须先追加 `unseal_failed`（且只有确证 `partial_metrics_written=false` 才可带 `false`），重试沿用同一 `unseal_id = U`。未带 `U` 的普通请求按优先级 2 的 `sealed` 阻断规则处理（不触及 Holdout 的非 Holdout 段照常算） |
| 5 | 未命中 1–4，恰 1 个 `unseal_granted`，无 `unseal_completed`，但存在 `partial_metrics_written=true` 的 `unseal_failed` | **`broken`** | 同优先级 1 的 `broken` 规则（部分指标已可能泄漏，不允许继续跑完掩盖） |

#### 4.13.3 应用回测共用账本（#408 强制衔接）

`qstock-factor apply --mode backtest` 若请求区间 `end >= "2022-01-04"` 或与目标 `holdout` 窗口 overlap：
- 走与 `research` **同一个** `derive_holdout_state` 纯函数与同一个 `<store_root>/ledgers/holdout_ledger.jsonl`；未带合法 `--unseal-id`（或规则判定不允许执行新验收）必须 fail closed：`exit 1`、`error_kind="holdout_sealed"`（或已破封时 `holdout_broken` / 已消费重算时 `holdout_already_unsealed`），**不静默输出 Holdout 段指标、不原子发布结果目录**。
- 唯一验收成功后将 `holdout_state`（完成事件写入后再次推导为 `unsealed_once`；产物内 `metrics` 记录本次验收时的 `holdout_state` 快照与 `holdout_access_mode="unseal_once_granted"`、`holdout_metrics_included=true` 及完成登记哈希，加载器按「验收产物与其 `unseal_completed` 登记一致」规则核对，`unsealed_research_config_hash` 写授权哈希）与 `recompute_check` 一起写入产物。`main_acceptance_passed` 第 ⑦ 条要求若窗口触及 Holdout，则本次是合法唯一验收或严格按规则 3 原封引用产物且非 `broken`（重跑一律 false）。

#### 4.13.4 `metrics.json.holdout` 12 个强制字段（Schema 已 required 全列）

| 字段 | 类型 | 规则 |
|---|---|---|
| `holdout_state` | enum `sealed`/`unsealed_once`/`broken` | 写出前与加载校验时均由纯函数对当前账本重算比对，不信任手填（刚完成唯一验收的本产物保存完成前状态 `sealed` 并另在 `provenance_and_audit`/账本 `unseal_completed` 关联验收事件，或按纯函数返回状态记录并在加载器允许「与已登记本产物 `unseal_completed` 对应的原验收快照」；**统一无歧义规则**：本字段恒等于「以当前账本全文实时推导出的纯函数状态」，故成功验收后的报告里 `holdout_state = "unsealed_once"`，同时 `holdout_access_mode="unseal_once_granted"`、`unseal_id=U`、`unseal_run_id` 为本 run、`holdout_metrics_included=true` 表示「本报告正是账本登记的该 `U` 的原验收产物，已经核 SHA 一致」——加载器见到 `holdout_state="unsealed_once"` 且 `holdout_metrics_included=true` 时检查自身路径/SHA 是否就是账本 `unseal_completed` 登记产物，是则合法，否则只能 `holdout_metrics_included=false` 走引用或 null） |
| `window_start` / `window_end` | string ISO 日期 | 目标 `holdout` 窗口起止（`window_start = "2022-01-04"`） |
| `holdout_access_mode` | enum `sealed_blocked`/`unseal_once_granted` | `unsealed_once` 产物引用展示副本也写 `"unseal_once_granted"` 并配原 `unseal_run_id` |
| `unseal_id` / `unseal_run_id` | string \| null | 关联授权 ID 与原验收 `run_id`（无则 null） |
| `unsealed_manifest_hash` / `unsealed_research_config_hash` | string \| null | 账本授权的 `factor_set_manifest_hash` 与 `research_config_hash`（无授权则 null） |
| `holdout_ledger_sha256` | string | 本次读取账本全文字节 SHA256（`"sha256:..."`） |
| `holdout_metrics_included` | boolean | 仅当 `by_sample_split.holdout` 含真实非空 Holdout 指标、且来源严格等于账本唯一 `unseal_completed` 指向的原封产物（本报告即原验收产物或其 SHA 已核展示副本）时为 `true`，其余恒 `false` |
| `holdout_sealed_notice` | string | 固定说明文案（`sealed` 时「本报告未读取 Holdout 区间指标，样本外验收尚未执行」） |
| `global_holdout_state_note` | string \| null | 全局 Holdout 已 `unsealed_once`/`broken` 而本报告未引用其指标时写明原因与关联 `unsealed_manifest_hash` |

---

