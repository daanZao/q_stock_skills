# init 轻量初始化：建表 + 三部分数据

2026-12-14 修订：#230 决策删除 `init_database(backfill_history=)` 及旧 raw+B/hfq/state 回溯；用户在 #233 验收中明确要求立即封闭 MCP 侧 raw 路径，并确认 CLI 承担全部 DDL 与市场数据写入；MCP 的 `init_database` 已退出，轻量初始化迁至 `qstock-scheduler init`。全市场 qfq 历史初始化统一由 `qfq-backfill` 承接；本 ADR 的轻量初始化边界不变。

`qstock-scheduler init` 做轻量初始化：幂等建表之外，抓取**股票清单**、**全市场快照**、**主要指数日线**（上证/深成/创业板/沪深300/上证50/中证500/科创50 的全历史日线）。三部分独立 fallback 重试、独立成败报告：单部分失败不拖垮其他，输出 `parts` 逐项报告行数与实际数据源，仅全部数据部分失败才整体 `error`（沿用盘面快照的 section 约定）。全市场 qfq 历史初始化只经独立的 `qstock-scheduler qfq-backfill` 显式执行，绝不默认执行；`backfill_history` 与 `daily_adapters` 已删除。

关键的结构决策：

- **股票清单独立表 `stock_list`**（主键 `stock_code`）：它是股票清单与后续数据能力的标的来源，与快照表解耦；适配层新增专用 `fetch_stock_list` 协议。efinance 无专用清单接口，退化为全市场快照取代码/名称两列。
- **指数日线独立表 `index_daily`**：指数代码与个股代码冲突（`000001` 既是上证指数又是平安银行），无法复用个股日线表；指数无复权概念，表不带 `adj` 列，业务键 `(index_code, trade_date)`。适配层新增 `fetch_index_daily` 协议（不带复权参数）；efinance 无干净的指数历史接口，明确拒绝。

理由：轻量初始化让"装好即用"——一次调用后股票清单、当日盘面、指数背景均已落库；历史初始化等重操作由独立 CLI 显式执行，避免经 init 参数误触发长时间全量抓取。各部分按业务键 upsert，重复调用幂等（无报错、无重复行）。

## Consequences

- 三部分成败相互独立，调用方需读 `parts`/`failed_parts` 判断哪些部分需要重试；重试方式就是再调一次（幂等）。
- 全市场 qfq 初始化以 `stock_list` 中的沪深 A 股为默认 Universe，由 `qfq-backfill` 保存完整响应、断点与提交证据；`init_database` 核心已删除 `backfill_history`，不再建立 B0、累计 B、hfq 或旧 state；MCP 不提供初始化或 DDL 入口。
- 指数与个股日线分表存储，查询方需按主体类型选表，不能用一张表查全部。
