"""诊断会话运行器（阶段 1）集成测试：真连 sample_target + db_inspection（事务回滚）。"""

import json
import uuid
from typing import Any

import asyncpg
import pytest

from app.agent.session_runner import run_diagnosis_session
from app.config import Settings, get_settings
from app.domain.events import EventType
from app.infra.discovery_store import (
    create_run,
    insert_event,
    insert_task,
    upsert_card,
)
from app.infra.llm import LLMRequestError, LLMResponse, ToolCall
from app.infra.target_stats import to_asyncpg_dsn

pytestmark = pytest.mark.integration

SQL = "SELECT id FROM products WHERE category = 'books'"


class ScriptedLLM:
    """按脚本依次返回回复（或调用 callable 动态生成），并记录收到的每次请求。"""

    def __init__(self, script):
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []

    async def chat(self, messages, *, tools=None, model=None):
        self.calls.append(
            {
                "messages": list(messages),
                "tools": tools,
                "model": model,
            }
        )
        if not self.script:
            raise AssertionError("ScriptedLLM 脚本用完了")
        item = self.script.pop(0)
        if callable(item):
            return await item(messages, tools, model) if _is_async(item) else item(
                messages, tools, model
            )
        if isinstance(item, Exception):
            raise item
        return item


def _is_async(func) -> bool:
    import inspect

    return inspect.iscoroutinefunction(func)


def _text_response(content: str, *, prompt_tokens=100, completion_tokens=20):
    return LLMResponse(
        content=content,
        tool_calls=(),
        finish_reason="stop",
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        model="deepseek-chat",
    )


def _tool_response(*calls: ToolCall, prompt_tokens=100, completion_tokens=10):
    return LLMResponse(
        content=None,
        tool_calls=tuple(calls),
        finish_reason="tool_calls",
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        model="deepseek-chat",
    )


def _opening_payload(messages) -> dict[str, Any]:
    return json.loads(messages[1]["content"])


def _preloaded_evidence_id(messages) -> int:
    opening = _opening_payload(messages)
    return opening["preloaded"][0]["evidence_id"]


def _valid_diagnosis_json(evidence_ids: list[int]) -> str:
    return json.dumps(
        {
            "diagnosis": {
                "contract_version": 1,
                "category": "missing_index",
                "summary": "products 按 category 过滤走全表扫描，没有可用索引",
                "evidence_refs": evidence_ids,
                "next_action": "optimize",
                "confidence": 0.7,
            },
            "plan": [
                {
                    "hypothesis": "在 category 上建索引可以减少扫描行数",
                    "action_kind": "add_index",
                    "target_table": "products",
                    "evidence_refs": evidence_ids[:1],
                    "expected_effect": "P50 降幅达到 30% 以上",
                }
            ],
        },
        ensure_ascii=False,
    )


@pytest.fixture
def settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()


async def _with_task(settings: Settings, body, *, config: dict | None = None):
    """在回滚的元库事务里建 run/card/task/snapshot/event，再执行 body。"""
    meta_conn = await asyncpg.connect(to_asyncpg_dsn(settings.meta_database_url))
    target_conn = await asyncpg.connect(to_asyncpg_dsn(settings.target_database_url))
    tx = meta_conn.transaction()
    await tx.start()
    try:
        run_id = await create_run(meta_conn, trigger_source="manual")
        card_id = await upsert_card(
            meta_conn,
            db_id=f"test_db_{uuid.uuid4().hex}",
            queryid=424242,
            sql_text=SQL,
            schema_version="v1",
            schema_version_algo=1,
            status="pending",
            retry_count=None,
        )
        task_config = {"tool_call_limit_diagnosis": 8}
        if config:
            task_config.update(config)
        task_id = await insert_task(
            meta_conn,
            card_id=card_id,
            schema_version="v1",
            retry_no=0,
            config=task_config,
        )
        await insert_event(
            meta_conn,
            event_type=EventType.TASK_CREATED,
            run_id=run_id,
            card_id=card_id,
            task_id=task_id,
            payload={"schema_version": "v1", "retry_no": 0},
        )
        snapshot_id = await meta_conn.fetchval(
            """
            INSERT INTO inspection.snapshot
                (run_id, card_id, calls, mean_ms, total_ms, rows,
                 shared_blks_read, temp_blks_written, stddev_ms, min_ms, max_ms,
                 params, params_source, screen_verdict, screen_reason)
            VALUES ($1, $2, 20, 10.0, 200.0, 20, 0, 0, 0, 1.0, 2.0,
                    NULL, 'not_required', 'has_room', 'test')
            RETURNING id
            """,
            run_id,
            card_id,
        )
        return await body(meta_conn, target_conn, task_id, card_id, snapshot_id)
    finally:
        await target_conn.close()
        await tx.rollback()
        await meta_conn.close()


async def test_happy_path_tool_loop_persists_diagnosis_and_events(settings):
    async def body(meta_conn, target_conn, task_id, card_id, snapshot_id):
        async def first(messages, tools, model):
            opening = _opening_payload(messages)
            tool_names = [item["tool"] for item in opening["preloaded"]]
            assert tool_names[:2] == ["collect_stats", "explain_query"]
            assert "list_indexes" in tool_names
            assert len(tools) == 6
            return _tool_response(
                ToolCall(id="call_1", name="list_indexes", arguments={"table": "products"})
            )

        async def second(messages, tools, model):
            # 工具结果已追加，且带 evidence_id
            tool_msg = messages[-1]
            assert tool_msg["role"] == "tool"
            tool_result = json.loads(tool_msg["content"])
            assert tool_result["ok"] is True
            preload_id = _preloaded_evidence_id(messages)
            return _text_response(
                _valid_diagnosis_json([preload_id, tool_result["evidence_id"]]),
                prompt_tokens=150,
                completion_tokens=30,
            )

        llm = ScriptedLLM([first, second])
        outcome = await run_diagnosis_session(
            meta_conn,
            target_conn,
            task_id=task_id,
            llm_client=llm,
            target_database_url=settings.target_database_url,
        )

        assert outcome.status == "completed"
        assert outcome.llm_calls == 2
        assert outcome.tool_calls_used == 1
        assert outcome.prompt_tokens == 250
        assert outcome.completion_tokens == 40
        assert outcome.diagnosis_id is not None
        assert outcome.diagnosis["category"] == "missing_index"
        assert len(outcome.plan) == 1

        session_row = await meta_conn.fetchrow(
            "SELECT * FROM inspection.session WHERE id = $1", outcome.session_id
        )
        assert session_row["task_id"] == task_id
        assert session_row["kind"] == "diagnosis"
        assert session_row["session_no"] == 1
        assert session_row["status"] == "completed"
        assert session_row["started_at"] is not None
        assert session_row["finished_at"] is not None

        diagnosis_row = await meta_conn.fetchrow(
            "SELECT * FROM inspection.diagnosis WHERE id = $1", outcome.diagnosis_id
        )
        assert diagnosis_row["task_id"] == task_id
        assert diagnosis_row["session_id"] == outcome.session_id
        assert diagnosis_row["category"] == "missing_index"
        assert diagnosis_row["next_action"] == "optimize"
        assert json.loads(diagnosis_row["evidence_refs"]) == outcome.diagnosis["evidence_refs"]
        assert diagnosis_row["confidence"] == 0.7

        events = await meta_conn.fetch(
            "SELECT seq, event_type, payload FROM inspection.event "
            "WHERE session_id = $1 ORDER BY seq",
            outcome.session_id,
        )
        assert [row["seq"] for row in events] == list(range(1, len(events) + 1))
        assert [row["event_type"] for row in events] == [
            "session/started",
            "context/built",
            "llm/request",
            "llm/response",
            "tool/call",
            "tool/result",
            "llm/request",
            "llm/response",
            "diagnosis/produced",
            "session/finished",
        ]
        context_payload = json.loads(events[1]["payload"])
        assert context_payload["prompt_version"] == "v2"
        assert context_payload["phase"] == "diagnosis"
        assert len(context_payload["evidence_ids"]) == 5
        tool_result_payload = json.loads(events[5]["payload"])
        assert tool_result_payload["tool_name"] == "list_indexes"
        assert tool_result_payload["ok"] is True
        assert tool_result_payload["evidence_id"] is not None
        diagnosis_event = json.loads(events[8]["payload"])
        assert diagnosis_event["diagnosis_id"] == outcome.diagnosis_id
        assert diagnosis_event["plan"][0]["action_kind"] == "add_index"
        finished_payload = json.loads(events[9]["payload"])
        assert finished_payload["status"] == "completed"

        evidence_rows = await meta_conn.fetch(
            "SELECT tool_name, status, task_id FROM inspection.evidence "
            "WHERE task_id = $1 ORDER BY id",
            task_id,
        )
        # 5 个预读（collect_stats / explain_query / check_filter / list_indexes / table_stats）+ 1 次模型调用
        assert len(evidence_rows) == 6
        assert all(row["task_id"] == task_id for row in evidence_rows)
        assert all(row["status"] == "ok" for row in evidence_rows)

        # 第二次请求消息里应包含 assistant tool_calls 和 tool 结果
        second_request_messages = llm.calls[1]["messages"]
        roles = [m["role"] for m in second_request_messages]
        assert roles == ["system", "user", "assistant", "tool"]

    await _with_task(settings, body)


async def test_invalid_output_retried_once_with_feedback(settings):
    async def body(meta_conn, target_conn, task_id, card_id, snapshot_id):
        async def fixed(messages, tools, model):
            preload_id = _preloaded_evidence_id(messages)
            feedback = messages[-1]["content"]
            assert "没有通过程序校验" in feedback
            assert "合法 JSON" in feedback
            return _text_response(_valid_diagnosis_json([preload_id]))

        llm = ScriptedLLM(
            [
                _text_response("好的，我来分析这条查询"),  # 不是合法 JSON
                fixed,
            ]
        )
        outcome = await run_diagnosis_session(
            meta_conn,
            target_conn,
            task_id=task_id,
            llm_client=llm,
            target_database_url=settings.target_database_url,
        )
        assert outcome.status == "completed"
        assert outcome.llm_calls == 2
        assert len(llm.calls) == 2
        retry_messages = llm.calls[1]["messages"]
        assert retry_messages[-2]["role"] == "assistant"
        assert retry_messages[-1]["role"] == "user"
        assert "校验" in retry_messages[-1]["content"]

    await _with_task(settings, body)


async def test_invalid_output_twice_fails_session_with_contract_invalid(settings):
    async def body(meta_conn, target_conn, task_id, card_id, snapshot_id):
        llm = ScriptedLLM(
            [
                _text_response("不是 JSON"),
                _text_response('{"diagnosis": {"category": "bad"}}'),
            ]
        )
        outcome = await run_diagnosis_session(
            meta_conn,
            target_conn,
            task_id=task_id,
            llm_client=llm,
            target_database_url=settings.target_database_url,
        )
        assert outcome.status == "failed"
        assert outcome.error_kind == "contract_invalid"
        assert outcome.llm_calls == 2
        assert outcome.diagnosis_id is None

        session_row = await meta_conn.fetchrow(
            "SELECT status, error_kind, finished_at FROM inspection.session WHERE id = $1",
            outcome.session_id,
        )
        assert session_row["status"] == "failed"
        assert session_row["error_kind"] == "contract_invalid"
        assert session_row["finished_at"] is not None

        diagnosis_count = await meta_conn.fetchval(
            "SELECT count(*) FROM inspection.diagnosis WHERE task_id = $1", task_id
        )
        assert diagnosis_count == 0

        last_event = await meta_conn.fetchrow(
            "SELECT event_type, payload FROM inspection.event "
            "WHERE session_id = $1 ORDER BY seq DESC LIMIT 1",
            outcome.session_id,
        )
        assert last_event["event_type"] == "session/finished"
        payload = json.loads(last_event["payload"])
        assert payload["status"] == "failed"
        assert payload["error_kind"] == "contract_invalid"

    await _with_task(settings, body)


async def test_tool_call_budget_exhausted_disables_tools_next_turn(settings):
    async def body(meta_conn, target_conn, task_id, card_id, snapshot_id):
        async def first(messages, tools, model):
            assert len(tools) == 6
            return _tool_response(
                ToolCall(id="call_1", name="table_stats", arguments={"table": "products"})
            )

        async def second(messages, tools, model):
            assert tools is None  # 预算用完，不再给工具
            notice = messages[-1]
            assert notice["role"] == "user"
            assert "预算已用完" in notice["content"]
            preload_id = _preloaded_evidence_id(messages)
            return _text_response(_valid_diagnosis_json([preload_id]))

        llm = ScriptedLLM([first, second])
        outcome = await run_diagnosis_session(
            meta_conn,
            target_conn,
            task_id=task_id,
            llm_client=llm,
            target_database_url=settings.target_database_url,
        )
        assert outcome.status == "completed"
        assert outcome.tool_calls_used == 1
        assert llm.calls[1]["tools"] is None
        request_event = await meta_conn.fetchrow(
            "SELECT payload FROM inspection.event "
            "WHERE session_id = $1 AND event_type = 'llm/request' ORDER BY seq DESC LIMIT 1",
            outcome.session_id,
        )
        assert json.loads(request_event["payload"])["tool_names"] == []

    await _with_task(settings, body, config={"tool_call_limit_diagnosis": 1})


async def test_llm_request_error_marks_session_failed(settings):
    async def body(meta_conn, target_conn, task_id, card_id, snapshot_id):
        llm = ScriptedLLM([LLMRequestError("连接超时", status_code=503)])
        outcome = await run_diagnosis_session(
            meta_conn,
            target_conn,
            task_id=task_id,
            llm_client=llm,
            target_database_url=settings.target_database_url,
        )
        assert outcome.status == "failed"
        assert outcome.error_kind == "llm_error"
        assert "LLMRequestError" in outcome.error_detail
        assert outcome.llm_calls == 1
        session_row = await meta_conn.fetchrow(
            "SELECT status, error_kind FROM inspection.session WHERE id = $1",
            outcome.session_id,
        )
        assert session_row["status"] == "failed"
        assert session_row["error_kind"] == "llm_error"

    await _with_task(settings, body)


async def test_unknown_tool_is_recorded_as_error_evidence(settings):
    async def body(meta_conn, target_conn, task_id, card_id, snapshot_id):
        async def first(messages, tools, model):
            return _tool_response(
                ToolCall(id="call_1", name="drop_database", arguments={"db": "x"})
            )

        async def second(messages, tools, model):
            tool_result = json.loads(messages[-1]["content"])
            assert tool_result["ok"] is False
            assert "未知工具" in tool_result["error"]
            preload_id = _preloaded_evidence_id(messages)
            return _text_response(_valid_diagnosis_json([preload_id]))

        llm = ScriptedLLM([first, second])
        outcome = await run_diagnosis_session(
            meta_conn,
            target_conn,
            task_id=task_id,
            llm_client=llm,
            target_database_url=settings.target_database_url,
        )
        assert outcome.status == "completed"
        assert outcome.tool_calls_used == 1
        bad = await meta_conn.fetchrow(
            "SELECT status, error FROM inspection.evidence "
            "WHERE task_id = $1 AND tool_name = 'drop_database'",
            task_id,
        )
        assert bad["status"] == "error"
        assert "未知工具" in bad["error"]

    await _with_task(settings, body)
