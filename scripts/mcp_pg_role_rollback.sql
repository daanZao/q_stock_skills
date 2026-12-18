-- #237 MCP 受限角色回滚工件：撤销 qstock_mcp 在目标库的全部显式权限并设为 NOLOGIN。
-- 幂等；不执行 DROP OWNED / DROP ROLE，不改动 PUBLIC 共享 ACL 或其他数据库的对象权限。
-- NOLOGIN 是 cluster 级角色属性，会影响该角色在所有数据库的登录。
-- 执行前须设置会话参数 qstock.expected_database=当前目标库名（见 docs/mcp-pg-role.md）。
BEGIN;

DO $$
DECLARE
    expected_database text := current_setting('qstock.expected_database', true);
    target_role text := 'qstock_mcp';
    target_oid oid;
    r record;
BEGIN
    IF expected_database IS NULL
       OR btrim(expected_database) = ''
       OR current_database() <> expected_database THEN
        RAISE EXCEPTION
            '目标库与 qstock.expected_database 不符（当前：%，期望：%），拒绝执行 MCP 受限角色回滚',
            current_database(),
            coalesce(nullif(btrim(expected_database), ''), '<未设置>');
    END IF;

    SELECT oid INTO target_oid FROM pg_roles WHERE rolname = target_role;
    IF target_oid IS NULL THEN
        RAISE NOTICE '角色 % 不存在，跳过回滚', target_role;
        RETURN;
    END IF;

    EXECUTE format(
        'REVOKE ALL PRIVILEGES ON DATABASE %I FROM %I',
        current_database(), target_role
    );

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

    FOR r IN
        SELECT n.nspname, c.relname, c.relkind
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname NOT LIKE 'pg\_%' ESCAPE '\'
          AND n.nspname <> 'information_schema'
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

    EXECUTE format('ALTER ROLE %I WITH NOLOGIN', target_role);
END $$;

COMMIT;
