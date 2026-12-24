# ADR 0038：海外收盘锚点——独立表 `overseas_daily` 与 `global-close` 采集

Status: Accepted
Baseline: 0.1.0rc1
Spec: #431（主 Spec《复盘增强数据面》；决策 #422）

## Context

`daily-review` 需要一个只描述「海外正式收盘」的外部先行变量（开盘方向与外部情绪映射），不能拿盘中或延长时段报价冒充收盘。地图 #418 的研究 #419 与用户决策 #422 已给出一手结论：

- 美股常规 16:00 ET 收盘 = 北京时间次日 **04:00（夏令时）/ 05:00（冬令时）**（不是 05/06）；12-24（周四）预计 13:00 ET 提前收盘 = 北京 12-25 02:00，12-25（周五）美股休市而 A 股开市；官方日历页本次未能一手核验（待验证）。
- 公开源中只有**新浪**同时具备：日 K `US_MinKService.getDailyK` 的行级交易日（SOX `.sox` 2014-01-16 起等）、`hq.sinajs.cn` 批量报价（需 `Referer: https://finance.sina.com.cn`，1 次覆盖全部白名单）、`f25` 美东常规收盘时间自证；腾讯 `qt.gtimg.cn` 缺 `usSOX` 且 `usHXC` 仅两位小数、K 线对美股只回 1 行；fuyao 无海外端点。新浪报价 `gb_hxc` 是另一只证券（金龙必须 `gb_$hxc`）、`gb_spx` 为空（标普用 `gb_inx`）；上游代码只应存在适配层。新浪日 K 与报价均为不复权原始价，跨拆股不可硬算昨收/涨跌幅。
- 妙想 mx-data 可作对拍/补缺候选但不进入自动采集链；且 ADR 0005 规定 mx-data proxy 不规格化、不落库，本次不让妙想参与海外落库，维持原边界。腾讯只保留为显式人工对拍。
- 2026-12-24 15:55 CST 单轮探针：1 次批量报价 + 23 次串行日 K（≥1s 间隔）实测 23/23 返回有效报价与日 K、末日均为 `2026-12-23`；ETF `IWM` 日 K 亦可用。单轮样本不外推长期性能。

## Decision

### 1. 固定 23 只白名单与业务代码

- **指数 4**：`SOX`（费城半导体）、`IXIC`（纳斯达克综指）、`SPX`（标普500）、`HXC`（纳斯达克中国金龙）。
- **ETF 1**：`IWM`（罗素2000 ETF）。
- **个股 18**：`NVDA`、`TSM`、`ANT`、`MU`、`SPCX`、`AAPL`、`TSLA`、`AMD`、`AVGO`、`AMZN`、`META`、`SNDK`、`GOOGL`、`MSFT`、`WMT`、`NFLX`、`CRWV`、`PLTR`。
- 业务键使用规范大写代码 `instrument_code`，`asset_type ∈ ('index','etf','stock')`；上游特定符号（`.sox`/`gb_$sox`/`nvda`/`gb_$hxc`/`gb_inx` 等）只在适配层映射，不入业务键。`NDX` 不纳入（与 `IXIC` 重叠），不用 ETF 替代 `SOX`；`--codes` 传非白名单代码时参数校验直接拒绝。
- 历史深度以上游实际返回为准（各标的起点不同，最短如 `ANT` 2026-11-19 起），**不宣称自上市首日起全量**。

### 2. 唯一主源与读取方式

- **自动采集仅新浪**：
  - 当日/最新已收盘日：1 次 `hq.sinajs.cn` 批量报价（`Referer: https://finance.sina.com.cn`）→ 4 位小数 OHLC（`f1` 收、`f5` 开、`f6` 高、`f7` 低）+ 官方昨收 `f26`（`pre_close`）+ 官方涨跌幅 `f2`（`change_percent`，百分点）+ 成交量 `f10` + 时间戳 `f25`。
  - **写前交叉核对**：用新浪日 K 最新行日期 `d` 与 `f25` 解析出的美东交易日对拍；一致且对应美股交易日已收盘才落库；不一致拒写（`date_mismatch` 语义）。盘中若日 K 含当日动态 bar 而 `f25` 仍是上一收盘日，两者不一致即拒写当日未收盘行。
  - `--start/--end` 历史区间逐标的新浪日 K（单票一次返回全历史；`num/count` 无效），只按给定美股交易日区间过滤落库。日 K 无官方昨收/涨跌幅/时刻列，回补行 `pre_close` / `change_percent` / `quote_time` 必须 NULL，禁止用不复权相邻收盘硬算（杜绝拆股日 -90% 假跌幅）。
- **对拍**：腾讯只作显式人工核对（不自动发请求、不自动 fallback、缺失不阻塞）；文档注明其缺 `usSOX` 与精度限制。妙想不进海外自动采集链；本 ADR 不改变 ADR 0005 的 proxy 立场。
- **串行纪律**：请求串行、相邻 ≥1 秒（保守缺省，待验证）；连续 3 个连接级失败熔断停轮（保留已成功行，未完成部分 `partial_error`/error），配置/数据校验失败立即停轮零重试；节流/熔断参数实现处旁注验证日期与条件；记录实际请求数；不占 baostock 租约/额度、不占妙想配额。无密钥。长期限流/TPS 未验证。

### 3. `overseas_daily` 与日期/单位语义

- 新表 `overseas_daily`（原始事实，不复权）：`PRIMARY KEY (instrument_code, trade_date)`；列 `asset_type`、`open/high/low/close`、`pre_close`、`change_percent`、`volume`、`amount`、`quote_time`、`source`（恒 `'sina'`）、`fetch_method ∈ ('quote','daily_k')`、`fetched_at`。
- **`trade_date` = 美股（America/New_York）实际交易日**（由 `f25`/日 K `d` 自证），禁止用 A 股交易日或「A 股日 −1 自然日」推算；`collection_log.trade_date` 用同一美股交易日。`quote_time` 由正则解析 `f25`（如 `Dec 23 04:00PM EST`）后按 `ZoneInfo("America/New_York")` 处理 EST/EDT 并转 UTC 存储，**禁止用 `strptime("%Z")` 固定 UTC−5**；`quote_time` 取上游实际收盘时间，提前收盘日照实存（不硬编码 16:00）。
- **单位规约**：价格保留美元/点位原值（不复权、不换算人民币）；`volume` 为**股**；`amount` 为上游美元成交额按 ADR 0006 统一 ÷10000 → **万美元**（USD/10000，币种 USD、不换算人民币；字段与字典注明），不是人民币金额；指数行 `volume`/`amount` 恒 NULL（上游 0 或与快照不一致，不落 0 冒充成交），ETF/个股上游 0/缺失→NULL。
- **Upsert 防降级**：已有 `fetch_method='quote'` 的行，后续 `daily_k` 重跑不得覆盖 OHLC 精度、`pre_close`/`change_percent`/`quote_time` 或降级 `fetch_method`；反过来允许 `daily_k → quote` 用报价行补齐同日精度与官方字段（`fetch_method` 更新为 `'quote'`）。
- **休市/滞后披露**：读面与盘前批返回最近已收盘美股交易日数据时输出显式字段（`latest_trade_date`、`is_latest_expected`、`lag_note`）说明是否非「昨夜新收盘」及原因（如美股周末/节假日休市、提前收盘后切换边界）。不硬编码猜测日期；官方节假日表未完整接入时保守返回 `null`/待确认并声明，不得把库内旧行说成昨夜新收盘。

### 4. 固定 CLI 与调度

- 独立顶层命令 `qstock-scheduler global-close`，参数：缺省当前最近已收盘美股交易日；`--date YYYYMMDD`（美股交易日单日）；`--start YYYYMMDD --end YYYYMMDD`（美股日期区间回补）；`--codes` 白名单子集。业务键幂等 upsert；不塞入 `morning`/`close` 的 section（不改 ADR 0029 契约与 A 股目标日语义）。
- 08:20（北京）每日运行（`morning` 08:30 前；美股收盘后 ≥3h）；`docs/scheduler-launchd.md` 提供安装样例；不改 `morning`/`close` 现有调度。
- 状态与错误沿用 ADR 0007：三态/`partial_error` 明示，日期自证不符 `date_mismatch` 零写；不静默换源。

### 5. MCP 只读面、外部契约与定位

- 新增只读 MCP `query_overseas_daily`（21 工具总盘中的第 15 个；本 ADR 只负责该 1 个）：接受 `codes`（缺省全部 23，非白名单报错）、`start_date`/`end_date`/`limit`；返回按 `instrument_code, trade_date` 升序行 + `source`/`fetch_method`/`quote_time` + 日期元信息（`latest_trade_date`/`is_latest_expected`/`lag_note`）。不触发上游、不需要租约、不提供写入口。
- 同步外部契约快照 capture/verify、`scripts/mcp_pg_role.sql` 白名单（加入 `overseas_daily`）、`docs/database-dictionary.md`、`docs/knowledge-graph.md`、`CONTEXT.md`「海外收盘批」词条及锚点/恢复键。
- **定位**：非核心「海外先行变量」，只管开盘方向/外部情绪映射，不进 A 股个股/板块隔夜荐股预测打分。缺失或滞后在 `data_gaps`/披露段说明，**不阻断收盘复盘就绪**。报告正文固定卡片只列 4 个锚点 `SOX`、`IXIC`、`NVDA`、`HXC`；其余 19 只只落库与 MCP 可查，不进正文默认表。附「最近已收盘美股交易日 + 是否昨夜新收盘」时点标注。

### 6. 生产执行边界

本 ADR 只定义契约；生产首次执行另票，执行前按预检模板记录目标库（`qstock_prod`）、目标美股交易日/窗口、当前表最大日期与行数、预计请求数（当日 24 次/区间 23 次）、串行节流、备份与 `restore-verify`、回滚方式、验收查询；本 ADR 不执行生产采集。

## Consequences

- 海外收盘成为独立、可复验的新事实表（新增现役表第 4 张入 40 表 schema），不复权、美元/点位价格与万美元金额、不污染 A 股日线/复权模型与 ADR 0005。
- 业务日期统一以美股交易日及其时区为准，A 股节假日/美股节假日不匹配的滞后能显式披露，不靠日期猜测。
- 新增第 15 个 MCP 工具与 1 个 CLI 顶层子命令（35 → 39 全项目的一部分），外部契约快照必须重捕获，且工具数 14 → 21 的跨文档计数同步。
- 非核心定位使海外源故障或缺失不会卡住收盘复盘；代价是报告不对缺失的海外锚点做强归因。
- 不复权原价不支持跨拆股区间的精确收益率回测；需要另立复权方案。

## 未验证 / 待实施（不得写成已验证结论）

1. 美股盘中/盘前时段新浪报价 `f1`/`f24`/`f25` 更新行为；腾讯 `f9/f19`、市场状态串完整取值。
2. 新浪长期请求频率/限流/TPS；`f3` 刷新语义；指数 `v`/`a` 与快照差异；`f30` 成交额是否全标可用。
3. 官方美股节假日表与提前收盘日（2026-12-24/12-25 为日历惯例推断，官网核验未完成）。
4. 各标的完整历史深度与退市/停牌处理；不复权日 K 与报价的字段对拍长期一致性。
5. 首次生产执行预检与恢复/回滚演练。

## Rejected alternatives

- **腾讯/妙想作为自动主源**：腾讯缺 `usSOX`、`usHXC` 只两位小数、美股 K 线无历史；妙想会突破 ADR 0005 且自然语言接口时点/实体不稳定。只保留腾讯人工对拍。
- **并入 `morning`/`close` 的 section**：会改变 ADR 0029 契约与 A 股目标日语义，且美股节假日与 A 股交易日错位；独立 `global-close` 更清晰。
- **用 A 股交易日 −1 天或固定 16:00 北京时间算 `trade_date`**：会在提前收盘/假期错日；必须由上游 `f25`/日 K `d` 自证。
- **历史回补用相邻收盘硬算 `pre_close`/`change_percent`**：拆股日会产生假跌；保留官方报价字段，缺失即 NULL。
- **把 `gb_hxc` 当金龙或用 `gb_spx` 取标普**：前者是另一只证券，后者为空；必须使用 `gb_$hxc`/`gb_inx` 且适配层单点映射。
- **把海外收盘当隔夜荐股打分因子或加入核心槽位**：研究只支持开盘方向/情绪映射，非 A 股收益预测；保持非核心、只在 `data_gaps` 披露。
- **把 19 只非锚点全部塞进正文**：正文只列用户核心 4 项；其余只落库/MCP 可查，避免噪音。
- **把 `amount` 换算成人民币或给指数落 0 成交**：跨币种/无量纲错误；采用美元成交额 ÷10000 的万美元口径（遵循 ADR 0006 的万元单位、不换币种）与指数/缺失 NULL 规则。
