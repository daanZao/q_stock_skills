# qfq-refresh 隔离短窗冒烟（#214）

日期：2026-11-28（Asia/Shanghai）。本记录只代表当次单票短窗样本，不代表 2012 全历史 refresh、全市场性能、长期可用性或生产执行。

## 条件

- 目标库：`qstock_test`；生产写入为 0。
- 固定 CLI：`qstock-scheduler qfq-refresh`。
- 股票：600519；窗口 `20260601–20261119`，171 个自然日，符合不超过 183 天的限制。
- 接口：baostock `query_history_k_data_plus()`，`frequency=d`、`adjustflag=2`；单会话、CLI 自动实例租约，默认协议间隔至少 1.5 秒。
- `--reason="#214 isolated short-window smoke"`；`--max-runtime-seconds=600`。
- 工件：`files/qfq-refresh-smoke-20261128/`。

## 结果

- 状态 `ok`、`stage=restored`，1 次逻辑查询、1 页、3 个协议动作，耗时约 2.0 秒。
- 117 行，首末日期 `20260601/20261119`，anchor=`20261119`，分页完整性为 `complete`。
- 该票运行前无 pending，`pending_cleared=0`；pending 同事务清除及非零计数由 fake + `qstock_test` 测试覆盖，不把本次零计数当作该分支证据。
- 同一工件 resume 返回 `ok/restored`，`skipped_committed=1`、`this_run_requests=0`，预算前后均为 3；未触发上游请求。

## 边界

- 未执行生产清表、生产 refresh、全市场回填或切读。
- 完整 2012 多页响应、失败保留原版和 pending 清除由自动化 fake/暂存测试证明；本次没有真实 2012 请求。
- 单次结果不用于推断长期 TPS、并发上限或全市场工期。
