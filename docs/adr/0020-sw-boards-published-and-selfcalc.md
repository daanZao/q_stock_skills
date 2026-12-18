# ADR 0020：申万官网发布行情、本地自算与来源层级

Status: Accepted
Baseline: 0.1.0rc1

## Context

申万官网发布的板块指数行情与“申万成分字典 × 个股日线”的本地自算属于不同算法。适配器名称、采集台账 source 和 `market_boards.source` 列也处于不同来源层级。混淆这些概念会改变正式报告口径、历史序列和就绪归因。

## Decision

### 1. 两条独立数据链

- `market_boards` 承载申万官网发布的板块指数行情及历史留档，不承载成分股本地聚合结果。
- current 使用官网指数最新价和昨收，本地换算涨跌幅、涨跌额和振幅；这些本地计算的输入是指数点位，不是成分股。
- trend 使用官网发布的历史行情；官网提供的涨跌幅和涨跌额保持上游口径，preclose 和振幅按既定规则补齐。
- 申万成分分类文件是 `sw_industry_class` 的参考事实来源，不表示官网指数行情由本地成分股聚合。
- `query_sw_board_daily` 是独立查询时自算链：point-in-time 申万成分字典 × 库内固定 qfq，按成交额加权计算 change_pct，并输出涨跌家数、成交额和成分覆盖。
- 自算口径固定标为 `basis="sw_amount_weighted"`，结果不写入 `market_boards`，只用于研究和诊断。
- 公共自算工具保持当日边界；全历史研究只能使用隔离测试库或离线入口，不能因此开放公共历史查询或业务写入。

### 2. 来源层级

- `SwSResearchAdapter.name="swsresearch"` 可以出现在工具响应和采集台账，表示适配器或采集动作。
- current 经通用 upsert 写入时，`market_boards.source` 为 NULL；trend 由历史写入口显式写 `source="swsresearch"`。
- NULL 和 `push2his` 还可能来自历史留档。归因必须结合 board_type、业务日期和台账，不能只用 source 推断官网、自算或退役来源。
- current 的本地计算字段标为 L，trend 的官网发布字段标为 U；自算结果只标 `sw_amount_weighted`。

### 3. 正式消费与覆盖

- 正式报告只使用申万官网 industry_l1/industry_l2 行情。当日只读 current，历史只读 trend。
- current/trend 缺失时披露缺口，不消费自算、不插值、不拼接两条算法序列。
- 官网未提供的涨跌平家数、成分覆盖和停牌剔除不设置正式报告栏目，也不从自算补入。
- current 无行不能由 trend 的历史能力反向解释。
- `market_boards` 业务键为 `(trade_date, board_type, board_name)`，唯一键不含 source；同键不同来源不能并存为多套事实。
- 恢复任何正式自算消费必须先取得对齐研究结论，再作新的明确决策。

## Considered Options

- **官网 current/trend 唯一正式口径**：采用，缺失如实披露。
- **当日 current 缺失时以自算降级**：拒绝，两个算法的等价性尚未证明。
- **全部使用本地成分股自算**：拒绝，它不能复现官网指数算法和历史序列。
- **历史缺口转自算或以当前成分回看**：拒绝，会引入算法混用、成分前视和幸存者偏差。
- **把 swsresearch 当作全链路单一来源标志**：拒绝，响应、台账和表内列的写入层级不同。

## Consequences

- 数据库字典、手册和消费方必须分别描述 current、trend、自算和来源层级。
- 对拍中的自算只作方向和量级参考，不构成官网等价证据。
- 历史自算示例和报告只作审计，不能作为现役正式消费指引。
- 改变 current 的 source 落库行为、统一表内来源、替换主口径或恢复自算消费，都需要同步迁移和验收。
