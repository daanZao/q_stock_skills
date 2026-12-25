# 妙想窄池一致预期与个股主力资金流 CLI 手册（#442 / T8，ADR 0037）

适用命令：`qstock-scheduler mx-consensus [--codes A,B]`、`qstock-scheduler mx-flow [--codes A,B]`，以及 `qstock-scheduler close` 内的两个**非核心** section `mx_consensus`、`mx_flow`（仅当日，排在 `stock_daily` 当日 raw/qfq 增量之后）。两槽均只落当日/当前规格化事实，不做历史回填、不是预测因子、不阻断收盘复盘核心就绪。

## 1. 入口与参数

- `mx-consensus`：窄池机构一致预期。无参数跑当日待采窄池（无行最先、最久未取优先，受 TTL/每日预算约束）；`--codes 600519,000001` 仅对窄池内请求子集强制刷新补采（仍受每日 25 只预算；池外代码忽略并披露 `ignored_codes`）。
- `mx-flow`：窄池个股主力资金流。无参数跑当日触发子集；`--codes` 仅在触发子集内补采（触发子集外的忽略并披露 `ignored_codes`），不扩大池、不补造触发原因。
- 两命令**不开放 `--date`**（无历史日期参数），只认执行时刻的上海自然日 `trade_date`；未开放 `p4` 历史区间回读。`close --date` 对两个 section 按实时语义防线拒收历史目标（`realtime_section_no_backfill`，零上游零业务行），不改 `close` 的 `indices`/`boards` 历史豁免与收盘门禁。
- 共用调用链：`qstock_core.runtime.mx_client.MxClient`（`mx-data` 端点）+ `qstock_core.runtime.mx_quota.MxQuota`（`mx-data` 技能日账本，默认 500 次/日，与 MCP `mx_query` 共用本地账本）。不调用 `mx_search`；**不改变 MCP `mx_query` 的 proxy 透传语义**；MCP 只读查询面 `query_consensus_forecast` / `query_stock_fund_flow` 由 #443/T9 接入（见 §7），不提供写入口。
- 写路径 `ensure_schema` 幂等保障；台账 section 分别为 `consensus_forecast` / `stock_fund_flow`（`collection_log.status` 仅允许既有四值 `ok/empty/error/planned_absent`，`partial_error` 沿用既有响应字段，不新造状态词）。

## 2. 窄池、TTL、预算与顺延

- **窄池** = 当日 `stock_daily_qfq` 按 `amount` 降序（同额 `stock_code` 升序）前 75（复用只读 `select_amount_rank`，不二次过滤 ST/北交所/科创板；池可复算，不存快照表）。
- 一致预期：当日窄池不可得（独立补采早于 close）时回退最近一个有 `stock_daily_qfq` 非空 `amount` 行的交易日，输出与台账 detail 披露 `pool_date` / `pool_fallback`；连任何 qfq 可用行都没有 → **零请求**、台账 `error`（`pool_unavailable`）。
- 资金流：只认当日 `stock_daily_qfq`；当日无行 → **零请求**、台账 `error`（`pool_unavailable`）、零业务行；**不沿用一致预期的 `pool_date` 回退**。
- **TTL = 14 自然日**（`fetched_at` 按 Asia/Shanghai 自然日计；距采集日 ≥14 天视为过期，只认成功落库的 `fetched_at`；无行视为最久未取）。`consensus_forecast` 同 `(stock_code, as_of_date, target_fiscal_year)` 重采 upsert 覆盖并刷新 `fetched_at`；不同 `as_of_date` 逐日向前积累（仅上线后自造，**非 PIT、不回填**）。
- **每日预算 = 25 只**（5 批 × ≤5 只）；候选按「无行最先 → 最久未取优先 → `stock_code` 升序」排序，超出预算的留到下个自然日并在响应与台账 detail 披露 `deferred_codes`（计数）；`--codes` 强制刷新时同样截断到预算。
- 资金流触发子集：当日窄池内三规则并集去重、`stock_code` 升序、**不截断**：
  1. `new_in`：今日新进入前 75；
  2. `new_in_streak`：昨日新入（昨日进入前 75 且前日未在）且今日仍在前 75；
  3. `vol_surge`：当日 `amount` 严格 > 前 10 个交易日（不含当日）均额 × 1.5（不足 10 日历史/有缺失日不触发，不用前一日数据冒充）；
  4. `gain_top5` / `loss_top5`：当日窄池内按 `change_percent` 降序/升序各前 5（并列 `stock_code` 升序）。
  前日/昨日榜由 `stock_daily_qfq` 历史 `amount` 现算，不存快照表；历史前序样本不足时对应规则不触发。`reason` 固定顺序逗号连接：`new_in,new_in_streak,vol_surge,gain_top5,loss_top5`。触发为空 → 零请求、台账 `empty`、`empty_kind=no_trigger`（detail 含 `no_trigger`）。

## 3. 请求节奏与批处理

- 每批 ≤5 只实体（固定问句上限 5，T7P/研究 #420 单轮样本；6/7/8 边界**未实测/待验证**，不得写成永久上限结论）；串行、单线程、不并发；批间静默 `BATCH_INTERVAL_SECONDS = 8.0` 秒（**用户决策的保守缺省，长期可用性待验证**）。验证记录（仅单轮盘前样本）：2026-12-25 T7P `mx-consensus-v1` 3 次只读探针相邻起始间隔 69.5s/52.5s（均 ≥8s、全 `code=0`）；`mx-flow` 的 20:30 close 时点分钟戳/批量节奏**未实测/待验证**（#420 仅 15:30 单样本）。参数旁注在 `tools_mx_consensus.py` / `tools_mx_flow.py` 记录日期、接口、样本范围与条件。
- 一致预期固定问句模板（`query_version = "mx-consensus-v1"`，T7P 2026-12-25 探针固化，逐字正文）：
  `{entities}，这{n}只股票{year}年度机构一致预测归属母公司净利润(FY1)、机构一致预测归属母公司净利润(FY2)及机构一致预测归属母公司净利润同比增长率(FY2)`；
  `{year}` 取采集日上海自然年，实体格式 `名称(6位代码)`、顿号分隔。
- 资金流固定问句：`{entities}，这{n}只股票今日主力净流入与超大单净流入`。
- 配额：`mx-data` 日账本（`~/.qstock-mcp/quota.json`，默认 500 次/日；本地账本原子/并发问题另立 fix 票，不在本手册范围）。配额触顶或配置错误（缺 Key 等）**立即停轮零重试**，已落库行保留；单批失败不互相掩盖。

## 4. 解析与硬校验

### 4.1 一致预期

- 响应路径 `data.data.searchDataResultDTO.dataTableDTOList`；同时支持单实体×指标列与单指标×实体列两种 DTO 排布；数值**只读 `rawTable`**（不读取 `table` 展示串）。
- 单位：水平表 `unit="1"`、`unitName` 为 null/空/`元`；同比表 `unit="1"`、`unitName="%"`；水平值 `元 ÷ 10000 → 万元`（`numeric(20,4)` 四舍五入），`yoy_pct` 为百分数值原值不除以 100。
- 硬校验（任一不过**整批拒收**：零业务行 + 台账 `error`）：
  - 显式命中 `一致预测归属母公司净利润(FY1)`；
  - `FY2 / (1 + yoyFY2/100) ≈ FY1`，相对误差容差 `0.5%`（用户/规格固定阈值）；
  - `headName` 过滤未来日前向填充点（`> 采集日 Asia/Shanghai 自然日` 剔除并返回 `future_dates_filtered`），`as_of_date = max(headName ≤ 采集日)`；无有效日期整批拒收；
  - `rawTable` 存在、列长一致、数值可解析，缺少必需 FY1/FY2/yoyFY2 整批拒收。
- 年度映射：`target_fiscal_year` 按「`as_of_date` 所在自然年 = FY1、FY2 = +1、FY3 = +2」滚动规则写行（由 yoy 恒等式 + 本地量级互校**推断，待官方确认**；当前模板只请求 FY1/FY2/yoyFY2，FY3 仅在响应显式返回水平值时附带落行）。
- 实体集合不符按 `partial_error` 披露（`missing_codes` / `unexpected_entities`），已通过校验的请求实体行照落；请求实体全不匹配则整批拒收。响应 `partial_error` 有落库行时台账 status=`ok` 且 detail 记明；全无落库行为 `error`。
- `query_version` 与行一起落库；当前不支持 p4 历史重述与历史 PIT 回填。

### 4.2 个股主力资金流

- 响应可混用日表（单指标×实体列，`headName` 为日期）与实时块（单实体×指标列或多实体×指标列，`headName`/`title` 为分钟戳）。金额只读 `rawTable`，`unit="1"`、`unitName="元"`，`元 ÷ 10000 → 万元`（`numeric(20,4)`）。
- 三重时间硬校验（任一不符**整批拒收**，零业务行 + 台账 `error`）：
  1. 实时块分钟戳（Asia/Shanghai）日期 == 采集日且时刻 ≥ 当日 `15:00:00`；
  2. `field.startDate` 日期 == 采集日；
  3. 行/条件窗口 `trade_date` == 采集日（`trade_date` 落列恒等于采集日）。
- 实体白名单：只保留请求批内 `.SH`/`.SZ` 的 6 位代码；`.HK`/`.US` 等及非请求实体全部剔入 `unexpected_entities`（不参与时间/单位校验）。请求实体缺漏记 `missing_codes`，已校验通过实体行照落并按 `partial_error` 披露；缺少实时块主力/超大单任一数值整批拒收。
- `as_of_ts` 为实时块最新分钟戳（`timestamptz`，Asia/Shanghai 解析）；`main_net_inflow_wan` / `super_large_net_inflow_wan` 为万元。
- **待验证**：20:30 close 时点实时分钟戳/日期形态、多指标与多实体混排的长期行为、主力净流入绝对值第三方真值/盘中实时累计语义均未证实，不得当已验证结论；不开放 p4 历史回读/回填。

## 5. 失败语义与熔断

- 连续 3 个连接级失败（`fetch_failure_kind == "connection"`）立即熔断停轮（保留已成功请求/批及其落库行，未完成代码披露 `unfinished_codes` 并计入 `partial_error`/`error`）；任何收到响应（含上游业务错误）重置连接失败计数。参数为**保守缺省、长期待验证**。
- 上游响应 `code != 0` 且非配额/配置错误：单批失败入 `batch_errors`/`partial_error`，继续后续批；检测到配额触顶/`113`/`daily_limited` 类或本地 `MxQuota` 耗尽、缺 Key 配置错误：**立即停轮零重试**。
- 四态汇总：有落库行 → 台账 `ok`（校验缺漏/失败/熔断/顺延在 detail 与 `partial_error` 记明）；无 due/无触发 → `empty`；池不可用/整批全败/全熔断无落库行 → `error`（全连接级失败用 `upstream_unreachable` + `retry_advice`，其余 `fetch_failed`，池不可用 `pool_unavailable`，配置问题 `config_error`）。`collect_date` / `pool_date` / `requests` / `rows` / `deferred_codes` / `ignored_codes` / `codes_fetched` 均在输出与本轮台账 detail 中披露。

## 6. `close` 集成与非核心边界

- `close` 的 `ALL_SECTIONS` 增 `mx_consensus` / `mx_flow`，排在 `stock_daily` 后（依赖当日 qfq 窄池）；两者在 `REALTIME_SECTIONS` 内（历史日期拒收），**不在 `CORE_SECTIONS`**、不进 `close` 核心 fail-fast 中止线、不改 `COVERAGE_SECTIONS` 默认七段、不新增 launchd 配置（沿用 `close` 20:30 定时）。失败只记该 section（`status=error`，响应带 `error/error_kind` 与明细），不拖累核心 section 契约。
- 两槽均**非核心、非预测因子**：一致预期只作「排雷 + 预期兑现门槛」（Q4 环比门槛、低 PE 陷阱），资金流只作辅助交叉证据，不作独立买点、不进隔夜预测打分/选股排序；缺失/未采只披露，不阻断收盘复盘就绪。报告/消费口径归后续实施票，本手册只描述数据采集与落库边界。

## 7. MCP 只读查询面（#443 / T9，已接入）

- 两个只读 MCP 工具（外部契约工具数 17→19，CLI 仍 39 个顶层命令不变）：
  - `query_consensus_forecast(stock_code?, as_of_date?, target_fiscal_year?, limit=200)`：只读 `consensus_forecast`。**缺省（不传 `as_of_date`）每只股票只返回库内最新 `as_of_date` 的行**（同一 as_of 的各 `target_fiscal_year` 行全部返回，不退回更旧 as_of 补行）；`as_of_date`（`yyyymmdd`/`yyyy-mm-dd`）按严格该日过滤；`stock_code` 可选 6 位 A 股代码（规范化/校验同 `query_financials`）；`target_fiscal_year` 可选正整数；`limit` 缺省 200、上限 1000，行序 `stock_code, as_of_date, target_fiscal_year` 升序后截断。行含 `stock_code`/`as_of_date`/`target_fiscal_year`/`net_profit_forecast_wan`（**万元**，ADR 0006）/`yoy_pct`（百分数值原值，不除以 100）/`fetched_at`（UTC ISO）/`query_version`；空结果 `count:0` 非错误。
  - `query_stock_fund_flow(trade_date?, stock_code?, limit=200)`：只读 `stock_fund_flow`。`trade_date` 可选（`yyyymmdd`/`yyyy-mm-dd`），**缺省取库内最新交易日截面**（只返回该单日行，不混日期）；缺日/空结果 `count:0` 非错误；`stock_code` 可选 6 位 A 股代码；`limit` 缺省 200、上限 1000，行序 `trade_date, stock_code` 升序后截断。行含 `trade_date`/`stock_code`/`main_net_inflow_wan`/`super_large_net_inflow_wan`（**万元**）/`as_of_ts`（上游实时块分钟戳 UTC ISO）/`reason`（固定顺序词表 `new_in,new_in_streak,vol_surge,gain_top5,loss_top5`）/`fetched_at`（UTC ISO）。
- 只读边界：两工具只经 `MCP_PG_DSN` 作用域连接（缺失返回统一配置错误、不回退 `PG_DSN`），不触发 MX/上游、不写库、不执行 `ensure_schema`/DDL、不提供写入口；不用 baostock 实例租约。两槽仍非预测因子/非核心，历史 as-of 序列仅上线后自造、非 PIT、无历史回填。
- 权限/契约同步：`scripts/mcp_pg_role.sql` 只读白名单 30→32 张（加入 `consensus_forecast`、`stock_fund_flow`；`required_tables` schema 预检 35→37）、`docs/mcp-pg-role.md`、`docs/contracts/qstock-external-contract.json` 重捕获并 verify（CLI 39 命令 / MCP 19 工具）、`tests/integration/{test_external_contract,test_mcp_pg_role,test_mcp_stdio_dsn}.py` 与 `tests/mcp/test_mcp_{schema_boundary,dsn}.py`；新增 `tests/mcp/test_query_consensus_forecast.py`、`tests/mcp/test_query_stock_fund_flow.py`（真实 PG 测试库，零真实 MX/上游请求）。
- 只读实现落点：共享只读模型 `qstock_core/read_model/mx_slots.py` + `repository.select_consensus_forecast_rows`/`select_latest_stock_fund_flow_date`/`select_stock_fund_flow_rows`，`qstock_mcp/server.py` 薄包装经 `_run_db_tool`。

## 8. 首次生产执行预检模板（本票未执行）

本票不执行任何真实 MX 请求或生产写入；首次生产采集须由操作者按此表逐项填写并复核，任一不符即停止：

| 字段 | 检查/填写 |
| --- | --- |
| 前置门 | T7P 探针已通过并固化 `query_version=mx-consensus-v1`；`MX_APIKEY` 配置有效；确认 `MX_DAILY_LIMIT_MX_DATA`/默认 500 与当前本地配额账本余量；不调用 `mx_search`，不改 `mx_query` proxy 语义；无并发 MX 写入（配额账本并发原子性未修复前错峰） |
| 执行人/时间/代码版本 | 执行人、UTC+8 时间、分支与提交哈希 |
| 目标库与窗口 | `qstock_prod`；当日 `trade_date` = 执行日上海自然日；无历史 `--date`；一致预期记录 `pool_date`/`pool_fallback`；资金流记录当日触发子集（空则跳过） |
| 现状与预计请求 | 首次两表应不存在或 0 行；`consensus_forecast` 当前 `max(as_of_date)`/行数、TTL 过期待刷新数、`deferred_codes`（首次冷启动最多 25 只=≤5 批、每批≤5 只、串行批间≥8s）；`stock_fund_flow` 当前 `max(trade_date)`/行数；预计上游请求数 = 实际批数（≤ 批数；串行无并发） |
| 上游节奏/配额 | 串行、批间 ≥8 秒；`mx-data` 已用/上限；不占 baostock 租约；长期限流/TPS/20:30 行为待验证，不超预算、不重试配置/配额错误 |
| 备份/恢复 | 写前 `restore-backup` 全库快照（现役表 schema 与抽样）并在空隔离库 `restore-verify` 通过；记录路径、字节数、SHA256；冻结回滚点 |
| 耗时上限 | 填写硬超时阈值（建议 ≥5 分钟：≤5 批 × 响应耗时 + 批间 ≥8s 留余量）；超时停跑并记录已落行/台账 |
| 回滚 | 按 `(as_of_date, fetched_at)` / `(trade_date, fetched_at)` 备份本次写入行并按业务键删除，或从快照恢复；不手工改 `collection_log`；新表 DDL 回滚仅在备份后执行 |
| 验收 | `collection_log` 对 section `consensus_forecast` / `stock_fund_flow` 的 `status`（`ok/empty/error/planned_absent`）与 detail（`pool_date`、`pool_fallback`、`deferred_codes`、`missing_codes`、`unexpected_entities`、`requests`、`rows`）；行数与请求对上；业务键唯一；金额万元/同比百分数值；`as_of_date` ≤ 采集日且无未来日；三个时间门与实体白名单（无 `.HK`/`.US` 入库）；同一 `as_of` 重跑 upsert 刷新 `fetched_at`；声明无 PIT/无历史回填；MCP 读面由 #443/T9 接入（见 §7），本票不验 |

## 9. 代码与测试落点

- DDL：`src/qstock_cli/sql/035_consensus_forecast.sql`、`036_stock_fund_flow.sql`；字段词表 `src/qstock_core/domain/fields.py`（`CONSENSUS_FORECAST_FIELDS` / `STOCK_FUND_FLOW_FIELDS`）；upsert `src/qstock_cli/repository.py`。
- 适配/校验：`src/qstock_cli/adapters/mx_consensus_adapter.py`、`mx_flow_adapter.py`；窄池与触发：`src/qstock_cli/mx_narrow_pool.py`；核心采集：`src/qstock_cli/tools_mx_consensus.py`、`tools_mx_flow.py`；CLI：`scheduler.py`（`mx-consensus` / `mx-flow`）；close 段：`tools_board.py`（`mx_consensus` / `mx_flow` 非核心 section，台账映射 `SECTION_LEDGER_NAMES`）。
- 只读面（#443/T9）：`src/qstock_core/read_model/mx_slots.py`（`query_consensus_forecast`/`query_stock_fund_flow`）、`src/qstock_core/read_model/repository.py`（`select_consensus_forecast_rows`/`select_latest_stock_fund_flow_date`/`select_stock_fund_flow_rows`）、`src/qstock_mcp/server.py` 薄包装；受限角色白名单 `scripts/mcp_pg_role.sql`；测试 `tests/mcp/test_query_consensus_forecast.py`、`tests/mcp/test_query_stock_fund_flow.py`。
- 测试（fake `MxClient` + 临时 `MxQuota` + 隔离 PG，零真实上游请求）：`tests/cli/test_mx_storage_ddl.py`、`tests/adapters/test_mx_consensus_adapter.py`、`tests/adapters/test_mx_flow_adapter.py`、`tests/cli/test_mx_consensus_cli.py`、`tests/cli/test_mx_flow_cli.py`、`tests/cli/test_mx_close_sections.py`；共享 fixture/fake 在 `tests/support/mx_fixtures.py`、`tests/support/mx_fakes.py`。
- 证据：`docs/research/2026-12-25-mx-consensus-template-probe.md` 与 artifact JSON（T7P）；决策 ADR 0037、ADR 0005 边界；表语义见 `docs/database-dictionary.md`。
