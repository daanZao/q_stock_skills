# 外部只读角色与读契约（Vibe-Trading，Spec #498 / 任务 #500）

面向外部消费方（Vibe-Trading 回测 loader 与数据同步层）的 `qstock_prod` 只读接入工件与契约。角色只读、最小权限；SQL 工件不在 `src/qstock_cli/sql/` 下，`ensure_schema` 不会重放，仅由具备创建角色权限的管理员/超户手动执行。

## 1. 工件与边界

- `scripts/vibe_qstock_ro.sql`：幂等创建/规范化角色 `vibe_qstock_ro`，仅授予白名单 `public` 表的 `SELECT`（不授予 `ALL TABLES` 或写/DDL 权限）；对不存在的白名单表通过 `to_regclass` 守卫跳过并 `NOTICE`；不修改 PUBLIC 共享 ACL、默认权限或非 `public` schema（`vibe` schema 视图由 Vibe 侧自行授权）。
- `scripts/vibe_qstock_ro_rollback.sql`：撤销 `vibe_qstock_ro` 在 `public` 的显式权限并设为 `NOLOGIN`；不执行 `DROP OWNED`/`DROP ROLE`，不改密码。
- 固定角色属性：`LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT`。
- 脚本不含明文密码。密码由操作者通过 `psql` 的 `\password vibe_qstock_ro` 或外部密钥管理注入；不写入仓库、脚本或 shell 历史。连接串形态 `postgresql://vibe_qstock_ro@host:5432/qstock_prod`，密码经 `~/.pgpass`/PG service/环境注入。
- 目标库 guard：执行前须设置会话参数 `qstock.expected_database=<目标库名>`；未设置或与 `current_database()` 不符即整事务回滚。
- 授权前置校验：目标角色若存在角色成员关系、拥有任何对象，或 `pg_default_acl` 默认权限向 PUBLIC/该角色授予表或序列权限，脚本会拒绝并整事务回滚（管理员先单独撤销/转移所有权）；最终自检覆盖表级/列级/序列有效权限以及 schema/数据库 `CREATE`。
- 不做安全边界假设：不依赖 `default_transaction_read_only` 会话参数；对 `public` 持久表的写与持久 schema DDL 由 PostgreSQL ACL 拒绝（SQLSTATE `42501`），即使会话显式 `SET default_transaction_read_only = off` 仍拒绝。数据库级 `TEMP` 沿用 PUBLIC 默认授予（本脚本不修改 PUBLIC 共享 ACL）：角色可在会话临时 schema 建临时表，但临时对象仅存在于当前会话、结束即消失，不写入 `public`，也不能绕过白名单表权限。

### 执行手册

预检（只读）：

```bash
export ADMIN_DSN='postgresql://<admin>@localhost:5432/qstock_prod'
export EXPECTED_DB='qstock_prod'
psql "$ADMIN_DSN" --set=ON_ERROR_STOP=1 -c \
  "SELECT current_database(), current_user, current_setting('is_superuser');"
```

授权（幂等，可重复执行）：

```bash
PGOPTIONS="-c qstock.expected_database=$EXPECTED_DB" \
  psql "$ADMIN_DSN" --set=ON_ERROR_STOP=1 -f scripts/vibe_qstock_ro.sql
```

设置密码（不落盘）：

```bash
psql "$ADMIN_DSN"
\password vibe_qstock_ro
```

非超户只读核验（不执行写探测）：

```bash
psql "postgresql://vibe_qstock_ro@localhost:5432/qstock_prod" --set=ON_ERROR_STOP=1 -c \
  "BEGIN READ ONLY; SELECT current_user; SELECT count(*) FROM public.stock_daily_qfq; COMMIT;"
```

回滚（幂等）：

```bash
PGOPTIONS="-c qstock.expected_database=$EXPECTED_DB" \
  psql "$ADMIN_DSN" --set=ON_ERROR_STOP=1 -f scripts/vibe_qstock_ro_rollback.sql
```

隔离库 ACL 自动化验收（临时非生产库，随机库名，不触碰 `qstock_prod`）：

```bash
pytest -q tests/integration/test_vibe_qstock_ro.py -rs
```

## 2. 授权范围

`public` schema `USAGE` + 数据库 `CONNECT`，以及下列 **14 张白名单表**的 `SELECT`（表不存在则跳过）：

| 分组 | 表 |
| --- | --- |
| 日线/周线 | `stock_daily_qfq`、`stock_daily_raw`、`stock_weekly_qfq` |
| 60 分钟 | `stock_minute60_raw`、`stock_minute60_qfq` |
| 指数与板块 | `index_daily`、`index_minute60`、`market_boards`、`sw_board_valuation` |
| 主数据与运行状态 | `stock_list`、`sw_industry_class`、`sw_industry_meta`、`collection_log`、`qfq_backfill_commit` |

覆盖窗口注意：`stock_daily_raw` 只含生产重置后的近期窗口（当前 `qstock_prod` 起始 `20261207`），完整日线历史请读 `stock_daily_qfq`；`stock_minute60_raw`/`stock_minute60_qfq`/`index_minute60` 窗口从 `20260101` 起（当前 `qstock_prod` 首行 `20260105`），不要当作更早历史。

明确不授：财务三表（`income_statement`/`balance_sheet`/`cash_flow_statement`）、`news_items`/`conclusions`、龙虎榜/资金流/涨停池/热榜/公告等非目标表，以及 `public` 下任何未列名的表；新迁移表默认不自动授权，需显式加入白名单后重跑脚本。

允许只读消费 Vibe 在 `vibe` schema 下自建的零复制视图：该 schema 的 `USAGE` 与视图 `SELECT` 由 Vibe 侧迁移脚本自行授予，本角色脚本不越界处理。

## 3. 外部读契约

### 3.1 代码与日期格式

- `stock_code` 在行情/行业类表为 **6 位裸码**（如 `'600519'`），`stock_list` 也是 6 位裸码；带交易所后缀的 `thscode`（如 `'600519.SH'`）只出现在财务三表等特定表，不要混用。
- `trade_date` 为 **`'YYYYMMDD'` 文本**（如 `'20261230'`），不是 ISO `date`；按日过滤/索引下推必须传 `'YYYYMMDD'` 字符串。
- 分钟表业务键为 `(stock_code, trade_date, bar_time)`；`bar_time` 是 **17 位文本 `YYYYMMDDHHMMSSsss`**（如 `20261230150000000`，表示 bar 收盘时刻，每交易日标准后缀 `103000000/113000000/140000000/150000000`），`trade_date` 取前 8 位。不要按 `HHMMSS` 或时间戳解析。
- 指数表用 6 位裸码 **`index_code`**（`index_daily`/`index_minute60` 主键含 `index_code`），不是 `stock_code`。

### 3.2 单位与类型

- `amount` 统一为**万元**；`volume` 统一为**股**。前复权表的 `volume` 仍是未复权股数，不随价格复权放大或缩小。
- `open`/`high`/`low`/`close`/`preclose` 在前复权表为 `numeric`，外部客户端需显式转 `float`。
- 上游不提供的字段为 `NULL`，不等同于 0。

### 3.3 停牌与零价 bar

- 日线停牌有两种形态：`tradestatus=0` 且可能 `volume` 为空或 0（`open=high=low=close=preclose`），或长期停牌后段**直接没有日线行**。
- 60 分钟停牌占位行可能出现 `volume=0` 的占位 bar（4 根，`close=0`，也存在 `0.5` 价零量 bar），读取时需过滤零成交量占位 bar，不要当作跌破或真实成交。

### 3.4 前复权（qfq）与分钟 qfq 因子滞后

- `qfq_anchor_date` 可变：每次除权事件前复权历史会整体重锚。外部回测应避免把不同时点抓取的 qfq 片段跨时点持久化混拼。
- 上游 `stock_minute60_qfq` 存在局部股票复权因子滞后实测（与同日日线口径偏差超过 0.5% 的票日约 772 个，样本见 Vibe-Trading 研究文档与 #498）。**推荐优先读取 `stock_minute60_raw`**，按同日 `stock_daily_qfq.close / raw 15:00 close` 换算，或至少过滤 `volume=0` 的停牌占位 bar（含 `0.5` 价零量 bar）。

### 3.5 新鲜度与批次时点

- 分钟线当日上游约 20:00 到齐，`close` 批计划 20:30 执行（见 #496）。
- 本机未启用调度时，新鲜度以 `collection_log` 与日线最大 `trade_date` 为准。
- `qfq_backfill_commit` 仅在回填任务时更新，**不能**当作每日新鲜度水位。

### 3.6 与非目标边界

- 不改变 QS MCP 工具集、`MCP_PG_DSN` 行为或 `qstock_mcp` 角色。
- 不修改 `public` 行情表 DDL 与 `ensure_schema` 机制；不创建/维护 `vibe` schema 的物理补表与视图。
- 不修复 `stock_minute60_qfq` 上游抓取逻辑，不改 #496/#390 排期。
