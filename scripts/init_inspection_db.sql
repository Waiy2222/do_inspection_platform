-- 平台元数据库结构：inspection schema（可重复执行）
-- 用法：
--   psql -h 127.0.0.1 -U postgres -d db_inspection -f scripts/init_inspection_db.sql

\set ON_ERROR_STOP on
\encoding UTF8

CREATE SCHEMA IF NOT EXISTS inspection AUTHORIZATION inspector_app;
ALTER SCHEMA inspection OWNER TO inspector_app;

COMMENT ON SCHEMA inspection IS '平台元数据表（15 张业务表 + alembic_version）';
