# 数据库字典

本字典回答五个问题：这张表是什么、从哪里来、谁在读、按什么日期查询、以后如何重新取得或重算。迁移真源以 `src/qstock_cli/sql/` 为准；`scripts/qstock_schema.sql` 是由其生成的空库安装快照，二者通过空库 catalog 对比保持一致。本文件不复制整段 DDL。

> **职责与配置时点（2026-12-16 #238/#239）**：CLI 是唯一市场数据写方；当前 MCP 恰好 21 工具（#294 票 A 新增 `query_amount_rank` 全市场按日成交额排行；#434 新增 `query_financials`/`query_weekly_qfq`；#440 新增只读 `query_overseas_daily`；#443/T9 新增只读 `query_consensus_forecast`/`query_stock_fund_flow`；#446/T12 新增只读 `query_index_minute60`/`query_minute60_qfq` 指数与个股 60 分钟线），只做市场查询、资讯/结论指定读写与无 PostgreSQL 写入透传，已退出四个旧写工具（核心 `tools_*` 保留供 CLI 调用）。CLI 当前仍为 39 个命令（`index --frequency 60` 是既有命令参数）；`sw-dict`/`sw-meta` 写路径显式执行 `ensure_schema`。轻量初始化固定为 `qstock-scheduler init`，其他现役 CLI 固定入口保留自身幂等 schema 保障，存量库迁移只经 CLI；MCP 工具不隐式执行 `ensure_schema`。市场采集与派生只经 CLI。MCP 的 18 个 DB 工具只读受限账号 `MCP_PG_DSN`（缺失返回统一配置错误，不回退 `PG_DSN`），CLI/核心默认 `PG_DSN`；受限角色与验证见 `docs/mcp-pg-role.md`，生产授权未执行。空库 schema 初始化使用生成型 `scripts/qstock_schema.sql`，存量库迁移仍只经 CLI。

> **因子域零 PG 存储边界（Spec #459，ADR 0040；T1–T11 代码已交付，外部生产 staging 采集与正式生产主验收未执行）**：独立因子域（`qstock_factor` / `qstock-factor`）的因子值、风格载荷快照、Factor Set 清单、研究报告与组合回测明细全部落仓库工作区外的本地 Parquet/JSON 工件库（`<store_root>`），**不写入 PG 业务表**，也不写 `conclusions` 或 `collection_log`（含方法论 skill `factor-selection`）。外部 raw/财报/市值/指数权重等事实先由外部数据获取侧经只读导出与 staging 冻结为带 `manifest.json` 和逐文件 SHA256 的「因子输入快照」（契约见 [factor-input-snapshot-contract.md](factor-input-snapshot-contract.md)），因子域运行期只读该快照、零 PG 连接。因子域首版不新增、不修改任何 PostgreSQL 表或 DDL，因此本字典不收录因子值大表。

## 1. 阅读约定

### 1.1 现役表与历史证据分开

- 本字典只列 active schema 的现役表及其写方、读方和存储方式。#234 的新库不再创建已退出价格模型表；既有数据库中的历史对象由 #221 的备份/恢复边界处理，不列入现役表清单。`restore-backup` / `restore-verify` 对 40 张现役表只读生成表定义与抽样哈希，并在空目标库恢复后复核；完整备份同时保留历史对象，不把它们重新纳入现役读写路径。
- 历史研究报告和 `files/` 工件可以记录旧对象与旧命令，但只作发生时点的证据，不构成当前读写路径。
- 数据是否完整、某日是否可复盘，不在本字典中判断；完备等级和水位归 `data-status` 地图 #174。

### 1.2 表级只分四类

| 分类 | 含义 |
| --- | --- |
| **原始事实** | 外部证券、披露、资讯或参考体系产生并由本地保存的业务事实。表内可以含本地计算列。 |
| **派生结果** | 由本地事实按确定规则计算的结果，必须说明输入、窗口和陈旧行处理。 |
| **业务产物** | agent 或分析流程生成的结论性内容，不能从证券上游重新取得。 |
| **系统记录** | 描述采集、重建、切换等本地过程或控制状态的信息。 |

`归档` 是生命周期状态，不是第五种数据类别。

### 1.3 字段来源与表级分类正交

| 标记 | 含义 |
| --- | --- |
| **U** | 上游原值；单位换算和代码归一化不改变其来源。 |
| **UD** | 上游已经计算或分类的发布口径，例如 PE、题材和排行榜。它是上游事实，不是更底层的原子观测。 |
| **L** | 本项目从其他字段或表计算、复制或派生。 |
| **M** | 本地来源、审计时间、pending、控制状态等元数据。 |

表级标为“原始事实”不表示所有列都是原子值。混合表必须看字段说明。

### 1.4 获取能力与验证证据分开

每表使用以下获取方式，不再用 R1–R5 给数据本身贴标签：

- **按业务日期重取**：上游提供日期或事件寻址；仍须记录覆盖范围和修订条件。
- **仅取当前**：只能取得执行时的当前清单、快照、搜索或累计排行。
- **本地重算**：固定完整输入、代码/种子版本和陈旧行策略后可重建。
- **只能备份恢复**：精确历史是本地运行证据、控制状态、业务产物或归档整体。

“代码存在历史入口”和“已经做过同口径重取验证”是两件事。速查表中的“未专项验证”表示本次字典工作没有执行该表的同日期重取或生产重放；既有单元测试和上游调研仍按其各自样本有效，不能外推长期一致性。

## 2. 日期轴、来源与单位

### 2.1 日期轴不能互换

| 日期 | 含义 |
| --- | --- |
| `trade_date` | 行情、榜单或结论所针对的业务交易日，不一定是物理写入日。 |
| `ex_date` | 复权事件的除权日。 |
| `effective_date` | 行业成分归属的生效日；point-in-time 查询取不晚于目标日的最新行。 |
| `fetch_date` | 当前累计榜的本地快照日期，不能当作历史 `trade_date`。 |
| `publish_time` | 资讯发布时间。 |
| `fetched_at` | 资讯入库抓取时间。 |
| `created_at / updated_at` | 本地写入或修订时间。 |
| `report_period` | 报告期末日 `yyyymmdd`（三张财务事实表，由上游 `period_end_ms` 按 Asia/Shanghai 折算）；同表的 `report_date_ms` 是披露日毫秒戳原值、`period_end_ms` 是报告期末毫秒戳原值，都不是「交易日」。 |

### 2.2 来源有三个层级

- **行级 `source`**：可以归属该行，但唯一键通常不含 source，同键复核可能覆盖旧来源。
- **采集台账 `collection_log.source`**：归属一次采集动作，不能自动回填所有历史行。
- **没有来源列**：不能从其他表或单条台账猜整表来源。

### 2.3 单位与空值

- 库内金额统一为**万元**，`volume` 统一为**股**；基本面透传不规格化，见 ADR 0006、0008。**例外（ADR 0038）**：`overseas_daily` 保留上游原币价格（美股个股/ETF 为美元原价、指数为点位，不换算人民币）；`amount` 为**万美元**（上游美元成交额 ÷10000，遵循 ADR 0006 的万元单位、币种仍为 USD），不是人民币金额；`volume` 仍为股。
- 上游不提供的字段保持 `NULL`。停牌、无事件、非交易日、未发布、未采集和采集失败是不同语义。
- 业务键 upsert 只保证同键不重复，不保证整日集合完整，也不保证消失行被清理。

### 2.4 外部只读消费契约（#498/#500）

外部消费方（Vibe-Trading）经独立只读角色 `vibe_qstock_ro` 直读 `qstock_prod` 白名单表（14 张：日线/周线、60 分钟、指数与板块、主数据/台账；财务三表、新闻结论与非目标表不授）。授权脚本 `scripts/vibe_qstock_ro.sql` 仅由管理员手动执行、不在 `ensure_schema` 重放范围；执行手册、白名单、代码/日期格式、`amount` 万元与 `volume` 股单位、停牌双形态、qfq 重锚与分钟 qfq 因子滞后注意事项、新鲜度判定见 **[外部只读消费契约](vibe-qstock-read-contract.md)**。

## 3. 全表速查

| 表 | 分类 | 日期轴 | 获取方式 | 一致性验证 |
| --- | --- | --- | --- | --- |
| `index_daily` | 原始事实（混合） | `trade_date` | 按日期重取，T+0/补抓可修订 | 未专项验证 |
| `index_minute60` | 原始事实（指数不复权 60 分钟线；新浪主源/腾讯回退） | `trade_date` + 17 位 `bar_time`（4 根标准收盘时刻 `103000000/113000000/140000000/150000000`） | `index --frequency 60` 区间/单日补抓（窗口 `20260101` 起）；`close` 非核心 section `index_minute60`（20:30 批，20:30 前当日缺记 `no_data_for_date`）；Sina→Tencent 显式回退，无参考日期不落行 | 2026-12-25/26 最小只读探针（9 指数新浪、腾讯 2 只样本；399001 新浪量额异常改走腾讯且 `amount=NULL`）；长期/全量/20:30 待验证；fake+隔离 PG 测试 |
| `market_indices` | 原始事实（混合） | `trade_date` | 当日 current 截面；close 显式已收盘历史单日可按上游行级行情日期验证重取（其他入口仍仅取当前） | 未专项验证 |
| `market_snapshot` | 原始事实（混合） | `trade_date` | 仅取当前 | 未专项验证 |
| `overseas_daily` | 原始事实（仅正式收盘、不复权；固定 23 只） | `trade_date`（美股交易日 `yyyymmdd`，上游 `f25`/日 K `d` 自证） | 缺省最新已收盘日：1 次新浪批量报价 + 逐标的日 K 交叉核对；`--date`/`--start --end`：逐标的新浪日 K 全历史过滤；`daily_k → quote` 允许升级，`quote → daily_k` 禁止降级 | 2026-12-24 单轮探针（23/23 标的日 K 与报价均返回、末日 2026-12-23；长期限流/TPS 与完整历史深度**待验证**）；离线 adapter/core fake + 隔离 PG 测试 |
| `stock_daily_raw` | 原始事实（混合） | `trade_date` | 常规按日期重取、允许修订；人工生产重置后不补冻结截止日前历史，只追赶冻结后缺口并持续积累 | #218/#219 已验证冻结后追赶边界 |
| `stock_daily_qfq` | 上游响应归档（含隔离行）+ 事件驱动派生读模型 | `trade_date` | 初始化/人工刷新按单票完整窗口重取；日常 raw_identity 与事件重锚；人工生产重置后由 #218 导入 #223 冻结产物并追赶冻结后缺口 | #210/#212/#214 fake + 测试库；#214 单票 171 天真实短窗；#211/#226 已完成 qstock_test_qfq 全市场响应归档与混合隔离验收；#227/#217 干净库三日增量与 18 事件硬验收通过；#218 已在 qstock_prod 导入并追赶至 20261211，pending 为 0；#219 已完成只读切读验收 |
| `stock_qfq_event` | 原始事实（混合，含本地重锚判据） | `ex_date` | 每次事件按单票历史重取 fore；本地只保存前向事件；生产重置保留审计 | #212 fake + 测试库；#218 已在 qstock_prod 登记 44 条冻结后事件；#219 已完成只读切读验收 |
| `qfq_backfill_commit` | 系统记录（提交台账） | 无业务日期轴；按 run_id + stock_code + frequency | 只能备份恢复；重跑不改历史台账；人工生产重置导出后清空且禁止旧 resume | 未专项验证 |
| `stock_minute60_raw` | 原始事实（能力降级：无来源列恒 NULL） | `trade_date`（由 `bar_time` 前 8 位派生）+ `bar_time`（17 位上游 `time` 原串，bar 收盘时刻） | 按票逐票重取（窗口 `20260101` 起；停牌日上游存在 0 行或返回 bar（如 4 根全 0 行）双形态，#372/#346 实测）；无全市场批量接口 | 未专项验证（#346 单轮探针 + #372 抽样 + fake/测试库） |
| `stock_minute60_qfq` | 前复权读模型（上游 `adjustflag=2` 初始化 + 事件重锚；#451） | `trade_date` + `bar_time` | 上游前复权整窗重取（与 `stock_minute60_raw` 同事务，`value_origin=upstream_qfq`）；前向事件本地重锚；不读日线价格表 | 2026-12-26 #451 探针 2 票×15 日：15:00 bar close 与 `stock_daily_qfq.close` 精确一致；全市场执行中 |
| `stock_weekly_qfq` | 派生结果（全本地自算 `local_derived`；混合/pending 不派生并披露） | `trade_date` = 该周最后一个有日线行的交易日 | 全本地重算（日线增量周末最后交易日写本周；事件重锚后重算已完成历史周；`qfq-refresh`/`qfq-catchup` 全本地重算），0 上游请求 | 由日线事实确定重算（不依赖上游周线） |
| `market_boards` | 原始事实（混合，含留档） | `trade_date` | trend 按日期重取；current 仅取当前 | 未专项验证 |
| `zt_pool` | 原始事实（混合） | `trade_date` | 可按日期重取（限官方三池接口「今日 −1 年」滚动窗口，窗口外不能重采）；深史待验证 | 限定样本，见明细 |
| `hot_pool` | 原始事实（混合） | `snap_date`（采集时刻的上海自然日，**不是交易日**） | 不可重取过去时点（当前榜无历史端点；执行过才有行，跨日不可回填） | 离线 fixture（手写自一手调研字段形状）+ 真实 PG 测试库；未做真实上游采集 |
| `abnormal_monitor` | 原始事实（混合：交易所认定 O1 + 平台归类 O3） | `monitor_start_date`（监控起始日，上海自然日；`end_date` 可空） | 按 `state`（current / history）重取并按业务键 upsert（不删行；上游保留多久只能实测） | 离线 fixture + 真实 PG 测试库 + 2026-12-20 隔离测试库真实上游两轮（`current` 13 行/1 页、`history` 757 行/26 页，最早起始日 20230309）；**单轮样本** |
| `income_statement` | 原始事实（同花顺官方利润表） | `report_period`（报告期末日）+ `report_type` | 可按 `--codes` 重取（`-batch`、`limit` 1..20 期）；重跑按业务键覆盖 | 一手探针回源 12 列对上（2026-12-20 600519 单票样本）；未做全量对拍 |
| `balance_sheet` | 原始事实（同花顺官方资产负债表） | `report_period` + `report_type` | 同上 | 一手探针回源 7 列对上（同批样本）；未做全量对拍 |
| `cash_flow_statement` | 原始事实（同花顺官方现金流量表） | `report_period` + `report_type` | 同上 | 一手探针回源 6 列对上（同批样本）；未做全量对拍 |
| `stock_notice` | 原始事实（O1 公告列表元数据 + 原文链接） | `notice_date`（上游 `date` 原值 `yyyy-mm-dd`）+ `publish_time`（上游 `time` 换算；`publish_ts` 为同值 epoch 秒原值） | 按票重取（`thscode` 必填 → **只有重点池内能取**；上游翻页深度未验证）；增量靠每票游标 `stock_notice_cursor` | 离线 fixture（按 2026-12-20 探针字段形状手写）+ 真实 PG 测试库；隔离库真实上游样本见明细 |
| `stock_notice_cursor` | 系统记录（每票增量游标） | 无业务日期轴；按 `thscode` | 只能备份恢复；本地运行史，上游无端点 | 未专项验证 |
| `stock_notice_pool` | 派生结果（每次运行的重点池快照） | `pool_date`（池计算目标交易日 `yyyymmdd`） | 本地四表并集重算（`--date` 可复算历史池） | 未专项验证 |
| `consensus_forecast` | 原始事实（妙想 mx-data 规格化落库，含本地 `as_of_date`/`query_version`/`fetched_at` 元数据） | `as_of_date`（上游 `headName` 中 ≤ 采集日的最大日期 `yyyymmdd`） | 仅当日窄池按 TTL 重取（`mx-consensus` / close `mx_consensus`；不开放历史 `--date`/p4 回填） | 离线 fake `MxClient` fixture + 隔离 PG；T7P 单轮模板探针（2026-12-25）；**无生产采集** |
| `stock_fund_flow` | 原始事实（妙想 mx-data 规格化落库，含本地 `reason`/`as_of_ts`/`fetched_at` 元数据） | `trade_date`（= 采集日 `yyyymmdd`；只落当日截面） | 仅当日窄池触发子集重取（`mx-flow` / close `mx_flow`；不开放历史 `--date`/p4 回读） | 离线 fake `MxClient` fixture + 隔离 PG；#420 单样本（15:30）；**20:30 未验证** |
| `auction_snapshot` | 原始事实（混合） | `trade_date`（**本地交易日历判定**，不是响应时间） | 不可重取过去时点（竞价只在时点可读；跑过的交易日才有行，未跑不可回填） | 离线 fixture（取自一次真实只读探针响应）+ 真实 PG 测试库；全市场 55+ 请求轮次未实跑 |
| `strong_stocks` | 派生结果 | `trade_date` | 本地重算 | #215/#216 fake + 测试库；#224 测试库机检/抽样通过；#218 已在 qstock_prod 完成生产重放与机检/抽样；#219 已完成只读切读验收 |
| `ipo_calendar` | 原始事实（唯一源 fuyao） | `subscription_date`（申购日，主轴）+ `listing_date`（上市日，可空） | **按天采即积累；过去的新股日历不可回补**（上游只给当前 2 market × 3 status 的日历） | 离线 fixture（手写自一手实测字段形状）+ 真实 PG 测试库；未做历史回补 |
| `sw_board_valuation` | 原始事实（UD 为主） | `trade_date` | 按日期重取，T+1 修订口径 | 未专项验证 |
| `sw_industry_meta` | 原始事实（参考种子） | 无业务日期轴 | 固定种子本地重放 | 未做生产重放 |
| `sw_industry_class` | 原始事实（含 `em` 留档） | `effective_date` | 固定文件重放；在线文件仅当前版本 | 未做生产重放 |
| `lhb_basic` | 原始事实 + L 汇总列 | `trade_date` | 按日期重取，源/详情覆盖有边界 | 未专项验证 |
| `lhb_stock_detail` | 原始事实 + L 兼容列 | `trade_date` | 按日期重取，受市场覆盖影响 | 未专项验证 |
| `lhb_stock_statistic` | 派生结果 | `trade_date` | 本地重算 | 未做生产重放 |
| `lhb_yyb_capital` | 原始事实（上游累计排行，当前快照） | `trade_date`（快照归属交易日）+ `fetch_date`（实际抓取日） | 仅取当前；每个交易日一份快照（ADR 0023） | 未专项验证 |
| `lhb_yyb_most` | 原始事实（上游当前排行，当前快照） | `trade_date`（快照归属交易日）+ `fetch_date`（实际抓取日） | 仅取当前；每个交易日一份快照（ADR 0023） | 未专项验证 |
| `stock_list` | 原始事实（当前参考清单） | 无历史业务日期轴 | 仅取当前 | 未专项验证 |
| `news_items` | 原始事实 + 本地主体关联 | `publish_time` | 当前搜索；已存 raw 可再投影 | 未专项验证 |
| `conclusions` | 业务产物 | `trade_date` | 只能备份/原产物恢复 | 未专项验证 |
| `collection_log` | 系统记录 | `trade_date` + 起止时间 | 只能备份恢复 | 未专项验证 |

> **fuyao（同花顺官方数据服务）分级**（Spec [#300](https://github.com/daanZao/q_stock_skills/issues/300)、决策 ADR 0026、证据 `docs/research/2026-12-19-ths-fuyao-source-triage.md`）：A 替换候选 2 表（`stock_daily_raw`、`stock_list`）｜已替换 1 表（`zt_pool`）｜B 灾备 2 表（`index_daily`、`market_indices`）｜C 不可替换 18 表（#328 新增 `auction_snapshot` 为 fuyao 唯一源 C 本地事实，ADR 0026 分级原文未改写）。逐表依据见 §3.1，逐表明细的 **fuyao 分级** 行给出该表一句结论。
>
> **表数**：§3 速查与 §4 明细现列 **40 张现役表**——#300 的 23 表分级不含 #330 新建的 `abnormal_monitor`、#332 `ipo_calendar`、#331 三张财务事实表 `income_statement`/`balance_sheet`/`cash_flow_statement`、#329 三张公告表 `stock_notice`/`stock_notice_cursor`/`stock_notice_pool`、#328 `auction_snapshot`、#354/#362 三张多频率 K 线表 `stock_minute60_raw`/`stock_minute60_qfq`/`stock_weekly_qfq`（ADR 0030）、#436 `overseas_daily`（ADR 0038）、#442 两张妙想窄池表 `consensus_forecast`/`stock_fund_flow`（ADR 0037）与 #445/T11 `index_minute60`（ADR 0036/0039，见 §4.1，不分级）。

### 3.1 fuyao 分级依据（为何 A / B / C）

判据不是「哪个源更权威」，而是四项：**字段面逐列等价性、历史深度、口径差异、请求成本与未验证限流**。**C 不是「质量差」**，是下面四类理由之一拍定（ADR 0026 §2）。

| 级 / 理由 | 表 | 依据 |
| --- | --- | --- |
| **A 替换候选** | `stock_daily_raw`（有条件）、`stock_list` | 字段面等价或严格更全；换源前必须先有字段级对拍证据（V3/V4 未验证）。`stock_daily_raw` 六列无源、停牌无行 → D1 拍板**暂不换主源**；`stock_list` D2 拍板换（#311） |
| **已替换** | `zt_pool` | #269/#271 已换源 fuyao 官方 REST（ADR 0024）；池接口只「今日 −1 年」滚动窗口 |
| **B 灾备** | `index_daily`（仅近 5 个自然年窗口内）、`market_indices` | 能提供可用子集但受深度 / 字段硬边界；**只作显式 `--fallback fuyao` 降级、默认关闭、不进自动 fallback 链**，降级必须披露缺失字段（ADR 0026 §5） |
| **C 口径不同** | `stock_daily_qfq`、`market_boards`、`sw_board_valuation`、`sw_industry_class`、`lhb_basic`/`lhb_stock_detail`（主源）、`zt_pool` 旧源历史行 | 差额法 ≠ 乘数法（ADR 0021）；申万 ≠ 同花顺分类体系且 `market_boards` 唯一键不含 source；聚合口径不能冒充交易所原始披露；官方池含 ST 的口径变化不可「修正」旧行 |
| **C 深度不够** | `index_daily`（全历史）、交易日历、`zt_pool`/`lhb` 一年窗口外 | 指数历史仅近 5 个自然年滚动下界；龙虎榜/热榜/交易日历只一年内；A 股公开 K 线只有 `1d` |
| **C 字段面不够** | `market_snapshot`、`market_indices`（量比）、`stock_daily_raw`（六列） | 缺总/流通市值、换手率、振幅、量比、名称；量比无源；dump 缺 `preclose`/`amplitude`/`change_percent`/`change_amount`/`turnover_rate`/`tradestatus` |
| **C 本地事实 / 无端点** | `qfq_backfill_commit`、`collection_log`、`conclusions`、`strong_stocks`、`lhb_stock_statistic`、`hot_pool`、`auction_snapshot`、`abnormal_monitor`、`ipo_calendar`、`lhb_yyb_capital`、`lhb_yyb_most`、`sw_industry_meta`、`news_items` | 本地运行史、派生结果、业务产物、本地种子或不同产品；`hot_pool` 与 `auction_snapshot` 是 fuyao 唯一源（没有替换问题，但过去时点不可回补，竞价错过时点即无）；yyb 两榜无「当前累计榜」端点；`abnormal_monitor` 是 #330 新建的 fuyao 唯一源、`ipo_calendar` 是 #332 新建的 fuyao 唯一源（均未进 #300 的 23 表分级；`ipo_calendar` 按天采即积累、过去不可回补，`abnormal_monitor` 落「当时能取到的记录」、`pagination.total` 可为 null 不当完整集合）；`auction_snapshot` 是 #328 新建的 fuyao 唯一源（同样未进 #300 的 23 表分级；竞价只在时点可读、过去不可回补） |

非表数据面：`get_fundamentals` 的**财务 sections** 为 A（D3 拍板以同花顺为主，#312，须以新 section 名共存，透传契约见 ADR 0005/0022 §5）；**估值日序列**为 C（fuyao 只有 `valuations/snapshot` 最新）；**交易日历**为 C（深度）/ B（近一年校验）；**端内专用 13 端点不可用**——`capital-flow/*`、`high-frequency/*`、`chip-shape-*`、`turnover-prediction-snapshot`、`a-share-index/capital-flow/intraday`、`baseinfo/new-concepts`、`fund/etf-flow/*`、`futures/fundamentals/*`、`news/events/search`：官方文档有字段说明页，但 API Key 不赋予端内专用能力调用权限，分钟 K / tick / Level-2 / 港美股 / 研报原文不在公开范围。「文档里有端点」不等于「能接」。

> **#331 起的三张财务事实表**（`income_statement`/`balance_sheet`/`cash_flow_statement`）**不在 #300 的 23 表分级内**：它们是同花顺官方报表的**直接落库**（`source='fuyao'`、无第二承载源、可回源重取），不是「换源」问题；`financials/indicators` 仍**不落库**（O3）→ 见 §4.6。

未验证项（V1–V10；**单样本不外推、长期稳定性仍待验证，不得写成已验证结论**；证据 `docs/research/2026-12-20-fuyao-field-parity-302.md` §5）：**仍待验证**——限流秒限额/日额度/并发（V1）、dump 更新时点（V2）、`daily-k` 全量行数与 10 年起点（V3）、龙虎榜同日口径（V6）、复权因子公式（V8）、数据授权条款（V9）、错误码文档自相矛盾（V10）；**已证实（限单次样本）**——清单集合差（V4：2026-12-20 10:27 CST 一次 `limit=10000` 请求得 5,587 条、1 请求取尽，与库内 5,583 交集 5,580、仅同花顺 7、仅库内 3；集合随新股上市与 ST 变动逐日可能变化，长期稳定性与刷新时点仍待验证）、指数 5 年窗口下界行为（V7：2026-12-20 000300.SH 两次请求样本，越界 `start=2020-01-01` 返回 `code=1003` + `data=null`，**不是静默截断**；精确到日/秒的下界边界与其他 6 只/其他 `thscode` 形态待验证）；**部分证实（静态对照、零上游请求）**——`index_id` ↔ sections 映射（V5：24 个 `index_id` 分 5 能力块、块级与语义映射已定，三报表字段面严格超出 `profit`/`growth`；新浪摘要 80 指标的逐 `index_id` 覆盖率仍未验证）。

### 3.2 已落库数据中任何上游都重建不了的清单

下面这些**不是 fuyao 抢不走的，而是任何上游都重建不了**的：换源、重抓或覆盖都会造成永久丢失。它们的保护手段只有备份与恢复保真检查（`restore-backup` / `restore-verify`，#221，手册 [restore-acceptance-cli.md](restore-acceptance-cli.md)）——**不得为了换源而重抓或覆盖**。清单来自 Spec #300 与研究报告 §4；括号内数字是 2026-12-19 只读盘点的时点证据，不是永久定义。

- `collection_log`（append-only 运行史，故意非幂等）与 `qfq_backfill_commit`（run_id 绑定的提交台账）。
- `conclusions`（agent 业务产物，证券上游不会回来）。
- `hot_pool`（当前榜无历史端点，只有执行过的自然日有行，跨日不可回填）。
- `stock_notice_cursor`（每票增量水位只代表本库执行史）与 `stock_notice_pool`（每次运行按 `pool_date` 整日替换的重点池快照）——本地运行史/派生，上游无对应端点。
- `auction_snapshot`（开盘集合竞价只在竞价时点可读，上游无历史端点；只有跑过的交易日有行，错过即无、不可回补；同码行重跑覆盖、绝不删行）。
- `lhb_yyb_capital` / `lhb_yyb_most`（接口无日期参数、仅取当前累计榜，错过时点不可回补）。
- `market_snapshot` 与 `market_indices` 只能取得执行时刻的当前截面（盘点时 `market_snapshot` 只有 3 个交易日、`market_indices` 14 行）。
- `market_boards` 的 **current 行**（`source=NULL`，盘点时 20261218 的 155 行）：只代表采集时刻截面，与可按日期重取的 trend 行不同。
- `stock_list` 的历史版本（无业务日期轴，按 code upsert 不删除缺席代码，不能重建历史 Universe）。
- `stock_daily_qfq` 的 `upstream_qfq` 与 `local_reanchor` 行：是特定锚与重锚路径的产物，用 baostock 重抓会**重锚**（不是同一张表）。
- `stock_daily_raw` 的冻结边界（首行 20261207）与「2026-12 之前的重锚行在本库没有事件日账依据」（`stock_qfq_event` 只覆盖 20261207 起的事件日）。

### 3.3 多频率工件的归属（#354 / #367，ADR 0030）

「覆盖核验 / 事件抽样对账 / 恢复基线·备份·生产重置 / 直接交付 / 生产周线批量入口」五类工件对新频率（`frequency=60` 60 分钟线、`frequency=w` 周线）逐项拍板：要么扩展并测试，要么显式声明不支持并给理由，不留静默遗漏（#367）。#445/#446 起指数/个股 60m 已开只读 MCP 读面（`query_index_minute60`/`query_minute60_qfq`，白名单 34 张）；外部契约快照仍为 CLI 39 命令 / MCP 21 工具（`index --frequency 60` 是既有命令参数，不新增顶层命令）。

| 工件 | `60` 分钟线 | `w` 周线 | 决策、理由与入口 |
| --- | --- | --- | --- |
| `tools_coverage.py`（`COVERAGE_SECTIONS` / `coverage`） | **扩（可选子段 `stock_minute60`，并新增 `index_minute60`）** | **扩（可选子段 `stock_weekly`）** | `FREQUENCY_COVERAGE_SECTIONS=("stock_minute60","stock_weekly","index_minute60")`；**默认七段不变**（`COVERAGE_SECTIONS` 仍只含既有 7 段，不改默认输出与外部契约），需显式 `qstock-scheduler coverage --sections stock_minute60` / `stock_weekly` / `index_minute60`。60 分钟判据=**有 bar 交易日 4 根标准收盘时刻**；个股停牌日经日线 `stock_daily_qfq.tradestatus=0` 确认时允许 0 行、单列 `suspended_no_row_days`；指数无停牌豁免且逐日与 `index_daily` 对拍（`amount_missing_days` 披露腾讯回退行）。窗口早于 `20260101`（60 分钟）/ `20120101`（周线）→ `applicable=false`。本工具只在 CLI 侧，无 MCP 工具。 |
| `qfq_reconcile.py`（事件抽样对账 `reconcile_qfq_event`） | **不支持（显式 `not_applicable`）** | **不支持（显式 `not_applicable`）** | 入口新增关键字参数 `frequency="d"`（默认，日线口径与抽样日 `20150105`、容差、既有测试一字不变）。`frequency="60"`/`"w"` 零数据库、零上游请求，返回并写入 `status="not_applicable"` 工件（`requests=0`、`samples=[]`、`reason`）。理由：60 分钟固定抽样日 `20150105` 不在窗口（`20260101` 起），且 #451 起 60m 初始化虽来自上游 `adjustflag=2` 仍无独立第二来源对账基准；周线全本地自算由日线聚合派生、无独立第二来源（#380）。非法 `frequency` 返回 `error_kind="invalid_args"`。声明助手 `reconcile_frequency_scope()`。 |
| `qfq_restore_baseline.py` / `restore_acceptance.RESTORE_TABLE_KEYS` / `qfq_backup.py` / `scripts/qfq_production_reset.sql` | **部分扩 + 显式 not_supported**（见右列细项） | **部分扩 + 显式 not_supported**（见右列细项） | 恢复基线仍只覆盖日线三表（`frequency_scope="d"`，`frequency_not_supported` 列 `60`/`w`）；`restore-backup`/`restore-verify` 现役 40 表，`RESTORE_TABLE_KEYS` 含 `stock_minute60_raw`/`stock_minute60_qfq`/`stock_weekly_qfq`/`overseas_daily`/`index_minute60`；`qfq_backup.py` schema 2 覆盖 `60`=raw+qfq、`w`=周线；`scripts/qfq_production_reset.sql` 清 `stock_daily_raw, stock_daily_qfq, stock_minute60_qfq, stock_weekly_qfq, qfq_backfill_commit`，**保留 `stock_minute60_raw` 与 `index_minute60`**（独立于 qfq 模型，重置不清），保留 `stock_qfq_event`/`collection_log` 审计。 |
| `direct_delivery.py`（冻结直接交付族） | **不支持（`not_included`）** | **不支持（`not_included`）** | 冻结族 `_FAMILIES = {qfq, sw, zt_pool, reference}` **保持不变**（ADR 0021 §10 立场），不为新频率扩 `direct-export` / `direct-restore`；`NOT_INCLUDED_FREQUENCIES` 与 `frequency_delivery_scope()` 显式登记 `60`/`w` 不入族及理由（无历史冻结交付链；本期以下列固定 CLI + 全库 `restore-backup` 为交付形态），`run_direct_export(family="60"/"w")` 仍返回 `invalid_args`。 |
| 生产周线批量固定 CLI 入口（AGENTS 大变更/批量回补纪律） | 复用既有 `qfq-backfill --frequency 60` | `qfq-refresh --frequency w --all-market`（纯本地自算，0 上游 0 租约） | 不新增顶层子命令；`--all-market` 仅 `--frequency w`、与 `--code` 互斥、不支持 `--resume`、拒 `--backup-dir`（`backup_unsupported`）；`--include-upstream-weekly` 已废弃，显式传入退出码 2 报 `upstream_weekly_disabled`（0 上游、零写入）。周线全量本地重算不写 `qfq_backfill_commit` |

> **预检工件与窗口边界**：① `qfq-backfill --frequency 60` 的 `preflight.json` `write_tables` 与提交事务一致，完整列出 `stock_minute60_raw`、`stock_minute60_qfq`（同事务写入上游 qfq，#451）、`qfq_backfill_commit`、`collection_log` 四张写入表；`qfq_max_date` 读原始事实表 `stock_minute60_raw` 的最大日期作为回填水位。② 60 分钟线窗口 `20260101` 起；周线窗口 `20120101` 起；生产 `qfq-backfill --frequency 60`/`qfq-refresh --frequency 60` 的 `--start` 白名单仅 `20260101`（周线/d 仍 `20120101`/`20050101`）。

## 4. 逐表明细

### 4.1 个股、指数与复权

#### `index_daily`

- **含义/键**：9 个主要指数的发布点位日线，键 `(index_code, trade_date)`；不应用个股前复权模型，因此无 `adj`。指数自身的成分调整和除数修正属于指数编制规则，不能与个股复权混称。
- **角色**：长期历史、当日日终行情和分析窗口的事实源；目标 close 复盘的指数收盘、20/60 日窗口、相关性和量价均以此表为准。
- **何时写/来源**：init 建历史底座；`index` 按区间或当日补抓；morning 仅在尾行落后目标日时补抓；close 的 `index_daily` 面（#356）复用同一尾行缺失即补逻辑（`tools_morning._index_daily_part`，台账 section=`index_daily`）。当前链为腾讯 → baostock，已覆盖目标日的尾行会直接跳过，不保证 baostock 次晨复核。显式 `index --fallback fuyao`（默认关闭、不进自动链，ADR 0026 §5）时，主源链全败且目标区间在近 5 年窗口内才降级写 `source='fuyao'`（手册 `docs/fuyao-fallback-cli.md`）。
- **读方**：query_index_daily、daily-review、SEPA 和指数覆盖核验；SEPA 只有历史不足时才以 market_indices 快照降级。
- **字段来源**：OHLCV、amount、turnover 为 U；腾讯涨跌和振幅为 L，baostock 部分字段为 U 或 NULL；source 为 M。
- **获取边界**：按指数和日期重取，T+0、尾行补抓和换源可修订；upsert 不清理上游撤掉的历史行。
- **fuyao 分级**：**B（仅近 5 个自然年滚动窗口内）**——`a-share-index/prices/historical(-batch)` 指数历史只有近 5 年滚动下界，全历史（1990 起）仍是 C；只作显式 `--fallback fuyao` 降级并写 `source='fuyao'`，越界不降级只报错（ADR 0026 §5.2，V7 未验证）。

#### `market_indices`

- **含义/键**：指数实时/收盘截面，键 `(trade_date, index_code)`；不是指数历史日线，也不要求连续交易日覆盖。
- **角色**：盘中报价、原始量比和当前 SEPA 降级快照。当前生产适配器只取 9 大指数，旧东财路径曾留下更广泛指数代码，不能把存量代码数当作当前采集 Universe。
- **何时写/来源**：CLI `close` 经 `fetch_board_snapshot(indices, close_eod=True)` 核心调用触发（当前仅 CLI 写；`close` 先受 ADR 0031 收盘门禁约束），链为腾讯批量报价 → 新浪并含主要指数白名单补漏；`close` 的 indices（当日及已收盘历史目标）均逐源验证主源与源内补漏行 `trade_date` 非空且等于目标日后再 upsert（非 close 当日路径仍按原契约容忍 `trade_date=None`）。显式 `close --sections indices --fallback fuyao` 仅当日目标且主源链全败（含网络失败与日期证明失败）才降级取 fuyao 当日截面（历史目标禁用降级），本表无 `source` 列 → 每次降级写一行 `collection_log` 归因。
- **读方**：当前 daily-review、SEPA 指数降级和 query_board_data。
- **字段来源**：腾讯行情和量比为 U/UD，新浪部分涨跌字段为 L；本表没有行级 source。
- **获取边界**：`close` 当日目标取当前；`close --date <D>` 在 `D` 为已收盘交易日（且 `D <= last_closed_trading_day()`，非交易日拒）时可补采单日历史，按业务键 `(trade_date, index_code)` 幂等 upsert（不删旧行、全源未证明 `date_mismatch` 时本段零写且既有行不动；源日期不符不做同源重试直接转下一源，空列表 `[]` 为正常 `no_data_for_date` 不触发 fallback）。非 close 入口（不传 `close_eod`）历史日期仍被 `realtime_section_no_backfill` 防线拒绝。目标 close 不消费本表，其当日 0 行不得被用来判定 `index_daily` 或 close 指数数据缺失。
- **fuyao 分级**：**B**——指数快照能填 OHLC/涨跌/振幅，但缺 `volume_ratio`（量比）、`data.timestamp` 是响应时刻而非行情日；显式降级时 `volume_ratio` 置 NULL 并披露、`trade_date` 取本地交易日历，本表无 source 列（ADR 0026 §5.5/§5.7）；ADR 0031 起显式历史 close 禁用 fuyao 降级，只有当日降级可用。
- **覆盖差异示例（2026-11-18 只读核验）**：000905 在 `index_daily` 有 5,311 行（20050104–20261117），在 `market_indices` 只有 5 个采集日（20261009–20261019）；5 个重叠日收盘点位全部一致，成交额仅小数舍入差。这是历史日线与有限快照采集范围不同，不是同一数据集的行数冲突。

#### `market_snapshot`

- **含义/键**：持久化的全市场个股时点截面，键 `(trade_date, stock_code)`，含行情、PE/PB 和市值。“快照”指数据时效短，不表示数据库临时表；已落库历史行会持续保存，但只代表当时取得的截面。
- **角色**：目标消费限定为盘中/午市时点分析及明确的快照增强，不作为 close 复盘的事实源或就绪前置。close 所需广度、成交额和前 75 应从全市场个股日线派生。
- **何时写/来源**：CLI `snapshot`/`init` 经 `fetch_market_snapshot` 核心调用触发（当前仅 CLI 写；close 的 `snapshot` 面（#356）复用同一写链，台账 section `market_snapshot`，历史日期按实时防线 `realtime_section_no_backfill` 拒收）；当前链为腾讯批量报价 → 腾讯 rank 榜单 → 新浪直连。主源需股票清单，后备源字段集不同。
- **当前读方**：query_snapshot、当前 daily-review 与 limit-up-analysis；close 当前仍用其做广度、成交额和前 75，涨停子技能用市值/PE 做启发式归因，这些是当前实现而非目标消费。
- **字段来源**：行情、估值、市值为 U/UD；广度和成交额聚合在查询时计算，不是本表物化列。
- **获取边界**：仅取当前；API 日期与请求日期不符即拒收。目标 close 的就绪检查不查询本表，其当日 0 行不得判为 close 数据缺失；市值/PE 等无法从日线派生的增强项必须删除、独立降级或另找事实源。
- **fuyao 分级**：**C（字段面不够）**——fuyao 快照缺总/流通市值、换手率、振幅、量比、名称；PE/PB 需另调 `valuations/snapshot` 且仅最新（Spec #300）。

#### `overseas_daily`

- **含义/键**：海外收盘锚点原始事实（issue #436，Spec #431 T5，ADR 0038），业务键 `(instrument_code, trade_date)`；**只存正式收盘**、原始不复权价，不存盘中/延长时段。固定 23 只白名单：指数 4（`SOX`/`IXIC`/`SPX`/`HXC`）+ ETF 1（`IWM`）+ 个股 18（`NVDA`/`TSM`/`ANT`/`MU`/`SPCX`/`AAPL`/`TSLA`/`AMD`/`AVGO`/`AMZN`/`META`/`SNDK`/`GOOGL`/`MSFT`/`WMT`/`NFLX`/`CRWV`/`PLTR`）；`asset_type ∈ ('index','etf','stock')`。业务代码恒为规范大写；上游特定符号（`.sox`/`gb_$hxc`/`gb_inx` 等）只在适配层，不入业务键。不纳入 `NDX`（与 `IXIC` 重叠）、不用 ETF 替代 `SOX`。
- **日期轴/时区**：`trade_date` = 美股（America/New_York）实际交易日 `yyyymmdd`，由上游自证（报价 `f25` 与日 K `d` 写前交叉核对一致，且报价时间不晚于当前时刻/已收盘）；禁止用 A 股交易日或「A 股日 −1 自然日」推算。`quote_time` 为报价上游实际收盘美东时间（`f25` 如 `Dec 23 04:00PM EST` 正则解析后挂 `ZoneInfo("America/New_York")` 转 UTC，兼容夏令时与提前收盘如 13:00 ET；禁止固定 UTC−5），`daily_k` 回补行恒 NULL。`collection_log.trade_date` 用同一美股交易日（区间回补记区间尾日）。
- **何时写/来源**：唯一自动源新浪（`source='sina'`，纯公开零配额、无密钥，不占 baostock 租约/额度与妙想配额；腾讯只作显式人工对拍、妙想不进自动链）。固定 CLI `qstock-scheduler global-close`（独立顶层命令，不塞入 `morning`/`close`）：缺省采当前最近已收盘美股交易日 = 1 次 `hq.sinajs.cn` 批量报价（`Referer: https://finance.sina.com.cn`）+ 逐标的 23 次日 K 交叉核对；`--date YYYYMMDD` 单日与 `--start --end` 历史区间走逐标的新浪日 K（单票一次全历史；只按给定美股交易日区间过滤；`num/count` 截断参数实测无效）。`--codes` 只接受白名单子集，非白名单参数校验直接拒（零请求零写）。写路径显式 `ensure_schema`。
- **字段与单位**：`open/high/low/close/pre_close numeric(18,6)` 保留上游原币价格（个股/ETF 美元原价、指数点位；不复权、不换算人民币；报价 4 位小数、日 K 2 位小数）；`change_percent numeric(12,4)` 官方涨跌幅（百分点）；`volume bigint` 为**股**（ADR 0008）；`amount numeric(24,4)` 为**万美元**（上游美元成交额 ÷10000；遵循 ADR 0006 万元单位，币种仍 USD、不换算人民币）；`source text NOT NULL DEFAULT 'sina'`；`fetch_method ∈ ('quote','daily_k')` 披露获取方式。**指数行 `volume`/`amount` 恒 NULL**（上游 `.sox`/`.hxc` 恒 0/与快照不一致，不落 0 冒充）；个股/ETF 0/缺失 → NULL。报价行 `pre_close`/`change_percent`/`quote_time` 由官方 `f26`/`f2`/`f25` 填；**`daily_k` 回补行这三列必须 NULL**（DDL CHECK 强制，禁止用不复权相邻收盘硬算——拆股日会产生 −90% 假跌幅）。
- **写前门禁与 upsert**：报价行须通过与日 K 最新行日期交叉核对（不一致拒写该标的，`date_mismatch` 零写）与「已收盘」校验；O/H/L/C 必须为正数有效，逐行无效计数披露，全无效 error。按业务键幂等 upsert（`repository.upsert_overseas_daily_rows`）：`daily_k → quote` 允许补齐 4 位小数 OHLC 与官方字段并升级 `fetch_method='quote'`；已有 `quote` 行不得被后续 `daily_k` 重跑覆盖或降级（保持原行，`protected_rows`/台账 detail 披露）。逐标的失败进 `partial_error`/`failures`（成功行照落、全无有效行 error）；上游正常无该交易日数据 `empty` + `no_data_for_date`；连接级全败 `upstream_unreachable` + retry_advice；连续 3 个连接级失败熔断停轮（保留已成功行，剩余 `skipped_codes`、`aborted`）。请求串行、相邻 ≥1 秒（缺省保守待验证）、单请求不重试；限流/长期 TPS、盘中/盘前 `f25` 行为、官方美股日历与提前收盘日、各标的完整历史深度均**待验证**（不得写成已验证结论）。
- **读方/定位**：非核心「海外先行变量」（只管开盘方向与外部情绪映射，不进 A 股个股/板块隔夜荐股预测打分；缺失或滞后只披露、不阻断收盘复盘就绪）。MCP 只读查询面 `query_overseas_daily`（#440 / T6）经 `MCP_PG_DSN` 纯读本表（不触发上游、不需要 baostock 租约、不写库/不执行 DDL）：`codes` 缺省全部 23 只白名单（非白名单报错不静默过滤）、`start_date`/`end_date` 闭区间、`limit` 缺省 200/上限 1000，按 `instrument_code, trade_date` 升序返回原始行，并输出保守日期元信息 `latest_trade_date`/`is_latest_expected`/`lag_note`（官方美股节假日与提前收盘日历未完整接入，`null`/旧行不得当作已确认的昨夜新收盘）。报告正文固定只展示 `SOX`/`IXIC`/`NVDA`/`HXC` 4 锚点（其余 19 只不进正文默认表；报告消费由 #441 / T7 交付：runner 单次只读 `query_overseas_daily(codes=[...4], limit=40)`、`summary.json.overseas_anchors` + `render.md` 附节，缺失/旧数据/滞后/MCP 错误只进 `data_gaps`/披露、不阻断核心复盘；`midday` skipped）。手册 `docs/global-close-cli.md`。
- **fuyao 分级**：未进 #300 的 23 表分级（#436 新建）；新浪单源，fuyao 无海外端点，腾讯仅人工对拍（缺 `usSOX`、`usHXC` 两位小数）。

#### `stock_daily_qfq`

- **含义/键**：#206 的初始化响应归档与固定前复权日线读模型，键 `(stock_code, trade_date)`；不是 point-in-time 价格快照。#210 交付单票 walking skeleton，#211 交付全市场 `qfq-backfill`（首轮默认 2012 起点，2005 为全历史扩展），#212 交付日常 raw_identity 与单事件重锚，#213 交付多 pending 顺序补偿与披露；#218 已完成 qstock_prod 生产导入与冻结后追赶，#219 已完成只读切读验收。历史 #226 曾交付独立暂存导入，允许 `adjustflag=2/3` 原样归档并对含 `3` 窗口整窗隔离；通用 backfill 保持严格 `2`，#235 退役该一次性导入命令但保留隔离语义和工件。
- **何时写/来源**：单票 `initialize_daily_qfq` 与 `qstock-scheduler qfq-backfill` 均通过 baostock `query_history_k_data_plus(adjustflag=2)` 取得完整单票响应后，按窗口单事务删除并重建；失败或响应校验失败保留旧版本。#233 起 morning 与 `qfq-catchup` 复用 `qfq_incremental.run_daily_qfq_increment`，为已初始化股票调用 `append_daily_qfq`，新增上市股票走显式初始化。`append_daily_qfq` 以当日权威 raw 已落库为前提恒等追加 qfq；全日除权事件集失败保留新行并写 `factor_unverified`，已确认事件的因子或重锚失败写 `reanchor_pending`。历史 pending 按事件日期升序补偿，首败停止该股票后续重锚；重锚、事件登记和状态清除同事务。raw 获取失败或无 raw 行不伪造新 qfq/pending，既有 qfq 查询不受影响。补写早于尾日的缺失 raw_identity 时，如同股票更晚事件已登记，则返回 `backfill_after_processed_event` 且缺行保持缺失，须先单票 `qfq-refresh`，不得混入未应用后续事件的 raw 价格。无 raw 且无既有 pending 时返回 `rows_upserted=0`、不请求事件；有历史 pending 时仍按事件日补偿，但不重查或清除当日未经核验的 `factor_unverified`，也不新增当日状态。历史 #226 的 `qfq-mixed-import` 曾只读既有暂存，零上游写入混合响应并整窗隔离；#235 退役命令后，既有 manifest 只供历史交付证据读取。#214 交付事件抽样对账和单票 `qfq-refresh`，生产固定 2012 起点、测试库真实短窗不超过 183 天；另交付人工生产重置 SQL，但实现 agent 不执行生产清表。
- **读方**：`query_daily_qfq` 纯读本表，无 adj、无上游自愈、免 baostock 租约；OHLC/preclose 在响应中以字符串保留 10 位，避免 JSON float 丢精度，并按股票披露全部未决 pending 和分原因文案。北交所、沪深 B 股及其他默认 Universe 外代码返回 `empty_kind=outside_qfq_universe` 与具体 `bse_excluded/unsupported_stock_code` 原因，不冒充普通空数据；若未来 opt-in 股票已有 qfq 行则正常查询，不被排除短路。#216 后四个 skill 与 indicator-tools 只经本工具消费日线，并传递 pending、混合隔离和 Universe 排除。close 只读汇总全市场 pending，零上游请求且不因此改变退出码。`qfq-backfill` 的提交前/后业务哈希也读本表；#253 恢复基线读取滞后票窗口业务行，重算哈希并与提交台账互证。#223 `direct-export` 的历史冻结链接口保留结果行读取兼容，`direct-restore` 在独立哈希与目标门禁后恢复本表；#235 后不支持为新数据生成 qfq 冻结交付。本表是唯一对外日线服务，调用链为 `server.py:query_daily_qfq` → `tools_daily.query_daily_qfq` → `repository.select_daily_qfq`；raw 不具有公共查询入口；#294 票 A 另增 `query_amount_rank`（按单个交易日读全市场 `amount` 降序前 N，`amount` NULL 行剔除、同额按 `stock_code` 升序决胜，单位万元 ADR 0006），是 §四「成交额前 75」与 30 日上榜次数逐日重排的读侧来源（#294 M8）。#226 已交付整窗隔离：窗口内任一 `adjustflag=3` 时查询与事件重锚均明确拒绝 `mixed_adjustflag`，不返回其中的 `2` 行，不进入 pending 自动补偿。
- **字段来源**：纯 `2` 初始化 OHLC/preclose 为上游 qfq，numeric 保留 10 位；混合响应中各价格行按 `adjustflag` 区分实际上游口径，不能统称为 qfq。日常新行从 raw 恒等复制，事件仅本地乘算未隔离窗口的事件日前 OHLC/preclose。volume/amount/turn/tradestatus/pctChg/isST 不从 back 或事件因子派生；amount 元转万元、volume 为股。source/value_origin/qfq_anchor_date/adjustment_status 为 M。初始化 value_origin=upstream_qfq 只表示来自 qfq 初始化请求；纯 `2` 响应 anchor 为该票实际最大交易日，候选事件核验通过或单票刷新成功后全股统一推进到事件日，无事件新增行继承当前锚；混合响应整窗 anchor/status 均为 NULL；正常状态为 NULL，异常状态只取 factor_unverified/reanchor_pending。
- **获取边界**：初始化/人工刷新需完整单票响应，可重取但会重锚历史；重复执行不得产生重复键或窗口外删除。通用 backfill 保持全 `2` 校验，历史 #226 独立暂存导入曾接受任意 `2/3`，refresh 只接受纯 `2` 并用于解除隔离；其他源更正不在本期范围。#210/#212 证据来自 fake 适配器 + qstock_test，不证明生产可用；#211/#226 已完成 qstock_test_qfq 全市场响应归档与混合隔离验收。全市场默认只覆盖沪深 A 股（排除北交所 4/8/9，ADR 0021 §1.1），归档覆盖也不等于可用 qfq 覆盖。人工生产重置清空本表后必须停服，零行和零 pending 不代表健康；历史路径为 #217 硬验收、#223 冻结导出、#218 导入并追赶冻结后缺口、#219 验收后恢复服务。#218 已在 qstock_prod 完成 20120101–20261204 冻结产物导入和 20261207–20261211 有界追赶，最终 13,110,852 行、5,226 股、pending 0，58 只混合窗口哈希不变；#219 已完成只读切读验收。#235 退役三个一次性顶层命令并保留历史证据。#250 以轻量恢复基线支持通用恢复后追赶，从 `T+1` 处理到显式 `end`；#253 允许提交台账与现库业务哈希互证的 `verified_commit_lag` 进入基线，但不抹除该票 `T` 及以前的覆盖缺口，也不把原因写成停牌/退市。窗口内新出现的股票只增补窗口数据，不回抓 `T` 及之前历史。#221 已完成生产 `qstock_prod` 的实际备份恢复与恢复保真验收。
- **生产写授权（#432）**：日常增量自愈（`append_daily_qfq` 候选事件双日核验不符后自动发起的单票 `qfq-refresh`）不要求外部 `QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true`，由调用方显式传 `production_authorization=daily_increment_recovery` 并在 manifest/preflight 记审计；仍需单票、reason、report/backup 目录与 `max_runtime_seconds`。批量/整窗入口（`qfq-backfill`、`qfq-catchup`、`derived-replay`、`direct-restore`、`restore-verify`、`qfq-restore`）继续要求该生产开关。
- **fuyao 分级**：**C（口径不同）**——fuyao `adjust=forward` 是差额法，本表是 baostock `foreAdjustFactor` 乘数法（ADR 0021）；因子公式文档未写、REST 事件流缺 `event_type`/`record_date`/`adjust_factor`，重锚语义无法映射（ADR 0026 §2，V8 未验证）。

#### `stock_qfq_event`

- **含义/键**：#212 的前向 qfq 事件与重锚判据，键 `(stock_code, ex_date)`；行存在表示该事件已与历史重锚或 #227 的统一锚核验/单票刷新在同一事务中处理，防止重复乘算。初始化不补历史因子，事件表为空也不能反推上游基线未包含事件。
- **何时写/来源**：`append_daily_qfq` 确认全日事件集包含该股票后，按需查询单票因子历史；只保存本次事件的 `fore_latest` 与 `event_factor=fore_prev/fore_cur`，不保存或消费 backAdjustFactor/adjustFacto(r)。#227 的候选事件在核验通过或单票刷新成功后登记并统一推进全股锚。
- **读方**：`append_daily_qfq` 的幂等判据，以及历史缺行补写前对更晚已处理事件的拒绝门禁；普通 qfq 查询不读此表。
- **字段来源**：股票代码、除权日、fore_latest 为 U；event_factor、source、created_at 为 L/M。fore=1 的事件保留证据但不改写历史价格。
- **获取边界**：历史 fore 可随新锚点重算，因此每次事件重新查询单票历史，不把本表绝对值当永久缓存；精确已应用事件集合仍需本地保留。#217 有 18 条隔离验收事件；#218 在 qstock_prod 的 20261207–20261211 追赶上登记 44 条事件并逐票恢复，pending 为 0；长期上游可用性不据此推断。#250 的恢复基线允许本表最大事件日早于行情基线日 `T`，但禁止晚于 `T` 的事件；恢复点已有事件继续按业务键防重，不重复重锚。该能力已实现，#221 已完成生产 `qstock_prod` 的实际备份恢复与恢复保真验收。
- **fuyao 分级**：**C（主源）/ B（仅事后旁证）**——`corporate-actions/adjustment-factors` 不返回 `event_type`/`record_date`/`adjust_factor`，只适合事后比对同期有无分红/送转事件以检测漏登记，**不写事件行、不参与重锚**（ADR 0026 §5.2）。

#### `qfq_backfill_commit`

- **含义/键**：`qfq-backfill` 的提交台账，主键 `(run_id, stock_code, frequency)`（`frequency ∈ d/w/60`，默认 `d`；#362 由 `033_minute_weekly_qfq_tables.sql` 幂等从 `(run_id, stock_code)` 扩为三元组，历史行按 `d` 保留）；记录本次运行写入的 window_start/window_end（text，分钟频率可存 bar 粒度时刻）、target_hash、写前 pre_hash、行数、首末交易日和锚日期（日期粒度）。它不是审计流水，`collection_log` 才是 append-only 审计。
- **何时写/来源**：`d`（日线 qfq）与 `60`（60 分钟 raw 与上游 qfq 两窗口替换，#451）由回填/刷新/追赶链在**同一事务**内写入（`insert_qfq_commit` 按 `(run_id, stock_code, frequency)`，`ON CONFLICT DO NOTHING` 保留首行）；`60` 的提交台账记录的是 `stock_minute60_raw` 目标的哈希/行数/首末日（`window_start/window_end` 为文本窗口），`qfq-catchup --frequency 60` 还用它作 `--resume` 断点。周线（全本地自算重算）**不经该台账**、无分段续抓断点（幂等重算；单票 `--resume` 仅复用同身份 summary）。`committing` 崩溃恢复用它区分“事务已提交但本地标记缺失”和“事务未提交”。
- **读方**：`qfq-backfill --resume` / `qfq-catchup --resume` 的恢复矩阵（按 `frequency` 过滤，`validate_manifest_for_resume` 精确校验 manifest 的 `frequency` 与按频率的 `fields`（并校验 `command`/`db_identity`/`hash_algorithm`/`codes_sha256`/`production_enabled`；`business_key` 随频率配置固定并写入 manifest、无独立比对）；缺 `frequency` 的旧 manifest 按 `d` 兼容）；`query_daily_qfq` 与事件重锚的混合窗口判据；#223 `direct-export` 的响应/提交信任链与 `direct-restore` 的台账恢复核验；#215 coverage 复用同一混合窗口判据；#253 恢复基线只读最新提交（`frequency='d'`），并与当前窗口业务行哈希、行数、首末日和 anchor 互证后记录 `verified_commit_lag`。不供 close 或 skills 直接读取。
- **字段来源**：全部为本地运行元数据（run_id/stock_code/frequency/窗口/哈希/行数/日期），不含上游行情值；哈希算法版本随 manifest 固定。旧行的 window 为空、frequency 按默认 `d`，新运行按同窗口比对。
- **获取边界**：只能备份恢复，不能从上游重取；常规历史运行台账保留，新的同窗口运行使用新 run_id，不覆盖旧行。人工生产重置是唯一例外：#214 SQL 在单独导出后备份清空该活台账，避免同窗口重建被旧 target hash 判为 commit_conflict；清空后禁止旧 manifest/resume。
- **fuyao 分级**：**C（本地系统记录）**——提交台账无对应端点，只能备份恢复。

#### `stock_minute60_raw`

- **含义/键**：baostock 60 分钟线不复权原始事实（内部，不对外查询），业务键 `(stock_code, trade_date, bar_time)`。`bar_time` 保存上游 17 位 `time` 原串（`YYYYMMDDHHMMSSsss`；#346 已证实是 **bar 收盘时刻**：`10:30/11:30/14:00/15:00`，每交易日 4 根），`trade_date` 由 `time` 前 8 位派生并落列（`yyyymmdd`），使重锚边界与日线同形（ADR 0030，决策 #348）。窗口 `20260101` 起（首个交易日 2026-01-05；固定起点 + 向前追加，不回填 2020–2025；官方可用下界 2020-01-03，将来扩窗另授权）。
- **何时写/来源**：写链由 `qfq-backfill --frequency 60`（默认起点 `20260101`、生产起点白名单仅 `20260101`；`--all` 或测试库 `--codes`）、`qfq-refresh --frequency 60 --code`（单票恢复，整窗重建 qfq）、`qfq-catchup --frequency 60`（恢复基线有界追赶）承接；逐票 baostock `query_history_k_data_plus(frequency=\"60\", adjustflag=\"3\")` 拉不复权完整响应，校验 fields（10 列：`date,time,code,open,high,low,close,volume,amount,adjustflag`）、adjustflag=3、窗口与 `(trade_date, bar_time)` 唯一、分页完整性与有 bar 交易日 4 根标准收盘时刻（停牌日 0 行由日线 `tradestatus=0` 确认、不按缺行拒绝）后，按 `repository.replace_minute60_raw_rows` 在单事务内替换窗口行（`(trade_date, bar_time)` 业务键）；同一事务还写入 `stock_minute60_qfq`（上游 `adjustflag=2`，#451）并写 `qfq_backfill_commit(frequency='60')`。台账 section `stock_minute60_raw`；读方限同链 60 分钟 qfq 读表、覆盖核验（可选子段 `stock_minute60`）、只读 MCP `query_minute60_qfq`（#446/T12）与恢复备份校验。
- **字段来源**：`open/high/low/close`、`volume`（股，原值不换算）、`amount`（上游元 ÷10000 → 万元，ADR 0006）为 U；`source`/`updated_at` 为 M。**能力降级**：60 分钟线无 `preclose/turnover_rate/change_percent/tradestatus/is_st` 来源列 → 这些列存在但**恒 NULL**，不得由近邻值臆造。
- **停牌口径（#346 P8 与 #372 实测；双形态，推翻由单一样本外推的「停牌恒 4 根全 0」结论）**：停牌日上游存在两种形态——**0 行**（#372 `300245` `20260428`、`600187` `20260430`，日线 `tradestatus=0`、volume NULL、OHLC 沿用停牌前收盘，上游 60 分钟 0 行）或 **返回 bar**（如 #346 P8 4 根全 0 行 OHLC=0/`volume=0`/`amount=0`，另见 0.5 价零量 bar）。返回的 bar 原样落库、不过滤、不臆造；0 行则无行、不补造。完整性判据=有 bar 交易日 4 根标准收盘时刻（10:30/11:30/14:00/15:00）+ 完整响应/分页完整性 + 逐票提交台账；覆盖核验对经日线 `tradestatus=0` 确认的 0 行停牌日不计缺口并单列 `suspended_no_row_days`（ADR 0030 §2.4，证据 `docs/research/2026-12-22-baostock-minute-weekly-verify-354.md`）。
- **获取边界**：无全市场分钟批量接口，只能逐票重取；按行情日期可重取（上游可能事后修订），窗口 `20260101` 起；上游事后缺失数据修补不列本地义务。长期可用性/限流/全市场性能未验证（#346 单轮样本不外推），生产执行另立门禁。
- **fuyao 分级**：未进 #300 的 23 表分级（#354/#362 新建）；60 分钟线唯一上游为 baostock，fuyao 公开面不含分钟 K。

#### `stock_minute60_qfq`

- **含义/键**：60 分钟前复权读模型（#451 与日线同构），业务键 `(stock_code, trade_date, bar_time)`；价格列 `numeric(30,10)` 保留 10 位。`value_origin ∈ upstream_qfq/raw_identity/local_reanchor`（**#451 起新写链产出 `upstream_qfq` 初始化行 / `local_reanchor` 事件缩放行**；`raw_identity` 为旧本地比值口径存量值，保留兼容与新运行窗口替换前可读）；`adjustflag` CHECK `(2,3)`、`adjustment_status` CHECK（NULL 或 `factor_unverified`/`reanchor_pending`）与 `qfq_anchor_date` 语义照搬 `stock_daily_qfq`（锚保持**日期粒度**、与 `ex_date` 同源，不升到 bar 时刻；pending 为整票粒度）。
- **何时写/来源（#451 用户 2026-12-26 拍板：与日线一致）**：初始化 = 上游 `frequency="60"`、`adjustflag="2"` 的完整单票响应，由 `qfq-backfill/qfq-refresh/qfq-catchup --frequency 60` 在**同一事务**内经 `replace_minute60_qfq_rows` 整窗替换写入（`value_origin='upstream_qfq'`、`adjustflag=2`、`qfq_anchor_date` = 窗口内最后一个交易日、`adjustment_status=NULL`、`source` 继承请求来源当前 `baostock`；`preclose` 恒 NULL）。前向事件与日线同形（事件日 T、`f_T = fore_prev / fore_cur`、只缩放 `trade_date < T` 的 bar、事件登记共用 `stock_qfq_event` 且 `ON CONFLICT (stock_code, ex_date) DO NOTHING` 保留日线既有因子行、不修改日线任何价格/状态/锚），缩放过的历史行 `value_origin='local_reanchor'`；水位只取本表自身 `qfq_anchor_date`（不以共享事件行存在为判据）。停牌日上游 0 行则无行；返回的 bar（如 4 根全 0 行）原样落库（0 乘因子仍 0）。**不再按日线比值本地乘算**（原本地比值口径已由 #451 推翻，现行口径见 ADR 0030 §2）。
- **混合 flag 原样入库（2026-12-27，#451）**：`qfq` 请求（`adjustflag=2`）响应允许上游逐行返回 `adjustflag` 2 或 3（2026-12-27 用户拍板；生产实测 688808 上市首日 4 根 bar 为 3、其后 660 根为 2，与该票 `stock_daily_qfq` 20260424 行 `adjustflag=3, value_origin='upstream_qfq'` 一致），`stock_minute60_qfq` / `stock_daily_qfq` 按行保留真实 `adjustflag`（不改写为 2）；raw 请求（`adjustflag=3`）仍严格要求 3。
- **依赖边界**：`stock_minute60_qfq` 只依赖 `stock_minute60_raw`（同源事实）与 `stock_qfq_event`（事件登记）；**不读写日线价格表**，日线 pending/混合隔离不再阻断分钟 qfq（58 只混合票与 `688121` 不再被连带跳过）。事件重锚失败在分钟线表整票标 `adjustment_status='reanchor_pending'` 并停止该票后续事件处理（重试全部成功后清除），不写日线。跨表对齐只作研究/对拍参考：上游分钟 qfq 与 `stock_daily_qfq` 同一价格水平（2026-12-26 探针 2 票：15:00 bar close 精确等于日线 qfq close），但不声称长期恒等。
- **字段来源**：初始化行价格 OHLC 来自上游 `frequency="60"`、`adjustflag="2"` 的 qfq 响应（U），事件重锚缩放过的历史行为本地乘算 L（`local_reanchor`）；`volume/amount` 继承上游原值；`preclose` 恒 NULL（60 分钟线无来源列，能力降级）；`source/value_origin/qfq_anchor_date/adjustment_status/created_at/updated_at` 为 M。
- **读方与边界**：#446/T12 起开只读 MCP `query_minute60_qfq`（逐股行模式与 aggregate="market" 服务端全市场聚合，不返回全市场原始行；只读 `MCP_PG_DSN`、不触发上游/租约、不写库）；`daily-review` 60m 窄池明细层只经该工具消费。覆盖核验 `coverage --sections stock_minute60` 以本表为核验对象（判据=有 bar 交易日 4 根且 bar 时刻为 4 个标准收盘后缀；停牌日经 `stock_daily_qfq.tradestatus=0` 确认允许 0 行并单列 `suspended_no_row_days`，停牌日部分/错误 bar 不豁免；存在 `adjustment_status` 不判 complete）。本地重锚结果不声称与上游未来分钟前复权值恒等（来源元数据/锚日期/抽样对账配套），长期口径待实测。
- **预检工件口径**：`qfq-backfill --frequency 60` 的 `preflight.json` 中 `write_tables` 与提交事务一致，列出全部四张写入表（`stock_minute60_raw`、`stock_minute60_qfq`、`qfq_backfill_commit`、`collection_log`）；`qfq_max_date` 读 `stock_minute60_raw` 最大日期作为原始事实回填水位（`stock_minute60_qfq` 同事务写入上游 qfq，水位随 raw 窗口一致）。
- **fuyao 分级**：未进 #300 的 23 表分级（#354/#362 新建）；本地派生结果，无对应上游端点。

#### `index_minute60`

- **含义/键**：`MAJOR_INDICES` 9 大指数的 60 分钟不复权事实（#445/T11，ADR 0036 §2 / ADR 0039），业务键 `(index_code, trade_date, bar_time)`；`bar_time` 统一 17 位 `YYYYMMDDHHMMSSsss`（`103000000/113000000/140000000/150000000`，bar 收盘时刻），`trade_date` 取前 8 位；`amount` 可空（腾讯回退行无 amount）。单表，不建 raw/qfq 双表，无 qfq/pending/停牌豁免；窗口 `20260101` 起。
- **何时写/来源**：固定入口 `qstock-scheduler index --frequency 60`（缺省 `frequency=d`；支持 `--codes`/`--date`（已收盘目标）/`--start --end`/`--trading-days`；不新增顶层命令、不挂 `qfq-*`），`close` 非核心 section `index_minute60`（20:30 批；20:30 前当日 0 行记正常 `no_data_for_date`，不伪造/不轮询/不触发核心中止线）。上游顺序 **Sina（首选）→ Tencent（次选）**，Eastmoney 末选未验证/未启用；链按单个指数一次抓取显式回退，响应/台账 detail/行 `source` 披露 `fallback_from` 与 `amount_missing`，不跨源拼 bar。写前校验 4 根标准时刻 + OHLCV 与 `index_daily` 对拍（开收相对 0.1%、高低相对 1%、量相对 5%+100 股（#479/#481 用户决定，接受 20260625 约 3.5%–4.2% 量差）、额相对 0.1%+1 万元；Sina 另须 amount 对拍，Tencent `amount=NULL` 仅校验量价）；逐日判定，单日超差进入 skipped_days/台账披露并跳过该日，不再整源拒收；仅无任何合规日时回退；无日线参考日期不落行。请求串行，相邻 ≥3.0s（Sina）/≥3.5s（Tencent），无重试，连续 3 个连接级失败熔断；TPS/全量/20:30/东财探针待验证。
- **读方**：`query_index_minute60` 只读 MCP（行 + 目标日/区间就绪元数据：4 根标准时刻、缺时刻/缺日/`amount_missing_days`、窗口内/外；`MCP_PG_DSN`、不触发上游/租约）；`daily-review` 60m 指数层只经该工具消费；`coverage --sections index_minute60` 可选子段。台账 section=`index_minute60`。
- **字段来源**：OHLC 为 Sina 原值 / Tencent 原值（点位）；`volume` 股（Sina 原生股、Tencent 手×100 且须为整数）；`amount` 万元（Sina 元÷10000，Tencent 无→NULL）；`source ∈ sina/tencent`；`updated_at` 本地刷新时间。
- **fuyao 分级**：未进 #300 的 23 表分级（#445 新建）；不复权指数 60m，与个股 qfq/东财口径无关。

#### `stock_weekly_qfq`

- **含义/键**：周线前复权派生读模型，业务键 `(stock_code, trade_date)`；**全本地自算单一来源**（#380 用户拍板，取消上游来源 B）：新写行 `value_origin` 恒 `local_derived`（表 DDL CHECK 仍允许 `upstream_weekly` 仅为兼容既有 schema/RC1 锚点，新写链不产出；库内若存在历史 `upstream_weekly` 行，本地重算到对应窗口时按本地行替换）；`adjustflag` 新写行恒 `2`（CHECK `(2,3)`）、`adjustment_status` 同 `stock_daily_qfq` 规则、`qfq_anchor_date` 为日期粒度。**不建 `stock_weekly_raw`**。窗口与 `stock_daily_qfq` 同窗（`20120101` 起）。
- **本地自算（唯一来源，`local_derived`）**：对可证明 qfq 完整的票（分类窗口取完整日线窗口 `20120101` 起，窗口内无 `adjustflag=3`、`adjustment_status` 为空；2026-12-21 只读核对 `qstock_prod` 5,226 只中 58 只混合隔离、pending 0 → 可本地派生 5,168 只）由 `stock_daily_qfq` 本地 SQL 聚合（ISO 自然周、周一起），零上游请求：`trade_date` = 该周**最后一个有日线行的交易日**；`open` = 首日 open、`high` = max、`low` = min、`close` = 末日 close；`volume/amount` = 求和；`turnover_rate`：整周 `sum(volume)=0`（整周停牌）记 **0**，否则 `sum(turnover_rate)`（`sum` 跳过 NULL：部分停牌日 `turn=NULL` 不阻断其余交易日求和，整周换手率全 NULL 时结果自然为 NULL）；`change_percent = (末日 close − 首日 preclose) / 首日 preclose × 100`（官方区间公式；首日 `preclose` 为空或 0 → **NULL**）；窄 `start` 派生时日线输入起点默认回退到该周周一（边界周完整聚合，输出仅保留 `trade_date ∈ [start, end]` 的周行，#375）；`source='local_derived'`、`value_origin='local_derived'`、`adjustflag=2`、`preclose/tradestatus/is_st` 恒 NULL、`adjustment_status` 新派生行为 NULL；`qfq_anchor_date` = 该票窗口日线 `max(qfq_anchor_date)`（继承日线锚）。**pending 传播**：窗口内日线 `adjustment_status` 非空（pending）时该票不派生、不新增行，但会把既有 `local_derived` 周线行同步标 pending（代表状态按 `reanchor_pending` 优先于 `factor_unverified` 选取）；整票混合隔离票不走来源 A。`turnover_rate` 求和与 `change_percent` 为**本地计算口径**，不声称与上游周线恒等：#346 非假期周 7 个样本与 #372 125 个随机周样本（5 票 ×25 周，2026-12-22）在容差内一致（0 越界单元），但上游周线自身实测存在跨年假期周缺行与 OHLC/量区间不一致异常（`000686` 缺 `20141229` 周、`20150109` 行 OHLC 跨 8 个交易日而量/换手只覆盖 `20150105–09`，全序列每票本地 764 周 vs 上游 763 周）→ 本地聚合保持日线自洽口径、不追改上游异常，在个别上游异常周可不重合，差异如实披露（`docs/research/2026-12-22-baostock-minute-weekly-verify-354.md`）；`trade_date` 规则在全表唯一。
- **混合隔离票（不派生、不走上游）**：日线窗口（`20120101` 起）含 `adjustflag=3` 的行本地不可信，周线**不派生、不写入、不请求上游周线**（单票/批量返回或计入 `blocked`/`mixed_codes`，`error_kind=mixed_isolated_no_weekly`）；覆盖核验标 `mixed_isolated=true`、`coverage=not_applicable`、`applicable=false`（`status=ok` 不计 gap，披露 `mixed_trade_date`），待日线按 ADR 0021 可信纯 `2` 洗纯后本地重算自动补齐。
- **字段来源**：`open/high/low/close/volume/amount/turnover_rate/change_percent` 全部为 **L（本地由 `stock_daily_qfq` 聚合/继承）**，无上游直取字段；**`preclose/tradestatus/is_st` 恒 NULL**（无来源列，不臆造）。停牌口径沿用日线占位行：整周 `sum(volume)=0` → 周 `volume=0`、`turnover_rate=0`，`trade_date` 取该周最后一个有日线行的交易日。
- **何时写/来源/读方**：写链全在 `weekly_qfq.py`、0 上游 0 租约——① 单票 `qfq-refresh --frequency w --code`（干净票本地重算，混合/pending 拦截披露；`--backup-dir` 可选 schema 2 备份）；② 全市场 `qfq-refresh --frequency w --all-market`（纯本地批量，`--include-upstream-weekly` 显式报 `upstream_weekly_disabled` 退出码 2，`--max-runtime-seconds` 每票间强制，`weekly-batch-summary.json` 记 `value_origins={"local_derived": n}`、`mixed_codes`/`pending_codes`）；③ `qfq-catchup --frequency w` 有界本地重算；④ **日线增量后同步 `sync_weekly_after_daily_increment`**：接在日线 qfq 追加与前向事件重锚完成之后（非核心段），对本轮历史日线有重锚/恢复刷新/新初始化的票重算 `< 本周周一` 已完成历史周线，并仅在目标交易日 `T` 为本周最后交易日（之后到本周日无交易日，兼容非连续交易周）且个股 `max(trade_date)=T` 时写本周周线。当前 #356 已实施：增量钩子在 `close` 的 `stock_daily` 面与 `morning` 的 `stock_daily_qfq` part 统一由 `tools_morning._stock_qfq_parts` 调用，结果写在 `stock_daily_qfq.weekly_local_derived`（不改 parts/退出码语义；`stock_daily` 守卫命中时直接跳过）。读方限 CLI 与覆盖核验可选子段 `stock_weekly`；本期无 MCP 查询面。
- **读方（#434/#439 更新）**：MCP 只读 `query_weekly_qfq`（逐股 `trade_date` 升序行 + `aggregate="breadth"` 服务端规范周末日/全市场周线广度与历史分位，不返回原始全市场行）；daily-review close 周线标签（#439）只经该工具只读消费，不重算/不改写本表，仅用规范周末日、缺周不插值，缺失只记 `data_gaps` 不阻断核心。上文「本期无 MCP 查询面」为 #352 历史时点表述，已由 #434 开放读面取代。
- **获取边界**：全部由本地 `stock_daily_qfq` 确定重算（0 上游请求）；除权同步通过日线重锚后重新聚合周线实现，不对历史周线整根乘因子；不把上游周线缺失/混拼或事后修补写成本地义务；生产首次建表与回填仍走生产门禁。
- **fuyao 分级**：未进 #300 的 23 表分级；周线本身为纯本地派生读模型（输入日线 qfq 初始上游为 baostock，无 fuyao 周线端点）。

#### `stock_daily_raw`

- **含义/键**：个股不复权日线输入事实，键 `(stock_code, trade_date)`；raw 是内部事实，不是第二套对外价格服务。
- **何时写/来源**：`close` 的 `stock_daily` 面（#356）、`morning` 与 `qfq-catchup` 经 `qfq_incremental.run_daily_qfq_increment` 从 baostock 获取全市场权威 raw 并整日替换（close 与 morning 共享当日守卫：当日台账已 ok 且 qfq 覆盖当日则跳过并记 skip 明细）。聚合台账 section `stock_daily` 记 raw+qfq 合并状态（`ok`/`error`，detail `stock_parts: ...`；partial_error 记 `error` 以触发重试/次晨兜底）；守卫跳过时同 section 记 `status=ok`、`rows=0`、detail 以 `skip:` 开头的审计行（状态词表无 skipped，沿用 skip 明细审计先例）。轻量 `init` 与 `daily --check` 不写本表。raw 与 qfq 服务解耦，缺少当日 raw 只表示没有新的 `raw_identity` 可追加，不影响既有 qfq 纯读。
- **读方**：`append_daily_qfq` 读取当日 raw 并恒等追加 qfq，事件核验读取相应事件点的 raw/qfq；coverage 以 `adj=none` 独立核验 raw 日期覆盖，不继承 qfq pending 或隔离状态。MCP、skills 和 indicator-tools 不直接读取本表。
- **字段来源**：baostock OHLC、preclose、量额、pctChg、tradestatus、turn 为 U；source 为 M。amount 元转万元、volume 为股；内部 raw 读取保留库内 amplitude/change_amount，上游未提供的字段保持 NULL。
- **获取边界**：常规按业务日期重取并支持修订，preclose 是除权参考价，不恒等于上一 raw close；请求失败不能当空日。人工生产重置后只追赶 `(冻结截止日, 恢复目标日]` 的权威 raw 并持续积累，不补冻结截止日前历史、不从 qfq 反推。#218 已在 qstock_prod 实施该边界，#219 已完成只读切读验收。#250 的通用恢复基线允许恢复点已有 raw；非空 raw 最大交易日必须等于 qfq 基线日 `T`，不对齐时零上游、零写入拒绝。该能力已实现，#221 已完成生产 `qstock_prod` 的实际备份恢复与恢复保真验收。
- **fuyao 分级**：**A（有条件，暂不换主源）**——`dump/market-dumps/daily-k(-10d)` 的 `open/high/low/close/volume/amount` 六列等价，但缺 `preclose`/`amplitude`/`change_percent`/`change_amount`/`turnover_rate`/`tradestatus` 且停牌股无行；D1 拍板主源仍 baostock，且本表**不在** `--fallback fuyao` 作用面白名单内（ADR 0026 §4/§5.2，V2/V3 未验证）。

### 4.2 板块、涨停与强势股

#### `market_boards`

- **含义/键**：持久化的**上游发布板块指数行情**，物理键 `(trade_date, board_type, board_name)`，**不是 board_code**。现役申万一级/二级发布口径与退役行业/概念留档可并存；本表不是成分股本地聚合结果表。
- **current 当日截面入库链**：`sw-boards` / close → `fetch_board_snapshot(boards)` → `SwSResearchAdapter.fetch_boards` → 申万 current → `map_sw_current_rows` → 通用 `upsert_board_rows`。`latest_price=官网 l8`、`pre_close=官网 l3`，本地计算 `change_percent=(l8-l3)/l3×100`、`change_amount=l8-l3`，振幅也由官网指数高/低/昨收计算；这些 L 列的输入是**官网指数点位**，不是成分股。代码：`adapters/sw_adapter.py:138-178`、`adapters/_sw_board.py:60-99`、`tools_board.py:284-292`。
- **trend 历史回补入库链**：`backfill --source sw` → `fetch_sw_board_history` → 申万 trend → `map_sw_trend_rows` → `upsert_board_history`；另有 **close 显式历史单日链（ADR 0031）**：`close --date <D>`（`D < today` 且通过收盘门禁）→ `fetch_board_snapshot(boards, close_eod=True)` → 板块清单 `fetch_sw_board_list` + 逐板串行优先 `fetch_sw_board_trend_rows`（未按日期过滤全量映射，先验全部行 `trade_date` 非空再筛 `== D`，fake 未实现该方法时回退 `fetch_sw_board_history(board, D, D)`）→ 逐行验证 `trade_date`/`board_code`/`board_type` → 一次性 `upsert_board_history`（`source='swsresearch'`，台账 section=`boards` 而非 `market_boards`，detail 披露 `fetch_method=trend`）。`change_percent=官网 markup`、`change_amount=官网 hike`，为 U；preclose 取上一行、振幅本地计算，为 L。代码：`adapters/sw_adapter.py`（`fetch_sw_board_trend_rows` / `fetch_sw_board_history`）、`adapters/_sw_board.py`（`map_sw_trend_rows`）、`repository.py`（`upsert_board_history`）、`tools_board.py`（`_close_hist_boards_section`）。
- **source 的三个层级**：`SwSResearchAdapter.name='swsresearch'` 可出现在工具响应和采集台账，无论 current 还是 trend。表内 `market_boards.source` 则不同：current 经 `BOARD_FIELDS` 通用 upsert（含 close 当日 boards），字段集不含 source，故为 `NULL`；trend（`backfill --source sw` 与 close 显式历史 boards）由 `upsert_board_history` 显式写 `swsresearch`，同日重跑有效 trend 覆盖同键 current 行时 `source` 同步更新为 `swsresearch`。手册冒烟中的“source=swsresearch”若指工具响应，不能据此推断表内 current 行也有该值。
- **与自算板块的区别**：`query_sw_board_daily` 是“申万成分字典 × 库内个股 qfq”的查询时成交额加权聚合，`basis=sw_amount_weighted`，不写 `market_boards`。#224/#215 交付的计算与公共入口仅保留研究/诊断用途；2026-12-10 起正式报告和四个 skill 在任何日期都不消费自算，恢复消费须 #228 对齐研究和新的明确决策。两条链不能混称，也不能拼接序列。
- **读方**：query_board_data、daily-review 和 limit-up-analysis；#223 `direct-export` 只冻结 industry_l1/l2 的 trend 历史与 current 截止日行，`direct-restore` 恢复同一来源口径。daily-review 当日只读 current、历史只读 trend；current/trend 缺失只披露，官网结构性不提供的涨跌平家数/成分覆盖/停牌统计不设报告栏目。
- **获取边界**：trend 可按日期重取，current 仅取当前。close 历史 trend 单日重跑不使用 backfill 的台账跳过守卫、不因库内已有行而跳过上游日期验证；日期/结构污染整段零业务写入（内存收集 + 发现即 rollback/中止，既有行不删不改），部分逐板上游失败或熔断可保留已验证行但 section=`error`、进 `failed_sections` 且 `close` exit 1（不就绪）。实时、回补和退役留档不能混成同口径；`NULL` 还可能包含旧东财实时留档，必须结合 `board_type`、业务日期和台账判断。upsert 不清理改名或消失板块；close 历史清单取当前申万清单（不等于历史全时点板块全集），trend 深度受上游当前能力限制。
- **fuyao 分级**：**C（口径不同）**——申万分类体系与同花顺指数体系不可互换；唯一键不含 source，复用 `board_type` 会被 `ON CONFLICT DO UPDATE` 静默覆盖申万行、复用 `industry/concept` 会覆盖 ADR 0013 只读留档；同花顺指数还缺涨跌家数/领涨股/资金流/量比/换手率（D5 拍板先不动，ADR 0026 §4）。
- **时点证据（2026-11-19 只读核验）**：表内 `swsresearch` 的 industry_l1/l2 合计 16,120 行；`NULL` 的 concept/industry 合计 1,002 行且均为 20261013 留档。该分布只描述当前库，不改变上述 current/trend 代码契约。

#### `zt_pool`

- **含义/键**：涨停 zt、跌停 dt、炸板 zb 事件池，键 `(trade_date, pool_type, stock_code)`。这些事件是 close 复盘、涨停分析和强势股规则的必要输入；历史覆盖短或上游深史未验证，不构成删除该数据面的理由。
- **何时写/来源**：CLI `close`、`limitpool` 经 `fetch_board_snapshot` 核心调用从同花顺官方数据服务（fuyao REST，`X-api-key: HITHINK_FINANCE_API_KEY`，`special-data/limit-up-pool`）写入（当前仅 CLI 写；凭证可取环境变量或仓库根 `.env`——最小加载器从 cwd 向上找含 `pyproject.toml` 的仓库根、环境变量优先、`QSTOCK_ENV_FILE` 可显式覆盖，缺 key 或上游 `2003` 视为配置错误让整次采集报错且不写行）；交易日收盘后一次，按 `(trade_date, pool_type)` 事务内 DELETE + INSERT **整日整池原子替换**（`repository.replace_zt_pool_day`：`rows is None` 保留旧行、确认空池删空该日该池），取代按键 upsert（ADR 0024）。三池均走官方端点（#269 涨停 `limit-up-pool`、#271 跌停 `limit-down-pool` 与炸板 `limit-break-pool`），**各自独立成败**（成功池照常替换、失败池报 `partial_error`，仅本次需抓的池全败段才 error）；旧 dataapi 封装保留代码但不再自动调用、不回退。#290 起「每日一次」守卫细化到池级：判据 = 当日该池在 `zt_pool` 是否已有行——已有行的池跳过上游、不覆盖既有行（三池全有行则整日跳过），缺池才抓；区间回补走 `limitpool --start D1 --end D2`（逐交易日串行、连续 3 个交易日连接级失败即熔断停轮、靠只补缺的自然续跑）。
- **旧源/混源历史行修复（#435，ADR 0035 §6）**：固定入口 `qstock-scheduler zt-pool-repair --start --end --backup-dir [--dry-run]`，范围为 `zt_pool` 表内台账显示非 fuyao/混源的日期；显式 repair 入口绕开每日一次守卫，逐交易日串行经 fuyao 官方三池重取、逐日事务内整日整池原子替换并补齐 `is_st`/`continue_day_text` 等官方列；写前逐日逻辑备份（`zt_pool_<date>.json.gz`，可 `--restore` 还原），台账 section `zt_pool` detail 标 `repair`；重取后仍与日线事实（`stock_daily_raw` 未复权 close/change_percent）不符的行只披露不自算改写；不重写历史 `conclusions`；手册 `docs/zt-pool-repair-cli.md`。**运维提示（prod 还原必查）**：换源窗口 `20261215`/`20261216`/`20261218` 等日曾因每日一次守卫跳过 fuyao 重采而残留旧 `ths` 源行，导致 `consecutive_boards` 虚增；**所有使用 `qstock_prod` 备份还原的数据库**都须先核对这些日期的 `zt_pool` 行与 `collection_log` 来源（非纯 fuyao/混源日）并按需执行上述 `zt-pool-repair` 修复，不能直接假定还原库已是干净 fuyao 口径。
- **读方**：limit-up-analysis、daily-review 和强势股自算；#223 `direct-export` 逐交易日核对 `zt_pool` 三池成功/空结果台账后冻结，`direct-restore` 恢复行与对应台账（冻结族按旧 17 列，需按 #273 以 22 列重做）。
- **字段来源**：换源后（#269/ADR 0024）`latest_price`←`last_price`、`limit_up_time`←`limit_up_time`（上游 `HH:MM` 在适配层规范化为库内 `HHMMSS`）、`consecutive_boards`←`continue_day_cnt`、`sealed_amount`←`seal_money`（元÷10000→万元，ADR 0006）、`reason_type`←`limit_up_reason`（上游 null/空→NULL）为上游直供；上游不提供的 `zt_price`、`limit_up_type`、`zb_info`、`volume`、`amount`、`industry`、`dt_price` 保持 NULL 不伪造（换源后旧源曾有来源的 `limit_up_type`、`zb_info` 与旧炸板池的 `zt_price` 在 #272 对拍归因交代）。新源另给 `is_st`/`is_new`/`max_seal_money`/`continue_day_text` 尚未落库（加列见 #270）。dt/zb 的同口径落库：`limit_up_time` 三池统一取首封（zt `limit_up_time` / dt `first_limit_time` / zb `first_seal_time`）、zb `open_times`→`zb_info` 与 `turnover`（元÷10000）→`amount`，其余无源列 NULL；官方池**含 ST**（旧 dataapi 源不含，20261218 差 7/8 只全部由 ST 解释）。#270 起另加六列承接接口字段：`is_st`/`is_new`/`max_sealed_amount`（万元）/`continue_day_text`（只有 zt 有源）与 `turnover_rate`（换手率百分数原值）/`last_limit_time`（末封时间，dt `last_limit_time`、zb `last_seal_time`；只有 dt/zb 有源）——`src/qstock_cli/sql/025_zt_pool_fuyao_columns.sql` 幂等加。**池内价格是交易日当日的未复权原始价，与 `stock_daily_raw` 同口径、不得与 `stock_daily_qfq` 比较或据其派生**（ADR 0024）。
- **获取边界**：2026-10-20 THS dataapi 限定调研记录 4 天历史可取，这是接口样本，不是库内总覆盖或已证明的最大历史深度。2026-10-23 `qstock_test_120` 三次低频冒烟验证当日三池字段，并非深史验证；详见 ADR 0012。换源后（#269/ADR 0024）官方池接口只提供「今日 −1 年」滚动窗口（实测 2025-12-18 可取、2025-12-01 返回 `1002`），窗口之外的池历史只能来自既有库内数据、不能重采；采集参数是串行 0.5 秒最小间隔的**未验证缺省**，请求失败按官方错误处理逻辑分两份独立预算（限流 `rate_limited` 与缺失/未知 message 的 `4001`、网络错误与 `5xxx`，各 (1,2,4) 秒最多 3 次重试；`daily_limited`/`2003`/其余 `1xxx`/`2xxx` 立即致命），官方文档只公布 429+`4001` 与 `rate_limited`/`daily_limited` 语义、无任何数值，秒限额、日额度与并发上限保持「待验证」。每日一次守卫使重跑可能故意零请求。
- **fuyao 分级**：**已替换**（#269/#271，ADR 0024）——现主源即 fuyao 官方 REST；池接口只「今日 −1 年」滚动窗口，窗口外历史不可重采；官方池含 ST 的口径变化已落库，旧源历史行不作「修正」（Spec #300）。
- **时点证据（2026-11-19 只读核验）**：业务库现有 1,713 行、20 个有事件记录的交易日期，范围 20260914–20261019；有行日期不等于区间内每日三池均已成功采集，完整性仍须结合交易日历与采集台账核验。
- **后续工作——THS 实测**：[调研：THS 涨停池历史覆盖与低频请求性能 #200](https://github.com/daanZao/q_stock_skills/issues/200) 验证三池历史边界、同日期重取一致性，以及限定样本串行低频下的时延、分页和成功率；不主动做并发/压力测试，未验证的上游 TPS 与并发上限保持“待验证”。
- **后续工作——日线自算**：[Spec（待核实）：由个股日线派生收盘涨跌停与疑似炸板候选 #201](https://github.com/daanZao/q_stock_skills/issues/201) 研究以 `stock_daily_raw` 和当日有效交易制度判定收盘涨停/跌停，并以日内高/低价触及涨跌停价但收盘未封识别疑似炸板。该路线是 L 派生结果，不能提供首封时间、封单额、炸板次数或题材；存储口径由 Spec 决定，未决前不得直接混入或覆盖本表的 THS 原始事实。

#### `hot_pool`

- **含义/键**：同花顺官方数据服务（fuyao）**热榜当前榜的采集时刻快照**，业务键 `(snap_date, list_type, stock_code)`；`list_type` ∈ `hot`（`hot-stock-list` A股热股榜单）/ `skyrocket`（`skyrocket-list` 飙升榜），`rank` 为榜单名次（1 起），`heat` 为上游原串热度值（text）。
- **日期轴**：`snap_date` 是**采集时刻的上海自然日**（`yyyymmdd`，非交易日照常落，**不是交易日** `trade_date`）；`snap_ts` 记响应 `data.timestamp` 原值（实测≈请求时刻），仅审计——不作业务键、不当刷新时点或日切（ADR 0025）。
- **何时写/来源**：CLI `qstock-scheduler hotpool [--list hot,skyrocket]` 经 `tools_hot.fetch_hot_pool` → `adapters/fuyao_adapter.py` `FuyaoAdapter.fetch_hot_list`（`hot-stock-list`/`skyrocket-list`，`period=day`、`limit=100`，无分页）→ `repository.replace_hot_pool_day` 写入；**按 `(snap_date, list_type)` 事务内 DELETE + INSERT 整日整榜原子替换**（`rows is None` 保留旧行、确认空列表删空该日该榜、同代码 last-wins 去重）；**没有每日一次守卫**——同日重跑用最新执行时刻的榜单覆盖当日快照，跨日互不覆盖；两榜各自独立成败（成功榜替换、失败榜入 `partial_error`，全败 error；连接级全败 → `upstream_unreachable` + retry_advice）；缺 `HITHINK_FINANCE_API_KEY` 或上游 `2003` 为配置错误不写任何行、不回退；写路径显式 `ensure_schema`。台账 section `hot_pool`（`collection_log.trade_date` 记 `snap_date`）。
- **读方**：当前仅落库，MCP 暂无本表查询面（当前 MCP 21 工具，本表不在只读白名单内；消费方另立票）。
- **字段来源**：`list_type` 入参（U/M）、`stock_code`←`ticker`（缺/空白整榜拒绝不伪造）、`stock_name`←`name`、`rank`←`rank`、`heat`←`heat` 原串 text（文档明示保留原始字符串，不转数值、不做算术）、`rank_change`←`rank_change`（上游 `null` → NULL）、`rank_trend`←`rank_trend`（`up`/`down`/`flat`/`unknown`）、`snap_ts`←`data.timestamp`；`thscode` 不落库；热榜不返回 `is_st`、无价格/量/额字段（**没有单位换算**）；无源列一律 NULL。
- **获取边界**：`hot-stock-list-history` 日榜（固定 Top30、仅 `rank`、滚动一年）、`hot-stock-rank-trend`、`period=hour` 小时榜均**不落库**；当前榜无法重取过去时点——只有执行过的自然日有行、跨日不可回填。限流复用 ADR 0024 的未验证缺省（串行 0.5 秒、限流/网络各 `(1,2,4)` 秒最多 3 次重试、`daily_limited`/`2003`/`1xxx`/`2xxx` 立即致命），秒限额/日额度/并发上限与热榜-三池共用额度的关系**待验证**。手册 `docs/hot-pool-cli.md`、ADR 0025、一手调研 `docs/research/2026-12-19-ths-hot-list-fuyao-api.md`。
- **fuyao 分级**：**C（唯一源）**——本表唯一承载源就是 fuyao（ADR 0025），没有「替换」问题；当前榜无历史端点，过去时点只能备份恢复。
- **时点证据（2026-12-19 22:17–22:20 CST，`qstock_prod` 首采，单轮样本）**：`PG_DSN=postgresql://localhost/qstock_prod qstock-scheduler hotpool` 两次执行：① 两榜同取——`hot` 榜 4 次尝试均传输层失败（connection reset / SSL EOF，网络退避预算用尽）记 `partial_error`、`skyrocket` 榜重试 1 次成功落 100 行（110 s，exit 0）；② `--list hot` 补跑 1 次成功落 100 行（6 s，无重试）。结果 `snap_date=20261219`（周六，非交易日）共 200 行：`hot`/`skyrocket` 各 100 行、rank 1..100 连续、各 100 个不同 `stock_code`；`heat` 实测为字符串原值（`hot` 纯数字如 `6129289`，`skyrocket` 带小数如 `537223.0` → text 原样落库不改写）；`snap_ts` 两榜各一个值（`hot` 1797689963572、`skyrocket` 1797689956271）；`collection_log` 增 2 行（id 89372/89373，section=`hot_pool`，status=ok，rows=100）；DDL 仅新建 `hot_pool` 表/序列/索引（public 表 27→28）。离线 fixture 手写自一手调研字段形状，与本样本口径一致。单轮样本只代表当次，不外推上游稳定性、限流额度或全量可用性；热榜与三池共用额度的关系仍「待验证」。

#### `abnormal_monitor`

- **含义/键**：同花顺官方数据服务（fuyao）**异动监控在监记录**（issue #330，Spec #309 D4），业务键 `(thscode, monitor_start_date, monitor_type)`；`thscode` 是上游带交易所后缀的原值（不剥后缀、不换算 `stock_code`，样本含可转债如 `127033.SZ`），`stock_name` 上游 `null` 原样 NULL 不补造（实测 138/770 行为 NULL）。
- **语义标注**：**交易所认定 + 平台归类 = O1/O3 混合**——「某票自某日起进入异动监控期」是交易所公开认定的事实（O1）；`monitor_type`（实测 1/2）与 `monitor_label`（实测样本恒「严重异动」）的归类码与标签文本是**平台（同花顺）口径**（O3），两列**逐字原样落库、不二次分类、不改写上游标签语义**；读方不得把 type 当交易所结论翻译。
- **日期轴**：`monitor_start_date`（业务键）与 `end_date`（可空、不在键内）都是 `start_date_ms`/`end_date_ms` 按 `Asia/Shanghai` 折算的 `yyyymmdd` 自然日（非交易日日期可出现在区间两端；实测 `state=current` 有起始日为抓取日次日的行，故不当交易日历断言）。同日可有多段监控区间，同一区间也可同时有两个 `monitor_type`（实测 `688066.SH` 20261201–20261214 同时有 type=1 与 type=2）。
- **何时写/来源**：CLI `qstock-scheduler abnormal-monitor [--state current|history]` 经 `tools_abnormal.fetch_abnormal_monitor` → `adapters/fuyao_adapter.py` `FuyaoAdapter.fetch_abnormal_monitor_result`（`GET /api/a-share/special-data/abnormal-monitor-list`，`state`/`page`/`size=30`、串行翻到 `pagination.has_next=false`）→ `repository.upsert_abnormal_monitor_rows` 写入；**按业务键 upsert、不删任何行**（区间结束日从 NULL 补成日期、名称/标签被上游改写都就地更新；上游撤下某条记录不删旧行）；同轮内同键重复行 last-wins 去重；`--state current`（缺省，日频一次）与 `--state history`（历史回补）**共用同一张表与同一业务键空间**；无每日一次守卫（重跑幂等）；三态错误契约 ADR 0007（连接级全败 → `upstream_unreachable` + retry_advice；缺 `HITHINK_FINANCE_API_KEY` 或上游 `2003` 为配置错误不写任何行、不回退）；写路径显式 `ensure_schema`。台账 section `abnormal_monitor`，`collection_log.trade_date` 记**抓取日**的上海自然日（本表无交易日轴列），`detail` 记 `pages` / 实覆盖起点 / 上游 `total`（可 null）。
- **读方**：当前仅落库，MCP 暂无本表查询面（当前 MCP 21 工具，本表不在只读白名单内；消费方另立票）。
- **字段来源**：`thscode`/`stock_name`/`monitor_type`/`monitor_label` 为上游原值（U；`thscode`/`name` 可为 null → NULL 不补造）；`monitor_start_date`/`end_date` 由上游毫秒戳本地折算（L）；`source` 恒 `'fuyao'`（M）。上游**没有**价格/成交量/成交额/异动原因字段，本表也没有这些列，**没有单位换算**。
- **获取边界**：**`pagination.total` 可为 `null`——不当完整集合**，翻页唯一依据 `pagination.has_next`；落库内容是**「当时能取到的记录」**，**不是完整历史全集**（端点没有日期参数，任一时刻返回的只是这一刻的记录集），读方文档必须写明这一点、不得宣称「我们有一年/全历史」。**实际历史深度 = 待验证项**：2026-12-20 13:52–13:54 CST 在隔离测试库 `qstock_test_309_330_run` 的真实两轮采集（串行、相邻请求 ≥0.5 秒、`size=30`，上游请求 1+26=27）中，`state=history` 翻到 `has_next=false` 共 26 页 757 条、**最早 `monitor_start_date` 为 `20230309`**（最旧一行 `688555.SH` 20230309–20230322 / type=1，`name` 为 null）、最晚 20261207；`state=current` 1 页 13 条、起始日覆盖 20261209–20261221。这是**单轮样本**：上游是否长期保留这么多年、是否随时间截断、限流额度均未验证，**不得写成永久结论**。限流复用 ADR 0024 的未验证缺省（串行 0.5 秒、限流/网络各 `(1,2,4)` 秒最多 3 次重试、`daily_limited`/`2003`/`1xxx`/`2xxx` 立即致命）。手册 `docs/abnormal-monitor-cli.md`、迁移 `src/qstock_cli/sql/028_abnormal_monitor.sql`。
- **fuyao 分级**：**C（唯一源，新表）**——本表唯一承载源就是 fuyao 官方 REST（没有「替换」问题）；异动原因/解读（`anomaly-analysis-*`，O4）按 D5 拍板不抓不落库。
- **时点证据（2026-12-20 13:52–13:54 CST，隔离测试库，单轮样本）**：`qstock-scheduler abnormal-monitor` 与 `--state history` 两次真实执行，落 770 行（13 `current` + 757 `history`，**两轮无重叠**）、570 个不同 `thscode`、138 行 `stock_name IS NULL`、12 行可转债（`thscode` 以 `11`/`12` 开头）、`monitor_type` 1:634 / 2:136、`monitor_label` 全为「严重异动」、`monitor_start_date` 范围 `20230309`–`20261221`、`end_date` 范围 `20230322`–`20270104`、业务键重复 0 行；台账 2 行（`trade_date=20261220`、section `abnormal_monitor`、status `ok`、source `fuyao`、rows 13/757，`detail` 分别含 `pages=1 … coverage=20261209..20261221 upstream_total=13` 与 `pages=26 … coverage=20230309..20261207 upstream_total=757`）；`history` 第 5 页遇到 1 次 `SSL handshake timed out`，1.0 秒退避后第 1 次重试成功（`current` 0 次失败）；public 表 23→24，仅新建 `abnormal_monitor` 表/序列/索引。**未向 `qstock_prod` 写入任何行**（生产首采由操作者按手册独立执行）。离线 fixture `tests/fixtures/fuyao/abnormal_monitor_{current,history}.json` 按本次实测字段形状手写（非录制）。

#### `auction_opportunity`

- **含义/键**：同花顺官方 fuyao **集合竞价个股机会**（issue #341，ADR 0032）逐字落库表；业务键 `(trade_date, thscode, warn_type, warn_timestamp)`（UNIQUE 约束），表另有 `id` 主键；`warn_type`/`warn_name`/`grade`/`explain`/`related_block` 逐字落库、不二次分类、不翻译（O3）。
- **日期轴**：`trade_date` 取**信封** `trade_date` 的 `YYYY-MM-DD` 去连字符（缺失/非法、与请求日不符 → 拒收不落库）。
- **何时写/来源**：`qstock-scheduler auction-opportunity` 与 `close` 的 `auction_opportunity` 段（`tools_opportunity.fetch_auction_opportunity` → `FuyaoOpportunityAdapter`）；按业务键 upsert 覆盖、不删旧行；同批同键重复计数披露（`duplicates=N`）；**`thscode` 缺失时由 `ticker` 按 `market_of` 推导后缀落库并披露 `derived_thscode=N`（#374，用户 2026-12-22 决策 B）**；其余业务键缺/非法整批拒绝。台帐 section `auction_opportunity`；时点门非交易日/09:25 前 → `planned_absent`。
- **读方**：`query_board_data("auction_opportunity", trade_date, code=<thscode>)`。
- **单位**：`bid_amount`/`previous_amount` 万元（元÷10000，ADR 0006）；`bid_volume`/`previous_volume` 股；`bid_change_ratio` 比率原值；`bid_price` 元。
- **获取边界**：约 42 请求/轮（当日）为用户 2026-12-21 决策接受（**待验证**：日额度/秒限额未公布）；**历史可回补**（#360，2026-12-22 实测 `mode=history`、历史日 958–1136 条 ≈48–57 页/日）：`--date` / `--start --end` 按本地交易日历逐日串行、已成功日（台账 ok/empty）跳过、`--force` 重跑、`daily_limited`/配置错误立即停轮、连续 3 日失败熔断。手册 `docs/auction-opportunity-cli.md`。

#### `auction_snapshot`

- **含义/键**：同花顺官方数据服务（fuyao）**集合竞价快照**，业务键 `(trade_date, thscode)`（即表主键，表无 `id` 序列）；`thscode` 形如 `600519.SH`（规范大写），`ticker` 为 6 位纯代码，`name` 为上游展位名原值（`XD`/`ST` 前缀不剥离）。15 个字段逐字取上游 `item[]`：`thscode`/`ticker`/`name`/`auction_price`/`auction_pct`/`auction_volume`/`auction_amount`/`auction_unmatched`/`auction_turnover_pct`/`auction_yesterday_ratio_pct`/`auction_volume_ratio`/`pre_close_price`/`open_price`/`last_price`/`float_market_cap`（#328，Spec #309 簇 B 行 B1 与 §5.2；枚举 `AUCTION_SNAPSHOT_FIELDS`），另带 `source`（恒 `fuyao`）与 `created_at`。
- **日期轴**：`trade_date` 取**本地交易日历判定**（`qstock_core.utils.dates.is_trading_day`，门在 `tools_auction._auction_gate`）。响应 `data.timestamp` 是**响应组装时刻**、不是行情时间；响应里**没有任何日期字段**——实测（2026-12-20 周日 14:00 CST）上游在非交易日仍返回 `code=0` + `data_status=final` + `auction_phase=closed` + 上一交易日的 2 行，若不设本地日历门就会把旧竞价盖到非交易日的 `trade_date` 上。`auction_phase` / `data_status` / `total` / `timestamp` 只作响应披露、不落列。
- **何时写/来源**：CLI `qstock-scheduler auction-snapshot --codes A,B | --all-market` 经 `tools_auction.fetch_auction_snapshot` → `adapters/fuyao_adapter.py` `FuyaoAdapter.fetch_auction_snapshot`（`GET /api/a-share/auction/snapshot?stage=final&thscodes=...`，**只落 `stage=final`**，`live` 不发请求也不落库）→ `repository.upsert_auction_snapshot` 写入。**范围二选一、不设缺省**：`--codes` 显式代码列表（小范围采集/冒烟，1 批 = 1 请求）或 `--all-market`（读库内 `stock_list` 全量代码 → 按 `thscodes <=100` 分批，非法代码跳过计数）。**写入语义 = 按 `(trade_date, thscode)` UPSERT 覆盖同码行、绝不删行**（同日重跑校正同码；当日其它代码的行原样保留；空响应不删旧行 —— 竞价快照删了补不回来）。**任何批次失败即停整轮**（不再发后续请求）：已成功批次保留并入 `partial_error`，首批即失败整轮 `error`；缺 `HITHINK_FINANCE_API_KEY` 或上游 `2003` 为配置错误不写行、不回退；写路径显式 `ensure_schema`。
- **何时写/来源（#340 起：`close` 每日批自动采）**：`close` 的 `auction_snapshot` 段经 `tools_board._auction_snapshot_section` → `tools_auction.fetch_auction_snapshot(pool=True, trade_date=请求日)`，池 = **当日 `zt_pool` 三池（zt/dt/zb）∪ 当日成交额前 75**（`stock_daily_qfq` 当日 `amount` 降序；**`stock_daily_raw` 未参与**；**不含指数**——2026-12-21 探针实测 `auction/snapshot` 对指数代码返回 `HTTP 200 code=3001 Target not found`，拍板降级不做）。池定义只写一份（`qstock_cli/auction_pool.compute_auction_pool`），`qstock-scheduler auction-snapshot --pool` 共用；`--codes` / `--all-market` 语义不变。**缺源策略**：按已有源建池照落，漏了哪些源进响应 `pool.missing_sources` 与台账 `detail`（`pool=<size>(<composition>) missing_sources=<...>`）披露；**只有全源无池**才落 `error`（`error_kind=fetch_failed`、零请求零落行）。段进 `ALL_SECTIONS`/`CLOSE_SECTIONS`/`REALTIME_SECTIONS`（历史日期 `close --date` 走 `unsupported` + `realtime_section_no_backfill`，零请求零落库；未来日期同样拒收），**不进 `CORE_SECTIONS`**，段序在 `zt_pool` 之后。规模（prod `20261218` 参考）：三池 79 只 ∪ 成交额前 75 ≈ 130–160 只 → `thscodes <=100`/批 → **2 请求/轮**（实测样本外的稳定性与额度仍**待验证**）。
- **台账与 `planned_absent`**：section `auction_snapshot`（`collection_log.trade_date` 记 `trade_date`）。**`planned_absent` 定义（#328 先定义再写）**：本轮未发起任何上游请求、且该轮按计划就没有可落库的快照 —— ① 执行时刻所在上海自然日**不是交易日**；② 是交易日但执行时刻**早于 09:25**（开盘集合竞价 09:15-09:25，09:25 集中撮合定盘，此前 `stage=final` 不可读）。两情形只落一行占位台账（`status='planned_absent'`、`source='fuyao'`、`rows=0`、`error_kind=NULL`、`detail='planned_absent: <原因>'`），**零请求、零业务行、退出码 0**。跑过 = `ok`/`empty`/`error`；**没有任何台账行 = 当天没跑过**（错过的竞价补不回来）。`detail` 记 `stage=final batches=ok/total rows codes data_status auction_phase`（数值不落台账）。
- **读方**：`query_board_data("auction_snapshot", trade_date=?, code=<thscode>)`（#340 进只读表白名单：日期列 `trade_date`、代码列 `thscode`、值带交易所后缀如 `600519.SH`；**不新增 MCP 工具**，工具数仍 14，ADR 0022 不变）；手册 `docs/auction-snapshot-cli.md`。
- **字段来源与单位（换算只在适配器映射层，ADR 0006/0008）**：`auction_volume` 落**股**（**上游是手、可带小数 → round(x100)**；单位自相矛盾的行置 NULL 并计数披露 `volume_unit_anomalies`）；`auction_amount`、`float_market_cap` 元 ÷10000 → **万元**；`*_pct`（`auction_pct` / `auction_turnover_pct` / `auction_yesterday_ratio_pct`）是**百分数值**原值直传（`auction_pct` = `(auction_price - pre_close_price)/pre_close_price*100` 实测逐字相等）；`auction_unmatched` **上游原值不换算**（可负，单位待验证）；价格列为元。缺失/`null`/`-`/空串一律 NULL 不补造（宽容解析）；`thscode` 缺/非法 → **整批拒绝**（业务键不可伪造）。
- **获取边界**：**无历史端点**、错过竞价时点不可回补、不做历史回填（CLI 不提供改期参数）；`stage=live` 不落库不请求（未定盘半截数据会覆盖真值）；短线风向标 `tags[]`（O4）**不抓不落库**（#310 D5）；竞价机会（`auction-stock-opportunities`）**2026-12-21 改判 O3**（ADR 0032）→ 见 `auction_opportunity` 表（逐字落库，与 `abnormal_monitor` 禁止互称）。官方 `thscodes` <=100 个 token（**去重前校验**）→ 全市场 5,500+ 代码 = **>=55 请求/轮**；请求节奏复用 core 内核（串行单线程、相邻批最短间隔 0.5 秒、限流/网络各 `(1,2,4)` 秒最多 3 次重试、`daily_limited`/`2003`/`1xxx`/`2xxx` 立即致命不重试）；按 #327 实测单请求 2-10 s 推算单轮 **10 分钟量级**（未实跑）。秒级窗口、日额度、`stage=final` 实际可读时点、`auction_unmatched` 单位**待验证**。手册 `docs/auction-snapshot-cli.md`。
- **fuyao 分级**：**C（唯一源）**——本表唯一承载源就是 fuyao（#328），没有「替换」问题；无历史端点，过去时点只能备份恢复。
- **时点证据**：交付时**零真实上游采集行**（2026-12-20 为周日，本地交易日本地日历门按设计走 `planned_absent`；隔离测试库 `qstock_test_309_328` 实跑 `qstock-scheduler auction-snapshot --codes 600519,000001` 得 1 行占位台账 `status=planned_absent`/`source=fuyao`/`rows=0`、0 业务行、0 上游请求）；字段形状与换算判据来自 2026-12-20 单轮**11 行 / 9 只证券**（沪深 4 + 北交所 5）只读样本：8/9 只 `auction_amount/auction_price/auction_volume == 100`（手，含 58.79/156.75 两位小数手）、1/11 行（920097.BJ 新股首日）额量自洽于「量已是股」→ 置 NULL 并计数。首个 2 行样本原样落 `tests/fixtures/fuyao/auction_snapshot.json` 作离线 fixture（去 `request_id`）。单轮样本只代表当次，不外推稳定性、限流额度或全市场性能。

#### `strong_stocks`

- **含义/键**：本地规则选股池，键 `(trade_date, stock_code)`；规则为 60 交易日新高 ∪ 近 10 交易日涨停至少 2 次。
- **写/读**：#215 起 close、limitpool 公共自算复用 #224 固定口径核心，显式读 `stock_daily_qfq`/`zt_pool` 并整日原子替换；`derived-replay` 仍用同一核心与独立台账 section `strong_stocks_derived`（`collection_log` 行，非独立表），默认 `qstock_test*`，#218 起经显式生产写开关、`--export` 和经 `pg_restore --list` 验证的 `--backup` 可在 `qstock_prod` 重放。派生导出 schema 2 将 #223 根 manifest 记为冻结基线，并另存当前库实际 60 日 qfq、10 日 zt_pool、对应 ok/empty 台账与 stock_list 的行数和内容哈希；旧冻结族哈希不单独代表追加后的有效输入。pending 与混合隔离只阻断新高分支，多次涨停只依赖 zt_pool；daily-review 和 limit-up-analysis 读，无外部强势股上游。
- **字段来源**：入选集合和 reason 为 L；行情、连板和名称复制其他事实；市值和行业无真源保持 NULL。
- **时点证据**：2026-11-19 只读核验的是 #218 生产重置前的旧业务库，当时 3,193 行、18 个有结果日期，范围 20260915–20261019，该分布不证明区间内逐日完整；#218 后 `qstock_prod` 为 20261126–20261211 共 3,284 行，全量机检 12/12 交易日与独立抽样 80 项通过，原工件 `files/qfq-production-218_20261207_20261211/derived/`；#247 只读修正溯源后的 schema 2 工件为 `files/derived-delivery-247_20261126_20261211/`，有效输入快照与输出哈希复验通过。
- **重算条件**：需要目标日的完整价格事实、60 交易日价格窗口、10 交易日 `zt_pool` 窗口和 `stock_list`。`zt_pool` 无行必须结合采集台账区分空池与未采集，否则“近 10 日多次涨停”分支不能判为完整。#215 公共写路径与 `derived-replay` 均为事务内整日替换，空日清旧行、修订落选不残留；输入不完整时保留旧版并披露，不以单分支结果冒充完整并集。
- **fuyao 分级**：**C（本地派生）**——规则输入是 `stock_daily_qfq` + `zt_pool`，无对应上游端点（ADR 0026 §2）。
- **后续工作——连续窗口重放**：[Spec：strong_stocks 连续窗口重放与交付 #203](https://github.com/daanZao/q_stock_skills/issues/203) 定义整窗重放契约，[#224 派生数据完整运行、机检与抽样验证](https://github.com/daanZao/q_stock_skills/issues/224) 已交付 `derived_replay.py` + `qstock-scheduler derived-replay` 固定入口（手册 `docs/derived-replay-cli.md`）：零上游、逐日输入完整性核验、按日原子替换并清理落选旧行、断点续跑、全量机检与独立抽样；缺事实只报告缺口（`input_incomplete`），不自动转为采集，也不只计算单一分支冒充完整结果。#229 已交付 `files/direct-delivery-229_20120101_20261204/`（zt_pool 连续 13 日至 20261201）；完整运行已于 2026-12-10 在 `qstock_test_qfq` 完成（20261126–20261201 共 4 交易日、876 行，全量机检与独立抽样通过，工件 `files/derived-delivery-224_20261126_20261201/`），不宣称 2012 全历史；#215 公共 close/limitpool 已复用该固定口径核心，并只读确认原 876 行及内容哈希不变。

#### `sw_board_valuation`

- **含义/键**：申万双级板块每日估值报表，键 `(trade_date, board_code)`，T+1 获取。
- **何时写/来源**：morning 从申万 analysis report 写入；单日补写走 `sw-boards --valuation --date <日>`（只写本表 + 台账，issue #274）；有界区间回补走 `sw-boards --valuation --start <起> --end <止>`（issue #501，`tools_morning.fetch_sw_board_valuation_range`：自然季度窗口、page_size=2000、默认 2s 节流（下限 1.5s）、超时/5xx 指数退避、按响应 count 严格完整不落部分行、连续 3 窗口失败熔断；每窗口落 `collection_log`，`trade_date`=窗口尾日、`detail='range_backfill: <起>-<止>'`；手册 `docs/sw-boards-cli.md`）。query_board_data 和次日修订分析读取，当前收盘版不作为当晚必需输入。
- **字段来源**：收盘指数、换手、PE/PB、流通市值和股息率为 U/UD，金额换算为万元。
- **获取边界**：可按日期区间重取（issue #501 区间回补按季度窗口 upsert，重跑幂等；生产批量写前先按 `docs/sw-boards-cli.md` 备份目标区间可还原），但属于 T+1 修订口径，不能与 current/trend 混作同字段版本。
- **fuyao 分级**：**C（无对应端点）**——无板块估值端点；fuyao 个股估值只有 `valuations/snapshot` 且仅最新，无历史估值序列（Spec #300）。

#### `sw_industry_meta`

- **含义/键**：申万行业代码、名称和级别参考表，键 `industry_code`。
- **何时写/来源**：CLI `sw-meta` 经核心函数 `import_sw_industry_meta` 从仓库内置 CSV 种子写入（写路径显式 `ensure_schema`）；自算板块和 coverage 读取；#223 `direct-export/reference` 冻结参考快照，`direct-restore` 在空目标恢复。
- **字段来源**：来自固定种子，不是某日官网快照；种子合并多版本，新版名称优先。
- **获取边界**：同一 commit 的种子可本地重放；跨版本集合可变化，upsert 不删除种子已移除代码。
- **fuyao 分级**：**C（本地种子）**——内置 CSV 种子，不是上游快照。

#### `sw_industry_class`

- **含义/键**：股票到行业的生效日期变更史，键 `(source_system, stock_code, board_code, effective_date)`。
- **何时写/来源**：CLI `sw-dict --file PATH` 固定文件导入（与 `--url` 互斥，固定 `sw`，经核心函数 `import_board_classification`），或 CLI `sw-dict` 下载申万当前 xls 后按 source_system 整体替换；两条写路径均显式执行 `ensure_schema`。自算板块和行业归属读取 point-in-time 版本；#223 `direct-export/reference` 只冻结 sw 体系，`direct-restore` 在空目标恢复。
- **读方**：`query_board_data(table="sw_industry_class", trade_date, code)`（#256，MCP 只读查询面；`effective_date <= trade_date` 取每股最新，只读 'sw' 体系，一级/二级由行业码前 2/4 位派生、名称取自 `sw_industry_meta`）、自算板块 `query_sw_board_daily` 与 #223 `direct-export/reference`。
- **字段来源**：sw 来自申万 xls，代码和日期经本地映射；em 为退役留档。
- **获取边界**：固定同一文件可确定重放并清陈旧行；在线 URL 只提供当前发布版本，不能恢复过去某次文件版本。
- **fuyao 分级**：**C（口径不同 + 深度不够）**——分类体系不同；同花顺成分/反查只当前、无生效日期轴，做不了 point-in-time（Spec #300）。

### 4.3 龙虎榜

#### `lhb_basic`

- **含义/键**：按上榜原因拆分的龙虎榜父事件，键 `(trade_date, stock_code, lhb_reason)`；同股同日可多原因。
- **何时写/来源**：CLI `close`、单日 `lhb` 经 `fetch_board_snapshot`/`tools_lhb` 核心调用写入（当前仅 CLI 写）。**自 ADR 0027（#313）起一年窗口内主源是同花顺官方 fuyao REST（`dragon-tiger-list`），窗口外仍是交易所官方披露**；历史回溯窗口外深圳默认 THS 主采、官方补缺，其他市场按既有后备规则处理。窗口内 fuyao 承载的日期在台账 `source='fuyao+exchange'`、`detail` 带 `lhb_basic_source=fuyao; lhb_switch=<切换日>`。
- **读方**：daily-review、statistic 和 coverage。
- **字段来源**：代码、原因和可得行情为 U。**交易所官方口径**（存量行与窗口外）：buy/sell 是买卖前五席位的 L 汇总，net=buy−sell、total=buy+sell。**fuyao 口径**（ADR 0027，切换日 `20261221` 起）：buy/sell/net 取上游同花顺聚合字段（`buy_value`/`sell_value`/`net_value`）元÷10000→万元，**`total_amount` 置 NULL**（上游无对应字段，不伪造），`lhb_reason` 取同日交易所官方披露的上榜原因（无官方原因者空串），只有 `range_days=1` 的当日榜落库。同表两种口径**混存**：切换日前后的行不可互相比较，也不回填覆盖。
- **获取边界**：在上游覆盖范围内按日期重取；换源、详情子集和保留策略会影响汇总列。整表不能标为本地重算。
- **fuyao 分级**：**主源（一年窗口内，ADR 0027 / #313 已实施）**——窗口外仍是交易所官方；口径变更、切换日、混存披露、`total_amount` 置 NULL、`range_days != 1` 不落库均见 ADR 0027。**本表无 source 列** → 换源行只能靠 `collection_log.detail` 归因，且**不得从单条台账反推整表来源**（同表混存，逐日按切换日与台账归因；ADR 0026 §5.5、ADR 0027 §10）。

#### `lhb_stock_detail`

- **含义/键**：basic 父事件下的席位记录，代理键 id + 外键 basic_id；逻辑父键同 basic，席位行无物理业务唯一键。
- **何时写/来源**：与 basic 同一 LHB 链写，深圳可取 THS 同页或交易所明细，上海取交易所文件，按父组替换。
- **读方**：席位分析和详情修复。
- **字段来源**：席位、方向和可得金额为 U；`amount` 为方向金额的 L 兼容列。官方未提供的字段保持 NULL。
- **获取边界**：可按日期重取，但受父事件、市场覆盖和详情保留规则约束；北交所、非 A 股和未知代码不强行补席位。
- **fuyao 分级**：**仍由交易所官方承载（ADR 0027 §6）**——fuyao 席位端点（`dragon-tiger-stock-institution`）只有席位 ID/名称索引 + 机构聚合、**无逐席金额**，`department_id` 也不是交易所 `seat_code`，不得用来冒充逐席金额行。本表无 source 列（归因限制同 `lhb_basic`，ADR 0026 §4/§5.5）。**代价**：`range_days != 1` 的区间类上榜原因不落 `lhb_basic` ⇒ 其席位明细没有父记录，同轮丢弃并在台账 `range_reason_rows`/`detail_rows_unparented` 披露。

#### `lhb_stock_statistic`

- **含义/键**：按股票物化的近 **60 日历日** LHB 聚合快照，键 `(trade_date, stock_code)`。
- **写/读**：basic 写入后从本地 basic 重算；daily-review、lhb --check 和 coverage 读，无独立统计上游。
- **字段来源**：全部为 L/M；`appear_count_3m` 实际是窗口 basic 行数，同股多原因分别计，不是自然三个月。
- **重算条件**：目标日前 60 日历日 basic 必须完整；当日 DELETE+INSERT 可随窗口和修订自愈，缺输入时不能把短窗结果当完整统计。
- **fuyao 分级**：**C（本地派生）**——本地重算，无对应上游端点。**切换日（`20261221`）起 60 日历日窗口跨口径**：快照是「前段交易所官方口径 + 后段同花顺聚合口径」的混合窗口，统计公式未改，响应 `lhb_disclosure.statistic_window` 与台账 `statistic_window=mixed(...)` 明确披露（ADR 0027 §8）。

#### `lhb_yyb_capital`

- **含义/键**：同花顺营业部当前累计资金榜的**按交易日快照**，键 `(trade_date, seat_name)`；`trade_date` 是快照归属交易日（抓取时刻最近已收盘交易日），`fetch_date` 是实际抓取日（ADR 0023）。
- **何时写/来源**：单日 `close`/`lhb --date` 各写一份当前快照；历史回溯与统计前置 staging 不逐日请求该榜，只在回溯运行开始时取一次当前快照写入。经 akshare `stock_lh_yyb_capital` 取得；daily-review 读取。
- **字段来源**：排名、席位和累计金额为 U/UD；卖出、净额和均额无来源保持 NULL。
- **获取边界**：接口无日期参数，仅取当前；写入按 `trade_date` 整体替换当日全部行（同一天多次运行只保留最后一次，消失席位不残留），子项失败时该榜不写、保留旧行；窗口内没跑过采集的交易日没有行，上游不可回补；`fetch_date` 不揭示上游统计窗口。
- **fuyao 分级**：**C（无对应端点）**——fuyao 无「营业部当前累计资金榜」端点、无营业部枚举端点（ID 只能从机构详情反查），换不了；错过时点不可回补（Spec #300）。

#### `lhb_yyb_most`

- **含义/键**：同花顺营业部当前上榜排行的**按交易日快照**，键 `(trade_date, seat_name)`；两个日期列含义同上（ADR 0023）。
- **何时写/来源**：单日 `close`/`lhb --date` 与回溯运行开始时的一次当前快照，经 akshare `stock_lh_yyb_most` 写入；daily-review 读取。
- **字段来源**：排名、上榜次数和年内买入股票只数为 U/UD；`buy_amount` 实为“合计动用资金”（买+卖），不是纯买入。
- **获取边界**：同 `lhb_yyb_capital`——按 `trade_date` 整体替换、仅取当前、不能由 `fetch_date` 推断统计窗口。
- **fuyao 分级**：**C（无对应端点）**——同 `lhb_yyb_capital`：fuyao 无「当前累计上榜排行」端点、无营业部枚举端点；20261001 的 `partial_error` 是可靠性问题、不是口径问题（Spec #300）。

### 4.4 清单、资讯、结论与台账

#### `stock_list`

- **含义/键**：当前 A 股代码和名称清单，键 `stock_code`，没有历史 Universe 或上市/退市生效轴。
- **何时写/来源**：init 和 stock-list 触发，当前链为 akshare 交易所官网清单 → baostock；两者市场覆盖能力不同。baostock 适配器只保留 `sh.6`/`sz.0`/`sz.3` 个股并显式排除 `sz.399xxx` 指数、B 股和退市行（#219 修复）；#223 `direct-restore/qfq` 仅在目标表为空时恢复冻结快照，非空表只核对不覆盖。
- **读方**：全量回溯、快照清单、coverage 和名称补充；#223 `direct-export/qfq` 将当时表内容固化为 Universe 参考快照，快照 artifact 不试图把本表改成历史生效轴。
- **字段来源**：代码名称为 U，source/updated_at 为 M。
- **获取边界**：仅取当前；按 code upsert 不删除缺席代码，不能重建历史 Universe。#219 对适配器历史缺陷误写入的 `399xxx` 指数使用 `scripts/qstock_stock_list_remove_indices_219.sql` 做一次性精确清理；该例外不改变常规 upsert 语义。
- **fuyao 分级**：**A（替换候选）**——`meta/tickers/list` 字段面严格更全（`exchange`/`asset_type`/`currency`/`list_date`/`end_date`）；D2 拍板换主源（实施 #311，Blocked by #302），`list_date`/`end_date` 不落列（另票），旧链 `akshare → baostock` 降为显式 fallback 并披露北交所覆盖差异；集合差（V4）未对拍前不得当作已验证（ADR 0026 §4）。

#### `news_items`

- **含义/键**：资讯按市场/股票主体沉淀，键 `(news_code, subject_type, subject_code)`；同一资讯挂多主体会产生多行。
- **何时写/来源**：daily-review、limit-up-analysis 或调用方执行 mx_search 时，从妙想当前搜索结果写入；query_news 和 daily-review、limit-up-analysis 读取。当前 SEPA 不读本表。
- **字段来源**：内容和发布时间为 U，主体关联为调用方输入，fallback 键和时间解析含 L/M。
- **获取边界**：搜索是问句驱动的当前结果，同问句不保证同集合。已存 raw 可再投影，不能恢复未曾搜到的资讯或历史排名。
- **fuyao 分级**：**C（不同产品）**——妙想是问句驱动搜索 + 主体关联；fuyao 资讯域无 MCP，事件检索端点属端内专用、不可调（Spec #300）。

#### `stock_notice`

- **含义/键**：同花顺官方数据服务（fuyao）按票查到的**个股公告列表元数据 + 原文链接**（issue #329，Spec #309 簇 D D1'/§5.3，拍板 D3）。业务键 `(thscode, seq)`（`seq` 是上游公告序号原串，不转整数），辅助唯一键 `guid`（`stock_notice_guid_key`）；`source` 唯一承载源 `fuyao`。**只存列表元数据 + 原文链接**：不存公告正文、不存上游生成解读（`notice/detail` 的 `summary.items[]` 与 `monthly_report_interpretation...` 属 O4，D5 已拍不请求、不落库）。
- **日期轴**：`notice_date`（= 上游 `date` 原值 `yyyy-mm-dd`，上海自然日）+ `publish_time`（= 上游 `time` 换算的绝对时刻 `timestamptz`；同值 epoch 秒原值另存 `publish_ts double precision`，只作游标水位比较与审计）。两者都不是交易日轴。
- **何时写/来源**：CLI `qstock-scheduler stock-notice [--date D] [--limit N]` 经 `tools_notice.fetch_stock_notice` → `FuyaoAdapter.fetch_notice_list`（`GET /api/news/notice/list`；`thscode` 必填、`ctime` 向下翻页、`limit` 1..100 缺省取上限 100）→ `repository.upsert_stock_notice_rows`（`ON CONFLICT (thscode, seq) DO UPDATE`，`RETURNING (xmax = 0)` 区分新插入 / 已存在更新）。上游形状为 2026-12-20 探针实测（`600519.SH` 串行 2 次请求单轮样本，不外推）：`items[]` 8 字段 `seq/guid/title/time/date/type/pc_url/note_type`——**item 无 `thscode`（thscode 是查询入参）、无逐条 `ctime`**；`time` 与 `next_ctime` 都是**科学计数法 epoch 秒字符串**（`1.795795606696029E9` ≈ 1795795606.696 s）。**`total` 是参考值**（同一票 `limit=5` 不传 `ctime` 得 919、传 `ctime` 得 914 → 随游标变化）→ 不落库、适配器不返回、**不得用于算家数或页数**。写路径显式 `ensure_schema`。
- **读方**：本轮**不加 MCP 工具**（ADR 0022 固定工具数）→ 只 CLI / 直接 SQL 可查；`scripts/mcp_pg_role.sql` 只读白名单 28 张含本表（MCP 查询面消费方另立票）。
- **字段来源**：上游 8 字段里 7 个逐字入列（`seq`/`guid`/`title`/`pc_url`/`type`/`note_type` + 必填入参 `thscode`），`date` → `notice_date`、`time` → `publish_time`/`publish_ts`；`seq` 缺/空白 → 整页拒绝（业务键不可伪造，不伪造行）；`guid` 空 → NULL；`type` 实测 `null` → NULL；无源列一律 NULL。
- **获取边界（硬）**：**池外公司的公告本表没有**——`thscode` 必填使全市场 5,500 只 = 5,500 请求/日不可行，只按重点池逐票查（池构成见 `stock_notice_pool`）；不做公告全文 NLP / 事件抽取 / 公告→事件库映射。**游标增量**：无游标（`stock_notice_cursor.watermark_ts IS NULL`）**不许全量重翻**——该票只取最新一页；有游标只写 `publish_ts > watermark` 的新公告，一页内出现 `publish_ts <= watermark` 即停（正常增量 1 请求/票），整页皆新才用响应的 `next_ctime` 翻下一页（上限 `NOTICE_MAX_PAGES_PER_CODE`=3，撞上限披露 `truncated`）。**上游翻页深度文档未写**（公告游标能翻多深保持待验证）。限流复用 fuyao 未验证缺省（串行 0.5 秒 + 限流/网络各 `(1,2,4)` 秒最多 3 次重试；`daily_limited`/`2003`/其余 `1xxx`/`2xxx` 立即致命；`FuyaoDailyLimitError`/`FuyaoConfigError` 立即停轮，连续 3 只票连接级失败熔断）——秒限额/日额度/并发上限仍**待验证**，不得写成已验证结论。手册 `docs/stock-notice-cli.md`。
- **fuyao 分级**：**C（唯一源）**——本表唯一承载源就是 fuyao 官方 `news/notice/list`，没有「替换」问题；`thscode` 必填决定只能池内按票重取，全市场历史公告不可重建。
- **`time` 语义实测（2026-12-20 样本，待验证）**：上游 `time` 的**整数部分是日期级 epoch**（东八区零点附近），**小数部分与 `seq` 末 6 位一致**（如 `seq=60715751` → `.715751`；`seq=54595865` → `.595865`）→ 它只是**可排序的时点键**，不保证是精确到分秒的发布时间；本表原样换算 `publish_time` / 存 `publish_ts` 原值，不解读语义。
- **时点证据（2026-12-20 14:16–14:17 CST，隔离测试库 `qstock_test_309_329`，部分运行样本，单轮不外推）**：池由隔离库当日最小四源行按完整定义算出——`zt_pool=3`（`zt/dt/zb` 各 1）、`hot_pool=2`、`lhb_basic=1`、`amount_top75=2`（库里只有 2 只有 `amount`）→ 并集 6 只（`000001`/`000002`/`002594`/`300750`/`600036`/`600519`，快照 6 行与四表独立复算一致）；`--limit 2` 只请求按 `stock_code` 升序前 2 只（`000001.SZ`、`000002.SZ`），输出 `partial_run=true`。**第一轮**（14:16:12–14:16:25）：2 次请求（`limit=100`、不带 `ctime`）、落 200 行（每票 100 行、`stop_reason=first_capture_one_page`）、两票公告跨 2025-10-25–2026-12-08，台账 `id=1` / `section=stock_notice` / `status=ok` / `rows=200` / `detail` 含 `pool=6(zt_pool=3,hot_pool=2,lhb_basic=1,amount_top75=2); codes=2(limit=2 partial_run); requests=2; new_rows=200`。**第二轮**（14:16:58–14:17:14，同池同票）：2 次请求、`fetched=100`/票、`new_rows=0`、`stop_reason=reached_watermark`、表内仍 200 行**无重复**、游标 `watermark_ts` 不变、台账 `id=2` / `status=empty` / `error_kind=no_data_for_date`。样本行：`000001.SZ` `seq=60715751` `guid=e3b79535445c459d` `title=平安银行：投资者关系管理信息` `notice_date=2026-11-30` `publish_ts=1795968000.715751` `type=NULL` `note_type=001041002` `source=fuyao`。本轮真实上游请求共 6 次（`/api/news/notice/list` 探针 2 次 + 上述验收 4 次，串行、单次间隔 ≥0.5 s，全程 `code=0`、无 429/`4001`、无传输失败）；**只写隔离测试库，`qstock_prod` 未写入**；整池请求量按「池大小 × 1」线性估算，未验证。

#### `stock_notice_cursor`

- **含义/键**：每票一行增量游标，PRIMARY KEY `thscode`。`watermark_ts double precision` = 已见最新公告的 `time` epoch 秒**原值浮点（不取整**——取整会把同一秒内先后发布的新公告误判为已知）；`last_ctime` = 最近一次响应 `data.next_ctime` 原串，**仅审计**（它是「向下翻更早一页」的入参，不是增量水位；上游响应没有逐条 `ctime`，这是本表把增量水位定在「`time` 原值」、并另存 `last_ctime` 审计的取舍）；`last_status`/`last_rows`/`last_fetched_at` 记最近一次该票结果。
- **何时写/读**：`repository.upsert_stock_notice_cursor`（`watermark_ts = GREATEST(旧, 新)` 不回退、NULL 忽略）；`repository.load_stock_notice_cursors` 每轮开跑前按池内票批量读（CLI 写路径内部状态，不叫 `select_*`）。**失败票不写游标**（水位原样保留，下轮幂等重取）；`watermark_ts IS NULL` 即「从未成功采过」→ 该票本轮只取最新一页。
- **获取边界**：本地运行史，上游无对应端点、不可从上游重建；同数据第二轮 `new_rows=0`、1 请求/票（游标幂等由 `tests/cli/test_stock_notice_cli.py` 覆盖）。
- **fuyao 分级**：**C（本地系统记录）**——增量水位是本地事实，非上游事实。

#### `stock_notice_pool`

- **含义/键**：重点池快照，业务键 `(pool_date, stock_code)`；`thscode` = 上游查询入参形态（`<6 位>.<SH|SZ|BJ>`，北交所旧码先归一 920 新码）；`sources` = 池来源标签（逗号分隔、固定顺序 `zt_pool`/`hot_pool`/`lhb_basic`/`amount_top75`）；`amount_rank` = 来自当日成交额前 75 时的名次（1..75），否则 NULL。
- **四个来源口径（写死，可复算）**：`zt_pool` = `zt_pool.trade_date = pool_date` 且 `pool_type ∈ ('zt','dt','zb')` 的 code；`hot_pool` = `hot_pool.snap_date = pool_date`（采集时刻的上海自然日快照，与目标日同日才计入）；`lhb_basic` = `lhb_basic.trade_date = pool_date`；`amount_top75` = `stock_daily_qfq.trade_date = pool_date` 的 `amount` 降序前 75（复用共享只读 `select_amount_rank`：`amount IS NULL` 剔除、同额按 `stock_code` 升序决胜，沿用 daily-review #294「成交额前 75」口径；**`stock_daily_raw` 未参与**——票面「`stock_daily_qfq` / `stock_daily_raw` 当日 `amount` 降序」按「与 #294 同一口径」收敛为只读 `stock_daily_qfq` 一张表，raw 仅内部事实、不形成公共排行口径）。
- **何时写**：`tools_notice.fetch_stock_notice` 每轮先 `compute_notice_pool`（**纯读四源**）再 `repository.replace_stock_notice_pool_day` 按 `pool_date` **整日 DELETE + INSERT 原子替换**，落**完整定义**的 code 列表（`rows is None` 保留旧行、空列表删空该日；同 code last-wins 去重）；`--limit` 只截断本轮实际请求的票数（按 `stock_code` 升序取前 N）并在输出与台账披露 `partial_run`，**不改池定义**；无法映射 `thscode` 的 code（如 900xxx 沪 B）跳过并列进输出/台账 `unmapped`。
- **用途与边界**：让「为什么只采这些公告」可复算可查（`sources` + `amount_rank` + 四张源表当日行即可复算并集）；本地派生快照，不是上游事实；跨日互不覆盖。
- **fuyao 分级**：**C（本地派生）**——池是本地四表的并集，上游无对应端点。

#### `conclusions`

- **含义/键**：agent 生成的 JSON 结论，键 `(subject_type, subject_code, trade_date, conclusion_type)`。
- **何时写/读**：skill 调 save_conclusion 写入；query_conclusions 和 skill 间引用读取。payload 结构由 skill 自报，server 不校验语义。
- **字段来源**：主体、业务日、类型和 payload 都是本地业务产物；created/updated 为 M。
- **获取边界**：同键 upsert 会覆盖旧 payload 且无版本历史；可重复保存相同 JSON，但不能从证券上游重建 agent 文本和判断。
- **fuyao 分级**：**C（本地业务产物）**——agent 结论不能从证券上游重建（ADR 0026 §2）。

#### `collection_log`

- **含义/键**：采集、导入、自算、拒收和计划缺席的 append-only 台账，仅代理 id，无业务唯一键。
- **何时写/读**：各写路径执行动作时记录；就绪归因、断点续跑和 `zt_pool` 每日一次守卫（section 级）读取。`sw_board_valuation` 区间回补（issue #501）按季度窗口落账（`trade_date`=窗口尾日、`detail='range_backfill: <起>-<止>'`，熔断跳过的窗口同样记 error 台账）。内部日线使用 `stock_daily_raw` 与 `stock_daily_qfq` sections 分别记录全市场 raw 和 qfq 初始化/追加；qfq 事务状态与事件防重分别由 `qfq_backfill_commit`、`stock_qfq_event` 承载，不用本表代替。#223 `direct-export` 冻结申万/zt_pool 对应台账，`direct-restore` 恢复该数据族的台账快照并另写本地恢复报告，不伪造一次新采集。
- **字段来源**：section/status/source/rows/error_kind/detail 都是一次动作的 M 摘要，detail 不是原始响应。
- **获取边界**：故意非幂等，每次动作新增行；历史行只描述当时动作，不等于当前 pending 或覆盖状态，精确运行史只能由本地备份恢复。
- **fuyao 分级**：**C（本地系统记录）**——本地 append-only 台账，无对应上游端点；B 级降级动作的归因只能写在本表 `detail`（ADR 0026 §5.5）。

### 4.5 打新日历

#### `ipo_calendar`

- **含义/键**：A 股打新日历（**唯一源**同花顺官方 fuyao 的 `GET /api/a-share/ipo/calendar-list`，issue #332 / Spec #309 D7 拍板）。业务键 `(market, thscode, subscription_date)`：`market` ∈ `sh_sz`（沪深）/ `bj`（北交所），`thscode` 为上游原值（如 `301698.SZ` / `920316.BJ`），`subscription_date` 是**申购日**（日期主轴）。`status` ∈ `upcoming`（即将申购）/ `subscribable`（可申购）/ `awaiting_listing`（待上市）**只作列**，不进业务键——同一只票在 3 个阶段查询里都会被返回，所以写入一律幂等 upsert。
- **日期轴**：`subscription_date`（申购日）为主轴 + `listing_date`（上市日，**可空**）。两者上游都给 `yyyy-MM-dd`，落库统一规范化为 `yyyymmdd`（与库内既有日期列同形）。`listing_date` 上游 `null` = **未确定**，落库原样 NULL，**不补造、不推算**；上游最新观测给 `null` 时写 NULL（last-wins），不保留旧值。
- **单位：`issue_price` 是「元」**——它是**发行价、是价格不是金额**，**ADR 0006 的万元约定不适用**，映射层**不 ÷10000**、不换算（本表唯一的数值列，就是价格；勿把它当金额列处理）。无量/额/率字段。
- **字段来源**：上游 `item[]` 字段逐字 `thscode`/`ticker`/`name`/`subscription_code`/`subscription_date`/`listing_date`/`issue_price`，全部原值落库（`name` 是展示名，不过滤 ST、不规范化；`subscription_code` 可与 `ticker` 不同，实测 `688815.SH` 的申购代码为 `787815`）；`market`/`status` 取查询入参（响应 `data.market`/`data.status` 有回显但与入参不符即拒收）；`source` 恒 `'fuyao'`。业务键 `thscode`/`subscription_date` 缺失或日期形态不可解 → **整组拒绝**（不伪造键、不静默当「未确定」）；上游不给的字段（中签率 / 上市涨幅等）**不落列、不伪造**。
- **何时写/来源**：CLI `qstock-scheduler ipo-calendar`（无参数，每日一次）经 `tools_ipo.fetch_ipo_calendar` → `adapters/fuyao_adapter.py` `FuyaoAdapter.fetch_ipo_calendar` → `repository.upsert_ipo_calendar` 写入；每轮串行采 **2 market × 3 status = 6 请求**（单组单次请求即全量，无分页、无 `date_ms`），**每组**成功后即 `ON CONFLICT (market, thscode, subscription_date) DO UPDATE`（`IPO_CALENDAR_FIELDS` 9 列 + `source`，组内业务键重复 last-wins 去重，**不做任何整日删除**——本表是「按天采即积累」的日历）；6 组**各自独立成败**（失败组入 `partial_error`，全败 error；连接级全败 → `upstream_unreachable` + retry_advice）；缺 `HITHINK_FINANCE_API_KEY` / 上游 `2003`（配置错误）与 `daily_limited` **立即停轮**、不再发后续组请求（未发请求的组标 `skipped`），配置错误不写任何行、不回退；写路径显式 `ensure_schema`。台账 section `ipo_calendar`（`collection_log.trade_date` 记**执行时刻的上海自然日**，非交易日也照常采；`rows` = 本轮 upsert 的业务键行数）。
- **读方**：本轮**只 CLI 可查**（不加 MCP 工具：新增工具要改 ADR 0022 的固定工具数，另立票）；MCP 只读白名单按 `scripts/mcp_pg_role.sql` 放行 `SELECT`、无写权限，表只由 CLI 写。
- **获取边界（深度声明）**：官方文档未写历史深度 → **按天采即积累；过去的新股日历不可回补**（上游只提供「此刻」的 2 market × 3 status 日历，没有日期/区间参数）。因此本工具**没有日期参数**，也**不尝试历史回补**。限流复用 ADR 0024 的未验证缺省（串行 0.5 秒、限流/网络各 `(1,2,4)` 秒最多 3 次重试、`daily_limited`/`2003`/`1xxx`/`2xxx` 立即致命不重试），秒限额/日额度/并发上限**待验证**。手册 `docs/ipo-calendar-cli.md`。
- **fuyao 分级**：**未进 #300 的 23 表分级**（本表 #332 新建）——唯一承载源就是 fuyao，没有「替换」问题；按天采即积累，过去时点不可回补，只能备份恢复保住已采行。
- **鲜度与真实样本（2026-12-20 13:36–13:40 CST，单样本）**：三次串行请求（`sh_sz/upcoming`、`bj/upcoming`、`sh_sz/awaiting_listing`，间隔 1.5 s，HTTP 200 全部 `code=0`）实测字段形状与上表一致：`item[]` 恒 7 字段且 `thscode` 恒有值；`subscription_date` 为 `yyyy-MM-dd`；`listing_date`/`issue_price` 未确定时为 `null`（`sh_sz/awaiting_listing` 两条样本给出 `issue_price` 28.08 / 88.7）；`data.market`/`data.status` 回显查询参数。**单样本只代表当次**，不外推上游稳定性、限流额度或全市场体量（每组行数随申购排期逐日变化）。

### 4.6 三大报表（#331）

三张表同构：业务键 `(thscode, report_period, report_type)`、字段口径与获取边界相同，逐表差异只在业务列集（利润表 13 / 资产负债表 7 / 现金流量表 6）。方案定为**三张表**而非一张表 + `statement_type` 枚举；上游三个 `-batch` 端点 ↔ 三张表 ↔ 三条台账 section 一一对应；**`financials/indicators` 不落库**（O3）。

#### `income_statement`

- **含义/键**：同花顺官方 fuyao **利润表**的自有事实表（#331，Spec #309 D8 拍板「需要落库」），业务键 `(thscode, report_period, report_type)`；13 个业务科目 `operating_income`、`operating_costs`、`operating_expenses`、`sales_fee`、`manage_fee`、`research_and_development_expenses`、`operating_profit`、`interest_expenses`、`profit_total`、`income_tax_expense`、`net_profit`、`parent_holder_net_profit`、`basic_eps`。方案选三张表而非一张表 + `statement_type` 枚举：三报表字段集互不相同（合表要 20 个稀疏可空列）、端点↔表↔台账 section 一一对应、不引 PostgreSQL ENUM（幂等迁移与回滚保持纯 `CREATE TABLE/INDEX IF NOT EXISTS`）。
- **日期轴**：业务轴是 `report_period`（报告期末日 `yyyymmdd`，由 `period_end_ms` 按 Asia/Shanghai 折算）；`period_end_ms`（报告期末）与 `report_date_ms`（披露日）是**毫秒戳原值**，不当 `yyyymmdd` 处理、不互换。`report_type` ∈ `annual`/`quarterly` 是上游 `period` 入参原值（`annual` 仅 Q4/FY 的年度累计值、`quarterly` 是年累计到该季的值）→ 同一 `report_period` 的两个 `report_type` 是口径不同的**两行**。台账 `collection_log.trade_date` 记**执行时刻的上海自然日**（报表没有交易日轴）。
- **何时写/来源**：CLI `qstock-scheduler financials-store --codes A,B [--period annual|quarterly|both] [--limit 1..20] [--statements income,balance,cash_flow]` → `tools_financials.fetch_financial_statements` → `adapters/fuyao_financials_adapter.py`（`FuyaoFinancialsAdapter.fetch_batch`，`income-statements-batch`）→ `repository.upsert_financial_statement_rows` 按业务键幂等 upsert（重跑覆盖上游最新值、不新增行、不删旧键；`created_at` 保持首次落库时间；同批同键 last-wins 去重并告警）；写路径显式 `ensure_schema`（ADR 0022）。逐报表独立成败，全败 error；三表全无行是 empty（`no_data_for_date`）；**有失败且该表一行未落记 error**（不冒充 empty）；缺 Key/`2003`（配置错误）与 `daily_limited` **立即停轮**。不并发。
- **读方**：MCP 只读 `query_financials`（#434；三表、`quarterly` Q1–Q3 单季差分、`annual` FY 去重、`as_of_date` 法定披露截止日保守 PIT 过滤并声明 `report_date_ms` 不可信）；daily-review close 财报消费（#439）只经该工具只读消费（`statement="income"`、`as_of_date=<trade_date>`，只作排雷+一致预期兑现门槛，不作增速排名预测因子/选股排序、不宣称预测力，缺失只记 `data_gaps` 不阻断核心）；上游同一端点重取即可逐科目回源对账。
- **字段来源**：业务列名**逐字照上游科目名**（不重命名、不聚合、不换算口径）；`report_type` 取请求入参；`fiscal_year`/`fiscal_period`/`period_end_ms`/`report_date_ms`/`currency` 上游原值；**12 个金额列上游原币元 ÷10000 → 万元**（ADR 0006，只在适配器映射层换算）；**`basic_eps` 是元/股，不是金额 → 不套万元**；上游 `null` 保持 NULL 不补零；`source` 恒 `'fuyao'`；`ticker`/`period` 不另落列；`-batch` 块级 `timestamp` 不落库（实测 = 该代码最新一期 `period_end_ms`，不是响应时刻）；业务键不成立的记录跳过并计数。
- **获取边界**：只用 `-batch` 端点 + `thscodes`/`period` 与窗口参数（`limit` 或区间 `start`/`end` 二选一；`thscodes` 传 1 个代码同路径）；`thscodes` 官方上限 **10 个代码**（重复代码占额度 → 先去重再按 10 个一批分批）、`limit` **1..20**（默认 4）；区间模式 `start`/`end` = **毫秒戳（东八区）闭区间**、跨度 ≤10 自然年、与 `limit` 互斥（2026-12-21 探针核实：8 位 `yyyymmdd` 静默空、连字符报 `1002`；10 年 `quarterly` 40 行 + `annual` 10 行；issue #342）；**日额度未公布** → 先白名单 5–20 只跑通再放量。**`financials/indicators` 不落库**（O3，24 个 `index_id` 的加权/扣非/同比基期公式文档未给；指标继续只走 #312 `get_fundamentals` 的 `ths_financial_indicators` 透传 section）。限流复用 ADR 0024 的**未验证缺省**（串行 0.5 秒、限流/网络各 `(1,2,4)` 秒最多 3 次重试、`daily_limited`/`2003`/`1xxx`/`2xxx` 立即致命）；秒限额/日额度/并发上限与刷新时点**待验证**。手册 `docs/financial-statements-cli.md`。
- **fuyao 分级**：**不在 #300 的 23 表分级内**——这是 fuyao 官方报表的**直接落库**（无第二承载源，也没有「替换」问题），科目本就是同花顺口径、可回源重取（不属于 §3.2 不可重建清单）。V9 数据授权措辞已按 #310 D9 回写（API Key 由使用者自备、项目不承担数据再分发 → 授权顾虑解除，见 ADR 0026 §7）。
- **时点证据（2026-12-20 05:59:50–06:00:10Z，隔离测试库 `qstock_test_309_331`，单轮样本）**：`qstock-scheduler financials-store --codes 600519`（`--period` 缺省 both、`limit=4`，**6 个上游请求**，串行 + 内核 0.5 秒最短间隔）→ 三表各 8 行（`annual` 4 个年度 2022–2025 FY、`quarterly` 4 个期 2025Q4 + 2026Q1–Q3），`collection_log` 增 3 行（id 4/5/6，section = 三张表名，status=ok、source=fuyao、rows=8、`trade_date=20261220`，detail 记 `codes=1 batches=1 periods=annual,quarterly limit=4; rows=8; requests=2; request_ids=…`）。**回源抽查**（对同日 4 次探针响应）：本表 2025 FY 12 个金额列 = 上游元 ÷10000 精确相等、`basic_eps=65.66` 不换算、`period_end_ms`/`report_date_ms` 原值一致。**单轮样本只代表当次，不外推上游稳定性、限流额度或全量可用性**；生产库未写入。

#### `balance_sheet`

- **含义/键**：同花顺官方 fuyao **资产负债表**的自有事实表（#331），业务键 `(thscode, report_period, report_type)`；7 个业务科目 `assets_total`、`total_current_assets`、`non_current_nets_total`、`cash`、`accounts_receivable`、`total_debt`、`holder_equity_total`。表设计与键口径同 §4.6 开头（三张表，不引 ENUM）。
- **日期轴**：同 `income_statement`（`report_period` 报告期末日；`period_end_ms`/`report_date_ms` 毫秒戳原值；`report_type` 是上游 `period` 入参原值，同报告期末两类型两行；台账 `trade_date` = 执行时刻的上海自然日）。
- **何时写/来源**：同 `income_statement`（`balance-sheets-batch` 端点；`repository.upsert_financial_statement_rows` 按业务键幂等 upsert；写路径显式 `ensure_schema`；逐报表独立成败 + 停轮语义见 §4.6 开头与手册）。台账 section = `balance_sheet`。
- **读方**：MCP 只读 `query_financials`（#434；`quarterly` 为时点值不做差分、`annual` FY 去重、`as_of_date` 保守 PIT 过滤）；daily-review close 财报消费（#439）仅只读排雷/兑现门槛（缺失/空字段披露不伪造）；可回源核对。
- **字段来源**：7 个业务列名**逐字照上游科目名**，全部是**金额列**（上游原币元 ÷10000 → 万元，ADR 0006）；元信息列口径同 `income_statement`；上游 `null` 保持 NULL 不补零（实测 000001.SZ 的 `total_current_assets`/`non_current_nets_total`/`cash`/`accounts_receivable` 为 null）；`source` 恒 `'fuyao'`；业务键不成立的记录跳过并计数。
- **获取边界**：同 `income_statement`（`-batch` + `thscodes` ≤10 / `period` / `limit` 1..20 或区间 `start`/`end` 毫秒戳 ≤10 自然年，二选一互斥；限流未验证缺省待验证）。手册 `docs/financial-statements-cli.md`。
- **fuyao 分级**：同 `income_statement`（fuyao 官方报表直接落库、唯一源、可回源重取、不在 #300 的 23 表分级内）。
- **时点证据（同日单轮样本）**：2026-12-20 隔离测试库三表各 8 行、台账 3 行（含本表 section）；**回源抽查** 600519.SH 2025 FY 7 个金额列 = 上游元 ÷10000 精确相等（`assets_total` 303,834,844,021.44 元 → 30,383,484.402144 万元）。不外推长期稳定性与额度。

#### `cash_flow_statement`

- **含义/键**：同花顺官方 fuyao **现金流量表**的自有事实表（#331），业务键 `(thscode, report_period, report_type)`；6 个业务科目 `act_cash_flow_net`、`invest_cash_flow_net`、`financing_cash_flow_net`、`pay_fixed_assets_etc_cash`、`pay_dividends_profits_interest_cash`、`cash_equivalents_net_addition`。
- **日期轴**：同 `income_statement`。
- **何时写/来源**：同 `income_statement`（`cash-flow-statements-batch` 端点；台账 section = `cash_flow_statement`）。
- **读方**：MCP 只读 `query_financials`（#434；单季差分 Q1–Q3 / `annual` FY 去重、保守 PIT 过滤）；daily-review close 财报消费（#439）只读且缺失/空字段披露不伪造；可回源核对。
- **字段来源**：6 个业务列名**逐字照上游科目名**，全部是**金额列**（元 ÷10000 → 万元；**负值保留符号**，实测 `financing_cash_flow_net=-40316159517.78` 元 → `-4031615.951778` 万元）；元信息列同 `income_statement`；上游 `null` 保持 NULL 不补零；`source` 恒 `'fuyao'`。
- **获取边界**：同 `income_statement`。手册 `docs/financial-statements-cli.md`。
- **fuyao 分级**：同 `income_statement`。
- **时点证据（同日单轮样本）**：2026-12-20 隔离测试库三表各 8 行、台账 3 行（含本表 section）；**回源抽查** 600519.SH 2026 Q3 6 个金额列 = 上游元 ÷10000 精确相等。不外推长期稳定性与额度。

### 4.7 妙想增强槽位（#442 / T8，ADR 0037）

两表均为妙想 mx-data 窄池规格化落库的**原始事实**（含本地元数据列）；只经固定 CLI `qstock-scheduler mx-consensus` / `mx-flow` 或 `close` 两个非核心 section `mx_consensus` / `mx_flow` 写入（`MxClient` + `MxQuota`，`mx-data` 计数），不调用 `mx_search`，不改 MCP `mx_query` proxy 语义。**非预测因子、非核心槽位**，缺失只披露不阻断收盘复盘核心就绪。只读 MCP 查询面已注册（#443/T9）：`query_consensus_forecast` / `query_stock_fund_flow`（共享只读模型 `qstock_core/read_model/mx_slots.py` + `server.py` 薄包装，只经 `MCP_PG_DSN` 作用域纯读，不触发 MX/上游、不写库、不执行 DDL、无写入口；受限角色 `scripts/mcp_pg_role.sql` 只读白名单 30→32 张含两表）。

#### `consensus_forecast`

- **含义/键**：机构一致预期（`src/qstock_cli/sql/036_consensus_forecast.sql`），业务键 `(stock_code, as_of_date, target_fiscal_year)`；附索引 `(as_of_date, stock_code)`。`stock_code` 6 位 A 股代码；`as_of_date` 为上游日度 `headName` 中 `≤ 采集日（Asia/Shanghai 自然日）` 的最大日期 `yyyymmdd`（未来日前向填充点过滤，不落库）；`target_fiscal_year` 预测年度（按 `as_of_date` 所在自然年 = FY1、FY2=+1、FY3=+2 滚动推断，**待官方确认**）；`query_version` 固定模板版本（当前 `mx-consensus-v1`，正文逐字固化自 T7P 2026-12-25 探针）。
- **单位**：`net_profit_forecast_wan` 万元（`rawTable` 上游元 ÷10000，`numeric(20,4)`）；`yoy_pct` 为百分数值**原值**（不除以 100，验证时按 `FY2/(1+yoyFY2/100) ≈ FY1`，相对误差容差 0.5%）；数值只读 `rawTable`，不读取 `table` 展示串。
- **日期轴/获取边界**：窄池 = 当日 `stock_daily_qfq` 成交额前 75（复用 `select_amount_rank`，不二次过滤）；当日窄池不可得时回退最近一个有 qfq 非空成交额行的交易日并披露 `pool_date`/`pool_fallback`，无任何 qfq 行 → 零请求 + 台账 `error`（`pool_unavailable`）。TTL 14 自然日（仅认成功落库 `fetched_at` 的上海自然日；无行最先、最久未取优先、并列 `stock_code` 升序），每日预算 25 只（5 批 × ≤5 只），超预算顺延次日并披露 `deferred_codes`；每批 ≤5 只、串行、批间静默 ≥8 秒（保守缺省，长期待验证）；连续 3 个连接级失败熔断停轮，配额触顶/配置错误立即停轮零重试。`--codes` 仅窄池子集强制刷新补采（仍受预算约束），无 `--date` 历史；不开放 p4/PIT 回填。
- **写方/读方/台账**：写方 `tools_mx_consensus.fetch_consensus_forecast` → `repository.upsert_consensus_forecast_rows`（同 `(stock_code, as_of_date, target_fiscal_year)` 重采 upsert 覆盖预测值/`query_version` 并刷新 `fetched_at`；不同 `as_of_date` 逐日向前积累）；台账 section `consensus_forecast`。读方 MCP `query_consensus_forecast`（#443/T9；参数 `stock_code?`、`as_of_date?`、`target_fiscal_year?`、`limit` 缺省 200/上限 1000）：**缺省每只股票返回库内最新 `as_of_date` 行**（同一 as_of 的各 `target_fiscal_year` 行全部返回，不退回更旧 as_of 补行），传 `as_of_date` 按该日严格过滤；行序 `stock_code, as_of_date, target_fiscal_year` 升序、`limit` 截断；行含 `stock_code`/`as_of_date`/`target_fiscal_year`/`net_profit_forecast_wan`（万元）/`yoy_pct`（百分数值原值）/`fetched_at`/`query_version`；空结果 `count:0` 非错误；只经 `MCP_PG_DSN` 纯读、不触发 MX/上游、无写入口。实体缺漏/多塞以 `partial_error`（`missing_codes`/`unexpected_entities`）披露且已校验行照落；硬校验失败整批零行 + `error`。历史 as-of 序列不当 PIT、不回填，上线后自造。
- **测试/证据**：fake `MxClient` fixture + 隔离 PG（`tests/adapters/test_mx_consensus_adapter.py`、`tests/cli/test_mx_consensus_cli.py`、`test_mx_storage_ddl.py`）；T7P 单轮只读探针报告与工件 `docs/research/2026-12-25-mx-consensus-template-probe.md`；**本票零真实 MX 请求、无生产写入**；FY 映射、单问句 5 上限边界、≥8s 长期稳定性均待验证。

#### `stock_fund_flow`

- **含义/键**：个股主力资金流当日截面（`src/qstock_cli/sql/037_stock_fund_flow.sql`），业务键 `(trade_date, stock_code)`；索引 `(trade_date, reason)`。`trade_date` 必须等于当日采集日 `yyyymmdd`；`as_of_ts` 为上游实时块分钟戳（Asia/Shanghai 解析为 `timestamptz`）；`reason` 为固定顺序逗号连接的触发规则词表 `new_in`、`new_in_streak`、`vol_surge`、`gain_top5`、`loss_top5`。
- **单位**：`main_net_inflow_wan` / `super_large_net_inflow_wan` 万元（`rawTable` 上游元 ÷10000，`numeric(20,4)`）；只读 `rawTable`，`unit="1"`、`unitName="元"`。
- **日期轴/获取边界**：只落当日；当日 `stock_daily_qfq` 无行 → 零请求、台账 `error`（`pool_unavailable`）、零业务行（**不沿用一致预期的 `pool_date` 回退**）。触发子集由当日窄池前 75 现算并集去重、`stock_code` 升序、每批 ≤5 只、**不截断**：`new_in`（今日新进前 75）、`new_in_streak`（昨日新入且今日仍在前 75）、`vol_surge`（当日 `amount` 严格 > 前 10 个交易日不含当日均额 × 1.5，不足 10 日/缺失不触发）、`gain_top5`/`loss_top5`（当日窄池 `change_percent` 降序/升序各前 5，并列 `stock_code` 升序）；前日/昨日榜由 `stock_daily_qfq` 历史 `amount` 现算，不存快照表。触发空集 → 零请求、台账 `empty`（`no_trigger`）。硬校验：实时分钟戳日期为采集日且 ≥15:00:00、`field.startDate` == 当日、行/条件窗口 `trade_date` == 采集日，任一不符整批拒收；实体白名单只留请求批内 `.SH`/`.SZ`，`.HK`/`.US` 等剔除并记 `unexpected_entities`；缺漏按 `partial_error` 披露，已校验行照落；不开放 p4 历史回读。
- **写方/读方/台账**：写方 `tools_mx_flow.fetch_stock_fund_flow` → `repository.upsert_stock_fund_flow_rows`（同日重跑覆盖刷新 `fetched_at`，跨日互不覆盖）；台账 section `stock_fund_flow`。读方 MCP `query_stock_fund_flow`（#443/T9；参数 `trade_date?`、`stock_code?`、`limit` 缺省 200/上限 1000）：`trade_date` 缺省取库内最新交易日截面（只返回该单日行、不混日期），缺日/空结果 `count:0` 非错误；行序 `trade_date, stock_code` 升序、`limit` 截断；行含 `trade_date`/`stock_code`/`main_net_inflow_wan`/`super_large_net_inflow_wan`（万元）/`as_of_ts`/`reason`/`fetched_at`；只经 `MCP_PG_DSN` 纯读、不触发 MX/上游、无写入口。独立 `mx-flow` / close `mx_flow` 子集补采（`--codes`），不开放 `--date`。
- **测试/证据**：fake `MxClient` fixture + 隔离 PG（`tests/adapters/test_mx_flow_adapter.py`、`tests/cli/test_mx_flow_cli.py`、`test_mx_close_sections.py`）；**本票零真实 MX 请求、无生产写入**；20:30 close 时点分钟戳形态/日期与长期批量节奏待验证（#420 仅 15:30 单样本）。

## 5. 每日复盘：当前实现与目标消费

> 本节列出每日复盘的现役消费实现与已确认边界。ADR 0034（#385）的收盘复盘核心输入规则经 ADR 0035（#421/#433）修订为 3 槽 + 日线覆盖判据，已随 `review_runner.py` 与 `skills/daily-review/SKILL.md` 同步生效；本字典与两者保持同一口径。

| 逻辑事实 | 当前实现 | 目标消费 |
| --- | --- | --- |
| 个股前复权日线 | `query_daily_qfq` 纯读 `stock_daily_qfq` | 初始化来自 baostock 纯 `2` 响应；每日新增使用 raw_identity，事件重锚使用 local_reanchor；pending、混合隔离和 Universe 排除必须披露 |
| 周线趋势成色标签（#439） | `query_weekly_qfq`（#434：`aggregate="breadth"` 服务端规范周末日/广度聚合 + 逐股 `rows`）；`review_runner` 消费块 `weekly_labels` | **#439 现役（close 模式）**：runner 只经该 MCP 只读消费（不直查 SQL、不重算/改写 `stock_weekly_qfq`）；`dist20 = close/MA20周 − 1`（分层主口径）、`bias10 = close/MA10周 − 1` 仅作乖离风控阈值（>15% 警戒、>20% 禁追买、>30% 高危）、`ret4` 近 4 周涨幅及自身历史分位、`w_bull = close > MA10周 且 MA10周相对 4 周前上行`；仅用规范周末日（ISO 周分组、当周行数 ≥1000 的最后一个交易日）、非规范周不参与、缺周不插值；报告强制声明只作结构成色与风控阈值、不作下周涨跌择时器；缺失/空结果只记 `data_gaps`、不阻断核心 |
| 财报排雷 / 一致预期兑现门槛（#439） | `query_financials`（#434：`quarterly` Q1–Q3 单季差分、`annual` FY 去重、`as_of_date` 法定披露截止日保守 PIT 过滤 + `pit_basis` 声明）；`review_runner` 消费块 `financials` | **#439 现役（close 模式）**：runner 只经该 MCP 只读消费（`statement="income"`、`as_of_date=<trade_date>`；不直查 SQL、不触发上游、不换算单位）；只作排雷 + 一致预期兑现门槛（Q4 环比门槛、低 PE 陷阱等按 Spec/研究界限表述），不作增速排名预测因子/选股排序因子、不宣称预测力；银行 `operating_costs`/研发 100% NULL，毛利率与研发强度只算非银且缺失 `null` 不补零；`report_date_ms` 不可信、只用法定披露截止日保守近似并显式声明；金额万元（`basic_eps` 元/股）；缺季/缺行返回空字段并披露、不伪造；缺失/失败只记 `data_gaps`/`failures`、不阻断核心 |
| 指数收盘与历史 | `index_daily`：复盘日当日行承载收盘/涨跌幅/振幅/成交额，60 根序列承载均线、均额、区间位置、相关性与近 5 日序列；`market_indices` 仅作量比列可选原值来源（缺则「—」） | **收盘复盘（`mode=close`，ADR 0034，现役）**：指数核心事实统一以 `index_daily` 为准；9 个白名单指数目标日当日行齐全即该核心槽位就绪（不被旧 error 台账推翻），当日行不齐时查 `section="index_daily"` 台账归因（未采集/采集失败/上游确认无数据/台账 ok 但缺行异常披露）。60 根窗口深度单独检查，不足只降级受影响长窗指标并记缺口，不回判未采集；不用快照 `latest_price` 兜底收盘价或区间计算。`market_indices` 0 行不参与核心判定 |
| 市场广度与成交额 | `query_amount_rank` 响应 `market_summary`（`stock_daily_qfq` 当日全市场、排除北交所的 up/down/flat/no_change、等权收益、成交额合计与 pending/混合隔离披露）；`review_runner` 主口径 `market_daily`；`market_snapshot` 仅交叉披露 | **ADR 0035 现役**：主口径由日线聚合承担；台账 `stock_daily` 为 `ok` 且 `query_amount_rank(trade_date, limit=75)` 当日回满 75 行才就绪，覆盖不足按未采集/采集失败计入永久缺失分子、台账 ok 但名单为空/骤降记异常缺口披露；`market_snapshot` 移出核心，缺失只记 `data_gaps`、存在时两口径家数差并列披露不混算 |
| 成交额前 75 | `query_amount_rank(trade_date, limit=75)`（`stock_daily_qfq.amount` 降序；`rows` + `details`） | **ADR 0035 现役**：前 75 名单来自日线全市场重排，不再读快照排序；名称在受限角色下可为空（不依赖未授权 `stock_list` 读权） |
| 个股时点截面 | close 不再把 `market_snapshot` 作核心输入；`midday` 仍按午市既有用法读快照 | **ADR 0035 现役**：`market_snapshot` 移出收盘复盘核心输入，缺失只记 `data_gaps`、不触发核心补采/中止；`midday` 行为不变 |
| 指数实时截面 | close 不将 `market_indices` 作为核心输入 | **不进收盘复盘核心输入或就绪判定（ADR 0034，现役）**；仅保留 #288 D9 的量比列原值来源（有则显示、缺则「—」并只记一条汇总量比缺口，当日不自动触发补采，禁用 K 线附带实时报价块量比与换手率冒充）。`midday` 模式仍按现行整表截面读取 |
| 涨停/连板 | `zt_pool` 为收盘复盘核心探针；`strong_stocks` 为非核心参考项（不探测、不进永久缺失分子）；正文连板梯队与晋级率读 `limit_up.close` | **`zt_pool` 保留为核心输入（ADR 0034）**；`strong_stocks` 已移出收盘复盘核心探针、核心补采与核心中止（CLI 采集段保留），不引入自算跳过特殊归因标签，也不进永久缺失分子；连板结论仍以 `limit_up.close` 为准 |
| 龙虎榜 | basic + statistic + 两个 yyb 累计榜 | basic/detail 是按日期事实；统计和排行目标为查询时派生 |
| 市值/PE 归因 | limit-up-analysis 读 `market_snapshot` | 删除、独立增强，或另找明确基本面/股本事实；不得保留隐藏快照依赖 |
| 海外收盘锚点 | `overseas_daily`：仅正式收盘、原始不复权价；固定 23 只白名单；`global-close` 独立 CLI（非核心） | 非核心「海外先行变量」（ADR 0038）：缺失或滞后只披露、**不阻断收盘复盘就绪**；不进 A 股个股/板块隔夜荐股预测打分。报告正文固定只展示 4 锚点 `SOX`/`IXIC`/`NVDA`/`HXC`（其余 19 只只落库/查询面可查）；MCP 只读面 `query_overseas_daily` 已交付（T6 #440，含保守 `latest_trade_date`/`is_latest_expected`/`lag_note` 披露）；报告消费已交付（T7 #441，正文固定 4 锚点 + 时点/滞后披露、非核心不阻断、其余 19 只不入默认表） |
| 妙想一致预期 / 个股主力资金流（#444） | `consensus_forecast` / `stock_fund_flow`（妙想 `mx-data` 窄池规格化落库，`mx-consensus`/`mx-flow` 与 close 非核心 section `mx_consensus`/`mx_flow` 写）；MCP 只读 `query_consensus_forecast` / `query_stock_fund_flow` + `query_collection_log` 台账 detail | **#444 现役（close 模式；非核心增强槽位、非预测因子）**：runner 只经只读 MCP 消费（`query_consensus_forecast(limit=250)`、`query_stock_fund_flow(trade_date=<trade_date>, limit=200)` 与 `query_collection_log(section="consensus_forecast"/"stock_fund_flow")`，零外部请求/不直查 SQL/不触发 MX 上游），`summary.json.mx_consensus` / `mx_flow` + `render.md` 附节。一致预期只进「排雷 + 一致预期兑现门槛」小节（如 Q4 环比门槛、低 PE 陷阱等按 Spec/研究边界表述），资金流只作辅助交叉证据；**不作独立买点、不进隔夜预测打分或选股排序**。披露 `partial_error`/`missing_codes`/`unexpected_entities`/`deferred_codes`/TTL 14 自然日/样本数/`pool_date`/`pool_fallback`/`fetched_at` 年龄（上海自然日保守计，资金流无 TTL 定义 >0 天视为旧数据）；缺失/未采/MX 故障/旧数据只记 `data_gaps`/披露、不阻断核心复盘、不进 `failures`；`midday` skipped 零查询 |
| 资讯 | `news_items` 可选 | 保持可选，不作为行情数字来源 |

## 6. Skill 消费导航

| 使用方 | 当前入口 | 数据使用规则 |
| --- | --- | --- |
| **daily-review** | MCP query + 当日缺失时固定 CLI 补采后经 MCP 重查（历史模式与盘中禁一切采集/写 CLI）+ indicator-tools 管道 | 读取逻辑事实，不直连 PG。历史模式禁用采集/写 CLI 与 `mx_search`。**ADR 0035 现役**：收盘复盘核心输入为 3 槽 `market_boards`/`zt_pool`/`index_daily` + `stock_daily` 日线覆盖判据（台账 `stock_daily` 为 `ok` 且 `query_amount_rank(trade_date, limit=75)` 回满 75 行），`market_snapshot` 移出核心、缺失只记 `data_gaps`，`market_indices` 与 `strong_stocks` 仍为非核心；主口径广度/量能取 `stock_daily_qfq` 全市场聚合（剔北交所），前 75 取 `query_amount_rank`，快照仅交叉披露；当日模式核心 `index_daily` 缺行经 `qstock-scheduler index` 补采后 MCP 重查，历史模式禁补采。 |
| **daily-review · 周线标签 / 财报（#439）** | 仅 MCP 只读：`query_weekly_qfq`（`aggregate="breadth"` 规范周末日轴 + 逐股 `rows`）/ `query_financials`（`statement="income"`、`as_of_date=<trade_date>`） | 不直查 SQL、不触发上游（零外部请求）；周线标签只作结构成色与风控阈值、不作下周涨跌择时器（规范周末日、缺周不插值）；财报只作排雷 + 一致预期兑现门槛、不作增速排名预测因子/选股排序因子（`report_date_ms` 不可信、法定披露截止日保守 PIT、银行只算非银、金额万元、缺季/缺行不伪造）；两类缺失只记 `data_gaps`/`failures`、不阻断核心复盘 |
| **daily-review · 妙想增强槽位（#444）** | 仅 MCP 只读：`query_consensus_forecast(limit=250)` / `query_stock_fund_flow(trade_date, limit=200)` + `query_collection_log(section="consensus_forecast"/"stock_fund_flow")` 台账 detail | 不直查 SQL、不触发 MX/上游（零外部请求）；两槽均非核心增强槽位、非预测因子，一致预期只进排雷 + 一致预期兑现门槛、资金流只作辅助交叉证据，不作独立买点、不进隔夜预测打分或选股排序；披露 `partial_error`/`missing_codes`/`unexpected_entities`/`deferred_codes`/TTL/样本数/`pool_date`/`fetched_at` 年龄；缺失/故障/旧数据只记 `data_gaps`/披露、不阻断核心复盘、不进 `failures`；`midday` skipped |
| **limit-up-analysis** | MCP query + 当日缺失时固定 CLI（`limitpool`/`snapshot`/`sw-boards`）补采后经 MCP 重查（历史模式与盘中禁一切采集/写 CLI）+ promote/deviation 管道 | zt_pool 是核心事件事实；strong、梯队、晋级率和营业部统计是派生结果。市值/PE 快照依赖需单独收口。 |
| **SEPA** | query_daily_qfq、query_index_daily、基本面透传、market_indices 降级、会话资讯 | 个股只读固定 qfq；不自动补抓，缺数据仅提示用户用固定 CLI 补齐后重跑。指数历史不足时才以快照近似并标注降级。pending、混合隔离和 Universe 排除必须进入结论。 |
| **indicator-tools** | stdin/stdout 管道 | 不访问数据库，不物化指标。输入契约由 `query_daily_qfq` 输出和技能文档共同维护；corr/deviation 分标的传递披露。 |

## 7. 常见误用

1. 在非授权入口用 `market_snapshot` 或 `market_indices` 请求历史日期（`market_snapshot` 快照不按历史日期回补；`market_indices` 非 close 入口仍被历史防线拒，close 显式历史 `market_indices` 也须按 ADR 0031 先过收盘门禁并经上游行级日期证明）；把 `market_snapshot` 当物理临时表，或误以为 `market_snapshot` 仍属收盘复盘核心输入（ADR 0035 已将其移出核心：缺失只记 `data_gaps`，存在时仅作与日线聚合的交叉披露）。
2. 把 `index_daily` 与 `market_indices` 混称为同一指数行情、比较两表总行数判断冲突；因 `market_indices` 当日 0 行或 `date_mismatch` 判收盘复盘指数核心缺失（指数核心看 `index_daily` 9 指数当日行，缺行查 `section="index_daily"` 台账；`strong_stocks` 0 行/缺失同样不进核心永久缺失分子）。
3. 把业务键 upsert 当成整日集合替换、历史可重取或本地可重算。
4. 把 `market_boards.board_code` 当物理唯一键；混合申万双级与退役行业/概念口径；把申万官网发布行当本地自算，或把 `query_sw_board_daily` 自算结果当 `market_boards` 落库行；只用 `source='swsresearch'` 判断全部申万官网数据。
5. 把 `lhb_basic.total_amount` 当全日成交额；它是买前五 + 卖前五席位合计。
6. 把 `lhb_stock_statistic.appear_count_3m` 当自然三个月统计。
7. 把 `lhb_yyb_most.buy_amount` 当纯买入额。
8. 用 `fetch_date` 连接历史 basic.trade_date，或把资讯 `fetched_at` 当发布时间。
9. 把 qfq 当固定物化历史；qfq 会随已确认的前向事件重锚，必须同时读取来源、锚日期和 pending。
10. 把 `upstream_qfq` 当作整行所有字段都来自上游复权计算，或把 `raw_identity` 新行当事件日前历史也已重锚；字段来源必须分别判断。
11. 把历史 `collection_log` 行当当前 pending，或对 rows 求和当表内现存量。
12. 把 `conclusions` 同键 upsert 当版本历史，或认为 agent 结论能从行情上游重取。
13. 把 `strong_stocks` 的计算公式当旧表重跑收敛保证；当前还需检查陈旧行清理。
14. 用当前 `stock_list` 或当前行业文件解释历史 Universe / 历史成分发布版本。
15. 把 `basic_eps` 当金额套万元（它是**元/股**），或把三张报表的业务列当「我们的派生指标」——它们是**上游原始科目**（未重命名、未聚合、未换算口径）；`financials/indicators` 的 24 个 `index_id` **不落库**（O3），只在 `get_fundamentals` 的 `ths_financial_indicators` 透传 section 里。
16. 把同一 `report_period` 的 `annual` 与 `quarterly` 两行当同一个数：`annual` 只有 Q4/FY 的**年度累计**值，`quarterly` 是**年累计到该季**的值，两者口径不同不可互换。
17. 把 60 分钟线「每交易日 4 根」当停牌日恒 4 根全 0 行（停牌日存在 0 行与返回 bar 双形态；0 行经日线 `tradestatus=0` 确认后不算缺口，有 bar 日仍须 4 个标准收盘时刻），或把停牌日有 bar 4 根当日线 `停牌占位行` 剔除，或把停牌日部分/错误 bar 用停牌豁免；把 `bar_time` 改写/截断或 `trade_date` 取上游 `date` 列。
18. 把周线 `local_derived` 的换手率/涨跌幅当上游周线恒等口径（换手率整周零成交记 0，否则对非 NULL 日换手率求和（全 NULL 时为 NULL）；首日 preclose 为空/0 时涨跌幅为 NULL），或以为本地聚合在所有周与上游必一致（上游自身存在假期周缺行/OHLC-量区间不一致异常，本地按日线自洽口径、不追改上游异常）；或以为混合隔离票会走上游周线补行（#380 起来源 B 已取消，混合隔离票无本地周线并披露，绝不发上游 `frequency=w`）。

## 8. 维护规则

- 新增表、修改业务键/日期轴、改变写方或读方、调整字段来源时，同步本字典和对应 DDL 头注。
- 修改现役 DDL 时，重新生成空库 schema SQL，并在两个一次性空库分别执行迁移 DDL 与安装快照，按 catalog 对比列、默认值、约束、索引和序列归属；不从带历史对象的业务库直接导出替代。
- 新增派生结果必须写明输入表、窗口、完整性条件、代码/种子版本，以及从空输入重建和旧表重跑两种行为。
- 新增“可重取一致”声明必须附真实限定样本证据；否则只记录入口能力和未验证状态。
- 业务库实测值、行数和 mode 是时点证据，不作为永久定义；报告不得记录真实 DSN 或用户名。
- 2026-11-18 只读核验发现 `lhb_stock_detail.id` 实际 integer、DDL bigserial，以及 `sw_industry_class` 迁移遗留列顺序差异。正式修复另立任务，本字典只记录事实。

## 9. 证据与相关文档

- [静态表语义研究](https://github.com/daanZao/q_stock_skills/blob/research/database-table-semantics-20261118/docs/research/2026-11-18-database-table-semantics.md)（issue #190）。
- [业务库只读核验](https://github.com/daanZao/q_stock_skills/blob/research/database-live-schema-20261118/docs/research/2026-11-18-database-live-schema.md)（issue #191）。
- 分类决策：issue #192；词汇同步到根 `CONTEXT.md`。
- 决策原因：ADR 0003（结论）、0006/0008（单位）、0007（错误语义）、0012（涨停与强势股）、0014–0017（龙虎榜）、0019（baostock 租约）、[0020](adr/0020-sw-boards-published-and-selfcalc.md)（申万官网发布、自算与 source 层级）、[0021](adr/0021-raw-qfq-event-reanchor.md)（对外 qfq、数据来源与前向事件）、[0024](adr/0024-zt-pool-fuyao-official-rest-and-unadjusted-price.md)/[0025](adr/0025-hot-pool-snapshot-at-collection-time.md)（zt_pool 换源 fuyao、hot_pool 热榜快照）、[0026](adr/0026-fuyao-source-grades-and-explicit-fallback-switch.md)（fuyao 分级结论与 B 级灾备显式开关）、[0030](adr/0030-minute-weekly-frequency-adjustment-split.md)（多频率 K 线：60 分钟上游 qfq 初始化与周线全本地自算）、[0037](adr/0037-mx-narrow-pool-normalized-storage.md)（妙想窄池一致预期/资金流规格化落库）——`auction_snapshot`（#328）沿用 0025 同族的「时点快照不可回补」语义与 0006/0008 单位规约，未另立新 ADR。ADR 0018 只作被取代决策的历史证据。
- 操作手册：`docs/daily-source-cli.md`、`docs/qfq-cli-design.md`、`docs/minute-weekly-qfq-cli.md`、`docs/index-source-cli.md`、`docs/sw-boards-cli.md`、`docs/lhb-source-cli.md`、`docs/financial-statements-cli.md`、`docs/auction-snapshot-cli.md`、`docs/mx-forecast-flow-cli.md`、[外部只读角色与读契约](vibe-qstock-read-contract.md)（`docs/vibe-qstock-read-contract.md`）。
