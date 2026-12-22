# ADR 0028：fuyao 增量数据面落库边界（异动监控/三大报表/打新日历/集合竞价/个股公告）

Status: Accepted
Baseline: 0.1.0rc1

## Context

Spec #309（2026-12-20 完工）在既有 `zt_pool`（ADR 0024）、`hot_pool`（ADR 0025）、
`lhb_basic`（ADR 0027）与 `stock_list` 之外，为同花顺官方数据服务（fuyao）新增了五类
增量数据面：异动监控（`abnormal_monitor`）、三大财务报表（`income_statement` /
`balance_sheet` / `cash_flow_statement`）、A 股打新日历（`ipo_calendar`）、集合竞价快照
（`auction_snapshot`）与个股公告列表（`stock_notice` / `stock_notice_cursor` /
`stock_notice_pool`）。这些面各自带「哪些信息是客观事实、哪些是上游生成解读」「能不能
回补」「单位怎么落」「多久取一次」的边界，若不集中成文，实现、文档与消费方会各自解释。

决策来源是 Spec [#309](https://github.com/daanZao/q_stock_skills/issues/309)（拍板原文
#310 D2–D10，2026-12-20）与 fuyao 限速实测研究
`docs/research/2026-12-20-fuyao-rate-limit-probe.md`（#327 D10 ②，2026-12-20 的单轮样本，
只代表当次条件）。ADR 0024 的未验证限速缺省在本轮继续沿用，不因新面接入而放宽。

## Decision

1. **只写客观面，不把上游生成解读当本地事实**：
   - 集合竞价快照只落 `stage=final`；`stage=live` 不发请求也不落库。短线风向标 `tags[]`
     属主观/解读面（O4），不抓不落库。~~竞价机会（`auction-stock-opportunities`）属 O4~~
     **【2026-12-21 改判 → [ADR 0030](0030-auction-opportunity-o3-verbatim.md)】**
     `auction-stock-opportunities` 改判为 **O3**（枚举码 + 中文名 + 客观数值支撑，非解读
     文本）→ 独立表 `auction_opportunity`、逐字落库不二次分类（issue #341）；**本 ADR 的
     「O4 不落库」规则本身不变，不为 O4 留档开任何例外**。
   - 个股公告只落公告列表元数据 + 原文链接。`notice/detail` 的 `summary.items[]` 与
     `monthly_report_interpretation...` 是上游生成解读（O4）→ 不请求、不落库；不做公告全文
     NLP、事件抽取或公告→事件库映射。
   - 异动监控的语义是**交易所认定 + 平台归类 = O1/O3 混合**：`monitor_type` /
     `monitor_label` 逐字原样落库、不二次分类、不改写上游标签语义，读方不得把类型码翻译成
     交易所结论；异动原因/解读（`anomaly-analysis-*`，O4）不抓不落库。
   - 三大财务报表落三张自有事实表（科目名逐字照上游、可回源核对）；`financials/indicators`
     **不落库**（O3：24 个 `index_id` 的加权/扣非/同比基期公式文档未给，继续只走透传
     section）。

2. **单位约定只在适配器映射层换算**：库内金额列统一万元（ADR 0006）、成交量列统一股
   （ADR 0008），换算收敛在适配器映射层，不散到工具层或读侧。`issue_price` 单位是**元**，
   是价格不是金额，ADR 0006 的万元约定不适用、不 ÷10000；`basic_eps` 元/股同样不套万元；
   `auction_volume` 上游是手且可带小数 → `round(手 × 100)` 落股（单位自相矛盾行置 NULL 并
   计数披露）；`auction_unmatched` 上游原值不换算（可负，单位待验证）；缺失/`null`/`-`/空串
   一律 NULL 不补造，业务键缺/非法整组或整批拒绝。

3. **不可回补语义必须显式**：竞价快照响应没有任何日期字段（`data.timestamp` 是响应组装时刻，
   不是行情时间），`trade_date` 取**本地交易日历判定**，门设在发请求之前；非交易日或交易日
   09:25 定盘点之前走 `planned_absent` 占位台账（零请求、零业务行、退出码 0），不是失败；
   错过的竞价时点无历史端点、不可回补，不做历史回填、CLI 不提供改期参数。打新日历无日期
   参数，按天采即积累，过去的新股日历不可回补。异动监控只给「在监记录」而无按日截面参数，
   落库内容是「当时能取到的记录」、不是完整历史全集（`pagination.total` 可为 `null`，不当
   完整集合，翻页唯一依据 `pagination.has_next`），读方不得宣称「我们有一年/全历史」。

4. **公告重点池必须披露「池外公司公告本表没有」**：公告端点 `thscode` 必填、按票查询，
   全市场 5,500 只 = 5,500 请求/日不可行，故只采写死的重点池 = 当日 `zt_pool` 三池 ∪ 当日
   `hot_pool` 快照 ∪ 当日 `lhb_basic` ∪ 当日成交额前 75（取 `stock_daily_qfq` 当日 `amount`
   降序，口径沿用 daily-review #294 的共享只读排行，`stock_daily_raw` 未参与）；每次运行按
   `pool_date` 整日替换落**完整定义**的池快照 `stock_notice_pool`（来源标签 + 成交额名次），
   `--limit` 只截断本轮实发请求票数并披露 `partial_run`，不改池定义。响应、台账与手册都必须
   写明覆盖边界；游标增量的无游标票不许全量重翻历史（该票只取最新一页），有游标按 `publish_ts`
   水位在一页内遇旧即停、整页皆新才翻下一页且有页数上限并披露截断。

5. **限速参数沿用 ADR 0024 的未验证缺省，措辞保持「待验证」**：串行、最短间隔 0.5 秒，
   限流与网络各 `(1,2,4)` 秒最多 3 次重试，`daily_limited` / `2003` / 其余 `1xxx`/`2xxx`
   立即致命不重试；秒限额数值、日额度数值、并发上限与窗口一律无官方数值，全部标「待验证」，
   不得把单轮样本写成已验证结论。Spec §6 保守节奏模板与 #327 票补齐的两项配置均已接线、
   同属**未验证缺省**：
   - `Retry-After`：`code=4001` 且 message 属限流（`rate_limited` 或缺失/未知；`daily_limited`
     仍立即致命、不等待）且响应头带该头（**数字秒**；缺失/非数字/负值忽略）时，等待
     `min(值, retry_after_cap_s 缺省 30s)` 后走**同一份**限流重试预算；无该头时等待序列与
     旧行为逐位相同。上游至今从未返回过该头（限速实测样本 9 次请求无 `Retry-After`、无
     `X-RateLimit-*`）→ 接线行为属待验证项。
   - 单轮请求上限 `FuyaoRateLimit.max_requests_per_round`：缺省 `None` 表示不设内核级硬上限，
     由各采集面自带的页数/批数上限约束（如 `zt_pool` 每池每日 50 页、异动监控每状态 60 页、
     打新每轮 6 请求、竞价每批 ≤100 只、公告每票 3 页、清单 10 页）；传入正整数时对每次 HTTP
     请求尝试（含重试）在客户端实例内计数，超限抛不可重试的 `FuyaoRoundRequestCapError`
     （`no_retry = True`）。
   - 2026-12-20 单轮实测样本（`docs/research/2026-12-20-fuyao-rate-limit-probe.md`）只说明
     当次 9 次串行请求里 7 次 `code=0`、0 次 429/`4001`、2 次传输层 TLS EOF；实测单请求耗时
     2.1–10.3 秒导致实际起始间隔 3–12 秒，无法据此说明 0.5 秒在秒级窗口安全，日额度数值仍
     待验证。

6. **本轮不加 MCP 工具或读面，只 CLI**：MCP 工具数按仓库实际固定 14 个（权威
   `docs/contracts/qstock-external-contract.json`，本轮零变更）；新表只由 CLI 写、仅 CLI 或
   直接 SQL 可查，`scripts/mcp_pg_role.sql` 只读白名单 27 张保留 `SELECT` 授权（不授予任何
   写权限/DDL），消费方另立票；不接 `close` 每日批、不自动跑，由使用者显式调用。

7. **写入语义与错误契约**：各 CLI 写路径显式 `ensure_schema`；以业务键 upsert 为主且不删旧行
   （异动监控不删上游撤下的旧记录、竞价按 `(trade_date, thscode)` 覆盖同码行但绝不删行、打新
   不做整日删除、财报按业务键幂等覆盖且同批同键 last-wins），只有 `stock_notice_pool` 按
   `pool_date` 整日替换完整池快照。三态错误契约沿用 ADR 0007：逐组/逐报表/逐票独立成败，
   部分失败入 `partial_error` 且这部分不留假成功；全失败才 error，连接级全败归
   `upstream_unreachable` 并带重试建议；缺 `HITHINK_FINANCE_API_KEY` 或上游 `2003` 为配置
   错误不写行、不回退；`daily_limited` 与配置错误立即停轮不再发后续请求。

8. **契约计数与落点**：Spec #309 完工时现役表 32 张、CLI 子命令 34 个、MCP 只读白名单
   27 张、MCP 工具 14 个。新表与迁移脚本一一对应：`sql/028_abnormal_monitor.sql`（异动监控）、
   `sql/029_financial_statements.sql`（三大报表）、`sql/030_ipo_calendar.sql`（打新日历）、
   `sql/031_auction_snapshot.sql`（集合竞价）、`sql/032_stock_notice.sql`（公告三表）；
   各面手册与表语义分别见 `docs/{abnormal-monitor,financial-statements,ipo-calendar,auction-snapshot,stock-notice}-cli.md`
   与 `docs/database-dictionary.md`。

## Consequences

- 集合竞价、打新日历与异动监控都属「执行过的日期/时刻才有行」的积累面：缺失日期不能回填，
  消费方与就绪检查不得把它们当逐交易日必备面；竞价按本地交易日历设门，非交易日与 09:25 前
  只留 `planned_absent` 占位台账。
- 公告数据面的覆盖是「重点池内」而非全市场，且只含列表元数据与原文链接：任何公告消费方必须
  同时披露池定义与「池外公司公告本表没有」，不得据此推断全市场公告事件；无游标的票不漏历史
  翻页，是省请求的主动边界，不是完整性承诺。
- 异动监控的 `monitor_type`/`monitor_label` 是平台归类码与标签，不是交易所结论；`total` 可为
  null，历史深度只能写实测样本，不能写成永久结论。
- 财报三表不落加权/扣非/同比派生指标；`financials/indicators` 继续只走透传，需要落派生指标
  须另立票并另行论证公式来源。
- 限速两项新接线（`Retry-After` 等待与单轮请求上限）在真实限流响应出现前只是按决策落地的
  未验证缺省：不得写成已验证安全，也不得据此宣称上游会返回 `Retry-After` 或放宽日额度。
- 本轮不动 MCP 工具面与 `MCP_PG_DSN` 契约：新表的查询消费需要单独改 ADR 0022 的固定工具数
  与只读白名单验证，并单独立票。

## Considered Options

- **让白名单随新表扩大而不记录在读面约束里**：拒绝——本轮明确不加 MCP 工具，白名单只授予
  `SELECT` 供操作者/未来消费方直查，不能据此认为已有 MCP 查询能力。
- **把 `financials/indicators` 一并落库**：拒绝——加权/扣非/同比基期公式文档未给，落库即把
  猜测固化成事实表。
- **公告采全市场或对池外公司补全历史**：拒绝——`thscode` 必填使全市场采集不可行，且无游标
  深翻会成倍消耗未验证的上游额度。
- **竞价按响应 `timestamp` 推断交易日、或同时落 `stage=live`**：拒绝——时间戳是响应组装
  时刻、非交易日上游仍返回上一交易日行，live 的未定盘数据还会覆盖定盘真值。
- **用上游生成解读补全公告/异动原因为本地列**：拒绝——O4 文本是第三方生成内容，属解读而非
  客观披露事实。
