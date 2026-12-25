# MCP 受限角色授权操作手册（#237/#239）

本手册对应两个可重复执行的 SQL 工件：

- `scripts/mcp_pg_role.sql`：创建或规范化固定角色 `qstock_mcp`，收回该角色在目标库非系统 schema 的显式权限（含列级），再按显式白名单授权；不修改任何 PUBLIC 共享 ACL 或默认权限，最终有效权限自检发现 PUBLIC/默认权限暴露时整个事务回滚。
- `scripts/mcp_pg_role_rollback.sql`：撤销 `qstock_mcp` 在目标库的显式权限并设为 `NOLOGIN`；不执行 `DROP OWNED` / `DROP ROLE`，不修改任何 PUBLIC 共享 ACL。

SQL 工件不包含明文密码；角色密码由操作者独立设置。工件不初始化 schema，也不修改任何业务数据。

## 1. 适用场景

- 在目标数据库完成 active schema 后，为 MCP 配置/切换受限账号 `MCP_PG_DSN` 前，准备独立的 PostgreSQL 受限角色。可执行 `qstock-scheduler init`，或先对空库执行 `scripts/qstock_schema.sql`、再执行 CLI 轻量数据初始化。
- 需要恢复、纠正或收敛 `qstock_mcp` 权限时重跑授权 SQL；重跑会收回额外表/序列/列级授权，并把角色属性规范回固定受限契约。
- 需要停用或临时收回 MCP 数据库权限时执行回滚 SQL，之后可再次执行授权 SQL 恢复。

固定角色属性：`LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT`。角色名为 cluster 级对象，同一 PostgreSQL 实例共享；但本工件的权限变更只作用于当前目标数据库，`ALTER ROLE` 只规范化固定角色属性。

硬边界：

- 实现 agent 只在一次性隔离库 `qstock_test_mcp_role_*` 验证，不操作 `qstock_prod` 或 `qstock_test_qfq`。
- 生产授权执行、角色密码设置和生产 `MCP_PG_DSN` 切换由操作者独立完成；本手册与隔离库测试结果不表示生产已授权或已切换。
- 测试与演练不得针对 `qstock_prod`、`qstock_test` 或 `qstock_test_qfq` 执行授权/回滚。
- SQL 使用 `qstock.expected_database` 目标库 guard，并在独立连接执行（脚本自带 `BEGIN`/`COMMIT`，不要复用应用连接或包进其他事务）；`PGOPTIONS` 仅通过单次命令前缀传入。
- 预检覆盖对象存在、角色成员关系、对象所有权（含函数/类型/其他库对象）和默认权限；授权 SQL 的最终有效权限自检覆盖 PUBLIC ACL 造成的额外权限暴露；任一不符都会在事务内报错回滚，不产生部分授权。
- apply/rollback 均不修改任何 PUBLIC 共享 ACL 或默认权限。PUBLIC 暴露或默认权限问题由管理员单独处理后再重跑，避免影响其他角色及产生不可回滚副作用。
- 固定角色 `qstock_mcp` 是 cluster 级对象；回滚脚本设置 `NOLOGIN` 会影响所有使用该角色的数据库，执行前须确认没有其他库仍依赖该角色登录。

## 2. 预检

准备管理员连接串与目标库名（示例库名仅为占位，执行时替换为实际目标库）。`psql` 如不在 `PATH`，使用本机 PostgreSQL 安装目录中的版本（例如 Postgres.app 的 `/Applications/Postgres.app/Contents/Versions/18/bin/psql`）。

```bash
export ADMIN_DSN='postgresql://管理员@host:5432/目标库'
export EXPECTED_DB='目标库名'
```

以下预检全部只读：

```bash
psql "$ADMIN_DSN" --set=ON_ERROR_STOP=1 -c \
  "SELECT current_database(), current_user, current_setting('is_superuser');"

psql "$ADMIN_DSN" --set=ON_ERROR_STOP=1 -c "
SELECT count(*) AS active_tables
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r','p')
  AND c.relname IN (
    'stock_daily_qfq','stock_weekly_qfq','overseas_daily','qfq_backfill_commit',
    'index_daily','market_snapshot','market_indices','market_boards',
    'sw_board_valuation','zt_pool','hot_pool','ipo_calendar','strong_stocks',
    'lhb_basic','lhb_stock_detail','lhb_stock_statistic','lhb_yyb_capital',
    'lhb_yyb_most','sw_industry_class','sw_industry_meta','collection_log',
    'news_items','conclusions','abnormal_monitor','stock_daily_raw',
    'stock_qfq_event','stock_list','stock_notice','stock_notice_cursor',
    'stock_notice_pool','auction_snapshot','auction_opportunity',
    'income_statement','balance_sheet','cash_flow_statement',
    'consensus_forecast','stock_fund_flow'
  );"

psql "$ADMIN_DSN" --set=ON_ERROR_STOP=1 -c "
SELECT rolname, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
       rolreplication, rolbypassrls, rolinherit
FROM pg_roles WHERE rolname = 'qstock_mcp';"

psql "$ADMIN_DSN" --set=ON_ERROR_STOP=1 -c "
SELECT r.rolname AS membership
FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid
WHERE m.member = (SELECT oid FROM pg_roles WHERE rolname = 'qstock_mcp');"

# 所有权预检：pg_shdepend deptype='o' 覆盖表/序列/函数/类型/schema/数据库及其他库对象
psql "$ADMIN_DSN" --set=ON_ERROR_STOP=1 -c "
SELECT format('%s:%s:%s:%s', d.dbid, d.classid::regclass, d.objid, d.objsubid)
       AS owned_object
FROM pg_shdepend d
WHERE d.refclassid = 'pg_authid'::regclass
  AND d.refobjid = (SELECT oid FROM pg_roles WHERE rolname = 'qstock_mcp')
  AND d.deptype = 'o';"

# 默认权限预检：向 PUBLIC 或 qstock_mcp 授予表/序列权限时脚本会拒绝
psql "$ADMIN_DSN" --set=ON_ERROR_STOP=1 -c "
SELECT d.defaclrole::regrole AS owner,
       d.defaclnamespace::regnamespace AS schema,
       d.defaclobjtype AS objtype,
       CASE WHEN e.grantee = 0 THEN 'PUBLIC' ELSE e.grantee::regrole::text END AS grantee,
       e.privilege_type
FROM pg_default_acl d CROSS JOIN LATERAL aclexplode(d.defaclacl) e
WHERE d.defaclobjtype IN ('r', 'S')
  AND (e.grantee = 0
       OR e.grantee = (SELECT oid FROM pg_roles WHERE rolname = 'qstock_mcp'));"
```

核对要点：

- `current_database()` 与 `EXPECTED_DB` 一致，且当前连接具备创建/规范化角色和管理目标库授权的权限（建议使用超级用户管理员连接）。
- active schema 的 39 张现役表（含多频率三表 `stock_minute60_raw`/`stock_minute60_qfq`/`stock_weekly_qfq`、海外锚点 `overseas_daily` 与妙想窄池两表 `consensus_forecast`/`stock_fund_flow`）与 `news_items_id_seq`、`conclusions_id_seq` 序列齐备；缺少对象时先由 CLI 完成 schema 初始化/迁移，或对空库执行 `scripts/qstock_schema.sql` 后执行 CLI 轻量数据初始化。注意只读白名单为 **32 张表**（#434 起加入 `stock_weekly_qfq` 供 `query_weekly_qfq` 只读消费；#440 起加入 `overseas_daily` 供 `query_overseas_daily` 只读消费；#443/T9 起加入 `consensus_forecast`/`stock_fund_flow` 供 `query_consensus_forecast`/`query_stock_fund_flow` 只读消费；分钟 60 两张表 `stock_minute60_raw`/`stock_minute60_qfq` 仍不在白名单内，#352 决定本期不开放该读面，`qstock_mcp` 对它们无任何权限）。
- `qstock_mcp` 若已存在，不能拥有任何对象（包括函数、类型、表/序列/schema/数据库及其他库对象，由 `pg_shdepend` `deptype='o'` 覆盖），也不能属于任何角色成员关系；管理员须先手动转交所有权或 `REVOKE` 成员关系。脚本自身也会再次做对象存在、所有权和成员关系预检并拒绝执行。
- 默认权限查询非空表示默认权限会向 PUBLIC 或 `qstock_mcp` 授予表/序列权限；脚本会明确报错拒绝，不会静默执行 `ALTER DEFAULT PRIVILEGES`。管理员须先单独撤销对应默认权限后再重跑。
- 脚本不修改 PUBLIC 共享 ACL。若 PUBLIC 已使 `qstock_mcp` 获得白名单外表/序列/列权限、额外表权限、schema `CREATE`、数据库 `CREATE` 或非 `public` schema 访问，最终有效权限自检会明确报错并整事务回滚；管理员须按第 3 节单独排查并撤销 PUBLIC 授权。
- 目标库名 guard 通过会话参数 `PGOPTIONS="-c qstock.expected_database=$EXPECTED_DB"` 或 `set_config` 注入；未设置或与当前库不符即拒绝执行。每个 SQL 工件使用独立连接执行。

## 3. 执行授权 SQL

确认预检通过后，由管理员在独立的 psql 连接中执行（脚本自带 `BEGIN`/`COMMIT`；`PGOPTIONS` 只作用于该条命令，不要 export 到后续会话）：

```bash
PGOPTIONS="-c qstock.expected_database=$EXPECTED_DB" \
  psql "$ADMIN_DSN" --set=ON_ERROR_STOP=1 -f scripts/mcp_pg_role.sql
```

SQL 可重复执行：第二次执行会再次撤销 `qstock_mcp` 在所有非系统 schema 的显式表/序列/列级权限、数据库与 schema 显式权限，规范化固定角色属性，然后仅授予白名单权限。工件不修改任何 PUBLIC 共享 ACL，也不执行 `ALTER DEFAULT PRIVILEGES`；未来新建且未列入白名单的对象不会自动获得授权；schema 迁移或新增白名单表后应重新预检并按需要审阅后重跑。

最终有效权限自检失败时，管理员的处理指引：

- 若错误提示 PUBLIC 使 `qstock_mcp` 获得白名单外的表/序列/列权限、额外表权限、schema `CREATE`、数据库 `CREATE` 或非 `public` schema 访问：使用管理员连接检查并单独撤销对应 `REVOKE ... FROM PUBLIC` / `REVOKE CREATE ON SCHEMA ... FROM PUBLIC` / `REVOKE CREATE ON DATABASE ... FROM PUBLIC`，确认不影响其他合法角色后再重跑授权 SQL。
- 若错误提示默认权限向 PUBLIC 或 `qstock_mcp` 授予表/序列权限：使用管理员连接单独执行对应的 `ALTER DEFAULT PRIVILEGES ... REVOKE ... FROM PUBLIC`（或 `FROM qstock_mcp`），再重跑授权 SQL。
- 若错误提示目标角色拥有对象或存在角色成员关系：先由管理员转移对象所有权（覆盖函数/类型/其他库对象）或 `REVOKE` 成员关系后再重跑。失败事务不会留下部分角色创建或授权变更。

## 4. 设置密码

授权 SQL 不包含明文密码，也不修改已有密码。操作者通过 psql 交互式元命令设置加密后的口令，避免把密码写入脚本、仓库或 shell 历史：

```bash
psql "$ADMIN_DSN"
\password qstock_mcp
```

按提示输入两次密码后退出 psql。后续连接建议通过 `~/.pgpass`、PG service 或外部密钥管理提供密码；不要在命令行、文档或提交中保存明文密码。回滚与重新授权 SQL 不重置该密码。

## 5. `MCP_PG_DSN` 配置契约（现役，#239）

**当前状态**：MCP 固定 19 工具（#238 起 `import_board_classification`、`import_sw_industry_meta`、`fetch_market_snapshot`、`fetch_board_snapshot` 四个写工具已退出，写操作归 CLI；#294 票 A 新增本表只读 `query_amount_rank`；#434 新增只读 `query_financials` 与 `query_weekly_qfq`；#440 新增只读 `query_overseas_daily` 海外收盘锚点查询；#443/T9 新增只读 `query_consensus_forecast`、`query_stock_fund_flow` 妙想窄池查询，只读 `consensus_forecast`/`stock_fund_flow`、不触发 MX/上游、无写入口）。#239 已接入运行时双 DSN：MCP 的 16 个 DB 工具（`query_daily_qfq`、`query_amount_rank`、`query_financials`、`query_weekly_qfq`、`query_overseas_daily`、`query_consensus_forecast`、`query_stock_fund_flow`、`query_sw_board_daily`、`query_index_daily`、`query_snapshot`、`query_board_data`、`query_collection_log`、`mx_search`、`query_news`、`save_conclusion`、`query_conclusions`）只在 `MCP_PG_DSN` 作用域内解析连接串，缺失时返回统一配置错误（`status:"error"` + tool/params/error），不回退到 `PG_DSN`；`mx_search` 在调用 MX 上游前先完成该预检。stdio server 启动本身不依赖 PostgreSQL 可达。生产角色授权与生产 `MCP_PG_DSN` 切换由操作者独立执行，未执行前不表示生产已使用受限账号。

**现役契约（#239）**：

- CLI 数据命令与核心默认使用写账号 `PG_DSN`；CLI 的 39 个命令不变（新增 `zt-pool-repair`、`global-close`、`mx-consensus`/`mx-flow` 不改变受限角色权限面）。
- MCP 使用显式受限账号 `MCP_PG_DSN`，不回退到 `PG_DSN`。缺失时 16 个 DB 工具返回明确配置错误；连接失败沿用统一错误契约；stdio server 启动本身不依赖数据库可达。
- DSN 形态为 `postgresql://qstock_mcp@host:5432/目标库`，密码经 `.pgpass`/service/密钥管理提供，不写入仓库或命令行；示例中不得出现明文密码。
- 运行时接入由 `tests/mcp/test_mcp_dsn.py` 与 `tests/integration/test_mcp_stdio_dsn.py` 覆盖，授权/回滚矩阵由 `tests/integration/test_mcp_pg_role.py` 在隔离库覆盖；隔离测试均不能替代生产授权与生产只读验证。

## 6. 允许 / 拒绝矩阵

| 对象 | 允许 | 拒绝 |
| --- | --- | --- |
| `public` schema | `USAGE` | `CREATE`（脚本拒绝有效 `CREATE`，不修改 PUBLIC ACL）及任何持久 schema DDL |
| 数据库 | `CONNECT`（显式授予） | `CREATE`（通过 PUBLIC 获得同样拒绝）；不修改 PUBLIC 的共享 `TEMP`/`CONNECT` ACL |
| 32 张只读表：`auction_snapshot`、`auction_opportunity`、`stock_daily_qfq`、`stock_weekly_qfq`、`overseas_daily`、`consensus_forecast`、`stock_fund_flow`、`qfq_backfill_commit`、`index_daily`、`market_snapshot`、`market_indices`、`market_boards`、`sw_board_valuation`、`zt_pool`、`hot_pool`、`ipo_calendar`、`income_statement`、`balance_sheet`、`cash_flow_statement`、`strong_stocks`、`lhb_basic`、`lhb_stock_detail`、`lhb_stock_statistic`、`lhb_yyb_capital`、`lhb_yyb_most`、`sw_industry_class`、`sw_industry_meta`、`collection_log`、`abnormal_monitor`、`stock_notice`、`stock_notice_cursor`、`stock_notice_pool` | `SELECT` | `INSERT`、`UPDATE`、`DELETE`、`TRUNCATE`、`REFERENCES`、`TRIGGER`、`MAINTAIN`（PostgreSQL 17+）及所有 DDL |
| `news_items`、`conclusions` | `SELECT`、`INSERT`、`UPDATE`（含业务键 upsert） | `DELETE`、`TRUNCATE`、`REFERENCES`、`TRIGGER`、`MAINTAIN`（PostgreSQL 17+）及所有 DDL |
| `news_items_id_seq`、`conclusions_id_seq` | 仅 `USAGE`（`nextval`/`currval` 所需） | `SELECT`、`UPDATE`（`setval`）、其他序列权限 |
| 未白名单表：`stock_minute60_raw`、`stock_minute60_qfq`、`stock_daily_raw`、`stock_qfq_event`、`stock_list` 及所有其他未白名单/未来表（#440 起 `overseas_daily` 已移入只读白名单；#443/T9 起 `consensus_forecast`/`stock_fund_flow` 已移入只读白名单，均仅 SELECT） | 无 | 全部权限（含 PostgreSQL 17+ `MAINTAIN`） |
| 其余未白名单序列 | 无 | `USAGE`、`SELECT`、`UPDATE` |
| 角色属性/所有权/成员关系 | 固定受限 `LOGIN ... NOINHERIT` | `SUPERUSER`、`CREATEDB`、`CREATEROLE`、`REPLICATION`、`BYPASSRLS`、`INHERIT`、对象所有权、任何角色成员关系 |

**PUBLIC 共享 ACL 与默认权限边界**：apply 与 rollback 都不修改任何 PUBLIC 共享 ACL，也不修改默认权限。若 PUBLIC 授权使 `qstock_mcp` 获得白名单外表/序列/列权限、额外表权限（包括 PostgreSQL 17+ 的 `MAINTAIN`）、schema `CREATE`、数据库 `CREATE` 或非 `public` schema 访问，或默认权限向 PUBLIC/`qstock_mcp` 授予表/序列权限，apply 会明确报错并整事务回滚；管理员须按第 3 节单独撤销后再重跑。默认权限若将来创建新表，也不会由本工件自动放权。`MAINTAIN` 仅当 `server_version_num >= 170000` 时纳入有效权限自检；PostgreSQL <17 不调用该权限类型。

**会话临时对象边界**：本工件不为消除 PUBLIC 的 `TEMP` 权限而修改数据库级共享 ACL（不执行 `REVOKE TEMP ... FROM PUBLIC`）。角色在具备默认 PUBLIC `TEMP` 的环境中仍可在会话临时 schema 创建临时表；这些对象只存在于当前会话、会话结束自动消失，不写入 `public` schema，也不能绕过对持久白名单表的权限。目标库的持久 schema DDL、表/序列授权和角色成员关系均按上表拒绝。

## 7. 隔离库验证

自动化测试使用真实 PostgreSQL 权限行为作为接缝，入口：

```bash
.venv/bin/pytest -q \
  tests/integration/test_mcp_pg_role.py tests/mcp/test_mcp_dsn.py tests/integration/test_mcp_stdio_dsn.py -rs
```

- 继续使用项目既有环境变量约定：`QSTOCK_TEST_MAINT_DSN`（维护库）与 `QSTOCK_TEST_PG_DSN`（连接模板）；测试按维护库约定创建并销毁随机 `qstock_test_mcp_role_*` 隔离库。
- 测试先执行 active schema 初始化，再执行授权 SQL 两次验证收敛；以 `qstock_mcp` 真实连接验证允许的只读查询、`news_items`/`conclusions` 的 INSERT/UPDATE/upsert 与拒绝 DELETE/TRUNCATE/DDL/deny 表/其他写；验证额外授权重跑收回（含非 `public` schema 的表/序列/列级授权）、回滚幂等与 NOLOGIN、回滚后重新授权，以及目标库 guard 和对象/所有权/成员关系预检。
- `test_mcp_stdio_restricted_role_cli_to_db_full_tool_surface` 先经 CLI `sw-meta` 以 `PG_DSN` 写入，再以受限 `MCP_PG_DSN` 启动真实 stdio MCP，调用全部 19 工具并读回 CLI 台账（含 `query_overseas_daily`、`query_consensus_forecast`、`query_stock_fund_flow` 空表只读落回 count 0）；数据库空结果按正常契约验收，MX 与基本面只验证预期配置/租约门禁，不访问真实上游。完整证据见 `docs/research/2026-12-16-mcp-restricted-account-239.md`。
- 测试覆盖 PUBLIC 共享 ACL 暴露（表/序列/列/额外权限/schema `CREATE`/数据库 `CREATE`/非 `public` schema 访问）的原子拒绝、apply/rollback 不修改 PUBLIC ACL、默认权限向 PUBLIC/`qstock_mcp` 授权时拒绝且不产生部分角色创建或授权变更、`pg_shdepend` 发现函数归 `qstock_mcp` 所有时拒绝。
- 固定 cluster 角色 `qstock_mcp` 若在测试执行前已存在，测试直接 skip 并说明原因，避免修改既有角色；仅当原本不存在时由测试创建并在 finally 清理。
- 测试不连接、不写入 `qstock_prod` 或 `qstock_test_qfq`。PostgreSQL 不可达或当前 PG 角色权限不足（非超级用户/无法建库或建角色）时按项目规则清晰 skip，不伪造通过。
- 以上隔离库结果不表示生产角色已授权、密码已设置或生产 MCP 已切换；生产完成需按第 8、10 节由操作者独立验证并留证。

## 8. 生产只读核验

操作者在目标生产库执行授权后，用管理员连接只读检查角色属性与 ACL，再以受限角色连接做只读查询；不要在生产和共享基准库上故意执行写探测。

```bash
# 管理员侧只读核验角色属性、成员关系与所有权
psql "$ADMIN_DSN" --set=ON_ERROR_STOP=1 -c "
SELECT rolname, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
       rolreplication, rolbypassrls, rolinherit
FROM pg_roles WHERE rolname = 'qstock_mcp';
SELECT count(*) AS memberships FROM pg_auth_members
WHERE member = (SELECT oid FROM pg_roles WHERE rolname = 'qstock_mcp');
SELECT count(*) AS owned_objects FROM pg_shdepend d
WHERE d.refclassid = 'pg_authid'::regclass
  AND d.refobjid = (SELECT oid FROM pg_roles WHERE rolname = 'qstock_mcp')
  AND d.deptype = 'o';
SELECT count(*) AS default_acl_exposure
FROM pg_default_acl d CROSS JOIN LATERAL aclexplode(d.defaclacl) e
WHERE d.defaclobjtype IN ('r', 'S')
  AND (e.grantee = 0
       OR e.grantee = (SELECT oid FROM pg_roles WHERE rolname = 'qstock_mcp'));"

# 管理员侧只读核验代表性白名单/拒绝项
psql "$ADMIN_DSN" --set=ON_ERROR_STOP=1 -c "
SELECT
  has_table_privilege('qstock_mcp', 'public.stock_daily_qfq', 'SELECT') AS ro_select,
  has_table_privilege('qstock_mcp', 'public.stock_daily_qfq', 'INSERT') AS ro_insert_denied,
  has_table_privilege('qstock_mcp', 'public.news_items', 'UPDATE') AS rw_update,
  has_table_privilege('qstock_mcp', 'public.news_items', 'DELETE') AS rw_delete_denied,
  has_table_privilege('qstock_mcp', 'public.stock_daily_raw', 'SELECT') AS denied_raw,
  has_table_privilege('qstock_mcp', 'public.stock_list', 'SELECT') AS denied_list,
  has_schema_privilege('qstock_mcp', 'public', 'CREATE') AS schema_ddl_denied,
  has_database_privilege('qstock_mcp', current_database(), 'CREATE') AS db_create_denied;"
```

期望结果：属性中仅 `rolcanlogin=true`，其余特权/继承均为 false；`memberships=0`、`owned_objects=0`、`default_acl_exposure=0`；`ro_select=true`、`rw_update=true`，所有 `*_denied` / `deny` 列均为 false。若 `server_version_num >= 170000`，另可只读核验 `has_table_privilege('qstock_mcp', 'public.stock_daily_raw', 'MAINTAIN')` 为 false；PostgreSQL <17 无此权限类型，不执行该查询。

生产授权与密码设置完成后，以 MCP 目标账号做只读连接核验（密码由 `~/.pgpass` 等提供）：

```bash
export ROLE_DSN='postgresql://qstock_mcp@host:5432/目标库'
psql "$ROLE_DSN" --set=ON_ERROR_STOP=1 -c \
  "BEGIN READ ONLY; SELECT current_user, current_database(); SELECT count(*) FROM public.stock_daily_qfq; COMMIT;"
```

若需全矩阵核验，可在隔离库执行测试，或按隔离库同样 SQL 在生产仅做只读 `has_table_privilege`/`has_sequence_privilege` 查询；不要在 `qstock_prod` 或 `qstock_test_qfq` 上执行写入/删除探测。

## 9. 回滚与恢复后重授权

### 回滚

回滚 SQL 同样需要目标库 guard，在独立 psql 连接中执行且可重复执行（`PGOPTIONS` 仅用于该条命令，无需 export/unset）：

```bash
PGOPTIONS="-c qstock.expected_database=$EXPECTED_DB" \
  psql "$ADMIN_DSN" --set=ON_ERROR_STOP=1 -f scripts/mcp_pg_role_rollback.sql
```

回滚效果与影响：

- 撤销 `qstock_mcp` 在目标库的数据库级显式权限、所有非系统 schema 权限、全库表/序列与列级显式授权。
- 将 `qstock_mcp` 设为 `NOLOGIN`，角色继续存在；不执行 `DROP OWNED`、不执行 `DROP ROLE`，不修改密码，不改动 PUBLIC 共享 ACL、默认权限或其他数据库的权限。
- 角色 `qstock_mcp` 是 cluster 级对象，`NOLOGIN` 立即影响所有数据库中该角色的登录；若其他数据库仍在使用该角色，须先协调或改为只处理目标库权限。
- 角色不存在时幂等跳过并成功退出；重复回滚不报错。验证点：角色存在且 `rolcanlogin=false`，无法以 `qstock_mcp` 登录；ACL 查询显示表/序列/schema 创建/数据库创建权限均为 false。

### 恢复后重授权

- 数据库备份/恢复只覆盖数据库对象与 ACL；角色与密码属于 PostgreSQL cluster 级对象。恢复到新实例时角色可能不存在，授权 SQL 会创建固定受限角色；再执行 `\password qstock_mcp` 设置口令（或沿用原实例口令）。
- 恢复到已有实例/目标库后，先完成 active schema 初始化与迁移（39 张现役表和要求序列必须齐备；MCP 只读白名单 32 张，含 `stock_weekly_qfq`/`overseas_daily`/`consensus_forecast`/`stock_fund_flow`、不含分钟 60 两张表），再重新执行：

```bash
PGOPTIONS="-c qstock.expected_database=$EXPECTED_DB" \
  psql "$ADMIN_DSN" --set=ON_ERROR_STOP=1 -f scripts/mcp_pg_role.sql
```

  授权 SQL 会重新规范化角色属性、收回恢复/迁移带入的目标角色显式授权并按白名单重授权；若恢复库带有使 `qstock_mcp` 获得额外有效权限的 PUBLIC ACL 或向 PUBLIC/`qstock_mcp` 授权的默认权限，脚本会明确拒绝并回滚，管理员须按第 3 节单独处置后再重跑。随后按第 8 节复核只读矩阵，确认 `qstock_mcp` 可登录并仅具备白名单权限。

### 运行时回滚（#239）

- 当前版本不支持从 `MCP_PG_DSN` 回退到 `PG_DSN`：删除或未配置 `MCP_PG_DSN` 时，MCP 的 16 个 DB 工具会明确返回 `MCP_PG_DSN` 配置错误（`mx_search` 在上游调用前返回），不会改用 `PG_DSN`。
- 需要退回旧的单 `PG_DSN` 行为时，必须部署旧版本代码并按旧版本配置 `PG_DSN`；仅修改环境变量无法让当前版本回退。
- 临时停用 MCP 数据库访问可先执行回滚 SQL（`NOLOGIN` 并清空目标库权限）；此时 MCP 以受限角色连接会失败并返回错误。恢复时先按本节重新授权，再恢复 `MCP_PG_DSN` 配置并重启 stdio client。
- 运行时回滚与 SQL 回滚互不替代；回滚/重授权不改写环境变量，操作者须同步更新 MCP client 配置。

## 10. 生产切换前置与只读验证

以下步骤仅由操作者在生产库执行，顺序执行并留证：

1. **schema 前置**：目标库已完成 `qstock-scheduler init` 及所需迁移，`public` schema 含 39 张现役表与 `news_items_id_seq`、`conclusions_id_seq` 序列齐备（见第 2 节预检；只读白名单 32 张，含 `stock_weekly_qfq`/`overseas_daily`/`consensus_forecast`/`stock_fund_flow`、不含分钟 60 两张表，勿顺手扩大授权）。
2. **预检**：完成第 2 节全部只读预检（库名 guard、对象、角色成员关系、所有权、默认权限）；任一不符先由管理员处置。
3. **授权**：按第 3 节在独立连接执行 `scripts/mcp_pg_role.sql`，确认事务提交且自检通过。
4. **密码**：按第 4 节用 `\password qstock_mcp` 设置口令，通过 `.pgpass`/service/密钥管理提供。
5. **显式配置 `MCP_PG_DSN`**：为 MCP client 配置 `MCP_PG_DSN=postgresql://qstock_mcp@host:5432/目标库`；CLI 配置保持写账号 `PG_DSN`。两者不要互相替代。
6. **重启 stdio client**：`qstock-mcp` 为 stdio server，无常驻服务；更新配置后须重启相应 MCP client/新开会话，使新环境变量生效。
7. **生产只读验证**：按第 8 节用管理员连接复核角色属性/ACL，并用 `qstock_mcp` 做只读连接查询；不执行写入、删除或 DDL 探测。随后以仅配置 `MCP_PG_DSN` 的 stdio MCP 会话执行只读查询，确认工具正常返回；如需验证不回退，可在隔离库/测试环境确认缺失 `MCP_PG_DSN` 时仅配置 `PG_DSN` 返回配置错误，不在生产做故意失败探测。
8. **完成判据**：上述生产只读检查与真实 MCP 只读查询均通过，且报告记录目标库、授权时间与复核结果；隔离库自动化测试结果不作为生产完成证据。
