# 数据库备份恢复与恢复保真检查手册（#221）

适用场景：把 PostgreSQL 数据库备份恢复到另一个空库，核验现役表定义和固定种子抽样行内容，并通过真实 stdio MCP 执行保留查询接口的典型调用。`restore-backup` 只读源库；`restore-verify` 写入恢复目标，全程上游请求数为 0。

恢复成功后的 qfq 水位基线和有界追赶使用 `qfq-restore-baseline` / `qfq-catchup`，见 [恢复基线后的 qfq 有界追赶手册](qfq-catchup-cli.md)。

## 1. 前置与安全边界

- 确认源库、恢复目标、报告目录、磁盘容量和当前 qfq/raw/event 水位。报告目录必须不存在，避免覆盖另一轮证据。
- 恢复目标必须是已创建、没有 public 表的空库，且不能与源库相同。示例使用 `qstock_test*` 隔离库；非测试库恢复还须显式设置 `QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true`，实际生产操作另行确认。
- `pg_dump`、`pg_restore` 与目标 PostgreSQL 大版本一致。工具从 `PATH` 或 Postgres.app 的 PostgreSQL 18 路径定位。
- 备份连接使用 `REPEATABLE READ` 只读事务和 `pg_export_snapshot()`；`pg_dump --snapshot` 与表定义、抽样查询读取同一数据库版本。备份期间仍应避免源库写入，以便把报告水位与业务停服窗口对应。
- CLI 的 DSN 只从 `PG_DSN` 读取；报告记录库名、库身份哈希和备份哈希，不记录 DSN 或用户名。
- `restore-verify` 不自动派生 DSN：操作者须分别显式提供 `PG_DSN` 给 CLI（连接恢复目标库）与 `MCP_PG_DSN` 给其拉起的子 stdio MCP（子进程继承环境变量）。MCP 固定 21 工具，其中 18 个 DB 工具只读 `MCP_PG_DSN`（缺失返回统一配置错误，不回退到 `PG_DSN`），`mx_search` 在 MX 上游前预检；stdio 启动不依赖 PG。本验收不创建或授权生产角色，生产角色授权未执行；受限角色 SQL、回滚与验证见 [MCP 受限角色授权](mcp-pg-role.md)。
- `pg_restore` 使用 `--single-transaction --exit-on-error --no-owner --no-privileges`。失败时目标恢复整体回滚；重试须换一个新的空库。

## 2. 备份源库

```bash
export PG_DSN=postgresql://localhost/qstock_prod

.venv/bin/qstock-scheduler restore-backup \
  --report-dir files/restore-acceptance-221-qstock-prod \
  --seed 221 \
  --sample-size 20
```

`--sample-size` 允许 10–20，缺省 20。命令生成：

- `backup.dump`：PostgreSQL custom-format 完整数据库备份，包括源库内历史对象。
- `backup.log`：`pg_dump` 输出与退出码。
- `backup-manifest.json`：源库名和身份哈希、备份字节数与 SHA256、抽样种子、40 张现役表的列/类型/默认值/约束/索引、行数、抽样键和整行 SHA256。

抽样按业务键排序，以 `SHA256(seed + 表名 + 行数)` 初始化固定随机序列，在全表排序位置中不重复抽取最多 `--sample-size` 行，避免大表样本集中在一个连续业务键区块；表内不足该数量时全取。清单保存全部抽样位置。`collection_log` 和没有业务唯一键的 `lhb_stock_detail` 使用备份保留的主键 `id`，其余表使用数据库字典中的业务键。恢复后按清单中的相同键逐行重新取值，不重新随机抽样。

## 3. 创建空隔离库并恢复

以下示例创建 `qstock_test_restore_221`；若同名库已存在，先核对并另行处置，不复用非空库。

```bash
psql postgresql://localhost/postgres -v ON_ERROR_STOP=1 \
  -c 'CREATE DATABASE qstock_test_restore_221'

PG_DSN=postgresql://localhost/qstock_test_restore_221 \
MCP_PG_DSN=postgresql://localhost/qstock_test_restore_221 \
  .venv/bin/qstock-scheduler restore-verify \
  --report-dir files/restore-acceptance-221-qstock-prod \
  --mcp-server .venv/bin/qstock-mcp
```

`PG_DSN` 供 CLI 连接恢复目标库，`MCP_PG_DSN` 供其拉起的 stdio MCP 查询同一目标库；两者需分别显式给出，不会自动从一方派生。示例使用同一隔离库的本机连接；生产切换时 MCP 侧应显式配置受限账号 `MCP_PG_DSN`，且生产角色授权未执行前不得把本验收当作生产授权完成。

`restore-verify` 依次执行：

1. 复核备份文件 SHA256，并用 `pg_restore --list` 验证备份可读。
2. 拒绝源库与目标相同、非空目标或未授权的非测试库目标。
3. 在单事务中恢复完整备份。
4. 比较 40 张现役表的列、类型、约束和索引定义（含多频率三表 `stock_minute60_raw`/`stock_minute60_qfq`/`stock_weekly_qfq`、指数 60m `index_minute60`、海外收盘 `overseas_daily` 与妙想两表 `consensus_forecast`/`stock_fund_flow`；它们随全库 `pg_dump` 导出并在恢复后校验，空表记录 0 行、空抽样）。
5. 比较各表行数，并按备份清单的抽样键复核整行哈希；空表显式记录为 0 行、空抽样。
6. 启动一个真实 stdio MCP 会话，依次调用 `query_daily_qfq`、`query_index_daily`、`query_sw_board_daily`、`query_snapshot`、`query_board_data`、`query_collection_log`、`query_news`、`query_conclusions`（保留的数据库查询接口；四写工具已退出，此处不调用任何写工具或 DDL）。`query_board_data` 按 `market_indices → market_boards → zt_pool → strong_stocks → lhb_basic` 选择首个有数据的表，全空时使用 `market_indices`。契约允许的空结果属于正常响应。

新增或更新工件：

- `restore.log`：`pg_restore` 输出与退出码。
- `restore-report.json`：备份清单哈希、源/目标库身份、三级检查结论及全部差异；只有表定义、抽样和 MCP 查询全部通过时才为 `status=ok`。
- `mcp-queries.json`：8 个查询的参数、完整响应和失败清单。

任一检查失败时命令退出 1。根据报告定位差异，不把备份或恢复命令退出 0 当作恢复保真通过。

## 4. 接入恢复后有界追赶

恢复报告为 `status=ok` 后，在恢复库生成轻量基线：

```bash
PG_DSN=postgresql://localhost/qstock_test_restore_221 \
  .venv/bin/qstock-scheduler qfq-restore-baseline \
  --output files/restore-acceptance-221-qstock-prod/restore-baseline.json \
  --restore-report files/restore-acceptance-221-qstock-prod/restore-report.json
```

基线生成只读数据库并绑定恢复报告 SHA256。需要追赶时按 [qfq-catchup 手册](qfq-catchup-cli.md) 显式指定 `--end`、新运行目录和写前备份；本命令自身不请求上游、不追赶数据。

## 5. 回滚与重新验收

隔离验收库的回滚是删除整个隔离库，源库不受影响：

```bash
psql postgresql://localhost/postgres -v ON_ERROR_STOP=1 \
  -c 'DROP DATABASE IF EXISTS qstock_test_restore_221 WITH (FORCE)'
```

重新验收时使用新的报告目录并重新创建空目标。生产恢复的回滚必须使用生产执行前独立确认的备份与停服方案，不能沿用上述隔离库删除命令。

## 6. 自动化验证

```bash
.venv/bin/pytest -q tests/integration/test_restore_acceptance.py
.venv/bin/mypy src/qstock_cli/restore_acceptance.py src/qstock_cli/scheduler.py
```

测试使用真实 `qstock_test`、真实 `pg_dump/pg_restore` 和真实 stdio MCP，覆盖备份清单、非空目标拒绝、表结构与抽样哈希、8 个查询及 `#250` 恢复报告接力。测试创建并删除独立 `qstock_test_restore_acceptance` 数据库。
