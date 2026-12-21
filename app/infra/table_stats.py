"""目标库表统计读取层（I/O 层，只读）。

在链路里的位置：第 1 跳「发现」初筛 P4（design 5.6）。
    EXPLAIN 计划节点里的 Schema + Relation Name
      → read_table_stats()  ← 本模块
      → app/domain/screening.py 的 TableStats(reltuples, analyzed, n_mod_since_analyze)
"""

from datetime import datetime

import asyncpg

from app.domain.screening import TableStats

_SQL_TABLE_STATS = """
SELECT
    c.reltuples,
    s.last_analyze,
    s.last_autoanalyze,
    s.n_mod_since_analyze
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid
WHERE n.nspname = $1
  AND c.relname = $2
  AND c.relkind IN ('r', 'p', 'm', 'f')
"""


def build_table_stats(
    *,
    reltuples: float | None,
    last_analyze: datetime | None,
    last_autoanalyze: datetime | None,
    n_mod_since_analyze: int | None,
) -> TableStats:
    """把 pg_class / pg_stat_user_tables 的列映射成初筛用的 TableStats。"""
    return TableStats(
        reltuples=reltuples,
        analyzed=last_analyze is not None or last_autoanalyze is not None,
        n_mod_since_analyze=n_mod_since_analyze,
    )


async def read_table_stats(
    conn: asyncpg.Connection, schema: str, table: str
) -> TableStats | None:
    """读取某张表的统计事实；表不存在返回 None（交给初筛 P4 判 stats_unavailable）。"""
    row = await conn.fetchrow(_SQL_TABLE_STATS, schema, table)
    if row is None:
        return None
    return build_table_stats(
        reltuples=row["reltuples"],
        last_analyze=row["last_analyze"],
        last_autoanalyze=row["last_autoanalyze"],
        n_mod_since_analyze=row["n_mod_since_analyze"],
    )
