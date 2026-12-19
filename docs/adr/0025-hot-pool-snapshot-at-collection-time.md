# ADR 0025：同花顺热榜按 CLI 执行时刻落快照（`hot_pool`，自然日键、同日重跑覆盖）

Status: Accepted
Baseline: 0.1.0rc1

## Context

同花顺官方数据服务（fuyao）热榜有 4 个 GET 端点（一手调研
`docs/research/2026-12-19-ths-hot-list-fuyao-api.md`）：当前榜两端点
`hot-stock-list`（A股热股榜单）与 `skyrocket-list`（飙升榜）带 `heat`/`rank_change`/
`rank_trend` 与 `period`（`day`|`hour`）、`limit`（1..100，默认 30），**无分页**；
`hot-stock-list-history` 是按自然日的固定 Top30 排行（仅 `rank`，滚动一年）；
`hot-stock-rank-trend` 是单只个股的按自然日 `rank` 序列。实测 `period=day` 的当前榜是
**24 小时级别滚动榜**，与 `hot-stock-list-history` 同一日期的当日日榜不是同一份
（Top30 只重叠 21/30、Top1 不同），且 `data.timestamp` 实测≈请求时刻（像请求时组装），
不能当刷新时点或日切。官方文档、MCP 页与仓库 CHANGELOG 对热榜的刷新时点与频率未写
任何口径。

时间线在发展：突发新闻会让热榜在盘中和日间持续变化。用户决策（2026-12-19）：
**每日在 CLI 执行时刻保存一份当前热榜作为快照**，接住「执行这一刻的榜」，不去对齐
history 日榜，也不落 `period=hour` 榜与 `rank-trend`。

**数据定位（用户 2026-12-19 决策）：探索性积累，不是权威客观事实。** `hot_pool` 不承担
任何「必须准确、必须完整」的业务语义，也不作为交易、复盘或指标计算的判定依据；它只是
先按固定的轻量口径把「执行那一刻的热榜」留下来，**为未来分析积累数据**——将来用来观察
热榜与价格/成交、涨跌停、龙虎榜、资讯等其他数据面之间的相关度、检验假设。正因为是积累
性质而非权威事实，才不要求连续性、不做回填、不设严密校验，也接受同样的榜同一天重跑
覆盖；将来若被证明有分析价值，再按正式数据面另行收口（口径、校验、消费、回填各自立票）。

## Decision

1. **只落当前榜两端点**：`hot-stock-list`（`list_type='hot'`）与 `skyrocket-list`
   （`list_type='skyrocket'`），`period` 固定 `day`、`limit` 取官方上限 100（单次取全，
   无分页）。`hot-stock-list-history` 日榜、`hot-stock-rank-trend`、`period=hour` 榜均
   不落库（hour 榜的刷新节奏无官方口径也未验证）。
2. **快照日期是自然日、由执行时刻决定**：`snap_date` = CLI 执行时刻的上海自然日
   （`yyyymmdd`，非交易日照常落），**不是交易日** `trade_date`；CLI 不暴露改期参数。
   响应 `data.timestamp` 原值落 `snap_ts` 作审计列，不作键、不当刷新时点或日切。
3. **表 `hot_pool`，业务键 `(snap_date, list_type, stock_code)`**（第 23 张现役表，
   `src/qstock_cli/sql/026_hot_pool.sql`）。字段以同花顺为准：`stock_code`←`ticker`
   （缺/空白整榜拒绝，不伪造）、`stock_name`←`name`、`rank`、`heat`（**上游原串 text**，
   文档明示保留原始字符串，不转数值不做算术）、`rank_change`（整数，上游 `null` → NULL）、
   `rank_trend`（`up`/`down`/`flat`/`unknown` 原值）、`snap_ts`；`thscode` 不落库；
   无源列一律 NULL 不伪造；没有金额/成交量换算。
4. **写入语义按 `(snap_date, list_type)` 事务内 DELETE + INSERT 整日整榜原子替换**
   （`repository.replace_hot_pool_day`，复用 `replace_zt_pool_day` 范式）：
   `rows is None` 保留旧行、上游确认空列表删空该日该榜、同代码 last-wins 去重。
   **没有每日一次守卫**——快照语义是「执行时刻的榜」，同日重跑就是用最新执行时刻的
   榜单覆盖当日快照（`snap_ts` 可区分覆盖时点），跨日互不覆盖；台账 append-only
   逐次留痕。
5. **两榜各自独立成败**：成功榜照常替换、失败榜入 `partial_error`；两榜全败才 error
   （连接级聚合为 `upstream_unreachable` 并带 retry_advice）；缺
   `HITHINK_FINANCE_API_KEY` 或上游 `2003` 为配置错误，不写任何行、不回退。台账
   section 记 `hot_pool`（`collection_log.trade_date` 记 `snap_date` 自然日），三态同
   其余 section（空榜 `empty_kind=no_data_for_date`）。
6. **采集节奏复用 ADR 0024 的未验证缺省**：串行、最短间隔 0.5 秒、限流与网络各
   `(1,2,4)` 秒最多 3 次重试、`daily_limited`/`2003`/`1xxx`/`2xxx` 立即致命不重试；
   单次执行请求数 = 所选榜单数（1 或 2）。热榜与三池共用同一账户额度是推断（未实测），
   秒限额/日额度/并发上限数值官方仍未公布，参数与容量全部标「待验证」。
7. **只经独立 CLI `qstock-scheduler hotpool [--list hot,skyrocket]` 写入**：写路径显式
   `ensure_schema`；不接入 `close` 每日批、不加 MCP 查询面（外部契约 13 工具零变更），
   消费方与回填另立票。

## Consequences

- 现役表 22 → 23 张：`scripts/qstock_schema.sql` 重生成、RC1 数据库锚点
  `docs/contracts/qstock-rc1-database-anchor.json` 增 `hot_pool` 表项（0 行、0 抽样）、
  `restore_acceptance.RESTORE_TABLE_KEYS` 与恢复验收计数、`scripts/mcp_pg_role.sql` 与
  `docs/mcp-pg-role.md` 只读白名单（17 → 18 张）、`qstock-external-contract.json` CLI
  命令 27 → 28（新增 `hotpool`）同一次交付改齐；锚点与抽样总数不变，恢复验收业务键随
  之上报。
- 快照只存在于「执行过的自然日」：没有执行的日子无行、不可回填（当前榜无法重取过去的
  时点），`snap_date` 也不代表交易日历；跨日/跨源比较必须带 `snap_ts` 与执行记录解释。
- `collection_log.trade_date` 对 `hot_pool` section 是自然日快照日期，不是交易日——
  消费台账的连续性检查不要把 `hot_pool` 当逐交易日必备面；它也不进每日复盘就绪检查与
  `coverage` 必备清单。
- **数据定位是探索性积累而非权威事实**：不承诺完整性/连续性、不做回填、不设日频校验；
  表与其他市场事实（qfq、zt_pool、快照、龙虎榜等）不是同等重要的数据，缺失、被清空或
  后来放弃采集都不构成业务事故，只需在台账里如实留痕；面向的相关性分析属未来工作，
  它说明「这只是为将来观察相关度积累的样本」而不是可依赖的口径。
- 离线契约测试的 fixture 手写自一手调研字段形状（非录制响应）；首个真实快照入库前不改
  口径，真实采集的样本条件只在交付记录与数据库字典中注明。
