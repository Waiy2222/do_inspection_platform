"""只读诊断工具公共骨架：上下文、结果、统一执行与写 evidence（design 第八章）。"""

import hashlib
import json
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any, Awaitable, Callable, Mapping

import asyncpg

from app.infra.discovery_store import insert_evidence

TOOL_VERSION = "1"


@dataclass
class ToolContext:
    """一次诊断会话里各工具共享的现场信息（由 SessionRunner 组装）。"""

    meta_conn: asyncpg.Connection
    target_conn: asyncpg.Connection
    run_id: int
    card_id: int
    task_id: int
    queryid: int
    db_name: str
    # 归一化 SQL 模板（card.sql_text）
    query_sql: str
    # 本次用来 EXPLAIN 的 SQL（可能是日志里带字面量的原始 SQL）
    explain_sql: str
    # 日志参数原始文本，如 (("$1", "'books'"),)；无参数为 None
    parameters: tuple[tuple[str, str], ...] | None = None
    # True 时用简单协议 EXPLAIN (GENERIC_PLAN)（需要 target_database_url）
    use_generic: bool = False
    target_database_url: str | None = None
    default_schema: str = "public"
    server_version: str | None = None
    # 阶段 2（沙箱优化）现场；阶段 1 保持默认值
    session_id: int | None = None
    sandbox_conn: asyncpg.Connection | None = None
    # 当前沙箱里被测查询的 SQL（rewrite_sql 通过后会更新）
    sandbox_query_sql: str | None = None
    pass_threshold: float = 0.30
    warmup: int = 3
    samples: int = 20
    max_rounds: int = 3
    max_sandbox_changes: int = 3


@dataclass
class ToolResult:
    """一个工具的执行结果（status=ok/error，失败也要留证据）。"""

    payload: dict[str, Any] = field(default_factory=dict)
    target: dict[str, Any] | None = None
    input_data: dict[str, Any] | None = None
    status: str = "ok"
    error: str | None = None


ToolHandler = Callable[..., Awaitable[ToolResult]]


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """一个工具的名字、给模型看的 JSON schema、以及执行函数。"""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler

    def openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


def _json_hash(payload: Any) -> str:
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def iso(value: Any) -> Any:
    """datetime → ISO 字符串；None 原样返回。"""
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


async def execute_tool(
    spec: ToolSpec,
    ctx: ToolContext,
    arguments: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """执行工具 + 写一行 evidence，返回给模型的结果（带 evidence_id）。"""
    args = dict(arguments or {})
    started = perf_counter()
    result: ToolResult
    try:
        result = await spec.handler(ctx, **args)
    except Exception as exc:  # 失败也记 evidence（design 第八章）
        result = ToolResult(
            payload={},
            input_data=args,
            status="error",
            error=f"{type(exc).__name__}: {exc}",
        )
    duration_ms = (perf_counter() - started) * 1000.0

    payload = result.payload if result.status == "ok" else (
        result.payload or None
    )
    evidence_id = await insert_evidence(
        ctx.meta_conn,
        run_id=ctx.run_id,
        card_id=ctx.card_id,
        task_id=ctx.task_id,
        tool_name=spec.name,
        tool_version=TOOL_VERSION,
        target=result.target,
        input_data=result.input_data,
        status=result.status,
        error=result.error,
        duration_ms=duration_ms,
        server_version=ctx.server_version,
        payload=payload,
        raw_hash=_json_hash(payload) if payload is not None else None,
    )
    if result.status == "ok":
        return {
            "ok": True,
            "evidence_id": evidence_id,
            "tool": spec.name,
            "result": result.payload,
        }
    return {
        "ok": False,
        "evidence_id": evidence_id,
        "tool": spec.name,
        "error": result.error,
    }
