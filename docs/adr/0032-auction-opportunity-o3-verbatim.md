# ADR 0032：集合竞价个股机会按 O3 逐字落库（改判 ADR 0028 决策 1 的 O4 举例）

Status: Accepted
Baseline: 0.1.0rc1

## Context

ADR [0028](0028-fuyao-increment-data-faces.md) 决策 1 把竞价机会
（`auction-stock-opportunities`）与短线风向标 `tags[]` 一起归为「主观/解读面（O4），
不抓不落库」；Spec #309 §1 也把它列为 O4 举例。

2026-12-21 探针（`docs/research/2026-12-21-fuyao-interval-opportunity-probe.md`，
**单轮样本，不外推**）给出的一手证据：

- `GET /api/a-share/special-data/auction-stock-opportunities?date=YYYY-MM-DD&page=1&size=20`
  → `code=0`；`data = {item, mode, pagination, timestamp, trade_date}`；
  `mode` ∈ {`history`, `real_time`}；`pagination = {page, size, total, has_next}`；
  当日 `total=840`、`size` 上限 20 → **约 42 请求/轮**。
- `item[]` 15 字段：`thscode`/`ticker`/`name`/`warn_type`/`warn_name`/`warn_timestamp`/
  `bid_price`/`bid_change_ratio`/`bid_amount`/`previous_amount`/`bid_volume`/
  `previous_volume`/`explain`/`grade`/`related_block`。
- `warn_type` 是**枚举码**（数字串，样本 4 个：`68713` 竞价抢筹 / `68714` 竞价砸盘 /
  `68715` 大幅高开 / `68716` 大幅低开），`warn_name` 是它的中文；旁边有**客观数值**
  支撑（竞价价格、竞价涨跌幅、竞价额/量、前日额/量）；`grade` ∈ {`"0"`,`"2"`,`"4"`}；
  `explain` 是**数字串**（阈值形态如 `"-0.099"`，**不是解读文本**）；`related_block`
  样本 20 行全 null。
- 单位 20/20 精确：`bid_price × bid_volume == bid_amount` → 量=股、额=元；
  `bid_change_ratio` 是比率（`-0.00303` = −0.303%）。

结论：这是「第三方客观分类」（O3），不是「第三方解读」（O4）——O4 判定被一手证据推翻。

## Decision

1. **改判为 O3**：上游归类码 + 中文标签有枚举文档且旁边有客观数值支撑 → **逐字落库、
   不二次分类、不翻译标签**——`warn_type`/`warn_name`/`grade`/`explain`/`related_block`
   原样进列，本地不派生新标签、不改写语义。
2. **术语按上游叙述**：中文名用**「集合竞价个股机会」**；**不得**叫「竞价机会」「异动股」
   「异动列表」；与 `abnormal_monitor`（**严重异动 / 重点监控**，监管口径 O1/O3 混合）是
   两回事，**禁止互称**（`CONTEXT.md` 词条）。
3. **独立表 `auction_opportunity`**（不改 `abnormal_monitor`、不与之混表）：业务键
   `(trade_date, thscode, warn_type, warn_timestamp)`，UNIQUE 约束；`trade_date` 取**信封**
   `trade_date` 的 `YYYY-MM-DD` 去连字符（缺失/非法、与请求日不符 → 整批拒绝，不伪造）；
   `warn_timestamp` 落**毫秒原值**。**2026-12-22 决策 B（#374）**：历史数据实测 `thscode=null`
   （`2026-01-05` 2/20 行）→ 由 6 位 `ticker` 经 `market_of` 推导后缀落库并披露
   `derived_thscode=N`，推不出仍整批拒绝。同键重跑 upsert 覆盖上游最新值、**不删旧行**；真实数据
   出现同键多行 → 整批幂等覆盖（last-wins）并计数披露（台账 `duplicates=N`），不静默丢行。
4. **采集**：进 `close` 每日批（`auction_opportunity` 段）+ 独立固定入口
   `qstock-scheduler auction-opportunity`；时点门沿用同族：非交易日 / 交易日 09:25 前 →
   `planned_absent`（零请求、占位台账）。**2026-12-22 用户决策改判（issue #360）**：本
   决策原写「不做历史回补（一年 242 日 × 42 页 ≈ 1 万请求，不可行，另立票）」；实测上游
   按 `date` 返回历史日（`mode=history`、历史日 958–1136 条 > 当日 840 → ≈48–57 页/日），
   故新增 `--date` / `--start --end` 回补入口：日期轴用**本地交易日历**、历史日不走 09:25
   门、已成功日跳过（`--force` 重跑）、`daily_limited`/配置错误立即停轮、连续 3 日失败
   熔断；请求规模（一年 ≈1.1–1.3 万）仍属**未验证**额度假设，串行 0.5 秒不变。
5. **成本拍板（用户 2026-12-21）**：**接受约 42 请求/日**（单日 840 条 ÷ size 上限 20），
   不做 `partial_run` 截断、不改独立子命令。该决策是在**日额度/秒限额未公布**（ADR 0024
   未验证缺省）的前提下作出的：实现保持**串行、单线程、相邻请求最短间隔 0.5 秒、网络/限流
   两份 `(1,2,4)` 重试预算、任一页失败即停整轮、`daily_limited` 立即停轮不重试**，并
   **不得把「42 请求/日可行」写成已验证结论**；台账 `detail` 与 CLI 输出披露每轮请求数。
6. **读面**：只把 `auction_opportunity` 加进 `query_board_data` 表白名单（日期列
   `trade_date`、代码列 `thscode`，值带交易所后缀）；**不新增 MCP 工具**（工具数仍 14，
   ADR 0022 不变）。

## Consequences

- ADR 0028 决策 1 的 O4 举例删去竞价机会一条（改判标注指向本 ADR），其余不动；
  **「O4 不落库」规则本身不变、不给 O4 留档开任何例外**：上游生成的解读文本
  （公告 `notice/detail`、`anomaly-analysis-*` 等）仍然不抓不落。
- 落库边界新增一张表（`sql/033_auction_opportunity.sql`）、一个新 CLI 子命令（外部契约
  34→35）、RC1 数据库锚点 32→33。
- 备选被拒：继续当 O4 不抓（被证据推翻）；落 `abnormal_monitor` 或翻译 `warn_name`
  （术语与监管口径混淆、丢原始归类）；只落结论面不落原始数值（无法复算，返工要重跑
  42 请求）。
