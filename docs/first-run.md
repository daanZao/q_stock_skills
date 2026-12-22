# 首次使用与调度 CLI 指南

本文分两部分：

- **第一章：快速引导**——从空库开始，初始化全市场 qfq，并准备最近 90 个交易日的其他历史分析数据。
- **第二章：调度 CLI 命令手册**——按任务查找全部 `qstock-scheduler` 子命令。

完成快速引导后，库内应有默认 2012 年以来的全市场 qfq，以及最近 90 个交易日的 9 大指数日线、申万一级/二级板块、龙虎榜 basic 与滚动统计。这里的目标是**历史分析就绪**，不表示过去 90 个交易日的每日复盘都能完整重做：全市场快照、实时板块快照和营业部累计榜等数据无法全部事后恢复。

> 显式 `--force` 才要求整窗重抓并覆盖窗口内同业务键数据，窗口外业务数据不动。龙虎榜非强制模式保留已确认的完整官方日（含确认空日）；已有库执行强制刷新前请备份，各写库命令的还原方法见对应专项手册。

## 数据范围与一致性口径

| 数据 | 形态 | 可补范围与前置依赖 | 一致性策略 |
| --- | --- | --- | --- |
| 股票清单 | 当前原始清单 | 全市场 qfq 初始化的前置；不代表历史 Universe | 先刷新清单，再由 `qfq-backfill` 固定 Universe/窗口并写 manifest |
| 个股 qfq | 上游初始化响应 + 每日事件驱动读模型 | 初始化/恢复按单票完整窗口获取；首轮默认 2012 年 | 纯 `2` 响应记 upstream_qfq；每日新增记 raw_identity；事件历史调整记 local_reanchor |
| 指数日线 | 原始指数行情 | 可按 90 日窗口或更深历史回补 | 按业务键补采与覆盖核验 |
| 申万板块历史 | 原始板块行情 | 申万官网趋势数据可回溯至 1999 年；限当前一级/二级口径 | `--force` 整窗重抓，默认逐板断点续跑；旧口径只读 |
| 龙虎榜 basic | 原始披露 | 交易所官方源实测沪深可回溯至 2015 年、北交所至 2021 年开市；同花顺主采深度待验证；深圳失败才由官方补缺 | 同花顺校验通过即完整；完整官方日默认保留，`--force` 才替换；实际重抓日原子替换 |
| 龙虎榜滚动统计 | 物化派生数据 | 由 basic 与窗前 60 日历日输入派生 | 按当前公式 DELETE+INSERT 重算；staging 复用完整输入且窗外零写入 |
| 自算板块行情与指标 | 查询时计算 | 依赖当时库内行情、成分字典和指标输入 | 不物化刷新，由调用方按当前算法计算 |
| 快照、涨停池、营业部累计榜 | 实时或受限数据 | 不能承诺事后补齐 90 日 | 通过日常采集逐日积累，不伪造历史 |
| 历史分析结论 | 已存结论 | 不属于原始数据回补产物 | 不随数据刷新自动改写 |

因此，**upsert 只保证同一业务键可重复写入，不能单独证明窗口完整、来源正确或派生结果已更新**；最后必须执行第 8 步的覆盖核验。

## 第一章：快速引导

### 1. 准备环境与数据库

准备 Python ≥3.11、PostgreSQL，以及一个已创建的目标数据库。在仓库根目录执行：

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[sources,dev]"
export PG_DSN='postgresql://user:pass@host:5432/qstock'
```

把 `PG_DSN` 中的用户、密码、主机和库名换成实际值。后续命令都在仓库根目录、同一个 shell 中执行；如果另开终端，需要重新设置 `PG_DSN`。

> CLI 与核心默认使用写账号 `PG_DSN`。MCP 的 11 个 DB 工具只读独立受限账号 `MCP_PG_DSN`（#239 已实现），缺失时返回统一配置错误且不回退到 `PG_DSN`；`mx_search` 在 MX 上游前先预检该配置；stdio 启动不依赖 PostgreSQL。受限角色 SQL、回滚与验证见 [MCP 受限角色授权](mcp-pg-role.md)，生产授权未执行。

**成功标志**：`.venv/bin/qstock-scheduler --help` 能显示命令列表。

### 2. 初始化数据表

执行固定 CLI 初始化入口：

```bash
.venv/bin/qstock-scheduler init
```

该命令完成建表和轻量初始化，不采集或写入个股 raw/qfq。MCP 不提供 `init_database`，也不执行 DDL；轻量初始化固定为 `qstock-scheduler init`，其他现役 CLI 固定入口保留自身幂等 schema 保障，存量库迁移只经 CLI；MCP 工具不隐式执行 `ensure_schema`。当前 MCP 固定 14 工具（#238 起 `import_board_classification`、`import_sw_industry_meta`、`fetch_market_snapshot`、`fetch_board_snapshot` 四个写工具已退出，写操作归 CLI；#294 票 A 新增 `query_amount_rank`）。CLI 当前共 34 个子命令，外部契约快照见 `docs/contracts/qstock-external-contract.json`。全市场 qfq 历史初始化使用独立的 `qstock-scheduler qfq-backfill` 入口。

独立空库也可以使用纯 SQL bootstrap，再执行 `qstock-scheduler init` 初始化数据：

```bash
createdb <数据库名>
psql -d <数据库名> -v ON_ERROR_STOP=1 -f scripts/qstock_schema.sql
.venv/bin/qstock-scheduler init
```

`scripts/qstock_schema.sql` 只包含现役表、序列、约束和索引，不含业务数据、角色或权限，只支持空库一次性执行，不支持重复执行和旧库升级。重新生成固定入口为 `.venv/bin/python scripts/qstock_schema.py`，维护 DSN 经 `QSTOCK_TEST_MAINT_DSN` 提供；生成器只使用随机 `qstock_test_schema_*` 专用库，上游请求为 0。

**成功标志**：返回 `status="ok"`，且 `parts.stock_list.status="ok"`。如果返回 `partial_error`，查看 `failed_parts` 和各 part 的错误，修正后重试；不要继续跑全量任务。

### 3. 已有库先预检，空库直接继续

如果目标库已有数据，先执行只读预检：

```bash
.venv/bin/qstock-scheduler coverage --trading-days 90
```

查看各数据面的 `missing_days` 和 `status`，再确认是否按本指南覆盖窗内数据。预检发现缺口时返回退出码 1，表示“覆盖不完整”，不是命令自身故障。空库可跳过本步。个股缺省按固定 qfq 核验；如需单独检查内部 raw，再显式执行一次 `--adj none`，两者覆盖与 pending 结论不能混用。缺省核验必备清单全部七段，`--sections a,b,c` 可只核指定段（历史分析窗口常用 `stock_daily,index_daily,market_boards,lhb`）。

已有库还要保存窗外业务行，供第 8 步做刷新前后对照。把 `START`/`END` 换成实际窗口：

```bash
psql "$PG_DSN" -c "
SELECT 'stock_daily_qfq' AS section, md5(string_agg(md5(stock_daily_qfq::text), '' ORDER BY md5(stock_daily_qfq::text))) FROM stock_daily_qfq WHERE trade_date NOT BETWEEN 'START' AND 'END'
UNION ALL SELECT 'stock_daily_raw', md5(string_agg(md5(stock_daily_raw::text), '' ORDER BY md5(stock_daily_raw::text))) FROM stock_daily_raw WHERE trade_date NOT BETWEEN 'START' AND 'END'
UNION ALL SELECT 'index_daily', md5(string_agg(md5(index_daily::text), '' ORDER BY md5(index_daily::text))) FROM index_daily WHERE trade_date NOT BETWEEN 'START' AND 'END'
UNION ALL SELECT 'market_boards', md5(string_agg(md5(market_boards::text), '' ORDER BY md5(market_boards::text))) FROM market_boards WHERE trade_date NOT BETWEEN 'START' AND 'END'
UNION ALL SELECT 'lhb_basic', md5(string_agg(md5(lhb_basic::text), '' ORDER BY md5(lhb_basic::text))) FROM lhb_basic WHERE trade_date NOT BETWEEN 'START' AND 'END'
UNION ALL SELECT 'lhb_stock_statistic', md5(string_agg(md5(lhb_stock_statistic::text), '' ORDER BY md5(lhb_stock_statistic::text))) FROM lhb_stock_statistic WHERE trade_date NOT BETWEEN 'START' AND 'END';
" > /tmp/qstock_before.txt
```

这里用整行哈希做严格对照：仅比较行数或首末日期不足以证明窗外旧值未被修改。

### 4. 刷新股票清单

全市场日线以股票清单为标的来源。无论是空库还是已有库，都先刷新：

```bash
.venv/bin/qstock-scheduler stock-list
```

**成功标志**：`status="ok"`，`rows_upserted` 大于 0。若为 `empty` 或 `error`，不要继续；根据输出中的 `attempted_sources` 排查数据源后重跑。

### 5. 在隔离测试库做 qfq 初始化冒烟

`--codes` 只允许 `qstock_test*`。使用独立测试库和固定截止日，验证完整响应、分页、字段、价格精度和提交工件：

```bash
PG_DSN=postgresql://localhost/qstock_test_qfq \
  .venv/bin/qstock-scheduler qfq-backfill \
  --codes 600519,000001 --start 20120101 --end <固定截止日> \
  --report-dir files/qfq-backfill-smoke
```

检查纯 `adjustflag=2` 响应、`value_origin=upstream_qfq`、实际 `qfq_anchor_date`、10 位价格、amount 万元、volume 股，以及 `manifest.json`、响应哈希和 `qfq_backfill_commit`。混合响应整窗隔离，不计入可用 qfq 覆盖。小样本只证明当次窗口和代码，不外推全市场工期或长期上游容量。

### 6. 初始化全市场 qfq

目标库全量运行必须显式选择 `--all`，固定窗口、Universe、备份和报告目录。生产写操作还须操作者独立确认并显式设置生产开关：

```bash
QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true \
  .venv/bin/qstock-scheduler qfq-backfill --all \
  --start 20120101 --end <固定截止日> \
  --max-runtime-seconds 7200 \
  --backup-dir files/qfq-backfill-backup \
  --report-dir files/qfq-backfill-full
```

运行前按 `docs/qfq-cli-design.md` 完成目标库、当前水位、预计断点、上游请求、写入表、耗时上限、备份恢复和并发预检。`init` 与 `daily` 都不承担这一步。#250 已交付 `qfq-restore-baseline` 与恢复后的有界追赶：从基线日 `T+1` 处理到显式 `end`，详见 ADR 0021 §1.4 和 `docs/qfq-catchup-cli.md`。实际备份/恢复、三级恢复保真检查及生产全链路验收归 #221，固定入口见 `docs/restore-acceptance-cli.md`，不默认重新全量抓取。

**成功标志**：`status="ok"` 且提交清单符合本次 Universe；含 `3` 的隔离窗口单独披露，不能把响应归档数量当作可用 qfq 覆盖。中断或 `partial_error` 时按同一 manifest 和恢复矩阵续跑，不删除报告目录重新开始。

### 7. 刷新指数、申万板块和龙虎榜

依次执行：

```bash
# 9 大指数日线
.venv/bin/qstock-scheduler index --trading-days 90

# 申万一级/二级板块历史
.venv/bin/qstock-scheduler backfill --source sw --trading-days 90 --force

# 龙虎榜 basic 与滚动统计（整窗重抓，包括保留官方日）
.venv/bin/qstock-scheduler lhb --trading-days 90 --force
```

每条命令成功后再执行下一条。`status="ok"` 表示执行成功；龙虎榜正常无数据的日期会记入 `empty_days`，不属于失败。申万 `--force` 会忽略同窗口成功台账并重抓；qfq 初始化没有 `--force`，新运行使用新报告目录，续跑只认同一 manifest。龙虎榜不加 `--force` 时会保留完整官方日并优先复用 staging 输入，本指南的整窗刷新应显式带 force。

执行龙虎榜命令时保留 stdout JSON，核对 `source`、`source_detail`、`preserved` 与采集台账：主采、后备和官方保留应如实标注，不得把同花顺或混合来源记成纯官方。qfq、指数和申万也要检查各自命令的失败清单、逐标的结果及部分失败明细，不能只凭最终退出码继续。

上述指数、申万和龙虎榜命令省略 `--end` 时，都截止最近一个已收盘交易日。若要回补到指定截止日，给 `qfq-backfill`、`index`、`backfill`、`lhb` 以及下一步的 `coverage` **全部使用同一个** `--end YYYYMMDD`，不要混用窗口。

### 8. 验收覆盖结果

```bash
.venv/bin/qstock-scheduler coverage --trading-days 90 --adj qfq \
  --sections stock_daily,index_daily,market_boards,lhb
```

这里显式核验 qfq 日期连续性，并披露 pending 与混合响应隔离。本步是历史分析窗口验收，用 `--sections` 只核四段；不带 `--sections` 时 `coverage` 会按必备清单核全部七段（另含 `zt_pool`、`strong_stocks`、`sw_board_valuation` 三个逐日段，日采段未跑会在 `summary.gaps` 计入）。若还要检查内部 raw，另跑一次 `--adj none`；raw 覆盖不能代替 qfq 覆盖。

**完成标准**：返回 `status="ok"`，且 `summary.gaps=0`。逐项检查，而不是只看退出码：

- 顶层 `range` 与 `calendar_days` 是预期的 90 个交易日窗口；
- qfq、`index_daily`、`market_boards` 各标的的 `first_date`、`last_date`、`rows` 和 `missing_days` 覆盖完整，`status="ok"`；qfq pending 与混合窗口没有未披露项；
- `lhb` 逐日的 `basic_rows`、`statistic_rows` 与 `ledger_status` 相互印证：有 basic 的日期必须有滚动统计，确认空日应有 `empty` 台账，不应残留 `error`；
- qfq、指数和申万的结果及相应采集台账也要无未处理的 `error`/`partial_error`，不能只检查龙虎榜台账。

已有库将第 3 步的 SQL 再执行一次，保存为 `/tmp/qstock_after.txt`，然后运行 `diff -u /tmp/qstock_before.txt /tmp/qstock_after.txt`：无输出才证明窗外业务行未变；如有差异，先停止验收并定位原因，不能用 `summary.gaps=0` 掩盖窗外改动。

如果有缺口，`coverage` 返回 `status="error"`、退出码 1。查看 `sections` 中对应标的或日期的 `missing_days`、`status` 和采集台账状态，重跑对应刷新命令后再次验收。`coverage` 只读数据库，不会自动补数；其他命令退出码 0 也不能替代这一步。

本章是用户执行生产初始化的完整路径，**不是要求每次开发测试都真实执行全市场流程**。项目测试按 [分层测试门禁](agents/testing.md) 选择 fake 全路径与隔离 live 样本；测试结论不得超出实际样本 Universe。

首次回补完成后，日常采集使用 `morning`、`close`、`snapshot`、`index` 和 `limitpool` 等命令，见第二章及 [launchd 配置说明](scheduler-launchd.md)。

## 第二章：调度 CLI 命令手册

### 通用规则

- 命令格式为 `qstock-scheduler <子命令> [参数]`；本章示例使用仓库内的 `.venv/bin/qstock-scheduler`。
- 写库命令依赖 `PG_DSN`；MCP 的 DB 工具依赖显式 `MCP_PG_DSN`（不回退 `PG_DSN`）。日期使用 `YYYYMMDD`；`--trading-days N` 按 A 股交易日历计算，不是 N 个自然日。
- stdout 输出最终结构化 JSON，进度和日志输出到 stderr。通常退出码 0 表示成功，1 表示执行失败或验收有缺口，2 表示参数解析错误；对拍命令的差异语义见对应专项手册。
- 写库操作按业务键幂等，可重复执行；采集台账为 append-only 审计记录。幂等不等于可撤销，覆盖旧值前仍需备份。
- **baostock 使用实例租约**（ADR 0019/#173）：CLI 数据命令首次实际抓取时自动申请、命令结束自动释放；MCP 由 agent 获得用户确认后显式申请。锁冲突返回 `baostock_locked`，不静默换源；崩溃残留确认 stale 后用 `release --force`。详见 [baostock 实例租约](baostock-lease.md)。
- `--check`、`--verify`、`--probe`、`parity` 和 `coverage` 不执行写库抓取，但部分命令会读数据库或直接请求上游。
- **外部契约校验**：MCP 工具名与 wire inputSchema、CLI 命令集合的基线快照位于 `docs/contracts/qstock-external-contract.json`；改动 MCP 或 CLI 入口后执行 `python scripts/qstock_external_contract.py verify --baseline docs/contracts/qstock-external-contract.json`，一致退出 0、有差异退出 1。

### 初始化与历史数据

#### `stock-list`：刷新或互证股票清单

- **写库**：默认模式写 `stock_list` 并落台账；`--check` 不写库。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler stock-list
  .venv/bin/qstock-scheduler stock-list --check
  ```

- **关键参数**：`--check` 逐源比较清单行数、代码集合和北交所覆盖，不落库。
- **结果判断**：默认模式关注 `status`、`rows_upserted`、`bse_rows`；用于 `qfq-backfill --all` 前，清单不能为空。
- **详细手册**：[股票清单 CLI](stock-list-cli.md)。

#### `qfq-backfill` / `qfq-refresh`：qfq 初始化与单票恢复

- **写库**：从 baostock 获取完整 `adjustflag=2` 单票响应，经校验后事务替换 `stock_daily_qfq`，并写提交与运行工件；混合响应整窗隔离。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler qfq-backfill --all --start 20120101 --end 20261023
  .venv/bin/qstock-scheduler qfq-refresh --code 600519 --end 20261023 --reason "人工复核后恢复"
  ```

- **结果判断**：核对 manifest、响应/业务哈希、`qfq_backfill_commit`、实际锚日期与 pending；归档完成不等于可用 qfq 覆盖完整。
- **详细手册**：[qfq 初始化、续跑与人工刷新](qfq-cli-design.md)、[多频率 K 线 CLI 手册（60 分钟线 / 周线，ADR 0030）](minute-weekly-qfq-cli.md)。

#### `restore-backup` / `restore-verify`：数据库备份恢复与保真验收

- **写库**：备份阶段只读源库；恢复阶段写入另一个没有 public 表的空库，拒绝源库与目标相同。非测试库恢复另需生产写开关和独立人工确认。
- **常用命令**：

  ```bash
  PG_DSN=postgresql://localhost/qstock_prod .venv/bin/qstock-scheduler restore-backup --report-dir files/restore-acceptance
  PG_DSN=postgresql://localhost/qstock_test_restore \
  MCP_PG_DSN=postgresql://localhost/qstock_test_restore \
    .venv/bin/qstock-scheduler restore-verify --report-dir files/restore-acceptance --mcp-server .venv/bin/qstock-mcp
  ```

- **结果判断**：核对 35 张现役表定义、固定种子抽样键与整行哈希、8 个保留数据库查询接口的真实 stdio MCP 响应；只有 `restore-report.json` 为 `status="ok"` 才可生成 #250 恢复基线。全程上游请求数为 0。`restore-verify` 不自动派生 DSN，操作者须分别显式提供 `PG_DSN` 给 CLI 与 `MCP_PG_DSN` 给其子 stdio MCP（子进程继承环境）；恢复保真验收不执行生产角色授权。多频率 K 线三表随全库备份/恢复与抽样校验（写前全库备份亦用于周线全市场批量，见 [多频率 K 线 CLI 手册](minute-weekly-qfq-cli.md)）。
- **详细手册**：[数据库备份恢复与恢复保真检查](restore-acceptance-cli.md)。

#### `daily`：个股 raw 单日三源对拍

- **写库**：否；逐源直取上游 raw，不读写数据库业务表。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler daily --check --codes 600519,000001 --date 20261023
  ```

- **关键参数**：`--check` 与 `--codes` 必填；`--date` 缺省当日；固定 `adj=none`。不提供全市场、区间或写库模式。
- **结果判断**：逐源检查 `sources` 和 `diffs`；命令完成不代表字段完全一致，也不证明库内覆盖完整。
- **详细手册**：[个股 raw 对拍 CLI](daily-source-cli.md)。

#### `index`：指数日线回补、当日补采与覆盖核验

- **写库**：默认写 `index_daily` 并落台账；`--verify` 只读。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler index --trading-days 90
  .venv/bin/qstock-scheduler index --codes 000688 --date 20261023
  .venv/bin/qstock-scheduler index --trading-days 90 --verify
  ```

- **关键参数**：`--codes` 缺省为 9 大指数；可用 `--date`、`--start/--end` 或 `--trading-days` 选窗口；`--verify` 对照交易日历列缺口。
- **结果判断**：抓取模式为 `status="ok"`；核验模式逐项检查 `missing_days`，空列表才表示该指数窗口完整。
- **详细手册**：[指数日线 CLI](index-source-cli.md)。

#### `backfill`：申万板块历史回补

- **写库**：写 `market_boards` 并落台账。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler backfill --source sw --trading-days 90 --force
  .venv/bin/qstock-scheduler backfill --source sw
  ```

- **关键参数**：`--source sw` 为申万官网历史源；缺省从 1999 年起回补；`--trading-days` 限定交易日窗口；`--force` 忽略同窗口成功台账并整窗重抓，默认按板块断点续跑。
- **结果判断**：关注 `status`、逐板块结果和是否出现熔断；完成后用 `coverage` 验收窗口。
- **详细手册**：[申万板块 CLI](sw-boards-cli.md)。

#### `lhb`：龙虎榜单日抓取、历史回溯与对拍

- **写库**：单日写 basic、沪深席位详情、两个营业部榜与滚动统计；历史模式写 basic、沪深详情与滚动统计，不写两个营业部累计榜；北交所不存详情且不计缺失。`--check` 不写库。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler lhb --date 20261023
  .venv/bin/qstock-scheduler lhb --trading-days 90
  .venv/bin/qstock-scheduler lhb --date 20261023 --check
  ```

- **关键参数**：`--date` 用于单日；`--trading-days` 用于历史窗口；`--check` 使用新浪数据做互补校验。深圳历史默认同花顺主采并保留完整官方日；`--fallback ths` 仅用于沪市/北交所显式补缺，`--force` 用于整窗重抓并替换保留官方日。
- **结果判断**：关注 `status`、逐日 `results` 和 `empty_days`；正常空日不是失败，部分失败不能当作窗口已完成。保留官方日时 `preserved=true`；主采或后备发生时核对 `source` 与 `source_detail`，确认各市场实际来源。
- **详细手册**：[龙虎榜 CLI](lhb-source-cli.md)。

#### `coverage`：历史分析窗口统一覆盖核验

- **写库**：否，只读数据库，不触发抓取或查询自愈。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler coverage --trading-days 90
  .venv/bin/qstock-scheduler coverage --start 20260601 --end 20261023
  ```

- **关键参数**：使用 `--trading-days`，或成对使用 `--start/--end`；可用 `--end` 配合 `--trading-days` 指定截止日。`--adj qfq` 为缺省固定前复权核验，`--adj none` 独立核验 raw；两者不共用覆盖或 pending 结论。
- **结果判断**：`status="ok"` 且 `summary.gaps=0` 才通过；`missing_days` 和 `status="gap"` 用于定位缺口。发现缺口时退出码 1。
- **详细说明**：核验个股（qfq/raw）、9 大指数、库内申万 801 码双级板块、龙虎榜逐日，以及 `zt_pool`/`strong_stocks`/`sw_board_valuation` 三个逐日段（有行或台账 ok/empty 即就绪，issue #274）；实时快照与营业部榜不可回补，不入必备清单。快速引导第 8 步给出完整使用顺序。

### 日常采集

#### `morning`：次晨全市场日线与指数补采

- **写库**：是，写个股日线、指数日线、申万板块估值数据并落台账。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler morning
  .venv/bin/qstock-scheduler morning --date 20261023
  ```

- **关键参数**：`--date` 指定目标交易日；缺省为前一交易日，不要用它补当日尚未发布的数据。
- **结果判断**：检查 `status` 和 `failed_parts`；任一部分失败时按输出定位后重跑。
- **详细手册**：[调度配置说明](scheduler-launchd.md)。

#### `close`：收盘后盘面五 section 采集

- **写库**：是，采集指数、板块、涨停池、强势股和龙虎榜盘面数据并落台账。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler close
  .venv/bin/qstock-scheduler close --date 20261023
  ```

- **关键参数**：`--date` 缺省当日；建议在交易日收盘数据就绪后执行。实时 section 不能靠指定历史日期恢复。
- **结果判断**：检查 `status`、`failed_sections` 和各 section 明细；正常 `empty` 与上游故障的含义不同。
- **详细手册**：[调度配置说明](scheduler-launchd.md)。

#### `snapshot`：全市场快照抓取与三源对拍

- **写库**：默认写 `market_snapshot` 并落台账；`--check` 不写库。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler snapshot --date 20261023
  .venv/bin/qstock-scheduler snapshot --date 20261023 --check --limit 20
  ```

- **关键参数**：`--date` 缺省由上游报告日期或当日回退；`--check` 对拍三源；`--limit` 只限制对拍抽样数。
- **结果判断**：抓取模式关注 `status`、`rows_upserted` 和实际 `trade_date`；对拍差异见 `diffs`。历史快照无法事后补抓。
- **详细手册**：[全市场快照 CLI](snapshot-source-cli.md)。

#### `sw-boards`：申万板块实时快照与三方位对拍

- **写库**：默认写 `market_boards` 并落台账；`--check` 不写库。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler sw-boards --date 20261023
  .venv/bin/qstock-scheduler sw-boards --date 20261023 --check --level all
  ```

- **关键参数**：`--check` 比较官网、库内快照与库内自算结果；`--level` 可选 `1/2/all`；`--limit` 只限制对拍数量。
- **结果判断**：抓取模式检查 `status` 和 boards section；对拍差异是核验结果，具体语义见专项手册。
- **详细手册**：[申万板块 CLI](sw-boards-cli.md)。

#### `sw-dict`：申万成分字典导入（在线刷新 / 本地文件）

- **写库**：是，以分类 xls 文件为准清空重载 `sw` 体系（固定 `source_system='sw'`）；写库前显式幂等 `ensure_schema`。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler sw-dict
  .venv/bin/qstock-scheduler sw-dict --url '<分类 xls 直链>'
  .venv/bin/qstock-scheduler sw-dict --file /path/to/StockClassifyUse_stock.xls
  ```

- **关键参数**：`--url` 指定分类 xls 直链，`--file` 直接导入本地 xls；两者互斥，缺省（都不传）走在线默认 URL。这是成分字典维护/回滚命令，不是板块行情回补命令。stdout 输出 JSON，退出码 0 成功 / 1 失败 / 2 参数错误。
- **结果判断**：检查 `status` 和导入结果；失败时不要继续依赖新字典做自算板块验收。
- **详细手册**：[申万板块 CLI](sw-boards-cli.md)。

#### `sw-meta`：申万行业名称表种子导入

- **写库**：是，读取内置 CSV 种子按 `industry_code` 幂等 upsert `sw_industry_meta`，不碰 `sw_industry_class` 成分变更史；写库前显式幂等 `ensure_schema`。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler sw-meta
  ```

- **关键参数**：无参数；种子随仓库内置（`src/qstock_cli/data/sw_industry_meta.csv`），重复执行行数不变。名称修正流程为改种子 CSV 后重跑本命令。stdout 输出 JSON，退出码 0 成功 / 1 失败 / 2 参数错误。
- **结果判断**：检查 `status` 与 `rows`。
- **详细手册**：[申万板块 CLI](sw-boards-cli.md)。

#### `limitpool`：涨停池采集与强势股自算

- **写库**：默认写涨停池、强势股并落台账；`--probe` 不写库。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler limitpool --date 20261023
  .venv/bin/qstock-scheduler limitpool --probe
  ```

- **关键参数**：`--date` 缺省当日；`--probe` 探同花顺官方数据服务与 `HITHINK_FINANCE_API_KEY`（单次最小请求 `page=1&size=1`，不落库；缺 key/限流/业务错均 `reachable=false` 且 exit 1）；`--start D1 --end D2` 三池区间历史回补（#290，与 `--date`/`--probe` 互斥：逐交易日串行、只补缺的、连续 3 个交易日连接级失败即熔断停轮、可断点续跑，只写 `zt_pool`）。三池（zt/dt/zb）逐池独立成败；守卫按**行**判（#290）：某池当日已有行即跳过上游、不覆盖既有行，三池均有行 = 整日跳过，当日已有 ok 台账行但个别池无行时只补缺失池；请求串行 0.5 秒、限流与网络/5xxx 各有 (1,2,4) 秒 × 3 次有界退避（无 IP 封禁语义，详见 `docs/limitpool-cli.md`）。
- **结果判断**：检查 `status`、各池结果和 `failed_sections`；历史深度有限，不能用本命令承诺补齐 90 日涨停池。
- **详细手册**：[涨停池 CLI](limitpool-cli.md)。

#### `hotpool`：同花顺热榜当日快照（ADR 0025，issue #292）

```bash
# 默认取两个榜单（热股榜 + 飙升榜）：按执行时刻落当日快照
.venv/bin/qstock-scheduler hotpool
# 只取一个榜单
.venv/bin/qstock-scheduler hotpool --list hot
.venv/bin/qstock-scheduler hotpool --list skyrocket
```

- **关键参数**：`--list` 逗号分隔，可选 `hot`（`hot-stock-list` A股热股榜单）/ `skyrocket`（`skyrocket-list` 飙升榜），缺省两者都取。`period=day`、`limit=100` 固定（无分页）。
- **写入语义**：`snap_date` = 执行时刻的上海自然日（非交易日照常落，不是交易日）；按 `(snap_date, list_type)` 整日整榜 DELETE+INSERT 原子替换——**同日重跑覆盖当日快照**、跨日互不覆盖；两榜各自独立成败（成功榜落库、失败榜入 `partial_error`，两榜全败 error），缺 `HITHINK_FINANCE_API_KEY` 或上游 `2003` 为配置错误不写任何行。
- **不覆盖**：`hot-stock-list-history` 日榜回填、`hot-stock-rank-trend`、`period=hour` 小时榜均不落库；`heat` 按上游原串 text 不改数值；台账 section `hot_pool` 的 `trade_date` 列记 `snap_date`（自然日）。
- **详细手册**：[热榜快照 CLI](hot-pool-cli.md)。

### 巡检与质量核验

#### `fundamentals`：基本面透传链路巡检

- **写库**：否，不规格化、不落库，也不需要 `PG_DSN`。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler fundamentals --codes 600519,000001
  ```

- **关键参数**：`--codes` 必填，逗号分隔股票代码。
- **结果判断**：检查整体 `status`、各 section 是否可得，以及逐源 `errors`；单 section 失败应按输出定位，不把透传结果当作落库结果。
- **详细说明**：该命令用于代表股真实拉取和链路健康巡检，不是首次历史回补步骤。

#### `parity`：五核心面总验收对拍与历史连续性检查

- **写库**：否，只读数据库、直取上游并做 THS 页面探测。
- **常用命令**：

  ```bash
  .venv/bin/qstock-scheduler parity --date 20261023
  .venv/bin/qstock-scheduler parity --faces snapshot,indices --limit 20 --date 20261023
  .venv/bin/qstock-scheduler parity --no-probe --date 20261023
  ```

- **关键参数**：`--faces` 选择数据面；`--window` 设置连续性检查的自然日窗口；`--limit` 控制快照/板块抽样；`--no-probe` 跳过 THS 探测。
- **结果判断**：分别查看 `parity_summary` 与 `continuity_summary`。对拍差异、不可对拍和历史断档是验收结果，不都等同于命令执行失败；退出码语义以专项手册为准。
- **详细手册**：[总验收对拍 CLI](parity-cli.md)。
