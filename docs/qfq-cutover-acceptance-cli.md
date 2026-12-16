# 【已退役】生产 qfq 切读验收固定入口（历史 #219）

> **已退役（2026-12-15，#235）**：本命令只服务 #219 一次性生产切读，已退出且不对外提供现役服务。本文、关联 SQL 和执行工件只作历史审计；后续恢复使用既有备份/交付工件，追赶与派生分别走 `qfq-catchup`、`derived-replay`，通用备份恢复后追赶由 #250 承接。

历史 issue #219。该命令曾执行数据库侧只读验收：绑定 #223 冻结交付、#218 生产导入/追赶和派生交付，
重算生产库快照、混合隔离与派生全量机检/抽样。命令不写业务表、不请求上游、不切换读取状态或服务，也不把“验收通过”写成“服务已启动”。

## 适用场景

- 生产 `stock_daily_qfq` 已完成导入与冻结后追赶，准备恢复新模型读取。
- 输入或参考清单变化后，核对生产派生是否已重算并与当前 `stock_list` 一致。
- 切读时冻结 qfq 行数、覆盖、来源、锚日期、pending、混合隔离和 raw 追赶边界证据。

## 前置

1. 目标库 `PG_DSN` 指向生产库；当前数据库名必须与 #218 postflight 一致。
2. #223 根 manifest 为 `status=ok`、`delivery_complete=true`，qfq 家族
   `archive_complete=true`、`production_candidate=true`，默认窗口从 `20120101` 起。
3. #218 postflight 为 `status=ok`、`production_imported=true`、`cutover=false`，
   raw 明确未补冻结截止日前历史。
4. 派生 manifest 已由 #224 `derived-replay --export` 生成，schema 2 的
   `effective_inputs.stock_list` 与生产当前 `stock_list` 行数和内容哈希一致，且 qfq、zt_pool、
   zt_pool 台账快照覆盖实际计算窗口；验收会重算三组快照，缺失或任一哈希/行数/窗口不符即失败。
5. 停服规约仍生效：操作者确认第二套价格服务未提供现役数据，恢复只使用 `query_daily_qfq`。

## 命令

```bash
PG_DSN=postgresql://localhost/qstock_prod \
.venv/bin/qstock-scheduler qfq-cutover-acceptance \
  --source-manifest files/direct-delivery-229_20120101_20261204/manifest.json \
  --production-report files/qfq-production-218_20261207_20261211/qfq-postflight.json \
  --derived-manifest files/derived-delivery-247_20261126_20261211/manifest.json \
  --report-dir files/qfq-cutover-247_20120101_20261211
```

退出码：0 = 全部硬门禁通过；1 = 证据、库状态或派生复核失败；2 = 参数错误。
CLI stdout 只输出摘要和 `snapshot_path`，逐股快照写入报告目录，避免大 JSON 冲击
调用方预算。

## 硬门禁

| 门禁 | 判据 |
|---|---|
| qfq 非空 | 总行数 > 0 且至少一只可用 qfq 股票 |
| 生产报告一致 | 库内 qfq/raw 的行数、股票数、首末日期、flag、pending、隔离股票数与 #218 postflight 一致 |
| raw 边界 | `trade_date <= 冻结截止日` 的 raw 行数为 0；raw 只覆盖冻结后追赶 |
| 混合隔离 | 含 `adjustflag=3` 的股票数等于 #218 postflight 的 `mixed_quarantine_stocks`；每个冻结窗口业务哈希与 #223 一致，整窗 anchor/status 均为 NULL |
| 纯 qfq 锚 | 未隔离股票的 `adjustflag=2` 行不得缺 `qfq_anchor_date` |
| 派生全量机检 | 逐日重算输入完整性和派生结果，行数/内容哈希与交付 manifest 一致 |
| 派生独立抽样 | 固定种子 Python 侧规则复核通过 |
| 有效事实输入 | manifest 的 `effective_inputs.qfq/zt_pool/zt_pool_ledger` 与当前库实际 60/10 日窗逐快照一致；缺失、窗口、列集、行数或内容哈希漂移均拒绝 |
| 有效引用输入 | manifest 的 `effective_inputs.stock_list` 与当前 `stock_list` 一致 |
| 派生窗口 | 派生目标末日等于当前 qfq 最大日期 |

## 输出

报告目录包含：

- `snapshot.json`：切读时冻结版本、当前 `stock_list`、qfq 汇总、逐股覆盖、raw 日计数、pending、58 个混合隔离窗口的哈希核验。
- `derived-verify.json` / `derived-sample.json`：派生全量机检和独立抽样明细。
- `summary.json`：全部门禁、工件 SHA256 和是否 `verified`；`production_cutover` 恒为 `false`，真实 MCP/skill 和服务恢复另行验收。

## 输入变化与派生重放

`stock_list`、qfq、zt_pool 等派生输入变化后，旧 `strong_stocks` 快照不得继续作为
交付证据。生产重放示例：

```bash
QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true PG_DSN=postgresql://localhost/qstock_prod \
.venv/bin/qstock-scheduler derived-replay --start 20261126 --end 20261211 --force \
  --export \
  --backup files/qfq-cutover-219_20120101_20261211/backup/qstock_prod_before_review_inputs.dump \
  --input-manifest files/direct-delivery-229_20120101_20261204/manifest.json \
  --report-dir files/qfq-cutover-219_20120101_20261211/derived-final
```

新 manifest 的 `effective_inputs` 记录实际参与计算的 qfq、zt_pool、zt_pool 台账与 stock_list 快照。根 manifest 仅是冻结基线，不能代替追加后的有效输入证明。重放仍需
`pg_restore --list` 可验证备份，且不修改 qfq/raw 历史。

## stock_list 指数清理

baostock `query_stock_basic` 的 `sz.399xxx` 曾因 `sz.3` 前缀误入股票清单。适配器已在
#219 修复；存量修复使用可重复 SQL：

```bash
# 写前备份（含 schema+data）
pg_dump --format=custom --table=public.stock_list \
  --file=files/qfq-cutover-219_20120101_20261211/backup/stock_list_before_index_cleanup.dump \
  postgresql://localhost/qstock_prod
pg_restore --list files/qfq-cutover-219_20120101_20261211/backup/stock_list_before_index_cleanup.dump

# 只删除 baostock 来源的 399xxx 指数，保留 A 股、北交所和 301661
psql postgresql://localhost/qstock_prod --set=ON_ERROR_STOP=1 \
  --file=scripts/qstock_stock_list_remove_indices_219.sql
```

回滚：`pg_restore --clean --if-exists --dbname=postgresql://localhost/qstock_prod
files/qfq-cutover-219_20120101_20261211/backup/stock_list_before_index_cleanup.dump`。
清理后重跑 `stock-list` 和 `coverage --adj qfq`，确认 `399xxx` 为 0 且新增上市股票
进入覆盖 Universe。

## 边界

- 本命令只做数据库侧只读验收。真实 stdio MCP、indicator-tools、SEPA、daily-review、
  limit-up-analysis 和申万官网 current/trend 需独立执行并保留工件。
- 生产当日 `market_indices`、龙虎榜部分市场等独立采集缺口按实际台账披露；不得用其他价格口径或申万自算补齐，也不得把部分覆盖写成完整。
- active schema 只保留现役 raw/qfq/event/commit 表；通用备份恢复后追赶归 #250，备份/恢复一致性归 #221。本历史命令不执行生产表处置。
