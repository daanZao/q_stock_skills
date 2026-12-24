# 本地 PG 价量 / ST / 行业 / 指数与基准底座只读实测核查（含 PIT 真实性）

- 关联票：`daanZao/q_stock_skills` issue **#397**（Wayfinder 地图 #394 子票，供 #400、#404、#401、#408 决策引用）
- 核查日期：**2026-12-24**（Asia/Shanghai）
- 目标库：`qstock_prod`（PostgreSQL `18.7 (Postgres.app)`，数据库大小约 4,167 MB；`localhost` 本地连接）
- 分支与基线：`research/397-local-pg-factor-base-audit`，基线 `5d6d1b52ad166d5f0efaf9bbeb64c79c7f84b17f`
- 机器可读汇总：本分支 `files/research-397/audit-metrics.json`（约 86 KB 紧凑 JSON；因 `.gitignore:15` 忽略 `files/`，按票内交付要求以 `git add -f` 仅强制加入这一个文件）

## 目录

- §0 方法、安全边界与本地只读证据来源
- §1 结论速览（13 条直接裁决表）
- §2 必查项 1：价格与复权一致性（`preclose`/`change_percent`/VWAP/`turnover_rate`/`tradestatus`/停牌/幸存者偏差）
- §3 必查项 2：非 PIT 锚、`value_origin`、`qfq_anchor_date`、`DELTA`/`RANK` 影响、pending 与混合隔离
- §4 必查项 3：`is_st` 精确分界与根因、非 ST Universe 还原（LOCF 等）、涨跌停阈值与主板 ST 5%→10% 切换
- §5 必查项 4：申万行业 `sw_industry_class`（Top 20、`1990-01-01` 真相、代码体系、`board_code`、PIT 真实性与 50KB 截断）
- §6 必查项 5：`index_daily` 基准与交易日缺口、前收取法、`sw_industry_meta` 与 `sw_board_valuation`（含权重/T+1 边界）
- §7 跨类别因子回测可用性矩阵与窗前 Parquet staging 契约建议
- §8 待验证项清单（V1–V7）｜§9 建议毕业新票（G1–G6，未自行建票）｜§10 范围差异、验证断言与工件清单

---

## 0. 方法、安全边界与一手证据分级

### 0.1 数据库与网络纪律

1. 使用项目虚拟环境 Python `/Users/noasasme/Documents/workspace/project_q_stock/q_stock_skills/.venv/bin/python` + `psycopg2` **直连**，连接参数固定为：
   ```python
   psycopg2.connect(
       host="localhost", dbname="qstock_prod",
       options="-c default_transaction_read_only=on -c statement_timeout=25000",
       connect_timeout=10,
   )
   ```
   - `statement_timeout` 按本轮执行代理指令取 `25000` ms（#397 正文写 20,000 ms；全程无一条查询触发超时）。
   - 每次建连先 `SELECT current_setting('transaction_read_only'), current_setting('default_transaction_read_only'), current_setting('statement_timeout')` 断言前两值为 `'on'`，否则立即关闭连接。每条 SQL 执行后显式 `rollback()` 释放快照与游标。
   - 客户端 SQL 守门器仅放行 `SELECT` / `WITH` / `EXPLAIN` / `SHOW`，正则拒绝 `INSERT/UPDATE/DELETE/MERGE/CREATE/ALTER/DROP/TRUNCATE/COPY/CALL/DO/EXECUTE/SET` 等关键字及 `SELECT ... INTO`、`FOR UPDATE`。
   - **零数据库写入**：全程未执行任何 DML/DDL；**未调用 `ensure_schema` 或仓库任何 repository 写函数**；未运行 `pytest`（避免清空 `qstock_test`）；只读取了 `information_schema` / `pg_class` / `pg_indexes` 元数据与业务表 `SELECT`。
   - **零证券上游请求**：未 import 或调用 baostock（含 login）、akshare 网络接口、fuyao HTTP、妙想 mx。本轮所有结论来自本地 PG 只读 SQL、本地源码/DDL/文档和本地已归档文件。
   - 稳定性核验：首查时间 `2026-12-24 11:50:41.495649+08:00`；`stock_daily_qfq` 的 `max(updated_at)` 为 `2026-12-24 10:15:37.952504+08:00`（早于首查时间），核查首尾 `count(*)=13,152,637`、`count(DISTINCT stock_code)=5,227` 完全一致，核查期间日线表无并发写入导致口径漂移。

### 0.2 本地已归档一手响应与文件（只读，无网络）

`stock_daily_qfq` 在 `20261207` 之前没有本地 `stock_daily_raw` 原始价格行，仅靠 `stock_daily_qfq` 无法独立验证 raw 价与除息因子。为覆盖 2015 / 2018 / 2021 / 2025 的**真实除权除息日与原始价**，本报告额外只读使用以下**本地已存在的历史工件**（全部在本地磁盘解压/读取，零上游请求）：

| 本地工件 | 规模 / 口径 | SHA-256 / 说明 |
| --- | --- | --- |
| `tests/fixtures/StockClassifyUse_stock.xls`（worktree 内仓库 fixture） | 1 个 sheet，12,929 数据行、5,934 股；表头 `股票代码/计入日期/行业代码/更新日期` | `b107b82ad5c7145541b6e7d34c387cb311c818383f20158d6050fecee0471b2b`；与 DB `sw_industry_class` 的 `(stock_code, board_code, effective_date)` 三元组双向差集均为 **0** |
| `.scratch/qfq_sample_208/run/raw/`（主工作区本地缓存，#208 于 2026-11-20 实抓归档） | 20 只代表股的 `raw` / `qfq` / `factor` 各一份 `.json.gz`，共 60 个文件；覆盖 2005-01-04 至 2026-11-19（窗口口径见 `docs/research/2026-11-20-qfq-event-reanchor-sample-208.md:3,9-13,20-39`） | 例：`sh.600519_raw.json.gz` SHA-256 `34d77b5851b4ece7867bebe9df6945afa0474f8bfe6a710fdeae4bd6a6eb81d7`。该批 20 股中 `000016`、`600200` 在现 `qstock_prod.stock_daily_qfq` 中 0 行，其余 **18 股**在 2012-01-04–2026-11-19 与现库 `stock_daily_qfq` 对齐共 **46,668 个股票日**，全部 `adjustflag=2` 且非 58 只混合股、非 9 只 pending 股 |
| `files/direct-delivery-223_20120101_20261204/families/qfq/data/stock_list.jsonl.gz`（主工作区本地冻结工件） | 冻结 `stock_list` 5,582 行，列为 `stock_code, stock_name, source` | `737a55bb3bf097356338e64d20859225b7249eac5cd17dd1b87dba76578aca73`；用于判定现库 `stock_list.stock_name` 的快照时点 |

证据分级约定：**PG 只读 SQL 实测**与**本地原始响应归档逐行对拍**为一手实测；源码/DDL 给精确 `路径:行号`；既有文档只作背景与历史时点证据。代码事实与文档措辞不一致处一律以源码与实测数据为准并在文中显式指出。

---

## 1. 结论速览（给 #400 / #404 / #401 / #408 的直接裁决）

图例：✅ 可直接用（在指定边界内）｜⚠️ 近似可用但必须披露｜❌ 不能按该口径直接用（有前视、失真或严重缺口）。

| # | 核查主题 | 一手实测核心数字 | 回测口径裁决 |
| --- | --- | --- | --- |
| 1 | `preclose` 与 `change_percent` | `preclose` 与当日 `close` 乘同一复权乘数 `m_t`：`preclose_q/preclose_raw ÷ (close_q/close_raw)` 最大相对差 **1.24e-12**（46,668 行）。干净非除息日 `preclose_q == prev_close_q` **精确相等**（16,297 对最大相对差 `0.0`）。干净行 `change_percent` 与 `(close/preclose-1)*100` **100% 吻合**（误差 ≤ `7.38e-5` 个百分点，来自 4 位小数舍入） | ✅ `preclose` 是**当日前复权尺度除权参考价**（非 raw 昨收）；✅ `change_percent` / `close/preclose-1` 是正确除息后收益；❌ 不能把 `preclose` 当 raw 价反推复权因子 |
| 2 | pending / 混合尾行的收益断点 | `20261201`–`20261223` 共 **11 行** `close/prev_close_q-1` 与 `change_percent` 偏离 > `0.001` pp（最大 **2.2751 pp**，`300641` 在 `20261223` 真涨跌 `-3.4594%` 但跨昨收算出 `-5.7345%`）：**9 行 = 全部 9 只 pending 股当日**（误差 100% 触发），**2 行 = 混合股尾部 `301158`(`20261215`)、`301210`(`20261222`) 除息日**（最大 0.7207 pp）；同批行 `close/preclose-1` 误差 **0 行** > `0.0001` pp | ❌ 对 pending / 混合股跨断点窗口使用 `CLOSE/DELAY(CLOSE,n)` 或 `DELTA`；✅ 若仅看单日，`close/preclose` 与 `change_percent` 自洽。剔除混合 58 股 + pending 9 股后其余 **5,157 只**（12-23）无断点 |
| 3 | 量额口径与 VWAP 折算公式 | `volume` 为股（67,908/67,908 与 raw 全等，历史 46,668/46,668 与归档 raw 全等）；`amount` 为万元（`amount_db = amount_元/10000` 最大相对差 `2.22e-16`）。精确公式 **`vwap_qfq = (amount*10000/volume) * (close_qfq/close_raw)`** 在 Dec 原始窗口 67,842/67,842 与五年样本（5 年分别 2,365 / 2,809 / 3,888 / 3,876 / 3,431 个交易股票日）**100% 落在 qfq `[low,high]` 内**（相对容差 1e-6）；朴素 `raw_vwap` 落 qfq `[low,high]` 比例五年仅 **12.09% / 9.36% / 17.21% / 47.76% / 68.20%**，朴素 VWAP 相对误差中位数 2015 达 **67.55%**、最大 **345.69%** | ❌ 严禁原始 VWAP 与 qfq 价直接混算；⚠️ 公式本身精确成立，但折算需要 `close_raw`（或复权乘数 `m_t`） |
| 4 | 库内 `raw_close` / 复权乘数可恢复性 | `stock_daily_raw` 只有 **`20261207`–`20261223` 13 个交易日、67,908 行**；`stock_qfq_event` 仅 **81 行 / 81 股**，`ex_date` 仅 **`20261207`–`20261222`**；legacy 表 `stock_daily`、`stock_adjust_factor`、`stock_daily_hfq` 均为 **0 行**。已实测 `preclose_q/preclose_raw` 与 `close_q/close_raw` 恒等 → **`stock_daily_qfq` 内部列不含可分离 `m_t` 的信息** | ✅ `m_t = 1` 的最新尾部段（Dec 窗口交易行 **67,443/67,842 = 99.41%**）`close_q` 即 raw 价，`vwap_qfq = vwap_raw`；❌ 仅靠 PG 对更早历史段精确折 qfq VWAP（须补本地 raw/factor 工件、或将 VWAP 因子限定于尾部/改用比值因子并披露） |
| 5 | `turnover_rate` 与停牌形态 | `turnover_rate` 单位是**百分数 %**：600519 在 `20261223` `volume=3,046,139`、`turnover_rate=0.2437`，隐含流通股本 `volume/(turn/100)=1,249,954,452` 股（2026-11 月均值 12.500 亿股、CV `8.67e-5`）。2015-01-05～09 周样本 **11,815** 行中 `turnover_rate` NULL **1,057**（**8.9463%**）= `tradestatus=0` **1,057** 行，`ts=1` 的换手 NULL 为 **0**。全表 `ts=0` **309,519** 行中 `turnover` NULL **309,413**（99.9658%，另有 **106** 行 `ts=0` 换手非空）；`ts` 全表无 NULL | ✅ `turnover_rate` 是百分数原值；⚠️ 停牌行量/额/换手/涨跌形态跨时代不同（`volume=0` 300,642 行、`volume IS NULL` 8,875 行、`volume>0` 2 行），引擎判停牌应以 `tradestatus=0` 为准而非 `volume IS NULL` |
| 6 | 非 PIT 锚与 `DELTA`/`RANK` | `value_origin`：`upstream_qfq` **13,018,563（98.9806%）**、`raw_identity` **82,854（0.6299%）**、`local_reanchor` **51,220（0.3894%，仅 19 股）**；`source` 100% 为 `baostock`。每股非空 `qfq_anchor_date` 只有 **1 个值**（5,169 股），全市场共 **15 个锚日期**（`20261201` 覆盖 5,066 股；其余 14 个日期覆盖 103 股），NULL 锚集中在 58 只混合股（62,800 行）。未来分红重锚对 `t0` 与 `t0-n` 乘同一 `K_i`（两端比值差 ≤ `5.47e-13`）→ 收益率不变、`DELTA` 乘个股后视因子 `K_i`（本样本 `K_min=0.2323`）；69 个月末截面 `DELTA_20` 实测 **6,487 对中 156 对排名反转（2.405%）** | ✅ 比值/收益率类因子（除权连续段）不受统一重锚缩放影响；❌ 含未归一绝对价格差 `DELTA(CLOSE,n)`、`CLOSE-DELAY(CLOSE,n)` 若直接对非 PIT qfq 用截面 `RANK` 存在前视重锚扭曲（必须经 #395 勘误确认原式是否含价格差及归一化，并披露非 PIT 锚） |
| 7 | 混合隔离 / pending 规模与查询陷阱 | 混合隔离 **58 股**（5,227 股的 1.1096%），`adjustflag=3` **6,759 行**；58 股共用同一提交窗口 **`20120101`–`20261201`**（run `qfq-20261205T035137Z-8f15916a`，2026-12-05 11:51:37–50+08 提交）。窗内 **61,872 行**（含 **55,113 行纯 `adjustflag=2`** 与 6,759 行 `3`）全部 `qfq_anchor_date=NULL`；窗后 `20261202`–`20261223` 又追加 **928 行** `raw_identity`（每股 16 行），故这 58 股全部 **62,800 行**锚均为 NULL。pending 为 **9 股 / 9 行**（全在 `20261223`，全为 `reanchor_pending`，`factor_unverified=0`），与 58 混合股 **0 重叠**。`query_daily_qfq` 对 58 混合股只要查询窗与 `20120101`–`20261201` 相交即整窗报 `mixed_adjustflag`；仅查 `>=20261202` 会返回 928 尾行 | ✅ 全历史回测剔除 **58 + 9 = 67 股**后干净股票池 **5,160 只**（12-23 当日有行干净股 **5,157 只**）；❌ 直读 SQL 只写 `adjustflag=2`（会误纳隔离窗内 55,113 行）；⚠️ 若只查 `>=20261202` 窄窗经 MCP 拿混合股尾行，须自行识别 `qfq_anchor_date IS NULL` / 剔除这 58 股 |
| 8 | **`is_st` 缺口精确分界与根因** | **精确分界日 = `20261202`**（不是 12-07）。`trade_date <= '20261201'` 全部月份 `is_st` 非空率 **100%**，且值域严格 `{0,1}`（全表 `0` 有 12,752,005 行、`1` 有 317,560 行、NULL 83,072 行，无其他值）。NULL 共 **83,072 行**：`raw_identity` **82,854 行（100% NULL）** + 曾以 `raw_identity` 写入后被乘算改为 `local_reanchor` 的 **218 行**；`upstream_qfq` **0 行 NULL**。12 月全月 88,806 行中 NULL 83,072（93.5432%）、非空 5,734；`20261223` 仅 **1 行非空（`is_st=0`）**，`is_st` NULL **5,223/5,224（99.9809%）** | ✅ `<=20261201` 用 `is_st=0` 直接还原逐日历史非 ST（有真实戴帽/摘帽变迁：0→1 共 745 次、1→0 共 674 次）；❌ `>=20261202` 直接过滤 `is_st=0`（12-23 只剩 1 只股票） |
| 9 | 近期非 ST 还原线索与涨跌停阈值 | `stock_list.stock_name` 实为 **2026-12-12 10:55 冻结名称快照**（既非 12-23 当前名也非历史 PIT 名）：5,224 行 `baostock` 的 `updated_at` 全为该时刻，另 357 行为 12-11 `akshare` BSE 行；与 12-04 冻结工件有 62 个名称不同（其中含空格/全半角规范化及 ST 变动）。LOCF（每股最近非空 `is_st` 顺延）覆盖 **83,072/83,072（100%）** NULL 行，12-23 得 **190 ST / 5,034 非 ST**，与 12-12 名称快照仅 **5 只**分歧。`zt_pool`（`pool_type='zt'`）非空 `is_st` 与重叠期日线 `is_st` **17,103/17,103（100%）一致**，但只覆盖 12-02～23 NULL 行的 **214 / 83,072（0.2576%）**。主板非 ST 涨停 `change_percent` 集中 `[9.8,10.2]`；创业板 300/301 在 **`2020-08-24`** 精确切到 20% | ⚠️ `20261202`–`20261223` 非 ST 只能用 LOCF 近似（约 0.1% 量级个股误差，需披露）；❌ `stock_list.stock_name` 直接当历史 PIT ST；❌ 用日涨跌幅阈值还原 ST 身份（12-01 主板 ST 中 **83.33%** `|chg|<=4.5%`） |
| 10 | **主板 ST 涨跌幅规则已变（新发现）** | 主板 `is_st=1` 在 **2023-01 至 2026-06** 每月 `abs(change_percent)>5.5` 几乎恒为 **0**，5% 峰值显著；**`2026-07-03`（周五）沪 0/68、深 0/79 超 5.5%**，**`2026-07-06`（周一）沪 18/68（26.47%）、深 18/79（22.78%）超 5.5%，5% 涨停簇当日归零（沪 0、深 0）**；之后 2026-07-06～12-01 无任何股票有 ≥3 天落在 `[4.85,5.15]`（0 只），而 10% 区间 `[8,11]` 呈 10% 峰值（0.5% 步长 bin：`[9.5,10)` 110 行、`[10,10.5)` 146 行） | ❌ **严禁 2026-07-06 起继续按主板 ST 5% 判涨跌停/不可成交**（实测 2026-07-06 起沪深主板 ST 切换为 10%；创业板/科创板 ST 实测仍允许 20% 波动）；这也是 #408 `tradable_sim` 与旧文档“ST 5%”表述的硬纠偏项 |
| 11 | **幸存者偏差（严重、本次新增量化）** | `stock_daily_qfq` 5,227 股中 **5,224 只**尾日 = `20261223`，仅 **3 只**尾日在 12-03～12-11（全为退市 `*ST`：`688121`、`688496`、`002717`），**0 只**尾日早于 `20261201`；2015-01-05～09 的 **2,363 只股票 100%** 存活到 2026-12（2,362 只到 12-23，1 只到 12 月上旬）。申万字典中有、而 qfq 整表 **0 行**的沪深（首字符 0/3/6）股票共 **353 只**；在申万历史有效归属股票中，qfq 整表缺失比例在 `2012-12-31` 为 **12.01%（306/2,549）**、`2015-12-31` 为 **11.33%（328/2,895）**、`2020-12-31` 为 **8.10%（347/4,282）**。`000016`、`600200`、`000003` 均 0 行；源码 `src/qstock_cli/adapters/baostock_adapter.py:63` 明确过滤 `status != "1"`（退市股） | ❌ 把 `stock_daily_qfq` 2012–2025 横截面当作“当时全部沪深 A 股”做无偏回测（系统性排除已退市股票，带来显著生存者前视）；⚠️ 首版研究若使用该库，必须在 Spec 蓝本与结果中显式披露为**当前存活 Universe 近似回测**，严格历史 Universe 需外部含退市历史清单/日线补齐 |
| 12 | 申万行业 `1990-01-01`、PIT 与代码体系 | `effective_date='1990-01-01'` 只有 **12 行 / 12 股**（占 12,929 行的 **0.0928%**）；只有 1 条记录的股票 **2,020 只**中 `1990-01-01` 为 **0 只**。12 行在官方 xls 原单元格就是日期序列 **`32874.0`**（Excel `1990-01-01`），本地 `src/` 源码 **0 处**合成该日期；写链是**按 xls 整表 DELETE+重插**，不是本地差异累积。`board_code` **100% 是三级分类代码**（`801` 开头 0 个、尾 `00` 0 个），一级/二级前缀可派生；沪深 qfq 活跃截面一级组数随时代为 **23 → 28 → 31**（在 `2021-07-30` 精确切到 31）。但：① 只有 `计入日期` 无调出日期（`exit_date`），全字典 `as_of` 股票数随时间单调增至 5,934（含早已退市股）；② xls `更新日期` 95.46% 晚于 `计入日期`（2012 活跃行 100% 的 `更新日期` 在 2012 后、2,394 行为 `2015-10-27` 批量维护），不可作知识时点过滤；③ 库内无文件版本快照，现文件内容截止 `2026-10-14`；④ meta `name` 为新版名称非 PIT 且与 `801xxx` 代码 0 重合；⑤ MCP `query_board_data` 50KB 截断全量查询只返回 **前 269 / 5,934 行（4.53%）** | ⚠️ `effective_date` **不是**导入合成日（12 行是 xls 自带底档起始值），历史 `计入日期` 序列本身真实且与官方 xls 一致，**与当日 qfq 股票 inner join 后可做行业分组中性**（覆盖率 99.61%～100%，代码分组不要用名称）；❌ 称为“严格 as-known-at-T 双时态 PIT”（存在事后修订无快照、无调出轴、文件版本滞后与 50KB 截断风险） |
| 13 | 指数基准与 `sw_board_valuation` | `000300` / `000905` / `000852` 均为 **5,337 行**，`20050104`–`20261223`，交易日数 5,337；`000001` 上证指数 `19901219`–`20261223` 共 8,781 行。`20120101`–`20261223` 交易日轴 `000001` 为 **3,636 天**，三指数各 3,636 天，**缺口 0、多余 0**；`open/high/low/close` NULL **0**，`source` 100% `'tencent'`；仅首日 `change_percent` NULL。无 `preclose` 列，`LAG(close)` 与 `change_percent` 最大误差 **≤ 1.10e-5 pp**。`sw_industry_meta` **L1 38 / L2 197 / L3 561（总 796）**；`sw_board_valuation` 只有 **4 个不连续交易日**（`20261217, 20261218, 20261222, 20261223`）、648 行，每天 **31 L1 + 131 L2 = 162 板块** | ✅ 中证500（`000905`）及 000300/000852 基准**点位/收益序列**直接可用，前收用同指数 `LAG(close)`；❌ 库内无指数成分权重表/历史成分表，`sw_board_valuation` 仅 4 天且为 `801xxx` 指数口径与行业总市值，不能构建 2012–2025 历史基准权重向量或历史行业估值序列 |

---

## 2. 必查项 1：价格与复权一致性（`stock_daily_qfq`）

### 2.1 表结构、索引与总体覆盖（实测）

DDL 见 `src/qstock_cli/sql/021_stock_daily_qfq.sql:4-37`：
- 主键 `(stock_code, trade_date)`（第 25 行），另有单列日期索引 `idx_stock_daily_qfq_date (trade_date)`（第 36-37 行）；按单票全历史读取走主键索引，按全市场截面/日期段读取走日期索引，避免多次无谓全表排序。
- `trade_date` 为 `text`（`yyyymmdd`）；OHLC 与 `preclose` 为 `numeric(30,10)`（第 7-11 行）；`volume bigint`（第 12 行）、`amount double precision`（第 13 行，单位万元）；`adjustflag` 约束 `(2, 3)`（第 26 行）；`value_origin` 约束 `('upstream_qfq','raw_identity','local_reanchor')`（第 27-29 行）；`adjustment_status` 约束 `NULL / 'factor_unverified' / 'reanchor_pending'`（第 30-33 行）。

SQL 口径摘要：

```sql
SELECT count(*), count(DISTINCT stock_code), min(trade_date), max(trade_date),
       count(*) FILTER (WHERE trade_date='20261223') AS max_d_rows,
       count(*) FILTER (WHERE adjustflag=3), count(DISTINCT stock_code) FILTER (WHERE adjustflag=3),
       count(*) FILTER (WHERE adjustment_status IS NOT NULL),
       count(DISTINCT stock_code) FILTER (WHERE adjustment_status IS NOT NULL),
       min(created_at), max(updated_at)
FROM stock_daily_qfq;

SELECT adjustflag, value_origin, count(*) AS rows, min(trade_date), max(trade_date)
FROM stock_daily_qfq GROUP BY adjustflag, value_origin ORDER BY adjustflag, value_origin;
```

| 指标 | 实测值 |
| --- | --- |
| 总行数 / 总股票数 | **13,152,637** 行 / **5,227** 只（实测精确计数，非 `reltuples` 估计值） |
| 日期范围 / 最新日行数 | **`20120104` – `20261223`**；`20261223` 当日 **5,224** 行（总股票数 5,227 中另 3 只尾日分别为 12-03、12-10、12-11） |
| `adjustflag=2` 行数 | **13,145,878** 行（99.9486%），`value_origin` 分布于全部三类 |
| `adjustflag=3` 行数 / 股票数 | **6,759** 行（0.0514%）/ **58** 只，且 **100% `value_origin='upstream_qfq'`**（6,759 行日期 `20120104`–`20260424`） |
| 按 `value_origin` 行数（重叠股票数不可相加） | `upstream_qfq`：**13,018,563** 行（98.9806%）、5,208 股、`20120104`–`20261223`；`raw_identity`：**82,854** 行（0.6299%）、5,224 股、`20261202`–`20261223`；`local_reanchor`：**51,220** 行（0.3894%）、**19** 股、`20120104`–`20261221` |
| `source` 列 | 三种 `value_origin` 下 `source` **全部为 `'baostock'`**（`13,152,637 / 13,152,637 = 100%`），无其他 `source` 值 |

代码对照：初始化/刷新按窗口 `DELETE + INSERT` 写入上游响应，`is_st` 取 `row.get("isST")`（`src/qstock_cli/repository.py:71-107`，尤其第 86 行）；`initialize_daily_qfq` 强制校验每行 `adjustflag == 2`（`src/qstock_cli/tools_daily.py:116-131`）。`adjustflag=3` 来源于已退役的历史混合导入批次（详见 §3.4），现行通用 backfill 只接受 `adjustflag=2`（`src/qstock_cli/qfq_backfill.py:136-153`）。

### 2.2 `preclose` 是否前复权、`change_percent` 关系与真实除息日核验

#### 2.2.1 全市场干净 `adjustflag=2` 行按年份实测

SQL 口径摘要（对每年切片用窗口函数按股票取 `LAG(close)`，仅统计 `tradestatus=1`、`adjustflag=2`、`qfq_anchor_date IS NOT NULL`（排除全部 58 只混合隔离股锚为空的所有行）且前值非空的行）：

```sql
WITH w AS (
  SELECT stock_code, trade_date, close::float8 AS c, preclose::float8 AS pc,
         change_percent AS chg, tradestatus AS ts,
         lag(close::float8) OVER (PARTITION BY stock_code ORDER BY trade_date) AS prev_c
  FROM stock_daily_qfq
  WHERE qfq_anchor_date IS NOT NULL AND trade_date BETWEEN :buf_start AND :year_end
)
SELECT count(*) AS n, count(*) FILTER (WHERE pc = prev_c) AS pc_eq_prev_exact,
       max(abs(chg - (c/pc-1)*100)) AS max_abs_chg_minus_pc_formula,
       count(*) FILTER (WHERE abs(chg - (c/pc-1)*100) <= 7.5e-5) AS chg_matches_pc,
       count(*) FILTER (WHERE abs(chg - (c/prev_c-1)*100) > 1e-4) AS chg_vs_prevc_gt_1e4
FROM w
WHERE trade_date BETWEEN :year_start AND :year_end AND ts=1 AND prev_c > 0 AND pc > 0
GROUP BY ();  -- 分年各执行一次，:buf_start 取上年 12-15 以覆盖 1 月首个交易日 LAG
```

| 年份窗口 | 样本行数 `n`（`ts=1, af=2, 有前值`） | `pc = prev_c` 精确相等行数（占比） | `chg` 与 `(c/pc-1)*100` 偏差 ≤ `7.5e-5` 的行数 | 最大 `abs(chg - (c/pc-1)*100)`（百分点） | `chg` 与 `(c/prev_c-1)*100` 偏差 > `1e-4` pp 的行数 / 最大偏差 |
| --- | --- | --- | --- | --- | --- |
| 2015（`20150101`–`20151231`） | 525,487 | 523,791（**99.6773%**） | **525,487（100%）** | `7.377e-5` | 496 / `0.000848` pp |
| 2018（`20180101`–`20181231`） | 766,956 | 764,304（**99.6542%**） | **766,956（100%）** | `3.365e-5` | 304 / `0.001301` pp |
| 2021（`20210101`–`20211231`） | 1,011,181 | 1,008,063（**99.6916%**） | **1,011,181（100%）** | `5.000e-5` | 332 / `0.000675` pp |
| 2025（`20250101`–`20251231`） | 1,226,338 | 1,221,786（**99.6288%**） | **1,226,338（100%）** | `5.000e-5` | 232 / `0.000186` pp |
| 2026-12-01～23（干净锚） | 87,725 | 87,614（**99.8735%**） | **87,725（100%）** | `5.000e-5` | 9 / **2.2751 pp**（即 9 只 pending 股） |

注意：2015/2018/2021/2025 中 `chg` 与 `(c/prev_c-1)*100` 偏差 > `1e-4` 的极少量行，偏差全部在 `0.00012`～`0.0013` **个百分点**之间（源于 `preclose` 与 `prev_close` 各自 10 位小数舍入及上游 6 位 `foreAdjustFactor` 舍入），不是真实除息跳变；而 2026-12 的 9 行偏差达 `0.12`～`2.28` 个百分点，全部是 `20261223` 的 pending 股（见 §2.2.3 与 §3.3）。在各年切片中检查股票上一有行日期是否等于上证指数（`index_daily` `000001`）前一交易日，五年结果 `prev_row_not_prev_calendar_day` **全为 0**（这些样本里行号 `LAG` 未跨越停牌缺日）。

#### 2.2.2 与本地 raw 归档逐行对拍：证明 `preclose` 是前复权尺度、量额是原始尺度

对 #208 本地归档的 20 股（剔除在 qfq 完全无行的 `000016`、`600200` 后 **18 股**），在 `2012-01-04`–`2026-11-19` 与现库 `stock_daily_qfq` 对齐 **46,668 个股票日**（全部为干净非混合 `adjustflag=2`、`qfq_anchor_date` 非空行）。用归档 `factor` 表按 `dividOperateDate` 取每日生效 `foreAdjustFactor`（分段常数，最新事件段为 1），公式 `raw(t) × fore(t)` 与归档直接 `qfq(t)` 在 `600519`、`000001`、`688300` 上共 7,472 个交易日的最大相对误差为 **`2.22e-16`～`3.33e-16`**（与 `docs/research/2026-11-20-qfq-event-reanchor-sample-208.md:11,108-113,135-144` 一致）。

对这 **46,668 行**把现库 qfq 与归档 raw 逐列对比（定义 `m_t = close_qfq(t) / close_raw(t)`）：

| 检验项 | 实测结果（`n = 46,668`） | 结论 |
| --- | --- | --- |
| `volume_qfq` vs `volume_raw` | **46,668 / 46,668 完全相等**（含 NULL 位置一致） | `volume` 是原始未复权股数 |
| `amount_qfq` vs `amount_raw(元) / 10000` | 非空处最大相对差 **`2.22e-16`**，NULL 不一致 **0** 行 | `amount` 是原始成交额（万元），未复权 |
| `turnover_rate_qfq` vs 归档 `turn` | 最大绝对差 **`0.0`**，NULL 不一致 **0** 行 | 换手率原始口径，不随 qfq 价格缩放 |
| `change_percent_qfq` vs 归档 `pctChg` | 最大绝对差 **`0.0`** | `pctChg/change_percent` 是 raw 源原值（除息收益） |
| `tradestatus` / `is_st` vs 归档 raw 的 `tradestatus` / `isST` | `tradestatus` **46,668/46,668 相等**；`is_st` **46,668/46,668 相等** | `is_st` 为历史逐日 `isST` 原值 |
| **`m_preclose = preclose_qfq/preclose_raw` vs `m_close = close_qfq/close_raw`** | 最大相对差 **`1.24e-12`**（`>1e-9` 为 0 行） | **`preclose` 与 OHLC 乘同一个当日复权乘数 `m_t`** |

按 raw `preclose` 与前一日 raw `close` 差异 > `0.001` 元判定真实除权除息日（除权参考价相对昨收跳变），在 20 股 2005–2026 样本中共识别 **237 个除息日**，与 `factor` 表 `dividOperateDate` 日期集合交叉核对：**237 / 237（100%）命中因子表 `dividOperateDate`**（不在因子表的为 **0**）。

在五个指定年份（2015 / 2018 / 2021 / 2025 / 2026）的干净 18 股中，共 **67 个可配对真实除息日**（当日与前一交易日均 `tradestatus=1` 且 `adjustflag=2`）与 **16,297 个非除息正常交易日对**，结果：

| 年份 | 真实除息日数（可配对） | 除息日 `preclose_q` vs 前一日 `close_q` 相对差：中位 / 最大 | 除息日 `preclose_q` vs 前一日 `raw close` 相对差：中位 / 最大 | 除息日 `chg` 与 `(close_q/preclose_q-1)*100` 最大偏差（pp） | 非除息日 `preclose_q` vs `prev close_q` 最大相对差 |
| --- | --- | --- | --- | --- | --- |
| 2015 | 8 | `3.86e-7` / `2.63e-6` | **43.41% / 77.56%** | `4.45e-5` | **`0.0`**（2,357 对全部精确相等） |
| 2018 | 10 | `5.62e-7` / `2.23e-6` | **24.80% / 76.59%** | `5.24e-6` | **`0.0`**（2,799 对全部精确相等） |
| 2021 | 14 | `2.57e-7` / `1.16e-6` | **18.83% / 73.86%** | `4.96e-5` | **`0.0`**（3,874 对全部精确相等） |
| 2025 | 18 | `3.50e-7` / `1.06e-6` | **5.62% / 67.18%** | `4.80e-5` | **`0.0`**（3,855 对全部精确相等） |
| 2026（至 11-19 归档段） | 17 | `2.28e-7` / `9.70e-7` | **1.90% / 23.31%** | `4.79e-5` | **`0.0`**（3,412 对全部精确相等） |

**精确机制解读（结合源码与 81 条 `stock_qfq_event` 实证）**：
1. 上游 baostock qfq 关系为 `qfq(t) = raw(t) × fore(t)`（`fore` 以最新因子归一，`preclose` 与 OHLC 同样乘 `fore(t)`），故 `preclose_q = preclose_raw × m_t`，其中 `m_t = fore(t)/fore(T_anchor)`。
2. 本地事件重锚只更新 `< ex_date` 行的五个价格列：`open, high, low, close, preclose = round(price * event_factor, 10)`，并把 `value_origin` 改为 `'local_reanchor'`、`qfq_anchor_date` 推进到事件日（`src/qstock_cli/repository.py:270-295`），`event_factor` 取 `fore_prev / fore_cur`（`src/qstock_cli/tools_daily.py:163-182`）。
3. 对 `stock_qfq_event` 全部 **81 个已处理事件**（`ex_date` 在 `20261207`–`20261222`）与 `stock_daily_raw` 实测：
   - 当日 `close_q / close_raw = m_t = 1.0`（81/81 精确为 1）；
   - **`q.preclose` 与 `r.preclose`（raw 除权参考价）数值完全相等（81/81 差为 0）**；
   - 重锚后的前一日 qfq 收盘 `prev_q.close` 与当日 `q.preclose` 的相对差在 `0`～`5.10e-7` 之间（中位 `2.49e-7`）；前一日 `prev_q.close` 与 `prev_raw.close × event_factor` 最大相对差 `2.2e-16`；
   - `event_factor` 与 `q.preclose / prev_raw.close` 的相对差在 `-5.10e-7`～`+4.92e-7`（来自 6 位小数 `foreAdjustFactor` 精度）；`event_factor` 取值分布 **79 行 ≠ 1、2 行 = 1**（其中一条为 `301661` 于 `20261208` 的事件，前一行 qfq 缺失，当日 `change_percent=372.6751` 为新股首日涨幅）。
   - 因此 `preclose` 是 **T 日除权参考价在当前 qfq 锚下的复权值**，与前一日 qfq `close` 处于同一连续价格尺度；**它不是未复权昨收 `prev_raw.close`**。

#### 2.2.3 典型真实除息日明细与 pending / 混合股断点反例

典型真实除息日（现库 qfq 与归档 raw 按 `(stock_code, trade_date)` 实测连接）：

| 股票 / 除息日 | `m_t` | qfq `close`（raw `close`） | qfq `preclose`（raw `preclose`） | 前日 qfq `close`（前日 raw `close`） | `chg%` | `(q_c/preclose-1)%` | `(q_c/前日q_c-1)%` | `vwap_raw` | `vwap_q` | 朴素 `vwap_raw` 落 qfq `[low,high]`？ |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `600519` `20150717` | 0.77956684 | 177.96731288（228.29） | 175.19985061（224.74） | 175.19990167（251.59） | 1.5796 | 1.579603 | 1.579573 | 227.648821 | 177.467471 | 否（尺度差 28.28%） |
| `300408` `20150522` | 0.45085200 | 23.11067352（51.26） | 24.03041160（53.30） | 24.03034830（107.10） | -3.8274 | -3.827392 | -3.827139 | 52.453002 | 23.648541 | 否 |
| `600000` `20150623` | 0.47100800 | 8.01655616（17.02） | 7.68214048（16.31） | 7.68213159（17.07） | 4.3532 | 4.353158 | 4.353278 | 16.681672 | 7.857201 | 否 |
| `600519` `20180615` | 0.81991100 | 634.06177688（773.33） | 635.53761669（775.13） | 635.53705513（786.13） | -0.232217 | -0.232219 | -0.232131 | 774.398507 | 634.937857 | 否（尺度差 21.96%） |
| `603336` `20180510` | 0.30652500 | 6.82631175（22.27） | 6.63320100（21.64） | 6.63318620（28.33） | 2.91128 | 2.911275 | 2.911505 | 22.423929 | 6.873495 | 否 |
| `002594` `20180817` | 0.32114200 | 13.63247790（42.45） | 13.52650104（42.12） | 13.52649628（42.26） | 0.78348 | 0.783476 | 0.783511 | 42.577369 | 13.673381 | 否 |
| `600519` `20210625` | 0.84969505 | 1777.56203561（2092.00） | 1740.82122183（2048.76） | 1740.82150428（2068.05） | 2.1105 | 2.110545 | 2.110528 | 2079.328513 | 1766.795136 | 否（尺度差 17.69%） |
| `688300` `20210624` | 0.26348800 | 15.72759872（59.69） | 16.25720960（61.70） | 16.25721400（62.20） | -3.2577 | -3.257699 | -3.257725 | 60.722173 | 15.999564 | 否 |
| `300750` `20210705` | 0.51302900 | 266.40056883（519.27） | 266.44161115（519.35） | 266.44159528（519.59） | -0.0154 | -0.015404 | -0.015398 | 516.060495 | 264.754000 | 否 |
| `600519` `20250626` | 0.94426432 | 1340.85533066（1420.00） | 1329.76966757（1408.26） | 1329.76851360（1435.86） | 0.8337 | 0.833653 | 0.833740 | 1421.627780 | 1342.392385 | 否（尺度差 5.90%） |
| `688300` `20250529` | 0.76691300 | 30.04765134（39.18） | 29.44179007（38.39） | 29.44175886（50.41） | 2.0578 | 2.057828 | 2.057936 | 39.089445 | 29.978204 | 否 |
| `000001` `20250612` | 0.92762700 | 10.83468336（11.68） | 10.65843423（11.49） | 10.65843510（11.85） | 1.6536 | 1.653612 | 1.653604 | 11.628146 | 10.786582 | 否 |
| `600519` `20260626` | 0.98306900 | 1148.84392547（1168.63） | 1164.03234152（1184.08） | 1164.03222778（1212.10） | -1.3048 | -1.304810 | -1.304801 | 1182.830356 | 1162.803855 | 否（尺度差 1.72%） |
| `688300` `20260610` | 0.76920800 | 138.60358952（180.19） | 128.48850432（167.04） | 128.48860402（167.54） | 7.8724 | 7.872366 | 7.872282 | 175.021664 | 134.628064 | 否 |
| `000001` `20260612` | 0.97844800 | 10.99775552（11.24） | 10.70422112（10.94） | 10.70421880（11.30） | 2.7422 | 2.742230 | 2.742253 | 11.135074 | 10.895091 | 否 |

**pending 与混合尾行的 `preclose` / 跨昨收收益断裂（2026-12 全月实测）**：

SQL 口径摘要（窗口 `20261125`–`20261223` 计算行号 LAG，输出 `20261201`–`20261223` 分组）：

```sql
WITH w AS (
  SELECT stock_code, trade_date, close::float8 AS c, preclose::float8 AS pc,
         change_percent AS chg, tradestatus AS ts, adjustment_status AS st,
         qfq_anchor_date AS anc, value_origin AS vo,
         lag(close::float8) OVER (PARTITION BY stock_code ORDER BY trade_date) AS prev_c
  FROM stock_daily_qfq WHERE trade_date BETWEEN '20261125' AND '20261223'
)
SELECT CASE WHEN st IS NOT NULL THEN 'pending_row'
            WHEN anc IS NULL THEN 'mixed_quarantine_row'
            WHEN vo='raw_identity' THEN 'clean_raw_identity'
            ELSE 'clean_upstream_or_reanchor' END AS grp,
       count(*) AS rows,
       count(*) FILTER (WHERE ts=1 AND prev_c IS NOT NULL AND abs(chg-(c/prev_c-1)*100) > 1e-3) AS ret_prevc_break,
       count(*) FILTER (WHERE ts=1 AND prev_c IS NOT NULL AND abs(chg-(c/pc-1)*100) > 1e-4) AS ret_pc_break,
       max(abs(chg-(c/prev_c-1)*100)) FILTER (WHERE ts=1 AND prev_c IS NOT NULL) AS max_err_pp
FROM w WHERE trade_date >= '20261201' GROUP BY 1 ORDER BY 1;
```

| 分组（`20261201`–`20261223`） | 行数 | `close/prev_close_q-1` 与 `chg` 偏差 > `0.001` pp 行数 | `close/preclose_q-1` 与 `chg` 偏差 > `0.0001` pp 行数 | `abs(chg - (c/prev_c-1)*100)` 最大值（pp） |
| --- | --- | --- | --- | --- |
| `clean_raw_identity`（锚非空、无 pending 状态行） | 81,917 | **0** | **0** | `0.0000948` |
| `clean_upstream_or_reanchor`（锚非空） | 5,894 | **0** | **0** | `0.0000864` |
| `mixed_quarantine_row`（`qfq_anchor_date IS NULL`，含隔离尾行） | 986 | **2** | **0** | **0.720736** |
| `pending_row`（`adjustment_status IS NOT NULL`） | 9 | **9（100%）** | **0** | **2.275085** |

断点实例（全部发生在事件日当日历史未完成重锚、`preclose` 已用当日 raw 除权参考价而 `prev_close_q` 仍在旧锚时）：

| 股票 / 日期 | 类别 | `prev_close_q` | 当日 `preclose_q` | 当日 `close_q` | `preclose/prev_close-1` | `change_percent` | `(close/prev_close-1)*100` | 跨昨收收益误差（pp） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `300641` `20261223` | pending（`reanchor_pending`） | 12.73 | 12.43 | 12.00 | -2.3566% | -3.4594 | -3.459372 | **-2.2751**（-5.7345 减去 -3.4594） |
| `603589` `20261223` | pending | 17.23 | 17.08 | 16.66 | -0.8706% | -2.4590 | -3.308183 | **-0.8492** |
| `301556` `20261223` | pending | 52.42 | 52.13 | 50.99 | -0.5532% | -2.1868 | -2.727966 | **-0.5412** |
| `301158` `20261215` | 混合隔离股尾行（`raw_identity`，事件重锚被 mixed 门禁拦截） | 11.13 | 11.05 | 11.08 | -0.7188% | +0.2715 | -0.449236 | **-0.7207** |
| `301210` `20261222` | 混合隔离股尾行 | 30.59 | 30.44 | 31.56 | -0.4904% | +3.6794 | +3.170971 | **-0.5084** |

结论：
- 在干净行上，`change_percent` 与 `close/preclose_q - 1` 等价（最大尾差 < `0.0001` pp），且与 `close/prev_close_q - 1` 也几乎一致。
- ADR 0021 所说“当日新行仍然有效”（`docs/adr/0021-raw-qfq-event-reanchor.md:64`）**仅指 T 日新行自身的 `(close - preclose)/preclose` 自洽**；一旦回测因子写成 `CLOSE / DELAY(CLOSE, n)` 或 `DELTA(CLOSE, n)`，只要 `n` 日窗口跨过 pending 事件日或未重锚的混合尾行除息日，就会把分红缺口当成价格涨跌算进去（该失真对跨窗口因子会持续影响其后最多 `n` 个交易日）。产品查询本身按股票聚合 `adjustment_status IS NOT NULL` 给出 `adjustment_pending=True` 和 `pending_event_dates`（`src/qstock_core/read_model/daily.py:110-138`、`src/qstock_core/read_model/repository.py:186-195`），消费端必须按股票级标志剔除，不能只过滤当行 `adjustment_status IS NULL`。

### 2.3 VWAP 原始口径、尺度折算公式与 `raw_close` 可恢复性

#### 2.3.1 精确折算公式与验证

原始均价（元）：`vwap_raw = amount(万元) * 10000 / volume(股)`（仅对 `volume > 0` 且 `amount IS NOT NULL` 计算）。

当日 qfq 尺度 VWAP 精确公式：

```text
vwap_qfq(t) = vwap_raw(t) * (close_qfq(t) / close_raw(t))
            = (amount(t) * 10000 / volume(t)) * (close_qfq(t) / close_raw(t))
```

等价地，由于 `preclose_q(t) / preclose_raw(t) = close_q(t) / close_raw(t) = m_t`（已实测最大相对差 `1.24e-12`），也可写 `vwap_qfq = vwap_raw * (preclose_q / preclose_raw)`，但两种写法都需要 raw 侧的 `close_raw` 或 `preclose_raw`。

SQL 口径摘要（`stock_daily_qfq` 与 `stock_daily_raw` 主键内连接，`r.close>0 AND r.volume>0`）：

```sql
WITH j AS (
  SELECT q.low::float8 AS ql, q.high::float8 AS qh, q.close::float8 AS qc,
         r.low AS rl, r.high AS rh, r.close AS rc,
         q.amount*10000.0/q.volume AS vwap_raw,
         (q.amount*10000.0/q.volume)*(q.close::float8/r.close) AS vwap_q,
         q.close::float8/r.close AS m
  FROM stock_daily_qfq q JOIN stock_daily_raw r USING (stock_code, trade_date)
  WHERE q.volume > 0 AND r.volume > 0 AND r.close > 0 AND r.low > 0
)
SELECT count(*) AS n,
       count(*) FILTER (WHERE vwap_raw BETWEEN rl-0.011 AND rh+0.011) AS raw_vwap_in_raw_hl,
       count(*) FILTER (WHERE vwap_q BETWEEN ql-0.0001 AND qh+0.0001) AS vwap_q_in_qfq_hl,
       count(*) FILTER (WHERE vwap_raw BETWEEN ql-0.0001 AND qh+0.0001) AS naive_vwap_in_qfq_hl,
       count(*) FILTER (WHERE abs(m-1) > 1e-6) AS m_ne_1_rows,
       max(abs(m-1)) AS max_abs_m_minus_1
FROM j;
```

**① 在 PG `stock_daily_raw` 覆盖窗口（`20261207`–`20261223`）全市场实测**（67,908 行主键内连接，其中 `tradestatus=0` 停牌 66 行，参与 VWAP 比较的交易行 **67,842** 行）：

| 指标 | 实测结果 |
| --- | --- |
| `volume_qfq == volume_raw` | **67,908 / 67,908（100%）**（含全部 `local_reanchor` 与 `upstream_qfq` 行） |
| `amount_qfq == amount_raw`（float 直接相等） | 67,838 / 67,908；其余 **70 行**全为 `upstream_qfq` 行的 **浮点表示尾差 `±1.5e-11`～`±5.8e-11` 万元**（相对差 ~`1e-15`，由元÷10000 的浮点运算顺序不同引起，非口径差异） |
| `turnover_rate`、`change_percent` qfq 与 raw 相等 | **67,908 / 67,908（100%）** |
| `preclose` qfq 与 raw 完全相等 / `m = 1` 行数（交易行中） | `preclose` 精确相等 **67,527 / 67,908**；`raw_identity` **67,443/67,443** `m=1`；全部交易行 `m` 与 1 偏差 > `1e-6` 的仅 **380** 行（0.560%），最大 `abs(m-1)` = **0.047486**（4.7486%） |
| `vwap_raw` 落在 `[raw_low - 0.011, raw_high + 0.011]` | **67,842 / 67,842（100%）**（0.011 容差来自 0.01 价位 `high/low` 精度余量；在 18 股五年样本合计 **16,369** 个交易 VWAP 上，`vwap_raw` 落在 raw `[low,high]` 加 0.0002 容差内的比例也是 **100%**） |
| **`vwap_q` 落在 `[q.low - 0.0001, q.high + 0.0001]`** | **67,842 / 67,842（100%）**，`vwap_q` 低于 `q.low` 的最大相对幅度仅 `2.22e-16`（纯浮点精度） |
| 朴素 `vwap_raw` 落在 `[q.low - 0.0001, q.high + 0.0001]` | 67,683 / 67,842（99.765%）——**注意**：即使 `m != 1` 达 4.75%，单日振幅较大时未折算 VWAP 仍可能落在 qfq 高低价区间内，**仅用“VWAP 是否在 `[low,high]` 内”做检验会漏检尺度错误**；必须直接看乘数 `m` 或 VWAP 与收盘价尺度比。在 380 个 `m != 1` 行上（实测全部 `m < 1`，`min(m) = 0.952514`），未折算 VWAP 相对正确 `vwap_q` 的误差 `max(1/m - 1)` = **`0.0498533`（4.9853%）** |

**② 在本地归档 raw 覆盖的 2015 / 2018 / 2021 / 2025 / 2026 五个指定年份实测**（干净 18 股，`ts=1` 且有 `vwap_raw` 的行；`m_t = close_q_db / close_raw_archive` 按现库当前锚计算）：

| 年份 | 交易 VWAP 行数 `n` | `m_t` 最小 / P50 / 最大 | `vwap_raw` 落 raw `[low,high]`（±0.0002 容差） | `vwap_q` 落 qfq `[low,high]`（1e-6 相对容差） | **朴素 `vwap_raw` 落 qfq `[low,high]`（1e-6 相对容差）** | 朴素 VWAP 相对误差 `abs(1/m-1)`：中位 / P95 / 最大 |
| --- | --- | --- | --- | --- | --- | --- |
| 2015 | 2,365 | 0.224373 / **0.596826** / 1.000000 | 2,365 / 2,365（100%） | **2,365 / 2,365（100%）** | **286 / 2,365（12.09%）** | **67.55% / 215.93% / 345.69%** |
| 2018 | 2,809 | 0.234140 / **0.760408** / 1.000000 | 2,809 / 2,809（100%） | **2,809 / 2,809（100%）** | **263 / 2,809（9.36%）** | **31.51% / 226.24% / 327.09%** |
| 2021 | 3,888 | 0.261370 / **0.846987** / 1.000000 | 3,888 / 3,888（100%） | **3,888 / 3,888（100%）** | **669 / 3,888（17.21%）** | **18.07% / 279.52% / 282.60%** |
| 2025 | 3,876 | 0.328174 / **0.983090** / 1.000000 | 3,876 / 3,876（100%） | **3,876 / 3,876（100%）** | **1,851 / 3,876（47.76%）** | **1.94% / 71.22% / 204.72%** |
| 2026（至 11-19） | 3,431 | 0.766913 / **0.998739** / 1.000000 | 3,431 / 3,431（100%） | **3,431 / 3,431（100%）** | **2,340 / 3,431（68.20%）** | **0.13% / 30.00% / 30.39%** |

在**除息日**子样本上，朴素 `vwap_raw` 落在 qfq `[low,high]` 的数量更惨：2015 **0/8**、2018 **0/10**、2021 **0/14**、2025 **5/18**、2026 **13/17**（仅 `m=1` 段通过）；而 `vwap_q` 在五组除息日样本均为 **100% 落入**。用 `zt_pool` 原始价旁证扩展到 `2025-12-19`～`2026-12-04` 的涨停股：先验证 `zt_pool`（`pool_type='zt'`）`latest_price` 与 `stock_daily_raw.close` 差 < 0.0051 的比例为 **711/711（100%）**（确认是 raw 价），再对 `20251219`–`20261204` 的 **18,395** 个涨停股日算 `m = close_q/latest_price`：最小 `m = 0.65996`（`abs(m-1)` 最大 **34.004%**），`vwap_q = vwap_raw*m` 在 ±0.03 元容差内落 qfq `[low,high]` 比例 **18,395/18,395（100%）**，而朴素 `vwap_raw` 只有 **17,048/18,395（92.68%）**。

数学原因：`OHLC_q = OHLC_raw × m_t`（同一常数缩放当日四价），所以 `vwap_q` 落 qfq `[low,high]` 严格等价于 `vwap_raw` 落 raw `[low,high]`（差异仅 `1e-10` 舍入，18 股严格不等容差下 `vwap_q` 与 `vwap_raw` 在各自尺度上的通过行数逐年完全相同：2,363 / 2,807 / 3,888 / 3,874 / 3,428）。

#### 2.3.2 `raw_close` 能否由库内某列精确恢复？——结论：非 `m=1` 历史段**不能**

`raw_close(t) = close_qfq(t) / m_t`，难点全在复权乘数 `m_t` 上。实测与源码证据表明，**不能**从 `stock_daily_qfq` 的其他列精确反推出 `m_t`：

1. **`preclose` 帮不上忙**：已证明 `preclose_q(t) = preclose_raw(t) × m_t`（`m_pc / m` 最大相对差 `1.24e-12`），`preclose` 与 `close` 同时被 `m_t` 缩放，比值 `(close_q/preclose_q)` 只消掉 `m_t` 给出当日收益，消不出绝对尺度因子 `m_t`。非价格列 `volume`、`amount`、`turnover_rate`、`tradestatus`、`change_percent`、`is_st` 都是 raw 原值（上游 qfq 与 raw 这些字段零差异，`docs/research/2026-11-20-qfq-event-reanchor-sample-208.md:11`），不含价格复权乘数。
2. **本地 PG 的 raw / 因子辅助表深度极浅甚至为空**（全部只读 `count(*)` 实测）：

| 表 | 行数 | 日期范围 / 覆盖 | 能否支撑全历史 `m_t` |
| --- | --- | --- | --- |
| `stock_daily_raw`（DDL `src/qstock_cli/sql/019_stock_daily_raw.sql:5-23`） | **67,908** | `20261207`–`20261223`（**13 个**交易日，5,226 股），`source` 全 `baostock` | ❌ 仅最近 13 个交易日；`20261207` 之前为“冻结边界”无 raw 行（`docs/database-dictionary.md:153`） |
| `stock_qfq_event`（DDL `src/qstock_cli/sql/023_stock_qfq_event.sql:3-15`） | **81** | `ex_date` 仅 `20261207`–`20261222`，**81 只**股票（5,227 股的 **1.55%**），`fore_latest` / `event_factor` 已存，79 行 `event_factor != 1`、2 行 = 1 | ❌ DDL 注释与 ADR 明确“只保存新模型运行后的事件，初始化不补历史”；不能反推 2012–2026-12-04 的历史除权事件与 `fore` |
| `stock_daily`（legacy） | **0** | 空表（40 KB 空页） | ❌ 无历史 raw |
| `stock_adjust_factor`（legacy） | **0** | 空表 | ❌ 无历史因子 |
| `stock_daily_hfq` / `stock_factor_state` / `stock_minute60_raw` / `stock_minute60_qfq` | **0 / 0 / 0 / 0** | 空表 | ❌ 不可派生乘数 |
| `market_snapshot`（有 `latest_price` / `pre_close` / `float_cap`） | 22,331 | 仅 **4 个**采集日（`20261211`–`20261221`），非连续全历史 | ❌ 不能覆盖历史除息日 |
| `lhb_basic.close_price` | 3,913 | `20261008`–`20261223`（仅龙虎榜股票） | ⚠️ 局部旁证有限，不能用于全市场 |

3. **可精确确定 `m_t` 的两类本地情形**：
   - **`m_t = 1` 的尾部段**：`value_origin='raw_identity'` 的全部行（实测 67,443/67,443 `m=1`）以及每次重锚事件 `ex_date` 当天到下一次重锚事件前的最新尾部段 `close_qfq` 就是 raw 价（`m=1`），此时 **`vwap_qfq = vwap_raw`**（精确）。但注意 `value_origin='upstream_qfq'` 的行里也有 `m != 1`（raw 窗口 304 行 `upstream_qfq` 中 220 行 `m != 1`、84 行 `m = 1`），**不能只看 `value_origin='upstream_qfq'` 就假定 `m=1`**。
   - **有精确 `foreAdjustFactor` 或完整逐事件 `event_factor` 历史时**：`m_t = F(t)/F(T_anchor)`，或按事件连乘段乘数；`vwap_qfq = vwap_raw * F(t)/F(T_anchor)` 与 `close_qfq/raw_close` 等价。但这些因子序列**不在当前 PG 业务表中**（本地归档只有 20 股样本），属于地图外补 staging 工件的事项。

对 VWAP 因子的具体含义：报告表 6 中使用 `VWAP` 的因子若读 `stock_daily_qfq`，只有最近 `m=1` 尾部段能严格无误差地自算 `vwap_qfq`；对 2012–2026-12-04 的主体历史，**要么补本地 raw（或 `fore`）工件后按公式精确折算，要么该因子只能标注为“VWAP 尺度近似/暂不可精确计算”**。#400 若拍板“直接读库内 `stock_daily_qfq` 并折 VWAP”而不补 raw/因子 staging，将缺少历史 `m_t` 输入——这是本票对 #400 最关键的输入约束之一（本地备份/归档是否含全市场历史 raw 快照需另核，见 §8 待验证）。

### 2.4 `turnover_rate` 单位、`tradestatus` 分布、停牌形态与缺行

#### 2.4.1 `turnover_rate` 单位（百分数 `%`）

SQL 口径摘要：

```sql
SELECT trade_date, close::float8 AS close, preclose::float8 AS preclose, volume, amount,
       turnover_rate, volume/(turnover_rate/100.0) AS implied_float_shares_if_pct,
       change_percent, tradestatus, is_st
FROM stock_daily_qfq
WHERE stock_code='600519' AND (volume=3046139 OR trade_date IN ('20150105','20180611','20210625','20250626','20261201','20261223'))
ORDER BY trade_date;

SELECT CASE WHEN trade_date < '20200000' THEN '201501' ELSE '202611' END AS per, count(*),
       min(volume/(turnover_rate/100.0)), max(volume/(turnover_rate/100.0)),
       avg(volume/(turnover_rate/100.0)),
       stddev(volume/(turnover_rate/100.0))/avg(volume/(turnover_rate/100.0)) AS cv
FROM stock_daily_qfq
WHERE stock_code='600519' AND tradestatus=1 AND turnover_rate > 0
  AND ((trade_date BETWEEN '20150105' AND '20150130') OR (trade_date BETWEEN '20261101' AND '20261130'))
GROUP BY 1;
```

| `trade_date` | `close`（qfq） | `volume`（股） | `amount`（万元） | `turnover_rate` | 按百分数 `%` 反推的流通股（股） | `change_percent` | `is_st` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `20150105` | 141.02899196 | 9,451,517 | 187,506.3136 | `0.82763` | 1,141,997,873（≈11.42 亿） | 6.8031 | 0 |
| `20180611` | 627.12930403 | 3,654,755 | 283,740.4005 | `0.290938` | 1,256,197,197（≈12.56 亿） | -0.285369 | 0 |
| `20210625` | 1777.56203561 | 3,587,543 | 745,968.0452 | `0.2856` | 1,256,142,507（≈12.56 亿） | 2.1105 | 0 |
| `20250626` | 1340.85533066 | 3,486,025 | 495,582.9982 | `0.2775` | 1,256,225,225 | 0.8337 | 0 |
| `20261201` | 1455.98417314 | 3,856,033 | 567,988.0937 | `0.3085` | 1,249,929,660 | 1.0618 | 0 |
| **`20261223`** | **1535.84**（= raw） | **3,046,139** | **466,753.48435** | **`0.2437`** | **1,249,954,452** | 0.3817 | NULL |

判定：`turnover_rate=0.2437` 是**百分数（0.2437%）**。按 `volume/(turnover_rate/100)` 反推流通股本，2026-11 月（21 个交易日）均值 `1,250,043,770` 股（12.50 亿股），变异系数 **CV = `8.67e-5`**（日内微小波动仅来自 `turn` 保留 4 位小数的舍入）；2015-01 月均值 `1,141,997,951` 股、CV **`7.90e-7`**（月度内极稳，2015 与 2026 的股本差异对应历史增发/股本变动）。若把 `0.2437` 误当小数比率，股本会变成 12.5 万亿股（放大 100 倍）。库内 `turnover_rate` 保持上游 `turn` 原值（`src/qstock_cli/qfq_backfill.py:73-76` 字段映射 `turn`），未乘 100 或除 100。

#### 2.4.2 `turnover_rate` NULL 与 `tradestatus` 全表交叉核验（含 2015 周样本）

SQL 口径摘要：

```sql
SELECT tradestatus, count(*) AS rows,
       count(*) FILTER (WHERE turnover_rate IS NULL) AS tr_null,
       count(*) FILTER (WHERE volume IS NULL) AS v_null,
       count(*) FILTER (WHERE volume = 0) AS v_zero,
       count(*) FILTER (WHERE amount IS NULL) AS amt_null,
       count(*) FILTER (WHERE change_percent IS NULL) AS chg_null,
       count(*) FILTER (WHERE is_st IS NULL) AS st_null,
       count(*) FILTER (WHERE close IS NULL OR open IS NULL OR high IS NULL OR low IS NULL) AS ohlc_any_null
FROM stock_daily_qfq GROUP BY tradestatus;

SELECT count(*) AS rows, count(*) FILTER (WHERE turnover_rate IS NOT NULL) AS tr_nonnull,
       count(*) FILTER (WHERE turnover_rate IS NULL) AS tr_null,
       count(*) FILTER (WHERE tradestatus=0) AS ts0, count(*) FILTER (WHERE tradestatus=1) AS ts1,
       count(*) FILTER (WHERE tradestatus=0 AND turnover_rate IS NULL) AS ts0_trnull,
       count(*) FILTER (WHERE volume=0) AS v0, count(*) FILTER (WHERE volume IS NULL) AS vnull
FROM stock_daily_qfq WHERE trade_date BETWEEN '20150105' AND '20150109';
```

| `tradestatus` | 行数（占比） | `turnover_rate` NULL | `volume` NULL | `volume=0` | `amount` NULL | `change_percent` NULL | `is_st` NULL | OHLC 任一 NULL |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **`0`（停牌）** | **309,519（2.3533%）** | **309,413（99.9658%）** | 8,875 | 300,642 | 8,875 | 8,860 | 75 | **0** |
| **`1`（正常交易）** | **12,843,118（97.6467%）** | **0** | 0 | 0 | 0 | 0 | 82,997 | **0** |
| NULL | **0** | — | — | — | — | — | — | — |
| 合计 | **13,152,637** | **309,413（2.3525%）** | 8,875 | 300,642 | 8,875 | 8,860 | 83,072 | **0** |

- **2015 周样本精确对上粗查线索**：`20150105`–`20150109`（5 个交易日）共 **11,815 行**，`turnover_rate` 非空 **10,758**、NULL **1,057（8.9463%）**；`tradestatus=0` 恰好 **1,057** 行、`tradestatus=1` **10,758** 行；`ts=0 AND turnover IS NULL` = **1,057**、`ts=1 AND turnover IS NULL` = **0**。该周 NULL 换手率 **100% 由 `tradestatus=0` 行构成**；停牌行中 `volume=0` 为 **1,047** 行、`volume IS NULL` 为 **10** 行。注意 2015 全年 `turnover_rate` NULL 为 **82,566 / 608,878 = 13.56%**（“9%”是 2015-01 首周样本的 8.95%，不是全年值）。
- **全表正确双向结论**：
  1. 所有 `turnover_rate IS NULL` 的行确实 **100% 是 `tradestatus=0`**（`ts=1` 时换手 0 NULL）。
  2. 但 `ts=0` 中仍有 **106 行**换手率非 NULL（0.0342%）：其中 **104 行**为 `volume=0, amount=0, turnover_rate=0.0, change_percent=0.0`（分布于 2019-11 至 2023-06 的 19 个月，如 `688005` `20191106`），另 **2 行**（`v_pos=2`）为上游异常行（例 `002500` `20200617`：`volume=38,945,309` 但 `amount=0.0`、`turnover_rate=1.3768`、`change_percent=0.0`、OHLC 全等 `preclose`）。因此用 `turnover_rate IS NULL` 判停牌会漏掉这 106 行；**判停牌必须用 `tradestatus=0`**。

#### 2.4.3 停牌形态、内部交易日缺行与不可成交边界

- **停牌行价格**：`ts=0` 的 309,519 行中 **`open=high=low=close=preclose` 有 309,492 行（99.9913%）**，`close=preclose` 有 309,518 行。读侧 `_mark_suspension` 明确以 `tradestatus==0` 为权威停牌标志（`src/qstock_core/read_model/daily.py:17-27`）。
- **长期停牌占位行实例**：`000002` 在 `20151218`–`20160704` 有 **132 行**，其中 **130 行 `tradestatus=0` 且 `volume=0`**，另 2 行为起止正常交易日 `ts=1`。
- **`volume` 形态随时间变化**：`ts=0` 行中 `volume IS NULL` 共 **8,875** 行（与 `amount IS NULL` 8,875 完全同集），`volume=0` 共 **300,642** 行，`volume>0` **2** 行（`8,875 + 300,642 + 2 = 309,519`）。2024–2026 年 `ts=0` 行 100% `volume IS NULL`（2024: 1,073、2025: 2,310、2026: 1,752 全为 NULL）；2015–2018 年则 99% 以上 `volume=0`（如 2015 `v=0` 82,144 vs `v_null` 422）。所以 VWAP / 成交额均值计算必须先剔除 `tradestatus=0`（或对 `volume IS NULL OR volume=0` 保持 NULL 不填 0 冒充成交），避免停牌 0 拉低均值——上游 `amount/volume` 对停牌行本就是 NULL/NULL。

SQL 口径摘要（全表个股首末行之间的内部交易日空洞，对照 `index_daily` `000001` 交易日轴）：

```sql
WITH cal AS (
  SELECT trade_date, row_number() OVER (ORDER BY trade_date) AS rn
  FROM index_daily WHERE index_code='000001' AND trade_date BETWEEN '20120101' AND '20261223'
), s AS (
  SELECT q.stock_code, q.trade_date, c.rn FROM stock_daily_qfq q JOIN cal c USING (trade_date)
), g AS (
  SELECT stock_code, min(trade_date) AS first_d, max(trade_date) AS last_d,
         max(rn)-min(rn)+1-count(*) AS missing_days
  FROM s GROUP BY stock_code HAVING max(rn)-min(rn)+1-count(*) > 0
)
SELECT g.*, l.stock_name FROM g LEFT JOIN stock_list l USING (stock_code) ORDER BY missing_days DESC;
```

实测：**全表只有 3 只股票存在内部交易日缺行，且各缺 1 天，共 3 个股票日**，全部是同一天 **`20120910`**：

| `stock_code` | `stock_name` | 缺失交易日 | 前一交易日 | 后一交易日 | 备注 |
| --- | --- | --- | --- | --- | --- |
| `001872` | 招商港口 | `20120910` | `20120907` | `20120911` | 58 只混合隔离股之一 |
| `001914` | 招商积余 | `20120910` | `20120907` | `20120911` | 同上 |
| `302132` | 中航成飞 | `20120910` | `20120907` | `20120911` | 同上（该股 2012–2025 大段为 `adjustflag=3`） |

其余 **5,224 只股票在首末行之间内部交易日缺行数为 0**（2015/2018/2021/2025/12 月切片内上一有行日 = 上证指数前一交易日比例为 100%）。但**区间端点之外**的“无行”真实存在：个股上市前、退市后无行；若回测按股票代码列表对齐面板再 `LAG(CLOSE, n)`，必须把“股票当天未上市/已退市无行”与“`tradestatus=0` 停牌有占位行”区分，前者不可用最后价向前填充后继续假设可成交。

### 2.5 股票池覆盖与幸存者偏差（对 Universe 回测的硬约束，本次新发现）

票内第 3 项要求核查历史非 ST Universe 还原，这里必须先量化**“历史上有哪些股票在价格表里”**这一更底层的前提。

SQL 口径摘要：

```sql
-- 每股首末日期分布
WITH m AS (SELECT stock_code, min(trade_date) AS min_d, max(trade_date) AS max_d FROM stock_daily_qfq GROUP BY stock_code)
SELECT count(*) AS stocks,
       count(*) FILTER (WHERE max_d='20261223') AS end_20261223,
       count(*) FILTER (WHERE max_d BETWEEN '20261201' AND '20261222') AS end_dec01_22,
       count(*) FILTER (WHERE max_d < '20261201') AS end_before_dec01
FROM m GROUP BY ();  -- 另单独 SELECT 明细 HAVING max_d < '20261223'

-- 2015-01-05～09 出现的股票其最终尾日分布
WITH s15 AS (SELECT DISTINCT stock_code FROM stock_daily_qfq WHERE trade_date BETWEEN '20150105' AND '20150109'),
     mx AS (SELECT stock_code, max(trade_date) AS max_d FROM stock_daily_qfq GROUP BY stock_code)
SELECT count(*), count(*) FILTER (WHERE mx.max_d >= '20261223'),
       count(*) FILTER (WHERE mx.max_d >= '20261201' AND mx.max_d < '20261223'),
       count(*) FILTER (WHERE mx.max_d < '20261201')
FROM s15 JOIN mx USING (stock_code);
```

| 覆盖维度 | 实测数字 |
| --- | --- |
| 每股 `max(trade_date)` 分布 | `20261223`：**5,224 只**；`20261201`–`20261222`：**3 只**；**早于 `20261201`：0 只** |
| 3 只提前终止股票明细 | `688121`（`*ST卓然`）尾日 `20261203`；`688496`（`*ST清越`）尾日 `20261210`；`002717`（`*ST岭南`）尾日 `20261211`——**全部是 12 月退市 `*ST` 股** |
| 2015-01 首周出现的 **2,363 只**股票活到 2026-12 的比例 | **2,362 只到 `20261223` + 1 只到 `202612` 上旬 = 2,363 只（100%）**；在 `20261201` 前终止的为 **0** |
| 对照申万字典中 `effective_date` 出现过的沪深代码（首字符 `0/3/6`，共 **5,575 只**） | 在 `stock_daily_qfq` 中**整表 0 行**的有 **353 只**；样例：`000003`（仅 1 条 `1991-04-14` 归属）、`000016`（qfq 0 行、SW 2 行）、`600200`（qfq 0 行、SW 3 行；归档 raw 显示其行情止于 `2025-12-30` 退市） |

以申万 `effective_date <= as_of` 的历史归属集合（沪深首字符 `0/3/6`，含曾计入但之后退市且无新归属行的股票，故只是参照近似）对照 qfq 覆盖：

| `as_of` | 申万字典 `effective_date <= as_of` 的沪深股票数 | 其中在 `stock_daily_qfq` **整表 0 行**的股票数 | 缺失占比 | 落在 qfq 首末行日期跨度内的数量 |
| --- | --- | --- | --- | --- |
| `2012-12-31` | 2,549 | **306** | **12.005%** | 2,242 |
| `2015-12-31` | 2,895 | **328** | **11.330%** | 2,566 |
| `2018-12-28` | 3,682 | **344** | **9.343%** | 3,333 |
| `2020-12-31` | 4,282 | **347** | **8.104%** | 3,929 |
| `2021-12-31` | 4,778 | **348** | **7.283%** | 4,412 |
| `2025-12-31` | 5,513 | **353** | **6.403%** | 5,158 |
| `2026-11-30` | 5,575 | **353** | **6.332%** | 5,222 |

**根因（源码 + 数据双证）**：
- `stock_list` 是**无历史业务日期轴的当前清单**（DDL `src/qstock_cli/sql/009_stock_list.sql:1-8`；字典 `docs/database-dictionary.md:423-427`）。现库 `stock_list` 共 **5,583 行** = 5,226 个沪深代码（**全部**出现在 `stock_daily_qfq`）+ **357 个 `920` 北交所代码**（**全部不在** `stock_daily_qfq`）；没有任何已退市历史沪深代码留在 `stock_list`。
- qfq 初始化 Universe 来自 `stock_list` 中沪深 A 股（ADR 0021 §2，`docs/adr/0021-raw-qfq-event-reanchor.md:23-28`）；baostock 股票清单映射明确过滤 `if r.get("status", "1") != "1": continue`（`src/qstock_cli/adapters/baostock_adapter.py:51-68`，第 54 行注释 `"1" 上市 / "0" 退市`）。因此在 2026-12 初建库初始化时，**2026-11 之前已经退市的股票根本没进 `stock_list`，自然从未初始化进 `stock_daily_qfq`**；只有初始化时点仍上市、随后于 12 月上旬退市的 3 只 `*ST` 留下了完整历史。
- 本地 #208 归档中 `000016`（止于 `2026-10-22`）与 `600200`（止于 `2025-12-30`）上游明明有完整日线，现库 `stock_daily_qfq` 与 `stock_list` 对二者均为 **0 行**——直接坐实这不是“上游没数据”，而是**股票池快照幸存者筛选**。

**对因子回测的影响**：
- ❌ `stock_daily_qfq` 在 2012–2025 的历史横截面是**“2026-12 初仍存活且当前上市的沪深股票 + 之后新上市股票”的回看截面**，**遗漏了历史上发生过的绝大多数退市公司**（按申万历史归属参照下界估计，2012/2015 年末缺失约 **12% / 11.3%** 的曾计入股票；且退市股恰是长期低收益、暴雷因子与尾部风险集中的股票）。这属于典型的 **survivorship look-ahead（幸存者前视）**，会系统性抬高历史因子组合收益并低估回撤。
- 首版因子计算可在此表上做**相对排序的样本内探索**（所有股票使用同一存活股票池，截面内可比），但**回测收益、IR、组合优化样本外结论必须在 Spec 与所有研究报告中显式标注“当前存活 Universe（未含 2026-11 前退市股）近似”**；若 #400/#394 的“严格历史时点回测”或 Holdout 验收要求无幸存者偏差，需毕业外部含退市股票的历史 Universe + 历史 raw/qfq 日线补采方案（属地图外数据建设，见 §8、§9）。
- 另注意两个代码集合小差异：`stock_daily_qfq` 有 **1 只股票不在 `stock_list`**：`301639`（`20261223` 首日上市的 `upstream_qfq` 单行，`is_st=0`，晚于 `stock_list` 最后刷新日 `20261212`），回测若 inner join `stock_list` 取名称/代码会漏掉它；`stock_list` 的 357 只 `920xxx` 北交所股票不在 qfq（与默认排除北交所一致）。`stock_daily_qfq` 全部 5,227 只股票的二位前缀分布实测为：`00`(1494)、`30`(1413)、`60`(1700)、`68`(620)（全部落在 `60/00/30/68` 两位前缀内，无 `920` 北交所、无 `200/900` B 股）。其中 `689` 段 1 只即 `689009`（`九号公司`，CDR），`302` 段 1 只为 `302132`（`中航成飞`）；`code[:2] in ('60','00','30','68')` 与产品 `_qfq_universe_exclusion` 按首字符 `0/3/6` 放行（`src/qstock_core/read_model/daily.py:42-53`）在本库结果完全一致；`689009` 作为 CDR 是否纳入“沪深 A”Universe 需 #400 显式披露（1 只股票）。

---

## 3. 必查项 2：非 PIT 锚与 pending / 混合隔离影响

### 3.1 `value_origin` 年度分布、`source` 与 `qfq_anchor_date` 分布

SQL 口径摘要：

```sql
SELECT substring(trade_date,1,4) AS yr, value_origin, source, count(*) AS rows,
       count(*) FILTER (WHERE is_st IS NULL) AS st_null,
       count(*) FILTER (WHERE turnover_rate IS NULL) AS tr_null,
       count(*) FILTER (WHERE tradestatus=0) AS ts0
FROM stock_daily_qfq GROUP BY substring(trade_date,1,4), value_origin, source ORDER BY 1, 2, 3;

-- 每股 distinct 锚个数与全市场锚日期分布
SELECT n_distinct_anchor, count(*) AS stocks
FROM (SELECT stock_code, count(DISTINCT qfq_anchor_date) AS n_distinct_anchor FROM stock_daily_qfq GROUP BY stock_code) s
GROUP BY n_distinct_anchor ORDER BY n_distinct_anchor;

SELECT qfq_anchor_date, count(*) AS rows, count(DISTINCT stock_code) AS stocks,
       count(*) FILTER (WHERE adjustment_status IS NOT NULL) AS pending_rows,
       count(*) FILTER (WHERE adjustflag=3) AS adj3_rows
FROM stock_daily_qfq GROUP BY qfq_anchor_date ORDER BY qfq_anchor_date;
```

按年 × `value_origin` 实测（每年合计已核对等于年度总行数，`source` 全部 `'baostock'`）：

| 年份 | 年度总行数 | `upstream_qfq` 行（占比） | `local_reanchor` 行 | `raw_identity` 行 | 年度 `is_st` NULL 行 | 年度 `turnover_rate` NULL 行（占比） |
| --- | --- | --- | --- | --- | --- | --- |
| 2012 | 532,839 | 530,652（99.5896%） | 2,187 | 0 | 0 | 17,307（3.25%） |
| 2013 | 534,387 | 532,245（99.5992%） | 2,142 | 0 | 0 | 19,651（3.68%） |
| 2014 | 564,475 | 562,270（99.6094%） | 2,205 | 0 | 0 | 42,551（7.54%） |
| 2015 | 608,878 | 606,275（99.5725%） | 2,603 | 0 | 0 | 82,566（13.56%） |
| 2016 | 647,498 | 644,570（99.5478%） | 2,928 | 0 | 0 | 54,326（8.39%） |
| 2017 | 741,879 | 738,763（99.5800%） | 3,116 | 0 | 0 | 46,183（6.23%） |
| 2018 | 799,644 | 796,196（99.5688%） | 3,448 | 0 | 0 | 31,987（4.00%） |
| 2019 | 834,398 | 830,738（99.5614%） | 3,660 | 0 | 0 | 2,704（0.324%） |
| 2020 | 899,206 | 895,561（99.5946%） | 3,645 | 0 | 0 | 2,786（0.310%） |
| 2021 | 1,014,295 | 1,010,533（99.6291%） | 3,762 | 0 | 0 | 1,821（0.180%） |
| 2022 | 1,108,767 | 1,104,837（99.6456%） | 3,930 | 0 | 0 | 1,533（0.138%） |
| 2023 | 1,181,261 | 1,177,102（99.6479%） | 4,159 | 0 | 0 | 863（0.073%） |
| 2024 | 1,216,976 | 1,212,556（99.6368%） | 4,420 | 0 | 0 | 1,073（0.088%） |
| 2025 | 1,242,289 | 1,237,672（99.6283%） | 4,617 | 0 | 0 | 2,310（0.186%） |
| 2026（至 12-23） | 1,225,845 | 1,138,593（92.8823%） | 4,398 | **82,854** | **83,072** | 1,752（0.143%） |
| **合计** | **13,152,637** | **13,018,563（98.9806%）** | **51,220** | **82,854** | **83,072** | **309,413（2.3525%）** |

关键发现：
- `local_reanchor` 并非全市场普遍现象，**仅 19 只股票**曾被本地价格乘算（每只股票各约 762–3,634 行，覆盖 `20120104` 或该股首行到各自最后重锚事件前一日）。`upstream_qfq` 涉及 5,208 股，其中 **5,066 只的 `qfq_anchor_date` 停在 `20261201`**（建库冻结基线水位），另有 103 只股票的锚日期推进到 `20261202`–`20261223`（因单票 `qfq-refresh`、恢复刷新或新股初始化）。
- 为什么 `stock_qfq_event` 有 81 个事件而只有 19 股发生价格乘算：`_append_daily_qfq_once` 计算 `apply_price = not (baseline_anchor is not None and event_day <= baseline_anchor)`，且当 `baseline_anchor < event_day <= baseline_created_day`（事件已包含在初始化基线响应内）时，经候选事件对账后显式置 `apply_price = False`（`src/qstock_cli/tools_daily.py:408-422`），只统一推进 `qfq_anchor_date` 水位而不重乘价格（`src/qstock_cli/tools_daily.py:506-529`；ADR 0021 `docs/adr/0021-raw-qfq-event-reanchor.md:51-52`）。

每股 `qfq_anchor_date` 个数分布：

| 非空 distinct `qfq_anchor_date` 个数 | 股票数 | 说明 |
| --- | --- | --- |
| **0**（即该股所有行 `qfq_anchor_date IS NULL`） | **58** | 恰好等于 58 只混合隔离股，每股全部行锚为 NULL（合计 **62,800 行**） |
| **1** | **5,169** | 其余全部非混合股票，**每只股票内部全历史行共享同一个非空 `qfq_anchor_date`**，无一股内多锚并存 |

15 个非空锚日期值（均在 `20261201`–`20261223` 之间，**不是全市场同一个值**，但绝大多数股票集中在 `20261201`）：

| `qfq_anchor_date` | 行数 | 股票数 | 含 pending 行 | 含 `adj=3` 行 |
| --- | --- | --- | --- | --- |
| **`20261201`** | **12,837,431** | **5,066** | 9 | 0 |
| `20261202` | 8,795 | 6 | 0 | 0 |
| `20261203` | 15,583 | 7 | 0 | 0 |
| `20261204` | 10,064 | 7 | 0 | 0 |
| `20261208` | 12 | 1 | 0 | 0 |
| `20261210` | 957 | 1 | 0 | 0 |
| `20261211` | 109,671 | 43 | 0 | 0 |
| `20261214` | 10,848 | 4 | 0 | 0 |
| `20261215` | 17,326 | 6 | 0 | 0 |
| `20261216` | 23,432 | 7 | 0 | 0 |
| `20261217` | 15,259 | 5 | 0 | 0 |
| `20261218` | 25,163 | 10 | 0 | 0 |
| `20261221` | 11,659 | 4 | 0 | 0 |
| `20261222` | 3,636 | 1 | 0 | 0 |
| `20261223` | 1 | 1 | 0 | 0 |
| **NULL** | **62,800** | **58** | **0** | **6,759** |
| 合计（非空行） | 13,089,837 | 5,169（互斥加总） | — | — |

注意 ADR 0021 对 `qfq_anchor_date` 的定义：它是“一只股票统一的前复权事件版本水位”，纯 `2` 初始化取实际数据截止交易日，无事件新行继承当前水位，**不表示该日一定发生除权，也不能单独证明响应事件版本**（`docs/adr/0021-raw-qfq-event-reanchor.md:60`）。DDL 注释说明混合响应整窗 `qfq_anchor_date` 和 `adjustment_status` 均为空（`src/qstock_cli/sql/021_stock_daily_qfq.sql:3`）。

### 3.2 非 PIT 重锚对截面 `RANK(CLOSE-DELAY(CLOSE,n))` / `DELTA(CLOSE,n)` 的影响

#### 3.2.1 数学性质与源码依据

设历史时点为 `t0`，因子窗口为 `n`。当历史中存在 `ex_date > t0` 的未来除权事件 `e`（在后续日期才把锚推进到 `A_now`）时：
- 本地重锚对 `trade_date < e` 的全部价格乘同一个 `event_factor`（`src/qstock_cli/repository.py:270-282`）。只要 `t0 - n < t0 < e`，`CLOSE(t0)` 和 `DELAY(CLOSE, n)` **乘的是同一个 `event_factor`**；对所有介于 `t0` 与当前锚 `A_now` 之间的事件连乘，得到单票乘数 `K_i(t0) = P_qfq(t0; A_now) / P_pit(t0; t0)`。
- 于是 **`CLOSE_now(t0) ≈ K_i × CLOSE_pit(t0)`、`CLOSE_now(t0-n) ≈ K_i × CLOSE_pit(t0-n)`**（除 10 位小数逐次舍入外严格成立），因此：
  - **比值/收益率类因子不变**：`CLOSE_now(t0)/CLOSE_now(t0-n) - 1 ≈ CLOSE_pit(t0)/CLOSE_pit(t0-n) - 1`，`K_i` 抵消；
  - **绝对价格差 `DELTA(CLOSE, n)` 被乘以后视个股因子 `K_i`**：`DELTA_now(t0, n) ≈ K_i × DELTA_pit(t0, n)`。`K_i` 由该股在 `(t0, A_now]` 期间的分红/送转累计决定，**不同股票的 `K_i` 不同**（分红/送转越多 `K_i` 越小）——截面 `RANK(DELTA)` 被逐股不同系数非均匀缩放，不再保序。

#### 3.2.2 本地实测验证（基于归档 raw + factor 构造严格 `t0` 时点锚 qfq）

构造方法：在 18 只干净对齐股票上，用归档 raw 与 `foreAdjustFactor` 计算严格锚定在 `t0` 的 PIT qfq 价格 `P_pit(t; t0) = raw(t) × F(t) / F(t0)`（公式本身已在 7,472 个交易日上验证与直接 qfq 相对差 ≤ `3.33e-16`），与现库当前锚（约 `20261201`～`20261218`）的 `close_q_db(t)` 在 69 个月末交易日 `t0`（2015-06-30 至 2026-10-30，每隔一个月末取样）、`n=20` 上对比。

实测结果：

| 指标 | 实测值 |
| --- | --- |
| 同票两端乘数均匀性：截面内 `max(abs((K0/Kn) - 1))` 在 69 个截面中的均值 / 最大值 | **均值 `6.64e-14`、最大 `5.47e-13`** —— 证实同票窗口两端乘的是同一 `K_i` |
| 收益率比值（`ret = close(t0)/close(t0-n)-1`）排名反转对数 | 抽样的 `20261119` / `20251231` / `20250102` / `20221230` / `20181228` 五个截面全部 **0 对反转**（比值对统一缩放不变） |
| `DELTA_20` 截面排名累计反转对数（跨 69 个月末截面） | 总比较对数 **6,487** 对（各截面 10–18 只股票），顺序反转 **156 对（2.405%）** |
| 截面 Spearman（`DELTA_pit` vs `DELTA_now`） | 平均 **`0.981721`**，最低 **`0.872727`**（10 股小截面） |
| 截面最大名次移动 | 平均 `1.35` 名，最大 `4` 名（仅 10–16 只股票的小截面内；外推到约 5,000 只股票截面时名次移动绝对数会随截面规模放大，不能把 4 名外推） |
| 截面内个股缩放因子 `K` 的范围 | `K_max = 1.0`（无后续分红送转股），样本内最小 `K_min = 0.2323`（后续累计送转/分红使历史价格缩到不足 1/4） |

**具体股票票例（排名反转与非均匀缩放实例）**：
1. `t0 = 2018-12-28`，A = `000001`（平安银行），B = `603336`（宏辉果蔬）：
   - `t0` 时点真实 PIT 锚（`t0` 价格回到当日原始价尺度）：A 的 `DELTA_20 = -0.98` 元（PIT 收盘 `9.38` 元），B 的 `DELTA_20 = -2.24` 元（PIT 收盘 `15.55` 元）→ **当时 A（-0.98）高于 B（-2.24）**；
   - 到现库锚：A 的缩放因子 `K_A = 0.760408`（现库 A 在 `20181228` 收盘为 **`7.1326`** 元），B 的缩放因子 `K_B = 0.306525`（现库 B 收盘为 **`4.7665`** 元，B 后续分红送转远多于 A）；
   - 现库 `DELTA_20`：A = **`-0.7452` 元**，B = **`-0.6866` 元** → **`B (-0.6866) > A (-0.7452)`，截面排名反转**。
2. 同截面第二组票例：`000002`（`d_pit=-1.62, K_A=0.785168, d_now=-1.2720`）与 `603336`（`d_pit=-2.24, K_B=0.306525, d_now=-0.6866`）：原 PIT 排序 `-1.62 > -2.24`，现库变为 `-0.6866 > -1.2720`，同样反转。
3. 2021 年票例（`t0 = 2021-12-31`）：`000002`（`d_pit=0.49` 元，`K=0.895619`，现库 `d_now=0.4389` 元）与 `300408`（`d_pit=0.47` 元，`K=0.955101`，现库 `d_now=0.4489` 元）：PIT 下 `000002` 更高（`0.49 > 0.47`），现库下变成 `300408` 更高（`0.4489 > 0.4389`）。
4. **纯本地重锚（无 refresh，仅 `value_origin='local_reanchor'`）的 600519 实例**：600519 当前锚为 `20261218`（19 只本地重锚股之一）。在 `t0 = 20261119`，`t0` 与 `t0-20` 在现库的乘数都是 **`m0 = m_n = 0.983069`**（由 `20261218` 除息事件本地重锚带来），`DELTA_20` 从归档当时锚下的 **`141.72` 元**变为现库的 **`139.3205` 元**（缩小 1.69%）；而 600519 在 `t0` 的单日收益率或 20 日收益比 `CLOSE(t0)/CLOSE(t0-20)-1` 不受这 0.983069 缩放影响。

#### 3.2.3 对因子库的具体裁决

- ✅ **不受非 PIT 缩放影响的类型**：`CLOSE/DELAY(CLOSE,n)-1`、收益率动量、价格比率类因子（只要窗口两端在干净连续锚段内、不跨 pending/未重锚混合断点）；`volume`、`amount`、`turnover_rate` 本身不缩放，纯量额因子与 `turnover_rate` 因子不受价格重锚影响。
- ❌ **受非均匀后视缩放影响的类型**：未归一的绝对价格差（`DELTA(CLOSE,n)`、`CLOSE-DELAY(CLOSE,n)`）及直接加减绝对价格水平而不除以价格的表达式，在截面 `RANK`、截面排序或截面回归输入处受逐股 `K_i` 前视影响。具体 191 因子中哪些原式确实含未归一 `DELTA`/价格加减、是否外层先 `RANK` 或除以价格，必须对照 **#395（191 因子勘误）与 #402（算子边界终裁）** 逐式落地。
- ⚠️ **横截面统一缩放 vs 逐股缩放的区别**：如果全市场在同一天锚定到同一个历史时点快照，全截面只是共同乘一个常数（对 `RANK` 不变）；但当前库**各股票锚水位并不完全同一天**（5,066 股在 `20261201`，103 股在更晚日期），且即便同为 `20261201` 锚，也是在历史 `t0` 之后发生的分红重锚下回看，因此每只股票从 `t0` 到各自锚的累计复权系数 `K_i` 不同，截面失真已经实测发生（上表 156/6,487 对反转）。

### 3.3 `adjustment_status` 非空分布与 pending 的真实影响面

SQL 口径摘要：

```sql
SELECT stock_code, trade_date, adjustment_status, value_origin, source,
       adjustflag, qfq_anchor_date, close::float8 AS close, volume, is_st
FROM stock_daily_qfq WHERE adjustment_status IS NOT NULL
ORDER BY stock_code, trade_date;
```

实测（全表扫描）：
- `adjustment_status IS NOT NULL` 全表**仅 9 行**，`adjustment_status` 取值 **100% 为 `'reanchor_pending'`**，`factor_unverified` **0 行**；涉及 **9 只**股票（占 5,227 股的 **0.1722%**）。
- 9 行的 `trade_date` **全部等于最新日 `20261223`**，`value_origin` 全部为 `'raw_identity'`，`is_st` 全部为 NULL，`qfq_anchor_date` 全部为 **`20261201`**（说明这 9 股停在 12-01 水位，12-23 当日发生的新除权事件重锚未完成）。
- 9 只 pending 股代码：`002475`、`002673`、`300475`、`300641`、`300643`、`301556`、`603194`、`603589`、`688045`。
- 与混合隔离的交集：pending 9 股中属于 58 只混合股的有 **0 只**；混合 58 股内有 pending 状态的行也为 **0**（两个集合完全互斥）。
- 与 2026-12-21 字典记录对比：`docs/database-dictionary.md:253` 记载当时 `qstock_prod` 5,226 股、58 混合、pending 0（当时可本地派生周线 5,168 股）。到本次核查（12-24），总股数变为 **5,227**（12-23 新初始化 1 只 `301639`），混合仍 **58**，新增 **9 只 `reanchor_pending`** → **非混合且无 pending 的股票为 `5,227 - 58 - 9 = 5,160` 只**；在 `20261223` 当日有行的 5,224 只股票中，同时非混合且非 pending 的为 **`5,224 - 58 - 9 = 5,157` 只**（实测 SQL 核对 `clean_nonbad_rows=5157`，见 §5.4.4 行业覆盖表）。
- 未清除 pending 根因：12-23 是最近一个交易日，`collection_log` 对 `20261223` 的 `stock_daily` 汇总行记录 `status='error'`，detail 为 `'stock_parts: stock_daily=ok, stock_daily_qfq=partial_error, appended=5223, new_initialized=1, requests=6, failures=9'`（`started_at = 2026-12-24 10:15:37.979+08`），恰好对应 **failures=9 / pending=9**：2026-12-24 早晨补跑 12-23 增量时有 9 只股票重锚/候选事件对账未通过而写入 `reanchor_pending`（具体是候选 mismatch 后 refresh 失败还是其他失败原因，单看 `collection_log` detail 只到汇总层，逐票 `result` 未入库持久化——列入 §8 待验证，不凭空断言是哪一种上游异常）。另注意 `set_qfq_adjustment_status` 只更新 `adjustment_status` 与 `updated_at`，不改价格与锚（`src/qstock_cli/repository.py:225-238`），与这 9 行仍为 `raw_identity`（当日行 `m=1`、当日自身 `close/preclose` 正确）一致。

### 3.4 `adjustflag=3` 混合隔离规模、涉及窗口与读侧陷阱

#### 3.4.1 精确规模、提交批次与窗口行数

SQL 口径摘要：

```sql
SELECT adjustflag, value_origin, count(*) FROM stock_daily_qfq
WHERE qfq_anchor_date IS NULL GROUP BY adjustflag, value_origin;

WITH m AS (SELECT stock_code FROM stock_daily_qfq WHERE adjustflag=3 GROUP BY stock_code)
SELECT count(DISTINCT q.stock_code) AS stocks, count(*) AS total_rows_of_58,
       count(*) FILTER (WHERE q.qfq_anchor_date IS NULL) AS null_anchor_rows,
       count(*) FILTER (WHERE q.adjustflag=3) AS adj3_rows,
       count(*) FILTER (WHERE q.adjustflag=2) AS adj2_rows_in_58
FROM stock_daily_qfq q JOIN m USING (stock_code);

SELECT run_id, count(*) AS commits, min(committed_at), max(committed_at),
       min(window_start), max(window_end), count(*) FILTER (WHERE anchor_date IS NULL) AS null_anchor_commits
FROM qfq_backfill_commit
WHERE frequency='d' AND stock_code IN (SELECT stock_code FROM stock_daily_qfq WHERE adjustflag=3 GROUP BY stock_code)
GROUP BY run_id;
```

以及在客户端内存中对这 58 股的全部 qfq 行（共 62,800 行）与 `qfq_backfill_commit` 窗口取并集核对（严格复现 `select_qfq_mixed_window` 的窗口判定输入）：

| 项目 | 实测结果 |
| --- | --- |
| 含 `adjustflag=3` 的股票数 | **58 只**（占 5,227 股的 **1.1096%**） |
| `adjustflag=3` 行数与每股范围 | **6,759 行**；每股 `1` 到 **3,182** 行；最早 `20120104`、最晚 **`20260424`**。典型多段例子：`302132`（中航成飞）3,182 行（`20120104`–`20250214`，换代码/长期混合段）、`001872` 1,697 行（`20120104`–`20181225`）、`001914` 1,802 行（`20120104`–`20190605`）；另有 58 股中 3 只在 2014 年前即出现 `3`、56 只在 2020 年后有 `3` |
| 隔离提交批次（唯一来源 run） | **`run_id = qfq-20261205T035137Z-8f15916a`**，恰好 **58 条 `d` 提交**（每混合股 1 条），`committed_at` 在 **`2026-12-05 11:51:37.348` ～ `11:51:50.142+08:00`**（12 秒内同一批次提交），58 条提交 `anchor_date` **全部为 NULL** |
| 提交窗口 `[window_start, window_end]` | 58 股**全部唯一相同**：**`['20120101', '20261201']`**（没有任何一只混合股有第二个不同的含 `3` 提交窗口，`stocks_with_multiple_distinct_quar_commit_windows = 0`） |
| 落在上述提交窗口内的行数 | **61,872 行**（58 股所有 `trade_date <= '20261201'` 的行；每只股票的该行数从 1 到 3,619 不等），全部 `qfq_anchor_date IS NULL`、`adjustment_status IS NULL` |
| 提交窗口外的行（`20261202`–`20261223`） | **928 行 = 58 股 × 16 个交易日**（12-02～12-23 恰好 16 个沪深交易日），**全部 `value_origin='raw_identity'`、`adjustflag=2`、`is_st=NULL`、`qfq_anchor_date=NULL`** |
| 58 股合计总行数 | **`61,872 + 928 = 62,800` 行**，与全表 `qfq_anchor_date IS NULL` 行数 **62,800** 完全一致；`qfq_anchor_date IS NULL` 的股票集合与 `adjustflag=3` 股票集合**100% 重合（58 = 58）** |
| 全库主干净批次对照 | 主回填 run `qfq-20261202T032219Z-86f0117b`：5,157 条提交（5,157 股），`committed_at` 在 `2026-12-02 11:22:19`～`12-04 17:27:02+08`，窗口 `20120101`–`20261201`，`anchor_date` NULL 提交 **0 条**（另外 12-04 有 9 条补齐提交） |

这 62,800 行按 `value_origin` 和 `adjustflag` 的精确拆分：

| `value_origin` | `adjustflag` | 行数 | 股票数 | 日期范围 | 位置 |
| --- | --- | --- | --- | --- | --- |
| `upstream_qfq` | **3** | **6,759** | 58 | `20120104`–`20260424` | 全在隔离提交窗 `20120101`–`20261201` 内 |
| `upstream_qfq` | **2** | **55,113** | 58 | `20181226`–`20261201` | 全在隔离提交窗 `20120101`–`20261201` 内（同股混拼窗口内被一并隔离的纯 `2` 行） |
| `raw_identity` | **2** | **928** | 58 | `20261202`–`20261223` | 在隔离提交窗**之外**的每日追加尾行（每股 16 行） |
| 合计 | — | **62,800** | **58** | — | 全部 `qfq_anchor_date IS NULL` |

#### 3.4.2 为什么混合股窗后有 `raw_identity` 尾行、为什么它们锚仍为 NULL 且除息会断

源码顺序（`src/qstock_cli/tools_daily.py:287-300` 与 `388-402`）：
1. `_append_daily_qfq_once` **先**在事务里调用 `upsert_qfq_raw_identity` 写入/更新当日行并提交（第 287-299 行），**之后**在处理事件准备阶段才调用 `select_qfq_mixed_window(conn, stock_code, '00000000', event_day)`（第 388-390 行）。
2. `select_qfq_mixed_window` 检查提交窗口是否与查询区间重叠且窗口内存在 `adjustflag=3`（`src/qstock_core/read_model/repository.py:101-129`，第 107-116 行 `c.window_start <= end AND c.window_end >= start` 且窗口内有 `adjustflag=3`）。由于查询从 `'00000000'` 到事件日，与提交窗 `20120101`–`20261201` 恒相交，所以每次事件处理都命中 `mixed` 并返回 `error_kind='mixed_adjustflag'`（`src/qstock_cli/tools_daily.py:391-402`；在 `src/qstock_cli/qfq_incremental.py:386-390` 被计为 `expected_quarantined` 而不算普通失败——解释 12-23 `failures=9` 里不含 58 只混合股，混合股走 `expected_quarantined`）。
3. 但当日已经落库的 `upsert_qfq_raw_identity` **不会回滚删除**：它继承的锚是该股票 `max(qfq_anchor_date)`（`src/qstock_cli/repository.py:197-201, 207-220`），而这 58 股 `max(qfq_anchor_date)` 是 NULL → 所以新写的 928 行尾行 `value_origin='raw_identity'` 但 `qfq_anchor_date` 继承为 NULL；同时后续事件重锚永不执行，所以一旦这 928 行里遇到除息日（实测 `301158` 于 `20261215`、`301210` 于 `20261222`），前一日 qfq 收盘就不会被拉到新除权参考价尺度，产生 §2.2.3 实测的 **0.72 pp / 0.51 pp 收益断点**。

#### 3.4.3 官方读侧 `query_daily_qfq` 行为 vs 直接 SQL 回测口径（重要陷阱）

- 官方读侧 `query_daily_qfq`（`src/qstock_core/read_model/daily.py:96-108`）在请求区间 `[start_d, end_d]` 上调用 `select_qfq_mixed_window(conn, code, start_d, end_d)`：只要请求区间与提交窗 `20120101`–`20261201` **有任何重叠**（因为 SQL 判断的是提交窗整体是否含 `3` 且与请求区间相交，而不是只查请求区间内行本身的 `adjustflag`），就返回 `error_kind='mixed_adjustflag'`、`count=0, rows=[]`。
  - 因此若回测引擎按股票取全历史（例如 `start='20120101', end='20261223'`）→ **58 只混合股全部拿不到任何行（0 行返回，等效于整股剔除 58 股）**。这解释了为什么 `docs/database-dictionary.md:253` 把 58 股记为“整票混合隔离/不派生”。
  - 但若引擎按滚动短窗增量拉取（例如 `days=60` 或只查 `start='20261202'` 之后的日期）→ 对 `start >= '20261202'` 的查询，请求区间与 `window_end='20261201'` 不相交，`select_qfq_mixed_window` 返回 `None`，官方接口会**正常返回这 928 行尾行**（含上述 2 个除息断点日），**`query_daily_qfq` 返回里没有任何 `mixed` 警告字段**（只会在行数据里看到 `qfq_anchor_date=None`、`is_st=None`）！
- 对直接 SQL 读 `stock_daily_qfq` 的因子引擎：
  - ❌ **严禁只写 `WHERE adjustflag=2`**：会把隔离提交窗内的 **55,113 行纯 `adjustflag=2`** 当作可用 qfq 放进面板（它们的相邻日期混有 `adjustflag=3` raw 尺度行，截面上形成 §2.2.1 前半段看到的 `prev_c=16.46 / close=13.26` 跨尺度假涨跌——那些全市场“异常跳变”样本 `001872`、`001914`、`302132` 经核查 100% 落在 58 只混合股内）。
  - ❌ 也严禁只过滤当行 `qfq_anchor_date IS NULL` 就以为剩下的窗口边界都干净（虽然实测在本库中 `qfq_anchor_date IS NULL` 恰好等价于 58 股全部行，但按**股票集合排除这 58 股**语义最直接、最不依赖窗口边界巧合）。
  - ✅ 推荐与官方全历史语义一致的做法：在 staging / 因子输入层**显式维护 58 只混合隔离股票黑名单（或 `NOT EXISTS` 该股含 `adjustflag=3` 的提交窗口判定），对这 58 股全历史剔除（或明确只隔离 `[20120101, 20261201]` 并对尾部 928 行单独标记“未做事件重锚、非 ST 亦缺失”的降级状态）**。首版建议直接剔除这 58 股 + 9 只 pending 股，得到 **5,160 只**干净非 pending 股票全集。

---

## 4. 必查项 3：`is_st` 缺口、非 ST Universe 还原与涨跌停阈值口径

### 4.1 精确分界日期（按年-月、`value_origin`、`source` 与逐日核验）

SQL 口径摘要：

```sql
-- 全市场按月是否出现 NULL（核查所有月份，不只看抽样月）
SELECT substring(trade_date,1,6) AS ym, count(*) AS rows,
       count(*) FILTER (WHERE is_st IS NULL) AS st_null
FROM stock_daily_qfq GROUP BY substring(trade_date,1,6)
HAVING count(*) FILTER (WHERE is_st IS NULL) > 0 ORDER BY ym;

-- 按月 × value_origin × source（全表分组的非零部分；<=202611 各月 st_null 全为 0）
SELECT substring(trade_date,1,6) AS ym, value_origin, source, count(*) AS rows,
       count(*) FILTER (WHERE is_st IS NULL) AS st_null,
       min(trade_date) FILTER (WHERE is_st IS NULL) AS min_st_null_d
FROM stock_daily_qfq
GROUP BY substring(trade_date,1,6), value_origin, source
ORDER BY ym, value_origin;

-- 临界区逐日 × value_origin × source
SELECT trade_date, value_origin, source, count(*) AS rows,
       count(*) FILTER (WHERE is_st IS NULL) AS st_null,
       count(*) FILTER (WHERE is_st=1) AS st1, count(*) FILTER (WHERE is_st=0) AS st0
FROM stock_daily_qfq WHERE trade_date >= '20261125'
GROUP BY trade_date, value_origin, source ORDER BY trade_date, value_origin;
```

实测结果：
- **全表所有月份中，只有 `202612` 一个月份存在 `is_st IS NULL`**：`201201` 至 `202611` 的每一个月 `is_st` NULL 行数都是 **0**。全表 `is_st` 非空值严格只有 `0` 和 `1`（`0`：**12,752,005** 行，`1`：**317,560** 行，NULL：**83,072** 行；三者之和 = **13,152,637** 精确等于总行数，不存在 -1 或 2 等其他值）。
- **精确分界日期 = `20261202`**：
  - `20261201`（含）之前：100% 非空。以 `20261201` 当天为例：`upstream_qfq` **5,205** 行（`st1=192`、`st0=5,013`）+ `local_reanchor` **19** 行（`st1=1`、`st0=18`）= **5,224 行全部非空**，其中 `is_st=1` 共 **193** 只、`is_st=0` 共 **5,031** 只。
  - `20261202` 起出现大面积 NULL，但每天仍残留少量 `upstream_qfq` 非空行，原因是部分股票后来被整票 `qfq-refresh` / 新股 `initialize_daily_qfq` 重建（把 `20261202` 之后的窗口重新写成上游 `adjustflag=2` 响应，恢复 `isST`），未被刷新的行则保持 `raw_identity` NULL。

| 月份 | `value_origin` | `source` | 行数 | `is_st` NULL 行数 | `is_st` NULL 占比 | NULL 最早日期 |
| --- | --- | --- | --- | --- | --- | --- |
| `202610` | `local_reanchor` | `baostock` | 323 | 0 | 0% | — |
| `202610` | `upstream_qfq` | `baostock` | 88,433 | 0 | 0% | — |
| `202611` | `local_reanchor` | `baostock` | 399 | 0 | 0% | — |
| `202611` | `upstream_qfq` | `baostock` | 109,298 | 0 | 0% | — |
| `202612` | `upstream_qfq` | `baostock` | **5,715** | **0** | **0%** | — |
| `202612` | `raw_identity` | `baostock` | **82,854** | **82,854** | **100%** | `20261202` |
| `202612` | `local_reanchor` | `baostock` | **237** | **218** | **92.0%**（另 19 行非空） | `20261202` |
| `202612` 合计 | — | — | **88,806** | **83,072**（**93.5432%**） | 非空 **5,734** | `20261202` |

逐日临界表（`20261130` 至 `20261223`，合计口径）：

| `trade_date` | 总行数 | `is_st` NULL 行数 | `is_st` NULL 占比 | `is_st=1` 行数 | `is_st=0` 行数 | `upstream_qfq` 残留非空行数 |
| --- | --- | --- | --- | --- | --- | --- |
| `20261130` | 5,224 | 0 | 0% | 193 | 5,031 | 5,205 |
| **`20261201`（最后全量非空日）** | **5,224** | **0** | **0%** | **193** | **5,031** | **5,205** |
| **`20261202`（分界日）** | 5,225 | **5,150** | **98.56%** | 2 | 73 | 75 |
| `20261203` | 5,225 | 5,156 | 98.68% | 2 | 67 | 69 |
| `20261204` | 5,224 | 5,162 | 98.81% | 1 | 61 | 62 |
| `20261207` | 5,224 | 5,163 | 98.83% | 1 | 60 | 61 |
| `20261208` | 5,225 | 5,163 | 98.80% | 1 | 61 | 62 |
| `20261209` | 5,225 | 5,164 | 98.83% | 1 | 60 | 61 |
| `20261210` | 5,225 | 5,164 | 98.83% | 1 | 60 | 61 |
| `20261211` | 5,224 | 5,201 | 99.56% | 0 | 23 | 23 |
| `20261214` | 5,223 | 5,205 | 99.66% | 0 | 18 | 18 |
| `20261215` | 5,223 | 5,211 | 99.77% | 0 | 12 | 12 |
| `20261216` | 5,223 | 5,218 | 99.90% | 0 | 5 | 5 |
| `20261217` | 5,223 | 5,218 | 99.90% | 0 | 5 | 5 |
| `20261218` | 5,223 | 5,223 | 100% | 0 | 0 | 0 |
| `20261221` | 5,223 | 5,223 | 100% | 0 | 0 | 0 |
| `20261222` | 5,223 | 5,223 | 100% | 0 | 0 | 0 |
| **`20261223`** | **5,224** | **5,223** | **99.9809%** | **0** | **1**（`upstream_qfq` 的 `301639`） | **1** |

（注：`20261201` 的 `is_st=1` 在 `upstream_qfq` 为 192、`local_reanchor` 为 1，合计 193；`20261202` 起 `upstream_qfq` 残留行的非空 `is_st` 也随这些残留股后来是否仍 ST 而变，12-18～12-22 残留行里均无 `is_st=1`，`20261223` 唯一非空行是 `is_st=0` 的 `301639`——因此 **12-23 全表 `is_st=1` 行数为 0**！直接写 `WHERE is_st=0` 在 12-23 只剩 1 只股票；写 `COALESCE(is_st, 0)=0` 则把约 190 只真实 ST 股全部当成非 ST 放进 Universe。）

### 4.2 为什么增量写 NULL、为什么 12-02～12-04 也是 `raw_identity` 而 `stock_daily_raw` 首行却是 12-07

源码铁证：
1. `stock_daily_raw` 表结构本身**没有 `is_st` 列**（DDL `src/qstock_cli/sql/019_stock_daily_raw.sql:5-23`，列为 OHLC/preclose/volume/amount/amplitude/change_percent/change_amount/turnover_rate/tradestatus/source/updated_at）；`qfq_incremental._ingest_raw_day` 落 raw 时也没有请求或写入 `isST`（`src/qstock_cli/qfq_incremental.py:126-158`）。
2. 日常追加 `upsert_qfq_raw_identity` 的 INSERT...SELECT 列表把第 14 个 `is_st` 位置**硬编码为字面量 `NULL`**（`src/qstock_cli/repository.py:203-210`：`... turnover_rate, tradestatus, change_percent, is_st, source, ... SELECT ..., turnover_rate, tradestatus, change_percent, NULL, source, 'raw_identity', %s, NULL FROM stock_daily_raw`），并且 `ON CONFLICT (stock_code, trade_date) DO UPDATE` 分支显式执行 **`is_st = NULL`**（第 216 行）。因此任何走过 `upsert_qfq_raw_identity` 的行，`is_st` 必然被写成 NULL。
3. 重锚函数 `reanchor_daily_qfq` 只更新 `open/high/low/close/preclose`、`value_origin='local_reanchor'`、`qfq_anchor_date` 和 `updated_at`（`src/qstock_cli/repository.py:270-282`），**不修改 `is_st`**。所以 `20261202`～`20261221` 中先以 `raw_identity` 写入（`is_st` 已是 NULL）后又被后续事件乘算历史价格的那 **218 行**，`value_origin` 变成了 `'local_reanchor'`，但 `is_st` 仍然是 NULL！这就是为什么“`local_reanchor` 有 218 行 `is_st` NULL”，也是不能单凭 `value_origin='local_reanchor'` 推断 `is_st` 非空的原因。
4. **时间线溯源（解释 12-02 分界、12-08 创建时间、12-07 raw 首行三者看似矛盾的现象）**：
   - `stock_daily_qfq` 中 `trade_date` 为 `20261202` / `03` / `04` 的 `raw_identity` 行分别有 **5,131 / 5,137 / 5,143 行**，但它们的 `created_at` 并不是 12-02～12-04，而是集中在 **`2026-12-08 19:02:40`～`19:21:23+08:00`**；`qfq_backfill_commit` 中同一时段（`2026-12-08 19:03`～`19:21`）恰有一系列 `run_id` 为 `qfq-20261208T11...Z-...` 的逐票提交，窗口 `window_end` 正是 `20261202` / `03` / `04`（`window_start='20120101'`）——说明 **12-02～12-04 的 `raw_identity` 是 12-08 晚间在源库跑有界补窗/追赶（`allow_backfill=True` 路径）时生成的**。
   - 现库 `qstock_prod` 的这些行保留了源库原始 `created_at`（`src/qstock_cli/direct_delivery.py:59` 的 `_QFQ_COLUMNS` 包含 `created_at, updated_at`，第 1156-1171 行恢复后逐行核对 `timestamps_match`），但 **`direct-restore` 只恢复交付族内的 `stock_daily_qfq`、提交台账、清单等，不恢复内部表 `stock_daily_raw`**（`_GENERIC_TABLES` 仅含 sw/zt_pool/reference 族，`src/qstock_cli/direct_delivery.py:73-85`；qfq 恢复只插 `stock_daily_qfq` 与 `qfq_backfill_commit`，`src/qstock_cli/direct_delivery.py:1149-1185`）。生产恢复台账 `collection_log` 在现库的首条 `stock_daily_raw` 记录是 `id=16`、`trade_date='20261207'`、`started_at='2026-12-11 22:23:08'`（detail `adj-backfill raw-day 20261207~20261211`），此后 `20261207`–`20261211` 追赶了 raw（26,123 行口径见 `docs/research/2026-12-16-restore-acceptance-221.md:12,56-57`），而 `stock_daily_raw` 冻结边界外的 `20261202`–`20261204` 从未在现库重新落 raw。
   - 结果：**分界日期由 `stock_daily_qfq.value_origin` 决定（`20261202`），而不是由现库 `stock_daily_raw.min(trade_date)` 的 `20261207` 决定**。`20261202`–`20261204` 的 15,411 行 `raw_identity` 继承自恢复前导出的 qfq 归档，`20261207` 起才是现库本地 raw 实时追加。全过程 `is_st` NULL 都由同一个函数 `upsert_qfq_raw_identity` 造成，命令来源为 `append_daily_qfq`（日常 `morning` / `close` / `qfq-catchup` 与有界补窗追赶共用此入口，`src/qstock_cli/qfq_incremental.py:361-366`、`src/qstock_cli/tools_daily.py:291-293`）。

### 4.3 `is_st` 非空段是不是“逐日历史 ST”而不是“当前名回填”？

实证是**真逐日历史 `isST`**，证据有三条：
1. 在 46,668 个干净股票日上，现库 `is_st` 与 2026-11-20 归档 raw 的逐日字段 `isST` **100%（46,668/46,668）一致**。
2. 在 `trade_date <= '20261201'` 的非空行中做 `LAG(is_st)` 状态迁移统计：
   - 曾出现过 `is_st=1` 的股票共 **679 只**；
   - 其中发生过 **`0 → 1`（非 ST 变 ST / 戴帽）迁移**的股票有 **618 只**，全表 `0 → 1` 迁移共 **745 次**；**`1 → 0`（摘帽）迁移共 674 次**。
   如果只是拿当前名称回填，历史序列不会出现如此大量的 0→1 / 1→0 双向转换。
3. `is_st` 在停牌占位行（`tradestatus=0`）上也有值（309,519 行 `ts=0` 中 309,444 行 `is_st` 非空，仅 75 行因 12 月 `raw_identity` 而 NULL），例如 `300366` 在 `20261201` 停牌（`change_percent` NULL）时 `is_st=1`。

结论：`trade_date <= '20261201'` 的非 ST Universe（`is_st=0` 且剔除北交所/混合/pending 按规则）是库内可信的逐日 PIT 非 ST 标志（在“上游 baostock `isST` 字段如实反映 T 日 ST 状态”这一源口径内成立；`isST` 的精确生效时点是当日盘前还是盘后由上游定义，本地无官方公告时间戳，列入 §8 待验证）。

### 4.4 `20261202`–`20261223` 非 ST Universe 还原线索评估

#### 4.4.1 `stock_list.stock_name` 的真实快照时点与源码语义（纠正“当前名”说法）

- DDL：`src/qstock_cli/sql/009_stock_list.sql:3-8`（只有 `stock_code` 主键、`stock_name`、`source`、`updated_at`，无历史日期轴）。
- **现行** upsert 源码确实不覆盖已有非空名称：`stock_name = COALESCE(NULLIF(stock_list.stock_name, ''), EXCLUDED.stock_name)`（`src/qstock_cli/repository.py:366-373`），注释说明为保留旧名（第 380-387 行）；`stock_list_refresh.py:13-17, 121-134` 同时披露“名称差异未覆盖”。
- **但库内现有名称并不是现行逻辑跑出来的“初始名”，也不是 12-23 当前名**：通过 `git log -S'COALESCE(NULLIF(stock_list.stock_name' -- src/qstock_cli/repository.py` 核查，该 `COALESCE` 保留旧名逻辑由提交 **`9c6d6e0`（`2026-12-20 13:20:09 +0800`，spec #300 / #321 提交）** 才引入；在该提交之前（用 `git show 9c6d6e0^:src/qstock_cli/repository.py` 核实）SQL 是 **`stock_name = EXCLUDED.stock_name`（直接覆盖名称）**。
- 现库 `stock_list` 实测：
  - 总计 **5,583 行**；`source='baostock'` 的 **5,224 行** `updated_at` **全部等于 `2026-12-12 10:55:45.426514`**；`source='akshare'` 的 **357 行（全部是 `920xxx` 北交所）** `updated_at` **全部等于 `2026-12-11 15:56:56.277375`**；`updated_at` 全局最大值就是 `2026-12-12 10:55:45.426514`（此后 `stock_list` 未再更新名称或时间戳）。
  - `collection_log` 中 `section='stock_list'` 有 2 条记录，均为 `20261212`（10:28 `rows=5564` 与 10:55 `rows=5224`，`source='baostock'`，detail 记录 akshare 抓取失败后回退 baostock）。这正是 12-12 用 baostock 名称批量刷新覆盖了当时存量行的结果（当时跑的是 `9c6d6e0` 之前的代码）。
  - 与 12-04 冻结 `stock_list` 工件（`files/direct-delivery-223_20120101_20261204/families/qfq/data/stock_list.jsonl.gz`，5,582 行）对比：
    - 冻结 5,582 个代码**全部仍在现库**；现库多出的 1 个代码是 **`301661`（`猎奇智能`，2026-12-08 上市）**（由 12-12 刷新新增）。
    - 名称与冻结 12-04 完全相同的有 **5,520** 个，不同的有 **62** 个：其中约 59 个是名称格式规范化差异（如冻结名 `'万  科Ａ'` 含空格/全角 vs baostock 的 `'万科A'`），涉及 ST 增减的只有 **3 个**（典型如 `000698`：冻结 12-04 名 `ST沈化` → 现库名 `沈阳化工`；`603778`：冻结名 `国晟科技` → 现库名 `ST国晟`）。
  - 结论：**现库 `stock_list.stock_name` 实质是一份 `2026-12-12 10:55`（baostock 主刷新）/`2026-12-11 15:56`（BSE 行）的静态名称快照**——**既不是 12-23 当前名，也不是历史 PIT 名**（对 12-02～12-23 任意一天统一用 12-12 的名称都带有 12-12 时点信息）；而且未来若用现行代码重跑 `stock-list`，由于 12-20 起改为 `COALESCE` 保留旧名，**`stock_name` 会继续停留在 12-12 这份旧名不再更新**，这一“名称冻结”副作用对后续运维和未来读者必须显式知悉。
  - `stock_name LIKE '%ST%'` 统计：全表 **197** 行含 `ST`（其中 `ST` 开头 **109**、含 `*ST` **88**）；去掉 357 只北交所中的 3 只 ST 后，沪深非 920 代码的 ST 名为 **194** 只（在 `20261223` 当日有 qfq 行的股票中对应 **191** 只，另外 3 只为 12 月上旬已退市不在 12-23 的 `002717`/`688121`/`688496`）。

#### 4.5 `zt_pool`、`lhb` 等其他库内表的辅助能力与实测覆盖率/准确率

SQL 口径摘要：
- `zt_pool` 按 `pool_type` 统计行数、`is_st` 非空率与 `stock_name LIKE '%ST%'`；将 `zt_pool`（`pool_type='zt'`）在 `trade_date <= '20261201'` 的非空 `is_st` 与 `stock_daily_qfq.is_st` 同主键 join 求一致率；再对 `20261202`–`20261223` 的 `is_st IS NULL` 行统计与 LOCF 的一致率及覆盖率。
- LOCF 口径：对每个 `(stock_code, trade_date)` 取同股 `s2.trade_date <= trade_date` 且 `s2.is_st IS NOT NULL` 的最大 `trade_date` 对应 `s2.is_st`（`SELECT ... ORDER BY trade_date DESC LIMIT 1`；等价于 `last_value`/`ignore nulls` 向后沿用最近一次已知 `is_st`）。

实测：
1. **`zt_pool` 总体与 `is_st` 准确性**（全表 31,600 行，覆盖 245 个交易日 `20251219`–`20261223`）：
   - `pool_type='zt'`（涨停池）：**19,284** 行，`is_st` 非空 **17,495** 行，`is_st=true` **2,207** 行；`stock_name LIKE '%ST%'` 也是 **2,207** 行（`zt` 内 `is_st` 非空时与名称含 `ST` 完全对应）。
   - `pool_type='dt'`（跌停池，6,013 行）与 `pool_type='zb'`（炸板池，6,303 行）：`is_st` **全部 NULL**（DDL `src/qstock_cli/sql/025_zt_pool_fuyao_columns.sql:16-22` 明确 `is_st` 只有涨停池 `zt` 有源，dt/zb 恒 NULL）。
   - **与日线 `is_st` 重叠期（`20251219`–`20261201`）交叉表**（`pool_type='zt'`）：

| `zt_pool.is_st` | 日线 `qfq.is_st` | 行数 | 一致性 | `change_percent` 补充观察 |
| --- | --- | --- | --- | --- |
| `true` | `1` | **2,018** | **100% 落在对角线** | 其中 229 行 `abs(chg)>5.5`（因 7-06 后主板 ST 已是 10% 或创业板/科创板 20%） |
| `false` | `0` | **15,085** | **100% 落在对角线** | — |
| `NULL`（部分未落 `is_st` 的 zt 行） | `0` | 1,085 | 全部 `is_st=0` | — |
| 反向错位（`zt=true, q=0` 或 `zt=false, q=1`） | — | **0** | **错位 0 行** | — |

   - 合计在 `pool_type='zt'` 且 `zt.is_st` 非空的重叠样本 **17,103 行**中，与日线 `is_st` 完全一致的比例是 **17,103 / 17,103 = 100.000%**。
   - 但在 **`20261202`–`20261223`（日线 `is_st` NULL 段）**，`zt_pool`（`pool_type='zt'` 且 `is_st IS NOT NULL`）只覆盖 **214 个 NULL `is_st` 股票日**（涉及 186 只股票，仅占 **83,072** 个 NULL 行的 **0.2576%**）——这 214 行与 LOCF 值 **214/214 一致（0 分歧）**，但覆盖面太窄，无法单独还原全市场非 ST。
   - 另注意 `zt_pool` 中还有大量 `pool_type='zt'` 但 `is_st IS NULL` 的行（12-07～12-23 有 497 行，重叠期有 1,085 行）——这些行大多来自未写 `is_st` 列的旧 `dataapi`/THS 留档或 fallback 批次（`is_new` 等列可区分，表内无 `source` 列），不能将 `is_st IS NULL` 当 `false`；同时 `zt_pool.stock_name` 只在当天池内股票上有值，ST 股未涨停/跌停当日不在池中（覆盖抽样性偏差大）。`zt_pool` 的 `latest_price` 是 raw 未复权价（已用 raw 表验证 711/711 差 <0.0051；ADR 0024 / 字典 `docs/database-dictionary.md:288`），可在 2025-12-19 后辅助做 raw 价旁证，但不能提供全市场 ST 状态。
2. **`lhb_basic` / `lhb_stock_statistic` / 其他带名称表**：
   - `lhb_basic` 3,913 行（55 天，`20261008`–`20261223`）有当日 `stock_name`；`lhb_stock_statistic` 49,826 行（同 55 天）也有 `stock_name`。
   - 两表同日同股名称的 ST 标志一致性：在 `20261202`–`20261223` 两表都有行的 **1,072** 行上，ST 名称判断一致 **1,068** 行（**99.63%**，4 行不一致，如 `300663` 在 `20261202` 的 `lhb_basic` 名 `ST科蓝` 而 `lhb_stock_statistic` 名为 `科蓝软件`）——说明**即使同一交易日，不同来源表的 `stock_name` 也可能不一致**，名称字符串只能作弱旁证。
   - 用 `lhb_stock_statistic` 的当日名称与 LOCF 对比：在 12-02～12-23 覆盖 **13,952** 个 NULL `is_st` 股票日（1,057 只股票，覆盖 NULL 行的 **16.79%**），其中 `name_st` 与 LOCF 一致 **13,912** 行（**99.71%**），分歧 40 行（`name_st=1 而 LOCF=0` 14 行、`name_st=0 而 LOCF=1` 26 行）。结合 `zt_pool`（所有 pool_type 的当日 `stock_name`）+ `lhb_basic` 当日名称覆盖则仅 **2,022** 行（2.43%）。这些分歧主要发生在**真正戴帽/摘帽切换窗口**（见下）。

#### 4.6 三种非 ST 近似方案在 `20261223` 的量化对比

在 `20261223` 当日 5,224 行 qfq 上（`is_st` 非空仅 1 行：`is_st=0`；`is_st=1` 为 0）：

| 方案 | 覆盖行数 | 判为 ST 的股票数 | 判为非 ST 的股票数 | 与基准 LOCF（190 ST）的分歧数 | 评价 |
| --- | --- | --- | --- | --- | --- |
| 直接 `is_st=0`（现状列） | **1**（非空非 0） | 0 | **1** | — | ❌ 不可用（Universe 崩塌到 1 只） |
| `COALESCE(is_st, 0)=0`（NULL 当非 ST） | 5,224 | **0**（漏掉全部 ST） | 5,224 | — | ❌ 不可用（约 190 只 ST 全部混入） |
| **方案 A：LOCF（每股最近非空 `is_st` 顺延到 `<=trade_date`）** | **5,224（100%）**（其中 190 只沿用 `20261201` 值，新上市/初始化股沿用其各自 `upstream_qfq` 初始化日的非空 `is_st`） | **190** | **5,034** | 基准本身 | ✅ **本地最优近似**；最近 `is_st` 观测日期 `min='20261201'`，没有一只股票的 LOCF 要回溯到 12-01 之前（`min(last_nonnull_st_date) = '20261201'`） |
| 方案 B：沿用固定 `20261201` 截面 `is_st` | 5,221（3 只在 12-01 无行：`301639` 等 12-02 后新股） | 190（12-01 的 193 只 ST 中有 3 只 12 月退市不在 12-23） | 5,031（另 3 只新股无值） | 0（在都有值的 5,221 只上） | ⚠️ 对新上市股覆盖不全，不如逐股 LOCF |
| 方案 C：用 `stock_list.stock_name` 含 `ST` 过滤（12-12 快照名） | `stock_list` 覆盖 **5,223 / 5,224** 行（缺 `301639` 1 行；实测 `stock_list` 与 qfq 全历史只差 `301639` 一只） | **191** | **5,032**（另 1 行无清单记录） | 与 LOCF 在 5,223 只共同股上 **5 只**分歧（共同 ST **188**、LOCF-only ST **2**、名称-only ST **3**） | ⚠️ 12-12 快照，既非当日又漏 12-12 后新股 `301639`；但与 LOCF 高度接近 |

补充核对：方案 A（LOCF）把不在 `stock_list` 的 `301639` 判为非 ST（它本身 `20261223` 行 `is_st=0`），故方案 A 在全部 5,224 行上给出 190 ST / 5,034 非 ST；方案 C 需 inner/left join `stock_list`，对无清单的 `301639` 须显式兜底规则（按未知或按其新股 `is_st=0` 放行）。

**方案 A 与方案 C 在 12-23 分歧的 5 只明细（揭示了真实的 12 月戴帽/摘帽事件）**：

| `stock_code` | `stock_list.stock_name`（12-12 快照） | `20261201` `is_st`（LOCF） | 12-23 `change_percent` | 库内其他时点证据与解读 |
| --- | --- | --- | --- | --- |
| `000698` | `沈阳化工`（无 ST） | **1** | -3.1056 | 12-04 冻结工件中旧名正是 **`ST沈化`**；说明 12-04 时仍为 ST，**12-04 之后至 12-12 间摘帽** → LOCF（沿用 12-01）已过期，方案 C（12-12 名）在此股更接近真值 |
| `300366` | `创意信息`（无 ST） | **1**（12-01 停牌行 `is_st=1`） | -2.8846 | `zt_pool` 在 **`20261202`** 的当日 `stock_name` 已是 **`创意信息`（无 ST）**，LHB 后续记录也全为 `创意信息` → 该股**在 12-02 即摘帽**（12-01 停牌日 baostock `is_st` 仍为 1）→ LOCF 从 12-02 起即多算 1 只 ST |
| `000877` | `ST天山` | **0**（11-20～12-01 全部 `is_st=0`） | -0.4464 | 12-04 冻结旧名为 **`天山股份`**（无 ST），现库 12-12 快照变为 `ST天山` → **在 12-04 之后至 12-12 间新戴帽**（`000877` 为主板 000 股，若 12 月戴帽后主板 ST 涨跌幅已是 10%，其 -0.4464% 正常波动不冲突）→ LOCF 漏算 1 只 ST |
| `603778` | `ST国晟` | **0**（11-20～12-01 全部 `is_st=0`） | **-10.0457** | 12-04 冻结旧名为 **`国晟科技`**，`lhb_basic` 自 **`20261209`** 起名称已为 **`ST国晟`**；12-15～12-23 多日 `change_percent` 为 `-10.0`、`-9.76`、`-10.05` 等 10% 跌停量级（符合 7-06 后主板 ST **10%** 跌停）→ **在 12-04～12-09 间新戴帽**，LOCF 漏算 ST |
| `300663` | `ST科蓝` | **0**（12-01 停牌 `change_percent` NULL；11-27 `+20.07`、11-30 `+20.03`） | -7.5881（创业板 20% 波动范围） | **各源名称本身冲突**：12-04 冻结名已是 `ST科蓝`，但 `lhb_stock_statistic` 从 11-30 到 12-23 全部记 `科蓝软件`（无 ST），而 `lhb_basic` 与 `zt_pool(dt)` 在 `12-02` 记 `ST科蓝` → 该股在戴帽/摘帽切换或上游名称更新不同步边界上，名称法与 `is_st` 本身都存在源间差异，应标为不确定样本 |

**综合量化结论（近期非 ST Universe 建议口径）**：
- 12-01 的 `is_st` 基准与 12-12 快照名称在 5,223 只共同股票上分歧只有 **5 只（0.096%）**；考虑到 12-02～12-23 横跨 16 个交易日，估计真实非 ST 判定误差在 **约 3–6 只 / 5,220 只（约 0.06%–0.12% 的股票数）**量级（非精确证明，需标注为近似）。对因子截面 IC 的影响预期远小于 1% 股票变动，但对要求“严格 PIT 非 ST”的 Spec 声明仍**不达标**。
- **推荐落地近似**：对 `trade_date <= '20261201'` 直接用 `is_st=0`；对 `20261202`–`20261223` 使用 **逐股 LOCF（截至当日的最近一次非空 `is_st`）作为非 ST 基线**，并叠加**只使用不晚于目标日的有日期佐证**（例如若当日或前一交易日 `lhb_basic`/`zt_pool` 当日名称明确显示已摘帽则剔除出 ST——注意这会把估计做成混合规则，若不做严格 PIT 规则研究，保持纯 LOCF 更简单可复现，并将上述 5–6 只边界股列入披露清单）。**严禁用当前名称回填 2012–2025 历史 ST**（历史非 ST 只用 `is_st=0`）；`20261202` 之后未来交易日若仍由 `raw_identity` 追加，`is_st` NULL 会**持续累积扩大**，这是写链缺陷而非一次性历史缺口（建议毕业代码侧修复票，见 §9）。
- 若要把 `20261202` 之后的非 ST Universe 升级为严格 PIT，必须在地图外通过**有租约/授权的上游重采（baostock 日线 `isST` 或全市场 `adjustflag=2` 单票刷新 12 月窗口）或带日期的权威风险警示名单**补齐并走可还原工件——本票内零上游、零写入，未做。

### 4.7 涨跌停阈值口径与 `change_percent` 直方图核验

#### 4.7.1 库内没有涨跌停价列，用 `change_percent` 推断的能力与限制

- `stock_daily_qfq` **没有 `limit_up` / `limit_down` 价格列**（DDL `src/qstock_cli/sql/021_stock_daily_qfq.sql` 第 4-24 行）。日线 OHLC 为前复权价（10 位小数），`preclose` 也是 qfq 复权价（除息参考价），`volume`/`amount`/`turnover_rate` 为 raw。
- 若要用交易所精确规则判涨停价 `round_half_up(raw_preclose × (1 + p), 2)`，需要 **raw `preclose`**：在 `m_t = 1` 段可用 `preclose_q`，在 `m_t != 1` 段需有 raw 数据；若用 qfq 价近似（`close_q` 与 `preclose_q` 比值与 raw 相同，故 `close_q / preclose_q` 比例在数学上与 `close_raw / preclose_raw` **完全等价**！），所以**用 `close_q / preclose_q - 1`（即 `change_percent`）来判断是否触及涨停比例本身不受前复权缩放影响**——限制只来自“涨停价四舍五入到 0.01 元”导致的百分比偏移，以及新股无涨跌幅窗口。
- 用 `change_percent` 直方图验证板块 × 日期 × ST 阈值（样本窗口：`2015-01-05`–`01-30`、`2020-08-17`–`09-30`、`2023-05-04`–`05-31`、`2025-12-01`–`12-31`、`2026-12-01`–`12-23`，过滤 `adjustflag=2`、`qfq_anchor_date IS NOT NULL`、`tradestatus=1`）：

SQL 口径摘要：

```sql
SELECT
  CASE WHEN stock_code LIKE '688%' OR stock_code LIKE '689%' THEN 'STAR'
       WHEN stock_code LIKE '300%' OR stock_code LIKE '301%' OR stock_code LIKE '302%' THEN 'ChiNext'
       WHEN stock_code LIKE '60%' OR stock_code LIKE '00%' THEN 'Main' END AS board,
  CASE WHEN trade_date < '20200824' THEN 'pre_20200824'
       WHEN trade_date < '20230410' THEN '20200824_to_20230409' ELSE 'post_20230410' END AS regime,
  is_st,
  count(*) AS rows,
  count(*) FILTER (WHERE abs(change_percent) > 10.5) AS abs_gt_10_5,
  count(*) FILTER (WHERE abs(change_percent) > 5.5) AS abs_gt_5_5,
  count(*) FILTER (WHERE change_percent BETWEEN 9.8 AND 10.2) AS up_9_8_10_2
FROM stock_daily_qfq
WHERE ... -- 上述样本窗口、adjustflag=2、qfq_anchor_date IS NOT NULL、tradestatus=1
GROUP BY 1, 2, is_st ORDER BY 1, 2, is_st;
```

实测结果摘要：
1. **创业板（`300/301`）注册制 20% 切换日精确为 `2020-08-24`**：
   - 逐日统计 `300%` / `301%` 股票：`20200817`–`20200821` 每天约 795 行，`change_percent > 10.5` 与 `< -10.5` 的合计行数 **每天为 0**（`change_percent` 在 `[9.8,10.2]` 的行数每天 5～28 行，明显为 10% 涨停簇）；
   - **`20200824` 当天**：`change_percent > 10.5` 达 **28 行**、`< -10.5` 达 **1 行**（合计 **29** 行超 ±10.5%），`[19.5, 20.5]` 区间出现 **2** 行，`[9.8,10.2]` 只剩 2 行；随后 `20200825`–`20200831` 每天超 ±10.5% 的行数在 **15～43** 行。
   - 全样本区间汇总：`2020-08-24` 前样本 `ChiNext is_st=0` 的 `abs(chg)>10.5` 仅 7/10,667（新股/特殊复牌），而 `up_9_8_10_2` 有 322 行；`2020-08-24` 后样本 `up_19_8_20_2` 达 202～217 行，`abs(chg)>10.5` 达 707～1,102 行。**`20200824` 是硬切换点**。
2. **科创板（`688`，以及 CDR `689009` 属 `68` 段）自上市起即为 20%**：即便在 `20200817`–`20200821`（创业板尚未切 20%）期间，`688` 样本 775 行中就有 **29** 行 `abs(chg)>10.5`；后续样本 `[19.5,20.5]` 区间稳定出现涨停簇（`up_19_8_20_2` 为 43～25 行等）。科创板上市前 5 个交易日无涨跌幅限制（主板注册制 `2023-04-10` 起新股前 5 日也无涨跌幅限制）——因此 `abs(chg)>20.5` 的少量行属于新股无涨跌幅窗口或重组复牌等特殊日，不能简单归为脏数据。
3. **主板非 ST（`is_st=0`）10% 涨停簇分布（2025-11～12 精确直方图，`0.1%` 步长）**：

| `change_percent` 区间（%） | 行数 | 区间（%） | 行数 |
| --- | --- | --- | --- |
| `[9.5, 9.6)` | 4 | `[10.0, 10.1)` | **1,414** |
| `[9.6, 9.7)` | 6 | `[10.1, 10.2)` | 62 |
| `[9.7, 9.8)` | 7 | `[10.2, 10.3)` | 2 |
| `[9.8, 9.9)` | 31 | 合计（含下方 9.9 行） | 见下 |
| **`[9.9, 10.0)`** | **877** | 合计 `[9.8,10.2]` 占比 | **(31+877+1414+62) / 2,403 = 2,384/2,403 = 99.21%** |

   - 注：上表区间按 `floor(chg*10)/10` 精确 numeric 分组，其中 `[9.8,10.2]` 核心带占 **99.2%**，主峰在 `[9.9,10.1)`（2,291/2,403 = 95.3%）；少量低价股因 0.01 元涨停价取整外溢到 `9.5`～`9.8` 或 `10.2` 附近（如低价 1～2 元股 0.005 元半档对应 `0.25%–0.5%`）。样本非 ST 全分布中还有 `abs(chg)>10.5` 的少量行（各窗口 14～35 / 5～7 万行，约 0.02%–0.05%，主要为新股/复牌无涨跌幅日）。
   - **主板非 ST 也有少量落在 5% 附近的日常波动**（如 `[4.8,5.2]` 区间在主板非 ST 样本有 281～571 行，与主板 ST 的 5% 涨停区间高度重叠）——所以“涨幅在 4.8～5.2%”完全不能反推“这是 ST 股涨停”。
4. **ST 股票的涨跌停幅度分板块、分日期截然不同（核心实测）**：
   - **主板 ST（`60/00` 且 `is_st=1`）在 `2026-07-03` 及之前是严格 5%**（见下节精确分界），而在 **`2026-07-06` 起切换为 10%**。所以在 `2026-12-23` 上看到名称仍带 `*ST` / `ST` 的股票出现 **`+10.14%`（`002547` `*ST春兴`）、`+9.99%`（`002856` `*ST美芝`）、`-10.05%`（`ST国晟`）以及 `dt` 池内 `ST海王 -10.26%`、`*ST启环 -9.38%`** 全部是**合规的 10% 涨跌停**，不是 `zt_pool.is_st` 或日线 `is_st` 数据错误！这解释了之前粗查时对“ST 票涨 10%”的疑惑——**`is_st` 是对的，旧“ST 5%”规则假设过时了**。
   - **创业板 ST 与科创板 ST 并不是 5%**：样本中创业板 `is_st=1` 在 `post_20230410` 组 1,210 行里有 **73 行（6.03%）`abs(chg)>5.5`、22 行（1.82%）`abs(chg)>10.5`**，且有落在 `[19.8,20.2]` 的涨停簇（2 行）；科创板 `is_st=1` 165 行里有 **12 行（7.27%）`abs(chg)>5.5`、4 行 `abs(chg)>10.5`**，以及 `688066` 在 12-23 的 `zt_pool(dt)` 中名称为 `*ST航图`、当日 `close/preclose` 跌幅 `-20.0%`（20% 跌停量级），该股 `20261201` 日线 `is_st=1`（LOCF 判定 ST）——实证创业板/科创板 ST 适用 **20%** 涨跌幅限制。
   - 用 `change_percent` 阈值还原 ST 身份为什么不可行：在 `20261201` 主板（`60/00`）正常交易行中，`is_st=1` 共 138 行，其中 **`abs(change_percent) <= 4.5%` 的有 115 行（83.33%）**；而 `is_st=0` 的 3,053 行中也有 **29 行**涨幅落在 `[4.8,5.2]`、3,053 行里绝大部分也在 ±4.5% 内。ST 股票绝大多数交易日并不涨停，日涨跌幅分布与普通股票重叠 → **无法靠当日涨幅阈值区分 ST 与非 ST**。

#### 4.7.2 重大规则实测：沪深主板 ST 涨跌幅于 `2026-07-06` 由 5% 切换为 10%

SQL 口径摘要：

```sql
-- 月度趋势定位切换月份
SELECT substring(trade_date,1,6) AS ym, count(*) AS rows,
       count(*) FILTER (WHERE tradestatus=1) AS ts1,
       count(*) FILTER (WHERE tradestatus=1 AND abs(change_percent) > 5.5) AS gt_5_5,
       count(*) FILTER (WHERE tradestatus=1 AND change_percent BETWEEN 4.85 AND 5.15) AS pos_near_5,
       count(*) FILTER (WHERE tradestatus=1 AND change_percent BETWEEN 9.85 AND 10.15) AS pos_near_10
FROM stock_daily_qfq
WHERE trade_date >= '20230101' AND is_st=1 AND (stock_code LIKE '60%' OR stock_code LIKE '00%')
  AND qfq_anchor_date IS NOT NULL
GROUP BY 1 ORDER BY 1;

-- 切换周逐日沪深分市场核对
SELECT trade_date,
       count(*) FILTER (WHERE stock_code LIKE '60%' AND tradestatus=1 AND abs(change_percent)>5.5) AS sh_gt_5_5,
       count(*) FILTER (WHERE stock_code LIKE '60%' AND tradestatus=1 AND change_percent BETWEEN 4.85 AND 5.15) AS sh_pos_5,
       count(*) FILTER (WHERE stock_code LIKE '00%' AND tradestatus=1 AND abs(change_percent)>5.5) AS sz_gt_5_5,
       count(*) FILTER (WHERE stock_code LIKE '00%' AND tradestatus=1 AND change_percent BETWEEN 4.85 AND 5.15) AS sz_pos_5
FROM stock_daily_qfq
WHERE trade_date BETWEEN '20260629' AND '20260710' AND is_st=1
  AND (stock_code LIKE '60%' OR stock_code LIKE '00%') AND qfq_anchor_date IS NOT NULL
GROUP BY trade_date ORDER BY trade_date;
```

月度实测（主板 `is_st=1`，排除混合股）：

| 月份 | 交易行数 `ts1` | `abs(chg) > 5.5` 行数 | 正 5% 带 `[4.85,5.15]` 行数 | 正 10% 带 `[9.85,10.15]` 行数 |
| --- | --- | --- | --- | --- |
| 2026-01 ～ 2026-06（各月） | 1,589 ～ 3,386 / 月 | **全部 = 0** | 每月 153 ～ 382 | **全部 = 0** |
| **`202607`** | 3,362 | **465（13.83%）** | 166（含上半月旧 5% 簇） | **58** |
| `202608` | 3,025 | 212 | **19**（仅为普通 +5% 背景波动） | 48 |
| `202609` | 2,977 | 168 | **12** | 26 |
| `202610` | 2,395 | 189 | **8** | 17 |
| `202611` | 2,947 | 313 | **16** | 40 |

2026-06-29 ～ 2026-07-08 逐日精确分界：

| `trade_date` | 沪市主板 ST `ts1` 行数 | 沪市 `abs(chg)>5.5` | 沪市正 5% 带 `[4.85,5.15]` | 深市主板 ST `ts1` 行数 | 深市 `abs(chg)>5.5` | 深市正 5% 带 `[4.85,5.15]` |
| --- | --- | --- | --- | --- | --- | --- |
| `20260629` | 72 | **0** | 9 | 80 | **0** | 3 |
| `20260630` | 69 | **0** | 7 | 81 | **0** | 20 |
| `20260701` | 69 | **0** | **25**（5% 涨停潮） | 79 | **0** | **33** |
| `20260702` | 69 | **0** | 20 | 79 | **0** | 28 |
| **`20260703`（切换前最后一日）** | 68 | **0** | **21** | 79 | **0** | **23** |
| **`20260706`（切换生效首日）** | 68 | **18（26.47%）** | **0** | 79 | **18（22.78%）** | **0** |
| `20260707` | 68 | 29 | 0 | 79 | 35 | 1（个别普通波动） |
| `20260708` | 68 | 14 | 1 | 79 | 12 | 1 |

切换后规则稳定性核验：
- 在 `2026-07-20`～`07-31`、`2026-08-01`～`09-30`、`2026-10-01`～`12-01` 三个区间统计 `[4.9,5.1]` 窄带行数分别为 **6 / 22 / 13**，低于或接近相邻非涨停区间 `[4.5,4.8]` 的行数（**17 / 39 / 34**）——**完全没有 5% 涨停的尖峰**，而 `[9.8,10.2]` 正 10% 区仍有稳定峰值。
- 把涨跌幅在 `[8,11]` 区间按 0.5% 步长分 bin（`20260706`–`20261201`）：`[8.0,8.5)` 34 行、`[8.5,9.0)` 30 行、`[9.0,9.5)` 17 行、**`[9.5,10.0)` 110 行、`[10.0,10.5)` 146 行**、`[10.5,11.0]` 3 行——清晰的 **10% 涨停峰**（外沿受低价 ST 0.01 元取整扩散）。
- 对切换后（`20260801`–`20261201`，81 个交易日）主板所有 `is_st=1` 股票逐股检查，**没有任何一只股票有 ≥ 3 天收在 `[4.85, 5.15]`**（命中 ≥3 天的股票数为 **0**）；正 5% 带偶尔的零星行属于低价取整或普通涨幅。

**结论与下游影响（重要）**：
- 沪深主板 ST（`60` / `00`）的涨跌幅限制在本地数据中呈现明确的制度切换：**`2026-07-03` 及之前为 5%（实测月度超 5.5% 为 0），自 `2026-07-06`（周一）起为 10%**。这与旧文档 `docs/research/2026-10-25-migration-parity-report.md:172` 写的“ST 5% 涨停口径”或直觉假设不一致——应以本实测数据为准（官方公告规则原文本地未存档，制度细节如适用范围是否覆盖全部主板风险警示股已由上述 0 只持续 5% 股间接验证，具体政策文号列入 §8 待验证）。
- 对 **#408 `tradable_sim`（买不进/卖不出不可成交约束）** 与 **#400 可成交 Universe**：涨跌停判定表必须按日期分段：
  - 主板非 ST：10%（全历史窗口内，除注册制新股前 5 日无涨跌幅等特殊窗口）；
  - 创业板：`trade_date < '20200824'` 为 10%（ST 亦为 5% 的历史段在 2020-08-24 前创业板 ST 也是 5%，`2020-08-24` 起创业板含 ST 均 **20%**）；
  - 科创板（`688`/`689`）：自 2019 开市起 **20%**（含 ST）；
  - **主板 ST**：`trade_date <= '20260703'` 为 **5%**，`trade_date >= '20260706'` 为 **10%**；
  - 北交所默认排除（若未来显式纳入另核 30% 规则）；
  - 新股上市前 N 日无涨跌幅 / 恢复上市首日等特殊窗口不能按固定百分比硬判（应结合上市天数表——本地 `stock_list` 无 `list_date` 列，需用该股 `min(trade_date)` 近似上市日并披露 2012 截断影响）。
- 用 `change_percent` 近似判涨停时，由于 0.01 元价格取整，涨停 `change_percent` 并不精确等于 10.0000%/20.0000%（实测主峰在 `[9.9,10.1)`，低价股外溢到约 `[9.5,10.3]`），精确做法是用 **raw `preclose` 按板块规则计算四舍五入涨停价再与 raw `close` 比对**（raw `preclose` 在 `m=1` 段等于 `preclose_q`；`m!=1` 段仍需 raw 价，或用 `zt_pool` 等涨停池名单交叉验证——但涨停池只覆盖当日封板/曾封板股票，不能识别“盘中触及涨停后未封住”以外的全部可成交边界）。

---

## 5. 必查项 4：申万行业 `sw_industry_class` PIT 真实性

### 5.1 表结构、总行数、`source_system` 与 `effective_date` 分布 Top 20

DDL 与注释（`src/qstock_cli/sql/012_sw_industry.sql:1-31`）：
- `sw_industry_meta`：`industry_code char(6) PRIMARY KEY, name text NOT NULL, level smallint NOT NULL CHECK (level IN (1,2,3))`（第 17-21 行）。
- `sw_industry_class`：`source_system text NOT NULL DEFAULT 'sw'`, `stock_code text NOT NULL`, `board_code char(6) NOT NULL`, `effective_date date NOT NULL`, `updated_at timestamp DEFAULT CURRENT_TIMESTAMP`，主键 **`(source_system, stock_code, board_code, effective_date)`**（第 24-31 行）。DDL 头注释（第 4-8 行）说明现库是从早期手工表（12,929 行）迁移扩主键而来；该迁移逻辑只改列名/加列/扩主键，不动行内容。

实测总览 SQL 与结果：

```sql
SELECT source_system, count(*) AS rows, count(DISTINCT stock_code) AS stocks,
       count(DISTINCT board_code) AS boards,
       min(effective_date), max(effective_date), min(updated_at), max(updated_at)
FROM sw_industry_class GROUP BY source_system;

SELECT effective_date, count(*) AS rows, count(DISTINCT stock_code) AS stocks
FROM sw_industry_class WHERE source_system='sw'
GROUP BY effective_date ORDER BY count(*) DESC, effective_date LIMIT 20;
```

- `source_system` **只有 `'sw'` 一个值**（无 `'em'` 留档行）；总行数 **12,929**、股票数 **5,934**、不同 `board_code` **553** 个，`min(effective_date)='1990-01-01'`、`max(effective_date)='2026-10-14'`。
- `effective_date` **不同日期值共 2,092 个**（在本地 fixture xls 的 `计入日期` 列统计；该列三元组与 DB 逐行 100% 一致，验证见 §5.3）。

Top 20 `effective_date`（合计行数 **6,488**，占 12,929 行的 **50.1818%**）：

| 排名 | `effective_date` | 行数 | 涉及股票数 | 占总行数（12,929）比例 | 分布特征说明 |
| --- | --- | --- | --- | --- | --- |
| 1 | `2021-07-30` | 3,069 | 3,069 | 23.7373% | 申万 2021 版分类切换生效批次 |
| 2 | `2014-02-21` | 1,124 | 1,124 | 8.6936% | 2014 版分类切换/批次生效日 |
| 3 | `2011-10-10` | 421 | 421 | 3.2562% | 2011 版分类调整批次日 |
| 4 | `2022-07-29` | 259 | 259 | 2.0032% | 定期调整批次日 |
| 5 | `2017-06-29` | 211 | 211 | 1.6320% | 定期调整批次日 |
| 6 | `2008-06-02` | 204 | 204 | 1.5778% | 历史调整批次日 |
| 7 | `2019-07-24` | 197 | 197 | 1.5237% | 定期调整批次日 |
| 8 | `2007-07-02` | 169 | 169 | 1.3071% | 2007 版分类调整批次日 |
| 9 | `2018-07-13` | 128 | 128 | 0.9900% | 定期调整批次日 |
| 10 | `2024-07-30` | 118 | 118 | 0.9127% | 定期调整批次日 |
| 11 | `2011-01-10` | 108 | 108 | 0.8353% | 批次生效日 |
| 12 | `2023-07-04` | 75 | 75 | 0.5801% | 批次调整日 |
| 13 | `2026-07-01` | 70 | 70 | 0.5414% | 批次调整日 |
| 14 | `2015-01-15` | 58 | 58 | 0.4486% | 批次调整日 |
| 15 | `2015-07-01` | 55 | 55 | 0.4254% | 批次生效日 |
| 16 | `2014-01-01` | 53 | 53 | 0.4099% | 年初批次生效日 |
| 17 | `2013-07-01` | 48 | 48 | 0.3713% | 半年度批次生效日 |
| 18 | `2013-01-01` | 42 | 42 | 0.3249% | 年初批次生效日 |
| 19 | `2009-06-01` | 40 | 40 | 0.3094% | 批次生效日 |
| 20 | `2006-09-01` | 39 | 39 | 0.3016% | 批次生效日 |
| **Top 20 合计** | — | **6,488** | — | **50.1818%** | 精确行数占比，非四舍五入后逐项相加 |

注：`2026-10-14` 是文件内最大 `计入日期`，不是最新导入日——说明这份分类文件内容本身停在 **2026-10-14** 版本（至核查日 `2026-12-24` 已滞后 **70 个自然日**）。这对 2026-10-14 之后的近期截面有直接影响（见 §5.4 的 5 只新股缺归属）。

### 5.2 `1990-01-01` 精确统计、单记录股票占比与实际截面影响

SQL 口径摘要：

```sql
WITH per_stock AS (
  SELECT stock_code, count(*) AS n_rows,
         count(*) FILTER (WHERE effective_date=DATE '1990-01-01') AS n_1990
  FROM sw_industry_class WHERE source_system='sw' GROUP BY stock_code
)
SELECT count(*) AS total_stocks,
       count(*) FILTER (WHERE n_rows=1) AS only1_stocks,
       count(*) FILTER (WHERE n_rows=1 AND n_1990=1) AS only1_1990_stocks,
       count(*) FILTER (WHERE n_1990>0) AS any_1990_stocks,
       count(*) FILTER (WHERE n_rows>1 AND n_1990=1) AS multi_with_1990_stocks
FROM per_stock;
```

实测结果：

| 指标 | 实测值 | 说明 |
| --- | --- | --- |
| 字典总股票数 | **5,934** 只 | 含北交所及历史退市代码 |
| `effective_date='1990-01-01'` 行数 | **12 行**（占 12,929 行的 **0.0928%**） | 绝不是“大量行被合成 `1990-01-01`”——**12,929 是整表总行数，不是 `1990-01-01` 行数** |
| 涉及股票数 | **12 只** | 代码：`000004, 000517, 000639, 000667, 000760, 000765, 000805, 000827, 600139, 600651, 600840, 600886` |
| 只有 1 条归属记录的股票总数 | **2,020 只**（占 5,934 股的 **34.0411%**） | 这 2,020 只的 `min(effective_date)` 范围为 `1991-01-29`～`2026-10-14` |
| **只有 1 条记录且 `effective_date='1990-01-01'` 的股票数（占比）** | **0 只（0.0000%）** | 12 只 `1990-01-01` 股票**全部有 2～7 条后续/多条变更记录** |
| 有 `1990-01-01` 且记录数 > 1 的股票数 | **12 / 12（100%）** | 例：`000004` 有 7 行（1990→2001→2007→2009→2019→2021-06-11→2021-07-30），`600651` 有 3 行（`1990-01-01:270401` → `2017-06-29:270302` → `2024-07-30:280206`） |

对 2012–2025 回测截面的实际影响（把当日 qfq 有行股票与 `as_of` PIT 归属 inner join 后筛 `effective_date='1990-01-01'`）：
- `2012-12-31`：**仅 1 只股票**命中——`600651`（归属行 `270401`），占当日有归属股票 2,242 只的 **0.045%**；
- `2015-12-31`：**仅 1 只**命中——仍是 `600651:270401`（1 / 2,566）；
- `2018-12-28`：**0 只**（`600651` 已在 `2017-06-29` 变更为 `270302`）。
- 而且即便对这 1 只股票，`270401` 派生的一级码 **`270000`（电子）**、二级前缀 **`2704`** 在 2012/2015 的板块归属仍与其历史主业一致，且 `sw_industry_meta` 中存在对应父码（实测 2012/2015 截面 `missing_l1_meta_rows=0`、`missing_l2_meta_rows=0`）——所以 **`1990-01-01` 日期本身不是 2012–2025 行业中性失效的原因**（它的真实语义是上游 xls 给极早期未再调整过的底档记录填的“起始生效日占位”，下节给出单元格级证据）。真正影响行业 PIT 的是 §5.5 的另外四点。

### 5.3 `effective_date` 与 `1990-01-01` 来源真相（源码 + 单元格 + 逐行集合对拍）

#### 5.3.1 三条直接证据链

1. **代码与解析器来源（`effective_date` = xls `计入日期` 原值，`board_code` = xls `行业代码`）**：
   - 解析器 `src/qstock_cli/_sw_classify.py:18` 固定表头 `EXPECTED_HEADER = ["股票代码", "计入日期", "行业代码", "更新日期"]`；模块 docstring 第 3–6 行写明“**文件含全历史变更（同股票多行不同计入日期）**。股票代码与行业代码统一补零至 6 位字符串；计入日期解析为 `date`，更新日期解析为 `datetime`”。
   - `parse_sw_classification`（`src/qstock_cli/_sw_classify.py:81-90`）第 84–86 行：`effective_date` 取 `values[1]`（即 **`计入日期`** 经 `xlrd.xldate_as_datetime(...).date()`）；第 87 行 `board_code` 取 `values[2]`（`行业代码`）；第 88 行 `updated_at` 取 `values[3]`（`更新日期`）。
   - 全仓检索 `1990-01-01` 于 `src/`：**源码中 0 处 `'1990-01-01'` 字面量或合成逻辑**（只在测试 fixture 的 `start_date` 出现）。因此 **`1990-01-01` 不是本地导入代码合成的日期**。
2. **写链是“整表清空重载当前 xls”，不是本地重跑差异累积**：
   - `import_board_classification`（`src/qstock_cli/tools_init.py:269-292`）docstring 明确“以文件为准清空重载成分字典……（文件含全历史变更，陈旧行不残留），重复执行幂等”；在线刷新 `refresh_sw_dict`（`src/qstock_cli/tools_init.py:319-366`）下载 `SwSResearchAdapter.CLASS_FILE_URL`（`src/qstock_cli/adapters/sw_adapter.py:19-20, 50`，`https://www.swsresearch.com/swindex/pdf/SwClass2021/StockClassifyUse_stock.xls`）到临时文件后调用同一个 `import_board_classification("sw", ...)`。
   - 底层 `replace_board_classification`（`src/qstock_cli/repository.py:1239-1279`）先执行 **`DELETE FROM sw_industry_class WHERE source_system = %s`**（第 1248 行，把 `'sw'` 全表删光），再按 `(stock_code, board_code, effective_date)` 去重（last-wins，1252-1261 行）批量 `INSERT`（1263-1278 行）。**它不会比较新旧文件做增量 diff，也不会保留上一次文件里的历史行或本地合成新行**——表里的每一行都来自某一次导入的那份 xls 文件本身。所以后续那些 `2014-02-21`、`2021-07-30` 等 `effective_date` **全部是官方 xls 里印好的 `计入日期`**，与本地重跑多少次 `sw-dict` 无关。
3. **DB 当前行内容与本地官方 xls fixture 逐行 100% 相同（集合对拍）**：
   - 方法：客户端只读 `SELECT stock_code, board_code, effective_date::text FROM sw_industry_class WHERE source_system='sw'`（12,929 行），与用 `xlrd` 按上述 `_sw_classify` 相同规则解析 `tests/fixtures/StockClassifyUse_stock.xls` 得到的 `(stock_code.zfill(6), board_code.zfill(6), effective_date.isoformat())` 集合比较。
   - 实测：DB 12,929 行、xls 解析 12,929 行，去重后集合各 12,929 个（无完全重复业务键），**`in db not in xls = 0`、`in xls not in db = 0`**（双向差集均为 0）！因此 DB 当前的每一行 `(stock_code, board_code, effective_date)` 都与这份官方分类文件完全一致；表内不同 `board_code` 共 **553** 个、`effective_date` 不同值 **2,092** 个。

#### 5.3.2 那 `1990-01-01` 到底是什么？

用 `xlrd` 直接检查 fixture xls 中 `effective_date == '1990-01-01'` 的 12 行原始单元格：

- 第 2 列（`计入日期`）原始值全部为 **Excel 浮点序列 `32874.0`**，`cell_type = 3`（`XL_CELL_DATE`，Excel 原生日期类型，**不是空单元格 `0`、不是导入失败的默认值**；`32874` 对应日历日 **`1990-01-01`**）。
- 这 12 行的第 4 列（`更新日期`）对应时间范围为 **`2024-09-27 09:14:00` ～ `2024-10-09 12:20:00`**（远晚于 `1990-01-01`）。
- 结论：`1990-01-01` 是**申万官方 xls 在上游给最早一批底档股票预填的底档起始 `计入日期`**（极早期历史起始占位值），不是本地导入时合成的日期；它在全表只有 12 行（0.0928%），且这 12 只股票后续都有真实变更记录（最晚到 2017–2024 年）。对 2012–2025 回测只有 1 只股票（`600651`）在 2017-06-29 前会命中这行，且其一级归属 `270000` 不受影响。

#### 5.3.3 为什么 DB 的 `updated_at` 全是一个时间戳？（揭示 `direct-restore` 丢列与台账缺口）

- SQL 实测：`SELECT count(DISTINCT updated_at), min(updated_at), max(updated_at) FROM sw_industry_class` → 不同 `updated_at` 个数 = **1**，值全部为 **`2026-12-11 16:40:48.858985`**。而 fixture xls 里的 `更新日期` 有 **1,433 个**不同秒级时间戳（日期范围 `2015-10-26` ～ `2026-10-14`）。另外 `collection_log` 中 `section='sw_industry_class'` 的记录数为 **0**。
- 源码根因：
  - DB 现有 `sw_industry_class` 行来自 **2026-12-11 的 #223 `direct-restore`（`reference` 族恢复）**，不是直接执行 `sw-dict` 导入的原始落库：`_SW_CLASS_COLUMNS = ("source_system", "stock_code", "board_code", "effective_date")`（`src/qstock_cli/direct_delivery.py:71`）**刻意不含 `updated_at`**；generic 恢复函数 `_restore_generic` 按这份列清单执行 `INSERT INTO {table} ({columns}) VALUES %s`（`src/qstock_cli/direct_delivery.py:1306-1313`，第 1311 行），`updated_at` 未出现在列名里 → 走 DDL 默认值 **`CURRENT_TIMESTAMP`**（`src/qstock_cli/sql/012_sw_industry.sql:29`），同一事务全部行得到同一个时间戳。`direct-restore` 对 reference 表直接插行且不写 `import_board_classification` 的 `_ingest_ledger_hook`（`src/qstock_cli/tools_init.py:254-266`），故 `collection_log` 无对应 `sw_industry_class` 采集记录。
  - 若改用现行 `sw-dict` 直接导入，`replace_board_classification` 反而会把 xls 的 `更新日期` 写进 `updated_at` 列（`src/qstock_cli/repository.py:1265-1275` 传 `r["updated_at"]`）——使 `updated_at` 列在不同写入路径下时而表示“本地恢复写入时间”、时而表示“上游文件维护时间”（**列语义双重负载**）。而只读查询 `query_board_data` 从不读 `updated_at`（`src/qstock_core/read_model/repository.py:498-520`）。
- 因此：**不能指望库内 `sw_industry_class.updated_at` 告诉你某条行业归属是什么时候进入数据库或被上游更新的。**

#### 5.3.4 澄清文档中“在线文件仅当前版本”的含义

`docs/database-dictionary.md:104` 写“固定文件重放；在线文件仅当前版本”，第 372 行写“在线 URL 只提供当前发布版本，不能恢复过去某次文件版本”。这句话的真实含义（与源码一致）是：
- 上游官网直链永远只提供**当前发布的这一份文件版本**；每次 `sw-dict` 都把它整表替换进 PG，**不保存历史某天的旧 xls 文件快照（file vintage）**。
- 并不是说文件里每只股票只有当前 1 行归属——文件本身**含历史 `计入日期` 变更史**（5,934 股共 12,929 行，3,914 只股票有多条归属记录；只有 2,020 只是单条记录，且单条记录股票的生效日也横跨 `1991-01-29`～`2026-10-14`，绝不是全写成最近导入日）。
- 因此它的 PIT 属性要分两层评价：**业务生效日期轴（`计入日期`）层面**——有真实历史变更序列，非合成导入日；**知识时点/文件版本（as-known-at-T）层面**——没有历史文件快照，若上游事后追溯修订历史归属，本地无法分辨 T 日当时公布的是什么（§5.5 详述）。

### 5.4 `board_code` 代码体系、一/二级派生、meta 数量与当日截面表现

#### 5.4.1 `board_code` 是 6 位三级分类代码，不是 `801xxx` 指数代码

SQL 口径摘要：

```sql
SELECT count(*) AS rows,
       count(*) FILTER (WHERE btrim(board_code) LIKE '801%') AS bc_801,
       count(*) FILTER (WHERE btrim(board_code) LIKE '%00') AS suffix_00,
       min(btrim(board_code)), max(btrim(board_code))
FROM sw_industry_class WHERE source_system='sw';
```

实测：`rows = 12,929`，`bc_801 = 0`，`suffix_00 = 0`（**没有一行是以 `00` 结尾的一级/二级父码**），`min = '110101'`、`max = '770302'`。
- 结论：`sw_industry_class.board_code` **100% 是 6 位申万三级行业分类代码（L3 分类码，如 `110101`、`480301`）**，与 `sw_industry_meta.industry_code` 的三级码同体系（`sw_industry_meta` 中 L1 为 `XX0000`、L2 为 `XXXX00`、L3 非 `00` 尾）。
- **严禁与 `sw_board_valuation.board_code` 或 `market_boards` 的 `board_code`（`801xxx` 指数代码，如 `801010`、`801880`）直接 join**：实测 `sw_board_valuation` 的全部 162 个不同 `board_code` 出现在 `sw_industry_meta.industry_code` 中的数量为 **0**（`sw_val_boards_matching_meta_codes = 0`），`sw_industry_meta` 中 `industry_code LIKE '801%'` 的数量也是 **0**。

#### 5.4.2 一级/二级派生逻辑（源码）与重名/同日冲突检查

产品只读查询 `_SW_CLASS_AS_OF_SQL`（`src/qstock_core/read_model/repository.py:498-520`）与 `src/qstock_core/read_model/board.py:11-48`：
- 归属选取：`WITH pit AS (SELECT DISTINCT ON (stock_code) stock_code, board_code, effective_date FROM sw_industry_class WHERE source_system = 'sw' AND effective_date <= to_date(%s, 'YYYYMMDD') ORDER BY stock_code, effective_date DESC, board_code DESC)`（同股同生效日多码时以 `board_code DESC` 定序）。
- 派生列：`level1_code = substr(board_code, 1, 2) || '0000'`、`level2_code = substr(board_code, 1, 4) || '00'`，再 `LEFT JOIN sw_industry_meta m1/m2` 取 `level1_name`/`level2_name`；`src/qstock_core/read_model/board.py:36-41` 注明“缺码为 null；字典无该股归属时不出行，按归属未确认处理，不伪造”（注意这是**只读查询层**的 LEFT JOIN 语义：`m1`/`m2` 名称为 NULL 但行仍返回；而 `query_board_data` 外层给 `basis='point_in_time'`——§5.5 说明该 `basis` 标签的语义边界）。
- 冲突检查 SQL：`SELECT count(*) FROM (SELECT stock_code, effective_date FROM sw_industry_class WHERE source_system='sw' GROUP BY 1,2 HAVING count(*)>1) t` → **0 组**（主键允许同日多 board_code，但实际数据 **0 冲突**，所以上述 `DISTINCT ON` 排序没有任意裁决的影响）。

#### 5.4.3 `sw_industry_meta` 层级数量（实测）

SQL 口径摘要：`SELECT level, count(*), count(DISTINCT industry_code) FROM sw_industry_meta GROUP BY level ORDER BY level;`（主键即 `industry_code`）。

| `level` | 数量（行业代码数） | 代码格式检查（实测） | 说明 |
| --- | --- | --- | --- |
| 一级（`level=1`） | **38** | 全部为 `XX0000`（非 `XX0000` 数 = 0） | 跨版本合并种子：包含 2021 版的 31 个一级码以及历史版遗留码（如 `210000 采掘`、`440000 金融服务`、`470000 信息服务`、`250000 建筑建材` 等） |
| 二级（`level=2`） | **197** | 全部为 `XXXX00`（非 `XXXX00` 数 = 0） | 跨 2007/2011/2014/2021 多版本合并去重后的二级分类码数（其中名称重复的有 **12 个名称**） |
| 三级（`level=3`） | **561** | L3 子代码（非 `00` 尾） | 文档 `docs/research/2026-10-17-sw-industry-meta-sources.md:31` 记载种子为 561 L3 + 197 L2 + 38 L1 = 796 行，含 2 个人工回推的 2003 版名称（第 33–35 行） |
| **合计** | **796** | `industry_code` 主键无重复 | 种子文件 `src/qstock_cli/data/sw_industry_meta.csv`；加载逻辑 `src/qstock_cli/_sw_classify.py:94-109` |

所以“`sw_industry_meta` 一级/二级数量”的精确答案是：**按表 `level` 列统计是 38 个一级、197 个二级**；而**当前申万发布版（2021 版）一级行业是 31 个**（在 `2021-07-30` 之后沪深 qfq 截面派生出的一级码数量恰为 **31**，与 `sw_board_valuation` 每日 `level=1` 的 **31** 个 `801xxx` 板块对应）。38 ≠ 31 是因为 meta 种子跨版本合并，不是数据错误；但不能把 meta 的 38 个一级当成任一单一时点的行业分类数量去建约束矩阵（详见 §5.5）。

#### 5.4.4 与 qfq 当日有行股票 inner join 后：分组干净、覆盖率 >99.6%

区分两种截面口径（数字差异很大，必须分开看）：
- **口径 I：当日 qfq 有行股票 inner/left join `as_of` 归属**（回测可用的正确做法）；
- **口径 II：直接对全字典跑 `query_board_data` 的 `effective_date <= as_of`**（不与当日行情/上市状态相交）。

下表为**口径 I** 在指定日期（取全市场当日 qfq 有行股票，未先剔 ST/混合，以纯粹检验行业代码体系覆盖）的实测：

| 日期 `as_of` | 当日 qfq 有行股票数 | 有 SW 归属股票数 | 缺归属股票数（占比） | 一级码数（`level1_code`） | 二级码数（`level2_code`） |
| --- | --- | --- | --- | --- | --- |
| `2012-12-31` | 2,245 | 2,242 | 3（0.13%） | **23** | 84 |
| `2015-12-31` | 2,576 | 2,566 | 10（0.39%） | **28** | 102 |
| `2020-12-31` | 3,931 | 3,929 | 2（0.05%） | **28** | 104 |
| `2021-07-29` | 4,220 | 4,218 | 2（0.05%） | **28** | 104 |
| `2021-07-30` | 4,223 | 4,222 | 1（0.02%） | **31** | 131 |
| `2021-08-02` | 4,225 | 4,224 | 1（0.02%） | **31** | 131 |
| `2025-12-31` | 5,158 | 5,158 | 0（0.00%） | **31** | 131 |
| `2026-12-23` | 5,224 | 5,219 | 5（0.10%） | **31** | 131 |

观察：
1. **一、二级代码组数随分类版本干净切换**：
   - 2012 年末一级 **23** 组（申万 2011 版一级数）、二级 84 组；
   - 2015 年末至 `2021-07-29` 一级稳定为 **28** 组（申万 2014 版一级数）、二级 102～104 组；
   - **`2021-07-30` 当天一级精确从 28 切到 31、二级从 104 切到 131**（`2021-07-29` 为 28/104，`2021-07-30` 为 31/131），切换日边界干净，没有跨版本半切换的混乱状态；2021 版下三级码在活跃截面约 333～337 个。
   - 注意：分类码二级组数是 **131**（`2021-07-30` 起），而申万官网 `current` 发布接口的二级**指数**数是 **124**（`src/qstock_cli/adapters/sw_adapter.py:10`、`market_boards` `board_type='industry_l2'` 的 `n_bc=124`），`sw_board_valuation` 估值报表接口的二级行也是 **131**（`level=2` distinct `board_code = 131`）——**分类代码的二级数（131）与发布二级指数数（124）本来就不相等**，不能拿 124 去校验行业分类二级代码数。
2. **归属覆盖率极高**：在 qfq 当日有行股票中，有 `effective_date <= as_of` 归属的比例分别为 `2012-12-31` **99.87%（2,242/2,245）**、`2015-12-31` **99.61%（2,566/2,576）**、`2020-12-31` **99.95%**、`2025-12-31` **100%**、`2026-12-23` **99.90%（5,219/5,224）**。
   - 缺归属股票的根因（抽查实证）：`2015-12-31` 缺归属的 10 只股票中 **7 只是上市首日就在 `2015-12-30`/`2015-12-31` 的 IPO 新股**（`001979`、`002777`、`002787`、`300490`、`300491`、`300494`、`603299`），它们的申万首次计入生效日晚于上市首日几天（新股上市初期窗口）；其余 **3 只是换代码/借壳重组代码**：
     - `001914`（招商积余）在字典中的**第一条** `effective_date` 是 **`2019-12-23`**（全历史仅 2 行）；
     - `302132`（中航成飞）在字典中的**第一条** `effective_date` 是 **`2025-02-17`**（正好是其行情结束大段 `adjustflag=3` 的次日/换码生效日），而行情表把 2012 年起的旧行情挂在了新代码 `302132` 下，导致 2015 年查新代码没有 `<=2015` 的行业行；
     - `601360` 第一条 `effective_date` 是 **`2018-03-01`**（借壳上市时点）。
   - `2026-12-23` 缺归属的 **5 只**全部是 `2026-10-14` 文件截止日之后上市的新股（`688845` 首日 `20261202`、`001381` 首日 `20261103`、`688827` 首日 `20261110`、`301661` 首日 `20261208`、`301639` 首日 `20261223`）。
   - 同时统计 3,114 只 `2012-01-10` 之后有 qfq 首行且在 SW 字典中的沪深股票，其 qfq 首行日期与首条 `effective_date` 的自然日差（`effective_date - first_qfq_date`）：**`lag < 0` 为 2,958 只（94.99%，中位数 -15 天，即多数股票首次计入生效日早于行情首行）**、`lag = 0` 为 **32** 只、`lag > 0` 仅 **124 只（3.98%）**（其中 `lag > 7 天` 56 只、`lag > 30 天` 9 只，最大 `2,236` 天即为上述换代码股票 `302132`）。这解释了新股截面归属覆盖率为何高达 99.6% 以上；但换代码/借壳股的历史早期段在新代码下无归属，是 `query_board_data` 的 `basis='point_in_time'` 不会替你修补的缺口（只能归入显式 `UNKNOWN/缺失` 行业组或剔除披露）。
3. **一、二级行业组的组内股票数分布（供 #404 选行业中性层级）**：对口径 I 中**有归属**的股票按 `level1_code` / `level2_code` 分组统计各组股票数：

| 日期 | 层级 | 最小行业组股票数 | `<5` 股的行业组数 | 仅 `1` 股行业组数 |
| --- | --- | --- | --- | --- |
| `2012-12-31` | 一级 L1 | 24 | 0 | 0 |
| `2012-12-31` | 二级 L2 | 1 | 10 | 1 |
| `2015-12-31` | 一级 L1 | 16 | 0 | 0 |
| `2015-12-31` | 二级 L2 | 2 | 8 | 0 |
| `2020-12-31` | 一级 L1 | 29 | 0 | 0 |
| `2020-12-31` | 二级 L2 | 1 | 8 | 2 |
| `2021-07-29` | 一级 L1 | 34 | 0 | 0 |
| `2021-07-29` | 二级 L2 | 1 | 7 | 2 |
| `2021-07-30` | 一级 L1 | 22 | 0 | 0 |
| `2021-07-30` | 二级 L2 | 1 | 7 | 1 |
| `2021-08-02` | 一级 L1 | 22 | 0 | 0 |
| `2021-08-02` | 二级 L2 | 1 | 7 | 1 |
| `2025-12-31` | 一级 L1 | 15 | 0 | 0 |
| `2025-12-31` | 二级 L2 | 1 | 7 | 1 |
| `2026-12-23` | 一级 L1 | 20 | 0 | 0 |
| `2026-12-23` | 二级 L2 | 2 | 7 | 0 |

- **一级行业**：最少的一级行业组也有 **15～34 只股票**，`<5` 股的行业组数在所有测试日均为 **0**，单股票行业组数也为 **0** → 做行业哑变量中性非常稳健（23～31 个自由度）。
- **二级行业**：最小组只有 **1～2 只股票**，且有 **7～10 个二级行业组少于 5 只股票**（部分日期还有 1～2 个“只有 1 只股票”的行业组）。若用于 AlphaPurify / 报告 Alpha 模型的**截面因子收益回归**（行业因子收益估计），单股票或极小样本行业组会导致行业收益估计高噪声或矩阵近奇异；若用于 LP **行业偏离约束**，小行业组也会使组合偏离自由度受限。建议 #404 默认优先用**一级行业 `level1_code`**（或二级加最小样本数门槛并披露小行业合并规则）。

#### 5.4.5 为什么不 inner join 当日行情的全字典 `as_of` 结果不能直接当行业池

直接按 `_SW_CLASS_AS_OF_SQL` 在全字典（`source_system='sw'`）上跑 `as_of`（口径 II，不与当日行情相交）实测：

| `as_of` | 返回股票数 | 一级前缀数 | 二级码数 | `m1` 名称缺失行数 | `m2` 名称缺失行数 |
| --- | --- | --- | --- | --- | --- |
| `2012-12-31` | 2,549 | 23 | 85 | 0 | 0 |
| `2015-12-31` | 2,895 | 34 | 117 | 0 | 0 |
| `2018-12-28` | 3,682 | 34 | 118 | 0 | 0 |
| `2020-12-31` | 4,292 | 34 | 118 | 0 | 0 |
| `2021-06-30` | 4,554 | 34 | 118 | 0 | 0 |
| `2021-08-02` | 4,648 | 38 | 162 | 0 | 0 |
| `2021-12-31` | 4,862 | 38 | 162 | 0 | 0 |
| `2025-12-31` | 5,805 | 38 | 162 | 0 | 0 |
| `2026-12-23` | 5,934 | 38 | 162 | 0 | 0 |

- 全字典 `as_of` 返回的股票数**随时间严格单调递增**：`2,549 → 2,895 → 3,682 → 4,292 → ... → 5,805 → 5,934`，在 `2026-12-23` 达到**字典全部股票数 5,934 只**（所有股票都有一条 `effective_date <= '2026-12-23'` 的行）。
- 但真实的 A 股上市公司总数不会只增不减（期间有退市）——原因正如源码所示：`sw_industry_class` **只有 `计入日期`，没有调出日期或退市终止日期（exit_date）**（DDL 第 24–31 行、xls 只有 4 列）。一只股票退市后若不再有新行业变更行，`effective_date <= as_of` 仍会把它历史上最后一行归属永远返回。
- 实证后果：在 `as_of = 2026-12-23` 的全字典结果里，除了当日 qfq 有归属的 5,219 只股票外，还混入了 **715 只当日 qfq 无行的股票**（`5,934 - 5,219 = 715`），其中包括 **353 只 `stock_daily_qfq` 全历史 0 行的早已退市沪深股票**（如 `000003` 只有一行 `1991-04-14` 的旧归属，在 2026 年仍被返回）、**355 只 `920` 北交所股票**等；按一级前缀分组出现 **38 个一级码**（多出 `210000 采掘` 4 股、`250000 建筑建材` 5 股、`260000 机械设备` 4 股与 `640000 机械设备` 并存、`310000 交运设备` 2 股、`320000 信息设备` 2 股、`440000 金融服务` 1 股、`470000 信息服务` 7 股这 7 个非 2021 版一级码），二级码也膨胀到 **162 个**（比当期干净的 131 个多出 31 个旧版码）。
- **对回测的直接含义**：
  1. 必须用**当日股票 Universe（当日 qfq 有行且非混合非 pending、非 ST 的股票）去 inner join / left join 当日 `as_of` 行业归属**，这样上述 715 只历史退市/BSE 股自然被过滤，一级组数立刻回到干净的当期 23 / 28 / 31（详见口径 I 表）。
  2. 在 LP 约束矩阵或因子收益回归里，行业分组请用**当日代码集** `level1_code`（哑变量列 = 当日截面实际出现的 `level1_code` 集合），并用代码而非名称做哑变量键。注意跨日当 LP 需要固定列布局（如固定 31 列）时，`2021-07-30` 之前的 L1 码空间是 28 个 2014 版码（含 `210000` 采掘、无 `740000` 煤炭），`2021-07-30` 起是 31 个 2021 版码——若做固定列行业约束/基准行业权重对齐，必须显式设计跨版本代码映射或仅按当期列集合求解并披露切换日，**严禁把 2021 版代码集直接硬套到 2015 年个股归属上而不重映射**（若基准行业权重来自当前成分回填历史则直接违反地图 R2-Q4“严禁当前回填历史”铁律）。


### 5.5 申万行业 PIT 真实性裁决：能支持什么、不能声称什么

综合源码与实测，给 `query_board_data` 所标 `basis: "point_in_time"`（`src/qstock_core/read_model/board.py:32`）下一个精确的技术定义：它实际执行的是**“在单一当前发布文件版本所记录的业务生效轴上，取 `effective_date <= as_of` 的每股最后一次行业计入归属”**。这与以下三种更严格的概念都不同，必须逐一划清：

#### 风险 1：无调出 / 退出轴（不是历史成分池 PIT）——已实测，影响大但 inner join 可解
- 表内只有 `effective_date`（计入日期），没有 `exit_date` / 调出日期（DDL `src/qstock_cli/sql/012_sw_industry.sql:24-31`）。因此全字典 `as_of` 查询在 `2026-12-23` 返回全部 5,934 只历史股票（含早已退市股与 355+ 只北交所股），行业组膨胀到 38 个一级码 / 162 个二级码（见 §5.4.5 表）。
- **解法**：在回测代码里绝不能用 `query_board_data` 的返回行集合本身当作 `as_of` 的成分池；只能把**当日行情可交易股票集合作为基准表**，对每只股票去查它自己的 `effective_date <= as_of` 最新一行归属（单票 `code` 参数查询或本地 SQL 按股票批量关联）。这样 inner join 后股票池与行情池一致，覆盖率达 99.61%～100%。

#### 风险 2：无文件版本快照（file vintage）+ 无知识时点（knowledge time）——不可证明“严格 as-known-at-T 无事后修订”
- **整表替换抹掉旧版本**：每次 `sw-dict` 都 `DELETE` 全部 `'sw'` 行再重插新下载的文件（`src/qstock_cli/repository.py:1248`），只保留一份文件版本。若申万官网事后对某只股票过去的归属做了追溯修正（例如把 2019 年某段调整日期改了，或删改了历史行），重跑 `sw-dict` 后库内只剩修订后的版本，无法还原 T 日当时公布的状态。回滚手册（`docs/sw-boards-cli.md:143-146`）也写明回滚靠“保留旧本地 xls 备份，重导旧文件即恢复”——前提是你事先手工留了旧 xls；现库 `collection_log` 中没有 `sw_industry_class` 导入记录（0 行），无法从台账追溯历次文件内容哈希。
- **`更新日期` 列不能用来过滤知识时点（实测 95.46% 滞后）**：在与 DB 逐行三元组完全一致的本地 fixture xls 中，对 `更新日期 - 计入日期` 的自然日差统计（`n = 12,929`）：

| `更新日期 - 计入日期` 滞后区间 | 行数 | 占比 | 说明 |
| --- | --- | --- | --- |
| `< 0（更新早于计入）` | 4 | 0.03% | 最小滞后 **-1 天**（非干净的单调时间戳） |
| `= 0（同日）` | 583 | 4.51% | — |
| `1 ～ 7 天` | 1,252 | 9.68% | — |
| `8 ～ 30 天` | 479 | 3.70% | — |
| `31 ～ 365 天` | 1,105 | 8.55% | — |
| `**> 365 天**` | 9,506 | 73.52% | 最大滞后达 **12,700 天（约 34.8 年）** |
| **`> 0` 合计** | **12,342** | **95.4598%** | `更新日期 > 计入日期` 是常态而非例外 |

  - 同时把每只股票在 `as_of` 日选中的那条归属行（即 PIT 选中行）拿出来，检查它的 xls `更新日期` 是否晚于 `as_of`：
    - **`as_of = 2012-12-31`**：选中的 **2,549** 只股票归属行中，**`更新日期 > 2012-12-31` 的有 2,549 行（100.00%）**！其中 **2,394 行**的 xls `更新日期` 是 **`2015-10-27`**（xls 建库/批量维护批次时间）。
    - 其他抽样日 `active` 选中行的 xls `更新日期 > as_of` 占比：`2015-12-31` 为 **1,341/2,895（46.32%）**、`2020-12-31` 为 **1,434/4,292（33.41%）**、`2021-12-31` 为 **2,484/4,862（51.09%）**、`2025-12-31` 为 **379/5,805（6.53%）**。
  - 结论：**如果回测用 `xls.更新日期 <= T` 做知识时点过滤，`2012-12-31` 截面会一只股票都不剩（0 只）**。这说明 xls 的 `更新日期` 主要是“该行记录在上游文件里的最近维护/刷表时间”（2015-10-27 大批量为历史数据入库刷写、2024-09-27 大批量刷新底档等），**不能解释为行业归属对外公告发布日**。而 PG 库内 `updated_at` 又已被 `direct-restore` 统一覆盖为 `2026-12-11`，连这个维护时间都没保留下来 → 本地没有任何字段能验证“这条归属在 T 日是否已被公开披露”。这是**严格双时态 PIT 不成立的直接证据**。
  - 工程含义：用 `effective_date <= T` 选出的历史归属，**日期字段本身是官方 `计入日期` 而非导入合成日**，历史轨迹结构真实（不会把 2021 版新行业提前漏进 2015 年截面——实测 2015 年活跃截面就是 28 个 2014 版一级码而非 31 个 2021 版一级码，已经证明 `effective_date` 没有把 2021 新分类倒灌进 2015 截面！）；但“事后修订是否改变了历史归属”无法用单文件证明不存在。这个残余风险对行业哑变量中性通常属于**二阶近似误差**（相比直接把当前 31 行业回填到 2015 年要小得多），可标注为“官方当前发布变更史的 `计入日期` PIT 近似（非文件版本快照 PIT）”。

#### 风险 3：文件时效滞后（内容停在 `2026-10-14`）与边界股票缺归属——局部影响小、可披露处理
- `max(effective_date) = '2026-10-14'`，且与 `2026-10-24` 冒烟时的 xls（`docs/sw-boards-cli.md:169` 同为 12,929 行 / 5,934 股）规模一致：说明自 2026-10-14 后 `sw-dict` 未刷新过新文件，文件内最新 `计入日期` 已比行情最新日 `2026-12-23` **早 70 个自然日**。期间若发生新的行业调整或新股计入，最新截面不会反映（直接后果是 2026-10-14 后上市的 5 只 qfq 新股在 12-23 无行业归属，以及 10-14～12-23 之间的潜在调整缺失）。
- 抽样日 qfq 截面缺归属比例在 **0%～0.39%**（见 §5.4.4 表；2026-12-23 在“非混合非 pending 干净股”中实测为 **5 / 5,157 = 0.097%** 无归属，即 5,157 只干净股中 **5,152 只有归属**）。
- **解法**：因子收益截面回归 / 行业中性约束矩阵对无归属股票设置**显式 `UNKNOWN`（归属缺失）单独哑变量列**（或按规则剔除并在截面覆盖报告中记录每日缺失股票数，默认更推荐设单独 `UNKNOWN` 哑变量以避免悄悄改变组合权重和），**严禁把无归属股票静默并入“综合”或随机行业**。同时对 10-14 后新股缺失归属的原因写入报告披露。

#### 风险 4：名称非 PIT、代码与 `801xxx` 指数体系不互通（对 #404 约束矩阵 / Alpha30 映射至关重要）

1. **meta 名称是“同码取新版名称”，不是历史当时名称**：
   - `src/qstock_cli/_sw_classify.py:97-98` 明确种子“按代码值收录、不区分分类版本（新版名称优先）”；`docs/research/2026-10-17-sw-industry-meta-sources.md:31-32` 说明合并优先级 `2007 → 2011 → 2014 → 2021` 依次覆盖同码名称。
   - 实测后果：在 `2015-12-31` 的沪深 qfq 活跃截面（有归属 2,566 只）中，`level1_code = '220000'` 对应 245 只股票，查出的 `level1_name` 是 **`基础化工`**（2021 版名）；`level1_code = '630000'` 对应 **142 只股票**，查出的 `level1_name` 是 **`电力设备`**（2021 版名）——`level1_code` 分组结构是当年真实的 28 个一级行业分组，但附带的 `name` 已被新版名称覆盖。
   - **重名问题**：`sw_industry_meta` 中 `level=1` 有 **1 个重复名称：`机械设备`**（同时对应 **`260000`** 与 **`640000`** 两个不同 `industry_code`）；`level=2` 有 **12 个重复名称**（SQL 按 `name GROUP BY HAVING count(*)>1` 实测）。如果把 2015 年的名称直接拿来当分组键，`260000` 与 `640000` 一旦同现就会被合并，跨年代拼面板更会把不同时代的行业组按名字错误粘连。
   - **规则**：做行业哑变量、中性化、风格暴露一律**只用 `level1_code`（`XX0000`）或 `level2_code`（`XXXX00`）作为键**，`name` 只作人工展示且标注“新版名称”。
2. **行业分类码（`XXYYZZ`）与申万指数代码（`801xxx`）映射**：
   - 代码层面 0 直接重合（§5.4.1）。如果 #404 只需要**个股行业哑变量**做中性化（不比较行业指数收益），**完全不需要 `801xxx` 映射**，直接用 `level1_code` 即可，不存在映射障碍。
   - 只有在以下两种情况才需要 `801xxx` ↔ 分类码映射：① 想用申万行业指数行情（`market_boards` 中 `board_code` 为 `801xxx` 的 `industry_l1/l2` 行）作为行业收益因子或 Alpha30 行业基准；② 想取行业指数估值（`sw_board_valuation`）。
   - 若临时按名称把 `sw_board_valuation` 的 31 个一级行业名（`801xxx`）映射到 `sw_industry_meta` 的 L1 `industry_code`：实测 **30 / 31 个名称在 meta L1 中唯一匹配，唯 1 个重名失败——`801890 机械设备` 同时命中 `260000` 与 `640000`（`meta_l1_same_name_cnt = 2`）**；其余 30 个可唯一映射如下（实测对照表，仅作当前版映射参考，历史版切换日仍需单独规则）：

| `801xxx` 指数代码 | 板块名 | meta L1 唯一匹配结果（`industry_code`） |
| --- | --- | --- |
| `801010` | 农林牧渔 | `110000` |
| `801030` | 基础化工 | `220000` |
| `801040` | 钢铁 | `230000` |
| `801050` | 有色金属 | `240000` |
| `801080` | 电子 | `270000` |
| `801110` | 家用电器 | `330000` |
| `801120` | 食品饮料 | `340000` |
| `801130` | 纺织服饰 | `350000` |
| `801140` | 轻工制造 | `360000` |
| `801150` | 医药生物 | `370000` |
| `801160` | 公用事业 | `410000` |
| `801170` | 交通运输 | `420000` |
| `801180` | 房地产 | `430000` |
| `801200` | 商贸零售 | `450000` |
| `801210` | 社会服务 | `460000` |
| `801230` | 综合 | `510000` |
| `801710` | 建筑材料 | `610000` |
| `801720` | 建筑装饰 | `620000` |
| `801730` | 电力设备 | `630000` |
| `801740` | 国防军工 | `650000` |
| `801750` | 计算机 | `710000` |
| `801760` | 传媒 | `720000` |
| `801770` | 通信 | `730000` |
| `801780` | 银行 | `480000` |
| `801790` | 非银金融 | `490000` |
| `801880` | 汽车 | `280000` |
| `801890` | 机械设备 | **重名冲突**（同时命中 `260000,640000`，当前版应取 `640000`） |
| `801950` | 煤炭 | `740000` |
| `801960` | 石油石化 | `750000` |
| `801970` | 环保 | `760000` |
| `801980` | 美容护理 | `770000` |

   - 因此即便当前版本映射也不能无脑 `JOIN ON name`，必须写死当前版 31 个显式映射表（`801890` → `640000`）并对历史版本另行处理。另外二级名称有 12 个重名，二级 `801xxx` 到分类二级码更不能靠名称自动 join。
   - `sw_board_valuation` 只有 4 天数据（见 §6.3），本身也无法承担历史行业中性基准。

#### 风险 5（实操高危）：MCP `query_board_data` 的 50KB 截断会砍掉全市场 95.47% 的股票

- 源码链路：`query_board_data(table='sw_industry_class', ...)` → `_sw_industry_class_query`（`src/qstock_core/read_model/board.py:20-47`）→ 第 25 行调用 `truncate_rows_to_bytes(rows)`；`src/qstock_core/utils/bytes.py:11` 规定 `MAX_JSON_BYTES = 50 * 1024`（50 KiB），第 13–32 行用二分查找保留序列化后不超过 50 KiB 的**最大前缀**，并置 `truncated=True`（注释第 20 行甚至写着“万行级结果”，默认就预期大结果会被截断）。
- 截断依据的行排序是 `_SW_CLASS_AS_OF_SQL` 末尾的 **`ORDER BY p.stock_code`**（`src/qstock_core/read_model/repository.py:519`），即从 `000001` 开始按代码升序排列，**截掉的恰好是排在后面的股票**（深市 `002/300`、全部沪市 `60`、科创板 `68` 几乎全部丢失！）。
- 精确复现验证（**纯 SQL 只读 + 在客户端按 `src/qstock_core/utils/bytes.py:23-32` 的同一算法、`ensure_ascii=False` 计算 JSON 字节数**，未调用 MCP、未写库）：
  - 取 `as_of='20261223'` 的真实 `_SW_CLASS_AS_OF_SQL` 返回字典（列名与顺序与 `select_sw_industry_class_as_of` 完全一致：`stock_code, board_code, effective_date, level1_code, level1_name, level2_code, level2_name`），共 **5,934 行**，完整 JSON 序列化大小 = **1,128,285 字节（约 1.076 MiB）**；
  - 50 KiB 预算截断后只保留前 **269 行**，占全量 **4.53%**，最后一个保留的股票代码是 **`000682`**，`truncated = True`。
- **结论**：任何 agent 或研究脚本若直接调用 MCP `query_board_data(table="sw_industry_class", trade_date=...)`（不传 `code` 过滤）来构建全市场行业中性矩阵，会**只拿到代码最小的前 269 只股票（全是 000xxx 段）而丢掉其余 5,665 只股票（95.47%）**，导致行业中性截面严重失真。本票构建行业矩阵必须**直接本地只读 SQL 拉取全量映射（仅 12,929 行 / 5,934 只截面映射，体积极小）**，或按显式代码分块查询并校验无 `truncated`。

---

## 6. 必查项 5：基准与指数数据

### 6.1 `index_daily` 结构、覆盖与交易日缺口

DDL：`src/qstock_cli/sql/010_index_daily.sql:1-26`：
- 独立建表原因（第 1-2 行注释）：`000001` 既是上证指数又是平安银行（`stock_daily_qfq` 中 `000001` 是平安银行个股），指数不进个股表。
- 列：`index_code text`、`trade_date text`（`yyyymmdd`），`open/high/low/close real`（**float4 单精度**，第 10-13 行），`volume bigint`（股），`amount double precision`（万元），`change_percent real` 等（第 14-19 行），`source text`（第 20 行）；**无 `preclose` 列、无 `adj` 列**；唯一约束 `UNIQUE (index_code, trade_date)`（第 23 行），索引 `idx_index_daily_code (index_code)`、`idx_index_daily_date (trade_date)`（第 25-26 行）。

SQL 口径摘要：

```sql
SELECT index_code, count(*) AS rows, count(DISTINCT trade_date) AS days,
       min(trade_date), max(trade_date),
       count(*) FILTER (WHERE open IS NULL) AS open_null, count(*) FILTER (WHERE close IS NULL) AS close_null,
       count(*) FILTER (WHERE high IS NULL) AS high_null, count(*) FILTER (WHERE low IS NULL) AS low_null,
       count(*) FILTER (WHERE volume IS NULL) AS vol_null, count(*) FILTER (WHERE amount IS NULL) AS amt_null,
       count(*) FILTER (WHERE change_percent IS NULL) AS chg_null
FROM index_daily WHERE index_code IN ('000001','000300','000905','000852')
GROUP BY index_code ORDER BY index_code;

-- 交易日缺口对照（000001 为上证指数交易日轴）
WITH c0 AS (SELECT trade_date FROM index_daily WHERE index_code='000001' AND trade_date BETWEEN '20120101' AND '20261223'),
     cx AS (SELECT trade_date FROM index_daily WHERE index_code='000905' AND trade_date BETWEEN '20120101' AND '20261223')
SELECT (SELECT count(*) FROM c0) AS n_axis,
       (SELECT count(*) FROM cx) AS n_index,
       (SELECT count(*) FROM c0 WHERE trade_date NOT IN (SELECT trade_date FROM cx)) AS missing_vs_axis,
       (SELECT count(*) FROM cx WHERE trade_date NOT IN (SELECT trade_date FROM c0)) AS extra_vs_axis;
```

核心四指数实测：

| 指数代码（说明） | 行数 / 交易日数 | 首日 `min(trade_date)` | 末日 `max(trade_date)` | OHLC NULL | `volume` / `amount` NULL | `change_percent` NULL 行数 | 行级 `source` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `000001`（上证指数（交易日轴）） | 8,781 / 8,781 | `19901219` | `20261223` | 0（O/H/L/C 全 0） | 0 / 0 | 1 | `tencent`（100%） |
| `000300`（沪深300） | 5,337 / 5,337 | `20050104` | `20261223` | 0（O/H/L/C 全 0） | 0 / 0 | 1 | `tencent`（100%） |
| `000852`（中证1000） | 5,337 / 5,337 | `20050104` | `20261223` | 0（O/H/L/C 全 0） | 0 / 0 | 1 | `tencent`（100%） |
| `000905`（中证500（默认基准）） | 5,337 / 5,337 | `20050104` | `20261223` | 0（O/H/L/C 全 0） | 0 / 0 | 1 | `tencent`（100%） |

- 四个指数的 `days` 都严格等于 `rows`（无任何重复日期，唯一约束保证）；`open/high/low/close/volume/amount` NULL 全部为 **0**（2012-01-01 以来也单独核实 `ohlc_null_since_2012 = 0`）。
- `source` 在四个指数上 **100% 为 `'tencent'`**（每个指数 `n_sources = 1`，无 `baostock` / `fuyao` 混排；`created_at` 无逐源对照字段——以 `source` 列为准）。涨跌与振幅字段为本地计算口径（`docs/database-dictionary.md:177,179`）。
- 唯一 `change_percent IS NULL` 的日期是各指数**首日**：`000001` 在 `19901219`，其余三个在 `20050104`（首日无前收，属正常首日 NULL）。
- `20261223` 实测点位样例：`000300` 开 3948.95 / 收 **3929.45**（`change_percent` `-0.68494%`）、`000905` 收 **6376.70**（`-1.67274%`）、`000852` 收 **5994.34**（`-2.25562%`）、`000001` 收 **3578.63**（`-0.67803%`）；`amount` 万元量级（如 `000300` 36,602,343.95 万元 = 3,660 亿元）。

交易日缺口对照 `000001`（上证指数）交易日轴：
- 回测主窗口 **`20120101`–`20261223`**：轴 `000001` 有 **3,636** 个交易日；`000300`、`000905`、`000852` **各 3,636 行**，相对轴的**缺失交易日数 = 0、多余日期数 = 0**（三个指数逐一核对 `miss = 0, extra = 0`）。
- 拉长到全共同重叠区间 **`20050104`–`20261223`**：`000001` 在该区间的行数也是 **5,337**，与 `000300` 的 5,337 完全相等（区间日期集合完全一致）。因此中证500（`000905`）在整个回测窗口内**没有交易日缺口**，无需插值或补抓指数（基准日收益面板可直接按 `index_daily` `000905` 日期与个股面板交易日轴对齐）。

库内 `index_daily` 全部 9 个指数代码覆盖一览：

| `index_code` | 行数 | 首日 | 末日 |
| --- | --- | --- | --- |
| `000001` | 8,781 | `19901219` | `20261223` |
| `000016` | 5,580 | `20040102` | `20261223` |
| `000300` | 5,337 | `20050104` | `20261223` |
| `000680` | 1,692 | `20191231` | `20261223` |
| `000688` | 1,691 | `20200102` | `20261223` |
| `000852` | 5,337 | `20050104` | `20261223` |
| `000905` | 5,337 | `20050104` | `20261223` |
| `399001` | 8,745 | `19910403` | `20261223` |
| `399006` | 4,022 | `20100601` | `20261223` |

注意两点基准口径边界：
1. 本表存的是**指数发布点位（价格指数）**，不是含现金分红再投资的全收益指数：库内没有 `H00905` / 中证500 全收益等代码。地图基线锁定的默认基准是“中证500（`000905`）”，用 `000905` 点位算基准净值对应**中证500 价格指数收益**（长期不含股息再投资，相对全收益指数会有股息率差——具体年化差异数值本地无全收益列可对拍，标为待验证/口径披露项）。#404 / #405 在 Spec 中应写明“基准为 `index_daily` 的 `000905` 价格指数点位收益”，不要声称是全收益基准。
2. `open/high/low/close` 列类型是 `real`（float4，约 7 位十进制有效数字）：在 6,000 点量级绝对量化步长约 `0.0005` 点，对单日收益率的影响在 `1e-7` 量级（实测 `change_percent` 与 `LAG(close)` 最大误差仅 `1.1e-5` 个百分点），用于基准净值计算完全够用；计算时用 `float64` 累乘净值，不要把 `float4` 精度差误当数据缺失。

### 6.2 无 `preclose` 列时如何取前收（实测验证）

三种方法实测对比（区间 `trade_date >= '20120101'`，每指数 3,636 行，3,635 行有前一交易日）：

SQL 口径摘要：

```sql
WITH w AS (
  SELECT index_code, trade_date, close::float8 AS c, change_amount::float8 AS ca, change_percent AS chg,
         lag(close::float8) OVER (PARTITION BY index_code ORDER BY trade_date) AS prev_c
  FROM index_daily WHERE index_code IN ('000001','000300','000905','000852') AND trade_date >= '20120101'
)
SELECT index_code, count(*) AS n, count(*) FILTER (WHERE prev_c IS NOT NULL) AS with_prev,
       max(abs(chg - (c/prev_c-1)*100)) FILTER (WHERE prev_c IS NOT NULL) AS max_chg_vs_lagc_pp,
       count(*) FILTER (WHERE prev_c IS NOT NULL AND abs(chg-(c/prev_c-1)*100) <= 0.00011) AS chg_matches_prev,
       max(abs((c - ca) - prev_c)) FILTER (WHERE prev_c IS NOT NULL AND ca IS NOT NULL) AS max_abs_c_minus_ca_err
FROM w GROUP BY index_code ORDER BY index_code;
```

| `index_code` | 行数 `n` | 有前收行数 | `abs(chg - (close/LAG(close)-1)*100)` 最大值（pp） | `change_amount` 在有前值处 NULL 数 | `max(abs((close-change_amount)-LAG(close)))`（点） |
| --- | --- | --- | --- | --- | --- |
| `000001` | 3,636 | 3,635 | `1.074e-05` | 0 | `0.000469` |
| `000300` | 3,636 | 3,635 | `1.097e-05` | 0 | `0.000469` |
| `000852` | 3,636 | 3,635 | `1.060e-05` | 0 | `0.000938` |
| `000905` | 3,636 | 3,635 | `1.099e-05` | 0 | `0.000931` |

- ✅ **首选：`LAG(close) OVER (PARTITION BY index_code ORDER BY trade_date)` 作为前收 `pre_close`**（与个股回测共用交易日轴对齐后取前一日 `close` 等价，因为指数 2012 以来交易日缺口为 0）。`change_percent` 与 `(close/LAG(close)-1)*100` 在所有有前收行上的最大绝对差仅 **`1.06e-5`～`1.10e-5` 个百分点**（符合 `change_percent` 以未舍入点位计算后存 float4 的舍入精度），证明指数 `change_percent` 的基准就是**前一交易日收盘点位 `LAG(close)`**。
- 备选 `close - change_amount`：`change_amount` 非空率 100%（有前值处 0 NULL），但 `abs(close - change_amount - LAG(close))` 最大达 **`0.00047`～`0.00094` 点**（float4 尾差），比 `LAG(close)` 略粗；可作为交叉校验（容差设 `0.001` 点），不必当主路径。
- ❌ 不要到 `stock_daily_qfq` 里找 `stock_code='000001'` 当指数（那是平安银行），也不要给指数套用个股的除权 `preclose` 概念（指数点位编制本身用除数修正调整成分变动，对使用者而言相邻发布点位之比就是指数点位收益，`index_daily` 无 `adj` 列，DDL 第 2 行注释明确）。

### 6.3 `sw_industry_meta` 与 `sw_board_valuation` 覆盖及对基准/行业约束的含义

- `sw_industry_meta`（DDL `src/qstock_cli/sql/012_sw_industry.sql:17-21`）：实测 `level=1` **38** 个、`level=2` **197** 个、`level=3` **561** 个，共 **796** 行（跨版本合并种子，非单版 31/124；详见 §5.4.3）。它是**行业名称参考种子，无日期轴、无指数成分权重**。
- `sw_board_valuation`（DDL `src/qstock_cli/sql/018_sw_board_valuation.sql:10-25`）：
  - 代码与粒度：`board_code` 是 **`801xxx` 申万指数代码**（DDL 第 12 行，范围 `801010`–`801995`），`level` 只许 `1` 或 `2`（第 14 行），`float_cap` 为**板块流通市值（万元）**（第 19 行），`turnover_rate` / `dividend_yield` 为百分数（第 16、20 行），唯一键 `(trade_date, board_code)`（第 22 行）。
  - **T+1 发布时滞（前视风险）**：DDL 第 4 行与第 11 行注释明确“报表为 T+1 修订口径”“`trade_date`（报表发布日 = 交易日，T+1 可得）”，`src/qstock_cli/adapters/sw_adapter.py:17-18` 与 `src/qstock_cli/adapters/sw_adapter.py:209-225` 一致。也就是说 `trade_date = T` 的估值行在 **T+1 早晨**才可得——**若用 `sw_board_valuation` 在 T 日收盘生成信号/调仓，会把 T+1 才发布的数据提前用一天**（即使只有 4 天，写契约时也必须规定：T 日收盘决策只能用 `trade_date <= 上一交易日` 的估值行，或明确 T+1 开盘/收盘成交才用 T 日数据）。

实测 SQL 口径摘要：

```sql
SELECT count(*) AS rows, min(trade_date) AS min_d, max(trade_date) AS max_d,
       count(DISTINCT board_code) AS boards, count(DISTINCT trade_date) AS days,
       count(*) FILTER (WHERE level=1) AS l1_rows, count(DISTINCT board_code) FILTER (WHERE level=1) AS l1_boards,
       count(*) FILTER (WHERE level=2) AS l2_rows, count(DISTINCT board_code) FILTER (WHERE level=2) AS l2_boards,
       count(*) FILTER (WHERE close_index IS NULL) AS close_null, count(*) FILTER (WHERE pe_ratio IS NULL) AS pe_null,
       count(*) FILTER (WHERE pb_ratio IS NULL) AS pb_null, count(*) FILTER (WHERE float_cap IS NULL) AS cap_null
FROM sw_board_valuation;

SELECT trade_date, count(*) AS rows, count(*) FILTER (WHERE pe_ratio IS NULL) AS pe_null,
       count(*) FILTER (WHERE dividend_yield IS NULL) AS dy_null, count(*) FILTER (WHERE turnover_rate IS NULL) AS tr_null
FROM sw_board_valuation GROUP BY trade_date ORDER BY trade_date;
```

| 指标 | 实测值 |
| --- | --- |
| 总行数 / 交易日数 | **648 行 / 仅 4 个交易日报表日** |
| 具体覆盖日期（不连续） | **`20261217`、`20261218`、`20261222`、`20261223`**（缺 `20261221`，更早日期一行没有；最早 `20261217`，最新 `20261223`） |
| 每日行数与层级 | 每天 **162 行 = 31 个一级（`level=1`）+ 131 个二级（`level=2`）**；`board_code` 全表 distinct 162 个（31 个一级代码 + 131 个二级代码，min `801010`、max `801995`） |
| 字段完整度 | `close_index` NULL **0**、`turnover_rate` NULL **0**、`pb_ratio` NULL **0**、`float_cap` NULL 或 ≤0 **0**；`pe_ratio` 每天 **1** 行 NULL（合计 **4** 行）、`dividend_yield` 每天 **1** 行 NULL（合计 **4** 行） |
| 采集台账 | `collection_log` 中 `section='sw_board_valuation'` 共 **6** 条，`trade_date` 范围 `20261217`–`20261223` |

**对基准与风险模型的含义**：
- ❌ `sw_board_valuation` **不能用于 2012–2026-12 历史回测**（只有 4 个不连续交易日，对 3,636 个回测交易日的覆盖率约 **0.11%**），历史行业 PE/PB/股息率/板块换手率序列在本地不存在。
- ❌ `sw_board_valuation.float_cap` **不是基准权重向量**：它是行业板块整体流通市值，既不是个股流通市值，也不是指数自由流通分级靠档权重；代码又是 `801xxx`，不能与个股行业归属分类码直接 join（§5.4.1）。
- ❌ 库内 **41 张 `public` 基表中没有任何指数成分或指数权重表**（逐表名核对无 `index_weight` / `index_constituent` 类表），`index_daily` 也只存指数自身行情，因此**中证500（000905）、沪深300（000300）的历史 PIT 成分名单与权重向量在本地 PG 均不可得**：
  - ✅ **可直接做**：以 `index_daily` `000905` 的收盘价点位计算每日基准收益、基准净值、超额收益曲线与跟踪差收益序列（主基准功能完全可用）。
  - ⚠️ **需显式代理或外部源才能做**：若 #404 的 LP 组合约束需要“组合相对中证500 的行业/风格主动权重偏离”（即约束 `|w_ind - w_bench_ind|` 或跟踪误差协方差 `Σ` 中的基准权重 `w_bench`），本地没有 PIT 指数成分权重。可行选项（交由 #404 拍板，不在本票代决）：① 外部受控源获取历史中证500 成分权重（地图基线 Q4 允许公开资料核查与外部源调研，需验证 PIT 与获取预算）；② 用显式声明的代理（例如全市场可投池自由流通市值加权作行业基准代理，或固定等权行业基准——但必须标为**代理基准权重**而非中证500 真实行业权重，且个股流通市值历史在本地也缺失：`market_snapshot` 仅 4 天，股本变动与 `float_cap` 历史不可得！）。**严禁拿当前成分股或当前 `float_cap` 回填历史（地图 R2-Q4 已明令禁止）**。
- 交叉提醒 #401（CNE5 风格暴露）：本地同样没有个股历史 PE/PB/股息率日线表（`market_snapshot` 仅 4 个快照日有 `pe_ratio/pb_ratio/float_cap`，22,331 行）。若 CNE5 风格含 BP（价值）或股息率因子，历史 PIT 个股估值与分红输入也属缺口，本票只确认其不在上述日线/行业估值表中覆盖历史（财务三大表 `income_statement` 等虽有约 19–20 万行，但市值分母历史仍缺）。具体归属 #401 票定夺。

#### 附：`market_boards` 中申万 `801xxx` 行业指数行情本地覆盖（供 #404 Alpha30 FF / 行业收益参考）

虽然第 5 项硬要求聚焦 `index_daily` / `sw_industry_meta` / `sw_board_valuation`，核查时顺带只读统计了 `market_boards` 里 `board_code LIKE '801%'` 的行情覆盖，供 #404 若需要申万行业指数收益序列时参考：

SQL 口径摘要：`SELECT board_type, source, count(*), count(DISTINCT trade_date), count(DISTINCT board_code), count(DISTINCT board_name), min(trade_date), max(trade_date) FROM market_boards WHERE board_code LIKE '801%' GROUP BY board_type, source ORDER BY count(*) DESC;`

| `board_type` | `source` | 行数 | 覆盖交易日数 | distinct `board_code` / `board_name` | 首日 | 末日 |
| --- | --- | --- | --- | --- | --- | --- |
| `industry_l2` | `swsresearch` | 426,166 | 6,531 | 124 / 124 | `19991230` | `20261223` |
| `industry_l1` | `swsresearch` | 145,049 | 6,522 | 31 / 31 | `19991230` | `20261223` |
| `industry_l2` | NULL（current 快照） | 248 | 2 | 124 / 124 | `20261218` | `20261221` |
| `industry_l1` | NULL（current 快照） | 62 | 2 | 31 / 31 | `20261218` | `20261221` |

注意源码与字典记载的边界（`src/qstock_cli/sql/004_market_boards.sql` / `docs/database-dictionary.md:271-280`）：
- 物理唯一键是 `(trade_date, board_type, board_name)`（**不是 `board_code`**）；`source='swsresearch'` 的 `industry_l1` 有 31 个板块、`industry_l2` 有 **124** 个板块（与 `sw_industry_class` 分类码二级组数 131 不同）。
- `source IS NULL` 的行是 current 实时快照末次落库（仅 `20261218`、`20261221` 两天 31/124 个板块），其 `change_percent` 为本地计算；`source='swsresearch'` 行为 `trend` 历史回补（`change_percent` 为官网 `markup`），字典提醒 current/trend 口径存在差异、混拼或换源覆盖需注意。且官网 `trend` 当前上游深度已收缩至 2014-02-21 并存在偶发缺日（`src/qstock_cli/adapters/sw_adapter.py:11-16`），库内 1999-12-30 起的长历史行依赖历史 #223 冻结/回补工件——若用 `market_boards` 申万行业指数日线做 Alpha30 FF 行业收益因子，需 #404 显式固定 `board_type` 与 `source` 过滤并核对缺失交易日与发布时间（trend T+1 才发布）。

---

## 7. 跨类别因子回测可用性矩阵与窗前 staging 建议（供 #400 / #404 / #408 汇总）

### 7.1 五类输入在因子回测中的处置矩阵

| 输入 / 用途 | 首版可执行口径（本地库内） | 可用性等级 | 必须披露的近似 / 前视 / PIT 风险 |
| --- | --- | --- | --- |
| 股票 OHLC / `preclose` / 收益类因子（清洁股） | 从 `stock_daily_qfq` 读取，**按股票剔除 58 只混合隔离股**（或严格隔离 `20120101`–`20261201` 提交窗并丢弃 928 尾行），**按股票剔除当前/历史有 `adjustment_status IS NOT NULL` 的 pending 股**（当前 9 只，列表随日期动态计算 `DISTINCT stock_code`），保留 `adjustflag=2` 行 | ✅ **可用（非 PIT 锚 qfq）** | 历史价格随未来除权重锚可变（非 PIT 锚快照）；比值/收益因子不受重锚缩放影响；不能称作严格历史时点价格快照 |
| 含绝对价格差 `DELTA(CLOSE,n)` / `CLOSE-DELAY(CLOSE,n)` 的因子 | 逐式对照 #395/#402 确认公式形态；若原式确有未归一绝对价格差，优先拍板是否按规范算子定义归一/比值化，或单列“非 PIT 敏感因子组” | ⚠️ **近似（须拍板 + 披露）**，直接 `RANK` 未归一 `DELTA` 则 ❌ 有前视 | 实测逐股后视缩放因子 `K_i` 不同（`K_min=0.2323`），小样本截面 `DELTA_20` 排名反转 2.405%（6,487 对中 156 对）；典型反转票例 `000001` vs `603336`（2018-12-28） |
| `VWAP`（与价格同尺度参与计算的因子） | `m_t = 1` 的最新尾部段直接 `vwap_qfq = amount*10000/volume`；其余历史段若补齐本地 `close_raw` 或 `fore` 因子 staging，按 `vwap_qfq = (amount*10000/volume) * (close_qfq/close_raw)` 精确折算 | ⚠️ **分阶段**：`m=1` 尾部段 ✅ 精确；主体历史仅靠 PG **❌ 缺 `m_t` 输入**（需补 staging 或标近似/暂缓） | 朴素 raw VWAP 与 qfq 混算在 2015 样本中位尺度误差 **67.55%**、最大 **345.69%**，绝对禁止；`preclose` 也乘同一 `m_t`，不能用来从单表反推 `raw_close` |
| `volume` / `amount` / `turnover_rate` | 直接使用原列：`volume`（股）、`amount`（万元）、`turnover_rate`（百分数 %，不除 100） | ✅ **可用（原始口径）** | `tradestatus=0` 行 `turnover_rate` 99.97% 为 NULL（106 行例外非 NULL，含 2 行异常量额），VWAP/均额计算先按 `tradestatus=1` 或 `volume>0 AND amount IS NOT NULL` 过滤 |
| 停牌 / 缺行 / 不可成交（`tradable_sim` 基础） | `tradestatus = 0` 判停牌（权威列）；`tradestatus=1` 判可交易日（再叠加涨跌停约束）；个股面板对齐交易日历 `index_daily` `000001`（或三基准共有轴），端点外无行区分未上市/退市 | ✅ **停牌识别可用**；⚠️ **涨跌停判定须分段规则** | 不要用 `volume IS NULL` 或 `turnover_rate IS NULL` 单独判停牌（漏 106 行且 2021 前形态不同）；停牌占位行 `OHLC=preclose`、`volume` 为 0 或 NULL；退市后无行不可当停牌无限期持有最后价假装可卖 |
| 涨停 / 跌停幅度阈值（可成交规则） | 按板块 × 日期分段：主板非 ST 10%；创业板 `<20200824` 10%、`>=20200824`（含 ST）20%；科创板 `68`（含 ST）20%；**主板 ST `<=20260703` 为 5%、`>=20260706` 为 10%**；新股前 N 日无涨跌幅窗口另处理 | ⚠️ **比例近似可行 / 精确涨停价需 raw `preclose`** | 0.01 元涨停价四舍五入使涨停 `change_percent` 落在 `[9.9,10.1]` 主峰但低价股外溢至约 `[9.5,10.3]`；用 `round_half_up(raw_preclose*(1+p), 2)` 与 raw `close` 比对最准（`m=1` 段 `preclose_q` 即 raw `preclose`）；`2026-07-06` 后主板 ST 按 5% 判会严重误判涨跌停 |
| 非 ST Universe：`20120104`–`20261201` | `stock_daily_qfq.is_st = 0`（同时按默认 Universe 规则过滤代码前缀与 58 混合/动态 pending） | ✅ **库内逐日 PIT 可用**（上游 `isST` 口径内） | `is_st` 为真历史逐日标志（745 次 0→1、674 次 1→0 迁移；与归档逐日 `isST` 46,668/46,668 一致） |
| 非 ST Universe：`20261202`–`20261223`（以及后续未修复日期） | **逐股 LOCF**：每行取同股 `trade_date <= T` 的最近一次非空 `is_st`（不跨未来日期取值）；在 manifest 中标记 `is_st_is_locf=True` 及源 `is_st` 日期 | ⚠️ **近似可用（约 0.06%–0.12% 股票误差量级）** | 12-01 后真实摘帽/戴帽未及时反映（12-23 与 12-12 快照名对比有 `300366`（12-02 摘帽）、`000698`（12-04 后摘帽）LOCF 多算 ST，`000877`/`603778` LOCF 漏算新 ST，`300663` 源名冲突）；不能用 `is_st=0` 直接过滤（12-23 只剩 1 股），不能用 `stock_list.stock_name` 回填历史 |
| 历史股票池 Universe（全 A 覆盖） | `stock_daily_qfq` 内当日的沪深 `0/3/6` 股票 | ⚠️ **当前存活池近似**（截面探索可用；❌ 不能称无幸存者偏差全历史回测） | 353 只沪深历史退市代码整表 0 行；2012/2015 年末按申万参照缺失约 **12.0% / 11.3%** 曾计入股票；2015 年有行的 2,363 只股票 100% 活到 2026-12。回测收益/IR/Holdout 结论必须显式披露幸存者偏差 |
| 行业中性（个股行业哑变量） | 本地只读 SQL 直读 `sw_industry_class`：每只股票取 `effective_date <= T` 最新一行 `board_code`（`source_system='sw'`），派生 **`level1_code = left(board_code,2)||'0000'`** 作为分组键；对当日无归属股票设 **`UNKNOWN`** 单独列 | ⚠️ **可用作“业务生效轴 PIT 近似”**（非严格双时态文件快照 PIT） | 必须 inner/left join **当日行情 Universe** 而非全字典（否则混入退市股 38 一级组）；**按 `level1_code` 而非 `name` 分组**；不直接调一次 MCP `query_board_data`（50KB 只回 269 只）；文件版本停在 `2026-10-14`（近期新股/调整滞后）；单文件无历史 vintage，无法证伪事后修订 |
| 二级行业中性（若 #404 选二级） | 同上取 `level2_code = left(board_code,4)||'00'`，设最小行业样本数合并规则（或加 `UNKNOWN/小组合并`） | ⚠️ 可用但需小样本规则 | 测试日有 7～10 个二级组 `<5` 股、部分日期有 1 股组，做截面行业因子收益回归易噪声/近奇异；一级组最少 15 股更稳 |
| 业绩基准净值/收益（中证500 `000905`） | `index_daily` 中 `index_code='000905'`，按交易日 `LAG(close)` 取前收（或 `close_t/close_0` 净值比），`change_percent` 作交叉校验 | ✅ **直接可用（价格指数收益）** | `000905` 为价格指数点位（非全收益含股息指数）；列类型 `real` 精度足够但用 `float64` 累乘 |
| 基准权重向量 / 相对基准行业权重约束 / 跟踪误差 `Σ` | 本地 PG **无** PIT 指数成分与权重表 | ❌ **库内不可得**（须外部源或显式代理拍板） | 严禁用当前成分、当前行业或 `sw_board_valuation.float_cap` 回填历史；若用行业哑变量做主动行业偏离约束，基准行业权重须来自真实 PIT 权重或声明的代理 |
| 行业指数收益（Alpha30 FF 行业因子收益，若 #404 采用） | 可选 `market_boards` `board_type='industry_l1'`（31 板块，`source='swsresearch'`）固定来源序列 | ⚠️ 可用但须口径对拍与 T+1 对齐 | 唯一键 `(trade_date, board_type, board_name)` 不含 `board_code`；current 与 trend 口径差异、`801xxx` 与分类码映射、`trend` T+1 发布时滞（T 日收盘信号只能用 `<=T-1` 行） |

### 7.2 窗前 staging（预窗口输入快照）建议——为什么必须做、怎么做

#400 题面包含“窗前 staging 策略”。本票实测揭示了在**生产活库 `qstock_prod` 上直接跑研究回测**的三类不稳定因素：
1. **活库每日重锚改变历史价格**：生产 `morning`/`close` 每天追加 `raw_identity` 并在除息事件时重算 `< ex_date` 历史价格（本库在核查前 20 天内已对 19 股做过本地重锚，并刷新了 103 股的 `qfq_anchor_date`）。如果研究引擎在不同天分别从 PG 读取同一历史日期，读到的历史 `close` 会因为后来发生的分红事件而不同（600519 实测 11-19 收盘差 1.69%）→ **因子研究不可复现、因子值库哈希漂移**。
2. **pending 名单每天变化**：本次核查时 pending 是 9 只（全在 12-23），12-21 还是 0 只。若每次回测现查 pending，研究窗口内的股票池会随运维补偿进度悄然变化。
3. **`raw_identity` 带来 `is_st` NULL 累积**：不修复写链则每天 `is_st` NULL 行继续增加，近期非 ST 近似规则的处理范围会不断扩大。

**建议的窗前 staging 契约（本地 Parquet 工件 + manifest，零额外上游、符合地图 R2-Q2/R2-Q5 工件化方向）**：
- **一次性抽取窗口**：以研究窗口 `[start, end]` 向前扩足最大回看窗（如最大因子窗口 `n_max` 与窗前 staging 要求，具体 `n_max` 由 #402 公式边界定；若采用标准 250 日或更长窗口，staging 起点早于 `start` 足够交易日数）到终点 `end`（或带安全余量但冻结）从 `qstock_prod` 只读事务一次性读出下列原始字段，落成**不可变 Parquet 文件**：
  - 主表列：`stock_code, trade_date, open, high, low, close, preclose, volume, amount, turnover_rate, tradestatus, change_percent, is_st, adjustflag, value_origin, qfq_anchor_date, adjustment_status, source`。
  - 辅助维度快照（同样冻结进 staging）：① 当日 `stock_qfq_event`（仅用于溯源，不用于反推历史因子）；② 从 `qfq_backfill_commit` 与 `stock_daily_qfq` 计算的**混合隔离股票清单与窗口清单**；③ 窗口内所有出现过的 `adjustment_status IS NOT NULL` **(stock_code, trade_date, adjustment_status)** 记录；④ `sw_industry_class` 全量 `('sw', stock_code, board_code, effective_date)` 与 `sw_industry_meta`；⑤ `index_daily` 的 `000001/000300/000905/000852`（按窗口）；⑥ 若采用 LOCF 非 ST 近似，在 staging 内**预先算好** `(stock_code, trade_date, is_st_used, is_st_source_date, is_st_is_locf)` 并物化，后续研究直接读物化列而不再各自实现 LOCF。
- **manifest 元数据（绑定哈希，不可变）**：记录 `extracted_at`（Asia/Shanghai）、源库 `db_identity`（库名，不记敏感串）、窗口、`input_content_sha256`（各 Parquet 文件内容哈希 + 行数 + 业务键去重计数）、`max_trade_date`、`min/max(qfq_anchor_date)` 分布、混合 58 股清单哈希、pending 股票及事件日清单、`is_st` NULL 行数与 LOCF 规则版本、`sw` 字典三元组 SHA-256 与 `max(effective_date)='2026-10-14'`、代码/提取器版本。因子值 Parquet manifest 记录该输入哈希，实现 ADR 0021 §10“派生工件绑定输入哈希、代码/规则版本”（`docs/adr/0021-raw-qfq-event-reanchor.md:115`）与地图“预测一致性与组合实现一致性”。
- **可复现更新规则**：只有显式发起“新 staging 版本”时才重新从 PG 抽取，生成新的 `staging_version` / `input_hash`，**绝不原地覆盖旧 staging 文件**。
- **可复现性与 PIT 真实性的区分（关键）**：一次性把全窗口（含 Holdout 段）冻结成一个 staging 文件、计算时按 `trade_date <= T` 过滤，能保证研究多次运行读到完全相同的输入文件（避免活库日间重锚导致不可复现）。但必须清楚：**若抽取发生在 Holdout 结束之后，冻结的是 Holdout 期末的复权锚**，对比值/收益率因子无害，对价格水平或绝对差因子仍包含 Holdout 期内分红重锚的影响。因此“冻结 staging”解决的是**可复现性**，不等于消除了**非 PIT 锚偏差**；后者必须靠 §3.2 的口径规避（优先比值因子或补时点复权因子）与显式披露解决，不能宣传成“冻结 staging 即 PIT”。首版地图基线 R2-Q3 已拍板“读库内 `stock_daily_qfq` 并披露非 PIT 锚”，本报告给出的是与该基线一致且不夸大 PIT 的 staging 形态。


---

## 8. 待验证项清单（本票未验证、不以推测冒充实测结论）

以下各项在本轮**严格只读 PG + 零上游请求 + 零写库**的边界内无法闭环验证，明确标记为 **待验证**，供 #400 / #404 / 后续地图外任务接续：

| # | 待验证项 | 目前已证实 vs 尚未证实的边界 | 建议验证方式（均需授权，不在本票执行） |
| --- | --- | --- | --- |
| **V1** | **本地已有备份 / dump / 归档工件中是否藏有可离线恢复的全市场历史 raw 价格（或 `fore` 因子）资源** | 已证实：`qstock_prod` 业务表 `stock_daily_raw` 只有 `20261207` 起 67,908 行、legacy raw/因子表 0 行，`stock_daily_qfq` 单表不可恢复 `m_t`。未验证：主工作区 `files/` 下历史 `.dump`（如 `files/qfq-acceptance-227-20120101_20261201/*.dump`）、全量备份目录或旧模型归档文件中是否包含 `adjustflag=3` / raw 日线历史。**若存在，VWAP 同尺度折算与精确涨停价判定可能实现“零新增上游请求”纯本地恢复！** | 只读用 `pg_restore --list`（仅查看目录元数据，不恢复入库）或离线解析 dump 中的 COPY 段到临时文件（临时文件写临时目录，绝不连生产写库），核查是否存在 `stock_daily` / raw 全市场窗口及行数日期范围。优先做，成本最低、可能直接解锁 VWAP 因子 |
| **V2** | **9 只 `reanchor_pending` 股票（`20261223`）未清除的具体失败原因与补偿条件** | 已证实：9 行全在 `20261223`、`qfq_anchor_date='20261201'`，对应 12-24 10:15 批次 `partial_error failures=9`；混合 58 股走 `expected_quarantined` 不占这 9 个 failures。未证实：9 股各自是候选对账 `mismatch` 触发 refresh 失败、因子查询失败、上游事件数据问题还是连接超时（汇总 detail 未存逐票异常文本）。 | 只读检查主工作区/生产运行目录中 2026-12-24 上午 `morning` / `qfq-catchup` 的落盘报告 JSON（若有 `failures[].result`）；代码与恢复处置属地图外运维票，走固定 `qfq-refresh` 与备份纪律，严禁徒手改库 |
| **V3** | **`2026-07-06` 主板 ST 5%→10% 的交易所官方公告文号、精确适用类别与例外窗口** | 已用价格数据强证实：沪深主板 `is_st=1` 股票 `abs(change_percent)>5.5` 在 `20260703` 沪 0/68、深 0/79，`20260706` 突增到 18/68、18/79，5% 峰归零，后续 0 只持续 5% 收盘带。未核对官方政策原文（本轮禁网络请求）；对个别特殊状态（恢复上市、退市整理期等）的涨停比例例外未逐类区分。 | 地图内或 #408 前置小 research（公开网页只读核查，不涉及证券行情接口配额），核沪深交易所风险警示股票交易规则修订公告，确认生效日 2026-07-06 及特殊窗口条款 |
| **V4** | **近期 LOCF 非 ST 的真实误差率与上游 baostock `isST` 的时点语义（盘前/盘后、停牌日取值规则）** | 已证实：LOCF 覆盖 100% NULL 行，与 `zt_pool` 非空 `is_st` 214/214 一致，与 12-12 快照名在 12-23 差 5 只（其中 4 只指向真实戴帽/摘帽切换、`300663` 为跨源名称冲突）；估计误差约 3–6 只/截面。未证实：12-02～12-23 全市场逐日真实 `isST` 真值；`isST` 在公告摘帽/戴帽当日盘前还是盘后切换（如 `300366` 12-01 停牌 `is_st=1`、12-02 名称已无 ST）。 | 地图外、经用户确认 baostock 实例租约与额度后，用固定 CLI 对 `20261202` 起窗口重采 `isST`（或在测试库采集验证）与 LOCF 全量对拍；同时查风险警示变更公告的生效日规则 |
| **V5** | **申万 xls `计入日期` 的公开时点关系、历史追溯修订幅度与 131/124 二级代码对应** | 已证实：94.99% 股票首个 `effective_date` 早于 qfq 首行（中位 -15 天），2015 截面呈 28 个 2014 版一级码（未倒灌 2021 分类），`effective_date` 是官方 `计入日期` 原值；无文件版本 vintage，`更新日期` 非公告时间。未证实：① 新股 `计入日期` 早于上市首行是否代表归属在上市前已公开公告（若是则无信息前置；若是事后回填则新股上市初期使用有轻微前视）；② 申万历史文件是否曾事后修改旧 `计入日期`/归属行（幅度多大）；③ 分类二级 131 码与发布二级指数 124 码（及 `sw_board_valuation` 131 个二级行）之间哪些子集对应。 | ① 用官方历史分类公告/月度调整公告小样本对照 `计入日期` 与实际发布日；② 若有历史日期留存的旧 xls 备份/公开归档，与当前 xls 对拍 `计入日期` 修订率（纯本地 diff）；③ 对照 `market_boards` `board_code`（124 个）与 `sw_industry_meta` L2 代码名建立显式映射表 |
| **V6** | **PIT 历史全 A Universe（含已退市股）缺失对因子 IC / 组合回测指标的扭曲幅度** | 已证实：353 只沪深历史代码在 qfq 0 行，2012/2015 申万参照缺失比例约 12.0%/11.3%，2015 样本股票 100% 存活到 2026-12。未证实：这些缺失退市股票在各因子上的真实历史收益分布及其对 191 因子 IC/IR 的方向与量级影响（直觉上生存者偏差使多头收益高估，但幅度未测不量化）。 | 地图外获取含退市股票的历史清单与日线（见建议票 G6）后，在开发/复现窗做“当前存活池 vs 含退市全 A 池”对照重算 |
| **V7** | **中证500 价格指数 vs 全收益指数差异，以及外部 PIT 指数成分权重源的可得性与历史深度** | 已证实：本地 `index_daily` 只有 `000905` 点位（tencent 源），无全收益代码、无 PIT 成分权重表；`sw_board_valuation` 仅 4 天。未证实：外部免费公开源（如中证指数官网历史样本名单/权重文件、指数公司公开公告）能回溯多少历史权重、发布频率与 PIT 发布时间。 | 按地图基线 Q4 做公开资料与小样本只读核查（不付费、不注册新账号），实测权重历史深度与 PIT 生效日；若只有账号/付费源可得，毕业 HITL 交用户决定 |

---

## 9. 建议毕业新票（供协调会话 / 用户拍板；本轮遵守纪律未自行创建 issue、未修改 #394 地图正文）

以下按“地图内决策输入 vs 地图外实施 / HITL”区分。**地图内协调会话维护 `Decisions so far` 与毕业 fog 时可直接摘用**：

| 编号 | 建议标题（工作标题） | 建议类型 / 归属 | 优先级与阻塞建议 | 核心内容与验收证据 |
| --- | --- | --- | --- | --- |
| **G1** | **决策：因子输入底座首版落地契约（VWAP 折算输入来源、非 PIT 敏感因子处置、近期 `is_st` LOCF 与幸存者偏差披露模板）** | `grilling`（`wayfinder:grilling`），承接 #400 或直接作为 #400 的细化输入 | **最高优先级**，阻塞 #400 关闭与 191 因子 staging 实施票拆分；输入即本报告与 #395/#402 勘误 | 基于本票实测拍板：① VWAP 是“先做本地备份离线提取 `raw` 探查（V1）再决定零上游恢复”，还是首版仅 `m=1` 段精确、主体标近似/暂缓；② 含未归一 `DELTA`/价格差因子的非 PIT 锚处理；③ `>=20261202` 非 ST 采用 LOCF（标近似）还是外部补齐；④ 幸存者偏差披露模板是否作为所有单因子研究报告强制页脚；⑤ 窗前 Parquet staging 契约（§7.2）。产出：冻结口径写入 #400 resolution 与主 Spec 蓝本输入契约 |
| **G2** | **研究（纯本地只读）：历史备份/归档 dump 中全市场 raw 日线可用性盘点与离线提取验证** | `research`（`wayfinder:research` · AFK，零上游请求） | **高优先级、低成本**，建议先于 G1 的 VWAP 终裁执行（纯本地离线只读、无上游配额消耗） | 对本地 `files/**/*.dump`、备份 manifest、归档目录做 `pg_restore --list` 与离线只读流式解析（输出临时文件写 scratch，不建 PG 库或只读分析临时文件），核查是否含全市场 `20120101`–`20261204` 的 raw OHLC/preclose/volume/amount；若有，直接产出可用于 VWAP 折算 `close_raw` 与精确涨停价 `raw_preclose` 的覆盖矩阵（股票数、日期、哈希） |
| **G3** | **代码修复（地图外实施候选）：日常 qfq 增量丢失 `is_st` 与 `stock_list` 名称冻结缺陷修复及历史可还原回补工件** | 仓库独立 bug `fix` issue（走仓库两级/一级分支与数据库变更纪律，**不放入本地图内实施**） | **高优先级**（防止生产 `is_st` NULL 每天继续扩大；因子库若未来在活库增量研究必需）。可与本地图并行在地图外开 issue | 证据：`src/qstock_cli/repository.py:208,216` 硬编码 `is_st=NULL`（`stock_daily_raw` 无 `is_st` 列 `src/qstock_cli/sql/019_stock_daily_raw.sql:5-23`），`reanchor_daily_qfq` 不改 `is_st` 致 218 行 `local_reanchor` 亦 NULL；12-20 提交 `9c6d6e0` 引入 `stock_name` `COALESCE` 不覆盖后，日常 `stock-list` 将永远停留在 12-12 名称。修复方向（交实施票评估）：① raw 全市场采集保留上游 `isST`（DDL 加列迁移 + 写路径 + 数据字典 + 可还原回补脚本），或 qfq 追加时显式获取当日权威 `isST`；② 区分“展示临时前缀（XD/N）规范化”与“真实简称变更”，允许真实名称更新并保留审计。验收：`qstock_test` 增量测试覆盖 `is_st` 不被追加置 NULL、旧库回补可重复可回滚；生产执行前按 AGENTS.md 备份与预检 |
| **G4** | **代码/决策补丁：成交与可交易性模块的分段涨跌停阈值契约（主板 ST `2026-07-06` 5%→10%、创业板 `2020-08-24` 20%）** | 可直接并入 #400 / #408 验收条件（或独立 `wayfinder:grilling` 子项），无需重复开大票 | **高优先级**，阻塞 #408 `tradable_sim` 不可成交规则终裁 | 把 §4.7 的分段表写成 Spec 契约与测试向量（`20260703` vs `20260706` 主板 ST；`20200823` vs `20200824` 创业板；科创板 ST 20%）。注：已检索现役 `src/` Python 代码，**未发现硬编码 ST 5% 自算涨停价逻辑**（`1.05` 等无匹配；强势股/涨停池直接消费 `zt_pool`），所以本项是**防下游新建回测引擎误写旧规则**，不是现有产品代码紧急故障；旧文档 `docs/research/2026-10-25-migration-parity-report.md:172` 的“ST 5%”字样在 Spec 中同步纠偏说明 |
| **G5** | **决策 + 工程辅助：申万行业批量读取适配器与显式 `801xxx` ↔ 分类码映射（绕开 MCP 50KB 截断）** | 决策细节并入 #404；实现属地图外代码任务（本地因子研究引擎内部 SQL 读取即可在地图外先行） | **中高优先级**，阻塞 #404 行业约束矩阵实现 | 契约要点：① 因子引擎本地读 SQL（不经 MCP `query_board_data` 50KB 截断），按当日 Universe 关联每股 `effective_date <= T` 最新归属；② 按 `level1_code` 建哑变量（不用 `name`），`UNKNOWN` 单独列并披露缺失率；③ 显式写死当前 31 个一级 `801xxx`→`XX0000` 映射（`801890→640000`）及跨 2021-07-30 代码空间切换处理；④ 地图外 `sw-dict` 刷新前先备份旧 xls（含文件哈希），消除 `2026-10-14` 文件滞后 |
| **G6** | **条件触发：历史 PIT Universe（含退市股）、中证500 PIT 成分权重与个股历史估值/流通股本的外部源核查与补采方案（含预算/租约）** | 先 `research`（公开源核查，零付费零注册），若需上游大回补再毕业 HITL `wayfinder:task` / 地图外实施 | **条件触发**：若 #400 / #404 / #401 判定“当前存活池近似”“无 PIT 基准权重”“缺历史估值”不可接受，则启动 | 目标三项硬缺口：① 2012 年以来含退市股票的逐日 Universe 与日线（消除 §2.5 约 11–12% 幸存者缺失）；② 中证500 PIT 成分与权重向量（§6.3 基准行业/风格偏离约束）；③ 个股历史流通股本/自由流通市值与估值（供 #401 CNE5 Size/Value 与市值加权代理）。涉及 baostock 必须遵守 ADR 0019 显式租约、串行节流与日预算纪律；涉及账号/付费源转 HITL 交用户开通，不付费承诺 |

---

## 10. 交付范围差异、验证与复核信息

### 10.1 实际交付与原范围差异
- **已完成**：#397 正文 5 大类必查项全部逐项实测并给出 SQL 口径摘要、数字表、DDL/源码行号引用、回测含义与待验证清单；覆盖了建图会话提示的全部重点（`is_st` 精确分界与源码根因、`turnover_rate` 与停牌关系、VWAP 与 `preclose` 尺度、`raw_close` 可恢复性、`1990-01-01` 真相、`stock_qfq_event` 与 `stock_list` 当前性、板块规则直方图、`index_daily` 缺口、`sw_industry_meta` 层级）。
- **超出粗查线索的增量发现（均已用一手数据复核）**：
  1. `is_st` 精确分界是 **`20261202`**（非 12-07）；12-02～12-04 的 `raw_identity` 系 12-08 晚间源库补窗产生并经 #223 `direct-restore` 保留 `created_at` 恢复进现库（不含 `stock_daily_raw`）；`is_st` NULL 共 83,072 行（含 218 行 `local_reanchor`）。
  2. **`1990-01-01` 只有 12 行 / 12 股**，单记录股中 0 只；它来自官方 xls 的 `计入日期` 原单元格（Excel 序列 `32874.0`），本地写链是整表 DELETE+重插、不做 diff 累积；DB 当前行与仓库 fixture xls 逐行 100% 一致；`updated_at` 全为恢复事务时间。真正影响行业 PIT 的是**无调出轴、无文件 vintage、`更新日期` 非知识时点（95.46% 滞后）、meta 名称新版覆盖、`801xxx` 不互通与 MCP 50KB 截断（只回前 269 行）**。
  3. **新发现主板 ST 涨跌幅 `2026-07-06` 由 5% 切为 10%**（沪深同步），并解释近期 `zt_pool` 里 ST 股 ±10% 涨跌的原因；创业板/科创板 ST 实测允许 20%。
  4. **新量化幸存者偏差**：353 只沪深历史代码在 qfq 整表 0 行，2015 截面股票 100% 活到 2026-12（2012/2015 按申万参照缺失约 12.0%/11.3% 曾计入股）。
  5. **`stock_list.stock_name` 既不是当前名也不是初始名**，而是 **2026-12-12** 在 `9c6d6e0`（12-20 引入 `COALESCE` 保旧名）之前的代码下刷新冻结的名称快照。
  6. **非 PIT `DELTA` 截面反转实测**（18 股 × 69 个月末截面，`156/6,487` 对反转）与**全表内部交易日缺行仅 3 股各 1 天（同为 `20120910`）**。
- **未做的事（严格遵守非目标）**：未写任何数据库表、未做 DDL、未运行 pytest、未调用 baostock/akshare/fuyao/mx 任何网络接口、未 import `ensure_schema` 或写函数、未编辑 #394 body、未开 PR、未 push `main`、未改主工作区文件（仅只读引用了主工作区下已存在的本地历史归档文件）。

### 10.2 验证命令与只读检查方式
- Python 解释器：`/Users/noasasme/Documents/workspace/project_q_stock/q_stock_skills/.venv/bin/python`
- 只读守卫：所有连接显式带 `options="-c default_transaction_read_only=on -c statement_timeout=25000"`，建连后断言 `current_setting('transaction_read_only') = 'on'`；客户端 SQL 关键字白名单/黑名单守门，执行后 `rollback()`。
- 本地解析校验工具：`xlrd`（读本地 `.xls` fixture）、`gzip` + `json`（读本地 `.json.gz` 归档）、`hashlib.sha256`（文件指纹）。
- 数据一致性断言（全部在生成脚本中以 `assert` 通过）：
  - `stock_daily_qfq` 总行数在首尾复核均为 **13,152,637**，按年 × `value_origin` 分组行数之和 == 13,152,637；`is_st` 的 `0 + 1 + NULL` 行数 == 13,152,637。
  - `stock_qfq_event` 81 行（81 股，`ef!=1` 79 行、`ef=1` 2 行），`ex_date` 范围 `20261207`–`20261222`。
  - `qfq_anchor_date IS NULL` 行数 62,800 == 58 只混合股总行数 62,800；非空锚按股票互斥求和为 **5,169 只、13,089,837 行**；每股非空 distinct 锚个数恰为 1。
  - 混合提交窗口 `['20120101','20261201']` 内行数 61,872 + 窗后 928 = 62,800。
  - `stock_daily_qfq` 二位代码前缀 `00 (1,494) + 30 (1,413) + 60 (1,700) + 68 (620) = 5,227` 只股票。
- **未运行测试套件**：按本票纪律明确禁止 `pytest`（会清空共享 `qstock_test`）；本票也不改任何产品代码，仅新增研究 Markdown 与结果 JSON，无代码测试可跑（报告校验使用文档结构/占位符残留/JSON 可解析检查）。

### 10.3 工件与本地只读来源清单
- 主报告（本文件）：`docs/research/2026-12-24-local-pg-factor-base-audit.md`
- 汇总 JSON：`files/research-397/audit-metrics.json`（紧凑机器可读版，含全部关键实测表格、SQL 结果摘要与工件哈希）
- 引用的本地归档（仅只读，未修改、未复制进 git 提交）：
  - `tests/fixtures/StockClassifyUse_stock.xls`（worktree 仓库内 fixture，SHA-256 见 §0.2）
  - `/Users/noasasme/Documents/workspace/project_q_stock/q_stock_skills/.scratch/qfq_sample_208/run/raw/`（20 股 60 个 `.json.gz`，2026-11-20 归档；报告 `docs/research/2026-11-20-qfq-event-reanchor-sample-208.md`）
  - `/Users/noasasme/Documents/workspace/project_q_stock/q_stock_skills/files/direct-delivery-223_20120101_20261204/families/qfq/data/stock_list.jsonl.gz`（#223 冻结 `stock_list` 工件，SHA-256 见 §0.2）
- 注意：本地 scratch 路径（`.scratch/qfq_sample_208/...` 与 `$PI_SCRATCH_DIR/tmp-397/`）不保证永久保留；本报告正文与 `files/research-397/audit-metrics.json` 已把复核结论所需的数字完整落盘到 git 分支，外部结论不依赖 scratch 存续。
