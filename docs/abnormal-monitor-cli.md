# abnormal-monitor CLI 手册：同花顺异动监控在监记录（fuyao `abnormal-monitor-list`，issue #330 / Spec #309 D4）

`qstock-scheduler abnormal-monitor [--state current|history]` 是 `abnormal_monitor`（异动监控在监
记录）的固定采集入口。语义 = **交易所认定 + 平台归类（同花顺）= O1/O3 混合**：`monitor_type`/
`monitor_label` 逐字保留、不二次分类。票面与拍板见 [#330](https://github.com/daanZao/q_stock_skills/issues/330)
（Spec #309 簇 C 的 C1、D4 拍板：#310）。

> 职责时点（#238/#330）：CLI 是市场数据与 schema 的固定写入口；MCP 固定 14 工具、只做查询，
> `abnormal_monitor` **暂无 MCP 查询面**（消费方另立票）。

## 适用场景

- **日频跑一次当前在监记录**：`--state current`（缺省），落 `abnormal_monitor`。
- **历史回补**：`--state history`，串行分页翻到 `pagination.has_next=false` 为止（D4 拍板目标是
  补一年；**实测单轮取到的最早监控起始日为 20230309**，见下方「实测历史深度结论」）。
- **不适用于**：异动原因/解读（`anomaly-analysis-*`，O4；D5 已拍不抓不落库）、对 `monitor_label`
  做二次分类（不猜、不改写上游标签语义）、按日期回填某一天「当天在监名单」（端点只给在监记录行，
  没有按日的截面参数）。

## 执行命令

```bash
export PG_DSN=postgresql://localhost/qstock          # 业务库连接串（ADR 0002）
export HITHINK_FINANCE_API_KEY=...                   # 或写进仓库根 .env，见 limitpool-cli.md

# 默认：当前在监记录（日频 1 次；实测 1 个请求 = 1 页）
qstock-scheduler abnormal-monitor

# 历史回补：串行翻到 pagination.has_next=false（实测 26 页）
qstock-scheduler abnormal-monitor --state history
```

- `--state`：`current`（缺省）| `history`；非法值由 argparse 以退出码 2 拒绝（服务端同样会在
  发请求前以结构化错误拒绝）。
- 退出码：0 = 采集成功（含上游确认空列表 `empty_kind=no_data_for_date`，语义正常）；1 = 抓取
  失败或配置错误（缺 `HITHINK_FINANCE_API_KEY`、上游 `2003`、`daily_limited`）；2 = 参数错误。
- 输出：stderr 日志、stdout 单行结构化 JSON。

```json
{
  "job": "abnormal-monitor",
  "mode": "current",
  "status": "ok",
  "tool": "fetch_abnormal_monitor",
  "params": {"state": "current"},
  "state": "current",
  "source": "fuyao",
  "fetch_date": "20261220",
  "rows": 13,
  "rows_fetched": 13,
  "pages": 1,
  "upstream_total": 13,
  "coverage": {"earliest_start_date": "20261209", "latest_start_date": "20261221"},
  "note": "这是当时能取到的记录，不是完整历史全集（上游 pagination.total 可为 null，不作完整集合；覆盖起点以实际翻到 has_next=false 的结果为准）"
}
```

（`rows` = 本轮写入/更新的行数，`rows_fetched` = 上游返回行数；`--state history` 时
`pages=26`、`coverage.earliest_start_date="20230309"`。失败时 `status="error"` 并带 `error` /
`error_kind`，连接级全败另带 `retry_advice` 与 `attempted_sources`。）

## 读方口径：**`pagination.total` 可为 `null`，不当完整集合**

- 上游 `data.pagination.total` 不保证有值（**可为 `null`**）；本 CLI **不把 `total` 当完整集合**，
  串行翻页的唯一依据是 `pagination.has_next`，翻到 `false` 才停。`has_next` 非布尔、或
  `data`/`data.item`/`data.pagination` 缺失 → 报错（无法确认取全，不静默当空、不静默截断）。
- 因此落库内容是**「当时能取到的记录」**，**不是完整历史全集**：上游没有日期参数，任一时刻返回的
  都只是「此刻这个端点给到的记录集」。任何读方（含未来 MCP 工具）在引用本表时都必须写明这一点，
  **不得宣称「我们有一年/全历史」**。
- 台账 `detail` 固定记 `state=… pages=… rows_fetched=… written=… coverage=最早..最晚
  upstream_total=…|null`，即「请求页数 + 实际覆盖起点 + 上游 total（可 null）」都可审计。

## 语义与写入

- **业务键** `(thscode, monitor_start_date, monitor_type)`：同一票可有多段监控区间（实测
  `600537.SH` 多个起始日），同一区间也可同时有两个 `monitor_type`（实测 `688066.SH`
  20261201–20261214 同时有 type=1 与 type=2）；`end_date` 同日可多段，故不在键内。
- **写入按业务键 upsert（`repository.upsert_abnormal_monitor_rows`），不删除任何行**：异动监控
  行是在监记录，同一业务键在多次执行间指同一事实——只更新 `stock_name`/`end_date`/
  `monitor_label`/`source`（区间结束日会从 NULL 补成具体日期、名称会变、平台标签可能改写），
  **上游撤下某条记录不删库内旧行**（保留「当时能取到的记录」）。重复执行幂等，不产生重复行。
  同轮内同业务键重复行 last-wins 去重（上游脏数据防御）。
- **无每日一次守卫**：重跑幂等，日频可任意重试；`--state current` 与 `--state history` 共用同一
  张表与同一业务键空间，重叠记录 upsert 成一行。
- **三态错误契约**（ADR 0007）：`rows>0` → 台账 `ok`；上游确认空列表 → `empty` +
  `no_data_for_date`；抓取/业务失败 → `error`（连接级全败聚合 `upstream_unreachable`）。
  缺 Key 或上游 `2003` 为**配置错误**：不发请求、不写任何行、不回退旧源。
- 台账 section `abnormal_monitor`，`collection_log.trade_date` 记**抓取日**的上海自然日
  （本表无交易日轴列；抓取日可能是非交易日）。
- 写路径显式 `ensure_schema`（ADR 0022）：存量库也可直接手工执行幂等迁移 SQL。

## 字段映射（`abnormal_monitor` 10 列 = `ABNORMAL_MONITOR_FIELDS` 7 列 + `id` + `created_at`）

| 库列 | 上游字段 | 说明 |
| --- | --- | --- |
| `thscode` | `thscode` | **上游原值**（带交易所后缀，如 `603778.SH`）；**不剥后缀、不换算 `stock_code`**；样本含可转债（`123270.SZ`）；上游 `null` 原样 NULL 不补造 |
| `stock_name` | `name` | 原值；上游 `null` 原样 NULL **不补造**（实测 138/770 行为 NULL） |
| `monitor_start_date` | `start_date_ms` | 毫秒戳按 `Asia/Shanghai` 折算 `yyyymmdd`；**业务键**，缺失/非法整轮拒绝（不伪造日期轴） |
| `end_date` | `end_date_ms` | 同法折算；上游 `null` → NULL 不补造；可跨自然年（实测最晚 `20270104`） |
| `monitor_type` | `monitor_type` | **上游原始业务类型码（整数）逐字保留、不二次分类**；缺失整轮拒绝（业务键） |
| `monitor_label` | `monitor_label` | **上游标签文本原样落库**，不改写语义（实测样本恒「严重异动」） |
| `source` | 常量 | 恒 `'fuyao'` |

- 实测 `monitor_type` 取值 `1`/`2`（本样本 `monitor_label` 都是「严重异动」）；票面提到的
  「`1`/`2`=严重异动，其它=重点监控」是**平台归类口径**，本表**只存不判**——字典与读方文档都不得
  把它当交易所事实，也不得在 SQL 里把 type 翻译成结论。
- 无源列不造：上游没有价格/成交量/成交额/异动原因字段，本表也没有这些列。
- 本表**没有单位换算**（上游不给价格/量/额字段）。

## 采集节奏与限流（未验证缺省，待验证）

- 复用 ADR 0024 的**未验证缺省**（2026-12-19 用户决策）：请求串行、全程无并发、相邻请求最短间隔
  **0.5 秒**（分页之间同样守间隔）；单次执行请求数 = 该 state 翻到 `has_next=false` 的页数
  （实测 `current` 1 页、`history` 26 页）。分页上限 `ABNORMAL_MONITOR_MAX_PAGES=60`
  （60×30=1800 行），超限报错不静默截断。
- 失败分派同三池：限流预算 `(1,2,4)` 秒最多 3 次重试（`code=4001` 的 `rate_limited` 与缺失/
  未知 `message`）；网络预算 `(1,2,4)` 秒最多 3 次重试（传输层异常、非 JSON 信封的 HTTP 错误、
  HTTP 200 非 JSON 响应体、`5000..5999`）；`daily_limited`（今日额度已上限，停止自动重试）、
  `2003`、其余 `1xxx`/`2xxx` 立即致命不重试。
- 官方只公布 429+`4001` 与 `rate_limited`/`daily_limited` 语义、**不公布任何数值**；本接口与
  三池/热榜共用同一账户额度是推断（未实测），秒限额/日额度/并发上限与窗口保持「待验证」，
  **不得写成已验证结论**。
- `--probe` 不在本命令：探测 fuyao 接口与 Key 用 `qstock-scheduler limitpool --probe`（同一
  Key、同一服务）。

## 实测历史深度结论（待验证项的当前证据，单轮样本）

**样本条件**：2026-12-20 13:52:42–13:54:44 CST（周日，非交易日），`qstock-scheduler
abnormal-monitor` 与 `--state history` 两次执行，打真实上游
`GET /api/a-share/special-data/abnormal-monitor-list`，串行、相邻请求 ≥0.5 秒、`size=30`（官方
上限 1..30）；落库目标为一次性隔离测试库 `qstock_test_309_330_run`（非 `qstock_prod`），上游
请求数 1 + 26 = 27。

| 项 | `state=current` | `state=history` |
| --- | --- | --- |
| 请求页数 | 1 | 26 |
| 上游 `pagination.total` | 13 | 757 |
| 实取/写入行数 | 13 | 757 |
| `monitor_start_date` 覆盖 | 20261209 – 20261221 | **20230309** – 20261207 |
| 耗时（含 0.5 秒间隔） | 5 s | 112 s（含 1 次网络重试） |
| 失败 | 0 | 1（page=5 `SSL handshake timed out`，1.0 s 退避后第 1 次重试成功） |

**结论（仅此单轮样本，不外推）**：

- `state=history` 翻到 `has_next=false` 共 26 页、757 条，**最早 `monitor_start_date` 为
  `20230309`**（最旧一行 `688555.SH` 20230309–20230322 / type=1，`name` 为 null）；**因此 D4
  的「补一年」目标在 2026-12-20 这次执行中被实际覆盖到约 3.7 年前**，实际可取深度是
  「端点此刻给到的全部记录」而非固定窗口——**上游是否持续保留这么多年、是否会随时间截断仍是待验证
  项**；不得把「约 3.7 年」写成永久结论。
- 两轮合计 770 行（13 current + 757 history，**两轮无重叠**）、570 个不同 `thscode`、138 行
  `stock_name IS NULL`、12 行可转债（`thscode` 以 `11`/`12` 开头如 `128085.SZ`）、`monitor_type`
  1:634 / 2:136、`monitor_label` 全为「严重异动」、`end_date` 范围 `20230322`–`20270104`。
- 台账 2 行（id 1/2，`trade_date=20261220`、section `abnormal_monitor`、status `ok`、source
  `fuyao`、rows 13/757，`detail` 分别为 `state=current pages=1 rows_fetched=13 written=13
  coverage=20261209..20261221 upstream_total=13` 与 `state=history pages=26 rows_fetched=757
  written=757 coverage=20230309..20261207 upstream_total=757`）。
- DDL 仅新建 `abnormal_monitor` 表/序列/索引（public 表 23→24）。
- 单轮样本只代表当次，**不外推上游稳定性、限流额度、长期保留年限或全量可用性**；限流参数保持
  「待验证」。**本轮未向 `qstock_prod` 写入任何行**（该库首次真实采集由操作者按本手册独立执行）。

## 数据库变更脚本与回滚（AGENTS.md 数据库纪律）

- 新库：`scripts/qstock_schema.sql`（已按 32 表重生成）或 `qstock-scheduler init`。
- 存量库迁移（幂等，`CREATE TABLE/INDEX IF NOT EXISTS`）：

```bash
psql "$PG_DSN" -f src/qstock_cli/sql/028_abnormal_monitor.sql
```

- 回滚：`DROP TABLE IF EXISTS abnormal_monitor;`（**会丢已采记录**——本表是「当时能取到的记录」，
  上游无法按任意时刻重建过去取到的全集，生产回滚前先备份）。
- 只读角色：`qstock_mcp` 白名单已含 `abnormal_monitor`（只 `SELECT`，见 `docs/mcp-pg-role.md`）。
