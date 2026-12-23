# ADR 0007：抓取错误三态与编排计划缺席

Status: Accepted
Baseline: 0.1.0rc1

## Context

上游不可达、目标日期正常无数据和合理查询空集具有不同处置方式。若错误契约不能区分这些情况，编排方无法判断应中止、稍后重试还是按正常空结果继续。实时接口的历史回补和已决定但尚未接线的能力也需要独立语义。

## Decision

### 1. 抓取结果分类

- `upstream_unreachable`：请求未获得任何 HTTP 响应的连接级故障，包括连接重置、TLS 后空响应、超时和 DNS/建连失败。工具返回 `status="error"`、`error_kind="upstream_unreachable"`、`retry_advice` 和逐源 `attempted_sources`。
- `no_data_for_date`：上游正常响应但目标日期无数据，例如非交易日或尚未发布。该结果不是故障，返回成功状态、零行和明确 `empty_kind`。
- `empty_ok`：过滤条件合理的正常空查询结果。
- 其他已收到响应但无法完成抓取的失败归为 `fetch_failed`，不冒充连接不可达。
- by-design 不支持的能力使用 `unsupported`，不算抓取故障，不参与 `upstream_unreachable` 判定。

### 2. 逐源分类与聚合

- 通用 fallback 的逐源 `failure_kind` 为 `unsupported`、`connection`、`other`。
- 连接故障按异常因果链和已知连接异常类名识别，分类集中在适配层；不得吞掉异常原因。
- 全源失败时，任一抓取源为连接故障即聚合为 `upstream_unreachable`，否则为 `fetch_failed`。
- 上游正常空结果不触发同源重试或 fallback 故障语义。
- 定点补漏另允许逐源 `failure_kind="empty"`，表示该源口径不含目标。它不计成功、不计抓取失败、不重试，也不参与连接故障聚合；该值不得进入通用 fallback 分类。

### 3. 实时与日期防线

> 2026-12-23 修订：close 的 boards/indices 历史日期规则由 ADR 0031 取代；该决策尚待代码实施，完成前现役行为仍是本段旧规则。全市场快照和其他入口不因 ADR 0031 改变。

- 除 ADR 0031 指定的 close boards/indices 目标态外，实时 boards/indices 和全市场快照不支持历史日期回补，返回 `unsupported`、`detail="realtime_section_no_backfill"` 且零落库。
- 写库前校验上游生效日期与请求日期；不一致时返回 `date_mismatch` 且零落库。
- 交易时段内当日日线写路径遵守盘中禁写；查询和上游对拍可正常执行。

### 4. 编排第四态

- `planned_absent` 表示已决定但尚未接线的采集面，不是抓取结果。该状态不抓取、不写业务行、不记 `error_kind`、不触发核心 section fail-fast。
- 收盘后批为在册计划缺席面写独立台账，使就绪检查能区分计划缺席、未采集和采集失败。
- 永久弃用面不登记计划缺席，直接从采集清单和报告栏目删除。
- 内部日线以 `stock_daily_raw`、`stock_daily_qfq` sections 记录采集结果；提交断点、事件和 pending 由业务表及运行工件判定，不用采集台账代替事务状态。

## Consequences

- 编排方在 `upstream_unreachable` 时中止并稍后重试，在正常空结果时按既定降级规则继续。
- 新适配器必须显式报告不支持能力并保留连接异常因果链。
- 新型连接层库接入时必须扩展连接异常识别规则。
- 历史采集台账保持 append-only，只解释其发生时点的动作，不回写为现役状态。
