# ADR 0020：申万板块官网发布行情、本地自算与 source 层级

2026-11-19，issue #199。本 ADR 补记并锁定 #75/#92/#105/#111/#118 已实施但分散在 issue、代码和手册中的设计，不改变板块主口径、采集链或消费行为。
2026-11-30 修订：#215 可行性评审确认自算只承担当日 current 缺失降级与当日交叉验证；历史只读 trend，缺失不转自算。#224 先验证派生核心，#215/#216 再迁移公共消费者；完成前现有任意日期自算能力只代表现状，不是继续支持历史降级的依据。
2026-12-09 修订：用户确认 #223 的申万直接数据交付以官网 current/trend 实际发布结果为准。已验证 Universe 的官网数据采集完成与逐交易日完整是两个判据；缺日写入 `coverage.missing_days` 并令 `calendar_complete=false`，但不阻止 `archive_complete` / 生产候选交付。历史缺口仍不得自算或插值，替代源与官方算法复现研究归 #228，不阻塞下游。
2026-12-10 修订：用户确认 `sw_amount_weighted` 与官网指数的对齐尚未证明，正式报告和四个 skill 在任何日期都不得消费自算。原“当日 current 缺失降级”决定暂停；自算工具仅保留研究/诊断，#228 是恢复正式消费的研究前置，恢复仍须另作明确 spec/ADR 决策。

2026-12-15 修订：自算固定读取 `stock_daily_qfq`；该表的初始化响应、每日 `raw_identity` 与前向事件重锚统一由 ADR 0021 定义。本 ADR 的官网-only 正式消费与研究门禁不变。

## Context

东财链路退役时，boards 行业维度选择了申万一级/二级官网发布指数作为主口径，同时保留更早实现的库内成分股自算作降级与交叉验证。此后出现了三类歧义：

- 把申万官网发布的指数行情与“申万成分字典 × 个股日线”的本地自算混称为 `swsresearch`；
- 把 current 中由官网指数最新价/昨收本地换算的涨跌幅，误认为按成分股聚合；
- 把工具响应/采集台账的 `source='swsresearch'` 与 `market_boards.source` 列混为一谈。

这些误解会改变复盘板块口径、历史序列拼接和就绪归因，不能仅依赖代码注释反复澄清。

## Decision

### 1. 官网发布行情与本地自算是两条独立数据链

**`market_boards` 承载上游发布板块指数行情及退役留档，不承载成分股本地聚合结果。**

- current：`sw-boards` / close → `SwSResearchAdapter.fetch_boards` → 申万 current → `map_sw_current_rows` → `upsert_board_rows`。`latest_price=l8`、`pre_close=l3`，本地计算 `change_percent=(l8-l3)/l3×100`、`change_amount=l8-l3` 和振幅。这里的 L 列输入是官网指数点位，不是成分股。
- trend：`backfill --source sw` → `fetch_sw_board_history` → 申万 trend → `map_sw_trend_rows` → `upsert_board_history`。`change_percent=markup`、`change_amount=hike` 为官网发布值；preclose 取上一行、振幅本地计算。
- 申万成分分类 xls 是 `sw_industry_class` 的参考事实来源，不等于 `market_boards` 的涨跌幅由成分股计算。

**`query_sw_board_daily` 是独立的查询时自算链，仅保留研究/诊断用途。**

- point-in-time 申万成分字典 × 库内个股日线，按成交额加权计算 `change_pct`，并输出涨跌家数、成交额和成分覆盖；#215 后价格读取固定为 qfq。
- 口径固定标为 `basis='sw_amount_weighted'`；结果不写入 `market_boards`。
- #75 建立该工具，#92 修正横截面 adj；#105/#111/#118 曾将其保留为降级与交叉验证，而非 current/trend 的写入函数。2026-11-30 曾收窄为仅当日降级与交叉验证；2026-12-10 因对齐证据不足，进一步暂停全部正式报告和 skill 消费。
- #224 已验证的当日派生核心及 #215 已迁移的公共内部入口保留为研究/诊断实现，不构成官网指数可替代性的证据。#216 正式编排不消费自算；#228 负责对齐研究，历史 trend 缺口始终只披露，不转自算。
- 公共自算工具继续保持当日边界；全历史对齐研究只能使用隔离的 `qstock_test*`/离线入口，不得为研究放宽公共 MCP 历史查询或写业务表。

官网发布指数收益与本地成分股成交额加权收益不是同一算法。现有对拍只做方向/量级参考，不做等价判定。任何研究或对拍必须保留实际 `basis`，不得把两条链拼成无口径标识的同一序列。

### 2. `swsresearch` 必须按来源层级解释

- **适配器/动作来源**：`SwSResearchAdapter.name='swsresearch'` 可出现在工具响应和采集台账，current 与 trend 都可能使用该标记。
- **表内行级来源**：current 经 `BOARD_FIELDS` 通用 upsert，字段集不含 source，因此 `market_boards.source=NULL`；trend 由 `upsert_board_history` 显式写 `source='swsresearch'`。
- **存量留档**：NULL 还可能包含旧东财实时行，`push2his` 可能存在于退役回补留档。必须结合 `board_type`、业务日期和台账归因，不能只用 source 判断全部官网数据或本地自算。

手册或对拍响应中的 `source='swsresearch'` 若指适配器/采集动作，不能据此推断表内 current 行也写了该值。

### 3. 消费与覆盖边界

- daily-review 以申万官网发布的 `industry_l1/industry_l2` 行为唯一正式板块口径。当日 current 缺失时板块节披露缺口，不填替代数值；历史日期只读 trend，缺失披露缺口。任何日期均不消费 `query_sw_board_daily`，不生成自算 5/10 日序列，也不拼接官网与自算结果。
- 官网 current/trend 结构性不提供的涨跌平家数、成分覆盖和停牌剔除不设报告栏目，不从自算补入，也不伪装成官网字段缺口。
- current 仅取当前实时/收盘截面，历史日期走 trend 回补；current 无行不能由 trend 的历史能力反向解释。
- `market_boards` 的物理业务键是 `(trade_date, board_type, board_name)`，不是 board_code；唯一键不含 source，同键不同来源不能并存为多套事实。
- #228 必须给出“可对齐 / 部分对齐 / 不可对齐”的明确结论。恢复任何正式自算消费需要该研究证据及新的 spec/ADR；若不可对齐或无研究价值，再经公共契约任务删除自算工具。

## Considered Options

- **官网 current/trend 唯一正式口径**：采用。官网提供发布指数和深至 1999 的历史；current/trend 缺失均披露，不用另一算法填补。
- **官网 current/trend 主源 + 当日自算降级**：2026-11-30 曾采用，2026-12-10 因对齐未证明而暂停。自算只保留研究/诊断，恢复正式消费须先完成 #228 并另作决策。
- **全部使用本地成分股自算**：未采用。它不能复现官网发布指数算法，且不能替代官网历史序列；如未来选择它，属于主口径变更而非文字澄清。
- **历史 trend 缺口转自算或用当前成分回看**：拒绝。两者会混入不同算法并引入成分前视、幸存者偏差及历史 Universe 证明负担；历史缺口应披露。
- **把 `swsresearch` 当作全链路单一来源标志**：拒绝。响应、台账和表内列的写入机制不同，强行等同会误报来源与口径。

## Consequences

- 数据库字典、CONTEXT、板块手册和消费侧 spec 必须区分 current、trend、自算及来源层级，并把自算标为研究/诊断而非正式降级。
- 字段级来源应如实标注：current 涨跌幅为 L，trend 的 markup/hike 为 U；自算结果只标 `sw_amount_weighted`，不标成官网发布值。
- 复盘 current/trend 缺口只披露，不消费自算；旧历史自算示例和报告保留原文供审计，但须标 `【已作废】`，不得继续作为可复现指引。
- 若未来修改 current 的 source 落库行为、统一表内来源、改变主口径或恢复自算消费，需要同步本 ADR、字典和迁移验收；历史行不会因文档澄清自动改写。
- #224 只验证当日派生核心，#215 已迁移公共内部入口；这些交付仅支撑研究/诊断。#216 的官网-only 复盘编排迁移仍单独验收，不提前表述为已交付。

## Evidence

- 决策：[逐能力面替代源定稿 #105](https://github.com/daanZao/q_stock_skills/issues/105)、[剔除东财迁移 spec #111](https://github.com/daanZao/q_stock_skills/issues/111)、[申万 boards 行业迁移 #118](https://github.com/daanZao/q_stock_skills/issues/118)。
- 2026-11-30 交付顺序与当日边界：[#223 直接数据](https://github.com/daanZao/q_stock_skills/issues/223)、[#224 派生验证](https://github.com/daanZao/q_stock_skills/issues/224)、[#215 内部消费者](https://github.com/daanZao/q_stock_skills/issues/215)、[#216 skills](https://github.com/daanZao/q_stock_skills/issues/216)。
- 2026-12-10 消费门禁：[#216 官网-only 正式编排](https://github.com/daanZao/q_stock_skills/issues/216)、[#228 自算对齐研究](https://github.com/daanZao/q_stock_skills/issues/228)。既有三方位对拍只把自算用于方向/量级参考，不构成与官网指数的等价证据。
- 自算：[query_sw_board_daily #75](https://github.com/daanZao/q_stock_skills/issues/75)、[横截面 adj 修正 #92](https://github.com/daanZao/q_stock_skills/issues/92)。
- 代码：`src/qstock_mcp/adapters/sw_adapter.py`、`_sw_board.py`，`src/qstock_mcp/tools_board.py`、`repository.py`、`tools_sw_board.py`。自算经 `repository.select_daily_qfq` 固定读取 `stock_daily_qfq`；价格来源与每日事件版本见 ADR 0021。
- 调研：`research/sw-boards-mapping` 分支的 `docs/research/2026-10-20-sw-boards-mapping.md`；操作手册 `docs/sw-boards-cli.md`。
