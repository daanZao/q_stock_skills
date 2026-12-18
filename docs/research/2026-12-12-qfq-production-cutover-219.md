# #219 生产 qfq 切读与消费端端到端验收报告

日期：2026-12-12

目标库：`qstock_prod`
结论：**数据库侧切读验收、真实 stdio MCP 和四个 skill 场景通过；生产日线读取已由内部 raw、对外 `query_daily_qfq` 承载。未使用 legacy/hfq 回退。当日指数快照、深所龙虎榜部分数据和申万 20261210 官方空窗明确披露。**

## 1. 前序与阶段完成时间

| 阶段 | 完成时间 | 证据 |
|---|---|---|
| #217 复权核心硬验收 | 2026-12-08 | `verified=true`、`allow_223=true`，干净库三日增量与 18/18 事件通过 |
| #223 直接数据冻结交付 | 2026-12-09 | 根 manifest `delivery_complete=true`，qfq run `direct-20261209T013843Z-89c5e224` |
| #224 派生验证 | 2026-12-10 | 连续窗口重放、全量机检和独立抽样通过 |
| #215/#216 内部消费者与 skills 迁移 | 2026-12-10 | 固定 qfq/raw 读取、四个 skill 仅消费 qfq |
| #220 公共契约收口 | 2026-12-10 | 公共旧 `query_daily`/`query_daily_raw`/`fetch_daily` 退出 |
| 生产重置 | 2026-12-11 15:31 CST 前完成 | #218 操作记录；恢复前的停服/备份由 `files/qfq-production-218_20261207_20261211/backup/qstock_prod_before.dump` 证明 |
| 生产 qfq/参考事实导入 | 2026-12-11 16:44 CST | `files/direct-delivery-229_20120101_20261204/restore_reports/qfq-20261211T074407Z-ec73a09e.json` 与 reference 16:40 |
| 生产冻结后追赶 | 2026-12-11 23:31 CST | `collection_log` 最后 qfq/raw 完成时间；`incremental-summary.json` status ok |
| #219 代码交付 | 2026-12-12 | `qfq-cutover-acceptance`、独立输入修复与文档 |
| 数据库侧切读验收 | 2026-12-12 02:57 UTC（10:57 CST） | `database-acceptance.json`：全部门禁通过 |
| MCP/skill 端到端验收 | 2026-12-12 03:02 UTC（11:02 CST） | `mcp-e2e.json`：新模型消费门禁全部通过 |
| 生产切读完成 | 2026-12-12 03:02 UTC（11:02 CST） | `cutover-state.json`；`qstock_prod` 作为唯一读取库，旧读取不回退 |

## 2. 本票增量

- 新增只读核心 `qfq_cutover.py` 与固定命令 `qstock-scheduler qfq-cutover-acceptance`，绑定 #223 根 manifest、#218 postflight、派生 manifest，在只读事务中生成切读快照并重算派生全量机检/抽样。
- 派生工件新增 `effective_inputs.stock_list`，记录实际参与计算的当前清单行数与哈希，避免 root manifest 与实际读取输入不一致。
- 修复 baostock 股票清单把 `sz.399xxx` 指数误纳入 `stock_list` 的映射缺陷；新增回归测试。
- 交付 `scripts/qstock_stock_list_remove_indices_219.sql`，可重复清理本次误写入的 340 个指数代码。
- 新增手册 `docs/qfq-cutover-acceptance-cli.md`。

## 3. 切读时数据库快照

| 项目 | 结果 |
|---|---|
| qfq | 13,110,852 行、5,226 股、20120104–20261211 |
| 可用 qfq | 5,168 股；58 只混合窗口整窗隔离 |
| adjustflag | `2` 13,104,093；`3` 6,759 |
| 价格来源 | `upstream_qfq` 13,069,376；`raw_identity` 41,476 |
| 锚日期 | 统一锚范围 20261201–20261211；纯 qfq 缺锚 0 行 |
| pending | 0 行；未用清表零 pending 作为健康证据 |
| 最新横截面 | 20261211，5,224 行 |
| raw | 26,123 行，仅 20261207–20261211；冻结截止日前 0 行 |
| 混合隔离 | 58/58 冻结窗口业务哈希不变，anchor/status 全空 |
| stock_list | 5,583 行，哈希 `b6e7de8d…`；`301661` 已纳入 |
| 派生重放 | 20261126–20261211，3,284 行，全量机检 12/12 日、独立抽样 80 项通过 |
| 派生内容哈希 | `49e8c7e6d5dba7d5cba589bf454c2108e219754a03224ba88d0d2ff553e14dd9` |

数据库侧硬门禁：生产报告一致、raw 边界、混合隔离、纯 qfq 锚、派生全量机检、独立抽样、有效清单输入和派生末日全部通过；上游请求 0、业务表写入 0。

覆盖核验使用固定 `qfq` 口径：`301661` 为 complete，5,224 只股票当日 complete；`688121`、`688496` 在 20261211 无行，明确保留为 partial，不写成完整。7 个主要指数在该窗口无缺口。

## 4. 真实 MCP 与 skill 场景

同一 stdio MCP 进程连接 `qstock_prod`，无 baostock 租约：

- 工具总数 18；`query_daily`、`query_daily_raw`、`fetch_daily` 均不存在；`query_daily_qfq` 无 `adj` 参数。
- 600519 返回 382 根 qfq 至 20261211，价格字符串和指标管道通过；000001 用于相关性和偏离值。
- 001239 返回 `mixed_adjustflag`、`count=0`、无部分行；indicator-tools 同样拒绝整窗。
- 生产 pending 为 0，query 返回 `adjustment_pending=false` 和空明细；非零 `factor_unverified`/`reanchor_pending` 分支由核心回归覆盖，不伪造生产 pending。
- 920001 返回 `outside_qfq_universe`/`bse_excluded`，指标保留 Universe 披露。
- MA/MACD/rolling max/min/maxdd/chg/vol_price/corr 与指数 MA/chg 均通过；SEPA 技术输入完整，基本面未请求上游并披露 E 维度缺失。
- 强势股 20261211 为 294 行；涨停池 57 行，昨日连板 21 行，promote 晋级率 33.3333%，梯队由管道输出。
- coverage 读固定 qfq：5,226 只纳入，5,224 complete；`688121/688496` 当日 partial，`301661` complete。两个 partial 进入缺口声明，不以 coverage 退出码 1 冒充全部可用。
- 申万 current 20261211 155 行；历史 trend 20261204 155 行；20261210 官方空返回只披露，未调用自算。
- 复盘数据管道可执行：快照、指数历史、强势股、涨停和申万官网事实接通。`market_indices` 当日快照为空、深所龙虎榜部分详情失败、申万 20261210 trend 空窗均进入 `data_gaps`，不冒充完整。

## 5. 发现、处置与回退边界

1. **生产库缺独立复盘输入**：`market_snapshot/index_daily/market_indices/lhb_basic` 初始为空。写前全库备份 SHA256 `52a5112c…`；经固定入口补齐快照 5,582 行、7 指数 39,437 行和部分龙虎榜。`close --date 20261211` 被实时 section 历史日期防线正确拒绝，未绕过。
2. **`stock-list` baostock 后备误写指数**：340 个 `399xxx` 进入 `stock_list`。先备份 `stock_list`（SHA256 `e42a6223…`），用固定 SQL 精确删除；修复适配器过滤后重跑 `stock-list`，`399xxx=0`，`301661` 保留。
3. **派生输入变化**：清单刷新改变股票名称及新增股名称。生产 `derived-replay --force --export` 重放，新哈希已记录；未沿用旧派生快照。
4. **未决缺口**：当日指数快照、深所龙虎榜部分详情和申万 20261210 trend 官方空窗。均保留台账/缺口披露；下一次实时 close 可自然补齐指数快照，龙虎榜详情由后续固定入口重试。
5. **回退边界**：独立输入可用全库写前备份恢复；`stock_list` 可用表级备份恢复；派生日可按固定事务删除并重放。任何回退都不恢复 legacy/hfq、不从 qfq 反推 raw、不修改旧历史掩盖差异。

`close --date` 对历史的实时 section 拒绝是既有防线，不是本次缺陷；运行前后 qstock-mcp/scheduler 进程均为 0，baostock 租约已释放（当日协议动作合计 14）。停服与切读状态记录见 `files/qfq-cutover-219_20120101_20261211/cutover-state.json`。

## 6. 验证与边界

- 最终核心回归：`.venv/bin/pytest tests/ -q` → **1,106 passed、3 failed，721.81s**。
  - `test_shared_runner_lock_rejects_second_pytest`：runner-lock 文案断言为 #218 已记录的既有失败。
  - `test_sw_current_fallback_uses_qfq_non_price_fields_and_discloses_pending` 与 `TestStrongSelfCalc.test_selfcalc_selects_and_reasons`：在固定点 `cde8e62` 的干净 worktree 单独复跑同样失败，确认为当前日期相关的既有测试问题，不是 #219 回归；本票未修改对应生产代码。
- `qfq_cutover`、派生、适配器聚焦回归：**37 passed**；新增切读验收测试 6 项。
- indicator-tools 与 daily-review skill 回归：**113 passed**。
- mypy：`qfq_cutover.py`、`derived_replay.py`、`scheduler.py`、`baostock_adapter.py` 通过；`repository.py` 仍有既有的 psycopg2 stub 缺失和原第 813 行类型错误，本次新增选择器无新增类型错误。
- 两轴代码评审：Standards 与 Spec 的阻断项均已修复并复审关闭；剩余为非阻断的辅助函数重复和一次生产输入补齐的范围说明，已在第 5 节记录。
- `git diff --check` 通过。
- 真实生产数据库侧 9 项门禁全过；真实 stdio MCP/skill 12 项门禁全过，上游请求 0、数据库写入 0。
- 未执行项：生产 pending 为 0，因此没有真实非零 pending 场景；该分支由自动化测试覆盖，未伪造生产状态。复盘因第 5 节三项独立数据缺口保留降级，不宣称全数据完整。

生产切读完成不等于旧表退出：B0/hfq/state 与旧状态机清理归 #230，物理表删除归 #221。
外部 MCP client 的 `PG_DSN` 必须指向 `qstock_prod` 并重启会话；qstock-mcp 为 stdio、无常驻服务。
