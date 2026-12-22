# auction-opportunity CLI 手册：集合竞价个股机会（fuyao，issue #341）

`qstock-scheduler auction-opportunity` 是 `auction_opportunity`（**集合竞价个股机会**）
的固定采集入口；`close` 每日批的 `auction_opportunity` 段走同一核心
（`tools_opportunity.fetch_auction_opportunity`）。规格来源：Spec #309 簇 B 续；拍板
2026-12-21 grilling；改判记录见 [ADR 0032](adr/0032-auction-opportunity-o3-verbatim.md)。

> 术语：**集合竞价个股机会**（上游叙述）。不得叫「竞价机会」「异动股」「异动列表」；
> 与 `abnormal_monitor`（**严重异动 / 重点监控**）是两回事，**禁止互称**。

## 适用场景

- **每个交易日 `close` 每日批自动采一次**（`auction_opportunity` 段）。
- **手工重采/冒烟**：`qstock-scheduler auction-opportunity`（无参数 = 当日）。
- **历史回补（issue #360，用户 2026-12-22 决策）**：`--date D` 单日 / `--start D --end D`
  区间，按本地交易日历逐日串行落库、已成功日跳过（`--force` 重跑）。
- **不适用于**：上游解读面（`explain` 是数字串阈值形态，不是解读文本，原样落）。

## 执行命令

```bash
export PG_DSN=postgresql://localhost/qstock
export HITHINK_FINANCE_API_KEY=...   # 或仓库根 .env

qstock-scheduler auction-opportunity
```

- 端点：`GET /api/a-share/special-data/auction-stock-opportunities?date=YYYY-MM-DD&page=N&size=20`
  （`size` 上限 20，串行翻到 `pagination.has_next=false`）。
- **请求成本：约 42 请求/轮**（单日 840 条 ÷ 20，用户 2026-12-21 决策接受，不做截断）。
  **不是已验证结论**：日额度/秒限额未公布，实现保持串行、最短间隔 0.5 秒、网络/限流
  两份 `(1,2,4)` 重试预算、任一页失败即停整轮、`daily_limited` 立即停轮不重试；台账
  `detail` 与 CLI 输出披露 `requests=N`、`rows_fetched`、`written`、`upstream_total`、
  `duplicates`。
- 退出码：0 = ok（含空 `empty_kind=no_data_for_date`）或 `planned_absent`；1 = error /
  参数错；2 = argparse 错。
- 写路径显式 `ensure_schema`（ADR 0022）。

## 历史回补（issue #360，用户 2026-12-22 决策）

上游同一端点支持历史日期（2026-12-22 单轮探针：`date=2026-06-02` → `mode=history`、
`total=1136`；`date=2026-01-05` → `total=958`，**历史日体量大于当日 840** →
单日约 48–57 页；`special-data/auction-opportunity-dates` 返回 243 个日期的**一年滚动
窗口**，2026 年 234 个交易日全在窗口内）。本票新增入口：

```bash
# 单日历史
qstock-scheduler auction-opportunity --date 20260602
# 区间回补（闭区间，不得晚于今天）
qstock-scheduler auction-opportunity --start 20260101 --end 20261221
# 重跑已成功日（平时跳过；业务键 upsert 幂等）
qstock-scheduler auction-opportunity --start 20260101 --end 20261221 --force
```

- **日期轴 = 本地交易日历**（`is_trading_day`）：非交易日不进列表、零请求；`--date` 落在
  非交易日 → `trading_days=0`、零请求、不落台账（`planned_absent` 是当日采集的语义）。
  **不消费 `auction-opportunity-dates`**（避免上游回显漂移，本地日历是唯一判据）。
- **历史日不走 09:25 定盘点门**：该门只约束「当日的 `stage=final` 能不能读」，历史日早已
  定盘；只保留交易日历 + 未来日期拒收（`--end` 晚于今天 → 参数错，零请求）。
- **断点续跑**：台账 `already_collected(conn, day, 'auction_opportunity')`（该日已有
  `ok`/`empty` 行）→ **跳过**，输出 `skipped_day_count` / `skipped_days`
  （最多列 50 个）。`--force` 重跑同一天：业务键 upsert 幂等，不产生重复行。
- **熔断**：单日失败记进 `failures` 并继续下一日；`daily_limited` / 配置错误（缺 Key、
  上游 `2003`）**立即停轮**，或连续 3 个交易日失败熔断停轮 → `stopped_reason`，
  退出码 1。
- **请求数**：每个交易日独立翻页（`requests` = 本轮回补实际页数之和），历史日 ≈ 48–57
  请求/日（当日 ≈ 42）——一年 234 个交易日 ≈ **1.1–1.3 万请求**，日额度/秒限额仍
  **待验证**；实现保持串行、最短间隔 0.5 秒、重试预算与熔断不变。
- 输出（`mode=backfill` / `mode=history`）：`start`/`end`/`trading_days`/
  `processed_days`/`empty_days`/`skipped_day_count`/`skipped_days`/`failed_day_count`/
  `failures`/`rows`/`requests`/`stopped_reason`/`disclosure`。
  退出码：0 = 无失败且未熔断；1 = 有失败或熔断 / 参数错。

## 时点门与 `planned_absent`

沿用集合竞价同族门槛（发请求**之前**判）：非交易日或交易日 09:25 前 → 不请求、不落行，
只落一行占位台账（`status='planned_absent'`、`section='auction_opportunity'`、`rows=0`），
退出码 0。

## 写入语义

- 业务键 `(trade_date, thscode, warn_type, warn_timestamp)`（UNIQUE）：
  `trade_date` 取**信封** `trade_date` 的 `YYYY-MM-DD` 去连字符（缺失/非法、与请求日不符
  → 拒收不落库）；`warn_timestamp` 落毫秒原值。
- 同键重跑 upsert 覆盖上游最新值、**不删旧行**；新键追加；同批同键重复 last-wins 并计数
  披露（`duplicates=N`，不静默丢行）。
- **`thscode` 缺失/空白（issue #374，用户 2026-12-22 决策 B）**：上游历史行 `thscode=null`
  但 `ticker` 6 位齐全（实测 `2026-01-05` 2/20 行 `603007`/`600730`、`2026-07-01` 1/20）；
  此时按 `qstock_core.domain.codes.market_of(ticker)` 推导后缀（`6*→SH`、`0*/3*→SZ`、
  `920/4/8→BJ`，thscode 保留 ticker 原值 + 后缀）落库，**计数披露** `derived_thscode=N`
  （台账 detail + CLI 输出 + 适配器返回）；`ticker` 不可判市场（空/非 6 位/`9*` `2*` 等）
  或 `warn_type`/`warn_timestamp` 缺失 → 仍**整批拒绝**（业务键无法成立，不伪造）。
- 业务键缺/非法 → **整批拒绝**（零落行，台账记 `batch_reject:`）。
- 口径：上游归类 = O3 → `warn_type`/`warn_name`/`grade`/`explain`/`related_block`
  **逐字落库、不二次分类、不翻译**。
- 单位（ADR 0006/0008）：`bid_amount`/`previous_amount` 元 ÷10000 → 万元；
  `bid_volume`/`previous_volume` 股；`bid_change_ratio` 比率原值（不是百分数）；`bid_price` 元。

## 字段映射（`auction_opportunity` = `AUCTION_OPPORTUNITY_FIELDS` 15 + `trade_date` + `source` + `created_at`）

| 库列 | 上游字段 | 说明 |
| --- | --- | --- |
| `trade_date` | 信封 `trade_date` | `yyyymmdd`（去连字符；业务键） |
| `thscode` | `thscode`（缺失时由 `ticker` 推导，见上） | 业务键；规范大写 `600519.SH` |
| `ticker`/`name` | 同名 | 原值 |
| `warn_type` | `warn_type` | 枚举码（数字串，业务键），逐字 |
| `warn_name` | `warn_name` | 上游中文名，逐字不翻译 |
| `warn_timestamp` | `warn_timestamp` | 毫秒原值（业务键） |
| `bid_price` | `bid_price` | 元 |
| `bid_change_ratio` | `bid_change_ratio` | 比率原值 |
| `bid_amount` / `previous_amount` | 同名 | 元 ÷10000 → 万元 |
| `bid_volume` / `previous_volume` | 同名 | 股 |
| `explain` | `explain` | 数字串阈值形态（不是解读文本），原样 |
| `grade` | `grade` | `"0"/"2"/"4"` 字符串，原样 |
| `related_block` | `related_block` | 原值（样本全 null → NULL） |

缺失 / `null` / `-` / 空串 → NULL 不补造。

## 读面

`query_board_data("auction_opportunity", trade_date=?, code=<thscode>)`（只读白名单；
不改 MCP 工具数 14）。

## 数据库变更脚本与回滚

```bash
psql "$PG_DSN" -f src/qstock_cli/sql/033_auction_opportunity.sql   # 幂等
```
回滚：`DROP TABLE IF EXISTS auction_opportunity;`（先备份）。新库由
`scripts/qstock_schema.sql`（已按 33 表重生成）或 `qstock-scheduler init` 建表。

## 探针记录（2026-12-21，单轮样本）

- `auction-stock-opportunities?date=2026-12-21&page=1&size=20` → `code=0`，
  `mode=real_time`、`total=840`、`trade_date=2026-12-21`；历史日 `total=824`；
- `auction-opportunity-dates` → 242 个交易日（滚动一年），本票不消费；
- 20/20 行 `bid_price × bid_volume == bid_amount`；`explain` 20 行里 4 行非 null 且为数字串；
  `related_block` 20 行全 null。
