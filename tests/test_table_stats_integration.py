"""表统计读取集成测试：真连本机 PostgreSQL 的 sample_target（不 mock）。"""

import asyncpg
import pytest

from app.config import Settings, get_settings
from app.domain.screening import TableStats
from app.infra.table_stats import read_table_stats
from app.infra.target_stats import to_asyncpg_dsn

pytestmark = pytest.mark.integration


@pytest.fixture
def settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()


@pytest.fixture
async def conn(settings):
    connection = await asyncpg.connect(to_asyncpg_dsn(settings.target_database_url))
    try:
        yield connection
    finally:
        await connection.close()


async def test_reads_orders_table_stats(conn):
    stats = await read_table_stats(conn, "public", "orders")

    assert isinstance(stats, TableStats)
    assert stats.reltuples == pytest.approx(500000.0, rel=0.05)
    assert stats.analyzed is True
    assert stats.n_mod_since_analyze == 0


async def test_reads_order_items_table_stats(conn):
    stats = await read_table_stats(conn, "public", "order_items")

    assert stats is not None
    assert stats.reltuples == pytest.approx(1500000.0, rel=0.05)
    assert stats.analyzed is True


async def test_missing_table_returns_none(conn):
    assert await read_table_stats(conn, "public", "no_such_table_xyz_123") is None


async def test_missing_schema_returns_none(conn):
    assert await read_table_stats(conn, "no_such_schema_xyz", "orders") is None
