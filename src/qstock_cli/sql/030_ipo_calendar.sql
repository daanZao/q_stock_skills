-- A 股打新日历（issue #332，Spec #309 簇 E / D7 拍板）：按天采集、即采即积累。
-- 口径：唯一来源 = 同花顺官方 fuyao REST `GET /api/a-share/ipo/calendar-list`，
-- 两个**必填** query：`market` ∈ `sh_sz`（沪深）/ `bj`（北交所）、`status` ∈
-- `upcoming`（即将申购）/ `subscribable`（可申购）/ `awaiting_listing`（待上市）；
-- 每轮 = 2 market × 3 status = **6 请求**、每日一次、串行（相邻请求最短间隔 0.5 秒，
-- 继承 ADR 0024 的未验证缺省，待验证）。响应信封 `{code, message, data, request_id}`，
-- `data = {market, status, item[]}`（无分页、无 `date_ms`），`item[]` 字段逐字
-- `thscode/ticker/name/subscription_code/subscription_date/listing_date/issue_price`
-- （2026-12-20 一手实测，见 docs/ipo-calendar-cli.md）。
-- 深度声明：官方未写历史深度 → **按天采即积累；过去的新股日历不可回补**（本表不承诺
-- 任何历史覆盖，也不做历史回补）。
-- 日期轴：`subscription_date`（申购日）为**主轴**，`listing_date`（上市日）可空——上游
-- 未确定时为 `null`，落库原样 NULL，**不补造、不推算**。两者上游均为 `yyyy-MM-dd`，
-- 落库统一规范化为 `yyyymmdd`（与库内既有日期列同形）。
-- 业务键 `(market, thscode, subscription_date)`：**同一只票在 3 个阶段查询里会重复返回**
-- → 写入一律幂等 upsert（`ON CONFLICT DO UPDATE`），重复跑一轮不产生重复行。
-- `status` 只**作列**（记最近一次采集到该行时的上游阶段查询原值，后采覆盖前采），不进键。
-- 单位：**`issue_price` 是发行价，单位「元」**——它是**价格不是金额**，ADR 0006 的
-- 万元约定**不适用**，不做 ÷10000 换算（不得当金额列处理）。
-- 非目标：不打新策略/评分/中签率；不接港股打新（`hk-share/ipo/*`）；不落任何推算字段
-- （如「预计上市涨幅」）。
-- 承载：写 `qstock-scheduler ipo-calendar`（tools_ipo.fetch_ipo_calendar →
-- repository.upsert_ipo_calendar：每组一次事务内批量 `ON CONFLICT DO UPDATE`），
-- 台账 section `ipo_calendar`（`collection_log.trade_date` 记执行时刻的上海自然日）。
-- 读面本轮只 CLI（不加 MCP 工具，ADR 0022 固定工具数）；MCP 只读白名单按
-- `scripts/mcp_pg_role.sql` 放行 SELECT、无写权限，表只由 CLI 写。
-- 幂等：CREATE TABLE/INDEX IF NOT EXISTS，重复执行不重复迁移。
-- 回滚：DROP TABLE IF EXISTS ipo_calendar;
CREATE TABLE IF NOT EXISTS ipo_calendar (
    id                bigserial PRIMARY KEY,
    market            text NOT NULL,      -- sh_sz（沪深）| bj（北交所）
    thscode           text NOT NULL,      -- 上游原值（如 301698.SZ / 920316.BJ）；业务键
    ticker            text,               -- 6 位代码（上游 ticker）
    name              text,               -- 上游展示名（原值，不过滤 ST/不规范化）
    subscription_code text,               -- 申购代码（可与 ticker 不同，如 688815.SH 为 787815）
    subscription_date text NOT NULL,      -- yyyymmdd 申购日；日期主轴 + 业务键
    listing_date      text,               -- yyyymmdd 上市日；未确定 → NULL（不补造）
    issue_price       numeric,            -- 发行价，单位：元（价格非金额，ADR 0006 万元约定不适用）
    status            text,               -- upcoming | subscribable | awaiting_listing（最近观测到的阶段查询）
    source            text NOT NULL DEFAULT 'fuyao',
    created_at        timestamp DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ipo_calendar_key UNIQUE (market, thscode, subscription_date)
);
CREATE INDEX IF NOT EXISTS idx_ipo_calendar_subscription_date ON ipo_calendar (subscription_date);
CREATE INDEX IF NOT EXISTS idx_ipo_calendar_listing_date ON ipo_calendar (listing_date);
CREATE INDEX IF NOT EXISTS idx_ipo_calendar_ticker ON ipo_calendar (ticker);
