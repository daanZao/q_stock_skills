# 多频率 K 线 CLI 手册：60 分钟线与周线（spec #354 / ADR 0030）

适用场景：按 `qstock-scheduler` 固定 CLI 入口写入 baostock **60 分钟线**（`stock_minute60_raw` / `stock_minute60_qfq`）与**周线**（`stock_weekly_qfq`）读模型，并按 `--resume` 断点续传、按备份/恢复/对账/覆盖核验治理。决策与原因见 [ADR 0030](adr/0030-minute-weekly-frequency-adjustment-split.md)；表语义、字段来源与降级列见 [数据库字典](database-dictionary.md) §4.1 与 §3.3；通用 qfq 回填/刷新契约见 [qfq CLI 设计](qfq-cli-design.md)、恢复后追赶见 [qfq-catchup 手册](qfq-catchup-cli.md)。

> 职责时点（2026-12-26）：CLI 是市场数据与 schema 的唯一写方；MCP 当前 21 个工具（个股 60m 与周线/财报已按 ADR 0035/0036/#434/#446 开放只读面），`scripts/mcp_pg_role.sql` 只读白名单 34 张（含 `stock_minute60_qfq`/`index_minute60`、不含 `stock_minute60_raw`）；外部契约快照为 CLI 39 命令 / MCP 21 工具（`--frequency` 与 `coverage --sections` 是既有命令参数）。线上历史备注见下节补记；指数 60m 替代源契约见 ADR 0039（Sina→Tencent）。

## 1. 范围与边界

- **Universe**：沿用既有口径——`stock_list` 的沪深 A 股，北交所 4/8/9 排除（ADR 0021 §2）。北交所分钟/周线不做。
- **窗口**：
  - 60 分钟线固定从 `20260101` 起（首个交易日 `20260105`），是**固定起点 + 向前追加**；不回填 2020–2025（官方可用下界 2020-01-03，将来扩窗须另行授权并以当时一手探针为准）。生产 `qfq-backfill --frequency 60` / `qfq-refresh --frequency 60` 的 `--start` 白名单**仅 `20260101`**。
  - 周线与 `stock_daily_qfq` 同窗，从 `20120101` 起。
- **非目标**：5/15/30 分钟线、月线 `m`、指数/ETF 分钟线、北交所新频率；不改 ADR 0021 日线口径；新频率不接 `morning` / `close` 自动批；不新增顶层子命令；不开放 MCP 读面（#352）；周线不对干净票发上游请求。
- **补记（2026-12-24，#425 决策 / ADR 0036；2026-12-26 ADR 0039）**：上列非目标中「指数/ETF 分钟线」的**指数部分已改判**——9 大指数 60 分钟线纳入库内事实，单表 `index_minute60`（不复权、无 qfq/pending/锚、无停牌豁免），入口 `index --frequency 60`，每日增量挂 `close` 非核心 section；窗口 `20260101` 起。**ETF 分钟线仍是非目标**。同次另修订「新频率不接 `close` 自动批」→ 仅指数 60m 例外挂非核心段（个股 60m 仍不接）；「不开放 MCP 读面」→ 开两个只读工具 `query_index_minute60` / `query_minute60_qfq`。实施已由 #445/#446/#447 完成；指数 60m 上游经 baostock 被推翻（官方无指数分钟线）后按 ADR 0039 改为 **Sina 主源 → Tencent 次选**（显式回退、腾讯无 amount 时 `amount=NULL` 披露），东财末选未启用；腾讯全量/窗口与 20:30 可得性仍为待验证项，不写成已验证结论。
- **只交付代码与手册**：本票（#368 / T7）不执行任何生产写入。生产执行须另经用户批准排期（#351）与独立预检记录，见 §9。

## 2. 执行命令

公共约定：`--end YYYYMMDD` 必填且不得晚于今天；`--end` 为交易日当日时必须在收盘后（15:00 起）才允许。`--frequency` choices 为 `d`/`w`/`60`，缺省新运行为 `d`（既有日线行为不变）、`--resume` 从 manifest 读取。退出码：0 = 成功（批量为 `ok` 或 `partial`）；1 = 业务/部分失败或生产未授权；2 = 参数错误。

### 2.1 60 分钟线：全市场回填（`qfq-backfill --frequency 60`）

```bash
export PG_DSN=postgresql://localhost/qstock_test        # 隔离测试库示例

# 隔离测试库小样本（真实上游，短窗）
PG_DSN=postgresql://localhost/qstock_test \
  .venv/bin/qstock-scheduler qfq-backfill --frequency 60 \
  --codes 600519 --start 20260101 --end 20260331 \
  --report-dir files/qfq-minute60-smoke

# 生产形态（须先完成 §9 预检、备份与独立批准）
QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true \
PG_DSN=postgresql://localhost/qstock_prod \
  .venv/bin/qstock-scheduler qfq-backfill --frequency 60 \
  --all --start 20260101 --end 20261221 \
  --report-dir files/qfq-minute60-20260101-20261221 \
  --backup-dir files/qfq-minute60-backup \
  --max-runtime-seconds 7200
```

- 必须且只能二选一：`--all`（沪深 A 股 Universe）或 `--codes A,B`（**仅 `qstock_test*`**，与 `--limit N` 同限测试库）。
- `--frequency w` 不支持回填：返回结构化 `unsupported`（周线不建 raw 事实表、不做历史回填）；周线刷新见 §2.4/§2.5。
- 每票抓两份 `frequency=\"60\"` 完整响应：`adjustflag=\"3\"`（不复权 raw → `stock_minute60_raw`）与 `adjustflag=\"2\"`（上游前复权 qfq → `stock_minute60_qfq`，`value_origin='upstream_qfq'`，**#451 与日线同构**）；各自校验 fields（10 列 `date,time,code,open,high,low,close,volume,amount,adjustflag`）、期望 `adjustflag`（3 / 2）、窗口、`(trade_date, bar_time)` 唯一、分页完整性与**有 bar 交易日 4 根标准收盘时刻**（停牌日上游存在 0 行或返回 bar 双形态，0 行由日线 `tradestatus=0` 确认、不判缺行并单列披露；#372 实测）后，在**单事务**内替换 `stock_minute60_raw` 与 `stock_minute60_qfq` 两个窗口行、写 `qfq_backfill_commit(frequency='60')`（台账绑定 raw 业务哈希）并回读两表业务哈希/行数校验。
- 生产必须带 `--backup-dir` 与 `--max-runtime-seconds`；`--codes`/`--limit` 仅测试库。`--resume` 只能配 `--report-dir`。
- 工件：报告目录（缺省 `files/qfq-backfill_60_<start>_<end>`）含 `manifest.json`、`preflight.json`、`requests.jsonl`、`progress.jsonl`、`summary.json`、`failures.csv`、`stock_hashes.csv`、`stocks/<code>/{state,validation,validation_qfq,commit}.json` 与 `response.json.gz`（raw）+ `response_qfq.json.gz`（上游 qfq，`#451`）、`actions.jsonl`。`--backup-dir` 以 schema 2 逻辑备份写 `qfq_backup_<run_id>__60.json.gz`（`stock_minute60_raw` + `stock_minute60_qfq` 两表）+ `backup.json`（`frequency=60`）。

### 2.2 60 分钟线：单票刷新（`qfq-refresh --frequency 60`）

```bash
.venv/bin/qstock-scheduler qfq-refresh --frequency 60 \
  --code 600519 --reason "人工复核后重建分钟 qfq" --end 20261221 \
  --report-dir files/qfq-minute60-refresh-600519 \
  [--start 20260101] [--backup-dir files/backup] [--max-runtime-seconds 7200]

# 同一运行续跑
.venv/bin/qstock-scheduler qfq-refresh --resume --report-dir files/qfq-minute60-refresh-600519
```

- 复用回填骨架（manifest/preflight/租约与节流/暂存/`--resume` 矩阵），同一事务整窗替换 `stock_minute60_raw`（上游 `adjustflag=3`）与 `stock_minute60_qfq`（上游 `adjustflag=2`，`value_origin='upstream_qfq'`，锚=窗口内最后交易日）；**不触碰日线表**。
- 新建必须 `--code` + `--reason`；`--start` 缺省/`20120101` 会归一为 60 分钟窗口默认起点 `20260101`；生产起点白名单同 §2.1。
- `--backup-dir` 走 schema 2 备份（含 raw+qfq 两表）；备份失败在首次写入前停止。

### 2.3 60 分钟线：恢复基线后有界追赶（`qfq-catchup --frequency 60`）

```bash
.venv/bin/qstock-scheduler qfq-catchup --frequency 60 \
  --end 20261221 --report-dir files/qfq-catchup-minute60 \
  --backup files/backup/before.dump \
  --restore-baseline files/restore-250/restore-baseline.json \
  [--max-runtime-seconds 7200]

# 同报告目录续跑
.venv/bin/qstock-scheduler qfq-catchup --frequency 60 --resume \
  --end 20261221 --report-dir files/qfq-catchup-minute60 \
  --backup files/backup/before.dump \
  --restore-baseline files/restore-250/restore-baseline.json
```

- 起点 = 恢复基线 `baseline_date` 次日，终点 = `--end`；与 `d` 共用 `qfq-catchup` 必填参数（`--end`/`--report-dir`/`--backup`/`--restore-baseline`；`--max-runtime-seconds` 缺省 7200）。
- 逐票拉两份 60 分钟响应（raw `adjustflag=\"3\"` + qfq `adjustflag=\"2\"`）并校验，单事务完成 `replace_minute60_raw_rows` + `replace_minute60_qfq_rows`（`value_origin='upstream_qfq'`）+ `insert_qfq_commit(frequency='60')` + 台账；**不触碰日线 raw/qfq/事件表**。运行 manifest 落 `minute60-catchup-manifest.json`，summary 同时写 `summary.json` 与 `minute60-catchup-summary.json`。
- `--resume` 对已提交票 **0 上游请求**：先核 `qfq_backfill_commit(run_id, code, frequency='60')` 存在则跳过；#451 起 60 分钟 qfq 为上游口径、**无本地补派生**，缺失/异常需新建 `qfq-refresh --frequency 60` 重抓（resume 不自动重抓）。
- 生产必须 `QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true`；全局运行锁（同目标库只允许一个 qfq 运行）与每票 `qfq_stock:{code}` 咨询锁。恢复基线仍只证明日线（见 §8）；60 分钟 qfq 初始化不再依赖日线价格表（#451；仅停牌日 `tradestatus` 核验读 `stock_daily_qfq`）。

### 2.4 周线：单票刷新（干净票/混合票自动分流）

```bash
# 干净票 → 来源 A（本地 SQL 聚合，0 上游请求/0 租约）
.venv/bin/qstock-scheduler qfq-refresh --frequency w \
  --code 600519 --reason "日线重锚后重算周线" --end 20261221 \
  --report-dir files/qfq-weekly-600519 [--backup-dir files/backup]

# 混合隔离票（示例）→ 本地拦截 blocked（不发上游、不写入；旧行不动）
.venv/bin/qstock-scheduler qfq-refresh --frequency w \
  --code 301116 --reason "尝试刷新混合隔离票周线" --end 20261221 \
  --report-dir files/qfq-weekly-301116
```

- 新建必须 `--code` 与 `--reason`；`--start` 缺省 `20120101`（分类窗口固定取完整日线窗口 `20120101` 起，不用窄窗切片）。`--frequency w` 单票路径由 `run_weekly_refresh` 执行**全本地自算**，所有分支 0 上游请求：
  - 干净票（无 `adjustflag=3`、无 pending）→ `local_derived`：`derive_weekly_for_stock` 在单事务内替换 `trade_date ∈ [start, end]` 且已收完自然周的周线行（跨 `start` 边界周从该周周一读全量日线聚合；若 `end` 所在自然周仍有后续交易日则不写未收完本周），0 上游请求；
  - 混合隔离票（窗口含 `adjustflag=3`）→ `status="blocked"`、`error_kind="mixed_isolated_no_weekly"`（不派生、不删除/覆盖旧行、绝不请求上游周线，披露原因；退出码 1），日线洗纯后再本地重算；
  - 日线 pending 票 → `status=blocked`、`error_kind=pending_blocked`（不派生、不新增行，仅把既有 `local_derived` 周线行同步标 pending），退出码 1；窗口内无日线行 → `no_daily_rows`。
- `--backup-dir`（可选）：写库前以 schema 2 备份该票 `stock_weekly_qfq` 全部旧行到 `qfq_backup_w_<code>_<UTC时间戳>.json.gz` + `backup.json`（`frequency=w`）；备份失败零写入退出。
- `--resume`：单票刷新无分段续抓断点。CLI 只允许 `qfq-refresh --frequency w --resume --report-dir D`（显式 `--frequency w` 必带，否则走日线 resume；`--code`/`--end`/非默认 `--start` 与 `--resume` 同传在 CLI 入口即报参数错误、退出码 2），此时由 `D` 指定运行目录，读取 `D/summary.json` 核验 `frequency=w`、票号非空且与内部 `params.code` 一致后 0 请求返回原 summary；若 `summary.json` 非周线频率则返回 `error_kind=resume_conflict`（0 请求、零写入），`status!=ok` 返回错误提示「前次周线刷新未成功；单票刷新幂等无断点，请新建运行」。直接调 Python API `run_weekly_refresh` 时若额外传入 `code`/`start`（含 `'20120101'`）/`end`，同样须与 summary 对应字段一致，否则返回 `resume_conflict`。

### 2.5 周线：全市场批量构建（`qfq-refresh --frequency w --all-market`）

```bash
# 全市场纯本地自算（0 上游请求、0 baostock 租约；混合/pending 跳过并披露）
.venv/bin/qstock-scheduler qfq-refresh --frequency w --all-market \
  --reason "周线全市场重建" --start 20120101 --end 20261221 \
  --report-dir files/qfq-weekly-all [--throttle 0.5] [--max-runtime-seconds 7200]

# 反例：--include-upstream-weekly 已废弃 → 退出码 2、error_kind=upstream_weekly_disabled
# qstock-scheduler qfq-refresh --frequency w --all-market --include-upstream-weekly ...

- 固定约束：`--all-market` **仅支持 `--frequency w`**，与 `--code` 互斥；新建必须 `--reason`；`--include-upstream-weekly` 参数保留仅为兼容旧脚本拼参，**任何场景显式传入都在 CLI 入口直接拒绝**（`error_kind="upstream_weekly_disabled"`、退出码 2，0 上游、0 租约、零写入，不静默忽略）。
- **不支持 `--resume`**（周线批量幂等重算，重跑即新建运行，返回 `invalid_args`）。
- **拒绝 `--backup-dir`**：返回 `error_kind="backup_unsupported"`（避免物化约 260 万行 JSON 快照）；写前全库备份请用 `restore-backup`（`pg_dump` 全库，覆盖 36 张现役表含 `stock_weekly_qfq`），见 [恢复验收手册](restore-acceptance-cli.md)。
- 流程：`recompute_weekly_from_daily` 纯 SQL 本地重算（0 上游）；干净票写 `local_derived`，混合隔离票跳过并记入 `mixed_codes`（全本地自算不走上游），pending 票不写新行只同步既有行状态，窗口内无日线行记入 `no_daily_codes`；截止日所在自然周若未收完不写本周；无自愈/不发上游重抓（失败入 `failures`）。
- `--max-runtime-seconds` 强制在**每票之间**检查，到期完成当前票后停止并披露 `stopped`/`stop_reason`/`stopped_at`/`remaining_codes`（到期记 `partial`/`partial_error`）。
- 状态：纯本地重算全部通过（即使含混合/pending 按设计跳过并有披露）→ `ok`；本地派生有失败 → `partial`/`partial_error`（视是否有写入）；`include_upstream=True`（仅 Python API）或 CLI `--include-upstream-weekly` → `error`/`upstream_weekly_disabled`（CLI 退出码 2）。`--report-dir` 写 `weekly-batch-summary.json`（含 `local`、`mixed_codes`、`value_origins={"local_derived": n}`、`disclosure` 等，不再有上游结果子表）。
- 退出码：`ok`/`partial` 为 0；`invalid_args` 为 2；其余 1。

### 2.6 周线：有界本地追赶（`qfq-catchup --frequency w`）

```bash
.venv/bin/qstock-scheduler qfq-catchup --frequency w \
  --end 20261221 --report-dir files/qfq-catchup-weekly \
  --backup files/backup/before.dump \
  --restore-baseline files/restore-250/restore-baseline.json \
  [--max-runtime-seconds 7200]
```

- 边界：只做**本地重算**（`run_weekly_catchup` → `recompute_weekly_from_daily`），**不发任何上游请求**、混合隔离票不派生（不走上游）；起点取基线 `baseline_date` 次日（周线跨起点自然周按整周从头一重算，避免半周聚合），终点 `--end`。CLI 仍要求 `--restore-baseline`（共享门禁），周线只取 `baseline_date` 作起点，不证明/不校验 `stock_weekly_qfq` 覆盖。
- `--backup` 为命令族 parser 必填；周线本地重算**只记录路径，不读取/校验恢复备份内容**（写前备份由操作者按 §9 与 `restore-backup` 准备）。`--max-runtime-seconds` 缺省 7200，在每票之间检查，到期停止并披露 `remaining_codes`。
- `--resume`：同报告目录 `summary.json` 存在且 `status=ok`、`frequency=w`，且 `end`、`start`、`baseline_date`、`codes`（请求 codes 归一排序后与 summary 记录一致）全部相同时直接返回原 summary（0 请求）；任一不一致则按本次新参数重新本地重算（幂等）。若窗口为空/反向 → `invalid_window`。不写 `qfq_backfill_commit`（无断点台账）。

### 2.6b 日线增量后的周线本地同步（非核心段，#380）

- **公开函数**：`weekly_qfq.sync_weekly_after_daily_increment(conn, target_trade_date, *, history_changed_codes=None)`，纯本地 SQL、0 上游、0 租约。必须在**日线 qfq 追加与前向事件重锚完成之后**调用，以批次目标交易日（非运行当天）为 `target_trade_date`。
- **当前挂载点**：#356 已实施——日线 qfq 增量与事件重锚出现在 `close` 的 `stock_daily` 面与 `morning` 兜底链，两者都经 `tools_morning._stock_qfq_parts` 调用本函数，结果写在各自输出的 `stock_daily_qfq.weekly_local_derived`。它是**非核心子段**：异常时 `conn.rollback()` 后只把该子键记为 `status="error"`（`error_kind="weekly_local_sync_failed"`），不改 `parts` 四段、`stock_daily_qfq.status` 或退出码，也不影响后续指数/估值 part（`stock_daily` 当日守卫命中时直接跳过，不触发本子段）。
- **规则**：
  - 本轮 `run_daily_qfq_increment` 在 summary 新增 `history_changed_stock_codes`（日线历史重锚 `reanchored_rows>0`、候选恢复触发全窗刷新或新初始化的票）；对这部分票用当前 `stock_daily_qfq` 重算 `< 本周周一` 的全部已完成历史周线（混合/pending 按门禁跳过或同步 pending 状态），实现除权后历史周线同步。
  - 本周周线：仅当 `target_trade_date` 是其自然周最后一个交易日（之后到本周日无交易日：库内 `index_daily` 已知区间按真实交易日判，超出指数最大日期的前瞻日按公告休市表 `dates.is_trading_day` 判；兼容周一开/周二休/周三–周五开的周一不落、周五落，或周四最后交易日周四落）时，对当周有日线且 `max(trade_date)=target` 的干净票聚合本周；截至目标日有日线历史但未达目标日的票（含本周 0 行者）全部列入 `skipped_missing_target_day` 不写并披露。非本周末交易日返回 `current_week.status="skipped"`、`reason="week_in_progress"`，且仅对 `history_changed_codes` 内、`trade_date <= target` 的残留 `local_derived` 行做外科式清理（记 `deleted_stale_rows`；绝不删其他票或 `trade_date > target` 的有效周行——因此历史乱序回补用较早 `target` 跑增量也不会误删已生成的更晚完整周线）；交易日判定为 `index_daily` ∪ `stock_daily_qfq` ∪ `stock_daily_raw` 实际观测并优先判周末恒休（防止指数单独断档误判休市或周末误报未覆盖）。每次同步汇总写一条 `collection_log`（`detail` 前缀 `weekly_local_increment`，`status` 为 `ok`/`error`）；逐票写失败汇总为顶层 `partial_error` 并附 `failures`，morning 侧同步段发生异常回滚后也写一条 `status=error`、`error_kind=weekly_local_sync_failed` 台账。
  - 休市表边界：`dates._MARKET_CLOSURES` 覆盖 2023–2026（2027 起须按公告补齐）；前瞻日超出该覆盖年份且超出库内指数已知日期时返回 `reason="holiday_calendar_uncovered"` 跳过本周写入，绝不盲写。
  - 前置条件：目标库需已建 `stock_weekly_qfq` 表（schema 由 CLI `init`/`ensure_schema` 负责）；未建表时该非核心子段记 `error` 披露，不影响日线/morning。

### 2.7 覆盖核验可选子段

```bash
qstock-scheduler coverage --start 20260101 --end 20261221 --adj qfq \
  --sections stock_minute60,stock_weekly
```

- 默认七段（`COVERAGE_SECTIONS = stock_daily,index_daily,market_boards,lhb,zt_pool,strong_stocks,sw_board_valuation`）**不变**；`stock_minute60` / `stock_weekly` 为可选子段，必须显式 `--sections`（或 Python `verify_history_coverage(..., sections=[...])`）。
- 60 分钟判据：核验 `stock_minute60_qfq`，**有 bar 交易日** 4 根且 bar 时刻为 4 个标准收盘后缀（`10:30/11:30/14:00/15:00`）；停牌日经 `stock_daily_qfq.tradestatus=0` 确认时允许 0 行、不计 `missing_days` 并单列 `suspended_no_row_days`（停牌日有 bar 仍照常校验，部分/错误 bar 不豁免；#372 停牌双形态实测）；存在 `adjustment_status` pending 不判 complete；`note` 披露依赖日线 qfq 缺失被分钟派生门禁跳过的日期不在本表、无独立覆盖证明；窗口早于 `20260101` 返回 `applicable=false`（`status=ok`，不计 gap）。
- 周线判据：核验 `stock_weekly_qfq`，每自然周 1 行（ISO 周；只要求最后交易日落在窗口内的整周有 1 行）；周线行或底层 `stock_daily_qfq` 存在 pending 不判 complete；**混合隔离票因全本地自算不派生**，标记 `mixed_isolated=true`、`mixed_trade_date`、`applicable=false`、`coverage=not_applicable`、`missing_weeks=[]` 且 `status=ok`（不计入 `gaps`）；窗口早于 `20120101` 返回 `applicable=false`。
- 纯读、不触发抓取；无 MCP 工具、外部契约快照不收录该参数。

## 3. 参数与窗口约定（速查）

| 命令 | 关键参数 | 缺省 / 约束 |
| --- | --- | --- |
| `qfq-backfill --frequency 60` | `--all` \| `--codes`、`--start`、`--end`、`--report-dir`、`--throttle`、`--max-runtime-seconds`、`--limit`、`--resume`、`--backup-dir`、`--migrate-throttle` | 新运行 `start` 缺省 `20260101`；生产白名单仅 `20260101`；`--codes`/`--limit` 仅 `qstock_test*`；`--end` 必填且当日须过 15:00；生产必填 `--backup-dir` 与 `--max-runtime-seconds`；`--resume` 只能配 `--report-dir` 且不得带运行参数 |
| `qfq-refresh --frequency 60` | `--code`、`--reason`、`--start`、`--end`、`--report-dir`、`--backup-dir`、`--max-runtime-seconds`、`--resume` | 新建必须 `--code`+`--reason`；`--start` 缺省归一为 `20260101`；生产要求同回填 |
| `qfq-catchup --frequency 60` | `--end`、`--report-dir`、`--backup`、`--restore-baseline`、`--max-runtime-seconds`、`--resume` | `--max-runtime-seconds` 缺省 7200；起点=基线日次日；生产需生产开关 |
| `qfq-refresh --frequency w --code` | `--code`、`--reason`、`--start`、`--end`、`--report-dir`、`--backup-dir`、`--max-runtime-seconds`、`--resume` | 新建必须 `--code`+`--reason`；`--start` 缺省 `20120101`；`--resume` 须显式 `--frequency w` 且只配 `--report-dir`，只读周线 summary（非周线 `resume_conflict`） |
| `qfq-refresh --frequency w --all-market` | `--reason`、`--start`、`--end`、`--report-dir`、`--max-runtime-seconds`（`--include-upstream-weekly` 已废弃，传则退出码 2） | `--reason` 必填；`--start` 缺省 `20120101`；**不支持 `--resume`**；`--backup-dir` → `backup_unsupported` |
| `qfq-catchup --frequency w` | 同 60 追赶 + `--restore-baseline` | 仅本地重算、零上游；`--backup` 记录不校验；`--restore-baseline` CLI 必填 |
| `coverage --sections` | `stock_minute60`、`stock_weekly`（可选） | 缺省七段不变；纯读 |

`--throttle S` 显式固定协议间隔秒（缺省随机 50–888ms，`0` 关闭等待）；`--migrate-throttle` 只能配 `--resume`，把旧固定策略迁移为 #225 默认随机策略并写 manifest 历史。

## 4. manifest 与 `--resume` 恢复矩阵

`qfq-backfill` / `qfq-refresh`（`60` 与 `d`）共用 manifest 运行身份：

- manifest 含 `frequency`、`db_identity`、`start/end`、排序去重后的 `codes` 与 `codes_sha256`、`fields`、`business_key`、`adjustflag`、节流策略与历史、`max_runtime_seconds`、`production_enabled`、`backup_dir`、`reason` 等。
- `validate_manifest_for_resume` 精确校验：`frequency`（显式给出时须一致）、`command`、`db_identity`、`fields`（按频率字段集）、`hash_algorithm`、`codes_sha256`、`production_enabled` 状态一致；**旧 manifest 缺 `frequency` 字段按 `d` 兼容**（仅日线字段集匹配时通过）；`validate_qfq_payload`/暂存复验也核验 `validation.frequency` 与运行 `frequency` 一致。
- `--resume` 只能配 `--report-dir`；任何运行参数（`--all`/`--codes`/`--limit`/`--end`/非默认 `--start`/`--throttle`/`--backup-dir`）同传都报 `invalid_args`。
- 恢复矩阵（按票 `state.json`）：

| 状态 | 处理 | 上游请求 |
| --- | --- | --- |
| `committed` | 回读当前业务哈希与 `target_hash` 比对一致后跳过；不一致即失败 | 0 |
| `committing` | `_recover_committing`：台账存在且 `target_hash` 与库内业务哈希一致 → 记已提交；台账缺失且业务哈希等于 `pre_hash` → 用暂存重新提交；否则 `checkpoint_conflict`，**禁止自动重抓** | 0 |
| `fetched_valid` | 用本地暂存响应复验（响应哈希/字段/频率）后直接提交 | 0 |
| `invalid` / `conflict` | resume 不自动重抓，记失败并需人工核对/新建运行 | 0 |
| `fetching` 或缺失 | 重新抓取该票（幂等暂存） | 1 次逐票请求（分页计页） |
| 60 catchup 已提交（`qfq_backfill_commit` 有行） | 跳过抓取；仅当 `stock_minute60_qfq` 缺失或存在 pending 时本地补派生 | 0（本地补派生） |

- 幂等：同 run/code/frequency 的 `insert_qfq_commit` 为 `ON CONFLICT DO NOTHING` 保留首行；重复提交业务哈希相同、不产生重复键、不叠加 pending。
- 可中断点：进程被 kill / 到达 `--max-runtime-seconds` / 日预算 45k 警告或 50k 停止 → 当前事务结束后退出（`stopped=runtime|budget`），次日同 manifest `--resume` 续跑剩余股票；`committed` 票不重抓。
- 生产 `--max-runtime-seconds` 强制（新运行缺失即 `invalid_args`）；`--resume` 必配 `--report-dir`；生产 resume 还要求 manifest 带 `backup_dir` 且目录存在 `backup.json`。
- 咨询锁：运行级 `try_lock_qfq_run`（同目标库仅一 qfq 运行，冲突 `qfq_locked`）与逐票 `pg_advisory_xact_lock(hashtext('qfq_stock:{code}'))`——**跨频率共用** `qfq_stock:{code}`（同票不同频率互相串行等待）。
- 台账维度：`qfq_backfill_commit` 主键 `(run_id, stock_code, frequency)`；`60` 的台账记录 `stock_minute60_raw` 目标的哈希/行数/首末日与文本窗口。**周线不写该台账、不提供 resume 断点**。

## 5. 前复权与数据口径摘要

### 5.1 60 分钟线（`stock_minute60_raw` / `stock_minute60_qfq`）

- 原始事实 `stock_minute60_raw`：`adjustflag=3`（不复权），业务键 `(stock_code, trade_date, bar_time)`；`bar_time` = 上游 17 位 `time` 原串（bar 收盘时刻 `10:30/11:30/14:00/15:00`，每日 4 根），`trade_date` 由前 8 位派生落列；volume 已是股、amount 元÷10000→万元。无来源列 `preclose/turnover_rate/change_percent/tradestatus/is_st` 列存在恒 NULL（能力降级，不臆造）。
- 停牌日：上游存在**双形态**——**0 行**（#372 `300245` `20260428`、`600187` `20260430`，日线 `tradestatus=0`；上游 60 分钟无行）或**返回 bar**（如 #346 P8 4 根全 0 行 OHLC=0、volume=0、amount=0、另见 0.5 价零量 bar）。返回的 bar 原样落库、不过滤、不臆造；0 行则无行、不补造。完整性判据=有 bar 交易日 4 根标准收盘时刻 + 响应/分页完整性 + 逐票提交台账；0 行停牌日经日线 `tradestatus=0` 确认后不计缺口并单列 `suspended_no_row_days`。注意这与日线 `query_daily_qfq` 的查询层「停牌占位行」不是同一概念（后者是查询层补行、本条说的是上游原始返回有无行）。
- `stock_minute60_qfq`（#451 与日线同构：上游 `adjustflag=2` 初始化 + 事件重锚）：
  - 初始化：上游 `frequency="60"`、`adjustflag="2"` 的完整单票响应整窗写入；`value_origin='upstream_qfq'`、`adjustflag=2`、`qfq_anchor_date` = 窗口内最后一个交易日、`adjustment_status=NULL`、`source` 继承请求来源（当前 `baostock`）；`preclose` 恒 NULL；`volume/amount` 原样。2026-12-26 只读探针（2 票 × 15 日）：15:00 bar close 与 `stock_daily_qfq.close` 精确一致，与「不复权 × 日线因子」同水平。
  - **逐行 adjustflag 2/3 混合（2026-12-27 #451 拍板）**：qfq 请求（`adjustflag="2"`）响应逐行允许上游返回 2 或 3 并原样落库（不改写为 2）；raw 请求（`adjustflag="3"`）仍严格要求 3。生产实测 688808（上市首日 4 根 bar 返回 3、其后 660 根返回 2，与日线 qfq 该票 20260424 行 `adjustflag=3` 一致），单票经 `qfq-refresh --frequency 60 --code 688808` 补抓。
  - 前向事件：共用 `stock_qfq_event`（`ON CONFLICT (stock_code, ex_date) DO NOTHING` 保留日线既有因子行，不修改日线）；`f_T = fore_prev / fore_cur`，只缩放 `trade_date < T` 的 bar，`value_origin='local_reanchor'`。**水位只看 `stock_minute60_qfq.qfq_anchor_date`**，绝不以共享事件行存在为判据。
  - 依赖边界：只依赖 `stock_minute60_raw` 与 `stock_qfq_event`，**不读写日线价格表**；日线 pending/混合隔离不再阻断分钟 qfq（#451 解除 58 只混合票与 `688121` 的连带阻断）。
  - 事件重锚失败：在分钟线表整票标 `adjustment_status='reanchor_pending'` 并停止该票后续事件处理（重试全部成功后清除）；不写日线。
  - 诚实边界：初始化值为抓取时点上游前复权（与日线同一前复权语义；新事件由本地重锚跟随）；事件抽样对账对 60 仍返回 `not_applicable`（60 固定抽样日 `20150105` 不在窗口、无独立第二来源基准）。

### 5.2 周线（`stock_weekly_qfq`，不建 raw 表）

- 全本地自算单一来源（#380），新写行 `value_origin` 恒 `local_derived`（DDL CHECK 保留 `upstream_weekly` 仅为 schema/锚点兼容）：
  - **本地聚合 `local_derived`**：干净票（分类窗口完整 `20120101` 起无 `adjustflag=3`、无 pending）由 `stock_daily_qfq` 本地 SQL 聚合（ISO 自然周，周一起）：`trade_date` = 该周最后一个有日线行的交易日；`open`=首日 open、`high`=max、`low`=min、`close`=末日 close；`volume/amount` 求和；`turnover_rate`：整周 `sum(volume)=0`（整周停牌）记 0，否则 `sum(turnover_rate)`（`sum` 跳过 NULL：部分停牌日 `turn=NULL` 不阻断其余交易日求和，整周换手率全 NULL 时结果自然为 NULL）；`change_percent=(末日 close − 首日 preclose)/首日 preclose × 100`（首日 preclose 空/0 → NULL）；`source='local_derived'`、`qfq_anchor_date=max(日线 qfq_anchor_date)`、`adjustment_status` 新派生 NULL、`preclose/tradestatus/is_st` 恒 NULL。**本地计算口径**（换手率求和与区间涨跌幅）不声称与上游周线恒等：#372 125 个随机周（5 票 ×25）在容差内一致（0 越界单元、125 个 `trade_date` 精确一致），但上游自身实测存在跨年假期周缺行与 OHLC/量区间不一致异常（`000686` 缺 `20141229` 周、`20150109` 行混合跨 8 日 OHLC 与 5 日量/换手；每票本地 764 周 vs 上游 763 周）→ 本地聚合保持日线自洽口径、不追改上游异常，个别上游异常周差异如实披露（`research/2026-12-22-baostock-minute-weekly-verify-354.md`）。
  - **混合隔离票**：本地日线含 `adjustflag=3` 不派生、绝不走上游，覆盖核验标 `not_applicable`（#380）；原上游来源 B 写链已取消。
- pending 传播：日线 `adjustment_status` 非空（pending）的票不派生、不新增行，只把既有 `local_derived` 周线行同步标 pending（代表状态 `reanchor_pending` 优先于 `factor_unverified`）；混合隔离不属于 pending，不自动补偿。
- **上游周线研究性对拍待验证（不用于产品写链；产品本地 `trade_date` 恒为周内最后有日线行交易日）**：上游半周/假期周的周线 `date` 规则（#346 非假期周样本为周五=最后交易日；#372 只确认上游在跨年假期周可缺行，一般规则未定）；周五 20:00 前取当周周线是否被拒（未盘前取证）；停牌日上游 0 行 / 返回 bar 双形态的触发条件与分布比例、10:30 分钟 `open` 偶发 0.01–0.02 元差原因（#372 报告）；上游长期可用性与限流表现、全市场性能（单轮样本不外推）。周线停牌「有行且 turn=0」来自官方文档、未实测，本表不补造。
- 诚实边界：周线事件抽样对账返回 `not_applicable`；本地派生与上游口径差异逐条披露。

### 5.3 2026-12-22 真实抽样验证摘要

一手记录：[2026-12-22 baostock 分钟/周线抽样验证报告](research/2026-12-22-baostock-minute-weekly-verify-354.md)（工件 `research/2026-12-22-minute-weekly-verify-354-artifact.json`、`research/2026-12-22-weekly-000686-2014-2015-upstream-354.json`；单轮样本不外推长期稳定性/限流）。

- **周线（来源 A vs 上游周线，5 票 ×25 随机周 = 125 周，窗口 `20120101–20261204`）**：125 周两侧全部存在、125 个 `trade_date` 精确一致、容差内 0 越界单元（OHLC 最大差 0，volume 0，amount ≤0.0182 万元，`turnover_rate` ≤0.001 个百分点，`change_percent` ≤0.0001 个百分点）。全序列每票本地 764 周 vs 上游 763 周：`000686` 实查上游缺 `20141229` 周（本地 `trade_date='20141231'`），且 `20150109` 行 OHLC 跨 8 个交易日（`open=20141229 open`、`high=20141231 high`、`low=20141230 low`）而 volume/amount/turnover 只覆盖 `20150105–09`、`pctChg` 以 `20141231` 收盘为基 → 本地聚合保持日线自洽口径、不追改上游异常，差异边界如实披露（其余 4 票只确认 764/763 计数差、未逐周定位，不作断言）。
- **60 分钟（5 票，窗口 `20260101–20261221` = 234 交易日，首日 `20260105`）**：上游 `frequency="60"`、`adjustflag="3"` 每票 1 页；3 票 936 行（234×4），`300245`/`600187` 932 行（233×4）——两者各缺 1 日且该日 `stock_daily_qfq.tradestatus=0`（停牌日上游返回 0 行，`20260428` / `20260430`）。全部 1,168 个有 bar 股票-日恰为 4 个标准收盘时刻（0 缺后缀 / 0 意外 / 0 重复 / 0 非法 `bar_time`）。
- **开收盘对拍（25 点/票 ×5 票 ×4 对比 = 500 值）**：10:30 首根 `open` 与 15:00 末根 `close` 对日线 raw / `stock_daily_qfq` 全部精确差 0.0（raw 容差 1e-4、qfq 容差 0.01）。全窗补充：15:00 `close` 对日线 raw close 全部 0 差；10:30 `open` 仅 `300245` 2 天有 0.01–0.02 元差（`20260826` 5.63 vs 5.61、`20261210` 4.78 vs 4.77），原因未定性/待验证（raw 对 raw，非复权尺度）。
- **停牌双形态**：#372 两票停牌日上游 60 分钟 0 行 vs #346 P8 `sh.603359` 停牌日返回 4 根全 0 bar（且 `2026-12-17 15:00` 有 0.5 价零量 bar）→ 推翻「停牌日恒返回 4 根全 0、每交易日含停牌恒 4 根可作硬完备判据」的普遍化结论；#346 原始观测不作废。判据改为**有 bar 交易日 4 个标准收盘时刻**，经日线 `tradestatus=0` 确认的 0 行停牌日不计缺口并单列 `suspended_no_row_days`。
- **日线依赖门禁**：`qstock_test_qfq.stock_daily_qfq` 止于 `20261204`；`20261207–20261221` 11 个交易日被分钟派生门禁跳过并计入 `skipped_reason_counts.daily_qfq_missing`（派生 892 行=223×4 或 888 行=222×4；锚 `20261201` 继承），这些日不在分钟 qfq 表、覆盖上无独立证明（`note` 披露）。

## 6. 租约、额度与排期纪律（ADR 0019）

- **租约**：CLI 数据命令首次实际进入 baostock 时自动 acquire 实例租约并整个命令复用、finally release（`qfq-backfill --frequency 60`、`qfq-refresh --frequency 60`、`qfq-catchup --frequency 60`；**周线全部入口均全本地 SQL，0 租约、0 上游请求**，日线增量后的周线同步亦纯本地不抢租约）。不加手工三段式锁、不并发会话。MCP 侧仍必须显式 acquire/release，本频率无 MCP 工具（见 [baostock 租约](baostock-lease.md)）。
- **串行与节流**：逐票串行；正常 login/query/page/logout 统一随机 50–888ms（`--throttle` 显式固定间隔）；异常重试独立固定 1.5 秒；无并发上限参数可调（保持串行）。
- **致命错误停轮**：`BaostockLocked`/`BaostockBlacklisted`/`BaostockLoginLimit` 立即致命停轮；`BaostockBudgetExhausted`（45k 警告/50k 停止）停轮；其余 `BaostockError`/`FetchError` 单票失败隔离。
- **连续连接失败熔断**：连续 3 个逻辑查询以连接类错误失败即停止本轮（`upstream_unreachable`）；收到上游响应重置计数，业务校验失败不计；人工 resume 后重新计数，不自动后台重试。
- **日预算**：本地自然日 45,000 警告 / 50,000 停止（login/logout/query/page 计数）；大回填不得与 `morning`/`close`/`daily`/因子批并发。
- **排期两个独立执行项**：周线全市场首次构建先（分钟级、**0 上游动作 0 租约**，需先备好日线 qfq 与 `stock_weekly_qfq` 建表），60 分钟线后（#451 起每票 raw + 上游 qfq 共 **约 10,452 个动作**、单票各 1 页 ≈ 21% 日额度，仅预检估算，不代表全市场 TPS/工期已有验证；2026-12-26 单轮实测 raw 全市场 5,226 票约 1h52m）。60 分钟大回填不得与 `morning`/`close`/`daily`/因子批并发；60 分钟本身不接 morning/close 自动批；周线非核心本地同步挂在日线 qfq 增量之后，纯 SQL 不占租约。

## 7. 备份、恢复与生产重置

- **逻辑备份（schema 2）**：
  - `qfq-backfill --frequency 60 --backup-dir D` → `D/qfq_backup_<run_id>__60.json.gz` + `D/backup.json`（`frequency=60`），覆盖 `stock_minute60_raw` 与 `stock_minute60_qfq` 两表按票整体行；恢复用 `qstock-scheduler qfq-restore --backup PATH [--dry-run]`，`restore_qfq` 按 `schema_version` 自动分派（schema 1 = 既有日线口径不变；schema 2 按 `frequency` 恢复，失败整体回滚、核验行数与逐票哈希）。
  - `qfq-refresh --frequency w --code --backup-dir D` → `D/qfq_backup_w_<code>_<UTC时间戳>.json.gz` + `backup.json`（只含该票 `stock_weekly_qfq` 行）。
  - 全市场周线批量 `--all-market` **拒绝 `--backup-dir`（`backup_unsupported`）**；写前备份用 `restore-backup`（`pg_dump` 全库，覆盖 36 张现役表含 `stock_weekly_qfq`）+ `restore-verify` 隔离恢复保真检查（见 [恢复验收手册](restore-acceptance-cli.md)）。
- **人工生产重置 SQL（`scripts/qfq_production_reset.sql`）**：需停服、确认令牌与 `qstock.expected_database`；`TRUNCATE stock_daily_raw, stock_daily_qfq, stock_minute60_qfq, stock_weekly_qfq, qfq_backfill_commit` 并零行核验；**保留 `stock_minute60_raw`**（不复权上游原始事实、不依赖日线 qfq/锚，避免 5,228 个动作重抓）；保留 `stock_qfq_event`/`collection_log` 审计。**旧 manifest/resume 一律禁止**：台账已清空，保留的 `stock_minute60_raw` 可能让旧 60 运行按 hash 跳过而不重建被清空的 `stock_minute60_qfq`；分钟 qfq 须另行显式重建（如 `qfq-refresh --frequency 60` 新建运行），周线重建走 `qfq-refresh --frequency w --all-market`。详见 [人工生产重置手册](qfq-production-reset.md)（多频率表归属说明以本手册与数据库字典 §3.3 为准）。
- **恢复后追赶**：`qfq-restore-baseline` 仍只覆盖日线三表（schema 2 不变），CLI 输出增 `frequency_scope="d"` 与 `frequency_not_supported`（60/w 理由）；`qfq-catchup --frequency 60|w` 可用同一基线，但基线对齐**不证明**分钟/周线覆盖。

## 8. 五类工件归属摘要

| 工件 | 60 分钟线 | 周线 | 要点 |
| --- | --- | --- | --- |
| 覆盖核验 `tools_coverage.py` | 扩（可选子段 `stock_minute60`） | 扩（可选子段 `stock_weekly`） | 默认七段不变；显式 `coverage --sections`；判据分别=有 bar 交易日 4 根标准收盘时刻（确认停牌日 0 行不计缺口、单列 `suspended_no_row_days`，有 bar 仍校验）/每自然周 1 行；窗口早于下界 `applicable=false`；pending/混合披露 |
| 事件抽样对账 `qfq_reconcile.py` | `not_applicable` | `not_applicable` | `frequency=\"d\"` 默认不变；60/w 零 DB 零上游，写 `status=\"not_applicable\"` 同形工件 `qfq-reconcile_<event_date>/<code>.f60.json` / `.fw.json`（含 `reason`）；理由=60 固定抽样日 `20150105` 不在窗口（窗口 `20260101` 起）且无独立第二来源基准（#451 起初始化来自上游但仍无第二来源对账基准），周线全本地自算由日线聚合派生、无独立第二来源；非法 frequency → `invalid_args` |
| 恢复基线 / 备份 / 重置 | 部分扩 + `not_supported` | 部分扩 + `not_supported` | 基线只覆盖日线（`frequency_scope="d"`、`frequency_not_supported`）；`RESTORE_TABLE_KEYS` 35 表含三新表随 `restore-backup` 全库往返；逻辑备份 schema 2（见 §7）；重置 SQL 见 §7 |
| 冻结直接交付 `direct_delivery.py` | `not_included` | `not_included` | 冻结族仍 `{qfq, sw, zt_pool, reference}`，不为新频率扩 `direct-export`/`direct-restore`；`NOT_INCLUDED_FREQUENCIES` 与 `frequency_delivery_scope()` 披露理由；本期交付形态 = 固定 CLI + 全库 `restore-backup` |
| 生产周线批量入口 | 复用 `qfq-backfill --frequency 60` | `qfq-refresh --frequency w --all-market` | 见 §2.5；`--max-runtime-seconds` 强制；不新增顶层子命令 |

## 9. 生产执行操作手册（AGENTS 大变更/批量回补纪律）

> 当前只交付代码与手册；**生产尚未执行**。执行须另经用户批准排期（#351）并完成下列写前预检记录；任何一项不符即停止，不得把「预检通过」写成「已执行」。

### 9.1 写前固定预检清单

| 项 | 记录内容 |
| --- | --- |
| 目标库 | `current_database()`、`db_identity`；确认是 `qstock_prod` 且已停写所有并发写入方（`morning`/`close`/`daily`/`qfq-catchup`/其他回填因子批）；确认无其他 qfq 运行（全局锁） |
| 生产开关 | 显式 `QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true`（未设 → `production_disabled` 零写入退出） |
| 当前水位与行数 | 60 分钟：`SELECT count(*), min(trade_date), max(trade_date) FROM stock_minute60_raw`（及 `stock_minute60_qfq`）；周线：`stock_weekly_qfq` 与 `stock_daily_qfq` 当前最大日期/行数、混合隔离票数、pending 票数（60 分钟 qfq 不依赖日线水位，#451） |
| 预计断点命中与上游请求数 | 用 `--report-dir` 的 `preflight.json`（`qfq_max_date`、`checkpoints`、`request_estimate.logical_queries`/`pages_estimate`）或新建运行的 resume 矩阵估算；60 分钟全市场约 **10,452 逻辑查询**（每票 raw + qfq 各 1 次、单票各 1 页，外推仅估算，不外推 TPS）；周线全部本地自算 0 上游（混合隔离票不请求上游） |
| 写入表 | 60 分钟：`stock_minute60_raw`、`stock_minute60_qfq`、`qfq_backfill_commit`、`collection_log`（与 `preflight.json` 的 `write_tables` 四表清单一致；预检 `qfq_max_date` 读 `stock_minute60_raw` 最大日期作为回填水位）；周线批量：`stock_weekly_qfq`、`collection_log`（不写提交台账） |
| 耗时上限 | 生产必填 `--max-runtime-seconds`（60 回填/刷新强制；catchup 缺省 7200；周线批量虽无缺省但执行应显式给上限），并记录到期点与 `--resume` 计划 |
| 备份与恢复验证 | 写前用 `restore-backup --report-dir <dir>` 做全库 `pg_dump` 快照（覆盖 36 表含三新表），并在空隔离库 `restore-verify` 通过（三级检查 `status=ok`）——不得以「命令退出 0」代替恢复保真；60 回填/刷新另按 `--backup-dir` 生成 schema 2 逻辑备份（raw+qfq），并可用 `qfq-restore --dry-run` 校验；周线单票 `--backup-dir` 生成单票 schema 2 备份 |
| 回滚方式 | 全库备份 + `pg_restore`/`restore-verify` 方案；单票/单频率逻辑备份用 `qstock-scheduler qfq-restore --backup <file>`；人工生产重置仅在停服、备份与确认后由操作者执行 `scripts/qfq_production_reset.sql`（清 5 表、保留 `stock_minute60_raw`、禁止旧 resume） |

### 9.2 分批与可中断步骤（建议顺序）

1. **周线先行（分钟级）**：
   - 先全库备份 + 空库恢复验证（`restore-backup` / `restore-verify`）。
   - `qfq-refresh --frequency w --all-market --reason "..." --start 20120101 --end <D> --report-dir <dir>`（干净票本地，0 上游 0 租约）；检查 `weekly-batch-summary.json` 的 `classified`/`mixed_codes`/`pending_codes`/`failures`。
   - 混合隔离票不生成周线（不执行 `--include-upstream-weekly`，该开关会报 `upstream_weekly_disabled` 退出码 2）；如需覆盖须先按 ADR 0021 在日线侧洗纯混合行，再重跑本周线本地命令。日常运行 `morning`（及 #356 落地后的 `close`）在日线 qfq 增量与事件重锚后自动做本地周线增量同步。
   - 覆盖核验：`coverage --sections stock_weekly --start 20120101 --end <D>`。
2. **60 分钟线（后做，最大头）**：
   - 对应窗口 `--end` 须在收盘后（15:00 后）；生产 `--start 20260101`（唯一白名单）。#451 起 60 分钟 qfq 初始化来自上游 `adjustflag=2`、不再依赖日线价格表（仅停牌日 `tradestatus` 核验读 `stock_daily_qfq`）。
   - 新建 `qfq-backfill --frequency 60 --all --start 20260101 --end <D> --report-dir <新目录> --backup-dir <目录> --max-runtime-seconds <N>`；记住 run_id 与目录。中断/到时限/预算耗尽 → 次日同目录 `qfq-backfill --resume --report-dir <新目录>`（只能带 report-dir）。已提交票 0 请求跳过，`fetched_valid` 直接提交，`committing` 哈希恢复，状态不明报 `checkpoint_conflict`（人工核对，禁止自动重抓）。
   - 覆盖核验：`coverage --sections stock_minute60 --start 20260101 --end <D>`（有 bar 交易日 4 根 + 标准 bar 时刻；停牌日经 `tradestatus=0` 确认的 0 行不计缺口并单列 `suspended_no_row_days`，有 bar 照常校验；pending 不判 complete）。
3. **验收与记录**：汇总前后行数/最大日期/哈希、`summary.json`、`weekly-batch-summary.json`、`failures.csv`、覆盖核验输出、备份与恢复验证报告、上游请求数与租约状态（释放确认）；写入执行记录。不得在未验收前开始下一步。
4. **回滚**：保持停服；按 9.1 的回滚方式恢复（单票 `qfq-restore`；全库按恢复验收手册；若执行人工重置须遵守 [生产重置手册](qfq-production-reset.md) 的确认与停服边界）。

## 10. 自动化验证与相关文档

```bash
.venv/bin/pytest -q tests/infra
.venv/bin/pytest -q tests/cli/test_qfq_frequency_backfill.py tests/cli/test_minute60_qfq.py \
  tests/cli/test_weekly_local_derive.py tests/cli/test_frequency_ownership_367.py \
  tests/cli/test_minute_weekly_ddl.py tests/cli/test_qfq_backup.py
.venv/bin/pytest -q tests/adapters/test_baostock_adapter.py
.venv/bin/pytest -q tests/integration/test_external_contract.py
```

- 决策：[ADR 0030 多频率 K 线的前复权口径分治](adr/0030-minute-weekly-frequency-adjustment-split.md)
- 表语义与字段口径：[数据库字典](database-dictionary.md) §4.1（三张新表）与 §3.3（多频率工件归属矩阵）
- 通用 qfq CLI：[qfq 初始化、续跑与人工刷新](qfq-cli-design.md)、[恢复基线后的有界追赶](qfq-catchup-cli.md)、[恢复验收手册](restore-acceptance-cli.md)、[人工生产重置](qfq-production-reset.md)、[baostock 租约](baostock-lease.md)
- 术语：[CONTEXT.md](../CONTEXT.md)（`bar_time`、`每交易日 4 根`、`60 分钟停牌双形态`、`local_derived`、`提交台账`）
