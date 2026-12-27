# ADR 0045：AlphaPurify 上游优先子项目治理、锁版本隔离 venv 批处理桥与禁用边界

> 草案文件（#409 同步工件草案）。终审通过后目标路径 `docs/adr/0045-alphapurify-subproject-and-isolated-bridge.md`。

Status: Proposed
Baseline: 0.1.0rc1
Map: #394
Draft-task: #409
Sources: #399、#403 Resolution（及 #406/#454 后序修订评论）、#406 Resolution §四、#453 Resolution、#454 Resolution

## Context

报告主口径（行业正交残差 `u_k`、联合回归 `f_k`、含根号 `IR_report`、Alpha Model IC/T、NW/HAC/BH、`report_sim`/`tradable_sim`）在 #403/#405 已定**全部自研**，不依赖 AlphaPurify（下称 AP）。AP 承担的是辅助交叉验证：全量 `ic_only` 原始收益 IC/RankIC 对照、候选分位分层诊断与 Plotly HTML，以及 #406 扩展的白名单 `AlphaPurifier` 预处理敏感性对照。

直接在生产 Python 进程内 import AP 有多重已证实风险：依赖版本敏感（`polars<=1.27.1` 必崩、`polars 2.2.0` 漏 NaN；锁定 `polars==1.35.2` 组合实测可用）；`FactorAnalyzer.run()` 默认含 loky worker 与绘图副作用；`PL` 100% 胜率除零崩溃在 `calc_stats_for_period` 内部、外部 wrapper 绕不过；`DataBase.save` 实测 96 文件中 86 个文件名与股票错配；`Exposures.py` 两个类经 #453 手算对拍证实收益方向算反、`portfolio_ret` 漏残差强插截距、`pinv(X'X)` 数值不稳，其 `corr_matrix` 是暴露池化相关而非 `f_k` 时间序列相关（替换全部价格变化 `0.0`）。#454 还实测捕获：numpy `NaN` 直接写桥 Parquet 会让 AP `ic_only` 的 `pl.corr` 把 NaN 当极大名次，Alpha1 RankIC 从 `0.0438` 虚增到 `0.3608`，而 F4 补丁只覆盖分位路径不覆盖 `calc_stats_for_horizon`。

治理上，#403 当时定「仅 F1–F4 白名单 + 不自动跟 upstream」；#406 用户后序拍板把 AP 定位扩展为**长期维护的子项目、仍以上游主干为主**，允许上游兼容的持续增强。本 ADR 记录该演进后的统一治理契约。

## Decision

1. **AP 子项目仓库与上游同步纪律**：
   - 形态为独立 fork 仓（建议 `daanZao/AlphaPurify`），**不 vendor 进 `src/qstock_factor`、不做 git submodule**。跟踪 `eliasswu/AlphaPurify` 上游默认主干，维护分支**定期 merge 上游**（「定期」指由显式维护票发起的人工审阅同步，**绝不自动**跟随上游 HEAD），**禁止 force-push 已被 `alphapurify.lock.json` pin 住的提交**。
   - 默认兼容上游：不原地改变 AP 既有默认行为与参数语义，新能力通过新增可选参数/方法/模块提供且默认行为不变；通用修复尽量可向上游提 PR。每次 fork 变更必须带 AP 侧单元测试/手算对拍并在 lock 元数据记录 `patch_ids`/功能清单与 `base_commit_sha`。
   - 本项目专属业务规则（GTJA191 DSL、CNE5 公式、报告 `f_k`/IR、LP、`report_sim`/`tradable_sim`）一律留在 `src/qstock_factor`，不进 AP 通用库。
2. **首批 fork 开发范围（上游兼容 + 测试门禁）**：
   - **F1–F4 最小正确性补丁**（基于上游基线 `ca5aa85553f343f66b864b5ea0387ecaeff2b6c5` 等价移植；具体行号随上游 merge 后代码核对）：
     - `F1`：`ResearchConfig` 默认值去尾随逗号、标量/tuple 与字符串兼容解包（修 float/str 报错及 `"sell"`→`'s'`，原 tuple 行为不变）。
     - `F2`：`PL` 判 `mean_loss` 非 None 且 `>0`、`ann_ret` 判 `cum_nv[-1]` 有效正数；病态时对应展示字段干净置 `np.nan`，不改 `returns_dict`/`ics_dict`。
     - `F3`：分位末行日期用 `replace_strict(next_map, default=None)`（`next_map` 取自完整交易日序列而非 `df_result` 行 shift）替代 `shift(-1)`，防末行映射 NaT 被删；用 `replace_strict`（兼容 Polars 1.35 及 2.x 参数语义）而非将被移除的 `replace(default=)`。
     - `F4`：分位分箱前 `.filter(pl.col(factor).is_not_null() & ~pl.col(factor).is_nan())`。
   - **扩展增强 E1–E3（上游兼容新增/缺陷防护）**：
     - `E1`（#403 实证必需）：`calc_stats_for_horizon` / `ic_only` 入口统一过滤 `factor` 的 null 与 NaN（`is_not_null() & ~is_nan()`，价格同步清洗），与 F4 对齐，防止 IC 路径 Spearman 相关把 NaN 排入截面；验收含 #454「154 万 NaN」A/B 回归（Alpha1 d=2 RankIC 对拍在容差内等于 `0.0438` 量级基准，不再出现 `0.3608`）。
     - `E2`：新增公开**批量 IC 入口**（原生纯 IC 批跑多 horizon，封装 `calc_stats_for_horizon` 循环，避免空 `rebalance_periods` 调 `run()` 崩溃，并消除桥内对私有行号接口的依赖）。
     - `E3`：预处理/中性化增加**保持输入行集与行序对齐的可选模式**（默认关闭即保持上游原行为），供受限 `multiOLS` wrapper 显式开启，消除内部 drop 行后再行位置错位风险。
   - **不打 F5**（`create_single_fac_full_sheet` 改返回类型，外部直接调 4 个独立子 sheet `return_fig=True` + 拦截 `pio.show` 即可）、**不打 F6**（`DataBase.save` 修复前首版仍整类禁用）。
   - 明确验收回归：`verify_minimal_fork_patches.py` 等价测试全绿（`fac_shift=1` 手算收益/净值误差 `0.0`、三组 100% 胜率 `run()` 不崩且 `P/L` 为 NaN、末行标签无 NaT 且行数不变、NaN 因子不进顶分位）+ E1/E2/E3 新增手算对拍。
3. **隔离环境、pin 与桥调用（正式唯一链路）**：
   - venv 默认 `~/.venvs/qstock-factor-research`（仓库外、可配置路径、Python 锁 `3.11`），**绝不安装进主仓 `.venv`**。依赖锁定文件 `requirements/factor-research.lock` 原样采用 #399 实测全绿组合（`polars==1.35.2, pandas==2.2.3, numpy==1.26.4, scipy==1.14.1, pyarrow==17.0.0, plotly==5.24.1, scikit-learn==1.5.2, joblib==1.4.2, duckdb==1.1.3, tqdm==4.67.1, python-dateutil==2.9.0.post0` 等，来源 #399 commit `541a465`），不重新 `uv.lock` 求解；禁止 bare `pip install alphapurify`。
   - AP 安装用 **non-editable git 安装**：`uv pip install --python <venv>/bin/python "git+https://github.com/daanZao/AlphaPurify.git@<40位commit SHA>"`（不加 `-e`）。仓库维护 `requirements/alphapurify.lock.json`，字段：`repo_url`、`commit_sha`（40 位 hex，必须远端可达）、`base_commit_sha`、`patch_ids`（首版清单含 `F1,F2,F3,F4` 及已合入的 `E1,E2,E3`）、`python_version`、`requirements_lock_sha256`。启动经 dist-info `direct_url.json`（或等价元数据）核对 venv 内 AP commit 与 lock 一致，不一致拒绝正式运行。
   - `PYTHONPATH` 指向本地 checkout 仅限显式调试，且 `metrics.json.provenance_and_audit.ap_source_override` 必填非空警告字符串、报告头部打非正式标记。桥脚本内置 `PYTHONDONTWRITEBYTECODE="1"`、`sys.dont_write_bytecode=True` 与 `plotly.io.show = lambda *a, **k: None`。
   - 正式运行只走**落盘 `.py` 桥脚本**（禁 `python -c` / stdin）+ `subprocess.run` + `start_new_session=True`；**一批因子一个子进程**（进程内 import AP 一次，直接传 Polars `pl.DataFrame` 不经 pandas 往返，逐因子 `gc.collect()`），桥输入输出全走 Parquet/JSON。超时按批预算（`n_factors × per_factor_timeout_seconds` 并设上限），超时 `os.killpg` 杀整个进程组。
   - `AnalysisConfig` 锁定默认 `{"max_workers": 1, "agg_freq": None, "group_by": None, "rank_ic": True}`（`bins`/`return_horizons`/`fac_shift`/`rebalance_periods`/费率在 `ResearchConfig`）。
4. **桥输入/输出硬契约**（#403 §四 + #454 防线）：
   - 输入列：`trade_date`（tz-naive `datetime64[ns]`，禁 tz-aware/字符串混传）、`stock_code`（`str`，非空；AP 桥约定保留库内 `sh.600519` 原串透传——若因子域内部统一 6 位代码，桥适配层显式加 `sh./sz.` 前缀映射并在元数据声明 `symbol_format`）、`open`/`close`（`float64` 同 qfq 尺度）、`factor`（`float64`）、`industry_code`（`str` 代码串，未匹配置 `"UNKNOWN"` 绝不传 None）、可选 `style_<snake_name>`（小写 snake_case 列名）。
   - 完整交易日网格：窗口内全部市场交易日 × 标的池，停牌日保留占位行（`factor=null`、无成交价格 `null`），窗口前预留 `execution_lag_open_bars` 滞后缓冲行并在读取输出时裁掉；`(trade_date, stock_code)` 唯一性强校验。
   - **NaN→null 双端强制**：写桥输入 Parquet 前对 `factor` 与价格列执行 `fill_nan(None)` 并断言无残留浮点 NaN；AP worker 读入后、构造 `FactorAnalyzer` 前再做一次 `fill_nan(None)` 防御。严禁只依赖 F4/E1 补丁而放松外部桥防线。
   - 时间轴：`price_col="open"` 时 `fac_shift = execution_lag_open_bars`（主口径 =1，`rebalance_periods=(2,)` 对应 `holding_bars=2`）；**禁止 `price_col="open"` 配 `fac_shift in (0, None)`**。相位锚点显式传入（AP `anchor_date` 必须为网格首交易日或保证幸存首日的固定相位日），桥后校验调仓日相对锚点交易日序号差 `% holding_bars == 0`。
   - 输出：`ics_dict[d]` 滤 null/NaN 后独立 Parquet；`returns_dict` 与 `agg_dfs_dict` **分开落盘**，不盲目 inner join；标签日期注明为「收益起点 open 日（信号 `t-1`）」；统计 JSON 强制带 `"t_stat_method": "ttest_1samp_no_nw"`、`"ir_definition": "mean/std_unannualized"`、`"std_ddof": 1` 与 AP lock 信息。`ic_only` 只产 IC/统计机器可读文件不产分层 HTML；`quantile_html` 固定产 4 个独立子 sheet HTML（拦截 `pio.show` 后 `write_html`）。
5. **AP 模式与 wrapper 白名单、禁用清单**：
   - `ic_only`（全量标配，#406）：对全部评估因子默认运行（桥内调用公开批量 IC 入口 E2 或 `calc_stats_for_horizon`，绕过 `FactorAnalyzer.run()`）。当 `rank_ic=True` 时输出列是 Spearman `rank_ic`，元数据与字段前缀必须如实写 `ap_rank_ic_*`（Pearson 模式才写 `ap_ic_*`），禁止混称。
   - 自研对照：自研 average-rank Spearman RankIC/RankICIR 保留作精确基准，与 AP `ic_only` 在共同非 NaN 日期交集上计算 `common_dates` 与 `mean/max/p95_abs_rank_ic_diff`、`mismatch_flag`（`max_abs_diff > 1e-6`）；不一致且 `discrepancy_reason ∈ {"none", "unexplained"}` 时报告与 `metrics.json` 置 `ap_consistency_status = "warning_unexplained"` 并在首页显著披露（不改主裁决）。
   - `preprocess_sensitivity`（`auxiliary: true`）：预处理白名单仅限按截面分组的 `mean_std` / `iqr` / `mad`（显式披露 AP `mad_winsorize` 用未乘 1.4826 的原始 MAD）/ `zscore` / `robust_zscore` / `rank` 与受限 `multiOLS` wrapper。禁用 rolling/EWMA/BoxCox 等未核时序方法与 lasso/ridge/elasticnet/polynomial/kernelridge/huber/theilsen/randomforest/GBDT/ICA/PCA 等中性化。
   - `multiOLS` wrapper 五条铁律：`scale_X=False`；前置清洗（因子/连续风格 NaN/±inf 处理，行业 `None→"UNKNOWN"` 且为字符串）；带唯一 `_row_id` 调用并用 `_row_id` left-join 回原面板（开启 E3 行对齐模式时仍做断言行数、行序、日期与标的一致断言），残差写新列不覆盖原因子列；`min_obs_per_date` **直接透传 `min_cross_section_n = 250`**（不另设第二参数）。
   - `quantile_html` 分级：默认只对候选子集（或用户显式指定子集）开启；`qstock-factor research --all-factors`（或对应显式 AP 全量开关，名称见 Spec CLI 表）支持分批全量模式（批 manifest、断点与总超时预算，参考 #403 12.5M 合成行单因子 `run()` 约 26s 量级做时间预算，真实全 A 面板耗时标「待验证」）。未开启时相关指标字段为 `null` + `"skipped_reason": "quantile_html_not_enabled"`；开启时强制带 `cost_assumptions` 与 `"diagnostic_scope": "research_diagnostic_only_not_lp_nav"`。
   - **首版硬禁用清单**：`DataBase`（整个类）、`trace()`、`create_single_fac_full_sheet`（作为整表入口）、`syn_price`（合成价格列技巧，探索 notebook 外禁用）、`Exposures`/`calc_stats_for_trace`、`PureExposures` 与 `PortfolioExposures`；旧类暴露归因 wrapper **准入白名单 = 空集 `[]`**，`metrics.json` **不预留** `auxiliary.exposure_attribution` 字段（Schema 已用 `false` 子模式显式禁止该键）。AP 的 `corr_matrix`/`corr_df` 及分层多空收益/净值**严禁**用作 `ξ` 去重相关或报告 `f_k` 相关、严禁当策略净值或中证500 超额。分位回测禁入场景（未满足完整交易日网格、未清洗 NaN、`open`+`fac_shift=0` 未来函数、`syn_price`、拿 `ret_ls` 当超额）即便辅助诊断也禁跑。

## Considered Options

- **零 fork 纯外部包装 AP**：F2 的 `PL` 除零与 E1 的 IC `NaN` 排序污染都在内部无条件发生，纯外部 wrapper 无法根治；已被 #399/#454 实证否决。
- **进程内 import AP 进 `qstock_factor` 或 MCP**：依赖污染（polars 版本冲突）、loky 驻留与退出泄漏、绘图弹窗风险；正式链路只许隔离 venv 子进程批桥。
- **把 #403「固定 F1–F4、永不合上游」原样保留**：用户已在 #406 明确把 AP 升级为长期维护的上游子项目，故从固定 4 补丁扩展为「上游兼容 + 默认行为不变 + 测试门禁 + lock SHA 记录」。
- **因 #453 源码公式按代码执行无误就放行 `PureExposures` 作辅助归因**：#453 证明的是「代码忠实执行了错误公式」（反向过去收益、假 Alpha=截面均值、漏残差、pinv 病态），与主 `f_k` 完全不是一回事；首版准入白名单保持空集，未来如确需须 fork 新模块另开 HITL 决策票。

## Consequences

- 主裁决完全不依赖 AP 正确性（自研 `lstsq` + `recompute_check`），AP 出故障或结果不一致只触发辅助层警告/跳过，不会污染主表；但 AP 隔离环境版本升级必须走显式维护票与完整回归，运维纪律较重。
- `polars==1.35.2` 锁文件与主 `qstock_factor` extra 中的 polars/pyarrow 版本分别属于两个独立环境（主研究环境锁版本见实施票 T3；AP venv 用 `factor-research.lock`），二者通过 Parquet 标准类型（`date32`/`timestamp[ns]`/`float64`/`string`）解耦，禁止共享 site-packages。
- 禁用 `exposure_attribution` 意味着首版没有「个股层风格收益贡献归因表」；组合层风格约束偏离由 LP 的 `constraint_relaxations` 与风格敞口诊断披露承担。
