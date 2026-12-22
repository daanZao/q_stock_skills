-- 集合竞价个股机会（issue #341，Spec #309 簇 B 续，改判 #309 §1 O4 举例 / ADR 0028 决策 1）。
-- 唯一来源：同花顺官方 fuyao `GET /api/a-share/special-data/auction-stock-opportunities`
-- （query `date=YYYY-MM-DD&page=1&size=<1..20>`，串行翻到 `pagination.has_next=false`）。
-- 2026-12-21 探针（单轮样本，不外推）：`data = {item, mode, pagination, timestamp,
-- trade_date}`；`mode` ∈ {`history`, `real_time`}（当日 `real_time`）；`pagination =
-- {page, size, total, has_next}`；当日 `total=840` → `size` 上限 20 → **约 42 请求/轮**
-- （用户 2026-12-21 决策：接受，不做截断；该决策在日额度/秒限额未公布的前提下作出，
-- 「42 请求/日可行」**不是已验证结论**）。
-- 口径（术语按上游叙述：**集合竞价个股机会**；与 `abnormal_monitor`（严重异动/重点
-- 监控）是两回事，禁止互称）：上游归类 = **O3**（`warn_type` 枚举文档存在但不全、
-- `warn_name` 是 `warn_type` 的中文、旁边有客观数值支撑）→ **逐字落库、不二次分类、
-- 不翻译标签**（决策与改判见 ADR 0032）。
-- 业务键 **`(trade_date, thscode, warn_type, warn_timestamp)`**，UNIQUE 约束：
-- `thscode` 上游历史行可能为 null（issue #374，用户 2026-12-22 决策 B）→ 适配器按
-- `qstock_core.domain.codes.market_of(ticker)` 推导 `<ticker>.<SH|SZ|BJ>` 落库并计数
-- 披露 `derived_thscode=N`；推导不出或 `warn_type`/`warn_timestamp` 缺 → 整批拒绝。
-- `trade_date` 落 `yyyymmdd`（由信封 `trade_date` 的 `YYYY-MM-DD` 去连字符；缺失/非法
-- → 整批拒绝，不伪造）；`warn_timestamp` 落**毫秒原值**（样本 1766366704000 ≈ 09:25:03
-- CST）。同键重跑 upsert 覆盖上游最新值、**不删旧行**；若真实数据出现同键多行 →
-- 整批幂等覆盖（last-wins）并计数披露（台账 `detail` 的 `duplicates=N`），不静默丢行。
-- 单位（ADR 0006/0008，换算只在适配器映射层）：`bid_amount` / `previous_amount` 元
-- ÷10000 → **万元**；`bid_volume` / `previous_volume` → **股**（2026-12-21 探针 20/20
-- 精确：`bid_price × bid_volume == bid_amount`）；`bid_change_ratio` 是**比率**原值
-- （`-0.00303` = −0.303%，不是百分数）；`bid_price` 元。`grade` ∈ {`"0"`,`"2"`,`"4"`}、
-- `explain` 是**数字串**（阈值形态，如 `"-0.099"`，**不是解读文本**）、`related_block`
-- 样本全 null → 全部原样落（`text`）不解读、不补造；缺失/null/`-`/空串 → NULL。
-- 承载：写 `qstock-scheduler auction-opportunity` 与 `close` 的 `auction_opportunity` 段
-- （`tools_opportunity.fetch_auction_opportunity` → `repository.upsert_auction_opportunity_rows`）；
-- 台账 section `auction_opportunity`，`collection_log.trade_date` 记信封 `trade_date`
-- （当日）或计划缺席时的自然日。读面：`query_board_data("auction_opportunity", ...)`
-- （日期列 `trade_date`、代码列 `thscode`；**不新增 MCP 工具**，工具数仍 14）。
-- 幂等：CREATE TABLE/INDEX IF NOT EXISTS，重复执行不重复迁移。
-- 回滚：DROP TABLE IF EXISTS auction_opportunity;
CREATE TABLE IF NOT EXISTS auction_opportunity (
    id                bigserial PRIMARY KEY,
    trade_date        text NOT NULL,   -- yyyymmdd（信封 trade_date 去连字符）
    thscode           text NOT NULL,   -- 600519.SH（业务键；上游原值，不剥后缀）
    ticker            text,            -- 6 位纯代码（上游 ticker 原值）
    name              text,            -- 上游展位名原值
    warn_type         text NOT NULL,   -- 上游归类码（数字串，逐字落库、不二次分类）
    warn_name         text,            -- 上游归类中文名（逐字落库、不翻译）
    warn_timestamp    bigint NOT NULL, -- 毫秒原值（业务键）
    bid_price         real,            -- 竞价价格（元）
    bid_change_ratio  real,            -- 竞价涨跌（**比率**原值，非百分数）
    bid_amount        double precision, -- 竞价额（万元，元 ÷10000）
    previous_amount   double precision, -- 前日成交额（万元，元 ÷10000）
    bid_volume        bigint,          -- 竞价量（股）
    previous_volume   bigint,          -- 前日量（股）
    explain           text,            -- 上游数字串原值（阈值形态，不是解读文本）
    grade             text,            -- 上游分级原值（"0"/"2"/"4"，字符串）
    related_block     text,            -- 上游关联板块原值（样本全 null → NULL 不补造）
    source            text NOT NULL DEFAULT 'fuyao',  -- 数据源（本面只有 fuyao）
    created_at        timestamp DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT auction_opportunity_key
        UNIQUE (trade_date, thscode, warn_type, warn_timestamp)
);
CREATE INDEX IF NOT EXISTS idx_auction_opportunity_thscode
    ON auction_opportunity (thscode);
CREATE INDEX IF NOT EXISTS idx_auction_opportunity_warn_type
    ON auction_opportunity (warn_type);
