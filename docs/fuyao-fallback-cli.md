# fuyao 灾备显式开关操作手册（`--fallback fuyao`）

来源：Spec [#300](https://github.com/daanZao/q_stock_skills/issues/300) D1/D6、
ADR 0026 §5（B 级灾备只走显式开关）、实施票 [#314](https://github.com/daanZao/q_stock_skills/issues/314)。

**默认关闭**：不传 `--fallback fuyao` 时行为与现役完全一致、零 fuyao 请求；
**不进任何 `default_*_adapters()` 自动链**（`_with_fallback` 链里没有它，也不许加，
ADR 0026 §5.3）。参数名与取值风格与既有 `qstock-scheduler lhb --fallback ths` 一致，
值域**只有** `fuyao`。

> **本次交付（#314）零真实上游请求**：限流参数沿用 ADR 0024 的**未验证缺省**
> （串行、最短间隔 0.5 秒、限流与网络各 `(1,2,4)` 秒最多 3 次重试、`daily_limited`/
> `2003`/其余 `1xxx`/`2xxx` 立即致命不重试），官方文档**一个数值都没公布**（V1）。
> 下文所有端点与字段口径标「待验证」的部分不得当成已验证结论。

## 1. 作用面白名单（只有这三面，白名单外一律不降级）

| 作用面 | 命令（实际入口） | 触发条件 | 硬边界 |
| --- | --- | --- | --- |
| `index_daily` | `qstock-scheduler index --codes .. --start .. --end .. --fallback fuyao`（`tools_index.fetch_index_backfill(fallback="fuyao")`） | 主源链（腾讯 → baostock）**全败**、且目标区间起点在「查询基准日向前滚动 5 个自然年」下界内 | 窗口外**不降级只报错**（不发请求、不返回部分行）；行写 `source='fuyao'`；`amplitude`/`change_percent`/`change_amount`/`turnover_rate` 上游无源 → 恒 NULL 并披露 |
| `market_indices` | `qstock-scheduler close --sections indices --fallback fuyao`（`tools_board.fetch_board_snapshot(fallback="fuyao")`） | 主源链（腾讯 → 新浪）**全败**（close 下含网络全败与逐源日期证明全败） | 仅 `indices` section；降级行 `volume_ratio = NULL` 并在响应与台账同时披露；`trade_date` 取**本地交易日历**；本表无 `source` 列 → 每次降级写一行 `collection_log` 归因；仅当日已收盘目标可降级（ADR 0031：close 盘中/非交易日被收盘门禁拒，显式历史日期禁用 fuyao 降级并披露；close indices 当日及已收盘历史均逐源验证 `trade_date`，fuyao 不替代历史证明） |
| `stock_qfq_event` 事后旁证 | `qstock-scheduler qfq-event-witness --codes 600519 --start .. --end .. --fallback fuyao` | 显式 `--fallback fuyao` 才执行 | **只输出比对结果**：不写 `stock_qfq_event` 行、不参与重锚、不写任何表 |

**不包含**（ADR 0026 §5.2）：`stock_daily_raw`（六列缺口与停牌无行未解，D1 另票）、
`stock_daily_qfq`（差额法 ≠ 乘数法）、`market_snapshot`、`market_boards`、
龙虎榜席位明细。**不做自动降级**：开关不进 `close` 每日批默认行为、不进 launchd
样例、不进 skill 的自动补采路径——只能由操作者显式加参数触发。

## 2. 逐面用法

### 2.1 `index_daily`（滚动 5 年窗口内）

```bash
# 腾讯→baostock 全挂时，用 fuyao 补近 5 年内的指数日线（行标 source='fuyao'）
qstock-scheduler index --codes 000300 --start 20261201 --end 20261218 --fallback fuyao

# 越界（早于下界）不会降级，只报错：
qstock-scheduler index --codes 000300 --start 20200101 --end 20261218 --fallback fuyao
```

窗口判定在**适配层之前**本地做（`qstock_cli/fuyao_fallback.py`：
`index_daily_window_floor` / `index_daily_window_state`）：下界 = 查询基准日
（Asia/Shanghai）向前滚动 5 个自然年的同日（示例：查询日 2026-12-20 → 20261220 下界
20211220）。`start` 早于下界即整段拒绝，**不发请求、不返回部分行**——不靠上游
`code=1003` 兜底（V7 只做过 1 只指数 2 次请求的单轮样本：越界报 1003、不是静默截断；
窗口内 6 根 bar 与库内腾讯行 OHLC 0 差异；边界逐日行为仍**待验证**）。

证据基：#302 字段级对拍报告 `docs/research/2026-12-20-fuyao-field-parity-302.md` §3（越界
`1003` 不是截断、窗口内 6 根 bar 与库内 0 差异、`thscode` 必须带后缀）与
`docs/research/2026-12-19-ths-fuyao-source-triage.md` §3.2。

`thscode` 走**显式白名单**（`fuyao_adapter.INDEX_THSCODES`，9 大指数）：
`000300` → `000300.SH`。白名单外代码（自定义指数等）**不降级、只报错**——
`000001` 既是指数也是平安银行，不做前缀猜（#302 §4.3）。

响应与台账披露（`index_daily` 每指数条目 + `collection_log.detail`）：

```
fuyao_degrade=index_daily source=fuyao window: floor=20211022 baseline=20261022
in_window=true(20261201~20261218) missing_fields=amplitude,change_percent,change_amount,turnover_rate
```

### 2.2 `market_indices`（当日 9 大指数截面）

```bash
# 腾讯→新浪全挂时，用 fuyao 取当日 9 大指数截面（只跑 indices 段）
qstock-scheduler close --sections indices --fallback fuyao
```

- 降级行 `volume_ratio = NULL`（上游无源），**响应与台账同时披露**——
  否则 SEPA 的量比列会静默变缺（不要填 0，也不要拿别的字段凑）；
- 行 `trade_date` 取**本地交易日历**（`dates.last_closed_trading_day`）：
  fuyao 快照 `data.timestamp` 是响应时刻，不是行情日期；
- `market_indices` **无 `source` 列**：归因只看本次降级写下的那一行
  `collection_log`（`section='indices'`、`source='fuyao'`、detail 记降级面/缺失字段/
  `trade_date` 为本地日历判定）——不得从单条台账反推整表来源（字典 §2.2）；
- 指数 `index_name` 取本地白名单常量（上游指数快照不带名称字段），披露里注明；
- 实时 section 的历史日期防线不解除：`--date` 指向历史日期仍整段拒绝，零降级。

### 2.3 `stock_qfq_event` 事后旁证（只读）

```bash
# 只输出比对结果，不写任何表
qstock-scheduler qfq-event-witness --codes 600519 --start 20261201 --end 20261220 --fallback fuyao
```

输出逐 code：`db_event_dates`（库内 `stock_qfq_event.ex_date`）、`fuyao_event_dates`、
`matched_dates`、`missing_in_db`（**疑似漏登记**，需人工核对）、`only_in_db`
（库内有、fuyao 无：可能是口径/窗口差异或重锚行无事件账依据）。

**硬边界**：不写 `stock_qfq_event` 行（该表行语义是「已登记并参与重锚」，写进去会
污染重锚幂等判据，ADR 0021）、不参与重锚、不碰 `stock_daily_qfq`、不写台账。
两侧**不是同一事实**：库内为 baostock `foreAdjustFactor` 乘数法派生，fuyao 只给
`ex_date` + `dividend_per_share`/`per_share_bonus`（无 `event_type`/`record_date`/
`adjust_factor`）→ 只比「同期有无事件」。

## 3. 错误契约（ADR 0007 三态 + ADR 0026 §5.4）

| 情形 | `error_kind` | 说明 |
| --- | --- | --- |
| 主源成功 | — | **不请求 fuyao**；逐源明细照常列主源 |
| 主源全败 + 窗口内 + fuyao 成功 | — | 成功 + 降级披露（降级面、窗口判定、缺失字段） |
| 主源全败 + **窗口外** | 主源失败的三态 | 不发请求、不返回部分行，detail 写「窗口外不降级/未向 fuyao 发请求」 |
| fuyao **连接级**失败（网络/5xxx 预算用尽） | `upstream_unreachable` + `retry_advice` | 单次尝试（适配器内部预算已用尽），工具层不叠加 `_with_fallback` 重试 |
| fuyao **收到响应但失败**（业务码 1003、响应结构不符等） | `fetch_failed` | detail 保留 fuyao 侧原文 |
| `daily_limited` / 重试用尽的 `rate_limited` / `2003`（含缺 Key） | `fetch_failed` | **致命**：不重试、不给行、不伪造成功，detail 注明原因 |
| fuyao 正常但目标区间/目标日无数据 | 非失败 | 响应 `status=empty` + `empty_kind=no_data_for_date` |

请求纪律：显式降级是一次人工动作——**每面各发一次请求**，不叠
`_with_fallback` 的自动重试预算；fuyao 不占 baostock 租约与日预算（ADR 0019）；
`daily_limited` 会吃当天额度并连带共用同一把 `HITHINK_FINANCE_API_KEY` 的
`zt_pool`/`hot_pool`，因此不放自动链（ADR 0026 §5.3）。

## 4. 回滚与还原

- 开关关闭即回到现役链路（默认状态），无需回滚动作；
- `index_daily` 降级行带 `source='fuyao'`，可用
  `qstock-scheduler index --verify` 看 `sources` 是否含 `fuyao`；
- 需要撤销某段降级行时按业务键还原：

```sql
-- 仅示意：先核对范围，再在事务内执行（生产库变更须走可还原工件，AGENTS.md 数据库纪律）
DELETE FROM index_daily WHERE source = 'fuyao' AND trade_date BETWEEN '20261201' AND '20261218';
```

- `market_indices` 无 `source` 列：撤销降级行须结合当次 `collection_log`
  （`section='indices'`、`source='fuyao'`）的 `trade_date` 与区间判断，逐日核对后
  再删；`stock_qfq_event` 旁证不写行，无需还原。

## 5. 未验证项（措辞纪律）

本开关的限流/额度/窗口边界行为全部沿用**未验证缺省**与「待验证」措辞：
V1 限流秒限额/日额度/并发、V7 指数 5 年窗口下界逐日行为、指数快照端点逐字段名与
复权事件端点路径前缀（#314 零真实请求）。任何「已真实验证」的说法都不得出现，
单轮样本不外推。
