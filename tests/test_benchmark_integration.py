"""沙箱 benchmark 集成测试：真连本机 PostgreSQL 的任务沙箱。"""

import uuid

import asyncpg
import pytest

from app.config import Settings, get_settings
from app.domain.result_hash import ResultSetTooLargeError, result_set_hash
from app.infra.benchmark import run_benchmark
from app.infra.sandbox import create_sandbox, drop_sandbox, sandbox_database_url
from app.infra.target_stats import to_asyncpg_dsn

pytestmark = pytest.mark.integration

_SQL_PARAM = "SELECT id, name, price FROM products WHERE id <= $1 ORDER BY id"
_PARAMS = (("$1", "200"),)


@pytest.fixture
def settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()


@pytest.fixture
async def sandbox_conn(settings):
    task_id = 900_000_000 + uuid.uuid4().int % 90_000_000
    admin = await asyncpg.connect(to_asyncpg_dsn(settings.admin_database_url))
    await create_sandbox(admin, task_id)
    dsn = to_asyncpg_dsn(sandbox_database_url(settings.admin_database_url, task_id))
    conn = await asyncpg.connect(dsn)
    try:
        yield conn
    finally:
        await conn.close()
        await drop_sandbox(admin, task_id)
        await admin.close()


async def test_benchmark_samples_and_hashes_with_bound_log_parameters(sandbox_conn):
    async with sandbox_conn.transaction(isolation="repeatable_read"):
        summary = await run_benchmark(
            sandbox_conn,
            _SQL_PARAM,
            parameters=_PARAMS,
            warmup=3,
            samples=20,
        )

        assert summary.warmup == 3
        assert summary.samples == 20
        assert summary.row_count == 200
        rows = await sandbox_conn.fetch(
            "SELECT id, name, price FROM products WHERE id <= $1 ORDER BY id", 200
        )
        assert summary.result_hash == result_set_hash(rows)
        assert 0 <= summary.min_ms <= summary.p50_ms <= summary.p95_ms <= summary.max_ms
        assert summary.min_ms <= summary.mean_ms <= summary.max_ms

        # 事务与 session 设置按 design 11.3
        assert await sandbox_conn.fetchval("SHOW transaction_isolation") == "repeatable read"
        assert await sandbox_conn.fetchval("SHOW application_name") == "inspector_sandbox"
        assert await sandbox_conn.fetchval("SHOW pg_stat_statements.track") == "none"
        assert await sandbox_conn.fetchval("SHOW plan_cache_mode") == "force_custom_plan"


async def test_benchmark_sees_uncommitted_ddl_and_hash_matches(sandbox_conn):
    sql = "SELECT id, name FROM products WHERE id <= 200 ORDER BY id"
    async with sandbox_conn.transaction(isolation="repeatable_read"):
        before = await run_benchmark(sandbox_conn, sql, warmup=1, samples=5)
        await sandbox_conn.execute("CREATE INDEX idx_bench_probe ON products(name)")
        index_count = await sandbox_conn.fetchval(
            "SELECT count(*) FROM pg_indexes "
            "WHERE schemaname = 'public' AND indexname = 'idx_bench_probe'"
        )
        after = await run_benchmark(sandbox_conn, sql, warmup=1, samples=5)

        assert index_count == 1
        assert after.result_hash == before.result_hash
        assert after.row_count == before.row_count == 200


async def test_benchmark_requires_caller_transaction(sandbox_conn):
    with pytest.raises(RuntimeError):
        await run_benchmark(sandbox_conn, "SELECT 1", warmup=0, samples=1)


async def test_benchmark_result_over_row_limit_raises(sandbox_conn):
    async with sandbox_conn.transaction(isolation="repeatable_read"):
        with pytest.raises(ResultSetTooLargeError):
            await run_benchmark(
                sandbox_conn,
                _SQL_PARAM,
                parameters=_PARAMS,
                warmup=0,
                samples=1,
                max_hash_rows=10,
            )


async def test_benchmark_rejects_mismatched_parameters(sandbox_conn):
    async with sandbox_conn.transaction(isolation="repeatable_read"):
        with pytest.raises(ValueError):
            await run_benchmark(
                sandbox_conn,
                _SQL_PARAM,
                parameters=(("$2", "200"),),
                warmup=0,
                samples=1,
            )
        with pytest.raises(ValueError):
            await run_benchmark(
                sandbox_conn,
                _SQL_PARAM,
                parameters=None,
                warmup=0,
                samples=1,
            )
