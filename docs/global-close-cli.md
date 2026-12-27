# 海外收盘锚点 CLI 手册（`global-close`，issue #436）

适用场景：每日采集固定 23 只美股标的的**正式收盘**原始事实到 `overseas_daily`（业务日期为美股交易日，单位/日期语义见 [数据库字典](database-dictionary.md) `overseas_daily` 节与 [ADR 0038](adr/0038-overseas-close-anchor.md)）。本命令是**独立顶层命令**，不塞进 `morning` / `close` 的 section，不改 ADR 0029 契约与 A 股目标日语义；非核心「海外先行变量」，缺失或滞后只披露，不阻断收盘复盘就绪。

## 1. 数据源与固定白名单

- **唯一自动源：新浪**（纯公开、零配额、无密钥；不占 baostock 实例租约/日额度，不占妙想配额）。
  - 缺省最新日：1 次 `hq.sinajs.cn` 批量报价（**必须带 `Referer: https://finance.sina.com.cn`**，缺失实测 403）+ 逐标的（23 只）新浪日 K 交叉核对。
  - 历史日：逐标的新浪日 K `US_MinKService.getDailyK`（单票一次返回全历史；`num/count` 截断参数实测无效，不传）。
  - 腾讯 `qt.gtimg.cn` 只作显式人工对拍/文档参考（缺 `usSOX`、`usHXC` 仅两位小数、美股 K 线无历史），不进自动链、不自动 fallback；妙想 `mx-data` 不进海外自动采集链（不触碰 ADR 0005）。
- **固定 23 只白名单**（规范大写 `instrument_code`，不可配置扩大）：
  - 指数 4：`SOX`（费城半导体）、`IXIC`（纳斯达克综指）、`SPX`（标普500）、`HXC`（纳斯达克中国金龙）；
  - ETF 1：`IWM`（罗素2000 ETF）；
  - 个股 18：`NVDA`、`TSM`、`ANT`、`MU`、`SPCX`、`AAPL`、`TSLA`、`AMD`、`AVGO`、`AMZN`、`META`、`SNDK`、`GOOGL`、`MSFT`、`WMT`、`NFLX`、`CRWV`、`PLTR`。
- **上游符号映射只在适配层**（`src/qstock_cli/adapters/sina_overseas_adapter.py`），不入业务键：报价 `gb_sox`/`gb_ixic`/`gb_inx`（标普，**不是**空的 `gb_spx`）/`gb_$hxc`（金龙，**不是**另一只证券 `gb_hxc`）/`gb_<ticker小写>`；日 K `.sox`/`.ixic`/`.inx`/`.hxc` 与 `<ticker小写>`。不纳入 `NDX`（与 `IXIC` 重叠），不用 ETF 替代 `SOX`。
- **历史深度**以上游实际返回为准（各标的起点不同，如 `ANT` 2026-11-19 起），**不宣称自上市日起全量**。

## 2. 用法与参数

```bash
# 缺省：当前最近已收盘美股交易日（1 次批量报价 + 逐标的 23 次日 K 交叉核对）
.venv/bin/qstock-scheduler global-close

# 只采白名单子集（冒烟/小范围；非白名单直接拒绝，零请求零写）
.venv/bin/qstock-scheduler global-close --codes SOX,NVDA

# 单日历史回补（走日 K 路径；与 --start/--end 互斥）
.venv/bin/qstock-scheduler global-close --date 20261223

# 历史区间回补（闭区间，按美股交易日过滤；逐标的日 K 全历史）
.venv/bin/qstock-scheduler global-close --start 20261201 --end 20261223
```

- 参数校验在连库/发请求前完成：`--date` 与 `--start/--end` 互斥；`--start`/`--end` 必须成对且 start ≤ end；日期非法、`--codes` 非白名单/空列表 → `status=error`、`error_kind=invalid_args`，**零上游请求、零业务写入、零重试**。
- 缺省模式（quote）：报价批量请求 1 次，候选交易日取报价 `f25` 解析出的美东日期；逐标的取日 K 交叉核对；**写前硬门禁**：日 K 最新行日期 `d` 必须等于报价美东交易日，且 `f25` 解析的收盘时间不晚于当前时刻（已收盘）才允许写；不一致/未收盘该标的拒写（`date_mismatch` 零写该行），不采用 A 股交易日或「A 股日 −1 自然日」推算。
- `--date` / `--start --end`：走日 K 路径（逐标的一次全历史响应，只落给定美股交易日闭区间内的行）；不改写区间外行。
- CLI 返回 JSON（`job=global-close`），退出码：`status=ok`（含 `empty_kind=no_data_for_date` 的正常空数据）→ 0；`status=error` 或参数校验失败 → 1；argparse 参数形态错误 → 2。

## 3. 日期、时区与单位口径

- `trade_date` = **美股（America/New_York）实际交易日** `yyyymmdd`（报价 `f25` / 日 K `d` 上游自证）。`collection_log.trade_date` 用同一美股交易日（历史区间回补记区间尾日）。
- `quote_time`：报价行用 `f25`（如 `Dec 23 04:00PM EST`）正则解析月日与 12 小时制时间后挂 `ZoneInfo("America/New_York")`（自动 EST/EDT）转 UTC 存 `timestamptz`；**禁止固定 UTC−5**；提前收盘日照实存上游实际时刻（如 `Dec 24 01:00PM EST` → 18:00 UTC），不硬编码 16:00。`f3` 北京时间刷新戳只作年份锚点、**不作交易日依据**；`f24` 盘后时间不采用。日 K 回补行 `quote_time` 恒 NULL。
- 价格：保留美元/点位原值（不复权、不换算人民币）；报价 4 位小数、日 K 2 位小数。
- `volume`：股（ADR 0008）；`amount`：**万美元**（上游美元成交额 ÷10000，遵循 ADR 0006 万元单位、币种仍 USD、不换算人民币）。
- **指数行 `volume`/`amount` 恒 NULL**（上游 `.sox`/`.hxc` 恒 0 或与快照不一致，不落 0 冒充成交）；ETF/个股上游 0/缺失 → NULL。
- 报价行 `pre_close` / `change_percent` / `quote_time` 由官方字段（`f26`/`f2`/`f25`）填写；**日 K 回补行这三列必须 NULL**（禁止用不复权相邻收盘硬算——拆股日会产生 −90% 假跌幅；DDL CHECK 强制）。报价行无成交额字段 → `amount` NULL 不伪造。

## 4. 写库、幂等与防降级

- 唯一写入口：`qstock_cli.tools_overseas.fetch_overseas_daily` → `repository.upsert_overseas_daily_rows`；业务键 `(instrument_code, trade_date)` 幂等 upsert。
- **防降级**：已有 `fetch_method='quote'` 的行，后续 `daily_k` 重跑不得覆盖 OHLC 精度/官方字段或降级 `fetch_method`（整行保留，响应 `protected_rows` 与台账 `detail` 的 `protected_quote_rows=N` 披露）；反过来 `daily_k → quote` 允许用报价行补齐 4 位小数 OHLC 与 `pre_close`/`change_percent`/`quote_time` 并升级 `fetch_method='quote'`。`quote → quote` 同日重跑覆盖为最新报价。
- 写路径显式 `ensure_schema`（幂等；CLI 写前执行）。采集台账 section = `overseas_daily`、`source='sina'`；
  - 有落库行 → `status=ok`（部分标的失败记 `detail` 的 `partial_error`）；
  - 上游正常无该交易日/区间无行 → `status=empty` + `error_kind=no_data_for_date`（响应 `status=ok`, `empty_kind=no_data_for_date`，退出码 0）；
  - 全无有效行/全失败 → `status=error`（`error_kind ∈ upstream_unreachable/fetch_failed/date_mismatch/no_data_for_date` 等）。
- 逐标的失败不冒充成功：成功行照落、失败标的入 `partial_error`/`failures`；`invalid_rows` 披露无效行计数（日期不可解析/OHLC 缺失或非正数）；全无效 → error。

## 5. 请求纪律、熔断与「待验证」声明

- 串行、单线程、相邻请求最短间隔 **≥1 秒**（`SINA_OVERSEAS_MIN_INTERVAL_S = 1.0`，保守缺省，**待验证**）；单请求 **不重试**。
- **连续 3 个连接级失败熔断停轮**（`MAX_CONSECUTIVE_CONNECTION_FAILURES = 3`，保守缺省、**待验证**）：保留已成功行，剩余标的记 `skipped_codes`、`aborted` 原因写入响应与台账；收到响应（含 HTTP/解析/数据校验失败）重置连接失败计数；非连接级失败不累计熔断计数。
- 配置/参数/校验错误在发请求前直接拒绝（零请求、零写、零重试）；不静默换源/自动 fallback。
- **实测样本条件（单轮，不外推）**：2026-12-24 15:28–15:35 / 15:55 CST 探针（美东 02:29，凌晨未开盘，上一收盘日 2026-12-23，见 `research/overseas-close-source` 分支报告）：`hq.sinajs.cn` 1 次批量报价 0.33s 取全码；23 只串行日 K（相邻 ≥1s）23/23 成功、末日均为 2026-12-23。**长期限流/TPS/日额度/并发上限、美股盘中/盘前报价 `f25` 行为、官方美股日历与提前收盘日（2026-12-24 提前收盘/12-25 休市为日历惯例推断）、各标的完整历史深度均未验证（待验证）**；单轮样本不构成长期可用性结论。系统代理可能拖慢 HTTPS，记录网络条件并优先直连。

## 6. 定时安装（北京 08:20）

每日北京 **08:20** 运行（在 `morning` 08:30 之前；美股常规收盘为北京次日 04:00 夏令时/05:00 冬令时，距收盘 ≥3h；节假/提前收盘边界见上「待验证」）。安装样例见 [`docs/scheduler-launchd.md`](scheduler-launchd.md)（`com.qstock.scheduler-global-close`，`StartCalendarInterval` Hour 8 / Minute 20）。不改 `morning`/`close` 现有调度；非交易/休市日运行按上游自证产生 `empty` 台账行（正常语义，非故障），不硬编码美股日历来猜测日期。

## 7. 首次生产执行预检模板（执行前逐项填写；本票不执行生产采集）

| 字段 | 取值/检查 |
| --- | --- |
| 执行人/时间（UTC+8）/分支与提交哈希 | 必填；确认工作树干净 |
| 目标数据库 | `qstock_prod`（测试用 `qstock_test*` 不得冒充生产验收） |
| 操作目标与是否首次 | 首次采集/日常增量/显式历史补采；禁止未批准的大区间回补 |
| 参数与窗口 | `global-close` 缺省最近已收盘美股交易日（记录上游自证 `trade_date` 与北京/美东时刻）；或已批准的 `--date`/`--start --end` 窗口（记录 `--codes` 子集） |
| 当前表状态 | `overseas_daily` 当前 `max(trade_date)`、`count(*)`（首次 0）；记录已知休市/提前收盘边界（2026-12-24 提前收盘 ≈北京 12-25 02:00、12-25 美股休市——日历惯例推断，待官方核验） |
| 预计上游请求数 | 缺省最新日：1 次批量报价 + 23 次日 K（共 24 次；子集 1+N）；历史区间：N 次日 K（23 只子集数）；实际请求数记录进台账/报告 |
| 网络与节流 | 串行、相邻请求 ≥1 秒；记录是否直连/系统代理（代理可能拖慢 HTTPS）；失败不自动换源；单轮样本不得写成长期 TPS 结论 |
| 租约/配额 | 不占 baostock 实例租约/日额度、不占妙想配额；无密钥；不与 baostock 大回填并发 |
| 备份/恢复 | 写前 `restore-backup --report-dir <dir>` 全库 `pg_dump` 快照（现役 37 表）+ 空隔离库 `restore-verify` 通过（记录路径/字节数/时间）；首次仅空表也照做 |
| 耗时上限 | 缺省预估 1–2 分钟（串行 24 请求 + 响应）；填写硬超时阈值（建议 ≤5 分钟，覆盖 24 次串行 + 余量），超时即停并记录 |
| 回滚 | 本次写入行按业务键 `(instrument_code, trade_date)` 先逻辑导出/备份后删除，或从 `restore-backup` 快照恢复；DDL 回滚 SQL（若首建表）：`DROP TABLE IF EXISTS overseas_daily;`（先确认全表已备份） |
| 验收查询 | 23/23 有效行或明确缺失披露；`trade_date` 为美股交易日；报价行 `pre_close/change_percent/quote_time` 已填、日 K 行对应列 NULL；`collection_log` section `overseas_daily`、`status=ok`、`rows=23`、无 `date_mismatch`；MCP `query_overseas_daily` 只读回读一致（#440 / T6 已交付；含保守 `latest_trade_date`/`is_latest_expected`/`lag_note` 披露） |

## 8. 验证命令

```bash
# DDL / 适配器 / CLI / 语义（隔离测试库，不触真实上游）
PYTHONPATH="$PWD/src" QSTOCK_TEST_MAINT_DSN=postgresql://... QSTOCK_TEST_PG_DSN=postgresql://... \
  .venv/bin/pytest tests/cli/test_overseas_daily_ddl.py \
  tests/adapters/test_sina_overseas_adapter.py tests/cli/test_global_close_cli.py -q

# MCP 只读读面 / 契约 / 锚点 / 恢复 / schema
.venv/bin/pytest tests/mcp/test_query_overseas_daily.py tests/mcp/test_mcp_dsn.py \
  tests/mcp/test_mcp_schema_boundary.py -q
.venv/bin/python scripts/qstock_external_contract.py verify --baseline docs/contracts/qstock-external-contract.json
.venv/bin/pytest tests/infra/test_rc1_anchors.py tests/integration/test_external_contract.py \
  tests/integration/test_restore_acceptance.py tests/cli/test_init_database.py -q
```

## 9. MCP 只读读面（`query_overseas_daily`，#440 / T6）

- 工具 `query_overseas_daily(codes?, start_date?, end_date?, limit=200)` 只读 `overseas_daily`，数据库连接只经 `MCP_PG_DSN`（缺失返回统一配置错误、不回退 `PG_DSN`），不触发上游、不需要 baostock 租约、不提供写入口、不执行 `ensure_schema`/DDL。受限角色 `qstock_mcp` 已将该表加入只读白名单（29→30 张，脚本 `scripts/mcp_pg_role.sql`，说明见 [MCP 受限角色授权](mcp-pg-role.md)）。
- 参数：`codes` 缺省全部 23 只固定白名单；传非白名单代码或空列表返回统一参数错误（不静默过滤）；输入大小写不敏感规范为大写去重。`start_date`/`end_date` 为闭区间，接受 `yyyymmdd` 或 `yyyy-mm-dd`；`limit` 缺省 200、上限 1000（取最近 `limit` 行后按 `instrument_code, trade_date` 升序返回）。空结果 `count:0` 非错误。
- 返回行：`instrument_code`、`asset_type`、`trade_date`（美股交易日）、`open`/`high`/`low`/`close`（不复权原始价：股票/ETF 美元、指数点位）、`pre_close`、`change_percent`（百分点）、`volume`（股）、`amount`（**万美元**：上游美元 ÷10000，不换算人民币）、`quote_time`（报价行实际收盘时间 UTC ISO；日 K 回补行 null）、`source`、`fetch_method`（`quote`/`daily_k`）、`fetched_at`（UTC ISO）。指数行 `volume`/`amount` 恒 null；`daily_k` 行 `pre_close`/`change_percent`/`quote_time` 恒 null（CHECK 强制）。
- 日期元信息（**保守披露**）：`latest_trade_date` 为本次查询范围（所选代码 + 日期区间）内库内最新美股交易日；`is_latest_expected` 为三态 `true`/`false`/`null`（`true` 仅按周末休市/工作日已过常规收盘 16:00 ET 且库内有当日行确认；`false` 仅库内存在更晚交易日行的正证据；`null` 为待确认）；`lag_note` 固定说明时点/滞后/是否可能与休市或提前收盘有关；`date_basis` 回显美东时点与判定依据。
- **官方美股节假日日历与提前收盘日历未完整接入（待验证）**：不硬编码猜测节假日日期；空结果、美东工作日 16:00 前（含提前收盘边界如 13:00 ET 未一手核验）、工作日 16:00 后库内仍为前一日（可能休市或滞后）、以及明显旧数据均返回 `is_latest_expected=null` 并在 `lag_note` 声明待确认；**旧行不得说成昨夜新收盘**。报告正文 4 锚点消费与展示归 T7 另票。

## 10. 未验证 / 待实施（不得写成已验证结论）

- 美股盘中/盘前时段新浪报价 `f1`/`f24`/`f25` 更新行为；`f3` 刷新语义；指数 `v`/`a` 与快照差异；`f30` 等腾讯对拍字段。
- 新浪长期请求频率/限流/TPS、日额度、并发上限；`SINA_OVERSEAS_MIN_INTERVAL_S=1.0` 与连续 3 连接失败熔断阈值为保守缺省（**待验证**）。
- 官方美股节假日表与提前收盘日（2026-12-24/12-25 为日历惯例推断，官网未一手核验）；`trade_date` 只由上游 `f25`/日 K `d` 自证。
- 各标的完整历史深度、退市/停牌处理；报价与日 K 字段长期一致性。
- MCP 只读查询面 `query_overseas_daily` 与 `mcp_pg_role` 白名单已由 #440（T6）交付；报告 4 锚点消费与展示归 T7 另票。`is_latest_expected`/`lag_note` 的判定基于工作日+常规收盘 16:00 ET 与库内证据的保守口径，官方美股节假日与提前收盘日历仍未完整接入（**待验证**）；`null`/旧行不得说成已确认的昨夜新收盘。
- 生产首次执行预检、备份/恢复与回滚演练另票执行。
