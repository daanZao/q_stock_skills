# #435 首步只读探针：20261218 `002045` fuyao 官方连板值

- 任务：issue #435（父 Spec #431 T4 / ADR 0035 §6）。
- 执行时间：2026-12-25 06:34:26 CST（`2026-12-24T22:34:26Z`）。
- 目标：核对 2026-12-18 国光电器 `002045` 的 fuyao 官方 `continue_day_cnt` 等字段是否符合 ADR 0035 §6 / Spec §8 预期（是否为 3）。
- 请求次数：**1 次**只读上游 GET（无重试、无写库、未调用任何数据库写入）。
- 接口：`GET https://fuyao.aicubes.cn/api/a-share/special-data/limit-up-pool`
  - query：`date_ms=1797523200000&page=1&size=200&sort_field=last_price&sort_dir=desc`（上海时区 2026-12-18 零点毫秒戳；`size=200` 为官方上限，本日 `pagination.pages=1`）。
  - 凭证：`X-api-key` 取仓库根 `.env` 的 `HITHINK_FINANCE_API_KEY`（未写入本记录或工件）。
- 响应结果：HTTP **200**、单请求耗时 0.25 s、响应体 20,169 bytes；信封 `code=0`、`message="success"`；`pagination={"total":57,"pages":1,"size":200,"page":1}`；实取 `item` 57 行，`002045` 命中 **1** 行。
- 原始响应工件：`docs/research/2026-12-25-zt-pool-repair-probe-435.json`
  （SHA-256 `d3f13f4629eff3ec9902fa508fe30920bf0d941204dba302a3f9cfd601da9351`）。
- `002045` 原始字段（逐字摘录）：

```json
{"thscode": "002045.SZ", "ticker": "002045", "name": "国光电器", "is_st": false, "is_new": false, "last_price": 13.46, "price_change_ratio_pct": 9.9673, "limit_up_time": "09:25", "limit_up_reason": "AI智能硬件+端侧AI+股权激励", "continue_day_text": "3连板", "continue_day_cnt": 3, "seal_money": 34993268, "max_seal_money": 767427284.0, "open_times": null}
```

## 结论

- `002045` 于 20261218 的 fuyao 官方 `continue_day_cnt=3`、`continue_day_text="3连板"`、`is_st=false`、`is_new=false`，与 ADR 0035 §6 / Spec #431 §8 的预期一致（12-16/17/18 真实连板 1/2/3，旧 `ths` 源 `consecutive_boards` 虚增为 3/4/5 属待修复旧行）。
- 探针通过，未触发「与预期不符则停止修复并回 Spec 纠偏」分支；本票继续实现并测试 `zt-pool-repair` CLI，但**不在本票执行生产修复/写生产库**。
- 本记录只代表 2026-12-25 06:34 CST 单次、单日、单端点样本，不外推 fuyao 长期可用性/限流数值/全池稳定性（官方只公布限流机制、未公布数值；参数仍按未验证缺省处理）。
