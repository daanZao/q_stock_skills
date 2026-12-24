# 本机既有历史 raw / 复权因子与备份库零上游盘点（含旧库 `qstock`/`qstock2` 与本地 dump）

- 关联票：`daanZao/q_stock_skills` issue **#410**（Wayfinder 地图 #394 子票；承接 #397 §8 V1 迷雾毕业）
- 核查日期：**2026-12-24**（Asia/Shanghai）
- 目标实例：本机 PostgreSQL `18.7 (Postgres.app)`（`host=localhost`，非模板数据库共 **23** 个）
- 分支与基线：`research/410-local-raw-backup-inventory`，基线 `5d6d1b52ad166d5f0efaf9bbeb64c79c7f84b17f`（与 #410 票内指定一致）
- 上游报告：`research/397-local-pg-factor-base-audit` 分支 `docs/research/2026-12-24-local-pg-factor-base-audit.md`（下文简称 **#397 报告**，其 §2.3.2、§2.5、§3.1、§7.2、§8 V1 为本票直接输入）
- 机器可读汇总：本分支 `files/research-410/inventory-metrics.json`（紧凑 JSON，约 65 KB；因 `.gitignore:15` 忽略 `files/`，按票内交付要求用 `git add -f` 仅强制加入这一个文件）

## 目录

- §0 方法、绝对安全红线与证据分级
- §1 结论速览（12 条核心裁决）
- §2 必查项 1：本机 PG 实例全部 23 个非模板库逐一盘点
- §3 必查项 2：本地磁盘 `.dump`、冻结导出工件与本地缓存归档
- §4 必查项 3：四大需求可行性结论矩阵与地图外补采预算估算输入
- §5 必查项 4：可复用性、写入方现状与「只读导出 + Parquet + manifest 哈希」冻结契约
- §6 待验证项清单（V1–V8）
- §7 建议后续票（仅文字建议，未自行建 issue）
- §8 范围差异、复核断言与交付清单

---

## 0. 方法、绝对安全红线与证据分级

### 0.1 数据库与磁盘红线（全程强制执行）

1. **PG 严格只读**：全部 PG 连接使用项目虚拟环境解释器 `/Users/noasasme/Documents/workspace/project_q_stock/q_stock_skills/.venv/bin/python` + `psycopg2` 直连，连接参数固定为：
   ```python
   psycopg2.connect(
       host="localhost", dbname="<目标库>", connect_timeout=5,
       options="-c default_transaction_read_only=on -c statement_timeout=15000",
   )
   ```
   - 每次建连先 `SELECT current_setting('transaction_read_only'), current_setting('default_transaction_read_only'), current_setting('statement_timeout')` 断言为 `('on', 'on', '15s')`。
   - 客户端 SQL 守门器：剥离字符串字面量与注释后，仅允许 `SELECT` / `WITH` / `EXPLAIN` / `SHOW` 开头，正则拒绝 `INSERT/UPDATE/DELETE/MERGE/CREATE/ALTER/DROP/TRUNCATE/COPY/CALL/DO/EXECUTE/SET/RESET/GRANT/REVOKE/LOCK/VACUUM/ANALYZE/DECLARE/FETCH` 等关键字，并拒绝 `SELECT ... INTO`、`FOR UPDATE/SHARE` 及 `set_config` / `pg_terminate_backend` / `pg_advisory_lock` 等函数。每条查询后在 `finally` 中 `cur.close(); conn.rollback()`。
   - **大表防超时与 IO 纪律**：先查 `pg_class.reltuples`（明确标注为估计值）与 `pg_indexes`；大表首末日期先 `EXPLAIN (COSTS OFF)` 确认走 `Index Only Scan` 后用 `ORDER BY trade_date ASC/DESC LIMIT 1` 取边界，避免无索引 `min/max` 聚合；全表分组统计若需多次执行则按 `trade_date` 年/区间切片（走日期索引）并在客户端合并。跨库对齐一律在 Python 内存中按 `(stock_code, trade_date)` 连接（PG 只读事务下禁止跨库 SQL join，也不建临时表）。
   - **零写入、零 `pytest`、零 DDL**：未执行任何 DML/DDL，未 import 或调用 `ensure_schema`、仓库任何 repository 写函数或上游适配器；未运行 `pytest`（不会触碰 `qstock_test`）。
2. **磁盘备份严格只读**：
   - `pg_restore` 路径依据 `src/qstock_core/runtime/pg_tools.py:12-19` 定位为 `/Applications/Postgres.app/Contents/Versions/18/bin/pg_restore`（PostgreSQL 18）。
   - 全部 **24** 个 `.dump` 文件均运行 `pg_restore --list <file>`（24/24 `rc=0`）并解析 TOC。
   - 内容核对只用 `subprocess.Popen(["pg_restore", "--data-only", "--table=<裸表名>", "-f", "-", "<dump>"], stdout=PIPE)` 管道流式读取：**从不传 `-d/--dbname`**（`-f -` 强制写 stdout 而非数据库），不恢复进任何数据库、不落大文件。对小/中表（`stock_daily`、`stock_daily_raw`、`stock_adjust_factor`、`stock_factor_state`、`stock_qfq_event`）读完 `COPY` 块结束符 `\.` 统计精确行数/日期/股票集合后即终止子进程；对大表（`stock_daily_qfq`、`stock_daily_hfq`）只读前 **300** 行 `COPY` 文本后立即 `terminate` 子进程。84 个流式任务全部完成，`errors_or_incomplete=0`。
   - 实测 `pg_restore` 两个参数陷阱（供下游复用）：① PG 18 `pg_restore --data-only` 不传 `-d` 时必须显式传 `-f -`，否则报错 `one of -d/--dbname and -f/--file must be specified`（安全退出，无副作用）；② `--table=public.stock_daily_raw` 带 schema 前缀时 `pg_restore` 实测返回 0 行空脚本，必须用**裸表名** `--table=stock_daily_raw`。另外 custom dump 中 0 行表没有 `COPY` 数据块，`pg_restore` 自然结束且退出码 0 即为 0 行的完整证据。
3. **零证券上游请求、零密钥泄露**：未 import 或调用 baostock（含 `login`）、akshare 网络接口、fuyao HTTP、妙想 mx；读取 `.env` 时只用正则提取 DSN 的 dbname 或校验变量存在性，绝不打印密钥；读本地 fuyao `download-url` 信封文件时不输出其中已过期的预签名 URL。
4. **不碰主工作区与其他票**：所有脚本与中间结果写在会话 scratch `tmp-410/`；只在本票 worktree 新增报告与精简 JSON；不编辑 #394 body、不编辑其他 issue、不开 PR、不合并（仅按票内要求在本票 #410 发 resolution comment 并关闭）。
5. 本机用于只读校验 Parquet 的 `pyarrow` 来自已存在的本地虚拟环境 `/Users/noasasme/qstock-probes/fuyao-dump-301/venv/bin/python`（只 `import pyarrow.parquet` 读本地文件，绝不运行该目录下任何联网探针脚本）；项目默认 `.venv` 未安装 `pyarrow`（符合地图 R2-Q6/Q7 依赖隔离纪律）。

### 0.2 用户给定 `find` 命令的深度盲区（已补查）

票内给定 `find /Users/noasasme -maxdepth 5 ...` 在本机只找到 1 个无关文件（`~/.vscode-shared/.../state.vscdb.backup`），因为仓库内 dump 的实际路径是 `/Users/noasasme/Documents/workspace/project_q_stock/q_stock_skills/files/<工件目录>/*.dump`（深度 **7**），且 `.venv` 常被 prune 跳过。本票补做了：

- `q_stock_skills/files/` **全递归**搜索 `.dump/.backup/*.sql*`：找到 **24 个 `.dump`**、2 个备份 `.sql`（`schema_before.sql`、`collection_log_before.sql`）及仓库自身 DDL `.sql`；其他 3 个数据库目录（`Downloads`、`Desktop` 及 `Documents` 其他位置，`maxdepth=12`）无 `.dump`。
- 单独用 `os.walk` 遍历 `q_stock_skills/.venv/bin/files/`、`.scratch/`、`~/qstock-probes/` 与各会话 scratch 定向探针目录，查找 `response.json.gz`（共 **16,159** 个）、`qfq_backup*.json.gz`（**344** 个）、Parquet / JSON / CSV 归档与 fuyao dump 文件。
- 只读核查 `crontab -l`（无 crontab）、`~/Library/LaunchAgents`（无 stock/qstock 相关 plist）、`launchctl list`、`ps aux`、`pg_stat_activity` 与 `pg_database`（大小、owner、`shobj_description` 注释全部为 NULL 除 `postgres` 默认注释），判断各库当前是否仍有写入方。

### 0.3 证据分级与前置状态说明

- **一手实测**：PG 只读 SQL（精确 `count(*)` 与抽样行）、客户端跨库按键对拍、`pg_restore` TOC 与流式 `COPY` 全量解析、本地文件 `sha256` 与 `response_sha256` 重算、Parquet `pyarrow` 读取。下文未特别注明「估计」的行数均为精确 `count(*)` 或精确流式计数。
- **源码/DDL 事实**：标注精确 `路径:行号`（行号均对照本票 worktree 基线 `5d6d1b5` 核实）。
- **既有文档**：只作历史时点或口径说明，与一手实测冲突时以实测为准并显式指出（本票发现 #397 表格一处易误读格，见 §2.5）。
- **#396 尚未关闭**：截至本票核查（2026-12-24 13 时），#396《研究：报告统计建模与算子语义复核（…最大回看窗…）》`state=OPEN`、无完成报告。因此窗前 staging 所需交易日数按参数化 `N` 给出精确日历起点表（§4.3），不把单一 `N` 写成已定结论。

---

## 1. 结论速览（12 条核心裁决）

图例：✅ 可零上游满足｜⚠️ 只能部分满足（须披露缺口）｜❌ 本机无法满足，必须地图外补采或放弃该口径。

| # | 主题 | 一手实测核心结论与数字 | 对地图的裁决 |
|---|---|---|---|
| 1 | **旧库身份与存活状态** | `qstock`（6.15 GB，24 表）**不是 `q_stock_analysis` 老系统库**，而是 **`q_stock_skills` 2026-10-13～11-18 的旧生产库**：含 legacy `stock_daily`（18,047,778 行）、B0/hfq/state 四影子表（`stock_daily_raw`、`stock_adjust_factor`、`stock_daily_hfq`、`stock_factor_state`），无 `stock_daily_qfq` 表；`switch_state.mode='legacy'`；`collection_log.started_at` 在 `2026-10-19`–`2026-11-18`；`stock_daily_raw.max(updated_at)='2026-11-18 09:23:12'`。`qstock2` 是 27 张现役+legacy 空表组成的空壳（市场表精确 0 行，库仅 9.56 MB）。`appdb`（owner `dbuser`）含 `posts/images` 等外部应用表，`stock_daily` 仅 281 行/2 股。`q_stock_analysis` 与 `daily_stock_analysis` 老系统实际用本地 **SQLite** `stock_analysis.db`（行情分别 13,469 行/36 code/至 `2026-05-11` 与 9,909 行/27 code/至 `2026-05-07`，且混有指数），与本题全市场 raw 无关 | `qstock` 是冻结旧库，现役代码无写它的入口；无 crontab/launchd 指向它。**它是唯一不可误删的本地 raw 宝库，但内容只在局部窗口可用**；`qstock2` 无数据 |
| 2 | **唯一高质量全市场级历史 raw 来源：`qstock.stock_daily_raw`** | **4,797,979 行 / 5,375 只沪深 A 股**（前缀 `60:1756, 00:1560, 30:1437, 68:622`，0 北交所），日期 `20221230`–`20261117` 共 **938 个**交易日，`source` 100% `baostock`；列含 `open/high/low/close/preclose`（`float8`）、`volume`（股）、`amount`（万元）、`turnover_rate`、`tradestatus`，无 `is_st` 列。股票首末行跨度内交易日轴完整率 **100%**（期望 4,797,979 = 实际 4,797,979，内部缺日 **0**）；交易行 `abs(change_percent-(close/preclose-1)*100) ≤ 0.00005 pp` 比例 **4,786,707/4,786,707（100%）** | ⚠️ **2023–2026-11-17 段高可信可直接零上游复用（质量评分 A）**；但**完全不覆盖 `20221230` 之前（2012–2022 全缺）**，且止于 `20261117`、无 `is_st` |
| 3 | **全市场 raw 在 `20221230`–`20261223` 的拼接与精确缺口** | 三库 raw 并集：`qstock.stock_daily_raw`（`20221230`–`20261117`，938 天）+ `qstock_test_qfq.stock_daily_raw`（`20261202`–`20261204`，3 天，15,674 行 / 5,225 股，冻结于 12-08）+ `qstock_prod.stock_daily_raw`（`20261207`–`20261223`，13 天，67,908 行 / 5,226 股）。合计覆盖 **`20221230`–`20261223` 共 964 个日历交易日中的 954 天（98.96%）**，精确缺 **10 个交易日**：`20261118, 1119, 1120, 1123, 1124, 1125, 1126, 1127, 1130, 1201`（完整 `yyyymmdd` 见 §4.1）。10 缺口日上只有 `qstock_verify_354` 的 **5 只股票**（50 行）与 `qstock_prod.zt_pool` 的 **1,529 个** `(date,stock)` 非空 `latest_price`（已证 `zt_pool.latest_price` 在重叠期为 raw 收盘价，1,291/1,291 一致），不是全市场覆盖 | ⚠️ 2023 起 raw 已覆盖绝大部分日期；**10 个缺口日建议直接地图外补采（仅 10 个整日请求，成本极低），不建议用部分涨停池拼凑** |
| 4 | **历史逐日复权乘数 `m_t`（消非 PIT `DELTA` 扭曲）** | 在 `qstock.stock_daily_raw` 与 prod 干净 qfq（`adjustflag=2 AND qfq_anchor_date IS NOT NULL`）重叠上，**每个干净 qfq 行都能在本地 raw 找到同键**（精确共同键 **4,687,655 个股票日 / 5,166 只股票**，占窗口内干净 qfq 键 **100%**）。直接比值 **`m_t = close_qfq(t)/close_raw(t)`** 无需依赖有缺陷的 `stock_adjust_factor`：200 股 / 185,526 行在 `stock_adjust_factor` 相邻事件界定的段内 `m` 极差/中位 `<5e-5` 比例 **991/991 段（100%）**，段首前区间也 **198/198** 段恒定；`preclose_q/m` 与 `preclose_raw` 相对差最大 `2.19e-11`。要锚定到历史 `t0` 尺度：`P(t; t0) = close_q(t) × (close_raw(t0)/close_q(t0))`（或 `raw(t)×m(t)/m(t0)`），直接消除逐股后视 `K_i` | ⚠️ **只能覆盖 `2022-12-30`–`2026-11-17`**（及 Dec 2–4、Dec 7–23 拼接段），**2012–2022 年主体历史 `m_t` 本机不可零上游获得**。`stock_adjust_factor` 只记 `20230106` 起变化日的 `backAdjustFactor` 且含伪事件行（`000002` `20250109` 使比值法偏差 1.19%），**不宜单独当 `m_t` 表用** |
| 5 | **legacy `qstock.stock_daily` 不可直接当 raw 或乘数源** | 精确 18,047,778 行：`qfq/efinance` **17,518,360 行（5,855 股，`19901219`–`20261013`）**、`qfq/tencent` **498,025 行**（仅 `20260612`–`20261030`）、`adj='none'` 全表仅 **31,378 行**（`none` 全市场日只有 `20261012`–`20261016` 五天与 `20261117` 一天，其余日期仅 1 行）。缺陷全部实测坐实：① **efinance `volume` 是手**（与 raw 股数比值 P50=`0.01000`，P01=`0.0099992`），tencent/baostock `volume` 是股，三源 `amount` 均为万元 → **同表 `volume` 手/股混用**；② #152 非正价原表就在这里：`efinance qfq` `close≤0` 精确 **669,561 行**（与 #152 数字完全一致；其中 **2011 年 13,777 行**、**2012–2021 年 68,584 行**、2012 年后涉 **210 股**），`float4` 存价、无 `preclose`、无 `is_st`；③ efinance qfq 是**差额法**：1 月样本 40 股中 `(close_ef-close_raw)` 段内标准差 `<1e-4` 有 **34/40** 股，而 `close_ef/close_raw` 比值恒定只有 **14/40** → `qfq/raw` **不是**分段恒定乘数；④ `change_percent` 与 raw `pctChg` 在 2023-01 重叠 77,927 行中仅 **29,736（38.16%）** 相符（`600519` `20150717` 真实涨幅 `+1.58%`，该列却给 `4.85%` 且 `close=-69.47`） | ❌ **不可用于 VWAP 折算、不可用于提取 `m_t`、不可直接拼接 2011 价格或收益窗前 staging**。唯一可利用的局部信息是 `volume×100`（股）/`amount`（万元）原始量额及少量非负行，但仍缺同尺度价格链 |
| 6 | **legacy `stock_daily` 退市股行存在大规模错配/幽灵行** | `efinance qfq` 5,855 股中 **5,511 股尾日统一为 `20260611`**；**`trade_date > 20260611` 的全部 2,963 行只属于 107 个不在 prod qfq 的代码**（尾日全为 `20261013`），其中含 `000003`（`stock_list` 名 `PT金田A`，早已终止交易）在 `20261013` 仍有 `close=309.1`、`000015`（`PT中浩A`）`close=3378.71` 等连续日线，而在 `qstock.stock_daily_raw` 中这些代码 `2024` 年 0 行。与真实 raw 尾日（退市最后交易日）对拍的 150 只重叠退市参照股中：ef 尾日**晚于**真实最后交易日有 **44 只**（合计 **7,959 行**退市后幽灵行，如 `000005` 退市后多 594 行、`000150` 多 807 行），ef 提前截断 **99 只**，尾日精确相等仅 **7 只** | ❌ 严禁把 `qstock.stock_daily` 的 664 个「prod qfq 0 行代码」当作可用退市股历史行情；`volume` 手/股混用、差额法非正价与退市后幽灵行三重污染叠加 |
| 7 | **本机退市股日线与 ST/停牌标记（需求 d）** | `qstock.stock_daily_raw` 含 **151 个**在 `qstock_prod.stock_daily_qfq` 与 `stock_list` 中均为 0 行的沪深代码（**151/151 不在 prod `stock_list`**，按 `src/qstock_cli/adapters/baostock_adapter.py:54,63` `status!="1"` 被过滤口径即终止上市/退市类代码；151/151 属于 #397 的 353 个申万缺失参照代码）。这 151 只尾日在 `20230215`–`20261112` 之间（均 `<20261117`），其中 **150 只本地 raw 从 `20221230` 起到退市日**、1 只（`601059`）从上市日 `20230201` 到 `20261016`（**完整上市至最后交易日全史**）；151 只在各自 `20221230`/上市起跨度内交易日缺行 **0/62,674**。但 `stock_daily_raw` **无 `is_st` 列**，且有 6 行退市整理期等记录 `tradestatus=0` 却有成交量（如 `300356` `20230620` `-80.70%`）。其余 353−151=**202 只**申万缺失参照股在本地任何库均无可靠 raw | ⚠️ **仅对 151 只提供 `2022-12-30`（或上市）至退市日的原始价量与 `tradestatus`**（占 353 参照集的 **42.8%**），无 `is_st`、缺退市前 `2012`–`2022` 段；**2012–2026 全退市全历史与逐日 `is_st` 本机不可满足** |
| 8 | **24 个本地 `.dump` 零新增历史 raw/因子** | 24 个 custom `.dump`（均在主工作区 `files/`）`pg_restore --list` 全过；**所有含 `stock_daily` 数据项的 dump，其 `stock_daily` 流式精确行数都是 0**（没有任何 dump 保存了 18M 行 legacy `stock_daily`）。含 `stock_daily_raw` 的 dump 分两类：① 11 月 `qstock` 四影子表备份 4 份（最大 `stock_daily_raw` **4,750,960 行 / 5,374 股，`20221230`–`20261104`**；其余 `before_daily` 738,662 行/`20221230`–`20261104` 仅 822 股、`before_resume` 0 行；`before_164` 的股票集合 `not_in_qstock_raw=0`，全是现 `qstock` 子集）；② 12 月 `qstock_prod` / `qstock_test_qfq` 全库或子集备份，raw 只有 `20261207`–`20261211`（26,123 行）、`20261207`–`20261221`（57,461 行）或 `20261202`–`20261204`（15,674 行），`stock_adjust_factor` 行数全为 0（除 4 个 11 月备份）。**13/24 个 dump 有预先记录的独立 SHA256（sidecar / `backup-manifest.json` / 仓库文档），13/13 逐字节匹配**，其中 #218 `ef990cc3…`、#221 `069df967…`、#229 `08209810…` 与文档记载完全吻合 | ❌ 恢复任何 dump 都**不会带来比当前活库更多的 raw 或复权因子**；#397 §8 V1 关于「dump 藏全市场 raw」的假设被**证伪** |
| 9 | **16,159 个归档 qfq `response.json.gz` 与 `adjustflag=3` 真相** | 扫描 `files/`、`.venv/bin/files/`、`.scratch/` 下全部 **16,159** 个 `response.json.gz`：读取错误 **0**、按 `qfq_backfill.py:361-366` 公式重算 `response_sha256` 不匹配 **0**、`validation.json` 哈希不匹配 **0**；5,333 个唯一 `response_sha256`、5,625 个唯一文件 SHA256、覆盖 5,224 个股票代码，字段统一 14 列（含 `preclose/turn/tradestatus/isST`）。`adjustflag` 非 2 的实例共 **27,035 行且全部是 `3`**，按 `(code,date,af)` 去重后精确等于 **`6,759` 行 / `58` 只**（跨文件冲突 0），与 prod `stock_daily_qfq` 隔离的 58 股 6,759 行一一对应（6,759/6,759 `close` 相等），且与 `qstock.stock_daily_raw` 重叠的 553 行 `close` **553/553 全等** → 这些行确为真 raw，但它们**就是造成混合隔离的那批 raw 尺度行**，分散在 58 股 qfq 流中（每股平均仅约 116 行），不能拼出连续 raw 或扩展到第 59 股。归档中只有 `000001`/`600519` 2 股有 `20050104` 起的 qfq（smoke 归档，已存于 `qstock_test_qfq_smoke`） | ❌ 归档响应**救不了全市场历史 `m_t` / `raw_close`**（都是 `adjustflag=2` 的 qfq 响应，含 58 股内嵌少量 `3` 行）；其价值是提供 **2026-12-02～12-04 锚点的可哈希自证冻结 qfq 基线**（与 `qstock_test_qfq` 和 #223 冻结族一致） |
| 10 | **`.scratch` 单票/小样本 raw 与因子归档（唯一有 pre-2023 因子与 2011 raw 的地方，但股票极少）** | 去重后全机 `.scratch` 中 **pre-`20221230` 本地 raw 只覆盖 29 只**沪深股票：其中 **10 只**有 2011 全年（≥240 日）raw（`000001, 000002, 000016, 600000, 600004, 600094, 600200, 600381, 600519, 601398`），11 只有 2012 全年 raw。最完整的是 `.scratch/qfq_sample_208/run/raw/`（#208 于 2026-11-20 冻结，20 股 × `raw/qfq/factor` 60 个 `.json.gz`，raw 自 `2005-01-04` 或上市日起至 `2026-11-19`，`factor` 含 `foreAdjustFactor` 且最早 `dividOperateDate` 为 `1991-01-29`）→ **这 20 只可零上游精确算全历史 `m_t` 与 qfq VWAP**（#397 已用其对拍验证 `raw×fore` 误差 ≤`3.33e-16`）。其余为 `qfq-backcast/raw_cache.json`（17 股自 `2015-01-05` 或上市起 `close/preclose/pctChg`）、`600094_evidence.json`（`600094` 3,994 行 raw `1997`–`2013` + 9 行因子）、`tencent_event_153` `sh600000`（3,842 行 `2011-01-04`–`2026-10-30`）等；tencent `.txt` none K 线 `volume` 主板为手、科创板为股（实测比值 `0.01` vs `1.0`） | ⚠️ 仅适合方法学验证/单元测试样本（20～29 股），**不构成全市场或全 A 回测底座** |
| 11 | **fuyao dump 本地文件核查（防下游误引 62MB 残片）** | 本机完整可读的 fuyao Parquet **只有 2 份 `daily-k-10d`（各 55,783 行、`adjusted='none'`、`volume` 股、`turnover` 元，pyarrow 实测 `PAR1` 尾完整）**：① `daily_k_10d.parquet`（12-18 下载，SHA256 `2ee7471c…`，日期 `20261204`–`20261217`，位于会话 scratch）；② `market-dump-daily-k-10d-20261220.parquet`（SHA256 `957e8cde…`，日期 `20261207`–`20261218`，在持久路径 `~/qstock-probes/fuyao-dump-301/` 与会话 scratch 各有一份同哈希副本）。两者日期**全部落在 PG 已有 raw 日期内 → 新增交易日数 = 0**。而 `market-dump-daily-k-20261220.parquet`（**61,975,087 字节**）是 12-20 下载 10 年 `daily-k`（应 `183,891,086` 字节）在 352.4s 断流的**残片**（尾 4 字节 `80 97 52 8a` 非 `PAR1`），`pyarrow` 实测报 **`ArrowInvalid: Parquet magic bytes not found in footer.`**；`adjustment-factors` dump（~300KB，表头 `row-count` 57,996）**从未下载到本地**（只有 470B 过期签名 URL 信封 JSON） | ❌ 本机磁盘**没有**完整的 fuyao 10 年 raw dump，也没有 `adjustment-factors` 事件 Parquet。⚠️ 官方 `market-dumps.md` 写明 `daily-k` 上限为**最近 10 年**（`10×365.25=3652` 天，从 2026-12 只能回溯到约 `2016-12`），即使地图外补下载也**盖不住 2012–2016 与 2011 窗前** |
| 12 | **四大需求总裁决（详见 §4）** | (a) 2012–2026 `raw_close`：2012–`2022-12-29` 共 **2,672** 个交易日全市场全缺、2023 起 964 天中 954 天有 → **只能部分满足（约 26.2% 交易日窗口）**；(b) 逐日 `m_t`：仅 `2022-12-30`–`2026-11-17` 可精确恢复（4,687,655 干净股票日） → **只能部分满足**；(c) 2011（及 2010-12）窗前价量 staging：指数 `000001/000300/000905` 自 `1990/2005` 起已齐，但个股 raw/连续 qfq 窗前几乎全缺（仅 10 股有 2011 全年 raw，legacy efinance 2011 有 13,777 非正价与差额法收益失真，且 2011 自然年仅 **244** 个交易日，不够 250 日回看所需的 `20101224` 起点） → **全市场股票侧只能判定为不可满足（须补采）**；(d) 退市股历史与 ST/停牌：仅 151 只的 `2022-12-30` 后 raw（无 `is_st`） → **只能部分满足，主体须地图外补采** | 若坚持全历史 `raw_close` / 2012–2022 `m_t` / 严格含退市全 A / 完整窗前 staging，**都必须走地图外上游补采**；但若首版研究窗口/口径可调整（见 §4 与 #400 决策），本机 `2023`–`2026` 段 raw + `2023` 后局部 `m_t` 是**零上游立即可用**的真实资产 |

---


## 2. 必查项 1：本机 PG 实例全部 23 个非模板库逐一盘点

### 2.1 `pg_database` 非模板库总览与逐库核查结果

以下 23 个库全部逐一以只读参数建连并断言 `transaction_read_only='on'` 后查询 `pg_class` / `information_schema.columns` / `pg_indexes`；对有非空行情表的库进一步执行精确 `count(*)` 与字段口径统计。`reltuples=-1` 表示未 `ANALYZE`（本机新建测试表常见），此时用 `pg_relation_size`（1 个空页 `8,192` 字节即 0 行）与精确 `count(*)` 互证；表中凡给精确行数处均已实测。

| 数据库 | owner | 库大小（MB） | 用户表数 | 行情 / 复权相关表实测结果（精确行数除另注外） |
|---|---|---:|---:|---|
| `qstock` | `noasasme` | 6,154.64 | 24 | **核心富矿（局部窗口）**：`stock_daily` 18,047,778；`stock_daily_raw` 4,797,979；`stock_daily_hfq` 4,573,186；`stock_adjust_factor` 17,615；`stock_factor_state` 5,375；`index_daily` 精确 39,331；`market_snapshot` 精确 5,923；`zt_pool` 精确 1,713；**无 `stock_daily_qfq` 表**。详见 §2.2 |
| `qstock_prod` | `noasasme` | 4,369.58 | 41 | 现生产库：`stock_daily_qfq` 13,152,637（#397 实测，本次精确 `count(DISTINCT stock_code)`=5,227 未变）、`stock_daily_raw` 67,908、`stock_qfq_event` 81；legacy `stock_daily`/`stock_adjust_factor`/`stock_daily_hfq`/`stock_factor_state` 精确 **0**。边角核查见 §2.5 |
| `qstock_test_qfq` | `noasasme` | 3,338.39 | 27 | **qfq 测试基准库**：`stock_daily_qfq` **13,084,729**（5,225 股，`20120104`–`20261204`）；`stock_daily_raw` **15,674**（`20261202`–`20261204`）；`stock_qfq_event` 18；`stock_daily`/`stock_adjust_factor`/`stock_daily_hfq` 精确 0。详见 §2.4 |
| `qstock_test` | `noasasme` | 161.41 | 36 | 所有行情/因子表 heap 均仅 8 KB（空页）：`stock_daily_qfq`/`stock_daily_raw`/`stock_weekly_qfq`/`stock_minute60_*` 0 行；体积来自表索引与关系页占位（实测主表无行） |
| `qstock_test_merge` | `noasasme` | 72.41 | 19 | 19 张表全部 `pg_relation_size=8,192`（空页）；`stock_daily`/`index_daily`/`stock_list` 等全 0 行 |
| `qstock_verify_354` | `noasasme` | 23.15 | 35 | `stock_daily_qfq` **36,230 行 / 10 股**（全 `adjustflag=2`，`20120104`–`20261204`）；`stock_daily_raw` **1,170 行 / 5 股**（`20260105`–`20261221`）；`stock_minute60_raw` 估计 4,672 行、`stock_minute60_qfq` 估计 4,452 行、`stock_weekly_qfq` 估计 3,820 行（分钟/周线小样本）；`stock_list` 10 股 |
| `qstock_test_377` | `noasasme` | 26.09 | 36 | 行情表 0 行（`stock_daily_qfq` `reltuples=0` 精确无行，raw/qfq/周线/60m 均空） |
| `qstock_test_354` | `noasasme` | 25.16 | 35 | 同 `qstock_test_354`：行情表全 0 行（三大财务报表表也 0 行） |
| `appdb` | `dbuser` | 19.52 | 16 | 外部应用库（含 `posts` 估计 599 行、`images` 等）。`stock_daily` **281 行 / 2 股**（`adj='qfq'`，无 `tradestatus` 列；`600519` 268 行 `20250716`–`20260820`、`000001` 13 行 `20260803`–`20260819`）；`market_snapshot` **5,900 行**全部 `20260820` `efinance`。对全市场 raw 无价值（详见 §2.3） |
| `qstock_test_direct_223_verify` | `noasasme` | 15.82 | 27 | `market_boards` 估计 16,275、`sw_industry_class` 12,929、`zt_pool` 估计 1,151、`sw_industry_meta` 796；`stock_daily`/`stock_daily_raw`/`stock_daily_qfq`/`stock_adjust_factor`/`stock_daily_hfq` 全 0 行（8KB 空页） |
| `qstock_test_309` | `noasasme` | 15.37 | 33 | 三大报表小样本：`income_statement` 估计 243、`cash_flow_statement` 243、`balance_sheet` 241；`stock_daily_qfq` 精确 **1 行**（`20240103`，`adjustflag=2`）、`stock_daily_raw` 精确 **0** |
| `qstock_test_313` | `noasasme` | 15.00 | 23 | `stock_daily_qfq`/`stock_daily_raw` 精确 **0**；其余行情表均 0 行 |
| `qstock_test_qfq_smoke` | `noasasme` | 13.83 | 26 | `stock_daily_qfq` **10,626 行 / 2 股**（`000001`、`600519` 各 5,313 行，`20050104`–`20261119`，全部 `adjustflag=2`）；`stock_daily_raw` 0；`stock_list` 0；`index_daily` 0 |
| `qstock_test_direct_223_sw_merge` | `noasasme` | 13.98 | 27 | `market_boards` 估计 16,275；`stock_daily`/`raw`/`qfq`/`factor` 全 0 行 |
| `qstock_test_zt_229_freshness_20261209` | `noasasme` | 10.34 | 27 | `market_boards` 估计 1,606、`collection_log` 估计 155；`stock_daily`/`raw`/`qfq` 全 0 行 |
| `qstock_test_qfq_probe_225` | `noasasme` | 9.70 | 27 | `stock_daily_qfq`/`stock_daily_raw`/`stock_daily` 全 0 行（8KB 空页） |
| `qstock_test_zt_229_restore_20261209` | `noasasme` | 10.21 | 27 | `zt_pool` 估计 1,852；`stock_daily`/`raw`/`qfq` 全 0 行 |
| `qstock_test_direct_223_source` | `noasasme` | 10.29 | 27 | `zt_pool` 估计 1,637；`stock_daily`/`raw`/`qfq` 全 0 行 |
| `qstock_test_close_20261222` | `noasasme` | 10.88 | 35 | `lhb_stock_detail` 估计 450、`market_boards` 155、`zt_pool` 91 等盘面小样本；`stock_daily_qfq`/`stock_daily_raw`/`index_daily` 精确 **0** |
| `qstock_test_qfq_2012` | `noasasme` | 11.65 | 26 | `stock_daily_qfq` **7,224 行 / 2 股**（`000001`、`600519` 各 3,612 行，`20120104`–`20261119`，全 `adjustflag=2`）；`stock_daily_raw` 精确 **0**；`stock_list`/`index_daily` 0 |
| `qstock2` | `noasasme` | 9.56 | 27 | **纯空壳库**：27 张 `q_stock_skills` 表（含 `stock_daily_qfq`、`stock_daily_raw` 及 legacy `stock_daily`/`stock_adjust_factor` 等），9 张核心行情/清单表 `count(*)` 全部精确 **0**，所有表 heap 均 8,192 字节 |
| `postgres` | `postgres` | 7.98 | 0 | 0 张用户表 |
| `noasasme` | `noasasme` | 7.98 | 0 | 0 张用户表 |

补充：上述含 `stock_daily` legacy 表的库中，除 `qstock`（18,047,778 行）与 `appdb`（281 行）外，所有 `stock_daily` 均实测精确 **0 行**（`qstock_prod`、`qstock_test_qfq` 及各 `qstock_test_*` 空壳/测试库）。

### 2.2 旧库 `qstock` 详查（身份、schema、代码/日期格式、量纲与数据卫生）

#### 2.2.1 身份鉴定：它是 `q_stock_skills` 的 2026-10～11 旧生产库，不是 `q_stock_analysis` 老系统库

一手证据链（全部只读实测）：
1. **表结构与现役项目同源**：`qstock` 的 24 张表全部属于 `q_stock_skills` schema 族（`stock_daily` 18 列含 `adj/source/tradestatus`，`stock_daily_raw` 16 列、`stock_daily_hfq` 12 列、`stock_adjust_factor` 9 列含 `factor_cum`、`stock_factor_state` 6 列含 `rebuild_pending`、`stock_adjustment_switch_state` 5 列），DDL 与 #234 删除的 legacy 影子模型一致（#234 正文第 3 点明确从 active schema 删除的正是这 5 张表 + switch-state，`docs/database-dictionary.md` 现役 schema 亦同）。`q_stock_analysis` 仓库（`/Users/noasasme/Documents/workspace/project_q_stock/q_stock_analysis/src/storage.py`）用的是 SQLAlchemy **SQLite** 表（`code/date/pct_chg/ma5/macd_dif` 等 41 列，见 `data/stock_analysis.db` 实测 schema），其数据库文件在各自 `data/` 目录下，不是本 PG 实例的 `qstock`/`qstock2`。
2. **业务时间窗**：`stock_daily` 的 `created_at` 最小值为 `2026-10-13 16:16:22.869059`、`max(created_at)=max(updated_at)='2026-11-18 09:22:29.137234'`；`stock_daily_raw` 的 `min/max(updated_at)` 为 `2026-11-08 10:56:34` ～ `2026-11-18 09:23:12.604887+08`；`collection_log` 11,321 行的 `started_at` 全部在 `2026-10-19 09:55:57` ～ `2026-11-18 09:23:17`（其 `trade_date` 最小值 `20221230` 是 raw 回补目标业务日而非运行日，列类型 `bpchar`）。
3. **与 #218 前旧生产记录吻合**：`qstock.strong_stocks` 精确/估计约 3,193 行、`zt_pool` 日期 `20260914`–`20261019`，与 `docs/database-dictionary.md:345`「2026-11-19 只读核验的是 #218 生产重置前的旧业务库，当时 3,193 行……范围 20260915–20261019」相符；`stock_daily` 的 `efinance` 行 `created_at` 起于 `2026-10-13`（#156 与 #71 所述东财故障切换时期），随后 10-26 起接入 tencent 90 日窗口，11-05 起做 #163/#164 baostock raw/因子影子回补（`stock_daily_raw` `20230101`–`20261104` 窗口 + D-1 `20221230` 见 ADR 0018 `docs/adr/0018-adjustment-shadow-and-price-reader.md:21,30`）。
4. **模式控制表**：`stock_adjustment_switch_state` 唯一一行 `(id=1, mode='legacy', fact_watermark=NULL, switched_at=NULL, updated_at='2026-11-17 11:44:56.8952')` → 旧 B0/hfq 派生从未切为正式读取主源（`legacy_none_audit.json` 也记录 `merged_into_raw=0`）。
5. **无 `stock_daily_qfq` 表**：`qstock` 建表与最后写入早于 `qstock` 内 `stock_daily_qfq` 建表/回填阶段（现 qfq 生产库是 `qstock_prod` 与测试基准库 `qstock_test_qfq`），之后 #218/#219（12-11～12-12）在 `qstock_prod` 重建生产，`qstock` 被遗留冻结至今（约 36 天无写入）。

#### 2.2.2 全部 24 张表规模、结构与索引（`reltuples` 为估计，标注处为精确值）

行情/清单/日志核心 12 张表（均位于 `public`，无自定义 schema）：

| 表名 | 列数与关键类型 | 行数（精确/估计） | 日期范围（精确） | 主键 / 唯一键与普通索引（实测 `pg_indexes`） | heap / 总大小 MB |
|---|---|---|---|---|---|
| `stock_daily` | 18 列；`id int8`、`stock_code text`、`trade_date text`（`yyyymmdd`）、OHLC `float4`、`volume int8`、`amount float8`、`adj text`、`source text`、`created_at/updated_at timestamp`、`tradestatus int4`（无 `preclose`、无 `is_st`） | **精确 18,047,778**（5,920 个 distinct `qfq` code；`none` 5,229 code） | `19901219`–`20261117` | UNIQUE `(stock_code, trade_date, adj)`（**不含 `source`**）、UNIQUE `id`；普通索引 `(stock_code)`、`(trade_date)` | 2,490.12 / 4,005.12 |
| `stock_daily_raw` | 16 列；`stock_code text`、`trade_date text`（`yyyymmdd`）、OHLC+`preclose` 均 **`float8`**、`volume int8`、`amount float8`、`turnover_rate float8`、`tradestatus int2`、`source text`、`updated_at timestamptz`（无 `is_st`） | **精确 4,797,979** / **5,375** 股 | `20221230`–`20261117` | UNIQUE `(stock_code, trade_date)`；普通索引 `(trade_date)` | 779.08 / 1,010.58 |
| `stock_daily_hfq` | 12 列；`stock_code text`、`trade_date text`、OHLC `float8`、`volume int8`、`amount float8`、`turnover_rate float8`、`tradestatus int2`、`factor_cum numeric(20,10)`、`rebuilt_at timestamptz` | **精确 4,573,186** / **5,345** 股 | `20230103`–`20261117` | UNIQUE `(stock_code, trade_date)`；普通索引 `(trade_date)` | 711.72 / 1,054.00 |
| `stock_adjust_factor` | 9 列；`stock_code text`、`ex_date text`（`yyyymmdd`）、`factor_cum numeric`、`kind text`、`detail text`、`reg_date text`、`source text`、两个时间戳 | **精确 17,615** / **4,445** 股 | `ex_date`：`20230106`–`20261117` | UNIQUE `(stock_code, ex_date)`；普通索引 `(ex_date)` | 1.94 / 2.75 |
| `stock_factor_state` | 6 列；`stock_code text`、`baseline_factor numeric`、`factor_latest numeric`、`latest_trade_date text`、`rebuild_pending bool`、`last_rebuilt_at timestamptz` | **精确 5,375** | `latest_trade_date`：`20230215`–`20261117`（0 NULL） | UNIQUE `(stock_code)` | 0.46 / 0.66 |
| `stock_adjustment_switch_state` | 5 列（见 §2.2.1 第 4 点） | 精确 **1** | — | UNIQUE `id` | 0.01 / 0.03 |
| `index_daily` | 16 列（同 legacy 指数结构，`float4` OHLC） | 精确 **39,331**（各代码分行见下） | `19901219`–`20261117` | UNIQUE `(index_code, trade_date)`、UNIQUE `id`；索引 `(index_code)`、`(trade_date)` | 6.53 / 11.67 |
| `stock_list` | 4 列；`stock_code text`、`stock_name text`、`source text`、`updated_at timestamp` | 精确 **5,927** | `updated_at`：`2026-10-13`～`2026-11-17` | UNIQUE `stock_code` | 0.79 / 1.11 |
| `market_snapshot` | 22 列（含 `latest_price`/`pre_close`/`volume`/`amount`） | **精确 5,923** | 全部 `20261013` | UNIQUE `(trade_date, stock_code)`、UNIQUE `id`；索引 `stock_code`、`trade_date` | 2.02 / 3.15 |
| `collection_log` | 10 列（`trade_date bpchar`、`section`、`status`、`detail` 等） | 精确 **11,321** | `trade_date` 最小 `20221230`（回补业务日） | UNIQUE `id`；索引 `(trade_date)`、`(section, trade_date)`、`(status)` | 2.17 / 2.97 |

其余 14 张非日线价格主表（合计约 170 MB，均只读核过结构与规模）：`lhb_stock_statistic`（估计 98,200 行）、`lhb_stock_detail`（估计 46,711 行）、`lhb_basic`（估计 6,759 行）、`lhb_yyb_capital`（估计 645）、`lhb_yyb_most`（估计 380）、`market_boards`（估计 17,042）、`market_indices`（估计 3,423）、`sw_industry_class`（估计 12,929）、`sw_industry_meta`（估计 796）、`sw_board_valuation`（估计 162）、`strong_stocks`（估计 3,193）、`zt_pool`（精确 1,713 行 / 909 股，`20260914`–`20261019`）、`news_items`（估计 210）、`conclusions`（精确 11 行）。其中龙虎榜/板块/涨停池均为 2026 下半年盘面数据，不含 2012–2025 日线 raw。

`index_daily` 按 `(index_code, source)` 实测明细：`000001` baostock 8,659 行（`19901219`–`20260611`）+ tencent 106 行（`20260612`–`20261117`）；`000905` akshare 5,205 行（`20050104`–`20260611`）+ tencent 106 行；`000300` baostock 5,205（`20050104` 起）+ tencent 106；`399001` baostock 8,576（`19910403` 起）+ akshare 45（稀疏旧段）+ tencent 106；`399006` baostock 3,891（`20100601` 起）+ tencent 106；`000016`/`000688` 也有对应历史。**注意 prod `qstock_prod.index_daily` 覆盖比它更全**（`000001` 至 `20261223` 8,781 行、`000905` 5,337 行自 `20050104` 零缺口，见 §2.5），窗前基准指数直接用 prod 即可。

#### 2.2.3 `qstock.stock_daily` 精确构成、volume 单位与非正价核查

**按 `(adj, source)` 精确分组（`GROUP BY adj, source`）**：

| `adj` | `source` | 精确行数 | distinct 股票数 | 最小日期 | 最大日期 | 股票口径 |
|---|---|---:|---:|---|---|---|
| `qfq` | `efinance` | **17,518,360** | **5,855** | `19901219` | `20261013` | 差额法前复权价（`float4`），主力 5,511 股统一止于 `20260611` |
| `qfq` | `tencent` | **498,025** | **5,592** | `20260612` | `20261030` | 90 交易日窗口补链（5,592 股中 354 股为 `92` 前缀北交所） |
| `qfq` | `baostock` | **15** | 2 | `20260922` | `20261013` | 15 行测试残留，`volume` 15 行全部非正/负（见下） |
| `none` | `baostock` | **31,373** | 5,229 | `20260901` | `20261117` | 不复权价（`float4`），仅少量日期全市场 |
| `none` | `tencent` | **5** | 1 | `20261019` | `20261023` | 5 行（`legacy_none_audit.json` 中那 5 行 tencent） |
| 合计 | — | **18,047,778** | `none` 合计 5,229；`qfq` 合计 5,920 | `19901219` | `20261117` | — |

`adj='none'` 逐日行数分布实测：全市场（>5,000 行/日）**只有 6 天**：`20261012`（5,224）、`20261013`（5,225）、`20261014`（5,225）、`20261015`（5,226）、`20261016`（5,226）、`20261117`（5,224）；另有 `20260901`–`20261009` 的 **23** 个交易日（baostock）每天**恰好 1 行**（23 行），以及 `20261019`–`20261023` 的 5 天（tencent）每天 1 行（5 行）；`23 + 26,126 + 5,224 = 31,373` baostock 行 + 5 tencent 行 = **31,378** 行，精确闭合。所以 **`adj='none'` 在 `stock_daily` 里完全不是全历史 raw**，#164 的 `legacy_none_audit.json`（当时 26,154 行、覆盖 `20260901`–`20261023`、`covered_by_raw=26,154`、`merged_into_raw=0`）也明确把旧 `none` 全部隔离未并入 raw。

**volume / amount 单位实测（直接跨表 `JOIN stock_daily_raw USING (stock_code, trade_date)`）**：

- `adj='none', source='baostock'`：与 `stock_daily_raw` 内连接 31,314 行（`ts=1` 且 `close>0`），`sd.volume / r.volume` 中位数 **`1.0`**（31,309/31,314 精确相等），`sd.amount / r.amount` 中位数 **`1.0`**（31,314/31,314 相对差 `<0.001`）→ **`none` volume 为股、amount 为万元**。但其 `close` 与 `r.close` 精确相等只有 28,061/31,314（**89.6%**）、`open` 相等 28,214（90.1%）→ 说明这 6 个全市场日的 `stock_daily` 收盘/开盘与最终版 `stock_daily_raw` 有约 10% 的行存在上游修订或时点差，**即便如此也应优先用更干净、完整的 `stock_daily_raw`**。
- `adj='qfq', source='efinance'`：2023-01 重叠 77,911 个有效量额行 `sd.volume / r.volume` P01/P50/P99 = **`0.0099992 / 0.0100000 / 0.0100009`**；2025-06 重叠 102,556 行 = **`0.0099997 / 0.0100000 / 0.0100004`**；同时 `sd.amount / r.amount` P50 = **`1.0`**（P01 `0.99999998`、P99 `1.00000003`）→ **efinance `volume` 是「手」（需 ×100 才为股），`amount` 是「万元」**。在全历史 2010–2026 各年用 `(amount*100/volume)/close` 检验，`P10` 稳定在 `0.991`～`1.028`（即 `m≈1` 股票群处 1.0，不随时间切换到 `0.01` 量级）→ efinance 行跨 2010–2026 **统一是手**，并未完成 #79 计划的存量 ×100 归一（`CONTEXT.md:109-111` 规定库内标准 volume 为股、东财手 ×100，但 legacy 表实测未归一）。
- `adj='qfq', source='tencent'`：全量重叠 467,850 个有效行 `sd.volume / r.volume` P01/P50/P99 = **`0.999979 / 1.0 / 1.000023`**，`sd.amount / r.amount` 中位 `1.000000001`（467,850/467,850 在 1% 容差内相等，0 行满足「元 vs 万元」比值）→ **tencent `qfq` volume 为股、amount 为万元**（其中有 54,598 行 `volume % 100 != 0`，集中在科创板等按股交易，故不可假设全是 100 整数倍；用比值分布判断为股）。
- **结论**：`qstock.stock_daily` 存在**按 `source` 划分的 volume 手/股混用**（efinance 手 vs tencent/baostock 股），而 `amount` 统一为万元。这与 #156 描述不同：**#156（OPEN）实际指的是 `market_snapshot` 的 efinance 手/股混用**（`gh issue view 156` 正文明确写 `market_snapshot` 5,923 行、`2026-10-13`、全 `source='efinance'`）——那 5,923 行**原封不动就在 `qstock.market_snapshot`**，本票实测其与 `stock_daily_raw` 重叠的 5,212 行 `ms.volume/r.volume` 中位 **`0.01`**、`ms.amount/r.amount` 中位 **`1.0`**，坐实 #156 原数据仍在 `qstock` 且未被修复，而 `qstock_prod.market_snapshot` 已是另一批 `tencent` 行（见 §2.5）。

**非正价 #152 落点与跨期分布（`adj='qfq', source='efinance'`）**：

| 时期 | 总行数 | `close IS NULL OR close <= 0` 行数 | 非正价涉及股票数 | `volume=0` 行数 | `volume IS NULL` 行数 |
|---|---:|---:|---:|---:|---:|
| `pre2011`（1991–2010） | 4,079,559 | **587,200** | 597 | 79 | 0 |
| `2011` 全年 | **500,850** | **13,777** | **121** | 0 | 0 |
| `2012`–`2026`（实际非正价止于 `20210714`） | 12,937,951 | **68,584** | **210** | 963 | 0 |
| 合计 | 17,518,360 | **669,561**（精确等于 #152 的 669,561） | — | 1,042 | 0 |

注：分股票去重统计确认 `2011` 非正价涉及 **121 股**、`2012–2026` 非正价涉及 **210 股**，最晚非正价日期 **`20210714`**，与 #152 原文「最晚日期 2021-07-14」精确吻合。#152 的非正价存量数据就在 `qstock.stock_daily`，从未被隔离或清除。另外 `stock_daily` 的 OHLC 列是 **`float4`**（32 位浮点），存在 7 位有效数字舍入；`qfq/baostock` 的 15 行 `volume` 全为负值（负 `volume` 异常）。

#### 2.2.4 efinance qfq 是「差额法」而非乘数法——不能当 `raw_close` 或 `m_t`

在 `qstock` 内部直接连接 `stock_daily`（efinance `qfq`）与 `stock_daily_raw`（同库 PK join）实测：
- 2024-01 选 40 只股票（样本 `858` 个重叠交易行，要求 `close>0, volume>0`）：`(sd.close - r.close)` 差值 P05/P50/P95 = **`-3.9245 / -0.0900 / +2423.5124` 元**（P95 高达 +2,423 元，来自大比例送转或异常映射股票的价格层级差）；按股票分组要求 ≥15 行计算标准差，**段内 `close_ef - close_raw` 标准差 `<1e-4`（差额恒等）的有 34/40 股**，而 **`close_ef / close_raw` 标准差 `<1e-4`（乘数恒等）的只有 14/40 股**。在除权事件日，差额法要调整的是减项 `D_t`（`qfq_ef = raw - D_t`），乘数 `m_t` 会随 `D_t/raw` 逐日波动，因此 **`qfq_ef/raw` 不是分段常数，不能当 `m_t`；`close_ef` 也不能直接当 `raw_close`**。
- **`change_percent` 不是 raw `pctChg`**：2023-01 内连接 77,927 行（raw `tradestatus=1`），`sd.change_percent` 非空 77,927 行，但与 `r.change_percent` 差 ≤`0.011` 个百分点的只有 **29,736 行（38.16%）**——约 **61.84%** 与真实 raw 日收益不一致。典型实例（`600519` 除息日 `20150717`）：`stock_daily` efinance 在 `20150715/16/17/20` 的 `close` 为 **`-73.31 / -73.01 / -69.47 / -72.65`**（负价！），`change_amount` 为 `2.01 / 0.30 / 3.54 / -3.18`（恰等于当日负价与前日负价之差），`change_percent` 给的是 **`2.67 / 0.41 / 4.85 / -4.58`**；而真实 `20150717` raw `pctChg`（#397 §2.2.3 实测）是 **`+1.5796%`**。原因是差额法在负价区间用负价格差/负前收算出的「涨跌幅」产生符号与数值双重失真。
- 此外 `stock_daily` 的 `tradestatus` 列在**所有 `qfq` 行（efinance 17,518,360 + tencent 498,025 + baostock 15）中 100% 为 NULL**（`ts_nonnull=0`），只有 `adj='none', source='baostock'` 的 31,373 行有 `tradestatus`；全表无 `is_st` 列、无 `preclose` 列。

#### 2.2.5 `qstock.stock_daily_raw` 详查：高可信的 2023–2026-11 raw 底座

- **代码与日期格式**：`stock_code` 为 6 位纯数字字符串（无 `sh.`/`sz.` 前缀），5,375 个 distinct 代码的两位前缀精确分布为 **`60`: 1,756、`00`: 1,560、`30`: 1,437、`68`: 622**（合计 5,375，**无 `920/83/81` 北交所**）；`trade_date` 为 `text` `yyyymmdd`。
- **量额单位与量级**：`source` **4,797,979/4,797,979（100%）为 `'baostock'`**；交易行（`tradestatus=1` 且 `volume>0, amount>0, close>0` 共 4,786,707 行）的 `(amount*10000/volume)/close`（若 `volume` 为股、`amount` 为万元即 VWAP/收盘价）P01/P50/P99 = **`0.9637 / 1.00031 / 1.0351`**（分年中位数 2023–2026 均在 `1.00002`–`1.00054`）→ **`volume` 是股、`amount` 是万元**，与现行 `019_stock_daily_raw.sql` 口径完全一致。`turnover_rate` 为百分数原值（例：`000001` `20230221` `volume=99,049,499` 股、`turnover_rate=0.5104`）。
- **数据质量评分：A（高可信原始价量）**：
  - **交易日轴内部完整率 100%**：对全部 5,375 只股票在各自 `[min(trade_date), max(trade_date)]` 内对照 `qstock_prod.index_daily` `000001` 交易日历（`20221230`–`20261117` 共 938 个开盘日），期望股票日合计 **4,797,979**，实际行数合计 **4,797,979** → **内部交易日缺行 = 0，存在内部缺日的股票数 = 0**。
  - **价格自洽率 100%**：在全部 **4,786,707** 个 `tradestatus=1` 且 `close>0, preclose>0` 行上，`abs(change_percent - (close/preclose - 1)*100)` 最大值 = **`0.00005000000002` 个百分点**（纯 `pctChg` 4 位小数舍入），`change_percent` NULL 数 = **0**。
  - **跨库与 prod qfq 对拍一致**：见 §2.2.7，12 个代表除息/非除息样本及 200 股 185,526 行段内检验全部证明其 `close/preclose` 为真实不复权价格。
- **必须披露的小比例瑕疵与字段缺口（不粉饰）**：
  - **`is_st` 列不存在**（DDL 无此列；#412 所述 `stock_daily_raw` 不含 `isST` 的问题在旧表同样存在）。
  - `tradestatus` 分布：`ts=1` **4,786,707 行**（其中 `volume` NULL 0、`volume=0` 0、`turnover_rate` NULL 0，100% 量额/换手齐全）；`ts=0` **11,272 行**（0.235%），其中 `volume IS NULL` **11,168**、`volume=0` **98**、**`volume>0` 有 6 行**（`amount` NULL 总数也是 11,168）。
  - **全部 7 个异常行明细**（6 行 `ts=0 & volume>0` 加上唯一 1 行 `close IS NULL`，后者同时是唯一的 `close` NULL/非正记录——严格 `close<=0` 非 NULL 行数为 **0**，`preclose` NULL/<=0 也仅这 1 行）：
    - `688065` `20230615`：`close=55.53, preclose=55.02, volume=353,426, amount=1,958.98, ts=0`
    - `300356` `20230620`：`close=0.88, preclose=4.56, volume=78,417,871, change_percent=-80.7018, turnover=19.5276, ts=0`（典型退市整理/摘牌期个股 `tradestatus` 与成交状态冲突）
    - `600647` `20240613`（`volume=2,621,826, ts=0`）、`600766` `20240613`（`volume=8,069,162, ts=0`）、`603133` `20240613`（`volume=6,181,300, ts=0`）、`002087` `20240613`（`volume=20,061,549, ts=0`）——同为 `ts=0` 却有数百万至两千万股成交（日期均集中在 `20240613`）
    - `300114` `20250217`：`open/high/low/close/preclose/volume/amount` 全 NULL，`ts=0`（唯一 OHLC NULL 行）。
  - **消费建议**：`ts=0` 不能单独作为唯一不可成交判据（这 6 行有真实成交），回测侧建议结合 `volume`/`amount` 是否非零与 #408 不可成交规则处理，并在 manifest 中保留原始 `tradestatus` 与异常标志列。

#### 2.2.6 `stock_daily_hfq`、`stock_adjust_factor`、`stock_factor_state` 口径与陷阱

- **`stock_daily_hfq`（4,573,186 行 / 5,345 股）是派生表，不是独立 raw**：
  - 依据 ADR 0018（`docs/adr/0018-adjustment-shadow-and-price-reader.md:16-17,30`）：`hfq = raw × F`（`F = B/B0` 窗口归一因子），`20221230` 的 D-1 raw 行按规则不进 `hfq`（4,797,979 raw 减 `20221230` 的 4,906 行 = 4,793,073 窗口内 raw，仍比 hfq 多约 22 万行，因为 31 只 `baseline_factor IS NULL`/`last_rebuilt_at IS NULL` 未重建股及部分窗口未产出 hfq 的股票未生成 hfq；实测 `hfq` 的 `(stock_code, trade_date)` 在 `stock_daily_raw` 中找不到键的行数为 **0**）。
  - 抽样核验：`20230103` 重叠 4,902 行 `hfq.close = raw.close`（`factor_cum=1`）4,902/4,902，`max|hfq.close - raw.close*hfq.factor_cum|` = **`0.0`**；`20250102` 重叠 4,832 行 `max|hfq.close - raw.close*factor_cum|` = **`2.41e-8`**（numeric 10 位小数舍入），`max|hfq.close/raw.close - factor_cum|` = `5e-11`。因此 **`hfq` 完全不能补充 `stock_daily_raw` 之外的 raw 观测**。

- **`stock_adjust_factor`（17,615 行 / 4,445 股）的 `factor_cum` 是 `backAdjustFactor` `B`，且只存 `20230106` 起的变化日**：
  - `source` 100% 为 `'baostock-adjust-factor'`，`kind/detail/reg_date` 全 NULL。
  - 对照本地 CSV `baostock_adj_143/raw/p1_adjust_600519.csv`（列 `code, dividOperateDate, foreAdjustFactor, backAdjustFactor, adjustFactor`）：`600519` 在 `stock_adjust_factor` 的 7 行 `ex_date` 为 `20230630(6.889798), 20231220(6.969311), 20240619(7.113689), 20241220(7.224927), 20250626(7.366525), 20251219(7.491968), 20260626(7.669257)`，与 CSV 中的 **`backAdjustFactor`** 逐值完全相等（如 `2023-06-30` CSV `foreAdjustFactor=0.898366, backAdjustFactor=6.889798` → `6.889798/7.669257 = 0.898366`）。这直接证实 `stock_adjust_factor.factor_cum` 存的是 **baostock `backAdjustFactor`（后复权累计因子 `B`）**，且仅写入 `B` 发生变化的日期（ADR 0018:20「与上一个事件 B 相等的行不写事件表」）。
  - 与 `stock_daily_hfq.factor_cum` 不同：内连接 16,127 个 `(stock_code, ex_date)` 中 **16,107 行不等**（因 `hfq.factor_cum` 是窗口归一 `F=B/B0` 而前者是 `B`）。且新模型 ADR 0021（`docs/adr/0021-raw-qfq-event-reanchor.md:45-46`）明确 `qfq` 只由相邻 `foreAdjustFactor` 计算，`backAdjustFactor` 不参与现役前复权或交叉核验。
  - **三个不能单独用它反推 `m_t` 的原因**：
    1. **窗口起点截断**：第一行 `ex_date` 为 `20230106`，窗口内没有事件的股票无行；且对 `t` 落在 `20230101` 到该股首个记录 `ex_date` 之间（例如 `000001` 首个 `ex_date` 为 `20230614`，则 `20230101`–`20230613` 共约百个交易日的 `B(t)` 前段值）**表中没有前一段 `B` 值**。实测 `stock_factor_state.baseline_factor` 也不能补这段（多股 `baseline_factor=1.0` 或锚在更晚重设日，与 `B_implied(20230103)` 中位相对差达 **7.14%**、最大 `25.7%`）。
    2. **存在伪事件/非真实除权行**：`000002` 在表中只有 2 行 `20230825`（`135.886551`）与 `20250109`（`134.284605`）——`B` 在 `20250109` 反而下降 1.18%，但用真实 `raw` 与 prod `qfq` 算出的 `m_actual` 在 `20250108`、`20250109`、`20250110` 全为 `1.0`（万科 `2023-08-25` 分红后多年未再分红，`m` 此后恒为 1，生产 `qfq_anchor_date='20261201'`、`value_origin='upstream_qfq'`）。用 `B` 链乘推 `m` 在 `000002` 上产生 **1.19% 误差**；在 200 股样本中其余 199 股 `m_pred` 与 `m_actual` 最大相对误差中位仅 `4.41e-7`，但只要有这类坏行就不能盲信。
    3. **状态表未完成清理**：`stock_factor_state` 5,375 行中 `rebuild_pending=True` **32 股**、`baseline_factor IS NULL` **31 股**、`last_rebuilt_at IS NULL`（从未完成本地重建）**31 股**；#164 `summary.json` 也记录 `status='partial_error'`、454 个 pending repairs 及 `baseline_unverified=442` 的历史遗留（后经修复剩 32 股 pending）。

#### 2.2.7 `qstock.stock_daily_raw` 与 `qstock_prod.stock_daily_qfq` 跨库抽样对拍（内存按键对齐）

**样本明细（12 个已知除息日与非除息日，`m_t = close_q / close_raw`）**：

| 股票 | 交易日 | 事件性质 | `raw_close` | `raw_preclose` | `prod close_q` | `prod preclose_q` | `m_t = q_c/raw_c` | `change_percent`（raw 与 qfq 完全相等） |
|---|---|---|---:|---:|---:|---:|---:|---:|
| `600519` | `20230629` | 除息前一日 | 1713.71 | 1728.38 | 1490.589651898 | 1503.3496580795 | `0.86980274` | -0.8488 |
| `600519` | `20230630` | **除息日** | 1691.00 | 1687.80 | 1493.4163990445 | 1490.5903005957 | **`0.88315577`** | 0.1896 |
| `600519` | `20231219` | 非除息日 | 1675.00 | 1662.00 | 1479.2859068005 | 1467.8048818521 | `0.88315577`（段内不变） | 0.7822 |
| `600519` | `20231220` | **除息日** | 1649.79 | 1655.89 | 1473.8369675387 | 1479.2863917091 | **`0.89334822`** | -0.3684 |
| `600519` | `20250625` | 除息前一日 | 1435.86 | 1437.20 | 1329.7685136039 | 1331.0095049319 | `0.92611293` | -0.0932 |
| `600519` | `20250626` | **除息日** | 1420.00 | 1408.26 | 1340.8553306555 | 1329.7696675696 | **`0.94426432`** | 0.8337 |
| `000001` | `20250611` | 除息前一日 | 11.85 | 11.81 | 10.6584351000 | 10.6224572600 | `0.89944600` | 0.3387 |
| `000001` | `20250612` | **除息日** | 11.68 | 11.49 | 10.8346833600 | 10.6584342300 | **`0.92762700`** | 1.6536 |
| `600000` | `20250623` | 除息前一日 | 13.31 | 13.02 | 12.3354684200 | 12.0667016400 | `0.92678200` | 2.2273 |
| `600000` | `20250624` | 普通日 | 13.31 | 13.31 | 12.3354684200 | 12.3354684200 | `0.92678200`（不变） | 0.0000 |
| `000002` | `20230824` | 除息前一日 | 13.71 | 13.82 | 13.0400060100 | 13.1446304200 | `0.95113100` | -0.7959 |
| `000002` | `20230825` | **除息日**（`raw_pc=13.04` 为真实除权参考价） | 13.44 | 13.04 | 13.4400000000 | 13.0400000000 | **`1.00000000`** | 3.0675 |

注：`600519` 当前锚为 `20261218`（`local_reanchor`），`000001`/`600000`/`000002` 为 `20261201`（`upstream_qfq`）——`m_t` 各自相对其当前 `qfq_anchor_date` 自洽。

**全样本段内恒定性与 `preclose` 同乘数验证（200 股 / 185,526 行）**：
- 按 `stock_adjust_factor` 相邻 `ex_date` 划分区间（含首事件前段单独检验），在 prod `adjustflag=2` 且 `qfq_anchor_date IS NOT NULL` 的干净行上计算 `m_actual = close_q/close_raw`：共 **991 个含 ≥2 行的区间，`max(m)-min(m)` 相对中位数 `<5e-5` 的比例为 `991/991`（100%），200/200 只股票全部区间满足**；首事件之前的 `20230103`–首 `ex_date` 前段单独检验 **198/198 段** `m` 同样恒定。
- 在 50 股上检验 `preclose_q/m_actual` 与 `raw_preclose` 的相对差：最大仅 **`2.19e-11`**（即 `preclose_q/preclose_raw` 与 `close_q/close_raw` 相同，证明 `raw` 的 `preclose` 是真实除权参考价）。
- **精确共同键覆盖（决定需求 b 可用规模）**：在 `[20221230, 20261117]` 上按 5 个年度区间精确比较 `qstock.stock_daily_raw` 键集与 prod 干净 qfq 键集，结果每个区间 `raw_keys` 都严格包含全部 `clean_qfq_keys`（交集数 == `clean_qfq_keys` 数，差集为 0）：

| 子窗口 | `qstock` raw 键数 | prod 干净 qfq 键数（`af=2` 且锚非空） | 共同键数（可直接算精确 `m_t`） |
|---|---:|---:|---:|
| `20221230`（D-1） | 4,906 | 4,728 | **4,728** |
| `2023` | 1,212,196 | 1,172,523 | **1,172,523** |
| `2024` | 1,236,574 | 1,203,763 | **1,203,763** |
| `2025` | 1,251,474 | 1,228,726 | **1,228,726** |
| `2026-01-01`–`20261117` | 1,092,829 | 1,077,915 | **1,077,915** |
| **合计** | **4,797,979** | **4,687,655** | **4,687,655（5,166 只股票）** |

- **含义**：
  1. 在 `2022-12-30`–`2026-11-17` 上，**`m_t` 可直接取 `close_q / close_raw`**（10 位小数精度），不必碰 `stock_adjust_factor` 的坏 `B` 行，也不受首事件前 `B` 缺失影响；VWAP 折算公式 `vwap_qfq = (amount*10000/volume) * (close_q/close_raw)` 在这 **4,687,655 个干净股票日**上直接精确成立（分子分母相消后 `vwap_qfq = amount*10000/volume * m_t`）。
  2. 若要锚定到任意历史时点 `t0`（PIT 锚）消除 #397 §3.2 的非 PIT 逐股 `K_i` 对 `DELTA(CLOSE,n)` 的排名扭曲，由于 `close_q(t) = close_raw(t) * m_now(t)` 而 `m_now(t)/m_now(t0) = m(t; t0)` 是相对 `t0` 的标准前复权乘数，故 **`P_PIT(t; t0) = close_raw(t) * (m_now(t)/m_now(t0)) = close_q(t) * (close_raw(t0)/close_q(t0))`** 在 `t, t0` 均落在本地干净重叠段且窗口两端间无跨隔离断点时严格成立，且 `P_PIT(t0; t0) = close_raw(t0)` 回到当日真实 raw 价（#397 非 PIT `DELTA` 扭曲即因此消除）。**前提仍是 `t0` 及窗口内日期都有本地 raw——`2022-12-30` 之前没有，故 2012–2022 窗口仍须外部补 raw 或因子。**
  3. 对 `qfq_anchor_date='20261201'` 的股票在 `20261117` 上 `m_now(20261117)` 实测：4,971 股 `m≈1`、**95 股 `m<1`**（`anchor_other` 中另有 99 股 `m<1`）——这 95 股在 `20261118`–`20261201` 期间发生过除权事件，使 `20261117` 相对 12-01 锚 `m<1`。这正是为什么 `m_t` 直接比值法能正确处理尾部（它用的是当日真实 `m`），而只用窗口终点单一锚简单外推会出错；同时也提醒拼接 `20261117`（`qstock` raw）与 `20261202` 之后 raw 时，`m_now(t)` 始终相对同一 prod qfq 当前锚定义，天然可比。

---


### 2.2.8 `qstock` 退市股覆盖与 efinance `stock_daily` 幽灵行详查（支撑结论 6、7）

把 `qstock` 内每股分组首末日期（按年切片走 `idx_stock_daily_date` 索引精确汇总，合并后 5,920 个 `qfq` code）与 `qstock_prod` 的 `stock_daily_qfq` 5,227 股、`stock_list` 及 `sw_industry_class` 沪深 `0/3/6` 代码（5,575 个，#397 口径）在 Python 内存比对：

- **基准参照集**：#397 的 353 个「申万字典出现过、但 `stock_daily_qfq` 整表 0 行」的沪深代码（本票在 prod 重算：`sw_codes (0/3/6)` = 5,575，`5,575 - (5,575 ∩ 5,227)` 得 **353**，与 #397 完全一致）。注意按 #397 §5.2/§5.5，申万 `effective_date` 无调出日期且包含早已退市股的首次归属行，因此 353 是**申万字典参照缺失集**，不等于交易所官方退市股完整全集（严格全集须外部含 `status=0` 历史清单，见 §4.4）。
- **151 只在 `qstock.stock_daily_raw` 有真实 baostock raw 的退市参照股**：
  - `stock_daily_raw` 5,375 股中 **5,224 股在 prod `stock_daily_qfq` 有行**，另外 **151 个沪深代码（首字符全为 `0/3/6`）在 prod `stock_daily_qfq` 0 行**（两位前缀分布：`00`: 66、`60`: 56、`30`: 26、`68`: 3）。
  - 这 151 个代码 **151/151 不在 prod `stock_list`**，且 **151/151 属于上述 353 个申万缺失参照代码**（占 353 的 **42.78%**）。源码 `src/qstock_cli/adapters/baostock_adapter.py:54,63` 明确 `status` 列 `"1"` 为上市、`"0"` 为退市并过滤 `status != "1"`（#397 §2.5 用此解释幸存者偏差）；prod `stock_list` 对停牌但 `status="1"` 的股票是保留的（12-18 报告 `docs/research/2026-12-18-fuyao-hithink-finance-api.md:32` 实测 5 只停牌股仍在库内清单），因此这 151 个不在 prod `stock_list` 且 raw 尾日早于 `20261117` 的代码符合**终止上市/退市类代码**画像。其中 1 只 `601059`（`stock_list` 内 `akshare` 旧名为 `信达证券`，`min_d='20230201', max_d='20261016'`）在 prod `stock_list` 同样 0 行、raw 自上市首日 `20230201` 起完整至 `20261016`（其公司行为是合并终止上市还是其他原因未查公告，列入 §6 V6）。
  - 其余 150 只本地 raw `min_d` 全为 `20221230`（D-1 起回补），即**它们在 `2022-12-30` 之前的全部上市历史（2012–2022 段）在本地 raw 中不存在**；它们的 `max_d` 全部在 `20230215`–`20261112` 之间（均早于 `20261117`，晚于 2022-12-30 退市，与 #397 只抓到 3 只 2026-12 上旬退市股形成对照）。
  - 151 只在 `[max(min_d,'20221230'), max_d]` 内对照交易日历的期望股票日合计 **62,674**，实际行数合计 **62,674** → **退市后前段截断（左截断）存在，但各自本地 raw 覆盖段内部交易日零缺行**；143/151 行数 >100。已知交叉验证：`600200`（`600200` 在 #397 中注明 2025-12-30 退市、prod qfq 0 行）在 `qstock.stock_daily_raw` 有 **727 行 `20221230`–`20251230`**，raw 尾日精确等于退市日；`000016`（2026-10-22 退市，prod qfq 0 行）有 **920 行 `20221230`–`20261022`**。
- **`qstock.stock_daily` efinance `qfq` 的「退市股」代码多数不可用（已证实）**：
  - 5,855 个 `efinance qfq` 代码的 `max_d` 分布 Top：`20260611`（**5,511 只**）、`20261013`（**107 只**）。全表 `trade_date > '20260611'` 的 `efinance qfq` 行一共只有 **2,963 行，且全部落在这 107 只代码上**；这 107 只代码 **107/107 不在 prod `stock_daily_qfq`**、107/107 都在 353 申万缺失参照集内。
  - **不是原退市股行情的实证**（区分「已证实」与「具体错配标的推断」）：以 `000003` 为例，`qstock.stock_list` 中其名称是 **`PT金田A`**（`source='efinance'`，PT 股票早已终止上市交易数十年），但 `stock_daily` 却有从 `19920221` 到 `20261013` 共 **8,436 行**连续日线（`20261012` `close=305.0`、`20261013` `close=309.1`），而同一时期 `stock_daily_raw` 对它 **0 行**；`000015`（`PT中浩A`）`20261013` 收 `3378.71` 元、`000047`（`ST中侨`）收 `3710.91` 元、`000018`（`神城A退`）收 `5466.12` 元——早已停止交易的股票名称挂着连续到 2026-10 的价格序列，且价格呈大盘指数点位量级（推断是 efinance 对失效代码回退映射到了同数字的指数/其他证券代码，如 `sh.000xxx` 指数，**具体被映射到哪个指数代码未逐一官方核对，列入 §6 V8 待验证**；但「这些行不是原退市 A 股真实行情」已由上述退市后连续交易与指数点位量级直接证实）。另有 `000024`（`招商地产`）只剩 `20261013` 单行 `close=1.2554, volume=0` 的残留记录。
  - **与权威 `stock_daily_raw` 尾日对拍的 150 只重叠缺失参照股**（同时有 ef `qfq` 和 baostock `stock_daily_raw`）：
    - ef `max_d` **晚于**真实 raw 最后交易日 `raw.max_d`：**44 只**，这 44 只在 `raw.max_d` 之后仍有 **7,959 行** efinance `qfq` 行（例：`000005` 真实尾日 `20240426` vs ef 到 `20261013` 多 **594 行**；`000150` 真实尾日 `20230609` vs ef 到 `20261013` 多 **807 行**；`000038` 多 **786 行**；`000040` 真实尾日 `20250430` vs ef `20261013` 多 **350 行**；另有部分仅多 1 行异常尾点）。这 **7,959 行是确定的退市后幽灵/错配行**。
    - ef `max_d` 与 `raw.max_d` 精确相等：仅 **7 只**；ef `max_d` **早于**真实 `raw.max_d`（提前截断）：**99 只**。例如 `603056` ef 止于 `20260120` 而 raw 到 `20260330`，`600213` ef 止于 `20240815` 而 raw 到 `20241017`。
  - 337 个 SW 缺失参照代码（在 ef 中出现者）中 ef `max_d='20261013'` 的 107 只 vs `<20261013` 的 230 只（合计 337 只）：`<20261013` 的 230 只虽然都有 ≥250 行，但同样存在左截断/尾日偏差与差额法负价（337 只中全历史含非正价的股票需逐只过滤），且 **所有 `stock_daily` qfq 行 `tradestatus` 100% NULL、无 `is_st`**。
- **`tencent qfq` 对退市股覆盖的增量为 0**：
  - `tencent qfq` 5,592 股中不在 prod qfq 的共 **370 个代码**：其中 **354 个是 `92` 前缀北交所代码**（默认 Universe 排除北交所）；剩下 **16 个沪深代码**（如 `000004` `20260623`–`20260713`、`000016`、`002808` 等）**16/16 全部已经包含在上述 151 只 `stock_daily_raw` 退市代码中**，且 16/16 的 `raw.max_d < 20261117`。即 tencent 段没有带来任何一只 `qstock.stock_daily_raw` 之外的沪深退市股。

### 2.3 `qstock2`、`appdb`、`postgres`、`noasasme` 及老系统 SQLite 文件

- **`qstock2`**（库大小 9,557,695 字节 ≈ 9.56 MB，owner `noasasme`）：含 **27 张** `public` 表，DDL 同时混有现役表（`stock_daily_qfq`、`stock_minute60_*` 等）与 legacy 表（`stock_daily`、`stock_adjust_factor`、`stock_daily_hfq`、`stock_factor_state`、`stock_adjustment_switch_state`），说明它是在某一时期通过全量 DDL 初始化出来的测试/临时目标库。实测 `stock_daily`、`stock_daily_raw`、`stock_daily_qfq`、`stock_adjust_factor`、`stock_daily_hfq`、`stock_factor_state`、`stock_list`、`index_daily`、`zt_pool` 的 `count(*)` **全部精确为 0**，所有 27 张表 `pg_relation_size` 均为 **8,192 字节**（空表），`reltuples` 为 `-1`。**没有任何可复用行情或因子数据**。
- **`appdb`**（库大小 19.52 MB，owner **`dbuser`**，与其他 `qstock*` 库 owner `noasasme` 不同）：16 张表中混有外部业务表 `posts`（`reltuples` 估计 599）、`images`、`recommended_stocks`、`post_analysis_relations`、`analysis_conclusions` 与 `q_stock_skills` 早期行情表。`stock_daily` 精确 **281 行**（`600519` 268 行 `20250716`–`20260820`、`000001` 13 行 `20260803`–`20260819`；`adj='qfq'`；列结构为早期 17 列无 `tradestatus`）：
  - 单位实测：`baostock` 行（258 行）`close` 为 qfq（例 `600519` `20250716` `close=1355.3324, volume=2,128,605, amount=3,006,882,578.86`）→ `volume` 为**股**（茅台股数量级），`amount` 为**元**（未复权成交额，30.07 亿元）；`efinance` 行（23 行）`amount/volume/close` 比值中位 `99.83` → `volume` 为**手**、`amount` 为**元**。其 `volume` 同样手/股混用、`amount` 为元而非现役万元口径，且只有 2 只股票，无复用价值。`market_snapshot` 5,900 行全为 `20260820` `efinance` 单日快照。
- **`postgres` / `noasasme`**：两库 `public` 均 **0 张用户表**（库大小均为默认 ~7.98 MB）。
- **老系统 SQLite 文件（非 PG，只读核对）**：
  - `/Users/noasasme/Documents/workspace/project_q_stock/q_stock_analysis/data/stock_analysis.db`（9,326,592 字节，文件修改时间 2026-05-13）：复制到 scratch 临时副本只读核查，共 29 表；`stock_daily` **13,469 行 / 36 个 `code`**，日期 `2024-04-30`–`2026-05-11`（`date` 带连字符格式），含 `399006` 指数与个股混存，`data_source` 如 `EfinanceFetcher`，无 `adj`/`is_st` 列，附大量本地预计算均线/指标列；另有 `.bak.20260430_*` 两个更旧的 2.4MB/1.2MB 备份文件。
  - `/Users/noasasme/Documents/workspace/daily_stock_analysis/data/stock_analysis.db`（主文件 6,569,984 字节 + WAL 123,632 字节；复制三件套到 scratch 后读取）：`stock_daily` **9,909 行 / 27 个 `code`**，日期 `2024-04-30`–`2026-05-07`（同结构、同源）。
  - 两者均只有约 30 个证券的短窗口缓存，且最后更新在 2026 年 5 月（7 个月前），**对 2012–2026 全市场 raw/因子无任何实质贡献**。（原文件与 WAL 全程未动，操作对象仅为 scratch 内副本。）

### 2.4 `qstock_test_qfq` 基准库与其余 `qstock_test_*` 库

#### 2.4.1 `qstock_test_qfq`（3.34 GB）——除了 prod 外最重要的 qfq 基线与 12 月初 3 天 raw 来源

精确只读实测（27 张表）：

| 表 / 指标 | 实测值 |
|---|---|
| `stock_daily_qfq` 总行数 / 股票数 | **13,084,729** 行 / **5,225** 只 |
| 日期范围（`trade_date` `text`） | **`20120104`–`20261204`**（主键 `(stock_code, trade_date)`，日期索引在 `idx_stock_daily_qfq_date`；首末日期走索引 `ORDER BY ... LIMIT 1`） |
| 按 `(adjustflag, value_origin)` | `(2, upstream_qfq)`：**13,062,317** 行（`20120104`–`20261204`）；`(3, upstream_qfq)`：**6,759** 行（`20120104`–`20260424`）；`(2, raw_identity)`：**15,653** 行（`20261202`–`20261204`）。合计精确 13,084,729 |
| `qfq_anchor_date` 分布（锚 → 行数 / 股票数） | `20261201`：**12,989,757 行 / 5,148 股**；`20261202`：8,717 行 / 6 股；`20261203`：14,236 行 / 6 股；`20261204`：9,973 行 / 7 股；`NULL`：**62,046 行 / 58 股**（即 `prod` 58 只混合股总行数 62,800 减去 `20261207`–`20261223` 13 天的 `58×13=754` 行：`62,800 - 754 = 62,046`，与 prod 58 股完全同源） |
| `is_st` 与 pending | `is_st IS NULL` 共 **15,653** 行，且 **`trade_date <= '20261201'` 的 `is_st IS NULL` = 0**（这 15,653 个 NULL 行恰好就是 `20261202`–`20261204` 的 15,653 行 `raw_identity`，二者一一对应、全部 `raw_identity` 行 `is_st` 均为 NULL）；`adjustment_status IS NOT NULL` = **0 行（pending=0）** |
| `stock_daily_raw` | **15,674 行 / 5,225 股**：`20261202` 5,225 行、`20261203` 5,225 行、`20261204` 5,224 行；`min/max(updated_at)` = `2026-12-08 19:02:17` ～ `2026-12-08 19:06:20+08`（冻结于 12-08 导入，之后未再变） |
| `stock_qfq_event` | **18 行**，`ex_date` `20261202`–`20261204` |
| `stock_list` | **5,582 行**，`source='akshare'`，`updated_at` 全为 `2026-12-02 11:21:53`（与 #223 冻结族 `stock_list.jsonl.gz` 5,582 行同源时点，见 #397 §0.2；此后未刷新） |
| `stock_daily` / `stock_adjust_factor` / `stock_daily_hfq` / `stock_factor_state` | 精确 **0 / 0 / 0** / `reltuples` 约 -1 空页（4 张 legacy 表均无 raw/因子历史） |
| `stock_daily_qfq.max(updated_at)` | `2026-12-09 09:35:29`（12-09 后 15 天无写入；AGENTS.md 规定该库为 qfq 测试基准库「不随专用测试库销毁」，但仍允许经固定 CLI 做基准变更 → 不是绝对只读档案） |

**与 `qstock_prod.stock_daily_qfq` 的差异与可用性**：
- 股票集合：prod 比 `qstock_test_qfq` 多 **`301639`（`20261223` 首日上市）和 `301661`（`20261208` 首日上市）** 2 只股票，其余 5,225 只完全相同。
- 锚更老更整齐一些（`20261201` 锚覆盖 5,148 股，prod 为 5,066 股；prod 后来重锚/refresh 推进了更多股票到 12-08 之后），且 `pending=0`；但仍含同样 58 只混合隔离股（6,759 行 `adjustflag=3` 原样在其中）、`20261202`–`04` 的 `is_st` NULL，以及**共同的非 PIT 锚（主锚 2026-12-01）**与 `2012` 起幸存者偏差。
- 它的 `stock_daily_raw` 精确补上 **`20261202`–`20261204` 三个交易日全市场 raw**（15,674 行），这是 `qstock`（止于 11-17）与 `qstock_prod`（起于 12-07）之间唯一的现成全市场 raw 桥。同一批 15,674 行 raw 也原样保存在 3 个本地 `.dump` 中（见 §3.2），多重互证一致。

#### 2.4.2 其余测试库行情表小结

- 有非零日线但极小的库已在 §2.1 表列出：`qstock_test_qfq_smoke`（`000001`、`600519` 自 `20050104` 起 10,626 行 qfq——**这是全 PG 实例中唯一的 2012 年前个股 qfq 表内数据，只有这 2 只**，且 `stock_daily_raw` 为 0）、`qstock_test_qfq_2012`（同 2 股 `20120104` 起 7,224 行 qfq）、`qstock_verify_354`（10 股 qfq 36,230 行 + 5 股 raw 1,170 行；5 只 raw 股 `000967, 002078, 300245, 600187, 600708` 在 `20260105`–`20261221` 共 234 个交易日各 234 行——其中包含三库全市场 raw 缺失的那 **10 个缺口日**，但每缺口日只有这 **5 只股票**有 raw，合计 50 行）。
- `qstock_test_309` 仅有三大财务报表各约 241–243 行与 1 行 qfq；对日线 raw/复权无贡献。
- 其余 `qstock_test_354`、`qstock_test_377`、`qstock_test_close_20261222`、`qstock_test_313`、`qstock_test_qfq_probe_225`、`qstock_test_merge`、`qstock_test_direct_223_*`、`qstock_test_zt_229_*` 的日线/复权表全部 **0 行**（部分库有 `zt_pool`/`market_boards`/`lhb` 等小规模盘面数据，日期在 2026-11～12 局部几天，非全历史 raw）。

### 2.5 `qstock_prod` 补充边角核查（不重复 #397 已做的全表扫描）与一处文档纠偏

遵循题意「避免重复做 #397 已做完的 `qstock_prod` 全表扫描」，本票只查了辅助/边角表与精确小表计数：

| 表 / 指标 | 本票只读实测结果 | 对 raw / 因子输入的含义 |
|---|---|---|
| legacy `stock_daily` / `stock_adjust_factor` / `stock_daily_hfq` / `stock_factor_state` | 精确 `count(*)` 全部 **0** | 与 #397 一致 |
| `stock_minute60_raw` / `stock_minute60_qfq` | 精确 **0 / 0** | `docs/research` 与 `prod-backfill-20261224/result-summary.md` 均说明生产 60m 大回填（#351/#390）未执行，本地无生产 60m raw 可聚合日线 raw |
| `stock_weekly_qfq` | 精确 **2,757,698** 行 / 5,168 股，`20120106`–`20261218` | 本地派生周线（`local_derived`），输入为 qfq，不能当 raw |
| `stock_daily_raw` | **67,908** 行 / **5,226** 股，13 个交易日 **`20261207`–`20261223`**（逐日 5,223～5,225 行） | 与 #397 相同。首查 `reltuples` 曾显示 62,684，精确 `count(*)` 为 67,908（`reltuples` 是规划器估计，不可当精确行数）。`max(trade_date)`=`20261223` 由今日（12-24）上午 `files/prod-backfill-20261224` 回补确认（该目录 `result-summary.md` 载 12-22/12-23 raw 各 5,223/5,224 行、合计协议动作仅 42 次） |
| `stock_qfq_event` | 精确 **81 行**，`ex_date` `20261207`–`20261222` | 与 #397 一致（首查 `reltuples=52` 同样只是估计值；现无新事件入库） |
| `lhb_basic.close_price` | **非空行数 = `0`**（`WHERE close_price IS NOT NULL` 返回 `0`；`lhb_basic` 表本身有 3,913 行，`20261008`–`20261223`） | **对 #397 报告的纠偏提醒**：#397 §2.3.2 表格中「`lhb_basic.close_price` \| 3,913 \| `20261008`–`20261223`」一行列出的 3,913 其实是 `lhb_basic` 表的总行数，其 `close_price` 列在现库 **100% 为 NULL**。下游**不能**把 `lhb_basic` 当作局部 raw 收盘价补充源 |
| `market_snapshot` | 22,331 行，全部 `source='tencent'`，仅 **4 个采集日** `20261211`–`20261221` | 与 `stock_daily_raw` 重叠 20,892 行上：`latest_price` 与 `raw.close` 差 `<0.0051` 比例 **20,892/20,892（100%）**，`pre_close` 与 `raw.preclose` 相等也是 **20,892/20,892（100%）** → 证实 `market_snapshot` 现库价格是 **raw 尺度**，但这 4 天**全部落在 prod `stock_daily_raw` 已有窗口内，对补历史缺口贡献为 0**，且无 `is_st` |
| `zt_pool.latest_price` | `zt` 19,284 行（3,611 股）、`dt` 6,013 行、`zb` 6,303 行，日期 `20251219`–`20261223`；与 `stock_daily_raw` 重叠 1,291 行中 `abs(latest_price - raw.close) < 0.0051` 为 **1,291/1,291（100%）** | 证实池内价格为 raw（ADR 0024），但只覆盖涨停/跌停/炸板股票。在 10 个全市场 raw 缺口日（`20261118`–`20261201`）上，`zt_pool` 非空 `latest_price` 共有 **1,529 个不同 `(trade_date, stock_code)`**（`zt` 980 行、`dt` 233 行、`zb` 317 行，合计 1,530 池行，跨池去重后 1,529 个股票日）——只相当于约 10 天全市场（约 52,200 股票日）的 **2.93%**，只能作零星旁证，不能充当 raw 日线 |
| `index_daily`（基准与窗前交易日历） | 9 个指数全量实测：`000001` **8,781** 行（`19901219`–`20261223`）、`399001` **8,745** 行（`19910403`–`20261223`）、`399006` **4,022** 行（`20100601` 起）、`000016` **5,580** 行（`20040102` 起）、`000300`/`000905`/`000852` 各 **5,337** 行（`20050104`–`20261223`）、`000688` 1,691 行、`000680` 1,692 行。`trade_date < '20120101'` 段中 `000300/000905/000852` 各有 **1,701** 行 | ✅ **窗前基准指数点位/收益序列零上游已满足**（默认基准中证500 `000905` 自 `20050104` 起完整覆盖 2010-12～2011 窗前）；且 `index_daily` `000001` 提供精确历史交易日历用于计算窗前 `N` 交易日起点 |

---


## 3. 必查项 2：本地磁盘 `.dump`、冻结导出工件与本地缓存归档

### 3.1 磁盘查找范围与总体发现

按 §0.2 补查后的完整覆盖：

- **`.dump` 文件**：全机（`Documents`、`Downloads`、`Desktop`、主工作区及 `.venv/bin/files` 等）共 **24 个**，**100% 集中在** `/Users/noasasme/Documents/workspace/project_q_stock/q_stock_skills/files/` 下；全部是 PostgreSQL custom-format（TOC `Format: CUSTOM`），文件头 `Dumped from database version` 为 `18.3` 或 `18.7 (Postgres.app)`。没有找到任何 `.backup` 文件或包含价格的纯文本 `*.sql` / `*.sql.gz` 大备份（`adj-backfill-formal-backup-20261105/` 下只有 `schema_before.sql`（34 KB 纯 DDL）和 `collection_log_before.sql`（1.08 MB 纯 `collection_log` INSERT，无行情表）；`scripts/*.sql` 为现役 DDL/权限脚本）。
- **`.dump` 的源库归属**（读 TOC `dbname:` 头）：源库为 `qstock` 的仅 **4 个**（全部是 2026-11-06～11-09 针对 `stock_adjust_factor / stock_daily_raw / stock_daily_hfq / stock_factor_state / collection_log` 五表的专项备份，**不含 `stock_daily` 也不含 `stock_daily_qfq`**）；其余 20 个源库为 `qstock_prod`（12 月多个日期）或当时的 `qstock_test_*` / `qstock_test_direct_223_source` 测试库。**没有任何一个 dump 的源库是 #218 前的全量旧生产库**（`qstock` 全库 `pg_dump` 在本机不存在）。

### 3.2 全部 24 个 `.dump` 的 TOC、`pg_restore` 流式内容核对与 SHA-256 核验

#### 3.2.1 核验方式与哈希可信度

- 24 个文件 `pg_restore --list` 全部退出码 0（TOC 完整可读）。
- 对每个 dump 按 TOC 中实际存在的 `TABLE DATA` 项，流式读取以下表：**全量读完整个 `COPY` 块**的表：`stock_daily`、`stock_daily_raw`、`stock_adjust_factor`、`stock_factor_state`、`stock_qfq_event`；**只读前 300 行后 `terminate`** 的表：`stock_daily_qfq`、`stock_daily_hfq`。84 个流式任务全部完成，`errors_or_incomplete=0`；无表项处用「—」表示该 dump 的 TOC 中根本没有这张表的 `TABLE DATA`。
- **SHA-256 预先记录交叉核对**：计算了全部 24 个 `.dump` 的完整文件 SHA-256，并与三类**预先存在**的哈希记录比对：
  - 同目录 `.sha256` / `SHA256SUMS` sidecar 文件（7 个，注意 sidecar 内写的是仓库相对路径 `files/...`，核对时须按完整相对路径匹配而非仅按文件名 `backup.dump` 匹配）；
  - 各自目录 `backup-manifest.json` 内嵌的 `sha256` / `backup.sha256` / `dump_sha256`（5 个，其中 `backup-pre-fuyao` 与 sidecar 重叠 1 个）；
  - 仓库研究文档正文记载哈希（3 个：`docs/research/2026-12-11-qfq-production-218.md:13` 的 `ef990cc3…`、`docs/research/2026-12-16-restore-acceptance-221.md:36` 的 `069df967…`（并标字节数 `551,374,359`）、`docs/research/2026-12-09-zt-pool-229.md:19` 的 `08209810…`）。
  - 三类去重并集共 **13 / 24** 个 dump 有预先记录的哈希，实测结果 **13/13 全部逐字节匹配（0 不匹配）**；另外 11 个无预先哈希文件记录，但 `pg_restore --list` 全部可读且流式 `COPY` 解析正常结束。全部 24 个 SHA256 完整 64 位十六进制字符串见 `files/research-410/inventory-metrics.json`（`dumps.entries[].sha256`）。

#### 3.2.2 逐文件核对表（流式行数为 dump 内精确值；300 行抽样处已注明）

| # | dump 相对路径（`files/` 下） | 大小 MB | TOC 含数据表数（源库） | `stock_daily` 精确行数 | `stock_daily_raw` 流式精确行数 / 日期范围 / 股数 | `stock_adjust_factor` 流式精确行数 / `ex_date` 范围 / 股数 | `stock_qfq_event` 行数 / `ex_date` 范围 | `stock_daily_qfq` 行数说明 | 预先记录 SHA256 匹配 |
|---:|---|---:|---|---:|---|---|---|---|---|
| 1 | `adj-backfill-daily-backup-20261108/before_daily.dump` | 50.3 | 5（`qstock`） | — | 738,662<br>`20230103`–`20261104`<br>822 股 | 17,538<br>`20230106`–`20261104`<br>4,443 股 | — | — | 无旁证（`--list` rc=0） |
| 2 | `adj-backfill-formal-backup-20261106/before_resume.dump` | 0.2 | 5（`qstock`） | — | 0（空表） | 8,559<br>`20230106`–`20250211`<br>4,116 股 | — | — | 无旁证（`--list` rc=0） |
| 3 | `adj-backfill-production-backup-20261109_142217/qstock_adjustment_after_misrun.dump` | 332.1 | 5（`qstock`） | — | 4,750,960<br>`20221230`–`20261104`<br>5,374 股 | 17,561<br>`20230106`–`20261106`<br>4,444 股 | — | — | ✅ sidecar |
| 4 | `adj-backfill-production-backup-20261109_142217/qstock_adjustment_before_164.dump` | 332.1 | 5（`qstock`） | — | 4,750,960<br>`20221230`–`20261104`<br>5,374 股 | 17,538<br>`20230106`–`20261104`<br>4,443 股 | — | — | ✅ sidecar |
| 5 | `backup-pre-fuyao-backfill_20261222/backup.dump` | 559.8 | 28（`qstock_prod`） | 0 | 57,461<br>`20261207`–`20261221`<br>5,225 股 | 0（空表） | 80<br>`20261207`–`20261221` | manifest **13,142,190** | ✅ sidecar/manifest |
| 6 | `backup-qstock_prod-full_20261223_211531/backup.dump` | 751.0 | 41（`qstock_prod`） | 0 | 57,461<br>`20261207`–`20261221`<br>5,225 股 | 0（空表） | 80<br>`20261207`–`20261221` | 抽样 300 行全 `af=2`（`20120104` 起） | ✅ sidecar |
| 7 | `prod-catchup-252_20261214_20261217/restore-acceptance/backup.dump` | 551.4 | 27（`qstock_prod`） | 0 | 26,123<br>`20261207`–`20261211`<br>5,225 股 | 0（空表） | 44<br>`20261207`–`20261211` | manifest **13,110,852** | ✅ manifest |
| 8 | `prod-completeness-274_20261118_20261217/tables-before.dump` | 1.4 | 4（`qstock_prod`） | — | — | — | — | — | ✅ sidecar |
| 9 | `prod-lhb-backfill-265_20261001_20261217/lhb-tables-backup.dump` | 1.2 | 6（`qstock_prod`） | — | — | — | — | — | ✅ sidecar |
| 10 | `prod-lhb-refetch-266_20261218/lhb-tables-before.dump` | 2.1 | 5（`qstock_prod`） | — | — | — | — | — | ✅ sidecar |
| 11 | `qfq-acceptance-20120101_20261201/connection-backup.dump` | 0.0 | 1（`qstock_test_acceptance_217_20261205`） | — | — | — | — | 抽样 300 行全 `af=2`（`20120104` 起） | 无旁证（`--list` rc=0） |
| 12 | `qfq-acceptance-20120101_20261201/reset-raw-and-commit.dump` | 0.0 | 2（`qstock_test_acceptance_217_20261205`） | — | 1<br>`20240102`–`20240102`<br>1 股 | — | — | — | 无旁证（`--list` rc=0） |
| 13 | `qfq-acceptance-227-20120101_20261201/connection-backup.dump` | 0.0 | 1（`qstock_test_acceptance_217_20261208`） | — | — | — | — | 抽样 300 行全 `af=2`（`20120104` 起） | 无旁证（`--list` rc=0） |
| 14 | `qfq-acceptance-227-20120101_20261201/qstock_test_qfq_227_20261208_final.dump` | 519.8 | 27（`qstock_test_qfq_227_20261208`） | 0 | 15,674<br>`20261202`–`20261204`<br>5,225 股 | 0（空表） | 18<br>`20261202`–`20261204` | manifest **13,084,729** | ✅ manifest |
| 15 | `qfq-acceptance-227-20120101_20261201/qstock_test_qfq_before_restore_20261208.dump` | 519.9 | 27（`qstock_test_qfq`） | 0 | 15,674<br>`20261202`–`20261204`<br>5,225 股 | 0（空表） | 18<br>`20261202`–`20261204` | 未全量解压（前 300 行全 `af=2`） | 无旁证（`--list` rc=0） |
| 16 | `qfq-acceptance-227-20120101_20261201/reset-raw-and-commit.dump` | 0.0 | 2（`qstock_test_acceptance_217_20261208`） | — | 1<br>`20240102`–`20240102`<br>1 股 | — | — | — | 无旁证（`--list` rc=0） |
| 17 | `qfq-cutover-219_20120101_20261211/backup/qstock_prod_before_review_inputs.dump` | 549.2 | 27（`qstock_prod`） | 0 | 26,123<br>`20261207`–`20261211`<br>5,225 股 | 0（空表） | 44<br>`20261207`–`20261211` | 抽样 300 行全 `af=2`（`20120104` 起） | 无旁证（`--list` rc=0） |
| 18 | `qfq-cutover-219_20120101_20261211/backup/stock_list_before_index_cleanup.dump` | 0.1 | 1（`qstock_prod`） | — | — | — | — | — | 无旁证（`--list` rc=0） |
| 19 | `qfq-production-218_20261207_20261211/backup/qstock_prod_before.dump` | 546.0 | 27（`qstock_prod`） | 0 | 0（空表） | 0（空表） | 0 | 抽样 300 行全 `af=2`（`20120104` 起） | ✅ 文档 |
| 20 | `qstock_test_qfq_227_20261208/stock_list.dump` | 0.1 | 1（`qstock_test_qfq`） | — | — | — | — | — | 无旁证（`--list` rc=0） |
| 21 | `qstock_test_qfq_backup_20261205_130837/qfq_and_commit.dump` | 518.1 | 2（`qstock_test_qfq`） | — | — | — | — | 抽样 300 行全 `af=2`（`20120104` 起） | 无旁证（`--list` rc=0） |
| 22 | `restore-acceptance-221-qstock-prod_20261216/backup.dump` | 551.4 | 27（`qstock_prod`） | 0 | 26,123<br>`20261207`–`20261211`<br>5,225 股 | 0（空表） | 44<br>`20261207`–`20261211` | manifest **13,110,852** | ✅ manifest/文档 |
| 23 | `weekly-prod-20261223/restore-backup-pre/backup.dump` | 610.8 | 41（`qstock_prod`） | 0 | 57,461<br>`20261207`–`20261221`<br>5,225 股 | 0（空表） | 80<br>`20261207`–`20261221` | manifest **13,142,190** | ✅ manifest |
| 24 | `zt-pool-229_20261113_20261201/source-backup-before-229.dump` | 0.1 | 2（`qstock_test_direct_223_source`） | — | — | — | — | — | ✅ 文档 |

补充说明表中「`stock_daily_qfq` 行数说明」：对 13M 行级大表遵守「只读前几百行 COPY 即终止」红线未做全表解压。其中 **5 个** dump 有同工件 `manifest` 精确记录 `stock_daily_qfq` 行数（表中已列出并与流式小表交叉核对）。`qfq-acceptance-227/backup-manifest.json` 的 `dump_file` 明确指向 `qstock_test_qfq_227_20261208_final.dump`，其 `counts` 为 `{"qfq_rows": 13084729, "raw_rows": 15674, "event_rows": 18, "qfq_max_date": "20261204", "pending_rows": 0}`，与流式实测的 `stock_daily_raw` 15,674 行、`stock_qfq_event` 18 行完全一致；`backup-pre-fuyao` manifest `table_counts` 为 `stock_daily=0, stock_daily_raw=57,461, stock_daily_qfq=13,142,190, stock_adjust_factor=0`，同样与流式结果完全一致。其余 4 个含 `stock_daily_qfq` 的 dump（`qstock_test_qfq_before_restore_20261208.dump` 安全备份、`qstock_prod_before_review_inputs.dump`、`qstock_prod_before.dump`、`qfq_and_commit.dump`）无自带全量行数 manifest，按边界只做 300 行抽样（均 `adjustflag=2`、`20120104` 起），从源库归属与时点看均为 `qstock_prod` / `qstock_test_qfq` 的 qfq 数据，不含任何历史 raw 新窗口。

#### 3.2.3 24 个 dump 对四大需求的贡献判定

1. **没有任何 dump 包含 legacy `stock_daily` 的 18M 行历史**：TOC 含 `stock_daily` 数据项的 dump 共 **9 个**（**7 个**源库为 `qstock_prod` 的全库备份 + **2 个**源库为 `qstock_test_qfq` 的 #227 备份 `final`/`before_restore`），全部流式读完其 `stock_daily` `COPY` 块确认 **0 行**。legacy `stock_daily` 只活在 `qstock` 库里（且如 §2.2.3 所述质量很差）。
2. **dump 内 `stock_daily_raw` 全部是现活库 raw 的子集，无一行超出已知窗口或新增 151 之外股票**：
   - 11 月 4 个 `qstock` 备份：
     - `qstock_adjustment_before_164.dump`（2026-11-09 14:22）：raw **4,750,960 行 / 5,374 股，`20221230`–`20261104`**，`stock_adjust_factor` **17,538 行（`20230106`–`20261104`）**；
     - `qstock_adjustment_after_misrun.dump`（同日 17:44 恢复误跑后）：raw 也是 **4,750,960 行**（`20221230`–`20261104`），因子 **17,561 行（至 `20261106`）**；
     - 二者流式提取的股票代码集合与 `qstock.stock_daily_raw` 现库 5,375 股比对：`not_in_qstock_raw` 均为 **0**（`before_164` 仅比现 `qstock` 少 1 个 11-08 后新增/补齐代码，现库 `4,797,979` 行多出的 **47,019 行**正是 `20261105`–`20261117` 尾部及少量补写）→ **`before_164` / `after_misrun` 的内容被现 `qstock.stock_daily_raw` 完整覆盖**（`before_164` 与 `after_misrun` 的 raw 行数与日期完全相同，文件哈希不同仅因归档元数据/时间戳）；
     - `before_daily.dump`（11-08）：仅 **822 股**、738,662 行 raw（11-08 中午正在分批回填阶段的写前备份），`not_in_qstock_raw=0`；
     - `before_resume.dump`（11-06）：`stock_daily_raw` **0 行**，但已有 `stock_adjust_factor` **8,559 行（`20230106`–`20250211`，4,116 股）**——这是因子回补先跑、raw 后跑的时点快照，其因子窗口同样落在现 `qstock.stock_adjust_factor`（`20230106`–`20261117`）内。
   - 12 月各 `qstock_prod` 备份：raw 只有 `20261207`–`20261211`（26,123 行）或 `20261207`–`20261221`（57,461 行），是现 `qstock_prod.stock_daily_raw`（67,908 行 `20261207`–`20261223`）的严格日期子集；`qstock_test_qfq` 的 12 月备份 raw 是 `20261202`–`20261204`（15,674 行），与现 `qstock_test_qfq.stock_daily_raw` 行数完全相同（12-08 dump 内 15,674 行精确对上现库 15,674 行）。
   - **因此：没有任何一个 dump 含有 `2022-12-30` 之前的全市场 raw、没有任何一个 dump 含有 `20261118`–`20261201` 这 10 个缺口日的全市场 raw，也没有任何一个 dump 含有 pre-2023 的 `stock_adjust_factor` 因子事件。** 为恢复 raw 而把任何 dump 恢复进 PG 都是纯浪费（本票也未做恢复）。
3. 非价格类小备份（如 `stock_list.dump`、`lhb` 备份、`tables-before` 只含 `zt_pool/strong_stocks/sw_board_valuation/collection_log`）对本题 raw/因子/`m_t` 均无贡献。

### 3.3 本地冻结导出工件与 16,159 个归档 `response.json.gz` 全量扫描

#### 3.3.1 #223 / #229 `direct-delivery` qfq 冻结族与 `qfq_backup` 逻辑备份

- **`files/direct-delivery-223_20120101_20261204/families/qfq/`** 与 **`files/direct-delivery-229_20120101_20261204/families/qfq/`**：
  - 两者 `manifest.json` 的 `stock_manifest_sha256` **完全相同**（`4ec0074b0107b3b226ff9106eb168942d36507bcd6f767581c49d446625060ab`），`counts` 完全相同 → **是同一份 qfq 冻结工件的两份拷贝**（#229 沿用了 #223 的 qfq 族）。
  - 规模：`data/stocks/<code>.jsonl.gz` **5,225 个文件、532,144,886 字节**（每行首行 schema JSON 后接业务行，列含 `stock_code/trade_date/OHLC/preclose/volume/amount/adjustflag/turnover_rate/tradestatus/change_percent/is_st/source/value_origin/qfq_anchor_date/...`）；`evidence/` **15,714 个文件、1,173,814,015 字节**（各提交 run 下每股的 `response.json.gz` + `commit.json` + `validation.json`）；`stock_manifest.csv` 为每股记录 `rows, first_date, last_date, adjustflag_distribution, business_sha256, qfq_anchor_date, mixed_quarantine, data_file_sha256, content_sha256`（哈希链完整：`stock_manifest_sha256` 绑定整表 CSV，每个 `data_file_sha256` 绑定个股文件）。
  - 内容口径：`manifest.json` 实测 `window={'start':'20120101','end':'20261204'}`、`counts={'rows':13084729, 'stocks':5225, 'adjustflag_2_rows':13077970, 'adjustflag_3_rows':6759, 'mixed_quarantine_stocks':58, 'pending_rows':0, 'usable_qfq_stocks':5167}`，`source.interface='baostock query_history_k_data_plus(adjustflag=2)'`，`raw_boundary='不补冻结截止日前历史；后续仅按 #218 有界追赶和持续追加'`。**它是冻结在 `20261204` 时点、以 `20261201` 为主锚的 qfq 快照（5,167 只可用干净 qfq 股票），不含独立历史 raw**，价值在于提供**带完整哈希链、不受 prod 每日重锚漂移影响的可复现 qfq 基线**（与 §2.4.1 `qstock_test_qfq` 行数 13,084,729 完全一致）。
- **`qfq_backup*.json.gz` 逻辑备份**：在 `files/` 下共 **344 个**（多在 `qfq-anchor-recovery_*` 的 `backup/` 目录与 `qfq-mixed-import` 备份目录），全部用 `gzip+json` 实测扫描：**`schema_version` 344/344 全为 `1`**，顶层键均为 `columns, counts, created_at, hashes, run_id, schema_version, total_rows`（只备份 `stock_daily_qfq` 行；抽样首文件 `columns` 18 列即 qfq 业务列）。**没有任何 `__60`（schema 2 含 `stock_minute60_raw`）备份文件**（`find -name "*__60.json.gz"` 为 0），也没有 `stock_minute60_raw` 全市场导出。
- **`.venv/bin/files/` 下的原始全量 backfill 报告目录**：`.venv/bin/files/qfq-backfill-full-20120101_‘20261201‘/`（目录名含中文弯引号，约 **1.2 GB**）含 `stocks/` **5,225 个子目录**，每目录有 `response.json.gz` / `commit.json` / `state.json` / `validation.json`，是 2026-12-02 11:22 至 12-04 17:27 主回填 `qfq-20261202T032219Z-86f0117b` 的原始运行报告目录（`manifest.json` 的 `source_run_id` 与 #223 主回填 run 一致）。下一节证明它没有 `adjustflag=3` 的隐藏新股票。

#### 3.3.2 全量扫描 16,159 个 `response.json.gz`（含哈希自证重算与 `adjustflag=3` 交叉对拍）

扫描范围：`q_stock_skills/files/`、`q_stock_skills/.venv/bin/files/`、`q_stock_skills/.scratch/` 下所有名为 `response.json.gz` 的文件（`ProcessPoolExecutor` 6 进程 spawn，纯 stdlib，耗时 **35.7 秒**）：

| 扫描指标 | 实测结果 |
|---|---|
| 文件总数 / 读取或解析异常数 | **16,159 / 0** |
| `response_sha256` 重算核验 | 按 `src/qstock_cli/qfq_backfill.py:361-366` 的 `json.dumps({"fields":..., "rows":..., "pages":...}, ensure_ascii=False, separators=(",",":"))` + UTF-8 `sha256`（`:255-256`）逐文件重算：**`16,159 / 16,159` 与文件内 `response_sha256` 完全一致（不匹配 0）** |
| 与 `validation.json` 交叉核对 | 有 `validation.json` 的文件中 **`response_sha256` 不一致数 = 0** |
| 唯一性 | 唯一 `response_sha256` 共 **5,333** 个；唯一压缩文件字节 `sha256` 共 **5,625** 个（gzip 头时间戳导致同一响应可有不同压缩文件哈希） |
| 覆盖股票数 | **5,224 个** `stock_code`（与 `qfq` 现有活跃股票集合同量级，均来自 baostock 当前股票池） |
| 字段集合 | 16,159 个文件 `fields` **100% 相同**：`['date','code','open','high','low','close','preclose','volume','amount','adjustflag','turn','tradestatus','pctChg','isST']`（14 列） |
| 窗口 `start` / `end` 分布 | `start='20120101'` 共 16,140 个文件（其余：`start='20050101'` 7 个 smoke、`20261214` 10 个等）；`end='20261201'` 共 **15,737** 个文件，`end='20240106'/'20240104'` 各 145 个（`600519` 锚恢复历史窗口快照），`end` 在 `20261202`–`20261218` 之间的文件共 114 个（涉及 **86 只**股票，多为 `600519` 重锚恢复/refresh 快照与新股初始化） |
| `adjustflag` 非 2 行 | 所有文件中 `mapped_rows` 的 `adjustflag` 非 2 实例共 **27,035 行，且 100% 是 `3`**（`adjustflag=1` 后复权行 **0**，字符串类型 `af` 异常 **0 文件**） |
| 去重后 `adjustflag=3` | 按 `(stock_code, trade_date, adjustflag)` 去重后精确为 **`6,759` 行、`58` 只股票**，日期范围 **`20120104`–`20260424`**；跨文件重叠行的 `close` 与 `volume` **冲突数 = 0** |
| 各主要目录的 `adjustflag=3` 分布 | `direct-delivery-223` 内 evidence：6,759 行 / 58 股；`direct-delivery-229` evidence：6,759 行 / 58 股（同一批拷贝）；`qfq-mixed-import-20120101_20261201`：58 个文件含全部 6,759 行 / 58 股；`.venv/bin/files/...` 5,223 个 `response.json.gz` 里为 **6,758 行 / 57 股**（单独比最终全集少 1 行 / 1 股，系不同批次归档保存的时点版本差异；合并所有目录去重后的全集恰为 58 股 6,759 行，无任何超出者）；其余所有 smoke/recovery/refresh 目录 `adjustflag=3` 均为 **0** |

**对去重后 6,759 行 `adjustflag=3` 的独立真实性交叉核验**：
- 字段质量：`close` 非正或 NULL **0 行**，`preclose` NULL 或 `<=0` **0 行**；非空 `preclose`/`change_percent` 的 6,301 行中，`abs(change_percent - (close/preclose-1)*100) ≤ 0.001` 的有 **6,300 行（99.984%）**，仅 1 行偏差超过 0.001pp。`isST` 6,759/6,759 非空，但 **`isST==1` 为 0 行**（这 6,759 行全是非 ST 行）。
- 与 `qstock.stock_daily_raw`（baostock raw）按键对拍：6,759 行中有 **553 行**落在 `stock_daily_raw` 日期与股票交集内，其 `close` 与 `stock_daily_raw.close` 差 `<1e-6` 的比例为 **553/553（100%）** → **证实这些 `adjustflag=3` 行的价格确实是未复权 raw 价**（与 `baostock_adapter.py:33` `_ADJUSTFLAG = {"qfq":"2","hfq":"1","none":"3"}` 口径一致）。
- 为什么它们救不了混合股或全市场 raw：
  1. 它们**已经是 `qstock_prod.stock_daily_qfq` 里的 `adjustflag=3` 行**（与 prod 重叠 6,759 行，prod `adjustflag=3` 也是 6,759 行，6,759/6,759 `close` 完全相等）。实测在这 6,759 行上 `prod close_qfq / adj3_close` **全部 = 1**、且 `prod preclose_q / adj3_preclose` 也等于同一比值——**原因不是真实 `m_t=1`，而是上游混合响应把这些 raw 尺度行原样塞进了 qfq 流，prod 直接落库后才形成 §3.4（#397）所说的混合隔离**。若拿这些行的 `close` 去当 qfq 或反过来推周围 qfq 段的 `m`，会把隔离段内部的尺度断点放大。
  2. 覆盖密度极低：58 只股票的归档响应总行数合计约 6.2 万行，其中 raw（`adjustflag=3`）仅 6,759 行（**每股平均约 116 行**，其余为 `adjustflag=2` 的 qfq 行），日期散布在 `20120104`–`20260424` 的零散段里，**拼不出任何一只股票完整连续的 raw 历史**；第 59 只及以后的股票 `adjustflag=3` 为 **0 行**。

#### 3.3.3 冻结 CSV 与 `adj-backfill` 目录小工件

主工作区 `files/adj-backfill-164-production_20230101_20261104/`（2026-11-09 17:53 生成）：
- **`events.csv`**（856,769 字节，17,538 数据行 + 表头，SHA256 `d5f88f1004042c5a521240d215a8ffaca81ceda62968fc0cb5d6cf6357d13bab`）：列 `stock_code,ex_date,factor_cum,source`；逐行与 `qstock.stock_adjust_factor` 比对，**17,538 / 17,538 行 `(code, ex_date, factor_cum)` 在库内精确匹配**（它是 `20230106`–`20261104` 窗口的因子事件 CSV 快照，比现 `qstock.stock_adjust_factor` 少 `20261105`–`20261117` 的增量部分）。它同样受 §2.2.6 的 `2023` 起点与 `backAdjustFactor` 口径限制。
- **`raw_sample.csv`**（65,781 字节，1,000 行分层抽样，SHA256 `9e627b9a3871a8aaffeb75561a20c21e395a231b62b2f9f8438cc4c940218359`）：列 `stock_code,trade_date,classification,close,amount,source,exchange,price_year,price_bucket`；其 `close` 与 `qstock.stock_daily_raw.close` 按键比对 **1,000 / 1,000（100%）相等**（证实 `raw_sample.csv` 的 `close` 是 raw 价），但只是 200 股 × 5 日的 1,000 行审计抽样。
- `raw_days.csv`（929 行）与 `factor_days.csv`（928 行）只含每日断点状态/行数/attempts 计数（`status` 多为 `skipped`，附「台账已成功且库内行数一致」说明），不含行情数值；`stock_hashes.csv`、`stock_classification.csv` 为哈希/分类审计表。
- `files/adj-acceptance-165-production_20230101_20261104/` 只有 `acceptance_summary.json`、`acceptance_failures.csv`、`indicator_diagnostics.csv` 验收统计，无行情全量导出。

---


### 3.4 `.scratch/` 单票与小样本 raw / 因子归档（唯一含 pre-2023 因子与 2011 raw 的本地数据）

主工作区 `.scratch/` 是历次上游小样本探针与研究的本地落盘缓存（均为**已落盘的本地文件**，本票只读，未发任何新请求）。逐目录实测内容如下：

| 本地缓存目录 / 文件 | 股票数与代码 | 数据类型与字段 | 行数与日期范围 | 质量与可用性 |
|---|---|---|---|---|
| **`.scratch/qfq_sample_208/run/raw/`**（#208 于 2026-11-20 冻结，60 个 `.json.gz`） | **20 股**：`sh.600000, sh.600004, sh.600094, sh.600200, sh.600381, sh.600519, sh.601398, sh.603336, sh.603786, sh.688008, sh.688300, sh.688981, sz.000001, sz.000002, sz.000016, sz.001381, sz.002594, sz.300408, sz.300750, sz.301569` | 每股 3 份：`raw`（`adjustflag=3` 未复权，14 字段含 `preclose/turn/tradestatus/pctChg/isST`）、`qfq`（`adjustflag=2`）、`factor`（`code, dividOperateDate, foreAdjustFactor, backAdjustFactor, adjustFactor`） | `raw`/`qfq` 每股最少 13 行至最多 5,313 行，整体最早 **`2005-01-04`**、最晚 **`2026-11-19`**；`factor` 每股 1–46 个事件，`dividOperateDate` 从 **`1991-01-29`** 到 `2026-11-03` | **20 股全历史质量 A**：#397 §2.2.2 已用这批 `raw×fore` 对拍直接 `qfq` 验证最大相对误差 `2.22e-16`～`3.33e-16`，237/237 除息日命中因子表。含 2 只已退市股 `sz.000016`（raw 至 `2026-10-22`）与 `sh.600200`（raw 至 `2025-12-30`），这 2 股在现 prod qfq 为 0 行但本地有完整 raw+factor+qfq。**10 股在 2011 年有 ≥240 个 raw 交易日、11 股在 2012 年有 ≥240 个 raw 交易日** |
| **`.scratch/qfq-backcast/raw_cache.json`**（#142 缓存） | **17 股**：`688300, 600519, 000001, 688809, 688610, 001285, 688268, 300264, 301013, 300145, 601996, 002742, 600193, 601005, 000838, 000729, 000534` | 每行 dict `{date, close, preclose, pctChg}`（无 OHLC/volume/amount） | 最早 `2015-01-05`（`688300` 自 `2019-11-15` 等按上市日起），最晚 `2026-10-30`（`600193` 至 `2026-07-03`） | 时间起点是 2015，**对 2011 窗前和 2012–2014 无帮助**；只有早于 `qstock.stock_daily_raw` 起点（`2015`–`2022-12-29`）的部分对这 17 股有本地增量（且字段只有 `close/preclose/pctChg`，无 OHLC/量额） |
| **`.scratch/tencent_event_153/bs_raw/`** | 6 股有 `daily_*.json`（`sh600000, sh600028, sh600519, sh601318, sh688300, sz000001`）；另有 18 个 `divid_*.json`（分红预案公告字段，非行情） | `daily` fields = `['date','code','close','preclose','volume','amount','tradestatus','pctChg']`（**无 open/high/low**） | 仅 **`sh600000`** 有 **3,842 行 `2011-01-04`–`2026-10-30`**；其余 5 股均为 683 行 `2024-01-02`–`2026-10-30` | `sh600000` 补了 2011 raw close，但 `sh600000` 已在上面 #208 的 20 股内（#208 还带完整 OHLC 和 `factor`），故对独立股票数**零新增** |
| **`.scratch/adjust_160/600094_evidence.json`**（2026-11-04 单次串行抓取归档） | 1 股 `600094` | 2 个请求响应：`factor_600094_full_to_2013`（5 列因子）与 `raw_600094_full_to_2013`（12 列 raw 含 `preclose`） | raw **3,994 行 `1997-07-03`–`2013-12-31`**；factor **9 行 `1997-07-03`–`2011-10-11`** | `600094` 已在 #208 20 股内；注意这里 `factor` 只有 9 行且止于 `2011-10-11`（单票 `query_adjust_factor` 返回的事件数受接口默认行为/稀疏性影响——`p1_adjust` 各 CSV 也只有 8–11 行且从 2021 起，**证明不能指望 `query_adjust_factor` 默认调用直接吐出全部历史事件**，需按日期分段或另核接口参数） |
| **`.scratch/baostock_adj_143/raw/*.csv`** | `000001, 600519, 688300`（p1），`000016, 600200`（p3 小样本） | `p1_daily` 18 列（含 `adjustflag` 等）、`p1/p3_adjust` 5 列因子 | `p1_daily` 3 股各 1,410 行 **`2021-01-04`–`2026-10-30`**；`p1_adjust` 9/11/8 行（`2021-05/06` 起）；`p3_adjust_000016` 9 行（`2015-07-20`–`2022-06-10`）；`p3_adjust_600200` 4 行（`2015-06-10`–`2018-06-15`） | 同样证明 `query_adjust_factor` 不加显式宽 `start_date` 时只回少量事件行；对 2011 窗前无 raw 帮助（`p1_daily` 起于 2021） |
| **`.scratch/tencent_*/raw/*.txt`**（`tencent_adj_141`、`tencent_batch_prec_150`、`tencent_event_153`） | 主要为 `sh688300, sh600000, sh600028, sh600519, sh601318, sz000001` 及若干 `bj920xxx` | 前缀 `kline_daynone={json}`，tencent 原始数组 `[date, open, close, high, low, vol, {}, ..., amount, ...]` | 多数为 640 根窗口 `2024-03-11`–`2026-10-30`；唯一 pre-2015 的是 `.scratch/tencent_event_153/raw/sh600000_20141231.txt`：**640 行 `2012-05-15`–`2014-12-31`** | **volume 按板块混用（已实测对拍 PG raw）**：`20240311` 同日 `sz000001/sh600028/sh600519` 的 `txt_vol / raw_vol` 全部精确 = **`0.010000`（手）**，而 `sh688300` 比值 = **`1.000000`（股）**；`amount` 列（第 8 索引）为万元（两位小数舍入，`688300` 当日 `24,631.07` 对 raw `24,631.074108`）。`sh600000` 2012–2014 段仍属上述 29 股内 |

**汇总去重后的真实股票覆盖**：
- 上述所有 `.scratch` 来源合并去重后，**在 `2022-12-30` 之前拥有本地未复权 raw 行的沪深股票一共只有 `29` 只**（完整清单：`000001, 000002, 000016, 000534, 000729, 000838, 002594, 002742, 300145, 300264, 300408, 300750, 301013, 600000, 600004, 600094, 600193, 600200, 600381, 600519, 601005, 601398, 601996, 603336, 603786, 688008, 688268, 688300, 688981`）。其中 `600000` 的 2012–2014 段在 #208 中本就有完整 OHLC raw（tencent `.txt` 的该段只是它的子集，且 volume 为主板手口径），各代码 pre-2023 部分主要来自 #208 / #142 / `600094` 归档。这 29 只代码**全部（29/29）同时也出现在 `qstock.stock_daily_raw`**（因为本地有 pre-2023 raw 的这批股票均在 2023 年后仍在市交易或于 2023–2026 间才退市），与 `qstock` raw 在重叠窗口可直接互验。
- 其中 **2011 年有 ≥240 个 raw 交易日的仅 10 只**（`000001, 000002, 000016, 600000, 600004, 600094, 600200, 600381, 600519, 601398`）；**2012 年有 ≥240 个 raw 交易日的仅 11 只**（上述 10 只加 `002594`）。对照 2011 年沪深约 2,256～2,399 只在市股票（§4.3），覆盖率 **<0.5%**。
- 这 29 只中绝大多数同时在 `qstock.stock_daily_raw` 有 `20221230`–`20261117` 的 raw（重叠部分可互验，如 `688300` 在 tencent `.txt` 与 PG raw 的 `20240311` 上 `open=48.52, close=48.89, volume=5,130,387, amount≈24,631.07` 完全一致；但跨源拼接仍须先按源/板块做手/股归一）。

### 3.5 fuyao dump 本地落盘真相与能力边界（防下游误读 62MB 残片）

针对 #301 / `docs/research/2026-12-18-fuyao-hithink-finance-api.md` / `docs/research/2026-12-20-fuyao-dump-observation-301.md`（后两篇在主工作区 `docs/research/` 中只读查阅）提到的三个全市场 dump 端点，本票逐一核查了本机实际落盘文件并用带 `pyarrow` 的本地 venv 解释器实测读取：

| dump 类型 | 官方说明 / 规模（来源见下） | 本机磁盘实际文件 | 本票只读实测结果 | 是否提供新增覆盖 |
|---|---|---|---|---|
| `daily-k`（10 年全量未复权） | `GET /api/dump/market-dumps/daily-k/download-url`，全 A 最近约 10 年 `adjusted=none` 日 K，约 **945 万行**，精确对象大小 **`183,891,086` 字节（183.9 MB）**（`market-dumps.md` 及 `2026-12-20-fuyao-dump-observation-301.md` §2.2） | `/Users/noasasme/.pi-desktop/scratch/67bc190a-e225-4b91-9213-39c8ff6d5707/probes/301/market-dump-daily-k-20261220.parquet`（61,975,087 字节） | **是断流残片**：2026-12-20 10:27 下载在 352.4s 提前 EOF，仅收到 `61,975,087` / `183,891,086` 字节（33.7%）。本票实测文件尾 4 字节为 `80 97 52 8a`（非 `PAR1`），`pyarrow.parquet.read_table` 直接抛 **`ArrowInvalid: Parquet magic bytes not found in footer.`**；SHA256 为 `d5a0c80b05e4ead27590567daf7b6f1f9236d3bea2ca0a9f86ca3a184ae6dede` | ❌ **完全不可用**（无 footer 无法按 Parquet 读取；且位于其他会话 scratch 目录，随时可能被清理）。**本机没有任何完整可读的 10 年 `daily-k` 文件** |
| `daily-k-10d`（近 10 交易日未复权） | `GET /api/dump/market-dumps/daily-k-10d/download-url`，实测各 1.0 MB / 55,783 行 | ① `/Users/noasasme/.pi-desktop/scratch/179a54f6-3641-45ad-b324-79af56d3a234/probe/daily_k_10d.parquet`（12-18 下载，1,048,029 B，SHA256 `2ee7471c…`）<br>② `/Users/noasasme/qstock-probes/fuyao-dump-301/market-dump-daily-k-10d-20261220.parquet`（12-20 下载，1,047,887 B，SHA256 `957e8cde…`；同哈希副本也在上条 scratch `probes/301/` 内） | pyarrow 实测均完整（尾 `PAR1`）：各 **55,783 行**、11 列 `thscode, currency, interval, adjusted, date_ms, open_price, high_price, low_price, close_price, volume, turnover`，`adjusted` 全为 `'none'`。`date_ms` 按 `+08:00` 时区转换后：① 日期为 **`20261204`–`20261217`**（10 个交易日，5,581 个 `thscode`）；② 日期为 **`20261207`–`20261218`**（10 个交易日，5,582 个 `thscode`），每日沪深 `0/3/6` 前缀股票约 5,217～5,222 只 | ⚠️ `volume` 为股、`turnover` 为元（÷10000 为万元），口径与 `stock_daily_raw` 一致（#301 报告 §4 实测 `600519` 10 日六列与 prod raw 0 差异；`2026-12-18-fuyao-hithink-finance-api.md:31` 实测单日 5,218 只交集四价+量额 0 不一致）。**但两份 Parquet 的全部日期都已被 PG 三库 `stock_daily_raw` 覆盖（`20261202`–`04` 在 `qstock_test_qfq`，`20261207`–`18` 在 prod）→ 新增 raw 交易日数 = `0`**。官方口径「停牌股无行」（`...fuyao-hithink-finance-api.md:33`）意味着其行数少于含停牌占位的 baostock raw |
| `adjustment-factors`（全市场复权事件） | `GET /api/dump/market-dumps/adjustment-factors/download-url`，官方文档称「全 A 股全部历史的复权事件（现金分红、送股、配股）」，实测约 **300 KB / 表头 `row-count` 57,996**（`...fuyao-hithink-finance-api.md:34`） | **本机不存在已下载的 Parquet 文件**。只在 scratch `179a54f6.../probe/` 找到 `dump_adjustment-factors.json`（470 字节）等 `download-url` 响应信封 JSON（里面只有 300 秒有效的预签名 URL，早已过期失效，本报告不打印 URL） | 未下载即无任何本地因子事件行可解析（#301 12-20 也只拿了链接未下载） | ❌ **本机磁盘上没有** |

**官方文档揭示的两条关键能力边界（影响 §4 补采路线选择，均摘自本机已缓存的官方文档 `market-dumps.md` 与仓库研究报告，非本票发请求）**：
1. **`daily-k` 只有最近 10 年，不能替代 2012 起点**：官方 `market-dumps.md` 写明 `daily-k` 返回「全 A 股**最近约 10 年**的日 K Parquet 文件」，仓库 `docs/research/2026-12-18-fuyao-hithink-finance-api.md:40` 实测历史跨度上限为 **`3652` 天可、`3653` 天报 `1003`**（`10 × 365.25` 天）。以 2026-12 为终点往回推 3652 天只能到约 **`2016-12`** → 即使地图外成功下载了完整 `daily-k`，它也只能解决约 **`2016-12`–`2026-12`** 的 raw（10 年段内是否包含期间已退市股票，官方文档与 `daily-k-10d` 当前截面样本均**未能证明**——`daily-k-10d` 只含 5,582 个当前 `thscode`，与现 `stock_list` 量级一致，退市股覆盖标**待验证**），**`2012`–`2016` 与 `2011` 窗前仍然缺**，而且**停牌股无行**需要额外规则处理（fuyao 日线 OHLC 仍为当日未复权价，但没有 baostock `tradestatus` 停牌占位列，也没有 `isST` 列）。
2. **`adjustment-factors` 给的是分红/送转/配股事件，不是现成 `foreAdjustFactor` 数值**：官方 schema 为 `thscode, ticker, ex_date_ms, dividend_per_share, per_share_bonus, allotment_ratio, allotment_price, currency`（配股字段 `allotment_*` 只在 dump 中提供，单票 REST 文档只给 `dividend_per_share` 与 `per_share_bonus` 两列）。要推成乘数 `m_t` 需按公司行为公式结合除权参考价计算（现金分红、送股、配股三项参数都齐全使其在原理上可推，但自算公式精度、配股除权处理及历史完整性**本机无文件可验证，必须标待验证**）。优点是若获准下载，只需 **1 次签名 API + 1 次 S3 GET（共 2 次 HTTP）**、约 300 KB，成本极低。

---


## 4. 必查项 3：四大需求可行性结论矩阵与地图外补采预算估算输入

### 4.0 总矩阵（本机零上游满足度一览）

图例：**本机既有可零上游满足** / **只能部分满足** / **完全没有、须地图外补采**。

| 需求 | 总裁决 | 本机可用来源（库/文件 + 表 + 覆盖）与质量评分 | 精确缺口 | 地图外补采估算输入（详见 §4.5） |
|---|---|---|---|---|
| **(a) 2012–2026 全历史 `raw_close`**（供 `vwap_qfq = (amount*10000/volume) × (close_qfq/close_raw)`） | **只能部分满足** | `qstock.stock_daily_raw`（`20221230`–`20261117` 938 天 / 5,375 股 / 4,797,979 行，**A 级**）；`qstock_test_qfq.stock_daily_raw`（`20261202`–`04` 3 天 / 15,674 行，A 级）；`qstock_prod.stock_daily_raw`（`20261207`–`23` 13 天 / 67,908 行，A 级，活库）；`.scratch` 29 股 pre-2023 小样本（B/A 级小样本）；`zt_pool.latest_price`（`20251219` 起局部涨停股，旁证） | `2012-01-04`–`2026-12-23` 共 **3,636** 个日历交易日中，全市场 raw 覆盖 **954 天（26.24%）**，**缺 2,682 天**：`20120104`–`20221229` 的 **2,672 天** + 中间断档 **10 天**（`20261118`–`20261201`）。另 2012–2022 段缺全市场 raw 时也同时缺 `m_t` | 补全市场 raw 窗口 `20101201`–`20221229`（2,939 交易日，含窗前）+ 10 缺口日 = **2,949 个交易日**（见 §4.5）；若不要求窗前只补主体则为 `2,682` 天 |
| **(b) 历史逐日复权乘数 `m_t`**（消非 PIT 锚下 `DELTA` 截面扭曲） | **只能部分满足** | **直接比值法**：`qstock.stock_daily_raw` × prod 干净 qfq（`af=2` 且锚非空），在 `[20221230, 20261117]` 共同键 **4,687,655 股票日 / 5,166 股**（100% 覆盖窗口内干净 qfq 键），质量 **A**（200 股 991/991 段 `m` 恒定、preclose 误差 ≤`2.19e-11`）。辅助小样本：`.scratch/qfq_sample_208` 的 **20 股**有 `foreAdjustFactor` 全事件可算全历史 `m_t`（A 级但只 20 股） | `2012`–`2022-12-29` 全市场 `m_t` **完全无法零上游精确恢复**（`stock_adjust_factor` 从 `20230106` 起、存 `backAdjustFactor` 且含伪事件行，不能覆盖此段）；`2023`–`2026` 段还需在正式导出时对全 5,166 股跑段内一致性门禁（§5、§6 V7） | 一旦补齐对应窗口 `raw_close`（无需另拉因子表），`m_now(t) = close_q/close_raw` 即可直接算出；或用按日 `query_daily_adjust_factor` / 14 字段逐股 `isST+adjustflag` 路线（§4.5） |
| **(c) 2012 年初回测所需约 2011 年（或更早）窗前价量 `统计前置 staging`** | **指数侧本机可零上游满足；个股侧（除 10 股小样本外）不能零上游满足、须补采** | ✅ 指数：`qstock_prod.index_daily` `000905`/`000300` 自 `20050104`、`000001` 自 `19901219` 起完整覆盖窗前（A 级）。个股仅 `.scratch` **10 股**有 2011 全年（≥240 日）raw（样本可用）；legacy `qstock.stock_daily` efinance 2011 有 500,850 行/2,256 股但**质量 D（不可用）** | 个股 `N` 交易日前窗（`N=250` 需自 **`20101224`** 起、2011 单年 244 交易日不够；若叠加 T=250 因子收益合成预热则需更早，见 §4.3）在全市场范围缺可信连续价格/收益链。2012 年起 prod qfq 本身从 `20120104` 开始、2011 无 prod qfq | 取决于 #396/#400/#405 最终拍板的窗前交易日数 `N_total`；建议与 (a)(b) 合并为一次窗口 `20101201`（或更早，按 `N_total`）至 `20221229` 的 raw 补采（§4.5） |
| **(d) 2012–2026 已退市沪深 A 股日线历史与 ST/停牌标记** | **只能部分满足（仅 2023 起局部 raw，无 ST 标记）** | `qstock.stock_daily_raw` 中 **151 只**退市参照股（占 353 申万参照缺失集的 42.8%）在 `2022-12-30`（或上市日 `20230201`）至各自退市日的 raw 日线（62,674 股票日，内部缺日 0，质量 A-/B+：有 `tradestatus` 但无 `is_st`，6 行退市整理期 `ts=0` 失真）；`adj3` 6,759 行只在 58 只当前隔离股上（非这 151 只退市股主体） | ① 151 只中 150 只缺 `2022-12-30` 之前的全部历史（`2012`–`2022` 段全缺）；② 其余约 202 只申万参照退市股（及不在申万字典里的退市股）本地连 2023 后日线也没有；③ **所有退市股本机都没有历史逐日 `is_st`**（`stock_list` 是非 PIT 快照，`stock_daily` 无 `is_st` 列）；④ `efinance qfq` 那批退市代码含 7,959+ 行退市后幽灵行，不可用 | 需先取含 `status="0"` 退市股的完整历史代码清单（源码与接口须地图外确认），再按代码拉 `adjustflag='3'` 日线并保留 `isST` 字段落 Parquet（见 §4.4 与 §4.5） |

### 4.1 需求 (a) 细节：精确交易日轴拼接与 VWAP 折算的本质输入

先澄清一个对 #400 有利的公式事实：`stock_daily_qfq` 的 `volume`（股）与 `amount`（万元）**本身已是未复权原值**（#397 §2.2.2 实测 46,668/46,668 与归档 raw 完全一致），所以原始 VWAP `vwap_raw = amount×10000/volume` 不需要任何补采就能得到；只有把 `vwap_raw` 折算到当日 qfq 尺度时才需要乘数 `m_now(t)`：
```text
vwap_qfq(t) = vwap_raw(t) * m_now(t) = (amount(t)*10000/volume(t)) * (close_qfq(t)/close_raw(t))
```
在 VWAP 公式里只要给 `m_now(t)` 即可，而**有任一日期真实的 `raw_close(t)` 就能与当日 `close_qfq(t)` 直接相除得到 `m_now(t)`**——不必反推出完整 `foreAdjustFactor` 事件链。这也是「补 raw 即同时解锁 (a) 和 (b)」的原因。

`20120104`–`20261223` 全窗口交易日账（对照 prod `index_daily` `000001` 交易日历，共 **3,636** 天）：

| 子区间 | 日历交易日数 | 本地全市场 raw 状态 | 本地来源与覆盖 |
|---|---:|---|---|
| `20120104`–`20221229` | **2,672** | ❌ 全市场全缺（仅 29 股 `.scratch` 局部小样本有 raw） | 无全市场来源 |
| `20221230`–`20261117` | **938** | ✅ 全市场完整（938/938 天有全市场数据，股票跨度内 0 缺日） | `qstock.stock_daily_raw`：4,797,979 行 / 5,375 股 |
| `20261118`–`20261201` | **10** | ❌ **全市场整段缺失的精确 10 个交易日**（完整 `yyyymmdd`：`20261118, 20261119, 20261120, 20261123, 20261124, 20261125, 20261126, 20261127, 20261130, 20261201`） | 仅 `qstock_verify_354` 的 5 股（50 行）与 prod `zt_pool` 1,529 个涨停/跌停/炸板股票日（2.93%）有局部 raw 价 |
| `20261202`–`20261204` | **3** | ✅ 全市场有（每日 5,224～5,225 行） | `qstock_test_qfq.stock_daily_raw`（15,674 行）；prod qfq `raw_identity` 行亦含当日 raw 价 |
| `20261207`–`20261223` | **13** | ✅ 全市场有（每日 5,223～5,225 行） | `qstock_prod.stock_daily_raw`（67,908 行，活库每日追加） |
| 合计 | **3,636** | **有全市场 954 天（26.24%）；缺全市场 2,682 天（73.76%）** | 954 = 938 + 3 + 13；2,682 = 2,672 + 10（精确闭合） |

补充：对于 `20221230`–`20261117` 这 938 天，prod `stock_daily_qfq` 的 5,227 只当前股票里有 **5,224 只**在 `qstock.stock_daily_raw` 有行（只缺 `688845`、`301661`、`301639` 3 只在 11-17 之后才上市的新股）；而这 3 只新股的**上市后全部交易日 raw** 由 `qstock_test_qfq` + `qstock_prod` 的 raw 完整覆盖（实测：`688845` `test_qfq` 3 行 `20261202`–`04` + prod 13 行 `20261207`–`23` = 16 行全历史；`301661` prod 12 行 `20261208`–`23` = 12 行全历史；`301639` prod 1 行 `20261223` = 1 行全历史，与 prod qfq 各自首末日期精确一致）——即在已有 954 天全市场覆盖的窗口内，全部 5,227 只当前股票在各自上市日之后的已覆盖交易日（除 10 个缺口日外）均有本地 raw 行，另加 151 只退市股片段。

### 4.2 需求 (b) 细节：`m_t` 可用边界与推荐公式

- **可用窗口**：核心精确窗口为 **`2022-12-30`–`2026-11-17`**（4,687,655 个干净股票日 / 5,166 股）。拼接 `20261202`–`20261204`（`qstock_test_qfq` raw）与 `20261207`–`20261223`（prod raw）后，只要计算 `m_now(t)` 时**按股票使用同一基准日的 prod qfq 序列**（或先一次性把 prod qfq 冻结成只读快照再算比值，避免活库日间重锚），并剔除 58 只混合隔离股与含 `adjustment_status` pending 断点的股票窗口，`m_now(t) = close_q(t)/close_raw(t)` 在这些重叠日同样成立；注意 `20261118`–`20261201` 10 个缺口日两侧 `m` 可能发生跳变（已实测在 12-01 锚股票中有 **95 股**在该区间发生 `m` 下降），**严禁用缺口前 `m` 直接前向填充跨过这 10 天**。
- **用于消除非 PIT `DELTA` 扭曲**：若研究窗口 `t-n … t` 整体落在已覆盖干净重叠段内，直接用锚定到 `t`（或固定历史基准日 `t_base`）的价格序列 `P(t; t_base) = close_raw(t) * m_now(t) / m_now(t_base)` 代入因子公式，则窗口两端共享的个股后视缩放因子完全消去（数学上与 #397 §3.2 推导的 PIT 锚等价，残差仅来自上游 6 位小数因子精度）。对 `DELTA(CLOSE,n)` 而言，`P_PIT(t; t) - P_PIT(t-n; t) = close_raw(t) - close_raw(t-n) * m(t-n; t)` 即回到 `t` 时点未除权扭曲的真实尺度差。
- **为什么不能用 `stock_adjust_factor` 覆盖 2012–2022**：该表 `min(ex_date)='20230106'`，pre-2023 事件为 **0 行**，`stock_factor_state` 只存窗口相对状态而非历史逐日因子序列，`stock_daily_hfq` 也只从 `20230103` 开始——本地没有任何 pre-2023 的全市场因子表。

### 4.3 需求 (c) 细节：窗前 `统计前置 staging` 深度与本地可得性

术语遵循 `CONTEXT.md:212-214`「统计前置 staging：历史窗口早期派生统计所需的窗前输入，只参与计算、不写入窗口外业务表」。本票只盘点本地是否已有该输入，不在库内建窗外业务数据。

**1. 窗前交易日数 `N` 与精确起点日历**（用 prod `index_daily` `000001` 上证指数实际交易日历精确倒数 `N` 个 `< '20120104'` 的交易日）：

| 因子价量回看交易日数 `N`（场景说明） | 窗前最早需要的交易日（含当日） | 说明 |
|---:|---|---|
| `N = 20` | `20111205` | 短窗因子（若 #396/#402 结论最大窗很短） |
| `N = 60` | `20111010` | 季级窗口 |
| `N = 120` | `20110708` | 半年窗口 |
| `N = 250` | **`20101224`** | 一年窗口：**2011 自然年全年只有 `244` 个交易日**，还差 `6` 个交易日在 **2010 年 12 月下旬**（`20101224`–`20101231` 恰 6 个交易日），仅采 2011 自然年不够 250 日 |
| `N = 260` / `300` | `20101210` / `20101015` | 带安全余量场景 |
| `N = 312`（示例：`n_max=60` + `T=250` + `d=2` 双层预热叠加） | **`20100917`** | 若要求回测首个交易日就输出满 `T=250` 日因子收益均值的合成阿尔法（该日起至 `20221229` 共 `2,984` 个交易日） |
| `N = 500` / `600` | `20091214` / `20090717` | 更深合成预热场景 |

**必须提示 #400 / #405 / #408 决策的双层预热问题**：报告用「过去 T=250 日因子收益均值」合成阿尔法（地图 R2-Q6 基线）。**因子价格序列的窗前 `n_max` 与因子收益合成所需的过去 `T=250` 个因子交易日是两层不同的预热**：如果要求从 `2012-01` 首个回测日起就有满窗 T=250 的阿尔法预测，那么窗前 staging 不只要够单因子回看 `n_max`，还要在窗前先产生 `250` 个交易日的截面因子及随后 1～`d` 日因子收益（`d` 为预测周期，`report` 口径 `d=1..5`、应用层 T+2 预测见地图 R2-Q5/Q6），合计 `N_total ≈ n_max + 250 + d` 个交易日（例如 `n_max=60, d=2` 时 `N_total = 312`，按 `000001` 日历精确倒数得最早交易日起点为 **`20100917`**）。具体 `N_total` 数值须由 #396/#402 的 `n_max` 与 #405/#408 的合成起点规则共同拍板后从交易日历精确锁定。**另一种合规设计**是不扩大窗前补采，而是让开发/复现窗的收益回测起点从 `start + (n_max + T 预热)` 之后开始（首段只算因子值、等满 250 日历史因子收益后再开始组合回测）——这是地图内设计选择，应由 #400/#405 拍板，本票不替用户决定。无论选哪种，#396 关闭后都应把 `N_total` 写成精确参数绑定进 staging manifest。

**2. 本地窗前数据的实际盘点**：
- **指数（✅ 零上游已满足）**：`qstock_prod.index_daily` 的 `000905`/`000300`（`20050104` 起）、`000001`（`19901219` 起）覆盖上表全部候选起点，且与 #397 实测 `2012` 后零缺口同源。
- **全市场个股（❌ 不满足）**：
  - `prod.stock_daily_qfq`、`qstock_test_qfq.stock_daily_qfq` 均从 `20120104` 开始，**0 行 2011 数据**；PG 内只有 `qstock_test_qfq_smoke` 的 `000001`/`600519` 两只股票有 `20050104`–`2012` 的 `adjustflag=2` qfq（10,626 行两股合计），没有全市场 2011 qfq。
  - 本地 2011 raw 只有 `.scratch` 的 **10 只股票**（全名单见 §3.4），覆盖率相对 2011 年沪深在市股票（legacy `stock_daily` efinance 2011 有 **2,256** 个代码；申万字典 `effective_date <= '2011-12-31'` 的沪深 `0/3/6` 代码有 **2,399** 个）不到 **0.5%**。
  - legacy `qstock.stock_daily` efinance 2011（500,850 行 / 2,256 代码）为什么不能顶替窗前 staging：① **差额法 qfq 价格**，2011 年即有 **13,777 行非正价 / 121 股**，价格水平在窗口内可被分红减项压穿零轴；② 窗口从 2011 跨进 2012 时，prod 2012 qfq 是**乘数法且锚在 2026-12-01**，两边刻度不同——在拼接点用比值缩放只对无中间分红股票成立，对 2011 年发生过分红送股的股票，差额法与乘数法跨期收益不同（已实测 `change_percent` 列也不是 raw `pctChg`），在拼接处产生人为收益跳变；③ `volume` 为手（须 ×100 归一为股）、`amount` 为万元、`tradestatus` **100% NULL**、无 `is_st` 列；④ 代码错配/左截断问题使 2011 截面本身也不是干净的历史全 A Universe（2,256 个代码 vs 申万 2,399 个参照代码，且含早已退市 `PT` 类代码与缺真实退市参照）。结论：**不能用它给 2012 年初做可信窗前价格/收益输入**（若只取 `volume×100` 与 `amount` 做纯量额均值类窗口，也仅覆盖约 2,256 个非干净代码且缺对应股票 2012 年初同键对齐核验，不建议混入首版底座）。

### 4.4 需求 (d) 细节：退市股历史与 ST/停牌标记的本地边界

- **本地唯一可信来源**：`qstock.stock_daily_raw` 中的 **151 个退市代码**（明细集合可从本票 JSON 与 §5 脚本规则复现：`stock_daily_raw` 有行、`prod.stock_daily_qfq` 0 行、首字符 `0/3/6`；实测 151/151 同时满足 `不在 prod stock_list` 且在 #397 的 353 申万缺失参照集中）。覆盖窗口为各自 `max('20221230', 上市首行日)` 至退市最后交易日（150 只从 `20221230` 起、1 只 `601059` 从 `20230201` 起），内部交易日 **0 缺行**；有真实 `open/high/low/close/preclose/volume(股)/amount(万元)/turnover_rate` 与 `tradestatus`。
- **明确缺口**：
  1. **时间左截断（对 2012–2022 幸存者偏差改善为 0 行）**：151 只退市参照股中，150 只在本地 raw 里全部从 `2022-12-30` 起才有行、1 只（`601059`）从 `2023-02-01` 起才有行 → **在 `2012-01-04` 至 `2022-12-29` 的任何一个历史横截面上，本机所有 PG 表与 dump 能为退市股提供的历史行情行数都是 `0`**！也就是说，本机 raw 只能在 `2023-01-03` 之后的回测横截面把这 151 只退市股加回来；#397 报告的 `2012`–`2022` 年约 11%–12% 幸存者偏差，**本机零上游数据无法缓解**，必须地图外补采这 151 只（及其余退市股）在 `2012`–`2022` 期间的日线。
  2. `is_st` 完全缺失：本地没有任何含历史退市股逐日 `isST` 的表或缓存（`stock_daily_raw` 无此列；`stock_daily` 无此列；#208 的 2 只退市股 `000016`/`600200` 在 `.scratch/qfq_sample_208` 的 `raw` 文件里**有逐日 `isST` 列**——所以 `.scratch` 中实际有 `isST` 历史的是那 20 股小样本内的 2 只退市股，全市场退市股无 `isST`）。`qstock.stock_list` 的 `stock_name` 是 2026-10-13 efinance 与 10-14/11-17 akshare 混合快照（不少名字残留旧 ST/PT 名，如 `*ST康佳A` 配在已退市的 `000016` 上），**不能当逐日 PIT `is_st`**。
  3. 停牌标记在退市整理期附近有失真（§2.2.5 的 6 行 `ts=0 & volume>0`）。
  4. `efinance qfq` 中另外那批 SW 缺失代码不可用来补 (d)（§2.2.8 已证 44/150 含退市后幽灵行共 7,959 行、107 只异常代码延续到 `20261013`、差额法非正价与 volume 手单位）。

### 4.5 若走地图外补采：路线、协议动作与预算估算输入（本票未执行任何上游请求）

以下均为**给地图外任务（需用户授权 baostock 租约或 fuyao 请求）的预算估算输入**，数字基于本机源码参数、本地 `collection_log`/归档实测锚点与显式假设推导；未在本票做新探针。凡未经实测的长期节流/接口稳定性均标**待验证**。

**已核实的源码与实测锚点（一手来源）**：
- **按日全市场 raw 接口**：`BaostockApi.fetch_astock_daily(trade_date)` 调用 `query_daily_history_k_AStock(date=...)`，源码注释明确 **`单页 20,000 行`**（`src/qstock_core/runtime/baostock_api.py:256-263`）。全市场单日约 5,000～5,600 行 → **一天 1 个 query 动作即可拉完，无需翻页**。本地实测锚点：`adj-backfill-daily_20230101_20261104.stdout.json` 中 929 个 raw 日选中（含 D-1），`upstream_requests.raw_attempts = 930`（约 1 次尝试/日）；`qstock.collection_log` 显示该按日接口单日任务（含 fetch + 写 `stock_daily_raw` + 台账）实测耗时 **`12.94 / 14.23 / 16.21 / 19.32` 秒**（2026-11-11～16 四日样本）。字段映射 `map_astock_daily_rows`（`baostock_adapter.py:269-302`）产出 OHLC/`preclose`/`volume(股)`/`amount(万元)`/`turn`/`tradestatus`/`pctChg`/`adjustflag`（不映射 `isST`，上游默认返回列是否含 `isST` 未在源码中显式请求 → **按日接口的 `isST` 可得性标待验证**）。
- **按日全市场复权因子事件接口**：`BaostockApi.fetch_daily_adjust_factor(trade_date)` 调用 `query_daily_adjust_factor(date=...)`（`baostock_api.py:265-275`）。本地 `adj_backfill_final.stdout.json` 实测 3 个交易日窗口 `factor_attempts=3`（1 次/日），#163/#164 用它在 928 个因子日拿到 17,538 条事件（事件型 `backAdjustFactor` 变化，非现成逐日 `fore`）。
- **逐股 K 线接口**：`query_history_k_data_plus` 显式字段串 `_QFQ_FIELDS` 含 **`isST`、`preclose`、`turn`、`tradestatus`** 共 14 列（`baostock_adapter.py:29-32,115`），`adjustflag` 支持 `'3'`（不复权，`baostock_adapter.py:33`）——**已实测验证** `.scratch/qfq_sample_208/run/raw/` 中 `raw.json.gz` 就是 `adjustflag=3` 且 `fields` 恰为这 14 列（含 `isST`），所以逐股路线能**确定同时拿到退市股/在市股的 raw OHLC 和逐日 `isST`**。分页大小 `PAGE_SIZE = 2000`（`qfq_backfill.py:65`），实测 `000001` 3,620 行 `pages=2`。
- **退市股代码清单障碍**：现役 `stock_list` 映射明确过滤 `r.get("status", "1") != "1"`（`baostock_adapter.py:54,63`），本地 PG 无完整退市代码主表（`ipo_calendar` 在 prod 为 0 行）。**地图外必须先获取含 `status="0"` 退市代码的历史股票清单**（上游可用接口形态、是否含全部 2012–2026 退市股及请求次数均**待验证**，或用交易所公开退市名单 CSV 导入）。
- **节流与预算纪律**：协议动作按 `login/logout/query/page` 计入本地自然日预算，`45,000` 警告、`50,000` 停止（`baostock_api.py:10`）。默认 `ThrottlePolicy.default()` 随机间隔 **`50–888 ms`**（均值约 `469 ms`），源码注释 `baostock_throttle.py:3,12-13` 明写这是 2026-12-03 用户接受直接启用的参数，**长期安全性待验证**。必须遵守 ADR 0019：显式实例租约、锁冲突不静默换源、单租约单会话复用、单请求 60s 超时、连续 3 个逻辑查询连接失败熔断。

**合并缺口窗口定义（供 #400/#409 选择）**：
- 方案 W1（只补 (a)(b) 的 2012–2022 主体 + 10 日缺口，不含 2011 窗前）：交易日数 = `2,672 + 10` = **2,682 个全市场交易日**。
- 方案 W2（含 `N=250` 窗前所需的 `20101224` 并留约 1 个月余量到 `20101201`）：补采区间 `20101201`–`20221229`（**2,939 个交易日**，实测对照 `000001` 日历）+ 10 缺口日 = **2,949 个全市场交易日**。
- 方案 W3（示例：若拍板按 `n_max=60 + T=250 + d=2` 双层预热，需从 **`20100917`** 起补）：`20100917`–`20221229` 为 **`2,984` 个交易日** + 10 缺口日 = **`2,994` 个全市场交易日**（若选定 `N_total` 不同，起点按交易日历精确重取；补采协议动作按交易日数线性缩放）。

| 补采路线 | 覆盖能力与附带字段 | 协议动作估算（baostock）/ HTTP 次数（fuyao） | 日预算占比与串行耗时估算（明确标假设） | 主要风险与前置条件 |
|---|---|---|---|---|
| **路线 B1：baostock 按日全市场 raw**（`fetch_astock_daily` / `query_daily_history_k_AStock`）补 W1/W2/W3，10 缺口日同批 | 全市场每日 ~5,200 只 raw OHLC/preclose/volume/amount/turn/tradestatus（含停牌行）。**`isST` 是否由上游按日接口默认返回：待验证**（现役映射未取） | 单页 20,000 行 → 每交易日 **1 次 query**、0 次 page。按 W2（2,949 天）+ login/logout 余量 ≈ **`2,950`～`3,000` 协议动作**。若再叠加每日 `query_daily_adjust_factor`（可选，非必须）再加 ~2,949 次 query，合计 **~5,900–6,000 协议动作** | W2 raw-only：占 45,000 警戒线 **~6.6%**（叠加因子接口也仅 **~13.3%**），**单日预算内可完成**。耗时：若直落 Parquet（不写 PG）纯 fetch+解析按假设 `1.5–5 s/日` 估 **约 1.2–4.1 小时**（**待限定样本实测验证**）；若参照含写库的 `collection_log` 12.9–19.3s/日 上界则 **10.5–15.6 小时**（可分 2–3 个自然日窗口跑） | 最快覆盖全市场非退市股 raw，但**不含已退市股票**（按日全市场接口返回当日在市 A 股集合，历史退市股在当日是否出现在该接口需实测，#163 窗口 `20230101` 起只产出 5,375 股且 2026-11 前退市股大部分在 2023–2026 内退市才进来——对 `2012`–`2022` 期间已退市的股票能否用按日接口在 2015 年某日抓到，**必须用 1～2 个已知退市日做受控探针验证，不能假定**！这是路线 B1 最大的未验证前提，见 §6 V1） |
| **路线 B2：baostock 逐股 `query_history_k_data_plus(adjustflag='3', 14字段含isST)`** 按代码清单（含退市代码清单） | 每股确定返回 raw OHLC/preclose/volume/amount/`turn`/`tradestatus`/逐日 **`isST`**；指定退市代码即可拉退市股历史 | 每股窗口约 2,939–2,984 行（对应 W2/W3） → 按 `PAGE_SIZE=2000` 为 **2 页/股**（`query` 1 + `page` 1 ≈ **2 协议动作/股**，最后不足页或终止页规则使实际为 2～3 动作/股；保守按 2～3 动作/股估）：<br>• 只拉当前在市约 5,250 股补 W2 → 约 **10,500–15,750** 动作；<br>• 加退市代码后按 ~5,800～6,500 股估 → **约 12,000–19,500 协议动作**（退市股精确代码总数待清单接口实测） | 保守 12,000–19,500 动作占 45,000 警戒线的 **27%–43%** → **单日预算内可行（若再放大退市股数量超出预期，须按断点分 2 天跑，遵守日预算与 `--resume` 纪律）**。耗时：纯节流 `469ms` 均值 × 15,000 动作 ≈ **2.0 小时纯节流**，加网络/解析按每动作 0.2–1.0s 估总墙钟 **约 2.5–5.5 小时**（估算，待小样本实测） | **唯一能同时确定满足 (a) 补全 raw + (b) `m_t`（经 `close_q/close_raw`）+ 退市股历史与逐日 `isST` 的 baostock 路线**（窗前深度只需随 W1/W2/W3 调整起点）。前置：① 获取完整含 `status="0"` 的退市代码清单；② 对历史退市股验证上游 `query_history_k_data_plus` 仍返回其退市前完整数据（#397 已用 `000016`/`600200` 归档证实上游对这两只确有完整日线）；③ 遵守 `query_adjust_factor` 稀疏教训，不依赖未验证的默认 `query_adjust_factor` 单窗返回 |
| **路线 F1：fuyao 官方 dump 下载**（地图外、需用户明确授权 fuyao 请求，**本机当前无这些完整文件**） | ① `adjustment-factors` dump（官方称全部历史分红/送股/配股事件，列含 `allotment_*`）；② `daily-k` 10 年未复权 dump（`volume` 股、`turnover` 元，`adjusted='none'`） | 每个 dump = **1 次 `download-url` 签名 API + 1 次 S3 GET = 2 次 HTTP**；两个全下共 **4 次 HTTP**（不走 baostock 配额）。支持 `Range` 分段/续传（实测响应头 `accept-ranges: bytes`，预签名 300s 过期、绑定 GET，续传需在有效期内重签或分块拉） | 不耗 baostock 预算；fuyao 侧限流桶/日额度 `daily_limited` **数值未知（待验证）**，#301 实测 12-18/19/20 串行未撞 429/限流（单样本不外推）。S3 下载速度 12-20 实测仅 **~98–176 KB/s**（1 MB 文件 10.7s 完整；183.9 MB 大文件在 352.4s 处断流）→ **183.9 MB 全量按当时速率需 ~18 分钟但单连接在 ~352s 被提前断流的风险已发生 1 次，必须用 `Range` 分块 + 块级 SHA256/字节偏移校验 + 重签 URL 策略，并把成功率标待验证** | **即使成功也受两个硬边界约束**：`daily-k` 上限 10 年（约 `2016-12` 起）**仍缺 `2010-12`–`2016-11` raw**；10 年段是否含退市股未证实、`daily-k` **停牌股无行**、无 `isST`/`tradestatus` 列。`adjustment-factors` 是事件参数不是现成 `fore` 乘数，自算精度与全历史完整性**必须先小样本对拍验证** |
| **路线 H1：混合低成本方案（若探针验证成立可优先评估）** | 先用 fuyao `adjustment-factors`（2 次 HTTP）+ `daily-k`（2 次 HTTP，断点续传）覆盖近 10 年 raw/事件，再用 baostock 只补 fuyao 覆盖不到的 **`2010-12`–`2016-11`（及退市股）** | baostock 补 `20101201`–`20161130`（粗估约 1,470 个交易日，精确日数按日历查）若走按日接口只需 ~**1,500** 协议动作（但退市股与窗前 `isST` 仍受上述接口边界约束） | baostock 占用极小；fuyao 仅 4 次签名/GET 端点请求但大文件续传工程量增加 | 属于「先验证、再组合」优化方向，**不建议在未经小样本验证 `daily-k` 历史起点、退市股覆盖和 `adjustment-factors` 因子精度前直接拍板替代 B2** |

**结论性建议（给 #400 / 地图外数据建设票）**：如果目标是**严格一次性把 (a)(b)(c)(d) 的可信底座补齐并保留逐日 `isST`**，**路线 B2（显式含退市代码清单的逐股 `adjustflag='3'` + 14 字段接口直落 Parquet）的语义最完整**（不依赖未验证的按日接口对退市股与 `isST` 的返回行为，协议动作约 1.2–1.95 万、在 45,000 日预算内，可断点续传、串行执行、落本地 Parquet 而不写生产 PG）。如果只需**当前存活沪深 A 股在 2012 年后的 VWAP 尺度折算**而不强求退市股与 `isST`，路线 B1 协议动作最少（~3,000 次），但必须先做极小样本探针确认 2015 年某日 `query_daily_history_k_AStock` 是否包含当日在市的股票（含后来退市股）及返回列是否带 `isST`。

---


## 5. 必查项 4：可复用性、写入方现状与「只读导出 + Parquet + manifest 哈希」冻结契约

### 5.1 候选数据源是否仍被写、schema/口径是否文档化与复用风险矩阵

| 候选源 | 现在是否仍被写入？（一手证据） | schema / 口径文档化状态 | 主要风险与使用建议 | 可冻结性评级 |
|---|---|---|---|---|
| `qstock.stock_daily_raw` | **冻结未写**：`max(updated_at)='2026-11-18 09:23:12+08'`，距核查日已 36 天；除本票只读连接外 `pg_stat_activity` 对 `qstock` 无其他活动连接；crontab 为空、无 stock 类 LaunchAgents、无运行中的 scheduler 进程；legacy B0 写模块已随 #234 退出 active 代码库 | DDL 结构与 `src/qstock_cli/sql/019_stock_daily_raw.sql` 现役 `stock_daily_raw` 相同（`volume` 股、`amount` 万元、`preclose` 原始价）；`volume`/`amount` 单位经本票实测确认 | **唯一残余写入风险是人工把 `PG_DSN` 环境变量指向 `qstock`**：现役 `morning`/`close` 的 raw 面（`docs/database-dictionary.md:263`）仍会写 `stock_daily_raw`。因此研究侧绝不把生产命令指向它；导出用只读事务一次冻结到 Parquet，之后只读 Parquet | **S（极高）**：静态、可精确重读核验、无自动写入方；**建议尽快优先冻结归档以防磁盘清理误删 `qstock`** |
| `qstock.stock_daily` / `stock_daily_hfq` / `stock_adjust_factor` / `stock_factor_state` | 同样自 `2026-11-18` 起冻结 | `stock_daily` 为旧 legacy 口径：跨源 `adj`/`source` 混合、`volume` 手/股混用、差额法 `efinance` 非正价、无 `preclose`/`is_st`，`CONTEXT.md`/`database-dictionary` 已退出该口径，#152/#156/#194 有明确污染记录 | 即使冻结成 Parquet，也**不能把其中 efinance `qfq` 当 raw 或 `m_t`**；`stock_adjust_factor` 只能作为 `2023`–`2026` `backAdjustFactor` 事件审计附件（需标注 `000002` 等异常行） | 仅审计用途冻结，不进价格底座 |
| `qstock_test_qfq.stock_daily_raw` 与 `stock_daily_qfq` | **当前无日常写入，但允许人工基准维护**：raw `updated_at` 全在 `2026-12-08 19:02`–`19:06`，qfq `max(updated_at)='2026-12-09 09:35:29'`；AGENTS.md 规定 `qstock_test_qfq` 是 qfq 测试基准库（「变更仍走固定 CLI 和可复验工件，不随专用测试库销毁」），并非永不改动的只读介质 | schema 与现役 `stock_daily_qfq`/`stock_daily_raw` 完全一致（字段、单位、锚语义在 `docs/database-dictionary.md` 与 ADR 0021 有文档）；含 58 股 `adjustflag=3` 隔离、`20261202`–`04` `is_st` NULL（#412 同源根因） | 若被某次基准刷新重写，直连读取结果会漂移 → **必须一次性导出成带哈希 Parquet 后不再直连读库**；混合 58 股与 `is_st` NULL 规则须写进 manifest | **A（高，导出冻结后 S）** |
| `qstock_prod.stock_daily_qfq` / `stock_daily_raw` / `index_daily` / `sw_*` | **活生产库，每天写入并重锚**：12-24 上午刚跑过 `prod-backfill-20261224`（`result-summary.md`）；`stock_daily_qfq` 每发生除权事件会本地重算 `< ex_date` 的历史价格（`src/qstock_cli/repository.py:270-295`，引自 #397 §2.2.2） | 文档最完备（`docs/database-dictionary.md`、ADR 0021、#397 报告逐节实测）；已知 `is_st` 在 `>=20261202` 大面积 NULL（#412/#397） | 直接跨天多次从活库查询会导致历史价格与锚漂移、哈希不一致（#397 §7.2 已论证）。**绝不能在回测中边跑边查活库**，必须一次性导出固定快照到 Parquet 并冻结 manifest | 导出冻结后 **S**；直连活库复用性 **D** |
| 本地 24 个 `.dump` | 文件静态（最后修改时间分别为 2026-11-06～2026-12-23；核查期间未写），但 11 个无预先哈希记录 | custom 格式自带 `COPY` 列名；13 个有 SHA256 旁证/文档/manifest 核验 | 已证内容全部落在活库已覆盖范围内；为提取它们建新库恢复属多余写库与 IO（且违反本票不恢复纪律） | **无需恢复冻结**（直接从对应 PG 源表只读导出即可） |
| 本地 `response.json.gz` 与 #223/#229 qfq 冻结族 | 静态归档文件；`.venv/bin/files` 位置特殊（不在正常 `files/` 下），有被误清理风险；#223/#229 在 `files/` 下 | 自带 `response_sha256`（本票 16,159 个全量重算 100% 通过）与 `validation.json`/`commit.json` 交叉核验，#223 有 `stock_manifest.csv` + 双层 sha256 链 | 全是 `adjustflag=2` 的 qfq 响应（仅 58 股含 6,759 行 `3`），**不能当 raw**；若选用其作为 qfq 锚定快照，直接读取并保留原 `response_sha256`/`data_file_sha256` 映射进新 manifest | **A/S**（静态自证哈希完整；主要缺点是非 PIT 锚与混合隔离同前） |
| `.scratch/qfq_sample_208/` 等 20～29 股缓存 | 文件静态（mtime 2026-10/11），但在 `.scratch` 目录下，容易被清理任务回收 | #208 有研究文档与 `meta` 字段；tencent `.txt` 无正式 schema 文档且 volume 手/股按板块混用（本票已实测标定） | 覆盖股票极少；若要用作方法学测试基准，应连同其 SHA256 一起复制进受管 Parquet 工件目录而非依赖 `.scratch` 存续 | **A（冻结后）/ 原路径存续风险中** |

### 5.2 如何把可信旧库数据离线冻结成「只读导出快照 + Parquet + manifest 哈希」（不动原库）

原则（与 AGENTS.md 数据库纪律、地图 R2-Q2/R2-Q5 及 ADR 0021 §10「派生工件绑定输入哈希与代码/规则版本」一致）：**只读导出、不建 PG 表、不写任何业务库、不修改原库 schema；快照一次生成、永不原地覆盖；研究引擎只读 Parquet 与 manifest。**

#### 5.2.1 导出执行方式（确保在 `statement_timeout=15000` 下零超时、零大内存峰值）

1. **PG 源表**：用 `psycopg2` 建立专用只读连接。对 `qstock`、`qstock_test_qfq` 这类已冻结、无并发写者的源库，直接用题内指定参数即可：`options="-c default_transaction_read_only=on -c statement_timeout=15000"`。对 `qstock_prod` 这类可能有并发写入的活库，为保证按月分片多次 `SELECT` 读到**同一个数据库快照**（默认 `READ COMMITTED` 下每条 SQL 会取新快照，分片间可能混入后台新写入），在连接串 `options` 里加 `default_transaction_isolation=repeatable\ read`（注意 libpq `options` 按空格切分，值内空格**必须用反斜杠 `\ ` 转义**，不能用单引号包裹——本票实测单引号会在启动时报 `FATAL: invalid value`，改用反斜杠空格后实测连接成功）。完整实测通过代码（纯启动 GUC 参数，无需任何 SQL `SET`，未触发本票 SQL 守门器）：
   ```python
   conn = psycopg2.connect(
       host="localhost", dbname="qstock_prod", connect_timeout=5,
       options=r"-c default_transaction_isolation=repeatable\ read -c default_transaction_read_only=on -c statement_timeout=15000",
   )
   # 建连后 SELECT current_setting('transaction_isolation'), current_setting('transaction_read_only'),
   #                current_setting('statement_timeout')
   # 本票实测返回：('repeatable read', 'on', '15s')
   ```
   - `statement_timeout` 限制的是**单条 SQL 语句**执行时间，不是整个事务总时长。在上述单一 `REPEATABLE READ` 只读事务内，**按 `trade_date` 月度分片**执行（列清单显式列出、参数绑定，不用字符串拼接外部输入）：
     `SELECT <显式列清单> FROM public.stock_daily_raw WHERE trade_date >= %s AND trade_date < %s ORDER BY stock_code, trade_date`
     每片 1 个月约 10～13 万行，走 `idx_stock_daily_raw_date` 索引（本票按年/日切片实测单查询 0.4～1.5 秒，远低于 15 秒超时）。对 `stock_daily_qfq`（13M 行）同样按月分片（必要时改半月分片保证单条 <15 秒），先 `EXPLAIN (COSTS OFF)` 确认计划正常。
   - 用 `pyarrow.parquet.ParquetWriter` 分 `row_group`（每片或每 20 万行一个 row group）顺序写出，内存占用恒定（几百 MB 以内，本机 16 GB RAM 足够）。整个导出在同一事务内完成后 `conn.rollback(); conn.close()`，保证整批文件属于同一一致性快照。

2. **静态归档文件**（`.scratch` JSON/CSV、`response.json.gz`、#223 `data/stocks/*.jsonl.gz`）：直接用 Python 只读打开解析 → 规范化为相同 schema 后写 Parquet；**不改、不移、不删原文件**。对 `response.json.gz` 抽取时先逐个断言 `response_sha256` 重算通过（本票已全量验证通过），并把源文件相对路径、`response_sha256`、文件字节 `sha256` 一并记入 manifest 溯源清单。
3. **`.dump` 文件（备用离线方案）**：本票已证明 24 个 dump 对 raw/因子均无超出 PG 活库的内容，故**推荐直接从 `qstock` / `qstock_test_qfq` / `qstock_prod` 源表只读导出，不碰 dump**。若未来某 dump 成为唯一载体，也**不必建库恢复**：用 `subprocess.Popen(["pg_restore", "--data-only", "--table=<裸表名>", "-f", "-", dump], stdout=PIPE)` 流式逐行解析 COPY 文本（处理 `\N` 与转义），边读边写 Parquet writer，进程天然只在内存流动、零数据库写入。

#### 5.2.2 建议优先冻结的工件包（零上游，纯本地只读导出即可产生）

| 建议工件名（示例） | 来源 | 窗口 / 行数 / 股票数（本票实测基准） | 在研究中的角色与口径说明 |
|---|---|---|---|
| `raw_legacy_20221230_20261117` | `qstock.stock_daily_raw` | `20221230`–`20261117`，**4,797,979 行 / 5,375 股**（含 **151 只**退市股片段） | **核心零上游 raw 输入**：用于 `vwap_qfq` 折算 `m_now` 与 `2023` 起局部 raw 价格因子；列保留 `tradestatus`、保留全部原始行并新增只读派生布尔列（不覆盖原列） |
| `raw_test_qfq_20261202_20261204` | `qstock_test_qfq.stock_daily_raw` | `20261202`–`20261204`，**15,674 行 / 5,225 股** | 补上 12 月初 3 天 raw 桥（与 #223/#227 dump 中 15,674 行互证一致） |
| `raw_prod_tail_snapshot` | `qstock_prod.stock_daily_raw`（一次性只读快照导出） | 导出时点窗口（本票核查为 `20261207`–`20261223`、67,908 行，若以后执行按当时实际窗口记录） | 只取导出时点切片冻结，避免后续追加导致跨日不可复现 |
| `qfq_baseline_snapshot`（二选一或同时留档并说明锚） | `qstock_test_qfq.stock_daily_qfq`（`13,084,729` 行，锚 `20261201` 更集中）或 #223 冻结族 `data/stocks/*.jsonl.gz`（同为 `13,084,729` 行且自带 `stock_manifest` 哈希链） | `20120104`–`20261204` / `13,084,729` 行 / 5,225 股（#223 可用干净股 5,167 只） | 作为固定 qfq 输入快照，不再读每日重锚的 `qstock_prod`；**必须披露非 PIT 锚（主锚 `20261201`）与幸存者偏差**（仍只含当前存活池） |
| `m_t_now_20221230_20261117`（由上述冻结 Parquet 离线计算） | 前两步冻结后的 Parquet 在客户端离线连接计算 | 预期 **4,687,655 股票日 / 5,166 股**（与干净 qfq 交集），全量门禁核验后写实际通过数 | 物化 `m_now = close_q / close_raw` 与 PIT 辅助比值；**仅覆盖 2022-12-30 以后**，manifest 显式标 `coverage_end='20261117'`，严禁外推或前向填充过 10 缺口日 |
| 辅助维度快照：`sw_industry_class`、`sw_industry_meta`、`index_daily`（`000001/000300/000905/000852`）、混合 58 股与窗口清单、pending 清单（若从 prod 导出）、`.scratch/qfq_sample_208` 20 股 `factor` 参考集 | prod `sw_*` / `index_daily` / `qfq_backfill_commit` 及本地静态文件 | `index_daily` 指数自 1990/2005 起；SW 全字典 12,929 行（#397 实测） | 与 #397 §7.2 窗前 Parquet staging 建议一致，一次性物化，避免研究中多次查活库 |

#### 5.2.3 数据清洗「只标记、不改原值」与 Parquet Schema 规范

- **类型统一**：`stock_code: string`（6 位数字代码字符串，保留前导零，**严禁转 int**）；`trade_date: string`（统一 `yyyymmdd`；若并入 `.scratch` 带 `-` 日期源或 fuyao `date_ms`，在转换边界显式规范为 `yyyymmdd` 并在 manifest 记录转换规则与 `+08:00` 时区）；OHLC/`preclose`/`turnover_rate` 转 `float64`；`volume` 为 `int64`（任何从手换算来的来源必须 `volume*100` 并在 `source_unit_normalized` 标记，原始值放 `volume_raw_native` 备查）；`amount` 为 `float64` 万元；`tradestatus` 为 `int16`（可空）；`is_st` 可空 `int8`（无来源时**保持 NULL，绝不填 0**——与 #397/#412 非 ST 还原纪律一致）。
- **只新增派生质量标志列，不删除或覆盖原始列**（保留审计性）：例如 `flag_close_nonpos`、`flag_ohlc_null`、`flag_ts0_volume_pos`、`flag_not_in_prod_stock_list`、`flag_delisted_window_left_truncated_20221230`。对 `stock_daily` legacy 表若另存审计归档，**必须按 `source` 分行保留**（因唯一键不含 `source` 的写入历史已在库内合并，冻结时保留 `source` 原列，绝不混用 `volume` 单位）。
- **质量门禁（导出时逐断言，失败即不签 `status='verified'`）**：主键 `(stock_code, trade_date)` 重复数 == 0；行数与源库同事务计数一致；`stock_daily_raw` 交易日跨度内缺日数 == 0（已实测基准 0）；与 prod qfq 连接算 `m_now` 时在非除息段的段内相对极差门禁（建议 `<1e-5`，正式全量阈值在门禁跑通 5,166 股后锁定，本票 200 股抽样实测 `<5e-5` 通过率 100%）；`is_st` NULL 行数按窗口规则核对并写入 manifest。

#### 5.2.4 `manifest.json` 哈希绑定契约（防篡改、防口径漂移、防误外推）

建议 manifest 结构（UTF-8 JSON、规范化序列化 `json.dumps(..., ensure_ascii=False, sort_keys=True, separators=(',',':'))` 后计算自身哈希，或附带 `.sha256` sidecar）：

```json
{
  "schema_version": 1,
  "staging_version": "raw-base-410-v1",
  "created_at": "2026-12-24T...+08:00",
  "upstream_requests": 0,
  "source": {
    "kind": "pg_readonly_export | local_archive",
    "dbname": "qstock",
    "table": "public.stock_daily_raw",
    "source_max_updated_at_observed": "2026-11-18 09:23:12.604887+08",
    "extractor_script_sha256": "<导出脚本文件 sha256>",
    "pyarrow_version": "..."
  },
  "window": {"start": "20221230", "end": "20261117"},
  "schema_columns": ["stock_code", "trade_date", "open", "high", "low", "close", "preclose", "volume", "amount", "turnover_rate", "tradestatus", "source", "updated_at"],
  "units": {"volume": "股", "amount": "万元", "turnover_rate": "百分数原值"},
  "files": [
    {"path": "part-202301.parquet", "rows": 0, "size_bytes": 0, "sha256": "<每个 parquet 文件 sha256>"}
  ],
  "totals": {
    "row_count": 0,
    "distinct_stock_count": 0,
    "pk_duplicates": 0,
    "min_trade_date": "20221230",
    "max_trade_date": "20261117",
    "distinct_trade_dates": 0,
    "internal_calendar_missing_stock_days": 0,
    "content_sha256_canonical_v1": "<按业务键排序、固定字段序列化后的全表内容 sha256>"
  },
  "coverage_caveats": {
    "contains_is_st_column": false,
    "delisted_codes_present_after_20221230_only": 151,
    "missing_full_market_dates_in_20221230_20261223": ["20261118", "20261119", "20261120", "20261123", "20261124", "20261125", "20261126", "20261127", "20261130", "20261201"],
    "non_pit_anchor_note": "raw 表本身无复权锚；若配套 qfq 快照须另记 qfq_anchor_date 分布与 mixed_quarantine_codes_sha256"
  }
}
```

- **读取门禁**：任何研究运行启动时先按 manifest 校验所有 Parquet 文件 `sha256` 与 `rows`，并核对 `staging_version` 与预期配置一致；不一致立即报错退出，绝不自动重查活库「补齐」（否则会悄悄换输入）。
- **不可变更新**：源库以后若有新数据或需要扩大窗口，只新建 `staging_version = raw-base-410-v2`（新目录或新前缀），绝不原地改写 `v1` 的任何 Parquet 或 manifest；旧 manifest 的哈希同时写进下游因子值库 manifest（ADR 0021 §10 与地图 R2-Q5 Factor Set Manifest 衔接）。
- **运行环境**：Parquet 读写库（`pyarrow` 或地图 R2-Q6/Q7 允许选用的 `polars`/`duckdb`）按地图已拍板纪律放在**独立研究 extra / 独立 uv 环境**，不加入默认 MCP/CLI 依赖。本票验证 Parquet 时使用的现成只读环境为 `/Users/noasasme/qstock-probes/fuyao-dump-301/venv/bin/python`（`pyarrow` 可用）。

---


## 6. 待验证项清单（本票已闭环的结论 vs 剩余待验证边界）

### 6.0 本票已闭环的上游待验证项（不再留作迷雾）

- **#397 报告 §8 V1「本地已有备份 / dump / 归档工件中是否藏有可离线恢复的全市场历史 raw 价格（或 `fore` 因子）资源」**：**本票已完成全量核查并给出否定裁决（已闭环）**。本机 24 个 `.dump`、全部 23 个 PG 库、16,159 个 qfq `response.json.gz`、344 个 `qfq_backup`、本地 CSV 与 fuyao 落盘文件中，**均不存在可零上游恢复 2012–2026 全市场历史 raw 或 `fore` 因子的隐藏资源**。具体找到的只有：① `qstock.stock_daily_raw` 的 **`20221230`–`20261117`（938 天）**全市场级高质量 raw（外加 `qstock_test_qfq` 12-02～04 与 prod 12-07～23 raw）；② 这 151 只退市股在该后段内的 raw 片段；③ 20～29 股 `.scratch` 小样本的全历史/2011 raw 与因子；④ 1 份不可用的 62MB fuyao 断流残片。VWAP 同尺度折算与精确 `m_t` 对 **2012–2022 主体历史**仍须地图外补采或调整首版口径（§4）。

### 6.1 本票范围内未闭环、需授权或后续票接续的待验证项（V1–V8）

| # | 待验证项 | 本票已证实的边界 | 未证实 / 待验证内容 | 建议验证方式（均需授权，不在本票执行） |
|---|---|---|---|---|
| **V1** | **baostock 按日全市场 raw 接口对「当日在市但后来退市股」与 `isST` 的返回行为** | `fetch_astock_daily` 单页 20,000 行（`baostock_api.py:256-263`），929 日实测约 1 次尝试/日；现役映射 `map_astock_daily_rows` 未取 `isST` | ① 对 2015 年某日调用 `query_daily_history_k_AStock`，返回中是否包含当时在市、后来退市的股票代码（这决定路线 B1 能否顺便覆盖退市股历史，还是必须走逐股 B2）；② 上游默认返回 `fields` 列表中是否含 `isST` | 地图外经用户授权 baostock 租约后做 **≤3 个交易日**（如 1 个 2015 年普通日）串行只读探针，打印 `result.fields` 与股票数、核对已知当时在市后来退市代码是否在内，记录日期/接口/请求数/成败（不外推长期） |
| **V2** | **fuyao `adjustment-factors` 与 `daily-k` 两个完整 dump 的历史深度、退市覆盖与自算因子精度** | 本地**没有**完整文件（只有 2 份 10 日 Parquet 与 1 份 62MB 无 footer 残片）；官方文档称 `adjustment-factors` 含全部历史事件、`daily-k` 为近 10 年未复权日线 | ① `adjustment-factors` ~57,996 行事件的真实最早 `ex_date`、是否覆盖 2012–2026 已退市股票事件、按 `dividend_per_share/per_share_bonus/allotment_*` 自算 `m_t` 与真实 `raw/qfq` 比值的相对误差；② `daily-k` 完整 Parquet 的实际起始日期（10 年起点是否如预期约 2016-12）、是否含已退市股票、历史停牌无行的精确形态；③ `Range` 分块续传能否稳定下完 183.9MB 而不在 ~352s 处断流 | 地图外经用户明确授权 fuyao 请求后，按 fuyao 限流纪律（串行 ≥1.5s、不付费、不注册新账号）下载 `adjustment-factors`（~300KB，2 次 HTTP）与 `daily-k`（`Range` 分块续传落临时工件目录，验证完整 `PAR1` 与 `num_rows` 后再读），在本地与 `qstock` raw / prod qfq 抽样对拍 |
| **V3** | **`m_t = close_q/close_raw` 在全部 5,166 只干净重叠股上的全量门禁结果** | 本票在 200 股 / 185,526 行抽样中验证 991/991 段 `m` 段内极差 `<5e-5`、50 股 `preclose` 比值误差 ≤`2.19e-11`，并精确证明 4,687,655 个干净 qfq 键 100% 有 `qstock` raw 同键 | 未对全部 5,166 股全量逐段跑统一阈值门禁（例如 `local_reanchor` 19 股在个别除息附近 6 位小数因子舍入下的段内最大相对极差是多少、是否存在类似 `stock_adjust_factor` 之外的单票局部异常日） | 在 §5.2 正式导出 Parquet staging 的离线脚本中全量计算段内 `m` 相对极差分布（按已知/自动识别除息日切段），把 P99/最大相对误差与实际异常行清单写入 manifest `quality_report`，阈值不达标股票列入排除清单 |
| **V4** | **窗前 staging 的最终交易日数 `N_total`（依赖 #396/#402 与合成起点规则）** | 已给出精确日历换算表（`N=250`→`20101224`、`N=312`→`20100917` 等）并区分了 `n_max` 价量回看与 `T=250` 因子收益合成预热；#396 在核查时仍 OPEN | #396 最大嵌套回看窗终值、`SMA` 等递推算子最小有效预热规则（#402）、以及 #405/#408 是否允许回测组合起点在 250 日因子收益预热完成之后 | #396/#402 关闭后由 #400（或 #405）拍板 `N_total` 与窗口起点策略，再从 `index_daily` 交易日历锁定精确补采起始日并写入 Spec |
| **V5** | **`stock_daily_raw` 中 6 行 `tradestatus=0 & volume>0` 与退市股 `is_st` 缺失对不可成交/非 ST 判定的影响** | 实测 6 行集中在 `20230615/20`、`20240613` 等且有百万股级成交（如 `300356` `20230620` `-80.70%`），另有 1 行 `300114` `20250217` OHLC 全 NULL；`stock_daily_raw` 无 `is_st` 列 | 上游 `tradestatus` 在这批特殊日期（疑似退市整理期或恢复交易特殊状态）的取值规则；仅用 `volume>0 AND amount>0` 辅助判可成交是否会产生误放行 | 交给 #408（不可成交规则决策）参考本票 7 行明细定契约；对 6 个股票日可在未来已授权 baostock 租约窗口顺带拉单票 14 字段核对上游原始 `tradestatus` 与 `isST`（不单独为此消耗配额） |
| **V6** | **`601059` 于 `20261016` 后无行、不在 prod `stock_list` 的具体公司行为性质** | 实测 `qstock.stock_daily_raw` 自 `20230201` 至 `20261016` 连续覆盖（本票已证跨度内交易日 0 缺行）、`stock_list` 名 `信达证券`（`akshare` 快照 `2026-10-14`），prod `stock_list` 与 qfq 均 0 行 | 属于吸收合并终止上市、换股还是其他状态变更；若属于换股合并，旧股东应映射到新上市代码，回测退市收益口径不同 | 后续退市 Universe 建设票在整理含 `status="0"` 历史股票清单与公司行为（合并/换股退市）分类时一并核实（公开公告只读核查，无需行情配额） |
| **V7** | **非 PIT qfq 在 `2023`–`2026` 段拼接 `raw_identity` 尾行时的锚一致性** | `m_now(t)` 相对同一冻结 qfq 快照自洽；prod 各股票 `qfq_anchor_date` 不全是同一天（5,066 股在 `20261201`，103 股在更晚日期，另有 58 股 NULL，#397 §3.1） | 跨股票使用统一 PIT `t0` 锚时，`m_now(t)/m_now(t0)` 在 `t0` 早于个股 `qfq_anchor_date` 时仍会含个股历史事件重锚差（这是正常数学关系，非错误）；但在 `20261118`–`20261201` 10 缺口日两侧 `m` 跳变使跨缺口窗口 `DELTA` 缺锚 | 在 §5.2 冻结 Parquet 后用 V3 同一脚本验证所有跨缺口窗口仅对 `t-n` 与 `t` 都有有效 `m_now` 且两侧段已知者计算，其余显式输出 NaN/缺失标记，绝不静默填充 |
| **V8** | **efinance `stock_daily` 中 107 个异常代码（延续到 `20261013`）被错配到的具体指数/证券代码** | **已证实**它们不是原退市 A 股真实行情（如 `PT金田A` 退市数十年仍有连续日线至 `20261013`、`close` 呈指数点位量级、与 44/150 退市后幽灵行现象同源） | 具体对应的是哪个交易所指数或哪只其他证券代码（如疑似 `sh.000003` B 股指数、`sh.000015` 红利指数等属推断，未逐一代码与官方指数表对号） | 若日后要做 legacy 清洗审计（非本地图主线必需），可用本地已存在的指数/基金日线库或公开指数历史点位只读比对；**在核实前直接整批拒用这 107 个代码在 `20260611` 后的行** |

---

## 7. 建议后续票（仅文字建议，本票未自行创建任何 issue）

以下供协调 session / 用户拍板拆票，区分**地图内决策票**与**地图外实施/HITL 票**（本票不建 issue、不改地图 body）：

| 编号 | 建议标题（工作标题） | 建议类型 / 归属 | 优先级与前置依赖 | 核心内容与验收证据 |
|---|---|---|---|---|
| **G-A** | **决策：历史 raw 与 `m_t` 输入底座首版契约（2023 起本地段复用 vs 地图外补采范围、10 缺口日处置、VWAP 与含 `DELTA` 因子首版口径）** | 地图内 `wayfinder:grilling`（并入或细化 #400 的输入底座议题；承接本报告） | **最高优先级**，阻塞 #400 价格/VWAP 尺度终裁与后续因子 staging 实施票拆分；输入 #395/#396/#402 结果与本报告 | 在明确本报告数字（本机 `raw` 仅覆盖 3,636 天中的 954 天；2012–2022 退市股本地 0 行；`m_now` 精确段仅 `20221230`–`20261117`）后拍板：① 首版是否接受「全历史只用比值/收益类与纯量额因子，`VWAP` 折算因子在 `2023` 前标近似/暂缓，或限定在本地可支撑窗口研究」；② 若要求 2012 起精确 `VWAP` 与 `m_t`，拍板授权地图外 B2（或 B1 探针后 B1+B2 组合）补采范围（W1/W2/W3）；③ 10 缺口日直接补采还是设断点禁跨窗；④ 2012–2022 幸存者偏差强制披露模板 |
| **G-B** | **资产保全与零上游 Parquet 快照冻结（本机 `qstock.stock_daily_raw`、12-02～04 raw 与固定 qfq 基线导出）** | 地图外实施小票（或按地图外一次性只读导出脚本 + 工件目录执行，非写库 DDL）；建议优先级高 | **高优先级、零上游、零写库**：防 `qstock`（6.15GB 含唯一 2023 起全量 raw）与 `.scratch` 缓存被误清理或误覆盖；建议在 #400 拍板前或与其并行把 `qstock.stock_daily_raw` 冻结成 Parquet | 按 §5.2 用只读事务（活库用 `repeatable\ read` GUC 参数）导出 `qstock.stock_daily_raw`（4,797,979 行）、`qstock_test_qfq.stock_daily_raw`（15,674 行）、固定 qfq 基线（#223 冻结族或 `qstock_test_qfq` 二选一）、指数与 SW 字典快照，产出带逐文件 SHA256 与行数/质量门禁的 Parquet + `manifest.json`（含 `staging_version` 不可变规则）；零上游请求，完成后附回读校验哈希报告 |
| **G-C** | **受控小探针（地图外，需用户授权配额）：验证 baostock 按日接口对历史退市股/`isST` 返回与 fuyao 两个 dump 的完整性/因子精度** | 地图外 `research` / HITL `wayfinder:task`（先用显式授权与极小配额） | **条件触发**：若 G-A 倾向地图外补采，先做这个小探针可把 B1 vs B2 的选择与 H1（fuyao 优先）假设从「待验证」升为实测 | ① baostock：显式租约下只测 1～2 个 2015 年交易日的 `query_daily_history_k_AStock`（共 ≤2～5 个协议动作），核 `fields` 与后来退市股在场情况；② fuyao：用户明确授权后下载 `adjustment-factors`（~300KB）与用 `Range` 续传下载 `daily-k`（验 `PAR1` 尾与大小 183.9MB），只读统计最早日期、退市股数与因子事件覆盖，与本地 raw/qfq 抽样对拍并给自算 `m_t` 误差分布。产出实测报告供 G-A 终裁补采路线 |
| **G-D** | **生产/研究底座外部数据建设（地图外正式回补）：含退市代码清单与历史 `adjustflag='3'` 日线（含 `isST`）+ 窗前 raw Parquet 库** | 地图外 HITL `wayfinder:task` → 实施 `task`（走 ADR 0019 租约、日预算、串行节流与断点 resume；**研究工件落本地 Parquet，不直接改生产 PG 业务表**；若日后决定写 PG 才另走数据库变更脚本/CLI 纪律） | **阻塞于 G-A / #400 拍板补采范围与窗前深度（V4）**，可先以 G-C 探针结果锁定路线 | 若选路线 B2：先取得含 `status="0"` 退市股的历史代码清单（公开名单或上游清单接口）→ 按代码分块串行拉 `adjustflag='3'` 14 字段（含 `isST`）→ 按 `staging_version` 落 Parquet + 内容哈希 manifest（含 `isST` 保留列、主键去重与交易日覆盖检查）；写前记录目标窗口、预计请求数与 45k 预算占比、租约释放与熔断方案，不与 morning/close/daily 并发 |
| **G-E** | **契约同步（并入 #405 / #408 / 主 Spec 蓝本）：窗前双层预热（`n_max` 与 `T=250` 因子收益）与 PIT 辅助 `m_t` 使用边界** | 地图内并入 #405/#408 或 #409 汇总清单 | 依赖 #396/#402 的 `n_max` 与 G-A 结果 | 把 §4.3 双层预热公式 `N_total` 与可选「组合回测起点顺延到预热完成之后」两种合规策略写进 Spec；把 §2.2.7 / §4.2 的 `m_now(t) = close_q/close_raw` 与 PIT 锚定换算公式写成带适用窗口约束的算子输入规范（明确禁止跨 10 缺口日静默前向填充）；把本票对 #397 表格 `lhb_basic.close_price`（实测全 NULL）的纠偏同步给 #400 |
| **G-F** | **运维/仓库卫生建议（普通 issue，地图外）：#152/#156 存量脏数据仍完整留在旧库 `qstock` 的事实记录与防误读警示** | 普通 `docs`/`chore` 或并入 G-B 验收说明（不新建重复 bug 票） | 低优先级（因 prod 已无这批行）；与 #152/#156（现仍 OPEN）关闭评估相关 | #152（669,561 行非正价 `close≤0`）与 #156（5,923 行 efinance 手单位 `market_snapshot`）的原始脏数据经本票定位在旧库 `qstock` 中仍未清理，而 `qstock_prod` 的对应 legacy 表/`market_snapshot` 已非该批数据；评估是否将 #152/#156 标注为「仅残留在已退役旧库 `qstock`，随 G-B 归档后决定是否删旧库」并更新两票说明（本票未编辑其他 issue） |

---

## 8. 范围差异、复核断言与交付清单

### 8.1 实际交付与原范围对照

- **已覆盖 #410 全部 4 大必查项**：
  1. 全部 23 个非模板库逐一以只读连接核查（`pg_class`、`information_schema.columns`、`pg_indexes`、非空行情表精确 `count(*)`、日期 `min/max` 走 `EXPLAIN` 确认的索引扫描或按日期索引切片聚合）；对旧库 `qstock` 完成 schema/索引/代码格式/日期格式/价格量级/volume 手股单位（`amount/volume` 与 `raw` 对拍）/脏数据比例（#152 非正价精确 669,561 行、#156 手单位原表 5,923 行、差额法与退市后幽灵行）全量核查，并与 `qstock_prod.stock_daily_qfq` 在 Python 内存按 `(code, date)` 对拍已知除息日与非除息日、`m_t` 段内恒定性与退市股覆盖（`qstock` raw 151 只退市代码、`stock_daily` efinance 664 个缺失代码及幽灵行）。
  2. 本地磁盘 `.dump`（24 个）全部 `pg_restore --list` + 裸表名 `-f -` 流式 COPY 核对（小表全量、13M 级大表前 300 行后 terminate，未恢复任何 dump 到数据库、未落大文件）；核查冻结导出（#223/#229 族、16,159 个 `response.json.gz`、344 个 `qfq_backup*.json.gz`、CSV/JSON/`.txt` 归档）与 fuyao 本地 Parquet（pyarrow 实测）；用 `#223`/`docs` 等预先哈希核对 13 个 dump（13/13 匹配）。
  3. 给出 (a)(b)(c)(d) 四需求「本机可零上游满足 / 只能部分满足 / 完全没有须地图外补采」矩阵（含来源、覆盖、质量评分与精确缺口），并给出地图外补采路线（baostock B1/B2 与 fuyao F1/混合 H1）的协议动作与请求量估算、45k/50k 日预算占比与耗时假设输入。
  4. 给出各源是否仍被写（PG 连接统计、时间戳、launchd/cron/进程核查）、口径文档化与 legacy 污染风险，并给出完整可执行的「只读导出 + Parquet + manifest 哈希」冻结契约（含防 15s 超时分片方案、防活库 READ COMMITTED 快照漂移的 `repeatable\ read` GUC 参数写法实测验证、schema/单位/只标记不改值/哈希门禁与不可变版本规则）。
- **严格未做的事（非目标与红线）**：未写任何数据库表或索引/视图、未执行 DDL/DML、未运行 `pytest`、未 import 或调用 `ensure_schema` 与仓库写函数；未发任何 baostock（含 login）/fuyao/妙想/akshare 网络请求；未恢复任何 dump 进数据库、未在磁盘解压大 dump；未改主工作区文件、未改 `AlphaPurify`、未编辑 #394 body 或其他 issue、未开 PR、未合并、未新建 issue（仅按本票要求 commit/push 本分支、在 #410 发 resolution comment 并 close #410）。

### 8.2 关键复核断言（在脚本中以 `assert` 逐项通过）

1. 23 个非模板库每次建连 `current_setting('transaction_read_only')='on'` 且 `default_transaction_read_only='on'`、`statement_timeout='15s'` 断言通过；SQL 守门器拦截非白名单开头与全部 DDL/DML/`SET`/`INTO`/行锁关键字。
2. `qstock.stock_daily` 五组 `(adj, source)` 精确行数之和：`17,518,360 + 498,025 + 15 + 31,373 + 5 = 18,047,778` == 全表精确 `count(*)`。
3. `qstock.stock_daily` `efinance qfq` 非正价三段行数之和：`587,200 + 13,777 + 68,584 = 669,561` == #152 记载的 669,561。
4. `qstock.stock_daily_raw` 5,375 股前缀计数：`1,756 + 1,560 + 1,437 + 622 = 5,375`；内部交易日期望数合计 = 实际行数 = **4,797,979**（内部缺日 0）；`tradestatus` 交叉 `4,786,707 + 11,272 = 4,797,979`。
5. `2012-01-04`–`2026-12-23` 交易日历账：`954`（有全市场 raw）+ `2,672`（2012–2022 缺）+ `10`（2026-11-18～12-01 缺口）= **`3,636`**（与 prod `index_daily` `000001` 同窗口交易日数 3,636 相等）。后段窗口 `938 + 10 + 3 + 13 = 964` 同样闭合。
6. 24 个 `.dump`：`pg_restore --list` `rc=0` 计数 == 24；TOC 含 `stock_daily` 的 9 个 dump 流式 `stock_daily` 行数全 == 0；84 个流式任务 `completed=True` 且 `error is None` 比例 == 100%；13 个有预先记录哈希的 dump SHA256 匹配数 == **13**。
7. 16,159 个 `response.json.gz`：`response_sha256` 重算相等计数 == **16,159**、`validation.json` 哈希不一致计数 == **0**；去重后 `adjustflag=3` 唯一键数 == **6,759**、股票数 == **58**、跨文件冲突数 == **0**；与 prod `adjustflag=3` 重叠相等行数 == **6,759**。
8. `m_t` 重叠键数按 5 个年度区间加总：`4,728 + 1,172,523 + 1,203,763 + 1,228,726 + 1,077,915` = **4,687,655**，且等于各区间 prod 干净 qfq 键数之和（即干净 qfq 键差集为 0）。
9. Parquet 本地 fuyao 文件：2 份 `daily-k-10d` `pyarrow` 读取行数均 == **55,783** 且文件尾为 `PAR1`；62MB `daily-k` 残片尾非 `PAR1` 且 `pyarrow` 抛 `ArrowInvalid`（断言捕获确认异常类型）。

### 8.3 交付工件与本地来源清单

- **主报告**：`docs/research/2026-12-24-local-raw-backup-inventory.md`（本文件）
- **机器可读精简汇总**：`files/research-410/inventory-metrics.json`（`git add -f` 强制纳入版本控制；完整 JSON 自身 SHA-256 在提交说明与 issue resolution comment 中给出）
- **只读引用的本地静态来源（未修改原文件）**：
  - 主工作区 `/Users/noasasme/Documents/workspace/project_q_stock/q_stock_skills/` 下：`files/**/*.dump`（24 个）与各自 `manifest`/`sha256` 旁证、`files/direct-delivery-223_20120101_20261204/families/qfq/` 与 `direct-delivery-229...`、`files/qfq-mixed-import-20120101_20261201/`、`files/adj-backfill-164-production_20230101_20261104/`、`files/prod-backfill-20261224/result-summary.md`、`.venv/bin/files/qfq-backfill-full-20120101_‘20261201‘/`、`.scratch/qfq_sample_208/`、`.scratch/qfq-backcast/`、`.scratch/adjust_160/`、`.scratch/baostock_adj_143/`、`.scratch/tencent_*`、`docs/research/2026-12-18-fuyao-hithink-finance-api.md`、`docs/research/2026-12-20-fuyao-dump-observation-301.md`。
  - `/Users/noasasme/qstock-probes/fuyao-dump-301/`（`market-dump-daily-k-10d-20261220.parquet` 及只读 `pyarrow` venv 解释器）。
  - 老系统 SQLite：`q_stock_analysis/data/stock_analysis.db` 与 `daily_stock_analysis/data/stock_analysis.db`（仅复制到 scratch `tmp-410/sqlite_copy/` 后读副本，原文件与 WAL 未动）。
  - 会话 scratch 中的只读缓存（路径易随会话清理，其关键数字已完整写入本报告与 JSON，结论不依赖其长期存续）：#301 断流残片、12-18 `daily_k_10d.parquet`、fuyao 官方文档缓存 `market-dumps.md` / `corporate-actions-adjustment-factors.md`。
- **临时脚本与中间 JSON**：均在会话 scratch `tmp-410/`（`pg_ro.py` 只读守卫与各步核查脚本、流式日志）；未写入仓库目录。

---

*报告完。所有未标「已实测/已证实」的推断与外部补采估算均已显式标注「推断」「估算」或「待验证」。*
