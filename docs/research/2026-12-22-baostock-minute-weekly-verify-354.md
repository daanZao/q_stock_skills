# 2026-12-22 baostock 60 分钟线与周线真实抽样验证（spec #354 纠偏，#372）

- 日期：2026-12-22（Asia/Shanghai；脚本工件 `started_at=2026-12-22T15:18:37.439060+08:00`、`finished_at=2026-12-22T15:19:02.233826+08:00`，完整会话约 15:16–15:35 含脚本自身失败后的重跑与只读诊断查询）。
- 目的：对 spec #354「T8 验收前真实验证」的第（1）项（周线：本地来源 A vs 上游周线）与第（2）项（60 分钟线 raw / 本地 qfq vs 日线）做真实上游抽样对拍与完备性核验；依据用户拍板「第（1）项通过后执行第（2）项」。
- 一手工件：
  - `docs/research/2026-12-22-minute-weekly-verify-354-artifact.json`（探针 JSON：`probe1`、`probe2`、`lease_before`、`lease_after`、`run2_probe2`、`run2_lease_and_budget`、`run1_note` 等；其中 `run2_probe2` 与 `probe2` 内容逐字节相等，为第 2 次运行重复落盘）。
  - `docs/research/2026-12-22-weekly-000686-2014-2015-upstream-354.json`（`000686` 2014-12 至 2015-01 上游周线原始行映射；独立保留供复核）。
- 单轮抽样结论只代表本次样本，不推断长期可用性、全市场性能或限流上限。

## 1. 执行条件、节流、租约与预算

| 项 | 第（1）项周线 | 第（2）项 60 分钟线 | 第（2）项日线 raw 对拍 |
| --- | --- | --- | --- |
| 入口 | `BaostockApi.fetch_history` / 适配器 `fetch_weekly_result` | `fetch_qfq_minute60_result` | `fetch_history(frequency="d")` |
| `frequency` | `"w"` | `"60"` | `"d"` |
| `adjustflag` | `"2"`（前复权） | `"3"`（不复权 raw） | `"3"`（不复权） |
| `fields` | `date,code,open,high,low,close,volume,amount,adjustflag,turn,pctChg`（11 列） | `date,time,code,open,high,low,close,volume,amount,adjustflag`（10 列） | `date,code,open,high,low,close,preclose,volume,amount,adjustflag,turn,tradestatus,pctChg,isST`（14 列） |
| 窗口 | `20120101`–`20261204` | `20260101`–`20261221`（234 个交易日，首个 `20260105`） | `20260101`–`20261221`（5 票每日历交易日 234 行） |
| 页大小 / 页数 | 2000 行/页；每票 763 行、1 页 | 2000 行/页；每票 932–936 行、1 页 | 2000 行/页；每票 234 行、1 页 |
| 请求节奏 | 串行，默认 `ThrottlePolicy` 随机 50–888ms/协议动作；单次脚本调用内复用单会话（不每请求 login/logout） | 同左 | 同左 |
| 租约 | 首次真实抓取由 `LeaseContext.create("cli", ...)` 自动 acquire + `use_lease_context`；`finally` 执行 `BaostockApi.reset_instance()`（logout）与 `BaostockLease(identity=...).release()` | 同左 | 同左 |
| 结果 | 5/5 成功，`api_errors=[]` | 5/5 成功，`api_errors=[]` | 5/5 成功 |

**租约与预算记录（如实）**：

- 开始前 `lease_before = {"leased": false, "lock": null}`，预算计数 `budget_before = {date: 2026-12-22, login: 1, logout: 1, query: 5, page: 0, total: 7}`（来自更早 #346 探针）。
- 第 1 次运行：第（1）项全过后，在第（2）项插入第 2 只票前因验证脚本误用 psycopg3 `conn.transaction()` 中止；`finally` 已登出并释放租约。该次 `budget_delta = login 1 / logout 1 / query 7 / page 0 / total 9`（5 个周线 query + 2 个日线 raw query），工件记录 `lease_after = {leased: false, lock_present: false, budget: {login: 2, logout: 2, query: 12, page: 0, total: 16}}`。
- 第 2 次运行：工件 `run2_lease_and_budget.budget_after = {login: 4, logout: 4, query: 23, page: 0, total: 31}`，`run2_budget_delta = login 1 / logout 1 / query 10 / page 0 / total 12`（差额 3 个 query 为第 2 次运行后、工件记录 `probe2` 前的脚本诊断查询）；`leased_after=false, lock_present_after=false`。
- 全部运行与脚本后只读诊断查询结束后的最终本地自然日计数：`login 8 / logout 8 / query 27 / page 0 / total 43` → 相对开始前 **净增 36 个协议动作**（+7 login / +7 logout / +22 query / +0 page），远低于 45,000 警告线。其中除第 1、2 次运行的 9 + 12 = 21 动作外，其余 +15（5 个额外会话，各 1 login + 1 logout + 1 query）来自 3 类**验证脚本自身**的失误重跑与只读诊断查询：① psycopg3 `conn.transaction()` 误用；② 向 `stock_daily_raw` 插行缺 `stock_code` 键 / `stock_list` 无幂等插入触发唯一冲突；③ 游标已关闭后再打印。**均为验证脚本问题，产品代码未变、也不涉及产品写链。**
- 最终租约状态：`leased=False, lock_present=False`；`writes_to_qstock_test_qfq = 0`。
- 对 `qstock_test_qfq` 的访问仅使用 `readonly=True` 会话（0 写入）；派生表与逐票副本只落在专用验证库 `qstock_test_354_verify`（保留供用户查看，未清理）。本轮未对 `qstock_prod` 与 `qstock_test_qfq` 做任何写入。

## 2. 样本选择与数据库落点

- 随机种子 `35420261222`。
- 第（1）项股票池：`qstock_test_qfq` 内沪深 A 股 6 位且非 4/8/9 开头、`min(trade_date) <= '20120110'`、全窗无 `adjustflag=3`、无 `adjustment_status`、`preclose > 0`、2026 行数 ≥200 的干净候选 **2,105 只**；随机抽 5 只：**`000686`、`000698`、`002093`、`300083`、`600371`**。
- 第（2）项另抽 5 只与第（1）项不相交的干净票：**`000967`、`002078`、`300245`、`600187`、`600708`**（均具备 223 个日历交易日 `20260101–20261204` 的 `stock_daily_qfq`、无 `adjustflag=3`、无 pending）。
- 在 `qstock_test_354_verify` 落点：
  - 第（1）项从 `qstock_test_qfq` 只读复制 5 票日线 qfq 共 **18,115 行**（`copied_daily_qfq_rows_probe1`），用 `weekly_qfq.recompute_weekly_from_daily` 本地派生：`weekly_local_build_summary = {status: ok, frequency: w, start: 20120101, end: 20261204, value_origin: local_derived, requests: 0, rows_written: 3820, rows_deleted: 0, stocks_written: 5, classified: {clean: 5, mixed_isolated: 0, pending: 0, no_daily_rows: 0}, failures: [], qfq_anchor_date: 20261201}`（每票 764 周）。
  - 第（2）项从 `qstock_test_qfq` 只读复制原生 `stock_daily_raw` 15 行（3 个交易日 `20261202–20261204` ×5 票，与上游 daily raw 对比 max diff `0.0`）；验证库内其余 2026 日期的 `stock_daily_raw` 由上游 `adjustflag=3` 日线**仅在临时验证库**补齐（基准库零写入），用于计算本地分钟 qfq 的日线比值；`stock_daily_qfq` 仅复制窗口内 223 个交易日数据（`qfq_max_date=20261204`）。
- `20260101–20261221` 的交易日历为 **234 天**，与上游 daily raw 的 distinct `trade_date` 对所有 5 票完全一致（`daily_dates_equal_calendar=true`）。

## 3. 第（1）项：周线来源 A vs 上游周线（5 票 × 25 随机周 = 125 周）

### 3.1 25 点随机周逐字段对拍

每票从本地 764 周与上游 763 周的共同周中随机取 25 个 `trade_date` 对拍；容差：价格 `0.01` 元、`volume 1` 股、`amount 0.05` 万元、`rate 0.01` 个百分点。

- 两侧均存在：**125/125**；`trade_date` 精确一致：**125/125**；字段越界单元：**0**（全部在容差内）。
- 逐票样本最大绝对差（`max_abs_diff_in_sample`）：

| 代码 | 本地周数 | 上游周数 | 上游页数 | OHLC 最大差 | volume 最大差 | amount 最大差（万元） | turnover_rate 最大差（百分点） | change_percent 最大差（百分点） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `000686` | 764 | 763 | 1 | 0 | 0 | 0.0182000000 | 0.000001 | 0.00006688 |
| `000698` | 764 | 763 | 1 | 0 | 0 | 0.0048000000 | 0.000100 | 0.00005347 |
| `002093` | 764 | 763 | 1 | 0 | 0 | 0.0032000000 | 0.001000 | 0.00009933 |
| `300083` | 764 | 763 | 1 | 0 | 0 | 0.0030000000 | 0.000100 | 0.00004276 |
| `600371` | 764 | 763 | 1 | 0 | 0 | 0.0017000000 | 0.000001 | 0.00009980 |

- 5 票上游 `adjustflag` 均为单一值 `2`（`upstream_adjustflag_values` 长度 1），无混合；每票上游 1 页（`pages=1`）、无重复 ISO 周。随机 25 周均未命中下面 §3.2 的异常假期周。

### 3.2 全序列差异边界：每票本地 764 vs 上游 763，及 `000686` 上游异常周实测

- 每票本地 764 周、上游 763 周，**每票差 1 周**（不是抽样误差，25 个随机样本未覆盖到缺的那一周）。
- 对 `000686` 逐行追踪上游原始响应字符串（saved 行见 `2026-12-22-weekly-000686-2014-2015-upstream-354.json`）：上游序列从 `2014-12-26` **直接跳到 `2015-01-09`**，省略了周一 `2014-12-29` 的假期缩短周（本地该周交易日的日线为 `20141229`、`20141230`、`20141231`，本地周线 `trade_date='20141231'`）。
- 上游 `2015-01-09` 原始行：`['2015-01-09', 'sz.000686', '15.7195293600', '16.4770970400', '14.3622206000', '14.5831778400', '509050388', '9827427330.0000', '2', '30.130568', '-7.507508']`（`date, code, open, high, low, close, volume, amount, adjustflag, turn, pctChg`）。逐字段归属：
  - `open=15.7195` = `20141229` 开盘价；`high=16.4771` = `20141231` 最高价（高于 `2015-01-05–09` 周内最大高点 `16.0510`）；`low=14.3622` = `20141230` 最低价 → **OHLC 跨 8 个交易日（`20141229`–`20150109`）**；
  - `volume=509050388`、`amount=982742.733` 万元、`turn=30.130568` 只对应 **`20150105–20150109`（5 个交易日）**的合计/换手；
  - `close=14.58317784` 为 `20150109` 收盘；`pctChg=-7.507508` 的基数为 `20141231` 收盘。
  - 即上游周线自身在这一行**同时省略了假期周并把 8 日 OHLC 与 5 日量/换手混拼**。
- 其余 4 票只确认全序列 **764 vs 763** 计数差；其具体缺哪一周未逐票单独核查，**不作断言**。
- 样本边界：异常周的逐字段拆解仅对 `000686` 由上游原始响应直接证实；其他股票/其他年份的假期周行为只标为待验证。本地来源 A 公式保持日线自洽口径（按周内所有有日线行的交易日聚合），不追改上游异常。

## 4. 第（2）项：60 分钟线 vs 日线（5 票，`20260101–20261221` = 234 交易日）

### 4.1 窗口与日线依赖门禁

- 执行时上海时间 2026-12-22 15:16，尚未到 20:00 当日分钟线入库时点，故窗口截止取前一完整交易日 `20261221`（`window_reason`）。
- `qstock_test_qfq.stock_daily_qfq` 仅到 `20261204`；与 234 日窗口重叠 **223 个交易日**。`20261207–20261221` 共 **11 个交易日**因逐日缺日线 qfq 被分钟派生门禁跳过，并在 `derive_summary.skipped_reason_counts = {"daily_qfq_missing": 11}` 披露；5 票派生结果均为 `status=derived, blocked_reason=null, events_applied=0, anchor=20261201, daily_anchor=20261201`（继承日线锚）。派生行数：`000967`/`002078`/`600708` 为 892 行（223×4），`300245`/`600187` 为 888 行（222×4）。被跳过的 11 日不在 `stock_minute60_qfq` 中，覆盖核验上无独立证明（属日线依赖边界，已在工具 note 披露）。

### 4.2 行数、完备性与停牌双形态

- 上游 60 分钟 `frequency="60", adjustflag="3"`：5/5 成功，每票 1 页；行数：`000967`=936、`002078`=936、`300245`=**932**、`600187`=**932**、`600708`=936。
- 应有 234 个交易日、每日 4 标准收盘 bar；**1,168 个有 bar 的股票-日**（3×234 + 2×233）全部恰有 4 个标准后缀 `103000000 / 113000000 / 140000000 / 150000000`：缺失后缀 0、意外 bar 0、重复 0、非法 `bar_time` 0。
- 缺失日（仅两处）：
  - `300245` 缺 `20260428`；`600187` 缺 `20260430`。
  - 两日均为日线**停牌日 `tradestatus=0`**：`stock_daily_qfq` 与上游 daily raw 均为日线 volume NULL、OHLC 全等于停牌前收盘（`300245` `12.15`、`600187` `1.84`）；上游 60 分钟在这两日返回 **0 行**（与官方 `dataExplain.md:864`「分钟线停牌无数据」一致）。
- 与 `#346 P8` 对照：`#346` 在 `sh.603359` `20261215–18` 观测到停牌日**每日返回 4 根全 0 行**（OHLC 全 0），并记录了 `2026-12-17 15:00` 一根 `0.5` 价零量 bar。本轮随机样本中出现的仅 2 个停牌日（2/2）均返回 0 行。
- **结论**：上游停牌日存在「0 行」与「返回 bar（如 4 根零量行）」**两种真实形态**；「停牌日恒返回 4 根全 0 行、因此每交易日（含停牌）恒 4 根可作硬完备判据」的普遍化命题**已被推翻**；`#346` 原始观测数据本身**不作废**（是真实观测），只纠正由单一样本的外推。新判据：有 bar 交易日须 4 个标准收盘时刻；经日线 `tradestatus=0` 确认的 0 行停牌日允许无行、不计交易日缺口并单列披露；停牌日有 bar 时照常校验（不按价格是否为 0 判存在）。

### 4.3 25 点 × 4 项开收盘对拍（500 个值）

每票对派生 qfq 重叠的 223 日随机抽 25 个交易日（`random.Random(35420261222+2000+int(code)).sample(...)`），每个日期取首根 `10:30` 的 `open` 与末根 `15:00` 的 `close`：

| 对比 | 样本数 | 越界数 | 最大绝对差 | 容差 |
| --- | --- | --- | --- | --- |
| raw `10:30 open` vs 上游 daily raw `open` | 125 | 0 | 0.0 | 0.0001 元 |
| raw `15:00 close` vs 上游 daily raw `close` | 125 | 0 | 0.0 | 0.0001 元 |
| 派生 qfq `10:30 open` vs `stock_daily_qfq.open` | 125 | 0 | 0.0 | 0.01 元 |
| 派生 qfq `15:00 close` vs `stock_daily_qfq.close` | 125 | 0 | 0.0 | 0.01 元 |

即 **500 个值全部精确差 0**。

### 4.4 全窗补充对比与 0.01–0.02 元开盘差

- 非抽样的全窗（所有有 bar 的交易日）：
  - `15:00 close` vs 日线 raw `close`：5 票全部最大差 **0.0**；
  - `10:30 open` vs 日线 raw `open`：4 票最大差 **0.0**；`300245` 最大差 **0.02 元**（`raw_vs_daily_raw_all_234d_max_open_diff=0.019999999999999574`），具体 2 天 / 233 个有 bar 日：`20260826` 分钟 open `5.63` vs 日线 raw open `5.61`（差 0.02 元）、`20261210` `4.78` vs `4.77`（差 0.01 元）。
  - 该差异是 **raw 对 raw**，未经过复权比值，原因**未定性 / 待验证**（不得归因为复权尺度或上游修订，除非后续一手证据）。

## 5. 已证实 / 已推翻 / 待验证

### 已证实（限本轮样本边界）

- 周线来源 A 在 125 个随机周（5 票 ×25）与上游在预设容差内逐字段一致：125/125 双侧存在、125/125 `trade_date` 精确一致、0 越界单元；OHLC/volume 最大差 0，amount ≤0.0182 万元，turnover_rate ≤0.001 百分点，change_percent ≤0.0001 百分点。
- 60 分钟线窗口内 1,168 个有 bar 股票-日全部恰有 4 个标准收盘时刻 bar（0 缺失/意外/重复/非法）；25 点 ×4 项 500 个开收盘值精确差 0。
- 停牌日上游 60 分钟至少存在 0 行（`300245` `20260428`、`600187` `20260430`，日线 `tradestatus=0`）与返回 bar（`#346 P8` `sh.603359` 4 根全 0 行、`2026-12-17 15:00` 0.5 价零量 bar）两种形态；#346 观测有效。
- `qstock_test_qfq.stock_daily_qfq` 止于 `20261204`，`20261207–20261221` 11 个交易日在分钟派生被门禁跳过并披露 `daily_qfq_missing`。
- 上游 60 分钟窗口单票 1 页（932–936 行，≤2000 行）。

### 已推翻（原命题过度推广）

- 「停牌日上游恒返回 4 根全 0 行，不存在停牌无行缺口；因此每交易日（含停牌）恒 4 根可作为硬完备判据」这一由 `#346` 单样本外推的普遍命题（涉及 spec #354 §2.4/§6、ADR 0030、数据字典、CLI 手册、CONTEXT 词条）。已改为双形态判据：有 bar 交易日 4 个标准收盘时刻；经日线 `tradestatus=0` 确认的 0 行停牌日不计缺口并单列 `suspended_no_row_days`；停牌日有 bar 照常校验，部分/错误 bar 不豁免。回填 `validate_qfq_payload` 的 `frequency='60'` 校验按有 bar 日的标准后缀+分页完整性，不按窗口日历要求停牌日必须有行。

### 待验证（不得写成已验证结论）

- 停牌日双形态（0 行 vs 返回 bar）的触发条件、品种/时点分布比例；本样本停牌日只出现 0 行（2/2），#346 只出现返回 4 根（单票四日），两者样本量均极小。
- `300245` 10:30 分钟 `open` 与日线 raw `open` 偶发 0.01–0.02 元差的原因（2 天样本：`20260826`、`20261210`；raw-vs-raw，未定性）。
- 其他年份 / 其他股票的假期周上游周线表现：`000686` 的跨年假期周缺行与 OHLC/量区间混拼只对该票原始响应逐字段证实；其余 4 票仅确认 764 vs 763 计数差。
- 半周/假期周上游周线 `date` 的一般规则；周五 20:00 前请求当周周线是否被拒。
- 上游长期可用性、限流参数、全市场性能（本轮单次会话样本不外推）。

## 6. 工件键说明与复验提示

- `2026-12-22-minute-weekly-verify-354-artifact.json`：
  - `probe1`：`api_ok=true, passed=true, sampled_total=125, weeks_all_fields_within_tol=125, out_of_tolerance_cells_total=0, trade_date_exact_matches_of_125=125`；逐票 `stocks[]` 含 `local_weeks=764, upstream_rows=763, pages=1, max_abs_diff_in_sample`。
  - `probe2` 与 `run2_probe2` 内容相同（同一轮成功的第（2）项结果分别挂两键）。其顶层 `minute60_all_complete=false`、`passed=false` 是**脚本用严格「234 日 ×4 根」日历判据**把 2 个停牌日 0 行计为缺日所致；这不是开收盘值对拍失败（`raw_open_mismatches_of_125=0`、`raw_close_mismatches_of_125=0`、`qfq_open_mismatches_of_125=0`、`qfq_close_mismatches_of_125=0`，逐票 `sample25_stats` 全部 `max_*_diff=0`）。真实含义以本报告 §4.2/§4.3 与各票 `completeness_vs_calendar.missing_days`（`300245`=`20260428`、`600187`=`20260430`，其余 `[]`）为准。
  - `derive_summary` 记录各自 `derived_rows`、`skipped_reason_counts.daily_qfq_missing=11`、`anchor=20261201`。
  - `lease_before` / `lease_after` / `run2_lease_and_budget` / `run1_note` 记录租约与预算计数（见 §1）。
- `2026-12-22-weekly-000686-2014-2015-upstream-354.json`：`000686` 在 `20141205`、`20141212`、`20141219`、`20141226`、`20150109`、`20150116`、`20150123`、`20150130` 的上游周线行（顺序即上游返回顺序；`20141226` 后直接 `20150109`）。
