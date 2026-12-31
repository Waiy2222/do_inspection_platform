"""沙箱验证判定（纯逻辑，design 9.3 / 9.4）。"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_PASS_THRESHOLD = 0.30


@dataclass(frozen=True, slots=True)
class AttemptVerdict:
    verdict: str
    failure_reason: str | None
    p50_improvement: float | None
    p95_improvement: float | None


def improvement_ratio(baseline_ms: float, after_ms: float) -> float | None:
    if baseline_ms <= 0:
        return None
    return (baseline_ms - after_ms) / baseline_ms


def evaluate_attempt(
    *,
    baseline_p50_ms: float,
    baseline_p95_ms: float,
    after_p50_ms: float,
    after_p95_ms: float,
    hash_before: str,
    hash_after: str,
    pass_threshold: float = DEFAULT_PASS_THRESHOLD,
) -> AttemptVerdict:
    """按「哈希一致 且 P50 降幅 ≥ 门槛」判 pass；失败原因记代码。"""
    p50_improvement = improvement_ratio(baseline_p50_ms, after_p50_ms)
    p95_improvement = improvement_ratio(baseline_p95_ms, after_p95_ms)
    if hash_before != hash_after:
        return AttemptVerdict(
            "fail", "hash_mismatch", p50_improvement, p95_improvement
        )
    if p50_improvement is None or p50_improvement < pass_threshold:
        return AttemptVerdict(
            "fail", "below_threshold", p50_improvement, p95_improvement
        )
    return AttemptVerdict("pass", None, p50_improvement, p95_improvement)
