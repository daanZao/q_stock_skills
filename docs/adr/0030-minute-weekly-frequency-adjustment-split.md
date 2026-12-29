# ADR 0030：多频率 K 线的前复权口径——60 分钟上游 qfq 初始化、周线全本地自算

Status: Accepted
Baseline: 0.1.0rc1

## Context

需要把 baostock 的 60 分钟线与周线引入库内，沿用 ADR 0021 的 raw/qfq 模型与 ADR 0019 的租约、额度纪律（spec #354，wayfinder 地图 #343，决策 #347/#348/#349/#350/#352）。

ADR 0021 的两条隐含前提在两种新频率上分别失效：

- 日线把「一根 bar ↔ 一个交易日」当作恒等关系，事件重锚写成「事件日 T，缩放 `trade_date < T` 的行」。周线的 bar 落在该周最后一个交易日，除权日不保证与之对齐，同一周的 bar 既不属于「T 之前」也不属于「T 之后」。
- 日线靠上游 `adjustflag=2` 的完整响应完成初始化，本地只做前向重锚。分钟线在立项时若照搬，就要把「分钟 `adjustflag=2` ≡ 不复权 × `foreAdjustFactor`」当作前提，而立项当时没有任何一手证据（该前提后来由 #451 一手探针支持并经用户拍板改判，现行口径见 Decision §2）。

一手事实（research/60m-weekly-upstream，官方文档与客户端源码）：60 分钟线可用起点是 2020-01-03（官方「近 5 年」口径，2015 是 2018 年的旧口径）；复权对分钟线与周线均已支持；分钟线没有 `preclose/turnover_rate/change_percent/tradestatus/isST` 来源列，周线没有 `preclose/tradestatus/isST`；官方文档称「分钟线停牌无行、周线停牌有行且换手率为 0」，但真实抽样（#346 P8 与 #372，2026-12-22）显示停牌日存在**两种形态**——0 行或返回 bar（#346 见 4 根全 0 行；#372 两票停牌日 0 行、其余有 bar 交易日恒 4 根），因此不能把「每交易日含停牌恒 4 根」当硬判据：有 bar 的交易日须 4 个标准收盘时刻，经日线 `tradestatus=0` 确认的 0 行停牌日不算交易日缺口并单列披露；60 分钟线没有全市场批量接口，只能逐票请求，页 2000 行（#346 2026 窗口单票 936 行、1 页；#372 抽样 932–936 行、1 页，已实测）。

## Decision

### 1. 频率维度

- 个股 60 分钟线保留 raw 与 qfq 两张表：`stock_minute60_raw` / `stock_minute60_qfq`；周线不建 raw 事实表、不做历史 raw 抓取，只建一张派生读表 `stock_weekly_qfq`（个股多频率主体共 3 张表；9 大指数 60 分钟事实表 `index_minute60` 由 ADR 0036 §2 另行决定）。
- 60 分钟线业务键 `(stock_code, trade_date, bar_time)`，显式落 `trade_date` 列（由上游 `time` 前 8 位派生），`bar_time` 保存上游 17 位 `time` 原串。周线业务键 `(stock_code, trade_date)`：`trade_date` 取该周最后一个有日线行的交易日（全本地自算唯一口径，#380）。
- 前复权事件表与频率正交：两种频率共用 `stock_qfq_event`，事件仍是「单票某除权日的 fore 段乘数」。`qfq_anchor_date` 保持日期粒度（与 `ex_date` 同源），不升到 bar 时刻；pending 为整票粒度。
- 没有来源的列存在但恒为 NULL，并在数据字典里显式登记为能力降级；不得由近邻值臆造。

- 窗口：60 分钟线 `20260101` 起（首个交易日 2026-01-05；固定起点 + 向前追加，不回填 2020–2025）；周线 `20120101` 起，与日线读模型及测试基准库同窗。窗口是对外范围的显式决定，扩窗须另行授权并以当时的一手探针为准。

### 2. 60 分钟线：上游 qfq 初始化 + 本地前向事件重锚（与日线同构，#451）

- **初始化消费上游 `adjustflag=2`**：`stock_minute60_qfq` 初始化 = 上游 `frequency="60"`、`adjustflag="2"` 的完整单票响应整窗写入（`value_origin='upstream_qfq'`、行级 `adjustflag` 按上游返回值写 `2` 或 `3`、`qfq_anchor_date` = 窗口内最后交易日、`adjustment_status=NULL`、`source` 继承请求来源、`preclose` 恒 NULL）。raw 事实表 `stock_minute60_raw` 仍拉 `adjustflag="3"` 完整响应（严格要求行 `adjustflag=3`）。
- **允许 qfq 响应行级 `{2,3}` 混合原样入库**：上游在 `adjustflag=2` 请求下可能对上市首日等区间返回 `adjustflag=3` 行（生产实测 688808 在 2026-04-24 上市首日 4 根 bar 标 3、其后 660 根标 2，与该票 `stock_daily_qfq` 20260424 行 `adjustflag=3, value_origin='upstream_qfq'` 形态一致）。用户拍板允许原样入库：`validate_qfq_payload` 在期望 2 时逐行接受 `{2,3}` 并保留行内真实 flag（不改写为 2），`replace_minute60_qfq_rows` 按行写入 `adjustflag`；raw 请求期望 3 时仍严格要求 3。
- **前向事件与日线同形**：事件日 T、乘数 `f_T = fore_prev / fore_cur`、只缩放 `trade_date < T` 的 bar（`value_origin='local_reanchor'`）、成功则推进本表锚；事件登记共用 `stock_qfq_event`（`ON CONFLICT (stock_code, ex_date) DO NOTHING` 保留日线既有因子行），分钟线水位只取本表 `stock_minute60_qfq.qfq_anchor_date`（初始化取窗口内最后交易日，前向事件仅在 `ex_date` 大于自身水位时作用并单调推进），绝不以共享事件行存在为判据。分钟链路不改写 `stock_qfq_event` 已有因子与日线任何价格、状态或锚。
- **落值与停牌形态**：`value_origin` 初始化行为 `upstream_qfq`、前向事件缩放行为 `local_reanchor`（旧口径遗留的 `raw_identity` 仅为迁移前存量兼容值，新写链不再产出）；`preclose` 恒 NULL（60 分钟线无来源列）。停牌日上游存在 0 行或返回 bar（如 4 根全 0 行）双形态（#346 P8、#372 实测）：返回的 bar 原样落库、不过滤（0 乘因子仍 0）；0 行则无行、不臆造。
- **写入链**：`qfq-backfill --frequency 60` / `qfq-refresh --frequency 60` 在**同一事务**内经 `replace_minute60_raw_rows` 与 `replace_minute60_qfq_rows` 完成 raw 与 qfq 两窗口整窗替换、分别回读业务哈希校验并写 `qfq_backfill_commit`（`frequency='60'`，绑定 raw 业务哈希）台账；`qfq-catchup --frequency 60` 在恢复基线上有界追赶并同事务写入两窗口。`value_origin` CHECK 含 `'upstream_qfq'`（迁移 `034_minute60_qfq_upstream_origin.sql`）。事件重锚失败在 `stock_minute60_qfq` 整票标 `adjustment_status='reanchor_pending'` 并停止该票后续事件处理，不触碰日线状态。
- **resume 与补抓边界**：`qfq-catchup --frequency 60 --resume` 对已提交票 0 上游请求跳过，且**不再本地补派生**缺失分钟 qfq（上游口径无本地替代来源）；发现上游初始化缺失须显式执行 `qfq-refresh --frequency 60` 重抓。
- **依赖边界**：`stock_minute60_qfq` 只依赖 `stock_minute60_raw`（同源事实）与 `stock_qfq_event`（事件登记），**不读写日线价格表、不受日线 pending/混合隔离门禁阻断**（原日线比值派生函数 `_daily_ratio`/`derive_minute60_qfq_rows` 已删除，58 只混合票与 `688121` 不再被连带阻断）。跨表对齐只作研究对拍参考：#451 只读探针（2 票 `000617`/`600519` × 15 交易日 `20261207–20261225`）显示上游 `frequency="60" adjustflag="2"` 返回与 `adjustflag="3"` 同构（1 页/票、60 行/票），15:00 bar close 与 `stock_daily_qfq.close` 精确相等（`000617` 20261207 `6.0898362`；`600519` 20261207 `1506.92680872`），即处于「不复权 × 日线因子」水平；单轮小样本不外推长期全市场恒等。

### 3. 周线：全本地自算（取消上游来源 B）

- **唯一来源：本地聚合派生（`local_derived`）**（#380 用户拍板，取代原「混合隔离票上游直取」决策）。对可证明 qfq 完整的票（分类窗口取完整日线窗口 `20120101` 起，窗口内无 `adjustflag=3`、`adjustment_status` 为空），由 `stock_daily_qfq` 按「股票 × 自然周（ISO 周，周一起）」纯 SQL 聚合，零上游请求、零租约。行 `value_origin='local_derived'`、`source='local_derived'`、`adjustflag=2`、`preclose/tradestatus/is_st=NULL`、`adjustment_status=NULL`；`trade_date` 取该周最后一个有日线行的交易日；开高低收取首日开盘与区间极值、末日收盘；成交量、成交额求和；`turnover_rate`：整周 `sum(volume)=0`（整周停牌）记 `0`，否则 `sum(turnover_rate)`（`sum` 跳过 NULL：部分停牌日 `turn=NULL` 不阻断其余交易日求和，整周换手率全 NULL 时结果自然为 NULL）；`change_percent` 用区间公式 `(末日 close − 首日 preclose) / 首日 preclose × 100`（首日 preclose 空/0 → NULL）；`qfq_anchor_date` 取输入窗口日线 `max(qfq_anchor_date)`（SQL 行值与摘要一致）。
  - **不直接对周线乘除权因子**：除权日落在周中时，一根周 bar 跨「T 之前」与「T 及之后」两段日线，整根缩放必然错算开盘价基数与涨跌幅。日线事件重锚只改 `stock_daily_qfq`（ADR 0021 不变），周线通过**重新聚合已重锚的日线**天然完成前复权同步，量额与区间涨跌幅同时自洽。
  - **增量落本周时机（最后交易日门禁）**：每日增量在日线 qfq 追加与事件重锚完成后（非核心段）执行本地同步：仅当批次目标交易日 `T` 是其所在自然周的最后一个交易日（`T` 之后到本周日之间无交易日；用库内 `index_daily` 已知区间真实交易日 + `dates.is_trading_day` 公告休市表判定，兼容「周一开、周二休、周三–周五开」周一不落、周五才落，以及周四为最后交易日周五休的场景）且该票当周 `max(trade_date)=T` 时，才聚合写入本周周线；否则不新增本周半周行并披露原因。历史/全窗重算只写窗口内已收完的自然周（截止日所在周若仍有后续交易日则不写本周），但已收完周内个股缺末日日线时仍取该周最后有日线行的交易日。
  - **事件后历史周重算区间**：本轮发生日线历史重锚（`reanchored_rows>0`）、重锚恢复全窗刷新或新初始化的票，用当前 `stock_daily_qfq` 重算 `< 本周周一` 的已完成历史周线（覆盖最早受影响事件周到前一周，未变周幂等结果不变）。本周周线等本周收周后再聚合。
  - **休市表覆盖边界**：`dates._MARKET_CLOSURES` 公告休市表只覆盖 2023–2026（2027 起须按交易所公告补齐）；前瞻日超出休市表覆盖年份且超出库内指数已知日期时，无法证明周末完整，当前周跳过写入并披露 `holiday_calendar_uncovered`，绝不盲写。
  - **混合隔离与 pending 门禁**：分类判据窗口固定从 `20120101` 起（窄窗不缩窄）。窗口含 `adjustflag=3` 的混合隔离票本地日线不可信，**不派生、不写、也不请求上游周线**（`error_kind='mixed_isolated_no_weekly'`，`source_mode=NULL`），覆盖核验标记 `applicable=False`/`coverage=not_applicable`（不计 gap），待日线洗纯后本地重算自动补齐；pending 票不新增行、同步既有 `local_derived` 行 pending 状态（`pending_blocked`）。
  - **取消来源 B（`upstream_weekly`）**：原混合隔离票上游 `frequency="w"` 整票替换写链移除；CLI 保留 `--include-upstream-weekly` 参数兼容拼参，但显式传入即返回 `error_kind='upstream_weekly_disabled'`、退出码 2（0 上游、零写入），不静默忽略。DDL 的 `value_origin` CHECK 保留 `'upstream_weekly'` 仅为兼容既有 schema 与锚点，新写链不再产出该值。适配层只读 `fetch_weekly_result` 保留供研究对拍（如 #373），不属产品写链。
- **只读读面**：周线开放只读 MCP 工具 `query_weekly_qfq`（须带服务端聚合模式，供全市场周线广度与历史分位），与读三大报表的 `query_financials` 的边界见 ADR 0035（#352「新频率本期不开读面」的原立场不再适用于周线）。
- **台账与 resume**：周线不写 `qfq_backfill_commit` 台账、无分段续抓断点（幂等重算）。单票 `qfq-refresh --frequency w --resume` 规则同前：由 `--report-dir` 定位已完成 `summary.json`，核验 `frequency='w'`、票号与 `params.code` 一致及 API 显式给出的 `code`/`start`/`end` 匹配后 0 请求返回，不一致 `resume_conflict`；`qfq-catchup --frequency w --resume` 缓存命中须 `end`/`start`/`baseline_date`/`codes` 全一致，否则本地重算。

### 4. 入口与节奏

- 复用既有命令族，加显式 `--frequency d|w|60`（默认 d），不新增顶层子命令；`manifest` 带 `frequency` 与按频率的 `fields`/`business_key`，`resume` 按频率精确校验（缺 `frequency` 的旧日线 manifest 按 `d` 兼容）。`qfq-backfill --frequency w` 不支持（周线不建 raw、不做历史回填）；`qfq-catchup --frequency w` 为有界本地重算（CLI 仍要求 `--restore-baseline`、零上游）；周线全市场批量走 `qfq-refresh --frequency w --all-market`（纯 SQL 本地聚合、0 上游 0 租约；混合/pending 跳过并披露；`--include-upstream-weekly` 显式传入报 `upstream_weekly_disabled` 退出码 2；与 `--code` 互斥、不支持 `--resume`、显式拒绝 `--backup-dir` 并返回 `backup_unsupported`，全市场写前备份用 `restore-backup` 全库 `pg_dump`；`--max-runtime-seconds` 在该批量入口的本地派生阶段强制生效，按票间检查、到期完成当前票停止并披露剩余）。生产 `qfq-backfill --frequency 60`/`qfq-refresh --frequency 60` 的 `--start` 白名单只有 `20260101`。
- 备份与恢复：`qfq_backup.backup_frequency` 增 schema 2 多表逻辑备份（`60`=`stock_minute60_raw`+`stock_minute60_qfq`、`w`=`stock_weekly_qfq`），`restore_qfq` 按 `schema_version` 自动分派（1=既有日线口径不变）；单票 `qfq-refresh --frequency w --code` 支持 `--backup-dir`。人工生产重置 SQL 清 `stock_daily_raw/stock_daily_qfq/stock_minute60_qfq/stock_weekly_qfq/qfq_backfill_commit`，**保留 `stock_minute60_raw`**：它是不复权上游原始事实、不依赖日线 qfq 或锚，保留避免 5,228 个上游动作重抓；台账已清空故禁止旧 manifest/resume，分钟 qfq 需另行显式重建。
- 个股 60 分钟日常增量不接 morning / close 自动批；**指数 60m 每日增量例外挂在 `close` 非核心 section**（入口 `index --frequency 60`，20:30 批内 +9 个逻辑查询、独立成败只记缺口不进核心中止线，依据 ADR 0036）。周线本地同步挂在**日线 qfq 增量与事件重锚完成之后**（非核心段、独立成败、失败回滚不影响日线/morning 核心段）：#356 未实施前挂在 `morning` 的 `stock_daily_qfq` part 内（以批次目标交易日判定是否周末最后交易日，不用运行当天），公开函数 `weekly_qfq.sync_weekly_after_daily_increment` 供 #356 `close` 的 `stock_daily` 面直接复用。
- 排期拆成两个独立执行项：周线首次全市场构建（纯本地自算、分钟级、0 上游请求、0 租约）先，60 分钟线后（每票 raw + qfq 两次逻辑查询、全市场约 10,452 个动作，单票各 1 页）。
- 个股 60 分钟线只读 baostock、写自己的 raw 与 qfq 两张表，**与日线、周线价格链互不依赖，也不进 morning 自动批**（日线 `close` 仅经非核心 `index --frequency 60` 段采集 9 指数自身事实，与个股 60m 回填独立），因此 `morning` / `close` 照常运行，不因个股 60m 回填停批。
- **60 分钟只读读面**：个股与指数 60m 均开放只读 MCP 工具（`query_minute60_qfq`、`query_index_minute60`，只读 `MCP_PG_DSN`、不触发上游或租约，详见 ADR 0036 §4），全部工具数与 schema 以外部契约快照为准。
- 60 分钟回填**必须支持断点续传**（硬要求）：manifest 是运行身份（含 `frequency`），提交台账是断点判据，恢复矩阵沿用日线 `qfq-backfill` 的那套（已提交 0 请求跳过、暂存直接提交、状态不明 `checkpoint_conflict` 禁自动重抓）；进程中断、到达运行时上限、日预算耗尽均可同 manifest `--resume` 续跑。
- 这不放松 ADR 0019：`--max-runtime-seconds` 强制；大回填**不得与 morning / close / daily / 因子批重叠执行**（单 baostock 租约互斥）——「可同日安排」与「不得并发」是两回事，额度侧 5,228 + morning 个位数动作仍远低于 45k 警告线。

## Considered Options

- **周线全量取上游、不做本地派生**：拒绝。全市场逐票 5,228 个动作与约 9 小时，只为一个可由已有日线聚合得到的序列。
- **周线对干净票也取上游**：拒绝。日线 qfq 重锚后已是同一口径的完整序列，聚合是确定的，取上游只多花动作。
- **混合隔离票用本地混合日线派生**：拒绝（仍成立）。那 58 只票的本地日线本身混合了 `adjustflag=3` 行、整窗不可用；全本地自算下此类票周线暂不生成并披露，待日线洗纯后补。
- **混合隔离票继续走上游周线（原来源 B）**：拒绝并废止（#380 用户拍板）。上游周线实测存在跨年假期短周缺行与 O/H/L/量区间混拼；交易日历只能识别缺失自然周，无法还原缺失周量额或拆分混拼 OHLC。与其把上游异常行写入派生读表，不如统一本地自算并保持门禁披露。
- **周线自己复用日线的本地事件重锚**：拒绝。派生天然继承日线锚，不需要周线自己的重锚，也不需要自己判事件。
- **60 分钟线上游 `adjustflag=2` 初始化（现行采纳方案）**：立项初期曾因缺乏「分钟 `adjustflag=2` ≡ 不复权 × `fore`」一手证据而拒绝；#451 小样本只读探针验证其 15:00 收盘与日线 qfq 一致后由用户拍板采纳（见 §2），以解除对 `stock_daily_raw` 的绑定。长期恒等性仍列为待验证项。
- **60 分钟线以本地日线比值初始化（原方案）**：已废止（#451 推翻）。原方案用同一 `trade_date` 的日线 `qfq.close / raw.close` 比值乘当日全部 bar（`value_origin='raw_identity'`），虽省一次 qfq 请求，但使分钟 qfq 依赖 `stock_daily_raw`（受生产冻结边界 20261207 限制只能覆盖 20261207–20261225）并被日线 pending/混合隔离连带阻断（58 只混合票与 `688121`），且与「60 分钟线独立于日线」自相矛盾。
- **60 分钟 qfq 请求强制行 `adjustflag=2`（不允许保留 3）**：拒绝。上游会对上市首日等区间混合返回 `3` 与 `2`（如 688808 首日 4 根为 3），与日线 `stock_daily_qfq` 形态一致；原样保留真实 flag 才能反映上游不复权/前复权区段边界。
- **60 分钟线逐票拉因子历史自算**：拒绝作默认。多 5,226 个动作，且要重新证明与日线锚一致；保留为日线数据缺口时的备选。
- **两种频率各建一份事件表**：拒绝。事件是股票级别的除权事实，与 bar 频率无关，复制会制造两份不一致的锚。
- **`qfq_anchor_date` 升到 bar 时刻**：拒绝。锚表示「前复权事件版本水位」，版本由事件日决定，不是 bar 时刻。
- **给新频率新增独立子命令**：拒绝。外部契约快照收录 CLI 顶层子命令名，加参数不改快照，加子命令会打破它。

## Consequences

- 60 分钟线初始化 qfq 值来自上游 `adjustflag=2`，前向事件缩放行为本地 `local_reanchor`；上游长期是否始终与日线 qfq 同水平、全市场覆盖与差异分布均待验证，须靠 `value_origin`、行级 `adjustflag`、锚日期与抽样对账披露。
- 60 分钟 qfq 的初始化可用性不再绑定日线价格表或日线 pending/混合隔离，但每票初始化需 raw + qfq 两次逻辑查询（全市场约 10,452 动作，约占官方日预算 5 万的 21%，实测 raw 部分 5,226 票耗时约 1 小时 52 分），仍须串行排期并受 baostock 日预算与租约约束。
- 周线行统一来自本地 `stock_daily_qfq` 聚合（`value_origin` 恒 `local_derived`），全表只有一套 `trade_date` 与聚合口径，彻底避开上游周线假期周缺行/混拼与两套日期对齐问题。代价是混合隔离票在本地日线洗纯前无周线可用（覆盖核验显式标不适用而非缺口）。
- 本地派生的换手率与涨跌幅是本地口径，可能与上游周线不同，必须在文档里声明，不得声称与上游一致；125 个随机周抽样虽在容差内一致，上游自身已证实存在假期周缺行/区间不一致异常（#372 `000686`），本地按日线自洽口径重算，库内不再追改或拼接上游周线行。
- 增加 3 张表：60 分钟 raw/qfq 两表约 1,280–1,960 万行（2026 窗口），周线派生表约 267 万行；备份、恢复基线、数据库锚点与数据字典的覆盖面随之扩大。恢复基线仍只覆盖日线三表（`frequency_scope="d"` / `frequency_not_supported` 显式披露）；事件抽样对账对 60/w 返回 `not_applicable`；冻结直接交付族不纳入 60/w（`not_included`）；覆盖核验新增可选子段（默认七段不变）。生产预检工件的 `write_tables` 完整列出各频率事务全部写入表（`--frequency 60` 为 `stock_minute60_raw`、`stock_minute60_qfq`、提交台账与 `collection_log` 四表），`qfq_max_date` 读原始事实表最大日期作为回填水位。
- 人工重置保留 `stock_minute60_raw` 后，`stock_minute60_qfq` 与旧提交台账被清空：旧运行不得凭保留的 raw 跳过重建，须显式重建分钟 qfq（`qfq-refresh --frequency 60` 或新运行）。
- 已由 #346 最小真实探针（2026-12-22 单轮样本）与 #372 抽样（2026-12-22）钉死：60 分钟 `time` 为 17 位 bar 收盘时刻，有 bar 的交易日恒 4 个标准收盘时刻（#372 1,168 个有 bar 交易日全部 4 后缀），停牌日上游存在 **0 行**（#372 `300245` `20260428`、`600187` `20260430`，日线 `tradestatus=0`）与 **返回 bar**（#346 P8 4 根全 0 行，另见 0.5 价零量 bar）双形态；60 分钟 2026 窗口单票 1 页（#346 936 行；#372 932–936 行）；上游周线 `date` 在非假期周样本为周五且等于最后交易日；125 个随机周（5 票 ×25）本地样本与上游在容差内一致（0 越界单元、125 个 `trade_date` 全部精确一致），但全序列每票本地 764 周 vs 上游 763 周（上游缺 `000686` `20141229` 周并在 `20150109` 行混合跨 8 日 OHLC 与 5 日量/换手）→ 本地聚合按日线自洽口径、不追改上游异常；后续 #380 起库内周线已统一全本地自算。仍待验证（不阻塞实施、禁止写成结论）：停牌双形态的触发分布比例、半周/假期周周线 `date` 一般规则、周五 20:00 前取当周周线是否被拒、10:30 分钟 open 偶发 0.01–0.02 差原因、上游长期可用性与限流表现。
- 指数 60m 入库的残余差异：9 大指数 60m 单表 `index_minute60`（不复权、无停牌豁免，入口 `index --frequency 60`）挂 `close` 非核心段，指数层事实与个股层各自独立就绪（详见 ADR 0036）；ETF 分钟线仍为非目标。指数 60m 的上游 baostock 字段/可得性在实施前须先经最小探针验证。
- ADR 0021 的日线口径不受影响；本文只对新增频率的分治负责。
