-- #451：60 分钟 qfq 改为与日线同构——由上游 frequency=60、adjustflag=2 的完整响应
-- 初始化（value_origin='upstream_qfq'）+ 前向事件本地重锚，废弃按日线比值本地派生。
-- 现库存量行（value_origin ∈ raw_identity/local_reanchor，本地派生口径）保留原值不变，
-- 由新的 qfq-backfill --frequency 60 运行按窗口整窗替换为上游口径。
-- 约束变更：stock_minute60_qfq 的 value_origin CHECK 增加 'upstream_qfq'。
-- 幂等：DO 块按 pg_constraint 检查当前定义；已包含 upstream_qfq 时不动作。
-- 回滚（须与代码版本配套：旧代码/旧口径不写 upstream_qfq 行；先清/替换这些行）： 
--   ALTER TABLE stock_minute60_qfq DROP CONSTRAINT IF EXISTS stock_minute60_qfq_value_origin;
--   ALTER TABLE stock_minute60_qfq ADD CONSTRAINT stock_minute60_qfq_value_origin
--       CHECK (value_origin IN ('raw_identity', 'local_reanchor'));
DO $$
DECLARE
    chk_name text;
BEGIN
    SELECT c.conname INTO chk_name
    FROM pg_constraint c
    JOIN pg_class t ON t.oid = c.conrelid
    JOIN pg_namespace n ON n.oid = t.relnamespace
    WHERE c.contype = 'c' AND t.relname = 'stock_minute60_qfq' AND n.nspname = 'public'
      AND pg_get_constraintdef(c.oid) LIKE '%value_origin%'
      AND pg_get_constraintdef(c.oid) NOT LIKE '%upstream_qfq%';
    IF chk_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE stock_minute60_qfq DROP CONSTRAINT %I', chk_name);
        EXECUTE 'ALTER TABLE stock_minute60_qfq ADD CONSTRAINT stock_minute60_qfq_value_origin
            CHECK (value_origin IN (''upstream_qfq'', ''raw_identity'', ''local_reanchor''))';
    END IF;
END $$;
