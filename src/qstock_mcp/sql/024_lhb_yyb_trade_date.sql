-- 龙虎榜营业部两榜改为「按交易日快照」（issue #266 决策，ADR 0023）
--
-- 两表此前只有 fetch_date，且落库被写成"被请求的交易日"，与 007 DDL 注释的
-- "抓取日"语义自相矛盾；上游同花顺两榜无日期参数、只有当前快照语义。定稿：
--   trade_date  快照归属交易日（抓取时刻最近已收盘交易日）
--   fetch_date  实际抓取日（仅溯源）
-- 业务键随之由 (fetch_date, seat_name) 改为 (trade_date, seat_name)，
-- 写入按 trade_date 整体替换（repository.replace_lhb_yyb_day）。
-- 迁移前的旧行其 fetch_date 归属不可信（无法证明是哪个交易日的排行），按决策
-- 清空后重抓；旧值可从 #265 写前备份
-- files/prod-lhb-backfill-265_20261001_20261217/lhb-tables-backup.dump 回写。
-- 本文件幂等：列已存在的库不再清空数据。
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'lhb_yyb_capital'
          AND column_name = 'trade_date'
    ) THEN
        DELETE FROM lhb_yyb_capital;
        DELETE FROM lhb_yyb_most;
    END IF;
END $$;
ALTER TABLE lhb_yyb_capital ADD COLUMN IF NOT EXISTS trade_date text;
ALTER TABLE lhb_yyb_most ADD COLUMN IF NOT EXISTS trade_date text;
UPDATE lhb_yyb_capital SET trade_date = fetch_date WHERE trade_date IS NULL;
UPDATE lhb_yyb_most SET trade_date = fetch_date WHERE trade_date IS NULL;
ALTER TABLE lhb_yyb_capital ALTER COLUMN trade_date SET NOT NULL;
ALTER TABLE lhb_yyb_most ALTER COLUMN trade_date SET NOT NULL;
ALTER TABLE lhb_yyb_capital DROP CONSTRAINT IF EXISTS lhb_yyb_capital_date_seat_key;
ALTER TABLE lhb_yyb_most DROP CONSTRAINT IF EXISTS lhb_yyb_most_date_seat_key;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'lhb_yyb_capital_trade_date_seat_key'
    ) THEN
        ALTER TABLE lhb_yyb_capital
            ADD CONSTRAINT lhb_yyb_capital_trade_date_seat_key
            UNIQUE (trade_date, seat_name);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'lhb_yyb_most_trade_date_seat_key'
    ) THEN
        ALTER TABLE lhb_yyb_most
            ADD CONSTRAINT lhb_yyb_most_trade_date_seat_key
            UNIQUE (trade_date, seat_name);
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS idx_lhb_yyb_capital_trade_date
    ON lhb_yyb_capital (trade_date);
CREATE INDEX IF NOT EXISTS idx_lhb_yyb_most_trade_date
    ON lhb_yyb_most (trade_date);
