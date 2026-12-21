---
name: indicator-tools
description: 证券指标计算与序列数学工具（MA/MACD/BOLL/RSI/窗口极值/窗口中位数/排名百分位/最小二乘斜率/最大回撤/N 日涨跌幅/一阶二阶导数/相关性矩阵/量价判定/晋级率/偏离值累计/K 线形态 price_action/波动状态 volatility_state）。管道版：stdin 吃 MCP query_daily_qfq 工具的 JSON 输出（corr/promote/deviation 为各自专用输入），stdout 吐指标 JSON；纯标准库，不访问数据库，现算现用不物化。
---

# indicator-tools

工具函数 skill：指标按"名称 + 计算方法 + 使用方法"目录式组织。输入为 `query_daily_qfq` 工具输出的 JSON（stdin），输出为标准化指标 JSON（stdout）；纯 Python 标准库，无第三方依赖，任何能跑 Python 3.11+ 的 agent 环境可用（与仓库 pyproject 口径一致）。

## 调用方式

```bash
<query_daily_qfq 输出 JSON> | python scripts/indicators.py --indicator <指标名> [参数...]
```

典型组合：agent 调用 MCP `query_daily_qfq` 拿到日线 JSON 后，直接作为本脚本的 stdin（可经临时文件或 heredoc 传递）。

**纯读边界**：`query_daily_qfq` 只读库内固定 qfq，不接受 `adj`，不触发上游、自愈或写库，也不需要 baostock 租约。不得改用旧 `query_daily`、`query_daily_raw` 或 `fetch_daily` 补数；数据不足、pending、混合隔离和北交所排除均按下述披露处理。

公共参数：`--tail N`（输出末尾 N 个点；`price_action` / `volatility_state` 默认 10，其余默认 60；0=全部）。

**退出码**：

- `0`：`status=ok` 或 `status=insufficient_data`（数据不足**不是错误**）
- `1`：输入/运行时错误（stdin 非法 JSON、上游 `status!=ok`、行数据缺列或非数值）
- `2`：参数错误（argparse 校验失败、`--on` 等取值非法）

**输入契约**（`query_daily_qfq` 输出结构，属跨仓库稳定契约，见 ADR 0001）：

```json
{
  "status": "ok",
  "tool": "query_daily_qfq",
  "params": {"stock_code": "600519", "days": null, "start": null, "end": null},
  "price_basis": "qfq",
  "range": {"start": "...", "end": "..."},
  "data_range": {"start": "...", "end": "..."},
  "count": 250,
  "healed": [],
  "adjustment_pending": false,
  "pending_event_dates": [],
  "rows": [
    {"trade_date": "...", "open": "1.0000000000", "high": "1.1000000000",
     "low": "0.9000000000", "close": "1.0500000000", "preclose": "1.0000000000",
     "volume": 1000, "amount": 20000.5, "amplitude": null, "change_percent": 1.25,
     "change_amount": null, "turnover_rate": 2.5, "source": "baostock",
     "value_origin": "upstream_qfq", "qfq_anchor_date": "...", "price_basis": "qfq"}
  ]
}
```

`rows` 按 `trade_date` 升序；OHLC/preclose 是保留 10 位小数的数值字符串，脚本转为浮点数计算；volume/amount 也须可转为数值，change_percent 为数值或 null。缺失或非法必需列仍为输入错误（exit 1）。`stock_code` 从 `params` 回显到输出，行级 `price_basis` 固定为 `qfq`，不再有 hfq/raw/legacy_qfq 或 `adjust.coverage` 口径。

**披露传递**：单标的输出保留顶层 `price_basis`、`adjustment_pending`、`pending_event_dates`、`note`；corr 使用 `series_disclosures`，deviation 使用 `leg_disclosures` 分标的保留。qfq 输入带行级元数据时，对应披露含 `price_metadata`（按交易日映射 `value_origin` / `qfq_anchor_date`），无需回读原始 JSON 即可引用价格来源与锚日期；指数腿或无行输入不伪造该字段。上游 `error_kind=mixed_adjustflag` 原样进入错误输出，corr/deviation 在日期对齐前拒绝对应标的，不得只取混合窗口中的部分行。北交所、沪深 B 股等默认 Universe 外代码在无 opt-in qfq 行时以上游 `empty_kind=outside_qfq_universe` 和 `universe.reason=bse_excluded/unsupported_stock_code` 传递，即使指标状态为 `insufficient_data` 也不得改写成普通空数据或全市场失败；已有 opt-in qfq 行时正常计算，pending 不表示当日及之后新行错误。

**停牌行消费规则**（spec #71 / W2）：停牌占位行按"无该交易日数据"剔除，不填充不伪造。判定顺序——有标注以标注为准（`suspended=true` 或 `tradestatus=0`）；无标注时兜底启发式：`open=high=low=close` 且 `volume`/`change_percent` 为 `null`。剔除后必需列校验继续严格（非停牌行缺列仍 exit 1），剔除后长度喂 `available_length` 与最小长度检查。剔除明细以 `excluded_suspended`（`{"count", "dates"}`；`corr` 按标的代码、`deviation` 按 `stock`/`benchmark` 腿分键）记入响应，无剔除时该字段不出现。

**例外输入**：`corr`、`promote` 与 `deviation` 不吃单标的 `rows`，输入形状见各自条目；公共校验不变（须为 JSON 对象且 `status="ok"`，否则 exit 1）。

**输出契约**：`status=ok` 时含 `stock_code`、`indicator`、`params`（参数回显）、`data_range`、`required_length`/`available_length`、`boundary_rule`、`series`（每点含 `trade_date`，数值保留 4 位小数，头部按边界规则为 null）。`status=insufficient_data` 时明确给出 `required_length` 与 `available_length`，exit 0。

**前置**：调用 `query_daily_qfq` 时取够长度（price_action 至少 10 根、volatility_state 至少 39 根；MACD 至少 35 根，EMA 收敛建议 ≥200 根；rolling/maxdd/chg/window_median/pct_rank/slope 默认窗口 250，52 周≈242 根取 250 根保险）。数据不足时本脚本只报 `insufficient_data`，需要 agent 用更大的 `days`/`start` 重新查询。

## 指标目录

口径基线：旧系统 `data_provider/base.py` 的 `calculate_indicators`。边界规则（null 头部）：diff1 首点 null、diff2 前两点 null；MA/BOLL/rolling/maxdd/window_median/pct_rank/slope 前 `窗口-1` 点 null（`slope` 另需 `--window >= 2`，窗口 1 无斜率定义）；RSI 前 `周期-1` 点 null；MACD 的 DIF 前 `slow-1` 点、DEA/BAR 前 `slow+signal-2` 点 null；chg 前 `窗口` 点 null；vol_price 首点 null（环比需前一交易日）。每次输出的 `boundary_rule` 字段会回显本指标的具体规则。

### MA — 简单移动平均线

- **计算方法**：`MA_N = mean(x, 窗口 N)`，默认周期 5/10/20/60。
- **使用方法**：`--indicator ma [--periods 5,10,20,60] [--on close]`。输出列 `ma5`/`ma10`/...；`--on volume` 即均量（如 SEPA 的 20 日均量），输出列 `ma20_volume`。判断趋势方向、多空排列、支撑压力位。

### MACD — 指数平滑异同移动平均线

- **计算方法**：`DIF = EMA(close,12) - EMA(close,26)`（`ewm(span, adjust=False, min_periods=窗口)`）；`DEA = EMA(DIF,9)`；`BAR = (DIF - DEA) * 2`。参数 `--fast/--slow/--signal` 默认 12/26/9。
- **使用方法**：`--indicator macd`。输出列 `dif`/`dea`/`bar`。DIF 上穿 DEA 为金叉、下穿为死叉；BAR 正负与缩放判断动能强弱与背离。

### BOLL — 布林带

- **计算方法**：`MID = MA(close,20)`；`STD = 窗口标准差(ddof=0)`；`UPPER = MID + 2*STD`，`LOWER = MID - 2*STD`。参数 `--period`（默认 20）、`--k`（默认 2）。
- **使用方法**：`--indicator boll`。输出列 `mid`/`upper`/`lower`。价格触及上轨为强势/超买参考，触及下轨为弱势/超卖参考；带宽收窄表示**波动收缩，方向未知**（不预示变盘方向）。

### RSI — 相对强弱指标

- **计算方法**：Wilder 平滑（`ewm(alpha=1/N, adjust=False, min_periods=N)`）：`RS = avg_gain / avg_loss`，`RSI = 100 - 100/(1+RS)`。默认周期 6/12/24。
- **使用方法**：`--indicator rsi [--periods 6,12,24]`。输出列 `rsi_6`/`rsi_12`/`rsi_24`。RSI>80 超买、<20 超卖（A 股短线常用 6 日）。

### diff1 / diff2 — 序列一阶/二阶导数（离散差分）

- **计算方法**：`diff1[i] = x[i] - x[i-1]`；`diff2 = diff1 再差分`。边界规则：**diff1 首元素为 null，diff2 首两个元素为 null**（`--on maN` 时 MA 的头部 null 会顺移），输出长度与输入一致。
- **使用方法**：`--indicator diff1|diff2 --on <序列>`，`--on` 支持 `open`/`high`/`low`/`close`/`volume`/`amount`/`maN`（如 `ma20`，内部先算 MA 再求导）。输出列如 `diff1_close`。一阶看斜率方向（上升/下降），二阶看加速度（趋势拐点、背离确认）。

### rolling_max / rolling_min — 窗口极值

- **计算方法**：窗口内最大/最小值（`min_periods=窗口`）；默认窗口 250（≈52 周）。
- **使用方法**：`--indicator rolling_max --window 250 [--on close]`。52 周最高/最低价（SEPA 趋势模板第 6/7 条）。

### maxdd — 窗口最大回撤

- **计算方法**：`dd = (x / 窗口内最高 - 1) * 100`，取窗口内 dd 最小值（负值百分比）。
- **使用方法**：`--indicator maxdd --window 250`。动量风险验证（SEPA 要求最大回撤 ≤15%）。

### chg — N 日涨跌幅

- **计算方法**：`(x / x[N 日前] - 1) * 100`，仅在序列末尾有判断意义。
- **使用方法**：`--indicator chg --window 250`。个股/指数区间收益对比（RS 相对强度近似：个股 250 日 chg vs 沪深300 同期 chg）。

### window_median — 滚动窗口中位数

- **计算方法**：对基础序列取最近 `window` 个点的中位数（奇数个取中位值，偶数个取中间两值均值，同 `statistics.median`），逐点滚动输出；`min_periods=窗口`，前 `窗口-1` 点为 null。口径来源 #294 M2（52 周中位数 = 该窗口内收盘价的中位数）。
- **使用方法**：`--indicator window_median --window 250 [--on close]`。输出列 `window_median<窗口>_<列>`（如 `window_median250_close`、`--on amount` 为 `window_median250_amount`，与 rolling/maxdd/chg 的 key 规则一致）。用于「与中位数的绝对差」（#294 M4：`收盘 − 中位数`）这类相对中枢的稳健位置判断；中位数对极端值不敏感，与 MA 均值可互为对照。窗口不足 → `insufficient_data`（exit 0）。

### pct_rank — 滚动排名百分位

- **计算方法**（#294 M3）：对每个点 t，取最近 `window` 个可用点（含 t），`pct_rank = （窗口内 <= 当前值的点数） / 窗口内可用点数 × 100`。输出 0~100 的逐点序列，最高值 = 100、窗口内最低值 = `1/窗口×100`（非 0），并列按 `<=` 全部计入；`min_periods=窗口`，前 `窗口-1` 点为 null。
- **使用方法**：`--indicator pct_rank --window 250 [--on close]`。输出列 `pct_rank<窗口>_<列>`。口径是「当前值在**它自己序列窗口里的排名百分位**」，与既有「20 日区间位置」`(c−low)/(high−low)` **不是同一口径，名字不得混用/互换**（#294 非目标）。
- **边界**：窗口内可用点不足 `window` → 该点 null；整段序列不足 `window` → `insufficient_data`（exit 0，给出 `required_length`/`available_length`）。

### slope — 滚动最小二乘线性斜率

- **计算方法**（#317 V8）：对最近 `window` 个点做一元 OLS（x = 0..w-1，y = 窗口内序列值），`slope = Σ(x−x̄)(y−ȳ) / Σ(x−x̄)²`，单位 = **序列单位/交易日**（`--on close` 为 元/交易日、`--on amount` 为 万元/交易日，对百分数序列则为 %/交易日）。`min_periods=窗口`，前 `窗口-1` 点为 null；`--window` 须 ≥ 2（窗口 1 时分母为 0，参数错误 exit 2）。`window=2` 退化为相邻差分。
- **使用方法**：`--indicator slope --window 20 [--on close]`。输出列 `slope<窗口>_<列>`（如 `slope20_close`）。典型用途：对 RS 差值序列的 20 个点取斜率（#317 V4/V7）。
- **探索类（exploratory）声明**（#317 V10）：`slope` 的 RS 用法口径**未经验证、不参与结论强度**，只作文字概括的辅助描述，须在报告中标注「探索类指标，口径未经验证」；窗口不足 → `insufficient_data`（exit 0）。

### corr — 多标的相关性矩阵

- **计算方法**：多标的按 `trade_date` 交集对齐后（任一侧取值为 null 的交易日剔除），两两计算 Pearson 相关系数。方差为 0 的标的（如一字横盘）对应矩阵位置为 null。**窗口由调用方传入的序列长度控制**（20 日窗口就传 20 根），`--tail` 不适用。
- **使用方法**：`--indicator corr [--on change_percent]`。输入为多标的对象，每个标的值就是一份 `query_daily_qfq` 输出（至少含 `rows`）：

```json
{"status": "ok",
 "series": {"600519": {"status": "ok", "rows": [...]},
            "399001": {"status": "ok", "rows": [...]}}}
```

至少 2 个标的、交集至少 2 个交易日，否则分别 exit 1 / `insufficient_data`（exit 0）。输出含 `symbols`（排序后代码表）、`aligned_length`、`data_range` 与 `matrix`（`{行代码: {列代码: 相关系数}}`，4 位小数，对称、对角线为 1）。`--on` 支持 `open`/`high`/`low`/`close`/`volume`/`amount`/`maN`，另支持 corr 专用的 `change_percent`（涨跌幅序列——**指数/个股相关性的标准口径**，`query_daily_qfq` 与 `query_index_daily` 的 rows 均含此列；区间内 null 点从对齐交集剔除）。典型用途：个股与指数/板块的相关性、组合内标的共振检查。

### vol_price — 量价背离/配合判定

- **计算方法**：逐日算价格环比 `price_chg = (close/前收-1)*100` 与成交额环比 `amount_chg = (amount/前额-1)*100`；按阈值 θ（`--threshold`，小数，默认 0.2=20%）分量档：`amount_chg >= θ*100` 放量，`<= -θ*100` 缩量，其间平量。形态 = 量档 + 价向：**放量上涨/缩量上涨/平量上涨/放量下跌/缩量下跌/平量下跌/平盘**。`divergence=true` 仅当**缩量上涨**（价升量减，经典量价背离）；放量上涨/缩量下跌为量价配合。首点无环比为 null。
- **使用方法**：`--indicator vol_price [--threshold 0.2]`（输入即标准 `query_daily_qfq` 输出，`close`/`amount` 列）。输出列 `price_chg`/`amount_chg`（%，4 位小数）、`vol_price`（形态标签）、`divergence`（布尔）。至少需要 2 根日线。

### promote — 晋级率与连板梯队

- **计算方法**：`promote_rate = 昨日连板股中今日仍涨停（出现在 today.boards）的家数 / 昨日连板家数 * 100`；`ladder` 为今日各连板高度（`limit_count`）的家数分布，`ladder_detail` 给出各高度的具体代码。**昨日连板为空（含昨日 zt_pool 缺失）时只降级晋级率维度**：`status=insufficient_data`（exit 0）+ `missing_yesterday=true`、`promote_rate`/`promoted`/`failed` 为 `null` 并附 `message` 原因；**`ladder`/`ladder_detail` 仍按 `today.boards` 正常产出**（今日无涨停时为空对象），今日梯队链不因昨日缺失而丢失（issue #257）。今日为空而昨日非空则 `promote_rate=0`、`ladder={}`。
- **使用方法**：`--indicator promote`。输入为昨日/今日两个交易日的连板数据：**`yesterday.boards` 只含昨日连板股（`limit_count >= 2`，由调用方从涨停池中筛出，首板不进分母）；`today.boards` 为今日全部涨停股**（是否晋级只看今日仍涨停，与今日几板无关）：

```json
{"status": "ok",
 "yesterday": {"trade_date": "...", "boards": [{"stock_code": "600001", "limit_count": 2}]},
 "today":     {"trade_date": "...", "boards": [{"stock_code": "600001", "limit_count": 3}]}}
```

`stock_code` 须为非空字符串、`limit_count` 须为正整数，否则 exit 1。输出含 `promote_rate`（%，4 位小数）、`promoted`/`failed`（晋级/断板代码列表，保持昨日输入顺序）、`ladder`/`ladder_detail`；`status=ok` 时 `missing_yesterday` 字段不出现。

### deviation — 个股对基准的偏离值窗口累计（严重异动监控口径）

- **计算方法**：个股与基准（指数）按 `trade_date` 交集对齐（任一侧 `change_percent` 为 null 的交易日剔除），逐日偏离值 = 个股涨跌幅 − 基准涨跌幅；各窗口滚动累计（`min_periods=窗口`，前 `窗口-1` 点为 null）。`--skip-leading N` 剔除个股序列前 N 个交易日（**新股上市前 5 日无涨跌幅限制，涨跌不计入异动/严重异动**——调用方负责让个股序列从上市首日起取，并对上市未满窗口的新股传 `--skip-leading 5`）。
- **使用方法**：`--indicator deviation [--windows 10,30] [--skip-leading 0]`。输入为个股/基准双腿：

```json
{"status": "ok",
 "stock":     {"status": "ok", "params": {"stock_code": "002343"}, "rows": [...]},
 "benchmark": {"status": "ok", "params": {"index_code": "399001"}, "rows": [...]}}
```

基准指数按上市板归属：沪主板→000001、科创板→000688、深主板→399001、创业板→399006；北交所个股无对应主要指数，调用方跳过。aligned < 最小窗口时报 `insufficient_data`（exit 0）；够小窗口但不够大窗口时大窗口序列全 null（如实降级）。输出含 `stock_code`/`benchmark_code`、`aligned_length`、`excluded_leading_days`（被剔除的前 N 日列表）与 `series`（每点含 `trade_date` 与各窗口 `dev<N>` 列）。典型用途：连板股严重异常波动监控（10 日/30 日偏离值累计对照交易所阈值）。

### price_action — K 线几何与多根形态（#338，规则版本 `proposal.1`）

- **输入**：标准 `query_daily_qfq` 单标的 `rows`（升序，OHLC/amount 必需；停牌占位行按公共规则剔除）。**至少 10 根**有效行，否则 `insufficient_data`（exit 0）。固定口径，不接受 `--on`/`--window`/`--threshold`/`--period`/`--k`/`--fast`/`--slow`/`--signal`/`--periods` 的非默认值（exit 2）。
- **窗口与阈值**（输出 `windows`/`thresholds` 原样回显，agent 不另造阈值）：单根占比分母 = 全幅 `high-low`；十字星 `|body|/全幅 ≤ 10%`；长上/下影 `影线 ≥ 2×|body|` 且 `影线/全幅 ≥ 40%`；大实体 `≥ 60%`；连阳/连阴 `≥ 3` 根（`close>open` / `close<open` 严格比较）；区间位置/突破基准 = **前 10 根（不含当日）**，不足 10 根不出突破标签；前 10 日高低点区间结构**含当日**；成交额 5/20 日均额、10 根方向（OLS 斜率符号）。
- **输出**：`series`（默认最近 10 根，`--tail 0` 全量）每点含 `trade_date`/`open`/`high`/`low`/`close`/`amount`/`body`/`body_pct_of_range`/`upper_shadow_pct_of_range`/`lower_shadow_pct_of_range`/`direction`/`tags`/`engulfing`/`consecutive`/`breakout`/`breakout_basis`/`prior_range_position_pct`/`range10`/`amount_chg_pct`/`amount_avg5`/`amount_avg20`/`amount_ratio_5_20`；顶层另有 `latest`（末根同形）、`multi_pattern`（末根吞没/连阳连阴/突破/区间结构）、`amount`（10 根成交额序列 + `direction_10` + `slope10`）、`rule_version`/`windows`/`thresholds`/`disclosures` 与既有披露透传。
- **标签词表**：`阳线`/`阴线`、`十字星`、`大实体`、`长上影`/`长下影`、`看涨吞没`/`看跌吞没`（相邻两根、颜色相反、当日实体完全覆盖前日实体且实体严格更大）、`连阳`/`连阴`、`前10日区间上破`/`前10日区间下破`；允许多标签。
- **边界**：全幅 `≤ 0`（一字/无波幅）时所有占比为 `null` 且不出几何标签（不除零）；前序高低点重合时 `prior_range_position_pct` 为 `null`；首根无基准；`prior_range_position_pct` 可 >100 或 <0（突破日），与前 10 日区间位置（含当日）不是同一口径，不得混用；输入不足 20 根时 `amount_avg20`/`amount_ratio_5_20` 为 `null` 并在 `disclosures.degraded` 披露，**不阻断** 10 根 K 线形态。
- **使用方法**：`--indicator price_action [--tail 10]`。只解释确定性标签与基准数值，不写买卖建议或概率。

### volatility_state — 波动状态、MACD 状态与触发（#338，规则版本 `proposal.1`）

- **输入**：标准 `query_daily_qfq` 单标的 `rows`。**至少 39 根**有效行（BOLL 20 根 + 带宽 20 点分位基线），否则 `insufficient_data`（exit 0）。固定口径，改变窗口/阈值的 CLI 参数一律 exit 2。
- **计算**（`windows`/`thresholds`/`rule_version` 原样回显）：BOLL(20,2) 与 MACD(12,26,9) 复用既有口径（`DIF`/`DEA`/`BAR=(DIF−DEA)×2`，`bar` 字段为本地 BAR 口径，不与 TA-Lib 未乘 2 的 hist 混比）；新增 Wilder ATR(14)：`TR=max(high-low,|high-prev_close|,|low-prev_close|)`，首根无前收的 TR 不入样，首 ATR = `TR[1..14]` 均值（index 14），之后 RMA `alpha=1/14`；`%b=(close-lower)/(upper-lower)`、`BandWidth=(upper-lower)/mid`，**均为标准比值、不乘 100**；`atr_pct=atr/close*100`。BandWidth 与 ATR/close 各用最近 20 个有效指标点算 `pct_rank`（`≤当前/有效数×100`，沿用既有 `pct_rank` 口径，并列全部计入）：`≤20` 压缩、`≥80` 扩张，其余中性；**恒定 20 点窗口的状态固定为 neutral，不把并列 100 分位误报为扩张**。背景：`5 日均额/20 日均额 ≤ 0.8` 为额缩；带宽+ATR 均压缩且额缩 → `compressed`；带宽+ATR 均处扩张分位且各自 10 根方向均为上升 → `expanding`，否则 `neutral`。MACD 状态：最近 3 根内（含当根）相邻两点严格交叉 + 当根 DIF 零轴符号 → `bull_continuation`/`rebound`/`pullback`/`bear_continuation`，无新交叉时 `bias=neutral` 只给排列/零轴。
- **触发（基准一律不含当日）**：收盘 > 前 10 日最高价或前一日 `upper`（空头对称：前 10 日最低价 / 前一日 `lower`）、当根阳（阴）实体 ≥ T-1 ATR、当根 `amount` ≥ 此前 20 日均额 ×1.5（不含当日）、BandWidth 与 ATR 均较前日上升，全部满足才给 `upside`/`downside`，否则 `null`；仅当 T-5..T-1 出现过 `compressed` 才 `compressed_trigger=true`（独立披露 `compressed_prior5`）。
- **输出**：`series`（默认最近 10 根）每点含 `close`、`boll_mid`/`boll_upper`/`boll_lower`/`percent_b`/`bandwidth`/`bandwidth_pct_rank`/`bandwidth_state`/`bandwidth_direction_10`、`atr14`/`atr_pct`/`atr_pct_rank`/`atr_pct_state`/`atr_pct_direction_10`、`amount_avg5`/`amount_avg20`/`amount_ratio_5_20`/`amount_contracted`/`amount_direction_10`、`background`、`dif`/`dea`/`bar`/`macd_bias`/`macd_cross_type`/`macd_cross_bars_since`、`trigger_direction`、`compressed_prior5`；顶层另有 `latest`（`boll`/`atr`/`background`/`macd`/`trigger`/`confirmation`、`close`、`trade_date`）、`rule_version`/`windows`/`thresholds`/`disclosures` 与既有披露透传。
- **确认/失效**：`latest.confirmation` 评估**前一根**触发在本根的 `confirmed`（收盘仍在被突破的最紧基准外）/`failed`（收回区间内），无前一根触发或基准不足时 `result=null` 并给 `reason`，不伪造。
- **边界**：BOLL 前 19 点、ATR 前 14 点为 `null`；`%b` 与 BandWidth 零分母为 `null`；`bandwidth_pct_rank` 自 index 38、`atr_pct_rank` 自 index 33 起非 null（20 点基线不足不缩短窗口，对应状态为 `null`）；前日 ATR 为 0、此前均额为 0、指标缺失与历史不足分别给明确 `reason`，不混写；`compressed` 只描述**波动收缩，方向未知**，带宽/ATR/成交额共振不是三份独立证据；DIF 绝对值为价格量纲，不跨标的比较；不输出胜率、概率或买卖建议。
- **使用方法**：`--indicator volatility_state [--tail 10]`。

> 新增指标不得改变既有指标的契约（输出结构、边界规则、退出码）。

## 测试

```bash
python -m pytest skills/indicator-tools/tests/ -v
```

含已知数据集数值 fixture、边界规则（null 头部）、数据不足语义（exit 0 + required/available 长度）、参数错误退出码（exit 2）、无数据库行为断言。
