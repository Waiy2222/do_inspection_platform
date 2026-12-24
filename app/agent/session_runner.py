"""第 2 跳「诊断」会话运行器：开场预读 → tool-use 循环 → 诊断契约校验落库。

范围（阶段 1）：
- 建 session、按 seq 写会话事件（session/started、context/built、llm/request、
  llm/response、tool/call、tool/result、diagnosis/produced、session/finished）；
- 预读基础事实（collect_stats / explain_query / list_indexes / table_stats /
  check_filter_expression）写入 evidence；
- 调 LLM 做 tool-use 循环（只读诊断工具，有工具调用上限）；
- 最终回复按诊断契约校验，通过后写 diagnosis；不合法回喂重试 1 次。
"""

import hashlib
import json
from dataclasses import dataclass
from typing import Any

import asyncpg

from app.agent.prompts import PHASE1_SYSTEM, PROMPT_VERSION
from app.domain.diagnosis_contract import (
    DiagnosisContractError,
    DiagnosisDecision,
    parse_diagnosis_response,
)
from app.domain.events import EventType
from app.domain.screening import single_scan_relation
from app.infra.agent_store import (
    AgentTaskContext,
    create_session,
    fetch_agent_task_context,
    fetch_task_evidence_ids,
    finish_session,
    insert_diagnosis,
    resolve_task_run_id,
)
from app.infra.discovery_store import insert_event, insert_evidence
from app.infra.llm.base import LLMClient
from app.tools.base import TOOL_VERSION, ToolContext, execute_tool
from app.tools.diagnostic import diagnostic_tool_schemas, get_diagnostic_tool

DEFAULT_TOOL_CALL_LIMIT = 8


@dataclass(frozen=True, slots=True)
class DiagnosisSessionOutcome:
    session_id: int
    status: str  # completed | failed
    diagnosis_id: int | None = None
    diagnosis: dict[str, Any] | None = None
    plan: list[dict[str, Any]] | None = None
    error_kind: str | None = None
    error_detail: str | None = None
    llm_calls: int = 0
    tool_calls_used: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0


class _SessionEvents:
    """同一 session 内 seq 从 1 连续递增的事件写入器。"""

    def __init__(
        self,
        conn: asyncpg.Connection,
        *,
        session_id: int,
        task_id: int,
        card_id: int,
        run_id: int,
    ) -> None:
        self._conn = conn
        self._session_id = session_id
        self._task_id = task_id
        self._card_id = card_id
        self._run_id = run_id
        self.seq = 0

    async def emit(
        self, event_type: EventType | str, payload: dict[str, Any] | None = None
    ) -> int:
        self.seq += 1
        return await insert_event(
            self._conn,
            event_type=event_type,
            run_id=self._run_id,
            card_id=self._card_id,
            task_id=self._task_id,
            session_id=self._session_id,
            seq=self.seq,
            payload=payload or {},
        )


def _tool_schema_hash(schemas: list[dict[str, Any]]) -> str:
    canonical = json.dumps(
        schemas, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _build_explain_settings(
    task: AgentTaskContext,
) -> tuple[str, tuple[tuple[str, str], ...] | None, bool]:
    """按 snapshot.params_source 决定 EXPLAIN 用真实参数 / 直接 / 通用计划。"""
    if task.params_source == "log_sample":
        samples = (task.snapshot_params or {}).get("samples") or []
        sample = samples[0] if samples else None
        if not isinstance(sample, dict):
            return task.sql_text, None, True
        explain_sql = str(sample.get("sql") or task.sql_text)
        raw_parameters = sample.get("parameters") or {}
        parameters = (
            tuple((str(key), str(value)) for key, value in raw_parameters.items())
            if raw_parameters
            else None
        )
        return explain_sql, parameters, False
    if task.params_source == "not_required":
        return task.sql_text, None, False
    return task.sql_text, None, True


def _parameter_preview(task: AgentTaskContext) -> list[dict[str, Any]]:
    if task.params_source != "log_sample":
        return []
    samples = (task.snapshot_params or {}).get("samples") or []
    preview: list[dict[str, Any]] = []
    for sample in samples[:3]:
        if isinstance(sample, dict):
            preview.append(
                {
                    "sql": sample.get("sql"),
                    "parameters": sample.get("parameters"),
                }
            )
    return preview


async def _preload_base_facts(ctx: ToolContext) -> list[dict[str, Any]]:
    """代码先把最常见的基础事实读一遍（每条都写 evidence）。"""
    results: list[dict[str, Any]] = []

    async def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        spec = get_diagnostic_tool(name)
        assert spec is not None
        result = await execute_tool(spec, ctx, arguments)
        results.append(result)
        return result

    await call("collect_stats", {})
    explain_result = await call("explain_query", {})
    if explain_result.get("ok"):
        await call("check_filter_expression", {})
        plan = explain_result["result"].get("plan")
        relation = single_scan_relation(plan) if isinstance(plan, dict) else None
        if relation is not None:
            schema, table = relation
            await call("list_indexes", {"schema": schema, "table": table})
            await call("table_stats", {"schema": schema, "table": table})
    return results


def _opening_payload(
    task: AgentTaskContext,
    preload_results: list[dict[str, Any]],
    *,
    tool_limit: int,
) -> dict[str, Any]:
    preloaded = []
    for item in preload_results:
        entry: dict[str, Any] = {
            "evidence_id": item.get("evidence_id"),
            "tool": item.get("tool"),
            "ok": item.get("ok"),
        }
        if item.get("ok"):
            entry["result"] = item.get("result")
        else:
            entry["error"] = item.get("error")
        preloaded.append(entry)
    return {
        "task": {
            "db": task.db_id,
            "queryid": task.queryid,
            "sql": task.sql_text,
            "params_source": task.params_source,
            "parameter_samples": _parameter_preview(task),
        },
        "preloaded": preloaded,
        "budget": {"max_tool_calls": tool_limit},
        "note": (
            "preloaded 里的条目来自本任务的只读工具调用，可以直接把它们的 evidence_id "
            "写进最终 JSON 的 evidence_refs。"
        ),
    }


async def _fail_session(
    conn: asyncpg.Connection,
    events: _SessionEvents,
    session_id: int,
    *,
    error_kind: str,
    error_detail: str,
    llm_calls: int,
    tool_calls_used: int,
    prompt_tokens: int,
    completion_tokens: int,
) -> DiagnosisSessionOutcome:
    await finish_session(
        conn,
        session_id,
        status="failed",
        error_kind=error_kind,
        error_detail=error_detail,
    )
    await events.emit(
        EventType.SESSION_FINISHED,
        {"status": "failed", "error_kind": error_kind, "error_detail": error_detail},
    )
    return DiagnosisSessionOutcome(
        session_id=session_id,
        status="failed",
        error_kind=error_kind,
        error_detail=error_detail,
        llm_calls=llm_calls,
        tool_calls_used=tool_calls_used,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )


async def run_diagnosis_session(
    meta_conn: asyncpg.Connection,
    target_conn: asyncpg.Connection,
    *,
    task_id: int,
    llm_client: LLMClient,
    target_database_url: str,
    model: str | None = None,
    max_llm_calls: int | None = None,
) -> DiagnosisSessionOutcome:
    """对一个 task 跑阶段 1（只读取证 + 诊断），返回会话结果。"""
    task = await fetch_agent_task_context(meta_conn, task_id)
    run_id = await resolve_task_run_id(meta_conn, task_id)
    session_id = await create_session(meta_conn, task_id=task_id, kind="diagnosis")
    events = _SessionEvents(
        meta_conn,
        session_id=session_id,
        task_id=task_id,
        card_id=task.card_id,
        run_id=run_id,
    )
    await events.emit(EventType.SESSION_STARTED, {"kind": "diagnosis"})

    configured_limit = task.config.get("tool_call_limit_diagnosis")
    tool_limit = (
        configured_limit
        if isinstance(configured_limit, int) and configured_limit > 0
        else DEFAULT_TOOL_CALL_LIMIT
    )
    request_model = model or task.config.get("model")

    server_version: str | None = None
    try:
        server_version = await target_conn.fetchval("SHOW server_version")
    except asyncpg.PostgresError:
        server_version = None

    explain_sql, parameters, use_generic = _build_explain_settings(task)
    ctx = ToolContext(
        meta_conn=meta_conn,
        target_conn=target_conn,
        run_id=run_id,
        card_id=task.card_id,
        task_id=task_id,
        queryid=task.queryid,
        db_name=task.db_id,
        query_sql=task.sql_text,
        explain_sql=explain_sql,
        parameters=parameters,
        use_generic=use_generic,
        target_database_url=target_database_url,
        server_version=server_version,
    )

    preload_results = await _preload_base_facts(ctx)
    preloaded_evidence_ids = [
        item["evidence_id"]
        for item in preload_results
        if item.get("evidence_id") is not None
    ]

    tool_schemas = diagnostic_tool_schemas()
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": PHASE1_SYSTEM},
        {
            "role": "user",
            "content": json.dumps(
                _opening_payload(task, preload_results, tool_limit=tool_limit),
                ensure_ascii=False,
            ),
        },
    ]
    await events.emit(
        EventType.CONTEXT_BUILT,
        {
            "phase": "diagnosis",
            "prompt_version": PROMPT_VERSION,
            "tool_schema_hash": _tool_schema_hash(tool_schemas),
            "evidence_ids": preloaded_evidence_ids,
            "message_count": len(messages),
        },
    )

    llm_calls = 0
    tool_calls_used = 0
    prompt_tokens = 0
    completion_tokens = 0
    contract_retries = 0
    budget_notice_sent = False
    call_cap = max_llm_calls if max_llm_calls is not None else tool_limit * 2 + 6

    while True:
        if llm_calls >= call_cap:
            return await _fail_session(
                meta_conn,
                events,
                session_id,
                error_kind="budget_exhausted",
                error_detail="LLM call cap reached before a valid diagnosis",
                llm_calls=llm_calls,
                tool_calls_used=tool_calls_used,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            )

        active_tools = None if tool_calls_used >= tool_limit else tool_schemas
        tool_names = (
            [] if active_tools is None else [t["function"]["name"] for t in active_tools]
        )
        await events.emit(
            EventType.LLM_REQUEST,
            {
                "phase": "diagnosis",
                "model": request_model or "default",
                "tool_names": tool_names,
                "message_count": len(messages),
            },
        )
        llm_calls += 1
        try:
            response = await llm_client.chat(
                messages, tools=active_tools, model=request_model
            )
        except Exception as exc:  # LLMError 或网络异常都按会话失败收尾
            return await _fail_session(
                meta_conn,
                events,
                session_id,
                error_kind="llm_error",
                error_detail=f"{type(exc).__name__}: {exc}",
                llm_calls=llm_calls,
                tool_calls_used=tool_calls_used,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            )
        prompt_tokens += response.prompt_tokens or 0
        completion_tokens += response.completion_tokens or 0
        await events.emit(
            EventType.LLM_RESPONSE,
            {
                "model": response.model,
                "finish_reason": response.finish_reason,
                "content": response.content,
                "tool_calls": [
                    {"id": call.id, "name": call.name, "arguments": call.arguments}
                    for call in response.tool_calls
                ],
                "prompt_tokens": response.prompt_tokens,
                "completion_tokens": response.completion_tokens,
            },
        )

        if response.tool_calls:
            messages.append(
                {
                    "role": "assistant",
                    "content": response.content,
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.name,
                                "arguments": json.dumps(
                                    call.arguments, ensure_ascii=False
                                ),
                            },
                        }
                        for call in response.tool_calls
                    ],
                }
            )
            for call in response.tool_calls:
                await events.emit(
                    EventType.TOOL_CALL,
                    {
                        "tool_name": call.name,
                        "arguments": call.arguments,
                        "llm_tool_call_id": call.id,
                    },
                )
                if tool_calls_used >= tool_limit:
                    result: dict[str, Any] = {
                        "ok": False,
                        "tool": call.name,
                        "error": "工具调用预算已用完，请直接输出最终 JSON",
                    }
                    error_text = "tool call budget exhausted"
                else:
                    tool_calls_used += 1
                    spec = get_diagnostic_tool(call.name)
                    if spec is None:
                        error_text = f"未知工具：{call.name}"
                        evidence_id = await insert_evidence(
                            meta_conn,
                            run_id=run_id,
                            card_id=task.card_id,
                            task_id=task_id,
                            tool_name=call.name,
                            tool_version=TOOL_VERSION,
                            target=None,
                            input_data=call.arguments,
                            status="error",
                            error=error_text,
                            duration_ms=None,
                            server_version=server_version,
                            payload=None,
                        )
                        result = {
                            "ok": False,
                            "evidence_id": evidence_id,
                            "tool": call.name,
                            "error": error_text,
                        }
                    else:
                        result = await execute_tool(spec, ctx, call.arguments)
                        error_text = result.get("error") if not result["ok"] else None
                await events.emit(
                    EventType.TOOL_RESULT,
                    {
                        "tool_name": call.name,
                        "ok": result["ok"],
                        "evidence_id": result.get("evidence_id"),
                        "error": error_text,
                    },
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )
            if tool_calls_used >= tool_limit and not budget_notice_sent:
                budget_notice_sent = True
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "工具调用预算已用完。请不要再调用工具，"
                            "直接根据已有证据输出最终 JSON。"
                        ),
                    }
                )
            continue

        content = response.content or ""
        messages.append({"role": "assistant", "content": content})
        allowed_evidence_ids = await fetch_task_evidence_ids(meta_conn, task_id)
        try:
            decision: DiagnosisDecision = parse_diagnosis_response(
                content, allowed_evidence_ids=allowed_evidence_ids
            )
        except DiagnosisContractError as exc:
            if contract_retries == 0:
                contract_retries += 1
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"你的最终输出没有通过程序校验：{exc}。"
                            "请修正后只输出一个合法 JSON 对象（不要 markdown 代码块或额外解释）。"
                        ),
                    }
                )
                continue
            return await _fail_session(
                meta_conn,
                events,
                session_id,
                error_kind="contract_invalid",
                error_detail=str(exc),
                llm_calls=llm_calls,
                tool_calls_used=tool_calls_used,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            )

        diagnosis_id = await insert_diagnosis(
            meta_conn,
            task_id=task_id,
            session_id=session_id,
            decision=decision,
        )
        plan_dicts = [step.to_dict() for step in decision.plan]
        diagnosis_dict = decision.diagnosis_dict()
        await events.emit(
            EventType.DIAGNOSIS_PRODUCED,
            {
                "diagnosis_id": diagnosis_id,
                "diagnosis": diagnosis_dict,
                "plan": plan_dicts,
            },
        )
        await finish_session(meta_conn, session_id, status="completed")
        await events.emit(
            EventType.SESSION_FINISHED,
            {"status": "completed", "error_kind": None, "error_detail": None},
        )
        return DiagnosisSessionOutcome(
            session_id=session_id,
            status="completed",
            diagnosis_id=diagnosis_id,
            diagnosis=diagnosis_dict,
            plan=plan_dicts,
            llm_calls=llm_calls,
            tool_calls_used=tool_calls_used,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
