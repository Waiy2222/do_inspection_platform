"""事件类型注册表与校验纯逻辑测试（不连数据库）。"""

import pytest

from app.domain.events import (
    EVENT_SPECS,
    EventSpec,
    EventType,
    EventValidationError,
    validate_event,
)


def test_all_current_event_types_are_registered():
    assert set(EVENT_SPECS) == {
        "run/started",
        "run/finished",
        "run/validation_issues",
        "task/created",
        "task/invalidated",
        "card/excluded",
        "card/needs_human",
        "session/started",
        "session/finished",
        "session/phase_changed",
        "context/built",
        "llm/request",
        "llm/response",
        "tool/call",
        "tool/result",
        "diagnosis/produced",
    }
    for event_type in EventType:
        assert event_type in EVENT_SPECS


def test_event_type_uses_object_action_namespace():
    for name in EVENT_SPECS:
        prefix, sep, action = name.partition("/")
        assert sep == "/" and prefix and action, f"事件名不符合 对象/动作：{name}"


def test_run_started_valid():
    spec = validate_event(
        EventType.RUN_STARTED,
        run_id=1,
        payload={"trigger_source": "manual"},
    )
    assert spec.required_ids == ("run_id",)


def test_unknown_event_type_rejected():
    with pytest.raises(EventValidationError, match="未注册"):
        validate_event("run/startedd", run_id=1)


def test_missing_required_association_rejected():
    with pytest.raises(EventValidationError, match="run_id"):
        validate_event(EventType.RUN_STARTED)
    with pytest.raises(EventValidationError, match="card_id"):
        validate_event(EventType.TASK_CREATED, task_id=1)


def test_unknown_payload_key_rejected():
    with pytest.raises(EventValidationError, match="payload"):
        validate_event(
            EventType.RUN_STARTED,
            run_id=1,
            payload={"trigger_source": "manual", "typo": 1},
        )


def test_payload_none_or_empty_allowed():
    validate_event(EventType.RUN_STARTED, run_id=1, payload=None)
    validate_event(EventType.RUN_STARTED, run_id=1, payload={})


def test_task_invalidated_valid_and_missing_task_rejected():
    validate_event(
        EventType.TASK_INVALIDATED,
        card_id=1,
        task_id=2,
        payload={
            "reason": "schema_changed",
            "old_schema_version": "old",
            "new_schema_version": "new",
        },
    )
    with pytest.raises(EventValidationError, match="task_id"):
        validate_event(EventType.TASK_INVALIDATED, card_id=1)


def test_non_session_event_cannot_have_seq():
    with pytest.raises(EventValidationError, match="seq"):
        validate_event(EventType.RUN_STARTED, run_id=1, seq=1)


def test_session_event_requires_session_id_and_positive_seq(monkeypatch):
    monkeypatch.setitem(
        EVENT_SPECS,
        "session/started",
        EventSpec(
            "session/started",
            required_ids=("session_id",),
            allowed_payload_keys=frozenset({"kind"}),
            requires_seq=True,
        ),
    )
    validate_event("session/started", session_id=7, seq=1, payload={"kind": "diagnosis"})
    with pytest.raises(EventValidationError, match="session_id"):
        validate_event("session/started", seq=1)
    with pytest.raises(EventValidationError, match="session_id 和 seq"):
        validate_event("session/started", session_id=7)
    with pytest.raises(EventValidationError, match="seq 必须 >= 1"):
        validate_event("session/started", session_id=7, seq=0)
