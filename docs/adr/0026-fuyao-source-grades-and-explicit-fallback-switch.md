# ADR 0026：同花顺官方源（fuyao）的分级结论与灾备显式开关

Status: Accepted
Baseline: 0.1.0rc1

## Context

同花顺官方数据服务（fuyao，`https://fuyao.aicubes.cn`，官方仓库 `Hithink-Tech-Org/Financial-API`）已承载本仓库 `zt_pool` 三池（ADR 0024）与 `hot_pool`（ADR 0025）。Spec [#300](https://github.com/daanZao/q_stock_skills/issues/300) 回答了「现役数据源与已落库数据里，哪些应该换源、哪些可做灾备、哪些不可替换」，研究报告 `docs/research/2026-12-19-ths-fuyao-source-triage.md` 是它的证据基，D1–D6 已于 2026-12-20 拍板。

这些结论此前只散落在 issue 与研究分支里：仓库里只有 ADR 0024/0025 讲 fuyao 的两个面，**没有任何档案解释「为何 18 张表不可替换」**。下一个人读代码只会看到「没有 fuyao 适配器」，会把结论误读成「还没做」；而官方文档里**确实有**端内专用端点的字段说明页（`capital-flow/*`、`high-frequency/*`、`chip-shape-*` 等），照着文档去接会在运行期吃 `2004`。同时 B 级灾备的接线形态（自动链末位 vs 显式开关）本身是一个需要记录理由的决定，且官方对限流**一个数值都没公布**。

本 ADR 只定「为什么这样分级、灾备怎么接」：代码、schema、生产动作由实施票（#311/#312/#313/#314）承载，本文不描述实现。

## Decision

### 1. 分级判据与结果

判据不是「哪个源更权威」，而是四项：**字段面逐列等价性、历史深度、口径差异、请求成本与未验证限流**。

- **A 替换候选**：同业务语义；字段面等价或严格更全；历史深度覆盖现役消费窗口；口径不冲突（或冲突已被显式接受）；已有字段级对拍证据。
- **B 灾备**：保持现主源，fuyao 只作**显式**降级或旁证；能提供可用子集但受深度/字段/口径硬边界；降级必须声明差异、不静默补缺。
- **C 不可替换**：不使用 fuyao 承载该数据面（四类理由见 §2）。
- 「已由 fuyao 承载」是既成事实的追溯确认，不再参与选型；「端内专用面」＝**不可用**（API Key 无权），既非替换也非灾备。

23 张现役表互斥主判定：**A 2 表**（`stock_daily_raw` 有条件、`stock_list`）、**已替换 1 表**（`zt_pool`）、**B 2 表**（`index_daily`、`market_indices`）、**C 18 表**。非表数据面：`get_fundamentals` 财务 sections 为 A、估值日序列为 C、交易日历为 C（深度）/B（近一年校验）、端内专用 13 端点不可用。逐表理由见研究报告 §2/§3，逐表一句与不可重建清单见 `docs/database-dictionary.md` §3.1/§3.2。

### 2. C 的四类理由（决策原因，不得被「文档里有端点」推翻）

1. **口径不同**——不能当同一事实。`stock_daily_qfq`：fuyao `adjust=forward` 是差额法，本仓库是 baostock `foreAdjustFactor` 乘数法（ADR 0021），且 REST 事件流不返回 `event_type`/`record_date`/`adjust_factor`、文档未写因子公式；`backward` 连量额一起改，不可用于任何对账。`market_boards`/`sw_board_valuation`/`sw_industry_class`/`sw_industry_meta`：申万分类体系与同花顺体系不可互换，`market_boards` 唯一键 `(trade_date, board_type, board_name)` 不含 source，复用 `industry_l1/l2` 会被 `ON CONFLICT DO UPDATE` 静默覆盖申万行、复用 `industry/concept` 会覆盖 ADR 0013 只读留档的东财行。`lhb_basic`/`lhb_stock_detail` 主源：交易所官方是原始披露（席位明细自算 buy/sell/net、total＝buy+sell、无一年限制），fuyao 是同花顺聚合口径 + 一年窗口。`zt_pool` 旧源历史行：官方池含 ST 是口径变化、不是数据错误，旧行不可用新源「修正」。
2. **深度不够**——fuyao 是「深度受限」的源：指数历史仅近 5 个自然年滚动下界（库内长史自 1990）、龙虎榜与热榜仅一年内、交易日历固定 `[今日-1年, 今日]`、A 股 K 线单请求 ≤10 年且公开只有 `1d`。任何「把历史换成 fuyao」的想法都会在深度上撞墙。
3. **字段面不够**——`market_snapshot` 缺总/流通市值、换手率、振幅、量比、名称（PE/PB 需另调 `valuations/snapshot` 且仅最新）；`market_indices` 缺 `volume_ratio`（量比）；`stock_daily_raw` 的 `preclose`/`amplitude`/`change_percent`/`change_amount`/`turnover_rate`/`tradestatus` 六列无源，且 dump 里停牌股无行（库内保留停牌行）。
4. **本地事实 / 无对应端点**——`strong_stocks`、`lhb_stock_statistic` 是本地派生；`qfq_backfill_commit`、`collection_log` 是本地系统记录；`conclusions` 是业务产物；`news_items` 是妙想不同产品（官方资讯域无 MCP、事件检索端内不可调）；`hot_pool` 是 fuyao 唯一源但过去时点不可回补；`lhb_yyb_capital`/`lhb_yyb_most` 无「当前累计资金榜」端点、无营业部枚举端点。

### 3. 端内专用 13 端点不可用

`capital-flow/*`、`high-frequency/*`、`chip-shape-*`、`turnover-prediction-snapshot`、`a-share-index/capital-flow/intraday`、`baseinfo/new-concepts`、`fund/etf-flow/*`、`futures/fundamentals/*`、`news/events/search` 等在官方文档里有字段说明页，但**API Key 不赋予端内专用能力的调用权限**，分钟 K / tick / Level-2 / 港美股行情 / 研报原文也不在公开范围。知识图谱与数据库字典必须把这条写死，以消除「文档里有这个端点所以能接」的误读。

### 4. A 类的门禁与 D 项拍板边界

- 任何 A 类换源**先有字段级对拍证据入库 `docs/research/`**，未对拍的 A 只是候选（V3 全量行数与 10 年起点、V4 清单集合差、V5 `index_id` ↔ sections 映射、V6 龙虎榜同日口径均未验证）。
- `stock_daily_raw`（D1）：**暂不换主源**，六列缺口与停牌无行未解；raw 应急重建不放进灾备开关，另立票（暂不建）。
- `stock_list`（D2）：换主源（#311，Blocked by #302）；`list_date`/`end_date` 不落列（另票）；旧链降为显式 fallback 并披露北交所覆盖差异。
- `get_fundamentals` 财务 sections（D3）：以同花顺为主（#312，Blocked by #302），**新 section 名共存**（透传 `{section: 原始记录}` 契约不能原地改形状，ADR 0005/0022 §5），旧承载保留作显式 fallback；**硬缺口：fuyao 无历史估值**（仅 `valuations/snapshot` 最新）→ 估值日序列仍留百度并披露「非同花顺承载」。
- 龙虎榜（D4）：以同花顺为主（#313，Blocked by #303 + #304），三条硬边界——① 一年窗口外历史仍走交易所官方；② `lhb_stock_detail` 席位明细继续由交易所官方承载（fuyao 无逐席金额，只有席位 ID/名称索引与机构聚合）；③ 口径变更（`buy/sell/net` 由交易所席位自算 → 同花顺聚合口径、`total_amount` 是否＝buy+sell 以 #303 为准、不成立置 NULL）**须先立新 ADR**，写明切换日、新旧混存披露，以及 `lhb_stock_statistic` 60 日历日窗口跨切换日的混合窗口披露；`range_days=3` 区间行不落 `lhb_basic`。
- 板块（D5）：不引入同花顺行业/概念板块，不新建 `board_type`，ADR 0013 的概念维度永久退役约束原样保留，等新证据。

### 5. B 级灾备只走显式开关（`--fallback fuyao`）

B 类**只允许显式降级，不进自动 fallback 链**。以下各行是能照着写实现的规格，不是伪代码；实施归 #314。

**5.1 参数形态与默认值**：CLI 形参 `--fallback fuyao`（值域只有 `fuyao`，与既有 `lhb --fallback ths` 同风格）。**默认关闭**——不传参数时行为与现役完全一致、零额外请求。不加 MCP 工具或参数（市场写入只经 CLI，ADR 0022）。实施时须同一次交付同步外部契约快照 `docs/contracts/qstock-external-contract.json`、黑盒测试、恢复验收抽样键与 CLI 帮助文本。

**5.2 作用面白名单（只有这三面，白名单外一律不降级）**：

| 作用面 | 允许降级的范围 | 硬边界 |
| --- | --- | --- |
| `index_daily` | 主源链（腾讯 → baostock）连接级失败、且目标日在**近 5 个自然年滚动窗口内** | 窗口下界须在代码里显式判定（按查询基准日向前滚动 5 年），不靠上游报错兜底；**窗口外不降级只报错**；各指数按 `thscode` 显式传；写行标 `source='fuyao'` |
| `market_indices` | 显式开关下的当日 9 大指数截面（当前链 腾讯 → 新浪 全败时） | 降级行 `volume_ratio` 置 NULL 并披露；`trade_date` 取本地交易日历；close 显式历史日期不按本面降级，须满足 ADR 0031 的行情日期证据且 fuyao 不提供该证据；本表无 source 列 |
| `stock_qfq_event` | 仅**事后旁证**：比对同期有无分红/送转事件以检测漏登记 | 不写事件行、不参与重锚、不进任何写路径，只输出比对结果 |

**不包含 `stock_daily_raw`**（六列缺口与停牌无行未解，D1 另票）；也不包含 `stock_daily_qfq`（口径不同）、`market_snapshot`、`market_boards` 与龙虎榜席位明细。龙虎榜的 fuyao 承载由 D4/#313 作为**主源切换**另行承载并先立口径变更 ADR，不属于本开关。

**5.3 为什么不进 `_with_fallback` 自动链**：官方文档**没有任何限流或额度数值**（V1 待验证，只公布 HTTP 429 + `code=4001` 与 `rate_limited`/`daily_limited` 语义）。把未知配额的源挂进自动链，等于在上游故障时**放大**请求量；一旦撞 `daily_limited` 会吃掉当天额度，连带共用同一把 `HITHINK_FINANCE_API_KEY` 的 `zt_pool`/`hot_pool` 采集失败。显式开关让降级保持为人的决定，也顺带满足「降级必须可归因、必须披露缺失字段」。

**将来升级为自动链末位的条件**（三条同时满足才评估，并另立 ADR）：① 拿到秒限额/日额度/并发数值或等效配额护栏，并按 AGENTS.md 数据源纪律把日期、样本范围与请求条件写进参数旁注释；② 该面的窗口判定与缺失字段披露已在实现里固化并被测试覆盖；③ 有独立额度隔离，或能证明与 `zt_pool`/`hot_pool` 共用额度不会互相吞噬。

**5.4 错误契约（与 ADR 0007 三态一致）**：

- 主源成功时不请求 fuyao（开关只在主源链全败后生效）；逐源明细仍照常列主源 `attempted_sources`。
- 主源全败 → 目标在窗口内 → 显式降级成功：响应成功并带降级披露（降级面、原因、缺失字段），台账记该次动作。
- 主源全败 → fuyao 连接级失败：聚合为 `upstream_unreachable` + `retry_advice`；收到响应但抓取失败：`fetch_failed`。
- fuyao 侧 `daily_limited`、重试用尽的 `rate_limited`、`2003`（含缺 `HITHINK_FINANCE_API_KEY`）沿用 ADR 0024/0025 的致命语义：不重试、不给出行、不伪造成功，detail 注明 fuyao 侧原因。
- **窗口外不降级只报错**：目标日或区间越过近 5 年滚动窗口时，不向 fuyao 发请求、不返回部分行，按主源失败的三态报错并在 detail 写明「窗口外不降级」。
- fuyao 正常响应但目标日无数据仍是 `no_data_for_date`（非失败），不得用 fuyao 的空结果覆盖主源的正常语义。

**5.5 降级行可归因**：有 `source` 列的表（`index_daily.source`）写 `fuyao`；没有 `source` 列的表（`market_indices`、`lhb_basic`/`lhb_stock_detail`）只能靠 `collection_log.detail` 归因——每次降级写一行台账，detail 写降级面、原因、窗口判定结果与缺失字段（detail 是动作摘要，不是原始响应）。`lhb_basic`/`lhb_stock_detail` 无 `source` 列是既定限制：不得从单条台账反推整表来源（字典 §2.2），D4 的口径变更 ADR 必须显式处理这一限制。

**5.6 缺失字段披露**：`market_indices` 降级行 `volume_ratio = NULL` 且响应与台账同时披露（否则 SEPA 的量比列会静默变缺）；`index_daily` 降级行上游不提供的列保持 NULL 不伪造；金额元→万元（ADR 0006）、成交量为股（ADR 0008）在映射层换算；`stock_qfq_event` 旁证不产生任何表行。

**5.7 `trade_date` 取本地交易日历**：fuyao 快照的 `data.timestamp` 是响应时刻（实测≈请求时刻，与 ADR 0025 同款结论），不能当行情日期；`market_indices` 当日降级行的 `trade_date` 由本地交易日历判定，ADR 0007 §3 的写库前日期校验在本面改写为「本地日历判定 + 显式披露」。ADR 0031 仅允许腾讯/新浪以行级行情日期支持 close 显式历史补采；fuyao 没有该证据，不因新决策加入历史降级。

**5.8 请求纪律**：fuyao 不占 baostock 租约与日预算（ADR 0019）；复用 ADR 0024 的**未验证缺省**——串行、最短间隔 0.5 秒、限流与网络各 `(1,2,4)` 秒最多 3 次重试、`daily_limited`/`2003`/其余 `1xxx`/`2xxx` 立即致命不重试；显式降级是一次人工动作，不叠加 `_with_fallback` 的自动重试预算。

**5.9 不自动跑**：开关不进 `close` 每日批默认行为、不进 launchd 样例、不进 skill 的自动补采路径（skill 的当日补采固定 CLI 调用不带该参数）；实施后仍只能由操作者显式加参数触发。

### 6. 已落库不可重建清单由备份恢复保护

「任何上游都重建不了」的清单（`collection_log`、`qfq_backfill_commit`、`conclusions`、`hot_pool`、`lhb_yyb_capital`/`lhb_yyb_most`、`market_snapshot`/`market_indices` 当前截面、`market_boards` current 行、`stock_list` 历史版本、`stock_daily_qfq` 的 `upstream_qfq`/`local_reanchor`、`stock_daily_raw` 冻结边界，以及 2026-12 之前重锚行无事件日账依据）写进 `docs/database-dictionary.md` §3.2 并链到 `docs/restore-acceptance-cli.md`（#221 `restore-backup`/`restore-verify`）。**不得为了换源而重抓或覆盖**这些数据。

### 7. 未验证项（V1–V10）措辞

V1 限流/日额度/并发数值｜V2 dump 更新时点｜V3 `daily-k` 全量行数与 10 年起点｜V4 清单集合差｜V5 `index_id` ↔ sections 映射｜V6 龙虎榜同日口径｜V7 指数 5 年窗口下界行为｜V8 复权因子公式｜V9 数据授权条款（官方仓库 MIT 仅代码许可）——**V9 措辞按 #310 D9 用户决策回写：API Key 由使用者自备，项目不承担数据再分发**（授权顾虑解除、不阻断落库；官方数据条款原文仍未见，V9 事实项不改）｜V10 文档错误码矛盾。文档与注释一律写「待验证 / 未验证」，不得写成已验证结论；单轮或单样本不外推。

## Considered Options

- **把 fuyao 放进 `_with_fallback` 链末位自动兜底**：最省事，但限流数值全缺时会在上游故障时放大请求量、可能吃掉当天 `daily_limited` 额度并连带 `zt_pool`/`hot_pool`，且降级不可控、披露难以保证。拒绝。
- **按「哪个源更权威」选源**：判据必须是字段面等价性、深度、口径与成本四项。拒绝。
- **把分级结论只留在 Spec #300 里、不建 ADR**：与仓库文档分工（「为什么」只在 ADR）冲突，且下一个人读代码会误读成「还没做」。拒绝。
- **把 `stock_daily_raw` 主源直接换成 fuyao dump**：六列缺口与停牌无行会制造静默正确性缺口，比慢更贵；D1 拍板暂不换，另立票。

## Consequences

- 分级结论固化在三处引用：`docs/knowledge-graph.md`（fuyao 能力边界与「加数据源」「改 fallback」入口段同步）、`docs/database-dictionary.md`（§3.1 分级依据 + §3.2 不可重建清单 + 逐表 fuyao 分级行）、本 ADR；端内专用 13 端点写成「不可用」。
- A 类实施票（#311/#312/#313）各自先补对拍证据；D1 的 raw 应急重建另立票且暂不建。
- B 类实施票 #314 按 §5 规格实现，并同一次交付同步外部契约快照、黑盒测试、恢复验收抽样键与 CLI 帮助文本。
- 显式开关牺牲一点自动化：主源挂了要人去敲一次参数；换来的是不放大请求量与可归因，升级自动链的条件已写死在 §5.3。
- 数据授权条款（V9）是所有 A 类实施的前置：代码许可不等于数据可落库/再分发，未确认前不得实施 A 类换源。**#310 D9 用户决策回写（2026-12-20，issue #331）：API Key 由使用者在本地自备、项目为个人使用、开源下使用者需自备 Key → 项目不承担数据再分发，授权顾虑解除，可按拍板继续落库**；官方数据条款原文仍未见（V9 事实项不改，只回写结论措辞）。
- 本 ADR 不改写 ADR 0024/0025 的既有结论，只引用；D5 不引入同花顺板块，ADR 0013 约束保留。
