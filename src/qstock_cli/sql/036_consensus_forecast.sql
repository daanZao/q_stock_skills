-- 机构一致预期落库（issue #442 / T8，ADR 0037，决策 #423）。
-- 唯一来源：妙想 mx-data 固定窄池采集命令 `qstock-scheduler mx-consensus` 与
-- `close` 非核心 section `mx_consensus`（经 MxClient + MxQuota，`mx-data` 计数）。
-- 业务键 `(stock_code, as_of_date, target_fiscal_year)`：
-- - `as_of_date` = 上游日度 `headName` 中 `<= 采集日（Asia/Shanghai 自然日）` 的最大日期 `yyyymmdd`；
--   未来日前向填充点过滤（2026-12-25 探针实测存在未来日期形态，落库前硬过滤）。
-- - `target_fiscal_year` 由「as_of 所在自然年 = FY1、FY2=+1、FY3=+2」滚动规则推断
--   （yoy 恒等式 + 本地年报量级互校推断，**待官方确认**；现行固定模板 mx-consensus-v1
--   落 FY1/FY2 两个预测年度）。
-- - `net_profit_forecast_wan`：预测归属母公司净利润，单位**万元**（rawTable 上游元 ÷10000；
--   `table` 展示串不取值，只在适配层用于单位证据）。
-- - `yoy_pct`：同比增速**百分数值原值**（如 103.3844 表示 103.3844%；不除以 100）。
-- - `fetched_at`：仅成功落库的抓取时间；TTL 14 自然日只认此列（同一 as_of 重采 upsert
--   覆盖并刷新 fetched_at；不同 as_of 逐日向前积累，不做历史 PIT 回填）。
-- - `query_version`：固定问句模板版本（当前 `mx-consensus-v1`）。
-- 幂等：CREATE TABLE/INDEX IF NOT EXISTS，重复执行不重复迁移。
-- 回滚：DROP TABLE IF EXISTS consensus_forecast;
CREATE TABLE IF NOT EXISTS consensus_forecast (
    stock_code             text NOT NULL,          -- 6 位 A 股代码
    as_of_date             text NOT NULL,          -- yyyymmdd（headName <= 采集日最大值）
    target_fiscal_year     integer NOT NULL,       -- 预测年度（FY 映射推断，待官方确认）
    net_profit_forecast_wan numeric(20,4),         -- 预测净利润（万元，元 ÷10000）
    yoy_pct                numeric(12,4),          -- 同比增速（百分数值原值）
    fetched_at             timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    query_version          text NOT NULL,          -- 固定问句模板版本
    PRIMARY KEY (stock_code, as_of_date, target_fiscal_year)
);
CREATE INDEX IF NOT EXISTS idx_consensus_forecast_asof_code
    ON consensus_forecast (as_of_date, stock_code);
