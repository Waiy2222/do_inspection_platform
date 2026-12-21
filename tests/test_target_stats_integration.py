"""读取层集成测试：真连本机 PostgreSQL 的 sample_target（不 mock）。"""

from datetime import datetime, timezone

import asyncpg
import pytest

from app.config import Settings, get_settings
from app.domain.candidate_pool import QueryStat, filter_candidates
from app.infra.target_stats import (
    TargetConnectError,
    TargetReadError,
    TargetStatsSnapshot,
    fetch_target_stats,
    read_target_stats,
    to_asyncpg_dsn,
)

pytestmark = pytest.mark.integration

_SAMPLE_MARKER_SQL = "SELECT quantity FROM order_items WHERE order_id = 987654321"
_OTHER_DB_MARKER_SQL = "SELECT 1 FROM pg_class WHERE relname = 'other_db_marker_xyz'"


@pytest.fixture
def settings() -> Settings:
    # 避免受其他测试改过的环境变量 / 缓存影响
    get_settings.cache_clear()
    return get_settings()


async def _run_sample_marker(settings: Settings) -> None:
    """以 inspector_ro 在 sample_target 上跑一条标记查询，保证本库统计里有已知行。"""
    conn = await asyncpg.connect(to_asyncpg_dsn(settings.target_database_url))
    try:
        await conn.fetchval(_SAMPLE_MARKER_SQL)
    finally:
        await conn.close()


async def _run_other_db_marker(settings: Settings) -> None:
    """以 inspector_admin 在 postgres 库跑一条标记查询，它的 dbid 不是 sample_target。"""
    conn = await asyncpg.connect(to_asyncpg_dsn(settings.admin_database_url))
    try:
        await conn.fetchval(_OTHER_DB_MARKER_SQL)
    finally:
        await conn.close()


async def test_snapshot_has_aware_stats_reset(settings):
    await _run_sample_marker(settings)

    snapshot = await read_target_stats(settings.target_database_url)

    assert isinstance(snapshot, TargetStatsSnapshot)
    assert isinstance(snapshot.stats_reset, datetime)
    assert snapshot.stats_reset.utcoffset() is not None


async def test_reads_rows_and_maps_fields_to_query_stat(settings):
    await _run_sample_marker(settings)

    snapshot = await read_target_stats(settings.target_database_url)

    assert len(snapshot.stats) > 0
    assert all(isinstance(stat, QueryStat) for stat in snapshot.stats)
    marker = [s for s in snapshot.stats if "quantity from order_items" in s.query.lower()]
    assert len(marker) == 1
    stat = marker[0]
    assert isinstance(stat.queryid, int) and stat.queryid != 0
    assert stat.userid == snapshot.platform_userid
    assert stat.calls >= 1
    assert stat.total_ms > 0
    assert stat.mean_ms == pytest.approx(stat.total_ms / stat.calls)
    assert stat.min_ms <= stat.mean_ms <= stat.max_ms
    assert stat.stddev_ms >= 0
    assert stat.rows == 0
    assert stat.shared_blks_read >= 0
    assert stat.temp_blks_written >= 0
    assert snapshot.issues == ()


async def test_platform_userid_is_current_connection_role(settings):
    conn = await asyncpg.connect(to_asyncpg_dsn(settings.target_database_url))
    try:
        expected = await conn.fetchval(
            "SELECT oid FROM pg_roles WHERE rolname = current_user"
        )
    finally:
        await conn.close()

    snapshot = await read_target_stats(settings.target_database_url)

    assert snapshot.platform_userid == expected


async def test_excludes_rows_from_other_databases(settings):
    await _run_other_db_marker(settings)

    snapshot = await read_target_stats(settings.target_database_url)

    # 其他库里那条标记查询的归一化文本固定是 "SELECT $1 FROM pg_class WHERE relname = $2"
    assert all(
        s.query != "SELECT $1 FROM pg_class WHERE relname = $2"
        for s in snapshot.stats
    )


async def test_snapshot_feeds_filter_candidates(settings):
    await _run_sample_marker(settings)
    snapshot = await read_target_stats(settings.target_database_url)

    # 平台自己的查询（userid == platform_userid）被排除
    excluded = filter_candidates(
        snapshot.stats,
        stats_reset=snapshot.stats_reset,
        now=datetime.now(timezone.utc),
        platform_userid=snapshot.platform_userid,
        min_calls=1,
    )
    assert all(c.stat.userid != snapshot.platform_userid for c in excluded)
    assert all("pg_stat_statements" not in c.stat.query.lower() for c in excluded)

    # 不按平台 userid 过滤时，真实行能穿过候选池，且自查询仍被排除
    kept = filter_candidates(
        snapshot.stats,
        stats_reset=snapshot.stats_reset,
        now=datetime.now(timezone.utc),
        platform_userid=None,
        min_calls=1,
    )
    assert any("order_items" in c.stat.query.lower() for c in kept)
    assert all("pg_stat_statements" not in c.stat.query.lower() for c in kept)


async def test_read_target_stats_wraps_connect_failure():
    # 本机 1 号端口没有监听，连接会被立即拒绝
    bad_dsn = "postgresql+asyncpg://inspector_ro@127.0.0.1:1/sample_target"

    with pytest.raises(TargetConnectError) as exc_info:
        await read_target_stats(bad_dsn)

    assert isinstance(exc_info.value.__cause__, OSError)


async def test_fetch_target_stats_wraps_read_failure(settings):
    # inspector_admin 只能连 postgres 库，那里没装 pg_stat_statements 扩展
    conn = await asyncpg.connect(to_asyncpg_dsn(settings.admin_database_url))
    try:
        with pytest.raises(TargetReadError) as exc_info:
            await fetch_target_stats(conn)
    finally:
        await conn.close()

    assert isinstance(exc_info.value.__cause__, asyncpg.PostgresError)
