# ADR 0009：指标管道剔除停牌占位行

Status: Accepted
Baseline: 0.1.0rc1

## Context

`query_daily_qfq` 可以用占位行表示停牌交易日。此类行的成交量和成交额可能为空，若直接送入要求 OHLCV/amount 完整的指标管道，会使含停牌区间的序列无法计算；以零填充则会伪造交易数据。

## Decision

- 指标输入在 `parse_cols` 入口将停牌占位行视为“该交易日无有效交易数据”并剔除，不填充、不伪造。
- 有显式标注时以标注为准：`suspended=true` 或 `tradestatus=0` 剔除，`suspended=false` 不剔除。
- 无显式标注时使用与服务端一致的启发式：OHLC 全等且 volume/change_percent 为空。
- 剔除后的序列用于指标计算、交集对齐和最小长度检查。
- 其他行的必需列缺失或非数值仍按严格契约报错，不因停牌兼容而放宽。
- 剔除明细通过 `excluded_suspended` 返回 count 和 dates；corr 按标的分键，deviation 按 stock/benchmark 分键。无剔除时不增加该字段。

## Consequences

- 含停牌区间的序列可以计算有效交易日末点。
- 均线窗口不引入假量，偏离统计不引入伪造的 0% 数据。
- 停牌期间的经济含义由消费方解释，指标管道不推断持仓或收益。
