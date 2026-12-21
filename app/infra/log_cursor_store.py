"""日志读取游标的元数据库存取（app/infra）。

存储位置：inspection.log_cursor，每个目标库一行（db_id 唯一），记录读到哪个日志
文件的第几个字节。编排顺序：run 开始 load → read_new_log_entries → 处理完 save。
"""

import asyncpg

from app.infra.query_log import LogCursor
from app.infra.target_stats import to_asyncpg_dsn

_SQL_FETCH = (
    "SELECT file_name, byte_offset FROM inspection.log_cursor WHERE db_id = $1"
)

_SQL_UPSERT = """
INSERT INTO inspection.log_cursor (db_id, file_name, byte_offset)
VALUES ($1, $2, $3)
ON CONFLICT (db_id) DO UPDATE
SET file_name = EXCLUDED.file_name,
    byte_offset = EXCLUDED.byte_offset,
    updated_at = now()
"""


async def fetch_log_cursor(conn: asyncpg.Connection, db_id: str) -> LogCursor | None:
    """在已建立的元数据库连接上读取某库的游标；没有记录返回 None（首次运行）。"""
    row = await conn.fetchrow(_SQL_FETCH, db_id)
    if row is None:
        return None
    return LogCursor(file_name=row["file_name"], byte_offset=row["byte_offset"])


async def upsert_log_cursor(
    conn: asyncpg.Connection, db_id: str, cursor: LogCursor
) -> None:
    """在已建立的元数据库连接上写入/更新某库的游标。"""
    await conn.execute(_SQL_UPSERT, db_id, cursor.file_name, cursor.byte_offset)


async def load_log_cursor(dsn: str, db_id: str) -> LogCursor | None:
    """连一次元数据库、读完即关，返回某库的游标。"""
    conn = await asyncpg.connect(to_asyncpg_dsn(dsn))
    try:
        return await fetch_log_cursor(conn, db_id)
    finally:
        await conn.close()


async def save_log_cursor(dsn: str, db_id: str, cursor: LogCursor) -> None:
    """连一次元数据库、写完即关，保存某库的游标。"""
    conn = await asyncpg.connect(to_asyncpg_dsn(dsn))
    try:
        await upsert_log_cursor(conn, db_id, cursor)
    finally:
        await conn.close()
