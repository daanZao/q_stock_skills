# 股票清单换主源（#311）：实现与样本条件说明

- **日期**：2026-12-20
- **票**：#311（Spec #300 D2：`stock_list` 主源换 fuyao `meta/tickers/list`；Blocked by #302）
- **分支**：`feat/311-stock-list-fuyao`
- **纪律**：**本次实施零真实上游请求**——不触 fuyao / akshare / baostock，不写
  `qstock_prod`，不占 baostock 租约/日预算；测试全部 fake 注入 + 手写 fixture +
  真实 PG 测试库（`qstock_test*`）。本文件只记实现口径与「样本条件引用」，**不含
  任何新实测结论**。

## 1. 取数口径与样本条件的唯一来源

本轮**没有做新的实采**。`meta/tickers/list` 的字段面、集合差、`name` 展示名问题、
`exchange` 与代码前缀一致性等一手证据**全部引用 #302 报告**：
`docs/research/2026-12-20-fuyao-field-parity-302.md` §1 与 §4.1。

引用时的**样本条件**（照抄 #302，不得读作长期结论）：

| 项 | 值 |
| --- | --- |
| 上游请求 | 1 次（2026-12-20 10:27:06 CST，`asset_type=a-share&limit=10000&offset=0`） |
| 结果 | HTTP 200 / `code=0`，`item.length=5,587 < limit=10000` → **1 请求取尽** |
| 库内基准 | `qstock_prod.stock_list` 5,583 行（`baostock` 5,224 + `akshare` 359）只读盘点 |
| 集合差 | 交集 5,580；仅同花顺 7；仅库内 3（全 `*ST`：002717 / 688121 / 688496） |
| 名称差异 | 77 / 5,580 与库内不同（XD 前缀 5、`-U/-W/-UW` 46、`N` 前缀 1、截断 3、全半角 21、ST 标记 2 有重叠） |
| 字段空值率 | `thscode`/`ticker`/`name`/`exchange`/`asset_type`/`currency` 0%；`list_date` 0.07%；`end_date`/`last_trade_date`/`last_delivery_date` 100% 空 |
| 时长/间隔 | 单次响应耗时 5.436s；本端点只发 1 次，无相邻请求 |

**这些是 #302 单次快照的事实，不外推为长期稳定性**：清单集合随新股上市与 ST 变动
逐日变化，刷新时点与长期稳定性**仍待验证**（需 ≥5 个交易日复测）。

## 2. 实现口径（本轮拍板与落地）

1. **链序**：`adapters.default_adapters` = **fuyao → akshare → baostock**（#311 Q1）。
   旧两源保留作**显式 fallback**；efinance 仍退役（#121）。`FuyaoAdapter.fetch_stock_list` /
   `fetch_stock_list_result` 直接复用既有 `_request`（串行 0.5s 最短间隔 + 限流/网络
   两份 `(1,2,4)` 秒最多 3 次重试、`daily_limited`/`2003`/其余 `1xxx`/`2xxx` 立即
   致命）——**参数仍是 ADR 0024 的未验证缺省（待验证）**，本轮未实测任何限流数值。
2. **取尽规则**：需求侧按官方文档「循环 `offset += limit` 直到 `len(item) < limit`」
   实现（本轮同花顺样本 5,587 < 10,000 只需 1 次），另设翻页上限 10 页防御
   （超限报错不静默截断）。
3. **映射层**：`thscode`（`600519.SH`/`920xxx.BJ`）↔ 6 位 `stock_code` 纯字符串映射
   （`exchange ∈ {SH,SZ,BJ}`）；`ticker` 必须恰好 6 位数字（不 `zfill`）；
   缺 `ticker`/非 6 位/`thscode` 与 `ticker` 不自洽/缺名称/重复代码的行**跳过并计数**
   （`skipped_rows`/`skipped_reasons` 进响应披露与日志），不伪造。
4. **不落列**：`list_date`/`end_date`/`last_trade_date`/`last_delivery_date` 不进落库
   行（#311 Q2；schema 不改）。
5. **不静默披露**：落到旧源（`source` ≠ 链首 fuyao）时，
   `fetch_chain.legacy_stock_list_note` 生成「本次清单来自旧源 X（非主源 fuyao）：
   北交所覆盖口径不同…」，由 `stock_list_refresh.run_stock_list_refresh` 写进**命令
   响应 `note`/`disclosure` 与 `collection_log.detail`**；`source` 仍如实记具体
   承载源名。
6. **写入语义**（`stock_list_refresh` + `repository._UPSERT_STOCK_LIST_SQL`）：
   - 按 `stock_code` 幂等 upsert，**不删缺席行**（#311 Q3）：库内已有而本次响应没有
     的代码保留旧行，缺席计数/样本进 `disclosure.absent_from_source_*` 与 `note`；
   - **`stock_name` 不覆盖库内既有名称**（#302 §1.5 的 `name` 是展示名的硬约束）：
     `COALESCE(NULLIF(旧名,''), 新名)`，只补库内空名与新代码；名称差异计数进
     `disclosure.name_diff_count` 与 `note`；
   - 新采集的全集断言按 #302 的 5,587 口径，不沿用旧库 5,583。
7. **校验与证据**：fake 注入 + 真实 PG 测试库；fixture
   `tests/fixtures/fuyao/tickers_list.json` **按官方文档字段形状手写**（非真实
   响应录制，无凭据）；测试 `tests/adapters/test_fuyao_stock_list_adapter.py`（映射/
   分页/跳过/错误预算）、`tests/cli/test_stock_list_refresh.py`（链序/披露/幂等/
   不删缺席/名称策略）、`tests/cli/test_stock_list_parity.py`（`--check` 参考源
   fuyao）；`tests/infra/test_core_import_boundaries.py` 与
   `tests/integration/test_external_contract.py` 均无变化（命令集/工具集未动）。

## 3. 仍未验证 / 未执行

- **真实上游复测**：0 次（本轮预算 0）。`meta/tickers/list` 的长期稳定性、刷新
  时点、集合逐日变动、限流数值/日额度/并发上限、分页在第 2 页的真实行为**保持
  「待验证」**；先落库/生产切换验收由协调者另排（本分支不触 `qstock_prod`）。
- `list_date` 落列（历史 Universe）未做（#311 Q2/Q5 明确非目标，另立票）。
- `stock_daily_raw` 主源未动（D1）。
