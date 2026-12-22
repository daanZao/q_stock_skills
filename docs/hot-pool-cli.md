# hotpool CLI 手册：同花顺热榜当日快照（fuyao 当前榜，issue #292 / ADR 0025）

`qstock-scheduler hotpool` 是 `hot_pool`（同花顺热榜快照）的固定采集入口。快照口径与
写入决策见 `docs/adr/0025-hot-pool-snapshot-at-collection-time.md`；接口一手调研见
`docs/research/2026-12-19-ths-hot-list-fuyao-api.md`。

> 职责时点（#238/#292）：CLI 是市场数据与 schema 的固定写入口；MCP 固定 14 工具、只做
> 查询，`hot_pool` 暂无 MCP 查询面（消费方另立票）。

## 适用场景

- **每日按执行时刻保存一份当前热榜**：「热股榜」（`hot-stock-list`）与「飙升榜」
  （`skyrocket-list`），`period=day`、`limit=100`，单次取全（两端点都无分页）。
- 需要记录「执行这一刻的榜」（突发新闻会让热榜在盘中和日间变化）：快照日期 =
  执行时刻的上海自然日，**同日重跑用最新执行时刻的榜单覆盖当日快照**（没有每日一次
  守卫，台账逐次 append-only 留痕，`snap_ts` 记响应 `data.timestamp` 原值可区分覆盖
  时点）。
- **不适用于**：按自然日回填历史热榜（`hot-stock-list-history` 日榜**不落库**，只有
  滚动一年窗口且字段只有 `rank`）、小时榜（`period=hour` 不采，刷新节奏无官方口径）、
  个股排名走势（`hot-stock-rank-trend` 不落库，按需查询用）、把某天的快照标成别的
  日期（CLI 不暴露改期参数；`snap_date` 永远是执行时刻的上海自然日）。

## 执行命令

```bash
export PG_DSN=postgresql://localhost/qstock        # 业务库连接串（ADR 0002）
export HITHINK_FINANCE_API_KEY=...                 # 或写进仓库根 .env，见 limitpool-cli.md

# 默认：两个榜单都取（2 个上游请求），按执行时刻落当日快照
qstock-scheduler hotpool

# 只取其中一个榜单
qstock-scheduler hotpool --list hot          # 仅 A股热股榜单
qstock-scheduler hotpool --list skyrocket    # 仅飙升榜
```

- `--list`：逗号分隔，可选 `hot` / `skyrocket`，缺省两者都取；未知或重复值在发任何
  上游请求前以结构化错误拒绝（exit 1，不写行、不入台账）。
- 退出码：0 = 采集成功（含两榜皆空 `empty_kind=no_data_for_date`，语义正常）；1 =
  任一榜失败到「全部榜单失败」或配置错误（缺 `HITHINK_FINANCE_API_KEY`、上游 `2003`、
  `daily_limited`）；2 = 参数错误（argparse）。
- 输出：stderr 日志、stdout 单行结构化 JSON，形状见下。

```json
{
  "job": "hotpool",
  "mode": "snapshot",
  "status": "ok",
  "tool": "fetch_hot_pool",
  "params": {"list_types": null, "snap_date": null},
  "snap_date": "20261219",
  "snap_date_origin": "today",
  "source": "fuyao",
  "rows": 200,
  "lists": {
    "hot": {"status": "ok", "rows": 100},
    "skyrocket": {"status": "ok", "rows": 100}
  }
}
```

（`rows` 是两榜落库行数之和；有榜失败时带 `partial_error`，两榜全败时 `status="error"`
并带 `error` / `error_kind` / `attempted_sources`，连接级全败另带 `retry_advice`。）

## 快照语义与写入

- `snap_date`：执行时刻的上海自然日 `yyyymmdd`（**非交易日照常落**，不是交易日
  `trade_date`）；跨日互不覆盖。
- **按 `(snap_date, list_type)` 事务内 DELETE + INSERT 整日整榜原子替换**
  （`repository.replace_hot_pool_day`）：同一天同一榜只保留最近一次执行取到的完整
  榜单，重采少行不留幽灵行；`rows is None`（本次未取得该榜响应）保留旧行；上游确认
  空榜（`item: []`）删空该日该榜。响应缺 `data`/`data.item` 报错、不静默当空榜。
- **两榜各自独立成败**：成功榜照常替换，失败榜报进 `partial_error` 并保留旧行；只有
  两榜**全部**失败才按 error 上报（连接级全败 → `error_kind="upstream_unreachable"`
  + `retry_advice`）。缺 Key 或上游 `2003` 为配置错误：不写任何行、不回退。
- 台账 section `hot_pool`（`collection_log.trade_date` 记 `snap_date` 自然日）：
  `rows > 0` 为 ok、两榜皆空为 empty + `no_data_for_date`、全败为 error；`detail`
  记逐榜 `rows` 与 `partial_error` 摘要。
- 写路径显式 `ensure_schema`（ADR 0022）：存量库也可直接手工执行幂等迁移 SQL。

## 字段映射（`hot_pool` 11 列 = `HOT_POOL_FIELDS` 8 列 + `snap_date` + `id` + `created_at`）

| 库列 | 上游 current 字段 | 说明 |
| --- | --- | --- |
| `snap_date` | 执行时刻（`today_str()`） | 上海自然日 `yyyymmdd`，不是交易日 |
| `list_type` | 端点：`hot` / `skyrocket` | 落库一律取入参（不采信行内值） |
| `stock_code` | `ticker` | 6 位纯代码；缺/空白 → 整榜拒绝（业务键不可伪造） |
| `stock_name` | `name` | 上游原值（热榜不做 ST 过滤，名称原样落库） |
| `rank` | `rank` | 名次（1 起，整数） |
| `heat` | `heat` | **上游原串 text**（文档明示保留原始字符串：不转数值、不做算术） |
| `rank_change` | `rank_change` | 名次差整数（正升负降）；上游 `null`/缺失 → NULL |
| `rank_trend` | `rank_trend` | `up`/`down`/`flat`/`unknown` 原值；空串/缺失 → NULL |
| `snap_ts` | `data.timestamp` 原值 | 实测≈请求时刻，仅审计：不作键、不当刷新时点或日切 |

- 不落库：`thscode`（可由 `ticker` 回推）。热榜不返回 `is_st`，也没有价格/成交量/
  成交额字段——**没有单位换算**。
- 无源列一律 NULL 不伪造；`rank`/`rank_change` 无量纲、`heat` 不参与聚合比较。

## 采集节奏与限流（未验证缺省，待验证）

- 复用 ADR 0024 的**未验证缺省**（2026-12-19 用户决策）：请求串行、全程无并发、相邻
  请求最短间隔 **0.5 秒**（两榜之间同样守间隔）；单次执行请求数 = 所选榜单数（1 或 2）。
- 失败分派同三池：限流预算 `(1,2,4)` 秒最多 3 次重试（`code=4001` 的 `rate_limited`
  与缺失/未知 `message`）；网络预算 `(1,2,4)` 秒最多 3 次重试（传输层异常、非 JSON
  信封的 HTTP 错误、HTTP 200 非 JSON 响应体、`5000..5999`）；`daily_limited`（今日
  额度已上限，停止自动重试）、`2003`、其余 `1xxx`/`2xxx` 立即致命不重试。
- 官方只公布 429+`4001` 与 `rate_limited`/`daily_limited` 语义、**不公布任何数值**；
  热榜与三池共用同一账户额度是推断（未实测），秒限额/日额度/并发上限与窗口保持
  「待验证」，不得写成已验证结论。
- `--probe` 不在本命令：探测 fuyao 接口与 Key 用 `qstock-scheduler limitpool --probe`
  （同一 Key、同一服务）。

## 数据库变更脚本与回滚（AGENTS.md 数据库纪律）

- 新库：`scripts/qstock_schema.sql`（已按 35 表重生成）或 `qstock-scheduler init`。
- 存量库迁移（幂等，`CREATE TABLE/INDEX IF NOT EXISTS`）：

```bash
psql "$PG_DSN" -f src/qstock_cli/sql/026_hot_pool.sql
```

- 回滚：`DROP TABLE IF EXISTS hot_pool;`（回滚后旧代码仍可运行，新代码写库会报错，
  须与代码版本配套）。
- 存量库手工迁移不写业务数据；首次真实快照只写 `hot_pool` 与 `collection_log` 各
  若干行，目标库、窗口与上游请求数（≤ 2）在执行记录中写清（AGENTS.md 生产执行纪律）。

## 定时任务示例（launchd/cron，用户自行安装）

```cron
# 每交易日 15:05 保存一份「收盘时点」快照（非交易日触发也会落当日快照）
5 15 * * 1-5  /path/to/venv/bin/qstock-scheduler hotpool >> /path/to/log/hotpool.log 2>&1
```

调度执行时刻即快照时点；同一天多次触发时后一次覆盖前一次（`snap_ts` 记最后一次）。
调度安装样例另见 `docs/scheduler-launchd.md`。
