-- 60 分钟线（raw + 本地自算 qfq）与周线（本地派生/上游直取）三张表，以及提交台账
-- qfq_backfill_commit 的 frequency 维度（issue #362 / T1，spec #354，ADR 0030）。
-- 承载：
--   stock_minute60_raw：写 #363/#364 60 分钟逐票回填链（qfq-backfill/qfq-refresh 的
--     frequency=60 路径，本轮仅 DDL）；读 同链 qfq 自算与覆盖核验（内部事实，无公共 MCP 查询面）。
--   stock_minute60_qfq：写 #365 本地 60 分钟前复权链（日线锚比值初始化 + 日线事件重锚，
--     value_origin ∈ raw_identity/local_reanchor）；读 本期无 MCP 查询面（#352 决定）。
--   stock_weekly_qfq：写 #366 周线读模型链（干净票本地聚合 local_derived / 混合隔离票上游
--     整票替换 upstream_weekly）；读 本期无 MCP 查询面（#352 决定）。
--   qfq_backfill_commit：写 qfq-backfill 等提交链（同事务台账）；读 resume/恢复矩阵，
--     本迁移扩 frequency 维度（d/w/60，默认 d）与 bar 粒度 text 窗口。
-- 口径（ADR 0030）：
--   - 60 分钟线：业务键 (stock_code, trade_date, bar_time)，bar_time 保存上游 17 位 time
--     原串（bar 收盘时刻 10:30/11:30/14:00/15:00，有 bar 交易日 4 根）；trade_date 由
--     time 前 8 位派生并落列；停牌日上游存在 0 行或返回 bar（如 4 根全 0 行）双形态
--     （#346 P8 / #372 实测，返回的 bar 不过滤、不臆造；0 行则无行）。
--   - 无来源列（60 分钟：preclose/turnover_rate/change_percent/tradestatus/is_st；
--     周线：preclose/tradestatus/is_st）列存在但恒 NULL（能力降级），不得由近邻值臆造。
--   - 60 分钟线 raw 保存上游 adjustflag=3（不复权）；qfq 与日线同构，由上游
--     frequency=60、adjustflag=2 的完整响应初始化（value_origin='upstream_qfq'，
--     #451 推翻 ADR 0030 §2 的「拒绝上游 adjustflag=2 初始化」），之后前向事件本地
--     重锚（local_reanchor，共用 stock_qfq_event）；adjustflag/adjustment_status/
--     qfq_anchor_date 语义照搬 stock_daily_qfq。
--   - 周线不建 raw 表：干净票由 stock_daily_qfq 本地聚合（local_derived），混合隔离票
--     直接取上游周线整票替换（upstream_weekly）；trade_date 口径与待验证边界见数据字典。
--   - qfq_backfill_commit 原 PK (run_id, stock_code) 扩为 (run_id, stock_code, frequency)；
--     frequency 默认 'd'，历史行原样保留；window_start/window_end 为 text，支持 bar 粒度。
-- 幂等：CREATE TABLE/INDEX IF NOT EXISTS；ALTER/DO 块按 catalog 检查当前形态，可重复执行。
-- 回滚（仅在尚未写入 frequency != 'd' 的行时可直接回退；三张新表删除会丢数据，先备份）：
--   DROP TABLE IF EXISTS stock_minute60_raw, stock_minute60_qfq, stock_weekly_qfq;
--   ALTER TABLE qfq_backfill_commit DROP CONSTRAINT IF EXISTS qfq_backfill_commit_frequency;
--   ALTER TABLE qfq_backfill_commit DROP CONSTRAINT IF EXISTS qfq_backfill_commit_pkey;
--   ALTER TABLE qfq_backfill_commit ADD PRIMARY KEY (run_id, stock_code);
--   ALTER TABLE qfq_backfill_commit DROP COLUMN IF EXISTS frequency;

CREATE TABLE IF NOT EXISTS stock_minute60_raw (
    stock_code      text NOT NULL,
    trade_date      text NOT NULL,
    bar_time        text NOT NULL,
    open            double precision,
    high            double precision,
    low             double precision,
    close           double precision,
    preclose        double precision,
    volume          bigint,
    amount          double precision,
    turnover_rate   double precision,
    change_percent  double precision,
    tradestatus     smallint,
    is_st           smallint,
    source          text NOT NULL,
    updated_at      timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_code, trade_date, bar_time)
);

CREATE INDEX IF NOT EXISTS idx_stock_minute60_raw_date
    ON stock_minute60_raw (trade_date);

CREATE TABLE IF NOT EXISTS stock_minute60_qfq (
    stock_code         text NOT NULL,
    trade_date         text NOT NULL,
    bar_time           text NOT NULL,
    open               numeric(30,10),
    high               numeric(30,10),
    low                numeric(30,10),
    close              numeric(30,10),
    preclose           numeric(30,10),
    volume             bigint,
    amount             double precision,
    adjustflag         smallint NOT NULL DEFAULT 2,
    turnover_rate      double precision,
    change_percent     double precision,
    tradestatus        smallint,
    is_st              smallint,
    source             text NOT NULL,
    value_origin       text NOT NULL,
    qfq_anchor_date    text,
    adjustment_status  text,
    created_at         timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at         timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_code, trade_date, bar_time),
    CONSTRAINT stock_minute60_qfq_adjustflag CHECK (adjustflag IN (2, 3)),
    CONSTRAINT stock_minute60_qfq_value_origin CHECK (
        value_origin IN ('upstream_qfq', 'raw_identity', 'local_reanchor')
    ),
    CONSTRAINT stock_minute60_qfq_adjustment_status CHECK (
        adjustment_status IS NULL
        OR adjustment_status IN ('factor_unverified', 'reanchor_pending')
    )
);

CREATE INDEX IF NOT EXISTS idx_stock_minute60_qfq_date
    ON stock_minute60_qfq (trade_date);

CREATE TABLE IF NOT EXISTS stock_weekly_qfq (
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
    change_percent     double precision,
    tradestatus        smallint,
    is_st              smallint,
    source             text NOT NULL,
    value_origin       text NOT NULL,
    qfq_anchor_date    text,
    adjustment_status  text,
    created_at         timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at         timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_code, trade_date),
    CONSTRAINT stock_weekly_qfq_adjustflag CHECK (adjustflag IN (2, 3)),
    CONSTRAINT stock_weekly_qfq_value_origin CHECK (
        value_origin IN ('local_derived', 'upstream_weekly')
    ),
    CONSTRAINT stock_weekly_qfq_adjustment_status CHECK (
        adjustment_status IS NULL
        OR adjustment_status IN ('factor_unverified', 'reanchor_pending')
    )
);

CREATE INDEX IF NOT EXISTS idx_stock_weekly_qfq_date
    ON stock_weekly_qfq (trade_date);

-- 提交台账扩 frequency 维度：旧行默认 'd' 原样保留，PK 幂等扩为三元组。
ALTER TABLE qfq_backfill_commit
    ADD COLUMN IF NOT EXISTS frequency text NOT NULL DEFAULT 'd';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint c
        JOIN pg_class t ON t.oid = c.conrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        WHERE c.contype = 'c'
          AND n.nspname = 'public'
          AND t.relname = 'qfq_backfill_commit'
          AND c.conname = 'qfq_backfill_commit_frequency'
    ) THEN
        ALTER TABLE qfq_backfill_commit
            ADD CONSTRAINT qfq_backfill_commit_frequency
            CHECK (frequency IN ('d', 'w', '60'));
    END IF;
END $$;

DO $$
DECLARE
    pk_name text;
    pk_def text;
BEGIN
    SELECT c.conname, pg_get_constraintdef(c.oid, true)
      INTO pk_name, pk_def
    FROM pg_constraint c
    JOIN pg_class t ON t.oid = c.conrelid
    JOIN pg_namespace n ON n.oid = t.relnamespace
    WHERE c.contype = 'p'
      AND n.nspname = 'public'
      AND t.relname = 'qfq_backfill_commit'
    LIMIT 1;
    IF pk_def IS NULL OR pk_def NOT LIKE '%frequency%' THEN
        IF pk_name IS NOT NULL THEN
            EXECUTE format('ALTER TABLE qfq_backfill_commit DROP CONSTRAINT %I', pk_name);
        END IF;
        ALTER TABLE qfq_backfill_commit
            ADD PRIMARY KEY (run_id, stock_code, frequency);
    END IF;
END $$;
