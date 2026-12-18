# 2026-12-18 申万 trend 上游实测：深度收缩、缺日与发布延迟（#261）

## 结论摘要

1. `trend` 接口当前对 801770 返回 **3,096 条**、首日 **2014-02-21**、末日 2026-12-17；2026-12-09 的官方回补工件（#223）曾拿到 1999-12-30 起的全历史（`qstock_prod` `market_boards` 现存 570,130 条，最小交易日 19991230）。**上游历史深度收缩**。
2. `trend` 当前缺 `2026-12-02`、`2026-12-07`（801770 与 801010 均缺；801010 另缺 `2026-12-04`）。这两日库内已有行（来自 #223 工件），**现在从 trend 重抓不回来**。
3. `trend` 对 2026-12-10 的发布晚于 D+1 深夜：2026-12-11 23:41 以窗口 `20261210~20261210` 回补时 155 板全 `empty`（`collection_log` 台账），2026-12-18 同接口可得该日行。
4. 本窗口（20261208~20261216）**不缺**：两指数实测均含五个空白交易日行。

## 样本与请求条件

- 日期：2026-12-18（东八区），本机 macOS，`.venv` 内 `qstock_mcp.adapters.sw_adapter.SwSResearchAdapter`。
- 接口：`GET https://www.swsresearch.com/institute-sw/api/index_publish/trend/?swindexcode=<code>&period=DAY`（`data` 为逐日数组，含 `bargaindate/closeindex/markup/hike/bargainsum/bargainamount`）。
- 请求条件：串行，适配器缺省 `DEFAULT_REQUEST_INTERVAL_S=0.4`（≤2 req/s）、`urlopen(timeout=60)`；当天共 5 次 GET（801770 窗口 20261201~20261218、801010 与 801770 窗口 20261125~20261218、801770 原始 payload 首尾各 1 次核对）。
- 样本范围：**仅 2 个一级指数（801770 通信、801010 农林牧渔）**，非全 155 板；单日单次观测。
- 写库：0（无 INSERT/UPDATE/DELETE，只读查询与 GET）。

## 观测 1：历史深度收缩（已证实）

| 观测日 | 来源 | 801770 首条 | 条数 |
| --- | --- | --- | --- |
| 2026-12-09 | `files/sw-official-backfill-223*.json` 工件 / `qstock_prod` 落库行（最小交易日 19991230，570,130 条） | 1999 起 | 全历史 |
| 2026-12-18 | 本次实测原始 payload（无重复日期，映射无丢失） | `2014-02-21` | 3,096 |

影响：`qstock-scheduler backfill --source sw` 默认窗口仍从 `19990101` 起（`tools_backfill.SW_BACKFILL_DEFAULT_START`），但**现在只能补到 2014-02-21 之后的行**；「全量重跑」不再是重刷/修复早期历史的手段（upsert 语义下不会删除已有行，故不会破坏存量，但也不能补齐）。
原因（上游是否按滚动窗口限长、是否临时性）**待验证**。

## 观测 2：trend 缺日（已证实，样本 2 指数）

窗口 20261125~20261218 内各指数 trend 实际返回的交易日：

- 801770 通信：`1125 1126 1127 1130 1201 1203 1204 1208 1209 1210 1211 1214 1215 1216 1217`
- 801010 农林牧渔：`1125 1126 1127 1130 1201 1203 1208 1209 1210 1211 1214 1215 1216 1217`

即 trend 缺 `2026-12-02`（两指数）、`2026-12-07`（两指数）、`2026-12-04`（仅 801010）。
同期 `stock_daily_qfq` 的交易日历含 12/02、12/04、12/07，且 `qstock_prod.market_boards` 这三天各有 155 行（来自 #223 工件）。

假设与排除：原始 payload 逐日核对，日期无重复、`markup/hike/bargainsum` 正常，`_yyyymmdd` 解析无丢行 → 不是映射层丢日。
是否全 155 板、是否上游修订缺口：**待验证**（本次只取 2 指数）。

## 观测 3：发布延迟（单次样本，不推断长期）

- 2026-12-11 23:41 `backfill --source sw --start 20261210 --end 20261210`：155 个板块全部 `status='empty'`、`rows=0`、`fetch_source=swsresearch`（抓取成功但窗口内 0 行），台账留在 `qstock_prod.collection_log`。
- 2026-12-18：同接口 801770、801010 均返回 `2026-12-10` 行。
- 结论：至少这一次，trend 的发布晚于 D+1 深夜；文档此前把 trend 概称为「T+1」不够精确。具体发布时点待更多样本。

## 对文档的修正

- `src/qstock_mcp/adapters/sw_adapter.py` 模块 docstring：trend 描述由「单指数全历史（1999 起，T+1）」改为实测口径 + 日期条件。
- `src/qstock_mcp/adapters/_sw_board.py::map_sw_trend_rows` docstring 与 `src/qstock_mcp/tools_backfill.py::SW_BACKFILL_DEFAULT_START` 注释同步。
- `docs/sw-boards-cli.md`：历史深度与「不回补已缺日」的约束说明。
- 本次未改任何代码逻辑、限速、超时、熔断参数，也未补数（补数在 #258）。

## 待验证

1. 155 板是否一致缺 20261202/20261207，以及是否还有其它更早的 trend 缺口。
2. 上游深度收缩是否为长期行为（是否每指数一致、是否继续收缩）。
3. trend 发布时点分布（多日、多时点采样）。
