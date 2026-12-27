# limitpool CLI 手册：三池采集（同花顺官方 REST，issue #120/#269/#271）+ 强势股库内自算

`qstock-scheduler limitpool` 是 zt_pool（涨停/跌停/炸板三池）与
strong_stocks 的固定采集入口（spec #111 交付形态：一次开发、可重复运行、
可挂定时任务）。承载决策：历史承载见 `docs/adr/0012`，三池换源同花顺官方
数据服务（fuyao REST）与池内价格口径见 `docs/adr/0024`。

> 职责时点（2026-12-16 #238）：CLI 是市场数据与 schema 的固定写入口；MCP 已固定 14 工具、只做查询（ADR 0022），原 MCP 写工具 `fetch_board_snapshot` 已退出。

## 适用场景

- 每日盘后采集三池 + 自算强势股（收盘后批 `close` 已内联同一逻辑；本命令
  只跑这两个 section，适合单独补跑/巡检）。
- `--probe` 探测同花顺官方数据服务可达性与凭证（单次最小请求，不落库不触库）。
- `--start D1 --end D2` 三池**区间历史回补**（issue #290）：逐交易日串行、只补缺的、
  可断点续跑，见下文同名小节。
- **不适用于**：盘中刷新（当日该池已有行即跳过上游）；回补超出官方「今日 −1 年」
  滚动窗口的日期（ADR 0024）——窗口外上游无源，请求失败照实记 error 台账。
- **三池均已接线上线**（#269 涨停 / #271 跌停与炸板）：zt/dt/zb 各走自己的官方端点、**各自独立
  成败**——成功的池照常整日整池替换，失败的池报进 `partial_error`；只有本次需抓的池
  **全部**失败时 `zt_pool` 段才按 error 上报（连接级全败 → `upstream_unreachable` 触发
  核心 section 中止线）。
- **「每日一次」守卫已细化到池级**（issue #290）：判据是**当日该池在 `zt_pool` 是否已有行**，
  不再看台账 ok/empty 行——某池已有行即跳过上游、**不覆盖既有行**；三池均有行 = 整日跳过；
  当日已有 ok 台账行但个别池无行时，只对**缺失池**重抓（洞不再被守卫拦死）。

## 执行命令

```bash
export PG_DSN=postgresql://localhost/qstock        # 业务库连接串（ADR 0002）
export HITHINK_FINANCE_API_KEY=...                 # 或写进仓库根 .env，见下

# 每日盘后：三池抓取落库（3 个上游请求）+ strong_stocks 库内自算
qstock-scheduler limitpool --date 20261023

# 官方服务与凭证探测：单次最小请求（page=1&size=1），不落库
qstock-scheduler limitpool --probe
```

- `--date` 缺省当日；非交易日执行产出 empty 台账（正常语义）。
- **建议执行时机**：19:30 之后——#215 起 strong_stocks 复用固定 qfq 派生核心，
  需要 stock_daily_qfq 的 60 交易日窗口与 zt_pool 近 10 日完整台账；pending 与混合隔离只阻断新高分支，多次涨停分支只依赖 zt_pool。
  pending 与含 `3` 窗口只阻断新高分支，多次涨停分支仍只依赖 zt_pool。必需输入不完整时按
  no_data_for_date 跳过（非故障），补齐固定口径输入后重跑即可。
- 退出码：0 = 全部成功（含 empty 无数据）；1 = 任一段失败（含配置错误与限流致命，
  如缺 `HITHINK_FINANCE_API_KEY`、上游 `2003`、`daily_limited`）；2 = 参数错误。

## 区间历史回补 `--start/--end`（issue #290）

**适用场景**：`zt_pool` 三池历史出现缺口时成批补齐（源只有官方「今日 −1 年」滚动
窗口，ADR 0024）。与 `--date`（单日采集，含 strong_stocks 自算）和 `--probe`（探活）
**互斥**；单次只跑 `zt_pool` 段，**不写 `strong_stocks`**（历史强势股重放走
`derived-replay` 固定入口）。

```bash
export PG_DSN=postgresql://localhost/qstock
export HITHINK_FINANCE_API_KEY=...

# 先确认服务与 Key 可达（单次最小请求 page=1&size=1，不落库）
qstock-scheduler limitpool --probe

# 闭区间回补：逐交易日串行；断点续跑 = 重跑同一条命令
qstock-scheduler limitpool --start 20251219 --end 20261218
```

- **只补缺的**：逐交易日逐池判断——某池当日已有行即跳过上游、**不覆盖既有行**；
  三池均有行 = 整日跳过（零上游请求）；当日已有 ok 台账行但个别池无行时只补缺失池。
  **断点续跑不需要额外状态**：失败日/缺池日没有行，重跑同一条命令即从缺口继续。
  已知边界：上游确认「当日该池 0 家」的池落不出行，与「未采集」在行数上不可区分，
  下次运行仍会重抓该池（不伪造空标记）。
- **请求节奏**：全程串行（一日跑完才进下一日）、无并发；相邻请求最短间隔沿用适配器
  现值 **0.5 秒**（未验证缺省，待验证）；预计请求数上限 ≈ 缺失交易日数 × 3 池 + 重试；
  本入口不叠加同源重试（限流/网络两份退避预算在适配器内，见上一节）。
- **熔断**：**连续 3 个交易日**都因连接级失败（`error_kind=upstream_unreachable`，即
  请求未获得任何 HTTP 响应）→ 停止本轮、不再打余下交易日，输出 `aborted`
  （`reason=consecutive_connection_failures`、`last_trade_date`、`remaining_days`）。
  收到响应（成功 / 部分成功 / 非连接级失败）即重置计数；整日跳过既不计入也不重置。
- **失败日**写原因台账（`collection_log` error 行：`section='zt_pool'`、`error_kind`、
  `detail` 逐源摘要）并在逐日结果里带 `error`/`error_kind`，不静默丢日。
- **注意：非连接级失败不熔断**。`daily_limited`（今日额度已上限）、`2003`、缺 Key
  这类「收到响应」的失败按日各发请求、各记 error 台账，不会触发 3 日熔断。真跑前先
  `--probe`；见到这类失败应停手（收窄 `--end` 或修好配置/次日再跑），不要连续空跑整窗。
- **输出**（单个 JSON，`job=limitpool`、`mode=backfill`）：`status`、`start`、`end`、
  `trading_days`（窗口内交易日数）、`visited_days`、`attempted_days`（发过上游请求的
  日数）、`skipped_days`（整日跳过日数）、`failed_days`、`rows_written`、
  `consecutive_failure_limit`、`days`（逐日：`trade_date`、`status`
  `ok|skipped|error`、`rows`（当日三池总行数）、`written_rows`、`requested_pools`、
  `fetched_pools`、`skipped_pools` + 失败原因），熔断时另有 `aborted`。
- **退出码**：0 = 窗口内每个交易日都走完且无失败日；1 = 有失败日或被熔断中止（含区间
  非法、区间内无交易日、参数冲突）。
- **重跑（断点续跑/续跑补缺口）**：重复执行同一条命令，已落库的日与池自动跳过、零覆盖。
- **回滚**：以执行前的库备份恢复为准（`docs/restore-acceptance-cli.md` 的
  `restore-backup` / `restore-verify` 固定入口）。若只需撤销本次回补**新增**的日期，
  按执行前记录的既有日期清单把它们排除后逐日删除（业务库动手前先备份，勿徒手改库）：

```sql
-- 仅删本次回补窗口内「原本无行」的日期；既有日期按执行前清单核对后排除
DELETE FROM zt_pool
 WHERE trade_date BETWEEN '20251219' AND '20261218'
   AND trade_date NOT IN ('...既有日期...');
-- collection_log 是 append-only 审计表（ADR 0007）：不删行，按 trade_date/section 查询即可还原经过
```

- 本入口**不提供按日强制重抓**：已有行的池按设计不覆盖。旧源/混源历史错误行的统一修复走独立固定入口 `qstock-scheduler zt-pool-repair --start --end --backup-dir [--dry-run]`（issue #435 / ADR 0035 §6，手册 `docs/zt-pool-repair-cli.md`）：显式 repair 入口绕开每日一次守卫、逐日整日整池原子替换并写前逐日备份可还原；本命令仍只补缺的、不覆盖既有行。
- **生产执行纪律**（AGENTS.md）：运行前记录目标库、窗口、当前最大交易日、预计请求数、
  写入表（`zt_pool` + `collection_log`）与备份/恢复方式；执行留 stdout 与工件；完工后
  逐日对账（三池行数 vs 台账）并确认既有日期不回归。

## 凭证与 `.env`（issue #269）

- `HITHINK_FINANCE_API_KEY` 由环境变量提供，或由最小 `.env` 加载器
  （`qstock_core/runtime/env_file.py`，只用标准库、不引新依赖）从**仓库根 `.env`** 读入：
  从当前工作目录逐级向上找到含 `pyproject.toml` 的目录，读其下 `.env`。
- `QSTOCK_ENV_FILE=/path/to/file` 可显式指定文件（该文件缺失不算错）。
- **环境变量永远优先**：只补尚未设置的键；缺 `.env` 文件也不算错。
- 缺 key 或上游 `2003`（无权限/Key 无效）视为**配置错误**：`zt_pool` 属核心 section，
  整次采集报错、**不写任何行**、不静默跳过、不回退旧源。

## 采集节奏与限流（未验证缺省，待验证）

- 官方文档**写明限流机制却未公布数值**（2026-12-19 复核 `docs/api/README.md`）：
  触发秒限额或日限额时 REST 返回 HTTP 429 + `code=4001`，`message` 分两支——
  `rate_limited`（请求过快，降低频率并退避重试）与 `daily_limited`（今日额度已达上限，
  **停止自动重试、明日再试**）；`1xxx`/`2xxx` 属调用方可修复错误，不应无条件重试。
- 本仓库采用**串行、低频的未验证缺省**（2026-12-19 决策，见 ADR 0024）：相邻请求最短
  间隔 **0.5 秒**、**全程无并发**；秒限额数值、日额度数值、并发上限与窗口**保持
  「待验证」**，不得写成已验证结论。
- **请求失败按官方错误处理逻辑处理**（2026-12-19 决策）：`1xxx`/`2xxx` 属调用方可修复
  错误、不无条件重试；**网络错误与 `5xxx` 在有界次数内退避重试**。落地成两份**互相
  独立**的预算，单页请求最坏 `1 + 3 + 3 = 7` 次：
  * **限流预算** `(1,2,4)` 秒、最多 3 次重试：`code=4001` 的 `rate_limited`，以及
    `message` 缺失/未知（官方「遇到其他限流提示时，请降低并发量并稍后重试」）。
  * **网络预算** `(1,2,4)` 秒、最多 3 次重试：传输层异常（TLS/超时/连接/URLError）、
    非 JSON 信封的 HTTP 错误、HTTP 200 而响应体非 JSON，以及 `5000..5999` 服务端异常
    （网络错误与 5xxx 共用这一份预算）。
  * **立即致命不重试**：`daily_limited`（今日额度已上限，官方明示停止自动重试、明日
    再试）、`2003` 配置错误、其余 `1xxx`/`2xxx`、其它未知业务码（含 HTTP 非 200 而
    `code=0`）。退避耗尽后按 error 记台账，允许修复后当日重跑。
- 这条口径是**实测逼出来的修订**：2026-12-19 在 `qstock_test` 真采上一周涨停池时撞到
  一次传输层 TLS EOF（`[SSL: UNEXPECTED_EOF_WHILE_READING]`），当时按「网络错误不重试」直接失败、
  单日采集要人工重跑；随后改为照官方逻辑给网络/5xxx 一份有界预算。
- 「每日一次」守卫（#290 起判据 = 当日该池在 `zt_pool` 是否已有行）：已有行的池跳过上游
  请求、不覆盖既有行；当日已有 ok 台账行但个别池无行时只补缺失池；三池均有行 = 整日跳过。
  失败（error）不在守卫之列，失败的池本来没有行，下次运行自然仍在缺失池里。
- `--probe` 只打**一次**最小请求（`page=1&size=1`，不带 `date_ms`，由服务端回退当前
  自然日；**不参与**上面两套重试），
  返回 `reachable`/`banned`/`detail`；fuyao 无 IP 封禁语义，`banned` 恒 false，缺 key、
  限流、业务错或传输错均 `reachable=false` 且 exit 1。
- 旧 dataapi 封禁探测语义（HTTP 403 / forbidden 页 → upstream_unreachable）已不在
  zt_pool 生产路径上；`ths_adapter` 的封禁判定仍服务 lhb 历史主采。

## 写入语义（ADR 0024）

- 按 `(trade_date, pool_type)` **整日整池原子替换**（事务内 `DELETE` + `INSERT`，
  `repository.replace_zt_pool_day`），取代按键 upsert：换源前后少几只票不会留下幽灵行。
  本轮只对**无行**的池执行这一步（#290 行级守卫）：已有行的池不进上游、不被替换/覆盖。
- 边界：`rows is None`（本次该池未取到/上游异常）**保留旧行**；确认的空池 → 删空该日该池。
- 当日落库总行数记在台账 `rows`（含既有行）；`--date` 与 `--start/--end` 走同一写入路径。
- 只在交易日收盘后采集一次定为当日事实；盘中不写 `zt_pool`。
- 池内价格是**交易日当日未复权原始价**（ADR 0024）：与 `stock_daily_raw` 同口径、
  可与之对账；**不得与 `stock_daily_qfq`（前复权读模型）比较或据其派生**。

## 字段映射（三池，22 列；#270 加 6 列）

以同花顺为准，**上游不给的列一律 NULL 不伪造**：

| 库列 | zt（涨停池） | dt（跌停池） | zb（炸板池） |
| --- | --- | --- | --- |
| `stock_code` / `stock_name` | `ticker` / `name` | 同 | 同 |
| `latest_price` | `last_price`（元，未复权原值） | 同 | 同 |
| `change_percent` | `price_change_ratio_pct`（百分数原值直传） | 同 | 同 |
| `limit_up_time` | `limit_up_time` | `first_limit_time` | `first_seal_time`（实测有、官方文档未列） |
| `last_limit_time` | NULL（涨停池只有单一 `limit_up_time`） | `last_limit_time` | `last_seal_time` |
| `consecutive_boards` | `continue_day_cnt` | NULL | NULL |
| `sealed_amount` | `seal_money` 元 ÷ 10000 → 万元 | NULL | NULL |
| `max_sealed_amount` | `max_seal_money` 元 ÷ 10000 → 万元 | NULL | NULL |
| `continue_day_text` | `continue_day_text`（`首板`/`5天4板`） | NULL | NULL |
| `is_st` / `is_new` | `is_st` / `is_new`（布尔；保留 `false`，不猜不补） | NULL | NULL |
| `turnover_rate` | NULL（涨停池接口无换手率字段） | `turnover_ratio_pct` | `turnover_ratio_pct` |
| `reason_type` | `limit_up_reason`（上游 `null`/空 → NULL） | NULL | NULL |
| `zb_info` | NULL | NULL | `open_times` → 文本 |
| `amount` | NULL | NULL | `turnover` 元 ÷ 10000 → 万元 |

- 时间一律 `HH:MM` → 库内 `HHMMSS`（如 `09:34` → `093400`）：`limit_up_time` 三池取**首封**，`last_limit_time` 取末次（zt 无源）。
- 三池都**没有源**的列：`zt_price`（涨停价）、`limit_up_type`（板型：一字板/换手板）、`volume`、
  `industry`、`dt_price`——恒 NULL 不伪造（旧源曾给的板型与旧炸板池的 `zt_price` 不再有来源）。
- 有源但分池的列：`is_st`/`is_new`/`max_sealed_amount`/`continue_day_text` 只有 zt；
  `turnover_rate`/`last_limit_time` 只有 dt/zb。
- **ST 口径**：官方池**含 ST**（2026-12-19 对账 20261218：zt 57 vs 旧源 50 差 7 只全为 ST、dt 20 vs 12
  差 8 只全为 ST、zb 17=17）。dt/zb 不返 `is_st`，不靠名称猜，家数与炸板率按官方口径解释。
- `turnover` 单位文档未写，按实测与自洽推为元（仍标「待官方确认」）；`first_seal_time`/`last_seal_time`
  官方字段表未列、实测存在。

## 数据库变更脚本与回滚（AGENTS.md 数据库纪律）

迁移脚本 `src/qstock_cli/sql/017_zt_pool_ths_columns.sql`（幂等，
ADD COLUMN IF NOT EXISTS）：zt_pool 加 `sealed_amount`（封单额，万元，
ADR 0006）与 `reason_type`（涨停原因题材）两列。schema 初始化与迁移只经
CLI（轻量初始化 `qstock-scheduler init`，其他现役 CLI 固定入口保留自身幂等
schema 保障；本表迁移也可手工执行该 SQL）应用于现库；自 #237 起
MCP 任意工具都不再隐式执行 `ensure_schema`，不能依赖工具调用自动建表；
手工执行亦可重复运行：

```bash
psql "$PG_DSN" -f src/qstock_cli/sql/017_zt_pool_ths_columns.sql
```

回滚（幂等，可重复执行）：

```sql
ALTER TABLE zt_pool DROP COLUMN IF EXISTS sealed_amount;
ALTER TABLE zt_pool DROP COLUMN IF EXISTS reason_type;
```

注意：回滚仅在新列无消费方（limit-up-analysis 龙头点评/归因）后执行；
`ZT_POOL_FIELDS` 含两列时旧代码写库会因列缺失报错，回滚须与代码版本配套。

第二份迁移脚本（issue #270，ADR 0024）：`src/qstock_cli/sql/025_zt_pool_fuyao_columns.sql`，幂等加
`is_st`、`is_new`、`max_sealed_amount`（万元）、`turnover_rate`、`continue_day_text`、`last_limit_time`
六列承接同花顺三池接口字段。执行与回滚：

```bash
psql "$PG_DSN" -f src/qstock_cli/sql/025_zt_pool_fuyao_columns.sql
```

```sql
ALTER TABLE zt_pool DROP COLUMN IF EXISTS is_st;
ALTER TABLE zt_pool DROP COLUMN IF EXISTS is_new;
ALTER TABLE zt_pool DROP COLUMN IF EXISTS max_sealed_amount;
ALTER TABLE zt_pool DROP COLUMN IF EXISTS turnover_rate;
ALTER TABLE zt_pool DROP COLUMN IF EXISTS continue_day_text;
ALTER TABLE zt_pool DROP COLUMN IF EXISTS last_limit_time;
```

空库一次性安装用 `scripts/qstock_schema.sql`（#270 已按 22 列 schema 重生成）。

## 定时任务示例（launchd/cron，用户自行安装）

```cron
# 每日 19:35（盘后：官方池数据就绪 + 个股日线 T+0 已入库）
35 19 * * 1-5  /path/to/venv/bin/qstock-scheduler limitpool >> /path/to/log/limitpool.log 2>&1
```

非交易日触发产生 empty 台账行（正常语义）。调度安装样例另见
`docs/scheduler-launchd.md`。
