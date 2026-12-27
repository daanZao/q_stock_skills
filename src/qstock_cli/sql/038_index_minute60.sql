-- 指数 60 分钟线事实表（issue #445 / T11，Spec #431 §3.4/§4.3，ADR 0039）。
-- 唯一写链：`qstock-scheduler index --frequency 60` 与 `close` 非核心 section
-- `index_minute60`；源优先级 Sina → Tencent（Eastmoney 末选待验证，不启用）。
-- 业务键 `(index_code, trade_date, bar_time)`：
-- - `index_code`：`qstock_core.domain.indices.MAJOR_INDICES` 9 大指数白名单；
-- - `trade_date`：`bar_time` 前 8 位派生（yyyymmdd）；
-- - `bar_time`：规范 17 位 `YYYYMMDDHHMMSSsss`（bar 收盘时刻 10:30/11:30/14:00/15:00；
--   Sina/Tencent 原始时刻映射补零，非上游原串逐字拷贝）；
-- - OHLC 为指数点位原值（不复权；无 qfq/pending/停牌豁免字段）；
-- - `volume` 单位股（Sina 原生股；Tencent 手×100）；`amount` 单位万元
--   （Sina 元÷10000；Tencent 无 amount 字段 → NULL，`source='tencent'` 时允许并披露）；
-- - `source`：实际源 `sina` / `tencent`（回退显式留痕，不静默换源）。
-- 窗口：20260101 起；每交易日恒 4 根标准时刻（无停牌豁免）。
-- 幂等：CREATE TABLE/INDEX IF NOT EXISTS。
-- 回滚：DROP TABLE IF EXISTS index_minute60;（先备份；本表不属 qfq 重置范围）
CREATE TABLE IF NOT EXISTS index_minute60 (
    index_code      text NOT NULL,
    trade_date      text NOT NULL,
    bar_time        text NOT NULL,
    open            double precision,
    high            double precision,
    low             double precision,
    close           double precision,
    volume          bigint,
    amount          double precision,
    source          text NOT NULL,
    updated_at      timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (index_code, trade_date, bar_time)
);

CREATE INDEX IF NOT EXISTS idx_index_minute60_date
    ON index_minute60 (trade_date);
