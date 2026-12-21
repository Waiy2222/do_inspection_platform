"""目标库 EXPLAIN 读取层（I/O 层，只读）。

在链路里的位置：第 1 跳「发现」初筛之前（design 5.6 / 9.2）。
    SQL（+ 日志参数样本）
      → explain_query() / explain_generic_plan()  ← 本模块
      → ExplainResult(plan 树, plan_source)
      → app/domain/screening.py 的 ScreenInput.plan / ParamInfo

三种模式：
- 无参数：目标库普通 EXPLAIN → plan_source = prod_estimated
- 有 $n + 日志里的真实参数：prepare 拿参数类型 → 用 PG 自身的类型转换把日志文本
  （如 "'54321'"、"{1,2,3}"、NULL）变成绑定值 → EXPLAIN → prod_estimated
- 有 $n 但没参数：EXPLAIN (GENERIC_PLAN) → prod_generic
  asyncpg 走扩展协议必须先绑定实参，而绑了值 PG 就会按该值出计划（实测不是通用计划）；
  所以这条路径用 psql 的简单协议（不绑定任何参数）执行。

只做非 ANALYZE 的 EXPLAIN，不执行查询。拿不到计划（语法/权限/类型转换失败等）
返回 ExplainResult(None, None)，交给初筛 P1 判 cannot_screen/no_plan。
"""

import asyncio
import json
import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import asyncpg

from app.infra.target_stats import to_asyncpg_dsn

PLAN_SOURCE_ESTIMATED = "prod_estimated"
PLAN_SOURCE_GENERIC = "prod_generic"

_SQL_TYPE_NAMES = """
SELECT oid, format_type(oid, NULL) AS name
FROM pg_type
WHERE oid = ANY($1::oid[])
"""


@dataclass(frozen=True, slots=True)
class ExplainResult:
    """一次 EXPLAIN 的结果；plan 为顶层 {"Plan": {...}} 里的 Plan 节点。"""

    plan: dict[str, Any] | None
    plan_source: str | None


def _unwrap_log_literal(raw: str) -> str | None:
    """日志里 Parameters 的文本形态 → PG 类型输入文本（NULL 用 None 表示）。"""
    if raw == "NULL":
        return None
    if len(raw) >= 2 and raw[0] == "'" and raw[-1] == "'":
        return raw[1:-1].replace("''", "'")
    return raw


async def _fetch_type_names(
    conn: asyncpg.Connection, param_types: Sequence[asyncpg.Type]
) -> list[str]:
    if not param_types:
        return []
    rows = await conn.fetch(_SQL_TYPE_NAMES, [t.oid for t in param_types])
    by_oid = {row["oid"]: row["name"] for row in rows}
    return [by_oid[t.oid] for t in param_types]


async def _convert_values(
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


def _parse_plan(raw_json: Any) -> dict[str, Any] | None:
    if not isinstance(raw_json, str):
        return None
    try:
        parsed = json.loads(raw_json)
        plan = parsed[0]["Plan"]
    except (TypeError, ValueError, KeyError, IndexError):
        return None
    return plan if isinstance(plan, dict) else None


async def explain_query(
    conn: asyncpg.Connection,
    sql: str,
    *,
    parameters: Sequence[tuple[str, str]] | None = None,
) -> ExplainResult:
    """在目标库上执行 EXPLAIN (VERBOSE, FORMAT JSON)，返回 Plan 树与来源。

    parameters: 日志里的原始参数元组（("$1", "'54321'"), ...）；给定时按真实参数
    估算（prod_estimated），参数名必须恰好覆盖 SQL 里的 $1..$n。占位符查询没有
    参数时不要调用本函数，改用 explain_generic_plan。
    """
    explain_sql = f"EXPLAIN (VERBOSE, FORMAT JSON) {sql}"

    try:
        stmt = await conn.prepare(explain_sql)
        param_types = stmt.get_parameters()

        if parameters is None:
            if param_types:
                return ExplainResult(plan=None, plan_source=None)
            raw_json = await stmt.fetchval()
        else:
            raw_by_name: dict[str, str] = {}
            for name, raw in parameters:
                if not (name.startswith("$") and name[1:].isdigit()):
                    return ExplainResult(plan=None, plan_source=None)
                raw_by_name[name] = raw
            expected = {f"${index}" for index in range(1, len(param_types) + 1)}
            if set(raw_by_name) != expected:
                return ExplainResult(plan=None, plan_source=None)

            type_names = await _fetch_type_names(conn, param_types)
            texts = [
                _unwrap_log_literal(raw_by_name[f"${index}"])
                for index in range(1, len(param_types) + 1)
            ]
            values = await _convert_values(conn, type_names, texts)
            raw_json = await stmt.fetchval(*values)
    except asyncpg.PostgresError:
        return ExplainResult(plan=None, plan_source=None)

    plan = _parse_plan(raw_json)
    if plan is None:
        return ExplainResult(plan=None, plan_source=None)
    return ExplainResult(plan=plan, plan_source=PLAN_SOURCE_ESTIMATED)


async def explain_generic_plan(dsn: str, sql: str) -> ExplainResult:
    """用简单协议（psql 子进程）执行 EXPLAIN (GENERIC_PLAN)，参数保持未绑定。"""
    psql = shutil.which("psql")
    if psql is None:
        return ExplainResult(plan=None, plan_source=None)

    explain_sql = f"EXPLAIN (VERBOSE, FORMAT JSON, GENERIC_PLAN) {sql}"
    env = dict(os.environ, PGCLIENTENCODING="UTF8")
    try:
        proc = await asyncio.create_subprocess_exec(
            psql,
            "-X",
            "-q",
            "-A",
            "-t",
            "-v",
            "ON_ERROR_STOP=1",
            "--dbname",
            to_asyncpg_dsn(dsn),
            "-f",
            "-",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        stdout, _stderr = await proc.communicate(explain_sql.encode("utf-8"))
    except OSError:
        return ExplainResult(plan=None, plan_source=None)

    if proc.returncode != 0:
        return ExplainResult(plan=None, plan_source=None)
    plan = _parse_plan(stdout.decode("utf-8", errors="replace"))
    if plan is None:
        return ExplainResult(plan=None, plan_source=None)
    return ExplainResult(plan=plan, plan_source=PLAN_SOURCE_GENERIC)
