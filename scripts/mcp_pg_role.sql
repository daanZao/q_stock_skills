-- #237 MCP 受限角色授权工件：固定角色 qstock_mcp，只读市场表，仅 news_items/conclusions 可写。
-- 仅由操作者针对明确目标库执行；不含密码，密码由操作者用 psql \password qstock_mcp 单独设置。
-- 执行前须设置会话参数 qstock.expected_database=当前目标库名（见 docs/mcp-pg-role.md）。
-- 保守设计：本脚本不修改任何 PUBLIC 共享 ACL 或默认权限；若 PUBLIC/默认权限导致目标角色获得
-- 白名单外有效权限，或默认权限向 PUBLIC/qstock_mcp 授予表/序列权限，则在事务内报错回滚。
BEGIN;

DO $$
DECLARE
    expected_database text := current_setting('qstock.expected_database', true);
    target_role text := 'qstock_mcp';
    target_oid oid;
    required_tables text[] := ARRAY[
        'auction_snapshot',
        'auction_opportunity',
        'stock_daily_qfq',
        'stock_weekly_qfq',
        'overseas_daily',
        'stock_minute60_qfq',
        'index_minute60',
        'qfq_backfill_commit',
        'index_daily',
        'market_snapshot',
        'market_indices',
        'market_boards',
        'sw_board_valuation',
        'zt_pool',
        'hot_pool',
        'ipo_calendar',
        'income_statement',
        'balance_sheet',
        'cash_flow_statement',
        'strong_stocks',
        'lhb_basic',
        'lhb_stock_detail',
        'lhb_stock_statistic',
        'lhb_yyb_capital',
        'lhb_yyb_most',
        'sw_industry_class',
        'sw_industry_meta',
        'collection_log',
        'news_items',
        'conclusions',
        'stock_daily_raw',
        'stock_qfq_event',
        'stock_list',
        'abnormal_monitor',
        'stock_notice',
        'stock_notice_cursor',
        'stock_notice_pool',
        'consensus_forecast',
        'stock_fund_flow'
    ];
    required_sequences text[] := ARRAY[
        'news_items_id_seq',
        'conclusions_id_seq'
    ];
    missing_objects text;
    owned_objects text;
    memberships text;
    default_acl_exposure text;
BEGIN
    IF expected_database IS NULL
       OR btrim(expected_database) = ''
       OR current_database() <> expected_database THEN
        RAISE EXCEPTION
            '目标库与 qstock.expected_database 不符（当前：%，期望：%），拒绝执行 MCP 受限角色授权',
            current_database(),
            coalesce(nullif(btrim(expected_database), ''), '<未设置>');
    END IF;

    SELECT string_agg(t, ', ' ORDER BY t) INTO missing_objects
    FROM unnest(required_tables) AS t
    WHERE NOT EXISTS (
        SELECT 1
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relname = t
          AND c.relkind IN ('r', 'p')
    );
    IF missing_objects IS NOT NULL THEN
        RAISE EXCEPTION 'public schema 缺少现役表: %，拒绝授权', missing_objects;
    END IF;

    SELECT string_agg(s, ', ' ORDER BY s) INTO missing_objects
    FROM unnest(required_sequences) AS s
    WHERE NOT EXISTS (
        SELECT 1
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relname = s
          AND c.relkind = 'S'
    );
    IF missing_objects IS NOT NULL THEN
        RAISE EXCEPTION 'public schema 缺少序列: %，拒绝授权', missing_objects;
    END IF;

    SELECT oid INTO target_oid FROM pg_roles WHERE rolname = target_role;

    IF target_oid IS NOT NULL THEN
        SELECT string_agg(r.rolname, ', ' ORDER BY r.rolname) INTO memberships
        FROM pg_auth_members m
        JOIN pg_roles r ON r.oid = m.roleid
        WHERE m.member = target_oid;
        IF memberships IS NOT NULL THEN
            RAISE EXCEPTION
                '目标角色 % 存在角色成员关系（%），须先由管理员撤销后再执行',
                target_role, memberships;
        END IF;

        SELECT string_agg(item, ', ' ORDER BY item) INTO owned_objects
        FROM (
            SELECT format(
                '%s:%s:%s:%s',
                d.dbid, d.classid::regclass, d.objid, d.objsubid
            ) AS item
            FROM pg_shdepend d
            WHERE d.refclassid = 'pg_authid'::regclass
              AND d.refobjid = target_oid
              AND d.deptype = 'o'
            ORDER BY d.dbid, d.classid::regclass::text, d.objid, d.objsubid
            LIMIT 20
        ) owned;
        IF owned_objects IS NOT NULL THEN
            RAISE EXCEPTION
                '目标角色 % 拥有对象（%），须先转移所有权后再执行',
                target_role, owned_objects;
        END IF;
    END IF;

    SELECT string_agg(item, ', ' ORDER BY item) INTO default_acl_exposure
    FROM (
        SELECT format(
            '%s:%s:%s->%s:%s',
            d.defaclrole::regrole,
            CASE WHEN d.defaclnamespace = 0 THEN '<all-schemas>'
                 ELSE d.defaclnamespace::regnamespace::text END,
            d.defaclobjtype,
            CASE WHEN e.grantee = 0 THEN 'PUBLIC'
                 ELSE e.grantee::regrole::text END,
            e.privilege_type
        ) AS item
        FROM pg_default_acl d
        CROSS JOIN LATERAL aclexplode(d.defaclacl) e
        WHERE d.defaclobjtype IN ('r', 'S')
          AND (
              e.grantee = 0
              OR (target_oid IS NOT NULL AND e.grantee = target_oid)
          )
    ) acl_items;
    IF default_acl_exposure IS NOT NULL THEN
        RAISE EXCEPTION
            '检测到默认权限向 PUBLIC 或 qstock_mcp 授予表/序列权限（%），拒绝执行；请管理员先单独撤销对应默认权限设置后重试',
            default_acl_exposure;
    END IF;

    IF target_oid IS NULL THEN
        EXECUTE format(
            'CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE'
            ' NOREPLICATION NOBYPASSRLS NOINHERIT',
            target_role
        );
    ELSE
        EXECUTE format(
            'ALTER ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE'
            ' NOREPLICATION NOBYPASSRLS NOINHERIT',
            target_role
        );
    END IF;
END $$;

DO $$
DECLARE
    target_role text := 'qstock_mcp';
    r record;
BEGIN
    -- 数据库级显式权限先全部撤销，再仅授予 CONNECT；不改动 PUBLIC 的共享 ACL。
    EXECUTE format(
        'REVOKE ALL PRIVILEGES ON DATABASE %I FROM %I',
        current_database(), target_role
    );
    EXECUTE format(
        'GRANT CONNECT ON DATABASE %I TO %I',
        current_database(), target_role
    );

    -- 撤销目标角色在所有非系统 schema 上的显式权限；public 单独走白名单。
    FOR r IN
        SELECT nspname
        FROM pg_namespace
        WHERE nspname NOT LIKE 'pg\_%' ESCAPE '\'
          AND nspname <> 'information_schema'
    LOOP
        EXECUTE format(
            'REVOKE ALL PRIVILEGES ON SCHEMA %I FROM %I',
            r.nspname, target_role
        );
    END LOOP;

    -- 仅撤销目标角色的显式表/序列权限；PUBLIC 共享 ACL 不在本脚本修改范围。
    REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM qstock_mcp;
    REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM qstock_mcp;

    FOR r IN
        SELECT n.nspname, c.relname, c.relkind
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname NOT LIKE 'pg\_%' ESCAPE '\'
          AND n.nspname <> 'information_schema'
          AND n.nspname <> 'public'
          AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
    LOOP
        IF r.relkind = 'S' THEN
            EXECUTE format(
                'REVOKE ALL PRIVILEGES ON SEQUENCE %I.%I FROM %I',
                r.nspname, r.relname, target_role
            );
        ELSE
            EXECUTE format(
                'REVOKE ALL PRIVILEGES ON TABLE %I.%I FROM %I',
                r.nspname, r.relname, target_role
            );
        END IF;
    END LOOP;

    -- 表级 REVOKE ALL 之外再显式收回所有非系统 schema 的列级授权。
    FOR r IN
        SELECT n.nspname, c.relname, a.attname
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname NOT LIKE 'pg\_%' ESCAPE '\'
          AND n.nspname <> 'information_schema'
          AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
          AND a.attnum > 0
          AND NOT a.attisdropped
          AND a.attacl IS NOT NULL
    LOOP
        EXECUTE format(
            'REVOKE SELECT (%I), INSERT (%I), UPDATE (%I), REFERENCES (%I)'
            ' ON TABLE %I.%I FROM %I',
            r.attname, r.attname, r.attname, r.attname,
            r.nspname, r.relname, target_role
        );
    END LOOP;
END $$;

-- public schema 仅给目标角色 USAGE；不撤销 PUBLIC 的共享 ACL。
REVOKE ALL PRIVILEGES ON SCHEMA public FROM qstock_mcp;
GRANT USAGE ON SCHEMA public TO qstock_mcp;

-- 显式白名单：34 张只读表仅 SELECT（#328 起含 auction_snapshot；#341 起含 auction_opportunity；#434 起含 stock_weekly_qfq；#440 起含 overseas_daily；#442/T8 起含 consensus_forecast、stock_fund_flow；#446/T12 起含 stock_minute60_qfq、index_minute60）。
GRANT SELECT ON TABLE
    public.auction_snapshot,
    public.auction_opportunity,
    public.stock_daily_qfq,
    public.stock_weekly_qfq,
    public.overseas_daily,
    public.qfq_backfill_commit,
    public.index_daily,
    public.market_snapshot,
    public.market_indices,
    public.market_boards,
    public.sw_board_valuation,
    public.zt_pool,
    public.hot_pool,
    public.ipo_calendar,
    public.income_statement,
    public.balance_sheet,
    public.cash_flow_statement,
    public.strong_stocks,
    public.lhb_basic,
    public.lhb_stock_detail,
    public.lhb_stock_statistic,
    public.lhb_yyb_capital,
    public.lhb_yyb_most,
    public.sw_industry_class,
    public.sw_industry_meta,
    public.collection_log,
    public.abnormal_monitor,
    public.stock_notice,
    public.stock_notice_cursor,
    public.stock_notice_pool,
    public.consensus_forecast,
    public.stock_fund_flow,
    public.stock_minute60_qfq,
    public.index_minute60
TO qstock_mcp;

-- 仅 news_items/conclusions 允许 SELECT/INSERT/UPDATE；不授予 DELETE/TRUNCATE/REFERENCES/TRIGGER。
GRANT SELECT, INSERT, UPDATE ON TABLE
    public.news_items,
    public.conclusions
TO qstock_mcp;

-- 仅这两张表的序列允许 USAGE；其余序列无权限。
GRANT USAGE ON SEQUENCE
    public.news_items_id_seq,
    public.conclusions_id_seq
TO qstock_mcp;

-- 最终有效权限自检：PUBLIC 共享 ACL 或额外授权使 qstock_mcp 超出白名单时整事务回滚。
DO $$
DECLARE
    target_role text := 'qstock_mcp';
    exposure text;
BEGIN
    SELECT string_agg(format('%I', n.nspname), ', ' ORDER BY n.nspname)
    INTO exposure
    FROM pg_namespace n
    WHERE n.nspname NOT LIKE 'pg\_%' ESCAPE '\'
      AND n.nspname <> 'information_schema'
      AND has_schema_privilege(target_role, n.oid, 'CREATE');
    IF exposure IS NOT NULL THEN
        RAISE EXCEPTION
            'qstock_mcp 对 schema 具有有效 CREATE 权限（%），拒绝执行；PUBLIC ACL 需由管理员单独处理',
            exposure;
    END IF;

    SELECT string_agg(format('%I', n.nspname), ', ' ORDER BY n.nspname)
    INTO exposure
    FROM pg_namespace n
    WHERE n.nspname NOT LIKE 'pg\_%' ESCAPE '\'
      AND n.nspname <> 'information_schema'
      AND n.nspname <> 'public'
      AND has_schema_privilege(target_role, n.oid, 'USAGE');
    IF exposure IS NOT NULL THEN
        RAISE EXCEPTION
            'qstock_mcp 对非 public schema 具有有效访问权限（%），拒绝执行；PUBLIC ACL 需由管理员单独处理',
            exposure;
    END IF;

    IF has_database_privilege(target_role, current_database(), 'CREATE') THEN
        RAISE EXCEPTION
            'qstock_mcp 通过 PUBLIC ACL 或其他途径获得数据库 CREATE 权限，拒绝执行；PUBLIC ACL 需由管理员单独处理';
    END IF;

    WITH allowed(table_name, priv) AS (
        SELECT t, 'SELECT'::text
        FROM unnest(ARRAY[
            'stock_daily_qfq', 'stock_weekly_qfq', 'overseas_daily', 'qfq_backfill_commit', 'index_daily',
            'stock_minute60_qfq', 'index_minute60',
            'market_snapshot', 'market_indices', 'market_boards',
            'sw_board_valuation', 'zt_pool', 'hot_pool', 'ipo_calendar', 'strong_stocks',
            'lhb_basic', 'income_statement', 'balance_sheet', 'cash_flow_statement',
            'auction_snapshot',
            'auction_opportunity',
            'lhb_stock_detail', 'lhb_stock_statistic', 'lhb_yyb_capital',
            'lhb_yyb_most', 'sw_industry_class', 'sw_industry_meta',
            'collection_log', 'news_items', 'conclusions', 'abnormal_monitor',
            'stock_notice', 'stock_notice_cursor', 'stock_notice_pool',
            'consensus_forecast', 'stock_fund_flow'
        ]) AS t
        UNION ALL
        SELECT t, p
        FROM unnest(ARRAY['news_items', 'conclusions']) AS t
        CROSS JOIN unnest(ARRAY['INSERT', 'UPDATE']) AS p
    ),
    privs(priv) AS (
        VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
               ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')
        UNION ALL
        SELECT 'MAINTAIN'
        WHERE current_setting('server_version_num')::int >= 170000
    )
    SELECT string_agg(
        format('%I.%I:%s', n.nspname, c.relname, p.priv),
        ', ' ORDER BY n.nspname, c.relname, p.priv
    )
    INTO exposure
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    CROSS JOIN privs p
    WHERE n.nspname NOT LIKE 'pg\_%' ESCAPE '\'
      AND n.nspname <> 'information_schema'
      AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
      AND has_table_privilege(target_role, c.oid, p.priv)
      AND NOT (
          n.nspname = 'public'
          AND EXISTS (
              SELECT 1 FROM allowed a
              WHERE a.table_name = c.relname
                AND a.priv = p.priv
          )
      );
    IF exposure IS NOT NULL THEN
        RAISE EXCEPTION
            'qstock_mcp 存在超出白名单的有效表权限（%），拒绝执行；PUBLIC ACL 需由管理员单独处理',
            exposure;
    END IF;

    WITH allowed(sequence_name, priv) AS (
        SELECT t, 'USAGE'::text
        FROM unnest(ARRAY['news_items_id_seq', 'conclusions_id_seq']) AS t
    ),
    privs(priv) AS (
        VALUES ('USAGE'), ('SELECT'), ('UPDATE')
    )
    SELECT string_agg(
        format('%I.%I:%s', n.nspname, c.relname, p.priv),
        ', ' ORDER BY n.nspname, c.relname, p.priv
    )
    INTO exposure
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    CROSS JOIN privs p
    WHERE n.nspname NOT LIKE 'pg\_%' ESCAPE '\'
      AND n.nspname <> 'information_schema'
      AND c.relkind = 'S'
      AND has_sequence_privilege(target_role, c.oid, p.priv)
      AND NOT (
          n.nspname = 'public'
          AND EXISTS (
              SELECT 1 FROM allowed a
              WHERE a.sequence_name = c.relname
                AND a.priv = p.priv
          )
      );
    IF exposure IS NOT NULL THEN
        RAISE EXCEPTION
            'qstock_mcp 存在超出白名单的有效序列权限（%），拒绝执行；PUBLIC ACL 需由管理员单独处理',
            exposure;
    END IF;

    WITH allowed(table_name, priv) AS (
        SELECT t, 'SELECT'::text
        FROM unnest(ARRAY[
            'stock_daily_qfq', 'stock_weekly_qfq', 'overseas_daily', 'qfq_backfill_commit', 'index_daily',
            'stock_minute60_qfq', 'index_minute60',
            'market_snapshot', 'market_indices', 'market_boards',
            'sw_board_valuation', 'zt_pool', 'hot_pool', 'ipo_calendar', 'strong_stocks',
            'lhb_basic', 'income_statement', 'balance_sheet', 'cash_flow_statement',
            'auction_snapshot',
            'auction_opportunity',
            'lhb_stock_detail', 'lhb_stock_statistic', 'lhb_yyb_capital',
            'lhb_yyb_most', 'sw_industry_class', 'sw_industry_meta',
            'collection_log', 'news_items', 'conclusions', 'abnormal_monitor',
            'stock_notice', 'stock_notice_cursor', 'stock_notice_pool',
            'consensus_forecast', 'stock_fund_flow'
        ]) AS t
        UNION ALL
        SELECT t, p
        FROM unnest(ARRAY['news_items', 'conclusions']) AS t
        CROSS JOIN unnest(ARRAY['INSERT', 'UPDATE']) AS p
    ),
    privs(priv) AS (
        VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')
    )
    SELECT string_agg(
        format('%I.%I.%I:%s', n.nspname, c.relname, a.attname, p.priv),
        ', ' ORDER BY n.nspname, c.relname, a.attname, p.priv
    )
    INTO exposure
    FROM pg_attribute a
    JOIN pg_class c ON c.oid = a.attrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    CROSS JOIN privs p
    WHERE n.nspname NOT LIKE 'pg\_%' ESCAPE '\'
      AND n.nspname <> 'information_schema'
      AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
      AND a.attnum > 0
      AND NOT a.attisdropped
      AND has_column_privilege(target_role, c.oid, a.attnum, p.priv)
      AND NOT (
          n.nspname = 'public'
          AND EXISTS (
              SELECT 1 FROM allowed al
              WHERE al.table_name = c.relname
                AND al.priv = p.priv
          )
      );
    IF exposure IS NOT NULL THEN
        RAISE EXCEPTION
            'qstock_mcp 存在超出白名单的有效列权限（%），拒绝执行；PUBLIC ACL 需由管理员单独处理',
            exposure;
    END IF;
END $$;

DO $$
DECLARE
    attrs record;
BEGIN
    SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
           rolreplication, rolbypassrls, rolinherit
    INTO attrs
    FROM pg_roles
    WHERE rolname = 'qstock_mcp';

    IF attrs IS NULL
       OR NOT attrs.rolcanlogin
       OR attrs.rolsuper
       OR attrs.rolcreatedb
       OR attrs.rolcreaterole
       OR attrs.rolreplication
       OR attrs.rolbypassrls
       OR attrs.rolinherit THEN
        RAISE EXCEPTION 'qstock_mcp 角色属性不符合固定受限契约，事务回滚';
    END IF;
END $$;

COMMIT;
