# ADR 0004：轻量初始化与空库 schema 初始化分离

Status: Accepted
Baseline: 0.1.0rc1

## Context

首次使用需要快速准备基础数据，全市场历史初始化则是高成本操作。空库建表、轻量数据初始化和存量库升级具有不同事务与幂等边界，不能合并为一个隐式流程。

## Decision

- `qstock-scheduler init` 执行轻量初始化：幂等建表、股票清单、全市场快照和主要指数日线。
- 三个数据部分独立执行 fallback、独立提交并报告 `parts`/`failed_parts`；仅全部数据部分失败时整体返回 `error`。
- 主要指数包括上证、深成、创业板、沪深300、上证50、中证500和科创50；指数与个股分表，因为指数代码可与股票代码冲突，且指数没有复权口径。
- 全市场 qfq 历史初始化只经显式 `qstock-scheduler qfq-backfill` 执行。轻量初始化不接受历史回填参数，不写入个股 raw/qfq。
- 独立空库 schema SQL 是现役 DDL 的生成型快照，只在已创建的空数据库中建立现役表、序列、约束和索引，不包含业务数据、角色或权限。
- 使用空库 schema SQL 后仍需执行 `qstock-scheduler init` 准备轻量数据。已有库升级不使用该快照，继续由 CLI 执行幂等迁移。
- MCP 不提供初始化或 DDL 工具，也不隐式执行 schema 初始化。

## Consequences

- 调用方必须根据各部分状态决定重试；重复执行保持业务键幂等。
- 空库建表、轻量数据初始化和全量历史初始化分别验收。
- 全市场 qfq 初始化使用 `stock_list` 中的沪深 A 股默认 Universe，并保存断点与提交证据。
