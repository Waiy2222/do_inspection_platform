"""事件类型注册表与写入前校验（design 13.5，方案 A：单表 + 命名空间）。"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Mapping


class EventType(StrEnum):
    """已注册的业务事件类型，统一使用 `对象/动作` 命名。"""

    RUN_STARTED = "run/started"
    RUN_FINISHED = "run/finished"
    RUN_VALIDATION_ISSUES = "run/validation_issues"
    TASK_CREATED = "task/created"
    TASK_INVALIDATED = "task/invalidated"
    CARD_EXCLUDED = "card/excluded"
    CARD_NEEDS_HUMAN = "card/needs_human"


@dataclass(frozen=True, slots=True)
class EventSpec:
    """一种事件类型的写入约定。"""

    name: str
    # 必须非空的关联 id 列名（run_id / card_id / task_id / session_id 的子集）
    required_ids: tuple[str, ...] = ()
    # payload 允许出现的键（写错键会被拒绝）
    allowed_payload_keys: frozenset[str] = frozenset()
    # 会话事件：必须带 session_id + 从 1 开始的 seq
    requires_seq: bool = False


EVENT_SPECS: dict[str, EventSpec] = {
    EventType.RUN_STARTED: EventSpec(
        EventType.RUN_STARTED,
        required_ids=("run_id",),
        allowed_payload_keys=frozenset({"trigger_source"}),
    ),
    EventType.RUN_FINISHED: EventSpec(
        EventType.RUN_FINISHED,
        required_ids=("run_id",),
        allowed_payload_keys=frozenset(
            {
                "status",
                "error_kind",
                "error_detail",
                "candidate_count",
                "snapshot_count",
                "task_count",
                "failed_count",
            }
        ),
    ),
    EventType.RUN_VALIDATION_ISSUES: EventSpec(
        EventType.RUN_VALIDATION_ISSUES,
        required_ids=("run_id",),
        allowed_payload_keys=frozenset({"issues"}),
    ),
    EventType.TASK_CREATED: EventSpec(
        EventType.TASK_CREATED,
        required_ids=("card_id", "task_id"),
        allowed_payload_keys=frozenset({"schema_version", "retry_no"}),
    ),
    EventType.TASK_INVALIDATED: EventSpec(
        EventType.TASK_INVALIDATED,
        required_ids=("card_id", "task_id"),
        allowed_payload_keys=frozenset(
            {"reason", "old_schema_version", "new_schema_version"}
        ),
    ),
    EventType.CARD_EXCLUDED: EventSpec(
        EventType.CARD_EXCLUDED,
        required_ids=("card_id",),
        allowed_payload_keys=frozenset(
            {"from_status", "to_status", "screen_verdict", "screen_reason"}
        ),
    ),
    EventType.CARD_NEEDS_HUMAN: EventSpec(
        EventType.CARD_NEEDS_HUMAN,
        required_ids=("card_id",),
        allowed_payload_keys=frozenset(
            {"from_status", "to_status", "screen_verdict", "screen_reason"}
        ),
    ),
}


class EventValidationError(ValueError):
    """事件写入前校验失败（未注册类型、缺关联 id、payload 键不合法等）。"""


def validate_event(
    event_type: str,
    *,
    run_id: int | None = None,
    card_id: int | None = None,
    task_id: int | None = None,
    session_id: int | None = None,
    seq: int | None = None,
    payload: Mapping[str, Any] | None = None,
) -> EventSpec:
    """按注册表校验一条事件；合法返回 EventSpec，不合法抛 EventValidationError。"""
    spec = EVENT_SPECS.get(event_type)
    if spec is None:
        raise EventValidationError(f"未注册的事件类型：{event_type!r}")

    ids = {
        "run_id": run_id,
        "card_id": card_id,
        "task_id": task_id,
        "session_id": session_id,
    }
    missing = [name for name in spec.required_ids if ids[name] is None]
    if missing:
        raise EventValidationError(
            f"事件 {event_type} 缺少必填关联：{', '.join(missing)}"
        )

    if spec.requires_seq:
        if session_id is None or seq is None:
            raise EventValidationError(f"会话事件 {event_type} 必须带 session_id 和 seq")
        if seq < 1:
            raise EventValidationError(f"事件 {event_type} 的 seq 必须 >= 1")
    elif seq is not None:
        raise EventValidationError(f"非会话事件 {event_type} 不能带 seq")

    if payload is not None:
        unknown = sorted(set(payload) - spec.allowed_payload_keys)
        if unknown:
            raise EventValidationError(
                f"事件 {event_type} 的 payload 含未允许的键：{', '.join(unknown)}"
            )
    return spec
