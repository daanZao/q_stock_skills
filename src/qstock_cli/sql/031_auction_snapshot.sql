-- 集合竞价快照（issue #328，Spec #309 簇 B 行 B1 / §5.2，D2 拍板）：只落同花顺官方
-- fuyao REST `GET /api/a-share/auction/snapshot` 的 `stage=final`（`live` 不落库——
-- 未定盘数据是半截的，同日会覆盖真值）。
-- 日期轴 `trade_date` = **本地交易日历判定**（`qstock_core.utils.dates.is_trading_day`，
-- 由 `tools_auction.fetch_auction_snapshot` 的时点门判定）：响应 `data.timestamp` 是
-- **响应组装时刻**、不是行情时间，响应里**没有任何日期字段**。实测（2026-12-20 周日
-- 14:00 CST，`stage=final&thscodes=600519.SH,000001.SZ`）上游在**非交易日**仍返回
-- `code=0` + `data_status=final` + `auction_phase=closed` + 2 行（上一交易日的快照）→
-- 不按本地交易日历设门就会把上一交易日竞价盖到非交易日的 `trade_date` 上。
-- 业务键 `(trade_date, thscode)`，表无 id 序列（主键即业务键）。
-- 不可回补语义（ADR 0025 同族）：开盘集合竞价只在竞价时点可读，**错过就是没有**——
-- 没跑过的交易日没有行、事后补不回来；「哪天跑过、哪天没跑」记在 `collection_log`
-- （section `auction_snapshot`，第四态 `planned_absent` = 非交易日或未到 09:25 定盘点，
-- 本轮不发请求）。同日重跑按 `(trade_date, thscode)` UPSERT 覆盖同码行、
-- **绝不删行**（删掉的竞价快照补不回来）。
-- 单位（ADR 0006/0008，换算只在适配器映射层 `map_auction_snapshot_rows`）：
--   `auction_volume` **股**（**上游实测为手**，×100 换算：2026-12-20 两只样本经
--   `auction_amount / auction_price / auction_volume == 100` 与「手×100 ÷（
--   float_market_cap / last_price）×100 == auction_turnover_pct」两条独立关系互证）；
--   `auction_amount` 元 → **万元**（÷10000）；`float_market_cap` 元 → **万元**；
--   `auction_unmatched` **上游原值不换算**（可负；单位未证实，待验证）；
--   `*_pct` 是**百分数值**原值直传（`auction_pct` 已实测核对：
--   `(auction_price - pre_close_price)/pre_close_price*100` 与响应逐字相等）。
-- 承载：写 `qstock-scheduler auction-snapshot`（`tools_auction.fetch_auction_snapshot` →
-- `repository.upsert_auction_snapshot`）；读面本轮只 CLI，**不加 MCP 工具**
-- （固定 13 工具，ADR 0022）。台账 source 归因 `fuyao`。
-- 幂等：CREATE TABLE/INDEX IF NOT EXISTS，重复执行不重复迁移。
-- 回滚：DROP TABLE IF EXISTS auction_snapshot;
CREATE TABLE IF NOT EXISTS auction_snapshot (
    trade_date                   text NOT NULL,    -- yyyymmdd，本地交易日历判定（不是响应时间）
    thscode                      text NOT NULL,    -- 600519.SH（业务键）
    ticker                       text,             -- 6 位纯代码（上游 ticker 原值）
    name                         text,             -- 上游展位名原值（XD/ST 前缀不剥离）
    auction_price                real,             -- 竞价价格（元）
    auction_pct                  real,             -- 竞价涨跌幅（**百分数值**原值直传）
    auction_volume               bigint,           -- 竞价量（股；上游手 ×100，ADR 0008）
    auction_amount               double precision, -- 竞价额（万元，ADR 0006）
    auction_unmatched            double precision, -- 未匹配量（上游原值不换算，可负，单位待验证）
    auction_turnover_pct         real,             -- 竞价换手率（百分数值）
    auction_yesterday_ratio_pct  real,             -- 竞价量/昨日同期（百分数值）
    auction_volume_ratio         real,             -- 竞价量比
    pre_close_price              real,             -- 昨收（元）
    open_price                   real,             -- 今开（元）
    last_price                   real,             -- 最新价（元）
    float_market_cap             double precision, -- 流通市值（万元）
    source                       text NOT NULL DEFAULT 'fuyao',  -- 数据源（本面只有 fuyao）
    created_at                   timestamp DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (trade_date, thscode)
);
CREATE INDEX IF NOT EXISTS idx_auction_snapshot_ticker ON auction_snapshot (ticker);
