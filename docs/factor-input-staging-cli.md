# 外部数据获取侧 Parquet Staging 与输入快照封板操作手册（D0，#462）

本文是 `python -m qstock_cli.factor_staging_cli`（Spec #459 D0）的操作手册：适用场景、预检、节流依据、断点恢复、回滚/还原，以及各子命令用法。

## 1. 适用场景、位置与硬边界

- **做什么**：在因子域之外的外部数据获取侧，把上游采集（Tushare / Baostock）和 PG 只读导出物落为 Parquet 分片 + 内容哈希清单 + 断点收据，再组合已核验分片原子封板为 `factor_input_snapshot_manifest/v1` 不可变输入快照（契约见 `docs/factor-input-snapshot-contract.md`）。供后续 D1-a（#473）、D1-b（#474）、D1-r（#475）执行真实数据采集时使用。
- **入口边界**：只通过 `python -m qstock_cli.factor_staging_cli` 调用。代码位于 `src/qstock_cli/factor_staging/`，**不挂 `qstock-scheduler` 子命令、不新增 console script**（`pyproject.toml` 仍为 `qstock-mcp` / `qstock-scheduler` / `qstock-factor` 三个脚本）。
- **域边界**：因子域运行时（`qstock_factor`）绝不调用本工具，也不连业务库。本工具代码不 import `qstock_factor` 或 `qstock_mcp`；`pyarrow` / `polars` 均惰性导入（仅 `factor` extra 提供）。
- **非目标**：
  - 不写任何 PG 业务表、不改 DDL（导出连接强制只读）。
  - 不改生产 `stock_list` / `map_stock_basic_rows`；退市股（`status='0'`）只进入外部 staging，**绝不推送进生产 `qfq-backfill`**。
  - 绝不读取脏表 `q.stock_daily`（固定 `public.stock_daily_raw`）。
  - 不在本票（#462）执行真实大规模抓取；真实采集由 D1 票显式批准预算后执行。

## 2. stdout / 退出码 / 脱敏约定

- stdout **只输出一个 JSON**（`ensure_ascii=False, sort_keys=True`），成功 `{"ok": true, ...}`，失败 `{"ok": false, "error": {"code": ..., "message": ...}}`。
- 退出码：`0` 成功；`1` 运行/数据/锁/内容校验/快照完整性失败（`BaostockLocked` 输出 `code="baostock_locked"`；内容校验拒绝自动恢复输出 `code="content_validation_failed"`；快照核验失败输出 `code="input_snapshot_integrity_error"`）；`2` 参数错误（`invalid_arguments`）。
- `TUSHARE_TOKEN` 只从环境变量（或函数注入参数）读取，所有输出 JSON 与异常 message 都经 `mask_secret` 脱敏（同时遮蔽 token 与 DSN 口令），绝不写入日志或收据。

## 3. 执行前预检（Preflight）

| 子命令 | 必查项 | 不满足时的行为 |
| --- | --- | --- |
| `export-pg-snapshot` | `--dsn`（或 `PG_DSN`）指向获批只读库；`statement_timeout` >0；外部 retired `stock_daily_raw` 若指定 `--raw-source-dsn`，必须同时显式 `--approve-raw-source` | 未批准外部 DSN 在建立任何外部连接前抛错（exit 2）；库连接强制 `default_transaction_read_only=on` + `REPEATABLE READ` + 只读会话，INSERT/DDL 被数据库拒绝 |
| `fetch-tushare-staging` | 环境变量 `TUSHARE_TOKEN` 已设置；`--min-interval-s >= 0.4`（默认 `0.5`）；非 Holdout 窗口上界 `< 20220104`（除非显式 `--allow-holdout`）；公告/财报窄窗下界 `>= 20050101`、初始窗 `<= 4` 年 | 参数越界立即拒绝，不发任何上游请求 |
| `fetch-baostock-raw-staging` | 显式 `--approve-lease`（否则拒绝 acquire）；租约锁目录（默认 `~/.qstock-mcp` 或 `--lock-dir` / `QSTOCK_BAOSTOCK_LOCK_DIR`）未被他人持有；避开静默窗（Asia/Shanghai `07:00–09:30`、`14:45–17:00`，除非 `--ignore-quiet-window`）；本地自然日预算 `<50,000` | 锁冲突抛 `baostock_locked`（`kind=baostock_locked`），**不重试、不换源、不释放他人锁**；预算到 50,000 抛 `baostock_budget_exhausted` |
| `freeze-input-snapshot` | 目标 `--out-dir` 不存在；`--staging-dir` 内每个分片当前 SHA256 与源 `manifest.json` 一致；相对路径不含 `..`/绝对路径；`universe_includes_delisted=true` 时提供 `--delisted-staging-file` | 任一源分片哈希不符在创建目标目录前中止；拒绝覆盖已存在快照 |

### 测试库纪律（AGENTS.md）

- 手工验证一律使用 `qstock_test_459_462`（`QSTOCK_TEST_PG_DSN=postgresql://localhost/qstock_test_459_462`）及配套维护库 `qstock_maint_459_462`（`QSTOCK_TEST_MAINT_DSN`）。
- **绝不清理共享 `qstock_test`**，绝不写 `qstock_prod` / `qstock_test_qfq`。
- 按 #462 票与 Spec 约定，本票测试库 `qstock_test_459_462` 与 `qstock_maint_459_462` 由 **T11 收口统一清理**，不在 task PR 中删除。

## 4. 节流依据与实测状态

### Tushare（`fetch-tushare-staging`）

- **实现参数**：严格串行（单进程顺序请求）；相邻请求最小间隔默认 `min_interval_s = 0.5` 秒；**硬下限 `0.4` 秒**（`<0.4` 立即拒绝，注释同步写在 `tushare.py` 节流代码旁）。
- **重试与熔断**：传输类失败（超时/网络错误）最多立即重试 1 次（间隔 1.5s）；连续 `max_consecutive_transport_failures`（默认 5）次失败触发熔断停止；权限/积分/配额类错误命中关键词立即抛出 `PermissionOrQuotaError` 终止整批，绝不重试；内容校验错误绝不自动重试。
- **依据与验证日期**：`0.5s` 默认与 `0.4s` 硬下限来自 Spec #459 C8 / #462 票据明确决策（2026-12）；#413 历史脚本曾采用 `0.35s` 间隔完成单轮样本采集，但那只是当次样本结果，不外推长期可用性，本工具亦不沿用 `0.35s`。**长期安全性与官方 TPS 上限标为「待验证」**；因此生产 D1 抓取前须按票据预算小样本验证，不得擅自调低间隔。

### Baostock（`fetch-baostock-raw-staging`）

- 完全复用 `qstock_core.runtime.baostock_api.BaostockApi` 单会话与 `ThrottlePolicy`（ADR 0019 / #225）：
  - 正常协议动作（login/query/page/logout）默认随机节流 `50–888ms`（旧固定策略为 `min_ms=max_ms=1500`）；异常重试固定 `1.5s`。**新默认随机策略的长期安全性标为「待验证」**。
  - `10001001` 重登 1 次并重试同一请求；`10001011` 致命错误零重试；连续 3 个逻辑查询连接失败触发熔断停止本轮。
  - 整个命令复用单会话并绑定 `LeaseContext(entry="cli")` + `instance_id`；正常结束时先关闭/释放会话再 `lease.release(force=False)` 释放自身租约，绝不 `release --force` 释放他人租约。
  - 本地日预算：`45,000` 协议动作告警、`50,000` 停止（登录/登出保守计入额度）。

## 5. 四个子命令用法

### 5.1 `export-pg-snapshot`（PG 只读导出）

导出内容（均为 `<kind>/<kind>.parquet` + `manifest.json`，金额列单位「万元」、成交量单位「股」）：

- `trade_calendar`：由 `--calendar-index-code`（默认 `000905`）在 `index_daily` 中的去重交易日推导（`trade_date` ISO 日期）。
- `index_daily`：仅 `--index-codes`（默认 `000905,000300`）声明的指数，库内 `index_code` 为不带市场前缀 6 位码。
- `sw_industry_class`：仅 `source_system='sw'` 行（含 `board_code`、`effective_date`、`in_date`）。
- `sw_industry_meta`：申万行业代码名称层级映射。
- 可选 `raw/stock_daily_raw.parquet`：仅当显式 `--raw-source-dsn` 且加 `--approve-raw-source` 时，从该只读源库的固定 `public.stock_daily_raw` 导出。

```bash
python -m qstock_cli.factor_staging_cli export-pg-snapshot \
  --dsn postgresql://localhost/qstock_test_459_462 \
  --out-dir /Users/noasasme/Documents/qstock_research_data/staging/pg_local_v1 \
  --index-codes 000905,000300 --calendar-index-code 000905
```

### 5.2 `fetch-tushare-staging`（Tushare 窄窗 + 二分 + 去重）

- **窄窗与硬断言**：财报三表（`income`/`balancesheet`/`cashflow`）与 `namechange` 以公告日窗口 `start_date`/`end_date` 查询，默认 `window_years=4`（可用 `--window-days` 指定固定天数）切初始无重叠无缝窗口；每段上游返回行数硬断言 `< 100`（防 Tushare 截断），达到阈值即按日期中点递归二分到 `<100`（注意 Tushare `start_date/end_date` 过滤的是 `ann_date` 而可能返回窗口外 `f_ann_date` 行，落盘前按 `f_ann_date` 过滤回 `[sd, ed]` 并统计 `out_of_window_filtered`）。单日仍 `>=100` 无法继续二分时记 `content_validation_failed` 并抛错。
- **去重与冲突计数**：先按 `report_type_priority`（默认 `["1"]`）过滤非优先 `report_type`（计数 `non_priority_report_type_rows`），再按 `(ts_code 六位裸码, end_date ISO, report_type, f_ann_date ISO)` 分组：组内所有业务字段 canonical JSON（忽略 `report_date_ms`、NaN/Inf 转稳定字符串）完全相同的只保留 1 行并计 `identical_duplicates`；canonical JSON 不同的保留字典序最小行并计入 `duplicate_key_conflicts`。封存财报前默认版本观测口径为 `version_observation_mode="single_f_ann_date_observed_only"`（对应 `restatement_bias="possible_unobserved_in_place_revision"`），只有存在真实多版本证据时才改用 `multi_version_f_ann_date` / `multi_version_pit_filtered`。
- **非窗口 API**：`daily_basic` / `adj_factor` 传 `--trade-dates`（或 `--trade-dates-file`）按交易日逐日抓；`index_weight` 按 `--index-code` + 窗口抓；`stock_basic` 按 `--list-statuses`（默认 `L,D`）单次查询。

```bash
# 财报窄窗（示例为小样本，真实全市场预算见 D1-b #474）
python -m qstock_cli.factor_staging_cli fetch-tushare-staging \
  --out-dir /path/to/staging/income_d1b \
  --apis income,balancesheet,cashflow \
  --start-date 20050101 --end-date 20211231 --window-years 4 \
  --ts-codes 600000.SH,000001.SZ --min-interval-s 0.5
```

### 5.3 `fetch-baostock-raw-staging`（退市股与原始行情/复权因子）

- **独立 `stock_basic` 映射**：保留 `status="0"` 退市代码（生产 `map_stock_basic_rows` 保持不动）；过滤 A 股沪深前缀（`sh.6`、`sz.0`、`sz.3` 且排除 `sz.399`，`type='1'`）；在原始 `code, code_name, ipoDate, outDate, type, status` 外附加消费方需要的 `stock_code`（六位裸码）、`list_date`/`delist_date`（ISO，空值写 `""` 保证 Parquet 列类型稳定）。
- **`raw_daily`**：`adjustflag="3"` 原始 14 字段且顺序固定：`date,code,open,high,low,close,preclose,volume,amount,adjustflag,turn,tradestatus,pctChg,isST`；校验返回 `date` 全部落在请求区间内、无重复日期、`code` 匹配、`adjustflag=="3"`。
- **`adjust_factor`**：固定 5 列原名原序 `code,dividOperateDate,foreAdjustFactor,backAdjustFactor,adjustFacto`（上游拼写 `adjustFacto` 原样保留；`foreAdjustFactor` 是前复权 PIT 因子），显式传 `--adjust-start-date`（默认 `20090105`，绝不依赖上游默认的 `2015-01-01`）。

```bash
python -m qstock_cli.factor_staging_cli fetch-baostock-raw-staging \
  --out-dir /path/to/staging/d1r_delisted \
  --tasks stock_basic,raw_daily,adjust_factor \
  --start-date 20090105 --end-date 20211231 --adjust-start-date 20090105 \
  --approve-lease
```

### 5.4 `freeze-input-snapshot`（原子封板与 `--verify` 纯只读复核）

- 支持 `--shard SRC:KIND[:REL]`（可重复）、`--staging-dir`（可重复，先核对源 `manifest.json` 记录的 SHA256）、`--panel-npz`（把 #413 格式 `panel_full.npz` 展开为 `panel/daily.parquet` 长表）混合组合。
- 封板在同卷优先**硬链接**（跨设备回退复制）到兄弟临时目录 `.{name}.build-<pid>`，写好 `manifest.json` 后原子 `os.rename` 到 `--out-dir`；已存在的 `out_dir` 一律拒绝覆盖。
- `files` 按相对 `path` 排序，每个条目含 `path/kind/sha256/rows/columns`（能推导的附 `date_start/date_end`）；`delisted_staging_ref.uri` 使用相对路径；`input_data_version` 只哈希契约规定的 22 个身份键（排除 `created_at`、导出耗时、绝对路径）。
- `--verify` 纯只读复核：22 键齐全、`input_data_version` 重算一致、路径未越界、逐文件 SHA256 与 Parquet 行数/列名一致、`row_counts` 聚合一致。

```bash
# 封板（部分测试快照用 --partial-test-mode；正式快照保持默认 false 并确保全窗口覆盖）
python -m qstock_cli.factor_staging_cli freeze-input-snapshot \
  --out-dir /path/to/factor_store/inputs/factor_input_v1 \
  --staging-dir /path/to/staging/pg_local_v1 \
  --shard /path/to/staging/d1r_delisted/stock_basic/stock_basic.parquet:stock_basic \
  --date-start 2010-01-04 --date-end 2021-12-31 \
  --price-common-anchor-date 2021-12-31 \
  --universe-includes-delisted --delisted-staging-file /path/to/delisted_codes.json \
  --delisted-as-of-date 2021-12-31

# 纯只读核验
python -m qstock_cli.factor_staging_cli freeze-input-snapshot \
  --out-dir /path/to/factor_store/inputs/factor_input_v1 --verify
```

## 6. 断点续传（Checkpoint Resume）

- **收据位置**：Tushare 写在 `<out-dir>/receipts.json`（`segments` 字典），Baostock 写在 `<out-dir>/receipts.json`（单元 `stock_basic` / `raw_daily:<code>` / `adjust_factor:<code>`）。Parquet 分片路径由窗口/任务键确定性派生。
- **状态机**：
  - `succeeded`：已完成且落盘。下次运行时核对本地 Parquet **存在、SHA256 与 `rows` 一致**才跳过（0 次上游请求）；若分片被改动哪怕 1 字节或行数不符，视为未命中，仅重抓该叶子段/该股票单元。
  - `bisected`（Tushare）：父窗口已拆分为 `children_windows`。续跑时**不请求父窗口**，直接按 `children_windows` 递归恢复各子段。
  - `transport_failed`：传输/连接失败或连续失败熔断中断。下次运行允许自动重抓这些未完成单元。
  - `permission_denied`：权限/配额错误终止。默认不再自动重试，需人工确认权限/配额后处理。
  - `content_validation_failed`：返回行 `>=100` 已无法二分、行越界、列结构/日期重复/`adjustflag` 校验失败等数据内容问题。**默认拒绝自动恢复**——只要预检扫描到任一未完成/失败单元为 `content_validation_failed` 且未加显式重抓开关，就在**零上游调用**下抛 `ContentValidationRefusalError`。只有人工核查原始响应与规则后，才显式传 `--retry-content-validation-failed` 重抓该单元。
- 组合去重：Tushare 汇总本轮所有有效叶子分片后按 C8 规则统一 canonical 去重，重写 `manifest.json`（含 `announcement_leaf_segments` 审计列表：每叶 `window_start`/`window_end`/`in_window_rows`/`kept_rows`）。

## 7. 回滚与异常恢复

- **PG 导出**：纯只读事务（`conn.rollback()` 后关闭连接），对数据库零写入、零 schema 变更，不存在需要回滚的库内副作用。磁盘上已导出的 staging 目录只是外部文件，可整体删除重来。
- **staging 采集失败/中断**：未完成的窗口只保留 `transport_failed` 状态收据，直接**重跑同一条命令**即可从收据断点续传；未成功落盘的分片不会被记入 `succeeded`，也不会进入最终 `manifest.json`。若 `receipts.json` 与磁盘严重不一致，可删除该 staging 目录整体重抓（不影响上游库，只会增加上游请求，预算须重新核算）。
- **封板中断**：若在临时目录 `.{name}.build-<pid>` 阶段崩溃，正式 `--out-dir` 尚未创建，直接清理该隐藏临时目录后重跑封板即可。
- **快照回滚**：封板后的快照目录**不可原地修改**（禁止编辑其中 parquet 或 `manifest.json`）。若发现封板参数错误（如 `universe_includes_delisted`、锚定日或日期窗写错），**删除整个错误快照目录后重新执行封板**生成新版本目录，并在下游引用中指向新目录；若已关联因子值快照，同样不得跨快照拼列。`--verify` 会立即识别任何事后 1 字节篡改并报错退出（exit 1）。
