# 2026-12-25 baostock 指数 60 分钟线最小只读探针（#438，T10P，父 Spec #431）

- 日期/执行时间：2026-12-25（Asia/Shanghai）；`started_at=2026-12-25T06:44:14+08:00`、`finished_at=2026-12-25T06:44:20+08:00`（纯真实上游阶段；含本地 fake 预检与只读对拍的会话在 06:44 前后）。
- 目的：按 #431 Spec §4.3/§9 T10P 与 ADR 0036 做**最小只读探针**：验证 baostock 指数 60 分钟线的可得性、返回字段、每交易日 4 根标准收盘时刻、根数、成交量/额单位，并尽量与 `index_daily` 对拍；不写业务表、不改产品代码、不进入 T11。
- **用户授权（原文）**：当被询问「T10P（#438）baostock 指数 60 分钟线最小只读探针需按 ADR 0019 持有实例租约：≤1 login + ≤9 query + ≤1 logout，只读不写库，结束 release。是否授权现在 acquire 并执行？」用户回答：「授权执行只读探针」。
- 工作树/分支：`feat/438-index-minute60-probe`（基于 `spec/431-review-data-enhancement` `f1d2808`）。
- 脱敏工件：`docs/research/artifacts/2026-12-25-baostock-index-minute60-probe-438.json`（无密钥/Auth；lease `token_hash` 已打码；含本地 fake 预检、真实探针原始响应行/字段、租约与预算记录、只读对拍基线）。baostock 本身无 API key；本报告/工件不含任何会话敏感信息。

## 0. 结论先行

- **探针判定：失败——当轮可得性不符（9/9 次指数 60m 查询均为 `error_code=0` 成功但返回 0 行）**。因此无法取得任何指数 60 分钟 bar 行，后续的字段值、4 根标准时刻、根数、`volume`/`amount` 单位与 `index_daily` 数值对拍均**无法执行/未验证**。
- **处置：阻断 T11（`index_minute60` 实施票），要求 Spec 纠偏**（#431 Spec §4.3/§7/§8、ADR 0036 的指数 60m 入库前提）。在 T11 实施前，不得把 baostock 指数 60m「可得/4 根/含 volume/amount」写成已验证结论。
- **已证实的只是过程与空响应事实**：单会话 1 login + 9 串行 query + 1 logout、默认节流与 60s 超时、无重试/无致命错误、租约正常 acquire/release、预算增量 11；9 指数 20261224 请求均成功返回字段回显且 `raw_row_count=0`；`qstock_prod.index_daily` 同日 9 指数日线行存在（`source=tencent`），说明本地基线下该日为交易且有日线，但探针未拿到任何分钟 bar。
- **样本边界**：本轮仅 1 个查询日（`20261224`）、1 个单日窗口、9 个指数各 1 次请求、1 个会话；不代表长期可得性、限流、全市场性能，也不据此断言 baostock 永远不支持指数 60m（原因待下一轮授权诊断区分，见 §5）。

## 1. 执行条件、接口参数与样本

| 项 | 取值 |
| --- | --- |
| 接口 | baostock `query_history_k_data_plus`（中经 `BaostockApi.fetch_history` / `BaostockAdapter._call_api`，与仓库 runtime 同一路径） |
| `frequency` | `"60"` |
| `adjustflag` | `"3"`（指数无复权；与既有 `fetch_index_daily` 不复权及个股 60m raw 用法一致，按 ADR 0036） |
| `fields` | `date,time,code,open,high,low,close,volume,amount,adjustflag`（`baostock_adapter._MINUTE60_FIELDS`，10 列） |
| 请求窗口 | `start_date=end_date="2026-12-24"`（上游参数格式 `2026-12-24`；业务日 `20261224`） |
| 样本 | `MAJOR_INDICES` 9 指数：`000001` 上证指数、`399001` 深证成指、`399006` 创业板指、`000300` 沪深300、`000016` 上证50、`000905` 中证500、`000688` 科创50、`000852` 中证1000、`000680` 科创综指 |
| 代码映射 | 沿用 `fetch_index_daily`：`399xxx → sz.399xxx`，其余 `→ sh.{code}`（见工件 `index_code_mapping`） |
| 目标日依据 | 本地 `dates.is_trading_day("20261224")=True`（2026-12-24 周四）；探针执行于 2026-12-25 06:44（上海，已过既有研究所述前一日 20:00 60m 齐备时点）；`qstock_prod.index_daily` 最大日期 `20261224` 且 9 指数均有当日行 |
| 节流/超时/串行 | 默认 `ThrottlePolicy`（`algorithm=uniform_v1, min_ms=50, max_ms=888, seed=0`）；单请求 60s 超时；所有请求串行、同一进程实例复用单会话；未设置额外最低间隔或绕过策略 |
| 失败策略 | 未额外重试；`10001011`/`10001005` 致命零重试；观察到的 9 次均无上游错误码（无重登/翻页） |
| 写入边界 | 探针只读，不写任何业务表、无 DDL、不改产品代码、不改 `index_daily` 或其他表；`qstock_prod` 仅以只读会话执行 SELECT（见 §4） |

### 1.1 租约与预算证据（ADR 0019）

- **探针前**：`baostock-lock status` → `leased=false, lock_present=false, token_present=false, note="无 baostock 租约"`；预算（2026-12-25）`login 1 / logout 2 / query 26 / page 11 / total 40`（`warning=false, exhausted=false`）。
- **acquire（用户授权后显式租约）**：经运行时 `LeaseContext.create("cli", "probe438-index-minute60")` + `BaostockLease(identity=ctx.identity).acquire(...)`；`acquired_at=2026-12-25T06:44:14+08:00`，`owner=noasasme`，`entry=cli`，`pid=149501`，`instance_id=bf1270a5d6309c713bc1e48e70349b07`，`command="probe-438-index-minute60 (readonly, <=1 login + <=9 query + <=1 logout)"`，`reason` 含 #438 T10P 与用户授权原文；`token_hash` 已打码；acquire 后 `leased=true, lock_present=true, token_valid=true`。
- **会话关闭**：`BaostockApi.reset_instance()` 正常 logout（`cleanup_error=null`）。
- **release（正常释放，非 force）**：`released=true, forced=false, token_removed=true`，`note="当前实例的 baostock 租约已释放"`；无 `release_error`。
- **探针后**：`leased=false, lock_present=false, token_present=false, token_valid=false`；最终状态确认无租约残留。
- **协议动作数**：动作观察器记录 `login=1 / query=9 / logout=1`（无 `page`，无重试/重登）；预算日增量 `login +1 / logout +1 / query +9 / page +0 / total +11`；预算从 total 40 → 51（`login 2 / logout 3 / query 35 / page 11`），远低于 45,000 警告线/50,000 停止线。实际动作数 ≤ 授权上限（≤1 login + ≤9 query + ≤1 logout）。

### 1.2 本地 fake / 只读预检（发真实请求前）

为确认请求字段、映射与时刻判据，不消耗真实上游动作，先以 fake client + 临时 `QSTOCK_BAOSTOCK_LOCK_DIR`（不触真实预算文件、不联网）走 `BaostockApi.fetch_history`：

- 断言通过：`fields == "date,time,code,open,high,low,close,volume,amount,adjustflag"`；`frequency="60"`；`adjustflag="3"`；`start_date=end_date="2026-12-24"`；1 login + 1 query + 1 logout。
- 映射与判据：`map_minute60_rows` 将 17 位 `time` 原串保留为 `bar_time`、由前 8 位派生 `trade_date`，4 根标准后缀 `103000000/113000000/140000000/150000000` 判据 `classify_minute60_bar_times` 无缺失/异常；`volume` 原样透传、`amount` 按 `_wan` ÷10000 映射为万元；9 指数 baostock 码映射齐备。
- 该预检只证明**请求构造/本地映射**符合现有契约，不证明上游有数据（真实结果见 §3）。

## 2. 真实上游探针结果（9 指数，`20261224`）

- 9/9 次查询 `status=ok`（无 `error_code`/异常），每次 `pages=1`；上游返回字段列表为请求的 10 列（`date, time, code, open, high, low, close, volume, amount, adjustflag`），但**每一列非空计数均为 0**，即 **`raw_rows=[]`、0 行**（`raw_row_count=0`，见工件 `query_results[*]`）。因无行，未观测到任何 `adjustflag` 行值、`bar_time` 或价格/量额值。
- 逐指数结果：

| 指数代码 | 名称 | baostock 代码 | 状态 | pages | 返回行数 | 耗时(s) |
| --- | --- | --- | --- | ---: | ---: | ---: |
| 000001 | 上证指数 | sh.000001 | ok | 1 | **0** | 1.3733 |
| 399001 | 深证成指 | sz.399001 | ok | 1 | **0** | 0.6174 |
| 399006 | 创业板指 | sz.399006 | ok | 1 | **0** | 0.2175 |
| 000300 | 沪深300 | sh.000300 | ok | 1 | **0** | 0.9758 |
| 000016 | 上证50 | sh.000016 | ok | 1 | **0** | 0.4126 |
| 000905 | 中证500 | sh.000905 | ok | 1 | **0** | 0.5934 |
| 000688 | 科创50 | sh.000688 | ok | 1 | **0** | 0.3070 |
| 000852 | 中证1000 | sh.000852 | ok | 1 | **0** | 0.4096 |
| 000680 | 科创综指 | sh.000680 | ok | 1 | **0** | 1.1265 |

- 由此：**可得性不成立**（针对 20261224 当轮 9 指数样本）；**4 根标准时刻/17 位 `bar_time`/每日根数/字段实际值/成交量与成交额单位**均**无法验证**（不是「已验证为空字段」，而是没有行可供观察；返回字段名仅为响应元数据回显）。
- 无上游报错码（无 `10001011`、`10004015` 等错误可记录）；该空响应形态只能记为「成功但 0 行」，不推断为错误。

## 3. `index_daily` 对拍

- 本地 PostgreSQL：`127.0.0.1:5432` 不可达（connection refused）；同一主机 `127.0.0.1:5433` 可达，包含 `qstock_prod`。本次只读连接到 `qstock_prod`（`psycopg2`，`transaction_read_only=on`，仅 `SELECT`，无 INSERT/UPDATE/DELETE/DDL，零业务写入）。
- **基线事实**：`qstock_prod.index_daily` `max(trade_date)=20261224`、总行数 46,531；`trade_date='20261224'` 上 9 指数各 1 行（`source=tencent`）。基线值（`open / close / volume / amount`，库内 amount 万元、volume 股）：

| 指数 | open | close | volume | amount |
| --- | ---: | ---: | ---: | ---: |
| 000001 | 3578.35 | 3583.72 | 38076557500 | 54036917.88 |
| 399001 | 10480.32 | 10478.06 | 47544457300 | 65790113.49 |
| 399006 | 2238.53 | 2238.04 | 13376537300 | 29755662.61 |
| 000300 | 3933.5 | 3929.5 | 12737079700 | 31102587.94 |
| 000016 | 2762.13 | 2759.22 | 2876622900 | 8723062.8 |
| 000905 | 6396.54 | 6411.65 | 12249133900 | 19593879.73 |
| 000688 | 1249.4 | 1263.06 | 929919200 | 7307025.91 |
| 000852 | 6016.34 | 6064.37 | 16963568300 | 25097985.26 |
| 000680 | 1441.57 | 1459.62 | 3586782700 | 18434986.51 |

- **对拍结论：未执行/不可执行（不是通过，也不是环境阻断）**。原因：探针未获得任何 60 分钟 bar（9/9 指数 0 行），因此首根 `open`/末根 `close`、`Σ4 bar.volume`/`Σ4 bar.amount` 无分子可比；**没有用日线值自对自或编造差值**。`index_daily` 基线读取成功仅证明本地对拍基线存在且目标日有数据，不构成 60m 对拍证据。对拍状态在工件中标为 `bar_vs_daily_value_compare="not_executable_zero_bars"`、`daily_compare_all_within_target=null`。

## 4. 已证实 / 未证实 / 阻断（严格区分）

### 已证实（限本轮样本/环境）

- 按 ADR 0019 显式 acquire 租约后单会话串行执行：1 login + 9 query + 1 logout，0 page，0 重试/0 错误码，默认节流 50–888ms、60s 超时；预算增量 11（40→51），租约正常 release 且最终 `leased=false`。
- 9/9 指数在 `frequency=60, adjustflag=3, start=end=2026-12-24` 请求下，baostock 均返回成功响应（字段列表回显 10 列、`pages=1`）但**零数据行**。
- 目标日 20261224 本地交易日历判定为交易日，且 `qstock_prod.index_daily` 9 指数当日行存在（`tencent`）；因此零行不能归因于「本地不存在该交易日」。
- 未写业务表、未 DDL、未改产品代码；只读连接 `qstock_prod` 且 `transaction_read_only=on`。

### 未证实 / 待验证（不得写成已验证）

- baostock 指数 60m 的行级字段是否真实包含 `volume`/`amount` 及其是否可空/恒 NULL；`adjustflag` 行值；交易所/上游对 60m 复权参数的约束。
- 每交易日是否恒 4 根标准收盘时刻 `10:30/11:30/14:00/15:00`、`time` 是否为 17 位原串、停牌/缺失形态（指数无停牌豁免的假设未获行级验证）。
- `volume` 单位（股 vs 手）与 `amount` 单位（元 vs 万元）的实际量级线索。
- 与 `index_daily` 的开/收/量/额对拍（分子缺失，未执行）。
- 零行的原因：无法在本次 ≤9 query 授权内区分（a）baostock 对指数 60m 不提供数据/不支持该品种频率、（b）仅 `20261224` 该日暂无/缺数据、（c）单日窗口或 10 列字段组合等请求形态问题；需下一轮用户授权的最小诊断探针（例如更早已知交易日、单指数/减字段、必要时扩大窗口）确认。

### 阻断

- **T11（`index_minute60` 实施）阻断**：T10P 的可得性证据不成立，且字段/时刻/根数/单位/对拍均未完成；不得按「baostock 指数 60m 已证实可得」进入 T11。
- **要求 Spec 纠偏**：按 #431 Spec §4.3 T10P 与 §7/§8 的记录，重新评估指数 60m 数据源/实施前提（例如在 Spec 中写入本轮失败证据、将指数 60m 实施继续阻断并另立诊断/替代源决策票，或调整 `index_minute60` 范围与验收前提）。在纠偏前不关闭 T10P、不新建/推进 T11。

## 5. 工件、复验与边界声明

- 完整脱敏工件：`docs/research/artifacts/2026-12-25-baostock-index-minute60-probe-438.json`，含：
  - `policy`/`sample_indices`/`user_authorization`/`branch`/`base_commit`；
  - `preflight_local_fake`（fake 预检请求、字段、4 根映射/分类与断言）；
  - `lease_before`/`lease_acquire`/`lease_after_acquire_status`/`lease_release`/`lease_after`（租约证据，`token_hash` 已打码）；
  - `actions_observed`/`action_counts_observed`/`budget_before`/`budget_after`/`budget_delta`（动作与预算）；
  - `query_results`（9 指数逐项字段、空 `raw_rows`、页面、耗时、字段非空计数）；
  - `daily_source`/`comparisons`（`qstock_prod` 只读基线行与 `daily_row`；`exactly_4_standard_bars=false` 因 0 行）；
  - `assessment`/`verdict`（`probe_outcome="failed_availability_zero_rows"`、`bar_vs_daily_value_compare="not_executable_zero_bars"`、`blocks_T11=true`、`requires_spec_correction=true`）。
- 本轮单会话单日单轮样本仅代表当次执行；不推断长期可用性、长期 TPS/最小间隔、并发上限或全市场性能；不因本报告改动产品代码/配置/业务库。

---

## 6. 补记（2026-12-25，官方文档确证根因 / Spec 纠偏输入）

- 用户于 2026-12-25 提供 baostock 官方指数数据文档：https://baostock.com/mainContent?file=indexData.md ，明确说明「指数未提供分钟线数据」。
- 与第 2 节实测（9/9 指数 `frequency=60` 查询 `status=ok` 但 0 行）一致：零行根因不是单日缺失或请求形态，而是 baostock 不提供指数分钟线数据；第 4 节「零行原因待下一轮探针区分」一项据此关闭。
- 本轮探针的动作/租约/预算/只读事实与工件继续有效、不改写；被推翻的是「baostock 指数 60m 可得/可入库」这一实施前提。
- T11 `index_minute60` 不得基于 baostock 实施；在替代源（需新研究/ADR/用户决策）或从本 Spec 移除范围（需用户决策）拍板前，#445/#446/#447/#448 保持阻断/OPEN；不把任何未验证字段/时刻/单位写成已验证。
