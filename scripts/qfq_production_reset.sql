-- #214 人工生产重置：只由操作者在停服、备份和独立确认后执行。
-- 必须先设置 qstock.expected_database=当前预期库名及
-- qstock.reset_confirmation=RESET_RAW_QFQ；实现 agent 不执行本脚本。
-- 保留 stock_qfq_event、collection_log、legacy/hfq/state；禁止旧 manifest/resume。
BEGIN;

DO $$
DECLARE
    expected_database text := current_setting('qstock.expected_database', true);
    confirmation text := current_setting('qstock.reset_confirmation', true);
BEGIN
    IF expected_database IS NULL OR expected_database = ''
       OR current_database() <> expected_database THEN
        RAISE EXCEPTION '目标库与 qstock.expected_database 不符，拒绝清表';
    END IF;
    IF confirmation IS DISTINCT FROM 'RESET_RAW_QFQ' THEN
        RAISE EXCEPTION '缺少 qstock.reset_confirmation=RESET_RAW_QFQ，拒绝清表';
    END IF;
END $$;

TRUNCATE TABLE stock_daily_raw, stock_daily_qfq, qfq_backfill_commit;

DO $$
BEGIN
    IF (SELECT count(*) FROM stock_daily_raw) <> 0
       OR (SELECT count(*) FROM stock_daily_qfq) <> 0
       OR (SELECT count(*) FROM qfq_backfill_commit) <> 0 THEN
        RAISE EXCEPTION '清表后核验失败，事务回滚';
    END IF;
END $$;

COMMIT;
