-- 内部原始事实表（ADR 0021，spec #206）：raw + 每日前向事件驱动 qfq 读模型。
-- 承载：写 #233 qfq_incremental（morning/qfq-catchup）及内部 qfq 追加/覆盖核验路径；
-- 读 qfq 追加与事件核验、内部覆盖核验和生产追赶，不形成公共 MCP 或 skill 查询契约。
-- active schema 只创建现役表；既有库其他历史对象不自动 DROP。
CREATE TABLE IF NOT EXISTS stock_daily_raw (
    stock_code      text NOT NULL,
    trade_date      text NOT NULL,
    open            double precision,
    high            double precision,
    low             double precision,
    close           double precision,
    preclose        double precision,
    volume          bigint,
    amount          double precision,
    amplitude       double precision,
    change_percent  double precision,
    change_amount   double precision,
    turnover_rate   double precision,
    tradestatus     smallint,
    source          text NOT NULL,
    updated_at      timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_code, trade_date)
);

CREATE INDEX IF NOT EXISTS idx_stock_daily_raw_date ON stock_daily_raw (trade_date);
