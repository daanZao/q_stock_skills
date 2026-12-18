# qfq 初始化、续跑与人工刷新 CLI 设计（#209）

> **状态：设计定稿；`qfq-backfill` 与 `qfq-refresh` 均已实现。** 两者分别由 #211、#214 落地；#218/#219 已完成生产导入、追赶和纯读 qfq 切读验收。对外服务、初始化/每日来源与前向事件以 ADR 0021 为统一口径；历史状态只作审计。父 spec：#206；决策：ADR 0021、#222；实测依据：#208 及其研究报告。
>
> **2026-11-22 决策更新：** 全市场 Universe = `stock_list` 中的沪深 A 股，北交所默认排除（ADR 0021 §1.1）；北交所 opt-in 归 #168，不在 #211 实现。`qfq-backfill` 的全市场演练与 #214 解耦；committing 台账改用 `qfq_backfill_commit`；`--end` 当日只在收盘后允许；默认起点从 2005 调整为 2012（2005 保留为全历史扩展）。以下正文已按此更新。
>
> **2026-11-28 #214 开工决策：** 固定历史抽样日为 20150105；用户批准本地重锚对账的 `1E-9` 绝对/相对双容差。生产 refresh 固定 2012 起点，仅测试库允许不超过 183 天的真实短窗；完整 2012 行为用 fake/暂存响应验证。#214 另交付人工生产重置 SQL 与恢复手册，但实现 agent 不执行生产清表；raw 不补历史，清表至回填、切读验收期间停服。
>
> **2026-11-30 #215 可行性评审：** #211 的隔离环境全市场数据经 #217 硬验收后，由 #223 冻结并导出为生产候选产物；#224 完成派生数据验证，#215/#216 再迁移消费者。#218 改为生产导入与有界增量追赶，不再默认执行生产全量 `qfq-backfill`。本文保留 backfill 的现有工具契约，但下述生产初始化示例不再是默认执行路径；#223 根清单尚未达到 `delivery_complete=true` 前不得据此执行生产重置。
>
> **2026-12-03 #225 节流实施：** 正常协议动作统一使用随机 50–888ms，旧固定策略以 `min_ms=max_ms=1500` 表达；已移除外层 Pacer 和请求级强制值，连续 3 个逻辑查询连接失败即熔断。真实短窗探针证据见 `docs/research/2026-12-03-baostock-throttle-smoke-225.md`。当前 #211 下次 resume 必须显式使用 `--migrate-throttle` 记录迁移。
>
> **2026-12-05 #226 混合响应决策：** 通用 `qfq-backfill` 抓取、校验与 resume 保持严格 `adjustflag=2`；仅 #226 的独立暂存导入允许既有响应中的 `2/3` 任意组合原样归档，含 `3` 窗口整窗隔离，不可 qfq 查询或重锚。#226 已实现并完成 `qstock_test_qfq` 的 58 份暂存导入，生产导入与切读未执行。
>
> **2026-12-08 #227/#217 最终验收：** 以每股 `qfq_anchor_date + MAX(created_at)` 从全市场事件超集筛选候选，保留现有事件逻辑并核验原锚定日与当前最后一日；通过则统一推进全股锚，失败则单票完整刷新。#227 已实现且干净库重跑通过，18/18 事件满足现行容差，#223 解除阻塞；生产导入和切读仍分别验收。
>
> **2026-12-09 #223 结果冻结入口：** `direct-export` / `direct-restore` 已实现，按 qfq、申万、zt_pool、参考事实分别冻结结果行与来源/覆盖/哈希证据，替代把本文写前 backup 或弱 `qfq-restore` 当作生产提升路径的做法。固定手册见 `docs/direct-delivery-cli.md`；各数据族实际冻结完成、#218 生产导入与 #219 切读仍分别验收。
>
> **2026-12-11 #218 生产导入追赶完成：** 新增固定 `qfq-catchup` 复用 #217 核心，绑定 #217/#223 证据和生产备份，支持安全 resume 与显式历史缺行补写；`qstock_prod` 已完成四族导入及 20261207–20261211 追赶，pending 为 0。生产派生 `derived-replay` 强制备份和机检/抽样导出，20261126–20261211 共 3,284 行通过。固定手册见 `docs/qfq-catchup-cli.md`、`docs/derived-replay-cli.md`；#219 切读未执行。
>
> **2026-12-12 #219 生产切读验收：** 新增只读 `qfq-cutover-acceptance`，绑定 #223/#218 工件并在只读事务重算派生；`qstock_prod` qfq 13,110,852 行、5,226 股、5,168 只可用、58/58 混合窗口哈希不变、pending 0、raw 仅冻结后。真实 stdio MCP、indicator-tools、SEPA、daily-review、limit-up-analysis 与申万 current/trend 通过；补齐快照 5,582 行和 7 指数 39,437 行历史。派生因 `stock_list` 刷新重放为 3,284 行，新内容哈希 `49e8c7e6…`，manifest 记录 `effective_inputs.stock_list`。手册 `docs/qfq-cutover-acceptance-cli.md`，执行报告 `docs/research/2026-12-12-qfq-production-cutover-219.md`。#234 进一步收口为：active schema 只保留现役 raw/qfq/event/commit 表，`daily` 只做 raw-only 对拍。
>
> **2026-12-15 #235 一次性入口退役：** `qfq-mixed-import`、`qfq-cutover-acceptance` 和顶层 `qfq-acceptance` 均只保留历史工件与审计说明，不再作为现役入口。`qfq-catchup` 保留，内部外层改名 `qfq_catchup_gate.py`；qfq `direct-export` 只兼容既有冻结链，通用备份恢复后追赶归 #250。退役实现由 #235 交付；下文命令示例只作历史审计，不能作为现役调用说明。
>
> **2026-12-16 #250 恢复后追赶实现：** 新增 `qfq-restore-baseline` 只读生成轻量基线，`qfq-catchup` 从基线推导起点并追赶至显式 `end`，支持非空 raw/event、pending/混合隔离、新增股票只处理窗口内数据、历史工件显式迁移及安全 resume。完整契约见 ADR 0021 §1.4，现役命令见 `docs/qfq-catchup-cli.md`；#221 的实际备份恢复与生产全链路验收仍独立进行。
> **2026-12-16 #221 生产恢复保真验收：** `restore-backup` / `restore-verify` 已交付，生产 `qstock_prod` 的实际隔离恢复通过 22 表定义、360 个固定种子抽样哈希和 8 个真实 stdio MCP 查询，上游请求 0，#221 验收完成。恢复库的 #250 基线因 `688121` / `688496` 既有 partial 水位被拒绝，未执行追赶；该门禁不改变恢复保真结论。手册 `docs/restore-acceptance-cli.md`，执行报告 `docs/research/2026-12-16-restore-acceptance-221.md`。

## 1. 适用场景与边界

### 1.1 `qfq-backfill`

用于：

- 按沪深 A 股 Universe（`stock_list` 排除北交所 4/8/9，ADR 0021 §1.1）归档默认 2012 年以来的 qfq 初始化响应；2005 起点为经批准的全历史扩展。纯 `2` 响应进入可用 qfq 读模型，含 `3` 响应原样入库但整窗隔离；
- 在隔离测试库做小样本或全市场演练；
- 从同一运行工件的有效断点续跑；
- 输出覆盖、失败、请求预算和业务哈希证据。

不用于：

- 扩大 raw 历史范围或恢复第二套价格服务；
- 扩大既定 Universe、自动纳入退市股票；
- 北交所数据；默认 Universe 排除 4/8/9，BSE opt-in 归 #168，本票不实现；
- 每日事件重锚、抽样对账或 pending 补偿；
- 生产切读、旧表删除或硬验收；
- 在断点缺失、响应不完整或数据库状态不明时自动重新采集。

### 1.2 `qfq-refresh`

用于人工判断后，对一只明确指定的股票重新抓取默认 2012 年（或经批准的 2005 全历史）至截止日的完整上游 qfq，恢复统一上游版本并清除该股票全部 pending。典型原因包括长期 pending、抽样超差、事件关系无法证明或操作者决定回到上游原值。多票恢复必须拆成多次独立人工决定和独立工件，不能批量放大。只有完整纯 `2` 响应才能恢复并解除混合响应隔离；含 `3` 响应保留旧版本和原隔离状态。

不用于：

- 全市场初始化；
- 根据 pending 年龄、数量或超差自动触发；
- 只刷新事件邻域或只改 `adjustment_status`；
- 绕过生产确认、备份或恢复预检。

### 1.3 共同数据语义

- 唯一上游为 baostock `query_history_k_data_plus()`，frequency=d、adjustflag=2；不切换替代源。该参数是请求口径，不保证响应逐行都是 `2`。
- 通用 backfill 仍只接受全 `2` 响应；只有 #226 的独立暂存导入接受并原样保存既有响应中的 `adjustflag=2/3` 任意组合，包括全 `3`、交错和 raw 后缀，非法 flag 仍拒绝。窗口内出现任一 `3` 即整窗隔离，不得只过滤 `3` 后使用其余 `2` 行。
- 初始化和刷新只请求 qfq，不额外请求 raw 或因子。每日 raw_identity、fore-only 事件重锚和抽样对账属于其他任务；刷新仍只接受纯 `2` 完整响应用于恢复。
- backAdjustFactor/adjustFacto(r) 不参与初始化、刷新、计算或 pending 门禁。
- 上游字段固定为 date/code/OHLC/preclose/volume/amount/adjustflag/turn/tradestatus/pctChg/isST。
- 库内 date 使用 `yyyymmdd`，amount 由元转万元，volume 为股；价格使用 Decimal/numeric，保留上游 qfq 的 10 位精度，不经二进制 float 中转。
- 空字符串按上游空值保存，不以 0 填充 volume、amount、turn、pctChg 或其他字段。
- 业务键为 `(stock_code, trade_date)`。初始化响应行均为 `source='baostock'`、`value_origin='upstream_qfq'`、`adjustment_status=NULL`；这里的 `upstream_qfq` 只表示来自 qfq 初始化请求。纯 `2` 响应的 `qfq_anchor_date` 取实际最大交易日，而不是命令运行日或统一请求的 end；候选事件核验通过或单票刷新成功后，全股统一推进到事件日，无事件新增行继承当前锚。混合响应整窗所有行的 `qfq_anchor_date=NULL`。
- 这两条命令只修改 `stock_daily_qfq`、`qfq_backfill_commit` 及必要的采集台账；内部 raw 与前向事件审计不被初始化或刷新改写。
- 默认 Universe 为 `stock_list` 中的沪深 A 股；北交所 4/8/9 默认排除并在 manifest/summary 记 excluded，不计 failed（ADR 0021 §1.1）。

## 2. 命令与参数

### 2.1 新建初始化运行

```bash
# 生产全市场形态；仅表示接口设计，执行仍须通过第 8 节全部门禁
PG_DSN=... QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true \
  qstock-scheduler qfq-backfill --all \
  --start 20120101 --end 20261120 \
  --max-runtime-seconds 7200 \
  --report-dir files/qfq-backfill_20120101_20261120

# 隔离测试库小样本
PG_DSN=postgresql://localhost/qstock_test \
  qstock-scheduler qfq-backfill \
  --codes 600519,000001 --start 20120101 --end 20261120 \
  --report-dir files/qfq-backfill-smoke

# 隔离测试库全市场演练（专用库，不与 pytest 共用；不需要生产开关）
PG_DSN=postgresql://localhost/qstock_test_qfq \
  qstock-scheduler qfq-backfill --all \
  --start 20120101 --end 20261120 \
  --report-dir files/qfq-backfill-drill
```

| 参数 | 语义 |
| --- | --- |
| `--all` | 使用当前 `stock_list` 的沪深 A 股 Universe，排除北交所 4/8/9（ADR 0021 §1.1）；与 `--codes` 互斥。生产初始化必须显式使用该参数。允许指向 `qstock_test*` 做全市场演练，不需要生产开关；生产开关按目标库判定 |
| `--codes A,B` | 显式股票子集，仅允许 `qstock_test*`；代码排序去重后固定进 manifest；4/8/9 默认拒绝并记 `unsupported`（北交所归 #168） |
| `--start D` | 默认 20120101；生产另允许 20050101（全历史扩展）；其他起点只允许隔离测试 |
| `--end D` | 必填；一次运行的固定数据截止日，不随执行时间前移。当日仅在收盘后（15:00 后）允许；收盘前拒绝。上游当日未就绪时按空/缺数据处理，不额外探测 |
| `--report-dir PATH` | 运行工件目录；新建运行时目录必须不存在或为空。缺省 `files/qfq-backfill_<start>_<end>` |
| `--throttle SECONDS` | 显式固定协议间隔，缺省使用 `ThrottlePolicy` 随机 50–888ms；login/query/page/logout 统一由 `BaostockApi` 执行，不再叠加外层 Pacer |
| `--max-runtime-seconds N` | 生产必填；到期后不再开始新股票，完成当前请求/事务并安全退出，可用 resume 继续 |
| `--limit N` | 可选测试限制，仅允许 `qstock_test*`；结果恒为 limited/partial，不得用于生产完成声明 |
| `--backup-dir PATH` | 写前逻辑备份目录（gzip JSON 行快照 + 每票哈希）；生产初始化/resume 必填，测试可选 |

新建运行必须显式选择 `--all` 或 `--codes`，没有隐式全市场默认。`--force` 故意不提供：确需重新采集时使用新工件目录并重新完成预检，不能绕过断点冲突。`--include-bse` 是保留的显式 opt-in：本票不实现 BSE 数据路径（baostock 不支持，#168 待核实）；默认不得静默纳入北交所。

### 2.2 初始化续跑

```bash
PG_DSN=... qstock-scheduler qfq-backfill \
  --resume --report-dir files/qfq-backfill_20120101_20261120
```

`--resume` 从 manifest 读取命令类型、Universe、窗口、字段、节流、备份位置和生产参数，只能配 `--report-dir`；不得同时传入 `--all/--codes/--start/--end/--limit/--throttle/--backup-dir` 改写运行。当前 #211 另允许显式 `--migrate-throttle`，把旧固定策略及新随机策略追加到 `throttle_history` 后 resume，其他旧 manifest 不静默迁移。目标数据库的 `db_identity` 必须与 manifest 精确一致；任何不一致均零上游、零写入退出。

### 2.2.1 混合响应暂存导入（历史 #226；#235 已退役）

> 本节只解释既有 58 份暂存及其历史工件。`qfq-mixed-import` 不再作为现役入口；`direct-export` 仅保留读取其历史 manifest 的来源兼容。

```bash
PG_DSN=postgresql://localhost/qstock_test_qfq \
.venv/bin/qstock-scheduler qfq-mixed-import \
  --source-report ".venv/bin/files/qfq-backfill-full-20120101_‘20261201‘" \
  --report-dir files/qfq-mixed-import-20120101_20261201 \
  --backup-dir files/qfq-mixed-import-20120101_20261201-backup
```

- 使用独立固定 CLI 和新报告目录，复用来源运行中已经完整暂存的混合响应；来源 manifest、`db_identity`、窗口、响应哈希和目标库必须一致，全程零新增 baostock 请求。读取 `response.json.gz`，对既有未压缩 `response.json` 只读兼容且不改写来源文件。
- #211 本次只导入 failures 中 58 只 `invalid_response` 股票，不重抓 retry9 已完成的 9 只，不导入截止日后上市的 `688845` 空响应。来源 summary/failures/state 保持原样。
- 新运行写自己的 run_id、manifest、响应与业务哈希、逐票事务和提交台账；重复执行幂等，失败保留旧版本，不留下半段单票历史。
- CLI 输出混合响应股票数、`adjustflag=3/2` 行数及“入库不代表 qfq 可用”。完成只表示 58 份响应归档，不解除任何整窗隔离。

### 2.3 人工刷新

```bash
# 生产形态；code 和 reason 都是显式人工决定
PG_DSN=... QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true \
  qstock-scheduler qfq-refresh \
  --code 600519 --end 20261120 \
  --reason "事件对账异常，人工决定恢复上游 qfq" \
  --max-runtime-seconds 600 \
  --report-dir files/qfq-refresh-20261120T120000Z

# 隔离测试库；测试 start 只允许短窗真实验证
PG_DSN=postgresql://localhost/qstock_test \
  qstock-scheduler qfq-refresh \
  --code 600519 --start 20260601 --end 20261120 --reason test \
  --report-dir files/qfq-refresh-smoke

# 同一刷新运行续跑
PG_DSN=... qstock-scheduler qfq-refresh \
  --resume --report-dir files/qfq-refresh-20261120T120000Z
```

| 参数 | 语义 |
| --- | --- |
| `--code A` | 新建 refresh 必填且只接受一个股票代码；无 `--all/--codes`，不允许批量或隐式扩到全市场 |
| `--end D` | 必填，且不得早于目标股票库内当前最大交易日，防止旧截止日覆盖较新事实 |
| `--reason TEXT` | 生产必填并写 manifest/summary；记录人工触发原因 |
| `--start` | 生产不提供，refresh 固定从 20120101 起（经批准的全历史扩展为 20050101）；仅 `qstock_test*` 可显式指定测试起点，真实上游窗口不得超过 183 个自然日，不得借此声称完成 2012 全历史 refresh |
| 其余参数 | report-dir/throttle/max-runtime/resume 与 backfill 同义 |

## 3. 单票处理协议

每只股票依次经过以下状态，状态持久化到该股票工件：

```text
pending → fetching → fetched_valid → committing → committed
                   ↘ fetch_failed       ↘ commit_failed
```

1. **冻结身份**：将股票代码、窗口、字段和 Universe 项写入 manifest；运行中不刷新股票清单。
2. **完整抓取**：一次逻辑查询展开全部分页。原始 fields/rows、页数、每页行数、终止页信息、请求耗时和错误写入暂存文件，文件以临时名写入后原子 rename。
3. **响应校验**：至少验证：
   - fields 与请求完全一致，每行 code 等于请求代码，通用 backfill 的 `adjustflag` 仍必须全为 `2`；
   - 日期在窗口内、业务键无重复、顺序可规范化，行数与分页记录一致；
   - 仅 #226 独立暂存导入允许 `2/3` 并原样保留；任一行为 `3` 即将该股票整个窗口标为混合响应隔离，包括全 `3`、交错和 raw 后缀，不得只过滤 `3` 行后提交其余 `2` 行；
   - 价格、数量和金额可按规定 Decimal 规则解析，空值保持空值；
   - 成功空响应不视为可提交的完整历史，进入失败/待归因清单；
   - 终止页行数、页码推进和错误码能够证明翻页正常结束。若最后满页无法区分“正常结束”和客户端静默截断，则标 `completeness_unverified`，不得提交。
4. **提交前冲突检查**：若库内该股票最新日期晚于 end，或**同一窗口**已存在不属于本运行的较新业务版本，停止该股票并报告 `window_behind_data` / `commit_conflict`，不得覆盖；不同窗口按各自窗口替换，窗口外行保留。
5. **单事务替换**：进入 committing 前持久化写前业务哈希和暂存目标哈希。在与事件管线共用的每股数据库咨询锁（`qfq_stock_lock`，见 §5）下，删除该股票 `[start,end]` 的旧行并批量插入暂存行，透传每行 `adjustflag=2/3`；窗口外行不动。纯 `2` 响应沿用原锚日期规则，混合响应整窗所有行 `qfq_anchor_date=NULL`、`adjustment_status=NULL`。refresh 只接受纯 `2` 响应，并在同一事务中清除该股票所有 qfq pending，但不删除前向因子审计事实。事务内回读行数、首末日期和业务哈希，与暂存结果一致后以本运行的 `run_id + stock_code` 写 `qfq_backfill_commit`（与业务行同事务），再提交；不一致则整个事务回滚。`collection_log` 另记一条 append-only 审计行，不承担断点判据。
6. **提交后确认**：只读复核已提交业务哈希、行数和首末日期，全部一致才写 committed 标记。若数据库已提交但本地确认失败，保留 committing 状态供 resume 只读核验，不得自动重抓或重复提交。
7. **汇总**：单票失败不破坏其他已提交股票；最终只要有失败、跳过、limited、预算停止或运行时停止，整体就不是 ok。

## 4. 断点、幂等与崩溃恢复

### 4.1 manifest 是运行身份

新建运行首先写 `manifest.json`，至少包含：

- schema_version=2（旧 schema_version=1 只允许按旧固定策略 resume）、issue、command、run_id、创建时间；
- 目标数据库标识 `db_identity`：`sha256(current_database() | coalesce(inet_server_addr()::text,'local') | inet_server_port())`，不保存完整 DSN、密码或 token；resume 必须精确匹配；
- start/end、排序后的 codes、Universe 数量与 SHA256；
- fields、adjustflag、throttle_policy（algorithm/min_ms/max_ms/seed）、throttle_history、max-runtime、生产开关是否启用；
- 实现版本、响应规范化版本和业务哈希算法版本。

resume 只允许 manifest 完全匹配。Universe 变化不影响旧运行；新上市或新增代码属于新运行。

### 4.2 恢复矩阵

下文的“台账”指 `qfq_backfill_commit`，不是 append-only 的 `collection_log`。

| 中断位置 | 数据库应有状态 | resume 行为 | 上游请求 |
| --- | --- | --- | --- |
| fetching，尚无有效暂存 | 旧版本不变 | 重新请求该股票 | 会增加，并明确计数 |
| fetched_valid，尚未提交 | 旧版本不变 | 校验暂存哈希后直接提交 | 0 |
| 提交事务失败 | 旧版本完整保留 | 使用原暂存重试提交 | 0 |
| committing 硬崩溃，本 run_id/code 台账存在且库匹配目标哈希 | 事务已提交，仅本地标记缺失 | 只读复核行数、首末日期后补 committed 标记 | 0 |
| committing 硬崩溃，本 run_id/code 台账不存在且库匹配写前哈希（含写前=目标） | 事务未提交，旧版本完整保留；内容幂等时台账也未提交 | 使用原暂存重试提交，同事务只写一次本 run_id/code 台账 | 0 |
| 其他 committing 形态：有台账但不匹配目标、无台账但仅匹配目标、或两者均不匹配 | 状态不明；哈希相同也不能单独证明提交 | 停止该股票，返回 `checkpoint_conflict`，人工核对 | 0，禁止自动重抓 |
| 已 committed | 已完成 | 跳过 | 0 |
| 暂存损坏、哈希不符或 manifest 不兼容 | 不依赖该暂存 | 停止并保留现场 | 0，禁止静默重抓 |
| 日预算耗尽 | 已提交股票保留 | 次日按同一 manifest 续跑 | 本轮停止新请求 |
| 运行时上限到达 | 当前事务完成后退出 | 同 manifest 续跑剩余股票 | 不再开始新股票 |

因此“已提交但本地工件写失败”必须返回 `partial_error`、`committed=true`，不能按未提交处理。缺断点、断点冲突和响应不完整均不得转化为自动重新采集。

### 4.3 幂等定义

- 同一暂存响应重复提交，窗口内业务行和业务哈希相同，不产生重复键。
- 同一运行 resume 不重复抓取有效暂存，不重复清除或叠加 pending 状态。
- 不同运行即使窗口相同，也不复用彼此暂存；数据库冲突检查负责防止旧窗口覆盖新事实。
- collection_log 是追加审计，`qfq_backfill_commit` 是断点判据；重复补写 committed 工件不得伪造第二次上游成功。

## 5. 请求、锁与进度纪律

- CLI 首次实际抓取时自动 acquire 当前实例租约，整个运行复用单会话，正常或异常结束均 finally close/release；不使用独立三段式锁流程。
- 锁冲突返回 `baostock_locked`，不重试、不换源、不 force。只有人工确认持有进程终止后才可按既有租约手册清理 stale。
- 每股数据库咨询锁：`qfq_stock_lock(conn, code)`，key = 固定 namespace + `hashtext('qfq_stock:'||code)`；与 #212/#213 事件管线共用，#211 先实现。#213 追加与补偿使用该 key 的会话级锁覆盖整轮，逐事件写库仍使用事务级锁，防止并发越过旧 pending。
- 混合响应隔离：窗口内任一 `adjustflag=3` 时，`query_daily_qfq` 整窗拒绝并明确报告 `mixed_adjustflag`，不得返回其中的 `2` 行或伪装成普通空数据；事件重锚同样整窗拒绝。该状态不是 `reanchor_pending`，不进入自动补偿，只能由可信纯 `2` 数据整窗替换解除。当前不新增混合响应公共查询入口。
- 全程串行；login/query/page/logout 由 `BaostockApi` 统一执行随机 50–888ms 的 `ThrottlePolicy`，固定旧策略以 min=max 表达，不再叠加外层 Pacer。异常重试仍固定 1.5 秒。协议计数包括 login/logout/query/page，45,000 警告、50,000 停止。
- 同一命令连续 3 个逻辑查询最终以连接类错误失败即熔断，收到响应重置，人工 resume 重置；`stopped=upstream_unreachable`、partial_error 和剩余清单写工件。50–888ms 为用户接受的待验证默认值，不写成上游 SLA。
- #208 的正式样本只代表 20 只股票：单票 qfq 平均 2.2 页、13.527 秒，最大 25.183 秒。它只能用于预检估算，不能写成全市场工期或长期 TPS。
- 生产不得与 morning/close/daily、另一回填/refresh 或其他 baostock 数据进程并发。数据库层面使用全局命令锁防止两个回填交错，并使用每股锁与事件管线互斥。
- 日志写 stderr，stdout 只输出最终 JSON。每 50 只或 60 秒（先到者）输出进度：完成/失败/剩余、当前股票、协议动作、预算和预计断点。
- `10001011` 等致命错误按既有契约零重试；普通瞬时错误只使用 BaostockApi 已有重试，不在 CLI 再叠加隐藏重试循环。

### 5.1 统一锚核验与单票恢复（#227/#217，干净库验收通过）

- qfq 请求的行情截止日只过滤返回行，不限制上游已经应用的除权事件；初始化 `qfq_anchor_date` 和本地事件表为空均不能单独证明事件版本。
- 对当前 `qfq_anchor_date` 所属全部行取 `MAX(created_at)`。先取得较大日期范围的全市场事件超集，再按 `anchor < event_date <= MAX(created_at)` 筛选候选，`created_at` 转东八区日期，不为每只股票逐日补抓事件。
- 保留现有每日事件逻辑，候选事件按日期升序处理。每轮保存原锚日期，处理后以当前事件点的 qfq/raw 核验原锚定日与当前最后一日，重合时去重，按现行双容差判定。
- 两日都正确则不再次改价，全股统一推进 `qfq_anchor_date` 到事件日；任一日不正确则单票完整 `qfq-refresh` 至事件日，成功后统一全股锚，失败保留旧版本并写 `reanchor_pending`。无事件新增行继承当前统一锚，混合窗口仍整窗隔离。
- #227/#217 的干净库重跑已通过；#218 的生产追赶仍需独立预检、人工确认和执行，不随本次验收自动授权。

### 5.2 事件抽样对账（#214）

- 对账嵌入事件处理，不新增独立对账 CLI，不修改 raw 或前向事件审计，也不自动调用 `qfq-refresh`。
- 每个事件股票抽取最早存储日、事件前一交易日和固定历史日 `20150105`，与上游最新 qfq 比较 OHLC/preclose；样本重合去重。固定日早于上市日、非交易日等无适用样本时记 `not_applicable`，不漂移到邻近日；上游失败记 `unverified`，不得当作通过。
- 直接 `raw×foreAdjustFactor` 使用 Decimal 精确等值；本地逐事件重锚结果与上游 qfq 使用 2026-11-28 用户批准的双容差：绝对误差不超过 `1E-9` 元且相对误差不超过 `1E-9`。超差记 `mismatch`；代码和测试引用 #208 报告与本次批准，不借用旧 #158/#165 验收阈值。
- 每个事件运行写 `files/qfq-reconcile_<event_date>/<code>.json`，至少包含 stock_code、event_date、samples（sample_date/sample_kind/local/upstream/abs_error/relative_error）、status、error、样本报告与容差版本。工件原子写入；`unverified` 和 `mismatch` 不得汇总成 passed，`not_applicable` 不得计入已通过样本数。

## 6. 工件

```text
manifest.json
preflight.json
progress.jsonl
requests.jsonl
stocks/<code>/response.json.gz
stocks/<code>/validation.json
stocks/<code>/commit.json
failures.csv
stock_hashes.csv
summary.json
postflight.json           # 真实导入后的覆盖、哈希、查询与测试证据
backup/                 # 生产写前的备份及恢复工件
```

| 工件 | 必需内容 |
| --- | --- |
| preflight.json | 目标库、窗口、各相关表现有最大日期、Universe、预计各状态断点数、请求估算、写入表、运行时上限、备份/恢复位置及检查结果 |
| requests.jsonl | 每条逻辑查询的股票、窗口、pages、protocol_actions、budget_before/after、duration、outcome；不保存 token 或 DSN |
| actions.jsonl | 正常协议动作序号、action、实际 wait_s 和记录时间，供随机策略与熔断审计；不要求 resume 后 RNG 序列逐项一致 |
| response.json.gz | 上游 fields/原始字符串行、分页与校验元数据；不保存 token、密码或完整 DSN |
| validation.json | 规范化行数、首末日期、空值统计、响应 SHA256、业务 SHA256、完整性证明或失败原因 |
| commit.json | committing/committed 状态、写前/暂存目标/实际业务哈希、事务前后行数、实际 anchor、pending 清除数、提交时间和台账 id |
| failures.csv | 股票、阶段、error_kind、错误、可否 resume、是否已提交、下一动作 |
| stock_hashes.csv | 每票规范化业务行数、首末日期和 SHA256，不含运行时间戳 |
| summary.json | 全部计数、状态、stage、请求/页数/预算、耗时、universe/selected/excluded/skip/failed/committed、混合响应股票数、raw/qfq 行数、工件路径和剩余风险；明确归档不等于 qfq 可用 |
| postflight.json | 真实导入后的最终股票/行数、既有股票哈希差异、混合隔离查询、备份内容、真实暂存复检与测试结果 |

所有工件原子写入。summary 必须区分 `universe/selected/excluded/fetched/committed/skipped/failed/limited`，并分别记录 `logical_queries`、`pages`、`protocol_actions`、`budget_before/after`。不能用已选股票数代替已提交数。

## 7. 输出与退出码

- `status='ok', stage='ingested'`：backfill 选定股票的完整响应全部提交（universe 中排除的北交所项不计入 selected，单独记 excluded）；只表示响应归档完成，不表示全部为可用 qfq。含 `3` 窗口单独说明数量与 raw/qfq 行数，并保持整窗隔离。
- `status='ok', stage='restored'`：refresh 的目标股票已恢复为上游版本并清除 pending。
- `status='partial_error'`：部分提交、存在失败/limited/运行时或预算停止；summary 必须给剩余代码。
- `status='error'`：预检失败、manifest/断点冲突、致命上游或清理失败，未形成可接受完整运行。
- 退出码：0=上述两种 ok；1=预检/执行/partial/cleanup 失败；2=参数错误。
- 两种 ok 都不输出 `verified`、“数据可以使用”或“已切读”。历史 #217/#223/#218/#219 分别承担硬验收、直接数据冻结导出、生产导入追赶和生产切读；派生结果验证由 #224 承担。#235 退役三个一次性顶层命令后，这些历史工件只作审计，不作为要求重新执行退役命令的现役门禁。

## 8. 操作手册

### 8.1 测试库演练（#211/#214 实现后）

前置：schema 已由 #210 建立，PG_DSN 明确指向独立的 `qstock_test*` 验收库，不与 pytest 的 `qstock_test` 或其他触库命令并发。

1. 用 600519、000001 跑小窗口 backfill，检查字段、10 位价格、amount 万元、volume 股和实际 anchor。
2. 对同一运行执行 resume，验证 fetched_valid 暂存可直接提交、committed 股票跳过，有效暂存的上游请求为 0；另用新目录独立验证重复提交的幂等结果，不复用其他运行暂存。
3. 分别模拟 fetching、fetched_valid、committing、committed 后中断，按恢复矩阵核对；committing 必须覆盖写前=目标且有/无本 run_id/code 台账的分支。制造哈希或台账不一致时必须停止且零重抓。
4. 制造分页失败、成功空响应、重复键、最后满页完整性不明和 end 落后库内数据，均不得提交半段或回退历史。
5. 制造预算停止和 max-runtime 停止，确认当前事务完整、release 正常、resume 可继续。
6. 给测试股票制造 pending 后执行 refresh，用 fake/既有暂存响应确认完整 2012（或经批准的 2005 全历史）整窗替换、upstream_qfq、统一 anchor 和 pending 清除；raw/前向因子审计不变。真实上游 CLI 仅在 `qstock_test*` 跑单票、不超过 183 个自然日的短窗，不能据此宣称真实 2012 全历史 refresh 已完成。
7. 对账覆盖三类抽样、20150105 缺样/重合、精确等值、`1E-9` 双容差、unverified/mismatch 工件和零自动 refresh；生产重置 SQL 只在 `qstock_test*` 演练清空、恢复及行数/日期/哈希/pending 一致性，不执行生产清表。#227 候选 mismatch 的内部恢复可使用显式 `allow_full_history_test=True` 在 `qstock_test*` 执行完整 2012 窗口，必须有独立备份、串行执行；普通 refresh CLI 和 #214 的 183 天真实窗口限制不变。
8. 全市场测试库演练与 #214 解耦：本票先完成小样本、崩溃矩阵和恢复工件测试；全市场演练按独立窗口执行（`qstock_test_qfq`，不与 pytest 共用），不等待 #214。若 #214 改动共用机件，按 manifest 对受影响股票做有界重跑，不重跑全市场。

### 8.2 生产执行前预检

操作者必须把下列结果写进 preflight 和执行记录，任一项不符即停止：

| 项目 | 必须明确的内容 |
| --- | --- |
| 目标库 | PG_DSN 指向的数据库名与预期一致；生产开关仅在本次人工批准后设置 |
| 命令与窗口 | backfill --all + 20120101（或经批准的 20050101），或 refresh 明确单一 code + 同起点；end 固定且不落后现有事实 |
| 当前水位 | stock_daily_qfq 当前最大日期；refresh 还须逐票最大日期和 pending 数 |
| 断点 | pending/fetched_valid/committing/committed/failed 的数量与代码，`qfq_backfill_commit` 的 run_id/code，是否存在 checkpoint_conflict |
| 上游请求 | 剩余逻辑查询数、login/logout 下界、按 #208 样本估算的页数区间、当日剩余预算；估算不得冒充实测保证 |
| 写入表 | 仅 stock_daily_qfq、qfq_backfill_commit 及必要 collection_log；stock_daily_raw 和 stock_qfq_event 不写 |
| 耗时上限 | max-runtime-seconds、预计单轮股票数、超时后的停止和续跑方式 |
| 备份恢复 | stock_daily_qfq 写前备份、refresh 逐票备份、恢复工件路径和恢复核验方法 |
| 并发与租约 | morning/close/daily/其他 baostock 作业已停止或错开；当前无活动租约冲突 |
| 验收边界 | 本命令只完成数据处理；历史 #217 硬验收与 #219 切读只作审计，不得要求重新执行 #235 退役命令 |

生产预检本身只读。备份完成、恢复路径验证、操作者确认之后才允许第一次上游请求和第一次写库。

### 8.3 生产执行与结束

1. 保存命令、manifest、preflight 和备份位置；确认报告目录未被其他运行占用。
2. 启动固定命令，监视 stderr 进度和日预算；达到 45,000 警告线或运行时上限时安全停止新股票并记录原因，达到 50,000 时由预算门禁强制停止，均不得强行继续。
3. 结束后保存 stdout 最终 JSON，检查 committed/selected、失败清单、预算和 cleanup。
4. partial_error 时先按恢复矩阵分类；不得直接重跑全市场，不得删除报告目录重新开始。历史混合响应的暂存导入见 §2.2.1；#235 退役后不得通过反复 resume、手改原 summary 或历史 manifest 兼容重新提供导入服务。
5. backfill/refresh 成功后另做覆盖、业务哈希与人工复核。历史 #217/#223/#219 工件只作审计；两者都不是生产切读，既有 #223 冻结导出也不等于新的生产导入授权。

## 9. 备份与回滚

- 生产 backfill 在第一次写入前用逻辑备份（gzip JSON：列名 + 行值 + 每票业务哈希 + 计数）保存 `stock_daily_qfq`；环境有 `pg_dump` 时可另存物理备份，但恢复核验仍以行数/首末日期/每票业务哈希为准。refresh 另保存每只股票写前完整业务行和哈希。测试演练在 `qstock_test_qfq` 用小样本验证备份/恢复，不跑整表、不碰生产。collection_log 保留为审计，不因业务回滚而删除历史日志。
- 回滚只恢复本命令写入的 qfq 业务版本，不触碰 raw 或前向事件审计，也不通过重抓上游“回滚”。
- 单票事务提交前失败由数据库自动回滚；已提交股票需要回滚时，停止相关 qfq 写入方，核对 manifest/run_id/业务哈希后使用该运行生成的恢复工件。
- 恢复后逐票比较行数、首末日期、业务哈希、来源、anchor 和 pending 快照；不一致则保持停止并报告，不能继续 backfill/refresh。
- 若数据库已提交而工件失败，先按实际数据库状态补记，再决定恢复；禁止以“本地没有 committed 文件”为理由重复删除或重抓。
- 具体备份/恢复脚本由 #211/#214 随实现交付并演练；本设计票不徒手执行任何数据库操作。

### 9.1 恢复命令

```bash
# 只校验备份与库内行数/哈希，不写库
qstock-scheduler qfq-restore --backup files/qfq-backfill_20120101_20261119/backup --dry-run

# 恢复该备份覆盖的股票（生产需 QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true）
qstock-scheduler qfq-restore --backup files/qfq-backfill_20120101_20261119/backup
```

`--backup` 可以是备份目录（目录内必须恰好一个 `qfq_backup_*.json.gz`）或该
`.json.gz` 文件。恢复按备份的股票整体替换 `stock_daily_qfq`，并核验行数、
首末日期和每票业务哈希；核验失败整体回滚。`--dry-run` 只做同一套校验。
恢复只动 qfq 表，不触碰 raw 或前向事件审计，也不重抓上游。

### 9.2 人工生产重置 SQL（#214，仅交付工件）

完整手册：`docs/qfq-production-reset.md`。

- #214 交付固定 SQL、适用场景、预检、备份恢复和清后核验手册；实现 agent 不执行生产清表。SQL 只在 `qstock_test*` 做清空与恢复演练，生产执行由操作者在 #218 前独立确认。
- 执行前停止相关服务和写入方，记录两表行数/首末日期、qfq pending、提交台账数量和备份路径。raw 使用 `pg_dump` 形成可恢复工件；qfq 复用 `backup_qfq()` 的逻辑备份与 `qfq-restore` 核验；提交台账先单独导出。
- SQL 在单事务中显式 `TRUNCATE stock_daily_raw, stock_daily_qfq, qfq_backfill_commit`，不使用 `CASCADE`。保留 `stock_qfq_event`、`collection_log` 等现役审计；旧 manifest/resume 不得复用，生产导入必须使用 #223 新冻结的交付工件和独立审计。
- 清表后 `stock_daily_qfq` 无数据即不提供服务，停服持续到 #218 导入/追赶和 #219 切读验收完成，不启用第二套价格服务。这是操作规约，不实现全局空表检测。
- 重置后不补冻结截止日前 raw，也不从 qfq 反推。#218 导入 #223 的默认 2012 qfq 产物后，只追赶 `(冻结截止日, 恢复目标日]` 的权威 raw 与事件并持续积累；无事件行用 `raw_identity` 并继承当前统一锚，有事件股票保留现有逻辑并按 #227 筛选候选、双日核验，通过统一推进全股锚，失败则单票完整刷新。清表造成的零 pending 在导入和追赶验收前不代表健康；#227/#217 的干净库重跑已通过；生产追赶仍由 #218 独立预检、人工确认和执行，不随本次验收自动授权。
- 清后核验目标表为零、schema 保留、未授权表计数不变；恢复演练要求 raw/qfq/提交台账的行数、日期、哈希及 qfq pending 快照与备份一致。生产重置不是 backfill/refresh 的默认前置步骤，常规逐票事务替换保持不变。

## 10. 非目标与后续归属

- #210：qfq/raw 表和单票 walking skeleton，是本设计的 schema 前置。
- #211：实现 backfill、resume、工件、备份恢复和全市场测试库演练；全市场演练与 #214 解耦，北交所 opt-in 归 #168。最终收尾依赖 #226 的混合响应归档与 58 只暂存导入。
- #226：不改通用 backfill，实现独立暂存导入的 `adjustflag=2/3` 原样归档、含 `3` 窗口整窗查询/重锚隔离及 58 份暂存零上游导入；不接其他源，不执行生产。
- #212/#213：fore-only 每日事件与 pending；不得复用 backfill 作为每日重锚替代。#227 保留其现有事件逻辑，增加 `anchor + MAX(created_at)` 候选筛选、双日核验、统一全股锚和失败单票刷新，未实施前不得继续 #217 的真实增量追赶。
- #214：实现 refresh、抽样对账、容差报告和人工恢复闭环；交付生产重置 SQL/备份恢复手册但不执行生产清表，不补历史 raw，不实现空表停服代码。
- #217：历史复权核心硬验收，输出是否允许当次冻结导出；顶层命令由 #235 退役，报告继续作为历史证据。
- #223：历史冻结并导出直接接口数据交付产物；回填后的结果导出不同于本设计现有的写前 backup。#235 后 qfq 导出只兼容既有冻结链，不为新数据生成冻结交付。
- #224：在冻结输入上完成派生代码/测试、连续窗口完整运行、全量机检与抽样验证。
- #215/#216：派生验证后迁移内部消费者与 skills；对外日线只用纯读 `query_daily_qfq`，raw 仅内部使用。申万当日只读 current、历史只读 trend，缺失均披露，自算仅研究/诊断并待 #228 对齐。
- #220/#230：对外日线只保留 `query_daily_qfq`；#234 将内部实现和 active schema 收口到 raw/qfq/event/commit，`daily` 只做 raw-only 对拍；#235 退役 `qfq-mixed-import`、`qfq-cutover-acceptance` 和顶层 `qfq-acceptance`，保留 catchup 增量核心。
- #250：已交付恢复成功后的通用有界追赶；`qfq-restore-baseline` 只读生成轻量 `restore-baseline.json`，`qfq-catchup` 从基线日 `T+1` 追赶至显式 `end`，支持非空 raw/event、pending、混合隔离、新增股票窗口内增补及安全 resume。#217/#223 历史证据经显式迁移进入新基线，旧固定参数已停用，不保留双套门禁。#250 不执行来源备份的恢复；实际备份、恢复、三级恢复保真检查与生产全链路归 #221。#253 增补 `verified_commit_lag` 有界例外：提交台账与当前窗口业务哈希互证才允许基线通过，例外清单纳入复验，仍不宣称历史覆盖完整。
- #218/#219：生产导入追赶、生产切读分别验收；#218 的操作者执行生产重置并导入 #223 的 2012 qfq 产物，再追赶冻结后缺口；#219 已验收对外只有 qfq、内部 raw 不覆盖冻结截止日前历史且停服期间不回退 legacy，真实消费与数据库快照见 `docs/research/2026-12-12-qfq-production-cutover-219.md`。
- #205：close/morning 调度职责独立澄清。本设计不迁移、新增或删除任何调度入口。

## 11. 公共契约退役清单（#220）

这是 breaking change：外部 agent 的个股日线读取必须改用纯读 `query_daily_qfq`，不得再传 `adj`、依赖查询自愈或经 MCP 补数。缺口、pending 和混合隔离按响应披露处理；采集、追赶和修复只走内部 CLI/运维入口。

- 对外个股日线只有 MCP `query_daily_qfq`，不接受 `adj`，不触发查询自愈或 MCP 补数；内部 CLI `daily --check` 只做 raw-only 对拍。
- coverage 只保留 `qfq` 与内部 raw（`adj=none`）两种独立覆盖口径，不共享 pending 或隔离结论。
- 保留内部 `stock_daily_raw` 读取、qfq 追加/重锚、coverage 和 CLI 运维路径；active schema 只创建现役 raw/qfq/event/commit 表，生产备份/恢复归 #221。
- 本仓库四个 skill 与 indicator-tools 已由 #216 改用 `query_daily_qfq`。可见的 `q_stock_analysis` 仓库未发现这三个 MCP 工具的调用；其中 `SKILLProject/skills/stock-data/scripts/fetch_daily.py` 等是独立同名脚本，不经过本 MCP server，不属于本次退役或迁移范围。
- 未发现的其他外部调用方应按上述 breaking-change 口径自行排查；本票不修改独立仓库的同名本地脚本。
