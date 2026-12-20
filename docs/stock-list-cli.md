# 股票清单固定入口操作手册（`qstock-scheduler stock-list`）

issue #122（spec #111 长尾验收）：股票清单链的健康巡检与冒烟固定入口。
issue #311（Spec #300 D2）起清单链**主源换为同花顺官方 fuyao
`meta/tickers/list`**，链序 **fuyao → akshare 交易所官网 → baostock**：旧两源保留作
**显式 fallback** 且**不静默**（落到旧源时响应与台账披露「本次清单来自旧源、北交所
覆盖口径不同」）。本入口同时是清单面多源互证（`--check`）的留证工具（fuyao 含北交所
920xxx / akshare 交易所官网腿（bse.cn WAF）/ baostock 无 920xxx 的分工由此可查）。
本手册是该能力的 CLI 入口说明——可重复运行、可挂定时任务；不使用一次性临时脚本。

## 适用场景

| 场景 | 命令要点 |
| --- | --- |
| 清单例行刷新落库（巡检/初始化补清单） | `stock-list`（按 code 幂等 upsert stock_list 并落台账；主源 fuyao） |
| 清单链多源互证（不落库） | `stock-list --check`（逐源独立抓取比对行数/代码集/北交所覆盖） |
| 清单链分工留证 | `stock-list --check`（fuyao 主源 / akshare WAF / baostock 兜底逐源记录） |

## 前置条件

- 已完成 editable 安装：`.venv/bin/pip install -e ".[sources,dev]"`；
- 环境变量 `PG_DSN` 指向目标库（**fetch 模式写 stock_list 并落台账**：
  业务库执行前请阅读下方"回滚方法"；验证/冒烟用测试库，如
  `postgresql://localhost/qstock_test_122`。`--check` 模式不触库）；
- 主源 fuyao 需要 `HITHINK_FINANCE_API_KEY`（仓库根 `.env` 或环境变量，环境变量
  优先）：缺键/上游 `2003` 是**配置错误**，fuyao 该源失败后按链序回退旧源（并在
  响应/台账披露「来自旧源」），不会发无 Key 的请求；
- 数据库表已由 CLI 或空库 `scripts/qstock_schema.sql` 初始化（轻量初始化固定 `qstock-scheduler init`，其他现役 CLI 固定入口保留自身幂等 schema 保障；存量库迁移只经 CLI，MCP 工具不隐式执行 `ensure_schema`）。

## 命令

```bash
# 1. 清单抓取落库（fallback 链：fuyao 主源 → akshare 交易所官网 → baostock；
#    按 stock_code 幂等 upsert；落采集台账 section=stock_list）
PG_DSN=postgresql://localhost/qstock_test_122 qstock-scheduler stock-list

# 2. 多源互证（逐源独立抓取，不落库不写台账）
qstock-scheduler stock-list --check
```

### 主源取数口径（fuyao `meta/tickers/list`）

- `GET /api/meta/tickers/list?asset_type=a-share&limit=10000&offset=0`，循环
  `offset += limit` 直到 `len(item) < limit`（官方取尽规则；#302 单次快照实测
  5,587 条 **1 请求取尽**，保留循环防未来突破 10,000；翻页上限 10 页，超限报错
  不静默截断）；
- 节流与失败处理复用 `FuyaoAdapter._request`（ADR 0024 的**未验证缺省**，待验证）：
  串行、相邻请求最短间隔 0.5 秒（分页之间同守）；`4001 rate_limited` 与网络错误/
  `5xxx` 各一份 `(1,2,4)` 秒最多 3 次重试预算；`daily_limited`、`2003` 与其余
  `1xxx`/`2xxx` 立即致命不重试；
- 映射：`stock_code` ← `ticker`（必须恰好 6 位数字）、`stock_name` ← `name`；
  `thscode`（`600519.SH`/`920xxx.BJ`）↔ 6 位代码纯字符串映射（`exchange ∈
  SH/SZ/BJ`）；非法行（缺 `ticker`/非 6 位/`thscode` 与 `ticker` 不自洽/缺名称/
  重复代码）**跳过并计数**（`disclosure.skipped_rows`/`skipped_reasons`，不伪造）；
  `list_date`/`end_date`/`last_trade_date` 不落列（#311 Q2：schema 不改）。

### 不静默披露（响应 `note`/`disclosure` + 台账 `collection_log.detail`）

- **落到旧源**（`source` ≠ 链首 fuyao，即 akshare/baostock）：`note` 与台账 detail
  写明「本次清单来自旧源 X（非主源 fuyao，主源不可用已回退）：北交所覆盖口径不同
  （baostock 不含 920xxx；akshare 交易所官网源含 bse.cn 北交所腿但可能被 WAF
  拦截致整函数失败）」；`source` 仍如实记具体承载源名；
- **不删缺席行**（#311 Q3）：库内已有而本次响应没有的 `stock_code` **保留旧行**，
  `disclosure.absent_from_source_count` / `absent_from_source_sample` 与 `note`
  披露计数与样本（#302 双向差集事实：仅同花顺 7、仅库内 3，三只全 `*ST`——单次
  快照事实，不裁决）；按 `stock_code` 幂等 upsert，同日重跑幂等；
- **`stock_name` 不覆盖**（#302 §1.5）：同花顺 `name` 是随交易日变化的展示名
  （`XD`/`N` 前缀、`-U/-W/-UW` 后缀、截断、全半角，单次快照 77/5,580 与库内不同），
  upsert 保留库内既有非空名称（`COALESCE(NULLIF(旧名,''), 新名)`），只补空名与新
  代码；名称差异计数进 `disclosure.name_diff_count` / `name_diff_sample` 与 `note`；
- **跳过行**：`disclosure.skipped_rows` / `skipped_reasons` 与 `note` 披露；
  `disclosure.snapshot_ts`/`pages` 记 fuyao `data.timestamp`（秒级 Unix 戳，仅审计）
  与页数。

fetch 模式输出要点：`source`（实际承载源）、`rows_upserted`、`bse_rows`（北交所
4/8/9 开头代码行数——fuyao 主源含 920xxx、baostock 不含，见 `--check` 的
`bse_coverage` 逐源对照）、`attempted_sources`（逐源尝试明细）、`note`（不静默
披露文本，无事项时为 `null`）、`disclosure`（机器可读的差集/名称差异/跳过/回退归因）。
`init` 的清单 part 共用同一实现（`stock_list_refresh.run_stock_list_refresh`），
输出 `source`/`rows`/`note`/`disclosure` 同语义。

check 模式输出要点：`reference_source`（有数据的最高优先级源，#311 起为 fuyao）、
`comparisons`（逐源行数 + 代码集合双向差集样本与计数——清单口径各源不同，差异为
对拍产出非失败信号）、`bse_coverage`（逐源北交所覆盖数）、`note`（三源口径差说明）。

退出码：fetch 模式 `0` = ok 或 empty（上游确认无数据，正常语义非故障；
`1` = 全链失败，台账记 error）；check 模式 `0` = ok 或 mismatch（差异为
产出），`1` = 全部源失败。

## 回滚方法

fetch 模式按 `stock_code` 幂等 upsert `stock_list` 一张表（不清表、不删缺席行、
不动其他表）；需要撤销时从备份恢复该表，或用下列 SQL 按来源清理本次写入
（注意：`source` 记的是最近一次刷新承载源，按它删会一并命中此前同源的存量行，
业务库请优先备份恢复）：

```sql
-- 以输出中的 source 值为准（如 'fuyao'）；先 SELECT 核对将删除的行
SELECT count(*) FROM stock_list WHERE source = '<本次source>';
DELETE FROM stock_list WHERE source = '<本次source>';
```

台账 `collection_log` 为 append-only 审计表，保留记录不删除。
check 模式无任何写副作用，无需回滚。

## 已知现状

- 主源 fuyao `meta/tickers/list` 的**集合差与字段面证据**来自 #302 单次快照
  （2026-12-20 10:27 CST：5,587 条 vs 库内 5,583，交集 5,580，仅同花顺 7、仅库内 3）；
  集合随新股上市与 ST 变动逐日可能变化，**长期稳定性与刷新时点仍待验证**（需 ≥5 个
  交易日复测，见 `docs/research/2026-12-20-fuyao-field-parity-302.md`）。
- 限流秒限额/日额度/并发上限未公布：`FuyaoAdapter` 的 0.5 秒串行间隔与 `(1,2,4)`
  秒退避预算属 **ADR 0024 未验证缺省**（待验证），不是实测结论。
- fuyao 代码表**不含停牌/退市状态**（`end_date`/`last_trade_date` 对 A 股 100% 空，
  无 `tradestatus`）；`stock_list` 仍是「当前参考清单」而非历史 Universe（#311 Q5）。
- 旧两源保留作显式 fallback：akshare 交易所官网源（`stock_info_a_code_name`）含
  北交所腿（bse.cn），其 WAF 拦截 python 客户端可致整函数失败（issue #108）；
  baostock（`query_stock_basic`）不含 920xxx。落到旧源时上面的 `note`/台账 detail
  会点名「北交所覆盖口径不同」，`--check` 的 `bse_coverage` 使逐源覆盖可见。
- efinance（东财）适配器已随 issue #121 整体退役；`stock-list --check` 的逐源
  记录保留其退役前恒失败的留证。
