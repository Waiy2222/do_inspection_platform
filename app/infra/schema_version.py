"""目标库 schema_version 读取层（I/O 层，只读）。

在链路里的位置：第 1 跳「发现」写 card 之前（design 6.9）。
    SQL → extract_table_refs() → read_table_structure() 查系统表
        → compute_schema_version() 规范化 + SHA-256
"""

import asyncpg

from app.domain.schema_version import (
    ColumnStructure,
    ConstraintStructure,
    IndexStructure,
    TableStructure,
    compute_schema_version,
    extract_table_refs,
)

_SQL_TABLE_OID = """
SELECT c.oid
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = $1 AND c.relname = $2
"""

_SQL_COLUMNS = """
SELECT
    a.attname,
    format_type(a.atttypid, a.atttypmod) AS data_type,
    a.attnotnull,
    pg_get_expr(d.adbin, d.adrelid) AS default_expr
FROM pg_attribute a
LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
WHERE a.attrelid = $1
  AND a.attnum > 0
  AND NOT a.attisdropped
ORDER BY a.attnum
"""

_SQL_CONSTRAINTS = """
SELECT conname, pg_get_constraintdef(oid) AS definition
FROM pg_constraint
WHERE conrelid = $1
ORDER BY conname
"""

_SQL_INDEXES = """
SELECT c.relname AS index_name, pg_get_indexdef(i.indexrelid) AS definition
FROM pg_index i
JOIN pg_class c ON c.oid = i.indexrelid
WHERE i.indrelid = $1
ORDER BY c.relname
"""


async def read_table_structure(
    conn: asyncpg.Connection, schema: str, name: str
) -> TableStructure:
    """读取一张表的列 / 约束 / 索引定义；表不存在返回 exists=False。"""
    oid = await conn.fetchval(_SQL_TABLE_OID, schema, name)
    if oid is None:
        return TableStructure(schema=schema, name=name, exists=False)

    column_rows = await conn.fetch(_SQL_COLUMNS, oid)
    constraint_rows = await conn.fetch(_SQL_CONSTRAINTS, oid)
    index_rows = await conn.fetch(_SQL_INDEXES, oid)
    return TableStructure(
        schema=schema,
        name=name,
        columns=tuple(
            ColumnStructure(
                name=row["attname"],
                data_type=row["data_type"],
                not_null=row["attnotnull"],
                default=row["default_expr"],
            )
            for row in column_rows
        ),
        constraints=tuple(
            ConstraintStructure(name=row["conname"], definition=row["definition"])
            for row in constraint_rows
        ),
        indexes=tuple(
            IndexStructure(name=row["index_name"], definition=row["definition"])
            for row in index_rows
        ),
        exists=True,
    )


async def compute_target_schema_version(
    conn: asyncpg.Connection, sql: str, *, default_schema: str = "public"
) -> str:
    """从 SQL 提取涉及的表、读取它们当前的结构并算出 schema_version。"""
    refs = extract_table_refs(sql, default_schema=default_schema)
    structures = [
        await read_table_structure(conn, ref.schema, ref.name) for ref in refs
    ]
    return compute_schema_version(structures)
