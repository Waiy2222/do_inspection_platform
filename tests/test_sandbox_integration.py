"""沙箱集成测试：真连本机 PostgreSQL，从 sandbox_template 克隆/使用/删除。"""

import uuid

import asyncpg
import pytest
from sqlalchemy.engine import make_url

from app.config import Settings, get_settings
from app.domain.sandbox_policy import SANDBOX_ROLE, sandbox_database_name
from app.infra.sandbox import (
    create_sandbox,
    drop_sandbox,
    list_sandboxes,
    sandbox_database_url,
    sandbox_exists,
)
from app.infra.target_stats import to_asyncpg_dsn

pytestmark = pytest.mark.integration


@pytest.fixture
def settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()


@pytest.fixture
async def admin_conn(settings):
    conn = await asyncpg.connect(to_asyncpg_dsn(settings.admin_database_url))
    try:
        yield conn
    finally:
        await conn.close()


def _unique_task_id() -> int:
    return 900_000_000 + uuid.uuid4().int % 90_000_000


async def _connect_as(dsn: str, *, username: str | None = None, database: str | None = None):
    url = make_url(dsn)
    if username is not None:
        url = url.set(username=username)
    if database is not None:
        url = url.set(database=database)
    return await asyncpg.connect(to_asyncpg_dsn(url.render_as_string(hide_password=False)))


async def test_clone_inherits_data_owner_and_sandbox_permissions(settings, admin_conn):
    task_id = _unique_task_id()
    name = sandbox_database_name(task_id)
    created = False
    sandbox_conn = None
    try:
        assert name not in await list_sandboxes(admin_conn)
        assert await create_sandbox(admin_conn, task_id) == name
        created = True
        assert await sandbox_exists(admin_conn, task_id) is True
        assert name in await list_sandboxes(admin_conn)
        assert "sandbox_template" not in await list_sandboxes(admin_conn)

        dsn = to_asyncpg_dsn(sandbox_database_url(settings.admin_database_url, task_id))
        sandbox_conn = await asyncpg.connect(dsn)

        assert await sandbox_conn.fetchval("SELECT count(*) FROM products") == 5000
        assert (
            await sandbox_conn.fetchval(
                "SELECT tableowner FROM pg_tables "
                "WHERE schemaname = 'public' AND tablename = 'orders'"
            )
            == SANDBOX_ROLE
        )

        index_name = f"idx_probe_{uuid.uuid4().hex[:8]}"
        tx = sandbox_conn.transaction()
        await tx.start()
        try:
            await sandbox_conn.execute(
                f"CREATE INDEX {index_name} ON products(name)"
            )
            assert (
                await sandbox_conn.fetchval(
                    "SELECT count(*) FROM pg_indexes "
                    "WHERE schemaname = 'public' AND indexname = $1",
                    index_name,
                )
                == 1
            )
            await sandbox_conn.execute("ANALYZE products")
            plan = await sandbox_conn.fetch(
                "EXPLAIN ANALYZE SELECT id FROM products WHERE name = 'probe'"
            )
            assert len(plan) >= 1
        finally:
            await tx.rollback()
        assert (
            await sandbox_conn.fetchval(
                "SELECT count(*) FROM pg_indexes "
                "WHERE schemaname = 'public' AND indexname = $1",
                index_name,
            )
            == 0
        )
    finally:
        if sandbox_conn is not None and not sandbox_conn.is_closed():
            await sandbox_conn.close()
        if created or await sandbox_exists(admin_conn, task_id):
            await drop_sandbox(admin_conn, task_id)
    assert await sandbox_exists(admin_conn, task_id) is False


async def test_sandbox_isolation_boundaries(settings, admin_conn):
    task_id = _unique_task_id()
    name = sandbox_database_name(task_id)
    sandbox_conn = None
    created = False
    try:
        await create_sandbox(admin_conn, task_id)
        created = True
        dsn = to_asyncpg_dsn(sandbox_database_url(settings.admin_database_url, task_id))
        sandbox_conn = await asyncpg.connect(dsn)

        # 沙箱角色连不上生产库、元数据库、维护库
        for dsn_text in (
            settings.target_database_url,
            settings.meta_database_url,
            settings.admin_database_url,
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await _connect_as(dsn_text, username=SANDBOX_ROLE)

        # 只读角色、平台角色连不上沙箱库
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await _connect_as(settings.target_database_url, database=name)
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await _connect_as(settings.meta_database_url, database=name)
    finally:
        if sandbox_conn is not None and not sandbox_conn.is_closed():
            await sandbox_conn.close()
        if created or await sandbox_exists(admin_conn, task_id):
            await drop_sandbox(admin_conn, task_id)


async def test_drop_sandbox_force_disconnects_active_session(settings, admin_conn):
    task_id = _unique_task_id()
    sandbox_conn = None
    created = False
    try:
        name = await create_sandbox(admin_conn, task_id)
        created = True
        dsn = to_asyncpg_dsn(sandbox_database_url(settings.admin_database_url, task_id))
        sandbox_conn = await asyncpg.connect(dsn)
        assert await sandbox_conn.fetchval("SELECT 1") == 1

        await drop_sandbox(admin_conn, task_id)
        assert await sandbox_exists(admin_conn, task_id) is False
        assert name not in await list_sandboxes(admin_conn)
        with pytest.raises((asyncpg.PostgresError, asyncpg.InterfaceError)):
            await sandbox_conn.fetchval("SELECT 1")
    finally:
        if sandbox_conn is not None and not sandbox_conn.is_closed():
            await sandbox_conn.close()
        if created or await sandbox_exists(admin_conn, task_id):
            await drop_sandbox(admin_conn, task_id)
