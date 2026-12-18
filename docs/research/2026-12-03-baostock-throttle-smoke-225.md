# baostock 协议级随机节流短窗探针（#225）

日期：2026-12-03（Asia/Shanghai）。本记录只代表当次单票短窗样本，不证明 50–888ms 的长期安全性、全市场性能、TPS 或上游 SLA。

## 条件

- 目标库：`qstock_test_qfq_probe_225`，新建隔离测试库；未连接或写入 #211 的 `qstock_test_qfq`。
- 固定 CLI：`qstock-scheduler qfq-backfill --codes 002529 --start 20261120 --end 20261201 --max-runtime-seconds 120`。
- 接口：baostock `query_history_k_data_plus()`，frequency=d、adjustflag=2；单会话串行，CLI 自动实例租约。
- 正常节流：`ThrottlePolicy(algorithm=uniform_v1, min_ms=50, max_ms=888, seed=7773078460705995014)`。
- 工件：`files/qfq-backfill-throttle-probe-225/`。

## 结果

- 状态 `ok`、`stage=ingested`，run_id=`qfq-20261203T052839Z-24fe067d`，耗时约 1.8 秒。
- 002529 共 8 行、1 页，首末日期 `20261120/20261201`，anchor=`20261201`，来源 `upstream_qfq`。
- manifest `schema_version=2`，冻结 50–888ms、seed 和 `run_created` 策略历史。
- `actions.jsonl` 记录 3 个协议动作：login/query/logout，实际等待分别为 `0.0s`、`0.0s`、`0.041739s`；query 前没有额外等待不表示未执行策略，因为前序动作已经消耗了对应间隔。
- 预算从 1112 增至 1115（login/query/logout 共 3 个协议动作）；没有翻页和连接失败。
- 会话关闭和租约释放成功，最终 `leased=false`、`lock_present=false`。

## 边界

- 未执行 #211 resume，未清理或重抓其已提交股票。
- 未验证 50–888ms 的长期安全性、最小间隔、TPS、并发上限或全市场工期；单次成功不能替代后续运行观测。
- 连续连接失败熔断由 fake/异常注入自动化测试证明，本次真实探针未制造上游故障。
