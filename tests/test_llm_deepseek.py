"""DeepSeek 客户端测试：用 httpx.MockTransport 拦住网络，不花钱。"""

import json

import httpx
import pytest

from app.config import Settings
from app.infra.llm import (
    DeepSeekClient,
    LLMRequestError,
    LLMResponseError,
    ToolCall,
)


def _client(handler, **kwargs) -> DeepSeekClient:
    return DeepSeekClient(
        api_key="sk-test",
        base_url="https://example.test/v1/",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def _ok_response(message: dict, *, finish_reason="stop", usage=None) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "deepseek-chat",
            "choices": [{"message": message, "finish_reason": finish_reason}],
            "usage": usage or {"prompt_tokens": 10, "completion_tokens": 2},
        },
    )


async def test_chat_sends_openai_compatible_request_and_parses_text():
    seen: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ok_response({"role": "assistant", "content": "你好"})

    client = _client(handler)
    response = await client.chat(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
    )

    assert len(seen) == 1
    request = seen[0]
    assert str(request.url) == "https://example.test/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-test"
    body = json.loads(request.content)
    assert body["model"] == "deepseek-chat"
    assert body["stream"] is False
    assert body["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
    ]
    assert "tools" not in body

    assert response.content == "你好"
    assert response.tool_calls == ()
    assert response.finish_reason == "stop"
    assert response.prompt_tokens == 10
    assert response.completion_tokens == 2
    assert response.model == "deepseek-chat"


async def test_chat_passes_tools_and_parses_tool_calls():
    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_table_stats",
                "description": "读表统计",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    seen_body: dict = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_body.update(json.loads(request.content))
        return _ok_response(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "get_table_stats",
                            "arguments": '{"schema": "public", "table": "orders"}',
                        },
                    },
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {
                            "name": "explain_query",
                            "arguments": '{"sql": "SELECT 1"}',
                        },
                    },
                ],
            },
            finish_reason="tool_calls",
        )

    client = _client(handler)
    response = await client.chat(
        [{"role": "user", "content": "查 orders"}], tools=tools, model="deepseek-reasoner"
    )

    assert seen_body["model"] == "deepseek-reasoner"
    assert seen_body["tools"] == tools
    assert response.content is None
    assert response.finish_reason == "tool_calls"
    assert response.tool_calls == (
        ToolCall(
            id="call_1",
            name="get_table_stats",
            arguments={"schema": "public", "table": "orders"},
        ),
        ToolCall(id="call_2", name="explain_query", arguments={"sql": "SELECT 1"}),
    )


async def test_empty_tool_arguments_default_to_empty_object():
    async def handler(request: httpx.Request) -> httpx.Response:
        return _ok_response(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "list_tables", "arguments": ""},
                    }
                ],
            },
            finish_reason="tool_calls",
        )

    response = await _client(handler).chat([{"role": "user", "content": "x"}])
    assert response.tool_calls[0].arguments == {}


@pytest.mark.parametrize("bad_args", ["not-json", "[1, 2]", "null"])
async def test_invalid_tool_arguments_raise_response_error(bad_args):
    async def handler(request: httpx.Request) -> httpx.Response:
        return _ok_response(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "explain_query", "arguments": bad_args},
                    }
                ],
            },
            finish_reason="tool_calls",
        )

    with pytest.raises(LLMResponseError, match="arguments"):
        await _client(handler).chat([{"role": "user", "content": "x"}])


async def test_missing_choices_raises_response_error():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": "oops"})

    with pytest.raises(LLMResponseError, match="choices"):
        await _client(handler).chat([{"role": "user", "content": "x"}])


async def test_non_json_response_raises_response_error():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>bad gateway</html>")

    with pytest.raises(LLMResponseError, match="JSON"):
        await _client(handler).chat([{"role": "user", "content": "x"}])


async def test_http_error_raises_request_error_with_status_and_no_key_leak():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "invalid api key"}})

    with pytest.raises(LLMRequestError) as excinfo:
        await _client(handler).chat([{"role": "user", "content": "x"}])
    assert excinfo.value.status_code == 401
    assert "sk-test" not in str(excinfo.value)


async def test_network_error_raises_request_error():
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(LLMRequestError, match="ConnectError"):
        await _client(handler).chat([{"role": "user", "content": "x"}])


def test_from_settings_reads_url_and_requires_key():
    base = dict(
        meta_database_url="postgresql+asyncpg://u@127.0.0.1/a",
        target_database_url="postgresql+asyncpg://u@127.0.0.1/b",
        admin_database_url="postgresql+asyncpg://u@127.0.0.1/c",
    )
    no_key = Settings(_env_file=None, **base)
    with pytest.raises(ValueError, match="DEEPSEEK_API_KEY"):
        DeepSeekClient.from_settings(no_key)

    settings = Settings(
        _env_file=None,
        deepseek_api_key="sk-env",
        deepseek_api_url="https://example.test/v2",
        **base,
    )
    client = DeepSeekClient.from_settings(settings)
    assert client.endpoint == "https://example.test/v2/chat/completions"
