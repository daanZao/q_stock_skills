# ADR 0005：妙想数据透传、资讯落库与结论沉淀

Status: Accepted
Baseline: 0.1.0rc1

## Context

妙想 mx-data 是自然语言查数网关，适合交互式验证，但缺少稳定结构化参数并存在配额和未披露期间返回旧值的语义。mx-search 提供新闻、公告和研报，分析流程需要反复查询和复用这些资讯。两类能力不能用同一 fallback 或落库策略。

## Decision

- mx-data 以 proxy 工具透传，不规格化、不落库、不进入 fetch fallback 链，定位为其他数据面的交互式验证源。
- 验证结论按 ADR 0003 写入 conclusions，例如 `conclusion_type="sepa.mx_verified"`，payload 保存关键指标和验证上下文。
- mx-search 执行抓取、规格化落库和查询。资讯保存标准 `subject_type`/`subject_code`、发布时间与抓取时间，并按业务键幂等 upsert。
- mx-zixuan、mx-moni 等账号操作能力不属于数据服务边界，不接入。
- 调用方必须按报告期、单季/累计和指标名构造 mx-data 问句，并在查询前判断目标期间是否应已披露。
- 配额按妙想 skill 和工具分别记账；上游返回触顶错误时不再调用。
- 解析器兼容 mx-data 的数字编码键与中文列名变体，按 `secuCode` 过滤非目标证券；mx-search 结果去重并允许部分来源字段缺失。

## Consequences

- mx-data 不能用于批量对账或确定性生产采集。
- 未披露期间校验是调用方硬约束，不能把上游旧值当作目标期事实。
- 资讯可独立查询和复用；其发布时间不得用抓取时间替代。
- 妙想能力不进入通用市场数据 fallback 链。
