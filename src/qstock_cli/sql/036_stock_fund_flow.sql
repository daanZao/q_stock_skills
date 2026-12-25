-- 个股主力资金流当日截面（issue #442 / T8，ADR 0037，决策 #423）。
-- 唯一来源：妙想 mx-data 固定窄池采集命令 `qstock-scheduler mx-flow` 与
-- `close` 非核心 section `mx_flow`（经 MxClient + MxQuota，`mx-data` 计数）。
-- 业务键 `(trade_date, stock_code)`：
-- - `trade_date` = A 股采集日 `yyyymmdd`（只落当日截面；`trade_date == 采集日` 为硬校验，
--   不开放历史 `--date` / p4 历史回读）。
-- - `main_net_inflow_wan` / `super_large_net_inflow_wan`：主力净流入与超大单净流入，
--   单位**万元**（rawTable 上游元 ÷10000；`.HK`/`.US` 等实体剔除，其 `unitName` 不可信）。
-- - `as_of_ts`：上游实时块分钟戳（如 `2026-12-24 15:29`，按 Asia/Shanghai 解析为
--   `timestamptz`），须 `>= 当日 15:00:00` 且日期为当日；作为时间归属证据。
-- - `reason`：触发规则词表按固定顺序以逗号连接：
--   `new_in`、`new_in_streak`、`vol_surge`、`gain_top5`、`loss_top5`。
-- - `fetched_at`：成功落库时间（同日重跑 upsert 覆盖刷新）。
-- 幂等：CREATE TABLE/INDEX IF NOT EXISTS，重复执行不重复迁移。
-- 回滚：DROP TABLE IF EXISTS stock_fund_flow;
CREATE TABLE IF NOT EXISTS stock_fund_flow (
    trade_date                    text NOT NULL,   -- yyyymmdd（= 采集日）
    stock_code                    text NOT NULL,   -- 6 位 A 股代码
    main_net_inflow_wan           numeric(20,4),   -- 主力净流入（万元）
    super_large_net_inflow_wan    numeric(20,4),   -- 超大单净流入（万元）
    as_of_ts                      timestamptz NOT NULL, -- 实时块分钟戳（>= 当日 15:00）
    reason                        text NOT NULL,   -- 触发规则（固定顺序逗号连接）
    fetched_at                    timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (trade_date, stock_code)
);
CREATE INDEX IF NOT EXISTS idx_stock_fund_flow_date_reason
    ON stock_fund_flow (trade_date, reason);
