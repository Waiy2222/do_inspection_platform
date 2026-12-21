"""游标落库集成测试：真连本机 PostgreSQL 的 db_inspection（事务回滚，不留脏数据）。"""

import uuid

import asyncpg
import pytest

from app.config import Settings, get_settings
from app.infra.log_cursor_store import fetch_log_cursor, upsert_log_cursor
from app.infra.query_log import LogCursor
from app.infra.target_stats import to_asyncpg_dsn

pytestmark = pytest.mark.integration


@pytest.fixture
def settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()


async def _run_in_rolled_back_tx(settings: Settings, body):
    conn = await asyncpg.connect(to_asyncpg_dsn(settings.meta_database_url))
    tx = conn.transaction()
    await tx.start()
    try:
        return await body(conn)
    finally:
        await tx.rollback()
        await conn.close()


async def test_missing_cursor_returns_none(settings):
    db_id = f"test_db_{uuid.uuid4().hex}"

    async def body(conn):
        return await fetch_log_cursor(conn, db_id)

    assert await _run_in_rolled_back_tx(settings, body) is None


async def test_cursor_round_trips_through_log_cursor_table(settings):
    db_id = f"test_db_{uuid.uuid4().hex}"
    cursor = LogCursor(file_name="postgresql-2026-12-21_092020.csv", byte_offset=2874)

    async def body(conn):
        await upsert_log_cursor(conn, db_id, cursor)
        return await fetch_log_cursor(conn, db_id)

    assert await _run_in_rolled_back_tx(settings, body) == cursor


async def test_upsert_updates_existing_row_for_same_db_id(settings):
    db_id = f"test_db_{uuid.uuid4().hex}"

    async def body(conn):
        await upsert_log_cursor(conn, db_id, LogCursor("a.csv", 100))
        await upsert_log_cursor(conn, db_id, LogCursor("b.csv", 200))
        row = await fetch_log_cursor(conn, db_id)
        count = await conn.fetchval(
            "SELECT count(*) FROM inspection.log_cursor WHERE db_id = $1", db_id
        )
        return row, count

    assert await _run_in_rolled_back_tx(settings, body) == (LogCursor("b.csv", 200), 1)


async def test_negative_offset_is_rejected_by_check_constraint(settings):
    db_id = f"test_db_{uuid.uuid4().hex}"

    async def body(conn):
        with pytest.raises(asyncpg.CheckViolationError):
            await upsert_log_cursor(conn, db_id, LogCursor("a.csv", -1))

    await _run_in_rolled_back_tx(settings, body)
