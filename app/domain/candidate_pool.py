"""第 1 跳「发现」：候选池过滤（纯逻辑，零 I/O）。"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

DEFAULT_MIN_CALLS = 10
DEFAULT_LOW_REUSE_PER_DAY = 1.0
_SECONDS_PER_DAY = 86400.0


@dataclass(frozen=True, slots=True)
class QueryStat:
    """从目标库 pg_stat_statements 读到的一行统计（已过滤到本库）。"""

    queryid: int
    userid: int
    query: str
    calls: int
    total_ms: float
    mean_ms: float
    stddev_ms: float
    min_ms: float
    max_ms: float
    rows: int
    shared_blks_read: int
    temp_blks_written: int


@dataclass(frozen=True, slots=True)
class Candidate:
    """通过候选池过滤的查询；low_reuse 只标不丢。"""

    stat: QueryStat
    low_reuse: bool
    calls_per_day: float | None


def _calls_per_day(
    calls: int, stats_reset: datetime | None, now: datetime
) -> float | None:
    if stats_reset is None:
        return None
    elapsed_seconds = (now - stats_reset).total_seconds()
    if elapsed_seconds <= 0:
        return None
    return calls / (elapsed_seconds / _SECONDS_PER_DAY)


def _is_platform_query(stat: QueryStat, platform_userid: int | None) -> bool:
    if platform_userid is not None and stat.userid == platform_userid:
        return True
    return "pg_stat_statements" in stat.query.lower()


def filter_candidates(
    stats: Iterable[QueryStat],
    *,
    stats_reset: datetime | None,
    now: datetime,
    platform_userid: int | None = None,
    min_calls: int = DEFAULT_MIN_CALLS,
    low_reuse_per_day: float = DEFAULT_LOW_REUSE_PER_DAY,
) -> list[Candidate]:
    """按设计文档 5.5 过滤并排序候选查询。

    - 排除 queryid == 0、calls < min_calls
    - 排除 pg_stat_statements 自身与平台自身（按 userid）的查询
    - 按 total_ms 降序，累计耗时并列时按调用密度降序、queryid 升序
    - 密度 < low_reuse_per_day 标 low_reuse，但保留在结果里
    """
    candidates: list[Candidate] = []
    for stat in stats:
        if stat.queryid == 0:
            continue
        if stat.calls < min_calls:
            continue
        if _is_platform_query(stat, platform_userid):
            continue

        density = _calls_per_day(stat.calls, stats_reset, now)
        low_reuse = density is not None and density < low_reuse_per_day
        candidates.append(
            Candidate(stat=stat, low_reuse=low_reuse, calls_per_day=density)
        )

    candidates.sort(
        key=lambda c: (
            -c.stat.total_ms,
            -(c.calls_per_day if c.calls_per_day is not None else 0.0),
            c.stat.queryid,
        )
    )
    return candidates
