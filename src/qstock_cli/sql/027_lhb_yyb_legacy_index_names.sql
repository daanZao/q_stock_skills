-- 龙虎榜营业部两表的旧索引名清理（issue #283）：
-- `qstock_prod` 现库保留改名前的 `idx_lhb_yyb_capital_date` / `idx_lhb_yyb_most_date`，
-- 而迁移真源（007_lhb.sql）、空库快照（scripts/qstock_schema.sql）与 RC1 基线条目的
-- 名字是 `idx_lhb_yyb_capital_fetch_date` / `idx_lhb_yyb_most_fetch_date`，导致
-- 「空库建出的库 ≠ prod 的 schema 快照」。两库列/约束一致，差异只在索引名。
-- 处置：幂等收口到迁移真源的名字——旧名存在时，若真源名不存在则改名为真源名，
-- 若真源名已在（ensure_schema 每轮都会按 007 先建出真源名）则丢弃旧名这一重复索引。
-- 新库 / 已收口的库为 no-op；不改任何数据行。
DO $$
DECLARE
    legacy text;
    target text;
    legacy_exists boolean;
    target_exists boolean;
BEGIN
    FOREACH legacy IN ARRAY ARRAY['idx_lhb_yyb_capital_date', 'idx_lhb_yyb_most_date'] LOOP
        target := replace(legacy, '_date', '_fetch_date');
        SELECT EXISTS (
            SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'i' AND c.relname = legacy
        ) INTO legacy_exists;
        IF legacy_exists THEN
            SELECT EXISTS (
                SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind = 'i' AND c.relname = target
            ) INTO target_exists;
            IF target_exists THEN
                EXECUTE format('DROP INDEX public.%I', legacy);
            ELSE
                EXECUTE format('ALTER INDEX public.%I RENAME TO %I', legacy, target);
            END IF;
        END IF;
    END LOOP;
END $$;
