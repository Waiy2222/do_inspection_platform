"""候选发现的最小过滤链：排除平台自身行 → 按 queryid 聚合（纯逻辑，零 I/O）。

在链路里的位置：完整性校验之后、候选池过滤之前。
pg_stat_statements 按 (userid, dbid, queryid) 分行，同一 queryid 可能多行；
card 按 (db_id, queryid) 唯一，所以写库/进候选池前必须合并成一行。
"""

import math
from collections.abc import Iterable

from app.domain.candidate_pool import QueryStat


def _merge_group(rows: list[QueryStat]) -> QueryStat:
    calls = sum(row.calls for row in rows)
    total_ms = sum(row.total_ms for row in rows)
    mean_ms = total_ms / calls

    # 合并方差：Σ nᵢ(σᵢ² + μᵢ²) / N - μ²（nᵢ=callsᵢ，μᵢ=meanᵢ）
    sum_of_squares = sum(row.calls * (row.stddev_ms**2 + row.mean_ms**2) for row in rows)
    variance = sum_of_squares / calls - mean_ms**2
    stddev_ms = math.sqrt(max(0.0, variance))

    longest_query = max((row.query for row in rows), key=lambda q: (len(q), q))

    return QueryStat(
        queryid=rows[0].queryid,
        userid=0,  # 聚合后不再代表某一个用户
        query=longest_query,
        calls=calls,
        total_ms=total_ms,
        mean_ms=mean_ms,
        stddev_ms=stddev_ms,
        min_ms=min(row.min_ms for row in rows),
        max_ms=max(row.max_ms for row in rows),
        rows=sum(row.rows for row in rows),
        shared_blks_read=sum(row.shared_blks_read for row in rows),
        temp_blks_written=sum(row.temp_blks_written for row in rows),
    )


def aggregate_by_queryid(
    stats: Iterable[QueryStat], *, platform_userid: int | None = None
) -> list[QueryStat]:
    """排除平台自身行后，按 queryid 把多行统计合并成一行（保持首次出现的顺序）。

    - calls / total_ms / rows / shared_blks_read / temp_blks_written：求和
    - mean_ms：总耗时 ÷ 总调用次数（加权）
    - min_ms / max_ms：取最小 / 最大
    - stddev_ms：合并方差
    - query：取最长的一条文本；userid：合并后置 0（单行组原样保留）
    """
    groups: dict[int, list[QueryStat]] = {}
    for stat in stats:
        if platform_userid is not None and stat.userid == platform_userid:
            continue
        if stat.calls <= 0:
            raise ValueError(
                f"cannot aggregate stats with non-positive calls (queryid={stat.queryid})"
            )
        groups.setdefault(stat.queryid, []).append(stat)

    result: list[QueryStat] = []
    for rows in groups.values():
        if len(rows) == 1:
            result.append(rows[0])
        else:
            result.append(_merge_group(rows))
    return result
