# ADR 0003：通用结论表使用 JSON payload

Status: Accepted
Baseline: 0.1.0rc1

## Context

分析结论由不同 skill 和分析流程产生，结论类型会持续增加。为每类结论建立强类型表会使新增分析方法依赖服务端 schema 迁移和发版。

## Decision

- 使用一张通用结论表保存分析结论。
- 业务唯一键为 `(subject_type, subject_code, trade_date, conclusion_type)`，`payload` 使用 `jsonb`。
- 结论类型由写入方声明，例如 `daily_review.close`、`sepa.stage`；各类型的 payload 字段约定由对应消费方文档定义。
- 同业务键重复写入执行 upsert，不保留结论版本历史。
- 面向人的 Markdown 报告由 skill 写入文件系统，不进入 MCP；报告路径可记入 payload 建立关联。
- 数据库层强制业务唯一性，不依赖代码预查代替约束。

## Consequences

- 新增结论类型不需要修改结论表 schema。
- 查询方必须知道结论类型才能解释 payload；server 不校验各类型内部字段。
- 需要字段级过滤时使用 PostgreSQL `jsonb` 能力。
