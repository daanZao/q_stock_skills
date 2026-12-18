-- raw/qfq 双日线模型的响应归档与前复权读表（issue #210/#226，spec #206，ADR 0021）。
-- 承载：写 initialize_daily_qfq、append_daily_qfq（#212/#213）、#233 qfq_incremental（morning/qfq-catchup）、人工刷新、#226 暂存导入及 #223 direct-restore；读 query_daily_qfq、close pending 汇总（#213）、#223 direct-export、#224 派生核心及 #215 强势股/申万当日自算/覆盖核验。
-- 初始化/人工刷新写 upstream_qfq；日常与事件管线写 raw_identity/local_reanchor。含 3 窗口只归档并整窗隔离。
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
    CONSTRAINT stock_daily_qfq_adjustflag CHECK (adjustflag IN (2, 3)),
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

DO $$
DECLARE
    chk_name text;
BEGIN
    SELECT c.conname INTO chk_name
    FROM pg_constraint c
    JOIN pg_class t ON t.oid = c.conrelid
    JOIN pg_namespace n ON n.oid = t.relnamespace
    WHERE c.contype = 'c' AND t.relname = 'stock_daily_qfq' AND n.nspname = 'public'
      AND pg_get_constraintdef(c.oid) LIKE '%adjustflag%'
      AND pg_get_constraintdef(c.oid) NOT LIKE '%3%';
    IF chk_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE stock_daily_qfq DROP CONSTRAINT %I', chk_name);
        EXECUTE 'ALTER TABLE stock_daily_qfq ADD CONSTRAINT stock_daily_qfq_adjustflag
            CHECK (adjustflag IN (2, 3))';
    END IF;
END $$;
