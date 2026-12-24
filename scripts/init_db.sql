-- 平台初始化：角色、数据库连接权限与目标库只读授权（可重复执行）
-- 用法（以 postgres 超级用户执行）：
--   psql -h 127.0.0.1 -U postgres -d postgres -f scripts/init_db.sql
-- 然后：
--   psql -h 127.0.0.1 -U postgres -d db_inspection -f scripts/init_inspection_db.sql
--
-- 说明：
--   * 本地 pg_hba.conf 为 trust，角色暂不设密码；部署时再 ALTER ROLE ... PASSWORD。
--   * 连接范围与设计 11.5 一致：
--       inspector_app     -> db_inspection
--       inspector_ro      -> sample_target（只读）
--       inspector_admin   -> postgres（维护库，建/删沙箱）
--       inspector_sandbox -> sandbox_*（由建沙箱流程单独授权）

\set ON_ERROR_STOP on
\encoding UTF8

-- ---------------------------------------------------------------------------
-- 1. 角色
-- ---------------------------------------------------------------------------

DO $$
DECLARE
    role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY[
        'inspector_app',
        'inspector_ro',
        'inspector_admin',
        'inspector_sandbox'
    ]
    LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('CREATE ROLE %I LOGIN', role_name);
        END IF;
        EXECUTE format('ALTER ROLE %I NOSUPERUSER NOCREATEROLE INHERIT', role_name);
    END LOOP;
END
$$;

-- 只有 admin 需要建库权限（创建/删除沙箱）
ALTER ROLE inspector_app     NOCREATEDB;
ALTER ROLE inspector_ro      NOCREATEDB;
ALTER ROLE inspector_admin   CREATEDB;
ALTER ROLE inspector_sandbox NOCREATEDB;

-- ro 需要看到所有会话与语句的统计（而不只是自己执行的）
GRANT pg_read_all_stats TO inspector_ro;

-- admin 创建沙箱时要把 owner 设为 inspector_sandbox，需要是它的成员
GRANT inspector_sandbox TO inspector_admin;

-- 防手滑护栏：ro 的会话默认只读。真正的边界仍是“只授 SELECT、不授写权限”。
ALTER ROLE inspector_ro SET default_transaction_read_only = on;

-- 沙箱 benchmark 不污染 pg_stat_statements（该参数只有超级用户能改，按角色预设）
ALTER ROLE inspector_sandbox SET pg_stat_statements.track = 'none';

COMMENT ON ROLE inspector_app     IS '平台元数据库 db_inspection 的读写身份';
COMMENT ON ROLE inspector_ro      IS '被巡检库的只读身份：采集与诊断工具使用';
COMMENT ON ROLE inspector_admin   IS '沙箱生命周期管理：只连 postgres 维护库，可建/删数据库';
COMMENT ON ROLE inspector_sandbox IS '沙箱内执行身份：可建索引、跑改写 SQL，碰不到生产库';

-- ---------------------------------------------------------------------------
-- 2. 元数据库 db_inspection：只允许 inspector_app 连接
-- ---------------------------------------------------------------------------

ALTER DATABASE db_inspection OWNER TO inspector_app;
REVOKE ALL ON DATABASE db_inspection FROM PUBLIC;
GRANT CONNECT ON DATABASE db_inspection TO inspector_app;

-- 连接该库时默认使用 inspection schema
ALTER ROLE inspector_app IN DATABASE db_inspection
    SET search_path = inspection, public;

-- ---------------------------------------------------------------------------
-- 3. 维护库 postgres：只允许 inspector_admin 连接
-- ---------------------------------------------------------------------------

REVOKE ALL ON DATABASE postgres FROM PUBLIC;
GRANT CONNECT ON DATABASE postgres TO inspector_admin;

-- ---------------------------------------------------------------------------
-- 4. 目标库 sample_target：只允许 inspector_ro 连接，且只读
-- ---------------------------------------------------------------------------

REVOKE ALL ON DATABASE sample_target FROM PUBLIC;
GRANT CONNECT ON DATABASE sample_target TO inspector_ro;

\connect sample_target

GRANT USAGE ON SCHEMA public TO inspector_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO inspector_ro;

-- 以后由 postgres 新建的表，默认也让 ro 可读
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT SELECT ON TABLES TO inspector_ro;
