"""DeepSeek API 客户端（OpenAI 兼容 chat completions + function calling）。"""

import json
from typing import Any, Mapping, Sequence

import httpx

from app.config import Settings
from app.infra.llm.base import (
    LLMRequestError,
    LLMResponse,
    LLMResponseError,
    ToolCall,
)

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"


def parse_chat_completion(data: Mapping[str, Any]) -> LLMResponse:
    """把 OpenAI 兼容的 chat completion JSON 解析成 LLMResponse。"""
    try:
        choice = data["choices"][0]
        message = choice["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMResponseError("DeepSeek 响应缺少 choices[0].message") from exc
    if not isinstance(message, Mapping):
        raise LLMResponseError("DeepSeek 响应的 message 不是对象")

    content = message.get("content")
    if content is not None and not isinstance(content, str):
        raise LLMResponseError("DeepSeek 响应的 content 不是字符串")

    tool_calls: list[ToolCall] = []
    raw_calls = message.get("tool_calls") or []
    if not isinstance(raw_calls, list):
        raise LLMResponseError("DeepSeek 响应的 tool_calls 不是数组")
    for raw in raw_calls:
        if not isinstance(raw, Mapping):
            raise LLMResponseError("DeepSeek 响应的 tool_call 不是对象")
        try:
            call_id = str(raw["id"])
            function = raw["function"]
            name = str(function["name"])
        except (KeyError, TypeError) as exc:
            raise LLMResponseError("DeepSeek 响应的 tool_call 缺少 id/name") from exc
        arguments_text = function.get("arguments", "{}")
        if isinstance(arguments_text, str):
            if arguments_text.strip() == "":
                arguments: Any = {}
            else:
                try:
                    arguments = json.loads(arguments_text)
                except json.JSONDecodeError as exc:
                    raise LLMResponseError(
                        f"工具 {name} 的 arguments 不是合法 JSON"
                    ) from exc
        elif isinstance(arguments_text, Mapping):
            arguments = dict(arguments_text)
        else:
            raise LLMResponseError(f"工具 {name} 的 arguments 类型不合法")
        if not isinstance(arguments, dict):
            raise LLMResponseError(f"工具 {name} 的 arguments 必须是 JSON 对象")
        tool_calls.append(ToolCall(id=call_id, name=name, arguments=arguments))

    usage = data.get("usage")
    usage = usage if isinstance(usage, Mapping) else {}
    return LLMResponse(
        content=content,
        tool_calls=tuple(tool_calls),
        finish_reason=choice.get("finish_reason"),
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        model=data.get("model"),
    )


class DeepSeekClient:
    """基于 httpx 的 DeepSeek chat 客户端；可注入 httpx transport 便于测试。"""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        model: str = DEFAULT_MODEL,
        timeout: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("DeepSeek api_key 不能为空")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout
        self._transport = transport

    @classmethod
    def from_settings(cls, settings: Settings) -> "DeepSeekClient":
        if not settings.deepseek_api_key:
            raise ValueError("未配置 DEEPSEEK_API_KEY")
        return cls(
            api_key=settings.deepseek_api_key,
            base_url=settings.deepseek_api_url,
            model=settings.deepseek_model,
        )

    @property
    def endpoint(self) -> str:
        return f"{self._base_url}/chat/completions"

    async def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Sequence[Mapping[str, Any]] | None = None,
        model: str | None = None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": model or self._model,
            "messages": list(messages),
            "stream": False,
        }
        if tools:
            payload["tools"] = list(tools)
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        client_kwargs: dict[str, Any] = {"timeout": self._timeout}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport
        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                response = await client.post(
                    self.endpoint, headers=headers, json=payload
                )
        except httpx.HTTPError as exc:
            raise LLMRequestError(f"DeepSeek 请求失败：{type(exc).__name__}") from exc

        if response.status_code >= 400:
            body = response.text[:500]
            raise LLMRequestError(
                f"DeepSeek HTTP {response.status_code}：{body}",
                status_code=response.status_code,
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMResponseError("DeepSeek 响应不是合法 JSON") from exc
        if not isinstance(data, Mapping):
            raise LLMResponseError("DeepSeek 响应不是 JSON 对象")
        return parse_chat_completion(data)
