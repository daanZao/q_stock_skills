# AlphaPurify 主引擎契约研究报告（Issue #491 / Map #488）

- 研究日期：2026-12-29（实验执行时间 2026-12-29 下午）
- AlphaPurify 固定版本：`200da84fa3442ee8a839d0394e5d07d2ce984440`（`qmain`，含补丁 `F1, F2, F3, F4, E1, E2`，`E3=false`）。下文源码行号固定链接均指向该 commit：`https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py`（简记 `FA#L…`）与 `AlphaPurifier.py` / `APr_utils.py`。
- 仓库基线：`origin/main` = `5edc030e66b7fdf4b7aa33d93e4e19d80a4cb85e`；研究分支 `research/491-ap-main-engine-contract`。
- 实验环境（全部独立隔离，未触碰主工作区、用户 AP checkout、`~/.venvs/qstock-factor-research`、仓库 `.venv`，未访问任何上游数据源，未连接 PG，未运行仓库 pytest）：
  - 机器：Apple M5（10 核 arm64，16 GiB RAM），macOS；Python `3.11.15`（uv 管理）；`polars 1.35.2`、`pyarrow 17.0.0`、`plotly 5.24.1`、`joblib 1.4.2`、`numpy 1.26.4`、`pandas 2.2.3`、`scipy 1.14.1`（与 `factor-research.lock` 完全一致，sha256 `6fe1d41ce39da254ca0f260d7acbb36a6b43f39b5a2164d959ab670306a71eba`）。
  - 临时 venv：`/tmp/venv-491`（研究复核保留）；AP 源码通过 `git archive` 解到 `/tmp/ap-src-491` 只读构建，`--no-deps` 安装（未 checkout 原仓库）。全程 `PYTHONDONTWRITEBYTECODE=1`。
  - 可复现脚本与说明：`files/research-491/`（`bridge_491.py` + `exp1`–`exp5` 共 7 个实验脚本 + `README.md` + `requirements.lock`），原始输出在 `/tmp/research491_out/`。

## 核心结论速览

1. **Path (a)（完整日网格 + 显式 `max_workers=1` 调 `fa.run()`）与 Path (b)（绕过 `run()` 直接串行调 `calc_stats_for_horizons` + `calc_stats_for_period`）产出的 19 个统计属性内容完全一致**：19/19 键齐全、列集合一致、按列名对齐后最大数值误差全部为 `0.0`（pivot 字典仅列顺序非确定）。F4、E1、F1、F2、F3 都在 `__init__` 或 `calc_stats_*` 方法内部，绕过 `run()` 依然生效；`E2` 就是 `calc_stats_for_horizons` 本身，直接调用天然生效。**首选 Path (a)**（19 个属性由 AP 自己组装，桥不维护 19 元组解包代码），**Path (b)** 用于 `freq=="1y"` 等 `run()` 月度空 concat 崩溃场景的兜底和细粒度故障隔离（已验证桥侧装配后 4 张 HTML 正常落盘）。
2. **`return_fig=True` 仍然无条件调用 `fig.show()`**（实测未拦截时每个子表触发 1 次 `BaseFigure.show`）。`create_single_fac_full_sheet` 隐式返回 `None` 且照样触发 4 次 `fig.show()`，**禁用**。在桥进程内用上下文管理器临时替换 `plotly.io.show`（plotly 5.24.1 的 `BaseFigure.show` 在调用时才 `import plotly.io as pio` 并调 `pio.show`）可 **100% 静默拦截**（实测 4 个子表拦截 4 次、0 浏览器调用、退出即恢复），随后外部 `fig.write_html()`。建议共享一份根目录 `plotly.min.js`（4.56 MB）+ 相对路径 `include_plotlyjs="../assets/plotly.min.js"`，191 因子约 **845 MB**（3 个 IC 周期约 605 MB），远小于每文件 inline 的 **~4.32 GB**，同样离线双击可用；配薄链接 `index.html` 避免一次打开 764 个标签。
3. **两套时间标签相差 1 根 bar，绝不能按同一日期标签直接 join IC 与分层收益**（手算对拍全部 `0.0`）：
   - `ics_dict[h]` 的标签 `L = D_u` 是**收益区间起点日**：配对的是原始因子 `F` 在 `D_{u-s}` 的值与收益 `P[D_{u+h}]/P[D_u]-1`（`s = fac_shift`）。
   - `returns_dict[d]` 经 F3 平移后的标签 `L = D_j` 是**单 bar 区间终点日**：该行收益对应区间 `[D_{j-1}, D_j]`（信号来自 `F` 在 `D_{j-1-s}`）。`d=1` 时，**IC 在标签 `D_u` 的行与 `returns_dict[1]` 在标签 `D_{u+1}` 的行覆盖同一经济区间 `[D_u, D_{u+1}]` 与同一信号因子 `F[D_{u-s}]`**。
   - `agg_dfs_dict[p]` **未过 F3**，只含未平移调仓日 `R_k`（`d=2` 时行数约为 `returns_dict` 一半），其 `cost_q` 对应 `returns_dict` 在 `next_base_date(R_k)` 那一行已扣除的成本（实测 `(ret_net_q - ret_q) + cost_q` 差 `6.5e-19`）；切勿 join 后再扣一次成本。
4. **网格整形铁律核心**：上市前/退市后行直接剔除（绝不补价格或跨退市前向填充）；`factor` 和 `price` **两侧**都先 `fill_nan(None)`（`±inf` 一并转 null——实测 price 为 NaN 时 `is_not_null()` 为 True 会漏过滤，产生 `ret_net_ls` NaN 与 `Ann. Return=NaN`）；上市存续期停牌缺口建议补完整网格行（`price=None, factor=None`）以让 IC 的 `shift(-h)` 严格对齐 `h` 个全局交易日（分层因 F4 先删行仍可能跨缺口取价，属 AP 原生语义，报告如实声明，不伪造停牌可成交价）；保证首个排序 symbol 前两行间隔 `td < 5d`（完整日网格下 `td=1d -> freq="20d"`）或用 `agg_freq="1mo"` / Path (b) 规避 `freq="1y"` 空 concat。**AP 没有 `freq` 构造参数**（传了直接 `TypeError`）。
5. **补丁白名单（F1–F4、E1、E2，E3=false）够用，不需要为此改 pin 或加补丁**。剩余 5 个未补丁边界（默认 `max_workers=-1` loky 慢且吃内存、`freq=="1y"` 下 `run()` 空 concat、硬编码 `fig.show()`、price NaN 未过滤、恒常/全 NaN 截面导致 IC 为空触发 `TypeError`）全部可由桥侧参数、整形、进程内 monkeypatch 和预检/`try/except` 兜住。
6. **实测性能（400×1000 = 40 万行，`horizons=(1,2,3,4,5,10)`，`rebalance_periods=(2,5)`）**：`max_workers=1` 计算仅 **0.85–0.94s/因子**，4 HTML 落盘 **0.38–0.66s/因子**，单进程峰值 RSS **~1.06 GiB**；而默认 `max_workers=-1` 要 **3.40s**、11 进程总峰值 RSS **3.20 GiB**。191 因子在 32–50 因子分块的独立 worker 子进程内串行复用（内部 `max_workers=1`），总墙钟预算 **5–8 分钟**（净计算+HTML 实测外推 ~4–4.5 分钟），总内存稳定在 ~1–1.5 GiB/进程；不建议 191 个冷子进程（光 import 就多花 ~5 分钟）。

**Map gist（≤60 字）**：`AP200da84契约已验：白名单够用，完整网格open+shift1串行出4表，共享plotly离线落盘`

---

## 1. 调用路径契约：`run()` vs 显式串行，绕过 `run()` 后补丁是否仍生效

### 1.1 三条调用路径实际产出

`FactorAnalyzer.__init__(base_df, trade_date_col, symbol_col, price_col, factor_name, research_cfg=None, analysis_cfg=None)`（[`FA#L166-L230`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L166-L230)）接受 polars 或 pandas DataFrame 与 dict/dataclass 配置。`base_df` 在 `__init__` 内 cast `trade_date` 为 `pl.Datetime` 并按 `[symbol_col, trade_date_col]` 排序后存入 `self.base_df`；若 `fac_shift` 非 0/非 None，只把 `self.base_df` 的 `factor_name` 列 `shift(fac_shift).over(symbol_col)` 覆盖。

| 路径 | 调用方式 | 返回与产物形态 | 是否写磁盘 Arrow | 落点 |
|---|---|---|---|---|
| Path (a1) | `fa.run()` | **返回 `None`**；内部调用 `self.run_stats_parallel()` 并把返回的 19 元组按固定顺序赋给实例属性 | `run_stats_parallel` 在 `tempfile.TemporaryDirectory()` 内写 `base_df.arrow`（Arrow IPC file 格式），函数返回即自动删除 | 全部 19 个产物只存于 `fa` 实例内存属性（polars 已 `.to_pandas()`） |
| Path (a2) | `tup = fa.run_stats_parallel()` | 返回 **19 元组**（与 `run()` 赋值的顺序完全一致），不自动设置 `fa` 属性 | 同上，临时目录自动清理 | 内存 tuple（由调用方决定如何消费） |
| Path (b1) | `fa.calc_stats_for_horizons(horizons=[...])`（E2） | 返回 `{h: 7-tuple}` 字典（内存）；每个 `h` 独立调用 `calc_stats_for_horizon` | 自己在临时目录写一份 `base_df.arrow` 供内部 `_load_worker_df` 读取，返回即删除 | 内存 dict |
| Path (b2) | 直接 `fa.calc_stats_for_horizon((h, arrow_path))` | 返回 **7 元组**（纯内存对象） | **自身不写 Arrow，但必须由调用方传入已存在的 Arrow IPC file 路径**（字符串） | 内存 tuple |
| Path (b3) | 直接 `fa.calc_stats_for_period((p, arrow_path))` | 返回 **14 元组**（纯内存对象） | 同上，必须传磁盘 Arrow IPC file 路径 | 内存 tuple |

关键实现事实（均已读源码 + 运行验证）：
- 工作进程读 Arrow 的 `_load_worker_df(path)`（[`FA#L37-L40`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L37-L40)）带 `@lru_cache(maxsize=1)`，通过 `pa.memory_map(path, "r")` 读 **Arrow IPC file（`pa.RecordBatchFileWriter`）** 格式（不是 `pa.ipc.new_stream` 的 stream 格式，也不是 Polars parquet）。Path (a) 写临时文件的方式见 [`FA#L2054-L2062`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L2054-L2062)，桥侧写 Arrow 可用 `bridge_491.py` 的 `write_base_df_arrow`（已验证 0.0 差异）。
- **绝不能把 polars DataFrame 作为第二个 tuple 元素传给 `calc_stats_for_period` / `calc_stats_for_horizon`**：它们签名是 `self, args` 解包 `(period_or_h, path)`，内部调 `_load_worker_df(path)`。给 `calc_stats_for_period` 传 `fa.base_df` 的 Arrow 文件即可，F4、分箱、`price_fut`、调仓权重全部在方法内部自己算——**不需要桥预先构造 `price_fut` 或 `quantile` 列**。
- `calc_stats_for_horizons(horizons=None)`：None 时用 `self.return_horizons`，int 转单元素列表，空列表返回 `{}`；内部顺序调用 `self.calc_stats_for_horizon((h, path))`（不走 joblib/loky，进程内循环，E2 补丁本体，[`FA#L2016-L2047`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L2016-L2047)）。
- `run_stats_parallel`（[`FA#L2049-L2149`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L2049-L2149)）用 joblib `Parallel(n_jobs=max_workers, backend="loky", mmap_mode="r")` 把 `("ret", (p, path))` 和 `("ic", (h, path))` 放进同一个任务列表调度（`max_workers=-1` 时取 `min(total_tasks, cpu_count-1)`），然后在主进程把 14/7 元组转成 pandas 汇总表、月度 pivot `.T`、`pl.concat` 月度表。`run()`（[`FA#L2151-L2173`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L2151-L2173)）**只**解包这 19 元组，没有额外预处理。

### 1.2 19 个实例属性/字典的精确内容

19 个属性顺序与 `STAT_ATTR_NAMES` 一致（`bridge_491.py` 顶部常量）：

| 属性名 | 类型与键 | 核心列 / 说明（bins=5 实测） |
|---|---|---|
| `returns_dict` | `dict[key, pd.DataFrame]`，`key` 为 `rebalance_periods` 元素（int 如 `2,5` 或 str 如 `'W'`） | 37 列：`trade_date`（F3 平移后的终点标签），`ret_1..5`（毛收益）、`ret_s_1..5`（负毛收益序列保留）、`ret_net_1..5`（扣成本多头）、`ret_net_s_1..5`（扣成本空头），`cum_ret_5`、`cum_ret_s_1`（仅顶箱和底箱毛累计），全部 `cum_ret_net_q`、`cum_ret_net_s_q`，`ret_ls`、`ret_net_ls`、`cum_ret_ls`、`cum_ret_net_ls`。**无 cost / turnover 列** |
| `indus_returns_dict` | `dict[p, pd.DataFrame]`，`group_by=None` 时键仍保留，值为 0 列空 pandas DF（如 `{2: Empty DataFrame(Columns: [], Index: [])}`） | 启用 `group_by` 后列 `industry, ret_net_s_qb_mean, ret_net_qt_mean, ret_net_ls_i_mean`（有严重口径缺陷，见 §5.1） |
| `ls_turnovers_dict` | `dict[p, float]` | `avg_turnover_ls = mean(df_agg['turnover_ls'].drop_nans())`，即调仓日双边换手的均值，非年化 |
| `ics_dict` | `dict[h, pd.DataFrame]`，`h` 为 int horizon | `rank_ic=True`：`trade_date, rank_ic, rank_ic_rolling, rank_ic_cum, autocorr`；`rank_ic=False`：`trade_date, ic, ic_rolling, ic_cum, autocorr`。**行按日期升序但非连续日期**（被 `.drop_nans()` 压缩过） |
| `ls_stats_panel` | `pd.DataFrame` | 列 `period, Ann. Return, Ann. Std, Ann. Sharpe, Ann. Sortino, Ann. Calmar, Mean Turnover, Max Drawdown, WinRate, P/L, PnL` |
| `l_stats_panel` | `pd.DataFrame` | 同上（基于 `ret_net_bins` / `cum_ret_net_bins`） |
| `s_stats_panel` | `pd.DataFrame` | **换手列名是 `"Ann. Turnover"`**（值为 `mean(turnover_1)`，其实没年化），其余列名同上（基于 `ret_net_s_1` / `cum_ret_net_s_1`） |
| `ic_stats_panel` | `pd.DataFrame` | `period, Mean Rank IC, Std, Skewness, Kurtosis, t-stat, p-Value, IR`（Pearson 时 `Mean IC`） |
| `ls_monthly_panel`, `l_monthly_panel`, `s_monthly_panel`, `ic_monthly_panel` | `pd.DataFrame`（或空 DF） | 行是 `period`，列是 `agg_date`（`freq="20d"` 时为 `"YYYY-MM"` 字符串；`agg_freq="1mo"` 时为 Timestamp）。`ic_monthly_panel` 值是 `monthly_ic_sum`（**月度 IC 求和**，非月均值/复利） |
| `mean_returns_dict` | `dict[p, float]` | `ret_net_ls` 的均值（**多空**，不是每箱均值字典） |
| `mean_ics_dict` | `dict[h, float]` | 标量均值 IC |
| `mean_ic_autocorrs_dict` | `dict[h, float]` | 标量自相关均值（`ic_stats_panel` 里没有 autocorr 列，单独在这里） |
| `ic_indus_contribs_dict` | `dict[h, pd.DataFrame]` | `group_by=None` 时键仍保留、值为 0 列空 pandas DF；启用后列 `industry, contrib`，按 `contrib` 降序，每行业一行 |
| `agg_dfs_dict` | `dict[p, pd.DataFrame]` | 未过 F3，只含调仓日 `trade_date`（非调仓日无行），固定 25 列：`trade_date`、`buy_1..5`、`sell_1..5`、`turnover_1..5`、`cost_1..5`（列顺序随 pivot 非确定）、`turnover_ls, cost_ls, buy_ls, sell_ls` |
| `heatmap_calendar_dfs_dict` | `dict[p, polars.DataFrame]` | 注意元素是 **polars** DF（长端超额 `ret_net_qb - ret_net_ls` 的 年×月 日历热力图） |
| `heatmap_calendar_s_dfs_dict` | `dict[p, polars.DataFrame]` | **polars** DF（短端超额 `ret_net_s_1 - ret_net_ls` 热力图） |

注：`calc_stats_for_period` 14 元组下标对应（[`FA#L1327`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L1327)）：
`0:period, 1:stats_ls(dict), 2:ls(pl.DF), 3:mean_ret(float), 4:monthly_ls(pl.DF), 5:monthly_l(pl.DF), 6:stats_l(dict), 7:monthly_s(pl.DF), 8:stats_s(dict), 9:df_indus(pl.DF), 10:avg_turnover_ls(float), 11:df_agg(pl.DF), 12:heatmap_l(polars), 13:heatmap_s(polars)`。
直接调用返回的 `ls`（`returns_dict` 来源）37 列中**没有** `price_fut, quantile, w, fut_ret_1`——因为这些中间列只服务于计算，在返回前已被 pivot/drop（实测 `t2` 列与 `returns_dict[p]` 完全一致，37 列）。这属于正常设计，**不代表直接调用缺少输入中间列**；输入只需要 `self.base_df` 与 Arrow 文件。

`calc_stats_for_horizon` 7 元组下标（[`FA#L1499`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L1499)）：
`0:period(int), 1:df(pl.DF), 2:mean_ic(float), 3:ic_panal(dict), 4:mean_ic_autocorr(float), 5:monthly_ic_cum(pl.DF 或 pl.Datetime 类型对象), 6:industry_contrib(pl.DF)`。

### 1.3 补丁作用位置与绕过 `run()` 是否生效（逐一实测）

| 补丁 | 位置（源码） | 绕过 `run()` 直接调 `calc_stats_*` 是否生效 | 本研究验证证据 |
|---|---|---|---|
| **F1** 费率标量化 + `tax_rate_direction` 白名单 | `__init__` [`FA#L192-L202`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L192-L202)（`_one = lambda v: v[0] if isinstance(v, (tuple,list)) else v`）；方向检查在 `calc_stats_for_period` 内 | **生效**（只要用同一个 `fa` 实例） | tuple `(0.012,)` 等解包为标量，`"sell"` 字符串保持 `str`；等价标量配置 Sharpe 完全一致；非法 `"nonsense"` 在 `calc_stats_for_period` 内抛 `ValueError: tax_rate_direction can be set to 'buy', 'sell', or 'both', got nonsense` |
| **F2** `ann_ret` 非正净值保护 + `P/L` 无亏损保护 | `calc_stats_for_period` [`FA#L1083-L1085`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L1083-L1085)（及 l/s 对应块） | **生效** | 直接调用时 `s_stats["Ann. Return"]` 为 float `NaN`（无复数），无亏损日时 `P/L` 为 `NaN` 不抛错 |
| **F3** `trade_date` 平移到下一全局交易日并丢尾行 | `calc_stats_for_period` 末尾 [`FA#L1064-L1070`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L1064-L1070) | **生效**（`returns_dict` 标签已是平移后日期；`df_agg` 不受影响仍是未平移日期） | 干净 5 股面板手算标签序列 100% 精确匹配（`f3_labels_exact_match=True`），末日标签为 `base_df` 最后日期，无 NaT |
| **F4** 分层前滤掉因子 null 与 NaN | `calc_stats_for_period` 开头 [`FA#L537-L540`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L537-L540)（`.filter(factor.is_not_null() & ~factor.is_nan())`） | **生效**，就在 `calc_stats_for_period` 方法内部，不在 `run()` | 对照实验去掉 F4 过滤时 polars `rank("average")` 把 NaN 排到 4.0（高于有限值 1,2,3），会进顶箱；AP 实测 `ret_1/ret_5/ret_ls/ret_net_ls` 与手算 `max_abs_diff=0.0` |
| **E1** IC 的 `fill_nan(None)` 与成对剔除 | `calc_stats_for_horizon` 开头 [`FA#L1331-L1335`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L1331-L1335)（保留行网格 `factor.fill_nan(None)`）与分组 `pl.corr` 后 `.drop_nans()` | **生效**，在 `calc_stats_for_horizon` 内部 | 2 股 NaN + 2 股 null 日：AP Spearman `0.9398290598290598` == 手算 26 对有效样本 Spearman（diff `0.0`）；全日全 null 日期不出现在 `ics_dict`（0 行）；`ics_dict` 实测 `null_count==0` 且 `is_nan==0` |
| **E2** `calc_stats_for_horizons` 公开批量串行入口 | [`FA#L2016-L2047`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L2016-L2047) | **它就是被绕过后直接调用的对象**，天然生效 | 返回 `{h: 7tuple}` 与逐个调 `calc_stats_for_horizon` 完全一致（diff `0.0`）；即使 `rebalance_periods=()` 也不受影响 |

**额外关键细节：E1 里 polars `pl.corr` 与 `.drop_nans()` 的真实行为**（`exp1` 专项验证）：polars 1.35.2 的 `pl.corr(a, b)` 在「全 null / 仅 1 对有效值 / 任一列截面常数（方差 0）」时返回 **float `NaN`**（不是 null），随后 `.drop_nans()` 把这些日期整行删除。因此：
- 截面只有 1 只有效股票、或当天因子是常数、或当天所有股票未来价格为 null 的日期，会被**静默丢掉**（不是保留 NaN 行）；
- `rank_ic_rolling`（默认窗口 `horizon_rolling_period=20`，polars `rolling_mean` 默认 `min_samples=window_size`，前 19 行为 null）和 `rank_ic_cum`（`cum_sum`）是在**压缩后的 IC 日期序列**上计算的：如果中间因为某天常数因子丢了 1 天，窗口跨越的实际交易日数会多于 20 天，且 last `h` 天的 `price_fut` 全 null 已先行消失（最后标签为 `D_{T-1-h}`，前提是末日截面有方差且 ≥2 对）。

### 1.4 最小安全调用代码骨架

**推荐主路径（Path a：完整日网格 + `max_workers=1` 跑 `run()`）**：

```python
import contextlib
from pathlib import Path
import plotly.io as pio
import polars as pl
from alphapurify.FactorAnalyzer import FactorAnalyzer

@contextlib.contextmanager
def block_plotly_show():
    state = {"calls": 0}
    orig = pio.show
    pio.show = lambda *a, **kw: state.__setitem__("calls", state["calls"] + 1)
    try:
        yield state
    finally:
        pio.show = orig

def run_one_factor(panel: pl.DataFrame, factor_col: str, out_dir: str,
                   price_col="open", fac_shift=1, horizons=(1, 2, 3, 4, 5, 10),
                   periods=(2, 5), rank_ic=True, group_by=None):
    # 0) 桥侧预整形（必须）：列齐全、无重复键、factor 与 price 都 NaN->null、±inf->null
    df = (
        panel.select("symbol", "trade_date", price_col, factor_col)
        .with_columns([
            pl.col("trade_date").cast(pl.Datetime),
            pl.when(pl.col(factor_col).is_finite()).then(pl.col(factor_col)).otherwise(None).alias(factor_col),
            pl.when(pl.col(price_col).is_finite() & (pl.col(price_col) != 0))
            .then(pl.col(price_col)).otherwise(None).alias(price_col),
        ])
        .sort(["symbol", "trade_date"])
    )
    fa = FactorAnalyzer(
        base_df=df, trade_date_col="trade_date", symbol_col="symbol",
        price_col=price_col, factor_name=factor_col,
        research_cfg={
            "rebalance_periods": periods, "return_horizons": horizons,
            "bins": 5, "fac_shift": fac_shift, "base_rate": 0.0,
            "fee_rate": 0.0003, "slippage_rate": 0.001, "tax_rate": 0.0,
            "tax_rate_direction": "sell", "overnight": "on",
        },
        analysis_cfg={
            "rank_ic": rank_ic, "agg_freq": None, "group_by": group_by,
            "max_workers": 1,   # 必须显式给 1！默认 -1 会起 loky 子进程
        },
    )
    fa.run()  # 只设 19 个实例属性，不弹窗、不写 HTML；内部临时 Arrow 自动清理

    # 4 个子 sheet 落盘（进程内 100% 拦截 fig.show）
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    sheets = [
        ("ic", fa.create_single_fac_ic_sheet),
        ("long_short", fa.create_long_short_return_sheet),
        ("long", fa.create_long_return_sheet),
        ("short", fa.create_short_return_sheet),
    ]
    with block_plotly_show() as st:
        for name, fn in sheets:
            fig = fn(staticPlot=False, return_fig=True)  # fig.show() 已被拦截
            fig.write_html(str(out / f"{name}.html"),
                           include_plotlyjs="../assets/plotly.min.js", full_html=True)
    assert st["calls"] == 4, f"expected 4 blocked shows, got {st['calls']}"
    return fa  # 19 个统计属性挂在 fa 上，可直接序列化需要的表
```

**备选路径（Path b：显式串行，绕过 `run()` 与 `run_stats_parallel`）**：完整可运行实现见 `files/research-491/bridge_491.py` 的 `assemble_stats_dict_from_serial(fa, periods, horizons)`（与 `run()` 的 19 属性逐项 diff `0.0`），核心循环骨架如下（重点是 **Arrow IPC file 路径参数 + 复用同一临时文件后清 `_load_worker_df` 缓存**）：

```python
import tempfile
from pathlib import Path
import polars as pl, pandas as pd, pyarrow as pa
from alphapurify.FactorAnalyzer import _load_worker_df  # 内部函数，仅用于清 path 缓存

def assemble_serial(fa, periods=(2, 5), horizons=(1, 2, 3, 4, 5, 10)):
    horizons_res = fa.calc_stats_for_horizons(horizons=list(horizons)) if horizons else {}
    results = []
    with tempfile.TemporaryDirectory(prefix="ap491_") as tmp:
        ap = str(Path(tmp) / "base_df.arrow")
        tbl = fa.base_df.with_columns(pl.col(fa.trade_date_col).cast(pl.Datetime)).to_arrow()
        with pa.OSFile(ap, "wb") as sink:
            w = pa.RecordBatchFileWriter(sink, tbl.schema)
            w.write_table(tbl)
            w.close()
        for p in periods:
            results.append(fa.calc_stats_for_period((p, ap)))
    _load_worker_df.cache_clear()  # 若跨因子复用同一 Arrow 路径，必须先清，否则会读到旧因子数据
    # 然后按 bridge_491.py 的组装逻辑拼成 19 个属性并 setattr(fa, k, v)，即可复用全部 4 个 HTML 方法
```

实测 Path (b) 在 `td=7 days -> freq="1y"`（导致 `run()` 崩 `cannot concat empty list` 的输入）上**完整跑通并生成全部 4 张 HTML**（月度面板处为空表，AP HTML 方法内部 `try/except` 自动降级标注 `"No monthly panel available"`）。

---

## 2. HTML 四个子 sheet 与 `fig.show()` 拦截、落盘体积

### 2.1 方法与返回行为

四个方法签名完全相同：`(self, staticPlot: bool=False, return_fig: bool=False)`，位置分别为：
- `create_long_return_sheet`：[`FA#L2175`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L2175)（`fig.show` 在 `:2583` 和 `:2590`）
- `create_long_short_return_sheet`：[`FA#L2594`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L2594)（`:2922`、`:2929`）
- `create_single_fac_ic_sheet`：[`FA#L2933`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L2933)（`:3357`、`:3364`）
- `create_short_return_sheet`：[`FA#L3368`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L3368)（`:3770`、`:3777`）

源码在每个方法末尾都是先 `fig.show(...)`（区分 `staticPlot` 分支传不同 config），**然后** `if return_fig: return fig`。因此：
- `return_fig=True` 返回 `plotly.graph_objects.Figure`，但**之前已经调了 `fig.show`**。实测只包装 `plotly.basedatatypes.BaseFigure.show` 计数而不改行为：单次调用计数 = 1，返回类型为 `Figure`。
- `create_single_fac_full_sheet`（[`FA#L3781-L3786`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L3781-L3786)）依次调用这 4 个方法并**没有 `return`**（隐式 `None`），4 张 figure 被直接丢弃，同时触发 **4 次 `fig.show()`**（实测拦截器收到 4 次，返回 `NoneType`）。**禁用即可，不需修**。
- 另外 `trace()` 方法内部也有两处 `fig.show`（`FA#L4173, #L4180`），且 #399 已记录其缺陷——本研究不使用、不建议使用。

### 2.2 如何 100% 静默拦截 `fig.show()`

在 plotly 5.24.1 中，`BaseFigure.show`（`site-packages/plotly/basedatatypes.py:3376-3410`）的实现是函数体内执行：
```python
import plotly.io as pio
return pio.show(self, *args, **kwargs)
```
因为它在**调用时**从 `plotly.io` 模块对象取 `show` 属性，所以在调用前把 `plotly.io.show` 临时替换为无操作函数，即可拦截该进程内所有 `Figure.show()`，且不影响 `fig.write_html()`（`write_html` 走 `pio.to_html`，不经过 `pio.show`）。

验证结果（`exp1`）：4 个子表在 `block_plotly_show()` 内各调一次，拦截计数恰好 = **4**，无任何浏览器弹出或 notebook 渲染，退出 `with` 块后 `pio.show` 恢复为原函数。辅助双保险：进程开头设 `plotly.io.renderers.default = "json"`（即使拦截器意外未生效，`pio.show` 也只会走无 GUI 的渲染器而不是默认的 `'browser'`；macOS 上本环境默认 renderer 确实是 `'browser'`）。这两个措施都只作用于独立 worker 子进程内部，零外部副作用，也不需要给 AP 加补丁。

### 2.3 外部 `fig.write_html()` 的大小、自包含性与 bundle 方案

实测三种 `include_plotlyjs` 模式（4 张表全量）：

| 模式 | 小面板（30×120）4 文件总字节 | 400×1000（6 IC horizons）4 文件总字节 | 离线自包含 / 可移植性 |
|---|---|---|---|
| `"inline"`（默认） | `18,635,417` B（≈18.64 MB） | `22,630,820` B（≈22.63 MB） | **100% 单文件自包含**：无 `<script src>`，内嵌完整 `plotly.min.js`（~4.56MB/文件）+ 数据，`Plotly.newPlot(` 内联，双击离线即开 |
| `"cdn"` | `400,793` B | — | 需要联网访问 CDN，**不满足离线自包含** |
| `"directory"` | 4 HTML ~0.40 MB + 同目录 `plotly.min.js` `4,558,696` B ≈ `4.96 MB` | — | 在同一个目录放 `plotly.min.js` 并用 `<script src="plotly.min.js">` 引用。若 191 个因子目录各自调一次，会复制 191 份 4.56MB（额外浪费 ~870MB）——**不要对每因子用 directory** |
| 自定义相对路径 `"../assets/plotly.min.js"`（字符串直接传） | 每文件 ~0.06–0.17 MB | 4 文件总字节 **`4,396,128` B（≈4.40 MB/因子）**（3 IC horizons 时为 `3,135,966` B ≈3.14 MB） | plotly **只**在 HTML 写 `<script src="../assets/plotly.min.js">` + 内联 `Plotly.newPlot`，**不会复制 js 文件**。桥侧手动放一份 `Path(plotly.__file__).parent / "package_data" / "plotly.min.js"` 到 bundle 根 `assets/` 即可（已实测确认） |

191 因子磁盘占用对比（`horizons=(1,2,3,4,5,10)` 6 个 IC 周期）：
- inline 每文件内嵌：191 × 22.63 MB ≈ **4.32 GB**；
- 共享 `plotly.min.js`（根目录 1 份 4.56 MB）+ 每因子 4 文件引用 `../assets/plotly.min.js`：191 × 4.40 MB + 4.56 MB ≈ **845 MB**（若 IC horizons 只取 `(1,5,10)` 则约 191 × 3.14 MB + 4.56 MB ≈ **605 MB**）。
- 经典 `<script src="../assets/plotly.min.js">` 配合内联数据不是 `fetch`/`XMLHttpRequest`，从 `file://` 打开无 CORS 限制（纯 `<script>` 加载本地相对 js），离线双击可用；若希望单文件拷走分享某一因子，则对该单因子再导出一份 `include_plotlyjs="inline"` 即可，默认批产物用共享 js 最经济。
- **HTML 阅读入口（推荐）**：不用给每因子单独建 index，直接在 bundle 根目录生成**一个薄链接总 `index.html`**，按因子分组列出每个因子的 4 个 `<a href="F0001/ic.html">` 链接（191×4=764 个纯 `<a>` 标签约 50–80 KB，零 JS、零嵌图），点哪个开哪个，避免浏览器一次打开 764 个标签卡死。若要每因子一个薄入口（~260 B），桥内写 10 行 HTML 即可（`bridge_491.py: make_index_html` 已提供最小实现）。

HTML 内容注意点：4 张表都直接读取上述实例属性（月度表包了 `try/except`，空时显示 fallback 文字；启用 `group_by` 时 4 张表都能渲染，IC 表多 2 条行业贡献 trace、long/short/long_short 表 trace 数随行业数增加）。

---

## 3. 价格与时间索引（手算对拍验证）

记号：令 `D = sorted(fa.base_df[trade_date].unique())` 为 `base_df` 的全局唯一有序交易日序列（长度 `T`），`D_u` 表示下标 `u` 的日期，`s = fac_shift`，`F` 为**未 shift 的原始因子列**，`P` 为 `price_col` 价格列，`h` 为 IC horizon，`d` 为 `rebalance_periods` 中的整数调仓间隔。

### 3.1 `fac_shift` 精确作用点与价格不变性

- 源码 [`FA#L219-L222`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L219-L222)：`if self.fac_shift:`（Python truthy，`0` 和 `None` 都是 falsy，**`fac_shift=0` 与 `fac_shift=None` 完全等价**，实测 `base_df` `.equals` 为 True）。执行 `pl.col(factor_name).shift(fac_shift).over(symbol_col)` **直接覆盖 `self.base_df` 的因子列**；`price` 列一个字节都不动（实测 `price_unchanged_in_base_df=True`）。
- `shift` 是按该 symbol **现存行位置**移动的（不是日历 shift）：第 `t` 行（`t>=s`）因子变成该行往前数第 `s` 个**现存行**的原始因子，前 `s` 行变成 null。完整网格时 `t` 行就是 `D_t`；缺行时跨缺行取更早的现存行。

### 3.2 IC 的时间索引精确公式（`ics_dict[h]`）

`calc_stats_for_horizon`（[`FA#L1329-L1424`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L1329-L1424)）：
1. 读 `base_df`（已含 `fac_shift` 后的因子），E1 把因子 `fill_nan(None)`，**保留全部行**；
2. `price` 为 0 转 null（`NaN` 不转），`price_fut = price.shift(-period).over(symbol)`（行位置 shift，0 转 null），`fut_ret = price_fut/price - 1`（`fut_ret == -1` 设为 null）；
3. `rank_ic=True` 按 `trade_date` 分组算 `pl.corr(factor, fut_ret, method="spearman")`（False 则 pearson），排序后 `.drop_nans()`。

因此，**在完整网格（每 symbol 在所需日期都有行）且记 `R^{(h)}_{i}(u) = P_i[D_{u+h}] / P_i[D_u] - 1` 时**：

```
ics_dict[h] 在标签 L = D_u 上的值  =  corr_method( { F_i(D_{u-s}) : i ∈ S_u },  { R^{(h)}_i(u) : i ∈ S_u } )
其中 S_u = 在 D_u 上 F_i(D_{u-s}) 非 null 且 R^{(h)}_i(u) 非 null 的股票集合（且需 |S_u| >= 2、截面有方差，否则该标签整行被丢弃）
```
即：**标签 `L = D_u` = 收益区间起点日 `D_u`；信号因子日期 = `D_{u-s}`；收益区间 = `[D_u, D_{u+h}]`**（`price_col="open"` 时是 `open` 到 `open`；`"close"` 时是 `close` 到 `close`）。对 `h>1` 各日期窗口 `[D_u, D_{u+h}]` 是重叠的，非滚动独立样本。

手算对拍表（`exp2`，标签 `L = 2025-04-15` = `D_u`，`h=2`，手算逐日 Spearman 对 AP `ics_dict` 全部日期对拍，**最大绝对误差全为 `0.0`**）：

| price_col | fac_shift `s` | 标签 `L` | 信号因子日期 | 收益区间（价格起点 → 终点） | hand vs AP 全序列 max_abs_diff |
|---|---|---|---|---|---|
| open | 0 | 2025-04-15 (`D_u`) | 2025-04-15 (`D_u`) | `open[2025-04-15] → open[2025-04-17]` | 0.0 |
| open | 1 | 2025-04-15 (`D_u`) | **2025-04-14 (`D_{u-1}`)** | `open[2025-04-15] → open[2025-04-17]` | 0.0 |
| close | 0 | 2025-04-15 (`D_u`) | 2025-04-15 (`D_u`) | `close[2025-04-15] → close[2025-04-17]` | 0.0 |
| close | 1 | 2025-04-15 (`D_u`) | 2025-04-14 (`D_{u-1}`) | `close[2025-04-15] → close[2025-04-17]` | 0.0 |

干净 26 日面板边界实测：
- `open, shift=1, h=5`：`ics_dict[5]` 共 20 行，首个标签 `2025-04-02`（`D_1`），最后标签 **`2025-04-29`（`D_{20}` = `D_{T-1-h}`，T=26）**。
- `open, shift=0, h=5`：21 行，首标签 `2025-04-01`（`D_0`），最后标签同为 `2025-04-29`。
- 若桥需要对齐到「信号日」：信号日 `sig(L) = D_{u-s}`，即现有 `ap_bridge.py` 已在用的 `grid[idx(L) - fac_shift]`（本研究独立证实该映射公式正确）。

### 3.3 分层收益的精确公式、`returns_dict` 标签（F3）与 `agg_dfs_dict` 差异

`calc_stats_for_period`（[`FA#L535-L1327`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L535-L1327)）的执行顺序非常关键，**顺序本身就是语义**：
1. **F4 先删行**：`.filter(factor.is_not_null() & ~factor.is_nan())`（`:537-539`）。
2. **分箱在 F4 之后立刻算**（`:544-556`）：按日期 `rank("average")`，`n_stocks = pl.len().over(trade_date)`（注意 `n_stocks` 是**当天通过 F4 的总股票数**，不是 `rank` 的最大值），按 `[trade_date, rank]` 排序后 `pos_index = arange(0, len).over(trade_date)`，`quantile = min(floor(pos_index * bins / n_stocks) + 1, bins)`。注意并列处理：虽然用 `rank("average")` 算 rank，但 `pos_index` 按行序递增，所以并列值在 `pos_index` 下**按原始行序破并列分到相邻箱**（不是整组同箱）。
3. **然后才处理价格与 `price_fut`**（`:564-571`）：`price==0 -> None`；**`price_fut = price.shift(-1).over(symbol)` 是在 F4 删完行之后的 DataFrame 上做的**；再 `.filter(price_fut.is_not_null())`（注意只过滤 null，不过滤 NaN；`price` 本身为 null 的行并不直接 filter，而是 `fut_ret_1` 为 null）。
4. `fut_ret_1 = price_fut/price - 1`（`== -1` 设 null）；`all_dates = df[trade_date].unique().sort()`（**来自上述过滤后的 `df`，不是 `self.base_df` 的日期全集**！）。
5. 分组 `g`：整数 `d` 时 `global_date_id` 为日期在 `all_dates` 中的 0-based 序号，`g = global_date_id // d`，`rebalance_dates = all_dates[::d]`（`:577-585`）；字符串 `"W"/"M"/"Q"` 时调 `_rebalance_date`（`"W"` 按 `%Y-%W` 每周最大交易日调仓）并以 `rebalance_flag.cum_sum()-1` 给 `g` 编号。
6. 持仓锁定与权重：把 `rebalance_df`（调仓日行的 `[symbol, g, quantile]`）inner join 到 `[symbol, g]` 上，每只股票在一个 epoch `g` 内的分箱固定为**该 epoch 调仓日的分箱 `_q`**；调仓日当天没有行的股票**整个 epoch 都不进组合**（inner join 直接滤掉其 holdings）。与 epoch 内全部日期做笛卡尔积 `full` 后 left join 行情/收益，`w` 和 `fut_ret_1` 均 `.fill_null(0.0)`（**缺行/价格缺失日的收益按 0.0 记账，权重不前移给其他股票**）；调仓日目标权重 `1/n_q`，非调仓日 `w0` 前向填充并乘前一日 `cum_ret` 滞后做自然漂移，再按当天 `[trade_date, quantile]` 归一化为 `w`（所以当天某分箱内留存股票权重和仍为 1，只要该箱还有人）。
7. 成本与收益：
   - `fee_buy = fee_rate + slippage_rate (+ tax_rate 若 direction in ("buy","both"))`；`fee_sell = fee_rate + slippage_rate + tax_rate`（`"sell"` 方向下 buy 不收税）。`tax_rate_direction` 非三者之一抛 `ValueError`。
   - 初始建仓 `(min_dt, g==0)`：`buy=w, sell=0, turnover=buy, cost=buy*fee_buy`（**第一天收益里就扣了首次建仓买入成本**）。
   - 调仓配对（epoch `k-1` 末持仓权重 vs epoch `k` 初目标权重，按 `[trade_date, quantile]` 配对到 epoch `k` 的第一天 `R_k`）：`buy = max(w_next - w_prev, 0)`、`sell = max(w_prev - w_next, 0)`，`turnover = buy + sell`（双边和），`cost = buy*fee_buy + sell*fee_sell`。`df_new` 把每个 epoch 最后一行复制一份改标签为下一 epoch 首日、收益置 null，专门用于衔接调仓日配对，聚合时按 `g` 求和不重复计收益。
   - 汇总（按 `[trade_date, quantile]` 跨 `g` 求和再 pivot）：`ret_net_q = ret_q - cost_q`；`ret_net_s_q = ret_s_q - cost_q = -ret_q - cost_q`；多空 **`ret_ls = (ret_bins - ret_1) / 2`**（**除以 2 的半价差**，不是全额多空差！）；`ret_net_ls = ret_ls - (cost_1 + cost_bins)/2`；累计列只算 `cum_ret_bins`、`cum_ret_s_1` 与全部 net 列的 `cum_ret_net_*`；最后 drop 所有 `^cost.*$` 和 `^turnover.*$` 列。
8. **F3 标签映射**（`:1064-1070`）：只对 `df_result` 的 `trade_date` 执行 `replace_strict(_next_map, default=None).filter(is_not_null())`，其中 `_pd_dates` 是 `self.base_df` 的**全部唯一有序日期**（不是 `all_dates`！），`next_map[D_{j-1}] = D_j`。所以 pre-F3 行 `D_{j-1}`（收益区间 `[P[D_{j-1}], P[D_j]]`）被改名为 **`D_j`**，最后落在 `D_{T-1}` 的 pre-F3 行因 `next_map` 无值被丢弃。若 `df_result` 高度为 0，代码在 `:1071` 执行裸 `raise`（**会抛 `RuntimeError: No active exception to reraise`**，因为不在 `except` 块内——空样本护栏不友好，桥侧需避免传入空面板）。
9. 统计指标在 F3 之后算（`:1071-1108` 等）：`n_periods = 行数`，`self.days = (base_df最后日期 - base_df最早日期).days`（**日历天数整数**），`days_per_period = self.days / n_periods`，`annual_factor = 365.25 / days_per_period`，`vol = std(ret_net, ddof=1) * sqrt(annual_factor)`（NaN 时退化 ddof=0）；`ann_ret = cum_nv[-1]**(365.25/self.days) - 1`（仅当 `cum_nv[-1] > 0 and self.days > 0`，否则 `np.nan`）；`excess_ret = ann_ret - base_rate`；`Sharpe = excess_ret/vol`；`Sortino` 分母是**仅负收益子样本的 std(ddof=1)** 年化（不是标准半方差）；`Max Drawdown` 在 `cum_nv` 上算（**未 prepend 初始净值 1.0**，若第一天就跌，回撤是从已亏净值起算）；`P/L = mean(ret_net) / mean(ret_net < 0 子集)`（注意分子是**全体均值**而非平均盈利）；`WinRate = mean(ret_net > 0)`；`PnL = cum_nv[-1]-1`。`base_rate` 只进 Sharpe/Sortino/Calmar 的超额分子，不改变 `ret_net_*` 序列。

**手算对拍表**（5 股 × 26 交易日干净面板，独立纯 Python 按上述规则逐股逐日复算 `quantile`、调仓 `w` 漂移、首日与调仓成本、F3 标签，对比 AP `calc_stats_for_period`）：

| price_col | shift `s` | d | `all_dates` 范围（个数） | `returns_dict` 行数 | `agg_dfs` 行数 | `returns_dict` 首→末标签 | 6 个收益列 max_abs_diff | 标签匹配 |
|---|---|---|---|---|---|---|---|---|
| open | 1 | 1 | `2025-04-02..2025-05-05`（24） | 24 | 24 | `2025-04-03 → 2025-05-06` | 全部 `0.0` | 100% |
| open | 1 | 2 | 同上（24） | 24 | **12** | `2025-04-03 → 2025-05-06` | 全部 `0.0` | 100% |
| open | 0 | 1 | `2025-04-01..2025-05-05`（25） | 25 | 25 | `2025-04-02 → 2025-05-06` | 全部 `0.0` | 100% |
| open | 0 | 2 | 同上（25） | 25 | **13** | `2025-04-02 → 2025-05-06` | 全部 `0.0` | 100% |

（对拍列含 `ret_1, ret_5, ret_ls, ret_net_ls, ret_net_1, ret_net_s_1`，全 0.0。）

**`returns_dict` 是「日频行」，不是「调仓频率行」**：`d=2` 或 `d=5` 时 `returns_dict` 每天都有 1 行（每个 1-bar 区间的持仓组合收益），`ret_ls` 也是单 bar 收益；`period` 字段只是区分调仓间隔策略的参数标签。

**最后一天标签与天数差**：
- 干净网格 `shift=1` 时，`returns_dict[d]` 最后标签 = **`D_{T-1}`（`base_df` 最后一个交易日，实测 `2025-05-06`）**，倒数第二行 pre-F3 区间起点是 `D_{T-2}`（`2025-05-05`）——F3 并未丢末日标签，而是把 `D_{T-2}→D_{T-1}` 这一天的区间收益放到了终点 `D_{T-1}`（被丢的 pre-F3 末日是 `all_dates` 中本来就没有 `price_fut` 的最后一行 `D_{T-1}`）。
- 与 IC 的最后标签差：IC 最后标签是 `D_{T-1-h}`（h=5 时为 `2025-04-29`），比 `returns_dict` 的最后标签（`D_{T-1}`）**早 h 个交易日**（5 根 bar），因为 h 日 IC 的最后一段收益必须落在数据末尾。

**IC 与分层收益、成本表的三套标签精确对齐公式（核心交付）**：
- 对 `d=1` 的 `returns_dict`：标签 `L` 对应经济区间 `[prev_base_date(L), L]`；对一般 `d`，`returns_dict` 中每一行标签 `L` 都是单 bar 区间 `[prev_base_date(L), L]` 的组合收益。
- `ics_dict[h]` 标签 `L` 对应区间 `[L, base_dates[idx(L)+h]]`（起点标签）。
- 因此**同一信号 `F[D_{u-s}]` 在同一区间 `[D_u, D_{u+1}]` 上**：IC 行标签是 `D_u`，分层行标签是 `D_{u+1}`。两者若按同一 `trade_date` inner join，会把「信号 t 决定、在 t+1 结束的收益」与「信号 t 决定、从 t+1 开始的收益」错位 1 根 bar！
- 桥内纯标签映射方案（不重算收益/IC）：
  - 统一到**区间起点轴**（推荐，与 IC 标签天然一致）：`returns_dict` 新增键/重设标签为 `start_date = prev_map[trade_date]`（`prev_map` 来自 `base_df` 全局日期轴的 `D_{j-1} -> D_j` 的逆映射；对 `d=1` 精确等于 IC 的区间起点标签）。
  - `agg_dfs_dict[p]` 的 `trade_date`（调仓日 `R_k`）映射到**同区间终点标签** `end_date = next_map[R_k]` 后，与未改标签的 `returns_dict[p]` 在**调仓次日行**对上（已实测 `ret_net_q - ret_q` 等于 `-agg.cost_q(R_k)`，误差 `6.5e-19`；其余非调仓日 `returns_dict` 的成本为 0，`agg_dfs_dict` 中无行）。若要用 `agg_dfs` 检查换手率或毛净差，**按 `next_map` 平移 `agg_dfs` 标签后再关联，且绝不把 `cost` 从 `ret_net_*` 再减一次**。

### 3.4 价格复权、open/close/vwap 选择

- **乘性缩放不变性**：收益 `P[t+d]/P[t]-1` 对价格整体乘任意正常数 `c` 数学严格不变；实测全价格乘 `c=37.5` 后 h=5 收益与未乘时的最大差为 **`2.22e-16`**（纯浮点舍入）。
- **除权除息日必须用前复权（qfq）**：构造除息跳空样本，同日 raw `open` 收益为 **`-0.499`**（账面暴跌 49.9%），而 `foreAdjustFactor` 调整后的 qfq `open` 收益为 **`+0.002`**，与真实经济收益 `+0.002` 一致。因 q_stock qfq 采用段乘数 `foreAdjustFactor`（ADR 0021），同一段内分子分母乘同一因子抵消，跨段自动按复权因子调整，故 `qfq_open[t+1]/qfq_open[t]-1` 无需任何桥侧重算就是正确的日收益。IC 与分层收益统一用 `qfq` 的价格列即可。
- **`price_col` 是单列**：AP 只接受一个 `price_col` 列名，IC 和分层都从这一列计算 `P[t+h]/P[t]-1`（分层固定 `h=1` 逐日滚动复利），没有「信号价用 close、成交价用 open」的双列参数。
  - `open` + `fac_shift=1`（推荐用于开盘成交口径）：在 `t` 收盘形成信号，用 `open` 配 `shift=1` 后 IC 标签 `L=t+1` 配对 `F[t]` 与 `open[t+1]→open[t+1+h]`，分层对应区间收益落在标签 `t+2`（对 h=1）——无同日收盘价前视。这也是 #399 和现有 `ap_bridge.py` preflight 强制 `open` 必须配非零 `fac_shift` 的原因（`open + fac_shift=0` 会用当天收盘后才知道的因子配当天开盘已发生的价格，逻辑错配）。
  - `close` + `fac_shift=0`：用 `t` 收盘因子配 `close[t]→close[t+h]`，标签 `t` 即信号日，IC 与分层区间起点自然对齐（分层标签仍为终点 `t+1`），同样无前视。
  - `vwap` 作为 `price_col`：实测**直接可用**（只要 `base_df` 里有 `vwap` 列即可，正常出 IC，样本 `mean_ic=-0.004`），无需补丁。前提是桥侧传入的 `vwap` 也经过同一前复权因子调整且单位一致（避免 `vwap` 用 raw 而 `open/close` 用 qfq 的口径混用）。若 `fac_shift=0` 配 `vwap` 需自行确认信号是否在同日 `vwap` 之前可知（对收盘后计算的因子，`vwap` 配 `fac_shift=0` 同样有前视，建议 `vwap` 也配 `fac_shift=1` 或信号次日 `vwap` 起算——`fac_shift=1` 时 IC 区间为 `vwap[t+1]→vwap[t+1+h]`）。
  - `overnight`：保持默认 `"on"`。`overnight="off"` 是分钟级日内过滤器（按 `trade_date + period*self.td` 是否超过当天最大时间戳过滤），在日线数据上实测直接触发 `TypeError: unsupported operand type(s) for /: 'NoneType' and 'float'`（过滤后 IC 全空撞上 §8 的 `:1424` bug）；`"only"` 也会非预期截断样本。

---

## 4. 完整网格 vs 不完整网格与面板整形铁律

### 4.1 不完整行（缺股票日期行）的实测影响（`exp2b` 外科手术式 trace）

测试面板：5 股 S0..S4 × 26 交易日；S0 在 `t=5` 因子为 NaN，S1 在 `t=7` 因子为 null，S2 缺 `t=9,10,11` 三行（Apr 14、15、16，停牌缺口），S4 在 `t=14` 后退市（最后 bar 为 `D_14`，此后无行）。四组对照（`incomplete_raw_rows` 原始稀疏行 vs 补完整网格变体，含不补 `price` 的 null-pad 与 ffill 对照）全部跑了纯 Python 独立参考实现 `period_reference_trace`，**所有 4 变体 × shift{0,1} × d{1,5} 的毛收益 `ret_1, ret_3, ret_ls` 和 F3 标签与 AP 的 `max_abs_diff = 0.0`**——证明我们对 AP 行为机制的理解与源码逐行等价。

具体机制后果（附实测数字，`d=5, open, shift=1`）：
1. **`td` 与 `freq` 推断对首股首两行极度敏感**（`FA#L216`）：`self.td` 是排序后**第一个 symbol** 的第 1 行与第 0 行时间差。实测 S00 是排序第一的股票但缺少接下来 4 行，导致前两行相差 7 天 -> `td=7d -> freq="1y"` -> `run()` 和 `run_stats_parallel(max_workers=1)` 在 [`FA#L2109`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L2109) `monthly_ls = pl.concat([... if m.height > 0])` 崩 **`ValueError: cannot concat empty list`**（`monthly_ic` 在 `:2141` 对空列表 concat 也会崩）。若面板不足 24 小时（`self.days == 0`），即使避开 `freq` 也会在 `:1075` `365.25/days_per_period` 抛 **`ZeroDivisionError`**。
2. **全局调仓相位与 `all_dates`**：整数 `d` 的 `rebalance_dates = all_dates[::d]`。由于只有单股缺行时其他股票仍让该全局日期留在 `all_dates` 里，实测 S2 缺 3 行时 `returns_dict` 仍有 24 行、标签集合不变（仅 `D_0` 因 `fac_shift=1` 因子全 null 被 F4 删除而自然不在其中，`returns2` 首标签 `D_2`）；**只有当某个全局日期上所有股票都被 F4 或 `price_fut` 过滤掉**时，该日期才从 `all_dates` 消失并导致 `d>1` 后续相位偏移。`self.td` 受单股影响，而 `all_dates` 相位受「全市场级缺失」影响。
3. **IC 的 `price.shift(-period)` 按现存行跳缺口，分层却受 F4 双重影响**：
   - IC（行保留，`factor` 仅 NaN->null）：S2 在 `D_8`（Apr 11）有因子，其后第 1 个**现存行**是 `D_12`（Apr 17），所以 h=1 时 IC 在 `D_8` 用 `F[D_8]` 配对的是 **`P[D_12]/P[D_8]-1`（跨 4 个交易日的跳空收益 `+0.0080485`，其余股票为 1 日收益）**。实测 `incomplete_raw` 该日 IC 手算 4 对 Spearman `-0.4` == AP `-0.4`（但把 4 日收益混进了 1 日 IC）。
   - 分层（F4 先删行再做 `price.shift(-1)`）：S2 缺行本身已删，若缺口期有行但因子为 null/NaN（例如 F4 额外删掉了 3 行），`price.shift(-1)` 一样跨缺口跳价；同时 F3 标签永远只映射到 `base_df` 的**下一个全局交易日**，于是出现「收益跨 4 天，标签只前进 1 天」的时间标签与收益区间长度不一致。
4. **epoch 内非调仓日缺行 = 0% 收益死仓位**：S2 在 epoch `[Apr 10..Apr 15]` 内缺 Apr 14、15，因其在调仓日 Apr 10 有行（inner join 进 holdings），4 月 14、15 两天 `w_norm` 保持 ~1.0 但 `fut_ret_1` 被 `fill_null(0.0)` 记 0.0 收益（当天其他股票的权重总和被拉低，组合相当于部分现金闲置 0%）。
5. **调仓日缺席 = 整 epoch 除名**：S2 在 Apr 17 已复牌，但 epoch 2 的调仓日是 Apr 16（当天 S2 无行），因此 **S2 在整个 `[Apr 16..Apr 22]` epoch 都不在任何分箱组合里**（尽管它 Apr 17–22 有交易和因子）。
6. **退市股的最后一段**：S4 最后 bar `D_14`（Apr 21），`shift=1` 后 `D_14` 的因子来自 `D_13`。最后一条有 `price_fut` 的记录是 `D_13`（用 `P[D_14]/P[D_13]-1 = 0.003896`），经 F3 记在标签 `D_14`（Apr 21）。从 Apr 22 起 epoch 内剩余行 S4 缺席，`fill_null(0.0)` 使其残余权重（本例在所属分箱归一后 `w_norm ≈ 0.5026`）吃 **0% 收益死权重稀释**直到 epoch 结束。IC 侧 S4 在标签 `D_14` 因 `price_fut` 为 null 得到 `S4_return = None` -> 被 `pl.corr` 成对排除，其他股票当日 IC 正常计算。

### 4.2 `fill_nan(None)` 两侧范围（price 也必须处理！）

`exp5_complete_grid_nullpad.py` 专项验证：polars 中 `pl.Series([float("nan"), None]).is_not_null()` 返回 **`[True, False]`**。AP 的过滤条件：
- period：只滤因子 `is_not_null() & ~is_nan()`（F4 管了因子），但价格侧只滤 `price_fut.is_not_null()`，**未滤 NaN price，也未处理 price NaN 导致的 `fut_ret_1` NaN**（`fut_ret_1 == -1` 对 NaN 为 False）。
- 实测（6 股 × 30 日，给 S4 在 `t=12` 放一个 **price NaN**）：
  - 不处理 price NaN：`returns_dict[2]` 的 `ret_net_ls` 出现 **3 个 NaN**（`ret_net_ls_isna_sum: 3`），`ls_stats_panel["Ann. Return"]` 变成 **NaN**（`ls_ann_return_isnan: true`，因 `NaN > 0` 为 False 触发 F2 走 `np.nan` 分支）；
  - 先对 `price` 做 `.fill_nan(None)` 后：price NaN 变 null，`ret_net_ls` NaN 从 3 降到 1（剩下的 1 个 NaN 来自首日之前/截面结构），`ls_ann_return_isnan: false`，`Ann. Return` 恢复为正常有限数（`incomplete_raw_price_fill_nan_none` 与完整 null-pad 网格结果完全一致）。
- 结论：**薄桥必须在传给 AP 前对 `factor` 和 `price` 同时执行 `is_finite()` 清洗（`NaN` 与 `±inf` 都转 `None`），并将 `price <= 0` 转为 `None`**（AP 只把 `price == 0` 转 null，负价格没拦截；`inf` 不在 F4 过滤范围）。两侧范围 = 因子列 + 价格列，缺一不可。

### 4.3 面板整形铁律（可直接写入 #492/#493 验收）

`build_complete_grid_panel` 类整形建议与边界如下（均经上述实验验证）：

1. **键与排序**：输入行键 `(symbol, trade_date)` 必须唯一（建议桥侧先断言 `group_by` 无重复或显式报错，不要让 `shift` 在重复键上取错行）；列 `trade_date` cast `pl.Datetime`；保留 `symbol, trade_date, <price_col>, factor` 四列喂给 AP（无多余列干扰 `AlphaPurifier`/Arrow schema）。
2. **上市前与退市后行：直接删除，绝不补行、绝不补价格**。严禁用上市首日价格向前回填上市前行、或用退市末价向后回填退市后行——那会把未上市/已退市股票塞进分箱并制造假收益。不补行即可：它们本来就没有行，F4 与 `rebalance_df` 都只会面对真实存续且因子非空的行。
3. **`td` / `freq` 护栏**：
   - AP **没有 `freq` 参数**：`FactorAnalyzer(..., freq="1d")` 与 `research_cfg={"freq": "1d"}` 都实测抛 `TypeError`。`self.freq = agg_freq if agg_freq else map_freq(self.td)`。
   - `map_freq` 边界（[`FA#L258-L289`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L258-L289)）：`1d <= td < 5d -> "20d"`（日线在完整或轻度缺行下都落这里；`"20d"` 是 AP 表示「按月汇总」的内部代号，月度 IC 用 `strftime("%Y-%m")` 分组、月度收益也按 `%Y-%m` 复利，并不是 20 天调仓）；`5d <= td < 365d -> "1y"`；`<1s` 或落入 `3s..5s` 等间隙 -> `None`（`None` 和 `"1y"` 都会让 `run()` 的空 `monthly_ls` concat 崩溃）。
   - 三选一的稳妥做法（推荐第 1 个）：① 保证排序后第一个 symbol 有最早两个相邻交易日行（完整交易日历面板自然满足 -> `td=1d, freq="20d"`，`agg_freq=None`）；② 显式设 `analysis_cfg["agg_freq"] = "1mo"`（`self.freq = "1mo"`，月度面板列为 Timestamp，4 张 HTML 正常出图）；③ 走 Path (b) `assemble_serial`（`freq` 即使是 `"1y"` 也能出结果和 4 张 HTML）。**切勿在 `agg_freq=None` 时手工给 `fa.freq` 赋 `"5d"` 等自定义值**——`calc_stats_for_period` 月度分支会调 `.dt.truncate(None)` 崩 `SchemaError: invalid series dtype: expected String, got null`。
4. **上市存续期内的停牌/缺口行——两档明确策略（选定后在元数据记录）**：
   - **默认档（推荐用于 IC 严格 h 日对齐）：上市存续期完整网格 null-pad**。每个股票在其首个交易日至最后交易日之间，对齐交易所交易日历补齐缺失行，补入行设 `price=None, factor=None`。
     - IC 效果（`exp5` 验证）：`shift(-h)` 精确落在 `D_{u+h}`；停牌起点因 `P[D_u]` 或 `P[D_{u+h}]` 为 null，`fut_ret` 为 null，被 `pl.corr` pairwise 自然排除——**不会再把 4 日跳空收益混进 1 日 IC**。实测本样本 IC 序列与稀疏版在数量上一致、跨停牌日的股票不再贡献错误配对。
     - 分层效果：由于分层 F4 先删 `factor=None` 行再做 `price.shift(-1)`，跨停牌的那次复牌跳价仍会被记在停牌前最后一行对应的分箱收益上（F3 标签为停牌前最后日的下一全局交易日）。这是 AP「无停牌历感知、只做行位置 shift」的原生口径，**桥侧如实记录为已知口径，不在本地重算或改写分层收益**。
   - **备选档（稀疏原始行 `G1`）**：不补缺口行，直接喂原始稀疏存续行。优点是行数少、无多余行；缺点是 IC 与分层的 `shift` 都对跨停牌股取「下一现存行」，把跨多日收益当作 h 日（或 1 日）收益。仅当业务上明确接受该口径时使用。
   - **不推荐的伪完整档**：对停牌日 `price` 做 `ffill` 且 `factor` 也沿用前值（或补非空因子）虽然能让分层跨停牌收益变成「停牌期 0.0、复牌精确落在复牌前区间」（`exp2b` 实测验证：Apr 11、14、15 收益为 0.0，复牌收益 `0.008049` 精确落在 `[Apr 16, Apr 17]` 区间），但它隐含**「停牌期间可按前收盘价自由买卖调仓、且停牌日仍参与因子分箱排名」**的交易假设，会污染调仓日分箱与换手率。除非 #492 明确拍板接受停牌可交易假设，否则不启用。
5. **因子与截面覆盖护栏**：
   - 剔除或标记「截面常数导致有效 IC 日期为 0」的退化因子（如全样本常数因子实测在 `run()` 和 `calc_stats_for_horizons` 都崩 `TypeError` at `FA#L1424`）；桥侧 `try/except` 兜底记录失败原因。
   - `bins` 上限受截面股票数约束：`bins < 3` 在 `__init__` 抛 `ValueError`；若全样本调仓日股票数不足 `bins` 导致 pivot 缺分箱列（如每天仅 3 股配 `bins=5`），实测在分层内部崩 `ColumnNotFoundError: unable to find column "turnover_5"`。桥侧应保证调仓日有效股票数充足（建议 `>= 2*bins` 且至少覆盖 `bins` 个分箱）。
   - `horizon_rolling_period` 默认 20，若需要非空的 `rank_ic_rolling` 分析，`ics_dict` 有效行数需 >20（小窗口研究把 `horizon_rolling_period` 调小即可，它是 `ResearchConfig` 字段）。

---

## 5. `group_by` 行业参数与 `AlphaPurifier` 预处理契约

### 5.1 `group_by`（`analysis_cfg["group_by"] = {symbol: industry}`）

**IC 侧输出 `ic_indus_contribs_dict[h]`**：
- 类型：pandas DataFrame，**只有两列 `industry, contrib`**，每个行业一行（该行业 `contrib` 在日期上的均值），按 `contrib` 降序排列，`RangeIndex` 从 0 开始。**不是逐日行业 IC 序列**——逐日 `industry_ic` 表在 `calc_stats_for_horizon`（`:1440-1475`）内部算完贡献度后就丢弃了，没有对外返回接口。
- 内部公式与三个陷阱（源码 + `exp2`/`exp2b` 实测）：
  1. 每 `(trade_date, industry)` 算 `pl.corr(factor, fut_ret, method=...)`（Spearman 或 Pearson 随 `rank_ic`）与 `n_stocks = pl.count()`（**`pl.count()` 数的是行数，包含因子为 null 的行！**），然后 `.drop_nans()` 丢掉 `industry_ic` 为 NaN 的行（某行业当天有效配对 <2 或方差为 0 时整行业当天消失）。
  2. 权重 `weight = n_stocks / n_stocks.sum().over(trade_date)` 是在 `.drop_nans()` **之后**算，再 `industry_contrib = industry_ic * weight` 按行业对日期取 `mean`。这意味着某行业某天权重依赖当天还有哪些行业幸存，幸存者权重被重新归一化放大。实测把映射字典中一只股票从落入 `Unlabeled` 改为归入 `G2`：因为改变了幸存者权重结构，`G1` 的平均 `contrib` 从 `0.0267857` 变为 `0.0306122`（比值 8/7）。当行业数固定且每天都有 ≥2 有效对时公式干净，但稀疏/小行业会使均值口径漂移。
  3. 字典值传 `None` 的坑：`industry` 用 `pl.col(symbol).map_elements(lambda x: self.group_by.get(x, "Unlabeled"))` 映射，如果字典本身写了 `{"S6": None}`，得到的 industry 就是 `null`，**`default` 只兜未出现的 key，不兜 value=None**。分层 `indus_returns` 用 `.replace(self.group_by, default="Unlabeled")` 同样如此——实测 `group_by={"S6": None, ...}` 产出了一行 `industry = null` 且指标为 `NaN` 的记录。正确用法：value 一律是非空字符串行业代码；不想归类的 symbol **直接不写进字典**（自然落 `"Unlabeled"`），不要写 `None`。

**分层行业输出 `indus_returns_dict[p]` 的缺陷（强烈建议不消费）**：
- 列：`industry, ret_net_s_qb_mean, ret_net_qt_mean, ret_net_ls_i_mean`。
- 实测源码与数字对拍确认（`exp2`）：
  1. `ret_net_qt_mean` / `ret_net_s_qb_mean` 内部对个股收益做了 **`sum`（不是 mean）**：`ret_net_daily = sum(ret) - sum(cost)`，股票多的行业量级天然大；
  2. `ret_net_s_daily = sum(-ret) - sum(cost)`（这是空头净值，亏损时为负），但随后 `ret_net_ls_i_mean = ret_net_qt_mean - ret_net_s_qb_mean` —— **两个相减把负的空头净值减成正贡献，等于多空两腿收益相加**！实测 Tech：顶箱均值收益 `+0.012246`、底箱空头净值 `-0.009188`（底箱上涨，做空亏钱），AP 算出 `ret_net_ls_i_mean = 0.012246 - (-0.009188) = +0.021434`，而真实多空应为 `0.012246 + (-0.009188) = +0.003058`；
  3. cost 也是行业 sum 而非每股均值，且 `industry=None` 脏行还会出现 `NaN`。

**对桥的建议**：默认 **`group_by=None`**（四张 HTML 不受影响，`ic_indus_contribs_dict` 和 `indus_returns_dict` 为空表，trace 数更少）。若 #492 确实要行业 IC 展示，只把 `ic_indus_contribs_dict[h]`（`industry, contrib`）当作「AP 原生行业加权 IC 贡献均值」展示并在报告注明上述权重口径，**绝不消费 `indus_returns_dict` 的 `ret_net_ls_i_mean`**；不在桥内重算行业 IC（遵守 #488「项目侧不重算 IC/收益/指标」红线）。

### 5.2 `AlphaPurifier` 预处理（`winsorize` / `neutralize` / `standardize`）的 #399 陷阱复核与安全用法

源码位置：`alphapurify/AlphaPurifier.py`（`__init__` :40-78，`winsorize` / `neutralize` / `standardize` / `to_result`）与 `alphapurify/APr_utils.py`（`preprocess_for_neutralization` :1101-1170，`multiOLS_neutralize` :1222-1236）。

在 `200da84` 上重新实测（30 行乱序 pandas 输入，含 1 个因子 NaN、1 个 size NaN、1 个 `industry=None`），调用 `winsorize("mad", n=3).neutralize("multiOLS", ["size"], ["industry"]).standardize("zscore").to_result()`：
1. **行被丢弃且行顺序被打乱**：输出只有 **28 行**（少了 2 行，丢失键为 `["S0", "2025-04-02"]` 和 `["S1", "2025-04-03"]`）。原因：`preprocess_for_neutralization` 执行 `.to_pandas().dropna(subset=[factor_col] + X_cols)` 先丢空值行（注意它在 dropna **之后**才对中性化列做数值转换）；`multiOLS_neutralize` 再 `df_pd.groupby(trade_date_col, sort=False)` 逐日 `np.linalg.lstsq` 残差化并 `pd.concat(groups, ignore_index=True)` 重排。
   - polars 输入：AP `__init__` 先排成 `[symbol, trade_date]`，随后按日期 groupby 保持顺序输出 -> 结果变成 **date-major 顺序**（不是原来的 symbol-major！）。
   - pandas 输入：`__init__` **不排序**，乱序输入的 groupby 按首次出现顺序输出 -> 实测 `row_order_symbol_major=False` 且 `row_order_date_major=False`（跟随乱序）。
   - 因此把 `to_result()["factor"]` 直接按位置赋回原 DataFrame 列**会 100% 串行错位**。
2. **`industry=None` 污染基准参考组**：`pd.get_dummies(..., drop_first=True, dtype=float)` 默认 `dummy_na=False`：`industry=None` 的行全部 dummy 列为 0，回归中 `X = [1, size, dummies...]` 里的常数列 `1` 使这些行被**归入基准行业（参考组）**一起回归中性化，而不是被剔除。实测 `industry=None` 的行出现在输出里（`industry_None_row_present_at_t1: true`），并且参考组里真实行业的个股也因 `drop_first=True` 和这个全 0 组混在一起（基准类别被稀释）。
3. **`to_result(cols=None)`** 默认 `self.df.select(self.cols)` 只返回构造时传入的原始列列表（`.to_pandas()`），不自动带 join 辅助列；列 `cols` 若含新列需显式传 `cols`。

**薄适配器避免陷阱的安全做法（已在 `exp2` 实测通过：`rows_in=5, rows_out=5`、键与顺序 100% 精确保持、NaN 因子行保留在原位不被错误拼接）**：
- **方案 N1（第一期默认推荐）**：按 #492 倾向，**第一期默认不做 `AlphaPurifier` 预处理，直接用原始因子列（只做 `±inf/NaN -> null` 清洗）喂 AP**，行业参数用 `group_by`（或 `None`）。零预处理引入的行丢失与顺序风险。
- **方案 N2（若启用外部 `AlphaPurifier` 预处理）**：在喂 AP 之前做一次显式预清洗 + row-key join back：
  1. 外部先把 `industry` 的空值显式替换为固定占位类别字符串（如 `"__UNCLASSIFIED__"`），使 `get_dummies` 给它独立的虚拟变量列而不是混进参考组（或者桥外明确决定这类股票不做行业中性化）；把 `factor` 和中性化数值列先做 `pd.to_numeric(errors="coerce")` 并处理 `±inf`；显式决定是否剔除中性化缺失行（桥外记录键集合）。
  2. 把预清洗后的样本交给 `AlphaPurifier`，用 `to_result()` 取回 `(symbol, trade_date, factor)` 三列。
  3. **只按 `(symbol, trade_date)` 键 left join 回原完整面板**（`coalesce` 重命名后的新 `factor` 列），未进入中性化输出的行新 `factor` 保持 **null**（交给 AP 的 F4/E1 原生跳过）。绝不用位置 `.values` 覆盖原列，绝不把未中性化行的残差填 0 冒充有效因子。

---

## 6. 默认配置候选与源码参数陷阱（供 #492 定参）

| 参数 | AP 默认（`ResearchConfig` / `AnalysisConfig`） | 建议候选值 | 依据与陷阱（均已实测） |
|---|---|---|---|
| `price_col` + `fac_shift` | `"close"`（仅 `simple` 默认），`fac_shift=None` | `price_col="open", fac_shift=1`（或 `close`+`0`） | `open`+shift 1 实现 `t` 收盘信号、`t+1` 开盘起收益；`open` 配 0 被现有 `ap_bridge.py` preflight 拒绝（exit 2） |
| `rebalance_periods` | `("W","M","Q")` | **`(2, 5)`**（或 `(1, 5, 10)` / `(5,)`） | 整数 `d` = 每 `d` 个 `all_dates` 交易日 bar 调仓一次，相位固定；字符串 `"W"` 也可用（按 `%Y-%W` 周最大交易日调仓，实测 `returns_dict["W"]` 仍是每日一行，`ls_stats_panel["period"]` 为字符串）。`returns_dict` 的键类型跟随元素类型（int 或 str） |
| `return_horizons` | `(1, 5, 10)` | **`(1, 2, 3, 4, 5, 10)`**（要更轻量可 `(1, 5, 10)`） | 覆盖 IC horizons 1..5/10；列表顺序仅影响面板行顺序。`horizon_rolling_period` 默认 20 |
| `bins` | `5` | `5` | `bins < 3` 抛 `ValueError`；须保证调仓日有足够股票覆盖所有分箱（否则 pivot 缺 `turnover_{bins}` 崩 `ColumnNotFoundError`） |
| `rank_ic` | `True` | `True`（Rank IC / Spearman） | **Pearson 与 Spearman 单次运行互斥**：True 产出 `rank_ic, rank_ic_rolling, rank_ic_cum` 与统计列 `Mean Rank IC`；False 产出 `ic, ic_rolling, ic_cum` 与 `Mean IC`（算法 `pl.corr(..., method="pearson")`），无同时输出两列的开关。若 #492 要双 IC，须用同一面板建两个实例分别跑（成本见 §7，很便宜） |
| `base_rate` | `0.02` | `0.0`（与 #492 倾向一致） | 只影响 Sharpe/Sortino/Calmar 的 `excess_ret = ann_ret - base_rate`，不影响任何 `ret_net_*` 或 IC |
| `fee_rate`, `slippage_rate`, `tax_rate` | `0.0003, 0.001, 0.0` | `0.0003, 0.001, 0.0`（或按交易成本决策给 tax） | 支持 float 或 tuple/list（F1 取 `[0]`）；但不可传非数或嵌套复杂结构。印花税卖出收：设 `tax_rate=0.0005, tax_rate_direction="sell"` 时 `fee_buy = 0.0013`、`fee_sell = 0.0018`（数值仅示例，税率以 #492 拍板为准） |
| `tax_rate_direction` | `"sell"` | `"sell"` | 合法值仅 `"buy" / "sell" / "both"`（F1 后须在 `calc_stats_for_period` 通过检查，非法值在计算时抛 ValueError 而非 `__init__`） |
| `max_workers` | **`-1`** | **`1`（必须显式写）** | AP 默认 `-1` 起 loky 进程池：实测 400×1000 单因子计算从 `0.85–0.94s` 恶化到 **`3.40s`**，根+子进程总峰值 RSS 从 **~1.05 GiB** 涨到 **3.20 GiB（11 进程）**。固定 `max_workers=1` 时 joblib 退化为进程内顺序执行，最快最稳 |
| `agg_freq` / `freq` | `agg_freq=None`（无 `freq` 参数） | `agg_freq=None`（配合完整日网格 -> `freq="20d"`），或兜底 `"1mo"` | 传 `freq` kwarg 直接 `TypeError`；`agg_freq=None` + 完整日网格时月度面板列是 `"YYYY-MM"` 字符串，4 张 HTML 正常；`agg_freq="1mo"` 时列是 Timestamp，也正常 |

另提醒 `log_scale`（默认 False）：只控制 HTML 图表纵轴是否用对数坐标，不影响收益数值计算。

---

## 7. 真实规模性能实测与 191 因子推算、批量策略

### 7.1 实测条件

全部在 Apple M5（10 核、16 GiB RAM）、Python 3.11、独立子进程冷启动测量（`resource.getrusage(RUSAGE_SELF).ru_maxrss`，macOS 单位字节；`OPENBLAS_NUM_THREADS=1`）。合成面板 300/400/500 股 × 1000 交易日（40 万行基准），带真实截面自相关因子与噪声收益。配置：`price_col="open", fac_shift=1, bins=5, base_rate=0, fee=0.0003, slip=0.001, tax=0, dir="sell", rebalance_periods=(2,5)`，默认测量 `return_horizons=(1,2,3,4,5,10)`（6 个 IC 周期 + 2 个分层周期）。面板生成本身极快（0.05s，不计入 AP 计算耗时），导入后基线 RSS 约 **288 MiB**。

### 7.2 单因子实测表（400×1000 = 400,000 行，除非注明）

| 模式 | 计算墙钟 | 4 HTML 落盘耗时 | HTML 体积（4 文件合计） | 峰值 RSS | 备注 |
|---|---|---|---|---|---|
| `fa.run()`（`max_workers=1`） | **0.936s** | inline 0.74s / 共享 js 0.36s | inline 22.63 MB / 共享 js 4.40 MB | **1,050.6 MiB**（单进程） | 19 属性由 AP 设置，最省心 |
| `fa.run_stats_parallel()`（`max_workers=1`） | **0.851s** | — | — | **927.5 MiB** | 返回 19 元组，内部已写临时 Arrow 并转 pandas |
| `fa.run()`（默认 `max_workers=-1`，loky） | **3.40s**（另一轮采样 3.75s） | inline 0.65s / 共享 js 0.33s | 同上 | 父进程 454 MiB，**全家族进程总峰值 RSS 3,202.2 MiB（11 进程）**（外部 `ps` 每 30ms 采样实测） | **比串行慢 3.6 倍**，内存 3 倍 |
| Path (b) 串行装配（`bridge_491.assemble_stats_dict_from_serial`） | **0.865s**（IC 0.273s + 分层 0.586s） | 共享 js 0.66s / inline 0.38s | 共享 js **4.40 MB**（`4,396,128` B）/ inline **22.63 MB** | **1,062.9 MiB** | 临时 Arrow 文件 `base_df.arrow` **18.05 MB**（每因子一份，跑完即删） |
| Path (b) 串行（`horizons=(1,5,10)` 仅 3 个 IC 周期） | **0.697s**（IC 0.140s + 分层 0.553s） | 共享 js 0.49s / inline 0.25s | 共享 js **3.14 MB**（`3,135,966` B）/ inline **21.37 MB** | 1,066.7 MiB | IC 减少 3 个 horizon 省 ~0.17s 计算与 ~1.26MB HTML |

规模扫描（Path (b) 串行，6 IC horizons，纯计算不含 HTML）：
- 300×1000（30 万行）：**0.640s**（IC 0.21 + period 0.42），峰值 RSS 948.8 MiB，Arrow 13.54 MB；
- 400×1000（40 万行）：**0.865s**，峰值 RSS 1,062.9 MiB，Arrow 18.05 MB；
- 500×1000（50 万行）：**1.062s**（IC 0.36 + period 0.69），峰值 RSS 1,186.9 MiB，Arrow 22.56 MB。

多因子同进程顺序复用（10 因子连跑，每因子重建 `FactorAnalyzer` 但共享内存面板数据、`del` + `gc.collect()`）：
- `FactorAnalyzer.__init__` 本身只花 **~0.006s**（排序+clone+shift 极快）；
- 单因子稳态总耗时 **1.17–1.24s**（其中 calc ~0.81s，4 HTML 用 `cdn` 模式 ~0.35s；写共享 js 本地磁盘也在 ~0.35–0.5s 量级）；
- GC 后 RSS 从第 0 个因子的 **935 MiB** 缓升到第 9 个的 **1,179 MiB**（平均约 **+25 MiB/因子**的分配器/缓存缓增）。线性外推到 191 因子单进程后期可能到 **~2.5–3.5 GiB**——在 16 GiB 机器上不会立刻 OOM，但定期回收 worker（每 32–50 因子重启一次）可以把 RSS 锁在低位。
- **冷子进程固定开销**：只执行 `import polars, pyarrow, alphapurify.FactorAnalyzer, plotly` 的子进程墙钟实测 **1.57s**（不含面板从 Parquet 读入的 ~0.05–0.1s）。

### 7.3 191 因子耗时与磁盘推算

以 400×1000 面板、6 IC horizons + `rebalance_periods=(2,5)` + 4 HTML 共享 js 模式估算（191 因子串行）：
- **纯计算 + 落盘净耗时**（单进程内顺序复用面板）：实测单因子 calc ~0.85s + 共享 js HTML ~0.45s ≈ **1.3s/因子**，191 因子 ≈ **248s（约 4.1 分钟）**。
- **加分块 worker 重启、面板读入与预清洗开销**：每个块（如 40 因子）冷启动 import + 读共享 Arrow/Parquet 约 2–3s，5 块只多花 ~15s；考虑到内存分配缓增、样本中若混有偏度导致计算波动，**预算 5–8 分钟（300–480s）串行墙钟非常充足**（若 IC horizons 只取 `(1,5,10)`，净耗时进一步降到 ~3.5 分钟）。
- 若用 2–3 个独立 worker 子进程按块并行（每个内部仍 `max_workers=1`、处理不同因子区间）：总峰值内存 ~3 × 1.1 GiB ≈ **3.3 GiB**（16 GiB 机器安全），墙钟可进一步压到 **~2–3 分钟**（非必需，先满足保守串行）。
- **磁盘预算**：
  - 共享 js 方案：`plotly.min.js` 4.56 MB × 1 + 191 × 4.40 MB ≈ **845 MB**（3 IC horizons 时 ~605 MB）；
  - inline 方案：191 × 22.63 MB ≈ **4.32 GB**（3 IC horizons 时 ~4.08 GB）；
  - 临时 Arrow：每因子一份 ~18 MB 在临时目录内用完即删，稳态磁盘占用只有几十 MB，不会累积（前提：不要把临时文件建在业务仓库目录里，用系统 `tempfile`）。
- **与现有超时参数对照**：`src/qstock_factor/research/ap_bridge.py` 现有 `DEFAULT_PER_FACTOR_TIMEOUT_S = 30.0`、`DEFAULT_BATCH_TIMEOUT_CAP_S = 3600.0`——实测单因子计算 <1.1s（含 HTML <2s），**30s/因子超时余量超过 15 倍**，191 因子 ~5–8 分钟远低于 3600s 批量上限，超时参数不需要放大。

### 7.4 批量策略选择（191 因子怎么装进子进程）

对比三种组织方式：
1. **191 个独立冷子进程（每因子 1 进程）**：隔离最好，但每个进程额外付 **~1.6–1.8s** 冷 import + 面板反序列化，191 个因子多花 **~310–340s（5 分多钟）纯启动时间**，总耗时从 ~4.5 分钟膨胀到 **~10 分钟**，是最差选择（除非 191 个里每个都极容易让解释器崩溃，而实测 AP 崩溃全是普通 Python 异常，不崩解释器）。
2. **AP 内部并行（`max_workers=-1` 的 loky 池）**：每个任务通过 pickle 传输 `self`（含 40 万行 `base_df` 和 Arrow 路径），loky 进程常驻但仍比顺序慢 3.6 倍、总 RSS 3.2 GiB。**明确弃用**。
3. **分块 worker 子进程 + 块内串行复用（强烈推荐）**：
   - 主进程一次把公共面板（只读、全股票全日期、已做价格/网格整形）写成共享 Parquet/Arrow 文件；把 191 个因子分成 **5 块左右（每块 32–50 个因子）**，顺序（或 2–3 路）调用独立 `.py` worker 子进程，传「共享面板路径 + 本块因子 ID 列表 + 输出根目录」。
   - worker 内**只把面板读入内存一次**，对块内每个因子：只替换 `factor` 列构造轻量 `FactorAnalyzer`（`__init__` 0.006s），显式 `max_workers=1` 跑 `fa.run()`（Path a，首选）或 Path (b) 串行；在 `block_plotly_show()` 内写 4 HTML；导出需要的统计指标 JSON/Parquet（注意把 polars DF 先转 Arrow/Parquet 或 `.to_pandas()`，不要直接 pickle 带 `__main__` 依赖的对象）；然后 `del fa, fig` + `gc.collect()`。
   - **异常与崩溃隔离**：
     - 单个因子的 Python 异常（如恒常因子 `TypeError`、缺分箱 `ColumnNotFoundError`、非法参数 `ValueError`）在 worker 内逐因子 `try/except Exception` 捕获，往结果清单写 `{"factor_id":..., "status":"failed", "error_type":..., "error_message":...}`，**继续跑下一个因子**，绝不降级本地重算 IC/收益冒充成功。
     - 若 worker 子进程因段错误/意外被杀而整体非零退出：主进程检查该块哪些因子已成功产出完整产物清单，只对**未完成部分**重派一个更小的块（或直接降级为单因子子进程补跑 1 次），其余已成功因子不重复跑。
     - 块大小 32–50 天然限制了 RSS 缓增上限（每块峰值稳定在 ~1.1–1.4 GiB）和单次意外崩溃的损失范围。
   - **lru_cache 与临时 Arrow 细节**：若 Path (b) 对多个因子复用同一个 Arrow 文件路径覆盖写，必须每次覆盖前调 `alphapurify.FactorAnalyzer._load_worker_df.cache_clear()`（`exp2b` 实测过陷阱：不清缓存时因子 B 返回了因子 A 的 `+0.08509` IC，而 `cache_clear()` 后正确返回因子 B 的 `-0.08509`）。`bridge_491.py` 的 `assemble_stats_dict_from_serial` 每因子新建独立 `TemporaryDirectory`（随机路径）并在循环后 `cache_clear()`，双保险不会串数据；`calc_stats_for_horizons` 和 Path (a) 内部自己用随机临时目录，无此问题。

### 7.5 与现有 `ap_bridge.py`（Spec #459 / `origin/spec/459-factor-system`）衔接的现场事实

- 现有桥主进程 preflight 已强制校验：非 editable 安装 + `importlib.metadata` `direct_url.json` 的 **`vcs_info.commit_id == expected_commit`**（[`ap_bridge.py:773-779`](https://github.com/daanZao/q_stock_skills/blob/5edc030e66b7fdf4b7aa33d93e4e19d80a4cb85e/src/qstock_factor/research/ap_bridge.py) — 实际位于 `origin/spec/459-factor-system` 分支）以及 `requirements/factor-research.lock` 的 sha256 与 `requirements/alphapurify.lock.json` 一致。`alphapurify.lock.json` 当前内容正是 `commit_sha=200da84...`、`patch_ids=[F1..F4, E1, E2]`、`E3=false`、`python_version="3.11"`、lock sha256 `6fe1d41c...`——与本研究完全一致。
- 本研究用 `git archive` 解到 `/tmp/ap-src-491` 后本地目录 `uv pip install --no-deps /tmp/ap-src-491` 安装，实测 `direct_url.json` 为 `{"url":"file:///tmp/ap-src-491","dir_info":{}}`，**没有 `vcs_info.commit_id`**（会被现有 preflight 判 `ap_commit_mismatch`）。因此后续 #493 把桥扩到 5 个函数时，**正式 worker venv 必须按 `alphapurify.lock.json` 的 `install_note` 用非 editable git URL 安装**：
  `uv pip install --no-deps "git+https://github.com/daanZao/AlphaPurify.git@200da84fa3442ee8a839d0394e5d07d2ce984440"`，即可保留现有 preflight 原样不动；或在不改 pin 的前提下把安装与 preflight 方式单独评审。不要修改 `~/.venvs/qstock-factor-research` 的现有内容（它属现役 T4 ic_only 环境）。
- 现有 worker 已经走「磁盘 `.py` 脚本 + task JSON/Arrow 输入 + 结果 JSON + 超时/退出码契约」，本次扩展只需在 worker 内增加分层循环与 HTML 输出（并把 `ic_only` 输出契约扩展为含分层的产物清单），无需推翻主进程框架。注意若保留 `ic_only` 不重算对比自检（现桥 T4 的 `compute_self_rank_ic`），应按 #488/#492 新边界决定其去留——本研究不替 #492 拍板。

---

## 8. 补丁白名单（F1–F4、E1、E2，E3=false）是否够用

**结论：够用。在遵守本报告的面板整形与桥侧护栏前提下，当前 pin `200da84` 不需要追加补丁（不需要 E3 或 F5），即可支撑 AP 承担 IC、分层收益、统计面板与 4 张 HTML 的全部计算。**

理由与剩余边界归属：

1. **计算正确性补丁全部在底层方法内，而非 `run()` 包装层**：
   - F1（`__init__`）→ 所有路径共享；
   - F2、F3、F4 → 全部在 `calc_stats_for_period` 内部，绕过 `run()` 直接调 100% 生效（手算对拍 0.0）；
   - E1 → 在 `calc_stats_for_horizon` 内部，`calc_stats_for_horizons`（E2）与直接循环调用 100% 生效（手算对拍 0.0）；
   - E2 → 本身就是公开串行批量入口 `calc_stats_for_horizons`，不依赖 `run()`。
2. **为什么 E3=false 不构成阻塞**：F3 只平移 `df_result` 而没动 `ics_dict` 或 `agg_dfs` 的标签——这看起来「不一致」，但实测它们是**固定、可证明的三套确定性坐标**（IC 标签=区间起点、分层标签=区间终点、`agg_dfs` 标签=调仓起点）。桥只需要做纯日期索引的映射（如 `next_map` / `prev_map` / `grid[idx(L)-fac_shift]`），不重新计算任何收益或 IC 数值，完全符合 #488 边界。因此不需要 E3 改源码去强行统一标签。
3. **白名单之外的 5 个原生边界，全部由桥侧纪律解决（无需新补丁）**：
   - `max_workers` 默认 `-1` loky 慢 3.6 倍且 11 进程 3.2 GiB RSS → 配置固定 `max_workers=1`；
   - `freq=="1y"/None` 时 `run()` 月度空列表 `pl.concat` 崩溃 → 完整日网格使 `freq="20d"`（或 `agg_freq="1mo"`），非日线/防御场景用 Path (b) 装配（已实测出 4 HTML）；
   - 4 个子表硬编码 `fig.show()` → 独立 worker 进程内临时替换 `plotly.io.show`（100% 拦截、退出恢复），外部 `write_html`；
   - `price` 的 NaN/`inf` 未被过滤 → 桥侧对 `factor` 和 `price` 统一 `is_finite()` 清洗（`NaN/±inf -> null`）、`price<=0 -> null`；
   - 极端退化因子（截面恒常导致 IC 全空）在 `calc_stats_for_horizon` [`FA#L1424`](https://github.com/daanZao/AlphaPurify/blob/200da84fa3442ee8a839d0394e5d07d2ce984440/alphapurify/FactorAnalyzer.py#L1424)（`ir_val = mean_ic / std_val if std_val != 0 else np.nan`，空序列时 `mean_ic=None` 而 `np.nanstd([])=nan != 0`）抛 `TypeError: unsupported operand type(s) for /: 'NoneType' and 'float'`（`rank_ic=False` 在 `:1487` 同样如此） → 桥侧前置识别「有效截面方差天数过少/IC 有效日期为 0」的因子 + 逐因子 `try/except` 捕获记录为失败，**不静默本地重算**。
   - 另注裸 `raise`（`FA#L1071`）在 `df_result` 高度为 0 时会抛 `RuntimeError: No active exception to reraise`——同样由前置样本长度检查 + `try/except Exception` 捕获处理（`RuntimeError` 属于 `Exception`）。
4. **明确不改 pin 的事项**：`group_by` 的 `indus_returns_dict` 多空列双负号相加与 sum 口径是 AP 原生行业报告逻辑缺陷，通过默认 `group_by=None`（或只展示 IC 侧 `contrib`）规避，不需要为它 fork 改代码。若未来 #492 决定要深度修 AP 统计口径（如 NW t 值、换手年化、行业多空），那属于改变 AP 统计语义的新决策，须另开 spec 和独立 pin/ADR，不在 #491 内夹带。

**供 #488 map 记录的 gist（≤60 字）**：`AP200da84契约已验：白名单够用，完整网格open+shift1串行出4表，共享plotly离线落盘`（58 字符）。

---

## 9. 交付物与复现索引

报告：`docs/research/2026-12-29-ap-main-engine-contract.md`（本文件）。
脚本目录 `files/research-491/`（`git add -f` 强制纳入纯源码/文本，未提交任何 parquet/arrow/html/venv/pycache）：
- `README.md` — 环境搭建（`uv venv --python 3.11`、`requirements.lock`、`--no-deps` 安装 AP pin）与运行顺序；说明本地目录安装无 `vcs_info` 而生产必须用 git URL 的原因。
- `requirements.lock` — 与 `factor-research.lock` 字节一致的 18 个 pin（sha256 `6fe1d41ce39da254ca0f260d7acbb36a6b43f39b5a2164d959ab670306a71eba`）。
- `bridge_491.py` — 19 属性名常量、`block_plotly_show()`、`write_base_df_arrow()`、`assemble_stats_dict_from_serial()`（Path b 完整装配）、`make_factor_analyzer()`、`write_four_sheets()`、`make_index_html()`。
- `exp1_paths_patches_html.py` — 三路对比、F1/F2/F4/E1/E2/F3 验证、HTML 参数/返回/`show` 拦截、`plotly.min.js` 各模式体积与相对路径验证、`freq/agg_freq` 行为。输出 `/tmp/research491_out/exp1/exp1_results.json`。
- `exp2_time_index_grid.py` — 5 股×26 日脏面板手算对拍、IC 标签公式四组合、`fac_shift` 机制、复权/缩放不变性/`vwap`、网格变体初测、`group_by`、`AlphaPurifier` 陷阱与安全 join-back。输出 `/tmp/research491_out/exp2/exp2_results.json`。
- `exp2b_surgical_grid_and_group.py` — 独立纯 Python 分层参考实现 `period_reference_trace` 在 4 个网格变体 × shift × d 上全 0.0 对拍；S2 跨停牌逐行 `w/fr/label` trace 与 S4 退市权重稀释 trace；`group_by` 权重重归一化与 `None` value 污染实测；`_load_worker_df` `lru_cache` 脏读实测与 `cache_clear()` 验证。输出 `/tmp/research491_out/exp2b/exp2b_results.json`。
- `exp3_config_freq_degenerate.py` / `exp3b_tracebacks_and_serial_freq1y.py` — `freq` kwarg `TypeError`、首股前两行 7 天 -> `freq="1y"` 崩溃栈与 Path (b) + 4 HTML 成功对照、`agg_freq="1mo"/"1w"` 对照、`self.days=0` `ZeroDivisionError` 栈、`rank_ic` 列互斥、`max_workers=2` 一致性、恒常因子 `TypeError`、全样本股票不足 `bins` 的 `ColumnNotFoundError` 与单日稀疏通过对照、非法税率方向错误。输出 `/tmp/research491_out/exp3/exp3_results.json` 与 `exp3b_results.json`。
- `exp4_perf_191_estimate.py` — 300/400/500×1000 冷子进程性能、RSS、`max_workers=-1` vs `1`、Path (b) 耗时拆解、HTML inline/共享 js 字节、临时 Arrow 字节、10 因子连跑耗时与 GC 后 RSS 漂移、冷 import 1.57s。输出 `/tmp/research491_out/exp4/exp4_results.json`。
- `exp5_complete_grid_nullpad.py` — 上市前/退市后剔除前提下的上市期内缺口 null-pad 与稀疏行对照、price NaN 传播（`ret_net_ls` NaN 与 `Ann. Return=NaN`）与 `price.fill_nan(None)` 修复证据。输出 `/tmp/research491_out/exp5_complete_grid_nullpad.json`。

所有测试均在临时 `/tmp` 与合成数据上完成，对业务库 `qstock_prod` / `qstock_test*` 零读写，上游网络请求数为 0。
