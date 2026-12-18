-- qfq 前向事件因子与重锚判据（issue #212，spec #206，ADR 0021）。
-- 承载：append_daily_qfq（含 #233 morning/qfq-catchup 公共增量）在每股锁事务内写本表并重锚 stock_daily_qfq；
-- 读方：同一入口据此保证每个事件至多应用一次。只保存新模型运行后的事件，
-- 初始化不补历史；fore_latest/event_factor 均由 foreAdjustFactor 派生，不保存 back。
CREATE TABLE IF NOT EXISTS stock_qfq_event (
    stock_code    text NOT NULL,
    ex_date       text NOT NULL,
    fore_latest   numeric NOT NULL,
    event_factor  numeric NOT NULL,
    source        text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_code, ex_date),
    CONSTRAINT stock_qfq_event_fore_latest_positive CHECK (fore_latest > 0),
    CONSTRAINT stock_qfq_event_factor_positive CHECK (event_factor > 0)
);
