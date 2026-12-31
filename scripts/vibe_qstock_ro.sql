-- #500 外部只读角色 vibe_qstock_ro 授权工件：仅白名单 public 表 SELECT，供 Vibe-Trading 回测只读消费。
-- 仅由具备创建角色权限的管理员/超户手动执行；不含明文密码，密码由操作者用 psql \password 单独设置。
-- 执行前须设置会话参数 qstock.expected_database=当前目标库名（见 docs/vibe-qstock-read-contract.md）。
-- 幂等；不修改 PUBLIC 共享 ACL 或默认权限；不触碰非 public schema（vibe 视图由 Vibe 侧自行授权）。
BEGIN;

DO $$
DECLARE
    expected_database text := current_setting('qstock.expected_database', true);
    target_role text := 'vibe_qstock_ro';
    target_oid oid;
    r record;
BEGIN
    IF expected_database IS NULL
       OR btrim(expected_database) = ''
       OR current_database() <> expected_database THEN
        RAISE EXCEPTION
            '目标库与 qstock.expected_database 不符（当前：%，期望：%），拒绝执行外部只读角色授权',
            current_database(),
            coalesce(nullif(btrim(expected_database), ''), '<未设置>');
    END IF;

    SELECT oid INTO target_oid FROM pg_roles WHERE rolname = target_role;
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

    EXECUTE format(
        'REVOKE ALL PRIVILEGES ON DATABASE %I FROM %I',
        current_database(), target_role
    );
    EXECUTE format(
        'GRANT CONNECT ON DATABASE %I TO %I',
        current_database(), target_role
    );

    REVOKE ALL PRIVILEGES ON SCHEMA public FROM vibe_qstock_ro;
    GRANT USAGE ON SCHEMA public TO vibe_qstock_ro;
    REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM vibe_qstock_ro;
    REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM vibe_qstock_ro;

    FOR r IN
        SELECT c.relname, a.attname
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
          AND a.attnum > 0
          AND NOT a.attisdropped
          AND a.attacl IS NOT NULL
    LOOP
        EXECUTE format(
            'REVOKE SELECT (%I), INSERT (%I), UPDATE (%I), REFERENCES (%I)'
            ' ON TABLE public.%I FROM %I',
            r.attname, r.attname, r.attname, r.attname,
            r.relname, target_role
        );
    END LOOP;
END $$;

DO $$
DECLARE
    target_role text := 'vibe_qstock_ro';
    whitelist text[] := ARRAY[
        'stock_daily_qfq',
        'stock_daily_raw',
        'stock_weekly_qfq',
        'stock_minute60_raw',
        'stock_minute60_qfq',
        'index_daily',
        'index_minute60',
        'market_boards',
        'sw_board_valuation',
        'stock_list',
        'sw_industry_class',
        'sw_industry_meta',
        'collection_log',
        'qfq_backfill_commit'
    ];
    t text;
BEGIN
    FOREACH t IN ARRAY whitelist LOOP
        IF to_regclass(format('public.%I', t)) IS NULL THEN
            RAISE NOTICE '跳过不存在的白名单表 public.%', t;
        ELSE
            EXECUTE format(
                'GRANT SELECT ON TABLE public.%I TO %I', t, target_role
            );
        END IF;
    END LOOP;
END $$;

-- 最终有效权限自检：PUBLIC 共享 ACL 或额外授权使角色超出白名单时整事务回滚。
DO $$
DECLARE
    target_role text := 'vibe_qstock_ro';
    whitelist text[] := ARRAY[
        'stock_daily_qfq',
        'stock_daily_raw',
        'stock_weekly_qfq',
        'stock_minute60_raw',
        'stock_minute60_qfq',
        'index_daily',
        'index_minute60',
        'market_boards',
        'sw_board_valuation',
        'stock_list',
        'sw_industry_class',
        'sw_industry_meta',
        'collection_log',
        'qfq_backfill_commit'
    ];
    exposure text;
BEGIN
    IF has_schema_privilege(target_role, 'public', 'CREATE') THEN
        RAISE EXCEPTION 'vibe_qstock_ro 对 public schema 具有 CREATE 权限，拒绝执行；PUBLIC ACL 需由管理员单独处理';
    END IF;
    IF has_database_privilege(target_role, current_database(), 'CREATE') THEN
        RAISE EXCEPTION 'vibe_qstock_ro 通过 PUBLIC ACL 或其他途径获得数据库 CREATE 权限，拒绝执行；PUBLIC ACL 需由管理员单独处理';
    END IF;

    WITH privs(priv) AS (
        VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
               ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')
        UNION ALL
        SELECT 'MAINTAIN'
        WHERE current_setting('server_version_num')::int >= 170000
    )
    SELECT string_agg(
        format('public.%I:%s', c.relname, p.priv),
        ', ' ORDER BY c.relname, p.priv
    )
    INTO exposure
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    CROSS JOIN privs p
    WHERE n.nspname = 'public'
      AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
      AND has_table_privilege(target_role, c.oid, p.priv)
      AND NOT (p.priv = 'SELECT' AND c.relname = ANY(whitelist));
    IF exposure IS NOT NULL THEN
        RAISE EXCEPTION
            'vibe_qstock_ro 存在超出白名单的有效表权限（%），拒绝执行；PUBLIC ACL 需由管理员单独处理',
            exposure;
    END IF;

    SELECT string_agg(format('public.%I:%s', c.relname, p.priv), ', ' ORDER BY c.relname, p.priv)
    INTO exposure
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    CROSS JOIN unnest(ARRAY['USAGE', 'SELECT', 'UPDATE']) AS p(priv)
    WHERE n.nspname = 'public'
      AND c.relkind = 'S'
      AND has_sequence_privilege(target_role, c.oid, p.priv);
    IF exposure IS NOT NULL THEN
        RAISE EXCEPTION
            'vibe_qstock_ro 存在 public 序列权限（%），拒绝执行；PUBLIC ACL 需由管理员单独处理',
            exposure;
    END IF;
END $$;

COMMIT;
