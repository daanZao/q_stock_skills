# zt-pool-repair CLI 操作手册：旧源 `zt_pool` 历史错误行修复

- 决策依据：[ADR 0035 §6](adr/0035-review-local-consumption-basis.md)（连板/晋级率读 `zt_pool` 原值、旧源错误历史行必须修复；`20261218` 的 `002045` 官方值探针结论见 [probe 记录](research/2026-12-25-zt-pool-repair-probe-435.md)）。
- Spec：[#431 §4.4](specs/2026-12-24-review-data-enhancement.md)；实施任务：#435（T4）。
- 固定 CLI：`qstock-scheduler zt-pool-repair --start <yyyymmdd> --end <yyyymmdd> --backup-dir <dir> [--dry-run] [--restore]`。

## 适用场景

> **Tip — 从 `qstock_prod` 备份还原的数据库必查**：换源不等于旧源行已清。换源窗口内 `20261215`/`20261216`/`20261218` 等日曾因每日一次守卫跳过 fuyao 重采而残留旧 `ths` 行，`consecutive_boards` 可能虚增。所有从 prod 还原/恢复出的数据库，都先用本手册第 1 步 `--dry-run`（零上游请求、零写库）检查受影响日期，确认非纯 fuyao/混源日后再正式修复。

- `zt_pool` 历史行由旧 `ths` dataapi 源落库或新旧源混存，导致 `consecutive_boards` 虚增（例如 `002045`）且 `is_st`/`continue_day_text` 等官方列缺失；需要以 fuyao 官方同花顺 REST 重取并以官方行替换。
- 修复范围 = `zt_pool` 表内、`collection_log`（`section='zt_pool'`）显示**非 fuyao / 混源**的日期，限定在 `--start ~ --end` 闭区间内：
  - 有效来源行（status `ok`/`empty`、排除每日一次守卫的 `skip:` 行与还原动作行）的来源集合若恰为 `fuyao` → 视为干净、跳过；
  - 来源含非 `fuyao`（含 `ths` 或空来源）或存在多个来源 → 受影响；
  - 无有效来源台账 → 按 `no_fuyao_ledger` 受影响；
  - 已有 `repair` 成功台账（`source='fuyao'`，status `ok`/`empty`，detail 以 `repair` 前缀）→ 已修复、跳过；后续 `repair_restore` 会重新打开该日修复范围。
- 现有 `zt_pool` 表 245 个交易日（20251219–20261223）全在 fuyao 官方「今日 −1 年」滚动窗口内；窗口外日期上游无源，失败按日如实写 error 台账，不重试旧源。
- 写入只涉及目标日 `zt_pool` 三池行（整日整池原子替换，补齐官方 22 列）与 `collection_log`；不改业务键语义、不写 `strong_stocks` 等其他表、**不重写已落库历史 `conclusions`**。
- **不自算改写**：重取后仍与日线事实（`stock_daily_raw` 同交易日同票未复权 `close` / `change_percent`）不符的行只在输出 `mismatches` 与台账 `mismatches=` 计数中披露，不用日线或自算连板改写官方行。
- 不适用于：日常涨停池采集（仍走 `close` / `limitpool`，见 `docs/limitpool-cli.md`）、盘中刷新、历史 `conclusions` 重写、生产授权未就绪时的生产执行。

## 执行命令

```bash
export PG_DSN=postgresql://localhost/qstock_prod   # 业务库连接串；测试用 qstock_test*
export HITHINK_FINANCE_API_KEY=...                 # 或放仓库根 .env（环境变量优先）

# 1) 只读干跑：报告受影响日/行数、范围原因与来源，零上游请求、零写库
qstock-scheduler zt-pool-repair --start 20251219 --end 20261223 \
  --backup-dir /path/to/backup --dry-run

# 2) 正式修复：逐交易日串行以 fuyao 官方重取三池、写前逐日逻辑备份、逐日事务整日整池替换
qstock-scheduler zt-pool-repair --start 20251219 --end 20261223 \
  --backup-dir /path/to/backup

# 3) 断点续跑：中断/失败后直接重跑同一条命令；已完成 repair 的日期零上游请求跳过
qstock-scheduler zt-pool-repair --start 20251219 --end 20261223 \
  --backup-dir /path/to/backup
```

- `--start`/`--end`/`--backup-dir` 必填；`--dry-run` 只读干跑；`--restore` 走还原模式（见下）。
- **请求节奏与预算**：`--dry-run` 零请求；正式修复每个受影响日 **3 个串行请求**（`zt` 涨停 / `dt` 跌停 / `zb` 炸板，复用同一 fuyao 适配器实例与既有 0.5 秒最小间隔未验证缺省），全程无并发；已修复/干净日零请求。单日三池任一池失败则该日**不写任何池**（逐日事务整日原子），记 `error` 台账可重跑；连续 3 个交易日连接级失败（`upstream_unreachable`）熔断停轮（输出 `aborted.reason=consecutive_connection_failures`），缺 Key/上游 `2003`/`daily_limited` 等致命错误立即停轮（`aborted.reason=fatal_error`），不继续消耗后续日期。已落库日期不会重复写入（幂等）。
- **输出**（单个 JSON，`job="zt-pool-repair"`）：`mode`（`dry-run`/`repair`）、`status`、`start`/`end`/`backup_dir`、`table_days`、`clean_days`、`skipped_repaired_days`、`affected_days`、`affected_rows`、`repaired_days`、`failed_days`、`days`。
  - `days` 逐日：`trade_date`、`status`（`ok`/`error`）、`reason`（`non_fuyao_source`/`mixed_source`/`no_fuyao_ledger`）、`before_rows`、`rows`、`written_rows`、`pools`（各池 before/fetched/written）、`backup`（path/rows/hash/reused）、`mismatches`（逐行披露 `diffs.latest_price`/`diffs.change_percent` 的 `zt_pool` vs `daily_raw` 值）、`daily_raw_missing`、`compared_rows`；失败日带 `error`/`error_kind`/`failed_pools`/`attempted_sources`；熔断/致命中止带顶层 `aborted`。
  - 退出码：0 = 全部处理完成（含 0 受影响日/已修复跳过）；1 = 任一日失败或被熔断/致命错误中止（或参数/日期非法）；2 = argparse 参数错误。
- **台账**：每个修复动作落 `collection_log`（`section='zt_pool'`，append-only）：
  - 成功/空：`status='ok'/'empty'`、`source='fuyao'`、`rows=当日落库总行数`、`detail="repair; pools=zt:..,dt:..,zb:..; rows=..; backup=zt_pool_<date>.json.gz; mismatches=..; daily_raw_missing=.."`（复用备份时附 `backup_reused=true`；空日附 `empty=no_data_for_date`）。
  - 失败：`status='error'`、`source='fuyao'`、`error_kind` 按三态聚合（连接级全败为 `upstream_unreachable`，否则 `fetch_failed`）、`detail="repair; failed_pools=..."`；失败行不构成修复完成标记，重跑该日仍会被纳入。
- 人工检查示例（只读）：

```sql
SELECT trade_date, count(*) AS rows FROM zt_pool
 WHERE trade_date BETWEEN '20251219' AND '20261223' GROUP BY 1 ORDER BY 1;
SELECT trade_date, status, source, rows, error_kind, detail, finished_at
  FROM collection_log WHERE section='zt_pool'
   AND trade_date BETWEEN '20251219' AND '20261223'
 ORDER BY trade_date, id;
```

## 逻辑备份、还原与回滚

### 写前逐日逻辑备份

- 每个受影响日正式写入前，先在该日事务之外写出逻辑备份文件：
  `--backup-dir/zt_pool_<yyyymmdd>.json.gz`（schema_version=1、`kind="zt_pool_day_backup"`、`trade_date`、`columns=ZT_POOL_FIELDS` 22 列、`rows` 行值、`row_count`、`hash`（规范 JSON SHA-256）、`created_at`、`run_id`）。内容为替换前该日 `zt_pool` 全三池原始行。
- 同目录已存在该日备份时，**校验其日期/列/行数/哈希后复用，不覆盖**——断点续跑/失败重试都保留最初替换前原态，避免二次重试把备份滚成中间态。备份写失败则当日不写库并中止本轮（`aborted.reason=backup_error`）。
- 备份目录仅在首次真正写出备份时创建（`--dry-run` 不创建目录、不写文件）。

### 还原（`--restore`）

```bash
# 先干跑：仅校验区间内存在的逐日备份（列/行数/哈希），不写库
qstock-scheduler zt-pool-repair --start 20251219 --end 20261223 \
  --backup-dir /path/to/backup --restore --dry-run

# 逐日原子还原：DELETE 当日 zt_pool 行 + INSERT 备份行，写后核验行数/哈希
qstock-scheduler zt-pool-repair --start 20251219 --end 20261223 \
  --backup-dir /path/to/backup --restore
```

- 还原只读取备份文件与目标库，**零上游请求**；对区间内实际存在的 `zt_pool_<yyyymmdd>.json.gz` 逐日执行（仅影响该 `trade_date`）；缺失备份的日期不会被动到（若区间内没有任何备份则报 `error_kind=backup_not_found`、exit 1）。
- 每日在单事务内替换并回读核验 `row_count` 与 `hash`；失败日回滚该日并报告错误，其余日继续尝试，任一失败整体 `status=error`/exit 1。
- 还原成功写一条 `collection_log`（`section='zt_pool'`、`status='ok'`、`source=NULL`、`detail="repair_restore; rows=..; backup=zt_pool_<date>.json.gz"`）；`repair_restore` 不是 `repair` 完成标记，且会撤销此前该日的 `repair` 完成态——再次运行修复会把该日重新纳入范围。
- 备份工件是可重复的还原工件；在确认修复结果验收通过前不要删除 `--backup-dir` 内文件。

### 回滚

1. 停止后续修复运行，记录执行范围与 `--backup-dir`。
2. 运行 `--restore --dry-run` 确认备份完整可读；再运行 `--restore` 逐日还原；用 `SELECT count(*)` / `hash` 与 `--dry-run` 受影响日列表复核（还原后该日应重新显示为受影响/待修复）。
3. 历史 `conclusions` 未被本命令读写，无需回滚；`collection_log` 为 append-only 审计表，不删除/不改写行。
4. 若需整库级恢复（例如备份文件丢失或需恢复到更早基线），按 `docs/restore-acceptance-cli.md` 的 `restore-backup` / `restore-verify` 固定入口执行并保留恢复报告；不要在业务库徒手改库。

## 首次只读探针记录（票内首步）

- 2026-12-25 06:34:26 CST 执行 **1 次**只读 `GET /api/a-share/special-data/limit-up-pool`（`date_ms` 对应 20261218、`page=1&size=200`、串行单请求）；HTTP 200、`code=0`、`pagination.total=57`、实取 57 行。
- `002045` 国光电器返回 `continue_day_cnt=3`、`continue_day_text="3连板"`、`is_st=false`、`is_new=false`、`last_price=13.46`、`price_change_ratio_pct=9.9673`；符合 ADR 0035 §6 预期，未触发停止修复/回 Spec 分支。
- 完整证据（请求条件、`002045` 原始字段、响应工件路径与 SHA-256）见 `docs/research/2026-12-25-zt-pool-repair-probe-435.md` 与 `docs/research/2026-12-25-zt-pool-repair-probe-435.json`。本票未执行生产修复/未写生产库。

## 生产执行预检（另票执行，不在 #435 内运行）

实际生产修复须另立生产执行票/获得授权，并按 AGENTS.md「生产执行预检」逐项记录：目标库（必须 `qstock_prod`，`qstock_test*` 不冒充生产验收）、执行时间/提交哈希、窗口 `--start/--end` 与当前 `zt_pool` 最大日期/总行数、`--dry-run` 受影响日数与行数、预计上游请求数（受影响日 × 3，串行无并发）、写入表（`zt_pool` + `collection_log`）、备份目录位置/字节数与恢复演练、耗时上限/超时即停阈值、`HITHINK_FINANCE_API_KEY` 与 `/api/.../limit-up-pool` 探活、一年滚动窗口校验（窗口外日期拒绝或报错）、失败/熔断停跑条件、验收查询（逐日行数/业务键/关键字段/台账 `repair` 标记）及回滚方式（`--restore`）。任一预检不符即停止。
