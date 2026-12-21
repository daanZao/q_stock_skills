# auction-snapshot CLI 手册：集合竞价快照（fuyao `stage=final`，issue #328）

`qstock-scheduler auction-snapshot` 是 `auction_snapshot`（集合竞价快照）的固定采集
入口。规格来源：Spec [#309](https://github.com/daanZao/q_stock_skills/issues/309) 簇 B
行 B1 与 §5.2；拍板 #310 D2「做，数据可以全面一点」；实施票
[#328](https://github.com/daanZao/q_stock_skills/issues/328)。

> 职责时点（#238/#328/#340）：CLI 是市场数据与 schema 的固定写入口；MCP 固定 14 工具、
> 只做查询。#340 起 `auction_snapshot` 进 `query_board_data` 只读表白名单（日期列
> `trade_date`、代码列 `thscode`，值带交易所后缀如 `600519.SH`），**不新增 MCP 工具**
> （工具数仍 14，ADR 0022 不变）。

## 适用场景

- **每个交易日 `close` 每日批自动采一次（#340，推荐）**：`close` 的新 section
  `auction_snapshot` 按**当日采集池**落库，无需人工维护 code 列表：
  - **池 = 当日 `zt_pool` 三池（zt/dt/zb）∪ 当日成交额前 75**（`stock_daily_qfq` 当日
    `amount` 降序，`select_amount_rank`；**`stock_daily_raw` 未参与**）；
    **不含指数**（2026-12-21 探针实测 `auction/snapshot` 对指数代码返回
    `HTTP 200 code=3001 message='Target not found'`，按拍板降级不做）。
  - 池定义**只写一份**：`qstock_cli/auction_pool.compute_auction_pool`，`close` 段与
    `auction-snapshot --pool` 共用；`--codes` / `--all-market` 既有语义不变。
  - prod `20261218` 规模参考：三池 79 只（zt 50 / dt 12 / zb 17）∪ 成交额前 75 ≈
    **130–160 只** → `thscodes ≤100`/批 → **2 请求/轮**。
  - **缺源策略**（2026-12-21 grilling 拍板）：按已有源建池照落，漏了哪些源进
    `pool.missing_sources` 与台账 `detail`（`missing_sources=...`）披露；**只有全源无池**
    才落 `error`（`error_kind=fetch_failed`、零请求零落行）——竞价快照不可回补，
    能落一点是一点。
  - 段登记：进 `ALL_SECTIONS` / `CLOSE_SECTIONS` / `REALTIME_SECTIONS`
    （历史日期 `close --date` 走 section 级 `unsupported` + `realtime_section_no_backfill`、
    零请求零落库），**不进 `CORE_SECTIONS`**（与 lhb 同族可选段），段序在 `zt_pool`
    之后（先建池再采）。
- **全市场一次性快照**：同花顺官方 fuyao `GET /api/a-share/auction/snapshot`
  （`stage=final`），一条 `thscodes` 请求最多 100 个 token（**去重前校验**）→ 全市场
  5,500+ 代码 = **≥55 请求/轮**。
- **小范围采集 / 冒烟**：`--codes 600519,000001` 只打 1 批（1 请求）；或 `--pool`
  手工重采当日池（与 `close` 段同一份池，2 请求量级）。
- **不适用于**：
  - 历史回填 —— 上游只按当时取，**没有历史端点**；错过的竞价就是没有（不可回补，
    ADR 0025 同族语义），CLI 不提供改期参数；
  - `stage=live`（未定盘）—— `live` 不落库、也不发请求（适配器在发请求前就拒绝）；
  - 竞价机会（`auction-stock-opportunities`，另立票见 #341）、短线风向标 `tags[]`（O4）——
    非目标，不抓不落库（#310 D5）。

## 执行命令

```bash
export PG_DSN=postgresql://localhost/qstock        # 业务库连接串（ADR 0002）
export HITHINK_FINANCE_API_KEY=...                 # 或写进仓库根 .env，见 limitpool-cli.md

# 显式代码列表（小范围采集 / 冒烟）：1 批 = 1 个上游请求
qstock-scheduler auction-snapshot --codes 600519,000001
qstock-scheduler auction-snapshot --codes 600519.SH,000001.SZ     # thscode 也接受

# 当日采集池（#340）：与 close 的 auction_snapshot 段同一份定义（2 请求量级）
qstock-scheduler auction-snapshot --pool

# 全市场：读库内 stock_list 全量代码 → 按 thscodes ≤100 分批（≥55 请求/轮）
qstock-scheduler auction-snapshot --all-market
```

- 范围**三选一且必须给一种**（`--codes` / `--all-market` / `--pool`，不设缺省，避免误发
  55+ 请求）：都不给或给多种均以结构化错误拒绝（exit 1，不连库、不发请求、不入台账）。
  `close` 每日批走 `--pool` 那一种（段内调用，不经本命令）。
- `--codes`：逗号分隔，接受 6 位纯代码（`600519` → `600519.SH`）或 `thscode`
  （`600519.SH`）；空值/非法/重复在发请求前以结构化错误拒绝。
- `--all-market`：从**本地库** `stock_list` 读全量代码（0 上游请求）；映射不到
  `thscode` 的非 A 股代码（如沪 B `900xxx`）跳过并计数（`codes.skipped_invalid`），
  不伪造、不猜。`stock_list` 为空 → 结构化错误，不发请求（先跑 `init` / `stock-list`）。
- `--pool`：读**本地库**两个源（`zt_pool` 当日三池 + `stock_daily_qfq` 当日成交额前 75），
  零上游请求建池；输出带 `pool={size, composition, missing_sources, unmapped,
  disclosure}`，未映射 `thscode` 的 code 进 `pool.unmapped` 不伪造。全源无池 → exit 1
  （`error_kind=fetch_failed`，零请求零写行）。
- 退出码：0 = 采集成功（含空响应 `empty_kind=no_data_for_date`）**或计划缺席
  `planned_absent`**；1 = 本轮 `error`（首批即失败 / 配置错误 / 全源无池）或参数/输入
  非法；2 = argparse 参数错误。
- 输出：stderr 日志、stdout 单行结构化 JSON。

```json
{
  "job": "auction-snapshot",
  "mode": "snapshot",
  "status": "ok",
  "tool": "fetch_auction_snapshot",
  "params": {"codes": ["600519", "000001"], "all_market": false, "stage": "final"},
  "trade_date": "20261218",
  "source": "fuyao",
  "stage": "final",
  "rows": 2,
  "volume_unit_anomalies": 0,
  "codes": {"requested": 2, "skipped_invalid": 0},
  "batches": {"total": 1, "ok": 1, "stopped_at": null},
  "response": {
    "auction_phase": "closed",
    "data_status": "final",
    "total": 2,
    "timestamp": 1797746302857
  }
}
```

- `planned_absent` 时：`status="planned_absent"`、`rows=0`、带 `planned_absent_reason`
  （零请求、零业务行，只落占位台账）。
- 后续批失败时：`status="ok"` + `partial_error`（已落库批次保留），
  `batches.stopped_at` 是停轮批号；首批即失败时 `status="error"` + `error_kind` +
  `attempted_sources`（连接级另带 `retry_advice`）。
- 空响应时：`status="ok"` + `empty_kind="no_data_for_date"` + `note`。
- `volume_unit_anomalies` > 0 表示有行上游量与额/价自相矛盾（`auction_volume` 已置
  NULL 不猜），台账 detail 同步追加 `volume_unit_anomalies=N`。
- `response` 是**首个成功批**的响应披露值（`auction_phase` / `data_status` / `total` /
  `timestamp`），只披露、不落列、不参与日期判定。

## 语义与写入

### 日期轴是本地交易日历判定

`trade_date` = **本地交易日历**（`qstock_core.utils.dates.is_trading_day`）判定的交易日，
**不是**响应时间。响应 `data.timestamp` 是**响应组装时刻**、不是行情时间；响应里
**没有任何日期字段**（`auction_phase` / `data_status` / `total` 都不是日期）。

实测（2026-12-20 周日 14:00 CST，`stage=final&thscodes=600519.SH,000001.SZ`）：上游在
**非交易日**仍返回 `HTTP 200` + `code=0` + `data_status=final` + `auction_phase=closed`
+ 上一交易日的 2 行 → 若不设本地日历门，就会把旧竞价盖到非交易日的 `trade_date` 上。
所以门在发请求**之前**（`tools_auction._auction_gate`）。

### `planned_absent` 与「哪天跑过、哪天没跑」

`planned_absent`（第四态，`collection_log.status`）：**本轮未发起任何上游请求，且该轮
按计划就没有可落库的快照**。两种情形：

1. 执行时刻所在上海自然日**不是交易日**（交易所无集合竞价）；
2. 是交易日但执行时刻**早于 09:25**（开盘集合竞价 09:15–09:25，09:25 集中撮合定盘，
   此前 `stage=final` 不可读）。

两种情形只落一行占位台账：`status='planned_absent'`、`section='auction_snapshot'`、
`source='fuyao'`、`rows=0`、`error_kind=NULL`、`detail='planned_absent: <原因>'`，
**不发请求、不落业务行、不计失败（退出码 0）**。消费方据此区分「计划缺席（本来就没有）」
与 `empty`（跑了但上游返回空）/ `error`（跑了但失败）。

台账口径（append-only）：跑过 = `ok`/`empty`/`error`；没跑 = `planned_absent`；
**没有任何行** = 当天没跑过 —— 错过的竞价补不回来。`collection_log.trade_date` 记
`trade_date`（交易日；非交易日情形记当时自然日）。台账 `source='fuyao'`、`detail`
含 `stage=final` / `batches=ok/total` / `rows` / `codes` / `data_status` / `auction_phase`
（`*_pct` 之类数值不进台账）。

### 写入：按业务键 UPSERT，**绝不删行**

- 业务键 `(trade_date, thscode)`（即表的主键，表无 `id` 序列）。
- 同日重跑 = 按 `(trade_date, thscode)` **UPSERT** 覆盖同码行（同日同一只票的竞价只有
  一个真值，后跑者可校正）；**当日其它代码的行原样保留**。空响应（`item: []`）也
  **不删旧行** —— 竞价快照删了补不回来。
- `rows is None`（本轮未确认响应）不写不动；同 `thscode` 重复行 last-wins 去重；
  `source` 一律写 `fuyao`（列 `NOT NULL DEFAULT 'fuyao'`）。
- **任何批次失败即停整轮**（不再发后续请求）：`daily_limited`/`2003`/`1xxx`/`2xxx`
  立即致命不重试是内核行为；网络类失败同样保守停手（#327 实测 9 次请求里 2 次
  TLS EOF，限速与额度数值未知）。已成功批次的行业已落库（不可回补，不撤）。
- 缺 `HITHINK_FINANCE_API_KEY` 或上游 `2003` 为**配置错误**：不发后续请求、不写任何行、
  不回退旧源（首批即失败时整轮 `error`）。
- 写路径显式 `ensure_schema`（ADR 0022）：存量库也可直接手工执行幂等迁移 SQL。

## 字段映射（`auction_snapshot` 18 列 = `AUCTION_SNAPSHOT_FIELDS` 15 + `trade_date` + `source` + `created_at`）

| 库列 | 上游字段 | 类型 | 说明 |
| --- | --- | --- | --- |
| `trade_date` | 本地交易日历 | `text` NOT NULL | `yyyymmdd`；**不是**响应时间 |
| `thscode` | `thscode` | `text` NOT NULL | 业务键；规范大写 `600519.SH`；缺/非法 → 整批拒绝 |
| `ticker` | `ticker` | `text` | 6 位纯代码（原值） |
| `name` | `name` | `text` | 上游展位名原值（`XD`/`ST` 前缀不剥离；实测 `XD贵州茅`） |
| `auction_price` | `auction_price` | `real` | 竞价价格（元） |
| `auction_pct` | `auction_pct` | `real` | 竞价涨跌幅 = **百分数值原值直传** |
| `auction_volume` | `auction_volume` | `bigint` | 竞价量（**股**，ADR 0008）：**上游是手（可带小数）→ round(×100)**；单位自相矛盾的行置 NULL + 计数 |
| `auction_amount` | `auction_amount` | `double precision` | 竞价额（**万元**，ADR 0006）：元 ÷10000 |
| `auction_unmatched` | `auction_unmatched` | `double precision` | 未匹配量：**上游原值不换算**（可负，单位待验证） |
| `auction_turnover_pct` | `auction_turnover_pct` | `real` | 竞价换手率（百分数值） |
| `auction_yesterday_ratio_pct` | `auction_yesterday_ratio_pct` | `real` | 竞价量/昨日同期（百分数值） |
| `auction_volume_ratio` | `auction_volume_ratio` | `real` | 竞价量比 |
| `pre_close_price` | `pre_close_price` | `real` | 昨收（元） |
| `open_price` | `open_price` | `real` | 今开（元） |
| `last_price` | `last_price` | `real` | 最新价（元） |
| `float_market_cap` | `float_market_cap` | `double precision` | 流通市值（**万元**）：元 ÷10000 |
| `source` | — | `text` NOT NULL | 恒 `fuyao`（本面只有 fuyao） |

换算**只在适配器映射层**（`map_auction_snapshot_rows`）做，落库层透传不规格化。

### 已实测核对的单位事实（2026-12-20 单轮样本：11 行 / 9 只证券，沪深 4 只 + 北交所 5 只）

- **`auction_volume` 上游是手、且可带小数**（规格原文写「股」）：8/9 只证券的
  `auction_amount ÷ auction_price ÷ auction_volume` 恰好 = 100（600519：53,342,000 ÷ 1490 ÷
  358 = 100.0；000001：5,858,550 ÷ 11.75 ÷ 4986 = 100.0；北交所 920002/920118/920008/920016 与
  沪市 600000/600004 同）→ 上游量是手；再用「手×100 股 ÷（`float_market_cap` ÷ `last_price`）
  流通股本 ×100」与 `auction_turnover_pct` 自洽（600519 0.00286 vs 0.0029；000001 0.00257 vs
  0.0026；920002 0.01318 vs 0.0132）。北交所最小申报 1 股 → 出现 **58.79 / 156.75 这种两位
  小数手**，所以映射层用 `round(手 × 100)`（**不能 `_int` 截断**：58.79 手 = 5,879 股，
  不是 5,800）。**不换算就是 100 倍误差**（与 #302 `meta/tickers/list` 的 10 倍量级坑同族）。
- **1/11 行上游自相矛盾 → 不猜、置 NULL + 计数披露**：`920097.BJ`（N泓毅，新股上市首日）
  `auction_amount ÷ auction_price = 958,000` 正好等于 `auction_volume` 原值（即那一行像
  「量已经是股」）→ 映射层按「按手差 >5% 且按股差 <1%」把该行 `auction_volume` 置 **NULL**
  并计入 `volume_unit_anomalies`（CLI 输出与台账 detail 在 >0 时披露）。机制（新股首日？
  交易所？）**待验证**，规则只看该行自身三字段的自洽性、不做交易所/新股特判。
- **`auction_pct` 是百分数值**（与同族 `price_change_ratio_pct` 同口径）：
  `(auction_price - pre_close_price) / pre_close_price * 100` = 0.2422 / -0.2547 与响应
  逐字相等 → 原值直传，不做 ×100 / ÷100。
- **未验证（待验证）**：`auction_unmatched` 的单位（疑与 `auction_volume` 同为手/股，但
  行内无可交叉核对的关系 → 原值不换算）；`auction_yesterday_ratio_pct` 的分母口径（新股
  首日样本为 `null`）；`auction_phase` / `data_status` 的取值域（只见过 `closed` / `final`
  一对）。
- **宽容解析**：缺失、`null`、`-`、空串一律 NULL 不补造；未见证字段不抛错。

## 采集节奏与请求数上界（限速参数**待验证**）

- 官方 `thscodes` **≤100 个 token（去重前校验）** → `AUCTION_BATCH_MAX = 100`。
  全市场 5,500+ 代码（#302 实测 `meta/tickers/list` 5,587 条）→ **≥55 请求/轮**
  （5,500÷100 = 55，6,000÷100 = 60）。
- 复用 core 传输内核 `qstock_core.runtime.fuyao.FuyaoRestClient`（#312 下沉、#327
  按源独立限速）：**串行单线程、无并发**，相邻批最短间隔 `MIN_INTERVAL_S = 0.5` 秒；
  `code=4001` 的 `rate_limited` 与缺失/未知 message 走限流预算 `(1,2,4)` 秒最多 3 次
  重试；网络错误与 `5xxx` 走独立的网络预算 `(1,2,4)` 秒最多 3 次；`daily_limited`
  （裸词与官方前缀形态）、`2003`、其余 `1xxx`/`2xxx` 立即致命不重试。
- **单轮耗时量级（按 #327 实测样本推算，非本轮实测）**：#327 2026-12-20 串行 9 次请求的
  单请求延迟 **2.1–10.3 s**（配置间隔 1.5/1.0 s 从未成为瓶颈）→ 全市场一轮
  55 × (0.5 + 2~10) s ≈ **2.3–9.6 分钟**，即 **10 分钟量级**（不含退避重试）。
- **本轮不实跑全市场**：55+ 请求的一轮在本票的会话请求预算内不执行；秒级窗口与日额度
  数值仍**待验证**（官方只写机制、一个数值都不公布，#327 实测无 429/`4001`）。
  热榜/三池/龙虎榜与竞价共用同一账户额度是推断（未实测）→ 全市场轮次上线前须先做
  限定样本的节奏验证（并避免与 morning/close 等批并发）。
- `--probe` 不在本命令：探测 fuyao 接口与 Key 用 `qstock-scheduler limitpool --probe`
  （同一 Key、同一服务）。

## 数据库变更脚本与回滚（AGENTS.md 数据库纪律）

- 新库：`scripts/qstock_schema.sql`（已按 32 表重生成）或 `qstock-scheduler init`。
- 存量库迁移（幂等，`CREATE TABLE/INDEX IF NOT EXISTS`）：

```bash
psql "$PG_DSN" -f src/qstock_cli/sql/031_auction_snapshot.sql
```

- 回滚：`DROP TABLE IF EXISTS auction_snapshot;`（回滚后旧代码仍可运行，新代码写库会
  报错，须与代码版本配套；**回滚会丢掉不可回补的竞价快照**，先备份）。
- 存量库手工迁移不写业务数据；首次真实采集只写 `auction_snapshot` 与 `collection_log`
  各若干行，目标库、窗口与上游请求数在执行记录中写清（AGENTS.md 生产执行纪律）。
- 备份/恢复：`auction_snapshot` 已进 `restore_acceptance.RESTORE_TABLE_KEYS`
  （业务键 `(trade_date, thscode)`，`primary_key`）与 RC1 数据库锚点（0 行 0 抽样）。

## 定时任务示例（launchd/cron，用户自行安装）

```cron
# 每个交易日 09:26 采集开盘集合竞价 final 快照（非交易日会走 planned_absent，零请求）
26 9 * * 1-5  /path/to/venv/bin/qstock-scheduler auction-snapshot --all-market >> /path/to/log/auction.log 2>&1
```

**调度时点建议 09:26–09:30**：09:25 是本地门的下界（交易所开盘集合竞价定盘时点），
`stage=final` 的**实际**可读时点未实测（待验证），比 09:25 略晚更保守。调度安装样例
另见 `docs/scheduler-launchd.md`。

## 真实样本记录（只读探针）

- **2026-12-20（周日）14:00:02 CST**：`GET /api/a-share/auction/snapshot?stage=final&
  thscodes=600519.SH,000001.SZ`（REST、串行、单次请求，`X-api-key` 取自仓库根 `.env`
  只读注入）→ `HTTP 200` / `code=0` / 延迟 2,841 ms；`data = {timestamp: 1797746302857,
  auction_phase: "closed", data_status: "final", total: 2, item: [2 行]}`，两行 15 字段
  全部出现、无一缺失 → 样本原样（去 `request_id`）落在
  `tests/fixtures/fuyao/auction_snapshot.json`，是离线 fixture 的出处。
- **2026-12-20 14:11–14:12 CST（批次 #2–#4，共 4 个请求）**：① 生产适配器
  `FuyaoAdapter().fetch_auction_snapshot(["600519.SH","000001.SZ","920097.BJ"])` —— 第 1 次
  请求传输层 `Remote end closed connection without response` → 网络退避 1.0 s 后重试成功
  （总 20.8 s，`code=0`，3 行；顺带实证内置退避在真实故障上可用）；② `meta/tickers/list`
  （`limit=10000&offset=0`，10.7 s，5,587 条 / 北交所 361 条）取 4 只北交所 + 2 只沪市代码；
  ③ 用这 6 个 token 再打一次 `auction/snapshot`（3.6 s，`code=0`，6 行）→ 得出上面
  「手 + 小数手」与「1 行自相矛盾」两条判据。**非交易日仍返回上一交易日的 final 快照且
  响应无日期字段** → 这就是本地交易日历门与 `planned_absent` 设计的直接依据。
  本票的会话真实上游请求合计：**6 次 HTTP（5 次 code=0 + 1 次传输层失败后重试）**，串行、
  相邻请求间隔 ≥0.5 s、零 429/`4001`；全市场 55+ 请求轮次**未实跑**。单轮样本只代表当次，
  不外推上游稳定性、限流额度或全市场性能。
