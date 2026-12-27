-- qstock active schema for empty PostgreSQL databases.
-- Baseline: 0.1.0rc1
-- Generated from qstock_cli.sql migrations; regenerate with scripts/qstock_schema.py.
-- Run once against an empty database. Data, roles, grants, and upgrades are excluded.

BEGIN;
SET LOCAL search_path = public;

CREATE TABLE public.abnormal_monitor (
    id bigint NOT NULL,
    thscode text,
    stock_name text,
    monitor_start_date text NOT NULL,
    end_date text,
    monitor_type integer NOT NULL,
    monitor_label text,
    source text DEFAULT 'fuyao'::text NOT NULL,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.abnormal_monitor_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.abnormal_monitor_id_seq OWNED BY public.abnormal_monitor.id;
CREATE TABLE public.auction_opportunity (
    id bigint NOT NULL,
    trade_date text NOT NULL,
    thscode text NOT NULL,
    ticker text,
    name text,
    warn_type text NOT NULL,
    warn_name text,
    warn_timestamp bigint NOT NULL,
    bid_price real,
    bid_change_ratio real,
    bid_amount double precision,
    previous_amount double precision,
    bid_volume bigint,
    previous_volume bigint,
    explain text,
    grade text,
    related_block text,
    source text DEFAULT 'fuyao'::text NOT NULL,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.auction_opportunity_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.auction_opportunity_id_seq OWNED BY public.auction_opportunity.id;
CREATE TABLE public.auction_snapshot (
    trade_date text NOT NULL,
    thscode text NOT NULL,
    ticker text,
    name text,
    auction_price real,
    auction_pct real,
    auction_volume bigint,
    auction_amount double precision,
    auction_unmatched double precision,
    auction_turnover_pct real,
    auction_yesterday_ratio_pct real,
    auction_volume_ratio real,
    pre_close_price real,
    open_price real,
    last_price real,
    float_market_cap double precision,
    source text DEFAULT 'fuyao'::text NOT NULL,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE public.balance_sheet (
    id bigint NOT NULL,
    thscode text NOT NULL,
    report_period text NOT NULL,
    report_type text NOT NULL,
    fiscal_year integer,
    fiscal_period text,
    period_end_ms bigint,
    report_date_ms bigint,
    currency text,
    assets_total double precision,
    total_current_assets double precision,
    non_current_nets_total double precision,
    cash double precision,
    accounts_receivable double precision,
    total_debt double precision,
    holder_equity_total double precision,
    source text DEFAULT 'fuyao'::text NOT NULL,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.balance_sheet_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.balance_sheet_id_seq OWNED BY public.balance_sheet.id;
CREATE TABLE public.cash_flow_statement (
    id bigint NOT NULL,
    thscode text NOT NULL,
    report_period text NOT NULL,
    report_type text NOT NULL,
    fiscal_year integer,
    fiscal_period text,
    period_end_ms bigint,
    report_date_ms bigint,
    currency text,
    act_cash_flow_net double precision,
    invest_cash_flow_net double precision,
    financing_cash_flow_net double precision,
    pay_fixed_assets_etc_cash double precision,
    pay_dividends_profits_interest_cash double precision,
    cash_equivalents_net_addition double precision,
    source text DEFAULT 'fuyao'::text NOT NULL,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.cash_flow_statement_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.cash_flow_statement_id_seq OWNED BY public.cash_flow_statement.id;
CREATE TABLE public.collection_log (
    id bigint NOT NULL,
    trade_date character(8) NOT NULL,
    section text NOT NULL,
    status text NOT NULL,
    source text,
    rows integer,
    error_kind text,
    detail text,
    started_at timestamp with time zone,
    finished_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT collection_log_status_check CHECK ((status = ANY (ARRAY['ok'::text, 'empty'::text, 'error'::text, 'planned_absent'::text])))
);
CREATE SEQUENCE public.collection_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.collection_log_id_seq OWNED BY public.collection_log.id;
CREATE TABLE public.conclusions (
    id bigint NOT NULL,
    subject_type text NOT NULL,
    subject_code text NOT NULL,
    trade_date text NOT NULL,
    conclusion_type text NOT NULL,
    payload jsonb NOT NULL,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    updated_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.conclusions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.conclusions_id_seq OWNED BY public.conclusions.id;
CREATE TABLE public.consensus_forecast (
    stock_code text NOT NULL,
    as_of_date text NOT NULL,
    target_fiscal_year integer NOT NULL,
    net_profit_forecast_wan numeric(20,4),
    yoy_pct numeric(12,4),
    fetched_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    query_version text NOT NULL
);
CREATE TABLE public.hot_pool (
    id bigint NOT NULL,
    snap_date text NOT NULL,
    list_type text NOT NULL,
    stock_code text NOT NULL,
    stock_name text,
    rank integer,
    heat text,
    rank_change integer,
    rank_trend text,
    snap_ts bigint,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.hot_pool_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.hot_pool_id_seq OWNED BY public.hot_pool.id;
CREATE TABLE public.income_statement (
    id bigint NOT NULL,
    thscode text NOT NULL,
    report_period text NOT NULL,
    report_type text NOT NULL,
    fiscal_year integer,
    fiscal_period text,
    period_end_ms bigint,
    report_date_ms bigint,
    currency text,
    operating_income double precision,
    operating_costs double precision,
    operating_expenses double precision,
    sales_fee double precision,
    manage_fee double precision,
    research_and_development_expenses double precision,
    operating_profit double precision,
    interest_expenses double precision,
    profit_total double precision,
    income_tax_expense double precision,
    net_profit double precision,
    parent_holder_net_profit double precision,
    basic_eps double precision,
    source text DEFAULT 'fuyao'::text NOT NULL,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.income_statement_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.income_statement_id_seq OWNED BY public.income_statement.id;
CREATE TABLE public.index_daily (
    id bigint NOT NULL,
    index_code text NOT NULL,
    trade_date text NOT NULL,
    open real,
    high real,
    low real,
    close real,
    volume bigint,
    amount double precision,
    amplitude real,
    change_percent real,
    change_amount real,
    turnover_rate real,
    source text,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    updated_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.index_daily_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.index_daily_id_seq OWNED BY public.index_daily.id;
CREATE TABLE public.index_minute60 (
    index_code text NOT NULL,
    trade_date text NOT NULL,
    bar_time text NOT NULL,
    open double precision,
    high double precision,
    low double precision,
    close double precision,
    volume bigint,
    amount double precision,
    source text NOT NULL,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE TABLE public.ipo_calendar (
    id bigint NOT NULL,
    market text NOT NULL,
    thscode text NOT NULL,
    ticker text,
    name text,
    subscription_code text,
    subscription_date text NOT NULL,
    listing_date text,
    issue_price numeric,
    status text,
    source text DEFAULT 'fuyao'::text NOT NULL,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.ipo_calendar_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.ipo_calendar_id_seq OWNED BY public.ipo_calendar.id;
CREATE TABLE public.lhb_basic (
    id bigint NOT NULL,
    trade_date text NOT NULL,
    stock_code text NOT NULL,
    stock_name text,
    close_price real,
    change_percent real,
    turnover_rate real,
    lhb_reason text DEFAULT ''::text NOT NULL,
    net_buy_amount real,
    buy_amount real,
    sell_amount real,
    total_amount real,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.lhb_basic_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.lhb_basic_id_seq OWNED BY public.lhb_basic.id;
CREATE TABLE public.lhb_stock_detail (
    id bigint NOT NULL,
    lhb_basic_id integer NOT NULL,
    trade_date text NOT NULL,
    stock_code text NOT NULL,
    seat_name text,
    seat_code text,
    seat_type text,
    amount real,
    buy_amount real,
    sell_amount real,
    net_buy_amount real,
    amount_percent real,
    buy_count_3m integer,
    sell_count_3m integer,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.lhb_stock_detail_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.lhb_stock_detail_id_seq OWNED BY public.lhb_stock_detail.id;
CREATE TABLE public.lhb_stock_statistic (
    id bigint NOT NULL,
    trade_date text NOT NULL,
    stock_code text NOT NULL,
    stock_name text,
    appear_count_3m integer,
    buy_amount_3m real,
    sell_amount_3m real,
    net_buy_3m real,
    buy_seat_count integer,
    sell_seat_count integer,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    updated_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.lhb_stock_statistic_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.lhb_stock_statistic_id_seq OWNED BY public.lhb_stock_statistic.id;
CREATE TABLE public.lhb_yyb_capital (
    id bigint NOT NULL,
    trade_date text NOT NULL,
    fetch_date text NOT NULL,
    rank integer,
    seat_name text NOT NULL,
    total_amount real,
    buy_amount real,
    sell_amount real,
    net_buy_amount real,
    avg_amount_per_trade real,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.lhb_yyb_capital_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.lhb_yyb_capital_id_seq OWNED BY public.lhb_yyb_capital.id;
CREATE TABLE public.lhb_yyb_most (
    id bigint NOT NULL,
    trade_date text NOT NULL,
    fetch_date text NOT NULL,
    rank integer,
    seat_name text NOT NULL,
    appear_count integer,
    buy_amount real,
    buy_count integer,
    sell_amount real,
    sell_count integer,
    net_buy_amount real,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.lhb_yyb_most_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.lhb_yyb_most_id_seq OWNED BY public.lhb_yyb_most.id;
CREATE TABLE public.market_boards (
    id bigint NOT NULL,
    trade_date text NOT NULL,
    board_type text NOT NULL,
    board_code text,
    board_name text NOT NULL,
    latest_price real,
    change_percent real,
    change_amount real,
    volume bigint,
    amount real,
    amplitude real,
    high real,
    low real,
    open real,
    pre_close real,
    volume_ratio real,
    stock_count integer,
    leading_stock text,
    leading_change real,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    source text
);
CREATE SEQUENCE public.market_boards_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.market_boards_id_seq OWNED BY public.market_boards.id;
CREATE TABLE public.market_indices (
    id bigint NOT NULL,
    trade_date text NOT NULL,
    index_code text NOT NULL,
    index_name text NOT NULL,
    latest_price real,
    change_percent real,
    change_amount real,
    volume bigint,
    amount real,
    amplitude real,
    high real,
    low real,
    open real,
    pre_close real,
    volume_ratio real,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.market_indices_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.market_indices_id_seq OWNED BY public.market_indices.id;
CREATE TABLE public.market_snapshot (
    id bigint NOT NULL,
    trade_date text NOT NULL,
    stock_code text NOT NULL,
    stock_name text,
    latest_price real,
    change_percent real,
    change_amount real,
    amplitude real,
    high real,
    low real,
    open real,
    pre_close real,
    volume_ratio real,
    turnover_rate real,
    pe_ratio real,
    pb_ratio real,
    volume bigint,
    amount double precision,
    market_cap double precision,
    float_cap double precision,
    source text,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.market_snapshot_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.market_snapshot_id_seq OWNED BY public.market_snapshot.id;
CREATE TABLE public.news_items (
    id bigint NOT NULL,
    news_code text NOT NULL,
    subject_type text NOT NULL,
    subject_code text NOT NULL,
    information_type text NOT NULL,
    title text NOT NULL,
    content text NOT NULL,
    publish_time timestamp with time zone NOT NULL,
    source text,
    url text,
    author text,
    ins_name text,
    rating text,
    raw jsonb NOT NULL,
    fetched_at timestamp with time zone DEFAULT now()
);
CREATE SEQUENCE public.news_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.news_items_id_seq OWNED BY public.news_items.id;
CREATE TABLE public.overseas_daily (
    instrument_code text NOT NULL,
    asset_type text NOT NULL,
    trade_date text NOT NULL,
    open numeric(18,6),
    high numeric(18,6),
    low numeric(18,6),
    close numeric(18,6),
    pre_close numeric(18,6),
    change_percent numeric(12,4),
    volume bigint,
    amount numeric(24,4),
    quote_time timestamp with time zone,
    source text DEFAULT 'sina'::text NOT NULL,
    fetch_method text NOT NULL,
    fetched_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT overseas_daily_asset_type CHECK ((asset_type = ANY (ARRAY['index'::text, 'etf'::text, 'stock'::text]))),
    CONSTRAINT overseas_daily_daily_k_null CHECK (((fetch_method = 'quote'::text) OR ((pre_close IS NULL) AND (change_percent IS NULL) AND (quote_time IS NULL)))),
    CONSTRAINT overseas_daily_fetch_method CHECK ((fetch_method = ANY (ARRAY['quote'::text, 'daily_k'::text])))
);
CREATE TABLE public.qfq_backfill_commit (
    run_id text NOT NULL,
    stock_code text NOT NULL,
    target_hash text NOT NULL,
    pre_hash text,
    window_start text,
    window_end text,
    rows integer NOT NULL,
    first_date text NOT NULL,
    last_date text NOT NULL,
    anchor_date text,
    committed_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    frequency text DEFAULT 'd'::text NOT NULL,
    CONSTRAINT qfq_backfill_commit_frequency CHECK ((frequency = ANY (ARRAY['d'::text, 'w'::text, '60'::text])))
);
CREATE TABLE public.stock_daily_qfq (
    stock_code text NOT NULL,
    trade_date text NOT NULL,
    open numeric(30,10),
    high numeric(30,10),
    low numeric(30,10),
    close numeric(30,10),
    preclose numeric(30,10),
    volume bigint,
    amount double precision,
    adjustflag smallint DEFAULT 2 NOT NULL,
    turnover_rate double precision,
    tradestatus smallint,
    change_percent double precision,
    is_st smallint,
    source text NOT NULL,
    value_origin text NOT NULL,
    qfq_anchor_date text,
    adjustment_status text,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT stock_daily_qfq_adjustflag CHECK ((adjustflag = ANY (ARRAY[2, 3]))),
    CONSTRAINT stock_daily_qfq_adjustment_status CHECK (((adjustment_status IS NULL) OR (adjustment_status = ANY (ARRAY['factor_unverified'::text, 'reanchor_pending'::text])))),
    CONSTRAINT stock_daily_qfq_value_origin CHECK ((value_origin = ANY (ARRAY['upstream_qfq'::text, 'raw_identity'::text, 'local_reanchor'::text])))
);
CREATE TABLE public.stock_daily_raw (
    stock_code text NOT NULL,
    trade_date text NOT NULL,
    open double precision,
    high double precision,
    low double precision,
    close double precision,
    preclose double precision,
    volume bigint,
    amount double precision,
    amplitude double precision,
    change_percent double precision,
    change_amount double precision,
    turnover_rate double precision,
    tradestatus smallint,
    source text NOT NULL,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE TABLE public.stock_fund_flow (
    trade_date text NOT NULL,
    stock_code text NOT NULL,
    main_net_inflow_wan numeric(20,4),
    super_large_net_inflow_wan numeric(20,4),
    as_of_ts timestamp with time zone NOT NULL,
    reason text NOT NULL,
    fetched_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE TABLE public.stock_list (
    stock_code text NOT NULL,
    stock_name text NOT NULL,
    source text,
    updated_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE public.stock_minute60_qfq (
    stock_code text NOT NULL,
    trade_date text NOT NULL,
    bar_time text NOT NULL,
    open numeric(30,10),
    high numeric(30,10),
    low numeric(30,10),
    close numeric(30,10),
    preclose numeric(30,10),
    volume bigint,
    amount double precision,
    adjustflag smallint DEFAULT 2 NOT NULL,
    turnover_rate double precision,
    change_percent double precision,
    tradestatus smallint,
    is_st smallint,
    source text NOT NULL,
    value_origin text NOT NULL,
    qfq_anchor_date text,
    adjustment_status text,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT stock_minute60_qfq_adjustflag CHECK ((adjustflag = ANY (ARRAY[2, 3]))),
    CONSTRAINT stock_minute60_qfq_adjustment_status CHECK (((adjustment_status IS NULL) OR (adjustment_status = ANY (ARRAY['factor_unverified'::text, 'reanchor_pending'::text])))),
    CONSTRAINT stock_minute60_qfq_value_origin CHECK ((value_origin = ANY (ARRAY['upstream_qfq'::text, 'raw_identity'::text, 'local_reanchor'::text])))
);
CREATE TABLE public.stock_minute60_raw (
    stock_code text NOT NULL,
    trade_date text NOT NULL,
    bar_time text NOT NULL,
    open double precision,
    high double precision,
    low double precision,
    close double precision,
    preclose double precision,
    volume bigint,
    amount double precision,
    turnover_rate double precision,
    change_percent double precision,
    tradestatus smallint,
    is_st smallint,
    source text NOT NULL,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE TABLE public.stock_notice (
    id bigint NOT NULL,
    thscode text NOT NULL,
    seq text NOT NULL,
    guid text,
    title text,
    notice_date text,
    publish_time timestamp with time zone,
    publish_ts double precision,
    pc_url text,
    type text,
    note_type text,
    source text DEFAULT 'fuyao'::text NOT NULL,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE public.stock_notice_cursor (
    thscode text NOT NULL,
    watermark_ts double precision,
    last_ctime text,
    last_status text,
    last_rows integer,
    last_fetched_at timestamp with time zone DEFAULT now() NOT NULL
);
CREATE SEQUENCE public.stock_notice_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.stock_notice_id_seq OWNED BY public.stock_notice.id;
CREATE TABLE public.stock_notice_pool (
    id bigint NOT NULL,
    pool_date text NOT NULL,
    stock_code text NOT NULL,
    thscode text NOT NULL,
    sources text NOT NULL,
    amount_rank integer,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.stock_notice_pool_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.stock_notice_pool_id_seq OWNED BY public.stock_notice_pool.id;
CREATE TABLE public.stock_qfq_event (
    stock_code text NOT NULL,
    ex_date text NOT NULL,
    fore_latest numeric NOT NULL,
    event_factor numeric NOT NULL,
    source text NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT stock_qfq_event_factor_positive CHECK ((event_factor > (0)::numeric)),
    CONSTRAINT stock_qfq_event_fore_latest_positive CHECK ((fore_latest > (0)::numeric))
);
CREATE TABLE public.stock_weekly_qfq (
    stock_code text NOT NULL,
    trade_date text NOT NULL,
    open numeric(30,10),
    high numeric(30,10),
    low numeric(30,10),
    close numeric(30,10),
    preclose numeric(30,10),
    volume bigint,
    amount double precision,
    adjustflag smallint DEFAULT 2 NOT NULL,
    turnover_rate double precision,
    change_percent double precision,
    tradestatus smallint,
    is_st smallint,
    source text NOT NULL,
    value_origin text NOT NULL,
    qfq_anchor_date text,
    adjustment_status text,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT stock_weekly_qfq_adjustflag CHECK ((adjustflag = ANY (ARRAY[2, 3]))),
    CONSTRAINT stock_weekly_qfq_adjustment_status CHECK (((adjustment_status IS NULL) OR (adjustment_status = ANY (ARRAY['factor_unverified'::text, 'reanchor_pending'::text])))),
    CONSTRAINT stock_weekly_qfq_value_origin CHECK ((value_origin = ANY (ARRAY['local_derived'::text, 'upstream_weekly'::text])))
);
CREATE TABLE public.strong_stocks (
    id bigint NOT NULL,
    trade_date text NOT NULL,
    stock_code text NOT NULL,
    stock_name text,
    latest_price real,
    change_percent real,
    volume bigint,
    amount real,
    turnover_rate real,
    market_cap real,
    consecutive_boards integer,
    industry text,
    reason text,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE SEQUENCE public.strong_stocks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.strong_stocks_id_seq OWNED BY public.strong_stocks.id;
CREATE TABLE public.sw_board_valuation (
    trade_date text NOT NULL,
    board_code text NOT NULL,
    board_name text NOT NULL,
    level smallint NOT NULL,
    close_index real,
    turnover_rate real,
    pe_ratio real,
    pb_ratio real,
    float_cap real,
    dividend_yield real,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT sw_board_valuation_level_check CHECK ((level = ANY (ARRAY[1, 2])))
);
CREATE TABLE public.sw_industry_class (
    source_system text DEFAULT 'sw'::text NOT NULL,
    stock_code text NOT NULL,
    board_code character(6) NOT NULL,
    effective_date date NOT NULL,
    updated_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE public.sw_industry_meta (
    industry_code character(6) NOT NULL,
    name text NOT NULL,
    level smallint NOT NULL,
    CONSTRAINT sw_industry_meta_level_check CHECK ((level = ANY (ARRAY[1, 2, 3])))
);
CREATE TABLE public.zt_pool (
    id bigint NOT NULL,
    trade_date text NOT NULL,
    pool_type text NOT NULL,
    stock_code text NOT NULL,
    stock_name text,
    latest_price real,
    change_percent real,
    zt_price real,
    volume bigint,
    amount real,
    limit_up_time text,
    limit_up_type text,
    consecutive_boards integer,
    industry text,
    dt_price real,
    zb_info text,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    sealed_amount real,
    reason_type text,
    is_st boolean,
    is_new boolean,
    max_sealed_amount real,
    turnover_rate real,
    continue_day_text text,
    last_limit_time text
);
CREATE SEQUENCE public.zt_pool_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;
ALTER SEQUENCE public.zt_pool_id_seq OWNED BY public.zt_pool.id;
ALTER TABLE ONLY public.abnormal_monitor ALTER COLUMN id SET DEFAULT nextval('public.abnormal_monitor_id_seq'::regclass);
ALTER TABLE ONLY public.auction_opportunity ALTER COLUMN id SET DEFAULT nextval('public.auction_opportunity_id_seq'::regclass);
ALTER TABLE ONLY public.balance_sheet ALTER COLUMN id SET DEFAULT nextval('public.balance_sheet_id_seq'::regclass);
ALTER TABLE ONLY public.cash_flow_statement ALTER COLUMN id SET DEFAULT nextval('public.cash_flow_statement_id_seq'::regclass);
ALTER TABLE ONLY public.collection_log ALTER COLUMN id SET DEFAULT nextval('public.collection_log_id_seq'::regclass);
ALTER TABLE ONLY public.conclusions ALTER COLUMN id SET DEFAULT nextval('public.conclusions_id_seq'::regclass);
ALTER TABLE ONLY public.hot_pool ALTER COLUMN id SET DEFAULT nextval('public.hot_pool_id_seq'::regclass);
ALTER TABLE ONLY public.income_statement ALTER COLUMN id SET DEFAULT nextval('public.income_statement_id_seq'::regclass);
ALTER TABLE ONLY public.index_daily ALTER COLUMN id SET DEFAULT nextval('public.index_daily_id_seq'::regclass);
ALTER TABLE ONLY public.ipo_calendar ALTER COLUMN id SET DEFAULT nextval('public.ipo_calendar_id_seq'::regclass);
ALTER TABLE ONLY public.lhb_basic ALTER COLUMN id SET DEFAULT nextval('public.lhb_basic_id_seq'::regclass);
ALTER TABLE ONLY public.lhb_stock_detail ALTER COLUMN id SET DEFAULT nextval('public.lhb_stock_detail_id_seq'::regclass);
ALTER TABLE ONLY public.lhb_stock_statistic ALTER COLUMN id SET DEFAULT nextval('public.lhb_stock_statistic_id_seq'::regclass);
ALTER TABLE ONLY public.lhb_yyb_capital ALTER COLUMN id SET DEFAULT nextval('public.lhb_yyb_capital_id_seq'::regclass);
ALTER TABLE ONLY public.lhb_yyb_most ALTER COLUMN id SET DEFAULT nextval('public.lhb_yyb_most_id_seq'::regclass);
ALTER TABLE ONLY public.market_boards ALTER COLUMN id SET DEFAULT nextval('public.market_boards_id_seq'::regclass);
ALTER TABLE ONLY public.market_indices ALTER COLUMN id SET DEFAULT nextval('public.market_indices_id_seq'::regclass);
ALTER TABLE ONLY public.market_snapshot ALTER COLUMN id SET DEFAULT nextval('public.market_snapshot_id_seq'::regclass);
ALTER TABLE ONLY public.news_items ALTER COLUMN id SET DEFAULT nextval('public.news_items_id_seq'::regclass);
ALTER TABLE ONLY public.stock_notice ALTER COLUMN id SET DEFAULT nextval('public.stock_notice_id_seq'::regclass);
ALTER TABLE ONLY public.stock_notice_pool ALTER COLUMN id SET DEFAULT nextval('public.stock_notice_pool_id_seq'::regclass);
ALTER TABLE ONLY public.strong_stocks ALTER COLUMN id SET DEFAULT nextval('public.strong_stocks_id_seq'::regclass);
ALTER TABLE ONLY public.zt_pool ALTER COLUMN id SET DEFAULT nextval('public.zt_pool_id_seq'::regclass);
ALTER TABLE ONLY public.abnormal_monitor
    ADD CONSTRAINT abnormal_monitor_key UNIQUE (thscode, monitor_start_date, monitor_type);
ALTER TABLE ONLY public.abnormal_monitor
    ADD CONSTRAINT abnormal_monitor_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.auction_opportunity
    ADD CONSTRAINT auction_opportunity_key UNIQUE (trade_date, thscode, warn_type, warn_timestamp);
ALTER TABLE ONLY public.auction_opportunity
    ADD CONSTRAINT auction_opportunity_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.auction_snapshot
    ADD CONSTRAINT auction_snapshot_pkey PRIMARY KEY (trade_date, thscode);
ALTER TABLE ONLY public.balance_sheet
    ADD CONSTRAINT balance_sheet_code_period_type_key UNIQUE (thscode, report_period, report_type);
ALTER TABLE ONLY public.balance_sheet
    ADD CONSTRAINT balance_sheet_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.cash_flow_statement
    ADD CONSTRAINT cash_flow_statement_code_period_type_key UNIQUE (thscode, report_period, report_type);
ALTER TABLE ONLY public.cash_flow_statement
    ADD CONSTRAINT cash_flow_statement_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.collection_log
    ADD CONSTRAINT collection_log_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.conclusions
    ADD CONSTRAINT conclusions_business_key UNIQUE (subject_type, subject_code, trade_date, conclusion_type);
ALTER TABLE ONLY public.conclusions
    ADD CONSTRAINT conclusions_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.consensus_forecast
    ADD CONSTRAINT consensus_forecast_pkey PRIMARY KEY (stock_code, as_of_date, target_fiscal_year);
ALTER TABLE ONLY public.hot_pool
    ADD CONSTRAINT hot_pool_date_type_code_key UNIQUE (snap_date, list_type, stock_code);
ALTER TABLE ONLY public.hot_pool
    ADD CONSTRAINT hot_pool_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.income_statement
    ADD CONSTRAINT income_statement_code_period_type_key UNIQUE (thscode, report_period, report_type);
ALTER TABLE ONLY public.income_statement
    ADD CONSTRAINT income_statement_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.index_daily
    ADD CONSTRAINT index_daily_code_date_key UNIQUE (index_code, trade_date);
ALTER TABLE ONLY public.index_daily
    ADD CONSTRAINT index_daily_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.index_minute60
    ADD CONSTRAINT index_minute60_pkey PRIMARY KEY (index_code, trade_date, bar_time);
ALTER TABLE ONLY public.ipo_calendar
    ADD CONSTRAINT ipo_calendar_key UNIQUE (market, thscode, subscription_date);
ALTER TABLE ONLY public.ipo_calendar
    ADD CONSTRAINT ipo_calendar_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.lhb_basic
    ADD CONSTRAINT lhb_basic_date_code_reason_key UNIQUE (trade_date, stock_code, lhb_reason);
ALTER TABLE ONLY public.lhb_basic
    ADD CONSTRAINT lhb_basic_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.lhb_stock_detail
    ADD CONSTRAINT lhb_stock_detail_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.lhb_stock_statistic
    ADD CONSTRAINT lhb_stock_statistic_date_code_key UNIQUE (trade_date, stock_code);
ALTER TABLE ONLY public.lhb_stock_statistic
    ADD CONSTRAINT lhb_stock_statistic_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.lhb_yyb_capital
    ADD CONSTRAINT lhb_yyb_capital_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.lhb_yyb_capital
    ADD CONSTRAINT lhb_yyb_capital_trade_date_seat_key UNIQUE (trade_date, seat_name);
ALTER TABLE ONLY public.lhb_yyb_most
    ADD CONSTRAINT lhb_yyb_most_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.lhb_yyb_most
    ADD CONSTRAINT lhb_yyb_most_trade_date_seat_key UNIQUE (trade_date, seat_name);
ALTER TABLE ONLY public.market_boards
    ADD CONSTRAINT market_boards_date_type_name_key UNIQUE (trade_date, board_type, board_name);
ALTER TABLE ONLY public.market_boards
    ADD CONSTRAINT market_boards_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.market_indices
    ADD CONSTRAINT market_indices_date_code_key UNIQUE (trade_date, index_code);
ALTER TABLE ONLY public.market_indices
    ADD CONSTRAINT market_indices_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.market_snapshot
    ADD CONSTRAINT market_snapshot_date_code_key UNIQUE (trade_date, stock_code);
ALTER TABLE ONLY public.market_snapshot
    ADD CONSTRAINT market_snapshot_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.news_items
    ADD CONSTRAINT news_items_business_key UNIQUE (news_code, subject_type, subject_code);
ALTER TABLE ONLY public.news_items
    ADD CONSTRAINT news_items_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.overseas_daily
    ADD CONSTRAINT overseas_daily_pkey PRIMARY KEY (instrument_code, trade_date);
ALTER TABLE ONLY public.qfq_backfill_commit
    ADD CONSTRAINT qfq_backfill_commit_pkey PRIMARY KEY (run_id, stock_code, frequency);
ALTER TABLE ONLY public.stock_daily_qfq
    ADD CONSTRAINT stock_daily_qfq_pkey PRIMARY KEY (stock_code, trade_date);
ALTER TABLE ONLY public.stock_daily_raw
    ADD CONSTRAINT stock_daily_raw_pkey PRIMARY KEY (stock_code, trade_date);
ALTER TABLE ONLY public.stock_fund_flow
    ADD CONSTRAINT stock_fund_flow_pkey PRIMARY KEY (trade_date, stock_code);
ALTER TABLE ONLY public.stock_list
    ADD CONSTRAINT stock_list_pkey PRIMARY KEY (stock_code);
ALTER TABLE ONLY public.stock_minute60_qfq
    ADD CONSTRAINT stock_minute60_qfq_pkey PRIMARY KEY (stock_code, trade_date, bar_time);
ALTER TABLE ONLY public.stock_minute60_raw
    ADD CONSTRAINT stock_minute60_raw_pkey PRIMARY KEY (stock_code, trade_date, bar_time);
ALTER TABLE ONLY public.stock_notice
    ADD CONSTRAINT stock_notice_business_key UNIQUE (thscode, seq);
ALTER TABLE ONLY public.stock_notice_cursor
    ADD CONSTRAINT stock_notice_cursor_pkey PRIMARY KEY (thscode);
ALTER TABLE ONLY public.stock_notice
    ADD CONSTRAINT stock_notice_guid_key UNIQUE (guid);
ALTER TABLE ONLY public.stock_notice
    ADD CONSTRAINT stock_notice_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.stock_notice_pool
    ADD CONSTRAINT stock_notice_pool_date_code_key UNIQUE (pool_date, stock_code);
ALTER TABLE ONLY public.stock_notice_pool
    ADD CONSTRAINT stock_notice_pool_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.stock_qfq_event
    ADD CONSTRAINT stock_qfq_event_pkey PRIMARY KEY (stock_code, ex_date);
ALTER TABLE ONLY public.stock_weekly_qfq
    ADD CONSTRAINT stock_weekly_qfq_pkey PRIMARY KEY (stock_code, trade_date);
ALTER TABLE ONLY public.strong_stocks
    ADD CONSTRAINT strong_stocks_date_code_key UNIQUE (trade_date, stock_code);
ALTER TABLE ONLY public.strong_stocks
    ADD CONSTRAINT strong_stocks_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.sw_board_valuation
    ADD CONSTRAINT sw_board_valuation_date_code_key UNIQUE (trade_date, board_code);
ALTER TABLE ONLY public.sw_industry_class
    ADD CONSTRAINT sw_industry_class_pkey PRIMARY KEY (source_system, stock_code, board_code, effective_date);
ALTER TABLE ONLY public.sw_industry_meta
    ADD CONSTRAINT sw_industry_meta_pkey PRIMARY KEY (industry_code);
ALTER TABLE ONLY public.zt_pool
    ADD CONSTRAINT zt_pool_date_type_code_key UNIQUE (trade_date, pool_type, stock_code);
ALTER TABLE ONLY public.zt_pool
    ADD CONSTRAINT zt_pool_pkey PRIMARY KEY (id);
CREATE INDEX idx_abnormal_monitor_end ON public.abnormal_monitor USING btree (end_date);
CREATE INDEX idx_abnormal_monitor_start ON public.abnormal_monitor USING btree (monitor_start_date);
CREATE INDEX idx_abnormal_monitor_thscode ON public.abnormal_monitor USING btree (thscode);
CREATE INDEX idx_auction_opportunity_thscode ON public.auction_opportunity USING btree (thscode);
CREATE INDEX idx_auction_opportunity_warn_type ON public.auction_opportunity USING btree (warn_type);
CREATE INDEX idx_auction_snapshot_ticker ON public.auction_snapshot USING btree (ticker);
CREATE INDEX idx_balance_sheet_code ON public.balance_sheet USING btree (thscode);
CREATE INDEX idx_balance_sheet_period ON public.balance_sheet USING btree (report_period);
CREATE INDEX idx_cash_flow_statement_code ON public.cash_flow_statement USING btree (thscode);
CREATE INDEX idx_cash_flow_statement_period ON public.cash_flow_statement USING btree (report_period);
CREATE INDEX idx_collection_log_date ON public.collection_log USING btree (trade_date);
CREATE INDEX idx_collection_log_section ON public.collection_log USING btree (section, trade_date);
CREATE INDEX idx_collection_log_status ON public.collection_log USING btree (status);
CREATE INDEX idx_conclusions_date ON public.conclusions USING btree (trade_date);
CREATE INDEX idx_conclusions_subject ON public.conclusions USING btree (subject_type, subject_code);
CREATE INDEX idx_conclusions_type ON public.conclusions USING btree (conclusion_type);
CREATE INDEX idx_consensus_forecast_asof_code ON public.consensus_forecast USING btree (as_of_date, stock_code);
CREATE INDEX idx_hot_pool_code ON public.hot_pool USING btree (stock_code);
CREATE INDEX idx_hot_pool_date ON public.hot_pool USING btree (snap_date);
CREATE INDEX idx_hot_pool_type ON public.hot_pool USING btree (list_type);
CREATE INDEX idx_income_statement_code ON public.income_statement USING btree (thscode);
CREATE INDEX idx_income_statement_period ON public.income_statement USING btree (report_period);
CREATE INDEX idx_index_daily_code ON public.index_daily USING btree (index_code);
CREATE INDEX idx_index_daily_date ON public.index_daily USING btree (trade_date);
CREATE INDEX idx_index_minute60_date ON public.index_minute60 USING btree (trade_date);
CREATE INDEX idx_ipo_calendar_listing_date ON public.ipo_calendar USING btree (listing_date);
CREATE INDEX idx_ipo_calendar_subscription_date ON public.ipo_calendar USING btree (subscription_date);
CREATE INDEX idx_ipo_calendar_ticker ON public.ipo_calendar USING btree (ticker);
CREATE INDEX idx_lhb_basic_code ON public.lhb_basic USING btree (stock_code);
CREATE INDEX idx_lhb_basic_date ON public.lhb_basic USING btree (trade_date);
CREATE INDEX idx_lhb_detail_basic ON public.lhb_stock_detail USING btree (lhb_basic_id);
CREATE INDEX idx_lhb_detail_date ON public.lhb_stock_detail USING btree (trade_date);
CREATE INDEX idx_lhb_detail_seat ON public.lhb_stock_detail USING btree (seat_name);
CREATE INDEX idx_lhb_statistic_code ON public.lhb_stock_statistic USING btree (stock_code);
CREATE INDEX idx_lhb_statistic_date ON public.lhb_stock_statistic USING btree (trade_date);
CREATE INDEX idx_lhb_yyb_capital_fetch_date ON public.lhb_yyb_capital USING btree (fetch_date);
CREATE INDEX idx_lhb_yyb_capital_seat ON public.lhb_yyb_capital USING btree (seat_name);
CREATE INDEX idx_lhb_yyb_capital_trade_date ON public.lhb_yyb_capital USING btree (trade_date);
CREATE INDEX idx_lhb_yyb_most_fetch_date ON public.lhb_yyb_most USING btree (fetch_date);
CREATE INDEX idx_lhb_yyb_most_seat ON public.lhb_yyb_most USING btree (seat_name);
CREATE INDEX idx_lhb_yyb_most_trade_date ON public.lhb_yyb_most USING btree (trade_date);
CREATE INDEX idx_market_boards_date ON public.market_boards USING btree (trade_date);
CREATE INDEX idx_market_boards_name ON public.market_boards USING btree (board_name);
CREATE INDEX idx_market_boards_type ON public.market_boards USING btree (board_type);
CREATE INDEX idx_market_indices_code ON public.market_indices USING btree (index_code);
CREATE INDEX idx_market_indices_date ON public.market_indices USING btree (trade_date);
CREATE INDEX idx_market_snapshot_code ON public.market_snapshot USING btree (stock_code);
CREATE INDEX idx_market_snapshot_date ON public.market_snapshot USING btree (trade_date);
CREATE INDEX idx_news_items_publish_time ON public.news_items USING btree (publish_time);
CREATE INDEX idx_news_items_subject ON public.news_items USING btree (subject_type, subject_code);
CREATE INDEX idx_overseas_daily_trade_date ON public.overseas_daily USING btree (trade_date);
CREATE INDEX idx_qfq_backfill_commit_stock ON public.qfq_backfill_commit USING btree (stock_code);
CREATE INDEX idx_stock_daily_qfq_date ON public.stock_daily_qfq USING btree (trade_date);
CREATE INDEX idx_stock_daily_raw_date ON public.stock_daily_raw USING btree (trade_date);
CREATE INDEX idx_stock_fund_flow_date_reason ON public.stock_fund_flow USING btree (trade_date, reason);
CREATE INDEX idx_stock_minute60_qfq_date ON public.stock_minute60_qfq USING btree (trade_date);
CREATE INDEX idx_stock_minute60_raw_date ON public.stock_minute60_raw USING btree (trade_date);
CREATE INDEX idx_stock_notice_date ON public.stock_notice USING btree (notice_date);
CREATE INDEX idx_stock_notice_pool_code ON public.stock_notice_pool USING btree (stock_code);
CREATE INDEX idx_stock_notice_pool_date ON public.stock_notice_pool USING btree (pool_date);
CREATE INDEX idx_stock_notice_publish ON public.stock_notice USING btree (thscode, publish_ts DESC);
CREATE INDEX idx_stock_notice_thscode ON public.stock_notice USING btree (thscode);
CREATE INDEX idx_stock_weekly_qfq_date ON public.stock_weekly_qfq USING btree (trade_date);
CREATE INDEX idx_strong_stocks_code ON public.strong_stocks USING btree (stock_code);
CREATE INDEX idx_strong_stocks_date ON public.strong_stocks USING btree (trade_date);
CREATE INDEX idx_sw_board_valuation_code ON public.sw_board_valuation USING btree (board_code);
CREATE INDEX idx_sw_board_valuation_date ON public.sw_board_valuation USING btree (trade_date);
CREATE INDEX idx_zt_pool_code ON public.zt_pool USING btree (stock_code);
CREATE INDEX idx_zt_pool_date ON public.zt_pool USING btree (trade_date);
CREATE INDEX idx_zt_pool_type ON public.zt_pool USING btree (pool_type);
ALTER TABLE ONLY public.lhb_stock_detail
    ADD CONSTRAINT lhb_stock_detail_lhb_basic_id_fkey FOREIGN KEY (lhb_basic_id) REFERENCES public.lhb_basic(id) ON DELETE CASCADE;

COMMIT;
