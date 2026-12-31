"""把慢查询日志里的原始参数文本绑定成 asyncpg 可执行的 Python 值。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import asyncpg

_SQL_TYPE_NAMES = """
SELECT oid, format_type(oid, NULL) AS name
FROM pg_type
WHERE oid = ANY($1::oid[])
"""


def unwrap_log_literal(raw: str) -> str | None:
    """日志里 Parameters 的文本形态 → PG 类型输入文本（NULL 用 None 表示）。"""
    if raw == "NULL":
        return None
    if len(raw) >= 2 and raw[0] == "'" and raw[-1] == "'":
        return raw[1:-1].replace("''", "'")
    return raw


async def fetch_type_names(
    conn: asyncpg.Connection, param_types: Sequence[asyncpg.Type]
) -> list[str]:
    if not param_types:
        return []
    rows = await conn.fetch(_SQL_TYPE_NAMES, [t.oid for t in param_types])
    by_oid = {row["oid"]: row["name"] for row in rows}
    return [by_oid[t.oid] for t in param_types]


async def convert_text_values(
    conn: asyncpg.Connection,
    type_names: Sequence[str],
    texts: Sequence[str | None],
) -> tuple[Any, ...]:
    """借用 PG 的类型输入函数把文本转成对应类型的 Python 值，供 asyncpg 绑定。"""
    if not type_names:
        return ()
    exprs = [
        f"(${index}::text)::{type_name}"
        for index, type_name in enumerate(type_names, start=1)
    ]
    row = await conn.fetchrow("SELECT " + ", ".join(exprs), *texts)
    return tuple(row)


async def resolve_bound_values(
    conn: asyncpg.Connection,
    stmt: asyncpg.prepared_stmt.PreparedStatement,
    parameters: Sequence[tuple[str, str]] | None,
) -> tuple[Any, ...]:
    """按 prepared statement 的参数类型，把日志原始参数文本转成可绑定值。"""
    param_types = stmt.get_parameters()
    if parameters is None:
        if param_types:
            raise ValueError(f"SQL 有 {len(param_types)} 个占位符但没有提供参数")
        return ()
    raw_by_name: dict[str, str] = {}
    for name, raw in parameters:
        if not (name.startswith("$") and name[1:].isdigit()):
            raise ValueError(f"参数名不合法：{name!r}")
        raw_by_name[name] = raw
    expected = {f"${index}" for index in range(1, len(param_types) + 1)}
    if set(raw_by_name) != expected:
        raise ValueError(
            f"参数与 SQL 占位符不匹配：期望 {sorted(expected)}，实际 {sorted(raw_by_name)}"
        )
    type_names = await fetch_type_names(conn, param_types)
    texts = [
        unwrap_log_literal(raw_by_name[f"${index}"])
        for index in range(1, len(param_types) + 1)
    ]
    return await convert_text_values(conn, type_names, texts)
