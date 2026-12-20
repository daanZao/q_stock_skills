-- 同花顺官方 fuyao 三大报表落库（issue #331，Spec #309 D8）：利润表 / 资产负债表 /
-- 现金流量表各一张自有事实表，可回源核对；`financials/indicators` **不落库**（O3）——
-- 24 个 `index_id` 的加权/扣非/同比基期公式文档未给，落库会被下游当成「我们的数」，
-- 指标继续只走 #312 的 `ths_financial_indicators` 透传 section。
-- 为什么三张表而不是一张表 + `statement_type` 枚举（本票定的方案）：三报表业务字段集
-- 互不相同（利润表 13 / 资产负债表 7 / 现金流量表 6），合表要 20 个稀疏可空列；三张表
-- 与上游三个端点一一对应（一个端点 ↔ 一张表 ↔ 一条台账 section 行），读「某票利润表
-- 某项」不必带 `statement_type` 谓词，失败归因天然逐表；也不引入 PostgreSQL ENUM 类型
-- （幂等迁移与回滚保持纯 `CREATE TABLE/INDEX IF NOT EXISTS`）。
-- 字段口径（**逐字照上游科目名落列，不重命名、不聚合、不换算口径**）：
-- * 业务列名 = 上游 `item[]` 字段名原样（见 docs/database-dictionary.md `4.5` 与
--   docs/financial-statements-cli.md 的逐列映射表）；
-- * 金额列（除 `basic_eps` 外的全部业务列）上游给的是**原币元**（`currency` 实测恒
--   `CNY`）→ 落库按 ADR 0006 在适配器映射层 ÷10000 转**万元**；`basic_eps` 是**元/股**
--   不是金额，**不套万元**（原值落库）；`null` = 该期未披露，保持 NULL 不补零；
-- * 元信息原值保留：`report_date_ms`（披露日）/`period_end_ms`（报告期末）是毫秒戳
--   原值（不当 `yyyymmdd` 处理、不换算），`currency` 原值，`fiscal_year`/`fiscal_period`
--   原值（`FY`/`Q1`–`Q4`）；
-- * `report_period` = `period_end_ms` 按 Asia/Shanghai 换算成的 `yyyymmdd`（业务键成员，
--   不是新口径：报告期末日）；
-- * `ticker`、`period` 不另落列（`ticker` 可由 `thscode` 回推；`period` 即 `report_type`）。
-- 业务键 `(thscode, report_period, report_type)`：`report_type` ∈ `annual`/`quarterly`
-- 是上游 `period` 入参原值（`annual` 仅 Q4/FY 的**年度累计**值，`quarterly` 是**年累计到
-- 该季**的值）——同一 `report_period` 的两个 `report_type` 是不同口径的两行，不可互换。
-- `source` 恒 `'fuyao'`（这是同花顺原始报表，没有第二个承载源）。
-- 承载：写 `qstock-scheduler financials-store`（tools_financials.fetch_financial_statements
-- → adapters/fuyao_financials_adapter.py → repository.upsert_financial_statement_rows，
-- 按业务键幂等 upsert）；台账 section = 表名（`collection_log.trade_date` 记执行时刻的
-- 上海自然日）。MCP 暂无查询面（ADR 0022 固定 13 工具）。手册
-- `docs/financial-statements-cli.md`。
-- 幂等：CREATE TABLE/INDEX IF NOT EXISTS，重复执行不重复迁移。
-- 回滚：DROP TABLE IF EXISTS income_statement, balance_sheet, cash_flow_statement;
CREATE TABLE IF NOT EXISTS income_statement (
    id                                bigserial PRIMARY KEY,
    thscode                           text NOT NULL,   -- 同花顺代码（600519.SH）
    report_period                     text NOT NULL,   -- yyyymmdd，报告期末（period_end_ms 上海日）
    report_type                       text NOT NULL,   -- annual（年度）| quarterly（年累计到该季）
    fiscal_year                       integer,         -- 上游原值
    fiscal_period                     text,            -- FY | Q1..Q4（上游原值）
    period_end_ms                     bigint,          -- 报告期末毫秒戳原值
    report_date_ms                    bigint,          -- 披露日毫秒戳原值
    currency                          text,            -- 上游原值（实测恒 CNY）
    operating_income                  double precision, -- 营业总收入（万元，ADR 0006）
    operating_costs                   double precision, -- 营业总成本（万元）
    operating_expenses                double precision, -- 营业总费用（万元）
    sales_fee                         double precision, -- 销售费用（万元）
    manage_fee                        double precision, -- 管理费用（万元）
    research_and_development_expenses double precision, -- 研发费用（万元）
    operating_profit                  double precision, -- 营业利润（万元）
    interest_expenses                 double precision, -- 利息费用（万元）
    profit_total                      double precision, -- 利润总额（万元）
    income_tax_expense                double precision, -- 所得税费用（万元）
    net_profit                        double precision, -- 净利润（万元）
    parent_holder_net_profit          double precision, -- 归母净利润（万元）
    basic_eps                         double precision, -- 基本每股收益（元/股，非金额，不套万元）
    source                            text NOT NULL DEFAULT 'fuyao',
    created_at                        timestamp DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT income_statement_code_period_type_key UNIQUE (thscode, report_period, report_type)
);
CREATE INDEX IF NOT EXISTS idx_income_statement_code ON income_statement (thscode);
CREATE INDEX IF NOT EXISTS idx_income_statement_period ON income_statement (report_period);

CREATE TABLE IF NOT EXISTS balance_sheet (
    id                      bigserial PRIMARY KEY,
    thscode                 text NOT NULL,
    report_period           text NOT NULL,
    report_type             text NOT NULL,
    fiscal_year             integer,
    fiscal_period           text,
    period_end_ms           bigint,
    report_date_ms          bigint,
    currency                text,
    assets_total            double precision,  -- 资产总计（万元）
    total_current_assets    double precision,  -- 流动资产合计（万元）
    non_current_nets_total  double precision,  -- 非流动资产合计（万元）
    cash                    double precision,  -- 货币资金（万元）
    accounts_receivable     double precision,  -- 应收账款（万元）
    total_debt              double precision,  -- 负债合计（万元）
    holder_equity_total     double precision,  -- 所有者权益合计（万元）
    source                  text NOT NULL DEFAULT 'fuyao',
    created_at              timestamp DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT balance_sheet_code_period_type_key UNIQUE (thscode, report_period, report_type)
);
CREATE INDEX IF NOT EXISTS idx_balance_sheet_code ON balance_sheet (thscode);
CREATE INDEX IF NOT EXISTS idx_balance_sheet_period ON balance_sheet (report_period);

CREATE TABLE IF NOT EXISTS cash_flow_statement (
    id                                       bigserial PRIMARY KEY,
    thscode                                  text NOT NULL,
    report_period                            text NOT NULL,
    report_type                              text NOT NULL,
    fiscal_year                              integer,
    fiscal_period                            text,
    period_end_ms                            bigint,
    report_date_ms                           bigint,
    currency                                 text,
    act_cash_flow_net                        double precision, -- 经营活动现金流量净额（万元）
    invest_cash_flow_net                     double precision, -- 投资活动现金流量净额（万元）
    financing_cash_flow_net                  double precision, -- 筹资活动现金流量净额（万元）
    pay_fixed_assets_etc_cash                double precision, -- 购建固定资产等支付的现金（万元）
    pay_dividends_profits_interest_cash      double precision, -- 分配股利/利润/偿付利息支付的现金（万元）
    cash_equivalents_net_addition            double precision, -- 现金及现金等价物净增加额（万元）
    source                                   text NOT NULL DEFAULT 'fuyao',
    created_at                               timestamp DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT cash_flow_statement_code_period_type_key UNIQUE (thscode, report_period, report_type)
);
CREATE INDEX IF NOT EXISTS idx_cash_flow_statement_code ON cash_flow_statement (thscode);
CREATE INDEX IF NOT EXISTS idx_cash_flow_statement_period ON cash_flow_statement (report_period);
