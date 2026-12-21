"""schema_version 读取层集成测试：真连本机 PostgreSQL 的 sample_target（不 mock）。"""

import asyncpg
import pytest

from app.config import Settings, get_settings
from app.domain.schema_version import TableStructure
from app.infra.schema_version import compute_target_schema_version, read_table_structure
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


async def test_reads_orders_table_structure(conn):
    structure = await read_table_structure(conn, "public", "orders")

    assert isinstance(structure, TableStructure)
    assert structure.exists is True
    assert [c.name for c in structure.columns] == [
        "id",
        "user_id",
        "status",
        "created_at",
        "total_amount",
    ]
    id_col = structure.columns[0]
    assert id_col.data_type == "bigint"
    assert id_col.not_null is True
    assert id_col.default is not None and "nextval" in id_col.default
    assert structure.columns[2].data_type == "character varying(20)"
    assert structure.columns[1].default is None

    constraints = {c.name: c.definition for c in structure.constraints}
    assert constraints["orders_pkey"] == "PRIMARY KEY (id)"

    indexes = {i.name: i.definition for i in structure.indexes}
    assert indexes["orders_pkey"].startswith("CREATE UNIQUE INDEX orders_pkey ON public.orders")


async def test_missing_table_returns_not_exists_structure(conn):
    structure = await read_table_structure(conn, "public", "no_such_table_xyz_123")

    assert structure.exists is False
    assert structure.columns == ()
    assert structure.constraints == ()
    assert structure.indexes == ()


async def test_schema_version_is_stable_hex_sha256(conn):
    sql = "SELECT id FROM orders WHERE user_id = $1 LIMIT 1"

    first = await compute_target_schema_version(conn, sql)
    second = await compute_target_schema_version(conn, sql)

    assert first == second
    assert len(first) == 64
    int(first, 16)


async def test_same_table_different_queries_share_schema_version(conn):
    a = await compute_target_schema_version(conn, "SELECT id FROM orders WHERE user_id = $1")
    b = await compute_target_schema_version(
        conn, "SELECT status, count(*) FROM orders GROUP BY status"
    )

    assert a == b


async def test_different_tables_have_different_schema_version(conn):
    orders = await compute_target_schema_version(conn, "SELECT id FROM orders")
    users = await compute_target_schema_version(conn, "SELECT id FROM users")

    assert orders != users


async def test_join_includes_all_tables(conn):
    orders_only = await compute_target_schema_version(conn, "SELECT id FROM orders")
    joined = await compute_target_schema_version(
        conn,
        "SELECT o.id FROM orders o JOIN order_items oi ON oi.order_id = o.id",
    )
    order_items_only = await compute_target_schema_version(
        conn, "SELECT id FROM order_items"
    )

    assert joined != orders_only
    assert joined != order_items_only
