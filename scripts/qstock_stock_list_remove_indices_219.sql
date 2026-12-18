-- #219：清理 baostock 清单映射缺陷误写入的 399xxx 指数代码。
-- 仅限生产 qstock_prod；应针对本次历史缺陷一次性执行，不是常规采集写入路径。
-- 历史手册：docs/research/2026-12-12-qfq-production-cutover-219.md。
BEGIN;

DO $$
BEGIN
    IF current_database() <> 'qstock_prod' THEN
        RAISE EXCEPTION '仅允许 qstock_prod，当前库: %', current_database();
    END IF;
END
$$;

DELETE FROM stock_list
 WHERE stock_code LIKE '399%'
   AND source = 'baostock';

COMMIT;
