"""第 1 跳「发现」：单张卡的结果组装（纯逻辑，零 I/O）。

在链路里的位置：候选池 / 日志参数 / 初筛之后，写 run/card/snapshot/task 之前。
把「守门 + 初筛结论 + 参数」拼成要写库的字段：

- 守门（不花 EXPLAIN、不建 task）：
  - 同 (card_id, schema_version) 已有非 failed 的 task（含 cancelled）→ not_applicable / existing_task
  - low_reuse → not_applicable / low_reuse，card 转 needs_human，参数照写
  - 最近 task 是 failed 且未到自动重试上限 → 允许重试（retry_no + 1）
  - 最近 task 是 failed 且已到上限 → not_applicable / retry_limit_reached
- 通过守门后看初筛：
  - has_room → 建 task（status=pending），card=pending
  - already_optimal / no_room → card=excluded，不建 task
  - cannot_screen → card 先保持 pending，不建 task
"""

from dataclasses import dataclass
from typing import Any

from app.domain.candidate_pool import Candidate
from app.domain.log_params import SnapshotParams
from app.domain.screening import ScreenResult

# 失败后自动重试累计上限（design 6.4 / 7.3）
MAX_AUTO_RETRIES = 3
# 计划连续拿不到（cannot_screen）多少轮后转待人工（design 5.6 P1）
CANNOT_SCREEN_HUMAN_THRESHOLD = 3

# 只有 failed 可自动重试；cancelled 是用户主动意图，只允许手动重跑（design 7.3）
_RETRYABLE_STATUSES = frozenset({"failed"})


@dataclass(frozen=True, slots=True)
class LatestTask:
    """同 (card_id, schema_version) 下最近一条 task 的关键信息。"""

    status: str
    retry_no: int


@dataclass(frozen=True, slots=True)
class GateDecision:
    """初筛前的幂等守门 / low_reuse 判定结果。"""

    should_screen: bool
    skip_reason: str | None
    detail: dict[str, Any]
    card_status: str | None
    next_retry_no: int | None


@dataclass(frozen=True, slots=True)
class SnapshotOutcome:
    """要写进 snapshot 的字段。"""

    params: dict[str, object] | None
    params_source: str
    screen_verdict: str
    screen_reason: str
    screen_detail: dict[str, Any]


@dataclass(frozen=True, slots=True)
class CardTaskOutcome:
    """一张卡这一轮的完整结论；task_retry_no 非空即表示要新建 task。"""

    snapshot: SnapshotOutcome
    card_status: str
    task_retry_no: int | None

    @property
    def create_task(self) -> bool:
        return self.task_retry_no is not None


def check_task_gate(
    candidate: Candidate,
    latest_task: LatestTask | None,
    *,
    max_auto_retries: int = MAX_AUTO_RETRIES,
) -> GateDecision:
    """决定这张卡要不要进初筛、要不要（在 has_room 时）新建 task。

    - 已有非 failed 的 task（含 cancelled）：不筛，card 状态投影自该 task
    - low_reuse：不筛，card 转 needs_human（已有 completed 等 task 时以 task 为准）
    - 最近 task 为 failed 且 retry_no < max_auto_retries：允许重试
    - 最近 task 为 failed 且 retry_no >= max_auto_retries：不筛，停止重试
    """
    if latest_task is not None and latest_task.status not in _RETRYABLE_STATUSES:
        return GateDecision(
            should_screen=False,
            skip_reason="existing_task",
            detail={
                "latest_task_status": latest_task.status,
                "retry_no": latest_task.retry_no,
            },
            card_status=latest_task.status,
            next_retry_no=None,
        )

    if candidate.low_reuse:
        return GateDecision(
            should_screen=False,
            skip_reason="low_reuse",
            detail={
                "calls_per_day": candidate.calls_per_day,
            },
            card_status="needs_human",
            next_retry_no=None,
        )

    if latest_task is not None:
        if latest_task.retry_no >= max_auto_retries:
            return GateDecision(
                should_screen=False,
                skip_reason="retry_limit_reached",
                detail={
                    "latest_task_status": latest_task.status,
                    "retry_no": latest_task.retry_no,
                    "max_auto_retries": max_auto_retries,
                },
                card_status=latest_task.status,
                next_retry_no=None,
            )
        return GateDecision(
            should_screen=True,
            skip_reason=None,
            detail={},
            card_status=None,
            next_retry_no=latest_task.retry_no + 1,
        )

    return GateDecision(
        should_screen=True,
        skip_reason=None,
        detail={},
        card_status=None,
        next_retry_no=0,
    )


def assemble_candidate_outcome(
    *,
    candidate: Candidate,
    latest_task: LatestTask | None,
    snapshot_params: SnapshotParams,
    screening: ScreenResult | None,
    max_auto_retries: int = MAX_AUTO_RETRIES,
    prior_cannot_screen_streak: int = 0,
) -> CardTaskOutcome:
    """把守门结果、参数结果、初筛结果拼成 snapshot 字段 + card 状态 + 是否建 task。

    prior_cannot_screen_streak: 本轮之前这张卡已经连续几轮 cannot_screen；
    加上本轮后达到 CANNOT_SCREEN_HUMAN_THRESHOLD → card 转 needs_human。
    """
    gate = check_task_gate(
        candidate, latest_task, max_auto_retries=max_auto_retries
    )

    if not gate.should_screen:
        return CardTaskOutcome(
            snapshot=SnapshotOutcome(
                params=snapshot_params.params,
                params_source=snapshot_params.params_source,
                screen_verdict="not_applicable",
                screen_reason=gate.skip_reason or "",
                screen_detail=dict(gate.detail),
            ),
            card_status=gate.card_status or "",
            task_retry_no=None,
        )

    if screening is None:
        raise ValueError("screening result is required when task gate allows screening")

    if screening.verdict == "has_room":
        card_status = "pending"
        task_retry_no: int | None = gate.next_retry_no
    elif screening.verdict in ("already_optimal", "no_room"):
        card_status = "excluded"
        task_retry_no = None
    elif screening.verdict == "cannot_screen":
        streak = prior_cannot_screen_streak + 1
        card_status = (
            "needs_human" if streak >= CANNOT_SCREEN_HUMAN_THRESHOLD else "pending"
        )
        task_retry_no = None
    else:
        raise ValueError(f"unexpected screening verdict: {screening.verdict!r}")

    return CardTaskOutcome(
        snapshot=SnapshotOutcome(
            params=snapshot_params.params,
            params_source=snapshot_params.params_source,
            screen_verdict=screening.verdict,
            screen_reason=screening.reason,
            screen_detail=dict(screening.detail),
        ),
        card_status=card_status,
        task_retry_no=task_retry_no,
    )
