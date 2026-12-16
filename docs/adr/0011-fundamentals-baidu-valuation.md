# ADR 0011：基本面透传使用百度估值并保留计划缺席

Status: Accepted
Baseline: 0.1.0rc1

## Context

基本面透传需要财务摘要、季度增长和估值序列。原乐咕估值接口已不可用，东财基本面链已退役，baostock 不提供完整估值日序列。百度股市通可以提供多项估值指标，但仍有字段和市场覆盖缺口。

## Decision

- 基本面链固定为 akshare → baostock，不经过东财。
- akshare 段使用新浪 `financial_abstract` 和百度股市通估值；百度段覆盖总市值、PE-TTM、静态 PE、PB、PCF 的 date/value 日序列，section 名为 `valuation`。
- 每个估值指标独立容错，单指标失败进入 errors，不拖垮其他指标。
- baostock 继续提供季度 profit/growth 兜底。
- `base_info` 属于决策性弃用，通过 `planned_absent` 显式声明，不进入 errors、不伪装成采集故障、不静默消失。
- 固定巡检入口为 `qstock-scheduler fundamentals --codes ...`，逐 code 返回 section 覆盖、错误、弃用清单和逐源明细，不写库。
- proxy 响应保留上游字段和单位，只做 JSON 安全化，不套用 ADR 0006 的库内万元规约。

## Consequences

- 百度估值覆盖 PS、股息率、流通市值和行业之外的既定指标；缺失字段没有隐式兜底。
- 百度接口存在改版和风控风险，不能据此承诺长期可用性。
- 北交所基本面覆盖未由三源统一保证，必须如实披露。
- 新浪财务摘要和 baostock 季度兜底的字段差异由消费方处理，不做伪造规格化。
