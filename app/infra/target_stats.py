"""目标库读取层：读取 pg_stat_statements 快照（只读，零业务判断）。

在链路里的位置：第 1 跳「发现」的数据入口。
    target 库（inspector_ro）
        → read_target_stats()  ← 本模块（读原始行 → 完整性校验 → 有问题重读 1 次）
        → filter_candidates()  （app/domain/candidate_pool.py 纯逻辑）
        → 后续：初筛 / 入库

只负责「读出来 + 校验 + 映射成 QueryStat」，过滤和排序不在这里做。
出故障先查这里：连不上 target、权限不足、pg_stat_statements 扩展未启用、数据完整性不通过。
"""

from dataclasses import dataclass
from datetime import datetime, timezone

import asyncpg

from app.domain.candidate_pool import QueryStat
from app.domain.stats_validation import (
    RawQueryStat,
    RawTargetSnapshot,
    ValidationIssue,
    validate_snapshot,
)

_ASYNC_PG_PREFIX = "postgresql+asyncpg://"

_SQL_QUERY_STATS = """
SELECT
    userid,
    queryid,
    query,
    calls,
    total_exec_time,
    mean_exec_time,
    stddev_exec_time,
    min_exec_time,
    max_exec_time,
    rows,
    shared_blks_read,
    temp_blks_written
FROM pg_stat_statements
WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
"""

_SQL_STATS_INFO = "SELECT stats_reset FROM pg_stat_statements_info"

_SQL_PLATFORM_USERID = "SELECT oid FROM pg_roles WHERE rolname = current_user"


class TargetConnectError(Exception):
    """连不上目标库（端口拒绝、认证失败、库不存在等）。"""


class TargetReadError(Exception):
    """已连上目标库，但读取统计视图失败。"""


class TargetDataIntegrityError(Exception):
    """快照级完整性校验重读后仍不通过（stats_reset / platform_userid 缺失等）。"""

    def __init__(self, issues: tuple[ValidationIssue, ...]) -> None:
        self.issues = issues
        codes = ", ".join(sorted({i.code for i in issues if i.level == "snapshot"}))
        super().__init__(f"target stats failed integrity check: {codes}")


@dataclass(frozen=True, slots=True)
class TargetStatsSnapshot:
    """一次通过校验的目标库统计快照，三个核心字段正好喂给 filter_candidates。"""

    stats: tuple[QueryStat, ...]
    stats_reset: datetime | None
    platform_userid: int | None
    issues: tuple[ValidationIssue, ...] = ()


def to_asyncpg_dsn(dsn: str) -> str:
    """把配置里的 SQLAlchemy 风格 DSN 转成 asyncpg 能直接连接的形式。"""
    if not dsn.startswith(_ASYNC_PG_PREFIX):
        raise ValueError(f"DSN must start with {_ASYNC_PG_PREFIX!r}")
    return "postgresql://" + dsn.removeprefix(_ASYNC_PG_PREFIX)


def _row_to_raw(row: asyncpg.Record) -> RawQueryStat:
    """原样保留 NULL，交给校验层判断遗漏；不做静默兜底。"""
    return RawQueryStat(
        queryid=row["queryid"],
        userid=row["userid"],
        query=row["query"],
        calls=row["calls"],
        total_ms=row["total_exec_time"],
        mean_ms=row["mean_exec_time"],
        stddev_ms=row["stddev_exec_time"],
        min_ms=row["min_exec_time"],
        max_ms=row["max_exec_time"],
        rows=row["rows"],
        shared_blks_read=row["shared_blks_read"],
        temp_blks_written=row["temp_blks_written"],
    )


async def fetch_raw_target_stats(conn: asyncpg.Connection) -> RawTargetSnapshot:
    """在已建立的连接上读取未校验的原始统计快照。"""
    try:
        rows = await conn.fetch(_SQL_QUERY_STATS)
        info = await conn.fetchrow(_SQL_STATS_INFO)
        platform_userid = await conn.fetchval(_SQL_PLATFORM_USERID)
    except (asyncpg.PostgresError, OSError) as exc:
        raise TargetReadError("failed to read target pg_stat_statements") from exc
    return RawTargetSnapshot(
        stats=tuple(_row_to_raw(row) for row in rows),
        stats_reset=info["stats_reset"] if info is not None else None,
        platform_userid=platform_userid,
    )


async def fetch_target_stats(
    conn: asyncpg.Connection, *, now: datetime | None = None
) -> TargetStatsSnapshot:
    """读取 + 校验原始快照；快照级问题重读 1 次，仍不通过则抛 TargetDataIntegrityError。"""
    current_time = now if now is not None else datetime.now(timezone.utc)
    raw = await fetch_raw_target_stats(conn)
    result = validate_snapshot(raw, now=current_time)
    if not result.snapshot_valid:
        raw = await fetch_raw_target_stats(conn)
        result = validate_snapshot(raw, now=current_time)
        if not result.snapshot_valid:
            raise TargetDataIntegrityError(result.issues)
    return TargetStatsSnapshot(
        stats=result.stats,
        stats_reset=raw.stats_reset,
        platform_userid=raw.platform_userid,
        issues=result.issues,
    )


async def read_target_stats(
    dsn: str, *, now: datetime | None = None
) -> TargetStatsSnapshot:
    """连一次目标库、读完即关，返回通过完整性校验的统计快照。"""
    try:
        conn = await asyncpg.connect(to_asyncpg_dsn(dsn))
    except (asyncpg.PostgresError, OSError, TimeoutError) as exc:
        # 不透出 DSN，避免日志里泄露凭据
        raise TargetConnectError("failed to connect to target database") from exc
    try:
        return await fetch_target_stats(conn, now=now)
    finally:
        await conn.close()
