# ADR 0017：龙虎榜席位详情按父记录保存与默认修复

Status: Accepted
Baseline: 0.1.0rc1

## Context

席位详情是 basic 的子记录。逐股请求会放大上游压力，整天替换又无法处理父记录换源、榜单原因变化或部分详情异常。basic 与详情具有不同的独立可用性，详情缺口不能抹掉合法 basic。

## Decision

- 深圳历史从同花顺同一页面解析 basic 与详情，每日期仍最多一次请求；单日及官方后备使用深交所明细，上海使用交易所文件。
- 北交所不保存详情、不计详情缺失。统计前置 staging 只提供 basic，不写窗外详情。
- `lhb_stock_detail` 使用可空 seat_code、buy_amount、sell_amount、net_buy_amount；seat_type 为 buy/sell，兼容 amount 等于该方向金额。
- 上游未提供的反向金额、净额、百分比或三个月计数保持 NULL。
- 详情按 `(trade_date, stock_code, lhb_reason)` 父业务键整体替换；完整父记录必须同时有买、卖席位行。
- 只补详情时，仅替换本次取得有效新详情的父组，其他父组旧详情保留。日期错位、重复席位或金额关系矛盾的新详情整组拒收，不影响其他父组。
- basic 成功而详情缺失或部分失败时保存有效数据并报告 `partial_error`；详情 partial/missing 不单独使单日、close 或历史批次失败。
- 非 A 股及暂时无法识别代码的 basic 可以保留，其详情在分类边界跳过且不计缺失；该兼容不得吞掉 basic 自身错误。
- 默认历史窗口按三种状态处理：basic 与详情完整则保留；basic 完整但详情缺失或部分失败则复用 basic、只补详情；其余整天重抓。
- 营业部榜失败不代表 basic 不完整，不触发 basic 重抓；`--force` 同时重抓 basic 和详情。
- 响应与台账分别记录 basic/detail 行数、状态和来源。

## Consequences

- 旧 basic 可通过普通历史重跑逐步补齐详情，无需整窗强制刷新。
- 完整详情默认不重写，重复执行不会产生重复子行。
- 上海官方失败、仅以后备补 basic 时会形成可见且可重跑的详情缺口。
- 席位详情接入不自动改变 ADR 0014 的统计窗口和席位计数 NULL 边界。
