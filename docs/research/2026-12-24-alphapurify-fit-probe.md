# 研究：AlphaPurify 隔离环境最小可运行与 T+2 开盘成交时间索引对拍验证（#399）

- **对应 Issue**：[`daanZao/q_stock_skills#399`](https://github.com/daanZao/q_stock_skills/issues/399)（Part of Wayfinder 地图 `#394`）
- **研究日期**：2026-12-24（全部探针实跑日期 2026-12-24）
- **AlphaPurify 源码**：`/Users/noasasme/Documents/workspace/github/AlphaPurify`，分支 `qclocal`，HEAD `ca5aa85553f343f66b864b5ea0387ecaeff2b6c5`（简称 `ca5aa85`）；`alphapurify/__init__.py:45` 与 `pyproject.toml:7` 标 `1.0.6`，`setup.py:5` 标 `1.0.5`，`setup.ini:4` 标 `0.1.0`（**三处版本号不一致**，锁版本只能按 git commit SHA 锁，不能按版本号锁）。
- **本报告行号约定**：下文所有 `FactorAnalyzer.py:NNN`、`APr_utils.py:NNN`、`AlphaPurifier.py:NNN`、`Database.py:NNN` 均指 AlphaPurify `ca5aa85` 上对应文件的精确行号。
- **可复现脚本**：本分支 [`files/research-399/`](../../files/research-399/)（`README.md` 内有逐行运行命令）（`probe_1_neutralize.py`～`probe_4_bugs_perf_ipc.py`、`requirements-lock-pl1.35.txt`、`README.md`），**全部 4 个脚本已在下文两套独立 venv 中实际运行通过（退出码 0，全部内置断言通过）**。
- **下游用途**：供 `#403`（AlphaPurify 接入契约、隔离环境锁定与 fork 补丁白名单）与 `#405`（因子研究双口径指标体系、研究报告结构与 Factor Set Manifest 契约）拍板。

---

## 0. 结论速览（给 `#403` / `#405` 的核心判断）

1. **能跑，但必须锁精确依赖版本且隔离环境**：AlphaPurify 的 `pyproject.toml` 对 10 个依赖**全部不锁版本**（`pandas, polars, duckdb, plotly, numpy, scipy, pyarrow, joblib, scikit-learn, tqdm`）。实测 **`polars ≤ 1.27.1`（测了 1.25.2、1.27.1）直接崩溃**：`FactorAnalyzer.py:584` 的 `rebalance_dates.implode()` 喂给 `is_in` 触发 `ComputeError: shapes don't match: expected N elements in 'is_in' comparison, got 1`（崩在 `:633`）。**`polars ≥ 1.28.1`（测了 1.28.1/1.29.0/1.30.0/1.32.0/1.35.2/2.2.0）才能跑通**。此外 `polars 2.2.0` 会把无效截面 IC 返回为 `null` 而非 `NaN`，使 `.drop_nans()`（`:1396`/`:1459`）漏删无效行，`ics_dict[d]` 混入 `IC=None` 的首尾行；`polars 1.35.2` 原生干净。**推荐锁定本报告实测通过的 `polars==1.35.2` 组合**（见 §1.3）。
2. **`fac_shift=1, price_col="open"` 精确等于「t−1 收盘因子 → t 日 open 建仓（次日开盘价成交，T+1 open）」，不是 T+2 开盘成交，也无任何多滞后或少滞后**：
   - `__init__` 在行 `:219–221` 先把 `factor` 按股票 `shift(fac_shift)` **覆盖原列**；随后 `price_col="open"` 在 `:568–571` 计算的是 `open[u+1]/open[u] - 1`（行 `u` 的开盘到下一行开盘收益）。
   - 当 `fac_shift=1` 时，行 `u=t` 上的因子 = 原始 `t−1` 日因子，首次建仓 open 为 `t` 日 open，**首段收益窗口为 `open[t] → open[t+1]`**。在本报告 4 股×15 日样例中：原始 `t=0`（`2026-01-05` 收盘）信号于 **`2026-01-06`（T+1）open 建仓**，第一段收益是 `open(01-06)→open(01-07)`，与纯 Python 手算 **13 根 bar 全列 `max_abs_diff = 0.0`**。
   - 若想要的确实是「信号日 `t` 收盘 → **第 2 个交易日开盘 `open[t+2]` 成交**（跳过 `t+1` 全天）」，对应配置是 **`fac_shift=2, price_col="open"`**；而 **`fac_shift=None` 或 `0` 配 `price_col="open"` 是未来函数**（用 `t` 收盘才知道的因子去赚 `open[t]` 开始的价格收益）。
   - **与研报「T+2 换仓」对齐**：国泰君安报告写「T+2 日换仓/隔日」（p.7）、Step 2「预测周期 t=2」（p.24），同时明确「**组合以次日开盘价模拟成交**，并剔除停牌、涨跌停等异常情况」（p.24 第 7 条）。即**信号 t 收盘 → t+1 open 建仓 → 持有 2 天（隔日调仓，`rebalance_periods=(2,)`）**。按此定义，`fac_shift=1, price_col="open", rebalance_periods=(2,)` 在**无缺失行、无停牌/涨跌停、固定面板起点**下与研报成交时点及持有区间**精确一致**；但报告仍建议把契约参数写成 `execution_lag_open_bars=1`（次日 open）或 `2`（第 2 日 open），不要用含糊的 `T+2` 一词。
3. **`returns_dict` 日期标签被整体前移一位（`trade_date.shift(-1)`），最后一行标签是 `NaT`**：非末行标签恰好等于「收益实现的 open 日期」（如 `open(01-06)→open(01-07)` 标签为 `01-07`，按交易日合并基准收益是对的），但**最后一行装着最后一天 `open(01-22)→open(01-23)` 的收益和最终净值，标签却是 `NaT`**（`:1062–1064`）。`dropna()` 或按 `trade_date` 与基准 inner join 会**静默丢掉最后一天收益和最终净值**（本例顶腿 `cum_ret_3` 从前一行 `1.832477` 变成 `NaT` 行的真实终值 `1.771395`）。
4. **`rebalance_periods=(2,)` 相位锚定在「过滤后的幸存日期列表首日」，改面板起点或出现整日空截面都会让全部调仓相位平移**：`all_dates`（`:578`）是在先丢 null 因子、再丢 `price_fut` null 之后算出的；`rebalance_dates = all_dates[::period]`（`:579`）与 `g = global_date_id // period`（`:598`）彼此同步，但起点随幸存首日变动。面板起点后移 1 天，`rebalance_periods=(2,)` 调仓日**全部平移 1 个交易日**；中间某日全截面因子为 null 被整体剔除后，该日被跳过并导致后续调仓相位翻转（实测由 `01-14` 跳成 `01-15`）。
5. **缺失价格/停牌在 AlphaPurify 里不会自动按「不可卖继续持有原份额」处理，`fill_null(0.0)` 与 `shift` 有明确扭曲**：
   - 已持仓股在某 bar 被 `price_fut` 过滤掉后仍留在 `holdings × date_g` 网格中，权重仍保留（`w` 合计恒为 1，**无现金头寸**），`fut_ret_1` 被 `fill_null(0.0)`（`:684`）填成 `0%` → 稀释分位组合收益（实测一根 bar 比把权重重分给正常股低 **633.61 bp**）。
   - 若是**整行缺失**（而非 `open` 为 null），`shift(-1)` 会跨缺失日抓到下一存在行的价格，把 **2 天收益一次性记到前一天 bar**、后一天记 `0%`。
   - 若股票在**调仓日**缺行、次日 `open` 为 null/0、或 shift 后因子为 null，则它在**整个调仓 epoch（2 天）被排除建仓**；且分箱在丢 null 因子**之前**算 `n_stocks`/`pos_index`（`:541–560`），null 因子排在最前吃掉低分组名额，导致高档位分箱整体上移甚至分组为空（`ret_ls` 出现 null/NaN）。
   - **Polars 真 `NaN` 因子不会被 `:560` 的 `is_not_null()` 过滤**，反而因 NaN 排序最大被静默分进**最高多头分位 q3**（实测 q3 持仓由 A 换成 B、收益率改变而 `ret_3` 无任何 NaN 报警）！pandas `np.nan` 输入经 `pl.from_pandas` 会变成 `null`（会被滤掉），所以**外部包装必须先 `.fill_nan(None)`**。
   - **AP 分位回测做不到「买不进留现金」和「卖不出强制继续持有漂移」**（权重每 bar 强制归一），`report_sim` 与 `tradable_sim` 都应自研；AP 分位回测只适合无特殊交易约束下的辅助分层对照。
6. **`multiOLS` 中性化确实丢行且改变行序，行业缺失还“悄悄归入参考行业”**：
   - 因子或连续 `neutralizer_cols` 含 `NaN`/`None` 的行**直接从返回值消失**；`dummy_cols` 因 `get_dummies` 不产哑变量 NaN，**行业 `None` 的行不丢**，哑变量全 0，被当成参考行业组参与回归（污染基准组）。
   - 返回顺序 = `groupby(trade_date, sort=False)` + `concat`：**按日期在输入中首次出现的顺序分块**，不再是原始行序，也不一定按日期升序（传 `pd.DataFrame` 且日期乱序时输出日期块就是倒序的）。
   - 无缺失且非病态共线时，`scale_X=True` 与 `False` 残差截面 Pearson/Spearman 相关均为 `1.0`（最大差 `≤ 8.53e-14`，因为全局线性缩放不改变截面列空间）。但 `scale_X=True` 是**全表全局 z-score 而非按日截面**，且 Polars 的 `mean/std` 遇真 `NaN` 返回 `NaN` → 一个风格列的一个 `NaN` 会把**全部日期的该行风格列都变 NaN → 全表被 `dropna` 清空 → `pd.concat([])` 抛 `ValueError: No objects to concatenate`**。外层调用必须加 `row_id`、预清洗、left-join 回原面板并加截面最小有效数门禁（§3.5）。
7. **合成价格列 `syn_price` 技巧对「正交残差 IC」数学上精确可行，但有 1 天基点偏移与复利边界，不适合直接当报告主口径与分层回测替代**：
   - 按题目公式 `syn_price = 100*cumprod(1+alpha_ret)`（含当日 α 累乘）+ `fac_shift=0`：d=1 时 `ics_dict[1]` 在标签 `t` 的 IC **精确等于 `corr(f_t, alpha_{t+1})`**（与手算差 `4.4e-16`）；d>1 时等于 `corr(f_t, prod_{k=t+1}^{t+d}(1+alpha_k)-1)`（**`t+1..t+d` 的复利收益**，不是 `t..t+d`，也不是简单和：d=2/d=3 与简单和 IC 最大差 `0.00392`/`0.00408`）。
   - 若改用 `syn_price[t] = 100*prod_{k<t}(1+alpha_k)`（不含当日 α）+ `fac_shift=1`，则 IC 标签 `t` 恰好等于 α 实现日，对应 `corr(f_{t-1}, alpha_t)`（对拍误差 `~1e-16`）。
   - 一旦任何股票某日 `alpha == -100%`（`1+alpha=0`），`syn_price` 从该日起**永远等于 0**，被 AP 转成 null，该股**从当日起永久退出后续所有日期的 IC 截面**（实测第 50 天一只股票 `alpha=-1` 使当日 IC 从 `0.1218` 变成 `0.6747`，偏差 `0.5528`）；若 `alpha < -100%` 则 `syn_price` 变负，并在多头组合内部产生**负权重 `w`（实测最小 `-0.03718`）**。缩放 α（如乘 0.1）虽能让 `1+α'>0` 且保持 d=1 Pearson IC 不变，但会改变 d>1 复利收益（d=3 IC 最大差 `0.00368`）。
   - 分位回测上，`syn_price` 的 1-bar 价格相对收益**精确 telescoping 回 `alpha`**（手算毛收益与 AP 差 `8.15e-17`），但它衡量的是**纯 α 腿收益 + α 漂移权重**：与真实总收益多头腿日收益平均相差 `137.29 bp`（最大 `455.49 bp`），且同样受 `PL` 除零崩溃与不可成交约束缺失限制。直接写 numpy 截面 OLS + Pearson IC **只需 ~30 行、毫秒级**（120×40 面板跑完 d=1..5 报告 Factor Return 全部回归只用 `0.0127 s`），时间标签和 t 检验完全可控，**报告口径建议一律自研 numpy/polars 截面回归，不用 `syn_price` 技巧进正式研究流程**。
8. **Bug 复核全部仍在（并发现 3 个比已知 bug 更致命的新问题）**：
   - 已知 bug 全部实测复现：`DataBase.save` `setup_logger()` NameError（`Database.py:488`）；`ResearchConfig` 尾随逗号使默认值变单元素 tuple（`:22–26`）与 `:192–199` `[0]` 解包冲突（传 float 在构造期抛 `TypeError: 'float' object is not subscriptable`；传字符串 `"sell"` **构造不报错而是变成 `"s"`**，到 `run()` 里抛 `ValueError: ... got s`）；`create_single_fac_full_sheet` 无返回值恒返回 `None`（`:3739–3743`），且即使 `return_fig=True` 也调用 4 次 `fig.show()`。
   - **新发现 P0 级崩溃（会阻断正常干净数据的 `FactorAnalyzer.run()`，纯外部配置无法绕过）**：`PL = mean_ret / mean_loss`（`:1080`）、`PL = mean_ret_l / mean_loss`（`:1230`）、`PL = mean_ret_s / mean_loss`（`:1269`）中，Polars 对「0 个负收益样本」的 `.mean()` 返回 `None` → **只要多空腿、多头腿或空头腿在窗口内 100% 胜率（没有一天净收益 < 0），`run()` 直接抛 `TypeError: unsupported operand type(s) for /: 'float' and 'NoneType'`**！在短周期合成因子、分层强信号或高年化样本下极易触发（本报告合成测试多次真实撞上）。
   - **新发现 P0 级静默错数据：`DataBase.save` 文件名与文件内股票标的张冠李戴**（`Database.py:490–495`）：`symbols = base_df[symbol_col].unique().to_list()` 与 `small_dfs = base_df.partition_by(symbol_col)` 的顺序来源不同，却被 `zip(symbols, small_dfs)` 配对，文件名用前一个 `code`、内容写后一个 `small_df`！实测 12 次随机乱序写入共 96 个 parquet 文件中 **86 个文件名与内部 `symbol` 不一致**（如 `SYM_07.parquet` 里装的是 `SYM_04`）。即使 monkeypatch 修掉 `setup_logger` 也绝不能使用 `DataBase.save`（而且它本来就不被 `FactorAnalyzer` 调用）。
   - 其他实测确认：`trace()` 在幸存日期索引 `idx==1`（第 2 个有效日期）必崩 `Exception: The (row, col) pair sent is out of range`（因 `:1980` `idx-2 = -1` 被 Polars `.gather()` 当倒数第 1 行回绕取数）；首末面板日期抛 `ValueError: date not exists`；`trace` 无论 `return_fig` 真假都会建图并调 `fig.show()`，且**原地修改调用者传入的 `bins` 列表顺序**。四个子 sheet 单独以 `return_fig=True` 调用均正常返回 `Figure`（但内部都调 1 次 `fig.show()`，外部必须禁弹窗）。
9. **性能与 IPC 清理实测**：100 股 × 500 工作日（50,000 行）面板，`rebalance_periods=(2,)`、`return_horizons=(1,2,3,4,5)`：
   - `max_workers=1` 时 `run()` 耗时 **`0.099 s`（首次）/ `0.096 s`（第二次）**（锁定组合 `0.108 s` / `0.103 s`）；默认 `("W","M","Q")` + `(1,5,10)` 时 `max_workers=1` 为 `0.143 s / 0.135 s`。
   - `max_workers=4` 首次 `run()` 为 `2.33 s`（含 **~2.2 s loky 子进程启动/导入开销**），子进程池预热后第二次降到 `0.090 s`——小规模面板上 **`max_workers=1` 反而最快且无多进程复杂度**。
   - 每次 `run()` 在 `tempfile.TemporaryDirectory()` 下写 **1 个 `base_df.arrow`**（约 `2.20 MB`），落点是系统临时目录 `/var/folders/.../T/tmpXXXXXXXX/`（**不在工作目录、不在仓库目录**）；**正常结束和子任务抛异常退出时，临时目录和 `.arrow` 文件均 100% 自动删除**，实测工作目录与系统临时目录均无残留。
   - 注意：`run()` 返回后 joblib 的可复用 `loky` 进程池会保留 worker 进程驻留（跑过 `max_workers=4` 后父进程下仍有 **4 个 `LokyProcess-*` 存活**直到 Python 进程退出）。这支持 **`#403` 采用「一次性子进程脚本桥接」（处理完写盘即退出，连带 loky worker 一起回收）**。
10. **最推荐接入方式（给 `#403`）**：**「子进程 CLI 桥 + 独立 uv venv 精确锁版本 + 最小 fork 补丁白名单（2 个 P0 必打补丁即可覆盖核心回测路径）」为主，报告专属口径自研，AP 仅作辅助研究引擎与 HTML 报告生成器**。理由：
    - `FactorAnalyzer` 核心 IC / RankIC / 无约束分位回测的数值内核**精确正确**（本报告所有手算对拍误差 `0` 或 `1e-16` 级），`run()` 在 5 万行上约 `0.1 s`，Plotly 四个子 sheet 可直接导出 HTML。
    - 但 `PL = mean_ret / mean_loss` 在干净高胜率数据上直接 `TypeError` 阻断 `run()`，外部包装无法通过配置关闭该计算（除法在 `calc_stats_for_period` 内部无条件执行），因此**「零 fork 修改纯外部包装」无法保证 `FactorAnalyzer.run()` 稳定不崩**；需要至少 2 个极小 fork 补丁（§8.2 给出精确到行号的 2 个必打补丁 + 2 个推荐补丁），或完全绕过 `run()` 自研分层循环。
    - `DataBase.save` 建议**直接禁用、不打补丁**（避免维护者误以为能用）。

---

## 1. 隔离环境、依赖版本、跨版本差异与未污染验证

### 1.1 纪律执行方式

- 临时 venv 均建在会话 scratch 下（`/Users/noasasme/.pi-desktop/scratch/92ce79ce-2f28-4dd5-959f-1d4f538daf40/ap-venv-399` 与 `ap-venv-399-pin`），**未触碰 `q_stock_skills/.venv` 和系统 Python，未安装 `alphapurify` 包本身（无 `pip install -e`、无 `.egg-info`）**。
- 所有运行命令均设：
  `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/Users/noasasme/Documents/workspace/github/AlphaPurify`
  且每个交付脚本第 2 行写 `sys.dont_write_bytecode = True`（双保险）。脚本内断言 `alphapurify.__file__.startswith(AP_SRC + "/alphapurify")`，实测 `alphapurify.__file__ = /Users/noasasme/Documents/workspace/github/AlphaPurify/alphapurify/__init__.py`。
- 所有探针均在 scratch 的 `tmp-399`（或其子目录）下运行（`cd` 到该目录后执行 `.py` 文件路径），**未在 AlphaPurify 目录执行任何 python 命令**；所有 `FactorAnalyzer` 相关脚本均写在 `.py` 文件中并带 `if __name__ == "__main__":` 保护；常规测试统一 `analysis_cfg={"max_workers": 1}`（只有性能对比测了一次 `max_workers=4`）；统一将 `plotly.io.show` 替换为无弹窗计数桩（`pio.show = ...`）。
- **零证券上游调用**（未触碰 baostock / fuyao / 妙想 / akshare 网络）、**零 PG 读写**（100% 人造合成数据）、**未运行任何 pytest**、未编辑地图 `#394` body、未改动任何其他 issue、未读取或打印任何 `.env` 密钥。

### 1.2 机器与 Python 环境

- 硬件/系统：Apple M5（10 核 CPU，16 GB 内存），macOS arm64（Darwin `27.3.0`）。
- Python：`CPython 3.11.15`（由 `uv venv --python 3.11` 创建）。
- 样本边界声明：所有计时均为单机单次/两次样本实测，测试期间机器上可能有同会话其他并行研究子代理共用 CPU，**计时只代表当次条件，不外推长期或大规模 SLA**。

### 1.3 两套实测 venv 的 `pip freeze` 精确清单

**环境 L（未锁版本，按 `pyproject.toml` 依赖直接安装当天最新 PyPI 版）**：

```text
cloudpickle==3.1.3
duckdb==2.0.1
joblib==1.6.0
narwhals==2.31.0
numpy==2.4.6
packaging==26.4
pandas==3.1.2
plotly==7.3.0
polars==2.2.0
polars-runtime-32==2.2.0
pyarrow==27.0.0
python-dateutil==4.0.0
scikit-learn==1.9.1
scipy==1.17.1
threadpoolctl==3.8.0
tqdm==4.70.2
tzdata==2026.6
```

**环境 K（锁定组合，`requirements-lock-pl1.35.txt` 原文；本报告推荐锁定集）**：

```text
duckdb==1.1.3
joblib==1.4.2
numpy==1.26.4
packaging==26.4
pandas==2.2.3
plotly==5.24.1
polars==1.35.2
polars-runtime-32==1.35.2
pyarrow==17.0.0
python-dateutil==2.9.0.post0
pytz==2026.6
scikit-learn==1.5.2
scipy==1.14.1
six==1.17.0
tenacity==9.2.1
threadpoolctl==3.8.0
tqdm==4.67.1
tzdata==2026.6
```

在环境 L 与环境 K 上，`probe_1`～`probe_4` **全部以退出码 0 跑通**，核心收益、净值、费率、IC 数值在两者间**逐位一致（差 `0.0`）**，唯一系统性差异是下文 §1.4 所述 `ics_dict` 行保留行为。

### 1.4 Polars 版本敏感性实测（决定 `#403` 环境锁定的硬证据）

`FactorAnalyzer` 大量用 `pl.col(date).is_in(rebalance_dates.implode())`（`FactorAnalyzer.py:583–585`，并在 `:633` `df_o.filter(rebalance_mask)`、`:775` 等处使用）。实测不同 Polars 版本行为：

| 实测 Polars 版本 | `is_in(series.implode())` 行为 | `pl.corr` 全 null/不足对返回值 → `.drop_nans()` 结果 | 对 `ics_dict[d]` 的影响（15 工作日、`fac_shift=1`） | 结论 |
|---|---|---|---|---|
| `1.25.2` | **抛 `ComputeError: shapes don't match: expected N elements in 'is_in' comparison, got 1`** | 未跑到 IC | `run()` 100% 失败 | **不可用** |
| `1.27.1` | **同样 `ComputeError`**（最小复现 7 个日期 `expected 7 elements..., got 1`） | 最小复现测得 `pl.corr` 返回 `[nan]` | `run()` 不可用 | **不可用** |
| `1.28.1` / `1.29.0` / `1.30.0` / `1.32.0` | **通过**（最小复现 `OK rows` 正常，1.28.1 起可用） | 返回 `NaN`（`[nan]`） | 只保留有效 IC 日期行 | 可用，仍须精确锁版本 |
| `1.35.2` | **通过** | 返回 `NaN` → `.drop_nans()` 正常剔除 | `ics_dict[d]` 行数 = 有效 IC 数（`fs=1` 下 d=1..5 为 `13,12,11,10,9`；`fs=None` 为 `14,13,12,11,10`） | **推荐锁定版本**（全套环境 K 已全脚本验证） |
| `2.2.0`（配 `pandas 3.1.2`） | **通过** | 返回 `null` 而非 `NaN` → `.drop_nans()` **不剔 null** | `ics_dict[d]` 恒保留全部 15 个输入日期行，其中 `fs=1` 下只有 `13,12,11,10,9` 行 IC 非空，其余为 `None`（且 `rank_ic_cum` 在这些行也是 `None`） | 数值与汇总表完全正确，但外部读 `ics_dict` 必须 `.dropna(subset=["ic"/"rank_ic"])`，**绝不能拿 `len(ics_dict[d])` 当 IC 样本数** |

补充实测：在 `polars 1.35.2` 与 `2.2.0` 上，**`ic_stats_panel` 的 `Mean / Std / t-stat / IR / p-Value` 完全一致**（因为 1.35 剔除了 NaN 行，2.2 的 `to_numpy()` 把 null 转为 NaN 后被 `ttest_1samp(nan_policy="omit")` 和 `np.nanstd` 跳过，两种路径有效样本数 N 相同）。差异仅体现在 `ics_dict` DataFrame 是否含无效日期行。

### 1.5 AlphaPurify 源码目录未污染验证与临时文件清理记录

**AlphaPurify 仓库未污染（硬验证，前后比对通过）**：
- 开始前对 `/Users/noasasme/Documents/workspace/github/AlphaPurify`（排除 `.git`）下全部 **37 个文件**记录路径列表与 SHA-256，结束时重新计算：
  - 文件路径集合 diff：**完全一致（0 新增、0 删除）**；
  - 全部 37 个文件 SHA-256 逐一比对：**完全一致（内容零修改）**；
  - `find ... -name __pycache__ -o -name "*.egg-info" -o -name ".pytest_cache"` 命中数：**`0`**（没有生成任何字节码缓存、egg-info 或 pytest 缓存目录）；
  - `git status --short` 前后均为且仅为用户原有的两行未跟踪项：`?? AGENTS.md`、`?? docs/`，分支仍为 `qclocal`，`git rev-parse HEAD` 仍为 `ca5aa85553f343f66b864b5ea0387ecaeff2b6c5`；
  - 仓库根目录 `ls -la` 项与 mtime 保持原状（根目录 mtime `Dec 19 10:08`，`alphapurify/` 目录 mtime `Dec 19 09:53`）。
- 收尾 commit/push 前还会再跑一次上述检查并在 resolution comment 中复述确认（最终 commit/push 前的复核记录见 issue #399 的 resolution comment）。

**临时文件与清理行为**：
- 探针自身为了只读查看 `calc_stats_for_period` 内部逐股权重而写的临时 `.arrow`（放在 `tmp-399` 或 `PROBE_OUT` 下），以及验证 `DataBase.save` 写的测试 parquet 目录，均在对应代码块结束/异常 `finally` 或测试后立即 `os.remove` / `shutil.rmtree` 删除；`probe_4` 还显式断言 `probe4_scratch_removed == True`。
- 检查 `tmp-399`：全部为 `.py` 源码、`.txt` 哈希清单和 `results/*.json` 文本结果，**总体积约 1 MB（无任何 >10 MB 大临时文件），遗留 `.arrow` 文件数 = 0，遗留 `.parquet` 文件数 = 0**。调试草稿脚本只留在 scratch 的 `tmp-399`，**未放进 worktree**。
- `FactorAnalyzer.run()` 自身的 IPC 临时目录由 AlphaPurify 内部 `with tempfile.TemporaryDirectory()` 管理，实测正常与异常路径均自动删除干净，系统 `tempfile.gettempdir()` 下 `base_df.arrow` 残留检查为空。
- 两个临时 venv（`ap-venv-399`、`ap-venv-399-pin`）保留在会话 scratch 根目录供复核（按 `#399` 题目许可保留至会话结束），**不在任何 git 仓库目录内**。

---

## 2. 一手研报口径锚点（引用原文与页码，避免后文术语歧义）

本报告引用国泰君安证券 2017-06-15《基于短周期价量特征的多因子选股体系》（数量化专题之九十三）原文页码（PDF 页脚 `N of 32` 页码）：

1. **收益分解与纯 α**：p.4–5：「股票收益率 = 风格收益 + 阿尔法收益」，`R_{t+1} = X_industry f_industry + X_style f_style + ε_{t+1}`，`ε` 为个股阿尔法收益率截面；站在时点 `t`「可获得的变量仅为 `X_industry` 和 `X_style`」，预测下一期 `E_t(ε_{t+1})`。
2. **Alpha Model IC 与 T 检验**：p.5：「`IC_{t+1}^{Alpha Model} = corr(E_t(ε_{t+1}), ε_{t+1})`」，即预测阿尔法截面与实际阿尔法截面的**相关系数（Pearson）**；T 检验公式为 `TStat^{Alpha Model} = IC^{Alpha Model} / (σ_IC^{Alpha Model} / √T)`（`σ_IC` 为 IC 序列标准差、`T` 为期数）。p.20 §3.4.2 重复该 4 步并说明主统计在「预测周期为 `t=1`」、「全 A 非 ST」下计算日度 IC。
3. **单因子有效周期 Factor Return / IR（`d=1..5`）**：p.17 §3.4.1：
   - Step 1：「正交标准化，取目标因子残差截面 `ε_t^K`」，即对行业、风格做回归取残差；
   - Step 2：「针对给定预测周期 `d`，通过回归方程计算单期因子收益率 `f_k^t`」：`R_{t+d} = f_industry^t X_industry^t + f_style^t X_style^t + f_k^t ε_t^K`（用当期 `t` 暴露解释未来 `d` 期收益 `R_{t+d}`，截面联合多元回归，**不是单因子简单收益差**）；
   - Step 3：`E(f_k) = 252/d * mean(f_k)`（年化因子收益），`IR(f_k) = (mean(f_k)/std(f_k)) * √(252/d)`（年化信息比率）；
   - Step 4：`d' = 1, 2, 3, 4, 5`（DAY1～DAY5）；p.18 表 7–8 给出 `FR_DAY1..5`、`IR_DAY1..5`。
4. **预测周期 `t=2` 与「次日开盘价」成交、T+2 换仓**：
   - p.7：「交易型阿尔法体系的策略频率则……日内、日度、隔日等中高频率（**本篇报告中，我们将策略设计为 T+2 日换仓**）」，p.8 前文对应「隔日」。
   - p.24 §3.6（3.6.1/3.6.2）：Step 2「针对给定预测周期 **`t=2`**……计算……因子收益率向量簇」，Step 3 用过去 `T=250` 日因子收益均值乘当期目标因子残差得到 `E_t(ε)`，Step 4 以含交易成本调整后的目标函数解 LP 权重 `w_t`（行业中性敞口 `±5%`、风格中性敞口 `±0.1`，目标为相对基准超额）。
   - **p.24 参数 2)、4)、7) 原文**：「2）比较基准为中证 500 指数」「4）交易成本为单边 0.1%，印花税 0.1%，即 Tc=0.3%」「7）**组合以次日开盘价模拟成交，并剔除停牌、涨跌停等异常情况**」。

**口径结论（供 `#405` 明确定义）**：研报「T+2 换仓」指**持有/调仓周期为 2 个交易日（隔日换仓）**，而**建仓成交时点是信号日 `t` 收盘后的「次日开盘价」即 `t+1` 日 open**。因此「信号 `t` 收盘 → `open[t+1]` 建仓 → 持有到 `open[t+3]` 调仓」对应 AlphaPurify 的 `price_col="open", fac_shift=1, rebalance_periods=(2,)`（时间索引层面一致，交易约束与基准口径仍需自研）。若把「T+2 开盘成交」理解为「`t` 之后第 2 天开盘 `open[t+2]` 才成交」，对应的是 `fac_shift=2`（差整整 1 个 bar 的 lag）。这是本报告所有时间对拍的标尺。

---

## 3. 必测问题 1：`AlphaPurifier.neutralize("multiOLS", ...)` 源码与实测

### 3.1 调用链与关键源码事实

| 文件/位置 | 代码行为（实测与阅读一致） |
|---|---|
| `AlphaPurifier.py:83–94` `__init__` | 若输入是 `pd.DataFrame`：仅 `self.df = pl.from_pandas(base_df)`（`:90`），**不排序、不 cast `trade_date`**；若输入是 `pl.DataFrame`：`cast(pl.Datetime)` 且 **`sort([symbol_col, trade_date_col])`**（`:92`）。`self.cols = self.df.columns`（`:94`）记录初始列名列表（后续新加的哑变量列不在 `self.cols` 中）。 |
| `AlphaPurifier.py:144–146` `neutralize` | `method == "multiOLS"` 时调用 `multiOLS_neutralize(self.df, self.trade_date_col, self.factor_name, *args)`。位置参数依次是 `neutralizer_cols, dummy_cols=None, scale_X=False`。**不支持 `n_jobs` 参数**：`APr_utils.py:128–131` 的方法登记表文档写了 `n_jobs`，但函数签名（`APr_utils.py:1172–1179`）没有该参数（文档与实现不符）。 |
| `APr_utils.py:1143` | `dummy_cols = dummy_cols or []`（`None` 或空列表 → 无哑变量）。 |
| `APr_utils.py:1147–1154` `scale_X` | **全表（跨所有日期全局）标准化，不是按 `trade_date` 截面标准化**：`std == 0` 时用 `x - mean`，否则 `(x - mean) / std`（Polars `mean()`/`std()` 忽略 null，但 **`NaN` 会传播成 `NaN`**；只处理 `neutralizer_cols` 连续列）。 |
| `APr_utils.py:1156–1161` 哑变量 | `pd.get_dummies(df.select(dummy_cols).to_pandas(), drop_first=True, dtype=float)` —— **全局面板一次性编码、`drop_first=True` 去掉排序后第一个类别**（如 `IndA`），`dummy_na=False` 为默认（**缺失类别 `None` 编码为全 0 哑变量行，不产生 NaN**）。然后 `pl.concat(..., how="horizontal")` 横向拼回原 `df`。 |
| `APr_utils.py:1163–1168` 清洗 | `X_cols = neutralizer_cols + dummy_cols_final`；**`dropna(subset=[factor_col] + X_cols)`（`:1164`）**：子集里只有因子列、连续 `neutralizer_cols` 和生成的哑变量列名，**不含 `dummy_cols` 原列名**！随后才对 `X_cols` 与 `factor_col` 跑 `pd.to_numeric(errors="coerce")`（`:1165–1168`）——`coerce` 在 `dropna` **之后**，顺序是反的（经 `AlphaPurifier` 时非数字字符串在更早的 `pl.from_pandas` 已先抛 `ArrowInvalid: Could not convert 'abc' with type str: tried to convert to double`，已实测确认）。 |
| `APr_utils.py:1219–1235` 回归 | 每个日期组：`y = g[factor_col].to_numpy()`；`X = np.column_stack([np.ones(len(g)), g[X_cols].to_numpy()])`（**恒加一列全 1 截距**，`:1226`）；`beta = np.linalg.lstsq(X, y, rcond=None)[0]`（`:1230`，SVD 最小二乘伪逆解处理共线；docstring 说 pinv，实际调 `lstsq`）；`g[factor_col] = y - X @ beta`（残差写回原 `factor_col`）。若 `X_cols` 为空则 `X` 只有截距列（残差 = 截面去均值）。 |
| `APr_utils.py:1237–1241` 分组拼接 | `for _, g in df_pd.groupby(trade_date_col, sort=False): groups.append(...)` → **`pd.concat(groups, ignore_index=True)`** → `pl.from_pandas(...)`。`sort=False` 决定日期块顺序 = **日期在 `df_pd` 中首次出现的顺序**；组内行序保持原输入相对顺序。**若 `groups` 为空列表（所有行都被 `dropna` 掉）直接 `ValueError: No objects to concatenate`**。 |
| `AlphaPurifier.py:214–219` `to_result` | `self.df = self.df.select(self.cols)` → **自动丢弃 `industry_xxx` 哑变量列并恢复原列顺序**，转 `pd.DataFrame` 返回；若 `to_result(cols=[...])` 传入哑变量列名（不在 `self.cols`），先执行 `select(self.cols)` 后索引 → **`KeyError`**（实测 `KeyError: "['industry_IndB'] not in index"`）。 |

### 3.2 哑变量、共线、`scale_X` 与手算残差对拍

实验面板：4 个交易日（`2026-01-05`～`01-08`）× 8 只股票（`S0..S7`），行业列表 `["IndA","IndB","IndC","IndA","IndB","IndC","IndA","IndC"]`（`IndA` 3 只、`IndB` 2 只、`IndC` 3 只），两个连续风格 `size`、`beta`，因子 `factor = 3 + 2*size - 0.7*beta + ind_eff[ind] + N(0,1)`，输入行顺序故意打乱为非时间顺序（日期块按 `01-08, 01-07, 01-06, 01-05` 逆序排列）。无缺失时返回 **32 行**。

- **生成的回归自变量 `X_cols`**（`preprocess_for_neutralization` 返回值实测）：`['size', 'beta', 'industry_IndB', 'industry_IndC']`（`drop_first=True` 丢弃排序第一的 `IndA` 作参考组；每天 8 个观测、含截距共 4 个参数）。
- **与纯 numpy `lstsq` 手算残差对拍**：手算 `X1 = [1, size, beta, industry_IndB, industry_IndC]`，`r_hand = y1 - X1 @ np.linalg.lstsq(X1, y1, rcond=None)[0]`，与 `multiOLS` 在 `2026-01-05` 截面的残差最大绝对差 **`0.0`**；残差截面均值 `-3.38e-14`，残差与 `size` 截面相关 `-3.18e-14`（精确正交）。
- **共线处理**：额外加完全线性共线列 `size_copy = 3*size + 1` 放入 `neutralizer_cols`，`lstsq` 不报错、不抛奇异矩阵异常，残差与不含 `size_copy` 的结果最大绝对差 **`5.68e-14`**（列空间不变故残差不变）。若某列全为常数（std=0），`scale_X=True` 时 `x-mean` 变全 0 列，配合截距共线也由 `lstsq` 伪逆吸收。
- **`scale_X=True` vs `scale_X=False`（无缺失行）**：

| 日期 | 两组残差截面 Pearson 相关 | 截面 Spearman 相关 | 逐股票最大绝对差 |
|---|---:|---:|---:|
| `2026-01-05` | `0.9999999999999999` | `1.0` | `5.68e-14` |
| `2026-01-06` | `1.0` | `1.0` | `2.84e-14` |
| `2026-01-07` | `1.0` | `1.0` | `7.11e-14` |
| `2026-01-08` | `0.9999999999999999` | `1.0` | `8.53e-14` |

**结论**：只要全局 `(mean, std)` 有限且非退化，`scale_X` 只是把连续列做了可逆正缩放平移 `a*c+b`（`a>0`），回归含截距故列空间不变，截面残差与排序数学上完全不变；实测差异在 `1e-14` 浮点精度级。`scale_X=True` 真正改变结果/出事故的是：① 风格列含真 IEEE `NaN` 使全局 mean/std 变 NaN（见 §3.3）；② 全表某列 `std` 为 null 等极端情形。另外注意报告/实务通常要求暴露按**截面**去量纲或仅回归残差，`scale_X` 这里做全局时间序列池化 z-score 语义特殊，**推荐传 `scale_X=False`**（OLS 残差本身对连续列线性缩放不变，无需 scale）。

- **哑变量与列名冲突 / 类型陷阱（实测）**：
  - `dummy_cols` 传**数值型行业编码列**（如 `ind_id` 取值 `0,1,2`）：`pd.get_dummies(df[["ind_id"]], drop_first=True)` 对 DataFrame 切片产生非纯字符串列名（整数/元组列名），转 Polars 后与原有列撞名，实测抛 **`DuplicateError: could not create a new DataFrame: column with name 'ind_id' has more than one occurrence`**。→ **外部必须把行业列统一转成字符串（`str`/`String`）**。
  - 输入面板若恰好已存在与生成哑变量同名的列（如预先有 `industry_IndB`）：同样抛 **`DuplicateError: could not create a new DataFrame: column with name 'industry_IndB' has more than one occurrence`**。
  - 因哑变量是**全局面板统一编码**，某天缺少某类别股票时该哑变量列只是当天全 0，配合截距由 `lstsq` 伪逆自然处理秩亏，不会报错（但见下面的小截面完全拟合陷阱）。

### 3.3 NaN / None 实测：丢什么、留什么（8 股 × 4 日 = 32 行精确对拍）

在打乱顺序的 32 行面板上精确放置 7 个缺失样本（`scale_X=False` 与 `scale_X=True` 在 pandas 输入下结果一致）：

| 实验标记 | 日期 / 股票 | 放置的缺失列与形式 | 是否从返回中消失？ | 实测返回中的结果/原因 |
|---|---|---|---|---|
| `d1_factor_NaN` | `2026-01-05` / `S0` | `factor = np.nan` | **消失（丢行）** | `dropna` 含 `factor_col`（pandas 视角 NaN 视为 na） |
| `d1_size_None` | `2026-01-05` / `S1` | `size = None` | **消失（丢行）** | pandas float 列 `None`→`NaN`，且 `size` 在 `X_cols` 中 |
| `d2_beta_NaN` | `2026-01-06` / `S2` | `beta = np.nan` | **消失（丢行）** | `beta` 在 `neutralizer_cols`（从而 `X_cols`）中 |
| `d2_industry_None` | `2026-01-06` / `S3` | `industry = None` | **保留（不丢行！）** | 全部行业哑变量 = 0，残差正常给出（本例 `0.11522268`），被隐式归入参考行业 `IndA`（截距项），同时拉偏当日所有股票的风格 beta！ |
| `d3_factor_None` | `2026-01-07` / `S4` | `factor = None` | **消失（丢行）** | `factor` 为 null |
| `d3_size_NaN` | `2026-01-07` / `S5` | `size = np.nan` | **消失（丢行）** | `size` 为 NaN |
| `d4_industry_None` | `2026-01-08` / `S6` | `industry = None` | **保留（不丢行！）** | 残差 = `0.45141123`（`scale_X=False`；`scale_X=True` 下为 `0.45141123` 量级，差 `4.8e-14`） |

- **总返回行数**：输入 `32` → 输出 **`27`**（丢掉 5 行：`S0/d1, S1/d1, S2/d2, S4/d3, S5/d3`；保留 2 行 `industry=None`）。返回残差列中 **没有任何 NaN/null**（被保留的行残差都是有效浮点数）。
- **各交易日截面行数变化**：`01-05`: `8 → 6`；`01-06`: `8 → 7`（当天 2 个缺失中只有 `beta` NaN 被丢，`industry=None` 被留下）；`01-07`: `8 → 6`；`01-08`: `8 → 8`（`industry=None` 被留下）。**残差截面行数与原截面不一致，不能假设 `res["factor"].values` 还能直接按位置赋回原 DataFrame 列！**
- **单独的 Polars 真 `NaN`（不是 null）在 `scale_X=True` 下的全表清空崩溃**：
  - Polars 序列 `[1.0, NaN, 3.0, None]` 实测 `mean()` 与 `std()` 均返回 `NaN`（实测 `polars_nan_mean_is_nan = True`）。而 `pl.from_pandas(pd.DataFrame({"x":[1.0, np.nan, 3.0]}))` 会把 `np.nan` 转成 Polars `null`（实测 `null_count=1, nan_count=0`）。所以**该全表清空 bug 只在传入 Polars 列本身带真 NaN（或 Polars 计算暴露时产生 `0/0` 等 NaN）时触发**。
  - 实测结果表：

| 输入连续列缺失形态 | `scale_X=False` | `scale_X=True` |
|---|---|---|
| Polars 列含 **真 IEEE `NaN`**（1 个元素） | 正常返回 `9` 行（只丢该 NaN 行） | **全局 `mean/std` 变 `NaN` → 所有 10 行的该列全变 `NaN` → `dropna` 删光全部行 → `ValueError: No objects to concatenate`** |
| Polars 列含 **`None`（null）** | 正常返回 `9` 行（丢 1 行） | 正常返回 `9` 行（Polars `mean/std` 跳过 null，只丢 null 那 1 行） |
| pandas 列含 `np.nan` / `None` | 正常返回 `9` 行 | 正常返回 `9` 行（`pl.from_pandas` 已把 NaN 转 null） |

- **小截面完全拟合（残差退化为 0）**：若某日在丢缺失行后只剩 `n_remaining` 只股票，而设计矩阵秩 `rank(X) >= n_remaining`（例如含 2 个连续风格 + 2 个行业哑变量 + 截距共 5 个参数，某天只剩 1 只或 2 只有效股票），`lstsq` 最小二乘会**精确插值**该截面：`n=1` 时残差为 `0.0`，`n=2` 时残差绝对值实测 `≤ 4.44e-16`（均用非共线随机因子实测，排除自变量本身解释力）。这种残差方差为 0，下游 IC/标准化都会变 `NaN`。**外层必须加截面最小有效样本数门禁（建议至少 `n_date ≥ max(10, 3*(k+1))` 且 `k+1` 为非共线自变量数；残差截面标准差接近 0 时标记当日结果无效）。**

### 3.4 返回行序实测（会不会重排？）

- **传 `pd.DataFrame`（原始行序打乱、日期块按 `01-08, 01-07, 01-06, 01-05` 逆序、同日内交错顺序）**：输出前 10 行 `trade_date` 全为 `2026-01-08`，接下来 8 行是 `2026-01-07`……（日期块严格为 `['2026-01-08','2026-01-07','2026-01-06','2026-01-05']`），输出 `row_id` 前 16 个为 `[0,1,2,...,15]`。原因是：
  1. `AlphaPurifier.__init__` 对 pandas 输入不排序（`:90`）；
  2. `groupby(trade_date, sort=False)` 按各日期在输入中**第一次出现的先后**依次产出组（`:1238`）；
  3. `pd.concat(groups, ignore_index=True)` 把每个日期的所有行**拼成连续日期块**（`:1241`）。
- 因此：**返回行序一定会被重排成「按输入中日期首次出现顺序排列的连续日期块」，不再是原始行序，且日期块顺序不保证升序**（输入日期首次出现是倒序，输出日期块就是倒序）。另外传 `pd` 输入时 `trade_date` 不 cast（若原列是字符串，输出仍是字符串）；传 `pl` 输入时 `__init__` 先按 `[symbol, trade_date]` 排序，因此日期块升序且每个日期块内按 `symbol` 升序（实测 `pl` 输入前 10 对为 `('2026-01-05','S0')` 到 `('2026-01-05','S7')` 再接 `('2026-01-06','S0')`）。
- `AlphaPurifier` 链式调用 `.neutralize(...).standardize("zscore").to_result()` 也能跑通（`standardize` 在含哑变量的 `self.df` 上算目标因子列，最后 `to_result` 用 `self.cols` 把多余哑变量列丢掉），但不改变丢行与日期块拼接事实。

### 3.5 必须的外层安全调用范式（已实测运行通过）

原则：**自带唯一 `row_id` → 预先统一数值类型/字符串行业并 `fillna` 语义清洗（包括主动剔除行业缺失行）→ 截面最小样本门禁 → 调 `neutralize("multiOLS", ...)` → 用 `row_id` left-join/映射回原面板索引并核验日期、标的与总行数**。以下函数已单独在测试脚本实跑通过（在 32 行打乱面板上放入 1 行 `industry=None` 和 1 行 `size=np.nan`，返回 `32` 行、原行序不变、原 `factor` 列不被覆盖、新增 `factor_neut` 恰有 `30` 个非空残差）：

```python
import numpy as np
import pandas as pd
from alphapurify import AlphaPurifier


def safe_multiols_neutralize(df, factor_col, trade_date_col, symbol_col,
                             neutralizer_cols, dummy_cols, scale_X=False, min_obs_per_date=20):
    work = df.copy()
    work["_row_id"] = np.arange(len(work), dtype=np.int64)
    for c in [factor_col] + list(neutralizer_cols):
        work[c] = pd.to_numeric(work[c], errors="coerce").astype(float)
    for c in dummy_cols:
        work[c] = work[c].astype("string")

    req = [factor_col] + list(neutralizer_cols) + list(dummy_cols)
    valid = work[req].notna().all(axis=1)
    if valid.any():
        cnt = work.loc[valid].groupby(trade_date_col, sort=False)[symbol_col].transform("size")
        valid.loc[valid] = cnt >= min_obs_per_date
    clean_in = work.loc[valid].copy()
    clean_in[trade_date_col] = pd.to_datetime(clean_in[trade_date_col])

    row_to_resid = pd.Series(dtype=float)
    if len(clean_in) > 0:
        res = (AlphaPurifier(clean_in, factor_col, trade_date_col, symbol_col)
               .neutralize("multiOLS", list(neutralizer_cols), list(dummy_cols), scale_X)
               .to_result())
        chk = clean_in[["_row_id", trade_date_col, symbol_col]].merge(
            res[["_row_id", trade_date_col, symbol_col, factor_col]].rename(
                columns={trade_date_col: "_rt", symbol_col: "_rs", factor_col: "_resid"}),
            on="_row_id", how="left", validate="one_to_one")
        m = chk["_rt"].notna()
        assert (chk.loc[m, "_rt"] == pd.to_datetime(chk.loc[m, trade_date_col])).all()
        assert (chk.loc[m, "_rs"] == chk.loc[m, symbol_col]).all()
        row_to_resid = chk.set_index("_row_id")["_resid"]

    out = df.copy()
    out[factor_col + "_neut"] = work["_row_id"].map(row_to_resid).to_numpy(dtype=float)
    assert len(out) == len(df) and (out.index == df.index).all()
    return out
```

若只在意行对齐，也可按 `(trade_date, symbol)` 做 `merge(..., on=["trade_date", "symbol"], how="left", validate="one_to_one")` 回原面板（前提是原面板 `(date, symbol)` 唯一，且 join 前两边日期 dtype 统一；不能按 `merge` 后的行顺序直接贴回左表，必须保持左表索引或显式 `left_on` 原索引）。对研报主口径（p.17 Step 1 取目标因子对行业+风格的正交残差 `ε_t^K`），外层**预先剔除行业缺失行**比让 `multiOLS` 把行业 `None` 塞进参考行业组更干净，并在因子值库 manifest 中记录每日中性化有效截面覆盖率。

---

## 4. 必测问题 2：T+2 开盘成交精确时间索引（手算对拍，最核心）

### 4.1 实验条件与传参确认

- **标的与时间轴**：4 只股票 `A, B, C, D` × 15 个工作日 `2026-01-05`（周一）～`2026-01-23`（周五）（`pd.date_range(..., freq="B")` 跳过周末；首标的第 1、2 行 `td = 1 天 = 86400s` → `map_freq` 返回 `"20d"`，`self.days = 18` 自然日）。`overnight="on"` 时 `_overnight`（`FactorAnalyzer.py:332–409`）两个分支都不进，原样返回数据（不做 overnight 过滤），因此跳过周末不影响分位收益与 IC 窗口。
- **明确指定的 `open`（简单整数）与 `close`（故意与 open 不成比例，以区分 open→open 与 close→close）**：

| 股票 | `open`（`t=0..14` 共 15 个数） | 日内偏移 `INTRADAY`（`close = open + INTRADAY[s][(t+s_idx)%4]`） |
|---|---|---|
| A（`s_idx=0`） | `10, 12, 11, 15, 14, 18, 16, 20, 19, 24, 22, 28, 26, 30, 29` | `[1, -1, 2, -2]` |
| B（`s_idx=1`） | `30, 28, 27, 25, 26, 24, 23, 21, 22, 20, 18, 19, 17, 16, 15` | `[-2, 3, -1, 1]` |
| C（`s_idx=2`） | `20, 21, 20, 22, 21, 23, 22, 24, 23, 25, 24, 26, 25, 27, 26` | `[0, 2, -1, 4]` |
| D（`s_idx=3`） | `15, 15, 18, 12, 20, 10, 22, 14, 25, 15, 28, 12, 30, 18, 33` | `[3, -3, 1, -2]` |

  例如第一根持仓 bar（`u=1`）：A 在 `01-06`（索引 1）open=`12`、在 `01-07`（索引 2）open=`11`，open→open 收益 = `11/12 - 1 = -1/12 = -0.08333333`（若为 close→close 则 `close_A[1] = 12+(-1) = 11`、`close_A[2] = 11+2 = 13`，收益会是 `13/11-1`）。实测 `ret_3` 精确等于 `-1/12`，证明成交价用 `price_col="open"` 且持有收益为 `open[u]` 到下一根 `open[u+1]`。
- **已知因子值（每天变化排序以测 `fac_shift` 漂移）**：原始未 shift 因子定义为 `F_raw(sym, t) = BASE_SCORES[SYMS[(s_idx + t) % 4]] + 0.1 * s_idx`，`BASE_SCORES = {"A":40, "B":30, "C":20, "D":10}`。逐日原始因子与降序名次：

| `t` / 日期 | A 因子 | B 因子 | C 因子 | D 因子 | 因子由高到低排序 |
|---|---:|---:|---:|---:|---|
| `0` `01-05` | `40.0` | `30.1` | `20.2` | `10.3` | **A > B > C > D** |
| `1` `01-06` | `30.0` | `20.1` | `10.2` | `40.3` | **D > A > B > C** |
| `2` `01-07` | `20.0` | `10.1` | `40.2` | `30.3` | **C > D > A > B** |
| `3` `01-08` | `10.0` | `40.1` | `30.2` | `20.3` | **B > C > D > A** |
| `4` `01-09` | `40.0` | `30.1` | `20.2` | `10.3` | **A > B > C > D**（4 日循环） |

  相邻日排序完全不同，所以 `fac_shift=0/1/2` 选出的组合截然不同，不会被「固定排序不变」掩盖。
- **`bins=3` 分箱规则**：`pos_index = 0..n-1`（按因子升序，rank 用 `rank("average", descending=False)`）→ `quantile_temp = floor(pos_index * bins / n_stocks) + 1`（封顶 `bins`，`:540–559`）。`n=4, bins=3` 时：`pos=0 → 1`，`pos=1 → 1`，`pos=2 → 2`，`pos=3 → 3` → **`quantile` 分布为 `[1, 1, 2, 3]`**（最低 2 只在 q1，第 3 名在 q2，**因子最高的股票在 q3**）。因此 q3 是最大多头腿、q1 是最小因子腿（对应 `ret_ls` 的空头参考）。另加测 `bins=4`（`pos=0,1,2,3` → `q=1,2,3,4`，每箱恰 1 只股票）以便按单票手算。
- **配置传参实测**：
  - `research_cfg` 传 **`dict` 或 `ResearchConfig` 实例均可**（`__init__` 在 `:176–177` 遇 `dict` 调 `ResearchConfig(**research_cfg)`）；`analysis_cfg` 同理（`:179–180`），`analysis_cfg={"rank_ic": True, "max_workers": 1}` 实测可用。
  - 因 `ResearchConfig` 尾随逗号与 `[0]` 坑（详见 §6.1 第（2）条），未打补丁前必须传 tuple：

    ```python
    research_cfg = {
        "rebalance_periods": (2,), "return_horizons": (1, 2, 3, 4, 5),
        "bins": 3, "fac_shift": 1, "base_rate": (0.02,),
        "fee_rate": (0.0,), "slippage_rate": (0.0,),
        "tax_rate": (0.0,), "tax_rate_direction": ("sell",), "overnight": "on",
    }
    analysis_cfg = {"rank_ic": True, "max_workers": 1}
    ```

  - 费率对拍变体：`fee_rate=(0.0003,), slippage_rate=(0.0002,), tax_rate=(0.001,), tax_rate_direction=("sell",)`（按 `:784–786` 得 `fee_buy = fee + slip = 0.0005`，`fee_sell = fee + slip + tax = 0.0015`）。

### 4.2 `returns_dict` 的 keys、列名与口径陷阱

实测 `fa.run()` 后（`run()` 在 `:2109–2131` 解包 `run_stats_parallel()` 返回的 19 元组到 19 个同名属性）：

- **`returns_dict` keys**：就是 `rebalance_periods` 元素原值（int 或 str）。本例 `(2,)` → `returns_dict.keys() = [2]`；默认 `("W","M","Q")` 时实测 `returns_keys = ["W","M","Q"]`。值是 **pandas DataFrame**（`:2059` `ls.to_pandas()`）。
- **`returns_dict[2]` 列名（25 列，按实测顺序）**：
  `['trade_date', 'ret_1', 'ret_3', 'ret_2', 'ret_s_1', 'ret_s_3', 'ret_s_2', 'ret_net_1', 'ret_net_2', 'ret_net_3', 'ret_net_s_1', 'ret_net_s_2', 'ret_net_s_3', 'cum_ret_s_1', 'cum_ret_net_1', 'cum_ret_net_s_1', 'cum_ret_net_2', 'cum_ret_net_s_2', 'cum_ret_3', 'cum_ret_net_3', 'cum_ret_net_s_3', 'ret_ls', 'ret_net_ls', 'cum_ret_ls', 'cum_ret_net_ls']`。
- **重要口径/列缺失（源码依据）**：
  1. **`returns_dict` 中没有 `cost_*` 也没有 `turnover_*` 列**：`:1060` `.drop("^cost.*$")`、`:1075` `.drop("^turnover.*$")`。净费率成本只能从 `ret_q - ret_net_q` 反推；`buy/sell/turnover/cost` 在 **`agg_dfs_dict[period]`**（pandas DataFrame，`:2063`）里。实测 `agg_dfs_dict[2]` 列：`['trade_date', 'buy_2', 'buy_3', 'buy_1', 'sell_2', 'sell_3', 'sell_1', 'turnover_2', 'turnover_3', 'turnover_1', 'cost_2', 'cost_3', 'cost_1', 'turnover_ls', 'cost_ls', 'buy_ls', 'sell_ls']`；`ls_turnovers_dict[2]` 是多空平均换手标量（本例 `1.8571428571`）。
  2. **`agg_dfs_dict` 的 `trade_date` 与 `returns_dict` 的 `trade_date` 差 1 天（日期基准不同）**：`agg_dfs_dict` 由 `df_reb` 直接按原始 `trade_date` pivot（`:919–939`）**没有 shift(-1)**，所以它的日期是**调仓执行日（bar 起点的 open 日期）**：实测有非零 `turnover` 的日期为 `01-06, 01-08, 01-12, 01-14, 01-16, 01-20, 01-22`；而 `returns_dict` 做了 `trade_date.shift(-1)`（`:1062–1064`），收益与成本都标在**下一根 open 日期（bar 终点 open 日期）**，首行标签是 `01-07`。**直接把 `agg_dfs_dict` 与 `returns_dict` 按 `trade_date` inner join 会把建仓日 `01-06` 的费用对齐到 `01-07` 的收益上（错位 1 天）！**
  3. **毛净值 `cum_ret_q` 只给最大多头腿 `q=bins`**：`:1041–1042` 只生成 `cum_ret_{bins}`（本例只有 `cum_ret_3`，没有 `cum_ret_1` 或 `cum_ret_2`）。q1 的毛净值给的是 **`cum_ret_s_1 = cumprod(1 + ret_s_1)`**（`:1044–1045`），其中 `ret_s_1 = -ret_1`（`:1007` 每日负收益重置后复利），所以 `cum_ret_s_1` 既不是 `-ret_1` 的相反数累乘，更不是多头毛净值。所有分位都有净收益复利 `cum_ret_net_q` 和空头净收益复利 `cum_ret_net_s_q`（`q=bins` 时 `ret_net_s_{bins}` 也在列中但无对应 `cum_ret_s_{bins}` 毛列）。
  4. **多空收益与费用按 50/50 半仓口径除以 2**：`ret_ls = (ret_{bins} - ret_1)/2`（`:1052`），`ret_net_ls = ret_ls - (cost_1 + cost_{bins})/2`（`:1055`）。`ret_net_s_q = -ret_q - cost_q`（`:1031`：空头腿也减去正的 `cost`）。绩效汇总表 `l_stats_panel` / `s_stats_panel` / `ls_stats_panel` 列均为 `['period', 'Ann. Return', 'Ann. Std', 'Ann. Sharpe', 'Ann. Sortino', 'Ann. Calmar', 'Mean Turnover'(空头面板名为 'Ann. Turnover'), 'Max Drawdown', 'WinRate', 'P/L', 'PnL']`（`:1298` 空头字典键写成 `'Ann. Turnover'`，`:1298` vs `:1258` 命名不一致）。

### 4.3 纯 Python 手算模拟与逐行对拍（`fac_shift=1, price_col="open", bins=3`）

纯 Python（只用 `dict/list/sum/sorted/range/len`，不 import numpy/pandas/polars/AlphaPurify）紧凑手算模型如下（与 `probe_2_t2_open_handcheck.py` 的 `hand_sleeve_compact` 等价）：

```python
def hand_sleeve_compact(O, F, dates, fac_shift, period=2, top=True):
    nT = len(dates)
    shift = fac_shift or 0
    S = list(range(shift, nT - 1))                       # shift 后因子非空 且 下一根 open 存在的行号 u
    rebs = set(S[::period])                              # all_dates[::period]
    sleeve, out = {}, []
    for u in S:
        if u in rebs:                                    # 调仓：在 open[u] 按 F[u-shift] 分组建仓
            order = sorted(O.keys(), key=lambda s: F[s][u - shift])
            members = order[-1:] if top else order[:2]   # N=4,bins=3 -> q3=最高分1只，q1=最低分2只
            sleeve = {s: 1.0 / len(members) for s in members}
        r = {s: O[s][u + 1] / O[s][u] - 1.0 for s in sleeve}  # open[u] -> open[u+1] 单股收益
        ret = sum(w * r[s] for s, w in sleeve.items())        # 分位毛收益 = sum(w * fut_ret_1)
        gross = sum(w * (1.0 + r[s]) for s, w in sleeve.items())
        sleeve = {s: w * (1.0 + r[s]) / gross for s, w in sleeve.items()}  # 持有期权重漂移并归一
        out.append((dates[u + 1], ret))                       # 收益实现的 open 日期（label 应为 dates[u+1]）
    return out
```

**三组独立对拍证据**：
1. **紧凑 15 行模型**：对 q3（`top=True`）与 q1（`top=False`）各 13 根 bar，手算收益与 AP `returns_dict[2]` 的 `ret_3` / `ret_1` **`max_abs_diff = 0.0`**（精确到 IEEE 浮点最后一位）；前 12 行手算日期 `dates[u+1]` 与 AP `trade_date` 100% 相等；末行手算日期 `2026-01-23` 对应 AP 标签 `NaT`。
2. **完整含费/含换手纯 Python 模型 `hand_backtest`**（独立实现分箱、行位移、`price_fut` 过滤、epoch 归属、`w0` 前向填充、漂移归一、`df_new` 跨期旧组合漂移权重到达下一调仓 open、`buy/sell/cost` 方向配对、复利）：对拍 6 组配置（`fac_shift ∈ {None,0,1,2}`、`bins ∈ {3,4}`、无费与 `fee_buy=0.0005/fee_sell=0.0015` 带费组合），**所有 `ret/net/cum/ls` 列与手算最大绝对差全部为 `0.0`，所有行标签（含末行 `NaT`）不一致数为 `0`**，纯 Python 手算调仓日与 AP `agg_dfs_dict` 非零换手日期集合 **100% 一致**。
3. **只读 `sys.settrace` 捕获内部逐股 `w`**：在 `calc_stats_for_period` 聚合前捕获最终逐股表（`trade_date, symbol, g, quantile, w, fut_ret_1`），验证 `sum(w*fut_ret_1)` 与 `returns_dict` 对应行 `ret_q` 差 **`0.0`**（逐股权重加总与分位收益严格闭合）。

#### 全 13 行精确对拍表（下表由 Python 脚本用 `fractions.Fraction` 精确分数生成，已逐行断言与 AP 差 `<1e-14`；实际全为 `0.0`）

列含义：`u` 是该 bar 的起点行索引（建仓/持有权重在 `open[u]` 确定），真实收益区间是 `open[u] → open[u+1]`；AP 将该行 `trade_date` 写成 `dates[u+1]`（最后一行 `u=13` 没有 `dates[15]`，故为 `NaT`）。

| 行号 | AP `trade_date` 标签 | 真实 bar 区间 `open[u]→open[u+1]` | `u` 所属分位 q3 持仓 / q1 持仓 | 手算 `ret_3`（精确分数） | AP `ret_3` | 手算 `ret_1`（与 AP 同值） | `ret_ls`（手算=AP） | `cum_ret_3` |
|---:|---|---|---|---:|---:|---:|---:|---:|
| 0 | `01-07` | `01-06 → 01-07` (`u=1`) | q3=`A` / q1=`C,D` | `-1/12` = `-0.08333333` | `-0.08333333` | `+0.07619048` | `-0.07976190` | `0.91666667` |
| 1 | `01-08` | `01-07 → 01-08` (`u=2`) | q3=`A` / q1=`C,D` | `4/11` = `+0.36363636` | `+0.36363636` | `-0.14159292` | `+0.25261464` | `1.25000000` |
| 2 | `01-09` | `01-08 → 01-09` (`u=3`) | q3=`C` / q1=`A,B` | `-1/22` = `-0.04545455` | `-0.04545455` | `-0.01333333` | `-0.01606061` | `1.19318182` |
| 3 | `01-12` | `01-09 → 01-12` (`u=4`) | q3=`C` / q1=`A,B` | `2/21` = `+0.09523810` | `+0.09523810` | `+0.09459459` | `+0.00032175` | `1.30681818` |
| 4 | `01-13` | `01-12 → 01-13` (`u=5`) | q3=`A` / q1=`C,D` | `-1/9` = `-0.11111111` | `-0.11111111` | `+0.57826087` | `-0.34468599` | `1.16161616` |
| 5 | `01-14` | `01-13 → 01-14` (`u=6`) | q3=`A` / q1=`C,D` | `1/4` = `+0.25000000` | `+0.25000000` | `-0.22589532` | `+0.23794766` | `1.45202020` |
| 6 | `01-15` | `01-14 → 01-15` (`u=7`) | q3=`C` / q1=`A,B` | `-1/24` = `-0.04166667` | `-0.04166667` | `-0.00119048` | `-0.02023810` | `1.39151936` |
| 7 | `01-16` | `01-15 → 01-16` (`u=8`) | q3=`C` / q1=`A,B` | `2/23` = `+0.08695652` | `+0.08695652` | `+0.07747318` | `+0.00474167` | `1.51252104` |
| 8 | `01-19` | `01-16 → 01-19` (`u=9`) | q3=`A` / q1=`C,D` | `-1/12` = `-0.08333333` | `-0.08333333` | `+0.41333333` | `-0.24833333` | `1.38647762` |
| 9 | `01-20` | `01-19 → 01-20` (`u=10`) | q3=`A` / q1=`C,D` | `3/11` = `+0.27272727` | `+0.27272727` | `-0.34905660` | `+0.31089194` | `1.76460788` |
| 10 | `01-21` | `01-20 → 01-21` (`u=11`) | q3=`C` / q1=`A,B` | `-1/26` = `-0.03846154` | `-0.03846154` | `-0.08834586` | `+0.02494216` | `1.69673835` |
| 11 | `01-22` | `01-21 → 01-22` (`u=12`) | q3=`C` / q1=`A,B` | `2/25` = `+0.08000000` | `+0.08000000` | `+0.04948454` | `+0.01525773` | `1.83247742` |
| 12 | `**NaT**` | `01-22 → 01-23` (`u=13`) | q3=`A` / q1=`C,D` | `-1/30` = `-0.03333333` | `-0.03333333` | `+0.39814815` | `-0.21574074` | `1.77139484` |

**前 2 行手算展开（证明漂移权重与收益时点）**：
- **行 0（`u=1`，调仓建仓 bar，`2026-01-06` open）**：`fac_shift=1` 使行 `u=1` 因子 = `F(0)`（`01-05` 收盘因子：A>B>C>D）。按升序排 D,C,B,A → `pos=0,1` 给 q1（D,C，各 `0.5`），`pos=3` 给 q3（A，`1.0`），`pos=2` 给 q2（B）。
  - `ret_3`（q3=A）= `open_A(u=2)/open_A(u=1) - 1 = 11/12 - 1 = -1/12 = -0.0833333333` ✔
  - `ret_2`（q2=B）= `27/28 - 1 = -1/28 = -0.0357142857` ✔
  - `ret_1`（q1={C,D}）= `0.5*(20/21 - 1) + 0.5*(18/15 - 1) = -1/42 + 1/10 = (-5 + 21)/210 = 16/210 = 8/105 = +0.0761904762` ✔（C `u=1` open=21、`u=2` open=20；D `u=1` open=15、`u=2` open=18）
  - `ret_ls = (-1/12 - 8/105)/2 = (-35/420 - 32/420)/2 = -67/840 = -0.0797619048` ✔
- **行 1（`u=2`，非调仓 bar，持有期权重漂移）**：仍在 epoch 0。经过行 0 那根 bar 后，q1 内 C、D 的相对市值因子为 `C=20/21`、`D=6/5` → 归一漂移权重 `w_C = (20/21)/(20/21 + 6/5) = 100/226 = 50/113`，`w_D = 126/226 = 63/113`。
  - 本 bar（`open(01-07)→open(01-08)`）C 从 `20` 涨到 `22`（`r_C = +1/10`），D 从 `18` 跌到 `12`（`r_D = -1/3`）：
    `ret_1 = (50/113)*(1/10) + (63/113)*(-1/3) = (5 - 21)/113 = -16/113 = -0.1415929204` ✔（若错误假设持有期每天权重重置回 0.5，则会得到 `0.5*(0.1 - 1/3) = -0.116667`，与 AP 不符——**证明 AP 确实做了 `w0*cum_ret_lag/norm` 权重漂移**，`:714–723`）。
  - q3 只有 A 一只，单股权重恒为 1（漂移后仍 1.0），`ret_3 = 15/11 - 1 = 4/11` ✔。
- **调仓点换手权重机制**：`df_new`（`:726–772`）把上一 epoch 最后一天的漂移市值权重（`w0 * cum_ret` 归一，`fut_ret_1` 设为 `None`）重贴标签到**下一 epoch 第一天日期 `next_g_first_date`**（仍保留旧 `g`），使调仓日的收益计算（`ret = w * fut_ret_1`）只由新 epoch（新 `g`）的行贡献，而换手计算（`g_pairs` 在同 `(trade_date, quantile)` 内把旧 `g` 与 新 `g` 配对，`:816–888`）用「旧组合漂移到达下一调仓 open 的权重 `w_prev`」对比「新组合目标权重 `w_next`」计算 `buy/sell`。**换手逻辑本身闭合正确**（在我们的纯 Python 模拟中 6 组含费/无费配置收益与净值全部 0.0 误差）。

#### 含交易成本对拍（`fee_rate=(0.0003,)`, `slippage_rate=(0.0002,)`, `tax_rate=(0.001,)`, `tax_rate_direction=("sell",)`）

费率规则（`:777–786`）：`tax_rate_direction == "sell"` 时 `fee_buy = fee + slip = 0.0005`，`fee_sell = tax + fee + slip = 0.0015`（若传 `"both"` 则买卖都加 tax；`"buy"` 只在买侧加 tax）。
成本规则：`cost = buy*fee_buy + sell*fee_sell`（建仓期 `:807` 只有 buy；后续调仓 `:913`），成本从调仓 bar 的 `ret` 中扣减：`ret_net_q = ret_q - cost_q`（`:1028`），并在 `returns_dict` 中贴到下一 open 日期标签。在本样例每次调仓分位内成员完全更换（旧权重和与新权重和均为 1 → `sum(buy) = sum(sell) = 1`），因此满换仓时 `cost_q = fee_buy + fee_sell = 0.0020`；首日建仓 `buy` 合计 `1.0`、`sell=0` → `cost_q = fee_buy = 0.0005`：

| 标签 | 是否调仓 bar 起点 | `cost_1 = ret_1-ret_net_1`（手算） | `cost_3 = ret_3-ret_net_3`（手算） | `cost_ls = (cost_1+cost_3)/2`（手算） | 与 AP 最大差 |
|---|---|---:|---:|---:|---:|
| `01-07` | 是（建仓） | `0.000500` | `0.000500` | `0.000500` | `4.3e-19` |
| `01-08` | 否 | `0.000000` | `0.000000` | `0.000000` | `0.0e+00` |
| `01-09` | 是 | `0.002000` | `0.002000` | `0.002000` | `1.7e-18` |
| `01-12` | 否 | `0.000000` | `0.000000` | `0.000000` | `0.0e+00` |
| `01-13` | 是 | `0.002000` | `0.002000` | `0.002000` | `1.7e-18` |
| `01-14` | 否 | `0.000000` | `0.000000` | `0.000000` | `0.0e+00` |

全部 13 行（含末行 `NaT` 上的最后一次调仓费）`ret_1, ret_3, ret_net_1, ret_net_3, ret_ls, ret_net_ls, cum_ret_net_*` 与纯 Python 手算最大差 **`0.0`**。注意：**手续费扣在调仓 open 开始的那根 bar 上（从该 bar 收益里减去），标签贴在下一 open 日期**；若丢掉末行 `NaT` 也会同时丢掉最后一根 bar 的收益与可能的末次调仓成本。

### 4.4 核心裁决：`fac_shift=1, price_col="open"` 到底是什么 lag？首日建仓与首次收益在哪一天？

**AlphaPurify 的时间链条**（源码精确顺序）：
1. `__init__`（`:213`）先将面板按 `[symbol_col, trade_date_col]` 升序排序，随后（`:218–221`）`if self.fac_shift:`（注意 **Python 真值判断：`fac_shift=None` 与 `fac_shift=0` 都不进 if，效果完全相同**，均已实测验证）执行 `pl.col(factor).shift(fac_shift).over(symbol)` —— **用移位后的因子直接覆盖原 `factor` 列**（原始因子不在 `self.base_df` 中保留了）。`shift(k)` 按**该股票在面板中存在的行序**移动 `k` 行（若中间缺行，跳的是股票自身的下一存在行，不是市场日历的第 k 天）。
2. `calc_stats_for_period`（`:560`）先按 `shift` 后因子分箱并过滤 `factor.is_not_null()` → **前 `fac_shift` 行因子变成 null 被剔除**；随后 `:564–569` 计算 `price_fut = price.shift(-1).over(symbol)`（下一条存在行的价格）和 `fut_ret_1 = price_fut/price - 1`，并过滤 `price_fut` 非 null（去掉每只股票最后一行）。
3. 组合在行 `u`（调仓日 `r_g`）确定权重 `w`（`:649–653`），该行 `ret` = `sum(w * (price[u+1]/price[u]-1))`（`:950–951`），即**赚的是从行 `u` 的价格（若 `price_col="open"` 则是 `open[u]`）到下一行价格（`open[u+1]`）的收益**；`:1062` `trade_date.shift(-1)` 把这行收益的标签改成下一行的 `trade_date`。

**结论（精确回答题目三问）**：
- 把原始因子 `F` 理解为「在日期 `t` 收盘时计算产生（当日数据已齐）的因子值，存放在面板行 `t`」：
  - **`fac_shift=1, price_col="open"`：信号在 `t` 收盘产生 → 在下一交易日 `t+1` 的 `open` 建仓 → 首次赚取的收益是 `open[t+1] → open[t+2]` 的价差，该收益在 `returns_dict` 里贴在 `t+2` 日期标签上（本例 `t=0` 收盘 `01-05` 信号 → `t=1` `01-06` open 建仓 → 首收益 `01-06 open → 01-07 open`，标签 `2026-01-07`）。相对「信号收盘 → 下一根 bar 开盘」的 lag 恰好为 `0`（无多滞后期、无少滞后期）；相对信号收盘日的开盘序列索引是 `+1` 根 bar（T+1 开盘）。**
  - **它不是 T+2 开盘成交！** 如果「T+2 开盘成交」指信号收盘后第 2 个交易日开盘（`t` → `open[t+2]`）才建仓，则 `fac_shift=1` **提前了整整 1 天（在 `t+1` open 就进场了，超前 1 个交易日建仓）**；要实现 `open[t+2]` 建仓须设 `fac_shift=2`（见下表）。
  - 如果按研报定义「T+2（隔日）换仓 = 次日开盘价成交、持有 2 天」（§2 第 4 条），则 `fac_shift=1, price_col="open", rebalance_periods=(2,)` 的时间索引**恰好就是研报口径**（`t` 收盘信号 → `t+1` open 成交 → 持有 2 个 open-to-open bar 到 `t+3` open 调仓）。

| `fac_shift` | 行 `u` 上的因子来源（相对 `u` 收盘） | 调仓执行价时点 | 首次建仓日（本样例） | 首收益 bar 区间 | AP 首行 `trade_date` 标签 | 首行 `ret_3`（手算） | 相对信号 `t=0` 收盘到首次买入 open 的交易日 lag |
|---:|---|---|---|---|---|---:|---|
| `None` | 不 shift（行 u 原始因子 F(u)） | `open` 价格，在幸存首日行 `u=0` 的 open 建仓 | `2026-01-05` | `open(01-05) → open(01-06)` | `2026-01-06` | `+0.20000000` | 0 个交易日（**未来函数**：信号当日早盘成交） |
| `0` | 不 shift（行 u 原始因子 F(u)） | `open` 价格，在幸存首日行 `u=0` 的 open 建仓 | `2026-01-05` | `open(01-05) → open(01-06)` | `2026-01-06` | `+0.20000000` | 0 个交易日（**未来函数**：信号当日早盘成交） |
| `1` | shift(1)（行 u 因子 = F(u−1)） | `open` 价格，在幸存首日行 `u=1` 的 open 建仓 | `2026-01-06` | `open(01-06) → open(01-07)` | `2026-01-07` | `-0.08333333` | 1 个交易日（次日开盘，T+1 open） |
| `2` | shift(2)（行 u 因子 = F(u−2)） | `open` 价格，在幸存首日行 `u=2` 的 open 建仓 | `2026-01-07` | `open(01-07) → open(01-08)` | `2026-01-08` | `+0.36363636` | 2 个交易日（第 2 日开盘，跳过 T+1 全天） |

### 4.5 「差一天差多少 bp」精确量化

给两种最常见误读各算一笔账（均由纯 Python 手算序列对拍 AP 输出计算）：

**(A) 把 `fac_shift=1, price_col=open` 误当成「次日开盘后的再下一天开盘才进场（T+2 open 建仓）」，即评估持仓早晚 1 天的错位成本**：
- 首信号日 `t=0`（`01-05`）收盘：按 `fac_shift=1` 组合实际在 `01-06` open 买入 q3=A，第一根 bar（`01-06 open → 01-07 open`）**A 跌了 `-8.3333%`（`-833.33 bp`）**；如果本想在 `01-07` open（晚一天）才建仓，则避开这 `-833.33 bp`，但在下一根 bar（`01-07 open → 01-08 open`）才进场拿 **`+36.3636%`**。
- 若把「进场晚 1 天」的序列与实际序列**按同一个交易日标签并排比较**（即比较第 `i` 个 bar 实际赚的 `ret[i]` 与晚一天仓位在该标签日对应的 `ret[i+1]`），前 12 个 bar 的单 bar 收益差（`ret[i] - ret[i+1]`）最大达 **`4469.70 bp`（44.70 个百分点）**，前 5 对分别为 `-4469.70, +4090.91, -1406.93, +2063.49, -3611.11 bp`；按复利净值比较，前 12 根 bar 实际顶腿净值倍数 `1.83248` 与错位 1 天序列净值倍数 `1.93243` 相差 **`-5.17%`**（相对净值偏离 `5.2%`）。这说明**时间索引差 1 天在日频价量因子上完全不是小噪声，而是足以翻转方向和显著改变显著性的量级**。

**(B) 直接对比 `fac_shift=1`（次日 open 建仓）与 `fac_shift=2`（第 2 日 open 建仓）两套 `returns_dict` 在相同标签日期上的收益差**（bins=3, 费率 0）：
- 两者非空标签公共日期为 `2026-01-08` ～ `2026-01-22` 共 **11 个交易日**（`fac_shift=1` 首个标签 `01-07` 在 `fac_shift=2` 中尚不存在；`fac_shift=2` 还多一根 bar 落在 `NaT` 行上）。
- 在这 11 个公共标签上，两套组合由于**调仓相位也错开 1 天**（`fac_shift=1` 在 `u=1,3,5,...` 调仓，`fac_shift=2` 在 `u=2,4,6,...` 调仓），部分 bar 恰好持同一股票（收益差 `0 bp`），其余调仓交错 bar 收益差实测为：
  `01-08: 0.00 bp`，`01-09: +212.12 bp`（`fs1 - fs2`），`01-12: 0.00 bp`，`01-13: -676.33 bp`（最大单日绝对差 **`676.33 bp`**），`01-14: 0.00 bp`，其余后续 bar 交替出现 `0 bp` 与百 bp 级差异（完整 13 行 `same_bar_window_top_leg_diff_bp` 已存于 `probe_2` JSON）。
- 累计效果：在公共 11 个标签上复利累计收益 `fac_shift=1` 为 **`+99.9066%`**，`fac_shift=2` 为 **`+110.8775%`**，两者净值比偏离 **`-5.20%`**（`n1/n2 - 1 = -5.2025%`）。
- 另对比「无 lag（`fac_shift=None/0`）的未来函数收益」与「`fac_shift=1` 的次日开盘收益」在同一 bar 窗口的差异（bins=4 单票顶腿）：例如 bar `01-07 open → 01-08 open` 上 `fac_shift=0` 用当日（`01-07`）因子收益为 `+0.10`，而 `fac_shift=1` 用前一日（`01-06`）因子收益为 `+0.36364`，相差 **`+2636.36 bp`**；bar `01-09 open → 01-12 open` 差 **`-1904.76 bp`**。**说明 `price_col="open"` 配 `fac_shift=None`（或 `0`）绝对不可用于报告检验——那是把收盘信号拿到当天早上开盘成交的严重未来函数。**

### 4.6 `all_dates[::2]` 与 `global_date_id // 2` 分组起点与相位平移实测

源码机制（`FactorAnalyzer.py:560–599`）：
- 先按 `factor.is_not_null()` 过滤（`:560`），再算 `price_fut = shift(-1)` 并 `.filter(pl.col("price_fut").is_not_null())`（`:569`），**然后**才取 `all_dates = df[trade_date].unique().sort()`（`:578`）、`rebalance_dates = all_dates[::period]`（`:579`）。
- `global_date_id = pl.col(trade_date).rank(method="dense") - 1`（`:590`，注意这里没有 `.over(...)`，是全表 dense rank，数值等价于每个日期在 `df` 幸存唯一日期排序中的序号 `0,1,2,...`）；`g = global_date_id // period`（`:598`）。
- **两者关系裁决**：因为 `all_dates` 和 `global_date_id` 都是在同一个已过滤 `df` 上生成的，对整数 `period` 而言，第 `g` 组覆盖的恰好是 `all_dates[g*period : (g+1)*period]`，其首日期正是 `all_dates[::period]` 的第 `g` 个元素。**所以 `all_dates[::period]` 与 `global_date_id // period` 彼此严格对齐，不会出现错位**；它们的共同起点是**「`df` 过滤后第一个幸存日期」**（既不是自然周首日，也不是外部指定基准日，也不是原始未过滤面板首日，更不是跳过 null 前的第一行 `t=0`）。

**相位平移实测表**（由 `probe_2` 跑通并断言纯 Python 手算调仓日 == AP `agg_dfs_dict` 非零换手日期）：

| 场景 | `fac_shift` | 实际调仓执行日期列表（`agg_dfs_dict` 非零换手日期 = 手算调仓日） | 相对基准序列的变化 |
|---|---:|---|---|
| 完整 15 日面板 | `None` / `0` | `01-05, 01-07, 01-09, 01-13, 01-15, 01-19, 01-21` | 锚定原始首日 `01-05` |
| 完整 15 日面板 | `1` | `01-06, 01-08, 01-12, 01-14, 01-16, 01-20, 01-22` | 因 `shift(1)` 使首日 `01-05` 因子为 null 被丢，锚定到 `01-06` |
| 完整 15 日面板 | `2` | `01-07, 01-09, 01-13, 01-15, 01-19, 01-21` | 首日 `01-05, 01-06` 因子 null 被丢，锚定到 `01-07` |
| **面板起点后移 1 天**（删掉 `01-05` 全部行） | `None` / `0` | `01-06, 01-08, 01-12, 01-14, 01-16, 01-20, 01-22` | **全部调仓相位平移 1 个交易日**（原奇数索引日改偶数索引日） |
| **面板起点后移 1 天**（删掉 `01-05` 全部行） | `1` | `01-07, 01-09, 01-13, 01-15, 01-19, 01-21` | **全部调仓相位平移 1 个交易日**（新首日 `01-06` 的因子还要 `shift(1)`，其前值 `01-05` 已不在面板内，故新首日因子也 null → 幸存首日为 `01-07`） |
| **面板起点后移 1 天** | `2` | `01-08, 01-12, 01-14, 01-16, 01-20, 01-22` | 同样整体平移 |
| **中间某日全截面因子为 None**（把 `t=5` 即 `01-12` 原始因子全置 None，`fac_shift=1` → 行 `u=6` 因子全 null） | `1` | `01-06, 01-08, 01-12, 01-15, 01-19, 01-21` | **不只平移，还发生收益空洞与相位翻转**：行 `u=6`（`01-13`）被整日从 `df` 剔除 → ① `returns_dict` 非空标签序列由 `…, 01-09, 01-12, 01-13, 01-14, …` 变成 **`…, 01-09, 01-12, 01-14, 01-15, …`（`01-13` 标签直接消失）**；② 调仓日跳过 `01-14` 直接到 `01-15` 且后续全部换相位。 |

**给 `#403` / `#405` 的直接结论**：
1. 用 `rebalance_periods=(2,)`（整数周期）时，调仓相位由**输入切片首行和截面 null 过滤结果**决定。对同一因子在不同窗口切片（滚动窗、样本外分段测试、删除首日）下跑，**调仓日会不一致，分段拼接净值会产生边界错位与换手重复/缺失**！
补充实测「整日因子 null 的收益压缩」（同一实验 `t=5` 原始因子全 None，`fac_shift=1` 使行 `u=6` 被整体剔除）：标签 `01-14` 行的 `ret_3 = +0.111111`（`+11.11%`），它恰好等于 A 在 `open(01-12)=18` 到 `open(01-14)=20` 的 **2 个交易日跨度收益 `20/18 - 1`**（而正常的 `01-12→01-13` 单 bar 收益应为 `-11.11%`、`01-13→01-14` 单 bar 应为 `+25%`）。原因正是行 `u=6` 在 `:560` 先被删，随后 `:565` `price.shift(-1)` 从剩余行里取下一行价格，导致前一行 `u=5` 的 `price_fut` 直接跨到 `u=7`，收益被压缩并贴错标签。

2. 若需要固定日历调仓相位（例如严格每 2 个交易日按全市场交易日历相位、或周频固定周五/周一调仓），两种办法：
   - **纯外部零 fork 办法**：统一固定全市场交易日历切片起点（永远从同一基准日起切所有窗口），并把输入面板上无因子/不可交易的行**先在 wrapper 处理成显式规则**，或直接用**字符串日历频率**（`rebalance_periods=("W",)` 等走 `_rebalance_date`（`:443–532`），按 `%Y-%W` 周键分组取每周最大 `trade_date`，不依赖 `all_dates[::period]` 相位——但注意 `:605–631` 字符串周期下 `g` 由 `rebalance_flag.cum_sum()-1` 计算，而 `:775` `rebalance_mask` 用的是未过滤前算的 `rebalance_dates`，同样需要完整截面验证）。
   - **正式 `tradable_sim` / `report_sim` 自研时显式传入 `rebalance_calendar`（外部交易日历锚定的调仓日序列）**，不要把回测正确性交由 `all_dates[::period]` 隐式锚定。

### 4.7 `price_fut` 为 null 与 `fill_null(0.0)` 对持仓权重、份额和收益的具体影响（实测）

先把 `:560–723` 的数据管线拆成 4 步看（这是理解所有缺失行为的钥匙）：

1. **`:560` 先丢 `factor.is_not_null() == False` 的行**（只丢 null，**不丢 NaN**）。
2. **`:563–569` 算价格与 `price_fut`**：
   - `price = when(price == 0).then(None).otherwise(price)`（`:564` 把 0 价转 null）；
   - `price_fut = when(price.shift(-1).over(symbol) == 0).then(None).otherwise(price.shift(-1).over(symbol))`（`:565–568`；注意 `.over(symbol)` 在已按 `[trade_date, rank]` 排序的 `df` 上做，同一股票内部就是日期升序，**取的是该股在「未被 `:560` 剔除」的剩余行中的下一行价格**）；
   - **`.filter(pl.col("price_fut").is_not_null())`（`:569`）只过滤 `price_fut` 为 null 的行，不过滤当前 `price` 为 null 的行！**
   - `fut_ret_1 = price_fut / price - 1`（`:571`），`fut_ret_1 == -1` 置 null（`:574`）。
3. **epoch 归属与 `holdings` 网格**：
   - `rebalance_df = df_o.filter(rebalance_mask)`（`:633`）只取**调仓日 `r_g` 仍活在 `df` 里的股票**；随后 `df` 与 `rebalance_df` 按 **`[symbol, g]` 做 inner join**（`:640–644`）→ **某股票若没出现在 `r_g` 的 `rebalance_df` 中，它在整个 epoch `g` 内被 inner join 掉，之后中途恢复价格也不会在本 epoch 买回！**
   - 之后构造 `full = holdings.join(date_g, on="g", how="inner").join(df_small, on=[symbol, trade_date, g], how="left")`（`:660–680`）：`holdings` 是 `r_g` 入选的全部股票，`date_g` 是该 `g` 在 `df` 中出现过的全部日期 → **网格里包含「调仓日入选、但后续某天被 `:569` 滤掉的股票 × 该天」的格子**。左连接不到行时 `w` 为 null、`fut_ret_1` 为 null，在 `:682–685` 被 `fill_null(0.0)` 填成 `0.0`。
4. **权重前向填充与 `fut_ret_1` 填 0 的耦合**：
   - `w0 = when(w > 0).then(w).otherwise(None)` → **`w0.forward_fill().over([symbol, g])`**（`:689–697`）：即使某行 `w` 因左连接被填了 `0.0`，`w0` 也不认 `0.0`（转为 None）而继续前向保留最初建仓权重。
   - `cum_ret = (1 + fut_ret_1).cum_prod().over([symbol, g])`，其中 `fut_ret_1` 已被 `fill_null(0.0)` 填成 0 → **该缺失 bar 乘数因子 `(1+0)=1`，`cum_ret` 走平**；随后 `raw_w = w0 * cum_ret_lag`，`w = raw_w / sum(raw_w).over([date, quantile])`（`:714–723`）。
   - **所以 `fill_null(0.0)` 的真实效果不是「把股票踢出权重再分给其他股」，而是「让该股保持留在组合分母里、当根 bar 按 0% 收益计算」**：组合的 `w` 之和仍为 `1.0`（**分位组合永远 100% 满仓，没有任何现金权重**），其他正常股的 `w` 被分母中的该股份额稀释/摊薄；在调仓边界上，冻结的 `cum_ret` 还会决定该股带到来一次调仓 open 的 `w_prev`（进而参与换手计算并被当作可卖出权重交易）。

下面全部用实测内部 `w` / `r1` 与 `returns_dict` 数值说明（均设置在第 2 个 epoch：调仓日 `r_g = 2026-01-12`（行索引 `u=5`），第二 bar 行 `u=6`（`01-13`），其 `fut_ret_1` 指向 `u=7`（`01-14`）的 open；`returns_dict` 中该 bar 的标签为 `2026-01-14`）：

#### 案例 1（`fill_null(0.0)` 稀释效应精确量化）：q1 中两只股 C、D，D 在 `u=7`（`01-14`）的 `open` 置为 `None`（`bins=3, fac_shift=1`）

- 在 `u=5`（`01-12` 调仓日）C、D 正常入选 q1 并各配 `w0=0.5`；`u=6`（`01-13`）D 的 `price_fut` = `open(D, u=7) = None` → D 被 `:569` 从当行 `df` 剔除，但因 D 在 `holdings` 中，仍由 `full` 网格保留在 q1。
- 实测在 `trade_date = 2026-01-13, g = 2, quantile = 1` 上 AP 内部权重与收益：
  - **C**：`w_C = 0.3030303030`（`= 10/33`），`r1 = +0.0909090909`（C 正常价格，真实 `open(01-13)→open(01-14)` 收益 `24/22 - 1 = +1/11`）；
  - **D**：`w_D = 0.6969696970`（`= 23/33`），**`r1 = 0.0`（`fill_null(0.0)` 填入）**；组合内 **`w_C + w_D = 1.0`**（D 的权重没有被拿出来分给 C！）。
- `returns_dict` 标签 `2026-01-14` 的实测 `ret_1 = +0.0275482094`（`+2.7548%`）= `0.3030303*0.09090909 + 0.6969697*0`（纯手算完全一致，差 `0.0`）。
- **与「停牌不可交易则资金临时给唯一可交易股 C」对照**：若把权重重归一到 C，该 bar `ret_1` 应为 `+0.09090909`（`+9.0909%`）→ **AP 的 `fill_null(0.0)` 使该 bar 少赚了 `6.3361%`，即单 bar 差 `-633.61 bp`**。
- 漂移延续：因 D 的 `cum_ret` 在 `u=6` 走平，到下一调仓日 `01-14` open 时 D 从 epoch 2 带过来的漂移权重实测为 **`w_prev = 0.678284`**（相对 C 的涨幅被少记了一次 D 的真实波动）；随后 AP 在调仓计算中把这份 `w_prev` 当作普通持仓参与 `buy/sell` 换手（若 D 调出组合则产生卖出换手和印花税，**仿佛停牌股在 `01-14` 开盘可以自由卖出**）。

#### 案例 2：单票分位中的缺失、缺行、`open=0` 与其他扭曲（实测汇总表）

| 测试场景（均在基准完整面板上注入单点故障） | 关键内部权重/`r1` 实测 | `returns_dict` 实测表现（对比正常基准） | 结论 |
|---|---|---|---|
| **`open=None`（`u=7`），股票独占分位（B 在 bins=4 的 q3，`w=1`）** | 在 `u=6`（`01-13`）行：B 的 `w = 1.0`，`r1 = 0.0` | 标签 `2026-01-14` 的 `ret_3` = **`0.0`**（正常 B 在该 bar 的真实 `open` 收益为 `21/23 - 1 = -8.6957%`）；下一调仓 `u=7` B 若再次入选则正常回到组合（标签 `01-15` `ret_3 = 0.785714`） | **把该缺失 bar 的真实涨跌抹成 0%，资本像「冻结在股票里但价格不动」，不会退出或卖给别人** |
| **`open=0`（`u=7`）vs `open=None`** | `:564` 把 `price==0` 转 null，行为与 `open=None` 几乎相同：在 `u=6` 该行 `w` 保留、`r1 = 0.0` | 在 `bins=3` B 在 q2 单票：`ret_1` 与基准相同到 `01-14`（`01-14` 上 q1 不是 B），但**下一标签 `01-15` 的 `ret_1` 从基准 `-0.001190` 变为 `-0.025000`（差 `-238.10 bp`）**：因为 `u=7` 当前 `price=0` 只影响当前 `price` 列（转 None → `fut_ret_1` null → 填 0），而 `:569` **没过滤当前 `price` null**，该股若进入新 epoch `holdings` 仍会拿到 `w = 1/n` 建仓权重、却贡献 0 收益 | **`open=0` 与 `open=None` 都会制造「分到权重但收益为 0」的伪持仓；0 价格列没有显式剔除当前行** |
| **`u=7`（`01-14`）B 整行缺失（缺行，而非 `open=None`；本例 B 在 epoch 2 属 q2）** | ① 在内部行 `01-13`（`g=2, q=2`）：B `w = 1.0`，`fut_ret_1 = -0.0434782609`（**= `22/23 - 1`**：B 在 `01-13` open=`23` 到下一存在行 `01-15` open=`22` 的 **跨 2 个 bar 收益**），该行 `ret = -0.043478`；② 在内部行 `01-14`（`u=7` 调仓日）：`df` 里没有 B，`g=3` 新 epoch 持仓也不含 B（只剩旧 `g=2` 的 `df_new` 行 `w=1.0` 且 `fut_ret_1=None, ret=null`） | 标签 `01-14` 的 **`ret_2`（B 所在 q2）从正常 `-0.086957` 变为 `-0.043478`**（提前记入了 `01-13→01-15` 的跨期收益）；同时 `g=3` 新调仓组合因 B 缺席改变了 q1 成员，标签 `01-15` 的 `ret_1`（q1）从基准 `-0.001190` 变为 **`-0.050000`**，标签 `01-16` `ret_1` 从 `+0.077473` 变为 **`+0.263158`** | **缺行产生双重扭曲：① `shift(-1)` 跨缺失行把未来多日收益提前压进前一根 bar；② 该股因下一个调仓日缺行被排除出新 epoch，引发组合构成连锁变化** |
| **调仓日 `u=5`（`01-12`）该股整行缺失（`bins=3`）** | `g=2` 中只剩 D(q1)、C(q2)、A(q3) 各 `w=1.0`，**B 在 `g=2` 完全无持仓行**（`01-12` 上 B 仅有旧 `g=1` 的 `df_new` 行 `w=0.434` 用于计算从旧 epoch 卖出的换手） | 标签 `01-13`：`ret_1 = 1.2`（q1 只剩 D 单票）、`ret_2 = -0.043478`（q2 只剩 C 单票）、`ret_3 = -0.111111`（q3=A）；标签 `01-14`：`ret_1 = -0.363636`；B 在下一调仓日 `01-14` 重新进入 `g=3`（`q=1, w=0.5`）后，标签 `01-15` 的 `ret_1` 恢复为与基准完全相同的 `-0.001190` | **调仓日缺席 = 缺席整个当前 epoch 的建仓（本例整个 `01-12` 起的新 2 日周期不持有 B），并在调仓 open 被按旧漂移权重 `w_prev` 卖出计换手；直到下一个调仓日才能重新入选** |
| **调仓日 `u=5` 缺行但 `bins=4`（N 从 4 变 3）** | `g=2` 只有 3 只股票分在 **`q=1(D), 2(C), 3(A)`，没有任何股票分到 `q=4`** | `ret_4` 在部分标签为 0/NaN → 实测 **`ret_ls` 出现 1 个 NaN，`cum_ret_net_ls` 出现 1 个 null（后续行 `cum_prod` 跳过 null 继续复利）** | 分母 `n_stocks` 变小会改变分箱边界，**可能让顶部分位 `bins` 或底部分位 `1` 为空组**，导致多空腿收益出现 null |
| **调仓行 `u=5` 该股 shift 后因子为 null（原始因子在 `t=4` 置 None，`bins=4`）** | `g=2` 剩余 3 股分到 **`q=2(D), q=3(C), q=4(A)`，`q=1` 为空**！（因为 null 因子行 B 在 `:540–551` 先拿到 `pos_index=0` 和 q1 位置、占掉 `n_stocks=4` 的分母，到 `:560` 才被滤掉） | 标签 `01-13` `ret_1 = 0.0`，标签 `01-14` **`ret_1 = None`（NaN）**，`ret_ls` 与 `cum_ret_net_ls` 各 1 个 NaN/null | **null 因子「先占坑分箱、后被剔除」**：不仅该股不入选，还挤压低分位名额并把其他股票的分箱档位整体往上推 |
| **2 个股票在调仓行 `u=5` 因子同时为 null（`A,B` 在 `t=4` 置 None，`bins=3`）** | `pos=0,1` 两个 q1 坑全被 2 个 null 因子行占据后被滤掉 → **`g=2` 只剩 `q=2(D)` 和 `q=3(C)`，q1 完全为空** | `ret_1` 有 1 行 `None`（NaN）、`ret_ls` 1 个 NaN、`cum_ret_net_ls` 1 个 null（`cum_prod` 跳过该行继续复利，期末 `cum_ret_net_ls` 仍有数值） | 空组不会抛异常阻断 `run()`，而是**静默产出 `null` 收益行**；净值复利跳过该行，但均值/胜率等统计又把该行排除，二者样本口径不一致 |
| **Polars 真 `NaN` 因子（非 null）放在调仓行 `u=5`（原始 `t=4` 置 `pl.lit(float('nan'))`，`bins=3`）** | `:560` `is_not_null()` 对 `NaN` 为 **True（保留）**；Polars 排序中 `NaN` 大于所有数值 → B 拿到最高 `pos_index` → **B 进入最高多头分位 `q3`**！ | `ret_3` 无一个 NaN（`nan_ret_3_count = 0`）：标签 `2026-01-13` 的 `ret_3` 从正常持仓 A 的 **`-0.111111` 变成 B 的 `-0.041667`**；标签 `01-14` 从 A 的 **`+0.25` 变成 B 的 `-0.086957`**！ | **最危险的静默错误：Polars NaN 因子不丢行，而是被当成「最强 alpha」买进顶部分位，且不产生任何 NaN 告警** |

> 关于最后一行的输入形式说明：pandas 输入经 `pl.from_pandas` 会把 `np.nan` 转成 Polars `null`（所以 pandas 里的 `np.nan` 因子会走「null 因子」分支被 `:560` 剔除）；但如果 wrapper 用 Polars 清洗/算因子（例如 `0/0` 除法、残差计算溢出等）或在 `pl.DataFrame` 里直接放入 `NaN`，`FactorAnalyzer` 不会自动清除，**外部包装第一步必须做 `.with_columns(pl.all().exclude(...).fill_nan(None))`（对因子列与价格列显式 `fill_nan(None)`）**。

#### `fill_null(0.0)` 与份额（shares）语义总结

AlphaPurify 内部没有显式「股数（shares）」变量，而是始终用**归一化权重 `w`** 模拟买卖漂移：
- 在非调仓 bar，其等价股数逻辑为「期初等权份额买入，随后份额数固定不变、市值随 `(1+fut_ret_1)` 增长，到调仓日前一刻再按市值权重比例换仓」——这部分对连续无缺失价格的股票**是正确的份额持有漂移**（已由 `w_C=50/113` 精确验证）。
- 一旦 `fut_ret_1` 被 `fill_null(0.0)`，等价于**假设该股在停牌/缺失期间按「最后一个可见价格不变（0% 收益）」继续估值且份额不变**——这个估值近似本身在「有最后成交价可估值」时还算合理，但问题是：
  1. 跨缺失行时不是按最后价冻结，而是 `shift(-1)` 跳价把**未来多日收益提前确认或重排**（案例 2 第 3 行）；
  2. 在调仓日没有任何「该股不可卖」的阻断，AP 直接按 `w_prev` 全额计算卖出换手并扣费（`:867–876`），相当于**假设停牌股在调仓 open 能无条件按冻结价卖出成交**，回笼资金立即买新股；
  3. 如果 `price` 当根为 null 而 `price_fut` 非 null 时（例如当前 `open` 为 null 但下一根正常），`w0` 前向填充保留权重，同样按 0 收益延续并在调仓日参与换手。

### 4.8 加「开盘涨停不可买 / 跌停或停牌不可卖」掩码：外部预处理能做什么、不能做什么、fork 改哪几行

#### 纯外部预处理（零 fork 修改）的可行边界

1. **「开盘涨停不可买 / 调仓开盘停牌不买入」——部分可模拟（且只能做「同组递补」，不能做「留现金」）**：
   - 外部做法：确定调仓执行 bar `u = r_g`（例如 `price_col="open"`、`fac_shift=1` 时 `u` 对应原始信号日 `t = u - 1`），把**在执行日 `u` 开盘不可买**（一字涨停开盘、开盘停牌、上市不足 N 天等）的股票**在执行行 `u` 上的因子预先置为 null**（即在喂给 `FactorAnalyzer` 前，对应原始行 `t = u - 1` 的原始因子置 null，使 `shift(1)` 后落到行 `u` 的因子为 null），确保 `:560` 在 `u` 调仓分箱前将这些股票剔除（同时也要在 wrapper 端决定是否先物理删行以避免 `n_stocks` 虚增——物理删行又会改变 `all_dates` 相位，见 §4.6！）。
   - 效果：这些股票不会进入 `r_g` 的 `rebalance_df`，从而**本 epoch 不买入它们**。
   - **无法「留现金」的硬约束**：`w` 在 `:651` 按 `1.0 / pl.len().over([trade_date, quantile])` 赋值、在 `:722` 再按 `raw_w / norm` 归一，每根 bar 每个分位的 `w` 之和被**强制等于 1.0**。所以被禁买股票的权重会**自动等权分给同分位的其他可买股票（同组递补且超配剩余股）**，系统里**不存在现金资产或残差现金权重**（除非该分位全部不可买导致空组 NaN，那更糟）。
2. **「跌停或停牌不可卖 → 卖不出强制继续持有漂移」——纯外部预处理无法实现**：
   - 任何把因子置 null 的掩码只会阻止「进入新组合」，不会强制保留旧持仓（反倒在 `:640–644` inner join 下把该股整个 epoch 排除，或在调仓换手 `:867–876` 的 `only_prev` 分支按 `w_prev` 记为**全额卖出**）。
   - 任何把 `price`/`open` 前值填充（ffill）的预处理只会把 `fut_ret` 变成 0，但在调仓日 `:851–888` 依然计算 `w_next - w_prev` 的负差作为 `sell` 全部卖掉，并立即把回笼资金买入其他分位成员——**仍然实现了「卖出停牌股并换仓」**，违反 `tradable_sim`（卖不出继续持有漂移）。

#### 若坚持在 fork 中给 `FactorAnalyzer` 加不可成交掩码/外部权重入口，最小改动点位置

按代码耦合关系，需要同时改以下 **3 个耦合区域**（单纯改 1 处必然导致换手或净值不自洽）：

| 区域 | 精确行号（`FactorAnalyzer.py`） | 当前职责 | 支持真实掩码必须改什么 |
|---|---|---|---|
| **① 目标权重生成与归一** | `:539–560`（分箱）、`:633–653`（`rebalance_df`、内连接、`w` 赋值）、`:682–723`（`w0` 前填、`cum_ret`、`raw_w/norm` 归一） | 每个调仓日强行设 `w = 1/n` 并归一到分位总权重 = 1 | 增加外部传入的 `can_buy` / `can_sell` 布尔列或显式 `target_w` 列：对 `can_sell=False` 的已有持仓保留 `w_prev`（强制继续持有），对 `can_buy=False` 的新标的剔除其目标权重，**并引入显式现金腿（或允许总权重 `< 1` 不归一到 1）**，不能再对全分位做 `raw_w/norm` |
| **② 调仓配对与买卖成交约束** | `:798–825`（`df_init` 与 `g_pairs`）、`:851–914`（`common`/`only_prev`/`only_next` 及 `buy/sell/cost` 计算） | 对调仓日新旧 `g` 权重差直接算 `buy=max(Δw,0), sell=max(-Δw,0)`，对不在新组合中的股票全卖 | 在生成 `diff` 后对 `can_sell=False` 强制 `sell=0`、对 `can_buy=False` 强制 `buy=0`（外部递补水位或留现金差额需在此处定义清楚，否则 `sum(buy) != sum(sell)` 会破坏资金守恒）；`cost` 也必须只对**实际成交部分**计收 |
| **③ 收益聚合、现金收益与净值列** | `:943–1060`（`df_reb` join 回 `df`、`ret=w*fut_ret_1`、groupby sum、`cost` 扣减、`cum_prod`）以及 `:816` 起对 `df` 行唯一性的假设 | 用 `w` 直接乘 `fut_ret_1` 汇总分位收益，并在 `:1060/:1075` 丢弃 `cost/turnover` 列 | 若有现金腿需把现金收益纳入聚合；若改权重归一方式还需同步检查 `df` 与 `df_reb` 的 join（避免一对多 fan-out 放大 `ret`）；最好同时保留 `cost_*` 与 `turnover_*` 列输出 |

**工作量与风险评估**：以上 3 块合计涉及 **80～150 行核心逻辑改动**，且与 `df_new` 双 `g` 行拼接技巧、`g_pairs` 按 `(date, quantile)` 移位自连接等高度耦合的「巧实现」纠缠在一起，改错一处就会出现权重和不为 1、换手重复计算或收益 fan-out。
**结论（强烈建议写进 `#403` 与 `#405`）**：**不要试图在 AlphaPurify 分位引擎上补丁出 `report_sim` 或 `tradable_sim`**。报告要求的相对中证500基准超额、行业/风格敞口约束、成本罚函数 LP 目标权重 `w_t`、次日开盘成交与「买不进/卖不出」规则，全部在 AlphaPurify 能力边界之外。应由 `q_stock_skills` 自研独立的 `report_sim` / `tradable_sim`（直接消费 LP 产出的 `w_t` 或候选名单权重，外部交易日历驱动、显式现金账户/持仓份额数组），AlphaPurify 的 `calc_stats_for_period` 只用于**研究辅助对照：无特殊交易约束下的原始因子分位多空分层表现**。这样既省掉最大风险 fork 补丁，也符合建图期「`report_sim`/`tradable_sim` 以自研为主」与「因子研究/因子应用三层解耦」纪律。

### 4.9 `return_horizons=(1,2,3,4,5)` 的 IC 序列口径、`ics_dict` 与 `ic_stats_panel` t 检验

#### `ics_dict` 计算口径（源码 `calc_stats_for_horizon` `:1324–1490`）

1. **输入数据**：`_load_worker_df(base_df_path)` 读的是 `self.base_df`（`:2015–2022`），其中 **`factor` 已被 `__init__` 的 `fac_shift` 做过行位移**（若 `fac_shift` 非零），`price` 列未被 shift。
2. **未来收益定义**（`:1345–1354`）：
   - `price_fut = price.shift(-period).over(self.symbol_col)`（在 `self.base_df` 排序 `[symbol, trade_date]` 上按该股票**行号**往后数 `d` 行；若中间缺行则是该股票第 `d` 个下一存在行，不一定是市场日历第 `d` 天）；
   - `price == 0` 或 `price.shift(-d)` 为 0 时置 null（`:1346–1351`）；
   - `fut_ret = price_fut / price - 1`，`fut_ret == -1` 置 null（`:1353–1364`）。
   - **裁决问题「是否基于全截面原始收益」**：**是原始价格收益 `P[t+d]/P[t] - 1`（close 或 open 取决于 `price_col`）**，在**每个交易日截面 `group_by(trade_date)`** 上与 `(shift 后) factor` 算截面相关（`:1394–1396` / `:1457–1459`）：
     - **不剔除**分位回测中因 `price_fut` 下一日 null 而被过滤的股票（IC 是逐对非 null 相关，不需要价格连续 1 天）；
     - **不受 `rebalance_periods=(2,)` 限制**：即使每 2 天调仓，`ics_dict` 也在**每一个交易日**计算 IC（日频滚动重叠序列，非调仓日序列）；
     - **不是正交残差 α 收益**、不剔除行业/市值风格、不扣除交易成本、不相对中证500 基准取超额——它就是 `corr(factor_{t(shift后)}, raw_ret_{t→t+d})`（`rank_ic=True` 用 Spearman，`rank_ic=False` 用 Pearson）。
3. **列名与辅助列**（实测）：
   - `rank_ic=True`：`['trade_date', 'rank_ic', 'rank_ic_rolling', 'rank_ic_cum', 'autocorr']`；
   - `rank_ic=False`：`['trade_date', 'ic', 'ic_rolling', 'ic_cum', 'autocorr']`。
   - 各列公式（`:1328–1338`、`:1401–1407`）：
     - `ic` / `rank_ic`：截面 `pl.corr(factor, fut_ret, method="pearson"/"spearman")`，随后 `.drop_nans()`（在 Polars 1.35.2 下只保留非 NaN 行；Polars 2.2.0 下首尾 `null` IC 行保留，见 §1.4）。
     - `*_rolling`：`rolling_mean(window_size=self.horizon_rolling_period)`（默认 `20`，Polars 默认 `min_samples=window_size` → **前 19 个有效行是 `None`**；15 天样例里该列全为 `None`）。
     - `*_cum`：**简单累加 `cum_sum()`**（不是净值复利，是 IC 值直接相加）。
     - **`autocorr` 的真实含义**：先算 `factor_rank = factor.rank("dense").over(trade_date)`（`:1329`），再算 `lag_rank = factor_rank.shift(period).over(symbol)`（`:1333`）和截面 `pl.corr("factor_rank", "lag_rank", method="pearson")`（`:1337`）——**它是「已 shift 因子的 dense 排名」与其自身滞后 `period` 行排名的 Pearson 相关（因子秩自相关，且滞后天数等于当前 IC 的 horizon `d`，不是固定 1 日自相关，也不是原始因子值自相关）**。注意它对原始 `df`（含 null 因子行）计算，再 left-join 到 IC 表上，因此尾部 `IC` 为 null 的行仍可能带有非 null 的 `autocorr`（实测末行 `autocorr = -0.2` 而 `rank_ic = None`）。
4. **IC 日期标签（`ics_dict` 没有 `shift(-1)`）与无前视组合对照**：
   - 与 `returns_dict` 不同，`ics_dict` 的 `trade_date` 保持**原始行 `u=t` 的日期**（即未来价格 `P[t]` 所在的那个 bar 日期）！
   - 因此在 `price_col="open", fac_shift=1` 下：`ics_dict[1]` 标签 `t` 这一行的 IC = `corr(F(t−1), open[t+1]/open[t] - 1)` —— **它的 `trade_date` 标签是建仓 bar 的日期 `t`，而因子实际来自前一交易日 `t-1` 收盘**（与分位回测对齐良好：`returns_dict` 首收益 bar 是 `open[t]→open[t+1]`，`ics_dict` 首有效 IC 也在 `t` 标签行对应 `open[t]→open[t+d]`！实测 `ics_dict[1]` 标签 `01-06` 的 RankIC = `-0.8`，正好对应该建仓 bar `open(01-06)→open(01-07)` 的收益截面与 `01-05` 因子秩的相关）。
   - 但若把 `ics_dict` 与外部「信号日因子表」按日期直接 join，在 `fac_shift=1` 下会错配 1 天（`ics_dict` 标签是执行日 `t`，信号日应是 `t-1`）。下面给出在标签 `2026-01-06`（`u=1`）上 4 种组合的精确手算对拍（误差均 `< 1e-15`）：

| `price_col` | `fac_shift` | `ics_dict[1]` 标签 `2026-01-06` 的 RankIC（AP = 手算） | 实际使用的因子收盘日 | 实际收益窗口 | 是否未来函数 / 标签含义 |
|---|---|---:|---|---|---|
| `open` | `None` / `0` | **`+0.4`**（手算 `0.4`） | `2026-01-06`（`t` 当天收盘） | `open(01-06) → open(01-07)` | **严重未来函数**：用 `01-06` 收盘因子解释当天 `01-06` 早盘 open 起的收益 |
| `open` | `1` | **`-0.8`**（手算 `-0.8`） | `2026-01-05`（`t-1` 收盘） | `open(01-06) → open(01-07)` | **无未来函数，与次日开盘建仓一致**；但 IC 标签 `01-06` 是**执行 open 日**而非信号日 `01-05` |
| `close` | `None` / `0` | **`+0.4`**（手算 `0.4`） | `2026-01-06`（`t` 收盘） | `close(01-06) → close(01-07)` | **无未来函数的 T+1 close-to-close IC**，且标签 `t` = 信号日 = 收益起点收盘日（标签最直观） |
| `close` | `1` | **`+0.8`**（手算 `0.8`） | `2026-01-05`（`t-1` 收盘） | `close(01-06) → close(01-07)` | 无未来函数，但跳过了 `t` 日全天，从 `t-1` 信号推迟到 `t` 收盘才起算（**lag 多算了 1 个 close**，即对应「隔一天收盘成交」而非次日开盘） |

   - 对研报 `Alpha Model IC = corr(E_t(ε_{t+1}), ε_{t+1})` 想测「次日开盘买入后的 d 日收益」时：`price_col="open"` 的无前视正确参数是 **`fac_shift=1`**（执行行标签为 `t`，对应信号 `t-1` 收盘）；若想测标准「收盘到收盘」`close[t] → close[t+d]` IC，则 `price_col="close", fac_shift=None` 时标签直接是信号日 `t`。两者差别就是开盘价 vs 收盘价基准与 `t` 日内盘中收益归属，在 `#405` 里必须写清楚报告 `d` 日收益的价格基准定义（研报价量因子用收盘价序列计算特征、`R_{t+d}` 研报未在摘录段落明确写 open 还是 close 口径，但组合回测 7) 明确「次日开盘价模拟成交」——这属于 `#400`/`#405` 需要拍板的口径细节，不能混用）。

#### `ic_stats_panel` 字段名与精确公式（`FactorAnalyzer.py:1409–1425`、`:1472–1488`、`:2098`）

- 形态：pandas DataFrame，每个 `return_horizons` 元素一行。实测列名与顺序：
  `['period', 'Mean Rank IC', 'Std', 'Skewness', 'Kurtosis', 't-stat', 'p-Value', 'IR']`（当 `rank_ic=False` 时首指标列名为 `'Mean IC'`）。`period` 列因 `pd.DataFrame` 浮点推断实测显示为浮点（如 `2.0`）。
- 各字段精确计算公式（`vals` 为剔除 NaN 后的 IC 序列，`N` 为有效 IC 个数）：

| 字段 | 代码与精确公式 | 注意点 |
|---|---|---|
| `Mean Rank IC` / `Mean IC` | `pl.col(...).mean()` → `mean(vals)` | 算术平均 |
| `Std` | `np.nanstd(ic_values, ddof=1)` → **`std(vals, ddof=1)`（样本标准差，分母 `N-1`）** | 非总体标准差 |
| `Skewness` | `scipy.stats.skew(vals, nan_policy="omit")` | 默认 `bias=True`（未做无偏修正的三阶矩偏度 `m3/m2^1.5`） |
| `Kurtosis` | `scipy.stats.kurtosis(vals, fisher=True, nan_policy="omit")` | **超额峰度**（正态分布为 0），默认 `bias=True` |
| **`t-stat`** | `scipy.stats.ttest_1samp(ic_values, 0.0, nan_policy="omit")` → **`t = mean(vals) / (Std / √N)`**，自由度 `df = N - 1` | **普通单样本 Student t 检验，无 Newey–West 自相关修正、无重叠窗口调整**！`d=2..5` 的 `d` 日收益相互重叠导致 IC 序列正自相关，普通 t-stat 会系统性高估显著性 |
| `p-Value` | 上述 `ttest_1samp` 的双尾 p 值 `2 * P(T_{N-1} > \|t\|)` | 与 `t-stat` 同来源 |
| **`IR`** | **`IR = mean(vals) / Std`（`std ddof=1`，`std != 0` 否则 NaN）**（`:1415`/`:1478`） | **未年化！** 不乘 `√252`，更不乘 `√(252/d)`。研报 `IR` 年化公式是 `(mean/std)*√(252/d)`（p.17）；研报 `Alpha Model` 用的是 `TStat`（日度 `t=1`），二者不要拿 AP 的 `IR` 直接对照 |

- **手算对拍实测结果**（`probe_2` 对 `d=1..5`、`rank_ic=True/False`、`fac_shift=1/None` 全组合验证）：纯 Python 手算 `mean/std(ddof=1)`、`t = mean/(std/√N)` 与 `IR = mean/std` 同 AP 差最大为：**IC 值差 `≤ 2.2e-16`，Mean 差 `0.0`，Std 差 `≤ 5.55e-17`，t-stat 差 `≤ 4.44e-16`，IR 差 `≤ 2.22e-16`**。
- 具体样例（`fac_shift=1, rank_ic=True`）：

| `d` | 有效 IC 样本数 `N` | `ics_dict[d]` 行数（Polars 1.35.2 / 2.2.0） | `Mean Rank IC` | `Std` | `t-stat`（手算=AP） | `p-Value` | `IR = Mean/Std` |
|---:|---:|---|---:|---:|---:|---:|---:|
| 1 | 13 | `13` / `15` | `-0.33846154` | `0.42727521` | `-2.85609933` | `0.01445815` | `-0.79213943` |
| 2 | 12 | `12` / `15` | `+0.05000000` | `0.71921675` | `+0.24082459` | `0.81412076` | `+0.06952007` |
| 3 | 11 | `11` / `15` | `-0.18181818` | `0.37367949` | `-1.61374306` | `0.13765792` | `-0.48656184` |
| 4 | 10 | `10` / `15` | `+0.06000000` | `0.66030296` | `+0.28734789` | `0.78035234` | `+0.09086738` |
| 5 | 9 | `9` / `15` | `-0.20120206` | `0.34642893` | `-1.74236652` | `0.11961333` | `-0.58078884` |

- **对接建议**：外部 bridge 读 `ics_dict[d]` 时，**先 `dropna(subset=["ic" if not rank_ic else "rank_ic"])`**，并用 `N = 非空 IC 数` 核对 `ic_stats_panel` 的 `t-stat`（`N` 对得上，t 值就能复算到 `1e-15`）。研报主口径的 Factor Return/IR（含截面联合回归、252/d 年化、按 `d` 调整的 t 检验）与 Alpha Model Pearson IC 均应在自研 numpy/polars 模块计算（见 §5.4），AP 的 RankIC/t 检验只做辅助对照。

### 4.10 其他影响时间/频率运行的实测工程坑（供接入防御）

1. **`map_freq` 对日频数据返回 `"20d"`**（`:281–282`：`1*d <= seconds < 5*d` 映射 `"20d"`）：
   - `self.freq` 默认不是 `"1d"` 而是 `"20d"`，导致 `_aggregation`（`:411–441`）和月度收益分支（`:1159–1177`）走 `strftime("%Y-%m")` 按月分组（列名却叫 `monthly_ic_sum` / `monthly_ret_*`）；`ic_monthly_panel` 在 `freq == "20d"` 下是「按自然月把每日 IC **直接求和**」（`pl.col("rank_ic").sum()`），月度 IC 波动未除以交易日数，且 `monthly_pivot_ic` 在 `:2101` 做 `.pivot(index="agg_date", columns="period", values="monthly_ic_sum")`。
2. **`self.td` 只看第一个标的的前两行，且间隔 ≥5 自然日时 `freq` 变 `"1y"` 导致 `run()` 崩溃（实测）**：
   - `:215` `self.td = self.base_df[trade_date][1] - self.base_df[trade_date][0]`：`self.base_df` 按 `[symbol, trade_date]` 排序，取的是**排第一只股票（字典序最小 symbol）的前两行时间差**，不是全市场采样间隔。若该股恰好是周五与下周一（3 天）仍 < 5 天没问题；但如果该股前两行间隔 ≥ 5 个自然日（例如头部缺失前 5 天数据，实测让 `S0` 第 2 行落在第 6 天后 → `td = 6.0 天`），`map_freq(6d)` 返回 **`"1y"`**。
   - 实测结果：构造 30 股 35 个日历日、`S0` 前两行间隔 `6` 天的面板，`fa.freq == "1y"`，`fa.run()` 抛 **`ValueError: cannot concat empty list`**，崩溃位置在 `run_stats_parallel` 的 **`FactorAnalyzer.py:2067`**（`monthly_ls = pl.concat([... for ... if m.height > 0])`：当 `freq == "1y"` 时 `calc_stats_for_period` 在 `:1179–1182` 返回空表 `pl.DataFrame()`，`m.height == 0` 全部被列表推导过滤 → `pl.concat([])` 报错；而 IC 部分 `_aggregation` 返回的 `pl.Datetime()`（`:440` 把 DataType 当 DataFrame 赋值）若走到 `:2099` 也会因没有 `.with_columns` 而失败）。**结论：喂给 `FactorAnalyzer` 的每只标的必须保证前两个时间戳间隔均匀为 1 个交易日（或显式传 `analysis_cfg["agg_freq"]` 做测试，日频下建议显式设 `agg_freq="1mo"` 并单独验证——本次未测 `agg_freq` 非 None 分支，列为待验证项；最稳妥仍是保持面板首标的头部日期完整均匀，或忽略 `ic_monthly_panel`/`ls_monthly_panel` 月表输出、外部按月自行聚合 IC/收益）。**
3. **年化口径与 `self.days` 陷阱**：
   - `self.days = (self.base_df[trade_date][-1] - self.base_df[trade_date][0]).days`（`:216`，首标的最后减首行的**自然日数**；15 个工作日面板 = `18`）。
   - 年化波动率用 `annual_factor = 365.25 / (self.days / n_periods)`（`:1068–1070`，`n_periods = len(df_result)` 含末行 `NaT` 行）。15 日样例下 `annual_factor = 365.25/(18/13) = 263.85`（不是 252）。
   - 年化收益率用 `ann_ret = cum_nv[-1] ** (365.25 / self.days) - 1`（`:1081`/`:1231`/`:1270`）：分子 `cum_nv[-1]` 只复利了 `n_periods` 根交易 bar 的收益（15 日样例只跨 `17` 个自然日），指数却用 `365.25/18`，**天数分子分母口径不完全自洽**；且对短窗口或高波动样例会把净值做高次幂（15 日合成样例 `cum_ret_net_3 = 1.771` 年化后 `Ann. Return` 实测高达 **`109327.35`（109,327 倍）**，完全失真）。
   - 若 `cum_nv[-1] < 0`（例如做空分位每日重置收益导致 `cum_ret_net_s_1` 变负，或 `syn_price` 负净值），小数次幂产生 `RuntimeWarning: invalid value encountered in scalar power` 且 **`Ann. Return = NaN`**（`probe_4` 实测在全部价格 ≥ 10 的干净正价格上触发 `cum_ret_net_s_1 = -0.356` → `s_stats` 的 `Ann. Return` 为 NaN 并伴随该 RuntimeWarning）。
   - **接入铁律**：AlphaPurify 的 `Ann. Return / Ann. Sharpe / Ann. Sortino / Ann. Calmar` 只作粗参考展示；报告与正式研究的年化指标必须由自研代码按 **252 个交易日**和明确定义的交易日样本数 `T` 计算。

---

## 5. 必测问题 3：合成价格列 `syn_price` 技巧验证

### 5.1 合成纯 α 序列构造与「价格/α 下标偏移」推导

**合成面板**：`N=40` 只股票 × `T=120` 个工作日（`2025-06-02` 起），2 个连续风格暴露 `S1_t, S2_t`（截面随时间小幅波动）+ 4 个行业（取 `drop_first` 3 个行业哑变量 `D_ind`）+ 截距构成每日截面矩阵 `X_t`（`40×6`）。
- 生成原始特质收益 `α_raw[t] = 0.008 * F[t-1] + N(0, 0.008^2)`（`F` 为日度截面标准正态因子），对每天做截面 OLS 投影：`alpha_eps[t] = α_raw[t] - X_t @ lstsq(X_t, α_raw[t])`。
- **正交纯度与总收益一致性实测**：`alpha_eps` 日最小/最大值分别为 `-0.03856` 和 `+0.03770`（约 `±3.8%`，天然 `1+α > 0`）；再叠加风格收益（日 std 各 `1.0%`）和行业收益（日 std `1.2%`）合成总收益 `R_total = S1*f1 + S2*f2 + ind_fr + alpha_eps`，**对 `R_total` 重新做截面 OLS 取残差，与 `alpha_eps` 最大差 `< 1e-12`**（实测 `6.6e-16`）——`alpha_eps` 就是严格的「剔除行业与风格后的正交残差 α 收益」。
- 真实总收益收盘价：`close_px = 100 * cumprod(1 + R_total)`。

**两种基点约定（`alpha` 下标从 0 开始，`alpha[k]` 是第 `k` 个交易日的 α 收益）**：

1. **P2（题目给的公式 `syn_price[t] = 100 * cumprod(1 + alpha_ret)[t]`）**：`syn_price[t] = 100 * prod_{k=0}^{t} (1 + α_k)`（把第 `t` 天 α 也乘进去了）。
   代数恒等式（连乘约分 telescoping）：
   `syn_price[t+d] / syn_price[t] - 1 = prod_{j=t+1}^{t+d} (1 + α_j) - 1`。
   → **1 日价格收益 `price[t+1]/price[t] - 1` 恰好等于 `α_{t+1}`（下一天的 α），不是 `α_t`**！对 horizon `d` 则等于**下 `d` 个交易日 `t+1..t+d` 的复利累计 α 收益**（既不是 `t..t+d`（那是 `d+1` 天），也不是简单求和）。
2. **P1（价格水位口径：`syn_price[0] = 100`，`syn_price[t] = 100 * prod_{k=0}^{t-1} (1 + α_k)`）**：
   `syn_price[t+1] / syn_price[t] - 1 = α_t`（1 日价格相对收益恰好等于**当日 `t` 的 α**）；horizon `d` 的价格相对收益 = `prod_{j=t}^{t+d-1}(1 + α_j) - 1`（`t..t+d-1` 共 `d` 天的复利 α 收益）。

又因为 `FactorAnalyzer` 在 IC 上算的是 `corr(factor_on_row_t_after_shift, price[t+d]/price[t]-1)`（行 `t` 的 `fac_shift` 后因子为 `F[t - fac_shift]`），得到**精确恒等式**：

| `syn_price` 约定 | `fac_shift` | `ics_dict[d]` 在标签 `t` 的 IC 精确等于 |
|---|---:|---|
| P2（`100*cumprod(1+α)`） | `0`（或 `None`，`0` 不触发 shift） | **`corr( F_t , prod_{j=t+1}^{t+d}(1+α_j) - 1 )`**（`d=1` 时即 `corr(F_t, α_{t+1})`） |
| P2（`100*cumprod(1+α)`） | `1` | `corr( F_{t-1} , prod_{j=t+1}^{t+d}(1+α_j) - 1 )`（信号与 α 之间多隔了 1 天 α，**错位 1 天**） |
| P1（不含当日 α 的水位） | `0` | `corr( F_t , prod_{j=t}^{t+d-1}(1+α_j) - 1 )`（`d=1` 时为 `corr(F_t, α_t)`，**当日同期相关，非预测**） |
| P1（不含当日 α 的水位） | `1` | **`corr( F_{t-1} , prod_{j=t}^{t+d-1}(1+α_j) - 1 )`**（`d=1` 时为 `corr(F_{t-1}, α_t)`：信号 `t-1` 收盘 → 下一天 `t` 的 α，**标签 `t` 恰好是 α 实现日**） |

### 5.2 手算 IC vs AlphaPurify 实测 IC 对拍

配置：`FactorAnalyzer(price_col="p"(syn_price), fac_shift=0或1, return_horizons=(1,2,3))`，`research_cfg` 中 `bins=5, rebalance_periods=(2,), overnight="on", base_rate=(0.02,), fee_rate=(0.0,), slippage_rate=(0.0,), tax_rate=(0.0,), tax_rate_direction=("sell",)`，`analysis_cfg` 分别测了 `rank_ic=False`（Pearson IC，`ics_dict` 列 `ic`）和 `rank_ic=True`（RankIC，`ics_dict` 列 `rank_ic`）。

下表汇总全样本所有有效 `t`（`T-d` 个有效 horizon 行，已逐一手算对拍；`dc` 为与价格比率手算值的最大绝对误差）：

| 合成价格约定 | `fac_shift` | `d` | `ics_dict` 标签日 `t` 的因子来源 | 标签 `t` 行 `price[t+d]/price[t]-1` 包含的 α 日窗口 | `d` 个 α 日的**复利**收益手算 IC 与 AP 最大差 | 同窗口 α **简单求和**手算 IC 与 AP 最大差 |
|---|---:|---:|---|---|---:|---:|
| P2：`100*cumprod(1+α)`（含 t 日 α） | `0` | 1 | `F(06-09)`（信号日 `06-09` 收盘）（= 标签日当日收盘） | `06-10 ～ 06-10`（共 1 个交易日 α） | `4.44e-16` | `0.000000` |
| P2：`100*cumprod(1+α)`（含 t 日 α） | `0` | 2 | `F(06-09)`（信号日 `06-09` 收盘）（= 标签日当日收盘） | `06-10 ～ 06-11`（共 2 个交易日 α） | `3.33e-16` | `0.003916` |
| P2：`100*cumprod(1+α)`（含 t 日 α） | `0` | 3 | `F(06-09)`（信号日 `06-09` 收盘）（= 标签日当日收盘） | `06-10 ～ 06-12`（共 3 个交易日 α） | `3.33e-16` | `0.004082` |
| P2：`100*cumprod(1+α)`（含 t 日 α） | `1` | 1 | `F(06-06)`（信号日 `06-06` 收盘）（早于标签日 `06-09` 1 个交易日） | `06-10 ～ 06-10`（共 1 个交易日 α） | `1.11e-16` | `0.000000` |
| P2：`100*cumprod(1+α)`（含 t 日 α） | `1` | 2 | `F(06-06)`（信号日 `06-06` 收盘）（早于标签日 `06-09` 1 个交易日） | `06-10 ～ 06-11`（共 2 个交易日 α） | `2.22e-16` | `0.003106` |
| P2：`100*cumprod(1+α)`（含 t 日 α） | `1` | 3 | `F(06-06)`（信号日 `06-06` 收盘）（早于标签日 `06-09` 1 个交易日） | `06-10 ～ 06-12`（共 3 个交易日 α） | `1.67e-16` | `0.003806` |
| P1：`100*prod_{k<t}(1+α_k)`（不含 t 日 α） | `0` | 1 | `F(06-09)`（信号日 `06-09` 收盘）（= 标签日当日收盘） | `06-09 ～ 06-09`（共 1 个交易日 α） | `1.67e-16` | `0.000000` |
| P1：`100*prod_{k<t}(1+α_k)`（不含 t 日 α） | `0` | 2 | `F(06-09)`（信号日 `06-09` 收盘）（= 标签日当日收盘） | `06-09 ～ 06-10`（共 2 个交易日 α） | `2.22e-16` | `0.002826` |
| P1：`100*prod_{k<t}(1+α_k)`（不含 t 日 α） | `0` | 3 | `F(06-09)`（信号日 `06-09` 收盘）（= 标签日当日收盘） | `06-09 ～ 06-11`（共 3 个交易日 α） | `2.22e-16` | `0.004254` |
| P1：`100*prod_{k<t}(1+α_k)`（不含 t 日 α） | `1` | 1 | `F(06-06)`（信号日 `06-06` 收盘）（早于标签日 `06-09` 1 个交易日） | `06-09 ～ 06-09`（共 1 个交易日 α） | `4.44e-16` | `0.000000` |
| P1：`100*prod_{k<t}(1+α_k)`（不含 t 日 α） | `1` | 2 | `F(06-06)`（信号日 `06-06` 收盘）（早于标签日 `06-09` 1 个交易日） | `06-09 ～ 06-10`（共 2 个交易日 α） | `3.33e-16` | `0.003916` |
| P1：`100*prod_{k<t}(1+α_k)`（不含 t 日 α） | `1` | 3 | `F(06-06)`（信号日 `06-06` 收盘）（早于标签日 `06-09` 1 个交易日） | `06-09 ～ 06-11`（共 3 个交易日 α） | `3.33e-16` | `0.004082` |

**结论 1（对拍精度）**：`ics_dict` 里的 Pearson `ic` 与上表恒等式手算值最大误差全部在 **`3e-16` 量级（IEEE 机器精度，完全相等）**。同窗口 α「简单求和」与「复利连乘」的 IC 在 `d=1` 时因只差线性缩放/平移而相同（差 `~1e-15`），但在 `d=2, 3` 时因复利交叉项不可忽略而**最大相差 `0.0028 ～ 0.0043`**。如果手算预期写成 `corr(factor_t, sum(alpha_ret_{t+1..t+d}))` 就会对不上——**必须按复利 `np.prod(1+α_window, axis=0)-1` 手算**。

**具体数值样例**（`t=5`，标签日 `2025-06-09`）：
- `P2 + fac_shift=0`：标签日 `2025-06-09` 用 `F`（`06-09` 收盘因子），α 窗口为 **`2025-06-10`** 单日 α：
  - AP `ic`（Pearson）= `0.7233785889`，手算 `corr(F_06-09, α_06-10)` = `0.7233785889`（完全一致）；
  - AP `rank_ic`（Spearman）= `0.7191369606`，手算 Spearman = `0.7191369606`（差 `~3e-16`）。
  - 这直接证明：**`syn_price = 100*cumprod(1+alpha)` + `fac_shift=0` 时，`ics_dict[1]` 在信号日期 `t` 上的值就是报告 Alpha Model IC `corr(E_t, ε_{t+1})`（在单因子目标预测 `E_t ∝ ε^K_t` 时）的精确值，而且 `trade_date` 标签 `t` 恰好就是信号日 `t`！**
- `P1 + fac_shift=1`：标签日 `2025-06-09`（`t`）用的因子是 `F(2025-06-06)`（`t-1` 收盘），α 窗口是 `2025-06-09`（`t` 当天 α）：手算 Pearson IC = `0.7060668260`（t=5 行；在 t=6 即 `06-10` 标签时 `F(06-09)` vs `α(06-10)` = `0.7233785889`，与上面 `P2_fs0` 是同一对变量、只是 IC 序列在时间上平移了一个标签）。因此若外部希望 `ics_dict` 的 `trade_date` 标签直接是 **α 实现交易日**（和日度 α 收益序列对齐），`P1 + fac_shift=1` 的标签最直观；若希望标签直接是 **信号日 `t`**，则 `P2 + fac_shift=0` 的标签最直观。

### 5.3 合成价格列的边界实测：非正、归零、缩放与自相关

#### 边界 1：某日 α = −100%（`1+α = 0`）→ 合成价格永久归零，股票从当日起永久退出 IC 截面（实测）

将股票 `S5` 在 `t=50` 的 `alpha` 改为 `-1.0`，其余不变，计算 `syn_price = 100*cumprod(1+alpha)`：
- `syn_price[50:, S5]` **全部为 `0.0`**（乘法吸收态，一旦乘 0 永远是 0）。
- AlphaPurify 在 `calc_stats_for_horizon`（`:1346–1351`）把 `price == 0` 和 `price.shift(-d) == 0` 都转为 null → 该股从 `t=49`（其 `price_fut = syn_price[50] = 0` 被置 null）起，**直到样本结束每一天的 `fut_ret` 都是 null**，在截面 `pl.corr` 中被永久剔除！
- **手算对拍证明**：从 `t=49` 起，手算 IC **只在剔除 `S5` 后的 39 只股票上计算 `corr(F_t, α_{t+1})`**，与 AP 的 `ics_dict[1]` 在 `t=49..118` 所有日期的最大误差仅 **`2.78e-15`**（精确吻合「AP 永久丢掉了 S5」这一事实）。
- 扭曲幅度：在 `t=49` 当天，`S5` 的 `α_{50} = -1.0` 恰好是一个极端 alpha 观测，AP 把它丢掉后当日 IC 从含 S5 的真实值 **`0.121838` 变成 `0.674667`**（单日 IC 虚增 **`+0.5528`**！）；此后所有交易日也一直少算了 S5。

#### 边界 2：某日 α < −100%（`1+α < 0`）→ 合成价格变负、多头组合内出现负权重（实测）

将股票 `S3` 在 `t=50` 的 `alpha` 改为 `-1.25`（`1+α = -0.25`）：
- `syn_price` 最低跌到 **`-26.9604`**，共有 **70 个（股票×日期）单元格价格 `≤ 0`**（跨负价格区）。
- **对 IC 的影响**：价格比率 `syn_price[t+1]/syn_price[t] - 1` 在分子分母同号时**代数上仍约分为 `α_{t+1}`**（负号抵消），所以未跨零的那一根 bar IC 数值仍对，**一旦某根 bar 跨越零附近或负值区，经济含义完全丧失**（一只跌穿净值为负的合成资产下一天的「涨幅」与投入本金毫无可比性）。
- **对分位回测的破坏**：`cum_ret` 乘上负的 `(1+fut_ret_1)` 后变负 → 在 `raw_w = w0 * cum_ret_lag` 和 `w = raw_w/norm`（`:714–723`）下，**多头分位组合内部直接出现负权重 `w`**！实测 `calc_stats_for_period` 内部逐股权重 **`min(w) = -0.037177`（`-3.72%` 负权重）**，说明名义上的纯多头分层组合被悄悄注入了空头仓位，分组多空收益与换手全部失真。
- **IC/净值之外的统计崩溃**：负 `cum_nv[-1]` 还会触发 `:1270` 等小数次幂 `RuntimeWarning` 与 `Ann. Return = NaN`（见 §4.10 与 §6）。

#### 边界 3：缩放 α 保证 `1+α' > 0` 的有效范围（实测）

若原始 α 中有极端负值导致 `min(α) ≤ -1`，最简单的工程修补是对 α 乘一个正缩放系数 `c`（`0 < c < 1/|min α|`）或 winsorize（**winsorize 会改变真实 α 值本身，缩放只改变量纲**）：
- 乘正系数 `c` 后：`1 + c*α > 0`（例如本实验把 α 乘 `0.1` 后合成价格最小值 `97.08`，远离 0）。
- **对 `d=1` 的 Pearson IC**：`corr(F, c*α) = corr(F, α)`（正线性变换不改变 Pearson 相关）→ 实测缩放前后 `d=1` 的 AP Pearson IC 最大差仅 **`3.26e-14`**（数学上严格不变，只差浮点舍入）。
- **对 `d>1` 的复利 IC 和分层回测收益**：因为 `prod(1 + c*α_j) - 1 = c*sum(α_j) + O(c^2)`，**复利交叉项随 `c` 平方缩小**，缩放后的 `d` 日合成收益不再等于原 `d` 日 α 收益的线性缩放！实测乘 `0.1` 后 **`d=3` 的 IC 与未缩放真实 α 复利 IC 最大差 `0.00368`**；分位多空收益更是整体缩小约 10 倍量级（收益幅度直接失真，只剩方向排序对短周期弱信号近似参考）。
- 结论：**如果只想用 `syn_price` 算 `d=1` 的 Pearson IC，先验证 `min(1+α)>0`；若个别股票违约，对全截面 α 统一乘正常数 `c` 可完美保留 `d=1` IC（对 RankIC 也完美保留，因秩不受正缩放影响），但不要指望缩放后 `d>1` 的复利 IC 或分层收益幅度仍代表原 α。**

#### 边界 4：自相关与重叠窗口 t 检验

- 用 `syn_price` 计算 `d>1` 的 IC 时，`price[t+d]/price[t]-1` 是滚动重叠的 `d` 日收益，IC 序列自相关随 `d` 上升；而 AP 的 `ic_stats_panel` 用的是无重叠修正的 `ttest_1samp`（§4.9），`t-stat` 会显著偏高（在相关系数上 `syn_price` 计算本身精确，但显著性数字不能直接用于报告 `TStat`）。
- `alpha_eps` 若本身存在一阶自相关，也不会让 `syn_price` 的 IC 公式失效（IC 只看 `price[t+d]/price[t]-1` 的比值，不看价格水平非平稳性——`syn_price` 是积分/累乘过程，但其差分比恰好回到单期 α，没有「水平非平稳伪回归」问题），**会受影响的是 `d>1` 重叠 IC 的自相关推断和 `*_cum`（简单累加 IC ）/分位调仓换手路径**。这一点澄清了「累计净值非平稳不能做相关」的常见误解：AP 用的是价格比值收益，不是价格水平，只要 `syn_price` 为正且缩放一致，比值收益精确 telescoping 回 α。

### 5.4 `syn_price` 用于分位多空分层回测的实测失真与自研 numpy 复杂度对比

#### 分位分层回测：纯 α 口径 vs 真实总收益口径

在 `N=40, bins=5`（每分位 8 只股）、`rebalance_periods=(2,)`、`fac_shift=0`、费率 `fee=0.0003, tax=0.001(sell)` 下，分别用 `syn_price`（P2）和真实总收益 `close_px` 跑同一因子 `F`：

| 指标 | 喂 `syn_price`（纯 α 净值） | 喂真实 `close_px`（总收益价格） | 差异解读 |
|---|---:|---:|---|
| 顶分位 q5 毛净值累计收益（`cum_ret_5 - 1`，含 `NaT` 行终值） | `+0.811503`（`+81.15%`） | `+0.479013`（`+47.90%`） | 差约 `33.25` 个百分点，主要是风格/行业收益贡献被剔除导致 |
| 两个面板共同非空标签日期（118 个）上的**顶腿日度毛收益差绝对值** | — | — | **平均差 `137.29 bp`，最大单日差 `455.49 bp`**（纯 α 收益与含风格/行业的总收益根本不是同一个收益序列） |
| 多空 `ls_turnovers_dict[2]`（平均换手） | `1.593804` | `1.595076` | 接近但不完全相等（权重漂移基数不同导致跨组边界的细微差异） |

**精确验证「`syn_price` 毛分层收益到底是什么」**：
- 因为 P2 的 1-bar 价格相对收益 `syn_price[t+1]/syn_price[t]-1` **严格等于 `alpha_eps[t+1]`**，所以 `calc_stats_for_period` 里算的 `ret_q` 就是**「持有期初等权建仓、按纯 α 收益漂移份额权重、每 2 日按分位重置等权」的纯 α 腿组合收益**——用纯 Python 按这个规则手算，与 AP 在 `syn_price` 上的毛收益差 **`8.15e-17`（完全相等）**，且对每只股票乘以不同基准价格常数（检验基点尺度不变性）后 `ret_5` 最大差 **`1.11e-16`**。
- **「权重漂移基数不同」单独造成多大误差？** 固定同一批持仓股票和同一根 bar 赚取的同一笔纯 α 收益，只把「调仓间权重漂移所用的收益率」从 `alpha` 换成 `total_return`：在 2 日调仓周期下，两者纯 α 收益差平均绝对值仅 **`0.12 bp`、最大 `0.91 bp`**。
  - 这说明：**分层差异的大头（日均 `137 bp`）来自「收益口径是纯 α 还是股票总收益」，而不是权重漂移误差**（2 日持有期很短，漂移差小；若把调仓期拉长到 20 日且风格收益波动大，漂移差会显著放大）。
  - 即便如此，把 `syn_price` 分层结果解读成「纯 α 多空策略真实可交易业绩」仍有四个硬伤：① **纯 α 腿不可直接投资**（现实中买入股票同时承担了风格与行业敞口收益，报告的多头组合超额来自 LP 风格/行业中性约束后的总收益减基准中证500 超额，而不是脱离组合的截面回归残差收益）；② 多头腿 `cum_ret_5` 没有扣除市场/基准 β 收益，多空腿 `ret_ls=(ret_5-ret_1)/2` 是无基准、无融券成本、无风格对冲滑点的 50/50 合成差额；③ 换手成本按纯 α 漂移权重计而非真实份额市值权重计，且与真实交易一样缺失「涨停买不进/跌停卖不出」处理；④ 同样受 `PL = mean_ret/mean_loss` 在 100% 胜率时 `TypeError` 崩溃的风险。

#### 直接用 numpy 自写截面回归 IC / Factor Return 的复杂度与速度对比

报告口径的两个核心指标用 numpy 写**非常短且完全可控**：

```python
# 报告 §3.4.1 Factor Return / IR（p.17）：输入 F(T,N) 原始目标因子、暴露 X_list、未来收益 R_mat(T,N)、行业哑变量 D_ind
# 对单因子：每日截面联合回归 [行业哑变量, 风格X, 目标因子正交残差 eps_k]，f_k 即目标因子的 Factor Return
import numpy as np

def report_factor_return_series(F, X_exposures_list, D_ind, R_daily, d, annual_days=252):
    # F: (T, N) 未正交因子; X_exposures_list: list of (T, N) 风格载荷; D_ind: (N, K-1) 行业哑变量
    # R_daily: (T, N) 日收益（或未来 d 期收益矩阵，此处按报告 t->t+d 期收益 prod(1+R[t+1:t+d+1])-1 构造）
    T, N = F.shape
    f_k = np.full(T - d, np.nan)   # 下标 i 对应信号日 t=i（标签无歧义！）
    for t in range(T - d):
        X_base = np.column_stack([col[t] for col in X_exposures_list] + [D_ind])
        X = np.column_stack([np.ones(N), X_base])
        # Step 1: 目标因子对行业+风格正交取残差 eps_k
        b_f = np.linalg.lstsq(X, F[t], rcond=None)[0]
        eps_k = F[t] - X @ b_f
        # Step 2: 未来 d 日收益对 [截距+风格+drop_first行业哑变量, eps_k] 联合截面回归（列满秩非共线）
        R_fwd = np.prod(1.0 + R_daily[t + 1:t + d + 1], axis=0) - 1.0
        Z = np.column_stack([X, eps_k])
        f_k[t] = np.linalg.lstsq(Z, R_fwd, rcond=None)[0][-1]
    valid = f_k[~np.isnan(f_k)]
    mean_f, std_f = valid.mean(), valid.std(ddof=1)
    ann_ret = mean_f * (annual_days / d)                          # 报告 p.17: 252/d * mean
    ir = (mean_f / std_f) * np.sqrt(annual_days / d)               # 报告 p.17: IR 年化
    return f_k, ann_ret, ir
```

（本函数已在探针中以等价实现 `probe_3` 的 `numpy_report_factor_returns` 实跑验证；多因子 Alpha Model 预测向量只需把各因子 `eps^K_{k,t}` 与过去 T=250 日 `mean(f_k)` 相乘相加得 `E_t`，再逐日算 `corr(E_t, ε_{t+1})` 即可。）

实测对比：
- 自研 numpy 跑完 `d=1..5` 全部 5 个 horizon 的截面正交 + 联合 `lstsq`（120 天 × 40 股）耗时 **`0.0127 s`（约 12.7 毫秒）**，无子进程、无 Arrow 临时文件、无 loky 驻留进程、无 `PL` 除零崩溃、无 `NaT` 标签、无分箱先占坑问题，日期下标 `t` 就是信号日，天然支持对重叠序列加 Newey–West 自相关标准误（再加 10 行即可）。
- 对比之下，`syn_price` 技巧虽然**对「快速借用 AlphaPurify 的 `ics_dict` / Plotly IC 图 / 无约束分位辅助图」确实可行**（只要记住 P1/P2 基点偏移与 `fac_shift` 配套），但要让它严格输出报告口径仍需在外层重新处理日期映射、非正净值保护、t 检验重算和年化修正——既然外层都要写这些代码了，直接在外层 numpy 里算 Pearson IC 和 OLS 因子收益更短、更透明、可单测（手算对拍也容易）。

#### 结论：`syn_price` 技巧适用与失真的明确边界清单

**可靠（数学上精确成立）的场景**：
1. 喂给 AlphaPurify 计算**正交残差上的单期 Pearson IC / RankIC**：当所有股票所有日 `1 + α > 0`（合成价格严格为正且从不触及 0）时，按 `P2 + fac_shift=0` 计算 `d=1` 得到的 `ics_dict[1]["ic"]` 精确等于 `corr(F_t, α_{t+1})`（标签 = 信号日 `t`）；或 `P1 + fac_shift=1` 得到 `corr(F_{t-1}, α_t)`（标签 = α 实现日 `t`），误差 `1e-15` 级。
2. 快速借用 AP 的 Plotly IC 曲线 / 分位分层可视化**作内部探索性诊断图**（不对外宣称是可交易组合业绩，且先确认无 `PL` 除零崩溃），或对 α 做了**统一正常数缩放**后仅解读 `d=1` 相关性和排序。

**失真 / 不可靠（禁止用于报告裁决）的场景**：
1. `d > 1` 时把 AP 输出当作简单求和 α 收益的 IC（实际是复利收益，差 `~0.003–0.004`），或用缩放后的 α 去测 `d > 1` 收益幅度/分层收益。
2. `α` 含 `≤ -100%` 的极端值未缩放清洗：等于 -100% 会永久杀死该股后续所有 IC 并显著扭曲当日 IC（实测单日 IC 偏移 `0.55`）；小于 -100% 会产生负价格与多头组合内负权重。
3. 把 `syn_price` 上的分位多头/多空净值、Sharpe、换手率直接当作「纯 α 多头策略可交易回测」或替代 `report_sim` / `tradable_sim`：收益口径不同（日均差 `137 bp`）、无基准超额、无不可成交规则、有 `PL` 崩溃风险。
4. 报告主裁决（§2）：报告要求的是**目标因子截面 `ε_t^K` 经联合截面回归得到的 `f_k` 序列及其 252/d 年化 IR（p.17）**以及**多因子预测向量 `E_t(ε_{t+1}) = Σ_k (mean(f_k^{T})) * ε_t^K` 与实际 `ε_{t+1}` 的 Pearson Alpha Model IC（p.20）**——这些本质是截面线性回归系数序列与预测向量相关，`syn_price` 技巧只能算「单因子残差与未来 α 的简单相关」，**算不了联合多元回归的 `f_k` 因子收益率**，更算不了 `E_t(ε_{t+1})` 的滚动 250 日合成预测。**因此报告主口径必须自研，AlphaPurify 只承担辅助的 RankIC/ICIR 与分位多空对照。**

---

## 6. 必测问题 4（上）：Bug 复核实测、绘图实测与 100×500 性能/IPC 测试

### 6.1 已知 3 项静态 bug 复核结果（在当前 HEAD `ca5aa85` 全部仍存在）

#### （1）`DataBase.save` 的 `setup_logger` NameError —— 存在，且不止这一个坑

- **源码位置**：`Database.py:488` 执行 `logger = setup_logger()`，但 `Database.py` 全文没有 `def setup_logger`、也没有 import 任何 logger 工厂（文件顶部导入仅 `pandas, polars, os, duckdb, datetime, re, dateutil, tqdm, joblib`，`Database.py:1–9`）；全仓库源码搜索 `setup_logger` 也只有这一处调用。
- **实测结果**：用 2 只股票 × 5 天的干净小 DataFrame 调用 `DataBase.save(..., max_workers=1)`：
  - 立即在**主进程**抛 **`NameError: name 'setup_logger' is not defined`**（还没到 joblib 分发就挂了）；
  - 副作用：`os.makedirs(factors_dir, exist_ok=True)` 在 `:483` **先于** `:488` 执行，因此异常后**目标目录已被创建出来（空目录）**（实测 `dir_created_before_error = True`、`files = []`）。
- **零 fork monkeypatch 测试结果与更致命的隐藏 bug**：
  - 运行时往模块全局注入 `alphapurify.Database.setup_logger = lambda: logging.getLogger("ap")`（只需在父进程注入；子任务函数 `process_code` 内部不调用 `setup_logger`，loky worker 不 import 到注入属性也不受影响），`DataBase.save` **机械上能跑完并写出 parquet**。
  - **但是接着暴露出文件名与内容股票错配的严重静默 bug（`Database.py:490–495`）**：
    ```python
    symbols = base_df[symbol_col].unique().to_list()   # .unique() 结果顺序
    small_dfs = base_df.partition_by(symbol_col)        # 分组顺序与上面 .unique() 顺序不保证一致（实测证实）
    args_list = [(code, small_df, ...) for code, small_df in zip(symbols, small_dfs)]
    ```
    `process_code`（`Database.py:50–52`）用参数里的 `code` 拼文件名 `f"{symbol}.parquet"`（这里形参名恰好叫 `symbol`，接收的是 `code`），但把 `small_df`（里面装着另一只股票的 `symbol` 列值）原样写进该文件！
    **实测 12 次随机打乱输入行序（每次 8 只股票 × 5 天）共产生 96 个 parquet 文件，其中 86 个文件的文件名 `SYM_xx` 与文件内 `symbol` 列值不一致**（例如 `SYM_07.parquet` 内部唯一 `symbol` 是 `['SYM_04']`，`SYM_06.parquet` 内部是 `['SYM_01']`）！
  - **`append` 写入模式也不符合常规 upsert 预期**（`Database.py:73–114`，docstring `:42–48` 其实写了但极易被忽略）：
    - `append=True`：只插入库内文件中不存在的日期（anti-join），**绝不更新已有日期上的因子值**（实测追加 1 个新日期后行数 5→6 正常，旧值不变）。
    - `append=False`：只更新与已有文件重叠的日期（`coalesce` 新值覆盖旧值），**非重叠的新日期一律不插入**（`:88–95` `overlap_df` inner join，若空则 `return`；`:97` 左连接用 `overlap_df` 而非 `small_df`）。实测传入「`01-05` 重叠日期改值 + `2026-01-14` 新日期」混合批次执行 `append=False` 后：重叠日期 `01-05` 的值被改成 `777.0`，**新日期 `2026-01-14` 在任何 parquet 文件中都不存在**。
  - **结论**：`FactorAnalyzer` 和 `AlphaPurifier` **完全不 import 也不调用 `DataBase`**（`FactorAnalyzer.py:1–12` 导入列表中没有它），所以 `DataBase.save` 的 NameError **不影响我们使用 `FactorAnalyzer` 与 `AlphaPurifier`**。但 **强烈建议明确禁用 `DataBase` / `DataBase.save`**（不列入 fork 补丁白名单，避免修完 NameError 后有人继续用而踩「文件名错配股票」地雷）；数据交换直接用 wrapper 自己写 parquet（`df.to_parquet` / `pl.write_parquet`）。

#### （2）`ResearchConfig` 尾随逗号与 `[0]` 解包 —— 存在，具体行为精确如下

**默认值 repr 实测**（`ResearchConfig()`，`FactorAnalyzer.py:22–26` 行尾逗号导致 Python 把默认值解析为单元素 tuple）：

| 字段（行号） | `ResearchConfig()` 默认值的实际 `repr` | 经 `__init__` `[0]` 解包后的有效值（省略参数时） |
|---|---|---|
| `base_rate`（`:22`） | `(0.02,)` | `0.02`（`float`） |
| `fee_rate`（`:23`） | `(0.0003,)` | `0.0003` |
| `slippage_rate`（`:24`） | `(0.001,)` | **`0.001`（默认单边滑点 0.1%，比默认佣金 3 bp 大得多！）** |
| `tax_rate`（`:25`） | `(0.0,)` | `0.0`（默认印花税为 0） |
| `tax_rate_direction`（`:26`） | `('sell',)` | `'sell'`（`str`） |

**显式传参实测报错/行为表**（其余字段均给 tuple 保证跑到对应检查）：

| 传入方式 | 构造 `FactorAnalyzer(...)` 阶段 | `.run()` 阶段 | 出错行号与原因 |
|---|---|---|---|
| `base_rate=0.02`（普通 float） | **抛 `TypeError: 'float' object is not subscriptable`** | 不会执行到 | `FactorAnalyzer.py:192` `self.research_cfg.base_rate[0]` |
| `fee_rate=0.0003`（普通 float） | **抛 `TypeError: 'float' object is not subscriptable`** | 不会执行到 | `:196` `fee_rate[0]` |
| `slippage_rate=0.001`（普通 float） | **抛 `TypeError: 'float' object is not subscriptable`** | 不会执行到 | `:197` `slippage_rate[0]` |
| `tax_rate=0.001`（普通 float） | **抛 `TypeError: 'float' object is not subscriptable`** | 不会执行到 | `:198` `tax_rate[0]` |
| `tax_rate_direction="sell"`（普通字符串，其他费率给 tuple） | **构造成功，不报错！** 但 `fa.tax_rate_direction` 变成 **`'s'`**（取第 0 个字符） | **`run()` 抛 `ValueError: tax_rate_direction can be set to 'buy', 'sell', or 'both', got s`** | `:199` `tax_rate_direction[0]` 截出 `'s'`；`:784` 不匹配 `'sell'`，落到 `:788–789` `else: raise ValueError` |
| `tax_rate_direction="buy"` | 构造成功，`self.tax_rate_direction = 'b'` | `ValueError: ... got b` | 同上 `:199` → `:789` |
| `tax_rate_direction="both"` | 构造成功，`self.tax_rate_direction = 'b'`（注意不是 `'b'` 通过，而是 `"both"` 取第 0 个字符 `'b'` 也不是 `'both'`） | `ValueError: ... got b` | 同上 |
| `tax_rate_direction=()`（空 tuple） | **抛 `IndexError: tuple index out of range`** | 不会执行到 | `:199` 空 tuple `[0]` |

  注意用户静态笔记里曾推测 `tax_rate_direction="sell"` 会直接 `TypeError`——**实测澄清：字符串有 `[0]` 不会 TypeError，而是静默截成首字符 `'s'`，直到回测核心 `:789` 才以 `ValueError` 失败**；若某段代码只构造 `FactorAnalyzer` 不跑 `calc_stats_for_period`（例如只调 IC 方法），`self.tax_rate_direction='s'` 甚至**不会被发现**（`calc_stats_for_horizon` 完全不用 tax 参数）！另外 `trace` 内也有一段相同的费率解包后判断（`calc_stats_for_trace` 在 `:1734–1748` 也检查 `tax_rate_direction`），所以只跑 IC 没事、跑收益/trace 就会炸。

- **正确传参姿势（未打补丁时）**：5 个字段全部用单元素 tuple：`base_rate=(0.02,), fee_rate=(0.0003,), slippage_rate=(0.0,), tax_rate=(0.001,), tax_rate_direction=("sell",)`（本报告所有回测均用此格式，实测有效值被正确解包）。
- **与研报交易成本口径对齐**：研报 p.24 参数 4)「交易成本为单边 0.1%，印花税 0.1%，即 Tc=0.3%」：在 AP 里应映射为 `fee_rate=(0.001,)`（单边交易佣金/费用 0.1%）、`slippage_rate=(0.0,)`、`tax_rate=(0.001,)`、`tax_rate_direction=("sell",)` → 买侧费率 `0.001`、卖侧费率 `0.001+0.001 = 0.002` → 一次买+一次卖往返总费用 = `0.001 + 0.002 = 0.003 = 0.3% = Tc`（不含滑点）。如果沿用 AP 默认 `slippage=0.001, fee=0.0003` 再设 `tax=0.001` 会得到买 `0.0013`、卖 `0.0023`、往返 `0.36%`，与研报 `Tc=0.3%` 不符！这一点直接供 `#405` 成本口径参数表使用。
- `base_rate` 在 AP 回测中**不进每日收益**，只用于 Sharpe/Sortino/Calmar 的无风险超额（`excess_ret = ann_ret - self.base_rate`，`:1087`/`:1236`/`:1275`），所以算超额组合或纯收益曲线时 `base_rate` 设什么都不会改变 `returns_dict` 数值。

#### （3）`create_single_fac_full_sheet` 返回值与 4 个子 sheet 实测

源码 `FactorAnalyzer.py:3739–3743`：
```python
def create_single_fac_full_sheet(self, staticPlot:bool=False, return_fig:bool=False):
    self.create_single_fac_ic_sheet(staticPlot,return_fig)
    self.create_long_short_return_sheet(staticPlot,return_fig)
    self.create_long_return_sheet(staticPlot,return_fig)
    self.create_short_return_sheet(staticPlot,return_fig)
```
- 无 `return` 语句，且不把子方法返回值收集起来 → **恒返回 `None`**。
- 四个子 sheet 各自末尾都是 `fig.show(...)` 之后才 `if return_fig: return fig`（例如 `:2540–2550` 段）——所以**子方法在 `return_fig=True` 时也会先执行一次 `fig.show()`**。

实测结果表（60 股 × 250 工作日面板，分别在 `rebalance_periods=(2,)`（`int_2`）与 `rebalance_periods=("W","M")`（`str_WM`）下运行，把 `plotly.io.show` 换成计数桩）：

| 方法调用 | 返回值类型（`return_fig=True`） | 返回 `Figure` 的 traces 数（`int_2` / `str_WM`） | `fig.show`（即 `pio.show`）调用次数 | `return_fig=False` 时返回值与 `fig.show` 次数 |
|---|---|---:|---:|---|
| `create_single_fac_ic_sheet` | **`Figure`**（可用） | `16` / `16` | **1** | 返回 `None`，调 `fig.show` **1 次** |
| `create_long_short_return_sheet` | **`Figure`**（可用） | `6` / `10` | **1** | 返回 `None`，调 `fig.show` **1 次** |
| `create_long_return_sheet` | **`Figure`**（可用） | `22` / `42` | **1** | 返回 `None`，调 `fig.show` **1 次** |
| `create_short_return_sheet` | **`Figure`**（可用） | `22` / `42` | **1** | 返回 `None`，调 `fig.show` **1 次** |
| `create_single_fac_full_sheet` | **`None`**（无返回值） | — | **4** | 返回 `None`，调 `fig.show` **4 次** |

- 仓库自带测试 `tests/test_FctorAnalyzer.py:46–50`：
  `res = FA.create_single_fac_full_sheet(return_fig=True); assert not res.empty` → 实测执行结果：**`AttributeError: 'NoneType' object has no attribute 'empty'`**。（即便把 `full_sheet` 修成返回 `Figure` 或 `list[Figure]`，Plotly `Figure` 或 `list` 也没有 `.empty` 属性，因此若改该函数返回值必须同步改测试断言为 `assert len(res) == 4` 或 `assert all(f is not None for f in figs)`。）
- **结论**：**`create_single_fac_full_sheet` 不值得为它专门打 fork 补丁**。零 fork 包装直接依次调用上述 4 个独立子方法并传 `return_fig=True`（实测在 `rebalance_periods=(2,)` 整数周期和 `("W","M")` 字符串周期下**全部成功返回 Plotly Figure，无一报错**），同时进程内设置 `pio.show = lambda *a, **k: None`（实测 `Figure.show` 在 plotly `5.24.1` 和 `7.3.0` 下都走 `pio.show`，被 100% 拦截、零弹窗），随后由 wrapper 自己调用 `fig.write_html(html_path)` 保存 HTML，完全绕开 `full_sheet` 的 `None` 返回值与 `fig.show` 弹窗问题。

### 6.2 新发现的严重 bug（本次实测首次揭示，直接决定 fork 补丁白名单）

#### （A）【P0 阻断级】`PL = mean_ret / mean_loss` 在任一分支 100% 胜率（无负收益日）时 `TypeError` 崩溃，`FactorAnalyzer.run()` 直接失败

- **源码位置（3 处完全相同的模式，均在 `calc_stats_for_period` 内、每次 `run()` 只要有 `rebalance_periods` 就无条件执行）**：
  - `FactorAnalyzer.py:1080`：多空腿 `PL = mean_ret / mean_loss`（上一行 `:1079` `mean_loss = df_result.filter(pl.col("ret_net_ls") < 0).select(pl.col("ret_net_ls").mean()).item()`）；
  - `FactorAnalyzer.py:1230`：多头腿 `PL = mean_ret_l / mean_loss`（`:1229` 对 `ret_net_{bins}` < 0 求 mean）；
  - `FactorAnalyzer.py:1269`：空头腿 `PL = mean_ret_s / mean_loss`（`:1268` 对 `ret_net_s_1` < 0 求 mean）。
  - Polars 对**空 Series 求 `.mean()` 返回 `None`**，`.item()` 取出 Python `None` → `float / None` 抛 **`TypeError: unsupported operand type(s) for /: 'float' and 'NoneType'`**。
  - 讽刺的是紧挨着的 `downside_std`（`:1096–1101`）作者写了 `if downside_std is not None` 判空，唯独漏了 `mean_loss`。
- **三处均已在干净正价格上独立实测触发（不是理论推测）**：
  1. 多空腿 0 负收益日（q4 每日 +3%、q3 +2%、q2 +1%、q1 +0.5%，严格单调 `ret_ls > 0`）→ 崩在 **`:1080`**：`TypeError: unsupported operand type(s) for /: 'float' and 'NoneType'`（joblib `max_workers=1` 直接透传给调用方）。
  2. 多头腿 0 负收益日（q4 股票 A 每日 +3% 全涨，q1 股票 D 交替 +3%/-2% 使多空 `ret_ls` 有正有负从而通过 `:1080`）→ **成功越过 `:1080`，随后崩在 `:1230`**（实测堆栈精确停在 `FactorAnalyzer.py`, line 1230：`PL = mean_ret_l / mean_loss`）。
  3. 空头腿 0 负收益日（q1 股票 D 每日 -2% 全跌 → `ret_s_1 = -ret_1` 每日 `+2%` 全正；同时 q4 股票 A 偶数日 -4%、奇数日 +1%，使多空与多头腿均有亏损日越过前两处）→ **越过 `:1080` 和 `:1230`，精确崩在 `:1269`**（实测堆栈 `line 1269, in calc_stats_for_period`）。
- **为什么这是决定性的（对「零 fork 修改纯外部包装」方案的否决性证据）**：
  - 它发生在**收益计算完成之后、生成统计摘要 `stats_l/stats_s/stats_ls` 阶段**，只影响面板里的 `'P/L'` 一个展示字段，**跟 `returns_dict` 收益率和净值毫无关系**，却被无条件算在每次 `run()` 必经之路上。
  - **没有任何 `research_cfg` 或 `analysis_cfg` 参数可以关闭 `'P/L'` 计算或 `rebalance_periods` 收益回测**（`rebalance_periods=()` 空 tuple 会在后面 `pl.concat([])` 崩掉）。对于短窗口样本外测试、高显著性短周期因子、分年度子样本（尤其是牛市子样本里某分位多头连续 20 天全涨）极易触发。
  - **纯外部包装只能靠 `try/except TypeError` 捕获后放弃整个 `run()` 结果（连已经算好的 IC 和 returns 也拿不到，因为异常发生在 `Parallel(...)` 聚合返回之前）**，或者退化成自己重写回测——所以**若要稳定使用 `FactorAnalyzer.run()`，fork 最小补丁（或运行时 monkeypatch 函数，但那等于在内存里替换整个 800 行方法，不现实）是必须的**。这也解释了为什么本报告在多个随机小样本测试里频繁撞到这个 TypeError。

#### （B）【P1 级】`trace()` 在固定位置（幸存日期第 2 个）崩溃、首末日期报错、原地改参数、强制弹窗；但 `calc_stats_for_trace()` 可直接用（需注意双 `g` 行）

实测于 60 股 × 250 工作日面板（`rebalance_periods=(2,), fac_shift=1, bins=5`）：

| 调用情况 | 实测结果 |
|---|---|
| 面板第一个交易日（`2024-06-03`）与最后一个交易日（`2025-05-16`）调 `trace` | **抛 `ValueError: date not exists`**（`:1972–1973`；因为 `calc_stats_for_trace` 的 `all_dates` 已剔除因子 null 首日与 `price_fut` null 末日，共 248 个有效日期） |
| **248 个有效日期中的第 2 个（索引 `pos=1`，本例 `2024-06-05`）** | **无论 `return_fig=False` 还是 `True` 都抛 `Exception: The (row, col) pair sent is out of range. Use Figure.print_grid to view the subplot grid.`**（在 `fig.show()` 之前就崩溃，`fig_show_calls=0`） |
| 其余有效日期（`pos=0, 2, 3, 124, 246, 247` 实测全部通过） | `return_fig=False` 返回 **`pd.DataFrame`**，`return_fig=True` 返回 **`(Figure, pd.DataFrame)` 元组**；但**两种情况都调用了 `fig.show()`（各 1 次）**（`:4130–4138` 在 `if return_fig` 之前无条件 `fig.show`）；且传入 `bins=[1,3,5]` 后，调用方原列表被 **`bins.sort(reverse=True)`（`:3795`）原地修改成了 `[5,3,1]`**！ |

  `pos=1` 崩溃精确根因：`calc_stats_for_trace` 在 `:1978–1981` 计算 4 日窗口下标，非边界分支写 `pl.Series([idx-2, idx-1, idx, idx+1])`——当 `idx=1` 时 `idx-2 = -1`，Polars `all_dates.gather([-1, 0, 1, 2])`（`:1982`）**把 `-1` 当作倒数第 1 行（样本最后一天）**，取出的 `dates_4` 同时包含末尾日期和开头日期；随后 `trace` 里 `Dates = sorted(Dates)[1:]` 长度（3）大于过滤后的 `df_result` 行数 `n_periods`（2），导致 `make_subplots(rows=n_rows)`（`:3822–3827`）分配行数小于实际循环添加的子图行数 → 越界异常。

- **零 fork 替代方案**：如果 wrapper 确实要读 AlphaPurify 算好的逐股权重，**不要调 `trace()`，直接调它的纯计算内核 `fa.calc_stats_for_trace(rebalance_period, date_str)`**（`FactorAnalyzer.py:1492` 定义，签名参数名是 `period` 不是 `rebalance_period`——`trace` 对外才把参数名写成 `rebalance_period` 再位置传给 `calc_stats_for_trace`）。它直接在内存 `self.base_df` 上计算，**不启动 loky、不写 IPC、不构造 Plotly 图、不调 `fig.show()`**，在上述 248 个有效日期上**全部执行成功**。
  返回 4 元组 `(df_filt, df_result, dates_4, rebalance_dates)`：
  - `df_filt`（Polars DataFrame）列：`['symbol', 'g', 'quantile', 'trade_date', 'fut_ret_1', 'w', 'buy', 'sell', 'turnover', 'cost']`。
  - **调仓日双 `g` 陷阱（实测）**：在调仓日 `trade_date` 上，同一分位同时存在旧 epoch（`df_new` 重贴日期行）和新 epoch 两组 `g` 的持仓行，导致**直接按 `(trade_date, quantile)` 求 `sum(w)` 等于 `2.0`（实测 `1.9999999999999991`）**！
    - 过滤 **`g == 当日 max(g)`** 或 **`fut_ret_1.is_not_null()`** 后，新 epoch 建仓权重的分位 `sum(w)` 精确回到 **`1.0`**（实测两种过滤都得 `1.0`）。
    - 非调仓日只有一个 `g`（漂移中的持仓权重），直接分组求和即为 1.0。
  - 返回的 `df_result` 列名是 `ret_q1..ret_qN, ret_s_q..., ret_net_q..., ret_net_s_q...`（带 `_q` 前缀，`:1958`），**与 `returns_dict` 的 `ret_1`（无 `q`）命名规则不同**，外部勿混用列名。正式 wrapper 若已有 §4.3 的纯 Python 权重模拟器，自己算权重更干净、列名更统一。

#### （C）其他已实测确认的小型缺陷（汇总备查，非核心阻塞）

1. **负净值小数次幂 → `Ann. Return = NaN`**：`cum_nv[-1] < 0` 时 `cum_nv[-1]**(365.25/self.days)`（`:1081`/`:1231`/`:1270`）产生 `RuntimeWarning: invalid value encountered in scalar power` 并输出 `NaN`（在全部价格为正、最低 open=10 的面板上实测触发 `cum_ret_net_s_1 = -0.356` → `s_stats` `Ann. Return` 为 NaN）。自研统计或忽略 AP 年化列即可规避。
2. **`s_stats_panel` 换手率键名拼写不一致**：`:1298` 把空头面板平均换手的键写成 `'Ann. Turnover'`，而多空和多头面板（`:1111`、`:1259`）写的是 `'Mean Turnover'` → 三张 stats 表合并或统一取列时缺列。
3. **`map_freq` 与 `freq="1y"` 的 `pl.concat` 崩溃**：见 §4.10（首标的头两行间隔 ≥5 天时实测 `ValueError: cannot concat empty list` at `FactorAnalyzer.py:2067`）。另外 `_aggregation`（`:412`）写 `if type == "ic" or "rank_ic":`（漏了 `type ==` 比较，恒为 True），属于不严谨代码但目前两个分支体相同未引发行为差异；`self.freq` 非 `"20d"`/`"1y"` 且 `agg_freq` 为 None 时 `:1145` 用 `.dt.truncate(self.agg_freq)` 传 None 的代码路径在分钟/小时频下也有隐患（本报告只研究日频，列为非日频未验证项）。
4. **`excess_ret` 列名误导**：`df_heatmap_daily_l`（`:1185`）把「顶腿净收益减多空净收益」（`ret_net_{bins} - ret_net_ls`）命名为 `excess_ret` 做月度热力图——它**不是相对中证500 等业绩基准的超额收益**，不要把这个热力图当基准超额热力图引用。
5. **版本号不一致**：`pyproject.toml` / `__init__.py` = `1.0.6`，`setup.py` = `1.0.5`，`setup.ini` = `0.1.0`（上游仓库打包元数据混乱，所以只能用 git SHA 固定源码版本，PyPI 上的 `alphapurify==1.0.6` 不一定等于用户本地 `qclocal` 分支 `ca5aa85` 内容——`#403` 严禁直接 `pip install alphapurify` 后假定行为一致，建议 pin fork commit 或打补丁后的 commit SHA）。

### 6.3 100 股 × 500 日 `FactorAnalyzer.run()` 耗时与 Arrow IPC 临时文件实测

- **面板与机器**：100 只股票（`B000..B099`）× 500 个工作日（`2024-01-02` 起）= **50,000 行**，列为 `trade_date, symbol, open, close, f`（`close` 为几何随机游走价格，`open=close` 同值测试，`f` 含与次日收益相关的微弱信号加噪）。
- **IPC 文件体积**：把同样的 `fa.base_df` 用 `pa.RecordBatchFileWriter` 写成 Arrow IPC 文件，实测大小 = **`2,204,514` 字节 ≈ 2.10 MiB（2.20 MB）**（5 列 × 50,000 行）。
- **实测耗时表**（`time.perf_counter()`，同一 `FactorAnalyzer` 实例连续调两次 `run()` 以区分 loky 进程池冷/热启动；`init_s` 为 `FactorAnalyzer(...)` 构造耗时）：

| 环境与配置 | `max_workers` | `__init__` 耗时 (s) | 第 1 次 `run()` (s)（含 loky 冷启动） | 第 2 次 `run()` (s)（loky 已预热） | 单次 `run()` 写出的 `.arrow` 文件数 |
|---|---:|---:|---:|---:|---:|
| 环境 L（polars 2.2.0），`rebalance_periods=(2,), return_horizons=(1,2,3,4,5), bins=5, fac_shift=1` | **1** | `0.0016` | **`0.0987`** | **`0.0965`** | 1 |
| 环境 K（polars 1.35.2），同上配置 | **1** | `0.0038` | **`0.1076`** | **`0.1030`** | 1 |
| 环境 L，同上配置 | 4 | `0.0016` | **`2.3255`**（含约 2.2 s loky worker 冷启动与导入） | **`0.0903`** | 1 |
| 环境 K，同上配置 | 4 | `0.0041` | **`2.1053`** | **`0.0952`** | 1 |
| 环境 L，`rebalance_periods=("W","M","Q"), return_horizons=(1,5,10), fac_shift=None`（接近默认） | **1** | `0.0017` | **`0.1429`** | **`0.1348`** | 1 |
| 环境 K，同上默认配置 | **1** | `0.0071` | **`0.1591`** | **`0.1447`** | 1 |

  （读数规则：`probe_4` 里第 2 次计时 `paths_written.clear()` 后重新记录，因此 `ipc_files_written_last_invocation = 1` 是严格单次 `run()` 写出文件数 = 1 的直接证据；两次运行各自创建不同的 `tmpXXXXXXXX` 目录，`all_ever_ipc_dirs_removed` 对两次累计集合做检查为 `True`。）

- **结论（性能与并发设置）**：
  - 对 5 万行这种「100 股 × 500 日」（或全 A 5000 股 × 1 日截面批量循环前的常规单因子研究窗，例如 100～500 股 × 2500 日也仅百万行级）的小中规模面板，AlphaPurify 向量化 Polars 核心本身**极快**：`max_workers=1` 下 `run()` 仅需 **`0.10～0.16 秒`**。
  - **`max_workers > 1` 在小规模面板上首次调用要多付约 `2.1～2.3 s` 的 loky 进程启动成本**，而任务本身（把 5 万行拆成 6～8 个小任务）每个只需零点零几秒，进程通信开销远超计算收益，预热后耗时与 `max_workers=1` 基本持平（`0.090 s` vs `0.097 s`）。**因此 `#403` 应把 `max_workers=1` 设为默认接入参数**：既避免 loky 多进程边界（包括 `<stdin>` 不能运行、pickle 序列化失败、Windows/macOS spawn 问题），又避免 worker 驻留进程与资源争抢。若将来全 A 全历史面板达数千万行再单独做并发基准（当前性能结论仅限本次 5 万行样本）。
- **临时 Arrow IPC 文件落点与清理实测**：
  - 源码路径：`run_stats_parallel` 在 `FactorAnalyzer.py:2020` 使用 `with tempfile.TemporaryDirectory() as tmp_dir:`，`:2023` 写 `base_df_path = f"{tmp_dir}/base_df.arrow"`。
  - **落点**：在操作系统的临时目录下（macOS 本机 `tempfile.gettempdir()` = `/var/folders/y9/2l0mzyq50l7_sqfwzjp1853r0000gn/T`，完整路径形如 `/var/folders/.../T/tmpq9m57nlb/base_df.arrow`），**不在当前工作目录 cwd、不在仓库目录、也不在 Python 包目录下**。worker 进程通过 `pa.memory_map(path, "r")` 以只读方式 mmap 读取（`:38–40`），外层 `Parallel(..., mmap_mode="r")`（`:2043`）。
  - **正常路径清理**：每次 `run()` 结束后，检查所有捕获到的 IPC 目录 `os.path.exists(dir)` 全部为 `False`（`all_ever_ipc_dirs_removed = True`），系统临时目录下 `base_df.arrow` 残留列表为 `[]`，当前工作目录 `.arrow` 文件数前后均为 `[0, 0]`。
  - **异常路径清理**：强制让子任务内部抛异常（传 `tax_rate_direction=("bad",)`，触发 `:789` `ValueError: tax_rate_direction can be set to 'buy', 'sell', or 'both', got bad`），`run()` 向上抛出该 ValueError，但 `TemporaryDirectory` 上下文管理器 `__exit__` 仍被执行 → **`all_removed = True`**，临时目录和文件被清理干净。
  - **唯一会残留的情况**：进程被外部 **`SIGKILL`（`kill -9`）或机器断电强杀**（`with` 语句没机会执行清理；残留的是 `$TMPDIR` 下的临时文件，不会污染仓库目录，操作系统会定期清理临时目录）。
  - **loky worker 进程驻留**：`run()` 结束后 loky 可复用执行器默认**不立即关闭 worker 进程**——在跑过 `max_workers=4` 的进程内，`mp.active_children()` 实测仍有 **4 个 `LokyProcess-*`** 存活（即使后续 `max_workers=1` 调用结束它们也继续驻留以备复用），直到 Python 进程退出时才由 loky 的 atexit 钩子统一回收。它们打开过的 `base_df.arrow` 在目录被删除后不占路径名。**这再次支持 `#403` 采用「每次研究任务起一个独立 Python 子进程脚本、写完结果文件即退出」的桥接模式：既保证 `__main__` 可 pickle 导入、隔离依赖，又在进程退出时自动 100% 回收全部 loky worker 与内存，不留守护进程。**

---

## 7. 必测问题 4（下）：「零 fork 纯外部包装」vs「最小 fork 补丁清单」两套方案评估

### 7.1 方案 A：零 fork 修改、纯外部包装（不改 AlphaPurify 任何文件）

**能稳定做到的（已实测验证）**：
1. **锁精确依赖版本 + 子进程桥 + `PYTHONDONTWRITEBYTECODE=1` + `PYTHONPATH` 指向固定 SHA checkout**：完全隔离 `q_stock_skills/.venv` 与生产运行，不污染源码目录（git checkout 以只读引用挂载）。
2. **参数层包装绕开 `ResearchConfig`**：wrapper 强制把 `base_rate / fee_rate / slippage_rate / tax_rate` 转成 `tuple([float(x)])`、`tax_rate_direction` 转成 `(str(direction),)`，构造后立即断言 `fa.tax_rate_direction in ("buy","sell","both")` 且 `isinstance(fa.fee_rate, float)`（防呆校验）——可 100% 绕开 §6.1 的 `[0]` 解包错误。
3. **`multiOLS` 外层包装**：按 §3.5 `row_id` + 预清洗 + left-join 回原面板 + 截面最小样本门禁 —— 完全可行。
4. **绘图 HTML 报告**：直接调 4 个子 sheet `return_fig=True` + `pio.show` 拦截 + `fig.write_html(...)` —— 完全绕开 `full_sheet` 返回 `None` 与弹窗。
5. **IC 与分层收益读取**：
   - 若**不用分位回测只要 IC/RankIC**：可以**完全不调用 `run()`**，而是 wrapper 写一个临时 Arrow 文件，循环调用纯计算函数 `fa.calc_stats_for_horizon((d, arrow_path))`（`FactorAnalyzer.py:1324` 定义，**本方案已实测直接调用成功**）。其返回 7 元组：`(period, df_polars, mean_ic, ic_stats_dict, mean_ic_autocorr, monthly_ic_df, industry_contrib)`。wrapper 自行执行 `df_polars.to_pandas()` 组装 `ics_dict`、用 `ic_stats_dict` 组装 `ic_stats_panel` —— **这样彻底绕过 `calc_stats_for_period` 及其 `PL` 崩溃、绕过 `run_stats_parallel` 的 loky 多进程与 `freq="1y"` `pl.concat` 崩溃**，连 Arrow 文件生命周期都由 wrapper 自己用 `with tempfile.TemporaryDirectory()` 掌控！
   - 若**要分位回测结果**：外部 `run()` 必须在完整非空 `rebalance_periods` 下执行（传 `rebalance_periods=()` 已实测在 `:2067` 抛 `ValueError: cannot concat empty list`）；wrapper 可以在调 `run()` 前检查 `fa.freq == "1y"` 提前报清晰错误、调后自行清洗 `returns_dict` 的 `NaT` 标签并处理 Polars 2.2 的 null IC 行。

**无法仅靠外部包装解决的硬伤（方案 A 的核心代价与风险）**：
1. **一旦调用 `run()` 的分位回测（`calc_stats_for_period`），就无法避开 `PL = mean_ret / mean_loss` 的 `TypeError` 地雷**（§6.2-A）：
   - 只要 `rebalance_periods` 非空且包含 `calc_stats_for_period`，三处 `'P/L'` 计算无条件执行，无参数可关。
   - 纯 `try/except TypeError` 捕获后**拿不到部分结果**（异常发生在 `Parallel(...)` 整体返回之前，`fa.run()` 的解包赋值未完成，连算好的 IC 也不会绑定到 `self.ics_dict` 上）；重跑同样崩。唯一零 fork 出路是「**不用 `run()`、也不用 `calc_stats_for_period`**，放弃 AP 分层回测」——那 AP 在方案 A 下实际上只剩 `calc_stats_for_horizon` 一个截面相关计算工具（而这一点用 10 行 numpy/polars 自己写更快更干净），买椟还珠。
2. **调仓相位与不可成交语义不在 wrapper 掌控内**：即便外部固定窗口起点，`rebalance_periods=(2,)` 仍受截面过滤影响（§4.6），`fill_null(0.0)` 稀释与跳价（§4.7）仍在；`report_sim`/`tradable_sim` 依然必须自研。
3. **参数包装约定脆弱**：上游/新成员若绕过 wrapper 直接写 `ResearchConfig(base_rate=0.02, tax_rate_direction="sell")`（文档和示例就是这么教的），立刻报错或变成 `'s'`，排查成本高。

**方案 A 适用定位**：**适合作为「坚决不改 fork」约束下的折中路线**：只用 AlphaPurify 的 `AlphaPurifier`（配 §3.5 wrapper）与 `FactorAnalyzer.calc_stats_for_horizon`（外部循环直调拿 IC），分位与组合回测全部自研，HTML 用 4 子图拼装。代价是放弃了 AP 一键 `run()` + 分层报告整合体验，仍需要 wrapper 自己拼装部分 `self.*` 属性（若还想调 IC sheet）。

### 7.2 方案 B：最小 fork 补丁清单（地图外实施阶段在 `daanZao/AlphaPurify` 单独 issue/分支提交）

按建图期用户已拍板纪律（地图 `#394` Notes 第 6 条：用户已预授权**地图外实施阶段**在 `daanZao/AlphaPurify` 单独建 issue/分支修小 bug，但**地图内绝不修改或推送 AlphaPurify 工作区文件**），本报告只在**会话 scratch 临时副本**上应用候选补丁并实测验证通过（原仓库 37 个文件 SHA 全程未变，验证脚本见 `files/research-399/verify_minimal_fork_patches.py`）。

#### 7.2.1 候选补丁点全清单（6 个点，精确到文件、函数、行号；推荐白名单勾选 F1～F4 共 4 点）

| 编号 | 优先级 / 是否建议进白名单 | 文件与函数 | 精确行号（基于 `ca5aa85`） | 改动内容与代码（已在临时副本实测） | 对正常结果的影响 |
|---|---|---|---|---|---|
| **F1** | **P0 必打（建议勾选）** | `FactorAnalyzer.py`：dataclass `ResearchConfig` 与 `FactorAnalyzer.__init__` | `:22–26` 与 `:192–199`（共 5+5 行） | 见下方代码块 F1 | 对传 tuple 的旧代码与默认值结果 **100% 不变**；传普通 float/str 从报错变为正常生效 |
| **F2** | **P0 必打（建议勾选）** | `FactorAnalyzer.py` → `calc_stats_for_period` | `:1080–1081`、`:1230–1231`、`:1269–1270`（6 行单行替换） | 见下方代码块 F2：`PL` 判 `mean_loss` 非 None/非 0，`ann_ret` 判 `cum_nv[-1] > 0` | **只影响 stats 面板的 `'P/L'` 与 `'Ann. Return'` 字段**；正常值不变，病态 None/负净值从「崩 `run()` / NaN 警告」变为干净 `np.nan`；**`returns_dict` 与 `ics_dict` 0 改动** |
| **F3** | **P1 推荐（建议勾选）** | `FactorAnalyzer.py` → `calc_stats_for_period` | `:1062–1064`（4 行替换为 6 行） | 见下方代码块 F3：用 `replace_strict` 映射到下一面板交易日替代 `shift(-1)` | `ret/cum/ls` 数值 **0 改动**，前 N-1 行标签 **0 改动**；仅末行 `trade_date` 从 `NaT` 变成最后交易日（本例 `2026-01-23`），行数不变 |
| **F4** | **P1 推荐（建议勾选；外部 wrapper 已预清洗 NaN 时可降级为可选）** | `FactorAnalyzer.py` → `calc_stats_for_period` | `:537` `df = _load_worker_df(base_df_path).clone()` 之后（插 1 行或在 clone 后链式加 filter） | 见下方代码块 F4：分箱前 `.filter(pl.col(self.factor_name).is_not_null() & ~pl.col(self.factor_name).is_nan())` | 对**本来就没有 null/NaN 因子**的正常面板 **完全 0 影响**（`all_dates`、调仓日、收益全部不变）；杜绝 NaN 进顶分位与 null 占坑错位 |
| F5 | P2 可选（**不建议勾选**；用外部 4 子方法替代即可） | `FactorAnalyzer.py` → `create_single_fac_full_sheet` | `:3739–3743` | 收集 `figs = [...]` 并 `if return_fig: return figs`；**若改必须同步改 `tests/test_FctorAnalyzer.py:50` 的 `.empty` 断言**（`Figure`/`list` 都无 `.empty`） | 会改变 API 返回类型并牵动仓库测试；外部 wrapper 调 4 个子方法已完全够用 |
| F6 | P2 不推荐（**禁止开放/禁用 `DataBase`**） | `Database.py` → `DataBase.save`（及 `process_code`） | `:488`（`logger = setup_logger()`）以及连带 `:490–495`、`:73–114` | 若只删 `:488` 未使用变量 `logger` 虽能消 NameError，但**仍留下 86/96 文件名错配股票的灾难**；要修得连 `zip` 配对与 `append=False` 非重叠日期丢弃一起改 | 修复面大、收益为负（`FactorAnalyzer` 根本不依赖 `DataBase`），修了反而诱导别人使用有坑的 API |

##### 代码块 F1（`FactorAnalyzer.py`：`ResearchConfig` 与 `__init__`）

```diff
 @dataclass
 class ResearchConfig:
     rebalance_periods: tuple[int | str] = ("W","M","Q")
     return_horizons: tuple[int] = (1,5,10)
     horizon_rolling_period: int = 20
     bins: int = 5
     fac_shift: int | None = None
-    base_rate: float = 0.02,
-    fee_rate: float = 0.0003,
-    slippage_rate: float = 0.001,
-    tax_rate:float = 0.0,
-    tax_rate_direction: str = "sell",
+    base_rate: float = 0.02
+    fee_rate: float = 0.0003
+    slippage_rate: float = 0.001
+    tax_rate: float = 0.0
+    tax_rate_direction: str = "sell"
     overnight: str = "on"
```

```diff
-        self.base_rate =  self.research_cfg.base_rate[0]
+        _one = lambda v: v[0] if isinstance(v, (tuple, list)) else v
+        self.base_rate = _one(self.research_cfg.base_rate)
         self.overnight = self.research_cfg.overnight
         self.bins = self.research_cfg.bins
         self.fac_shift = self.research_cfg.fac_shift
-        self.fee_rate = self.research_cfg.fee_rate[0]
-        self.slippage_rate = self.research_cfg.slippage_rate[0]
-        self.tax_rate = self.research_cfg.tax_rate[0]
-        self.tax_rate_direction = self.research_cfg.tax_rate_direction[0]
+        self.fee_rate = _one(self.research_cfg.fee_rate)
+        self.slippage_rate = _one(self.research_cfg.slippage_rate)
+        self.tax_rate = _one(self.research_cfg.tax_rate)
+        self.tax_rate_direction = _one(self.research_cfg.tax_rate_direction)
```

> 注意 `_one` 兼容 tuple/list 与标量，因此上游 examples/tests 或 wrapper 传入 tuple 也能继续工作，不会破坏向后兼容。即使打了 F1，wrapper 层仍建议传普通 `float`/`str`（代码可读），并在测试里断言 `fa.tax_rate_direction == "sell"`。

##### 代码块 F2（`FactorAnalyzer.py` → `calc_stats_for_period` 三处统计块）

多空块（行 1080–1081）：
```diff
-        PL = mean_ret / mean_loss
-        ann_ret = cum_nv[-1]** (365.25 / self.days) - 1
+        PL = (mean_ret / mean_loss) if (mean_loss is not None and mean_loss != 0) else np.nan
+        ann_ret = (cum_nv[-1] ** (365.25 / self.days) - 1) if (cum_nv is not None and len(cum_nv) > 0 and cum_nv[-1] > 0 and self.days > 0) else np.nan
```
多头块（行 1230–1231）：
```diff
-        PL = mean_ret_l / mean_loss
-        ann_ret = cum_nv[-1]** (365.25 / self.days) - 1
+        PL = (mean_ret_l / mean_loss) if (mean_loss is not None and mean_loss != 0) else np.nan
+        ann_ret = (cum_nv[-1] ** (365.25 / self.days) - 1) if (cum_nv is not None and len(cum_nv) > 0 and cum_nv[-1] > 0 and self.days > 0) else np.nan
```
空头块（行 1269–1270）：
```diff
-        PL = mean_ret_s / mean_loss
-        ann_ret = cum_nv[-1]** (365.25 / self.days) - 1
+        PL = (mean_ret_s / mean_loss) if (mean_loss is not None and mean_loss != 0) else np.nan
+        ann_ret = (cum_nv[-1] ** (365.25 / self.days) - 1) if (cum_nv is not None and len(cum_nv) > 0 and cum_nv[-1] > 0 and self.days > 0) else np.nan
```
（三段局部变量名都恰为 `cum_nv`，所以三行的 `ann_ret` 表达式完全相同。若只想做极限最小改动，**只改 3 行 `PL`、不改 3 行 `ann_ret` 也已足以消除 `TypeError` 崩溃**；3 行 `ann_ret` 保护只是顺带消除负净值 `RuntimeWarning` 噪音，二者互不影响。）

##### 代码块 F3（`FactorAnalyzer.py` → `calc_stats_for_period` 末行标签 NaT，行 1062–1064）

```diff
-        df_result = df_result.with_columns(
-            pl.col(self.trade_date_col).shift(-1) 
-        )
+        _pd_dates = self.base_df.select(pl.col(self.trade_date_col)).unique().sort(self.trade_date_col)[self.trade_date_col].to_list()
+        _next_map = {_pd_dates[i]: _pd_dates[i + 1] for i in range(len(_pd_dates) - 1)}
+        df_result = df_result.with_columns(
+            pl.col(self.trade_date_col).replace_strict(_next_map, default=None).alias(self.trade_date_col)
+        ).filter(pl.col(self.trade_date_col).is_not_null())
```

- **版本兼容关键点（实测踩坑验证）**：必须用 **`replace_strict(..., default=None)`**，**不能写 `replace(..., default=None)`**——因为 `Expr.replace` 的 `default` 参数在 Polars 2.0 已被移除（在 Polars 2.2.0 会抛 `ArgumentRemovedError: the argument 'default' for 'Expr.replace' ... has been removed in version 2.0`），而 `replace_strict` 在 `polars 1.35.2` 与 `2.2.0` 上均已实测通过。
- 含义：把每个收益行原来的日期 `u` 映射到 `self.base_df` 完整交易日序列中它的**下一交易日**，使所有 bar（包括最后一个幸存行 `u_last`）都获得真实结束 open 日期（如 `2026-01-23`），不再产生 `NaT` 标签。如果业务希望 `returns_dict` 末行与前面行保持完全一致的「下一交易日 open 标签」口径，本补丁正是把最后那行补回它本该有的标签。

##### 代码块 F4（`FactorAnalyzer.py` → `calc_stats_for_period` 分箱前滤掉 null/NaN 因子）

```diff
     def calc_stats_for_period(self,args):
         period, base_df_path = args
         ###########################################贴标签分箱
-        df = _load_worker_df(base_df_path).clone()
+        df = _load_worker_df(base_df_path).clone().filter(
+            pl.col(self.factor_name).is_not_null() & ~pl.col(self.factor_name).is_nan()
+        )
```

- 位置在 `rank`、`n_stocks = pl.len()`、`pos_index`（`:540–546`）**之前**，使分箱人数与排序完全基于有效因子值，杜绝 Polars `NaN` 进最高分组与 `null` 因子占用 q1 坑位把其他股票挤到更高档位。
- 注意它**只**修分箱顺序，不改变 `:565` `price_fut` 跨缺失行跳价语义（后者涉及收益口径，明确建议不在最小补丁里动，交给自研回测解决）。若希望 `calc_stats_for_trace` 行为一致，可在其 `:1497` 前加同样的 filter（本次补丁验证脚本未把 `calc_stats_for_trace` 改动纳入断言，故列为可选一致性项；wrapper 若已预清洗因子 NaN，两者自然一致）。

#### 7.2.2 候选补丁的临时副本实测验证结果（真实跑通，不是纸面 diff）

本报告把 AlphaPurify 包目录复制到会话 scratch 临时目录（**原仓库零接触**），用与上文完全一致的字符串替换（每处断言在文件中唯一匹配，否则报错退出）应用 **F1 + F2（含 3 行 ann_ret 保护）+ F3 + F4** 后，在 **Polars `1.35.2` 和 `2.2.0` 两套环境**下运行验证脚本 `files/research-399/verify_minimal_fork_patches.py`，结果：

| 验证项 | 打补丁前（`ca5aa85` 原版） | 打 F1～F4 后（临时副本，两环境实测结果一致） |
|---|---|---|
| 传普通 float 费率（`base_rate=0.02, fee_rate=0.0, ...`） | 构造期 `TypeError` | **构造与 `run()` 正常** |
| 传字符串 `tax_rate_direction="sell"` | `self.tax_rate_direction` 变 `'s'`，`run()` 抛 `ValueError ... got s` | **`self.tax_rate_direction == "sell"`，`run()` 正常** |
| 传 tuple（向后兼容） | 正常，手算最大差 `0.0` | **正常，手算最大差仍为 `0.0`** |
| `fac_shift=1, price_col="open"` 13 根 bar 所有收益/净收益/净值列 vs 纯 Python 手算 | 差 `0.0`（末行标签 NaT） | **差仍为 `0.0`**（全部非日期列逐行相等） |
| `returns_dict` 行数与末行标签 | `13` 行，末行标签 `NaT` | **`13` 行**（行数未丢），末行标签变为 **`2026-01-23`**，首行标签仍为 `2026-01-07` |
| 100% 胜率多空用例（原 `:1080` 崩） | `TypeError` | **`run()` 正常返回，`ls_stats_panel['P/L']` 为 `NaN`** |
| 多头全涨但多空有亏用例（原 `:1230` 崩） | `TypeError` | **`run()` 正常返回，`l_stats_panel['P/L']` 为 `NaN`** |
| 空头全赚但多头/多空有亏用例（原 `:1269` 崩） | `TypeError` | **`run()` 正常返回，`s_stats_panel['P/L']` 为 `NaN`** |
| Polars 真 `NaN` 因子落在调仓行 | 混入 q3，顶腿首 bar 变成 B 的 `-4.17%` | **NaN 被滤除，顶腿恢复 A 的 `-1/12 = -8.33%`**（断言 `<1e-12` 通过） |
| 字符串调仓周期 `rebalance_periods=("W",)` | 末行标签 `NaT` | 标签尾部为 `['2026-01-21','2026-01-22','2026-01-23']`，**无 `NaT`** |

验证脚本在 `finally` 中 `shutil.rmtree(tmp_root)` 自动清理临时副本（实测运行后无任何临时目录残留），原仓库未产生任何写入或字节码文件。

### 7.3 两套方案代价与风险对比表

| 维度 | 方案 A：零 fork 修改、纯外部包装 | 方案 B：最小 fork 补丁白名单（推荐 F1～F4 共 4 点） |
|---|---|---|
| 对 AlphaPurify 仓库/分支要求 | 零修改，直接引用 checkout `ca5aa85`（或 PyPI wheel——**不建议 PyPI，因版本号混乱且 PyPI 代码未必等于 fork `qclocal`**） | 在 `daanZao/AlphaPurify` 地图外实施阶段单独建 issue 与分支，提 F1～F4（约 **30～40 行净改动，集中在 1 个文件 `FactorAnalyzer.py`、2 个函数/`__init__` + 模块 dataclass**），合并后记录新 commit SHA |
| 核心运行路径能否直接调 `FactorAnalyzer.run()` | **不稳定**：分位回测受 `PL` `TypeError`（§6.2-A）无差别阻断，无法通过配置关闭；要么放弃 `run()` 改用直调 `calc_stats_for_horizon`（绕开分位回测），要么自研回测 | **稳定**：F2 从根上消除 3 处 `TypeError`；F1 消除参数地雷；F3/F4 消除末行 `NaT` 与 NaN 分箱静默错位 |
| 参数与使用体验 | wrapper 必须时刻包 tuple、拦截 `tax_rate` 首字符陷阱；其他直接调用者容易踩坑 | 对外接口与文档示例一致（float/str 可传），且向后兼容 tuple |
| 数据对齐与日期标签 | wrapper 每次使用后处理 `NaT`、过滤 Polars 2.2 null IC 行、核验分箱 `null` 占位偏移（外部无法干净修复内部 bin 顺序） | F3 原生给全正确交易日标签；F4 原生保证有效因子截面分箱 |
| 维护与上游漂移风险 | **零上游同步负担**（从不合并上游）；但 wrapper 要写更多防御代码（直调内部私有方法 `calc_stats_for_horizon` 并模拟 `run_stats_parallel` 的属性装配，若上游改内部函数签名同样会坏——同样绑定了 `ca5aa85` 内部结构） | 补丁点极少且集中在 `calc_stats_for_period` 末尾纯统计段与参数解包处，与上游核心 Polars 计算逻辑正交；合并冲突概率低。需建立「锁 fork commit SHA + 上游同步时重跑本报告验证脚本」纪律 |
| 补丁合入成本与审查难度 | 无 | 极低（4 个补丁点都在单文件、机械 diff，可在 PR 中附带本报告 `verify_minimal_fork_patches.py` 或等价的 pytest 用例作为 CI 门禁） |
| 不解决的问题（两方案都一样） | 相位锚定（`all_dates[::2]` 依赖起点）、不可成交掩码、无现金/基准超额、年化口径与 t 检验重叠、报告联合回归 `f_k` 与 `Alpha Model IC` | 同左——**这些本来就不该靠 fork 补丁解决，应由自研 `report_sim`/`tradable_sim` 与报告统计模块承担** |

### 7.4 最终推荐方案与能力分工清单（直接供 `#403` / `#405` 引用）

#### （1）推荐接入形态：`子进程 CLI 桥 + 独立 uv venv（精确 lock）+ 最小 fork 补丁白名单 F1～F4`

- **桥接主方案（生产/批量研究首选）**：
  1. `q_stock_skills` 侧（因子研究层适配器，不进 MCP 主路径）把标准面板写成 Parquet/Arrow（`trade_date` 统一转 pandas `datetime64[ns]` 或可 cast 的 `Datetime`、`stock_code` 字符串、价格列如 `open`/`close`、因子列 `factor`、行业/风格暴露列明确命名）。
  2. 用 `subprocess.run([...], cwd=<scratch_run_dir>, env={..., "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": "<fork_checkout>"}, timeout=...)` 调用位于**独立 uv venv** 下的桥接 Python 脚本（脚本文件落盘，不用 `python -c` 或 `python -` stdin，以防多进程/loky 问题；同时配置默认 `max_workers=1` 双保险）。
  3. 桥接脚本内 `import plotly.io as pio; pio.show = lambda *a, **k: None`，跑 `FactorAnalyzer` 并把结果落盘为机器可读 `parquet`/`json`（`returns` 序列按修正后日期索引、`ic` 序列过滤 null 后按日期落盘、统计表 JSON）+ `fig.write_html` 生成 4 个子 sheet 的 HTML 文件，**子进程正常退出自动回收全部 loky worker 与临时内存**。
  4. `q_stock_skills` 主进程读取这些标准工件并落本地研究工件目录/manifest（**`q_stock_skills` 主应用、CLI、MCP 绝不 `import alphapurify`、绝不依赖本地 sibling checkout 路径**，符合地图 Notes 第 6 条「代码宿主与 AlphaPurify 角色」红线）。
- **交互探索 / notebook 场景（可选次方案）**：允许在研究专用环境（`~/.venvs/qstock-factor-research` 或仓库 gitignored 的 `.venv-factor-research`）里**进程内 import** AlphaPurify 打补丁后的 checkout；此时仍需显式设 `PYTHONDONTWRITEBYTECODE=1`（或确保 checkout 目录只读权限/不在该目录下直接运行 python）并禁 `pio.show`，且遵守调参/探索不读封存 Holdout 指标的纪律。
- **环境锁定建议（给 `#403`）**：
  - **Python**：3.11（本次用 `3.11.15` 验证；AlphaPurify `pyproject.toml` 声明 `>=3.10`）。
  - **依赖**：采用本报告 `files/research-399/requirements-lock-pl1.35.txt`（`polars==1.35.2, pandas==2.2.3, numpy==1.26.4, scipy==1.14.1, pyarrow==17.0.0, plotly==5.24.1, scikit-learn==1.5.2, joblib==1.4.2` 等）提交为仓库中的锁定工件（如 `requirements/factor-research.lock` 或独立 `pyproject` 目录的 `uv.lock`），**绝不使用 AlphaPurify 原版未锁的 `pip install alphapurify` 或 bare `polars`**。
  - **AlphaPurify 源码版本**：pin **打补丁后的 fork commit SHA**（`daanZao/AlphaPurify` 独立分支提交 F1～F4 后的 commit；在补丁合入前临时验证可 pin `ca5aa85553f343f66b864b5ea0387ecaeff2b6c5` + 明确的补丁白名单版本标识）。建议固定一份 `alphapurify.lock.json`（记录 `repo_url, commit_sha, patch_list: ["F1","F2","F3","F4"], requirements_lock_sha256`）。
  - **上游同步策略**：锁定特定 commit 后不自动跟随上游；每次升级上游或 rebase fork 时重跑本报告的 4 个对拍脚本 + 补丁验证脚本（单套环境总耗时 < 1 分钟，已实测单套 venv 跑完全部 4 个对拍脚本含全部断言总墙钟约 23.1 s，两套环境串行跑 8 次共 45.7 s），全部断言通过才更新锁文件。

#### （2）能力分工清单：哪些直接用 AlphaPurify、哪些一律自研（供 `#405` 与地图定稿）

| 能力项 | 归属建议 | 精确理由与注意事项（基于本报告实测） |
|---|---|---|
| 去极值 / `multiOLS` 风格+行业中性化 | **条件性使用 AlphaPurifier（必须套 §3.5 wrapper）** | `multiOLS` 残差与 numpy `lstsq` 手算差 `0.0`、速度快；但必须外层处理丢行/行序/`industry=None` 入参考组/数值哑变量冲突/`scale_X` 全局化问题，且**报告 `report191` 因子正交残差 `ε_t^K` 口径需与报告定义完全对齐**（行业基准与风格集按 CNE5-avail/full 契约由 `#401`/`#402` 定） |
| 单因子 RankIC / Pearson IC 序列与 `Mean/Std` 均值波动 | **直接用 AlphaPurify（或自研辅助核对）** | 实测 IC 计算数值精确（与手算差 `<1e-12`），`price_col="close"`、`fac_shift=None`（close-to-close 次日收益）或 `price_col="open"`、`fac_shift=1`（次日 open 起收益）均无未来函数；读 `ics_dict` 先过滤 null IC 行；**注意 `price_col="open"` 的标签是执行日而非信号日** |
| AP 的 `ic_stats_panel` `IR` 与 `t-stat` | **只作辅助展示，不作报告主裁决** | `IR` 未年化（不乘 `√252` 或 `√(252/d)`）；`t-stat` 无重叠窗口/Newey–West 修正；`ics_dict` 在 Polars 2.2 下含 null 行需先过滤 |
| 报告主口径单因子 **Factor Return `f_k`、IR（`d=1..5`）、因子收益相关去重 `ξ`** | **一律自研（numpy/polars 截面联合 OLS）** | 报告 p.17 是多元联合截面回归系数与 `252/d` 年化 `√(252/d)` IR；AP 没有该指标（AP 只有 IC 和分层多空，没有截面回归因子收益 `f_k` 提取器；`Exposures` 也不是报告口径 `f_k` 工具，本次未展开测试） |
| 报告主口径 **Alpha Model IC `corr(E_t(ε_{t+1}), ε_{t+1})` 与 `TStat`** | **一律自研** | 报告 p.20 是「各目标因子残差 × 过去 T 日（组合预测 T=250）因子收益均值合成 `E_t`」与下一期纯 α 截面 `ε_{t+1}` 的 Pearson 相关；AP 只能算单因子直接对原始收益的相关（除非用 `syn_price` 技巧绕过且只限简单相关，仍不如 30 行 numpy 干净） |
| 无交易约束的**分位多空分层辅助对照**（如十分位/五分位多空曲线、分组年化） | **可用 AlphaPurify（打 F1～F4 后），仅作辅助诊断** | 在打 F2 防 `PL` 崩溃、固定面板起点保持调仓相位、预清洗 NaN 因子、不把末行 NaT 丢掉的前提下，AP 分层回测内核数值与手算 0.0 误差，速度快且出 HTML 图方便。**但若坚持零 fork（方案 A）则不要走 AP 分层回测，改自研简易分层脚本** |
| 研报主口径 `report_sim`（近似剔除近似口径）与 `tradable_sim`（买不进不成交/递补或留现金、卖不出强制继续持有漂移，次日开盘成交，剔除停牌/涨跌停，基准中证500 超额） | **一律自研** | AP 分位组合强制满仓无现金（`sum(w)=1`）、无基准指数序列入口（其 `excess_ret` 列名不是基准超额）、无行业/风格敞口约束、无 LP 目标权重入口、不可成交只能外部做「同组超配递补」且做不到「卖不出继续持有」 |
| 成本罚函数 LP 组合优化（HiGHS/`scipy.optimize.linprog`）与组合权重 `w_t` | **一律自研** | 地图 Notes 第 11 条已拍板 LP 用开源 HiGHS，AP 无优化器 |
| Plotly 研究辅助报告（IC 图、分层多空/多头/空头图） | **直接用 AlphaPurify 4 个子 sheet 方法 + wrapper 导出 HTML** | 四个子方法单独调用均返回有效 `Figure`；禁弹窗用 `pio.show` 拦截后 `write_html`；**禁用 `create_single_fac_full_sheet` 与 `trace` 绘图（或仅在明确避开 `pos=1` 且不介意 `fig.show` 时用 `trace`）** |
| `DataBase` 本地因子读写、`Exposures` 归因模块 | **`DataBase` 禁用**；`Exposures` 本次未实测验证、首版不进正式流程 | `DataBase.save` 文件名错配股票（86/96 实测）；`Exposures` 静态已知列口径与 `FactorAnalyzer` 多/空分组相反（见仓库内已有静态笔记，未在本次必测范围内实测）——首版 Factor Set 研究闭环不需要它 |

---

## 8. 未执行项、待验证项与建议后续票

### 8.1 本次已执行与严格未执行边界

- **已执行**：4 个必测问题全部「源码逐行阅读 + 隔离 venv 实测 + 纯 Python/numpy 手算对拍」，并加测了跨 8 个 Polars 版本的依赖敏感性、4 个交付探针脚本在 2 套完整 venv 下的复跑通过、候选 fork 补丁在 scratch 临时副本上的真实编译运行与回归验证；以及收尾前对全部交付脚本在 2 套 venv 上的整批复跑通过（全部退出码 0）。
- **严格未执行（遵守红线）**：
  - 未修改/创建/删除 AlphaPurify 目录内任何文件（包括 `.pyc`、`__pycache__`、`.egg-info`、`.pytest_cache`），未在其目录运行 python，未 `pip install -e`。
  - 未安装任何包进 `q_stock_skills/.venv` 或系统 Python；未改动任何 `pyproject.toml` 或 lock 文件。
  - 未发起任何证券上游网络请求（baostock / fuyao / 妙想 / akshare 调用数为 **0**），未读写任何 PG 库（PG 连接数为 **0**），未运行任何 pytest，未开 PR，未 push `main`，未编辑地图 `#394` body，未改动其他 issue，未在 `daanZao/AlphaPurify` 建 issue 或 push 分支（fork 补丁实施属地图外下游工作）。

### 8.2 待验证项（诚实列出本次未实测或仅单样本实测的事项）

1. **全 A 大规模面板与并发扩展**：本次只测了 50,000 行（100×500）和几千行小手算面板，`max_workers=1` 约 `0.1 s`；全 A 5000 股 × 2500 日（约 1250 万行）的内存占用、Arrow IPC 大小、`max_workers=4/8` 冷/热启动收益、loky 长任务稳定性均**待验证**（本报告不外推）。
2. **`analysis_cfg["agg_freq"]` 非 None 分支与字符串 `rebalance_periods` 的细节**：默认日频 `freq` 被推断为 `"20d"`（走 `%Y-%m` 月表分支）已实测跑通；显式传 `agg_freq`（如 `"1mo"`/`"ME"`）在 Polars 1.35 与 2.2 的 `dt.truncate` 兼容性及非 `"20d"` 分支里 `dt.truncate(self.agg_freq)` 路径（`:1145`）未实测——**建议 wrapper 不传 `agg_freq` 并在自身代码里按月聚合 IC/收益**，若确需使用先补测。
3. **字符串调仓周期（`"W"/"M"/"Q"`）下的精确手算对拍**：本次只对字符串周期测了 `run()` 能跑通、四个子 sheet 能出图、以及补丁 F3 标签无 `NaT`（`("W",)` 标签尾部为 `01-21, 01-22, 01-23`），未对 `("W",)` 的调仓日/换手写完整纯 Python 逐行 0.0 误差对拍（其 `g` 分组逻辑与整数周期不同，`:605–631` 用 `rebalance_flag.cum_sum()-1`）。若 `#405` 要用周/月调仓辅助口径，建议在实施票补一个与本文同规格的 `("W",)` 手算对拍。
4. **`calc_stats_for_trace` 加 F4 预过滤后与 `calc_stats_for_period` 的逐股权重一致性**：F4 只在 `calc_stats_for_period` 中实测验证；若未来补丁白名单扩展到 `calc_stats_for_trace`，需补同样的逐股权重回归测试（外部 wrapper 预清洗因子 NaN 则无此差异）。
5. **A 股真实停牌/涨跌停规则与 `stock_daily_qfq` 尺度交互**：本次全部用合成价格验证机制；真实 A 股前复权 `open` 序列在除权日的价格跳变已由 qfq 处理，但「次日开盘涨停不可买/跌停不可卖」的一字板判定（`open == high_limit` 与 `open == low_limit`、停牌缺行 vs `stock_daily` 是否有行）属于 `#400`（输入底座 PIT/非 ST）与后续 `tradable_sim` 实施票的实测范围，本次零 PG 读取未验证。
6. **`Exposures` 归因与 `DataBase` 读取方法**：`DataBase.save` 已实测不可用并建议禁用；`Exposures` 未在本次题目必测范围内做手算对拍，首版不建议纳入关键路径，若后续需要归因诊断再单独立小票验证。

### 8.3 建议后续票（供地图协调 session 参考；本票内不创建新 issue）

按地图「前序关闭重检」与任务拆分纪律，建议将以下事项带入地图下已有的决策票/实施票（优先并入已存在的 `#403`、`#405` 与 `#400`/`#406`，避免重复建票；确需独立跟踪的建议票列出供协调 session 决定）：

1. **并入 `#403`（决策：AlphaPurify 接入契约、隔离环境锁定与 fork 补丁白名单）直接拍板的输入**：
   - 拍板桥接主形态（推荐一次性子进程 CLI 桥 + Parquet/Arrow 输入输出 + JSON 摘要 + 子 sheet HTML）与隔离 venv 存放位置（如用户目录 `~/.venvs/qstock-factor-research` 或仓库 gitignored `.venv-factor-research`），锁定 `requirements-lock-pl1.35.txt`。
   - 勾选 fork 补丁白名单：建议勾选 **F1（参数标量化兼容）、F2（`PL` None 保护与 `ann_ret` 保护）、F3（末行标签 NaT 修复，用 `replace_strict`）、F4（分箱前滤因子 null/NaN）**；明确不勾选 F5/F6，禁用 `DataBase.save`、禁用 `full_sheet`、避免 `trace()` 绘图。
   - 拍板地图外 fork 实施票：在 `daanZao/AlphaPurify` 单独开 issue + 分支（基于 `ca5aa85`），只改 `FactorAnalyzer.py` 一个文件，附 `files/research-399/verify_minimal_fork_patches.py` 等价测试作为验收证据（不推送本地未打补丁工作区文件，由 fork issue 正规流程完成）。
2. **并入 `#405`（决策：因子研究双口径指标体系、研究报告结构与 Factor Set Manifest 契约）**：
   - 明确定义术语与参数命名消除「T+2」歧义：`execution_lag_open_bars=1`（次日开盘价成交）+ `holding_bars=2`（T+2/隔日换仓周期），并把研报 p.24「次日开盘价模拟成交 + T+2 换仓」写成显式时间轴契约。
   - 确认能力分工：Alpha Model Pearson IC/TStat、Factor Return `f_k`/年化 IR（`d=1..5`）、因子收益相关 `ξ` 去重、`report_sim`/`tradable_sim`、中证500 基准超额与 Tc=0.3% 成本口径全部自研；AlphaPurify 承担辅助 RankIC/ICIR 与无约束分位多空对照 + Plotly HTML 报告。
   - 确认 `d` 日收益价格基准（close-to-close 还是 next-open-to-open）的明确定义（与 `#400` 输入价格尺度对齐）。
3. **条件触发的独立实施票（地图外正式 Spec 阶段毕业，不在地图内做产品实现）**：
   - 「fork 最小补丁 PR 落地（F1～F4）与环境 lock 工件落库」实施票（如 `#403` 拍板走 fork 补丁路线则立即有清晰白名单；若拍板零 fork，则落「外部桥接 adapter + 直调 `calc_stats_for_horizon` 或自研分层辅助脚本」）。
   - 「自研 `report_sim` / `tradable_sim` 双口径回测引擎与独立手算对拍基准」原型/实施票（复用本报告 §4.3 的纯 Python 独立模拟器与 `fractions.Fraction` 精确对拍方法作为不变量测试：权重和守恒、现金与份额守恒、不可卖强制持有漂移、次日 open 成交零未来函数、合成数据手算 0.0 误差）。
