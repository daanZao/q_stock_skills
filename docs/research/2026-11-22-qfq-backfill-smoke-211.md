# qfq-backfill 两票真实样本演练（#211）

日期：2026-11-22（Asia/Shanghai）。范围：**2 只股票**的 `qstock-scheduler
qfq-backfill` 真实 baostock 初始化 + 同 manifest resume。它只证明命令/租约/
预算/提交/工件链路可用，**不是全市场演练**，不外推全市场工期、覆盖或长期 TPS。

> 2026-11-22 后续决策：默认起点改为 **2012**；本报告的 2005 窗口是“全历史扩展”
> 样本，不是默认窗口。默认 2012 的样本见后续运行/演练报告。

## 条件

- 目标库：`qstock_test_qfq_smoke`（专用演练库，不与 pytest 的 `qstock_test`
  共用；库由维护连接创建，pytest 不清理该库）。
- 股票：`600519`、`000001`；窗口 `20050101`~`20261119`；`--throttle 1.5`。
- 运行工件：`files/qfq-backfill-smoke-211d/`（`files/` 已 gitignore）。
- 租约：CLI 首次实际抓取时自动 acquire，结束时释放；演练期间无其他 baostock
  进程并发。

## 结果

| 股票 | 行数 | 首日 | 末日 | anchor |
| --- | ---: | --- | --- | --- |
| 600519 | 5,313 | 20050104 | 20261119 | 20261119 |
| 000001 | 5,313 | 20050104 | 20261119 | 20261119 |

- 首次运行：`status=ok, stage=ingested`；2/2 committed；0 failed；2 次逻辑查询、
  6 页、7 个协议动作；预算 16→23；耗时 25.2 秒。
- `qfq_backfill_commit` 2 行，`rows/first/last/anchor` 与表内一致；`collection_log`
  2 条 `ok` 审计行。
- resume：同一 manifest，`status=ok`；`this_run_requests=0`、`protocol_actions=0`，
  `skipped_committed=2`；summary 累计 `requests=2`、`pages=6`、`protocol_actions=7`；
  `stock_daily_qfq` 行数与哈希保持不变。
- 工件：`manifest.json`、`preflight.json`、`requests.jsonl`、`progress.jsonl`、
  `stocks/<code>/{response.json.gz,validation.json,commit.json,state.json}`、
  `failures.csv`（仅表头）、`stock_hashes.csv`、`summary.json` 均存在且可读。

## 边界与未完成

- 仅 2 只股票；未验证全市场 Universe、北交所排除后的完整计数、退市/新股/停牌
  边界、失败清单规模、~1–2 千万行写入和 12–21 小时量级演练。
- 未执行全市场测试库演练；按 #211 决策，它与 #214 解耦并单独排期。
- 本演练只写隔离库，生产业务库写入为 0；不能据此声明生产可用、硬验收通过或
  切读完成。
- 首次在 workspace-write 沙箱下因 baostock 租约文件位于 `~/.qstock-mcp` 被拒绝，
  该失败不计为演练结果；正式结果取放开该目录访问后的上述运行。

## 2012 默认窗口样本（同日补跑）

默认起点改为 2012 后，在干净专用库 `qstock_test_qfq_2012` 重跑同样两票：

- 命令：`qfq-backfill --codes 600519,000001 --start 20120101 --end 20261119 --throttle 1.5`
- 结果：`status=ok, stage=ingested`；2/2 committed；2 查询 / 4 页 / 5 协议动作；
  预算 42→47；21.3 秒。
- 表内：两票各 **3,612 行**，`20120104`~`20261119`，anchor `20261119`。
- `qfq_backfill_commit` 两行，`window_start=20120101`、`window_end=20261119`，
  行数/首末日期与表内一致。
- 工件：`files/qfq-backfill-smoke-211g/`。

与 2005 窗口相比，单票行数 5,313→3,612、页数 3→2；按此样本，长历史票约 10 秒/票，
全市场演练仍需要数小时到十几小时，但比 2005 窗口少约三分之一。默认窗口仍不等于
全市场覆盖证明，AC4 报告需另行产出。
