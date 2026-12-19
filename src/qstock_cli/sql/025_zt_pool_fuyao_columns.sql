-- zt_pool 增加同花顺官方 fuyao 三池接口的剩余 6 列（issue #270，上游接入 #269/#271，
-- 决策依据：ADR 0024 决策 4 与 Consequences；2026-12-19 用户决策「以同花顺源为基准，
-- 把接口字段都落到现有表」；ADR 0024 决策 4 列出其中 5 列，本迁移按用户决策补齐
-- 第 6 列 last_limit_time）：
--   is_st              是否 ST（zt 上游 is_st 原值布尔；dt/zb 无源 → NULL）
--   is_new             是否新股（zt 上游 is_new 原值布尔；dt/zb 无源 → NULL）
--   max_sealed_amount  峰值封单额（万元，ADR 0006；zt max_seal_money 为元，换算在
--                      适配器映射层 ÷10000；dt/zb 无源 → NULL）
--   turnover_rate      换手率（百分数原值直传；dt/zb 上游 turnover_ratio_pct；
--                      zt 接口没有换手率字段 → NULL）
--   continue_day_text  连板描述文本（zt 上游 continue_day_text，如 "首板"/"5天4板"；
--                      dt/zb 无源 → NULL）
--   last_limit_time    末次封板/跌停时间（库内 HHMMSS，适配层由上游 HH:MM 规范化；
--                      dt 上游 last_limit_time、zb 上游 last_seal_time（实测返回、
--                      官方字段表未列，待官方确认）；zt 接口只有单一 limit_up_time，
--                      无此字段 → NULL）
-- 无源有界：`is_st`/`is_new`/`max_sealed_amount`/`continue_day_text` 只有涨停池（zt）
-- 有源，`turnover_rate` 只有跌停/炸板池（dt/zb）有源，`last_limit_time` 只有跌停/
-- 炸板池（dt/zb）有源；无源一律 NULL 不伪造（ADR 0024 决策 8 同口径）。
-- 新库建表见 005（不改基线，现役约定即基线 + 幂等迁移文件）；本文件承担现库迁移：
-- ADD COLUMN IF NOT EXISTS 幂等，重复执行不重复迁移。
-- 回滚：ALTER TABLE zt_pool DROP COLUMN IF EXISTS is_st;
--       ALTER TABLE zt_pool DROP COLUMN IF EXISTS is_new;
--       ALTER TABLE zt_pool DROP COLUMN IF EXISTS max_sealed_amount;
--       ALTER TABLE zt_pool DROP COLUMN IF EXISTS turnover_rate;
--       ALTER TABLE zt_pool DROP COLUMN IF EXISTS continue_day_text;
--       ALTER TABLE zt_pool DROP COLUMN IF EXISTS last_limit_time;
--       （回滚须与代码版本配套：`ZT_POOL_FIELDS` 含新列时旧代码写库会因列缺失报错）
-- 承载：写 fetch_board_snapshot(zt_pool 段，fuyao 源) 及 direct-restore；
-- 读 query_board_data / direct-export（`ZT_POOL_FIELDS` 字段白名单自动覆盖）。
ALTER TABLE zt_pool ADD COLUMN IF NOT EXISTS is_st boolean;
ALTER TABLE zt_pool ADD COLUMN IF NOT EXISTS is_new boolean;
ALTER TABLE zt_pool ADD COLUMN IF NOT EXISTS max_sealed_amount real;
ALTER TABLE zt_pool ADD COLUMN IF NOT EXISTS turnover_rate real;
ALTER TABLE zt_pool ADD COLUMN IF NOT EXISTS continue_day_text text;
ALTER TABLE zt_pool ADD COLUMN IF NOT EXISTS last_limit_time text;
