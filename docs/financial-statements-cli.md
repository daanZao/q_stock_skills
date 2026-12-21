# financials-store CLI 手册：三大报表落库（同花顺 fuyao，issue #331 / Spec #309 D8）

`qstock-scheduler financials-store` 是同花顺三大报表自有事实表的固定采集入口：把上游的
利润表 / 资产负债表 / 现金流量表落成**我们自己的事实表**（可回源核对）。决策原话见
#310 D8「需要落库」；票见 [#331](https://github.com/daanZao/q_stock_skills/issues/331)。

> 职责时点（#238/#331）：CLI 是市场数据与 schema 的固定写入口；MCP 固定 14 工具、只做
> 查询，这三张表**暂无 MCP 查询面**（需要读的时候另立票，加工具要改 ADR 0022 的固定工具数）。

## 1. 适用场景与非目标

**适用**

- 给某 1..N 只 A 股（`--codes`）按 `annual`/`quarterly` 落最近 `limit` 期，或按
  `--start`/`--end` 取**指定 ≤10 自然年区间**（毫秒戳东八区闭区间）的三张报表（issue #342）。
- 需要可回源核对的自有财务事实：科目名逐字照上游、金额单位统一万元、报告期末与披露日
  保留上游毫秒戳原值。
- 受控重跑：重跑同命令按业务键 `(thscode, report_period, report_type)` 幂等覆盖上游最新值，
  不新增行、不删旧键（增量 upsert，**不是**整块替换）。

**非目标（明确不做）**

- **`financials/indicators` 不落库**（O3）：24 个 `index_id` 的加权/扣非/同比基期公式文档
  未给，落库会被下游当成「我们的数」。指标继续只走 #312 `get_fundamentals` 的
  `ths_financial_indicators` **透传 section**（不落库）。本命令不请求、不写、不缓存指标。
- 不做任何指标派生/自算（不重算 ROE、毛利率、同比增长等）；落库的只有上游报表明细。
- 不做估值落库（fuyao 只有 `valuations/snapshot` 最新，历史估值日序列仍留百度 —— #300 D3）。
- **不改动 `get_fundamentals` 的透传契约**（ADR 0005/0022 §5）：落库是另一条 CLI 路径，
  与 #312 透传面只在「同一批端点路径」上共享常量。
- 不做全市场批量回补（5,500 只 ≈ 550 批 × 3 报表 × 2 类型 ≈ 3,300 请求，日额度未公布）；
  先白名单 5–20 只跑通再按 AGENTS.md 分级放量，全市场另立票。

## 2. 执行命令

```bash
export PG_DSN=postgresql://localhost/qstock        # 业务库连接串（ADR 0002）
export HITHINK_FINANCE_API_KEY=...                 # 或写进仓库根 .env，见 limitpool-cli.md

# 缺省：三张报表 × annual+quarterly 各一批，limit=4（3 × 2 × 1 = 6 个上游请求）
qstock-scheduler financials-store --codes 600519

# 只取年度、看最近 10 期
qstock-scheduler financials-store --codes 600519 --period annual --limit 10

# 只取一张报表（冒烟/配额紧张时）
qstock-scheduler financials-store --codes 600519,000001 --statements income

# 区间模式（issue #342）：10 年起止（yyyymmdd）→ 转东八区 00:00:00/23:59:59 毫秒戳闭区间
qstock-scheduler financials-store --codes 600519 --start 20160101 --end 20251231
```

| 参数 | 取值 | 说明 |
| --- | --- | --- |
| `--codes` | 必填，逗号分隔 | 6 位 A 股代码（`000001`/`600519`/`920xxx` 新码）；先**去重**再**按 10 个一批**分批（官方 `thscodes` ≤10，重复代码占额度）；非 A 股代码（如 `900xxx` 沪 B）发请求前拒 |
| `--period` | `annual` \| `quarterly` \| `both`（缺省 `both`） | `annual` 只有 Q4/FY 的**年度累计**值；`quarterly` 是**年累计到该季**的值。同一报告期末两类型是**两行**（口径不同，不可互换） |
| `--limit` | 1..20（缺省 4） | 每个（报表 × 报告类型 × 批次）取最近 N 期（上游按 `period_end` 降序）；**与 `--start`/`--end` 互斥** |
| `--start` / `--end` | `yyyymmdd`，**成对** | 区间模式（issue #342）：转东八区 00:00:00 / 23:59:59 毫秒戳闭区间；`end >= start`、跨度 ≤10 自然年（超限发请求前直接拒，不试探上游 `1003`）；台账 `detail` 记 `window=20160101-20251231` |
| `--statements` | 逗号分隔，缺省三张都取 | `income`（利润表）/ `balance`（资产负债表）/ `cash_flow`（现金流量表） |

**退出码**：0 = 全部所选报表成功（含三表皆空 `empty_kind=no_data_for_date`，语义正常）；
1 = 任一报表失败到「全部报表失败」、配置错误、`daily_limited` 或输入非法（明细在 stdout
JSON）；2 = 参数错误（argparse）。

**单次执行请求数** = 报表数 × 报告类型数 × ceil(去重后代码数 / 10)。缺省 3 × 2 × 1 = 6。

## 3. 输出形状

```json
{
  "job": "financials-store",
  "mode": "store",
  "status": "ok",
  "tool": "fetch_financial_statements",
  "params": {"codes": ["600519"], "report_types": ["annual", "quarterly"], "limit": 4},
  "statement_date": "20261220",
  "source": "fuyao",
  "rows": 8,
  "requests": 6,
  "thscodes": ["600519.SH"],
  "statements": {
    "income": {"status": "ok", "table": "income_statement", "requests": 2, "rows": 4,
                "request_ids": ["...", "..."]},
    "balance": {"status": "ok", "table": "balance_sheet", "requests": 2, "rows": 2,
                 "request_ids": ["..."]},
    "cash_flow": {"status": "ok", "table": "cash_flow_statement", "requests": 2, "rows": 2}
  }
}
```

- 有报表失败但其他报表成功：`status="ok"` + `partial_error`（失败报表在 `statements` 里
  `status="error"` 并给出 `error`/`error_kind`）；
- 全部报表失败：`status="error"` + `error` + `error_kind`（连接级 → `upstream_unreachable`
  + `retry_advice`；其余 → `fetch_failed`）+ `attempted_sources`；
- 三表全无行且无失败：`status="ok"` + `empty_kind="no_data_for_date"` + `note`；
- 配置错误 / `daily_limited`：`status="error"` + `error_kind="config_error"` / `fetch_failed`
  （**停轮**，不再发后续请求）。

## 4. 表设计与字段口径（方案在本票定）

**三张表，不是一张表 + `statement_type` 枚举**（本票定的方案，理由写进 DDL 头注）：

- 三报表业务字段集互不相同（利润表 13 / 资产负债表 7 / 现金流量表 6），合表要 20 个稀疏
  可空列；下游读「某票利润表某项」不必带 `statement_type` 谓词；
- 一个上游端点 ↔ 一张表 ↔ 一条台账 section 行，失败归因天然逐表；
- 不引入 PostgreSQL ENUM 类型，幂等迁移与回滚保持纯 `CREATE TABLE/INDEX IF NOT EXISTS`。

| 报表标识 | 上游 `-batch` 端点 | 表 | 台账 section |
| --- | --- | --- | --- |
| `income` | `/api/a-share/financials/income-statements-batch` | `income_statement` | `income_statement` |
| `balance` | `/api/a-share/financials/balance-sheets-batch` | `balance_sheet` | `balance_sheet` |
| `cash_flow` | `/api/a-share/financials/cash-flow-statements-batch` | `cash_flow_statement` | `cash_flow_statement` |

**业务键** `(thscode, report_period, report_type)`（三表同构）：

- `thscode` = 上游 `thscode`（`600519.SH`，带交易所后缀）；
- `report_period` = `period_end_ms` 按 **Asia/Shanghai** 折算的 `yyyymmdd`（报告期末日）；
- `report_type` = 本次请求的 `period` 入参原值（`annual`/`quarterly`），**不采信行内 `period`**。

**列与上游字段的逐列映射（不重命名、不聚合、不换算口径）**

| 库列 | 上游字段 | 单位/口径 |
| --- | --- | --- |
| `thscode` | `thscode` | 同花顺代码 |
| `report_period` | `period_end_ms` → 东八区 `yyyymmdd` | 报告期末日 |
| `report_type` | 请求 `period` 入参 | `annual` / `quarterly` |
| `fiscal_year` | `fiscal_year` | 上游原值 |
| `fiscal_period` | `fiscal_period` | `FY` / `Q1`–`Q4` 上游原值 |
| `period_end_ms` | `period_end_ms` | 毫秒戳**原值**（不当 yyyymmdd 处理） |
| `report_date_ms` | `report_date_ms` | 披露日毫秒戳**原值** |
| `currency` | `currency` | 上游原值（实测恒 `CNY`） |
| 利润表 12 个金额列 | `operating_income`、`operating_costs`、`operating_expenses`、`sales_fee`、`manage_fee`、`research_and_development_expenses`、`operating_profit`、`interest_expenses`、`profit_total`、`income_tax_expense`、`net_profit`、`parent_holder_net_profit` | **元 ÷10000 → 万元**（ADR 0006，只在适配器映射层换算） |
| `basic_eps` | `basic_eps` | **元/股，不是金额 → 不套万元**，原值落库 |
| 资产负债表 7 个金额列 | `assets_total`、`total_current_assets`、`non_current_nets_total`、`cash`、`accounts_receivable`、`total_debt`、`holder_equity_total` | 元 ÷10000 → 万元 |
| 现金流量表 6 个金额列 | `act_cash_flow_net`、`invest_cash_flow_net`、`financing_cash_flow_net`、`pay_fixed_assets_etc_cash`、`pay_dividends_profits_interest_cash`、`cash_equivalents_net_addition` | 元 ÷10000 → 万元（负值保留符号） |
| `source` | — | 恒 `'fuyao'`（同花顺原始报表，无第二承载源） |

- `ticker`、`period` 不另落列（`ticker` 可由 `thscode` 回推，`period` 即 `report_type`）。
- 上游 `null`（该期未披露，实测银行股 `total_current_assets` 等）**保持 NULL 不补零**。
- 块级 `timestamp` 不落库：`-batch` 每个代码块的 `timestamp` 实测 = 该代码最新一期
  `period_end_ms`（**不是**响应时刻），逐行已有 `period_end_ms` 原值。
- 业务键不成立的记录（缺 `thscode` 或 `period_end_ms` 折算不出 `report_period`）**跳过并
  计数**（`skipped`/`reasons` 进响应与台账 detail），不伪造键。

## 5. 一手核对（2026-12-20，4 次有界探针）

条件：串行、相邻请求由传输内核守 ≥0.5 秒最短间隔；凭据只经环境变量
`HITHINK_FINANCE_API_KEY`（值不入仓库/日志/报告）；原始响应只留在会话 scratch 目录。

| # | 端点 | 参数 | 结果 |
| --- | --- | --- | --- |
| 1 | `financials/income-statements`（单只） | `thscode=600519.SH&period=annual&limit=2` | HTTP 200 / `code=0`，`data={timestamp, item[2]}`：`2025 FY` 与 `2024 FY` 两条，业务字段 13 个 + 元信息 8 个；金额为**原币元**（`operating_income=168,838,102,514.79`）、`basic_eps=65.66`、`currency=CNY`；`period_end_ms=1767110400000` → 2025-12-31、`report_date_ms` → 2026-04-17；`data.timestamp` = 最新一期 `period_end_ms` |
| 2 | `financials/cash-flow-statements-batch` | `thscodes=600519.SH&period=quarterly&limit=2` | HTTP 200 / `code=0`，`data={item[{thscode, timestamp, item[2]}]}`：**批量信封是逐代码块**，块内 `item[]` 是记录（2026 Q3、2026 Q2） |
| 3 | `financials/balance-sheets-batch` | `thscodes=600519.SH,000001.SZ&period=annual&limit=1` | HTTP 200 / `code=0`，两块（各 1 条）；`000001.SZ` 的 `total_current_assets`/`non_current_nets_total`/`cash`/`accounts_receivable` 为 `null` → NULL 不补零 |
| 4 | `financials/income-statements`（单只，**区间形态**） | 2026-12-20 按年份形态传 `start=2024&end=2025` | HTTP 200 / `code=0` 但 **`data.item=[]`**（8 位年份形态既不报错也不返回行）→ 当时判定「取值格式未验证、不接区间」 |
| 5 | 区间形态（**2026-12-21 探针核实**，issue #342） | `start`/`end` = **毫秒戳（东八区）闭区间** | 连字符 `2025-01-01` → `code=1002 Invalid parameter format: start`（显式报错）；8 位 `20250101` → `code=0` + **静默空 item**（别误读成「区间无数据」）；毫秒戳 `1735660800000`..`1767196799000`（2025-01-01 00:00 → 2025-12-31 23:59:59 CST）→ `code=0` 4 行（2025 Q1–Q4）；**10 年实测（600519.SH）**：`quarterly` 2016-01-01→2025-12-31 → **40 行**、`annual` 同窗口 → **10 行**（FY）；**区间不受 `limit ≤20` 约束**；`-batch` 端点同样接受毫秒戳 |

- **本命令只用 `-batch` 端点 + `thscodes`/`period` 与窗口参数（`limit` 或 `start`+`end` 二选一）**：
  `thscodes` 传 1 个代码走同一条路径（#1/#2/#3 对照可见两种代码数都是同一信封）；单只端点
  （`thscode=`）仍是 #312 透传面用的形态。
- **官方参数级上限**（文档，非实测结论）：批量 `thscodes` ≤10、`limit` 1..20（默认 4）、
  区间跨度 ≤10 自然年且与 `limit` 互斥（混用/半开 → `code=1004`）。本地校验全部在发请求
  之前完成：`--start`/`--end` 必须成对、与 `--limit` 互斥、`end >= start`、跨度 ≤10 自然年
  （超限直接拒，**不试探上游 `1003`**）。
- **区间落库幂等**：业务键仍是 `(thscode, report_period, report_type)`，不删旧键，分批补
  历史安全；库里**无覆盖水位**，最深层只能 `SELECT min(report_period)` 读表得出。
- 本地未验证项：**真实长期稳定性、刷新时点、限流数值一律待验证**（V1，见 ADR 0026 §7）；
  「10 年区间可回补」与「全市场 ≈3,300 请求」只是单轮样本/推算，**日额度未公布** → 先白名单
  5–20 只跑通再分级放量。上述 4 次 + 2026-12-21 区间探针只是单轮样本，不外推。

## 6. 采集节奏与限流（未验证缺省，待验证）

- 复用 ADR 0024 的**未验证缺省**（发送内核 `qstock_core.runtime.fuyao.FuyaoRestClient`）：
  请求**串行**、全程无并发（单线程逐个发）、相邻请求最短间隔 **0.5 秒**；限流预算
  `(1,2,4)` 秒最多 3 次重试（`code=4001` 的 `rate_limited` 与缺失/未知 `message`）；网络
  预算 `(1,2,4)` 秒最多 3 次重试（传输层异常、非 JSON 信封的 HTTP 错误、HTTP 200 非 JSON
  响应体、`5000..5999`）；`daily_limited`（今日额度已上限）、`2003`、其余 `1xxx`/`2xxx`
  立即致命不重试。
- 官方只公布 429+`4001` 与 `rate_limited`/`daily_limited` 语义、**不公布任何数值**；秒限额、
  日额度、并发上限与窗口一律**待验证**，不得写成已验证结论。
- 本命令不占 baostock 实例租约与日预算（ADR 0019）；`--probe` 探测 Key/接口用
  `qstock-scheduler limitpool --probe`（同一 Key、同一服务）。

## 7. 台账与三态契约（ADR 0007）

- 一个报表一条 `collection_log` 行，`section` = **表名**（`income_statement` /
  `balance_sheet` / `cash_flow_statement`），`trade_date` = **执行时刻的上海自然日**
  （报表没有交易日轴，这一列只作「哪天的执行动作」用），`source='fuyao'`，`rows` = 该表本次
  写入行数（upsert 后的实际行数）。
- `detail` 是动作摘要（不是原始响应）：`codes=<去重后代码数> batches=<批次数>
  periods=annual,quarterly limit=4; rows=…; requests=…; request_ids=…;
  partial_error: …`；有去重时追加 `dropped_duplicate_codes=<n>`。
- 三态：有行写 `ok`、三表全无行写 `empty` + `no_data_for_date`、**有失败且该表一行未落**
  写 `error` + `error_kind`（连接级 `upstream_unreachable` / 其余 `fetch_failed`）。
  该表部分失败但已有行落库时，该表记 `ok` 并在 `detail` 里带 `partial_error`。
- **停轮**：缺 Key 或上游 `2003`（配置错误）与 `daily_limited` 立即停止本轮，不再发后续
  请求；未开始的报表按失败记入响应（不写行、不写台账，因为没有任何动作发生）。
- 不并发执行本命令（同账户额度与 `zt_pool`/`hot_pool` 采集共用是推断，未实测）。

## 8. 数据库变更脚本与回滚（AGENTS.md 数据库纪律）

- 新库：`scripts/qstock_schema.sql`（已按 32 表重生成）或 `qstock-scheduler init`。
- 存量库迁移（幂等，`CREATE TABLE/INDEX IF NOT EXISTS`，三张表一次建好）：

```bash
psql "$PG_DSN" -f src/qstock_cli/sql/029_financial_statements.sql
```

- 回滚：`DROP TABLE IF EXISTS income_statement, balance_sheet, cash_flow_statement;`
  （回滚后旧代码仍可运行，新代码写库会报错，须与代码版本配套）。
- 写路径显式 `ensure_schema`（ADR 0022）；存量库手工迁移不写业务数据。
- 生产执行纪律：先记录目标库、窗口（`--codes`/`--period`/`--limit`）、预计请求数
  （报表数 × 报告类型数 × ceil(代码数/10)）、写入表与耗时上限，再执行；`thscodes` 分批
  不得并发跑两份命令。

## 9. 定时任务示例（launchd/cron，用户自行安装）

```cron
# 每周一 06:10 巡检 10 只代表股的最近 4 期（季报/年报披露季会自然拿到新期）
10 6 * * 1  /path/to/venv/bin/qstock-scheduler financials-store --codes 600519,000858,601318,600036,000001,300750,688981,002594,920047,000651 --limit 4 >> /path/to/log/financials.log 2>&1
```

- 报表随披露更新、无「每日一次」概念：重跑按业务键幂等覆盖上游最新值，不新增重复行；因此
  不需要每日守卫，也不接 `close`/`morning` 每日批（两个每日批都不会调用本命令）。
- 每次执行固定 3 × 2 × ceil(代码数/10) 个上游请求（示例 10 只 = 6 个请求），可按周跑。
