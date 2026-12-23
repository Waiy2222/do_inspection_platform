"""单卡发现结果组装纯逻辑测试（不连库）。"""

import pytest

from app.domain.candidate_pool import Candidate, QueryStat
from app.domain.discovery_outcome import (
    MAX_AUTO_RETRIES,
    CardTaskOutcome,
    LatestTask,
    SnapshotOutcome,
    assemble_candidate_outcome,
    check_task_gate,
)
from app.domain.log_params import SnapshotParams
from app.domain.screening import ScreenResult

_PARAMS = SnapshotParams(
    params={"samples": [{"sql": "SELECT id FROM orders WHERE user_id = $1"}]},
    params_source="log_sample",
)


def _candidate(*, low_reuse: bool = False, calls_per_day: float | None = 5.0) -> Candidate:
    stat = QueryStat(
        queryid=-1,
        userid=0,
        query="SELECT id FROM orders WHERE user_id = $1",
        calls=100,
        total_ms=1000.0,
        mean_ms=10.0,
        stddev_ms=1.0,
        min_ms=1.0,
        max_ms=50.0,
        rows=100,
        shared_blks_read=10,
        temp_blks_written=0,
    )
    return Candidate(stat=stat, low_reuse=low_reuse, calls_per_day=calls_per_day)


def _assemble(
    *,
    candidate: Candidate | None = None,
    latest_task: LatestTask | None = None,
    params: SnapshotParams = _PARAMS,
    screening: ScreenResult | None = None,
    max_auto_retries: int = MAX_AUTO_RETRIES,
    prior_cannot_screen_streak: int = 0,
) -> CardTaskOutcome:
    return assemble_candidate_outcome(
        candidate=candidate or _candidate(),
        latest_task=latest_task,
        snapshot_params=params,
        screening=screening,
        max_auto_retries=max_auto_retries,
        prior_cannot_screen_streak=prior_cannot_screen_streak,
    )


# ---------- 守门：new card / low_reuse / 幂等 / 重试 ----------


def test_has_room_creates_first_task_with_retry_no_zero():
    outcome = _assemble(screening=ScreenResult("has_room", "no_shape_matched", {"a": 1}))

    assert outcome.create_task is True
    assert outcome.task_retry_no == 0
    assert outcome.card_status == "pending"
    assert outcome.snapshot == SnapshotOutcome(
        params=_PARAMS.params,
        params_source="log_sample",
        screen_verdict="has_room",
        screen_reason="no_shape_matched",
        screen_detail={"a": 1},
    )


def test_low_reuse_skips_screening_and_task_but_keeps_params():
    outcome = _assemble(
        candidate=_candidate(low_reuse=True, calls_per_day=0.25),
        screening=None,
    )

    assert outcome.create_task is False
    assert outcome.task_retry_no is None
    assert outcome.card_status == "needs_human"
    assert outcome.snapshot.screen_verdict == "not_applicable"
    assert outcome.snapshot.screen_reason == "low_reuse"
    assert outcome.snapshot.params == _PARAMS.params
    assert outcome.snapshot.params_source == "log_sample"
    assert outcome.snapshot.screen_detail["calls_per_day"] == 0.25
    assert "low_reuse_per_day" not in outcome.snapshot.screen_detail


@pytest.mark.parametrize(
    "status",
    [
        "pending",
        "diagnosing",
        "optimizing",
        "completed",
        "unsolvable",
        "needs_human",
        "invalidated",
    ],
)
def test_existing_task_skips_screening_and_projects_card_status(status):
    outcome = _assemble(
        latest_task=LatestTask(status=status, retry_no=0),
        screening=None,
    )

    assert outcome.create_task is False
    assert outcome.card_status == status
    assert outcome.snapshot.screen_verdict == "not_applicable"
    assert outcome.snapshot.screen_reason == "existing_task"
    assert outcome.snapshot.params == _PARAMS.params
    assert outcome.snapshot.screen_detail["latest_task_status"] == status


def test_existing_completed_task_wins_over_low_reuse():
    outcome = _assemble(
        candidate=_candidate(low_reuse=True, calls_per_day=0.1),
        latest_task=LatestTask(status="completed", retry_no=0),
    )

    assert outcome.card_status == "completed"
    assert outcome.snapshot.screen_reason == "existing_task"
    assert outcome.create_task is False


def test_failed_task_can_retry_with_next_retry_no():
    outcome = _assemble(
        latest_task=LatestTask(status="failed", retry_no=0),
        screening=ScreenResult("has_room", "no_shape_matched", {}),
    )

    assert outcome.create_task is True
    assert outcome.task_retry_no == 1
    assert outcome.card_status == "pending"


def test_cancelled_task_is_not_auto_retried():
    outcome = _assemble(
        latest_task=LatestTask(status="cancelled", retry_no=2),
        screening=None,
    )

    assert outcome.create_task is False
    assert outcome.task_retry_no is None
    assert outcome.card_status == "cancelled"
    assert outcome.snapshot.screen_verdict == "not_applicable"
    assert outcome.snapshot.screen_reason == "existing_task"
    assert outcome.snapshot.screen_detail["latest_task_status"] == "cancelled"
    assert outcome.snapshot.screen_detail["retry_no"] == 2


def test_failed_task_at_retry_limit_is_not_retried():
    outcome = _assemble(
        latest_task=LatestTask(status="failed", retry_no=3),
        screening=None,
    )

    assert outcome.create_task is False
    assert outcome.card_status == "failed"
    assert outcome.snapshot.screen_verdict == "not_applicable"
    assert outcome.snapshot.screen_reason == "retry_limit_reached"
    assert outcome.snapshot.screen_detail["max_auto_retries"] == 3


def test_low_reuse_beats_failed_task_retry():
    outcome = _assemble(
        candidate=_candidate(low_reuse=True, calls_per_day=0.2),
        latest_task=LatestTask(status="failed", retry_no=0),
        screening=None,
    )

    assert outcome.create_task is False
    assert outcome.snapshot.screen_reason == "low_reuse"
    assert outcome.card_status == "needs_human"


def test_retry_reuses_existing_task_screen_when_exhausted():
    gate = check_task_gate(
        _candidate(), LatestTask(status="failed", retry_no=3)
    )
    assert gate.should_screen is False
    assert gate.skip_reason == "retry_limit_reached"


# ---------- 初筛结论映射 ----------


@pytest.mark.parametrize("verdict", ["already_optimal", "no_room"])
def test_optimal_or_no_room_excludes_card_without_task(verdict):
    outcome = _assemble(
        screening=ScreenResult(verdict, "some_reason", {"k": "v"})
    )

    assert outcome.create_task is False
    assert outcome.task_retry_no is None
    assert outcome.card_status == "excluded"
    assert outcome.snapshot.screen_verdict == verdict
    assert outcome.snapshot.screen_detail == {"k": "v"}


def test_cannot_screen_keeps_card_pending_without_task():
    outcome = _assemble(screening=ScreenResult("cannot_screen", "no_plan", {}))

    assert outcome.create_task is False
    assert outcome.card_status == "pending"
    assert outcome.snapshot.screen_verdict == "cannot_screen"
    assert outcome.snapshot.screen_reason == "no_plan"


def test_screening_required_when_gate_allows_screening():
    with pytest.raises(ValueError):
        _assemble(screening=None)


def test_screening_not_applicable_verdict_is_rejected():
    with pytest.raises(ValueError):
        _assemble(screening=ScreenResult("not_applicable", "low_reuse", {}))


def test_not_required_params_pass_through():
    params = SnapshotParams(params=None, params_source="not_required")

    outcome = _assemble(
        params=params,
        screening=ScreenResult("has_room", "no_shape_matched", {}),
    )

    assert outcome.snapshot.params is None
    assert outcome.snapshot.params_source == "not_required"


def test_cannot_screen_stays_pending_before_three_consecutive_rounds():
    from app.domain.discovery_outcome import CANNOT_SCREEN_HUMAN_THRESHOLD

    assert CANNOT_SCREEN_HUMAN_THRESHOLD == 3
    for prior in (0, 1):
        outcome = _assemble(
            screening=ScreenResult("cannot_screen", "no_plan", {}),
            prior_cannot_screen_streak=prior,
        )
        assert outcome.card_status == "pending"
        assert outcome.create_task is False


def test_third_consecutive_cannot_screen_marks_card_needs_human():
    outcome = _assemble(
        screening=ScreenResult("cannot_screen", "no_plan", {}),
        prior_cannot_screen_streak=2,
    )

    assert outcome.card_status == "needs_human"
    assert outcome.create_task is False
