# T4（#466）AP 隔离桥真实 X1 环境与 RankIC 对拍验证记录

- 验证日期：2026-12-29（本机 macOS arm64，主仓 `.venv` 为 CPython 3.12.13；隔离 venv 为 `uv` 托管 CPython 3.11.15）。
- 跨仓前置：`daanZao/AlphaPurify#1`（X1）已由 PR #2 合入维护分支 `qmain`，最终可达提交 `200da84fa3442ee8a839d0394e5d07d2ce984440`（基线 `ca5aa85553f343f66b864b5ea0387ecaeff2b6c5`）。
- 关联 spec / ADR：Spec #459 §4.1 / ADR 0040、ADR 0045、Spec 02 §4.1/§4.8；本票 issue #466。

## 1. 锁定文件与两步安装（真实环境构建）

- `requirements/factor-research.lock`：18 项精确版本 pin（含 `polars==1.35.2` 与配套的 `polars-runtime-32==1.35.2`），来源 #399 commit `541a465213e261b72bce9b7b56fc3025f40c2ebb` 的 `files/research-399/requirements-lock-pl1.35.txt`。文件字节 sha256 为 `6fe1d41ce39da254ca0f260d7acbb36a6b43f39b5a2164d959ab670306a71eba`。
- `requirements/alphapurify.lock.json`：含 ADR 0045 要求的 6 个核心键 + `capabilities`（`F1–F4/E1/E2=true`、`E3=false`、`batch_ic_method="calc_stats_for_horizons"`），`commit_sha` pin 在 `200da84...`。
- 执行命令：`.venv/bin/python scripts/setup_factor_research_env.py`（不传 `--venv`，用默认 `~/.venvs/qstock-factor-research`）。
  - `--dry-run` 与实跑均通过脚本内安全护栏（拒绝仓库内路径、拒绝覆盖当前解释器所属 venv / `.venv`）。
  - 两步安装严格按序：`uv pip install -r requirements/factor-research.lock`（不提前禁依赖）→ `uv pip install --no-deps git+https://github.com/daanZao/AlphaPurify.git@200da84fa3442ee8a839d0394e5d07d2ce984440`。
  - 实跑退出码 `0`，脚本内置隔离自检通过：Python `3.11.15`、非 editable `direct_url.json` 的 `vcs_info.commit_id == 200da84...`、18 项 pin 精确匹配、无 `psycopg2`/`psycopg` 等 PG 驱动、`calc_stats_for_horizon` 含 `fill_nan` 且存在批量入口 `calc_stats_for_horizons`。构建记录落盘 `<venv>/ap_env_build_record.json`。

## 2. 真实 AP（非 fake）桥接对拍结果

调用主仓 `qstock_factor.research.ap_bridge.run_ap_ic_only_bridge`（**不传 `source_override`**，即正式生产模式、校验 venv 内 `direct_url.json`）：

- 合成面板样本范围（合成数据、非真实行情，仅用于检验算法与桥接等价性）：40 个工作日（`2020-01-06` 起）× 10 只六位代码股票完整网格，`trade_date` 为 tz-naive `Datetime`；信号窗口取第 3 个交易日至倒数第 8 个交易日；因子 `alpha_mom` 注入约 **30% `null`/`NaN` 缺失**、每 5 天取 1 位小数制造**同秩并列（ties）**、并在两处注入 `open=0`（检验 AP 零价剔除保护）。
- 参数：`price_col="open"`、`fac_shift=1`（`execution_lag_open_bars=1`）、`horizons=[1, 5]`、`min_cross_section_n=3`、`rank_ic=True`、`AnalysisConfig={"max_workers": 1, "agg_freq": None, "group_by": None, "rank_ic": True}`。

| 验证路径 | 入口模式 | 耗时（含子进程冷启动） | 信号窗口共同非 NaN 日期 | h=1 自研 vs AP `max_abs_rank_ic_diff` | h=5 自研 vs AP `max_abs_rank_ic_diff` | 状态 / 结论 |
| --- | --- | --- | --- | --- | --- | --- |
| 正式 E2 批处理（默认路径） | `public_batch_api` | 2.883 s | 30 / 30 | **0.0**（mean_abs 亦 0.0） | **0.0**（mean_abs 亦 0.0） | `status=ok`、`mismatch_flag=False`、`discrepancy_reason=none`、`ap_consistency_status=ok`、`formal_acceptance_eligible=True` |
| 逐期回退（lock `capabilities.E2=false`） | `calc_stats_for_horizon_loop` | 2.838 s | 30 / 30 | 0.0 | 0.0 | `status=ok`；E2 与回退两种入口的逐日 IC 序列在 h=1 和 h=5 上**逐日差值均为 0.0** |
| 负面对照：故意去掉 E1 行保留防线（删缺因子行后再移位） | `public_batch_api` | — | 30 | **0.957142857**（mean_abs 0.309018190） | **1.114285714**（mean_abs 0.349529295） | `mismatch_flag=True`、`ap_consistency_status="warning_unexplained"`、桥结果强制 `formal_acceptance_eligible=False` |

说明：

- 正式路径自研 RankIC 与真实 AP `calc_stats_for_horizons` 在共同非 NaN 日期上差值为精确 `0.0`，证明桥接的标签日期回映（AP label `i` → 信号日 `grid_dates[i - fac_shift]`）、截断到信号窗口、完整网格 `fac_shift` 单移位（桥不预移位）及 E1 `fill_nan(None)` 保行语义在真实 pin 下完全对齐。
- 删行负面对照复现了 Spec 04 预警的大幅 IC 偏差（`0.957` / `1.114`），且负面对照结果自动标记为不可作正式验收，避免误用。
- 产物按 `(factor, horizon)` 分别落盘 `signal_ic.parquet`（列 `signal_date`/`return_start_date`/`ic`，已双过滤 `null` 与 `NaN` IC 行）与 `stats.json`（含 `t_stat_method="ttest_1samp_no_nw"`、`ir_definition="mean/std_unannualized"`、`std_ddof=1`、`bridge_ic_entry_mode` 及 IC 统计与自相关摘要；`ic_only` 模式不生成任何 HTML）。

## 3. 边界与未覆盖项（诚实边界）

- 以上对拍只证明桥接与 pin 环境在**合成面板**上的数值等价性和隔离安全；不代表全市场 A 股真实行情上的长期表现，也不代表 D3/GTJA191 因子正式研究验收（属 T7/T8 及 #469 后续范围）。
- 隔离 venv 仅用于桥客户端的子进程研究计算；主进程 `qstock_factor` AST 无 `alphapurify` 导入、源码无 `trace`/`DataBase`/`Exposures`/`PureExposures`/`PortfolioExposures`/`syn_price` 调用，因子运行时也不持有该 venv 的访问职责（桥为纯辅助研究工具，失败按 `ap_ic_only_unavailable`/`ap_ic_only_timeout` 降级，不改主结论）。
- `qstock-external-contract.json` 与 `pyproject.toml` 未改动（零 diff）；`qstock-scheduler` 子命令与 MCP 工具未新增。本机 `mcp` 版本给 MCP schema 多生成的 `title` 键导致的预存外部契约校验差异与本票无关（详见 #462 完成评论记录）。
