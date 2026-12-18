# 申万官网板块节缺口演练（#216）

数据源：`qstock_test_qfq` 只读核验，零上游请求、零数据库写入；不调用 `query_sw_board_daily`，不生成自算序列，不落库复盘结论。数值证据见 `files/skill-consumer-migration-216_20261126_20261204/summary.json`。

## 场景 A：当日 current 缺失

- 核验日期：20261210。
- `query_board_data("market_boards", trade_date="20261210")`：`count=0`。
- 报告行为：板块轮动节整节披露缺口，不填替代数值；`data_gaps` 记录表、日期与台账归因；总论不写板块主线方向，其余就绪章节照常出报。boards 若为 `status=error`，仍走故障中止而非本降级。

## 场景 B：历史 trend 缺日

- 核验日期：20261117。
- `query_board_data("market_boards", trade_date="20261117")`：`count=0`。
- 报告行为：逐日列出 trend 缺口；若当日 current 可用，当日栏仍可出数；含该缺日的行业 5/10 日栏标“—”，不得跳过缺日凑窗口，不得转自算或拼接其他序列。

## 场景 C：官网 current/trend 可用

| 日期 | 正式 basis | 行数 | 表内 source | 消费方式 |
| --- | --- | ---: | --- | --- |
| 20261209 | official_current | 155 | NULL | 当日官网 current 截面 |
| 20261204 | official_trend | 155 | swsresearch | 历史官网 trend 行 |

官网未提供的涨跌平家数、成分覆盖和停牌统计不设栏目，不从研究/诊断自算补入，也不列为官网字段缺口。
