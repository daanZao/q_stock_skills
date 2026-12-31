-- #500 外部只读角色 vibe_qstock_ro 授权工件：仅白名单 public 表 SELECT，供 Vibe-Trading 回测只读消费。
-- 仅由具备创建角色权限的管理员/超户手动执行；不含明文密码，密码由操作者用 psql \password 单独设置。
-- 执行前须设置会话参数 qstock.expected_database=当前目标库名（见 docs/vibe-qstock-read-contract.md）。
-- 幂等；不修改 PUBLIC 共享 ACL 或默认权限；不触碰非 public schema（vibe 视图由 Vibe 侧自行授权）。
BEGIN;

CREATE TEMP TABLE vibe_qstock_ro_whitelist (
    table_name text PRIMARY KEY
) ON COMMIT DROP;
INSERT INTO vibe_qstock_ro_whitelist (table_name) VALUES
    ('stock_daily_qfq'),
    ('stock_daily_raw'),
    ('stock_weekly_qfq'),
    ('stock_minute60_raw'),
    ('stock_minute60_qfq'),
    ('index_daily'),
    ('index_minute60'),
    ('market_boards'),
    ('sw_board_valuation'),
    ('stock_list'),
    ('sw_industry_class'),
    ('sw_industry_meta'),
    ('collection_log'),
    ('qfq_backfill_commit');

DO $$
DECLARE
    expected_database text := current_setting('qstock.expected_database', true);
    target_role text := 'vibe_qstock_ro';
    target_oid oid;
    memberships text;
    owned_objects text;
    default_acl_exposure text;
    rec record;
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
            '检测到默认权限向 PUBLIC 或 % 授予表/序列权限（%），拒绝执行；请管理员先单独撤销对应默认权限设置后重试',
            target_role, default_acl_exposure;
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

    FOR rec IN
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
            rec.attname, rec.attname, rec.attname, rec.attname,
            rec.relname, target_role
        );
    END LOOP;
END $$;

DO $$
DECLARE
    target_role text := 'vibe_qstock_ro';
    t text;
BEGIN
    FOR t IN SELECT table_name FROM vibe_qstock_ro_whitelist ORDER BY table_name LOOP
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
    whitelist text[];
    exposure text;
BEGIN
    SELECT array_agg(table_name) INTO whitelist FROM vibe_qstock_ro_whitelist;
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

    WITH col_privs(priv) AS (
        VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')
    )
    SELECT string_agg(
        format('public.%I.%I:%s', c.relname, a.attname, p.priv),
        ', ' ORDER BY c.relname, a.attname, p.priv
    )
    INTO exposure
    FROM pg_attribute a
    JOIN pg_class c ON c.oid = a.attrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    CROSS JOIN col_privs p
    WHERE n.nspname = 'public'
      AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
      AND a.attnum > 0
      AND NOT a.attisdropped
      AND has_column_privilege(target_role, c.oid, a.attnum, p.priv)
      AND NOT (p.priv = 'SELECT' AND c.relname = ANY(whitelist));
    IF exposure IS NOT NULL THEN
        RAISE EXCEPTION
            'vibe_qstock_ro 存在超出白名单的有效列权限（%），拒绝执行；PUBLIC ACL 需由管理员单独处理',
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
