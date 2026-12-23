# ADR 0030：多频率 K 线的前复权口径分治——分钟线自算、周线分流

Status: Accepted
Baseline: 0.1.0rc1

## Context

需要把 baostock 的 60 分钟线与周线引入库内，沿用 ADR 0021 的 raw/qfq 模型与 ADR 0019 的租约、额度纪律（spec #354，wayfinder 地图 #343，决策 #347/#348/#349/#350/#352）。

ADR 0021 的两条隐含前提在两种新频率上分别失效：

- 日线把「一根 bar ↔ 一个交易日」当作恒等关系，事件重锚写成「事件日 T，缩放 `trade_date < T` 的行」。周线的 bar 落在该周最后一个交易日，除权日不保证与之对齐，同一周的 bar 既不属于「T 之前」也不属于「T 之后」。
- 日线靠上游 `adjustflag=2` 的完整响应完成初始化，本地只做前向重锚。分钟线若照搬，就要把「分钟 `adjustflag=2` ≡ 不复权 × `foreAdjustFactor`」当作前提，而这没有任何一手证据。

一手事实（research/60m-weekly-upstream，官方文档与客户端源码）：60 分钟线可用起点是 2020-01-03（官方「近 5 年」口径，2015 是 2018 年的旧口径）；复权对分钟线与周线均已支持；分钟线没有 `preclose/turnover_rate/change_percent/tradestatus/isST` 来源列，周线没有 `preclose/tradestatus/isST`；官方文档称「分钟线停牌无行、周线停牌有行且换手率为 0」，但真实抽样（#346 P8 与 #372，2026-12-22）显示停牌日存在**两种形态**——0 行或返回 bar（#346 见 4 根全 0 行；#372 两票停牌日 0 行、其余有 bar 交易日恒 4 根），因此不能把「每交易日含停牌恒 4 根」当硬判据：有 bar 的交易日须 4 个标准收盘时刻，经日线 `tradestatus=0` 确认的 0 行停牌日不算交易日缺口并单列披露；60 分钟线没有全市场批量接口，只能逐票请求，页 2000 行（#346 2026 窗口单票 936 行、1 页；#372 抽样 932–936 行、1 页，已实测）。

## Decision

### 1. 频率维度

- 60 分钟线保留 raw 与 qfq 两张表：`stock_minute60_raw` / `stock_minute60_qfq`；周线不建 raw 事实表、不做历史 raw 抓取，只建一张派生读表 `stock_weekly_qfq`。全 spec 共新增 3 张表。
- 60 分钟线业务键 `(stock_code, trade_date, bar_time)`，显式落 `trade_date` 列（由上游 `time` 前 8 位派生），`bar_time` 保存上游 17 位 `time` 原串。周线业务键 `(stock_code, trade_date)`：来源 A 的 `trade_date` 取该周最后一个有日线行的交易日，来源 B 取上游返回的周 `date`（#346 非假期周样本中两者相同；半周/假期周仍待验证）。
- 前复权事件表与频率正交：两种频率共用 `stock_qfq_event`，事件仍是「单票某除权日的 fore 段乘数」。`qfq_anchor_date` 保持日期粒度（与 `ex_date` 同源），不升到 bar 时刻；pending 为整票粒度。
- 没有来源的列存在但恒为 NULL，并在数据字典里显式登记为能力降级；不得由近邻值臆造。

- 窗口：60 分钟线 `20260101` 起（首个交易日 2026-01-05；固定起点 + 向前追加，不回填 2020–2025）；周线 `20120101` 起，与日线读模型及测试基准库同窗。窗口是对外范围的显式决定，扩窗须另行授权并以当时的一手探针为准。

### 2. 60 分钟线：本地自算前复权

- 不消费上游分钟 `adjustflag=2`，拉 `adjustflag=3` 的完整历史响应作 raw 事实。
- 初始化以日线已锚定的前复权水平为基准：同一 `trade_date` 的日线 `qfq.close / raw.close` 比值，作为该交易日全部 bar 的统一乘数（除权在开盘生效，日内同尺度）。该路径零额外上游请求，且与日线锚严格一致。
- 前向事件与日线同形：事件日 T、乘数 `f_T = fore_prev / fore_cur`、只缩放 `trade_date < T` 的 bar、成功则统一推进锚；事件登记进共用事件表（`ON CONFLICT (stock_code, ex_date) DO NOTHING` 保留日线既有因子行，不改写日线已登记的因子）。分钟线水位只取 `stock_minute60_qfq.qfq_anchor_date`（初始化继承该票当前日线锚 `max(qfq_anchor_date)`，前向事件仅在 `ex_date` 大于自身水位时作用并单调推进），绝不以共享事件行存在为判据——日线可能已先登记该事件而未缩放分钟线。
- 落值：`value_origin` 的日线比值初始化行为 `raw_identity`、前向事件缩放行为 `local_reanchor`；`adjustflag` 恒 `2`；`source` 逐行继承 `stock_minute60_raw.source`；`preclose` 恒 NULL（60 分钟线无来源列）。停牌日上游存在 0 行或返回 bar（如 4 根全 0 行）双形态（#346 P8、#372 实测）：返回的 bar 原样派生落库、不过滤（0 乘因子仍 0）；0 行则无行、不臆造。
- 写入链：`qfq-backfill --frequency 60` 在单事务内完成 raw 窗口替换、同事务 `derive_minute60_qfq_rows` 派生分钟 qfq、`qfq_backfill_commit`（`frequency='60'`）台账与回读哈希校验；`qfq-refresh --frequency 60` 走同链并以 `replace_window=True` 整窗重建；`qfq-catchup --frequency 60` 在恢复基线上有界追赶并同事务派生。事件重锚失败在 `stock_minute60_qfq` 整票标 `adjustment_status='reanchor_pending'` 并停止该票后续事件处理，不触碰日线状态。
- 依赖边界：同票日线存在任意 `adjustment_status` pending 或 `adjustflag=3` 混合隔离时，整票分钟 qfq 不派生、不写（返回 `blocked` 与 `pending_rows`/`mixed_trade_date` 披露）；逐日缺日线 qfq 或日线 raw close 缺失/非正时跳过该日并计入 `skipped_dates`，不得用未核验的日线比值推算。

### 3. 周线：两条来源按日线完整性分流

- **来源 A：本地聚合派生**（默认）。对可证明 qfq 完整的票（分类窗口取完整日线窗口 `20120101` 起，窗口内无 `adjustflag=3`、`adjustment_status` 为空），由 `stock_daily_qfq` 按「股票 × 自然周（ISO 周，周一起）」聚合，行 `value_origin='local_derived'`、`source='local_derived'`、`adjustflag=2`、`preclose/tradestatus/is_st=NULL`、`adjustment_status=NULL`。`trade_date` 取该周最后一个有日线行的交易日；开高低收取首日开盘与区间极值、末日收盘；成交量、成交额求和；`turnover_rate`：整周 `sum(volume)=0`（整周停牌）记 `0`，否则 `sum(turnover_rate)`（`sum` 跳过 NULL：部分停牌日 `turn=NULL` 不阻断其余交易日求和，整周换手率全 NULL 时结果自然为 NULL）；`change_percent` 用官方区间公式 `(末日 close − 首日 preclose) / 首日 preclose × 100`，首日 preclose 为空或 0 时为 NULL。`qfq_anchor_date` 取该票窗口日线 `max(qfq_anchor_date)`（SQL 行值、读取返回值与摘要一致）。窄 `start` 调用派生入口时日线输入起点默认（或显式 `derive_start`）回退到 `start` 所在自然周周一，只按 `[start, end]` 过滤周行 `trade_date` 写出，保证边界周按完整自然周聚合；所有来源 A 派生入口的分流分类窗口起点均不晚于 `20120101`（#375）。窗口内日线 `adjustment_status` 非空（pending）时不派生、不新增行，仅把既有 `local_derived` 周线行同步标为代表 pending 状态（`reanchor_pending` 优先于 `factor_unverified`）。
  - 不需要除权周特例：日线 qfq 是同一口径的完整序列（事件后历史行已按 `f_T` 重锚），周内不存在尺度混用；周线也不判复权事件。
  - 换手率求和、区间涨跌幅是本地计算口径；125 个随机周抽样（#372，2026-12-22，5 票 ×25 周）与上游逐字段容差内一致（0 越界单元），但上游周线自身实测存在跨年假期周缺行与 OHLC/量区间不一致实例（`000686` 缺 `20141229` 周、`20150109` 行 OHLC 跨 8 个交易日而量与换手只覆盖 `20150105–09`），因此本地聚合口径保持日线自洽（按周内所有有日线行的交易日聚合），不追改上游异常，与上游在个别异常周可不重合，差异边界在文档中如实声明。
- **来源 B：直接取上游周线**。对日线已混合隔离的票（窗口内存在 `adjustflag=3`），日线不可信、不派生；向上游请求 `frequency="w"`、`adjustflag="2"` 的响应时**固定从周线窗口下界 `20120101` 取到 `end`**（调用方窄 `start` 只作披露字段 `start`/`effective_start` 保留，不截断历史），校验通过后在单事务内整票删除并写入，再按全量周线窗口回读业务哈希与行数（不一致回滚，旧行保留、不部分放行）。行 `value_origin='upstream_weekly'`、`source` 记承载适配器名（当前 `baostock`）、`adjustflag=2`、`qfq_anchor_date=NULL`、`adjustment_status=NULL`、`preclose/tradestatus/is_st=NULL`。响应出现 `adjustflag=3` 的混合窗口、完整性未证明或任何错误时同样整票拒绝、保留旧行。
  - 来源 B 的 `trade_date` 取上游返回的周 `date`，与来源 A 的「周内最后一个有日线行的交易日」在非假期周样本相同，半周/假期周可能不同（仍待验证），必须在数据字典显式对齐登记并按 `value_origin` 区分。
- **分流判据由日线状态决定**：窗口内有 `adjustflag=3` → 来源 B；无混合且无 pending → 来源 A；pending 票两条来源均不写、只同步既有本地派生行状态。不由人工选。
- 周线不进入日线的「按事件日缩放历史行」链路，也不修 ADR 0021 里按日匹配事件的那段代码。
- 刷新：来源 A 是本地重算（日线 qfq 变化即重聚合，不发请求）；来源 B 经 `qfq-refresh --frequency w --code ...` 走上游整票替换。周线不写 `qfq_backfill_commit` 台账、不提供分段续抓 resume 断点（幂等重算）；单票 `qfq-refresh --frequency w --resume` 由 `--report-dir` 指定运行目录（CLI 只允许 `--resume` 配 `--report-dir`，传 `--code`/`--end`/非默认 `--start` 在 CLI 入口即拒绝，且须显式 `--frequency w` 否则走日线 resume）；Python 层读取 `summary.json` 核验 `frequency='w'`、票号非空且与内部 `params.code` 一致，API 显式传入的 `code`/`start`/`end`（含 `'20120101'`）也须逐项一致，不一致返回 `resume_conflict`、0 请求退出；`qfq-catchup --frequency w --resume` 缓存命中另须 `start`、`baseline_date` 与 `codes` 一致，不一致按新参数本地重算（#375）。
- 2026-12-21 只读核对 `qstock_prod`：5,226 只票中 58 只带混合行（来源 B）、pending 0 只 → 来源 A 5,168 只。

### 4. 入口与节奏

- 复用既有命令族，加显式 `--frequency d|w|60`（默认 d），不新增顶层子命令；`manifest` 带 `frequency` 与按频率的 `fields`/`business_key`，`resume` 按频率精确校验（缺 `frequency` 的旧日线 manifest 按 `d` 兼容）。`qfq-backfill --frequency w` 不支持（周线不建 raw、不做历史回填）；`qfq-catchup --frequency w` 为有界本地重算（CLI 仍要求 `--restore-baseline`、零上游）；周线全市场批量走 `qfq-refresh --frequency w --all-market`（默认仅干净票纯 SQL 本地聚合、0 上游 0 租约；加 `--include-upstream-weekly` 才对混合隔离票逐票上游整票替换；与 `--code` 互斥、不支持 `--resume`、显式拒绝 `--backup-dir` 并返回 `backup_unsupported`，全市场写前备份用 `restore-backup` 全库 `pg_dump`；`--max-runtime-seconds` 在该批量入口的本地与上游阶段均强制生效，按票间检查、到期完成当前票停止并披露剩余）。生产 `qfq-backfill --frequency 60`/`qfq-refresh --frequency 60` 的 `--start` 白名单只有 `20260101`。
- 备份与恢复：`qfq_backup.backup_frequency` 增 schema 2 多表逻辑备份（`60`=`stock_minute60_raw`+`stock_minute60_qfq`、`w`=`stock_weekly_qfq`），`restore_qfq` 按 `schema_version` 自动分派（1=既有日线口径不变）；单票 `qfq-refresh --frequency w --code` 支持 `--backup-dir`。人工生产重置 SQL 清 `stock_daily_raw/stock_daily_qfq/stock_minute60_qfq/stock_weekly_qfq/qfq_backfill_commit`，**保留 `stock_minute60_raw`**：它是不复权上游原始事实、不依赖日线 qfq 或锚，保留避免 5,228 个上游动作重抓；台账已清空故禁止旧 manifest/resume，分钟 qfq 需另行显式重建。
- 日常增量本期不接 morning / close 批。
- 排期拆成两个独立执行项：周线先（分钟级、≈58 个上游动作），60 分钟线后（5,228 个动作、单票 1 页）。
- 60 分钟线只读 baostock、写自己的一张 raw 表与一张 qfq 表，**与日线、周线互不依赖，也不被 close / morning 消费**，因此 `morning` / `close` 照常运行，不因回填停批。
- 60 分钟回填**必须支持断点续传**（硬要求）：manifest 是运行身份（含 `frequency`），提交台账是断点判据，恢复矩阵沿用日线 `qfq-backfill` 的那套（已提交 0 请求跳过、暂存直接提交、状态不明 `checkpoint_conflict` 禁自动重抓）；进程中断、到达运行时上限、日预算耗尽均可同 manifest `--resume` 续跑。
- 这不放松 ADR 0019：`--max-runtime-seconds` 强制；大回填**不得与 morning / close / daily / 因子批重叠执行**（单 baostock 租约互斥）——「可同日安排」与「不得并发」是两回事，额度侧 5,228 + morning 个位数动作仍远低于 45k 警告线。

## Considered Options

- **周线全量取上游、不做本地派生**：拒绝。全市场逐票 5,228 个动作与约 9 小时，只为一个可由已有日线聚合得到的序列。
- **周线对干净票也取上游**：拒绝。日线 qfq 重锚后已是同一口径的完整序列，聚合是确定的，取上游只多花动作。
- **混合隔离票也用派生**：拒绝。那 58 只票的日线本身混合了 `adjustflag=3` 行、整窗不可用，派生无从谈起；这一类只能以上游周线为准。
- **周线自己复用日线的本地事件重锚**：拒绝。派生天然继承日线锚，不需要周线自己的重锚，也不需要自己判事件。
- **60 分钟线取上游 `adjustflag=2` 初始化**：拒绝。其与不复权 × fore 的等价性无一手证据，一旦不等价就要整表返工；自算路径不依赖这条假设。
- **60 分钟线逐票拉因子历史自算**：拒绝作默认。多 5,226 个动作，且要重新证明与日线锚一致；保留为日线数据缺口时的备选。
- **两种频率各建一份事件表**：拒绝。事件是股票级别的除权事实，与 bar 频率无关，复制会制造两份不一致的锚。
- **`qfq_anchor_date` 升到 bar 时刻**：拒绝。锚表示「前复权事件版本水位」，版本由事件日决定，不是 bar 时刻。
- **给新频率新增独立子命令**：拒绝。外部契约快照收录 CLI 顶层子命令名，加参数不改快照，加子命令会打破它。

## Consequences

- 60 分钟线的 qfq 值由本地乘算得到，可能与上游未来直接提供的分钟前复权存在尾差；来源元数据、锚日期与抽样对账是必要配套。
- 60 分钟 qfq 的可用性绑定到同票同日日线 qfq 的可用性；日线 pending 会连带阻断分钟线的历史重锚。
- 周线有两套行来源（本地派生 / 上游直取），同一张表内 `trade_date` 的取值口径可能不同；`value_origin` 必须逐行标注，数据字典必须说明两条口径。
- 本地派生的换手率与涨跌幅是本地口径，可能与上游周线不同，必须在文档里声明，不得声称与上游一致；即使 125 个随机周抽样在容差内一致，上游自身存在假期周缺行/区间不一致异常（#372 `000686`），本地聚合按日线自洽口径、不追改上游异常，个别异常周差异如实披露。
- 增加 3 张表：60 分钟 raw/qfq 两表约 1,280–1,960 万行（2026 窗口），周线派生表约 267 万行；备份、恢复基线、数据库锚点与数据字典的覆盖面随之扩大。恢复基线仍只覆盖日线三表（`frequency_scope="d"` / `frequency_not_supported` 显式披露）；事件抽样对账对 60/w 返回 `not_applicable`；冻结直接交付族不纳入 60/w（`not_included`）；覆盖核验新增可选子段（默认七段不变）。生产预检工件的 `write_tables` 完整列出各频率事务全部写入表（`--frequency 60` 为 `stock_minute60_raw`、`stock_minute60_qfq`、提交台账与 `collection_log` 四表），`qfq_max_date` 读原始事实表最大日期作为回填水位。
- 人工重置保留 `stock_minute60_raw` 后，`stock_minute60_qfq` 与旧提交台账被清空：旧运行不得凭保留的 raw 跳过重建，须显式重建分钟 qfq（`qfq-refresh --frequency 60` 或新运行）。
- 已由 #346 最小真实探针（2026-12-22 单轮样本）与 #372 抽样（2026-12-22）钉死：60 分钟 `time` 为 17 位 bar 收盘时刻，有 bar 的交易日恒 4 个标准收盘时刻（#372 1,168 个有 bar 交易日全部 4 后缀），停牌日上游存在 **0 行**（#372 `300245` `20260428`、`600187` `20260430`，日线 `tradestatus=0`）与 **返回 bar**（#346 P8 4 根全 0 行，另见 0.5 价零量 bar）双形态；60 分钟 2026 窗口单票 1 页（#346 936 行；#372 932–936 行）；上游周线 `date` 在非假期周样本为周五且等于最后交易日；125 个随机周（5 票 ×25）本地样本与上游在容差内一致（0 越界单元、125 个 `trade_date` 全部精确一致），但全序列每票本地 764 周 vs 上游 763 周（上游缺 `000686` `20141229` 周并在 `20150109` 行混合跨 8 日 OHLC 与 5 日量/换手）→ 本地聚合按日线自洽口径、不追改上游异常。仍待验证（不阻塞实施、禁止写成结论）：停牌双形态的触发分布比例、半周/假期周周线 `date` 一般规则、周五 20:00 前取当周周线是否被拒、10:30 分钟 open 偶发 0.01–0.02 差原因、上游长期可用性与限流表现。
- ADR 0021 的日线口径不受影响；本文只对新增频率的分治负责。
