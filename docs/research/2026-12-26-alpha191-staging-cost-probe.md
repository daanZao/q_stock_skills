# Alpha191 真实面板实测（#413）前置：地图外 staging 受控小探针与降本测算

- **日期**：2026-12-26（探针实测窗口 `20:55–21:14` Asia/Shanghai；后续离线核对与本地 PG 预读在同日晚间完成）。
- **对应 Issue**：[#413 研究：冻结版 Alpha191 在本地真实面板上的覆盖率、NaN 与 RANK/FILTER/SELF 敏感性实测](https://github.com/daanZao/q_stock_skills/issues/413)（父地图 [#394](https://github.com/daanZao/q_stock_skills/issues/394)）。
- **报告性质（重要）**：本报告是用户拍板「先做受控小探针降本验证，再决定放量」后的**前置 staging 探针阶段报告**，**不是** #413 票面要求的最终 `docs/research/<日期>-alpha191-real-panel-sensitivity.md`，**不构成 #413 四组必测项的正式实测交付，也不作为关闭 #413 的依据**。本轮 #413 保持 **OPEN**（已认领）。
- **冻结公式输入**：`formula_version = gtja191_v1`、`op_semantics_version = ops_v1`、`formula_set_hash = sha256:9c7ff72b8d09c61914092e32750ae2f732138dbcc35fbf0cd5519a8b9eae9682`；#402 冻结 JSON 副本 `files/research-413/alpha191_errata_decision.json`，SHA256 = `sha256:224ab6745702a149cd6285c896d821d32877994127b2852e979a62117ea44830`（与 [#402 Resolution](https://github.com/daanZao/q_stock_skills/issues/402#issuecomment-8055234524) 记录一致）。
- **机器可读汇总**：[`files/research-413/probe_summary.json`](../../files/research-413/probe_summary.json)；原始探针回执与离线交叉核对聚合件在 `files/research-413/probe_evidence/`（每个文件的 SHA256 登记在 `probe_summary.json.evidence_files_sha256`）。大体积原始响应 CSV、Parquet 分片和外部 xlsx 存于会话 scratch 外部目录，**不写入 git**。

---

## 1. 纪律、Holdout 红线与预算台账（全部实测核对）

### 1.1 隔离与只读纪律

- **独立分支与环境**：从 `origin/main`（`2a17ae8ccf2ffb8fdffb6b8137bb498b303569d1`）切出 `research/413-alpha191-real-panel`，在独立 `git worktree` 中工作，主工作区未跟踪文件原样未动。Parquet/numpy/scipy/pyarrow 安装在会话 scratch 独立 venv（`venv-413`），其中 `baostock` 显式固定为主 `.venv` 同款 **`0.9.3`**（避免 0.9.4 分页行为差异），主仓库 `.venv` 未安装/卸载任何包。
- **PG 零写入**：全程仅对 `qstock_prod` 以 `default_transaction_read_only=on` + `statement_timeout` 做只读 `SELECT`（交易日历 `index_daily`、非 Holdout 日期子集 `stock_daily_qfq` 的 `is_st/volume/amount` 交叉核对）；未执行任何 DDL、未写任何业务表、未写 `collection_log`/`conclusions`、未运行会清表的 pytest。
- **Holdout 红线（`trade_date >= 2022-01-04` 严格零触碰）**：
  - 所有行情/因子/指标请求窗口上界 `< 20220104`（`selection` 止 `2021-12-31`）；`index_daily` 验证 `trade_date` 落在 `['20101222','20211231']` 且 `>= '20220104'` 的查询计数为 **0**。
  - `StagingStore.put_csv_shard` / `put_parquet_shard` 在写盘前逐行检查日期列，发现 `>= 20220104` 直接抛 `HoldoutViolation` 且不留文件（离线测试验证）。
  - CH-3 官方 xlsx 是含 2022 后日期的整包公开文件：下载后用代码按行切分，`>= 2022-01-04` 的行在**任何统计或 CSV 落盘之前丢弃**（仅记录丢弃行数 1,167；统计只用 `2000-01-04`–`2021-12-31` 的 5,332 行）。原始 xlsx 仅存 scratch，不入 git。公开退市名单/股票 `outDate` 仅作为「股票在市元数据区间」核对，不读取或使用任何 2022 起的行情、因子或指标值。

### 1.2 上游请求与预算台账（精确计数，单轮样本）

| 上游 / 通道 | 实际请求或协议动作 | 授权上限 | 条件与成败 | 边界披露 |
|---|---:|---:|---|---|
| baostock（`BaostockApi` 单例 + `BaostockLease`，v0.9.3） | **2 次租约，合计 29 个协议动作**（第 1 租约 **7** 次：`login/query/page/logout` 共 7，预算文件累计 `12→19`；第 2 租约 **22** 次，累计 `19→41`） | **≤200 协议动作**（用户拍板探针预算） | 第 1 租约在 `query_stock_basic`（9,088 行、5 页、44.78s）成功后因本地汇总脚本对 list 行误调 `.get()` 触发 `AttributeError` 提前收尾，租约正常释放；第 2 租约通过 `StagingStore` 哈希校验**复用已落盘 `stock_basic` 分片（0 次重抓）**并完成全部剩余探针。两次 `finally` 均 `BaostockApi.reset_instance()`（logout）后 `lease.release(force=False)`，结束后 `lock_present=false, leased=false`。 | 两次租约均串行单会话，节流 `uniform_v1` 50–888ms（seed=0 默认），单请求 60s 超时；第 2 次以 `--budget-baseline-total 12` 将两次合计纳入同一 ≤200 硬门禁。当天日预算快照总计 12（#415 先前探针）→ 41，远低于 45,000 警告线。 |
| Tushare Pro HTTP API（stdlib `urllib` 直调，不装 SDK） | **13 次 HTTP POST**（探针脚本计划内 12 次 + 补充核对 `adj_factor(ts_code='600069.SH')` 1 次），**全部 `code=0`** | **≤25 次**（探针脚本硬编码上限 25） | 串行单实例，相邻请求启动间隔目标 ≥0.5s，实测最小启动间隔 **0.5001s**；全程耗时 12.06s（12 次批次）。token 仅从仓库根 `.env`（已被 `.gitignore` 忽略）读取，所有落盘 JSON 均通过 token 子串扫描断言无泄漏。 | 0 次权限/积分/限流错误；长期 TPS/日稳定性仍标**待验证**，不外推。 |
| 中债国债收益率公开端点（`yield.chinabond.com.cn`，akshare `bond_china_yield` 同源 URL/参数） | 初次 **2 次 GET** + 允许范围内 **1 次重试 GET**（共尝试 3 次） | #404 规则：单段 `<1 年`、串行间隔 ≥2s、每段失败最多重试 1 次 | 第 1 段 `2010-01-01`–`2010-12-30` **HTTP 200 成功**，耗时 **52.503s**；第 2 段 `2012-06-01`–`2013-05-31` 初次在 **45s 读超时**失败；随后第 2 段唯一 1 次重试（timeout=90s）在外层 shell 200s 总预算耗尽时被中止，未生成响应文件。 | 中止后已核实无残留进程，且未再追加中债请求。慢响应与超时是实测事实（单轮样本）。 |
| 鸣石公开 `CH3_factors_daily_202610.xlsx` | **2 次下载尝试**（1 失败 + 1 成功） | 公开免认证文件下载 | 第 1 次 pyenv Python `urllib` 报 `SSL: CERTIFICATE_VERIFY_FAILED`（本机 Python 证书链路径问题，未关闭证书校验）；第 2 次改用系统 `curl` **HTTP 200 成功**，170,596 字节。 | 文件 SHA256 见 §4 第 5 点与 `probe_summary.json`；不二次分发原始文件入 git。 |
| Tushare 官方接口文档 HTML（`doc_id=27`、`doc_id=28`） | **2 次公开 GET** | 文档阅读，不计 API 配额 | 均 HTTP 200，核对 `daily` 停牌期间不提供数据、字段单位（`vol` 手、`amount` 千元、`pre_close` 除权昨收）与 `adj_factor` 2000 积分起权限。 | — |

---

## 2. 探针样本设计（全部非 Holdout）

- **baostock `query_daily_history_k_AStock(date)`（`BaostockApi.fetch_astock_daily`）6 个交易日**（经 PG `index_daily` `000905` 核实均为交易日）：
  `20101222`（#400 窗前 staging 首日）、`20150608`（牛市高成交普通日）、`20150707`（股灾千股停牌压力日）、`20170614`（含已知除权样本股 600036）、`20190107`（#450 Tushare 退市股 `000018` 核验日）、`20211231`（`selection` 窗末日）。
- **`query_daily_adjust_factor(date)` 3 日**：`20170614`、`20180712`（600036 已知除权日）与 `20190107`（普通周一）。
- **逐股 raw14（`adjustflag='3'`，14 字段）与 `query_adjust_factor` 退市样本 3 只**（均已验证在 PG `stock_daily_qfq` 中 **0 行**）：
  `sz.000018`（神城A退，最后交易日 2020-01-06）、`sh.600069`（退市银鸽，最后交易日 2020-08-27）、`sz.000024`（招商地产，换股吸收合并最后交易日 2015-12-29）。
- **`query_stock_basic()` 无参全量**：1 次逻辑调用（5 页共 9,088 行，含股票/指数/转债/基金全部证券）。
- **Tushare 13 项**：`stock_basic(list_status='D')`；`daily` 于 `20150707` 与 `20190107`；`adj_factor` 于 `20190107` 及 `600036.SH` 除权窄窗；`balancesheet` 7 组（`000001` 宽窗默认 / `limit=1000` / `limit=100,offset=100` 三组、`600519` `period='20091231'`、`report_type='1'` 宽窗、`000018` 退市股窗）；`daily_basic` 于 `20101222`；另补 `adj_factor('600069.SH', 20101201–20200827)` 1 次。
- **本地零上游核对**：PG `index_daily`（`000905`）、PG `stock_daily_qfq`（仅 `trade_date` 等于 5 个非 Holdout 探针日的列 `is_st/volume/amount`）、#411 已发布官方退市 A 股 341 只元数据（commit `18e3a6c` 附件 JSON）。

---

## 3. 核心事实结论：原 B2「全量逐股补 raw」可大幅降本，但瓶颈在 baostock 按日接口时延

### 3.1 按日 `query_daily_history_k_AStock` 一次拿全 raw + `isST` + `preclose` + 停牌行 + 退市股

实测返回固定 **18 个字段**：`date, code, open, high, low, close, preclose, volume, amount, adjustflag, turn, tradestatus, pctChg, peTTM, pbMRQ, psTTM, pcfNcfTTM, isST`。6 天全部 `adjustflag='3'`（不复权 raw）。

| 日期 | 返回行数（=沪深 A 代码数，无其他证券混入） | 停牌 `tradestatus=0` 行数 | `isST=1` 行数 | `stock_basic` 推算在市 A 股期望数 | 在市期望中缺失数 | #411 官方退市股当日在市数 → 实际命中 | VWAP=`amount/volume` 落 `[low,high]`（1e-5 容差） | 单次逻辑查询耗时 / 协议动作数 |
|---|---:|---:|---:|---:|---:|---|---:|---|
| 2010-12-22 | 2,032 | 102 | 170 | 2,032 | **0** | 202 → **202（100%）** | **100.00%**（1,930/1,930） | 8.44s / 2 动作（含额外协议动作开销） |
| 2015-06-08 | 2,736 | 435 | 55 | 2,736 | **0** | 231 → **231（100%）** | **100.00%**（2,301/2,301） | 11.21s / 1 动作 |
| 2015-07-07（千股停牌） | 2,784 | 765 | 55 | 2,784 | **0** | 233 → **233（100%）** | **100.00%**（2,019/2,019） | 7.93s / 1 动作 |
| 2017-06-14 | 3,261 | 265 | 74 | 3,261 | **0** | 236 → **236（100%）** | **100.00%**（2,996/2,996） | 35.90s / 1 动作 |
| 2019-01-07 | 3,570 | 15 | 85 | 3,570 | **0** | 233 → **233（100%）** | **100.00%**（3,555/3,555） | 7.75s / 1 动作 |
| 2021-12-31 | 4,604 | 12 | 181 | 4,604 | **0** | 192 → **192（100%）** | **100.00%**（4,592/4,592） | **89.59s / 4 动作**（`BaostockApi` 内部会话重置重试计入 logout+login 动作） |

补充交叉核对：

1. **与 PG `stock_daily_qfq` 逐股精确对拍**（5 个非 Holdout 日期、每天 2,503–4,413 只共同股票）：
   - `is_st` 布尔判定在共同股票上 **100% 一致**（例如 2019-01-07 共同 3,336 只中 3,336 只一致）；`isST=1` 总只数差额（如 2019-01-07 baostock 85 vs PG 54）全部来自 PG qfq 缺失的退市股（其中含 ST 股）——这正是退市股 ST Universe 必须靠外部 staging 补的原因。
   - `volume`（股）共同股票 **100% 精确相等**；`amount`（baostock 元 ÷ 10,000 对 PG 万元）相对误差最大 **0.0**（完全相等）。
2. **单位与 VWAP 尺度自证**：6 天全部活跃成交股票中 `amount(元)/volume(股)` 在 `[low, high]` 内比例均为 **100.00%**（容差 1e-5），直接证明按日接口 `amount` 为元、`volume` 为股、OHLC 为未复权价（与 #415 单位结论一致）。
3. **退市清单完整性**：baostock `query_stock_basic()` 返回 `type='1'` 且沪深 A 前缀代码 **5,570 只**（`status='1'` 5,225 只、`status='0'` 345 只，5,570 只均有非空 `ipoDate` 或 `outDate` 信息，其中退市 345 只 `outDate` 为 4 位年份开头）。#411 交易所官方退市 A 股 **341/341 全部在 baostock `stock_basic` 找到**（`missing_codes_sample=[]`）；其中 **318/341 的 `outDate` 与官方退市日 `delist_date` 完全相同**，其余 23 只 `outDate` 多数等于官方 `last_trade_date`（如 `600069` 官方 `delist_date=2020-08-28`、`last_trade_date=2020-08-27`、baostock `outDate=2020-08-27`）——因此判断某日是否在市的权威锚应优先用**当日实际日线行/交易日历**或 `last_trade_date` 口径（我们的实测直接显示：6 天 `stock_basic` 按 `ipoDate <= d < outDate` 推算的在市集合与按日接口实际返回集合**双向零差异**，因为退市整理末期无行情的股票会同时从两边正确反映）。
4. **股池规模**：按 `ipoDate <= '2021-12-31'` 且在市区间与 `['2010-06-30','2021-12-31']` 相交筛选，`stock_basic` 在窗口内曾活跃的不同沪深 A 代码数为 **4,683 只**（不含仅 2022 后才上市的股票）。注意这 4,683 只是基于当前时点 `stock_basic` 回溯的近似下界（`stock_basic` 对更早换码/退市状态的收录边界已在 341 名单上验证 100% 覆盖官方退市股，正式 staging 仍以逐日实际返回行与 `daily_basic` 并集为准）。

**结论**：#400 原 B2 逐股 `adjustflag=3` 方案估算的 **12,000–19,500 协议动作**可替换为**按日全市场抓取 2,800 个交易日（`20100630`–`20211231`）约 2,800–4,700 协议动作**（降本约 **70%–85%**，且经 6 天压力样本验证覆盖率达 100%）。**真正的瓶颈不是协议额度，而是单次响应墙钟**（见 §4 工期测算）。

### 3.2 Tushare `daily` 的角色与边界（快但无 `isST`、不含停牌行）

- 2000 积分档实测 `daily(trade_date=...)` 权限可用、耗时仅 **2.11s**（`20150707`）与 **1.12s**（`20190107`），远低于 baostock `astock_daily`。
- 默认返回中**包含北交所**（两日各 25 行 `.BJ` 代码，如 `920023.BJ`）；剔除 `.BJ` 后 `SH/SZ` 行数为 2,019 和 3,555，与 baostock 非停牌（`tradestatus=1`）集合**双向差集均为 0**；baostock 停牌行在 Tushare `daily` 中出现数均为 **0**（印证官方文档「停牌期间不提供数据」）。
- 共同股票上 `close` 与 `pre_close` 均 **100% 精确相等**；`vol`（手）×100 与 baostock `volume`（股）仅个别股差 ≤8 股（2015 样本 63/2,019 只有差、2019 样本 7/3,555 只有差，属 0.01 手粒度舍入）；`amount`（千元）×1,000 与 baostock 元金额相对差最大 **4.5e-7**（1 元舍入）。Tushare VWAP = `amount*10/vol` 落 `[low,high]` 也是 **100.00%**。
- **不可单独替代 baostock raw 的原因**：① 不含 `isST` 列；② 官方 `stock_st`（历史 ST 列表）要求 **3000 积分起**，超出用户已购 2000 积分档（#398 报告与官方 `doc_id=397` 一致）。若严格按 #400 使用 PIT `isST` 与非 ST Universe，baostock `astock_daily` 仍是一手最简来源；若只用 Tushare `daily`，还必须另跑 baostock 取 `isST`，纯属重复请求。

### 3.3 复权乘数 `m_t`：事件表步进存在「首事件前平台段缺口」，日频直接因子值更稳

1. **baostock `query_daily_adjust_factor(date)` 实测行为**：
   - 返回字段为 `code, dividOperateDate, foreAdjustFactor, backAdjustFactor, adjustFacto`（注意上游字段名末列截断拼写 `adjustFacto`，我们只用 `foreAdjustFactor`）。
   - 返回行**全部是 `dividOperateDate == 查询日期` 的当日除权事件股**，不是全市场因子截面：3 天分别为 51 行、51 行、1 行，`dividOperateDate_min == max == 查询日期`。
   - `foreAdjustFactor` 数值与逐股 `query_adjust_factor` **字符串级精确相等**：`sh.600036` 在 `2017-06-14` 为 `0.694906`、在 `2018-07-12` 为 `0.717566`，与 #415 缓存逐股结果比对 `sh600036_exact_match_ref415 = true`。
   - 速度极快：每次调用 **0.274s–0.585s**、**1 协议动作**、无翻页。
2. **为什么「拉全部事件再 forward-fill」仍不够——平台段缺口实证**：
   - `foreAdjustFactor` 行上的值是该除权日**生效后的因子水平**（#415 用 `searchsorted(ex_dates, date, side='right')-1` 查找），因此在某股票**窗口内首个事件日之前**的非事件日期，步进查找得到 `None`（未知平台段值）。
   - 退市股实证 `sh.600069`：`query_adjust_factor('sh.600069', '2010-12-01', '2020-08-27')` 只返回 **1 行**（`2018-05-28, foreAdjustFactor=1.0`）。但当天 raw 日线显示 `2018-05-25 close=7.57`，`2018-05-28 preclose=5.82`（`preclose/prev_close = 0.768824`），显然存在大幅除权/重整参考价调整。Tushare `adj_factor` 对该股的**逐日日频历史**（2,370 个不同 `trade_date`，`2010-12-01`–`2020-08-26`）显示：`2018-05-25` 及之前因子恒为 **`4.9319`**，`2018-05-28` 起跳为 **`6.4148`**（比值 `4.9319/6.4148 = 0.768831`，与 `preclose` 隐含比仅差 **9.29e-6**，源于 `preclose` 0.01 元两位小数舍入），整个窗口 `step_change_n = 1`。
   - 这同时说明两件事：① `600069` 在 2010–2020 确实只有这一次重大调整，但 **baostock 事件表只给事后水平 1.0、不给事前平台水平**，若只做事件表 `forward-fill` 会把 2018-05-28 之前的长平台错误处理为缺失（NaN）而非正确的常数平台；② 跨除权比 `m(s)/m(t)` 本身对股票各自的锚常数免疫（Tushare 与 baostock 的除权跳变比在 600036 上对拍为 `1.03402212` vs `1.03402168`，相对差 **4.18e-7**），但**每个股票平台段的绝对因子水平必须有一个真实观测值**才能确定。
3. **Tushare `adj_factor(trade_date=...)` 按日全市场快照**：
   - 实测 `trade_date='20190107'` 返回 **3,564 行**、耗时 **1.04s**、`adj_factor` 100% 非空，包含退市样本 `000018.SZ`。与 baostock 非停牌股票（3,555 只）相比：多出的 11 只在 baostock 中均为 `tradestatus='0', volume='0'` 的停牌股（Tushare `adj_factor` 部分覆盖停牌股），缺失的 2 只为已知换码旧代码 `000043` 与 `300114`（Tushare 因子表用新代码 `001914`/`302132` 承载，与 #411 换码结论一致）。
   - **优势**：每个交易日直接给每只股票一个观测因子值，**没有首事件前平台缺口**，也无需步进/猜测；单接口请求数与 baostock 协议动作解耦。
   - **代价与注意**：数值为 **4 位小数**（baostock `foreAdjustFactor` 为 6 位），且是 Tushare 后复权因子口径（做前复权乘数时用 `adj_factor(s)/adj_factor(anchor)` 比值，锚常数消去）；若同一日把同一乘数同时施加到 OHLC 和 VWAP，则 `VWAP_qfq` 落在 `[LOW_qfq,HIGH_qfq]` 内由 `VWAP_raw ∈ [low_raw,high_raw]` **数学恒等保证**。这与 #400 字面写的 `m_t = foreAdjustFactor(t)`（baostock 列名）存在来源标签差异，**放量前需用户确认采用哪条 `m_t` 实现路径**（见 §6 决策点）。

### 3.4 Tushare `balancesheet`（Alpha30 FF3 `BE_common`）：截断可控、重复行可无损去重、无需三大表全拉

- **截断机制复现与消解**：#450 用 `start_date='20100101'`（**未传 `end_date`**）拉 `000001.SZ` 触发 100 行截断（最早 `f_ann_date=20100825`）。本轮显式传 `end_date='20211231'` 拉同一窗口 `[20100101, 20211231]`，返回 **73 行**（`f_ann_date` 范围 `2010-03-12`–`2021-10-21`），未截断。
  - `limit=1000, offset=0` 与默认请求返回的 CSV **逐字节完全相同**（73 行、8,194 字节）——服务端固定按 100 行页上限控制，但总行数 <100 时给全量。
  - `limit=100, offset=100` 返回 **0 行**（总行数 73 < offset 100），证明 `offset` 参数真实生效。
  - `period='20091231'` 单独传 `ts_code` 实测返回 **2 行**（均 `end_date='20091231'`、`f_ann_date='20100402'`、`report_type='1'`），参数 `period` 有效（但只能按单股单期拉，全历史按年循环请求数反而多，不划算）。
- **重复行不是不同版本**：3 个样本中 `(end_date, f_ann_date, report_type)` 相同的重复组分别有 25、27、24 组，**组内全部字段值 100% 逐字节相同**（25/25、27/27、24/24）。按整行字段元组去重后分别为 **48、52、48 唯一行**（12 年跨度约每季度 1 行；`FY1231` 年报每年约 1 个版本）。因此「整行去重」无信息损失，且不会把不同 `f_ann_date` 的时点版本误删。
- **退市股财报覆盖**：退市股 `000018.SZ` 在 `20090101–20201231` 公告窗返回 72 原始行（48 唯一行，`end_date` 覆盖 `20081231`–`20200930`），包含 FF3 所需的 FY2009 及后续年报。
- **低成本防截断取法（已实现并离线自测）**：对每只股票只发 1 次 `start_date='20090101', end_date='20210630'`（公告日窗，覆盖 FF3 形成年 `y=2010..2021` 所需 `FY2009..FY2020` 年报在 `F_y` 前的可见版本）。右端取 `20210630` 与 #404 入池规则 `f_ann_date <= F_y` 严格一致：`y=2021` 的形成日 `F_2021` 是 2021 年 6 月最后一个交易日，所有合法入池财报版本的 `f_ann_date` 都不晚于 `F_2021`，故 `end_ymd='20210630'` 既完整覆盖全部合法入池版本，又严格保证 `f_ann_date < 2022-01-04`（不触碰 Holdout 披露信息）。单请求若原始返回行数 `>=95` 则按公告日中点递归二分，叶子响应断言 `leaf_max_raw < 95`，杜绝 100 行静默截断。离线 fake 测试验证 12 年 96 原始重复行经二分后叶子最大原始行降至 48、整行去重后精确还原全部 48 条唯一记录、0 越界行丢失。

### 3.5 Tushare `daily_basic`（Alpha30 FF3 市值 `ME`）

- `trade_date='20101222'` 实测返回 **1,930 行**（0.77s），恰好等于 baostock 当日非停牌（`tradestatus=1`）股票数，代码集合双向差均为 **0**，`close` 与 baostock raw `close` **1,930/1,930 精确相等**，`total_mv` 非空且 `>0` 比例 **100%**（单位万元 #450 已证）。
- 注意 `daily_basic` 只覆盖当日未停牌/有指标行股票（1,930 行 < 当日全部在市含停牌 2,032 只）。#404 `R_mkt` 权重用 `ME_{i,t-1}` 时，若股票 `t-1` 停牌导致 `daily_basic` 缺行，应按 #401 已拍板的市值缺失二级规则或「最近已知 `total_mv` 短窗延续并打 `me_fallback` 标记」处理并在 FF3 manifest 记录覆盖率（#401 门禁：`size_total_mv_coverage < 0.98` 告警；绝不用 `stock_daily_qfq` 价格乘股本冒充未复权市值）。正式 staging 后须对全窗 `daily_basic` 与 baostock raw 在市集合做逐日差集审计。

---

## 4. 本地零上游已就绪输入与 #413 V6 / C1 预读数（仅本地 PG 非 Holdout 数据）

以下结果**不需要任何新补采**，已可立即复算（`probe_evidence/v6_benchmark_and_universe_preview.json`、`c1_filter_and_bs_extra.json`）：

1. **基准列与交易日历**：`index_daily` 的 `000905`（中证500）`open/close` 在 `2010-12-22`–`2021-12-31` 连续（#404 绑定 `BENCH_CLOSE`/`BENCH_OPEN = 000905`，Alpha75/149/181/182 共用）；交易日历 `2010-06-30`–`2021-12-31` 共 **2,800 个交易日**，`2010-12-22`–`2021-12-31` 共 **2,683 个交易日**。
2. **行业矩阵**：本地 `sw_industry_class` 按 #404 固定 39 列（38 个一级码升序 + `UNKNOWN`，`effective_date <= t` 最新、同生效日 `board_code DESC`）只读构建；#411 已验证 **341/341 官方退市 A 股都在申万字典中**（含其历史 `计入日期` 轨迹），非文件 vintage 与 `更新日期` 事后性偏差按 #400/#404 原文披露即可，**无需为 #413 另拉 `index_member_all`**。
3. **基准下跌日概率 `p` 与游程/自相关（V6）**：以 `BENCH_CLOSE < DELAY(BENCH_CLOSE,1)`（即 000905 当日收盘 < 前一交易日收盘）计算：
   - `stage_start`（2010-12-22–2021-12-31，2,683 个收益日）：`p = 0.460678`（46.07%）；收益一阶自相关 `+0.06395`，下跌指示变量一阶自相关 **`-0.00022`**；下跌游程均值 **1.853**（最大 8 天），独立几何分布期望 `1/(1-p) = 1.854`。
   - `dev_repro`（2012-01-04–2017-04-28，1,291 个收益日）：`p = 0.440744`（44.07%）；下跌游程均值 1.824（最大 7 天），收益一阶自相关 `+0.08894`。
   - `selection`（2017-05-02–2021-12-31，1,140 个收益日）：`p = 0.469298`（46.93%）；下跌游程均值 1.789（最大 7 天），收益一阶自相关 `-0.00076`。
   - 单日方向的一阶自相关接近 0（弱自相关），但**波动率/牛熊状态的聚簇**使长窗口（252 槽）经验频率与独立二项公式明显偏离（见下）。
4. **对 `min_valid` 门槛的实证修正与 C1 冻结规则的幸运窗口**：
   - **固定 252 日历槽窗口**下，`min_valid=126` 的非 NaN 概率：按独立二项公式代入实证 `p` 仅为 **11.73%**（全窗）/ **3.39%**（dev_repro）/ **18.05%**（selection）；实际滚动 252 槽经验达标率分别为 **24.47% / 6.83% / 30.60%**（样本内重叠窗，远低于 #396 在假设 `p=0.50` 下的理论 52.51%）。
   - **`min_valid ≤ 108` 在真实 `p` 下不能满足「1% 失败预算」**：`min_valid=108` 在实证 `p` 下非 NaN 概率只有 **86.13%（全窗）/ 67.38%（dev）/ 91.31%（sel）**。若坚持固定 252 槽窗口并要 1% 失败预算（非 NaN ≥99%），按实证 `p` 反查 `min_valid` 应为 **`93`（dev p=0.4407）至 `100`（sel p=0.4693）**（全窗 `p=0.4607` 对应 **`98`**；作为对照，`p=0.50/0.48/0.45` 对应 `108/103/95` 的理论值不变）。
   - **但 #402 已冻结的是 C1 compact 顺序累计而非固定日历槽**：从 `history_start=2010-12-22` 起按交易日顺序累计 `000905` 下跌对，累计达到 95 / 108 / **126** 对的真实日期分别为 **`2011-09-28` / `2011-11-11` / `2011-12-20`**。达到 126 对的日期 **早于 `t0=2012-01-04`**！而 C1 契约是「取最近至多 252 个有效配对、累计满 126 对后永不回落 NaN」，因此 **A149 在 `t0` 当天 FILTER 样本数条件已满足，且此后不会因窗口内下跌对减少而掉回 NaN**（剩余 NaN 仅可能来自 `REGBETA` 自身数值/零方差等其他边界）。上述真实首达日期与 `t0` 后是否全程非 NaN 将在正式 #413 第 3 组在 191 全因子引擎中完整复核并给出逐月非 NaN 率，此处为指数腿精确预读。
5. **Alpha30 外部输入的就绪状态与 CH-3 对照文件**：
   - `BENCH_*` 与 `X_industry` 已 0 上游就绪；`report191` 要包含 A30 仍需 FF3 `MKT/SMB/HML` staging（`ff3_classic_bm_v1`），在 staging 未完成前 A30 按 #405 只能置 NaN 且不能标 `report191` 默认批准，过渡子集只能独立命名（如 `report190_no_a30_dev`）。本探针方案把 FF3 输入一并纳入放量成本，避免 A30 缺测。
   - **CH-3 对照文件**：`https://en.mingshiim.com/static/CH3_factors_daily_202610.xlsx`（HTTP 200，170,596 字节，SHA256 见 `probe_summary.json`）。列 `date, rf_dly, mktrf, SMB, VMG`；pre-2022 使用区间 **2000-01-04–2021-12-31 共 5,332 个交易日**，`mktrf` 均值 `0.00031673`、总体标准差 `0.01594471`（小数日收益量纲确认），`SMB` std `0.00746619`、`VMG` std `0.00678733`。按 #404 只用于 `corr(MKT_local, mktrf_CH3)` 与 `corr(SMB_local, SMB_CH3)` 的 `≥0.5` 人工复核门禁（任一 `<0.5` 暂停排查、严禁自动调参），`VMG`（扣非 EP 口径）**不替代**经典 BM 的 `HML`。
   - **RF（中债 1 年期国债收益率）**：实测中国债券信息网端点**单年度段响应慢（52.5s）且会超时（45s 超时 1/2 段）**。按 #404 规则正式拉取约 13–14 个 `<1 年` 年度段（2010 年起覆盖 FF3），预计需预留 **15–40 分钟**分段耐心拉取与超时记录；仍失败段严格走 #404 已拍板的 `LOCF ≤5 个交易日`、再缺则 `RF_t=0` 且 `rf_fallback_zero_t=true`，并在 manifest 披露 `rf_fallback_zero_t` 实际天数占比（不静默填 0）。

---

## 5. 放量 staging 方案对比、请求预算与墙钟情景测算

> 以下全量请求**本轮均未执行**，需用户拍板授权后启动。交易日数（2,800 / 2,683）为 PG `index_daily` `000905` 精确计数；协议动作与 HTTP 数为**估算区间**，墙钟为基于本轮小样本的**情景折算（非 SLA、不外推长期上游能力）**。

### 5.1 输入快照窗口与范围核对

- **个股 raw 与复权因子窗口**：为同时满足 #400 因子窗前起点 `2010-12-22`（`L_max=252`）与 #404 FF3 序列起点 **`2010-07-01`**（FF3 首个形成日 `F_2010 = 2010-06-30` 的次日；FF3 组内收益 `r = close/preclose - 1` 可直接用每行自带 `preclose`，无需 `2010-06-29` 额外前收），统一取 **`2010-06-30`–`2021-12-31`（2,800 个交易日）**。其中纯因子面板评估只用 `2010-12-22` 之后的数据。
- **#413 第 2 组残差 z-score 的作用矩阵核对**：#413 票面「输入产物」明确列的是 #404 的 **`X_industry`**（39 列）与基准列绑定，**未列 #401 CNE5 `X_style`**。因此第 2 组的「各自一致残差 z-score」与 `f_k` 残差可用 `X_industry`（39 列全哑变量、`numpy.linalg.lstsq`、无额外截距）实现，**无需拉取 Tushare `income` / `cashflow` 或构建 CNE5 9 风格矩阵**——这避免了约 1.5 万–3 万次额外财报请求（相比 #401 三表全量估算大幅节省）。若希望同时给出对完整 `Z=[X_industry, X_style]` 正交的 IC 作扩展对照，须另拉 `income`/`cashflow`（列为可选项供用户决定，不进默认必需预算）。
- **基准与行业**：全部来自本地 PG 只读（0 上游），冻结进同一 `input_data_version` manifest（含 PG 只读快照导出的 Parquet 文件 SHA256）。

### 5.2 个股 raw（含 `isST`/`preclose`/停牌/退市）：推荐按日 R1，替代逐股 B2

- **路线 R1（推荐）**：baostock `fetch_astock_daily(d)` 按日抓 `2010-06-30`–`2021-12-31` 共 **2,800 天**（`stock_basic` 股票池清单可直接用本轮已哈希落盘的 9,088 行快照或重拉 1 次约 6–16 动作，开销可忽略）。
  - **协议动作预算**：基准 `2,800 query + 少量 login/logout`；考虑慢响应引发的内部瞬时重试/重登（本轮 6 天样本合计 10 个数据相关动作，均值 **1.67 动作/天**、中位数 1.0），按区间 **2,800–4,700 协议动作**预算，**不到 45,000 日警告线的 11%**（若跨多个自然日分段运行，每日占用更低）。
  - **墙钟情景**（本轮 6 个样本单次逻辑查询耗时：7.75, 7.93, 8.44, 11.21, 35.90, 89.59s；均值 **26.80s**，中位数 **9.82s**）：
    - 按中位数节奏（乐观情形）：`2,800 × 9.82s ≈ 7.6 小时`；
    - 按含慢响应/重试的均值节奏："`2,800 × 26.80s` ≈ **20.8 小时**"。
    - 综合参考区间：**约 8–21 小时 baostock 串行占用时间**（单轮 n=6 晚间样本，长期均值**待验证**）。
  - **执行方式（不干扰日常批）**：复用 `staging_fetchers.run_baostock_daily_shards` 分批运行，每批 `--max-runtime-seconds` 建议 **3,600s（1 小时）**，到点主动收尾、`close/reset + release` 释放租约，写当日 Parquet 分片与 SHA256 manifest；下一轮重新 acquire 并通过 `has_valid_shard` 哈希复核跳过已完成日（**已完成分片 0 重抓**）。内置 cron 静默窗护栏（默认避开 `07:00–09:30` 与 `14:45–17:00` Asia/Shanghai，确保不与 `morning`/`close`/`daily` 并发），遇 `baostock_locked` 立即退出不重试不 force，连续 3 次连接类失败熔断。
  - **对比原 B2**：原方案 ~12,000–19,500 动作 + 5,800–6,500 只逐股翻页（每只 1–3 页 socket 往返，按每只 3–10s 也会是 5–18 小时，且退市股 `query_adjust_factor` 平台覆盖仍有边界）。R1 在覆盖完整性（实测 100%）和协议动作数上均明显占优，唯一代价是单日 18 字段全市场包体较大带来的慢响应尾部。
  - **可选降墙钟备选 R1b（混合源，需用户接受 `isST` 或价格跨源）**：若用户愿意把「非停牌 raw OHLC/volume/amount/pre_close」改用 Tushare `daily`（非 `.BJ`，已证与 baostock 非停牌集合及价格 100% 一致，2,800 次请求约 **1.5–2.5 小时**），**仍绕不开 baostock `isST`**（2000 积分无 `stock_st` 权限），所以总墙钟仍被 baostock 决定——除非用户明确改决策接受 `isST` 其他近似（**不推荐**，违反 #400 已拍板 PIT `isST`）。故不推荐 R1b，保持 R1 单源自洽。

### 5.3 `m_t` 两条实现路线（需用户确认是否接受 Tushare `adj_factor` 作为等价源）

| 选项 | 做法 | 新增请求预算 | 预计墙钟（串行估算） | 精度/缺口/与 #400 字面关系 |
|---|---|---|---|---|
| **M_A（推荐，简单无缺口）** | Tushare `adj_factor` 按 `trade_date` 拉全市场每日因子，2,800 天，逐日落 Parquet（断言单页 `<5,900` 行防 6,000 行上限，覆盖退市在市股；`000018` 已证覆盖） | **2,800 次 Tushare 请求**（独立接口日配额远低于 10 万/日；0 额外 baostock 动作） | **约 0.8–1.2 小时**（实测单次 1.04s、间隔 ≥0.5s） | 每股票每日直接观测值，**无首事件前平台缺口**；4 位小数精度，与 baostock `foreAdjustFactor` 除权跳变比实测差 **4.18e-7**；同一乘数同时乘 OHLC 与 VWAP 保证 `[LOW,HIGH]` 落内；可用本地 PG `close_qfq/close_raw` 在 2012–2021 对 ~5,200 只存续股做常数锚一致性复核。**与 #400 字面差异**：#400 写的是 `foreAdjustFactor(t)`，选此项视为用户确认 Tushare `adj_factor` 比值为实现等价源并在 manifest/报告披露。 |
| **M_B（保留 baostock `foreAdjustFactor` 列名值）** | baostock `query_daily_adjust_factor(d)` 拉 `2010-12-22`–`2021-12-31` 共 **2,683 天**全市场除权事件，构建各股事件阶梯；**首事件前平台段**不猜 `preclose` 链，而用 Tushare `adj_factor` 在同一平台段内的恒常比值换算到首个 baostock 事件水平（若同一平台段 `adj_factor` 自身有变动则逐日取精确比值 `fa_ts(t)/fa_ts(d1)×fore_bs(d1)`，保证在首个事件日精确衔接 baostock 值、平台内无跳变时严格常数） | **2,683 baostock 协议动作** + Tushare `adj_factor` **2,800 次请求**（若选此项，Tushare `adj_factor` 仍需拉） | baostock 事件约 **0.5–0.8 小时**（单次实测 0.27–0.59s + 节流，合计 2,683×~0.8s≈36min）+ Tushare `adj_factor` 约 0.8–1.2 小时 | 在 `t ≥ 首事件日` 使用原封不动 baostock `foreAdjustFactor`；首事件前平台段借 Tushare 比值桥接（本窗口内该平台若真无除权则严格常数；`600069` 类样本经 Tushare 全史核对 10 年只有 1 次跳变，桥接在平台内精确）。与 #400 字面最接近，但计算链比 M_A 多一层跨源桥接、需对桥接比例异常（如跨源口径差）设门禁。 |

> 若用户对 `m_t` 追求最简可复核性，**M_A 最干净**；若坚持 #400 字面 baostock `foreAdjustFactor` 值优先，选 **M_B**。两者都严禁用 `preclose` 链猜 `m_t`。

### 5.4 Alpha30 FF3 的 Tushare 市值与财报输入（路线无关，均需拉）

1. **`daily_basic`（`total_mv` 等）**：按 `trade_date` 拉 `2010-06-30`–`2021-12-31` 共 **2,800 天**（5 字段 `ts_code,trade_date,close,total_mv,total_share`）。
   - 请求数 **2,800 次**（单次上限 6,000 行，当前活跃股 ~4,600 行，安全）；实测单次 0.77s，预计串行 **约 45–60 分钟**。单日接口请求量远低于官方 10 万次/日。
2. **`balancesheet`（`BE_common` 与形成日过滤）**：目标 `ts_codes` 取窗口内出现过的全部沪深 A `ts_code`（预计 **4,683–5,000 只**，精确清单在 raw/daily_basic staging 预检后冻结进 manifest）。公告日窗 `start_date='20090101', end_date='20210630'`（`20090101` 起确保覆盖最晚于 2010 年 6 月公告的 FY2009 年报及 2009 年内公告的比较报表；`end_date='20210630'` 保证所有入池可见版本满足 `f_ann_date <= F_y` 且严格 `<2022-01-04`），配合递归二分（raw ≥95 触发）与整行去重：
   - 请求数估算：**约 6,500–10,000 次**（均值 1.3–2.0 次/股，多数股票单请求原始行 ~73–105 边缘，触发二分后每股 2–3 请求）。
   - 墙钟估算：单次实测 0.33–0.81s（部分 2.29s），守 ≥0.5s 启动间隔，有效单请求周期约 0.6–1.1s → 约 **1.3–2.8 小时**。本地保守日预算设 `daily_cap=30,000` 次/接口共享日计数（官方上限 100,000/接口/日，远低于官方值），权限/限流错误立即停整批，传输层失败最多重试 1 次，连续 3 次失败熔断。
3. **不需要拉取的表（针对 #413 票面范围）**：`income` 与 `cashflow` 仅在需要 CNE5 风格矩阵 `X_style` 时才用；#413 输入产物只绑定 #404 `X_industry` 与基准列，默认不拉（若用户额外要求完整 `Z` 残差对照再单独追加预算，不在本轮默认估算中）。`index_weight` 也不需为 #413 拉（#413 不跑 LP 组合约束优化，`f_k`/IC 用 #405 的截面回归口径；`BENCH_*` 用本地 `000905`）。
4. **Tushare 总预算与总墙钟汇总**（含 M_A 或 M_B 中的 `adj_factor` + `daily_basic` + `balancesheet`）：
   - 请求总数估算：**约 `2,800 (adj_factor) + 2,800 (daily_basic) + 6,500–10,000 (balancesheet)` = 12,100–15,600 次 HTTP 请求**（分属 3 个接口，各接口远低于官方 100,000 次/日上限）。
   - 单实例串行总墙钟估算：**约 3.3–5.5 小时**（可分批 resume，无 baostock 那种 60s socket 慢页尾部）。若只做 FF3 不拉 `adj_factor`（M_B 仍需 `adj_factor` 桥接，所以两路线 `adj_factor` 都需拉，除非 M_B 改用逐股 `query_adjust_factor` 补齐缺口 codes——但那样缺口规模需先跑完事件表才能知道，预检不如 M_A/M_B 现方案确定）。
5. **FF3 计算本身与本地复核（0 额外上游，少量公开中债段）**：按 #404 `ff3_classic_bm_v1` 参数逐条实现（6 月末年度形成、`isST=0` 与 `tradestatus=1` 过滤、`BE_common/ME` 的 `np.quantile(method='linear')` 0.3/0.7 分位、市值加权初始化逐日漂移、退市残值同组再投资假设披露、`AllA` 前一日 `ME` 加权 `R_mkt`、中债 1y 曲线 `≤t-1` PIT 门控与 LOCF≤5 兜底、默认 `2010-07-01` 起连续产出），产出 `MKT/SMB/HML` 小数收益 Parquet + manifest；随后计算 #404 规定的 CH-3 `corr(MKT,mktrf)`、`corr(SMB,SMB)` 门禁（数据已备好、0 上游）并做 `close_qfq == close_raw × m` 交叉核验。

### 5.5 执行编排与验收顺序（放量获批后的推荐流水线）

1. **预检与冻结 Run Manifest**：记录目标 Parquet 根目录（会话 scratch 或用户指定的大容量目录，确认磁盘余量充足——2,800 天 raw 约 `~1,200 万` 股票行，zstd Parquet 预计数百 MB 至 ~1.5GB，外加 `daily_basic` ~1,200 万行与财报 ~25 万行，磁盘需求预计 **<5GB**，启动前 `df -h` 实测确认）、交易日列表（PG 只读导出 `000905` 日历并断言 `<20220104`）、`stock_basic` 快照哈希、各接口字段/节流/预算参数、脚本 git commit SHA。上游请求前先写好 manifest 骨架。
2. **Tushare 侧 staging（串行，预计 3.3–5.5h，可分批 resume）**：`daily_basic` → `adj_factor` → `balancesheet`（或与 baostock 分时段串行跑，保守起见默认同进程顺序跑；若用户希望缩短总耗时，Tushare 单实例与 baostock 单实例在**各自单线程串行**前提下分进程并行也不会违反 baostock 禁止并发规则，需用户明确勾选才并行）。落盘即校验 Parquet 行数、非空率与 SHA256 receipt。
3. **baostock 侧 staging（单实例串行、分 1 小时租约批，预计 8–21h 累计占用）**：避开 07:00–09:30 / 14:45–17:00 静默窗跑 `raw_daily` 2,800 天分片，完成率与失败日清单实时入 manifest；所有失败/缺日在 resume 时重试（已完成分片 0 请求），最终交付**逐日在市行数与 `stock_basic`/退市名单差集审计表**（正式报告第 1、4 组披露残余偏差）。中债年度段单独低频跑（间隔 ≥2.5s，单段超时 90s、最多重试 1 次，失败记 RF 兜底标记）。
4. **冻结输入快照并计算 FF3 / CH-3 门禁**：全部 staging 分片 SHA256 写入总输入 manifest（`input_data_version`），构建 `MKT/SMB/HML`（2010-07-01 起）并通过 CH-3 相关门禁（若 `<0.5` 按 #404 停下人工复核，不带病进入 A30）。
5. **#413 四组必测正式计算**（纯离线、0 上游、严禁读 `>=2022-01-04` 行情）：
   - 复用 #454 原型 AST/算子引擎参考实现（`prototypes/factor_domain_mvp/engine.py` / `dsl_parser.py`，分支 `prototype/454-factor-domain-mvp` commit `d9d216a`）做**算子语义审计与补齐**（必须核对 #402 冻结 `operator_config`：RANK `percentile_0_1` 平局 `average` 截面最小样本 30、TSRANK 满窗、`SMA` `first_valid` 且 NaN 冻结状态输出 NaN、`FILTER` C1 `min_valid=126,max_samples=252` 且 `REGBETA` 内部 `min_periods` 覆盖 126、`CORR/COVIANCE` 满 n 槽 `cnt==n`（#415 交接消歧）、`COVIANCE` ddof=1、A143 `E1` 毛收益与递推锚 `2010-12-22` 及停牌延续上一有效状态、A30 `REGRESI` 5 参 `lstsq` 残差平方外层 WMA 20 满窗）。先用冻结手算小样本金标与 #402 `definition_hash` 核对，禁止照搬外部库 buggy 输出。
   - **#413 第 1 组**：`dev_repro` 与 `selection` 逐月 191 因子非 NaN 比例与 NaN 来源分解（窗口不足 / CORR 零方差 / 除零 / LOG 非正 / 负开方或域外幂 / FILTER 样本不足 / 停牌与缺行剔除 / 外源 FF 缺失），对照理论 `L` 表差异原因；A149、A143、A181 分母符号、A190 LOG 非正等 #402 点名项单列。
   - **#413 第 2 组**：在相同截面掩码与固定评估日上，分别跑 `RANK` 为 `(0,1]` 分位（冻结正式版）与整数名次 `1..N`（显式 `rank_scale` 运行期开关，**不改 `formula_version` 注册表**，作为敏感性对照变体）两套因子原值，并配各自一致的 `X_industry` 残差 z-score（另附纯截面 z-score 不变性核对）：验证 **159 个 SV_PRES** 因子截面排序 / `f_k` 实测零差异（容差如 `<1e-12`，残差化 z-score 口径；注意跨截面 `RANK` 平局 `average` 在两尺度下名次差 `r/N` vs `r` 的线性比例性质），实测 **32 个敏感因子（C19+D13）及 13 个非齐次/边界敏感项**的真实 IC（Pearson 残差 IC 与 Spearman RankIC 并列）与因子收益/截面排序差异幅度与方向。
     - **IC 前视与 Holdout 防撞护栏**：`d=1..5` 前瞻收益 `R_{s→s+d}` 的收益实现右端必须严格 `< 2022-01-04`（对接近 `2021-12-31` 的最后 `d` 个交易日自动剔除出 IC 统计并披露剔除天数；绝不读取 2022 年价格来凑窗口尾收益）。未来收益腿使用 #400 口径还是 close-to-close 口径在 Run Manifest 写死（#405 报告主口径为 `R_{t→t+d}`，d 主值与并列档位按 #405 取 `d=2` 主 + `1..5` 并列，报告明确标注所用收益定义）。
   - **#413 第 3 组**：Alpha143 在 `E1` 下的初值敏感性（如 init ∈ {0.5, 1, 2, 10} 截面排序/z-score 不变性核验、`per_stock_first_valid_init=1.0` 与晚上市股行为）与字面 `r*SELF` 对照（显式标 `gtja191_legacy_literal` 诊断轨，不进 `gtja191_v1`）；真实 `000905` 下跌 `p`、游程、自相关、Alpha149 C1 首次非 NaN 日期与逐月/逐年非 NaN 率、固定槽 `min_valid` 与样本抽取方案对照（含上述 `min_valid` 93–100 区间建议复核）。
   - **#413 第 4 组**：非 PIT 锚 PG `stock_daily_qfq` 尺度 vs 统一锚/as-of-t 前复权（`m(s)/m(t)`）尺度下 `DELTA` 绝对价差类因子的截面排序反转对数与比例（对照 #397 `DELTA_20` 样本 2.405%）、A17 等幂/价差敏感项分布，验证 #400 输入口径是否消除扭曲。
   - **完成证据**：`docs/research/<日期>-alpha191-real-panel-sensitivity.md` + 机器可读 JSON（及逐月覆盖率/IC 明细 CSV/Parquet 引用）push 到 `research/413-alpha191-real-panel`，发含关键数字与门槛建议区间的 resolution comment 并关闭 #413；按地图 Notes 纪律不自行编辑 #394 map body（给协调 session 留可粘贴索引行）、不开 PR、不合并、不加 triage 标签。关闭前复核本票是否还满足 #409 原生阻塞需求及所需审批状态披露。

---

## 6. 放量前需用户拍板的决策点（阻塞下一步，不阻塞本探针交付）

1. **是否授权全量 staging 补采与后续 #413 正式实测**（上游预算量级：baostock 按日 raw 约 2,800–4,700 协议动作；Tushare 合计约 12,100–15,600 HTTP 请求；总墙钟串行约 **11–26 小时累计占用**，分多批断点续跑，baostock 批避开 cron 窗口；中债 RF 约 13–14 段额外 GET）。
2. **`m_t` 路线选择**：
   - `M_A`（推荐）：Tushare `adj_factor` 日频值作为 #400 `m_t` 的实现等价源（同一乘数同时用于 OHLC 与 VWAP，零平台缺口）；
   - `M_B`：保留 baostock `foreAdjustFactor` 为主、首事件前平台段用 Tushare `adj_factor` 比值桥接。
3. **第 2 组残差矩阵与运行方式**：
   - 默认建议：残差 z-score 用 #413 输入清单内的 #404 `X_industry`（39 列），不拉 `income`/`cashflow`（若需要完整 `Z=[X_industry,X_style]` 再追加财报预算）；
   - Tushare 串行与 baostock 是否分进程并行（各自内部仍严格单实例单线程串行、不共用租约），以压缩总等待墙钟（默认不并行，纯串行最保守）。

---

## 7. 交付工件清单与离线验证

分支：`research/413-alpha191-real-panel`（一次性 research 分支，push 远端、**不开 PR、不合并**）。

- 本报告：`docs/research/2026-12-26-alpha191-staging-cost-probe.md`
- 机器可读主汇总：`files/research-413/probe_summary.json`
- 冻结公式输入副本：`files/research-413/alpha191_errata_decision.json`
- 原始探针回执与离线交叉核对：`files/research-413/probe_evidence/`（10 个 JSON，含两次 baostock 租约回执、`stock_basic` 分片 manifest、Tushare 13 请求回执、公开 RF/CH-3 回执、600069 补充回执、跨源核对聚合、V6 与 C1 预读、CH-3 pre-2022 摘要）
- 可复用代码（均在 `files/research-413/`）：
  - `staging_common.py`：Holdout 硬门禁、SHA256、原子写、token 加载与防泄漏断言、`StagingStore`（CSV/Parquet 分片 manifest + 哈希验证 resume + 参数冲突拒绝）；
  - `probe_baostock.py`、`probe_tushare_public.py`：本轮受控探针脚本（参数化硬预算上限）；
  - `compute_cross_checks.py`：从原始探针 CSV 与 PG 只读连接重算 `cross_source_checks.json`；
  - `staging_fetchers.py`：放量用 `TushareHttpClient`（共享日预算文件、≥0.5s 间隔、传输最多 1 次重试、3 连败熔断、权限/限流立即停）、`fetch_balancesheet_untruncated`（raw≥95 递归二分 + 叶子 `<95` + 越界行过滤 + 整行去重）、`factor_value_on_dates`、`run_baostock_daily_shards`（1 租约分批 resume、cron 静默窗护栏、熔断与正常 release）、`run_tushare_daily_basic_shards`、`run_tushare_balancesheet_shards`；
  - `selfcheck_staging.py`：纯离线自检（fake client 二分截断与无损去重、真实 600036 `foreAdjustFactor` 步进值与锚常数不变性、Parquet 分片 resume 哈希篡改检测与 Holdout 写入拦截、Tushare 参数 Holdout 拦截）——**4 组全部通过（`ALL OFFLINE SELFCHECKS PASSED`）**。

## 8. 非目标与纪律核对清单

- 未做 #413 正式 191 因子四组面板实测、未做全量补采、未跑回测或选参；**未关闭 #413**、未发 resolution comment、未编辑 #394 地图 body、未给任何 issue 加 triage 标签、未开 PR、未修改或合并 `main`/`src/` 生产代码。
- PG 业务表写入 **0 行**、DDL **0 次**、Holdout（`>=2022-01-04`）行情/因子读取或用于指标计算 **0 行**；未运行会清空 `qstock_test` 的 pytest。
- 所有上游请求次数、耗时与预算均如上表实测记录；单轮小样本结果不代表长期可用性、TPS 或全市场补采必达工期（工期均标为情景估算）。
