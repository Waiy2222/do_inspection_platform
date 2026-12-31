"""阶段 2 沙箱工具：sandbox_try_change / sandbox_explain_analyze / sandbox_run_sql。

约定：
- 沙箱连接由 SessionRunner 放进 ToolContext.sandbox_conn，且已开启外层事务；
- sandbox_try_change 在嵌套事务（SAVEPOINT）里执行改动，通过则 RELEASE，失败则回滚；
- 测量、结果集哈希比对与通过判定全部由确定性代码完成，结果写 proposal / attempt 表。
"""

from __future__ import annotations

import json
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg

from app.domain.attempt_verdict import evaluate_attempt
from app.domain.proposal_contract import (
    ProposalContractError,
    parse_proposal,
    review_readonly_select,
)
from app.domain.result_hash import ResultSetTooLargeError
from app.domain.sandbox_policy import sandbox_database_name
from app.domain.schema_version import SchemaParseError, extract_table_refs
from app.domain.stats_validation import has_placeholders
from app.infra.agent_store import fetch_task_evidence_ids
from app.infra.benchmark import run_benchmark
from app.infra.explain import PLAN_SOURCE_SANDBOX_ANALYZE, explain_analyze
from app.infra.sandbox_store import (
    count_task_attempts,
    fetch_latest_attempt,
    insert_attempt,
    insert_proposal,
)
from app.tools.base import ToolContext, ToolResult, ToolSpec

SANDBOX_RUN_SQL_MAX_ROWS = 100
SANDBOX_RUN_SQL_MAX_VALUE_LEN = 500
SANDBOX_STATEMENT_TIMEOUT = "30s"


def _sandbox_target(ctx: ToolContext) -> dict[str, Any]:
    return {"db": sandbox_database_name(ctx.task_id), "sandbox": True}


def _check_sandbox_ready(
    ctx: ToolContext,
) -> tuple[asyncpg.Connection | None, str | None]:
    conn = ctx.sandbox_conn
    if conn is None:
        return None, "沙箱尚未就绪：sandbox_conn 为空"
    if conn.is_closed():
        return None, "沙箱连接已关闭"
    if not conn.is_in_transaction():
        return None, "沙箱工具必须在已开启的沙箱事务内执行"
    return conn, None


def _current_query_sql(ctx: ToolContext) -> str:
    return ctx.sandbox_query_sql or ctx.explain_sql


def _params_for(
    sql: str, parameters: tuple[tuple[str, str], ...] | None
) -> tuple[tuple[str, str], ...] | None:
    """SQL 没有占位符时不要传参数（比如改写成内联字面量的 rewrite_sql）。"""
    if parameters is None:
        return None
    return parameters if has_placeholders(sql) else None


def _original_tables(ctx: ToolContext):
    for candidate in (ctx.explain_sql, ctx.query_sql):
        if not candidate:
            continue
        try:
            return extract_table_refs(
                candidate, default_schema=ctx.default_schema
            )
        except SchemaParseError:
            continue
    raise ValueError("无法解析原查询 SQL，无法确定允许修改的表")


def _json_safe(value: Any) -> Any:
    if isinstance(value, str):
        if len(value) > SANDBOX_RUN_SQL_MAX_VALUE_LEN:
            return value[:SANDBOX_RUN_SQL_MAX_VALUE_LEN] + "...(truncated)"
        return value
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


# ------------------------------------------------------------- sandbox_try_change


async def sandbox_try_change(
    ctx: ToolContext,
    *,
    kind: str,
    sql: str,
    hypothesis: str,
    evidence_refs: list[int],
    target: dict[str, Any] | None = None,
    previous_attempt_id: int | None = None,
    adjustment: str | None = None,
) -> ToolResult:
    input_data: dict[str, Any] = {
        "kind": kind,
        "sql": sql,
        "hypothesis": hypothesis,
        "evidence_refs": evidence_refs,
    }
    if target is not None:
        input_data["target"] = target
    if previous_attempt_id is not None:
        input_data["previous_attempt_id"] = previous_attempt_id
    if adjustment is not None:
        input_data["adjustment"] = adjustment
    target_info = _sandbox_target(ctx)

    def error(message: str) -> ToolResult:
        return ToolResult(
            payload={},
            target=target_info,
            input_data=input_data,
            status="error",
            error=message,
        )

    conn, ready_error = _check_sandbox_ready(ctx)
    if conn is None:
        return error(ready_error or "沙箱尚未就绪")
    if ctx.session_id is None:
        return error("缺少 session_id，无法记录 proposal / attempt")

    proposal_payload: dict[str, Any] = {
        "contract_version": 1,
        "kind": kind,
        "sql": sql,
        "rationale": hypothesis,
        "evidence_refs": evidence_refs,
    }
    if target is not None:
        proposal_payload["target"] = target
    try:
        original_tables = _original_tables(ctx)
    except ValueError as exc:
        return error(str(exc))
    allowed_evidence_ids = await fetch_task_evidence_ids(
        ctx.meta_conn, ctx.task_id
    )
    try:
        decision = parse_proposal(
            json.dumps(proposal_payload, ensure_ascii=False),
            allowed_evidence_ids=allowed_evidence_ids,
            original_tables=original_tables,
            default_schema=ctx.default_schema,
        )
    except ProposalContractError as exc:
        return error(str(exc))

    attempts_used = await count_task_attempts(ctx.meta_conn, ctx.task_id)
    if attempts_used >= ctx.max_sandbox_changes:
        return error(
            f"改动次数已用完（{attempts_used}/{ctx.max_sandbox_changes}），"
            "不能再执行改动，请直接输出最终 JSON"
        )
    latest = await fetch_latest_attempt(ctx.meta_conn, ctx.task_id)
    if latest is not None and latest.verdict == "fail":
        if previous_attempt_id is None:
            return error(
                f"上一轮 attempt #{latest.id} 未通过，再次改动必须提供 "
                "previous_attempt_id 和 adjustment"
            )
        if previous_attempt_id != latest.id:
            return error(
                f"previous_attempt_id 必须是上一轮未通过的 attempt id"
                f"（#{latest.id}），收到 #{previous_attempt_id}"
            )
        if not (adjustment or "").strip():
            return error(
                "上一轮未通过时 adjustment 不能为空，请说明根据上轮结果做了哪些调整"
            )
    elif previous_attempt_id is not None:
        if latest is None or previous_attempt_id != latest.id:
            latest_text = f"最新为 #{latest.id}" if latest is not None else "尚无 attempt"
            return error(
                f"previous_attempt_id（#{previous_attempt_id}）不是最新一轮 "
                f"attempt 的 id（{latest_text}）"
            )
    round_no = latest.round_no + 1 if latest is not None else 1

    current_sql = _current_query_sql(ctx)
    baseline_params = _params_for(current_sql, ctx.parameters)
    try:
        baseline = await run_benchmark(
            conn,
            current_sql,
            parameters=baseline_params,
            warmup=ctx.warmup,
            samples=ctx.samples,
        )
    except ResultSetTooLargeError as exc:
        return error(f"改前结果集超过行数上限，无法自动验证：{exc}")
    except (asyncpg.PostgresError, ValueError) as exc:
        return error(f"改前基准测量失败：{exc}")

    is_rewrite = decision.kind == "rewrite_sql"
    after_sql = decision.sql if is_rewrite else current_sql
    after_params = _params_for(after_sql, ctx.parameters)
    savepoint = conn.transaction()
    await savepoint.start()
    try:
        if not is_rewrite:
            await conn.execute(decision.sql)
        after = await run_benchmark(
            conn,
            after_sql,
            parameters=after_params,
            warmup=ctx.warmup,
            samples=ctx.samples,
        )
    except ResultSetTooLargeError as exc:
        await savepoint.rollback()
        return error(f"改后结果集超过行数上限，不自动判通过：{exc}")
    except (asyncpg.PostgresError, ValueError) as exc:
        await savepoint.rollback()
        return error(f"沙箱执行改动失败：{type(exc).__name__}: {exc}")
    except Exception:
        await savepoint.rollback()
        raise

    hash_match = baseline.result_hash == after.result_hash
    outcome = evaluate_attempt(
        baseline_p50_ms=baseline.p50_ms,
        baseline_p95_ms=baseline.p95_ms,
        after_p50_ms=after.p50_ms,
        after_p95_ms=after.p95_ms,
        hash_before=baseline.result_hash,
        hash_after=after.result_hash,
        pass_threshold=ctx.pass_threshold,
    )

    try:
        proposal_id = await insert_proposal(
            ctx.meta_conn,
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            decision=decision,
            raw=input_data,
        )
        attempt_id = await insert_attempt(
            ctx.meta_conn,
            task_id=ctx.task_id,
            proposal_id=proposal_id,
            session_id=ctx.session_id,
            round_no=round_no,
            sql_before=current_sql,
            sql_after=after_sql,
            warmup=ctx.warmup,
            samples=ctx.samples,
            baseline_p50_ms=baseline.p50_ms,
            baseline_p95_ms=baseline.p95_ms,
            after_p50_ms=after.p50_ms,
            after_p95_ms=after.p95_ms,
            p50_improvement=outcome.p50_improvement,
            p95_improvement=outcome.p95_improvement,
            hash_before=baseline.result_hash,
            hash_after=after.result_hash,
            hash_match=hash_match,
            row_count=after.row_count,
            verdict=outcome.verdict,
            failure_reason=outcome.failure_reason,
        )
    except Exception:
        await savepoint.rollback()
        raise

    if outcome.verdict == "pass":
        await savepoint.commit()
        if is_rewrite:
            ctx.sandbox_query_sql = decision.sql
    else:
        await savepoint.rollback()

    changes_used = attempts_used + 1
    return ToolResult(
        payload={
            "passed": outcome.verdict == "pass",
            "verdict": outcome.verdict,
            "attempt_id": attempt_id,
            "proposal_id": proposal_id,
            "round_no": round_no,
            "failure_reason": outcome.failure_reason,
            "baseline_p50_ms": baseline.p50_ms,
            "baseline_p95_ms": baseline.p95_ms,
            "after_p50_ms": after.p50_ms,
            "after_p95_ms": after.p95_ms,
            "p50_improvement": outcome.p50_improvement,
            "p95_improvement": outcome.p95_improvement,
            "hash_match": hash_match,
            "row_count": after.row_count,
            "remaining_changes": max(0, ctx.max_sandbox_changes - changes_used),
            "remaining_rounds": max(0, ctx.max_rounds - round_no),
        },
        target=target_info,
        input_data=input_data,
    )


# --------------------------------------------------------- sandbox_explain_analyze


async def sandbox_explain_analyze(ctx: ToolContext) -> ToolResult:
    target_info = _sandbox_target(ctx)
    conn, ready_error = _check_sandbox_ready(ctx)
    if conn is None:
        return ToolResult(
            payload={},
            target=target_info,
            input_data={},
            status="error",
            error=ready_error or "沙箱尚未就绪",
        )
    sql = _current_query_sql(ctx)
    params = _params_for(sql, ctx.parameters)
    savepoint = conn.transaction()
    await savepoint.start()
    try:
        await conn.execute(
            f"SET LOCAL statement_timeout = '{SANDBOX_STATEMENT_TIMEOUT}'"
        )
        plan = await explain_analyze(conn, sql, parameters=params)
    except (asyncpg.PostgresError, ValueError) as exc:
        await savepoint.rollback()
        return ToolResult(
            payload={},
            target=target_info,
            input_data={},
            status="error",
            error=f"沙箱 EXPLAIN ANALYZE 失败：{exc}",
        )
    except Exception:
        await savepoint.rollback()
        raise
    await savepoint.rollback()
    if plan is None:
        return ToolResult(
            payload={},
            target=target_info,
            input_data={},
            status="error",
            error="EXPLAIN ANALYZE 没有返回计划",
        )
    return ToolResult(
        payload={
            "plan_source": PLAN_SOURCE_SANDBOX_ANALYZE,
            "sql": sql,
            "plan": plan,
        },
        target=target_info,
        input_data={},
    )


# --------------------------------------------------------------- sandbox_run_sql


async def sandbox_run_sql(ctx: ToolContext, *, sql: str) -> ToolResult:
    input_data = {"sql": sql}
    target_info = _sandbox_target(ctx)

    def error(message: str) -> ToolResult:
        return ToolResult(
            payload={},
            target=target_info,
            input_data=input_data,
            status="error",
            error=message,
        )

    conn, ready_error = _check_sandbox_ready(ctx)
    if conn is None:
        return error(ready_error or "沙箱尚未就绪")
    try:
        reviewed = review_readonly_select(
            sql, default_schema=ctx.default_schema
        )
    except ProposalContractError as exc:
        return error(str(exc))

    body = reviewed.rstrip().rstrip(";")
    wrapped = (
        f"SELECT * FROM ({body}) AS _sandbox_read "
        f"LIMIT {SANDBOX_RUN_SQL_MAX_ROWS + 1}"
    )
    savepoint = conn.transaction()
    await savepoint.start()
    try:
        await conn.execute(
            f"SET LOCAL statement_timeout = '{SANDBOX_STATEMENT_TIMEOUT}'"
        )
        stmt = await conn.prepare(wrapped)
        rows = await stmt.fetch()
        columns = [attr.name for attr in stmt.get_attributes()]
    except (asyncpg.PostgresError, ValueError, TypeError) as exc:
        await savepoint.rollback()
        return error(f"沙箱查询失败：{exc}")
    except Exception:
        await savepoint.rollback()
        raise
    await savepoint.rollback()

    truncated = len(rows) > SANDBOX_RUN_SQL_MAX_ROWS
    rows = rows[:SANDBOX_RUN_SQL_MAX_ROWS]
    records = [
        {column: _json_safe(value) for column, value in zip(columns, row)}
        for row in rows
    ]
    return ToolResult(
        payload={
            "columns": columns,
            "rows": records,
            "row_count": len(records),
            "truncated": truncated,
        },
        target=target_info,
        input_data=input_data,
    )


SANDBOX_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="sandbox_try_change",
        description=(
            "在沙箱里提交一处优化改动（建索引 / 改写 SQL / ANALYZE）并立刻验证效果。"
            "先按契约校验 SQL，再在保存点内执行改动，由平台代码跑改前/改后基准测试、"
            "比对结果集哈希并判定是否通过；不通过会自动回滚本次改动。"
            "返回是否通过、改前/改后 P50/P95、降幅、哈希是否一致、失败原因、attempt_id、"
            "剩余轮数与剩余改动次数。上一轮未通过时，必须带上轮 attempt_id 与 adjustment。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["add_index", "rewrite_sql", "analyze"],
                    "description": "改动类型",
                },
                "sql": {
                    "type": "string",
                    "description": "一条完整的改动 SQL（CREATE INDEX / SELECT / ANALYZE 表）",
                },
                "hypothesis": {
                    "type": "string",
                    "description": "为什么这么改（对应方案的 rationale）",
                },
                "evidence_refs": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "minItems": 1,
                    "description": "支撑这处改动的 evidence id 列表",
                },
                "target": {
                    "type": "object",
                    "properties": {
                        "schema": {"type": "string"},
                        "table": {"type": "string"},
                    },
                    "required": ["table"],
                    "additionalProperties": False,
                    "description": "可选：改动涉及的表（与 SQL 交叉核对）",
                },
                "previous_attempt_id": {
                    "type": "integer",
                    "description": "上一轮未通过的 attempt id（上一轮失败时必填）",
                },
                "adjustment": {
                    "type": "string",
                    "description": "根据上轮测量结果或错误做的调整（上一轮失败时必填）",
                },
            },
            "required": ["kind", "sql", "hypothesis", "evidence_refs"],
            "additionalProperties": False,
        },
        handler=sandbox_try_change,
    ),
    ToolSpec(
        name="sandbox_explain_analyze",
        description=(
            "在沙箱里对当前查询执行 EXPLAIN ANALYZE（会真实执行），"
            "返回真实行数、循环次数、每步耗时与当前生效的改动，用于判断下一步改哪里。"
            "不需要参数。"
        ),
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
        handler=sandbox_explain_analyze,
    ),
    ToolSpec(
        name="sandbox_run_sql",
        description=(
            "在沙箱里执行一条只读 SELECT 查询（有行数上限），比如抽样看数据分布；"
            "不能修改数据或结构，也不允许行锁/多语句。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "sql": {
                    "type": "string",
                    "description": "一条只读 SELECT 语句",
                },
            },
            "required": ["sql"],
            "additionalProperties": False,
        },
        handler=sandbox_run_sql,
    ),
)

SANDBOX_TOOLS_BY_NAME: dict[str, ToolSpec] = {
    spec.name: spec for spec in SANDBOX_TOOLS
}


def get_sandbox_tool(name: str) -> ToolSpec | None:
    return SANDBOX_TOOLS_BY_NAME.get(name)


def sandbox_tool_schemas() -> list[dict[str, Any]]:
    return [spec.openai_schema() for spec in SANDBOX_TOOLS]


def optimize_tool_schemas() -> list[dict[str, Any]]:
    """阶段 2 全部工具 schema（6 个只读诊断 + 3 个沙箱工具）。"""
    from app.tools.diagnostic import diagnostic_tool_schemas

    return diagnostic_tool_schemas() + sandbox_tool_schemas()


def get_optimize_tool(name: str) -> ToolSpec | None:
    from app.tools.diagnostic import get_diagnostic_tool

    return get_sandbox_tool(name) or get_diagnostic_tool(name)
