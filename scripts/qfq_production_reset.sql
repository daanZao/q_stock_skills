-- #214 人工生产重置：只由操作者在停服、备份和独立确认后执行。
-- 必须先设置 qstock.expected_database=当前预期库名及
-- qstock.reset_confirmation=RESET_RAW_QFQ；实现 agent 不执行本脚本。
-- 保留 stock_qfq_event、collection_log 等现役审计；禁止旧 manifest/resume。
--
-- #367（spec #354 / ADR 0030）多频率表归属：
--   - 清空 stock_minute60_qfq：由日线比值派生的 60 分钟前复权读模型；日线
--     qfq/raw 被重置后旧派生行失效。
--   - 清空 stock_weekly_qfq：日线本地聚合 / 混合隔离票上游直取读模型；日线
--     qfq 重置后旧周线行失效，由 qfq-refresh --frequency w --all-market 重建。
--   - 清空 qfq_backfill_commit：频率共用台账；与日线 raw/qfq 同事务清空，
--     禁止旧 manifest/resume（含 frequency=60 旧运行；否则已提交台账户会
--     让旧 resume 跳过已清空的 minute60_qfq 而不重建）。
--   - **保留 stock_minute60_raw**：不复权上游原始事实（adjustflag=3），
--     不依赖日线 qfq 或锚；保留可避免 5,228 个上游动作重抓。清空台账后其
--     旧提交证据不再存在，需另行显式重建 stock_minute60_qfq（refresh/派生）。
--   - 保留 stock_qfq_event、collection_log 等审计表（不随重置清空）。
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

TRUNCATE TABLE stock_daily_raw, stock_daily_qfq, stock_minute60_qfq,
    stock_weekly_qfq, qfq_backfill_commit;

DO $$
BEGIN
    IF (SELECT count(*) FROM stock_daily_raw) <> 0
       OR (SELECT count(*) FROM stock_daily_qfq) <> 0
       OR (SELECT count(*) FROM stock_minute60_qfq) <> 0
       OR (SELECT count(*) FROM stock_weekly_qfq) <> 0
       OR (SELECT count(*) FROM qfq_backfill_commit) <> 0 THEN
        RAISE EXCEPTION '清表后核验失败，事务回滚';
    END IF;
END $$;

COMMIT;
