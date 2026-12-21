# 2026-12-21 daily-review K 线、BOLL、ATR 与 MACD 组合研究（#337）

- **日期**：2026-12-21
- **范围**：每日复盘 v3 的技术分析设计；未修改指标代码、未访问数据库、未做收益回测。
- **方法**：只读核查本地 MCP/runner/indicator-tools；在线访问 Bollinger 官方站与 TA-Lib Python 官方文档。外部事实与本地设计假设分开记录。

## 一、结论摘要

1. **现有 MCP 取数足够，不需要新增 MCP 工具**。runner 已持有 9 指数各 60 根、申万板块 40 个有数据交易日、成交额前 75 个股约一年日线；三类均有 OHLC 与 `amount`。个股另有 `preclose`，指数和申万板块也足以计算 K 线几何、BOLL、ATR、MACD。
2. **现有 `boll` / `macd` 可复用**；K 线形态、ATR、BandWidth/%b、压缩与组合状态需要新增确定性指标能力。按 ADR 0001，运算归 indicator-tools，runner 只编排，SKILL 只解读。
3. **10 根是观察窗，不是 BOLL/ATR/MACD 的计算窗**。用户已确认采用 BOLL(20,2)、ATR(14)、MACD(12,26,9)，展示最近 10 根变化。
4. **压缩不是方向信号**。BandWidth/ATR/成交额收缩只描述波动与交易活跃度下降；方向由 MACD 状态和价格触发分别描述。低波动可以持续，不能写成“马上变盘”。
5. **突破必须防止自参照**：突破前 10 日高低点、布林轨、ATR 和成交额基准均应使用 T-1 或不含当日的数据；当日大实体同时参与当日 ATR/布林轨计算，不能直接拿当日值作独立确认。
6. **组合规则属于 `proposal.1` 待验证方案**。没有本地历史统计前，只输出“压缩背景 / 方向倾向 / 触发状态”，不输出胜率、概率或确定性涨跌预测。

## 二、已在线核验的一手定义

### Bollinger 官方规则

来源：John Bollinger，[Bollinger Bands Rules](https://www.bollingerbands.com/bollinger-band-rules)，2026-12-21 访问。

- 20 周期和 2 倍标准差是默认参数，不是所有市场都必须遵守的唯一参数（规则 9）。
- 触及上轨本身不是卖出信号，触及下轨本身不是买入信号（规则 6）。
- 带外收盘最初按**延续**而不是反转理解（规则 8）。
- `%b` 描述价格相对布林带的位置（规则 15）；BandWidth 用中轨归一化带宽，可识别 Squeeze（规则 18–19）。
- 不应根据 ±2σ 对价格分布作正态统计假设（规则 14）。
- 多指标组合不应把直接相关的指标当成独立增强证据（规则 4）。因此 BOLL 带宽、ATR 与成交额同时收缩只能称“共振状态”，不能称三份独立证明。

来源：John Bollinger，[A complete explanation of Bollinger Bands](https://www.bollingerbands.com/bollinger-bands)，2026-12-21 访问。

- 布林带提供相对高低位置；`%b` 描述价格与轨道的相对关系，BandWidth 描述相对于中轨的带宽。

### TA-Lib 官方文档

2026-12-21 访问：

- [BBANDS](https://ta-lib.github.io/ta-lib-python/func_groups/overlap_studies.html)：输入 `close`，默认 `timeperiod=20`、`nbdevup=2`、`nbdevdn=2`。
- [MACD](https://ta-lib.github.io/ta-lib-python/func_groups/momentum_indicators.html)：输入 `close`，默认 `fastperiod=12`、`slowperiod=26`、`signalperiod=9`；输出 `macd/macdsignal/macdhist`。本项目的 `DIF/DEA/BAR=(DIF−DEA)×2` 沿用本地既有契约，不能与 TA-Lib 未乘 2 的 hist 数值混比。
- [ATR](https://ta-lib.github.io/ta-lib-python/func_groups/volatility_indicators.html)：输入 `high/low/close`，默认 `timeperiod=14`，并注明 unstable period。实现时必须保留暖机边界，不能把前几根缺值补 0。

本轮未在线核对 Wilder 原书；ATR 的具体 TR/RMA 公式在实现时应作为明确本地契约并用独立数值样例测试，不伪称已完成原书引证。

## 三、本地数据与架构事实

- **指数**：`query_index_daily` 返回 OHLC、volume、amount、amplitude、change_percent；runner 已取 60 根，足够现有 BOLL/MACD 边界与拟议的 20 点压缩基线。
- **申万板块**：`market_boards` 官网 current/trend 行包含 open/high/low/latest_price、pre_close、volume、amount；runner 已取 40 个有数据交易日。历史缺日不得跳过凑窗，缺关键窗口时降级。
- **个股**：`query_daily_qfq` 返回 OHLC/preclose/volume/amount；runner 只覆盖当日成交额前 75，并保留停牌、pending、Universe 与 mixed 隔离语义。
- **用户已确认**：统一使用 `amount` 判断放量/缩量，不跨资产比较 volume；技术分析关注池为 9 指数、现有板块极值样本、前 75 个股。
- **用户已确认**：新增 `price_action` 与 `volatility_state` 两个组合管道，复用现有 `boll/macd`；不在 daily-review SKILL 中堆运算公式或脚本，不新增 MCP 工具。

## 四、最小状态机（`proposal.1`，用户已确认，待回测）

### 1. 背景轴：压缩 / 中性 / 扩张

- 以最近 20 个有效指标点作为初始压缩基线，避免当前指数 60 根、板块 40 根需要额外扩窗。BandWidth 与 ATR/close 的 20 点分位 ≤20 为压缩、≥80 为扩张，其余为中性；5 日均额 ÷ 20 日均额 ≤0.8 为成交额收缩。窗口不足即降级，不缩短窗口；恒定 20 点窗口虽按并列分位为 100，状态固定为中性，不误报扩张。
- BandWidth 与 ATR/close 分别给出当前值、20 点分位和 10 根方向；成交额给 5 日均额、20 日均额（不含当日的触发基准另列）与 10 根方向。
- 三项同时低位只输出“压缩共振”，不增加预测置信度；仅当带宽和 ATR 均处扩张分位且各自 10 根方向上升时输出“波动扩张”。

### 2. 方向轴：MACD 状态

建议以零轴和 DIF/DEA 最近 3 根内的交叉代替含糊的“高位/低位”：

| 状态 | 建议解释 |
|---|---|
| 零轴下金叉 | 反弹倾向 |
| 零轴上金叉 | 多头延续倾向 |
| 零轴上死叉 | 回撤倾向 |
| 零轴下死叉 | 空头延续倾向 |
| 无交叉或零轴关系混合 | 中性/分化 |

这是**本地设计口径**，不是 MACD 官方定律。交叉需由相邻两点严格判定，并输出距今根数；DIF 绝对值有价格量纲，不直接跨股比较。

### 3. 触发轴：价格 + 实体 + 成交额 + 波动扩张

- 多头触发候选：收盘突破 T-1 可见的前 10 日高点或前一日布林上轨；阳线实体 ≥ T-1 ATR(14) 的 1 倍；当日成交额 ≥ 此前 20 日均额的 1.5 倍；BandWidth 与 ATR 均较前一日扩张。
- 空头触发候选：完全对称地检查前 10 日低点/前一日布林下轨与阴线实体。
- 大实体、放量、带宽/ATR 扩张需同时满足才标“上破/下破触发”；单根大实体或触轨只标价格事件。只有前 5 根内出现过压缩背景，才进一步称“压缩后上破/下破”；否则只称普通放量突破/跌破。
- T+1 收盘仍在突破区间外才称“确认”；收回区间内标“失效”。这只是后续复盘观察规则，不是收益回测结论。

### 4. K 线词表

用户已确认先用有限确定性词表：大实体阳/阴线、长上/下影、十字星、看涨/看跌吞没、连阳/连阴、前 10 日区间突破/跌破与高低点结构。十字星实体 ≤ 全幅 10%；长影线 ≥ 实体 2 倍且占全幅 ≥40%；大实体占全幅 ≥60%；允许多标签。吞没与连阴/连阳按相邻实体严格判定。所有阈值由管道输出，agent 不凭肉眼创造形态。

## 五、风险与反例

- BOLL、ATR 与成交额可在同一段横盘同时收缩，不是独立证据。
- MACD 零轴附近反复交叉会产生噪声；需保留 `neutral` 和交叉年龄，不能强行给方向。
- 一字板、涨跌停与政策事件可产生单根大实体，不证明后续延续。
- 前复权个股停牌占位行由指标入口剔除；板块缺日与个股停牌不是同一概念，报告中分别披露。
- 盘中未完结 bar 不与收盘口径混用；本设计首先服务 close 模式。
- 当前板块 40 根对 20 点 BandWidth 基线仅勉强充足，缺日时应降级，不能暗中缩短窗口。

## 六、已拍板

1. MACD 采用零轴 + 最近 3 根交叉的四象限解释。
2. 压缩采用固定 20 个有效指标点基线与 20/80 分位，成交额收缩采用 5/20 日均额比 ≤0.8；不足即降级。
3. 采用 `proposal.1` 触发阈值：实体 ≥ T-1 ATR(14)、成交额 ≥ 此前 20 日均额 1.5 倍、价格突破且 BandWidth/ATR 同时扩张；前 5 根有压缩才称“压缩后触发”。
4. K 线几何采用固定阈值并允许多标签。
5. 完整状态留 summary/报告附录，结论 payload 仅保存关键对象三轴摘要；回测前不提升核心结论强度。

## 七、实施验证与仍未执行

- 已交付 `price_action` / `volatility_state`、runner `technical` 接线和 daily-review v4 轻量规则；测试：indicator-tools 218 项、daily-review 77 项、外部契约 9 项全部通过。
- test-runner 于 20261218 历史只读实跑：MCP 362 次（与 v3 相同，零新增查询）、指标管道 849 次、失败 0；技术关注池 94 个对象中 92 个 ok、2 个既有指数无序列、0 个新技术缺口。报告 `skills/daily-review/reports/daily_review_20261218_close_v4.md` 已生成，v2/v3 保留。
- 仍未做历史收益统计、胜率/准确率验证或参数寻优；`proposal.1` 后续需独立样本验证。本次 v4 试验未调用 `save_conclusion`，未覆盖生产结论。

## 八、实施确认

- 首期仅 close 模式；midday 不输出未完结当日 K 线的形态或破位状态。
- 采用确定性标签、文字解读与最近 10 根数值表，不生成蜡烛图图片。
- 用户已确认按 Issue #338 实施两个组合指标、runner 接线、skill 规则与测试，并由 test-runner 生成 `daily_review_20261218_close_v4.md`；v2/v3 保留。
