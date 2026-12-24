"""第 2 跳 6 个只读诊断工具（只回事实，不下结论；每次调用写一行 evidence）。"""

from typing import Any

from pglast.parser import ParseError

from app.domain.filter_analysis import (
    FilterParseError,
    analysis_to_dict,
    analyze_filter_expression,
)
from app.infra.explain import (
    ExplainResult,
    explain_generic_plan,
    explain_query as explain_query_infra,
)
from app.tools.base import ToolContext, ToolResult, ToolSpec, iso

_TRUNCATE_LEN = 500


def _truncate(value: str | None, limit: int = _TRUNCATE_LEN) -> str | None:
    if value is None:
        return None
    if len(value) <= limit:
        return value
    return value[:limit] + "...(truncated)"


def _as_str(value: Any) -> Any:
    """asyncpg 的 "char" 类型（如 relkind）会返回 bytes，转成字符串。"""
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return value


async def _run_explain(ctx: ToolContext) -> ExplainResult:
    """按会话参数协议选 EXPLAIN 方式（真实参数估算 / 普通估算 / 通用计划）。"""
    if ctx.use_generic:
        if not ctx.target_database_url:
            raise ValueError("通用计划需要 target_database_url")
        return await explain_generic_plan(ctx.target_database_url, ctx.explain_sql)
    if ctx.parameters:
        return await explain_query_infra(
            ctx.target_conn, ctx.explain_sql, parameters=ctx.parameters
        )
    return await explain_query_infra(ctx.target_conn, ctx.explain_sql)


def _explain_input(ctx: ToolContext) -> dict[str, Any]:
    return {
        "sql": ctx.explain_sql,
        "parameters": dict(ctx.parameters) if ctx.parameters else None,
        "plan_source": "prod_generic" if ctx.use_generic else "prod_estimated",
    }


# ---------------------------------------------------------------- collect_stats


async def collect_stats(ctx: ToolContext) -> ToolResult:
    row = await ctx.target_conn.fetchrow(
        """
        SELECT
            count(*)::int AS stat_rows,
            COALESCE(sum(calls), 0)::bigint AS calls,
            COALESCE(sum(total_exec_time), 0)::float8 AS total_ms,
            CASE WHEN COALESCE(sum(calls), 0) > 0
                 THEN (sum(total_exec_time) / sum(calls))::float8
                 ELSE 0::float8 END AS mean_ms,
            CASE WHEN COALESCE(sum(calls), 0) > 0
                 THEN sqrt(greatest(
                     sum(calls * (stddev_exec_time * stddev_exec_time
                                  + mean_exec_time * mean_exec_time)) / sum(calls)
                     - (sum(total_exec_time) / sum(calls)) ^ 2, 0))::float8
                 ELSE 0::float8 END AS stddev_ms,
            COALESCE(min(min_exec_time), 0)::float8 AS min_ms,
            COALESCE(max(max_exec_time), 0)::float8 AS max_ms,
            COALESCE(sum(rows), 0)::bigint AS rows,
            COALESCE(sum(shared_blks_hit), 0)::bigint AS shared_blks_hit,
            COALESCE(sum(shared_blks_read), 0)::bigint AS shared_blks_read,
            COALESCE(sum(temp_blks_written), 0)::bigint AS temp_blks_written,
            max(query) AS query_text
        FROM pg_stat_statements
        WHERE queryid = $1
          AND dbid = (
              SELECT oid FROM pg_database WHERE datname = current_database()
          )
        """,
        ctx.queryid,
    )
    stats_reset = await ctx.target_conn.fetchval(
        "SELECT stats_reset FROM pg_stat_statements_info"
    )
    payload: dict[str, Any] = {
        "queryid": ctx.queryid,
        "found": bool(row["stat_rows"]),
        "stats_reset": iso(stats_reset),
    }
    if row["stat_rows"]:
        payload.update(
            {
                "calls": row["calls"],
                "total_ms": row["total_ms"],
                "mean_ms": row["mean_ms"],
                "stddev_ms": row["stddev_ms"],
                "min_ms": row["min_ms"],
                "max_ms": row["max_ms"],
                "rows": row["rows"],
                "shared_blks_hit": row["shared_blks_hit"],
                "shared_blks_read": row["shared_blks_read"],
                "temp_blks_written": row["temp_blks_written"],
                "query_text": row["query_text"],
            }
        )
    return ToolResult(
        payload=payload,
        target={"db": ctx.db_name},
        input_data={"queryid": ctx.queryid},
    )


# ----------------------------------------------------------------- explain_query


async def explain_query_tool(ctx: ToolContext) -> ToolResult:
    input_data = _explain_input(ctx)
    target = {"db": ctx.db_name}
    explain = await _run_explain(ctx)
    if explain.plan is None:
        return ToolResult(
            payload={},
            target=target,
            input_data=input_data,
            status="error",
            error="explain did not return a plan",
        )
    return ToolResult(
        payload={"plan_source": explain.plan_source, "plan": explain.plan},
        target=target,
        input_data=input_data,
    )


# ------------------------------------------------------------------ list_indexes


async def list_indexes(
    ctx: ToolContext, table: str, schema: str | None = None
) -> ToolResult:
    schema = schema or ctx.default_schema
    target = {"db": ctx.db_name, "schema": schema, "table": table}
    input_data = {"schema": schema, "table": table}
    exists = await ctx.target_conn.fetchval(
        """
        SELECT 1
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = $1 AND c.relname = $2
          AND c.relkind IN ('r', 'p', 'm', 'f')
        """,
        schema,
        table,
    )
    if exists is None:
        return ToolResult(
            payload={"table_exists": False, "indexes": []},
            target=target,
            input_data=input_data,
        )
    rows = await ctx.target_conn.fetch(
        """
        SELECT
            ic.relname AS index_name,
            pg_get_indexdef(i.indexrelid) AS definition,
            am.amname AS index_type,
            i.indisunique AS is_unique,
            i.indisvalid AS is_valid,
            i.indisprimary AS is_primary,
            pg_size_pretty(pg_relation_size(ic.oid)) AS size_pretty,
            pg_relation_size(ic.oid) AS size_bytes,
            ARRAY(
                SELECT pg_get_indexdef(i.indexrelid, k::int, true)
                FROM generate_series(1, i.indnkeyatts) AS k
            ) AS key_columns
        FROM pg_index i
        JOIN pg_class ic ON ic.oid = i.indexrelid
        JOIN pg_class tc ON tc.oid = i.indrelid
        JOIN pg_namespace n ON n.oid = tc.relnamespace
        JOIN pg_am am ON am.oid = ic.relam
        WHERE n.nspname = $1 AND tc.relname = $2
        ORDER BY ic.relname
        """,
        schema,
        table,
    )
    indexes = [
        {
            "index_name": row["index_name"],
            "definition": row["definition"],
            "key_columns": list(row["key_columns"] or []),
            "index_type": row["index_type"],
            "is_unique": row["is_unique"],
            "is_valid": row["is_valid"],
            "is_primary": row["is_primary"],
            "size_pretty": row["size_pretty"],
            "size_bytes": row["size_bytes"],
        }
        for row in rows
    ]
    return ToolResult(
        payload={"table_exists": True, "indexes": indexes},
        target=target,
        input_data=input_data,
    )


# ------------------------------------------------------------------ table_stats


async def table_stats(
    ctx: ToolContext, table: str, schema: str | None = None
) -> ToolResult:
    schema = schema or ctx.default_schema
    target = {"db": ctx.db_name, "schema": schema, "table": table}
    input_data = {"schema": schema, "table": table}
    row = await ctx.target_conn.fetchrow(
        """
        SELECT
            c.reltuples::float8 AS reltuples,
            c.relpages,
            c.relkind,
            pg_relation_size(c.oid) AS size_bytes,
            pg_size_pretty(pg_relation_size(c.oid)) AS size_pretty,
            s.n_live_tup,
            s.n_dead_tup,
            s.last_analyze,
            s.last_autoanalyze,
            s.last_vacuum,
            s.last_autovacuum,
            s.n_mod_since_analyze
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid
        WHERE n.nspname = $1 AND c.relname = $2
          AND c.relkind IN ('r', 'p', 'm', 'f')
        """,
        schema,
        table,
    )
    if row is None:
        return ToolResult(
            payload={"exists": False},
            target=target,
            input_data=input_data,
        )
    return ToolResult(
        payload={
            "exists": True,
            "reltuples": row["reltuples"],
            "relpages": row["relpages"],
            "relkind": _as_str(row["relkind"]),
            "size_bytes": row["size_bytes"],
            "size_pretty": row["size_pretty"],
            "n_live_tup": row["n_live_tup"],
            "n_dead_tup": row["n_dead_tup"],
            "last_analyze": iso(row["last_analyze"]),
            "last_autoanalyze": iso(row["last_autoanalyze"]),
            "last_vacuum": iso(row["last_vacuum"]),
            "last_autovacuum": iso(row["last_autovacuum"]),
            "n_mod_since_analyze": row["n_mod_since_analyze"],
        },
        target=target,
        input_data=input_data,
    )


# ----------------------------------------------------------------- column_stats


async def column_stats(
    ctx: ToolContext,
    table: str,
    schema: str | None = None,
    columns: list[str] | None = None,
) -> ToolResult:
    schema = schema or ctx.default_schema
    target = {"db": ctx.db_name, "schema": schema, "table": table}
    input_data = {"schema": schema, "table": table, "columns": columns}
    rows = await ctx.target_conn.fetch(
        """
        SELECT
            a.attname,
            format_type(a.atttypid, a.atttypmod) AS data_type,
            s.null_frac::float8 AS null_frac,
            s.n_distinct::float8 AS n_distinct,
            s.most_common_vals::text AS most_common_vals,
            s.most_common_freqs::text AS most_common_freqs,
            s.histogram_bounds::text AS histogram_bounds,
            s.correlation::float8 AS correlation
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_stats s
          ON s.schemaname = n.nspname
         AND s.tablename = c.relname
         AND s.attname = a.attname
        WHERE n.nspname = $1 AND c.relname = $2
          AND a.attnum > 0 AND NOT a.attisdropped
          AND ($3::text[] IS NULL OR a.attname = ANY($3::text[]))
        ORDER BY a.attnum
        """,
        schema,
        table,
        columns,
    )
    result_columns = [
        {
            "column": row["attname"],
            "data_type": row["data_type"],
            "has_stats": row["null_frac"] is not None,
            "null_frac": row["null_frac"],
            "n_distinct": row["n_distinct"],
            "most_common_vals": _truncate(row["most_common_vals"]),
            "most_common_freqs": _truncate(row["most_common_freqs"]),
            "histogram_bounds": _truncate(row["histogram_bounds"]),
            "correlation": row["correlation"],
        }
        for row in rows
    ]
    return ToolResult(
        payload={"columns": result_columns},
        target=target,
        input_data=input_data,
    )


# ---------------------------------------------------- check_filter_expression


def _collect_plan_filters(
    plan: dict[str, Any],
) -> list[dict[str, Any]]:
    """从 EXPLAIN Plan 树里收集 Filter / Index Cond / Join Filter 及行数信息。"""
    collected: list[dict[str, Any]] = []

    def visit(node: dict[str, Any]) -> None:
        for key in ("Filter", "Index Cond", "Join Filter"):
            expr = node.get(key)
            if isinstance(expr, str) and expr.strip():
                collected.append(
                    {
                        "source": key,
                        "node_type": node.get("Node Type"),
                        "relation": node.get("Relation Name"),
                        "plan_rows": node.get("Plan Rows"),
                        "actual_rows": node.get("Actual Rows"),
                        "rows_removed_by_filter": node.get("Rows Removed by Filter"),
                        "expression": expr,
                    }
                )
        for child in node.get("Plans") or []:
            if isinstance(child, dict):
                visit(child)

    visit(plan)
    return collected


def _ratio(plan_rows: Any, actual_rows: Any) -> float | None:
    if isinstance(plan_rows, (int, float)) and isinstance(actual_rows, (int, float)):
        if actual_rows > 0:
            return plan_rows / actual_rows
    return None


async def check_filter_expression(
    ctx: ToolContext, expr: str | None = None
) -> ToolResult:
    target = {"db": ctx.db_name}
    input_data: dict[str, Any] = {"expr": expr}
    filters: list[dict[str, Any]] = []
    if expr is not None:
        try:
            analysis = analyze_filter_expression(expr)
        except (FilterParseError, ParseError) as exc:
            return ToolResult(
                payload={},
                target=target,
                input_data=input_data,
                status="error",
                error=str(exc),
            )
        filters.append(
            {
                "source": "user_input",
                "expression": expr,
                "analysis": analysis_to_dict(analysis),
                "plan_rows": None,
                "actual_rows": None,
                "rows_ratio": None,
            }
        )
        return ToolResult(payload={"filters": filters}, target=target, input_data=input_data)

    explain = await _run_explain(ctx)
    if explain.plan is None:
        return ToolResult(
            payload={},
            target=target,
            input_data=input_data,
            status="error",
            error="explain did not return a plan",
        )
    for item in _collect_plan_filters(explain.plan):
        try:
            analysis_dict = analysis_to_dict(
                analyze_filter_expression(item["expression"])
            )
            parse_error = None
        except (FilterParseError, ParseError) as exc:
            analysis_dict = None
            parse_error = str(exc)
        filters.append(
            {
                **item,
                "analysis": analysis_dict,
                "parse_error": parse_error,
                "rows_ratio": _ratio(item["plan_rows"], item["actual_rows"]),
            }
        )
    return ToolResult(
        payload={"plan_source": explain.plan_source, "filters": filters},
        target=target,
        input_data=input_data,
    )


DIAGNOSTIC_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="collect_stats",
        description=(
            "看这条查询目前的“体检成绩”：一共执行了多少次、每次平均/最慢/最快花多久、"
            "总共返回多少行、读了多少磁盘块、写了多少临时数据。不需要参数。"
        ),
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
        handler=collect_stats,
    ),
    ToolSpec(
        name="explain_query",
        description=(
            "看数据库打算怎么执行这条查询：是走索引还是全表扫描、每一步大概处理多少行、"
            "用了什么过滤条件。只做估算，不会真的执行查询。不需要参数。"
        ),
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
        handler=explain_query_tool,
    ),
    ToolSpec(
        name="list_indexes",
        description=(
            "看某张表已经建了哪些索引：建在哪些列或表达式上、是什么类型的索引、"
            "是不是主键/唯一索引、有没有失效、占多大空间。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "schema": {"type": "string", "description": "schema，不填默认 public"},
                "table": {"type": "string", "description": "表名"},
            },
            "required": ["table"],
            "additionalProperties": False,
        },
        handler=list_indexes,
    ),
    ToolSpec(
        name="table_stats",
        description=(
            "看某张表大概有多少行、占多大空间、最近一次统计信息（ANALYZE）是什么时候做的、"
            "有没有很多死行。用来判断表的统计信息是不是过期了。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "schema": {"type": "string", "description": "schema，不填默认 public"},
                "table": {"type": "string", "description": "表名"},
            },
            "required": ["table"],
            "additionalProperties": False,
        },
        handler=table_stats,
    ),
    ToolSpec(
        name="column_stats",
        description=(
            "看某张表某几列的数据长什么样：有多少个不同值、空值多不多、最常见的值有哪些、"
            "数据是不是集中在某一段。不指定 columns 就看整张表所有列。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "schema": {"type": "string", "description": "schema，不填默认 public"},
                "table": {"type": "string", "description": "表名"},
                "columns": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "只想看的列名（可选）",
                },
            },
            "required": ["table"],
            "additionalProperties": False,
        },
        handler=column_stats,
    ),
    ToolSpec(
        name="check_filter_expression",
        description=(
            "检查查询的过滤条件有没有会让索引用不上的写法：比如在列上套了函数"
            "（如 date(created_at)）、模糊匹配以 % 开头、发生了隐式类型转换。"
            "不传 expr 时，会自动查看这条查询执行计划里的过滤条件并逐个检查。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "expr": {
                    "type": "string",
                    "description": "可选：要分析的 WHERE/Filter 表达式",
                },
            },
            "required": [],
            "additionalProperties": False,
        },
        handler=check_filter_expression,
    ),
)

DIAGNOSTIC_TOOLS_BY_NAME: dict[str, ToolSpec] = {
    spec.name: spec for spec in DIAGNOSTIC_TOOLS
}


def get_diagnostic_tool(name: str) -> ToolSpec | None:
    return DIAGNOSTIC_TOOLS_BY_NAME.get(name)


def diagnostic_tool_schemas() -> list[dict[str, Any]]:
    return [spec.openai_schema() for spec in DIAGNOSTIC_TOOLS]
