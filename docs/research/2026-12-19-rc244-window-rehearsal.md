# #244 缩放窗口库：外部源取数 + 与 prod 逐表逐日对拍（2026-12-19）

结论文档。目的：用**外部数据源真实抓取**建一个缩小窗口的专用测试库，验证结构重构后
「典型 CLI→DB→MCP 流程」仍正常，并与生产库按逻辑对齐窗口做全量整行对拍。

## 1. 范围与预检

- 目标库：`qstock_test_rc1`（专用测试库，schema 由 `scripts/qstock_schema.sql` 空库快照建，
  22 表 / 14 序列，0 上游请求）；回滚 `DROP DATABASE qstock_test_rc1 WITH (FORCE)`。
- 窗口：`20261214`–`20261218`（5 个交易日）；对拍对象 `qstock_prod`（当前最大交易日 `20261218`）。
- code 子集：000001、000002、300750、600519、600036、601318、002594、688111、000858、603259。
- baostock 当日额度起始 `0/45000(警告)/50000(停止)`，无既有租约。
- 运行工件：`files/rc244-window-rehearsal/`（本地、gitignored）。

## 2. 实际执行与结果

| # | 命令 | 结果 | 上游/耗时 |
|---|---|---|---|
| 1 | `qfq-backfill --codes <10> --start 20261214 --end 20261218` | ok；10/10 提交，50 行 qfq | 12 协议动作，`budget 0→12`，4.9s |
| 2 | `index --start 20261214 --end 20261218` | ok；7 大指数 × 5 行 = 35 | 腾讯源，2.6s |
| 3 | `lhb --date` × 5 天（20261214–20261218） | 5/5 ok；`lhb_basic` 70/79/71/67/75、`lhb_stock_detail` 630/750/670/630/700 | 交易所官方，约 2 分钟/天 |
| 4 | `backfill --source sw --start 20261214 --end 20261218` | **error**：申万官网 swsresearch current(L1) 抓取失败 → `market_boards` 0 行（代理与直连均 `508`，重试仍失败） | 未取得数据 |

### 2.1 偏离预检（已停止/降级，非代码缺陷）

1. **`lhb --start --end` 历史回溯未跑**：`fetch_lhb_backfill` 固定把回看起点前推
   `LHB_STATISTIC_WINDOW_DAYS = 60` 日历日（`src/qstock_cli/tools_lhb.py:326`）→ staging
   实为 42 个交易日（首日已耗 2m11s，整体约 84 分钟）。按预检停止条件终止，**未写入任何行**；
   改用 `lhb --date <D>` 单日模式铺满 5 天。
2. **申万官网与同花顺不可达**：本机系统代理 `127.0.0.1:7897` 对 `swsresearch.com` `508`/超时，
   `data.10jqka.com.cn` 403（直连同为 `508`）。`market_boards` 本轮未取；`lhb` 深市历史
   同花顺主采不可用（见 §3.1）。

## 3. 与 prod 的逐表逐日对拍（全量整行，不抽样）

对齐规则：每表取**新库在窗口内实际存在的交易日**，同 key、整行逐列比较。

| 表 | 新库行 | 对齐后一致 | 差异定位 |
|---|---|---|---|
| `stock_daily_qfq` | 50 | 开高低收量 50/50 相等 | 仅溯源列 `value_origin`（`upstream_qfq` vs `raw_identity`）、`is_st`（0 vs NULL）、`qfq_anchor_date`；11/50 行 `amount` 相对差 ≤ `2.2e-16`（浮点噪声） |
| `index_daily` | 35 | 35/35 | 仅自增 `id` 与时间戳 |
| `lhb_basic` | 362 | **20261218：75/75 全等** | 20261214–17 为**来源差**（见 §3.1），不可逐字对拍 |
| `lhb_stock_detail` | 3380 | **20261218：700/700 全等** | 仅代理键 `lhb_basic_id`（自增）与 `created_at`；1214–17 同 §3.1 |
| `lhb_stock_statistic` | 525 | 20/68（1218 日） | 3 月累计列 `appear_count_3m`/`buy_amount_3m`/`sell_amount_3m`/`net_buy_3m` 不同：缩放库无 60 日历史；prod 同日 1021 行、5 日 4981 行（人口更广） |
| `market_boards` | 0 | — | 上游不可达，未取 |

### 3.1 lhb 1214–17 的差异是来源差，不是行为偏移

- prod `collection_log`：1214–17 `szse_primary=ths(34/44/38/39 行)`、`detail_source=ths+exchange`
  → 深市走**同花顺主采**；仅 `20261218` 无 `szse_primary`，`detail_source=exchange`（官方）。
- rc1 `collection_log`：5 天全是 `source=exchange`（同花顺在本机 403/代理不可达，落到官方）。
- 表现即 `lhb_reason` 文案不同（同花顺通用口径「日涨幅偏离值达7%的证券」vs 深交所官方数字
  口径「日价格涨幅偏离值达到9.36%」），以及股票集合不同（rc1 70/79/71/67 vs prod 66/78/68/63）。
- 两边各自都来自有效上游；**两边同为官方的 20261218 逐字全等**，故这是来源可信度差异，
  不是重构回归。要消除需 prod 侧同源官方行（不存在）或 rc1 侧同花顺（本机不可达）。

### 3.2 其他表

0 行：`stock_daily_raw`（`daily` 子命令只有 `--check` 只读模式、**不写库**，raw 只能经
`morning`，而 `morning` 在空库会触发 2012 起全窗初始化，跳过）、`market_snapshot`、
`market_indices`、`sw_industry_class`、`sw_board_valuation`、`sw_industry_meta`、`stock_list`、
`strong_stocks`、`zt_pool`、`stock_qfq_event`、`news_items`；
非 0：`collection_log` 23、`qfq_backfill_commit` 10、`conclusions` 1（MCP 写入，见 §5）、
`lhb_yyb_capital` 60、`lhb_yyb_most` 38（同花顺部分日成功，D 类当前型，不参与对拍）。

## 4. 表定义对拍（新库空库快照 vs prod 实库）

- 现役 22 表的列名/类型/默认值/索引一致；`lhb_yyb_capital`、`lhb_yyb_most` **列顺序**不同
  （prod 为 `ALTER TABLE ADD COLUMN` 追加 `trade_date` 于末位；空库快照排在 `id` 之后），语义无差。
- **索引名漂移（记录在案）**：prod `idx_lhb_yyb_capital_date` / `idx_lhb_yyb_most_date`，
  空库快照 `idx_lhb_yyb_capital_fetch_date` / `idx_lhb_yyb_most_fetch_date`。
  迁移路径与 `scripts/qstock_schema.sql` 快照命名不一致，不影响读写。
- prod 保留 5 张**退役残表**（`stock_daily`、`stock_daily_hfq`、`stock_adjust_factor`、
  `stock_adjustment_switch_state`、`stock_factor_state`），不在现役 22 表内（#234/#236 非目标：不物理删除）。

## 5. MCP / CLI 冒烟（真实 stdio）

- `tools/list` = 13 工具，两库一致。
- 只读工具（新库）8/8 `status=ok`：`query_daily_qfq`(5)、`query_index_daily`(5)、
  `query_board_data`(lhb_basic 75)、`query_snapshot`(0)、`query_sw_board_daily`(0)、
  `query_collection_log`(5)、`query_news`(0)、`query_conclusions`(0)。空表 `ok` 属契约允许。
- 同一套调用对 prod：`query_snapshot` 5（limit 5）、`query_conclusions` 4，其余计数一致。
- **写例外路径**：`save_conclusion`（stock/000001/20261218/rc244_smoke）→ `outcome=inserted`，
  `query_conclusions` 读回 1 行；`conclusions` 是 MCP 允许写的两表之一，prod 未被触碰。
- CLI 纯读 `coverage --start 20261214 --end 20261218 --adj qfq`：`index_daily` 7 指数全 `ok`，
  `lhb` 5 日 5 `ok`，`stock_daily`/`zt_pool`/`strong_stocks`/`sw_board_valuation` gap（未取数据）
  → `gaps: 20`，退出 1；gap 与「本轮实际取到的表/天」吻合。

## 6. 未做与后续

- `market_boards` 对拍：待 `swsresearch` 可达后重跑 `backfill --source sw --start --end`。
- `lhb` 历史回溯模式（42 交易日 staging）未跑；`stock_daily_raw` 未覆盖（见 §3.2）。
- `lhb` 1214–17 若要逐字对拍，需要同花顺可达（rc1 侧）或 prod 侧补官方历史行。
- #244 的「RC 锚点对照」独立于本次演练，按既定方案另记：SQL/DDL 字面量跨重构对比 +
  现有 4 门禁 + 按内容复用 #221/#240 证据。
- 回滚：`DROP DATABASE qstock_test_rc1 WITH (FORCE);`（本轮结束保留待确认）。

## 7. 判定

**结论：本演练通过 —— 在覆盖范围内，无未解释差异。**

| 项 | 覆盖 | 说明 |
|---|---|---|
| CLI 写路径（外部源 → 库） | ✅ | `qfq-backfill --codes <10>` / `index` / `lhb --date` × 5 |
| 与 prod 全量整行对拍 | ✅ | `stock_daily_qfq` 50/50、`index_daily` 35/35、`lhb_basic` 1218 75/75、`lhb_stock_detail` 1218 700/700 |
| MCP 只读工具 | ✅ | 8/8 `status=ok`，计数与 prod 一致；`tools/list` 13 工具两库一致 |
| MCP 写例外 | ✅ | `save_conclusion` → `query_conclusions` 往返；prod 未触碰 |
| CLI 纯读 `coverage` | ✅ | gap 与实际取到的表/天吻合 |
| `market_boards` 对拍 | ❌ 未覆盖 | 申万官网 `508` 不可达（代理与直连） |
| `stock_daily_raw` | ❌ 未覆盖 | `daily` 只 `--check` 不写库；raw 仅 `morning` 可写且带 2012 全窗初始化陷阱 |
| `lhb --start/--end` 历史回溯 | ❌ 未覆盖 | 60 日历日 staging = 42 交易日 ≈84 分钟，按预检停止 |
| `zt_pool` / `strong_stocks` / `sw_board_valuation` / `market_snapshot` 等 | ❌ 未覆盖 | 上游只有「当前」，不能回溯补 |
| #244 其余三条验收（全量回归、干净构建安装、RC 锚点对照） | ❌ 不在本演练 | 另行执行与记录 |

- **未解释差异：0**。已解释差异见 §3（qfq 溯源列与浮点噪声、`lhb_stock_statistic` 3 月累计列、lhb 1214–17 来源差）与 §4（`lhb_yyb_*` 列顺序）。
- 本演练**不**证明「22 表全部对拍通过」，也不替代 #244 的其余验收条目。
- 演练中暴露的独立问题已另开票：#283（prod `lhb_yyb_*` 旧索引名与迁移/空库快照不一致）。
