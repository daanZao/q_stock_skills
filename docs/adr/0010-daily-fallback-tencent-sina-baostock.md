# ADR 0010：个股 raw 日线对拍链为腾讯、新浪、baostock

Status: Accepted
Baseline: 0.1.0rc1

## Context

单票 raw 对拍需要相互独立的上游来源。腾讯和新浪可以提供当日 raw 行情，baostock 额外提供权威交易状态、换手率和复权事件输入。东财链路已退役，公共 MCP 查询也不承担补数。

## Decision

- raw 对拍链固定为腾讯 → 新浪 → baostock，只服务 `daily_parity.compare_daily_sources` 逐源直取和字段级比较。
- 固定入口为 `qstock-scheduler daily --check --codes ... [--date ...]`；`--check` 与 `--codes` 必填，固定 `adj=none`。
- 该命令不读写数据库业务表，不提供全市场、区间、强制刷新或写库参数。
- 腾讯使用显式列位和单位映射；新浪在适配层完成金额与换手率换算；baostock 提供权威 raw、tradestatus、turn 和事件输入。
- 腾讯和新浪结果只用于 raw 对拍，不据此生成 qfq 或推断复权事件。
- 东财个股日线不得重新接入该链。
- 北交所请求通过官方新旧代码对照表归一化到 920 新码；响应仍保留调用方代码。baostock 的北交所拒绝守卫不得当作通用市场路由规则。
- 腾讯多段请求段间等待 0.3 秒；baostock 统一遵守 ADR 0019 的会话、节流、预算和熔断，不叠加第二层节流。

## Consequences

- `daily` 是上游数据质量工具，不是行情生产入口；对拍成功不证明库内覆盖完整。
- 全市场 qfq 初始化使用 `qfq-backfill`，日常 raw/qfq 使用 `morning`/`qfq-catchup`，其语义由 ADR 0021 规定。
- 单票北交所 raw 对拍能力不将北交所纳入默认 qfq Universe。
