"""benchmark 耗时统计（纯逻辑单元测试）。"""

import pytest

from app.domain.benchmark_stats import nearest_rank, summarize_durations


def test_nearest_rank_with_twenty_samples():
    values = list(range(1, 21))
    assert nearest_rank(values, 50) == 10
    assert nearest_rank(values, 95) == 19
    assert nearest_rank(values, 100) == 20


def test_nearest_rank_ignores_input_order():
    assert nearest_rank([20, 1, 15, 7, 3], 50) == 7
    assert nearest_rank([20, 1, 15, 7, 3], 95) == 20


def test_nearest_rank_small_sets():
    assert nearest_rank([5], 50) == 5
    assert nearest_rank([5], 95) == 5
    assert nearest_rank([1, 2, 3, 4], 50) == 2


def test_nearest_rank_rejects_bad_inputs():
    with pytest.raises(ValueError):
        nearest_rank([], 50)
    with pytest.raises(ValueError):
        nearest_rank([1], 0)
    with pytest.raises(ValueError):
        nearest_rank([1], 101)


def test_summarize_durations():
    summary = summarize_durations([4.0, 1.0, 3.0, 2.0])
    assert summary.count == 4
    assert summary.min_ms == 1.0
    assert summary.max_ms == 4.0
    assert summary.mean_ms == 2.5
    assert summary.p50_ms == 2.0
    assert summary.p95_ms == 4.0


def test_summarize_empty_rejected():
    with pytest.raises(ValueError):
        summarize_durations([])
