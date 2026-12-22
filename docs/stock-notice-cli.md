# stock-notice CLI 手册：个股公告列表重点池增量采集（fuyao `news/notice/list`，issue #329）

`qstock-scheduler stock-notice [--date D] [--limit N]` 是 `stock_notice`（个股公告列表元数据）
的固定采集入口。口径与边界见 Spec [#309](https://github.com/daanZao/q_stock_skills/issues/309)
簇 D 行 D1' 与 §5.3（拍板 D3）、数据库字典 `docs/database-dictionary.md` 的 `stock_notice` /
`stock_notice_cursor` / `stock_notice_pool` 三节。

> 职责时点（#238/#329）：CLI 是市场数据与 schema 的固定写入口；MCP 固定工具数不变（ADR 0022），
> 本轮**不加 MCP 工具** → 只 CLI 可查。

## 适用场景

- **只对重点池做个股公告增量**：`GET /api/news/notice/list` 的 `thscode` 是**必填**，按票查询 →
  全市场 5,500 只 = 5,500 请求/日不可行，故只采**重点池**（写死并披露，见下）。
- **只落列表元数据 + 原文链接**：`seq/guid/title/notice_date/publish_time/pc_url/type/note_type`
  （+ 查询入参 `thscode`）。**不请求 `news/notice/detail`**——它的 `summary.items[]` 与
  `monthly_report_interpretation.findings[].blocks[].content_html` 是上游生成解读（O4），
  D5 已拍不落库。
- **不适用于**：全市场公告（不可行）、公告全文 NLP / 事件抽取 / 公告→事件库映射、快讯
  （`news/flash/*`）、资讯详情、分时新闻、专题（P2 未拍）。

## 重点池（写死并披露）

`当日 zt_pool（三池） ∪ 当日 hot_pool（快照） ∪ 当日 lhb_basic（当日） ∪ 当日成交额前 75`

| 标签 | 口径（`pool_date` = `--date` 或执行时刻的上海自然日） |
| --- | --- |
| `zt_pool` | `zt_pool.trade_date = pool_date` 且 `pool_type ∈ ('zt','dt','zb')` 的 code |
| `hot_pool` | `hot_pool.snap_date = pool_date`（采集时刻的上海自然日快照，与目标日同日才计入） |
| `lhb_basic` | `lhb_basic.trade_date = pool_date` |
| `amount_top75` | `stock_daily_qfq.trade_date = pool_date` 的 `amount` 降序前 75（`amount IS NULL` 剔除、同额按 `stock_code` 升序决胜；复用共享只读 `select_amount_rank`，沿用 daily-review #294 口径） |

- 四源并集按 `stock_code` 升序（确定性顺序 → `--limit` 截断可复现），落 `stock_notice_pool`
  快照：每次运行按 `pool_date` **整日 DELETE + INSERT 原子替换**，写**完整定义**的 code 列表
  （`sources` 标签 + `amount_rank`），让「为什么只采这些」可复算可查。
- **`--limit N` 只截断本轮实际请求的票数**（池内按 `stock_code` 升序前 N），**不改池定义**；
  输出与台账披露 `partial_run`（`pool.requested < pool.size`）。
- 无法映射 `thscode` 的 code（如 900xxx 沪 B）跳过并在输出/台账列 `unmapped`（不伪造交易所后缀）。
- **覆盖边界（必须在消费侧披露）**：`thscode` 必填导致按票查询 → **池外公司的公告本表没有**；
  本表不是全市场公告面。

## 执行命令

```bash
export PG_DSN=postgresql://localhost/qstock        # 业务库连接串（ADR 0002）
export HITHINK_FINANCE_API_KEY=...                 # 或写进仓库根 .env，见 limitpool-cli.md

# 整池：按重点池逐票串行增量（每票默认 1 请求，见「增量与游标」）
qstock-scheduler stock-notice

# 指定池日期（四源池的日期轴；公告本身永远是「当前最新」）
qstock-scheduler stock-notice --date 20261219

# 显式截断：只请求池内按 code 升序前 2 只（受控冒烟/上游额度受限时用）
qstock-scheduler stock-notice --limit 2
```

- `--date`：重点池计算目标交易日 `yyyymmdd`（接受 `yyyy-mm-dd` 规范化），缺省 = 执行时刻的
  上海自然日（`today_str()`）。它只决定「池取哪一天的四源行」，不改变公告的「最新」语义。
- `--limit`：正整数，缺省不截断。
- 退出码：0 = 本轮成功（含零新公告 `empty_kind=no_data_for_date` 与空池，语义正常）；1 = 全票
  失败 / 配置错误 / 熔断（明细在 stdout JSON）；2 = 参数错误（argparse）。
- 输出：stderr 日志、stdout 单行结构化 JSON。

```json
{
  "job": "stock-notice",
  "mode": "incremental",
  "status": "ok",
  "tool": "fetch_stock_notice",
  "params": {"pool_date": null, "limit": 2},
  "pool_date": "20261219",
  "pool_date_origin": "today",
  "source": "fuyao",
  "requests": 2,
  "rows": 6,
  "pool": {
    "size": 312,
    "composition": {"zt_pool": 58, "hot_pool": 200, "lhb_basic": 71, "amount_top75": 75},
    "requested": 2,
    "partial_run": true,
    "unmapped": [],
    "disclosure": "重点池 = 当日 zt_pool 三池 ∪ 当日 hot_pool 快照 ∪ 当日 lhb_basic ∪ 当日成交额前 75（…）；上游按票查询 thscode 必填 → **池外公司的公告本表没有**，不做全市场公告（5,500 请求/日不可行）"
  },
  "codes": [
    {"stock_code": "000001", "thscode": "000001.SZ", "status": "ok", "requests": 1,
     "pages": 1, "fetched": 3, "new_rows": 3, "stop_reason": "first_capture_one_page",
     "truncated": false, "watermark_ts": 1795795606.696029, "next_ctime": "1.783000000000000E9"}
  ]
}
```

（`codes` 逐票给请求数 / 翻页数 / 取到条数 / 新写入行数 / 停止原因 / 水位 / 下一页游标原串；
失败票为 `status="error"` + `error` + `failure_kind`。`size` 是完整池大小，`requested` 是本轮
实发票数。全票失败时 `status="error"` 带 `error`/`error_kind`/`attempted_sources`，连接级全败另带
`retry_advice`；`daily_limited`/配置错误/连续连接失败熔断时另带 `aborted=true`、
`abort_reason`、`skipped_codes`。）

## 增量与游标（`stock_notice_cursor`）

上游形状（2026-12-20 探针实测，`600519.SH` 串行 2 次请求单轮样本，不外推）：

- `thscode` 必填；`ctime` 是**向下翻更早一页**的分页入参（传上一响应的 `next_ctime` 返回更早
  日期的公告）；`limit` 1..100（官方默认 20，本适配器缺省取上限 100 减少请求数）。
- 响应 `data = {is_classify, items[], next_ctime, total, types[]}`；`items[]` 8 字段
  `seq/guid/title/time/date/type/pc_url/note_type`——**item 内没有 `thscode`（thscode 是入参），
  也没有逐条 `ctime`**；`time` 与 `next_ctime` 都是**科学计数法 epoch 秒字符串**
  （`1.795795606696029E9` ≈ 1795795606.696 s，`date` 是上海自然日 `yyyy-mm-dd`）。
  实测 `time` 的整数部分是日期级 epoch、**小数部分与 `seq` 末 6 位一致**（`seq=60715751` →
  `.715751`）→ 只作可排序时点键，不保证是精确到分秒的发布时间（待验证）；适配器原样换算
  `publish_time`、原值存 `publish_ts`，不解读语义。
- **`total` 是参考值**：同一票 `limit=5` 不传 `ctime` 得 919、传 `ctime` 得 914（随游标变化）
  → 适配器不返回它，**不得用于算家数或页数**。

因此游标取「**该票已见最新公告的 `time`**」：

| 列 | 含义 |
| --- | --- |
| `watermark_ts` | 已落库公告 `publish_ts` 的最大值（epoch 秒**原值浮点，不取整**；取整会把同一秒内的新公告误判为已知）。NULL = 从未成功采过 |
| `last_ctime` | 最近一次响应的 `data.next_ctime` **原串，仅审计**（它是向下翻页入参，不是增量水位） |
| `last_status` / `last_rows` / `last_fetched_at` | 最近一次该票结果 |

规则：

- **无游标（首次采集）不许全量重翻**：该票只取第 1 页（最新 `limit=100` 条），不深翻历史
  （上游翻页深度文档未写），`stop_reason="first_capture_one_page"`。
- **有游标**：从最新第 1 页起，只写 `publish_ts > watermark` 的新公告；本页出现
  `publish_ts <= watermark` 的已知公告即停（`stop_reason="reached_watermark"`）→ **正常增量
  1 请求/票**。整页皆新（距上轮新增超过 `limit` 条）才用响应的 `next_ctime` 翻下一页，
  最多 `NOTICE_MAX_PAGES_PER_CODE`=3 页；撞上限 `stop_reason="page_cap"` + `truncated=true`
  （披露，不静默截断）。水位 `GREATEST(旧, 新)` 不回退。
- 幂等：同一票连续两轮（同数据）→ 第二轮 `new_rows=0`、1 请求、表内不重复行、游标不变；
  台账第二轮记 `empty` + `no_data_for_date`（「上游确认无新公告」）。
- 失败票**不写游标**（水位原样保留，下轮幂等重取）；中途失败的票已写入的行保留。

## 失败语义（ADR 0007 三态 + 熔断）

- 逐票独立成败：成功票照常写行并推进游标，失败票进 `partial_error`（`partial_error` 文案
  逐票 `thscode: 错误`）；**全票失败**才 `status="error"`（`error_kind` 由 `attempted_sources`
  聚合：任一连接级 → `upstream_unreachable` 并给 `retry_advice`，否则 `fetch_failed`）。
- `FuyaoDailyLimitError`（HTTP 429 + `code=4001` + `daily_limited`，官方「停止自动重试、明日再
  试」）与 `FuyaoConfigError`（缺 `HITHINK_FINANCE_API_KEY` / 上游 `2003`）**立即停轮**，后续票
  不再发请求（进 `skipped_codes`，`aborted=true` + `abort_reason`）。
- 连续 `CONSECUTIVE_CONNECTION_FAILURE_LIMIT`=3 只票连接级失败即**熔断停轮**（与 zt_pool 区间
  回补同族），成功一票即重置连续计数。
- 台账 section `stock_notice`（`collection_log.trade_date` 记 `pool_date`）：`rows > 0` 为 ok、
  零新行为 `empty` + `no_data_for_date`、失败为 `error`；`detail` 记 `pool=<大小>(逐源组成)`、
  `codes=<本轮票数>(limit=<N> partial_run)`、`requests=`、`new_rows=`、`unmapped`、`skipped`、
  `aborted=`、`partial_error:` 与覆盖边界一句话。
- 空池（当日四源皆无行或未采集）：**零请求、零写行**，台账 `empty` + `no_data_for_date`，
  输出 `status="ok"` + `empty_kind` + `note`（非失败）。
- 写路径显式 `ensure_schema`（ADR 0022）：存量库也可直接手工执行幂等迁移 SQL。

## 字段映射（`stock_notice` 13 列 = `STOCK_NOTICE_FIELDS` 10 列 + `source` + `id` + `created_at`）

| 库列 | 上游 | 说明 |
| --- | --- | --- |
| `thscode` | 查询入参（响应 item 无该字段） | `600519.SH`；必填、格式非法整页预拒不发请求 |
| `seq` | `seq` | **原串**（不转整数）；缺/空白 → 整页拒绝（业务键不可伪造） |
| `guid` | `guid` | 辅助唯一键 `stock_notice_guid_key`；空/缺失 → NULL |
| `title` | `title` | 上游原值 |
| `notice_date` | `date` | 上游原值 `yyyy-mm-dd`（上海自然日，不改写） |
| `publish_time` | `time` | epoch 秒科学计数法字符串 → UTC `timestamptz` |
| `publish_ts` | `time` | 同值 epoch 秒原值浮点（游标水位比较 + 审计，不取整） |
| `pc_url` | `pc_url` | 原文链接（只存链接，不抓正文、不请求 detail） |
| `type` | `type` | 上游原值（实测 `null` → NULL）；空串 → NULL |
| `note_type` | `note_type` | 上游公告类型编码原值；空串 → NULL |
| `source` | 常量 `fuyao` | 唯一承载源 |

业务键 `(thscode, seq)`（`ON CONFLICT DO UPDATE` + `RETURNING (xmax = 0)` 区分新插入/更新）。
无源列一律 NULL 不伪造。

## 采集节奏与限流（未验证缺省，待验证）

- 复用 fuyao 传输内核 `qstock_core.runtime.fuyao`（`FuyaoRestClient`，ADR 0024/#327）：请求
  **串行**、无并发，相邻请求最短间隔 0.5 秒；限流预算 `(1,2,4)` 秒最多 3 次重试（`4001` 的
  `rate_limited` 与缺失/未知 `message`）；网络预算 `(1,2,4)` 秒最多 3 次重试（传输层异常、非
  JSON 信封、HTTP 200 非 JSON、`5000..5999`）；`daily_limited` / `2003` / 其余 `1xxx` / `2xxx`
  立即致命不重试。
- **请求量估算（未实测，按池大小线性）**：正常增量 ≈ 池大小 × 1 请求（每票 1 页）；首次采集
  ≈ 池大小 × 1 请求（每票只取最新一页）；最坏 ≈ 池大小 × 3（撞页数上限）。例：池 300 只 →
  约 300 请求/轮。**秒限额、日额度、并发上限官方不公布、均待验证**（#327 2026-12-20 单轮样本：
  单请求 2.1–10.3 s、无 429/`4001`、2 次 TLS EOF；样本不外推）。因此：
  - 不接 `close` 每日批，不自动跑；由使用者显式调用；
  - 上游额度不明时用 `--limit N` 截断（`partial_run` 会如实披露），并且遇到
    `daily_limited`/配置错误立即停轮、连续 3 只票连接级失败熔断。
- 探测 fuyao 接口与 Key 用 `qstock-scheduler limitpool --probe`（同一 Key、同一服务）。

## 数据库变更脚本与回滚（AGENTS.md 数据库纪律）

- 新库：`scripts/qstock_schema.sql`（已按 35 表重生成）或 `qstock-scheduler init`。
- 存量库迁移（幂等，`CREATE TABLE/INDEX IF NOT EXISTS`）：

```bash
psql "$PG_DSN" -f src/qstock_cli/sql/032_stock_notice.sql
```

- 该迁移建三张表：`stock_notice`（公告元数据）、`stock_notice_cursor`（每票游标）、
  `stock_notice_pool`（重点池快照）。
- 回滚：`DROP TABLE IF EXISTS stock_notice_pool; DROP TABLE IF EXISTS stock_notice_cursor; DROP TABLE IF EXISTS stock_notice;`
  （回滚后旧代码仍可运行，新代码写库会报错，须与代码版本配套）。
- 存量库手工迁移不写业务数据；首次真实采集只写 `stock_notice` / `stock_notice_cursor` /
  `stock_notice_pool` 与 `collection_log` 若干行，目标库、窗口与上游请求数在执行记录中写清
  （AGENTS.md 生产执行纪律）。**不得对 `qstock_prod` 未备案就跑整池**。

## 定时任务示例（launchd/cron，用户自行安装）

```cron
# 每交易日 16:10 采一轮重点池增量（额度不明时先别挂整池；可不挂、手工按 --limit 小池冒烟）
10 16 * * 1-5  /path/to/venv/bin/qstock-scheduler stock-notice >> /path/to/log/stock-notice.log 2>&1
```

调度安装样例另见 `docs/scheduler-launchd.md`。`--date` 缺省当日：非交易日四源可能无行 → 空池
零请求 + `empty` 台账（正常语义）。
