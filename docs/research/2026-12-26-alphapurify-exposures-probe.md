# 研究：AlphaPurify `PureExposures` / `PortfolioExposures` 手算对拍与辅助归因准入验证（#453）

- **Issue**：daanZao/q_stock_skills#453（Part of #394；非阻塞探针，不作为 #409 的 `blocked_by`）
- **研究日期**：2026-12-26（实测时间戳 `2026-12-26 20:36:16` CST；干净环境复跑在其后完成）
- **分支**：`research/453-alphapurify-exposures-probe`
- **AlphaPurify 源码基线**：`ca5aa85553f343f66b864b5ea0387ecaeff2b6c5`（本地 checkout 分支 `qclocal`，远端 `daanZao/AlphaPurify` `main` 同 SHA）。`alphapurify/Exposures.py` SHA256 = `6594338d62b68a671a7d46fa349c387787d97867e085840ada8274ef22fc3842`。下文源码引用写作 `alphapurify/Exposures.py:行号`（亦对应 [固定 commit 链接](https://github.com/daanZao/AlphaPurify/blob/ca5aa85553f343f66b864b5ea0387ecaeff2b6c5/alphapurify/Exposures.py)）；`FactorAnalyzer.py` 同基线、`APr_utils.py` 同基线。
- **仓库上游引用**：#399 研究报告与补丁验证脚本引用固定 commit `541a465213e261b72bce9b7b56fc3025f40c2ebb`（`research/399-alphapurify-fit-probe` 分支 tip）：[2026-12-24-alphapurify-fit-probe.md](https://github.com/daanZao/q_stock_skills/blob/541a465213e261b72bce9b7b56fc3025f40c2ebb/docs/research/2026-12-24-alphapurify-fit-probe.md)、[verify_minimal_fork_patches.py](https://github.com/daanZao/q_stock_skills/blob/541a465213e261b72bce9b7b56fc3025f40c2ebb/files/research-399/verify_minimal_fork_patches.py)。#403/#405/#406 裁决分别引自对应 GitHub Issue 的 Resolution 评论。
- **可复现工件**（均在本目录相对仓库路径 `files/research-453/` 下）：
  - `ref_model.py`：独立参考模拟器，只用 Python 标准库（`fractions.Fraction` + 60 位精度 `decimal.Decimal` + 手写 RREF/Gauss-Jordan/零空间投影），**不 import AlphaPurify、polars、pandas、numpy**，SHA256 `7bad351b495a27f3440c7d786fcb3e85946891b4e59888b1f4709efdc297f2b6`。
  - `probe_exposures.py`：一键复跑探针（含环境自证、对拍、全部边界实验、价格不变性反例、独立子进程性能与峰值 RSS 测试），SHA256 `dc497a9c9c14eb9e06a5945f3dd11efdc1504d261199b9cfadd73c3d0ce935bb`。
  - `results.json`：正式运行机器可读结果，SHA256 `cd20fa964a194b74edd80a92aa5027162e03a12ad0183c06d02895a54c799da6`。

---

## 0. 准入主结论（TL;DR）

**主结论：建议继续禁用 `PortfolioExposures` 与 `PureExposures`（当前 wrapper 准入白名单 = 空集，0 个字段放行）；维持 #405 §2.6 末尾「明确排除出首版正式契约」与 #403 对 `Exposures` 的禁用裁决，不建议进入后续辅助归因扩展或 #409 的 `auxiliary.exposure_attribution`。** 本票也不改 #405 已生效契约；若未来要重开评估，须先在 AP fork 用**上游兼容的新模块/新接口**重写核心口径（不改旧类默认行为），通过新的手算对拍门禁后另开决策票。

两类类的 `run()` 本身只是忠实执行了源码公式（本研究 15 组正常/缺行/盘中配置按 AP 自身公式的独立参考模拟对拍，容差 `1e-12` 全部通过，实测最大绝对误差 `1.017e-15`；共线精确解对拍误差 `≤3.59e-16`）。**问题不在实现跑飞了，而在源码公式与工程边界本身存在多处根本缺陷**：

| # | 致命问题（实测证实） | 源码定位（`alphapurify/Exposures.py`） | 关键实测数字（本报告后文详表） |
|---|---|---|---|
| 1 | **所谓 `price_fut` / `fut_ret` 用的是过去价格且比值方向反了**：`price.shift(+N)` 取的是 `N` 行之前的旧价，`fut_ret = P[u−N]/P[u] − 1`。价格上涨时该值为负，窗口结束于标签日 `t` 本身，**不是未来收益** | PE `:205-212`、Pure `:846-853`（对照 `FactorAnalyzer.py:565-571` 用 `shift(-1)` 且 `price_fut/price - 1`） | `s0` 收盘价 `03-01` 为 `203`、`03-04` 涨到 `211`（真收益 `+8/203 = +3.9409%`），AP 在标签 `2024-03-04` 上用的收益是 `203/211 − 1 = −8/211 = −3.7915%` |
| 2 | **`portfolio_ret` 不是组合真实收益，且多空/美元中性组合仍加 `intercept`**：`portfolio_ret = intercept + Σ f_expo·β`，省略截面残差项；`Alpha`（或 `intercept_cum_ret`）只是 `intercept` 复利，而 `intercept` 在非退化截面**恰好等于全截面等权平均 `mean(y)`**（即等权市场均值，不是超额 alpha） | PE `:386-398`、Pure `:962-984` | Pure 非退化日 `max|intercept − mean(y)| = 2.08e-17`；AP `portfolio_ret` 与同一窗口真实组合收益 `Σ w_i y_i` 最大差：`0.0545`（Pure）、PE `'l'`/`'s'`/`'ls'` 分别 `0.0392 / 0.0904 / 0.1084`（每周期绝对收益差达 4~11 个百分点） |
| 3 | **Pure 从不丢弃 `fut_ret=null/NaN` 的行，OLS 的 `y` 一旦含一个 NaN 则整组 β 变 NaN，随后被 `fill_nan(0)` 静默抹成 0**：该日 `_expo` 非零、斜率与 `portfolio_ret` 全为 0。任何面板首日都如此，造成首日伪 0 收益行 | Pure `:808-819`（`y` 直接 `to_numpy()`）+ `:883-935`（无 `drop_nulls("fut_ret")`）+ `:937` `fill_null(0).fill_nan(0)` | 正常日线下 Pure 输出 T=15 行（含首日 `portfolio_ret=0.0` 伪行）；价格 0 案例下 `2024-04-01/03/04` 三天斜率全被抹 0，而当日 `x1_expo` 分别为非零值，参考模拟精确复现（误差 `1.80e-16`） |
| 4 | **`overnight` 语义在日线下退化/崩溃，且 `td` 取自排序后前两行，极脆弱** | PE `:178`, `:223-244`；Pure `:800`, `:858-881` | 日线下 PE `overnight='on'/'off'` 完全相同（`rp=1,2` 差均 `0.0`），`rp=2` 时 `'only'` 行数 `13` vs `'on'` 的 `7`；Pure 日线 `'off'` **抛 `SchemaError`**，`'on'`/`'only'`/`'bogus'`（非法字符串静默接受）三者结果完全相同。30 分钟盘中数据若首个 symbol 缺一根早 bar，`td` 从 30 分钟变 60 分钟，Pure `'off'` 输出从 `35` 行错变为 `30` 行；若首 symbol 仅 1 行，`td=0`，Pure `'off'` 保留全部 `40` 个时间戳（含隔夜），`'only'` 崩溃 |
| 5 | **F4 的 NaN 防护完全未覆盖 `Exposures`；`null` 与 `NaN` 路径差异巨大**：Polars 输入下因子 NaN 排序第 1 进 `quantile=1` 多头组；Pure 因子含 NaN 会使当日全部 `_expo` 被抹成 `0.0`、`portfolio_ret == intercept`；暴露 NaN 或常数列（`std=0 → z=NaN`）直接导致 `LinAlgError: SVD did not converge` | `__init__` `:174-176`/`:796-798` 只 `drop_nulls`；PE `:255`,`:258`,`:278`；Pure `:883-889`,`:937`；OLS `:195-198`/`:814-817` | Polars 输入下 s00 因子置 NaN：PE 多头组实测变为 `['s00','s09']`（挤掉 `s08`，组匹配误差 `0.0`），`x1_expo` 从 `-0.8302` 变 `-0.0145`；Pure 8/8 天 `_expo` 全变 `0.0`。单一日期暴露常数也会让**整个 run 崩溃**，不产出任何日期 |
| 6 | **`pinv(X^T X)` 平方条件数 + 默认 rcond 在近平共线时不稳定，且协方差共线性/行业哑变量无保护** | PE `:195-198`、Pure `:814-817` | 差分噪声 `1e-7` 的两列暴露：AP 斜率达 `±4.5e4`，与精确最小范数解差最大 `4,748`（PE）/`757`（Pure）；单暴露归因 `attr` 差最大 `6,052`/`947`，累计曲线 `{f}_cum_ret` 差达 `6.98e19` / `7.07e19` |
| 7 | **`corr_matrix` / `corr_df` 完全不含收益率，不是报告 §2.5 的 `f_k` 时间序列两两相关矩阵**：一个是「跨日堆叠的 z-score 暴露水平池化相关」，一个是「每日 alpha 与暴露的截面相关时间序列」 | Pure `:821-840`, `:986-989` | 把所有价格收益全部随机替换后，`corr_matrix` 与 `corr_df` 变化均为 **`0.0`**（而斜率序列相关变了 `0.3375`）；数值反例中 `corr_matrix[x1,x2] = +0.95`，而两列斜率的时间序列相关 = **`-0.9988`** |

附带静态核验事实：`F1–F4` **只改 `FactorAnalyzer.py`**，与本模块无关——隔离 venv 内已装 F1–F4 的 `Exposures.py` 与原 checkout **逐字节相同**（`diff` 一致，SHA256 同为 `6594338d…3842`），`APr_utils.py` 也相同，`FactorAnalyzer.py` 不同。上游自带测试 `tests/test_Exposures.py:95-96` 把 `res = pure`（对象本身）后断言 `assert not res.empty`，实测 `hasattr(PureExposures, "empty") == False`（且该测试从不调用 `pure.run()`），上游自身回归测试对本模块基本无有效覆盖。

---

## 1. 完全隔离环境与边界声明（必做项 1）

- **只读原 checkout**：未修改 `/Users/noasasme/Documents/workspace/github/AlphaPurify` 任何文件。所有运行均使用从该 checkout `git archive HEAD` 解包到独立 scratch 目录的源码副本（`git archive` 不含 `.git`），运行时 `PYTHONDONTWRITEBYTECODE=1` 且脚本首行 `sys.dont_write_bytecode = True`。
- **实际加载路径自证**：脚本 `sys.path.insert(0, <scratch>/ap_src)` 强制优先加载 scratch 副本，并断言 `E.__file__` 位于该目录下。正式运行 `E.__file__` = `<scratch>/ap_src/alphapurify/Exposures.py`，未误用 venv site-packages 里的安装版，也未在原 checkout 产生任何字节码（原 checkout 测后 `__pycache__` / `*.pyc` 计数 = **0**）。
- **原 checkout 前后状态核对（完全一致）**：
  - 基线文件 `ap_before_453.txt` 内容 = `ca5aa85553f343f66b864b5ea0387ecaeff2b6c5`、`qclocal`、`?? AGENTS.md`、`?? docs/`。
  - 本票结束后实测 `git rev-parse HEAD` = `ca5aa85553f343f66b864b5ea0387ecaeff2b6c5`、`git branch --show-current` = `qclocal`、`git status --porcelain` = `?? AGENTS.md` 与 `?? docs/`（仅原有未跟踪项），与基线 `diff` 完全一致。
- **venv 只读使用**：只读使用已有隔离 AP venv（`venv-454-ap/bin/python`），未向该 venv 或主仓 `.venv` 安装/修改任何包；`E.__file__` 与包版本均写入 `results.json.meta`。
- **零外部证券请求、零 PG 连接/写入、零 Holdout**：探针只用纯合成数据；脚本顶部 monkeypatch 禁用 `socket.socket.connect`、`connect_ex`、`socket.create_connection`（任何套接字连接直接抛 `RuntimeError`），全程 exit 0，证明未发生任何网络/PG 连接。不读取任何真实因子库、不触碰 Holdout。性能测试临时 Parquet 只写 scratch，测完即删除。

### 实测环境版本

| 项 | 值（来源：`results.json.meta`） |
|---|---|
| 机器 | Apple M5，10 逻辑核，16 GB（`17,179,869,184` B），`macOS-27.3-arm64-arm-64bit` |
| Python | 3.11.15（Clang 22.1.3） |
| Polars / pandas / numpy | `1.35.2` / `2.2.3` / `1.26.4`（符合 #403 锁定组合） |
| F1–F4 对本模块相关性 | **无**：venv 安装版 `Exposures.py` 与原 checkout 逐字节相同；`FactorAnalyzer.py` 不同（含 F1–F4），`APr_utils.py` 相同 |

---

## 2. 源码机制逐段核对（带精确 `文件:行号`）

### 2.1 入参与内部存储（纠正 brief/票面中的静态假设）

实测确认以下与 brief 中部分静态预期不同的事实（以 `Exposures.py` 全文件 1427 行源码与字符串计数为准）：

1. **入参转换**：`isinstance(base_df, pd.DataFrame)` 时 `pl.from_pandas(base_df)`，否则直接当 Polars DataFrame 使用（PE `Exposures.py:173-176`、Pure `:795-798`）。docstring（`:31`, `:641`）虽写「pd 或 pl」，但 `__init__` 类型注解写 `pd.DataFrame`。
2. **内部 `drop_nulls` 列集不含 `factor_name`**：`drop_nulls([trade_date_col, symbol_col, price_col] + exposure_cols)`（PE `:174/:176`、Pure `:796/:798`）——**`factor_name` 的 null 不在此处删除**；null 的 `factor` 到后面才删（PE `:255`/`:278`，Pure `:889`），而 **Polars 真 `NaN` 全程不被 `drop_nulls` 或 `is_not_null()` 删除**（仅 PE 无 `~is_nan()`）。
3. **列类型与 `td`**：随后 `pl.col(trade_date_col).cast(pl.Datetime)`（默认时间精度 `μs`）并按 `[symbol_col, trade_date_col]` 排序（PE `:177`、Pure `:799`）。`self.td = base_df[dt][1] - base_df[dt][0]`（PE `:178`、Pure `:800`）：取的是**整个排序表第 0 行和第 1 行的时间差**，不是市场日历最小间隔、也不是按日分组众数。若首 symbol 第 2 行缺失，`td` 就是它自身到下一存在行的间隔；若首 symbol 只有 1 行，第 1 行属于另一 symbol 且可能同时间戳，`td = 0`。
4. **没有 `_row_id`、没有 left-join 回原面板、没有内部行业哑变量编码、没有原生文件落盘**：
   - 全文件 `_row_id` 出现次数 = **0**，`write_parquet` / `to_csv` 调用次数 = **0**（`results.json.meta.source_static_counts` 实测计数）。
   - `run()` 仅把结果挂到实例属性：`PE.run()` 设置 `self.result_df`（`:402-403`），`Pure.run()` 设置 `self.result_df, self.corr_df, self.corr_matrix`（`:991-992`），**两者 `return` 值均为 `None`**（实测 `run_return_none=True`）。
   - 输出粒度是**每个 `trade_date` 一行**（截面已聚合掉股票维度），没有 `symbol` 列、没有 `_row_id` 列，也没有股票级归因输出可回连。
   - `_row_id` 是本项目 #405/#406 外部 wrapper 的行对齐约定，不是 AP 内部变量；AP 内部的行业 `get_dummies` 出现在 `alphapurify/APr_utils.py:1156-1158` 的 `preprocess_for_neutralization`（服务于中性化），**不被 `Exposures.py` 调用**。本报告在第 7 节用 wrapper 视角实测了「回连原面板/重复键/行序」的实际风险，在第 9.3 节列出若模拟桥接写盘时的 Parquet 文件清单与大小。
5. **参数校验缺失与绘图副作用（静态+实测）**：
   - PE 仅校验 `bins < 2` 抛 `ValueError`（`:185-186`，实测 `bins=1` 抛 `ValueError: bins must be >= 2, got 1`）。
   - 非法 `position` 走裸 `raise`（`:330-331`），实测抛 `RuntimeError: No active exception to reraise`。
   - `position` 取值语义：`rank(descending=True)` 下 `quantile=1` 是**因子值最高组**（`:258`, `:302`），`quantile=bins` 是**最低组**（`:282`, `:313`）。注意与 `FactorAnalyzer` 升序多腿口径相反（#399 与 AP 本地研究笔记亦指出两处分位编号语义相反）。
   - `fac_shift` 用 Python 真值判断 `if self.fac_shift:`（`:180`, `:802`）：`None` 与 `0` 等价；**负值不报错**，`fac_shift=-1` 会执行 `shift(-1)` 把**下一行未来因子**拉进当前行（实测证实，见 §5.2）。
   - `plot_*` 系列方法在 `return_fig=True` 时仍会先调用 `fig.show(...)`（如 `:1421-1427`），非无头批处理桥友好；`plot_correlations` 第 `:1279` 行硬编码 `self.corr_df.mean().drop('datetime')`——当 `trade_date_col` 不叫 `'datetime'` 时，`corr_df` 列名是传入名（如 `'dt'`），此处静态可见会 `KeyError`（静态结论，未在无头环境触发弹窗实测）。

### 2.2 `PortfolioExposures` 公式链（`:188-400`）

| 步骤 | 源码行号 | 精确数学表达（对 symbol `i` 在其**过滤后幸存行序列**中的行位置 `u`，标签时间戳 `t_u`） |
|---|---|---|
| 价格 0 处理 | `:203-208` | `p_u = null` 若原始 `price[u] == 0`，否则 `price[u]`；`price_fut[u]`（变量名误导）= `price[u−N]`（`N = rebalance_period`，按行号移位；若 `price[u−N]==0` 则置 null） |
| 收益 | `:210-215` | `y_{i,u} = fut_ret = price_fut[u]/price[u] − 1 = P_{i,u−N}/P_{i,u} − 1`；若 `== −1` 置 null。**是过去窗口终点为 `t_u` 的反比收益**，不是 forward return |
| 调仓日 | `:217-221` | 全局唯一日期升序 `all_dates`，取 `all_dates[::N]` 为 `rebalance_dates`，`rebalance_mask = (t_u ∈ rebalance_dates)` |
| 隔夜判定 | `:223-234` | `day_last_dt` = 同 `(symbol, date)` 组内最大时间戳；`target_dt = t_u + N·td`；`is_overnight = (target_dt > day_last_dt)` |
| `overnight` 过滤 | `:236-245` | `'on'`：`rebalance_mask`；`'off'`：`(~is_overnight) OR rebalance_mask`；`'only'`：`is_overnight OR rebalance_mask`；其他字符串：`mask` 未绑定，`:245` 抛 `UnboundLocalError`（实测确认） |
| 暴露标准化 | `:249-255` | 仅对 `exposure_cols` 按截面做 z-score：`z_{i,k} = (x_{i,k} − mean_t(x_k))/std_t(x_k)`（Polars `std()` 默认 `ddof=1`；`n<2` 时 std 为 null）。随后 `.drop_nulls([factor_name]+exposure_cols)`。**因子列本身不做 z-score** |
| 分位与样本数 | `:258-279` | `rank = factor.rank("average", descending=True)`（NaN 因子在 Polars 排第 1）；`n_stocks = pl.len()`；按 `[dt, rank]` 排序取 `pos_index`（0..n−1）；`quantile = min(bins, floor(pos_index·bins/n_stocks) + 1)`；`:278` 只过滤 `is_not_null()`（**保留 NaN 因子**）；**最后才 `:279` `.drop_nulls(["fut_ret"])`**（只去 null 不去 NaN） |
| 组合暴露 `f_expo` | `:281-329` | `'l'`：对 `quantile==1` 组求 `mean(z_k)`；`'s'`：对 `quantile==bins` 组求 `mean(−z_k)`（`:314-320` 的 `when.then(-f)` 因已预过滤该组而全部取负）；`'ls'`：把 `q==1` 与 `q==bins` 合并成一组，组内 `q==bins` 取 `−z`、其余取 `+z`，再对合并样本统一求算术平均——即 `(Σ_{q1} z + Σ_{qb} (−z)) / (n_{q1}+n_{qb})`，**不是两个组均值的差**（两组人数不等时权重偏离 `1/n1` 与 `−1/n2`，人数相等时也只是 `0.5·(mean_L − mean_S)`） |
| 截面 OLS | `:189-200`, `:333-345` | 在每个调仓日对 `df`（已丢 `fut_ret=null` 的行）回归 `y ~ 1 + z_1..z_K`：`β = pinv(X^T X) @ (X^T y)`（默认 `rcond=1e-15` 作用于 `X^T X`），列名 `intercept, x1..xK` |
| 连接与填零 | `:347-353` | `mean_df` 与 `beta_df` 按日期 `inner` join，然后**对整张表 `.fill_null(0).fill_nan(0)`**（把可能产生的 NaN `_expo`、NaN β 全部抹成 0） |
| 归因与净值 | `:354-399` | `{f}_attr = {f}_expo · {f}`；`{f}_cum_ret = cumprod(1 + {f}_attr) − 1`（**对每一项暴露归因单独复利，数学上不能把各 `_cum_ret` 相加还原总收益**）；`intercept_cum_ret = cumprod(1+intercept) − 1`；`portfolio_ret = intercept + Σ_k {k}_attr`；`portfolio_cum_ret = cumprod(1 + portfolio_ret) − 1` |

补充：由于 `Σ w_i = 1` 的等权组合其模型拟合收益应为 `intercept + Σ_k mean_P(z_k)·β_k = mean_{i∈P} ŷ_i`，AP 的 `intercept + Σ f_expo β` 确实等于**分组子集的平均拟合值**，但真实组合收益是 `mean_{i∈P} y_i = mean_{i∈P} ŷ_i + mean_{i∈P} e_i`，被省略的 `mean e_i` 加上 `y` 本身是反向过去收益，使 `portfolio_ret` 与真实持仓收益相差巨大（§4.3 实测）。对 `'ls'`，真正多空价差（多头均值减空头均值）的拟合收益中 `intercept` 本应抵消为 `0`，AP 却仍加了 `+1·intercept`；对 `'s'`（空头），若权重定义为空头 `-1/n`，截距项符号应为负或按资金权重计算，AP 统一加了 `+intercept`。

### 2.3 `PureExposures` 公式链（`:807-989`）

| 步骤 | 源码行号 | 精确数学表达（注意与 PE 的差异） |
|---|---|---|
| 收益 | `:844-856` | **固定 `shift(1)`**（没有 `rebalance_period` 参数）：`price_fut[u] = price[u−1]`（0→null），`fut_ret = P_{u−1}/P_u − 1`（`−1`→null）。同样方向反、窗口在过去 |
| 隔夜 | `:858-881` | `target_dt = t_u + 1·td`；`is_overnight = target_dt > day_last_dt`。**只有 `'off'`（过滤 `~is_overnight`）和 `'only'`（过滤 `is_overnight`）两个分支，没有 `rebalance_mask`**；`'on'` 以及**任何非法字符串**都不进分支、静默保留全部行 |
| 标准化与丢行 | `:883-889` | 对 `exposure_cols + [factor_name]` 全部按截面 z-score（`ddof=1`），然后 `.drop_nulls([factor]+exposures)`（首 `fac_shift` 个 shift 后 null 行在此被删）。**全程没有 `.drop_nulls(["fut_ret"])`** |
| 权重 `weight` | `:892-897` | `w_{i} = z_{f,i} / Σ_j |z_{f,j}|`。因同截面 `std_f > 0` 可在分子分母约掉，实际等于 `(f_i − mean f)/Σ_j|f_j − mean f|`——是**去均值后**的 L1 归一因子权重（docstring `:704` 写 `factor_i/Σ|factor_i|` 漏写了去均值），满足 `Σ w_i ≈ 0`、美元中性 |
| 组合暴露 | `:899-915` | `{f}_expo = Σ_i w_i · z_{i,k}`（用 z-score 后的暴露加权，不是原始暴露加权） |
| 截面 OLS（含 null y） | `:808-819`, `:917-929` | 对每个日期 `df.group_by(dt)` 全部行回归 `y ~ 1 + z`（**包含 `fut_ret=null` 的行**）：`y.to_numpy()` 把 null 变 `np.nan`，`X^T y` 出现 NaN，经稠密 `pinv(X^T X)` 矩阵乘后 `β` 全部变 NaN（IEEE `0*NaN=NaN`） |
| 填零 | `:931-938` | `inner` join 后 `fill_null(0).fill_nan(0)`：把上述全 NaN 的 `intercept` 与所有 `β` **静默替换为 `0.0`**（`_expo` 若因 NaN 污染也是 NaN 同样被填 0） |
| 归因列 | `:939-984` | `{f}_attr`、`{f}_cum_ret` 同 PE；**`Alpha` = `cumprod(1+intercept) − 1`**（`:962-969`）；**`portfolio_ret = intercept + Σ {f}_attr`**（`:971-976`）；**组合累计收益列名叫 `f"{factor_name}_cum_ret"`**（`:977-983`，例如 `fac_cum_ret`，并不叫 `portfolio_cum_ret`）——名字像是「该因子的纯因子累计收益」，实际是含 `intercept` 的 `portfolio_ret` 复利曲线，极易误用 |
| `corr_df` | `:821-840`, `:986-988` | 输入是 z-score 后、`:889` `drop_nulls` 后的 `df`（含 `fut_ret` 为 null 的行，不含价格/收益列）：转 pandas 后 `groupby(date).corr()`，取 `.xs(factor_name, level=1)` 再 `drop(columns=[factor_name]).reset_index()`。输出 pandas DataFrame，列为 `[trade_date_col] + exposure_cols`，每行是**当日截面** `corr_i(fac, x_j)` 时间序列，**含 NaN 时不填 0**（与 `result_df` 不同） |
| `corr_matrix` | `:821-840` | 同一 z-score 后 `df` 丢弃日期列后做 pandas `.corr()`：把**所有日期堆叠在一起**的 z-score 因子与暴露做池化 Pearson 相关，形状 `(K+1)×(K+1)`，列/索引 = `[factor_name] + exposure_cols`（含 alpha 因子自身） |

---

## 3. 独立参考模拟器与数学对应关系

### 3.1 独立性保证与线性代数自检

`ref_model.py` 只用标准库 `fractions.Fraction`、`decimal.Decimal`（`prec=60`）、`datetime`：
- 输入价格/暴露/因子 float 通过 `Fraction(x)` 转为该 IEEE 双精度值的**精确二进分数**，不经过任何浮点均值/求和近似；收益、因子去均值 L1 权重、分箱 `floor(pos*bins/n)`、复利累乘 `∏(1+r)` 均为精确 `Fraction` 或高精度 `Decimal` 运算。
- `z-score` 的 `ddof=1` 方差用精确 `Fraction` 计算，`sqrt` 用 60 位 `Decimal.sqrt()`。
- 最小二乘最小范数解从零实现：对 `X` 做带部分主元选择的 `Decimal` RREF（容差 `1e-30`，用于 z-score 后 O(1) 量级矩阵，区分精确共线残差 `~1e-58` 与真实近共线 `1e-7`），取独立列 `B` 解 `B^T B` 的 Gauss-Jordan 逆得到特解 `β_part`，再从 RREF 构造精确零空间基 `N`，投影 `β_min = β_part − N^T(NN^T)^{-1}Nβ_part`。
- **自检**（在探针里用 numpy `lstsq` 验证参考实现本身，不反向参与参考值计算）：20 组随机矩阵（10 组满秩 float、10 组精确整数共线 `col4 = 2·col0 − col1`）下，参考 `ols_min_norm` 与 `np.linalg.lstsq(..., rcond=None)` 的最大系数误差 = **`3.886e-16`**（容差 `1e-10`，PASS）。
- 对 Pure 中「某日 `y` 含 `fut_ret` null」的建模：显式将该日参考 `β` 置 0（对应 IEEE NaN 传播 + AP `:937 fill_nan(0)`），然后由参考自己完成 join、`_expo`、`_attr`、复利与字段名映射。这一路径在 `price=0` 与正常日线首日的对拍中均被 AP 实测验证到 `~1e-16`。

### 3.2 参考公式 ↔ AP 源码对应表

| 参考模块函数/变量 | AP 对应位置 | 对应说明 |
|---|---|---|
| `_prepare_base` 中 `drop_nulls` 与 `(sym, dt)` 排序 | PE `:173-177`、Pure `:795-799` | 参考接收显式 `None`（Polars null），删除 `[dt, sym, price] + exposure_cols` 含 null 的行；不删 `factor` null（与 AP init 一致） |
| `td_us = clean[1].dt − clean[0].dt` | PE `:178`、Pure `:800` | 排序后前两行整数微秒差 |
| `if fac_shift:` 分支内按 symbol `src = u − k` 取值并覆盖 `fac`/`expo` | PE `:180-183`、Pure `:802-805` | 模拟按**删 null 后的行位置**移位，覆盖因子与暴露，价格不动；`src` 越界置 null |
| `_fut_ret_list(by_sym, N)` | PE `:203-215`（`N=rebalance_period`）、Pure `:844-856`（`N=1`） | `P_{u−N}/P_u − 1`，价格 0 或缺失 → null，`==−1` → null |
| `_day_last_map`、`target_dt`、`is_overnight`、三种 `overnight` 分支 | PE `:223-245`、Pure `:858-881` | 严格按 PE 的 `OR rebalance_mask` 与 Pure 的无 union、仅两分支差异实现 |
| `zscore` + `:255` / `:889` `drop_nulls` 的先后顺序 | PE `:249-255`、Pure `:883-889` | **先**在当次过滤后截面上算均值/std，**再**删因子或暴露为 null 的行（当 shift 引入因子 null 时，留下的 z 列均值不再严格为 0） |
| PE `n_stocks`、`quantile` 公式与 `:279` `drop_nulls("fut_ret")` | PE `:258-279` | 分箱分母含后续被 `:279` 删掉的 `fut_ret=null` 股票 |
| `ols_min_norm(X, y)`（PE 只用非 null `fut_ret` 行；Pure 含 null 行遇 null 即置全 0） | PE `:189-200`,`:334-339`；Pure `:808-819`,`:918-923` | 对比 OLS 数学最小范数真值与 AP `pinv(X^T X)` 数值解 |
| `mean_rows`（PE 三种 position）、`weight`（Pure） | PE `:281-329`、Pure `:892-915` | 见 §2.2/2.3 公式；精确 `Fraction` 求均值/加权和 |
| `inner` join + `fill 0` + `_attr` / `_cum_ret` / `portfolio_ret` / `Alpha` / `intercept_cum_ret` / `{factor}_cum_ret` | PE `:347-399`、Pure `:931-984` | 逐项列名映射一致（Pure 用 `{factor_name}_cum_ret` 作为组合累计净值列名） |
| `pearson`（`corr_df` 逐日截面、参考 z 值池化 `corr_matrix`） | Pure `:821-840`, `:986-988` | `corr_matrix` 参考使用 z-score 后值池化（修正了初版参考误用原值池化导致的 `0.0022` 差，修正后误差降至 `6.25e-17`） |

---

## 4. 手算对拍结果与真实收益偏离（必做项 2 前半）

### 4.1 正常/参数覆盖基线与盘中对拍表（容差统一 `tol = 1e-12`）

样本：纯合成确定性整数/半整数面板。日线：12 股 × 15 个工作日（`2024-01-01` 起），3 个独立暴露列 `x1,x2,x3`（截面方差非零、无共线），因子值每日为固定置换 `(i+3t) mod 12`（截面内严格无并列），价格正整数。盘中：12 股 × 5 工作日 × 每日 8 根 30 分钟 bar（10:00–13:30），共 40 个时间戳。

**「PASS」含义**：AP `result_df` 的全部行日期集合与顺序与参考完全一致，且**全部数值列**（含 `dt` 之外的所有 `_expo`、回归斜率 `{f}`、`intercept`、`_attr`、`_cum_ret`、`intercept_cum_ret`/`Alpha`、`portfolio_ret`、`portfolio_cum_ret`/`{factor}_cum_ret`）与独立参考最大绝对差 ≤ `1e-12`。换言之，我们准确掌握了 AP 每一行公式（包括它的错误口径）。

| 配置标签（实际参数） | AP 输出行数 | 全列实测最大绝对误差 | 容差判定 |
|---|---|---|---|
| `pe_daily_l`（PE `position='l', bins=5, rebalance_period=1, overnight='on', fac_shift=None`） | 14 | 3.331e-16 | PASS |
| `pe_daily_s`（`'s'`，其余同默认） | 14 | 4.042e-16 | PASS |
| `pe_daily_ls`（`'ls'`，其余同默认） | 14 | 4.302e-16 | PASS |
| `pe_daily_ls_rp2_fs1`（PE `'ls', bins=4, rebalance_period=2, fac_shift=1`） | 7 | 2.220e-16 | PASS |
| `pe_daily_l_rp3_fs2`（PE `'l', bins=4, rebalance_period=3, fac_shift=2`） | 4 | 1.665e-16 | PASS |
| `pe_daily_s_fs2`（PE `'s', bins=5, rebalance_period=1, fac_shift=2`） | 13 | 4.580e-16 | PASS |
| `pure_daily_on`（Pure `overnight='on', fac_shift=None`） | 15（含首日伪 0 行） | 1.017e-15 | PASS |
| `pure_daily_fs1`（Pure `fac_shift=1`） | 14（首日因子 shift 为 null 被删） | 7.910e-16 | PASS |
| `pure_daily_fs2`（Pure `fac_shift=2`） | 13 | 6.297e-16 | PASS |
| `pe_intra_rp1_on`（盘中 PE `'l', rp=1, on`） | 39 | 4.025e-16 | PASS |
| `pe_intra_rp1_off`（盘中 PE `'l', rp=1, off`） | 39 | 4.025e-16 | PASS |
| `pe_intra_rp1_only`（盘中 PE `'l', rp=1, only`） | 39 | 4.025e-16 | PASS |
| `pe_intra_rp2_ls_off`（盘中 PE `'ls', rp=2, off`） | 33 | 6.219e-16 | PASS |
| `pure_intra_off`（盘中 Pure `overnight='off'`） | 35 | 7.008e-16 | PASS |
| `pure_intra_only`（盘中 Pure `overnight='only'`） | 5 | 8.361e-16 | PASS |

**汇总**：15 组配置全 PASS，整体最大绝对误差 **`1.016547956922409e-15`**（约 4.6 倍 float64 机器精度），容差 `1e-12`。所有配置 `run()` 返回 `None`。

Pure 的相关输出也与参考独立 `pearson` 完全一致：
- `corr_df`：形状 `[T_out, 4]`（列 `['dt','x1','x2','x3']`，**不含** `fac` 自身列），最大误差 `2.220e-16`（三组分别为 `2.22e-16 / 2.22e-16 / 2.22e-16`）。
- `corr_matrix`：形状 `[4, 4]`，列/索引 `['fac','x1','x2','x3']`，最大误差 `8.52e-17 / 7.29e-17 / 1.04e-16`（三组，均 < `1e-12`）。

### 4.2 精确共线暴露（`xcol = 2·x1`）对拍

- 构造整数 `x1` 的精确倍数 `xcol = 2·x1`（z-score 后两列完全相同），OLS 秩亏 1：
  - PE（`x1,x2,xcol` 三列）：AP 正常跑完不崩溃，`pinv(X^T X)` 给出两列对称拆分的系数（`mean|β_{x1} − β_{xcol}| = 2.83e-17`，`|β|` 最大仅 `0.0218`，正常水平），与**最小范数真值**全列最大差 **`2.776e-16`**（tol `1e-12`，PASS）。
  - Pure：同样与最小范数参考全列最大差 **`3.591e-16`**（PASS）。
- 解释：`pinv(X^T X)` 在小特征值尚未低于默认 `rcond=1e-15·λ_max` 或恰好被截断的对称共线情形下近似了最小范数解，因此**精确共线本身不一定产生可见误差**；但非唯一 β 的个体系数只是无穷多等价解之一（若两列暴露尺度不同或组合暴露向量偏离行空间，个体 `_expo·β` 归因就会随伪逆截断变化），真正危险的是下一节的**近共线**与常数/缺失边界。

### 4.3 AP 输出的「收益/归因」与真实经济含义的定量差距

上述 PASS 证明的是「AP 忠实执行了它自己的公式」，但 AP 自己的公式不等于组合收益归因：

| 对照项 | 定义（独立纯 Python `Fraction` 手算） | 实测差距（样本条件见 §4.1） |
|---|---|---|
| PE `portfolio_ret` vs **同一窗口、同一持仓成员的真实组内平均 `y`** | 对 `'l'` 取 `mean_{i∈q1}(y_i)`，对 `'s'` 取 `-mean_{i∈qb}(y_i)`，对 `'ls'` 取真实多空差 `mean_{q1} y − mean_{qb} y` | 单期最大绝对差：`pe_daily_l` = **`0.03923`**，`pe_daily_s` = **`0.09040`**，`pe_daily_ls` = **`0.10842`**，`pe_daily_ls_rp2_fs1` = `0.10957`，`pe_daily_s_fs2` = `0.07764`。差距来自截面残差均值 + `'ls'` 多空组权/截距错误 |
| Pure `intercept` vs **当期全截面 `mean(y)`** | 在 14 个非退化 OLS 日上手算 `mean_i(P_{i,t−1}/P_{i,t} − 1)` | 最大绝对差 **`2.08e-17`**（几乎逐位相等）：`intercept` 就是全截面等权均值收益，**`Alpha` 列是这个均值的复利净值，不是 alpha** |
| Pure `portfolio_ret` vs **同窗口真实因子加权组合收益 `Σ w_i y_i`** | 用 Pure 自己的 `weight` 与 AP 自己的 `y` 直接求加权和（理论自融资组合不应含 `intercept`，且线性拟合差为 `Σ w_i e_i`） | 单期最大绝对差 **`0.05446`**（5.45 个百分点） |
| 首日伪收益行 | 日线下 Pure `result_df` 首行（`2024-01-01`） | `intercept=0.0`、`portfolio_ret=0.0`，但 `x1_expo = -0.30246`（非零真实暴露）；该日不产生任何收益，却被写入净值序列起点 |
| 组合累计收益列名误导 | `Pure.result_df['fac_cum_ret']` | 它复利的是 `intercept + Σ expo·β`（终值 `-0.21826`），而 `Alpha` 复利的是截面等权均值（终值 `-0.19279`）。该列名极易被误当作「alpha 因子的纯因子累计收益」 |

---

## 5. 时间对齐实测：`fac_shift`、`overnight` 与 #399 对照（必做项 2 时间对齐）

### 5.1 `price_col ∈ {'open','close'}` 与 `fac_shift ∈ {None,0,1,2}` 的真实映射

测试面板：6 股 × 10 工作日（`2024-03-01` 起，交易日简记为 `d0=03-01, d1=03-04, d2=03-05, …`），`open` 与 `close` 取值不同（非比例），因子每天交替变换排序以暴露 lag 漂移。以下结果对 PE 和 Pure 均通过与参考模拟 `tol=1e-12` 对拍（`pe_ref_max_err` / `pure_ref_max_err` 全在 `2.36e-16 ~ 4.85e-16`）：

| `price_col` | `fac_shift` | PE 行数 / 首个标签日 | Pure 行数 / 首个标签日 | 行 `t_u`（标签日 `d_u`）上的因子/暴露来源 | 行 `t_u` 的 `fut_ret` 真实价格窗口与算式（`rp=1`） |
|---|---|---|---|---|---|
| `open` 或 `close` | `None` | 9 / `03-04` (`d1`) | 10 / `03-01` (`d0`) | 原始 `d_u` 因子（未移位） | `P[d_{u−1}] / P[d_u] − 1`（从 `d_{u−1}` 到 `d_u` 的**过去**价格段，且取旧价做分子） |
| `open` 或 `close` | `0` | 9 / `03-04` | 10 / `03-01` | 与 `None` 完全相同（`if self.fac_shift:` 跳过） | 同上（PE/Pure 与 `None` 结果逐值 `0.0` 差） |
| `open` 或 `close` | `1` | 9 / `03-04` | 9 / `03-04`（首日 shift 后 null 被删） | `d_{u−1}`（上一幸存行日期）因子与暴露 | 仍为 `P[d_{u−1}] / P[d_u] − 1`（标签日仍是 `d_u`，区间右端就是 `d_u`） |
| `open` 或 `close` | `2` | 8 / `03-05` (`d2`) | 8 / `03-05` | `d_{u−2}` 因子与暴露 | 仍为 `P[d_{u−1}] / P[d_u] − 1`（`shift` 步长与 `fut_ret` 的 `shift` 步长相互独立） |

`PE` 各配置末行标签均为 `2024-03-14`（最后交易日，因为 AP 取的是 `P_{u−1}` 不依赖未来价格，所以末日反而有值；末日标签并不像 #399 `FactorAnalyzer` 那样变成 `NaT`）。

**以 `s0` 为例的逐行溯源与脉冲数字**（`results.json.sections.time_alignment.mapping_table[*].sample_rows_s0`，误差 0 级对拍验证）：

| `price_col` | `fac_shift` | 输出标签日 | s0 因子/暴露来源日期 | `fut_ret` 分子价格日 | `fut_ret` 分母价格日 | s0 的 AP `fut_ret` 数值 |
|---|---|---|---|---|---|---|
| `close` | `0`（=`None`） | `2024-03-04` | `2024-03-04`（标签当日！） | `2024-03-01` | `2024-03-04` | `−0.03791469`（精确分数 `−8/211`） |
| `close` | `1` | `2024-03-04` | `2024-03-01`（前一日） | `2024-03-01` | `2024-03-04` | `−0.03791469`（`−8/211`） |
| `close` | `2` | `2024-03-05` | `2024-03-01`（前两日） | `2024-03-04` | `2024-03-05` | `−0.03652968` |
| `open` | `0` | `2024-03-04` | `2024-03-04` | `2024-03-01`（open） | `2024-03-04`（open） | `−0.03381643` |
| `open` | `1` | `2024-03-04` | `2024-03-01` | `2024-03-01`（open） | `2024-03-04`（open） | `−0.03381643` |
| `open` | `2` | `2024-03-05` | `2024-03-01` | `2024-03-04`（open） | `2024-03-05`（open） | `−0.03271028` |

**脉冲价格判例**：上表 `close` 行里，s0 的真实收盘价从 `2024-03-01` 的 `203` 涨到 `2024-03-04` 的 `211`（真实涨幅 `211/203 − 1 = +8/203 = +0.03940887`）。AP 在标签 `2024-03-04` 上使用的「fut_ret」是 `203/211 − 1 = −8/211 = −0.03791469`——**上涨记成负收益、数值取了倒数比例减一，且标签日就是该过去收益的实现日而非未来持有期结束日**（日内 open 面板同样如此：`open` 从 `03-01` 到 `03-04` 上涨时也给出负值 `−0.033816`）。

**是否存在未来函数 / 日期标签偏移（明确判定）**：
1. **收益窗口本身严格在过去**：对任意 `fac_shift ≥ 0`，行 `t_u` 的收益分子分母价格时间戳均 `≤` 标签时间戳 `t_u`，标签就是价格区间右端（没有 `FactorAnalyzer` 那种 `trade_date.shift(-1)` 到下一日、或末行 `NaT` 的标签前移）。**因此如果把 AP `portfolio_ret` 当成「标签日收盘后买入才能赚到的未来收益」来对齐到下一期持仓，会把已实现的历史收益错当成未来预测表现（口径错位一整期）**；并且收益数值方向反了（`P_{旧}/P_{新}−1`）。
2. **`fac_shift=None/0` 时存在截面信号与收益窗口重叠的口径性未来函数**：`d_u` 当根 bar 结束才知道的因子/暴露，被用来解释从 `d_{u−1}` 到 `d_u` 的同段价格变化。若按 docstring 把它解释为「预测未来收益」，是用期末已知信号解释已发生的历史行情。
3. **`fac_shift=1`（完整日历 `close` 面板）**：时间因果方向变成「`t−1` 行时点的因子 → 解释 `[t−1, t]` 段价格变化」，时间先后顺序本身不构成向前看（`t` 标签恰为区间右端），但收益算式仍是反比 `P_{t−1}/P_t − 1` 而非 `P_t/P_{t−1} − 1`。**若 `price_col='open'` 且行时间戳是日级 `00:00:00` 或当日开盘时刻，`fac_shift=1` 也只是用 `t−1` 行因子去解释 `open[t−1]→open[t]` 的反比**，与 #399 的开盘成交口径完全不同。
4. **与 #399 `FactorAnalyzer` `price_col='open', fac_shift=1` 结论的区别**（#399 固定 commit `541a465` 报告 §4.3/§4.4）：
   - `FactorAnalyzer`：`FactorAnalyzer.py:220` 仅 shift 因子；`:565-571` `price_fut = price.shift(-1)`，`fut_ret = P_{u+1}/P_u − 1`（**正确方向的前向收益**）；`:1063` 将 `trade_date` 标签 `shift(-1)` 移到下一行日期。因此 `price_col=open, fac_shift=1` 对应「`t−1` 收盘信号 → `t` 日 open 建仓 → 赚 `open[t]→open[t+1]` 的真实正向价差，标签贴在 `t+1` open 日」（无未来函数、末行标签 `NaT`）。
   - `Exposures` 两类：`:205-211` / `:846-852` 写的是 `shift(+period)` 和 `price_fut/price − 1`（**负号移位与反向比值双错**），输出标签 `trade_date` 不做 shift，同时移位覆盖 `factor` 与全部 `exposure_cols`（`:181-182`, `:803-804`），且 PE/Pure 行数与首日删除规则还不一样。**不能把 #399 对 `FactorAnalyzer` 的时间对齐结论外推到 `Exposures`。**

### 5.2 `fac_shift=-1` 未来因子泄露（实测）

`PortfolioExposures(..., fac_shift=-1)` 正常跑完不报错。对 `s0`，`base_df` 前 3 行的 `fac` = `[104.0, 8.0, 112.0]`，而原始 `fac` 前 3 行 = `[0.0, 104.0, 8.0]`——第 0 行直接拿到了原始第 1 行（**未来一天**）的因子值。`proves_row_u_gets_raw_factor_u_plus_1 = True`（`Exposures.py:180` 未限制 `fac_shift ≥ 0`）。

### 5.3 `overnight` 三种模式与 `td` 脆弱性

**(a) 日线面板（每日 1 根 00:00 时间戳 bar）**：`target_dt = t + N·td > day_last_dt = t` 恒成立，所以 **`is_overnight` 对所有行全为 `True`**。

| 类与参数 | `'on'` | `'off'` | `'only'` | 非法 `'bogus'` |
|---|---|---|---|---|
| PE `rp=1` | 14 行（日期 `d1..d14`） | 14 行，与 `'on'` **逐值最大差 `0.0`**、日期全等 | 14 行（与 `'on'` 同值，`results.json` 三配置 `max_err` 相同且手算一致） | `UnboundLocalError`（`mask` 未定义） |
| PE `rp=2` | 7 行（`all_dates[::2]` 剔除首日 null） | 7 行，与 `'on'` **逐值最大差 `0.0`** | **13 行**（`is_overnight` 恒真导致 union 退化为全部日期，不再按调仓日抽样） | `UnboundLocalError` |
| Pure | 15 行（含首日 `portfolio_ret=0`） | **抛 `SchemaError`**：`join keys don't match ... dt: datetime[μs] on left ... dt: null on right`（过滤后 0 行 → `betas=[]` → `pl.DataFrame` 空列类型为 Null → join 失败） | 15 行，与 `'on'` 最大差 `0.0`（Pure 日线所有 bar 都被判为 overnight） | **15 行，与 `'on'` 最大差 `0.0`**（非法值静默当 `'on'`） |

**(b) 30 分钟盘中面板（8 bars/日 × 5 日 × 6 股，`10:00` 到 `13:30`，间隔 30 分钟）与 `td` 污染**：

| 场景 | `self.td` | Pure `'off'` 行数 | Pure `'only'` 行数 | PE `rp=1` 行数（`on/off/only`） | PE `rp=2` 行数（`on/off/only`） | 解释 |
|---|---|---|---|---|---|---|
| 完整 30 分钟网格（基线） | 30 min（`1.8e9 μs`） | 35（每日 7 根非隔夜 bar） | 5（每日仅 13:30 那根跨日 bar） | 39 / 39 / 39（`rp=1` 时 `rebalance_mask` 全真，`off`/`only` 又被 union 成全真，三者日线下同样等价） | — | `'off'`/`'only'` 在这里按预期分开（对纯日内模拟还可，但 `y` 仍是 `P_{u−1}/P_u−1` 反向比值） |
| 首 symbol `s0` 在首日 `10:30` **缺一行**（停牌/缺 bar） | **60 min**（`3.6e9 μs`） | **30**（错删 5 个非隔夜时间戳） | **10**（每日错判 2 根为隔夜） | — | — | `td` 被首 symbol 缺口放大一倍，`target_dt = t + 1h` 从 13:00 起就算隔夜；同时 `s0` 在 11:00 的 `price.shift(1)` 跨缺口取到 10:00 价格，个股收益持有期变为 60 分钟而其他股为 30 分钟 |
| 首 symbol `s0` **总共只有 1 行** | **0**（`row[1]` 是下一股票同时间戳） | **40**（过滤完全失效，隔夜 bar 全保留） | **抛 `SchemaError`**（`is_overnight` 全 False → 0 行） | — | — | `td=0` 时 `target_dt = t`，`t > t` 全 False |
| 基线面板 `rp=2` PE | 30 min | — | — | 上格为 rp=1 | **19 / 33 / 24** | `'off'` 不是纯日内，而是**在调仓日之外额外混入 14 个非调仓日期的 2-bar 收益**（与 `'on'` 共同日期上的值相同，但多出 14 个重叠收益日期）；`'only'` 是 `is_overnight OR rebalance_mask` 的并集（24 个），不是纯隔夜 |

参数非法值补充实测：`PE overnight='bogus'` 在 `:245` `df.filter(mask)` 抛 `UnboundLocalError: cannot access local variable 'mask'...`；`PE position='bad'` 抛 `RuntimeError: No active exception to reraise`；`bins=1` 在 `__init__` 抛 `ValueError`。

---

## 6. `null`/`NaN`、缺价/零价、分母与行数影响（必做项 2 缺失边界）

### 6.1 `null` 暴露行在 `__init__` 提前删除对分母、`shift` 与持有窗口的影响

样本：10 股 × 10 工作日（`2024-04-01` 起），将 `(s03, day2=04-03)` 的 `x1` 设为 Polars 真 `null`（`None`），其余无缺失，PE `bins=5, position='l'`：

- **行数影响**：输入 `100` 行，`self.base_df` 在 `__init__` 即变 **`99` 行**（删 1 行）。因子 `(i+4t) mod 10` 每日唯一，z-score 样本与分箱横截面在 `day2` 永久少了 `s03`。
- **收益窗口被压缩行序跨期**：`s03` 在 `day3 = 04-04` 的 `price.shift(1)` 取到**幸存的前一行 `04-02`** 价格（而不是 `04-03`）——`04-03` 整日被抽掉后，`s03` 在标签 `04-04` 的 `fut_ret` 变成 **`04-02 → 04-04` 的 2 日反比价格变化**，而同一天其他股票的 `fut_ret` 是 `04-03 → 04-04` 的 1 日变化（混周期截面回归）。AP 输出与独立参考全列最大误差 **`7.286e-16`**（PASS），直接证实该混周期数值确实进入了回归。
- **停牌/整行缺失同理**：若股票因停牌整行缺失 3 天，`shift(N)` 与 `shift(fac_shift)` 都按**股票幸存行序号**移动 N 行，不是市场日历第 N 个交易日，跨缺口收益被记在一个 bar 上。
- **`fac_shift=1` 跳过被删 null 行**：`fac_shift=1` 时，`s03` 在 `04-04`（day3）上的移位因子实测为 **`7.0`**——等于 `s03` 在 **`day1 (04-02)` 的原始因子 `7.0`**，而**不是 `day2 (04-03)` 原始因子 `1.0`**（该行已在 init 被删）。`proves_shift_skips_dropped_row = True`。这意味着 wrapper 若在调 AP 前先删缺失行，或在 AP 内发生 init `drop_nulls`，`fac_shift` 的「滞后天数」就不再是交易日天数。

### 6.2 `price == 0` / `fut_ret = null` 对分母、权重和与组合值的影响

样本：10 股 × 10 日，`s09` 因子恒最大（`bins=5` 时计划多头组 `quantile=1` 恒为 `{s08, s09}` 共 2 只），在 `day2 = 04-03` 设 `s09` 价格为 `0.0`。源码 `:204` 把当前价 0 变 null、`:205-207` 把下一期 lag 价为 0 也置 null，因此 `s09` 在 `day2`（分母价为 null）与 `day3 = 04-04`（分子 `price_fut` 为 0→null）两天 `fut_ret` 均为 null。实测：

| 指标 | `PortfolioExposures` 实测 | `PureExposures` 实测 |
|---|---|---|
| 输出日期行数 | 9 行 | 10 行 |
| `day3` 分箱分母 `n_stocks`（`:259`） | **10**（仍含 `s09`，因分箱在丢 `fut_ret` null 之前） | 不适用（无分位）；`weight` 分母 `Σ|z_fac|` 计算仍含 `s09` 的当日权重 |
| `day3` 实际进入 OLS 的行数 | **9**（`:279` 把 `s09` 的 null `fut_ret` 删掉） | 10（`s09` 的 null `fut_ret` 行**未删**，进入 `y`） |
| `day3` 计划 q1 成员 vs 实际用于 `mean_df` 的 q1 成员 | 计划 `['s08','s09']`（2 只）→ 实际 **`['s08']`（仅 1 只！）** | 权重仍按含 `s09` 的截面归一，但 `day3` 全部斜率与 `portfolio_ret` 变 0 |
| `f_expo` 与收益表现 | AP `{f}_expo` 变成**单票 z-score** 而非 2 票均值；输出与参考模拟最大误差 **`4.13e-16`**（PASS，证明确是分箱分母 10、实际样本 9 的混合机制） | 全部斜率为 0 的日期 = **`['2024-04-01', '2024-04-03', '2024-04-04']`**（首日 + `s09` 价格 0 影响的 2 天）；`day2` 与 `day3` 的 `x1_expo` 非零（`-0.01391`、`-0.33284`），但 `portfolio_ret` 均为 **`0.0`**，`Alpha` 在这些日不变；与参考误差 **`1.80e-16`**（PASS） |
| 组合权重和/分母含义 | 等权组合实际持有权重和仍归一到 `1/n_{q1实际}`（1 只时 100% 集中单票），但分箱名额是按 10 只算的 | `Σ w_i ≈ 0` 按 10 只截面算（`weight` 只依赖因子与暴露非空，不看 `fut_ret` 是否存在），即**无未来价格可交易的样本仍占用了组合多空权重额度**，而收益项却被整体清零 |

**结论**：`PureExposures` 的「截面个股缺一日收益 → 当日整组回归斜率与组合收益被静默改成 0」是确定性、可精确复现的数学后果（不是偶发 NaN 警告），输出表面干净无任何 NaN 报警；`PortfolioExposures` 则出现「分箱分母 N=10、实际回归与持仓 N=9、多头组从 2 只变 1 只」的分母/名额错位。

### 6.3 `NaN` 转换路径与 Polars 输入下的 NaN 灾难（衔接 #454）

**转换实测表**（`polars==1.35.2`、`pandas==2.2.3`、`pyarrow` 同锁环境）：

| 写入/转换路径 | 读回后 `null_count` | 读回后 `nan_count` |
|---|---|---|
| `pl.from_pandas`（pandas float 列含 `np.nan`，Polars 默认 `nan_to_null=True`） | 1 | 0 |
| `pandas.DataFrame.to_parquet` 后 `pl.read_parquet`（pyarrow 把 pandas NaN 写为 Parquet null） | 1 | 0 |
| **Polars 原生 `write_parquet` 写含 `NaN` 的浮点列 → `pl.read_parquet`**（Arrow/Parquet 浮点 NaN 与 null 本就不同，亦可用 pyarrow 表直接验证） | **0** | **1** |

因此：如果外部 wrapper 走 `pd.DataFrame` → `pl.from_pandas` 默认转换，NaN 会变 `null` 走 §6.1/6.2 的删行路径；**但只要 wrapper 传入 Polars DataFrame（`Exposures.py:175` / `:798` 的 `else` 分支）或从保留浮点 NaN 的 Parquet 以 Polars 读入后直接喂入**，NaN 会原样穿透 `drop_nulls` 和 `is_not_null()`。本票直接对 Polars NaN 输入实测：

| NaN 注入位置（Polars DataFrame 输入，10 股 × 8 日） | `PortfolioExposures` 实测结果 | `PureExposures` 实测结果 |
|---|---|---|
| `factor`（把因子最低的股票 `s00` 因子全设为 `NaN`，clean 多头 q1 应为 `{s08,s09}`） | `rank(descending=True)` 给 NaN 名次 **1**（实测 `[0,1,nan,2,3]` 的 rank desc = `[5,4,1,3,2]`），`n_stocks` 含 NaN 行；`x1_expo` 在样本日由 clean **`-0.83024`** 变为 **`-0.01446`**（最大暴露差 `0.94918`）；穷举全部 2 票组合反推实际多头组为 **`['s00', 's09']`**（组合均值匹配误差 **`0.0`**，即 NaN 股 `s00` 挤进多头第 1 位、挤掉 `s08`）；而 OLS 斜率与 clean 最大差仅 `3.71e-16`（因子不进 `X`，NaN 股照样进回归样本） | `mean(z_fac)` 因 Polars `mean` 遇 NaN 得 NaN → 当日**所有**权重为 NaN → `sum(w·z)` 为 NaN → 被 `:937 fill_nan(0)` 抹 0：**8/8 行 `x1_expo` 全部变成 `0.0`**（clean 第 2 行原为 `-0.18584`）；`max|portfolio_ret − intercept| = 0.0`（组合收益完全退化成截面等权均值截距） |
| `x1` 暴露（仅 `s00` 的 `x1` 设 NaN） | **`LinAlgError: SVD did not converge`**（截面均值含 NaN → 全截面 `z_{x1}` 为 NaN → `X^T X` 含 NaN → SVD 崩溃） | **`LinAlgError: SVD did not converge`** |
| `price`（`s00` 在 `2024-05-03` 价格设 NaN） | 价格 NaN 不被 `:204 ==0` 捕获、不被 `drop_nulls` 删，产生 NaN `fut_ret` 穿透 `:279 drop_nulls`，导致 **`2024-05-03` 与 `2024-05-06` 两天全部斜率及 `intercept` 被 `fill_nan(0)` 抹成 `0.0`，`portfolio_ret` 也全为 `0.0`**（其余 5 个输出日正常，共 7 行） | 同样静默清零，日期为 **`2024-05-01`（首日 null y）、`2024-05-03`、`2024-05-06`** 共 3 天（共 8 行） |

这组证据直接支持 #454 的桥接双端 `fill_nan(None)` 纪律，且说明：**即使 wrapper 做了双端 `fill_nan(None)`，也只是把问题从「NaN 进分位/抹零」转成「null 提前删行压缩时序 + Pure 因 null `fut_ret` 整组清零」——根源仍在类内部公式。**

---

## 7. 常数/退化截面、共线/近共线 `pinv`、行业编码、`_row_id` 与对齐（必做项 2 其余边界）

### 7.1 常数暴露与截面股票数退化

| 场景 | `PortfolioExposures` | `PureExposures` | 根因（源码位置） |
|---|---|---|---|
| 某暴露全样本常数（`xconst=1.0`） | `LinAlgError: SVD did not converge` | `LinAlgError: SVD did not converge` | `z = 0/0 = NaN`（Polars 浮点除零产 NaN 非 null）→ `drop_nulls` 不删 NaN → OLS `X` 含 NaN → `pinv(X^T X)` SVD 抛错（`:252`/`:886`, `:196`/`:815`） |
| 某暴露**只在 1 个交易日**截面常数，其余 14 日正常 | **整个 `run()` 抛 `LinAlgError` 失败，0 行结果返回** | 同样整个 run 崩溃 | OLS 循环逐日调用无异常捕获（`:334-339`, `:918-923`），1 天坏截面毁掉全部日期结果 |
| 截面只有 **1 只股票**（`nS=1`） | **`SchemaError`**：`dt: datetime[μs]` vs `dt: null` join 类型不匹配 | 同样 **`SchemaError`** | `n=1` 时 `std(ddof=1)` 为 null → 所有 z 为 null → `drop_nulls` 删光所有行 → 空 `beta_df` join 崩溃 |
| `n_stocks = 4` 但 `bins = 5` | `position='l'`：14 行正常；`position='s'`：**静默返回 `0` 行空表（不报错）**；`position='ls'`：14 行但 **`portfolio_ret` 与纯多头 `'l'` 最大差 = `0.0`（多空退化成纯多头）** | 不涉及 | `floor(pos_index·bins/n_stocks)+1` 对 `n=4,bins=5` 只能产出 `quantile ∈ {1,2,3,4}`（`pos=3 → 3*5/4=3.75 → q4`），**`quantile=5` 永远为空**；`'s'` 过滤 `q==bins` 得空集，`'ls'` 只剩 `q==1` |

### 7.2 `pinv(X^T X)` 与近共线数值不稳定

1. **纯求解器对照**（不经过 Exposures 类，直接对同一 `X, y` 比较 AP 公式 `pinv(X^T X) @ X^T y` 与 `np.linalg.lstsq(X, y, rcond=None)`）：`n=60, K=2`，`x2 = x1 + N(0, eps²)`，200 次随机试验最大系数差：

| 差分标准差 `eps` | 200 次试验 `max|β_pinv(X^T X) − β_lstsq|` |
|---|---|
| `1e-5` | `3.894e-4` |
| `1e-6` | `0.4191` |
| `1e-7` | **`302.995`** |
| `1e-8` | **`43,152.159`** |

   原因：`X^T X` 的条件数约为 `X` 条件数的平方（`~1/eps²`），默认 `pinv` 的 `rcond=1e-15` 作用在 `X^T X` 特征值上，相当于对 `X` 奇异值施加 `√1e-15 ≈ 3.16e-8` 的截断，且在临界阈值附近「截断/保留」跳变。同时 `pinv` 计算的是伪逆矩阵而非直接用 SVD 作用于 `X`（`np.linalg.lstsq` 更稳）。

2. **端到端类实测**（`x2 = x1 + N(0, (1e-7)²)`，`80` 股 × `6` 日，随机种子 123）与独立精确最小范数 OLS 参考对比：
   - 绝对斜率量级爆炸：PE `|β_x1|` 最大 **`39,759.98`**（AP）/ `44,508.24`（参考）；Pure `|β_x1|` 最大 **`45,265.55`**（AP）。两天示例：PE 第 1 日 AP `(-6339.29, +6339.28)` vs 参考 `(-5752.61, +5752.60)`。对于只差 `1e-7` 的两个暴露，这完全不是稳定的经济暴露斜率。
   - AP 与精确最小范数解的差异：`max|β_x1^{AP} − β_x1^{min_norm}|` = **PE `4,748.25`**（`max_err_by_col_top5` 中 `x1` 项）、Pure **`757.32`**；单期单因子归因 `{f}_attr` 最大差 **PE `6,052.26`**、Pure **`946.56`**；对应的复利归因曲线 **`x1_cum_ret` 最大差高达 `6.98e19`（PE）/ `7.07e19`（Pure）**。
   - 组合层 `portfolio_ret` 因两列 β 一正一负部分抵消，本期与参考最大差 `1.09e-4`（PE）/ `1.76e-4`（Pure）——这种抵消依赖偶然的方向和，一旦组合权重向差值方向倾斜或截断位置跳变即失效；而**单暴露归因曲线本身已完全失真且无任何报错或条件数告警**。

### 7.3 行业编码与 `None` 行业实测

源码事实：`Exposures.py` 没有任何 `industry_col` / `dummy_cols` 参数、没有 `get_dummies`、没有 `drop_first` 逻辑（`:149-160`, `:777-785` 签名可证）。所有放进 `exposure_cols` 的列一律被当作连续变量做截面 z-score 并和截距一起回归（`:249-255`, `:884-889`）。实测：

| 行业场景 | 实测结果 | 机制与解释 |
|---|---|---|
| 把字符串行业列直接放进 `exposure_cols` | `InvalidOperationError: division with 'String' datatypes is not allowed`（PE；Pure 同理） | `:249-253` 对 String 列求 mean 并做除法 |
| 外部先做行业 dummy，其中若干 dummy 单元为 `null`（如缺失行业编码成 NaN dummy） | 输入 `180` 行，`init` 后 `self.base_df` **`176` 行**（**静默丢 4 行**，占 2.22%） | `__init__` `drop_nulls(... exposure_cols)` 在排序与 `shift` 前删行（`:174`），压缩时序并减少截面样本 |
| **某天某行业 0 只股票**（如某行业股票当日暴露 null 被 init 删掉，剩 5 个行业 dummy 中一个 dummy 在该日全 0），其余日期正常 | **整个 run 抛 `LinAlgError: SVD did not converge`，无任何输出**（实测确认） | 该日全 0 dummy 的 `std=0` → `z=NaN` → 当日 OLS SVD 崩溃，无按日跳过保护 |
| 外部传 **全部 K 个行业哑变量（未 drop_first）+ 截距**：等规模 3 行业（每行业 4 股） | `n_rows=14` 跑通；首日 dummy 斜率之和 **`8.67e-19 ≈ 0`**，`_expo` 之和 **`2.22e-16 ≈ 0`**（示例 β：`I0=-0.000837, I1=-0.000225, I2=+0.001062`） | 未 z-score 时全 K dummy 与截距严格共线；z-score 后仅当各行业当日样本数相等（std 全等）时 `Σ z_dj = 0` 仍成立，此时 `pinv` 按最小范数给出「β 之和≈0」的任意分解——**行业 β 不是可单独解释的行业收益**，加一个常数 δ 到全部行业 dummy β 上预测完全不变 |
| 同上，但 3 个行业规模不等（6 / 4 / 2 只） | 跑通，首日 `I0=-0.003064, I1=-0.001119, I2=+0.005526`，dummy β 之和 `0.001343` ≠ 0，`_expo` 之和 `0.0703` ≠ 0 | 因各行业 std 不同，`Σ (d_j−p_j)/s_j` 随个股所属行业而变（值为 `1/s_{所属行业}`），**精确共线关系随每日行业人数变化而时有时无**，解释极不稳定 |
| 行业哑变量的组合暴露 `{ind}_expo` 含义 | 例如等规模行业案例 `I0_expo` 是多头组内 **`z(0/1)` 的均值** | 它不是「组合在该行业的权重 − 市场权重」。z 变换含除以行业离散度 `s_j`（随 `p_j(1−p_j)` 变化），不同行业间量纲不可加，且 `result_df` 里行业斜率列直接叫 `'I0'` 等裸名（与暴露列同名，极易误认成收益） |

**与 AP 中性化函数及 #406 规则的区分（实证）**：AP 自己的 `preprocess_for_neutralization`（`APr_utils.py:1156-1164`）使用 `pd.get_dummies(..., drop_first=True, dtype=float)`（**`drop_first=True`**，丢第一类），且 `pd.get_dummies` 对 `None` 行业默认不生成「缺失」哑变量列——实测 4 行输入（`ind = ['A','B',None,'A']`）返回 **4 行**（没有被 `dropna` 删掉），`None` 那一行在 dummy 列 `ind_B` 上的值全为 **`0.0`**（**`None` 被静默并入基准/参照类别**）。这正是 #406 拍板 wrapper 必须前置 `行业 None -> "UNKNOWN"` 的原因；而 `Exposures` 连 `drop_first` 和 dummy 机制本身都没有，wrapper 若传入外部生成的 dummy 也无法绕开「统一 z-score + 常数即崩 + `pinv(X^T X)`」三大障碍。

### 7.4 `_row_id`、行顺序、重复键与回连原面板可靠性

- **AP 内部不存在 `_row_id` 机制**：`Exposures.py` 中 `_row_id` 出现 **0 次**，无行号保留、无 left-join 回原面板逻辑；输出 `result_df` 每个日期一行，日期列名就是 `trade_date_col`（内部强制 `datetime[μs]`）。
- **输入行顺序打乱（测 `_row_id`/排序稳定性）**：将 `pdf_d` 随机 shuffle **20 次**（`random_state=0..19`）后分别跑 PE（`bins=5, position='l'`）：
  - 无并列因子面板：`portfolio_ret` 跨排列最大绝对差 = **`0.0`**。
  - 有并列因子面板（`fac` 向下取半制造大量并列 rank）shuffle 20 次：最大绝对差也 = **`0.0`**（当前 Polars 1.35.2 排序在样本内保持确定性）。正面记录此不变性：在**无重复 `(symbol, date)` 键**的正常输入下，打乱原始行序不会错位（因为 `:177` 先按 `[symbol, trade_date]` 排序）。
- **重复 `(symbol, date)` 键（wrapper 上游数据质量问题）**：把前 24 行原样复制一遍追加（新增 24 个重复 `(symbol, dt)` 行，输入从 180 行变 204 行），AP **不报错、不去重**，直接运行成功；`result_df` 行数仍是 **14 行**（日期聚合掩盖了截面重复膨胀！），但 `portfolio_ret` 相对无重复 clean 面板最大变化 **`0.01167`**（最大 1.17 个百分点的收益被静默扭曲）。因此 wrapper **必须自行断言 `(trade_date, symbol)` 唯一**，AP 不会帮你检查。
- **回连原面板（left-join）实测**（以 `pl.from_pandas(pdf_d)` 为原面板左表，键 `dt`）：
  1. **直接按原列 join 失败**：原表 `pl.from_pandas` 的 `dt` dtype 为 `Datetime('ns')`，而 AP 内部 `:177` 强制 `.cast(pl.Datetime)`（`μs`）使 `result_df.dt` 为 `Datetime('μs')`——left-join 直接抛 **`SchemaError: datatypes of join keys don't match ... datetime[ns] ... datetime[μs]`**（`exc_type="SchemaError"` 实测）。若 wrapper 不做 dtype 统一，回连直接崩。
  2. **把左表 `dt` 显式 cast 成 `Datetime('us')` 后 join**：返回行数 = 输入左表行数 `180`（无膨胀、无丢行），但因为 AP 输出只有日期粒度，`portfolio_ret` 被**原样广播给同一天全部 12 只股票**（`group_by('dt').agg(n_unique(portfolio_ret))` 最大值 = **1**）——得到的股票级列没有任何个股差异，若再对个股求和会把组合收益放大 N 倍；同时 `PureExposures` 首日（`portfolio_ret=0` 伪行）也会被并入首日全部股票，未出现在结果里的日期（如 PE 首日）在 left-join 后为 null。
  3. **结论**：`Exposures` 的输出**只能按 `(trade_date)` 作为日级汇总序列使用**，不能按 `_row_id` 或股票键回连做个股级暴露归因；wrapper 若引用其结果必须做日期精度统一 + 行数/唯一性断言，并清楚它的数值本身不可信（§4、§5）。

---

## 8. 输出字段 vs 报告 §2.5 `f_k` 时间序列两两相关矩阵（必做项 2 防误用证明）

报告 #405 §2.5 的口径是：`pairwise_series_basis` 固定为「单因子截面回归斜率时间序列 `f_k`（Step2 单因子斜率，非当日截面暴露相关）」，对每对 `k < k'` 在共同非 NaN 日期交集上做 Pearson `corr`，且要求 `n_overlap >= min_pair_overlap_days`（默认 120），用于相关去重 `ξ` 与 `series/factor_return_corr_matrix.parquet`。

逐项对照 `Exposures` 产出的全部字段：

| 字段/对象 | 数学定义 | 是不是「暴露相关性」 | 是不是报告 §2.5 的 `f_k` 时间序列两两相关 | 能否作 `ξ` 去重输入 |
|---|---|---|---|---|
| `PureExposures.corr_df`（pandas DataFrame，形状 `(T_out, K+1)`，列 `[trade_date_col] + exposure_cols`） | 每个交易日 `t` 单独算截面 Pearson：`C^{corr_df}_{t,j} = corr_{i∈S_t}( z^{fac}_{i,t}, z^{x_j}_{i,t} )`（z-score 单调正线性变换下与原始截面相关数值相同） | **是**：「alpha 信号与单个风险暴露的**当日截面**相关性时间序列」 | **不是**：它是同一时点跨股票的相关，不是不同时间序列 `f_j(t)` 与 `f_k(t)` 在日期维度上的相关；且横轴是 alpha 对一个暴露，不是暴露/因子之间的两两矩阵 | **绝对禁止** |
| `PureExposures.corr_matrix`（pandas DataFrame，形状 `(K+1)×(K+1)`，行列 `[factor_name]+exposure_cols`） | 把各日 z-score 后的因子与暴露行全部堆叠成长面板后做池化 Pearson：`C^{pooled}_{j,k} = corr_{(t,i)}( z_{i,t,j}, z_{i,t,k} )` | **是**（池化后的跨截面暴露水平相关，包含 alpha 因子本身） | **不是**：含因子水平池化，无日期序列概念，行/列还包含 `factor_name`；也未做 `n_overlap` 过滤 | **绝对禁止** |
| `result_df` 中裸名列 `result_df[f]`（`f ∈ exposure_cols`，如 `'x1'`） | 截面回归斜率序列 `β_{k,t}`，但回归因变量是反向过去收益 `P_{t−1}/P_t−1`，自变量是截面 z-score 暴露，且**没有行业联合回归/报告 §2.1 的前向持有期与截断规则** | 不是「暴露相关性」，是暴露的截面回归系数（斜率）序列 | **仍不是报告口径 `f_k`**（收益方向反、窗口在过去、暴露做了 z-score、缺报告 Step2 风险模型口径） | 不得直接用作报告 `f_k`；理论上也从未被 AP 计算成两两相关矩阵输出 |
| `result_df` 中 `{f}_expo` / `{f}_attr` / `{f}_cum_ret` / `intercept` / `Alpha` / `portfolio_ret` / `portfolio_cum_ret`（PE）或 `{factor_name}_cum_ret`（Pure） | 组合加权 z 暴露均值、乘积归因项、单项复利曲线、截距或其复利/含截距和 | 否（归因或净值项） | 否 | 否 |

**决定性实验证据 1（价格不变性，数学+数值双重证明 `corr` 与收益无关）**：
- 源码 `:986` 只把 `[trade_date_col, factor_name] + exposure_cols` 传给 `_cross_section_corr`，**完全没有传 `fut_ret` 或价格列**。
- 实测：保持 `fac, x1, x2, x3` 与 `dt` 完全不变，把全部 `close` 价格替换为 `[5, 500]` 上的全新随机数后重跑 `PureExposures`：
  - `corr_matrix` 前后最大绝对差 = **`0.0`**；
  - `corr_df`（除日期列）前后最大绝对差 = **`0.0`**；
  - 而同样本两列斜率序列的时间序列相关从 **`-0.18768`** 变成 **`+0.14977`**（变化幅度 **`0.33745`**）。
- 报告 §2.5 的 `corr(f_k, f_k')` 来源于未来收益回归斜率，收益变了相关几乎必然变；AP 的这两个相关对象对收益 100% 免疫，物理上不可能是 `f_k` 相关矩阵。

**决定性实验证据 2（同一样本三个相关数值截然不同）**：
构造 60 股 × 60 日面板：令 `x1, x2` 截面相关设为 `0.95`（固定暴露向量，每日 z 后 `z1, z2` 固定），并递归构造价格路径使 AP 的截面 OLS 在 `z1, z2` 上的斜率 `β_{x1,t}, β_{x2,t}` 精确追踪两个时间相关约 `-1` 的正弦序列（`b1_t = 0.002 sin(0.5t)`，`b2_t ≈ -0.002 sin(0.5t)`）。实测同一 `PureExposures` 实例的三个输出：
- `corr_matrix.loc['x1','x2']`（暴露水平池化相关）= **`+0.950000`**；
- `corr_t(result_df['x1'], result_df['x2'])`（两列斜率的时间序列 Pearson 相关，我们自己在外部对输出列算）= **`-0.998766`**；
- `corr_df['x1'].mean()`（因子与 x1 的截面相关均值）= **`1.0`**（构造中 alpha 因子 `fac` 设为 `x1 + 0.05 sin(0.7t)`，截面完全线性相关于 `x1`）。
- 三者分别给出 `+0.95`、`-0.9988`、`1.0`，证明把 `corr_matrix`（或 `corr_df`）误当作 `result_df` 斜率序列（更不是报告 `f_k`）的两两时间相关，会得出**符号相反**的去重/风险判断。`Exposures` 及其返回字段没有任何可直接喂给 §2.5 `ξ` 或 `factor_return_corr_matrix.parquet` 的矩阵。

---

## 9. 最小边界与性能样本（必做项 3）

### 9.1 接口映射与样本条件声明

源码每次调用只接收**一个 `factor_name`（单个 alpha 信号列）** 和一组 `exposure_cols`（暴露列列表）。为消除「20 个因子/暴露列」歧义，本研究同时测了两种固定子集映射（全部为纯合成数据，固定随机种子 `numpy.random.default_rng(453)`，日期 `2021-01-04` 起 500 个工作日，`close` 为随机游走正价格、均值 100 左右，因子与暴露为标准正态独立随机数）：

- **映射 A（20 暴露列 × 500 股 × 500 交易日）**：面板 **250,000 行 × 24 列**（`dt, sym, close` + 1 个 `factor_name='fac_00'` + 20 个暴露列 `x00..x19` 作为 `exposure_cols`）。PE 参数固定 `bins=5, position='l', overnight='on'`；Pure 固定 `overnight='on'`。
- **映射 B（20 个 alpha 因子批跑）**：每个 alpha 调用一次上述类，20 个 alpha 列 `fac_00..fac_19` 逐个调用、共享同一组 20 个 `exposure_cols`（输入 DataFrame 为 250,000 行 × 43 列，含 20 个 alpha 列）。这对应「20 个因子各自做暴露归因」的真实使用方式。源码没有 `max_workers` 参数，OLS 按日期串行循环（`:334`, `:918`）。

### 9.2 环境、计时口径与性能/峰值内存实测表

- **测试日期**：2026-12-26。机器 Apple M5（10 核，16 GB），macOS arm64；Python 3.11.15、polars 1.35.2、pandas 2.2.3、numpy 1.26.4。
- **进程隔离与内存口径**：每个用例在全新子进程运行（隔离 venv 解释器 + `PYTHONDONTWRITEBYTECODE=1` + `sys.path` 指向 git archive 副本），峰值内存用子进程 `resource.getrusage(RUSAGE_SELF).ru_maxrss`（macOS 单位字节），包含该子进程内 Python/numpy/polars/pandas/plotly 导入、pandas 输入 DataFrame、Polars 内部副本及（Pure）pandas groupby.corr 的全部峰值，是**整个子进程的 RSS 峰值**而非纯增量。
- **耗时拆分口径**：
  - `t_init_sum`：纯 `__init__` 墙钟（pandas→polars 转换、drop_nulls、sort、shift），**不含**合成数据生成。
  - `t_run_sum`：纯 `run()` 墙钟（**AP 原生内存计算，不含任何写盘 I/O**，因为 AP 本来就不写盘）。
  - `t_loop_incl_out_write`：循环内 `__init__ + run + wrapper 侧模拟写 result_df Parquet` 总墙钟（20 alpha 批为 20 次合计）。
  - `t_input_pq_write`：**wrapper 侧模拟桥接输入 Parquet 写盘时间**（非 AP 行为，单独列出以便区分计算与 I/O）；输出 Parquet 写盘合计另列 `t_out_pq_write`。
  - 子进程总墙钟 `subprocess_wall` 含 Python 启动、import、数据生成、全部计算与写盘。

| 用例 | 输入面板（行×列） | `t_init` 合计(s) | `t_run` 合计(s) | `t_loop` 含输出写盘(s) | wrapper 输入 Parquet 写盘(s) / 文件字节 | 输出写盘合计(s) | 子进程峰值 RSS | 子进程总墙钟(s) |
|---|---|---|---|---|---|---|---|---|
| `pe_1alpha_20expo`（映射 A，PE） | 250,000 × 24 | 0.0214 | **0.1770** | 0.2093 | 0.0745 / 42,191,202 | 0.0034 | 618.88 MiB（648,937,472 B） | 1.028 |
| `pure_1alpha_20expo`（映射 A，Pure） | 250,000 × 24 | 0.0213 | **0.4491** | 0.5013 | 0.0684 / 42,191,202 | 0.0031 | 810.67 MiB（850,051,072 B） | 1.317 |
| `pe_20alpha_20expo_batch`（映射 B，PE 20 次调用） | 250,000 × 43 | 0.7400 | **4.4273** | 5.2277 | 0.1093 / 78,668,351 | 0.0526 | 1,155.73 MiB（1,211,875,328 B） | 6.128 |
| `pure_20alpha_20expo_batch`（映射 B，Pure 20 次调用） | 250,000 × 43 | 0.6770 | **8.9524** | 9.6992 | 0.1124 / 78,668,351 | 0.0476 | 1,250.75 MiB（1,311,506,432 B） | 10.561 |

**复跑对照（干净新解包 AP 源码副本 + 新工作目录）**：相同脚本复跑全部通过，非性能段落与 `summary` 逐值完全相同；性能抽样量级一致（例如复跑 `t_run_sum`：PE 单 alpha `0.1673 s` vs 正式 `0.1770 s`；Pure 单 alpha `0.4405 s` vs `0.4491 s`；PE 20 因子批 `4.3778 s` vs `4.4273 s`；Pure 20 因子批 `9.0127 s` vs `8.9524 s`；峰值 RSS 分别约 `608.2 / 787.3 / 1134.7 / 1251.0 MiB`（正式为 `618.9 / 810.7 / 1155.7 / 1250.8 MiB`），均属同一样本正常波动）。
**样本边界声明**：单次/两轮合成面板结果只代表上述固定子集规模与本机当次状态，**不外推**到真实全市场/更长历史窗口、不同截面缺失率或长期稳定性；未测 `plot_*` 渲染（Plotly 图在 20 暴露列下会生成数十层子图，且含无条件 `fig.show()`，不适合批桥默认调用）。

### 9.3 输出文件清单（区分 AP 原生行为与模拟 wrapper 桥接落盘）

- **AP 原生落盘文件数 = 0**：源码无 `write_parquet`/`to_csv`/文件写出，`run()` 返回 `None`。所有产物在内存属性：
  - PE：`obj.result_df`（Polars DataFrame，`499` 行/alpha，宽 `85` 列；500 个输入日期因首日 `fut_ret` 全 null 被删，剩 `499` 个日期行）。
  - Pure：`obj.result_df`（`500` 行 × `85` 列，含首日伪 0 行）、`obj.corr_df`（pandas DataFrame，`500` 行 × `21` 列）、`obj.corr_matrix`（pandas DataFrame，`21` 行 × `21` 列）。
  - `result_df` 85 列构成（K=20 时）：日期 `1` + `{f}_expo` `20` + `intercept` `1` + 裸名斜率列 `{f}` `20` + `{f}_attr` `20` + `{f}_cum_ret` `20` + `intercept_cum_ret`（PE）或 `Alpha`（Pure）`1` + `portfolio_ret` `1` + `portfolio_cum_ret`（PE）或 `{factor_name}_cum_ret`（Pure）`1` = 85。

若模拟隔离桥由 wrapper 把内存结果写为 Parquet 落盘（测后已清理临时文件，字节数与形状记录在 `results.json`）：

| 模拟桥接文件（wrapper 侧生成，非 AP 原生文件名） | 形状（行 × 列） | 单个文件字节数（映射 A） | 20 alpha 批（映射 B）合计/单个情况 |
|---|---|---|---|
| 输入桥接 Parquet（含全部输入列） | `250,000 × 24`（A）/ `250,000 × 43`（B） | 42,191,202 B | B：78,668,351 B（1 个共享输入文件） |
| `result_df` 输出 Parquet（如 `out_pe_20a_00.parquet`、`out_pe_20a_01.parquet`…） | 单文件：`499 × 85`（PE）/ `500 × 85`（Pure） | 单文件：PE `350,179` B；Pure `350,087` B | PE 20 个文件：合计 **`7,001,276` B**，单文件最小/最大 `349,836 / 350,368` B（前 3 个文件名 `out_pe_20a_00.parquet` 349,884 B、`out_pe_20a_01.parquet` 349,955 B、`out_pe_20a_02.parquet` 349,973 B），总 `9,980` 行；Pure 20 个文件：合计 **`6,999,814` B**，单文件最小/最大 `349,803 / 350,288` B（首个 `out_pure_20a_00.parquet` 为 `350,079` B），总 `10,000` 行 |
| `corr_df` 输出 Parquet（仅 Pure，pandas 写） | `500 × 21` | 109,101 B | 若 20 alpha 各写一份约 20×109 KB ≈ 2.18 MB（本表仅对首个 alpha 实测落盘计量） |
| `corr_matrix` 输出 Parquet（仅 Pure，pandas 写，含行列标签） | `21 × 21` | 18,192 B | 若 20 alpha 各写一份约 20×18 KB ≈ 0.36 MB（同上，仅首个实测） |

注：映射 B 的 `result_df` 各 20 个 Parquet 文件均实际写盘后由脚本汇总总字节、最小/最大字节与前 3 个文件名/大小（存于 `results.json.sections.performance[*]` 的 `result_parquet_total_bytes`、`result_parquet_min_bytes`、`result_parquet_max_bytes`、`result_parquet_files_sample`），随后删除临时文件。`corr_df` 与 `corr_matrix` 的 Parquet 落盘计量只对首个 alpha 样本执行（同样记录文件名、形状与字节数）。

---

## 10. 白名单字段建议与 wrapper 清洗/对齐规则（必做项 3 续）

### 10.1 白名单字段建议（分「当前生效结论」与「未来条件式重开」）

- **当前准入白名单（本票正式建议，供 #409 参考）= 空集 `[]`**：
  - `PortfolioExposures` 与 `PureExposures` 的**所有输出字段、属性、相关表与绘图函数均不放行**；不进入 #409 `auxiliary.exposure_attribution`（首版 Spec 本来就不承诺该块，见 #453 票面「验证结果未通过前，首版主 Spec 不承诺 `auxiliary.exposure_attribution`」）。
  - 维持 #405 §2.6 末尾与 #403 既有禁用裁决（本票不编辑 #405，也不建议 #409 在其 Spec 里为旧类预留含糊字段名）。
  - 特别点名禁止误用的列名：`Pure.result_df` 的 `Alpha`（实为等权截面平均反向收益的复利）、`{factor_name}_cum_ret`（实为含截距的 `portfolio_ret` 复利，不是纯因子收益）、裸名列 `{f}`（是回归斜率，不是暴露也不是标准 `f_k`）、`corr_matrix` 与 `corr_df`（不是 `f_k` 相关，严禁进 `ξ` 去重或 `factor_return_corr_matrix.parquet`）。
- **未来若 fork 实现 §11 的全新归因接口并通过手算门禁后，重开评估时的「候选字段命名白名单模板」（非当前白名单，仅供未来立项参考）**：
  - 仅允许按日粒度的辅助序列字段，命名强制加独立辅助前缀并标 `"auxiliary": true`，例如：
    - 组合真实已实现收益序列：`auxiliary.exposure_attribution_v2.realized_portfolio_ret`（必须等于 `Σ w_i R_i` 手算核验）；
    - 各风险暴露的模型解释贡献：`auxiliary.exposure_attribution_v2.contrib_{exposure_name}` 与未解释残差项 `residual_ret`（满足 `realized_portfolio_ret = alpha_term + Σ contrib_k + residual_ret` 的显式对账恒等式，截距/alpha 项口径单独命名披露）；
    - 截面回归斜率若单独输出，只能放在与报告 `f_k` 明确隔离的命名空间（如 `auxiliary.exposure_attribution_v2.ap_cross_section_slope_{k}`），**严禁命名为 `f_k` 或混入报告 Step2 主序列**。
  - 即使新接口产出暴露间相关，也只能命名 `signal_exposure_corr_*` / `exposure_level_corr_*` 并标注「非 §2.5 因子收益相关」，**`ξ` 去重与 `factor_return_corr_matrix` 永远只消费报告自研 Step2 前向收益 `f_k`**（#405/#399 已定自研路线）。

### 10.2 Wrapper 清洗与对齐规则（通用纪律 + 若有人离线试用旧类时的最低防线）

即使当前结论为禁用，以下规则对 #409 设计隔离桥与评估 AP 子项目后续新接口仍有复用价值；**同时明确：仅靠 wrapper 规则无法挽救旧类收益反向与截距错误，因此这些规则不构成旧类的解禁条件**。

1. **桥接 Parquet 双端 NaN 处理（沿用并强化 #454）**：
   - 写盘端在写 Parquet 前对所有浮点列执行 `fill_nan(None)`（NaN → Polars `null`），装载端读入后再做一次 `fill_nan(None)` 兜底（防 Arrow/Parquet 浮点 NaN 残留，§6.3 已实测 Polars 原生 Parquet 会原样保留 `NaN`）。
   - 进入 AP 子进程前断言：对 `factor` 与 `exposure_cols` 列 `is_nan().sum() == 0`；`price` 列要求非 null 且 `> 0` 且有限（旧类内部对 `price==0` 的处理仍会制造后续 null `fut_ret`，见 §6.2）。
   - 若必须显式传 `pd.DataFrame` 给旧类，`pl.from_pandas` 会默认把 NaN 变 null 并触发 init 提前删行压缩时序（§6.1）；建议传 Polars 时也必须明确 null 行处置发生在完整日历网格**之后**而不是之前（这只能由 fork 新接口保证）。
2. **键唯一、行序与索引**：
   - pandas 输入先 `.reset_index(drop=True)`（避免 `pl.from_pandas` 把命名/非 Range 索引变成额外列）。
   - 传入前强制断言 `(trade_date, symbol)` 无重复（`df.select([date_col, sym_col]).is_duplicated().any() == False`）；AP 对重复键静默接受且 `portfolio_ret` 实测偏移达 `0.0117`（§7.4）。
   - 显式按 `[trade_date, symbol]` 或 `[symbol, trade_date]` 排序只是辅助；测试表明无重复键时 AP 内部 `(symbol, date)` 排序对原始行 shuffle 不变（20 次 shuffle 差 `0.0`）。
3. **日期类型与回连纪律**：
   - AP `result_df` 日期列固定为 `datetime[μs]`（内部 `.cast(pl.Datetime)`）。任何 left-join 回原面板前必须把两边日期列显式统一（如统一 `pl.Datetime("us")` 或统一转 `pl.Date` 若确认时间部分无意义），否则触发 `SchemaError`（§7.4 实测）。
   - 旧类输出只能按 `trade_date` 做**日级** left-join，禁止把结果伪装成股票级 `_row_id` 归因回连；join 后必须断言行数 == 左表行数、结果日期键唯一，并披露左表缺失日期未匹配行数与 PE/Pure 首日差异。
4. **参数域与列名碰撞断言（若离线调用）**：
   - 硬断言：`bins >= 2`、`position in {'l','s','ls'}`、`overnight in {'on','off','only'}`、`isinstance(fac_shift, (int, type(None)))` 且 `fac_shift is None or fac_shift >= 0`（拒绝负 shift 未来函数），`td` 必须等于输入交易日历的最小相邻 bar 间隔（或在完整日历网格上显式传 bar 间隔而非让 AP 用前两行猜）。
   - **日线 bar 不使用 `overnight='off'` 于 Pure（必崩）也不使用旧类任何 `overnight` 参数做纯日内/纯隔夜切分（PE 三模式退化）**。
   - 检查 `exposure_cols` 全为数值列且每列在**每个截面**方差 > 0（至少有效截面 `n >= min_cross_section_n`，如报告默认截面规模要求），严防单日常数列导致整个 run 崩溃；检查 `n_stocks > bins` 且每组预期股票数非零。
   - 保留列名黑名单（防与内部中间列/派生列碰撞或产生歧义）：`trade_date_col`、`symbol_col`、`price_col` 自身及 `price_fut`, `fut_ret`, `target_dt`, `day_last_dt`, `is_overnight`, `weight`, `rank`, `n_stocks`, `pos_index`, `quantile`, `quantile_temp`, `intercept`, `Alpha`, `portfolio_ret`, `portfolio_cum_ret`, `intercept_cum_ret`；同时禁止 `exposure_cols` 内任意两列经 `{c}_expo`、`{c}_attr`、`{c}_cum_ret` 后缀拼接后互相重名（如同时传 `x` 与 `x_expo` 会产生 `x_expo` 列名冲突），以及 Pure 中 `factor_name` 不要与暴露名产生 `{factor_name}_cum_ret` 重名冲突。
5. **结果侧自检（防静默 0 / 静默空表）**：
   - 若 `result_df` 行数为 0、某列非预期全 0（如斜率全 0 日期集合非空）、或 `portfolio_ret` 与外部独立手算的同窗口真实持仓收益差超过容差，桥接层应标记 `failed`/`invalid` 而非落盘为可用指标（§6.2、§4.3 表明 AP 原生路径会静默产出这种全 0 或偏离值）。

---

## 11. 上游兼容的新增接口建议（按 #406 纪律，不在本票修改正式代码）

### 11.1 为什么必须走「新模块/新接口」而不是只加 wrapper 或在旧方法上改默认值

#406 Q11 拍板：AP 作为上游优先 fork 子项目，**不原地改变 AP 既有默认行为与参数语义，新能力走新增可选参数/方法/模块且默认兼容上游**。对 `Exposures.py` 而言：
- 收益反向（`shift(+N)` 且 `P_{u-N}/P_u - 1`）、截距进入 `portfolio_ret` 与 `Alpha`、Pure 不删 null `fut_ret` 后用 `fill_nan(0)` 抹零、`pinv(X^T X)`、首日伪行、output 字段名 `{factor_name}_cum_ret`——这些是**核心默认数值语义**。原地修复它们会直接改变上游既有输出数值，违反「默认行为不变」纪律；而 wrapper 在外部无法把已经反向/混窗口/加错截距的聚合结果还原成正确组合收益。
- 旧类 `__init__`（`:173-183`, `:795-805`）会在对象构造时**提前执行 `drop_nulls` 与 `shift` 覆盖写进 `self.base_df`**。因此**即使在旧类上新增 `run_v2()` 方法，也会继承已经被 init 删行压缩过的 `self.base_df` 和算错的 `self.td`**。
- **结论与推荐形态**：在 fork 的 AP 包中**新增独立模块**（例如 `alphapurify/ExposureAttribution.py`），提供全新的函数式/类接口，旧 `PortfolioExposures` / `PureExposures` 代码与默认行为 100% 原样保留（上游 merge 无冲突或冲突极小）。符合 #406「新增模块/新接口、默认兼容上游」且能从原始输入就保证正确清洗顺序。

### 11.2 建议的新接口签名与语义（建议稿，交后续 AP fork 实施票评估，不在本票实施）

建议新增文件 `alphapurify/ExposureAttribution.py`（纯新增模块，并在 `alphapurify/__init__.py` 仅做**新增导出**），提供统一入口：

```python
def cross_sectional_exposure_attribution(
    base_df,                              # pl.DataFrame 或 pd.DataFrame（原始完整网格，未预先按暴露丢行）
    trade_date_col: str,
    symbol_col: str,
    price_col: str,
    factor_name: str,
    exposure_cols: list[str],
    *,
    portfolio_mode: str = "factor_l1",    # "factor_l1"（因子去均值 L1 权重，对应 Pure 语义修正版）或 "quantile"（对应 PE）
    position: str = "l",                  # portfolio_mode=="quantile" 时生效：{"l","s","ls"}，weight 定义显式写死
    bins: int = 5,
    rebalance_period: int = 1,            # >=1；收益 horizon 与调仓相位显式分离（见下）
    holding_bars: int | None = None,      # 默认 None 时取 rebalance_period；显式指定收益窗口长度 h
    overnight: str = "on",                # {"on","off","only"}，基于真实交易日历时段或显式时段边界，不做非法值静默放行
    fac_shift: int = 0,                   # 新增非负整数信号滞后（>=0 校验，拒绝负值）；语义见下
    industry_cols: list[str] | None = None,  # 原始行业列名；内部在 None -> "UNKNOWN" 后编码
    industry_drop_first: bool = True,     # 显式控制 drop_first；连续暴露与行业哑变量分开处理
    zscore_continuous: bool = True,       # 只对连续暴露做截面 z-score；0/1 行业哑变量不 z-score（默认 False for dummies）
    min_cross_section_n: int = 30,        # 截面有效股票数不足或回归自由度不足时跳过该日并计数，绝不全局崩溃
    ols_solver: str = "lstsq",            # 固定使用 np.linalg.lstsq(X, y, rcond=...) / SVD，禁止 pinv(X^T X)
    rcond: float | None = None,
    min_overlap_for_corr: int = 120,      # 若请求 f_k 时间序列相关，成对共同非空样本阈值
) -> dict:
    ...
```

**必须满足的语义契约（建议写进 fork 单测与手算对拍门禁）**：
1. **完整日历先行**：在按因子/暴露缺失过滤**之前**，先建立明确的市场交易日时间索引（或校验每只股票日期差等于给定 bar 间隔整数倍）；`price` 用显式前向位置移位 `price.shift(-holding_bars)` 在完整网格上计算 `R_fwd = P[t_u + holding_bars] / P[t_u] - 1`（正向比值，禁止 `shift(+N)`）。信号在 `fac_shift` 行滞后的取值按**完整网格日期**对齐（`fac(t_u - fac_shift)`），如果某股票中间缺行，应把缺信号日显式置 null 而非从更老的日期拉数。收益实现标签与持仓区间在返回元数据里同时给出 `signal_date` 与 `return_start_date` / `return_end_date` 三列，消除日期标签歧义。
2. **分类型清洗与截面样本一致性**：
   - 输入所有浮点列内部先 `.fill_nan(None)`（把浮点 NaN 统一为 null），保证 Polars 与 pandas/Parquet 输入行为完全一致（不再出现 §6.3 的 NaN/null 分叉）。
   - 当日的**信号有效样本集 `S_signal`**（因子与行业/风格暴露非 null、价格可交易非空）在算分位边界、z-score 均值/std、权重分母 `Σ|z_fac|`、OLS 回归之前**一次性确定**；凡进入权重组合或暴露均值的股票必须同时有非 null 的 `R_fwd`，保证分箱分母 `n_stocks`、OLS 样本数、权重分母三者一致（修复 §6.2 错位）。
   - `weight` 对 `factor_l1` 模式为 `w_i = z_fac_i / Σ_j |z_fac_j|`（明确去均值美元中性），对 `quantile` 模式显式输出每只入选股票的权重向量摘要（或提供 `return_weights=False` 可选参数返回长表权重供 wrapper 审计）。
3. **OLS 与组合收益真实对账**：
   - 回归用 `np.linalg.lstsq(X, y, rcond=rcond)`（SVD 最小范数解）替代 `pinv(X^T X)`；截面样本秩、条件数（可用 `s_max/s_min` 估计）一并输出，超阈值时按 `min_cross_section_n`/`max_condition_number` 跳过并记录 `skipped_reason`。
   - 行业哑变量：先 `industry` null → `"UNKNOWN"`，再按 `industry_drop_first` 做 `pd.get_dummies`；**哑变量不做 z-score**（`zscore_continuous` 只作用于连续暴露列），这样行业回归系数就是标准哑变量因子收益 `f_ind`（配合 `drop_first` 截距可识别；若 `drop_first=False` 则明确要求去截距或输出不可识别告警）。
   - **组合收益与归因项按线性代数恒等式严格闭合**：直接计算真实组合已实现收益 `r_p,t = Σ_{i∈S} w_{i,t} R_{i,t}`；同时输出 `portfolio_expo_k = Σ_i w_{i,t} X_{i,k}`（用未失真的暴露口径或明确说明 z 口径）、截面斜率 `f_{k,t}`（若用于分解）、`alpha/intercept` 项与**残差项 `residual_ret_t = r_p,t − (alpha_term_t + Σ_k contrib_{k,t})`**，使任意日期都满足 `realized_portfolio_ret == alpha_term + sum(contrib_k) + residual_ret`（误差 < `1e-12`）。若 `portfolio_mode='factor_l1'` 的权重满足 `Σ w_i = 0`，`alpha_term` 对组合拟合收益的贡献显式为 `intercept * Σ w_i ≈ 0`，不硬加一份等权市场收益进去。
   - 累计收益只对真实组合收益 `r_p,t` 复利一次（`cumprod(1+r_p)-1`）；若展示各贡献的累计效应，提供**加总型累计贡献 `cumsum(contrib_k)`** 与组合净值并列，而不是对各归因项分别做 `cumprod(1+contrib)` 制造不可加的假净值。
4. **返回结构（dict of DataFrames + manifest，而非覆盖实例属性、无隐式写盘）**：
   - `"attribution_daily"`：`pl.DataFrame`，每行一个有效日期（或完整网格日期 + 显式状态列），列名固定不冲突：`trade_date, signal_date, return_start_date, return_end_date, realized_portfolio_ret, alpha_term, residual_ret, cum_portfolio_ret` 加 `{k}__port_expo`、`{k}__beta`、`{k}__contrib`（双下划线分隔避免与保留字冲突）。
   - `"diagnostics_daily"`：每日 `n_input_rows, n_dropped_factor_null, n_dropped_expo_null, n_dropped_price_or_futret_null, n_cross_section, n_ols_rows, ols_rank, ols_cond, skipped_flag, skip_reason`（完整公开分母与删行账本，回应 §6 所有分母黑箱）。
   - `"factor_slopes"`（可选）：干净命名的截面斜率时间序列（明确标注其暴露口径与收益窗口，供下游自行决定是否可作 `f_k` 对照）。
   - `"factor_return_corr_matrix"`：**若且仅若**显式请求 `include_factor_return_corr=True`，用上面输出的**截面斜率时间序列**在日期维度两两算 Pearson 相关，并强制成对共同非空样本数 `n_overlap >= min_overlap_for_corr`，长表输出 `(factor_col_a, factor_col_b, corr, n_overlap, valid)`——与 §2.5 数学结构一致（但是否采用为报告 `f_k` 仍由因子域决策）。绝不输出把暴露水平池化相关混叫成收益相关的字段。
   - 不在函数内写任何文件、不弹 `fig.show()`；文件写出与 Parquet 路径由 wrapper 桥控制。

**fork 侧验收门禁建议**（符合 #406 变更门禁制）：
- 用纯标准库 `Fraction` 独立参考对本新接口做无缺失基线、行业 drop_first 与 `UNKNOWN`、含 null/NaN、价格 0 与停牌缺行、`fac_shift ∈ {0,1,2}` 的对拍（容差 `1e-12`）；
- 专门回归测试钉住本票抓出的每一个失败反例：Pure 旧类日线 `overnight='off'` 崩溃场景在新接口下显式语义处理不崩；单日常数 dummy/行业缺席日期只跳过或显式降秩处理、不毁掉全部日期；近共线（`eps=1e-7`）下 `lstsq` 结果稳定且与参考一致；任意 NaN 输入与全 null 等价（双端 fill_nan 后结果不变）；重复 `(date,symbol)` 输入显式抛参数错误；测试名称与列名不以旧类误导字段命名。

---

## 12. 对 #409 的输入结论与「待验证」清单

### 12.1 给 #409 的直接输入结论

1. **不新增 `auxiliary.exposure_attribution` 承诺**：维持 #405 §2.6 末尾排除条款与 #403 禁用清单不变；#453 票面已声明「验证结果未通过前，首版主 Spec 不承诺 `auxiliary.exposure_attribution`」，本票实测结论为**未通过准入验证，建议继续禁用**，因此 #409 主 Spec 首版 Schema 与参数树**不应**为该归因块预留字段或开启开关（若未来 fork 新接口验收通过并另开决策票批准，再以新 schema 版本或显式 auxiliary 子块引入，避免与 §2.5/Step2 `f_k` 混淆）。
2. **绝不从 `Exposures` 提取任何 `f_k`、纯因子收益、alpha 或去重相关矩阵**：源码与对拍均证实其收益反向、含等权市场均值截距、`corr_matrix`/`corr_df` 与收益无关。报告 `f_k`、§2.5 `f_k` 两两相关与 `ξ` 去重继续走 #399/#405 已锁定的自研路线。
3. **不依赖 F1–F4 保护该模块**：F1–F4 不触及 `Exposures.py`，F4 的 NaN 过滤没有覆盖这里。如果未来 fork 做 §11 新模块，按 #406 治理登记新的 `patch_ids` / 功能清单、上游基线 SHA 与新增手算对拍测试，pin 40 位 commit SHA 与锁文件，走隔离 venv non-editable 安装 + Parquet 子进程桥。

### 12.2 「待验证」与未执行项（诚实边界）

- **未验证（本票刻意非目标）**：未在真实 A 股面板、`dev_repro` 或任何真实行情数据上跑过这两类；未触碰 PG、Holdout、外部证券上游；未在报告主口径窗口上评估「暴露归因业务价值」——禁用结论是基于**合成数据公式对拍、源码机制与数值边界证据**，不依赖任何真实样本统计显著性。
- **盘中非均匀时段未全面验证**：盘中 `overnight` 只在**均匀 30 分钟、每日连续 8 根无午休间隔的合成 bar 网格**上实测过；真实 A 股分钟线存在午休（11:30→13:00 跨 90 分钟）与半日市/节假日提前收盘，`self.td` 取前两行固定间隔在午休两侧会把普通跨午休 bar 或尾盘 bar 的 `is_overnight` 分类搞错——静态源码逻辑（`target_dt = t + N·td` 与 `day_last_dt` 比较）可推断会失真，但具体失真比例标为**待验证**（当前禁用结论已足够，无需为此重开）。
- **性能外推边界**：§9 性能与 RSS 仅为固定合成规模（500 股 × 500 日 × 20 暴露，单 alpha 与 20 alpha 串行批）在单台 Apple M5 上的两轮换进程样本；未测不同列数/行数 scaling、未测多进程并发内存争抢、未测 `plot_*` 绘图与 HTML 落盘耗时。所有性能数字只代表当次样本。
- **上游 `preprocess_for_neutralization` 的 `how="horizontal"` 位置拼接对齐风险**：静态可见 `APr_utils.py:1158` 用 `pl.concat(..., how="horizontal")` 拼接 dummy 表，`Exposures.py` 本身未调用该函数，此处只作为 #406 wrapper 行业编码纪律的背景证据，不在本票重复评估 `multiOLS`（#406 已另有受限 wrapper 规则）。
- **新接口设计未实施**：§11 的新模块签名与语义为建议稿，尚未在 AP fork 编写代码或跑测试；后续若立项需在 `daanZao/AlphaPurify` 建独立 issue/分支，按 #406 门禁验收后再回来评估辅助扩展。

---

## 13. 一键复现命令与验证记录

### 13.1 准备隔离源码副本与一键运行命令

在任意目录执行（只需要一个装有 #403 锁定依赖组合 `polars==1.35.2, pandas==2.2.3, numpy==1.26.4, plotly, pyarrow...` 的**已有**隔离 AP venv Python，不向其中安装任何新包）：

```bash
# 1. 从只读 AP checkout 的固定 commit 导出干净源码副本到临时目录（不带 .git）
AP_ORIG=/Users/noasasme/Documents/workspace/github/AlphaPurify
WORK=$(mktemp -d /tmp/probe-453-repro.XXXXXX)
mkdir -p "$WORK/ap_src" "$WORK/run"
git -C "$AP_ORIG" archive ca5aa85553f343f66b864b5ea0387ecaeff2b6c5 | tar -x -C "$WORK/ap_src"

# 2. 一键运行（脚本内已设 sys.dont_write_bytecode=True 并封禁 socket 连接）
VENV_PY=/Users/noasasme/.pi-desktop/scratch/008eecbc-bc03-4fe1-bdff-0580a241b286/venv-454-ap/bin/python
VENV_PKG=/Users/noasasme/.pi-desktop/scratch/008eecbc-bc03-4fe1-bdff-0580a241b286/venv-454-ap/lib/python3.11/site-packages/alphapurify
WT=/Users/noasasme/.pi-desktop/scratch/41ad31b4-f32c-49c4-8914-36d9c2eb87d5/wt-453

cd "$WORK/run"
PYTHONDONTWRITEBYTECODE=1 "$VENV_PY" "$WT/files/research-453/probe_exposures.py" \
    --ap-src "$WORK/ap_src" \
    --ap-commit ca5aa85553f343f66b864b5ea0387ecaeff2b6c5 \
    --venv-ap-pkg "$VENV_PKG" \
    --out "$WORK/run/results.json" \
    --work-dir "$WORK/run/work"
echo "exit=$?"   # 全部通过时 exit=0，stdout 末行打印 SUMMARY_JSON
```

可选快速只跑数值对拍与边界（跳过 4 组性能子进程，约几秒）：在末尾加 `--skip-bench`。

脚本 exit code 条件：`reference_selftest.passed`（<`1e-10`）且 15 组手算配置全部 `max_abs_err <= 1e-12` 且日期集合精确匹配、Pure 相关输出 < `1e-12`、时间对齐 8 组手算全部通过、以及 `summary.expected_evidence_checks` 中 20 项关键失败/异常/不变性证据全部按预期复现（任一项不符即 exit 1）。

### 13.2 正式运行与干净环境复跑结果核对

- **正式运行（生成入库的 `results.json`）**：exit code = **0**；`SUMMARY_JSON` 中 `handcheck_all_configs_pass_tol_1e_12=true`（15 组，整体最大误差 `1.016547956922409e-15`），`time_alignment_all_handchecks_pass=true`，`selftest_pass=true`，`expected_evidence_all_pass=true`（20/20 项为 `true`），`script_exit_success=true`。
- **干净环境复跑**：重新执行 `git archive HEAD | tar -x` 到全新目录 `ap_src_rerun`、全新 `cwd` 与全新 `--work-dir` 完整运行（含性能子进程）：exit code = **0**，同样 `SUMMARY_JSON` 全部通过；用脚本比对两份 JSON：
  - 除 `performance` 段耗时/内存字段外的 **所有 sections 字典完全相等（`True`）**（含所有手算最大误差、异常类型与消息、行数、分母数、相关矩阵反例数值）；
  - `meta` 静态字段（AP commit、`Exposures.py` SHA256、依赖版本、静态计数、机器信息、venv F1–F4 对比）完全相等；
  - `summary` 完全相等（含 `expected_evidence_checks` 全 20 项为 `True`）。
- **隔离收尾核对**：原 AP checkout HEAD、branch、`git status --porcelain` 与基线文件逐字节一致，`__pycache__`/`*.pyc` 计数为 `0`；主仓工作区文件与 `.venv` 未做任何改动；worktree 内仅新增本票 `docs/research/2026-12-26-alphapurify-exposures-probe.md` 与 `files/research-453/{ref_model.py,probe_exposures.py,results.json}`。
