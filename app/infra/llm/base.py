"""LLM 客户端抽象：消息收发与工具调用的最小公共协议。"""

from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence


class LLMError(Exception):
    """LLM 调用相关错误基类。"""


class LLMRequestError(LLMError):
    """网络错误或 HTTP 非 2xx。"""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class LLMResponseError(LLMError):
    """响应结构不合法（缺 choices、tool arguments 不是 JSON 对象等）。"""


@dataclass(frozen=True, slots=True)
class ToolCall:
    """模型要求调用的一次工具。"""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class LLMResponse:
    """一次 chat 调用的结果。content 与 tool_calls 至少一个有内容。"""

    content: str | None
    tool_calls: tuple[ToolCall, ...]
    finish_reason: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    model: str | None = None


class LLMClient(Protocol):
    async def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Sequence[Mapping[str, Any]] | None = None,
        model: str | None = None,
    ) -> LLMResponse: ...
