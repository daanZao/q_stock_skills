# ADR 0037：妙想 mx-data 规格化落库——窄池一致预期与个股主力资金流

Status: Accepted
Baseline: 0.1.0rc1
Spec: #431（主 Spec《复盘增强数据面》；决策 #423）

## Context

ADR 0005 与 2026-12-24 补记规定：`mx-data` 以 MCP `mx_query` proxy 透传，不规格化、不落库、不进通用 fallback 链，「不能用于批量对账或确定性生产采集」；若要让妙想数据参与 CLI 规格化业务落库，必须另行决策并同步 ADR 与 `CONTEXT.md`，不得默示突破。

2026-12-24 研究 #420 与用户三轮 HITL 决策 #423 给出了两个本地已缺失维度的取舍：机构一致预期与个股主力资金流**均裁决落库**（CLI 规格化写入、MCP 只读消费，ADR 0022 不变）。同一决策明确：两者均为**非预测因子 / 非核心增强槽位**，只进「排雷 + 一致预期兑现门槛」与辅助交叉证据，不进隔夜预测打分、不作独立买点；缺失或未采只披露，不阻断收盘复盘就绪。

一手证据的硬约束：妙想单问句实体上限实测 **5 只**（15 只 × 2 次样本；6/7/8 边界未测），`tableTruncated=False` 不可信、静默少给无提示；一致预期 FY1/FY2/FY3 随当前年滚动（本日 FY1=2026E），问「2026年度」会漏 FY1；日度 `headName` 含未来日前向填充点；数值精度只能读 `rawTable`（`table` 是截断展示串）；资金流问句会多塞 `.HK`（其 `unitName` 谎报「元」实为港元）；分钟级时间戳只有 15:00 后当日的实时块才可证时间归属。妙想各接口官方日额度 500 次/接口/日（ADR 0005 2026-12-24 补记、#416 本地缺省已改 500）。

## Decision

### 1. 对 ADR 0005 的显式例外边界

- 例外**只**覆盖 CLI 固定窄池采集命令：`qstock-scheduler mx-consensus`、`qstock-scheduler mx-flow`，以及 `close` 的两个非核心 section `mx_consensus` / `mx_flow`。它们经 `qstock_core.runtime.mx_client.MxClient` + `mx_quota.MxQuota` 调用 `mx-data` 并把结果**规格化写入** `consensus_forecast` / `stock_fund_flow`。
- MCP `mx_query` 的 proxy 语义完全不变：透传、不规格化、不落库、不进通用 fallback 链；`mx_search`/`query_news` 语义不变；本例外不扩展到 `mx-xuangu`、`mx-zixuan`、`mx-moni` 或其他妙想接口。
- 调用仍受 ADR 0005 的配额纪律约束：按 skill（`mx-data`）独立记账，默认 500 次/接口/日，`MX_DAILY_LIMIT*` 覆盖保留；上游 `code=113` 触顶后停调，不重试、不换源。CLI 与 MCP `mx_query` 共用 `~/.qstock-mcp/quota.json` 的 `mx-data` 日账本。
- 配额账本 `_save` 当前非原子、并发可能丢计数，其文件锁与原子写另立独立 fix 票，不在本 ADR 内解决。

### 2. 共用窄池

- 窄池 = 当日 `stock_daily_qfq` 按 `amount` 降序前 **75**（复用 `select_amount_rank`，与每日复盘技术分析关注池同口径）；**不二次过滤**（ST、北交所、科创板照旧入池）；池可复算，不存快照表。
- 一致预期若当日 qfq 行不可得（独立补采早于 close），回退到最近一个有 qfq 行的交易日并在响应/台账披露 `pool_date`；若全无可用的 qfq 历史，则零请求、`error`（`pool_unavailable`），不冒充。

### 3. `consensus_forecast`（机构一致预期）

- 表：`consensus_forecast`，业务键 `(stock_code, as_of_date, target_fiscal_year)`；列含 `net_profit_forecast_wan`（万元）、`yoy_pct`（百分数值）、`fetched_at`、`query_version`。同一 `as_of_date` 重采 upsert 覆盖并刷新 `fetched_at`；不同 `as_of_date` 只从上线后逐日向前积累。
- TTL = 14 自然日，续期只认成功落库行的 `fetched_at`（失败不续期）；无记录视为最久未取。刷新顺序 = 最久未取优先（NULL 最先），并列 `stock_code` 升序。
- 每日预算上限 25 只（5 批 × 5 只）；超出部分顺延次日并披露 `deferred_codes`。批大小严格 5 只、串行、批间静默 ≥8 秒（保守缺省，长期可用性待验证）；连续 3 个连接级失败熔断停止本轮（保留已成功批/行，未完成记 `partial_error`/error），配额触顶或配置错误立即停轮零重试；节流/熔断参数实现处旁注验证日期与条件。
- 问句模板在代码内版控（`query_version` 逐行记录），必须：显式命中 `FY1`；落库前硬校验 **`FY2 / (1 + yoyFY2/100) ≈ FY1`**（`yoyFY2` 为百分数值，容差 0.5%）、`headName` 只取 `≤ as_of`（过滤未来日前向填充）；任一不过整批拒收（零业务行、台账 `error`）。上线前用 ≤8 次只读探针验证模板能命中 FY1；探针消耗走临时 `MX_QUOTA_FILE`，不污染共享账本。
- `as_of_date` = 上游日度序列中 `≤ 采集日` 的最大 `headName`（`yyyymmdd`）；`target_fiscal_year` 按「`as_of` 所在自然年 = FY1、FY2=+1、FY3=+2」落列（由 yoy 恒等式与本地年报量级互校推断，**待官方确认**）。
- 数值只读 `rawTable`：水平表单位元 ÷10000 → **万元**（ADR 0006）；同比表为百分数值原值；`table` 展示串（2/3/4 位小数、亿/万后缀自动切换）不作数值来源。
- 历史 as-of 序列（月度/日度）**不当 PIT、不回填**：上游无重述标记且 FY 跨年滚动混年；PIT 只从上线之日起自造。

### 4. `stock_fund_flow`（个股主力资金流）

- 表：`stock_fund_flow`，业务键 `(trade_date, stock_code)`；列含 `main_net_inflow_wan`、`super_large_net_inflow_wan`（元 ÷10000 → 万元）、`as_of_ts`（上游分钟戳，时间归属证据）、`fetched_at`、`reason`（触发规则文本，固定顺序逗号连接：`new_in` / `new_in_streak` / `vol_surge` / `gain_top5` / `loss_top5`，沿用 `strong_stocks.reason` 先例）。
- 由 `close` 每日从窄池前 75 按三条规则取并集、去重、`stock_code` 升序、每批 ≤5 只、**不截断**（实际约 2–4 批）：
  1. **新入**：今日新进入前 75（`new_in`）∪ 昨日新入且今日仍在前 75（`new_in_streak`）；昨日/前日榜由 `stock_daily_qfq` 历史 `amount` 现算，不存快照表；历史样本不足时该规则不触发。
  2. **放量**：当日 `amount` 严格 > 前 10 个交易日（不含当日）`amount` 均值 × 1.5（「量」用成交额口径，遵循 `CONTEXT.md` 技术分析成交额口径）；不足 10 日历史不触发。
  3. **涨跌幅前 5**：当日前 75 内按 `change_percent` 排序取最前 5（`gain_top5`）与最后 5（`loss_top5`），并列 `stock_code` 升序。
- 触发子集为空 → 零请求，台账 `empty`（detail `no_trigger`）；若当日 `stock_daily_qfq` 无行 → 该 section `error`（`pool_unavailable`）、零请求、零业务行（不沿用一致预期的 `pool_date` 回退；资金流只认当日 `trade_date`）。
- 三处时间归属校验，任一不符整批拒收：实时块分钟戳 ≥ 当日 15:00:00、`field.startDate` == 当日、`trade_date` == 采集日；20:30 时点的分钟戳/`rawTable` 形态本次未实测 → 首版按「≥15:00 且日期为当日」放行并落台账观察。只落当日截面，拒绝 `trade_date` < 采集日；`p4` 历史区间回读首版不开放。
- 实体白名单强制过滤：只留请求批内 `.SH/.SZ`；`.HK`/`.US` 等一律剔除并计入 `unexpected_entities`（多塞 `01398.HK` 已复现）；其行 `unitName` 谎报「元」实为港元，更证明必须过滤。`rawTable` 元 ÷10000 → 万元。

### 5. 校验、状态与错误契约

- 披露档 `partial_error`：照落已校验通过的行，响应/台账明细记 `missing_codes` / `unexpected_entities` / `deferred_codes`（`missing_codes` 或 `unexpected_entities` 非空）。采集台账状态仍只用既有四值 `ok/empty/error/planned_absent`（不新造词）：有落库行的 `partial_error` 记 `ok` 且 detail 记明。
- 拒收档：整批零业务行 + 台账 `error`——实体集合与请求批全不匹配、`rawTable` 缺失、单位无法确认、FY 年度校验失败、资金流分钟戳 < 15:00 或 `startDate` ≠ 当日、`as_of` 非当日等。空集 `empty`。沿用现役 `partial_error` / `error` / `empty` 词表。

### 6. CLI、调度与读面

- `close` 新增非核心 section `mx_consensus`、`mx_flow`（排在 raw/qfq 增量之后；依赖当日 qfq 算前 75）；MX 故障只记该 section，不改 `CORE_SECTIONS`、不进 `close` 核心中止线（ADR 0029/0031）。
- 独立子命令 `mx-consensus` / `mx-flow`：仅当日重跑 + `--codes` 子集补采，不开放历史 `--date`；CLI 顶层命令 35 → 37（另加 `global-close`、`zt-pool-repair` 后全项目 39，本 ADR 只负责 2 个）；不新增 launchd 任务（沿用 `close` 20:30）。
- 新增只读 MCP 工具 `query_consensus_forecast`、`query_stock_fund_flow`，只读 `MCP_PG_DSN`、不触发 MX 上游、不加写入口；同步外部契约快照、`scripts/mcp_pg_role.sql` 白名单与 `docs/database-dictionary.md`（两表读方）。

### 7. 文档边界

- ADR 0005 增加与 ADR 0037 的边界说明（不改写原正文）；`CONTEXT.md` 新增「机构一致预期」「个股主力资金流」「窄池」词条，并保持 proxy 面主定义（`mx-data` 不规格化、不落库）不变，仅注记本 ADR 的 CLI 窄池例外。
- 与已永久弃用的「板块/概念资金流」严格切分：本 ADR 的 `stock_fund_flow` 是**个股**主力资金流，不是板块资金流。

## Consequences

- `mx-data` 的「不能用于批量对账或确定性生产采集」主约束仍有效；本 ADR 只开出窄池、规格化、可复验的两个 CLI 写入口，MCP proxy 不变。
- 一致预期与个股主力资金流从「临时问答」变为每日可复现的库内事实（仅从上线日起向前积累），但**不是 PIT 历史**，不得用于跨年长序列回测或作为已验证预测因子。
- 缺失/多塞/顺延都会显式披露为 `partial_error`/`deferred_codes`，不静默丢数；MX 故障或配额触顶只让非核心 section 失败，不阻断收盘复盘。
- CLI 与 MCP 共享 `mx-data` 日配额账本；高并发账单原子性修复仍待独立 fix 票，落地前应错峰。
- 新增两表进入 40 表现役 schema、恢复键与 `GRANT SELECT` 只读白名单（28 → 34）及 `required_tables` schema 预检（33 → 39）的一部分，契约快照工具数 14 → 21 的一部分。

## 未验证 / 待实施（不得写成已验证结论）

1. 单问句实体上限恒为 5（仅 15×2 次样本；6/7/8 边界未测）。
2. FY1/FY2/FY3 ↔ 自然年映射（yoy 恒等式 + 本地量级互校推断，待官方确认）。
3. 20:30（`close` 时点）资金流实时块分钟戳/日期字段形态。
4. 盘中（09:30–15:00）`mx-data` 资金流实时累计语义。
5. 主力/超大单净流入绝对值的第三方真值。
6. 批间 ≥8 秒间隔与 500 配额下的长期可用性（串行保守缺省）。
7. `p4` 历史区间回读是否重述、更早窗口深度、是否复现 5 实体内嵌（首版不开放）。
8. 上线前 ≤8 次探针验证固定模板命中 FY1；未验证不得量产。

## Rejected alternatives

- **维持 mx-data 纯 proxy、不落库**：用户 2026-12-24 裁决两个槽位均落库；本地退役/缺失的维度需可复现事实，临时问答无法审计或复现。
- **让 `mx_query` 等 MCP 工具直接规格化落库**：破坏 ADR 0005/0022 的 proxy 与只读边界；写入只能经 CLI 固定入口。
- **全市场或大池每日刷新**：单问句上限 5、每批 ≥8 秒、自然语言接口不稳定性高；窄池前 75 + TTL 14 日 + 25 只/日预算已能满足排雷与门槛需求。
- **历史序列当 PIT 回填**：无重述标记、未来日前向填充、FY 跨年滚动；直接当 PIT 会引入前视偏差。
- **把一致预期/资金流作为隔夜预测因子或独立买点**：研究显示无稳健预测力；明确限定为非预测、非核心槽位。
- **回填 `p4` 历史**：首版能力与重述性均未验证；拒绝扩大范围，留待有限样本复核另立票。
