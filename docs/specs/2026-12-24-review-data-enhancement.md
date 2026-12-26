# Spec：复盘增强数据面——海外收盘锚点、妙想增强槽位与本地消费口径

Spec issue：[#431](https://github.com/daanZao/q_stock_skills/issues/431)；状态：待评审（`needs-triage`）
来源：wayfinder 地图 [#418](https://github.com/daanZao/q_stock_skills/issues/418)。
前置一手证据：研究 [#419](https://github.com/daanZao/q_stock_skills/issues/419)、[#420](https://github.com/daanZao/q_stock_skills/issues/420)；决策 [#421](https://github.com/daanZao/q_stock_skills/issues/421)、[#422](https://github.com/daanZao/q_stock_skills/issues/422)、[#423](https://github.com/daanZao/q_stock_skills/issues/423)、[#425](https://github.com/daanZao/q_stock_skills/issues/425)。已移出本轮范围的事项见地图 #418 的 Out of scope（不属本 Spec）。
配套 ADR：ADR 0035（已合入 `main`）、ADR 0036（已合入 `main`，PR [#430](https://github.com/daanZao/q_stock_skills/pull/430)、合并提交 `37992c9`）、本 spec 分支的 ADR 0037 / ADR 0038 草案与 ADR 0005 边界补充（ADR 0037/0038 按仓库 ADR 基线格式写 `Status: Accepted` 随分支呈交，随本 Spec 评审定稿）。
外部依赖（开放票，不属于本 Spec 的实现任务）：[#390 生产执行：baostock 60 分钟线全市场回填](https://github.com/daanZao/q_stock_skills/issues/390)。

本 Spec 只做规划与契约定稿，不执行生产采集、不回填业务库、不修改业务代码。

## 1. 目的与范围

把 `daily-review` 收盘复盘的数据底座从「纯 A 股收盘截面 + 临时妙想问答」升级为**可每日复现、口径边界清晰、风险排雷强于隔夜荐股**的数据面。范围分四块：

1. **本地消费口径（#421 / ADR 0035）**：快照退出收盘复盘核心输入；广度/量能/前 75 改由本地 `stock_daily_qfq` 日线聚合；新增断档指标、CLV、板块放量贴地暴跌探针、周线趋势成色标签；连板/晋级率一律读 `zt_pool` 原值并提供旧源错误行修复入口；财报与周线各开只读 MCP 工具。
2. **海外收盘锚点（#422 / ADR 0038 草案）**：固定 23 只白名单、纯新浪源、独立表 `overseas_daily`、独立 CLI `global-close`、只读 MCP `query_overseas_daily`；美股交易日为业务日期，仅存正式收盘原始事实，非核心、不阻断复盘。
3. **妙想增强槽位（#423 / ADR 0037 草案 + ADR 0005 边界）**：机构一致预期与个股主力资金流两槽均获批落库，共用窄池=当日成交额前 75；CLI 侧经 `MxClient` + `MxQuota` 规格化写入 `consensus_forecast` / `stock_fund_flow`，MCP 各开只读工具；均为非预测、非核心槽位。
4. **60 分钟线消费契约（#425 / ADR 0036）**：指数 60 分钟线独立入库 `index_minute60`（9 大指数、不复权、无 qfq/停牌豁免）；全市场个股聚合层沿用既有 `stock_minute60_qfq`；新增两个只读 MCP 工具；三层独立就绪、独立降级；个股 60 分钟全市场回填仍由 #390 跟踪，个股每日增量不在本 Spec。

任何「待验证」项不得写成已验证结论；所有用户决策阈值须在实现处注明是用户决策。

## 2. 领域模型

### 2.1 产物分类（原始事实 / 派生结果 / 系统记录）

| 产物 | 分类 | 业务键 | 写方 / 来源 | 读面 | 定位 |
| --- | --- | --- | --- | --- | --- |
| `overseas_daily` | 原始事实（仅正式收盘，原始不复权价） | `(instrument_code, trade_date)` | CLI `global-close`（新浪报价 / 新浪日 K） | MCP `query_overseas_daily` | 非核心「海外先行变量」 |
| `consensus_forecast` | 原始事实（妙想一致预期规格化落库；含本地 `as_of_date`/`query_version`/`fetched_at` 元数据） | `(stock_code, as_of_date, target_fiscal_year)` | CLI `mx-consensus`、`close` 非核心 section `mx_consensus` | MCP `query_consensus_forecast` | 非核心增强槽位 |
| `stock_fund_flow` | 原始事实（妙想个股主力资金流规格化落库；含本地 `reason`/`as_of_ts`/`fetched_at` 元数据） | `(trade_date, stock_code)` | CLI `mx-flow`、`close` 非核心 section `mx_flow` | MCP `query_stock_fund_flow` | 非核心增强槽位 |
| `index_minute60` | 原始事实（指数 60 分钟线，不复权） | `(index_code, trade_date, bar_time)` | CLI `index --frequency 60`、`close` 非核心 section `index_minute60` | MCP `query_index_minute60` | 指数层、非核心 section |
| `stock_daily_qfq` | 派生结果（既有前复权读模型） | `(stock_code, trade_date)` | CLI 既有 qfq 写链 | MCP `query_daily_qfq` / `query_amount_rank` | 本地广度/量能/CLV/前 75 主口径 |
| `stock_minute60_raw` / `stock_minute60_qfq` | 原始事实 / 派生结果（既有） | `(stock_code, trade_date, bar_time)` | 既有 CLI 多频率写链 | MCP `query_minute60_qfq` | 全市场聚合层与窄池逐股明细层 |
| `stock_weekly_qfq` | 派生结果（既有，`local_derived`） | `(stock_code, trade_date)` | 既有本地周线聚合链 | MCP `query_weekly_qfq`（含服务端聚合） | 周线趋势成色标签 |
| `income_statement` / `balance_sheet` / `cash_flow_statement` | 原始事实（既有，上游科目逐字） | `(thscode, report_period, report_type)` | 既有 CLI `financials-store` | MCP `query_financials` | 只作排雷 + 一致预期兑现门槛 |
| `market_boards` / `zt_pool` / `index_daily` | 原始事实（混合，既有） | 既有业务键 | 既有 CLI | 既有 MCP 读面 | 收盘复盘 3 核心槽位 |

- **不新增派生表**：CLV、广度、断档指标、周线标签、60m 六项指标全部在 runner/服务端查询时派生，不物化第二套口径。
- **不新增预测因子表**：一致预期与主力资金流不进隔夜预测打分、不作独立买点；财报信息不作增速排名预测因子（研究报告：单季增速对当日跌幅 R²≈0.01%）。

### 2.2 日期轴、时区与单位

- `overseas_daily.trade_date`：美股（`America/New_York`）实际交易日的 `yyyymmdd`，由上游自证（日 K `d` / 报价 `f25`），**禁止**用 A 股交易日或「A 股日 −1 自然日」推算。`quote_time`：上游实际收盘时间（含提前收盘日如 13:00 ET）按 `ZoneInfo("America/New_York")` 解析后转 UTC 存 `timestamptz`；历史日 K 回补行无时刻，`quote_time` 为 NULL，不伪造。
- `consensus_forecast.as_of_date`：上游日度 `headName` 中 `≤ 采集日（Asia/Shanghai 自然日）` 的最大日期 `yyyymmdd`；日度序列中的未来日前向填充点必须过滤。`target_fiscal_year` 按「`as_of_date` 所在自然年 = FY1、FY2=+1、FY3=+2」的滚动规则落列（由 yoy 恒等式推断，**待官方确认**）。
- `stock_fund_flow.trade_date`：A 股交易日 `yyyymmdd`，必须等于采集日；`as_of_ts`：上游实时块分钟戳按 Asia/Shanghai 解析为 `timestamptz`，作为时间归属证据。
- `index_minute60.bar_time`：上游 `time` 17 位原串（`YYYYMMDDHHMMSSsss`，bar 收盘时刻），`trade_date` 由前 8 位派生落列；标准时刻 `10:30 / 11:30 / 14:00 / 15:00`。
- 单位：A 股库内金额统一**万元**（ADR 0006）、成交量统一**股**（ADR 0008）；`overseas_daily` 保留上游原币价格（股票与 ETF 为美元原价、指数为点位），不换算人民币；`amount` 为上游美元成交额 ÷10000 → **万美元**（遵循 ADR 0006 的万元单位，币种仍为 USD、不换算人民币；指数行为 NULL），字典和 DDL 注释必须写明该原币与单位；`consensus_forecast.net_profit_forecast_wan`、`stock_fund_flow.*_wan` 为元 ÷10000 → 万元；`yoy_pct` 为百分数值（不除以 100）；`index_minute60.volume` 股 / `amount` 万元（与 `index_daily` 同口径，换算只在适配器映射层，待探针核对）。

### 2.3 完整性条件（可证明边界）

- **海外收盘**：写前用新浪日 K 最新行日期 `d` 与报价 `f25` 解析出的美东交易日对拍；两者一致且对应美股交易日已收盘才允许落库；不一致拒写（`date_mismatch` 语义）。盘中出现日 K 含当日动态 bar 而 `f25` 仍为上一收盘日时拒写。历史回补走日 K；日 K 无时刻列亦无官方昨收/涨跌幅字段，故回补行 `pre_close` / `change_percent` / `quote_time` 存 NULL，禁止用相邻收盘硬算。`fetch_method='quote'` 可补齐同日 `daily_k` 行的精度与官方字段；反向不允许降级覆盖。各标的历史深度以上游实际返回为准，不宣称自上市首日起全量。
- **一致预期**：每批严格 5 只（实测单问句实体上限 5，`tableTruncated=False` 不可信）；串行、批间静默 ≥8 秒；固定版本问句模板；落库前硬校验 **显式命中 FY1**、`FY2 / (1 + yoyFY2/100) ≈ FY1`（`yoyFY2` 为百分数值，容差 0.5%）、`headName ≤ as_of`（过滤未来日前向填充）；任一不过整批拒收（零业务行、台账 `error`）。数值只读 `rawTable`（水平表元 ÷10000 → 万元；`table` 展示串不采用）。历史 as-of 序列**不当 PIT、不回填**，PIT 只从上线之日起自造。
- **个股主力资金流**：只落当日截面；实时块分钟戳 ≥ 当日 15:00:00、`field.startDate` == 当日、`trade_date` == 采集日，三项任一不符整批拒收；只保留请求批内 `.SH/.SZ`，`.HK`/`.US` 等全部剔入 `unexpected_entities`；金额读 `rawTable` 元 ÷10000 → 万元；`p4` 历史区间回读首版不开放。
- **60 分钟指标数层**：`index_minute60` 每交易日恒 4 根标准收盘时刻（指数无停牌豁免），窗口 `20260101` 起；个股层沿用 ADR 0030/0036：有 bar 交易日恰 4 根标准收盘时刻，经 `stock_daily_qfq.tradestatus=0` 确认的停牌日上游可 0 行（单列 `suspended_no_row_days` 不计缺口），pending/混合隔离不判就绪。量一致性 `Σ4 bar.volume`（指数对 `index_daily.volume`）与 `Σ4 bar.amount`（对 `index_daily.amount`）容差 **相对 0.1% + 绝对 1 手**（工程阈值、待验证）；超差该标的不进 60m 聚合、逐条记缺口，不阻断整节、不拒收 raw。
- **周线规范周末日**：按 ISO 周分组，仅取当周行数 ≥ 1000 的最后一个交易日；行数不足的停牌占位伪周与未收全当周不参与任何周线标签，缺失不插值。
- **财报**：`quarterly` 为年累计，单季必须差分（Q1 取原值、Q2=H1−Q1、Q3=Q3−H1；`quarterly` 固定取 Q1–Q3、`annual` 取 FY 去重，20251231 两类型同值并存）；`report_date_ms` 不可信，历史时点过滤只用法定披露截止日保守近似并显式声明；银行 `operating_costs`/研发 100% NULL，毛利率与研发强度只算非银；金额已为万元；财报只作排雷与一致预期兑现门槛。

## 3. 新增表：DDL 要点

实施时按当时 `src/qstock_cli/sql/` 的下一个可用编号落盘并核对无并行占用（当前已用到 033；建议 `034_*.sql` 起；幂等 CREATE/约束按现役风格，回滚须先备份）。

### 3.1 `overseas_daily`（原始事实）

| 列 | 类型/约束 | 说明 |
| --- | --- | --- |
| `instrument_code` | `text NOT NULL` | 规范大写白名单代码（`SOX`/`IXIC`/`SPX`/`HXC`/`IWM`/`NVDA`/`TSM`/`ANT`/`MU`/`SPCX`/`AAPL`/`TSLA`/`AMD`/`AVGO`/`AMZN`/`META`/`SNDK`/`GOOGL`/`MSFT`/`WMT`/`NFLX`/`CRWV`/`PLTR`） |
| `asset_type` | `text NOT NULL` CHECK `index`/`etf`/`stock` | 4 指数 + 1 ETF + 18 个股 |
| `trade_date` | `text NOT NULL` | 美股交易日 `yyyymmdd` |
| `open, high, low, close` | `numeric(18,6)` | 不复权原始价（美元/点位）；报价 4 位小数，日 K 2 位小数；不换算人民币 |
| `pre_close` | `numeric(18,6)` | 仅 `fetch_method='quote'` 时由官方 `f26` 填入；`daily_k` 行必须 NULL，禁止相邻收盘推算 |
| `change_percent` | `numeric(12,4)` | 仅 `fetch_method='quote'` 时由官方 `f2` 填入（百分点）；`daily_k` 行必须 NULL |
| `volume` | `bigint` | 股；ETF/个股为上游原值（0/缺失→NULL）；指数行恒 NULL（上游 0/与快照不一致，不落 0 冒充成交） |
| `amount` | `numeric(24,4)` | 万美元（上游美元成交额 ÷10000；遵循 ADR 0006 万元单位、不换算人民币；指数行恒 NULL；0/缺失→NULL；字典注明 USD÷10000） |
| `quote_time` | `timestamptz` | 报价行上游实际收盘时间（按 `America/New_York` 解析后 UTC）；`daily_k` 行 NULL |
| `source` | `text NOT NULL DEFAULT 'sina'` | 唯一新浪源；腾讯只作人工/显式对拍，妙想不进自动链 |
| `fetch_method` | `text NOT NULL` CHECK `quote`/`daily_k` | 获取方式；upsert 允许 `daily_k → quote` 升级，禁止降级 |
| `fetched_at` | `timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | 抓取时间 |

约束：`PRIMARY KEY (instrument_code, trade_date)`；`CHECK (fetch_method = 'quote' OR (pre_close IS NULL AND change_percent IS NULL AND quote_time IS NULL))`；索引 `trade_date`。upsert 防御：已有 `quote` 行的 OHLC/`pre_close`/`change_percent`/`quote_time` 不得被后续 `daily_k` 重跑覆盖为空或低精度。

### 3.2 `consensus_forecast`

| 列 | 类型/约束 | 说明 |
| --- | --- | --- |
| `stock_code` | `text NOT NULL` | 6 位 A 股代码（上游 `.SZ/.SH` 仅在适配层） |
| `as_of_date` | `text NOT NULL` | 上游 `headName` 中 ≤ 采集日的最大日期 `yyyymmdd` |
| `target_fiscal_year` | `integer NOT NULL` | 预测年度（2026E→2026 等；由 FY1 规则推断，待官方确认） |
| `net_profit_forecast_wan` | `numeric(20,4)` | 预测净利润，万元（`rawTable` 元 ÷10000） |
| `yoy_pct` | `numeric(12,4)` | 同比增速百分数值（原值；FY1 可空） |
| `fetched_at` | `timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | 成功落库时间；TTL 只认此列 |
| `query_version` | `text NOT NULL` | 固定问句模板版本 |

`PRIMARY KEY (stock_code, as_of_date, target_fiscal_year)`；索引 `(as_of_date, stock_code)`。同一 `as_of_date` 重采 upsert 覆盖并刷新 `fetched_at`；不同 `as_of_date` 按日向前积累（仅上线后自造，非回填 PIT）。TTL=14 自然日：`fetched_at` 所在上海自然日距采集日 ≥14 视为过期；无行视为最久未取。每日预算 25 只（5 批 × 5 只），最久未取优先（无行最前，并列 `stock_code` 升序），超出顺延次日并披露 `deferred_codes` 计数。

### 3.3 `stock_fund_flow`

| 列 | 类型/约束 | 说明 |
| --- | --- | --- |
| `trade_date` | `text NOT NULL` | A 股交易日 `yyyymmdd` == 采集日 |
| `stock_code` | `text NOT NULL` | 6 位 A 股代码 |
| `main_net_inflow_wan` | `numeric(20,4)` | 主力净流入，万元（`rawTable` 元 ÷10000） |
| `super_large_net_inflow_wan` | `numeric(20,4)` | 超大单净流入，万元 |
| `as_of_ts` | `timestamptz NOT NULL` | 上游实时块分钟戳（Asia/Shanghai 解析）；须 ≥ 当日 15:00:00 且日期为当日 |
| `reason` | `text NOT NULL` | 触发规则词表按固定顺序以逗号连接：`new_in`、`new_in_streak`、`vol_surge`、`gain_top5`、`loss_top5` |
| `fetched_at` | `timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | 抓取时间 |

`PRIMARY KEY (trade_date, stock_code)`；索引 `(trade_date, reason)` 可省。触发子集规则（共用窄池）：若当日 `stock_daily_qfq` 无行，则该 section `error`（`pool_unavailable`）、零请求、零业务行（**不**沿用一致预期的 `pool_date` 回退，资金流只认当日 `trade_date`）；

1. 窄池 = 当日 `stock_daily_qfq` 成交额前 75（`select_amount_rank`，不二次过滤 ST/北交所/科创板）。
2. `new_in`：今日新进入前 75；`new_in_streak`：昨日新入（昨日进入前 75 且前日未在）且今日仍在前 75。前日/昨日榜由 `stock_daily_qfq` 历史 `amount` 现算，不存快照表。
3. `vol_surge`：当日 `amount` 严格 > 前 10 个交易日（不含当日）均额 × 1.5；不足 10 日历史不触发。
4. `gain_top5` / `loss_top5`：当日窄池内按 `change_percent` 降序/升序各取前 5（并列 `stock_code` 升序）。

候选并集去重、`stock_code` 升序、每批 ≤5 只、不截断；触发为空 → 零请求、台账 `empty`（detail `no_trigger`）。历史前序样本不足时对应规则不触发，不得用前一日数据冒充。

### 3.4 `index_minute60`

| 列 | 类型/约束 | 说明 |
| --- | --- | --- |
| `index_code` | `text NOT NULL` | `MAJOR_INDICES` 9 个主要指数 |
| `trade_date` | `text NOT NULL` | 由 `bar_time` 前 8 位派生 |
| `bar_time` | `text NOT NULL` | 17 位上游 `time` 原串（bar 收盘时刻） |
| `open, high, low, close` | `double precision` | 指数点位原值；不复权 |
| `volume` | `bigint` | 股（待探针核对上游单位；ADR 0008） |
| `amount` | `double precision` | 万元（待探针核对；ADR 0006） |
| `source` | `text NOT NULL DEFAULT 'baostock'` | 上游源 |
| `updated_at` | `timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | 抓取/更新 |

`PRIMARY KEY (index_code, trade_date, bar_time)`；索引 `trade_date`。**无** `adjustflag`/`adjustment_status`/`qfq_anchor_date`/`value_origin`/`tradestatus`/`is_st` 等个股复权/停牌字段；不含停牌豁免。`scripts/qfq_production_reset.sql` 不含 `index_minute60`。

## 4. CLI 采集入口、调度、预算与租约

### 4.1 海外收盘 `qstock-scheduler global-close`

- 独立顶层子命令（不塞进 `morning` / `close` 的 section，避免改动 ADR 0029 契约和 A 股目标日语义）。
- 参数：缺省采当前最近一个已收盘美股交易日（由上游自证）；`--date YYYYMMDD`（美股交易日单日）；`--start YYYYMMDD --end YYYYMMDD`（美股日期区间回补）；`--codes`（白名单子集；非白名单代码参数校验直接拒）。业务键幂等 upsert。
- 缺省/最新日：1 次新浪批量报价（`hq.sinajs.cn`，带 `Referer: https://finance.sina.com.cn`）+ 逐标的（23 只）新浪日 K 交叉核对；历史区间/非最新日：逐标的新浪日 K（单票一次返回全历史，`num/count` 无效），只按给定美股交易日区间过滤落库。写前交叉门禁见 §2.3。
- 定时：北京 **08:20** 每日运行（`morning` 08:30 前；美股收盘后 ≥3h）。`docs/scheduler-launchd.md` 增安装样例；不改 `morning`/`close`。
- 固定白名单 23 只：指数 4（`SOX`、`IXIC`、`SPX`、`HXC`）+ ETF 1（`IWM`）+ 个股 18（`NVDA`、`TSM`、`ANT`、`MU`、`SPCX`、`AAPL`、`TSLA`、`AMD`、`AVGO`、`AMZN`、`META`、`SNDK`、`GOOGL`、`MSFT`、`WMT`、`NFLX`、`CRWV`、`PLTR`）。不纳入 `NDX`（与 `IXIC` 重叠），不用 ETF 替代 `SOX`；上游代码映射（`.sox`/`gb_$hxc`/`gb_sox` 等）只在适配层。避开 `gb_hxc`（另一证券）与 `gb_spx`（空）。
- 对拍：腾讯 `qt.gtimg.cn` 只作显式人工对拍/文档参考（缺 `usSOX`、`usHXC` 只两位小数），不进自动链、不自动 fallback；妙想不进海外自动采集。源角色不触碰 ADR 0005。
- 网络与请求纪律：串行，历史/日 K 相邻请求 ≥1 秒（2026-12-24 单轮 23 只串行约 1–2 分钟；单轮样本不外推）；本机曾出现系统代理 `127.0.0.1:7897` 拖慢 HTTPS，探针/运行记录网络条件并优先直连。新浪无密钥、不占 baostock 租约/额度、不占妙想配额；长期限流/TPS 未验证。
- 失败语义：逐标的失败不冒充成功（成功行照落、失败标的入 `partial_error` 明细）；全无有效行 `error`；上游正常无该交易日数据 `no_data_for_date`/`empty`；日期自证不符 `date_mismatch` 零写；三态契约沿用 ADR 0007。

### 4.2 妙想窄池 `qstock-scheduler mx-consensus` / `mx-flow` 与 `close` 非核心 section

- `close` 新增两个**非核心** section：`mx_consensus`、`mx_flow`，排在当日 raw/qfq 增量之后（依赖当日 `stock_daily_qfq` 算前 75）；MX 故障只记该 section，不拖累 `close` 核心 section 契约（ADR 0029/0031）、不改 `CORE_SECTIONS`，不进 `close` 中止线。
- 独立子命令 `mx-consensus` / `mx-flow`：仅当日重跑 + `--codes` 子集补采；不开放 `--date` 历史。CLI 顶层命令增加 2 个。
- 一致预期：池=当日 `stock_daily_qfq` 成交额前 75；当日 qfq 不可得（独立补采早于 close）时回退最近一个有 qfq 行的交易日并披露 `pool_date`；无任何 qfq 行则零请求、台账 `error`（`pool_unavailable`）。TTL 14 自然日；每日最多 5 批 × 5 只=25 只；超出顺延并披露 `deferred_codes`。批间串行静默 ≥8 秒（保守缺省，待验证）。固定问句模板在代码内版控（`query_version` 写行）；上线前用 ≤8 次只读探针验证模板命中 FY1。
- 资金流：由 `close` 每日从前 75 按 §3.3 三规则取并集子集；每批 ≤5 只、不截断（实测约 2–4 批）；批间串行 ≥8 秒；触发为空零请求、台账 `empty`（detail `no_trigger`）。**若当日 `stock_daily_qfq` 无行 → 该 section `error`（`pool_unavailable`）、零请求、零业务行**（不沿用一致预期的 `pool_date` 回退；资金流只认当日 `trade_date`）。
- 妙想调用统一经 `qstock_core.runtime.mx_client.MxClient` + `mx_quota.MxQuota`（`mx-data` 计数，与 MCP `mx_query` 共用 `~/.qstock-mcp/quota.json` 日账本；默认 500 次/接口/日，ADR 0005 与 #416）；CLI 只做规格化与落库，MCP `mx_query` proxy 语义不变。配额账本 `_save` 非原子/并发丢计数的文件锁与原子写另立独立 fix 票，不在本 Spec 范围。
- 状态口径：响应披露 `partial_error` 字段（有校验通过行照落，detail 记 `missing_codes`/`unexpected_entities`/`deferred_codes`）；整批拒收→零业务行、台账 `error`；空集→`empty`。采集台账 `collection_log.status` 仅允许既有四值 `ok/empty/error/planned_absent`（不新造词）：有落库行的 `partial_error` 记 `ok` 且 detail 记明。
- 不新增 launchd 任务（沿用 `close` 20:30）；MCP `mx_query` 仍为 proxy。

### 4.3 指数 60 分钟 `index --frequency 60` 与 `close` 非核心 section

- 扩既有 `index` 命令加 `--frequency d|60`（缺省 `d`），做区间补全与手工重跑；不新增顶层子命令（不破外部契约快照）；不挂 `qfq-*` 命令族（指数无复权）。
- `close` 新增非核心 section `index_minute60`：20:30 批内跑、复用已在手 baostock 租约、约 +9 个逻辑查询/日；失败只记缺口，不进核心中止线、不改 `COVERAGE_SECTIONS` 默认七段。**20:30 前跑的复盘当日指数 60m 必缺**，记缺口降级，不等待/不轮询/不代拉。上游当日 60m 20:00 才齐（研究事实）。
- 探针先行（实施阻断）：baostock 指数 60m 的可得性、字段（是否含 volume/amount）、4 根标准时刻、根数、成交量单位全为待验证 → 先做最小只读探针（≤1 login + ≤9 query + 1 logout、只读工件，需按 ADR 0019 确认租约）；与 `index_daily` 对拍（首根 open/末根 close 0 差、Σ4 volume/amount 容差 0.1%+1 手）。探针失败/字段不符走 Spec 纠偏，不把未验证当已验证。
- `20260101` 至今补全与核对：每交易日恒 4 根标准时刻（无停牌豁免）；`coverage` 新增可选子段 `index_minute60`（窗口外 `applicable=false`，默认七段不变）；生产写入另开生产执行票（写前预检、备份/恢复验证、回滚），本 Spec 不执行。
- 个股 60 分钟：`close` 不接个股 60m 每日增量；全市场回填由外部 #390 跟踪。窄池每日增量仅作为后续备选方案记录，不得用它冒充全市场广度。

### 4.4 旧源 `zt_pool` 修复 CLI（ADR 0035 §6 / #421 连板与 ST）

固定 CLI `qstock-scheduler zt-pool-repair --start --end --backup-dir [--dry-run]`：修复范围为 `zt_pool` 全表中台账显示非 fuyao/混源日期（现有 245 个交易日 20251219–20261223 全在 fuyao 一年滚动窗口内）；先用 fuyao 官方重取（显式 repair 入口绕开「每日一次」守卫，逐日事务内整日整池原子替换，顺带补齐 `is_st`/`continue_day_text`）；实施首步花 1 次上游请求探 20261218 的 002045 官方连板值确认（若与预期不符停止修复并回 Spec）；重取后仍与日线事实不符的行**不自算改写**，只列出披露。写前逐日逻辑备份、可还原、干跑报受影响日/行数、台账 section `zt_pool` detail 标 `repair`、可断点续跑、不碰其他列不改业务键、不重写已落库历史 `conclusions`。

### 4.5 请求预算与验证快照

| 面 | 每轮请求与节奏 | 已验证范围（单轮样本，不外推长期） | 状态 |
| --- | --- | --- | --- |
| `global-close` 当日 | 1 次新浪批量报价 + 23 次日 K 交叉核对；串行 ≥1s | 2026-12-24 报价 1 次 + 日 K 23/23 成功；23 只末日均为 2026-12-23 | 字段/白名单已验证；长期限流/TPS 待验证 |
| `global-close` 区间 | 每标的一次日 K（全历史返回）；串行 ≥1s，约 1–2 分钟 | 同上单轮 | 待验证 |
| `mx_consensus` | 每批 5 只、串行 ≥8s；稳态约 5 只/日、冷启动最多 25 只/日（5 批） | 研究 #420 共 6 次 MX 请求；单问句实体上限 5 只 | 模板/上限待 ≤8 次探针复核；项目上未实测长期 |
| `mx_flow` | 每批 ≤5 只、串行 ≥8s；候选约 2–4 批/日 | 同上 | 20:30 分钟戳形态待验证 |
| `index_minute60` 每日 | +9 个 baostock 逻辑查询/日（20:30 批内，复用租约） | **未实测**（#344/#346 样本全为个股） | 待探针 |
| 妙想日额度 | `mx-data` 500 次/接口/日（用户 2026-12-24 确认官方额度；本地账本缺省 500） | #416/#417 已改缺省；#419/#420 单轮 ≤15 次 | 记账并发原子性另立 fix |

所有「待验证」不得写成已验证结论；新请求节奏默认串行、低频；需长期放量前另做限定样本验证。**连续失败熔断（AGENTS.md 数据源纪律，保守缺省、待验证）**：`global-close`、`mx-consensus`、`mx-flow` 等新源均设连续 3 个连接级失败即停止本轮（保留已成功行/已落业务行，未完成部分记 error/`partial_error`）；`daily_limited`/配额触顶/配置错误立即停轮零重试；节流/熔断参数实现处必须旁注验证日期、条件与「待验证」。

## 5. MCP 只读读面与外部契约

新增 7 个只读工具（基线 14 → 最终 **21**）。总表：

| 工具 | 关键参数（实现参数名可按既有风格细化） | 返回/约束 |
| --- | --- | --- |
| `query_overseas_daily` | `codes?: list[str]`（缺省 23 只；非白名单报错）、`start_date?`、`end_date?`、`limit` | 按 `instrument_code, trade_date` 升序返回原始行与 `fetch_method`/`quote_time`/`source`；返回 `latest_trade_date`、`is_latest_expected`、`lag_note`（官方节假日日历未覆盖时保守披露，不把旧行说成昨夜新收盘）。不触发上游、不需要租约 |
| `query_financials` | `stock_code`（6 位）、`statement?`（`income`/`balance`/`cash_flow`/`all`）、`as_of_date?`、`limit` | 只读三张财报；`quarterly` 单季差分（Q1–Q3，现金/利润表差分；资产负债表 point-in-time 不差分）、`annual` FY 去重；`as_of_date` 下按法定披露截止日保守过滤并返回 `pit_basis`/声明；保留银行 NULL、不补零；返回万元标注与 `report_date_ms` 不可信声明。缺行/缺季返回空字段并披露，不伪造 |
| `query_weekly_qfq` | `stock_code?`、`start?`、`end?`、`limit`、`aggregate?` | `stock_code` 时返回该股周线行；`aggregate="breadth"` 服务端聚合全市场周线广度/分位（按规范周末日过滤，返回样本数、覆盖与排除周），**禁止拉 275 万行**；缺周不插值 |
| `query_consensus_forecast` | `stock_code?`、`as_of_date?`、`target_fiscal_year?`、`limit` | 默认每只股票返回最新 `as_of_date` 行；行含预测净利/同比/年/`as_of_date`/`fetched_at`/`query_version`；只读，不触发 mx 或上游；空结果 `count:0` 非错误 |
| `query_stock_fund_flow` | `trade_date?`、`stock_code?`、`limit` | 按 `(trade_date, stock_code)` 返回当日窄池落库行，含 `reason`/`as_of_ts`/`fetched_at`；缺日 `count:0`；只读，不触发上游 |
| `query_index_minute60` | `index_code`、`trade_date?`、`start?`、`end?`、`limit` | 返回指数 60m 行 + 目标日就绪/覆盖元数据（逐日 bar 数、期望 4 根、缺时刻/缺日、是否在窗口内）；只读，不触发 baostock |
| `query_minute60_qfq` | `stock_code?` 或 `aggregate="market"`、`trade_date?`、`start?`、`end?`、`limit` | 逐股模式返回 `stock_minute60_qfq` 行 + 目标日就绪/停牌豁免/pending 元数据；`aggregate="market"` 为服务端全市场聚合模式（不返回原始行，返回覆盖/就绪 + 六项指标的聚合口径），避免拉全市场分钟行；只读 |

- 全部工具沿用只读边界：只经 `MCP_PG_DSN` 作用域、缺失返回统一配置错误、不回退 `PG_DSN`、不执行 `ensure_schema`、不触发上游采集；`query_*` 的日期/代码格式统一 `yyyymmdd`/`yyyy-mm-dd` 与既有工具一致。
- **工具数口径统一**：仓库契约快照当前为 `tool_count=14`；各子票 resolution 中的中间计数（#422 14→15；#421 14→15→17；#423 15→17 的写法漏计 #421 的 2 个；#425 17→19 漏计 #423 的 2 个）是落档时点的增量写法；本 Spec 以**逐个工具累计**为权威：14 + `query_overseas_daily` + `query_financials` + `query_weekly_qfq` + `query_consensus_forecast` + `query_stock_fund_flow` + `query_index_minute60` + `query_minute60_qfq` = **21**。实施后重新 capture 契约快照即可校准。
- CLI 顶层子命令：契约快照当前 `command_count=35`（含 `baostock-lock` 等；子票中间计数 34 为落档时点写法）。新增 4 个顶层命令 `global-close`、`mx-consensus`、`mx-flow`、`zt-pool-repair` → **39**；`index --frequency 60` 和 `close` 新 section 是参数/行为扩展，不改命令集。
- 外部契约工件：实施后运行 `scripts/qstock_external_contract.py capture --output docs/contracts/qstock-external-contract.json`（重捕获）与 `verify`（基线比对）并更新 `tests/integration/test_external_contract.py`；`docs/contracts/qstock-external-contract.json` 的 CLI/MCP 全部 inputSchema 需纳入新工具；仓库内硬编码「14 个工具」「34 命令」的帮助文案按实际更新。

## 6. 消费口径与报告呈现（runner 只经 MCP、零外部取数）

### 6.1 本地消费（#421 / ADR 0035）

- 收盘复盘核心输入由 4 槽改为 **3 槽**：`market_boards`、`zt_pool`、`index_daily`；`market_snapshot` 移出核心（缺失只记 `data_gaps`，不触发补采或中止）。`midday` 现有行为不变；`market_snapshot` 表、写链与其他现有读方保持不变。
- 3 槽就绪判据：各槽事实齐全 + `query_collection_log(section='stock_daily')` 为 `ok` 且 `query_amount_rank(trade_date, limit=75)` 当日回满 75 行；覆盖不足按既有归因（无台账=未采集、`error`=采集失败）计入核心缺失分子；台账 ok 但名单为空/骤降记异常缺口披露、不冒充就绪。
- 广度/量能主口径：`stock_daily_qfq` 当日全市场（排除北交所）聚合上涨/下跌/平盘家数、等权收益、成交额合计；`market_snapshot` 存在时只作交叉披露（两口径家数差不混算、并列披露，差异归因写入实施票）。前 75 由 `query_amount_rank` 提供。断档指标：① 上证连续下跌天数 = `index_daily` 上证收盘连跌交易日数；② 两日累计跌幅 = 指数 `index_daily` 上证 `close/close_{T-2}−1`，广度 = 日线聚合等权收益两日累计（分列不混）；③ 成交额相对常态 = 当日全市场（剔北交所）`amount` 合计 ÷ 前 5 个交易日（不含当日）均额 − 1，附前 5 日中位数对照；缺任一交易日该项 `null` 记缺口。
- CLV = `(close − low)/(high − low)`；`high == low` 输出 `null` 标「一字」，不以 0/1 代替。个股用 `stock_daily_qfq`，板块/指数用 `market_boards`/`index_daily` 的 high/low/latest_price(close)；current 与 trend 行同公式同口径。披露于指数段、大跌行业行、前 75/龙头行；只作承接证伪，`CLV ≤ 0.1` 不作买点、不进排序。
- 板块放量贴地暴跌：仅申万官方 `market_boards.board_type='industry_l2'`；`change_percent ≤ −5.0` 且当日 `amount ≥ 前 10 个交易日（不含当日）均额 × 1.5` 且 `CLV ≤ 0.1`；`high==low` 不触发仅旁注。**阈值为 2026-12-24 用户决策**（原研究为前 5 日均额×1.2），命中频次与次日表现未验证。
- 周线标签：`dist20 = close/MA20周 − 1`（分层主口径）；`bias10 = close/MA10周 − 1` 仅乖离风控阈值（>15% 警戒、>20% 禁追买、>30% 高危）；`ret4` 近 4 周涨幅 + 自身历史分位；`w_bull = close > MA10周 且 MA10周相对 4 周前上行`；不使用「高于 10 周线 +40%」旧口径。规范周末日（§2.3）；报告强制声明「只作结构成色与风控阈值，不作下周涨跌择时器」。
- 连板/晋级率/ST：一律读 `zt_pool` 原值与 `zt_pool.is_st`（官方池含 ST）；不使用 `stock_daily_qfq.is_st`（2026-12-02 起大面积 NULL），不新增名称前缀过滤；错误历史行由 `zt-pool-repair` 修复，不自算改写。
- 财报/周线只读页：runner 只经 MCP（`query_financials`/`query_weekly_qfq`），不直查 SQL；财报只作排雷与一致预期兑现门槛，不入增速排名预测因子；周线标签消费前述工具结果。

### 6.2 60 分钟线三层（#425 / ADR 0036）

- 三层独立就绪、独立降级：① 指数层（`index_minute60`，9 指数）；② 全市场个股聚合层（`stock_minute60_qfq`，与 `stock_daily_qfq` 全市场聚合同构、剔北交所）；③ 窄池逐股明细层（成交额前 75）。任一层未就绪只在本层记缺口，不得用另一层数字冒充。
- 判据唯一真值 = 既有 `coverage` 判据（§2.3）；门槛：核心池（前 75）**100%** 齐全才出逐股明细，全市场聚合要求当日覆盖 **≥95%**（工程阈值、待验证）；不达标整层降级、不得用覆盖子集出「全市场」数字。
- 六项指标定义：首小时涨跌 = `10:30 bar close ÷ 当日首根 bar open − 1`；`10:30–11:30`、`11:30–14:00`（午后主跌段）、`14:00–15:00`（尾盘）= 相邻 bar `close` 比 − 1；尾盘量占比 = `bar4.volume ÷ Σ4 bar.volume`，对比自身近 20 个交易日尾盘量占比均值；收盘 CLV 用日线 `(close−low)/(high−low)`（一字 null），**不由 60m 反推**。
- `data_gaps` 固定四标签（不得新造）：`minute60_not_backfilled`（窗口外/表内该日 0 行）、`minute60_day_missing`（应存在标的无行）、`minute60_incomplete`（bar 数/时刻不符、pending、量一致性超差）、`minute60_layer_not_ready`（该层未达门槛）。`summary.json` 增 `minute60` 台账块（`scope`/`ready`/`covered_symbols`/`missing_symbols`/`suspended_exempt`/缺口归因标签）；正文照抄台账，agent 不自算覆盖率。
- 红线：未就绪一律 `data_gaps` 并回落日线 CLV；runner 复盘时**零外部取数**（禁止临时代拉公开接口）；不得用尾盘/单根 60m 直接预测次日涨跌；「下影线 = 承接」已被大样本证伪；60m 全数字标探索性/描述性，不进选股排序。**盘中一律不取 60m**（含公开端点）；`midday` 不含 60m；10:30 验证关只写条件阈值、不得填数；个股 60m 全市场回填与每日增量分别由 #390 / 开放阻断承接。

### 6.3 海外收盘锚点（#422 / ADR 0038）

- 非核心「海外先行变量」，缺失或滞后在 `data_gaps`/披露段说明，**不阻断收盘复盘就绪**；不进 A 股个股/板块隔夜荐股预测打分。
- 报告正文固定只展示 4 个锚点：`SOX`、`IXIC`、`NVDA`、`HXC`（其余 19 只只落库/ MCP 可查，不进正文默认表）；附「最近已收盘美股交易日 + 是否昨夜新收盘 + 时点/滞后说明」。休市/提前收盘边界示例：2026-12-24 EST 提前收盘约 13:00 ET = 北京 12-25 02:00；12-25 美股休市、A 股开市，A 股盘前 08:20 只能取到 12-24 收盘；12-25 凌晨 02:00 前只能取到 12-23 收盘（日历惯例推断，官方日历待验证；以实际 `quote_time` 与上游日期为准）。

### 6.4 妙想槽位（#423 / ADR 0037）

- 两槽均非核心、非预测因子：一致预期只进「排雷 + 预期兑现门槛」小节（Q4 环比门槛、低 PE 陷阱）；个股主力资金流只作辅助交叉证据、不作独立买点；缺失/未采只披露，不阻断复盘就绪、不进隔夜预测打分。
- 报告段 `mx_consensus` / `mx_flow` 对应 `close` 输出与 `query_consensus_forecast`/`query_stock_fund_flow`；`partial_error`/顺延/deferred_codes、TTL/样本数与池日期须披露；不宣称绝对真值或已验证预测力。

## 7. 校验与错误契约

- 统一采用 ADR 0007 三态错误词汇（`upstream_unreachable` / `fetch_failed` / `no_data_for_date` / `empty_ok` 等）；采集台账状态只允许四值 `ok/empty/error/planned_absent`；响应层 `partial_error` 沿用现役字段，不新造状态词。
- 每个新面写前校验清单（不通过则不落该批/该行，禁止静默截断或补造）：
  - `overseas_daily`：白名单代码、`f25`/日 K 日期与交易日自证一致、O/H/L/C 有效（指数点位/个股报价）、`fetch_method` 合法、历史回补不得有 `pre_close`/`change_percent`/`quote_time`；逐行缺失计数披露，全无效 error；`date_mismatch` 零写；错误响应带 `note`/`partial_error` 明细与 `source`。
  - `consensus_forecast`：实体集合与请求批匹配（`missing_codes`/`unexpected_entities` 计入 `partial_error`，允许照落已校验通过的行）、`rawTable` 存在、单位确认、FY1 显式命中与 yoy 恒等式（0.5%）、无未来日 `headName`、`as_of` ≤ 采集日；任一硬门失败整批零行 + `error`。
  - `stock_fund_flow`：分钟戳 ≥15:00、startDate=当日、trade_date=采集日、实体白名单过滤、`rawTable`/单位确认；任一不符整批拒收。
  - `index_minute60`：9 指数白名单、4 根标准时刻（无停牌豁免）、20:00 后数据、量/额换算与对拍容差；探针未通过前不得启用生产写入。
  - 既有 `query_*` 的 pending/混合隔离/Universe 披露口径不得被新消费绕过。
- 不静默换源：海外只新浪；`mx` 只 `mx-data` 指定流程（不自动 fallback）；60m 只库内；不充分披露不写库。
- 探针与验收证据：研究 #419/#420 的交付报告与样本 JSON（位于 `research/overseas-close-source` / `research/mx-auction-slots` 分支，见 §13；已合入 `main` 的只有本案 docs 分支）；待验证项不得变成已声称验证。

## 8. 未验证 / 待实施项（全部不得写成已验证）

- 海外：美股盘中/盘前时段新浪报价与 `f25` 的行为、长期请求频率/限流/TPS、官方美股日历与提前收盘日（2026-12-24/12-25 为日历惯例推断，未从官网一手核验）；上游指数 `volume`/`amount` 差异与 `amount` 是否恒可用；各标的完整历史深度。
- 妙想：单问句实体上限恒为 5（仅 15×2 次样本；6/7/8 边界未测）；FY1/FY2/FY3↔自然年映射（yoy 恒等式 + 本地量级互校推断，待官方确认）；20:30（close 时点）资金流分钟戳/日期形态；盘中实时累计语义；主力净流入绝对值第三方真值；批间 ≥8s 与 500 配额长期可用性；p4 历史回读重述/深度/5 实体内嵌；配额账本并发原子性另行修复。
- 60m：baostock 指数 60m 可得性/字段/4 根时刻/根数/量单位（未探针）；全市场覆盖 ≥95% 与 0.1%+1 手容差（工程阈值）；个股 60m 全市场回填（#390）与每日增量（开放阻断）；60m 大样本预测力边界（单根/尾盘预测被证伪/不宣称）。
- 本地消费：放量贴地暴跌 10 日×1.5 阈值命中率与次日表现（用户决策，未验证）；20261218 的 fuyao 官方 `continue_day_cnt` 是否为 3（修复首步探针）；日线 vs 快照广度差构成归因；复盘窗口日线覆盖就绪时点（18:00–22:00 未验证）；周线服务端聚合性能。
- 一致预期模板：上线前 ≤8 次探针验证 FY1 命中，未验证不得量产。

## 9. 实施任务拆分与 blocking 边（Spec 评审通过后建实施票）

每票写明输入/输出/非目标/完成证据；下表 blocking 只表示**信息/数据可得性依赖**，同一文件（尤其 `skills/daily-review/scripts/review_runner.py` 与 `SKILL.md`）由实施编排串行，不额外伪造数据依赖边。

| 票 | 内容（输入→输出） | 非目标 | blocked_by | 完成证据 |
| --- | --- | --- | --- | --- |
| T1 | runner 本地消费改造 + SKILL 同步（ADR 0035 §1–4/§6 原值读取）：3 槽位、替代就绪判据、日线聚合广度/断档、CLV、板块暴跌探针、`data_gaps`；读 `zt_pool` 原值 | 周线标签/财报消费（T3）；不改 CLI 采集核心 section、三态契约 | — | `review_runner.py`/`SKILL.md` 改动 + tests；`tests/cli`/runner 回归及 fake 适配；无新外部请求 |
| T2 | 新增 MCP `query_financials` + `query_weekly_qfq`（含 PIT/单季差分/服务端聚合模式）；外部契约重捕获、`mcp_pg_role.sql` 白名单（加 `stock_weekly_qfq`）、测试 | 不改自有财报/周线写链；不新增 CLI 写命令 | — | 新工具单测+真 PG 集成；契约 `capture/verify` 通过；角色权限测试通过 |
| T3 | runner 周线标签 + 财报排雷/预期门槛消费 + SKILL 同步 | 不重算/改写 `stock_weekly_qfq`；不解禁 MCP 直查 SQL；不入预测因子 | T2 | runner/SKILL diff + 回归测试（缺数据降级、规范周末日、财报差分/PIT 声明、银行 NULL） |
| T4 | `zt-pool-repair` 固定 CLI + 操作手册 + 逻辑备份/干跑/断点/台账；首步执行 1 次只读探针确认 20261218 `002045` 官方值 | 不自算改写；不重写历史 `conclusions`；不在本票外跑生产修复 | —（探针为票内首步） | 探针记录（1 请求、结果与决策一致）；CLI 测试（fake+隔离 PG）；手册；恢复验证 |
| T5 | `overseas_daily` DDL、Sina 适配器（报价+日K、`ZoneInfo`、交叉门禁、upsert 防降级）、`global-close` CLI、08:20 launchd 样例/手册；schema/锚点/恢复键/字典/契约 CLI 同步 | 不执行生产采集；不改 `morning`/`close`；不做盘后/盘中采集；不接腾讯/妙想自动链 | — | DDL/幂等/字段单位测试；适配器 fake 测试（含 `gb_$hxc`、日期自证、拆股假跌 NULL）；CLI 测试；`global-close` 手册与契约通过 |
| T6 | MCP `query_overseas_daily`（含 `codes/start/end/limit`、`lag_note`、白名单拒绝）+ 外部契约/角色白名单（加 `overseas_daily`）+ 测试 | 不提供写入口；不触发上游 | T5 | 工具测试 + 真 PG 集成；契约快照 updated；角色测试 |
| T7 | runner 报告消费 4 锚点 + 时点/滞后披露 + `data_gaps` + SKILL | 不把 19 只非锚点放进正文默认表；不阻断核心就绪 | T6 | runner/SKILL diff；锚点/休市/滞后场景测试；无外部请求 |
| T7P | 一致预期固定模板只读探针（≤8 次 MX 请求；验证显式命中 FY1、rawTable 单位、yoy 互校） | 不写业务表、不污染共享配额（临时 `MX_QUOTA_FILE`）、不调用 mx_search | —（需 MX_KEY 与用户授权/额度） | 探针报告/脱敏响应；模板与 `query_version` 固化证据；失败则回 Spec |
| T8 | `consensus_forecast`/`stock_fund_flow` 两表 DDL + MX 适配器/校验器（5 只/批、时间门、实体白名单、FY1/yoy、rawTable 元→万元）+ `mx-consensus`/`mx-flow` CLI + `close` 非核心 section + 手册 + schema/锚点/恢复键/字典 | 不开放历史回填/p4；不写 MCP proxy 新语义；不改 `close` 核心 section | T7P | DDL/幂等测试；fake MX 响应测试；CLI/close section 集成（隔离测试库）；请求计数与 quota 测试；手册 |
| T9 | MCP `query_consensus_forecast` + `query_stock_fund_flow` + 外部契约/角色白名单（加两表）+ 测试 | 不触发上游；不放宽 MCP 写边界 | T8 | 工具测试+fake/真 PG；契约/角色测试 |
| T10 | runner `mx_consensus`/`mx_flow` 报告小节、样本/TTL/顺延/partial_error 披露 + SKILL | 不把一致预期/资金流写成预测因子或买点；不阻断核心就绪 | T9 | runner/SKILL diff；缺数/partial_error/TTL 场景测试 |
| T10P | 指数 60 分钟 baostock 最小只读探针（≤1 login + ≤9 query + 1 logout；只读工件；需按 ADR 0019 租约与用户确认） | 不写业务表；不改 `index` 代码；不伪称已验证 | —（用户授权/租约） | 探针报告与脱敏工件；字段/4根/单位/与 `index_daily` 对拍结论；失败则回 Spec |
| T11 | `index_minute60` DDL + 指数 60m 适配器/映射 + `index --frequency 60`（按 T10P 结论）+ `close` 非核心 section `index_minute60` + `coverage` 可选段 + schema/锚点/恢复键/字典/手册 | 不建 raw/qfq 双表；不加顶层命令；不进 `close` 核心/中止线；不写生产数据 | T10P | 探针通过；DDL/适配器/CLI 测试（fake+隔离 PG）；close section 与 `coverage` 测试；手册 |
| T12 | MCP `query_index_minute60` + `query_minute60_qfq`（行模式 + `aggregate="market"` + 就绪/覆盖元数据）+ 契约/角色白名单（加 `index_minute60`、`stock_minute60_qfq`）+ 测试 | 不做盘中读取；不代拉外部接口；不加写工具 | T11 | 两工具测试（空/缺口/覆盖元数据/聚合）；契约/角色测试；不拉全市场原始行测试 |
| T13 | runner 60m 三层消费（独立就绪/降级）、四标签 `data_gaps`、`summary.json.minute60`、SKILL 红线/复盘窗口 | 不把单根/尾盘 60m 当预测；不把 20:30 前缺口当故障；不把个股增量纳入本 Spec | T12；全市场 ready 路径数据依赖 #390（非实现阻断，降级路径可测试） | runner/SKILL diff；四标签/阈值/独立层测试；与 #390 的依赖在验收报告披露 |
| T14 | 跨文档/契约/工件总校：40 表现役表、MCP 21 工具、CLI 39 命令、MCP 只读白名单 34（`required_tables` 预检 39）、`scripts/qstock_schema.sql`/锚点/恢复键/字典/知识图谱/CONTEXT/手册与 ADR 0037/0038 一致性 | 不新增功能；不跑生产 | T1–T13、T7P、T10P | 契约 `verify`、anchors/restore/init/schema 测试、文档 diff 清单齐全 |

外部依赖与生产执行另票：`index_minute60` 的 `20260101` 至今生产补全与核对（生产写入前预检/备份恢复/回滚）另立生产执行票；#390 仍负责个股 60m 全市场回填；#430 的 ADR 0036 已合入 `main`（`37992c9`），本分支已合并最新 `main` 对齐（保留 #430 词条与 0036 文件）。

## 10. 实施期必须同步的文件（文档/工件清单）

- `docs/adr/`：ADR 0035（已 main）、ADR 0036（已 main，PR #430）、本分支 ADR 0037 / ADR 0038 草案与 ADR 0005 边界补充；实施中若编号/边界变化同步本 Spec 与字典/索引（若已有索引目录）。
- `docs/database-dictionary.md`：新增 4 张表条目（§4.1/§4.4 类）、§3 速查新行、§3.3 归属矩阵、§5「每日复盘：当前实现与目标消费」改为 3 核心槽位 + 周线/财报/60m/海外/mx 新消费、表数 36→40；明确 `overseas_daily` 原币例外与 `index_minute60` 不适用 qfq。
- `docs/knowledge-graph.md`：实体清单（新模块/新表/新工具/新命令）、流程（global-close、mx 槽位、index 60m、zt-pool-repair）、源适配层、表数/工具数/命令数、入口指引（新增面）。
- `CONTEXT.md`：「海外收盘批」「机构一致预期」「个股主力资金流」「指数 60 分钟线」等词条与既有「收盘截面」「前复权读模型」「收盘复盘核心输入」边界同步（60m 词条「指数 60 分钟线」「60m 就绪台账」「60m 缺口归因」已随 ADR 0036 合入 main；本分支已合并 main 并附海外/妙想词条草案）；保持 proxy 面「mx-data 不规格化、不落库」主定义不变，仅按 ADR 0037 例外边界补注；更新 MCP 工具数/CLI 数表述时以契约快照为权威。
- `scripts/qstock_schema.sql`：由现役 DDL 重生成（36→40 表、序列/索引/catalog 等价，两个空库对比测试）。
- `docs/contracts/qstock-external-contract.json`：`scripts/qstock_external_contract.py capture` 重捕获并 `verify`（CLI 35→39、MCP 14→21、全部 inputSchema）；同步 `scripts/qstock_external_contract.py` 帮助/说明文案中的工具数。
- `docs/contracts/qstock-rc1-database-anchor.json` 与 `tests/infra/test_rc1_anchors.py`：新增 4 表（0 行 0 抽样；总抽样仍 360、表数 36→40；`EXPECTED_KEYS` 加 4 键）；如实现改变表键必须同步。
- `src/qstock_cli/restore_acceptance.py` `RESTORE_TABLE_KEYS` 36→40 与 `tests/integration/test_restore_acceptance.py`；备份/恢复表键与 `docs/restore-acceptance-cli.md`。
- `scripts/mcp_pg_role.sql`、`docs/mcp-pg-role.md` 与权限测试：`GRANT SELECT` 只读白名单 **28→34**（加入 `stock_weekly_qfq`、`stock_minute60_qfq`、`overseas_daily`、`consensus_forecast`、`stock_fund_flow`、`index_minute60`；现有 28 表见脚本/文档）；同脚本 `required_tables` schema 预检数组 33→39、脚本头注释「28 张只读表」与 `docs/mcp-pg-role.md` 的「28 张只读表」同步为 34；`scripts/mcp_pg_role_rollback.sql` 无需新表删除。新增表须测试受限角色可读、写拒绝。
- `scripts/qfq_production_reset.sql`：保持不含 `index_minute60`/海外/妙想表；仅在涉及表清单文档说明。
- `docs/scheduler-launchd.md`：追加 08:20 `global-close` 安装样例（不新增 launchd 给 mx/index60m）。
- 手册（新增/更新）：`docs/global-close-cli.md`（新）、`docs/mx-forecast-flow-cli.md`（新，可用同族命名）、`docs/index-source-cli.md`（`--frequency 60`）、`docs/minute-weekly-qfq-cli.md`（60m 读面/消费边界）、`docs/database-dictionary.md`、`docs/restore-acceptance-cli.md`。
- 限流/间隔参数旁注释（实施时）：所有新源（新浪海外、妙想窄池）的节流/重试/熔断常量旁按 AGENTS.md 记录验证日期、接口、样本范围、请求条件与成败（未验证项标「待验证」）；
- 代码/测试同步（实施时）：`src/qstock_cli/repository.py`、`src/qstock_core/domain/fields.py`（新表/帧字段）、`src/qstock_core/read_model/*`（新查询）、`src/qstock_cli/tools_*`/adapters/`scheduler.py`、`skills/daily-review/scripts/review_runner.py` 与 `skills/daily-review/SKILL.md`、`tests/cli/test_init_database.py`（现役表集合）、`tests/cli/test_schema_script.py`、`tests/integration/test_external_contract.py`、`tests/integration/test_mcp_pg_role.py`、`tests/integration/test_restore_acceptance.py`、`tests/infra/test_rc1_anchors.py`、`tests/mcp/test_mcp_schema_boundary.py`、`tests/infra/test_adr_baseline.py`（新增 ADR 不得引入新违规）。
- 目标计数（实施后核对唯一权威）：表 40、MCP 工具 21、CLI 顶层命令 39、`RESTORE_TABLE_KEYS` 40、MCP `GRANT SELECT` 只读白名单 34（`required_tables` schema 预检 39）、外部契约快照 `cli.command_count=39` / `mcp.tool_count=21`。

## 11. 操作手册与生产首次执行预检模板

本 Spec/本票**不执行任何生产采集或写库**；以下模板供实施后的首次生产执行票填写并在执行前复核，任一预检不符即停止。

### 11.1 通用预检字段

- 执行人/时间（UTC+8）/分支与提交哈希；目标数据库（必须写明，业务生产=`qstock_prod`；`qstock_test*` 不冒充生产验收）；操作目标与是否首次。
- 目标窗口/日期、当前表最大日期与行数、预计断点命中数（新表首次为 0 或存量边界）、写入表清单、预估上游请求数与串行节奏、**耗时上限**（预计耗时与硬超时阈值，超时即停并记录）、租约/配额与已用余额、并发限制。
- 备份/恢复：写前全库备份/`restore-backup`（记录路径、字节数、时间）；在空隔离库 `restore-verify` 通过（表定义+抽样哈希）或说明首次前置备份验收；恢复演练证据。
- 回滚：本次新增行的回滚方式（先备份/逻辑导出；按业务键删除本次写入或恢复快照）、DDL 回滚 SQL（若首建表）、停跑条件（错误率/断点/配额/超时/数据异常）。
- 验收查询与判据（行数/业务键/日期/单位/关键字段）、采集台账 `collection_log` section/status 检查、失败/降级披露；执行后记录结果并归档。

### 11.2 海外收盘 `global-close` 首次生产预检

| 字段 | 取值/检查 |
| --- | --- |
| 目标库/参数 | `qstock_prod`；先跑 `--dry-run`（若实施支持）或只读探针确认 23 只白名单；默认执行当前最近已收盘美股交易日（`--start/--end` 仅按批准窗口；本次默认不跑大区间） |
| 窗口与现状 | 目标美股交易日 `T`（由上游 `f25`/日 K `d` 自证；记录北京/美东时刻）；`overseas_daily` 当前 `max(trade_date)`、`count(*)`（首次 0）；记录已知 12-24 提前收盘/12-25 休市边界 |
| 上游请求预估 | 当日：1 次新浪批量报价 + 23 次日 K 交叉核对（串行 ≥1s，约 1–2 分钟）；区间：23 次日 K/标的一次全历史（仅按批准窗口过滤）。记录实际请求数；无密钥；不占 baostock 租约/妙想配额 |
| 网络/节流 | 串行，相邻请求 ≥1s；记录是否直连/代理（系统代理可能拖慢）；失败不自动换源；单轮样本不得写成长期 TPS |
| 备份/恢复 | 写前 `restore-backup` 全库快照（40 表现役 schema）+ 空隔离库 `restore-verify` 通过；记录路径/大小；若只新增表空行也照做 |
| 耗时上限 | 单轮预估 1–2 分钟；填写硬超时阈值（覆盖 24 请求串行 + 重试并留余量；建议 ≤5 分钟），超时停止本轮并记录 |
| 回滚 | 本次写入行按 `(instrument_code, trade_date)` 备份并删除；或从快照恢复；DDL 回滚 SQL 已审阅（新表 DROP 仅在全表备份后） |
| 验收 | 23/23 有效行或明确缺失披露；`trade_date` 为美股交易日；4 个正文锚点值来自新浪报价与日 K 对拍；报价行 `pre_close/change_percent/quote_time` 已填，日 K 行对应列 NULL；`collection_log` section `overseas_daily`（或 `global-close`）`status=ok`、rows=23、无 `date_mismatch`；MCP `query_overseas_daily` 只读取回一致 |

### 11.3 妙想窄池 `mx-consensus` / `mx-flow` 首次生产预检

| 字段 | 取值/检查 |
| --- | --- |
| 前置门 | T7P 探针已通过并固化 `query_version`；`MX_APIKEY` 配置；`MX_DAILY_LIMIT_MX_DATA`/默认 500；本次不调用 `mx_search`、不改 `mx_query` proxy 行为 |
| 目标库/窗口 | `qstock_prod`；仅当日（`trade_date=执行日` 上海自然日），无历史 `--date`；一致预期池=`pool_date` 当日 `stock_daily_qfq` 前 75（若 qfq 未就绪回退最近有 qfq 行日并记录 `pool_date`）；资金流按 §3.3 触发子集（空则跳过） |
| 现状与预计量 | `consensus_forecast` 当前 `max(as_of_date)`/行数、TTL 过期待刷新数、`deferred_codes`；首次冷启动最多 25 只（5 批 ×5，串行 ≥8s，约 ≥40s+耗时）；`stock_fund_flow` 当前 `max(trade_date)`/行数；资金流预计 2–4 批（按触发子集，不截断）；记录预计上游请求数=批数 |
| 配额/租约 | 调用前查 `MxQuota`（`mx-data` 技能，`~/.qstock-mcp/quota.json`）已用/上限；预留重试与并发查询余量；不占 baostock 租约；若账本并发原子性修复票未落地，先确保无并发 MX 写入（MCP 查询与 CLI 错峰） |
| 备份/恢复 | 同 11.1；写前全库备份 + `restore-verify`；记录新增表空/存量行与回滚点 |
| 耗时上限 | 填写硬超时阈值（5 批×5 只、串行批间 ≥8s 加响应耗时，建议 ≥5 分钟并留余量）；超时停跑并按已落行/台账记录 |
| 回滚 | 按 `(as_of_date, fetched_at)`/`(trade_date, fetched_at)` 备份并删除本次行；或快照恢复；不改其他表；禁止手工改 `collection_log` |
| 验收 | `collection_log` 对 `consensus_forecast`/`stock_fund_flow` 对应 section 的 `ok/error/empty` 与 detail（`missing_codes`/`unexpected_entities`/`deferred_codes`）；行数与采集请求对上；`query_consensus_forecast`/`query_stock_fund_flow` 只读回读一致；所有缺失/多塞/顺延在响应与报告小节披露；无 PIT 历史回填声明 |

## 12. 验收证据（Spec 级）

1. 本 Spec 与地图 #418 全部已关闭子票 resolution 逐条映射（§13），无「不采」遗漏、无已移出范围事项的残留或悬空引用；所有 blocking 实施边反映真实信息可得性（T10P→T11、T7P→T8 等）。
2. 实施票测试库按 AGENTS.md 两级隔离：每票用 `qstock_test_431_<taskId>` + `qstock_maint_431_<taskId>`（`QSTOCK_TEST_PG_DSN` / `QSTOCK_TEST_MAINT_DSN`），Spec 全部实施票合并后最终集成在 `qstock_test_431` 上跑并保留作验收证据，通过后删除全部 task 级库与维护库（判据：`SELECT datname FROM pg_database WHERE datname LIKE 'qstock%_431_%'` 返回空）。
3. 各实施票按 §9 交付单元/集成测试（fake 适配器 + 隔离测试库）与手册/契约同步；`scripts/qstock_external_contract.py verify` 通过，`tests/infra/test_rc1_anchors.py`、`test_schema_script.py`、`test_restore_acceptance.py`、`test_mcp_pg_role.py`、`test_adr_baseline.py` 对新增 ADR 0037/0038 用例通过；`docs/adr/0005` 仅追加合规边界段，其既有 `## 补记（2026-12-24）` 标题及 0024/0030/0034 的同类门禁失败是 `main`（#429 已合入）遗留问题，另行修复/披露、不混入本 Spec 结论。
4. 生产前预检模板（§11）逐项填写并归档；未执行生产采集/回填/历史结论重写/自动历史报告。
5. 「待验证」项在 Spec/ADR/字典/手册保持「待验证」措辞；用户决策阈值注明用户决策；单轮探针不外推长期性能。
6. 交付分支仅含文档/ADR/Spec 工件并 push；不开回 `main` 的实现 PR（按地图收口约定，Spec 评审后建实施票）。

## 13. 子票决议 → 本 Spec 映射（核对清单）

| 子票 | 决议要点 | 落点 |
| --- | --- | --- |
| #419 研究（海外） | 新浪是唯一可得行级历史日 K 公开源；`gb_$hxc`/`gb_sox` 坑；腾讯缺 `usSOX`；fuyao 无海外；妙想不可替代；美股收盘 = 北京次日 04:00（夏令时）/05:00（冬令时）；12-24 提前收盘/12-25 休市边界；`pre_close`/涨跌幅/时间自证 | §2.2/§2.3/§4.1/§6.3/§8；ADR 0038；研究报告 `docs/research/2026-12-24-overseas-close-source-probe.md`（分支 `research/overseas-close-source`） |
| #420 研究（mx 槽位探针） | 单问句实体上限 5、`tableTruncated=False` 不可信；FY 滚动与显式命 FY1；未来日前向填充；`rawTable` 元与同比 %；20:30/15:00 时间戳待验证 | §2.3/§3.2–3.3/§4.2/§6.4/§7/§8；ADR 0037；研究报告 `docs/research/2026-12-24-mx-auction-slots-probe.md`（分支 `research/mx-auction-slots`） |
| #421 决策（本地消费） | 快照退核心 3 槽；日线聚合广度（剔北交所）与替代就绪；断档三指标；CLV；放量贴地暴跌 10 日×1.5（用户决策）；周线 dist20/bias10/ret4/w_bull + 规范周末日；连板读 `zt_pool` 原值与修复 CLI；财报/周线读面 + 五约束；工具数增量 | §2/§3/§4.4/§5/§6.1/§7/§8/§9 T1–T4；ADR 0035（已 main）+ #428 落档 |
| #422 决策（海外） | 23 只白名单；纯新浪源；`overseas_daily`/`global-close`/`query_overseas_daily`；美股交易日与 `quote_time`；08:20；upsert 防降级；历史回补 NULL 昨收/涨跌幅；MCP 15 工具增量；正文只 4 锚点；ADR 0005 不修订 | §2/§3.1/§4.1/§5/§6.3/§8/§9 T5–T7；ADR 0038 |
| #423 决策（mx 两槽） | 两槽均落库且非预测非核心；窄池前 75；TTL 14 日/25 只/5 只/≥8s；FY1 与 yoy 互校、`rawTable`、as_of 未来过滤；资金流三规则/三项时间校验/剔 HK-US/不 p4；`consensus_forecast`/`stock_fund_flow`；CLI 2 子命令+close 2 section；MCP 2 工具；ADR 0035（顺延为 0037）+ ADR 0005 补记、CONTEXT 词条、配额账本原子性另票；7 项未验证 | §2/§3.2–3.3/§4.2/§5/§6.4/§7/§8/§9 T7P–T10；ADR 0037 |
| #425 决策（60m） | 指数 60m 改判入库 `index_minute60`（9 指数、不复权、无 pending/停牌豁免、`20260101` 起）；`index --frequency 60` + close 非核心 section（+9 查询、20:30 前缺、20:00 才齐）；探针先行；`20260101` 补全核对与 coverage 可选段；个股 60m 回填 #390，日常增量开放阻断；MCP 2 工具（含元数据）；三层独立就绪、门槛 100%/≥95%（待验证）、0.1%+1 手；四标签/`summary.json.minute60`；六指标/红线/盘中不取 60m；不动生产 | §2/§3.4/§4.3/§5/§6.2/§7/§8/§9 T10P–T13；ADR 0036（已 main，PR #430） |
| #390（外部） | 股 60m 全市场回填（2026 窗口） | §4.3/§9 T13 外部数据依赖；非本 Spec 实施票 |
| #428 / #430（配套文档） | #428 ADR 0035 已合入 main；#430 ADR 0036 已合入 main（`37992c9`） | 本分支已合并最新 main 对齐，保留双方词条 |

## 14. 非目标

- 地图 #418 Out of scope 列明的竞价过滤器与当日竞价实时数据（已关闭且未执行、0 上游请求、无库改动；不属本 Spec，不设实施票/读面/任务）。
- 妙想 `mx-xuangu`（智能选股）接入与工具扩展、`mx-zixuan`/`mx-moni` 账号操作类接口（ADR 0005 排除）。
- `market_snapshot`/`auction_snapshot` 历史日期回补；`auction_snapshot` 的功能开发；`conclusions` 历史重写或自动生成 12-22/12-23 历史复盘报告。
- 海外盘中/延迟时段快照落库；美股期货/A50/IF/IC/IM 基差采集建链；`NDX` 单独入库/用 ETF 替代 `SOX`；海外复权因子体系或跨拆股精确收益回测；不从上市首日全量回补、不宣称完整历史深度。
- 妙想历史区间回读（p4）与 PIT 回填；一致预期/资金流进入隔夜预测打分、选股排序或独立买点；配额账本文件锁/原子写（另立 fix 票）。
- 个股 60 分钟线每日增量、个股 60m 全市场回填（#390）、ETF 分钟线、5/15/30 分钟线、月线、指数 qfq/pending 语义；盘中读取 60m。
- 改写既有 `stock_daily_qfq`/`stock_weekly_qfq`/`stock_minute60_*` 写链、`close` 核心 section 契约（ADR 0029/0031）、`coverage` 默认七段、`morning` 结构；新增 `qfq_production_reset` 等清理范围。
- 在本 Spec 分支/本票执行生产采集、生产回填、写业务库、改业务代码或新建实施票（实施票待 Spec 评审通过后按 §9 拆分）。

## 15. Spec 纠偏记录（2026-12-25）

- **被推翻的命题**：§4.3/§3.4 以 baostock 为 `index_minute60` 上游（假设指数 60m 可得并可经探针验证字段/4 根时刻/单位）。
- **一手证据**：用户 2026-12-25 提供 baostock 官方指数文档 https://baostock.com/mainContent?file=indexData.md 明确「指数未提供分钟线数据」；与 T10P #438 实测 2026-12-25 九指数 `frequency=60` 9/9 `status=ok` 但 0 行一致（报告 `docs/research/2026-12-25-baostock-index-minute60-probe.md` 与 #438 评论）。
- **已证实 / 已推翻 / 待验证**：已证实 baostock 不提供指数分钟线、指数 60m 无实测行；T10P 探针动作/租约/预算/只读事实仍有效；已交付票（T1–T10，39 表 / 39 CLI / 19 MCP）不受影响；字段值/4 根时刻/单位/`index_daily` 对拍未验证且不能由 baostock 验证。
- **影响面**：#438（T10P 结论与报告已补充）、#445（T11 不得启动）、#446（T12）、#447（T13）、#448（T14 总校依赖全量）；未产生 `index_minute60` 的 DDL/适配器/代码/测试（当前仅在文档/规范/ADR 中提及）。
- **未拍板选择（实施阻断，不静默选边）**：(a) 另立新研究/ADR/用户决策评估替代源（其他行情源指数分钟线）并另定契约；(b) 从本 Spec 当前范围移除 `index_minute60` 及 T11–T13，按已交付 39 表 / 39 CLI / 19 MCP 由 T14 按新范围收口。两者均需用户决策；此前 #445–#448 保留 OPEN 并写入阻断说明，不把未验证项写成已验证。
- **后续（2026-12-26 用户决策）**：选择 **(a) 探索替代源**（新浪候选，见 §16），不采用移除范围方案；§15 的待拍板项由 §16 承接。

## 16. AKShare 替代源研究、探针结果与增补决策（2026-12-25～26）

- **背景**：baostock 官方指数数据文档明确「指数未提供分钟线数据」（https://baostock.com/mainContent?file=indexData.md ），与 T10P #438 九指数 `frequency=60` 0 行一致；§15 记录在案。用户随后指定研究 AKShare，并明确按「历史指数分钟 K 线 + close 日内分时/分笔」两步评估；2026-12-26 用户回复「可以，继续全面的研究」并同意把本节增补进 Spec #431。
- **一手研究文档**：
  - `docs/research/2026-12-25-akshare-index-minute-source.md`（AKShare 文档/源码：`#id25` 的 `stock_zh_a_hist_min_em` 不支持指数；新浪 `stock_zh_a_hist_min_sina` 支持股票或指数 1/5/15/30/60、`adjust=""` 不复权、`datalen=1970`；东财指数专用 `index_zh_hist_min_em` 有 map 翻页限流/fqt=1/仅近期数据风险）；
  - `docs/research/2026-12-25-akshare-index-intraday-source.md`（`stock_intraday_sina` 仅大单≥400 手、无 amount、多页请求；`stock_zh_a_tick_tx` 文档只写股票、无日期参数、分页无上限；`stock_intraday_em` 不支持指数；同源 `stock_zh_a_hist_min_sina(period="1")` 是较现实的兜底候选）；
  - 探针报告：`docs/research/2026-12-25-b1-sina-index-minute60-probe.md`、`docs/research/2026-12-26-akshare-index-multi-probe-b2-p1-p2.md` 及其 artifacts。
  - 腾讯 60m 探针报告：`docs/research/2026-12-26-tencent-index-minute60-probe.md` 及 `docs/research/artifacts/2026-12-26-tencent-index-minute60-*.json`。
- **实测摘要（单轮样本，不外推长期；全部 HTTP 200、串行 ≥3s、连续 3 失败熔断未触发、无业务库写入；`qstock_prod` 仅只读 SELECT）**：
  - **B1（1 次）**：新浪 `stock_zh_a_hist_min_sina(sh000001, period=60, adjust="")` 返回 1,970 行；覆盖 `20241216 14:00`–`20261225 15:00`；492/493 天恰 4 根标准时刻；`20261224` 4 根；`volume`=股（与 `index_daily` ratio 1.0）、`amount`=元（÷10000→万元，ratio 10000.0002）；开/收与日线 2 位小数舍入一致（原始差 -0.001/+0.004，非 0 差）；`day` 为 `YYYY-MM-DD HH:MM:SS` 非 17 位 `bar_time`。
  - **B2（8 次，合计 9 指数）**：9/9 均返回（000680 1876 行、最早 20250120；其余 1970 行、最早 20241216），覆盖 20260101 起、最新 20261225；各 20261224 均 4 根标准时刻。**8/9（除 399001）量额与 `index_daily` 对拍通过**（volume ratio 1.0；amount ÷10000 ratio 9999.9996–10000.0006；价格差 ≤0.005 为 3/2 位舍入）。
  - **399001 异常**：`index_daily` 与**新浪/东财/腾讯日线**三方一致（20261224 volume 47,544,457,300 股、amount 65,790,113.49 万元），根因不在 `index_daily`；新浪 **60m** 399001 虽价格一致，但 Σ4 volume 仅 13,874,170,663（ratio 0.2918）、Σ4 amount 仅 306,538,643,456 元（÷10000 后 ratio 4659.34），多日非固定比例（0.277–0.307 / 4586–5305），**不能按统一单位换算接入**；处理待拍板（排除 399001 / 另源 / 上游数据异常追踪）。证据：`docs/research/artifacts/2026-12-26-399001-cross-source-check.json` 及探针报告 §2。
  - **P1（1m，2 次含 1 次分析 bug 重试）**：`sh000001 period=1` 返回 1,970 行，仅约 8 个交易日（首日 58 行，其余 239 行/日；09:31–11:30、13:01–14:58、15:00，缺 14:59）；1m 按 4 桶聚合（60/60/60/59）与 `period=60` 在 20261224/25 两日 8 桶 **open/high/low/close/volume/amount 差全为 0**；仅适合作 `close` 近期/当日兜底，不能历史回补。
  - **P2a/P2b**：腾讯分笔 `sh000001 p=0` HTTP 200 **0 字节**；新浪 `CN_Bill.GetBillListCount` sh000001 / 2026-12-24 响应 `"0"`（count=0）；均**未取证到支持指数**，不推荐作为步骤 2 主路径（文档另有限大单/无 amount/仅股票限制）。
  - **T（腾讯 `mkline m60`，2 次 HTTP 200；另有 2 次 `web.ifzq.gtimg.cn` DNS 失败未到上游）**：`proxy.finance.qq.com/ifzqgtimg/appstock/app/kline/mkline?param=<sh000001|sz399001>,m60,,16` 返回 16 根 × 4 日（20261222–20261225），4 根标准时刻 `10:30/11:30/14:00/15:00`；`sh000001`、`sz399001` OHLC **精确**等于 `index_daily`（8/8 指数-日）；`volume` 单位为**手**（×100 为股，Σ4 对日线：000001 差 0，399001 差 +13/+29/-6/+100 股，容差内；证明腾讯 60m 399001 量能匹配日线）；但响应**无 amount 字段**（第 7 项 `{}`，第 8 项与 volume 固定比例、非成交额），无法满足 `Σ4 amount` 对拍；时间格式 `YYYYMMDDHHMM` 12 位。未测 9 指数全量/完整窗口/640 上限/分页/20:30 当日/限流稳定性。**契约阻断：腾讯可作 399001 的 OHLCV 次选，但 amount 契约需拍板（允许 NULL 或继续回退东财）。**
- **2026-12-26 用户决策（按当前进展）**：
  1. **采纳新浪 `stock_zh_a_hist_min_sina` 作为 `index_minute60` 替代源候选**（1A），继续完成验证与契约定稿后恢复 T11–T14；
  2. 授权 399001 小范围只读核对（2A，已执行，见上：`index_daily` 无错，新浪 60m 量额异常；具体处置待再拍板）；
  3. 授权下一交易日 **2026-12-28 20:30** 当日可得性探针（`period=60` 与必要时 `period=1`）；
  4. 允许在 Spec #431 增补本节及上述研究/探针记录。
  5. **源优先级（2026-12-26 用户决策）**：指数分钟线数据源顺序为 **新浪（Sina，首选）→ 腾讯（Tencent，次选）→ 东财（Eastmoney，末选）**；东财封禁 IP 最严，放最后并采用最保守节流/熔断。任何回退必须显式披露（响应/台账/`source` 列，不静默换源）；同一条 bar 不从多源拼接。399001 新浪 60m 量额异常按该顺序走腾讯（东财兜底）；腾讯 `mkline m60` 已有一手最小探针（见 T 条，2026-12-26）：OHLCV 匹配日线但无 amount，契约待拍板；验证前 399001 仍阻断，不得直接启用。
- **待拍板/待验证（未写成已验证；T11 不启动、不写生产）**：
  - 399001：按源优先级走腾讯（东财兜底）；腾讯 `mkline m60` OHLCV 已验证（样本 4 日）但**无 amount**，需拍板「腾讯 amount=NULL/仅校验 volume」或「继续回退东财（另做最小只读探针）」；20:30 当日 60m/1m 是否含 T；`period=1` 对其它 8 指数覆盖与聚合一致性（本轮仅 000001）；
  - 新源契约：`source`（建议 `sina`）、`day`→`trade_date`+`bar_time` 映射（保留 17 位或改格式）、价格 3 位小数 vs `index_daily` 2 位容差（≤0.005/舍入一致）、`volume`=股、`amount`=元÷10000→万元、`datalen=1970` 滚动窗口的每日增量持久化、20:30 前可用性与限流/熔断参数；
  - 完成以上并写入 ADR/Spec 修订后，再按序恢复 T11（`index_minute60` DDL/适配器/`index --frequency 60`/close 非核心段/coverage）、T12（两个 60m MCP 工具）、T13（runner 60m 三层消费）、T14（总校；目标计数按最终决策重算）。
  - **探针请求计数（已执行）**：B1=1、B2=8、P1=1+1（重试）=2、P2a=1、P2b=1、399001 源核对=3、腾讯 T=2（另 2 次 DNS 失败本地尝试，0 上游 HTTP）；合计 **18 次真实只读 HTTP**（不含文档/源码页面抓取；所有上游请求串行、相邻 ≥3s、无密钥、无生产写入）。

## 17. 2026-12-26 决策：先推进实现、核实后置（ADR 0039）

- 用户 2026-12-26 指示「可以开干，因为再也没有其他数据源了，那个核实的任务后置」：不再等待腾讯全量/窗口/20:30/东财探针全部完成，按现有已取证源启动 T11–T14；未完成核实项继续标「待验证」，不写成已验证结论。
- 新 ADR：`docs/adr/0039-index-minute60-source-contract.md`（Accepted，承接/局部替换 ADR 0036 §2）：
  - 启用源链为 **Sina → Tencent**；Eastmoney 末选暂不实现/不发请求（探针后置）。
  - 单指数单次抓取按链选择源；Sina 失败/空/写前校验不通过时显式回退 Tencent，响应/台账/`source` 列留痕，不静默换源，同 bar 不跨源拼接。
  - Tencent 无 amount：允许 `source='tencent'` 行 `amount=NULL`，披露 `amount_missing`，仅校验 volume/OHLC；Sina 仍需 amount 对拍。
  - `bar_time` 统一规范为 17 位 `YYYYMMDDHHMMSSsss`（映射补零毫秒，非上游原串逐字）；`trade_date` 取前 8 位；窗口 `20260101` 起；4 根标准时刻无停牌豁免。
  - 价格容差 `|Δ|≤0.005`（Sina 3 位 vs 日线 2 位）；volume 股、amount 万元；volume 容差相对 0.1%+绝对 1 手（100 股），amount 容差相对 0.1%+绝对 1 万元（工程阈值，待验证）。
  - 请求纪律：串行，Sina 相邻 ≥3s / Tencent ≥3.5s（探针条件，长期限流待验证），连续 3 个连接级失败熔断停轮；校验/参数错误零重试。
  - T11–T14 按本决策恢复；`20260101` 至今生产补全另立生产执行票，不在本 Spec 执行生产写入。
- **仍未验证 / 后置**：腾讯 9 指数全量与完整窗口/640 上限/分页、20:30 当日可得性、后续 20:30 定时探针结果、Eastmoney 备用源、全市场 ≥95% 与 0.1%+1 手容差、个股 60m 全市场回填 #390 / 每日增量。

## 18. 2026-12-26 T11–T14 实施进展（代码落盘，生产未执行）

- **T11（#445）**：新增 `src/qstock_cli/sql/037_index_minute60.sql`（第 40 张现役表，`bar_time` 17 位、`amount` 可空、`source ∈ sina/tencent`）与 `qstock_core/domain/index_minute60.py` 纯校验；适配器 `SinaIndexMinute60Adapter`（≥3.0s）与 `TencentIndexMinute60Adapter`（≥3.5s，`amount=NULL`）；`fetch_index_minute60` 串行 Sina→Tencent 显式回退、`index_daily` 写前对拍、连续 3 个连接级失败熔断、台账/响应/行 source 留痕；`index --frequency d|60`（既有命令参数）、`close` 非核心 section `index_minute60`、`coverage --sections index_minute60`；schema/锚点/恢复键 39→40。**未写生产库**。
- **T12（#446）**：新增只读 MCP `query_index_minute60`、`query_minute60_qfq`（`qstock_core/read_model/minute60.py`；行模式 + `aggregate="market"` 服务端聚合不返回全市场原始行；`MCP_PG_DSN`、零上游/租约/DDL）；`scripts/mcp_pg_role.sql` 只读白名单 32→34（`stock_minute60_qfq`/`index_minute60`）、`required_tables` 37→39；外部契约快照 MCP 19→21 / CLI 仍 39；`docs/mcp-pg-role.md`、数据库字典与知识图谱同步。
- **T13（#447）**：`review_runner.py` 新增 `minute60` 步骤（指数 9 + 全市场聚合 1 + 窄池 75 只 = 85 只读 MCP 请求；`midday` 零查询）；三层独立就绪/降级、固定四标签、`summary.json.minute60` + `render.md`「## 60 分钟线」；六项描述性指标（CLV 取日线、20 日尾盘量比用均值之比）；窄池核心池未满不出明细；`SKILL.md` 补 60m 复盘窗口/红线/四标签。
- **T14（#448）**：跨文档/契约/工件总校：现役表 40、MCP 21 工具、CLI 39 命令、只读白名单 34（`required_tables` 39）；`scripts/qstock_schema.sql`、RC1 锚点（40 表 / 360 抽样）、`RESTORE_TABLE_KEYS`（40）、`docs/contracts/qstock-external-contract.json`、`README/CONTEXT/知识图谱/数据库字典/操作手册`同步。
- **验证记录（本工作树）**：外部契约 `verify ok`；`tests/adapters` 589 passed；`tests/mcp` 167 passed；`tests/core` 161 passed/23 skipped；`tests/integration/test_mcp_pg_role.py` + `test_restore_acceptance.py` 27 passed；`tests/cli/test_scheduler.py` 54 passed、`test_mx_close_sections.py` + `test_close_post_close_collection.py` + `test_index_minute60.py` 26 passed、`test_init_database.py` 通过；`tests/infra/test_rc1_anchors.py` / `test_test_suites.py` / `test_core_import_boundaries.py` 通过；`skills/daily-review/tests` 142 passed + 唯一失败项（旧工具集合断言）已修复并重跑通过。历史遗留失败：`tests/infra/test_adr_baseline.py` 5 个旧 ADR 标题、`tests/cli/test_schema_script.py` `overseas_daily` 旧约束名漂移（与本票无关，仍现）。
- **未执行/后置**：未执行生产采集、回填、备份恢复或任何 `qstock_prod` 写入；腾讯 9 指数全量/完整窗口与 20:30 当日可得性、后续 20:30 探针、Eastmoney 末选探针、限流/TPS、全市场 ≥95% 与容差验证、个股 60m 全市场回填 #390 / 每日增量仍按 §17 后置，保持「待验证」。
