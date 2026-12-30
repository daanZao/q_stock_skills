# q_stock_skills

面向通用 AI agent 的证券数据与分析能力项目的领域语言。本文件只是词汇表，不记录实现细节与设计决策——结构与入口在 `docs/knowledge-graph.md`，"为什么"在 `docs/adr/`。

## Language

### 项目定位

**MCP 数据服务**:
本项目的核心交付物：一个 MCP server，作为旧 B/S 分析系统 Server 端的替代品，直接向 AI agent 提供市场数据查询、透传、资讯与分析结论持久化能力。市场数据与存量库 schema 迁移的生产写方统一为 CLI；空库 schema 初始化由独立 SQL 快照承担，MCP 不执行市场数据写入或 DDL；资讯与业务产物是指定的可写例外。当前 MCP 恰好为 21 工具（#294 新增 `query_amount_rank`；#434 新增 `query_financials`/`query_weekly_qfq`；#440 新增 `query_overseas_daily`；#443 新增 `query_consensus_forecast`/`query_stock_fund_flow`；#446 新增 `query_index_minute60`/`query_minute60_qfq`；市场查询、资讯/结论指定读写与无 PostgreSQL 写入透传）；四个旧市场写工具已退出 MCP 工具面，核心逻辑保留供 CLI 调用；18 个 DB 工具只读 `MCP_PG_DSN`，只读白名单 34 张表。
_Avoid_: 后端、B/S 服务

**CLI 写库 / MCP 消费**:
市场数据（个股/板块/指数日线、快照、涨跌停、强势股、龙虎榜、清单、行业参考与估值、三大报表、派生结果和采集台账）由 CLI 从远端采集、派生并写入 PostgreSQL，MCP 只读消费。`news_items` 与 `conclusions` 允许 MCP 读写；无 PostgreSQL 写入的透传保持。市场采集与派生只经 CLI（当前 39 个命令，含 `sw-dict --file PATH`/在线 `sw-dict`、`sw-meta`、热榜快照 `hotpool`、qfq 事件旁证 `qfq-event-witness`（#314，只读）、三大报表落库 `financials-store`（#331）、旧源 `zt_pool` 修复 `zt-pool-repair`（#435，手册 `docs/zt-pool-repair-cli.md`）、海外收盘锚点 `global-close`（#436，落 `overseas_daily`，手册 `docs/global-close-cli.md`）与妙想窄池 `mx-consensus`/`mx-flow`（#442/T8，ADR 0037，手册 `docs/mx-forecast-flow-cli.md`），相关写路径显式执行 `ensure_schema`）。空库 schema 初始化由现役 DDL 生成的独立 SQL 快照承担；CLI 继续提供幂等建表、轻量数据初始化和存量库 schema 迁移，其他现役 CLI 固定入口保留自身幂等 schema 保障；MCP 工具不隐式执行 `ensure_schema`。配置契约（#239 已实现）：MCP 的 14 个 DB 工具只读独立受限 `MCP_PG_DSN`（缺失返回统一配置错误，不回退到 `PG_DSN`），CLI/核心默认使用 `PG_DSN`；生产授权未执行。两端入口与测试各自独立，共同能力只经显式共享核心复用，表结构是两端共同契约。
_Avoid_: MCP 市场数据写入、MCP 初始化、MCP DDL、MCP 与 CLI 共用写账号、CLI/MCP 互相依赖、独立 SQL 承担旧库迁移

**生产库**:
`qstock_prod`，承载正式业务数据的 PostgreSQL 数据库。
_Avoid_: stock_prod、把其他测试库称为当前生产库

**通用测试库**:
`qstock_test`，供自动化测试和通用手工验证共享使用的隔离数据库。
_Avoid_: 生产库、专用验收快照

**qfq 测试基准库**:
`qstock_test_qfq`，qfq 初始化基准窗口为 `20120101`–`20261201`，可用于测试与测试数据产生的持续基准库；库内实际首末交易日随后续固定入口交付演进。
_Avoid_: 一次性专用测试库、用后即毁的验收库

**专用测试库**:
除 `qstock_test_qfq` 外的其他 `qstock_test_*` 数据库，服务特定测试或验收，使用后可以销毁。
_Avoid_: 通用测试库、共享测试基准

**共享核心**:
CLI 与 MCP 共同依赖的能力，按业务契约、只读数据访问、有状态运行时和确定性技术函数划分。不同类别分别约束写入副作用、状态生命周期和确定性，不统一视为无状态或幂等。
_Avoid_: 通用 common 包、共享核心一律无状态、共享核心一律幂等

**发布候选基线（RC）**:
功能、缺陷、测试、构建与恢复门禁均已满足的不可变候选版本，固定提交、依赖、构建工件和验收证据；是否正式发布或执行生产操作另行决定。
_Avoid_: 当前 HEAD、测试基本通过的版本、RC 即生产发布

**发布标签**:
`main` 上的、以 `v` 开头的 annotated tag，与 GitHub Release 对应，指向已发布的仓库状态；与打包版本位（`pyproject.toml` `version`、ADR `Baseline:`）是两回事，不必同名（规则见 `docs/release-tags.md`）。
_Avoid_: 把版本号当发布称谓、拿标签名当包版本、在 `main` 上打不带 `v` 的 tag

**阶段标签**:
开发分支（或其历史提交）上的、以数字开头的 annotated tag，只标记阶段点，不建 Release，也不推远端。
_Avoid_: 把阶段标签推成发布标签、给阶段标签加 `v` 前缀

**回归锚点**:
用于比较结构重构前后外部行为与数据库契约的稳定基线，不依赖内部模块路径或测试节点名称；由工具和命令契约、表定义、固定种子抽样行哈希及查询冒烟结果组成。
_Avoid_: 旧测试节点清单、内部函数 import 清单、只记录 commit SHA

### MCP 数据服务的五个能力面

**抓取（fetch）**:
执行 web 数据源接口获取证券数据，多源 fallback（按能力面定序；个股日线内部采集为 baostock 优先、替代源只补单票 raw，全市场快照为 腾讯批量报价 → 腾讯 rank 榜单 → 新浪直连，见 `docs/knowledge-graph.md`）。市场数据采集与派生只经 CLI，MCP 不提供市场写工具或个股日线抓取入口；技能当日补采经固定 CLI 写入后经 MCP 重查。
_Avoid_: 爬虫

**抓取三态错误契约**:
抓取结果中"抓不到"与"没有"的机械区分（决策见 `docs/adr/0007`）：`upstream_unreachable`（连接级故障——请求未获得任何 HTTP 响应：连接重置/空响应/超时/DNS 失败；错误语义，携带重试建议）/ `no_data_for_date`（上游正常响应但该日期无数据，如非交易日、盘后未发布；正常语义非失败）/ `empty_ok`（查询条件合理的空集）。by-design 不支持某能力的源（`FetchError(kind="unsupported")`）不算抓取故障。
_Avoid_: 抓取失败（不加限定时）

**核心 section**:
核心函数 `tools_board.fetch_board_snapshot`（由 CLI `close`/`limitpool`/`sw-boards` 调用）盘面 section 中必须可用的显式子集（indices/boards/zt_pool/strong_stocks；lhb 及未来新增 section 默认非核心，入核心集是被记录的决策）。任一核心 section 因 `upstream_unreachable` 失败 → 该次采集整体 error 并携带 per-section 明细；中途失败不回滚，可用 `sections` 参数分段幂等重试（CLI 对应分段命令）。
_Avoid_: 必需 section、关键 section

**收盘复盘核心输入**:
`daily-review` 收盘复盘（`mode=close`）判定复盘当日是否具备出报基础的核心事实槽位（ADR 0034；2026-12-24 #421 决策见 ADR 0035）：**决策后为 `market_boards`、`zt_pool`、`index_daily` 3 槽，`market_snapshot` 已移出**（原 4 槽；快照缺失只记 `data_gaps`、不触发核心补采或中止）；替代就绪判据 = `query_collection_log(section='stock_daily')` 为 `ok` 且 `query_amount_rank(trade_date, limit=75)` 当日回满 75 行，覆盖不足按未采集/采集失败计入核心缺失分子（台账 `ok` 但名单为空或骤降记异常缺口披露、不冒充就绪）。市场指数截面快照（仅作量比可选来源）与自算强势股（本地派生参考项）为非核心输入。它不等于 CLI 采集的「核心 section」，历史模式「≥2 项永久缺失」判定只针对本集合中按未采集/采集失败归因的项计数。`midday` 午市复盘不适用本核心集。本决策的 runner/SKILL 同步实施另票。
_Avoid_: 复盘核心 section、每日复盘核心 section

**日线聚合广度**:
由 `stock_daily_qfq` 当日全市场（**排除北交所**）`change_percent` 聚合的上涨/下跌/平盘家数、等权收益与成交额合计；2026-12-24 #421 决策（ADR 0035）定为收盘复盘广度与量能的主口径。`market_snapshot` 移出收盘复盘核心输入后在存在时仅作交叉核对，两口径家数差不混算、须披露（实测 12-23 快照 717/4815 vs 日线 696/4478）。
_Avoid_: 快照广度、兜底口径、含北交所全市场

**收盘位置 CLV**:
日线收盘价在当日最高—最低区间中的相对位置 `(close − low) / (high − low)`，取值 0–1；`high == low`（一字/无振幅）不计算（`null`，标「一字」），不得以 0 或 1 代替。个股取 `stock_daily_qfq`，板块/指数取 `market_boards` / `index_daily`（current 与 trend 行同公式同口径）。只作「承接证伪」披露：`CLV ≤ 0.1` 证伪尾盘承接，不作买点、不进选股排序。
_Avoid_: 下影线承接、把 CLV 当买点

**放量贴地暴跌**:
申万官方二级行业（`market_boards.board_type='industry_l2'`）同时满足当日 `change_percent ≤ −5.0`、当日 `amount ≥ 前 10 个交易日（不含当日）均额 × 1.5`、`CLV ≤ 0.1` 的板块级风险探针；只用申万官方发布行（current 与 trend 可拼接，同口径族），不含自算板块与退役 `industry`/`concept` 留档。阈值为 2026-12-24 #421 用户决策（研究报告原标定为前 5 日均额 × 1.2），复核前不得写成已验证结论。
_Avoid_: 板块崩盘、自算板块跌破、把阈值当已验证参数

**周线趋势成色标签**:
完整周（见「规范周末日」）上的一组结构标签：`dist20 = close / MA20周 − 1`（分层主口径）；`bias10 = close / MA10周 − 1`（仅乖离风控阈值：>15% 警戒、>20% 禁追买、>30% 高危）；`ret4` 近 4 周涨幅及其自身历史分位；`w_bull`（`close > MA10周` 且 MA10周相对 4 周前上行）。只作结构成色与风控阈值，**不作下周涨跌择时器**。
_Avoid_: 周线择时信号、高于 10 周线 +40%

**规范周末日**:
`stock_weekly_qfq` 中按 ISO 周分组、当周行数 ≥ 1000 的最后一个交易日；行数不足的停牌占位伪周与未收全的当周不参与任何周线标签；剔除/缺失记 `data_gaps`，不插值补周。
_Avoid_: 周五、自然周末、取每周最后一条行

**规格化落库（ingest）**:
对基础证券数据做清洗/规格化，写入本地数据库。

**原始数据封装（proxy）**:
对 web 接口提供的非标准化数据做透传封装，不规格化、不落库。封装基本面数据（财务指标、估值等）与妙想 mx-data 自然语言查数网关（三源选股后的抽样验证源），供方法论 skill（如 SEPA 四要素）使用。MCP `mx_query` 仍为本定义；ADR 0037 仅例外允许 CLI 固定窄池采集命令 `mx-consensus`/`mx-flow`（与 `close` 非核心 section）经 `MxClient` + `MxQuota` 规格化写入 `consensus_forecast`/`stock_fund_flow`（`mx-data` 除该例外外仍不落库、不用于确定性生产采集）。
_Avoid_: 落库

**统一查询（query）**:
基于库内数据的统一数据获取接口。个股历史只经 `query_daily_qfq` 纯读固定 qfq，不接受 `adj`、不触发补抓；指数历史日线经 `query_index_daily` 纯读（主要指数白名单，不触发补抓）。指数工具能力面归本面，实现暂驻 init 面模块（与写入方同模块、避循环依赖，归属说明见 `docs/knowledge-graph.md`）。

**结论存储（conclusions）**:
分析结论的读写接口。结论以 JSON 保存在一张通用结论表中，结论类型由写入方 skill 自报。

### 资讯

**资讯（news）**:
个股或大盘的新闻、公告、研报等。横跨五个能力面中的抓取、规格化落库与统一查询：经妙想 mx-search 抓取并规格化落库（标注标准代码与资讯发布时间），经统一查询按标准代码 + 时间范围读取复用。妙想为单源抓取，不进三源 fallback 链。

### init 能力面词汇

**轻量初始化**:
`qstock-scheduler init` 执行的初始化路径：幂等建表 + 股票清单 + 全市场快照 + 主要指数日线，各部分独立成败报告，重复调用幂等。MCP 不提供初始化或 DDL 入口，也不隐式执行 schema 初始化。
_Avoid_: 全量初始化

**空库 schema 初始化**:
在已创建且尚无业务对象的 PostgreSQL 数据库中，以现役 DDL 生成的独立 SQL 快照一次性建立现役表、序列、约束和索引。脚本不包含数据库创建、业务数据、角色或权限，不用于已有库的重复执行或升级；存量库迁移和轻量数据初始化仍由 CLI 承担。
_Avoid_: 旧库迁移脚本、备份恢复、数据初始化、可重复升级脚本

**全量回溯**:
全市场 qfq 历史初始化统一经 `qstock-scheduler qfq-backfill` 显式执行；`qstock-scheduler init` 只做轻量初始化。MCP 不提供个股 raw 采集、保存或查询路径。
_Avoid_: 回填、补数据（不加限定时）

### 数据口径

**金额单位（万元）**:
库内所有金额列（成交额、市值、龙虎榜买卖净额等）统一以万元存储，换算收敛在适配器映射层（决策见 `docs/adr/0006`）；基本面透传不规格化、保持上游原单位。
_Avoid_: 元（库内金额口径）

**成交量单位（股）**:
库内所有 volume 列统一以股存储，换算收敛在适配器映射层（东财系手 ×100，baostock 原生为股透传；决策见 `docs/adr/0008`）；存量迁移为一次性运维动作（机检互证后分批执行）。
_Avoid_: 手（库内成交量口径）

**量比**:
截面时点的相对量能指标：当日累计成交量相对于过去 5 个交易日同时段平均成交量水平的倍数；收盘后全天交易完成时，日频口径等于当日成交量除以前 5 个交易日平均日成交量（保留两位小数）。上游报价快照直接提供的量比原值与本地按日线派生的量比是不同口径来源，引用时须区分；换手率与「5 日均额 ÷ 20 日均额」的均额比都不是量比。指数历史日 K 序列本身不含上游量比字段，实时报价块里的量比只属于请求时点截面（ADR 0034）。
_Avoid_: 把换手率或均额比称为量比

**成分字典**:
板块成分归属的库内真源表（stock × 板块 × 生效日期）。现内容为申万行业分类变更史（`qstock-scheduler sw-dict` 在线刷新，issue #118：申万官网分类 xls 直链下载、以文件为准清空重载 'sw' 体系，含北交所归属；本地文件导入为 `qstock-scheduler sw-dict --file PATH`，与 `--url` 互斥且固定 'sw'，复用核心函数 `import_board_classification` 事务语义，不再作为 MCP 工具）；source_system 体系列（'sw'/'em' 等）中 'em' 为东财概念成分预留，其写路径已随概念维度退役摘除（issue #119），存量行保留只读。point-in-time 归属 = 生效日期 ≤ 当日的最新行。
_Avoid_: 板块映射表

**自算板块行情**:
成分字典 × 库内个股 qfq 在**查询时实时聚合**的当日板块研究/诊断结果（成交额加权涨跌幅、涨跌家数、成交额合计），不加列、不物化。`sw_amount_weighted` 与申万官网指数的对齐尚未证明，不进入正式报告或 skill 消费；current/trend 缺失只披露，恢复正式消费须 #228 对齐研究和新的明确决策。公共工具仍限当日，全历史研究只用隔离测试库/离线入口。
_Avoid_: 官网指数替代、正式降级口径、板块回补数据、当前成分历史回看、历史自算补缺

**自算强势股**:
strong_stocks 的库内派生产出口径（issue #120/#215，ADR 0012/0021）：固定 qfq 的 60 日新高 ∪ zt_pool 近 10 日涨停 ≥2 次，并集入选，`reason` 列为规则文本（"60日新高"/"多次涨停（近10日 N 次）"）。公共入口复用 #224 派生核心，输入为 `stock_daily_qfq` 与 `zt_pool`；pending 与混合隔离只阻断新高分支，多次涨停分支仅依赖 zt_pool。无外部强势股池源，台账来源记 `selfcalc`。必需输入缺失按 no_data_for_date 正常语义跳过，非故障；缺一个分支不得把另一部分结果标成完整并集。
_Avoid_: 强势股抓取、单分支冒充完整结果

**采集台账**:
一切写库动作（CLI 采集/初始化/调度/手动补抓/导入）的 append-only 审计表 `collection_log`：每次采集动作落一行（交易日/section/status/来源/行数/error_kind/起止时间），全历史保留。status 词表 = 采集结果三态 ok/empty/error + 编排第四态 planned_absent（计划缺席）。就绪检查先读台账：无行=未采集、empty=上游确认无数据、error=采集失败、planned_absent=计划缺席（迁移占位，非故障非未采集），表述不得混用。`zt_pool` 的「每日一次」守卫也读台账（section 级：当日已 ok/empty 即跳过上游，issue #120）。内部日线以 `stock_daily_raw` 与 `stock_daily_qfq` sections 分别记录全市场 raw 采集和 qfq 初始化/追加；事件防重、提交断点和 pending 以业务表及运行工件为判据，不用台账代替事务状态。
_Avoid_: 采集日志、抓取记录

**计划缺席（planned_absent）**:
采集编排第四态（决策见 #102，实施 #113）：已定方向待接线的面以该态占位——不抓取、零落库、不计失败、不进异常报告、不触发每日复盘中止线；收盘后批每日为其落一条 planned_absent 占位台账，历史模式就绪归因由此区分"计划缺席"与"未采集"。永久弃用面不占位，直接从采集清单删除（如概念维度资金流字段、概念板块维度整体——后者见 #119 准入闸未过后的弃用实施）。核心 section 集维持原样，真故障（error）仍触发中止。
_Avoid_: 跳过 section、禁用 section

**表承载契约**:
每张表的写入方与读取方在其 DDL 文件头注释成文（`src/qstock_cli/sql/NNN_*.sql` 头注"承载：写 X；读 Y"）；新增表或新写入路径必须同步头注。

**停牌占位行**:
`query_daily_qfq` 对停牌交易日输出的占位行：`tradestatus=0` 为权威标注（其余源为 null），无标注时启发式兜底（OHLC 全等且 volume/change_percent 为 null），行带 `suspended`/`suspended_basis` 字段。消费方（indicator-tools 等）按"无该交易日数据"剔除，不填充不伪造，剔除明细记 `excluded_suspended`（决策见 `docs/adr/0009`）。
_Avoid_: 停牌零值行

**60 分钟停牌双形态**:
60 分钟线停牌日上游的真实返回存在**两种形态**：#346 P8 观测到返回 4 根全 0 bar（OHLC=0、`volume=0`、`amount=0`），#372 抽样观测到 **0 行**（`300245` `20260428`、`600187` `20260430`，日线 `tradestatus=0`，上游 60 分钟无行）；官方文档的「分钟线停牌无数据」只对应后一种形态，不能普遍化。返回的 bar 属原始事实，**逐根原样落库、不过滤、不臆造**；0 行则无行、不补造。它与「停牌占位行」是两回事——后者是 `query_daily_qfq` 对停牌交易日输出的查询层占位行（消费方剔除），本条说的是上游原始返回有无行。覆盖/回填完备性：有 bar 交易日仍须 4 个标准收盘时刻，经日线 `tradestatus=0` 确认的 0 行停牌日不计交易日缺口并单列披露（见「每交易日 4 根」）。
_Avoid_: 停牌零值行（指代 60 分钟原始事实）、把停牌日恒当 4 根全 0、把停牌日 0 行当缺口、把停牌占位行套到 60 分钟线

**bar_time**:
60 分钟线业务键的第三列，保存上游 `time` 原串（17 位 `YYYYMMDDHHMMSSsss`，经 #346 证实为 **bar 收盘时刻** `10:30/11:30/14:00/15:00`）；`trade_date` 由 `bar_time` 前 8 位派生并落列，使重锚边界与日线同形（决策 #348，ADR 0030 §1）。
_Avoid_: 把 bar_time 截断或改写成 HH:MM、用 bar 开始时刻、把 trade_date 取上游 date 列

**指数 60 分钟线**:
`index_minute60`：`MAJOR_INDICES` 9 大指数的 60 分钟不复权事实，业务键 `(index_code, trade_date, bar_time)`，`bar_time` 规范 17 位 bar 收盘时刻（`103000000/113000000/140000000/150000000`），`trade_date` 取前 8 位。**单表、无 raw/qfq 之分**——指数不应用个股前复权模型，无 `adjustment_status`/`qfq_anchor_date`/事件重锚/日线比值门禁；**指数无停牌**，每交易日恒 4 根标准收盘时刻。窗口 `20260101` 起；采集入口 `index --frequency 60`，每日增量挂 `close` 非核心 section（20:30 批内，20:30 前缺为正常披露）；上游契约 **Sina 主源 → Tencent 次选**（逐指数显式回退，Tencent 无 amount 时 `amount=NULL` 并披露 `amount_missing`；Eastmoney 末选未验证/未启用；不跨源拼 bar），请求串行 ≥3.0s/≥3.5s、无重试、连续 3 个连接级失败熔断。决策见 ADR 0036/ADR 0039（#425/#445）。
_Avoid_: 给指数 60m 套 qfq/复权口径、把个股停牌豁免用到指数 60m、把 `index_minute60` 叫 `index_minute60_qfq`、把腾讯只读探针的指数 60m 表当库内事实

**60m 就绪台账**:
批量 runner `summary.json` 里的 `minute60` 块：按层（指数层 / 全市场个股聚合层 / 窄池逐股明细层）记录 `scope`、`ready`、`covered_symbols`、`missing_symbols`、`suspended_exempt` 与缺口归因标签。**三层独立就绪、独立降级**：任一层未就绪只在自身层记缺口，不得把整节 60m 判为缺失，也不得用另一层数字冒充（指数点位不能替全市场广度，全市场聚合不能替指数点位）。报告正文照抄台账口径，agent 不自算覆盖率（ADR 0036 §5–6）。
_Avoid_: 三层共用一个就绪判断、用 60m 覆盖子集出「全市场」数字、agent 自己算覆盖率、把「20:30 前跑的复盘缺当日指数 60m」当故障

**60m 缺口归因**:
60 分钟线消费侧 `data_gaps` 的固定四标签（ADR 0036 §6）：`minute60_not_backfilled`（窗口外或表内该日 0 行，未回填/未覆盖）、`minute60_day_missing`（该日应存在的标的无行）、`minute60_incomplete`（bar 数/收盘时刻不符、pending、量一致性超差）、`minute60_layer_not_ready`（该层未达门槛）。未就绪一律 `data_gaps` 披露并回落到日线口径；**runner 在复盘时零外部取数**，不得临时调公开只读接口代拉 60m 样本。工程阈值（全市场覆盖 ≥95%、量一致性 0.1% + 1 手）均为待验证阈值，不得写成已验证结论。
_Avoid_: 复盘时代拉 60m 样本冒充库内已消费、把 60m 缺口写成「上游无数据」、把待验证阈值写成已验证、把 60m 缺口混进核心就绪中止线

**每交易日 4 根**:
60 分钟线原始响应的完整性判据（ADR 0030 §2.4，2026-12-22 #372 抽样纠偏）：**有 bar 的交易日**恰有 4 根标准收盘时刻 bar（`10:30/11:30/14:00/15:00`，1,168 个抽样有 bar 交易日全部 4 后缀），不看价格/成交量；停牌日上游存在 0 行或返回 bar 双形态（见「60 分钟停牌双形态」），经日线 `tradestatus=0` 确认的 0 行停牌日允许无行、不计缺口并单列 `suspended_no_row_days`，停牌日有 bar 时照常校验（部分/错误 bar 不豁免）。仍以上游完整响应、分页完整性与逐票提交台账哈希为主证据。覆盖核验对 `stock_minute60_qfq` 使用同一判据（含 bar 时刻后缀检查），并披露依赖日线 qfq 缺失被分钟派生门禁跳过的日期不在本表、无独立覆盖证明。
_Avoid_: 把停牌日恒当 4 根全 0、把确认停牌 0 行当缺口、把停牌日部分 bar 用停牌豁免、每交易日 1 根、以价格非零判存在

**首根 60 分钟 bar 开盘价**:
60 分钟线一个交易日首根 bar（`bar_time` 收盘时刻 `10:30/11:30/14:00/15:00` 中的 `10:30`）的 `open`。`10:30` 是该 bar 的**收盘时刻**，不代表「10:30 才开盘」；与日线 `open` 比较时须说清是哪根 bar 的 open，不得把「10:30 bar open」当作日线开盘价的同义词。2026-12-23 探针库 5 票 × 1,168 个有 bar 日复算：与 `stock_daily_raw.open` 不等 2 天（`300245` `20260826` 差 0.02 元、`20261210` 差 0.01 元，均分钟 > 日线），归 #373 D4「仍待验证」。
_Avoid_: 「10:30 开盘价」、把 10:30 bar 的 open 当日线 open、把 bar 收盘时刻读成开盘时刻

**分钟桶日内极值**:
同一票同一交易日 4 根 60 分钟 bar 聚合出来的日内极值：`min(low)` 与 `max(high)`（见「每交易日 4 根」）。它是分钟 k 线的桶内极值，不等于「日线极值」，两者不得互相替代，覆盖率差须单独披露（#373 D4）。2026-12-23 探针库 5 票 × 1,168 个有 bar 日复算：`min(low)` 与日线 `low` 不等 267 天、`max(high)` 与日线 `high` 不等 317 天，方向恒为「分钟桶极值落在日线极值区间内（更窄）」，从不越界。
_Avoid_: 把分钟桶极值当日线极值、用分钟桶极值补齐日线、把「桶内更窄」说成上游缺失

**日线极值**:
`stock_daily_raw` 的 `high` / `low`（日频上游原始事实，覆盖全天成交含集合竞价）。与「分钟桶日内极值」是两套不同来源的事实，比较时须并列披露两者差异，不得静默替代，也不得据分钟桶重写日线极值。
_Avoid_: 用 60 分钟 bar 的 max(high)/min(low) 当日线 high/low

**全天 VWAP**:
个股某交易日的成交均价，恒等于「当日成交额 ÷ 当日成交量」：库内由 `amount（万元）× 10000 ÷ volume（股）` 得到，即交易所日线字段对当日全部成交的加权汇总（与逐笔成交加总同一个量，只一次舍入）。因子层必须与同公式的 qfq 价格同尺度：乘当日复权乘数 `m_t`（`foreAdjustFactor`，等价于 `close_qfq / close_raw`）才是 qfq 尺度 VWAP；`volume = 0` 或停牌日输出 NaN。国泰君安 191 因子里 36 个含 VWAP（48 处引用），全部为日频**全天**口径。严禁用分钟线均价、分钟 K 的 `(H+L+C)/3`、各分钟 VWAP 等权平均代替；日内时点 VWAP（如截至 10:30）不在本项目范围——本地无逐笔 / Level-2 源（#400 决策）。

### 数据表语义

**原始事实**:
由外部证券、披露、资讯或参考体系产生并由本地保存的业务事实；表内可同时含上游发布口径或本地派生列，原子性须按字段判断。
_Avoid_: 原始表（暗示全列原子）

**派生结果**:
由本地原始事实按确定规则计算的结果；可重算性以输入完整、规则版本和陈旧行处理为前提。
_Avoid_: 原始事实、独立采集源

**业务产物**:
由 agent 或分析流程生成的结论性内容，不是可从证券上游重取的原始事实。
_Avoid_: 原始数据

**系统记录**:
描述采集、重建、切换等本地过程或控制状态的信息，不属于证券市场事实。
_Avoid_: 业务事实

**字段来源**:
数据字段的来源标记：U=上游原值、UD=上游发布口径、L=本地计算、M=本地元数据；用于表达混合表，不替代表级分类。
_Avoid_: 整表一刀切

**收盘截面**:
交易日收盘时形成的跨证券、指数或板块静态事实，业务归属由可核验行情交易日确定，与采集时刻和 current/trend 等获取方式无关。盘中当前报价不是收盘截面；日期缺失或不匹配时，不得凭执行日或本地日历猜成目标日事实（ADR 0031）。海外收盘批（ADR 0038）的正式美股收盘行是其境外实例，业务日期按美股交易日（America/New_York）自证，不等同于 A 股交易日。
_Avoid_: 实时数据（不加限定时）、采集日即交易日、当前接口即盘中数据、执行日决定 trade_date

**海外收盘批**:
`qstock-scheduler global-close` 执行的独立海外收盘采集（ADR 0038 决策，待实施）：只落固定 23 只白名单（4 指数 `SOX`/`IXIC`/`SPX`/`HXC` + 1 ETF `IWM` + 18 个股）的美股正式收盘原始事实到 `overseas_daily`，业务日期为美股（America/New_York）实际交易日，`quote_time` 为上游实际收盘时刻（含提前收盘），唯一自动源新浪；08:20 北京定时，独立于 `morning`/`close`。只存正式收盘，不存盘中/延长时段快照；非核心「海外先行变量」，缺失或滞后只披露、不阻断收盘复盘；报告正文只展示 `SOX`/`IXIC`/`NVDA`/`HXC` 4 个锚点（其余 19 只落库/MCP 可查）。不复权；价格为美元/点位原值、`amount` 为万美元（上游美元÷10000，不换算人民币），指数 `volume`/`amount` 为 NULL。
_Avoid_: 海外实时行情、海外盘中快照、美股盘后价格、把海外收盘当隔夜荐股打分因子

**窄池**:
收盘复盘与增强采集共用的固定代称：当日 `stock_daily_qfq` 成交额前 75（`select_amount_rank`，不二次过滤，ST/北交所/科创板照旧入池；池可复算，不存快照表）。用于每日复盘技术分析关注池、机构一致预期与个股主力资金流采集池；池日期须显式披露（当日 qfq 不可得时回退最近有 qfq 行的交易日并记 `pool_date`）。ADR 0037 的妙想窄池采集仅限该池，不得扩张成全市场采集。
_Avoid_: 人工自选池、按题材圈定的池、把窄池冒称全市场

**机构一致预期**:
妙想 mx-data 规格化落库的机构预测净利润及同比数据（ADR 0037，决策 #423；#442/T8 已实现 CLI 与 close 非核心 section，MCP 查询面归 T9）：表 `consensus_forecast`，业务键 `(stock_code, as_of_date, target_fiscal_year)`；仅窄池前 75、每批 ≤5 只、串行批间 ≥8 秒、连续 3 个连接级失败熔断、TTL 14 自然日、每日最多 25 只；数值只读 `rawTable`（元 ÷10000 → 万元，同比为百分数值）；固定问句模板版本化（`query_version`），落库前硬校验显式命中 FY1、yoy 恒等式（百分数值 /100，0.5% 容差）与 `headName ≤ as_of`；`as_of_date` 取 ≤采集日的最大 `headName`，历史 as-of 序列不当 PIT、不回填，仅从上线日起向前积累。只作「排雷 + 预期兑现门槛」（Q4 环比门槛、低 PE 陷阱），非预测因子、非核心槽位；FY 滚动映射、单问句 5 上限边界、批间 ≥8 秒长期稳定性待官方/长期验证。手册 `docs/mx-forecast-flow-cli.md`。
_Avoid_: PIT 一致预期、一致预期历史回填、盈利预测因子、把 FY1/FY2/FY3 当已验证自然年映射

**个股主力资金流**:
妙想 mx-data 规格化落库的个股当日主力净流入与超大单净流入（ADR 0037，决策 #423；#442/T8 已实现 CLI 与 close 非核心 section，MCP 查询面归 T9）：表 `stock_fund_flow`，业务键 `(trade_date, stock_code)`，只落当日截面（`trade_date` = A 股采集日）；触发子集来自窄池前 75 的新入/昨日新入仍在前 75/放量（当日成交额 > 前 10 日不含当日均额×1.5）/涨跌幅前 5 与后 5 并集，按固定 `reason` 词表记录；分钟戳 ≥15:00、`startDate` 与 `trade_date` == 当日三处校验，实体白名单只留 `.SH/.SZ`（`.HK`/`.US` 剔入 `unexpected_entities`）；金额读 `rawTable` 元 ÷10000 → 万元；只作辅助交叉证据、非独立买点，缺失只披露不阻断复盘。与已永久弃用的板块/概念资金流不是同一维度；20:30 close 时点分钟戳形态待验证。手册 `docs/mx-forecast-flow-cli.md`。
_Avoid_: 板块资金流、概念资金流、把个股主力资金流当买点信号、混入港股/美股实体

**获取方式**:
数据本身的取得边界：按业务日期重取、仅取当前、从本地事实重算，或只能依靠本地备份恢复；验证状态单独记录，不改变数据性质。
_Avoid_: 可重复（不加限定时）

**归档**:
数据表的生命周期状态，不改变其原有数据分类或字段来源。
_Avoid_: 独立数据类别

### 调度

**交易日窗口**:
按 A 股交易日历计数的闭区间；`--trading-days N` 含截止日在内共 N 个交易日，截止日缺省为最近已收盘交易日，也可用 `--end` 指定。与自然日窗口、日线 `days` 的宽松估算区间严格区分。
_Avoid_: 最近 N 天（未限定交易日）

**整窗刷新**:
显式 `--force` 要求窗口内已有数据也重新抓取并覆盖同业务键记录，窗口外业务数据不动；不用于默认断点续跑或头尾自愈，也不表示清库或镜像删除。
_Avoid_: 强制回补、重建数据库

**统计前置 staging**:
历史窗口早期派生统计所需的窗前输入，只参与计算、不写入窗口外业务表；优先复用库内完整日期，只补缺失或来源无法确认的日期；输入不完整时不得把短窗口结果当成完整统计。
_Avoid_: 临时补数、窗外落库

**市场级后备**:
历史回溯中主源仅部分市场失败时，后备源只补失败市场的数据并保留其他市场主源行；主源正常空数据不属于失败，不触发补缺。它不同于整次抓取失败后切换到下一源的通用 fallback 链。
_Avoid_: 全量覆盖、整链兜底（不加限定时）

**深圳历史主采**:
深圳历史回溯及 staging 的 `lhb_basic` 默认请求链为同花顺 → 深交所官方；同花顺成功即完成，失败才尝试官方。历史正式回溯同时保存深圳席位详情，staging 不保存详情（ADR 0016/0017）。
_Avoid_: 官方唯一主源、后备默认关闭（现行深圳历史语义）

**席位详情修复**:
默认历史窗口内 basic 完整但沪深席位详情缺失或部分失败时，复用库内 basic，只整体替换本次取得有效新详情的父记录，其他父记录旧详情保留；完整父记录须同时有买、卖席位行，来源缺字段允许 NULL。basic 与详情均完整才保留，营业部榜失败不触发 basic 重抓，`--force` 同时重抓两者。basic 可独立于详情使用，详情缺口只降级告警、不单独使采集或每日作业失败。北交所、非 A 股及暂时无法识别代码不保存详情，也不计缺失。
_Avoid_: 强制整窗重抓、逐席位 upsert、详情缺失即采集失败

**营业部榜交易日快照**:
龙虎榜两个营业部榜（`lhb_yyb_capital`/`lhb_yyb_most`）来自无日期参数的当前接口，按交易日快照保存：`trade_date` 是快照归属交易日（抓取时刻最近已收盘交易日），`fetch_date` 是实际抓取日；业务键 `(trade_date, seat_name)`，写入按 `trade_date` 整体替换当日全部行。单日 `close`/`lhb --date` 各写一份当前快照，历史回溯与统计前置 staging 不逐日请求、只在回溯运行开始时取一次写入；窗口内其余历史交易日没有该两表行（上游不可回补）。见 ADR 0023。
_Avoid_: 抓取日即交易日、历史营业部榜回补

**收盘后批**:
`qstock-scheduler close` 执行的交易日收盘后采集，目标是**一次跑完当日全部可得数据**：盘面五 section（boards/zt_pool/strong_stocks/lhb/indices）、全市场快照（market_snapshot）、9 大指数当日日线（index_daily）与当日个股 raw/qfq 增量（stock_daily_raw / stock_daily_qfq）；内部顺序为 raw/qfq 增量先于 strong_stocks 自算（后者的输入是当日 qfq 行）。核心 section 集（indices/boards/zt_pool/strong_stocks）维持抓取故障即整体 error 的口径，其余面为非核心部分、逐部分独立成败并落采集台账；`--sections` 按面分段幂等重试。直调 tools_* 核心层、不经 MCP 协议层；调度安装（launchd）为用户侧动作，见 `docs/scheduler-launchd.md`。T+1 发布的面（申万板块估值）与执行时刻快照（热榜）不属于收盘后批。定于 2026-12-21（ADR 0029），CLI 实施见 #356（已实施）。
_Avoid_: 定时任务（不加限定时）

**次晨批**:
`qstock-scheduler morning` 执行的开盘前采集（目标日恒为前一交易日）：四个部分不变——baostock 全市场内部 raw（含 tradestatus 权威停牌列、turn 换手率，volume 股 / amount 万元口径）、为已初始化股票追加 qfq 并处理前向事件（新增上市股票显式初始化）、9 大指数尾行补采与申万板块估值；逐部分独立成败并落采集台账。自 ADR 0029（2026-12-21）起，当日 raw/qfq 与指数当日行的第一生产者是收盘后批，次晨批保留为 T+1 面（申万板块估值）与失败兜底，其当日面在收盘后批已成功后由共享的「当日台账已 ok 则跳过」守卫跳过。baostock 当日 bar 晚间才就绪，次晨批不用于当日。
_Avoid_: 早盘补抓

**板块回补**:
`qstock-scheduler backfill` 执行的板块历史补数入 `market_boards`，申万官网 trend 指数全历史回补申万双级口径行（issue #118，spec #111；issue #121 定稿单源——东财 push2his 回补与概念板块回补已整体摘除，BoardHistoryAdapter 协议随之退役）：默认窗口 = 19990101 起、历史深至 1999，解除 5/10 日涨跌"自落库日起积累"限制。回补行带 source 标注（'swsresearch'）与实时采集行（NULL）区分，业务键幂等可重跑；CLI 专用路径，不经 fetch 工具的历史日期防线。存量 'push2his' 回补行为东财退役前产物，保留只读。概念维度已永久退役（issue #119：THS 概念成分端点准入闸未过，#106 弃用方案）——收盘后批的概念成分积累（'em' 体系）已摘除，存量 'em' 行保留只读，无任何采集路径再写概念板块。

**个股日线入口**:
`qstock-scheduler daily --check --codes A,B [--date D]` 执行的 raw-only 单日日线上游对拍：逐源直取腾讯、新浪、baostock 的不复权行情并比较字段，固定 `adj=none`，不读写数据库业务表。全市场 qfq 初始化走 `qfq-backfill`，日常 raw/qfq 走 `morning` / `qfq-catchup`，单票人工恢复走 `qfq-refresh`。手册见 `docs/daily-source-cli.md`。
_Avoid_: 日线写库入口、全市场对拍、区间对拍

**指数日线入口**:
`qstock-scheduler index` 执行的指数日线固定入口：默认经腾讯 → baostock 的 fallback 链抓取区间并按业务键幂等写入 `index_daily`，逐指数独立成败；用于断档回填（如科创50 自 2026-10-13 起缺口，腾讯 K 线为首个覆盖 000688 的日线源）与收盘后当晚 T+0 当日行补采；`--verify` 纯读覆盖核验（对照交易日历列缺口），不写库。缺省代码 = 9 大指数白名单。盘中（交易时段）当日行 defer 不落库（issue #78）。手册见 `docs/index-source-cli.md`。
_Avoid_: 指数脚本、回填脚本

**对拍**:
数据质量验证动作：逐源直取同一交易日数据并做字段级比较，不落库；总验收入口 `qstock-scheduler parity`（issue #122：五核心面逐面对拍 + 库内历史连续性，复用各面 parity 工具），逐面入口 `daily`/`snapshot`/`sw-boards`/`lhb` 的 `--check` 与 `index --verify`。`daily` 固定 raw-only；对拍结果不代替库内覆盖核验或 qfq 事件验收。
_Avoid_: 校验、比对（不加限定时）
_Avoid_: 回填、补数据（不加限定时）

**前复权事件版本**:
一份上游 qfq 响应实际纳入的除权事件集合；它不同于行情截止日和响应抓取时间，不能由本地事件表是否为空反推。
_Avoid_: 数据截止日即事件版本、本地未登记即上游未应用

**前复权段乘数（fore）**:
baostock `foreAdjustFactor` 的分段前复权乘数；直接价格为 `qfq=raw×fore`，事件重锚只使用相邻 fore 比值，back/adjustFacto(r) 不参与。
_Avoid_: 用 back 或 adjustFactor 代替 fore、永久缓存随新事件重锚的 fore 绝对值

**前复权读模型**:
以当前最新除权事实为锚的可变 qfq 视图；初始化采用上游 qfq 请求，纯 `2` 响应进入可用视图，后续按事件重锚历史，不承诺 point-in-time（ADR 0021）。含 `3` 的混合响应只归档并整窗隔离，不属于可用视图。它是对外唯一日线服务，经纯读 `query_daily_qfq` 提供；raw 仅是内部事实，不形成另一套公共查询或 skill 消费口径。ADR 0030 另在 PostgreSQL 内新增 60 分钟线（`stock_minute60_qfq`，上游 `adjustflag=2` 初始化 + 事件重锚，#451）与周线（`stock_weekly_qfq`，全本地自算）两张 qfq 读表；「#352 新频率无 MCP 查询工具」已两度修订——周线与财报读面见 ADR 0035 §7（`query_weekly_qfq`/`query_financials`，工具数 14→17），60 分钟线读面见 ADR 0036 §4（`query_index_minute60`/`query_minute60_qfq`，工具数 17→19）。
_Avoid_: point-in-time qfq、固定历史前复权价、归档响应即 qfq 可用、对外 raw 日线

**涨停池价格口径（未复权原值）**:
`zt_pool` 三池的价格与金额列是交易日当日的未复权原始价（金额按 ADR 0006 万元），与 `stock_daily_raw` 同口径、可与之对账；不得与 `stock_daily_qfq`（前复权读模型）比较或据其派生（ADR 0024）。
_Avoid_: 用前复权价校验涨停池、把池内价格当 qfq、拿池内价格与 query_daily_qfq 对齐

**涨跌停池采集源**:
`zt_pool` 三池（涨停/跌停/炸板）由同花顺官方数据服务（fuyao REST，`X-api-key: HITHINK_FINANCE_API_KEY`）单源采集，交易日收盘后一次定为当日事实（ADR 0024）；旧 dataapi 薄封装保留代码但不自动调用、不回退。单日重采按 `(trade_date, pool_type)` 整日整池原子替换。三池各自独立成败（单池失败不拖累已成功的池）；官方池**含 ST**（旧 dataapi 源不含），涨跌停家数与炸板率按官方口径解释。
_Avoid_: 两源混采同日、盘中写 zt_pool、逐只 upsert 留幽灵行、缺 key 时静默跳过、按名称猜 ST 过滤、因一池失败丢弃他池

**三池（zt / dt / zb）**:
`zt_pool` 一张表承载三类池：业务键 `(trade_date, pool_type, stock_code)`，`pool_type` 取 `zt`（涨停）/ `dt`（跌停）/ `zb`（炸板，盘中触板后打开）。查询工具按 `trade_date` 返回当日全部三池行、无 `pool_type` 过滤参数，取回后本地分池；三池各自独立成败，部分失败时 section 仍 ok、失败只写在采集台账 `detail` 的 `partial_error=` 段。列填充按池不同：zt 有 `consecutive_boards`/`reason_type`/`sealed_amount`，dt 只有 `limit_up_time`+`limit_up_type`，zb 只有 `limit_up_time`+`zb_info`。某日某池行数 0 按台账判「未采集 / 采集失败 / 上游确认无数据」，未采集不得补 0，家数与次数是可得日下界（#291）。
_Avoid_: 把三池当三张表、用单池行数判核心缺失、把缺池日当正常空池、给 dt 行套连板数或题材、用池名全文匹配台账 detail

**炸板率（换源口径）**:
炸板率 = 炸板家数 ÷（涨停家数 + 炸板家数）× 100，全报告唯一数值出处在每日复盘第三节。三池自 20261218 起由同花顺官方 REST（fuyao）单源采集，官方池含 ST（旧 dataapi 源不含），因此涨跌停家数与炸板率按官方口径解释、换源日前后不作同口径跨日比较（#271 / #291，ADR 0024）。
_Avoid_: 跨换源日比炸板率趋势、把官方含 ST 口径与旧源不含 ST 口径混算、在多节各写一个炸板率

**热榜快照（`hot_pool`）**:
同花顺官方 fuyao 当前榜两端点（`hot-stock-list` 热股榜 / `skyrocket-list` 飙升榜，`period=day`、`limit=100`，无分页）按 CLI **执行时刻**落 `hot_pool` 当日快照（ADR 0025，issue #292）：业务键 `(snap_date, list_type, stock_code)`，`snap_date` 是执行时刻的上海自然日（非交易日也落，**不是**交易日），`snap_ts` 记响应 `data.timestamp` 原值仅审计；`heat` 按上游原串 text 落库不转数值。按 `(snap_date, list_type)` 整日整榜原子替换，同日重跑覆盖当日快照、跨日互不覆盖；两榜各自独立成败（失败入 `partial_error`，全败 error）。`hot-stock-list-history` 日榜、`hot-stock-rank-trend`、`period=hour` 榜不落库。
_Avoid_: 把 `snap_date` 当交易日、把当前榜当 history 当日日榜、把 `heat` 当数值聚合、自称每日一次守卫（快照语义下同日重跑就是要覆盖）、用 `hot_pool` 当逐交易日必备面

**打新日历（`ipo_calendar`）**:
同花顺官方 fuyao `a-share/ipo/calendar-list` 的 A 股打新日历事实表（Spec #309 D7，issue #332，CLI `ipo-calendar`）：业务键 `(market, thscode, subscription_date)`，`market` ∈ `sh_sz`/`bj` 与每组查询 `status` ∈ `upcoming`/`subscribable`/`awaiting_listing`（2 × 3 = 每轮 6 请求，无分页）；`issue_price` 单位是**元**（价格不是金额，ADR 0006 万元约定不适用、不 ÷10000），`subscription_date`/`listing_date` 落库为 `yyyymmdd`、`listing_date` 上游 `null` 表示未确定 → NULL 不补造；各组按业务键 upsert、不做整日删除。**按天采即积累、过去的新股日历不可回补**。

**异动监控（`abnormal_monitor`）**:
同花顺官方 fuyao `a-share/special-data/abnormal-monitor-list` 的在监记录表（Spec #309 D4，issue #330，CLI `abnormal-monitor`）：业务键 `(thscode, monitor_start_date, monitor_type)`。语义是**交易所认定 + 平台归类 = O1/O3 混合**——`monitor_type`/`monitor_label` 逐字原样落库、不二次分类，读方不得把类型码当交易所结论；`monitor_start_date`/`end_date` 由毫秒戳按 Asia/Shanghai 折算 `yyyymmdd`。`pagination.total` 可为 `null`、不当完整集合，落库内容是「当时能取到的记录」而非完整历史全集；按业务键 upsert、不删上游撤下的旧行。

**三大报表落库（三张财务事实表）**:
同花顺官方 fuyao 的利润表／资产负债表／现金流量表分别落 `income_statement`／`balance_sheet`／`cash_flow_statement` 三张自有事实表（Spec #309 D8，issue #331，CLI `financials-store`）：业务键 `(thscode, report_period, report_type)`，科目名逐字照上游落列、金额原币元 ÷10000 落万元（ADR 0006，`basic_eps` 元/股不套万元），换算只在适配器映射层；`report_period` 由 `period_end_ms` 按 Asia/Shanghai 折算，上游 `null` 保持 NULL 不补零。**`financials/indicators` 不落库**（加权/扣非/同比基期公式未给，继续只走透传）。

**集合竞价个股机会（`auction_opportunity`）**:
同花顺官方 fuyao `special-data/auction-stock-opportunities` 的逐字落库表（Spec #309 簇 B 续，issue #341，CLI `auction-opportunity` + `close` 的 `auction_opportunity` 段）：业务键 `(trade_date, thscode, warn_type, warn_timestamp)`；上游归类 **O3**（`warn_type` 枚举码 + `warn_name` 中文 + 客观数值支撑）→ **逐字落库、不二次分类、不翻译标签**（ADR 0032，改判 ADR 0028 决策 1 的 O4 举例）。术语按上游叙述「集合竞价个股机会」；_Avoid_：竞价机会 / 异动股 / 异动列表；与 `abnormal_monitor`（严重异动 / 重点监控）**禁止互称**。单位：额万元、量股、`bid_change_ratio` 比率原值。约 42 请求/轮（用户 2026-12-21 决策接受、**不是已验证结论**）；**2026-12-22 用户决策（#360）**新增 `--date` / `--start --end` 历史回补（本地交易日历、历史日 ≈48–57 页/日、已成功日跳过、致命错误/连续 3 日失败熔断）；`thscode` 缺失时由 `ticker` 按 `market_of` 推导交易所后缀落库并披露 `derived_thscode`（#374 用户决策 B）。

**集合竞价快照（`auction_snapshot`）**:
同花顺官方 fuyao `a-share/auction/snapshot` 的集合竞价快照事实表（Spec #309 §5.2，issue #328，CLI `auction-snapshot`）：业务键 `(trade_date, thscode)`，**只落 `stage=final`**（`live` 不请求也不落库）。响应无日期字段、`data.timestamp` 是响应组装时刻 → `trade_date` 取本地交易日历判定且门设在发请求之前；非交易日或交易日 09:25 前只落 `planned_absent` 占位台账（零请求、零业务行、不算失败）。`auction_volume` 上游是手且可带小数 → ×100 落股；`auction_amount`/`float_market_cap` 元 → 万元；按 `(trade_date, thscode)` upsert 覆盖同码行、绝不删行；**错过竞价时点不可回补**，不做历史回填。

**个股公告列表（`stock_notice`）与重点池（`stock_notice_pool` / `stock_notice_cursor`）**:
同花顺官方 fuyao `news/notice/list` 的个股公告列表元数据表（Spec #309 簇 D，issue #329，CLI `stock-notice`）：业务键 `(thscode, seq)`，只落列表元数据 + 原文链接，**不请求 `notice/detail`、不落上游生成解读**（O4）；每票增量水位落游标表 `stock_notice_cursor`（无游标不许全量重翻历史，有游标遇旧即停）。**重点池** = 当日 `zt_pool` 三池 ∪ 当日 `hot_pool` 快照 ∪ 当日 `lhb_basic` ∪ 当日成交额前 75（取 `stock_daily_qfq` 当日 `amount` 降序，沿用 daily-review #294 口径，`stock_daily_raw` 未参与），每次运行按 `pool_date` 整日替换落完整定义快照 `stock_notice_pool`，`--limit` 只截断本轮实发请求票数并披露 `partial_run`。**池外公司的公告本表没有**——`thscode` 必填，不做全市场公告。

**池历史滚动窗口**:
官方涨跌停池接口只提供「今日 −1 年」滚动窗口（实测 2025-12-18 可取、2025-12-01 返回 `1002`）；窗口之外的池历史只能来自既有库内数据，不能重采或补采。
_Avoid_: 承诺一年以前的池历史可回填、把 10 年日线深度当成池接口深度

**全市场 qfq（qfq 全市场初始化）**:
`qstock-scheduler qfq-backfill` 的默认 Universe：`stock_list` 中的沪深 A 股，北交所 4/8/9 显式排除并在 manifest/summary 记 excluded，不计 failed；首轮默认起点 2012，2005 为经批准的全历史扩展；截止日后上市股票经证据核实后排除。北交所数据路径与 opt-in 归 #168（ADR 0021 §1.1）。归档完成只表示完整响应入库，含 `3` 的隔离窗口不计为可用 qfq 覆盖。
_Avoid_: 把北交所缺失计为全市场失败、静默纳入北交所、用清单源差异改变“全市场”口径、归档完成即纯 qfq 完整

**qfq 初始化运行（qfq-backfill run）**:
以 manifest 冻结 command/run_id/目标库 db_identity/Universe/窗口/字段/节流/备份位置的运行单元；新运行必须新报告目录，续跑只能同一 manifest，不能用新参数改写。
_Avoid_: 复用别的运行暂存、无 manifest 重跑、以 --force 绕过断点

**直接数据族**:
直接数据冻结交付中按来源事实与覆盖判据独立划分的单元：个股 qfq、申万板块、涨停池和参考事实。每族有自己的来源库身份、窗口、行数、首末日期、覆盖与哈希证据，不能用一族的清单替代另一族的证明。
_Avoid_: 用 qfq manifest 代替申万/涨停池/参考事实证据

**直接数据冻结交付**:
经规定验收的直接接口数据固定版本，结果行与来源、Universe、窗口、内容哈希、原始响应及提交证据共同构成交付单元；不同数据族分别证明自己的来源和覆盖。官网发布事实的来源交付完整与日历逐日完整分开判定，披露缺日不等于采集失败。冻结交付不等于派生验证、生产导入或复权切读，写前备份也不等于结果冻结产物。
_Avoid_: 写前备份即交付、归档完成即纯 qfq 完整、冻结即生产切读

**前复权生产重置**:
经人工确认、停服和备份后废弃既有 raw/qfq 覆盖并重新建立读模型的受控运维过程；qfq 默认导入已在隔离环境验收的批准窗口产物，再追赶冻结后的有界缺口，不在生产重新全量回填。raw 不补冻结截止日前历史，只追赶冻结后缺口并持续积累。它不同于常规初始化、整窗刷新和单票人工恢复（ADR 0021）。
_Avoid_: 默认清表、自动清库、空表即健康、以第二套价格服务冒充恢复、生产默认重新全量回填

**恢复保真检查**:
对备份与实际恢复结果的一致性验收：命令成功、现役表定义一致、固定种子抽样行内容及哈希一致，并执行保留查询接口的典型调用。它证明恢复保真度，不单独证明可以安全追赶（#221，ADR 0021/0022）。
_Avoid_: 用恢复命令成功代替数据检查、用抽样检查代替追赶基线门禁

**恢复基线**:
恢复成功后，由库内实际状态形成的轻量追赶起点证明；以 qfq 截止日及 raw/event 水位对齐为核心，并记录行数、Universe、逐票最新日、已验证提交水位、pending 和混合隔离。它服务恢复后有界追赶，不是恢复保真检查、全表内容哈希验收或逐票历史完整证明（#250/#253，ADR 0021）。
_Avoid_: 固定历史验收目录、全量内容哈希门禁、恢复抽检报告即追赶授权、基线可追赶即逐票无缺口

**已验证提交水位**:
完整单票刷新证明上游响应在基线日前结束，且提交证据与当前库内窗口数据一致的逐票水位状态；只允许有界追赶继续，不解释停牌、退市或上游滞后等市场原因，不等于上游确认缺席或历史覆盖完整（#253，ADR 0021）。
_Avoid_: 正常缺席、停牌证明、退市证明、全市场完整、刷新成功即水位对齐

**有界追赶**:
从恢复基线截止日的下一日开始，到操作者显式指定截止日结束的 raw/qfq 增量处理；只增补窗口内数据，不回抓基线及之前历史。首轮复验恢复基线，中断后只能按同一运行工件 resume（ADR 0021）。
_Avoid_: 任意起始日回填、恢复后重新全量抓取、以新窗口静默续跑

**提交台账（qfq_backfill_commit）**:
`qfq-backfill` 按 `(run_id, stock_code, frequency)`（`frequency` ∈ `d`/`w`/`60`，默认 `d`）记录的提交判据（target/pre 哈希、行数、首末日期、锚日期；`window_start/window_end` 为 text 窗口，分钟频率可为 bar 粒度时刻），与对应频率读表窗口替换同事务写入（`d` 写日线 qfq 替换、`60` 写分钟 raw 与上游 qfq 两窗口替换，#451）；周线本地自算不经该台账、无分段续抓断点（单票 `--resume` 仅复用同身份已完成 summary）。`collection_log` 只是 append-only 审计，不是断点判据。人工生产重置导出并清空活台账后，旧运行不得续跑。
_Avoid_: 用 collection_log 代替断点台账、只凭行内容判断已提交、重复写台账伪造第二次提交

**前复权重锚**:
T 日事件以单次因子 `f_T=fore_prev/fore_cur` 只更新 `date<T` 的历史价格；T 日及之后的新行和非价格字段不变，每个事件至多应用一次。跨多日初始化形成的候选事件在处理后核验，错误历史通过单票完整刷新恢复。
_Avoid_: 重放全部历史事件、每次事件重抓全历史、修改 T 日及之后价格、事件表为空即直接乘算

**重复重锚**:
对已经包含某一事件的上游 qfq 基线再次应用相同事件因子，导致历史价格被重复缩放。
_Avoid_: 重复除权、把已含事件的基线再乘一次

**前复权锚日期**:
一只股票当前统一的前复权事件版本水位；初始化取实际数据截止交易日，候选事件核验通过或单票刷新成功后统一推进，日常新增行继承当前水位。混合响应隔离窗口的所有行均为空。它不是该行交易日实际发生除权的声明，也不是历史时点快照。
_Avoid_: 实际除权日、point-in-time 版本、逐行各自推断事件版本、最新 raw 日期与 F_latest 的组合、混合响应借 raw 行日期设锚

**价格来源（value_origin）**:
qfq 价格字段的来源分类：初始化响应行的 `upstream_qfq` 只表示来自 qfq 初始化请求，不证明单行实际为 qfq，单行口径以 `adjustflag` 为准；`raw_identity` 为最新 raw 恒等写入（日线增量/旧本地口径存量）；60 分钟 qfq #451 起初始化写 `upstream_qfq`（上游 `adjustflag=2` 响应）、事件重锚写 `local_reanchor`；`local_reanchor` 为本地事件乘算。不据此推断成交量、成交额等非价格字段也被本地计算。
_Avoid_: upstream_qfq 即每行都是 qfq、整行本地计算、raw 恒等行即上游 qfq

**周线本地自算（`local_derived`）**:
`stock_weekly_qfq` 的新写行 `value_origin` 恒为 `local_derived`（ADR 0030 §3，#380 用户拍板）：所有票只从本地 `stock_daily_qfq` 按自然周（周一起）聚合，0 上游请求。干净票（分类窗口 `20120101` 起无 `adjustflag=3`、无 pending）派生，`trade_date` = 该周最后一个有日线行的交易日；日线发生事件重锚后用已重锚日线重新聚合历史已完成周线（不对周线整根乘因子），本周周线只在批次目标日为本周最后交易日且日线已到目标日时落库。混合隔离票与 pending 票不派生并披露（混合隔离票绝不回退去拉上游周线）。`upstream_weekly` 仅为 DDL CHECK 与旧行兼容保留的枚举值，不是现役写链来源。
_Avoid_: 把 local_derived 当与上游周线逐字段恒等、upstream_weekly 写库来源、双来源分流、对历史周线整根乘除权因子、未收周落本周正式周线、给混合隔离票自动拉上游周线

**混合响应隔离（mixed_adjustflag）**:
qfq 初始化窗口内出现任一 `adjustflag=3` 时，整窗响应原样归档但不可作为 qfq 使用，也不得参与事件重锚；全 `3` 同样隔离。混合窗口各行 `qfq_anchor_date=NULL`、`adjustment_status=NULL`，解除只能依靠可信纯 `2` 数据的整窗替换，不属于可自动补偿的 pending。
_Avoid_: 只过滤 3 行后使用 2 行、混合窗口逐行重锚、有行即 qfq 可用、混合响应即 reanchor_pending

**复权待处理（pending）**:
`factor_unverified` 表示当日除权事件集未核验，`reanchor_pending` 表示已确认事件但事件日前历史尚未重锚；只描述股票已初始化且当日权威 raw 已落库后的复权状态，不承载 raw 获取失败。同一股票的多个 pending 按事件日期升序补偿，首败暂停该股票后续重锚；T 日及之后的新行仍然有效。混合响应隔离不是 pending，不进入自动补偿。
_Avoid_: 当日数据错误、raw 获取失败即 qfq pending、成功空日即失败、最多一个 pending、越过旧 pending 重锚新事件、mixed_adjustflag 即 reanchor_pending

**复权覆盖（coverage）**:
按 raw/qfq 各自日期覆盖、未决 pending 和混合响应隔离判定可用性；有行不等于完整，`factor_unverified`、`reanchor_pending` 或已知缺口不得判 complete。含 `3` 的混合响应整窗为 qfq 不可用，不按其中 `2` 行计算可用覆盖。
_Avoid_: 有行即完整、采集成功即 complete、空 pending 即健康、混合响应按 2 行凑 qfq 覆盖

**baostock 实例租约**:
单个 CLI 命令或 MCP 进程实例持有的本地 baostock 互斥许可；其他进程即使属于同一入口也不能共享。正常释放归持有实例，崩溃残留经人工确认 stale 后 force 清理（ADR 0019）。
_Avoid_: 主机级共享许可、同入口共享锁、并发会话

**CLI 命令级自动租约**:
CLI 数据命令首次实际使用 baostock 时自动取得实例租约，并在整个命令结束时自动释放；同命令复用租约与会话，不按请求申请或释放。
_Avoid_: CLI 三段式手工锁、每次请求加锁

**MCP 实例显式租约**:
MCP agent 获得用户确认后为当前进程实例显式申请的 baostock 实例租约；相关数据工具仅在该实例持锁时可用，并由该实例显式释放。
_Avoid_: MCP 自动申请、未经确认申请、跨 MCP 实例共享

**baostock 会话**:
一个实例租约内复用的单例 `BaostockApi` 会话；同一会话串行查询，单请求 60s 超时，`10001001` 重登一次并重试同一请求，`10001011` 致命不重试。租约释放时关闭。
_Avoid_: 每请求 login/logout、跨进程共享会话

**协议动作节流**:
正常 baostock login/query/page/logout 共用的单一等待策略，默认在 50–888ms 内均匀随机取值；`min_ms=max_ms=1500` 表示旧固定 1.5 秒策略。固定间隔是区间策略的特例，不保留外层 Pacer 或请求级强制值造成双重等待。异常重试退避独立于正常节流，仍固定 1.5 秒（ADR 0019）。
_Avoid_: 外层与协议层双重节流、把异常重试混入正常随机间隔、未验证参数写成上游 SLA

**连续连接失败熔断**:
同一命令内连续 3 个逻辑查询最终以连接类错误失败即安全停止本轮；内部自动重试不重复计数，收到上游响应即重置，业务校验失败不视为连接故障。人工 resume 后重新计数，不自动后台重试（ADR 0019）。
_Avoid_: 每个内部 retry 都计数、任何业务错误都熔断、连接故障后逐票无限刷失败

**baostock 日请求预算**:
baostock 协议动作（login/logout/query/page）的本地自然日额度；45,000 警告、50,000 停止新租约/新请求，Asia/Shanghai 重置（ADR 0019）。
_Avoid_: 只统计数据查询、5 万后再说

**MCP baostock 租约工具**:
`baostock_lock`（acquire/release/status）；无实例租约的相关数据工具返回 `baostock_locked`，agent 必须先获得用户确认再 acquire（ADR 0019）。
_Avoid_: 数据工具自动申请租约、静默排队

### Skill 家族（继承自旧项目词汇）

**Agent skill**:
独立的、自包含的 agent 能力包（SKILL.md + 可选脚本），由外部 AI agent 在会话中加载使用。本项目交付的 skill 均属此类，供通用 agent 使用，不绑定特定仓库。
_Avoid_: skill（不加限定时）

**协作 skill**:
本仓库 `.agents/skills/` 下的纯 Markdown 流程指引，仅服务于本仓库的开发协作过程。
_Avoid_: agent skill

**工具函数 skill**:
基础证券计算能力的 agent skill，内含 Python 脚本。指标计算（MA/MACD/BOLL/RSI 等）与序列数学工具（一阶/二阶导数）。经管道组合消费纯读 `query_daily_qfq` 吐出的 JSON（stdin 进 stdout 出），不直接访问数据库；现算现用，结果不物化，并传递 pending、混合隔离和 Universe 排除披露。
_Avoid_: 指标库

**方法论 skill**:
表达一套完整分析/选股方法（如 SEPA）的 agent skill，以判断逻辑与框架指引为主体，调用工具函数 skill 获取计算结果。
_Avoid_: 策略 skill、分析框架

**编排 skill**:
跨工具与子技能编排一个完整分析工作流的 agent skill（如每日复盘、涨停/连板分析），轻脚本重编排：编排逻辑在 SKILL.md，结论由 agent 生成，计算仍经工具函数 skill 管道，结论经结论存储落库。

### 分析工作流

**每日复盘**:
收盘后（午市或全天）基于当日盘面数据做的市场级总结，结论经结论存储持久化。技能不内置调度，由用户手动触发 agent 执行；附调度配置说明（launchd/cron），供用户自行安装收盘后定时任务。核心数据抓取故障（三态契约的 upstream_unreachable / fetch_failed）即中止复盘、落**异常报告**（`files/daily_review_<date>_anomaly.md`），不落库结论；降级规则仅适用正常空数据（no_data_for_date / empty_ok）。
_Avoid_: 大盘复盘

**v5 复盘报告变体（正式 / 决策 / 一页速览）**:
收盘复盘（ADR 0040）一次产出三个变体：A 正式版落 `daily_review.close`，不含无数据依据的点位/概率/买卖动作；B 决策版落既有 `daily_review.close_predictive`，可含由 OHLC/均线派生的关键位与显式标注「主观判断、非回测概率」的情景权重及次日 10:30 可观察条件（不写买卖动作、不预填盘中数据）；C 一页速览只落文件不落库（≤35 行）。三者共用同一事实集与红线，`report_path`/`report_variants` 与实际文件逐字一致；`market_daily_series` 是从 30 日缓存零新增请求导出的多日广度/成交额序列，缺失日不插值。
_Avoid_: 把决策版写成确定性点位预测或买卖指令、多个候选版都写 `daily_review.close` 互相覆盖、把一页速览写入结论库

**v5.1 归因增强模块（描述性，未验证预测力）**:
每日复盘 v5.1 新增五类归因块（ADR 0040 §5）：`minute60.timeline`（9大指数60分钟+成交额前75已就绪子集的4时段时序，焦点池部分覆盖须披露、不得称全市场）、`hot_boards`（当日热门板块5/10日排名、量能比、前75内领涨/容量票）、`top75_flow`（30日成交占比序列与分位、新进/退出、连续上榜、高成交方向强弱与阶段描述）、`top75_atr_risk`（近10日高点回撤的ATR倍数与1/2ATR观察区，不构成止损指令）、`board_history_compare`/`board_linkage`（本月/上月/去年同月/去年全年对比与最近20日板块相关系数/同向比例）。均为描述性观察，不作预测、不构成买卖或止损建议；缺数据/部分覆盖按附录 F 披露。
_Avoid_: 把焦点池子集称为全市场、把ATR观察区写成止损指令、把高集中+多数下跌直接写成已验证阶段规律、把板块历史联动当领先预测信号

**板块轮动**:
每日领涨 / 领跌榜的换手与名次迁移——每日复盘第二节的主读数是"换没换"（每日涨跌幅前 10 排名矩阵：一级/二级 × 涨幅/跌幅 × 最近 10 个交易日，逐日 change_percent 原值，不剔负值行，缺日整列「—」；#289）。
_Avoid_: 把 5/10 日累计涨跌叫板块轮动、用其他口径表格的排名当本项目的板块轮动

**板块趋势**:
同一板块跨日累计方向与延续性——每日复盘第二节的 5 日 / 10 日累计列与极值表（走 `chg` 管道末点，与每日排名矩阵不同源，报告中各自注明口径）。
_Avoid_: 把单日名次变化叫板块趋势、把两块口径混成一套数字

**相对强弱（RS）（探索类）**:
申万二级板块相对单个主要指数的 20 日累计涨跌幅差：`RS_t(板块, 指数) = 板块 20 日累计涨跌幅_t − 该指数同窗累计涨跌幅_t`；对 9 个主要指数分别各算一条（不设等权综合版），板块样本 = 申万二级按 5 日累计涨跌幅取前 5 + 后 5（并列按 `board_code` 升序），曲线取最近 20 个交易日（T-19..T；板块序列需 40 交易日）。每日复盘第五节的辅助读数（`summary.json` → `board_rs`），**探索类（exploratory）指标：口径未经验证、不参与结论强度**，报告正文只给一句概括、90 条曲线明细放附录并标注「探索类指标，口径未经验证」；不做回归 / 拟合 / beta / R²（#317）。
_Avoid_: 把 RS 当已验证结论强度、做等权综合指数版 RS、用回归/beta/R² 替代差值曲线、把 20 日累计涨跌幅差叫「相对强度选股因子」

**RS 曲线斜率（探索类）**:
对一条 RS 差值曲线的 20 个点做最小二乘线性拟合所得斜率（管道 `slope --window 20 --on close`，4 位小数，单位 %/交易日）；窗口 20，前 19 点为 null，窗口不足 → `insufficient_data`。同样属**探索类（exploratory）指标：口径未经验证、不参与结论强度**（#317）。
_Avoid_: 把斜率叫趋势确认信号、把窗口 1 当斜率、把斜率与回归 beta 混用

**技术分析观察窗**:
每日复盘中用于展示与识别近期价格行为的最近 10 根交易日 K 线；观察窗不替代指标自身的计算周期，BOLL、ATR、MACD 分别使用足够历史序列按各自标准参数计算。缺日按对应资产的数据缺口规则披露，不跳过缺日凑成连续 10 根。首期仅用于 close 模式的完整日 K，midday 不输出未完结当日 K 线的形态或破位状态。
_Avoid_: 用 10 根数据直接冒充 BOLL(20,2) / ATR(14) / MACD(12,26,9) 的完整计算窗

**技术分析成交额口径**:
指数、申万板块与个股在每日复盘技术分析中统一使用 `amount` 判断放量、缩量与成交额形态；库内金额单位为万元，报告展示可换算为亿元。`volume` 不与成交额混称，也不跨资产类型比较。
_Avoid_: 把成交量和成交额混为同一口径、跨指数/板块/个股直接比较 volume

**技术分析关注池**:
每日复盘执行技术分析的现有对象集合：9 个主要指数、runner 已有的板块极值样本、当日成交额前 75 个股；正文只展示会改变判断的对象，不把技术分析扩展为全市场个股扫描。
_Avoid_: 对全市场个股逐一输出 K 线形态、把未取数个股写成已分析

**技术状态三轴（proposal.1）**:
每日复盘技术分析的分层表达：背景轴描述 BandWidth、ATR/close 与成交额的压缩或扩张，方向轴描述 MACD 零轴与交叉所给出的倾向，触发轴描述价格、大实体、成交额和波动扩张是否共同发生。三轴分别陈述，组合状态属于待回测规则，不提升核心结论强度。
_Avoid_: 把压缩直接叫变盘、把 MACD 倾向当确定方向、把单根大实体或触轨当突破确认

**涨停/连板分析**:
收盘后基于当日涨停池与强势股池做的市场级涨停结构分析：连板梯队与晋级率（经工具函数 skill 的 promote 指标管道计算，不手算）、涨停归因、龙头点评，结论以 `limit_up.close` 类型经结论存储落库。可单独触发，也由每日复盘（close 模式）编排调用，其摘要编进复盘结论。
