# #221 生产 `qstock_prod` 备份恢复与隔离验收

2026-12-16。本文记录实际备份、恢复和三级恢复保真检查。结论是：**通用固定入口已实现，生产 `qstock_prod` 的完整备份与隔离恢复通过，#221 的备份恢复、表定义、固定种子抽样和 MCP 查询验收全部满足。** 用户同日明确 `qstock_prod` 就是生产库，纠正此前把 `stock_prod` 当作当前生产库的错误前提；原始实测数据与工件哈希继续有效。

> #239 后复跑提示：下列命令是 #221 执行时点的历史记录。现役 `restore-verify` 还须为目标库显式设置 `MCP_PG_DSN`，供其子 stdio MCP 使用；详见 `docs/restore-acceptance-cli.md`。

## 1. 预检与执行边界

- 来源库为生产 `qstock_prod`。执行时曾因本机不存在 `stock_prod` 而误判验收归属；用户随后明确 `qstock_prod` 的生产库身份，本报告据此纠正结论，不重写任何原始检查结果。
- 本次备份只读生产 `qstock_prod`，目标为新建空专用测试库 `qstock_test_restore_221_20261216`。没有原地恢复或改写生产源库。
- 来源 PostgreSQL 18.7，数据库大小 3,245 MB；22 张现役表全部存在。
- qfq/raw 最大交易日均为 `20261211`，event 最大除权日为 `20261211`，pending 为 0。
- 备份、恢复、结构比较、抽样和 MCP 查询的上游请求数为 0；没有断点续跑或重新采集。
- 恢复失败时的回滚是删除新建隔离库；成功后保留该库和报告供复核。以下耗时只代表本次本机样本，不作为长期性能指标。

## 2. 固定入口与实际命令

```bash
PG_DSN=postgresql://localhost/qstock_prod \
  .venv/bin/qstock-scheduler restore-backup \
  --report-dir files/restore-acceptance-221-qstock-prod_20261216 \
  --seed 221 --sample-size 20

PG_DSN=postgresql://localhost/qstock_test_restore_221_20261216 \
  .venv/bin/qstock-scheduler restore-verify \
  --report-dir files/restore-acceptance-221-qstock-prod_20261216 \
  --mcp-server .venv/bin/qstock-mcp
```

备份阶段使用同一个导出的 `REPEATABLE READ` 快照生成 custom-format 备份、现役表定义和固定种子抽样清单。恢复阶段要求空目标，使用 `pg_restore --single-transaction --exit-on-error`，再复核表定义、抽样键与整行哈希，并启动真实 stdio MCP。完整操作与回滚方法见 `docs/restore-acceptance-cli.md`。

## 3. 备份与恢复结果

- 备份命令：约 55.05 秒，`status=ok`。
- 恢复及三级检查：约 70.76 秒，`status=ok`。
- `backup.dump`：551,374,359 字节；SHA256 `069df9676b3ccb9e6e36d335198232be2c2e7ed4e859f40207446a837a99aacd`。
- 22 张现役表的列、类型、默认值、约束和索引定义全部一致，`mismatches=[]`。
- 22 张表行数全部一致；固定种子在全表业务键排序位置中不重复分散抽样，共抽取 360 行，逐键整行 SHA256 全部一致，`mismatches=[]`。qfq 的 20 个样本分布于 20 只不同股票，避免连续区块抽样只覆盖单只股票。
- 空表 `conclusions`、`market_indices`、`news_items`、`sw_board_valuation` 均显式记录 0 行和空抽样。

| 现役表 | 恢复前后行数 | 抽样行数 |
| --- | ---: | ---: |
| `collection_log` | 57,702 | 20 |
| `conclusions` | 0 | 0 |
| `index_daily` | 39,437 | 20 |
| `lhb_basic` | 23 | 20 |
| `lhb_stock_detail` | 140 | 20 |
| `lhb_stock_statistic` | 22 | 20 |
| `lhb_yyb_capital` | 60 | 20 |
| `lhb_yyb_most` | 38 | 20 |
| `market_boards` | 569,975 | 20 |
| `market_indices` | 0 | 0 |
| `market_snapshot` | 5,582 | 20 |
| `news_items` | 0 | 0 |
| `qfq_backfill_commit` | 5,280 | 20 |
| `stock_daily_qfq` | 13,110,852 | 20 |
| `stock_daily_raw` | 26,123 | 20 |
| `stock_list` | 5,583 | 20 |
| `stock_qfq_event` | 44 | 20 |
| `strong_stocks` | 3,284 | 20 |
| `sw_board_valuation` | 0 | 0 |
| `sw_industry_class` | 12,929 | 20 |
| `sw_industry_meta` | 796 | 20 |
| `zt_pool` | 2,714 | 20 |
| **合计** | **13,840,584** | **360** |

## 4. 真实 stdio MCP 查询

同一 MCP 进程完成 8 个保留数据库查询接口调用，全部 `status=ok`，没有传输失败或工具错误：

| 工具 | 结果 |
| --- | --- |
| `query_daily_qfq` | `count=1` |
| `query_index_daily` | `count=1` |
| `query_sw_board_daily` | 历史 trend 只读，`count=0`，正常响应 |
| `query_snapshot` | `count=1` |
| `query_board_data` | 自动选择有数据的 `market_boards`，`count=155` |
| `query_collection_log` | `count=1` |
| `query_news` | 空表，`count=0`，正常响应 |
| `query_conclusions` | 空表，`count=0`，正常响应 |

## 5. #250 基线接力与已确认阻断

在恢复库实际执行：

```bash
PG_DSN=postgresql://localhost/qstock_test_restore_221_20261216 \
  .venv/bin/qstock-scheduler qfq-restore-baseline \
  --output files/restore-acceptance-221-qstock-prod_20261216/restore-baseline.json \
  --restore-report files/restore-acceptance-221-qstock-prod_20261216/restore-report.json
```

返回 `baseline_misaligned`：

- `688121`：基线日 `20261211`，该股票 qfq 最大交易日 `20261203`。
- `688496`：基线日 `20261211`，该股票 qfq 最大交易日 `20261210`。

这与 #219 已披露的两只当日 partial 股票一致。恢复保真检查证明备份内容被原样恢复，但不能消除来源库既有水位缺口；因此该历史恢复库不能直接进入 #250 追赶。本轮没有放宽门禁、补抓或执行追赶。

## 6. 工件、验收结论与后续边界

原始工件目录：`files/restore-acceptance-221-qstock-prod_20261216/`。

| 工件 | SHA256 |
| --- | --- |
| `backup-manifest.json` | `8e203e9f7be7cccbd74f8e474d71f7e7e84e2f149da52bafa67b80c5af1aefd4` |
| `restore-report.json` | `95cb69ae4d260af9ffc99a390305efc4303d1f52e28f7fd758b5eb8b0cb94caa` |
| `mcp-queries.json` | `28eba7e264e0d6eba0b8ddd68eea67db3ecba3a8f583d13d0e3801f6a7b7cac0` |
| `restore-baseline.json`（失败证据） | `cf809d7e23baa823e04643f6d7111a368c9687870fa059456602602005b59fb5` |

被 `.gitignore` 排除的原始工件由本文记录路径和哈希，供 #240 复核。自动化测试使用真实 `qstock_test`、`pg_dump/pg_restore` 和 stdio MCP，覆盖备份清单、active schema 对照、固定种子分散抽样、非空目标拒绝、22 表结构与抽样、8 个查询以及测试库内 #250 基线接力。实际执行结果：

- `impacted`：`.venv/bin/pytest -q tests/test_restore_acceptance.py tests/test_qfq_restore_baseline.py tests/test_first_run.py`，13 passed，4.62 秒。
- `full` 核心：`.venv/bin/pytest -q tests/`，963 passed，154.27 秒，零失败、零跳过。
- `full` skills：indicator-tools 97 passed（0.06 秒），daily-review 16 passed（0.09 秒）。
- `.venv/bin/mypy src/qstock_mcp/restore_acceptance.py src/qstock_mcp/scheduler.py src/qstock_mcp/qfq_restore_baseline.py` 通过；`git diff --check HEAD` 通过。

生产源库 `qstock_prod` 的备份恢复一致性验收已经完成，#221 可关闭。`qstock_test_restore_221_20261216` 属于专用测试库，工件固化后已于 2026-12-16 销毁；生产 `qstock_prod`、通用测试库 `qstock_test` 和 qfq 测试基准库 `qstock_test_qfq` 未受影响。恢复库的 #250 基线失败只说明来源已有两只 partial 股票时不满足追赶前提，不影响本次恢复保真结论；后续如需追赶，必须先处理这些水位缺口并重新通过基线门禁。实际生产重建、原地恢复或旧库处置仍需独立人工确认。
