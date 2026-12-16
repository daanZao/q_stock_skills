# init 轻量初始化：建表 + 三部分数据

2026-12-15 修订：#233 已将轻量初始化固定到 `qstock-scheduler init`，MCP 不提供初始化或 DDL。全市场 qfq 历史初始化统一由 `qfq-backfill` 承接；本 ADR 只规定轻量初始化边界，qfq 来源与每日演进见 ADR 0021。
2026-12-16 时点说明（#238）：当前 MCP 为 13 工具，已无市场写工具；schema 初始化与迁移只经 CLI（轻量初始化固定 `qstock-scheduler init`，`sw-dict --file/--url` 与 `sw-meta` 写路径显式 `ensure_schema`），MCP 工具不隐式执行 `ensure_schema`。

`qstock-scheduler init` 做轻量初始化：幂等建表之外，抓取**股票清单**、**全市场快照**、**主要指数日线**（上证/深成/创业板/沪深300/上证50/中证500/科创50 的全历史日线）。三部分独立 fallback 重试、独立成败报告：单部分失败不拖垮其他，输出 `parts` 逐项报告行数与实际数据源，仅全部数据部分失败才整体 `error`（沿用盘面快照的 section 约定）。全市场 qfq 历史初始化只经独立的 `qstock-scheduler qfq-backfill` 显式执行，绝不默认执行；轻量初始化不接受历史回填参数或个股日线适配器。

关键的结构决策：

- **股票清单独立表 `stock_list`**（主键 `stock_code`）：它是股票清单与后续数据能力的标的来源，与快照表解耦；适配层新增专用 `fetch_stock_list` 协议。efinance 无专用清单接口，退化为全市场快照取代码/名称两列。
- **指数日线独立表 `index_daily`**：指数代码与个股代码冲突（`000001` 既是上证指数又是平安银行），无法复用个股日线表；指数无复权概念，表不带 `adj` 列，业务键 `(index_code, trade_date)`。适配层新增 `fetch_index_daily` 协议（不带复权参数）；efinance 无干净的指数历史接口，明确拒绝。

理由：轻量初始化让"装好即用"——一次调用后股票清单、当日盘面、指数背景均已落库；历史初始化等重操作由独立 CLI 显式执行，避免经 init 参数误触发长时间全量抓取。各部分按业务键 upsert，重复调用幂等（无报错、无重复行）。

## Consequences

- 三部分成败相互独立，调用方需读 `parts`/`failed_parts` 判断哪些部分需要重试；重试方式就是再调一次（幂等）。
- 全市场 qfq 初始化以 `stock_list` 中的沪深 A 股为默认 Universe，由 `qfq-backfill` 从 baostock 获取完整 `adjustflag=2` 响应，并保存断点与提交证据；轻量 `init` 不写入个股 raw/qfq，MCP 不提供初始化或 DDL 入口。
- 指数与个股日线分表存储，查询方需按主体类型选表，不能用一张表查全部。
