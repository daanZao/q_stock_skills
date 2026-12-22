# ipo-calendar CLI 手册：A 股打新日历（fuyao `ipo/calendar-list`，issue #332 / Spec #309 D7）

`qstock-scheduler ipo-calendar` 是 `ipo_calendar`（A 股打新日历）的固定采集入口。
口径与写入决策见 `docs/database-dictionary.md` §4.5（表语义、日期轴、单位与获取边界）
与 Spec [#309](https://github.com/daanZao/q_stock_skills/issues/309) 簇 E / D7 拍板。

> 职责时点（#238/#332）：CLI 是市场数据与 schema 的固定写入口；**本轮只 CLI 可查**，
> 不加 MCP 工具（新增工具要改 ADR 0022 的固定工具数，另立票）。MCP 受限只读角色按
> `scripts/mcp_pg_role.sql` 白名单放行 `SELECT`、无写权限。

## 适用场景

- **每日采一份此刻的 A 股打新日历**：同花顺官方 fuyao `GET /api/a-share/ipo/calendar-list`
  的 2 market（`sh_sz` 沪深 / `bj` 北交所）× 3 status（`upcoming` 即将申购 /
  `subscribable` 可申购 / `awaiting_listing` 待上市）= **6 组**，串行、每日一次。
- **按天采即积累；过去的新股日历不可回补**：上游只提供「此刻」的日历（没有日期 /
  区间参数），所以本命令**没有日期参数**、也**不尝试历史回补**——没跑过的日子永远没有
  行，已采的行只能靠备份恢复保住（`restore-backup` / `restore-verify`）。
- **不适用于**：打新策略 / 评分 / 中签率（上游没有，也不该伪造）、港股打新
  （`hk-share/ipo/*`，用户已明确排除）、落任何推算字段（如「预计上市涨幅」）。

## 执行命令

```bash
export PG_DSN=postgresql://localhost/qstock        # 业务库连接串（ADR 0002）
export HITHINK_FINANCE_API_KEY=...                 # 或写进仓库根 .env，见 limitpool-cli.md

# 固定 6 组、无参数；每日一次
qstock-scheduler ipo-calendar
```

- 无参数：market / status 不做 CLI 可选子集（轮次固定 6 组，采集成本极低）；写路径显式
  `ensure_schema`（ADR 0022），存量库也可先手工执行幂等迁移 SQL。
- 退出码：0 = 采集成功（含 6 组皆空 `empty_kind=no_data_for_date`，语义正常）；1 = 6 组
  **全部**失败或配置错误（缺 `HITHINK_FINANCE_API_KEY`、上游 `2003`、`daily_limited`）；
  2 = 参数错误（argparse）。
- 输出：stderr 日志、stdout 单行结构化 JSON。

```json
{
  "job": "ipo-calendar",
  "mode": "daily",
  "status": "ok",
  "tool": "fetch_ipo_calendar",
  "params": {
    "markets": ["sh_sz", "bj"],
    "statuses": ["upcoming", "subscribable", "awaiting_listing"]
  },
  "collect_date": "20261220",
  "source": "fuyao",
  "rows": 4,
  "groups": {
    "sh_sz/upcoming": {"status": "ok", "rows": 1},
    "sh_sz/subscribable": {"status": "ok", "rows": 0},
    "sh_sz/awaiting_listing": {"status": "ok", "rows": 2},
    "bj/upcoming": {"status": "ok", "rows": 1},
    "bj/subscribable": {"status": "ok", "rows": 0},
    "bj/awaiting_listing": {"status": "ok", "rows": 0}
  }
}
```

（`rows` 是 6 组 upsert 的业务键行数之和（含更新）；有组失败时带 `partial_error`，6 组全败
时 `status="error"` 并带 `error` / `error_kind` / `attempted_sources`，连接级全败另带
`retry_advice`；配置错误 / `daily_limited` 停轮时未发请求的组为
`{"status": "skipped", "reason": "..."}`。）

## 幂等语义与写入

- 业务键 `(market, thscode, subscription_date)`：**同一只票在 3 个阶段查询里会重复返回**
  （`upcoming` → `subscribable` → `awaiting_listing`）→ 每组成功后即
  `repository.upsert_ipo_calendar`（`ON CONFLICT (market, thscode, subscription_date)
  DO UPDATE`）。**重复跑一轮不产生重复行**，第二轮只是原地更新既有行（`id` 不变、
  `created_at` 不变）。
- `status` **只作列**：记最近一次采集到该行时的阶段查询原值（后采覆盖前采；一轮内按
  `upcoming → subscribable → awaiting_listing` 顺序发请求，故最终值是该票本轮最靠后的
  阶段）。事实列（`ticker`/`name`/`subscription_code`/`listing_date`/`issue_price`）同样
  取**最近一次观测到的上游原值**：上游最新观测给 `null` 就写 NULL（不保留旧值、不补造）。
- **不做任何整日删除**（与 `hotpool` 的整日整榜替换不同）：某组本次为空（`item: []`）时
  不删不写、既有日历行原样保留——`subscription_date` 是事实键，日历是积累型事实表。
- 同组内业务键重复行 last-wins 去重；落库 `market`/`status` 一律取查询入参（响应
  `data.market`/`data.status` 有回显但与入参不符 → 拒收该组）。
- **6 组各自独立成败**：成功组照常落库，失败组报进 `partial_error`；只有 6 组**全部**
  失败才按 error 上报（连接级全败 → `error_kind="upstream_unreachable"` +
  `retry_advice`）。
- **配置错误与额度上限立即停轮**：缺 `HITHINK_FINANCE_API_KEY` 或上游 `2003`
  （`FuyaoConfigError`，内核明示「不发后续请求、不写任何行」）与 `daily_limited`
  （`FuyaoDailyLimitError`，官方明示「停止自动重试、明日再试」）都会**立即停止本轮**，
  后续组不再发请求、记 `skipped`；配置错误不写任何行、不回退。
- 业务键 `thscode`/`subscription_date` 缺失、或日期形态不可解（非 `yyyy-MM-dd`/
  `yyyymmdd`）→ **整组拒绝**（不伪造键、不静默当「未确定」）。响应缺 `data` 或
  `data.item` → 该组报错，不静默当空组。
- 台账 section `ipo_calendar`（`collection_log.trade_date` 记**执行时刻的上海自然日**，
  非交易日也照常采；`rows` = 本轮 upsert 的业务键行数）：`rows > 0` 为 ok、6 组皆空为
  empty + `no_data_for_date`、全败为 error；`detail` 记逐组 `rows`、`partial_error`
  摘要与停轮时未发请求的组清单。

## 字段映射（`ipo_calendar` 12 列 = `IPO_CALENDAR_FIELDS` 9 列 + `source` + `id` + `created_at`）

| 库列 | 上游 | 说明 |
| --- | --- | --- |
| `market` | 查询入参 | `sh_sz`（沪深）/ `bj`（北交所）；落库一律取入参 |
| `thscode` | `thscode` | 上游原值（`301698.SZ` / `920316.BJ`）；**业务键**；缺/空白 → 整组拒绝 |
| `ticker` | `ticker` | 6 位代码；缺/空白 → NULL |
| `name` | `name` | 上游展示名原值（不过滤 ST、不规范化） |
| `subscription_code` | `subscription_code` | 申购代码（**可与 `ticker` 不同**，实测 `688815.SH` 为 `787815`）；缺/空白 → NULL |
| `subscription_date` | `subscription_date` | `yyyy-MM-dd` → `yyyymmdd`；**日期主轴 + 业务键**；缺/非法 → 整组拒绝 |
| `listing_date` | `listing_date` | `yyyy-MM-dd` → `yyyymmdd`；上游 `null`（未确定）→ NULL，**不补造**；非法形态 → 报错 |
| `issue_price` | `issue_price` | 发行价，**单位「元」** |
| `status` | 查询入参 | `upcoming` / `subscribable` / `awaiting_listing`；最近一次观测到的阶段 |
| `source` | 入参源名 | 恒 `'fuyao'`（列默认值同为 `'fuyao'`） |

- **`issue_price` 单位是「元」**——它是**发行价、是价格不是金额**，**ADR 0006 的万元
  约定不适用**，映射层**不 ÷10000**、不做任何换算（实测值 `28.08` / `88.7` 原样落
  `numeric`）。本表没有成交额 / 成交量 / 换手率之类的量额列。
- `thscode`、`ticker`、`subscription_code` 三者互不等价：业务键用上游原值 `thscode`，
  `subscription_code` 是申购代码（可与代码不同，勿相互推导）。
- 上游不给的字段（中签率 / 上市涨幅等）**不落列、不伪造**。

## 采集节奏与限流（未验证缺省，待验证）

- 复用 ADR 0024 的**未验证缺省**（2026-12-19 用户决策）：请求串行、全程无并发、相邻
  请求最短间隔 **0.5 秒**（6 组之间同样守间隔）；单次执行请求数固定 = 2 market × 3
  status = **6**（单组单次请求即全量，**无分页**、无 `date_ms`）。
- 失败分派同三池：限流预算 `(1,2,4)` 秒最多 3 次重试（`code=4001` 的 `rate_limited`
  与缺失/未知 `message`）；网络预算 `(1,2,4)` 秒最多 3 次重试（传输层异常、非 JSON
  信封的 HTTP 错误、HTTP 200 非 JSON 响应体、`5000..5999`）；`daily_limited`（今日
  额度已上限，停止自动重试）、`2003`、其余 `1xxx`/`2xxx` 立即致命不重试。
- 官方只公布 429+`4001` 与 `rate_limited`/`daily_limited` 语义、**不公布任何数值**；
  打新日历与三池/热榜共用同一账户额度是推断（未实测），秒限额/日额度/并发上限与窗口
  保持「待验证」，不得写成已验证结论。
- 探测 fuyao 接口与 Key 不在本命令：用 `qstock-scheduler limitpool --probe`（同一服务、
  同一 Key）。

## 数据库变更脚本与回滚（AGENTS.md 数据库纪律）

- 新库：`scripts/qstock_schema.sql`（已按 35 表重生成）或 `qstock-scheduler init`。
- 存量库迁移（幂等，`CREATE TABLE/INDEX IF NOT EXISTS`）：

```bash
psql "$PG_DSN" -f src/qstock_cli/sql/030_ipo_calendar.sql
```

- 回滚：`DROP TABLE IF EXISTS ipo_calendar;`（回滚后旧代码仍可运行，新代码写库会报错，
  须与代码版本配套）。
- 存量库手工迁移不写业务数据；首次真实采集只写 `ipo_calendar` 与 `collection_log` 各
  若干行，目标库、窗口与上游请求数（= 6）应在执行记录中写清（AGENTS.md 生产执行纪律）。

## 真实采集证据（2026-12-20，仅隔离测试库 `qstock_test_309_332`，未写 `qstock_prod`）

- 归档实证前先做的**字段形状单样本探针**（2026-12-20 13:36–13:40 CST）：3 次串行请求
  （`sh_sz/upcoming`、`bj/upcoming`、`sh_sz/awaiting_listing`，间隔 1.5 s），HTTP 200
  全部 `code=0`；响应 `data = {market, status, item[]}`，`item[]` 恒 7 字段且 `thscode`
  恒有值，`subscription_date` 为 `yyyy-MM-dd`，`listing_date`/`issue_price` 未确定时为
  `null`（`awaiting_listing` 两条样本给出 `issue_price` 28.08 / 88.7），`data.market`/
  `data.status` 回显查询参数。
- **完整一轮 + 重复一轮（幂等）**：`PG_DSN=postgresql://localhost/qstock_test_309_332
  qstock-scheduler ipo-calendar` 于 13:55:06 与 13:55:34 CST 各执行一次，每次 6 个上游
  请求（串行、相邻请求 ≥0.5 s）、均 `exit 0`：
  - 两次输出一致：`status=ok`、`rows=4`，逐组 `sh_sz/upcoming=1`、
    `sh_sz/subscribable=0`、`sh_sz/awaiting_listing=2`、`bj/upcoming=1`、
    `bj/subscribable=0`、`bj/awaiting_listing=0`；
  - `ipo_calendar` 表最终 **4 行**（`id` 1..4，`created_at` 全落在**第一轮** 13:55:08–13:55:27
    窗口，第二轮只原地更新 → `重复业务键组数 = 0`）：`301698.SZ`（sh_sz，申购日 20261222，
    `issue_price`/`listing_date` 皆 NULL，`status=upcoming`）、`301639.SZ`（sh_sz，20261210，
    `issue_price=28.08`，`listing_date` NULL，`status=awaiting_listing`）、`688815.SH`
    （sh_sz，`subscription_code=787815` ≠ `ticker`，20261216，`issue_price=88.7`，
    `status=awaiting_listing`）、`920316.BJ`（bj，20261223，皆 NULL，`status=upcoming`）；
    全部 `source='fuyao'`；
  - `collection_log` 新增 **2 行**（id 1/2，`trade_date=20261220`、section=`ipo_calendar`、
    `status=ok`、`source=fuyao`、`rows=4`、`detail` 逐组记 6 个 `rows=`）。
- **样本条件与边界**：单轮 + 单样本只代表当次（2026-12-20 周六 13:55 CST），**不外推**
  上游稳定性、限流额度或全市场体量（每组行数随申购排期逐日变化；本轮 `subscribable`
  两组为空属正常语义）；限流数值与长期安全性仍「待验证」。本轮**未做历史回补**（深度
  未写、上游无日期参数）。

## 定时任务示例（launchd/cron，用户自行安装）

```cron
# 每交易日 09:10 采一份此刻的打新日历（非交易日触发也会照常采，语义为「此刻的日历」）
10 9 * * 1-5  /path/to/venv/bin/qstock-scheduler ipo-calendar >> /path/to/log/ipo-calendar.log 2>&1
```

本命令无「每日一次守卫」：同日重跑只做幂等 upsert（不产生重复行），台账逐次 append-only
留痕。调度安装样例另见 `docs/scheduler-launchd.md`。
