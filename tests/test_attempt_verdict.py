"""沙箱验证判定纯逻辑测试（design 9.3 / 9.4）。"""

import pytest

from app.domain.attempt_verdict import (
    AttemptVerdict,
    evaluate_attempt,
    improvement_ratio,
)


def test_improvement_ratio_basic():
    assert improvement_ratio(100.0, 70.0) == pytest.approx(0.30)
    assert improvement_ratio(100.0, 130.0) == pytest.approx(-0.30)


@pytest.mark.parametrize("baseline", [0.0, -1.0])
def test_improvement_ratio_none_when_baseline_not_positive(baseline):
    assert improvement_ratio(baseline, 10.0) is None


def _evaluate(**overrides) -> AttemptVerdict:
    kwargs = dict(
        baseline_p50_ms=100.0,
        baseline_p95_ms=120.0,
        after_p50_ms=60.0,
        after_p95_ms=70.0,
        hash_before="h1",
        hash_after="h1",
        pass_threshold=0.30,
    )
    kwargs.update(overrides)
    return evaluate_attempt(**kwargs)


def test_pass_when_hash_matches_and_improvement_meets_threshold():
    verdict = _evaluate()
    assert verdict.verdict == "pass"
    assert verdict.failure_reason is None
    assert verdict.p50_improvement == pytest.approx(0.40)
    assert verdict.p95_improvement == pytest.approx((120.0 - 70.0) / 120.0)


def test_threshold_boundary_is_inclusive():
    verdict = _evaluate(after_p50_ms=70.0, after_p95_ms=84.0)
    assert verdict.verdict == "pass"


def test_below_threshold_fails():
    verdict = _evaluate(after_p50_ms=80.0, after_p95_ms=90.0)
    assert verdict.verdict == "fail"
    assert verdict.failure_reason == "below_threshold"
    assert verdict.p50_improvement == pytest.approx(0.20)


def test_slower_query_fails_with_negative_improvement():
    verdict = _evaluate(after_p50_ms=150.0, after_p95_ms=180.0)
    assert verdict.verdict == "fail"
    assert verdict.failure_reason == "below_threshold"
    assert verdict.p50_improvement == pytest.approx(-0.50)


def test_hash_mismatch_takes_precedence_over_speedup():
    verdict = _evaluate(hash_after="h2")
    assert verdict.verdict == "fail"
    assert verdict.failure_reason == "hash_mismatch"
    assert verdict.p50_improvement == pytest.approx(0.40)


def test_zero_baseline_never_passes():
    verdict = _evaluate(baseline_p50_ms=0.0, baseline_p95_ms=0.0)
    assert verdict.verdict == "fail"
    assert verdict.failure_reason == "below_threshold"
    assert verdict.p50_improvement is None


def test_p95_is_not_used_for_threshold():
    # P95 变慢但 P50 达标：按当前规则只看 P50
    verdict = _evaluate(after_p50_ms=60.0, after_p95_ms=200.0)
    assert verdict.verdict == "pass"
    assert verdict.p95_improvement < 0
