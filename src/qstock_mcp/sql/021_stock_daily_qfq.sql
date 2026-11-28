-- raw/qfq 双日线模型的前复权读表（issue #210，spec #206，ADR 0021）。
-- 承载：写 initialize_daily_qfq、append_daily_qfq（#212/#213）及后续人工刷新管线；读 query_daily_qfq、close pending 汇总（#213）与后续固定价格接缝。
-- 初始化/人工刷新写 upstream_qfq；日常与事件管线写 raw_identity/local_reanchor。
CREATE TABLE IF NOT EXISTS stock_daily_qfq (
    stock_code         text NOT NULL,
    trade_date         text NOT NULL,
    open               numeric(30,10),
    high               numeric(30,10),
    low                numeric(30,10),
    close              numeric(30,10),
    preclose           numeric(30,10),
    volume             bigint,
    amount             double precision,
    adjustflag         smallint NOT NULL DEFAULT 2,
    turnover_rate      double precision,
    tradestatus        smallint,
    change_percent     double precision,
    is_st              smallint,
    source             text NOT NULL,
    value_origin       text NOT NULL,
    qfq_anchor_date    text,
    adjustment_status  text,
    created_at         timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at         timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_code, trade_date),
    CONSTRAINT stock_daily_qfq_adjustflag CHECK (adjustflag = 2),
    CONSTRAINT stock_daily_qfq_value_origin CHECK (
        value_origin IN ('upstream_qfq', 'raw_identity', 'local_reanchor')
    ),
    CONSTRAINT stock_daily_qfq_adjustment_status CHECK (
        adjustment_status IS NULL
        OR adjustment_status IN ('factor_unverified', 'reanchor_pending')
    )
);

CREATE INDEX IF NOT EXISTS idx_stock_daily_qfq_date
    ON stock_daily_qfq (trade_date);
