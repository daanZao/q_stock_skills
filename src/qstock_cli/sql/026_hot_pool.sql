-- 同花顺热榜快照（issue #292，ADR 0025）：按 CLI 执行时刻保存当日当前榜。
-- 口径：只落同花顺官方 fuyao 当前榜两端点（`hot-stock-list` A股热股榜单 /
-- `skyrocket-list` 飙升榜；`period=day`、`limit=100`，均无分页）。
-- `period=hour` 不采、`hot-stock-list-history` 日榜不落库、`hot-stock-rank-trend`
-- 不落库（一手调研 docs/research/2026-12-19-ths-hot-list-fuyao-api.md；ADR 0025）。
-- 日期轴是「采集时刻的上海自然日」`snap_date`（非交易日也照常落，**不是**交易日
-- `trade_date`）；业务键 `(snap_date, list_type, stock_code)`。
-- 同日重复执行 = 用最新执行时刻的榜单覆盖当日快照（整日整榜 DELETE+INSERT，无每日
-- 一次守卫，ADR 0025）；跨日互不覆盖。
-- `snap_ts` = 响应 `data.timestamp` 原值（实测≈请求时刻，仅审计：不作键、不当刷新
-- 时点或日切）；`heat` 按上游原串 text 落库（文档明示保留原始字符串，不转数值、
-- 不做算术）；`rank_change` 上游 `null` → NULL；`rank_trend` 原值；`thscode` 不落库。
-- 承载：写 `qstock-scheduler hotpool`（tools_hot.fetch_hot_pool →
-- repository.replace_hot_pool_day：按 `(snap_date, list_type)` 事务内 DELETE+INSERT
-- 整日整榜替换，`rows is None` 保留旧行、确认空列表删空该日该榜）；台账 section
-- `hot_pool`（`collection_log.trade_date` 记 `snap_date` 自然日）。MCP 暂无查询面。
-- 幂等：CREATE TABLE/INDEX IF NOT EXISTS，重复执行不重复迁移。
-- 回滚：DROP TABLE IF EXISTS hot_pool;
CREATE TABLE IF NOT EXISTS hot_pool (
    id           bigserial PRIMARY KEY,
    snap_date    text NOT NULL,      -- yyyymmdd，采集时刻的上海自然日
    list_type    text NOT NULL,      -- hot（A股热股榜单）| skyrocket（飙升榜）
    stock_code   text NOT NULL,
    stock_name   text,
    rank         integer,            -- 名次（1 起）
    heat         text,               -- 上游 heat 原串（不转数值）
    rank_change  integer,            -- 名次差（正数升、负数降；上游 null → NULL）
    rank_trend   text,               -- up | down | flat | unknown（上游原值）
    snap_ts      bigint,             -- 响应 data.timestamp 原值（审计）
    created_at   timestamp DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT hot_pool_date_type_code_key UNIQUE (snap_date, list_type, stock_code)
);
CREATE INDEX IF NOT EXISTS idx_hot_pool_code ON hot_pool (stock_code);
CREATE INDEX IF NOT EXISTS idx_hot_pool_type ON hot_pool (list_type);
CREATE INDEX IF NOT EXISTS idx_hot_pool_date ON hot_pool (snap_date);
