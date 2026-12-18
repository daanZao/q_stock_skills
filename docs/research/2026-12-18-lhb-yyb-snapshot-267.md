# 2026-12-18 营业部两榜按交易日快照与上交所情形全量解析（#267 / ADR 0023）

## 范围与结论

- 决策见 [ADR 0023](../adr/0023-lhb-yyb-daily-snapshot-and-sse-coverage.md)：营业部两榜改为
  **按交易日快照**（`trade_date` + `fetch_date`，键 `(trade_date, seat_name)`，按 `trade_date`
  整体替换）；回溯与 staging 不逐日请求，只在运行开始时取一次；上交所交易文件 14 类情形全量
  解析，席位块按情形严格绑定。
- 生产 `qstock_prod` 已应用幂等迁移（`src/qstock_mcp/sql/024_lhb_yyb_trade_date.sql`），并以
  `lhb --start 20261001 --end 20261217 --fallback ths --force` 整窗复跑：51/51 个交易日
  `status=ok`、`failed=0`、`empty_days=0`、**`detail_missing` 98 → 0**、`detail_rows`
  27102 → **32338**。

## 为什么改（一手证据）

- **字段名与语义自相矛盾**：两表此前只有 `fetch_date`，落库写成被请求的交易日——12/12 10:25
  抓的榜标成 `20261211`；`lhb --date 20261020` 今天跑会把今天的排行标成 20261020。上游同花顺
  两榜无日期参数、只有当前快照语义，历史回溯与 staging 干脆不写，生产只积累到 1 天（60/38 行）。
- **上交所只解析了一～四情形**：六～十（连续三日累计类）汇总行多一列 `异常期间`，
  `_SUMMARY_RE` 锚定行尾全不匹配 → 这些情形的 basic 与席位整段丢（10-08 丢 5 只、10-16 丢 2 只）；
  五（无涨跌幅限制首日）汇总行没有偏离值列，同样不匹配；十一/十二（融资买入/融券卖出占比）段
  没有 `1、A股` 小节标记 → 汇总行不被接受，还掉进 `_SEAT_RE` 变成垃圾席位（10-08 的
  `520870 巴西ETF 56.35% 20707187 / 2569.76` 被塞进 600241 的卖出列表）。
- **席位块跨情形串挂**：`_STOCK_RE` 按"最后一个同代码汇总行"绑定；同股在两个情形各有一份席位
  时并进同一父组（603928 买入席位 10 条 = 两个情形各 5 条）→ 触发 `seat_problem`「席位重复」
  整组拒收，另一情形的父组 0 席位。回补窗口 `detail_missing=98` 全部来自这一族问题。

## 改动清单（提交见 issue 完成评论）

- 模型：`dates.last_closed_trading_day`（交易日 15:00 后 = 当日，否则向前最近交易日）；
  `repository.replace_lhb_yyb_day`（按 `trade_date` 整体替换，`None` 保留旧行、`[]` 删空、同席位
  last-wins 去重）；`BOARD_SECTION_TABLES`/`BOARD_QUERY_TABLES` 的 yyb 日期列改 `trade_date`；
  `LHB_YYB_*_FIELDS` 增 `fetch_date` 列。
- 写入路径：`tool_board` 单日 lhb 分支改调 `replace_lhb_yyb_day`（`trade_date=最近已收盘交易日`、
  `fetch_date=今日`，子项失败传 `None`）；`tools_lhb._write_lhb_yyb_snapshot` 在建完 staging 之后、
  正式回溯循环之前取一次快照写入，并在回溯 JSON 里回报 `yyb`（`trade_date`/`fetch_date`/行数/错误）。
- 适配器：`ExchangeLhbAdapter.fetch_yyb()` 供回溯取一次当前快照（不受 `include_yyb` 门控；历史链
  `fetch_lhb` 仍不逐日请求 yyb）。
- 上交所解析：小节归属改为 `1、A股`/`2、B股`/`3、封闭式基金` 三态（无小节标记按 A 股）；
  新增 `_SUMMARY_FLAT_RE` 支持五段无偏离值形态；`_SUMMARY_RE` 允许可选 `异常期间` 尾列；
  汇总行一律不进入席位解析；席位块按 `(section, code, 未绑定)` 一对一绑定，找不到跳过；
  非 A 小节席位块静默跳过不告警。
- 迁移：`024_lhb_yyb_trade_date.sql`（幂等——列已存在即不清空；加 `trade_date`、换唯一键、
  补索引）；`007_lhb.sql` 与 `scripts/qstock_schema.sql` 同步新定义。
- 文档：ADR 0023；数据库字典 yyb 两节与总表；`docs/lhb-source-cli.md`（链序、上交所情形覆盖、
  落库与回滚）；`docs/knowledge-graph.md`；`CONTEXT.md` 新增词条「营业部榜交易日快照」；
  rc1 数据库锚点 yyb 两表 `schema`/`key_columns`/样本 key 同步（样本 `row_hash` 仍为迁移前旧行
  形态的记录值，已在锚点 `note` 标注）。

## 生产执行与核验

- **写前备份**：`files/prod-lhb-refetch-266_20261218/lhb-tables-before.dump`（5 张 lhb 表，
  SHA256 `acc04fae…d2eaa`），写前 `lhb_yyb_capital` 60 行、`lhb_yyb_most` 38 行。
- **迁移**：`psql -v ON_ERROR_STOP=1 -f src/qstock_mcp/sql/024_lhb_yyb_trade_date.sql`
  → 旧行清空（60/38 → 0）、列与键就位，日志 `migration-024.log`。
- **复跑**：`PG_DSN=…/qstock_prod qstock-scheduler lhb --start 20261001 --end 20261217
  --fallback ths --force`，14:10 → 15:02 约 52 分钟；`run.stdout.json` / `run.stderr.log` /
  `run.rc.txt`（exit=0）。回溯首轮日志还暴露「五段无偏离值列」与「非 A 小节席位块告警」两处
  噪音，已在同一次提交里补齐解析规则与单测。
- **水位**：`lhb_basic` 3239 → **3670** 行、`lhb_stock_detail` 27102 → **32338**、
  `lhb_stock_statistic` 43201 → **45823**，三者均 `20261008`~`20261217` 51 个交易日；
  逐日沪深北零缺市场；带序号的上交所情形现覆盖 一/二/三/四/六/七/十一。
- **营业部两榜**：`lhb_yyb_capital` 60 行、`lhb_yyb_most` 38 行（原始 60 行按同席位 last-wins
  去重），均 `trade_date=20261217`、`fetch_date=20261218` —— `trade_date` 是抓取时刻（12-18
  盘中）最近已收盘交易日。
- **上交所 raw 对拍**：`sse_coverage_audit.py` 逐日请求 1 次上交所文件（51 次）比对
  `(code, reason)` 集合 → **51 天 missing=0、extra=0**（`sse-coverage-audit.json`）。
  首版对拍脚本用 `LIKE '6%'` 过滤沪市，漏掉 5xxxxx 的 ETF/基金行，已改为 `6%`/`5%` 并重跑；
  该偏差只影响对拍统计，不影响库内数据。
- **自动化**：`.venv/bin/pytest -q tests/` → 1081 passed；
  `.venv/bin/pytest -q skills/indicator-tools/tests/ skills/daily-review/tests/` → 134 passed；
  `.venv/bin/mypy src/qstock_mcp` → 77 源文件零错误；
  `scripts/qstock_external_contract.py verify` → `ok=true`（外部契约未变）。

## 保留边界

- 营业部两榜按交易日积累，`20261217` 之前的历史交易日没有行（上游不可回补）；`20261218` 及
  之后的当日快照要等收盘后跑一次 `close`/`lhb --date` 才写入。
- 生产库的 `fetch_date` 旧索引名为 `idx_lhb_yyb_capital_date`/`idx_lhb_yyb_most_date`
  （迁移前遗留），新建空库用 `idx_lhb_yyb_*_fetch_date`；语义相同，未做重命名以免引入额外写入。
- `is_trading_day` 的休市表只覆盖到 2026，2027 起须按交易所公告补齐，否则休市日会被当作交易日。
- 非 A 代码（ETF/可转债）保留 basic、跳过席位详情，仍不计入 `detail_missing`。
