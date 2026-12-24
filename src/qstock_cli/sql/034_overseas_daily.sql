-- 海外收盘锚点 `overseas_daily`（issue #436，Spec #431 T5，ADR 0038）。
-- 原始事实（仅正式收盘、不复权），业务键 `(instrument_code, trade_date)`：
--   - `instrument_code` 为固定 23 只白名单规范大写代码（4 指数 SOX/IXIC/SPX/HXC
--     + 1 ETF IWM + 18 个股 NVDA/TSM/ANT/MU/SPCX/AAPL/TSLA/AMD/AVGO/AMZN/META/
--     SNDK/GOOGL/MSFT/WMT/NFLX/CRWV/PLTR）；上游特定符号（`.sox`/`gb_$hxc`/
--     `gb_inx` 等）只在适配层映射，不入业务键。
--   - `trade_date` = 美股（America/New_York）实际交易日 `yyyymmdd`，由上游自证
--     （报价 `f25` / 日 K `d`），禁止用 A 股交易日或「A 股日 −1 自然日」推算。
--   - `open/high/low/close/pre_close`：保留上游原币价格（股票/ETF 现货为美元原值、
--     指数为点位），不复权、不换算人民币；报价 4 位小数、日 K 2 位小数。
--   - `change_percent`：官方涨跌幅（百分点，仅 `fetch_method='quote'` 时由 `f2` 填）。
--   - `volume`：股（ADR 0008）；指数行恒 NULL（上游 0/与快照不一致，不落 0 冒充成交）；
--     ETF/个股上游 0/缺失 → NULL。
--   - `amount`：**万美元**（上游美元成交额 ÷10000；遵循 ADR 0006 的万元单位，币种
--     仍为 USD、不换算人民币）；指数行恒 NULL；0/缺失 → NULL。
--   - `quote_time`：报价行上游实际收盘美东时间（`f25` 按 America/New_York 解析后转
--     UTC 存 timestamptz；兼容提前收盘如 13:00 ET）；日 K 回补行恒 NULL。
--   - `pre_close`/`change_percent`/`quote_time`：只在 `fetch_method='quote'` 行填写；
--     `fetch_method='daily_k'` 历史回补行**必须 NULL**，禁止用相邻不复权收盘硬算
--     （拆股日会产生假跌幅）。
--   - `source`：唯一自动源新浪（`sina`；腾讯只作显式人工对拍、妙想不进自动链）。
--   - `fetch_method`：`quote`（批量报价）/`daily_k`（日 K 回补）；upsert 允许
--     `daily_k → quote` 补齐升级，禁止 `quote → daily_k` 降级（repository 层保护）。
-- 约束：PK `(instrument_code, trade_date)`；`asset_type ∈ ('index','etf','stock')`；
-- `fetch_method ∈ ('quote','daily_k')`；`fetch_method='daily_k'` 时官方报价三列必须
-- 为 NULL；索引 `trade_date`。
-- 幂等：CREATE TABLE/INDEX IF NOT EXISTS，重复执行不重复迁移。
-- 回滚（删表会丢数据，先按备份/还原工件保存）：DROP TABLE IF EXISTS overseas_daily;
CREATE TABLE IF NOT EXISTS overseas_daily (
    instrument_code  text NOT NULL,
    asset_type       text NOT NULL,
    trade_date       text NOT NULL,
    open             numeric(18,6),
    high             numeric(18,6),
    low              numeric(18,6),
    close            numeric(18,6),
    pre_close        numeric(18,6),
    change_percent   numeric(12,4),
    volume           bigint,
    amount           numeric(24,4),
    quote_time       timestamptz,
    source           text NOT NULL DEFAULT 'sina',
    fetch_method     text NOT NULL,
    fetched_at       timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (instrument_code, trade_date),
    CONSTRAINT overseas_daily_asset_type CHECK (
        asset_type IN ('index', 'etf', 'stock')
    ),
    CONSTRAINT overseas_daily_fetch_method CHECK (
        fetch_method IN ('quote', 'daily_k')
    ),
    CONSTRAINT overseas_daily_daily_k_null CHECK (
        fetch_method = 'quote'
        OR (pre_close IS NULL AND change_percent IS NULL AND quote_time IS NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_overseas_daily_trade_date
    ON overseas_daily (trade_date);
