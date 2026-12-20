# ADR 0027：`lhb_basic` 主源切换为同花顺官方 fuyao REST 与龙虎榜口径变更

Status: Accepted
Baseline: 0.1.0rc1

## Context

Spec [#300](https://github.com/daanZao/q_stock_skills/issues/300) 的 D4 拍板：龙虎榜数据以同花顺官方源为主。ADR 0026 §4 已写死三条硬边界——① 一年窗口外的历史仍走交易所官方；② `lhb_stock_detail` 席位明细继续由交易所官方承载（fuyao 无逐席金额）；③ **口径变更须先立新 ADR**，写明切换日、新旧混存披露，以及 `lhb_stock_statistic` 60 日历日窗口跨切换日的混合窗口披露。本 ADR 就是这份口径变更档案，实施票是 [#313](https://github.com/daanZao/q_stock_skills/issues/313)。

一手证据是同日对拍报告 `docs/research/2026-12-20-fuyao-lhb-parity-303.md`（#303：3 个交易日 × `dragon-tiger-list`（`board_type=all`）逐股对拍 + 2 只个股 1 次 `dragon-tiger-stock-institution`，共 5 次请求、串行间隔 ≥1.5 秒、零失败、全程只读）。它的结论是**分裂的**，本 ADR 的两半正是照它分界：

- 「把 basic 的后备源（同花顺网页抓取）换成 fuyao 官方 REST」**成立**：结构化、有 `request_id`、深市大额精度优于网页源（网页在亿级只显示「X.XX 亿」，±50 万元）；
- 「fuyao 可作为交易所官方的等价替代」**不成立**：`date` 仅一年内、深市/北交所金额与官方不等（fuyao ≥ 官方，最大 +8,503 万元 / +1,415 万元）、无上榜原因、无 `total_amount`、无逐席金额、无换手率/收盘价、多出科创板与 `range_days=10`。

D4 选择的是「换主源」而**不是**「删掉交易所官方」：官方适配器职责收窄为①窗口外历史②席位明细承载③可选校验（`lhb --check` 的新浪对拍与统计校验位仍以交易所官方口径为准）。

同时 ADR 0026 §5.5 留下一条必须在本文处理的既定限制：**`lhb_basic`/`lhb_stock_detail` 没有 `source` 列**，降级/换源行只能靠 `collection_log.detail` 归因，不得从单条台账反推整表来源。龙虎榜不属于 `--fallback fuyao` 灾备开关（ADR 0026 §5.2 白名单外），本 ADR 是**主源切换**，与那个开关无关。

## Decision

### 1. 主源切换与一年窗口（谁在哪一天发请求）

`lhb_basic` 的主源 = 同花顺官方 `GET https://fuyao.aicubes.cn/api/a-share/special-data/dragon-tiger-list?board_type=all&date=yyyy-MM-dd`（单次返回全量、不分页）。窗口判定写在代码里（`fuyao_adapter.lhb_window_start` / `lhb_date_in_window`）：**按查询基准日向前滚动 1 个自然年**（`[基准日-1年, 基准日]` 两端含，闰日 2/29 取前一年 2/28），**越界不发请求**。

- **分流判据（两道闸门，`fuyao_adapter.lhb_fuyao_carried`）**：`trade_date >= LHB_FUYAO_SWITCH_DATE`
  且在一年窗口内 → `lhb_basic` 取 fuyao、`lhb_stock_detail` 与营业部两榜取交易所官方。
  切换日之前（哪怕仍在一年窗口内）与窗口外**一律整日交回交易所官方**（不请求 fuyao）——
  这是「存量不回填、不覆盖」的**代码护栏**：`lhb_basic` 无 `source` 列，fuyao 行会以
  `ON CONFLICT DO UPDATE` 覆盖同日官方存量行，所以切换日必须是分流判据而不是纯披露数字。
  不降级、不伪造：没有什么「主源失败就静默换源」的路径。
- 窗口内 fuyao 失败（限流退避用尽、`daily_limited`、`2003`、`1xxx`/`2xxx`、网络/`5xxx` 退避用尽）→ **当日失败**，不落任何 basic 行、不静默换回交易所官方。`lhb --fallback ths` 仍是历史回溯的**显式人工开关**，不是自动降级。
- **上榜原因承载方（交易所官方披露）整轮失败 → 当日同样失败、不出行**（§4）：`lhb_reason`
  只能来自同日交易所官方披露，拿不到就报错；不得把 fuyao 行写成空原因——`tools_board`
  走 `upsert_lhb_day`（业务键 upsert，非整日替换），后续成功重跑会把带真原因的行**追加**
  进来，空原因行留下来并把 `lhb_stock_statistic.appear` 虚增。
- `1xxx`/`2xxx`（含一年越界的 `code=1003`）**不重试、不吞**：`_request` 一律抛 `FetchError`；窗口判定在发请求之前先做，所以生产上窗口外根本不会发出请求（越界是第二道防线）。
- 组合适配器 `FuyaoLhbAdapter`（`src/qstock_cli/adapters/lhb_fuyao_adapter.py`）是 `default_lhb_adapters()` / `default_lhb_history_adapters()` 的唯一链成员；历史链把 `exchange`（保留 `szse_primary=ths` 的窗口外深市同花顺网页主采，ADR 0016）与 `detail_exchange`（窗口内席位明细的**纯交易所官方**承载方）分开配置，窗口内不为席位明细产生同花顺网页请求。

### 2. 口径变更本体与切换日

| 项 | 变更前（交易所官方原始披露） | 变更后（同花顺官方聚合口径） |
| --- | --- | --- |
| `buy_amount` / `sell_amount` | 席位明细自算：买前五合计 / 卖前五合计 | 上游 `buy_value` / `sell_value`（同花顺聚合，深市/北交所与官方系统不等） |
| `net_buy_amount` | 买 − 卖（自算） | 上游 `net_value` 原值（不由 buy−sell 反推） |
| `total_amount` | `buy + sell` | **NULL**（见 §5） |
| `lhb_reason` | 交易所披露原文（带序号/阈值文本） | 引用同日交易所官方披露的上榜原因（见 §4） |
| `turnover_rate` | 「换手率达到X%」文本提取（少数行有值） | **NULL**（fuyao 无换手率字段） |
| `close_price` / `change_percent` | NULL | NULL（`change` 是小数涨跌幅，×100 换算未拍板，本票不落） |

**切换日 = 上线日**，代码常量 **唯一定义在 `fuyao_adapter.LHB_FUYAO_SWITCH_DATE = "20261221"`**（`lhb_fuyao_adapter` 原样再导出；上线后首个交易日；若实际上线日晚于此日，须同步该常量与本 ADR）。它**不只是披露数字**：`lhb_fuyao_carried(trade_date, 基准日)` 把关，`trade_date < 切换日` 的日期（即使在一年窗口内）一律走交易所官方，存量行因此不会被 fuyao 口径的 upsert 覆盖（§1）。

**存量治理：不回填、不覆盖、不重采**（Q2/Q5）。库内既有 3,745 行 / 52 交易日是交易所官方口径的**真实历史**，不得为了「统一口径」重抓窗口内的旧行——那会把官方行洗成同花顺行，并让 `lhb_stock_statistic` 的 60 日历日窗口跨口径混算得更厉害。因此 `lhb_basic` 从切换日起是**新旧混存**：切换日前的行是交易所官方口径，之后的行是同花顺聚合口径，**同表两种口径共存是既定事实，不是错误**。窗口内 fuyao 承载的日期也**不算「交易所官方日」**（`tools_lhb._is_official_lhb_day` 显式排除 `source` 含 `fuyao` 的台账行），避免被官方路径当官方日重采覆盖。

**混存披露三处**（对齐仓库对 mixed 窗口的一贯处理：不静默）：
1. `collection_log.detail`：`lhb_basic_source=fuyao; lhb_detail_source=exchange; lhb_switch=<切换日>`；
2. 响应 `note`（人与机器可读的 `lhb_disclosure`）：主源与口径变更、`total_amount` 置 NULL、只落当日榜、存量不回填；
3. 文档：`docs/lhb-source-cli.md`「数据口径」与 `docs/knowledge-graph.md` 的 lhb 段。

### 3. `range_days` 过滤：只接受 `1`，3 与 10 都不落库

`range_days` 是区间行的识别标记，实测取值 **`1`（当日榜）/ `3`（3 日榜）/ `10`（10 日严重异常波动榜，官方文档未列）**。本 ADR 拍板（Q3）：**只接受 `range_days == 1` 落 `lhb_basic`；`3` 与 `10` 都不落库**（`range_days` 缺失同样不落）。理由：库内业务键 `(trade_date, stock_code, lhb_reason)` 的语义是「当日因某原因上榜」，3 日/10 日区间是「区间累计」的另一种事实，混写会让「当日有几个原因」这类计数出错；要落就另立票加列区分。

代价必须写明并披露：**官方「区间类」上榜原因的席位明细也落不了库**——`lhb_stock_detail` 经 FK 挂 `lhb_basic` 的业务键，没有父记录就没有明细。组合适配器把这类明细行丢弃并计数披露（`range_reason_rows` / `detail_rows_unparented` 进台账 detail），不静默。区间类原因的文本识别沿用既有启发式（含「连续三个交易日」/「连续3个交易日」/「异常期间」/「累计」，先例见 `lhb_ths_adapter` 的 `day_amount` 判定与 `tools_lhb._compare_one`）；#303 的 3 天样本区间股一一对应（15/15、14/14、33/33），**未覆盖全新文案 → 待验证**。

### 4. `lhb_reason`、业务键与多原因拆行

fuyao **没有上榜原因字段**：`limit_reason` 是「涨跌停原因 / 题材标签」（用 `+` 连接，仅 70/235 有值，与库内 `lhb_reason` 逐股完全相同 0/155），**不得用它填 `lhb_reason`**。

本 ADR 拍板：
- 业务键 `(trade_date, stock_code, lhb_reason)` **保持不变**，「同股当日多原因 → 多行」语义保持。窗口内该键的取值来源改为**同日交易所官方披露的上榜原因**（同一轮席位明细请求顺带返回的一等事实），不是 fuyao 的 `limit_reason`，也不是新造成的值。每行金额是同一条 fuyao 聚合金额（与存量官方多原因行「金额完全相同、按原因拆行」的结构一致）。
- **没有官方上榜原因的父行**（fuyao 独有的科创板 `688xxx`、可转债 `113712`、以及官方当轮未披露的股）→ `lhb_reason` 为**空串**（列默认值，不伪造原因文本）。**注意前提**：这一条只在「同日交易所官方披露**跑成功**」时成立——官方披露承载方整轮失败时不能把所有 fuyao 行都当「无官方原因」写空串，而是当日整日不出行、报错（`FetchError`，见 §1）。
- `limit_reason` 本身**不落库**（库里没有对应列），也不做文本映射。

### 5. `total_amount` 置 NULL 的理由

库内 `total_amount` 的口径是「买前五合计 + 卖前五合计」（存量 233 行里 232 行满足 `= buy + sell`）。fuyao 侧唯一相似的字段 `amount` 文档写「成交金额（全日成交额）」，**语义不同**（与龙虎榜席位合计不是同一件事），而且**实测三个交易日 235 条 `stock_items` 里 `amount` 键一次都没返回**（缺失，不是 null）。

→ `total_amount` 在 fuyao 承载下**置 NULL**：不得写 `buy + sell`（那会把「榜单合计」冒充「成交额」），也不得把缺失的 `amount` 当 0。同理 `buy/sell/net` 直接取上游字段原值，不从别的列反推。

### 6. 席位明细仍由交易所官方承载（`dragon-tiger-stock-institution` 不能冒充）

`GET dragon-tiger-stock-institution` 的 `item[]` 11 字段里，`buy_departments[]`/`sell_departments[]` 每元素**只有 `{name, department_id}`**——**没有逐席金额**；金额只有机构聚合（`org_buy_value`/`org_sell_value`/`org_net_value`，元）。而且 `department_id` 不是交易所 `seat_code`（值域混杂 `THS59`/`T000…`/`Q001…`/`a3f4c2ec68cc685c`），两边无法互认；`org_buy_num` 与金额不自洽（实测 `org_buy_num=0` 而 `org_buy_value` 非零），不能当「机构家数」。

→ **`lhb_stock_detail` 的逐席 `amount`/`buy_amount`/`sell_amount`/`net_buy_amount` 仍只能由交易所官方承载**；fuyao 席位面只能做「席位名单回归校对」与「机构买卖聚合旁证」。本票**不为该端点接线、不落任何行**（记录在案：想用 `org_*`/`net_rate`/`hot_rank`/`concept_list` 是「新增事实面」决策，需另立票配 schema 变更与消费方）。

两处配套规则（否则每日假报缺口）：
- **明细期望父行以「有官方上榜原因的父行」为准**：空 `lhb_reason` 的父行（fuyao 独有的科创板/可转债等）交易所官方本就没有它们的席位明细，不计 `detail_missing`（`tools_board._lhb_detail_key_sets`）。
- 官方当轮未覆盖的 fuyao 独有股（`official_uncovered`）与因无父记录丢弃的明细行（`detail_rows_unparented`）**逐日计数披露**。

### 7. 集合差：科创板 `688xxx` 与可转债从「无」变「有」

库内单日行 **100%** 被 fuyao `range_days=1` 覆盖（3 天零缺漏），fuyao 多出的**全部**是科创板 `688xxx`（3 天共 12 只次）与 1 只可转债 `113712`——库内 `lhb_basic` 整表 3,745 行**零条 `688xxx`**（交易所官方路径从未落科创板行）。

→ 这是**必须披露的集合差**，既**不得伪造**（不能滤掉），也**不得硬删**：fuyao 主源下科创板龙虎榜将从「无」变「有」，属覆盖口径变化，**不得写成「修正历史」**、也不回填成历史。

### 8. `lhb_stock_statistic` 的混合窗口（不得顺手改统计公式）

`lhb_stock_statistic` 是库内派生：以 `lhb_basic` 的**近 60 日历日窗口**（含当日）按股聚合（`appear = 行数`、`buy/sell/net = 窗口合计`，`buy/sell_seat_count` 恒 NULL）。窗口跨切换日时（`trade_date ∈ [切换日, 切换日+60 天]`）快照必然是「前段交易所官方口径 + 后段同花顺聚合口径」的**混合口径窗口**。

→ 本票**不改统计公式**（那是另一票的规则设计），只在响应（`lhb_disclosure.statistic_window` + `note`）与台账 detail（`statistic_window=mixed(<起>~<止>,switch=<切换日>)`）**明确披露混合窗口**。另需知：同股多原因拆行下 `appear = 行数` 与 `SUM` 仍按行累计（与存量官方多原因行同构），切换后同一只股的单日行数由官方原因条数决定。

### 9. 金额单位与容差口径

fuyao 金额是**元** → `÷10000` → **万元**（ADR 0006）在映射层完成。任何跨源金额对拍**不能用严格相等**：库内金额列是 `real`（float32），亿级值半 ulp 就 ≈156 元（0.0156 万元），#303 实测「同源」的上交所官方行 228 个字段里严格相等只有 20 个。→ 容差表述固定为 **`0.01 万元 + float32 半 ulp`**（直接比元亦可），不是先宽后收的兜底。本票的对拍只在研究/校验面（`lhb --check` 仍交易所官方 vs 新浪），**不落库、不改数据**。

### 10. 无 `source` 列 → 归因只能靠台账 detail（ADR 0026 §5.5 的显式处理）

`lhb_basic`/`lhb_stock_detail` 无 `source` 列，且本票**不改 schema、不加列、不加表**（恢复验收 23 表不变）。因此：

- 组合适配器在 `data` 里显式声明当日实际承载源（`lhb_source`/`lhb_basic_source`/`lhb_detail_source`），`tools_board` 照它写台账 `source`：窗口内 = **`fuyao+exchange`**（basic 同花顺、席位明细交易所官方），窗口外 = **`exchange`**（历史链沿用 `ths+exchange` 组合口径）。
- 台账 `detail` 追加 `lhb_basic_source=` / `lhb_detail_source=` / `lhb_switch=` / `range_days_dropped=` / `fuyao_only_rows=` / `range_reason_rows=` / `detail_rows_unparented=` / `statistic_window=` 片段（detail 是动作摘要，不是原始响应）。
- **不得从单条台账反推整表来源**：`lhb_basic` 是同表混存的，某日来源只能看该日的台账行；整表的「哪段是官方、哪段是同花顺」只能按切换日与台账逐日归因（`docs/database-dictionary.md` §2.2 的既定限制原样保留）。

### 11. 请求纪律与失败分派（沿用未验证缺省）

fuyao 不占 baostock 租约与日预算（ADR 0019）。请求纪律沿用 ADR 0024 的**未验证缺省**：串行、单线程、最短间隔 0.5 秒、限流（`4001` `rate_limited` 与缺失/未知 message）与网络错误/`5xxx` 各一份 `(1,2,4)` 秒最多 3 次重试预算、`daily_limited`/`2003`/其余 `1xxx`/`2xxx` 立即致命不重试。龙虎榜每日 **1 次请求**（无分页、无逐股请求）。**工具层不叠同源重试**：`FuyaoLhbAdapter.carries_fuyao_lhb(trade_date)` 为真时 `tools_board` / `tools_lhb` 传 `max_retries=0`（同 zt_pool 先例）——fuyao 在 `_request` 内已有 3 次限流 + 3 次网络退避预算，外层再叠 `max_retries=2` 会把单日最坏请求数放大到 12 次；切换日之前 / 窗口外由交易所官方承载的日期不走 fuyao，仍保留链级既有重试语义（按实际链成员判定，不一刀切）。

**待验证（不得写成已验证结论）**：秒限额/日额度/并发上限（V1）、深市/北交所金额差异机制（V-a，推断为深交所席位表双向列 vs 现适配器单向取值）、`amount` 全量缺失（V-b）、10 日榜语义（V-e）、区间原因文案启发式的完备性。ADR 0026 §7 的 V1–V10 措辞原样有效。

### 12. 一年窗口的可重取性（Q2 的答案）

可重取口径改为：**切换日起且近一年内可重取（fuyao 为主源）；切换日之前的存量日期与更早日期只能靠备份恢复或走交易所官方补缺**。这是硬边界，不是实现缺陷：切换日之前或在窗口外的日期在组合适配器里直接改走交易所官方，`lhb --start/--end` 的历史回溯因此对同一条命令给出**分段口径**（切换日起且窗口内同花顺、其余交易所官方/同花顺网页主采），台账 `source` 逐日可辨。

## Considered Options

- **保留交易所官方为主源、fuyao 只作后备**（#300 评论里最初的建议）：改动小，但 D4 已拍板换主源；且「后备」会在自动链里放大请求量（ADR 0026 §5.3 的同一理由）。拒绝。
- **用 fuyao 席位端点承载 `lhb_stock_detail`**：`buy_departments[]` 没有逐席金额、`department_id` 不是 `seat_code`、`org_buy_num` 与金额不自洽——用它填明细就是伪造。拒绝。
- **把 `total_amount` 写成 `buy + sell` 或 `amount`**：`amount` 语义是成交额且实测 235/235 未返回；`buy + sell` 是「榜单合计」冒充「成交额」。拒绝，置 NULL。
- **用 `limit_reason` 填 `lhb_reason`**：文本语义是涨跌停题材、覆盖率仅 70/235、与库内上榜原因 0/155 相同。拒绝；改用同日交易所官方披露原因。
- **为了让口径「统一」而重采窗口内旧行**：会把官方口径的真实历史洗成同花顺口径，并制造跨口径统计混算。拒绝（不回填不覆盖）。
- **顺手改 `lhb_stock_statistic` 公式只在切换日一侧算**：是另一票的规则设计；本票只披露混合窗口。拒绝。
- **把 `range_days=3/10` 也落 `lhb_basic` 并用 `lhb_reason` 或新列区分**：本票不加列（schema 变更另立票），键语义会坏。拒绝。

## Consequences

- `lhb_basic` 从切换日起**新旧混存**：切换日前是交易所官方口径、之后是同花顺聚合口径；同表无 `source` 列，逐日归因看 `collection_log.detail`，整表不可反推。
- 窗口内每日不再落 `range_days=3/10` 区间行与官方区间类上榜原因的席位明细 → **每日 basic 行数与席位明细行数相对存量形态都会变少**（基本由「原因条数」与「官方单日原因组」决定），台账以 `range_days_dropped`/`range_reason_rows`/`detail_rows_unparented` 披露。
- 科创板 `688xxx` 与可转债开始出现在 `lhb_basic`（fuyao 独有，交易所官方路径从未落），覆盖口径变化必须披露，不得当「修正历史」。
- 跨源金额**不可互比**：深市/北交所 fuyao ≥ 官方（最大 +8,503 万元 / +1,415 万元），沪市近同源（差在 float32）；对拍容差固定 `0.01 万元 + float32 半 ulp`。
- `lhb_stock_statistic` 在切换日后 60 日历日内是**混合口径快照**，响应与台账明确披露；统计公式未改。
- 交易所官方适配器**不能删**（窗口外历史 + 席位明细 + `lhb --check` 对拍）；`lhb --fallback ths`、yyb 两表（ADR 0023）、`news_items`、schema（23 表）与 CLI 参数面**均未变**（外部契约快照零漂移）。
- 本票**零真实上游请求**：测试一律 fake 注入 + 手写 fixture（`tests/fixtures/fuyao/dragon_tiger_list.json` 与 `dragon_tiger_stock_institution.json`，手写自官方文档形状 + #303 实测字段面，不含真实响应与凭据）；限流/额度参数保持「待验证」措辞。
- 同步文档：`docs/lhb-source-cli.md`（数据口径/链序/披露）、`docs/knowledge-graph.md`（lhb 段、fuyao 能力边界段、「改 fallback」入口段）、`docs/adr/0026` 的 §5.5 那条限制由本文承接。
